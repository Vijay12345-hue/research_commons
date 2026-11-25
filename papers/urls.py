from django.urls import path

from . import views

app_name = "papers"

urlpatterns = [
    path("<int:paper_id>/", views.paper_detail_view, name="detail"),
    path("<int:paper_id>/save/", views.save_external_paper_to_library, name="save_to_library"),
]
