"""P-H-1/3: Business-logic services for logistics app.

Mirrors sales/services.py patterns for attached payment vouchers (M2-T3)
and AP account resolution.
"""

import logging
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction

from accounting.models import Account, Cheque
from core.active_guard import assert_active_for_posting
from core.payments import document_payment_summary
from django.utils import timezone

logger = logging.getLogger(__name__)

# T-PCTX: أنواع حركات المخزون التي يسبّبها **مستند فاتورة الشراء نفسه**.
# سند الاستلام المستقلّ (GR/IR) يحمل `GOODS_RECEIPT` بمعرّف السند لا الفاتورة،
# فلا يدخل هنا — تبويب الفاتورة يقول ما فعلته هي.
PURCHASE_STOCK_REFERENCE_TYPES = ("PURCHASE_INVOICE", "PURCHASE_RETURN")

GR_IR_ACCOUNT_CODE = "2110"
GR_IR_ACCOUNT_NAME = "بضاعة مُستلَمة لم تُفوتَر (GR/IR Clearing)"

PRICE_VARIANCE_ACCOUNT_CODE = "5105"
PRICE_VARIANCE_ACCOUNT_NAME = "فروقات أسعار الشراء"

DEC = Decimal("0.01")
# دقّة الكميات = دقّة العمود نفسه (`decimal_places=4`). التقريب صريحٌ هنا كي لا
# يخرج «الباقي» مرّةً «1550.0000» ومرّةً «0» فيختلف شكل الرقم بين حالتين.
QTY = Decimal("0.0001")


def _fmt_qty(value: Decimal) -> str:
    q = Decimal(str(value or 0)).quantize(QTY)
    if q == q.to_integral_value():
        return str(int(q))
    return format(q, 'f').rstrip('0').rstrip('.')


def materialize_quotation_draft_parties(quotation, *, user=None):
    """T-DRAFTPARTY: يحوّل المورد/المنتجات **المبدئية** في عرض السعر إلى سجلات حقيقية.

    عرض السعر يُكتب أثناء الاستكشاف: المورد قد يكون اسماً سمعه المشتري، والمنتج
    نصاً في رسالة. لا شيء من ذلك يدخل دفتر الشركاء أو فهرس المنتجات حتى **لحظة
    التحويل** إلى صفقة/طلبية/فاتورة — عندها فقط صار القرار حقيقياً.

    المطابقة بالاسم أولاً: الاسم الموجود مسبقاً يُعاد استعماله، فلا يتضاعف مورد
    أو منتج لأن العرض كُتب يدوياً. مصدر واحد يستدعيه طُرق التحويل الثلاثة.

    #21: مطابقة المنتج **مطبَّعة** لا حرفية (`inventory.services
    .find_by_normalized_name`) — نفس قاعدة اقتراح «هذا موجود» في شاشة تسجيل
    المنتج، موضعٌ ثانٍ لدالّةٍ واحدة لا نسخةٍ ثانية منها.
    """
    from django.db import IntegrityError

    from inventory.models import Product
    from inventory.services import (
        build_normalized_name_index, create_product_with_family,
        normalize_product_name, generate_next_sku,
    )
    from logistics.models import SupplierQuotation
    from partners.models import Partner

    created_supplier = None
    created_products = []

    if quotation.supplier_id is None:
        name = (quotation.supplier_draft_name or '').strip()
        if not name:
            raise ValidationError('عرض السعر بلا مورد — اختر مورداً أو اكتب اسمه قبل التحويل.')
        supplier = Partner.objects.filter(
            tenant_id=quotation.tenant_id, partner_type='Supplier', name=name,
        ).first()
        if supplier is None:
            supplier = Partner.objects.create(
                tenant_id=quotation.tenant_id,
                name=name,
                partner_type='Supplier',
                supplier_scope=(
                    Partner.SUPPLIER_SCOPE_INTERNATIONAL
                    if quotation.scope == SupplierQuotation.SCOPE_IMPORT
                    else Partner.SUPPLIER_SCOPE_LOCAL
                ),
            )
            created_supplier = supplier
        quotation.supplier = supplier
        quotation.supplier_draft_name = ''
        quotation.save(update_fields=['supplier', 'supplier_draft_name', 'updated_at'])
        logger.info(
            'quotation.materialize supplier quotation=%s partner=%s created=%s',
            quotation.pk, supplier.pk, created_supplier is not None,
        )

    # استعلام طازج لا ذاكرة prefetch: المستدعون يجلبون `lines__product` قبل النداء،
    # فالقراءة من الذاكرة تعطي منتجات قديمة بعد الإنشاء.
    # #21: فهرس الأسماء المطبَّعة يُبنى **مرّةً** لا مرّةً لكل بند — المطابقة
    # العربية بايثونية حتماً (لا SQL يطبّع الألف/الهمزة)، فمسحٌ داخل الحلقة كان
    # يحمّل أصناف الشركة كلَّها لكل سطر: عرضٌ بخمسين بنداً على شركةٍ بـ1490
    # صنفاً = 74,500 صفّاً. ويُحدَّث بما يُنشأ هنا كي لا يتكرّر اسمٌ في العرض نفسه.
    name_index = build_normalized_name_index(
        Product.objects.filter(tenant_id=quotation.tenant_id)
    )
    for line in quotation.lines.select_related('product').all():
        if line.product_id:
            continue
        name = (line.name_snapshot or '').strip()
        if not name:
            raise ValidationError(
                f'بند بلا اسم في العرض {quotation.quotation_number} — أكمل البنود قبل التحويل.'
            )
        product = name_index.get(normalize_product_name(name))
        if product is None:
            # تفرّد SKU يضمنه قيد unique(tenant, sku) — نعيد المحاولة عند السباق
            # كما في مسار إنشاء المنتج العادي. #20: المسار الثاني لإنشاء منتجٍ في
            # الخادم — يمرّ بنقطة الإنشاء الموحّدة كي لا يُسرّب براندًا بلا أبٍ فوقه.
            for _ in range(5):
                try:
                    _family, product = create_product_with_family(
                        tenant=quotation.tenant,
                        sku=generate_next_sku(quotation.tenant),
                        name_ar=name,
                    )
                    break
                except IntegrityError:
                    product = None
            if product is None:
                raise ValidationError('تعذّر توليد رقم منتج — أعد المحاولة.')
            created_products.append(product)
        name_index.setdefault(normalize_product_name(name), product)
        line.product = product
        line.save(update_fields=['product'])
        logger.info(
            'quotation.materialize product quotation=%s line=%s product=%s created=%s',
            quotation.pk, line.pk, product.pk, product in created_products,
        )

    if created_supplier is not None or created_products:
        logger.info(
            'quotation.materialize done quotation=%s new_supplier=%s new_products=%s',
            quotation.pk,
            getattr(created_supplier, 'pk', None),
            [p.pk for p in created_products],
        )
    return created_supplier, created_products


@transaction.atomic
def convert_local_quotation_to_order(quotation, *, user=None):
    """حوّل عرض شراء محلي مقبول إلى طلبية شراء واحدة قابلة لإعادة المحاولة."""
    from accounting.services import next_document_number
    from logistics.models import (
        PurchaseOrder,
        PurchaseOrderLine,
        SupplierQuotation,
    )

    quotation = (
        SupplierQuotation.objects.select_for_update()
        .select_related('tenant', 'supplier', 'currency')
        .prefetch_related('lines__product')
        .get(pk=quotation.pk)
    )
    # ISSUE #112: quotation.local_order صار FK عكسياً (manager) لا وصولاً
    # مباشراً بعد رفع OneToOne — .first() يحلّ محلّ except DoesNotExist.
    existing_order = quotation.local_order.first()
    if existing_order is not None:
        return existing_order, False

    if quotation.scope != SupplierQuotation.SCOPE_LOCAL:
        raise ValidationError('يمكن تحويل عروض الشراء المحلية فقط إلى طلبية شراء.')
    if quotation.status != SupplierQuotation.STATUS_ACCEPTED:
        raise ValidationError('يجب اعتماد عرض الشراء قبل تحويله إلى طلبية.')

    # ISSUE #117: المفتاح يحكم الإنشاء لا الرؤية — لا طلبية جديدة مطفأً، لكن
    # طلبيةً قائمة (سُطر 158) تعود كما هي بلا حجب.
    settings_obj = get_or_create_purchase_settings(quotation.tenant)
    if not settings_obj.use_purchase_orders:
        raise ValidationError(
            'خطوة أمر الشراء معطّلة من إعدادات الشراء — التسلسل الافتراضي طلبية ← عروض ← فاتورة.'
        )

    # T-DRAFTPARTY: المورد/المنتجات المبدئية تصير سجلات حقيقية هنا لا قبل ذلك.
    materialize_quotation_draft_parties(quotation, user=user)

    # طازج بعد تجسيد المبدئيّ: ذاكرة prefetch السابقة تحمل منتجات فارغة.
    lines = list(quotation.lines.select_related('product').all())
    if not lines:
        raise ValidationError('لا يمكن تحويل عرض سعر بلا منتجات.')
    assert_active_for_posting(
        partner=quotation.supplier, products=[line.product for line in lines],
        action='تحويل', document_label='عرض السعر',
    )
    number = next_document_number(quotation.tenant_id, 'purchase_order')
    order = PurchaseOrder.objects.create(
        tenant=quotation.tenant,
        order_number=f'PO-{number:04d}',
        supplier=quotation.supplier,
        quotation=quotation,
        order_date=quotation.quotation_date,
        expected_delivery_date=quotation.valid_until,
        currency=quotation.currency,
        exchange_rate=quotation.exchange_rate,
        subtotal=quotation.subtotal,
        discount_amount=quotation.discount_amount,
        tax_rate=quotation.tax_rate,
        tax_amount=quotation.tax_amount,
        grand_total=quotation.grand_total,
        shipping_cost=quotation.shipping_cost_estimate,
        is_shipping_included=quotation.is_shipping_included,
        shipping_method=quotation.shipping_method,
        payment_method=quotation.payment_method,
        delivery_days=quotation.delivery_days,
        notes=quotation.notes,
        created_by=user if user and getattr(user, 'is_authenticated', False) else None,
    )
    PurchaseOrderLine.objects.bulk_create([
        PurchaseOrderLine(
            tenant=quotation.tenant,
            order=order,
            product=line.product,
            seq=line.seq,
            name_snapshot=line.name_snapshot,
            description_line=line.description_line,
            quantity=line.quantity,
            unit_price=line.unit_price,
            line_total=line.line_total,
        )
        for line in lines
    ])
    quotation.status = SupplierQuotation.STATUS_CONVERTED
    quotation.save(update_fields=['status', 'updated_at'])
    return order, True


def _next_purchase_invoice_number(tenant) -> str:
    """أعلى رقم INV-#### مستعمل لهذه الشركة + 1 — الترقيم لا يعتمد على العدّ."""
    import re

    from logistics.models import PurchaseInvoice

    numbers = PurchaseInvoice.objects.filter(
        tenant=tenant,
        invoice_number__startswith='INV-',
    ).values_list('invoice_number', flat=True)
    last_number = max(
        (
            int(match.group(1))
            for value in numbers
            if (match := re.match(r'^INV-(\d+)$', str(value or '')))
        ),
        default=0,
    )
    return f'INV-{last_number + 1:04d}'


def _draft_purchase_invoice_from_document(
    source, *, lines, invoice_name, invoice_date, supplier, shipping_cost,
    user=None, document_label='المستند', **extra_fields,
):
    """فاتورة شراء محلية **مسودة** من مستند سابق (طلبية أو عرض سعر).

    مصدر واحد للطريقين: لا قيد ولا حركة مخزون قبل الترحيل/الاستلام، ونفس عقد
    البنود والضريبة في الحالتين — فلا تختلف فاتورةٌ عن أخرى بحسب طريق وصولها.
    وحارس «غير نشط» هنا أيضاً مرّةً واحدة للطريقين: مورّدٌ أو صنفٌ أُوقف بعد حفظ
    المصدر لا يتحوّل إلى فاتورة (`document_label` = اسم المصدر في الرسالة).
    """
    from logistics.models import PurchaseInvoice, PurchaseInvoiceItem
    from inventory.services import product_display_name

    lines = list(lines)
    assert_active_for_posting(
        partner=supplier, products=[line.product for line in lines],
        action='تحويل', document_label=document_label,
    )
    name_max_length = PurchaseInvoiceItem._meta.get_field('name').max_length

    invoice = PurchaseInvoice.objects.create(
        tenant=source.tenant,
        invoice_number=_next_purchase_invoice_number(source.tenant),
        invoice_name=invoice_name,
        invoice_date=invoice_date,
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        partner=supplier,
        currency=source.currency,
        exchange_rate=source.exchange_rate,
        subtotal=source.subtotal,
        discount_amount=source.discount_amount,
        tax_rate=source.tax_rate,
        tax_amount=source.tax_amount,
        shipping_cost=shipping_cost,
        shipping_included=source.is_shipping_included,
        grand_total=source.grand_total,
        status='draft',
        receipt_status=PurchaseInvoice.RECEIPT_NOT,
        notes=source.notes,
        payment_type=PurchaseInvoice.PAYMENT_TYPE_CREDIT,
        created_by=user if user and getattr(user, 'is_authenticated', False) else None,
        **extra_fields,
    )
    PurchaseInvoiceItem.objects.bulk_create([
        PurchaseInvoiceItem(
            invoice=invoice,
            product=line.product,
            # #42: هذا القيد يفيض عمود ٢٥٥ (يبلغ ٣٠٣ في أسوأ حال) — القصّ بحدّ
            # العمود نفسه، مقروءاً من النموذج لا رقماً مطبوعاً.
            name=(line.name_snapshot or product_display_name(line.product))[:name_max_length],
            quantity=line.quantity,
            unit_price=line.unit_price,
            total_price=line.line_total,
            seq=line.seq,
            name_snapshot=line.name_snapshot,
            description_line=line.description_line[:500],
            line_currency=source.currency,
            line_exchange_rate=source.exchange_rate,
            is_taxable=bool(source.tax_rate),
            vat_percent=source.tax_rate,
        )
        for line in lines
    ])
    return invoice


@transaction.atomic
def confirm_purchase_order(order):
    """تأكيد طلبية الشراء — القاعدة الوحيدة، أينما جاء التأكيد.

    كانت هذه الشروط تعيش **داخل `PurchaseOrderViewSet.confirm`** وحدها. ولمّا
    صار المورّد يقدر أن يقبل الطلبية من رابط المشاركة العام، كان أمام `docshare`
    طريقان: أن ينسخها (فتصير قاعدتان تنحرفان عند أول تعديل)، أو أن يستورد
    `logistics.views` — و`.importlinter` يمنعه بعقد `no-cross-app-internals`.
    فاستُخرجت إلى خدمة يستدعيها الطرفان.

    وحالةُ «مؤكدة» واحدةٌ مهما كان المُقِرّ: أن نضغط نحن «تأكيد» بعد مكالمةٍ مع
    المصنع، أو أن يضغط المصنع «موافق» على الرابط — كلاهما يقول إن الطلبية
    مُتَّفقٌ عليها. **ومَن أقرّ ومتى** يُسجَّل في `DocumentShare` (الاسم والتوقيت
    وIP) وفي `ActivityLog`، لا في عمود الحالة.
    """
    from logistics.models import PurchaseOrder

    locked = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
    if locked.status == PurchaseOrder.STATUS_CONFIRMED:
        return locked
    if locked.status != PurchaseOrder.STATUS_DRAFT:
        raise ValidationError('يمكن تأكيد الطلبية المسودة فقط.')
    order_lines = list(locked.lines.select_related('product'))
    if not order_lines:
        raise ValidationError('لا يمكن تأكيد طلبية بلا منتجات.')
    # مورّدٌ أو صنفٌ أُوقف بعد حفظ المسودّة ⇒ لا تأكيد، أياً كان المُقِرّ (نحن
    # أو المورّد من رابط المشاركة العام — القاعدة هنا لا في الـview).
    assert_active_for_posting(
        partner=locked.supplier, products=[line.product for line in order_lines],
        action='تأكيد', document_label='الطلبية',
    )
    locked.status = PurchaseOrder.STATUS_CONFIRMED
    locked.save(update_fields=['status', 'updated_at'])
    logger.info(
        'purchase_order.confirm order=%s tenant=%s', locked.id, locked.tenant_id,
    )
    return locked


@transaction.atomic
def submit_rfq_supplier_quote(
    recipient, *, name: str, prices: dict, ip: str = '', currency_id=None,
    general_note: str = '', notes: dict | None = None,
):
    """يُنشئ أو يحدّث عرض السعر المتولّد من ردّ المورّد على رابطه الخاص (ISSUE #115).

    القاعدة الوحيدة التي تكتب `SupplierQuotation` من رابطٍ عام — تُستدعى من
    `docshare/documents/purchase_docs.py` (`_apply_purchase_rfq_quote`) وحدها،
    نفس نمط `confirm_purchase_order` أعلاه. `docshare` لا يستورد شيئاً من هنا
    غير هذه الدالّة، فيبقى جاهلاً بشكل `PurchaseRFQRecipient`/`SupplierQuotation`.

    **ISSUE #133 غ٢**: `currency_id` اختياريّ — موردٌ أجنبيّ (والاستيراد
    مورّدوه أجانب بالتعريف) يكتب بعملته لا عملتنا. غيابه أو موافقته لعملة
    الأساس يُبقي السلوك القديم حرفياً (عملة الأساس، سعر صرف = 1). عملةٌ أخرى
    تُحوَّل بسعر صرفٍ يُحسَم **الآن** (`accounting.services.get_exchange_rate`)
    ويُحفظ على العرض — فيصير «سعر صرف المستند نفسه» الذي تُحاكم إليه مصفوفة
    المقارنة لاحقاً (`comparison/`)، لا سعر اليوم المتغيّر عند كل قراءة.

    **الفرق عن عرضٍ يُدخله موظف**: هذا يتولّد **باسم المورّد** لا موظفنا،
    ومرّةً واحدة لكل مستقبِل (`PurchaseRFQRecipient.quotation` OneToOne) —
    الرد الثاني من نفس الرابط يُحدِّث بنود العرض نفسه، لا ينشئ عرضاً ثانياً.

    **ISSUE #133 غ٣**: `general_note` (ملاحظة المورّد العامة على الطلبية كلّها)
    و`notes` (‏`{line_id: raw_note}` — ملاحظته على كلّ بند) اختياريّان
    ويُكتبان هنا وحدها — نفس نقطة الكتابة الوحيدة لـ`entry_source`/`rfq_line`
    في #122. القاعدةُ الوحيدة التي تكتب `SupplierQuotationLine.supplier_note`
    و`SupplierQuotation.general_note` — محرِّرُ العروض الداخليّ يقرؤهما فقط
    (`SupplierQuotationLineSerializer`/`SupplierQuotationSerializer`، للقراءة
    فقط بنيوياً)، فنصّ المورّد يبقى كما كتبه عند خلاف.
    """
    from logistics.models import PurchaseRFQ, SupplierQuotation, SupplierQuotationLine

    notes = notes or {}

    rfq = PurchaseRFQ.objects.select_for_update().get(pk=recipient.rfq_id)
    if rfq.status != PurchaseRFQ.STATUS_SENT:
        raise ValidationError('لم تعد الطلبية تقبل الأسعار — أُغلقت أو أُلغيت.')

    rfq_lines = list(rfq.lines.all())
    if not rfq_lines:
        raise ValidationError('لا بنود في هذه الطلبية.')

    parsed_prices = {}
    for line in rfq_lines:
        raw = prices.get(line.id)
        if raw in (None, ''):
            raise ValidationError('الرجاء إدخال سعر لكل بند.')
        try:
            price = Decimal(str(raw))
        except (InvalidOperation, ValueError, TypeError):
            raise ValidationError('سعر غير صالح.')
        if price < 0:
            raise ValidationError('السعر لا يمكن أن يكون سالباً.')
        parsed_prices[line.id] = price

    from tenants.models import Currency

    # لا حقل عملة على `PurchaseRFQ` نفسها (طلبيةٌ بلا أسعار) — العرض المتولّد
    # يحتاج واحدة، فيُختار الأساس افتراضياً. نفس نمط `create_purchase_return`.
    base_currency = (
        Currency.objects.filter(IsBaseCurrency=True).first()
        or Currency.objects.order_by('CurrencyID').first()
    )
    if base_currency is None:
        raise ValidationError('لا توجد عملة معرّفة للشركة.')

    def _resolve_quote_currency():
        """عملةُ هذا الإرسال وسعرُ صرفها — ISSUE #133 غ٢.

        غيابُ `currency_id` أو موافقتُه لعملة الأساس = عملة الأساس بسعر 1
        (السلوك القديم حرفياً). عملةٌ أخرى تُحوَّل بسعر صرفٍ **يُحسم الآن**
        لا يُترك للقراءة اللاحقة.

        **لا سقوطَ صامتاً إلى 1**: `currency_options` (أدناه) تستبعد أصلاً أيّ
        عملةٍ بلا سعرٍ قابلٍ للحسم اليوم، فوصولُ `currency_id` كهذا من طلبٍ
        عاديّ لا يحدث. وصولُه فعلياً (نموذجٌ مُتلاعَبٌ به، أو سعرٌ زال بين
        فتح الصفحة وإرسالها) اعتلالٌ حقيقيّ يستحقّ رفضاً صريحاً — تخزينُ 1
        كان يعني بالضبط ما كُتبت هذه التذكرة لمنعه: عرضاً أجنبياً يدخل
        المقارنة بقيمةٍ ملفَّقة فيبدو أرخص أو أغلى ممّا هو حقيقةً.
        """
        if not currency_id:
            return base_currency, Decimal('1')
        candidate = Currency.objects.filter(pk=currency_id).first()
        if candidate is None or candidate.pk == base_currency.pk:
            return base_currency, Decimal('1')
        from accounting.services import get_exchange_rate

        try:
            rate = get_exchange_rate(rfq.tenant_id, candidate.pk, base_currency.pk)
        except ValidationError:
            logger.warning(
                'purchase_rfq.supplier_quote no_exchange_rate rfq=%s currency=%s',
                rfq.pk, candidate.pk,
            )
            raise
        return candidate, rate

    quotation = recipient.quotation
    if quotation is None:
        from accounting.services import next_document_number

        currency, exchange_rate = _resolve_quote_currency()

        prefix = 'IQ' if rfq.scope == PurchaseRFQ.SCOPE_IMPORT else 'PQ'
        sequence = next_document_number(rfq.tenant_id, f'supplier_quotation_{rfq.scope}')
        quotation = SupplierQuotation.objects.create(
            tenant=rfq.tenant,
            rfq=rfq,
            scope=rfq.scope,
            supplier=recipient.supplier,
            quotation_number=f'{prefix}-{sequence:04d}',
            quotation_date=timezone.localdate(),
            currency=currency,
            exchange_rate=exchange_rate,
            status=SupplierQuotation.STATUS_SENT,
            order_name=rfq.rfq_number or '',
            supplier_contact=name,
            # ISSUE #122: ختمٌ صريح — هذا المسارُ وحده هو «سعّره المورّد بنفسه».
            entry_source=SupplierQuotation.ENTRY_SUPPLIER_LINK,
            # ISSUE #133 غ٣: ملاحظة المورّد العامة — تُكتب هنا وحدها.
            general_note=general_note,
        )
    else:
        update_fields = ['supplier_contact', 'updated_at']
        quotation.supplier_contact = name
        # التصحيح اللاحق قد يغيّر العملة أيضاً (سعّر بالخطأ بعملةٍ ثم صحّح) —
        # لا يُلمس شيء إن لم يصل `currency_id` أصلاً (تعديل سعرٍ عادي).
        if currency_id:
            currency, exchange_rate = _resolve_quote_currency()
            if currency.pk != quotation.currency_id:
                quotation.currency = currency
                quotation.exchange_rate = exchange_rate
                update_fields += ['currency', 'exchange_rate']
        # ISSUE #133 غ٣: المورّدُ يعدّل ملاحظته العامة بحرّية مراراً — نفس قاعدة
        # السعر، ما دامت الطلبية مفتوحة.
        if general_note != quotation.general_note:
            quotation.general_note = general_note
            update_fields.append('general_note')
        quotation.save(update_fields=update_fields)

    subtotal = Decimal('0')
    for line in rfq_lines:
        price = parsed_prices[line.id]
        line_total = (Decimal(line.quantity) * price).quantize(DEC)
        subtotal += line_total
        SupplierQuotationLine.objects.update_or_create(
            quotation=quotation, seq=line.seq,
            defaults=dict(
                tenant=rfq.tenant, product=line.product,
                # ISSUE #122: البندُ الأبّ نفسُه لا ترتيبُه. المطابقةُ بـ`seq`
                # في المصفوفة تكذب متى حُذف بندٌ من عرضٍ يُحرَّر بحرّية فتُرقَّم
                # البقيةُ من جديد — وهذا المسارُ يمرّ على بنود الطلبية أصلاً،
                # فالإسنادُ سطرٌ واحد.
                rfq_line=line,
                name_snapshot=line.name_snapshot,
                unit_of_measure=line.unit_of_measure,
                quantity=line.quantity,
                unit_price=price,
                line_total=line_total,
                # ISSUE #133 غ٣: نصّ المورّد على هذا البند تحديداً — نفس
                # منطق السعر: يُعاد كتابته على كل إرسال، فتصحيحُه لاحقاً
                # («في الحقيقة ٥ لا ٤ قطع») يمرّ من نفس الرابط.
                supplier_note=str(notes.get(line.id) or '').strip(),
            ),
        )
    quotation.subtotal = subtotal.quantize(DEC)
    quotation.tax_amount = Decimal('0')
    quotation.grand_total = subtotal.quantize(DEC)
    quotation.save(update_fields=['subtotal', 'tax_amount', 'grand_total', 'updated_at'])

    update_fields = []
    if recipient.quotation_id != quotation.pk:
        recipient.quotation = quotation
        update_fields.append('quotation')
    if recipient.replied_at is None:
        recipient.replied_at = timezone.now()
        update_fields.append('replied_at')
    if update_fields:
        recipient.save(update_fields=update_fields)

    logger.info(
        'purchase_rfq.supplier_quote rfq=%s recipient=%s quotation=%s ip=%s',
        rfq.pk, recipient.pk, quotation.pk, ip,
    )
    return quotation


@transaction.atomic
def record_public_quote_request(
    rfq, *, share=None, name: str, email: str, phone: str = '',
    prices: dict, currency_id=None, general_note: str = '',
    notes: dict | None = None, ip: str = '',
):
    """يُسجّل ردّ **مجهولٍ** على رابطٍ عام — مواصفة #147 (المرحلة 3أ).

    **دائماً صفٌّ جديد، أبداً تحديثٌ لسابق** — خلافاً لـ`submit_rfq_supplier_quote`
    أعلاه (رابطٌ خاصٌّ لمورّدٍ معروف مسبقاً بـ`quotation` واحدة عبر
    `OneToOneField`، فالردّ الثاني يصحّح الأوّل): هنا لا حساب يربط الغريب
    الثاني بالأوّل — الدهسُ كان يعني أنّ غريباً يمحو سعر غريبٍ آخر بصمت.
    ولا يكتب `Partner` ولا `SupplierQuotation` إطلاقاً؛ ذاك عمل
    `approve_public_quote_request` وحده، بعد موافقةٍ صريحة.

    **تسعيرٌ جزئيّ مسموح** خلافاً لـ`submit_rfq_supplier_quote` الذي يُلزم
    سعراً لكلّ بند — موردٌ لا يخزّن صنفاً يترك سطره فارغاً، وبندٌ واحدٌ
    مسعَّرٌ على الأقل يكفي لقبول الردّ.
    """
    from logistics.models import (
        PurchaseRFQ, PublicSupplierQuoteRequest, PublicSupplierQuoteRequestLine,
    )

    notes = notes or {}
    name = str(name or '').strip()
    email = str(email or '').strip()
    if not name:
        raise ValidationError('الاسم مطلوب.')
    if not email:
        raise ValidationError('البريد الإلكتروني مطلوب.')

    rfq = PurchaseRFQ.objects.select_for_update().get(pk=rfq.pk)
    if rfq.status != PurchaseRFQ.STATUS_SENT:
        raise ValidationError('لم تعد الطلبية تقبل الأسعار — أُغلقت أو أُلغيت.')

    rfq_lines = list(rfq.lines.all())
    if not rfq_lines:
        raise ValidationError('لا بنود في هذه الطلبية.')

    parsed_prices = {}
    for line in rfq_lines:
        raw = prices.get(line.id)
        if raw in (None, ''):
            continue  # ISSUE #147: تسعيرٌ جزئيّ مسموح — بند بلا سعر يُترك فارغاً.
        try:
            price = Decimal(str(raw))
        except (InvalidOperation, ValueError, TypeError):
            raise ValidationError('سعر غير صالح.')
        if price < 0:
            raise ValidationError('السعر لا يمكن أن يكون سالباً.')
        parsed_prices[line.id] = price

    if not parsed_prices:
        raise ValidationError('أدخل سعراً لبند واحد على الأقل.')

    currency = None
    if currency_id:
        from tenants.models import Currency

        currency = Currency.objects.filter(pk=currency_id).first()

    request_row = PublicSupplierQuoteRequest.objects.create(
        tenant=rfq.tenant,
        rfq=rfq,
        share=share,
        supplier_name=name,
        supplier_email=email,
        supplier_phone=str(phone or '').strip(),
        currency=currency,
        general_note=str(general_note or '').strip(),
        submitted_ip=str(ip or '')[:64],
    )
    PublicSupplierQuoteRequestLine.objects.bulk_create([
        PublicSupplierQuoteRequestLine(
            tenant=rfq.tenant,
            request=request_row,
            rfq_line=line,
            name_snapshot=line.name_snapshot
            or getattr(line.product, 'name_ar', '')
            or getattr(line.product, 'name_en', ''),
            seq_snapshot=line.seq,
            unit_price=parsed_prices[line.id],
            supplier_note=str(notes.get(line.id) or '').strip(),
        )
        for line in rfq_lines if line.id in parsed_prices
    ])

    logger.info(
        'purchase_rfq.public_quote_request rfq=%s request=%s ip=%s',
        rfq.pk, request_row.pk, ip,
    )
    return request_row


@transaction.atomic
def approve_public_quote_request(request_row, *, partner=None, partner_data=None, user=None):
    """يعتمد ردّاً مجهولاً — الشريك وعرض السعر يُولدان معاً بمعاملةٍ واحدة
    لا تتجزّأ، مواصفة #147 (المرحلة 3أ)، قرارات المالك المقفلة:

    - **لا شريك بلا عرض ولا عرض بلا شريك** — الاثنان يُكتبان معاً أو لا شيء.
    - **لا `PurchaseRFQRecipient` يُنشأ هنا**: لم نُرسل لهذا الشخص، وكتابةُ
      واحدةٍ كانت تكذب في سجل التدقيق («أُرسل إليه» لم يحدث) وتصطدم بقيد
      `uniq(rfq, supplier)` لو صار الشريكُ نفسُه مستقبِلاً مسمّىً لاحقاً.
      `SupplierQuotation.rfq` وحده كافٍ رابطاً — نفس منطق مصفوفة `comparison/`.
    - **سطرٌ يتيم (`rfq_line=None` بعد حذف بند الطلبية) يُتجاوَز** — الصفّ
      الأصل يبقيه ظاهراً للقراءة، والعرض المولود هنا لا يحمله.
    """
    from logistics.models import (
        PurchaseRFQ, PublicSupplierQuoteRequest, SupplierQuotation,
        SupplierQuotationLine,
    )
    from partners.models import Partner

    locked = PublicSupplierQuoteRequest.objects.select_for_update().get(pk=request_row.pk)
    if locked.status != PublicSupplierQuoteRequest.STATUS_PENDING:
        raise ValidationError('هذا الردّ سبق أن قُرِّر بشأنه.')

    rfq = PurchaseRFQ.objects.select_for_update().get(pk=locked.rfq_id)

    if partner is not None:
        if partner.tenant_id != rfq.tenant_id:
            raise ValidationError('الشريك لا يتبع الشركة الحالية.')
        supplier = partner
    else:
        data = partner_data or {}
        supplier = Partner.objects.create(
            tenant=rfq.tenant,
            name=str(data.get('name') or locked.supplier_name),
            partner_type='Supplier',
            email=data.get('email') or locked.supplier_email,
            phone=data.get('phone') or locked.supplier_phone,
        )

    from tenants.models import Currency

    base_currency = (
        Currency.objects.filter(IsBaseCurrency=True).first()
        or Currency.objects.order_by('CurrencyID').first()
    )
    if base_currency is None:
        raise ValidationError('لا توجد عملة معرّفة للشركة.')

    currency = locked.currency or base_currency
    if currency.pk == base_currency.pk:
        exchange_rate = Decimal('1')
    else:
        from accounting.services import get_exchange_rate

        exchange_rate = get_exchange_rate(rfq.tenant_id, currency.pk, base_currency.pk)

    from accounting.services import next_document_number

    prefix = 'IQ' if rfq.scope == PurchaseRFQ.SCOPE_IMPORT else 'PQ'
    sequence = next_document_number(rfq.tenant_id, f'supplier_quotation_{rfq.scope}')
    quotation = SupplierQuotation.objects.create(
        tenant=rfq.tenant,
        rfq=rfq,
        scope=rfq.scope,
        supplier=supplier,
        quotation_number=f'{prefix}-{sequence:04d}',
        quotation_date=timezone.localdate(),
        currency=currency,
        exchange_rate=exchange_rate,
        status=SupplierQuotation.STATUS_SENT,
        order_name=rfq.rfq_number or '',
        supplier_contact=locked.supplier_name,
        # مواصفة #147: ختمٌ صريح — هذا المسارُ وحده «رابطٌ عامٌّ اعتُمد يدوياً».
        entry_source=SupplierQuotation.ENTRY_PUBLIC_LINK,
        general_note=locked.general_note,
    )

    subtotal = Decimal('0')
    quotation_lines = []
    for line in locked.lines.select_related('rfq_line__product').all():
        if line.rfq_line_id is None:
            continue  # سطرٌ يتيم — يُتجاوَز عند التحويل، يبقى ظاهراً على الصفّ.
        line_total = (Decimal(line.rfq_line.quantity) * line.unit_price).quantize(DEC)
        subtotal += line_total
        quotation_lines.append(SupplierQuotationLine(
            tenant=rfq.tenant,
            quotation=quotation,
            product=line.rfq_line.product,
            rfq_line=line.rfq_line,
            seq=line.seq_snapshot,
            name_snapshot=line.name_snapshot,
            unit_of_measure=line.rfq_line.unit_of_measure,
            quantity=line.rfq_line.quantity,
            unit_price=line.unit_price,
            line_total=line_total,
            supplier_note=line.supplier_note,
        ))
    SupplierQuotationLine.objects.bulk_create(quotation_lines)
    quotation.subtotal = subtotal.quantize(DEC)
    quotation.tax_amount = Decimal('0')
    quotation.grand_total = subtotal.quantize(DEC)
    quotation.save(update_fields=['subtotal', 'tax_amount', 'grand_total', 'updated_at'])

    locked.status = PublicSupplierQuoteRequest.STATUS_APPROVED
    locked.approved_partner = supplier
    locked.approved_quotation = quotation
    locked.decided_at = timezone.now()
    locked.decided_by = user if user is not None and getattr(user, 'is_authenticated', False) else None
    locked.save(update_fields=[
        'status', 'approved_partner', 'approved_quotation', 'decided_at', 'decided_by',
    ])

    logger.info(
        'purchase_rfq.public_quote_request.approve request=%s quotation=%s partner=%s',
        locked.pk, quotation.pk, supplier.pk,
    )
    return quotation


@transaction.atomic
def reject_public_quote_request(request_row, *, user=None):
    """يرفض ردّاً مجهولاً — الصفّ يبقى بحالة `rejected`، لا حذف ولا قائمة حظر
    (مواصفة #147). التكرار من نفس المرسِل صفٌّ جديدٌ مستقلّ يُقرَّر بمفرده."""
    from logistics.models import PublicSupplierQuoteRequest

    locked = PublicSupplierQuoteRequest.objects.select_for_update().get(pk=request_row.pk)
    if locked.status != PublicSupplierQuoteRequest.STATUS_PENDING:
        raise ValidationError('هذا الردّ سبق أن قُرِّر بشأنه.')
    locked.status = PublicSupplierQuoteRequest.STATUS_REJECTED
    locked.decided_at = timezone.now()
    locked.decided_by = user if user is not None and getattr(user, 'is_authenticated', False) else None
    locked.save(update_fields=['status', 'decided_at', 'decided_by'])
    return locked


def public_rfq_share_expiry_days(rfq) -> int:
    """أيّامُ صلاحيةِ رابطٍ عامّ جديد على هذه الطلبية — مواصفة #147 (المرحلة 3ب).

    **تتّبع مهلة الردّ لا الشهر الافتراضي**: رابطٌ يكتب لا يُقرأ مرّةً — يبقى
    متداولاً بين غرباء طالما الطلبية مفتوحة، فمدّته الطبيعية هي مدّة الطلبية
    نفسها لا ثلاثين يوماً ثابتة.

    **التقريب لأعلى إلى أقرب مدّةٍ مسموحة** (`docshare.services
    .ALLOWED_EXPIRY_DAYS`) لا القيمة الحرفية بين التاريخين: ذلك الثابت مجموعةٌ
    مغلقة (٧/٣٠/٩٠) يفرضها `create_share` على كل رابطٍ في المنصّة — قيمةٌ
    خارجها تسقط صامتةً إلى الشهر الافتراضي (`days not in ALLOWED_EXPIRY_DAYS`)،
    فرابطٌ مهلته خمسة أيام كان سيُمنح شهراً كاملاً بدل أن يُقرَّب لأقرب مدّةٍ
    فعلية تغطّيه. **تنازلٌ واعٍ**: المهلة المعروضة قد تتجاوز الموعد الفعلي
    ببضعة أيام (تُقرَّب لأعلى)، أو تقصر عنه إن تجاوزت أقصى مدّةٍ مسموحة (٩٠
    يوماً) — الموردون يتفاوتون في الردّ، وتمديد الرابط يدوياً يبقى ممكناً.
    """
    from docshare.services import ALLOWED_EXPIRY_DAYS, DEFAULT_EXPIRY_DAYS

    if not rfq.reply_deadline:
        return DEFAULT_EXPIRY_DAYS
    needed = (rfq.reply_deadline - timezone.localdate()).days
    if needed <= 0:
        return DEFAULT_EXPIRY_DAYS
    for allowed in sorted(ALLOWED_EXPIRY_DAYS):
        if needed <= allowed:
            return allowed
    return max(ALLOWED_EXPIRY_DAYS)


def revoke_live_public_rfq_share(tenant, rfq, *, user=None, request=None):
    """يُبطل الرابط العامّ **الحيّ** لهذه الطلبية إن وُجد — مواصفة #147 (المرحلة
    3ب، البند 6): ترسيةٌ أو إلغاءٌ **يُغلقان الرابط تلقائياً** فوق رفض
    `docshare.documents.purchase_docs._rfq_quote_is_open` نفسِه للإرسال —
    حِزامٌ وحمّالة: الصفّ يقرأ الآن ميّتاً (`is_revoked`) لا مرفوضاً بصمت عند
    كل محاولة إرسال. الصفّ **يبقى** — `revoke_share` لا تحذف أبداً.

    نفس الاستدعاء يخدم الإبطال اليدويّ («أوقف استقبال العروض») — يعيد الصفَّ
    المُبطَل أو `None` إن لم يكن هناك رابطٌ عامٌّ حيٌّ أصلاً، كي يميّز المستدعي
    (الفعل اليدويّ) بين إبطالٍ فعليّ ولا شيء ليُبطَل.
    """
    from docshare.models import DOC_PURCHASE_RFQ
    from docshare import services as docshare_services

    share = docshare_services.active_share(
        tenant, DOC_PURCHASE_RFQ, rfq.pk, is_public=True,
    )
    if share is None:
        return None
    return docshare_services.revoke_share(share, user=user, request=request)


@transaction.atomic
def convert_purchase_order_to_invoice(order, *, user=None):
    """أنشئ فاتورة شراء محلية مسودة؛ لا قيد ولا حركة مخزون قبل الترحيل/الاستلام."""
    from logistics.models import PurchaseOrder

    order = (
        PurchaseOrder.objects.select_for_update()
        .select_related('tenant', 'supplier', 'currency', 'invoice')
        .prefetch_related('lines__product')
        .get(pk=order.pk)
    )
    if order.invoice_id:
        return order.invoice, False
    if order.status != PurchaseOrder.STATUS_CONFIRMED:
        raise ValidationError('يجب تأكيد طلبية الشراء قبل تحويلها إلى فاتورة.')

    invoice = _draft_purchase_invoice_from_document(
        order,
        lines=order.lines.all(),
        invoice_name=f'فاتورة من طلبية {order.order_number}',
        invoice_date=order.order_date,
        supplier=order.supplier,
        shipping_cost=order.shipping_cost,
        user=user,
        document_label='الطلبية',
    )
    order.invoice = invoice
    order.status = PurchaseOrder.STATUS_CONVERTED
    order.save(update_fields=['invoice', 'status', 'updated_at'])
    logger.info(
        'purchase_order.to_invoice order=%s invoice=%s tenant=%s',
        order.pk, invoice.pk, order.tenant_id,
    )
    return invoice, True


@transaction.atomic
def convert_local_quotation_to_invoice(quotation, *, user=None):
    """عرض شراء محلي مقبول → فاتورة شراء مسودة **مباشرةً** (بلا طلبية وسيطة).

    الطريق الثاني إلى جانب `convert_local_quotation_to_order`: المشتري الذي
    وصلته البضاعة مع العرض لا يلزمه اختلاق طلبية ليصل إلى فاتورة. قفل صف العرض
    + OneToOne على المصدر يجعلان العملية ذرّية ومتكررة بأمان.
    """
    from logistics.models import PurchaseInvoice, PurchaseOrder, SupplierQuotation

    quotation = (
        SupplierQuotation.objects.select_for_update()
        .select_related('tenant', 'supplier', 'currency')
        .prefetch_related('lines__product')
        .get(pk=quotation.pk)
    )
    # ISSUE #112: نفس تكييف .first() في convert_local_quotation_to_order أعلاه.
    existing_invoice = quotation.local_invoice.first()
    if existing_invoice is not None:
        return existing_invoice, False

    if quotation.scope != SupplierQuotation.SCOPE_LOCAL:
        raise ValidationError('يمكن تحويل عروض الشراء المحلية فقط إلى فاتورة شراء.')
    if quotation.status != SupplierQuotation.STATUS_ACCEPTED:
        raise ValidationError('يجب اعتماد عرض الشراء قبل تحويله إلى فاتورة.')
    existing_order = quotation.local_order.first()
    if existing_order is not None:
        raise ValidationError(
            f'عرض السعر {quotation.quotation_number} محوَّل إلى طلبية '
            f'{existing_order.order_number} — حوّل الطلبية إلى فاتورة.'
        )

    # T-DRAFTPARTY: المورد/المنتجات المبدئية تصير سجلات حقيقية هنا لا قبل ذلك.
    materialize_quotation_draft_parties(quotation, user=user)

    # طازج بعد تجسيد المبدئيّ: ذاكرة prefetch السابقة تحمل منتجات فارغة.
    lines = list(quotation.lines.select_related('product').all())
    if not lines:
        raise ValidationError('لا يمكن تحويل عرض سعر بلا منتجات.')

    invoice = _draft_purchase_invoice_from_document(
        quotation,
        lines=lines,
        invoice_name=f'فاتورة من عرض سعر {quotation.quotation_number}',
        invoice_date=quotation.quotation_date,
        supplier=quotation.supplier,
        shipping_cost=quotation.shipping_cost_estimate,
        user=user,
        document_label='عرض السعر',
        source_quotation=quotation,
    )
    quotation.status = SupplierQuotation.STATUS_CONVERTED
    quotation.save(update_fields=['status', 'updated_at'])
    logger.info(
        'supplier_quotation.to_invoice quotation=%s invoice=%s tenant=%s',
        quotation.pk, invoice.pk, quotation.tenant_id,
    )
    return invoice, True


def purchase_journal_settlement_debit(invoice) -> Decimal:
    """ما سُوّي **داخل قيد فاتورة الشراء نفسه** — مجموع مدين ذمم المورد فيه.

    قبل Feature 2 كانت الفاتورة النقدية تُرحَّل بقسمين: إثباتٌ يدائن الذمم ثم
    «Section B» يدينها ويدائن الصندوق — تسويةٌ داخل القيد بلا سند صرف. تلك
    القيود متوازنة وصحيحة، فحسابُها «مدفوعاً» حقٌّ لا افتراض؛ وحذفُ القاعدة كان
    سيقلب فواتير تاريخية مسدَّدة إلى «غير مدفوعة».

    اليوم لا يُنتج الترحيل هذا السطر إطلاقاً (يثبته `test_pi_subledger_routing`)،
    فالقيمة صفرٌ لكل فاتورة جديدة وتبقى القاعدة واحدة للزمنين.

    المرجع مستثنى: هو يدين الذمم **بحكم تعريفه** لا تسويةً. مرآة
    `sales/services/flow.py` (`invoice_journal_settlement_credit`).
    """
    from django.db.models import Sum

    from accounting.models import JournalLine

    if getattr(invoice, "is_return", False):
        return Decimal("0")
    if not invoice.journal_id:
        return Decimal("0")
    ap_account_id = getattr(invoice.partner, "linked_account_id", None)
    if not ap_account_id:
        return Decimal("0")
    total = JournalLine.objects.filter(
        journal_id=invoice.journal_id, account_id=ap_account_id, debit__gt=0,
    ).aggregate(total=Sum("debit"))["total"]
    return Decimal(str(total or 0)).quantize(DEC)


def _is_import_supplier_doc(invoice) -> bool:
    from logistics.models import PurchaseInvoice

    return (
        invoice.invoice_type == PurchaseInvoice.INVOICE_TYPE_INTERNATIONAL
        and not getattr(invoice, "is_return", False)
    )


def import_deal_payments_ap_debit(invoice) -> Decimal:
    """3ب: دفعات صفقة الفاتورة الدولية المرحّلة — مدينُها على ذمم المورد.

    الدفعة تُرحَّل قبل الفاتورة غالباً (`deals.post_payment`: مدين ذمم المورد /
    دائن البنك) فلا يربطها سندٌ بالفاتورة، وكانت الفاتورة «غير مدفوعة» والمورد
    مسدَّد. تُقرأ من سطر الذمم في قيدها — ما سدّدته الدفاتر فعلاً بسعر الترحيل.
    مرآة `annotate_purchase_invoice_payment_summary` (`list_deal_paid`).

    تُقرأ **بالأساس** (`base_debit`): قيد الدفعة دولارٌ اسمي بسعرها، والاسميّ 690
    لدفعةٍ قيمتها 2,235.60 ₪ (INV-0021 على الإنتاج) — والتكلفة المقابلة بالشيكل.
    """
    from django.db.models import Sum

    from accounting.models import JournalLine

    if not _is_import_supplier_doc(invoice) or not invoice.deal_id:
        return Decimal("0")
    ap_account_id = getattr(invoice.partner, "linked_account_id", None)
    if not ap_account_id:
        return Decimal("0")
    total = JournalLine.objects.filter(
        tenant_id=invoice.tenant_id, account_id=ap_account_id, debit__gt=0,
        journal__logisticspayment__deal_id=invoice.deal_id,
        journal__logisticspayment__is_posted=True,
    ).aggregate(total=Sum("base_debit"))["total"]
    return Decimal(str(total or 0)).quantize(DEC)


def import_invoice_ap_credit(invoice) -> Decimal | None:
    """ما دائن به ترحيلُ الفاتورة الدولية ذممَ المورد — حصّته وحده منذ أن صار
    الترحيل يُعيد حصص الشحن والتخليص والنقل إلى استحقاقاتها. None لغير المرحّلة.
    مرآة `annotate_purchase_invoice_payment_summary` (`list_import_ap_credit`)."""
    from django.db.models import Sum

    from accounting.models import JournalLine

    if not _is_import_supplier_doc(invoice) or not invoice.is_posted or not invoice.journal_id:
        return None
    ap_account_id = getattr(invoice.partner, "linked_account_id", None)
    if not ap_account_id:
        return None
    total = JournalLine.objects.filter(
        journal_id=invoice.journal_id, account_id=ap_account_id, credit__gt=0,
    ).aggregate(total=Sum("base_credit"))["total"]
    return Decimal(str(total)).quantize(DEC) if total else None


def purchase_invoice_fees_total(invoice) -> Decimal:
    """رسوم الفاتورة التي يدائن بها **المورد** — بلا رسمٍ له طرفٌ دائن غيره
    (`PurchaseInvoiceFee.credit_partner`/`credit_account`): ذاك يُدائَن لجهته في قيد
    الترحيل، فلا يدخل ذمّة المورد ولا مستحقّه ولا مدفوعه/متبقّيه. نسخة SQL في
    `annotate_purchase_invoice_payment_summary`."""
    return sum(
        (Decimal(str(f.amount or 0)) for f in invoice.fees.all() if not f.has_credit_party),
        Decimal("0"),
    ).quantize(DEC)


def purchase_invoice_vat_base_fees_total(invoice, fees=None) -> Decimal:
    """مبالغ الرسوم «ضمن أساس الضريبة» (`is_taxable`) — تُضاف لأساس ضريبة الفاتورة.
    مرآتها في الواجهة `frontend_v2/utils/invoiceTaxesAndFees.ts` (`vatBaseFeesIls`)."""
    rows = invoice.fees.all() if fees is None else fees
    return sum(
        (Decimal(str(f.amount or 0)) for f in rows if f.is_taxable),
        Decimal("0"),
    ).quantize(DEC)


def fee_credit_party_error(fee, invoice) -> str | None:
    """سبب رفض الطرف الدائن لرسم، أو None. مصدرٌ واحد للحفظ (`serializers/invoices.py`)
    وللترحيل. يقبل صفّ رسمٍ أو قاموس حقوله."""
    from accounting.services import is_cash_or_bank_account

    get = (fee.get if isinstance(fee, dict) else (lambda k, d=None: getattr(fee, k, d)))
    partner, account = get('credit_partner'), get('credit_account')
    if partner is not None and account is not None:
        return 'الطرف الدائن للرسم جهةٌ أو حساب — لا الاثنان معاً.'
    if partner is None and account is None:
        return None
    if get('is_taxable'):
        # ضريبة الرسم تدخل ضريبة الفاتورة التي يُدائَن بها المورد — لا جهتُه.
        return 'رسمٌ دائنُه جهةٌ غير المورد لا يدخل أساس ضريبة الفاتورة.'
    if partner is not None:
        if partner.tenant_id != invoice.tenant_id:
            return 'الجهة الدائنة من شركةٍ أخرى.'
        if not partner.linked_account_id:
            return f'الجهة «{partner.name}» بلا حساب ذمم مربوط — اربطها بحسابها أولاً.'
        target = partner.linked_account
    else:
        if account.tenant_id != invoice.tenant_id:
            return 'الحساب الدائن من شركةٍ أخرى.'
        target = account
    if is_cash_or_bank_account(target):
        return ('الطرف الدائن لا يكون صندوقاً أو بنكاً — ذاك دفعٌ لا تحميل؛ '
                'سجّل الرسم على جهته ثم ادفعه بسند صرف.')
    if invoice.deal_id:
        from logistics.payment_posting import live_archive_deal_journals
        if live_archive_deal_journals(invoice.tenant_id, [invoice.deal_id]):
            return 'فاتورة صفقة أرشيف — ترحيلها مقفل، فلا رسم بطرفٍ دائن عليها.'
    return None


def import_fee_credit_account(invoice, description):
    """دائن رسم الفاتورة الدولية = حسابُه هو: ذمّةٌ باسم الرسم تحت «مستحقات رسوم
    الاستيراد» (`accounting.services.resolve_import_fee_accrual_account`، يُنشأ إن غاب).
    None لغير الدولية (رسم المحلية على المورد كما كان) أو لاسمٍ فارغ."""
    from logistics.models import PurchaseInvoice

    if invoice.invoice_type != PurchaseInvoice.INVOICE_TYPE_INTERNATIONAL or invoice.is_return:
        return None
    if not str(description or '').strip():
        return None
    if invoice.deal_id:
        # صفقة أرشيف: ترحيلها مقفل — لا ربط، فيبقى تعديلُ رسومها كما كان.
        from logistics.payment_posting import live_archive_deal_journals
        if live_archive_deal_journals(invoice.tenant_id, [invoice.deal_id]):
            return None
    from accounting.services import resolve_import_fee_accrual_account

    account, created = resolve_import_fee_accrual_account(invoice.tenant_id, description)
    if created:
        logger.info('import fee accrual account created invoice=%s fee=%s account=%s',
                    invoice.pk, description, account.code)
    return account


def import_invoice_capitalizes_all(invoice) -> bool:
    """قرار المالك (2026-10-07): كل ما في الفاتورة الدولية تكلفةُ بضاعتها — ضريبتها
    (ض.ق.م الأساسية) وكل رسومها (والضريبة المستقلة رسمٌ) فوق المورد والشحن والتخليص
    والنقل والعمولات؛ لا مصروف ولا ضريبة مدخلات. المحلية بخيار رسمها و1105 كما هي.
    المرتجع يعكس قيد أصله (`_international_return_split`) فلا تمرّ عليه القاعدة."""
    from logistics.models import PurchaseInvoice

    return (invoice.invoice_type == PurchaseInvoice.INVOICE_TYPE_INTERNATIONAL
            and not invoice.is_return)


def purchase_fee_capitalized(invoice, fee) -> bool:
    """يدخل الرسم تكلفة البضاعة؟ المرحّلة كما رُحِّلت (`capitalize_to_inventory` — يثبّته
    الترحيل، فرسمٌ رُحِّل مصروفاً قبل القرار يبقى كذلك حتى «أعد الاحتساب والترحيل»)؛
    والمسودة الدولية دائماً، والمحلية بخيارها."""
    if fee.capitalize_to_inventory:
        return True
    return not invoice.is_posted and import_invoice_capitalizes_all(invoice)


def capitalize_import_fees(invoice, fees) -> None:
    """يثبّت رسملة كل رسمٍ دوليّ قبل قيده (يحفظ) — رسمٌ قديم الخيار يُرحَّل تكلفةً."""
    if not import_invoice_capitalizes_all(invoice):
        return
    for fee in fees:
        if fee.capitalize_to_inventory:
            continue
        fee.capitalize_to_inventory = True
        fee.save(update_fields=['capitalize_to_inventory'])
        logger.info('import fee capitalized invoice=%s fee=%s amount=%s',
                    invoice.pk, fee.pk, fee.amount)


def resolve_purchase_vat_input_account(tenant):
    """حساب ضريبة المدخلات لقيد فاتورة الشراء — أو None: ربط إعدادات المبيعات
    (`SalesSettings.vat_input_account`)، ثم ضريبة شراء فعّالة بحساب أصول، ثم 1105."""
    from accounting.models import TaxRate
    from sales.models import SalesSettings

    ss = SalesSettings.objects.filter(tenant=tenant).first()
    if ss and ss.vat_input_account_id:
        return ss.vat_input_account
    purchase_tax = TaxRate.objects.filter(
        tenant=tenant, is_active=True, direction='purchase',
    ).select_related('tax_account').first()
    if purchase_tax and purchase_tax.tax_account and purchase_tax.tax_account.account_type == 'Asset':
        return purchase_tax.tax_account
    return Account.objects.filter(tenant=tenant, code="1105").first()


def import_invoice_capitalized_tax(invoice) -> Decimal:
    """ضريبة الفاتورة التي في تكلفة بضاعتها (`import_invoice_capitalizes_all`): المسودة
    كلّها؛ والمرحّلة ما لم يُدِنه قيدُها ضريبةَ مدخلات — رُحّلت قبل القرار ⇒ صفر حتى
    «أعد الاحتساب والترحيل». صفرٌ لغير الدولية."""
    from django.db.models import Sum

    tax = Decimal(str(invoice.tax_amount or 0)).quantize(DEC)
    if tax <= 0 or not import_invoice_capitalizes_all(invoice):
        return Decimal('0')
    if not invoice.is_posted or not invoice.journal_id:
        return tax
    vat_account = resolve_purchase_vat_input_account(invoice.tenant)
    if vat_account is None:
        return tax
    agg = invoice.journal.lines.filter(account=vat_account).aggregate(d=Sum('debit'), c=Sum('credit'))
    posted_vat = Decimal(str(agg['d'] or 0)) - Decimal(str(agg['c'] or 0))
    return max(tax - posted_vat, Decimal('0')).quantize(DEC)


def import_invoice_tax_payable(invoice) -> Decimal:
    """ضريبة الفاتورة الدولية التي دائنُها «ضريبة الاستيراد المستحقة» لا ذمّة المورد (قرار
    المالك: المورد الأجنبي لا يقبضها): المسودة كلّها — ما سيكتبه ترحيلها؛ والمرحّلة ما دائن
    به قيدُها الحسابَ فعلاً، فقيدٌ قديم دائن المورد بها يُبقيها عليه حتى «أعد الاحتساب
    والترحيل». صفرٌ لغير الدولية."""
    from django.db.models import Sum

    from accounting.services import resolve_import_tax_payable_account

    tax = Decimal(str(invoice.tax_amount or 0)).quantize(DEC)
    if tax <= 0 or not import_invoice_capitalizes_all(invoice):
        return Decimal('0')
    if not invoice.is_posted:
        return tax
    account, _created = resolve_import_tax_payable_account(invoice.tenant_id, create=False)
    if account is None or not invoice.journal_id:
        return Decimal('0')
    agg = invoice.journal.lines.filter(account=account).aggregate(d=Sum('debit'), c=Sum('credit'))
    credited = Decimal(str(agg['c'] or 0)) - Decimal(str(agg['d'] or 0))
    return min(max(credited, Decimal('0')), tax).quantize(DEC)


def import_invoice_posted_off_cost(invoice) -> dict:
    """ما رحّله قيدُ فاتورةٍ دولية خلاف القاعدة: {'tax': ضريبةٌ على المدخلات، 'fees': [(الرسم،
    مبلغه)] مصروفاً، 'tax_on_supplier': ضريبةٌ دائنُها ذمّة المورد لا «ضريبة الاستيراد
    المستحقة»}. فارغٌ ⇒ قيدها على القاعدة. «أعد الاحتساب والترحيل» يعيد بناءه
    (`landed_cost._posted_capitalization_drifted`)."""
    if not invoice.is_posted or not import_invoice_capitalizes_all(invoice):
        return {'tax': Decimal('0'), 'fees': [], 'tax_on_supplier': Decimal('0')}
    tax = (Decimal(str(invoice.tax_amount or 0)) - import_invoice_capitalized_tax(invoice)).quantize(DEC)
    fees = [(f, Decimal(str(f.amount or 0)).quantize(DEC)) for f in invoice.fees.all()
            if not f.capitalize_to_inventory and Decimal(str(f.amount or 0)) > 0]
    on_supplier = (Decimal(str(invoice.tax_amount or 0)) - import_invoice_tax_payable(invoice)).quantize(DEC)
    return {'tax': max(tax, Decimal('0')), 'fees': fees,
            'tax_on_supplier': max(on_supplier, Decimal('0'))}


def bind_import_fee_credit_accounts(invoice, fees) -> None:
    """يربط كلَّ رسمٍ دوليٍّ بلا طرفٍ دائن بحسابه (يحفظ) — الرسوم القديمة تُربط عند
    الترحيل فلا يُدائَن المورد برسمٍ ليس له."""
    for fee in fees:
        if fee.has_credit_party:
            continue
        account = import_fee_credit_account(invoice, fee.description)
        if account is None:
            continue
        fee.credit_account = account
        fee.save(update_fields=['credit_account'])
        logger.info('import fee bound to its accrual account invoice=%s fee=%s account=%s',
                    invoice.pk, fee.pk, account.code)


def purchase_invoice_fee_credit_line(fee, invoice_number) -> dict:
    """سطر الدائن لرسمٍ له طرفٌ دائن: حساب الجهة المربوط بوسمها، أو الحساب بلا طرف."""
    if fee.credit_partner_id:
        account_id, partner_id = fee.credit_partner.linked_account_id, fee.credit_partner_id
        who = fee.credit_partner.name
    else:
        account_id, partner_id = fee.credit_account_id, None
        who = fee.credit_account.name
    return {
        'account': account_id,
        'debit': Decimal('0'),
        'credit': Decimal(str(fee.amount or 0)).quantize(DEC),
        'partner': partner_id,
        'description': f"{fee.description} — دائن {who} — {invoice_number}"[:500],
    }


def purchase_invoice_note_totals(invoice) -> tuple[Decimal, Decimal]:
    """(إشعارات مدينة موزَّعة، إشعارات دائنة مربوطة) **مرحّلة** على الفاتورة — بعملتها.

    المدين (خصمٌ أو مرتجعٌ من المورد) تسويةٌ تُحسب مع المدفوع بما **وُزِّع** منه على الفاتورة
    (`CreditDebitNoteAllocation` — الترحيل يوزّعه على مستنده المربوط تلقائياً)؛ والدائن
    المربوط (مبلغٌ إضافيٌّ له) يزيد المستحق. نسخة SQL في `annotate_purchase_invoice_payment_summary`.
    """
    from django.db.models import Sum
    from sales.models import CreditDebitNote, CreditDebitNoteAllocation

    debit = CreditDebitNoteAllocation.objects.filter(
        purchase_invoice_id=invoice.pk, note__status=CreditDebitNote.STATUS_POSTED,
    ).aggregate(total=Sum("amount_in_invoice_currency"))["total"]
    credit = CreditDebitNote.objects.filter(
        related_purchase_invoice_id=invoice.pk, status=CreditDebitNote.STATUS_POSTED,
        note_type=CreditDebitNote.TYPE_CREDIT,
    ).aggregate(total=Sum("amount"))["total"]
    return Decimal(str(debit or 0)), Decimal(str(credit or 0))


def purchase_invoice_returns_allocated(invoice) -> Decimal:
    """مجموع تخصيصات مرتجعات الفاتورة المرحّلة المطبَّقة على هذه الفاتورة."""
    return sum(
        (
            Decimal(str(alloc.amount or 0))
            for alloc in invoice.purchase_return_allocations.all()
            if (
                alloc.tenant_id == invoice.tenant_id
                and alloc.purchase_return.is_posted
                and alloc.purchase_return.tenant_id == invoice.tenant_id
            )
        ),
        Decimal("0"),
    ).quantize(DEC)


def _purchase_invoice_direct_cash_paid(invoice) -> Decimal:
    """المدفوع النقدي/الشيكي المباشر على الفاتورة نفسها (بلا دفعات الصفقة والرصيد المطبَّق)."""
    # T-ONACC: السند الموزَّع يُحسب بمبالغ توزيعه على هذه الفاتورة فقط؛ والسند
    # المرتبط بالحقل المفرد (السلوك القديم) يُحسب بكامل مبلغه — ولا يُجمع الاثنان
    # لنفس السند فلا يتكرّر الاحتساب.
    linked_paid = sum(
        (
            Decimal(str(payment.amount or 0))
            for payment in invoice.supplier_payments.all()
            if payment.is_posted and not payment.allocations.all()
        ),
        Decimal("0"),
    )
    allocated_paid = sum(
        (
            Decimal(str(alloc.amount_in_invoice_currency or alloc.amount or 0))
            for alloc in invoice.payment_allocations.all()
            if alloc.payment.is_posted
        ),
        Decimal("0"),
    )
    legacy_paid = sum(
        (
            Decimal(str(payment.amount or 0))
            for payment in invoice.payments.all()
            if payment.is_posted
        ),
        Decimal("0"),
    )
    return (
        linked_paid
        + allocated_paid
        + legacy_paid
        + purchase_journal_settlement_debit(invoice)
    ).quantize(DEC)


def purchase_invoice_cash_paid(invoice) -> Decimal:
    """المدفوع النقدي/الشيكي/دفعات الصفقة/تسوية القيد على الفاتورة (غير مسقوف)."""
    return (
        _purchase_invoice_direct_cash_paid(invoice)
        + import_deal_payments_ap_debit(invoice)
    ).quantize(DEC)


def purchase_invoice_applied_credit(invoice) -> Decimal:
    """الرصيد المطبَّق على الفاتورة: الإشعارات المدينة الموزَّعة + المرتجعات المخصَّصة."""
    return (
        purchase_invoice_note_totals(invoice)[0]
        + purchase_invoice_returns_allocated(invoice)
    ).quantize(DEC)


def purchase_invoice_recorded_paid(invoice) -> Decimal:
    """المدفوع عبر سندات الفاتورة نفسها (غير مسقوف) — بلا دفعات الصفقة."""
    # T-APPAID: «المدفوع» يُحسب ولا يُفترض. القاعدة السابقة كانت تعطي كل فاتورة
    # نقدية مرحّلة `paid = payable` بغضّ النظر عن وجود سند، وتسقط على
    # `attached_cash_amount` وهو عمودٌ لا يُرحّل شيئاً — فتقول الشاشة «مدفوعة
    # بالكامل» وذمم المورد دائنة. ما يُحتسب اليوم شيئان فقط، وكلاهما قيدٌ في
    # الدفاتر: سنداتٌ مرحّلة، وتسويةٌ داخل قيد الفاتورة نفسه (فواتير ما قبل
    # Feature 2). النسخة الـSQL أدناه تطبّق القاعدة نفسها حرفاً بحرف.
    # والإشعار المدين المربوط وتخصيصات مرتجعات الفاتورة المرحّلة تسويةٌ كالسند.
    return (
        _purchase_invoice_direct_cash_paid(invoice)
        + purchase_invoice_applied_credit(invoice)
    ).quantize(DEC)


def purchase_invoice_payment_summary(invoice):
    """ملخص دفع فاتورة الشراء من السندات المرتبطة والمرحّلة فقط.

    الفاتورة الدولية (3ب): الملخّص جانبُ المورد وحده — المستحقّ له ما دائنه به
    الترحيل، والمدفوع يشمل دفعات صفقتها المرحّلة. تفصيلُ تكاليفها الأربع
    ودفعاتها في `domain.import_settlement.import_invoice_payment_breakdown`.
    """
    cached = getattr(invoice, "_payment_summary_cache", None)
    if cached is not None:
        return cached
    settlement = purchase_return_settlement(invoice)
    if settlement is not None:
        settled_amount = settlement["allocated"] + settlement["refunded"]
        amount_paid = min(settled_amount, settlement["total"])
        remaining_balance = settlement["open_balance"]
        if remaining_balance == Decimal("0.00"):
            payment_status = "paid"
        elif amount_paid > Decimal("0.00"):
            payment_status = "partially_paid"
        else:
            payment_status = "unpaid"
        summary = {
            "fees_total": purchase_invoice_fees_total(invoice),
            "payable_total": settlement["total"],
            "pending_payment_total": Decimal("0.00"),
            "amount_paid": amount_paid,
            "remaining_balance": remaining_balance,
            "payment_status": payment_status,
            "payment_status_display": PURCHASE_RETURN_SETTLEMENT_DISPLAY[payment_status],
            "cash_paid": Decimal("0.00"),
            "applied_credit": Decimal("0.00"),
            "returns_allocated": Decimal("0.00"),
            "returns_total": Decimal("0.00"),
            "net_payable": settlement["total"],
            "refunded_total": settlement["refunded"],
            "due_from_supplier": Decimal("0.00"),
        }
        invoice._payment_summary_cache = summary
        return summary
    fees_total = purchase_invoice_fees_total(invoice)
    payable = (Decimal(str(invoice.grand_total or 0)) + fees_total).quantize(DEC)
    import_ap_credit = import_invoice_ap_credit(invoice)
    if import_ap_credit is not None:
        payable = import_ap_credit
    payable = (payable + purchase_invoice_note_totals(invoice)[1]).quantize(DEC)
    cash_paid = purchase_invoice_cash_paid(invoice)
    applied_credit = purchase_invoice_applied_credit(invoice)
    returns_allocated = purchase_invoice_returns_allocated(invoice)
    paid = cash_paid + applied_credit
    returns_total, refunded_total, due_from_supplier = _original_invoice_return_totals(invoice)
    net_payable = max((payable - returns_total).quantize(DEC), Decimal("0.00"))
    summary = {
        "fees_total": fees_total,
        "payable_total": payable,
        # T-INTENT: النيّة تُعرَض ولا تُحتسب — خارج `paid` وخارج حالة الدفع.
        "pending_payment_total": purchase_invoice_pending_payment_total(invoice),
        **document_payment_summary(payable, paid),
        "cash_paid": cash_paid,
        "applied_credit": applied_credit,
        "returns_allocated": returns_allocated,
        "returns_total": returns_total,
        "net_payable": net_payable,
        "refunded_total": refunded_total,
        "due_from_supplier": due_from_supplier,
    }
    invoice._payment_summary_cache = summary
    return summary


# قيم `payment_status` تبقى paid/partially_paid/unpaid توافقاً مع الواجهة وفلتر القائمة،
# والتسمية وحدها تقول «مسوّى» لأن المرتجع دينٌ على المورد لا فاتورةٌ تُدفع.
PURCHASE_RETURN_SETTLEMENT_DISPLAY = {
    "paid": "مسوّى",
    "partially_paid": "مسوّى جزئياً",
    "unpaid": "غير مسوّى",
}


def purchase_return_settlement(ret) -> dict | None:
    """حالة تسوية مرتجع الفاتورة المرحَّل (`return_mode='invoice'`). None لغيره."""
    from logistics.models import PurchaseInvoice

    if (
        not getattr(ret, "is_return", False)
        or not ret.is_posted
        or ret.return_mode != PurchaseInvoice.RETURN_MODE_INVOICE
    ):
        return None
    total = Decimal(str(ret.grand_total or 0)).quantize(DEC)
    allocated = sum(
        (
            Decimal(str(alloc.amount or 0))
            for alloc in ret.return_allocations.all()
            if alloc.tenant_id == ret.tenant_id
        ),
        Decimal("0"),
    ).quantize(DEC)
    refunded = sum(
        (
            Decimal(str(r.amount or 0))
            for r in ret.refunds.all()
            if (
                r.tenant_id == ret.tenant_id
                and r.refund.is_posted
                and r.refund.tenant_id == ret.tenant_id
            )
        ),
        Decimal("0"),
    ).quantize(DEC)
    open_balance = max((total - allocated - refunded).quantize(DEC), Decimal("0.00"))
    if open_balance == Decimal("0.00"):
        status = "settled"
    elif (allocated + refunded) == Decimal("0.00"):
        status = "unsettled"
    else:
        status = "partially_settled"
    return {
        "total": total,
        "allocated": allocated,
        "refunded": refunded,
        "open_balance": open_balance,
        "status": status,
    }


def unapplied_purchase_return_credits(tenant_id: int) -> "list[tuple[PurchaseInvoice, Decimal]]":
    """الرصيد المفتوح لمرتجع الفاتورة المرحَّل — مدينٌ على المورد غير مطبَّق.

    يظهر سالباً في أعمار الذمم الدائنة كما في QuickBooks وOdoo بدل أن يختفي
    فيرتفع إجمالي أعمار المورد عن دفتره.
    """
    from logistics.models import PurchaseInvoice

    returns = (
        PurchaseInvoice.objects.filter(
            tenant_id=tenant_id,
            is_return=True,
            is_posted=True,
            return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
        )
        .select_related("partner")
        .prefetch_related("return_allocations", "refunds__refund")
    )
    credits: list[tuple[PurchaseInvoice, Decimal]] = []
    for ret in returns:
        s = purchase_return_settlement(ret)
        if s is not None and s["open_balance"] > 0:
            credits.append((ret, s["open_balance"]))
    return credits


def _original_invoice_return_totals(invoice) -> tuple[Decimal, Decimal, Decimal]:
    """مجاميع مرتجعات الفاتورة المرحّلة (`return_mode='invoice'`) بدورة واحدة.

    يعيد `(returns_total, refunded_total, due_from_supplier)` من
    `purchase_return_settlement`؛ المرتجعات القديمة (`legacy_combined`) والمسودّات
    خارج المجاميع الثلاثة.
    """
    if getattr(invoice, "is_return", False):
        return Decimal("0.00"), Decimal("0.00"), Decimal("0.00")
    returns_total = Decimal("0.00")
    refunded_total = Decimal("0.00")
    due_from_supplier = Decimal("0.00")
    for ret in invoice.return_invoices.all():
        if ret.tenant_id != invoice.tenant_id:
            continue
        settlement = purchase_return_settlement(ret)
        if settlement is None:
            continue
        returns_total += settlement["total"]
        refunded_total += settlement["refunded"]
        due_from_supplier += settlement["open_balance"]
    return (
        returns_total.quantize(DEC),
        refunded_total.quantize(DEC),
        due_from_supplier.quantize(DEC),
    )


def purchase_invoice_due_from_supplier(invoice) -> Decimal:
    """«مستحق من المورد» على الأصلية = مجموع الأرصدة المفتوحة لمرتجعاتها المرحّلة."""
    return _original_invoice_return_totals(invoice)[2]


def purchase_invoice_supplier_payable(invoice, *, warn_unaccrued=True) -> Decimal:
    """ما يخصّ المورد من فاتورة الشراء — أساس دفعه (سقف النيّة ولوحة الدفع).

    = `payable_total` من الملخّص، إلا المسودة الدولية: الملخّص يقيسها بإجماليها
    المحمَّل لأن لا قيد يحدّد حصّته بعد، فتُقاس بما سيدائنه به ترحيلُها
    (`accruals.import_invoice_supplier_split`) — وإلا قُبلت حصص الوكيل والمخلّص
    والناقل دفعاً للمورد.
    """
    summary = purchase_invoice_payment_summary(invoice)
    if invoice.is_posted or not _is_import_supplier_doc(invoice):
        return summary["payable_total"]
    if not (invoice.deal_id and invoice.shipment_id):
        # ضريبتها لـ«ضريبة الاستيراد المستحقة» لا للمورد (`import_invoice_tax_payable`).
        return (summary["payable_total"] - import_invoice_tax_payable(invoice)).quantize(DEC)
    from logistics.accruals import import_invoice_supplier_split

    split = import_invoice_supplier_split(
        invoice, fees_total=summary["fees_total"], warn_unaccrued=warn_unaccrued,
    )
    return (
        split["supplier_credit"] + purchase_invoice_note_totals(invoice)[1]
    ).quantize(DEC)


def _auto_purchase_settlement_note(invoice) -> str:
    """نصّ ملاحظات سند التسوية التلقائي — مصدر واحد يكتبه الترحيل ويقرأه التمييز."""
    return f"صرف نقدي تلقائي — فاتورة شراء {invoice.invoice_number}"


def is_auto_cash_purchase_settlement(payment, invoice) -> bool:
    """هل هذا السند هو تسوية الفاتورة النقدية التلقائية (لا سند مستخدم)؟

    العلامة الصريحة (`auto_settled_invoice`) هي المرجع. البيانات السابقة لها
    تُطابَق بتوقيع صارم: نصّ الملاحظات الذي يولّده الكود + ارتباطٌ بهذه الفاتورة
    وحدها بلا توزيع — فلا يُلتقط سند مستخدم بالخطأ. مرآة
    `sales/services/flow.py` (`is_auto_cash_settlement`).
    """
    if payment.auto_settled_invoice_id == invoice.pk:
        return True
    if (payment.notes or "").strip() != _auto_purchase_settlement_note(invoice):
        return False
    if payment.purchase_invoice_id != invoice.pk:
        return False
    return not payment.allocations.all().exists()


class UnpostBlockedError(ValidationError):
    """رفضُ إلغاء الترحيل لمستندٍ مانع، مع روابطه المهيكلة للواجهة."""

    def __init__(self, message: str, blockers: list[dict]):
        super().__init__(message)
        self.blockers = blockers


def _add_blocker_link(
    links: list[dict], blocker_type: str, blocker_id: int, label: str
) -> None:
    """يضيف رابط مانع مرةً واحدة (نفس type+id) بلا تكرار."""
    if any(
        item["type"] == blocker_type and item["id"] == blocker_id
        for item in links
    ):
        return
    links.append({"type": blocker_type, "id": blocker_id, "label": label})


def guard_purchase_invoice_payments_before_unpost(
    invoice, *, action_label: str = "إلغاء ترحيل"
) -> None:
    """T-APINT: يمنع إلغاء ترحيل فاتورة شراء عليها سندات صرف مرحّلة.

    الجذر المُصلَح: إلغاء الترحيل كان يحذف قيود الفاتورة وحدها، فيبقى سند الصرف
    مرحّلاً وقيده **يدين ذمم المورد بلا مقابل** — رصيدٌ وهميّ لصالح الشركة عند
    مورّد لم يُدفع له شيء زائد. مرآةُ `guard_invoice_payments_before_unpost`
    على جانب البيع، وحارسِ الاعتمادية في `unpost_document` لحركات المخزون.

    السند التلقائي للشراء النقدي مستثنى — يُحرَّر بالحذف عبر
    `release_auto_cash_purchase_settlement` قبل الحذف لا بمنعه.

    المرتجعات المرحّلة على الفاتورة (أيّ وضع) تمنع إلغاء ترحيلها وإعادة احتسابها
    كذلك، وتُجمَع مع موانع الدفعات في رسالةٍ واحدة حتى لا يظهر أحدها ويختفي الآخر.
    """
    from sales.models import SupplierPayment, SupplierPaymentAllocation

    from accounting.services import guard_document_cheques_before_unpost

    document_label = f"فاتورة الشراء {invoice.invoice_number}"
    guard_document_cheques_before_unpost(
        list(Cheque.objects.filter(
            tenant_id=invoice.tenant_id, purchase_invoice=invoice)),
        document_label=document_label,
        action_label=action_label,
    )

    blockers: list[str] = []
    blocker_links: list[dict] = []
    for alloc in (
        SupplierPaymentAllocation.objects
        .filter(invoice=invoice, payment__is_posted=True)
        .select_related("payment")
    ):
        blockers.append(
            f"سند #{alloc.payment_id} ({Decimal(str(alloc.amount or 0)).quantize(DEC)})"
        )
        _add_blocker_link(
            blocker_links, "SUPPLIER_PAYMENT", alloc.payment_id, f"سند #{alloc.payment_id}"
        )
    for payment in (
        SupplierPayment.objects
        .filter(purchase_invoice=invoice, is_posted=True)
        .prefetch_related("allocations")
    ):
        if payment.allocations.all():
            continue  # حُسِب أعلاه بمبالغ توزيعه — لا يُعدّ مرّتين
        if is_auto_cash_purchase_settlement(payment, invoice):
            continue  # يُحرَّر لا يَمنع
        blockers.append(
            f"سند #{payment.id} ({Decimal(str(payment.amount or 0)).quantize(DEC)})"
        )
        _add_blocker_link(
            blocker_links, "SUPPLIER_PAYMENT", payment.id, f"سند #{payment.id}"
        )
    # الدفعات القديمة (PurchaseInvoicePayment) تحمل قيوداً مرحّلة أيضاً.
    from logistics.models import PurchaseInvoice, PurchaseInvoicePayment, PurchaseReturnAllocation
    for legacy in PurchaseInvoicePayment.objects.filter(invoice=invoice, is_posted=True):
        blockers.append(
            f"دفعة #{legacy.id} ({Decimal(str(legacy.amount or 0)).quantize(DEC)})"
        )
        _add_blocker_link(
            blocker_links, "LEGACY_PURCHASE_PAYMENT", legacy.id, f"دفعة #{legacy.id}"
        )

    returns_sentence = ""
    alloc_sentence = ""
    if not getattr(invoice, "is_return", False):
        posted_returns = list(
            PurchaseInvoice.objects.filter(
                tenant_id=invoice.tenant_id,
                original_invoice=invoice,
                is_return=True,
                is_posted=True,
            ).order_by("id").values_list("id", "invoice_number")
        )
        if posted_returns:
            numbers = "، ".join(num for _rid, num in posted_returns)
            logger.warning(
                "unpost blocked for purchase invoice: PURCHASE_INVOICE:%s posted_returns=%s",
                invoice.id, [rid for rid, _num in posted_returns],
            )
            returns_sentence = f"ألغِ ترحيل مرتجع الفاتورة {numbers} أولاً."
            for rid, num in posted_returns:
                _add_blocker_link(blocker_links, "PURCHASE_INVOICE", rid, num)

        alloc_returns = [
            (rid, num)
            for rid, num, orig_id in (
                PurchaseReturnAllocation.objects
                .filter(
                    tenant_id=invoice.tenant_id,
                    invoice=invoice,
                    purchase_return__tenant_id=invoice.tenant_id,
                    purchase_return__is_posted=True,
                )
                .order_by("id")
                .values_list(
                    "purchase_return_id",
                    "purchase_return__invoice_number",
                    "purchase_return__original_invoice_id",
                )
            )
            if orig_id != invoice.pk
        ]
        if alloc_returns:
            alloc_numbers = "، ".join(num for _rid, num in alloc_returns)
            logger.warning(
                "unpost blocked for purchase invoice: PURCHASE_INVOICE:%s return_allocations=%s",
                invoice.id, [rid for rid, _num in alloc_returns],
            )
            alloc_sentence = f"احذف تخصيص المرتجع {alloc_numbers} على هذه الفاتورة أولاً."
            for rid, num in alloc_returns:
                _add_blocker_link(blocker_links, "PURCHASE_INVOICE", rid, num)

    extra_sentences = [s for s in (returns_sentence, alloc_sentence) if s]
    if not blockers and not extra_sentences:
        return
    if blockers:
        logger.warning(
            "unpost blocked for purchase invoice %s: %d posted payment(s)",
            invoice.invoice_number, len(blockers),
        )
        message = (
            f"تعذّر {action_label} {document_label}: توجد سندات صرف مرحّلة عليها "
            f"({'، '.join(blockers)}). ألغِ ترحيل هذه السندات (أو احذفها) أولاً ثم "
            f"أعد المحاولة."
        )
        if extra_sentences:
            message = f"{message} {' '.join(extra_sentences)}"
        raise UnpostBlockedError(message, blocker_links)
    raise UnpostBlockedError(
        f"تعذّر {action_label} {document_label}: {' '.join(extra_sentences)}",
        blocker_links,
    )


def release_auto_cash_purchase_settlement(invoice, *, user=None) -> list[int]:
    """يحرّر سند التسوية النقدية التلقائي قبل إلغاء ترحيل فاتورة شرائه.

    هذا السند من إنتاج الترحيل نفسه (`_auto_settle_cash_purchase`) لا من إنشاء
    المستخدم، فيُحذف مع قيوده ضمن نفس معاملة إلغاء الترحيل ويُعاد إنشاؤه عند
    إعادة الترحيل — وإلا بقي معلّقاً (مدين ذمم بلا مقابل) وتضاعف عند كل إعادة
    ترحيل. سندات المستخدم لا تُمَسّ: يحرسها
    `guard_purchase_invoice_payments_before_unpost`.

    T-INTENT: شيكات السند تعود **مسودةً** قبل حذفه — وإلا بقيت «برسم الدفع» بلا
    سندٍ يحملها (الرابط `SET_NULL`) فلا يكنسها الترحيل التالي ولا تظهر نيّةً على
    المسودة. مرآة `release_auto_cash_settlement`.
    """
    from django.db.models import Q

    from accounting.services import record_document_cheque_unposting, unpost_document
    from sales.models import SupplierPayment

    candidates = (
        SupplierPayment.objects.filter(tenant_id=invoice.tenant_id)
        .filter(
            Q(auto_settled_invoice_id=invoice.pk)
            | Q(purchase_invoice_id=invoice.pk)
        )
        .distinct()
        .prefetch_related("allocations")
    )
    released: list[int] = []
    for payment in candidates:
        if not is_auto_cash_purchase_settlement(payment, invoice):
            continue
        if payment.is_posted:
            unpost_document(
                tenant_id=payment.tenant_id,
                reference_id=payment.id,
                journal_reference_types=["SUPPLIER_PAYMENT"],
                user=user,
                document_label=f"سند صرف تلقائي #{payment.id}",
            )
        record_document_cheque_unposting(list(payment.cheques.all()), user=user)
        payment_id = payment.id
        payment.delete()  # صفوف التوزيع تُحذف تلقائياً (CASCADE)
        released.append(payment_id)
        logger.info(
            "Released auto cash purchase settlement %s of invoice %s (unpost).",
            payment_id, invoice.invoice_number,
        )
    return released


def _import_ap_credit_subquery():
    """ما دائن به قيدُ الفاتورة ذممَ مورّدها (بالأساس) — نسخة SQL من `import_invoice_ap_credit`."""
    from django.db.models import OuterRef, Sum
    from accounting.models import JournalLine

    return (
        JournalLine.objects
        .filter(
            journal_id=OuterRef("journal_id"),
            account_id=OuterRef("partner__linked_account_id"),
            credit__gt=0,
        )
        .values("journal_id")
        .annotate(total=Sum("base_credit"))
        .values("total")[:1]
    )


def annotate_purchase_supplier_share(queryset):
    """`supplier_share`: ما يخصّ المورد من فاتورة الشراء — للدولية المرحّلة حصّته التي
    دائنه بها قيدُها (`import_invoice_ap_credit`)، ولغيرها `grand_total`.

    الفاتورة الدولية إجماليها محمَّل (بضاعة + شحن + تخليص + نقل)، وحصص الوكيل والمخلّص
    والناقل ليست مشترياتٍ من المورد — فـ«إجمالي المشتريات» في التقارير وكرت الطرف من هنا.
    """
    from django.db.models import Case, DecimalField, F, Q, Subquery, When
    from django.db.models.functions import Coalesce
    from logistics.models import PurchaseInvoice

    money = DecimalField(max_digits=18, decimal_places=2)
    return queryset.annotate(
        supplier_share=Case(
            When(
                Q(invoice_type=PurchaseInvoice.INVOICE_TYPE_INTERNATIONAL, is_return=False, is_posted=True),
                then=Coalesce(Subquery(_import_ap_credit_subquery(), output_field=money), F("grand_total")),
            ),
            default=F("grand_total"),
            output_field=money,
        ),
    )


def annotate_purchase_invoice_payment_summary(queryset):
    """نسخة SQL لملخص الدفع تُستخدم في القوائم والفلترة قبل pagination."""
    from django.db.models import (
        Case, CharField, DecimalField, F, OuterRef,
        Subquery, Sum, Value, When,
    )
    from django.db.models.functions import Coalesce, Greatest
    from accounting.models import JournalLine
    from django.db.models import Q
    from logistics.models import (
        PurchaseInvoice,
        PurchaseInvoiceFee,
        PurchaseInvoicePayment,
        PurchaseReturnAllocation,
    )
    from sales.models import (
        CreditDebitNote,
        CreditDebitNoteAllocation,
        PartyRefundAllocation,
        SupplierPayment,
        SupplierPaymentAllocation,
    )

    money = DecimalField(max_digits=18, decimal_places=2)

    def total_subquery(model, amount_field="amount", **filters):
        return (
            model.objects
            .filter(invoice_id=OuterRef("pk"), **filters)
            .values("invoice_id")
            .annotate(total=Sum(amount_field))
            .values("total")[:1]
        )

    # رسوم المورد وحده — نفس `purchase_invoice_fees_total`.
    fee_total = total_subquery(
        PurchaseInvoiceFee, credit_partner__isnull=True, credit_account__isnull=True)
    # T-ONACC: نفس قاعدة purchase_invoice_payment_summary — السند الموزَّع يُستثنى
    # من الربط المفرد ويُحسب بمبالغ توزيعه وحدها (فلا يتكرّر الاحتساب).
    linked_paid = (
        SupplierPayment.objects
        .filter(purchase_invoice_id=OuterRef("pk"), is_posted=True, allocations__isnull=True)
        .values("purchase_invoice_id")
        .annotate(total=Sum("amount"))
        .values("total")[:1]
    )
    allocated_paid = (
        SupplierPaymentAllocation.objects
        .filter(invoice_id=OuterRef("pk"), payment__is_posted=True)
        .values("invoice_id")
        .annotate(total=Sum(Coalesce("amount_in_invoice_currency", "amount")))
        .values("total")[:1]
    )
    legacy_paid = total_subquery(PurchaseInvoicePayment, is_posted=True)
    return_allocated_paid = total_subquery(
        PurchaseReturnAllocation,
        tenant_id=OuterRef("tenant_id"),
        purchase_return__tenant_id=OuterRef("tenant_id"),
        purchase_return__is_posted=True,
    )

    # نفس `purchase_invoice_note_totals`: المدين الموزَّع مع المدفوع، والدائن المربوط على المستحق.
    note_debit = (
        CreditDebitNoteAllocation.objects
        .filter(purchase_invoice_id=OuterRef("pk"), note__status=CreditDebitNote.STATUS_POSTED)
        .values("purchase_invoice_id")
        .annotate(total=Sum("amount_in_invoice_currency"))
        .values("total")[:1]
    )
    note_credit = (
        CreditDebitNote.objects
        .filter(related_purchase_invoice_id=OuterRef("pk"), status=CreditDebitNote.STATUS_POSTED,
                note_type=CreditDebitNote.TYPE_CREDIT)
        .values("related_purchase_invoice_id")
        .annotate(total=Sum("amount"))
        .values("total")[:1]
    )
    pending_cheques = (
        Cheque.objects
        .filter(
            purchase_invoice_id=OuterRef("pk"), status="Draft",
            supplier_payment__isnull=True,
        )
        .values("purchase_invoice_id")
        .annotate(total=Sum("amount"))
        .values("total")[:1]
    )
    # T-APPAID: التسوية داخل قيد الفاتورة نفسه (فواتير ما قبل Feature 2) —
    # نفس قاعدة `purchase_journal_settlement_debit` حرفاً بحرف: مدينُ حساب ذمم
    # المورد المرتبط، داخل قيد الفاتورة وحده، والمرجع مستثنى. القاعدتان في
    # موضعين ولا يجوز أن تفترقا — القائمة والتفصيل يقولان الرقم نفسه.
    journal_settled = (
        JournalLine.objects
        .filter(
            journal_id=OuterRef("journal_id"),
            account_id=OuterRef("partner__linked_account_id"),
            debit__gt=0,
        )
        .values("journal_id")
        .annotate(total=Sum("debit"))
        .values("total")[:1]
    )
    # 3ب: الفاتورة الدولية — جانب المورد وحده. نفس `import_invoice_ap_credit`
    # و`import_deal_payments_ap_debit` حرفاً بحرف: المستحقّ ما دائن به قيدُها
    # ذممَ المورد، والمدفوع يشمل مدينَ الذمم في قيود دفعات صفقتها المرحّلة —
    # بالأساس كلاهما (قيد الدفعة دولارٌ اسمي بسعرها).
    import_ap_credit = _import_ap_credit_subquery()
    deal_paid = (
        JournalLine.objects
        .filter(
            tenant_id=OuterRef("tenant_id"),
            account_id=OuterRef("partner__linked_account_id"),
            debit__gt=0,
            journal__logisticspayment__deal_id=OuterRef("deal_id"),
            journal__logisticspayment__is_posted=True,
        )
        .values("account_id")
        .annotate(total=Sum("base_debit"))
        .values("total")[:1]
    )
    import_doc = Q(invoice_type=PurchaseInvoice.INVOICE_TYPE_INTERNATIONAL, is_return=False)
    # نفس `purchase_return_settlement` حرفاً بحرف، والقاعدتان لا تفترقان.
    invoice_return_doc = Q(
        is_return=True,
        is_posted=True,
        return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
    )
    return_source_allocated = (
        PurchaseReturnAllocation.objects
        .filter(
            purchase_return_id=OuterRef("pk"),
            tenant_id=OuterRef("tenant_id"),
        )
        .values("purchase_return_id")
        .annotate(total=Sum("amount"))
        .values("total")[:1]
    )
    return_refunded = (
        PartyRefundAllocation.objects
        .filter(
            source_purchase_return_id=OuterRef("pk"),
            tenant_id=OuterRef("tenant_id"),
            refund__is_posted=True,
            refund__tenant_id=OuterRef("tenant_id"),
        )
        .values("source_purchase_return_id")
        .annotate(total=Sum("amount"))
        .values("total")[:1]
    )
    zero = Value(Decimal("0.00"), output_field=money)
    # نفس مجموع `list_return_settled`، ويُشارَك في `list_recorded_paid` بدل
    # تعشيش Case داخل Case (داخل شرط `invoice_return_doc` هو القيمة نفسها).
    return_settled_total = (
        Coalesce(Subquery(return_source_allocated, output_field=money), zero)
        + Coalesce(Subquery(return_refunded, output_field=money), zero)
    )

    queryset = queryset.annotate(
        list_import_ap_credit=Case(
            When(import_doc & Q(is_posted=True), then=Subquery(import_ap_credit, output_field=money)),
            default=None,
            output_field=money,
        ),
        list_deal_paid=Case(
            When(import_doc, then=Coalesce(Subquery(deal_paid, output_field=money), zero)),
            default=zero,
            output_field=money,
        ),
        list_fees_total=Coalesce(Subquery(fee_total, output_field=money), zero),
        list_linked_paid=Coalesce(Subquery(linked_paid, output_field=money), zero),
        list_allocated_paid=Coalesce(Subquery(allocated_paid, output_field=money), zero),
        list_legacy_paid=Coalesce(Subquery(legacy_paid, output_field=money), zero),
        list_note_debit=Coalesce(Subquery(note_debit, output_field=money), zero),
        list_note_credit=Coalesce(Subquery(note_credit, output_field=money), zero),
        list_return_allocated_paid=Coalesce(Subquery(return_allocated_paid, output_field=money), zero),
        list_return_settled=Case(
            When(invoice_return_doc, then=return_settled_total),
            default=zero,
            output_field=money,
        ),
        list_journal_settled=Case(
            When(is_return=True, then=zero),
            default=Coalesce(Subquery(journal_settled, output_field=money), zero),
            output_field=money,
        ),
    ).annotate(
        list_payable_total=Case(
            When(invoice_return_doc, then=F("grand_total")),
            default=(
                Coalesce(
                    F("list_import_ap_credit"),
                    F("grand_total") + F("list_fees_total"),
                    output_field=money,
                ) + F("list_note_credit")
            ),
            output_field=money,
        ),
        list_recorded_paid=Case(
            When(invoice_return_doc, then=return_settled_total),
            default=(
                # جمعٌ متوازن (3+4) بدل سلسلة يسارية من 7 حدود — القيمة نفسها
                # والعمق أقلّ طبقتين على الأقل.
                (F("list_linked_paid") + F("list_legacy_paid") + F("list_allocated_paid"))
                + (
                    (F("list_journal_settled") + F("list_deal_paid"))
                    + (F("list_note_debit") + F("list_return_allocated_paid"))
                )
            ),
            output_field=money,
        ),
    ).annotate(
        list_amount_paid=Case(
            When(
                list_recorded_paid__gt=F("list_payable_total"),
                then=F("list_payable_total"),
            ),
            default=F("list_recorded_paid"),
            output_field=money,
        ),
    ).annotate(
        # max(P - min(R, P), 0) = max(P - R, 0) — يزيل طبقة list_amount_paid
        # من تعشيش SQL ويحفظ القيمة نفسها للأعداد المنتهية.
        list_remaining_balance=Greatest(
            F("list_payable_total") - F("list_recorded_paid"),
            zero,
        ),
    ).annotate(
        # T-INTENT: الدفعة المرفقة بمسودة — نقدٌ منويّ + شيكات مسودة. نفس قاعدة
        # `purchase_invoice_pending_payment_total` حرفاً بحرف: لا تدخل «المدفوع»
        # ولا حالة الدفع، فما لم يُرحَّل ليس مدفوعاً في الدفاتر.
        list_pending_payment_total=Case(
            When(is_posted=True, then=zero),
            default=(
                F("attached_cash_amount")
                + Coalesce(Subquery(pending_cheques, output_field=money), zero)
            ),
            output_field=money,
        ),
    ).annotate(
        # list_payment_status خالٍ من إعادة تضمين السلسلة: R وP وحدهما. لأن
        # list_amount_paid = min(R, P) و list_remaining_balance = max(P - R, 0):
        # A >= P ⇔ R >= P، و A > 0 ⇔ R > 0 و P > 0، و max(P-R,0) <= 0 ⇔ R >= P.
        list_payment_status=Case(
            When(
                invoice_return_doc & Q(list_recorded_paid__gte=F("list_payable_total")),
                then=Value("paid"),
            ),
            When(
                invoice_return_doc
                & Q(list_recorded_paid__gt=0, list_payable_total__gt=0),
                then=Value("partially_paid"),
            ),
            When(invoice_return_doc, then=Value("unpaid")),
            When(list_payable_total__lte=0, then=Value("unpaid")),
            When(
                list_recorded_paid__gte=F("list_payable_total"),
                then=Value("paid"),
            ),
            When(list_recorded_paid__gt=0, then=Value("partially_paid")),
            default=Value("unpaid"),
            output_field=CharField(),
        ),
    )
    return queryset


def get_or_create_purchase_settings(tenant):
    """FEAT-1: يُعيد (أو يُنشئ) إعدادات الشراء للشركة بقيم افتراضية."""
    from logistics.models import PurchaseSettings

    tenant_id = getattr(tenant, "TenantID", tenant)
    obj = PurchaseSettings.objects.filter(tenant_id=tenant_id).first()
    if obj is None:
        obj = PurchaseSettings.objects.create(tenant_id=tenant_id)
    # T-DEFACC: الصندوق الافتراضي يُملأ من مصدر الشركة الواحد (إعدادات المبيعات ثم
    # الشجرة) بدل أن يبقى فارغاً فيرفض حفظ أي دفعة نقدية على فاتورة شراء.
    if obj.default_cash_account_id is None:
        from accounting.services import resolve_default_cash_account

        acc = resolve_default_cash_account(tenant_id)
        if acc:
            obj.default_cash_account = acc
            obj.save(update_fields=["default_cash_account"])
            logger.info(
                "purchase.settings.default_cash_filled tenant=%s account=%s",
                tenant_id, acc.pk,
            )
    return obj


def _resolve_ap_account(partner) -> Account:
    """P-H-3: يحلّ حساب الذمم الدائنة للمورد بسلسلة أولويات.

    1. حساب مرتبط بالمورد مباشرة (partner.linked_account)
    2. حساب ذمم مجموعة المورد (partner.group.account_payable)
    3. حساب برمز 2101 (حساب ذمم موردين معياري)
    4. أول حساب خصوم (Liability) نشط في الشركة
    """
    # T-DEFACC: المورد بلا حساب مربوط يُنشأ له حسابه تحت «الدائنون» أولاً — بلا
    # هذا كان القيد يقع على الأب العام فيختلط كل الموردين في حساب واحد.
    from accounting.api import ensure_partner_account

    partner = ensure_partner_account(partner) or partner
    if partner.linked_account_id:
        return partner.linked_account
    if partner.group_id:
        from partners.models import PartnerGroup
        g = PartnerGroup.objects.filter(pk=partner.group_id).first()
        if g and g.account_payable_id:
            return g.account_payable
    ap = Account.objects.filter(tenant_id=partner.tenant_id, code="2101").first()
    if ap:
        return ap
    ap = Account.objects.filter(
        tenant_id=partner.tenant_id, account_type="Liability", is_active=True,
    ).first()
    if ap:
        return ap
    raise ValidationError(
        f"لم يُعثر على حساب ذمم دائنة للمورد «{partner.name}». "
        "اربط المورد بحساب، أو حدد حساب ذمم للمجموعة، أو أنشئ حساب 2101."
    )


def create_supplier_payment_cheques(payment, cheques) -> None:
    """ينشئ شيكات سند الصرف بقاعدة واحدة — يستدعيها السيريالايزر والمنسّق معاً.

    كانت الكتابة في السيريالايزر وحده، فأيّ مسارٍ ثانٍ يعني نسخةً ثانية من عقد
    الشيك (الاتجاه والحالة الابتدائية وقصّ الحقول) تفترق عنها غداً.
    """
    from accounting.models import Cheque as _Cheque

    for c in cheques or []:
        _Cheque.objects.create(
            tenant=payment.tenant,
            supplier_payment=payment,
            partner=payment.partner,
            direction='Outgoing',
            status='Draft',  # يصير «برسم الدفع» عند ترحيل السند
            cheque_number=str(c['cheque_number']).strip(),
            amount=Decimal(str(c['amount'])).quantize(DEC),
            currency=payment.currency,
            bank_name=(c.get('bank_name') or '')[:100],
            account_number=(c.get('account_number') or '')[:50],
            bank_branch=(c.get('bank_branch') or '')[:100],
            due_date=c.get('due_date') or None,
            issue_date=c.get('issue_date') or None,
            payee_name=(c.get('payee_name') or '')[:150],
            notes=c.get('notes') or '',
        )


def _validate_supplier_cheque_payloads(cheques, *, require_due_date=True) -> Decimal:
    """يتحقّق من صفوف الشيكات ويعيد مجموعها — نفس شروط جانب البيع."""
    total = Decimal('0')
    for i, c in enumerate(cheques or []):
        if not str(c.get('cheque_number', '')).strip():
            raise ValidationError("الشيك #%d: رقم الشيك مطلوب." % (i + 1))
        try:
            amount = Decimal(str(c.get('amount', 0)))
        except Exception:
            raise ValidationError("الشيك #%d: مبلغ غير صالح." % (i + 1))
        if amount <= 0:
            raise ValidationError("الشيك #%d: المبلغ يجب أن يكون أكبر من صفر." % (i + 1))
        if require_due_date and not c.get('due_date'):
            raise ValidationError("الشيك #%d: تاريخ الاستحقاق مطلوب." % (i + 1))
        total += amount
    return total.quantize(DEC)


def attach_purchase_payment_voucher(
    invoice,
    *,
    cash_amount=0,
    cash_account_id=None,
    cheques=None,
    user=None,
):
    """T-INTENT: يربط نيّة دفع بمسودة فاتورة الشراء — مرآة `attach_payment_voucher`.

    تحضيرٌ لا دفع: لا قيد ولا سند صرف ولا أثر على رصيد المورد. عند ترحيل
    الفاتورة يكنس `_settle_attached_purchase_intent` النقدَ والشيكات معاً في
    **سند صرف واحد**. Replace-semantics: كل نداء يستبدل ما سبق، و`{0, []}` يمسح.
    """
    if invoice.is_posted:
        raise ValidationError("لا يمكن تعديل السند بعد ترحيل الفاتورة.")

    cash_amount = Decimal(str(cash_amount or 0)).quantize(DEC)
    if cash_amount < 0:
        raise ValidationError("مبلغ النقدي لا يمكن أن يكون سالباً.")

    cheques = cheques or []
    cheques_total = _validate_supplier_cheque_payloads(cheques, require_due_date=False)

    # المسودة الدولية: السقف حصّة المورد لا إجماليها المحمَّل — وإلا رُفض
    # الترحيل عند كنس شيكاتٍ تتجاوز ما يدائنه به (`post_supplier_payment`).
    payable = purchase_invoice_supplier_payable(invoice)
    intent_total = (cash_amount + cheques_total).quantize(DEC)
    if intent_total > payable:
        if _is_import_supplier_doc(invoice):
            raise ValidationError(
                f"مجموع الدفعة المرفقة ({intent_total}) يتجاوز ما يخصّ المورد من "
                f"الفاتورة ({payable}) — حصص الشحن والتخليص والنقل تُدفع لأصحابها."
            )
        raise ValidationError(
            f"مجموع الدفعة المرفقة ({intent_total}) يتجاوز مبلغ الفاتورة {payable}."
        )
    cash_account_id = cash_account_id or None
    if cash_amount > 0 and cash_account_id:
        if not Account.objects.filter(
            pk=cash_account_id, tenant_id=invoice.tenant_id
        ).exists():
            raise ValidationError("حساب الصندوق/البنك غير موجود في هذه الشركة.")

    with transaction.atomic():
        invoice.attached_cash_amount = cash_amount
        invoice.attached_cash_account_id = cash_account_id if cash_amount > 0 else None
        invoice.save(update_fields=[
            "attached_cash_amount", "attached_cash_account",
        ])

        # استبدال الشيكات المسودة وحدها — ما تجاوز «برسم الدفع» لا يُمسّ.
        Cheque.objects.filter(
            purchase_invoice=invoice, status="Draft", supplier_payment__isnull=True,
        ).delete()
        for c in cheques:
            Cheque.objects.create(
                tenant_id=invoice.tenant_id,
                purchase_invoice=invoice,
                partner=invoice.partner,
                direction="Outgoing",
                status="Draft",
                cheque_number=str(c.get("cheque_number")).strip(),
                bank_name=(c.get("bank_name") or "")[:100],
                amount=Decimal(str(c.get("amount"))).quantize(DEC),
                currency_id=invoice.currency_id,
                due_date=c.get("due_date") or None,
                issue_date=c.get("issue_date") or None,
                payee_name=(c.get("payee_name") or "")[:150],
                notes=c.get("notes") or "",
            )

    # الملخّص المخزَّن على النسخة صار بائتاً بعد تغيير النيّة.
    invoice._payment_summary_cache = None
    return invoice


def _attached_purchase_settlement_note(invoice) -> str:
    """توقيع سند دفع ما وصل مرفقاً مع فاتورة الشراء (شيكات ± نقد)."""
    return f"دفع مرفق مع فاتورة الشراء {invoice.invoice_number}"


def settle_attached_purchase_intent(invoice, *, user=None) -> Decimal:
    """T-INTENT: يجسّد نيّة الدفع المرفقة بفاتورة الشراء في **سند صرف واحد**.

    مرآة `sales/services/flow.py` (`_settle_attached_cheques`). يُستدعى داخل
    معاملة الترحيل بعد القيد وقبل التسوية النقدية التلقائية، فيجد الأخيرُ
    الفاتورةَ مسوّاةً جزئياً ويكمل الباقي وحده بدل أن يخرج سندان.

    النيّة تُقصّ على ما بقي فعلاً: نيّةٌ بائتة نجت من إلغاء ترحيلٍ ثم دُفعت
    الفاتورة يدوياً لا يجوز أن تُدفع ثانيةً عند إعادة الترحيل.

    `attached_cash_amount` **لا يُمسح** — هو سجلّ النيّة الدائم، والتجسّد هو
    السند (`auto_settled_invoice`) الذي يُحرَّر مع إلغاء الترحيل.

    يُعيد المبلغ الذي سُوّي (صفر إن لا نيّة).
    """
    from accounting.services import require_payment_rate
    from sales.models import SupplierPayment, SupplierPaymentAllocation
    from sales.services import post_supplier_payment

    if invoice.is_return:
        # الشيك الصادر لا معنى له على مرتجع شراء — يُترك مسودةً بلا تسوية.
        return Decimal("0.00")
    cheques = list(
        Cheque.objects.filter(
            tenant_id=invoice.tenant_id, purchase_invoice=invoice,
            status="Draft", supplier_payment__isnull=True,
        )
    )
    cheques_total = sum(
        (Decimal(str(c.amount or 0)) for c in cheques), Decimal("0")
    ).quantize(DEC)
    cash_intent = Decimal(str(invoice.attached_cash_amount or 0)).quantize(DEC)
    if cheques_total + cash_intent <= 0:
        return Decimal("0.00")

    invoice._payment_summary_cache = None
    remaining = purchase_invoice_payment_summary(invoice)["remaining_balance"]
    if remaining <= 0:
        return Decimal("0.00")
    cash_part = min(cash_intent, max((remaining - cheques_total).quantize(DEC), Decimal("0")))
    amount = min((cheques_total + cash_part).quantize(DEC), remaining)
    if amount <= 0:
        return Decimal("0.00")

    # T-CASHBOX M1: المرفق **أولاً** — اختيار المستخدم في لوحة الدفع لا يكتبه
    # إلا `attach-payment/`، بينما رأس الفاتورة تملؤه الواجهة تلقائياً. بالعكس
    # كان الرأس يبتلع الاختيار فيُدائَن صندوقٌ آخر بصمت.
    cash_account_id = (
        invoice.attached_cash_account_id or invoice.cash_or_bank_account_id
    )
    if not cash_account_id:
        from accounting.services import resolve_default_cash_account

        default_cash = resolve_default_cash_account(invoice.tenant_id)
        cash_account_id = default_cash.pk if default_cash else None
    if not cash_account_id:
        # التخطّي هنا يعني إسقاط دفعة مدفوعة بصمت، فالترحيل كلّه يرتدّ ويبقى
        # المستند مسودة مع رسالة تُسمّي الإعداد الناقص.
        raise ValidationError(
            f"الفاتورة {invoice.invoice_number} عليها دفعة مرفقة لكن لا يوجد "
            "حساب صندوق/بنك لتحرير سند الصرف. عيّن الصندوق الافتراضي للشركة "
            "أو حدّد حساب الصندوق على الفاتورة."
        )

    payment = SupplierPayment.objects.create(
        tenant_id=invoice.tenant_id,
        partner_id=invoice.partner_id,
        payment_date=invoice.invoice_date or timezone.localdate(),
        amount=amount,
        currency_id=invoice.currency_id,
        # نيّة الدفع تتجسّد لحظة ترحيل الفاتورة: سعرها الذي أُدخل للتو — وفاتورةٌ
        # أجنبية بسعر 1 تُرفض هنا بدل أن يُرحَّل سندها بالشيكل.
        exchange_rate=require_payment_rate(invoice.currency_id, invoice.exchange_rate),
        cash_or_bank_account_id=cash_account_id,
        auto_settled_invoice=invoice,
        notes=_attached_purchase_settlement_note(invoice),
    )
    if cheques:
        Cheque.objects.filter(pk__in=[c.pk for c in cheques]).update(
            supplier_payment=payment
        )
    SupplierPaymentAllocation.objects.create(
        tenant_id=invoice.tenant_id,
        payment=payment,
        invoice=invoice,
        amount=amount,
    )
    post_supplier_payment(payment, user=user)
    invoice._payment_summary_cache = None

    from core.activity import log_activity

    log_activity(
        action="payment", entity_type="supplier_payment", entity_id=payment.id,
        entity_label=f"#{payment.id}", description="سند صرف دفعة مرفقة",
        partner_ids=[payment.partner_id], tenant=invoice.tenant, user=user,
    )
    log_activity(
        action="post", entity_type="supplier_payment", entity_id=payment.id,
        entity_label=f"#{payment.id}", description="ترحيل سند صرف دفعة مرفقة",
        partner_ids=[payment.partner_id], tenant=invoice.tenant, user=user,
    )
    logger.info(
        "Settled attached payment of purchase invoice %s via supplier payment %s "
        "(cheques %s + cash %s of %s).",
        invoice.invoice_number, payment.id, cheques_total, cash_part, amount,
    )
    return amount


def purchase_invoice_pending_payment_total(invoice) -> Decimal:
    """T-INTENT: الدفعة المرفقة بمسودة شراء — نقدٌ منويّ + شيكات مسودة.

    مرآة `sales.services.invoice_pending_payment_total`. لا تدخل «المدفوع» ولا
    تغيّر حالة الدفع — فما لم يُرحَّل ليس مدفوعاً في الدفاتر. تقرأ التعليق
    `pending_cheques_total` إن حُقن، فلا استعلامٌ لكل صفّ في القائمة.
    """
    if invoice.is_posted:
        return Decimal("0.00")
    cheques_total = getattr(invoice, "pending_cheques_total", None)
    if cheques_total is None:
        from django.db.models import Sum

        cheques_total = Cheque.objects.filter(
            purchase_invoice_id=invoice.pk, status="Draft",
            supplier_payment__isnull=True,
        ).aggregate(total=Sum("amount"))["total"]
    return (
        Decimal(str(invoice.attached_cash_amount or 0))
        + Decimal(str(cheques_total or 0))
    ).quantize(DEC)


def suggest_supplier_fifo_allocations(*, tenant_id: int, partner_id: int, amount):
    """T-PSIMPL: اقتراح توزيع سند صرف على فواتير المورّد من الأقدم (FIFO).

    مرآة `sales/services/numbering.py` (`suggest_fifo_allocations`) على جانب
    المورّد. كانت موجودة للعميل وحده، فتوزيعُ سندٍ كبير على فواتير مورّدٍ يبقى
    عملاً يدوياً وبحساباتٍ على ورقة.

    الترتيب بالاستحقاق ثم بتاريخ الفاتورة: أقدمُ ما استحقّ يُسدَّد أولاً — وهو
    المعنى الذي يريده المستخدم من «FIFO» هنا، لا أقدمُ ما صدر.

    «المتبقّي» يأتي من `annotate_purchase_invoice_payment_summary` — القاعدة
    نفسها التي تحكم القائمة والتقارير، فلا حسبةَ رابعة.
    """
    from logistics.models import PurchaseInvoice

    remaining = Decimal(str(amount or 0)).quantize(DEC)
    if remaining <= 0:
        return []
    rows = annotate_purchase_invoice_payment_summary(
        PurchaseInvoice.objects.filter(
            tenant_id=tenant_id, partner_id=partner_id,
            is_posted=True, is_return=False,
        )
    ).order_by('due_date', 'invoice_date', 'id')

    out: list[dict] = []
    for inv in rows:
        if remaining <= 0:
            break
        due = Decimal(str(inv.list_remaining_balance or 0)).quantize(DEC)
        if due <= 0:
            continue
        take = min(due, remaining)
        out.append({
            'invoice': inv.id,
            'invoice_number': inv.invoice_number,
            'due_date': inv.due_date.isoformat() if inv.due_date else None,
            'amount': str(take),
        })
        remaining -= take
    return out


def pay_purchase_invoice(
    invoice,
    *,
    cash=None,
    cash_account_id=None,
    cheques=None,
    from_on_account=None,
    payment_date=None,
    exchange_rate=None,
    user=None,
):
    """T-APPAY: دفع فاتورة الشراء من نقطة واحدة — نقد + شيكات + سلف المورّد، ذرّياً.

    مرآة `sales/services/flow.py` (`collect_invoice_payment`). كان الدفع على جانب
    الشراء خطوتين منفصلتين في الواجهة: «رحّل» ثم «افتح سند الصرف» — نداءان
    مستقلّان، فانقطاعُ الثاني يترك فاتورةً مرحّلة بلا سند ومورّداً دائناً بلا سبب
    ظاهر للمستخدم الذي ظنّ أنه دفع.

    **صفر منطق ترحيل جديد** — تركيبُ خدمات قائمة:

    1. النقد + الشيكات ⇒ **سند صرف واحد** (`post_supplier_payment`) بتوزيعٍ
       مقصوص على المتبقّي؛ ما زاد يبقى «على الحساب» سلفةً للمورّد (T-ONACC).
    2. كل صفّ `from_on_account` ⇒ `allocate_supplier_payment`: ربطٌ بلا قيد
       جديد — ترحيلُ ذلك السند دَيَّن الذمم أصلاً.
    3. الفاتورة النقدية مدفوعةٌ بالتعريف: نقدٌ **غير مذكور** يُكمَّل تلقائياً،
       ونقصٌ بعد نقدٍ مذكور يَرفض العملية كلَّها.

    الفاتورة يجب أن تكون **مرحّلة** قبل الاستدعاء — الترحيل يملكه
    `PurchaseInvoiceViewSet.post_to_accounting`، والنقطة `pay/` تجمع الاثنين في
    `transaction.atomic()` واحد فلا تُترك فاتورةٌ مرحّلة بسندٍ نصفِ مولود.

    from_on_account: `[{"payment_id": <id>, "amount": <Decimal|str>}, ...]`

    exchange_rate: سعر صرف الدفعة لفاتورةٍ بعملةٍ غير الشيكل — إلزامي (يوم الدفع غير يوم
    الفاتورة). الفاتورة النقدية وحدها تُدفع لحظتها فتأخذ سعرها الذي أُدخل للتو.
    """
    from accounting.services import require_payment_rate
    from sales.models import SupplierPayment, SupplierPaymentAllocation
    from sales.services import allocate_supplier_payment, post_supplier_payment

    if exchange_rate in (None, '') and invoice.payment_type == 'cash':
        exchange_rate = invoice.exchange_rate
    pay_rate = require_payment_rate(invoice.currency_id, exchange_rate)

    cheque_rows = list(cheques or [])
    on_account_rows = list(from_on_account or [])
    # «غير مذكور» ليس «صفراً»: الأول يُكمَّل على الفاتورة النقدية، والثاني إعلانُ
    # نيّةٍ بعدم دفع نقد فيُحاسَب عليه.
    cash_given = cash is not None and str(cash).strip() != ""
    try:
        cash_amount = Decimal(str(cash or 0)).quantize(DEC)
    except Exception:
        raise ValidationError("مبلغ النقدي غير صالح.")
    if cash_amount < 0:
        raise ValidationError("مبلغ النقدي لا يمكن أن يكون سالباً.")
    cheques_total = _validate_supplier_cheque_payloads(cheque_rows)

    on_account_total = Decimal('0')
    for i, row in enumerate(on_account_rows):
        if not row.get('payment_id'):
            raise ValidationError("الرصيد #%d: رقم سند الصرف مطلوب." % (i + 1))
        try:
            amount = Decimal(str(row.get('amount', 0)))
        except Exception:
            raise ValidationError("الرصيد #%d: مبلغ غير صالح." % (i + 1))
        if amount <= 0:
            raise ValidationError("الرصيد #%d: المبلغ يجب أن يكون أكبر من صفر." % (i + 1))
        on_account_total += amount

    if getattr(invoice, 'is_return', False):
        raise ValidationError(
            "مرتجع الشراء لا يُدفع — هو يخفّض ذمم المورد بحكم تعريفه."
        )

    payment = None
    with transaction.atomic():
        if not invoice.is_posted:
            raise ValidationError(
                "الفاتورة %s غير مرحّلة — رحّلها أولاً أو اطلب الترحيل مع الدفع."
                % invoice.invoice_number
            )
        invoice.refresh_from_db()
        summary = purchase_invoice_payment_summary(invoice)
        remaining = Decimal(str(summary['remaining_balance'])).quantize(DEC)
        amount = (cash_amount + cheques_total).quantize(DEC)
        target = max((remaining - on_account_total).quantize(DEC), Decimal('0'))

        is_cash_invoice = invoice.payment_type == 'cash'
        if is_cash_invoice and not cash_given and amount < target:
            cash_amount = (cash_amount + target - amount).quantize(DEC)
            amount = (cash_amount + cheques_total).quantize(DEC)

        if amount <= 0 and not on_account_rows:
            raise ValidationError("لا مبلغ للدفع.")

        if amount > 0:
            resolved_cash_id = cash_account_id or invoice.cash_or_bank_account_id
            if not resolved_cash_id:
                from accounting.services import resolve_default_cash_account
                default_cash = resolve_default_cash_account(invoice.tenant_id)
                resolved_cash_id = default_cash.pk if default_cash else None
            if not resolved_cash_id:
                raise ValidationError(
                    "دفع الفاتورة %s يحتاج حساب صندوق/بنك لتحرير سند الصرف. عيّن "
                    "صندوقاً افتراضياً في الإعدادات أو حدّد حساب الصندوق على "
                    "الفاتورة." % invoice.invoice_number
                )
            payment = SupplierPayment.objects.create(
                tenant_id=invoice.tenant_id,
                partner_id=invoice.partner_id,
                purchase_invoice=invoice,
                payment_date=payment_date or invoice.invoice_date or timezone.localdate(),
                amount=amount,
                currency_id=invoice.currency_id,
                exchange_rate=pay_rate,
                cash_or_bank_account_id=resolved_cash_id,
                notes="سند صرف من داخل الفاتورة",
            )
            create_supplier_payment_cheques(payment, cheque_rows)
            allocated = min(amount, target)
            if allocated > 0:
                SupplierPaymentAllocation.objects.create(
                    tenant_id=invoice.tenant_id,
                    payment=payment,
                    invoice=invoice,
                    amount=allocated,
                    amount_in_invoice_currency=allocated,
                )
            post_supplier_payment(payment, user=user)
            from core.activity import log_activity
            log_activity(
                action='payment', entity_type='supplier_payment',
                entity_id=payment.id, entity_label='#%s' % payment.id,
                description='سند صرف من داخل الفاتورة',
                partner_ids=[payment.partner_id], tenant=invoice.tenant, user=user,
            )
            log_activity(
                action='post', entity_type='supplier_payment',
                entity_id=payment.id, entity_label='#%s' % payment.id,
                description='ترحيل سند صرف من داخل الفاتورة',
                partner_ids=[payment.partner_id], tenant=invoice.tenant, user=user,
            )

        for row in on_account_rows:
            source = SupplierPayment.objects.filter(
                pk=row['payment_id'], tenant_id=invoice.tenant_id,
            ).first()
            if source is None:
                raise ValidationError(
                    "سند الصرف #%s غير موجود في هذه الشركة." % row['payment_id']
                )
            if source.partner_id != invoice.partner_id:
                raise ValidationError(
                    "سند الصرف #%s لا يخصّ مورّد الفاتورة." % source.pk
                )
            if not source.is_posted:
                raise ValidationError(
                    "سند الصرف #%s غير مرحّل — لا رصيد منه على الحساب." % source.pk
                )
            allocate_supplier_payment(
                source, [{'invoice': invoice.pk, 'amount': row['amount']}], user=user,
            )

        invoice = type(invoice).objects.get(pk=invoice.pk)
        left = Decimal(
            str(purchase_invoice_payment_summary(invoice)['remaining_balance'])
        ).quantize(DEC)
        if is_cash_invoice and left > DEC:
            raise ValidationError(
                "الفاتورة نقدية — المدفوع لا يغطي الإجمالي؛ اجعلها فاتورة ذمم "
                "(آجلة) أو أكمل المبلغ."
            )
    logger.info(
        "Paid purchase invoice %s: payment=%s amount=%s on_account=%s left=%s",
        invoice.invoice_number, getattr(payment, 'id', None), amount,
        on_account_total, left,
    )
    return payment


def _find_default_warehouse(tenant):
    """المستودع الافتراضي (أو أول مستودع نشط بالاسم)؛ `None` إن لم يوجد مستودع نشط.

    القاعدة الوحيدة لـ«الافتراضي»: يستعملها `_resolve_default_warehouse` وفحص رصيد GRR
    (`logistics/domain/goods_returns.py`، `_warehouse_product_balances`) فلا تتباعدان.
    """
    from inventory.models import Warehouse

    return (
        Warehouse.objects.filter(tenant=tenant, is_active=True)
        .order_by('-is_default', 'name')
        .first()
    )


def _resolve_default_warehouse(tenant, *, error_message: str | None = None):
    """المستودع الافتراضي (أو أول مستودع نشط بالاسم)؛ يرفض إن لم يوجد مستودع نشط."""
    warehouse = _find_default_warehouse(tenant)
    if not warehouse:
        logger.warning(
            "No active default warehouse for tenant=%s",
            getattr(tenant, 'TenantID', tenant),
        )
        raise ValidationError(
            error_message
            or "لا يوجد مستودع نشط لاستلام البضاعة. أنشئ مستودعاً (أو اجعله الافتراضي) أولاً."
        )
    return warehouse


def resolve_ship_goods_on_post(tenant, *, requested=None, stored=None) -> bool:
    """يحسم خيار الإخراج عند الترحيل: الإعداد (always/never) ثم قيمة الطلب ثم المحفوظة."""
    from .models import PurchaseSettings

    setting = get_or_create_purchase_settings(tenant).return_goods_on_post
    if setting == PurchaseSettings.RETURN_GOODS_ALWAYS:
        return True
    if setting == PurchaseSettings.RETURN_GOODS_NEVER:
        return False
    if requested is not None:
        if isinstance(requested, bool):
            return requested
        return str(requested).strip().lower() in ('1', 'true', 'yes', 'on')
    if stored is not None:
        return bool(stored)
    return True


def _resolve_inventory_account(tenant) -> Account:
    """حساب المخزون لقيد استلام البضاعة — 1104 ثم مخزون بالاسم ثم أصل."""
    acc = (
        Account.objects.filter(tenant=tenant, code="1104").first()
        or Account.objects.filter(
            tenant=tenant, account_type="Asset", name__icontains="مخزون",
        ).first()
        or Account.objects.filter(
            tenant=tenant, account_type="Asset", is_active=True,
        ).first()
    )
    if not acc:
        raise ValidationError(
            "لم يُعثر على حساب مخزون (1104). أكمل شجرة الحسابات أولاً."
        )
    return acc


def _resolve_vat_input_account(tenant) -> Account:
    """حساب ضريبة المدخلات (1105) — مطلوب عند وجود ضريبة على الاستلام."""
    acc = (
        Account.objects.filter(tenant=tenant, code="1105").first()
        or Account.objects.filter(
            tenant=tenant, account_type="Asset", name__icontains="ضريبة",
        ).first()
    )
    if not acc or acc.account_type != "Asset":
        raise ValidationError(
            "ضريبة المدخلات > 0 تتطلب حساب «1105 ضريبة مدخلات» من نوع Asset."
        )
    return acc


def _resolve_gr_ir_account(tenant) -> Account:
    """الحساب الوسيط «بضاعة مُستلَمة لم تُفوتَر» (GR/IR Clearing، كود 2110).

    يفصل حدث استلام البضاعة عن الالتزام للمورّد: قيد الاستلام يدائنه، وقيد
    الفاتورة يدينه — فيُصفَّر عندما يُنشآن معاً. يُنشأ تلقائياً للمستأجرين الذين
    لم تُبذَر شجرتهم بعد (لا يتطلب إعادة seed).
    """
    acc = Account.objects.filter(tenant=tenant, code=GR_IR_ACCOUNT_CODE).first()
    if acc:
        if acc.name != GR_IR_ACCOUNT_NAME or acc.account_type != "Liability":
            logger.error(
                "GR/IR account code collision: tenant=%s code=%s account=%s name=%r type=%s",
                tenant.TenantID, GR_IR_ACCOUNT_CODE, acc.id, acc.name, acc.account_type,
            )
            raise ValidationError(
                f"رمز حساب وسيط الاستلام {GR_IR_ACCOUNT_CODE} مستخدم لحساب آخر."
            )
        return acc
    parent = Account.objects.filter(tenant=tenant, code="21").first()
    acc, created = Account.objects.get_or_create(
        tenant=tenant,
        code=GR_IR_ACCOUNT_CODE,
        defaults={
            "name": GR_IR_ACCOUNT_NAME,
            "account_type": "Liability",
            "parent": parent,
            "is_active": True,
        },
    )
    if created:
        logger.info(
            "Created GR/IR clearing account: tenant=%s account=%s code=%s",
            tenant.TenantID, acc.id, GR_IR_ACCOUNT_CODE,
        )
    return acc


def _resolve_price_variance_account_id(tenant) -> int:
    """حساب فروقات أسعار الشراء: مرتجع الإرسالية (فرق كلفة الطبقة عن سعر تسوية 2110) وإعادة تقييم الكلفة الواصلة للقطة الثابتة.

    الترتيب: `PurchaseSettings.price_variance_account`، ثم
    `SalesSettings.cost_variance_account`، وإلا «فروقات أسعار الشراء» (كود 5105)
    يُنشأ تلقائياً كـ2110 دون كتابته في الإعدادات.
    """
    from sales.models import SalesSettings

    ps = get_or_create_purchase_settings(tenant)
    if ps.price_variance_account_id:
        return ps.price_variance_account_id
    cost_variance_id = (
        SalesSettings.objects.filter(tenant=tenant)
        .values_list("cost_variance_account_id", flat=True)
        .first()
    )
    if cost_variance_id:
        return cost_variance_id

    acc = Account.objects.filter(tenant=tenant, code=PRICE_VARIANCE_ACCOUNT_CODE).first()
    if acc:
        if acc.name != PRICE_VARIANCE_ACCOUNT_NAME or acc.account_type != "Expense":
            logger.error(
                "Price variance account code collision: tenant=%s code=%s account=%s name=%r type=%s",
                tenant.TenantID, PRICE_VARIANCE_ACCOUNT_CODE, acc.id, acc.name, acc.account_type,
            )
            raise ValidationError(
                f"رمز حساب فروقات أسعار الشراء {PRICE_VARIANCE_ACCOUNT_CODE} مستخدم لحساب آخر."
            )
        return acc.id
    parent = Account.objects.filter(tenant=tenant, code="51").first()
    acc, created = Account.objects.get_or_create(
        tenant=tenant,
        code=PRICE_VARIANCE_ACCOUNT_CODE,
        defaults={
            "name": PRICE_VARIANCE_ACCOUNT_NAME,
            "account_type": "Expense",
            "parent": parent,
            "is_active": True,
        },
    )
    if created:
        logger.info(
            "Created purchase price variance account: tenant=%s account=%s code=%s",
            tenant.TenantID, acc.id, PRICE_VARIANCE_ACCOUNT_CODE,
        )
    return acc.id


def goods_clearing_unit_costs(invoice, total_clearing):
    """يوزّع قيمة البضاعة المارّة بالوسيط (GR/IR) على بنود الفاتورة بنسبة قيمة
    السطر، ويُرجع {item_id: (تكلفة الوحدة, حصة السطر)}.

    مصدر توزيع واحد لقيد الاستلام عند الترحيل ولاستلام البنود لاحقاً — فتتطابق
    قيمة المخزون الفعلية (WAC) مع رصيد حساب المخزون في الدفتر مهما كان المسار.
    آخر سطر يأخذ الباقي لتفادي فروق التقريب.

    الفاتورة الدولية تُوزَّن بتكلفتها المستوردة (`landed_line_total_ils`) لا بسعر
    الصفقة: حصص الشحن والتخليص لا تتبع سعر المورّد، فسعران متساويان قد يحملان
    تكلفتين نازلتين مختلفتين.
    """
    goods_lines = [
        it for it in invoice.items.all()
        if it.product_id and not it.expense_account_id
        and Decimal(str(it.quantity or 0)) > 0
    ]
    use_landed = bool(goods_lines) and all(
        it.landed_line_total_ils is not None and Decimal(str(it.landed_line_total_ils)) > 0
        for it in goods_lines
    )

    def _line_value(it):
        if use_landed:
            return Decimal(str(it.landed_line_total_ils))
        return Decimal(str(it.total_price or it.quantity * it.unit_price or 0))

    base = sum((_line_value(it) for it in goods_lines), Decimal('0'))
    total_clearing = Decimal(str(total_clearing or 0))
    out: dict[int, tuple[Decimal, Decimal]] = {}
    allocated = Decimal('0')
    for idx, it in enumerate(goods_lines):
        qty = Decimal(str(it.quantity or 0))
        line_val = _line_value(it)
        if idx == len(goods_lines) - 1:
            cost_share = total_clearing - allocated
        elif base > 0:
            cost_share = (total_clearing * line_val / base).quantize(DEC)
        else:
            cost_share = Decimal('0')
        allocated += cost_share
        out[it.id] = ((cost_share / qty) if qty > 0 else Decimal('0'), cost_share)
    return out


def posted_goods_line_costs(invoice):
    """{item_id: قيمة السطر في المخزون} لفاتورة دولية مرحّلة — أو None.

    قيمة البند = تكلفته المستوردة الحالية (`landed_line_total_ils`: بضاعة + شحن + تخليص
    + نقل، وتعديلاتها بعد الترحيل — `domain/landed_revaluation.py` يحدّثها) + حصّته ممّا
    رسمله قيدُها فوقها: الرسوم المرسملة، وعمولات التحويل التي دائنها
    (`payment_posting.invoice_journal_commission_ils`)، وضريبتها إن لم يُدِنها مدخلاتٍ
    (`import_invoice_capitalized_tax`) — بتوزيع `goods_clearing_unit_costs`
    نفسه الذي تُستلَم به البضاعة ويُرحَّل به قيد الاستلام، فيساوي مدينَه بالقرش.
    مصدرُ متوسط «تكلفة المنتجات» (`inventory.services.product_cost_breakdown`): كان
    `landed_line_total_ils` وحده فيسقط العمولة والرسوم المرسملة — «الكمية × avg_cost»
    أقلّ من 1104 بها (INV-0022: 68.04). البند المجاني (تكلفته المستوردة 0 — قطع غيار هدية)
    حصّته 0 كما في حركة استلامه، ولا يُسقط الفاتورة (INV-0024: كان المتوسط بلا الرسوم والعمولة
    والضريبة). None لغيرها (محلية، مرتجع، غير مرحّلة، بندٌ لم تُحسب تكلفته المستوردة، أو كل
    البنود صفر) — يبقى للمستدعي مصدره المعتاد.
    """
    from .models import PurchaseInvoice
    from .payment_posting import invoice_journal_commission_ils

    if (invoice.invoice_type != PurchaseInvoice.INVOICE_TYPE_INTERNATIONAL
            or invoice.is_return or not invoice.is_posted):
        return None
    goods = [
        it for it in invoice.items.all()
        if it.product_id and not it.expense_account_id and Decimal(str(it.quantity or 0)) > 0
    ]
    if not goods or any(it.landed_line_total_ils is None for it in goods) or not any(
            Decimal(str(it.landed_line_total_ils)) > 0 for it in goods):
        return None
    capitalized = sum(
        (Decimal(str(f.amount or 0)) for f in invoice.fees.all() if f.capitalize_to_inventory),
        Decimal('0'))
    total = (
        sum((Decimal(str(it.landed_line_total_ils)) for it in goods), Decimal('0'))
        + capitalized + invoice_journal_commission_ils(invoice)
        + import_invoice_capitalized_tax(invoice)
    )
    return {
        item_id: share
        for item_id, (_unit, share) in goods_clearing_unit_costs(invoice, total).items()
    }


def open_goods_clearing(invoice):
    """وسيط الاستلام (GR/IR) لفاتورة مرحّلة: (الحساب، إجمالي المدين، الرصيد المفتوح).

    المفتوح = مدين الوسيط في قيد الفاتورة ناقص ما صُفِّي منه بقيود الاستلام
    (PURCHASE_GRN) ومرتجعات الفاتورة (PURCHASE_RETURN) مضافاً إليه ما أعاده
    مرتجع الإرسالية (GOODS_RETURN) فتحاً للوسيط كي يُغلقه استلامٌ بديل.
    صفر = لا شيء ينتظر الاستلام محاسبياً (فاتورة بلا وسيط، أو استُلمت/أُرجعت بالكامل).
    """
    from django.db.models import Sum
    from accounting.models import JournalLine
    from .models import GoodsReturn, PurchaseInvoice

    acc = Account.objects.filter(
        tenant=invoice.tenant, code=GR_IR_ACCOUNT_CODE,
    ).first()
    if acc is None:
        return None, Decimal('0'), Decimal('0')
    # وقيدُ تعديل التكلفة بعد «تعديل الاستحقاق» (`PURCHASE_INVOICE_LANDED_ADJ`) يزيد مدين
    # البضاعة غير المستلمة أو ينقصه — فيدخل الإجمالي بصافيه كي يُستلَم الباقي بالكلفة الجديدة.
    rows = {
        r['journal__reference_type']: r for r in JournalLine.objects.filter(
            tenant_id=invoice.tenant_id,
            account=acc,
            journal__reference_id=invoice.pk,
            journal__reference_type__in=(
                'PURCHASE_INVOICE', 'PURCHASE_GRN', 'PURCHASE_INVOICE_LANDED_ADJ'),
        ).values('journal__reference_type').annotate(d=Sum('debit'), c=Sum('credit'))
    }

    def _side(ref, key):
        return Decimal(str((rows.get(ref) or {}).get(key) or 0))

    posted_grr_ids = list(
        GoodsReturn.objects.filter(
            tenant_id=invoice.tenant_id,
            invoice_id=invoice.pk,
            status=GoodsReturn.STATUS_POSTED,
        ).values_list('id', flat=True)
    )
    grr_d = Decimal('0')
    grr_c = Decimal('0')
    if posted_grr_ids:
        grr_agg = JournalLine.objects.filter(
            tenant_id=invoice.tenant_id,
            account=acc,
            journal__reference_type='GOODS_RETURN',
            journal__reference_id__in=posted_grr_ids,
        ).aggregate(d=Sum('debit'), c=Sum('credit'))
        grr_d = Decimal(str(grr_agg['d'] or 0))
        grr_c = Decimal(str(grr_agg['c'] or 0))

    posted_pret_ids = list(
        PurchaseInvoice.objects.filter(
            tenant_id=invoice.tenant_id,
            original_invoice_id=invoice.pk,
            is_return=True,
            is_posted=True,
            return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
        ).values_list('id', flat=True)
    )
    pret_d = Decimal('0')
    pret_c = Decimal('0')
    if posted_pret_ids:
        pret_agg = JournalLine.objects.filter(
            tenant_id=invoice.tenant_id,
            account=acc,
            journal__reference_type='PURCHASE_RETURN',
            journal__reference_id__in=posted_pret_ids,
        ).aggregate(d=Sum('debit'), c=Sum('credit'))
        pret_d = Decimal(str(pret_agg['d'] or 0))
        pret_c = Decimal(str(pret_agg['c'] or 0))

    total = (
        _side('PURCHASE_INVOICE', 'd')
        + _side('PURCHASE_INVOICE_LANDED_ADJ', 'd') - _side('PURCHASE_INVOICE_LANDED_ADJ', 'c')
    ).quantize(DEC)
    open_amt = (total - _side('PURCHASE_INVOICE', 'c')
                - _side('PURCHASE_GRN', 'c') + _side('PURCHASE_GRN', 'd')
                + grr_d - grr_c + pret_d - pret_c).quantize(DEC)
    return acc, total, (open_amt if open_amt > 0 else Decimal('0'))


def purchase_item_receipt_quantities(item):
    """(المطلوب، المستلَم، الباقي) لبند فاتورة شراء — القاعدة الوحيدة في النظام.

    الباقي U = Q − C − R (المفوتر − المرتجع بالفاتورة − المستلَم الصافي)،
    **مقصوصاً عند الصفر**: استلامٌ زائد (تصحيح يدوي أو إرسالية أُعيد تطبيقها)
    لا يصنع باقياً سالباً يُطرَح من بندٍ آخر.
    """
    ordered = Decimal(str(item.quantity or 0)).quantize(QTY)
    received = Decimal(str(item.received_quantity or 0)).quantize(QTY)
    returned = Decimal(str(item.returned_quantity or 0)).quantize(QTY)
    remaining = ordered - returned - received
    return ordered, received, remaining if remaining > 0 else Decimal('0').quantize(QTY)


def purchase_invoice_receipt_summary(invoice, items=None):
    """ملخّص استلام الفاتورة: «استُلم X من Y — باقي Z» بمصدرٍ واحد.

    مرآةُ `purchase_invoice_payment_summary` على بُعد المخزن بدل بُعد المال.
    تُحتسب **بنود المنتجات المخزنية وحدها** — بند خدمة بلا منتج لا يدخل مستودعاً
    فلا يصحّ أن يُبقي الفاتورة «ناقصة الاستلام» إلى الأبد (نفس استثناء
    `GoodsReceiptViewSet.outstanding`).

    `items` اختيارية لتفادي استعلام ثانٍ حين تكون البنود محمّلة سلفاً.
    """
    rows = invoice.items.all() if items is None else items
    ordered_total = received_total = remaining_total = Decimal('0')
    lines_total = lines_remaining = 0
    for it in rows:
        if not it.product_id:
            continue
        ordered, received, remaining = purchase_item_receipt_quantities(it)
        ordered_total += ordered
        received_total += received
        remaining_total += remaining
        lines_total += 1
        if remaining > 0:
            lines_remaining += 1
    return {
        'ordered': ordered_total,
        'received': received_total,
        'remaining': remaining_total,
        'lines_total': lines_total,
        'lines_remaining': lines_remaining,
    }


def refresh_purchase_receipt_status(invoice):
    """يشتقّ `receipt_status` من الكميات المستلمة والمرتجعة (كامل حين R + C >= Q) ويحفظه."""
    from .models import PurchaseInvoice, PurchaseInvoiceItem

    product_items = list(
        PurchaseInvoiceItem.objects.filter(
            invoice_id=invoice.pk,
            invoice__tenant_id=invoice.tenant_id,
            product_id__isnull=False,
        )
    )
    fully = bool(product_items) and all(
        Decimal(str(it.received_quantity or 0)) + Decimal(str(it.returned_quantity or 0))
        >= Decimal(str(it.quantity or 0))
        for it in product_items
    )
    any_received = any(Decimal(str(it.received_quantity or 0)) > 0 for it in product_items)
    invoice.receipt_status = (
        PurchaseInvoice.RECEIPT_FULL if fully
        else PurchaseInvoice.RECEIPT_PARTIAL if any_received
        else PurchaseInvoice.RECEIPT_NOT
    )
    invoice.save(update_fields=['receipt_status'])
    return invoice.receipt_status


def legacy_shipment_deal_notes_q(ref_number):
    """مطابقة صفقة في ملاحظة حركة `SHIPMENT` القديمة — بصيغتيها.

    `receive_shipment_stock` كتب «شحنة X | صفقة REF | تكلفة: ...»، و`backfill_stock`
    كتب «[backfill] شحنة X | صفقة REF» بلا فاصل ختامي. حدّ الصفقة إمّا « |» بعدها
    أو نهاية النصّ — فلا يطابق D-1 صفقةَ D-10 في أيٍّ من الصيغتين.
    """
    from django.db.models import Q

    token = f"| صفقة {ref_number}"
    return (
        Q(notes__contains=f"{token} |")
        | Q(notes__endswith=token)
        | Q(notes__endswith=f"{token} ")
    )


def import_shipment_legacy_stock_by_product(invoice):
    """ما دخل المخزن لكل منتج من حركات `SHIPMENT` القديمة لصفقة هذه الفاتورة.

    `None` = لا حركات أصلاً (الحالة الغالبة). مفصولةٌ عن الكتابة كي تقرأها
    أداةُ الكشف (`audit_import_double_receipt`) تشغيلاً تجريبياً بلا أثر.
    """
    from inventory.models import StockMovement

    if not invoice.shipment_id or getattr(invoice, 'is_return', False):
        return None
    moves = StockMovement.objects.filter(
        tenant_id=invoice.tenant_id, reference_type='SHIPMENT',
        reference_id=invoice.shipment_id, movement_type='IN',
    )
    if invoice.deal_id:
        moves = moves.filter(legacy_shipment_deal_notes_q(invoice.deal.ref_number))
    by_product: dict[int, Decimal] = {}
    for pid, qty in moves.values_list('product_id', 'quantity'):
        by_product[pid] = by_product.get(pid, Decimal('0')) + Decimal(str(qty or 0))
    return by_product or None


def import_receipt_quantities_from_shipment_stock(invoice):
    """كم يُعَدّ مستلَماً لكل بند من حركات الشحنة القديمة — حساباً بلا كتابة.

    القسمة نفسها التي يكتبها `sync_import_receipt_from_shipment_stock`: توزيعٌ
    على بنود المنتج الواحد بالترتيب، مسقوفاً بكمية كلٍّ منها. `None` = لا
    حركات `SHIPMENT` لهذه الفاتورة.
    """
    by_product = import_shipment_legacy_stock_by_product(invoice)
    if by_product is None:
        return None
    planned: dict[int, Decimal] = {}
    for it in invoice.items.filter(product_id__isnull=False).order_by('id'):
        available = by_product.get(it.product_id, Decimal('0'))
        if available <= 0:
            continue
        take = min(available, Decimal(str(it.quantity or 0)))
        by_product[it.product_id] = available - take
        planned[it.pk] = take
    return planned


def sync_import_receipt_from_shipment_stock(invoice):
    """الفاتورة الدولية التي دخلت بضاعتها من الشحنة (المسار القديم) تُعرَف مستلَمة.

    قبل أن تُستلَم الدولية من فاتورتها كانت إشارة «Cleared» تُدخل البضاعة بحركات
    `SHIPMENT` لا تلمس الفاتورة، فتبقى «غير مستلمة» وبضاعتها في المخزن — ويَعرض
    عليها الاستلامُ الجديد إدخالها ثانيةً. هنا تُحسب تلك الحركات للبنود
    (`import_receipt_quantities_from_shipment_stock`)، ولا تنقص الكميةُ عمّا
    استُلم بمسارٍ آخر. idempotent. يُستدعى عند الإنشاء من التخليص، وبعد إلغاء
    الترحيل، وبعد إعادة احتساب التكلفة الواصلة، وفي هجرة البيانات.
    """
    planned = import_receipt_quantities_from_shipment_stock(invoice)
    if planned is None:
        return None

    for it in invoice.items.filter(pk__in=planned.keys()):
        take = planned[it.pk]
        if take > Decimal(str(it.received_quantity or 0)):
            it.received_quantity = take
            it.save(update_fields=['received_quantity'])
    status_ = refresh_purchase_receipt_status(invoice)
    logger.info(
        "import invoice %s receipt synced from shipment %s stock: %s",
        invoice.pk, invoice.shipment_id, status_,
    )
    return status_


def next_goods_receipt_number(tenant_id, branch=None) -> str:
    """رقم إرسالية الشراء التالي — عبر دفاتر الترقيم المركزية (GRN-0001)."""
    from accounting.services import next_document_number

    seq = next_document_number(
        tenant_id, 'goods_receipt', branch_id=branch.id if branch else None,
    )
    return f"GRN-{seq:04d}"


def next_goods_return_number(tenant_id, branch=None) -> str:
    """رقم مرتجع الإرسالية التالي — عبر دفاتر الترقيم المركزية (GRR-0001)."""
    from accounting.services import next_document_number

    seq = next_document_number(
        tenant_id, 'goods_return', branch_id=branch.id if branch else None,
    )
    return f"GRR-{seq:04d}"


def create_goods_receipt_document(
    tenant, *, lines, invoice=None, partner=None, branch=None, user=None,
    receipt_date=None, notes='', supplier_ref='', auto_created=False, journal=None,
    receipt=None, allow_empty=False,
):
    """يوثّق حدث الاستلام كمستند «إرسالية شراء» ببنوده.

    lines: [{'item': PurchaseInvoiceItem|None, 'product_id': int, 'quantity': Decimal,
             'warehouse': Warehouse|None, 'unit_price': Decimal, 'movement': StockMovement|None,
             'replacement_quantity': Decimal (اختياري — الجزء البديل لمرتجع إرسالية),
             'replacement_value': Decimal (اختياري — ما دائن به ذلك الجزء 2110 فعلاً)}]

    مصدر واحد يستدعيه: الاستلام اليدوي، والاستلام التلقائي مع الترحيل، وسند
    الاستلام المستقل — فلا يوجد استلام بلا مستند يوثّقه. `receipt` مُمرَّراً =
    إعادة بناء بنود إرسالية قائمة (تعديل) بنفس رقمها.
    """
    import datetime
    from .models import GoodsReceipt, GoodsReceiptLine

    if not lines and not allow_empty:
        return None
    tenant_id = getattr(tenant, 'TenantID', tenant)
    default_date = (invoice.invoice_date if invoice else None) or timezone.localdate()
    if receipt is None:
        receipt = GoodsReceipt.objects.create(
            tenant=tenant,
            branch=branch,
            receipt_number=next_goods_receipt_number(tenant_id, branch),
            invoice=invoice,
            partner=partner or (invoice.partner if invoice else None),
            supplier_ref=(supplier_ref or '')[:100],
            receipt_date=receipt_date or default_date,
            notes=(notes or '')[:500],
            auto_created=auto_created,
            journal=journal,
            created_by=user if (user and not getattr(user, 'is_anonymous', False)) else None,
        )
    else:
        receipt.lines.all().delete()
        receipt.receipt_date = receipt_date or receipt.receipt_date
        receipt.notes = (notes or '')[:500]
        receipt.supplier_ref = (supplier_ref or '')[:100]
        receipt.partner = partner or (invoice.partner if invoice else receipt.partner)
        receipt.journal = journal
        receipt.save(update_fields=[
            'receipt_date', 'notes', 'supplier_ref', 'partner', 'journal', 'updated_at',
        ])
    for row in lines:
        if not row.get('product_id'):
            continue
        GoodsReceiptLine.objects.create(
            tenant=receipt.tenant,
            receipt=receipt,
            item=row.get('item'),
            product_id=row['product_id'],
            warehouse=row.get('warehouse'),
            quantity=row['quantity'],
            unit_price=row.get('unit_price') or Decimal('0'),
            replacement_quantity=row.get('replacement_quantity') or Decimal('0'),
            replacement_value=row.get('replacement_value') or Decimal('0'),
            movement=row.get('movement'),
        )
    return receipt


def receive_purchase_invoice(invoice, *, lines, branch=None, user=None, movement_date=None,
                             receipt_date=None, notes='', supplier_ref='',
                             existing_receipt=None, reactivate_returned_serials: bool = False):
    """استلام بضاعة فاتورة شراء إلى المخزن (انعكاس على المستودع + قيد).

    المحلية والدولية سواء. الدولية تُستلَم **بعد ترحيلها** وحده: تكلفتها
    المستوردة (شحن + تخليص + نقل) لا تثبت إلا بالترحيل، فتكلفتها من توزيع مدين
    الوسيط كالمحلية تماماً. دولية مرحّلة قبل هذا المسار (مدين المخزون مباشرةً،
    بلا وسيط) تُستلَم بتكلفة الوحدة المستوردة **بلا قيد** — قيمتها في المخزون سلفاً.

    lines: قائمة [{'item_id': int, 'quantity': Decimal, 'warehouse_id': int}].
    لكل بند ذي منتج مخزون: تُنشأ حركة IN (متوسط مرجح) موسومة بالفرع والمستودع،
    ويُحدَّث received_quantity. ثم يُرحَّل قيد استلام للقيمة المستلمة في هذا النداء:

    - فاتورة **مرحّلة** (الاستلام مؤجَّل عن الترحيل): مدين المخزون / دائن وسيط
      الاستلام (GR/IR) — ذمم المورد دُوئنت في قيد الفاتورة، فتكرارها هنا يُضاعف
      دينه. التكلفة من توزيع مدين الوسيط نفسه فيُصفَّر تماماً عند اكتمال الاستلام.
    - فاتورة **غير مرحّلة** (المسار القديم): مدين مخزون + ضريبة مدخلات / دائن
      ذمم المورد، ويُعدّ الاستلام ترحيلاً للفاتورة.

    العملية ذرّية. إعادة الإرسال مرفوضة ضمنياً: لا يمكن استلام أكثر من المطلوب،
    فإن استُلمت الكميات كلها يرفض النداء التالي «لا يوجد ما يُستلَم».
    """
    import datetime
    import logging
    from inventory.models import Product, Warehouse
    from inventory.serials import apply_purchase_serials
    from inventory.services import record_stock_movement
    from accounting.services import post_journal
    from .models import (
        GoodsReceipt, GoodsReceiptLine, GoodsReturn, GoodsReturnLine, PurchaseInvoice,
        PurchaseInvoiceItem,
    )

    logger = logging.getLogger(__name__)

    if invoice.is_return:
        raise ValidationError(
            "لا يُستلَم مستند مرتجع — المرتجع يُخرج البضاعة من المخزن، لا يُدخلها."
        )

    is_import = bool(invoice.deal_id or invoice.shipment_id or invoice.clearance_id)
    if is_import and not invoice.is_posted:
        raise ValidationError(
            "رحّل الفاتورة المستوردة أولاً — تكلفتها المستوردة (الشحن والتخليص) "
            "تثبت بالترحيل، ثم تُستلَم بضاعتها."
        )

    if not lines:
        raise ValidationError("حدّد البنود والكميات المراد استلامها.")

    if movement_date is None:
        movement_date = invoice.invoice_date or timezone.localdate()

    inv_net = Decimal('0')   # صافي قيمة المخزون المستلمة (بالعملة الأساس)
    inv_vat = Decimal('0')   # ضريبة المدخلات على المستلَم (المسار غير المرحّل فقط)
    rep_total = Decimal('0')  # الجزء الذي يصفّي 2110 بديلاً لمرتجع إرسالية (وضع المرتجع وحده)
    movements = []

    with transaction.atomic():
        # أقفال §10.1.3 بالترتيب الثابت: الفاتورة ← بنودها بالـid ← الإرسالية القائمة
        invoice = PurchaseInvoice.objects.select_for_update().select_related('partner', 'tenant').get(pk=invoice.pk)
        items_by_id = {
            it.id: it
            for it in PurchaseInvoiceItem.objects.select_for_update()
            .select_related('product')
            .filter(invoice=invoice)
            .order_by('id')
        }
        if existing_receipt is not None:
            existing_receipt = GoodsReceipt.objects.select_for_update().filter(pk=existing_receipt.pk).first()

        # المسار القديم: استلامُ فاتورةٍ غير مرحّلة **هو** ترحيلها (قيدٌ + إثباتٌ لذمم
        # المورد) — فيخضع لحارس «غير نشط» كترحيلها. أمّا استلامُ فاتورةٍ مرحّلة أصلاً
        # فتسوية بضاعةٍ لا مستند جديد، ويبقى مسموحاً لمورّدٍ أو صنفٍ موقوف.
        if not invoice.is_posted and not invoice.is_return:
            assert_active_for_posting(
                partner=invoice.partner,
                products=[it.product for it in items_by_id.values()],
                document_label='الفاتورة',
            )

        base_factor = Decimal(str(invoice.exchange_rate or 1))

        # الفاتورة المرحّلة: التكلفة من توزيع مدين وسيط الاستلام (كي يتطابق المخزون
        # الفعلي مع الدفتر ويُصفَّر الوسيط)، وقيدها يدائن الوسيط لا ذمم المورد.
        gr_ir_account, gr_ir_total, gr_ir_open = (
            open_goods_clearing(invoice) if invoice.is_posted else (None, Decimal('0'), Decimal('0'))
        )
        use_clearing = bool(invoice.is_posted and gr_ir_account and gr_ir_open > 0)
        grr_only_clearing = bool(use_clearing and gr_ir_total <= 0)
        clearing_costs: dict[int, tuple[Decimal, Decimal]] = {}
        # وضع «المرتجع وحده» (فاتورة مرحّلة بلا مدين 2110 في قيدها): الرصيد المفتوح مصدره
        # مرتجعات الإرسالية المرحّلة، فيُقسَم كل استلام **بالبند** بين الجزء البديل
        # (يصفّي 2110 بالمتوسط المرجّح لتكلفة مرتجعات البند) وما عداه (المسار العادي: مدين
        # مخزون/ضريبة، دائن ذمم المورد). المتتبَّع: `GoodsReceiptLine.replacement_quantity`.
        grr_qty: dict[int, Decimal] = {}          # كمية مرتجعات الإرسالية المرحّلة لكل بند
        grr_debit: dict[int, Decimal] = {}        # مدين 2110 لمرتجعاتها (D_i) بتقريب القيد
        outstanding_left: dict[int, Decimal] = {}  # البديل المعلّق لكل بند = مرتجَع − بديلٌ سبق
        prev_credit: dict[int, Decimal] = {}      # ما دُوئن من 2110 ببدائل سابقة (Σ `replacement_value` المخزَّن)
        if use_clearing:
            if grr_only_clearing:
                num_by_item: dict[int, Decimal] = {}
                for row in GoodsReturnLine.objects.filter(
                    tenant_id=invoice.tenant_id,
                    goods_return__invoice_id=invoice.pk,
                    goods_return__status=GoodsReturn.STATUS_POSTED,
                    item_id__isnull=False,
                ).values('item_id', 'quantity', 'clearing_unit_cost'):
                    iid = row['item_id']
                    q = Decimal(str(row['quantity'] or 0))
                    c = Decimal(str(row['clearing_unit_cost'] or 0))
                    if q > 0:
                        num_by_item[iid] = num_by_item.get(iid, Decimal('0')) + (q * c)
                        grr_qty[iid] = grr_qty.get(iid, Decimal('0')) + q
                        grr_debit[iid] = grr_debit.get(iid, Decimal('0')) + (q * c).quantize(
                            DEC, rounding=ROUND_HALF_UP)
                for iid, q_sum in grr_qty.items():
                    if q_sum > 0:
                        clearing_costs[iid] = (num_by_item[iid] / q_sum, Decimal('0'))
                prev_rep_qty: dict[int, Decimal] = {}
                prev_rep_rows = GoodsReceiptLine.objects.filter(
                    tenant_id=invoice.tenant_id,
                    receipt__invoice_id=invoice.pk,
                    item_id__isnull=False,
                    replacement_quantity__gt=0,
                )
                if existing_receipt is not None:
                    prev_rep_rows = prev_rep_rows.exclude(receipt_id=existing_receipt.pk)
                for row in prev_rep_rows.values('item_id', 'replacement_quantity', 'replacement_value'):
                    iid = row['item_id']
                    rq = Decimal(str(row['replacement_quantity'] or 0))
                    prev_rep_qty[iid] = prev_rep_qty.get(iid, Decimal('0')) + rq
                    # المبلغ الذي دائن به السطر فعلاً لا إعادة حسابه بالمتوسط الحالي: المتوسط
                    # يتغيّر بمرتجعٍ جديد، وتسوية الكسور السابقة لا تُستعاد من الكمية.
                    prev_credit[iid] = prev_credit.get(iid, Decimal('0')) + Decimal(
                        str(row['replacement_value'] or 0))
                for iid, q_sum in grr_qty.items():
                    outstanding_left[iid] = max(q_sum - prev_rep_qty.get(iid, Decimal('0')), Decimal('0'))
            else:
                clearing_costs = goods_clearing_unit_costs(invoice, gr_ir_total)

        # مرحلة أولى: تحقّق واحسب — كي تُعرف الكميات كلها قبل الترحيل، فيُصفَّى
        # الوسيط بالضبط عند الاستلام الأخير بلا كسور تقريب متروكة.
        planned = []
        requested_by_item: dict[int, Decimal] = {}
        for raw in lines:
            item_id = raw.get('item_id')
            item = items_by_id.get(int(item_id)) if item_id is not None else None
            if not item:
                raise ValidationError(f"البند {item_id} لا ينتمي لهذه الفاتورة.")
            if not item.product_id:
                raise ValidationError(
                    f"البند «{item.name}» بلا منتج مخزون مربوط — لا يمكن استلامه."
                )

            try:
                qty = Decimal(str(raw.get('quantity', 0)))
            except Exception:
                raise ValidationError(f"كمية غير صالحة للبند «{item.name}».")
            if qty <= 0:
                continue

            requested_by_item[item.id] = requested_by_item.get(item.id, Decimal('0')) + qty
            ordered, _already, remaining = purchase_item_receipt_quantities(item)
            if requested_by_item[item.id] > remaining:
                raise ValidationError(
                    f"البند «{item.name}»: الكمية المطلوب استلامها ({requested_by_item[item.id]}) "
                    f"تتجاوز المتبقي ({remaining})."
                )

            wh = Warehouse.objects.filter(
                pk=raw.get('warehouse_id'), tenant=invoice.tenant
            ).first()
            if not wh:
                raise ValidationError(f"المستودع المحدد للبند «{item.name}» غير موجود.")

            rep = Decimal('0')
            rep_value = Decimal('0')
            rest_net = Decimal('0')
            if use_clearing and not grr_only_clearing:
                unit_cost = clearing_costs.get(item.id, (Decimal('0'), Decimal('0')))[0]
                line_vat = Decimal('0')
                line_net = (qty * unit_cost).quantize(DEC)
                journal_net = line_net
            else:
                if is_import:
                    # دولية مرحّلة على المخزون مباشرةً (قبل الوسيط): القيمة في الدفتر
                    # سلفاً، فالحركة بالتكلفة المستوردة ولا قيد (انظر أدناه).
                    normal_unit_cost = Decimal(str(item.landed_unit_price_ils or 0))
                    vat_pct = Decimal('0')
                else:
                    unit_price = Decimal(str(item.unit_price or 0))
                    if unit_price <= 0:
                        # احتياطي: اشتقاق تكلفة الوحدة من إجمالي السطر إن كان سعر الوحدة صفراً
                        total_price = Decimal(str(item.total_price or 0))
                        if total_price > 0 and ordered > 0:
                            unit_price = total_price / ordered
                    normal_unit_cost = (unit_price * base_factor)
                    vat_pct = (
                        Decimal(str(item.vat_percent or 0)) if item.is_taxable else Decimal('0')
                    )
                if grr_only_clearing:
                    # الجزء البديل لمرتجع إرسالية مرحّل لهذا البند يصفّي 2110 بمتوسط تكلفة
                    # مرتجعاته؛ وما زاد عليه (وحدات لم تصل أصلاً) يمرّ المسار العادي.
                    rep = min(qty, max(outstanding_left.get(item.id, Decimal('0')), Decimal('0')))
                    if rep > 0:
                        outstanding_left[item.id] -= rep
                        rep_value = (rep * clearing_costs[item.id][0]).quantize(
                            DEC, rounding=ROUND_HALF_UP)
                rest_net = ((qty - rep) * normal_unit_cost).quantize(DEC)
                line_vat = (rest_net * vat_pct / Decimal('100')).quantize(DEC)
                line_net = rep_value + rest_net
                # الدولية بلا وسيط: قيمة بقية الكمية في الدفتر سلفاً فلا تدخل القيد
                journal_net = rep_value + (Decimal('0') if is_import else rest_net)
                if rep > 0:
                    unit_cost = line_net / qty
                else:
                    unit_cost = normal_unit_cost
                    line_net = (qty * unit_cost).quantize(DEC)
                    journal_net = Decimal('0') if is_import else line_net
            planned.append({
                'item': item, 'qty': qty, 'warehouse': wh,
                'unit_cost': unit_cost,
                'line_net': line_net,
                'journal_net': journal_net,
                'line_vat': line_vat,
                'rep': rep, 'rep_value': rep_value, 'rest_net': rest_net,
            })

        if not planned:
            raise ValidationError("لا يوجد ما يُستلَم — تحقق من الكميات.")

        # هل تكتمل الفاتورة بهذا الاستلام؟ عندها يُصفَّى الوسيط بالكامل — يُحمَّل
        # الفارق (كسور التوزيع) على آخر بند فيتطابق الدفتر مع قيمة المخزون.
        planned_qty = {}
        for p in planned:
            planned_qty[p['item'].id] = planned_qty.get(p['item'].id, Decimal('0')) + p['qty']
        completes_invoice = all(
            Decimal(str(it.received_quantity or 0))
            + Decimal(str(it.returned_quantity or 0))
            + planned_qty.get(it.id, Decimal('0'))
            >= Decimal(str(it.quantity or 0))
            for it in items_by_id.values() if it.product_id
        )

        def _set_rep_value(p, new_value):
            """يغيّر قيمة الجزء البديل وحده (دائن 2110) ويعيد اشتقاق قيمة السطر وتكلفة وحدته؛
            لا يمسّ تكلفة الوحدات العادية (`rest_net`)."""
            p['rep_value'] = new_value
            p['line_net'] = new_value + p['rest_net']
            p['journal_net'] = new_value + (Decimal('0') if is_import else p['rest_net'])
            p['unit_cost'] = p['line_net'] / p['qty']

        if use_clearing and grr_only_clearing:
            # عند اكتمال بديل بندٍ يُصفَّر ما بقي من مدين مرتجعاته (كسور التقريب) على
            # جزئه البديل وحده: المطلوب = D_i − ما دُوئن سابقاً (Σ `replacement_value`)
            # − بقية أسطره البديلة في هذه الإرسالية، بشرط ألّا تقلب القيمة سالبة. لا
            # شبكة أمان على الفاتورة كلها: رصيد 2110 المفتوح هنا = Σ (D_i − دائن بدائل
            # البند) بالضبط، فإغلاق كل بندٍ بنفسه يُصفّيه، وأي فارقٍ باقٍ لن يُحمَّل على
            # سطر بندٍ آخر.
            for iid, left in outstanding_left.items():
                if left > 0:
                    continue
                item_reps = [p for p in planned if p['item'].id == iid and p['rep'] > 0]
                if not item_reps:
                    continue
                diff = (grr_debit.get(iid, Decimal('0')) - prev_credit.get(iid, Decimal('0'))
                        - sum((p['rep_value'] for p in item_reps), Decimal('0')))
                last = item_reps[-1]
                if diff:
                    if last['rep_value'] + diff >= 0:
                        _set_rep_value(last, (last['rep_value'] + diff).quantize(
                            DEC, rounding=ROUND_HALF_UP))
                    else:
                        logger.warning(
                            'grr_only true-up skipped: invoice=%s/%s item=%s diff=%s',
                            invoice.id, invoice.invoice_number, iid, diff,
                        )
        elif use_clearing and completes_invoice:
            residual = gr_ir_open - sum((p['line_net'] for p in planned), Decimal('0'))
            # يُحمَّل على آخر بند له قيمة موجبة، وبشرط ألّا يقلبها سالبة: بقاء
            # كسر في الوسيط أهون من مدين مخزون سالب.
            target = next(
                (p for p in reversed(planned)
                 if p['qty'] > 0 and p['item'].id in clearing_costs), None,
            )
            if residual and target is not None and target['line_net'] + residual >= 0:
                target['line_net'] = (target['line_net'] + residual).quantize(DEC)
                target['journal_net'] = target['line_net']
                target['unit_cost'] = target['line_net'] / target['qty']

        prod_ids = sorted({p['item'].product_id for p in planned if p['item'].product_id})
        if prod_ids:
            list(
                Product.objects.select_for_update()
                .filter(tenant_id=invoice.tenant_id, pk__in=prod_ids)
                .order_by('pk')
            )

        for p in planned:
            item, qty, wh = p['item'], p['qty'], p['warehouse']
            p['movement'] = mv = record_stock_movement(
                product=item.product,
                movement_type='IN',
                quantity=qty,
                unit_cost=p['unit_cost'],
                reference_type='PURCHASE_INVOICE',
                reference_id=invoice.id,
                partner=invoice.partner,
                movement_date=movement_date,
                notes=f"استلام فاتورة {invoice.invoice_number} | مستودع {wh.name}",
                tenant=invoice.tenant,
                branch=branch,
                warehouse=wh,
            )
            movements.append(mv)

            item.received_quantity = Decimal(str(item.received_quantity or 0)) + qty
            item.warehouse = wh.name
            item.save(update_fields=['received_quantity', 'warehouse'])

            inv_net += p['journal_net']
            inv_vat += p['line_vat']
            rep_total += p['rep_value']

        # ── ترحيل قيد الاستلام للقيمة المستلمة في هذا النداء ──
        # استلام بقيمة صفرية (فاتورة كمية فقط بلا أسعار) مشروع: ينعكس على المخزن
        # دون قيد محاسبي (لا قيد فارغ يُرفض من post_journal).
        gross = (inv_net + inv_vat).quantize(DEC)
        journal = None
        # الدولية بلا وسيط مفتوح دَيَّنت المخزون عند ترحيلها — قيدٌ هنا يضاعف
        # المخزون وذمم المورّد معاً.
        if gross > 0 and not (is_import and not use_clearing):
            inventory_account = _resolve_inventory_account(invoice.tenant)
            if use_clearing and not grr_only_clearing:
                # قيد استلام مستقل: مدين المخزون / دائن الوسيط. لا شريك على أيّ
                # منهما — ليسا حسابين رقابيين، ووسمهما بالمورد يلوّث كشف حسابه.
                lines_payload = [
                    {'account': inventory_account.id, 'debit': inv_net,
                     'credit': Decimal('0'), 'partner': None,
                     'description': f"مخزون مستلَم — {invoice.invoice_number}"[:500]},
                    {'account': gr_ir_account.id, 'debit': Decimal('0'),
                     'credit': inv_net, 'partner': None,
                     'description': f"تصفية وسيط الاستلام — {invoice.invoice_number}"[:500]},
                ]
                reference_type = 'PURCHASE_GRN'
            else:
                # Feature 2: قيد الاستلام يدين المخزون/الضريبة ويدائن ذمم المورد بالكامل
                # فقط — لا يُسوّي النقدية. الدفع للمورد يُسجَّل كوصل دفع مستقل
                # (SupplierPayment، Dr ذمم المورد / Cr صندوق) بعد الاستلام.
                # توجيه الـsubledger (مرآة post_to_accounting): سطر الذمم وحده يَحمل
                # المورد — مدين المخزون/الضريبة الموسوم به يُلغي دائنه فيظهر رصيده صفراً.
                ap_account = _resolve_ap_account(invoice.partner)
                lines_payload = [
                    {'account': inventory_account.id, 'debit': inv_net, 'credit': Decimal('0'),
                     'partner': None},
                ]
                if inv_vat > 0:
                    vat_acc = _resolve_vat_input_account(invoice.tenant)
                    lines_payload.append({
                        'account': vat_acc.id, 'debit': inv_vat, 'credit': Decimal('0'),
                        'partner': None,
                    })

                # وضع المرتجع وحده: الجزء البديل لمرتجع إرسالية يدائن 2110 (لا شريك عليه)
                # والباقي ذمم المورد. بلا جزء بديل يبقى القيد القديم كما هو.
                ap_credit = gross - rep_total
                if rep_total > 0:
                    lines_payload.append({
                        'account': gr_ir_account.id, 'debit': Decimal('0'),
                        'credit': rep_total, 'partner': None,
                        'description': f"تصفية وسيط الاستلام — {invoice.invoice_number}"[:500],
                    })
                # دائن ذمم المورد بكامل القيمة المستلمة غير البديلة
                if ap_credit > 0:
                    lines_payload.append({
                        'account': ap_account.id, 'debit': Decimal('0'), 'credit': ap_credit,
                        'partner': invoice.partner_id,
                    })
                reference_type = 'PURCHASE_INVOICE' if ap_credit > 0 else 'PURCHASE_GRN'

            journal = post_journal(
                tenant_id=invoice.tenant_id,
                transaction_date=movement_date,
                reference_type=reference_type,
                reference_id=invoice.id,
                description=f"استلام بضاعة فاتورة {invoice.invoice_number} | {invoice.partner.name}"[:500],
                lines_data=lines_payload,
                branch_id=branch.id if branch else None,
                user=user if user and not getattr(user, 'is_anonymous', False) else None,
                idempotent=False,
            )

        # ── تحديث حالة الاستلام للفاتورة ──
        refresh_purchase_receipt_status(invoice)
        if journal is not None and not invoice.is_posted:
            invoice.is_posted = True
            invoice.journal = journal
            invoice.save(update_fields=['is_posted', 'journal'])
            if journal.reference_type == 'PURCHASE_INVOICE':
                from logistics.purchase_return_basis import store_posted_basis
                store_posted_basis(invoice)

        # مستند الإرسالية يوثّق ما استُلم في هذا النداء (بنوده وكمياته ومستودعاته).
        receipt = create_goods_receipt_document(
            invoice.tenant,
            invoice=invoice,
            lines=[{
                'item': p['item'],
                'product_id': p['item'].product_id,
                'quantity': p['qty'],
                'warehouse': p['warehouse'],
                'unit_price': p['unit_cost'],
                'replacement_quantity': p['rep'],
                'replacement_value': p['rep_value'],
                'movement': p.get('movement'),
            } for p in planned],
            branch=branch, user=user, receipt_date=receipt_date or movement_date,
            notes=notes, supplier_ref=supplier_ref, journal=journal,
            receipt=existing_receipt,
        )

        # الوحدات المُرقَّمة تدخل المخزن مع بضاعتها — لا قبل ذلك: بندٌ يحمل أرقاماً
        # ولم يُستلَم بعد ليس مخزوناً. مُطفأ ما لم تطلبه الشركة من إعدادات الشراء.
        # بعد إنشاء الإرسالية كي تحمل كل وحدة سطرها (`received_by_receipt_line`)،
        # فيحرّر إلغاؤها وحداتها هي بالضبط. الخطأ هنا يُرجع الذرّية كلها.
        line_by_mv = {ln.movement_id: ln for ln in receipt.lines.all()} if receipt else {}
        apply_purchase_serials(
            tenant=invoice.tenant,
            rows=[
                (p['item'], p['qty'], p['warehouse'],
                 line_by_mv.get(getattr(p.get('movement'), 'pk', None)))
                for p in planned
            ],
            reactivate_returned=reactivate_returned_serials,
        )

    logger.info(
        "Purchase invoice #%s received: %d movement(s), receipt_status=%s, journal=%s, receipt=%s",
        invoice.id, len(movements), invoice.receipt_status,
        journal.id if journal else None, receipt.receipt_number if receipt else None,
    )
    return {
        'movements': movements, 'journal': journal,
        'receipt_status': invoice.receipt_status, 'receipt': receipt,
    }


def create_standalone_goods_receipt(
    tenant, *, partner, lines, branch=None, user=None, receipt_date=None,
    notes='', supplier_ref='', receipt=None,
):
    """سند استلام مستقل — بضاعة وصلت قبل فاتورتها (GR/IR الكلاسيكي).

    lines: [{'product_id': int, 'quantity': Decimal, 'unit_price': Decimal,
             'warehouse_id': int}]

    القيد: مدين المخزون / دائن «بضاعة مُستلَمة لم تُفوتَر» (2110) — فحين تصل
    الفاتورة لاحقاً يُدين قيدُها الوسيطَ نفسه فيُصفَّر. بلا أسعار (استلام كمية
    فقط) ينعكس على المخزن دون قيد، كاستلام الفاتورة صفرية القيمة.
    """
    import datetime
    from inventory.models import Warehouse
    from inventory.services import record_stock_movement
    from accounting.services import post_journal
    from inventory.models import Product

    if not lines:
        raise ValidationError('حدّد المنتجات والكميات المستلمة.')
    if partner is None:
        raise ValidationError('حدّد المورد لسند الاستلام المستقل.')

    movement_date = receipt_date or timezone.localdate()
    tenant_id = getattr(tenant, 'TenantID', tenant)
    products = {
        p.id: p for p in Product.objects.filter(
            tenant_id=tenant_id,
            pk__in=[row.get('product_id') for row in lines if row.get('product_id')],
        )
    }

    from inventory.services import product_display_name

    planned = []
    total_value = Decimal('0')
    for raw in lines:
        product = products.get(int(raw.get('product_id') or 0))
        if product is None:
            raise ValidationError(f"المنتج {raw.get('product_id')} غير موجود في هذه الشركة.")
        name = product_display_name(product)
        try:
            qty = Decimal(str(raw.get('quantity', 0)))
        except Exception:
            raise ValidationError(f"كمية غير صالحة للمنتج «{name}».")
        if qty <= 0:
            continue
        try:
            unit_cost = Decimal(str(raw.get('unit_price', 0) or 0))
        except Exception:
            unit_cost = Decimal('0')
        wh = Warehouse.objects.filter(
            pk=raw.get('warehouse_id'), tenant_id=tenant_id,
        ).first()
        if not wh:
            raise ValidationError(f"المستودع المحدد للمنتج «{name}» غير موجود.")
        planned.append({
            'product': product, 'qty': qty, 'warehouse': wh, 'unit_cost': unit_cost,
        })
        total_value += (qty * unit_cost).quantize(DEC)

    if not planned:
        raise ValidationError('لا يوجد ما يُستلَم — تحقق من الكميات.')

    # السند المستقل لا يحمل أرقاماً تسلسلية: تحت «إجباري» يُرفض بدل أن يُدخل
    # مخزوناً غير متتبَّع يرفض البيعُ بيعه لاحقاً.
    from inventory.serials import assert_receipt_without_serials_allowed
    assert_receipt_without_serials_allowed(tenant_id, [p['product'] for p in planned])

    with transaction.atomic():
        journal = None
        doc = receipt
        if doc is None:
            # الرأس أولاً كي تحمل حركات المخزون مرجعه، ثم تُملأ بنوده بعد الحركات.
            doc = create_goods_receipt_document(
                tenant, invoice=None, partner=partner, lines=[], branch=branch,
                user=user, receipt_date=movement_date, notes=notes,
                supplier_ref=supplier_ref, allow_empty=True,
            )
        for p in planned:
            p['movement'] = record_stock_movement(
                product=p['product'],
                movement_type='IN',
                quantity=p['qty'],
                unit_cost=p['unit_cost'],
                reference_type='GOODS_RECEIPT',
                reference_id=(doc.id if doc else 0),
                partner=partner,
                movement_date=movement_date,
                notes=f"سند استلام | مستودع {p['warehouse'].name}",
                tenant=tenant,
                branch=branch,
                warehouse=p['warehouse'],
            )

        if total_value > 0:
            inventory_account = _resolve_inventory_account(tenant)
            gr_ir_account = _resolve_gr_ir_account(tenant)
            journal = post_journal(
                tenant_id=tenant_id,
                transaction_date=movement_date,
                reference_type='GOODS_RECEIPT',
                reference_id=doc.id,
                description=f"سند استلام {doc.receipt_number} | {partner.name}"[:500],
                lines_data=[
                    {'account': inventory_account.id, 'debit': total_value,
                     'credit': Decimal('0'), 'partner': None,
                     'description': f"مخزون مستلَم — {doc.receipt_number}"[:500]},
                    {'account': gr_ir_account.id, 'debit': Decimal('0'),
                     'credit': total_value, 'partner': None,
                     'description': f"بضاعة مستلَمة لم تُفوتَر — {doc.receipt_number}"[:500]},
                ],
                branch_id=branch.id if branch else None,
                user=user if user and not getattr(user, 'is_anonymous', False) else None,
                idempotent=False,
            )

        create_goods_receipt_document(
            tenant, invoice=None, partner=partner,
            lines=[{
                'item': None,
                'product_id': p['product'].id,
                'quantity': p['qty'],
                'warehouse': p['warehouse'],
                'unit_price': p['unit_cost'],
                'movement': p['movement'],
            } for p in planned],
            branch=branch, user=user, receipt_date=movement_date, notes=notes,
            supplier_ref=supplier_ref, journal=journal, receipt=doc,
        )

    logger.info(
        'Standalone goods receipt %s: %d line(s), value=%s, journal=%s',
        doc.receipt_number, len(planned), total_value, journal.id if journal else None,
    )
    return {'receipt': doc, 'journal': journal, 'movements': [p['movement'] for p in planned]}


def detach_void_goods_returns(receipt_ids, *, tenant_id: int) -> list[int]:
    """يفكّ ربط مرتجعات الإرسالية الملغاة بالإرساليات قبل حذفها دون مساس بسجلّها التاريخي."""
    from django.db.models import Q
    from .models import GoodsReturn, GoodsReturnLine

    clean_ids = sorted({int(rid) for rid in receipt_ids if rid is not None})
    if not clean_ids:
        return []

    void_ids = list(
        GoodsReturn.objects.filter(tenant_id=tenant_id, status=GoodsReturn.STATUS_VOID)
        .filter(
            Q(receipt_id__in=clean_ids) | Q(lines__receipt_line__receipt_id__in=clean_ids)
        )
        .distinct()
        .values_list('id', flat=True)
    )
    if void_ids:
        GoodsReturnLine.objects.filter(
            tenant_id=tenant_id,
            goods_return_id__in=void_ids,
            receipt_line__receipt_id__in=clean_ids,
        ).update(receipt_line=None)
        GoodsReturn.objects.filter(
            tenant_id=tenant_id,
            pk__in=void_ids,
            receipt_id__in=clean_ids,
        ).update(receipt=None)
    return void_ids


def detach_void_goods_returns_from_invoice(*, tenant_id: int, invoice_id=None, item_ids=()) -> list[int]:
    """يفكّ ربط مرتجعات الإرسالية الملغاة ببنود فاتورة الشراء أو بالفاتورة قبل حذفها.

    شقيق `detach_void_goods_returns` للحذف من جهة الفاتورة: `GoodsReturn.invoice` و
    `GoodsReturnLine.item` محميّان (PROTECT)، فمرتجعٌ ملغى كان يُسقط حذف فاتورةٍ مسودة أو
    حذف بندٍ منها بعد إلغاء ترحيلها بخطأ 500. الملغى يبقى سجلاً تاريخياً: سطره بلا بند
    (المنتج والكمية باقيان) ورأسه بلا فاتورة. والمرتجع غير الملغى (مسودة/مرحّل) يرفض
    الحذف برسالةٍ تسمّيه بدل كسر سجلّه.

    item_ids: بنود ستُحذف. invoice_id: فاتورة ستُحذف كلها (بنودها ضمناً).
    """
    from django.db.models import Q
    from .models import GoodsReturn, GoodsReturnLine

    clean_items = sorted({int(i) for i in item_ids if i is not None})
    line_q = Q(item_id__in=clean_items) if clean_items else Q(pk__in=[])
    if invoice_id is not None:
        line_q |= Q(item__invoice_id=invoice_id)
    grr_q = Q(pk__in=GoodsReturnLine.objects.filter(tenant_id=tenant_id).filter(line_q)
              .values('goods_return_id'))
    if invoice_id is not None:
        grr_q |= Q(invoice_id=invoice_id)
    linked = list(
        GoodsReturn.objects.filter(tenant_id=tenant_id).filter(grr_q)
        .order_by('id').values_list('id', 'status', 'return_number')
    )
    active = [r for r in linked if r[1] != GoodsReturn.STATUS_VOID]
    if active:
        logger.warning(
            'invoice/item delete blocked: invoice=%s items=%s by goods return %s (%s)',
            invoice_id, clean_items, active[0][2], active[0][1],
        )
        step = "احذف مسودته أولاً." if active[0][1] == GoodsReturn.STATUS_DRAFT else "ألغِه أولاً."
        raise ValidationError(
            f"لا يمكن الحذف: مرتجع الإرسالية {active[0][2]} مرتبط بهذه الفاتورة أو "
            f"بنودها — {step}"
        )
    void_ids = [r[0] for r in linked]
    if void_ids:
        GoodsReturnLine.objects.filter(
            tenant_id=tenant_id, goods_return_id__in=void_ids,
        ).filter(line_q).update(item=None)
        if invoice_id is not None:
            GoodsReturn.objects.filter(
                tenant_id=tenant_id, pk__in=void_ids, invoice_id=invoice_id,
            ).update(invoice=None)
    return void_ids


def _goods_return_blocking_step(goods_return) -> str:
    """الخطوة المطلوبة قبل إلغاء إرسالية يمنعها مرتجع: المسودة تُحذف والمرحّل يُلغى."""
    from .models import GoodsReturn

    if goods_return.status == GoodsReturn.STATUS_DRAFT:
        return f"احذف مسودة مرتجع الإرسالية {goods_return.return_number} أولاً."
    return f"ألغِ مرتجع الإرسالية {goods_return.return_number} أولاً."


def void_goods_receipt(receipt, *, user=None):
    """يعكس أثر إرسالية واحدة: حركاتها وقيدها وكمياتها المستلمة — دون غيرها.

    التتبّع عبر `GoodsReceiptLine.movement`، فلا تُمسّ إرساليات أخرى لنفس
    الفاتورة (بخلاف الحذف بالمرجع الذي يطالها كلها).
    """
    from accounting.models import JournalHeader
    from accounting.services import assert_dates_open_for_unpost
    from django.db.models import Q
    from inventory.models import StockMovement
    from inventory.serials import release_purchase_serials
    from inventory.services import (
        _assert_layers_not_consumed_elsewhere,
        _recompute_product_stock,
        _reverse_provisional_reconciliations,
        _unlayered_inbound_quantities,
    )
    from .models import GoodsReceipt, GoodsReturn, PurchaseInvoice, PurchaseInvoiceItem

    with transaction.atomic():
        # أقفال §10.1.3 بالترتيب الثابت: الفاتورة ← بنودها بالـid ← المرتجعات ← الإرسالية
        invoice = None
        items_by_id: dict[int, PurchaseInvoiceItem] = {}
        if receipt.invoice_id:
            invoice = PurchaseInvoice.objects.select_for_update().get(
                pk=receipt.invoice_id, tenant_id=receipt.tenant_id,
            )
            items_by_id = {
                it.id: it
                for it in PurchaseInvoiceItem.objects.select_for_update()
                .filter(invoice_id=invoice.id)
                .order_by('id')
            }
        grr_ids = list(
            GoodsReturn.objects.filter(tenant_id=receipt.tenant_id).filter(
                Q(receipt_id=receipt.pk) | Q(lines__receipt_line__receipt_id=receipt.pk)
            ).distinct().values_list('id', flat=True)
        )
        linked_grrs = (
            list(
                GoodsReturn.objects.select_for_update()
                .filter(tenant_id=receipt.tenant_id, pk__in=grr_ids).order_by('id')
            )
            if grr_ids else []
        )
        receipt = GoodsReceipt.objects.select_for_update().select_related('journal').get(pk=receipt.pk, tenant_id=receipt.tenant_id)
        # إرسالية مستقلة بلا فاتورة: قراءة المرتجعات أعلاه سبقت أي قفل، فمرتجعٌ أُنشئ
        # بينها وبين قفل الإرسالية لم يُرَ. تُعاد القراءة بعد القفل (دون قلب ترتيب الأقفال).
        new_grr_ids = set(
            GoodsReturn.objects.filter(tenant_id=receipt.tenant_id).filter(
                Q(receipt_id=receipt.pk) | Q(lines__receipt_line__receipt_id=receipt.pk)
            ).distinct().values_list('id', flat=True)
        ) - set(grr_ids)
        if new_grr_ids:
            fresh = GoodsReturn.objects.filter(
                tenant_id=receipt.tenant_id, pk__in=new_grr_ids,
            ).order_by('id').first()
            logger.warning(
                'goods receipt void blocked: receipt=%s invoice=%s/%s new goods return %s',
                receipt.receipt_number, invoice.id if invoice else None,
                invoice.invoice_number if invoice else None, fresh.return_number,
            )
            raise ValidationError(_goods_return_blocking_step(fresh))

        # حارس مرتجعات الإرسالية: الفعّالة (مسودة/مرحّلة) تمنع الإلغاء مع التسمية (حالة 16)،
        # والملغاة يُفكّ ربطها بالإرسالية قبل حذف الإرسالية فتبقى سجلاً تاريخياً.
        active_grrs = [g for g in linked_grrs if g.status != GoodsReturn.STATUS_VOID]
        if active_grrs:
            logger.warning(
                'goods receipt void blocked: receipt=%s invoice=%s/%s goods return %s (%s)',
                receipt.receipt_number, invoice.id if invoice else None,
                invoice.invoice_number if invoice else None,
                active_grrs[0].return_number, active_grrs[0].status,
            )
            raise ValidationError(_goods_return_blocking_step(active_grrs[0]))
        detach_void_goods_returns([receipt.pk], tenant_id=receipt.tenant_id)

        lines = list(receipt.lines.select_related('item', 'product', 'movement'))
        movement_ids = [l.movement_id for l in lines if l.movement_id]
        products = {l.product_id: l.product for l in lines if l.product_id}

        movements = list({l.movement_id: l.movement for l in lines if l.movement_id}.values())
        # الإلغاءُ يحذف القيدَ والحركات — تعديلٌ على الفترة كإلغاء الترحيل (THA-184).
        assert_dates_open_for_unpost(
            receipt.tenant_id,
            {m.movement_date for m in movements}
            | ({receipt.journal.transaction_date} if receipt.journal_id else set()),
            f"الإرسالية {receipt.receipt_number}",
        )
        # حذفُ الحركة يمحو طبقتها وصفوفَ استهلاك مبيعاتٍ لاحقة معها (CASCADE) —
        # فبضاعةٌ بيعت منها تمنع الإلغاء، كإلغاء ترحيل فاتورة الشراء نفسِها.
        _assert_layers_not_consumed_elsewhere(movement_ids)
        unlayered_inbound = _unlayered_inbound_quantities(movements)

        # الوحدات المُرقَّمة تخرج مع بضاعتها بثلاث خطوات: (1) التي أدخلتها أسطر هذه الإرسالية
        # بعينها (`received_by_receipt_line`)، (2) ثم للباقي وحداتٌ قديمة بلا رابط ما زالت
        # `in_stock` (الأحدث أولاً)، (3) ثم بلا رابط بأي حالةٍ أخرى لا يحبسها مرتجع إرسالية،
        # فيسمّيها الحارس ويرفض — لا بيع لوحدة يُمحى أصلها. وما بقي نقصٌ مشروع يُسجَّل
        # تحذيراً للبند الذي له وحداتٌ مرقّمة فقط (البند بلا أرقام لا يُسجّل شيئاً).
        quantities_by_item: dict[int, Decimal] = {}
        for line in lines:
            if not line.item_id:
                continue
            quantities_by_item[line.item_id] = (
                quantities_by_item.get(line.item_id, Decimal('0'))
                + Decimal(str(line.quantity or 0))
            )
        if quantities_by_item:
            release_purchase_serials(
                tenant_id=receipt.tenant_id,
                quantities_by_item=quantities_by_item,
                document_label=f"إلغاء الإرسالية {receipt.receipt_number}",
                receipt_line_ids=[l.id for l in lines],
            )

        if movement_ids:
            # ما سدّته من طبقاتٍ مؤقّتة يُفتح، وقيدُ فرقه يُحذف — قبل حذف الحركة.
            _reverse_provisional_reconciliations(movements)
            StockMovement.objects.filter(pk__in=movement_ids).delete()

        # قيد هذه الإرسالية وحدها (قد تشترك عدة إرساليات في مرجع الفاتورة).
        if receipt.journal_id:
            JournalHeader.objects.filter(pk=receipt.journal_id).delete()

        if invoice is not None:
            for line in lines:
                if line.item_id is None:
                    continue
                item = items_by_id.get(line.item_id) or line.item
                item.received_quantity = max(
                    Decimal('0'),
                    Decimal(str(item.received_quantity or 0)) - Decimal(str(line.quantity or 0)),
                )
                item.save(update_fields=['received_quantity'])

        receipt_id = receipt.id
        receipt_number = receipt.receipt_number
        receipt.delete()

        for product in products.values():
            _recompute_product_stock(product, unlayered_inbound=unlayered_inbound.get(product.pk))

        if invoice is not None:
            refresh_purchase_receipt_status(invoice)

    logger.info(
        'Goods receipt %s (#%s) voided: %d movement(s) reversed',
        receipt_number, receipt_id, len(movement_ids),
    )
    return {'movements_reversed': len(movement_ids)}


def _unbackfilled_legacy_returned_by_item(
    original_invoice, items: list | None = None,
) -> dict[int, Decimal]:
    """تحسب كميات مرتجعات `legacy_combined` المرحّلة غير المُسنَدة بعد، موزَّعةً على بنود الأصل."""
    from decimal import Decimal as _D
    from .models import PurchaseInvoice, PurchaseInvoiceItem, PurchaseReturnBackfill

    if original_invoice is None:
        return {}
    if items is None:
        items = list(original_invoice.items.order_by('id'))
    if not items:
        return {}

    legacy_items = list(
        PurchaseInvoiceItem.objects.filter(
            invoice__tenant_id=original_invoice.tenant_id,
            invoice__original_invoice=original_invoice,
            invoice__is_return=True,
            invoice__is_posted=True,
            invoice__return_mode=PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED,
        ).order_by('id')
    )
    if not legacy_items:
        return {}

    legacy_item_ids = [rit.id for rit in legacy_items]
    applied_legacy_item_ids = set(
        PurchaseReturnBackfill.objects.filter(
            tenant_id=original_invoice.tenant_id,
            status=PurchaseReturnBackfill.STATUS_APPLIED,
            field='returned_quantity',
            source_return_item_id__in=legacy_item_ids,
        ).values_list('source_return_item_id', flat=True)
    )

    items_by_id = {it.id: it for it in items}
    extra_returned: dict[int, _D] = {}
    for rit in legacy_items:
        if rit.id in applied_legacy_item_ids:
            continue
        q_ret = _D(str(rit.quantity or 0)).quantize(QTY)
        if q_ret <= 0:
            continue
        if rit.return_of_item_id and rit.return_of_item_id in items_by_id:
            extra_returned[rit.return_of_item_id] = (
                extra_returned.get(rit.return_of_item_id, _D('0')) + q_ret
            )
        elif rit.product_id:
            matching = [it for it in items if it.product_id == rit.product_id]
            rem = q_ret
            for idx, it in enumerate(matching):
                if rem <= 0:
                    break
                already_c = _D(str(it.returned_quantity or 0)) + extra_returned.get(it.id, _D('0'))
                cap = max(_D(str(it.quantity or 0)) - already_c, _D('0'))
                take = rem if idx == len(matching) - 1 else min(rem, cap)
                if take > 0:
                    extra_returned[it.id] = extra_returned.get(it.id, _D('0')) + take
                    rem -= take
    return extra_returned


def _is_pre_gr_ir_item(item, gr_ir_acc_id) -> bool:
    """بند بضاعة في فاتورة قديمة رُحّلت قبل وسيط الاستلام (2110).

    بلا `expense_account` ومرحَّلٌ على حسابٍ غير وسيط الاستلام — الحالة التي يعيدها
    `_create_invoice_mode_return` إلى `legacy_combined`. المصدر الوحيد للشرط: يستدعيه
    الإنشاء والتنبؤ (`returnable_lines_for_invoice`) معاً كي لا يفترقا.

    يأخذ **رقم** حساب 2110 لا كائنه: التنبؤ يقرأ الحساب قراءةً فقط، وإن غاب فكل بندٍ
    مرحَّل على حساب وبلا حساب مصروف «قبل GR/IR» — وهو ما سيفعله الإنشاء فعلاً حين
    يُنشئ 2110 جديداً لا يطابق أيّ `posted_account_id` قديم.
    """
    return (
        item.expense_account_id is None
        and item.posted_account_id is not None
        and item.posted_account_id != gr_ir_acc_id
    )


def returnable_lines_for_invoice(original_invoice):
    """W6 + PRET-M3b: بنود الفاتورة الأصلية القابلة للإرجاع، صفّاً لكل بندٍ أصلي.

    تعيد لكل بند: `return_of_item`, `product`, `name`, `Q`, `R`, `C`, `U` (مقصوصاً عند 0),
    `returnable` (= Q − C), `locked_unit_price` (`posted_net_base / Q` نصّاً أو `None`),
    `return_mode` (ما سيُنشئه `create_purchase_return` لهذا البند: `invoice` أو
    `legacy_combined` — الدولية المؤهَّلة كلها `invoice` وغير المؤهَّلة كلها
    `legacy_combined`، والمحلية البند قبل GR/IR وحده `legacy_combined`)،
    ومفاتيح التوافق السابقة (`invoiced_qty`, `returned_qty`, `remaining_qty`, `unit_price`).
    تحتسب C من `returned_quantity` (مرتجعات الفاتورة المرحّلة والقديم المجمّع المُسنَد)
    مع إضافة أيّ مرتجعات `legacy_combined` مرحّلة غير مُسنَدة بعد دون ازدواج.
    قراءةٌ فقط: تقرأ 2110 إن وُجد ولا تُنشئه ولا تفشل على تعارض رمزه.
    """
    from decimal import Decimal as _D
    from inventory.services import product_display_name

    if original_invoice is None:
        return []

    items = list(original_invoice.items.select_related('product').order_by('id'))
    if not items:
        return []

    from .models import PurchaseInvoice

    international = _is_international_return(original_invoice)
    international_eligible = (
        _international_invoice_mode_eligible(original_invoice) if international else False
    )
    # قراءةٌ فقط: لا `_resolve_gr_ir_account` هنا كي لا تُنشئ حساباً أو تُسقط على تعارض رمزه.
    gr_ir_acc_id = None
    if not international:
        gr_ir_acc = Account.objects.filter(
            tenant=original_invoice.tenant, code=GR_IR_ACCOUNT_CODE,
        ).first()
        gr_ir_acc_id = gr_ir_acc.id if gr_ir_acc else None

    extra_returned = _unbackfilled_legacy_returned_by_item(original_invoice, items)

    zero_q = _D('0').quantize(QTY)
    out = []
    for it in items:
        q = _D(str(it.quantity or 0)).quantize(QTY)
        r_recv = _D(str(it.received_quantity or 0)).quantize(QTY)
        c_ret = (_D(str(it.returned_quantity or 0)) + extra_returned.get(it.id, _D('0'))).quantize(QTY)
        u_raw = (q - c_ret - r_recv).quantize(QTY)
        u_clipped = u_raw if u_raw > 0 else zero_q
        returnable_raw = (q - c_ret).quantize(QTY)
        returnable = returnable_raw if returnable_raw > 0 else zero_q

        if it.posted_net_base is not None and q > 0:
            locked_unit_price = str(
                (_D(str(it.posted_net_base)) / q).quantize(QTY, rounding=ROUND_HALF_UP)
            )
        else:
            locked_unit_price = None

        display_unit_price = (
            locked_unit_price if locked_unit_price is not None
            else str(_D(str(it.unit_price or 0)))
        )
        name = it.name or (product_display_name(it.product) if it.product_id else str(it.id))
        if international:
            return_mode = (
                PurchaseInvoice.RETURN_MODE_INVOICE if international_eligible
                else PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED
            )
        elif _is_pre_gr_ir_item(it, gr_ir_acc_id):
            return_mode = PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED
        else:
            return_mode = PurchaseInvoice.RETURN_MODE_INVOICE
        out.append({
            'return_of_item': it.id,
            'product': it.product_id,
            'name': name,
            'Q': str(q),
            'R': str(r_recv),
            'C': str(c_ret),
            'U': str(u_clipped),
            'returnable': str(returnable),
            'locked_unit_price': locked_unit_price,
            'return_mode': return_mode,
            'invoiced_qty': str(q),
            'returned_qty': str(c_ret),
            'remaining_qty': str(returnable),
            'unit_price': display_unit_price,
        })
    return out


def _is_international_return(original_invoice) -> bool:
    from .models import PurchaseInvoice
    return (
        original_invoice is not None
        and original_invoice.invoice_type == PurchaseInvoice.INVOICE_TYPE_INTERNATIONAL
    )


def _international_invoice_mode_eligible(original_invoice) -> bool:
    """هل الفاتورة الأصلية دولية مرّت بوسيط الاستلام 2110 فتُرجَع بوضع الفاتورة؟

    السعر الفعلي ≠ 1 يجعلها غير مؤهَّلة فتبقى على المسار القديم كما قبل M3d-2c.
    الأهلية = دولية + سعر فعلي = 1 + وسيط 2110 + حصص مورد مجمّدة + لا مرتجع قديم مرحّل؛
    فما رُحّل قبل تجميد الحصص (لا حصّة على أي بند) وما عليه مرتجع قديم مرحّل يبقى `legacy_combined`.
    الحصص الجزئية (بعض البنود بلا حصّة) تبقى مؤهَّلة فيرفضها حارس الحصص (بيانات تالفة لا تُخفى).
    """
    from .models import PurchaseInvoice, PurchaseInvoiceItem

    if not _is_international_return(original_invoice):
        return False
    if _invoice_effective_exchange_rate(original_invoice) != Decimal('1'):
        return False
    if not PurchaseInvoiceItem.objects.filter(
        invoice_id=original_invoice.id,
        invoice__tenant_id=original_invoice.tenant_id,
        posted_supplier_base__isnull=False,
    ).exists():
        return False
    if _posted_return_numbers_on_original(
        original_invoice, PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED,
    ):
        return False
    _acc, total_2110_debit, _open = open_goods_clearing(original_invoice)
    return Decimal(str(total_2110_debit or 0)) > Decimal('0')


def _international_return_split(original_invoice, returned_value: Decimal) -> dict:
    """مرتجع الفاتورة الدولية = عكسُ قيدها **بنسبته**، لا الإجمالي المحمَّل على المورد.

    قيد الدولية: Dr بضاعة بالمحمَّل (+ض.مدخلات) / Cr المورد بحصّته وحدها، وCr حسابات
    الشحن والتخليص والنقل بحصصها (`accruals.import_invoice_accrual_credits`). المرتجع
    يعكس كل سطرٍ دائن بالنسبة f = قيمة المرتجع المحمَّلة ÷ بضاعة الفاتورة المحمَّلة:
    Dr المورد f×حصّته وDr كل حساب استحقاق f×حصّته (تكلفةٌ لا تُستردّ من الوكيل والمخلّص
    فتعود مصروفاً)، وCr المخزون f×البضاعة وCr ض.المدخلات f×ضريبتها. كان يدين ذمّة
    المورد بالمحمَّل كاملاً — حصص الغير ليست دَيناً عليه.

    يُرجع {'lines', 'supplier', 'inventory', 'vat'} بعملة الفاتورة؛ الفرق التقريبي على سطر
    المورد فيبقى القيد متوازناً.
    """
    from accounting.models import JournalLine

    if not original_invoice.is_posted or not original_invoice.journal_id:
        raise ValidationError(
            "رحّل الفاتورة الدولية قبل مرتجعها — المرتجع يعكس قيدها بنسبة ما يُرجَع.")
    goods = sum(
        (Decimal(str(it.quantity or 0)) * Decimal(str(it.unit_price or 0))
         for it in original_invoice.items.all()),
        Decimal('0'),
    )
    if goods <= 0:
        raise ValidationError("الفاتورة الدولية بلا قيمة بضاعة — لا نسبة يُعكس بها المرتجع.")
    ratio = Decimal(str(returned_value)) / goods

    tenant = original_invoice.tenant
    inventory_account = _resolve_inventory_account(tenant)
    vat_account_id = _resolve_vat_input_account(tenant).id
    supplier_id = original_invoice.partner_id
    lines, supplier_line = [], None
    supplier_credit = supplier_usd = supplier_code = None
    inventory = vat = Decimal('0')
    for account_id, partner_id, debit, credit, amount_currency, currency_code in JournalLine.objects.filter(
        journal_id=original_invoice.journal_id,
    ).order_by('id').values_list(
        'account_id', 'partner_id', 'debit', 'credit', 'amount_currency', 'currency_code',
    ):
        debit, credit = Decimal(str(debit or 0)), Decimal(str(credit or 0))
        if credit > 0:
            line = {'account': account_id, 'debit': (credit * ratio).quantize(DEC),
                    'credit': Decimal('0'), 'partner': partner_id}
            lines.append(line)
            if partner_id == supplier_id and supplier_line is None:
                supplier_line = line
                supplier_credit, supplier_usd, supplier_code = credit, amount_currency, currency_code
        elif account_id == vat_account_id:
            vat += debit * ratio
        else:
            # البضاعة (أو وسيط الاستلام في قيد الفاتورة) تخرج من المخزون فعلاً.
            inventory += debit * ratio
    if supplier_line is None:
        raise ValidationError("قيد الفاتورة الدولية بلا سطر ذمّة لمورّدها — تعذّر عكسه بنسبته.")
    inventory, vat = inventory.quantize(DEC), vat.quantize(DEC)
    lines.append({'account': inventory_account.id, 'debit': Decimal('0'), 'credit': inventory,
                  'partner': None})
    if vat > 0:
        lines.append({'account': vat_account_id, 'debit': Decimal('0'), 'credit': vat,
                      'partner': None})
    # التقريب على سطر المورد: مجموع المدين = مجموع الدائن بالضبط.
    supplier_line['debit'] += (inventory + vat) - sum((l['debit'] for l in lines), Decimal('0'))
    if supplier_usd is not None and supplier_line['debit'] > 0:
        # دولار المرتجع بنسبة شيكله من دائن الفاتورة — النسبة نفسها التي عُكس بها.
        supplier_line['amount_currency'] = (
            -Decimal(str(supplier_usd)) * supplier_line['debit'] / supplier_credit
        ).quantize(DEC)
        supplier_line['currency_code'] = supplier_code
    lines = [l for l in lines if l['debit'] > 0 or l['credit'] > 0]
    return {'lines': lines, 'supplier': supplier_line['debit'], 'inventory': inventory, 'vat': vat}


def _lock_invoice_return_context(
    *, tenant_id: int, original_id: int | None, return_id: int | None = None,
):
    """أقفال §10.1.3 بالترتيب الثابت: الفاتورة الأصلية ← بنودها بالـid ← مستند المرتجع."""
    from .models import PurchaseInvoice, PurchaseInvoiceItem

    original = None
    orig_items_by_id: dict[int, PurchaseInvoiceItem] = {}
    if original_id is not None:
        original = (
            PurchaseInvoice.objects.select_for_update()
            .select_related('tenant', 'partner', 'currency', 'journal')
            .filter(pk=original_id, tenant_id=tenant_id)
            .first()
        )
        orig_items_by_id = {
            it.id: it
            for it in PurchaseInvoiceItem.objects.filter(
                invoice_id=original_id, invoice__tenant_id=tenant_id,
            )
            .order_by('id')
            .select_for_update()
            .select_related('product', 'posted_account', 'expense_account')
        }

    ret_inv = None
    if return_id is not None:
        ret_inv = (
            PurchaseInvoice.objects.select_for_update()
            .select_related('tenant', 'partner', 'currency')
            .filter(pk=return_id, tenant_id=tenant_id)
            .first()
        )
    return original, orig_items_by_id, ret_inv


def _assert_invoice_return_original_and_supplier(original, return_partner_id) -> None:
    """يرفض مرتجع الفاتورة لأصلٍ مرتجع أو غير مرحّل، أو لمورّدٍ غير مورّد الأصل.

    يسبق حارس الأساس لتكون الرسالة صادقة (أصلٌ لم يُرحَّل قطّ ليس «أعد ترحيله»)،
    وفحص المورّد مالي: Dr ذمم المورّد يُقيَّد على مورّد المرتجع، فمورّدٌ آخر يُخفّض
    ذمّته هو ويُبقي ذمّة مورّد الأصل كاملة.
    """
    if getattr(original, 'is_return', False):
        raise ValidationError("لا يمكن إنشاء مرتجع فاتورة لمستند مرتجع.")
    if not original.is_posted:
        raise ValidationError(
            f"الفاتورة الأصلية {original.invoice_number} غير مرحّلة: "
            "رحّلها أولاً ثم أنشئ مرتجع الفاتورة."
        )
    if return_partner_id != original.partner_id:
        raise ValidationError(
            "مورد مرتجع الفاتورة يجب أن يطابق مورد الفاتورة الأصلية "
            f"{original.invoice_number}."
        )


def _assert_invoice_return_basis_valid(original, involved_items) -> None:
    """حارس §10.5: يرفض المرتجع إن كان أساس أي بندٍ فارغاً أو لا يطابق قيد الأصل."""
    from logistics import purchase_return_basis as prb

    has_null = any(
        it.posted_account_id is None
        or it.posted_net_base is None
        or it.posted_tax_base is None
        or it.posted_clearing_base is None
        for it in involved_items
    )
    matched = False
    if not has_null:
        basis = prb.compute_invoice_line_basis(original)
        matched, _reason = prb.basis_matches_journal(original, basis)
    if has_null or not matched:
        logger.warning(
            "Purchase return basis guard blocked: PURCHASE_INVOICE:%s",
            original.id,
        )
        raise ValidationError(
            f"لا يوجد أساس عكسٍ مطابقٌ لقيد الفاتورة الأصلية {original.invoice_number}: "
            "ألغِ ترحيلها وأعد ترحيلها ثم أنشئ المرتجع"
        )


def _invoice_effective_exchange_rate(original) -> Decimal:
    """السعر الفعلي للفاتورة: سعرها، ويغلبه سعر قيدها إن كان ≠ 1."""
    rate = Decimal(str(original.exchange_rate or 1))
    if original.journal_id and getattr(original, 'journal', None) is not None:
        j_rate = Decimal(str(original.journal.exchange_rate or rate))
        if j_rate != Decimal('1'):
            rate = j_rate
    return rate


def _assert_invoice_return_local_base_currency(original) -> None:
    """يرفض مرتجع الفاتورة لغير عملة الأساس (سعر صرف ≠ 1) حتى دعم العملة الأجنبية."""
    if _invoice_effective_exchange_rate(original) != Decimal('1'):
        raise ValidationError("مرتجع الفاتورة لفاتورةٍ بعملة أجنبية غير مدعوم بعد.")


def _assert_no_capitalized_goods_charges(
    original, orig_items_by_id: dict, involved_items,
) -> None:
    """يرفض مرتجع الفاتورة لبنود البضاعة إن اختلفت Σ 2110 عن Σ الصافي (رسوم/عمولة/ضريبة مرسملة).

    إن تساويا فالفرق تقريب توزيعٍ فقط ويُعكس كل بندٍ بحصّته من 2110. بنود المصروف تبقى مسموحة.
    """
    if not any(it.expense_account_id is None for it in involved_items):
        return
    goods_items = [it for it in orig_items_by_id.values() if it.expense_account_id is None]
    if not goods_items:
        return

    derived_basis = None
    total_clearing = Decimal('0.00')
    total_net = Decimal('0.00')
    for it in goods_items:
        if it.posted_clearing_base is not None and it.posted_net_base is not None:
            total_clearing += Decimal(str(it.posted_clearing_base)).quantize(DEC)
            total_net += Decimal(str(it.posted_net_base)).quantize(DEC)
        else:
            if derived_basis is None:
                from logistics import purchase_return_basis as prb
                derived_basis = prb.compute_invoice_line_basis(original)
            lb = derived_basis.get(it.id)
            if lb is None:
                raise ValidationError(
                    f"لا يوجد أساس عكسٍ مطابقٌ لقيد الفاتورة الأصلية {original.invoice_number}: "
                    "ألغِ ترحيلها وأعد ترحيلها ثم أنشئ المرتجع"
                )
            total_clearing += Decimal(str(lb.clearing_base)).quantize(DEC)
            total_net += Decimal(str(lb.net_base)).quantize(DEC)

    if total_clearing.quantize(DEC) != total_net.quantize(DEC):
        raise ValidationError(
            "الفاتورة الأصلية تحمل رسوماً أو عمولة أو ضريبة مرسملة على البضاعة؛ "
            "مرتجع الفاتورة لبنود البضاعة فيها غير مدعوم بعد."
        )


def _assert_international_supplier_shares_valid(original, involved_items) -> dict | None:
    """حارس حصّة المورد للدولية المؤهَّلة: يرفض نقص `posted_supplier_base` أو عملته عند وجودها."""
    from logistics import purchase_return_basis as prb

    supplier_row = prb.find_international_supplier_credit_line(original)
    missing_base = any(it.posted_supplier_base is None for it in involved_items)
    has_supplier_fx = (
        supplier_row is not None
        and abs(Decimal(str(supplier_row.get('amount_currency') or 0)).quantize(DEC)) > Decimal('0.00')
    )
    missing_fx = has_supplier_fx and any(
        it.posted_supplier_amount_currency is None for it in involved_items
    )
    if missing_base or missing_fx:
        logger.warning(
            "Purchase return international supplier share guard blocked: PURCHASE_INVOICE:%s",
            original.id,
        )
        raise ValidationError(
            f"لا توجد حصّة مورّد مخزَّنة لقيد الفاتورة الدولية {original.invoice_number}: "
            "ألغِ ترحيل الفاتورة وأعد ترحيلها ثم أنشئ المرتجع."
        )
    # حصصٌ مجمّدة بلا سطر مورد في قيد الأصل = تغيّر حساب المورد المربوط بعد الترحيل؛ يُرفض قبل أي قيد.
    if supplier_row is None:
        logger.warning(
            "Purchase return international supplier account guard blocked: PURCHASE_INVOICE:%s PARTNER:%s",
            original.id, original.partner_id,
        )
        raise ValidationError(
            f"حساب المورد المربوط لا يطابق حسابه في قيد الفاتورة الدولية {original.invoice_number} "
            "(تغيّر بعد ترحيلها): أعِد ربط المورد بحسابه السابق، أو ألغِ ترحيل الفاتورة وأعد ترحيلها "
            "ثم أنشئ المرتجع."
        )
    # مبلغٌ بعملة أجنبية بلا رمز عملة يسقط لاحقاً في post_journal برسالة عامة؛ يُرفض هنا بسببه وخطوته.
    if has_supplier_fx and not (supplier_row.get('currency_code') or '').strip():
        logger.warning(
            "Purchase return international supplier currency code guard blocked: PURCHASE_INVOICE:%s",
            original.id,
        )
        raise ValidationError(
            f"رمز عملة حصّة المورد غير محدّد في قيد الفاتورة الدولية {original.invoice_number}: "
            "ألغِ ترحيل الفاتورة وأعد ترحيلها ثم أنشئ المرتجع."
        )
    return supplier_row


def _posted_return_numbers_on_original(original, return_mode: str) -> list[str]:
    """أرقام المرتجعات المرحّلة على الأصل بوضعٍ بعينه (الشركة نفسها)."""
    from .models import PurchaseInvoice

    return list(
        PurchaseInvoice.objects.filter(
            tenant_id=original.tenant_id,
            original_invoice_id=original.id,
            is_return=True,
            is_posted=True,
            return_mode=return_mode,
        )
        .order_by('id')
        .values_list('invoice_number', flat=True)
    )


def _assert_no_invoice_return_on_international_original(original) -> None:
    """يرفض ترحيل مرتجع `legacy_combined` للدولية إن وُجد على الأصل مرتجع فاتورة مرحّل."""
    from .models import PurchaseInvoice

    invoice_nums = _posted_return_numbers_on_original(
        original, PurchaseInvoice.RETURN_MODE_INVOICE,
    )
    if invoice_nums:
        joined = '، '.join(invoice_nums)
        logger.warning(
            "Legacy return post blocked by invoice-mode return on international original: "
            "PURCHASE_INVOICE:%s invoice_mode=%s",
            original.id, joined,
        )
        raise ValidationError(
            f"للفاتورة الدولية {original.invoice_number} مرتجعُ فاتورة مرحّل ({joined}): "
            "أنشئ المرتجع عبر مسار الفاتورة بدل المرتجع القديم، أو ألغِ ترحيل مرتجع الفاتورة أولاً."
        )


def _previous_supplier_reversal_by_item(
    tenant_id: int, item_ids, *, exclude_return_id: int | None = None,
) -> dict[int, tuple[Decimal, Decimal | None]]:
    """ما عكسه فعلاً من حصّة المورد كل بندٍ أصلي: Σ ما خزّنته أسطر مرتجعات الفاتورة المرحّلة.

    الطرح من المخزَّن لا من أساس مشتقّ من `returned_quantity` يُبقي المجموع الكلي مساوياً
    لحصّة البند بالضبط بعد إلغاء مرتجعٍ أوسط (تقريب كل مرتجع فُرض يوم ترحيله).
    """
    from .models import PurchaseInvoice, PurchaseInvoiceItem

    rows = PurchaseInvoiceItem.objects.filter(
        invoice__tenant_id=tenant_id,
        invoice__is_return=True,
        invoice__is_posted=True,
        invoice__return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
        return_of_item_id__in=list(item_ids),
    )
    if exclude_return_id is not None:
        rows = rows.exclude(invoice_id=exclude_return_id)

    prev: dict[int, tuple[Decimal, Decimal | None]] = {}
    for iid, sup, ac in rows.values_list(
        'return_of_item_id', 'posted_supplier_base', 'posted_supplier_amount_currency',
    ):
        sup_sum, ac_sum = prev.get(iid, (Decimal('0.00'), None))
        sup_sum = (sup_sum + Decimal(str(sup or 0))).quantize(DEC)
        if ac is not None:
            ac_sum = ((ac_sum or Decimal('0.00')) + Decimal(str(ac))).quantize(DEC)
        prev[iid] = (sup_sum, ac_sum)
    return prev


def _compute_cumulative_item_supplier_reversal(
    orig_item,
    *,
    c_new: Decimal,
    prev_sup: Decimal,
    prev_ac: Decimal | None,
) -> tuple[Decimal, Decimal | None]:
    """عكس حصّة المورد (بالأساس وبالعملة الأجنبية إن وُجدت) = الهدف التراكمي عند `c_new` − السابق المخزَّن."""
    from logistics import purchase_return_basis as prb

    q = Decimal(str(orig_item.quantity or 0)).quantize(QTY)
    p_sup = Decimal(str(orig_item.posted_supplier_base or 0)).quantize(DEC)
    sup_rev = (
        prb.already_reversed_basis(p_sup, quantity=q, returned=c_new) - prev_sup
    ).quantize(DEC)
    ac_rev = None
    if orig_item.posted_supplier_amount_currency is not None:
        p_ac = Decimal(str(orig_item.posted_supplier_amount_currency)).quantize(DEC)
        ac_rev = (
            prb.already_reversed_basis(p_ac, quantity=q, returned=c_new)
            - (prev_ac or Decimal('0.00'))
        ).quantize(DEC)
    return sup_rev, ac_rev


def _compute_cumulative_item_reversal(
    orig_item,
    qty: Decimal,
    *,
    c_prev: Decimal,
    e_net_prev: Decimal,
    e_tax_prev: Decimal,
    e_clr_prev: Decimal,
) -> dict:
    """يحسب مبالغ العكس التراكمية لبند مرتجع الفاتورة (للمصروف: الصافي؛ وللبضاعة: 2110)."""
    from logistics import purchase_return_basis as prb

    q = Decimal(str(orig_item.quantity or 0)).quantize(QTY)
    c_new = (c_prev + qty).quantize(QTY)
    p_net = Decimal(str(orig_item.posted_net_base or 0)).quantize(DEC)
    p_tax = Decimal(str(orig_item.posted_tax_base or 0)).quantize(DEC)
    p_clr = Decimal(str(orig_item.posted_clearing_base or 0)).quantize(DEC)

    new_e_net = prb.already_reversed_basis(p_net, quantity=q, returned=c_new)
    new_e_tax = prb.already_reversed_basis(p_tax, quantity=q, returned=c_new)
    new_e_clr = prb.already_reversed_basis(p_clr, quantity=q, returned=c_new)

    net_rev = (new_e_net - e_net_prev).quantize(DEC)
    tax_rev = (new_e_tax - e_tax_prev).quantize(DEC)
    clr_rev = (new_e_clr - e_clr_prev).quantize(DEC)

    if orig_item.expense_account_id is not None:
        if clr_rev != Decimal('0.00'):
            raise ValidationError(
                f"بند المصروف «{orig_item.name}» يحمل رصيد وسيط غير صفري ({clr_rev})؛ تعذّر العكس."
            )
        acc_rev = net_rev
    else:
        acc_rev = clr_rev

    return {
        'c_new': c_new,
        'new_e_net': new_e_net,
        'new_e_tax': new_e_tax,
        'new_e_clr': new_e_clr,
        'net_rev': net_rev,
        'tax_rev': tax_rev,
        'clr_rev': clr_rev,
        'acc_rev': acc_rev,
    }


def _assert_invoice_return_availability(
    orig_item,
    qty: Decimal,
    *,
    extra_returned: Decimal = Decimal('0'),
    allow_received_excess: bool = False,
    doc_ref: str | None = None,
) -> None:
    """يفحص توفر الكمية على البند المقفل (§3.2، §4 حالة 8، وM3c الإخراج التلقائي)."""
    q = Decimal(str(orig_item.quantity or 0)).quantize(QTY)
    r_recv = Decimal(str(orig_item.received_quantity or 0)).quantize(QTY)
    c_prev = (
        Decimal(str(orig_item.returned_quantity or 0)) + Decimal(str(extra_returned or 0))
    ).quantize(QTY)
    u = (q - c_prev - r_recv).quantize(QTY)  # غير مقصوص للفحص
    max_returnable = (q - c_prev).quantize(QTY)
    req = Decimal(str(qty)).quantize(QTY)
    if req <= 0:
        raise ValidationError("كمية الإرجاع يجب أن تكون أكبر من صفر.")
    if req > max_returnable:
        avail = max(max_returnable, Decimal('0').quantize(QTY))
        raise ValidationError(
            f"البند «{orig_item.name}»: الكمية المرتجعة ({_fmt_qty(req)}) تتجاوز المتاح "
            f"القابل للإرجاع ({_fmt_qty(avail)} من أصل {_fmt_qty(q)})."
        )
    if req > u and not allow_received_excess:
        excess = (req - u).quantize(QTY)
        ref_label = doc_ref or f"PURCHASE_INVOICE:{orig_item.invoice_id}"
        logger.warning(
            "Purchase return rejected (received excess without ship_goods_on_post): "
            "%s item=%s excess=%s",
            ref_label, orig_item.id, excess,
        )
        raise ValidationError(
            f"{_fmt_qty(excess)} مستلمة: أنشئ مرتجع إرسالية أولاً أو اختر الإخراج عند الترحيل"
        )


def _resolve_invoice_return_lines(tenant, locked_orig, orig_items_by_id: dict, raw_lines):
    """يحوّل سطور الطلب إلى {orig_item_id: qty} مجمّعةً بالبند الأصلي قبل أي فحص."""
    from inventory.models import Product
    from inventory.services import product_display_name

    agg_by_item: dict[int, Decimal] = {}
    for raw in raw_lines or []:
        try:
            qty = Decimal(str(raw.get('quantity', 0)))
        except Exception:
            raise ValidationError("كمية غير صالحة في أحد البنود.")
        if not qty.is_finite():
            raise ValidationError("كمية غير صالحة في أحد البنود.")
        if qty <= 0:
            raise ValidationError("كمية الإرجاع يجب أن تكون أكبر من صفر.")

        roi_raw = raw.get('return_of_item')
        pid_raw = raw.get('product')
        if roi_raw not in (None, ''):
            try:
                roi_id = int(roi_raw)
            except (TypeError, ValueError):
                raise ValidationError(f"معرّف البند الأصلي غير صالح: {roi_raw}.")
            orig_item = orig_items_by_id.get(roi_id)
            if orig_item is None:
                raise ValidationError(
                    f"البند #{roi_id} لا ينتمي للفاتورة الأصلية {locked_orig.invoice_number}."
                )
            if pid_raw not in (None, '') and orig_item.product_id is not None:
                try:
                    pid_val = int(pid_raw)
                except (TypeError, ValueError):
                    raise ValidationError("معرّف المنتج غير صالح.")
                if pid_val != orig_item.product_id:
                    raise ValidationError("المنتج لا يطابق البند الأصلي المحدّد.")
        elif pid_raw not in (None, ''):
            try:
                pid_val = int(pid_raw)
            except (TypeError, ValueError):
                raise ValidationError("معرّف المنتج غير صالح.")
            matches = [it for it in orig_items_by_id.values() if it.product_id == pid_val]
            if not matches:
                prod = Product.objects.filter(pk=pid_val, tenant=tenant).first()
                pname = product_display_name(prod) if prod else f"#{pid_val}"
                raise ValidationError(
                    f"المنتج «{pname}» غير موجود في بنود الفاتورة الأصلية "
                    f"{locked_orig.invoice_number}."
                )
            if len(matches) > 1:
                prod = matches[0].product
                pname = product_display_name(prod) if prod else (matches[0].name or f"#{pid_val}")
                raise ValidationError(
                    f"المنتج «{pname}» مكرّر في أكثر من بند بالفاتورة الأصلية — "
                    "اختر البند المحدّد."
                )
            orig_item = matches[0]
        else:
            raise ValidationError("حدد البند الأصلي أو المنتج لكل سطر في المرتجع.")

        agg_by_item[orig_item.id] = (
            agg_by_item.get(orig_item.id, Decimal('0')) + qty
        ).quantize(QTY)

    if not agg_by_item:
        raise ValidationError("أضِف بنداً واحداً على الأقل بكمية موجبة.")
    return agg_by_item


def _next_purchase_return_number(tenant_id: int) -> str:
    """الرقم التالي `PRET-NNNN` من دفتر `TenantBook` للشركة.

    يُبذَر الدفتر من أعلى `PRET-NNNN` موجود **مرّةً واحدة فقط حين يُنشأ صفّه لأول
    مرة** (مرتجعات سبقت الدفتر)، فلا يتصادم الرقم التالي معها؛ بعدها
    `next_document_number` وحده بلا مسحٍ لكل أرقام الشركة في كل إنشاء.
    """
    import re
    from accounting.services import next_document_number
    from tenants.models import TenantBook
    from .models import PurchaseInvoice

    with transaction.atomic():
        book, created = TenantBook.objects.select_for_update().get_or_create(
            tenant_id=tenant_id,
            branch_id=None,
            document_type='purchase_return',
            book_number=0,
            defaults={
                'name': 'purchase_return [0]',
                'last_used_number': 0,
                'is_active': True,
            },
        )
        if created:
            max_existing = 0
            for num in PurchaseInvoice.objects.filter(
                tenant_id=tenant_id, invoice_number__startswith='PRET-',
            ).values_list('invoice_number', flat=True):
                m = re.fullmatch(r'PRET-(\d+)', str(num or ''))
                if m:
                    max_existing = max(max_existing, int(m.group(1)))
            if max_existing > book.last_used_number:
                book.last_used_number = max_existing
                book.save(update_fields=['last_used_number'])
        seq = next_document_number(tenant_id, 'purchase_return')
        return f"PRET-{seq:04d}"


def _normalize_pre_gr_ir_legacy_lines(original_invoice, raw_lines):
    """يطبع سطور فاتورة قديمة قبل GR/IR لتوافق مسار `legacy_combined`."""
    items_by_id = {
        it.id: it for it in original_invoice.items.select_related('product').order_by('id')
    }
    by_product = {}
    for it in items_by_id.values():
        if it.product_id and it.product_id not in by_product:
            by_product[it.product_id] = it
    out = []
    for raw in raw_lines or []:
        orig_item = None
        if raw.get('return_of_item') not in (None, ''):
            try:
                roi_id = int(raw['return_of_item'])
            except (TypeError, ValueError):
                raise ValidationError(
                    f"معرّف البند الأصلي (return_of_item) غير صالح: {raw['return_of_item']}."
                )
            orig_item = items_by_id.get(roi_id)
        elif raw.get('product') not in (None, ''):
            try:
                pid_val = int(raw['product'])
            except (TypeError, ValueError):
                raise ValidationError(
                    f"معرّف المنتج (product) غير صالح: {raw['product']}."
                )
            orig_item = by_product.get(pid_val)
        entry = dict(raw)
        if orig_item is not None:
            if not entry.get('product') and orig_item.product_id:
                entry['product'] = orig_item.product_id
            if entry.get('unit_price') in (None, ''):
                entry['unit_price'] = orig_item.unit_price
        out.append(entry)
    return out


def _create_invoice_mode_return(
    tenant, *, original_invoice, partner, return_date, lines, notes, invoice_number,
    ship_goods_on_post=None, user=None,
):
    from decimal import Decimal as _D
    from inventory.services import product_display_name
    from .models import PurchaseInvoice, PurchaseInvoiceItem

    with transaction.atomic():
        locked_orig, orig_items_by_id, _ = _lock_invoice_return_context(
            tenant_id=tenant.TenantID, original_id=original_invoice.pk,
        )
        if locked_orig is None:
            raise ValidationError("الفاتورة الأصلية غير موجودة.")

        _assert_invoice_return_original_and_supplier(
            locked_orig, getattr(partner, 'pk', None),
        )
        # الأهلية حُسبت قبل القفل؛ تُعاد تحته كي لا يُنشأ مرتجع فاتورة لأصلٍ تغيّر بينهما.
        is_intl = _is_international_return(locked_orig)
        if is_intl and not _international_invoice_mode_eligible(locked_orig):
            logger.warning(
                "Purchase return rejected (international original ineligible under lock): PURCHASE_INVOICE:%s",
                locked_orig.id,
            )
            raise ValidationError(
                "الفاتورة الدولية التي لم تمرّ بوسيط الاستلام (2110)، أو سعر صرفها ≠ 1، "
                "أو رُحّلت قبل تجميد حصص المورد، أو عليها مرتجع قديم مرحّل، "
                "تُرجَع بالمسار القديم: أعد إنشاء المرتجع فيُنشأ بالمسار القديم."
            )
        _assert_invoice_return_local_base_currency(locked_orig)
        agg_by_item = _resolve_invoice_return_lines(
            tenant, locked_orig, orig_items_by_id, lines,
        )
        involved_items = [orig_items_by_id[iid] for iid in agg_by_item]

        # فاتورة قديمة قبل GR/IR: بند بضاعة حسابه المرحّل != 2110 يذهب لـ legacy_combined؛
        # خلط بنود GR/IR مع ما قبله يُرفض، وبنود المصروف لا تدخل هذا الفرع.
        gr_ir_acc = _resolve_gr_ir_account(tenant)
        pre_gr_ir_items = [
            it for it in involved_items if _is_pre_gr_ir_item(it, gr_ir_acc.id)
        ]
        if pre_gr_ir_items:
            if len(pre_gr_ir_items) != len(involved_items):
                logger.warning(
                    "Purchase return rejected (mixed GR/IR and pre-GR/IR): PURCHASE_INVOICE:%s",
                    locked_orig.id,
                )
                raise ValidationError(
                    "لا يمكن خلط بنود GR/IR وبنود ما قبل GR/IR في مرتجع واحد — افصل البنود في مرتجعين."
                )
            return None

        _assert_invoice_return_basis_valid(locked_orig, involved_items)
        if is_intl:
            _assert_international_supplier_shares_valid(locked_orig, involved_items)
        else:
            _assert_no_capitalized_goods_charges(locked_orig, orig_items_by_id, involved_items)
        resolved_ship = resolve_ship_goods_on_post(
            tenant, requested=ship_goods_on_post, stored=True,
        )
        extra_legacy_c = _unbackfilled_legacy_returned_by_item(
            locked_orig, list(orig_items_by_id.values()),
        )
        for iid, qty in agg_by_item.items():
            _assert_invoice_return_availability(
                orig_items_by_id[iid],
                qty,
                extra_returned=extra_legacy_c.get(iid, _D('0')),
                allow_received_excess=resolved_ship,
                doc_ref=f"PURCHASE_INVOICE:{locked_orig.id}",
            )

        currency = locked_orig.currency
        if currency is None:
            raise ValidationError("لا توجد عملة معرّفة للفاتورة الأصلية.")

        if not invoice_number:
            invoice_number = _next_purchase_return_number(tenant.TenantID)

        ret = PurchaseInvoice.objects.create(
            tenant=tenant,
            invoice_number=invoice_number,
            invoice_date=return_date,
            invoice_type=locked_orig.invoice_type,
            partner=partner,
            currency=currency,
            exchange_rate=_D('1'),
            is_return=True,
            original_invoice=locked_orig,
            return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
            ship_goods_on_post=resolved_ship,
            payment_type=PurchaseInvoice.PAYMENT_TYPE_CREDIT,
            status='draft',
            is_posted=False,
            notes=notes or '',
            created_by=user if user and not getattr(user, 'is_anonymous', False) else None,
        )

        name_max_length = PurchaseInvoiceItem._meta.get_field('name').max_length
        inv_net_base = _D('0.00')
        inv_vat_base = _D('0.00')
        inv_sup_base = _D('0.00')
        prev_sup_by_item = (
            _previous_supplier_reversal_by_item(tenant.TenantID, agg_by_item.keys())
            if is_intl else {}
        )
        for iid, qty in agg_by_item.items():
            orig_item = orig_items_by_id[iid]
            q_orig = _D(str(orig_item.quantity or 0)).quantize(QTY)
            p_net = _D(str(orig_item.posted_net_base or 0)).quantize(DEC)
            c_prev_item = _D(str(orig_item.returned_quantity or 0)).quantize(QTY)
            rev = _compute_cumulative_item_reversal(
                orig_item,
                qty,
                c_prev=c_prev_item,
                e_net_prev=_D(str(orig_item.returned_net_base or 0)).quantize(DEC),
                e_tax_prev=_D(str(orig_item.returned_tax_base or 0)).quantize(DEC),
                e_clr_prev=_D(str(orig_item.returned_clearing_base or 0)).quantize(DEC),
            )
            inv_net_base += rev['acc_rev']
            inv_vat_base += rev['tax_rev']
            if is_intl:
                prev_sup, prev_ac = prev_sup_by_item.get(iid, (_D('0.00'), None))
                sup_rev, _ = _compute_cumulative_item_supplier_reversal(
                    orig_item, c_new=rev['c_new'], prev_sup=prev_sup, prev_ac=prev_ac,
                )
                inv_sup_base += sup_rev

            # السعر المقفل للعرض فقط: posted_net_base / Q (لا يُستعمل لبناء القيد)
            locked_price = (p_net / q_orig).quantize(QTY, rounding=ROUND_HALF_UP) if q_orig > 0 else _D('0')
            item_name = (
                product_display_name(orig_item.product) if orig_item.product_id
                else (orig_item.name or 'بند مصروف')
            )[:name_max_length]
            vat_pct = _D(str(orig_item.vat_percent or 0)) if orig_item.is_taxable else _D('0')

            PurchaseInvoiceItem.objects.create(
                invoice=ret,
                product=orig_item.product,
                return_of_item=orig_item,
                expense_account=orig_item.expense_account,
                name=item_name,
                quantity=qty,
                unit_price=locked_price,
                total_price=(qty * locked_price).quantize(DEC),
                is_taxable=bool(orig_item.is_taxable),
                vat_percent=vat_pct,
            )

        if is_intl:
            ret.grand_total = inv_sup_base.quantize(DEC)
            ret.tax_amount = inv_vat_base.quantize(DEC)
            ret.subtotal = (ret.grand_total - ret.tax_amount).quantize(DEC)
        else:
            ret.subtotal = inv_net_base.quantize(DEC)
            ret.tax_amount = inv_vat_base.quantize(DEC)
            ret.grand_total = (ret.subtotal + ret.tax_amount).quantize(DEC)
        ret.save(update_fields=['subtotal', 'tax_amount', 'grand_total'])

    logger.info(
        "Purchase return created (invoice mode): PURCHASE_RETURN:%s PURCHASE_INVOICE:%s",
        ret.id, locked_orig.id,
    )
    return ret


def _create_free_invoice_mode_return(
    tenant, *, partner, return_date, lines, notes, invoice_number, currency, user=None,
):
    """مرتجع حرّ بلا أصل وبالعملة المحلية: `return_mode='invoice'` و`ship_goods_on_post=True` دائماً."""
    from decimal import Decimal as _D
    from inventory.models import Product, Warehouse
    from inventory.serials import normalize_serials, product_tracks_serials, whole_units
    from inventory.services import product_display_name
    from .models import PurchaseInvoice, PurchaseInvoiceItem

    parsed_lines: list[dict] = []
    for raw in lines or []:
        pid = raw.get('product')
        if pid in (None, ''):
            raise ValidationError("حدّد المنتج لكل سطر في المرتجع الحرّ.")
        try:
            pid_int = int(pid)
        except (TypeError, ValueError):
            raise ValidationError(f"معرّف المنتج (product) غير صالح: {pid}.")
        prod = Product.objects.filter(pk=pid_int, tenant=tenant).first()
        if prod is None:
            raise ValidationError(f"المنتج {pid} غير موجود أو لا يتبع الشركة.")
        label = product_display_name(prod)
        if getattr(prod, 'is_service', False):
            raise ValidationError(
                f"البند «{label}» خدمة: مرتجع الخدمة بلا فاتورة أصلية غير مدعوم — سجّل إشعاراً دائناً على المورد."
            )

        try:
            qty = _D(str(raw.get('quantity', 0)))
            price = _D(str(raw.get('unit_price', 0)))
        except (InvalidOperation, TypeError, ValueError):
            raise ValidationError("كمية أو سعر غير صالح في أحد البنود.")
        if not qty.is_finite() or not price.is_finite():
            raise ValidationError("كمية أو سعر غير صالح في أحد البنود.")
        if qty <= 0:
            raise ValidationError("كمية الإرجاع يجب أن تكون أكبر من صفر.")
        if price < 0:
            raise ValidationError("سعر الوحدة لا يمكن أن يكون سالباً.")

        vat_raw = raw.get('vat_percent')
        if vat_raw in (None, ''):
            vat_pct = _D('0')
        else:
            try:
                vat_pct = _D(str(vat_raw))
            except (InvalidOperation, TypeError, ValueError):
                raise ValidationError("نسبة الضريبة غير صالحة في أحد البنود.")
            if not vat_pct.is_finite() or vat_pct < 0 or vat_pct > _D('100'):
                raise ValidationError("نسبة الضريبة يجب أن تكون بين 0 و 100.")

        wh_ref = raw.get('warehouse')
        if wh_ref in (None, '') and 'warehouse_id' in raw:
            wh_ref = raw.get('warehouse_id')
        if wh_ref not in (None, ''):
            if isinstance(wh_ref, Warehouse):
                wh_label = wh_ref.pk
                wh = wh_ref if (wh_ref.tenant_id == tenant.TenantID and wh_ref.is_active) else None
            else:
                wh_id = getattr(wh_ref, 'id', wh_ref)
                try:
                    wh_pk = int(wh_id)
                except (TypeError, ValueError):
                    raise ValidationError(f"معرّف المستودع (warehouse) غير صالح: {wh_ref}.")
                wh_label = wh_pk
                wh = Warehouse.objects.filter(pk=wh_pk, tenant=tenant, is_active=True).first()
            if wh is None:
                raise ValidationError(_free_return_missing_warehouse_msg(wh_label, item_label=label))
        else:
            wh = _resolve_default_warehouse(tenant)

        raw_serials = raw.get('serials')
        serials: list[str] = []
        if product_tracks_serials(prod):
            serials = normalize_serials(raw_serials, label=label)
            if not serials:
                logger.warning(
                    "Free purchase return rejected (missing serials): product=%s", prod.id,
                )
                raise ValidationError(
                    f"البند «{label}» يتتبّع الأرقام التسلسلية — حدّد الأرقام التسلسلية المرتجعة."
                )
            units = whole_units(qty, label=label)
            if len(serials) != units:
                raise ValidationError(
                    f"البند «{label}»: عدد الأرقام التسلسلية ({len(serials)}) "
                    f"لا يطابق الكمية ({units})."
                )
        elif raw_serials:
            raise ValidationError(
                f"البند «{label}» غير مُتتبَّع بالأرقام التسلسلية؛ لا يمكن تحديد أرقام تسلسلية له."
            )

        parsed_lines.append({
            'product': prod,
            'qty': qty.quantize(QTY),
            'unit_price': price,
            'vat_percent': vat_pct,
            'warehouse': wh,
            'serials': serials,
        })

    if not parsed_lines:
        raise ValidationError("أضِف بنداً واحداً على الأقل بكمية موجبة.")

    with transaction.atomic():
        if not invoice_number:
            invoice_number = _next_purchase_return_number(tenant.TenantID)

        ret = PurchaseInvoice.objects.create(
            tenant=tenant,
            invoice_number=invoice_number,
            invoice_date=return_date,
            invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
            partner=partner,
            currency=currency,
            exchange_rate=_D('1'),
            is_return=True,
            original_invoice=None,
            return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
            ship_goods_on_post=True,
            payment_type=PurchaseInvoice.PAYMENT_TYPE_CREDIT,
            status='draft',
            is_posted=False,
            notes=notes or '',
            created_by=user if user and not getattr(user, 'is_anonymous', False) else None,
        )

        name_max_length = PurchaseInvoiceItem._meta.get_field('name').max_length
        inv_net = _D('0.00')
        inv_vat = _D('0.00')
        for row in parsed_lines:
            prod = row['product']
            qty = row['qty']
            price = row['unit_price']
            vat_pct = row['vat_percent']
            line_net = (qty * price).quantize(DEC, rounding=ROUND_HALF_UP)
            line_vat = (
                (line_net * vat_pct / _D('100')).quantize(DEC, rounding=ROUND_HALF_UP)
                if vat_pct > 0 else _D('0.00')
            )
            inv_net += line_net
            inv_vat += line_vat

            PurchaseInvoiceItem.objects.create(
                invoice=ret,
                product=prod,
                name=product_display_name(prod)[:name_max_length],
                quantity=qty,
                unit_price=price,
                total_price=line_net,
                is_taxable=vat_pct > 0,
                vat_percent=vat_pct,
                warehouse=str(row['warehouse'].id),
                serials=row['serials'],
            )

        ret.subtotal = inv_net.quantize(DEC, rounding=ROUND_HALF_UP)
        ret.tax_amount = inv_vat.quantize(DEC, rounding=ROUND_HALF_UP)
        ret.grand_total = (ret.subtotal + ret.tax_amount).quantize(DEC, rounding=ROUND_HALF_UP)
        ret.save(update_fields=['subtotal', 'tax_amount', 'grand_total'])

    logger.info("Purchase return created (free invoice mode): PURCHASE_RETURN:%s", ret.id)
    return ret


def create_purchase_return(
    tenant, *, original_invoice, partner, return_date, lines, notes='',
    invoice_number=None, currency=None, exchange_rate=None,
    ship_goods_on_post=None, user=None,
):
    """مرتجع شراء: إنشاء فاتورة إرجاع للمورد **كمسودة** (بلا ترحيل).

    لفواتير الشراء المحلية بأصلٍ (أو الحرّة بالعملة المحلية) والدولية المؤهَّلة
    (سعر فعلي = 1 + وسيط 2110 + حصص مورد مجمّدة + لا مرتجع قديم مرحّل) يُنشئ مرتجع فاتورة
    (`return_mode='invoice'`)؛ وغيرها (ما قبل GR/IR، والدولية غير المؤهَّلة: السعر ≠ 1 وما رُحّل
    قبل تجميد الحصص وما عليه مرتجع قديم، والحرّ بعملة أجنبية) يبقى على المسار القديم (`legacy_combined`).
    الترحيل خطوة منفصلة عبر `post_purchase_return` (زر «ترحيل» من فواتير الشراء).
    """
    import datetime
    from decimal import Decimal as _D
    from inventory.models import Product
    from inventory.services import product_display_name
    from .models import PurchaseInvoice, PurchaseInvoiceItem

    if return_date is None:
        return_date = timezone.localdate()
    if partner is None:
        raise ValidationError("المورد مطلوب لمرتجع الشراء.")
    if partner.tenant_id != tenant.TenantID:
        raise ValidationError("المورد لا يتبع نفس الشركة.")
    if original_invoice is not None and original_invoice.tenant_id != tenant.TenantID:
        raise ValidationError("الفاتورة الأصلية لا تتبع نفس الشركة.")

    international = _is_international_return(original_invoice)
    intl_eligible = _international_invoice_mode_eligible(original_invoice) if international else False
    if original_invoice is not None and (not international or intl_eligible):
        res = _create_invoice_mode_return(
            tenant,
            original_invoice=original_invoice,
            partner=partner,
            return_date=return_date,
            lines=lines,
            notes=notes,
            invoice_number=invoice_number,
            ship_goods_on_post=ship_goods_on_post,
            user=user,
        )
        if res is not None:
            return res
        if intl_eligible:
            logger.warning(
                "Purchase return rejected (international invoice-mode returned None): PURCHASE_INVOICE:%s",
                original_invoice.id,
            )
            raise ValidationError(
                f"تعذّر إنشاء مرتجع الفاتورة للفاتورة الدولية {original_invoice.invoice_number} "
                "عبر مسار الفاتورة لأن بنودها لم تُرحَّل عبر وسيط الاستلام (2110): "
                "ألغِ ترحيل الفاتورة وأعد ترحيلها ثم أنشئ المرتجع."
            )
        lines = _normalize_pre_gr_ir_legacy_lines(original_invoice, lines)

    base_factor = _parse_exchange_rate(exchange_rate)
    if original_invoice is None:
        from tenants.models import Currency

        if currency is None:
            currency = (
                Currency.objects.filter(IsBaseCurrency=True).first()
                or Currency.objects.order_by('CurrencyID').first()
            )
        if currency is None:
            raise ValidationError("لا توجد عملة معرّفة للمرتجع.")
        has_base_flag = Currency.objects.filter(IsBaseCurrency=True).exists()
        is_local_base = base_factor == _D('1') and (
            getattr(currency, 'IsBaseCurrency', False) or not has_base_flag
        )
        if is_local_base:
            return _create_free_invoice_mode_return(
                tenant,
                partner=partner,
                return_date=return_date,
                lines=lines,
                notes=notes,
                invoice_number=invoice_number,
                currency=currency,
                user=user,
            )

    # نسبة الضريبة لكل منتج من الفاتورة الأصلية (لعكسها بدقة عند الترحيل).
    vat_by_product: dict[int, _D] = {}
    if original_invoice is not None:
        for it in original_invoice.items.all():
            if it.product_id and getattr(it, 'is_taxable', False):
                vat_by_product[it.product_id] = _D(str(it.vat_percent or 0))

    clean_lines = []
    for raw in lines or []:
        pid = raw.get('product')
        if not pid:
            continue
        try:
            qty = _D(str(raw.get('quantity', 0)))
            price = _D(str(raw.get('unit_price', 0)))
        except Exception:
            raise ValidationError("كمية أو سعر غير صالح في أحد البنود.")
        if not qty.is_finite() or not price.is_finite():
            raise ValidationError("كمية أو سعر غير صالح في أحد البنود.")
        if qty <= 0:
            continue
        try:
            pid_int = int(pid)
        except (TypeError, ValueError):
            raise ValidationError(f"معرّف المنتج (product) غير صالح: {pid}.")
        clean_lines.append({'product': pid_int, 'quantity': qty, 'unit_price': price})
    if not clean_lines:
        raise ValidationError("أضِف بنداً واحداً على الأقل بكمية موجبة.")

    if international:
        # سعر بند الدولية محمَّلٌ (بضاعة + شحن + تخليص + نقل) — يُقرأ من الأصل لا من
        # المُدخَل، فالنسبة التي يُعكس بها القيد لا تُحرَّف بسعرٍ مكتوب باليد.
        _international_return_split(original_invoice, Decimal('0'))  # حارس: الأصل مرحّل
        landed_price = {}
        for it in original_invoice.items.all():
            if it.product_id and it.product_id not in landed_price:
                landed_price[it.product_id] = _D(str(it.unit_price or 0))
        for l in clean_lines:
            l['unit_price'] = landed_price.get(l['product'], l['unit_price'])
        currency = original_invoice.currency
        exchange_rate = original_invoice.exchange_rate

    products = {
        p.id: p for p in Product.objects.filter(
            tenant=tenant, id__in=[l['product'] for l in clean_lines],
        )
    }
    if international:
        base_factor = _parse_exchange_rate(exchange_rate)

    with transaction.atomic():
        # W6: منع تجاوز الكمية المرتجعة الكمية الأصلية المفوترة (لكل منتج). المتبقّي
        # القابل للإرجاع = المفوتر − (مجموع كل المراجيع السابقة لنفس الفاتورة الأصلية).
        if original_invoice is not None:
            orig_qty: dict[int, _D] = {}
            for it in original_invoice.items.all():
                if it.product_id:
                    orig_qty[it.product_id] = orig_qty.get(it.product_id, _D('0')) + _D(str(it.quantity or 0))
            returned_qty: dict[int, _D] = {}
            prior = PurchaseInvoiceItem.objects.filter(
                invoice__original_invoice=original_invoice,
                invoice__is_return=True,
            ).values_list('product_id', 'quantity')
            for pid, q in prior:
                if pid:
                    returned_qty[pid] = returned_qty.get(pid, _D('0')) + _D(str(q or 0))
            for l in clean_lines:
                pid = l['product']
                allowed = orig_qty.get(pid, _D('0')) - returned_qty.get(pid, _D('0'))
                if l['quantity'] > allowed:
                    prod = products.get(pid)
                    pname = (getattr(prod, 'name_ar', None) or getattr(prod, 'sku', None)
                             or f"#{pid}") if prod else f"#{pid}"
                    remaining = allowed if allowed > 0 else _D('0')
                    raise ValidationError(
                        f"الكمية المرتجعة للمنتج «{pname}» ({l['quantity']}) تتجاوز المتبقّي "
                        f"القابل للإرجاع ({remaining}) من أصل {orig_qty.get(pid, _D('0'))} مفوترة."
                    )

        if not invoice_number:
            invoice_number = _next_purchase_return_number(tenant.TenantID)

        if currency is None:
            currency = getattr(original_invoice, 'currency', None)
        if currency is None:
            from tenants.models import Currency
            currency = Currency.objects.filter(IsBaseCurrency=True).first() \
                or Currency.objects.order_by('CurrencyID').first()
        if currency is None:
            raise ValidationError("لا توجد عملة معرّفة للمرتجع.")

        ret = PurchaseInvoice.objects.create(
            tenant=tenant,
            invoice_number=invoice_number,
            invoice_date=return_date,
            # نوع المرتجع نوع أصله: مرتجع الدولية دوليٌّ يُعكس بنسبة قيدها.
            invoice_type=(
                original_invoice.invoice_type if original_invoice is not None
                else PurchaseInvoice.INVOICE_TYPE_LOCAL
            ),
            partner=partner,
            currency=currency,
            exchange_rate=base_factor,
            is_return=True,
            original_invoice=original_invoice,
            payment_type=PurchaseInvoice.PAYMENT_TYPE_CREDIT,
            status='draft',
            is_posted=False,
            notes=notes or '',
            created_by=user if user and not getattr(user, 'is_anonymous', False) else None,
        )

        inv_net = _D('0')
        inv_vat = _D('0')
        for l in clean_lines:
            prod = products.get(l['product'])
            if prod is None:
                raise ValidationError(f"المنتج {l['product']} غير موجود أو لا يتبع الشركة.")
            qty = l['quantity']
            # المبالغ الاسمية بعملة المستند؛ التحويل للأساس يتم مرّةً واحدة في JournalLine.save عند الترحيل.
            line_net = (qty * l['unit_price']).quantize(DEC)
            vat_pct = vat_by_product.get(prod.id, _D('0'))
            inv_net += line_net
            inv_vat += (line_net * vat_pct / _D('100')).quantize(DEC)

            # #42: `name_ar` وحده هو المقاس بعد #20 (لا لافتة مميِّزة) —
            # `product_display_name` هي الصيغة الصحيحة، لا احتياطها ولا `str(prod)`.
            PurchaseInvoiceItem.objects.create(
                invoice=ret, product=prod,
                name=product_display_name(prod)[
                    :PurchaseInvoiceItem._meta.get_field('name').max_length
                ],
                quantity=qty, unit_price=l['unit_price'],
                total_price=(qty * l['unit_price']).quantize(DEC),
                is_taxable=vat_pct > 0,
                vat_percent=vat_pct,
            )

        ret.subtotal = inv_net
        ret.tax_amount = inv_vat
        ret.grand_total = (inv_net + inv_vat).quantize(DEC)
        if international:
            # المرتجع مستند المورد: إجماليه ما يُردّ عليه (حصّته)، لا المحمَّل.
            split = _international_return_split(
                original_invoice, sum((l['quantity'] * l['unit_price'] for l in clean_lines), _D('0')))
            ret.grand_total = split['supplier']
            ret.tax_amount = split['vat']
            ret.subtotal = split['supplier'] - split['vat']
        ret.save(update_fields=['subtotal', 'tax_amount', 'grand_total'])

    return ret


def _parse_exchange_rate(exchange_rate) -> Decimal:
    """يحلّل سعر الصرف ويتحقّق من كونه رقماً موجباً منتهياً."""
    try:
        base_factor = Decimal(str(exchange_rate if exchange_rate is not None else 1))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError("سعر الصرف (exchange_rate) غير صالح.")
    if not base_factor.is_finite() or base_factor <= 0:
        raise ValidationError("سعر الصرف (exchange_rate) يجب أن يكون رقماً موجباً.")
    return base_factor


def _free_return_missing_warehouse_msg(raw_wh, *, item_label: str = '') -> str:
    """رسالة رفض المستودع غير الموجود أو المعطّل — مشتركة بين إنشاء المرتجع الحرّ وترحيله."""
    prefix = f"البند «{item_label}»: " if item_label else ""
    return f"{prefix}المستودع المحفوظ «{raw_wh}» غير موجود أو غير نشط."


def _resolve_free_return_line_warehouse(tenant, raw_wh, *, item_label: str = ''):
    """يحلّ مستودع بند المرتجع الحرّ من المعرّف المخزَّن أو الاسم، والافتراضي للفارغ وحده."""
    from inventory.models import Warehouse

    text = str(raw_wh or '').strip()
    if not text:
        return _resolve_default_warehouse(tenant)
    wh = None
    if text.isdigit():
        wh = Warehouse.objects.filter(pk=int(text), tenant=tenant, is_active=True).first()
    if wh is None:
        wh = Warehouse.objects.filter(tenant=tenant, name=text, is_active=True).first()
    if wh is None:
        raise ValidationError(_free_return_missing_warehouse_msg(text, item_label=item_label))
    return wh


def _post_free_invoice_mode_return(locked_ret, invoice, *, return_date, user_obj):
    """ترحيل مرتجع حرّ بلا أصل: Dr المورد / Cr 2110 / Cr 1105 + GRR تلقائي بلا receipt_line."""
    from accounting.services import post_journal
    from inventory.serials import normalize_serials, product_tracks_serials, whole_units
    from inventory.services import product_display_name
    from tenants.models import Currency
    from logistics.domain.goods_returns import create_and_post_auto_grr_for_free_return

    _assert_invoice_return_local_base_currency(locked_ret)
    has_base_flag = Currency.objects.filter(IsBaseCurrency=True).exists()
    if locked_ret.currency and has_base_flag and not locked_ret.currency.IsBaseCurrency:
        raise ValidationError("مرتجع الفاتورة الحرّ يدعم عملة الأساس المحلية فقط.")

    if not locked_ret.ship_goods_on_post:
        locked_ret.ship_goods_on_post = True
        locked_ret.save(update_fields=['ship_goods_on_post'])

    ret_items = list(locked_ret.items.select_related('product').order_by('id'))
    if not ret_items:
        raise ValidationError("المرتجع بلا بنود.")

    inv_net = Decimal('0.00')
    inv_vat = Decimal('0.00')
    grr_line_specs: list[dict] = []

    for rit in ret_items:
        if not rit.product_id:
            raise ValidationError("كل سطر في المرتجع الحرّ يجب أن يشير إلى منتج.")
        label = product_display_name(rit.product)
        if getattr(rit.product, 'is_service', False):
            raise ValidationError(
                f"البند «{label}» خدمة: مرتجع الخدمة بلا فاتورة أصلية غير مدعوم — سجّل إشعاراً دائناً على المورد."
            )
        qty = Decimal(str(rit.quantity or 0)).quantize(QTY)
        if qty <= 0:
            raise ValidationError("كمية الإرجاع يجب أن تكون أكبر من صفر.")
        unit_price = Decimal(str(rit.unit_price or 0))
        if unit_price < 0:
            raise ValidationError("سعر الوحدة لا يمكن أن يكون سالباً.")
        vat_pct = Decimal(str(rit.vat_percent or 0)) if rit.is_taxable else Decimal('0')
        if vat_pct < 0 or vat_pct > Decimal('100'):
            raise ValidationError("نسبة الضريبة يجب أن تكون بين 0 و 100.")

        wh = _resolve_free_return_line_warehouse(
            locked_ret.tenant, rit.warehouse, item_label=label,
        )
        serials: list[str] = []
        if product_tracks_serials(rit.product):
            serials = normalize_serials(rit.serials, label=label)
            if not serials:
                logger.warning(
                    "Free return post rejected (missing serials): PURCHASE_RETURN:%s item=%s",
                    locked_ret.id, rit.id,
                )
                raise ValidationError(
                    f"البند «{label}» يتتبّع الأرقام التسلسلية — حدّد الأرقام التسلسلية المرتجعة."
                )
            units = whole_units(qty, label=label)
            if len(serials) != units:
                raise ValidationError(
                    f"البند «{label}»: عدد الأرقام التسلسلية ({len(serials)}) "
                    f"لا يطابق الكمية ({units})."
                )

        line_net = (qty * unit_price).quantize(DEC, rounding=ROUND_HALF_UP)
        line_vat = (
            (line_net * vat_pct / Decimal('100')).quantize(DEC, rounding=ROUND_HALF_UP)
            if vat_pct > 0 else Decimal('0.00')
        )
        inv_net = (inv_net + line_net).quantize(DEC, rounding=ROUND_HALF_UP)
        inv_vat = (inv_vat + line_vat).quantize(DEC, rounding=ROUND_HALF_UP)

        grr_line_specs.append({
            'product': rit.product,
            'warehouse': wh,
            'quantity': qty,
            'unit_clearing_cost': unit_price.quantize(QTY, rounding=ROUND_HALF_UP),
            'serials': serials,
        })

    gross = (inv_net + inv_vat).quantize(DEC, rounding=ROUND_HALF_UP)
    journal = None
    if gross > 0:
        ap_account = _resolve_ap_account(locked_ret.partner)
        lines_payload = [
            {
                'account': ap_account.id,
                'debit': gross,
                'credit': Decimal('0'),
                'partner': locked_ret.partner_id,
            },
        ]
        if inv_net > 0:
            gr_ir_acc = _resolve_gr_ir_account(locked_ret.tenant)
            lines_payload.append({
                'account': gr_ir_acc.id,
                'debit': Decimal('0'),
                'credit': inv_net,
                'partner': None,
            })
        if inv_vat > 0:
            vat_acc = resolve_purchase_vat_input_account(locked_ret.tenant)
            if vat_acc is None:
                raise ValidationError("لم يُعثر على حساب ضريبة المدخلات (1105).")
            lines_payload.append({
                'account': vat_acc.id,
                'debit': Decimal('0'),
                'credit': inv_vat,
                'partner': None,
            })
        journal = post_journal(
            tenant_id=locked_ret.tenant_id,
            transaction_date=return_date,
            reference_type='PURCHASE_RETURN',
            reference_id=locked_ret.id,
            description=f"مرتجع شراء {locked_ret.invoice_number} | {locked_ret.partner.name}"[:500],
            lines_data=lines_payload,
            currency=locked_ret.currency,
            exchange_rate=Decimal('1'),
            user=user_obj,
            idempotent=False,
        )

    create_and_post_auto_grr_for_free_return(
        locked_ret=locked_ret,
        line_specs=grr_line_specs,
        return_date=return_date,
        user=user_obj,
    )

    locked_ret.subtotal = inv_net
    locked_ret.tax_amount = inv_vat
    locked_ret.grand_total = gross
    locked_ret.is_posted = True
    locked_ret.journal = journal
    locked_ret.status = 'completed'
    locked_ret.save(update_fields=[
        'subtotal', 'tax_amount', 'grand_total', 'is_posted', 'journal', 'status',
    ])
    invoice.subtotal = locked_ret.subtotal
    invoice.tax_amount = locked_ret.tax_amount
    invoice.grand_total = locked_ret.grand_total
    invoice.is_posted = locked_ret.is_posted
    invoice.journal = locked_ret.journal
    invoice.status = locked_ret.status
    invoice.ship_goods_on_post = locked_ret.ship_goods_on_post

    logger.info(
        "Purchase return posted (free invoice mode): PURCHASE_RETURN:%s",
        locked_ret.id,
    )
    return locked_ret


def _auto_allocate_invoice_return(locked_ret, original):
    """تخصيص مرتجع الفاتورة تلقائياً على رصيد الأصلية المفتوح (min(قيمة المرتجع، المتبقّي))."""
    from .models import PurchaseInvoice, PurchaseReturnAllocation

    if (
        locked_ret.return_mode != PurchaseInvoice.RETURN_MODE_INVOICE
        or not locked_ret.original_invoice_id
        or original is None
    ):
        return None
    if locked_ret.original_invoice_id != original.id:
        raise ValidationError("المرتجع لا يتبع الفاتورة الأصلية المحدّدة.")
    if locked_ret.tenant_id != original.tenant_id:
        raise ValidationError("شركة المرتجع لا تطابق شركة الفاتورة الأصلية.")
    if locked_ret.partner_id != original.partner_id:
        raise ValidationError("مورد المرتجع لا يطابق مورد الفاتورة الأصلية.")
    if not original.is_posted or original.is_return:
        raise ValidationError("الفاتورة الأصلية غير صالحة لتخصيص المرتجع.")
    if locked_ret.currency_id != original.currency_id:
        raise ValidationError("عملة المرتجع لا تطابق عملة الفاتورة الأصلية.")

    original._payment_summary_cache = None
    remaining = Decimal(
        str(purchase_invoice_payment_summary(original)["remaining_balance"])
    ).quantize(DEC)
    ret_total = Decimal(str(locked_ret.grand_total or 0)).quantize(DEC)
    amount = min(ret_total, remaining).quantize(DEC)
    if amount <= Decimal("0.00"):
        return None

    rate = _invoice_effective_exchange_rate(original)
    amount_base = (amount * rate).quantize(DEC, rounding=ROUND_HALF_UP)
    alloc = PurchaseReturnAllocation.objects.create(
        tenant_id=original.tenant_id,
        purchase_return=locked_ret,
        invoice=original,
        amount=amount,
        amount_base=amount_base,
    )
    original._payment_summary_cache = None
    logger.info(
        "Purchase return auto-allocated: PURCHASE_RETURN:%s PURCHASE_INVOICE:%s amount=%s amount_base=%s",
        locked_ret.id, original.id, amount, amount_base,
    )
    return alloc


def _post_invoice_mode_return(invoice, *, user=None):
    """ترحيل مرتجع فاتورة (`return_mode='invoice'`) — مع إخراج تلقائي عند الحاجة.

    يشمل المحلية بأصلٍ والحرّة المحلية، والدولية المؤهَّلة (سعر فعلي = 1 + وسيط 2110 + حصص مورد
    مجمّدة على بنود الأصل + لا مرتجع قديم مرحّل). سطر المرتجع الدولي يخزّن ما عكسه من حصّة المورد
    (`posted_supplier_base` و`posted_supplier_amount_currency`) ليطرحه الحساب
    التراكمي لاحقاً ويمسحه إلغاء الترحيل.
    """
    from accounting.services import post_journal, validate_fiscal_period
    from logistics.domain.goods_returns import create_and_post_auto_grrs_for_excess
    from .models import PurchaseInvoice

    return_date = invoice.invoice_date or timezone.localdate()
    user_obj = user if user and not getattr(user, 'is_anonymous', False) else None

    with transaction.atomic():
        validate_fiscal_period(invoice.tenant_id, return_date)

        original, orig_items_by_id, locked_ret = _lock_invoice_return_context(
            tenant_id=invoice.tenant_id,
            original_id=invoice.original_invoice_id,
            return_id=invoice.pk,
        )
        if locked_ret is None:
            raise ValidationError("المرتجع غير موجود.")
        if locked_ret.is_posted:
            raise ValidationError("المرتجع مرحّل مسبقاً.")

        if not locked_ret.original_invoice_id:
            return _post_free_invoice_mode_return(
                locked_ret, invoice, return_date=return_date, user_obj=user_obj,
            )

        if original is None:
            raise ValidationError("الفاتورة الأصلية غير موجودة.")

        _assert_invoice_return_original_and_supplier(original, locked_ret.partner_id)

        is_intl = _is_international_return(original)
        if original.invoice_type not in (
            PurchaseInvoice.INVOICE_TYPE_LOCAL,
            PurchaseInvoice.INVOICE_TYPE_INTERNATIONAL,
        ):
            raise ValidationError(
                "نوع الفاتورة الأصلية غير مدعوم في مرتجع الفاتورة: مرتجع الفاتورة للفواتير المحلية "
                "والدولية وحدها؛ أنشئ المرتجع بلا ربطٍ بفاتورة أصلية."
            )
        if is_intl and not _international_invoice_mode_eligible(original):
            raise ValidationError(
                "الفاتورة الدولية التي لم تمرّ بوسيط الاستلام (2110)، أو سعر صرفها ≠ 1، "
                "أو رُحّلت قبل تجميد حصص المورد، أو عليها مرتجع قديم مرحّل، "
                "تُرجَع بالمسار القديم: احذف مسودّة المرتجع وأنشئها من جديد فتُنشأ بالمسار القديم."
            )

        _assert_invoice_return_local_base_currency(original)

        effective_ship = resolve_ship_goods_on_post(
            locked_ret.tenant, requested=None, stored=locked_ret.ship_goods_on_post,
        )
        if locked_ret.ship_goods_on_post != effective_ship:
            locked_ret.ship_goods_on_post = effective_ship
            locked_ret.save(update_fields=['ship_goods_on_post'])

        ret_items = list(locked_ret.items.select_related('product').order_by('id'))
        if not ret_items:
            raise ValidationError("المرتجع بلا بنود.")

        r_by_orig_id: dict[int, Decimal] = {}
        for rit in ret_items:
            if not rit.return_of_item_id or rit.return_of_item_id not in orig_items_by_id:
                raise ValidationError("سطر المرتجع غير مربوط ببندٍ صالح من الفاتورة الأصلية.")
            qty = Decimal(str(rit.quantity or 0)).quantize(QTY)
            if qty <= 0:
                raise ValidationError("كمية الإرجاع يجب أن تكون أكبر من صفر.")
            r_by_orig_id[rit.return_of_item_id] = (
                r_by_orig_id.get(rit.return_of_item_id, Decimal('0')) + qty
            ).quantize(QTY)

        involved_items = [orig_items_by_id[iid] for iid in r_by_orig_id]
        _assert_invoice_return_basis_valid(original, involved_items)
        supplier_row = None
        if is_intl:
            supplier_row = _assert_international_supplier_shares_valid(original, involved_items)
        else:
            _assert_no_capitalized_goods_charges(original, orig_items_by_id, involved_items)
        extra_legacy_c = _unbackfilled_legacy_returned_by_item(
            original, list(orig_items_by_id.values()),
        )

        excess_by_orig_id: dict[int, Decimal] = {}
        for iid, req_qty in r_by_orig_id.items():
            orig = orig_items_by_id[iid]
            _assert_invoice_return_availability(
                orig,
                req_qty,
                extra_returned=extra_legacy_c.get(iid, Decimal('0')),
                allow_received_excess=effective_ship,
                doc_ref=f"PURCHASE_RETURN:{locked_ret.id}",
            )
            q = Decimal(str(orig.quantity or 0)).quantize(QTY)
            r_recv = Decimal(str(orig.received_quantity or 0)).quantize(QTY)
            c_prev = (
                Decimal(str(orig.returned_quantity or 0))
                + extra_legacy_c.get(iid, Decimal('0'))
            ).quantize(QTY)
            u = (q - c_prev - r_recv).quantize(QTY)
            excess = (req_qty - u).quantize(QTY)
            if excess > 0:
                excess_by_orig_id[iid] = excess

        if excess_by_orig_id:
            create_and_post_auto_grrs_for_excess(
                locked_ret=locked_ret,
                original=original,
                orig_items_by_id=orig_items_by_id,
                excess_by_orig_id=excess_by_orig_id,
                return_date=return_date,
                user=user_obj,
            )

        # بعد الإخراج التلقائي صار R أقلّ؛ حارس U يُفحص مجدداً بصرامة قبل قيد الفاتورة
        for iid, req_qty in r_by_orig_id.items():
            _assert_invoice_return_availability(
                orig_items_by_id[iid],
                req_qty,
                extra_returned=extra_legacy_c.get(iid, Decimal('0')),
                allow_received_excess=False,
                doc_ref=f"PURCHASE_RETURN:{locked_ret.id}",
            )

        c_running = {
            iid: Decimal(str(orig_items_by_id[iid].returned_quantity or 0)).quantize(QTY)
            for iid in r_by_orig_id
        }
        e_net_running = {
            iid: Decimal(str(orig_items_by_id[iid].returned_net_base or 0)).quantize(DEC)
            for iid in r_by_orig_id
        }
        e_tax_running = {
            iid: Decimal(str(orig_items_by_id[iid].returned_tax_base or 0)).quantize(DEC)
            for iid in r_by_orig_id
        }
        e_clr_running = {
            iid: Decimal(str(orig_items_by_id[iid].returned_clearing_base or 0)).quantize(DEC)
            for iid in r_by_orig_id
        }
        # ما عكسه المرحَّل سابقاً من حصّة المورد (مخزَّن على أسطر المرتجعات)، يُحمل جارياً داخل المرتجع
        sup_running: dict[int, tuple[Decimal, Decimal | None]] = {}
        if is_intl:
            prev_sup_by_item = _previous_supplier_reversal_by_item(
                original.tenant_id, r_by_orig_id.keys(), exclude_return_id=locked_ret.pk,
            )
            sup_running = {
                iid: prev_sup_by_item.get(iid, (Decimal('0.00'), None))
                for iid in r_by_orig_id
            }

        account_credits_base: dict[int, Decimal] = {}
        total_tax_base = Decimal('0.00')
        total_sup_rev = Decimal('0.00')
        total_ac_rev: Decimal | None = None
        for rit in ret_items:
            orig = orig_items_by_id[rit.return_of_item_id]
            r = Decimal(str(rit.quantity or 0)).quantize(QTY)
            c_prev_item = c_running[orig.id]
            rev = _compute_cumulative_item_reversal(
                orig,
                r,
                c_prev=c_prev_item,
                e_net_prev=e_net_running[orig.id],
                e_tax_prev=e_tax_running[orig.id],
                e_clr_prev=e_clr_running[orig.id],
            )
            # حارس: عكسٌ سالب لا يُستبعد من القيد بصمت مع تقديم returned_* — يُرفض الترحيل كله.
            if any(rev[k] < Decimal('0.00') for k in ('net_rev', 'tax_rev', 'clr_rev')):
                raise ValidationError(
                    f"البند «{orig.name}»: عكسٌ سالب في أساس الترحيل؛ تعذّر ترحيل المرتجع."
                )
            sup_rev = None
            ac_rev = None
            if is_intl:
                prev_sup, prev_ac = sup_running[orig.id]
                sup_rev, ac_rev = _compute_cumulative_item_supplier_reversal(
                    orig, c_new=rev['c_new'], prev_sup=prev_sup, prev_ac=prev_ac,
                )
                if sup_rev < Decimal('0.00') or (ac_rev is not None and ac_rev < Decimal('0.00')):
                    raise ValidationError(
                        f"البند «{orig.name}»: عكسٌ سالب في أساس المورد؛ تعذّر ترحيل المرتجع."
                    )
                total_sup_rev = (total_sup_rev + sup_rev).quantize(DEC)
                if ac_rev is not None:
                    total_ac_rev = (
                        (total_ac_rev if total_ac_rev is not None else Decimal('0.00')) + ac_rev
                    ).quantize(DEC)
                sup_running[orig.id] = (
                    (prev_sup + sup_rev).quantize(DEC),
                    (
                        ((prev_ac or Decimal('0.00')) + ac_rev).quantize(DEC)
                        if ac_rev is not None else prev_ac
                    ),
                )

            c_running[orig.id] = rev['c_new']
            e_net_running[orig.id] = rev['new_e_net']
            e_tax_running[orig.id] = rev['new_e_tax']
            e_clr_running[orig.id] = rev['new_e_clr']

            # نحفظ ما عكسه كل سطر مرتجع ليطرحه الإلغاء بدقّة حتى عند إلغاء مرتجعٍ أوسط
            rit.posted_account_id = orig.posted_account_id
            rit.posted_net_base = rev['net_rev']
            rit.posted_tax_base = rev['tax_rev']
            rit.posted_clearing_base = rev['clr_rev']
            # وللدولية: حصّة المورد التي عكسها السطر، فيُحسب منها السابق للمرتجع التالي
            rit.posted_supplier_base = sup_rev
            rit.posted_supplier_amount_currency = ac_rev
            rit.save(update_fields=[
                'posted_account', 'posted_net_base', 'posted_tax_base', 'posted_clearing_base',
                'posted_supplier_base', 'posted_supplier_amount_currency',
            ])

            acc_rev = rev['acc_rev']
            if acc_rev > 0:
                account_credits_base[orig.posted_account_id] = (
                    account_credits_base.get(orig.posted_account_id, Decimal('0.00')) + acc_rev
                ).quantize(DEC)
            total_tax_base = (total_tax_base + rev['tax_rev']).quantize(DEC)

        credit_lines: list[dict] = []
        for acc_id, amt_base in account_credits_base.items():
            amt_nom = amt_base.quantize(DEC)
            if amt_nom > 0:
                credit_lines.append({
                    'account': acc_id,
                    'debit': Decimal('0'),
                    'credit': amt_nom,
                    'partner': None,
                })

        tax_nom = total_tax_base.quantize(DEC)
        if tax_nom > 0:
            vat_acc = resolve_purchase_vat_input_account(original.tenant)
            if vat_acc is None:
                raise ValidationError("لم يُعثر على حساب ضريبة المدخلات (1105).")
            credit_lines.append({
                'account': vat_acc.id,
                'debit': Decimal('0'),
                'credit': tax_nom,
                'partner': None,
            })

        if is_intl:
            credits_sum = sum((l['credit'] for l in credit_lines), Decimal('0.00')).quantize(DEC)
            ap_nom = total_sup_rev.quantize(DEC)
            lines_payload: list[dict] = []
            if ap_nom > 0:
                ap_account = _resolve_ap_account(locked_ret.partner)
                ap_line = {
                    'account': ap_account.id,
                    'debit': ap_nom,
                    'credit': Decimal('0'),
                    'partner': locked_ret.partner_id,
                }
                if total_ac_rev is not None and total_ac_rev != Decimal('0.00'):
                    ap_line['amount_currency'] = total_ac_rev
                    ap_line['currency_code'] = (
                        (supplier_row or {}).get('currency_code') or ''
                    ).strip().upper()
                lines_payload.append(ap_line)
            lines_payload.extend(credit_lines)
            diff = (ap_nom - credits_sum).quantize(DEC)
            if diff != Decimal('0.00'):
                variance_acc_id = _resolve_price_variance_account_id(locked_ret.tenant)
                if diff > Decimal('0.00'):
                    lines_payload.append({
                        'account': variance_acc_id,
                        'debit': Decimal('0'),
                        'credit': diff,
                        'partner': None,
                    })
                else:
                    lines_payload.append({
                        'account': variance_acc_id,
                        'debit': (-diff).quantize(DEC),
                        'credit': Decimal('0'),
                        'partner': None,
                    })
        else:
            ap_nom = sum((l['credit'] for l in credit_lines), Decimal('0.00')).quantize(DEC)
            lines_payload = []
            if ap_nom > 0:
                ap_account = _resolve_ap_account(locked_ret.partner)
                lines_payload = [
                    {
                        'account': ap_account.id,
                        'debit': ap_nom,
                        'credit': Decimal('0'),
                        'partner': locked_ret.partner_id,
                    },
                    *credit_lines,
                ]

        journal = None
        if lines_payload:
            total_debit = sum(
                (Decimal(str(l.get('debit') or 0)) for l in lines_payload), Decimal('0.00'),
            ).quantize(DEC)
            total_credit = sum(
                (Decimal(str(l.get('credit') or 0)) for l in lines_payload), Decimal('0.00'),
            ).quantize(DEC)
            if total_debit != total_credit:
                raise ValidationError(
                    f"قيد مرتجع الفاتورة غير متوازن (مدين={total_debit}، دائن={total_credit}). "
                    "لم يُرحَّل شيء؛ راجع حصص المورد المجمّدة على الفاتورة الأصلية "
                    f"(ألغِ ترحيلها وأعد ترحيلها) أو تواصل مع الدعم برقم المرتجع {locked_ret.invoice_number}."
                )
            journal = post_journal(
                tenant_id=locked_ret.tenant_id,
                transaction_date=return_date,
                reference_type='PURCHASE_RETURN',
                reference_id=locked_ret.id,
                description=f"مرتجع شراء {locked_ret.invoice_number} | {locked_ret.partner.name}"[:500],
                lines_data=lines_payload,
                currency=original.currency,
                exchange_rate=Decimal('1'),
                user=user_obj,
                idempotent=False,
            )

        for orig_id in r_by_orig_id:
            orig = orig_items_by_id[orig_id]
            orig.returned_quantity = c_running[orig_id]
            orig.returned_net_base = e_net_running[orig_id]
            orig.returned_tax_base = e_tax_running[orig_id]
            orig.returned_clearing_base = e_clr_running[orig_id]
            q = Decimal(str(orig.quantity or 0)).quantize(QTY)
            r_recv = Decimal(str(orig.received_quantity or 0)).quantize(QTY)
            if r_recv > (q - orig.returned_quantity).quantize(QTY):
                raise ValidationError(
                    f"انتهاك ثابت الكميات R ≤ Q − C للبند «{orig.name}»."
                )
            orig.save(update_fields=[
                'returned_quantity',
                'returned_net_base',
                'returned_tax_base',
                'returned_clearing_base',
            ])

        refresh_purchase_receipt_status(original)

        net_nom = (ap_nom - tax_nom).quantize(DEC)
        locked_ret.subtotal = net_nom
        locked_ret.tax_amount = tax_nom
        locked_ret.grand_total = ap_nom
        locked_ret.is_posted = True
        locked_ret.journal = journal
        locked_ret.status = 'completed'
        locked_ret.save(update_fields=[
            'subtotal', 'tax_amount', 'grand_total', 'is_posted', 'journal', 'status',
        ])
        _auto_allocate_invoice_return(locked_ret, original)
        invoice.subtotal = locked_ret.subtotal
        invoice.tax_amount = locked_ret.tax_amount
        invoice.grand_total = locked_ret.grand_total
        invoice.is_posted = locked_ret.is_posted
        invoice.journal = locked_ret.journal
        invoice.status = locked_ret.status

    logger.info(
        "Purchase return posted (invoice mode): PURCHASE_RETURN:%s PURCHASE_INVOICE:%s",
        locked_ret.id, original.id,
    )
    return locked_ret


def unpost_purchase_return(invoice, *, user=None) -> dict:
    """إلغاء ترحيل مرتجع فاتورة (`return_mode='invoice'`): يعكس الفاتورة أولاً ثم يلغي الـGRR التلقائية."""
    from accounting.services import assert_dates_open_for_unpost, unpost_document
    from logistics import purchase_return_basis as prb
    from logistics.domain.goods_returns import _void_goods_return_core
    from sales.models import CustomerPayment, PartyRefundAllocation
    from .models import GoodsReturn, PurchaseInvoice, PurchaseReturnAllocation

    user_obj = user if user and not getattr(user, 'is_anonymous', False) else None

    with transaction.atomic():
        # ترتيب الأقفال العامّ: سند الاسترداد CustomerPayment ← PurchaseInvoice (الأصل ثم المرتجع)
        pre_refund_ids = sorted(set(
            PartyRefundAllocation.objects
            .filter(tenant_id=invoice.tenant_id, source_purchase_return_id=invoice.pk)
            .values_list('refund_id', flat=True)
        ))
        if pre_refund_ids:
            list(
                CustomerPayment.objects.select_for_update()
                .filter(tenant_id=invoice.tenant_id, id__in=pre_refund_ids)
                .order_by('id')
            )

        original, orig_items_by_id, locked_ret = _lock_invoice_return_context(
            tenant_id=invoice.tenant_id,
            original_id=invoice.original_invoice_id,
            return_id=invoice.pk,
        )
        if locked_ret is None or not getattr(locked_ret, 'is_return', False):
            raise ValidationError("هذه ليست فاتورة مرتجع شراء.")
        if locked_ret.return_mode != PurchaseInvoice.RETURN_MODE_INVOICE:
            raise ValidationError("إلغاء هذا المسار يخصّ مرتجع الفاتورة فقط.")
        if not locked_ret.is_posted:
            raise ValidationError("المرتجع غير مرحّل.")

        ret_items = list(locked_ret.items.order_by('id'))
        if locked_ret.original_invoice_id is not None:
            # كل سطر يجب أن يطابق بنداً في الأصل قبل أي كتابة، وإلا حُذف القيد وبقي أساس العكس قائماً.
            for rit in ret_items:
                if not rit.return_of_item_id or rit.return_of_item_id not in orig_items_by_id:
                    raise ValidationError(
                        f"سطر المرتجع «{rit.name}» لا يطابق بنداً في الفاتورة الأصلية؛ "
                        "لا يمكن إلغاء الترحيل."
                    )

        guard_purchase_invoice_payments_before_unpost(locked_ret)

        refund_rows = list(
            PartyRefundAllocation.objects.select_for_update()
            .filter(tenant_id=locked_ret.tenant_id, source_purchase_return=locked_ret)
            .order_by('id')
        )
        blocking_refund_ids = sorted({r.refund_id for r in refund_rows})
        other_alloc_qs = PurchaseReturnAllocation.objects.select_for_update().filter(
            tenant_id=locked_ret.tenant_id,
            purchase_return=locked_ret,
        )
        if locked_ret.original_invoice_id is not None:
            other_alloc_qs = other_alloc_qs.exclude(invoice_id=locked_ret.original_invoice_id)
        other_invoice_ids = list(other_alloc_qs.order_by('id').values_list('invoice_id', flat=True))

        blockers: list[str] = []
        blocker_links: list[dict] = []
        if blocking_refund_ids:
            refund_nums = "، ".join(f"#{rid}" for rid in blocking_refund_ids)
            blockers.append(f"احذف الاسترداد {refund_nums} أولاً.")
            for rid in blocking_refund_ids:
                _add_blocker_link(
                    blocker_links, "CUSTOMER_PAYMENT", rid, f"استرداد #{rid}"
                )
        if other_invoice_ids:
            other_invoice_rows = list(
                PurchaseInvoice.objects.filter(
                    tenant_id=locked_ret.tenant_id,
                    pk__in=other_invoice_ids,
                )
                .order_by('id')
                .values_list('id', 'invoice_number')
            )
            inv_nums = "، ".join(num for _id, num in other_invoice_rows)
            blockers.append(f"احذف تخصيص المرتجع على الفاتورة {inv_nums} أولاً.")
            for inv_id, inv_num in other_invoice_rows:
                _add_blocker_link(
                    blocker_links, "PURCHASE_INVOICE", inv_id, inv_num
                )
        if blockers:
            logger.warning(
                "Purchase return unpost blocked: PURCHASE_RETURN:%s refunds=%s other_allocs=%s",
                locked_ret.id, blocking_refund_ids, other_invoice_ids,
            )
            raise UnpostBlockedError(" ".join(blockers), blocker_links)

        if not locked_ret.journal_id and locked_ret.invoice_date:
            assert_dates_open_for_unpost(
                locked_ret.tenant_id,
                {locked_ret.invoice_date},
                f"مرتجع شراء {locked_ret.invoice_number}",
            )

        # 1) أولاً: عكس مرتجع الفاتورة (القيد، C −= qty، أساس العكس) قبل إلغاء الـGRR
        # التلقائي كي لا يسقط فحص R + C ≤ Q.
        result = unpost_document(
            tenant_id=locked_ret.tenant_id,
            reference_id=locked_ret.pk,
            journal_reference_types=['PURCHASE_RETURN'],
            stock_reference_types=['PURCHASE_RETURN'],
            user=user_obj,
            document_label=f"مرتجع شراء {locked_ret.invoice_number}",
            recycle=True,
        )

        if locked_ret.original_invoice_id is not None:
            for rit in ret_items:
                orig = orig_items_by_id[rit.return_of_item_id]
                r_item = Decimal(str(rit.quantity or 0)).quantize(QTY)
                c_curr = Decimal(str(orig.returned_quantity or 0)).quantize(QTY)
                c_new = (c_curr - r_item).quantize(QTY)
                if c_new < Decimal('0'):
                    raise ValidationError(
                        f"تعارض في أساس العكس للبند «{orig.name}»؛ لا يمكن إلغاء الترحيل."
                    )
                q = Decimal(str(orig.quantity or 0)).quantize(QTY)
                for orig_fld, posted_fld in (
                    ('returned_net_base', 'posted_net_base'),
                    ('returned_tax_base', 'posted_tax_base'),
                    ('returned_clearing_base', 'posted_clearing_base'),
                ):
                    if getattr(rit, posted_fld) is not None:
                        rev_amt = Decimal(str(getattr(rit, posted_fld))).quantize(DEC)
                    else:
                        p_val = Decimal(str(getattr(orig, posted_fld) or 0)).quantize(DEC)
                        rev_amt = (
                            prb.already_reversed_basis(p_val, quantity=q, returned=c_curr)
                            - prb.already_reversed_basis(p_val, quantity=q, returned=c_new)
                        ).quantize(DEC)
                    e_curr = Decimal(str(getattr(orig, orig_fld) or 0)).quantize(DEC)
                    e_next = (e_curr - rev_amt).quantize(DEC)
                    if e_next < Decimal('0.00'):
                        raise ValidationError(
                            f"تعارض في أساس العكس للبند «{orig.name}»؛ لا يمكن إلغاء الترحيل."
                        )
                    setattr(orig, orig_fld, e_next)

                orig.returned_quantity = c_new
                r_recv = Decimal(str(orig.received_quantity or 0)).quantize(QTY)
                if r_recv > (q - orig.returned_quantity).quantize(QTY):
                    raise ValidationError(
                        f"انتهاك ثابت الكميات R ≤ Q − C للبند «{orig.name}»."
                    )
                orig.save(update_fields=[
                    'returned_quantity',
                    'returned_net_base',
                    'returned_tax_base',
                    'returned_clearing_base',
                ])

        prb.clear_posted_basis(locked_ret)
        if original is not None:
            refresh_purchase_receipt_status(original)

        locked_ret.is_posted = False
        locked_ret.journal = None
        locked_ret.status = 'draft'
        locked_ret.save(update_fields=['is_posted', 'journal', 'status'])

        if locked_ret.original_invoice_id is not None:
            deleted_count, _ = PurchaseReturnAllocation.objects.filter(
                tenant_id=locked_ret.tenant_id,
                purchase_return=locked_ret,
                invoice_id=locked_ret.original_invoice_id,
            ).delete()
            if original is not None:
                original._payment_summary_cache = None
            if deleted_count:
                logger.info(
                    "Purchase return auto-allocation deleted on unpost: PURCHASE_RETURN:%s PURCHASE_INVOICE:%s",
                    locked_ret.id, locked_ret.original_invoice_id,
                )

        # 2) ثانياً: إلغاء مرتجعات الإرسالية التلقائية المرتبطة (بحالة posted) عبر المسار الداخلي
        auto_grrs = list(
            GoodsReturn.objects.select_for_update()
            .filter(
                tenant_id=locked_ret.tenant_id,
                auto_created_by=locked_ret,
                status=GoodsReturn.STATUS_POSTED,
            )
            .order_by('id')
        )
        for grr in auto_grrs:
            _void_goods_return_core(
                grr,
                user=user_obj,
                allow_auto_created=True,
                invoice=original,
                items_by_id=orig_items_by_id,
            )

        invoice.is_posted = False
        invoice.journal = None
        invoice.status = 'draft'

    logger.info(
        "Purchase return unposted (invoice mode): PURCHASE_RETURN:%s PURCHASE_INVOICE:%s",
        locked_ret.id, original.id if original else None,
    )
    return result


def post_purchase_return(invoice, *, user=None):
    """ترحيل مرتجع شراء (مسودة):

    - لوضع الفاتورة (`return_mode='invoice'`): عبر `_post_invoice_mode_return` يعكس القيد
      التراكمي للمرتجع المرتبط بأصلٍ (المحلي، أو الدولي المؤهَّل: سعر فعلي = 1 ووسيط 2110 وحصص مورد
      مجمّدة ولا مرتجع قديم مرحّل)
      مع إنشاء وترحيل مرتجع إرسالية تلقائي (GRR) للكمية المستلَمة الزائدة عند تفعيل الإخراج،
      أو يرحّل المرتجع الحرّ المحلي عبر `_post_free_invoice_mode_return` مع GRR تلقائي لكامل كميته.
    - للمسار القديم (`legacy_combined`، وهو غير المؤهَّل، ومنه الدولي بسعر ≠ 1 أو المرحَّل قبل تجميد
      الحصص أو الذي عليه مرتجع قديم): يُخرج الكمية من المخزن (`RETURN_OUT`)
      ويُرحّل قيداً عكسياً للشراء (Dr ذمم المورد الإجمالي / Cr مخزون الصافي + Cr ض.مدخلات).
      ويُرفض ترحيل مسودّته على أصلٍ دولي عليه مرتجع فاتورة مرحّل.
    """
    import datetime
    import logging
    from decimal import Decimal as _D
    from inventory.serials import release_returned_purchase_serials
    from inventory.services import record_stock_movement
    from accounting.services import post_journal, validate_fiscal_period
    from .models import PurchaseInvoice

    logger = logging.getLogger(__name__)

    if not getattr(invoice, 'is_return', False):
        raise ValidationError("هذه ليست فاتورة مرتجع شراء.")
    if invoice.is_posted:
        raise ValidationError("المرتجع مرحّل مسبقاً.")

    # وضع الفاتورة يشمل المحلي بأصل (مع إخراج تلقائي عند الحاجة) والحرّ المحلي والدولي المؤهَّل
    # (سعر فعلي = 1 + وسيط 2110 + حصص مورد مجمّدة + لا مرتجع قديم مرحّل)؛ أمّا legacy_combined (الدولي
    # غير المؤهَّل: السعر ≠ 1 وما رُحّل قبل تجميد الحصص وما عليه مرتجع قديم، والحرّ بعملة أجنبية
    # وما قبل GR/IR) فيمرّ بالمسار القديم أدناه.
    if invoice.return_mode == PurchaseInvoice.RETURN_MODE_INVOICE:
        return _post_invoice_mode_return(invoice, user=user)

    tenant = invoice.tenant
    partner = invoice.partner
    return_date = invoice.invoice_date or timezone.localdate()
    base_factor = _D(str(invoice.exchange_rate or 1))

    with transaction.atomic():
        validate_fiscal_period(tenant.TenantID, return_date)

        # مسودّة قديمة أُنشئت قبل النشر: لا تجتمع مع مرتجع فاتورة مرحّل على أصلٍ دولي.
        # يُقفل الأصل أولاً (ترتيب الأقفال نفسه) كي لا يسبقه ترحيل مرتجع فاتورة متزامن.
        if invoice.original_invoice_id:
            locked_original = (
                PurchaseInvoice.objects.select_for_update()
                .filter(pk=invoice.original_invoice_id, tenant_id=tenant.TenantID)
                .first()
            )
            if _is_international_return(locked_original):
                _assert_no_invoice_return_on_international_original(locked_original)

        items = list(invoice.items.select_related('product').all())
        if not items:
            raise ValidationError("المرتجع بلا بنود.")

        # البضاعة تعود للمورد ⇒ وحداتها المُرقَّمة تخرج من المخزن معها، وإلا بقي
        # كرت المنتج يقول «في المخزن» عن وحدة غادرت. يسبق أي كتابة: وحدة مُباعة
        # منها تمنع الترحيل.
        release_returned_purchase_serials(invoice)

        inv_net = _D('0')
        inv_vat = _D('0')
        movements = []
        for it in items:
            qty = _D(str(it.quantity or 0))
            if qty <= 0:
                continue
            # الأسطر اسمية بعملة الفاتورة؛ `JournalLine.save` يحوّلها إلى العملة الأساسية مرّةً واحدة بسعر الرأس.
            line_net = (qty * _D(str(it.unit_price or 0))).quantize(DEC)
            vat_pct = _D(str(it.vat_percent or 0)) if it.is_taxable else _D('0')
            inv_net += line_net
            inv_vat += (line_net * vat_pct / _D('100')).quantize(DEC)

            prod = it.product
            if prod and not getattr(prod, 'is_service', False):
                mv = record_stock_movement(
                    product=prod,
                    movement_type='RETURN_OUT',
                    quantity=qty,
                    unit_cost=_D(str(prod.avg_cost or 0)),
                    reference_type='PURCHASE_RETURN',
                    reference_id=invoice.id,
                    partner=partner,
                    movement_date=return_date,
                    notes=f"مرتجع شراء {invoice.invoice_number}",
                    tenant=tenant,
                )
                movements.append(mv)

        gross = (inv_net + inv_vat).quantize(DEC)
        journal = None
        international = _is_international_return(invoice.original_invoice)
        if international and gross > 0:
            split = _international_return_split(
                invoice.original_invoice,
                sum((_D(str(it.quantity or 0)) * _D(str(it.unit_price or 0)) for it in items), _D('0')),
            )
            logger.info(
                "Purchase return #%s international split: supplier=%s inventory=%s vat=%s",
                invoice.id, split['supplier'], split['inventory'], split['vat'],
            )
            journal = post_journal(
                tenant_id=tenant.TenantID,
                transaction_date=return_date,
                reference_type='PURCHASE_RETURN',
                reference_id=invoice.id,
                description=f"مرتجع شراء {invoice.invoice_number} | {partner.name}"[:500],
                lines_data=split['lines'],
                currency=invoice.currency,
                exchange_rate=base_factor,
                user=user if user and not getattr(user, 'is_anonymous', False) else None,
                idempotent=False,
            )
            inv_net, inv_vat, gross = split['supplier'] - split['vat'], split['vat'], split['supplier']
        elif gross > 0:
            ap_account = _resolve_ap_account(partner)
            inventory_account = _resolve_inventory_account(tenant)
            # توجيه الـsubledger: سطر الذمم (الحساب الرقابي) وحده يَحمل المورد.
            lines_payload = [
                {'account': ap_account.id, 'debit': gross, 'credit': _D('0'),
                 'partner': partner.id},
                {'account': inventory_account.id, 'debit': _D('0'), 'credit': inv_net,
                 'partner': None},
            ]
            if inv_vat > 0:
                vat_acc = _resolve_vat_input_account(tenant)
                lines_payload.append({
                    'account': vat_acc.id, 'debit': _D('0'), 'credit': inv_vat,
                    'partner': None,
                })
            journal = post_journal(
                tenant_id=tenant.TenantID,
                transaction_date=return_date,
                reference_type='PURCHASE_RETURN',
                reference_id=invoice.id,
                description=f"مرتجع شراء {invoice.invoice_number} | {partner.name}"[:500],
                lines_data=lines_payload,
                currency=invoice.currency,
                exchange_rate=base_factor,
                user=user if user and not getattr(user, 'is_anonymous', False) else None,
                idempotent=False,
            )

        invoice.subtotal = inv_net
        invoice.tax_amount = inv_vat
        invoice.grand_total = gross
        invoice.is_posted = True
        invoice.journal = journal
        invoice.status = 'completed'
        invoice.save(update_fields=[
            'subtotal', 'tax_amount', 'grand_total', 'is_posted', 'journal', 'status',
        ])

    logger.info(
        "Purchase return #%s posted: %d movement(s), journal=%s, gross=%s",
        invoice.id, len(movements), journal.id if journal else None, gross,
    )
    return invoice


# ── PB-1: لوحة أسعار الاستيراد ──────────────────────────────────────────────
PRICE_BOARD_BASE_QUANT = Decimal("0.0001")


def price_board_base_currency():
    """عملة الأساس — نفس اختيار مسارات العروض (`IsBaseCurrency` وإلا أول عملة)."""
    from tenants.models import Currency

    return (
        Currency.objects.filter(IsBaseCurrency=True).first()
        or Currency.objects.order_by('CurrencyID').first()
    )


def price_board_base_value(unit_price, exchange_rate) -> Decimal:
    """قيمة الخلية بالعملة الأساسية = السعر × سعر صرف **عمودها**، مقرَّبةً إلى 4
    منازل. المصدر الوحيد لهذا الحساب — الخادم يحسبه والواجهة تعرضه فقط."""
    return (Decimal(str(unit_price)) * Decimal(str(exchange_rate))).quantize(
        PRICE_BOARD_BASE_QUANT, rounding=ROUND_HALF_UP,
    )


def resolve_price_board_rate(tenant_id, currency, offer_date=None):
    """سعر صرف عمودٍ إلى عملة الأساس، أو `None` حين لا سعرَ مسجَّلاً.

    الأساس = 1. غيرُه يُحسم من جدول الأسعار بتاريخ العرض (وإلا اليوم) **ولا
    يسقط إلى 1 أبداً**: عمودٌ أجنبي بسعر 1 يدخل المقارنة بقيمةٍ ملفَّقة فيبدو
    أرخص مما هو. المستدعي يحوّل `None` إلى 400 يطلب إدخال السعر يدوياً.
    """
    base = price_board_base_currency()
    if base is None or currency.pk == base.pk:
        return Decimal('1')
    from accounting.services import get_exchange_rate

    try:
        return get_exchange_rate(tenant_id, currency.pk, base.pk, offer_date)
    except ValidationError:
        return None


def touch_price_board(board):
    """يرفع `updated_at` للوحة بعد أيّ تعديلٍ في بنودها أو أعمدتها أو خلاياها —
    فالقائمة مرتّبةٌ به، ولوحةٌ عُمل عليها للتوّ يجب أن تصعد إلى أعلاها."""
    from logistics.models import PriceBoard

    PriceBoard.objects.filter(pk=board.pk).update(updated_at=timezone.now())


def _lock_price_board_top_seq(board, related):
    """يقفل صفّ اللوحة ويعيد أكبر `seq` في `related` (`items`/`suppliers`) —
    فلا تأخذ إضافتان متزامنتان الترقيمَ نفسه. يُستدعى داخل `transaction.atomic`."""
    from django.db.models import Max
    from logistics.models import PriceBoard

    PriceBoard.objects.select_for_update().filter(pk=board.pk).first()
    return getattr(board, related).aggregate(top=Max('seq'))['top'] or 0


def add_price_board_supplier(board, serializer):
    """يحفظ عمود مورّدٍ جديد (من مُسلسِلٍ صالح) بترقيمٍ يلحق بعد الأكبر."""
    with transaction.atomic():
        top = _lock_price_board_top_seq(board, 'suppliers')
        supplier = serializer.save(tenant_id=board.tenant_id, board=board, seq=top + 1)
    touch_price_board(board)
    return supplier


def add_price_board_items(board, entries):
    """يضيف بنوداً إلى لوحة ويعيد `(created, skipped_duplicates)`.

    المكرَّر = الاسم نفسه بعد `strip` و`casefold` داخل اللوحة وداخل الدفعة
    ذاتها (يُؤخذ الأول). `seq` يلحق بعد أكبر قيمةٍ حالية. القفل على صفّ اللوحة
    يمنع دفعتين متزامنتين من أخذ الترقيم نفسه.
    """
    from logistics.models import PriceBoardItem

    with transaction.atomic():
        seq = _lock_price_board_top_seq(board, 'items')
        existing = {
            name.strip().casefold()
            for name in board.items.values_list('name', flat=True)
        }
        created, skipped = [], 0
        for entry in entries:
            key = entry['name'].strip().casefold()
            if key in existing:
                skipped += 1
                continue
            existing.add(key)
            seq += 1
            created.append(PriceBoardItem.objects.create(
                tenant_id=board.tenant_id, board=board, seq=seq, **entry,
            ))
    if created:
        touch_price_board(board)
    return created, skipped
