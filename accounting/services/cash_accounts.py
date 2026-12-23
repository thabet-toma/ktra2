"""حسابات الصناديق والبنوك: حلّ صندوق الدفع الافتراضي وبدائله."""
from django.core.exceptions import ValidationError
from ..models import Account
from partners.models import Partner


# T-DEFACC: أكواد الصندوق/البنك في الشجرة المعيارية — 1101 النقدية، 1102 البنوك،
# 1110 صناديق النقدية. تُستعمل حين تكون الإعدادات فارغة كي لا يبقى أي مستند بلا صندوق.
#
# T-CASHBOX M1 — **هذه عُقَد مجمّعة لا صناديق**: المطابقة هنا تامّة (`code=`)،
# و«1110 صناديق النقدية» أبُ الصناديق لا صندوق؛ الصندوق الفعلي كوده `1110B0001`.
# فبنيوياً لم تكن هذه السلسلة تُعيد صندوقاً حقيقياً أبداً: شركةٌ بعشرة صناديق
# كانت كل سنداتها تقع على «1101 النقدية» العامّ. لذلك تسبقها الآن خطوة الصندوق
# المسجَّل، وبقيت هي آخر شبكة أمان لشجرةٍ بلا صناديق مسجَّلة.
DEFAULT_CASH_ACCOUNT_CODES = ("1101", "1102", "1110")


def _without_partner_accounts(qs, tenant_id: int):
    """يُسقط حسابات الأطراف من مرشّحي الصندوق — الذمّة ليست نقداً.

    المطابقة بالاسم (`صندوق`/`نقد`/`بنك`) هي الخطوة الوحيدة التي **تخمّن**،
    والاسم ليس ملكاً للشركة وحدها: `accounting/api.py` (`sync_partner_accounting`)
    يسمّي حساب الطرف باسم صاحبه ويعيد تسميته معه. فزبونٌ اسمه «صندوق التوفير»
    أو مورّدٌ اسمه «بنك فلسطين» يصنع في الشجرة حساباً يطابق التخمين حرفاً بحرف.
    اختيارهُ صندوقاً يُنتج قيداً يدين ويدائن الحساب نفسه — **متوازناً**، فلا
    ميزانٌ ولا مطابقةٌ تكشفه: مالٌ خاطئ صامت.

    الاستبعاد بمصدرَين لأن أيّاً منهما وحده يثقب: التصنيف المخزَّن (`sub_type`)
    يفوت شجرةً قديمةً لم تُصنَّف، ورابط الطرف يفوت حساباً قُطع رابطه وبقي في
    الشجرة باسم صاحبه.

    دالّةٌ لا سطرٌ مكرَّر لأن لها مستعملَين: هذا السلّم (مسار المال) و
    `core/reports/treasury.py` (`_cash_movements`) (مسار العرض). ونسختان من
    قاعدةٍ واحدة تفترقان عند أول تعديل يُنسى في إحداهما.
    """
    from ..account_classification import SUB_TYPE_PAYABLE, SUB_TYPE_RECEIVABLE

    return qs.exclude(
        sub_type__in=(SUB_TYPE_RECEIVABLE, SUB_TYPE_PAYABLE),
    ).exclude(
        id__in=Partner.objects.filter(
            tenant_id=tenant_id, linked_account_id__isnull=False,
        ).values("linked_account_id"),
    )


def _default_cash_box_link(tenant_id: int, *, currency_code: str | None = None):
    """صندوق الشركة الافتراضي: المُعلَن `is_default` ← مطابق العملة ← أوّل نشط."""
    from ..models import CashBoxLedgerAccount

    base = (
        CashBoxLedgerAccount.objects
        .filter(tenant_id=tenant_id, is_active=True, account__is_active=True)
        .select_related("account")
    )
    if currency_code:
        matching = base.filter(currency_code__iexact=currency_code)
        return (
            matching.filter(is_default=True).first()
            or matching.order_by("id").first()
            or base.filter(is_default=True).first()
            or base.order_by("id").first()
        )
    return base.filter(is_default=True).first() or base.order_by("id").first()


def resolve_cash_account(tenant_id: int, *, explicit_account_id=None, user=None,
                         currency_code: str | None = None, required: bool = True):
    """سلّم حلّ حساب الصندوق/البنك — **المصدر الواحد لكل المستندات**.

    T-CASHBOX M3: كان في النظام محلّان لا يتحادثان (`resolve_default_cash_account`
    للمستندات، و`accounting/cashbox.py` (`resolve_default_cash_box_account`)
    لدفعات الاستيراد) وثالثٌ ضمنيّ في الواجهة يلتقط «أوّل حساب نقدي في الشجرة».
    الترتيب الآن واحد لا ثالث له:

    الاختيار الصريح ← صندوق المستخدم الافتراضي ← صندوق الشركة الافتراضي ←
    إعدادات المبيعات/الشراء ← الشجرة المعيارية (شبكة أمان) ← خطأ إرشادي.

    و«أوّل حساب نقدي» ليست خطوةً هنا ولا في أي مكان: ترتيبُ الشجرة ليس نيّةَ
    مستخدم، ومنه جاءت شكوى «الدفع دائماً من صندوق الشيقل».
    """
    if explicit_account_id:
        acc = Account.objects.filter(
            pk=explicit_account_id, tenant_id=tenant_id, is_active=True,
        ).first()
        if not acc:
            raise ValidationError(
                "حساب الصندوق/البنك المحدد غير موجود أو لا يتبع هذه الشركة."
            )
        return acc

    if user is not None and getattr(user, "is_authenticated", False):
        from ..models import CashBoxUserDefault

        pref = (
            CashBoxUserDefault.objects
            .filter(tenant_id=tenant_id, user=user,
                    cash_box__is_active=True, cash_box__account__is_active=True)
            .select_related("cash_box__account")
            .first()
        )
        # تفضيل المستخدم يُتخطّى إن خالف عملة المستند — صندوقٌ بعملة أخرى
        # اختيارٌ خاطئ صامت، والسلّم يكمل إلى ما يطابق.
        if pref and (
            not currency_code
            or (pref.cash_box.currency_code or "").upper() == currency_code.upper()
        ):
            return pref.cash_box.account

    link = _default_cash_box_link(tenant_id, currency_code=currency_code)
    if link is not None:
        return link.account

    from sales.models import SalesSettings
    from logistics.models import PurchaseSettings

    ss = SalesSettings.objects.filter(tenant_id=tenant_id).first()
    if ss and ss.default_cash_account_id:
        return ss.default_cash_account
    ps = PurchaseSettings.objects.filter(tenant_id=tenant_id).first()
    if ps and ps.default_cash_account_id:
        return ps.default_cash_account

    from django.db.models import Q

    base = Account.objects.filter(
        tenant_id=tenant_id, account_type="Asset", is_active=True,
    )
    for code in DEFAULT_CASH_ACCOUNT_CODES:
        hit = base.filter(code=code).first()
        if hit:
            return hit
    # الشبكة الأخيرة تقرأ الاسم — ولا تُقرأ أسماء الأطراف معها
    # (`_without_partner_accounts`).
    fallback = (
        _without_partner_accounts(base, tenant_id)
        .filter(
            Q(name__icontains="صندوق") | Q(name__icontains="نقد") | Q(name__icontains="بنك")
        )
        .order_by("code")
        .first()
    )
    if fallback is None and required:
        raise ValidationError(
            "لا يوجد صندوق أو حساب بنكي في هذه الشركة. أنشئ صندوقاً من شاشة "
            "«صناديق الكاش»، أو عيّن الصندوق الافتراضي في إعدادات المبيعات."
        )
    return fallback


def resolve_default_cash_account(tenant_id: int):
    """حساب الصندوق/البنك الافتراضي للشركة — غلافٌ متوافق فوق `resolve_cash_account`.

    يبقى لأن له مستدعين كثراً يتوقّعون `None` لا استثناءً عند الشجرة الفارغة.
    الكود الجديد ينادي `resolve_cash_account` مباشرةً ليمرّر المستخدم والعملة.
    """
    return resolve_cash_account(tenant_id, required=False)
