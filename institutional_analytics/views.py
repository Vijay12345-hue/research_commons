import json
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from .models import WarehouseRefreshLog
from .olap_queries import run_institutional_olap_queries
from .warehouse import build_star_schema_warehouse


def _is_admin_user(user):
    if not user.is_authenticated:
        return False
    if user.is_staff or user.is_superuser:
        return True
    profile = getattr(user, "profile", None)
    return bool(profile and profile.role == "admin")


def _parse_int(value):
    try:
        return int(value) if value else None
    except (TypeError, ValueError):
        return None


@login_required
def analytics_dashboard_view(request):
    if not _is_admin_user(request.user):
        messages.error(request, "Institutional Analytics Dashboard is restricted to university administrators.")
        return redirect("accounts:dashboard")

    dept_id = _parse_int(request.GET.get("dept"))
    topic_id = _parse_int(request.GET.get("topic"))
    member_id = _parse_int(request.GET.get("member"))

    data = run_institutional_olap_queries(
        department_id=dept_id,
        topic_id=topic_id,
        member_id=member_id,
    )

    last_refresh = WarehouseRefreshLog.objects.filter(status="completed").first()

    # Load latest quantitative evaluation metrics if present
    eval_path = Path(getattr(settings, "EVALUATION_DIR", settings.BASE_DIR / "evaluation")) / "results.json"
    eval_results = None
    if eval_path.exists():
        try:
            eval_results = json.loads(eval_path.read_text(encoding="utf-8"))
        except Exception:
            eval_results = None

    context = {
        "data": data,
        "dept_id": dept_id,
        "topic_id": topic_id,
        "member_id": member_id,
        "engagement_json": json.dumps(data["engagement_trends"]),
        "dept_time_json": json.dumps(data["dept_over_time"]),
        "last_refresh": last_refresh,
        "eval_results": eval_results,
    }
    return render(request, "institutional_analytics/dashboard.html", context)


@login_required
@require_POST
def refresh_warehouse_view(request):
    if not _is_admin_user(request.user):
        messages.error(request, "Admin access required.")
        return redirect("accounts:dashboard")

    res = build_star_schema_warehouse()
    messages.success(
        request,
        f"Parquet Star Schema refreshed ({len(res['tables_written'])} tables, "
        f"fact_activity={res['row_counts'].get('fact_activity.parquet', 0)} rows, "
        f"MinIO synced={res['minio_synced']}).",
    )
    return redirect("institutional_analytics:dashboard")
