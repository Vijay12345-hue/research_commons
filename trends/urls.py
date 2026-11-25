from django.urls import path

from . import views

app_name = "trends"

urlpatterns = [
    path("", views.trends_dashboard_view, name="dashboard"),
    path("recompute/", views.recompute_trends_view, name="recompute"),
    path("flag/<int:flag_id>/status/", views.update_anomaly_status_view, name="update_flag_status"),
]
