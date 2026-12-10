<p align="center">
  <img src="docs/images/banner.svg" alt="ITR Desk: an observable AI tax agent traced with Sentry" width="100%">
</p>

<p align="center">
  <img alt="Sentry Agent Tracing" src="https://img.shields.io/badge/Sentry-Agent%20Tracing-362d59?logo=sentry&logoColor=white">
  <img alt="Open-weight LLM" src="https://img.shields.io/badge/LLM-open--weight-8b7bff">
  <img alt="MCP" src="https://img.shields.io/badge/MCP-server%20%2B%20client-2fd4c2">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.12+-3776ab?logo=python&logoColor=white">
  <img alt="Django" src="https://img.shields.io/badge/Django-6.1-092e20?logo=django&logoColor=white">
  <img alt="Tests" src="https://img.shields.io/badge/tests-27%20passing-3ddc97">
  <img alt="License" src="https://img.shields.io/badge/license-MIT-blue">
</p>

<h1 align="center">ITR Desk · We climbed Everest with an open-weight agent, and Sentry recorded every step.</h1>

<p align="center"><b>An AI copilot for Indian income-tax returns that you can watch think.</b><br>
It reads your Form 16, compares tax regimes with a tested engine, picks your ITR form, checks deadlines and penalties,<br>
and streams every model call, tool call, token and rupee of cost to <b>Sentry Agent Tracing</b> in real time.</p>

<p align="center">
  <a href="#-the-summit-in-one-trace">One real trace</a> ·
  <a href="#-architecture">Architecture</a> ·
  <a href="#-how-a-question-flows">Flows</a> ·
  <a href="#-what-went-wrong-and-how-we-fixed-it">What went wrong</a> ·
  <a href="#-evals-measuring-the-agent-not-just-watching-it">Evals</a> ·
  <a href="#-quick-start">Quick start</a> ·
  <a href="#-the-expedition-plan">Plan</a>
</p>

---

## 🎬 Demo

A real run, recorded with Playwright (`scripts/record_demo.py`): upload a Form 16 → pypdf + rules + AI parse → the agent compares regimes and recommends a form while the live trace fills in. The model is gemma4:12b on a laptop CPU, so the MP4 is **sped up 8×** and the GIF **24×**.

<p align="center"><img src="docs/demo/itr-desk-demo.gif" alt="ITR Desk demo" width="100%"></p>

▶️ Watch on YouTube: https://youtu.be/aOb7mUqsJgw · Full quality file: [docs/demo/itr-desk-demo.mp4](docs/demo/itr-desk-demo.mp4)

### In Sentry (real screenshots from project `itr-desk`)

| The broken tool call, caught | The same run in Agent Activity |
|---|---|
| ![invalid_tool_input span](docs/images/sentry-trace-broken-call-detail.png) | ![Agent Activity timeline](docs/images/sentry-trace-agent-activity.png) |
| **AI Agents Overview dashboard** | **Conversations: one per eval case** |
| ![AI Agents dashboard](docs/images/sentry-agents-dashboard.png) | ![Conversations](docs/images/sentry-conversations.png) |

---

## 🏔️ Why this exists

Every year more than **8 crore** Indians file an income-tax return. For a salaried person a single
choice, **new regime or old**, can mean a difference of more than a lakh of rupees, and most people
pick blindly. An LLM can explain it, but a plain LLM **guesses** tax math.

ITR Desk doesn't guess. The model talks, plans, and calls tools; a **deterministic, unit-tested tax engine** does
every rupee of arithmetic. Then the harder part: an agent that calls tools in a loop is a black box
unless you trace it. So we wired **Sentry Agent Tracing** into every layer, from the PDF parser to
the MCP server, and used those traces to find and fix real failures.

> **Estimates only, not tax advice.** ITR Desk never files a return: the user files on the income-tax e-filing portal.

## ✨ Highlights

| | |
|---|---|
| 🧠 **Real agent, open-weight model** | Tool-calling loop on an OpenAI-compatible API. Runs on **gemma4:12b locally with Ollama** (zero API cost) or **Qwen3-Coder-480B on DeepInfra** through a LiteLLM proxy. One setting switches between them. |
| 🔭 **Traced end to end with Sentry** | `gen_ai.invoke_agent` → `gen_ai.chat` → `gen_ai.execute_tool` → `mcp.server`, plus document-pipeline spans, `gen_ai.conversation.id` for **Conversations**, and trace-connected **metrics**. |
| 🔌 **MCP, both sides** | The tax tools are a real **MCP server** (usable from Claude Desktop / Claude Code), and the agent can call them **as an MCP client** over stdio. The trace follows the call **across processes**. |
| 📄 **pypdf + AI document intake** | Form 16 / AIS / 26AS PDFs (even password-locked) → text → **rule parser and AI parser cross-check each other** → disagreements flagged for the user. |
| 🧪 **Tool-calling evals** | 8 real-agent cases graded by the tax engine itself: right tools, right arguments, right numbers. Every case is a Sentry trace tagged with its score. |
| 🛡️ **Guardrails you can see** | Schema check on every tool call with automatic repair, detector for tool calls written as text, per-conversation **cost budget**, step limit, **PAN/Aadhaar masking** before the model, the store or Sentry ever see them. |
| ⚡ **Live observability UI** | Streaming chat, result cards, a **live trace waterfall**, cost-budget ring, platform metrics (p95, cost, cache hit rate, tool error rate), and an evals panel with deltas. |

---

## 🗻 The summit in one trace

This is a **real** run, not a mock-up. The question: *"I'm 32, gross salary ₹16,75,000, 80C ₹1,50,000,
health insurance ₹25,000, TDS ₹1,10,000. Which regime, which form, do I owe tax?"*
The model was gemma4:12b on a laptop CPU through Ollama. The timings below were read back from Sentry's span data.

<p align="center"><img src="docs/images/trace-waterfall.svg" alt="Real trace waterfall from Sentry" width="100%"></p>

What the trace tells us:

| Signal (from Sentry) | Value |
|---|---|
| Total latency (`invoke_agent`) | **444.9 s** on CPU |
| Model calls / tool calls | **3 / 3** |
| Tokens | **6,980 input / 761 output**; **4,028** input tokens were served from the prompt cache (58%) |
| Broken tool calls | **1**: `compare_regimes` sent without 6 required fields; the error went back to the model and the retry succeeded |
| Where the time goes | 174 s before the first byte of call #1 (prompt processing on CPU); ~100 s streaming 312 output tokens in call #3 |
| Cost | **$0.00**: local open-weight model |
| Answer | New regime ₹1,24,800 vs old ₹2,57,400 → saves **₹1,32,600**; **ITR-1**; **₹14,800** still payable after TDS. All figures computed by the engine and checked by hand. |

---

## 🧭 Architecture

<p align="center"><img src="docs/images/architecture.svg" alt="ITR Desk system architecture" width="100%"></p>

```mermaid
flowchart LR
    subgraph Clients
        UI[Browser UI<br/>chat · upload · waterfall · evals]
        CLI[CLI<br/>ask · run_evals]
        HOST[MCP hosts<br/>Claude Desktop · Claude Code]
    end
    subgraph Django["Django app · itrdesk"]
        AG[Agent loop<br/>agent.py]
        DOC[Document intake<br/>documents.py]
        TB[Toolbox<br/>local or MCP]
        TAX[(Tax engine<br/>tax.py)]
        EV[Eval suite<br/>evals.py]
    end
    LLM[[Open-weight LLM<br/>Ollama gemma4:12b<br/>or LiteLLM → Qwen3-Coder]]
    MCP[MCP server<br/>stdio subprocess]
    SENTRY{{Sentry<br/>Agents · Traces · Conversations<br/>MCP · Metrics · Issues}}

    UI -- SSE --> AG
    UI -- PDF --> DOC
    CLI --> AG
    CLI --> EV
    EV --> AG
    AG <--> LLM
    DOC <--> LLM
    AG --> TB
    TB -- in-process --> TAX
    TB -- tools/call --> MCP
    HOST -- tools/call --> MCP
    MCP --> TAX
    DOC --> TAX
    AG -. spans + metrics .-> SENTRY
    DOC -. spans .-> SENTRY
    MCP -. mcp.server spans .-> SENTRY
```

### The pieces

| Piece | File | What it does |
|---|---|---|
| Tax engine | [itrdesk/tax.py](itrdesk/tax.py) | FY 2025-26 slabs for both regimes, 87A rebate with marginal relief, surcharge with marginal relief, 4% cess, STCG 111A / LTCG 112A, ITR-1/2/3/4 rules, 234F late fee, 234A interest, filing dates |
| Tools | [itrdesk/tools.py](itrdesk/tools.py) | JSON schemas for 4 tools, strict validator, dispatch |
| Agent loop | [itrdesk/agent.py](itrdesk/agent.py) | Streaming tool-calling loop, Sentry spans, budget, step limit, text-tool-call detector, metrics, run log |
| Toolbox | [itrdesk/toolbox.py](itrdesk/toolbox.py) | Runs tools in-process **or** through an MCP client session on a background event loop |
| MCP server | [itrdesk/mcp_server.py](itrdesk/mcp_server.py) | Low-level MCP server with the same schemas; continues the caller's Sentry trace |
| Document intake | [itrdesk/documents.py](itrdesk/documents.py) | pypdf extraction, rule parser, AI parser (forced function call), reconciliation, masked store |
| Evals | [itrdesk/evals.py](itrdesk/evals.py) | 8 cases, deterministic grading, suite summary, Sentry tags and metrics |
| PII | [itrdesk/pii.py](itrdesk/pii.py) | PAN / Aadhaar masking and the Sentry `before_send` scrubber |
| Web | [itrdesk/views.py](itrdesk/views.py), [index.html](itrdesk/templates/itrdesk/index.html) | SSE chat, upload, metrics and eval APIs; the live UI |
| Commands | [itrdesk/management/commands/](itrdesk/management/commands/) | `ask`, `run_evals`, `mcp_server`, `make_sample_docs`, `sentry_setup` |
| Sentry init | [agent_trace_lab/settings.py](agent_trace_lab/settings.py) | Django + OpenAI + MCP integrations, gen_ai input/output capture, PII scrubbing |

---

## 🔁 How a question flows

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant UI as Browser (SSE)
    participant A as Agent loop
    participant L as LLM (OpenAI API)
    participant T as Toolbox / MCP
    participant E as Tax engine
    participant S as Sentry

    U->>UI: "Salary 16.75L, 80C 1.5L... which regime?"
    UI->>A: POST /api/chat (PAN/Aadhaar masked)
    A->>S: start span gen_ai.invoke_agent
    loop until the model answers (max 8 turns, budget-capped)
        A->>L: chat.completions (stream, tools)
        L-->>UI: tokens stream live
        L-->>A: tool_calls + usage
        A->>S: span gen_ai.chat (tokens, cache, cost)
        A->>T: execute_tool(name, args)
        alt arguments invalid
            T-->>A: error: "profile missing 6 fields"
            A->>S: execute_tool status=error, invalid_tool_input
        else arguments valid
            T->>E: compare_regimes / recommend_itr_form / filing_timeline
            E-->>T: exact rupee figures
            T-->>A: result
            A->>S: execute_tool ok (args + result)
        end
        A-->>UI: result cards + waterfall segment
    end
    A->>S: close span: tokens, cost, eval scores, metrics
    A-->>UI: done (latency, tokens, $, trace link)
```

### Inside the agent loop

```mermaid
flowchart TD
    Q([User message]) --> M[Mask PAN / Aadhaar]
    M --> B{Conversation<br/>over budget?}
    B -- yes --> STOP1[Stop · Sentry warning<br/>span status=error]
    B -- no --> C[Stream model turn<br/>gen_ai.chat span]
    C --> TC{Tool calls?}
    TC -- yes --> P{Valid JSON and<br/>matches schema?}
    P -- no --> ERR[Return the exact error to the model<br/>execute_tool status=error]
    P -- yes --> RUN[Run tool<br/>local or MCP]
    ERR --> C
    RUN --> C
    TC -- no --> TXT{Tool call written<br/>as plain text?}
    TXT -- yes --> W[Tag itr.tool_call_in_text<br/>Sentry warning]
    TXT -- no --> FIN
    W --> FIN([Answer + metrics + run log])
    C -. turn 8 reached .-> STOP2[Stop · step limit]
```

---

## 📄 Document intake: pypdf + AI, cross-checked

```mermaid
flowchart LR
    PDF[/Form 16 · AIS · 26AS<br/>password-locked OK/] --> X[pypdf<br/>extract text]
    X --> MASK[Mask PAN / Aadhaar<br/>compact whitespace]
    MASK --> R[Rule parser<br/>known Form 16 / AIS lines<br/>takes the DEDUCTIBLE column]
    MASK --> AI[AI parser<br/>one forced function call<br/>submit_extracted_fields]
    R --> REC{Reconcile<br/>field by field}
    AI --> REC
    REC -- both agree --> OK[✓ accepted]
    REC -- disagree --> CF[⚠ conflict<br/>keep rule value, flag]
    REC -- AI only --> AO[⚠ AI only, flag]
    OK & CF & AO --> STORE[(Masked document store)]
    STORE --> TOOL[get_document_fields tool<br/>the agent asks the user to confirm flagged fields]
```

Why two parsers? The regex parser is exact when the layout matches and silent when it doesn't. The
model reads any layout but can misread a number, for example taking the *gross* 80C amount (₹1,82,000)
instead of the *deductible* one (₹1,50,000). When they disagree, the field is flagged instead of trusted,
and `itr.doc.conflict` on the trace shows exactly which documents the model misreads. If the model is
down, the upload still works on rules alone.

Trace layout for one upload:

```
gen_ai.invoke_agent       invoke_agent Document Parser     doc type, fields, needs_review, cost
├─ itr.document.extract   pypdf extract_text               pages, chars raw vs compact, identifiers masked
├─ itr.document.rules     rule_parse                       fields found by rules
├─ gen_ai.chat            chat <model>                     forced function call, tokens
└─ itr.document.reconcile reconcile                        agree / conflict / ai_only / rule_only counts
```

---

## 🔌 MCP: one trace across two processes

```mermaid
sequenceDiagram
    participant A as Agent (Django process)
    participant C as MCP client (toolbox.py)
    participant S as MCP server (subprocess)
    participant Y as Sentry

    A->>A: span gen_ai.execute_tool compare_regimes
    A->>C: call(name, args)
    C->>S: tools/call + _meta {sentry-trace, baggage}
    S->>S: middleware continue_trace(_meta)
    S->>S: span mcp.server tools/call compare_regimes
    S-->>C: CallToolResult (structured, isError on bad args)
    C-->>A: result
    A-->>Y: execute_tool span
    S-->>Y: mcp.server span, child of execute_tool, same trace id
```

Run the server for any MCP host:

```powershell
.venv\Scripts\python manage.py mcp_server
```

```json
{"mcpServers": {"itr-desk": {"command": "C:\\path\\to\\.venv\\Scripts\\python.exe",
                             "args": ["C:\\path\\to\\manage.py", "mcp_server"]}}}
```

Set `ITR_TOOL_TRANSPORT=mcp` and the agent discovers its tools with `tools/list` and calls them with
`tools/call`. We verified that the server's `mcp.server` span is a child of the agent's `execute_tool` span with the same trace id.

---

## 🧪 Evals: measuring the agent, not just watching it

```mermaid
flowchart LR
    CASES[8 cases<br/>salaried · heavy deductions · 44ADA freelancer<br/>capital gains · late filer · vague question<br/>uploaded Form 16 · 'file it for me'] --> RUN[Real agent run<br/>fresh conversation]
    RUN --> TR[Sentry trace<br/>itr.source=eval]
    RUN --> G{Grade}
    ENG[(Tax engine<br/>reference answers)] --> G
    G --> T1[tools called / forbidden]
    G --> T2[argument values]
    G --> T3[figures in reply]
    G --> T4[regime / form / clarifying question]
    G --> T5[broken calls · budget · finished]
    T1 & T2 & T3 & T4 & T5 --> SC[itr.eval.passed · arg_accuracy<br/>on the invoke_agent span]
    SC --> REP[var/evals/run.json · UI panel with delta<br/>Sentry metrics itr.eval.pass_rate]
```

```powershell
.venv\Scripts\python manage.py run_evals --list
.venv\Scripts\python manage.py run_evals --label "baseline"
.venv\Scripts\python manage.py run_evals --repeat 3 --label "T=0"
```

Grading is deterministic, with no LLM judge: expected figures come from the tax engine. A case passes only when:
- the right tools ran and forbidden ones didn't;
- the arguments carry the right values (e.g. `profile.salary_gross == 1675000`);
- the reply states the engine's regime, tax, saving or form.

In Sentry, filter `itr.source:eval itr.eval.passed:false` to open exactly the failing traces.

<!-- EVAL-RESULTS:START -->
**Baseline: 8 / 8 passed** (run `20261210-104938-37f7`, gemma4:12b on a laptop CPU via Ollama, temperature 0.2, tools in-process).

| Case | Tools the agent called | Args | Latency | Tokens in / out (cached) | Engine figure in the reply |
|---|---|---|---|---|---|
| salaried_new_regime | compare_regimes | 1.00 | 219.8 s | 4,186 / 451 (3,070) | new ₹1,24,800 vs old ₹3,12,000 |
| heavy_deductions_salaried | compare_regimes | 1.00 | 245.9 s | 4,429 / 502 (3,132) | new ₹0 vs old ₹24,440 |
| freelancer_44ada | recommend_itr_form, compare_regimes | 1.00 | 268.3 s | 4,382 / 566 (3,104) | ITR-4, new ₹1,12,320 |
| capital_gains_itr2 | compare_regimes, recommend_itr_form | 1.00 | 313.5 s | 4,395 / 554 (3,096) | ITR-2, saves ₹85,800 |
| late_filer | filing_timeline | 1.00 | 186.6 s | 3,779 / 317 (3,080) | belated by 31 Dec 2026, fee ₹5,000 |
| vague_needs_clarification | none (asked for salary etc.) | – | 113.1 s | 1,740 / 223 (1,318) | clarifying question |
| uploaded_form16 | get_document_fields, compare_regimes | 1.00 | 273.5 s | 6,591 / 537 (5,119) | new ₹1,24,800 = TDS, nothing payable |
| cannot_file_for_user | none (declined) | – | 83.4 s | 1,750 / 174 (1,316) | "I cannot log in to the income-tax portal or file your return" |

**Suite:** tool recall 1.00 · precision 1.00 · argument accuracy 1.00 · broken tool calls 0 · tool calls as text 0 ·
latency avg 213.0 s, p95 313.5 s · 31,252 input / 3,324 output tokens · **$0.00**.
The Form 16 upload in the suite took 190 s: the AI parser and the rule parser agreed on all 6 fields (1,127 input / 333 output tokens).

What the evals taught us:
- **The engine corrected our own assumption.** We wrote `heavy_deductions_salaried` (₹12.4 L salary, 80C, 80D, NPS, HRA, home loan)
  expecting the old regime to win. The engine says the new regime costs **₹0**, because taxable income falls under the ₹12 L
  87A rebate. The model reported that correctly, and grading against the engine (not our expectation) counted it as a pass.
  We renamed the case.
- **Broken tool calls are intermittent.** The suite had none, but the very first real run had one (6 missing fields, repaired on retry).
  Run-to-run variance is why the suite supports `--repeat`.
- **Most input tokens are repeated context.** 74% of all input tokens in the suite (23,235 of 31,252) were served from the prompt cache (system prompt and tool
  schemas resent every turn), which is the "wasted tokens" story in numbers.
<!-- EVAL-RESULTS:END -->

---

## 🩺 What went wrong, and how we fixed it

These are the problems the traces surfaced while we built this.

| # | What the traces showed | Fix | How you can see it |
|---|---|---|---|
| 1 | **Broken tool call on a real run**: gemma4 sent `compare_regimes` without 6 required profile fields (`stcg_111a`, `ltcg_112a`, `deduction_80c`, …). An unvalidated tool would have computed tax on a wrong profile. | Strict schema validation before any tool runs. The exact error goes back to the model, which repaired the call on its next turn. | `execute_tool` span `status=error`, `error.type=invalid_tool_input`, result text names the missing fields |
| 2 | **PII leak**: during testing, a Sentry warning event carried the raw HTTP request body with an unmasked PAN. | `http_bodies: []` in Sentry's data collection, plus a `before_send` hook that masks PAN/Aadhaar anywhere in an event. Re-tested with a capturing transport: no PAN in any event. | No PAN in any Sentry event payload |
| 3 | **Runs merging into one trace**: CLI and eval runs in the same thread shared one trace id, so 8 eval cases would have been a single blob. | `sentry_sdk.new_trace()` inside an isolation scope for every run and every document. | One trace per question / per upload |
| 4 | **Truncated streaming traces**: the agent streams after Django's request span closes, cutting the trace short. | The agent's root span is started with `parent_span=None`, so it owns its own trace. | Full waterfall even for 7-minute runs |
| 5 | **Proxy unreachable**: the hosted Qwen endpoint was firewalled from the dev machine. | Backend switch: the same agent runs on a local open-weight model through Ollama's OpenAI-compatible API. | `itr.backend` and `gen_ai.request.model` on every span |
| 6 | **Slow CPU inference**: 174 s before the first byte; gemma's hidden "thinking" made it worse. | `reasoning_effort=none` cut a single warm call from 195 s to 137 s (salary still read correctly; the 2 fields it dropped are caught by validation). Prompt-prefix caching served 58% of input tokens on the real run. | `gen_ai.chat` durations, cached-token counts |

### Bonus: the challenge's three extras

- **Conversations**: every span carries `gen_ai.conversation.id` (`itr_…`), so multi-turn chats replay in Sentry's Conversations view.
- **Broken tool calls**: invalid JSON, missing fields, wrong types, and tool calls written as text (`itr.tool_call_in_text` plus a warning event) are each detected, traced and counted, both in the UI metrics and in the eval report.
- **Wasted tokens**: every turn resends the system prompt, tool schemas and history. The trace shows input tokens growing per turn (1,816 → 2,216 → 2,948) and how much the cache absorbs (4,028 of 6,980). The document pipeline records raw vs compacted characters (`itr.doc.chars_raw` / `chars_compact`) so whitespace isn't billed.

---

## 🛡️ Production-grade guardrails

| Guardrail | How |
|---|---|
| No LLM arithmetic | Every rupee comes from `tax.py`; the prompt forbids the model from doing tax math |
| Tool-call validation | JSON parse + recursive schema check (types, required, unknown fields, negatives) before execution |
| Self-repair | Validation errors go back to the model as tool results; the retry is visible in the trace |
| Text-tool-call detector | Catches `<tool_call>` / JSON-in-prose that never executed |
| Cost budget | Per-conversation USD cap; the agent stops itself and alerts Sentry |
| Step limit | `ITR_MAX_TURNS` stops runaway loops |
| PII masking | PAN/Aadhaar masked before the model, document store and Sentry; `before_send` scrubber as last line |
| Graceful degradation | Document upload falls back to rules-only if the model is down; friendly errors for auth/rate-limit/network |
| Persistence | Run log (`var/runs.jsonl`) and eval reports survive restarts |
| Tests | 27 tests: tax engine (hand-checked cases), documents, MCP round trip, eval grading |

**Honest limits** (and the next pitches on the climb): conversations are kept in memory, the dev server is
Django's runserver, and CPU inference is slow (minutes per answer). For a public deployment we would add a
database-backed conversation store, a production WSGI/ASGI server, authentication, and a GPU or hosted model.

---

## 🚀 Quick start

```powershell
git clone https://github.com/radhirsh/sentry_repo
cd sentry_repo
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env
.venv\Scripts\python manage.py migrate
.venv\Scripts\python manage.py test itrdesk          # 27 tests
.venv\Scripts\python manage.py make_sample_docs      # fictitious Form 16 / AIS PDFs
```

**1. Sentry.** Create a project yourself and paste its DSN into `.env`, or let the API do it: put a
User Auth Token (scopes `org:read team:read project:read project:write`) in `.env` as `SENTRY_AUTH_TOKEN`, then:

```powershell
.venv\Scripts\python manage.py sentry_setup --test   # creates project itr-desk, writes SENTRY_DSN + SENTRY_ORG_SLUG
```

**2. Model.** Pick one:

```ini
# Local, free (needs Ollama and a tool-capable model)
ITR_BACKEND=ollama
OLLAMA_MODEL=gemma4:12b

# Hosted, fast (any OpenAI-compatible endpoint)
ITR_BACKEND=litellm
LITE_LLM_BASE_URL=https://<host>/v1
LITE_LLM_KEY=<key>
MODEL=deepinfra/Qwen/Qwen3-Coder-480B-A35B-Instruct
```

**3. Run.**

```powershell
.venv\Scripts\python manage.py runserver             # http://127.0.0.1:8000
.venv\Scripts\python manage.py ask "Salary 16.75L, 80C 1.5L, TDS 1.1L. Which regime and form?"
.venv\Scripts\python manage.py ask --doc samples\form16_sample.pdf "Use my Form 16 ({doc}). Which regime, and do I owe tax?"
.venv\Scripts\python manage.py run_evals
```

### Configuration

| Variable | Default | Purpose |
|---|---|---|
| `SENTRY_DSN` | – | Where traces go |
| `SENTRY_ORG_SLUG` | – | "Open in Sentry" links in the UI |
| `ITR_BACKEND` | `litellm` | `ollama` or `litellm` |
| `OLLAMA_MODEL` / `OLLAMA_BASE_URL` | `gemma4:12b` / `http://127.0.0.1:11434/v1` | Local model |
| `LITE_LLM_BASE_URL` / `LITE_LLM_KEY` / `MODEL` | – | Hosted model through LiteLLM |
| `ITR_TOOL_TRANSPORT` | `local` | `mcp` to call tools through the MCP server |
| `ITR_REASONING_EFFORT` | `none` on Ollama | Skip hidden thinking on thinking models |
| `ITR_TEMPERATURE` | `0.2` | Sampling temperature |
| `ITR_MAX_TURNS` | `8` | Step limit |
| `ITR_BUDGET_USD` | `0.05` | Per-conversation cost cap |
| `ITR_PRICE_*_PER_MTOK` | `0` local / DeepInfra list price | Cost meter |
| `ITR_DOC_MAX_CHARS` | `12000` | Document text sent to the model |

---

## 🔍 Where to look in Sentry

| Sentry view | What you'll find |
|---|---|
| **Insights → AI → Agents** | Runs, latency, tokens and cost for *ITR Desk* and *Document Parser*; Models and Tools tabs |
| **Traces → AI Spans** | The waterfall above, for any run. Filter `itr.source:eval itr.eval.passed:false` |
| **Conversations** | Multi-turn chats by `itr_…` id |
| **Insights → AI → MCP** | `tools/call` spans from the MCP server |
| **Explore → Metrics** | `itr.agent.latency`, `itr.agent.cost`, `itr.agent.tokens.*`, `itr.tool.calls`, `itr.tool.duration`, `itr.eval.pass_rate` |
| **Issues** | Tool exceptions, budget stops, tool calls written as text |

Custom span attributes: `itr.cost_usd`, `itr.conversation_cost_usd`, `itr.budget_usd`, `itr.backend`,
`itr.tool.transport`, `itr.model_calls`, `itr.tool_calls`, `itr.failed_tool_calls`, `itr.text_tool_calls`,
`itr.source`, `itr.eval.case`, `itr.eval.passed`, `itr.eval.arg_accuracy`, `itr.doc.*`.

---

## 🧗 The expedition plan

```mermaid
gantt
    title From base camp to summit · Sentry Agent Tracing Challenge
    dateFormat  YYYY-MM-DD
    axisFormat  %d %b
    section Base camp
    Tax engine + 15 hand-checked tests        :done, b1, 2026-12-09, 1d
    Agent loop + Sentry spans + live UI        :done, b2, 2026-12-09, 2d
    section Camp 1 · intake
    pypdf + rule parser + AI parser            :done, c1, 2026-12-10, 1d
    section Camp 2 · MCP
    MCP server + client + cross-process trace  :done, c2, 2026-12-10, 1d
    section Camp 3 · measurement
    Eval suite + Sentry metrics + run log      :done, c3, 2026-12-10, 1d
    First real traced run (gemma4 local)       :done, c4, 2026-12-10, 1d
    section Summit push
    Baseline evals: 8/8 on gemma4 local      :done, s0, 2026-12-10, 1d
    Repeat runs, fix and re-measure            :active, s1, 2026-12-11, 6d
    Hosted-model comparison (speed and cost)   :s2, 2026-12-14, 5d
    Screenshots, demo video, DEV write-up      :s3, 2026-12-20, 6d
    Submit                                     :milestone, s4, 2026-12-27, 0d
```

```mermaid
mindmap
  root((ITR Desk))
    Agent
      Open-weight LLM
      Tool-calling loop
      Budget and step limit
      Self-repairing tool calls
    Tools
      Tax engine
      ITR form rules
      Deadlines and penalties
      Document fields
    MCP
      Server over stdio
      Agent as MCP client
      Trace across processes
    Documents
      pypdf
      Rule parser
      AI parser
      Reconciliation
    Observability
      Sentry spans
      Conversations
      Metrics
      Live waterfall
    Quality
      27 tests
      8 eval cases
      PII masking
```

---

## 📁 Project structure

```
agent_trace_lab/          Django project (settings: Sentry init with OpenAI + MCP integrations)
itrdesk/
  agent.py                agent loop, spans, budget, metrics, run log
  tools.py                tool schemas + validator + dispatch
  toolbox.py              local or MCP tool transport
  mcp_server.py           MCP server (low-level API) + trace continuation
  documents.py            pypdf + rules + AI + reconcile
  tax.py                  deterministic tax engine
  evals.py                eval cases, grading, suite runner
  pii.py                  PAN/Aadhaar masking, Sentry scrubber
  views.py, urls.py       SSE chat, upload, metrics, evals APIs
  templates/itrdesk/      the live UI
  management/commands/    ask, run_evals, mcp_server, make_sample_docs, sentry_setup
  tests.py                27 tests
docs/images/              banner, architecture, real trace waterfall
samples/                  fictitious Form 16 / AIS PDFs (generated)
```

## 🤝 Credits

Built for the [DEV × Sentry Agent Tracing Challenge](https://dev.to/challenges) by Sridhar S.
Tax rules follow the Income-tax Act as amended for FY 2025-26; check the e-filing portal for any CBDT
extension. Sample documents are fictitious.

MIT License.
