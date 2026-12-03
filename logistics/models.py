from decimal import Decimal

from django.core.validators import MinValueValidator, MaxValueValidator
from django.db import models
from tenants.models import Tenant, Currency
from partners.models import Partner
from inventory.models import Product
from inventory.serials import SERIAL_MODE_CHOICES, SERIAL_MODE_OFF
from accounting.models import Account, JournalHeader
from django.contrib.auth.models import User
from core.base_models import SoftDeleteMixin, TimeStampMixin


class SupplierQuotation(SoftDeleteMixin, models.Model):
    SCOPE_LOCAL = 'local'
    SCOPE_IMPORT = 'import'
    SCOPE_CHOICES = [
        (SCOPE_LOCAL, 'Local purchase'),
        (SCOPE_IMPORT, 'Import'),
    ]

    STATUS_DRAFT = 'draft'
    STATUS_SENT = 'sent'
    # T-OFFERSTATE: «بانتظار معلومات» و«قيد المناقشة» كانتا حالتين في الواجهة
    # تُسقَطان كلتاهما على `sent` — فما يختاره المستخدم داخل العرض لا يظهر في
    # القائمة. صارتا حالتين حقيقيتين كي تكون الحالة المعروضة هي المخزَّنة.
    STATUS_PENDING_INFO = 'pending_info'
    STATUS_UNDER_DISCUSSION = 'under_discussion'
    STATUS_ACCEPTED = 'accepted'
    STATUS_REJECTED = 'rejected'
    STATUS_EXPIRED = 'expired'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CONVERTED = 'converted'
    STATUS_CHOICES = [
        (STATUS_DRAFT, 'Draft'),
        (STATUS_SENT, 'Sent'),
        (STATUS_PENDING_INFO, 'Pending info'),
        (STATUS_UNDER_DISCUSSION, 'Under discussion'),
        (STATUS_ACCEPTED, 'Accepted'),
        (STATUS_REJECTED, 'Rejected'),
        (STATUS_EXPIRED, 'Expired'),
        (STATUS_CANCELLED, 'Cancelled'),
        (STATUS_CONVERTED, 'Converted'),
    ]

    # ISSUE #122: مَن كتب هذا الرقم؟ المورّدُ بنفسه على رابطه الخاص، أم موظّفُنا
    # عنه بعد مكالمة. **حقلٌ صريحٌ لا استنتاجٌ من `created_by IS NULL`** — ذاك
    # يعمل اليوم صدفةً (مسارُ الرابط لا يمرّر مُنشئاً) ويكذب أوّلَ مرّةٍ يُنشئ
    # فيها مسارٌ ثالثٌ عرضاً. والعمودان ليسا سواءً في الثقة عند المقارنة.
    #
    # مواصفة #147 (المرحلة 3أ): وصل المسارُ الثالث فعلاً — ردٌّ من رابطٍ عامٍّ
    # لمجهولٍ لا مستقبِلٍ مسجَّل (`PublicSupplierQuoteRequest`)، معتمَدٌ يدوياً
    # قبل أن يصير `SupplierQuotation`. **ليس `supplier_link`**: ذاك يفترض
    # مستقبِلاً معروفاً سلفاً بحساب مورّد (`PurchaseRFQRecipient.supplier`
    # NOT NULL) وثقته أعلى — أمّا هذا فاسمٌ كتبه غريبٌ بنفسه ولم نتحقّق منه
    # إلا بموافقة المالك على الاعتماد. دمجهما في قيمةٍ واحدة كان يمحو الفرق
    # الذي بُني الحقل من أجله أصلاً.
    ENTRY_SUPPLIER_LINK = 'supplier_link'
    ENTRY_MANUAL = 'manual'
    ENTRY_PUBLIC_LINK = 'public_link'
    ENTRY_SOURCE_CHOICES = [
        (ENTRY_SUPPLIER_LINK, 'سعّره المورّد'),
        (ENTRY_MANUAL, 'أُدخل عنه'),
        (ENTRY_PUBLIC_LINK, 'من رابط عام'),
    ]

    id = models.AutoField(primary_key=True, db_column='SupplierQuotationID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='supplier_quotations',
    )
    quotation_number = models.CharField(max_length=50, db_column='QuotationNumber')
    # ISSUE #112 §١: الطلبية الأمّ التي وردَ منها هذا العرض — اختياريّ. العروضُ
    # المستقلّة القائمة اليوم (وغداً) تبقى صحيحة بلا ربط؛ لا هجرة بيانات.
    rfq = models.ForeignKey(
        'PurchaseRFQ', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='PurchaseRFQID', related_name='quotations',
    )
    scope = models.CharField(
        max_length=10, choices=SCOPE_CHOICES, default=SCOPE_LOCAL, db_column='Scope',
    )
    # T-DRAFTPARTY: عرض السعر مستند **استكشاف** — يُكتب قبل أن يُقرَّر المورد.
    # فإجبار اختيار مورد مسجَّل كان يخلق مورداً وهمياً في دفتر الشركاء لكل عرض
    # لم يُقبل. الآن: مورد مسجَّل **أو** اسم مبدئي نصّي، ويُنشأ الشريك الحقيقي
    # لحظةَ التحويل إلى صفقة/طلبية/فاتورة لا قبلها.
    supplier = models.ForeignKey(
        Partner, on_delete=models.PROTECT, db_column='SupplierID',
        related_name='supplier_quotations', null=True, blank=True,
    )
    supplier_draft_name = models.CharField(
        max_length=200, blank=True, default='', db_column='SupplierDraftName',
        help_text='اسم مورد مبدئي غير مسجَّل — يُنشأ كشريك عند التحويل فقط',
    )
    quotation_date = models.DateField(db_column='QuotationDate')
    valid_until = models.DateField(null=True, blank=True, db_column='ValidUntil')
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default=STATUS_DRAFT, db_column='Status',
    )
    currency = models.ForeignKey(
        Currency, on_delete=models.PROTECT, db_column='CurrencyID',
        related_name='supplier_quotations',
    )
    exchange_rate = models.DecimalField(
        max_digits=18, decimal_places=6, default=1, db_column='ExchangeRate',
    )
    subtotal = models.DecimalField(
        max_digits=18, decimal_places=2, default=0, db_column='Subtotal',
    )
    discount_amount = models.DecimalField(
        max_digits=18, decimal_places=2, default=0, db_column='DiscountAmount',
    )
    tax_rate = models.DecimalField(
        max_digits=10, decimal_places=4, default=0, db_column='TaxRate',
    )
    tax_amount = models.DecimalField(
        max_digits=18, decimal_places=2, default=0, db_column='TaxAmount',
    )
    grand_total = models.DecimalField(
        max_digits=18, decimal_places=2, default=0, db_column='GrandTotal',
    )
    shipping_cost_estimate = models.DecimalField(
        max_digits=18, decimal_places=2, default=0, db_column='ShippingCostEstimate',
    )
    is_shipping_included = models.BooleanField(
        default=False, db_column='IsShippingIncluded',
    )
    incoterms = models.CharField(max_length=10, default='FOB', db_column='Incoterms')
    shipping_method = models.CharField(
        max_length=50, default='Sea', db_column='ShippingMethod',
    )
    payment_method = models.CharField(
        max_length=50, default='T/T', db_column='PaymentMethod',
    )
    production_days = models.PositiveIntegerField(default=0, db_column='ProductionDays')
    delivery_days = models.PositiveIntegerField(default=0, db_column='DeliveryDays')
    total_cbm = models.DecimalField(
        max_digits=10, decimal_places=3, default=0, db_column='TotalCBM',
    )
    total_weight_kg = models.DecimalField(
        max_digits=10, decimal_places=3, default=0, db_column='TotalWeightKg',
    )
    order_name = models.CharField(
        max_length=200, blank=True, default='', db_column='OrderName',
    )
    order_description = models.TextField(
        blank=True, default='', db_column='OrderDescription',
    )
    notes = models.TextField(blank=True, default='', db_column='Notes')
    # ── T-IMPOFFER: مصدر العرض وقرار الملاءمة ──
    # رابط علي بابا يُنقل إلى `LogisticsDeal.alibaba_link` عند التحويل، فمصدر
    # التسعير يبقى موصولاً بالصفقة لا مقطوعاً عند حدود المستند.
    alibaba_link = models.CharField(
        max_length=500, blank=True, default='', db_column='AlibabaLink',
        help_text='رابط المنتج/المورد على علي بابا أو منصّة المصدر',
    )
    supplier_contact = models.CharField(
        max_length=100, blank=True, default='', db_column='SupplierContact',
        help_text='رقم التواصل مع مندوب المورد لهذا العرض',
    )
    # تفصيل الحالة: إلزامي عند «غير ملائم» (لماذا) وعند «بانتظار معلومات»
    # (بانتظار ماذا) — يُتحقَّق في المُسلسِل. حالةٌ بلا تفصيلها لا تعلّم أحداً
    # شيئاً عند مراجعتها بعد شهر.
    decision_reason = models.CharField(
        max_length=500, blank=True, default='', db_column='DecisionReason',
        help_text='تفصيل الحالة: سبب عدم الملاءمة أو ما يُنتظَر وصوله',
    )
    # ملفات العرض كما وصلت من المورد (PDF/صور) — روابط مستضافة، لا محتوى.
    attachments = models.JSONField(
        default=list, blank=True, db_column='Attachments',
        help_text='[{name,url,type,size}] لملفات عرض السعر المرفوعة',
    )
    # T-OFFERSTATE: دفتر ملاحظات مؤرَّخ بدل `notes` النص الواحد الذي يُدهس عند كل
    # تعديل. نفس نمط `attachments` (JSON على المستند) — والتاريخ يُختم في الخادم.
    notes_log = models.JSONField(
        default=list, blank=True, db_column='NotesLog',
        help_text='[{text,at,by}] ملاحظات العرض المؤرَّخة، الأقدم أولاً',
    )
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')
    updated_at = models.DateTimeField(auto_now=True, db_column='UpdatedAt')
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='CreatedBy_UserID', related_name='created_supplier_quotations',
    )
    # ISSUE #122: أطولُ قيمةٍ `supplier_link` (١٣ حرفاً) والعمود ٢٠ — العمود
    # الأضيقُ من قيمته يُلغي القيد بصمتٍ على MySQL وSQLite لا تكشفه.
    entry_source = models.CharField(
        max_length=20, choices=ENTRY_SOURCE_CHOICES, default=ENTRY_MANUAL,
        db_column='EntrySource',
        help_text='مصدر إدخال العرض: سعّره المورّد على رابطه، أم أُدخل عنه',
    )
    # ISSUE #133 غ٣ (مواصفة #130 §١): ملاحظةُ المورّد **العامّة** على الطلبية
    # كلّها — بجانب ملاحظة كلّ سطر (`SupplierQuotationLine.supplier_note`
    # أدناه). المورّدُ قد يردّ على الطلبية ككلّ («لا نورّد لهذه المنطقة»)، ولا
    # موضع لذلك في سطر. تُكتب حصراً من `logistics.services.submit_rfq_supplier_quote`
    # (رابط المورّد العام) — للقراءة فقط في `SupplierQuotationSerializer`
    # الداخليّ، نفس قفل `SupplierQuotationLine.supplier_note`. `TextField` لا
    # `CharField`: عمودٌ قصير يُلغي القيد بصمتٍ على MySQL ولا يكشفه SQLite
    # (نفس عطل `doc_type`/`ActivityLog.action` الموثَّق في `docs/modules/docshare.md`).
    general_note = models.TextField(blank=True, default='', db_column='GeneralNote')

    class Meta:
        db_table = 'supplier_quotations'
        ordering = ['-quotation_date', '-id']
        # P1-4 (استدراك مراجعة الجلسة): كان ضمن قائمة «logistics بلا فهارس» في
        # التدقيق وسقط من الدفعة الأولى — نفس نمط الصفقات/الشحنات.
        indexes = [
            models.Index(fields=['tenant', 'status', '-quotation_date'],
                         name='idx_sq_tenant_status'),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['tenant', 'scope', 'quotation_number'],
                name='uniq_supplier_quote_no_scope',
            ),
            models.CheckConstraint(
                condition=models.Q(exchange_rate__gt=0),
                name='supplier_quote_rate_gt_zero',
            ),
            models.CheckConstraint(
                condition=models.Q(discount_amount__gte=0),
                name='supplier_quote_discount_gte_zero',
            ),
            models.CheckConstraint(
                condition=models.Q(tax_rate__gte=0),
                name='supplier_quote_tax_gte_zero',
            ),
            models.CheckConstraint(
                condition=models.Q(shipping_cost_estimate__gte=0),
                name='supplier_quote_shipping_gte_zero',
            ),
            # T-DRAFTPARTY: العرض بلا مورد **وبلا** اسم مبدئي مستندٌ بلا طرف.
            models.CheckConstraint(
                condition=(
                    models.Q(supplier__isnull=False)
                    | ~models.Q(supplier_draft_name='')
                ),
                name='supplier_quote_has_party',
            ),
        ]

    def __str__(self):
        return self.quotation_number


class SupplierQuotationLine(models.Model):
    id = models.AutoField(primary_key=True, db_column='SupplierQuotationLineID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='supplier_quotation_lines',
    )
    quotation = models.ForeignKey(
        SupplierQuotation, on_delete=models.CASCADE, db_column='SupplierQuotationID',
        related_name='lines',
    )
    # ISSUE #122: بندُ الطلبية الأبّ الذي يُسعّره هذا السطر — نَسَبٌ صريح.
    # كانت المصفوفةُ (`comparison/`) تطابق بـ`seq`، وهي مطابقةٌ تكذب لحظةَ يُحذف
    # بندٌ من عرضٍ يُحرَّر بحرّية فتُرقَّم البقيةُ من جديد: سعرُ الصنف الثاني
    # يظهر تحت الثالث ولا شيء في الشاشة يقول ذلك. فارغٌ في العروض المستقلّة
    # (بلا طلبية) وفي الصفوف السابقة لهذه التذكرة — و`comparison/` تسقط عليها
    # إلى `seq` كما كانت.
    rfq_line = models.ForeignKey(
        'PurchaseRFQLine', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='PurchaseRFQLineID', related_name='quotation_lines',
    )
    # T-DRAFTPARTY: بند بلا منتج مسجَّل — الاسم النصّي (`name_snapshot`) يكفي داخل
    # العرض، ويُنشأ المنتج الحقيقي عند التحويل فقط. عرضُ سعرٍ لم يُقبل لا يجوز أن
    # يترك منتجات وهمية في فهرس المنتجات.
    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, db_column='ProductID',
        related_name='supplier_quotation_lines', null=True, blank=True,
    )
    seq = models.PositiveIntegerField(default=1, db_column='Seq')
    name_snapshot = models.CharField(max_length=255, blank=True, default='', db_column='NameSnapshot')
    description_line = models.TextField(blank=True, default='', db_column='DescriptionLine')
    quantity = models.DecimalField(max_digits=18, decimal_places=3, db_column='Quantity')
    # ISSUE #113 (مواصفة #108 §٤): وحدة القياس عمودٌ في **الطلبية والعرض** معاً.
    # ورقةٌ تقول «١٠» ولا تقول «١٠ ماذا» تدعو المورد أن يُسعّر الصندوق بدل
    # الحبّة — ولا يُكتشَف الفرق إلّا عند الاستلام. نفس حقل `PurchaseRFQLine`
    # اسماً وطولاً كي ينتقل بين المستندين بلا ترجمة.
    unit_of_measure = models.CharField(
        max_length=20, blank=True, default='', db_column='UnitOfMeasure',
        help_text='وحدة قياس البند — حبّة/صندوق/كرتون… كي يعرف المورد ما يُسعّره',
    )
    unit_price = models.DecimalField(max_digits=18, decimal_places=4, db_column='UnitPrice')
    line_total = models.DecimalField(
        max_digits=18, decimal_places=2, default=0, db_column='LineTotal',
    )
    # ISSUE #133 غ٣ (مواصفة #130 §١): ملاحظتان لا حقلٌ واحد — دمجُهما هو
    # بعينه محو الأصل. `supplier_note` نصّ المورّد نفسه على هذا البند —
    # يُكتب حصراً من `logistics.services.submit_rfq_supplier_quote` (رابط
    # المورّد العام) ويُقفل بعده أمام أيّ مسارٍ داخليّ: للقراءة فقط في
    # `SupplierQuotationLineSerializer`، ومحرِّرُ العروض ينقله حرفياً بين
    # حذف السطور وإعادة إنشائها (`SupplierQuotationSerializer.update`) بدل أن
    # يفقده. «خلّي ملاحظاته زي ما هي» — عند خلافٍ يكون الدليل.
    supplier_note = models.TextField(blank=True, default='', db_column='SupplierNote')
    # تعليقنا نحن على ردّ المورّد — منفصلٌ بنيوياً بكاتبه وتاريخه، يظهر في
    # الشاشة فقط ولا يخرج إلى أيّ سطحٍ عام (مصفوفة المقارنة، الطباعة).
    internal_note = models.TextField(blank=True, default='', db_column='InternalNote')
    internal_note_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='InternalNoteBy_UserID', related_name='+',
    )
    internal_note_at = models.DateTimeField(
        null=True, blank=True, db_column='InternalNoteAt',
    )

    class Meta:
        db_table = 'supplier_quotation_lines'
        ordering = ['seq', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['quotation', 'seq'], name='uniq_supplier_quote_line_seq',
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0),
                name='supplier_quote_line_qty_gt_zero',
            ),
            models.CheckConstraint(
                condition=models.Q(unit_price__gte=0),
                name='supplier_quote_line_price_gte_zero',
            ),
            # T-DRAFTPARTY: بند بلا منتج يلزمه اسم — وإلا فهو سطر بلا معنى.
            models.CheckConstraint(
                condition=(
                    models.Q(product__isnull=False)
                    | ~models.Q(name_snapshot='')
                ),
                name='supplier_quote_line_named',
            ),
        ]

    def __str__(self):
        return f'{self.quotation.quotation_number} / {self.seq}'


class PurchaseOrder(SoftDeleteMixin, models.Model):
    STATUS_DRAFT = 'draft'
    STATUS_CONFIRMED = 'confirmed'
    STATUS_CONVERTED = 'converted'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = [
        (STATUS_DRAFT, 'مسودة'),
        (STATUS_CONFIRMED, 'مؤكدة'),
        (STATUS_CONVERTED, 'محوّلة إلى فاتورة'),
        (STATUS_CANCELLED, 'ملغاة'),
    ]

    id = models.AutoField(primary_key=True, db_column='PurchaseOrderID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='purchase_orders',
    )
    order_number = models.CharField(max_length=50, db_column='OrderNumber')
    supplier = models.ForeignKey(
        Partner, on_delete=models.PROTECT, db_column='SupplierID',
        related_name='purchase_orders',
    )
    # ISSUE #112: OneToOne → ForeignKey — الترسية المجزّأة (بندٌ من موردٍ وبندٌ
    # من آخر) تحتاج أن ينتج عن عرضٍ واحدٍ أكثر من طلبية/فاتورة بنيوياً؛ التنفيذ
    # نفسه خارج هذه المرحلة لكن القيد يُرفع الآن لأن رفعه لاحقاً هجرةٌ على جدولٍ
    # ممتلئ. `related_name='local_order'` بقي كما هو — الاستدعاء صار `.first()`
    # لا وصولاً مباشراً (`logistics/services.py`, `serializers/procurement.py`).
    quotation = models.ForeignKey(
        SupplierQuotation, on_delete=models.PROTECT, null=True, blank=True,
        db_column='SupplierQuotationID', related_name='local_order',
    )
    invoice = models.OneToOneField(
        'PurchaseInvoice', on_delete=models.PROTECT, null=True, blank=True,
        db_column='PurchaseInvoiceID', related_name='source_purchase_order',
    )
    order_date = models.DateField(db_column='OrderDate')
    expected_delivery_date = models.DateField(
        null=True, blank=True, db_column='ExpectedDeliveryDate',
    )
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default=STATUS_DRAFT, db_column='Status',
    )
    currency = models.ForeignKey(
        Currency, on_delete=models.PROTECT, db_column='CurrencyID',
        related_name='purchase_orders',
    )
    exchange_rate = models.DecimalField(
        max_digits=18, decimal_places=6, default=1, db_column='ExchangeRate',
    )
    subtotal = models.DecimalField(
        max_digits=18, decimal_places=2, default=0, db_column='Subtotal',
    )
    discount_amount = models.DecimalField(
        max_digits=18, decimal_places=2, default=0, db_column='DiscountAmount',
    )
    tax_rate = models.DecimalField(
        max_digits=10, decimal_places=4, default=0, db_column='TaxRate',
    )
    tax_amount = models.DecimalField(
        max_digits=18, decimal_places=2, default=0, db_column='TaxAmount',
    )
    grand_total = models.DecimalField(
        max_digits=18, decimal_places=2, default=0, db_column='GrandTotal',
    )
    shipping_cost = models.DecimalField(
        max_digits=18, decimal_places=2, default=0, db_column='ShippingCost',
    )
    is_shipping_included = models.BooleanField(
        default=False, db_column='IsShippingIncluded',
    )
    shipping_method = models.CharField(
        max_length=50, blank=True, default='', db_column='ShippingMethod',
    )
    payment_method = models.CharField(
        max_length=50, blank=True, default='', db_column='PaymentMethod',
    )
    delivery_days = models.PositiveIntegerField(default=0, db_column='DeliveryDays')
    notes = models.TextField(blank=True, default='', db_column='Notes')
    cancel_reason = models.TextField(blank=True, default='', db_column='CancelReason')
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')
    updated_at = models.DateTimeField(auto_now=True, db_column='UpdatedAt')
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='CreatedBy_UserID', related_name='created_purchase_orders',
    )

    class Meta:
        db_table = 'purchase_orders'
        ordering = ['-order_date', '-id']
        # P1-4 (استدراك مراجعة الجلسة): نفس استدراك SupplierQuotation.
        indexes = [
            models.Index(fields=['tenant', 'status', '-order_date'],
                         name='idx_po_tenant_status'),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['tenant', 'order_number'],
                name='uniq_purchase_order_number',
            ),
            models.CheckConstraint(
                condition=models.Q(exchange_rate__gt=0),
                name='purchase_order_rate_gt_zero',
            ),
            models.CheckConstraint(
                condition=models.Q(discount_amount__gte=0),
                name='purchase_order_discount_gte_zero',
            ),
            models.CheckConstraint(
                condition=models.Q(tax_rate__gte=0),
                name='purchase_order_tax_gte_zero',
            ),
            models.CheckConstraint(
                condition=models.Q(shipping_cost__gte=0),
                name='purchase_order_shipping_gte_zero',
            ),
        ]

    def __str__(self):
        return self.order_number


class PurchaseOrderLine(models.Model):
    id = models.AutoField(primary_key=True, db_column='PurchaseOrderLineID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='purchase_order_lines',
    )
    order = models.ForeignKey(
        PurchaseOrder, on_delete=models.CASCADE, db_column='PurchaseOrderID',
        related_name='lines',
    )
    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, db_column='ProductID',
        related_name='purchase_order_lines',
    )
    seq = models.PositiveIntegerField(default=1, db_column='Seq')
    name_snapshot = models.CharField(
        max_length=255, blank=True, default='', db_column='NameSnapshot',
    )
    description_line = models.TextField(
        blank=True, default='', db_column='DescriptionLine',
    )
    quantity = models.DecimalField(max_digits=18, decimal_places=3, db_column='Quantity')
    unit_price = models.DecimalField(
        max_digits=18, decimal_places=4, db_column='UnitPrice',
    )
    line_total = models.DecimalField(
        max_digits=18, decimal_places=2, default=0, db_column='LineTotal',
    )

    class Meta:
        db_table = 'purchase_order_lines'
        ordering = ['seq', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['order', 'seq'], name='uniq_purchase_order_line_seq',
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0),
                name='purchase_order_line_qty_gt_zero',
            ),
            models.CheckConstraint(
                condition=models.Q(unit_price__gte=0),
                name='purchase_order_line_price_gte_zero',
            ),
        ]

    def __str__(self):
        return f'{self.order.order_number} / {self.seq}'


# ── ISSUE #112 — دورة الشراء: طلبيةٌ بلا سعر تسبق عرض المورّد ───────────────
# `SupplierQuotation` = ردّ المورد؛ الناقص كان الأبّ الذي يجمع الردود على
# قائمة أصنافٍ وكمياتٍ واحدة. مواصفة #108 §1، قرارا #92 و#106.

class PurchaseRFQ(SoftDeleteMixin, models.Model):
    """طلبية (طلب عروض أسعار) — أصنافٌ وكمياتٌ بلا أيّ سعر، تخرج لعدّة موردين."""

    SCOPE_LOCAL = SupplierQuotation.SCOPE_LOCAL
    SCOPE_IMPORT = SupplierQuotation.SCOPE_IMPORT
    SCOPE_CHOICES = SupplierQuotation.SCOPE_CHOICES

    STATUS_DRAFT = 'draft'
    STATUS_SENT = 'sent'
    STATUS_AWARDED = 'awarded'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = [
        (STATUS_DRAFT, 'مسودة'),
        (STATUS_SENT, 'مُرسَلة'),
        (STATUS_AWARDED, 'مُرساة'),
        (STATUS_CANCELLED, 'ملغاة'),
    ]

    id = models.AutoField(primary_key=True, db_column='PurchaseRFQID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='purchase_rfqs',
    )
    # ISSUE #112 §الترقيم: الرقم يُخصَّص عند **أوّل إرسال** لا عند الإنشاء —
    # مسودّةٌ مهجورة لا يجوز أن تحرق رقماً (الزيادة في `TenantBook` لا تُعكَس).
    # لذلك `NULL` لا `''`: قيد الفرادة أدناه يسمح بعدّة `NULL` (نفس نمط
    # `Tenant.store_slug` و`TenantBook.branch`) بينما فراغٌ متكرّر كان سيصطدم
    # بالقيد من أوّل مسودّة ثانية.
    rfq_number = models.CharField(
        max_length=50, null=True, blank=True, default=None, db_column='RfqNumber',
    )
    scope = models.CharField(
        max_length=10, choices=SCOPE_CHOICES, default=SCOPE_LOCAL, db_column='Scope',
    )
    rfq_date = models.DateField(db_column='RfqDate')
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default=STATUS_DRAFT, db_column='Status',
    )
    reply_deadline = models.DateField(
        null=True, blank=True, db_column='ReplyDeadline',
        help_text='مهلة ردّ الموردين — اختيارية',
    )
    notes = models.TextField(blank=True, default='', db_column='Notes')
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')
    updated_at = models.DateTimeField(auto_now=True, db_column='UpdatedAt')
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='CreatedBy_UserID', related_name='created_purchase_rfqs',
    )

    class Meta:
        db_table = 'purchase_rfqs'
        ordering = ['-rfq_date', '-id']
        indexes = [
            models.Index(fields=['tenant', 'status', '-rfq_date'],
                         name='idx_rfq_tenant_status'),
        ]
        constraints = [
            # NULL متعدد مسموح (مسودّات بلا رقم بعد) — الفرادة تسري على الأرقام
            # المخصَّصة فعلاً وحدها.
            models.UniqueConstraint(
                fields=['tenant', 'rfq_number'], name='uniq_purchase_rfq_number',
            ),
        ]

    def __str__(self):
        return self.rfq_number or f'RFQ-draft-{self.pk}'


class PurchaseRFQLine(models.Model):
    """بند الطلبية: صنفٌ وكميةٌ ووحدةُ قياسٍ — بلا سعرٍ إلزاميّ وبلا كودِ HS.

    كودُ HS غائبٌ عمداً (قرار المالك في #108 §4): مورّدٌ يُسعّر لا يُسأل عن
    الرمز الجمركي — مكانه الصفقة والتخليص.
    """

    id = models.AutoField(primary_key=True, db_column='PurchaseRFQLineID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='purchase_rfq_lines',
    )
    rfq = models.ForeignKey(
        PurchaseRFQ, on_delete=models.CASCADE, db_column='PurchaseRFQID',
        related_name='lines',
    )
    # نفس نمط `SupplierQuotationLine.product`: بند بلا منتج مسجَّل — الاسم
    # النصّي يكفي داخل الطلبية، ويُنشأ المنتج الحقيقي عند التحويل فقط إن وُجد.
    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, db_column='ProductID',
        related_name='purchase_rfq_lines', null=True, blank=True,
    )
    seq = models.PositiveIntegerField(default=1, db_column='Seq')
    name_snapshot = models.CharField(max_length=255, blank=True, default='', db_column='NameSnapshot')
    specs = models.TextField(blank=True, default='', db_column='Specs')
    quantity = models.DecimalField(max_digits=18, decimal_places=3, db_column='Quantity')
    unit_of_measure = models.CharField(
        max_length=20, blank=True, default='', db_column='UnitOfMeasure',
        help_text='وحدة قياس البند — حبّة/صندوق/كرتون… كي يعرف المورد ما يُسعّره',
    )
    # ISSUE #112 §١: رقمٌ **داخليّ** يُعبَّأ تلقائياً من «أقلّ سعر» ويعدّله
    # المالك بحرّية — ولا يخرج إلى أيّ سطحٍ خارجيّ (رابط المورد/الطباعة/Excel)
    # إطلاقاً. فارغٌ حين لا شراءَ سابق.
    estimated_price = models.DecimalField(
        max_digits=18, decimal_places=4, null=True, blank=True,
        db_column='EstimatedPrice',
        help_text='سعرٌ تقديريٌّ داخليّ — لا يُرسَل للمورّد أبداً',
    )

    class Meta:
        db_table = 'purchase_rfq_lines'
        ordering = ['seq', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['rfq', 'seq'], name='uniq_purchase_rfq_line_seq',
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0),
                name='purchase_rfq_line_qty_gt_zero',
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(estimated_price__isnull=True)
                    | models.Q(estimated_price__gte=0)
                ),
                name='purchase_rfq_line_est_price_gte_zero',
            ),
            # بند بلا منتج مسجَّل يلزمه اسم — وإلا فهو سطر بلا معنى.
            models.CheckConstraint(
                condition=(
                    models.Q(product__isnull=False)
                    | ~models.Q(name_snapshot='')
                ),
                name='purchase_rfq_line_named',
            ),
        ]

    def __str__(self):
        return f'{self.rfq_id} / {self.seq}'


class PurchaseRFQRecipient(models.Model):
    """مورّدٌ واحد أُرسلت إليه الطلبية — ورابطه الخاص وعرضه المتولّد إن ردّ."""

    id = models.AutoField(primary_key=True, db_column='PurchaseRFQRecipientID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='purchase_rfq_recipients',
    )
    rfq = models.ForeignKey(
        PurchaseRFQ, on_delete=models.CASCADE, db_column='PurchaseRFQID',
        related_name='recipients',
    )
    supplier = models.ForeignKey(
        Partner, on_delete=models.PROTECT, db_column='SupplierID',
        related_name='rfq_recipients',
    )
    # ISSUE #112 §5 (تمهيداً — سلكه الفعلي في تذكرة لاحقة): الرابط الخاص لهذا
    # المورّد وحده. `SET_NULL`: إبطال/حذف الرابط في `docshare` لا يجوز أن يمسّ
    # سجلّ «أُرسلت لهذا المورّد» نفسه.
    share = models.ForeignKey(
        'docshare.DocumentShare', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='DocumentShareID', related_name='rfq_recipients',
    )
    # ردّ هذا المورّد بعينه — عرضٌ واحدٌ لكلّ مستقبِل. `SET_NULL`: حذف العرض
    # (نادر) لا يجوز أن يحذف سجلّ المستقبِل معه.
    quotation = models.OneToOneField(
        SupplierQuotation, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='SupplierQuotationID', related_name='rfq_recipient',
    )
    sent_at = models.DateTimeField(null=True, blank=True, db_column='SentAt')
    replied_at = models.DateTimeField(null=True, blank=True, db_column='RepliedAt')
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')

    class Meta:
        db_table = 'purchase_rfq_recipients'
        ordering = ['id']
        constraints = [
            models.UniqueConstraint(
                fields=['rfq', 'supplier'], name='uniq_purchase_rfq_recipient_supplier',
            ),
        ]

    def __str__(self):
        return f'{self.rfq_id} → {self.supplier_id}'


class PublicSupplierQuoteRequest(models.Model):
    """ردّ مورّدٍ **مجهول** على رابطٍ عامّ لطلبية — مواصفة #147 (المرحلة 3أ).

    مساحةُ انتظار لا كتابٌ للدفاتر: طلبُ أسعارٍ من غريبٍ لا يملك حساب مورّد
    ولا `PurchaseRFQRecipient` (ذاك `supplier` عنده NOT NULL عمداً — لا يُمسّ
    هنا). لا يلمس هذا الصفّ أيّ `Partner` ولا `SupplierQuotation` ولا مصفوفة
    المقارنة إلا بعد موافقة صريحة (`approve_public_quote_request`) — العرضُ
    **يُولَد** عندها، لا يُستنتَج من صفٍّ قائم.

    **صفٌّ جديد لكلّ إرسال، أبداً تحديثٌ لسابقه**: لا نعرف أنّ المرسِل الثاني
    هو الأوّل نفسه (لا حساب يربطهما)، والدهسُ يعني أن غريباً يمحو سعر غريبٍ
    آخر بصمت. تكرارُ الاسم/البريد يُقترَح لا يُدمَج تلقائياً
    (`partners.suggest_partner_matches`) — بشرٌ يقرّر.
    """

    STATUS_PENDING = 'pending'
    STATUS_APPROVED = 'approved'
    STATUS_REJECTED = 'rejected'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'بانتظار المراجعة'),
        (STATUS_APPROVED, 'مقبول'),
        (STATUS_REJECTED, 'مرفوض'),
    ]

    id = models.AutoField(primary_key=True, db_column='PublicSupplierQuoteRequestID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='public_supplier_quote_requests',
    )
    rfq = models.ForeignKey(
        PurchaseRFQ, on_delete=models.CASCADE, db_column='PurchaseRFQID',
        related_name='public_quote_requests',
    )
    # SET_NULL: إبطال الرابط في `docshare` لا يجوز أن يحذف ردّاً وصل فعلاً
    # عبره — نفس منطق `PurchaseRFQRecipient.share` أعلاه.
    share = models.ForeignKey(
        'docshare.DocumentShare', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='DocumentShareID', related_name='public_quote_requests',
    )
    # اسمٌ نصّيٌّ حرّ **كما كُتب** — لا تطبيع للتخزين ولا للعرض. التطبيع
    # (`partners.suggest_partner_matches`) للمطابقة وحدها، لا لتغيير ما كتبه
    # المرسِل عن نفسه.
    supplier_name = models.CharField(max_length=200, db_column='SupplierName')
    supplier_email = models.EmailField(max_length=100, db_column='SupplierEmail')
    supplier_phone = models.CharField(
        max_length=20, blank=True, default='', db_column='SupplierPhone',
    )
    # لا يُكتب في هذه المرحلة إطلاقاً — موجودٌ الآن حتى لا تحتاج ميزة تحقّق
    # البريد لاحقاً (رمزٌ لمرّةٍ واحدة) هجرةً ثانية.
    email_verified_at = models.DateTimeField(
        null=True, blank=True, db_column='EmailVerifiedAt',
    )
    # غيابها = عملة الأساس — نفس اتفاقية `submit_rfq_supplier_quote`.
    currency = models.ForeignKey(
        Currency, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='CurrencyID', related_name='public_supplier_quote_requests',
    )
    general_note = models.TextField(blank=True, default='', db_column='GeneralNote')
    submitted_ip = models.CharField(
        max_length=64, blank=True, default='', db_column='SubmittedIP',
    )
    submitted_at = models.DateTimeField(auto_now_add=True, db_column='SubmittedAt')
    status = models.CharField(
        max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING,
        db_column='Status',
    )
    approved_partner = models.ForeignKey(
        Partner, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='ApprovedPartnerID', related_name='approved_public_quote_requests',
    )
    approved_quotation = models.ForeignKey(
        SupplierQuotation, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='ApprovedSupplierQuotationID',
        related_name='born_from_public_request',
    )
    decided_at = models.DateTimeField(null=True, blank=True, db_column='DecidedAt')
    decided_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='DecidedBy_UserID', related_name='decided_public_quote_requests',
    )

    class Meta:
        db_table = 'public_supplier_quote_requests'
        ordering = ['-submitted_at', '-id']
        indexes = [
            models.Index(fields=['tenant', 'rfq', 'status'],
                         name='idx_pubqr_tenant_rfq_status'),
        ]

    def __str__(self):
        return f'{self.rfq_id} ← {self.supplier_name}'


class PublicSupplierQuoteRequestLine(models.Model):
    """سطرُ سعرٍ واحد على ردّ مجهول — تسعيرٌ جزئيّ مسموح (لا كإجبار
    `submit_rfq_supplier_quote` سعراً لكل بند)."""

    id = models.AutoField(primary_key=True, db_column='PublicSupplierQuoteRequestLineID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='public_supplier_quote_request_lines',
    )
    request = models.ForeignKey(
        PublicSupplierQuoteRequest, on_delete=models.CASCADE,
        db_column='PublicSupplierQuoteRequestID', related_name='lines',
    )
    # SET_NULL: بندُ الطلبية قد يُحذف بعد أن وصل الردّ — والسطر يبقى مقروءاً
    # (`name_snapshot`/`seq_snapshot` أدناه) ولو صار بلا نَسَب، فقط لا يُحوَّل
    # عند الاعتماد.
    rfq_line = models.ForeignKey(
        'PurchaseRFQLine', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='PurchaseRFQLineID', related_name='public_quote_lines',
    )
    # لقطةٌ إلزاميّة لا يكفي عنها الـFK: لو حُذف بند الطلبية بعد وصول هذا
    # الردّ، سعرٌ كتبه إنسانٌ حقيقيّ لا يجوز أن يختفي معه — يبقى السطر ظاهراً
    # بهاتين القيمتين، وغيرَ قابلٍ للتحويل عند الاعتماد فقط (`rfq_line` صار
    # `None`).
    name_snapshot = models.CharField(max_length=255, db_column='NameSnapshot')
    seq_snapshot = models.PositiveIntegerField(db_column='SeqSnapshot')
    unit_price = models.DecimalField(max_digits=18, decimal_places=4, db_column='UnitPrice')
    supplier_note = models.TextField(blank=True, default='', db_column='SupplierNote')

    class Meta:
        db_table = 'public_supplier_quote_request_lines'
        ordering = ['seq_snapshot', 'id']
        constraints = [
            models.CheckConstraint(
                condition=models.Q(unit_price__gte=0),
                name='pub_qr_line_price_gte_zero',
            ),
        ]

    def __str__(self):
        return f'{self.request_id} · {self.name_snapshot}'


#: صفقة الاستيراد بالدولار دائماً (قرار المالك 2026-09-24) — لا حقل عملة على الصفقة
#: (أُزيل في الهجرة 0092): العرضُ من هنا، والترحيلُ من سعر كل دفعة (`payment_posting.py`).
DEAL_CURRENCY_CODE = 'USD'
DEAL_CURRENCY_SYMBOL = '$'


class LogisticsDeal(SoftDeleteMixin, models.Model):
    STATUS_CHOICES = [
        ('Open', 'Open'),
        ('Shipped', 'Shipped'),
        ('Cleared', 'Cleared'),
        ('Closed', 'Closed'),
        ('Cancelled', 'Cancelled'),
    ]

    id = models.AutoField(primary_key=True, db_column='DealID')
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, db_column='TenantID')
    source_quotation = models.OneToOneField(
        SupplierQuotation,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        db_column='SourceQuotationID',
        related_name='import_deal',
    )
    ref_number = models.CharField(max_length=50, db_column='RefNumber')
    partner = models.ForeignKey(Partner, on_delete=models.PROTECT, db_column='PartnerID')
    order_date = models.DateField(db_column='OrderDate')
    total_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0.00, db_column='TotalAmount')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='Open', db_column='Status')
    notes = models.TextField(null=True, blank=True, db_column='Notes')
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, db_column='CreatedBy_UserID')

    # Professional Logistics Fields
    pi_number = models.CharField(max_length=50, null=True, blank=True, db_column='pi_number')
    description = models.CharField(max_length=255, null=True, blank=True, db_column='description')
    short_name = models.CharField(max_length=120, blank=True, default='', db_column='short_name')
    shipping_method = models.CharField(max_length=50, default='Sea', db_column='shipping_method')
    incoterms = models.CharField(max_length=10, default='FOB', db_column='incoterms')
    payment_method = models.CharField(max_length=50, default='T/T', db_column='payment_method')
    production_days = models.IntegerField(default=0, db_column='production_days')
    delivery_days = models.IntegerField(default=0, db_column='delivery_days')
    total_cbm = models.DecimalField(max_digits=10, decimal_places=3, default=0.000, db_column='total_cbm')
    total_weight = models.DecimalField(max_digits=10, decimal_places=3, default=0.000, db_column='total_weight')
    certificates = models.CharField(max_length=255, null=True, blank=True, db_column='certificates')
    shipping_cost_estimate = models.DecimalField(max_digits=18, decimal_places=2, default=0.00, db_column='shipping_cost_estimate')
    discount_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0.00, db_column='discount_amount')
    fees_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=0.00, db_column='fees_percentage')
    is_shipping_included = models.BooleanField(default=False, db_column='is_shipping_included')
    alibaba_link = models.CharField(max_length=500, null=True, blank=True, db_column='alibaba_link')
    
    # Exact Mapping Fields from deal.ts
    price_offer_id = models.CharField(max_length=50, null=True, blank=True, db_column='price_offer_id')
    original_offer_number = models.CharField(max_length=50, null=True, blank=True, db_column='original_offer_number')
    factory_name = models.CharField(max_length=255, null=True, blank=True, db_column='factory_name')
    supplier_invoice_number = models.CharField(max_length=100, null=True, blank=True, db_column='supplier_invoice_number')
    installment_plan_enabled = models.BooleanField(default=False, db_column='installment_plan_enabled')
    current_installment_number = models.IntegerField(null=True, blank=True, db_column='current_installment_number')
    remaining_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0.00, db_column='remaining_amount')
    subtotal = models.DecimalField(max_digits=18, decimal_places=2, default=0.00, db_column='subtotal')
    tax_rate = models.DecimalField(max_digits=10, decimal_places=4, default=0.00, db_column='tax_rate')
    tax_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0.00, db_column='tax_amount')
    tax_type = models.CharField(max_length=20, choices=[('percentage', 'percentage'), ('amount', 'amount')], default='percentage', db_column='tax_type')
    warranty_duration = models.IntegerField(null=True, blank=True, db_column='warranty_duration')
    total_weight_kg = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True, db_column='total_weight_kg')
    shipment_notes = models.TextField(null=True, blank=True, db_column='shipment_notes')
    first_payment_date = models.DateField(null=True, blank=True, db_column='first_payment_date')
    payment_date = models.DateField(null=True, blank=True, db_column='payment_date')
    started_production_at = models.DateField(null=True, blank=True, db_column='started_production_at')

    book_number = models.PositiveIntegerField(
        default=0, db_column='BookNumber',
        help_text='رقم الدفتر. 0 = يدوي. >0 = مسلسل لكل دفتر مستقل.',
    )

    # P-F-3: Aseel header enrichment fields
    transaction_time = models.TimeField(null=True, blank=True, db_column='TransactionTime', help_text='ساعة الصفقة')
    second_date = models.DateField(null=True, blank=True, db_column='SecondDate', help_text='تاريخ ثاني للصفقة')
    licensed_dealer_no = models.CharField(max_length=100, blank=True, default='', db_column='LicensedDealerNo', help_text='رقم المشتغل المرخص للمورد')
    editable = models.BooleanField(default=True, db_column='Editable', help_text='قابل للتعديل')

    # V2 Overhaul Fields
    payment_status = models.CharField(
        max_length=20, 
        choices=[('Unpaid', 'Unpaid'), ('Partially Paid', 'Partially Paid'), ('Fully Paid', 'Fully Paid')],
        default='Unpaid',
        db_column='PaymentStatus'
    )
    order_status = models.CharField(
        max_length=20,
        choices=[
            ('Open', 'Open'),
            ('Manufacturing', 'Manufacturing'),
            ('ReadyToShip', 'ReadyToShip'),
            ('Shipping', 'Shipping'),
            ('Clearance', 'Clearance'),
            ('Delivered', 'Delivered'),
            ('Closed', 'Closed')
        ],
        default='Open',
        db_column='OrderStatus'
    )

    is_posted = models.BooleanField(default=False, db_column='IsPosted')
    journal = models.ForeignKey(JournalHeader, on_delete=models.SET_NULL, null=True, blank=True, db_column='JournalID')

    SHIPPING_WORKFLOW_CHOICES = [
        ('sw_mfg_start', 'Start manufacturing'),
        ('sw_wait_agent_ship', 'Mfg done wait ship to agent'),
        ('sw_wait_intl_ship', 'At agent wait international ship'),
        ('sw_wait_arrival', 'Wait shipment arrival'),
        ('sw_wait_clearance', 'Wait clearance'),
        ('sw_released', 'Released cleared'),
    ]
    shipping_workflow_status = models.CharField(
        max_length=32,
        choices=SHIPPING_WORKFLOW_CHOICES,
        null=True,
        blank=True,
        db_column='shipping_workflow_status',
    )

    # ── Import redesign (M0): single canonical pipeline stage ──
    # One source of truth for "where is this deal in Deal→Shipment→Clearance→
    # Transport→Invoice". Additive for now (backfilled from shipping_workflow_status
    # in M0 data migration); status/order_status become computed read-only props in
    # M3. Transitions go through logistics.domain.stages.advance_deal_stage() which
    # both validates AND writes — no bulk .update() bypass (fixes RC-2/RC-7).
    STAGE_DRAFT = 'draft'
    STAGE_READY_TO_SHIP = 'ready_to_ship'
    STAGE_IN_SHIPMENT = 'in_shipment'
    STAGE_AT_CLEARANCE = 'at_clearance'
    STAGE_IN_TRANSPORT = 'in_transport'
    STAGE_INVOICED = 'invoiced'
    STAGE_CLOSED = 'closed'
    STAGE_CANCELLED = 'cancelled'
    STAGE_CHOICES = [
        (STAGE_DRAFT, 'مسودة'),
        (STAGE_READY_TO_SHIP, 'جاهزة للشحن'),
        (STAGE_IN_SHIPMENT, 'ضمن شحنة'),
        (STAGE_AT_CLEARANCE, 'في التخليص'),
        (STAGE_IN_TRANSPORT, 'نقل محلي'),
        (STAGE_INVOICED, 'محوّلة إلى فاتورة'),
        (STAGE_CLOSED, 'مغلقة'),
        (STAGE_CANCELLED, 'ملغاة'),
    ]
    stage = models.CharField(
        max_length=20, choices=STAGE_CHOICES, null=True, blank=True,
        db_column='Stage',
        help_text='المرحلة القانونية الموحّدة لمسار الاستيراد (M0). تُدار عبر خدمة الانتقالات.',
    )

    class Meta:
        db_table = 'logistics_deals'
        managed = True
        constraints = [
            models.UniqueConstraint(
                fields=['tenant', 'ref_number'],
                name='unique_tenant_deal_ref',
            ),
        ]
        # P1-4 (SCALABILITY_AUDIT §3): جداول اللوجستيات الرئيسية بلا أي فهرس
        # رغم أن قوائمها تفلتر بـ(tenant, status) وترتّب بالتاريخ
        # (logistics/views.py:436-450).
        indexes = [
            models.Index(fields=['tenant', 'status', '-created_at'],
                         name='idx_deal_tenant_status'),
        ]

    # ── State Machine: valid transitions for shipping_workflow_status ──
    # المراحل الثلاث الأولى يدوية بعقد الواجهة («اختيار يدوي للمراحل الثلاث
    # الأولى») — التنقل بينها حر من None أو من بعضها. ما بعدها يتقدم تلقائياً
    # من النظام (ربط شحنة/تخليص/فاتورة) عبر bulk .update().
    MANUAL_WF_STAGES = frozenset({'sw_mfg_start', 'sw_wait_agent_ship', 'sw_wait_intl_ship'})
    VALID_TRANSITIONS = {
        None: ['sw_mfg_start', 'sw_wait_agent_ship', 'sw_wait_intl_ship'],
        'sw_mfg_start': ['sw_wait_agent_ship', 'sw_wait_intl_ship'],
        'sw_wait_agent_ship': ['sw_mfg_start', 'sw_wait_intl_ship'],
        'sw_wait_intl_ship': ['sw_mfg_start', 'sw_wait_agent_ship', 'sw_wait_arrival'],
        'sw_wait_arrival': ['sw_wait_clearance'],
        'sw_wait_clearance': ['sw_released'],
        'sw_released': [],  # terminal state
    }

    def _assert_valid_workflow_transition(self):
        """يرفض الانتقالات غير الصالحة لـ shipping_workflow_status.

        مفروض على مستوى save() (لا clean() فقط) لأن DRF لا يستدعي full_clean
        تلقائياً. التقدّم البرمجي للحالة في signals يستخدم .update() (bulk)
        فيتجاوز هذا الحارس عمداً — نفس نمط حارس القيد المرحّل (I4-02).
        """
        if not self.pk:
            return
        try:
            old = LogisticsDeal.objects.only('shipping_workflow_status').get(pk=self.pk)
        except LogisticsDeal.DoesNotExist:
            return
        old_st = old.shipping_workflow_status
        new_st = self.shipping_workflow_status
        if old_st != new_st:
            allowed = self.VALID_TRANSITIONS.get(old_st, [])
            if new_st not in allowed:
                from django.core.exceptions import ValidationError as DjangoVE
                raise DjangoVE(
                    f"انتقال غير صالح: '{old_st}' → '{new_st}'. "
                    f"المسموح: {allowed or 'لا انتقال (حالة نهائية)'}."
                )

    def clean(self):
        super().clean()
        self._assert_valid_workflow_transition()

    def save(self, *args, **kwargs):
        self._assert_valid_workflow_transition()
        self._reconcile_stage_and_workflow()
        self._sync_legacy_status_fields()
        super().save(*args, **kwargs)

    # ── P-F-4: Status field auto-sync (cache layer over shipping_workflow_status) ──
    #
    # The task6.md plan (P-F-4) suggested converting `status`, `order_status`,
    # `payment_status` to computed @property. A pure @property approach is
    # unsafe in this codebase because:
    #   1. Python's class body makes @property shadow the same-named Field,
    #      breaking Django ORM (`.filter(payment_status=...)`, `.update(...)`).
    #   2. `core/dashboard_api.py` issues 6+ filters/values on `status` and
    #      `payment_status`. `logistics.signals.recalculate_deal_payment_status`
    #      uses `.update(payment_status=...)`. The migrate-from-firebase command
    #      writes to `payment_status` directly. Frontend `SqlDealsPage` reads
    #      both fields from the API response.
    #
    # Safe equivalent: keep the columns as a denormalized cache, but force-sync
    # them from the canonical sources (`shipping_workflow_status` + payments
    # totals) on every save. The columns then function as a write-through cache
    # rather than independent state — same goal as @property (single source of
    # truth) without the breakage. P-F-5 (full column drop) remains optional
    # and deferred to task7 per task6.md's own statement.
    _STATUS_FROM_WORKFLOW = {
        None: 'Open',
        'sw_mfg_start': 'Open',
        'sw_wait_agent_ship': 'Shipped',
        'sw_wait_intl_ship': 'Shipped',
        'sw_wait_arrival': 'Shipped',
        'sw_wait_clearance': 'Cleared',
        'sw_released': 'Closed',
    }
    _ORDER_STATUS_FROM_WORKFLOW = {
        'sw_mfg_start': 'Manufacturing',
        'sw_wait_agent_ship': 'Shipping',
        'sw_wait_intl_ship': 'Shipping',
        'sw_wait_arrival': 'Shipping',
        'sw_wait_clearance': 'Clearance',
        'sw_released': 'Delivered',
    }
    # M3: canonical `stage` derived from the legacy workflow on any save() path, so a
    # manual UI PATCH of shipping_workflow_status keeps `stage` correct. Automated
    # transitions use logistics.domain.stages.advance_deal_stage (which writes both).
    # Kept in sync with logistics.domain.stages.STAGE_FROM_WORKFLOW.
    _STAGE_FROM_WORKFLOW = {
        None: 'draft',
        'sw_mfg_start': 'draft',
        'sw_wait_agent_ship': 'draft',
        'sw_wait_intl_ship': 'ready_to_ship',
        'sw_wait_arrival': 'in_shipment',
        'sw_wait_clearance': 'at_clearance',
        'sw_released': 'invoiced',
    }
    _WORKFLOW_FROM_STAGE = {
        'draft': 'sw_mfg_start',
        'ready_to_ship': 'sw_wait_intl_ship',
        'in_shipment': 'sw_wait_arrival',
        'at_clearance': 'sw_wait_clearance',
        'in_transport': 'sw_wait_clearance',
        'invoiced': 'sw_released',
        'closed': 'sw_released',
        'cancelled': None,
    }

    def _reconcile_stage_and_workflow(self):
        """M3: `stage` and legacy `shipping_workflow_status` are one concept in two
        columns during the additive window. Detect which the caller changed and
        derive the other, so neither entry point clobbers the other:
          - manual UI PATCH writes shipping_workflow_status → _sync derives stage;
          - new code / fixtures write stage → derive the workflow here.
        """
        if not self.pk:
            # New row: an explicit stage with no workflow derives its workflow so the
            # two never disagree (a stage-only fixture would otherwise be reset to draft).
            if self.stage and not self.shipping_workflow_status:
                wf = self._WORKFLOW_FROM_STAGE.get(self.stage)
                if wf is not None:
                    self.shipping_workflow_status = wf
            return
        try:
            old = LogisticsDeal.objects.only('stage', 'shipping_workflow_status').get(pk=self.pk)
        except LogisticsDeal.DoesNotExist:
            return
        sw_changed = old.shipping_workflow_status != self.shipping_workflow_status
        stage_changed = old.stage != self.stage
        if stage_changed and not sw_changed:
            wf = self._WORKFLOW_FROM_STAGE.get(self.stage)
            if wf is not None:
                self.shipping_workflow_status = wf

    def _sync_legacy_status_fields(self):
        """Force status/order_status/payment_status to reflect canonical state.
        Called from save(); also runnable as a one-shot via the migration."""
        # الإلغاء حالة طرفية يضبطها المستخدم صراحةً — الاشتقاق من workflow كان
        # يدوسها بصمت فيبدو زر «إلغاء الصفقة» بلا أثر (task12 T12-A2).
        if self.status != 'Cancelled':
            sw = self.shipping_workflow_status
            derived_status = self._STATUS_FROM_WORKFLOW.get(sw)
            if derived_status is not None:
                self.status = derived_status
            derived_order = self._ORDER_STATUS_FROM_WORKFLOW.get(sw)
            if derived_order is not None:
                self.order_status = derived_order
            # Keep canonical stage aligned unless it already sits at a further
            # terminal stage the workflow map can't express (invoiced/closed set
            # explicitly by the stage service take precedence over the sw mapping).
            derived_stage = self._STAGE_FROM_WORKFLOW.get(sw)
            if derived_stage is not None and self.stage not in ('invoiced', 'closed'):
                self.stage = derived_stage
        else:
            self.stage = 'cancelled'
        # payment_status from remaining_amount (no payment posting required —
        # `recalculate_deal_payment_status` keeps remaining_amount fresh).
        rem = self.remaining_amount if self.remaining_amount is not None else 0
        tot = self.total_amount if self.total_amount is not None else 0
        try:
            from decimal import Decimal
            rem_d = Decimal(str(rem))
            tot_d = Decimal(str(tot))
        except Exception:
            rem_d, tot_d = 0, 0
        if tot_d <= 0:
            self.payment_status = 'Unpaid'
        elif rem_d <= 0:
            self.payment_status = 'Fully Paid'
        elif rem_d < tot_d:
            self.payment_status = 'Partially Paid'
        else:
            self.payment_status = 'Unpaid'

    def __str__(self):
        return f"{self.ref_number} - {self.partner.name}"

class LogisticsPayment(SoftDeleteMixin, models.Model):
    STATUS_CHOICES = [
        ('Pending', 'Pending'),
        ('ClaimUploaded', 'ClaimUploaded'),
        ('Paid', 'Paid'),
        ('Confirmed', 'Confirmed'),
    ]

    id = models.AutoField(primary_key=True, db_column='PaymentID')
    # P1-5 (SCALABILITY_AUDIT): الدفعة كانت بلا حقل شركة إطلاقاً، فالعزل يتم
    # بـ`Q(deal__tenant=…) | Q(shipment__tenant=…)` — ضمّتان وOR يُترجمان عادةً
    # إلى union/scan، على المسار الساخن للداشبورد. الحقل مشتقّ لا مُدخَل:
    # `save()` أدناه يملؤه من الصفقة أو الشحنة، فلا موضع إنشاء يحتاج تعديلاً
    # ولا صفّ جديد يولد بلا مالك.
    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.CASCADE,
        db_column='TenantID',
        null=True,
        blank=True,
        related_name='logistics_payments',
    )
    deal = models.ForeignKey(
        LogisticsDeal,
        on_delete=models.CASCADE,
        related_name='payments',
        db_column='DealID',
        null=True,
        blank=True,
    )
    shipment = models.ForeignKey(
        'LogisticsShipment',
        on_delete=models.CASCADE,
        related_name='agent_payments',
        db_column='LinkedShipmentID',
        null=True,
        blank=True,
    )
    payment_number = models.IntegerField(db_column='PaymentNumber', default=1)
    title = models.CharField(max_length=100, db_column='Title', default='Payment')
    due_date = models.DateField(null=True, blank=True, db_column='DueDate')
    percentage = models.DecimalField(max_digits=5, decimal_places=2, default=0.00, db_column='Percentage')
    amount = models.DecimalField(max_digits=18, decimal_places=2, default=0.00, db_column='Amount')
    amount_local = models.DecimalField(max_digits=18, decimal_places=2, default=0.00, db_column='Amount_Local')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='Pending', db_column='Status')
    claim_doc = models.CharField(max_length=255, null=True, blank=True, db_column='ClaimDoc')
    invoice_doc = models.CharField(max_length=255, null=True, blank=True, db_column='InvoiceDoc')
    transfer_date = models.DateField(null=True, blank=True, db_column='TransferDate')
    confirmation_date = models.DateField(null=True, blank=True, db_column='ConfirmationDate')
    notes = models.TextField(null=True, blank=True, db_column='Notes')
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')

    # Exact Mapping Fields from deal.ts
    # بلا قيمة افتراضية: الـ3.5 الصامتة كانت تُحفظ لكل دفعة لم يُدخَل سعرها (101 من 137
    # على الإنتاج) ثم تُرحَّل بها. NULL = لم يُدخِله أحد ⇒ `build_usd_payment_journal` ترفض.
    usd_to_ils = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True, db_column='usd_to_ils')
    transfer_cost = models.DecimalField(max_digits=18, decimal_places=2, default=0.00, db_column='transfer_cost')
    bank_swift_image = models.CharField(max_length=500, null=True, blank=True, db_column='bank_swift_image')
    supplier_confirmation_image = models.CharField(max_length=500, null=True, blank=True, db_column='supplier_confirmation_image')
    supplier_notes = models.TextField(null=True, blank=True, db_column='supplier_notes')
    confirmed_by_supplier = models.BooleanField(default=False, db_column='confirmed_by_supplier')

    # Accounting Integration
    is_posted = models.BooleanField(default=False, db_column='IsPosted')
    journal = models.ForeignKey('accounting.JournalHeader', on_delete=models.SET_NULL, null=True, blank=True, db_column='JournalID')
    bank_account = models.ForeignKey('accounting.Account', on_delete=models.SET_NULL, null=True, blank=True, db_column='BankAccountID', related_name='payment_bank_entries')
    # معرف مستند الصندوق في Firestore — يُربَط بحساب GL عبر CashBoxLedgerAccount
    cash_box_external_id = models.CharField(max_length=128, null=True, blank=True, db_column='cash_box_external_id')

    class Meta:
        db_table = 'logistics_payments'
        managed = True
        indexes = [
            models.Index(fields=['tenant', 'status'], name='idx_lpay_tenant_status'),
        ]

    def save(self, *args, **kwargs):
        """P1-5: الشركة مشتقّة من الوثيقة الأم، لا يُطلَب من المستدعي تمريرها.

        وضعها هنا لا في كل موضع إنشاء هو ما يجعل الحقل جديراً بالثقة: أي مسار
        كتابة — واجهة، أمر إدارة، اختبار — ينتج صفّاً مملوكاً. وإن غاب الأبوان
        معاً يبقى NULL كما كان (الفلترة الجديدة تستثنيه، وهو ما كان يفعله الـOR
        القديم أصلاً).
        """
        if self.tenant_id is None:
            if self.deal_id:
                self.tenant_id = self.deal.tenant_id
            elif self.shipment_id:
                self.tenant_id = self.shipment.tenant_id
            if self.tenant_id is not None and 'update_fields' in kwargs:
                update_fields = kwargs.get('update_fields')
                # قائمة فارغة = «لا تكتب شيئاً» بعقد Django — إلحاق tenant بها
                # يقلب الحفظ الصوري إلى كتابة فعلية، فلا نتدخل إلا في كتابة قائمة.
                if update_fields:
                    kwargs['update_fields'] = list(set(update_fields) | {'tenant'})
        super().save(*args, **kwargs)

    def __str__(self):
        if self.deal_id:
            return f"{self.title} - {self.deal.ref_number}"
        if self.shipment_id:
            return f"{self.title} - شحنة {self.shipment.shipment_number}"
        return f"{self.title} - #{self.pk}"

class LogisticsDealItem(SoftDeleteMixin, models.Model):
    id = models.AutoField(primary_key=True, db_column='DealItemID')
    deal = models.ForeignKey(LogisticsDeal, on_delete=models.CASCADE, related_name='items', db_column='DealID')
    product = models.ForeignKey(Product, on_delete=models.PROTECT, db_column='ProductID')
    quantity = models.DecimalField(max_digits=18, decimal_places=4, db_column='Quantity')
    unit_price = models.DecimalField(max_digits=18, decimal_places=4, db_column='UnitPrice')
    notes = models.CharField(max_length=255, null=True, blank=True, db_column='Notes')

    seq = models.PositiveSmallIntegerField(null=True, blank=True, db_column='Seq', help_text='مسلسل البند')
    catalog_number = models.CharField(max_length=100, blank=True, default='', db_column='CatalogNumber', help_text='رقم الكتالوج')
    name_snapshot = models.CharField(max_length=255, blank=True, default='', db_column='NameSnapshot', help_text='لقطة اسم المنتج وقت الإدخال')
    description_line = models.CharField(max_length=500, blank=True, default='', db_column='DescriptionLine', help_text='بيان السطر قابل للتعديل')
    unit = models.CharField(max_length=50, blank=True, default='', db_column='Unit', help_text='وحدة القياس (نص حر)')
    warehouse = models.CharField(max_length=100, blank=True, default='', db_column='Warehouse', help_text='المخزن')
    extra_qty = models.DecimalField(max_digits=18, decimal_places=4, null=True, blank=True, db_column='ExtraQty', help_text='الكمية الإضافية')
    batch_number = models.CharField(max_length=100, blank=True, default='', db_column='BatchNumber', help_text='رقم الدفعة')
    serial_number = models.CharField(max_length=100, blank=True, default='', db_column='SerialNumber', help_text='الرقم المسلسل')
    manufacture_number = models.CharField(max_length=100, blank=True, default='', db_column='ManufactureNumber', help_text='رقم التصنيع')
    expiry_date = models.DateField(null=True, blank=True, db_column='ExpiryDate', help_text='تاريخ انتهاء الصلاحية')
    line_currency = models.ForeignKey(Currency, on_delete=models.PROTECT, null=True, blank=True, db_column='LineCurrencyID', help_text='عملة سعر البند')
    line_exchange_rate = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True, db_column='LineExchangeRate', help_text='سعر صرف عملة البند')
    second_date = models.DateField(null=True, blank=True, db_column='SecondDate', help_text='تاريخ ثاني للبند')
    is_taxable = models.BooleanField(default=True, db_column='IsTaxable', help_text='يخضع للضريبة')
    vat_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, db_column='VATPercent', help_text='نسبة الضريبة على البند')
    discount_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, db_column='DiscountPercent', help_text='نسبة الخصم على البند')
    discount_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True, db_column='DiscountAmount', help_text='قيمة الخصم على البند')

    class Meta:
        db_table = 'logistics_deal_items'
        managed = True
    
    @property
    def total_price(self):
        return self.quantity * self.unit_price

class LogisticsShipment(SoftDeleteMixin, models.Model):
    STATUS_CHOICES = [
        ('Pending', 'Pending'),
        ('In-Transit', 'In-Transit'),
        ('Arrived', 'Arrived'),
        ('Clearing', 'Clearing'),
        ('Cleared', 'Cleared'),
    ]

    id = models.AutoField(primary_key=True, db_column='ShipmentID')
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, db_column='TenantID')
    shipment_number = models.CharField(max_length=50, db_column='ShipmentNumber', default='')
    shipping_agent = models.ForeignKey(Partner, on_delete=models.SET_NULL, null=True, db_column='ShippingAgentID', related_name='shipments_as_agent')
    bill_of_lading = models.CharField(max_length=100, null=True, blank=True, db_column='BillOfLading')
    container_number = models.CharField(max_length=100, null=True, blank=True, db_column='ContainerNumber')
    departure_date = models.DateField(null=True, blank=True, db_column='DepartureDate')
    arrival_date = models.DateField(null=True, blank=True, db_column='ArrivalDate')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='Pending', db_column='Status')
    notes = models.TextField(null=True, blank=True, db_column='Notes')

    # Exact Mapping Fields from shipment.ts
    agent_shipment_number = models.CharField(max_length=100, null=True, blank=True, db_column='agent_shipment_number')
    israeli_side_name = models.CharField(max_length=255, null=True, blank=True, db_column='israeli_side_name')
    shipment_name = models.CharField(max_length=255, null=True, blank=True, db_column='shipment_name')
    pricing_method = models.CharField(max_length=50, choices=[('total', 'total'), ('unit', 'unit')], null=True, blank=True, db_column='pricing_method')
    unit_type = models.CharField(max_length=50, choices=[('cbm', 'cbm'), ('weight', 'weight'), ('container', 'container')], null=True, blank=True, db_column='unit_type')

    # ── Import redesign (M0): explicit, manually-chosen freight chargeable unit ──
    # Replaces the implicit pricing_method×unit_type triad (RC-5). The forwarder
    # quotes a rate per CBM *or* per KG — the user picks; the system never infers
    # a "greater-of volumetric vs actual" rule. `container` folds into CBM on
    # backfill. Freight total = rate × Σ(chosen unit), allocated pro-rata.
    CHARGEABLE_CBM = 'cbm'
    CHARGEABLE_KG = 'kg'
    CHARGEABLE_UNIT_CHOICES = [
        (CHARGEABLE_CBM, 'متر مكعب (CBM)'),
        (CHARGEABLE_KG, 'كيلوجرام (KG)'),
    ]
    chargeable_unit = models.CharField(
        max_length=8, choices=CHARGEABLE_UNIT_CHOICES, null=True, blank=True,
        db_column='ChargeableUnit',
        help_text='وحدة تسعير الشحن المختارة يدوياً: CBM أو KG (أساس توزيع الشحن على الصفقات)',
    )
    freight_rate = models.DecimalField(
        max_digits=18, decimal_places=4, null=True, blank=True,
        db_column='FreightRate',
        help_text='سعر الشحن لكل وحدة (CBM أو KG). الإجمالي = السعر × مجموع الوحدة المختارة',
    )
    price_per_unit = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True, db_column='price_per_unit')
    total_shipping_cost_usd = models.DecimalField(max_digits=18, decimal_places=2, default=0.00, db_column='total_shipping_cost_usd')
    total_volume = models.DecimalField(max_digits=10, decimal_places=3, default=0.000, db_column='total_volume')
    total_weight_kg = models.DecimalField(max_digits=10, decimal_places=3, default=0.000, db_column='total_weight_kg')
    # مراحل المسار التفصيلية (مثل الواجهة: agent_warehouse, at_sea, …) — عمود Status يبقى للحالة الخشنة
    shipment_route_status = models.CharField(
        max_length=64, null=True, blank=True, db_column='shipment_route_status'
    )
    remaining_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0.00, db_column='remaining_amount')
    installment_plan_enabled = models.BooleanField(default=False, db_column='installment_plan_enabled')
    shipping_type = models.CharField(max_length=20, choices=[('sea', 'sea'), ('air', 'air')], default='sea', db_column='shipping_type')
    ship_name = models.CharField(max_length=255, null=True, blank=True, db_column='ship_name')
    international_shipping_company = models.CharField(max_length=255, null=True, blank=True, db_column='international_shipping_company')
    bill_of_lading_file = models.CharField(max_length=500, null=True, blank=True, db_column='bill_of_lading_file')
    flight_number = models.CharField(max_length=100, null=True, blank=True, db_column='flight_number')
    airway_bill_number = models.CharField(max_length=100, null=True, blank=True, db_column='airway_bill_number')
    airway_bill_file = models.CharField(max_length=500, null=True, blank=True, db_column='airway_bill_file')
    from_term = models.CharField(max_length=100, null=True, blank=True, db_column='from_term')
    to_term = models.CharField(max_length=100, null=True, blank=True, db_column='to_term')
    imo_number = models.CharField(max_length=100, null=True, blank=True, db_column='imo_number')
    mmsi_number = models.CharField(max_length=100, null=True, blank=True, db_column='mmsi_number')
    tracking_link = models.CharField(max_length=500, null=True, blank=True, db_column='tracking_link')

    # ── M3-T2: Aseel «إرسالية» header fields (mirror sales-invoice M2-T1) ──
    # The Aseel program treats a shipment as an "إرسالية" (incoming) with the
    # same header chrome as invoices. These are independent of the existing
    # KTRA shipment workflow — they coexist as Aseel-side metadata.
    SHIPMENT_TYPE_INVOICE = "invoice"   # إرسالية تتحوّل لفاتورة شراء
    SHIPMENT_TYPE_TRANSPORT = "transport"  # إرسالية نقل فقط (لا تتحوّل لفاتورة)
    SHIPMENT_TYPE_CHOICES = [
        (SHIPMENT_TYPE_INVOICE, "إرسالية فاتورة"),
        (SHIPMENT_TYPE_TRANSPORT, "إرسالية نقل"),
    ]
    book_number = models.PositiveIntegerField(
        default=0, db_column='BookNumber',
        help_text='رقم الدفتر. 0 = يدوي. >0 = مسلسل لكل دفتر مستقل.',
    )
    second_date = models.DateField(
        null=True, blank=True, db_column='SecondDate',
        help_text='تاريخ ثاني لحركة الإرسالية',
    )
    licensed_dealer_no = models.CharField(
        max_length=100, blank=True, default='', db_column='LicensedDealerNo',
        help_text='رقم المشتغل المرخص للمورد/المستورد',
    )
    shipment_type = models.CharField(
        max_length=20, choices=SHIPMENT_TYPE_CHOICES,
        default=SHIPMENT_TYPE_INVOICE, db_column='ShipmentType',
        help_text='نوع الإرسالية (فاتورة → قابلة للتحويل لفاتورة شراء، أو نقل فقط)',
    )
    # D1 (import redesign M6): supplier_address + journal_no_display removed — Aseel
    # header fields with zero code/frontend dependency. transit_journal is KEPT: it is
    # load-bearing (posted-shipment guard in set_freight/remove_deal). Other Aseel
    # fields (shipment_type, vat_statement, subtotal/vat_total/grand_total, second_date,
    # transaction_time, editable, book_number) remain — they are wired into the import
    # wizard and need a coordinated frontend pass before removal.

    # P-F-2: Aseel header enrichment fields
    transaction_time = models.TimeField(null=True, blank=True, db_column='TransactionTime', help_text='ساعة الإرسالية')
    transit_journal = models.ForeignKey(JournalHeader, on_delete=models.SET_NULL, null=True, blank=True, db_column='TransitJournalID', related_name='transit_shipments', help_text='رقم القيد الناشئ من ترحيل الإرسالية')
    editable = models.BooleanField(default=True, db_column='Editable', help_text='قابل للتعديل')
    vat_statement = models.ForeignKey('sales.VatStatement', on_delete=models.SET_NULL, null=True, blank=True, db_column='VatStatementID', related_name='shipments', help_text='كشف الضريبة')
    subtotal = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True, db_column='Subtotal', help_text='المجموع بدون شحن')
    vat_total = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True, db_column='VATTotal', help_text='مجموع الضريبة')
    grand_total = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True, db_column='GrandTotal', help_text='إجمالي الإرسالية')

    # ── استحقاق شحن الوكيل: منفصل تماماً عن الدفع ──────────────────────────
    # قبل هذا كان الوكيل يستقبل مدين الدفعات فقط (بلا دائن مقابل) فيظهر مديناً،
    # وكانت تكلفة الشحن بالشيكل تُشتقّ من الدفعات — فتُضطر لتسجيل دفعة وهمية
    # لمجرد إعطاء النظام سعر صرف. الآن: قيد استحقاق صريح بسعره الخاص.
    freight_exchange_rate = models.DecimalField(
        max_digits=18, decimal_places=6, null=True, blank=True,
        db_column='FreightExchangeRate',
        help_text='سعر صرف الدولار للشيكل المعتمد لاستحقاق شحن الوكيل',
    )
    freight_is_posted = models.BooleanField(
        default=False, db_column='FreightIsPosted',
        help_text='هل رُحّل قيد استحقاق شحن الوكيل؟',
    )
    freight_journal = models.ForeignKey(
        JournalHeader, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='FreightJournalID', related_name='freight_shipments',
        help_text='قيد استحقاق شحن الوكيل (Dr مصاريف الشحن الدولي / Cr ذمم الوكيل)',
    )

    deals = models.ManyToManyField(LogisticsDeal, through='LogisticsShipmentDeal', related_name='shipments')

    class Meta:
        db_table = 'logistics_shipments'
        managed = True
        # P1-4: قائمة الشحنات تفلتر بـ(tenant, status) وترتّب بتاريخ الوصول
        # (logistics/views.py:1363-1405).
        indexes = [
            models.Index(fields=['tenant', 'status', '-arrival_date'],
                         name='idx_shipment_tenant_status'),
        ]

    # ── State Machine: valid transitions for status ──
    # القيم تطابق STATUS_CHOICES حرفياً (In-Transit بشرطة).
    # مفروضة على مستوى save() (وليس clean() فقط) لأن DRF لا يطبّق full_clean.
    VALID_STATUS_TRANSITIONS = {
        None:         ['Pending'],
        'Pending':    ['In-Transit'],
        'In-Transit': ['Arrived'],
        'Arrived':    ['Clearing'],
        'Clearing':   ['Cleared'],
        'Cleared':    [],  # terminal
    }

    def _assert_valid_status_transition(self):
        """يرفض الانتقالات غير الصالحة لحالة الشحنة.

        مفروض على مستوى save() (لا clean() فقط) لأن DRF لا يستدعي full_clean
        تلقائياً. التقدّم البرمجي عبر .update() (bulk) يتجاوزه عمداً.
        """
        if not self.pk:
            return
        try:
            old = LogisticsShipment.objects.only('status').get(pk=self.pk)
        except LogisticsShipment.DoesNotExist:
            return
        old_st = old.status
        new_st = self.status
        if old_st != new_st:
            allowed = self.VALID_STATUS_TRANSITIONS.get(old_st, [])
            if new_st not in allowed:
                from django.core.exceptions import ValidationError as DjangoVE
                raise DjangoVE(
                    f"انتقال غير صالح للشحنة: '{old_st}' → '{new_st}'. "
                    f"المسموح: {allowed or 'لا انتقال (حالة نهائية)'}."
                )

    def clean(self):
        super().clean()
        self._assert_valid_status_transition()

    def save(self, *args, **kwargs):
        self._assert_valid_status_transition()
        if self.shipment_number and self.shipment_number not in ('', 'NEW'):
            return super().save(*args, **kwargs)
        from django.db import transaction
        # القفل يجب أن يبقى مُمسَكاً حتى بعد INSERT، لذا super().save() داخل atomic.
        with transaction.atomic():
            last = (
                LogisticsShipment.objects
                .select_for_update()
                .filter(tenant_id=self.tenant_id)
                .order_by('-id')
                .values_list('id', flat=True)
                .first()
            )
            next_id = (last or 0) + 1
            self.shipment_number = f"SH-{next_id:04d}"
            return super().save(*args, **kwargs)

    def __str__(self):
        return self.shipment_number

    #: حدّ الاسم المشتقّ من الصفقات — يعرّف الشحنة ولا يُغرق عمود الجدول.
    DISPLAY_NAME_LIMIT = 60

    @property
    def display_name(self) -> str:
        """ما هي الشحنة: `shipment_name`، وإلّا وصف صفقاتها المختصر (`short_name` ثم أول
        سطر من `description`، مجموعةً بـ«،»)، وإلّا اسم مورّدها. يقرأ `deals.all()` فتكفيه
        `prefetch_related('deals__partner')` في القوائم."""
        name = (self.shipment_name or '').strip()
        if name or not self.pk:
            return name
        deals = list(self.deals.all())
        parts: list[str] = []
        for deal in deals:
            text = (deal.short_name or '').strip() or next(
                (line.strip() for line in (deal.description or '').splitlines() if line.strip()), '')
            if text and text not in parts:
                parts.append(text)
        if not parts:
            for deal in deals:
                supplier = (getattr(deal.partner, 'name', '') or '').strip()
                if supplier and supplier not in parts:
                    parts.append(supplier)
        joined = '، '.join(parts)
        if len(joined) > self.DISPLAY_NAME_LIMIT:
            joined = joined[:self.DISPLAY_NAME_LIMIT - 1].rstrip() + '…'
        return joined

    @property
    def display_label(self) -> str:
        """«SH-0017 — شحنة رقع»: الوسم الواحد للشاشات والقيود وكشوف الحساب."""
        number = self.shipment_number or f'#{self.pk}'
        name = self.display_name
        return f'{number} — {name}' if name else number

class LogisticsShipmentDeal(models.Model):
    id = models.AutoField(primary_key=True, db_column='LinkID')
    shipment = models.ForeignKey(LogisticsShipment, on_delete=models.CASCADE, db_column='ShipmentID')
    deal = models.ForeignKey(LogisticsDeal, on_delete=models.PROTECT, db_column='DealID')
    allocated_shipping_cost = models.DecimalField(
        max_digits=18, decimal_places=2, default=0.00,
        db_column='AllocatedShippingCostUSD',
        help_text='Share of international shipping (USD) allocated to this deal on the shipment',
    )
    extra_costs = models.DecimalField(
        max_digits=18, decimal_places=2, default=0.00,
        db_column='ExtraCostsUSD',
        help_text='Additional shipment-side costs allocated to this deal (USD)',
    )

    class Meta:
        db_table = 'logistics_shipment_deals'
        managed = True
        unique_together = [['shipment', 'deal']]

def default_clearance_cost_lines():
    return [
        {"label": "ضريبة القيمة المضافة", "amount": 0},
        {"label": "رسوم البيان الجمركي", "amount": 0},
        {"label": "محطة الشحن", "amount": 0},
        {"label": "معالجة التصاريح", "amount": 0},
        {"label": "عمولة المخلص", "amount": 0},
        {"label": 'نظام الجمارك «الجيل الجديد»', "amount": 0},
    ]


class LogisticsClearance(models.Model):
    STATUS_CHOICES = [
        ('Processing', 'Processing'),
        ('Cleared', 'Cleared'),
        ('Hold', 'Hold'),
    ]

    id = models.AutoField(primary_key=True, db_column='ClearanceID')
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, db_column='TenantID')
    shipment = models.OneToOneField(LogisticsShipment, on_delete=models.CASCADE, db_column='ShipmentID', related_name='clearance')
    book_number = models.PositiveIntegerField(
        default=0, db_column='BookNumber',
        help_text='رقم الدفتر. 0 = يدوي. >0 = مسلسل لكل دفتر مستقل.',
    )
    customs_broker = models.ForeignKey(Partner, on_delete=models.SET_NULL, null=True, db_column='CustomsBrokerID', related_name='clearances_as_broker')
    declaration_number = models.CharField(max_length=100, null=True, blank=True, db_column='DeclarationNumber')
    clearance_date = models.DateField(null=True, blank=True, db_column='ClearanceDate')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='Processing', db_column='Status')
    notes = models.TextField(null=True, blank=True, db_column='Notes')

    transaction_time = models.TimeField(null=True, blank=True, db_column='TransactionTime', help_text='ساعة التخليص')
    second_date = models.DateField(null=True, blank=True, db_column='SecondDate', help_text='تاريخ ثاني')
    licensed_dealer_no = models.CharField(max_length=100, blank=True, default='', db_column='LicensedDealerNo', help_text='رقم المشتغل المرخص للمخلّص')
    settlement_invoice_number = models.CharField(max_length=100, blank=True, default='', db_column='SettlementInvoiceNumber', help_text='رقم فاتورة المقاصة')
    # رقم مطالبة المخلّص (فاتورته لنا) — غير رقم فاتورة المقاصة، ويصل غالباً بعد الإفراج
    # فيبقى قابلاً للتعديل بعد ترحيل الاستحقاق (`views/clearance.py` — `perform_update`).
    broker_claim_number = models.CharField(max_length=100, blank=True, default='', db_column='BrokerClaimNumber', help_text='رقم مطالبة المخلّص')
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, null=True, blank=True, db_column='CurrencyID', help_text='عملة البيان')
    exchange_rate = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True, db_column='ExchangeRate', help_text='سعر الصرف')
    vat_statement = models.ForeignKey('sales.VatStatement', on_delete=models.SET_NULL, null=True, blank=True, db_column='VatStatementID', help_text='كشف الضريبة')
    subtotal_no_vat = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True, db_column='SubtotalNoVAT', help_text='المجموع بدون ضريبة')
    vat_total = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True, db_column='VATTotal', help_text='مجموع الضريبة')
    grand_total = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True, db_column='GrandTotal', help_text='مبلغ البيان الإجمالي')
    journal = models.ForeignKey(JournalHeader, on_delete=models.SET_NULL, null=True, blank=True, db_column='JournalID', related_name='clearances', help_text='رقم القيد المباشر')
    editable = models.BooleanField(default=True, db_column='Editable', help_text='قابل للتعديل')

    class Meta:
        db_table = 'logistics_clearance'
        managed = True
        # P1-4: قائمة البيانات الجمركية — نفس النمط (logistics/views.py:2204+).
        indexes = [
            models.Index(fields=['tenant', 'status', '-clearance_date'],
                         name='idx_clearance_tenant_status'),
        ]

    # M4/D2: the `cost_lines` @property shim was removed. Its {label, amount} shape
    # is now built where needed — logistics.landed_cost.clearance_cost_line_dicts()
    # for pool math, and LogisticsClearanceSerializer.to_representation for the API.


class LogisticsClearancePayment(models.Model):
    """دفعة تخليص: قيد مباشر بين حساب المخلّص وحساب الصندوق."""

    PAYMENT_PURPOSE_CHOICES = [
        ('clearance_fee', 'رسوم تخليص'),
        ('shipping', 'شحن'),
        ('broker_fee', 'عمولة مخلص'),
        ('customs', 'رسوم جمركية'),
        ('vat', 'ضريبة'),
        ('other', 'أخرى'),
    ]

    id = models.AutoField(primary_key=True, db_column='ClearancePaymentID')
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, db_column='TenantID')
    clearance = models.ForeignKey(
        LogisticsClearance,
        on_delete=models.CASCADE,
        related_name='payments',
        db_column='ClearanceID',
    )
    customs_broker = models.ForeignKey(
        Partner,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='clearance_payments',
        db_column='CustomsBrokerID',
    )
    amount = models.DecimalField(max_digits=18, decimal_places=2, db_column='Amount')
    currency = models.ForeignKey(
        Currency,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        db_column='CurrencyID_ClearancePay',
        related_name='clearance_payments',
        help_text='Payment amount currency; null = ILS (legacy)',
    )
    exchange_rate = models.DecimalField(
        max_digits=18, decimal_places=6, null=True, blank=True,
        db_column='ExchangeRate_ClearancePay',
        help_text='سعر صرف الدفعة كما أدخله المستخدم (1 للشيكل)؛ null = دفعة قديمة قبل الحقل',
    )
    payment_date = models.DateField(null=True, blank=True, db_column='PaymentDate')
    payment_purpose = models.CharField(
        max_length=32, choices=PAYMENT_PURPOSE_CHOICES, default='other',
        db_column='PaymentPurpose',
        help_text='الغرض من الدفعة (رسوم تخليص، شحن، عمولة مخلص، ...)',
    )
    cash_box_external_id = models.CharField(max_length=128, db_column='CashBoxExternalID')
    notes = models.TextField(null=True, blank=True, db_column='Notes')
    is_posted = models.BooleanField(default=False, db_column='IsPosted')
    journal = models.ForeignKey(JournalHeader, on_delete=models.SET_NULL, null=True, blank=True, db_column='JournalID')
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')

    class Meta:
        db_table = 'logistics_clearance_payments'
        managed = True
        indexes = [
            models.Index(fields=['clearance', 'payment_date']),
            models.Index(fields=['tenant', 'cash_box_external_id']),
        ]

class LogisticsClearanceLine(models.Model):
    LINE_TYPE_CHOICES = [
        ('vat', 'ضريبة القيمة المضافة'),
        ('declaration_fee', 'رسوم البيان الجمركي'),
        ('terminal', 'محطة الشحن'),
        ('permits', 'معالجة التصاريح'),
        ('broker_commission', 'عمولة المخلص'),
        ('customs_system', 'نظام الجمارك «الجيل الجديد»'),
        ('other', 'أخرى'),
    ]

    id = models.AutoField(primary_key=True, db_column='LineID')
    clearance = models.ForeignKey(LogisticsClearance, on_delete=models.CASCADE, related_name='lines', db_column='ClearanceID')
    seq = models.PositiveSmallIntegerField(db_column='Seq', help_text='ترتيب البند')
    line_type = models.CharField(max_length=32, choices=LINE_TYPE_CHOICES, default='other', db_column='LineType')
    account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, db_column='AccountID', help_text='الحساب المحاسبي')
    description = models.CharField(max_length=255, db_column='Description')
    debit = models.DecimalField(max_digits=18, decimal_places=2, default=0, db_column='Debit')
    credit = models.DecimalField(max_digits=18, decimal_places=2, default=0, db_column='Credit')
    vat_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0, db_column='VATPercent')
    cost_center = models.ForeignKey('accounting.CostCenter', on_delete=models.SET_NULL, null=True, blank=True, db_column='CostCenterID')
    # البند من إعدادات الشركة (`ClearanceItemType`) — منه `line_type` و`account`؛ فارغ
    # لبندٍ قديم أو «أخرى».
    item_type = models.ForeignKey('ClearanceItemType', on_delete=models.SET_NULL, null=True, blank=True, db_column='ClearanceItemTypeID', related_name='lines')

    class Meta:
        db_table = 'logistics_clearance_lines'
        managed = True
        ordering = ['seq']


class ClearanceItemType(models.Model):
    """بند تخليص معرَّف في إعدادات الشركة: اسمٌ وحسابُ مدينه في قيد الاستحقاق.

    البند المتكرّر يُضاف هنا بدل «أخرى». `legacy_type` يحمل معنى البند للمحرّك:
    `vat` ضريبةُ مدخلاتٍ تُسترد لا تكلفةُ بضاعة، وغيره حسابُه الافتراضي إن لم يُحدَّد
    حساب (`accruals.clearance_line_account`). تُبذَر البنود الستّة القياسية عند أوّل
    قراءة (`domain/clearance_items.py` — `ensure_clearance_item_types`).
    """
    id = models.AutoField(primary_key=True, db_column='ClearanceItemTypeID')
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, db_column='TenantID', related_name='clearance_item_types')
    name = models.CharField(max_length=120, db_column='Name')
    legacy_type = models.CharField(max_length=32, choices=LogisticsClearanceLine.LINE_TYPE_CHOICES, default='other', db_column='LegacyType')
    account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, db_column='AccountID', related_name='+')
    is_active = models.BooleanField(default=True, db_column='IsActive')
    sort_order = models.PositiveSmallIntegerField(default=0, db_column='SortOrder')

    class Meta:
        db_table = 'logistics_clearance_item_types'
        managed = True
        ordering = ['sort_order', 'id']
        unique_together = [('tenant', 'name')]

    def __str__(self):
        return self.name


# D3 (import redesign M6): LogisticsExpense removed — a generic Deal/Shipment/
# Clearance expense escape-hatch superseded by typed clearance lines + purchase
# invoice fees. Table dropped in migration 0052 (owner confirms zero prod rows first).


class LocalShipment(models.Model):
    """شحن محلي (ناقل داخلي) — المرحلة بين التخليص الجمركي وفاتورة المشتريات.

    يمثّل حركة البضاعة من مخزن التخليص إلى مستودع الشركة/وجهة العميل
    عبر ناقل محلي (شاحنة، نقل داخلي).

    الربط المحاسبي:
      - على الترحيل: Dr حساب الشحن المحلي (مصروف/أصل Landed)
                    Cr حساب الناقل (AP) أو الصندوق (لو نقدي)
      - إذا اخترنا capitalize_to_inventory=True → تُرسمل التكلفة على Landed Cost
    """

    STATUS_CHOICES = [
        ('pending', 'قيد الانتظار'),
        ('in_transit', 'قيد النقل'),
        ('delivered', 'تم التسليم'),
        ('cancelled', 'ملغية'),
    ]

    PAYMENT_TYPE_CHOICES = [
        ('credit', 'آجل'),
        ('cash', 'نقدي'),
    ]

    id = models.AutoField(primary_key=True, db_column='LocalShipmentID')
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, db_column='TenantID')

    shipment_number = models.CharField(
        max_length=50, db_column='ShipmentNumber', default='',
        help_text='يولَّد تلقائياً LS-XXXX',
    )

    # ربط بالتخليص الجمركي أو الشحنة الدولية (اختياري)
    clearance = models.ForeignKey(
        LogisticsClearance,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        db_column='ClearanceID',
        related_name='local_shipments',
        help_text='التخليص الجمركي المصدر — اختياري إن كانت البضاعة خارج دورة الاستيراد',
    )
    shipment = models.ForeignKey(
        LogisticsShipment,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        db_column='InternationalShipmentID',
        related_name='local_shipments',
        help_text='الشحنة الدولية المرتبطة — يُملأ من التخليص تلقائياً',
    )

    # الناقل المحلي (Partner من نوع وكيل شحن أو مورّد خدمات)
    carrier = models.ForeignKey(
        Partner,
        on_delete=models.PROTECT,
        db_column='CarrierID',
        related_name='local_shipments',
        help_text='الناقل المحلي (شركة النقل أو السائق)',
    )
    driver_name = models.CharField(
        max_length=150, null=True, blank=True, db_column='DriverName',
        help_text='اسم السائق (اختياري)',
    )
    vehicle_number = models.CharField(
        max_length=50, null=True, blank=True, db_column='VehicleNumber',
        help_text='رقم المركبة / الشاحنة',
    )

    origin = models.CharField(
        max_length=255, null=True, blank=True, db_column='Origin',
        help_text='نقطة الانطلاق (مخزن التخليص، الميناء، ...)',
    )
    destination = models.CharField(
        max_length=255, null=True, blank=True, db_column='Destination',
        help_text='الوجهة (المستودع، عنوان العميل)',
    )

    pickup_date = models.DateField(null=True, blank=True, db_column='PickupDate')
    delivery_date = models.DateField(null=True, blank=True, db_column='DeliveryDate')

    # المبلغ المتفق عليه
    amount = models.DecimalField(
        max_digits=18, decimal_places=2, default=0, db_column='Amount',
        help_text='قيمة الشحن المتفق عليها',
    )
    currency = models.ForeignKey(
        Currency,
        on_delete=models.PROTECT,
        db_column='CurrencyID',
        related_name='local_shipments',
    )
    exchange_rate = models.DecimalField(
        max_digits=18, decimal_places=6, default=1, db_column='ExchangeRate',
    )

    # طريقة الدفع والحسابات المحاسبية
    payment_type = models.CharField(
        max_length=10, choices=PAYMENT_TYPE_CHOICES, default='credit',
        db_column='PaymentType',
    )
    expense_account = models.ForeignKey(
        Account,
        on_delete=models.PROTECT,
        null=True, blank=True,
        db_column='ExpenseAccountID',
        related_name='local_shipment_expenses',
        help_text='حساب مصروف الشحن (مثلاً 5301 أو 5310 شحن محلي)',
    )
    cash_or_bank_account = models.ForeignKey(
        Account,
        on_delete=models.PROTECT,
        null=True, blank=True,
        db_column='CashOrBankAccountID',
        related_name='local_shipment_cash_payments',
        help_text='الصندوق أو البنك (في الدفع النقدي)',
    )

    capitalize_to_inventory = models.BooleanField(
        default=True, db_column='CapitalizeToInventory',
        help_text='إن True يُضاف لتكلفة Landed Cost بدل أن يُسجَّل كمصروف فترة',
    )

    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default='pending',
        db_column='Status',
    )
    notes = models.TextField(null=True, blank=True, db_column='Notes')

    # ربط محاسبي
    is_posted = models.BooleanField(default=False, db_column='IsPosted')
    journal = models.ForeignKey(
        JournalHeader, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='JournalID', related_name='local_shipments',
    )

    # ربط بفاتورة مشتريات (عند الاستيراد منها)
    purchase_invoice = models.ForeignKey(
        'PurchaseInvoice',
        on_delete=models.SET_NULL,
        null=True, blank=True,
        db_column='PurchaseInvoiceID',
        related_name='local_shipments',
        help_text='الفاتورة التي نُقلت تكلفتها إليها (عند الاستيراد)',
    )

    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')
    updated_at = models.DateTimeField(auto_now=True, db_column='UpdatedAt')

    class Meta:
        db_table = 'logistics_local_shipments'
        managed = True
        indexes = [
            models.Index(fields=['tenant', 'status']),
            models.Index(fields=['carrier']),
            models.Index(fields=['clearance']),
        ]

    def save(self, *args, **kwargs):
        if self.shipment_number and self.shipment_number not in ('', 'NEW'):
            return super().save(*args, **kwargs)
        from django.db import transaction
        # M2-08: ترقيم ذرّي per-tenant — القفل مُمسَك حتى بعد INSERT.
        with transaction.atomic():
            last = (
                LocalShipment.objects
                .select_for_update()
                .filter(tenant_id=self.tenant_id)
                .order_by('-id')
                .values_list('id', flat=True)
                .first()
            )
            next_id = (last or 0) + 1
            self.shipment_number = f"LS-{next_id:04d}"
            return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.shipment_number} — {self.carrier.name if self.carrier_id else '—'}"

    @property
    def import_shipment(self):
        """الشحنة الدولية التي تنقلها الإرسالية — مباشرةً أو عبر تخليصها (قد لا تكون)."""
        if self.shipment_id:
            return self.shipment
        return self.clearance.shipment if self.clearance_id else None

    @property
    def shipment_label(self) -> str:
        """وسم الشحنة الدولية (`LogisticsShipment.display_label`) أو فارغ."""
        shipment = self.import_shipment
        return shipment.display_label if shipment is not None else ''

    @property
    def display_label(self) -> str:
        """«LS-0003 · SH-0019 — داتا لوجر» — رقم الإرسالية ثم ما تنقله."""
        number = self.shipment_number or f'#{self.pk}'
        label = self.shipment_label
        return f'{number} · {label}' if label else number


class LocalShipmentPayment(models.Model):
    """دفعة مستقلة للناقل المحلي بعد إثبات استحقاق النقل."""

    id = models.AutoField(primary_key=True, db_column='LocalShipmentPaymentID')
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, db_column='TenantID')
    local_shipment = models.ForeignKey(
        LocalShipment, on_delete=models.CASCADE, related_name='payments',
        db_column='LocalShipmentID',
    )
    amount = models.DecimalField(max_digits=18, decimal_places=2, db_column='Amount')
    currency = models.ForeignKey(
        Currency, on_delete=models.PROTECT, db_column='CurrencyID',
        related_name='local_shipment_payments',
    )
    exchange_rate = models.DecimalField(
        max_digits=18, decimal_places=6, default=1, db_column='ExchangeRate',
    )
    payment_date = models.DateField(db_column='PaymentDate')
    cash_box_external_id = models.CharField(max_length=128, db_column='CashBoxExternalID')
    notes = models.TextField(blank=True, default='', db_column='Notes')
    is_posted = models.BooleanField(default=False, db_column='IsPosted')
    journal = models.ForeignKey(
        JournalHeader, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='JournalID', related_name='local_shipment_payments',
    )
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='CreatedBy_UserID', related_name='created_local_shipment_payments',
    )

    class Meta:
        db_table = 'logistics_local_shipment_payments'
        managed = True
        ordering = ['-payment_date', '-id']
        indexes = [
            models.Index(
                fields=['local_shipment', 'payment_date'],
                name='lg_lspay_shipment_date_idx',
            ),
            models.Index(
                fields=['tenant', 'cash_box_external_id'],
                name='lg_lspay_tenant_box_idx',
            ),
        ]


class PurchaseInvoice(models.Model):
    STATUS_CHOICES = [
        ('draft', 'مسودة'),
        ('incomplete', 'غير مكتملة'),
        ('completed', 'مكتملة'),
        ('deposit_paid', 'دفعة أولى'),
        ('partially_paid', 'مدفوعة جزئياً'),
        ('fully_paid', 'مدفوعة بالكامل'),
        ('archived', 'مؤرشفة'),
    ]

    id = models.AutoField(primary_key=True, db_column='PurchaseInvoiceID')
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, db_column='TenantID')
    invoice_number = models.CharField(max_length=50, db_column='InvoiceNumber')
    invoice_name = models.CharField(max_length=255, null=True, blank=True, db_column='InvoiceName')
    invoice_date = models.DateField(null=True, blank=True, db_column='InvoiceDate')
    # T-DUE: تاريخ استحقاق الدفع للمورّد. كان الحقل موجوداً على فاتورة البيع
    # وحدها، فكان جانب الشراء بلا «متى يُدفع» أصلاً: أعمارُ الذمم الدائنة تُعمَّر
    # بتاريخ الفاتورة (لا بالاستحقاق كنظيرتها المدينة)، ولا تُعرف فاتورةٌ تأخّرت.
    due_date = models.DateField(
        null=True, blank=True, db_column='DueDate',
        help_text='تاريخ استحقاق الدفع — يُشتقّ من مهلة السداد إن تُركت فارغة.',
    )
    # مهلة السداد بالأيام (Net 30…). صفرٌ = مستحقّة عند الاستلام. تُشتقّ منها
    # `due_date` عند الحفظ، ويبقى التاريخ الصريح مقدَّماً عليها إن أُدخل.
    payment_terms_days = models.PositiveIntegerField(
        null=True, blank=True, db_column='PaymentTermsDays',
        help_text='مهلة السداد بالأيام من تاريخ الفاتورة (0 = عند الاستلام).',
    )

    # فصل الفاتورة الدولية (الاستيراد) عن المحلية. المحلية = فاتورة شراء عادية؛
    # الدولية = ضمن مسار الاستيراد (صفقة/شحنة/تخليص). الفصل يحكم الشاشة المعروضة
    # وصلاحية الوصول (الدولية تتطلب صلاحية الاستيراد).
    INVOICE_TYPE_LOCAL = 'local'
    INVOICE_TYPE_INTERNATIONAL = 'international'
    INVOICE_TYPE_CHOICES = [
        (INVOICE_TYPE_LOCAL, 'محلية'),
        (INVOICE_TYPE_INTERNATIONAL, 'دولية (استيراد)'),
    ]
    invoice_type = models.CharField(
        max_length=20, choices=INVOICE_TYPE_CHOICES, default=INVOICE_TYPE_LOCAL,
        db_column='InvoiceType',
    )

    partner = models.ForeignKey(
        Partner, on_delete=models.PROTECT, db_column='PartnerID',
        related_name='purchase_invoices',
    )
    deal = models.ForeignKey(
        LogisticsDeal, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='DealID', related_name='purchase_invoices',
    )
    shipment = models.ForeignKey(
        LogisticsShipment, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='ShipmentID', related_name='purchase_invoices',
    )
    clearance = models.ForeignKey(
        LogisticsClearance,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        db_column='ClearanceID',
        related_name='purchase_invoices',
    )
    # T-PLINEAGE: الفاتورة المولودة من عرض سعر مباشرةً (بلا طلبية وسيطة). النسب
    # عبر الطلبية يبقى على `PurchaseOrder.invoice` — لكل طريق رابطه.
    # ISSUE #112: OneToOne → ForeignKey لنفس سبب `PurchaseOrder.quotation` أعلاه.
    source_quotation = models.ForeignKey(
        SupplierQuotation, on_delete=models.PROTECT, null=True, blank=True,
        db_column='SourceSupplierQuotationID', related_name='local_invoice',
    )

    currency = models.ForeignKey(
        Currency, on_delete=models.PROTECT,
        db_column='CurrencyID',
    )
    exchange_rate = models.DecimalField(max_digits=18, decimal_places=6, default=1.0, db_column='ExchangeRate')

    subtotal = models.DecimalField(max_digits=18, decimal_places=2, default=0, db_column='Subtotal')
    discount_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0, db_column='DiscountAmount')
    tax_rate = models.DecimalField(max_digits=10, decimal_places=4, default=0, db_column='TaxRate')
    tax_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0, db_column='TaxAmount')
    tax_type = models.CharField(
        max_length=20,
        choices=[('percentage', 'نسبة'), ('amount', 'مبلغ ثابت')],
        default='percentage', db_column='TaxType',
    )
    shipping_cost = models.DecimalField(max_digits=18, decimal_places=2, default=0, db_column='ShippingCost')
    shipping_included = models.BooleanField(default=False, db_column='ShippingIncluded')
    grand_total = models.DecimalField(max_digits=18, decimal_places=2, default=0, db_column='GrandTotal')

    converted_from_shipment = models.ForeignKey(
        'LogisticsShipment', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='ConvertedFromShipmentID', related_name='converted_invoices',
        help_text='الشحنة التي حوّلت إلى هذه الفاتورة',
    )
    converted_at = models.DateTimeField(null=True, blank=True, db_column='ConvertedAt')
    converted_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='ConvertedBy_UserID', related_name='converted_purchase_invoices',
    )

    # معاملات الاستيراد من التخليص — أعمدة منمّطة تحلّ محل JSON المحذوف في P-D-8
    # (هجرة 0035)؛ يقرؤها compute_live_purchase_invoice_read_payload لإعادة بناء
    # الـpayload الحي بنفس الأسعار التي اختارها المستخدم عند الاستيراد.
    import_deal_remaining_rate = models.DecimalField(
        max_digits=18, decimal_places=6, null=True, blank=True,
        db_column='ImportDealRemainingRate',
        help_text='سعر صرف المتبقي (الصفقة) المختار عند الاستيراد من التخليص',
    )
    import_shipment_remaining_rate = models.DecimalField(
        max_digits=18, decimal_places=6, null=True, blank=True,
        db_column='ImportShipmentRemainingRate',
        help_text='سعر صرف المتبقي (الشحن) المختار عند الاستيراد من التخليص',
    )
    import_use_cost_lines = models.BooleanField(
        null=True, blank=True, db_column='ImportUseCostLines',
        help_text='أساس حوض التخليص عند الاستيراد: بنود التكلفة (True) أو الدفعات',
    )

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='draft', db_column='Status')

    # حالة الاستلام للمخزن — بُعد مستقل عن الحالة المالية (status أعلاه)
    RECEIPT_NOT = 'not_received'
    RECEIPT_PARTIAL = 'partially_received'
    RECEIPT_FULL = 'received'
    RECEIPT_STATUS_CHOICES = [
        (RECEIPT_NOT, 'غير مستلمة'),
        (RECEIPT_PARTIAL, 'مستلمة جزئياً'),
        (RECEIPT_FULL, 'مستلمة'),
    ]
    receipt_status = models.CharField(
        max_length=20, choices=RECEIPT_STATUS_CHOICES, default=RECEIPT_NOT,
        db_column='ReceiptStatus',
        help_text='هل انعكست بنود الفاتورة على المخزن؟',
    )

    notes = models.TextField(null=True, blank=True, db_column='Notes')

    supplier_invoice_number = models.CharField(max_length=100, null=True, blank=True, db_column='SupplierInvoiceNumber')
    factory_name = models.CharField(max_length=255, null=True, blank=True, db_column='FactoryName')

    is_posted = models.BooleanField(default=False, db_column='IsPosted')
    journal = models.ForeignKey(
        JournalHeader, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='JournalID', related_name='purchase_invoices',
    )

    # مرجع الشراء: فاتورة إرجاع بضاعة للمورد. ترحيلها يعكس الشراء الأصلي
    # (Dr ذمم المورد / Cr مخزون + ض.مدخلات) ويُخرج الكمية من المخزن (RETURN_OUT).
    is_return = models.BooleanField(
        default=False, db_column='IsReturn',
        help_text='مرجع شراء (إرجاع بضاعة للمورد) — يعكس القيد ويُخرج الكمية.',
    )
    original_invoice = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='OriginalInvoiceID', related_name='return_invoices',
        help_text='فاتورة الشراء الأصلية التي يُرجَع منها (للمراجيع).',
    )
    RETURN_MODE_LEGACY_COMBINED = 'legacy_combined'
    RETURN_MODE_INVOICE = 'invoice'
    RETURN_MODE_CHOICES = [
        (RETURN_MODE_LEGACY_COMBINED, 'مرتجع قديم مجمّع'),
        (RETURN_MODE_INVOICE, 'مرتجع فاتورة'),
    ]
    return_mode = models.CharField(
        max_length=20, choices=RETURN_MODE_CHOICES, default=RETURN_MODE_LEGACY_COMBINED,
        db_column='ReturnMode',
        help_text='نوع المرتجع (عند is_return=True): legacy_combined للقديم المجمّع، invoice لمرتجع الفاتورة.',
    )
    ship_goods_on_post = models.BooleanField(
        default=True, db_column='ShipGoodsOnPost',
        help_text='إخراج البضاعة المستلمة تلقائياً (بمرتجع إرسالية) عند ترحيل مرتجع الفاتورة.',
    )

    # نوع الدفع: credit → تُقيّد على ذمم المورد (AP)، cash → تُقيّد على صندوق/بنك
    PAYMENT_TYPE_CREDIT = 'credit'
    PAYMENT_TYPE_CASH = 'cash'
    PAYMENT_TYPE_CHOICES = [
        (PAYMENT_TYPE_CREDIT, 'آجل (ذمم مورد)'),
        (PAYMENT_TYPE_CASH, 'نقدي (صندوق/بنك)'),
    ]
    payment_type = models.CharField(
        max_length=10, choices=PAYMENT_TYPE_CHOICES, default=PAYMENT_TYPE_CREDIT,
        db_column='PaymentType',
        help_text='credit: دائنة على ذمم المورد | cash: يُخصم من صندوق/بنك مباشرة',
    )
    cash_or_bank_account = models.ForeignKey(
        Account, on_delete=models.PROTECT,
        null=True, blank=True,
        db_column='CashBankAccountID',
        related_name='purchase_invoices_paid_from',
        help_text='حساب الصندوق/البنك — مطلوب عند payment_type=cash',
    )

    # T-INTENT: نيّة الدفع النقدي على المسودة — مرآة `SalesInvoice` حرفياً.
    # لا قيد ولا سند صرف ولا أثر على رصيد المورد حتى الترحيل، وعنده يكنسها
    # `_settle_attached_purchase_intent` مع الشيكات المرفقة في **سند صرف واحد**.
    attached_cash_amount = models.DecimalField(
        max_digits=18, decimal_places=2, default=0,
        db_column='AttachedCashAmount',
        help_text='نيّة دفع نقدي مرفقة بالمسودة — تتجسّد سند صرف عند ترحيل الفاتورة',
    )
    attached_cash_account = models.ForeignKey(
        Account, on_delete=models.PROTECT,
        null=True, blank=True,
        db_column='AttachedCashAccountID',
        related_name='purchase_invoices_attached_cash',
        help_text='حساب الصندوق/البنك الذي سيدفع المبلغ النقدي المرفق',
    )

    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')
    updated_at = models.DateTimeField(auto_now=True, db_column='UpdatedAt')
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='CreatedBy_UserID',
    )

    class Meta:
        db_table = 'purchase_invoices'
        managed = True
        indexes = [
            models.Index(fields=['tenant', 'invoice_number']),
            models.Index(fields=['partner']),
            models.Index(fields=['deal']),
            models.Index(fields=['status']),
            # P1-4 (SCALABILITY_AUDIT §3): الفهارس أعلاه لا تطابق الفلترة الفعلية
            # (logistics/views.py:2750-2790، core/reports.py:734,921) — وفهرس
            # `status` المفرد عديم القيمة (انتقائيته شبه معدومة وبلا tenant قائداً).
            models.Index(fields=['tenant', 'status', '-created_at'],
                         name='idx_pi_tenant_status_created'),
            models.Index(fields=['tenant', 'is_posted', 'is_return'],
                         name='idx_pi_tenant_posted_return'),
        ]

    def __str__(self):
        return f"{self.invoice_number} — {self.partner.name}"


class PurchaseInvoiceItem(models.Model):
    id = models.AutoField(primary_key=True, db_column='InvoiceItemID')
    invoice = models.ForeignKey(
        PurchaseInvoice, on_delete=models.CASCADE,
        db_column='PurchaseInvoiceID', related_name='items',
    )
    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, null=True, blank=True,
        db_column='ProductID', related_name='invoice_items',
    )
    name = models.CharField(max_length=255, db_column='Name')
    quantity = models.DecimalField(max_digits=18, decimal_places=4, db_column='Quantity')
    received_quantity = models.DecimalField(
        max_digits=18, decimal_places=4, default=0, db_column='ReceivedQuantity',
        help_text='الكمية المستلمة فعلياً للمخزن من هذا البند',
    )
    unit_price = models.DecimalField(max_digits=18, decimal_places=4, db_column='UnitPrice')
    total_price = models.DecimalField(max_digits=18, decimal_places=2, db_column='TotalPrice')
    notes = models.CharField(max_length=500, null=True, blank=True, db_column='Notes')
    hs_code = models.CharField(max_length=20, null=True, blank=True, db_column='HSCode')

    seq = models.PositiveSmallIntegerField(null=True, blank=True, db_column='Seq')
    catalog_number = models.CharField(max_length=100, blank=True, default='', db_column='CatalogNumber')
    name_snapshot = models.CharField(max_length=255, blank=True, default='', db_column='NameSnapshot')
    description_line = models.CharField(max_length=500, blank=True, default='', db_column='DescriptionLine')
    unit = models.CharField(max_length=50, blank=True, default='', db_column='Unit')
    warehouse = models.CharField(max_length=100, blank=True, default='', db_column='Warehouse')
    extra_qty = models.DecimalField(max_digits=18, decimal_places=4, null=True, blank=True, db_column='ExtraQty')
    batch_number = models.CharField(max_length=100, blank=True, default='', db_column='BatchNumber')
    serial_number = models.CharField(max_length=100, blank=True, default='', db_column='SerialNumber')
    # الأرقام التسلسلية المُعلَنة لوحدات هذا البند — نيّةٌ تُترجَم إلى صفوف
    # `inventory.ProductSerial` عند **استلام** البضاعة، كما تُترجَم الكمية إلى
    # حركة مخزون. تبقى محفوظة بعد الاستلام كسجلٍّ لما أُدخل على المستند.
    serials = models.JSONField(
        default=list, blank=True, db_column='Serials',
        help_text='أرقام تسلسلية للوحدات المشتراة في هذا البند (تُنشأ عند الاستلام)',
    )
    manufacture_number = models.CharField(max_length=100, blank=True, default='', db_column='ManufactureNumber')
    expiry_date = models.DateField(null=True, blank=True, db_column='ExpiryDate')
    line_currency = models.ForeignKey(Currency, on_delete=models.PROTECT, null=True, blank=True, db_column='LineCurrencyID')
    line_exchange_rate = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True, db_column='LineExchangeRate')
    second_date = models.DateField(null=True, blank=True, db_column='SecondDate')
    is_taxable = models.BooleanField(default=True, db_column='IsTaxable')
    vat_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, db_column='VATPercent')
    discount_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, db_column='DiscountPercent')
    discount_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True, db_column='DiscountAmount')

    landed_unit_price_ils = models.DecimalField(
        max_digits=18, decimal_places=4, null=True, blank=True,
        db_column='LandedUnitPriceILS',
    )
    landed_line_total_ils = models.DecimalField(
        max_digits=18, decimal_places=2, null=True, blank=True,
        db_column='LandedLineTotalILS',
    )
    
    expense_account = models.ForeignKey(
        'accounting.Account', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='ExpenseAccountID', related_name='purchase_invoice_item_expenses',
        help_text='حساب المصروف المخصص لهذا البند (إن وُجد) — يتخطى حساب المخزون الافتراضي',
    )
    # PRET-M1: تتبّع الكمية المرتجعة بالفاتورة وربط سطر المرتجع ببند الأصل، مع أساس العكس بالعملة الأساسية.
    returned_quantity = models.DecimalField(
        max_digits=18, decimal_places=4, default=0, db_column='ReturnedQuantity',
        help_text='الكمية المرتجعة بفاتورة مرتجع من هذا البند (C)',
    )
    return_of_item = models.ForeignKey(
        'self', on_delete=models.PROTECT, null=True, blank=True,
        db_column='ReturnOfItemID', related_name='return_lines',
        help_text='بند الفاتورة الأصلية الذي يعكسه سطر المرتجع هذا',
    )
    posted_account = models.ForeignKey(
        'accounting.Account', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='PostedAccountID', related_name='+',
        help_text='الحساب المحاسبي الذي قُيِّد عليه البند بالترحيل (2110 أو 1104 أو المصروف)',
    )
    posted_net_base = models.DecimalField(
        max_digits=18, decimal_places=2, null=True, blank=True, db_column='PostedNetBase',
    )
    posted_tax_base = models.DecimalField(
        max_digits=18, decimal_places=2, null=True, blank=True, db_column='PostedTaxBase',
    )
    posted_clearing_base = models.DecimalField(
        max_digits=18, decimal_places=2, null=True, blank=True, db_column='PostedClearingBase',
    )
    returned_net_base = models.DecimalField(
        max_digits=18, decimal_places=2, null=True, blank=True, db_column='ReturnedNetBase',
    )
    returned_tax_base = models.DecimalField(
        max_digits=18, decimal_places=2, null=True, blank=True, db_column='ReturnedTaxBase',
    )
    returned_clearing_base = models.DecimalField(
        max_digits=18, decimal_places=2, null=True, blank=True, db_column='ReturnedClearingBase',
    )
    posted_supplier_base = models.DecimalField(
        max_digits=18, decimal_places=2, null=True, blank=True, db_column='PostedSupplierBase',
        help_text='حصّة البند من سطر المورد بالعملة الأساسية عند الترحيل (للفاتورة الدولية فقط)',
    )
    posted_supplier_amount_currency = models.DecimalField(
        max_digits=18, decimal_places=2, null=True, blank=True, db_column='PostedSupplierAmountCurrency',
        help_text='حصّة البند الموجبة من amount_currency لسطر المورد عند الترحيل (للفاتورة الدولية فقط)',
    )

    class Meta:
        db_table = 'purchase_invoice_items'
        managed = True

    def __str__(self):
        return f"{self.name} x{self.quantity}"


class PurchaseInvoicePayment(models.Model):
    PAYMENT_METHOD_CHOICES = [
        ('cash', 'نقدي'),
        ('bank_transfer', 'تحويل بنكي'),
        ('cheque', 'شيك'),
        ('credit', 'آجل'),
        ('other', 'أخرى'),
    ]

    id = models.AutoField(primary_key=True, db_column='PaymentID')
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, db_column='TenantID')
    invoice = models.ForeignKey(PurchaseInvoice, on_delete=models.CASCADE, related_name='payments', db_column='PurchaseInvoiceID')
    payment_date = models.DateField(db_column='PaymentDate')
    amount = models.DecimalField(max_digits=18, decimal_places=2, db_column='Amount')
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, db_column='CurrencyID')
    exchange_rate = models.DecimalField(max_digits=18, decimal_places=6, default=1, db_column='ExchangeRate')
    payment_method = models.CharField(max_length=32, choices=PAYMENT_METHOD_CHOICES, default='bank_transfer', db_column='PaymentMethod')
    cash_or_bank_account = models.ForeignKey(Account, on_delete=models.PROTECT, db_column='CashBankAccountID', related_name='purchase_invoice_payments')
    reference_number = models.CharField(max_length=100, blank=True, default='', db_column='ReferenceNumber')
    is_posted = models.BooleanField(default=False, db_column='IsPosted')
    journal = models.ForeignKey(JournalHeader, on_delete=models.SET_NULL, null=True, blank=True, db_column='JournalID')
    notes = models.TextField(blank=True, default='', db_column='Notes')
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, db_column='CreatedBy_UserID')

    class Meta:
        db_table = 'purchase_invoice_payments'
        managed = True
        ordering = ['-payment_date', '-id']


class PurchaseInvoiceFee(models.Model):
    """رسوم إضافية على فاتورة الشراء (شحن، تخليص، رسوم جمركية، تأمين، ...).

    كل رسم:
    - يُسجَّل مدين في حساب المصروف (account من نوع Expense أو Asset لـ Inventory/landed).
    - يُضاف دائن (مع صافي المخزون + VAT) في حساب المورد (Trade Payables) بحيث
      يبقى القيد متوازناً.
    - اختيارياً يمكن رسملته (capitalize_to_inventory=True) ليُضاف لتكلفة المخزون
      المستوردة بدل المصروف المباشر — تُستخدم لاحقاً في Landed Cost.
    """

    id = models.AutoField(primary_key=True, db_column='FeeID')
    CALCULATION_AMOUNT = 'amount'
    CALCULATION_PERCENTAGE = 'percentage'
    CALCULATION_TYPE_CHOICES = [
        (CALCULATION_AMOUNT, 'مبلغ'),
        (CALCULATION_PERCENTAGE, 'نسبة'),
    ]
    BASIS_GOODS = 'goods'
    BASIS_AFTER_MAIN_VAT = 'after_main_vat'
    PERCENTAGE_BASIS_CHOICES = [
        (BASIS_GOODS, 'البضاعة'),
        (BASIS_AFTER_MAIN_VAT, 'بعد ضريبة القيمة المضافة'),
    ]
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, db_column='TenantID')
    invoice = models.ForeignKey(
        PurchaseInvoice, on_delete=models.CASCADE,
        db_column='PurchaseInvoiceID', related_name='fees',
    )
    # الحساب المحاسبي المختار (مصروف عادة: 5301 شحن، 5302 تخليص، 5303 رسوم جمركية، ...)
    expense_account = models.ForeignKey(
        Account, on_delete=models.PROTECT,
        db_column='ExpenseAccountID', related_name='purchase_invoice_fees',
        help_text='الحساب المدين للرسم — عادةً حساب مصروف (5xxx) أو جزء من تكلفة المخزون',
    )
    description = models.CharField(
        max_length=255, db_column='Description',
        help_text='وصف الرسم (مثال: رسوم جمركية، شحن دولي، تخليص)',
    )
    amount = models.DecimalField(
        max_digits=18, decimal_places=2, default=0, db_column='Amount',
    )
    calculation_type = models.CharField(
        max_length=20, choices=CALCULATION_TYPE_CHOICES,
        default=CALCULATION_AMOUNT, db_column='CalculationType',
    )
    calculation_value = models.DecimalField(
        max_digits=18, decimal_places=4, default=0, db_column='CalculationValue',
        help_text='القيمة المدخلة: مبلغ بالشيكل أو نسبة مئوية حسب calculation_type',
    )
    percentage_basis = models.CharField(
        max_length=20, choices=PERCENTAGE_BASIS_CHOICES,
        default=BASIS_GOODS, db_column='PercentageBasis',
    )
    capitalize_to_inventory = models.BooleanField(
        default=False, db_column='CapitalizeToInventory',
        help_text='إذا True يُرسمل على المخزون (landed cost) بدل تسجيله كمصروف في الفترة',
    )
    is_taxable = models.BooleanField(
        default=False, db_column='IsTaxable',
        help_text='إذا True يُحتسب ضريبة VAT على هذا الرسم ضمن فاتورة الشراء',
    )
    # `is_taxable` = «ضمن أساس الضريبة»: مبلغ الرسم يُضاف لأساس ضريبة الفاتورة
    # (`services.purchase_invoice_vat_base_fees_total`)؛ الافتراضي خارجه كما كان دائماً.
    # الطرف الدائن (قرار المالك): رسمٌ لجهةٍ غير المورد. `credit_partner` يُدائَن حسابه
    # المربوط بوسمه فتسدّده سندات الصرف ككلّ ذمّة؛ `credit_account` لحسابٍ بلا طرف (عمولة
    # حوالةٍ خرجت يوم الدفع على «مصاريف بنكية وعمولات»). لا يجتمعان؛ وكلاهما فارغ = مورد
    # الفاتورة كما كان. ذمّة المورد بلا هذه الرسوم (`services.purchase_invoice_fees_total`).
    credit_partner = models.ForeignKey(
        Partner, on_delete=models.PROTECT, null=True, blank=True,
        db_column='CreditPartnerID', related_name='credited_purchase_fees',
    )
    credit_account = models.ForeignKey(
        Account, on_delete=models.PROTECT, null=True, blank=True,
        db_column='CreditAccountID', related_name='credited_purchase_fees',
    )
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')

    @property
    def has_credit_party(self) -> bool:
        """رسمٌ دائنُه غير مورد الفاتورة."""
        return bool(self.credit_partner_id or self.credit_account_id)

    class Meta:
        db_table = 'purchase_invoice_fees'
        managed = True

    def save(self, *args, **kwargs):
        if (
            self.calculation_type == self.CALCULATION_AMOUNT
            and not self.calculation_value
            and self.amount
        ):
            self.calculation_value = self.amount
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.description}: {self.amount}"


class GoodsReceipt(models.Model):
    """إرسالية شراء — مستند استلام البضاعة من فاتورة شراء بعينها.

    مستند مستقل بترقيمه وتاريخه، مربوط دائماً بفاتورة («الفاتورة المرتبطة»).
    وجوده يجعل الاستلام حدثاً موثّقاً قابلاً للمراجعة بدل أثر مبعثر في المخزون:
    - `receive_on_post` مفعّلاً ⇒ الترحيل يُنشئ إرسالية بكامل الكمية تلقائياً.
    - معطّلاً ⇒ لكل استلام جزئي إرساليته ببنودها وكمياتها.
    قيد الاستلام وحركات المخزون تبقى مرجعيّتها الفاتورة (كما كانت)، فيُنظّفها
    إلغاء ترحيل الفاتورة كما هو؛ الإرسالية توثّق «ماذا استُلم ومتى».
    """

    id = models.AutoField(primary_key=True, db_column='GoodsReceiptID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='goods_receipts',
    )
    branch = models.ForeignKey(
        'tenants.Branch', on_delete=models.PROTECT, null=True, blank=True,
        db_column='BranchID', related_name='goods_receipts',
    )
    receipt_number = models.CharField(max_length=50, db_column='ReceiptNumber')
    invoice = models.ForeignKey(
        PurchaseInvoice, on_delete=models.CASCADE, null=True, blank=True,
        db_column='PurchaseInvoiceID', related_name='receipts',
        help_text='الفاتورة المرتبطة — بنود الإرسالية تُختار من بنودها حصراً. '
                  'فارغة = «سند استلام» مستقل (بضاعة وصلت بلا فاتورة بعد).',
    )
    # المورد: من الفاتورة حين تُربط، ويُدخَل يدوياً للسند المستقل.
    partner = models.ForeignKey(
        Partner, on_delete=models.PROTECT, null=True, blank=True,
        db_column='PartnerID', related_name='goods_receipts',
    )
    supplier_ref = models.CharField(
        max_length=100, blank=True, default='', db_column='SupplierRef',
        help_text='رقم/مرجع المورد لهذا الاستلام (بوليصة، إشعار تسليم…)',
    )
    receipt_date = models.DateField(db_column='ReceiptDate')
    notes = models.CharField(max_length=500, blank=True, default='', db_column='Notes')
    auto_created = models.BooleanField(
        default=False, db_column='AutoCreated',
        help_text='أُنشئت تلقائياً مع ترحيل الفاتورة (إعداد الاستلام مع الترحيل)',
    )
    journal = models.ForeignKey(
        JournalHeader, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='JournalID', related_name='goods_receipts',
    )
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')
    updated_at = models.DateTimeField(auto_now=True, db_column='UpdatedAt')
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='CreatedBy_UserID', related_name='goods_receipts',
    )

    class Meta:
        db_table = 'purchase_module_goods_receipts'
        managed = True
        ordering = ['-receipt_date', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['tenant', 'receipt_number'],
                name='uniq_goods_receipt_number_per_tenant',
            ),
        ]

    @property
    def is_standalone(self) -> bool:
        """سند استلام مستقل — بضاعة وصلت بلا فاتورة مرتبطة بعد."""
        return self.invoice_id is None

    def __str__(self):
        return f"{self.receipt_number} — فاتورة {self.invoice_id or '—'}"


class GoodsReceiptLine(models.Model):
    id = models.AutoField(primary_key=True, db_column='GoodsReceiptLineID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='goods_receipt_lines',
    )
    receipt = models.ForeignKey(
        GoodsReceipt, on_delete=models.CASCADE,
        db_column='GoodsReceiptID', related_name='lines',
    )
    item = models.ForeignKey(
        PurchaseInvoiceItem, on_delete=models.CASCADE, null=True, blank=True,
        db_column='InvoiceItemID', related_name='receipt_lines',
        help_text='بند الفاتورة المرتبطة — فارغ في سند الاستلام المستقل',
    )
    product = models.ForeignKey(
        Product, on_delete=models.PROTECT,
        db_column='ProductID', related_name='goods_receipt_lines',
    )
    warehouse = models.ForeignKey(
        'inventory.Warehouse', on_delete=models.PROTECT, null=True, blank=True,
        db_column='WarehouseID', related_name='goods_receipt_lines',
    )
    quantity = models.DecimalField(max_digits=18, decimal_places=4, db_column='Quantity')
    unit_price = models.DecimalField(
        max_digits=18, decimal_places=4, default=0, db_column='UnitPrice',
        help_text='تكلفة الوحدة — تُدخَل في السند المستقل، وتُشتق من الفاتورة عند ربطها',
    )
    replacement_quantity = models.DecimalField(
        max_digits=18, decimal_places=4, default=0, db_column='ReplacementQuantity',
        help_text='الجزء من كمية السطر الذي صفّى 2110 كبديل لمرتجع إرسالية مرحّل (المسار الآلي للفواتير بلا مدين 2110)',
    )
    replacement_value = models.DecimalField(
        max_digits=18, decimal_places=4, default=0, db_column='ReplacementValue',
        help_text='المبلغ الذي دائن به هذا السطر 2110 فعلاً بديلاً لمرتجع إرسالية',
    )
    # الحركة التي ولّدها هذا السطر — يجعل تعديل/إلغاء الإرسالية عكساً دقيقاً
    # لأثرها وحدها دون المساس بإرساليات أخرى لنفس الفاتورة.
    movement = models.ForeignKey(
        'inventory.StockMovement', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='MovementID', related_name='goods_receipt_lines',
    )

    class Meta:
        db_table = 'purchase_module_goods_receipt_lines'
        managed = True

    def __str__(self):
        return f"GRLine {self.id} receipt={self.receipt_id}"


class PurchaseSettings(models.Model):
    """FEAT-1: إعدادات مركزية لفواتير الشراء لكل شركة (Tenant).

    تُعرّف استراتيجية التسعير التلقائي لبنود فاتورة الشراء — قيمة افتراضية
    قابلة للتعديل (مرآة SalesSettings للجانب الشرائي).
    """

    STRATEGY_LAST_PURCHASE = "LAST_PURCHASE"
    STRATEGY_LOWEST_PURCHASE = "LOWEST_PURCHASE"
    STRATEGY_CHOICES = [
        (STRATEGY_LAST_PURCHASE, "آخر سعر شراء (أحدث فاتورة مرحَّلة)"),
        (STRATEGY_LOWEST_PURCHASE, "أقل سعر شراء (الأدنى تاريخياً)"),
    ]
    RETURN_GOODS_ASK = "ask"
    RETURN_GOODS_ALWAYS = "always"
    RETURN_GOODS_NEVER = "never"
    RETURN_GOODS_ON_POST_CHOICES = [
        (RETURN_GOODS_ASK, "اسأل"),
        (RETURN_GOODS_ALWAYS, "دائماً"),
        (RETURN_GOODS_NEVER, "أبداً"),
    ]

    id = models.AutoField(primary_key=True, db_column="PurchaseSettingsID")
    tenant = models.OneToOneField(
        Tenant,
        on_delete=models.CASCADE,
        db_column="TenantID",
        related_name="purchase_settings",
    )
    purchase_default_price_strategy = models.CharField(
        max_length=20,
        choices=STRATEGY_CHOICES,
        default=STRATEGY_LAST_PURCHASE,
        db_column="PurchaseDefaultPriceStrategy",
        help_text="استراتيجية تعبئة سعر الوحدة تلقائياً عند اختيار منتج في بند الشراء",
    )
    # T-A4: الصندوق الافتراضي للدفعات النقدية في فواتير الشراء (مرآة SalesSettings).
    default_cash_account = models.ForeignKey(
        Account,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        db_column="DefaultCashAccountID",
        related_name="purchase_settings_cash",
        help_text="حساب الصندوق الافتراضي للدفعات النقدية في فواتير الشراء",
    )
    # ISSUE #117: أمر الشراء خطوة اختيارية في سلسلة الشراء المحلي — مطفأً
    # (الافتراضي): السلسلة تصير طلبية ← عروض ← فاتورة بلا أمر شراء. المفتاح
    # يحكم **الإنشاء لا الرؤية**: أمرُ شراءٍ قائم يبقى مرئياً ومفتوحاً للاطّلاع
    # حتى بعد الإطفاء — وإلّا تُتِّمنا فواتيرَ تنسب نفسها إلى أمرٍ لا يُفتح.
    # `GoodsReceipt.invoice` مربوطٌ بالفاتورة لا بأمر الشراء فلا يقطع الاستلام،
    # ولا قيدَ محاسبياً لأمر الشراء فلا أثر في الدفاتر (#117).
    use_purchase_orders = models.BooleanField(
        default=False,
        db_column="UsePurchaseOrders",
        help_text="تفعيل خطوة «أمر الشراء» بين عرض السعر والفاتورة في سلسلة الشراء المحلي",
    )
    # استلام البضاعة مع الترحيل: مفعّل = الترحيل يُدخِل كل البنود للمستودع
    # الافتراضي فوراً (السلوك السابق). معطّل = الترحيل محاسبي فقط، والبضاعة
    # تُستلَم لاحقاً ببنودها من نافذة «استلام البضاعة» (مرآة stock_on_post للبيع).
    receive_on_post = models.BooleanField(
        default=True,
        db_column="ReceiveOnPost",
        help_text="إدخال بضاعة الفاتورة للمستودع تلقائياً عند الترحيل",
    )
    price_variance_account = models.ForeignKey(
        Account,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        db_column="PriceVarianceAccountID",
        related_name="purchase_settings_price_variance",
        help_text="حساب فروقات أسعار الشراء (مرتجع الإرسالية وإعادة تقييم الكلفة)؛ فارغ = حساب فروقات تكلفة المبيعات، وإلا 5105 يُنشأ تلقائياً",
    )
    return_goods_on_post = models.CharField(
        max_length=10,
        choices=RETURN_GOODS_ON_POST_CHOICES,
        default=RETURN_GOODS_ASK,
        db_column="ReturnGoodsOnPost",
        help_text="إخراج البضاعة المستلمة عند ترحيل مرتجع الفاتورة: اسأل / دائماً / أبداً",
    )
    # تسمية مستند الاستلام — لكل شركة عُرفها (إرسالية/إشعار استلام/مذكرة…).
    receipt_doc_label = models.CharField(
        max_length=50, default="إرسالية شراء", db_column="ReceiptDocLabel",
        help_text="اسم مستند الاستلام المرتبط بفاتورة كما يظهر في الشاشات والطباعة",
    )
    standalone_receipt_label = models.CharField(
        max_length=50, default="سند استلام", db_column="StandaloneReceiptLabel",
        help_text="اسم مستند الاستلام بلا فاتورة مرتبطة",
    )
    allow_standalone_receipt = models.BooleanField(
        default=True, db_column="AllowStandaloneReceipt",
        help_text="السماح بإنشاء سند استلام بلا فاتورة مرتبطة (بضاعة وصلت قبل فاتورتها)",
    )
    allow_edit_receipt = models.BooleanField(
        default=True, db_column="AllowEditReceipt",
        help_text="السماح بتعديل/إلغاء الإرسالية بعد حفظها (يعكس أثرها ويعيد تطبيقه)",
    )
    # الأرقام التسلسلية في بنود الشراء: مُطفأ افتراضياً فلا أثر على شركة لم تطلبه.
    # «إجباري» يمنع استلام بضاعة منتج تسلسلي بلا أرقام بعدد كميته.
    serial_entry_mode = models.CharField(
        max_length=20,
        choices=SERIAL_MODE_CHOICES,
        default=SERIAL_MODE_OFF,
        db_column="SerialEntryMode",
        help_text="إدخال الأرقام التسلسلية في بنود فاتورة الشراء: بدون/اختياري/إجباري",
    )
    # ── T-REORDER: بارامترات محرّك التجديد (`inventory/replenishment.py`) ──
    # ثلاثة أرقام تحكم اقتراح الحدّ الأدنى، ولكل شركة عُرفها: تاجرُ إطاراتٍ
    # يستورد من الصين مهلته شهران، وموزّعُ قطعٍ محلّي مهلته يومان — ورقمٌ واحد
    # مطبوعٌ في الكود يكذب على أحدهما.
    replenishment_window_days = models.PositiveSmallIntegerField(
        default=90, db_column="ReplenishmentWindowDays",
        help_text="نافذة تحليل المبيعات لحساب معدّل الصرف اليومي (بالأيام)",
    )
    default_lead_time_days = models.PositiveSmallIntegerField(
        default=14, db_column="DefaultLeadTimeDays",
        help_text="مهلة التوريد الافتراضية حين لا يكفي سجلّ الطلبيات لاشتقاقها (بالأيام)",
    )
    review_period_days = models.PositiveSmallIntegerField(
        default=30, db_column="ReviewPeriodDays",
        help_text="كل كم يوماً تراجع الطلب — تحدّد الحدّ الأقصى المقترَح فوق نقطة الطلب",
    )
    # ── #34: مقابض هولت والمسار التلقائي (ط11 على الخريطة) — كانت ثوابت
    # مطبوعة في `core/replenishment.py`، فلا شاشة تقدر تضبطها لشركةٍ بعينها.
    forecast_alpha = models.DecimalField(
        max_digits=4, decimal_places=2, default=Decimal("0.25"),
        validators=[MinValueValidator(Decimal("0.01")), MaxValueValidator(Decimal("0.99"))],
        db_column="ForecastAlpha",
        help_text="حساسية النظام للجديد — لو حسّيته بطيء بالتفاعل زِدها، ولو بيقفز مع كل طلبية شاذّة قلّلها",
    )
    forecast_beta = models.DecimalField(
        max_digits=4, decimal_places=2, default=Decimal("0.15"),
        validators=[MinValueValidator(Decimal("0.01")), MaxValueValidator(Decimal("0.99"))],
        db_column="ForecastBeta",
        help_text="حساسية الاتجاه — نفس فكرة حساسية الجديد لكن لسرعة تغيّر الاتجاه نفسه",
    )
    forecast_history_weeks = models.PositiveSmallIntegerField(
        default=26, validators=[MinValueValidator(6)], db_column="ForecastHistoryWeeks",
        help_text="كم أسبوعاً للوراء يبني عليها الاتجاه — أقصر من ستة أسابيع لا يكفي ليستقرّ",
    )
    forecast_trend_cap_ratio = models.DecimalField(
        max_digits=4, decimal_places=2, default=Decimal("0.33"),
        validators=[MinValueValidator(Decimal("0.01"))],
        db_column="ForecastTrendCapRatio",
        help_text="سقف الزيادة الأسبوعية كنسبة من البيع الأسبوعي — يمنع بيعة شاذّة من مضاعفة الحدّ",
    )
    forecast_safety_factor = models.DecimalField(
        max_digits=4, decimal_places=2, default=Decimal("1.28"),
        validators=[MinValueValidator(Decimal("0.01"))],
        db_column="ForecastSafetyFactor",
        help_text="حجم هامش الأمان — كلّما زاد اتّسع مخزون الأمان مقابل تذبذب دقّة التوقّعات",
    )
    updated_at = models.DateTimeField(auto_now=True, db_column="UpdatedAt")

    class Meta:
        db_table = "purchase_module_settings"
        managed = True

    def __str__(self):
        return f"PurchaseSettings(tenant={self.tenant_id})"


class LogisticsAccrualAllocation(models.Model):
    """توزيع سند صرف على مستحقٍّ لوجستي مرحَّل — مرآة `sales.SupplierPaymentAllocation`.

    السند (Dr ذمّة الطرف / Cr صندوق) يُوزَّع على استحقاق تخليصٍ للمخلّص، أو
    استحقاق شحنٍ لوكيل الشحن، أو إرساليةٍ محلية للناقل. ربطٌ بلا قيد: الدفتر لا
    يتغيّر، والمتبقّي يُحسب من `logistics/domain/party_accruals.py`. سندٌ بلا
    توزيع = «دفعة تحت الحساب». يُحتسب التوزيع ما دام سنده مرحَّلاً (كتوزيع الفواتير).

    المصدر سند صرفٍ **أو** إشعارٌ مدينٌ على الطرف (`note`) — خصمٌ منه يُطفئ مستحقّه كالسند،
    ويُحتسب ما دام الإشعار مرحَّلاً. مصدرٌ واحدٌ وهدفٌ واحد (قيدا قاعدة البيانات).
    """

    id = models.AutoField(primary_key=True, db_column='AccrualAllocationID')
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, db_column='TenantID')
    payment = models.ForeignKey(
        'sales.SupplierPayment', on_delete=models.CASCADE, null=True, blank=True,
        related_name='logistics_allocations', db_column='SupplierPaymentID',
    )
    note = models.ForeignKey(
        'sales.CreditDebitNote', on_delete=models.CASCADE, null=True, blank=True,
        related_name='accrual_allocations', db_column='CreditDebitNoteID',
    )
    clearance = models.ForeignKey(
        'LogisticsClearance', on_delete=models.CASCADE, null=True, blank=True,
        related_name='voucher_allocations', db_column='ClearanceID',
    )
    shipment = models.ForeignKey(
        'LogisticsShipment', on_delete=models.CASCADE, null=True, blank=True,
        related_name='freight_voucher_allocations', db_column='ShipmentID',
        help_text='استحقاق الشحن الدولي (freight_journal) لوكيل الشحن',
    )
    local_shipment = models.ForeignKey(
        'LocalShipment', on_delete=models.CASCADE, null=True, blank=True,
        related_name='voucher_allocations', db_column='LocalShipmentID',
    )
    amount = models.DecimalField(
        max_digits=18, decimal_places=2, db_column='Amount', help_text='بعملة السند')
    amount_base = models.DecimalField(
        max_digits=18, decimal_places=2, db_column='AmountBase',
        help_text='بالعملة الأساسية = المبلغ × سعر صرف السند — يُطرح من متبقّي المستحق')
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')

    class Meta:
        db_table = 'logistics_accrual_allocations'
        constraints = [
            models.CheckConstraint(
                name='accrual_allocation_one_source',
                condition=(
                    models.Q(payment__isnull=False, note__isnull=True)
                    | models.Q(payment__isnull=True, note__isnull=False)
                ),
            ),
            models.CheckConstraint(
                name='accrual_allocation_one_target',
                condition=(
                    models.Q(clearance__isnull=False, shipment__isnull=True, local_shipment__isnull=True)
                    | models.Q(clearance__isnull=True, shipment__isnull=False, local_shipment__isnull=True)
                    | models.Q(clearance__isnull=True, shipment__isnull=True, local_shipment__isnull=False)
                ),
            ),
        ]
        indexes = [models.Index(fields=['tenant', 'payment'], name='accr_alloc_tenant_pay_idx')]

    def __str__(self):
        return f"AccrualAllocation(payment={self.payment_id}, amount={self.amount})"


class AccrualLineSnapshot(models.Model):
    """بنود قيد استحقاقٍ لوجستي كما رُحِّل — لقطةٌ لكل قيد: الأصلي ثم كل «تعديل استحقاق».

    بنود التخليص (`LogisticsClearanceLine`) حالتُه الحالية وحدها، و«تعديل الاستحقاق» يكتب
    فوقها ويرحّل قيد فرق — فكانت بنود الأصل تضيع ولا يُعرف ما تغيّر. اللقطة تحفظها مع القيد
    (`logistics/domain/accrual_snapshots.py` يكتبها عند الترحيل والتعديل)، والفرق بين لقطتين
    متتاليتين هو تفصيل قيد التعديل. تفاصيلُ لا قيد: لا تمسّ الدفتر.

    `total` بالعملة الأساسية: الأصلي = دائن الطرف في قيده، والتعديل = المستحق بعده.
    `detailed=False`: بلا تفصيل (سطر «إجمالي» من قيدٍ قديم، أو مبلغ الشحن/الإرسالية الواحد)
    — تُعبّأ بنودُه لاحقاً بمجموعٍ مطابق بالقرش.
    """

    KIND_CHOICES = [('clearance', 'تخليص'), ('freight', 'شحن الوكيل'), ('local', 'نقل محلي')]
    ROLE_ORIGINAL = 'original'
    ROLE_ADJUSTMENT = 'adjustment'
    ROLE_CHOICES = [(ROLE_ORIGINAL, 'الاستحقاق الأصلي'), (ROLE_ADJUSTMENT, 'تعديل استحقاق')]

    id = models.AutoField(primary_key=True, db_column='AccrualSnapshotID')
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, db_column='TenantID')
    kind = models.CharField(max_length=16, choices=KIND_CHOICES, db_column='Kind')
    clearance = models.ForeignKey(
        'LogisticsClearance', on_delete=models.CASCADE, null=True, blank=True,
        related_name='accrual_snapshots', db_column='ClearanceID',
    )
    shipment = models.ForeignKey(
        'LogisticsShipment', on_delete=models.CASCADE, null=True, blank=True,
        related_name='freight_accrual_snapshots', db_column='ShipmentID',
    )
    local_shipment = models.ForeignKey(
        'LocalShipment', on_delete=models.CASCADE, null=True, blank=True,
        related_name='accrual_snapshots', db_column='LocalShipmentID',
    )
    journal = models.OneToOneField(
        JournalHeader, on_delete=models.CASCADE, related_name='accrual_snapshot',
        db_column='JournalID',
    )
    role = models.CharField(max_length=16, choices=ROLE_CHOICES, db_column='Role')
    lines = models.JSONField(default=list, db_column='Lines', help_text='[{label, type, amount}] بالعملة الأساسية')
    total = models.DecimalField(max_digits=18, decimal_places=2, db_column='Total')
    detailed = models.BooleanField(default=True, db_column='Detailed')
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, db_column='CreatedBy',
        related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')

    class Meta:
        db_table = 'logistics_accrual_line_snapshots'
        constraints = [
            models.CheckConstraint(
                name='accrual_snapshot_one_document',
                condition=(
                    models.Q(clearance__isnull=False, shipment__isnull=True, local_shipment__isnull=True)
                    | models.Q(clearance__isnull=True, shipment__isnull=False, local_shipment__isnull=True)
                    | models.Q(clearance__isnull=True, shipment__isnull=True, local_shipment__isnull=False)
                ),
            ),
        ]
        indexes = [models.Index(fields=['tenant', 'kind'], name='accr_snap_tenant_kind_idx')]

    def __str__(self):
        return f"AccrualLineSnapshot({self.kind}, journal={self.journal_id}, {self.role})"


# ── PB-1: لوحة أسعار الاستيراد ──────────────────────────────────────────────
# جدولُ مقارنةٍ بحت لجولة تسعير: صفوفٌ = بنود، أعمدةٌ = موردون، خلايا = أسعار.
# **منفصلةٌ بنيوياً عن `SupplierQuotation`/`PurchaseRFQ`**: لا سلسلة حالات ولا
# ترقيم ولا قيد ولا مخزون ولا تحويل — ما يُكتب هنا لا يمسّ أيّ مستندٍ آخر.
class PriceBoard(models.Model):
    id = models.AutoField(primary_key=True, db_column='PriceBoardID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='price_boards',
    )
    title = models.CharField(max_length=200, db_column='Title')
    notes = models.TextField(blank=True, default='', db_column='Notes')
    is_archived = models.BooleanField(default=False, db_column='IsArchived')
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='CreatedBy_UserID', related_name='created_price_boards',
    )
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')
    updated_at = models.DateTimeField(auto_now=True, db_column='UpdatedAt')

    class Meta:
        db_table = 'price_boards'
        ordering = ['-updated_at', '-id']
        indexes = [
            models.Index(fields=['tenant', 'is_archived', '-updated_at'],
                         name='idx_pb_tenant_archived'),
        ]

    def __str__(self):
        return self.title


class PriceBoardItem(models.Model):
    """صفّ اللوحة. `product` اختياري و`SET_NULL` عمداً: لوحةُ مقارنةٍ لا تحجب
    حذف منتج — والاسم (`name`) يبقى فيُقرأ الصفّ بعد الحذف."""

    id = models.AutoField(primary_key=True, db_column='PriceBoardItemID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='price_board_items',
    )
    board = models.ForeignKey(
        PriceBoard, on_delete=models.CASCADE, db_column='PriceBoardID',
        related_name='items',
    )
    seq = models.PositiveIntegerField(default=1, db_column='Seq')
    name = models.CharField(max_length=255, db_column='Name')
    product = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='ProductID', related_name='price_board_items',
    )
    unit_of_measure = models.CharField(
        max_length=20, blank=True, default='', db_column='UnitOfMeasure',
    )
    quantity = models.DecimalField(
        max_digits=18, decimal_places=3, null=True, blank=True, db_column='Quantity',
    )
    note = models.TextField(blank=True, default='', db_column='Note')

    class Meta:
        db_table = 'price_board_items'
        ordering = ['seq', 'id']
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(name=''), name='price_board_item_named',
            ),
        ]

    def __str__(self):
        return self.name


class PriceBoardSupplier(models.Model):
    """عمود اللوحة (مورّد). عملتُه وسعرُ صرفها **يُحسمان عند الكتابة** ويُخزَّنان
    على العمود — لا تُعاد قراءة سعر الصرف لاحقاً فتتغيّر قيمة الخلية بصمت (نفس
    مبدأ `SupplierQuotation.exchange_rate`). غيابُ سعرٍ مسجَّل لعملةٍ غير الأساس
    خطأٌ صريح لا 1 صامتة (`logistics.services` — `resolve_price_board_rate`)."""

    id = models.AutoField(primary_key=True, db_column='PriceBoardSupplierID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='price_board_suppliers',
    )
    board = models.ForeignKey(
        PriceBoard, on_delete=models.CASCADE, db_column='PriceBoardID',
        related_name='suppliers',
    )
    seq = models.PositiveIntegerField(default=1, db_column='Seq')
    supplier_name = models.CharField(max_length=200, db_column='SupplierName')
    supplier = models.ForeignKey(
        Partner, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='SupplierID', related_name='price_board_suppliers',
    )
    currency = models.ForeignKey(
        Currency, on_delete=models.PROTECT, db_column='CurrencyID',
        related_name='price_board_suppliers',
    )
    exchange_rate = models.DecimalField(
        max_digits=18, decimal_places=6, db_column='ExchangeRate',
    )
    offer_date = models.DateField(null=True, blank=True, db_column='OfferDate')
    terms = models.TextField(blank=True, default='', db_column='Terms')
    # رابط Google Drive ملصوقٌ أو ملفٌّ مرفوع — كلاهما {name,url,type,size}.
    attachments = models.JSONField(
        default=list, blank=True, db_column='Attachments',
        help_text='[{name,url,type,size}] مرفقات عرض المورد',
    )

    class Meta:
        db_table = 'price_board_suppliers'
        ordering = ['seq', 'id']
        constraints = [
            models.CheckConstraint(
                condition=models.Q(exchange_rate__gt=0),
                name='price_board_supplier_rate_gt_zero',
            ),
        ]

    def __str__(self):
        return self.supplier_name


class PriceBoardPrice(models.Model):
    """خليّة اللوحة: سعر الوحدة لبندٍ عند مورّد، بعملة عمود المورّد."""

    id = models.AutoField(primary_key=True, db_column='PriceBoardPriceID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='price_board_prices',
    )
    board_item = models.ForeignKey(
        PriceBoardItem, on_delete=models.CASCADE, db_column='PriceBoardItemID',
        related_name='prices',
    )
    board_supplier = models.ForeignKey(
        PriceBoardSupplier, on_delete=models.CASCADE, db_column='PriceBoardSupplierID',
        related_name='prices',
    )
    unit_price = models.DecimalField(max_digits=18, decimal_places=4, db_column='UnitPrice')
    note = models.TextField(blank=True, default='', db_column='Note')

    class Meta:
        db_table = 'price_board_prices'
        constraints = [
            models.UniqueConstraint(
                fields=['board_item', 'board_supplier'], name='uniq_price_board_cell',
            ),
            models.CheckConstraint(
                condition=models.Q(unit_price__gte=0),
                name='price_board_price_gte_zero',
            ),
        ]

    def __str__(self):
        return f"{self.board_item_id}×{self.board_supplier_id}={self.unit_price}"


# ── PRET-M1: فصل مرتجعات الشراء (مرتجع الإرسالية + التخصيص + سجلّ الإسناد الخلفي) ──

class GoodsReturn(models.Model):
    """مرتجع إرسالية شراء (GRR-XXXX) — يعكس استلام البضاعة للمخزن دون المساس بذمّة المورد."""

    STATUS_DRAFT = 'draft'
    STATUS_POSTED = 'posted'
    STATUS_VOID = 'void'
    STATUS_CHOICES = [
        (STATUS_DRAFT, 'مسودة'),
        (STATUS_POSTED, 'مرحّل'),
        (STATUS_VOID, 'ملغى'),
    ]

    id = models.AutoField(primary_key=True, db_column='GoodsReturnID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='goods_returns',
    )
    branch = models.ForeignKey(
        'tenants.Branch', on_delete=models.PROTECT, null=True, blank=True,
        db_column='BranchID', related_name='goods_returns',
    )
    return_number = models.CharField(max_length=50, db_column='ReturnNumber')
    return_date = models.DateField(db_column='ReturnDate')
    partner = models.ForeignKey(
        Partner, on_delete=models.PROTECT, null=True, blank=True,
        db_column='PartnerID', related_name='goods_returns',
    )
    invoice = models.ForeignKey(
        PurchaseInvoice, on_delete=models.PROTECT, null=True, blank=True,
        db_column='PurchaseInvoiceID', related_name='goods_returns',
    )
    receipt = models.ForeignKey(
        GoodsReceipt, on_delete=models.PROTECT, null=True, blank=True,
        db_column='GoodsReceiptID', related_name='goods_returns',
    )
    journal = models.ForeignKey(
        JournalHeader, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='JournalID', related_name='goods_returns',
    )
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default=STATUS_DRAFT,
        db_column='Status',
    )
    auto_created_by = models.ForeignKey(
        PurchaseInvoice, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='AutoCreatedByInvoiceID', related_name='auto_goods_returns',
        help_text='مرتجع الفاتورة الذي أنشأ مرتجع الإرسالية هذا آلياً عند الترحيل',
    )
    notes = models.CharField(max_length=500, blank=True, default='', db_column='Notes')
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')
    updated_at = models.DateTimeField(auto_now=True, db_column='UpdatedAt')
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='CreatedBy_UserID', related_name='goods_returns',
    )

    class Meta:
        db_table = 'purchase_module_goods_returns'
        managed = True
        ordering = ['-return_date', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['tenant', 'return_number'],
                name='uniq_goods_return_number_per_tenant',
            ),
        ]

    def __str__(self):
        return f"{self.return_number} — فاتورة {self.invoice_id or '—'}"


class GoodsReturnLine(models.Model):
    """بند مرتجع الإرسالية — يرتبط اختيارياً ببند الاستلام وبند الفاتورة وبحركة المخزون."""

    id = models.AutoField(primary_key=True, db_column='GoodsReturnLineID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='goods_return_lines',
    )
    goods_return = models.ForeignKey(
        GoodsReturn, on_delete=models.CASCADE,
        db_column='GoodsReturnID', related_name='lines',
    )
    receipt_line = models.ForeignKey(
        GoodsReceiptLine, on_delete=models.PROTECT, null=True, blank=True,
        db_column='GoodsReceiptLineID', related_name='return_lines',
    )
    item = models.ForeignKey(
        PurchaseInvoiceItem, on_delete=models.PROTECT, null=True, blank=True,
        db_column='InvoiceItemID', related_name='goods_return_lines',
    )
    product = models.ForeignKey(
        Product, on_delete=models.PROTECT,
        db_column='ProductID', related_name='goods_return_lines',
    )
    warehouse = models.ForeignKey(
        'inventory.Warehouse', on_delete=models.PROTECT, null=True, blank=True,
        db_column='WarehouseID', related_name='goods_return_lines',
    )
    quantity = models.DecimalField(max_digits=18, decimal_places=4, db_column='Quantity')
    clearing_unit_cost = models.DecimalField(
        max_digits=18, decimal_places=4, null=True, blank=True,
        db_column='ClearingUnitCost',
    )
    serials = models.JSONField(
        default=list, blank=True, db_column='Serials',
        help_text='الأرقام التسلسلية المحددة للوحدات المرتجعة في هذا السطر',
    )
    movement = models.ForeignKey(
        'inventory.StockMovement', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='MovementID', related_name='goods_return_lines',
    )

    class Meta:
        db_table = 'purchase_module_goods_return_lines'
        managed = True
        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0),
                name='goods_return_line_qty_gt_zero',
            ),
        ]

    def __str__(self):
        return f"GRRLine {self.id} return={self.goods_return_id}"


class PurchaseReturnAllocation(models.Model):
    """تخصيص مرتجع فاتورة الشراء على فاتورة شراء (الأصلية أو أخرى لنفس المورد)."""

    id = models.AutoField(primary_key=True, db_column='PurchaseReturnAllocationID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='purchase_return_allocations',
    )
    purchase_return = models.ForeignKey(
        PurchaseInvoice, on_delete=models.CASCADE,
        db_column='PurchaseReturnID', related_name='return_allocations',
    )
    invoice = models.ForeignKey(
        PurchaseInvoice, on_delete=models.PROTECT,
        db_column='PurchaseInvoiceID', related_name='purchase_return_allocations',
    )
    amount = models.DecimalField(max_digits=18, decimal_places=2, db_column='Amount')
    amount_base = models.DecimalField(max_digits=18, decimal_places=2, db_column='AmountBase')
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')

    class Meta:
        db_table = 'purchase_module_return_allocations'
        managed = True
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gt=0),
                name='purchase_return_alloc_amount_gt_zero',
            ),
            models.UniqueConstraint(
                fields=['purchase_return', 'invoice'],
                name='uniq_purchase_return_alloc_pair',
            ),
        ]
        indexes = [
            models.Index(fields=['tenant'], name='pret_alloc_tenant_idx'),
        ]

    def __str__(self):
        return f"PurchaseReturnAllocation(ret={self.purchase_return_id}, inv={self.invoice_id}, amount={self.amount})"


class PurchaseReturnBackfill(models.Model):
    """سجلّ الإسناد الخلفي لمرتجعات الشراء القديمة وأساس الفواتير — يمكّن التراجع الدقيق."""

    STATUS_APPLIED = 'applied'
    STATUS_EXCEPTION = 'exception'
    STATUS_ROLLED_BACK = 'rolled_back'
    STATUS_CHOICES = [
        (STATUS_APPLIED, 'مطبَّق'),
        (STATUS_EXCEPTION, 'استثناء'),
        (STATUS_ROLLED_BACK, 'متراجَع عنه'),
    ]

    id = models.AutoField(primary_key=True, db_column='BackfillID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='purchase_return_backfills',
    )
    run_id = models.CharField(max_length=36, db_index=True, db_column='RunID')
    unit_key = models.CharField(max_length=64, blank=True, default='', db_column='UnitKey')
    invoice = models.ForeignKey(
        PurchaseInvoice, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='PurchaseInvoiceID', related_name='backfill_records',
    )
    item = models.ForeignKey(
        PurchaseInvoiceItem, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='InvoiceItemID', related_name='backfill_records',
    )
    source_return_item = models.ForeignKey(
        PurchaseInvoiceItem, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='SourceReturnItemID', related_name='source_backfill_records',
    )
    field = models.CharField(max_length=64, db_column='Field')
    value_before = models.TextField(null=True, blank=True, db_column='ValueBefore')
    value_after = models.TextField(null=True, blank=True, db_column='ValueAfter')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, db_column='Status')
    reason = models.CharField(max_length=255, blank=True, default='', db_column='Reason')
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')

    class Meta:
        db_table = 'purchase_module_return_backfills'
        managed = True

    def __str__(self):
        return f"Backfill({self.run_id}, inv={self.invoice_id}, {self.field}, {self.status})"


# Automatically connect signals for the logistics app
import logistics.signals
