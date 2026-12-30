import csv
import hashlib
import io
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.db import transaction as db_transaction
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.users.audit import log_event
from apps.users.permissions import has_perm, require_perm

from .cbr import refresh_daily
from .importers import parse_statement
from .invoice import build_invoice_data, render_invoice_pdf, render_plan_fact_pdf
from .models import (
    BankAccount,
    BankStatement,
    BankStatementLine,
    Budget,
    ClassificationRule,
    Counterparty,
    Currency,
    ExchangeRate,
    FinancialCategory,
    FinancialTransaction,
    InternalTransferPair,
    StatementImport,
    TransactionSource,
)
from .serializers import (
    AllocationSerializer,
    BankAccountSerializer,
    BudgetSerializer,
    CategorySerializer,
    ClassificationRuleSerializer,
    CounterpartySerializer,
    CurrencySerializer,
    ExchangeRateSerializer,
    ManualTransactionSerializer,
    StatementImportSerializer,
    TransactionListSerializer,
)
from .services import (
    amount_in_rub,
    apply_allocations,
    calculated_balance,
    detect_internal_transfer_for,
    ensure_valuation,
    get_or_create_counterparty,
    latest_snapshot,
    make_fingerprint,
    plan_fact_rows,
    prior_exchange_rate,
    try_auto_classify,
)


def require_any_perm(request, codes):
    if getattr(request, "user", None) is None or not request.user.is_authenticated:
        raise PermissionDenied("Требуется авторизация")
    if request.user.is_superuser or any(request.user.has_perm_code(c) for c in codes):
        return
    raise PermissionDenied("Недостаточно прав: " + ", ".join(codes))


def parse_period(request):
    today = date.today()
    date_from_raw = request.query_params.get("date_from") or request.data.get("date_from")
    date_to_raw = request.query_params.get("date_to") or request.data.get("date_to")
    try:
        date_from = date.fromisoformat(date_from_raw) if date_from_raw else today.replace(day=1)
        date_to = date.fromisoformat(date_to_raw) if date_to_raw else today
    except ValueError as exc:
        raise ValidationError({"detail": f"Некорректная дата: {exc}"}) from exc
    if date_to < date_from:
        raise ValidationError({"detail": "date_to должна быть не раньше date_from"})
    return date_from, date_to


def active_transactions(date_from=None, date_to=None, internal=None):
    qs = FinancialTransaction.objects.filter(status=FinancialTransaction.Status.ACTIVE).select_related(
        "bank_account", "counterparty", "currency"
    )
    if date_from:
        qs = qs.filter(operation_date__gte=date_from)
    if date_to:
        qs = qs.filter(operation_date__lte=date_to)
    if internal is not None:
        qs = qs.filter(is_internal_transfer=internal)
    return qs


def rub_total_for(qs):
    total = Decimal("0")
    unvalued = 0
    for tx in qs:
        value = amount_in_rub(tx)
        if value is None:
            unvalued += 1
        else:
            total += value
    return total, unvalued


def convert_to_rub(amount, currency_code, on_date):
    if currency_code == "RUB":
        return Decimal(amount)
    _rate, per_unit = prior_exchange_rate(currency_code, on_date)
    if per_unit is None:
        return None
    return Decimal(amount) * per_unit


class CurrencyViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Currency.objects.order_by("code")
    serializer_class = CurrencySerializer
    permission_classes = [IsAuthenticated]


class BankAccountViewSet(viewsets.ModelViewSet):
    queryset = BankAccount.objects.select_related("bank", "currency", "legal_entity").order_by("name")
    serializer_class = BankAccountSerializer

    def get_permissions(self):
        return [IsAuthenticated()]

    def perform_create(self, serializer):
        require_any_perm(self.request, ["users.manage", "transactions.create"])
        if not serializer.validated_data.get("legal_entity_id"):
            from .models import LegalEntity

            legal = LegalEntity.objects.filter(is_active=True).order_by("id").first()
            if legal is None:
                raise ValidationError({"legal_entity": "Сначала создайте юридическое лицо (seed_demo)"})
            serializer.validated_data["legal_entity"] = legal
        account = serializer.save()
        log_event(request=self.request, event_type="bank_account_created", module="accounts",
                  object_type="BankAccount", object_id=account.pk, new_values={"name": account.name})

    def perform_update(self, serializer):
        require_any_perm(self.request, ["users.manage", "transactions.create"])
        serializer.save()

    def perform_destroy(self, instance):
        require_any_perm(self.request, ["users.manage", "transactions.create"])
        # Счёт с историей операций/выписок нельзя удалять физически (FK PROTECT): это исказило бы
        # финансовые остатки и аудит. Такой счёт следует деактивировать (is_active=false).
        related = []
        if instance.transactions.exists():
            related.append(f"операций: {instance.transactions.count()}")
        if instance.statement_imports.exists():
            related.append(f"импортов выписок: {instance.statement_imports.count()}")
        if instance.bank_statements.exists():
            related.append(f"выписок: {instance.bank_statements.count()}")
        if instance.balance_snapshots.exists():
            related.append(f"снимков остатков: {instance.balance_snapshots.count()}")
        if related:
            raise ValidationError(
                {"detail": "Счёт нельзя удалить: по нему есть история (" + ", ".join(related) + "). "
                           "Деактивируйте счёт (is_active=false), чтобы сохранить историю."}
            )
        old_values = {
            "name": instance.name, "account_number": instance.account_number,
            "bank_name": instance.bank.name, "currency": instance.currency_id,
        }
        deleted_pk = instance.pk
        instance.delete()
        log_event(request=self.request, event_type="bank_account_deleted", module="accounts",
                  object_type="BankAccount", object_id=deleted_pk, old_values=old_values,
                  description=f"Удалён банковский счёт «{old_values['name']}» ({old_values['account_number']})")

    @action(detail=False, methods=["get"])
    def balances(self, request):
        _from, date_to = parse_period(request)
        result = []
        for account in self.get_queryset():
            bank_snapshot = latest_snapshot(account, source="BANK", on_date=date_to)
            onec_snapshot = latest_snapshot(account, source="ONEC", on_date=date_to)
            calculated = calculated_balance(account, on_date=date_to)
            result.append({
                "account_id": account.pk,
                "name": account.name,
                "account_number": account.account_number,
                "bank_name": account.bank.name,
                "currency_code": account.currency_id,
                "is_active": account.is_active,
                "balance_bank": str(bank_snapshot.balance_amount) if bank_snapshot else None,
                "balance_onec": str(onec_snapshot.balance_amount) if onec_snapshot else None,
                "balance_calculated": str(calculated),
                "balance_calculated_rub": str(convert_to_rub(calculated, account.currency_id, date_to)) if convert_to_rub(calculated, account.currency_id, date_to) is not None else None,
            })
        return Response(result)


class CounterpartyViewSet(viewsets.ModelViewSet):
    queryset = Counterparty.objects.order_by("name")
    serializer_class = CounterpartySerializer

    def perform_create(self, serializer):
        require_perm(self.request, "transactions.create")
        serializer.save()


class CategoryViewSet(viewsets.ModelViewSet):
    queryset = FinancialCategory.objects.order_by("category_type", "sort_order", "name")
    serializer_class = CategorySerializer

    def perform_create(self, serializer):
        require_perm(self.request, "classification.rules.manage")
        serializer.save()

    def perform_update(self, serializer):
        require_perm(self.request, "classification.rules.manage")
        serializer.save()

    def perform_destroy(self, instance):
        require_perm(self.request, "classification.rules.manage")
        if instance.allocations.exists() or instance.budget_items.exists():
            raise ValidationError({"detail": "Категория использовалась в операциях или бюджете: вместо удаления архивируйте (is_active=false)"})
        instance.delete()


class ClassificationRuleViewSet(viewsets.ModelViewSet):
    queryset = ClassificationRule.objects.select_related("category")
    serializer_class = ClassificationRuleSerializer

    def perform_create(self, serializer):
        require_perm(self.request, "classification.rules.manage")
        rule = serializer.save(created_by=self.request.user)
        log_event(request=self.request, event_type="classification_rule_created", module="classification",
                  object_type="ClassificationRule", object_id=rule.pk, new_values={"name": rule.name, "priority": rule.priority})

    def perform_update(self, serializer):
        require_perm(self.request, "classification.rules.manage")
        serializer.save()


class ExchangeRateViewSet(viewsets.ModelViewSet):
    queryset = ExchangeRate.objects.select_related("currency").order_by("-rate_date")
    serializer_class = ExchangeRateSerializer

    def perform_create(self, serializer):
        require_any_perm(self.request, ["users.manage", "transactions.create"])
        data = serializer.validated_data
        if not data.get("rate_per_unit"):
            data["rate_per_unit"] = data["rate_value"] / (data.get("nominal") or Decimal("1"))
        serializer.save()

    @action(detail=False, methods=["post"])
    def refresh(self, request):
        require_any_perm(request, ["users.manage", "transactions.create"])
        try:
            saved = refresh_daily()
        except Exception as exc:  # noqa: BLE001 - внешний сервис ЦБ может быть недоступен
            log_event(request=request, event_type="exchange_rates_refresh_failed", module="currencies", description=str(exc))
            return Response(
                {"detail": f"Не удалось получить курсы ЦБ РФ: {exc}. Система продолжает работу на сохранённых курсах."},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        log_event(request=request, event_type="exchange_rates_refreshed", module="currencies", new_values={"saved": saved})
        return Response({"detail": f"Сохранено курсов: {saved}", "saved": saved})


class TransactionViewSet(viewsets.ModelViewSet):
    serializer_class = TransactionListSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        qs = FinancialTransaction.objects.select_related("bank_account", "counterparty", "currency").prefetch_related(
            "allocations__category", "valuations", "classification"
        )
        params = self.request.query_params
        if params.get("date_from"):
            qs = qs.filter(operation_date__gte=params["date_from"])
        if params.get("date_to"):
            qs = qs.filter(operation_date__lte=params["date_to"])
        if params.get("account"):
            qs = qs.filter(bank_account_id=params["account"])
        if params.get("currency"):
            qs = qs.filter(currency_id=params["currency"])
        if params.get("counterparty"):
            qs = qs.filter(counterparty_id=params["counterparty"])
        if params.get("direction"):
            qs = qs.filter(direction=params["direction"])
        if params.get("origin"):
            qs = qs.filter(origin=params["origin"])
        if params.get("status"):
            qs = qs.filter(status=params["status"])
        if params.get("q"):
            qs = qs.filter(purpose__icontains=params["q"])
        if params.get("category"):
            qs = qs.filter(allocations__category_id=params["category"]).distinct()
        if params.get("classification_status"):
            qs = qs.filter(classification__status=params["classification_status"])
        if params.get("unclassified") in ("1", "true", "True"):
            qs = qs.exclude(classification__status__in=["CLASSIFIED", "CONFIRMED"])
        return qs.order_by("-operation_date", "-id")

    def get_serializer_class(self):
        if self.action == "create":
            return ManualTransactionSerializer
        return TransactionListSerializer

    def create(self, request, *args, **kwargs):
        require_perm(request, "transactions.create")
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        comment = (serializer.validated_data.get("comment") or "").strip()
        if not comment:
            raise ValidationError({"comment": "Для ручной операции укажите комментарий/причину создания"})
        with db_transaction.atomic():
            tx = serializer.save(created_by=request.user, creation_comment=comment)
            if tx.counterparty_name or tx.counterparty_inn:
                tx.counterparty = get_or_create_counterparty(
                    tx.legal_entity, tx.counterparty_name, tx.counterparty_inn
                )
                tx.save(update_fields=["counterparty"])
            TransactionSource.objects.create(
                transaction=tx, source_system="MANUAL", external_object_type="ManualTransaction",
                external_id=f"manual-{tx.pk}", source_reference=comment,
            )
            ensure_valuation(tx)
            try_auto_classify(tx, user=request.user, reason="Автоматическая классификация ручной операции")
            log_event(request=request, event_type="transaction_created_manual", module="transactions",
                      object_type="FinancialTransaction", object_id=tx.pk,
                      new_values={"amount": str(tx.amount), "direction": tx.direction, "comment": comment})
        tx.refresh_from_db()
        return Response(TransactionListSerializer(tx).data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        require_perm(request, "transactions.edit")
        raise ValidationError({"detail": "Исходные реквизиты операции не редактируются. Аналитические изменения выполняются классификацией/распределениями."})

    def destroy(self, request, *args, **kwargs):
        require_perm(request, "transactions.edit")
        tx = self.get_object()
        reason = (request.data.get("reason") or "").strip()
        if not reason:
            raise ValidationError({"reason": "Укажите причину отмены операции"})
        tx.status = FinancialTransaction.Status.CANCELLED
        tx.cancellation_reason = reason
        tx.save(update_fields=["status", "cancellation_reason", "updated_at"])
        log_event(request=request, event_type="transaction_cancelled", module="transactions",
                  object_type="FinancialTransaction", object_id=tx.pk, new_values={"reason": reason})
        return Response({"detail": "Операция отменена (запись сохранена для аудита)"})

    @action(detail=True, methods=["post"])
    def classify(self, request, pk=None):
        require_perm(request, "transactions.classify")
        tx = self.get_object()
        serializer = AllocationSerializer(data=request.data.get("allocations"), many=True)
        serializer.is_valid(raise_exception=True)
        allocations = [
            {"category_id": d["category_id"], "amount": str(d["amount"]), "comment": d.get("comment", "")}
            for d in serializer.validated_data
        ]
        try:
            updated = apply_allocations(
                tx, allocations, user=request.user,
                reason=(request.data.get("reason") or "").strip(),
                method="MANUAL", comment=(request.data.get("comment") or "").strip(), request=request,
            )
        except ValueError as exc:
            raise ValidationError({"detail": str(exc)}) from exc
        return Response(TransactionListSerializer(updated).data)

    @action(detail=True, methods=["post"])
    def reclassify(self, request, pk=None):
        return self.classify(request, pk=pk)

    @action(detail=True, methods=["post"])
    def auto_classify(self, request, pk=None):
        require_perm(request, "transactions.classify")
        tx = self.get_object()
        result = try_auto_classify(tx, user=request.user, reason="Ручной запуск автоматической классификации")
        tx.refresh_from_db()
        return Response({"detail": "Выполнена" if result else "Нет подходящего правила или ручная классификация подтверждена",
                         "transaction": TransactionListSerializer(tx).data})

    @action(detail=True, methods=["get"], url_path="invoice-data")
    def invoice_data(self, request, pk=None):
        """Данные счёта-фактуры по операции для предпросмотра в интерфейсе."""
        require_any_perm(request, ["transactions.view", "dashboard.view"])
        tx = self.get_object()
        return Response(build_invoice_data(tx))

    @action(detail=True, methods=["get"], url_path="invoice-pdf")
    def invoice_pdf(self, request, pk=None):
        """Скачивание счёта-фактуры по операции в формате PDF."""
        require_any_perm(request, ["transactions.view", "dashboard.view"])
        tx = self.get_object()
        data = build_invoice_data(tx)
        if not data.get("available"):
            return Response({"detail": data.get("reason", "Счёт-фактура недоступен")}, status=status.HTTP_400_BAD_REQUEST)
        pdf_bytes = render_invoice_pdf(data)
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="invoice-{tx.pk}.pdf"'
        return response

    @action(detail=True, methods=["get"])
    def history(self, request, pk=None):
        tx = self.get_object()
        classification_history = []
        if hasattr(tx, "classification"):
            classification_history = [
                {
                    "id": h.pk, "old_status": h.old_status, "new_status": h.new_status,
                    "old_method": h.old_method, "new_method": h.new_method, "reason": h.change_reason,
                    "changed_by": h.changed_by.username if h.changed_by else None, "changed_at": h.changed_at,
                }
                for h in tx.classification.history.all()
            ]
        return Response({
            "classification_history": classification_history,
            "allocation_history": list(tx.allocation_history.values(
                "id", "previous_allocations", "new_allocations", "change_reason", "changed_at")),
            "sources": list(tx.sources.values("id", "source_system", "external_object_type", "external_id", "source_reference")),
            "valuations": list(tx.valuations.values("id", "version", "applied_rate", "amount_in_base", "valuation_date", "reason")),
        })

    @action(detail=False, methods=["post"])
    def pair_internal(self, request):
        require_perm(request, "transactions.classify")
        outgoing = FinancialTransaction.objects.filter(pk=request.data.get("outgoing_id")).first()
        incoming = FinancialTransaction.objects.filter(pk=request.data.get("incoming_id")).first()
        if outgoing is None or incoming is None:
            raise ValidationError({"detail": "Не найдены обе операции пары"})
        if outgoing.pk == incoming.pk or outgoing.bank_account_id == incoming.bank_account_id:
            raise ValidationError({"detail": "Операции пары не могут совпадать и должны быть на разных счетах"})
        if outgoing.direction != FinancialTransaction.Direction.EXPENSE or incoming.direction != FinancialTransaction.Direction.INCOME:
            raise ValidationError({"detail": "Исходящая операция пары должна быть расходом, входящая — поступлением"})
        if InternalTransferPair.objects.filter(outgoing_transaction__in=[outgoing, incoming]).exists() or InternalTransferPair.objects.filter(incoming_transaction__in=[outgoing, incoming]).exists():
            raise ValidationError({"detail": "Одна из операций уже связана внутренним переводом"})
        with db_transaction.atomic():
            InternalTransferPair.objects.create(outgoing_transaction=outgoing, incoming_transaction=incoming, matching_status="MANUAL", matched_by=request.user)
            FinancialTransaction.objects.filter(pk__in=[outgoing.pk, incoming.pk]).update(is_internal_transfer=True)
            log_event(request=request, event_type="internal_transfer_paired_manual", module="transactions",
                      new_values={"outgoing_id": outgoing.pk, "incoming_id": incoming.pk})
        return Response({"detail": "Внутренний перевод связан"})


class StatementImportViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = StatementImport.objects.select_related("bank_account").order_by("-uploaded_at")
    serializer_class = StatementImportSerializer

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        require_perm(request, "statements.import")
        import_record = self.get_object()
        reason = (request.data.get("reason") or "Отмена ошибочного импорта").strip()
        with db_transaction.atomic():
            line_ids = BankStatementLine.objects.filter(statement__import_record=import_record).values_list("id", flat=True)
            tx_ids = TransactionSource.objects.filter(statement_line_id__in=line_ids).values_list("transaction_id", flat=True)
            FinancialTransaction.objects.filter(pk__in=list(tx_ids)).update(
                status=FinancialTransaction.Status.CANCELLED, cancellation_reason=reason
            )
            import_record.status = StatementImport.Status.CANCELLED
            import_record.save(update_fields=["status"])
            log_event(request=request, event_type="statement_import_cancelled", module="statements",
                      object_type="StatementImport", object_id=import_record.pk, new_values={"reason": reason})
        return Response({"detail": "Импорт отменён: затронутые операции помечены отменёнными, исходные строки сохранены"})


def _read_upload(request):
    uploaded = request.FILES.get("file")
    if uploaded is None:
        raise ValidationError({"file": "Файл не передан"})
    account_id = request.POST.get("bank_account_id") or request.data.get("bank_account_id")
    account = BankAccount.objects.filter(pk=account_id).first() if account_id else None
    if account is None:
        raise ValidationError({"bank_account_id": "Укажите существующий банковский счёт"})
    content = uploaded.read()
    fmt, rows, errors = parse_statement(uploaded.name, content, account.currency_id)
    return uploaded, account, content, fmt, rows, errors


class StatementPreviewView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        require_perm(request, "statements.import")
        _uploaded, account, _content, fmt, rows, errors = _read_upload(request)
        return Response({
            "file_format": fmt,
            "bank_account_id": account.pk,
            "total_rows": len(rows) + len(errors),
            "valid_rows": len(rows),
            "errors": errors,
            "rows": [
                {
                    **{k: str(v) for k, v in row.items() if k in ("amount", "direction")},
                    "operation_date": row["operation_date"].isoformat(),
                    "amount": str(row["amount"]),
                    "direction": row["direction"],
                    "purpose": row["purpose"],
                    "counterparty_name": row["counterparty_name"],
                    "counterparty_inn": row["counterparty_inn"],
                    "bank_operation_id": row["bank_operation_id"],
                    "currency_code": row["currency_code"],
                }
                for row in rows
            ],
            "duplicate_preview": sum(
                1 for row in rows
                if BankStatementLine.objects.filter(fingerprint=make_fingerprint(
                    account.pk, row["operation_date"], row["amount"], row["direction"], row["purpose"],
                    row["counterparty_name"], row["counterparty_inn"], row["bank_operation_id"])).exists()
            ),
        })


class StatementImportCreateView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        require_perm(request, "statements.import")
        uploaded, account, content, fmt, rows, errors = _read_upload(request)
        checksum = hashlib.sha256(content).hexdigest()
        media_dir = Path(settings.MEDIA_ROOT) / "imports"
        media_dir.mkdir(parents=True, exist_ok=True)
        safe_name = Path(uploaded.name).name
        with db_transaction.atomic():
            import_record = StatementImport.objects.create(
                bank_account=account, file_name=safe_name, file_format=fmt, checksum=checksum,
                status=StatementImport.Status.UPLOADED, records_total=len(rows) + len(errors),
                records_errors=len(errors), errors=errors, uploaded_by=request.user,
            )
            storage_path = media_dir / f"{import_record.pk}_{safe_name}"
            storage_path.write_bytes(content)
            import_record.storage_key = str(storage_path.relative_to(Path(settings.MEDIA_ROOT))) if str(storage_path).startswith(str(Path(settings.MEDIA_ROOT))) else str(storage_path)
            dated_rows = [r["operation_date"] for r in rows]
            statement = BankStatement.objects.create(
                import_record=import_record, bank_account=account,
                statement_number=f"IMP-{import_record.pk}",
                period_start=min(dated_rows) if dated_rows else None,
                period_end=max(dated_rows) if dated_rows else None,
            )
            imported = duplicates = 0
            created_txs = []
            for row in rows:
                fingerprint = make_fingerprint(
                    account.pk, row["operation_date"], row["amount"], row["direction"], row["purpose"],
                    row["counterparty_name"], row["counterparty_inn"], row["bank_operation_id"],
                )
                if BankStatementLine.objects.filter(fingerprint=fingerprint).exists():
                    duplicates += 1
                    continue
                line = BankStatementLine.objects.create(
                    statement=statement, bank_operation_id=row["bank_operation_id"],
                    operation_date=row["operation_date"], amount=row["amount"], currency_id=row["currency_code"],
                    direction=row["direction"], purpose=row["purpose"],
                    counterparty_name=row["counterparty_name"], counterparty_inn=row["counterparty_inn"],
                    payer_details=row["payer_details"], recipient_details=row["recipient_details"],
                    raw_data=row["raw_data"], fingerprint=fingerprint,
                )
                counterparty = get_or_create_counterparty(account.legal_entity, row["counterparty_name"], row["counterparty_inn"])
                tx = FinancialTransaction.objects.create(
                    legal_entity=account.legal_entity, bank_account=account, counterparty=counterparty,
                    currency_id=row["currency_code"], operation_date=row["operation_date"], amount=row["amount"],
                    direction=row["direction"], purpose=row["purpose"],
                    counterparty_name=row["counterparty_name"], counterparty_inn=row["counterparty_inn"],
                    origin=FinancialTransaction.Origin.BANK, created_by=request.user,
                )
                TransactionSource.objects.create(
                    transaction=tx, statement_line=line, source_system="BANK",
                    external_object_type="BankStatementLine",
                    external_id=row["bank_operation_id"] or fingerprint,
                    source_reference=f"Импорт #{import_record.pk}: {safe_name}",
                )
                ensure_valuation(tx)
                imported += 1
                created_txs.append(tx)
            statement.total_income = sum((t.amount for t in created_txs if t.direction == "INCOME"), start=Decimal("0"))
            statement.total_expense = sum((t.amount for t in created_txs if t.direction == "EXPENSE"), start=Decimal("0"))
            statement.save(update_fields=["total_income", "total_expense"])
            import_record.records_imported = imported
            import_record.records_duplicates = duplicates
            import_record.records_errors = len(errors)
            import_record.errors = errors
            import_record.status = (
                StatementImport.Status.IMPORTED if not errors else (StatementImport.Status.PARTIAL if imported else StatementImport.Status.FAILED)
            )
            import_record.finished_at = timezone.now()
            import_record.save()
        for tx in created_txs:
            detect_internal_transfer_for(tx)
        for tx in created_txs:
            tx.refresh_from_db()
            if not tx.is_internal_transfer:
                try_auto_classify(tx, user=request.user, reason="Автоматическая классификация после импорта выписки")
        log_event(request=request, event_type="statement_imported", module="statements",
                  object_type="StatementImport", object_id=import_record.pk,
                  new_values={"imported": imported, "duplicates": duplicates, "errors": len(errors), "file_format": fmt})
        return Response(
            {
                "detail": "Импорт завершён",
                "import_id": import_record.pk,
                "file_format": fmt,
                "imported": imported,
                "duplicates": duplicates,
                "errors": errors,
                "status": import_record.status,
            },
            status=status.HTTP_201_CREATED if import_record.status == StatementImport.Status.FAILED else status.HTTP_200_OK,
        )


class DashboardView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        require_perm(request, "dashboard.view")
        date_from, date_to = parse_period(request)
        # Остатки по счетам на date_to (агрегат RUB — через последние курсы)
        accounts, total_balance_rub = [], Decimal("0")
        for account in BankAccount.objects.select_related("bank", "currency").order_by("name"):
            calculated = calculated_balance(account, on_date=date_to)
            converted = convert_to_rub(calculated, account.currency_id, date_to)
            if converted is not None:
                total_balance_rub += converted
            accounts.append({
                "account_id": account.pk, "name": account.name, "account_number": account.account_number,
                "bank_name": account.bank.name, "currency_code": account.currency_id,
                "balance_calculated": str(calculated),
                "balance_calculated_rub": str(converted) if converted is not None else None,
                "balance_bank": (str(s.balance_amount) if (s := latest_snapshot(account, source="BANK", on_date=date_to)) else None),
                "balance_onec": (str(s.balance_amount) if (s := latest_snapshot(account, source="ONEC", on_date=date_to)) else None),
            })
        income_qs = active_transactions(date_from, date_to, internal=False).filter(direction="INCOME")
        expense_qs = active_transactions(date_from, date_to, internal=False).filter(direction="EXPENSE")
        income_rub, unvalued_in = rub_total_for(income_qs)
        expense_rub, unvalued_ex = rub_total_for(expense_qs)
        # По категориям — по распределениям
        by_category = defaultdict(Decimal)
        allocation_qs = active_transactions(date_from, date_to, internal=False).prefetch_related("allocations__category")
        for tx in allocation_qs:
            for alloc in tx.allocations.all():
                converted = amount_in_rub(tx, alloc.amount)
                if converted is not None:
                    by_category[(alloc.category.category_type, alloc.category.code, alloc.category.name)] += converted
        # Динамика по месяцам
        dynamics_map = defaultdict(lambda: {"income": Decimal("0"), "expense": Decimal("0")})
        for tx in active_transactions(date_from, date_to, internal=False):
            key = tx.operation_date.strftime("%Y-%m")
            converted = amount_in_rub(tx)
            if converted is None:
                continue
            if tx.direction == "INCOME":
                dynamics_map[key]["income"] += converted
            else:
                dynamics_map[key]["expense"] += converted
        dynamics = [
            {"period": k, "income_rub": str(v["income"]), "expense_rub": str(v["expense"]), "net_rub": str(v["income"] - v["expense"])}
            for k, v in sorted(dynamics_map.items())
        ]
        # Внутренние переводы считаем один раз — по исходящей ноге пары, без двойного счёта.
        internal_qs = active_transactions(date_from, date_to, internal=True).filter(
            direction=FinancialTransaction.Direction.EXPENSE
        )
        internal_rub, _ = rub_total_for(internal_qs)
        return Response({
            "date_from": date_from.isoformat(), "date_to": date_to.isoformat(),
            "base_currency": "RUB",
            "total_balance_rub": str(total_balance_rub),
            "accounts": accounts,
            "income_rub": str(income_rub), "expense_rub": str(expense_rub),
            "net_cashflow_rub": str(income_rub - expense_rub),
            "internal_transfers_rub": str(internal_rub),
            "unvalued_count": unvalued_in + unvalued_ex,
            "by_category": [
                {"category_type": t, "code": code, "name": name, "amount_rub": str(amount)}
                for (t, code, name), amount in sorted(by_category.items())
            ],
            "dynamics": dynamics,
        })


class BudgetViewSet(viewsets.ModelViewSet):
    queryset = Budget.objects.select_related("legal_entity").prefetch_related("items__category")
    serializer_class = BudgetSerializer

    def _check_items_currency(self, items):
        for item in items or []:
            if (item.get("currency_code") or "RUB") != "RUB":
                raise ValidationError({"items": "Для MVP бюджеты ведутся в RUB"})

    def perform_create(self, serializer):
        require_perm(self.request, "budgets.create")
        self._check_items_currency(serializer.validated_data.get("items"))
        budget = serializer.save(created_by=self.request.user)
        log_event(request=self.request, event_type="budget_created", module="budgets", object_type="Budget", object_id=budget.pk)

    def perform_update(self, serializer):
        require_perm(self.request, "budgets.edit")
        if serializer.instance.status in (Budget.Status.APPROVED, Budget.Status.CLOSED):
            raise ValidationError({"detail": "Утверждённый бюджет нельзя редактировать напрямую. Создайте новую версию (new-version)."})
        self._check_items_currency(serializer.validated_data.get("items"))
        serializer.save()

    def perform_destroy(self, instance):
        require_perm(self.request, "budgets.edit")
        if instance.status == Budget.Status.APPROVED:
            raise ValidationError({"detail": "Утверждённый бюджет нельзя удалить"})
        instance.delete()

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        require_perm(request, "budgets.approve")
        budget = self.get_object()
        if budget.status != Budget.Status.DRAFT:
            raise ValidationError({"detail": "Утвердить можно только бюджет в статусе DRAFT"})
        budget.status = Budget.Status.APPROVED
        budget.approved_by = request.user
        budget.approved_at = timezone.now()
        budget.save(update_fields=["status", "approved_by", "approved_at"])
        log_event(request=request, event_type="budget_approved", module="budgets", object_type="Budget", object_id=budget.pk)
        return Response(BudgetSerializer(budget).data)

    @action(detail=True, methods=["post"])
    def new_version(self, request, pk=None):
        require_perm(request, "budgets.create")
        old = self.get_object()
        with db_transaction.atomic():
            new_budget = Budget.objects.create(
                legal_entity=old.legal_entity, name=f"{old.name} (версия {old.version + 1})",
                period_start=old.period_start, period_end=old.period_end, currency_code=old.currency_code,
                status=Budget.Status.DRAFT, version=old.version + 1, created_by=request.user,
            )
            for item in old.items.all():
                item.pk = None
                item.budget = new_budget
                item.save()
            log_event(request=request, event_type="budget_new_version", module="budgets", object_type="Budget", object_id=new_budget.pk,
                      new_values={"based_on": old.pk, "version": new_budget.version})
        return Response(BudgetSerializer(new_budget).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get"])
    def plan_fact(self, request, pk=None):
        require_perm(request, "budgets.view")
        budget = self.get_object()
        return Response({"budget_id": budget.pk, "name": budget.name, "period_start": str(budget.period_start),
                         "period_end": str(budget.period_end), "rows": plan_fact_rows(budget)})

    @action(detail=True, methods=["get"], url_path="plan-fact-pdf")
    def plan_fact_pdf(self, request, pk=None):
        """Скачивание отчёта «План / факт» по бюджету в формате PDF."""
        require_perm(request, "budgets.view")
        budget = self.get_object()
        pdf_bytes = render_plan_fact_pdf(budget, plan_fact_rows(budget))
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="budget-plan-fact-{budget.pk}.pdf"'
        return response


class CashflowReportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        require_perm(request, "analytics.view")
        date_from, date_to = parse_period(request)
        buckets = defaultdict(lambda: Decimal("0"))
        buckets_expense = defaultdict(Decimal)
        for tx in active_transactions(date_from, date_to, internal=False):
            converted = amount_in_rub(tx)
            if converted is None:
                continue
            key = tx.operation_date.strftime("%Y-%m")
            if tx.direction == "INCOME":
                buckets[key] += converted
            else:
                buckets_expense[key] += converted
        rows = []
        for key in sorted(set(buckets) | set(buckets_expense)):
            rows.append({"period": key, "income_rub": str(buckets[key]), "expense_rub": str(buckets_expense[key]),
                         "net_rub": str(buckets[key] - buckets_expense[key])})
        return Response({"rows": rows})


class ByCategoryReportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        require_perm(request, "analytics.view")
        date_from, date_to = parse_period(request)
        totals = defaultdict(Decimal)
        names = {}
        for tx in active_transactions(date_from, date_to, internal=False).prefetch_related("allocations__category"):
            for alloc in tx.allocations.all():
                converted = amount_in_rub(tx, alloc.amount)
                if converted is not None:
                    totals[(alloc.category.category_type, alloc.category.pk)] += converted
                    names[alloc.category.pk] = (alloc.category.code, alloc.category.name)
        return Response({"rows": [
            {"category_type": t, "category_id": cid, "code": names[cid][0], "name": names[cid][1], "amount_rub": str(amount)}
            for (t, cid), amount in sorted(totals.items())
        ]})


class PlanFactReportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        require_perm(request, "budgets.view")
        budget_id = request.query_params.get("budget_id")
        if budget_id:
            budget = Budget.objects.filter(pk=budget_id).first()
        else:
            budget = Budget.objects.filter(status=Budget.Status.APPROVED).order_by("-period_start", "-version").first() or Budget.objects.order_by("-period_start", "-version").first()
        if budget is None:
            return Response({"detail": "Бюджет не найден"}, status=status.HTTP_404_NOT_FOUND)
        return Response({"budget_id": budget.pk, "name": budget.name, "status": budget.status, "rows": plan_fact_rows(budget)})


class ExportReportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        require_perm(request, "analytics.view")
        report_type = request.query_params.get("type", "transactions")
        fmt = (request.query_params.get("format") or "csv").lower()
        date_from, date_to = parse_period(request)
        if report_type == "plan-fact":
            budget = Budget.objects.filter(status=Budget.Status.APPROVED).order_by("-period_start", "-version").first()
            rows = plan_fact_rows(budget) if budget else []
            fields = ["category_code", "category_name", "category_type", "planned", "fact", "deviation", "deviation_pct"]
            filename = "plan_fact"
        elif report_type == "by-category":
            totals = defaultdict(Decimal)
            for tx in active_transactions(date_from, date_to, internal=False).prefetch_related("allocations__category"):
                for alloc in tx.allocations.all():
                    converted = amount_in_rub(tx, alloc.amount)
                    if converted is not None:
                        totals[(alloc.category.category_type, alloc.category.code, alloc.category.name)] += converted
            rows = [{"category_type": t, "code": c, "name": n, "amount_rub": str(v)} for (t, c, n), v in sorted(totals.items())]
            fields = ["category_type", "code", "name", "amount_rub"]
            filename = "by_category"
        else:
            rows = []
            for tx in active_transactions(date_from, date_to):
                rows.append({
                    "id": tx.pk, "operation_date": tx.operation_date.isoformat(), "account": tx.bank_account.name,
                    "counterparty": (tx.counterparty.name if tx.counterparty else tx.counterparty_name),
                    "currency_code": tx.currency_id, "amount": str(tx.amount), "direction": tx.direction,
                    "purpose": tx.purpose, "origin": tx.origin, "is_internal_transfer": tx.is_internal_transfer,
                })
            fields = ["id", "operation_date", "account", "counterparty", "currency_code", "amount", "direction", "purpose", "origin", "is_internal_transfer"]
            filename = "transactions"

        if fmt == "xlsx":
            import openpyxl

            workbook = openpyxl.Workbook()
            sheet = workbook.active
            sheet.append(fields)
            for row in rows:
                sheet.append([row.get(f, "") for f in fields])
            output = io.BytesIO()
            workbook.save(output)
            response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            response["Content-Disposition"] = f'attachment; filename="{filename}.xlsx"'
            return response
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({f: row.get(f, "") for f in fields})
        response = HttpResponse(output.getvalue(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{filename}.csv"'
        return response
