from rest_framework import serializers

from .models import (
    Bank,
    BankAccount,
    BankStatementLine,
    Budget,
    BudgetItem,
    ClassificationRule,
    Counterparty,
    Currency,
    ExchangeRate,
    FinancialCategory,
    FinancialTransaction,
    LegalEntity,
    StatementImport,
)


class CurrencySerializer(serializers.ModelSerializer):
    class Meta:
        model = Currency
        fields = ["code", "name", "numeric_code", "decimal_places", "is_active"]


class BankAccountSerializer(serializers.ModelSerializer):
    bank = serializers.PrimaryKeyRelatedField(
        queryset=Bank.objects.all(), required=False, allow_null=True
    )
    # Юридическое лицо необязательно в запросе: perform_create подставит единственное активное (как раньше).
    legal_entity = serializers.PrimaryKeyRelatedField(
        queryset=LegalEntity.objects.all(), required=False, allow_null=True
    )
    bank_name = serializers.CharField(write_only=True, required=False, allow_blank=True)
    bank_display = serializers.SerializerMethodField(read_only=True)
    currency_code = serializers.CharField(source="currency_id", read_only=True)

    def validate(self, attrs):
        # Допустимы оба способа указания банка: bank (id из справочника) или bank_name (создастся, если его ещё нет).
        if not attrs.get("bank") and not (attrs.get("bank_name") or "").strip():
            if self.instance is None:
                raise serializers.ValidationError({"bank": "Укажите банк: выберите из справочника или введите наименование банка"})
        if self.instance is None and not attrs.get("legal_entity"):
            # Подставляем единственное активное юридическое лицо (как perform_create во view),
            # чтобы форма могла не передавать legal_entity вовсе.
            legal = LegalEntity.objects.filter(is_active=True).order_by("id").first()
            if legal is not None:
                attrs["legal_entity"] = legal
        # Уникальность (legal_entity, account_number) проверяем вручную: стандартный
        # UniqueTogetherValidator отвергает запрос без legal_entity как «обязательное поле».
        legal_entity = attrs.get("legal_entity") or (self.instance.legal_entity if self.instance else None)
        account_number = attrs.get("account_number") or (self.instance.account_number if self.instance else None)
        if legal_entity is not None and account_number:
            qs = BankAccount.objects.filter(legal_entity=legal_entity, account_number=account_number)
            if self.instance is not None:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError(
                    {"account_number": "Счёт с таким номером уже существует у этого юридического лица"}
                )
        return attrs

    class Meta:
        model = BankAccount
        fields = [
            "id", "legal_entity", "bank", "bank_name", "bank_display", "currency", "currency_code",
            "account_number", "name", "is_active", "created_at",
        ]
        read_only_fields = ["id", "created_at"]
        # Ручная проверка уникальности в validate() (см. выше); ограничение в БД остаётся.
        validators = []

    def get_bank_display(self, obj):
        return obj.bank.name

    def create(self, validated_data):
        bank_name = validated_data.pop("bank_name", "")
        bank = validated_data.get("bank")
        if bank is None and bank_name:
            bank, _ = Bank.objects.get_or_create(name=bank_name)
            validated_data["bank"] = bank
        return super().create(validated_data)

    def update(self, instance, validated_data):
        bank_name = validated_data.pop("bank_name", "")
        if bank_name and (bank_name.strip().lower() != instance.bank.name.lower()):
            bank, _ = Bank.objects.get_or_create(name=bank_name)
            validated_data["bank"] = bank
        return super().update(instance, validated_data)


class CounterpartySerializer(serializers.ModelSerializer):
    class Meta:
        model = Counterparty
        fields = ["id", "legal_entity", "name", "inn", "kpp", "requisites", "is_active", "created_at"]


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = FinancialCategory
        fields = ["id", "parent", "code", "name", "category_type", "is_active", "sort_order"]


class ClassificationRuleSerializer(serializers.ModelSerializer):
    category_code = serializers.CharField(source="category.code", read_only=True)

    class Meta:
        model = ClassificationRule
        fields = ["id", "category", "category_code", "name", "priority", "conditions", "is_active", "created_at"]


class ExchangeRateSerializer(serializers.ModelSerializer):
    currency_code = serializers.CharField(source="currency_id", read_only=True)

    class Meta:
        model = ExchangeRate
        fields = ["id", "currency", "currency_code", "rate_date", "nominal", "rate_value", "rate_per_unit", "source", "loaded_at"]


class AllocationSerializer(serializers.Serializer):
    category_id = serializers.IntegerField()
    amount = serializers.DecimalField(max_digits=20, decimal_places=6)
    comment = serializers.CharField(required=False, allow_blank=True, default="")


class TransactionListSerializer(serializers.ModelSerializer):
    bank_account_name = serializers.CharField(source="bank_account.name", read_only=True)
    counterparty_display = serializers.SerializerMethodField()
    currency_code = serializers.CharField(source="currency_id", read_only=True)
    classification_status = serializers.SerializerMethodField()
    classification_method = serializers.SerializerMethodField()
    categories = serializers.SerializerMethodField()
    allocated_amount = serializers.SerializerMethodField()
    amount_in_rub = serializers.SerializerMethodField()

    class Meta:
        model = FinancialTransaction
        fields = [
            "id", "bank_account", "bank_account_name", "counterparty", "counterparty_display", "counterparty_name", "counterparty_inn",
            "currency", "currency_code", "operation_date", "amount", "direction", "purpose",
            "is_internal_transfer", "origin", "status", "classification_status", "classification_method",
            "categories", "allocated_amount", "amount_in_rub", "created_at",
        ]

    def get_counterparty_display(self, obj):
        return (obj.counterparty.name if obj.counterparty else "") or obj.counterparty_name

    def get_classification_status(self, obj):
        c = getattr(obj, "classification", None)
        return c.status if c else "UNCLASSIFIED"

    def get_classification_method(self, obj):
        c = getattr(obj, "classification", None)
        return c.method if c else ""

    def get_categories(self, obj):
        return [
            {"category_id": a.category_id, "code": a.category.code, "name": a.category.name, "amount": str(a.amount)}
            for a in obj.allocations.select_related("category").all()
        ]

    def get_allocated_amount(self, obj):
        total = sum((a.amount for a in obj.allocations.all()), start=0)
        return str(total)

    def get_amount_in_rub(self, obj):
        valuation = obj.valuations.order_by("-version").first()
        return str(valuation.amount_in_base) if valuation else None


class ManualTransactionSerializer(serializers.ModelSerializer):
    comment = serializers.CharField(write_only=True, required=False, allow_blank=True, default="")

    class Meta:
        model = FinancialTransaction
        fields = [
            "id", "legal_entity", "bank_account", "counterparty", "currency", "operation_date",
            "amount", "direction", "purpose", "counterparty_name", "counterparty_inn", "comment",
        ]

    def create(self, validated_data):
        validated_data.pop("comment", "")
        validated_data["origin"] = FinancialTransaction.Origin.MANUAL
        return super().create(validated_data)


class BudgetItemSerializer(serializers.ModelSerializer):
    category_code = serializers.CharField(source="category.code", read_only=True)

    class Meta:
        model = BudgetItem
        fields = ["id", "category", "category_code", "currency_code", "planned_amount", "comment"]


class BudgetSerializer(serializers.ModelSerializer):
    items = BudgetItemSerializer(many=True, required=False)

    class Meta:
        model = Budget
        fields = [
            "id", "legal_entity", "name", "period_start", "period_end", "currency_code",
            "status", "version", "items", "created_by", "approved_by", "approved_at", "created_at",
        ]
        read_only_fields = ["id", "status", "version", "approved_by", "approved_at", "created_at"]

    def create(self, validated_data):
        items = validated_data.pop("items", [])
        budget = Budget.objects.create(**validated_data)
        for item in items:
            BudgetItem.objects.create(budget=budget, **item)
        return budget

    def update(self, instance, validated_data):
        items = validated_data.pop("items", None)
        for key, value in validated_data.items():
            setattr(instance, key, value)
        instance.save()
        if items is not None:
            instance.items.all().delete()
            for item in items:
                BudgetItem.objects.create(budget=instance, **item)
        return instance


class StatementImportSerializer(serializers.ModelSerializer):
    bank_account_name = serializers.CharField(source="bank_account.name", read_only=True)

    class Meta:
        model = StatementImport
        fields = [
            "id", "bank_account", "bank_account_name", "file_name", "file_format", "checksum", "status",
            "records_total", "records_imported", "records_duplicates", "records_errors", "errors",
            "uploaded_by", "storage_key", "uploaded_at", "finished_at",
        ]


class StatementLinePreviewSerializer(serializers.Serializer):
    # Используется только для документирования контракта предпросмотра.
    operation_date = serializers.DateField()
    amount = serializers.DecimalField(max_digits=20, decimal_places=6)
    direction = serializers.CharField()
    purpose = serializers.CharField(allow_blank=True)
    counterparty_name = serializers.CharField(allow_blank=True)
    counterparty_inn = serializers.CharField(allow_blank=True)
