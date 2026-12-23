"""
ترحيل فواتير المبيعات، حركة المخزون، وتحصيل العملاء.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q, Sum
from django.utils.timezone import localdate

from accounting.models import Account, ChequeMovement, JournalLine
from accounting.services import (
    convert_amount,
    create_audit_log,
    post_journal,
    resolve_forex_account,
    unpost_document,
    validate_fiscal_period,
    validate_journal_entry,
)
from inventory.cogs_method import FIXED_SNAPSHOT_METHODS, method_unit_cost
from inventory.models import COGS_METHOD_FIFO, Product, StockMovement
from inventory.serials import (
    consume_sales_serials,
    release_sales_serials,
    restore_returned_sales_serials,
)
from inventory.services import record_stock_movement
from partners.models import Partner, PartnerGroup
from accounting.api import ensure_partner_account
from tenants.models import Tenant

from sales.models import (
    CreditDebitNote,
    CustomerPayment,
    DeliveryOrder,
    DeliveryOrderLine,
    PaymentAllocation,
    SalesInvoice,
    SalesInvoiceLine,
    SalesSettings,
)

logger = logging.getLogger("sales.services")

DEC = Decimal("0.01")


def sales_return_open_credit(returns) -> dict[int, dict]:
    """الرصيد الدائن المفتوح لكل مرتجع بيع: إجماليه ناقص ما رُدّ نقداً وورقاً.

    النقد المسدِّد للمرتجع مصدره توزيعات سندات الرد المرحّلة، والورق مصدره
    حركات الإرجاع ذات القيد الفعّال. مصدرٌ واحد لكل مرتجع — مرتبطاً كان أم لا.
    """
    returns = [ret for ret in returns if ret.pk]
    if not returns:
        return {}
    return_ids = [ret.pk for ret in returns]

    cash_by_return: dict[int, Decimal] = defaultdict(lambda: Decimal("0.00"))
    for return_id, amount, amount_in_invoice_currency in PaymentAllocation.objects.filter(
        invoice_id__in=return_ids,
        payment__is_posted=True,
        payment__kind=CustomerPayment.KIND_REFUND,
    ).values_list("invoice_id", "amount", "amount_in_invoice_currency"):
        cash_by_return[return_id] += Decimal(str(
            amount_in_invoice_currency if amount_in_invoice_currency is not None else amount
        ))

    paper_by_return: dict[int, Decimal] = defaultdict(lambda: Decimal("0.00"))
    for return_id, amount in ChequeMovement.objects.filter(
        sales_return_id__in=return_ids,
        movement_type="return_to_customer",
        journal_id__isnull=False,
    ).values_list("sales_return_id", "cheque__amount"):
        paper_by_return[return_id] += Decimal(str(amount or 0))

    credits: dict[int, dict] = {}
    for ret in returns:
        # `amount_paid` هو المرآة التاريخية لتوزيعات النقد. التوزيعات المرحّلة
        # هي المصدر الأقوى، والسقوط للأكبر يحافظ على صفوف قديمة لم يبقَ صف
        # توزيعها من دون أن يجمع المبلغ نفسه مرتين.
        cash_refunded = max(
            cash_by_return[ret.pk], Decimal(str(ret.amount_paid or 0))
        ).quantize(DEC)
        paper_refunded = paper_by_return[ret.pk].quantize(DEC)
        credits[ret.pk] = {
            "cash_refunded": cash_refunded,
            "paper_refunded": paper_refunded,
            "open_credit": max(
                Decimal(str(ret.grand_total or 0)) - cash_refunded - paper_refunded,
                Decimal("0.00"),
            ).quantize(DEC),
        }
    return credits


def unapplied_sales_return_credits(tenant_id: int) -> list[tuple[SalesInvoice, Decimal]]:
    """مراجيع البيع المرحّلة التي لا تُطرح من أصل — ورصيدها الدائن المفتوح.

    مرتجعٌ بلا فاتورة أصلية، أو صفٌّ تاريخيّ بعملة تخالف أصله (الجديد يُرفض عند
    الإنشاء والترحيل). كلاهما رصيدٌ دائنٌ غير مطبَّق على فاتورة بعينها، فيظهر
    سالباً في أعمار الذمم كما في QuickBooks وOdoo بدل أن يختفي من التقرير.
    """
    returns = list(
        SalesInvoice.objects.filter(
            tenant_id=tenant_id,
            invoice_kind=SalesInvoice.INVOICE_KIND_SALE_RETURN,
            status=SalesInvoice.STATUS_POSTED,
        )
        .exclude(
            original_invoice__isnull=False,
            currency_id=F("original_invoice__currency_id"),
        )
        .select_related("customer")
    )
    credits = sales_return_open_credit(returns)
    return [
        (ret, credits[ret.pk]["open_credit"])
        for ret in returns
        if credits[ret.pk]["open_credit"] > 0
    ]


def linked_return_credit_summary(original_invoices) -> dict[int, dict]:
    """صافي تحصيل فواتير البيع بعد أرصدة مراجيعها المرتبطة المفتوحة.

    النقد المسدِّد للمرتجع مصدره توزيعات سندات الرد المرحّلة، والورق مصدره
    حركات الإرجاع ذات القيد الفعّال. لا يدخل مرتجع غير مرحّل أو مختلف العملة.
    """
    originals = [invoice for invoice in original_invoices if invoice.pk]
    if not originals:
        return {}

    originals_by_id = {invoice.pk: invoice for invoice in originals}
    summaries = {
        invoice.pk: {
            "collectible": max(
                Decimal(str(invoice.grand_total or 0))
                - Decimal(str(invoice.amount_paid or 0)),
                Decimal("0.00"),
            ).quantize(DEC),
            "open_return_credit": Decimal("0.00"),
            "returns": {},
        }
        for invoice in originals
    }

    returns = list(
        SalesInvoice.objects.filter(
            tenant_id__in={invoice.tenant_id for invoice in originals},
            original_invoice_id__in=originals_by_id,
            invoice_kind=SalesInvoice.INVOICE_KIND_SALE_RETURN,
            status=SalesInvoice.STATUS_POSTED,
        ).only(
            "id", "tenant_id", "original_invoice_id", "currency_id",
            "grand_total", "amount_paid",
        )
    )
    returns = [
        ret for ret in returns
        if ret.currency_id == originals_by_id[ret.original_invoice_id].currency_id
    ]
    credits = sales_return_open_credit(returns)

    for ret in returns:
        original_summary = summaries[ret.original_invoice_id]
        original_summary["returns"][ret.pk] = credits[ret.pk]
        original_summary["open_return_credit"] += credits[ret.pk]["open_credit"]

    for original_id, summary in summaries.items():
        summary["open_return_credit"] = summary["open_return_credit"].quantize(DEC)
        summary["collectible"] = max(
            summary["collectible"] - summary["open_return_credit"],
            Decimal("0.00"),
        ).quantize(DEC)
    return summaries



# المرحلة 3: مراجع عبر وحدات الحزمة (نفس الملف سابقاً) — الرسم البياني لا-دوري.
from .foundation import get_or_create_sales_settings, resolve_default_account
from .pricing import invoice_profits

def line_net(line: SalesInvoiceLine) -> Decimal:
    q = Decimal(str(line.quantity))
    p = Decimal(str(line.unit_price))
    d = Decimal(str(line.line_discount or 0))
    return (q * p - d).quantize(DEC)


def recalculate_invoice_amounts(invoice: SalesInvoice, lines: list[SalesInvoiceLine] | None = None) -> None:
    """يحدّث حقول الأسطر والفاتورة (بدون حفظ في قاعدة البيانات).
    M2-T1: supports discount_percent (per-invoice %) and prices_include_tax per-invoice override.
    """
    if lines is None:
        lines = list(invoice.lines.select_related("tax_rate"))
    sub = Decimal("0.00")
    pairs: list[tuple[SalesInvoiceLine, Decimal]] = []
    for line in lines:
        net = line_net(line)
        if invoice.prices_include_tax and line.tax_rate:
            rate = Decimal(str(line.tax_rate.rate))
            tax_inclusive = net / (Decimal("1") + rate / Decimal("100"))
            net = tax_inclusive.quantize(DEC)
        pairs.append((line, net))
        sub += net

    disc = Decimal(str(invoice.invoice_discount or 0))
    if sub > 0 and disc > sub:
        disc = sub

    # task11 R2-A1: الخصم النسبي يُوزَّع على الأسطر مثل الخصم المقطوع.
    # سابقاً كان يُطبّق على الترويسة فقط ⇒ الأسطر (وقيد الإيراد) أعلى من
    # الإجمالي ⇒ قيد غير متوازن يفشل ترحيله، والضريبة محسوبة قبل الخصم
    # النسبي (قاعدة VAT خاطئة). الآن: نسبة موحّدة = بعد الخصمين معاً،
    # والضريبة تُحسب بعد كل الخصومات.
    pct = Decimal(str(getattr(invoice, "discount_percent", 0) or 0))
    if pct < 0:
        pct = Decimal("0")
    if pct > 100:
        pct = Decimal("100")
    effective = (sub - disc) * (Decimal("100") - pct) / Decimal("100") if sub > 0 else Decimal("0")
    ratio = (effective / sub) if sub > 0 else Decimal(0)

    excl_sum = Decimal("0.00")
    tax_sum = Decimal("0.00")
    for line, orig_n in pairs:
        adj_net = (orig_n * ratio).quantize(DEC) if sub > 0 else Decimal("0.00")
        line.line_total_excl_tax = adj_net
        excl_sum += adj_net
        if line.tax_rate_id and line.tax_rate:
            t = (adj_net * Decimal(str(line.tax_rate.rate)) / Decimal("100")).quantize(DEC)
        else:
            t = Decimal("0.00")
        line.line_tax_amount = t
        tax_sum += t

    # الترويسة = مجموع الأسطر بالقرش — يضمن توازن القيد دائماً بلا انحراف تقريب
    invoice.subtotal_excl_tax = excl_sum.quantize(DEC)
    invoice.tax_amount = tax_sum.quantize(DEC)
    invoice.grand_total = (invoice.subtotal_excl_tax + invoice.tax_amount).quantize(DEC)


def _resolve_ar_account(invoice: SalesInvoice) -> Account:
    if invoice.accounts_receivable_account_id:
        return invoice.accounts_receivable_account
    p: Partner = invoice.customer
    # T-DEFACC: حساب الزبون نفسه في الشجرة أولاً. حساب المجموعة هو أب الذمم العام
    # (المدينون التجاريون) — استعماله كان يخلط كل الزبائن في حساب واحد فيضيع
    # كشف الحساب التفصيلي، مع أن للزبون حسابه المولَّد تحت الأب أصلاً.
    p = ensure_partner_account(p) or p
    if p.linked_account_id:
        return p.linked_account
    if p.group_id:
        g = PartnerGroup.objects.filter(pk=p.group_id).first()
        if g and g.account_receivable_id:
            return g.account_receivable
    # fallback إلى إعدادات المبيعات
    ss = SalesSettings.objects.filter(tenant_id=invoice.tenant_id).first()
    if ss and ss.default_ar_account_id:
        return ss.default_ar_account
    raise ValidationError(
        "لا يوجد حساب ذمم للعميل: عيّن مجموعة عملاء بذمم، أو حساب مرتبط بالعميل، "
        "أو حقل ذمم افتراضي في إعدادات المبيعات."
    )


def resolve_service_revenue_account(tenant_id: int) -> Account:
    """T-SERVICELINE: حساب «إيرادات الخدمات» — يُطابَق من الشجرة أو يُنشأ ويُثبَّت.

    كان بيع الخدمة يرتدّ إلى حساب إيراد **البضائع** متى كان الإعداد فارغاً (وهو
    حاله في كل شركة لم تُضبط يدوياً)، فيضيع الفصل الذي هو غرض بند الخدمة أصلاً.
    التثبيت على الإعدادات يمنع إنشاء حساب ثانٍ في المرة التالية.
    """
    ss = get_or_create_sales_settings(tenant_id)
    if ss.default_revenue_account_service_id:
        return ss.default_revenue_account_service

    account = resolve_default_account(
        tenant_id, ["4102"], "Revenue", "خدمات",
        allow_any_of_type=False, allow_parent=False,
    )
    if account is None:
        parent = (
            Account.objects.filter(
                tenant_id=tenant_id, account_type="Revenue", is_active=True,
            )
            .order_by("code")
            .first()
        )
        # get_or_create على (الشركة، الكود): كودٌ معطَّل بنفس الرقم موجود أصلاً
        # يُعاد استعماله بدل أن يصطدم بقيد التفرّد.
        account, created = Account.objects.get_or_create(
            tenant_id=tenant_id,
            code="4102",
            defaults={
                "name": "إيرادات الخدمات",
                "account_type": "Revenue",
                "is_active": True,
                "parent": parent.parent if parent else None,
            },
        )
        if created:
            logger.info(
                "sales.service_revenue_account.created tenant=%s account=%s",
                tenant_id, account.pk,
            )
    ss.default_revenue_account_service = account
    ss.save(update_fields=["default_revenue_account_service"])
    return account


def resolve_product_revenue_account(tenant_id: int) -> Account:
    """ISSUE #59: حساب «مبيعات المنتجات» — يُطابَق من الشجرة أو يُنشأ ويُثبَّت.

    نظير `resolve_service_revenue_account` على جانب المنتج: كان بيع البضاعة
    يرتدّ إلى أوّل حساب إيراد **بالكود** متى كان `default_revenue_account_product`
    فارغاً — وهو رأس شجرة الإيرادات «4» في دليل الحسابات المعياري (`'4' < '41'
    < '4101'`)، حسابٌ أب لا يصلح هدفاً للترحيل. التثبيت على الإعدادات يمنع
    إنشاء حساب ثانٍ في المرة التالية.
    """
    ss = get_or_create_sales_settings(tenant_id)
    if ss.default_revenue_account_product_id:
        return ss.default_revenue_account_product

    account = resolve_default_account(
        tenant_id, ["4101"], "Revenue", "مبيعات",
        allow_any_of_type=False, allow_parent=False,
    )
    if account is None:
        parent = (
            Account.objects.filter(
                tenant_id=tenant_id, account_type="Revenue", is_active=True,
            )
            .order_by("code")
            .first()
        )
        # get_or_create على (الشركة، الكود): كودٌ معطَّل بنفس الرقم موجود أصلاً
        # يُعاد استعماله بدل أن يصطدم بقيد التفرّد.
        account, created = Account.objects.get_or_create(
            tenant_id=tenant_id,
            code="4101",
            defaults={
                "name": "مبيعات المنتجات",
                "account_type": "Revenue",
                "is_active": True,
                "parent": parent.parent if parent else None,
            },
        )
        if created:
            logger.info(
                "sales.product_revenue_account.created tenant=%s account=%s",
                tenant_id, account.pk,
            )
    ss.default_revenue_account_product = account
    ss.save(update_fields=["default_revenue_account_product"])
    return account


def _default_revenue_account(tenant_id: int, *, is_service: bool = False) -> Account:
    """يفضّل الحساب من إعدادات المبيعات (منتج/خدمة)، وإلا يحلّه وينشئه.

    ISSUE #59 / T-SERVICELINE: كلا الجانبين له حسابه دائماً — لا ارتداد إلى
    حساب الآخر ولا إلى رأس شجرة الإيرادات.
    """
    if is_service:
        return resolve_service_revenue_account(tenant_id)
    return resolve_product_revenue_account(tenant_id)


def _resolve_revenue_account_for_line(invoice: SalesInvoice, line: SalesInvoiceLine) -> Account:
    p = line.product
    is_service = bool(getattr(p, "is_service", False))

    # ISSUE #78: تجاوز المنتج (`sale_account_override`) يسري على الخدمة أيضاً —
    # حسابات الأتعاب المزروعة مع قالب «مكتب محاسبة» (4103-4106) كانت ميتة لأن
    # هذا التجاوز وحده كان محروساً بـ`not is_service`. لا تُستدعى
    # `_resolve_line_account` كاملةً للخدمة: سلسلتها الداخلية (تصنيف ← إعدادات
    # ← 4101 مقطوع) منتجيّة الطابع وتُسقط الخدمة إلى حساب البضاعة بدل حساب
    # الخدمات العام. تجاوزا الفاتورة والتصنيف أدناه يبقيان محروسَين كما كانا.
    if is_service:
        if p.sale_account_override_id:
            return p.sale_account_override
    else:
        from inventory.services import _resolve_line_account
        try:
            return _resolve_line_account(p, 'revenue', tenant_id=invoice.tenant_id)
        except Exception:
            pass  # fall through to legacy resolution

    if invoice.revenue_account_id and not is_service:
        return invoice.revenue_account
    cat = getattr(p, "category", None)
    if cat and cat.revenue_account_id and not is_service:
        return cat.revenue_account
    return _default_revenue_account(invoice.tenant_id, is_service=is_service)


def _revenue_credit_journal_rows(invoice: SalesInvoice, lines: list[SalesInvoiceLine]) -> list[tuple[int, Decimal]]:
    """(account_id, مبلغ دائن) لمجموع الإيرادات، مع تفريق المنتج/الخدمة."""
    buckets: dict[int, Decimal] = defaultdict(Decimal)
    for line in lines:
        acc = _resolve_revenue_account_for_line(invoice, line)
        buckets[acc.id] += Decimal(str(line.line_total_excl_tax))
    return [(aid, amt.quantize(DEC)) for aid, amt in buckets.items() if amt > 0]


def _lock_products_for_lines(lines: list[SalesInvoiceLine]) -> dict[int, Product]:
    pids = list({l.product_id for l in lines})
    qs = list(
        Product.objects.select_for_update()
        .select_related(
            "category",
            "category__revenue_account",
            "category__cogs_account",
            "category__inventory_account",
        )
        .filter(pk__in=pids)
    )
    found = {p.id: p for p in qs}
    if len(found) != len(pids):
        raise ValidationError("بعض منتجات الفاتورة غير موجودة أو مكررة.")
    return found


def _build_cogs_journal_line_dicts(
    invoice: SalesInvoice,
    lines: list[SalesInvoiceLine],
    products_by_id: dict[int, Product],
    *,
    costs_by_product: dict[int, Decimal],
    cogs_by_product: dict[int, Decimal] | None = None,
    quantities: dict[int, Decimal] | None = None,
) -> list[dict]:
    """Dr COGS / Cr Inventory — قيمة المخزون من حركاته، وكلفة المبيعات من
    لقطة الطريقة إن وُجدت؛ والفرق يذهب إلى حساب الفروقات.

    `Product.avg_cost` صار تحت #137 (المرحلة 2) رقماً **مشتقّاً للعرض** —
    قيمة الطبقات المفتوحة ÷ كميّتها (`inventory.fifo.derived_avg_cost`) — لا
    مصدر كلفةٍ يُبنى عليه أي قيدٍ محاسبي. القراءة القديمة من هذا الحقل (qty ×
    avg) كانت تنحرف عن `StockMovement.total_cost` الفعلي كلّما عبرت البيعةُ
    طبقتين بسعرين مختلفين (متوسّطٌ مذاب لا كلفة الطبقات المستهلَكة فعلاً)، بل
    وتُنتج **صفراً كاذباً** إن استُهلكت كل الطبقات المفتوحة قبل هذا الاستدعاء
    (لا بضاعة متبقية ⇒ `derived_avg_cost` = 0) رغم أن البيعة الحالية لها كلفة
    حقيقية موجبة سجّلتها حركتها الخاصة — فيُسقطها الحارس القديم بصمت.

    `costs_by_product`: {معرّف المنتج ← مجموع `StockMovement.total_cost` الفعلي}
    من حركات المخزون التي أُنشئت **لهذا المستند تحديداً** (وزُوِّدت *قبل*
    استدعاء هذه الدالة — الترتيب الصحيح الآن: حركة المخزون أولاً، ثم قيدها).
    إلزاميٌّ بلا احتياطٍ إلى `avg_cost`: مستدعٍ لا يملك هذه الكلفة بعد يعني أن
    حركة المخزون لم تُنشأ بعد — خللٌ في ترتيب الاستدعاء يجب أن يُصلَح لا أن
    يُخفى بقيمة وهمية تُعيد نفس عطب الانحراف الصامت.

    `cogs_by_product` يحمل لقطة الطريقة؛ افتراضه قيمة المخزون نفسها.

    quantities: كمية بديلة لكل سطر (بمعرّف السطر) — يستعملها التسليم الجزئي كي
    تكون التكلفة على المُسلَّم فعلاً لا على كامل السطر. None = كامل الكمية.
    """
    # يعبّئ الحسابين الافتراضيين إن كانا فارغين بدل إسقاط الترحيل
    ss = get_or_create_sales_settings(invoice.tenant_id)
    fb_cogs = ss.default_cogs_account_id
    fb_inv = ss.default_inventory_account_id

    pair_totals: dict[tuple[int, int], list[Decimal]] = {}
    variance_total = Decimal("0")
    seen_products: set[int] = set()
    for line in lines:
        p = products_by_id[line.product_id]
        if getattr(p, 'is_service', False):
            continue
        qty = Decimal(str(
            line.quantity if quantities is None else quantities.get(line.id, 0)
        ))
        if qty <= 0:
            continue
        if line.product_id in seen_products:
            # كلفة هذا المنتج جُمعت بالفعل (من سطرٍ سابق لنفس المنتج) — دمجٌ
            # واحد لكل منتج، مطابقةً لتجميع حركات المخزون في `costs_by_product`.
            continue
        seen_products.add(line.product_id)
        amt = costs_by_product.get(line.product_id)
        if amt is None:
            raise ValidationError(
                f"المنتج «{p.sku}»: لا توجد كلفة مخزونٍ فعليّة مسجَّلة له في "
                f"هذا المستند — تأكد من إنشاء حركة المخزون قبل بناء قيد التكلفة."
            )
        amt = Decimal(str(amt)).quantize(DEC)
        cogs = Decimal(str((cogs_by_product or {}).get(line.product_id, amt))).quantize(DEC)
        if amt <= 0 and cogs <= 0:
            continue
        variance = amt - cogs
        if variance and not ss.cost_variance_account_id:
            raise ValidationError("عيّن حساب فروقات تكلفة المبيعات في إعدادات المبيعات.")
        variance_total += variance
        cat = p.category
        cogs_id = cat.cogs_account_id if cat and cat.cogs_account_id else fb_cogs
        inv_id = cat.inventory_account_id if cat and cat.inventory_account_id else fb_inv
        if not cogs_id or not inv_id:
            cname = cat.name if cat else "(بدون فئة)"
            raise ValidationError(
                f"المنتج «{p.sku}» — الفئة «{cname}»: عيّن حساب تكلفة المبيعات والمخزون في فئة المنتج "
                f"أو حسابات افتراضية في إعدادات المبيعات، أو عطّل خصم المخزون عند الترحيل."
            )
        totals = pair_totals.setdefault((cogs_id, inv_id), [Decimal("0"), Decimal("0")])
        totals[0] += cogs
        totals[1] += amt

    rows: list[dict] = []
    for (cid, iid), (cogs, amt) in pair_totals.items():
        if cogs > 0:
            rows.append({
                "account": cid, "partner": None, "debit": cogs,
                "credit": Decimal("0"),
                "description": f"تكلفة مبيعات — {invoice.invoice_number}",
            })
        if amt > 0:
            rows.append({
                "account": iid, "partner": None, "debit": Decimal("0"),
                "credit": amt,
                "description": f"تخفيض مخزون — {invoice.invoice_number}",
            })
    if variance_total:
        rows.append({
            "account": ss.cost_variance_account_id, "partner": None,
            "debit": max(variance_total, Decimal("0")),
            "credit": max(-variance_total, Decimal("0")),
            "description": f"فروقات تكلفة المبيعات — {invoice.invoice_number}",
        })
    return rows


def _loss_lines(
    invoice: SalesInvoice,
    lines: list[SalesInvoiceLine],
    products_by_id: dict[int, Product],
    *,
    method: str = COGS_METHOD_FIFO,
    as_of=None,
) -> list[tuple]:
    """W1: الأسطر المُباعة بخسارة — صافي إيراد السطر أقل من تكلفته المتوقَّعة.

    «صافي إيراد السطر» = `line.line_total_excl_tax` (بعد خصم السطر + توزيع خصم الفاتورة
    والنسبة، وتعديل السعر شامل الضريبة) — نفس أساس `invoice_profits` وقيد COGS. التكلفة =
    الكمية × التكلفة المتوقَّعة للطريقة (`method_unit_cost` لطرق `standard`/
    `last_purchase` بتاريخ `as_of`، أو `avg_cost` عند غياب سعر الطريقة أو لبقية
    الطرق). يفترض استدعاء `recalculate_invoice_amounts` مسبقاً (يملأ
    `line_total_excl_tax`). يعيد قائمة (line, product, revenue, cost) لكل سطر خاسر.
    """
    offenders: list[tuple] = []
    effective_as_of = as_of if as_of is not None else localdate()
    for line in lines:
        p = products_by_id.get(line.product_id)
        if p is None or getattr(p, "is_service", False):
            continue
        unit_cost = (
            method_unit_cost(product=p, method=method, as_of=effective_as_of)
            if method in FIXED_SNAPSHOT_METHODS
            else None
        )
        if unit_cost is None:
            unit_cost = p.avg_cost
        cost = (Decimal(str(line.quantity)) * Decimal(str(unit_cost or 0))).quantize(DEC)
        revenue = Decimal(str(line.line_total_excl_tax or 0)).quantize(DEC)
        if (revenue - cost) < 0:
            offenders.append((line, p, revenue, cost))
    return offenders


def guard_loss_invoice(
    invoice: SalesInvoice,
    lines: list[SalesInvoiceLine],
    products_by_id: dict[int, Product],
    *,
    stage: str,
) -> None:
    """W1: يرفض فاتورة بيع فيها **أي سطر** يُباع بخسارة (صافي البيع أقل من
    التكلفة المتوقَّعة لطريقة تكلفة المبيعات — السعر الثابت أو آخر شراء لـ
    `standard`/`last_purchase` مع السقوط لمتوسط التكلفة، أو متوسط التكلفة لبقية
    الطرق) بحسب `SalesSettings.loss_invoice_policy` — حتى لو كان إجمالي الفاتورة
    رابحاً. `stage` = `save` (الحفظ) أو `post` (الترحيل): `allow` لا يمنع شيئاً،
    `save_only` يمنع الترحيل وحده، `block` يمنعهما (القاعدة في
    `SalesSettings.policy_blocks`). المراجيع مُعفاة. يسمّي الأسطر المخالفة بالعربية
    (اسم المنتج + التكلفة مقابل صافي البيع) ويذكر الإعداد وخياره الحالي.
    """
    kind = invoice.invoice_kind or SalesInvoice.INVOICE_KIND_SALE
    if kind != SalesInvoice.INVOICE_KIND_SALE:
        return
    ss = SalesSettings.objects.filter(tenant_id=invoice.tenant_id).first()
    policy = ss.loss_invoice_policy if ss else SalesSettings.POLICY_ALLOW
    if not SalesSettings.policy_blocks(policy, stage):
        return
    method = ss.cogs_cost_method if ss else COGS_METHOD_FIFO
    offenders = _loss_lines(
        invoice, lines, products_by_id,
        method=method, as_of=invoice.invoice_date,
    )
    if not offenders:
        return
    detail = "؛ ".join(
        f"«{p.name_ar or p.name_en or p.sku}» (التكلفة {cost} أعلى من صافي البيع {revenue})"
        for (_line, p, revenue, cost) in offenders
    )
    logger.warning(
        "Blocked loss invoice %s at %s (policy=%s) — %d loss line(s): %s",
        invoice.invoice_number, stage, policy, len(offenders), detail,
    )
    action = "حفظ" if stage == SalesSettings.STAGE_SAVE else "ترحيل"
    raise ValidationError(
        f"لا يُسمح بـ{action} فاتورة تحتوي بنداً يُباع بخسارة: {detail}. "
        + SalesSettings.policy_refusal(SalesSettings.LOSS_INVOICE_SETTING_LABEL, policy)
        + " عدّل الأسعار أو غيّر الإعداد."
    )


def _partner_open_balance_excluding_invoice(partner: Partner, exclude_invoice_id: int | None) -> Decimal:
    """يجمع المتبقي على الفواتير بالعملة الأساسية (exchange_rate) لتجنّب خلط عملات مختلفة."""
    qs = SalesInvoice.objects.filter(
        customer=partner,
        status=SalesInvoice.STATUS_POSTED,
    )
    if exclude_invoice_id:
        qs = qs.exclude(pk=exclude_invoice_id)
    total = Decimal("0")
    for inv in qs:
        rate = Decimal(str(getattr(inv, "exchange_rate", 1) or 1))
        due = (Decimal(str(inv.grand_total or 0)) - Decimal(str(inv.amount_paid or 0))) * rate
        total += due.quantize(DEC)
    return total.quantize(DEC)


def _build_tax_buckets(lines: list[SalesInvoiceLine]) -> dict[int, Decimal]:
    """يجمع ضرائب الأسطر في دلاء (bucket) حسب حساب الضريبة.

    يرفض إنشاء دلو بمفتاح None — لأن ذلك يؤدي إلى سطر قيد بحساب غير صالح.
    إن وُجد سطر له tax_rate لكن بدون tax_account، يُرفع ValidationError لوقف الترحيل.
    كما يفحص أن اتجاه الـ TaxRate مناسب لفاتورة مبيعات (sales أو both).
    """
    buckets: dict[int, Decimal] = {}
    for line in lines:
        if not line.tax_rate_id or not line.tax_rate:
            continue
        amt = Decimal(str(line.line_tax_amount or 0))
        if amt <= 0:
            continue
        tr = line.tax_rate
        tid = tr.tax_account_id
        if not tid:
            raise ValidationError(
                f"سطر الفاتورة يستخدم ضريبة '{tr.code}' بدون حساب محاسبي مربوط. "
                f"اذهب إلى إعدادات الضرائب واربط tax_account بهذه النسبة."
            )
        # فحص اتجاه الضريبة — المبيعات تتطلب sales أو both
        direction = getattr(tr, 'direction', 'both') or 'both'
        if direction not in ('sales', 'both'):
            raise ValidationError(
                f"نسبة الضريبة '{tr.code}' اتجاهها '{direction}' — لا يمكن استخدامها في فاتورة مبيعات. "
                f"استخدم نسبة بـ direction='sales' أو 'both'."
            )
        # فحص نوع الحساب — ضريبة مبيعات يجب أن تكون التزاماً
        acc_type = getattr(tr.tax_account, 'account_type', None)
        if acc_type and acc_type != 'Liability':
            raise ValidationError(
                f"حساب ضريبة المبيعات '{tr.tax_account.code}' نوعه {acc_type} — "
                f"يجب أن يكون Liability (التزام لسلطة الضرائب)."
            )
        buckets[tid] = buckets.get(tid, Decimal("0")) + amt
    return buckets


# ─────────────────────────────────────────────────────────────────────────
# M2-T3 — Invoice-attached payment voucher (cash + cheques)
# ─────────────────────────────────────────────────────────────────────────

def resolve_cheques_under_collection_account(tenant_id: int) -> Account:
    """حساب «شيكات برسم التحصيل» للشركة — مصدر واحد لقيود الشيكات الواردة.

    يستهلكه ترحيل الفاتورة (شيكات مرفقة) وترحيل سند القبض (شيكات داخل السند)،
    فلا تختلف وجهة الشيك باختلاف الشاشة التي أُدخِل منها.

    الاحتياط لا يُخمّن بالكود وحده: في الشجرة الاحترافية 1106 =
    «دفعات مقدمة للموردين»، فقبولُه بالكود كان يُهبِط أموال الشيكات في حساب
    لا علاقة له بها. الشرط: اسم الحساب يذكر «شيكات» — وإلا فخطأ صريح.
    """
    ss = SalesSettings.objects.filter(tenant_id=tenant_id).first()
    uc_acc = ss.default_cheques_under_collection_account if ss else None
    if not uc_acc:
        # CHQ-2: «شيكات في المحفظة» (1109) صار موجوداً في كل شجرة يمرّ بها شيك
        # وارد، واسمه يحوي «شيكات» أيضاً — فمطابقة الاسم المفتوحة قد تعيده هنا
        # في شركة بلا 1107، فيقع قيد الإيداع (1107 ÷ 1109) بطرفيه على الحساب
        # نفسه: **متوازن**، فلا تكشفه موازنة ولا تأكيد رصيد. يُستثنى صراحةً كما
        # في `accounting/services/cheque_posting.py` (`_resolve_cheque_under_collection_account`).
        from accounting.services import CHEQUES_IN_HAND_CODE

        uc_acc = (
            Account.objects.filter(
                tenant_id=tenant_id,
                account_type="Asset",
                is_active=True,
                name__icontains="شيكات",
            )
            .exclude(code=CHEQUES_IN_HAND_CODE)
            .exclude(name__icontains="المحفظة")
            .order_by("code")
            .first()
        )
    if not uc_acc:
        # T-CHQ3/هـ: كان يُرفض الترحيل ويُطلب من المستخدم تعيين الحساب بنفسه،
        # فيقف عمله عند أول شيك في شركة شجرتها ناقصة. الحساب المعياري يُنشأ
        # من الكود، ويبقى قابلاً للتغيير من إعدادات المبيعات.
        from tenants.services import ensure_operational_account
        uc_acc = ensure_operational_account(
            ss.tenant if ss else Tenant.objects.get(pk=tenant_id), "1107")
    if not uc_acc:
        raise ValidationError(
            "توجد شيكات واردة لكن تعذّر إنشاء حساب «شيكات برسم التحصيل». "
            "عيّن `default_cheques_under_collection_account` في إعدادات المبيعات."
        )
    # يُثبَّت في الإعدادات كي يظهر للمالك ويغيّره إن أراد حساباً آخر.
    if ss and not ss.default_cheques_under_collection_account_id:
        ss.default_cheques_under_collection_account = uc_acc
        ss.save(update_fields=["default_cheques_under_collection_account"])
    return uc_acc


def resolve_cheques_payable_account(tenant_id: int) -> Account:
    """حساب «شيكات برسم الدفع» — مرآة حساب الشيكات الواردة للجانب الدائن.

    الشيك الصادر ليس نقداً خرج من الصندوق بل التزام حتى يُصرف، فيُدائَن حساب
    التزام مستقل. T-CHQ2: الحساب المبذور 2111 أولاً (مرآة 1107 للوارد) ثم
    مطابقة الاسم للشجرات القديمة، وبلا حساب مطابق يُرفض الترحيل صراحةً بدل
    تحميل الصندوق ما لم يخرج منه.
    """
    base = Account.objects.filter(
        tenant_id=tenant_id, account_type="Liability", is_active=True,
    )
    acc = (
        base.filter(code="2111").first()
        or base.filter(name__icontains="شيكات").order_by("code").first()
    )
    if not acc:
        # T-CHQ3/هـ: مرآة حساب الوارد — يُنشأ من الكود بدل ردّ المستخدم.
        from tenants.services import ensure_operational_account
        acc = ensure_operational_account(Tenant.objects.get(pk=tenant_id), "2111")
    if not acc:
        raise ValidationError(
            "يوجد شيك صادر لكن تعذّر إنشاء حساب «شيكات برسم الدفع»."
        )
    return acc


