"""TOTP (RFC 6238): шифрование секрета Fernet-ключом вне БД, одноразовые коды."""
import base64
import hashlib
import secrets

import pyotp
from cryptography.fernet import Fernet
from django.conf import settings
from django.utils import timezone

from .models import UserRecoveryCode, UserTOTP


def _fernet():
    key = getattr(settings, "TOTP_ENCRYPTION_KEY", "")
    if not key:
        key = base64.urlsafe_b64encode(hashlib.sha256(settings.SECRET_KEY.encode()).digest()).decode()
    return Fernet(key.encode() if isinstance(key, str) else key)


def encrypt_secret(secret: str) -> str:
    return _fernet().encrypt(secret.encode()).decode()


def decrypt_secret(encrypted: str) -> str:
    return _fernet().decrypt(encrypted.encode()).decode()


def hash_value(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def start_setup(user):
    secret = pyotp.random_base32()
    totp_record, _ = UserTOTP.objects.update_or_create(
        user=user, defaults={"secret_encrypted": encrypt_secret(secret), "is_enabled": False, "confirmed_at": None}
    )
    uri = pyotp.TOTP(secret).provisioning_uri(name=user.username, issuer_name="Финансовое табло")
    return totp_record, secret, uri


def verify_code(user, code: str) -> bool:
    """Проверка TOTP-кода или резервного кода. Один TOTP-код нельзя использовать дважды."""
    code = (code or "").strip().replace(" ", "")
    record = UserTOTP.objects.filter(user=user, is_enabled=True).first()
    if record and code.isdigit():
        secret = decrypt_secret(record.secret_encrypted)
        totp = pyotp.TOTP(secret)
        step = int(timezone.now().timestamp()) // 30
        for candidate_step in (step - 1, step, step + 1):
            candidate = pyotp.TOTP(secret).at(candidate_step * 30)
            if secrets.compare_digest(candidate, code):
                h = hash_value(f"{secret}:{candidate_step}")
                if record.last_code_hash == h:
                    return False  # повторное использование того же кода
                record.last_code_hash = h
                record.last_used_at = timezone.now()
                record.save(update_fields=["last_code_hash", "last_used_at"])
                return True
        return False
    # Резервный код: только хеш в БД, одноразовый.
    h = hash_value(code.lower())
    recovery = UserRecoveryCode.objects.filter(user=user, code_hash=h, used_at__isnull=True).first()
    if recovery:
        recovery.used_at = timezone.now()
        recovery.save(update_fields=["used_at"])
        if record:
            record.last_used_at = timezone.now()
            record.save(update_fields=["last_used_at"])
        return True
    return False


def generate_recovery_codes(user, count=10):
    UserRecoveryCode.objects.filter(user=user, used_at__isnull=True).delete()
    codes = []
    for _ in range(count):
        raw = secrets.token_hex(5).upper()
        plain = f"{raw[:5]}-{raw[5:]}"
        codes.append(plain)
        UserRecoveryCode.objects.create(user=user, code_hash=hash_value(plain.lower()))
    return codes


def totp_enabled(user) -> bool:
    return UserTOTP.objects.filter(user=user, is_enabled=True).exists()
