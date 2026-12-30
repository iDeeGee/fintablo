import io
from datetime import date
from decimal import Decimal

import openpyxl
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient

from apps.users.models import (
    AuditLog,
    Permission,
    Role,
    RolePermission,
    UserRole,
    UserTOTP,
    UserRecoveryCode,
)
from apps.users.totp import encrypt_secret, generate_recovery_codes, verify_code
import pyotp

from .importers import parse_statement
from .models import (
    AccountBalanceSnapshot,
    Bank,
    BankAccount,
    BankStatementLine,
    Budget,
    BudgetItem,
    ClassificationRule,
    Currency,
    ExchangeRate,
    FinancialCategory,
    FinancialTransaction,
    InternalTransferPair,
    LegalEntity,
    TransactionSource,
)
from .services import apply_allocations, ensure_valuation, plan_fact_rows, try_auto_classify

User = get_user_model()


def make_role(code, perm_codes):
    role, _ = Role.objects.get_or_create(code=code, defaults={"name": code})
    for perm_code in perm_codes:
        perm, _ = Permission.objects.get_or_create(code=perm_code, defaults={"name": perm_code})
        RolePermission.objects.get_or_create(role=role, permission=perm)
    return role


def make_user(username, role_codes):
    user = User.objects.create_user(username=username, password="testpass12345")
    for code in role_codes:
        role = make_role(code, ALL_ROLE_PERMS[code])
        UserRole.objects.create(user=user, role=role)
    return user


ALL_ROLE_PERMS = {
    "CFO": ["dashboard.view", "analytics.view", "transactions.view", "transactions.create",
            "transactions.edit", "transactions.classify", "classification.rules.manage",
            "statements.import", "budgets.view", "budgets.create", "budgets.edit", "audit.view"],
    "CEO": ["dashboard.view", "analytics.view", "transactions.view", "budgets.view", "budgets.approve"],
    "ANALYST": ["dashboard.view", "analytics.view", "transactions.view", "budgets.view"],
}


class FinanceBase(TestCase):
    def setUp(self):
        self.legal = LegalEntity.objects.create(name="Тестовый завод", inn="7701234567")
        for code, name in [("RUB", "Рубль"), ("USD", "Доллар"), ("EUR", "Евро")]:
            Currency.objects.get_or_create(code=code, defaults={"name": name})
        self.bank = Bank.objects.create(name="ТестБанк", bik="044000000")
        self.account_rub = BankAccount.objects.create(
            legal_entity=self.legal, bank=self.bank, currency_id="RUB",
            account_number="40702810400000000001", name="Основной RUB",
        )
        self.account_rub2 = BankAccount.objects.create(
            legal_entity=self.legal, bank=self.bank, currency_id="RUB",
            account_number="40702810500000000002", name="Дополнительный RUB",
        )
        self.account_usd = BankAccount.objects.create(
            legal_entity=self.legal, bank=self.bank, currency_id="USD",
            account_number="40702840600000000003", name="Валютный USD",
        )
        self.income_cat = FinancialCategory.objects.create(code="INC-KVAS", name="Квас", category_type="INCOME")
        self.expense_raw = FinancialCategory.objects.create(code="EXP-RAW", name="Сырьё", category_type="EXPENSE")
        self.expense_pack = FinancialCategory.objects.create(code="EXP-PACK", name="Упаковка", category_type="EXPENSE")
        self.expense_transport = FinancialCategory.objects.create(code="EXP-TRANSPORT", name="Транспортировка", category_type="EXPENSE")
        self.cfo = make_user("cfo_test", ["CFO"])
        self.ceo = make_user("ceo_test", ["CEO"])
        self.analyst = make_user("analyst_test", ["ANALYST"])

    def make_tx(self, account=None, amount="100000.00", direction="EXPENSE", purpose="Оплата упаковки", op_date=date(2026, 12, 1), currency="RUB"):
        return FinancialTransaction.objects.create(
            legal_entity=self.legal, bank_account=account or self.account_rub, currency_id=currency,
            operation_date=op_date, amount=Decimal(amount), direction=direction, purpose=purpose,
            origin=FinancialTransaction.Origin.MANUAL, created_by=self.cfo,
        )


class AllocationAndClassificationTests(FinanceBase):
    def test_mixed_payment_allocations_variant_b(self):
        tx = self.make_tx(amount="300000.00")
        apply_allocations(
            tx,
            [
                {"category_id": self.expense_raw.pk, "amount": "180000.00"},
                {"category_id": self.expense_pack.pk, "amount": "80000.00"},
                {"category_id": self.expense_transport.pk, "amount": "40000.00"},
            ],
            user=self.cfo, reason="Тест", method="MANUAL",
        )
        tx.refresh_from_db()
        self.assertEqual(tx.classification.status, "CONFIRMED")
        self.assertEqual(tx.allocations.count(), 3)
        self.assertEqual(tx.allocation_history.count(), 1)

    def test_allocation_sum_and_type_validation(self):
        tx = self.make_tx(amount="100000.00")
        with self.assertRaises(ValueError):
            apply_allocations(tx, [
                {"category_id": self.expense_raw.pk, "amount": "60000.00"},
                {"category_id": self.expense_pack.pk, "amount": "50000.00"},
            ], user=self.cfo)
        with self.assertRaises(ValueError):
            apply_allocations(tx, [{"category_id": self.income_cat.pk, "amount": "1000.00"}], user=self.cfo)
        self.assertEqual(tx.allocations.count(), 0)

    def test_auto_classification_and_manual_not_overwritten(self):
        ClassificationRule.objects.create(
            category=self.expense_pack, name="Упаковка", priority=80,
            conditions={"all": [{"field": "purpose", "operator": "contains", "value": "упаковк"}]},
        )
        tx = self.make_tx()
        try_auto_classify(tx, user=self.cfo)
        tx.refresh_from_db()
        self.assertEqual(list(tx.allocations.values_list("category_id", flat=True)), [self.expense_pack.pk])

        tx2 = self.make_tx(purpose="Оплата упаковки, ручное распределение")
        apply_allocations(tx2, [{"category_id": self.expense_raw.pk, "amount": "100000.00"}], user=self.cfo, method="MANUAL")
        try_auto_classify(tx2, user=self.cfo)
        tx2.refresh_from_db()
        self.assertEqual(list(tx2.allocations.values_list("category_id", flat=True)), [self.expense_raw.pk])
        self.assertEqual(tx2.classification.method, "MANUAL")

    def test_internal_transfer_allocations_forbidden(self):
        tx = self.make_tx()
        tx.is_internal_transfer = True
        tx.save(update_fields=["is_internal_transfer"])
        with self.assertRaises(ValueError):
            apply_allocations(tx, [{"category_id": self.expense_raw.pk, "amount": "1000.00"}], user=self.cfo)


class ImportTests(FinanceBase):
    CSV_CONTENT = (
        "Дата;Сумма;Назначение платежа;Контрагент;ИНН;ID операции\n"
        "01.12.2026;250000.00;Оплата по счету 101 за квас;ООО Торговый дом;7712345011;BANK-1\n"
        "02.12.2026;-80000.00;Оплата поставщику за сырьё;ООО ХмельСырьё;7702234011;BANK-2\n"
    ).encode("utf-8")

    def test_preview_does_not_write_then_import_dedup(self):
        client = APIClient()
        client.force_authenticate(self.cfo)
        preview = client.post(
            "/api/statements/preview/",
            {"file": SimpleUploadedFile("s.csv", self.CSV_CONTENT, content_type="text/csv"), "bank_account_id": self.account_rub.pk},
            format="multipart",
        )
        self.assertEqual(preview.status_code, 200, preview.content)
        self.assertEqual(preview.json()["valid_rows"], 2)
        self.assertEqual(BankStatementLine.objects.count(), 0)

        first = client.post(
            "/api/statements/import/",
            {"file": SimpleUploadedFile("s.csv", self.CSV_CONTENT, content_type="text/csv"), "bank_account_id": self.account_rub.pk},
            format="multipart",
        )
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(first.json()["imported"], 2)
        self.assertEqual(FinancialTransaction.objects.count(), 2)

        second = client.post(
            "/api/statements/import/",
            {"file": SimpleUploadedFile("s.csv", self.CSV_CONTENT, content_type="text/csv"), "bank_account_id": self.account_rub.pk},
            format="multipart",
        )
        self.assertEqual(second.json()["duplicates"], 2)
        self.assertEqual(second.json()["imported"], 0)
        self.assertEqual(BankStatementLine.objects.count(), 2)

    def test_xml_xlsx_html_parsers(self):
        fmt, rows, errors = parse_statement(
            "s.xml",
            """<?xml version="1.0"?><statement><operations><operation>
            <operation_date>2026-12-01</operation_date><amount>100.00</amount><direction>INCOME</direction>
            <purpose>Поступление</purpose></operation></operations></statement>""".encode("utf-8"),
            "RUB",
        )
        self.assertEqual(fmt, "XML")
        self.assertEqual(len(rows), 1)
        self.assertEqual(str(rows[0]["amount"]), "100.00")

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["Дата", "Сумма", "Назначение платежа", "Контрагент"])
        ws.append([date(2026, 12, 1), 500, "Оплата за квас", "ООО Торг"])
        buf = io.BytesIO()
        wb.save(buf)
        fmt, rows, errors = parse_statement("s.xlsx", buf.getvalue(), "RUB")
        self.assertEqual(fmt, "XLSX")
        self.assertEqual(len(rows), 1)

        html = "<table><tr><th>Дата</th><th>Сумма</th><th>Назначение платежа</th></tr><tr><td>01.12.2026</td><td>700</td><td>Поступление</td></tr></table>".encode("utf-8")
        fmt, rows, errors = parse_statement("s.html", html, "RUB")
        self.assertEqual(fmt, "HTML")
        self.assertEqual(len(rows), 1)

    def test_statement_line_immutable(self):
        fmt, rows, _errors = parse_statement("s.csv", self.CSV_CONTENT, "RUB")
        self.assertEqual(len(rows), 2)
        from .models import BankStatement, StatementImport

        imp = StatementImport.objects.create(bank_account=self.account_rub, file_name="s.csv", file_format="CSV", checksum="x")
        stmt = BankStatement.objects.create(import_record=imp, bank_account=self.account_rub)
        line = BankStatementLine.objects.create(
            statement=stmt, operation_date=date(2026, 12, 1), amount=Decimal("10"), currency_id="RUB",
            direction="INCOME", fingerprint="f" * 64,
        )
        line.amount = Decimal("11")
        with self.assertRaises(PermissionError):
            line.save()
        with self.assertRaises(PermissionError):
            line.delete()


class CurrencyAndPlanFactTests(FinanceBase):
    def test_valuation_prior_rate_and_nominal(self):
        # Курс за номинал 10 единиц = 950 RUB -> за единицу 95. Будущий курс игнорируется.
        ExchangeRate.objects.create(
            currency_id="USD", rate_date=date(2026, 1, 1), nominal=Decimal("10"),
            rate_value=Decimal("950"), rate_per_unit=Decimal("95"), source="CBR",
        )
        ExchangeRate.objects.create(
            currency_id="USD", rate_date=date(2026, 2, 1), nominal=Decimal("1"),
            rate_value=Decimal("200"), rate_per_unit=Decimal("200"), source="CBR",
        )
        tx = self.make_tx(account=self.account_usd, amount="1000.00", direction="INCOME", currency="USD", op_date=date(2026, 1, 15))
        valuation = ensure_valuation(tx)
        self.assertEqual(valuation.amount_in_base, Decimal("95000.000000"))
        self.assertEqual(valuation.applied_rate, Decimal("95"))
        # Перерасчёт создаёт новую версию, старую не перезаписывает.
        v2 = ensure_valuation(tx, reason="Перерасчёт")
        self.assertEqual(v2.version, 2)
        self.assertEqual(tx.valuations.count(), 2)

    def test_plan_fact_by_allocations_excludes_internal(self):
        budget = Budget.objects.create(
            legal_entity=self.legal, name="Декабрь 2026", period_start=date(2026, 12, 1), period_end=date(2026, 12, 31),
            status=Budget.Status.APPROVED, created_by=self.cfo,
        )
        BudgetItem.objects.create(budget=budget, category=self.expense_raw, planned_amount=Decimal("100000"))
        BudgetItem.objects.create(budget=budget, category=self.expense_pack, planned_amount=Decimal("50000"))
        tx = self.make_tx(amount="300000.00")
        apply_allocations(
            tx,
            [{"category_id": self.expense_raw.pk, "amount": "180000.00"},
             {"category_id": self.expense_pack.pk, "amount": "120000.00"}],
            user=self.cfo,
        )
        rows = {r["category_code"]: r for r in plan_fact_rows(budget)}
        self.assertEqual(Decimal(rows["EXP-RAW"]["fact"]), Decimal("180000.000000"))
        self.assertEqual(Decimal(rows["EXP-PACK"]["fact"]), Decimal("120000.000000"))


class ApiAnd1CTests(FinanceBase):
    def test_dashboard_excludes_internal_from_income_expense(self):
        income = self.make_tx(amount="100000.00", direction="INCOME", purpose="Поступление за квас")
        ensure_valuation(income)
        out_tx = self.make_tx(amount="40000.00", direction="EXPENSE", op_date=date(2026, 12, 2))
        in_tx = FinancialTransaction.objects.create(
            legal_entity=self.legal, bank_account=self.account_rub2, currency_id="RUB",
            operation_date=date(2026, 12, 2), amount=Decimal("40000.00"), direction="INCOME",
            purpose="С собственного счёта", origin="BANK",
        )
        InternalTransferPair.objects.create(outgoing_transaction=out_tx, incoming_transaction=in_tx, matching_status="MANUAL")
        FinancialTransaction.objects.filter(pk__in=[out_tx.pk, in_tx.pk]).update(is_internal_transfer=True)
        client = APIClient()
        client.force_authenticate(self.ceo)
        response = client.get("/api/dashboard/?date_from=2026-12-01&date_to=2026-12-31")
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(Decimal(data["income_rub"]), Decimal("100000.000000"))
        self.assertEqual(Decimal(data["expense_rub"]), Decimal("0"))
        self.assertEqual(Decimal(data["internal_transfers_rub"]), Decimal("40000.000000"))

    def test_permissions_manual_create(self):
        payload = {
            "legal_entity": self.legal.pk, "bank_account": self.account_rub.pk, "currency": "RUB",
            "operation_date": str(date(2026, 12, 5)), "amount": "1000.00", "direction": "EXPENSE",
            "purpose": "Ручная операция", "comment": "Основание: тест",
        }
        analyst_client = APIClient()
        analyst_client.force_authenticate(self.analyst)
        denied = analyst_client.post("/api/transactions/", payload, format="json")
        self.assertEqual(denied.status_code, 403)

        cfo_client = APIClient()
        cfo_client.force_authenticate(self.cfo)
        created = cfo_client.post("/api/transactions/", payload, format="json")
        self.assertEqual(created.status_code, 201, created.content)

    def test_onec_idempotent_transactions(self):
        client = APIClient()
        payload = {
            "items": [{
                "external_id": "onec-test-1", "bank_account_number": self.account_rub.account_number,
                "operation_date": str(date(2026, 12, 1)), "amount": "250000.00", "direction": "INCOME",
                "currency_code": "RUB", "purpose": "Оплата по счету за квас",
                "counterparty_inn": "7712345011", "counterparty_name": "ООО Торговый дом",
            }]
        }
        headers = {"HTTP_X_API_KEY": "fintablo-1c-demo-key"}
        first = client.post("/api/integrations/1c/transactions/", payload, format="json", **headers)
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(first.json()["results"][0]["status"], "created")
        second = client.post("/api/integrations/1c/transactions/", payload, format="json", **headers)
        self.assertEqual(second.json()["results"][0]["status"], "duplicate")
        sources = TransactionSource.objects.filter(source_system="ONEC", external_id="onec-test-1")
        self.assertEqual(sources.count(), 1)
        self.assertEqual(sources.first().transaction.origin, "ONEC")

    def test_onec_bad_key_rejected(self):
        client = APIClient()
        response = client.post("/api/integrations/1c/transactions/", {"items": []}, format="json", HTTP_X_API_KEY="wrong")
        self.assertEqual(response.status_code, 403)


class SecurityTests(TestCase):
    def test_totp_verify_and_reuse_rejected_and_recovery_one_time(self):
        user = User.objects.create_user(username="totp_user", password="testpass12345")
        secret = pyotp.random_base32()
        UserTOTP.objects.create(user=user, secret_encrypted=encrypt_secret(secret), is_enabled=True)
        code = pyotp.TOTP(secret).now()
        self.assertTrue(verify_code(user, code))
        self.assertFalse(verify_code(user, code), "Повторное использование TOTP-кода должно отклоняться")
        codes = generate_recovery_codes(user, count=3)
        self.assertTrue(verify_code(user, codes[0]))
        self.assertFalse(verify_code(user, codes[0]), "Резервный код одноразовый")
        self.assertEqual(UserRecoveryCode.objects.filter(user=user, used_at__isnull=True).count(), 2)

    def test_audit_append_only(self):
        log = AuditLog.objects.create(event_type="test_event", module="tests")
        log.description = "changed"
        with self.assertRaises(PermissionError):
            log.save()
        with self.assertRaises(PermissionError):
            log.delete()
