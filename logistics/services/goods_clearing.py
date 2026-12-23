"""حساب GR/IR وفروقات الأسعار وتكلفة الاستلام والتوزيع ورصيد 2110 المفتوح."""

import logging
from decimal import Decimal

from django.core.exceptions import ValidationError

from accounting.models import Account

from .common import (
    GR_IR_ACCOUNT_CODE,
    GR_IR_ACCOUNT_NAME,
    PRICE_VARIANCE_ACCOUNT_CODE,
    PRICE_VARIANCE_ACCOUNT_NAME,
    DEC,
)
from .import_charges import import_invoice_capitalized_tax
from .purchase_settings import get_or_create_purchase_settings

logger = logging.getLogger(__name__)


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
    from ..models import PurchaseInvoice
    from ..payment_posting import invoice_journal_commission_ils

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
    from ..models import GoodsReturn, PurchaseInvoice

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
