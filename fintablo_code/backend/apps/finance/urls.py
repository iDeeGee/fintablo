from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import (
    BankAccountViewSet,
    BudgetViewSet,
    ByCategoryReportView,
    CashflowReportView,
    CategoryViewSet,
    ClassificationRuleViewSet,
    CounterpartyViewSet,
    CurrencyViewSet,
    DashboardView,
    ExchangeRateViewSet,
    ExportReportView,
    PlanFactReportView,
    StatementImportCreateView,
    StatementImportViewSet,
    StatementPreviewView,
    TransactionViewSet,
)

router = DefaultRouter()
router.register("bank-accounts", BankAccountViewSet, basename="bank-accounts")
router.register("counterparties", CounterpartyViewSet, basename="counterparties")
router.register("categories", CategoryViewSet, basename="categories")
router.register("classification-rules", ClassificationRuleViewSet, basename="classification-rules")
router.register("exchange-rates", ExchangeRateViewSet, basename="exchange-rates")
router.register("currencies", CurrencyViewSet, basename="currencies")
router.register("transactions", TransactionViewSet, basename="transactions")
router.register("statements/imports", StatementImportViewSet, basename="statement-imports")
router.register("budgets", BudgetViewSet, basename="budgets")

urlpatterns = [
    path("statements/preview/", StatementPreviewView.as_view(), name="statement-preview"),
    path("statements/import/", StatementImportCreateView.as_view(), name="statement-import"),
    path("dashboard/", DashboardView.as_view(), name="dashboard"),
    path("reports/cashflow/", CashflowReportView.as_view(), name="report-cashflow"),
    path("reports/by-category/", ByCategoryReportView.as_view(), name="report-by-category"),
    path("reports/plan-fact/", PlanFactReportView.as_view(), name="report-plan-fact"),
    path("reports/export/", ExportReportView.as_view(), name="report-export"),
] + router.urls
