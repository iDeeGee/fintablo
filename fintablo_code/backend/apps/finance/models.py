from django.conf import settings
from django.db import models
from django.db.models import Q


class LegalEntity(models.Model):
    name = models.CharField(max_length=255)
    inn = models.CharField(max_length=12, blank=True)
    kpp = models.CharField(max_length=9, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "legal_entities"

    def __str__(self):
        return self.name


class Currency(models.Model):
    code = models.CharField(max_length=3, primary_key=True)
    name = models.CharField(max_length=100)
    numeric_code = models.IntegerField(null=True, blank=True)
    decimal_places = models.IntegerField(default=2)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "currencies"
        verbose_name_plural = "Валюты"

    def __str__(self):
        return self.code


class Bank(models.Model):
    name = models.CharField(max_length=255)
    bik = models.CharField(max_length=9, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "banks"

    def __str__(self):
        return self.name


class BankAccount(models.Model):
    legal_entity = models.ForeignKey(LegalEntity, on_delete=models.PROTECT, related_name="bank_accounts")
    bank = models.ForeignKey(Bank, on_delete=models.PROTECT, related_name="bank_accounts")
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name="bank_accounts", db_column="currency_code")
    account_number = models.CharField(max_length=34)
    name = models.CharField(max_length=150)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "bank_accounts"
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["legal_entity", "account_number"], name="uniq_account_per_entity")
        ]

    def __str__(self):
        return f"{self.name} ({self.account_number}, {self.currency_id})"


class Counterparty(models.Model):
    legal_entity = models.ForeignKey(LegalEntity, on_delete=models.CASCADE, related_name="counterparties", null=True, blank=True)
    name = models.CharField(max_length=255, db_index=True)
    inn = models.CharField(max_length=12, blank=True, db_index=True)
    kpp = models.CharField(max_length=9, blank=True)
    requisites = models.JSONField(default=dict, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "counterparties"

    def __str__(self):
        return self.name


class StatementImport(models.Model):
    class Status(models.TextChoices):
        UPLOADED = "UPLOADED", "Загружен"
        VALIDATING = "VALIDATING", "Проверяется"
        READY = "READY", "Готов к импорту"
        IMPORTED = "IMPORTED", "Импортирован"
        PARTIAL = "PARTIAL", "Частично"
        FAILED = "FAILED", "Ошибка"
        CANCELLED = "CANCELLED", "Отменён"

    bank_account = models.ForeignKey(BankAccount, on_delete=models.PROTECT, related_name="statement_imports")
    file_name = models.CharField(max_length=255)
    file_format = models.CharField(max_length=10)
    checksum = models.CharField(max_length=128, db_index=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.UPLOADED)
    records_total = models.IntegerField(default=0)
    records_imported = models.IntegerField(default=0)
    records_duplicates = models.IntegerField(default=0)
    records_errors = models.IntegerField(default=0)
    errors = models.JSONField(default=list, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    storage_key = models.CharField(max_length=500, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "statement_imports"
        ordering = ["-uploaded_at"]


class BankStatement(models.Model):
    import_record = models.ForeignKey(StatementImport, on_delete=models.PROTECT, related_name="statements")
    bank_account = models.ForeignKey(BankAccount, on_delete=models.PROTECT, related_name="bank_statements")
    statement_number = models.CharField(max_length=50, blank=True)
    period_start = models.DateField(null=True, blank=True)
    period_end = models.DateField(null=True, blank=True)
    opening_balance = models.DecimalField(max_digits=20, decimal_places=6, null=True, blank=True)
    closing_balance = models.DecimalField(max_digits=20, decimal_places=6, null=True, blank=True)
    total_income = models.DecimalField(max_digits=20, decimal_places=6, default=0)
    total_expense = models.DecimalField(max_digits=20, decimal_places=6, default=0)

    class Meta:
        db_table = "bank_statements"


class BankStatementLine(models.Model):
    """Исходная строка выписки. Неизменяема на уровне приложения (см. сервисы импорта)."""

    class Direction(models.TextChoices):
        INCOME = "INCOME", "Поступление"
        EXPENSE = "EXPENSE", "Списание"

    statement = models.ForeignKey(BankStatement, on_delete=models.PROTECT, related_name="lines")
    bank_operation_id = models.CharField(max_length=100, blank=True, db_index=True)
    operation_date = models.DateField(db_index=True)
    amount = models.DecimalField(max_digits=20, decimal_places=6)
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name="+", db_column="currency_code")
    direction = models.CharField(max_length=10, choices=Direction.choices)
    purpose = models.TextField(blank=True)
    counterparty_name = models.CharField(max_length=255, blank=True)
    counterparty_inn = models.CharField(max_length=12, blank=True)
    payer_details = models.TextField(blank=True)
    recipient_details = models.TextField(blank=True)
    raw_data = models.JSONField(default=dict, blank=True)
    fingerprint = models.CharField(max_length=64, unique=True, db_index=True)

    class Meta:
        db_table = "bank_statement_lines"
        ordering = ["operation_date", "id"]

    def save(self, *args, **kwargs):
        if self.pk is not None and BankStatementLine.objects.filter(pk=self.pk).exists():
            raise PermissionError("Исходные строки банковских выписок неизменяемы")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("Исходные строки банковских выписок неизменяемы")


class FinancialTransaction(models.Model):
    class Direction(models.TextChoices):
        INCOME = "INCOME", "Поступление"
        EXPENSE = "EXPENSE", "Списание"

    class Origin(models.TextChoices):
        BANK = "BANK", "Банковская выписка"
        ONEC = "ONEC", "1С"
        MANUAL = "MANUAL", "Ручной ввод"

    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Активна"
        CANCELLED = "CANCELLED", "Отменена"

    legal_entity = models.ForeignKey(LegalEntity, on_delete=models.PROTECT, related_name="transactions")
    bank_account = models.ForeignKey(BankAccount, on_delete=models.PROTECT, related_name="transactions")
    counterparty = models.ForeignKey(
        Counterparty, on_delete=models.SET_NULL, null=True, blank=True, related_name="transactions"
    )
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name="transactions", db_column="currency_code")
    operation_date = models.DateField(db_index=True)
    amount = models.DecimalField(max_digits=20, decimal_places=6)
    direction = models.CharField(max_length=10, choices=Direction.choices, db_index=True)
    purpose = models.TextField(blank=True)
    counterparty_name = models.CharField(max_length=255, blank=True)
    counterparty_inn = models.CharField(max_length=12, blank=True)
    is_internal_transfer = models.BooleanField(default=False)
    origin = models.CharField(max_length=10, choices=Origin.choices, default=Origin.MANUAL)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    cancellation_reason = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    creation_comment = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "financial_transactions"
        ordering = ["-operation_date", "-id"]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="tx_amount_positive"),
        ]
        indexes = [
            models.Index(fields=["bank_account", "operation_date"]),
            models.Index(fields=["counterparty", "operation_date"]),
        ]

    def signed_amount(self):
        return self.amount if self.direction == self.Direction.INCOME else -self.amount


class TransactionSource(models.Model):
    transaction = models.ForeignKey(FinancialTransaction, on_delete=models.PROTECT, related_name="sources")
    statement_line = models.OneToOneField(
        BankStatementLine, on_delete=models.PROTECT, related_name="transaction_source", null=True, blank=True
    )
    source_system = models.CharField(max_length=20, default="BANK")  # BANK / ONEC / MANUAL
    external_object_type = models.CharField(max_length=80, blank=True)
    external_id = models.CharField(max_length=255, null=True, blank=True)
    source_reference = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "transaction_sources"
        constraints = [
            models.UniqueConstraint(
                fields=["source_system", "external_object_type", "external_id"],
                condition=Q(external_id__isnull=False),
                name="uniq_external_source",
            )
        ]


class AccountBalanceSnapshot(models.Model):
    class Source(models.TextChoices):
        BANK = "BANK", "Банковский"
        ONEC = "ONEC", "Учётный (1С)"
        CALCULATED = "CALCULATED", "Расчётный"

    class BalanceType(models.TextChoices):
        OPENING = "OPENING", "Входящий"
        CLOSING = "CLOSING", "Исходящий"
        AS_OF = "AS_OF", "На дату"

    bank_account = models.ForeignKey(BankAccount, on_delete=models.PROTECT, related_name="balance_snapshots")
    statement = models.ForeignKey(BankStatement, on_delete=models.SET_NULL, null=True, blank=True, related_name="balance_snapshots")
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name="+", db_column="currency_code")
    source_system = models.CharField(max_length=15, choices=Source.choices)
    balance_type = models.CharField(max_length=15, choices=BalanceType.choices)
    balance_date = models.DateField(db_index=True)
    balance_amount = models.DecimalField(max_digits=20, decimal_places=6)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "account_balance_snapshots"
        ordering = ["-balance_date"]


class InternalTransferPair(models.Model):
    outgoing_transaction = models.OneToOneField(
        FinancialTransaction, on_delete=models.PROTECT, related_name="outgoing_transfer_pair"
    )
    incoming_transaction = models.OneToOneField(
        FinancialTransaction, on_delete=models.PROTECT, related_name="incoming_transfer_pair"
    )
    matching_status = models.CharField(max_length=20, default="MANUAL")  # AUTO / MANUAL / PENDING
    matched_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    matched_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "internal_transfer_pairs"
        constraints = [
            models.CheckConstraint(condition=~Q(outgoing_transaction=models.F("incoming_transaction")), name="transfer_not_self")
        ]


class FinancialCategory(models.Model):
    class CategoryType(models.TextChoices):
        INCOME = "INCOME", "Доход"
        EXPENSE = "EXPENSE", "Расход"
        TRANSFER = "TRANSFER", "Перемещение средств"

    parent = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="children")
    code = models.CharField(max_length=50, unique=True, db_index=True)
    name = models.CharField(max_length=150)
    category_type = models.CharField(max_length=10, choices=CategoryType.choices, db_index=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "financial_categories"
        ordering = ["category_type", "sort_order", "name"]

    def descendant_ids(self):
        ids = [self.pk]
        for child in self.children.all():
            ids.extend(child.descendant_ids())
        return ids

    def __str__(self):
        return f"{self.code} {self.name}"


class ClassificationRule(models.Model):
    category = models.ForeignKey(FinancialCategory, on_delete=models.PROTECT, related_name="classification_rules")
    name = models.CharField(max_length=150)
    priority = models.IntegerField(default=100, db_index=True)
    conditions = models.JSONField(default=dict)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "classification_rules"
        ordering = ["-priority", "id"]


class TransactionClassification(models.Model):
    """Только состояние классификации. Статья хранится в распределениях (вариант Б)."""

    class Method(models.TextChoices):
        AUTO = "AUTO", "Автоматическая"
        MANUAL = "MANUAL", "Ручная"

    class Status(models.TextChoices):
        UNCLASSIFIED = "UNCLASSIFIED", "Не классифицирована"
        PENDING = "PENDING", "Требует проверки"
        PARTIALLY_CLASSIFIED = "PARTIALLY_CLASSIFIED", "Частично распределена"
        CLASSIFIED = "CLASSIFIED", "Распределена"
        CONFIRMED = "CONFIRMED", "Подтверждена пользователем"

    transaction = models.OneToOneField(FinancialTransaction, on_delete=models.CASCADE, related_name="classification")
    method = models.CharField(max_length=10, choices=Method.choices, default=Method.MANUAL)
    status = models.CharField(max_length=25, choices=Status.choices, default=Status.UNCLASSIFIED, db_index=True)
    rule = models.ForeignKey(
        ClassificationRule, on_delete=models.SET_NULL, null=True, blank=True, related_name="classifications"
    )
    comment = models.TextField(blank=True)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "transaction_classifications"


class ClassificationHistory(models.Model):
    classification = models.ForeignKey(TransactionClassification, on_delete=models.CASCADE, related_name="history")
    old_status = models.CharField(max_length=25, blank=True)
    new_status = models.CharField(max_length=25, blank=True)
    old_method = models.CharField(max_length=10, blank=True)
    new_method = models.CharField(max_length=10, blank=True)
    old_rule = models.ForeignKey(ClassificationRule, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    new_rule = models.ForeignKey(ClassificationRule, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    change_reason = models.TextField(blank=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "classification_history"
        ordering = ["-changed_at"]


class TransactionAllocation(models.Model):
    transaction = models.ForeignKey(FinancialTransaction, on_delete=models.CASCADE, related_name="allocations")
    category = models.ForeignKey(FinancialCategory, on_delete=models.PROTECT, related_name="allocations")
    amount = models.DecimalField(max_digits=20, decimal_places=6)
    comment = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "transaction_allocations"
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="allocation_amount_positive")]


class TransactionAllocationHistory(models.Model):
    transaction = models.ForeignKey(FinancialTransaction, on_delete=models.CASCADE, related_name="allocation_history")
    previous_allocations = models.JSONField(default=list)
    new_allocations = models.JSONField(default=list)
    change_reason = models.TextField(blank=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "transaction_allocation_history"
        ordering = ["-changed_at"]


class ExchangeRate(models.Model):
    currency = models.ForeignKey(Currency, on_delete=models.CASCADE, related_name="exchange_rates", db_column="currency_code")
    rate_date = models.DateField(db_index=True)
    nominal = models.DecimalField(max_digits=20, decimal_places=6, default=1)
    rate_value = models.DecimalField(max_digits=20, decimal_places=6)
    rate_per_unit = models.DecimalField(max_digits=20, decimal_places=10)
    source = models.CharField(max_length=30, default="CBR")
    loaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "exchange_rates"
        ordering = ["-rate_date"]
        constraints = [
            models.UniqueConstraint(fields=["currency", "rate_date", "source"], name="uniq_rate_currency_date_source")
        ]


class TransactionValuation(models.Model):
    transaction = models.ForeignKey(FinancialTransaction, on_delete=models.CASCADE, related_name="valuations")
    exchange_rate = models.ForeignKey(
        ExchangeRate, on_delete=models.SET_NULL, null=True, blank=True, related_name="valuations"
    )
    version = models.IntegerField(default=1)
    base_currency_code = models.CharField(max_length=3, default="RUB")
    applied_rate = models.DecimalField(max_digits=20, decimal_places=10)
    amount_in_base = models.DecimalField(max_digits=20, decimal_places=6)
    valuation_date = models.DateField()
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "transaction_valuations"
        ordering = ["version"]
        constraints = [
            models.UniqueConstraint(fields=["transaction", "version"], name="uniq_valuation_version")
        ]

    def __str__(self):
        return f"v{self.version}: {self.amount_in_base} {self.base_currency_code}"


class Budget(models.Model):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Проект"
        APPROVED = "APPROVED", "Утверждён"
        CLOSED = "CLOSED", "Закрыт"

    legal_entity = models.ForeignKey(LegalEntity, on_delete=models.CASCADE, related_name="budgets")
    name = models.CharField(max_length=150)
    period_start = models.DateField(db_index=True)
    period_end = models.DateField()
    currency_code = models.CharField(max_length=3, default="RUB")  # MVP: бюджеты в RUB
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.DRAFT, db_index=True)
    version = models.IntegerField(default=1)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "budgets"
        ordering = ["-period_start", "-version"]


class BudgetItem(models.Model):
    budget = models.ForeignKey(Budget, on_delete=models.CASCADE, related_name="items")
    category = models.ForeignKey(FinancialCategory, on_delete=models.PROTECT, related_name="budget_items")
    currency_code = models.CharField(max_length=3, default="RUB")
    planned_amount = models.DecimalField(max_digits=20, decimal_places=6, default=0)
    comment = models.TextField(blank=True)

    class Meta:
        db_table = "budget_items"
        constraints = [
            models.UniqueConstraint(fields=["budget", "category"], name="uniq_budget_item_category")
        ]
