"""ITR Desk tools as an MCP server (low-level `mcp.server.lowlevel.Server`).

The same four tools the agent uses (compare_regimes, recommend_itr_form, filing_timeline,
get_document_fields), with the exact JSON schemas from tools.py. Two ways to use it:

* `python manage.py mcp_server` speaks MCP over stdio, so any MCP host (Claude Desktop,
  Claude Code, an IDE) can call the tax engine.
* With ITR_TOOL_TRANSPORT=mcp the ITR Desk agent itself launches this server as a
  subprocess and calls its tools over MCP (see toolbox.py).

Tracing: Sentry's MCP integration wraps each tools/call in an `mcp.server` span. The client
puts `sentry-trace` and `baggage` in the request's `_meta`; `_continue_trace` below reads them,
so the server span joins the agent's trace instead of starting a new one:

    gen_ai.invoke_agent ITR Desk            (Django process)
    └─ gen_ai.execute_tool compare_regimes  (Django process, MCP client call)
       └─ mcp.server tools/call compare_regimes   (MCP server subprocess)
"""

import json

import sentry_sdk
from mcp import types
from mcp.server.lowlevel import Server

from .tools import TOOL_DEFS, ToolInputError, run_tool

SERVER_NAME = "itr-desk-tools"


async def _list_tools(ctx, params) -> types.ListToolsResult:
    return types.ListToolsResult(tools=[
        types.Tool(name=t["name"], description=t["description"], input_schema=t["input_schema"]) for t in TOOL_DEFS
    ])


async def _call_tool(ctx, params) -> types.CallToolResult:
    try:
        result = run_tool(params.name, params.arguments or {})
        is_error = False
    except ToolInputError as exc:
        result, is_error = {"error": f"Invalid arguments: {exc}. Fix them and call the tool again."}, True
    text = json.dumps(result, ensure_ascii=False, default=str)
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)],
                                structured_content=result, is_error=is_error)


async def _continue_trace(ctx, call_next):
    """Join the caller's Sentry trace when it sent sentry-trace/baggage in _meta."""
    meta = ctx.meta or {}
    get = meta.get if isinstance(meta, dict) else (lambda k: getattr(meta, k, None))
    incoming = {k: get(k) for k in ("sentry-trace", "baggage") if get(k)}
    if not incoming:
        return await call_next(ctx)
    with sentry_sdk.isolation_scope():
        sentry_sdk.continue_trace(incoming)
        return await call_next(ctx)


def build_server() -> Server:
    server = Server(SERVER_NAME, version="1.0.0",
                    instructions="Indian income-tax tools for FY 2025-26 / AY 2026-27. Amounts in rupees.",
                    on_list_tools=_list_tools, on_call_tool=_call_tool)
    # Sentry's MCP integration appends its middleware when the server is created; ours must run
    # first so the trace is continued before Sentry opens the tools/call span.
    server.middleware.insert(0, _continue_trace)
    return server


async def run_stdio() -> None:
    from mcp.server.stdio import stdio_server

    server = build_server()
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())
