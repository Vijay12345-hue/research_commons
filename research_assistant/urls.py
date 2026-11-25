from django.urls import path

from . import views

app_name = "research_assistant"

urlpatterns = [
    path("", views.assistant_view, name="home"),
    path("api/ask/", views.assistant_api_ask, name="api_ask"),
]
