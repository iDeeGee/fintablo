"""Сервисы финансового ядра: дедупликация, классификация, распределения,
валютные оценки, остатки, внутренние переводы, план/факт.
Бизнес-инварианты ТЗ проверяются здесь транзакционно (не CHECK-ограничениями)."""
import hashlib
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.platform.models import SystemSetting
from apps.users.audit import log_event

from .models import (
    AccountBalanceSnapshot,
    ClassificationHistory,
    Counterparty,
    ExchangeRate,
    FinancialCategory,
    FinancialTransaction,
    InternalTransferPair,
    TransactionAllocation,
    TransactionAllocationHistory,
    TransactionClassification,
    TransactionSource,
    TransactionValuation,
)


def auto_classification_enabled():
    return bool(SystemSetting.get_value("auto_classification_enabled", True))


def make_fingerprint(bank_account_id, operation_date, amount, direction, purpose, counterparty_name, counterparty_inn, bank_operation_id=""):
    parts = [
        str(bank_account_id),
        operation_date.isoformat() if operation_date else "",
        str(Decimal(amount).quantize(Decimal("0.01"))),
        direction or "",
        (purpose or "").strip().lower(),
        (counterparty_name or "").strip().lower(),
        (counterparty_inn or "").strip(),
        (bank_operation_id or "").strip(),
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def get_or_create_counterparty(legal_entity, name, inn=""):
    name = (name or "").strip()
    inn = (inn or "").strip()
    if not name and not inn:
        return None
    qs = Counterparty.objects.all()
    if inn:
        cp = qs.filter(inn=inn).order_by("id").first()
        if cp:
            return cp
    if name:
        cp = qs.filter(name__iexact=name).order_by("id").first()
        if cp:
            return cp
    return Counterparty.objects.create(legal_entity=legal_entity, name=name or "Контрагент", inn=inn)


def prior_exchange_rate(currency_code, on_date):
    """Ближайший предшествующий (не будущий) опубликованный курс; RUB = 1."""
    if currency_code == "RUB":
        return None, Decimal("1")
    rate = (
        ExchangeRate.objects.filter(currency_id=currency_code, rate_date__lte=on_date)
        .order_by("-rate_date", "-loaded_at")
        .first()
    )
    if rate is None:
        return None, None
    return rate, rate.rate_per_unit


def ensure_valuation(tx, reason="Создание операции"):
    """Фиксирует первую (или очередную) оценку операции в RUB. Старые версии не перезаписываются."""
    rate, per_unit = prior_exchange_rate(tx.currency_id, tx.operation_date)
    if per_unit is None:
        return None  # курс пока недоступен: оценка ожидающая, произвольное значение не подставляем
    last = tx.valuations.order_by("-version").first()
    version = (last.version + 1) if last else 1
    # Идемпотентность обычных вызовов: если есть оценка с тем же курсом — не плодим версии.
    if last and last.applied_rate == per_unit and last.base_currency_code == "RUB" and not reason.startswith("Перерасчёт"):
        return last
    return TransactionValuation.objects.create(
        transaction=tx,
        exchange_rate=rate,
        version=version,
        base_currency_code="RUB",
        applied_rate=per_unit,
        amount_in_base=(tx.amount * per_unit).quantize(Decimal("0.000001")),
        valuation_date=tx.operation_date,
        reason=reason,
    )


def latest_valuation(tx):
    return tx.valuations.order_by("-version").first() if hasattr(tx, "valuations") else None


def allocation_snapshot(tx):
    return [
        {
            "category_id": a.category_id,
            "category_code": a.category.code,
            "category_name": a.category.name,
            "amount": str(a.amount),
            "comment": a.comment,
        }
        for a in tx.allocations.select_related("category").order_by("id")
    ]


def _set_classification(tx, method, status, rule=None, user=None, comment="", reason=""):
    classification, created = TransactionClassification.objects.get_or_create(
        transaction=tx, defaults={"method": method, "status": status}
    )
    old_status, old_method, old_rule = classification.status, classification.method, classification.rule
    changed = (old_status, old_method, old_rule) != (status, method, rule)
    classification.method = method
    classification.status = status
    classification.rule = rule
    if comment:
        classification.comment = comment
    if method == TransactionClassification.Method.MANUAL:
        classification.confirmed_by = user
        classification.confirmed_at = timezone.now()
    classification.save()
    if changed or created:
        ClassificationHistory.objects.create(
            classification=classification,
            old_status="" if created else old_status,
            new_status=status,
            old_method="" if created else old_method,
            new_method=method,
            old_rule=None if created else old_rule,
            new_rule=rule,
            change_reason=reason,
            changed_by=user,
        )
    return classification


@transaction.atomic
def apply_allocations(tx, allocations, user=None, reason="", method="MANUAL", rule=None, comment="", request=None):
    """Атомарно заменяет распределения операции (вариант Б). Контроль: сумма <= суммы
    операции (полная = равна), тип статьи соответствует направлению, без внутренних переводов."""
    locked = FinancialTransaction.objects.select_for_update().get(pk=tx.pk)
    if locked.is_internal_transfer:
        raise ValueError("Внутренние переводы не распределяются по статьям доходов/расходов")
    expected_type = (
        FinancialCategory.CategoryType.INCOME
        if locked.direction == FinancialTransaction.Direction.INCOME
        else FinancialCategory.CategoryType.EXPENSE
    )
    total = Decimal("0")
    prepared = []
    for i, item in enumerate(allocations or []):
        category_id = item.get("category_id")
        amount = Decimal(str(item.get("amount", "0")))
        if amount <= 0:
            raise ValueError(f"Строка {i + 1}: сумма распределения должна быть положительной")
        category = FinancialCategory.objects.filter(pk=category_id, is_active=True).first()
        if category is None:
            raise ValueError(f"Строка {i + 1}: категория не найдена или неактивна")
        if category.category_type != expected_type:
            raise ValueError(
                f"Строка {i + 1}: статья «{category.name}» не соответствует направлению операции"
            )
        total += amount
        prepared.append((category, amount, (item.get("comment") or "").strip()))
    if total > locked.amount:
        raise ValueError("Сумма распределений превышает сумму операции")
    previous = allocation_snapshot(locked)
    # История пишется до изменения и только если было что менять либо меняется состав.
    new_snapshot_preview = [
        {"category_id": c.id, "category_code": c.code, "category_name": c.name, "amount": str(a), "comment": cm}
        for c, a, cm in prepared
    ]
    if previous != new_snapshot_preview:
        TransactionAllocationHistory.objects.create(
            transaction=locked,
            previous_allocations=previous,
            new_allocations=new_snapshot_preview,
            change_reason=reason,
            changed_by=user,
        )
    locked.allocations.all().delete()
    for category, amount, cm in prepared:
        TransactionAllocation.objects.create(
            transaction=locked, category=category, amount=amount, comment=cm, created_by=user
        )
    if total == 0:
        status = TransactionClassification.Status.UNCLASSIFIED
    elif total == locked.amount:
        status = (
            TransactionClassification.Status.CONFIRMED
            if method == TransactionClassification.Method.MANUAL
            else TransactionClassification.Status.CLASSIFIED
        )
    else:
        status = TransactionClassification.Status.PARTIALLY_CLASSIFIED
    _set_classification(locked, method=method, status=status, rule=rule, user=user, comment=comment, reason=reason)
    log_event(
        request=request,
        user=user,
        event_type="transaction_classified",
        module="classification",
        object_type="FinancialTransaction",
        object_id=locked.pk,
        new_values={"allocations": new_snapshot_preview, "status": status, "method": method},
        description=reason or "Изменена классификация операции",
    )
    locked.refresh_from_db()
    return locked


def _condition_matches(condition, tx):
    field = condition.get("field")
    operator = condition.get("operator", "eq")
    value = condition.get("value")
    values = {
        "direction": tx.direction,
        "purpose": tx.purpose or "",
        "amount": str(tx.amount),
        "currency_code": tx.currency_id,
        "counterparty_inn": tx.counterparty_inn or (tx.counterparty.inn if tx.counterparty else ""),
        "counterparty_name": tx.counterparty_name or (tx.counterparty.name if tx.counterparty else ""),
        "bank_account_id": str(tx.bank_account_id),
        "bank_account_number": tx.bank_account.account_number if tx.bank_account else "",
        "is_internal_transfer": str(tx.is_internal_transfer),
    }
    actual = values.get(field)
    if actual is None:
        return False
    if operator == "eq":
        return str(actual) == str(value)
    if operator == "ne":
        return str(actual) != str(value)
    if operator == "contains":
        return str(value).lower() in str(actual).lower()
    if operator == "startswith":
        return str(actual).lower().startswith(str(value).lower())
    if operator == "in":
        return str(actual) in [str(v) for v in (value or [])]
    if operator in ("gte", "lte", "gt", "lt"):
        try:
            a, b = Decimal(str(actual)), Decimal(str(value))
        except Exception:  # noqa: BLE001
            return False
        return {"gte": a >= b, "lte": a <= b, "gt": a > b, "lt": a < b}[operator]
    return False


def rule_matches(rule, tx):
    conditions = rule.conditions or {}
    if isinstance(conditions, list):
        conditions = {"all": conditions}
    if not isinstance(conditions, dict) or not conditions:
        return False
    if "all" in conditions:
        return all(_condition_matches(c, tx) for c in conditions.get("all") or [])
    if "any" in conditions:
        return any(_condition_matches(c, tx) for c in conditions.get("any") or [])
    # Плоская форма {field: value} трактуется как равенство по всем полям.
    return all(_condition_matches({"field": k, "operator": "eq", "value": v}, tx) for k, v in conditions.items())


def try_auto_classify(tx, user=None, reason="Автоматическая классификация при получении операции"):
    """Применяет лучшее правило. Ручное подтверждение не перезаписывается.
    При равенстве приоритетов разных статей — PENDING без назначения статьи."""
    if tx.is_internal_transfer or tx.status != FinancialTransaction.Status.ACTIVE:
        return None
    if not auto_classification_enabled():
        return None
    existing = TransactionClassification.objects.filter(transaction=tx).first()
    if existing and existing.method == TransactionClassification.Method.MANUAL and existing.status == TransactionClassification.Status.CONFIRMED:
        return existing
    from .models import ClassificationRule

    matched = []
    for rule in ClassificationRule.objects.filter(is_active=True).select_related("category").order_by("-priority", "id"):
        cat = rule.category
        expected = (
            FinancialCategory.CategoryType.INCOME
            if tx.direction == FinancialTransaction.Direction.INCOME
            else FinancialCategory.CategoryType.EXPENSE
        )
        if cat.category_type != expected or not rule_matches(rule, tx):
            continue
        matched.append(rule)
    if not matched:
        return existing
    top_priority = matched[0].priority
    top = [r for r in matched if r.priority == top_priority]
    if len({r.category_id for r in top}) > 1:
        _set_classification(tx, method="AUTO", status=TransactionClassification.Status.PENDING,
                            rule=top[0], user=user, reason="Неоднозначное совпадение правил с равным приоритетом")
        return existing
    rule = top[0]
    locked_tx = FinancialTransaction.objects.get(pk=tx.pk)
    return apply_allocations(
        locked_tx,
        [{"category_id": rule.category_id, "amount": str(locked_tx.amount), "comment": f"Правило «{rule.name}»"}],
        user=user,
        reason=reason,
        method=TransactionClassification.Method.AUTO,
        rule=rule,
    ).classification


def detect_internal_transfer_for(tx):
    """Ищет парную операцию по своему счёту: противоположное направление, сумма равна,
    дата совпадает или в пределах 1 дня, другой счёт, ещё не связанная парой."""
    if tx.is_internal_transfer or tx.status != FinancialTransaction.Status.ACTIVE:
        return None
    opposite = (
        FinancialTransaction.Direction.EXPENSE
        if tx.direction == FinancialTransaction.Direction.INCOME
        else FinancialTransaction.Direction.INCOME
    )
    candidates = (
        FinancialTransaction.objects.filter(
            direction=opposite,
            amount=tx.amount,
            status=FinancialTransaction.Status.ACTIVE,
            is_internal_transfer=False,
            operation_date__gte=tx.operation_date - timedelta(days=1),
            operation_date__lte=tx.operation_date + timedelta(days=1),
        )
        .exclude(bank_account_id=tx.bank_account_id)
        .exclude(pk=tx.pk)
        .order_by("operation_date", "id")
    )
    partner = candidates.first()
    if partner is None:
        return None
    outgoing, incoming = (tx, partner) if tx.direction == FinancialTransaction.Direction.EXPENSE else (partner, tx)
    pair = InternalTransferPair.objects.create(
        outgoing_transaction=outgoing, incoming_transaction=incoming, matching_status="AUTO"
    )
    FinancialTransaction.objects.filter(pk__in=[outgoing.pk, incoming.pk]).update(is_internal_transfer=True)
    # Снять ошибочные обычные распределения/оценки доходов-расходов не требуется:
    # аналитика исключает is_internal_transfer. Классификацию помечаем TRANSFER-состоянием.
    for item in (outgoing, incoming):
        TransactionClassification.objects.update_or_create(
            transaction_id=item.pk,
            defaults={
                "method": TransactionClassification.Method.AUTO,
                "status": TransactionClassification.Status.CONFIRMED,
                "comment": "Внутренний перевод между собственными счетами",
            },
        )
    return pair


def calculated_balance(bank_account, on_date=None):
    """Расчётный остаток: последний снимок (любой источник) + движение после него;
    без снимков — сумма всех активных операций."""
    from django.db.models import Sum

    qs = FinancialTransaction.objects.filter(bank_account=bank_account, status=FinancialTransaction.Status.ACTIVE)
    if on_date:
        qs = qs.filter(operation_date__lte=on_date)
    snapshot_qs = AccountBalanceSnapshot.objects.filter(bank_account=bank_account)
    if on_date:
        snapshot_qs = snapshot_qs.filter(balance_date__lte=on_date)
    snapshot = snapshot_qs.order_by("-balance_date", "-id").first()
    base = Decimal("0")
    movement_qs = qs
    if snapshot:
        base = snapshot.balance_amount
        movement_qs = movement_qs.filter(operation_date__gt=snapshot.balance_date)
    total = Decimal("0")
    for item in movement_qs.only("amount", "direction"):
        total += item.signed_amount()
    return base + total


def latest_snapshot(bank_account, source=None, on_date=None):
    qs = AccountBalanceSnapshot.objects.filter(bank_account=bank_account)
    if source:
        qs = qs.filter(source_system=source)
    if on_date:
        qs = qs.filter(balance_date__lte=on_date)
    return qs.order_by("-balance_date", "-id").first()


def amount_in_rub(tx, allocation_amount=None):
    """Сумма операции (или её части) в RUB по зафиксированной оценке; при отсутствии
    оценки пробует создать её по ближайшему предшествующему курсу."""
    valuation = latest_valuation(tx)
    if valuation is None:
        valuation = ensure_valuation(tx)
    if valuation is None:
        return None
    if allocation_amount is None or allocation_amount == tx.amount:
        return valuation.amount_in_base
    return (valuation.amount_in_base * (Decimal(str(allocation_amount)) / tx.amount)).quantize(Decimal("0.000001"))


def plan_fact_rows(budget):
    """План/факт по распределениям (не по полным суммам смешанных платежей), без внутренних переводов."""
    rows = []
    for item in budget.items.select_related("category").order_by("category__code"):
        category_ids = item.category.descendant_ids()
        allocations = (
            TransactionAllocation.objects.filter(
                category_id__in=category_ids,
                transaction__status=FinancialTransaction.Status.ACTIVE,
                transaction__is_internal_transfer=False,
                transaction__operation_date__gte=budget.period_start,
                transaction__operation_date__lte=budget.period_end,
            )
            .select_related("transaction")
        )
        fact = Decimal("0")
        for alloc in allocations:
            converted = amount_in_rub(alloc.transaction, alloc.amount)
            if converted is not None:
                fact += converted
        planned = item.planned_amount
        deviation = fact - planned
        deviation_pct = (deviation / planned * Decimal("100")).quantize(Decimal("0.01")) if planned else None
        rows.append(
            {
                "category_id": item.category_id,
                "category_code": item.category.code,
                "category_name": item.category.name,
                "category_type": item.category.category_type,
                "planned": str(planned),
                "fact": str(fact.quantize(Decimal("0.000001"))),
                "deviation": str(deviation.quantize(Decimal("0.000001"))),
                "deviation_pct": str(deviation_pct) if deviation_pct is not None else None,
            }
        )
    return rows
