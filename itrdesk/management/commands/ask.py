"""Ask ITR Desk from the terminal (handy for generating traces in bulk):

    python manage.py ask "Salary 16.75L, 80C 1.5L, TDS 1.1L. Which regime and form?"
    python manage.py ask "first question" "follow-up"      # same conversation
    python manage.py ask --doc samples/form16_sample.pdf "Use my Form 16 ({doc}). Which regime?"
"""

import sentry_sdk
from django.core.management.base import BaseCommand

from itrdesk import agent


class Command(BaseCommand):
    help = "Send one or more messages to the ITR Desk agent (one conversation)."

    def add_arguments(self, parser):
        parser.add_argument("messages", nargs="+")
        parser.add_argument("--doc", help="PDF to upload first; {doc} in a message becomes its document id.")
        parser.add_argument("--password", help="Password for a locked PDF.")

    def handle(self, *args, messages, doc=None, password=None, **opts):
        doc_id = ""
        if doc:
            from pathlib import Path

            from itrdesk import documents
            try:
                client = agent._get_client()
            except agent.ConfigError:
                client = None
            d = documents.process_pdf(Path(doc).read_bytes(), doc, client=client, model=agent.MODEL,
                                      password=password, price=agent.PRICE_PER_MTOK)
            doc_id = d["document_id"]
            self.stdout.write(self.style.HTTP_INFO(
                f"[{doc_id} {d['doc_type']} parser={d['parser']} {d['latency_ms']} ms ${d['cost_usd']} trace {d['trace_id']}]"))
            for k, f in d["fields"].items():
                self.stdout.write(f"  {k:20} {f['value']:>12,}  rules={f['rule']} ai={f['ai']} {f['status']}")
            if d["ai_error"]:
                self.stdout.write(self.style.WARNING(f"  AI parser failed: {d['ai_error']}"))
        conversation_id = agent.new_conversation_id()
        for raw in messages:
            raw = raw.replace("{doc}", doc_id)
            msg, _ = agent.mask_identifiers(raw)
            self.stdout.write(self.style.MIGRATE_HEADING(f"\n> {msg}"))
            for e in agent.run_agent_stream(conversation_id, msg):
                t = e["type"]
                if t == "text":
                    self.stdout.write(e["delta"], ending="")
                elif t == "tool_start":
                    self.stdout.write(self.style.HTTP_INFO(f"\n  -> {e['name']}"))
                elif t == "tool_end" and not e["ok"]:
                    self.stdout.write(self.style.ERROR(f"  !! {e['name']} failed: {e['error']}"))
                elif t == "error":
                    self.stdout.write(self.style.ERROR(f"\nError: {e['message']}"))
                elif t == "done":
                    u = e["usage"]
                    self.stdout.write(self.style.HTTP_INFO(
                        f"\n\n[{e['latency_ms']} ms | {len(e['model_calls'])} model calls | {len(e['tool_calls'])} tool calls"
                        f" | in {u['input']} out {u['output']} cache r/w {u['cache_read']}/{u['cache_write']}"
                        f" | ${e['cost_usd']} | stop={e['stop_reason']} | trace {e['trace_id']}]"))
        sentry_sdk.flush()
        self.stdout.write(f"\nconversation_id={conversation_id}")
