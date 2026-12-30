from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction as db_transaction
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.finance.models import (
    AccountBalanceSnapshot,
    BankAccount,
    FinancialCategory,
    FinancialTransaction,
    TransactionSource,
)
from apps.finance.services import ensure_valuation, get_or_create_counterparty, try_auto_classify
from apps.users.audit import log_event
from apps.users.permissions import require_perm

from .models import (
    ArchiveRun,
    BackupRun,
    IntegrationConnection,
    IntegrationSyncRecord,
    IntegrationSyncRun,
    SystemSetting,
    hash_key,
)
from .serializers import (
    ArchiveRunSerializer,
    BackupRunSerializer,
    IntegrationConnectionSerializer,
    IntegrationSyncRunSerializer,
    SystemSettingSerializer,
)
from .services import create_archive, create_backup


def authenticate_api_key(request):
    """API-ключ подключения 1С (хеш в БД) или демо-ключ окружения для локальной проверки.
    Возвращает (connection_or_None, ok). ok=False — ключ отсутствует/неверен."""
    raw = (request.headers.get("X-API-Key") or request.META.get("HTTP_X_API_KEY") or "").strip()
    if not raw:
        return None, False
    connection = IntegrationConnection.objects.filter(api_key_hash=hash_key(raw), is_active=True).first()
    if connection:
        return connection, True
    if settings.ONEC_DEMO_API_KEY and raw == settings.ONEC_DEMO_API_KEY:
        return None, True
    return None, False


class ApiKeyRequiredMixin:
    def require_api_key(self, request):
        connection, ok = authenticate_api_key(request)
        if not ok:
            raise PermissionDenied("Некорректный или отсутствующий заголовок X-API-Key")
        if connection:
            connection.last_connection_at = timezone.now()
            connection.save(update_fields=["last_connection_at"])
        return connection


def _start_run(connection, sync_type, source="API", user=None):
    return IntegrationSyncRun.objects.create(
        connection=connection, sync_type=sync_type, source=source, status="RUNNING", initiated_by=user
    )


def _finish_run(run):
    total = run.records_created + run.records_skipped + run.records_errors + run.records_updated
    run.records_total = total
    run.records_processed = total
    if run.records_errors and (run.records_created or run.records_updated):
        run.status = "PARTIAL"
    elif run.records_errors:
        run.status = "FAILED"
    else:
        run.status = "SUCCESS"
    run.finished_at = timezone.now()
    run.save()


class OneCCounterpartiesView(ApiKeyRequiredMixin, APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        connection = self.require_api_key(request)
        items = request.data.get("items") if isinstance(request.data, dict) else request.data
        if not isinstance(items, list):
            raise ValidationError({"items": "Ожидается массив объектов"})
        run = _start_run(connection, "COUNTERPARTIES_PUSH")
        legal = None
        results = []
        for item in items:
            try:
                legal = legal or _legal_entity()
                cp = get_or_create_counterparty(legal, item.get("name", ""), item.get("inn", ""))
                if cp is None:
                    raise ValueError("Не указаны наименование и ИНН контрагента")
                if item.get("kpp"):
                    cp.kpp = item["kpp"]
                    cp.save(update_fields=["kpp"])
                run.records_created += 1
                IntegrationSyncRecord.objects.create(
                    sync_run=run, entity_type="Counterparty", external_id=str(item.get("external_id") or cp.inn or cp.name),
                    operation="CREATE", status="SUCCESS", local_object_type="Counterparty", local_object_id=cp.pk,
                    raw_data=item,
                )
                results.append({"external_id": item.get("external_id"), "status": "ok", "local_id": cp.pk})
            except Exception as exc:  # noqa: BLE001
                run.records_errors += 1
                IntegrationSyncRecord.objects.create(
                    sync_run=run, entity_type="Counterparty", external_id=str(item.get("external_id") or ""),
                    operation="ERROR", status="ERROR", error_message=str(exc), raw_data=item if isinstance(item, dict) else {},
                )
                results.append({"external_id": item.get("external_id"), "status": "error", "error": str(exc)})
        _finish_run(run)
        log_event(request=request, event_type="onec_counterparties_received", module="integrations",
                  new_values={"created": run.records_created, "errors": run.records_errors})
        return Response({"sync_run_id": run.pk, "status": run.status, "results": results})


def _legal_entity():
    from apps.finance.models import LegalEntity

    legal = LegalEntity.objects.filter(is_active=True).order_by("id").first()
    if legal is None:
        raise ValueError("Не создано юридическое лицо (выполните seed_demo)")
    return legal


class OneCTransactionsView(ApiKeyRequiredMixin, APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        connection = self.require_api_key(request)
        items = request.data.get("items") if isinstance(request.data, dict) else request.data
        if isinstance(items, dict):
            items = [items]
        if not isinstance(items, list):
            raise ValidationError({"items": "Ожидается массив объектов или один объект"})
        run = _start_run(connection, "TRANSACTIONS_PUSH")
        results = []
        for item in items:
            external_id = str(item.get("external_id") or "").strip()
            entity_type = str(item.get("external_object_type") or "PaymentDocument")
            try:
                if not external_id:
                    raise ValueError("Поле external_id обязательно для идемпотентности")
                existing = TransactionSource.objects.filter(
                    source_system="ONEC", external_object_type=entity_type, external_id=external_id
                ).select_related("transaction").first()
                if existing:
                    run.records_skipped += 1
                    IntegrationSyncRecord.objects.create(
                        sync_run=run, entity_type=entity_type, external_id=external_id,
                        operation="DUPLICATE", status="DUPLICATE",
                        local_object_type="FinancialTransaction", local_object_id=existing.transaction_id,
                        raw_data=item,
                    )
                    results.append({"external_id": external_id, "status": "duplicate", "local_id": existing.transaction_id})
                    continue
                account_number = str(item.get("bank_account_number") or "").strip()
                account = BankAccount.objects.filter(account_number=account_number).first()
                if account is None:
                    raise ValueError(f"Счёт {account_number} не найден в системе")
                legal = account.legal_entity
                counterparty = get_or_create_counterparty(
                    legal, item.get("counterparty_name", ""), item.get("counterparty_inn", "")
                )
                direction = str(item.get("direction") or "INCOME").upper()
                if direction not in ("INCOME", "EXPENSE"):
                    raise ValueError("direction должна быть INCOME или EXPENSE")
                with db_transaction.atomic():
                    tx = FinancialTransaction.objects.create(
                        legal_entity=legal, bank_account=account, counterparty=counterparty,
                        currency_id=str(item.get("currency_code") or account.currency_id).upper(),
                        operation_date=item.get("operation_date"),
                        amount=Decimal(str(item.get("amount", "0"))),
                        direction=direction,
                        purpose=str(item.get("purpose") or ""),
                        counterparty_name=str(item.get("counterparty_name") or ""),
                        counterparty_inn=str(item.get("counterparty_inn") or ""),
                        origin=FinancialTransaction.Origin.ONEC,
                    )
                    TransactionSource.objects.create(
                        transaction=tx, source_system="ONEC", external_object_type=entity_type,
                        external_id=external_id,
                        source_reference=f"Подключение: {connection.name if connection else 'demo'}; документ: {item.get('document_number', '')}",
                    )
                    ensure_valuation(tx)
                try_auto_classify(tx, reason="Автоматическая классификация операции из 1С")
                run.records_created += 1
                IntegrationSyncRecord.objects.create(
                    sync_run=run, entity_type=entity_type, external_id=external_id,
                    operation="CREATE", status="SUCCESS",
                    local_object_type="FinancialTransaction", local_object_id=tx.pk, raw_data=item,
                )
                results.append({"external_id": external_id, "status": "created", "local_id": tx.pk})
            except Exception as exc:  # noqa: BLE001 - ошибка одного объекта не прерывает пакет
                run.records_errors += 1
                IntegrationSyncRecord.objects.create(
                    sync_run=run, entity_type=entity_type, external_id=external_id,
                    operation="ERROR", status="ERROR", error_message=str(exc),
                    raw_data=item if isinstance(item, dict) else {},
                )
                results.append({"external_id": external_id, "status": "error", "error": str(exc)})
        _finish_run(run)
        log_event(request=request, event_type="onec_transactions_received", module="integrations",
                  new_values={"created": run.records_created, "duplicates": run.records_skipped, "errors": run.records_errors})
        return Response({"sync_run_id": run.pk, "status": run.status, "results": results})


class OneCBalancesView(ApiKeyRequiredMixin, APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        connection = self.require_api_key(request)
        items = request.data.get("items") if isinstance(request.data, dict) else request.data
        if not isinstance(items, list):
            raise ValidationError({"items": "Ожидается массив объектов"})
        run = _start_run(connection, "BALANCES_PUSH")
        results = []
        for item in items:
            try:
                account = BankAccount.objects.filter(account_number=str(item.get("bank_account_number") or "")).first()
                if account is None:
                    raise ValueError("Счёт не найден")
                snapshot = AccountBalanceSnapshot.objects.create(
                    bank_account=account,
                    currency_id=str(item.get("currency_code") or account.currency_id).upper(),
                    source_system=AccountBalanceSnapshot.Source.ONEC,
                    balance_type=AccountBalanceSnapshot.BalanceType.AS_OF,
                    balance_date=item.get("balance_date"),
                    balance_amount=Decimal(str(item.get("balance_amount", "0"))),
                )
                run.records_created += 1
                IntegrationSyncRecord.objects.create(
                    sync_run=run, entity_type="Balance", external_id=str(item.get("external_id") or f"{account.account_number}:{item.get('balance_date')}"),
                    operation="CREATE", status="SUCCESS", local_object_type="AccountBalanceSnapshot",
                    local_object_id=snapshot.pk, raw_data=item,
                )
                results.append({"status": "created", "local_id": snapshot.pk})
            except Exception as exc:  # noqa: BLE001
                run.records_errors += 1
                results.append({"status": "error", "error": str(exc)})
        _finish_run(run)
        return Response({"sync_run_id": run.pk, "status": run.status, "results": results})


class OneCCategoriesView(ApiKeyRequiredMixin, APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        connection = self.require_api_key(request)
        items = request.data.get("items") if isinstance(request.data, dict) else request.data
        if not isinstance(items, list):
            raise ValidationError({"items": "Ожидается массив объектов"})
        run = _start_run(connection, "CATEGORIES_PUSH")
        results = []
        for item in items:
            try:
                category, _created = FinancialCategory.objects.update_or_create(
                    code=str(item.get("code") or "").strip(),
                    defaults={
                        "name": str(item.get("name") or "Статья"),
                        "category_type": str(item.get("category_type") or "EXPENSE").upper(),
                        "is_active": True,
                    },
                )
                if not item.get("code"):
                    raise ValueError("Поле code обязательно")
                run.records_created += 1
                results.append({"code": category.code, "status": "ok"})
            except Exception as exc:  # noqa: BLE001
                run.records_errors += 1
                results.append({"status": "error", "error": str(exc)})
        _finish_run(run)
        return Response({"sync_run_id": run.pk, "status": run.status, "results": results})


class OneCExportTransactionsView(ApiKeyRequiredMixin, APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        self.require_api_key(request)
        since = request.query_params.get("since")
        qs = FinancialTransaction.objects.select_related("bank_account", "counterparty").order_by("operation_date", "id")
        if since:
            qs = qs.filter(updated_at__gte=since)
        items = [
            {
                "id": tx.pk, "operation_date": str(tx.operation_date), "amount": str(tx.amount),
                "direction": tx.direction, "currency_code": tx.currency_id,
                "bank_account_number": tx.bank_account.account_number, "purpose": tx.purpose,
                "counterparty_name": (tx.counterparty.name if tx.counterparty else tx.counterparty_name),
                "is_internal_transfer": tx.is_internal_transfer, "origin": tx.origin, "status": tx.status,
            }
            for tx in qs
        ]
        return Response({"items": items, "count": len(items), "note": "Выгрузка для 1С; документы в 1С системой не создаются"})


class IntegrationConnectionViewSet(viewsets.ModelViewSet):
    queryset = IntegrationConnection.objects.order_by("-created_at")
    serializer_class = IntegrationConnectionSerializer

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            require_perm(request, "integrations.manage")
        else:
            require_perm(request, "integrations.view")

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        connection = IntegrationConnection(**serializer.validated_data)
        raw_key = connection.set_new_api_key()
        connection.created_by = request.user
        connection.save()
        log_event(request=request, event_type="integration_connection_created", module="integrations",
                  object_type="IntegrationConnection", object_id=connection.pk, new_values={"name": connection.name})
        data = IntegrationConnectionSerializer(connection).data
        data["api_key_once"] = raw_key  # показывается один раз при создании
        return Response(data, status=status.HTTP_201_CREATED)


class IntegrationSyncRunViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = IntegrationSyncRun.objects.select_related("connection").prefetch_related("records")
    serializer_class = IntegrationSyncRunSerializer
    permission_classes = [IsAuthenticated]

    def list(self, request, *args, **kwargs):
        require_perm(request, "integrations.view")
        return super().list(request, *args, **kwargs)

    def retrieve(self, request, *args, **kwargs):
        require_perm(request, "integrations.view")
        return super().retrieve(request, *args, **kwargs)


class SystemSettingsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        require_perm(request, "system.settings.manage")
        settings_map = {
            row.key: row.value for row in SystemSetting.objects.all() if not row.is_sensitive
        }
        defaults = {
            "base_currency": "RUB",
            "auto_classification_enabled": True,
            "backup_enabled": True,
            "backup_frequency": "daily",
            "backup_retention_days": 90,
            "archive_enabled": True,
            "default_timezone": "Europe/Moscow",
            "one_c_sync_enabled": True,
        }
        defaults.update(settings_map)
        return Response(defaults)

    def patch(self, request):
        require_perm(request, "system.settings.manage")
        updated = []
        for key, value in (request.data or {}).items():
            old = SystemSetting.get_value(key)
            SystemSetting.set_value(key, value, user=request.user)
            log_event(request=request, event_type="system_setting_changed", module="system",
                      object_type="SystemSetting", object_id=key, old_values={key: old}, new_values={key: value})
            updated.append(key)
        return Response({"updated": updated})


class BackupViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = BackupRun.objects.order_by("-started_at")
    serializer_class = BackupRunSerializer

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        require_perm(request, "system.backups.manage")

    @action(detail=False, methods=["post"])
    def run_now(self, request):
        run = create_backup(user=request.user)
        log_event(request=request, event_type="backup_created", module="system", object_type="BackupRun",
                  object_id=run.pk, new_values={"status": run.status, "checksum": run.checksum})
        return Response(BackupRunSerializer(run).data, status=status.HTTP_201_CREATED if run.status == "SUCCESS" else status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=["post"])
    def archive_now(self, request):
        run = create_archive(user=request.user)
        log_event(request=request, event_type="archive_created", module="system", object_type="ArchiveRun",
                  object_id=run.pk, new_values={"status": run.status, "checksum": run.checksum})
        return Response(ArchiveRunSerializer(run).data, status=status.HTTP_201_CREATED if run.status == "SUCCESS" else status.HTTP_500_INTERNAL_SERVER_ERROR)


class AuditLogViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAuthenticated]
    serializer_class = None  # заменяется ниже через локальный сериалайзер

    def get_queryset(self):
        from apps.users.models import AuditLog

        require_perm(self.request, "audit.view")
        qs = AuditLog.objects.select_related("user").order_by("-created_at")
        params = self.request.query_params
        if params.get("event_type"):
            qs = qs.filter(event_type=params["event_type"])
        if params.get("module"):
            qs = qs.filter(module=params["module"])
        if params.get("date_from"):
            qs = qs.filter(created_at__date__gte=params["date_from"])
        if params.get("date_to"):
            qs = qs.filter(created_at__date__lte=params["date_to"])
        return qs

    def get_serializer_class(self):
        from .serializers import AuditLogSerializer

        return AuditLogSerializer

    @action(detail=False, methods=["post"], url_path="clear")
    def clear(self, request):
        """Очистка журнала аудита: полностью, за последние N дней или за произвольный период.

        Доступно только с правом system.settings.manage (роль ADMIN). После очистки в журнал
        пишется одна запись о самой очистке, поэтому полностью пустым он не остаётся.
        """
        require_perm(request, "system.settings.manage")
        from apps.users.models import AuditLog

        period = str(request.data.get("period") or request.query_params.get("period") or "all").strip()
        qs = AuditLog.objects.all()
        period_label = "полностью"
        if period == "custom":
            date_from_raw = request.data.get("date_from") or request.query_params.get("date_from")
            date_to_raw = request.data.get("date_to") or request.query_params.get("date_to")
            if not date_from_raw or not date_to_raw:
                raise ValidationError({"detail": "Для произвольного периода укажите даты начала и окончания"})
            try:
                date_from = date.fromisoformat(str(date_from_raw))
                date_to = date.fromisoformat(str(date_to_raw))
            except ValueError as exc:
                raise ValidationError({"detail": f"Некорректная дата: {exc}"}) from exc
            if date_to < date_from:
                raise ValidationError({"detail": "Дата окончания должна быть не раньше даты начала"})
            qs = qs.filter(created_at__date__gte=date_from, created_at__date__lte=date_to)
            period_label = f"за период {date_from.isoformat()} — {date_to.isoformat()}"
        elif period in ("7", "30", "90", "180", "365"):
            days = int(period)
            since = timezone.now() - timedelta(days=days)
            qs = qs.filter(created_at__gte=since)
            period_label = f"за последние {days} дн."
        elif period != "all":
            raise ValidationError({"detail": "Недопустимый период очистки. Допустимо: all, 7, 30, 90, 180, 365, custom"})
        deleted, _details = qs.delete()
        log_event(request=request, event_type="audit_cleared", module="system",
                  new_values={"deleted": deleted, "period": period, "period_label": period_label},
                  description=f"Очищен журнал аудита ({period_label}): удалено записей: {deleted}")
        return Response({"deleted": deleted, "period": period, "period_label": period_label})
