"""ترحيل سندات القبض والردّ وفكّ ترحيلها وتوزيعاتها."""

from __future__ import annotations

import logging
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum

from accounting.models import Account
from accounting.services import (
    allocation_in_invoice_currency,
    create_audit_log,
    post_journal,
    resolve_forex_account,
    unpost_document,
    validate_fiscal_period,
)
from partners.models import Partner, PartnerGroup
from accounting.api import ensure_partner_account

from sales.models import (
    CustomerPayment,
    PartyRefundAllocation,
    PaymentAllocation,
    SalesInvoice,
    SalesSettings,
)

from .customer_approval import assert_customer_approval_allows_post
from .calc import _partner_open_balance_excluding_invoice, linked_return_credit_summary, resolve_cheques_under_collection_account, sales_return_open_credit
from .journal_text import customer_payment_note_text
from .allocation_guards import (
    guard_invoice_allocation_total,
    _lock_customer_payments,
    _lock_invoices_with_linked_originals,
    _allocation_open_amount,
    _consumes_original_cash_cap,
    _guard_shared_sales_return_refund_cap,
)
from .settlement_checks import is_auto_cash_settlement

logger = logging.getLogger("sales.services")

DEC = Decimal("0.01")


def _reverse_allocations_amount_paid(allocations) -> None:
    """يُنقص `amount_paid` على فاتورة كل توزيع بمبلغه بعملة الفاتورة (تحت قفل).

    مصدرٌ واحد لمسارَي «السند المرحّل يترك الفاتورة»: التراجع عن ترحيل السند
    كلّه (`unpost_customer_payment`) وفكّ توزيعٍ واحد (`deallocate_customer_payment`).
    يُستدعى داخل معاملة المستدعي، ولتوزيعات سندٍ **مرحّل** وحده — قبل الترحيل لم
    يُضَف شيء إلى `amount_paid` أصلاً.
    """
    inv_ids = sorted({a.invoice_id for a in allocations})
    locked = {
        invoice_id: context[0]
        for invoice_id, context in _lock_invoices_with_linked_originals(inv_ids).items()
    }
    for alloc in allocations:
        inv = locked.get(alloc.invoice_id)
        if inv is None:
            continue
        back = Decimal(str(
            alloc.amount_in_invoice_currency
            if alloc.amount_in_invoice_currency is not None else alloc.amount
        ))
        inv.amount_paid = max(
            Decimal(str(inv.amount_paid or 0)) - back, Decimal("0")
        ).quantize(DEC)
        inv.save(update_fields=["amount_paid"])


def unpost_customer_payment(payment: CustomerPayment, *, user=None) -> dict:
    """التراجع عن ترحيل سند قبض: حذف قيوده وإرجاع ما سدّده من الفواتير.

    المخرج الذي تُحيل إليه رسالة `guard_invoice_payments_before_unpost` — وبدونه
    يبقى المستخدم عالقاً بين فاتورة لا تُلغى وسند لا يُتراجع عنه. يعكس أيضاً
    `amount_paid` على كل فاتورة وُزِّع عليها (بعملة الفاتورة) فلا تبقى «مدفوعة»
    بلا تحصيل، ويعيد شيكات السند إلى مسودة كما تفعل الفاتورة.
    """
    if not payment.is_posted:
        raise ValidationError("السند غير مرحّل.")
    with transaction.atomic():
        payment = _lock_customer_payments([payment.pk])[0]
        if not payment.is_posted:
            raise ValidationError("السند غير مرحّل.")
        # CHQ-2: قبل حذف أي قيد — شيكٌ تحرّك بعد الترحيل يجعل الحذف عطلاً
        # مالياً صامتاً (حساب الشيكات سالباً والعميل مديناً رغم دخول النقد).
        from accounting.services import (
            guard_document_cheques_before_unpost,
            record_document_cheque_unposting,
        )
        payment_cheques = list(payment.cheques.all())
        guard_document_cheques_before_unpost(
            payment_cheques, document_label=f"سند القبض #{payment.id}")
        result = unpost_document(
            tenant_id=payment.tenant_id,
            reference_id=payment.id,
            journal_reference_types=["CUSTOMER_PAYMENT"],
            user=user,
            document_label=f"سند قبض #{payment.id}",
        )
        allocations = list(payment.allocations.all())
        _reverse_allocations_amount_paid(allocations)
        payment.is_posted = False
        payment.journal = None
        payment.save(update_fields=["is_posted", "journal", "updated_at"])

        record_document_cheque_unposting(payment_cheques, user=user)

        create_audit_log(
            tenant=payment.tenant,
            user=user,
            action="UNPOST",
            model_name="CustomerPayment",
            object_id=payment.id,
            change_details=(
                f"Unposted customer payment {payment.id}: "
                f"{result['journals_deleted']} journal(s), "
                f"{len(allocations)} allocation(s) reversed"
            ),
        )
    logger.info(
        "Unposted customer payment %s (journals=%s, allocations=%s).",
        payment.id, result["journals_deleted"], len(allocations),
    )
    return result


def _resolve_ar_account_for_partner(partner: Partner) -> Account:
    # T-DEFACC: نفس ترتيب `_resolve_ar_account` — حساب الزبون قبل أب المجموعة.
    partner = ensure_partner_account(partner) or partner
    if partner.linked_account_id:
        return partner.linked_account
    if partner.group_id:
        g = PartnerGroup.objects.filter(pk=partner.group_id).first()
        if g and g.account_receivable_id:
            return g.account_receivable
    # Fallback to sales settings (matches _resolve_ar_account)
    ss = SalesSettings.objects.filter(tenant_id=partner.tenant_id).first()
    if ss and ss.default_ar_account_id:
        return ss.default_ar_account
    raise ValidationError("لا يوجد حساب ذمم للعميل.")


def post_customer_payment(payment: CustomerPayment, *, user=None) -> CustomerPayment:
    """ترحيل دفعة عميل مع دعم كامل لتعدد العملات.

    إذا كانت عملة الدفعة مختلفة عن عملة الفاتورة:
    - يتم تحويل مبلغ التوزيع لعملة الفاتورة باستخدام سعر الصرف
    - يُحدَّث amount_paid بالمبلغ المحوّل (بعملة الفاتورة)
    - يُسجَّل فرق العملة (forex gain/loss) إذا وُجد
    """
    if payment.is_posted:
        raise ValidationError("الدفعة مرحّلة مسبقاً.")
    # T3: موافقة الزبون (إن طُلبت) — كما في ترحيل الفاتورة.
    assert_customer_approval_allows_post(payment)

    if payment.partner.tenant_id != payment.tenant_id:
        raise ValidationError("العميل لا يتبع نفس الشركة.")

    validate_fiscal_period(payment.tenant_id, payment.payment_date)

    is_refund = (getattr(payment, "kind", None) or CustomerPayment.KIND_RECEIPT) == CustomerPayment.KIND_REFUND
    if is_refund and payment.pk and payment.cheques.exists():
        raise ValidationError("سند ردّ الدفعة لا يقبل شيكات مرفقة — إعادة الشيكات تتم كأوراق بحركتها الخاصة.")

    allocated = (
        PaymentAllocation.objects.filter(payment=payment).aggregate(t=Sum("amount"))["t"]
        or Decimal("0")
    )
    # T-ONACC: التوزيع اختياري — ما لم يُوزَّع يُرحَّل «على الحساب» (Dr صندوق /
    # Cr ذمم العميل) فيؤثّر على كشف حسابه بلا تسديد أي فاتورة، ويُوزَّع لاحقاً
    # عبر allocate_customer_payment. الممنوع فقط: توزيع يتجاوز مبلغ الدفعة.
    if allocated > payment.amount + DEC:
        raise ValidationError("مجموع التوزيعات لا يجوز أن يتجاوز مبلغ الدفعة.")

    # ── التحقق من التوزيعات + تحويل العملات مسبقاً ──
    payment_currency_id = payment.currency_id
    alloc_conversions: list[tuple[PaymentAllocation, Decimal, Decimal]] = []

    for alloc in payment.allocations.select_related("invoice", "invoice__currency"):
        if alloc.invoice.customer_id != payment.partner_id:
            msg = (
                "توزيع ردّ الدفعة على مرتجع لا يخص نفس العميل."
                if is_refund
                else "توزيع الدفعة على فاتورة لا تخص نفس العميل."
            )
            raise ValidationError(msg)
        if is_refund and alloc.invoice.invoice_kind != SalesInvoice.INVOICE_KIND_SALE_RETURN:
            raise ValidationError(
                f"سند ردّ الدفعة لا يُوزَّع إلا على مرتجع بيع (المستند #{alloc.invoice.invoice_number} ليس مرتجع بيع)."
            )
        if not is_refund and alloc.invoice.invoice_kind == SalesInvoice.INVOICE_KIND_SALE_RETURN:
            raise ValidationError(
                f"لا يجوز توزيع سند قبض على مرتجع البيع #{alloc.invoice.invoice_number}."
            )
        if alloc.invoice.status != SalesInvoice.STATUS_POSTED:
            prefix = "مرتجع البيع" if is_refund else "الفاتورة"
            raise ValidationError(f"{prefix} #{alloc.invoice.invoice_number} غير مرحّل.")

        inv = alloc.invoice
        inv_currency_id = inv.currency_id

        # ── تحويل مبلغ التوزيع من عملة الدفعة إلى عملة الفاتورة ──
        if payment_currency_id == inv_currency_id:
            # نفس العملة — لا تحويل
            amount_in_inv_curr = Decimal(str(alloc.amount))
            conv_rate = Decimal("1")
        else:
            amount_in_inv_curr, conv_rate = allocation_in_invoice_currency(
                alloc.amount, pay_currency=payment_currency_id, pay_rate=payment.exchange_rate,
                invoice_currency=inv_currency_id,
                stated_in_invoice=alloc.amount_in_invoice_currency,
            )

        # ملاحظة: التحقق من تجاوز المتبقي يتم لاحقاً تحت قفل select_for_update
        # داخل transaction.atomic() لمنع سباق lost-update / الدفع الزائد.
        alloc_conversions.append((alloc, amount_in_inv_curr, conv_rate))

    ar = _resolve_ar_account_for_partner(payment.partner)

    # ── شيكات داخل السند ─────────────────────────────────────────────────
    # مبلغ السند = نقد + شيكات. الجزء المُغطّى بشيكات لا يدخل الصندوق بل
    # «شيكات برسم التحصيل» حتى تُحصَّل. الاستهلاك بالترتيب على قيود السند
    # (قيد لكل فاتورة ثم قيد «على الحساب») كي يبقى كل قيد متوازناً وحده.
    payment_cheques = list(payment.cheques.all()) if payment.pk else []
    cheques_pool = sum(
        (Decimal(str(c.amount or 0)) for c in payment_cheques), Decimal("0")
    ).quantize(DEC)
    if cheques_pool > Decimal(str(payment.amount)) + DEC:
        raise ValidationError(
            f"مجموع الشيكات ({cheques_pool}) يتجاوز مبلغ السند ({payment.amount})."
        )

    # CHQ-2: الورقة تدخل الدفاتر على حساب **حالتها**، لا على حساب واحد للجميع.
    # الشيك المسودة يصير «مستلَماً في المحفظة» ⇒ 1109 (فيصير الإيداع لاحقاً
    # حدثاً له قيده: 1107 ÷ 1109 — وهو ما طلبه المالك). أما ورقة legacy وصلت
    # `Under_Collection` قبل هذا التغيير (يضمّها `wrap_orphan_cheques_in_vouchers`
    # مثلاً) فتبقى على 1107 حرفياً — قاعدة الـcutover نفسها: الحالة هي المميِّز.
    def _pool_of(statuses) -> Decimal:
        return sum(
            (Decimal(str(c.amount or 0)) for c in payment_cheques
             if (c.status == 'Draft') is statuses),
            Decimal("0"),
        ).quantize(DEC)

    cheque_pools: list[list] = []
    in_hand_pool = _pool_of(True)
    legacy_pool = _pool_of(False)
    if in_hand_pool > 0:
        from accounting.services import _resolve_cheque_in_hand_account
        cheque_pools.append([
            _resolve_cheque_in_hand_account(payment.tenant_id).id, in_hand_pool,
        ])
    if legacy_pool > 0:
        cheque_pools.append([
            resolve_cheques_under_collection_account(payment.tenant_id).id, legacy_pool,
        ])

    def _debit_lines(amount: Decimal, description: str) -> list[dict]:
        """يقسم الجانب المدين بين الصندوق وحسابات الشيكات."""
        rows: list[dict] = []
        left = amount
        cheque_rows: list[dict] = []
        for pool in cheque_pools:
            take = min(pool[1], left).quantize(DEC)
            if take <= 0:
                continue
            pool[1] = (pool[1] - take).quantize(DEC)
            left = (left - take).quantize(DEC)
            cheque_rows.append({
                # حساب الشيكات أصل لا حساب رقابي للذمم — بلا شريك.
                "account": pool[0],
                "partner": None,
                "debit": take,
                "credit": Decimal("0"),
                "description": f"شيكات — {description}",
            })
        if left > 0:
            rows.append({
                # T-CASH2: سطر الصندوق لا يَحمل الشريك (لا يُحسب على ذمم العميل).
                "account": payment.cash_or_bank_account_id,
                "partner": None,
                "debit": left,
                "credit": Decimal("0"),
                "description": description,
            })
        return rows + cheque_rows

    with transaction.atomic():
        # T-SPLIT: قفل صفّ الدفعة وإعادة فحص الترحيل — إذ نُنشئ قيداً لكل فاتورة
        # بـ idempotent=False (نفس reference_id)، فلا يحمينا فحص post_journal من
        # ترحيل مزدوج متزامن؛ القفل هنا يُسلسِل الطلبات ويمنع تكرار القيود.
        payment = _lock_customer_payments([payment.pk])[0]
        if payment.is_posted:
            raise ValidationError("الدفعة مرحّلة مسبقاً.")
        # سند الاسترداد: ما يُطفئه لا يزال فائضاً لحظة الترحيل.
        from .party_surplus import guard_refund_sources
        guard_refund_sources(payment)

        # بروتوكول موحّد: المرتجع وأصله (وكل أصول المراجيع في السند) تُقفل
        # معاً بترتيب pk ثابت قبل حساب الرصيد أو سقف ردّ النقد.
        inv_ids = sorted({alloc.invoice_id for alloc, _amt, _rate in alloc_conversions})
        contexts = _lock_invoices_with_linked_originals(
            inv_ids, tenant_id=payment.tenant_id,
        )
        locked_invoices = {invoice_id: context[0] for invoice_id, context in contexts.items()}
        linked_originals = [
            original for _returned, original in contexts.values() if original is not None
        ]
        collectible_sources = [
            inv for inv in locked_invoices.values()
            if inv.invoice_kind == SalesInvoice.INVOICE_KIND_SALE
        ] + linked_originals
        collectible_summaries = linked_return_credit_summary(collectible_sources)
        return_credits = sales_return_open_credit([
            inv for inv in locked_invoices.values()
            if inv.invoice_kind == SalesInvoice.INVOICE_KIND_SALE_RETURN
        ])

        # إجمالي الزيادة لكل فاتورة (قد تتعدّد التوزيعات على نفس الفاتورة)
        increment_by_invoice: dict[int, Decimal] = {}
        for alloc, amount_in_inv_curr, _conv in alloc_conversions:
            increment_by_invoice[alloc.invoice_id] = (
                increment_by_invoice.get(alloc.invoice_id, Decimal("0"))
                + amount_in_inv_curr
            )

        # إعادة التحقق من تجاوز المتبقي على الصفوف المقفلة (القراءة الحديثة)
        refund_increments_by_original: dict[int, Decimal] = {}
        for inv_id, total_increment in increment_by_invoice.items():
            inv = locked_invoices.get(inv_id)
            if inv is None:
                raise ValidationError(f"الفاتورة #{inv_id} غير موجودة في هذه الشركة.")
            if inv.customer_id != payment.partner_id:
                raise ValidationError(f"الفاتورة #{inv.invoice_number} لا تخص نفس العميل.")
            if inv.status != SalesInvoice.STATUS_POSTED:
                raise ValidationError(f"الفاتورة #{inv.invoice_number} غير مرحّلة.")
            if is_refund and inv.invoice_kind != SalesInvoice.INVOICE_KIND_SALE_RETURN:
                raise ValidationError(
                    f"سند ردّ الدفعة لا يُوزَّع إلا على مرتجع بيع "
                    f"(المستند #{inv.invoice_number} ليس مرتجع بيع)."
                )
            if not is_refund and inv.invoice_kind == SalesInvoice.INVOICE_KIND_SALE_RETURN:
                raise ValidationError(
                    f"لا يجوز توزيع سند قبض على مرتجع البيع #{inv.invoice_number}."
                )
            remaining = _allocation_open_amount(
                inv,
                collectible_summaries=collectible_summaries,
                return_credits=return_credits,
            )
            if total_increment > remaining + DEC:
                if is_refund:
                    raise ValidationError(
                        f"مبلغ ردّ الدفعة الموزّع ({total_increment}) يتجاوز المتبقي على مرتجع البيع #{inv.invoice_number} ({remaining})."
                    )
                raise ValidationError(
                    f"مبلغ التوزيع المحوّل ({total_increment} بعملة الفاتورة) "
                    f"يتجاوز المتبقي على الفاتورة #{inv.invoice_number} ({remaining})."
                )
            # T-ARINT: حارس ثانٍ مستقلّ عن amount_paid (يُصفَّر من الخارج) —
            # مجموع توزيعات السندات المرحّلة نفسه لا يتجاوز إجمالي الفاتورة.
            guard_invoice_allocation_total(inv, incoming=total_increment)
            if is_refund and _consumes_original_cash_cap(inv, collectible_summaries):
                refund_increments_by_original[inv.original_invoice_id] = (
                    refund_increments_by_original.get(inv.original_invoice_id, Decimal("0.00"))
                    + total_increment
                )

        # لا يكفي رصيد المرتجع نفسه: كل ردّ جديد يستهلك السقف النقدي المشترك
        # للأصل. بما أن الأصل مقفّل أعلاه، لا يستطيع شقيقان قراءة السقف نفسه.
        originals_by_id = {
            original.pk: original
            for _returned, original in contexts.values()
            if original is not None
        }
        for original_id, incoming in refund_increments_by_original.items():
            _guard_shared_sales_return_refund_cap(
                originals_by_id[original_id], incoming=incoming,
            )

        # ── بناء أسطر القيد المحاسبي ──
        # فرق العملة (I4-03): إذا اختلفت عملة الدفعة عن عملة الفاتورة نحسب
        # المبلغ المعادل بعملة الدفعة ونضبط سطر الذمم + نضيف سطر فروقات عملة.
        # هذا يضمن توازن القيد دائماً:
        #   Dr صندوق/بنك  = payment.amount
        #   Cr ذمم مدينة  = payment.amount - forex_diff  (إن كان ربح) أو payment.amount + abs(forex_diff) (إن كان خسارة)
        #   Cr/Dr فروقات عملة = |forex_diff|
        # المجموع: Dr = Cr = payment.amount (ربح) أو payment.amount + abs(loss) (خسارة)

        total_alloc_in_inv_curr = sum(
            (amt for _alloc, amt, _rate in alloc_conversions), Decimal("0")
        )
        # T-SPLIT: قيد مستقل لكل فاتورة. سند القبض الواحد يُنتج قيداً منفصلاً لكل
        # فاتورة سُدِّدت (Dr صندوق / Cr ذمم العميل [+ فرق عملة إن لزم]) فتظهر كل
        # فاتورة كحركة/قيد مستقل في كشف الحساب ودفتر اليومية. كل القيود بنفس
        # reference_type/reference_id فيُصفّرها التراجع (unpost_document) دفعةً واحدة.
        # لكل فاتورة: cash = ما دُفع فعلاً بعملة الدفعة (مجموعه = مبلغ الدفعة)، و
        # ar = ما يُسدَّد من الذمم (قيمة الفاتورة محوّلة لعملة الدفعة)؛ فرقهما = فرق عملة.
        cash_by_invoice: dict[int, Decimal] = {}
        ar_by_invoice: dict[int, Decimal] = {}
        invoice_order: list[int] = []
        for alloc, amount_in_inv_curr, conv_rate in alloc_conversions:
            inv_curr_id = alloc.invoice.currency_id
            if payment_currency_id and inv_curr_id and inv_curr_id != payment_currency_id:
                # P-H-8: كل توزيع يُحوَّل من عملة فاتورته إلى عملة الدفعة على حدة —
                # بمعامل التوزيع نفسه (سعر السند أو ما ذكره المستخدم)، لا بجدول الأسعار.
                ar_amt = (amount_in_inv_curr / conv_rate).quantize(DEC)
            else:
                ar_amt = Decimal(str(alloc.amount))  # نفس العملة — لا فرق صرف
            if alloc.invoice_id not in cash_by_invoice:
                invoice_order.append(alloc.invoice_id)
                cash_by_invoice[alloc.invoice_id] = Decimal("0")
                ar_by_invoice[alloc.invoice_id] = Decimal("0")
            cash_by_invoice[alloc.invoice_id] += Decimal(str(alloc.amount))
            ar_by_invoice[alloc.invoice_id] += ar_amt

        # حساب فروقات العملة يُطلب مرّة واحدة إن اختلف الصندوق عن تسديد الذمم لأي فاتورة.
        forex_acc = None
        if any(
            abs(cash_by_invoice[i] - ar_by_invoice[i]).quantize(DEC) > DEC
            for i in invoice_order
        ):
            forex_acc = resolve_forex_account(payment.tenant_id)
            if not forex_acc:
                raise ValidationError(
                    "فرق عملة مكتشف لكن لا يوجد حساب فروقات عملة. "
                    "أنشئ حساباً باسم 'فرق عمل' من نوع Expense أو Revenue."
                )

        journals = []
        for inv_id in invoice_order:
            inv = locked_invoices[inv_id]
            cash_amt = cash_by_invoice[inv_id].quantize(DEC)
            ar_amt = ar_by_invoice[inv_id].quantize(DEC)
            forex_diff = (cash_amt - ar_amt).quantize(DEC)  # >0 ربح، <0 خسارة
            if is_refund:
                inv_lines: list[dict] = [
                    {
                        "account": ar.id,
                        "partner": payment.partner_id,
                        "debit": ar_amt,
                        "credit": Decimal("0"),
                        "description": f"ردّ ذمم — مرتجع {inv.invoice_number}",
                    },
                    {
                        "account": payment.cash_or_bank_account_id,
                        "partner": None,
                        "debit": Decimal("0"),
                        "credit": cash_amt,
                        "description": f"ردّ دفعة نقداً — مرتجع {inv.invoice_number}",
                    },
                ]
                if forex_acc and abs(forex_diff) > DEC:
                    if forex_diff > 0:
                        inv_lines.append({
                            "account": forex_acc.id, "partner": None,
                            "debit": abs(forex_diff), "credit": Decimal("0"),
                            "description": f"خسارة فروق عملة — مرتجع {inv.invoice_number}",
                        })
                    else:
                        inv_lines.append({
                            "account": forex_acc.id, "partner": None,
                            "debit": Decimal("0"), "credit": abs(forex_diff),
                            "description": f"ربح فروق عملة — مرتجع {inv.invoice_number}",
                        })
                jh_desc = (
                    customer_payment_note_text(payment) + f" — مرتجع {inv.invoice_number}"
                )[:500]
            else:
                inv_lines: list[dict] = _debit_lines(
                    cash_amt, f"تحصيل عميل — فاتورة {inv.invoice_number}"
                )
                if forex_acc and abs(forex_diff) > DEC:
                    # الذمم تُسدَّد بقيمة الفاتورة المحوّلة، والفرق لحساب فروقات العملة.
                    inv_lines.append({
                        "account": ar.id,
                        "partner": payment.partner_id,
                        "debit": Decimal("0"),
                        "credit": ar_amt,
                        "description": f"تسديد ذمم — فاتورة {inv.invoice_number}",
                    })
                    if forex_diff > 0:
                        inv_lines.append({
                            "account": forex_acc.id, "partner": None,
                            "debit": Decimal("0"), "credit": forex_diff,
                            "description": f"ربح فروق عملة — فاتورة {inv.invoice_number}",
                        })
                    else:
                        inv_lines.append({
                            "account": forex_acc.id, "partner": None,
                            "debit": abs(forex_diff), "credit": Decimal("0"),
                            "description": f"خسارة فروق عملة — فاتورة {inv.invoice_number}",
                        })
                else:
                    # نفس العملة (الشائع) — الذمم تُسدَّد بمبلغ الصندوق تماماً.
                    inv_lines.append({
                        "account": ar.id,
                        "partner": payment.partner_id,
                        "debit": Decimal("0"),
                        "credit": cash_amt,
                        "description": f"تسديد ذمم — فاتورة {inv.invoice_number}",
                    })
                jh_desc = (
                    customer_payment_note_text(payment) + f" — فاتورة {inv.invoice_number}"
                )[:500]
            jh = post_journal(
                tenant_id=payment.tenant_id,
                transaction_date=payment.payment_date,
                reference_type="CUSTOMER_PAYMENT",
                reference_id=payment.id,
                description=jh_desc,
                lines_data=inv_lines,
                currency=payment.currency,
                exchange_rate=payment.exchange_rate,
                user=user,
                idempotent=False,  # قيد مستقل لكل فاتورة رغم وحدة reference_id
            )
            journals.append(jh)

        # T-ONACC: الجزء غير الموزَّع (أو كامل المبلغ حين لا توزيع) يُرحَّل بقيد
        # واحد «على الحساب»: Dr صندوق / Cr ذمم العميل — يظهر في كشف الحساب
        # كرصيد لصالح العميل ويُوزَّع على الفواتير لاحقاً بلا قيد إضافي.
        unallocated = (Decimal(str(payment.amount)) - allocated).quantize(DEC)
        if unallocated >= DEC:
            if is_refund:
                unalloc_lines = [
                    {
                        "account": ar.id,
                        "partner": payment.partner_id,
                        "debit": unallocated,
                        "credit": Decimal("0"),
                        "description": f"ردّ دفعة على الحساب — {payment.partner.name}",
                    },
                    {
                        "account": payment.cash_or_bank_account_id,
                        "partner": None,
                        "debit": Decimal("0"),
                        "credit": unallocated,
                        "description": f"ردّ دفعة نقداً على الحساب — {payment.partner.name}",
                    },
                ]
                unalloc_desc = (customer_payment_note_text(payment) + " — على الحساب")[:500]
            else:
                unalloc_lines = [
                    *_debit_lines(
                        unallocated, f"تحصيل على الحساب — {payment.partner.name}"
                    ),
                    {
                        "account": ar.id,
                        "partner": payment.partner_id,
                        "debit": Decimal("0"),
                        "credit": unallocated,
                        "description": f"دفعة على الحساب — {payment.partner.name}",
                    },
                ]
                unalloc_desc = (customer_payment_note_text(payment) + " — على الحساب")[:500]
            jh = post_journal(
                tenant_id=payment.tenant_id,
                transaction_date=payment.payment_date,
                reference_type="CUSTOMER_PAYMENT",
                reference_id=payment.id,
                description=unalloc_desc,
                lines_data=unalloc_lines,
                currency=payment.currency,
                exchange_rate=payment.exchange_rate,
                user=user,
                idempotent=False,
            )
            journals.append(jh)
            logger.info(
                "Payment %s posted on-account remainder %s (allocated=%s of %s)",
                payment.id, unallocated, allocated, payment.amount,
            )

        # payment.journal حقل مفرد — نخزّن أول قيد للمرجعية؛ التراجع يعتمد
        # reference_id فيشمل كل القيود.
        payment.journal = journals[0] if journals else None
        payment.is_posted = True
        payment.save(update_fields=["journal", "is_posted", "updated_at"])

        # CHQ-2: شيكات السند تنتقل من مسودة إلى «مستلَم» بترحيله، ومعها صفّ
        # حركة مربوط بقيده — بدل `.update()` أخرس كان يُسقط أهمّ حدث في حياة
        # الشيك من سجلّه. القيد المرجعي هو `payment.journal` (أول القيود) كما
        # في كل ما يشير إلى هذا السند؛ الحذف يبقى عبر `reference_id` فيشملها كلها.
        if payment_cheques:
            from accounting.services import record_document_cheque_posting
            record_document_cheque_posting(
                payment_cheques, journal=payment.journal, user=user)

        # ── حفظ مبلغ/سعر تحويل كل توزيع للمرجعية ──
        for alloc, amount_in_inv_curr, conv_rate in alloc_conversions:
            alloc.amount_in_invoice_currency = amount_in_inv_curr
            alloc.conversion_rate = conv_rate
            alloc.save(update_fields=["amount_in_invoice_currency", "conversion_rate"])
            logger.info(
                "Payment %s alloc → invoice %s: %s (pay currency) → %s (inv currency) @ rate %s",
                payment.id, locked_invoices[alloc.invoice_id].invoice_number,
                alloc.amount, amount_in_inv_curr, conv_rate,
            )

        # ── تحديث amount_paid على الصفوف المقفلة (مرّة واحدة لكل فاتورة) ──
        for inv_id, total_increment in increment_by_invoice.items():
            inv = locked_invoices[inv_id]
            inv.amount_paid = Decimal(str(inv.amount_paid)) + total_increment
            inv.save(update_fields=["amount_paid"])

        create_audit_log(
            tenant=payment.tenant,
            user=user,
            action="POST",
            model_name="CustomerPayment",
            object_id=payment.id,
            change_details=(
                f"Customer payment posted journal={payment.journal_id} "
                f"currency={payment.currency_id} amount={payment.amount} "
                f"allocated={allocated}"
            ),
        )

    return payment


def allocate_customer_payment(
    payment: CustomerPayment, allocations: list[dict], *, user=None
) -> CustomerPayment:
    """T-ONACC: توزيع سند قبض (كامله أو جزء منه) على فواتير — بعد الترحيل أو قبله.

    قرار المالك: التوزيع اللاحق **ربط فقط بلا قيد جديد** — لأن ترحيل السند خفّض
    ذمم العميل أصلاً (على الحساب)، فالتوزيع لا يغيّر أي رصيد دفتري؛ يُحدِّث
    `amount_paid` على الفاتورة ويربط السند بها فقط. إن لم يكن السند مرحّلاً بعد
    فالصفوف تُنشأ فحسب ويتولّى `post_customer_payment` القيود و`amount_paid`.

    allocations: [{"invoice": <id>, "amount": <Decimal|str>}, ...]
    """
    rows = [
        (int(a["invoice"]), Decimal(str(a.get("amount") or "0")))
        for a in (allocations or [])
    ]
    # كم يسدّد كل توزيع من فاتورته بعملتها — حين لا يكفي سعر السند للتحويل.
    stated_rows = [a.get("amount_in_invoice_currency") for a in (allocations or [])]
    if not rows:
        raise ValidationError("لا توزيعات مُرسَلة.")
    if any(amt <= 0 for _inv_id, amt in rows):
        raise ValidationError("مبلغ التوزيع يجب أن يكون أكبر من صفر.")

    with transaction.atomic():
        payment = _lock_customer_payments([payment.pk])[0]
        if PartyRefundAllocation.objects.filter(refund=payment).exists():
            raise ValidationError("سند الاسترداد لا يُوزَّع على فواتير — يُطفئ الفائض وحده.")
        is_refund = (
            (getattr(payment, "kind", None) or CustomerPayment.KIND_RECEIPT)
            == CustomerPayment.KIND_REFUND
        )
        from .party_surplus import refund_sources_total, refunded_total

        already = (
            PaymentAllocation.objects.filter(payment=payment).aggregate(t=Sum("amount"))["t"]
            or Decimal("0")
        ) + refunded_total("customer_payment", payment.pk) + refund_sources_total(payment)
        total_new = sum((amt for _inv_id, amt in rows), Decimal("0"))
        if already + total_new > Decimal(str(payment.amount)) + DEC:
            raise ValidationError(
                f"مجموع التوزيعات ({already + total_new}) يتجاوز مبلغ السند "
                f"({payment.amount}). المتاح للتوزيع: {Decimal(str(payment.amount)) - already}."
            )

        contexts = _lock_invoices_with_linked_originals(
            {inv_id for inv_id, _amt in rows}, tenant_id=payment.tenant_id,
        )
        invoices = {invoice_id: context[0] for invoice_id, context in contexts.items()}
        linked_originals = [
            original for _returned, original in contexts.values() if original is not None
        ]
        collectible_sources = [
            inv for inv in invoices.values()
            if inv.invoice_kind == SalesInvoice.INVOICE_KIND_SALE
        ] + linked_originals
        collectible_summaries = linked_return_credit_summary(collectible_sources)
        return_credits = sales_return_open_credit([
            inv for inv in invoices.values()
            if inv.invoice_kind == SalesInvoice.INVOICE_KIND_SALE_RETURN
        ])
        incoming_by_invoice: dict[int, Decimal] = {}
        refund_increments_by_original: dict[int, Decimal] = {}
        prepared_allocations: list[tuple[SalesInvoice, Decimal, Decimal, Decimal]] = []
        for (inv_id, amt), stated_in in zip(rows, stated_rows):
            inv = invoices.get(inv_id)
            if inv is None:
                raise ValidationError(f"الفاتورة #{inv_id} غير موجودة في هذه الشركة.")
            if inv.customer_id != payment.partner_id:
                raise ValidationError(
                    f"الفاتورة #{inv.invoice_number} لا تخص نفس العميل."
                )
            if inv.status != SalesInvoice.STATUS_POSTED:
                raise ValidationError(f"الفاتورة #{inv.invoice_number} غير مرحّلة.")
            if is_refund and inv.invoice_kind != SalesInvoice.INVOICE_KIND_SALE_RETURN:
                raise ValidationError(
                    f"سند ردّ الدفعة لا يُوزَّع إلا على مرتجع بيع "
                    f"(المستند #{inv.invoice_number} ليس مرتجع بيع)."
                )
            if not is_refund and inv.invoice_kind == SalesInvoice.INVOICE_KIND_SALE_RETURN:
                raise ValidationError(
                    f"لا يجوز توزيع سند قبض على مرتجع البيع #{inv.invoice_number}."
                )

            amount_in_inv_curr, conv_rate = allocation_in_invoice_currency(
                amt, pay_currency=payment.currency_id, pay_rate=payment.exchange_rate,
                invoice_currency=inv.currency_id, stated_in_invoice=stated_in,
            )
            remaining = _allocation_open_amount(
                inv,
                collectible_summaries=collectible_summaries,
                return_credits=return_credits,
            )
            incoming = incoming_by_invoice.get(inv.pk, Decimal("0.00")) + amount_in_inv_curr
            if incoming > remaining + DEC:
                if is_refund:
                    raise ValidationError(
                        f"مبلغ ردّ الدفعة الموزّع ({incoming}) يتجاوز المتبقي على "
                        f"مرتجع البيع #{inv.invoice_number} ({remaining})."
                    )
                raise ValidationError(
                    f"مبلغ التوزيع ({incoming}) يتجاوز المتبقي على "
                    f"الفاتورة #{inv.invoice_number} ({remaining})."
                )
            incoming_by_invoice[inv.pk] = incoming
            # T-ARINT: نفس الحارس المستقلّ عن amount_paid المطبَّق في الترحيل.
            # قبل ترحيل السند لا يُحتسب توزيعه بعد — يحرسه `post_customer_payment`.
            if payment.is_posted:
                guard_invoice_allocation_total(inv, incoming=amount_in_inv_curr)
            if is_refund and _consumes_original_cash_cap(inv, collectible_summaries):
                refund_increments_by_original[inv.original_invoice_id] = (
                    refund_increments_by_original.get(inv.original_invoice_id, Decimal("0.00"))
                    + amount_in_inv_curr
                )
            prepared_allocations.append((inv, amt, amount_in_inv_curr, conv_rate))

        originals_by_id = {
            original.pk: original
            for _returned, original in contexts.values()
            if original is not None
        }
        for original_id, incoming in refund_increments_by_original.items():
            _guard_shared_sales_return_refund_cap(
                originals_by_id[original_id], incoming=incoming,
            )

        for inv, amt, amount_in_inv_curr, conv_rate in prepared_allocations:
            PaymentAllocation.objects.create(
                tenant_id=payment.tenant_id,
                payment=payment,
                invoice=inv,
                amount=amt,
                amount_in_invoice_currency=amount_in_inv_curr,
                conversion_rate=conv_rate,
            )
            if payment.is_posted:
                inv.amount_paid = Decimal(str(inv.amount_paid)) + amount_in_inv_curr
                inv.save(update_fields=["amount_paid"])
            logger.info(
                "Payment %s allocated %s → invoice %s (posted=%s)",
                payment.id, amt, inv.invoice_number, payment.is_posted,
            )

        create_audit_log(
            tenant=payment.tenant,
            user=user,
            action="ALLOCATE",
            model_name="CustomerPayment",
            object_id=payment.id,
            change_details=(
                f"Allocated {total_new} to {len(rows)} invoice(s); "
                f"total allocated={already + total_new} of {payment.amount}"
            ),
        )

    return payment


def deallocate_customer_payment(
    allocation: PaymentAllocation, *, user=None
) -> CustomerPayment:
    """A1-3: فكّ توزيعٍ واحد من سند قبض — عكس `allocate_customer_payment`.

    ربطٌ يُحلّ بلا قيد: الذمم خُفِّضت وقت ترحيل السند، فالمبلغ يعود «على الحساب»
    (رصيداً لصالح العميل) ويُوزَّع لاحقاً. على السند المرحّل يُنقَص `amount_paid`
    بمبلغ التوزيع بعملة الفاتورة — نفس حلقة `unpost_customer_payment`.

    يُرفض حيث يترك الفكّ الدفاترَ تكذب — والمخرج فيهما قائمٌ أصلاً:
    - سندٌ مرحّل بعملةٍ غير عملة الفاتورة: `post_customer_payment` يسدّد الذمم
      بقيمة الفاتورة المحوّلة ويقيّد الفرق في «فروقات العملة» — قيدٌ لا يُعكَس
      هنا، فالمخرج التراجع عن ترحيل السند.
    - سند التسوية التلقائية لفاتورة بيع نقدية: يُحرَّر مع إلغاء ترحيل فاتورته
      (`release_auto_cash_settlement`)، وتمييزُ بياناته القديمة يعتمد التوزيع نفسه.
    """
    with transaction.atomic():
        payment = _lock_customer_payments([allocation.payment_id])[0]
        alloc = (
            PaymentAllocation.objects.select_related("invoice")
            .filter(pk=allocation.pk, payment=payment).first()
        )
        if alloc is None:
            raise ValidationError("التوزيع غير موجود على هذا السند.")
        inv = alloc.invoice
        if payment.is_posted:
            if payment.currency_id != inv.currency_id:
                raise ValidationError(
                    f"لا يمكن فكّ توزيع السند #{payment.id} عن الفاتورة "
                    f"{inv.invoice_number}: عملتاهما مختلفتان ورُحِّل فرق العملة مع "
                    "السند. ألغِ ترحيل السند ثم أعد توزيعه."
                )
            if is_auto_cash_settlement(payment, inv):
                raise ValidationError(
                    f"السند #{payment.id} تسويةٌ تلقائية للفاتورة النقدية "
                    f"{inv.invoice_number} — لا يُفكّ توزيعه. ألغِ ترحيل الفاتورة بدلاً من ذلك."
                )
            _reverse_allocations_amount_paid([alloc])
        amount = alloc.amount
        alloc.delete()
        create_audit_log(
            tenant=payment.tenant,
            user=user,
            action="DEALLOCATE",
            model_name="CustomerPayment",
            object_id=payment.id,
            change_details=(
                f"Deallocated {amount} from invoice {inv.invoice_number} "
                f"(posted={payment.is_posted})"
            ),
        )
    logger.info(
        "Payment %s deallocated %s ← invoice %s (posted=%s)",
        payment.id, amount, inv.invoice_number, payment.is_posted,
    )
    return payment


def credit_preview_for_sale(
    *,
    tenant_id: int,
    partner_id: int,
    proposed_total: Decimal,
    exclude_invoice_id: int | None = None,
) -> dict:
    """معاينة حد الائتمان قبل الترحيل (وللمسودة من الواجهة)."""
    partner = Partner.objects.filter(pk=partner_id, tenant_id=tenant_id).first()
    if not partner:
        raise ValidationError("عميل غير موجود.")
    open_bal = _partner_open_balance_excluding_invoice(partner, exclude_invoice_id)
    prop = Decimal(str(proposed_total)).quantize(DEC)
    limit = partner.credit_limit
    projected = open_bal + prop
    would_exceed = limit is not None and projected > Decimal(str(limit)) + DEC
    return {
        "credit_limit": str(limit) if limit is not None else None,
        "open_balance": str(open_bal),
        "proposed_total": str(prop),
        "projected_balance": str(projected),
        "would_exceed": would_exceed,
    }
