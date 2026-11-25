from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from research_library.models import ResearchResource, SavedResearchItem
from trends.models import ActivityEvent

from .models import ExternalPaper


@login_required
def paper_detail_view(request, paper_id):
    paper = get_object_or_404(
        ExternalPaper.objects.prefetch_related("topics", "merged_duplicates", "incoming_citations__citing_paper"),
        pk=paper_id,
    )

    first_topic = paper.topics.first()
    ActivityEvent.objects.create(
        user=request.user,
        event_type="view",
        topic=first_topic,
        external_paper=paper,
        resource=paper.library_resource,
    )

    already_saved = False
    if paper.library_resource_id:
        already_saved = SavedResearchItem.objects.filter(
            user=request.user, resource_id=paper.library_resource_id
        ).exists()

    citing_papers = [
        edge.citing_paper
        for edge in paper.incoming_citations.select_related("citing_paper")[:6]
    ]
    cited_papers = [
        edge.cited_paper
        for edge in paper.outgoing_citations.filter(cited_paper__isnull=False).select_related("cited_paper")[:6]
    ]

    return render(
        request,
        "papers/paper_detail.html",
        {
            "paper": paper,
            "already_saved": already_saved,
            "citing_papers": citing_papers,
            "cited_papers": cited_papers,
        },
    )


@login_required
@require_POST
@transaction.atomic
def save_external_paper_to_library(request, paper_id):
    """
    Promotes an ingested ExternalPaper into the university-wide Chanakya Library
    (ResearchResource) and creates a SavedResearchItem for the current member.
    """
    paper = get_object_or_404(ExternalPaper, pk=paper_id)

    resource = paper.library_resource
    if resource is None and paper.doi:
        resource = ResearchResource.objects.filter(doi__iexact=paper.doi).first()
    if resource is None and paper.arxiv_id:
        resource = ResearchResource.objects.filter(arxiv_id__iexact=paper.arxiv_id).first()

    if resource is None:
        resource = ResearchResource.objects.create(
            title=paper.title[:250],
            description=paper.abstract or f"Authors: {paper.authors_display}",
            resource_type="link",
            url=paper.url or (f"https://doi.org/{paper.doi}" if paper.doi else f"https://arxiv.org/abs/{paper.arxiv_id}"),
            doi=paper.doi or None,
            arxiv_id=paper.arxiv_id or None,
            uploaded_by=request.user,
        )

    if paper.library_resource_id != resource.id:
        paper.library_resource = resource
        paper.save(update_fields=["library_resource"])

    _, created = SavedResearchItem.objects.get_or_create(
        user=request.user,
        resource=resource,
    )

    ActivityEvent.objects.create(
        user=request.user,
        event_type="save",
        topic=paper.topics.first(),
        resource=resource,
        external_paper=paper,
    )

    if created:
        messages.success(request, f"Saved '{paper.title[:60]}' to your library & the Chanakya Library!")
    else:
        messages.info(request, f"'{paper.title[:60]}' is already in your saved library.")

    next_url = request.POST.get("next") or request.META.get("HTTP_REFERER")
    if next_url:
        return redirect(next_url)
    return redirect("papers:detail", paper_id=paper.id)
