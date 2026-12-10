"""ITR Desk: an AI agent for Indian income-tax return prep, traced with Sentry.

The model is an open-weight LLM (default: Qwen3-Coder 480B on DeepInfra) reached
through a LiteLLM proxy's OpenAI-compatible API. One trace per question:

    gen_ai.invoke_agent  "invoke_agent ITR Desk"         (this file, root span)
    ├─ gen_ai.chat        "chat deepinfra/Qwen/..."       (Sentry OpenAI integration, auto)
    ├─ gen_ai.execute_tool "execute_tool compare_regimes" (this file)
    └─ gen_ai.chat ...

All spans carry gen_ai.conversation.id, so Sentry's Conversations view replays the chat.
Tools run in this process, or behind the MCP tool server when ITR_TOOL_TRANSPORT=mcp
(toolbox.py); either way each call gets its own execute_tool span, and over MCP the server's
`mcp.server tools/call` span joins the same trace.

Every run also emits Sentry metrics (latency, tokens, cost, tool calls and errors) and is
appended to var/runs.jsonl so the metrics panel survives restarts.

`run_agent_stream` is a generator of UI events, so the browser sees text, tool calls,
tokens and cost as they happen.
"""

import json
import os
import re
import threading
import time
import uuid
from collections import deque
from datetime import date
from pathlib import Path

import openai
import sentry_sdk
import sentry_sdk.ai
from sentry_sdk.consts import OP

from .pii import mask_identifiers  # noqa: F401  (re-exported for views and CLI)
from .toolbox import get_toolbox

AGENT_NAME = "ITR Desk"
# Model backend. Both speak the OpenAI-compatible chat API, so the agent code is the same:
#   litellm  LITE_LLM_BASE_URL / LITE_LLM_KEY / MODEL (hosted Qwen3-Coder through a LiteLLM proxy)
#   ollama   a local open-weight model (OLLAMA_MODEL, default gemma4:12b) at OLLAMA_BASE_URL
BACKEND = os.environ.get("ITR_BACKEND", "litellm").strip().lower()
if BACKEND == "ollama":
    PROVIDER = "ollama"
    MODEL = os.environ.get("OLLAMA_MODEL", "gemma4:12b")
    BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1")
    _API_KEY = "ollama"  # Ollama ignores it, the SDK requires one
    _DEFAULT_TIMEOUT, _DEFAULT_PRICE_IN, _DEFAULT_PRICE_OUT = "900", "0", "0"  # CPU inference is slow; local = $0
else:
    PROVIDER = "litellm"
    MODEL = os.environ.get("MODEL", "deepinfra/Qwen/Qwen3-Coder-480B-A35B-Instruct")
    BASE_URL = os.environ.get("LITE_LLM_BASE_URL", "")
    _API_KEY = os.environ.get("LITE_LLM_KEY", "")
    # Approximate DeepInfra list prices for Qwen3-Coder-480B; set your proxy's real ones in .env.
    _DEFAULT_TIMEOUT, _DEFAULT_PRICE_IN, _DEFAULT_PRICE_OUT = "90", "0.40", "1.60"
TEMPERATURE = float(os.environ.get("ITR_TEMPERATURE", "0.2"))
MAX_TURNS = int(os.environ.get("ITR_MAX_TURNS", "8"))
BUDGET_USD = float(os.environ.get("ITR_BUDGET_USD", "0.05"))  # per conversation
REQUEST_TIMEOUT = float(os.environ.get("ITR_REQUEST_TIMEOUT", _DEFAULT_TIMEOUT))
# Thinking models (gemma4, qwen3...) can skip their hidden reasoning: "none" is much faster on CPU.
REASONING_EFFORT = os.environ.get("ITR_REASONING_EFFORT", "none" if BACKEND == "ollama" else "").strip()
MODEL_EXTRA = {"reasoning_effort": REASONING_EFFORT} if REASONING_EFFORT else {}

# USD per million tokens, for the live cost meter and budget.
_IN = float(os.environ.get("ITR_PRICE_INPUT_PER_MTOK", _DEFAULT_PRICE_IN))
PRICE_PER_MTOK = {
    "input": _IN,
    "output": float(os.environ.get("ITR_PRICE_OUTPUT_PER_MTOK", _DEFAULT_PRICE_OUT)),
    "cache_read": float(os.environ.get("ITR_PRICE_CACHED_INPUT_PER_MTOK", str(_IN))),
    "cache_write": _IN,
}

SYSTEM_PROMPT = """You are ITR Desk, an assistant that helps individuals in India prepare their income-tax \
return for FY 2025-26 (AY 2026-27).

How to work:
- Collect the figures you need from what the user says. If something important is missing \
(for example salary, or whether they have capital gains or business income), ask a short \
question instead of guessing. Use 0 for anything clearly not applicable.
- If the user mentions an uploaded document (an id like doc_...), call get_document_fields first and \
use its figures. Tell the user which fields are listed under needs_review and ask them to confirm.
- For any tax amount, call compare_regimes. Never do tax arithmetic yourself.
- Call recommend_itr_form to pick the form, and filing_timeline whenever dates, late fees or \
"can I still file" come up. Today's date is known to that tool.
- Call tools only through the function-calling interface, never by writing a call in your reply. \
When you have several independent tool calls, make them in the same turn.
- Answer in plain language with rupee amounts in Indian format (e.g. Rs 1,24,800): which regime \
is cheaper and by how much, the ITR form, the balance payable or refund, deadlines, and a short \
document checklist (Form 16, AIS/TIS, Form 26AS, investment proofs). Use short headings and bullets. \
Keep it under 250 words unless asked for more.
- You are not a chartered accountant and cannot file the return. The user files on the income-tax \
e-filing portal. Say so briefly when giving final numbers, and suggest a CA for complex cases \
(foreign income, business audit, notices)."""

# Signs that the model wrote a tool call as text instead of using function calling.
_TEXT_TOOL_CALL = re.compile(
    r"<tool_call>|<function=|\"name\"\s*:\s*\"(compare_regimes|recommend_itr_form|filing_timeline|get_document_fields)\"")



class ConfigError(RuntimeError):
    pass


_client = None
_lock = threading.Lock()
_conversations: dict[str, dict] = {}  # id -> {"messages": [...], "cost": float}  (in-memory demo store)
RUNS: deque = deque(maxlen=500)  # recent run summaries for the metrics panel
RUN_LOG = Path(os.environ.get("ITR_RUN_LOG", Path(__file__).resolve().parent.parent / "var" / "runs.jsonl"))


def _load_run_log() -> None:
    """Reload recent runs so the metrics panel survives a restart."""
    try:
        lines = RUN_LOG.read_text(encoding="utf-8").splitlines()[-RUNS.maxlen:]
    except OSError:
        return
    for line in lines:
        try:
            RUNS.append(json.loads(line))
        except json.JSONDecodeError:
            continue


def _record_run(summary: dict) -> None:
    RUNS.append(summary)
    try:
        RUN_LOG.parent.mkdir(parents=True, exist_ok=True)
        with _lock, RUN_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(summary, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass


def _emit_metrics(summary: dict, attrs: dict) -> None:
    """Sentry metrics for dashboards and alerts (latency, tokens, cost, tool health)."""
    m = sentry_sdk.metrics
    m.distribution("itr.agent.latency", summary["latency_ms"], unit="millisecond", attributes=attrs)
    m.distribution("itr.agent.cost", summary["cost_usd"], unit="usd", attributes=attrs)
    m.count("itr.agent.runs", 1, attributes={**attrs, "stop_reason": summary["stop_reason"]})
    u = summary["usage"]
    m.count("itr.agent.tokens.input", u["input"] + u["cache_read"], attributes=attrs)
    m.count("itr.agent.tokens.cached", u["cache_read"], attributes=attrs)
    m.count("itr.agent.tokens.output", u["output"], attributes=attrs)
    for t in summary["tool_calls"]:
        ta = {**attrs, "tool": t["name"] or "unknown", "ok": t["ok"]}
        m.count("itr.tool.calls", 1, attributes=ta)
        m.distribution("itr.tool.duration", t["end_ms"] - t["start_ms"], unit="millisecond", attributes=ta)


_load_run_log()


def _get_client() -> openai.OpenAI:
    global _client
    if _client is None:
        if not BASE_URL or not _API_KEY:
            raise ConfigError("Set LITE_LLM_BASE_URL and LITE_LLM_KEY in .env (or ITR_BACKEND=ollama).")
        _client = openai.OpenAI(base_url=BASE_URL, api_key=_API_KEY, timeout=REQUEST_TIMEOUT, max_retries=1)
    return _client


def new_conversation_id() -> str:
    return f"itr_{uuid.uuid4().hex[:16]}"


def reset_conversation(conversation_id: str) -> None:
    with _lock:
        _conversations.pop(conversation_id, None)


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _cost(usage: dict) -> float:
    return sum(usage[k] * PRICE_PER_MTOK[k] for k in PRICE_PER_MTOK) / 1_000_000


def _execute_tool(name: str, raw_arguments: str) -> tuple[dict, bool, str | None, object]:
    """Parse and run one tool call in a gen_ai.execute_tool span.

    Returns (result, is_error, error_kind, parsed_arguments).
    """
    toolbox = get_toolbox()
    descriptions = {d["name"]: d["description"] for d in toolbox.definitions}
    with sentry_sdk.start_span(
        name=f"execute_tool {name or 'unknown'}",
        attributes={
            "sentry.op": OP.GEN_AI_EXECUTE_TOOL,
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.agent.name": AGENT_NAME,
            "gen_ai.tool.name": name or "unknown",
            "gen_ai.tool.description": descriptions.get(name, ""),
            "gen_ai.tool.call.arguments": raw_arguments or "",
            "itr.tool.transport": toolbox.transport,
        },
    ) as span:
        args = None
        try:
            try:
                args = json.loads(raw_arguments or "{}")
            except json.JSONDecodeError as exc:
                args = None
                result = {"error": f"Invalid arguments: arguments are not valid JSON ({exc.msg} at char {exc.pos}). "
                                   "Fix them and call the tool again."}
                is_error = True
            else:
                result, is_error = toolbox.call(name, args)
            span.set_attribute("gen_ai.tool.call.result", _json(result))
            if not is_error:
                return result, False, None, args
            kind = "invalid_tool_input"  # broken tool call: the model sent bad arguments
        except Exception as exc:  # a bug in our tool code
            kind = type(exc).__name__
            sentry_sdk.capture_exception(exc)
            result = {"error": "The tool failed unexpectedly. Tell the user and continue without it."}
        span.status = "error"
        span.set_attribute("error.type", kind)
        span.set_attribute("sentry.status.message", str(result.get("error", result) if isinstance(result, dict) else result)[:500])
        span.set_attribute("gen_ai.tool.call.result", _json(result))
        return result, True, kind, args


def _stream_model_turn(client, history):
    """Yield ('text', delta) while streaming; finally yield ('final', text, tool_calls, finish, usage)."""
    stream = client.chat.completions.create(
        model=MODEL,
        messages=[{"role": "system", "content": SYSTEM_PROMPT}, *history],
        tools=get_toolbox().openai_tools,
        tool_choice="auto",
        temperature=TEMPERATURE,
        max_tokens=4096,
        stream=True,
        stream_options={"include_usage": True},
        **MODEL_EXTRA,
    )
    text, calls, finish, usage = "", {}, None, None
    for chunk in stream:
        if getattr(chunk, "usage", None):
            usage = chunk.usage
        if not chunk.choices:
            continue
        choice = chunk.choices[0]
        delta = choice.delta
        if delta is not None:
            if delta.content:
                text += delta.content
                yield ("text", delta.content)
            for tc in delta.tool_calls or []:
                c = calls.setdefault(tc.index if tc.index is not None else len(calls),
                                     {"id": "", "name": "", "arguments": ""})
                if tc.id:
                    c["id"] = tc.id
                if tc.function is not None:
                    if tc.function.name and not c["name"]:
                        c["name"] = tc.function.name
                    if tc.function.arguments:
                        c["arguments"] += tc.function.arguments
        if choice.finish_reason:
            finish = choice.finish_reason
    tool_calls = [calls[i] for i in sorted(calls)]
    for c in tool_calls:
        c["id"] = c["id"] or f"call_{uuid.uuid4().hex[:12]}"
    yield ("final", text, tool_calls, finish, usage)


def run_agent_stream(conversation_id: str, user_message: str, *, attributes: dict | None = None, evaluate=None):
    """Answer one message. Yields UI events (dicts); the last one is 'done' or 'error'.

    `attributes` are added to the invoke_agent span (evals tag runs this way). `evaluate`, if
    given, is called as evaluate(summary, reply) before the span closes; the dict it returns is
    written onto the span as itr.eval.* and onto the 'done' event as "eval".
    """
    with _lock:
        convo = _conversations.setdefault(conversation_id, {"messages": [], "cost": 0.0})
    history = convo["messages"]
    rollback_len = len(history)
    history.append({"role": "user", "content": user_message})

    usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    tool_log: list[dict] = []
    model_log: list[dict] = []
    started = time.perf_counter()
    since = lambda: round((time.perf_counter() - started) * 1000)  # noqa: E731
    stop_reason = None
    reply = ""
    text_tool_calls = 0

    # Each run is its own trace (parent_span=None): the HTTP response streams after the
    # Django request span has closed, so nesting under it would cut the trace short.
    with sentry_sdk.isolation_scope():
        sentry_sdk.new_trace()  # one trace per run, even when runs share a thread (CLI, evals)
        sentry_sdk.ai.set_conversation_id(conversation_id)
        sentry_sdk.set_user({"id": conversation_id})
        with sentry_sdk.start_span(
            name=f"invoke_agent {AGENT_NAME}",
            parent_span=None,
            attributes={
                "sentry.op": OP.GEN_AI_INVOKE_AGENT,
                "gen_ai.operation.name": "invoke_agent",
                "gen_ai.agent.name": AGENT_NAME,
                "gen_ai.provider.name": PROVIDER,
                "gen_ai.request.model": MODEL,
                "gen_ai.request.temperature": TEMPERATURE,
                "itr.backend": BACKEND,
                "gen_ai.system_instructions": SYSTEM_PROMPT,
                "gen_ai.tool.definitions": _json(get_toolbox().definitions),
                "itr.tool.transport": get_toolbox().transport,
                "gen_ai.input.messages": _json([{"role": "user", "content": user_message}]),
                "itr.budget_usd": BUDGET_USD,
                **(attributes or {}),
            },
        ) as agent_span:
            yield {"type": "run_start", "conversation_id": conversation_id, "trace_id": agent_span.trace_id,
                   "model": MODEL, "budget_usd": BUDGET_USD, "conversation_cost_usd": round(convo["cost"], 5)}
            try:
                client = _get_client()
                for turn in range(1, MAX_TURNS + 1):
                    if convo["cost"] + _cost(usage) >= BUDGET_USD:
                        stop_reason = "budget_exceeded"
                        reply = (f"This conversation reached its ${BUDGET_USD:.2f} cost budget, so I stopped. "
                                 "Start a new conversation to continue.")
                        agent_span.status = "error"
                        agent_span.set_attribute("sentry.status.message", "conversation cost budget exceeded")
                        sentry_sdk.capture_message(f"ITR Desk budget exceeded for {conversation_id}", level="warning")
                        yield {"type": "text", "delta": reply}
                        break

                    t0 = since()
                    yield {"type": "model_start", "turn": turn, "t_ms": t0}
                    for item in _stream_model_turn(client, history):
                        if item[0] == "text":
                            yield {"type": "text", "delta": item[1]}
                            continue
                        _, turn_text, tool_calls, finish, u = item

                    cached = 0
                    if u is not None and getattr(u, "prompt_tokens_details", None) is not None:
                        cached = getattr(u.prompt_tokens_details, "cached_tokens", 0) or 0
                    prompt = (u.prompt_tokens or 0) if u is not None else 0
                    turn_usage = {"input": prompt - cached, "output": (u.completion_tokens or 0) if u else 0,
                                  "cache_read": cached, "cache_write": 0}
                    if u is None:
                        agent_span.set_attribute("itr.usage_missing", True)  # provider sent no usage chunk
                    for k in usage:
                        usage[k] += turn_usage[k]
                    stop_reason = "tool_calls" if tool_calls else (finish or "stop")
                    model_log.append({"turn": turn, "start_ms": t0, "end_ms": since(), "usage": turn_usage,
                                      "stop_reason": stop_reason})
                    yield {"type": "model_end", "turn": turn, "t_ms": since(), "usage": turn_usage,
                           "totals": usage, "cost_usd": round(_cost(usage), 5), "stop_reason": stop_reason}

                    assistant = {"role": "assistant", "content": turn_text or None}
                    if tool_calls:
                        assistant["tool_calls"] = [{"id": c["id"], "type": "function",
                                                    "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}
                                                   for c in tool_calls]
                    history.append(assistant)
                    reply = turn_text.strip() or reply

                    if tool_calls:
                        for c in tool_calls:
                            ts = since()
                            yield {"type": "tool_start", "id": c["id"], "name": c["name"], "t_ms": ts}
                            result, is_error, kind, _args = _execute_tool(c["name"], c["arguments"])
                            te = since()
                            tool_log.append({"name": c["name"], "ok": not is_error, "error": kind,
                                             "start_ms": ts, "end_ms": te, "args": _args})
                            yield {"type": "tool_end", "id": c["id"], "name": c["name"], "ok": not is_error,
                                   "error": kind, "result": result, "t_ms": te}
                            history.append({"role": "tool", "tool_call_id": c["id"], "content": _json(result)})
                        continue

                    if _TEXT_TOOL_CALL.search(turn_text):
                        # The model wrote a tool call as plain text; it never ran. Flag it in Sentry.
                        text_tool_calls += 1
                        agent_span.set_attribute("itr.tool_call_in_text", True)
                        sentry_sdk.capture_message("Model wrote a tool call as text instead of calling it",
                                                   level="warning")
                    if finish == "length":
                        reply += "\n\n[Answer cut off at the max_tokens limit.]"
                    elif finish == "content_filter":
                        reply = reply or "Sorry, I can't help with that request."
                    break
                else:
                    stop_reason = "max_turns"
                    reply = "I couldn't finish within the step limit. Please ask a narrower question."
                    agent_span.status = "error"
                    agent_span.set_attribute("sentry.status.message", f"hit MAX_TURNS={MAX_TURNS}")
                    yield {"type": "text", "delta": reply}
            except Exception as exc:
                del history[rollback_len:]  # drop the half-finished turn
                agent_span.status = "error"
                if not isinstance(exc, ConfigError):
                    sentry_sdk.capture_exception(exc)
                yield {"type": "error", "message": _friendly_error(exc), "trace_id": agent_span.trace_id}
                return

            run_cost = _cost(usage)
            with _lock:
                convo["cost"] += run_cost
            total_in = usage["input"] + usage["cache_read"]
            agent_span.set_attributes({
                "gen_ai.output.messages": _json([{"role": "assistant", "content": reply}]),
                "gen_ai.response.finish_reasons": _json([stop_reason]),
                "gen_ai.usage.input_tokens": total_in,
                "gen_ai.usage.cache_read.input_tokens": usage["cache_read"],
                "gen_ai.usage.output_tokens": usage["output"],
                "gen_ai.usage.total_tokens": total_in + usage["output"],
                "itr.cost_usd": round(run_cost, 6),
                "itr.conversation_cost_usd": round(convo["cost"], 6),
                "itr.model_calls": len(model_log),
                "itr.tool_calls": len(tool_log),
                "itr.failed_tool_calls": sum(1 for t in tool_log if not t["ok"]),
                "itr.text_tool_calls": text_tool_calls,
            })
            summary = {
                "ts": time.time(), "conversation_id": conversation_id, "trace_id": agent_span.trace_id,
                "latency_ms": since(), "usage": usage, "cost_usd": round(run_cost, 5),
                "conversation_cost_usd": round(convo["cost"], 5), "model_calls": model_log,
                "tool_calls": tool_log, "stop_reason": stop_reason, "text_tool_calls": text_tool_calls,
            }
            summary["reply"] = reply[:2000]
            if evaluate is not None:
                scores = evaluate(summary, reply)
                summary["eval"] = scores
                agent_span.set_attributes({f"itr.eval.{k}": v for k, v in scores.items()
                                           if isinstance(v, (bool, int, float, str))})
            _record_run(summary)
            _emit_metrics(summary, {"model": MODEL, "transport": get_toolbox().transport,
                                    "source": (attributes or {}).get("itr.source", "app")})
            yield {"type": "done", **summary, "budget_usd": BUDGET_USD}


def _friendly_error(exc: Exception) -> str:
    if isinstance(exc, ConfigError):
        return str(exc)
    if isinstance(exc, openai.AuthenticationError):
        return "The LiteLLM key was rejected. Check LITE_LLM_KEY in .env."
    if isinstance(exc, openai.NotFoundError):
        return f"Model or endpoint not found. Check MODEL ({MODEL}) and LITE_LLM_BASE_URL."
    if isinstance(exc, openai.RateLimitError):
        return "Rate limited by the model provider. Try again shortly."
    if isinstance(exc, openai.APIStatusError):
        return f"Model API error {exc.status_code}: {str(exc.message)[:300]}"
    if isinstance(exc, openai.APIConnectionError):  # includes timeouts
        if BACKEND == "ollama":
            return f"Could not reach Ollama at {BASE_URL} (or it timed out). Is the Ollama app running?"
        return f"Could not reach the LiteLLM endpoint at {BASE_URL}. Check your VPN or network access."
    return f"Unexpected error: {type(exc).__name__}"


def metrics() -> dict:
    """Aggregate stats over recent runs for the observability panel."""
    runs = list(RUNS)
    if not runs:
        return {"runs": 0, "today": date.today().isoformat()}
    lat = sorted(r["latency_ms"] for r in runs)
    p95 = lat[min(len(lat) - 1, int(round(0.95 * (len(lat) - 1))))]
    tools: dict[str, dict] = {}
    for r in runs:
        for t in r["tool_calls"]:
            s = tools.setdefault(t["name"] or "unknown", {"calls": 0, "errors": 0, "total_ms": 0})
            s["calls"] += 1
            s["errors"] += 0 if t["ok"] else 1
            s["total_ms"] += t["end_ms"] - t["start_ms"]
    model_ms = [m["end_ms"] - m["start_ms"] for r in runs for m in r["model_calls"]]
    tot = {k: sum(r["usage"][k] for r in runs) for k in PRICE_PER_MTOK}
    all_in = tot["input"] + tot["cache_read"]
    return {
        "runs": len(runs),
        "today": date.today().isoformat(),
        "latency_avg_ms": round(sum(lat) / len(lat)),
        "latency_p95_ms": p95,
        "model_call_avg_ms": round(sum(model_ms) / len(model_ms)) if model_ms else 0,
        "model_calls_per_run": round(sum(len(r["model_calls"]) for r in runs) / len(runs), 2),
        "tokens": tot,
        "cache_hit_rate": round(tot["cache_read"] / all_in, 3) if all_in else 0,
        "cost_total_usd": round(sum(r["cost_usd"] for r in runs), 4),
        "cost_avg_usd": round(sum(r["cost_usd"] for r in runs) / len(runs), 4),
        "tool_error_rate": round(sum(s["errors"] for s in tools.values()) / max(1, sum(s["calls"] for s in tools.values())), 3),
        "tools": {k: {"calls": v["calls"], "errors": v["errors"], "avg_ms": round(v["total_ms"] / v["calls"])}
                  for k, v in tools.items()},
        "stop_reasons": {s: sum(1 for r in runs if r["stop_reason"] == s) for s in {r["stop_reason"] for r in runs}},
    }
