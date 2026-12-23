"""ردّ دفعة مرتجع البيع التلقائي وتحريره عند فكّ الترحيل."""

from __future__ import annotations

import logging
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from accounting.services import (
    require_payment_rate,
    unpost_document,
)

from sales.models import (
    CustomerPayment,
    PaymentAllocation,
    SalesInvoice,
    SalesSettings,
)

from .allocation_guards import (
    posted_allocations_total,
    calculate_sales_return_refund_caps,
    _lock_customer_payments,
    _lock_invoices_with_linked_originals,
    _validate_linked_sales_return,
)
from .customer_payments import post_customer_payment
from .cash_settlement import _resolve_settlement_cash_account_id

logger = logging.getLogger("sales.services")

DEC = Decimal("0.01")


def release_auto_sales_return_refund(invoice: SalesInvoice, *, user=None) -> dict:
    """يحرّر الردّ التلقائي وفق ترتيب القفل: السندات ثم المرتجع وأصله."""
    with transaction.atomic():
        payment_ids = list(
            CustomerPayment.objects.filter(
                tenant_id=invoice.tenant_id,
                refund_for_invoice_id=invoice.pk,
            ).order_by("pk").values_list("pk", flat=True)
        )
        payments = _lock_customer_payments(
            payment_ids, tenant_id=invoice.tenant_id,
        )
        locked = _lock_invoices_with_linked_originals(
            [invoice.pk], tenant_id=invoice.tenant_id,
        )
        returned, _original = locked.get(invoice.pk, (invoice, None))
        fresh_payment_ids = list(
            CustomerPayment.objects.filter(
                tenant_id=returned.tenant_id,
                refund_for_invoice_id=returned.pk,
            ).order_by("pk").values_list("pk", flat=True)
        )
        if fresh_payment_ids != payment_ids:
            raise ValidationError(
                f"تغيّرت سندات ردّ الدفعة للمرتجع #{returned.invoice_number} "
                "أثناء تأمين المعاملة؛ أعد المحاولة."
            )
        return _release_auto_sales_return_refund_locked(
            returned, payments=payments, user=user,
        )


def _release_auto_sales_return_refund_locked(
    invoice: SalesInvoice, *, payments: list[CustomerPayment], user=None,
) -> dict:
    """T-ARINT / issue #167: يحرّر سند ردّ الدفعة التلقائي والشيكات المُعادة مع مرتجع البيع.

    يُستدعى قبل إلغاء ترحيل مرتجع البيع وقبل `guard_invoice_payments_before_unpost`:
      1. يحذف سند ردّ الدفعة التلقائي (المملوك للمرتجع عبر `refund_for_invoice`)
         مع قيوده عبر `unpost_document`.
      2. يعيد الشيكات التي أُرجعت تلقائياً بهذا الترحيل إلى حالة «وارد في المحفظة»
         ('Received') ويحذف قيد حركة الإرجاع (CHEQUE_RETURN_TO_CUSTOMER).
    سندات ردّ الدفعة التي أنشأها المستخدم لا تُمَسّ — يحرسها فحص الذمم التالي.
    """
    released_vouchers: list[int] = []
    for payment in payments:
        if payment.is_posted:
            unpost_document(
                tenant_id=payment.tenant_id,
                reference_id=payment.id,
                journal_reference_types=["CUSTOMER_PAYMENT"],
                user=user,
                document_label=f"سند ردّ دفعة تلقائي #{payment.id}",
            )
        payment_id = payment.id
        payment.delete()  # صفوف التوزيع تُحذف تلقائياً (CASCADE)
        released_vouchers.append(payment_id)
        logger.info(
            "Released auto refund payment %s of return invoice %s (unpost).",
            payment_id, invoice.invoice_number,
        )

    restored_cheques: list[int] = []
    from accounting.models import ChequeMovement

    # الوسمُ البنيويّ وحدَه يحدّد ما أعاده **هذا** الترحيل. وتفريغُه بعد التحرير
    # (لا حذفُ الصفّ) يجعل إعادةَ الترحيل تختم حركةً جديدة ولا تلتقط القديمة.
    movements = list(
        ChequeMovement.objects.filter(
            sales_return_id=invoice.pk,
            movement_type="return_to_customer",
        ).select_related("cheque", "journal")
    )
    for m in movements:
        if m.journal_id:
            unpost_document(
                tenant_id=invoice.tenant_id,
                reference_id=m.pk,
                journal_reference_types=["CHEQUE_RETURN_TO_CUSTOMER"],
                user=user,
                document_label=f"حركة إرجاع شيك #{m.cheque.cheque_number}",
            )
        chq = m.cheque
        chq.status = "Received"
        chq.save(update_fields=["status"])
        restored_cheques.append(chq.pk)
        # سجلُّ الشيك لا يُمحى: الرجوعُ يُكتب حركةً كما يفعل
        # `record_document_cheque_unposting` عند تحرير شيكات السند. حذفُ الصفّ
        # كان يمحو أهمَّ حلقةٍ في حياة الورقة — خرجت للعميل ثم عادت — فيقرأ
        # السجلُّ كأنّ شيئاً لم يقع.
        ChequeMovement.objects.create(
            cheque=chq,
            movement_type="revert",
            notes=f"إلغاء ترحيل مرتجع البيع {invoice.invoice_number} — عادت الورقة للمحفظة",
            created_by=user,
        )
        m.sales_return = None
        m.save(update_fields=["sales_return"])
        logger.info(
            "Restored cheque %s to Received from return invoice %s (unpost).",
            chq.cheque_number, invoice.invoice_number,
        )

    return {
        "released_vouchers": released_vouchers,
        "restored_cheques": restored_cheques,
    }


def _process_sales_return_refund(
    invoice: SalesInvoice,
    *,
    user=None,
    refund_choice: dict | None = None,
) -> None:
    """T-ARINT / issue #167: ردّ ما دفعه الزبون عند ترحيل مرتجع البيع.

    يُنفَّذ داخل نفس معاملة ترحيل مرتجع البيع:
      1. الورق أولاً: إرجاع شيكات الفاتورة الأصلية التي ما زالت في المحفظة ('Received')
         أقدم استحقاقاً أولاً، بما لا يتجاوز إجمالي المرتجع (الشيك كاملاً أو لا شيء).
      2. النقد ثانياً: ضمن سقف النقد (cash_cap)، يُنشأ سند ردّ دفعة (CustomerPayment)
         بـ kind=refund على صندوق الشركة الافتراضي ومملوكاً للمرتجع (refund_for_invoice).
      3. ما لم يُغطّه النقد ولا الورق يبقى رصيداً دائناً للزبون، ويُسجَّل في ملخص الردّ.
    """
    caller_invoice = invoice
    if (invoice.invoice_kind or SalesInvoice.INVOICE_KIND_SALE) != SalesInvoice.INVOICE_KIND_SALE_RETURN:
        return

    # يستدعيه ترحيل الفاتورة داخل المعاملة نفسها. نعيد جلب المرتجع وأصله المقفّلين
    # قبل فحص أي توزيع أو اختيار سقف، حتى لا يقرأ شقيقان قدرة الأصل نفسها.
    if invoice.original_invoice_id:
        locked = _lock_invoices_with_linked_originals(
            [invoice.pk], tenant_id=invoice.tenant_id,
        )
        invoice, original = locked.get(invoice.pk, (invoice, None))
        _validate_linked_sales_return(invoice, original)

    # تفادي التكرار عند وجود سند رد مسبق أو توزيعات مرحلة
    if CustomerPayment.objects.filter(
        tenant_id=invoice.tenant_id, refund_for_invoice_id=invoice.pk, is_posted=True
    ).exists():
        return
    if posted_allocations_total(invoice.pk) > 0:
        return

    orig = original if invoice.original_invoice_id else None
    return_total = Decimal(str(invoice.grand_total or 0)).quantize(DEC)

    # التحقق من وجود فاتورة أصلية
    if not orig:
        if refund_choice is not None:
            chosen_cheque_ids = refund_choice.get("cheque_ids") or []
            chosen_cash = Decimal(str(refund_choice.get("cash_amount") or 0)).quantize(DEC)
            if chosen_cheque_ids or chosen_cash > 0:
                raise ValidationError("لا يمكن ردّ دفعة لمرتجع بيع غير مربوط بفاتورة بيع أصلية.")
        caller_invoice._refund_summary = {
            "paper_amount": "0.00",
            "cheque_numbers": [],
            "cheque_ids": [],
            "cash_amount": "0.00",
            "credit_balance": str(return_total),
            "voucher_id": None,
        }
        return

    # حساب سقفَي النقد والورق
    caps = calculate_sales_return_refund_caps(orig, current_return=invoice)
    cash_cap = caps["cash_cap"]
    paper_cheques = caps["paper_cheques"]

    if refund_choice is None:
        ss = SalesSettings.objects.filter(tenant_id=invoice.tenant_id).first()
        auto_refund = ss.auto_refund_on_sales_return if ss else False
        if not auto_refund:
            # الإعداد معطّل ولم يُرسل اختيار صريح: لا شيء يُردّ الآن
            caller_invoice._refund_summary = {
                "paper_amount": "0.00",
                "cheque_numbers": [],
                "cheque_ids": [],
                "cash_amount": "0.00",
                "credit_balance": str(return_total),
                "voucher_id": None,
            }
            return
        is_automatic = True
    else:
        is_automatic = False

    if is_automatic:
        # الورق أولاً، أقدم استحقاقاً أولاً، الشيك كاملاً أو لا شيء
        selected_cheques = []
        paper_total = Decimal("0.00")
        running_needed = return_total
        for chq in paper_cheques:
            chq_amt = Decimal(str(chq.amount or 0)).quantize(DEC)
            if chq_amt <= running_needed:
                selected_cheques.append(chq)
                paper_total += chq_amt
                running_needed -= chq_amt
            else:
                # شيك أكبر من المتبقي يُتخطّى كاملاً
                continue

        # النقد ثانياً: للمتبقي ضمن سقف النقد
        cash_to_refund = min(running_needed, cash_cap)
    else:
        if not isinstance(refund_choice, dict):
            raise ValidationError("بيانات الرد يجب أن تكون كائناً يحتوي على cheque_ids و cash_amount.")

        chosen_cheque_ids = refund_choice.get("cheque_ids") or []
        try:
            chosen_cash = Decimal(str(refund_choice.get("cash_amount") or 0)).quantize(DEC)
        except Exception:
            raise ValidationError("مبلغ الرد النقدي غير صالح.")

        if not chosen_cheque_ids and chosen_cash == Decimal("0.00"):
            # اختيار صريح بعدم رد شيء الآن
            caller_invoice._refund_summary = {
                "paper_amount": "0.00",
                "cheque_numbers": [],
                "cheque_ids": [],
                "cash_amount": "0.00",
                "credit_balance": str(return_total),
                "voucher_id": None,
            }
            return

        available_map = {c.pk: c for c in paper_cheques}
        selected_cheques = []
        for cid in chosen_cheque_ids:
            if cid not in available_map:
                raise ValidationError(
                    f"الشيك رقم #{cid} ليس في المحفظة (بحالة وارد) أو لا يتبع الفاتورة الأصلية #{orig.invoice_number}."
                )
            selected_cheques.append(available_map[cid])

        paper_total = sum(
            (Decimal(str(c.amount or 0)) for c in selected_cheques), Decimal("0.00")
        ).quantize(DEC)
        if paper_total > return_total:
            raise ValidationError(
                f"مجموع الشيكات المختارة ({paper_total}) يتجاوز إجمالي مرتجع البيع ({return_total})."
            )

        if chosen_cash < 0:
            raise ValidationError("مبلغ الرد النقدي لا يجوز أن يكون سالباً.")
        if chosen_cash > cash_cap:
            raise ValidationError(
                f"المبلغ النقدي المطلوب رده ({chosen_cash}) يتجاوز سقف النقد المقبوض فعلاً ({cash_cap})."
            )
        if paper_total + chosen_cash > return_total:
            raise ValidationError(
                f"مجموع الرد (شيكات {paper_total} + نقد {chosen_cash}) يتجاوز إجمالي مرتجع البيع ({return_total})."
            )
        cash_to_refund = chosen_cash

    # تنفيذ تحويل الشيكات عبر transfer_cheque
    from accounting.services import transfer_cheque

    for chq in selected_cheques:
        transfer_cheque(
            chq.pk,
            "return_to_customer",
            user=user,
            notes=f"إرجاع شيك للعميل بموجب مرتجع البيع {invoice.invoice_number}",
            # الوسمُ بنيويٌّ لا نصّيّ — عليه وحدَه يعتمد فكُّ الترحيل.
            sales_return_id=invoice.pk,
        )

    # تنفيذ الرد النقدي إن وُجد مبلغ
    payment = None
    if cash_to_refund > 0:
        cash_account_id = _resolve_settlement_cash_account_id(invoice)
        if not cash_account_id:
            logger.warning(
                "Sales return %s cannot be posted: cash refund required (%s) but "
                "no cash/bank account on the return, in SalesSettings, nor in COA.",
                invoice.invoice_number, cash_to_refund,
            )
            raise ValidationError(
                "المرتجع يتطلب ردّ دفعة نقدية للزبون ولا صندوق محدَّد على المرتجع ولا صندوق افتراضي للشركة — "
                "اختر حساب الصندوق/البنك أو اضبط الصندوق الافتراضي في إعدادات المبيعات."
            )

        cheque_nums = [c.cheque_number for c in selected_cheques]
        cheque_note_part = f" (مع إعادة الشيكات: {', '.join(cheque_nums)})" if cheque_nums else ""
        notes = f"ردّ دفعة لمرتجع البيع {invoice.invoice_number}{cheque_note_part}"

        payment = CustomerPayment.objects.create(
            tenant_id=invoice.tenant_id,
            partner_id=invoice.customer_id,
            payment_date=invoice.invoice_date,
            amount=cash_to_refund,
            currency_id=invoice.currency_id,
            exchange_rate=require_payment_rate(invoice.currency_id, invoice.exchange_rate),
            cash_or_bank_account_id=cash_account_id,
            kind=CustomerPayment.KIND_REFUND,
            refund_for_invoice=invoice,
            notes=notes,
        )
        PaymentAllocation.objects.create(
            tenant_id=invoice.tenant_id,
            payment=payment,
            invoice=invoice,
            amount=cash_to_refund,
        )
        post_customer_payment(payment, user=user)
        from core.activity import log_activity
        log_activity(
            action="payment", entity_type="customer_payment", entity_id=payment.id,
            entity_label=f"#{payment.id}", description="سند ردّ دفعة تلقائي",
            partner_ids=[payment.partner_id], tenant=invoice.tenant, user=user,
        )
        log_activity(
            action="post", entity_type="customer_payment", entity_id=payment.id,
            entity_label=f"#{payment.id}", description="ترحيل سند ردّ دفعة تلقائي",
            partner_ids=[payment.partner_id], tenant=invoice.tenant, user=user,
        )
        logger.info(
            "Auto-refunded sales return %s via customer payment %s (amount %s).",
            invoice.invoice_number, payment.id, cash_to_refund,
        )

    credit_balance = (return_total - paper_total - cash_to_refund).quantize(DEC)
    caller_invoice._refund_summary = {
        "paper_amount": str(paper_total),
        "cheque_numbers": [c.cheque_number for c in selected_cheques],
        "cheque_ids": [c.pk for c in selected_cheques],
        "cash_amount": str(cash_to_refund),
        "credit_balance": str(credit_balance),
        "voucher_id": payment.id if payment else None,
    }
