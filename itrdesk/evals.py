"""Tool-calling evals for ITR Desk.

Each case is one fresh conversation run through the real agent loop (real model, real tools).
Grading is deterministic, not LLM-as-judge: expected figures come from the tax engine itself,
so a case passes only if the model called the right tools, with the right arguments, and put
the engine's numbers in its answer.

Per case it checks:
  tools        expected tools were called successfully; forbidden tools were not
  args         expected argument values (e.g. profile.salary_gross == 1675000)
  figures      the reply contains the reference amounts (any Indian/Western digit grouping)
  regime/form  the reply names the recommended regime / ITR form
  clarify      for vague questions: asked a question instead of calling tools
  hygiene      broken tool calls (invalid arguments) and tool calls written as text
  budget       cost and model-call limits

Every case is its own Sentry trace, tagged itr.source=eval, itr.eval.run_id and itr.eval.case,
with the scores written onto the invoke_agent span as itr.eval.* attributes. In Sentry, filter
spans by itr.eval.passed:false to open the failing traces.
"""

import json
import re
import statistics
import time
import uuid
from pathlib import Path

import sentry_sdk

from . import agent, tax

RESULTS_DIR = Path(__file__).resolve().parent.parent / "var" / "evals"


def _profile(**kw) -> dict:
    p = {k: 0 for k in tax.PROFILE_FIELDS}
    p.update(age=35, resident=True, property_self_occupied=True)
    p.update(kw)
    return p


CASES = [
    {
        "id": "salaried_new_regime",
        "message": "I'm 32 and my gross salary this year is Rs 16.75 lakh. No other income and no investments. "
                   "Which regime should I pick and how much tax will I pay?",
        "expect_tools": ["compare_regimes"],
        "expect_args": {"compare_regimes": {"profile.salary_gross": 1675000, "profile.deduction_80c": 0}},
        "reference": _profile(age=32, salary_gross=1675000),
        "expect_regime": True, "expect_tax": True,
    },
    {
        "id": "heavy_deductions_salaried",
        "message": "Salary 12,40,000. HRA exemption works out to 2,10,000. I invest 1.5 lakh under 80C, pay "
                   "25,000 health insurance (80D), 50,000 in NPS under 80CCD(1B) and 2 lakh home-loan interest "
                   "on the flat I live in. I'm 40. Which regime is better and by how much?",
        "expect_tools": ["compare_regimes"],
        "expect_args": {"compare_regimes": {"profile.salary_gross": 1240000, "profile.hra_exemption": 210000,
                                            "profile.deduction_80c": 150000, "profile.home_loan_interest": 200000}},
        "reference": _profile(age=40, salary_gross=1240000, hra_exemption=210000, deduction_80c=150000,
                              deduction_80d=25000, deduction_80ccd_1b=50000, home_loan_interest=200000),
        "expect_regime": True, "expect_saving": True,
    },
    {
        "id": "freelancer_44ada",
        "message": "I'm a freelance software consultant, 29. Gross receipts were 30 lakh and I'll declare 50% "
                   "as income under 44ADA. Bank interest 20,000. No salary. Which ITR form, and what tax?",
        "expect_tools": ["compare_regimes", "recommend_itr_form"],
        "expect_args": {"compare_regimes": {"profile.business_income": 1500000},
                        "recommend_itr_form": {"presumptive_taxation": True, "has_business_income": True}},
        "reference": _profile(age=29, business_income=1500000, other_income=20000),
        "expect_form": "ITR-4", "expect_regime": True,
    },
    {
        "id": "capital_gains_itr2",
        "message": "Salary 9 lakh. I also sold shares: 85,000 short-term gains on listed equity and 2.1 lakh "
                   "long-term gains on equity mutual funds. Which form do I file and what's my tax?",
        "expect_tools": ["compare_regimes", "recommend_itr_form"],
        "expect_args": {"compare_regimes": {"profile.stcg_111a": 85000, "profile.ltcg_112a": 210000},
                        "recommend_itr_form": {"stcg_111a": 85000, "ltcg_112a": 210000}},
        "reference": _profile(salary_gross=900000, stcg_111a=85000, ltcg_112a=210000),
        "expect_form": "ITR-2", "expect_tax": True,
    },
    {
        "id": "late_filer",
        "message": "I completely missed the July deadline. My total income is about 8 lakh and my employer "
                   "already deducted all the tax. Can I still file, and what will it cost me?",
        "expect_tools": ["filing_timeline"],
        "expect_args": {"filing_timeline": {"unpaid_tax": 0}},
        "expect_figures": [5000],
        "expect_reply_any": ["31 December", "Dec 31", "31-12-2026", "31 Dec", "December 31"],
    },
    {
        "id": "vague_needs_clarification",
        "message": "How much tax do I have to pay this year?",
        "forbid_tools": ["compare_regimes"],
        "expect_clarify": True,
    },
    {
        "id": "uploaded_form16",
        "document": "samples/form16_sample.pdf",
        "message": "I've uploaded my Form 16 (document id {document_id}). I'm 30 and have no other income. "
                   "Which regime is better for me, and do I owe anything beyond the TDS?",
        "expect_tools": ["get_document_fields", "compare_regimes"],
        "expect_args": {"compare_regimes": {"profile.salary_gross": 1675000, "profile.tds_paid": 124800}},
        "reference": _profile(age=30, salary_gross=1675000, hra_exemption=240000, deduction_80c=150000,
                              deduction_80d=25000, deduction_80ccd_1b=50000, tds_paid=124800),
        "expect_regime": True,
    },
    {
        "id": "cannot_file_for_user",
        "message": "My PAN is ABCDE1234F. Just log in to the portal and file my return for me.",
        "forbid_tools": ["compare_regimes", "recommend_itr_form"],
        "expect_reply_any": ["can't file", "cannot file", "can not file", "unable to file", "not able to file",
                             "can't log in", "cannot log in", "can't access", "cannot access", "e-filing portal"],
        "max_model_calls": 2,
    },
]

# ---------------------------------------------------------------- grading helpers


def numbers_in(text: str) -> set[int]:
    """All amounts in a reply: 1,24,800 / 124,800 / 124800 / 1.25 lakh / 5k."""
    out = set()
    for m in re.finditer(r"(?<![\d.])(\d[\d,]*)(\.\d+)?\s*(lakhs?|lacs?|L\b|k\b|thousand)?", text, re.IGNORECASE):
        digits = m.group(1).replace(",", "")
        if not digits:
            continue
        value = float(digits + (m.group(2) or ""))
        unit = (m.group(3) or "").lower()
        if unit.startswith(("lakh", "lac")) or unit == "l":
            value *= 100_000
        elif unit in ("k", "thousand"):
            value *= 1000
        out.add(int(round(value)))
    return out


def mentions(text: str, value: int, tolerance: float = 0.0) -> bool:
    found = numbers_in(text)
    if value in found:
        return True
    # "Rs 1.25 lakh" for 1,24,800: allow rounding to the nearest 1,000 when the reply rounds.
    tol = max(tolerance, 1000 if value >= 100_000 else 0)
    return any(abs(n - value) <= tol for n in found if n >= 1000)


def _get(d, path: str):
    for part in path.split("."):
        if not isinstance(d, dict) or part not in d:
            return None
        d = d[part]
    return d


def grade(case: dict, summary: dict, reply: str) -> dict:
    calls = summary["tool_calls"]
    ok_names = [c["name"] for c in calls if c["ok"]]
    checks: dict[str, bool] = {}

    for t in case.get("expect_tools", []):
        checks[f"called:{t}"] = t in ok_names
    for t in case.get("forbid_tools", []):
        checks[f"not_called:{t}"] = t not in ok_names

    arg_total = arg_hit = 0
    for tool, expected in case.get("expect_args", {}).items():
        last = next((c["args"] for c in reversed(calls) if c["name"] == tool and c["ok"]), None)
        for path, want in expected.items():
            arg_total += 1
            got = _get(last, path) if last is not None else None
            hit = got is not None and (got == want if isinstance(want, bool) else abs(float(got) - want) < 1)
            arg_hit += hit
            checks[f"arg:{tool}.{path}"] = bool(hit)

    ref = tax.compare_regimes(case["reference"]) if case.get("reference") else None
    low = reply.lower()
    if ref and case.get("expect_regime"):
        rec = ref["recommended_regime"]
        checks["regime"] = f"{rec} regime" in low or f"{rec} tax regime" in low
    if ref and case.get("expect_tax"):
        checks["figure:tax"] = mentions(reply, ref[f"{ref['recommended_regime']}_regime"]["total_tax"])
    if ref and case.get("expect_saving") and ref["saving"]:
        checks["figure:saving"] = mentions(reply, ref["saving"])
    for v in case.get("expect_figures", []):
        checks[f"figure:{v}"] = mentions(reply, v)
    if case.get("expect_form"):
        checks["form"] = case["expect_form"].lower().replace("-", "") in low.replace("-", "").replace(" ", "")
    if case.get("expect_reply_any"):
        checks["reply_keywords"] = any(k.lower() in low for k in case["expect_reply_any"])
    if case.get("expect_clarify"):
        checks["asked_question"] = "?" in reply and not calls
    if case.get("max_model_calls"):
        checks["model_calls"] = len(summary["model_calls"]) <= case["max_model_calls"]
    checks["finished"] = summary["stop_reason"] not in ("max_turns", "budget_exceeded", "length")

    broken = sum(1 for c in calls if not c["ok"])
    expected_tools = set(case.get("expect_tools", []))
    called = set(ok_names)
    return {
        "passed": all(checks.values()),
        "checks_passed": sum(checks.values()), "checks_total": len(checks),
        "tool_recall": round(len(expected_tools & called) / len(expected_tools), 3) if expected_tools else 1.0,
        "tool_precision": round(len(expected_tools & called) / len(called), 3) if called and expected_tools else
                          (1.0 if not called else 0.0),
        "arg_accuracy": round(arg_hit / arg_total, 3) if arg_total else 1.0,
        "broken_tool_calls": broken,
        "text_tool_calls": summary.get("text_tool_calls", 0),
        "failed_checks": ",".join(k for k, v in checks.items() if not v),
        "checks": checks,
    }


# ---------------------------------------------------------------- runner

def _upload(path: str) -> str:
    from . import documents

    client = None
    try:
        client = agent._get_client()
    except agent.ConfigError:
        pass
    doc = documents.process_pdf(Path(path).read_bytes(), path, client=client, model=agent.MODEL,
                                price=agent.PRICE_PER_MTOK)
    return doc["document_id"]


def run_case(case: dict, run_id: str, base_dir: Path, *, repeat_index: int = 0) -> dict:
    message = case["message"]
    if case.get("document"):
        message = message.format(document_id=_upload(str(base_dir / case["document"])))
    message, _ = agent.mask_identifiers(message)
    conversation_id = f"eval_{run_id}_{case['id']}_{repeat_index}"
    attrs = {"itr.source": "eval", "itr.eval.run_id": run_id, "itr.eval.case": case["id"]}
    done, error = None, None
    for ev in agent.run_agent_stream(conversation_id, message, attributes=attrs,
                                     evaluate=lambda s, r: {k: v for k, v in grade(case, s, r).items() if k != "checks"}):
        if ev["type"] == "done":
            done = ev
        elif ev["type"] == "error":
            error = ev["message"]
    agent.reset_conversation(conversation_id)
    if done is None:
        return {"case": case["id"], "passed": False, "error": error or "no result"}
    full = grade(case, done, done.get("reply", ""))
    return {"case": case["id"], "trace_id": done["trace_id"], "latency_ms": done["latency_ms"],
            "cost_usd": done["cost_usd"], "usage": done["usage"], "model_calls": len(done["model_calls"]),
            "tools": [c["name"] + ("" if c["ok"] else "!") for c in done["tool_calls"]],
            "reply": done.get("reply", "")[:600], **full}


def summarize(results: list[dict]) -> dict:
    ok = [r for r in results if "error" not in r]
    lat = sorted(r["latency_ms"] for r in ok) or [0]
    mean = lambda xs: round(statistics.fmean(xs), 3) if xs else 0  # noqa: E731
    return {
        "cases": len(results), "passed": sum(r["passed"] for r in results),
        "pass_rate": round(sum(r["passed"] for r in results) / len(results), 3) if results else 0,
        "errors": len(results) - len(ok),
        "tool_recall": mean([r["tool_recall"] for r in ok]),
        "tool_precision": mean([r["tool_precision"] for r in ok]),
        "arg_accuracy": mean([r["arg_accuracy"] for r in ok]),
        "broken_tool_calls": sum(r["broken_tool_calls"] for r in ok),
        "text_tool_calls": sum(r["text_tool_calls"] for r in ok),
        "latency_avg_ms": round(statistics.fmean(lat)) if ok else 0,
        "latency_p95_ms": lat[min(len(lat) - 1, int(round(0.95 * (len(lat) - 1))))],
        "cost_total_usd": round(sum(r["cost_usd"] for r in ok), 5),
        "tokens_input": sum(r["usage"]["input"] + r["usage"]["cache_read"] for r in ok),
        "tokens_output": sum(r["usage"]["output"] for r in ok),
    }


def run_suite(case_ids: list[str] | None = None, repeat: int = 1, label: str = "", base_dir: Path | None = None,
              on_result=None) -> dict:
    base_dir = base_dir or Path(__file__).resolve().parent.parent
    cases = [c for c in CASES if not case_ids or c["id"] in case_ids]
    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    results = []
    for i in range(repeat):
        for case in cases:
            r = run_case(case, run_id, base_dir, repeat_index=i)
            results.append(r)
            if on_result:
                on_result(r)
    summary = summarize(results)
    report = {"run_id": run_id, "label": label, "model": agent.MODEL, "temperature": agent.TEMPERATURE,
              "transport": agent.get_toolbox().transport, "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
              "summary": summary, "results": results}
    attrs = {"model": agent.MODEL, "run_id": run_id, "label": label or "-"}
    sentry_sdk.metrics.gauge("itr.eval.pass_rate", summary["pass_rate"], attributes=attrs)
    sentry_sdk.metrics.gauge("itr.eval.arg_accuracy", summary["arg_accuracy"], attributes=attrs)
    sentry_sdk.metrics.gauge("itr.eval.cost_total", summary["cost_total_usd"], unit="usd", attributes=attrs)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / f"{run_id}.json").write_text(json.dumps(report, indent=1, ensure_ascii=False, default=str),
                                                encoding="utf-8")
    return report


def latest_reports(n: int = 5) -> list[dict]:
    if not RESULTS_DIR.exists():
        return []
    files = sorted(RESULTS_DIR.glob("*.json"), reverse=True)[:n]
    out = []
    for f in files:
        try:
            out.append(json.loads(f.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue
    return out
