"""Первичное наполнение системы и создание администратора по умолчанию.

Команда идемпотентна по факту наличия сгенерированных операций (source external_id seed-*):
повторный запуск сообщает, что наполнение уже выполнено, и не создаёт дубликаты.

Администратор: логин ADMIN_USERNAME (по умолчанию admin). Пароль — ADMIN_PASSWORD из
окружения; если не задан, применяется начальный пароль admin12345 с предупреждением
о немедленной смене. Демо-пользователи ролей: ceo/cfo/coo/analyst с паролями
<логин>12345 — только для первичной проверки, в боевой эксплуатации сменить.
"""
import hashlib
import random
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from apps.finance.services import apply_allocations, calculated_balance, ensure_valuation, get_or_create_counterparty
from apps.platform.models import IntegrationConnection, SystemSetting
from apps.users.models import Permission, Role, RolePermission, User, UserRole

from ...models import (
    AccountBalanceSnapshot,
    Bank,
    BankAccount,
    Budget,
    BudgetItem,
    ClassificationRule,
    Counterparty,
    Currency,
    ExchangeRate,
    FinancialCategory,
    FinancialTransaction,
    InternalTransferPair,
    LegalEntity,
    StatementImport,
    TransactionSource,
)

PERMISSIONS = [
    ("dashboard.view", "Финансовое табло", "dashboard"),
    ("analytics.view", "Аналитика и отчёты", "analytics"),
    ("transactions.view", "Просмотр операций", "transactions"),
    ("transactions.create", "Создание ручных операций", "transactions"),
    ("transactions.edit", "Отмена/изменение разрешённых полей операций", "transactions"),
    ("transactions.classify", "Классификация операций", "transactions"),
    ("classification.rules.manage", "Управление правилами классификации", "classification"),
    ("statements.import", "Импорт банковских выписок", "statements"),
    ("budgets.view", "Просмотр бюджетов", "budgets"),
    ("budgets.create", "Создание бюджетов", "budgets"),
    ("budgets.edit", "Изменение бюджетов", "budgets"),
    ("budgets.approve", "Утверждение бюджетов", "budgets"),
    ("integrations.view", "Просмотр интеграций", "integrations"),
    ("integrations.manage", "Управление подключениями", "integrations"),
    ("users.manage", "Управление пользователями", "users"),
    ("roles.manage", "Управление ролями", "users"),
    ("system.settings.manage", "Системные настройки", "system"),
    ("system.backups.manage", "Резервное копирование", "system"),
    ("audit.view", "Просмотр аудита", "system"),
]

ROLE_MATRIX = {
    "ADMIN": ["dashboard.view", "analytics.view", "transactions.view", "budgets.view",
              "integrations.view", "integrations.manage", "users.manage", "roles.manage",
              "system.settings.manage", "system.backups.manage", "audit.view"],
    "CEO": ["dashboard.view", "analytics.view", "transactions.view", "budgets.view", "budgets.approve"],
    "CFO": ["dashboard.view", "analytics.view", "transactions.view", "transactions.create", "transactions.edit",
            "transactions.classify", "classification.rules.manage", "statements.import",
            "budgets.view", "budgets.create", "budgets.edit", "integrations.view", "integrations.manage", "audit.view"],
    "COO": ["dashboard.view", "analytics.view", "transactions.view", "budgets.view"],
    "ANALYST": ["dashboard.view", "analytics.view", "transactions.view", "budgets.view"],
}

ROLE_NAMES = {
    "ADMIN": "Администратор",
    "CEO": "Генеральный директор",
    "CFO": "Финансовый директор",
    "COO": "Операционный директор",
    "ANALYST": "Аналитик",
}


def first_day_of_month(d):
    return d.replace(day=1)


def add_months(d, months):
    month = d.month - 1 + months
    year = d.year + month // 12
    month = month % 12 + 1
    return date(year, month, 1)


class Command(BaseCommand):
    help = "Первичное наполнение: роли, администратор, счета, статьи, правила, курсы, бюджет, операции"

    def handle(self, *args, **options):
        if TransactionSource.objects.filter(external_id__startswith="seed-").exists():
            self.stdout.write(self.style.WARNING("Первичное наполнение уже выполнено, дубликаты не создаются."))
            # Дозаполнение существующих баз: бюджеты за полные 2025 и 2026 годы и синтетический журнал импортов.
            self._backfill_budgets_and_imports()
            return
        with transaction.atomic():
            admin, cfo, ceo = self._users()
            legal = self._legal_and_accounts()
            categories = self._categories()
            counterparties = self._counterparties(legal)
            self._rules(categories, counterparties)
            self._rates()
            self._settings(cfo)
            self._connection(admin)
            self._budgets(legal["legal"], categories, cfo, ceo)
            self._synthetic_imports(cfo)
            count = self._operations(legal, categories, counterparties, cfo)
            self._historical_operations()
            self._diversify_seed_sources()
        self.stdout.write(self.style.SUCCESS(f"Готово. Создано операций при первичном наполнении: {count}"))
        self.stdout.write(f"Администратор: {admin.username} (пароль из ADMIN_PASSWORD или начальный — см. вывод/DEMO_PASSWORD при первом запуске)")
        self.stdout.write("Демо-пользователи: ceo, cfo, coo, analyst (пароли <логин>12345)")

    def _users(self):
        permissions = {}
        for code, name, module in PERMISSIONS:
            permissions[code], _ = Permission.objects.get_or_create(code=code, defaults={"name": name, "module": module})
        roles = {}
        for code, name in ROLE_NAMES.items():
            role, _ = Role.objects.get_or_create(code=code, defaults={"name": name})
            roles[code] = role
            for perm_code in ROLE_MATRIX[code]:
                RolePermission.objects.get_or_create(role=role, permission=permissions[perm_code])

        def make_user(username, password, role_code, first_name="", last_name="", staff=False):
            user, created = User.objects.get_or_create(username=username, defaults={"first_name": first_name, "last_name": last_name})
            if created:
                user.set_password(password)
                user.is_staff = staff
                user.save()
            UserRole.objects.get_or_create(user=user, role=roles[role_code])
            return user

        admin_password = settings.ADMIN_PASSWORD or "admin12345"
        if not settings.ADMIN_PASSWORD:
            self.stdout.write(self.style.WARNING(
                "ВНИМАНИЕ: ADMIN_PASSWORD не задан — применён начальный пароль admin12345. Немедленно смените его при первом входе."
            ))
        print(f"DEMO_PASSWORD={admin_password}")  # только для вывода первичного запуска в журнал пусконаладки
        admin = make_user(settings.ADMIN_USERNAME, admin_password, "ADMIN", "Администратор", "системы", staff=True)
        ceo = make_user("ceo", "ceo12345", "CEO", "Генеральный", "директор")
        cfo = make_user("cfo", "cfo12345", "CFO", "Финансовый", "директор")
        make_user("coo", "coo12345", "COO", "Операционный", "директор")
        make_user("analyst", "analyst12345", "ANALYST")
        return admin, cfo, ceo

    def _legal_and_accounts(self):
        for code, name, numeric in [("RUB", "Российский рубль", 643), ("USD", "Доллар США", 840), ("EUR", "Евро", 978), ("BYN", "Белорусский рубль", 933)]:
            Currency.objects.get_or_create(code=code, defaults={"name": name, "numeric_code": numeric})
        legal, _ = LegalEntity.objects.get_or_create(
            inn="7701234567", defaults={"name": "ООО «Завод напитков «Родник»»", "kpp": "770101001"}
        )
        banks = {}
        for name, bik in [("ПАО Сбербанк", "044525225"), ("Банк ВТБ (ПАО)", "044525187"), ("АО «Альфа-Банк»", "044525593")]:
            banks[name], _ = Bank.objects.get_or_create(name=name, defaults={"bik": bik})
        accounts_spec = [
            ("Основной счёт (RUB)", "40702810400000000001", banks["ПАО Сбербанк"], "RUB"),
            ("Дополнительный счёт (RUB)", "40702810500000000002", banks["Банк ВТБ (ПАО)"], "RUB"),
            ("Валютный счёт (USD)", "40702840600000000003", banks["ПАО Сбербанк"], "USD"),
            ("Валютный счёт (EUR)", "40702840700000000004", banks["АО «Альфа-Банк»"], "EUR"),
        ]
        accounts = {}
        for name, number, bank, currency_code in accounts_spec:
            account, _ = BankAccount.objects.get_or_create(
                legal_entity=legal, account_number=number,
                defaults={"bank": bank, "currency_id": currency_code, "name": name},
            )
            accounts[currency_code + ":" + number] = account
        return {"legal": legal, "accounts": accounts}

    def _categories(self):
        spec = [
            (None, "INC-SALES", "Выручка от реализации", "INCOME", 1),
            ("INC-SALES", "INC-KVAS", "Квас", "INCOME", 1),
            ("INC-SALES", "INC-DRINKS", "Безалкогольные напитки", "INCOME", 2),
            ("INC-SALES", "INC-MALT", "Солод", "INCOME", 3),
            (None, "INC-OTHER", "Прочие доходы", "INCOME", 2),
            (None, "INC-FIN", "Финансовые доходы", "INCOME", 3),
            (None, "EXP-PROD", "Производственные расходы", "EXPENSE", 1),
            ("EXP-PROD", "EXP-RAW", "Сырьё", "EXPENSE", 1),
            ("EXP-PROD", "EXP-PACK", "Упаковка", "EXPENSE", 2),
            ("EXP-PROD", "EXP-ENERGY", "Энергоресурсы", "EXPENSE", 3),
            ("EXP-PROD", "EXP-SERVICES", "Производственные услуги", "EXPENSE", 4),
            (None, "EXP-COMM", "Коммерческие расходы", "EXPENSE", 2),
            ("EXP-COMM", "EXP-TRANSPORT", "Транспортировка", "EXPENSE", 1),
            ("EXP-COMM", "EXP-ADS", "Реклама", "EXPENSE", 2),
            (None, "EXP-ADMIN", "Административные расходы", "EXPENSE", 3),
            (None, "EXP-PAYROLL", "Заработная плата", "EXPENSE", 4),
            (None, "EXP-TAX", "Налоги и сборы", "EXPENSE", 5),
            (None, "EXP-FIN", "Финансовые расходы", "EXPENSE", 6),
        ]
        created = {}
        for parent_code, code, name, ctype, order in spec:
            parent = created.get(parent_code) if parent_code else None
            category, _ = FinancialCategory.objects.get_or_create(
                code=code, defaults={"parent": parent, "name": name, "category_type": ctype, "sort_order": order}
            )
            created[code] = category
        return created

    def _counterparties(self, bundle):
        legal = bundle["legal"]
        spec = [
            ("ООО Торговый дом «Родник»", "7712345011"),
            ("ООО «Напитки Опт»", "7712345022"),
            ("ООО «Регион Торг»", "7712345033"),
            ("ООО «ХмельСырьё»", "7702234011"),
            ("ООО «Упаковка Плюс»", "7702234022"),
            ("АО «Городские электросети»", "7702234033"),
            ("ООО «Логистика Нева»", "7702234044"),
            ("ООО «Рекламное бюро «Вкус»»", "7702234055"),
            ("ООО «ТехноСервис»", "7702234066"),
            ("Межрайонная ИФНС", "7702234077"),
        ]
        result = {}
        for name, inn in spec:
            cp = get_or_create_counterparty(legal, name, inn)
            result[inn] = cp
        return result

    def _rules(self, categories, counterparties):
        rules = [
            ("Поступление за квас", categories["INC-KVAS"], 90,
             {"all": [{"field": "direction", "operator": "eq", "value": "INCOME"},
                      {"field": "purpose", "operator": "contains", "value": "квас"}]}),
            ("Поступление за солод", categories["INC-MALT"], 90,
             {"all": [{"field": "direction", "operator": "eq", "value": "INCOME"},
                      {"field": "purpose", "operator": "contains", "value": "солод"}]}),
            ("Поставщик сырья", categories["EXP-RAW"], 100,
             {"all": [{"field": "direction", "operator": "eq", "value": "EXPENSE"},
                      {"field": "counterparty_inn", "operator": "eq", "value": "7702234011"}]}),
            ("Упаковка по назначению", categories["EXP-PACK"], 80,
             {"all": [{"field": "direction", "operator": "eq", "value": "EXPENSE"},
                      {"field": "purpose", "operator": "contains", "value": "упаковк"}]}),
            ("Электроэнергия", categories["EXP-ENERGY"], 80,
             {"all": [{"field": "direction", "operator": "eq", "value": "EXPENSE"},
                      {"field": "purpose", "operator": "contains", "value": "электроэнерг"}]}),
            ("Заработная плата", categories["EXP-PAYROLL"], 95,
             {"all": [{"field": "direction", "operator": "eq", "value": "EXPENSE"},
                      {"field": "purpose", "operator": "contains", "value": "заработ"}]}),
            ("Транспортный контрагент", categories["EXP-TRANSPORT"], 85,
             {"all": [{"field": "direction", "operator": "eq", "value": "EXPENSE"},
                      {"field": "counterparty_inn", "operator": "eq", "value": "7702234044"}]}),
            ("Налоги по назначению", categories["EXP-TAX"], 85,
             {"all": [{"field": "direction", "operator": "eq", "value": "EXPENSE"},
                      {"field": "purpose", "operator": "contains", "value": "налог"}]}),
        ]
        for name, category, priority, conditions in rules:
            ClassificationRule.objects.get_or_create(
                name=name, defaults={"category": category, "priority": priority, "conditions": conditions}
            )

    def _rates(self):
        today = date.today()
        # История курсов с декабря 2024 года — чтобы валютные операции 2025–2026 годов оценивались в RUB.
        start = min(today - timedelta(days=120), date(2024, 12, 1))
        rng = random.Random(7)
        for offset in range((today - start).days + 1):
            day = start + timedelta(days=offset)
            for code, base, nominal in [("USD", Decimal("90"), 1), ("EUR", Decimal("98"), 1), ("BYN", Decimal("28"), 1)]:
                value = base + Decimal(str(round(((offset % 28) - 14) * 0.07, 4)))
                ExchangeRate.objects.get_or_create(
                    currency_id=code, rate_date=day, source="CBR",
                    defaults={"nominal": Decimal(nominal), "rate_value": value.quantize(Decimal("0.0001")),
                              "rate_per_unit": (value / Decimal(nominal)).quantize(Decimal("0.0000000001"))},
                )

    def _settings(self, user):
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
        for key, value in defaults.items():
            SystemSetting.objects.get_or_create(key=key, defaults={"value": value, "updated_by": user})

    def _connection(self, admin):
        if not IntegrationConnection.objects.filter(name="1С:КА 2.5 (mock)").exists():
            connection = IntegrationConnection(name="1С:КА 2.5 (mock)", system_type="ONEC_KA", created_by=admin)
            raw = connection.set_new_api_key()
            connection.save()
            self.stdout.write(self.style.NOTICE(f"Подключение 1С создано. API-ключ (один раз): {raw}"))

    def _budgets(self, legal, categories, cfo, ceo):
        """Бюджеты за полные 2025 и 2026 годы (помесячно, версия 1).

        Прошедшие месяцы утверждаются генеральным директором, текущий и будущие остаются
        в статусе проекта (DRAFT). Суммы плана — базовые величины с сезонным коэффициентом месяца.
        Идемпотентно: существующие бюджеты и статьи не дублируются и не перезаписываются.
        """
        today = date.today()
        planned = {
            "INC-KVAS": Decimal("3200000"), "INC-DRINKS": Decimal("1400000"), "INC-MALT": Decimal("900000"),
            "INC-OTHER": Decimal("80000"), "INC-FIN": Decimal("20000"),
            "EXP-RAW": Decimal("1200000"), "EXP-PACK": Decimal("500000"), "EXP-ENERGY": Decimal("350000"),
            "EXP-SERVICES": Decimal("220000"), "EXP-TRANSPORT": Decimal("300000"), "EXP-ADS": Decimal("150000"),
            "EXP-ADMIN": Decimal("180000"), "EXP-PAYROLL": Decimal("950000"), "EXP-TAX": Decimal("320000"),
            "EXP-FIN": Decimal("60000"),
        }
        # Сезонный коэффициент по месяцам (январь..декабрь): летом продажи напитков выше.
        seasonal = ["0.85", "0.90", "1.00", "1.05", "1.15", "1.25", "1.30", "1.25", "1.10", "1.00", "0.95", "1.05"]
        for year in (2025, 2026):
            for month in range(1, 13):
                period_start = date(year, month, 1)
                period_end = add_months(period_start, 1) - timedelta(days=1)
                is_past = period_end < today
                status = Budget.Status.APPROVED if is_past else Budget.Status.DRAFT
                approver = ceo if is_past else None
                budget, _created = Budget.objects.get_or_create(
                    legal_entity=legal, period_start=period_start, period_end=period_end, version=1,
                    defaults={"name": f"Бюджет {period_start:%m.%Y}", "status": status, "created_by": cfo,
                              "approved_by": approver, "approved_at": timezone.now() if approver else None},
                )
                factor = Decimal(seasonal[month - 1])
                for code, amount in planned.items():
                    BudgetItem.objects.get_or_create(
                        budget=budget, category=categories[code],
                        defaults={"planned_amount": (amount * factor).quantize(Decimal("0.01")), "currency_code": "RUB"},
                    )

    def _backfill_budgets_and_imports(self):
        """Дозаполнение уже созданной демо-базы: бюджеты 2025–2026 и синтетический журнал импортов."""
        legal = LegalEntity.objects.filter(is_active=True).order_by("id").first()
        if legal is None:
            self.stdout.write(self.style.WARNING("Юридическое лицо не найдено, дозаполнение пропущено."))
            return
        categories = {c.code: c for c in FinancialCategory.objects.all()}
        cfo = User.objects.filter(username="cfo").first()
        ceo = User.objects.filter(username="ceo").first()
        if cfo is not None and ceo is not None and len(categories) >= 15:
            with transaction.atomic():
                self._budgets(legal, categories, cfo, ceo)
                self._synthetic_imports(cfo)
                self._rates()
                self._historical_operations()
                self._diversify_seed_sources()
            total = Budget.objects.filter(legal_entity=legal, version=1).count()
            self.stdout.write(self.style.SUCCESS(
                f"Дозаполнение выполнено: бюджетов версии 1 по юридическому лицу: {total} "
                "(помесячно за 2025 и 2026 годы), синтетические записи журнала импортов обеспечены."
            ))
        else:
            self.stdout.write(self.style.WARNING("Не найдены демо-пользователи/статьи для дозаполнения бюджетов."))

    def _synthetic_imports(self, user):
        """Синтетические (демонстрационные) записи журнала импортов: успешные и с ошибками.

        Помечены именами файлов synthetic_*; создаются идемпотентно по контрольной сумме.
        """
        account = BankAccount.objects.filter(account_number="40702810400000000001").first()
        if account is None:
            account = BankAccount.objects.order_by("id").first()
        if account is None:
            return
        specs = [
            # file_name, формат, статус, всего, импортировано, дубликатов, ошибок, ошибки, дата загрузки
            ("synthetic_statement_2026-10.html", "HTML", StatementImport.Status.IMPORTED, 49, 49, 0, 0, [], date(2026, 10, 5)),
            ("synthetic_statement_2026-11.xml", "XML", StatementImport.Status.IMPORTED, 51, 48, 3, 0, [], date(2026, 11, 4)),
            ("synthetic_statement_2026-12.csv", "CSV", StatementImport.Status.PARTIAL, 52, 50, 1, 1,
             [{"row": 27, "message": "Некорректная дата операции (синтетическая запись)"}], date(2026, 12, 3)),
            ("synthetic_statement_broken.xlsx", "XLSX", StatementImport.Status.FAILED, 10, 0, 0, 10,
             [{"row": 2, "message": "Отсутствует обязательное поле «Сумма» (синтетическая запись)"},
              {"row": 3, "message": "Некорректная дата операции (синтетическая запись)"},
              {"row": 4, "message": "Не указан идентификатор операции (синтетическая запись)"}], date(2026, 12, 10)),
        ]
        for file_name, file_format, status_value, total, imported, duplicates, errors_count, errors_list, uploaded_on in specs:
            checksum = hashlib.sha256(f"synthetic-import:{file_name}".encode()).hexdigest()
            if StatementImport.objects.filter(checksum=checksum, file_name=file_name).exists():
                continue
            record = StatementImport.objects.create(
                bank_account=account, file_name=file_name, file_format=file_format, checksum=checksum,
                status=status_value, records_total=total, records_imported=imported,
                records_duplicates=duplicates, records_errors=errors_count, errors=errors_list,
                uploaded_by=user, storage_key=f"imports/synthetic/{file_name}",
                finished_at=timezone.now(),
            )
            # auto_now_add нельзя задать при создании — досылаем дату загрузки синтетической записи отдельно.
            StatementImport.objects.filter(pk=record.pk).update(
                uploaded_at=timezone.make_aware(datetime(uploaded_on.year, uploaded_on.month, uploaded_on.day, 10, 0))
            )

    def _historical_operations(self):
        """Операции за 2025 год и месяцы 2026 года до последних трёх месяцев (их создаёт _operations).

        Идемпотентно по месяцам: месяц с уже существующими seed-операциями пропускается.
        Входящие остатки задаются на 31.12.2024, исходящие снимки каждого месяца пересчитываются
        от них по всем операциям — так остатки непрерывны на всём отрезке 2025–2026.
        """
        from django.db.models import Case, F, Sum, Value, When

        today = date.today()
        first_existing_month = add_months(first_day_of_month(today), -2)
        legal = LegalEntity.objects.filter(is_active=True).order_by("id").first()
        cfo = User.objects.filter(username="cfo").first()
        if legal is None or cfo is None:
            return
        categories = {c.code: c for c in FinancialCategory.objects.all()}
        counterparties = {c.inn: c for c in Counterparty.objects.all() if c.inn}
        accounts_by_number = {
            a.account_number: a for a in BankAccount.objects.filter(legal_entity=legal)
        }
        try:
            main_rub = accounts_by_number["40702810400000000001"]
            extra_rub = accounts_by_number["40702810500000000002"]
            usd_account = accounts_by_number["40702840600000000003"]
            eur_account = accounts_by_number["40702840700000000004"]
            buyers = [counterparties[k] for k in ("7712345011", "7712345022", "7712345033")]
        except KeyError:
            return
        all_accounts = [main_rub, extra_rub, usd_account, eur_account]
        opening_map = {
            main_rub: Decimal("2000000"), extra_rub: Decimal("350000"),
            usd_account: Decimal("45000"), eur_account: Decimal("28000"),
        }
        opening_date = date(2024, 12, 31)
        for account, amount in opening_map.items():
            AccountBalanceSnapshot.objects.get_or_create(
                bank_account=account, source_system="BANK", balance_type="OPENING",
                balance_date=opening_date, currency_id=account.currency_id,
                defaults={"balance_amount": amount},
            )

        def balance_at(account, on_date):
            net = FinancialTransaction.objects.filter(
                bank_account=account, status=FinancialTransaction.Status.ACTIVE,
                operation_date__lte=on_date,
            ).aggregate(value=Sum(Case(
                When(direction=FinancialTransaction.Direction.INCOME, then=F("amount")),
                When(direction=FinancialTransaction.Direction.EXPENSE, then=-F("amount")),
                default=Value(Decimal("0")),
            )))["value"] or Decimal("0")
            return opening_map[account] + net

        def closing_snapshot(account, on_date):
            AccountBalanceSnapshot.objects.update_or_create(
                bank_account=account, source_system="BANK", balance_type="CLOSING",
                balance_date=on_date, currency_id=account.currency_id,
                defaults={"balance_amount": balance_at(account, on_date)},
            )

        counter = TransactionSource.objects.filter(external_id__startswith="seed-").count()
        rng = random.Random(4242)

        def create_tx(account, cp, op_date, amount, direction, purpose, allocations, origin="BANK"):
            nonlocal counter
            counter += 1
            tx = FinancialTransaction.objects.create(
                legal_entity=legal, bank_account=account, counterparty=cp, currency_id=account.currency_id,
                operation_date=op_date, amount=Decimal(str(amount)).quantize(Decimal("0.01")),
                direction=direction, purpose=purpose,
                counterparty_name=cp.name if cp else "", counterparty_inn=cp.inn if cp else "",
                origin=origin, created_by=cfo, creation_comment="Первичное наполнение seed_demo (история 2025–2026)",
            )
            TransactionSource.objects.create(
                transaction=tx, source_system=origin, external_object_type="SeedTransaction",
                external_id=f"seed-{counter:04d}", source_reference=purpose,
            )
            ensure_valuation(tx)
            if allocations:
                apply_allocations(
                    tx,
                    [{"category_id": categories[code].pk, "amount": str(Decimal(str(amount)) * Decimal(str(share)))} for code, share in allocations],
                    user=cfo, reason="Первичное наполнение: распределение по статьям", method="MANUAL",
                )
            return tx

        month_start = date(2025, 1, 1)
        while month_start < first_existing_month:
            next_month = add_months(month_start, 1)
            month_number = (month_start.year - 2025) * 12 + month_start.month
            month_exists = FinancialTransaction.objects.filter(
                operation_date__gte=month_start, operation_date__lt=next_month,
                sources__external_id__startswith="seed-",
            ).exists()
            if not month_exists:
                days_in_month = (next_month - month_start).days
                max_day = days_in_month
                income_templates = [
                    ("квас", "INC-KVAS"), ("квас", "INC-KVAS"), ("безалкогольные напитки", "INC-DRINKS"),
                    ("солод", "INC-MALT"), ("напитки", "INC-DRINKS"),
                ]
                for i in range(20):
                    word, code = income_templates[i % len(income_templates)]
                    cp = buyers[i % len(buyers)]
                    day = rng.randint(1, max_day)
                    create_tx(
                        main_rub, cp, month_start.replace(day=day),
                        rng.randint(40000, 420000), "INCOME",
                        f"Оплата по счету {100 + month_number * 20 + i} за {word}",
                        [(code, "1")],
                    )
                expense_templates = [
                    ("7702234011", "Поставка сырья для производства кваса", [("EXP-RAW", "1")]),
                    ("7702234022", "Оплата поставки упаковка: бутылки и этикетки", [("EXP-PACK", "1")]),
                    ("7702234033", "Оплата за электроэнергию за месяц", [("EXP-ENERGY", "1")]),
                    ("7702234044", "Транспортные услуги по доставке напитков", [("EXP-TRANSPORT", "1")]),
                    ("7702234055", "Рекламная кампания напитков", [("EXP-ADS", "1")]),
                    ("7702234066", "Техническое обслуживание оборудования", [("EXP-SERVICES", "1")]),
                    ("7702234077", "Перечисление: налог на прибыль за период", [("EXP-TAX", "1")]),
                ]
                for i in range(25):
                    inn, purpose, alloc = expense_templates[i % len(expense_templates)]
                    cp = counterparties[inn]
                    day = rng.randint(1, max_day)
                    amount = rng.randint(15000, 210000)
                    if i % len(expense_templates) == 0 and i >= len(expense_templates):
                        create_tx(
                            main_rub, cp, month_start.replace(day=day), amount, "EXPENSE",
                            "Комплексная поставка по договору: сырьё, упаковка и доставка",
                            [("EXP-RAW", "0.6"), ("EXP-PACK", "0.25"), ("EXP-TRANSPORT", "0.15")],
                        )
                    else:
                        create_tx(main_rub, cp, month_start.replace(day=day), amount, "EXPENSE", purpose, alloc)
                create_tx(main_rub, None, month_start.replace(day=min(25, max_day)), rng.randint(700000, 950000),
                          "EXPENSE", "Перечисление: заработная плата за месяц", [("EXP-PAYROLL", "1")])
                create_tx(main_rub, counterparties["7702234066"], month_start.replace(day=min(12, max_day)), rng.randint(30000, 90000),
                          "EXPENSE", "Аренда и обслуживание офиса", [("EXP-ADMIN", "1")])
                create_tx(usd_account, counterparties["7702234066"], month_start.replace(day=min(8, max_day)),
                          rng.randint(3000, 9000), "EXPENSE", "Оплата оборудования (USD)", [("EXP-SERVICES", "1")])
                create_tx(eur_account, counterparties["7702234022"], month_start.replace(day=min(18, max_day)),
                          rng.randint(2000, 7000), "EXPENSE", "Импорт упаковки (EUR)", [("EXP-PACK", "1")])
                # Валютные поступления (экспорт): без них валютные счета за два года ушли бы в минус.
                for fx_account, word, code, lo, hi in [
                    (usd_account, "квас", "INC-KVAS", 10000, 15000),
                    (eur_account, "напитки", "INC-DRINKS", 9000, 13000),
                ]:
                    for k in range(1):
                        create_tx(
                            fx_account, buyers[(month_number + k) % len(buyers)],
                            month_start.replace(day=rng.randint(1, max_day)),
                            rng.randint(lo, hi), "INCOME",
                            f"Оплата по счету {300 + month_number * 20 + k} за {word} (экспорт)",
                            [(code, "1")],
                        )
                transfer_amount = Decimal(rng.randint(120000, 250000))
                out_tx = create_tx(main_rub, None, month_start.replace(day=min(15, max_day)), transfer_amount,
                                   "EXPENSE", "Перевод на собственный счёт", [])
                in_tx = create_tx(extra_rub, None, month_start.replace(day=min(15, max_day)), transfer_amount,
                                  "INCOME", "Поступление с собственного счёта", [])
                FinancialTransaction.objects.filter(pk__in=[out_tx.pk, in_tx.pk]).update(is_internal_transfer=True)
                InternalTransferPair.objects.create(outgoing_transaction=out_tx, incoming_transaction=in_tx, matching_status="MANUAL", matched_by=cfo)
            month_end = next_month - timedelta(days=1)
            for account in all_accounts:
                closing_snapshot(account, month_end)
            month_start = next_month

        # Входящий снимок сегмента последних месяцев заменён историей выше — убираем устаревший дубль.
        AccountBalanceSnapshot.objects.filter(
            balance_type="OPENING", balance_date=first_existing_month - timedelta(days=1),
        ).delete()
        # Исходящие снимки последних месяцев пересчитываем от исторического открытия (непрерывность остатков).
        month_start = first_existing_month
        while month_start <= first_day_of_month(today):
            next_month = add_months(month_start, 1)
            month_end = today if month_start == first_day_of_month(today) else next_month - timedelta(days=1)
            for account in all_accounts:
                closing_snapshot(account, month_end)
            month_start = next_month

    def _diversify_seed_sources(self):
        """Разные источники seed-операций: выписка банка, 1С и ручной ввод (детерминированно, идемпотентно).

        Внутренние переводы не трогаем — у них источник остаётся банковским.
        """
        txs = (
            FinancialTransaction.objects.filter(
                sources__external_object_type="SeedTransaction",
                sources__external_id__startswith="seed-",
            )
            .distinct().order_by("operation_date", "id")
        )
        to_update = []
        for idx, tx in enumerate(txs, start=1):
            if tx.is_internal_transfer:
                continue
            origin = "MANUAL" if idx % 9 == 0 else ("ONEC" if idx % 4 == 0 else "BANK")
            if tx.origin != origin:
                tx.origin = origin
                to_update.append(tx)
            TransactionSource.objects.filter(
                transaction=tx, external_object_type="SeedTransaction",
            ).update(source_system=origin)
        if to_update:
            FinancialTransaction.objects.bulk_update(to_update, ["origin"])

    def _operations(self, legal, categories, counterparties, cfo):
        bundle_accounts = None  # счета получены ниже из БД по номерам
        legal_obj = legal["legal"]
        # Счета из БД (созданы в _legal_and_accounts)
        accounts = {a.currency_id + ":" + a.account_number: a for a in BankAccount.objects.filter(legal_entity=legal_obj)}
        main_rub = accounts[[k for k in accounts if k.startswith("RUB:407028104")][0]]
        extra_rub = accounts[[k for k in accounts if k.startswith("RUB:407028105")][0]]
        usd_account = accounts[[k for k in accounts if k.startswith("USD:")][0]]
        eur_account = accounts[[k for k in accounts if k.startswith("EUR:")][0]]

        today = date.today()
        first_month = add_months(first_day_of_month(today), -2)
        # Входящий остаток основного счёта за день до первого месяца
        AccountBalanceSnapshot.objects.get_or_create(
            bank_account=main_rub, source_system="BANK", balance_type="OPENING",
            balance_date=first_month - timedelta(days=1), currency_id="RUB",
            defaults={"balance_amount": Decimal("2000000")},
        )
        for account, amount in [(extra_rub, Decimal("350000")), (usd_account, Decimal("45000")), (eur_account, Decimal("28000"))]:
            AccountBalanceSnapshot.objects.get_or_create(
                bank_account=account, source_system="BANK", balance_type="OPENING",
                balance_date=first_month - timedelta(days=1), currency_id=account.currency_id,
                defaults={"balance_amount": amount},
            )

        buyers = [counterparties[k] for k in ("7712345011", "7712345022", "7712345033")]
        rng = random.Random(42)
        counter = 0

        def create_tx(account, cp, op_date, amount, direction, purpose, allocations, origin="BANK"):
            nonlocal counter
            counter += 1
            tx = FinancialTransaction.objects.create(
                legal_entity=legal_obj, bank_account=account, counterparty=cp, currency_id=account.currency_id,
                operation_date=op_date, amount=Decimal(str(amount)).quantize(Decimal("0.01")),
                direction=direction, purpose=purpose,
                counterparty_name=cp.name if cp else "", counterparty_inn=cp.inn if cp else "",
                origin=origin, created_by=cfo, creation_comment="Первичное наполнение seed_demo",
            )
            TransactionSource.objects.create(
                transaction=tx, source_system=origin, external_object_type="SeedTransaction",
                external_id=f"seed-{counter:04d}", source_reference=purpose,
            )
            ensure_valuation(tx)
            if allocations:
                apply_allocations(
                    tx,
                    [{"category_id": categories[code].pk, "amount": str(Decimal(str(amount)) * Decimal(str(share)))} for code, share in allocations],
                    user=cfo, reason="Первичное наполнение: распределение по статьям", method="MANUAL",
                )
            return tx

        for month_offset in range(3):
            month_start = add_months(first_month, month_offset)
            days_in_month = (add_months(month_start, 1) - month_start).days
            capped_today = today if (month_start.year == today.year and month_start.month == today.month) else None
            max_day = capped_today.day if capped_today else days_in_month

            # Поступления: ~20 в месяц
            income_templates = [
                ("квас", "INC-KVAS"), ("квас", "INC-KVAS"), ("безалкогольные напитки", "INC-DRINKS"),
                ("солод", "INC-MALT"), ("напитки", "INC-DRINKS"),
            ]
            for i in range(20):
                word, code = income_templates[i % len(income_templates)]
                cp = buyers[i % len(buyers)]
                day = rng.randint(1, max_day)
                create_tx(
                    main_rub, cp, month_start.replace(day=day),
                    rng.randint(40000, 420000), "INCOME",
                    f"Оплата по счету {100 + month_offset * 20 + i} за {word}",
                    [(code, "1")],
                )
            # Расходы: ~25 в месяц
            expense_templates = [
                ("7702234011", "Поставка сырья для производства кваса", [("EXP-RAW", "1")]),
                ("7702234022", "Оплата поставки упаковка: бутылки и этикетки", [("EXP-PACK", "1")]),
                ("7702234033", "Оплата за электроэнергию за месяц", [("EXP-ENERGY", "1")]),
                ("7702234044", "Транспортные услуги по доставке напитков", [("EXP-TRANSPORT", "1")]),
                ("7702234055", "Рекламная кампания напитков", [("EXP-ADS", "1")]),
                ("7702234066", "Техническое обслуживание оборудования", [("EXP-SERVICES", "1")]),
                ("7702234077", "Перечисление: налог на прибыль за период", [("EXP-TAX", "1")]),
            ]
            for i in range(25):
                inn, purpose, alloc = expense_templates[i % len(expense_templates)]
                cp = counterparties[inn]
                day = rng.randint(1, max_day)
                amount = rng.randint(15000, 210000)
                if i % len(expense_templates) == 0 and i >= len(expense_templates):
                    # Смешанный платёж поставщику сырья: сырьё + упаковка + транспорт (вариант Б).
                    create_tx(
                        main_rub, cp, month_start.replace(day=day), amount, "EXPENSE",
                        "Комплексная поставка по договору: сырьё, упаковка и доставка",
                        [("EXP-RAW", "0.6"), ("EXP-PACK", "0.25"), ("EXP-TRANSPORT", "0.15")],
                    )
                else:
                    create_tx(main_rub, cp, month_start.replace(day=day), amount, "EXPENSE", purpose, alloc)
            # Заработная плата и административные расходы
            salary_day = min(25, max_day)
            create_tx(main_rub, None, month_start.replace(day=salary_day), rng.randint(700000, 950000),
                      "EXPENSE", "Перечисление: заработная плата за месяц", [("EXP-PAYROLL", "1")])
            create_tx(main_rub, counterparties["7702234066"], month_start.replace(day=min(12, max_day)), rng.randint(30000, 90000),
                      "EXPENSE", "Аренда и обслуживание офиса", [("EXP-ADMIN", "1")])
            # Валютные расходы
            create_tx(usd_account, counterparties["7702234066"], month_start.replace(day=min(8, max_day)),
                      rng.randint(3000, 9000), "EXPENSE", "Оплата оборудования (USD)", [("EXP-SERVICES", "1")])
            create_tx(eur_account, counterparties["7702234022"], month_start.replace(day=min(18, max_day)),
                      rng.randint(2000, 7000), "EXPENSE", "Импорт упаковки (EUR)", [("EXP-PACK", "1")])
            # Внутренний перевод RUB основной -> дополнительный
            transfer_day = min(15, max_day)
            transfer_amount = Decimal(rng.randint(120000, 250000))
            out_tx = create_tx(main_rub, None, month_start.replace(day=transfer_day), transfer_amount,
                               "EXPENSE", "Перевод на собственный счёт", [])
            in_tx = create_tx(extra_rub, None, month_start.replace(day=transfer_day), transfer_amount,
                              "INCOME", "Поступление с собственного счёта", [])
            FinancialTransaction.objects.filter(pk__in=[out_tx.pk, in_tx.pk]).update(is_internal_transfer=True)
            InternalTransferPair.objects.create(outgoing_transaction=out_tx, incoming_transaction=in_tx, matching_status="MANUAL", matched_by=cfo)
            # Исходящие остатки месяца по основному счёту (банковский снимок = расчётный на конец месяца)
            month_end = month_start.replace(day=max_day)
            for account in (main_rub, extra_rub, usd_account, eur_account):
                balance = calculated_balance(account, on_date=month_end)
                AccountBalanceSnapshot.objects.get_or_create(
                    bank_account=account, source_system="BANK", balance_type="CLOSING",
                    balance_date=month_end, currency_id=account.currency_id,
                    defaults={"balance_amount": balance},
                )
        return counter
