from rest_framework.exceptions import PermissionDenied


def require_perm(request, code):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        raise PermissionDenied("Требуется авторизация")
    if not user.has_perm_code(code):
        raise PermissionDenied(f"Нет разрешения: {code}")


def has_perm(user, code):
    return bool(user and user.is_authenticated and user.has_perm_code(code))
