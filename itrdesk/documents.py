"""Tax-document intake: PDF text extraction (pypdf), rule parsing, AI parsing, reconciliation.

One upload is one Sentry trace:

    gen_ai.invoke_agent  "invoke_agent Document Parser"
    ├─ itr.document.extract   pypdf text extraction (pages, chars, ms)
    ├─ itr.document.rules     regex parser for Form 16 / AIS / capital-gains statements
    ├─ gen_ai.chat            the LLM reads the masked text and calls submit_extracted_fields
    │                         (Sentry OpenAI integration, auto)
    └─ itr.document.reconcile rule vs AI values: agree / conflict / ai_only / rule_only

Two parsers on purpose: the regex parser is exact when the layout matches and silent when it
doesn't, and the model handles any layout but can misread a number. Where they disagree the
field is flagged for the user to review, and the disagreement count is a span attribute, so
Sentry shows which documents the AI misreads.

Only masked text is stored or sent to the model: PAN and Aadhaar are masked before either.
"""

import io
import json
import os
import re
import time
import uuid
from pathlib import Path

import sentry_sdk
from sentry_sdk.consts import OP

from .pii import mask_identifiers

STORE = Path(os.environ.get("ITR_DOC_STORE", Path(__file__).resolve().parent.parent / "var" / "documents"))
MAX_PDF_BYTES = 10 * 1024 * 1024
MAX_PAGES = 30
MAX_MODEL_CHARS = int(os.environ.get("ITR_DOC_MAX_CHARS", "12000"))
PARSER_NAME = "Document Parser"

# Fields a document can supply (a subset of tax.PROFILE_FIELDS).
DOC_FIELDS = {
    "salary_gross": "Gross salary u/s 17(1)+17(2)+17(3) (Form 16 Part B)",
    "hra_exemption": "HRA exempt u/s 10(13A)",
    "deduction_80c": "Deduction u/s 80C (incl. 80CCC, 80CCD(1))",
    "deduction_80d": "Deduction u/s 80D",
    "deduction_80ccd_1b": "Deduction u/s 80CCD(1B)",
    "deduction_80ccd_2": "Employer NPS u/s 80CCD(2)",
    "home_loan_interest": "Interest on housing loan u/s 24(b)",
    "other_income": "Interest, dividends and other income",
    "stcg_111a": "Short-term gains on listed equity (111A)",
    "ltcg_112a": "Long-term gains on listed equity (112A)",
    "tds_paid": "Total tax deducted at source",
}
DOC_TYPES = ["form16", "ais", "form26as", "capital_gains_statement", "other"]


class DocumentError(ValueError):
    """The upload can't be read (not a PDF, encrypted, no text, too large)."""


# ---------------------------------------------------------------- extraction

def extract_text(pdf_bytes: bytes, password: str | None = None) -> tuple[str, int]:
    """Return (text, page_count). Raises DocumentError with a message fit for the user."""
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    if len(pdf_bytes) > MAX_PDF_BYTES:
        raise DocumentError("The file is larger than 10 MB.")
    if not pdf_bytes.startswith(b"%PDF"):
        raise DocumentError("That file is not a PDF.")
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        if reader.is_encrypted:
            # Form 16 and AIS PDFs are usually locked with PAN (lower case) + date of birth.
            if not password or not reader.decrypt(password):
                raise DocumentError("This PDF is password-protected. Enter its password "
                                    "(for AIS: PAN in lower case followed by date of birth as DDMMYYYY).")
        pages = reader.pages[:MAX_PAGES]
        text = "\n".join((p.extract_text() or "") for p in pages)
    except DocumentError:
        raise
    except (PdfReadError, ValueError, KeyError) as exc:
        raise DocumentError(f"Could not read the PDF ({type(exc).__name__}).") from None
    if len(text.strip()) < 40:
        raise DocumentError("No text found in the PDF. It may be a scanned image; upload the digital copy "
                            "from TRACES or the e-filing portal.")
    return text, len(reader.pages)


def compact(text: str) -> str:
    """Collapse the whitespace pypdf leaves behind, so the model isn't billed for it."""
    lines = (re.sub(r"[ \t ]+", " ", ln).strip() for ln in text.splitlines())
    return "\n".join(ln for ln in lines if ln)


# ---------------------------------------------------------------- rule parser

_AMT = r"(?<![\w.])(?:Rs\.?\s*|INR\s*|₹\s*)?([0-9]{1,3}(?:,[0-9]{2,3})+(?:\.\d{1,2})?|[0-9]+(?:\.\d{1,2})?)(?![\w%])"

# (field, label). The amount is taken from the rest of the label's line: the LAST amount, because
# Form 16 Part B prints "gross amount  deductible amount" for Chapter VI-A and the figure that
# counts is the last one. The first label that matches wins. Labels follow Form 16 / AIS wording.
_RULES: list[tuple[str, str]] = [
    ("salary_gross", r"Total\s+amount\s+of\s+salary\s+received\s+from\s+current\s+employer"),
    ("salary_gross", r"Salary\s+as\s+per\s+provisions\s+contained\s+in\s+section\s+17\s*\(1\)"),
    ("salary_gross", r"Gross\s+Salary"),
    ("hra_exemption", r"House\s+rent\s+allowance(?:\s+under\s+section\s+10\s*\(13A\))?"),
    ("deduction_80ccd_1b", r"80CCD\s*\(1B\)"),
    ("deduction_80ccd_2", r"80CCD\s*\(2\)"),
    ("deduction_80c", r"section\s+80C(?![CDGU\w])"),
    ("deduction_80d", r"section\s+80D(?![\w])"),
    ("home_loan_interest", r"(?:Interest\s+on\s+(?:housing|home)\s+loan|section\s+24\s*\(b\))"),
    ("tds_paid", r"(?:Total\s+tax\s+deducted(?:\s+at\s+source)?|Total\s+TDS)"),
    ("stcg_111a", r"Short[\s-]+term\s+capital\s+gains?[^\n]{0,40}?111A\)?"),
    ("ltcg_112a", r"Long[\s-]+term\s+capital\s+gains?[^\n]{0,40}?112A\)?"),
]
# AIS "other sources" lines; all of them are added up into other_income.
_OTHER_INCOME = r"(?:Interest\s+from\s+(?:savings\s+bank|savings|deposits?|fixed\s+deposits?)|Dividends?)\b"


def _num(s: str) -> float:
    v = float(s.replace(",", ""))
    return int(v) if v.is_integer() else v


def _amount_after(text: str, m: re.Match) -> float | None:
    end = text.find("\n", m.end())
    rest = text[m.end(): end if end != -1 else len(text)]
    amounts = re.findall(_AMT, rest)
    return _num(amounts[-1]) if amounts else None


def _line(text: str, m: re.Match) -> str:
    start = text.rfind("\n", 0, m.start()) + 1
    end = text.find("\n", m.end())
    return text[start: end if end != -1 else len(text)].strip()[:160]


def detect_doc_type(text: str) -> str:
    t = text.lower()
    if "form no. 16" in t or "form 16" in t or "certificate under section 203" in t:
        return "form16"
    if "annual information statement" in t or re.search(r"\bais\b", t):
        return "ais"
    if "26as" in t:
        return "form26as"
    if "capital gain" in t:
        return "capital_gains_statement"
    return "other"


def rule_parse(text: str) -> dict:
    """Regex parse. Returns {"doc_type", "assessment_year", "fields": {field: value}, "evidence": {...}}."""
    fields, evidence = {}, {}
    for field, label in _RULES:
        if field in fields:
            continue
        for m in re.finditer(label, text, re.IGNORECASE):
            value = _amount_after(text, m)
            if value is not None:
                fields[field], evidence[field] = value, _line(text, m)
                break
    other = [(m, _amount_after(text, m)) for m in re.finditer(_OTHER_INCOME, text, re.IGNORECASE)]
    other = [(m, v) for m, v in other if v is not None]
    if other:
        fields["other_income"] = sum(v for _, v in other)
        evidence["other_income"] = " | ".join(_line(text, m) for m, _ in other)[:240]
    ay = re.search(r"(?:Assessment\s+Year|A\.?Y\.?)\s*[:\-]?\s*(20\d\d\s*-\s*\d{2,4})", text, re.IGNORECASE)
    return {"doc_type": detect_doc_type(text), "assessment_year": ay.group(1).replace(" ", "") if ay else None,
            "fields": fields, "evidence": evidence}


# ---------------------------------------------------------------- AI parser

EXTRACT_TOOL = {
    "type": "function",
    "function": {
        "name": "submit_extracted_fields",
        "description": "Submit the figures read from an Indian tax document. Omit any field the document does not "
                       "state; never estimate or compute a value.",
        "parameters": {
            "type": "object",
            "properties": {
                "doc_type": {"type": "string", "enum": DOC_TYPES},
                "assessment_year": {"type": "string", "description": "e.g. 2026-27, as printed. Empty if absent."},
                "fields": {
                    "type": "object",
                    "properties": {k: {"type": "number", "description": v} for k, v in DOC_FIELDS.items()},
                    "additionalProperties": False,
                },
                "evidence": {
                    "type": "object",
                    "description": "For each field you filled, the short line of document text it came from.",
                    "additionalProperties": {"type": "string"},
                },
            },
            "required": ["doc_type", "fields"],
            "additionalProperties": False,
        },
    },
}

EXTRACT_PROMPT = """You read Indian income-tax documents (Form 16, AIS, Form 26AS, broker capital-gains \
statements) and extract annual rupee amounts. Call submit_extracted_fields exactly once. Copy numbers \
exactly as printed (no commas), only for fields the document actually states. For Form 16 use Part B: \
gross salary is the total under section 17(1), 17(2) and 17(3); deductions are the amounts allowed \
under Chapter VI-A (the deductible column, not the gross); tds_paid is the total tax deducted. Do not \
add anything up yourself except where the document only gives the parts of gross salary."""


def _validate_ai(args) -> dict:
    if not isinstance(args, dict) or not isinstance(args.get("fields"), dict):
        raise ValueError("fields missing")
    fields = {}
    for k, v in args["fields"].items():
        if k not in DOC_FIELDS:
            continue  # ignore unknown keys rather than fail the whole parse
        if isinstance(v, str):
            v = v.replace(",", "").replace("₹", "").strip()
            v = float(v) if re.fullmatch(r"\d+(\.\d+)?", v) else None
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
            raise ValueError(f"fields.{k} is not a non-negative number")
        fields[k] = int(v) if float(v).is_integer() else v
    doc_type = args.get("doc_type") if args.get("doc_type") in DOC_TYPES else "other"
    ev = args.get("evidence") if isinstance(args.get("evidence"), dict) else {}
    return {"doc_type": doc_type, "assessment_year": args.get("assessment_year") or None, "fields": fields,
            "evidence": {k: str(v)[:160] for k, v in ev.items() if k in fields}}


def ai_parse(text: str, client, model: str, extra: dict | None = None) -> tuple[dict, dict]:
    """One forced function call. Returns (parsed, usage dict). Raises on API errors or invalid output."""
    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": EXTRACT_PROMPT},
                  {"role": "user", "content": f"Document text:\n\n{text}"}],
        tools=[EXTRACT_TOOL],
        tool_choice={"type": "function", "function": {"name": "submit_extracted_fields"}},
        temperature=0,
        max_tokens=1200,
        **(extra or {}),
    )
    u = resp.usage
    cached = (getattr(getattr(u, "prompt_tokens_details", None), "cached_tokens", 0) or 0) if u else 0
    usage = {"input": (u.prompt_tokens - cached) if u else 0, "output": u.completion_tokens if u else 0,
             "cache_read": cached, "cache_write": 0}
    msg = resp.choices[0].message
    calls = msg.tool_calls or []
    if not calls:
        raise ValueError("model did not call submit_extracted_fields")
    try:
        args = json.loads(calls[0].function.arguments or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"arguments are not valid JSON ({exc.msg})") from None
    return _validate_ai(args), usage


# ---------------------------------------------------------------- reconcile

def reconcile(rules: dict, ai: dict | None) -> dict:
    """Merge the two parses field by field. Conflicts keep the rule value and are flagged for review."""
    out, review = {}, []
    ai_fields = (ai or {}).get("fields", {})
    for k in DOC_FIELDS:
        r, a = rules["fields"].get(k), ai_fields.get(k)
        if r is None and a is None:
            continue
        if r is not None and a is not None:
            status = "agree" if abs(r - a) <= max(1, 0.005 * r) else "conflict"
            value = r
        elif r is not None:
            status, value = ("rule_only" if ai is not None else "rules"), r
        else:
            status, value = "ai_only", a
        out[k] = {"value": value, "rule": r, "ai": a, "status": status, "label": DOC_FIELDS[k],
                  "evidence": (ai or {}).get("evidence", {}).get(k) or rules["evidence"].get(k)}
        if status in ("conflict", "ai_only"):
            review.append(k)
    return {"fields": out, "needs_review": review}


# ---------------------------------------------------------------- pipeline + store

def _store_path(doc_id: str) -> Path:
    if not re.fullmatch(r"doc_[0-9a-f]{16}", doc_id or ""):
        raise DocumentError("Unknown document id.")
    return STORE / f"{doc_id}.json"


def save(doc: dict) -> None:
    STORE.mkdir(parents=True, exist_ok=True)
    _store_path(doc["document_id"]).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")


def load(doc_id: str) -> dict:
    p = _store_path(doc_id)
    if not p.exists():
        raise DocumentError(f"No uploaded document with id {doc_id}.")
    return json.loads(p.read_text(encoding="utf-8"))


def summary_for_agent(doc: dict) -> dict:
    """What the get_document_fields tool returns to the agent: values, plus which ones to double-check."""
    return {
        "document_id": doc["document_id"], "doc_type": doc["doc_type"], "assessment_year": doc["assessment_year"],
        "fields": {k: v["value"] for k, v in doc["fields"].items()},
        "needs_review": {k: {"rule_parser": doc["fields"][k]["rule"], "ai_parser": doc["fields"][k]["ai"]}
                         for k in doc["needs_review"]},
        "note": "Values are as printed in the document. Confirm fields in needs_review with the user. "
                "Fields not listed were not found; ask the user for anything else you need.",
    }


def process_pdf(pdf_bytes: bytes, filename: str, *, client=None, model: str = "", password: str | None = None,
                price=None) -> dict:
    """Run the whole pipeline in one trace. `client=None` skips the AI parser (rules only)."""
    doc_id = f"doc_{uuid.uuid4().hex[:16]}"
    started = time.perf_counter()
    with sentry_sdk.isolation_scope():
        sentry_sdk.new_trace()
        return _process(pdf_bytes, filename, doc_id, started, client=client, model=model, password=password,
                        price=price)


def _process(pdf_bytes, filename, doc_id, started, *, client, model, password, price) -> dict:
    with sentry_sdk.start_span(
        name=f"invoke_agent {PARSER_NAME}", parent_span=None,
        attributes={"sentry.op": OP.GEN_AI_INVOKE_AGENT, "gen_ai.operation.name": "invoke_agent",
                    "gen_ai.agent.name": PARSER_NAME, "gen_ai.request.model": model or "none",
                    "itr.doc.id": doc_id, "itr.doc.bytes": len(pdf_bytes)},
    ) as root:
        try:
            with sentry_sdk.start_span(name="pypdf extract_text", attributes={"sentry.op": "itr.document.extract"}) as s:
                raw, pages = extract_text(pdf_bytes, password)
                masked, n_masked = mask_identifiers(raw)
                text = compact(masked)
                s.set_attributes({"itr.doc.pages": pages, "itr.doc.chars_raw": len(raw),
                                  "itr.doc.chars_compact": len(text), "itr.doc.identifiers_masked": n_masked})
        except DocumentError as exc:
            root.status = "error"
            root.set_attribute("sentry.status.message", str(exc))
            raise

        with sentry_sdk.start_span(name="rule_parse", attributes={"sentry.op": "itr.document.rules"}) as s:
            rules = rule_parse(text)
            s.set_attributes({"itr.doc.type": rules["doc_type"], "itr.doc.rule_fields": len(rules["fields"])})

        ai, ai_error, usage = None, None, {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
        model_text = text[:MAX_MODEL_CHARS]
        root.set_attribute("itr.doc.truncated", len(text) > MAX_MODEL_CHARS)
        if client is not None:
            try:
                from .agent import MODEL_EXTRA
                ai, usage = ai_parse(model_text, client, model, MODEL_EXTRA)
            except Exception as exc:  # API down or unusable output: keep the rule parse
                ai_error = f"{type(exc).__name__}: {str(exc)[:200]}"
                root.set_attribute("itr.doc.ai_error", ai_error)
                if not isinstance(exc, ValueError):
                    sentry_sdk.capture_exception(exc)

        with sentry_sdk.start_span(name="reconcile", attributes={"sentry.op": "itr.document.reconcile"}) as s:
            merged = reconcile(rules, ai)
            statuses = [v["status"] for v in merged["fields"].values()]
            s.set_attributes({f"itr.doc.{k}": statuses.count(k) for k in ("agree", "conflict", "ai_only", "rule_only")})

        cost = sum(usage[k] * price[k] for k in usage) / 1_000_000 if price else 0.0
        doc = {
            "document_id": doc_id, "filename": os.path.basename(filename or "upload.pdf")[:120],
            "doc_type": ai["doc_type"] if ai and ai["doc_type"] != "other" else rules["doc_type"],
            "assessment_year": rules["assessment_year"] or (ai or {}).get("assessment_year"),
            "pages": pages, "parser": "rules+ai" if ai else ("rules (AI failed)" if ai_error else "rules"),
            "ai_error": ai_error, **merged, "usage": usage, "cost_usd": round(cost, 6),
            "latency_ms": round((time.perf_counter() - started) * 1000), "trace_id": root.trace_id,
            "text": text,  # masked text, kept so the doc can be re-parsed or shown
        }
        root.set_attributes({
            "itr.doc.type": doc["doc_type"], "itr.doc.parser": doc["parser"], "itr.doc.fields": len(merged["fields"]),
            "itr.doc.needs_review": len(merged["needs_review"]), "itr.cost_usd": doc["cost_usd"],
            "gen_ai.usage.input_tokens": usage["input"] + usage["cache_read"],
            "gen_ai.usage.output_tokens": usage["output"],
        })
        save(doc)
        return doc
