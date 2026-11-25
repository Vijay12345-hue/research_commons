import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST

from .models import AssistantQueryLog, DocumentChunk
from .services import answer_research_question


@login_required
def assistant_view(request):
    question = ""
    result = None

    if request.method == "POST":
        question = request.POST.get("question", "").strip()
        if not question:
            messages.warning(request, "Please enter a research question for Sutra.")
        else:
            result = answer_research_question(question, user=request.user, top_k=6)
    elif request.GET.get("q"):
        question = request.GET.get("q", "").strip()
        if question:
            result = answer_research_question(question, user=request.user, top_k=6)

    recent_queries = AssistantQueryLog.objects.filter(user=request.user)[:6]
    total_chunks = DocumentChunk.objects.count()

    return render(
        request,
        "research_assistant/assistant.html",
        {
            "question": question,
            "result": result,
            "recent_queries": recent_queries,
            "total_chunks": total_chunks,
        },
    )


@login_required
@require_POST
def assistant_api_ask(request):
    """JSON endpoint powering the floating Sutra animated assistant widget."""
    try:
        payload = json.loads(request.body.decode("utf-8"))
        question = (payload.get("question") or "").strip()
    except (ValueError, UnicodeDecodeError):
        question = request.POST.get("question", "").strip()

    if not question:
        return JsonResponse({"error": "Please enter a question for Sutra."}, status=400)

    result = answer_research_question(question, user=request.user, top_k=4)
    return JsonResponse(
        {
            "question": result["question"],
            "answer": result["answer"],
            "backend": result["backend"],
            "latency_ms": result["latency_ms"],
            "passages": [
                {
                    "rank": p["rank"],
                    "title": p["title"],
                    "source_kind": p["source_kind"],
                    "source_url": p["source_url"],
                    "score": p["score"],
                    "snippet": p["text"][:240],
                }
                for p in result["passages"]
            ],
        }
    )
