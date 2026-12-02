from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import (
    SupplierQuotationViewSet, PurchaseRFQViewSet,
    PublicSupplierQuoteRequestViewSet, PurchaseOrderViewSet, PriceBoardViewSet,
    LogisticsDealViewSet, LogisticsShipmentViewSet,
    LogisticsClearanceViewSet, ClearanceItemTypeViewSet, AccrualSnapshotViewSet,
    LogisticsPaymentViewSet, PurchaseInvoiceViewSet,
    SupplierPaymentViewSet,
    LandedCostReportViewSet, LocalShipmentViewSet,
    PurchaseSettingsViewSet, GoodsReceiptViewSet, GoodsReturnViewSet,
    ImportJourneyViewSet,
)

router = DefaultRouter()
router.register(r'supplier-quotations', SupplierQuotationViewSet, basename='supplier-quotations')
router.register(r'purchase-rfqs', PurchaseRFQViewSet, basename='purchase-rfqs')
router.register(
    r'public-supplier-quote-requests', PublicSupplierQuoteRequestViewSet,
    basename='public-supplier-quote-requests',
)
router.register(r'purchase-orders', PurchaseOrderViewSet, basename='purchase-orders')
router.register(r'price-boards', PriceBoardViewSet, basename='price-boards')
router.register(r'deals', LogisticsDealViewSet)
router.register(r'shipments', LogisticsShipmentViewSet)
router.register(r'clearances', LogisticsClearanceViewSet)
router.register(r'clearance-item-types', ClearanceItemTypeViewSet, basename='clearance-item-types')
router.register(r'accrual-snapshots', AccrualSnapshotViewSet, basename='accrual-snapshots')
router.register(r'payments', LogisticsPaymentViewSet)
router.register(r'purchase-invoices', PurchaseInvoiceViewSet, basename='purchase-invoices')
router.register(r'supplier-payments', SupplierPaymentViewSet, basename='supplier-payments')
router.register(r'local-shipments', LocalShipmentViewSet, basename='local-shipments')
router.register(r'import-journey', ImportJourneyViewSet, basename='import-journey')
router.register(r'reports/landed-cost', LandedCostReportViewSet, basename='landed-cost-report')
router.register(r'purchase-settings', PurchaseSettingsViewSet, basename='purchase-settings')
router.register(r'goods-receipts', GoodsReceiptViewSet, basename='goods-receipts')
router.register(r'goods-returns', GoodsReturnViewSet, basename='goods-returns')

urlpatterns = [
    path('', include(router.urls)),
]
