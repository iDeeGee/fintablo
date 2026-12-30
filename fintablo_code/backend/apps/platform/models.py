import hashlib
import secrets

from django.conf import settings
from django.db import models


def hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode()).hexdigest()


class IntegrationConnection(models.Model):
    name = models.CharField(max_length=150)
    system_type = models.CharField(max_length=50, default="ONEC_KA")  # ONEC_KA / другой адаптер
    base_url = models.URLField(max_length=500, blank=True)
    connection_config = models.JSONField(default=dict, blank=True)
    api_key_hash = models.CharField(max_length=64, db_index=True)
    is_active = models.BooleanField(default=True)
    last_connection_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "integration_connections"

    def set_new_api_key(self):
        raw = "ft_" + secrets.token_urlsafe(32)
        self.api_key_hash = hash_key(raw)
        return raw


class IntegrationSyncRun(models.Model):
    connection = models.ForeignKey(
        IntegrationConnection, on_delete=models.SET_NULL, null=True, blank=True, related_name="sync_runs"
    )
    sync_type = models.CharField(max_length=50, default="PUSH")  # PUSH (1C->Web) / PULL / MANUAL
    source = models.CharField(max_length=30, default="API")  # API / UI / COMMAND
    started_at = models.DateTimeField(auto_now_add=True, db_index=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=20, default="RUNNING")  # RUNNING/SUCCESS/PARTIAL/FAILED/CANCELLED
    records_total = models.IntegerField(default=0)
    records_processed = models.IntegerField(default=0)
    records_created = models.IntegerField(default=0)
    records_updated = models.IntegerField(default=0)
    records_skipped = models.IntegerField(default=0)
    records_errors = models.IntegerField(default=0)
    error_message = models.TextField(blank=True)
    initiated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        db_table = "integration_sync_runs"
        ordering = ["-started_at"]


class IntegrationSyncRecord(models.Model):
    sync_run = models.ForeignKey(IntegrationSyncRun, on_delete=models.CASCADE, related_name="records")
    entity_type = models.CharField(max_length=100)
    external_id = models.CharField(max_length=255, db_index=True)
    operation = models.CharField(max_length=30, default="CREATE")  # CREATE/UPDATE/DUPLICATE/SKIP/ERROR
    status = models.CharField(max_length=20, default="SUCCESS")  # SUCCESS/DUPLICATE/ERROR
    local_object_type = models.CharField(max_length=100, blank=True)
    local_object_id = models.IntegerField(null=True, blank=True)
    error_message = models.TextField(blank=True)
    raw_data = models.JSONField(default=dict, blank=True)
    processed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "integration_sync_records"


class SystemSetting(models.Model):
    key = models.CharField(max_length=150, unique=True, db_index=True)
    value = models.JSONField()
    value_type = models.CharField(max_length=30, default="json")
    description = models.TextField(blank=True)
    is_sensitive = models.BooleanField(default=False)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "system_settings"

    @classmethod
    def get_value(cls, key, default=None):
        row = cls.objects.filter(key=key).first()
        if row is None:
            return default
        return row.value

    @classmethod
    def set_value(cls, key, value, user=None, description=""):
        row, _ = cls.objects.update_or_create(
            key=key, defaults={"value": value, "updated_by": user, "description": description or key}
        )
        return row


class BackupRun(models.Model):
    backup_type = models.CharField(max_length=20, default="DATABASE")  # DATABASE/FILES/FULL/BACKUP/VERIFY/RESTORE
    status = models.CharField(max_length=25, default="RUNNING")  # RUNNING/SUCCESS/FAILED/VERIFICATION_FAILED
    started_at = models.DateTimeField(auto_now_add=True, db_index=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    storage_location = models.CharField(max_length=500, blank=True)
    storage_type = models.CharField(max_length=50, blank=True)  # LOCAL / NETWORK / NAS
    file_name = models.CharField(max_length=255, blank=True)
    file_size = models.BigIntegerField(default=0)
    checksum = models.CharField(max_length=128, blank=True)
    manifest = models.JSONField(default=dict, blank=True)
    source_backup = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    verification_status = models.CharField(max_length=30, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    error_message = models.TextField(blank=True)
    initiated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        db_table = "backup_runs"
        ordering = ["-started_at"]


class ArchiveRun(models.Model):
    archive_type = models.CharField(max_length=50, default="FILES")
    period_start = models.DateField(null=True, blank=True)
    period_end = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=20, default="RUNNING")
    records_count = models.BigIntegerField(default=0)
    archive_location = models.CharField(max_length=500, blank=True)
    manifest = models.JSONField(default=dict, blank=True)
    checksum = models.CharField(max_length=128, blank=True)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    error_message = models.TextField(blank=True)
    initiated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        db_table = "archive_runs"
        ordering = ["-started_at"]
