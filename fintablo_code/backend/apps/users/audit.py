from .models import AuditLog

SENSITIVE_KEYS = {"password", "secret", "secret_encrypted", "code", "api_key", "token"}


def _clean(values):
    if not isinstance(values, dict):
        return values
    return {k: ("***" if k.lower() in SENSITIVE_KEYS else v) for k, v in values.items()}


def client_ip(request):
    if request is None:
        return None
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    ip = forwarded.split(",")[0].strip() if forwarded else request.META.get("REMOTE_ADDR", "")
    # В dev/тестах IP может быть невалидным для GenericIPAddressField — тогда None.
    parts = ip.split(".")
    if len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
        return ip
    if ":" in ip and len(ip) <= 45:
        return ip
    return None


def log_event(request=None, user=None, event_type="", module="", object_type="", object_id="",
              old_values=None, new_values=None, description=""):
    actor = user
    if actor is None and request is not None:
        actor = getattr(request, "user", None)
        if actor is not None and not getattr(actor, "is_authenticated", False):
            actor = None
    return AuditLog.objects.create(
        user=actor if actor is not None and getattr(actor, "pk", None) else None,
        event_type=event_type,
        module=module,
        object_type=object_type,
        object_id=str(object_id or ""),
        old_values=_clean(old_values),
        new_values=_clean(new_values),
        description=description,
        ip_address=client_ip(request),
        user_agent=(request.META.get("HTTP_USER_AGENT", "")[:500] if request is not None else ""),
    )
