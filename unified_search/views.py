from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.utils.dateparse import parse_date

from accounts.models import MemberFollow, Topic
from research_library.models import SavedResearchItem
from trends.models import ActivityEvent

from .models import SearchHistory
from .search_service import (
    search_discussions,
    search_external_papers,
    search_members,
    search_research,
)


def unified_search_view(request):
    query = request.GET.get("q", "").strip()
    panel = request.GET.get("type", "all").strip().lower()
    mode = request.GET.get("mode", "hybrid").strip().lower()
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()

    valid_panels = {"all", "external", "library", "members", "discussions"}
    if panel not in valid_panels:
        panel = "all"

    valid_modes = {"hybrid", "semantic", "keyword"}
    if mode not in valid_modes:
        mode = "hybrid"

    start_date = parse_date(date_from) if date_from else None
    end_date = parse_date(date_to) if date_to else None

    external_results = []
    library_results = []
    member_results = []
    discussion_results = []

    if query:
        if request.user.is_authenticated:
            SearchHistory.objects.create(
                user=request.user,
                query=query,
                category=panel,
            )
            matched_topic = Topic.objects.filter(name__icontains=query.split()[0]).first()
            ActivityEvent.objects.create(
                user=request.user,
                event_type="search",
                topic=matched_topic,
                query_text=query[:255],
                metadata={"mode": mode, "panel": panel},
            )

        per_panel_limit = 8 if panel == "all" else 25

        if panel in ("all", "external"):
            qs = search_external_papers(query, mode=mode, limit=per_panel_limit * 2)
            external_results = list(qs)
            if start_date:
                external_results = [p for p in external_results if p.published_date and p.published_date >= start_date]
            if end_date:
                external_results = [p for p in external_results if p.published_date and p.published_date <= end_date]
            external_results = external_results[:per_panel_limit]

        if panel in ("all", "library"):
            qs = search_research(query, mode=mode, limit=per_panel_limit * 2)
            library_results = list(qs)
            if start_date:
                library_results = [r for r in library_results if r.created_at.date() >= start_date]
            if end_date:
                library_results = [r for r in library_results if r.created_at.date() <= end_date]
            library_results = library_results[:per_panel_limit]

        if panel in ("all", "members"):
            member_results = list(search_members(query, mode=mode, limit=per_panel_limit))

        if panel in ("all", "discussions"):
            qs = search_discussions(query, mode=mode, limit=per_panel_limit * 2)
            discussion_results = list(qs)
            if start_date:
                discussion_results = [d for d in discussion_results if d.created_at.date() >= start_date]
            if end_date:
                discussion_results = [d for d in discussion_results if d.created_at.date() <= end_date]
            discussion_results = discussion_results[:per_panel_limit]

    total_results = (
        len(external_results)
        + len(library_results)
        + len(member_results)
        + len(discussion_results)
    )

    recent_searches = []
    followed_ids = set()
    saved_resource_ids = set()
    if request.user.is_authenticated:
        recent_searches = SearchHistory.objects.filter(user=request.user)[:5]
        followed_ids = set(
            MemberFollow.objects.filter(follower=request.user).values_list("followed_id", flat=True)
        )
        saved_resource_ids = set(
            SavedResearchItem.objects.filter(user=request.user).values_list("resource_id", flat=True)
        )

    context = {
        "query": query,
        "panel": panel,
        "mode": mode,
        "date_from": date_from,
        "date_to": date_to,
        "external_results": external_results,
        "library_results": library_results,
        "member_results": member_results,
        "discussion_results": discussion_results,
        "total_results": total_results,
        "recent_searches": recent_searches,
        "followed_ids": followed_ids,
        "saved_resource_ids": saved_resource_ids,
    }
    return render(request, "unified_search/search_results.html", context)


@login_required
def clear_search_history(request):
    if request.method == "POST":
        SearchHistory.objects.filter(user=request.user).delete()
    return redirect("unified_search:search")
