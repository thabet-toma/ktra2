"""تحويلات العروض والطلبيات والفواتير، وتأكيد الطلبية، والطلب العام وعروض المورّدين."""

import logging
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction

from core.active_guard import assert_active_for_posting
from django.utils import timezone

from .common import DEC
from .purchase_settings import get_or_create_purchase_settings

logger = logging.getLogger(__name__)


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
