from django.urls import path
from . import views

app_name = "unified_search"

urlpatterns = [
    path("", views.unified_search_view, name="search"),
    path("clear-history/", views.clear_search_history, name="clear_history"),
]