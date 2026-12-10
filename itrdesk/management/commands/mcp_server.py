"""Run the ITR Desk tools as an MCP server over stdio.

    python manage.py mcp_server

Example MCP host config (Claude Desktop / Claude Code):

    {"mcpServers": {"itr-desk": {"command": "<path>/.venv/Scripts/python.exe",
                                  "args": ["<path>/manage.py", "mcp_server"]}}}

Nothing may be printed to stdout here: stdout carries the MCP protocol.
"""

import anyio
import sentry_sdk
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Serve the ITR Desk tax tools over MCP (stdio)."

    def handle(self, *args, **options):
        from itrdesk.mcp_server import run_stdio

        try:
            anyio.run(run_stdio)
        finally:
            sentry_sdk.flush(timeout=5)
