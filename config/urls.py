
from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static


urlpatterns = [
    path("admin/", admin.site.urls),

    path("accounts/", include("accounts.urls")),

    path("discussions/", include("discussions.urls")),

    path("", include("core.urls")),
    path("library/", include("research_library.urls")),
    path("search/", include("unified_search.urls")),
]


# Serve uploaded files during local development
if settings.DEBUG:
    urlpatterns += static(
        settings.MEDIA_URL,
        document_root=settings.MEDIA_ROOT
    )
