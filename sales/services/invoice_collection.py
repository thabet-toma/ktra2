"""إرفاق الدفع بالفاتورة والتحقق منه والتحصيل منها."""

from __future__ import annotations

import logging
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from accounting.services import require_payment_rate

from sales.models import (
    CustomerPayment,
    PaymentAllocation,
    SalesInvoice,
)

from .calc import recalculate_invoice_amounts
from .settlement_checks import invoice_journal_debits_ar
from .customer_payments import (
    post_customer_payment,
    allocate_customer_payment,
)
from .cash_settlement import _resolve_settlement_cash_account_id
from .invoice_posting import post_sales_invoice

logger = logging.getLogger("sales.services")

DEC = Decimal("0.01")


def _validate_cheque_payloads(
    cheques: list[dict], *, require_due_date: bool = False
) -> Decimal:
    """يتحقّق من صفوف الشيكات الواردة ويُعيد مجموعها — مصدر فحص واحد.

    `require_due_date` مرفوعة في مسار التحصيل الجديد فقط، مطابقةً لشاشة السندات
    (`_PaymentChequeInputSerializer`): دورة الشيك كلها مبنية على موعده. مسار
    الإرفاق القديم يبقى متساهلاً كما كان فلا ينكسر مُدخِل قديم.
    """
    total = Decimal("0")
    for i, c in enumerate(cheques):
        if not str(c.get("cheque_number", "")).strip():
            raise ValidationError(f"الشيك #{i+1}: رقم الشيك مطلوب.")
        try:
            amt = Decimal(str(c.get("amount", 0)))
        except Exception:
            raise ValidationError(f"الشيك #{i+1}: مبلغ غير صالح.")
        if amt <= 0:
            raise ValidationError(f"الشيك #{i+1}: المبلغ يجب أن يكون أكبر من صفر.")
        if require_due_date and not c.get("due_date"):
            from sales.serializers import CHEQUE_DUE_DATE_REQUIRED

            raise ValidationError(f"الشيك #{i+1}: {CHEQUE_DUE_DATE_REQUIRED}")
        total += amt
    return total.quantize(DEC)


def attach_payment_voucher(
    invoice: SalesInvoice,
    *,
    cash_amount: Decimal | str | float = 0,
    cash_account_id: int | None = None,
    cheques: list[dict] | None = None,
    user=None,
) -> SalesInvoice:
    """يربط شيكات الفاتورة قبل الترحيل (تحضيرٌ لا ترحيل).

    - Replace-semantics: each call replaces previously-attached cheques on the
      invoice (no duplicates). Use empty `cheques=[]` to clear.
    - Nothing is posted here. T1: at post time the cheques are swept into a
      real posted `CustomerPayment` (`_settle_attached_cheques`) — they are NOT
      settled inside the invoice's own journal any more.
    - T-INTENT: النقد يُحفَظ على المسودة **نيّةَ دفع** لا تحصيلاً. كان مرفوضاً
      هنا لأنه كان يُكتب في العمود ولا يُرحَّل شيئاً — مالٌ يدخل الصندوق بلا أثر
      في الدفاتر. الآن للنيّة مصير معلوم: `_settle_attached_cheques` يكنسها عند
      ترحيل الفاتورة في **سند قبض واحد** مع الشيكات المرفقة، تماماً كما تُكنَس
      الشيكات. فحتى الترحيل لا قيدَ ولا سند ولا `amount_paid` ولا أثر على رصيد
      العميل — والواجهة تسمّيها «غير مرحّلة» صراحةً.
    - Idempotency: posting goes through `post_journal()` which deduplicates by
      (reference_type, reference_id). Calling this function multiple times
      pre-post just updates the attachment state.

    cheques: list of dicts with keys:
        cheque_number (str, required)
        amount        (Decimal/str, required)
        bank_name     (str, optional)
        due_date      (date or ISO str, optional)
        issue_date    (date or ISO str, optional)
        payee_name    (str, optional)
        notes         (str, optional)
    """
    from accounting.models import Cheque

    if invoice.status == SalesInvoice.STATUS_POSTED:
        raise ValidationError("لا يمكن تعديل السند بعد ترحيل الفاتورة.")

    cash_amount = Decimal(str(cash_amount or 0)).quantize(DEC)
    if cash_amount < 0:
        raise ValidationError("مبلغ النقدي لا يمكن أن يكون سالباً.")

    cheques = cheques or []
    cheques_total = _validate_cheque_payloads(cheques)

    # Compute current invoice total to validate against (without saving)
    if invoice.pk:
        recalculate_invoice_amounts(invoice)
    grand = Decimal(str(invoice.grand_total or 0)).quantize(DEC)
    intent_total = (cash_amount + cheques_total).quantize(DEC)
    if intent_total > grand:
        # النيّة وعدٌ على هذه الفاتورة وحدها؛ الفائض دفعةً مقدَّمة على الحساب
        # يبقى من اختصاص `collect_invoice_payment` حيث يُرحَّل فعلاً.
        raise ValidationError(
            f"مجموع الدفعة المرفقة ({intent_total}) يتجاوز مبلغ الفاتورة {grand}."
        )
    cash_account_id = cash_account_id or None
    if cash_amount > 0 and cash_account_id:
        from accounting.models import Account

        if not Account.objects.filter(
            pk=cash_account_id, tenant_id=invoice.tenant_id
        ).exists():
            raise ValidationError("حساب الصندوق/البنك غير موجود في هذه الشركة.")

    with transaction.atomic():
        # 1) T-INTENT: نيّة النقد تُحفَظ على المسودة ويكنسها الترحيل إلى سند واحد.
        invoice.attached_cash_amount = cash_amount
        invoice.attached_cash_account_id = cash_account_id if cash_amount > 0 else None
        invoice.save(update_fields=[
            "attached_cash_amount", "attached_cash_account", "updated_at",
        ])

        # 2) Cheques side — REPLACE previously-linked DRAFT cheques only
        # (don't touch cheques already in Under_Collection or beyond).
        Cheque.objects.filter(
            sales_invoice=invoice, status="Draft"
        ).delete()
        for c in cheques:
            Cheque.objects.create(
                tenant_id=invoice.tenant_id,
                sales_invoice=invoice,
                partner=invoice.customer,
                direction="Incoming",
                status="Draft",  # promoted to Under_Collection on invoice post
                cheque_number=str(c.get("cheque_number")).strip(),
                bank_name=(c.get("bank_name") or "")[:100],
                amount=Decimal(str(c.get("amount"))).quantize(DEC),
                currency_id=invoice.currency_id,
                due_date=c.get("due_date") or None,
                issue_date=c.get("issue_date") or None,
                payee_name=(c.get("payee_name") or "")[:150],
                notes=c.get("notes") or "",
                created_by=user if user and not getattr(user, "is_anonymous", False) else None,
            )

    return invoice


def attach_voucher_and_post(
    invoice: SalesInvoice,
    *,
    cash_amount: Decimal | str | float = 0,
    cash_account_id: int | None = None,
    cheques: list[dict] | None = None,
    user=None,
) -> SalesInvoice:
    """P-H-5: atomic attach + post — واجهةٌ محفوظة الشكل فوق منسّق التحصيل (T2).

    الشيكات تُربط بالفاتورة أولاً (بدلالة الاستبدال كما كانت)، ثم يتولّى
    `collect_invoice_payment` الترحيلَ والتحصيل داخل نفس المعاملة: يكنس تلك
    الشيكات ويضمّ إليها النقد في **سند قبض واحد** بدل أن يُسجَّل النقد في عمود
    لا يُرحَّل. فإن سقط أيّ جزء ارتدّ الكلّ — نفس ضمان P-H-5 الأصلي.

    بلا نقد: `has_spec` تبقى كاذبة فيمرّ الترحيل بمساره القائم
    (`_settle_attached_cheques`) حرفياً — صفر تغيير على هذه الحالة.
    """
    with transaction.atomic():
        attach_payment_voucher(
            invoice,
            cash_amount=0,
            cash_account_id=None,
            cheques=cheques,
            user=user,
        )
        collect_invoice_payment(
            invoice,
            cash=cash_amount or None,
            cash_account_id=cash_account_id,
            post_invoice=True,
            # يولد مع إنشاء الفاتورة: سعرها الذي أُدخل للتو.
            exchange_rate=invoice.exchange_rate,
            user=user,
        )
    return invoice


def collect_invoice_payment(
    invoice: SalesInvoice,
    *,
    cash: Decimal | str | float | None = None,
    cash_account_id: int | None = None,
    cheques: list[dict] | None = None,
    from_on_account: list[dict] | None = None,
    post_invoice: bool = False,
    payment_date=None,
    exchange_rate=None,
    user=None,
) -> CustomerPayment | None:
    """T2: تحصيل الفاتورة من نقطة واحدة — نقد + شيكات + رصيد العميل، ذرّياً.

    كان «المبلغ نقداً» على الفاتورة حقلاً يُقبل من الـAPI ثم **لا يُرحَّل شيئاً**:
    مالٌ يدخل الصندوق في الواقع ولا أثر له في الدفاتر. هذه الدالة تُنهي ذلك: كل
    وجه من أوجه الدفع يمرّ من مسار السندات القائم نفسه، فلا قاعدة مالية ثانية.

    **صفر منطق ترحيل جديد** — تركيبُ خدمات قائمة داخل `transaction.atomic()` واحد:

    1. المسودة تُرحَّل بـ`post_sales_invoice(suppress_auto_settlement=has_spec)`:
       التحصيل الصريح يحلّ محلّ التسوية التلقائية، وإلّا خطفت كاملَ المتبقّي قبل
       أن يوزّع تقسيمُ المستخدم فخرج سندان.
    2. النقد + الشيكات ⇒ **سند قبض واحد** (`post_customer_payment`) بتوزيع واحد
       مقصوص على المتبقّي؛ ما زاد يُرحَّل «على الحساب» دفعةً مقدَّمة (T-ONACC).
    3. كل صفّ `from_on_account` ⇒ `allocate_customer_payment`: ربطٌ بلا قيد
       جديد — قرار المالك 2026-07-25، إذ خفّض ترحيلُ ذلك السند الذمم أصلاً.
    4. **الفاتورة النقدية مدفوعة فوراً بالتعريف.** نقدٌ لم يُذكر يُكمَّل تلقائياً
       (نفس قاعدة `_settle_attached_cheques`)، ونقصٌ بعد نقدٍ **مذكور** يُرفض
       ويرتدّ كلّ شيء: «اجعلها فاتورة ذمم أو أكمل المبلغ».
    5. بلا تحصيل مذكور أصلاً ⇒ الترحيل وحده، والتسوية التلقائية كما هي اليوم.

    الكلّ أو لا شيء عمداً، بلا `auto_post_error` كما في إنشاء الفاتورة: نقرةٌ
    واحدة لا يجوز أن تترك فاتورةً مرحّلة وسنداً نصفَ مولود لم يره المستخدم.

    from_on_account: `[{"payment_id": <id>, "amount": <Decimal|str>}, ...]`

    exchange_rate: سعر صرف سند القبض لفاتورةٍ بعملةٍ غير الشيكل — إلزامي (يوم التحصيل غير
    يوم الفاتورة). الفاتورة النقدية وحدها تُحصَّل لحظتها فتأخذ سعرها الذي أُدخل للتو.
    """
    from accounting.models import Cheque

    if exchange_rate in (None, "") and invoice.invoice_type == SalesInvoice.INVOICE_CASH:
        exchange_rate = invoice.exchange_rate
    kind = invoice.invoice_kind or SalesInvoice.INVOICE_KIND_SALE
    cheque_rows = list(cheques or [])
    on_account_rows = list(from_on_account or [])
    # «غير مذكور» ≠ «صفر»: الأول يُكمَّل على الفاتورة النقدية، والثاني إعلانُ
    # نيّةٍ بعدم دفع نقد فيُحاسَب عليه.
    cash_given = cash is not None and str(cash).strip() != ""
    try:
        cash_amount = Decimal(str(cash or 0)).quantize(DEC)
    except Exception:
        raise ValidationError("مبلغ النقدي غير صالح.")
    if cash_amount < 0:
        raise ValidationError("مبلغ النقدي لا يمكن أن يكون سالباً.")
    new_cheques_total = _validate_cheque_payloads(cheque_rows, require_due_date=True)

    on_account_total = Decimal("0")
    for i, row in enumerate(on_account_rows):
        if not row.get("payment_id"):
            raise ValidationError(f"الرصيد #{i+1}: رقم سند القبض مطلوب.")
        try:
            amt = Decimal(str(row.get("amount", 0)))
        except Exception:
            raise ValidationError(f"الرصيد #{i+1}: مبلغ غير صالح.")
        if amt <= 0:
            raise ValidationError(f"الرصيد #{i+1}: المبلغ يجب أن يكون أكبر من صفر.")
        on_account_total += amt

    has_spec = cash_amount > 0 or bool(cheque_rows) or bool(on_account_rows)
    if has_spec and kind != SalesInvoice.INVOICE_KIND_SALE:
        raise ValidationError(
            "سند قبض العميل لا يصحّ إلا على فاتورة بيع — استعمل مستند الجهة "
            "المقابلة لهذا النوع."
        )

    payment: CustomerPayment | None = None
    with transaction.atomic():
        posted_now = False
        if invoice.status == SalesInvoice.STATUS_DRAFT:
            if not post_invoice:
                raise ValidationError(
                    f"الفاتورة {invoice.invoice_number} مسودة — رحّلها أولاً أو "
                    "اطلب الترحيل مع التحصيل."
                )
            post_sales_invoice(
                invoice, user=user, suppress_auto_settlement=has_spec)
            posted_now = True
        elif invoice.status != SalesInvoice.STATUS_POSTED:
            raise ValidationError("لا يمكن التحصيل على فاتورة ملغاة.")

        invoice.refresh_from_db()
        if not has_spec:
            if not posted_now:
                raise ValidationError("لا مبلغ للتحصيل.")
            return None  # الترحيل وحده — والتسوية التلقائية جرت كما اليوم

        remaining = (
            Decimal(str(invoice.grand_total or 0))
            - Decimal(str(invoice.amount_paid or 0))
        ).quantize(DEC)
        # الشيكات المرفقة بالمسودة كانت ستُكنس في `_settle_attached_cheques`
        # لولا الكبت أعلاه — فيكنسها هذا السند بدلاً منه، ويبقى تحصيل الفاتورة
        # مستنداً واحداً مهما تعدّدت أوجه الدفع.
        swept = list(
            Cheque.objects.filter(
                tenant_id=invoice.tenant_id, sales_invoice=invoice,
                status="Draft", customer_payment__isnull=True,
            )
        ) if posted_now else []
        swept_total = sum(
            (Decimal(str(c.amount or 0)) for c in swept), Decimal("0")
        ).quantize(DEC)
        # T-INTENT: نيّة النقد المحفوظة على المسودة تُكنس هنا أيضاً — كما تُكنس
        # الشيكات فوقها تماماً. بدون هذا الطيّ يكبت `has_spec` كنسَ الترحيل ثم
        # لا يلتقطها هذا السند: مالٌ سجّله المستخدم يعلق «نيّةً» على فاتورة صارت
        # مرحّلة، ولا شيء يرحّله بعدها أبداً.
        swept_cash = (
            Decimal(str(invoice.attached_cash_amount or 0)).quantize(DEC)
            if posted_now else Decimal("0")
        )
        if swept_cash > 0:
            cash_amount = (cash_amount + swept_cash).quantize(DEC)

        cheques_total = (new_cheques_total + swept_total).quantize(DEC)
        amount = (cash_amount + cheques_total).quantize(DEC)
        # ما يُنتظر من هذا السند تغطيته: المتبقّي ناقص ما سيُخصم من رصيد العميل.
        target = max((remaining - on_account_total).quantize(DEC), Decimal("0"))
        if (
            invoice.invoice_type == SalesInvoice.INVOICE_CASH
            and not cash_given and amount < target
        ):
            cash_amount = (cash_amount + target - amount).quantize(DEC)
            amount = (cash_amount + cheques_total).quantize(DEC)

        if amount > 0:
            if not invoice_journal_debits_ar(invoice):
                # نمط قديم سوّى النقدية داخل قيد الفاتورة بلا سطر ذمم مدين ⇒
                # سندٌ هنا يُدائن ذمماً لم تُمدَّن (ازدواج نقدية).
                raise ValidationError(
                    f"قيد الفاتورة {invoice.invoice_number} لا يُدين ذمم العميل "
                    "(ترحيل نقدي قديم داخل القيد)، فسند القبض عليها يُدائن ذمماً "
                    "لم تُمدَّن. ألغِ ترحيلها وأعِده ثم حصّلها."
                )
            resolved_cash_id = (
                cash_account_id or _resolve_settlement_cash_account_id(invoice)
            )
            if not resolved_cash_id:
                # الصندوق حقل إلزامي على السند — نفس رسالة T1 لا رسالة ثانية.
                raise ValidationError(
                    f"تحصيل الفاتورة {invoice.invoice_number} يحتاج حساب "
                    "صندوق/بنك لتحرير سند القبض. عيّن `default_cash_account` في "
                    "إعدادات المبيعات أو حدّد حساب الصندوق على الفاتورة."
                )
            payment = CustomerPayment.objects.create(
                tenant_id=invoice.tenant_id,
                partner_id=invoice.customer_id,
                payment_date=payment_date or invoice.invoice_date,
                amount=amount,
                currency_id=invoice.currency_id,
                exchange_rate=require_payment_rate(invoice.currency_id, exchange_rate),
                cash_or_bank_account_id=resolved_cash_id,
                # السند المولود مع الترحيل يملكه الترحيل: يُحرَّر معه عند إلغائه
                # (`release_auto_cash_settlement`) فلا يبقى دائن ذمم بلا مقابل.
                # أمّا التحصيل على فاتورة مرحّلة سلفاً فسند مستخدم مستقلّ يحرسه
                # `guard_invoice_payments_before_unpost`.
                auto_settled_invoice=invoice if posted_now else None,
                notes="تحصيل من داخل الفاتورة",
            )
            for c in cheque_rows:
                Cheque.objects.create(
                    tenant_id=invoice.tenant_id,
                    sales_invoice=invoice,
                    customer_payment=payment,
                    partner=invoice.customer,
                    direction="Incoming",
                    status="Draft",  # يصير «برسم التحصيل» بترحيل السند
                    cheque_number=str(c.get("cheque_number")).strip(),
                    bank_name=(c.get("bank_name") or "")[:100],
                    account_number=(c.get("account_number") or "")[:50],
                    bank_branch=(c.get("bank_branch") or "")[:100],
                    amount=Decimal(str(c.get("amount"))).quantize(DEC),
                    currency_id=invoice.currency_id,
                    due_date=c.get("due_date") or None,
                    issue_date=c.get("issue_date") or None,
                    payee_name=(c.get("payee_name") or "")[:150],
                    notes=c.get("notes") or "",
                    created_by=(
                        user if user and not getattr(user, "is_anonymous", False)
                        else None
                    ),
                )
            if swept:
                Cheque.objects.filter(pk__in=[c.pk for c in swept]).update(
                    customer_payment=payment
                )
            allocated = min(amount, target)
            if allocated > 0:
                PaymentAllocation.objects.create(
                    tenant_id=invoice.tenant_id,
                    payment=payment,
                    invoice=invoice,
                    amount=allocated,
                )
            # ما زاد عن التوزيع يُرحّله `post_customer_payment` «على الحساب».
            post_customer_payment(payment, user=user)
            from core.activity import log_activity

            log_activity(
                action="payment", entity_type="customer_payment",
                entity_id=payment.id, entity_label=f"#{payment.id}",
                description="سند قبض من داخل الفاتورة",
                partner_ids=[payment.partner_id], tenant=invoice.tenant, user=user,
            )
            log_activity(
                action="post", entity_type="customer_payment",
                entity_id=payment.id, entity_label=f"#{payment.id}",
                description="ترحيل سند قبض من داخل الفاتورة",
                partner_ids=[payment.partner_id], tenant=invoice.tenant, user=user,
            )

        for row in on_account_rows:
            source = CustomerPayment.objects.filter(
                pk=row["payment_id"], tenant_id=invoice.tenant_id,
            ).first()
            if source is None:
                raise ValidationError(
                    f"سند القبض #{row['payment_id']} غير موجود في هذه الشركة."
                )
            if source.partner_id != invoice.customer_id:
                raise ValidationError(
                    f"سند القبض #{source.pk} لا يخصّ عميل الفاتورة."
                )
            if not source.is_posted:
                raise ValidationError(
                    f"سند القبض #{source.pk} غير مرحّل — لا رصيد منه على الحساب."
                )
            allocate_customer_payment(
                source,
                [{"invoice": invoice.pk, "amount": row["amount"]}],
                user=user,
            )

        invoice.refresh_from_db()
        left = (
            Decimal(str(invoice.grand_total or 0))
            - Decimal(str(invoice.amount_paid or 0))
        ).quantize(DEC)
        if invoice.invoice_type == SalesInvoice.INVOICE_CASH and left > DEC:
            raise ValidationError(
                "الفاتورة نقدية — المدفوع لا يغطي الإجمالي؛ اجعلها فاتورة ذمم "
                "أو أكمل المبلغ."
            )
        logger.info(
            "Collected invoice %s: payment=%s amount=%s on_account=%s left=%s",
            invoice.invoice_number, getattr(payment, "id", None),
            getattr(payment, "amount", 0), on_account_total, left,
        )

    return payment
