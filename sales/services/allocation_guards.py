"""حرّاس توزيعات السندات وسقوف ردّ مرتجع البيع وأقفال الفواتير."""

from __future__ import annotations

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Q, Sum

from sales.models import (
    CustomerPayment,
    PaymentAllocation,
    SalesInvoice,
)

from .calc import linked_return_credit_summary

DEC = Decimal("0.01")


def posted_allocations_total(invoice_id: int) -> Decimal:
    """T-ARINT: مجموع توزيعات السندات **المرحّلة** على فاتورة (بعملة الفاتورة).

    مصدر الحقيقة لما دُفع فعلاً — بخلاف `amount_paid` الذي تُصفّره مسارات إلغاء
    الترحيل من الخارج فيفقد أي قدرة على حراسة الازدواج.
    """
    total = Decimal("0")
    rows = PaymentAllocation.objects.filter(
        invoice_id=invoice_id, payment__is_posted=True,
    ).values_list("amount", "amount_in_invoice_currency")
    for amount, in_inv_currency in rows:
        total += Decimal(str(in_inv_currency if in_inv_currency is not None else amount))
    return total.quantize(DEC)


def calculate_sales_return_refund_caps(
    original_invoice: SalesInvoice | None,
    *,
    current_return: SalesInvoice | None = None,
) -> dict:
    """issue #167: حساب سقفَي الردّ لمرتجع البيع (نقد وورق) على الفاتورة الأصلية.

    - cash_cap: مجموع توزيعات الفاتورة الأصلية المرحّلة ناقصاً قيمة الشيكات التي
      لم تُحصَّل بعد (حالتها 'Received' في المحفظة أو 'Under_Collection' في البنك)،
      وناقصاً أي مبالغ نقدية رُدّت سابقاً لمراجيع أخرى على نفس الفاتورة الأصلية.
      الهدف الجوهري: الزبون الذي دفع بشيك مؤجل لا يسحب نقداً حقيقياً من الصندوق.
    - paper_cap: قيمة الشيكات التي ما زالت في المحفظة (بحالة 'Received' تحديداً)،
      مرتّبة حسب أقدم تاريخ استحقاق (oldest due date first).
    - paper_cheques: قائمة كائنات الشيكات المؤهلة للرد الورقي.
    """
    if original_invoice is None:
        return {
            "cash_cap": Decimal("0.00"),
            "paper_cap": Decimal("0.00"),
            "paper_cheques": [],
            "posted_allocations": Decimal("0.00"),
            "uncollected_cheques_total": Decimal("0.00"),
        }

    from accounting.models import Cheque

    orig_posted = posted_allocations_total(original_invoice.pk)

    orig_cheques = list(
        Cheque.objects.filter(tenant_id=original_invoice.tenant_id).filter(
            Q(sales_invoice_id=original_invoice.pk)
            | Q(customer_payment__allocations__invoice_id=original_invoice.pk)
        ).distinct()
    )

    # الطرحُ بحالة **الوصول** لا بحالة الانتظار: كلُّ ورقةٍ لم تصر مالاً في
    # الصندوق تُطرح، أيّاً كانت حالتُها الآن. القراءةُ المعكوسة («اطرح ما هو في
    # المحفظة أو برسم التحصيل») كانت تُسقط الورقةَ من الطرح متى غادرت الحالتين
    # — رُدَّت لصاحبها أو ارتدّت أو ظُهِّرت — بينما تبقى داخل «التوزيعات
    # المرحّلة»، فتتحوّل قيمتُها إلى نقدٍ قابلٍ للصرف. وهو عينُ ما وُضع السقفُ
    # ليمنعه، بل أسوأ: نقدٌ يخرج مقابل ورقةٍ أعدناها بأيدينا.
    CHEQUE_STATUSES_MEANING_MONEY_ARRIVED = ("Collected", "Settled")
    uncollected_cheques = [
        c for c in orig_cheques
        if c.status not in CHEQUE_STATUSES_MEANING_MONEY_ARRIVED
    ]
    uncollected_total = sum(
        (Decimal(str(c.amount or 0)) for c in uncollected_cheques),
        Decimal("0.00"),
    ).quantize(DEC)

    return_rows = linked_return_credit_summary([original_invoice])[original_invoice.pk]["returns"]
    prior_refunded_cash = sum(
        (
            values["cash_refunded"]
            for return_id, values in return_rows.items()
            if not current_return or return_id != current_return.pk
        ),
        Decimal("0.00"),
    )

    cash_cap = max(
        orig_posted - uncollected_total - Decimal(str(prior_refunded_cash)),
        Decimal("0.00"),
    ).quantize(DEC)

    paper_cheques = sorted(
        [c for c in orig_cheques if c.status == "Received"],
        key=lambda c: (c.due_date is None, c.due_date, c.id),
    )
    paper_cap = sum(
        (Decimal(str(c.amount or 0)) for c in paper_cheques),
        Decimal("0.00"),
    ).quantize(DEC)

    return {
        "cash_cap": cash_cap,
        "paper_cap": paper_cap,
        "paper_cheques": paper_cheques,
        "posted_allocations": orig_posted,
        "uncollected_cheques_total": uncollected_total,
    }


def invoice_pending_payment_total(invoice: SalesInvoice) -> Decimal:
    """T-INTENT: الدفعة المرفقة بمسودة — نقدٌ منويّ + شيكات مسودة، بلا ترحيل.

    قاعدةٌ واحدة يقرأها التفصيل والقائمة معاً. لا تدخل `amount_paid` ولا تغيّر
    `payment_status` — فما لم يُرحَّل ليس مدفوعاً في الدفاتر — لكنها تُعرَض على
    الفاتورة نفسها كي لا تكذب شاشةٌ أدخل فيها المستخدم دفعةً ثم لم يرَ لها أثراً.

    تقرأ `pending_cheques_total` المحقونة بالتعليق إن وُجدت، فلا استعلامٌ لكل صفّ
    في القائمة.
    """
    if invoice.status != SalesInvoice.STATUS_DRAFT:
        return Decimal("0.00")
    cheques_total = getattr(invoice, "pending_cheques_total", None)
    if cheques_total is None:
        from accounting.models import Cheque

        cheques_total = Cheque.objects.filter(
            sales_invoice_id=invoice.pk, status="Draft",
            customer_payment__isnull=True,
        ).aggregate(total=Sum("amount"))["total"]
    return (
        Decimal(str(invoice.attached_cash_amount or 0))
        + Decimal(str(cheques_total or 0))
    ).quantize(DEC)


def guard_invoice_allocation_total(invoice: SalesInvoice, *, incoming: Decimal) -> None:
    """T-ARINT: يمنع تجاوز مجموع التوزيعات المرحّلة إجماليَّ الفاتورة.

    يُستدعى دائماً **داخل معاملة وبعد قفل صفّ الفاتورة** (select_for_update) —
    نفس نمط `post_customer_payment` — فلا يتسلّل سندان متزامنان على نفس الفاتورة.
    """
    from .note_allocation import posted_invoice_settled_total

    grand = Decimal(str(invoice.grand_total or 0)).quantize(DEC)
    # والإشعارات الموزَّعة معها — تُطفئ الفاتورة كالسندات.
    total = (posted_invoice_settled_total(invoice.pk) + Decimal(str(incoming))).quantize(DEC)
    if total > grand + DEC:
        if invoice.invoice_kind == SalesInvoice.INVOICE_KIND_SALE_RETURN:
            raise ValidationError(
                f"مجموع مبالغ ردّ الدفعة الموزّعة على مرتجع البيع #{invoice.invoice_number} "
                f"({total}) يتجاوز إجمالي المرتجع ({grand})."
            )
        raise ValidationError(
            f"مجموع التوزيعات المرحّلة على الفاتورة #{invoice.invoice_number} "
            f"({total}) يتجاوز إجماليها ({grand}). راجع سندات القبض المرتبطة بها."
        )


def _discover_linked_original_ids(
    invoice_ids, *, tenant_id: int | None = None,
) -> dict[int, int | None]:
    """يقرأ أصول الفواتير المطلوبة قبل أخذ أقفالها فقط لتحديد مجموعة القفل."""
    targets = SalesInvoice.objects.filter(pk__in=invoice_ids)
    if tenant_id is not None:
        targets = targets.filter(tenant_id=tenant_id)
    return dict(targets.values_list("pk", "original_invoice_id"))


def _lock_customer_payments(
    payment_ids, *, tenant_id: int | None = None,
) -> list[CustomerPayment]:
    """يقفل سندات العملاء بترتيب pk الثابت قبل قفل أي فاتورة مرتبطة."""
    ids = sorted({int(payment_id) for payment_id in payment_ids if payment_id})
    if not ids:
        return []
    payments = CustomerPayment.objects.select_for_update().filter(pk__in=ids)
    if tenant_id is not None:
        payments = payments.filter(tenant_id=tenant_id)
    return list(payments.order_by("pk"))


def _lock_invoices_with_linked_originals(
    invoice_ids, *, tenant_id: int | None = None,
) -> dict[int, tuple[SalesInvoice, SalesInvoice | None]]:
    """يقفل الفواتير وأصول مراجيع البيع بترتيب المعرّف نفسه في كل مسارٍ مُعدِّل.

    القراءة الأولى تجمع أصول الصفوف المطلوبة فقط؛ أما الصفوف المستعملة لاحقاً فهي
    الصفوف المعاد جلبها تحت `select_for_update`. ترتيب `pk` يمنع أن يقفل مسارٌ
    المرتجع ثم الأصل بينما يفعل آخر العكس.
    """
    requested_ids = sorted({int(invoice_id) for invoice_id in invoice_ids if invoice_id})
    if not requested_ids:
        return {}

    target_original_ids = _discover_linked_original_ids(
        requested_ids, tenant_id=tenant_id,
    )
    lock_ids = set(target_original_ids) | {
        original_id for original_id in target_original_ids.values() if original_id
    }
    locked = {
        invoice.pk: invoice
        for invoice in SalesInvoice.objects.select_for_update()
        .filter(pk__in=lock_ids)
        .order_by("pk")
    }

    # لا نأخذ قفلاً ثانياً خارج ترتيب pk إن تغيّرت العلاقة أثناء انتظار القفل؛
    # نرفض العملية لتعاد بعد أن تحرّر المعاملة أقفالها الحالية.
    changed_links = [
        invoice
        for invoice_id, invoice in locked.items()
        if invoice_id in target_original_ids
        and invoice.original_invoice_id != target_original_ids[invoice_id]
    ]
    if changed_links:
        raise ValidationError(
            f"تغيّرت الفاتورة الأصلية للمرتجع #{changed_links[0].invoice_number} "
            "أثناء تأمين المعاملة؛ أعد المحاولة."
        )

    return {
        invoice_id: (invoice, locked.get(invoice.original_invoice_id))
        for invoice_id, invoice in locked.items()
        if invoice_id in target_original_ids
    }


def _validate_linked_sales_return(
    returned: SalesInvoice, original: SalesInvoice | None,
) -> None:
    """حارس خدمة حاسم لعلاقة مرتجع البيع، بعد قفل الصفين وقراءةٍ طازجة."""
    if original is None:
        return
    label = (
        f"مرتجع البيع «{returned.invoice_number}» والفاتورة الأصلية "
        f"«{original.invoice_number}»"
    )
    if returned.tenant_id != original.tenant_id:
        raise ValidationError(f"{label} لا يتبعان الشركة نفسها.")
    if returned.customer_id != original.customer_id:
        raise ValidationError(f"{label} لا يخصان العميل نفسه.")
    if returned.currency_id != original.currency_id:
        raise ValidationError(f"{label} لا يحملان العملة نفسها.")


def _allocation_open_amount(
    inv: SalesInvoice, *, collectible_summaries: dict, return_credits: dict,
) -> Decimal:
    """ما يقبله المستند من توزيع: صافي تحصيل فاتورة البيع، أو الرصيد المفتوح للمرتجع.

    رصيد المرتجع يُقرأ من مصدره الواحد مرتبطاً كان أم لا — صفٌّ تاريخي بعملة
    تخالف أصله لا يُطرح من الأصل، لكن رصيده يبقى قابلاً للردّ.
    """
    if inv.invoice_kind == SalesInvoice.INVOICE_KIND_SALE_RETURN:
        return return_credits[inv.pk]["open_credit"]
    if inv.invoice_kind == SalesInvoice.INVOICE_KIND_SALE:
        return collectible_summaries[inv.pk]["collectible"]
    return inv.grand_total - Decimal(str(inv.amount_paid))


def _consumes_original_cash_cap(inv: SalesInvoice, collectible_summaries: dict) -> bool:
    """ردّ المرتجع يستهلك سقف نقد أصله فقط إن كان محسوباً عليه (نفس العملة)."""
    return bool(inv.original_invoice_id) and inv.pk in (
        collectible_summaries.get(inv.original_invoice_id, {}).get("returns", {})
    )


def _guard_shared_sales_return_refund_cap(
    original: SalesInvoice, *, incoming: Decimal,
) -> None:
    """يمنع ردود الأشقاء النقدية من تجاوز ما دُفع فعلاً على الأصل المقفّل."""
    cash_cap = calculate_sales_return_refund_caps(original)["cash_cap"]
    if incoming > cash_cap + DEC:
        raise ValidationError(
            f"مبلغ ردّ الدفعة المطلوب ({incoming}) يتجاوز سقف النقد المتبقي "
            f"للفاتورة الأصلية #{original.invoice_number} ({cash_cap})."
        )
