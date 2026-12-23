"""ترحيل حركات الشيك: حسابات الطرفين وقيد الحركة والتحقق من الربط بالمستند."""
from django.core.exceptions import ValidationError
from ..models import Account
from decimal import Decimal
from core.terminology import term as tenant_term

from .currency import require_payment_rate
from .journal import post_journal
from .cash_accounts import resolve_default_cash_account


#: CHQ-1 — كودا حسابَي الشيكات الواردة. 1109 لا 1108: **1108 مأخوذ إنتاجياً**
#: لحساب «بضاعة مسلَّمة لم تُفوتَر» الذي يُنشئه
#: `sales/services/delivery.py` (`resolve_goods_delivered_unbilled_account`) تلقائياً
#: لأي شركة سلّمت بضاعة قبل فوترتها.
CHEQUES_UNDER_COLLECTION_CODE = "1107"
CHEQUES_IN_HAND_CODE = "1109"


def _resolve_cheque_under_collection_account(tenant_id: int):
    """حساب «شيكات برسم التحصيل» (1107) — الورقة في البنك بانتظار التحصيل.

    task13 M2: البحث القديم بـ code__startswith="1106" كان يلتقط
    «دفعات مقدمة للموردين» في الشجرة المعيارية ⇒ ترحيل خاطئ.

    CHQ-1: بدخول حساب «شيكات في المحفظة» صار في الشجرة حسابا أصلٍ اسم كليهما
    يحوي «شيكات»، فمطابقةُ الاسم المفتوحة صارت خطراً صامتاً: قيد الإيداع
    (1107 ÷ 1109) قد يقع بطرفيه على الحساب نفسه، **فيتوازن** ولا تكشفه أي
    موازنة ولا أي تأكيد رصيد. لذلك: الإعدادات ← الكود 1107 بالضبط ← مطابقة اسم
    **تستثني حساب المحفظة صراحةً** (للشجرات القديمة غير المعيارية) ← خطأ صريح.
    لا يُعاد None أبداً — المستدعي كان يترجمه إلى رسالة عامة.
    """
    from sales.models import SalesSettings
    ss = SalesSettings.objects.filter(tenant_id=tenant_id).first()
    if ss and ss.default_cheques_under_collection_account_id:
        return ss.default_cheques_under_collection_account
    base = Account.objects.filter(tenant_id=tenant_id, account_type="Asset", is_active=True)
    acc = (
        base.filter(code=CHEQUES_UNDER_COLLECTION_CODE).first()
        or base.filter(name__icontains="شيكات")
              .exclude(code=CHEQUES_IN_HAND_CODE)
              .exclude(name__icontains="المحفظة")
              .exclude(name__icontains="in hand")
              .order_by("code").first()
    )
    if acc is None:
        # CHQ-4: تباينٌ كان يوقف المستخدم في منتصف الدورة — مسار ترحيل السند
        # يُنشئ 1107 تلقائياً (`sales/services/calc.py`)، ومسار حركة الشيك كان
        # يرمي. فشركةٌ بلا 1107 تُرحّل سندها بنجاح ثم يفشل أول إيداع بلا مخرج
        # من الشاشة. المسارَان الآن ينشئان الحساب نفسه من الشجرة المعيارية.
        from tenants.models import Tenant
        from tenants.services import ensure_operational_account

        tenant = Tenant.objects.filter(pk=tenant_id).first()
        acc = ensure_operational_account(
            tenant, CHEQUES_UNDER_COLLECTION_CODE) if tenant else None
    if acc is None:
        raise ValidationError(
            "لا يوجد حساب «شيكات برسم التحصيل» (1107) في شجرة هذه الشركة. "
            "أنشئه أو عيّنه في إعدادات المبيعات قبل تحريك الشيك."
        )
    return acc


def _resolve_cheque_in_hand_account(tenant_id: int):
    """حساب «شيكات في المحفظة» (1109) — الورقة في اليد، لم تُودَع بعد.

    CHQ-1: الحاسم الذي يجعل «قيد الإيداع» ممكناً (1107 ÷ 1109) كما في دفترة
    والأصيل. **صريحٌ عمداً**: الإعدادات ← الكود 1109 بالضبط ← إنشاؤه من الشجرة
    المعيارية. لا مطابقة بالاسم إطلاقاً — «شيكات برسم التحصيل» يحوي الكلمة
    نفسها، ومطابقةٌ خاطئة هنا تنتج قيداً متوازناً على حساب واحد لا يكشفه شيء.
    """
    from sales.models import SalesSettings
    from tenants.models import Tenant
    from tenants.services import ensure_operational_account

    ss = SalesSettings.objects.filter(tenant_id=tenant_id).first()
    if ss and ss.default_cheques_in_hand_account_id:
        return ss.default_cheques_in_hand_account
    acc = Account.objects.filter(
        tenant_id=tenant_id, code=CHEQUES_IN_HAND_CODE, is_active=True,
    ).first()
    if acc is None:
        # الشركات المبذورة قبل CHQ-1 لا تحمله — يُنشأ من الشجرة المعيارية بدل
        # ردّ المستخدم وهو يودع شيكاً (نفس نهج 2111 في `resolve_cheques_payable_account`).
        tenant = Tenant.objects.filter(pk=tenant_id).first()
        acc = ensure_operational_account(tenant, CHEQUES_IN_HAND_CODE) if tenant else None
    if acc is None:
        raise ValidationError(
            "تعذّر تحديد حساب «شيكات في المحفظة» (1109) — أنشئه في شجرة "
            "الحسابات أو عيّنه في إعدادات المبيعات."
        )
    return acc


def _resolve_incoming_cheque_asset_account(cheque):
    """أي حساب أصلٍ تجلس عليه هذه الورقة **الآن** — قبل الحركة.

    الحالة هي المميِّز، لا نوع الحركة: `Received` ⇒ المحفظة (1109)، وما عداها
    ⇒ برسم التحصيل (1107). هكذا يكمل الشيك القديم مساره القديم حرفياً بينما
    يمشي الجديد على المسار الجديد، بلا ترحيل بيانات ولا قيد يُعاد كتابته.
    """
    if cheque.status == 'Received':
        return _resolve_cheque_in_hand_account(cheque.tenant_id)
    return _resolve_cheque_under_collection_account(cheque.tenant_id)


def _resolve_cheque_cash_account(tenant_id: int, account_id=None):
    """حساب الصندوق/البنك لوجهة التحصيل — صريح أو افتراضي الإعدادات."""
    if account_id:
        acc = Account.objects.filter(pk=account_id, tenant_id=tenant_id, is_active=True).first()
        if not acc:
            raise ValidationError("حساب الصندوق/البنك المحدد غير موجود أو لا يتبع هذه الشركة.")
        return acc
    acc = resolve_default_cash_account(tenant_id)
    if acc:
        return acc
    raise ValidationError(
        "حدّد حساب الصندوق/البنك للتحويل، أو عيّن default_cash_account في إعدادات المبيعات."
    )


def _resolve_cheque_ar_account(cheque):
    """حساب ذمم العميل لارتداد/تسوية الشيك."""
    from sales.models import SalesSettings
    partner = cheque.partner or (cheque.sales_invoice.customer if cheque.sales_invoice_id else None)
    if partner is None:
        raise ValidationError("الشيك بلا عميل مرتبط — لا يمكن تحديد حساب الذمم.")
    if partner.linked_account_id:
        return partner.linked_account, partner
    if partner.group_id and partner.group.account_receivable_id:
        return partner.group.account_receivable, partner
    ss = SalesSettings.objects.filter(tenant_id=cheque.tenant_id).first()
    if ss and ss.default_ar_account_id:
        return ss.default_ar_account, partner
    raise ValidationError("لا يوجد حساب ذمم للعميل المرتبط بالشيك.")


def _resolve_cheque_payable_account(tenant_id: int):
    """T-CHQ2: حساب «شيكات برسم الدفع» — مصدر واحد مع ترحيل سند الصرف."""
    from sales.services import resolve_cheques_payable_account
    return resolve_cheques_payable_account(tenant_id)


def _resolve_cheque_supplier_account(cheque):
    """T-CHQ2: حساب ذمم المورد لارتداد/تسوية شيك صادر — مرآة حساب العميل."""
    from logistics.services import _resolve_ap_account
    partner = cheque.partner or (
        cheque.supplier_payment.partner if cheque.supplier_payment_id else None
    )
    if partner is None:
        raise ValidationError("الشيك الصادر بلا مورد مرتبط — لا يمكن تحديد حساب الذمم.")
    return _resolve_ap_account(partner), partner


def _resolve_cheque_endorsee_account(cheque):
    """CHQ-1: حساب ذمم المستفيد من التظهير — مرآة حساب المورد في السداد النقدي."""
    from logistics.services import _resolve_ap_account
    partner = cheque.endorsed_to
    if partner is None:
        raise ValidationError(
            "التظهير يحتاج الطرف المستفيد — حدّد المورد الذي ظُهِّر له الشيك."
        )
    if partner.tenant_id != cheque.tenant_id:
        raise ValidationError("الطرف المستفيد لا يتبع هذه الشركة.")
    return _resolve_ap_account(partner), partner


def cheque_is_linked_to_document(cheque) -> bool:
    """الشيك داخل الدفاتر عبر سند قبض/صرف أو فاتورة — قيده مُرحَّل من هناك.

    T-CHQ3: لا يوجد مسار ترحيل خاص بالشيك: الورقة تدخل الدفاتر ضمن سندها
    (أو فاتورتها) كما في الأنظمة المهنية، فما يُرحَّل هنا حركاتها لاحقاً فقط.
    """
    if cheque.direction == 'Outgoing':
        return bool(cheque.supplier_payment_id or cheque.purchase_invoice_id)
    return bool(cheque.sales_invoice_id or cheque.customer_payment_id)


def cheque_document_is_posted(cheque):
    """هل رُحِّل المستندُ الذي دخل الشيك الدفاتر ضمنه؟

    CHQ-1: `cheque_is_linked_to_document` يفحص وجود الـFK لا الترحيل، فشيكٌ
    داخل سند **لم يُرحَّل** كان يُحصَّل بقيد يدائن 1107 الذي لم يُدَّن أصلاً ⇒
    الحساب يصير سالباً والعميل يبقى مديناً رغم دخول النقد. يعيد None حين لا
    مستند أصلاً (شيك legacy يتيم — مساره القديم كما هو).
    """
    if cheque.direction == 'Outgoing':
        if cheque.supplier_payment_id:
            return bool(cheque.supplier_payment.is_posted)
        if cheque.purchase_invoice_id:
            return bool(cheque.purchase_invoice.is_posted)
        return None
    if cheque.customer_payment_id:
        return bool(cheque.customer_payment.is_posted)
    if cheque.sales_invoice_id:
        from sales.models import SalesInvoice
        return cheque.sales_invoice.status == SalesInvoice.STATUS_POSTED
    return None


#: المستند الذي دخل الشيك الدفاتر ضمنه، مرتَّباً بأولوية الدقّة لكل اتجاه:
#: السند أدقّ من الفاتورة (الشيك يُسجَّل داخله)، فيتصدّر حين يوجد الاثنان.
#: ISSUE #82: `None` علامةٌ خاصة لـ`sales_invoice` — اسمها يتبدّل بقالب الشركة
#: (اسمها البديل في مكتب المحاسبة)، فيُحلّ من المعجم عند الاستدعاء لا هنا.
_CHEQUE_SOURCE_DOCUMENTS = {
    'Incoming': (
        ('customer_payment', 'سند قبض'),
        ('sales_invoice', None),
    ),
    'Outgoing': (
        ('supplier_payment', 'سند صرف'),
        ('purchase_invoice', 'فاتورة شراء'),
    ),
}


def cheque_source_document(cheque) -> dict | None:
    """CHQ-4: المستند المصدر للشيك — نوعه ومعرّفه ورقمه وهل رُحِّل.

    شاشة الشيكات كانت طريقاً مسدوداً: ورقةٌ سندُها مسودة تُعرض لها حركات يرفضها
    `transfer_cheque` حتماً، ولا شيء في الصفّ يقول أين السند ولا كيف يُرحَّل.
    هذا الحقل هو الخيط الذي يجعل الخروج ممكناً — والشاشة تبني عليه زر «ترحيل
    السند» ورابط المستند. يعيد None لورقةٍ يتيمة (legacy) فيبقى مسارها كما هو.
    """
    for field, static_label in _CHEQUE_SOURCE_DOCUMENTS.get(cheque.direction, ()):
        if getattr(cheque, f"{field}_id", None) is None:
            continue
        label = (
            tenant_term(cheque.tenant, "doc.sales_invoice")
            if field == "sales_invoice" else static_label
        )
        doc = getattr(cheque, field)
        number = (
            getattr(doc, 'invoice_number', None)
            or getattr(doc, 'payment_number', None)
            or f"#{doc.pk}"
        )
        return {
            'type': field,
            'label': label,
            'id': doc.pk,
            'number': number,
            'is_posted': bool(cheque_document_is_posted(cheque)),
        }
    return None


def _cheque_movement_gl(cheque, movement_type, account_id=None):
    """طرفا قيد حركة الشيك ووصفه — مصدر واحد لـ`transfer_cheque` وللترحيل الرجعي.

    يُرجع (مدين، دائن، شريك المدين، شريك الدائن، الوصف).
    الشريك يُحمَّل على سطر الذمم وحده. كان يُحمَّل على السطرين، فسطرا الارتداد
    (ذمم + شيكات برسم التحصيل) يتعادلان داخل كشف العميل فلا يعود الدين يظهر
    عليه بعد ارتداد شيكه (نفس عطل task32).
    """
    dr_partner_id = cr_partner_id = None
    if cheque.direction == 'Outgoing':
        payable = _resolve_cheque_payable_account(cheque.tenant_id)
        if movement_type in ('collect', 'withdraw'):
            cash = _resolve_cheque_cash_account(cheque.tenant_id, account_id)
            dr, cr = payable, cash
            desc = f"صرف شيك صادر {cheque.cheque_number}"
        elif movement_type in ('bounce', 'cancel'):
            # CHQ-1: الإلغاء والارتداد يتشاركان القيد (الالتزام يسقط والدين
            # يعود للمورد) ويفترقان في الدلالة والسجل: الارتداد رفضٌ من البنك،
            # والإلغاء إيقافٌ منّا قبل الصرف.
            ap, partner = _resolve_cheque_supplier_account(cheque)
            dr, cr = payable, ap
            desc = (
                f"ارتداد شيك صادر {cheque.cheque_number} — إعادة الذمم للمورد"
                if movement_type == 'bounce' else
                f"إلغاء شيك صادر {cheque.cheque_number} — إعادة الذمم للمورد"
            )
            cr_partner_id = partner.pk
        else:  # settle
            ap, partner = _resolve_cheque_supplier_account(cheque)
            cash = _resolve_cheque_cash_account(cheque.tenant_id, account_id)
            dr, cr = ap, cash
            desc = f"تسوية شيك صادر مرتد {cheque.cheque_number}"
            dr_partner_id = partner.pk
    elif movement_type == 'deposit':
        # CHQ-1 — قيد الإيداع الذي طلبه المالك: الورقة تغادر المحفظة إلى البنك
        # قبل تحصيلها الفعلي. مسموح من `Received` وحدها (الإيداع من `Draft`
        # يبقى حركة ورقية بلا قيد كما كان — المسار legacy).
        uc = _resolve_cheque_under_collection_account(cheque.tenant_id)
        in_hand = _resolve_cheque_in_hand_account(cheque.tenant_id)
        dr, cr = uc, in_hand
        desc = f"إيداع شيك {cheque.cheque_number} برسم التحصيل"
    elif movement_type == 'redeposit':
        # إعادة إيداع شيك مرتد — عكس قيد الارتداد بالضبط: الذمّة تعود على
        # العميل مرة أخرى والورقة تعود إلى البنك.
        uc = _resolve_cheque_under_collection_account(cheque.tenant_id)
        ar, partner = _resolve_cheque_ar_account(cheque)
        dr, cr = uc, ar
        desc = f"إعادة إيداع شيك مرتد {cheque.cheque_number}"
        cr_partner_id = partner.pk
    elif movement_type == 'endorse':
        in_hand = _resolve_cheque_in_hand_account(cheque.tenant_id)
        ap, partner = _resolve_cheque_endorsee_account(cheque)
        dr, cr = ap, in_hand
        desc = f"تظهير شيك {cheque.cheque_number} إلى {partner.name}"
        dr_partner_id = partner.pk
    elif movement_type in ('collect', 'withdraw'):
        asset = _resolve_incoming_cheque_asset_account(cheque)
        cash = _resolve_cheque_cash_account(cheque.tenant_id, account_id)
        dr, cr = cash, asset
        desc = f"تحصيل شيك {cheque.cheque_number}"
    elif movement_type == 'bounce' and cheque.status == 'Endorsed':
        # CHQ-4: ارتداد ورقةٍ ظُهِّرت لمورد. الورقة لم تكن في 1107 ولا في 1109
        # (خرجت من المحفظة يوم التظهير)، فالقيد بين ذمّتين: دَينُ المورد يعود
        # كما كان (عكس قيد التظهير) والعميل الساحب يعود مديناً. الحالة المصدر
        # هي المميِّز — `_cheque_movement_gl` يُستدعى قبل تغييرها عمداً.
        ar, customer = _resolve_cheque_ar_account(cheque)
        ap, endorsee = _resolve_cheque_endorsee_account(cheque)
        dr, cr = ar, ap
        desc = (
            f"ارتداد شيك مظهَّر {cheque.cheque_number} — "
            f"الدين يعود على {customer.name} وعلى ذمّة {endorsee.name}"
        )
        dr_partner_id = customer.pk
        cr_partner_id = endorsee.pk
    elif movement_type == 'bounce':
        uc = _resolve_cheque_under_collection_account(cheque.tenant_id)
        ar, partner = _resolve_cheque_ar_account(cheque)
        dr, cr = ar, uc
        desc = f"ارتداد شيك {cheque.cheque_number} — إعادة الذمم على العميل"
        dr_partner_id = partner.pk
    elif movement_type == 'return_to_customer':
        # إرجاع الورقة قبل إيداعها — من `Received` وحدها له قيد (المحفظة
        # تُفرَّغ والذمّة تعود). الإرجاع بعد الارتداد بلا قيد كما كان: قيد
        # الارتداد أعاد الذمّة أصلاً.
        in_hand = _resolve_cheque_in_hand_account(cheque.tenant_id)
        ar, partner = _resolve_cheque_ar_account(cheque)
        dr, cr = ar, in_hand
        desc = f"إرجاع شيك {cheque.cheque_number} للعميل قبل إيداعه"
        dr_partner_id = partner.pk
    else:  # settle
        ar, partner = _resolve_cheque_ar_account(cheque)
        cash = _resolve_cheque_cash_account(cheque.tenant_id, account_id)
        dr, cr = cash, ar
        desc = f"تسوية شيك مرتد {cheque.cheque_number}"
        cr_partner_id = partner.pk
    return dr, cr, dr_partner_id, cr_partner_id, desc


def cheque_exchange_rate(cheque, exchange_rate=None) -> Decimal:
    """سعر صرف حركات الشيك: سعر سنده (القبض/الصرف) الذي أدخله المستخدم — لا افتراضي 1.

    الشيك بالشيكل 1. الأجنبي يتبع سنده؛ وشيكٌ أجنبي يتيم بلا سند (إرثٌ قديم) يطلب
    سعره في الحركة نفسها (`exchange_rate`). كان `post_journal` يأخذ افتراضيّه 1 لكل
    شيكٍ بالدولار في التحصيل والإيداع والارتداد والتظهير.
    """
    if exchange_rate in (None, ""):
        voucher = cheque.customer_payment or cheque.supplier_payment
        exchange_rate = voucher.exchange_rate if voucher is not None else None
    return require_payment_rate(cheque.currency_id, exchange_rate)


def post_cheque_movement_journal(cheque, movement_type, *, when, movement_id,
                                 user=None, account_id=None, branch_id=None,
                                 exchange_rate=None):
    """ترحيل قيد حركة شيك واحدة — Idempotent عبر (CHEQUE_<MOVE>, movement_id).

    CHQ-1: كان المفتاح `(CHEQUE_<MOVE>, cheque_id)` — أي حركةٌ واحدة من كل نوع
    لكل شيك مدى حياته. فارتدادٌ ثانٍ بعد إعادة إيداع كان يجد قيد الارتداد
    الأول ويعيده صامتاً: الذمّة تعود مرة واحدة والمرة الثانية تضيع. المفتاح
    الآن الحركةُ نفسها — كل حدث قيده. القيود القديمة لا تُمسّ (تحمل
    `reference_id=cheque_id` وتبقى كما هي)؛ التغيير للأمام فقط.
    """
    amount = Decimal(str(cheque.amount or 0)).quantize(Decimal("0.01"))
    dr, cr, dr_partner_id, cr_partner_id, desc = _cheque_movement_gl(
        cheque, movement_type, account_id)
    return post_journal(
        tenant_id=cheque.tenant_id,
        transaction_date=when,
        reference_type=f"CHEQUE_{movement_type.upper()}",
        reference_id=movement_id,
        description=desc,
        lines_data=[
            {"account": dr.pk, "partner": dr_partner_id,
             "debit": amount, "credit": Decimal("0"), "description": desc},
            {"account": cr.pk, "partner": cr_partner_id,
             "debit": Decimal("0"), "credit": amount, "description": desc},
        ],
        currency=cheque.currency,
        exchange_rate=cheque_exchange_rate(cheque, exchange_rate),
        user=user,
        branch_id=branch_id,
    )
