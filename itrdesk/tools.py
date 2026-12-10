"""Tool definitions for the ITR Desk agent, plus input validation and dispatch.

Open-weight models served through LiteLLM don't guarantee schema-valid arguments
(they can send malformed JSON, miss fields or use wrong types), so
`validate_input` checks every call before it runs. A call that fails is a
"broken tool call": it is marked as an error on its Sentry execute_tool span and
the error is sent back to the model so it can retry.
"""

from . import tax

_NUM = {"type": "number"}
_BOOL = {"type": "boolean"}

_PROFILE_SCHEMA = {
    "type": "object",
    "description": "Annual figures in rupees for FY 2025-26. Use 0 for anything not mentioned.",
    "properties": {
        "age": {"type": "integer", "description": "Age on 31 March 2026."},
        "resident": {**_BOOL, "description": "Resident of India for the year."},
        "salary_gross": {**_NUM, "description": "Gross salary/pension before standard deduction (Form 16 Part B)."},
        "hra_exemption": {**_NUM, "description": "Exempt HRA already worked out (old regime only)."},
        "rental_income_annual": {**_NUM, "description": "Rent received from a let-out property."},
        "home_loan_interest": {**_NUM, "description": "Home-loan interest paid in the year."},
        "property_self_occupied": {**_BOOL, "description": "True if the house is self-occupied (or there is none)."},
        "other_income": {**_NUM, "description": "Interest, dividends and other sources."},
        "business_income": {**_NUM, "description": "Business/professional profit (presumptive income if 44AD/44ADA)."},
        "stcg_111a": {**_NUM, "description": "Short-term gains on listed equity/equity funds."},
        "ltcg_112a": {**_NUM, "description": "Long-term gains on listed equity/equity funds (before the 1.25L exemption)."},
        "deduction_80c": _NUM, "deduction_80d": _NUM, "deduction_80ccd_1b": _NUM,
        "deduction_80ccd_2": {**_NUM, "description": "Employer NPS contribution (allowed in both regimes)."},
        "other_deductions_old_regime": {**_NUM, "description": "80G, 80TTA, 80E and other old-regime deductions."},
        "tds_paid": _NUM, "advance_tax_paid": _NUM,
    },
    "required": list(tax.PROFILE_FIELDS),
    "additionalProperties": False,
}

TOOL_DEFS = [
    {
        "name": "compare_regimes",
        "description": "Compute FY 2025-26 tax under both the new and old regimes for a taxpayer profile and say which "
                       "is cheaper. Use this for any tax amount; never compute tax yourself.",
        "input_schema": {
            "type": "object",
            "properties": {"profile": _PROFILE_SCHEMA},
            "required": ["profile"],
            "additionalProperties": False,
        },
    },
    {
        "name": "recommend_itr_form",
        "description": "Choose the right ITR form (ITR-1/2/3/4) for AY 2026-27 from the taxpayer's income sources.",
        "input_schema": {
            "type": "object",
            "properties": {
                "resident": _BOOL,
                "total_income": _NUM,
                "has_business_income": _BOOL,
                "presumptive_taxation": {**_BOOL, "description": "Business income declared under 44AD/44ADA/44AE."},
                "house_properties": {"type": "integer"},
                "stcg_111a": _NUM,
                "ltcg_112a": _NUM,
                "other_capital_gains": {**_BOOL, "description": "Property, debt funds, unlisted shares, crypto etc."},
                "foreign_assets_or_income": _BOOL,
                "director_or_unlisted_shares": _BOOL,
                "agricultural_income": _NUM,
            },
            "required": ["resident", "total_income", "has_business_income", "presumptive_taxation", "house_properties",
                         "stcg_111a", "ltcg_112a", "other_capital_gains", "foreign_assets_or_income",
                         "director_or_unlisted_shares", "agricultural_income"],
            "additionalProperties": False,
        },
    },
    {
        "name": "filing_timeline",
        "description": "Today's filing status for AY 2026-27: due dates, days left, late fee (234F) and interest (234A) "
                       "if the return is late. Call this whenever deadlines, penalties or 'can I still file' come up.",
        "input_schema": {
            "type": "object",
            "properties": {
                "total_income": _NUM,
                "unpaid_tax": {**_NUM, "description": "Tax still payable after TDS and advance tax (0 if refund)."},
                "audit_case": {**_BOOL, "description": "True if the accounts must be audited."},
            },
            "required": ["total_income", "unpaid_tax", "audit_case"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_document_fields",
        "description": "Read the figures extracted from a tax document the user uploaded (Form 16, AIS, 26AS, "
                       "capital-gains statement), by its document_id. Call this before compare_regimes whenever the "
                       "user mentions an uploaded document, and use its values instead of asking for them.",
        "input_schema": {
            "type": "object",
            "properties": {"document_id": {"type": "string", "description": "Looks like doc_ followed by 16 hex characters."}},
            "required": ["document_id"],
            "additionalProperties": False,
        },
    },
]

# OpenAI-compatible function-calling format (what the LiteLLM proxy expects).
OPENAI_TOOLS = [
    {"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]}}
    for t in TOOL_DEFS
]

TOOL_DESCRIPTIONS = {t["name"]: t["description"] for t in TOOL_DEFS}
_SCHEMAS = {t["name"]: t["input_schema"] for t in TOOL_DEFS}


class ToolInputError(ValueError):
    """The model sent arguments that don't match the tool schema."""


def _check(value, schema: dict, path: str) -> None:
    kind = schema.get("type")
    if kind == "object":
        if not isinstance(value, dict):
            raise ToolInputError(f"{path} must be an object")
        props = schema.get("properties", {})
        missing = [k for k in schema.get("required", []) if k not in value]
        if missing:
            raise ToolInputError(f"{path} is missing {', '.join(missing)}")
        extra = [k for k in value if k not in props]
        if extra and schema.get("additionalProperties") is False:
            raise ToolInputError(f"{path} has unknown field(s) {', '.join(extra)}")
        for k, v in value.items():
            if k in props:
                _check(v, props[k], f"{path}.{k}")
    elif kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ToolInputError(f"{path} must be a number, got {type(value).__name__}")
        if value < 0:
            raise ToolInputError(f"{path} must not be negative")
    elif kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ToolInputError(f"{path} must be an integer, got {type(value).__name__}")
    elif kind == "string":
        if not isinstance(value, str):
            raise ToolInputError(f"{path} must be a string, got {type(value).__name__}")
    elif kind == "boolean":
        if not isinstance(value, bool):
            raise ToolInputError(f"{path} must be true or false, got {type(value).__name__}")


def validate_input(name: str, tool_input) -> None:
    if name not in _SCHEMAS:
        raise ToolInputError(f"unknown tool '{name}'")
    _check(tool_input, _SCHEMAS[name], "input")


def run_tool(name: str, tool_input: dict) -> dict:
    validate_input(name, tool_input)
    if name == "compare_regimes":
        return tax.compare_regimes(tool_input["profile"])
    if name == "recommend_itr_form":
        return tax.recommend_itr_form(**tool_input)
    if name == "filing_timeline":
        return tax.filing_timeline(**tool_input)
    if name == "get_document_fields":
        from . import documents
        try:
            return documents.summary_for_agent(documents.load(tool_input["document_id"]))
        except documents.DocumentError as exc:
            raise ToolInputError(str(exc)) from None
    raise ToolInputError(f"unknown tool '{name}'")
