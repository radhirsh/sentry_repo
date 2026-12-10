"""Where the agent's tools run: in this process, or behind a real MCP server.

ITR_TOOL_TRANSPORT=local (default)  tools run in-process (tools.run_tool)
ITR_TOOL_TRANSPORT=mcp              the agent starts `python manage.py mcp_server` as a subprocess,
                                    discovers the tools with tools/list and calls them with
                                    tools/call over stdio. The tool list the model sees comes
                                    from the MCP server, not from tools.py.

Both return the same (result, is_error) pair, so the agent loop and its Sentry spans are the
same either way; MCP adds an `mcp.server` child span from the server process.
"""

import asyncio
import atexit
import json
import os
import sys
import threading
from pathlib import Path

import sentry_sdk

from .tools import TOOL_DEFS, ToolInputError, run_tool

TRANSPORT = os.environ.get("ITR_TOOL_TRANSPORT", "local").strip().lower()
MANAGE_PY = Path(__file__).resolve().parent.parent / "manage.py"
CALL_TIMEOUT = float(os.environ.get("ITR_MCP_TIMEOUT", "30"))


def to_openai(defs: list[dict]) -> list[dict]:
    return [{"type": "function", "function": {"name": d["name"], "description": d["description"],
                                              "parameters": d["input_schema"]}} for d in defs]


class LocalToolbox:
    transport = "local"

    def __init__(self):
        self.definitions = TOOL_DEFS
        self.openai_tools = to_openai(TOOL_DEFS)

    def call(self, name: str, arguments: dict) -> tuple[dict, bool]:
        try:
            return run_tool(name, arguments), False
        except ToolInputError as exc:
            return {"error": f"Invalid arguments: {exc}. Fix them and call the tool again."}, True

    def close(self):
        pass


class MCPToolbox:
    """An MCP client session kept open on a background event loop, callable from sync code."""

    transport = "mcp"

    def __init__(self, command: str | None = None, args: list[str] | None = None):
        self._command = command or sys.executable
        self._args = args or [str(MANAGE_PY), "mcp_server"]
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self._stop: asyncio.Event | None = None
        self._client = None
        self._thread = threading.Thread(target=self._loop.run_until_complete, args=(self._main(),),
                                        name="mcp-toolbox", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=60):
            raise RuntimeError("MCP server did not start within 60 s")
        if self._error:
            raise RuntimeError(f"MCP server failed to start: {self._error}") from self._error

    async def _main(self):
        from mcp import Client, StdioServerParameters

        self._stop = asyncio.Event()
        params = StdioServerParameters(command=self._command, args=self._args, env=dict(os.environ),
                                       cwd=str(MANAGE_PY.parent))
        try:
            async with Client(params, read_timeout_seconds=CALL_TIMEOUT) as client:
                listed = await client.list_tools()
                self.definitions = [{"name": t.name, "description": t.description or "",
                                     "input_schema": t.input_schema} for t in listed.tools]
                self.openai_tools = to_openai(self.definitions)
                self._client = client
                self._ready.set()
                await self._stop.wait()
        except BaseException as exc:  # noqa: BLE001  (surface start-up failures to the caller)
            self._error = exc
            self._ready.set()

    def call(self, name: str, arguments: dict) -> tuple[dict, bool]:
        # Carry the current trace to the server so its mcp.server span joins this trace.
        meta = {k: v for k, v in (("sentry-trace", sentry_sdk.get_traceparent()),
                                  ("baggage", sentry_sdk.get_baggage())) if v}
        fut = asyncio.run_coroutine_threadsafe(self._client.call_tool(name, arguments, meta=meta or None), self._loop)
        res = fut.result(timeout=CALL_TIMEOUT + 5)
        if res.structured_content is not None:
            result = res.structured_content
        else:
            text = "".join(getattr(c, "text", "") for c in res.content)
            try:
                result = json.loads(text)
            except json.JSONDecodeError:
                result = {"text": text}
        return result, bool(res.is_error)

    def close(self):
        if self._stop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._stop.set)
            self._thread.join(timeout=10)


_toolbox = None
_lock = threading.Lock()


def get_toolbox():
    global _toolbox
    with _lock:
        if _toolbox is None:
            _toolbox = MCPToolbox() if TRANSPORT == "mcp" else LocalToolbox()
            atexit.register(_toolbox.close)
        return _toolbox
