import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from .models import AnomalyFlag, TopicTrendSnapshot
from .services import (
    get_topic_weekly_series,
    run_anomaly_detection,
    run_trend_and_spike_detection,
)


def _is_admin_user(user):
    if not user.is_authenticated:
        return False
    if user.is_staff or user.is_superuser:
        return True
    profile = getattr(user, "profile", None)
    return bool(profile and profile.role == "admin")


@login_required
def trends_dashboard_view(request):
    snapshots = list(
        TopicTrendSnapshot.objects.select_related("topic").order_by("-is_spike", "-z_score", "-current_count")
    )
    if not snapshots:
        run_trend_and_spike_detection()
        snapshots = list(
            TopicTrendSnapshot.objects.select_related("topic").order_by("-is_spike", "-z_score", "-current_count")
        )

    active_spikes = [s for s in snapshots if s.is_spike]
    weekly_series = get_topic_weekly_series(top_n=6, weeks=12)

    is_admin = _is_admin_user(request.user)
    anomaly_flags = []
    if is_admin:
        anomaly_flags = list(
            AnomalyFlag.objects.select_related("user", "user__profile", "user__profile__department")
            .order_by("status", "-anomaly_score", "-created_at")
        )

    context = {
        "snapshots": snapshots,
        "active_spikes": active_spikes,
        "weekly_series_json": json.dumps(weekly_series),
        "is_admin": is_admin,
        "anomaly_flags": anomaly_flags,
        "open_flags_count": sum(1 for f in anomaly_flags if f.status == "open"),
    }
    return render(request, "trends/trends_dashboard.html", context)


@login_required
@require_POST
def recompute_trends_view(request):
    if not _is_admin_user(request.user):
        messages.error(request, "Only university admins can re-run trend and anomaly detection.")
        return redirect("trends:dashboard")

    t_res = run_trend_and_spike_detection()
    a_res = run_anomaly_detection()
    messages.success(
        request,
        f"Trends & monitoring refreshed: {t_res['spikes_detected']} topic spike(s) and {a_res['flags_created']} anomaly flag(s) detected.",
    )
    return redirect("trends:dashboard")


@login_required
@require_POST
def update_anomaly_status_view(request, flag_id):
    if not _is_admin_user(request.user):
        messages.error(request, "Admin access required.")
        return redirect("trends:dashboard")

    flag = get_object_or_404(AnomalyFlag, pk=flag_id)
    new_status = request.POST.get("status", "reviewed")
    if new_status in ("open", "reviewed", "dismissed"):
        flag.status = new_status
        flag.save(update_fields=["status", "updated_at"])
        messages.info(request, f"Flag for {flag.user.username} marked as {new_status}.")
    return redirect("trends:dashboard")
