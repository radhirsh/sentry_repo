"""Run the ITR Desk tool-calling evals against the configured model.

    python manage.py run_evals                      # all cases once
    python manage.py run_evals --repeat 3           # 3 runs per case (variance)
    python manage.py run_evals --case late_filer --case uploaded_form16
    python manage.py run_evals --label "temp 0.2"   # name the run for comparisons

Every case calls the real model, so this costs money: roughly 8 cases x 2-3 model calls.
Results go to var/evals/<run_id>.json, the UI's Evals panel, and Sentry (one trace per case).
"""

import sentry_sdk
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Run tool-calling evals (real model calls) and report pass rate, tool/arg accuracy, cost and latency."

    def add_arguments(self, parser):
        parser.add_argument("--case", action="append", dest="cases", help="Case id (repeatable).")
        parser.add_argument("--repeat", type=int, default=1)
        parser.add_argument("--label", default="")
        parser.add_argument("--list", action="store_true", help="List case ids and exit.")

    def handle(self, *args, cases=None, repeat=1, label="", list=False, **options):
        from itrdesk import evals

        if list:
            for c in evals.CASES:
                self.stdout.write(f"{c['id']:28} {c['message'][:80]}")
            return

        def show(r):
            mark = "PASS" if r["passed"] else "FAIL"
            if "error" in r:
                self.stdout.write(f"{mark} {r['case']:28} error: {r['error']}")
                return
            self.stdout.write(
                f"{mark} {r['case']:28} tools={','.join(r['tools']) or '-':45} args={r['arg_accuracy']:.2f} "
                f"{r['latency_ms']/1000:5.1f}s ${r['cost_usd']:.4f}"
                + (f"  failed: {r['failed_checks']}" if r["failed_checks"] else ""))

        report = evals.run_suite(cases, repeat=repeat, label=label, on_result=show)
        s = report["summary"]
        self.stdout.write("")
        self.stdout.write(
            f"run {report['run_id']}  model={report['model']}  transport={report['transport']}\n"
            f"pass {s['passed']}/{s['cases']} ({s['pass_rate']:.0%})  tool recall {s['tool_recall']:.2f}  "
            f"precision {s['tool_precision']:.2f}  arg accuracy {s['arg_accuracy']:.2f}\n"
            f"broken tool calls {s['broken_tool_calls']}  tool calls as text {s['text_tool_calls']}  "
            f"errors {s['errors']}\n"
            f"latency avg {s['latency_avg_ms']/1000:.1f}s p95 {s['latency_p95_ms']/1000:.1f}s  "
            f"tokens in {s['tokens_input']:,} out {s['tokens_output']:,}  cost ${s['cost_total_usd']:.4f}")
        sentry_sdk.flush(timeout=10)
