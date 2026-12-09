import datetime
import logging
from decimal import Decimal

from rest_framework import viewsets, status
from rest_framework.response import Response
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction, IntegrityError
from django.db.models import (
    Count, DecimalField, F, IntegerField, OuterRef, Prefetch, Q, Subquery, Sum,
    Value,
)
from django.db.models.functions import Coalesce
from django.utils.dateparse import parse_date
from logistics.models import (
    SupplierQuotation,
    PurchaseOrder,
    LogisticsDeal, LogisticsDealItem, LogisticsShipment,
    LogisticsClearance, LogisticsShipmentDeal,
    LogisticsPayment, LogisticsClearancePayment,
    PurchaseInvoice, PurchaseInvoiceItem, PurchaseInvoiceFee, PurchaseInvoicePayment,
    LocalShipment, LocalShipmentPayment,
)
from sales.models import SupplierPayment
from logistics.serializers import (
    SupplierQuotationSerializer,
    PurchaseOrderSerializer,
    LogisticsDealSerializer, LogisticsDealListSerializer, LogisticsDealItemSerializer,
    LogisticsShipmentSerializer, LogisticsShipmentListSerializer, LogisticsClearanceSerializer,
    LogisticsPaymentSerializer,
    LogisticsClearancePaymentSerializer,
    PurchaseInvoiceSerializer, PurchaseInvoiceListSerializer,
    LocalShipmentSerializer, LocalShipmentPaymentSerializer, SupplierPaymentSerializer,
    PurchaseSettingsSerializer,
    GoodsReceiptSerializer,
    GoodsReceiptListSerializer,
)
from accounting.models import Account, TaxRate
from inventory.models import StockMovement
from partners.models import Partner
from tenants.models import Tenant, Currency
from accounting.models import JournalHeader, JournalLine, CashBoxLedgerAccount
from accounting import api as accounting_api
from accounting.services import resolve_cash_account
from accounting.services import (
    annotate_partner_posted_balance,
    create_audit_log,
    get_exchange_rate,
    post_journal,
    unpost_document,
    validate_fiscal_period,
    next_document_number,
)
from logistics.accruals import (
    AccrualSkipped, post_clearance_accrual, post_freight_accrual,
    post_local_shipment_accrual,
)
from core.activity import (
    build_activity_changes,
    build_line_changes,
    describe_activity_changes,
    log_activity,
    log_view,
    snapshot_document_lines,
    snapshot_fields,
)
from core.pagination import EnforcedPageNumberPagination
from core.api_defaults import PagePartnerBalanceMixin, POSTED_DOC_WARNING
from core.access import require_perm, requires_perm
from core.user_roles import user_can_unpost_logistics_deal_payment
from core.tenant_utils import get_tenant
from core.mixins import BaseTenantViewSet
from core.plans import enforce_limits
from core.posted_text import PostedTextEditMixin
from logistics.landed_cost import (
    import_invoices_from_clearance,
    preview_landed_import,
    recalculate_landed_for_shipment,
    redistribute_shipment_deal_allocations,
    clearance_cost_line_dicts,
    build_import_trace,
)
from logistics.import_journey import build_import_journey_summary
from logistics.domain.shipment_builder import create_shipment_from_deals
from logistics.domain.stages import derive_stage
from logistics.services import (
    annotate_purchase_invoice_payment_summary,
    convert_local_quotation_to_invoice,
    convert_local_quotation_to_order,
    convert_purchase_order_to_invoice,
)

logger = logging.getLogger("logistics.views")



def _split_origin_note(payment) -> str:
    """ذيل سجلّ النشاط لسند «الزيادة»: الدفعة التي فُصل منها — إلغاؤه أو حذفه لا يعيد
    المبلغ إليها (الواجهة تنبّه بالمثل من `split_origin`)."""
    if not payment.split_from_kind:
        return ''
    from logistics.domain.party_accruals import voucher_split_origins

    origin = voucher_split_origins(payment.tenant_id, [payment.pk]).get(payment.pk)
    if origin is None:
        return ''
    source = f"دفعة #{origin['payment_id']} على " if origin['payment_id'] else ''
    return f" — سند زيادة فُصل من {source}{origin['label']}؛ لم يعُد إليها"


class SupplierPaymentViewSet(PostedTextEditMixin, BaseTenantViewSet):
    # P0-5: ترقيم إلزامي — الشاشة الرئيسية أحدث 200، والمفلتر بمورد بسقف صريح.
    pagination_class = EnforcedPageNumberPagination
    serializer_class = SupplierPaymentSerializer
    # المرحَّل: ملاحظته وحدها تُعدَّل (`core.posted_text`) — كان التعديل بلا حارسٍ يغيّر مبلغه
    # وقيدُه كما هو. وصف قيده لا يحمل الملاحظة.
    posted_text_entity_type = 'supplier_payment'
    posted_text_perm = 'purchase.payment.create'

    def get_queryset(self):
        qs = SupplierPayment.objects.all().select_related(
            'partner', 'purchase_invoice', 'currency', 'cash_or_bank_account', 'journal',
        ).prefetch_related(
            'allocations__invoice', 'logistics_allocations__clearance__shipment__deals__partner',
            'logistics_allocations__shipment__deals__partner',
            'logistics_allocations__local_shipment__shipment__deals__partner',
            'logistics_allocations__local_shipment__clearance__shipment__deals__partner',
            'refunds__refund',
        ).order_by('-created_at', '-id')
        tenant = get_tenant(self.request)
        if not tenant:
            return qs.none()
        qs = qs.filter(tenant=tenant)
        # بطاقة المورد تجلب سنداته وحدها (لا كل سندات الشركة).
        partner_id = self.request.query_params.get('partner')
        if partner_id:
            try:
                qs = qs.filter(partner_id=int(partner_id))
            except (TypeError, ValueError):
                pass
        return qs

    def perform_create(self, serializer):
        require_perm(self.request, 'purchase.payment.create')
        tenant = get_tenant(self.request)
        # T-AUTOPOST: القرار قبل الحفظ — رفض الراية الصريحة بلا صلاحية لا يترك سنداً.
        from core.payments import describe_auto_post_failure, should_auto_post_payment
        auto_post = should_auto_post_payment(
            tenant, self.request, post_perm="purchase.payment.post")
        payment = serializer.save(tenant=tenant)
        from logistics.services import _resolve_ap_account
        try:
            _resolve_ap_account(payment.partner)
        except Exception as e:
            payment.delete()
            from rest_framework.exceptions import ValidationError as DRFValidationError
            raise DRFValidationError(str(e))
        log_activity(
            action='payment', entity_type='supplier_payment', entity_id=payment.id,
            entity_label=f'#{payment.id}', description='سند صرف مورد',
            partner_ids=[payment.partner_id], request=self.request,
        )
        # T-AUTOPOST: سند الصرف يُرحَّل فور الحفظ (لا مسودة) ما لم يُطلب خلاف ذلك —
        # نفس مصدر القرار المشترك مع سند القبض (core.payments).
        if auto_post:
            try:
                from sales.services import post_supplier_payment
                post_supplier_payment(payment, user=self.request.user)
                log_activity(
                    action='post', entity_type='supplier_payment', entity_id=payment.id,
                    entity_label=f'#{payment.id}', description='ترحيل سند صرف مورد',
                    partner_ids=[payment.partner_id], request=self.request,
                )
            except Exception as e:  # noqa: BLE001
                # الفشل لا يُضيع السند — يبقى مسودة وتُعاد الرسالة مع الاستجابة.
                # CHQ-4: مرآة سند القبض — traceback في اللوغ ورسالة مفهومة للمستخدم.
                logger.exception("Auto-post supplier payment %s failed", payment.id)
                payment._auto_post_error = describe_auto_post_failure(
                    e, document_label="سند الصرف")

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        instance = serializer.instance
        headers = self.get_success_headers(serializer.data)
        # T-AUTOPOST: نُعيد الحالة بعد الترحيل التلقائي (is_posted/journal).
        data = SupplierPaymentSerializer(instance).data
        if getattr(instance, '_auto_post_error', None):
            data['auto_post_error'] = instance._auto_post_error
        return Response(data, status=status.HTTP_201_CREATED, headers=headers)

    def perform_update(self, serializer):
        require_perm(self.request, 'purchase.payment.create')
        payment = serializer.save()
        log_activity(
            action='update', entity_type='supplier_payment', entity_id=payment.id,
            entity_label=f'#{payment.id}', description='تعديل سند صرف مورد',
            partner_ids=[payment.partner_id], request=self.request,
        )

    def destroy(self, request, *args, **kwargs):
        require_perm(request, 'purchase.payment.create')
        payment = self.get_object()
        payment_id, partner_id = payment.id, payment.partner_id
        # T-ARINT (مرآة المورد): حذف سند مرحّل كان يترك قيوده (مدين ذمم المورد)
        # يتيمة وفواتيره «مدفوعة» بلا صرف. الحذف الآن يتراجع عن الترحيل أولاً —
        # نفس عقد نظيره في sales/views.py (CustomerPayment.destroy).
        if payment.is_posted:
            require_perm(request, 'purchase.payment.unpost')
            try:
                from sales.services import unpost_supplier_payment
                unpost_supplier_payment(payment, user=request.user)
            except DjangoValidationError as e:
                return Response(
                    {'error': '؛ '.join(e.messages)},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        origin_note = _split_origin_note(payment)
        response = super().destroy(request, *args, **kwargs)
        log_activity(
            action='delete', entity_type='supplier_payment', entity_id=payment_id,
            entity_label=f'#{payment_id}', description='حذف سند صرف مورد' + origin_note,
            partner_ids=[partner_id], request=request,
        )
        return response

    @action(detail=False, methods=['get'], url_path='suggest-fifo-allocations')
    def suggest_fifo_allocations(self, request):
        """T-PSIMPL: اقتراح توزيع مبلغٍ على فواتير مورّد — مرآة نظيرتها في البيع.

        اقتراحٌ لا تنفيذ: يعيد الصفوف ليعرضها المستخدم ويعدّلها قبل `allocate/`.
        """
        from logistics.services import suggest_supplier_fifo_allocations

        tenant = get_tenant(request)
        if not tenant:
            return Response(
                {'error': 'الشركة غير محددة.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            partner_id = int(request.query_params.get('partner'))
        except (TypeError, ValueError):
            return Response(
                {'error': 'المورد مطلوب.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            amount = Decimal(str(request.query_params.get('amount') or '0'))
        except Exception:
            return Response(
                {'error': 'مبلغ غير صالح.'}, status=status.HTTP_400_BAD_REQUEST)
        return Response({
            'allocations': suggest_supplier_fifo_allocations(
                tenant_id=tenant.TenantID, partner_id=partner_id, amount=amount,
            ),
        })

    @action(detail=True, methods=['post'], url_path='allocate')
    @requires_perm('purchase.payment.create')
    def allocate(self, request, pk=None):
        """T-ONACC: توزيع سند صرف على فواتير شراء — يعمل قبل الترحيل وبعده.

        بعد الترحيل التوزيع ربط فقط (لا قيد جديد): ذمم المورد دُينت وقت الترحيل.
        """
        payment = self.get_object()
        try:
            from sales.services import allocate_supplier_payment
            allocate_supplier_payment(
                payment, request.data.get('allocations') or [], user=request.user,
            )
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        payment.refresh_from_db()
        log_activity(
            action='update', entity_type='supplier_payment', entity_id=payment.id,
            entity_label=f'#{payment.id}', description='توزيع سند صرف على الفواتير',
            partner_ids=[payment.partner_id], request=request,
        )
        return Response(SupplierPaymentSerializer(payment).data)

    @action(detail=True, methods=['post'], url_path='deallocate')
    @requires_perm('purchase.payment.create')
    def deallocate(self, request, pk=None):
        """A1-3: فكّ توزيعٍ واحد عن فاتورة الشراء — مرآة نظيره في سند القبض.

        السند مُنطاق بالشركة (`get_object`) والتوزيع مُنطاق بالسند ⇒ 404 لغيرهما.
        """
        payment = self.get_object()
        try:
            allocation_id = int(request.data.get('allocation'))
        except (TypeError, ValueError):
            allocation_id = None
        allocation = (
            payment.allocations.filter(pk=allocation_id).first() if allocation_id else None
        )
        if allocation is None:
            raise NotFound('التوزيع غير موجود على هذا السند.')
        try:
            from sales.services import deallocate_supplier_payment
            deallocate_supplier_payment(allocation, user=request.user)
        except DjangoValidationError as e:
            return Response(
                {'error': '؛ '.join(e.messages)}, status=status.HTTP_400_BAD_REQUEST)
        payment.refresh_from_db()
        log_activity(
            action='update', entity_type='supplier_payment', entity_id=payment.id,
            entity_label=f'#{payment.id}', description='فكّ توزيع سند صرف عن فاتورة',
            partner_ids=[payment.partner_id], request=request,
        )
        return Response(SupplierPaymentSerializer(payment).data)

    @action(detail=False, methods=['get'], url_path='logistics-accruals')
    def logistics_accruals(self, request):
        """مستحقّات الطرف اللوجستية المرحّلة غير المسدّدة (FIFO بتاريخ الاستحقاق) —
        التخليصات للمخلّص، استحقاق الشحن لوكيل الشحن، الإرساليات للناقل."""
        from logistics.domain.party_accruals import party_open_accruals

        tenant = get_tenant(request)
        if not tenant:
            return Response({'error': 'الشركة غير محددة.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            partner_id = int(request.query_params.get('partner'))
        except (TypeError, ValueError):
            return Response({'error': 'الطرف مطلوب.'}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'accruals': party_open_accruals(tenant.TenantID, partner_id)})

    @action(detail=False, methods=['get'], url_path='accrual-status')
    def accrual_status(self, request):
        """متبقّي مستحقٍّ لوجستي واحد (`?kind=clearance|freight|local&id=`) — مصدر تنبيه
        «سيُفصل X كدفعة تحت الحساب» قبل دفعة التخليص/النقل."""
        from logistics.domain.party_accruals import accrual_snapshot

        tenant = get_tenant(request)
        if not tenant:
            return Response({'error': 'الشركة غير محددة.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            pk = int(request.query_params.get('id'))
        except (TypeError, ValueError):
            return Response({'error': 'المستند مطلوب.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            return Response(accrual_snapshot(tenant.TenantID, str(request.query_params.get('kind') or ''), pk))
        except DjangoValidationError as e:
            return Response({'error': '؛ '.join(e.messages)}, status=status.HTTP_404_NOT_FOUND)

    @action(detail=False, methods=['get'], url_path='suggest-fifo-accruals')
    def suggest_fifo_accruals(self, request):
        """اقتراح توزيع مبلغ على مستحقّات الطرف من الأقدم — مرآة `suggest-fifo-allocations`."""
        from logistics.domain.party_accruals import suggest_accrual_fifo

        tenant = get_tenant(request)
        if not tenant:
            return Response({'error': 'الشركة غير محددة.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            partner_id = int(request.query_params.get('partner'))
            amount = Decimal(str(request.query_params.get('amount') or '0'))
        except Exception:
            return Response({'error': 'الطرف والمبلغ مطلوبان.'}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'allocations': suggest_accrual_fifo(tenant.TenantID, partner_id, amount)})

    @action(detail=True, methods=['post'], url_path='allocate-accruals')
    @requires_perm('purchase.payment.create')
    def allocate_accruals(self, request, pk=None):
        """توزيع سند مرحَّل على مستحقّات لوجستية — ربطٌ بلا قيد.

        ``{"allocations": [{"kind": "clearance"|"freight"|"local", "id": pk, "amount": x}]}``
        """
        from logistics.domain.party_accruals import allocate_voucher_to_accruals

        payment = self.get_object()
        try:
            allocate_voucher_to_accruals(payment, request.data.get('allocations') or [], user=request.user)
        except DjangoValidationError as e:
            return Response({'error': '؛ '.join(e.messages)}, status=status.HTTP_400_BAD_REQUEST)
        payment.refresh_from_db()
        log_activity(
            action='update', entity_type='supplier_payment', entity_id=payment.id,
            entity_label=f'#{payment.id}', description='توزيع سند صرف على المستحقّات',
            partner_ids=[payment.partner_id], request=request,
        )
        return Response(SupplierPaymentSerializer(payment).data)

    @action(detail=True, methods=['post'], url_path='deallocate-accrual')
    @requires_perm('purchase.payment.create')
    def deallocate_accrual(self, request, pk=None):
        """فكّ توزيعٍ واحد عن مستحقٍّ لوجستي — المبلغ يعود «تحت الحساب»."""
        from logistics.domain.party_accruals import deallocate_voucher_accrual

        payment = self.get_object()
        try:
            allocation_id = int(request.data.get('allocation'))
        except (TypeError, ValueError):
            raise NotFound('التوزيع غير موجود على هذا السند.')
        try:
            deallocate_voucher_accrual(payment, allocation_id, user=request.user)
        except DjangoValidationError as e:
            return Response({'error': '؛ '.join(e.messages)}, status=status.HTTP_400_BAD_REQUEST)
        payment.refresh_from_db()
        log_activity(
            action='update', entity_type='supplier_payment', entity_id=payment.id,
            entity_label=f'#{payment.id}', description='فكّ توزيع سند صرف عن مستحق',
            partner_ids=[payment.partner_id], request=request,
        )
        return Response(SupplierPaymentSerializer(payment).data)

    @action(detail=True, methods=['post'], url_path='post')
    @requires_perm('purchase.payment.post')
    def post_to_accounting(self, request, pk=None):
        payment = self.get_object()
        if payment.is_posted:
            return Response({'error': 'سند الصرف مرحّل مسبقاً.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            from sales.services import post_supplier_payment
            post_supplier_payment(payment, user=request.user)
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        payment.refresh_from_db()
        log_activity(
            action='post', entity_type='supplier_payment', entity_id=payment.id,
            entity_label=f'#{payment.id}', description='ترحيل سند صرف مورد',
            partner_ids=[payment.partner_id], request=request,
        )
        ser = SupplierPaymentSerializer(payment, context={'request': request})
        return Response(ser.data)

    @action(detail=True, methods=['post'], url_path='unpost')
    @requires_perm('purchase.payment.unpost')
    def unpost_from_accounting(self, request, pk=None):
        """التراجع عن ترحيل سند صرف: حذف قيوده وإعادة شيكاته إلى مسودة.

        «المدفوع» على فواتير الشراء مشتق من التوزيعات المرحّلة، فتعود الفواتير
        «غير مسدَّدة» تلقائياً — مرآة `/api/sales/payments/{id}/unpost/`.
        """
        payment = self.get_object()
        try:
            from sales.services import unpost_supplier_payment
            result = unpost_supplier_payment(payment, user=request.user)
        except DjangoValidationError as e:
            return Response(
                {'error': '؛ '.join(e.messages)}, status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception as e:  # noqa: BLE001
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        payment.refresh_from_db()
        log_activity(
            action='unpost', entity_type='supplier_payment', entity_id=payment.id,
            entity_label=f'#{payment.id}',
            description='التراجع عن ترحيل سند صرف مورد' + _split_origin_note(payment),
            partner_ids=[payment.partner_id], request=request,
        )
        ser = SupplierPaymentSerializer(payment, context={'request': request})
        return Response({**ser.data, 'unpost_result': result})


