import json
import os

from django.http import JsonResponse, StreamingHttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST

from . import agent, documents, evals
from .toolbox import TRANSPORT

MAX_MESSAGE_CHARS = 4000


def index(request):
    return render(request, "itrdesk/index.html", {
        "model": agent.MODEL,
        "provider": agent.PROVIDER,
        "budget": agent.BUDGET_USD,
        "transport": TRANSPORT,
        # Used to build "Open in Sentry" links, e.g. https://<org>.sentry.io/performance/trace/<id>/
        "sentry_org": os.environ.get("SENTRY_ORG_SLUG", ""),
    })


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"


@require_POST
def chat(request):
    try:
        body = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "Body must be JSON."}, status=400)
    message = (body.get("message") or "").strip()
    if not message:
        return JsonResponse({"error": "Message is empty."}, status=400)
    if len(message) > MAX_MESSAGE_CHARS:
        return JsonResponse({"error": f"Message is longer than {MAX_MESSAGE_CHARS} characters."}, status=400)

    message, masked = agent.mask_identifiers(message)
    conversation_id = body.get("conversation_id") or agent.new_conversation_id()

    def events():
        if masked:
            yield _sse({"type": "masked", "count": masked})
        for event in agent.run_agent_stream(conversation_id, message):
            yield _sse(event)

    resp = StreamingHttpResponse(events(), content_type="text/event-stream")
    resp["Cache-Control"] = "no-cache"
    resp["X-Accel-Buffering"] = "no"
    return resp


@require_GET
def metrics(request):
    return JsonResponse(agent.metrics())


@require_POST
def reset(request):
    try:
        body = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        body = {}
    if body.get("conversation_id"):
        agent.reset_conversation(body["conversation_id"])
    return JsonResponse({"conversation_id": agent.new_conversation_id()})


def _public(doc: dict) -> dict:
    """A document as the browser sees it: no extracted text."""
    return {k: v for k, v in doc.items() if k != "text"}


@require_POST
def upload_document(request):
    f = request.FILES.get("file")
    if f is None:
        return JsonResponse({"error": "Attach a PDF as 'file'."}, status=400)
    if f.size > documents.MAX_PDF_BYTES:
        return JsonResponse({"error": "The file is larger than 10 MB."}, status=400)
    try:
        client = agent._get_client()
    except agent.ConfigError:
        client = None  # no model configured: rule parser only
    try:
        doc = documents.process_pdf(f.read(), f.name, client=client, model=agent.MODEL,
                                    password=request.POST.get("password") or None, price=agent.PRICE_PER_MTOK)
    except documents.DocumentError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse(_public(doc))


@require_GET
def get_document(request, document_id):
    try:
        return JsonResponse(_public(documents.load(document_id)))
    except documents.DocumentError as exc:
        return JsonResponse({"error": str(exc)}, status=404)


@require_GET
def eval_reports(request):
    reports = evals.latest_reports(5)
    return JsonResponse({"cases": [{"id": c["id"], "message": c["message"]} for c in evals.CASES],
                         "reports": reports})
