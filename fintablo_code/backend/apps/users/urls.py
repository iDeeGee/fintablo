from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import (
    LoginView,
    csrf_cookie_view,
    LogoutView,
    MeView,
    RoleViewSet,
    TotpConfirmView,
    TotpDisableView,
    TotpSetupView,
    TotpVerifyView,
    UserViewSet,
)

router = DefaultRouter()
router.register("users", UserViewSet, basename="users")
router.register("roles", RoleViewSet, basename="roles")

urlpatterns = [
    path("auth/csrf/", csrf_cookie_view, name="csrf-cookie"),
    path("auth/login/", LoginView.as_view(), name="login"),
    path("auth/totp/verify/", TotpVerifyView.as_view(), name="totp-verify"),
    path("auth/logout/", LogoutView.as_view(), name="logout"),
    path("auth/me/", MeView.as_view(), name="me"),
    path("auth/totp/setup/", TotpSetupView.as_view(), name="totp-setup"),
    path("auth/totp/confirm/", TotpConfirmView.as_view(), name="totp-confirm"),
    path("auth/totp/", TotpDisableView.as_view(), name="totp-disable"),
] + router.urls
