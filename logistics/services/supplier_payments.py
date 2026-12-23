"""شيكات سند الصرف وربط السندات بنيّة الدفع وتسويتها ودفع فاتورة الشراء واقتراح توزيعها بالأقدم."""

import logging
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from accounting.models import Account, Cheque
from django.utils import timezone

from .common import DEC
from .import_charges import _is_import_supplier_doc
from .purchase_payments_summary import (
    purchase_invoice_payment_summary,
    purchase_invoice_supplier_payable,
    annotate_purchase_invoice_payment_summary,
)

logger = logging.getLogger(__name__)


def create_supplier_payment_cheques(payment, cheques) -> None:
    """ينشئ شيكات سند الصرف بقاعدة واحدة — يستدعيها السيريالايزر والمنسّق معاً.

    كانت الكتابة في السيريالايزر وحده، فأيّ مسارٍ ثانٍ يعني نسخةً ثانية من عقد
    الشيك (الاتجاه والحالة الابتدائية وقصّ الحقول) تفترق عنها غداً.
    """
    from accounting.models import Cheque as _Cheque

    for c in cheques or []:
        _Cheque.objects.create(
            tenant=payment.tenant,
            supplier_payment=payment,
            partner=payment.partner,
            direction='Outgoing',
            status='Draft',  # يصير «برسم الدفع» عند ترحيل السند
            cheque_number=str(c['cheque_number']).strip(),
            amount=Decimal(str(c['amount'])).quantize(DEC),
            currency=payment.currency,
            bank_name=(c.get('bank_name') or '')[:100],
            account_number=(c.get('account_number') or '')[:50],
            bank_branch=(c.get('bank_branch') or '')[:100],
            due_date=c.get('due_date') or None,
            issue_date=c.get('issue_date') or None,
            payee_name=(c.get('payee_name') or '')[:150],
            notes=c.get('notes') or '',
        )


def _validate_supplier_cheque_payloads(cheques, *, require_due_date=True) -> Decimal:
    """يتحقّق من صفوف الشيكات ويعيد مجموعها — نفس شروط جانب البيع."""
    total = Decimal('0')
    for i, c in enumerate(cheques or []):
        if not str(c.get('cheque_number', '')).strip():
            raise ValidationError("الشيك #%d: رقم الشيك مطلوب." % (i + 1))
        try:
            amount = Decimal(str(c.get('amount', 0)))
        except Exception:
            raise ValidationError("الشيك #%d: مبلغ غير صالح." % (i + 1))
        if amount <= 0:
            raise ValidationError("الشيك #%d: المبلغ يجب أن يكون أكبر من صفر." % (i + 1))
        if require_due_date and not c.get('due_date'):
            raise ValidationError("الشيك #%d: تاريخ الاستحقاق مطلوب." % (i + 1))
        total += amount
    return total.quantize(DEC)


def attach_purchase_payment_voucher(
    invoice,
    *,
    cash_amount=0,
    cash_account_id=None,
    cheques=None,
    user=None,
):
    """T-INTENT: يربط نيّة دفع بمسودة فاتورة الشراء — مرآة `attach_payment_voucher`.

    تحضيرٌ لا دفع: لا قيد ولا سند صرف ولا أثر على رصيد المورد. عند ترحيل
    الفاتورة يكنس `_settle_attached_purchase_intent` النقدَ والشيكات معاً في
    **سند صرف واحد**. Replace-semantics: كل نداء يستبدل ما سبق، و`{0, []}` يمسح.
    """
    if invoice.is_posted:
        raise ValidationError("لا يمكن تعديل السند بعد ترحيل الفاتورة.")

    cash_amount = Decimal(str(cash_amount or 0)).quantize(DEC)
    if cash_amount < 0:
        raise ValidationError("مبلغ النقدي لا يمكن أن يكون سالباً.")

    cheques = cheques or []
    cheques_total = _validate_supplier_cheque_payloads(cheques, require_due_date=False)

    # المسودة الدولية: السقف حصّة المورد لا إجماليها المحمَّل — وإلا رُفض
    # الترحيل عند كنس شيكاتٍ تتجاوز ما يدائنه به (`post_supplier_payment`).
    payable = purchase_invoice_supplier_payable(invoice)
    intent_total = (cash_amount + cheques_total).quantize(DEC)
    if intent_total > payable:
        if _is_import_supplier_doc(invoice):
            raise ValidationError(
                f"مجموع الدفعة المرفقة ({intent_total}) يتجاوز ما يخصّ المورد من "
                f"الفاتورة ({payable}) — حصص الشحن والتخليص والنقل تُدفع لأصحابها."
            )
        raise ValidationError(
            f"مجموع الدفعة المرفقة ({intent_total}) يتجاوز مبلغ الفاتورة {payable}."
        )
    cash_account_id = cash_account_id or None
    if cash_amount > 0 and cash_account_id:
        if not Account.objects.filter(
            pk=cash_account_id, tenant_id=invoice.tenant_id
        ).exists():
            raise ValidationError("حساب الصندوق/البنك غير موجود في هذه الشركة.")

    with transaction.atomic():
        invoice.attached_cash_amount = cash_amount
        invoice.attached_cash_account_id = cash_account_id if cash_amount > 0 else None
        invoice.save(update_fields=[
            "attached_cash_amount", "attached_cash_account",
        ])

        # استبدال الشيكات المسودة وحدها — ما تجاوز «برسم الدفع» لا يُمسّ.
        Cheque.objects.filter(
            purchase_invoice=invoice, status="Draft", supplier_payment__isnull=True,
        ).delete()
        for c in cheques:
            Cheque.objects.create(
                tenant_id=invoice.tenant_id,
                purchase_invoice=invoice,
                partner=invoice.partner,
                direction="Outgoing",
                status="Draft",
                cheque_number=str(c.get("cheque_number")).strip(),
                bank_name=(c.get("bank_name") or "")[:100],
                amount=Decimal(str(c.get("amount"))).quantize(DEC),
                currency_id=invoice.currency_id,
                due_date=c.get("due_date") or None,
                issue_date=c.get("issue_date") or None,
                payee_name=(c.get("payee_name") or "")[:150],
                notes=c.get("notes") or "",
            )

    # الملخّص المخزَّن على النسخة صار بائتاً بعد تغيير النيّة.
    invoice._payment_summary_cache = None
    return invoice


def _attached_purchase_settlement_note(invoice) -> str:
    """توقيع سند دفع ما وصل مرفقاً مع فاتورة الشراء (شيكات ± نقد)."""
    return f"دفع مرفق مع فاتورة الشراء {invoice.invoice_number}"


def settle_attached_purchase_intent(invoice, *, user=None) -> Decimal:
    """T-INTENT: يجسّد نيّة الدفع المرفقة بفاتورة الشراء في **سند صرف واحد**.

    مرآة `sales/services/cash_settlement.py` (`_settle_attached_cheques`). يُستدعى داخل
    معاملة الترحيل بعد القيد وقبل التسوية النقدية التلقائية، فيجد الأخيرُ
    الفاتورةَ مسوّاةً جزئياً ويكمل الباقي وحده بدل أن يخرج سندان.

    النيّة تُقصّ على ما بقي فعلاً: نيّةٌ بائتة نجت من إلغاء ترحيلٍ ثم دُفعت
    الفاتورة يدوياً لا يجوز أن تُدفع ثانيةً عند إعادة الترحيل.

    `attached_cash_amount` **لا يُمسح** — هو سجلّ النيّة الدائم، والتجسّد هو
    السند (`auto_settled_invoice`) الذي يُحرَّر مع إلغاء الترحيل.

    يُعيد المبلغ الذي سُوّي (صفر إن لا نيّة).
    """
    from accounting.services import require_payment_rate
    from sales.models import SupplierPayment, SupplierPaymentAllocation
    from sales.services import post_supplier_payment

    if invoice.is_return:
        # الشيك الصادر لا معنى له على مرتجع شراء — يُترك مسودةً بلا تسوية.
        return Decimal("0.00")
    cheques = list(
        Cheque.objects.filter(
            tenant_id=invoice.tenant_id, purchase_invoice=invoice,
            status="Draft", supplier_payment__isnull=True,
        )
    )
    cheques_total = sum(
        (Decimal(str(c.amount or 0)) for c in cheques), Decimal("0")
    ).quantize(DEC)
    cash_intent = Decimal(str(invoice.attached_cash_amount or 0)).quantize(DEC)
    if cheques_total + cash_intent <= 0:
        return Decimal("0.00")

    invoice._payment_summary_cache = None
    remaining = purchase_invoice_payment_summary(invoice)["remaining_balance"]
    if remaining <= 0:
        return Decimal("0.00")
    cash_part = min(cash_intent, max((remaining - cheques_total).quantize(DEC), Decimal("0")))
    amount = min((cheques_total + cash_part).quantize(DEC), remaining)
    if amount <= 0:
        return Decimal("0.00")

    # T-CASHBOX M1: المرفق **أولاً** — اختيار المستخدم في لوحة الدفع لا يكتبه
    # إلا `attach-payment/`، بينما رأس الفاتورة تملؤه الواجهة تلقائياً. بالعكس
    # كان الرأس يبتلع الاختيار فيُدائَن صندوقٌ آخر بصمت.
    cash_account_id = (
        invoice.attached_cash_account_id or invoice.cash_or_bank_account_id
    )
    if not cash_account_id:
        from accounting.services import resolve_default_cash_account

        default_cash = resolve_default_cash_account(invoice.tenant_id)
        cash_account_id = default_cash.pk if default_cash else None
    if not cash_account_id:
        # التخطّي هنا يعني إسقاط دفعة مدفوعة بصمت، فالترحيل كلّه يرتدّ ويبقى
        # المستند مسودة مع رسالة تُسمّي الإعداد الناقص.
        raise ValidationError(
            f"الفاتورة {invoice.invoice_number} عليها دفعة مرفقة لكن لا يوجد "
            "حساب صندوق/بنك لتحرير سند الصرف. عيّن الصندوق الافتراضي للشركة "
            "أو حدّد حساب الصندوق على الفاتورة."
        )

    payment = SupplierPayment.objects.create(
        tenant_id=invoice.tenant_id,
        partner_id=invoice.partner_id,
        payment_date=invoice.invoice_date or timezone.localdate(),
        amount=amount,
        currency_id=invoice.currency_id,
        # نيّة الدفع تتجسّد لحظة ترحيل الفاتورة: سعرها الذي أُدخل للتو — وفاتورةٌ
        # أجنبية بسعر 1 تُرفض هنا بدل أن يُرحَّل سندها بالشيكل.
        exchange_rate=require_payment_rate(invoice.currency_id, invoice.exchange_rate),
        cash_or_bank_account_id=cash_account_id,
        auto_settled_invoice=invoice,
        notes=_attached_purchase_settlement_note(invoice),
    )
    if cheques:
        Cheque.objects.filter(pk__in=[c.pk for c in cheques]).update(
            supplier_payment=payment
        )
    SupplierPaymentAllocation.objects.create(
        tenant_id=invoice.tenant_id,
        payment=payment,
        invoice=invoice,
        amount=amount,
    )
    post_supplier_payment(payment, user=user)
    invoice._payment_summary_cache = None

    from core.activity import log_activity

    log_activity(
        action="payment", entity_type="supplier_payment", entity_id=payment.id,
        entity_label=f"#{payment.id}", description="سند صرف دفعة مرفقة",
        partner_ids=[payment.partner_id], tenant=invoice.tenant, user=user,
    )
    log_activity(
        action="post", entity_type="supplier_payment", entity_id=payment.id,
        entity_label=f"#{payment.id}", description="ترحيل سند صرف دفعة مرفقة",
        partner_ids=[payment.partner_id], tenant=invoice.tenant, user=user,
    )
    logger.info(
        "Settled attached payment of purchase invoice %s via supplier payment %s "
        "(cheques %s + cash %s of %s).",
        invoice.invoice_number, payment.id, cheques_total, cash_part, amount,
    )
    return amount


def suggest_supplier_fifo_allocations(*, tenant_id: int, partner_id: int, amount):
    """T-PSIMPL: اقتراح توزيع سند صرف على فواتير المورّد من الأقدم (FIFO).

    مرآة `sales/services/numbering.py` (`suggest_fifo_allocations`) على جانب
    المورّد. كانت موجودة للعميل وحده، فتوزيعُ سندٍ كبير على فواتير مورّدٍ يبقى
    عملاً يدوياً وبحساباتٍ على ورقة.

    الترتيب بالاستحقاق ثم بتاريخ الفاتورة: أقدمُ ما استحقّ يُسدَّد أولاً — وهو
    المعنى الذي يريده المستخدم من «FIFO» هنا، لا أقدمُ ما صدر.

    «المتبقّي» يأتي من `annotate_purchase_invoice_payment_summary` — القاعدة
    نفسها التي تحكم القائمة والتقارير، فلا حسبةَ رابعة.
    """
    from logistics.models import PurchaseInvoice

    remaining = Decimal(str(amount or 0)).quantize(DEC)
    if remaining <= 0:
        return []
    rows = annotate_purchase_invoice_payment_summary(
        PurchaseInvoice.objects.filter(
            tenant_id=tenant_id, partner_id=partner_id,
            is_posted=True, is_return=False,
        )
    ).order_by('due_date', 'invoice_date', 'id')

    out: list[dict] = []
    for inv in rows:
        if remaining <= 0:
            break
        due = Decimal(str(inv.list_remaining_balance or 0)).quantize(DEC)
        if due <= 0:
            continue
        take = min(due, remaining)
        out.append({
            'invoice': inv.id,
            'invoice_number': inv.invoice_number,
            'due_date': inv.due_date.isoformat() if inv.due_date else None,
            'amount': str(take),
        })
        remaining -= take
    return out


def pay_purchase_invoice(
    invoice,
    *,
    cash=None,
    cash_account_id=None,
    cheques=None,
    from_on_account=None,
    payment_date=None,
    exchange_rate=None,
    user=None,
):
    """T-APPAY: دفع فاتورة الشراء من نقطة واحدة — نقد + شيكات + سلف المورّد، ذرّياً.

    مرآة `sales/services/invoice_collection.py` (`collect_invoice_payment`). كان الدفع على جانب
    الشراء خطوتين منفصلتين في الواجهة: «رحّل» ثم «افتح سند الصرف» — نداءان
    مستقلّان، فانقطاعُ الثاني يترك فاتورةً مرحّلة بلا سند ومورّداً دائناً بلا سبب
    ظاهر للمستخدم الذي ظنّ أنه دفع.

    **صفر منطق ترحيل جديد** — تركيبُ خدمات قائمة:

    1. النقد + الشيكات ⇒ **سند صرف واحد** (`post_supplier_payment`) بتوزيعٍ
       مقصوص على المتبقّي؛ ما زاد يبقى «على الحساب» سلفةً للمورّد (T-ONACC).
    2. كل صفّ `from_on_account` ⇒ `allocate_supplier_payment`: ربطٌ بلا قيد
       جديد — ترحيلُ ذلك السند دَيَّن الذمم أصلاً.
    3. الفاتورة النقدية مدفوعةٌ بالتعريف: نقدٌ **غير مذكور** يُكمَّل تلقائياً،
       ونقصٌ بعد نقدٍ مذكور يَرفض العملية كلَّها.

    الفاتورة يجب أن تكون **مرحّلة** قبل الاستدعاء — الترحيل يملكه
    `PurchaseInvoiceViewSet.post_to_accounting`، والنقطة `pay/` تجمع الاثنين في
    `transaction.atomic()` واحد فلا تُترك فاتورةٌ مرحّلة بسندٍ نصفِ مولود.

    from_on_account: `[{"payment_id": <id>, "amount": <Decimal|str>}, ...]`

    exchange_rate: سعر صرف الدفعة لفاتورةٍ بعملةٍ غير الشيكل — إلزامي (يوم الدفع غير يوم
    الفاتورة). الفاتورة النقدية وحدها تُدفع لحظتها فتأخذ سعرها الذي أُدخل للتو.
    """
    from accounting.services import require_payment_rate
    from sales.models import SupplierPayment, SupplierPaymentAllocation
    from sales.services import allocate_supplier_payment, post_supplier_payment

    if exchange_rate in (None, '') and invoice.payment_type == 'cash':
        exchange_rate = invoice.exchange_rate
    pay_rate = require_payment_rate(invoice.currency_id, exchange_rate)

    cheque_rows = list(cheques or [])
    on_account_rows = list(from_on_account or [])
    # «غير مذكور» ليس «صفراً»: الأول يُكمَّل على الفاتورة النقدية، والثاني إعلانُ
    # نيّةٍ بعدم دفع نقد فيُحاسَب عليه.
    cash_given = cash is not None and str(cash).strip() != ""
    try:
        cash_amount = Decimal(str(cash or 0)).quantize(DEC)
    except Exception:
        raise ValidationError("مبلغ النقدي غير صالح.")
    if cash_amount < 0:
        raise ValidationError("مبلغ النقدي لا يمكن أن يكون سالباً.")
    cheques_total = _validate_supplier_cheque_payloads(cheque_rows)

    on_account_total = Decimal('0')
    for i, row in enumerate(on_account_rows):
        if not row.get('payment_id'):
            raise ValidationError("الرصيد #%d: رقم سند الصرف مطلوب." % (i + 1))
        try:
            amount = Decimal(str(row.get('amount', 0)))
        except Exception:
            raise ValidationError("الرصيد #%d: مبلغ غير صالح." % (i + 1))
        if amount <= 0:
            raise ValidationError("الرصيد #%d: المبلغ يجب أن يكون أكبر من صفر." % (i + 1))
        on_account_total += amount

    if getattr(invoice, 'is_return', False):
        raise ValidationError(
            "مرتجع الشراء لا يُدفع — هو يخفّض ذمم المورد بحكم تعريفه."
        )

    payment = None
    with transaction.atomic():
        if not invoice.is_posted:
            raise ValidationError(
                "الفاتورة %s غير مرحّلة — رحّلها أولاً أو اطلب الترحيل مع الدفع."
                % invoice.invoice_number
            )
        invoice.refresh_from_db()
        summary = purchase_invoice_payment_summary(invoice)
        remaining = Decimal(str(summary['remaining_balance'])).quantize(DEC)
        amount = (cash_amount + cheques_total).quantize(DEC)
        target = max((remaining - on_account_total).quantize(DEC), Decimal('0'))

        is_cash_invoice = invoice.payment_type == 'cash'
        if is_cash_invoice and not cash_given and amount < target:
            cash_amount = (cash_amount + target - amount).quantize(DEC)
            amount = (cash_amount + cheques_total).quantize(DEC)

        if amount <= 0 and not on_account_rows:
            raise ValidationError("لا مبلغ للدفع.")

        if amount > 0:
            resolved_cash_id = cash_account_id or invoice.cash_or_bank_account_id
            if not resolved_cash_id:
                from accounting.services import resolve_default_cash_account
                default_cash = resolve_default_cash_account(invoice.tenant_id)
                resolved_cash_id = default_cash.pk if default_cash else None
            if not resolved_cash_id:
                raise ValidationError(
                    "دفع الفاتورة %s يحتاج حساب صندوق/بنك لتحرير سند الصرف. عيّن "
                    "صندوقاً افتراضياً في الإعدادات أو حدّد حساب الصندوق على "
                    "الفاتورة." % invoice.invoice_number
                )
            payment = SupplierPayment.objects.create(
                tenant_id=invoice.tenant_id,
                partner_id=invoice.partner_id,
                purchase_invoice=invoice,
                payment_date=payment_date or invoice.invoice_date or timezone.localdate(),
                amount=amount,
                currency_id=invoice.currency_id,
                exchange_rate=pay_rate,
                cash_or_bank_account_id=resolved_cash_id,
                notes="سند صرف من داخل الفاتورة",
            )
            create_supplier_payment_cheques(payment, cheque_rows)
            allocated = min(amount, target)
            if allocated > 0:
                SupplierPaymentAllocation.objects.create(
                    tenant_id=invoice.tenant_id,
                    payment=payment,
                    invoice=invoice,
                    amount=allocated,
                    amount_in_invoice_currency=allocated,
                )
            post_supplier_payment(payment, user=user)
            from core.activity import log_activity
            log_activity(
                action='payment', entity_type='supplier_payment',
                entity_id=payment.id, entity_label='#%s' % payment.id,
                description='سند صرف من داخل الفاتورة',
                partner_ids=[payment.partner_id], tenant=invoice.tenant, user=user,
            )
            log_activity(
                action='post', entity_type='supplier_payment',
                entity_id=payment.id, entity_label='#%s' % payment.id,
                description='ترحيل سند صرف من داخل الفاتورة',
                partner_ids=[payment.partner_id], tenant=invoice.tenant, user=user,
            )

        for row in on_account_rows:
            source = SupplierPayment.objects.filter(
                pk=row['payment_id'], tenant_id=invoice.tenant_id,
            ).first()
            if source is None:
                raise ValidationError(
                    "سند الصرف #%s غير موجود في هذه الشركة." % row['payment_id']
                )
            if source.partner_id != invoice.partner_id:
                raise ValidationError(
                    "سند الصرف #%s لا يخصّ مورّد الفاتورة." % source.pk
                )
            if not source.is_posted:
                raise ValidationError(
                    "سند الصرف #%s غير مرحّل — لا رصيد منه على الحساب." % source.pk
                )
            allocate_supplier_payment(
                source, [{'invoice': invoice.pk, 'amount': row['amount']}], user=user,
            )

        invoice = type(invoice).objects.get(pk=invoice.pk)
        left = Decimal(
            str(purchase_invoice_payment_summary(invoice)['remaining_balance'])
        ).quantize(DEC)
        if is_cash_invoice and left > DEC:
            raise ValidationError(
                "الفاتورة نقدية — المدفوع لا يغطي الإجمالي؛ اجعلها فاتورة ذمم "
                "(آجلة) أو أكمل المبلغ."
            )
    logger.info(
        "Paid purchase invoice %s: payment=%s amount=%s on_account=%s left=%s",
        invoice.invoice_number, getattr(payment, 'id', None), amount,
        on_account_total, left,
    )
    return payment
