from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.http import JsonResponse
from django.views.decorators.csrf import ensure_csrf_cookie
from django.db import transaction
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .audit import log_event
from .models import Role, User, UserTOTP
from .permissions import require_perm
from .serializers import RoleSerializer, UserSerializer
from .totp import decrypt_secret, generate_recovery_codes, start_setup, totp_enabled, verify_code

@ensure_csrf_cookie
def csrf_cookie_view(_request):
    """SPA перед первым изменяющим запросом получает csrftoken cookie."""
    return JsonResponse({"detail": "ok"})


PENDING_SESSION_KEY = "pending_totp_user_id"
FAILURES_SESSION_KEY = "login_failures"


def _check_lockout(request):
    failures = request.session.get(FAILURES_SESSION_KEY, {})
    now = timezone.now().timestamp()
    recent = [t for t in failures.get("times", []) if now - t < settings.LOGIN_LOCKOUT_MINUTES * 60]
    return len(recent) >= settings.LOGIN_ATTEMPT_LIMIT


def _record_failure(request):
    failures = request.session.get(FAILURES_SESSION_KEY, {})
    times = failures.get("times", []) + [timezone.now().timestamp()]
    request.session[FAILURES_SESSION_KEY] = {"times": times[-20:]}
    request.session.modified = True


class LoginView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        if _check_lockout(request):
            log_event(request=request, event_type="login_locked", module="users", description="Превышен лимит попыток входа")
            return Response({"detail": "Слишком много неудачных попыток. Попробуйте позже."}, status=status.HTTP_429_TOO_MANY_REQUESTS)
        username = (request.data.get("username") or "").strip()
        password = request.data.get("password") or ""
        user = authenticate(request, username=username, password=password)
        if user is None or not user.is_active:
            _record_failure(request)
            log_event(request=request, event_type="login_failed", module="users", description=f"Неудачный вход: {username}")
            return Response({"detail": "Неверный логин или пароль"}, status=status.HTTP_401_UNAUTHORIZED)
        request.session.pop(FAILURES_SESSION_KEY, None)
        if totp_enabled(user):
            request.session[PENDING_SESSION_KEY] = user.pk
            log_event(request=request, user=user, event_type="login_totp_required", module="users")
            return Response({"totp_required": True})
        login(request, user)
        log_event(request=request, event_type="login", module="users", object_type="User", object_id=user.pk)
        return Response({"totp_required": False, "user": UserSerializer(user).data})


class TotpVerifyView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        user_id = request.session.get(PENDING_SESSION_KEY)
        if not user_id:
            return Response({"detail": "Сначала выполните первый шаг входа"}, status=status.HTTP_400_BAD_REQUEST)
        user = User.objects.filter(pk=user_id, is_active=True).first()
        if user is None:
            return Response({"detail": "Пользователь не найден"}, status=status.HTTP_400_BAD_REQUEST)
        if not verify_code(user, request.data.get("code", "")):
            log_event(request=request, user=user, event_type="login_totp_failed", module="users")
            return Response({"detail": "Неверный код подтверждения"}, status=status.HTTP_401_UNAUTHORIZED)
        request.session.pop(PENDING_SESSION_KEY, None)
        login(request, user)
        log_event(request=request, event_type="login", module="users", object_type="User", object_id=user.pk)
        return Response({"totp_required": False, "user": UserSerializer(user).data})


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        log_event(request=request, event_type="logout", module="users")
        logout(request)
        return Response({"detail": "Вы вышли из системы"})


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        data = UserSerializer(request.user).data
        data["totp_enabled"] = totp_enabled(request.user)
        if request.user.is_superuser:
            from .models import Permission

            data["permission_codes"] = list(Permission.objects.values_list("code", flat=True))
        else:
            from .models import RolePermission

            data["permission_codes"] = sorted(set(
                RolePermission.objects.filter(
                    role__in=request.user.user_roles.values_list("role_id", flat=True)
                ).values_list("permission__code", flat=True)
            ))
        return Response(data)


class TotpSetupView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if totp_enabled(request.user):
            return Response({"detail": "Двухфакторная аутентификация уже включена"}, status=status.HTTP_400_BAD_REQUEST)
        _record, _secret, uri = start_setup(request.user)
        log_event(request=request, event_type="totp_setup_started", module="users")
        return Response({"otpauth_uri": uri})


def _confirm_totp(request, target):
    """Подтверждение настройки TOTP для target. Возвращает резервные коды или Response с ошибкой."""
    record = UserTOTP.objects.filter(user=target, is_enabled=False).first()
    if record is None:
        return Response({"detail": "Сначала запустите настройку TOTP"}, status=status.HTTP_400_BAD_REQUEST)
    import pyotp

    secret = decrypt_secret(record.secret_encrypted)
    code = (request.data.get("code") or "").strip()
    if not pyotp.TOTP(secret).verify(code, valid_window=1):
        return Response({"detail": "Неверный код подтверждения"}, status=status.HTTP_400_BAD_REQUEST)
    with transaction.atomic():
        record.is_enabled = True
        record.confirmed_at = timezone.now()
        record.save(update_fields=["is_enabled", "confirmed_at"])
        codes = generate_recovery_codes(target)
        log_event(request=request, event_type="totp_enabled", module="users",
                  object_type="User", object_id=target.pk,
                  description=f"Включена двухфакторная аутентификация TOTP для пользователя {target.username}")
    return Response({"detail": "Двухфакторная аутентификация включена. Сохраните резервные коды.", "recovery_codes": codes})


class TotpConfirmView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        return _confirm_totp(request, request.user)


class TotpDisableView(APIView):
    permission_classes = [IsAuthenticated]

    def delete(self, request):
        # Отключение своей 2FA — с подтверждением паролем; чужую может сбросить только users.manage.
        user_id = request.query_params.get("user_id")
        target = request.user
        if user_id and int(user_id) != request.user.pk:
            require_perm(request, "users.manage")
            target = User.objects.filter(pk=user_id).first()
            if target is None:
                return Response({"detail": "Пользователь не найден"}, status=status.HTTP_404_NOT_FOUND)
        else:
            password = request.data.get("password") or ""
            if not request.user.check_password(password):
                return Response({"detail": "Неверный пароль"}, status=status.HTTP_400_BAD_REQUEST)
        with transaction.atomic():
            UserTOTP.objects.filter(user=target).delete()
            target.recovery_codes.all().delete()
            log_event(request=request, event_type="totp_disabled", module="users", object_type="User", object_id=target.pk,
                      description="Двухфакторная аутентификация отключена/сброшена")
        return Response({"detail": "Двухфакторная аутентификация отключена"})


class UserViewSet(viewsets.ModelViewSet):
    queryset = User.objects.order_by("username")
    serializer_class = UserSerializer

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        require_perm(request, "users.manage")

    def perform_create(self, serializer):
        user = serializer.save()
        log_event(request=self.request, event_type="user_created", module="users", object_type="User", object_id=user.pk,
                  new_values={"username": user.username})

    def perform_update(self, serializer):
        old = {"is_active": serializer.instance.is_active, "username": serializer.instance.username}
        user = serializer.save()
        log_event(request=self.request, event_type="user_updated", module="users", object_type="User", object_id=user.pk,
                  old_values=old, new_values={"is_active": user.is_active, "username": user.username})

    def perform_destroy(self, instance):
        # Защита от ошибочного удаления: себя и последнего активного администратора удалить нельзя.
        if instance.pk == self.request.user.pk:
            raise ValidationError({"detail": "Нельзя удалить текущего пользователя"})
        _record = User.objects.filter(is_superuser=True, is_active=True).exclude(pk=instance.pk).first()
        _admin_role = Role.objects.filter(code="ADMIN").first()
        _other_admin = (
            User.objects.filter(user_roles__role=_admin_role, is_active=True)
            .exclude(pk=instance.pk).distinct().first() if _admin_role else None
        )
        instance_is_admin = instance.is_superuser or (
            _admin_role is not None and instance.user_roles.filter(role=_admin_role).exists()
        )
        if instance_is_admin and _record is None and _other_admin is None:
            raise ValidationError({"detail": "Нельзя удалить единственного активного администратора системы"})
        old_values = {"username": instance.username, "role_codes": instance.role_codes}
        deleted_pk = instance.pk
        instance.delete()
        log_event(request=self.request, event_type="user_deleted", module="users",
                  object_type="User", object_id=deleted_pk, old_values=old_values,
                  description=f"Удалён пользователь {old_values['username']}")

    @action(detail=True, methods=["post"], url_path="totp-setup")
    def totp_setup(self, request, pk=None):
        # Администратор запускает включение 2FA для выбранного пользователя (раздел «Пользователи»).
        target = self.get_object()
        if totp_enabled(target):
            return Response({"detail": "Двухфакторная аутентификация уже включена"}, status=status.HTTP_400_BAD_REQUEST)
        _record, _secret, uri = start_setup(target)
        log_event(request=request, event_type="totp_setup_started", module="users",
                  object_type="User", object_id=target.pk,
                  description=f"Администратор запустил настройку 2FA (TOTP) для пользователя {target.username}")
        return Response({"otpauth_uri": uri, "username": target.username})

    @action(detail=True, methods=["post"], url_path="totp-confirm")
    def totp_confirm(self, request, pk=None):
        target = self.get_object()
        return _confirm_totp(request, target)

    @action(detail=True, methods=["post"])
    def set_password(self, request, pk=None):
        user = self.get_object()
        password = request.data.get("password") or ""
        if len(password) < 8:
            raise ValidationError({"password": "Минимум 8 символов"})
        user.set_password(password)
        user.save(update_fields=["password"])
        log_event(request=request, event_type="user_password_reset", module="users", object_type="User", object_id=user.pk)
        return Response({"detail": "Пароль изменён"})


class RoleViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Role.objects.order_by("code")
    serializer_class = RoleSerializer
    permission_classes = [IsAuthenticated]
