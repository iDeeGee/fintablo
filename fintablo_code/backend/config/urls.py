from django.contrib import admin
from django.http import JsonResponse
from django.urls import include, path


def health(_request):
    return JsonResponse({"status": "ok", "service": "fintablo-backend"})


urlpatterns = [
    path("admin/", admin.site.urls),
    path("health/", health),
    path("api/", include("apps.users.urls")),
    path("api/", include("apps.finance.urls")),
    path("api/", include("apps.platform.urls")),
]
