from django.urls import path

from . import views

app_name = "institutional_analytics"

urlpatterns = [
    path("", views.analytics_dashboard_view, name="dashboard"),
    path("refresh/", views.refresh_warehouse_view, name="refresh_warehouse"),
]
