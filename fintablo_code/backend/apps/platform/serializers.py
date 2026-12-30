from rest_framework import serializers

from apps.users.models import AuditLog

from .models import (
    ArchiveRun,
    BackupRun,
    IntegrationConnection,
    IntegrationSyncRecord,
    IntegrationSyncRun,
    SystemSetting,
)


class IntegrationConnectionSerializer(serializers.ModelSerializer):
    class Meta:
        model = IntegrationConnection
        fields = [
            "id", "name", "system_type", "base_url", "connection_config", "is_active",
            "last_connection_at", "created_by", "created_at", "updated_at",
        ]
        read_only_fields = ["id", "created_by", "created_at", "updated_at", "last_connection_at"]


class IntegrationSyncRecordSerializer(serializers.ModelSerializer):
    class Meta:
        model = IntegrationSyncRecord
        fields = [
            "id", "entity_type", "external_id", "operation", "status", "local_object_type",
            "local_object_id", "error_message", "processed_at",
        ]


class IntegrationSyncRunSerializer(serializers.ModelSerializer):
    connection_name = serializers.CharField(source="connection.name", read_only=True, default="")
    records = IntegrationSyncRecordSerializer(many=True, read_only=True)

    class Meta:
        model = IntegrationSyncRun
        fields = [
            "id", "connection", "connection_name", "sync_type", "source", "started_at", "finished_at",
            "status", "records_total", "records_processed", "records_created", "records_updated",
            "records_skipped", "records_errors", "error_message", "records",
        ]


class SystemSettingSerializer(serializers.ModelSerializer):
    class Meta:
        model = SystemSetting
        fields = ["id", "key", "value", "value_type", "description", "is_sensitive", "updated_by", "updated_at"]


class BackupRunSerializer(serializers.ModelSerializer):
    class Meta:
        model = BackupRun
        fields = [
            "id", "backup_type", "status", "started_at", "finished_at", "storage_location", "storage_type",
            "file_name", "file_size", "checksum", "manifest", "verification_status", "verified_at", "error_message",
        ]


class ArchiveRunSerializer(serializers.ModelSerializer):
    class Meta:
        model = ArchiveRun
        fields = [
            "id", "archive_type", "period_start", "period_end", "status", "records_count",
            "archive_location", "manifest", "checksum", "started_at", "finished_at", "error_message",
        ]


class AuditLogSerializer(serializers.ModelSerializer):
    username = serializers.CharField(source="user.username", read_only=True, default=None)

    class Meta:
        model = AuditLog
        fields = [
            "id", "user", "username", "event_type", "module", "object_type", "object_id",
            "old_values", "new_values", "description", "ip_address", "user_agent", "created_at",
        ]
