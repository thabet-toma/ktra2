"""ترحيل فواتير البيع وقيدها المحاسبي."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from accounting.models import Account
from accounting.services import (
    create_audit_log,
    post_journal,
    validate_fiscal_period,
)
from inventory.models import StockMovement
from inventory.serials import (
    assert_sales_return_serials_declared,
    assert_sales_serials_declared,
    consume_sales_serials,
    restore_returned_sales_serials,
)
from inventory.services import record_stock_movement
from core.active_guard import assert_active_for_posting
from core.hooks import SALE_POSTED, SALE_RETURN_POSTED, run_sale_event

from sales.models import (
    SalesInvoice,
    SalesInvoiceLine,
    SalesSettings,
)

from .numbering import guard_reserved_stock
from .customer_approval import assert_customer_approval_allows_post
from .calc import _build_cogs_journal_line_dicts, _build_tax_buckets, _lock_products_for_lines, _partner_open_balance_excluding_invoice, _resolve_ar_account, _revenue_credit_journal_rows, guard_loss_invoice, recalculate_invoice_amounts
from .journal_text import INVOICE_NOTES_MARK
from .allocation_guards import (
    _lock_invoices_with_linked_originals,
    _validate_linked_sales_return,
)
from .delivery import (
    _cogs_warnings,
    _post_stock_out_for_invoice,
    _create_auto_delivery_document,
    sync_invoice_delivery_status,
    _return_origins_by_product,
)
from .cash_settlement import (
    _auto_settle_cash_sale,
    _settle_attached_cheques,
)
from .sales_return_refunds import _process_sales_return_refund

DEC = Decimal("0.01")


def post_sales_invoice(
    invoice: SalesInvoice,
    *,
    user=None,
    suppress_auto_settlement: bool = False,
    refund_choice: dict | None = None,
) -> SalesInvoice:
    """ترحيل فاتورة: قيد محاسبي + (اختياري) خصم مخزون.

    N8-T11: يَدعم الآن 4 أنواع (فاتورة بيع/مرجع بيع/فاتورة شراء/مرجع شراء)
    عبر حقل `invoice_kind`. للمراجيع، تُعكس إشارات القيد والمخزون.

    T1: القيد الناتج **لا يُسوّي شيئاً** — لا نقداً ولا شيكات — ولا يزيد
    `amount_paid`. ما وصل مرفقاً مع الفاتورة يُحصَّل بعد الترحيل وداخل نفس
    المعاملة بسند قبض حقيقي: `_settle_attached_cheques` للشيكات المرفقة (وباقي
    المبلغ نقداً على الفاتورة النقدية)، ثم `_auto_settle_cash_sale` للبيع
    النقدي بلا شيكات (T-CASH2) — فلا يبقى العميل مديناً.

    T2: `suppress_auto_settlement` يكبت **التسويتين معاً** (الشيكات المرفقة ثم
    البيع النقدي) — يستعمله `collect_invoice_payment` وحده حين يحمل المستخدم
    تفصيل تحصيله (نقد/شيكات/رصيد): تحصيلُه الصريح **يحلّ محلّ** التلقائي، وإلّا
    خطفت التسويةُ التلقائية كامل المتبقّي قبل أن يوزّع تقسيمُه، فخرج سندان على
    فاتورة واحدة. الافتراضي `False` ⇒ كل نداء قائم يبقى على سلوكه حرفياً.
    """
    caller_invoice = invoice
    if invoice.status == SalesInvoice.STATUS_POSTED:
        raise ValidationError("الفاتورة مرحّلة مسبقاً.")
    if invoice.status == SalesInvoice.STATUS_CANCELLED:
        raise ValidationError("لا يمكن ترحيل فاتورة ملغاة.")
    # T3: موافقة الزبون (إن طُلبت) — إعداد الشركة يحذّر أو يمنع؛ في الخدمة فيشمل كل مسار ترحيل.
    assert_customer_approval_allows_post(invoice)

    # N8-T11: sign multiplier للمراجيع
    kind = invoice.invoice_kind or SalesInvoice.INVOICE_KIND_SALE
    is_return = kind in (SalesInvoice.INVOICE_KIND_SALE_RETURN, SalesInvoice.INVOICE_KIND_PURCHASE_RETURN)
    sign = -1 if is_return else 1

    lines = list(
        invoice.lines.select_related("product", "tax_rate", "tax_rate__tax_account", "product__tenant")
    )
    if not lines:
        raise ValidationError("الفاتورة بلا بنود.")

    if invoice.customer.tenant_id != invoice.tenant_id:
        raise ValidationError("العميل لا يتبع نفس الشركة (Tenant).")

    # T-SERIAL: «إجباري» يُرفض هنا — قبل القيد والمخزون والإرسالية — لا عند
    # الاستهلاك في آخر المعاملة. البيع وحده معنيّ: المرجع يُعيد وحدات فاتورته
    # الأصلية بالترتيب ولا اختيار فيه.
    if kind == SalesInvoice.INVOICE_KIND_SALE:
        assert_sales_serials_declared(invoice, lines)
    elif kind == SalesInvoice.INVOICE_KIND_SALE_RETURN:
        # #222: والمرجع يحرسه نظيرُه — «أيّ وحدةٍ رجعت؟» سؤالٌ لا يجيبه ترتيبُ
        # المعرّفات تحت «إجباري»، والبطاقة التي تُنهى تتبع الجواب.
        assert_sales_return_serials_declared(invoice, lines)

    recalculate_invoice_amounts(invoice, lines)
    # THA-18: تجميد لقطة الاسم لحظة الترحيل — لا عند إنشاء السطر. مرآة لفارق
    # الشراء (`PurchaseInvoiceItem.name`)، لكن الكتابة هنا مؤجَّلة للترحيل فلا
    # تتبع المسودة اسماً حياً ثم تتجمّد بلا داعٍ.
    # #22: `product_display_name` لا `str(product)` — فتوافق «اسم المنتج
    # (البراند)» مع ما يعرضه المنتقي والطباعة (راجع قرار #22 على التذكرة).
    # #42: هذا القيد يفيض عمود ٢٥٥ (يبلغ ٣٠٣ في أسوأ حال) — القصّ بحدّ العمود
    # نفسه، مقروءاً من النموذج لا رقماً مطبوعاً.
    from inventory.services import product_display_name
    name_max_length = SalesInvoiceLine._meta.get_field('name_snapshot').max_length
    for line in lines:
        line.name_snapshot = (
            product_display_name(line.product)[:name_max_length] if line.product_id else ""
        )
    SalesInvoiceLine.objects.bulk_update(
        lines,
        ["line_total_excl_tax", "line_tax_amount", "name_snapshot"],
    )
    SalesInvoice.objects.filter(pk=invoice.pk).update(
        subtotal_excl_tax=invoice.subtotal_excl_tax,
        tax_amount=invoice.tax_amount,
        grand_total=invoice.grand_total,
    )
    invoice.refresh_from_db()
    lines = list(
        invoice.lines.select_related("product", "tax_rate", "tax_rate__tax_account", "product__tenant")
    )

    validate_fiscal_period(invoice.tenant_id, invoice.invoice_date)

    # المراجيع تُخفّض الذمم لا تزيدها ⇒ لا تُخضَع لفحص حدّ الائتمان.
    if invoice.invoice_type == SalesInvoice.INVOICE_CREDIT and not is_return:
        if invoice.customer.partner_type != "Customer":
            raise ValidationError("الطرف المحدد ليس عميلاً.")
        limit = invoice.customer.credit_limit
        if limit is not None:
            open_bal = _partner_open_balance_excluding_invoice(
                invoice.customer, exclude_invoice_id=invoice.pk
            )
            if open_bal + invoice.grand_total > Decimal(str(limit)) + DEC:
                raise ValidationError(
                    f"تجاوز حد الائتمان. الحد: {limit} — الرصيد المفتوح: {open_bal} — إجمالي الفاتورة: {invoice.grand_total}"
                )

    grand = invoice.grand_total

    with transaction.atomic():
        if kind == SalesInvoice.INVOICE_KIND_SALE_RETURN and invoice.original_invoice_id:
            locked = _lock_invoices_with_linked_originals(
                [invoice.pk], tenant_id=invoice.tenant_id,
            )
            invoice, original = locked.get(invoice.pk, (invoice, None))
            _validate_linked_sales_return(invoice, original)
            # لا نُبقي أي مرجعٍ قادمٍ من المستدعي بعد القفل.
            kind = invoice.invoice_kind or SalesInvoice.INVOICE_KIND_SALE
            is_return = kind in (
                SalesInvoice.INVOICE_KIND_SALE_RETURN,
                SalesInvoice.INVOICE_KIND_PURCHASE_RETURN,
            )
            sign = -1 if is_return else 1
            grand = invoice.grand_total
        lines = list(
            invoice.lines.select_related(
                "tax_rate",
                "tax_rate__tax_account",
                "product__tenant",
                "product__category",
                "product__category__revenue_account",
                "product__category__cogs_account",
                "product__category__inventory_account",
            )
        )
        products_by_id = _lock_products_for_lines(lines)
        for line in lines:
            line.product = products_by_id[line.product_id]

        # منع فاتورة الخسارة (إعداد اختياري، على مستوى السطر) — بعد قفل المنتجات والإجماليات.
        guard_loss_invoice(invoice, lines, products_by_id, stage=SalesSettings.STAGE_POST)

        # صنفٌ أو عميلٌ أُوقف بعد حفظ المسودّة ⇒ لا ترحيل. البيع وحده: مرجع البيع
        # ومرجع الشراء مُعفَيان (BC: المرتجع/مذكّرة الدائن لا يُحجَبان) كي تُسوّى
        # البضاعة والذمّة لطرفٍ أو صنفٍ موقوف. يُفحص على المنتجات المقفلة الطازجة.
        if kind == SalesInvoice.INVOICE_KIND_SALE:
            assert_active_for_posting(
                partner=invoice.customer, products=products_by_id.values(),
                document_label="الفاتورة",
            )

        # T-RESERVEGUARD: الكمية المحجوزة لطلبية زبون آخر ليست متاحة للبيع —
        # يُفحص بعد قفل المنتجات كي لا تسبق فاتورتان بعضهما على نفس الحجز.
        guard_reserved_stock(invoice, lines, products_by_id)

        # ── FIFO-137: حركات المخزون تُنشأ هنا، قبل بناء قيد ت.ب.م ───────────
        # الكلفة الحقيقية تحت FIFO تُقرأ من الحركة المُنشأة فعلاً
        # (`StockMovement.total_cost`) لا من `Product.avg_cost` — رقمٌ مشتقٌّ
        # للعرض تحت #137 وقد يستقرّ على صفر إن استُهلكت كل الطبقات المفتوحة،
        # بصرف النظر عن كلفة هذه البيعة نفسها. القيد يحتاج الحركةَ قبل بنائه؛
        # هذا عكسُ الترتيب القديم (قيدٌ من رقمٍ محفوظ سلفاً على المنتج، ثم
        # حركة). أثرٌ جانبي مقصود: حارس المخزون السالب في `record_stock_movement`
        # يقع هنا الآن — قبل كتابة القيد — بدل بعده؛ تحسّنٌ لا كسر (لا يُكتب
        # دفترٌ ثمّ يُلغى).
        stock_movements: list[StockMovement] = []
        if invoice.stock_on_post:
            if is_return:
                # N8-T11 + P-H-2: stock reconciliation by return direction.
                # sale_return → RETURN_IN  (goods come back from customer)
                # purchase_return → RETURN_OUT (goods leave back to supplier)
                is_purchase_return = kind == SalesInvoice.INVOICE_KIND_PURCHASE_RETURN
                mv_type = "RETURN_OUT" if is_purchase_return else "RETURN_IN"
                # FIFO-137: مرتجعُ بيعٍ يشير إلى فاتورته الأصليّة يعود إلى
                # **طبقاتِ صرفِها هي** وموقعِها في الرتل، لا بمتوسّطٍ جارٍ ولا
                # بآخر كلفةِ شراء — فربحُ الفاتورة يصفّر عند المرتجع الكامل،
                # وكلفةُ ما تبقّى تصير كما لو بيعت الكميّةُ الباقية ابتداءً.
                # تُجلَب حركاتُ الأصل **دفعةً واحدة** لا استعلاماً لكلّ سطر.
                origins_by_product = _return_origins_by_product(invoice, mv_type)
                for line in lines:
                    if getattr(line.product, "is_service", False):
                        continue
                    stock_movements.append(record_stock_movement(
                        product=line.product,
                        movement_type=mv_type,
                        quantity=line.quantity,
                        reference_type="SALE",
                        reference_id=invoice.id,
                        partner=invoice.customer,
                        movement_date=invoice.invoice_date,
                        notes=f"مرتجع {invoice.invoice_number}",
                        tenant=invoice.tenant,
                        branch=invoice.branch,
                        restores_movement=origins_by_product.get(line.product_id) or None,
                    ))
            else:
                stock_movements = _post_stock_out_for_invoice(invoice, lines, user=user)

        costs_by_product: dict[int, Decimal] = defaultdict(Decimal)
        cogs_by_product: dict[int, Decimal] = defaultdict(Decimal)
        for mv in stock_movements:
            costs_by_product[mv.product_id] += Decimal(str(mv.total_cost))
            cogs_by_product[mv.product_id] += Decimal(str(mv.effective_cogs))

        journal_lines: list[dict] = []

        # ── T1: المرفق مع الفاتورة يُفحص هنا ولا يُرحَّل هنا ──────────────────
        # الأصيل يكتب «مدفوع نقدا» و«مدفوع شيكات» على وجه الفاتورة نفسها، وكان
        # هذا القيد يُترجمهما سطوراً مدينة داخله. لم يعد: التحصيل — أياً كان
        # وجهه — سندُ قبض مستقل يُنشأ بعد الترحيل (`_settle_attached_cheques`
        # ثم `_auto_settle_cash_sale`)، فيبقى `amount_paid` مساوياً دائماً
        # لمجموع توزيعات السندات المرحّلة. ما بقي هنا فحصٌ لا ترحيل.
        attached_cash = Decimal(str(invoice.attached_cash_amount or 0)).quantize(DEC)
        # Cheques attached via accounting.Cheque.sales_invoice FK (M2-T3 migration)
        attached_cheques = list(invoice.cheques.all()) if invoice.pk else []
        cheques_total = sum(
            (Decimal(str(c.amount or 0)) for c in attached_cheques),
            Decimal("0.00"),
        ).quantize(DEC)
        attached_total = (attached_cash + cheques_total).quantize(DEC)
        if attached_total > grand:
            raise ValidationError(
                f"مجموع المرفق مع الفاتورة (نقدي {attached_cash} + شيكات "
                f"{cheques_total}) يتجاوز مبلغ الفاتورة {grand}."
            )

        # ── خصم المصدر (يُحسب مبكراً ليُخصم من التحصيل النقدي) ───────────────
        # خصم المصدر = الجزء الذي يحتجزه العميل كاستقطاع ضريبي ضد البائع
        # (Aseel «خصم مصدر»). أولوية: تجاوز الفاتورة (مبلغ ثم نسبة) ← افتراضي
        # العميل (مبلغ ثم نسبة). يُرحَّل سطره وتُخفَّض الذمم في كتلة الـ G6 أدناه.
        src_disc_amt = Decimal("0.00")
        src_disc_pct_used = Decimal("0.00")
        if invoice.source_discount_amount_override is not None:
            src_disc_amt = Decimal(str(invoice.source_discount_amount_override)).quantize(DEC)
        elif invoice.source_discount_percent_override is not None:
            src_disc_pct_used = Decimal(str(invoice.source_discount_percent_override))
            src_disc_amt = (grand * src_disc_pct_used / Decimal("100")).quantize(DEC)
        elif invoice.customer:
            cust_amt = Decimal(str(getattr(invoice.customer, "source_discount_amount", 0) or 0))
            cust_pct = Decimal(str(getattr(invoice.customer, "source_discount_percent", 0) or 0))
            if cust_amt > 0:
                src_disc_amt = cust_amt
            elif cust_pct > 0:
                src_disc_pct_used = cust_pct
                src_disc_amt = (grand * src_disc_pct_used / Decimal("100")).quantize(DEC)
        if src_disc_amt > grand:
            src_disc_amt = grand

        # ── Section B: القيد يمرّ دائماً عبر حساب ذمم العميل ──────────────────
        # حتى البيع النقدي يُقيَّد أولاً على ذمم العميل بكامل القيمة، ثم يُسوَّى
        # التحصيل (نقدي/شيكات) بحركة دائنة على نفس الحساب — كي يعكس كشف حساب
        # العميل والأعمار كل الحركات (المطلب المحاسبي للمالك). journal_lines[0]
        # هو دائماً سطر الذمم بكامل الإجمالي ليبقى مرجع تخفيض خصم المصدر ثابتاً.
        ar = _resolve_ar_account(invoice)
        journal_lines.append(
            {
                "account": ar.id,
                "partner": invoice.customer_id,
                "debit": grand,
                "credit": Decimal("0"),
                "description": f"ذمم — {invoice.invoice_number}",
            }
        )

        # ── Feature 2 + T1: قيد الفاتورة لا يُسوّي شيئاً — لا نقداً ولا شيكات ─
        # قيد الفاتورة (Entry A) يدين ذمم العميل بالكامل ويدائن الإيراد/الضريبة
        # (+COGS/المخزن). التحصيل — نقداً كان أم شيكات، وحتى للبيع النقدي —
        # سندُ قبض مستقل (CustomerPayment، Entry B: مدين النقدية/الشيكات برسم
        # التحصيل / دائن ذمم العميل). كانت الشيكات المرفقة تُسوَّى هنا داخل
        # القيد وتزيد `amount_paid` بلا صفّ توزيع واحد، فينكسر الثابت
        # «المدفوع = مجموع توزيعات السندات المرحّلة» ويصير المبلغ قابلاً
        # للتحصيل مرّتين. لذا لا حركة نقدية ولا شيكات هنا إطلاقاً.

        for acc_id, cred_amt in _revenue_credit_journal_rows(invoice, lines):
            if cred_amt > 0:
                journal_lines.append(
                    {
                        "account": acc_id,
                        "partner": None,
                        "debit": Decimal("0"),
                        "credit": cred_amt,
                        "description": f"مبيعات — {invoice.invoice_number}",
                    }
                )

        tax_buckets = _build_tax_buckets(lines)
        for tax_account_id, amt in tax_buckets.items():
            if amt <= 0:
                continue
            journal_lines.append(
                {
                    "account": tax_account_id,
                    "partner": None,
                    "debit": Decimal("0"),
                    "credit": amt.quantize(DEC),
                    "description": f"ضريبة مخرجات — {invoice.invoice_number}",
                }
            )

        if invoice.stock_on_post:
            journal_lines.extend(_build_cogs_journal_line_dicts(
                invoice, lines, products_by_id, costs_by_product=costs_by_product,
                cogs_by_product=cogs_by_product))

        # ── M2-T4 (G6): Source-discount / withholding ──────────────────────
        # Source discount = the slice of the invoice the customer holds back as
        # withholding tax against the seller (Aseel «خصم مصدر»). It is NOT the
        # regular invoice discount (`discount_percent`/`invoice_discount`) which
        # is ALREADY netted into `subtotal_excl_tax`/`grand_total` upstream.
        #
        # Lookup priority (per-invoice override → customer default):
        #   1. invoice.source_discount_amount_override (explicit amount)
        #   2. invoice.source_discount_percent_override (% of grand_total)
        #   3. customer.source_discount_amount  (default amount)
        #   4. customer.source_discount_percent (default % of grand_total)
        # NOTE: `src_disc_amt`/`src_disc_pct_used` are computed earlier (before
        # the AR/cash settlement block) so the cash collection can net the
        # withheld amount. Here we only emit the line + reduce the AR debit.
        if src_disc_amt > 0:
            ss = SalesSettings.objects.filter(tenant_id=invoice.tenant_id).first()
            disc_acct = None
            # Priority: dedicated SalesSettings setting → COA code 1107 (Asset).
            if ss and ss.default_source_discount_account_id:
                disc_acct = ss.default_source_discount_account
            if not disc_acct:
                disc_acct = Account.objects.filter(
                    tenant_id=invoice.tenant_id,
                    code__startswith="1107",
                    account_type="Asset",
                    is_active=True,
                ).first()
            if not disc_acct:
                raise ValidationError(
                    "خصم المصدر مفعّل (افتراضي العميل أو تجاوز الفاتورة) لكن لا يوجد حساب "
                    "خصم مصدر مهيّأ. عيّن `default_source_discount_account` في إعدادات "
                    "المبيعات، أو أنشئ حساب Asset بكود يبدأ بـ 1107 (خصم مصدر مقدّم)."
                )
            # Add Dr source-discount-receivable for the withheld amount.
            desc_pct = (
                f" ({src_disc_pct_used}%)" if src_disc_pct_used > 0 else ""
            )
            journal_lines.append({
                "account": disc_acct.id,
                # خصم المصدر مطالبة على مصلحة الضرائب لا على العميل — بلا شريك،
                # وإلا أُعيد المبلغُ المخصومُ من سطر الذمم إلى رصيد العميل فضخّمه.
                "partner": None,
                "debit": src_disc_amt,
                "credit": Decimal("0"),
                "description": f"خصم مصدر{desc_pct} — {invoice.invoice_number}",
            })
            # REDUCE the AR debit line by src_disc_amt — customer actually owes
            # `grand − src_disc_amt`; the rest is now a claim on the tax
            # authority. Journal remains balanced because we added a Dr of the
            # same amount on the source-discount account. journal_lines[0] is
            # always the full-grand AR line (built above for every invoice type).
            recv_line = journal_lines[0]
            recv_line["debit"] = (Decimal(str(recv_line["debit"])) - src_disc_amt).quantize(DEC)

        tenant_name = ""
        try:
            tenant_name = (invoice.tenant.CompanyName or "").strip()
        except AttributeError:
            tenant_name = ""
        cust_name = ""
        try:
            cust_name = (invoice.customer.name or "").strip()
        except AttributeError:
            cust_name = ""
        # N8-T11: عكس إشارات القيد للمراجيع
        if is_return:
            kind_label = dict(SalesInvoice.INVOICE_KIND_CHOICES).get(kind, kind)
            for jl in journal_lines:
                jl["debit"], jl["credit"] = jl["credit"], jl["debit"]

        desc_parts = []
        if tenant_name:
            desc_parts.append(f"[{tenant_name}]")
        kind_label = dict(SalesInvoice.INVOICE_KIND_CHOICES).get(kind, "فاتورة")
        desc_parts.append(f"{kind_label} {invoice.invoice_number}")
        if cust_name:
            desc_parts.append(f"— {cust_name}")
        if invoice.notes:
            desc_parts.append(f"{INVOICE_NOTES_MARK}{invoice.notes}")
        final_desc = " ".join(desc_parts)[:500]

        jh = post_journal(
            tenant_id=invoice.tenant_id,
            transaction_date=invoice.invoice_date,
            reference_type="SALES_INVOICE",
            reference_id=invoice.id,
            description=final_desc,
            lines_data=journal_lines,
            currency=invoice.currency,
            exchange_rate=invoice.exchange_rate,
            user=user,
            branch_id=invoice.branch_id,
        )

        invoice.journal = jh
        invoice.status = SalesInvoice.STATUS_POSTED
        # T1: الترحيل نفسه لا يمسّ `amount_paid` — كل زيادة عليه تأتي من
        # `post_customer_payment` مقرونةً بصفّ `PaymentAllocation`، فيبقى
        # الثابت «المدفوع = مجموع توزيعات السندات المرحّلة» صحيحاً بالبناء.
        invoice.save(update_fields=["journal", "status", "updated_at"])

        # الشيكات المرفقة تُرقّى إلى «برسم التحصيل» بترحيل سندها لا بترحيل
        # الفاتورة (`post_customer_payment`) — فلا تُرقّى هنا.

        if invoice.stock_on_post:
            # FIFO-137: حركات المخزون (`stock_movements`) أُنشئت بالفعل أعلاه —
            # قبل بناء قيد ت.ب.م وقبل `post_journal` — فلا تُعاد هنا. ما تبقّى
            # توثيقٌ: الفاتورة مسلَّمة بالكامل بمجرّد خروج البضاعة، وتُوثَّق
            # بإرسالية تلقائية بكامل الكمية (مرآة إرسالية الشراء التلقائية).
            for line in lines:
                if getattr(line.product, "is_service", False):
                    continue
                line.delivered_quantity = line.quantity
            SalesInvoiceLine.objects.bulk_update(lines, ["delivered_quantity"])
            _create_auto_delivery_document(invoice, lines)
        sync_invoice_delivery_status(invoice, lines)

        # الوحدة المُرقَّمة تُستهلَك بترحيل فاتورتها لا بخروجها من المستودع: البيع
        # هو ما يُسند الوحدة لزبون، ويبقى السؤال «أي وحدة ذهبت لمن» مُجاباً حتى
        # حين يتأخّر التسليم (`stock_on_post=False`). ومرجع البيع يعكسها: البضاعة
        # رجعت للمخزن (RETURN_IN) فوحداتها تعود «في المخزن» بترتيب استهلاكها.
        if kind == SalesInvoice.INVOICE_KIND_SALE:
            consume_sales_serials(invoice, lines)
            # THA-24: بطاقة الكفالة نسخةٌ تُصرف للوحدة التي ذهبت للزبون، فلا
            # تُنشأ إلا بعد استهلاك الوحدات أعلاه. صفر أثر لشركة غير مرخّصة.
            run_sale_event(SALE_POSTED, invoice)
        elif kind == SalesInvoice.INVOICE_KIND_SALE_RETURN:
            restore_returned_sales_serials(invoice, lines)
            # #222: البضاعة رجعت ⇒ بطاقة كفالتها تنتهي بواقعةٍ مؤرَّخة بتاريخ
            # المرجع. **بعد** الاستعادة لا قبلها: هي التي تكتب `return_line`
            # الذي يُسمّي الوحدة المرتجعة بعينها.
            run_sale_event(SALE_RETURN_POSTED, invoice)

        create_audit_log(
            tenant=invoice.tenant,
            user=user,
            action="POST",
            model_name="SalesInvoice",
            object_id=invoice.id,
            change_details=f"Posted sales invoice {invoice.invoice_number} journal={jh.id}",
        )

        # T1: الشيكات المرفقة تُحصَّل بسند قبض حقيقي — وعلى الفاتورة النقدية
        # يغطّي السند نفسه باقي المبلغ نقداً، فيبقى تحصيلها مستنداً واحداً.
        # T2: كلتا التسويتين تُكبَتان معاً حين يأتي التحصيل مفصَّلاً من المنسّق.
        if not suppress_auto_settlement:
            _settle_attached_cheques(invoice, user=user)
            # T-CASH2: البيع النقدي = مدفوع فوراً ⇒ سوِّه بسند قبض مستقل داخل نفس
            # المعاملة (ذرّياً مع الترحيل) فلا يبقى العميل مديناً. (يُلغي نفسه إن
            # كان سند الشيكات أعلاه قد غطّى الفاتورة.)
            _auto_settle_cash_sale(invoice, user=user)
            # issue #167: ردّ ما دفعه الزبون عند ترحيل مرتجع البيع (ورقاً ثم نقداً)
            if kind == SalesInvoice.INVOICE_KIND_SALE_RETURN:
                _process_sales_return_refund(
                    invoice, user=user, refund_choice=refund_choice
                )

    invoice._cogs_warnings = _cogs_warnings(invoice, stock_movements)
    caller_invoice._cogs_warnings = invoice._cogs_warnings
    if hasattr(invoice, "_refund_summary"):
        caller_invoice._refund_summary = invoice._refund_summary
    return invoice
