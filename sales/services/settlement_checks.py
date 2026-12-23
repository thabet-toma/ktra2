"""فحوص تسوية القبض وقيود الذمم وحارس السندات قبل إلغاء الترحيل."""

from __future__ import annotations

import logging
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Sum

from accounting.models import JournalLine

from sales.models import (
    CustomerPayment,
    PaymentAllocation,
    SalesInvoice,
)

from .calc import _resolve_ar_account

logger = logging.getLogger("sales.services")

DEC = Decimal("0.01")


def _auto_settlement_note(invoice: SalesInvoice) -> str:
    """توقيع سند التسوية النقدية التلقائي — يُطابَق عليه في البيانات القديمة."""
    return f"تحصيل نقدي تلقائي — فاتورة {invoice.invoice_number}"


def invoice_journal_debits_ar(invoice: SalesInvoice) -> bool:
    """هل يحتوي قيد الفاتورة سطراً مديناً على حساب ذمم العميل؟

    فواتير نقدية قديمة رُحّلت بنمط «Dr صندوق / Cr مبيعات» بلا سطر ذمم إطلاقاً؛
    إنشاء سند قبض لها يُدائن ذمماً لم تُمدَّن (ازدواج نقدية + دائن بلا مقابل).
    """
    if not invoice.journal_id:
        return False
    try:
        ar = _resolve_ar_account(invoice)
    except ValidationError:
        return False
    return JournalLine.objects.filter(
        journal_id=invoice.journal_id, account_id=ar.id, debit__gt=0,
    ).exists()


def invoice_journal_settlement_credit(invoice: SalesInvoice) -> Decimal:
    """T3: ما سُوّي **داخل قيد الفاتورة نفسه** — مجموع دائن الذمم فيه.

    قبل T1 كانت الشيكات المرفقة (والنقد قبل ذلك) تُرحَّل سطرين داخل قيد الفاتورة
    — مدين «شيكات برسم التحصيل»/صندوق ÷ دائن ذمم — وتزيد `amount_paid` بلا صفّ
    `PaymentAllocation`. تلك القيود متوازنة وصحيحة: الفرقُ الناتج في `amount_paid`
    أثرٌ تاريخي لا فساد، ولفّه بسند لاحق يُدائن الذمم مرّتين. لذلك يُصنَّف ولا
    يُصلَح — انظر `audit_ar_integrity`.

    البيعُ وحده: مرجع البيع يُدائن الذمم **بحكم تعريفه** لا تسويةً، فلا يُقاس.
    """
    if (invoice.invoice_kind or SalesInvoice.INVOICE_KIND_SALE) != SalesInvoice.INVOICE_KIND_SALE:
        return Decimal("0")
    if not invoice.journal_id:
        return Decimal("0")
    try:
        ar = _resolve_ar_account(invoice)
    except ValidationError:
        return Decimal("0")
    total = JournalLine.objects.filter(
        journal_id=invoice.journal_id, account_id=ar.id, credit__gt=0,
    ).aggregate(total=Sum("credit"))["total"]
    return Decimal(str(total or 0)).quantize(DEC)


def is_auto_cash_settlement(payment: CustomerPayment, invoice: SalesInvoice) -> bool:
    """هل هذا السند هو تسوية الفاتورة النقدية التلقائية (لا سند مستخدم)؟

    العلامة الصريحة (`auto_settled_invoice`) هي المرجع. البيانات السابقة لها
    تُطابَق بتوقيع صارم: نصّ الملاحظات الذي يولّده الكود + توزيع وحيد على هذه
    الفاتورة نفسها — فلا يُلتقط سند مستخدم بالخطأ.
    """
    if payment.auto_settled_invoice_id == invoice.pk:
        return True
    if (payment.notes or "").strip() != _auto_settlement_note(invoice):
        return False
    allocs = list(payment.allocations.all())
    return len(allocs) == 1 and allocs[0].invoice_id == invoice.pk


def guard_invoice_payments_before_unpost(
    invoice: SalesInvoice, *, action_label: str = "إلغاء ترحيل"
) -> None:
    """T-ARINT: يمنع إلغاء ترحيل فاتورة عليها سندات قبض مرحّلة.

    الجذر المُصلَح: إلغاء الترحيل كان يصفّر `amount_paid` ويحذف قيود الفاتورة
    وحدها، فيبقى سند القبض مرحّلاً وقيده يُدائن ذمم العميل بلا مقابل، ويبقى صفّ
    التوزيع يتيماً يُدفع مرة ثانية عند أي تسوية لاحقة. مرآةُ حارس الاعتمادية
    الموجود في `unpost_document` لحركات المخزون.

    CHQ-2: ويحرس معه شيكات الفاتورة المرفقة — سندُ تسويتها التلقائي يُحرَّر
    بالحذف (`release_auto_cash_settlement`) لا عبر `unpost_customer_payment`،
    فحارس السند لا يمرّ عليها وتبقى الثغرة مفتوحة من باب الفاتورة.
    """
    from accounting.models import Cheque
    from accounting.services import guard_document_cheques_before_unpost

    guard_document_cheques_before_unpost(
        list(Cheque.objects.filter(
            tenant_id=invoice.tenant_id, sales_invoice=invoice)),
        document_label=f"الفاتورة {invoice.invoice_number}",
        action_label=action_label,
    )
    from sales.models import CreditDebitNoteAllocation

    notes = list(
        CreditDebitNoteAllocation.objects.filter(sales_invoice=invoice, note__status="posted")
        .select_related("note")
    )
    if notes:
        listing = "، ".join(f"{a.note.note_number} ({Decimal(str(a.amount)).quantize(DEC)})" for a in notes)
        raise ValidationError(
            f"تعذّر {action_label} الفاتورة {invoice.invoice_number}: إشعاراتٌ موزَّعة عليها ({listing}). "
            f"فكّ توزيعها أولاً من شاشة الإشعارات."
        )
    rows = list(
        PaymentAllocation.objects.filter(
            invoice=invoice, payment__is_posted=True,
        ).select_related("payment")
    )
    if not rows:
        return
    listing = "، ".join(
        f"سند #{r.payment_id} ({Decimal(str(r.amount)).quantize(DEC)})" for r in rows
    )
    logger.warning(
        "unpost blocked for invoice %s: %d posted payment allocation(s)",
        invoice.invoice_number, len(rows),
    )
    raise ValidationError(
        f"تعذّر {action_label} الفاتورة {invoice.invoice_number}: توجد سندات قبض "
        f"مرحّلة موزّعة عليها ({listing}). ألغِ ترحيل هذه السندات (أو احذفها) "
        f"أولاً ثم أعد المحاولة."
    )
