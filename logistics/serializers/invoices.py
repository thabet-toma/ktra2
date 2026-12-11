import logging
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework import serializers

from accounting.models import Account
from sales.models import SupplierPayment, SupplierPaymentAllocation
from core.payments import (
    apply_default_cash_account,
    document_partner_balance_summary,
    document_overdue_state,
    resolve_due_date,
    document_payment_summary,
)
from core.tenant_utils import get_tenant

from logistics.services import (
    PURCHASE_RETURN_SETTLEMENT_DISPLAY,
    purchase_invoice_due_from_supplier,
    purchase_invoice_payment_summary,
    purchase_invoice_receipt_summary,
    purchase_invoice_returns_allocated,
    purchase_item_receipt_quantities,
    purchase_return_settlement,
)
from logistics.text_utils import has_arabic as _has_arabic
from logistics.text_utils import (
    is_english_payment_or_legal_boilerplate as _english_payment_boilerplate,
)
















from logistics.models import (
    SupplierQuotation,
    SupplierQuotationLine,
    PurchaseOrder,
    PurchaseOrderLine,
    LogisticsDeal,
    LogisticsDealItem,
    LogisticsShipment,
    LogisticsClearance,
    LogisticsClearanceLine,
    LogisticsShipmentDeal,
    LogisticsPayment,
    LogisticsClearancePayment,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseInvoiceFee,
    PurchaseSettings,
    GoodsReceipt,
    GoodsReceiptLine,
    LocalShipment,
    LocalShipmentPayment,
)

from inventory.models import Product

logger = logging.getLogger("logistics.serializers")

# ذيلٌ يُلحَق برسائل حرّاس البند المستلَم: يسمّي المخرج بدل أن يترك المستخدم
# أمام رفضٍ بلا طريق (`_guard_received_items`).
RECEIVED_DOC_WARNING = (
    "ألغِ إرسالية الاستلام أولاً إن كان التعديل مقصوداً."
)

























# ─── Purchase Invoice Serializers ──────────────────────────────────────────────
















# ── P-H-3: SupplierPayment ──────────────────────────────────────────















# المرحلة 3: مراجع عبر وحدات الحزمة (نفس الملف سابقاً) — لا-دوري.
from ._helpers import _deal_title_for_list_preview


def _import_display_payment(obj):
    from logistics.domain.import_settlement import import_invoice_display_payment
    return import_invoice_display_payment(obj)


def _display_remaining(obj, supplier_remaining):
    """المتبقّي الذي يُقاس به التأخّر: للدولية تكاليفها الأربع، ولغيرها ملخّص المورد."""
    data = _import_display_payment(obj)
    return data['remaining_balance'] if data else supplier_remaining


def _import_payment_payload(obj):
    """3ب: تكاليف الفاتورة الدولية الأربع ودفعاتها — None لغيرها (يعرض الملخّص
    المعتاد). عطبٌ في الحساب لا يُسقط القائمة: يُسجَّل ويعود None."""
    data = _import_display_payment(obj)
    if not data:
        return None
    return {
        'payment_status': data['payment_status'],
        'payment_status_display': data['payment_status_display'],
        'payable_total': str(data['payable_total']),
        'amount_paid': str(data['amount_paid']),
        'remaining_balance': str(data['remaining_balance']),
        'components': {
            key: {k: str(v) for k, v in comp.items()}
            for key, comp in data['components'].items()
        },
        # سطور «إجمالي التكلفة» — `payable_total` مجموعها، فلا تجمعها الواجهة ثانيةً.
        'cost_rows': [
            {k: (str(v) if isinstance(v, Decimal) else v) for k, v in r.items()}
            for r in data['cost_rows']
        ],
    }

class PurchaseInvoiceItemSerializer(serializers.ModelSerializer):
    # معرّف البند يُقرأ ويُكتب: التعديل يطابق البنود به بدل حذفها وإعادة
    # إنشائها (`PurchaseInvoiceSerializer._sync_items`)، فتبقى الكمية المستلَمة
    # وأسطر الإرسالية معلّقةً على البند نفسه. غيابه = بندٌ جديد.
    id = serializers.IntegerField(required=False)
    product_name = serializers.SerializerMethodField()
    # T3: الصنف الموقوف بعد حفظ المسودّة يمنع ترحيلها (`core.active_guard`).
    # البند بلا صنف (product=None) يُخرج `null` لا `false` — لا شيء يُعلَّم.
    product_is_active = serializers.BooleanField(
        source='product.is_active', read_only=True, allow_null=True,
    )
    expense_account_code = serializers.CharField(source='expense_account.code', read_only=True)
    expense_account_name = serializers.CharField(source='expense_account.name', read_only=True)
    # T-RECVIS: الباقي على البند. `received_quantity` كان مكشوفاً وحده فتُركت
    # الطرحُ للواجهة — وطرحٌ في الواجهة نسخةٌ سادسة من القاعدة. الخادم يعطيه.
    remaining_quantity = serializers.SerializerMethodField()
    # امتدادات السطر (#235): حمولةٌ للكتابة فقط تحت مفتاح كل امتداد مسجَّل في
    # `core.hooks`؛ القراءة تُحقن في `PurchaseInvoiceSerializer.to_representation`
    # بنداءٍ واحدٍ للفاتورة لا لكل بند.
    extensions = serializers.DictField(required=False, write_only=True)

    class Meta:
        model = PurchaseInvoiceItem
        fields = [
            'id', 'extensions', 'product', 'product_name', 'product_is_active', 'name',
            'return_of_item',
            'quantity', 'received_quantity', 'remaining_quantity',
            'unit_price', 'total_price',
            'notes', 'hs_code',
            'landed_unit_price_ils', 'landed_line_total_ils',
            'seq', 'catalog_number', 'name_snapshot', 'description_line', 'unit', 'warehouse',
            'extra_qty', 'batch_number', 'serial_number', 'manufacture_number', 'expiry_date',
            'serials',
            'line_currency', 'line_exchange_rate', 'second_date', 'is_taxable', 'vat_percent',
            'discount_percent', 'discount_amount',
            'expense_account', 'expense_account_code', 'expense_account_name',
        ]
        # `id` قابلٌ للكتابة عمداً (انظر الحقل أعلاه): به تُطابَق البنود عند
        # التعديل. الباقي مشتقٌّ على الخادم فلا يُكتب. و`return_of_item` يكتبه
        # `create_purchase_return` وحده؛ عرضُه للقراءة لا يفتح بابَ تبديل الأصل.
        read_only_fields = ['received_quantity', 'remaining_quantity', 'return_of_item']

    def get_remaining_quantity(self, obj):
        return str(purchase_item_receipt_quantities(obj)[2])

    def validate_serials(self, value):
        from inventory.serials import normalize_serials
        return normalize_serials(value)

    def get_product_name(self, obj):
        if obj.product:
            from inventory.services import product_display_name
            return product_display_name(obj.product)
        return obj.name

class PurchaseInvoiceFeeSerializer(serializers.ModelSerializer):
    """رسم على فاتورة شراء — مدين بحساب مصروف (أو مُرسمل للمخزون)."""
    expense_account_code = serializers.CharField(source='expense_account.code', read_only=True)
    expense_account_name = serializers.CharField(source='expense_account.name', read_only=True)
    expense_account_type = serializers.CharField(source='expense_account.account_type', read_only=True)
    credit_partner_name = serializers.CharField(source='credit_partner.name', read_only=True, default=None)
    credit_account_code = serializers.CharField(source='credit_account.code', read_only=True, default=None)
    credit_account_name = serializers.CharField(source='credit_account.name', read_only=True, default=None)

    class Meta:
        model = PurchaseInvoiceFee
        fields = [
            'id', 'description', 'amount',
            'calculation_type', 'calculation_value', 'percentage_basis',
            'expense_account', 'expense_account_code', 'expense_account_name', 'expense_account_type',
            'capitalize_to_inventory', 'is_taxable',
            # الطرف الدائن: جهة (`credit_partner`) أو حساب (`credit_account`)؛ فارغان = المورد.
            'credit_partner', 'credit_partner_name',
            'credit_account', 'credit_account_code', 'credit_account_name',
        ]
        read_only_fields = ['id']

    def validate(self, attrs):
        # «ضمن أساس الضريبة» مع نسبةٍ «بعد الضريبة» دائرة: الرسم يدخل الضريبة التي يُحسب منها.
        if (attrs.get('is_taxable')
                and attrs.get('calculation_type') == PurchaseInvoiceFee.CALCULATION_PERCENTAGE
                and attrs.get('percentage_basis') == PurchaseInvoiceFee.BASIS_AFTER_MAIN_VAT):
            raise serializers.ValidationError(
                'رسمٌ نسبته «بعد الضريبة» لا يدخل أساس الضريبة — تُحسب منه.')
        return attrs

    def validate_amount(self, value):
        if value is None or value < 0:
            raise serializers.ValidationError('مبلغ الرسم يجب أن يكون ≥ 0.')
        return value

    def validate_calculation_value(self, value):
        if value is None or value < 0:
            raise serializers.ValidationError('قيمة الرسم أو النسبة يجب أن تكون ≥ 0.')
        return value

    def validate_expense_account(self, value):
        # نقبل Expense (الحالة العادية) أو Asset (مثال: المخزون عند الرسملة)
        if value.account_type not in ('Expense', 'Asset'):
            raise serializers.ValidationError(
                f'حساب الرسم يجب أن يكون Expense أو Asset، '
                f'لكن الحساب المختار من نوع {value.account_type}.'
            )
        return value


class ArchiveLockListSerializer(serializers.ListSerializer):
    """قفل الأرشيف لقائمةٍ كاملة باستعلامين (`invoice_archive_locks`)، لا لكل صفّ."""

    def to_representation(self, data):
        from django.db.models.manager import BaseManager
        from logistics.payment_posting import invoice_archive_locks

        rows = list(data.all() if isinstance(data, BaseManager) else data)
        locks = invoice_archive_locks(rows)
        self._context['archive_locks'] = locks
        # على الصفّ أيضاً: عمولات التحويل في «إجمالي التكلفة» تستثني صفقة الأرشيف
        # (`payment_posting.import_invoice_booked_commission`) فلا تسأل عنها لكل صفّ.
        for row in rows:
            row._archive_lock_reason = locks.get(row.pk)
        return super().to_representation(rows)


def _archive_lock_reason(serializer, obj):
    """سبب قفل ترحيل فاتورة صفقة الأرشيف أو None — من خريطة القائمة إن وُجدت."""
    locks = serializer.context.get('archive_locks')
    if locks is not None:
        return locks.get(obj.pk)
    if not hasattr(obj, '_archive_lock_reason'):
        from logistics.payment_posting import invoice_archive_locks
        obj._archive_lock_reason = invoice_archive_locks([obj]).get(obj.pk)
    return obj._archive_lock_reason


class PurchaseInvoiceListSerializer(serializers.ModelSerializer):
    partner_name = serializers.CharField(source='partner.name', read_only=True)
    partner_is_active = serializers.BooleanField(source='partner.is_active', read_only=True)
    deal_ref = serializers.CharField(source='deal.ref_number', read_only=True, default=None)
    currency_code = serializers.CharField(source='currency.Code', read_only=True, default=None)
    items_count = serializers.IntegerField(read_only=True)
    journal_id_display = serializers.IntegerField(source='journal.id', read_only=True, default=None)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    receipt_status_display = serializers.CharField(source='get_receipt_status_display', read_only=True)
    shipment_number = serializers.CharField(source='shipment.shipment_number', read_only=True, default=None)
    shipment_name = serializers.CharField(source='shipment.shipment_name', read_only=True, default=None)
    shipment_label = serializers.CharField(source='shipment.display_label', read_only=True, default=None)
    # اسم الصفقة المحوَّلة — نفس مصدر قائمة الصفقات (بلا تكرار منطق الاشتقاق).
    deal_title = serializers.SerializerMethodField()
    fees_total = serializers.DecimalField(
        source='list_fees_total', max_digits=18, decimal_places=2, read_only=True,
    )
    payable_total = serializers.DecimalField(
        source='list_payable_total', max_digits=18, decimal_places=2, read_only=True,
    )
    amount_paid = serializers.DecimalField(
        source='list_amount_paid', max_digits=18, decimal_places=2, read_only=True,
    )
    remaining_balance = serializers.DecimalField(
        source='list_remaining_balance', max_digits=18, decimal_places=2, read_only=True,
    )
    # T-INTENT: دفعةٌ مرفقة بمسودة لم تُرحَّل بعد — تُعرَض ولا تدخل «المدفوع».
    pending_payment_total = serializers.DecimalField(
        source='list_pending_payment_total', max_digits=18, decimal_places=2,
        read_only=True,
    )
    payment_status = serializers.CharField(source='list_payment_status', read_only=True)
    payment_status_display = serializers.SerializerMethodField()
    supplier_balance = serializers.DecimalField(
        max_digits=18, decimal_places=2, read_only=True,
    )
    import_payment = serializers.SerializerMethodField()
    is_archive_locked = serializers.SerializerMethodField()
    archive_lock_reason = serializers.SerializerMethodField()

    def get_is_archive_locked(self, obj) -> bool:
        return _archive_lock_reason(self, obj) is not None

    def get_archive_lock_reason(self, obj):
        return _archive_lock_reason(self, obj)

    def get_import_payment(self, obj):
        return _import_payment_payload(obj)

    def get_deal_title(self, obj):
        return _deal_title_for_list_preview(obj.deal) if obj.deal_id else ''

    def get_payment_status_display(self, obj):
        if (
            obj.is_return
            and obj.is_posted
            and obj.return_mode == PurchaseInvoice.RETURN_MODE_INVOICE
        ):
            return PURCHASE_RETURN_SETTLEMENT_DISPLAY.get(
                obj.list_payment_status, 'غير مسوّى'
            )
        return {
            'paid': 'مدفوعة بالكامل',
            'partially_paid': 'مدفوعة جزئياً',
            'unpaid': 'غير مدفوعة',
        }.get(obj.list_payment_status, 'غير مدفوعة')

    # T-DUE: التأخّر في القائمة يُحسب من `list_remaining_balance` المُعلَّم داخل
    # استعلامٍ واحد — لا من ملخّصٍ لكل صفّ (جدولٌ مؤقّت لكل صفّ = قائمةٌ بطيئة).
    is_overdue = serializers.SerializerMethodField()
    days_overdue = serializers.SerializerMethodField()

    def get_is_overdue(self, obj) -> bool:
        return document_overdue_state(
            obj.due_date,
            _display_remaining(obj, getattr(obj, 'list_remaining_balance', 0)),
        )['is_overdue']

    def get_days_overdue(self, obj) -> int:
        return document_overdue_state(
            obj.due_date,
            _display_remaining(obj, getattr(obj, 'list_remaining_balance', 0)),
        )['days_overdue']

    class Meta:
        model = PurchaseInvoice
        fields = [
            'id', 'invoice_number', 'invoice_name', 'invoice_date',
            'due_date', 'payment_terms_days', 'is_overdue', 'days_overdue',
            'invoice_type',
            'partner', 'partner_name', 'partner_is_active',
            'deal', 'deal_ref', 'deal_title',
            'shipment', 'shipment_number', 'shipment_name', 'shipment_label', 'clearance',
            'currency', 'currency_code', 'exchange_rate',
            'subtotal', 'discount_amount', 'tax_rate', 'tax_amount',
            'grand_total', 'status', 'status_display',
            'fees_total', 'payable_total',
            'amount_paid', 'remaining_balance', 'pending_payment_total',
            'payment_status', 'payment_status_display', 'supplier_balance',
            'import_payment',
            'receipt_status', 'receipt_status_display',
            'is_posted', 'is_return', 'return_mode', 'ship_goods_on_post',
            'original_invoice', 'journal_id_display',
            'is_archive_locked', 'archive_lock_reason',
            'items_count',
            'created_at', 'updated_at',
        ]
        list_serializer_class = ArchiveLockListSerializer

def read_document_images(tenant_id, related_table, related_id):
    """W7c: روابط الصور المرفقة (غير PDF) من SystemAttachment لأي مستند. مصدر قراءة
    مشترك (DRY) لعرض المرفقات — يُستخدم لفاتورة الشراء (مرآة منطق صفقة get_quote_images)."""
    try:
        from core.models import SystemAttachment

        rows = SystemAttachment.objects.filter(
            tenant_id=tenant_id, related_table=related_table, related_id=related_id,
        ).order_by('id')
        out = []
        for a in rows:
            ft = (a.file_type or '').lower()
            path = (a.file_path or '').lower()
            if 'pdf' in ft or path.endswith('.pdf'):
                continue
            if a.file_path:
                out.append(a.file_path)
        return out
    except Exception:
        return []

def read_document_pdfs(tenant_id, related_table, related_id):
    """W7c: ملفات PDF المرفقة ({name,url,size,type}) من SystemAttachment لأي مستند."""
    try:
        from core.models import SystemAttachment

        rows = SystemAttachment.objects.filter(
            tenant_id=tenant_id, related_table=related_table, related_id=related_id,
        ).order_by('id')
        out = []
        for a in rows:
            ft = (a.file_type or '').lower()
            path = (a.file_path or '').lower()
            is_pdf = 'pdf' in ft or path.endswith('.pdf')
            if not is_pdf or not a.file_path:
                continue
            name = (a.file_type or 'quote.pdf')
            if 'quote pdf' in name.lower():
                name = name.split(':', 1)[-1].strip() or 'quote.pdf'
            out.append({
                'name': name[:255],
                'url': a.file_path,
                'size': 0,
                'type': 'application/pdf',
            })
        return out
    except Exception:
        return []

class PurchaseInvoiceSerializer(serializers.ModelSerializer):
    items = PurchaseInvoiceItemSerializer(many=True, required=False)
    fees = PurchaseInvoiceFeeSerializer(many=True, required=False)
    partner_name = serializers.CharField(source='partner.name', read_only=True)
    partner_is_active = serializers.BooleanField(source='partner.is_active', read_only=True)
    deal_ref = serializers.CharField(source='deal.ref_number', read_only=True, default=None)
    currency_code = serializers.CharField(source='currency.Code', read_only=True, default=None)
    journal_id_display = serializers.IntegerField(source='journal.id', read_only=True, default=None)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    receipt_status_display = serializers.CharField(source='get_receipt_status_display', read_only=True)
    is_local = serializers.SerializerMethodField()
    # T-RECVIS: ملخّص الاستلام — مرآةُ ملخّص الدفع على بُعد المخزن. مصدره
    # `purchase_invoice_receipt_summary` نفسها التي تغذّي تقرير البواقي.
    receipt_progress = serializers.SerializerMethodField()
    # T-PLINEAGE: المستند الذي وُلدت منه الفاتورة (عرض سعر أو طلبية) — الفاتورة
    # كانت صامتة عن أصلها، فلا سبيل للرجوع إلى العرض الذي سعّرها.
    source_document = serializers.SerializerMethodField()
    # W7a: رقم الفاتورة الأصلية — لعرض رابط «الفاتورة الأصلية #» في مستند المرجع.
    original_invoice_number = serializers.CharField(
        source='original_invoice.invoice_number', read_only=True, default=None,
    )
    # task16 C10: المبلغ المدفوع + المتبقي + حالة الدفع (مدفوعة/جزئياً/غير مدفوعة)
    amount_paid = serializers.SerializerMethodField()
    remaining_balance = serializers.SerializerMethodField()
    # T-INTENT: دفعةٌ مرفقة بمسودة لم تُرحَّل بعد — تُعرَض ولا تدخل «المدفوع».
    pending_payment_total = serializers.SerializerMethodField()
    # T-DUE: التأخّر بُعدٌ فوق حالة الدفع — مصدره `document_overdue_state`.
    is_overdue = serializers.SerializerMethodField()
    days_overdue = serializers.SerializerMethodField()
    payment_status = serializers.SerializerMethodField()
    payment_status_display = serializers.SerializerMethodField()
    import_payment = serializers.SerializerMethodField()
    fees_total = serializers.SerializerMethodField()
    payable_total = serializers.SerializerMethodField()
    cash_paid = serializers.SerializerMethodField()
    applied_credit = serializers.SerializerMethodField()
    returns_total = serializers.SerializerMethodField()
    net_payable = serializers.SerializerMethodField()
    refunded_total = serializers.SerializerMethodField()
    return_settlement = serializers.SerializerMethodField()
    returns_allocated = serializers.SerializerMethodField()
    due_from_supplier = serializers.SerializerMethodField()
    # أساس دفع المورد: للمسودة الدولية حصّته التي سيدائنه بها الترحيل.
    supplier_payable_total = serializers.SerializerMethodField()
    supplier_balance_current = serializers.DecimalField(
        source='supplier_balance', max_digits=18, decimal_places=2, read_only=True,
    )
    supplier_balance_before_invoice = serializers.SerializerMethodField()
    supplier_balance_after_invoice = serializers.SerializerMethodField()
    payment_details = serializers.SerializerMethodField()
    cash_or_bank_account_name = serializers.CharField(
        source='cash_or_bank_account.name', read_only=True, default=None,
    )
    cash_or_bank_account_code = serializers.CharField(
        source='cash_or_bank_account.code', read_only=True, default=None,
    )
    # P-H-1: exposed for payment-voucher endpoint (read-only)
    cheques = serializers.SerializerMethodField()
    # W7c: مرفقات الفاتورة/المرجع (صور + PDF) من SystemAttachment — قراءة فقط،
    # الحفظ في PurchaseInvoiceViewSet._sync_attachments (نمط الموردين/المنتجات).
    quote_images = serializers.SerializerMethodField()
    quote_pdfs = serializers.SerializerMethodField()
    # صفقة أرشيف: ترحيل الفاتورة ممنوع (`payment_posting.invoice_archive_locks`).
    is_archive_locked = serializers.SerializerMethodField()
    archive_lock_reason = serializers.SerializerMethodField()
    invoice_number = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    shipment_number = serializers.CharField(source='shipment.shipment_number', read_only=True, default=None)
    shipment_name = serializers.CharField(source='shipment.shipment_name', read_only=True, default=None)
    shipment_label = serializers.CharField(source='shipment.display_label', read_only=True, default=None)
    from tenants.models import Currency
    currency = serializers.SlugRelatedField(
        slug_field='Code',
        queryset=Currency.objects.all(),
        required=True
    )

    class Meta:
        model = PurchaseInvoice
        fields = [
            'id', 'invoice_number', 'invoice_name', 'invoice_date',
            'due_date', 'payment_terms_days', 'is_overdue', 'days_overdue',
            'invoice_type',
            'partner', 'partner_name', 'partner_is_active',
            'deal', 'deal_ref',
            'shipment', 'shipment_number', 'shipment_name', 'shipment_label',
            'clearance',
            'currency', 'currency_code', 'exchange_rate',
            'subtotal', 'discount_amount',
            'tax_rate', 'tax_amount', 'tax_type',
            'shipping_cost', 'shipping_included',
            'grand_total',
            'payment_type',
            'cash_or_bank_account', 'cash_or_bank_account_name', 'cash_or_bank_account_code',
            'attached_cash_amount', 'attached_cash_account',
            # local_payments_json / conversion_metadata_json: dropped in P-D-8.
            # `to_representation` still emits the keys in the JSON payload from
            # the landed-cost live payload, but they are no longer model fields.
            # firestore_id: dropped in P-K-3 (migration 0042).
            'status', 'status_display', 'notes',
            'receipt_status', 'receipt_status_display', 'is_local',
            'receipt_progress',
            'source_document',
            'amount_paid', 'remaining_balance', 'pending_payment_total',
            'payment_status', 'payment_status_display', 'import_payment',
            'supplier_balance_current', 'supplier_balance_before_invoice',
            'supplier_balance_after_invoice', 'payment_details',
            'fees_total', 'payable_total', 'supplier_payable_total',
            'cash_paid', 'applied_credit', 'returns_total', 'net_payable', 'refunded_total',
            'return_settlement', 'returns_allocated', 'due_from_supplier',
            'supplier_invoice_number', 'factory_name',
            'is_posted', 'is_return', 'original_invoice', 'original_invoice_number',
            'return_mode', 'ship_goods_on_post',
            'journal', 'journal_id_display',
            'is_archive_locked', 'archive_lock_reason',
            'items', 'fees', 'cheques',
            'quote_images', 'quote_pdfs',
            'created_at', 'updated_at', 'created_by',
        ]
        list_serializer_class = ArchiveLockListSerializer
        # T-INTENT: حقلا النيّة النقدية للقراءة فقط هنا — تُكتب من نقطة
        # `attach-payment/` وحدها كي تبقى دلالة الاستبدال في مكان واحد
        # (مرآة `SalesInvoice`).
        read_only_fields = ['id', 'is_posted', 'is_return', 'original_invoice',
                            'return_mode', 'ship_goods_on_post',
                            'journal', 'created_at', 'updated_at', 'receipt_status',
                            'attached_cash_amount', 'attached_cash_account']

    def get_is_archive_locked(self, obj) -> bool:
        return _archive_lock_reason(self, obj) is not None

    def get_archive_lock_reason(self, obj):
        return _archive_lock_reason(self, obj)

    def get_is_local(self, obj):
        """فاتورة محلية = غير مستوردة (بلا صفقة/شحنة/تخليص) — قابلة للاستلام للمخزن."""
        return not (obj.deal_id or obj.shipment_id or obj.clearance_id)

    def get_receipt_progress(self, obj):
        """«استُلم X من Y — باقي Z» بالأرقام، بلا فتح تقرير آخر.

        الأعداد نصوصٌ كبقية الكميات في هذا العقد (Decimal لا يُسلسَل إلى JSON
        بأمانة float). المحلية والدولية سواء — الدولية تُستلَم من فاتورتها أيضاً.
        """
        s = purchase_invoice_receipt_summary(obj)
        return {
            'ordered': str(s['ordered']),
            'received': str(s['received']),
            'remaining': str(s['remaining']),
            'lines_total': s['lines_total'],
            'lines_remaining': s['lines_remaining'],
        }

    def get_source_document(self, obj):
        """المستند الأب: طلبية شراء أو عرض سعر محوَّل مباشرةً — بالرقم والمعرّف.

        الطلبية المولودة من عرض تحمل جدّها في `origin_*`، فيصل المستخدم إلى
        العرض الذي بدأ السلسلة بنقرة واحدة بدل تتبّعه يدوياً.
        """
        order = getattr(obj, 'source_purchase_order', None)
        if order is not None:
            return {
                'kind': 'order',
                'id': order.id,
                'number': order.order_number,
                'origin_kind': 'quotation' if order.quotation_id else None,
                'origin_id': order.quotation_id,
                'origin_number': (
                    order.quotation.quotation_number if order.quotation_id else None
                ),
            }
        if obj.source_quotation_id:
            return {
                'kind': 'quotation',
                'id': obj.source_quotation_id,
                'number': obj.source_quotation.quotation_number,
                'origin_kind': None,
                'origin_id': None,
                'origin_number': None,
            }
        return None

    def get_quote_images(self, obj):
        return read_document_images(obj.tenant_id, 'purchase_invoices', obj.id)

    def get_quote_pdfs(self, obj):
        return read_document_pdfs(obj.tenant_id, 'purchase_invoices', obj.id)

    def _computed_amount_paid(self, obj) -> Decimal:
        return purchase_invoice_payment_summary(obj)['amount_paid']

    @staticmethod
    def _fees_total(obj) -> Decimal:
        return purchase_invoice_payment_summary(obj)['fees_total']

    def _payable_total(self, obj) -> Decimal:
        return purchase_invoice_payment_summary(obj)['payable_total']

    def get_fees_total(self, obj):
        return str(self._fees_total(obj))

    def get_payable_total(self, obj):
        return str(self._payable_total(obj))

    def get_supplier_payable_total(self, obj):
        from logistics.services import purchase_invoice_supplier_payable
        try:
            return str(purchase_invoice_supplier_payable(obj, warn_unaccrued=False))
        except Exception:
            # عطبٌ في حساب الحصص لا يُسقط التفصيل: أساسُ الملخّص المعتاد.
            logger.exception('supplier payable failed invoice=%s', obj.pk)
            return str(self._payable_total(obj))

    def get_amount_paid(self, obj):
        return str(self._computed_amount_paid(obj))

    def get_remaining_balance(self, obj):
        return str(purchase_invoice_payment_summary(obj)['remaining_balance'])

    def get_pending_payment_total(self, obj):
        return str(purchase_invoice_payment_summary(obj)['pending_payment_total'])

    def get_payment_status(self, obj):
        return purchase_invoice_payment_summary(obj)['payment_status']

    def get_payment_status_display(self, obj):
        return purchase_invoice_payment_summary(obj)['payment_status_display']

    def get_cash_paid(self, obj):
        return str(purchase_invoice_payment_summary(obj)['cash_paid'])

    def get_applied_credit(self, obj):
        return str(purchase_invoice_payment_summary(obj)['applied_credit'])

    def get_returns_total(self, obj):
        return str(purchase_invoice_payment_summary(obj)['returns_total'])

    def get_net_payable(self, obj):
        return str(purchase_invoice_payment_summary(obj)['net_payable'])

    def get_refunded_total(self, obj):
        return str(purchase_invoice_payment_summary(obj)['refunded_total'])

    def get_return_settlement(self, obj):
        data = purchase_return_settlement(obj)
        if data is None:
            return None
        return {
            'total': str(data['total']),
            'allocated': str(data['allocated']),
            'refunded': str(data['refunded']),
            'open_balance': str(data['open_balance']),
            'status': data['status'],
        }

    def get_returns_allocated(self, obj):
        if getattr(obj, 'is_return', False):
            return '0.00'
        return str(purchase_invoice_returns_allocated(obj))

    def get_due_from_supplier(self, obj):
        return str(purchase_invoice_due_from_supplier(obj))

    def get_import_payment(self, obj):
        payload = _import_payment_payload(obj)
        if payload:
            # التفصيل وحده (لا القائمة): التكلفة النهائية لكل وحدة.
            from logistics.domain.import_settlement import import_invoice_unit_costs
            try:
                unit_costs = import_invoice_unit_costs(obj, _import_display_payment(obj))
            except Exception:
                logger.exception('import unit costs failed invoice=%s', obj.pk)
            else:
                payload['unit_costs'] = [
                    {k: (str(v) if isinstance(v, Decimal) else v) for k, v in u.items()}
                    for u in unit_costs
                ]
        return payload

    def get_is_overdue(self, obj) -> bool:
        """T-DUE: «متأخرة» بُعدٌ فوق حالة الدفع لا قيمةٌ رابعة فيها."""
        return document_overdue_state(
            obj.due_date,
            _display_remaining(obj, purchase_invoice_payment_summary(obj)['remaining_balance']),
        )['is_overdue']

    def get_days_overdue(self, obj) -> int:
        return document_overdue_state(
            obj.due_date,
            _display_remaining(obj, purchase_invoice_payment_summary(obj)['remaining_balance']),
        )['days_overdue']

    def _balance_summary(self, obj):
        # T-PCTX — **تقريبٌ لا يطابق كشف الحساب؛ لا تعرضه على أنه «قبل/بعد».**
        # `document_partner_balance_summary` يطرح «المتبقّي» من رصيد **اليوم**،
        # وكلا الأساسين خاطئ للفاتورة المرحّلة: قيدها يدائن الذمم بكامل الإجمالي
        # (الدفع قيدٌ منفصل) فالمسدَّدةُ بالكامل تُظهر أثراً صفرياً وهي ليست
        # كذلك؛ ومرساتُه اليومُ لا موضعُ الفاتورة زمنياً. الجواب الصحيح في
        # `GET /api/logistics/purchase-invoices/{id}/supplier-ledger/` — من
        # `partner_account_statement` نفسه الذي يبني كشف الحساب. الحقلان باقيان
        # لعقد الـAPI وحده. (نفس قرار جانب البيع حرفياً — والمرآة التي كانت
        # موثَّقةً كديْنٍ في `docs/modules/sales.md` أُغلقت بهذه النقطة.)
        summary = purchase_invoice_payment_summary(obj)
        remaining = summary['remaining_balance']
        # الدولية غير المرحّلة: ملخّص المورد يقيسها بإجماليها المحمَّل (لا قيد يحدّد
        # حصّته بعد)، فمتبقّيه يضمّ ما للوكيل والمخلّص والناقل. رصيد المورد يُحسب
        # بحصّته وحده — المرحّلة تقرؤها من قيدها أصلاً.
        data = None if obj.is_posted else _import_display_payment(obj)
        if data:
            remaining = data['components']['supplier']['remaining']
        return document_partner_balance_summary(
            getattr(obj, 'supplier_balance', 0),
            remaining,
            obj.exchange_rate,
            is_posted=obj.is_posted,
            direction=-1 if obj.is_return else 1,
        )

    def get_supplier_balance_before_invoice(self, obj):
        return str(self._balance_summary(obj)['balance_before'])

    def get_supplier_balance_after_invoice(self, obj):
        return str(self._balance_summary(obj)['balance_after'])

    def get_payment_details(self, obj):
        details = []
        for payment in obj.supplier_payments.all():
            details.append({
                'source': 'supplier_payment',
                'id': payment.id,
                'payment_date': payment.payment_date,
                'amount': str(payment.amount),
                'currency_code': payment.currency.Code,
                'exchange_rate': str(payment.exchange_rate),
                'cash_or_bank_account_name': payment.cash_or_bank_account.name,
                'is_posted': payment.is_posted,
                'journal': payment.journal_id,
                'notes': payment.notes or '',
            })
        for payment in obj.payments.all():
            details.append({
                'source': 'purchase_invoice_payment',
                'id': payment.id,
                'payment_date': payment.payment_date,
                'amount': str(payment.amount),
                'currency_code': payment.currency.Code,
                'exchange_rate': str(payment.exchange_rate),
                'cash_or_bank_account_name': payment.cash_or_bank_account.name,
                'is_posted': payment.is_posted,
                'journal': payment.journal_id,
                'notes': payment.notes or '',
            })
        return sorted(details, key=lambda row: (row['payment_date'], row['id']), reverse=True)

    def validate(self, attrs):
        payment_type = attrs.get('payment_type') or (
            self.instance.payment_type if self.instance else 'credit'
        )
        cash_acc = attrs.get(
            'cash_or_bank_account',
            self.instance.cash_or_bank_account if self.instance else None,
        )
        if payment_type == 'cash' and not cash_acc:
            raise serializers.ValidationError({
                'cash_or_bank_account': 'الدفع النقدي يتطلب اختيار حساب صندوق/بنك.'
            })
        # نمط «بدون» في إعدادات الشراء: لا تُخزَّن أرقام تسلسلية على البنود إطلاقاً
        # — إلا بندَ منتجٍ مفروضٍ بسياسة كفالة (#233، `effective_serial_mode`).
        from core.tenant_utils import get_tenant
        from inventory.serials import strip_serials_when_off

        request = self.context.get('request')
        tenant = get_tenant(request) if request is not None else None
        if tenant is not None and attrs.get('items'):
            strip_serials_when_off(attrs['items'], tenant.TenantID, 'purchase')
        # T-DUE: الاستحقاق يُشتقّ من مهلة السداد حين لا يُكتب صراحةً — والصريح
        # مقدَّمٌ دائماً فلا يمحو حفظٌ لاحق تاريخاً كتبه المستخدم بيده.
        invoice_date = attrs.get('invoice_date') or getattr(self.instance, 'invoice_date', None)
        terms = attrs.get(
            'payment_terms_days', getattr(self.instance, 'payment_terms_days', None))
        due = attrs.get('due_date', getattr(self.instance, 'due_date', None))
        resolved = resolve_due_date(invoice_date, due, terms)
        if resolved != due:
            attrs['due_date'] = resolved
        return attrs

    def get_cheques(self, obj):
        return [
            {
                'id': c.id,
                'cheque_number': c.cheque_number,
                'bank_name': c.bank_name,
                'amount': str(c.amount),
                'status': c.status,
                'direction': c.direction,
                'due_date': c.due_date.isoformat() if c.due_date else None,
                'issue_date': c.issue_date.isoformat() if c.issue_date else None,
                'payee_name': c.payee_name,
                'notes': c.notes,
            }
            for c in obj.cheques.all()
        ]

    @staticmethod
    def _attach_item_extensions(instance, data):
        from core.hooks import purchase_line_extension_reads

        rows = data.get('items')
        if not rows:
            return
        reads = purchase_line_extension_reads(instance.tenant_id, instance.items.all())
        if not reads:
            return
        for row in rows:
            payload = reads.get(row.get('id'))
            if payload:
                row['extensions'] = payload

    def to_representation(self, instance):
        data = super().to_representation(instance)
        self._attach_item_extensions(instance, data)
        if getattr(instance, 'is_posted', False):
            return data
        try:
            from logistics.landed_cost import (
                compute_live_purchase_invoice_read_payload,
                _json_friendly_value,
            )
        except Exception:
            return data
        live = compute_live_purchase_invoice_read_payload(instance)
        if not live:
            return data
        conv = live.get('conversion_metadata_json')
        if isinstance(conv, dict):
            data['conversion_metadata_json'] = _json_friendly_value(conv)
        for k in ('subtotal', 'shipping_cost'):
            if k in live and live[k] is not None:
                data[k] = _json_friendly_value(live[k])
        try:
            live_subtotal = Decimal(str(data.get('subtotal') or 0))
            live_shipping = Decimal(str(data.get('shipping_cost') or 0))
            # عمولات الحوالات خارج الأساس: مصروفٌ بنكي في قيد الدفعة
            # (`payment_posting.build_usd_payment_journal`)، وتُحمَّل على التكلفة برسمٍ
            # دائنه «مصاريف بنكية وعمولات» — نفس ما يحسبه الترحيل وإعادة حساب التكلفة
            # (`landed_cost`) والشاشة. الرسوم «ضمن أساس الضريبة» تُضاف للأساس وحده.
            from logistics.services import purchase_invoice_vat_base_fees_total

            vat_base = max(
                Decimal('0'),
                live_subtotal - Decimal(str(instance.discount_amount or 0))
                + live_shipping,
            )
            if instance.tax_type == 'amount':
                live_tax = Decimal(str(instance.tax_amount or 0))
            else:
                live_tax = (
                    (vat_base + purchase_invoice_vat_base_fees_total(instance))
                    * Decimal(str(instance.tax_rate or 0)) / Decimal('100')
                ).quantize(Decimal('0.01'))
            live_grand = (vat_base + live_tax).quantize(Decimal('0.01'))
            live_payable = (live_grand + self._fees_total(instance)).quantize(Decimal('0.01'))
            live_net_payable = max(
                (live_payable - Decimal(str(data.get('returns_total') or 0))).quantize(Decimal('0.01')),
                Decimal('0.00'),
            )
            paid = min(Decimal(str(data.get('amount_paid') or 0)), live_payable)
            remaining = (live_payable - paid).quantize(Decimal('0.01'))
            payment_status = (
                'paid' if live_payable > 0 and paid >= live_payable - Decimal('0.01')
                else 'partially_paid' if paid > 0
                else 'unpaid'
            )
            data['tax_amount'] = _json_friendly_value(live_tax)
            data['grand_total'] = _json_friendly_value(live_grand)
            data['payable_total'] = str(live_payable)
            data['net_payable'] = str(live_net_payable)
            data['amount_paid'] = str(paid.quantize(Decimal('0.01')))
            data['remaining_balance'] = str(remaining)
            data['payment_status'] = payment_status
            data['payment_status_display'] = {
                'paid': 'مدفوعة',
                'partially_paid': 'مدفوعة جزئياً',
                'unpaid': 'غير مدفوعة',
            }[payment_status]
        except (ArithmeticError, TypeError, ValueError):
            logger.exception('Failed to reconcile live purchase invoice totals invoice=%s', instance.pk)
        live_lp = live.get('local_payments_json')
        stored_lp = data.get('local_payments_json')
        if isinstance(live_lp, dict):
            # live يعيد فقط ما يبنيه landed cost (رسوم تخليص مخصصة…) — لا يمسّ بنود الضرائب/الرسوم الإضافية
            # التي يحررها المستخدم؛ استبدال كامل كان يمحو taxesAndFeesLines بعد كل GET.
            base = dict(stored_lp) if isinstance(stored_lp, dict) else {}
            merged = {**base}
            for k, v in live_lp.items():
                if k in ('taxesAndFeesLines', 'taxes_and_fees_lines'):
                    continue
                merged[k] = v
            data['local_payments_json'] = _json_friendly_value(merged)
        if live.get('shipping_included') is not None:
            data['shipping_included'] = bool(live['shipping_included'])
        live_items = live.get('items') or []
        by_key = {}
        for row in live_items:
            key = (str(row.get('product') or ''), str(row.get('name') or '').strip())
            by_key[key] = row
        for it in data.get('items') or []:
            key = (str(it.get('product') or ''), str(it.get('name') or '').strip())
            row = by_key.get(key)
            if not row:
                continue
            if row.get('landed_unit_price_ils') is not None:
                it['landed_unit_price_ils'] = _json_friendly_value(row['landed_unit_price_ils'])
            if row.get('landed_line_total_ils') is not None:
                it['landed_line_total_ils'] = _json_friendly_value(row['landed_line_total_ils'])
        return data

    @staticmethod
    def _bind_import_expense_account(invoice, fee_data):
        """رسوم الفاتورة الدولية: اسم الرسم يحدّد حسابه تحت «53 مصاريف الاستيراد».

        الضمان هنا على الخادم لا في الواجهة: ربط الواجهة يحدث عند الخروج من خانة
        الاسم فقط، فلو رُحّلت الفاتورة قبل حفظ ذلك الربط بقي الرسم على الحساب
        الافتراضي (5307) وظهر الأستاذ العام للحساب الجديد فارغاً. نحصر إعادة الربط
        بالحساب الافتراضي/الفارغ حتى لا نلغي حساباً اختاره المستخدم عمداً.
        """
        if invoice.invoice_type != PurchaseInvoice.INVOICE_TYPE_INTERNATIONAL:
            return fee_data
        description = str(fee_data.get('description') or '').strip()
        if not description:
            return fee_data
        current = fee_data.get('expense_account')
        current_code = str(getattr(current, 'code', '') or '')
        if current is not None and current_code != '5307':
            return fee_data
        from accounting.services import resolve_import_expense_account
        account, created = resolve_import_expense_account(invoice.tenant_id, description)
        if account is None:
            return fee_data
        if current is None or account.pk != getattr(current, 'pk', None):
            logger.info(
                'purchase invoice fee bound to import expense account invoice=%s '
                'fee=%s account=%s created=%s',
                invoice.pk, description, account.code, created,
            )
        fee_data['expense_account'] = account
        return fee_data

    @staticmethod
    def _capitalize_import_fee(invoice, fee_data):
        """رسم الدولية تكلفة بضاعة دائماً (`services.import_invoice_capitalizes_all`)."""
        from logistics.services import import_invoice_capitalizes_all

        if import_invoice_capitalizes_all(invoice) and not fee_data.get('capitalize_to_inventory'):
            fee_data = dict(fee_data)
            fee_data['capitalize_to_inventory'] = True
        return fee_data

    @staticmethod
    def _bind_import_fee_credit_account(invoice, fee_data):
        """رسم الدولية دائنُه حسابُه هو: ذمّةٌ باسمه (`services.import_fee_credit_account`)
        — تُحسب من الاسم في كل حفظ، فتغيير الاسم ينقل الدائن معه. الجهة الصريحة تبقى."""
        if fee_data.get('credit_partner') is not None:
            return fee_data
        from logistics.services import import_fee_credit_account

        account = import_fee_credit_account(invoice, fee_data.get('description'))
        if account is not None:
            fee_data = dict(fee_data)
            fee_data['credit_account'] = account
        return fee_data

    @staticmethod
    def _guard_fee_credit_party(invoice, fee_data):
        from logistics.services import fee_credit_party_error

        error = fee_credit_party_error(fee_data, invoice)
        if error:
            raise serializers.ValidationError(
                {'fees': f"الرسم «{fee_data.get('description') or ''}»: {error}"})

    @staticmethod
    def _normalize_fee_amount(invoice, fee_data):
        calculation_type = fee_data.get(
            'calculation_type', PurchaseInvoiceFee.CALCULATION_AMOUNT,
        )
        if 'calculation_value' in fee_data:
            calculation_value = Decimal(str(fee_data.get('calculation_value') or 0))
        else:
            calculation_value = Decimal(str(fee_data.get('amount') or 0))
        percentage_basis = fee_data.get(
            'percentage_basis', PurchaseInvoiceFee.BASIS_GOODS,
        )
        if calculation_type == PurchaseInvoiceFee.CALCULATION_PERCENTAGE:
            if percentage_basis == PurchaseInvoiceFee.BASIS_AFTER_MAIN_VAT:
                basis = Decimal(str(invoice.grand_total or 0))
            else:
                basis = max(
                    Decimal('0'),
                    Decimal(str(invoice.subtotal or 0))
                    - Decimal(str(invoice.discount_amount or 0))
                    + Decimal(str(invoice.shipping_cost or 0)),
                )
            amount = (basis * calculation_value / Decimal('100')).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP,
            )
        else:
            calculation_type = PurchaseInvoiceFee.CALCULATION_AMOUNT
            percentage_basis = PurchaseInvoiceFee.BASIS_GOODS
            amount = calculation_value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        fee_data['calculation_type'] = calculation_type
        fee_data['calculation_value'] = calculation_value
        fee_data['percentage_basis'] = percentage_basis
        fee_data['amount'] = amount
        return fee_data

    def _write_item_extensions(self, invoice, item, extensions):
        """يمرّر امتدادات السطر إلى كتّابها المسجَّلين — داخل معاملة الحفظ."""
        from core.hooks import write_purchase_line_extensions

        request = self.context.get('request')
        write_purchase_line_extensions(
            invoice.tenant_id, item, extensions, getattr(request, 'user', None),
        )

    def create(self, validated_data):
        items_data = validated_data.pop('items', [])
        fees_data = validated_data.pop('fees', [])
        # كلٌّ لا يتجزّأ: خطأ تحقّقٍ في امتداد سطرٍ يُسقط الفاتورة لا يتركها ناقصة.
        with transaction.atomic():
            invoice = PurchaseInvoice.objects.create(**validated_data)
            for item_data in items_data:
                item_data = dict(item_data)
                extensions = item_data.pop('extensions', None)
                # معرّفٌ في حمولة إنشاء لا معنى له (بندٌ من فاتورة أخرى أو مفتاح
                # مفروض) — يُسقَط بدل أن يُكتب pk بعينه.
                item_data.pop('id', None)
                item = PurchaseInvoiceItem.objects.create(invoice=invoice, **item_data)
                self._write_item_extensions(invoice, item, extensions)
            for fee_data in fees_data:
                fee_data = self._bind_import_fee_credit_account(invoice, fee_data)
                fee_data = self._capitalize_import_fee(invoice, fee_data)
                self._guard_fee_credit_party(invoice, fee_data)
                fee_data = self._normalize_fee_amount(invoice, fee_data)
                fee_data = self._bind_import_expense_account(invoice, fee_data)
                PurchaseInvoiceFee.objects.create(
                    invoice=invoice, tenant=invoice.tenant, **fee_data,
                )
        if fees_data:
            logger.info('purchase invoice fees created invoice=%s count=%s', invoice.pk, len(fees_data))
        return invoice

    # الحقول التي يعتمد عليها سند الاستلام: غيّرها بعد الاستلام ⇒ الدفتر
    # والمخزن يقولان شيئاً والفاتورة شيئاً آخر.
    def _guard_received_items(self, instance, existing, items_data, kept_ids):
        """بندٌ استُلمت بضاعته مُجمَّد فيما يعتمد عليه سند الاستلام.

        الحركة المخزنية سُجّلت بمنتجه وسعره، والوحدات المُرقَّمة تجسّدت به —
        فحذفه أو إنقاص كميته عن المستلَم أو تبديل منتجه/سعره/أرقامه يفصل
        الفاتورة عن أثرها الفعلي. الباقي (الملاحظات، الوصف، بنود جديدة،
        زيادة الكمية) يبقى مسموحاً: الاستلام الجزئي حالة مشروعة.
        """
        # «كم استُلم» قاعدةٌ واحدة في النظام (`purchase_item_receipt_quantities`)
        # — لا نسخة سابعة منها هنا.
        errors = []
        for item in existing.values():
            received = purchase_item_receipt_quantities(item)[1]
            if received > 0 and item.id not in kept_ids:
                errors.append(
                    f'البند «{item.name}» استُلم منه {received.normalize()} — لا يُحذف.'
                )
        for item_id, data in items_data:
            item = existing.get(item_id)
            if item is None:
                continue
            received = purchase_item_receipt_quantities(item)[1]
            if received <= 0:
                continue
            label = f'«{item.name}»'
            if 'quantity' in data and Decimal(str(data['quantity'] or 0)) < received:
                errors.append(
                    f'كمية البند {label} أقل من المستلَم ({received.normalize()}).'
                )
            if 'product' in data and getattr(data['product'], 'pk', None) != item.product_id:
                errors.append(f'لا يُغيَّر منتج بندٍ استُلمت بضاعته {label}.')
            if 'unit_price' in data and (
                Decimal(str(data['unit_price'] or 0)) != Decimal(str(item.unit_price or 0))
            ):
                errors.append(
                    f'لا يُغيَّر سعر بندٍ استُلمت بضاعته {label} — '
                    'تكلفته دخلت المخزون والدفاتر.'
                )
            if 'serials' in data and (
                [str(x) for x in (data['serials'] or [])]
                != [str(x) for x in (item.serials or [])]
            ):
                errors.append(f'لا تُعدَّل أرقام بندٍ استُلمت وحداته {label}.')
        if errors:
            logger.info(
                'purchase invoice item edit rejected — received lines invoice=%s errors=%s',
                instance.pk, len(errors),
            )
            raise serializers.ValidationError(
                {'detail': '؛ '.join(errors) + ' ' + RECEIVED_DOC_WARNING},
            )

    def _sync_items(self, instance, items_data):
        """مطابقة البنود بالمعرّف — لا حذفٌ وإعادة إنشاء.

        الحذف الشامل كان يُصفّر `received_quantity` (حقل للقراءة فقط فلا يعود
        في الحمولة) ويُسقط أسطر الإرسالية بالـCASCADE (`GoodsReceiptLine.item`)
        بينما تبقى حركات المخزون — فتصير الإرسالية بلا أسطر لا يقدر
        `void_goods_receipt` على عكسها. المطابقة بالمعرّف تُبقي الاثنين.

        بندٌ بمعرّف = تعديل في مكانه · بلا معرّف = جديد · غائبٌ عن الحمولة =
        يُحذف. معرّفٌ من فاتورة أخرى يُرفض بدل أن يُنشئ بنداً صامتاً.
        """
        existing = {it.id: it for it in instance.items.all()}
        normalized = []
        kept_ids = set()
        for raw in items_data:
            data = dict(raw)
            item_id = data.pop('id', None)
            extensions = data.pop('extensions', None)
            if item_id is not None:
                item_id = int(item_id)
                if item_id not in existing:
                    raise serializers.ValidationError(
                        {'detail': f'البند {item_id} لا ينتمي لهذه الفاتورة.'},
                    )
                # مرتان بالمعرّف نفسه = سطرٌ يبتلع الآخر بصمت لا سطران.
                if item_id in kept_ids:
                    raise serializers.ValidationError(
                        {'detail': f'البند {item_id} مكرَّر في الحمولة.'},
                    )
                kept_ids.add(item_id)
            normalized.append((item_id, data, extensions))

        self._guard_received_items(
            instance, existing, [(i, d) for i, d, _ in normalized], kept_ids,
        )

        # المزامنة كلٌّ لا يتجزّأ: فشلٌ في المنتصف كان يترك فاتورةً نصف مُعدَّلة.
        with transaction.atomic():
            # مرتجع إرسالية ملغى على بندٍ سيُحذف (PROTECT) يُفكّ ربطه فيبقى سجلاً تاريخياً؛
            # وغير الملغى يرفض الحذف بالاسم بدل 500.
            from logistics.services import detach_void_goods_returns_from_invoice
            removed_ids = [i for i in existing if i not in kept_ids]
            if removed_ids:
                try:
                    detach_void_goods_returns_from_invoice(
                        tenant_id=instance.tenant_id, item_ids=removed_ids,
                    )
                except DjangoValidationError as ve:
                    raise serializers.ValidationError(
                        {'detail': ve.messages[0] if ve.messages else str(ve)},
                    )
            # الحذف قبل الكتابة: «السطر N» في رسائل امتدادات السطر يُعدّ البنود الباقية.
            for item_id, item in existing.items():
                if item_id not in kept_ids:
                    item.delete()
            for item_id, data, extensions in normalized:
                if item_id is None:
                    item = PurchaseInvoiceItem.objects.create(invoice=instance, **data)
                else:
                    item = existing[item_id]
                    for attr, value in data.items():
                        setattr(item, attr, value)
                    item.save()
                self._write_item_extensions(instance, item, extensions)

    def update(self, instance, validated_data):
        items_data = validated_data.pop('items', None)
        fees_data = validated_data.pop('fees', None)
        # خطأ امتدادٍ في سطرٍ يُسقط التعديل كلَّه — رأس الفاتورة والرسوم معه.
        with transaction.atomic():
            for attr, value in validated_data.items():
                setattr(instance, attr, value)
            instance.save()

            if items_data is not None:
                self._sync_items(instance, items_data)

            if fees_data is not None:
                instance.fees.all().delete()
                for fee_data in fees_data:
                    fee_data = self._bind_import_fee_credit_account(instance, fee_data)
                    fee_data = self._capitalize_import_fee(instance, fee_data)
                    self._guard_fee_credit_party(instance, fee_data)
                    fee_data = self._normalize_fee_amount(instance, fee_data)
                    fee_data = self._bind_import_expense_account(instance, fee_data)
                    PurchaseInvoiceFee.objects.create(
                        invoice=instance, tenant=instance.tenant, **fee_data,
                    )
                logger.info('purchase invoice fees replaced invoice=%s count=%s', instance.pk, len(fees_data))

        return instance
