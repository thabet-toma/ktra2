import datetime
import logging
from decimal import Decimal

from rest_framework import viewsets, status
from rest_framework.response import Response
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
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
from core.api_defaults import PagePartnerBalanceMixin, POSTED_DOC_WARNING
from core.access import require_perm, requires_perm
from core.user_roles import user_can_unpost_logistics_deal_payment
from core.tenant_utils import get_tenant
from core.mixins import BaseTenantViewSet, DocumentAttachmentsMixin
from core.plans import enforce_limits
from core.posted_text import save_posted_text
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
from django.utils import timezone

logger = logging.getLogger("logistics.views")



class LocalShipmentViewSet(DocumentAttachmentsMixin, BaseTenantViewSet):
    # مرفق «الناقل» (فاتورة الإرسالية) — اختياري، ويُرفق بعد الترحيل أيضاً.
    attachment_table = 'logistics_local_shipments'
    attachment_entity_type = 'local_shipment'
    attachments_write_perm = 'import.shipment.manage'

    def attachment_label(self, obj) -> str:
        return obj.display_label

    """الشحن المحلي — مرحلة بين التخليص الجمركي وفاتورة المشتريات.

    الدورة:
      1) pending: طلب الشحن (ناقل، سعر، وجهة)
      2) in_transit: غادر
      3) delivered: تم التسليم → يمكن ترحيله محاسبياً
      4) cancelled: ملغي

    الحسابات:
      - Dr حساب مصروف الشحن (افتراضي 5305) — أو إضافته كبند Landed Cost
      - Cr AP الناقل (ائتمان) أو Cr صندوق/بنك (نقدي)

    إجراءات مخصّصة:
      - POST /{id}/post-to-accounting/  — ترحيل القيد المحاسبي
      - POST /{id}/unpost/               — إلغاء الترحيل
      - POST /{id}/import-to-invoice/    — نقل تكلفته إلى فاتورة مشتريات كرسم
    """

    queryset = LocalShipment.objects.all().select_related(
        'carrier', 'clearance', 'clearance__shipment', 'shipment', 'currency',
        'expense_account', 'cash_or_bank_account',
        'journal', 'purchase_invoice',
    ).prefetch_related(
        'payments__journal', 'payments__currency',
        'shipment__deals__partner', 'clearance__shipment__deals__partner',
    )
    serializer_class = LocalShipmentSerializer
    http_method_names = ['get', 'post', 'patch', 'delete', 'head', 'options']

    def get_queryset(self):
        qs = super().get_queryset()
        # فلاتر اختيارية عبر query params
        shipment_id = self.request.query_params.get('shipment')
        clearance_id = self.request.query_params.get('clearance')
        carrier_id = self.request.query_params.get('carrier')
        status_f = self.request.query_params.get('status')
        is_posted = self.request.query_params.get('is_posted')
        if shipment_id:
            qs = qs.filter(shipment_id=shipment_id)
        if clearance_id:
            qs = qs.filter(clearance_id=clearance_id)
        if carrier_id:
            qs = qs.filter(carrier_id=carrier_id)
        if status_f:
            qs = qs.filter(status=status_f)
        if is_posted in ('true', 'false'):
            qs = qs.filter(is_posted=(is_posted == 'true'))
        return qs.order_by('-id')

    def perform_create(self, serializer):
        require_perm(self.request, 'import.shipment.manage')
        tenant = get_tenant(self.request)
        payload = serializer.validated_data
        # إن لم تحدَّد العملة نأخذ الافتراضي (ILS أو أول عملة)
        if 'currency' not in payload or payload.get('currency') is None:
            default_ccy = (
                Currency.objects.filter(Code='ILS').first()
                or Currency.objects.first()
            )
            if default_ccy:
                payload['currency'] = default_ccy
        # ربط تلقائي بالشحنة الدولية عند إعطاء clearance
        clearance = payload.get('clearance')
        if clearance and not payload.get('shipment'):
            payload['shipment'] = clearance.shipment

        # الحساب الافتراضي للمصروف — 5305 (الشحن المحلي)
        if not payload.get('expense_account') and tenant:
            default_exp = (
                Account.objects.filter(tenant=tenant, code='5305', is_active=True).first()
                or Account.objects.filter(tenant=tenant, code='5301', is_active=True).first()
            )
            if default_exp:
                payload['expense_account'] = default_exp

        # تأكّد من ensure partner account
        carrier = payload.get('carrier')
        if carrier:
            try:
                accounting_api.ensure_partner_account(carrier)
            except Exception:
                pass

        serializer.save(tenant=tenant)

    @action(detail=True, methods=['post'], url_path='post-to-accounting')
    @requires_perm('purchase.invoice.post')
    def post_to_accounting(self, request, pk=None):
        """ترحيل القيد المحاسبي للشحن المحلي.

        إثبات الاستحقاق دائماً: Dr expense_account / Cr AP الناقل.
        الدفع للناقل إجراء مستقل عبر pay_from_cashbox.

        بعد الترحيل لا يُسمح بالتعديل إلا بعد إلغاء الترحيل.
        """
        shipment = self.get_object()
        try:
            with transaction.atomic():
                journal = post_local_shipment_accrual(shipment, user=request.user)
                if journal is None:
                    return Response(
                        {'error': 'الشحنة مُرحَّلة بالفعل.'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
        except AccrualSkipped as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(LocalShipmentSerializer(shipment).data)

    @action(detail=True, methods=['get'])
    def payments(self, request, pk=None):
        from logistics.domain.party_accruals import document_voucher_rows

        shipment = self.get_object()
        rows = shipment.payments.select_related('journal', 'currency').all()
        # والسندات الموزَّعة عليها بعملتها — مرآة تبويب دفعات التخليص.
        data = list(LocalShipmentPaymentSerializer(rows, many=True).data)
        data += document_voucher_rows('local', shipment, rate=shipment.exchange_rate)
        return Response(data)

    @action(detail=True, methods=['patch'], url_path=r'payments/(?P<payment_id>[0-9]+)')
    @requires_perm('import.shipment.manage')
    def update_payment_text(self, request, pk=None, payment_id=None):
        """ملاحظة دفعة الناقل — وحدها (`core.posted_text`): وصف قيدها لا يحملها."""
        from django.shortcuts import get_object_or_404

        shipment = self.get_object()
        payment = get_object_or_404(LocalShipmentPayment, pk=payment_id, local_shipment=shipment,
                                    tenant_id=shipment.tenant_id)
        save_posted_text(payment, request.data, entity_type='local_shipment_payment',
                         entity_label=f"دفعة #{payment.pk} — {shipment.display_label}",
                         request=request, partner_ids=[shipment.carrier_id])
        return Response(LocalShipmentPaymentSerializer(payment).data)

    @action(detail=True, methods=['post'])
    @requires_perm('purchase.payment.create')
    @requires_perm('purchase.payment.post')
    def pay_from_cashbox(self, request, pk=None):
        """دفع الناقل: Dr ذمم الناقل / Cr الصندوق، بقيد مستقل عن الاستحقاق."""
        shipment = self.get_object()
        try:
            amount = Decimal(str(request.data.get('amount') or '0')).quantize(Decimal('0.01'))
        except Exception:
            amount = Decimal('0')
        if amount <= 0:
            return Response({'error': 'المبلغ يجب أن يكون أكبر من صفر.'}, status=status.HTTP_400_BAD_REQUEST)
        paid = sum(
            (Decimal(str(p.amount or 0)) for p in shipment.payments.filter(is_posted=True)),
            Decimal('0'),
        )
        from logistics.payment_posting_cap import clearance_broker_posting_cap_check
        clearance_broker_posting_cap_check(
            paid, amount, shipment.amount, label=f"local shipment {shipment.pk} carrier",
        )
        if not shipment.carrier.linked_account_id:
            return Response({'error': 'الناقل غير مربوط بحساب ذمم في المحاسبة.'}, status=status.HTTP_400_BAD_REQUEST)
        external_id = str(request.data.get('cash_box_external_id') or '').strip()
        cash_link = CashBoxLedgerAccount.objects.filter(
            tenant=shipment.tenant, external_id=external_id[:128],
        ).select_related('account').first()
        if not cash_link or not cash_link.account_id:
            return Response({'error': 'اختر صندوقاً مربوطاً بحساب محاسبي.'}, status=status.HTTP_400_BAD_REQUEST)
        raw_date = request.data.get('payment_date')
        try:
            payment_date = datetime.date.fromisoformat(str(raw_date)[:10]) if raw_date else timezone.localdate()
        except (TypeError, ValueError):
            payment_date = timezone.localdate()
        # الشيكل 1 بلا خانة؛ وغيره سعر يوم الدفع من الطلب — لا سعر الإرسالية ولا `or 1`.
        from accounting.fx_fifo import assert_box_pays_in_its_currency
        from accounting.services import payment_currency, require_payment_rate
        cur_raw = request.data.get('currency_id')
        try:
            currency = (
                payment_currency(cur_raw) if cur_raw not in (None, '') else None
            ) or shipment.currency or Currency.objects.filter(Code__iexact='ILS').first()
            exchange_rate = require_payment_rate(currency, request.data.get('exchange_rate'))
            assert_box_pays_in_its_currency(cash_link.account, shipment.tenant, currency)
        except (TypeError, ValueError):
            return Response({'error': 'عملة غير صالحة.'}, status=status.HTTP_400_BAD_REQUEST)
        except DjangoValidationError as e:
            return Response({'error': '؛ '.join(e.messages)}, status=status.HTTP_400_BAD_REQUEST)
        from logistics.domain.overpayment_split import (
            accrual_label, create_on_account_voucher, split_incoming,
        )
        on_account = None
        try:
            with transaction.atomic():
                # دفعةٌ أكبر من متبقّي الإرسالية المرحَّلة: تُسجَّل بالمتبقّي، والزائد سند
                # صرف «تحت الحساب» للناقل بنفس التاريخ والصندوق (بالعملة الأساسية وحدها).
                if exchange_rate == Decimal('1'):
                    amount, excess = split_incoming('local', shipment, amount)
                    if excess > 0:
                        on_account = create_on_account_voucher(
                            tenant=shipment.tenant, partner=shipment.carrier, amount=excess,
                            currency=currency, payment_date=payment_date,
                            cash_account_id=cash_link.account_id,
                            doc_label=accrual_label('local', shipment), user=request.user,
                            split_kind='local', split_doc_id=shipment.pk,
                        )
                    if amount <= 0:
                        return Response({
                            'status': 'الإرسالية مسدَّدة — سُجّلت الدفعة كلّها سند صرف تحت الحساب للناقل.',
                            'journal_id': on_account.journal_id,
                            'payment': None,
                            'on_account_voucher': {'id': on_account.id, 'amount': str(on_account.amount)},
                        }, status=status.HTTP_201_CREATED)
                payment = LocalShipmentPayment.objects.create(
                    tenant=shipment.tenant,
                    local_shipment=shipment,
                    amount=amount,
                    currency=currency,
                    exchange_rate=exchange_rate,
                    payment_date=payment_date,
                    cash_box_external_id=external_id[:128],
                    notes=str(request.data.get('notes') or '').strip(),
                    created_by=request.user if request.user.is_authenticated else None,
                )
                if on_account is not None:
                    # سند الزيادة سبق الدفعة — أصله يكتمل بمعرّفها.
                    SupplierPayment.objects.filter(pk=on_account.pk).update(split_from_payment_id=payment.pk)
                journal = post_journal(
                    tenant_id=shipment.tenant_id,
                    transaction_date=payment_date,
                    reference_type='LOCAL_SHIPMENT_PAYMENT',
                    reference_id=payment.id,
                    description=f"دفع نقل محلي {shipment.display_label} | {shipment.carrier.name}"[:500],
                    lines_data=[
                        {
                            'account': shipment.carrier.linked_account_id,
                            'partner': shipment.carrier_id,
                            'debit': amount,
                            'credit': Decimal('0'),
                            'description': f"دفع للناقل — {shipment.display_label}"[:255],
                        },
                        {
                            'account': cash_link.account_id,
                            'partner': None,
                            'debit': Decimal('0'),
                            'credit': amount,
                            'description': f"صرف من الصندوق {cash_link.name}",
                        },
                    ],
                    currency=currency,
                    exchange_rate=exchange_rate,
                    user=request.user,
                )
                payment.journal = journal
                payment.is_posted = True
                payment.save(update_fields=['journal', 'is_posted'])
        except Exception as exc:
            logger.exception('local shipment payment failed shipment=%s', shipment.pk)
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        logger.info(
            'local shipment payment posted shipment=%s payment=%s journal=%s amount=%s',
            shipment.pk, payment.pk, journal.pk, amount,
        )
        return Response({
            'status': 'تم تسجيل دفعة الناقل وبقيت في شاشة رحلة الاستيراد.',
            'journal_id': journal.id,
            'payment': LocalShipmentPaymentSerializer(payment).data,
            'on_account_voucher': (
                {'id': on_account.id, 'amount': str(on_account.amount)} if on_account else None
            ),
        }, status=status.HTTP_201_CREATED)

    def perform_update(self, serializer):
        require_perm(self.request, 'import.shipment.manage')
        instance = serializer.instance
        if instance is not None and getattr(instance, 'is_posted', False):
            raise ValidationError({'detail': POSTED_DOC_WARNING, 'can_unpost': True})
        serializer.save()

    def destroy(self, request, *args, **kwargs):
        require_perm(request, 'import.shipment.manage')
        instance = self.get_object()
        if getattr(instance, 'is_posted', False) or instance.payments.filter(is_posted=True).exists():
            return Response(
                {'detail': POSTED_DOC_WARNING, 'can_unpost': True},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=['post'], url_path='unpost')
    @requires_perm('inventory.doc.unpost')
    def unpost(self, request, pk=None):
        """تراجع عن الترحيل: حذف قيد الشحن المحلي وإرجاعه مسودة."""
        shipment = self.get_object()
        if not shipment.is_posted:
            return Response(
                {'error': 'الشحنة غير مُرحّلة.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            with transaction.atomic():
                result = unpost_document(
                    tenant_id=shipment.tenant_id,
                    reference_id=shipment.pk,
                    journal_reference_types=['LOCAL_SHIPMENT', 'LOCAL_SHIPMENT_ADJUST'],
                    user=request.user,
                    document_label=f"شحن محلي {shipment.shipment_number}",
                )
                shipment.is_posted = False
                shipment.journal = None
                shipment.save(update_fields=['is_posted', 'journal'])
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'message': 'تم التراجع عن الترحيل وحذف القيد.', 'unpost_result': result})

    @action(detail=True, methods=['post'], url_path='adjust-accrual')
    @requires_perm('inventory.doc.unpost')
    def adjust_accrual(self, request, pk=None):
        """«تعديل الاستحقاق» للإرسالية: المبلغ الجديد (`amount`) ← قيد فرقٍ على الناقل
        وتعديل تكلفة بضاعة الشحنة، والقيد الأصلي باقٍ. `preview` يعاين بلا ترحيل."""
        from logistics.accruals import AccrualSkipped
        from logistics.domain.accrual_adjust import adjust_accrual, error_text, request_options

        shipment = self.get_object()
        try:
            amount = Decimal(str(request.data.get('amount')))
        except Exception:
            return Response({'error': 'أدخل مبلغ الإرسالية بعد التعديل.'},
                            status=status.HTTP_400_BAD_REQUEST)
        if amount <= 0:
            return Response({'error': 'مبلغ الإرسالية يجب أن يكون أكبر من صفر.'},
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            preview, adjust_date = request_options(request.data)
            with transaction.atomic():
                locked = LocalShipment.objects.select_for_update().get(
                    pk=shipment.pk, tenant_id=shipment.tenant_id)

                def apply_changes():
                    locked.amount = amount.quantize(Decimal('0.01'))
                    locked.save(update_fields=['amount'])

                result = adjust_accrual(
                    'local', locked, apply_changes=apply_changes, adjust_date=adjust_date,
                    user=request.user, preview=preview)
        except (ValidationError, DjangoValidationError, AccrualSkipped) as exc:
            return Response({'error': error_text(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result)

    @action(detail=True, methods=['post'], url_path='import-to-invoice')
    def import_to_invoice(self, request, pk=None):
        """معطَّل: تكلفة الناقل تُثبَّت باستحقاق مستقل لا كرسم على الفاتورة.

        كان هذا المسار ينشئ PurchaseInvoiceFee بمبلغ الشحنة، لكن قيد الفاتورة
        يُدائن **مورد الفاتورة** بمجموع الرسوم (credit_total = grand + fees_total)
        بينما الرسم لا يحمل دائناً خاصاً به — فذمّة الناقل لا تُدائن أبداً، ثم
        تأتي دفعته مديناً وحدها فيظهر الناقل مديناً لنا بدل أن نكون مدينين له.

        القاعدة الآن (قرار المالك): الاستحقاق مستقل عبر post-to-accounting
        (Dr مصروف النقل / Cr ذمم الناقل) والدفع مستقل عنه. الرسملة على تكلفة
        المخزون لا تتأثر: landed_cost يقرأ LocalShipment مباشرةً لا عبر رسوم
        الفاتورة.
        """
        return Response(
            {
                'error': (
                    'نقل تكلفة الناقل إلى الفاتورة معطَّل — كان يُدائن مورد الفاتورة '
                    'بدل الناقل فتبقى ذمّته بلا استحقاق. استخدم «إثبات الاستحقاق» '
                    'على سطر النقل المحلي: يدائن الناقل، والدفع يبقى إجراءً مستقلاً. '
                    'التكلفة تُرسمل على المخزون كما هي بلا هذا النقل.'
                )
            },
            status=status.HTTP_400_BAD_REQUEST,
        )


