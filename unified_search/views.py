
from django.core.paginator import Paginator
from django.shortcuts import render
from django.utils.dateparse import parse_date

from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect

from .models import SearchHistory


from .search_service import (
    search_research,
    search_discussions,
    search_members,
    search_topics,
)


def unified_search_view(request):
    query = request.GET.get("q", "").strip()
    category = request.GET.get("type", "all").strip().lower()

    resource_type = request.GET.get("resource_type", "").strip()
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()

    valid_categories = {
        "all", "research", "discussions", "members", "topics"
    }

    if category not in valid_categories:
        category = "all"

    valid_resource_types = {"paper", "link"}

    if resource_type not in valid_resource_types:
        resource_type = ""

    start_date = parse_date(date_from) if date_from else None
    end_date = parse_date(date_to) if date_to else None

    results = {
        "research": [],
        "discussions": [],
        "members": [],
        "topics": [],
    }

    if query:
        if request.user.is_authenticated:
            SearchHistory.objects.create(
                user=request.user,
                query=query,
                category=category,
            )
        if category in ("all", "research"):
            results["research"] = search_research(query)

            if resource_type:
                results["research"] = results["research"].filter(
                    resource_type=resource_type
                )

        if category in ("all", "discussions"):
            results["discussions"] = search_discussions(query)

        if category in ("all", "members"):
            results["members"] = search_members(query)

        if category in ("all", "topics"):
            results["topics"] = search_topics(query)

        if start_date:
            results["research"] = results["research"].filter(
                created_at__date__gte=start_date
            ) if category in ("all", "research") else results["research"]

            results["discussions"] = results["discussions"].filter(
                created_at__date__gte=start_date
            ) if category in ("all", "discussions") else results["discussions"]

            results["topics"] = results["topics"].filter(
                created_at__date__gte=start_date
            ) if category in ("all", "topics") else results["topics"]

            results["members"] = results["members"].filter(
                date_joined__date__gte=start_date
            ) if category in ("all", "members") else results["members"]

        if end_date:
            results["research"] = results["research"].filter(
                created_at__date__lte=end_date
            ) if category in ("all", "research") else results["research"]

            results["discussions"] = results["discussions"].filter(
                created_at__date__lte=end_date
            ) if category in ("all", "discussions") else results["discussions"]

            results["topics"] = results["topics"].filter(
                created_at__date__lte=end_date
            ) if category in ("all", "topics") else results["topics"]

            results["members"] = results["members"].filter(
                date_joined__date__lte=end_date
            ) if category in ("all", "members") else results["members"]

    total_results = sum(len(items) for items in results.values())

    if category == "all":
        combined_results = []

        for result_type, items in results.items():
            for item in items:
                created_at = getattr(item, "created_at", None)

                if result_type == "members":
                    created_at = getattr(item, "date_joined", None)

                combined_results.append({
                    "type": result_type,
                    "object": item,
                    "relevance": round(
                        float(item.relevance or 0) * 100, 2
                    ),
                    "sort_date": (
                        created_at.timestamp() if created_at else 0
                    ),
                })

        combined_results.sort(
            key=lambda result: (
                result["relevance"],
                result["sort_date"],
            ),
            reverse=True,
        )

        paginator = Paginator(combined_results, 10)

    else:
        paginator = Paginator(results[category], 10)

    page_obj = paginator.get_page(request.GET.get("page", 1))
    pagination_params = request.GET.copy()
    pagination_params.pop("page", None)
    pagination_query = pagination_params.urlencode()

    recent_searches = []

    if request.user.is_authenticated:
        recent_searches = SearchHistory.objects.filter(
            user=request.user
        )[:5]
    

    context = {
        "query": query,
        "category": category,
        "results": results,
        "total_results": total_results,
        "page_obj": page_obj,
        "resource_type": resource_type,
        "date_from": date_from,
        "date_to": date_to,
        "recent_searches": recent_searches,
        "pagination_query": pagination_query,
    }

    return render(
        request,
        "unified_search/search_results.html",
        context,
    )

@login_required
def clear_search_history(request):
    if request.method == "POST":
        SearchHistory.objects.filter(
            user=request.user
        ).delete()

    return redirect("unified_search:search")
