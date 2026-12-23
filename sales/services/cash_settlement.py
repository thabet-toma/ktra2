"""التسوية النقدية التلقائية للبيع النقدي والشيكات المرفقة بالفاتورة."""

from __future__ import annotations

import logging
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Q

from accounting.services import (
    require_payment_rate,
    unpost_document,
)

from sales.models import (
    CustomerPayment,
    PaymentAllocation,
    SalesInvoice,
)

from .allocation_guards import posted_allocations_total
from .settlement_checks import (
    _auto_settlement_note,
    invoice_journal_debits_ar,
    is_auto_cash_settlement,
)
from .customer_payments import post_customer_payment

logger = logging.getLogger("sales.services")

DEC = Decimal("0.01")


def release_auto_cash_settlement(invoice: SalesInvoice, *, user=None) -> list[int]:
    """يحرّر سند التسوية النقدية التلقائي قبل إلغاء ترحيل فاتورته.

    هذا السند من إنتاج الترحيل نفسه (`_auto_settle_cash_sale`) لا من إنشاء
    المستخدم، فيُحذف مع قيوده ضمن نفس معاملة إلغاء الترحيل ويُعاد إنشاؤه عند
    إعادة الترحيل — وإلا بقي معلّقاً وتضاعف عند كل إعادة ترحيل. سندات المستخدم
    لا تُمَسّ: يحرسها `guard_invoice_payments_before_unpost`.

    T-INTENT: شيكات السند تعود **مسودةً** قبل حذفه. كان الوصف يَعِد بذلك ولا
    يفعله: الشيك يبقى «برسم التحصيل» بلا سندٍ يحمله (الرابط `SET_NULL`)، فلا
    يكنسه الترحيل التالي ولا يظهر نيّةً على المسودة — تسويةٌ تضيع بصمت بين
    إلغاء ترحيلٍ وإعادته.
    """
    from accounting.services import record_document_cheque_unposting

    candidates = (
        CustomerPayment.objects.filter(tenant_id=invoice.tenant_id)
        .filter(
            Q(auto_settled_invoice_id=invoice.pk)
            | Q(allocations__invoice_id=invoice.pk)
        )
        .distinct()
        .prefetch_related("allocations")
    )
    released: list[int] = []
    for payment in candidates:
        if not is_auto_cash_settlement(payment, invoice):
            continue
        if payment.is_posted:
            unpost_document(
                tenant_id=payment.tenant_id,
                reference_id=payment.id,
                journal_reference_types=["CUSTOMER_PAYMENT"],
                user=user,
                document_label=f"سند قبض تلقائي #{payment.id}",
            )
        record_document_cheque_unposting(list(payment.cheques.all()), user=user)
        payment_id = payment.id
        payment.delete()  # صفوف التوزيع تُحذف تلقائياً (CASCADE)
        released.append(payment_id)
        logger.info(
            "Released auto cash settlement %s of invoice %s (unpost).",
            payment_id, invoice.invoice_number,
        )
    return released


def _auto_settle_cash_sale(invoice: SalesInvoice, *, user=None) -> None:
    """T-CASH2: البيع النقدي مدفوع فوراً — تسوية تلقائية فور الترحيل.

    يُنشئ ويُرحّل «سند قبض» (CustomerPayment) بكامل المتبقّي على فاتورة بيع
    نقدية، فيُفرّغ ذمم العميل (Dr صندوق / Cr ذمم) ويحوّله من «مدين» إلى «مسدَّد».

    هذا يُكمل تصميم Feature 2 (قيد الفاتورة لا يُسوّي النقدية إطلاقاً؛ التحصيل
    سند مستقل يظهر في كشف حساب العميل) — كانت الأتمتة غير مربوطة سابقاً فبقي
    البيع النقدي مديناً للأبد. لا يلمس قيد الفاتورة، فيبقى اختبار التوجيه الفرعي
    (`test_subledger_routing`) سليماً: التسوية قيد منفصل.

    آمن: يقتصر على فواتير **البيع النقدية** (لا المراجيع/الآجل)، ويقتصر على
    الفواتير التي مُدِّنت ذممها في قيدها فعلاً.

    T-ARINT: المتبقّي (grand − amount_paid) وحده **لا يكفي** حارساً — فـ
    `amount_paid` يُصفَّر من الخارج عند إلغاء الترحيل، فكان كل إعادة ترحيل تُنشئ
    سنداً إضافياً يُدائن الذمم مرّة أخرى. الحارسان الفعليان:
      1. وجود أي توزيع سند **مرحّل** على الفاتورة ⇒ سُوِّيت فعلاً، لا تُسوَّ ثانيةً.
      2. خلوّ قيد الفاتورة من مدين على حساب ذمم العميل (نمط قديم سوّى الصندوق
         داخل قيدها) ⇒ سندٌ هنا يُدائن ذمماً لم تُمدَّن.
    إن غاب حساب الصندوق يُسجَّل تحذير ويُتخطّى دون كسر الترحيل.
    """
    if invoice.invoice_type != SalesInvoice.INVOICE_CASH:
        return
    if (invoice.invoice_kind or SalesInvoice.INVOICE_KIND_SALE) != SalesInvoice.INVOICE_KIND_SALE:
        return
    settled = posted_allocations_total(invoice.pk)
    if settled > 0:
        logger.info(
            "Cash sale %s already has posted payment allocations (%s) — "
            "auto-settlement skipped.", invoice.invoice_number, settled,
        )
        return
    remaining = (
        Decimal(str(invoice.grand_total or 0)) - Decimal(str(invoice.amount_paid or 0))
    ).quantize(DEC)
    if remaining <= DEC:
        return
    if not invoice_journal_debits_ar(invoice):
        logger.warning(
            "Cash sale %s has no AR debit in its journal (legacy direct-cash "
            "posting) — auto-settlement skipped to avoid crediting untouched AR.",
            invoice.invoice_number,
        )
        return
    cash_account_id = _resolve_settlement_cash_account_id(invoice)
    if not cash_account_id:
        # T-PAYFULL: التخطّي الصامت كان يُرحّل فاتورةً «نقدية» بلا تسوية ويترك
        # العميل مديناً بكاملها — مطالبةٌ وهمية تعيش في كشف حسابه وفي أعمار
        # الذمم إلى الأبد، والشاشة تقول «تم الترحيل» فلا شيء يُنبّه صاحبها.
        # الرفض يجعل الشرط ظاهراً بدل أن يتحوّل إلى رقمٍ كاذب — وهو نفس ما
        # يفعله جانب الشراء منذ T-APPAID (`_auto_settle_cash_purchase`).
        logger.warning(
            "Cash sale %s cannot be posted: no cash/bank account on the invoice, "
            "in SalesSettings, nor in the chart of accounts.",
            invoice.invoice_number,
        )
        raise ValidationError(
            "الفاتورة نقدية ولا صندوق محدَّد عليها ولا صندوق افتراضي للشركة — "
            "اختر حساب الصندوق/البنك أو اجعلها فاتورة ذمم (آجلة)."
        )
    payment = CustomerPayment.objects.create(
        tenant_id=invoice.tenant_id,
        partner_id=invoice.customer_id,
        payment_date=invoice.invoice_date,
        amount=remaining,
        currency_id=invoice.currency_id,
        exchange_rate=require_payment_rate(invoice.currency_id, invoice.exchange_rate),
        cash_or_bank_account_id=cash_account_id,
        # T-ARINT: العلامة تجعل السند مملوكاً للفاتورة — يُحرَّر معها عند إلغاء
        # ترحيلها بدل أن يبقى معلّقاً ويتكرّر عند إعادته.
        auto_settled_invoice=invoice,
        notes=_auto_settlement_note(invoice),
    )
    PaymentAllocation.objects.create(
        tenant_id=invoice.tenant_id,
        payment=payment,
        invoice=invoice,
        amount=remaining,
    )
    post_customer_payment(payment, user=user)
    from core.activity import log_activity
    log_activity(
        action="payment", entity_type="customer_payment", entity_id=payment.id,
        entity_label=f"#{payment.id}", description="سند قبض نقدي تلقائي",
        partner_ids=[payment.partner_id], tenant=invoice.tenant, user=user,
    )
    log_activity(
        action="post", entity_type="customer_payment", entity_id=payment.id,
        entity_label=f"#{payment.id}", description="ترحيل سند قبض نقدي تلقائي",
        partner_ids=[payment.partner_id], tenant=invoice.tenant, user=user,
    )
    logger.info(
        "Auto-settled cash sale %s via customer payment %s (amount %s).",
        invoice.invoice_number, payment.id, remaining,
    )


def _attached_settlement_note(invoice: SalesInvoice) -> str:
    """توقيع سند تحصيل ما وصل مرفقاً مع الفاتورة (شيكات ± نقد)."""
    return f"تحصيل مرفق مع الفاتورة {invoice.invoice_number}"


def _resolve_settlement_cash_account_id(invoice: SalesInvoice) -> int | None:
    """صندوق تسوية الفاتورة: النقدي المرفق ← حسابها النقدي ← افتراضي الشركة.

    T-CASHBOX M1: المرفق **أولاً** لا ثانياً. `attached_cash_account` لا يكتبه
    إلا مسار «إرفاق دفعة» (وهو `read_only` على السيريالايزر)، فهو اختيار
    المستخدم الصريح لهذه الدفعة بعينها؛ بينما `cash_or_bank_account` على الرأس
    تملؤه الواجهة تلقائياً. بالترتيب المعكوس كان الرأس المملوء آلياً يبتلع
    اختيار المستخدم فيُدائَن صندوقٌ لم يخترْه أحد.
    """
    cash_account_id = invoice.attached_cash_account_id or invoice.cash_or_bank_account_id
    if cash_account_id:
        return cash_account_id
    # T-DEFACC: مصدر الصندوق الافتراضي واحد لكل المعاملات.
    from accounting.services import resolve_default_cash_account

    default_cash = resolve_default_cash_account(invoice.tenant_id)
    return default_cash.pk if default_cash else None


def _settle_attached_cheques(invoice: SalesInvoice, *, user=None) -> None:
    """T1: الدفعة المرفقة بالفاتورة (شيكات ± نقد) تُحصَّل بسند قبض مملوك لها،
    لا داخل قيدها.

    قبل هذا كانت تُرحَّل سطرين في قيد الفاتورة نفسه (مدين شيكات برسم التحصيل /
    دائن ذمم) وتزيد `amount_paid` بلا صفّ `PaymentAllocation` واحد — فيقول
    الحقل «دُفع» بينما لا توزيع يُثبته: تنكسر حالة الفاتورة المشتقّة، ويسقط
    الحارس الذي يمنع تحصيل المبلغ مرّتين، ولا يظهر التحصيل مستنداً في كشف حساب
    العميل. السند هنا يمرّ من `post_customer_payment` — نفس مسار شاشة السندات —
    فيقسم المدين بين «شيكات برسم التحصيل» والصندوق ويُرقّي الشيكات بنفسه.

    على الفاتورة **النقدية** يغطّي السند نفسه باقي المبلغ نقداً، فيبقى تحصيلها
    مستنداً واحداً ويجد `_auto_settle_cash_sale` بعده الفاتورةَ مسوّاةً فيتخطّاها.

    السند من إنتاج الترحيل لا من إنشاء المستخدم (`auto_settled_invoice`) ⇒
    يُحرَّر مع إلغاء ترحيل الفاتورة (`release_auto_cash_settlement`) وتعود
    شيكاته مسودةً، فلا يبقى دائن ذمم بلا مقابل ولا يتكرّر عند إعادة الترحيل.

    T-INTENT: `attached_cash_amount` **لا يُمسح** عند الترحيل — هو سجلّ النيّة
    الدائم، والتجسّد هو السند نفسه. فإلغاء الترحيل يحرّر السند ويعيد الشيكات
    مسودةً وتبقى النيّة كما أدخلها المستخدم، فتُعاد الحالة بلا سطر كود إضافي.
    """
    from accounting.models import Cheque

    if (invoice.invoice_kind or SalesInvoice.INVOICE_KIND_SALE) != SalesInvoice.INVOICE_KIND_SALE:
        # الشيك الوارد لا معنى له على مرجع أو على فاتورة شراء — يُترك مسودةً
        # بلا تسوية بدل أن يُقيَّد بإشارة مقلوبة.
        return
    cheques = list(
        Cheque.objects.filter(
            tenant_id=invoice.tenant_id, sales_invoice=invoice,
            status="Draft", customer_payment__isnull=True,
        )
    )
    cheques_total = sum(
        (Decimal(str(c.amount or 0)) for c in cheques), Decimal("0")
    ).quantize(DEC)
    # T-INTENT: نيّة النقد المحفوظة على المسودة تُكنَس هنا مع الشيكات في سند واحد.
    cash_intent = Decimal(str(invoice.attached_cash_amount or 0)).quantize(DEC)
    if cheques_total + cash_intent <= 0:
        return
    if not invoice_journal_debits_ar(invoice):
        logger.warning(
            "Invoice %s has no AR debit in its journal — attached cheques left "
            "as drafts to avoid crediting untouched AR.", invoice.invoice_number,
        )
        return
    settled = posted_allocations_total(invoice.pk)
    remaining = (
        Decimal(str(invoice.grand_total or 0))
        - max(Decimal(str(invoice.amount_paid or 0)), settled)
    ).quantize(DEC)
    if remaining <= 0:
        return
    # نيّة النقد تُقصّ على ما بقي فعلاً بعد الشيكات: نيّةٌ بائتة نجت من إلغاء
    # ترحيلٍ ثم حُصّلت الفاتورة يدوياً لا يجوز أن تُدفع مرّة ثانية عند إعادته.
    cash_part = min(cash_intent, max((remaining - cheques_total).quantize(DEC), Decimal("0")))
    amount = (cheques_total + cash_part).quantize(DEC)
    # البيع النقدي مدفوع فوراً ⇒ يُكمل السندُ نفسه ما لم يغطّه المرفق نقداً.
    if invoice.invoice_type == SalesInvoice.INVOICE_CASH and remaining > amount:
        amount = remaining
    cash_account_id = _resolve_settlement_cash_account_id(invoice)
    if not cash_account_id:
        # الصندوق حقل إلزامي على السند. التخطّي هنا يعني إسقاط دفعة مقبوضة
        # بصمت، فالترحيل كلّه يرتدّ ويبقى المستند مسودة مع رسالة تُسمّي الإعداد.
        raise ValidationError(
            f"الفاتورة {invoice.invoice_number} عليها دفعة مرفقة لكن لا يوجد "
            "حساب صندوق/بنك لتحرير سند القبض. عيّن `default_cash_account` في "
            "إعدادات المبيعات أو حدّد حساب الصندوق على الفاتورة."
        )
    payment = CustomerPayment.objects.create(
        tenant_id=invoice.tenant_id,
        partner_id=invoice.customer_id,
        payment_date=invoice.invoice_date,
        amount=amount,
        currency_id=invoice.currency_id,
        exchange_rate=require_payment_rate(invoice.currency_id, invoice.exchange_rate),
        cash_or_bank_account_id=cash_account_id,
        auto_settled_invoice=invoice,
        notes=_attached_settlement_note(invoice),
    )
    Cheque.objects.filter(pk__in=[c.pk for c in cheques]).update(
        customer_payment=payment
    )
    PaymentAllocation.objects.create(
        tenant_id=invoice.tenant_id,
        payment=payment,
        invoice=invoice,
        amount=min(amount, remaining),
    )
    post_customer_payment(payment, user=user)
    from core.activity import log_activity

    log_activity(
        action="payment", entity_type="customer_payment", entity_id=payment.id,
        entity_label=f"#{payment.id}", description="سند قبض دفعة مرفقة",
        partner_ids=[payment.partner_id], tenant=invoice.tenant, user=user,
    )
    log_activity(
        action="post", entity_type="customer_payment", entity_id=payment.id,
        entity_label=f"#{payment.id}", description="ترحيل سند قبض دفعة مرفقة",
        partner_ids=[payment.partner_id], tenant=invoice.tenant, user=user,
    )
    logger.info(
        "Settled attached payment of invoice %s via customer payment %s "
        "(cheques %s + cash %s of %s).",
        invoice.invoice_number, payment.id, cheques_total, cash_part, amount,
    )
