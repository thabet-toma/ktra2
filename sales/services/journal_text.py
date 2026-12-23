"""نصوص وصف قيود الفاتورة وسند القبض ومزامنة ملاحظاتهما."""

from __future__ import annotations

from sales.models import CustomerPayment


#: ملاحظة فاتورة البيع في آخر وصف قيدها: «… — العميل · الملاحظة».
INVOICE_NOTES_MARK = "· "


def customer_payment_note_text(payment, notes: str | None = None) -> str:
    """أوّل وصف قيد سند القبض: ملاحظته (أو `notes`)، وإلا «تحصيل عميل …»/«ردّ دفعة للعميل …»."""
    text = payment.notes if notes is None else notes
    if text:
        return text
    is_refund = (getattr(payment, "kind", None) or CustomerPayment.KIND_RECEIPT) == CustomerPayment.KIND_REFUND
    return f"{'ردّ دفعة للعميل' if is_refund else 'تحصيل عميل'} {payment.partner.name}"


def sync_customer_payment_journal_text(payment, before: dict, *, user=None) -> int:
    """ملاحظة سند القبض المرحَّل عُدِّلت: أوّلُ وصفِ كلّ قيدٍ له يتبعها — والباقي كما هو."""
    from accounting.services import rewrite_journal_texts

    old = customer_payment_note_text(payment, before.get("notes") or "")
    new = customer_payment_note_text(payment)

    def header(desc: str):
        return new + desc[len(old):] if desc.startswith(old) else None

    return rewrite_journal_texts(payment.tenant, reference=("CUSTOMER_PAYMENT", payment.pk), header=header,
                                 user=user, source=f"ملاحظة سند القبض #{payment.pk}")


def sync_sales_invoice_journal_text(invoice, before: dict, *, user=None) -> int:
    """ملاحظة فاتورة البيع المرحّلة عُدِّلت: ذيلُ وصف قيدها («· الملاحظة») يتبعها."""
    from accounting.services import rewrite_journal_texts

    old, new = before.get("notes") or "", invoice.notes or ""

    def header(desc: str):
        if old:
            pos = desc.rfind(f" {INVOICE_NOTES_MARK}{old}")
            if pos < 0:
                return None  # الوصف لم يُشتقّ منها (قديمٌ أو مقطوع) — لا يُمسّ.
            desc = desc[:pos]
        elif f" {INVOICE_NOTES_MARK}" in desc:
            return None
        return desc + (f" {INVOICE_NOTES_MARK}{new}" if new else "")

    # قيدُ الفاتورة نفسه لا كلُّ ما على مرجعها — قيودُ «تحصيل نقدي» القديمة تحمل المرجعَ نفسه.
    return rewrite_journal_texts(invoice.tenant, journal_ids=[invoice.journal_id], header=header,
                                 user=user, source=f"ملاحظة فاتورة البيع {invoice.invoice_number}")
