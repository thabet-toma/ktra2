"""ملخّص دفع فاتورة الشراء واستحقاق المورد والاستعلامات المجمّعة، وحارس الدفعات عند إلغاء الترحيل."""

import logging
from decimal import Decimal

from django.core.exceptions import ValidationError

from accounting.models import Cheque
from core.payments import document_payment_summary

from .common import DEC
from .import_charges import (
    purchase_journal_settlement_debit,
    _is_import_supplier_doc,
    import_deal_payments_ap_debit,
    import_invoice_ap_credit,
    purchase_invoice_fees_total,
    import_invoice_tax_payable,
)

logger = logging.getLogger(__name__)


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
    `sales/services/settlement_checks.py` (`is_auto_cash_settlement`).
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
