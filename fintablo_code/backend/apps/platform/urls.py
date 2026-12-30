from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import (
    AuditLogViewSet,
    BackupViewSet,
    IntegrationConnectionViewSet,
    IntegrationSyncRunViewSet,
    OneCBalancesView,
    OneCCategoriesView,
    OneCCounterpartiesView,
    OneCExportTransactionsView,
    OneCTransactionsView,
    SystemSettingsView,
)

router = DefaultRouter()
router.register("integrations/connections", IntegrationConnectionViewSet, basename="integration-connections")
router.register("integrations/runs", IntegrationSyncRunViewSet, basename="integration-runs")
router.register("system/backups", BackupViewSet, basename="system-backups")
router.register("audit", AuditLogViewSet, basename="audit")

urlpatterns = [
    path("integrations/1c/counterparties/", OneCCounterpartiesView.as_view(), name="onec-counterparties"),
    path("integrations/1c/transactions/", OneCTransactionsView.as_view(), name="onec-transactions"),
    path("integrations/1c/balances/", OneCBalancesView.as_view(), name="onec-balances"),
    path("integrations/1c/categories/", OneCCategoriesView.as_view(), name="onec-categories"),
    path("integrations/1c/export/transactions/", OneCExportTransactionsView.as_view(), name="onec-export"),
    path("system/settings/", SystemSettingsView.as_view(), name="system-settings"),
] + router.urls
