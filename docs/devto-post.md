*This is a submission for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02)*

> **TL;DR** 🏔️ We built **ITR Desk**, an AI agent that helps Indians file their income-tax return. It reads a Form 16 PDF, picks the cheaper tax regime, chooses the right ITR form and tells you whether you owe tax or get a refund. It runs on a **free open-weight model on a laptop CPU**, its tax tools are a real **MCP server**, and **every model call, tool call, token and rupee of cost lands in Sentry**. Then we used those traces to catch a broken tool call, a PII leak and merged traces, and to show where **74% of our input tokens** were going.

## What I Built

Every year more than **8 crore (80 million)** Indians file an income-tax return. For a salaried person, one choice decides a lot: the **new regime or the old one**. Picking wrong can cost **more than ₹1 lakh**, and most people pick blindly.

You can ask a chatbot, but a plain LLM **guesses tax math**. ITR Desk doesn't guess:

- 🧠 **The model talks, plans and calls tools.** A deterministic, unit-tested **tax engine** does every rupee of arithmetic, so the model never computes tax itself.
- 📄 **It reads your documents.** Upload a Form 16, AIS or 26AS PDF, even a password-locked one. `pypdf` extracts the text, then a **rule parser and an AI parser cross-check each other**, and any field they disagree on is flagged for you.
- 🔌 **Its tools are a real MCP server.** You can plug them into Claude Desktop or Claude Code, and the agent itself can call them **as an MCP client over stdio**. The Sentry trace follows the call **across the process boundary**.
- 🧪 **It grades itself.** An eval suite of 8 real-agent cases checks the right tools, the right arguments and the right numbers. The tax engine is the answer key.
- ⚡ **You can watch it think.** The UI streams the answer and draws a **live trace waterfall**, a cost-budget ring and platform metrics (p95 latency, cost, cache hit rate, tool error rate) while the agent works.

**Who it's for:** salaried people, freelancers and investors in India who want to understand their return before they file it on the official portal.
**Model:** `gemma4:12b`, open-weight, running locally through **Ollama** at **$0 per run**. The same code also runs Qwen3-Coder-480B on DeepInfra through a LiteLLM proxy; one setting switches between them.
**Harness:** our own tool-calling loop on the OpenAI-compatible API, in Python/Django, with **no agent framework**. Every span in the trace is one we chose to emit.

> ⚠️ **Estimates only, not tax advice.** ITR Desk never logs in to the portal or files for you, and it declines if you ask it to. That's one of our eval cases.

## Demo

🎬 **One continuous real run, recorded with Playwright:** upload a Form 16, have it parsed by pypdf and AI, then have the agent compare regimes and recommend a form while the live trace fills in. Nothing is mocked. The model is a 12B open-weight model on a laptop CPU, so the MP4 is **sped up 8×** (a red badge says so in the corner) and the GIF below **24×**.

<!-- 📌 Upload docs/demo/itr-desk-demo.mp4 to YouTube, then replace this line with:  {% embed https://www.youtube.com/watch?v=YOUR_ID %} -->

![ITR Desk demo: Form 16 upload, AI parsing, agent run with live trace](https://raw.githubusercontent.com/radhirsh/sentry_repo/main/docs/demo/itr-desk-demo.gif)

▶️ Full-quality MP4: [docs/demo/itr-desk-demo.mp4](https://github.com/radhirsh/sentry_repo/blob/main/docs/demo/itr-desk-demo.mp4)

**Try it yourself.** It runs fully locally and needs no paid API:

```bash
git clone https://github.com/radhirsh/sentry_repo && cd sentry_repo
python -m venv .venv && .venv\Scripts\activate      # source .venv/bin/activate on macOS/Linux
pip install -r requirements.txt
ollama pull gemma4:12b
cp .env.example .env                                  # add SENTRY_DSN, set ITR_BACKEND=ollama
python manage.py make_sample_docs                     # fictitious Form 16 / AIS PDFs
python manage.py runserver                            # open http://127.0.0.1:8000
```

## Code

{% embed https://github.com/radhirsh/sentry_repo %}

The repo has the full architecture, flowcharts, the eval report and a step-by-step "where to look in Sentry" guide.

![System architecture](https://raw.githubusercontent.com/radhirsh/sentry_repo/main/docs/images/architecture.png)

## How I Traced My Agent with Sentry

**SDK:** `sentry-sdk` 3.x for Python, with the **Django**, **OpenAI** and **MCP** integrations. The OpenAI integration traces every model call automatically, even though our "OpenAI" is Ollama or LiteLLM speaking the same API. We added our own spans for the agent and the tools.

```python
sentry_sdk.init(
    dsn=os.environ["SENTRY_DSN"],
    traces_sample_rate=1.0,
    data_collection={
        "gen_ai": {"inputs": True, "outputs": True},  # prompts + replies -> Conversations view
        "mcp": {"inputs": True, "outputs": True},     # tool args/results on MCP server spans
        "http_bodies": [],                            # never attach raw request bodies (PII, see below)
    },
    before_send=sentry_before_send,                   # masks PAN/Aadhaar in every event
    integrations=[MCPIntegration()],
)
```

Every question becomes **one trace** with this shape:

```
invoke_agent ITR Desk                  gen_ai.invoke_agent   ← conversation id, model, tool definitions, total cost
├── chat gemma4:12b                    gen_ai.chat           ← auto: tokens in/out/cached, streamed reply
├── execute_tool compare_regimes       gen_ai.execute_tool   ← arguments, result, error.type if invalid
│   └── tools/call compare_regimes     mcp.server            ← in the MCP server process, same trace id
├── chat gemma4:12b                    gen_ai.chat
└── ...
```

The root span is ours. We open it with `parent_span=None` inside a fresh isolation scope and a **new trace**, and we stamp it with the conversation id:

```python
with sentry_sdk.isolation_scope():
    sentry_sdk.new_trace()                                  # one trace per run (more on why below)
    sentry_sdk.ai.set_conversation_id(conversation_id)      # powers the Conversations view
    with sentry_sdk.start_span(
        name=f"invoke_agent {AGENT_NAME}",
        parent_span=None,                                   # outlive Django's request span while streaming
        attributes={
            "sentry.op": OP.GEN_AI_INVOKE_AGENT,
            "gen_ai.agent.name": AGENT_NAME,
            "gen_ai.request.model": MODEL,
            "gen_ai.tool.definitions": _json(toolbox.definitions),
            ...
        },
    ):
```

Where each signal shows up in Sentry:

| Signal | Where |
|---|---|
| Model calls, latency, tokens (incl. cached) | `gen_ai.chat` spans → **Dashboards → AI Agents → Models** |
| Tool calls, arguments, failures | `gen_ai.execute_tool` spans → **AI Agents → Tools** |
| Cost per run | `gen_ai.usage.*` + our `itr.cost_usd` on the root span; `itr.agent.cost` metric |
| Tool calls across processes | `mcp.server` span nested under `execute_tool`, with trace context passed in MCP `_meta` |
| Document pipeline | `itr.document.extract` → `itr.document.rules` → `chat` → `itr.document.reconcile` |
| Eval scores | `itr.eval.*` attributes on each case's trace, filterable by `itr.eval.run_id` |
| Multi-turn chats | **Conversations**, via `gen_ai.conversation.id` |

**The MCP trick:** a tool call that crosses into another process normally starts a new, disconnected trace. Our MCP client sends `sentry-trace` and `baggage` in the request's `_meta`, and a small middleware in the server continues the trace before Sentry's own MCP middleware runs. The result is one waterfall spanning two processes.

## What the Traces Showed

### 1. How the agent performs

**One real run, read back from Sentry's span data.** The question: *"Gross salary ₹16,75,000, 80C ₹1,50,000, health insurance ₹25,000, TDS ₹1,10,000. Which regime, which form, do I owe tax?"*

![Real trace waterfall, timings from Sentry](https://raw.githubusercontent.com/radhirsh/sentry_repo/main/docs/images/trace-waterfall.png)

| Signal | Value |
|---|---|
| ⏱️ Total latency | **444.9 s** (a 12B model on a laptop CPU, no GPU) |
| 🔁 Model calls / tool calls | **3 / 3** |
| 🪙 Tokens | **6,980 in / 761 out**, with **4,028** input tokens served from the prompt cache (58%) |
| 💸 Cost | **$0.00** (local open-weight model) |
| 💥 Broken tool calls | **1**, repaired on retry (see below) |
| ✅ Answer | New regime **₹1,24,800** vs old **₹2,57,400**, so it **saves ₹1,32,600**; **ITR-1**; **₹14,800** still payable after TDS. Every figure comes from the engine, and we checked them by hand. |

**Where the time actually goes:** **174 s before the first byte** of the first model call. That's prompt processing on a CPU, not generation, and you can't see it without a trace. The other big chunk is ~100 s streaming 312 output tokens in the final call.

**Across the eval suite (8 real-agent cases, one trace each):**

| Metric | Result |
|---|---|
| ✅ Pass rate | **8 / 8** |
| 🎯 Tool recall / precision / argument accuracy | **1.00 / 1.00 / 1.00** |
| ⏱️ Latency | avg **213 s**, p95 **314 s** |
| 🪙 Tokens | **31,252 in / 3,324 out**, **74% of input from cache** |
| 💸 Cost | **$0.00** |

Even the "non-tax" cases are measured. A vague question gets a **clarifying question instead of a guess**, and *"file it for me"* gets a polite refusal (*"I cannot log in to the income-tax portal or file your return"*). Both are graded.

### 2. What went wrong

The traces caught four real problems:

**💥 A broken tool call on the very first real run.** gemma4 called `compare_regimes` **without 6 required fields** (`stcg_111a`, `ltcg_112a`, `deduction_80c`, …). Without a check, the tool would have computed tax on a half-empty profile and the agent would have **confidently reported the wrong amount**. In Sentry it shows up as an `execute_tool` span with `status=error` and `error.type=invalid_tool_input`.

**🔓 A PII leak *into our own observability*.** While testing, we found a Sentry warning event that carried the **raw HTTP request body**, including an **unmasked PAN** (India's tax ID). We had masked PAN everywhere *we* wrote data, but the SDK attached the request body by itself.

**🧶 Eight eval cases, one trace.** The CLI and the eval runner run agents back to back in the same thread, so they **shared one trace id**. The whole suite showed up as a single tangled waterfall, and per-case scores were meaningless.

**✂️ Truncated traces while streaming.** The agent keeps streaming after Django's request span closes, so the trace ended long before the agent finished.

### 3. How I fixed it

| Problem | Fix | Proof in Sentry |
|---|---|---|
| Broken tool call | Strict JSON-schema validation **before any tool runs**. The exact error goes back to the model as the tool result, and gemma4 **repaired the call on its next turn**. | Error span, then a successful `execute_tool` span in the same trace |
| PII in events | `http_bodies: []` in data collection, plus a `before_send` hook that masks PAN/Aadhaar **anywhere** in an event. Re-tested with a capturing transport: **zero PANs** in any payload. | Events have no request body and masked text |
| Merged traces | `sentry_sdk.new_trace()` inside an isolation scope for **every run and every document**. | One trace per question, per upload, per eval case |
| Truncated traces | The root span opens with `parent_span=None`, so the agent **owns its trace** instead of borrowing the request's. | Complete waterfalls, even for 7-minute runs |

**A bonus "bug" in our own head:** we wrote an eval case expecting the **old** regime to win for someone with heavy deductions. The engine said the **new regime costs ₹0**, because the income falls under the ₹12 L rebate. The model reported that correctly. Because we grade against the engine and not our assumptions, the case **passed and we were the ones corrected**. We renamed the case.

## Traces and Screenshots

Everything below is a **real screenshot from our Sentry project** (`itr-desk`). No mock-ups.

**① The trace with the broken tool call (Waterfall).** One `invoke_agent ITR Desk` root, three `chat gemma4:12b` model calls, three `execute_tool` spans, and Ollama's own HTTP calls underneath. 7.42 minutes, end to end.

![Sentry trace waterfall: invoke_agent, chat, execute_tool](https://raw.githubusercontent.com/radhirsh/sentry_repo/main/docs/images/sentry-trace-broken-call.png)

**② Clicking the broken call.** Sentry shows `invalid_tool_input` and the exact message the model got back: *"input.profile is missing stcg_111a, ltcg_112a, deduction_80c, deduction_80d, deduction_80ccd_1b, deduction_80ccd_2. Fix them and call the tool again."* The **Input** tab shows the half-filled profile gemma4 actually sent. This is the bug, caught red-handed.

![Sentry span detail: invalid_tool_input with the model's actual arguments](https://raw.githubusercontent.com/radhirsh/sentry_repo/main/docs/images/sentry-trace-broken-call-detail.png)

**③ Agent Activity → Timeline.** The same run as the agent experienced it: chat (2K tokens) → 🔴 failed `compare_regimes` → chat (2.3K) → `recommend_itr_form` → ✅ repaired `compare_regimes` (1.18 kB result) → final chat (3.2K). **Broken, then repaired, all in one trace.**

![Sentry Agent Activity timeline showing the failed and repaired tool call](https://raw.githubusercontent.com/radhirsh/sentry_repo/main/docs/images/sentry-trace-agent-activity.png)

**④ Dashboards → AI Agents Overview.** Agent runs, cost, duration (avg + p95), LLM calls by model, **49,365 tokens** across the day, and tool calls broken down by tool (`compare_regimes` 8, `recommend_itr_form` 4, `get_document_fields` 2).

![Sentry AI Agents Overview dashboard](https://raw.githubusercontent.com/radhirsh/sentry_repo/main/docs/images/sentry-agents-dashboard.png)

**⑤ Every run as a row:** duration, errors, LLM calls, tool calls, total tokens and cost per trace. The `Document Parser` agent (our PDF pipeline) shows up next to `ITR Desk`, because both are traced as agents.

![Sentry AI Agents traces table](https://raw.githubusercontent.com/radhirsh/sentry_repo/main/docs/images/sentry-agents-dashboard-2.png)

**The live trace, inside the app.** The UI mirrors what Sentry records: spans, tokens and cost appear as the agent works.

![Agent running, live trace waterfall](https://raw.githubusercontent.com/radhirsh/sentry_repo/main/docs/images/ui-running.png)

**Form 16 in, fields out.** pypdf extracts the text, the rule parser and the AI parser compare notes, and each field gets a status.

![Document intake with rule vs AI cross-check](https://raw.githubusercontent.com/radhirsh/sentry_repo/main/docs/images/ui-document.png)

**The answer, every number from the engine:**

![Final answer with regime comparison](https://raw.githubusercontent.com/radhirsh/sentry_repo/main/docs/images/ui-answer.png)

## Bonus

**🗨️ Conversations.** Every span carries `gen_ai.conversation.id` (`itr_…`), so multi-turn chats replay in Sentry's Conversations view, with prompts already masked for PAN/Aadhaar.

![Sentry Explore → Agents → Conversations, one row per eval case](https://raw.githubusercontent.com/radhirsh/sentry_repo/main/docs/images/sentry-conversations.png)

Above: **Explore → Agents → Conversations.** Each eval case is its own conversation (`eval_20261210-104938-37f7_…`), and Sentry generated readable titles: *"Filing Income Tax Return on Indian Portal"* is the case where the agent correctly refuses to file for you, and *"Form 16 Tax Regime and TDS Check"* is the uploaded-document case, with its tools listed (`get_document_fields`, `compare_regimes`).

**💥 Broken tool calls: found, classified and counted.** We detect four kinds and give each its own `error.type` on the span: **invalid JSON**, **missing fields**, **wrong types**, and **tool calls written as text**. The last is a classic open-weight failure where the model writes `<tool_call>{…}` into its reply instead of actually calling the tool. That one gets `itr.tool_call_in_text` plus a Sentry warning. Every kind shows up in the UI metrics and in the eval report.

**🪙 Wasted tokens, in numbers.** Every turn resends the system prompt, the tool schemas and the history, so input tokens grow per turn: **1,816 → 2,216 → 2,948** in our real run. Across the eval suite, **23,235 of 31,252 input tokens (74%)** were repeats served from the prompt cache. On a paid API that's the first thing to optimise, and the trace shows exactly which turn is heavy. The document pipeline also records raw vs compacted characters (`itr.doc.chars_raw` / `itr.doc.chars_compact`), so we don't pay to send PDF whitespace to the model.

---

### 🧗 Honest limits (the next pitches on the climb)

It's **slow on CPU**: minutes per answer, which is exactly why we needed traces to see where the time goes. Conversations live in memory, and it runs on Django's dev server. The guardrails are production-grade: schema validation, self-repair, cost budget, step limit, PII masking and graceful fallback. For a public deployment we'd add a database-backed conversation store, a real ASGI server, authentication and a GPU or hosted model. The architecture already supports every one of those; it's one setting for the model.

**Built with:** Python · Django · Sentry Agent Tracing · Ollama (gemma4:12b) · LiteLLM · MCP · pypdf · Playwright

*If this helped you see inside your own agent, drop a ❤️ and tell me in the comments what your traces showed!* 🏔️
