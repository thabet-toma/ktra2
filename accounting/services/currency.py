"""العملات: أسعار الصرف والتحويل وفحص سعر الدفع والتوزيع بعملة الفاتورة."""
import datetime
import logging

from django.core.exceptions import ValidationError
from ..models import (
    Account,
    ExchangeRate,
)
from decimal import Decimal, InvalidOperation
from tenants.models import Currency
from django.utils import timezone

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────
#  Currency Conversion Utilities
# ─────────────────────────────────────────────────────────

def get_exchange_rate(
    tenant_id: int,
    from_currency_id: int,
    to_currency_id: int,
    effective_date=None,
) -> Decimal:
    """
    يجلب سعر الصرف من جدول exchange_rates.
    يبحث عن أحدث سعر صرف بتاريخ <= effective_date.
    إذا لم يجد يبحث بالعكس (to→from) ويقلبه.
    يرمي ValidationError إذا لم يجد أي سعر.
    """
    if from_currency_id == to_currency_id:
        return Decimal("1")

    if effective_date is None:
        effective_date = timezone.localdate()
    if isinstance(effective_date, str):
        effective_date = datetime.datetime.strptime(effective_date, "%Y-%m-%d").date()

    # بحث مباشر: from → to
    direct = (
        ExchangeRate.objects.filter(
            tenant_id=tenant_id,
            from_currency_id=from_currency_id,
            to_currency_id=to_currency_id,
            effective_date__lte=effective_date,
        )
        .order_by("-effective_date")
        .values_list("rate", flat=True)
        .first()
    )
    if direct is not None:
        return Decimal(str(direct))

    # بحث عكسي: to → from ثم القلب
    inverse = (
        ExchangeRate.objects.filter(
            tenant_id=tenant_id,
            from_currency_id=to_currency_id,
            to_currency_id=from_currency_id,
            effective_date__lte=effective_date,
        )
        .order_by("-effective_date")
        .values_list("rate", flat=True)
        .first()
    )
    if inverse is not None and Decimal(str(inverse)) != 0:
        return (Decimal("1") / Decimal(str(inverse))).quantize(Decimal("0.000001"))

    raise ValidationError(
        f"لا يوجد سعر صرف مسجّل للتحويل من العملة {from_currency_id} "
        f"إلى العملة {to_currency_id} بتاريخ {effective_date} أو قبله. "
        f"سجّل سعر الصرف في جدول أسعار الصرف أولاً."
    )


def convert_amount(
    amount: Decimal,
    from_currency_id: int,
    to_currency_id: int,
    tenant_id: int,
    effective_date=None,
    explicit_rate: Decimal | None = None,
) -> tuple[Decimal, Decimal]:
    """
    يحوّل مبلغاً من عملة إلى عملة أخرى.
    
    Parameters:
        amount: المبلغ بالعملة المصدر
        from_currency_id: عملة المصدر
        to_currency_id: عملة الهدف
        tenant_id: الشركة
        effective_date: تاريخ السعر
        explicit_rate: سعر صرف صريح (لو المستخدم حدده)
        
    Returns:
        (converted_amount, rate_used)
    """
    if from_currency_id == to_currency_id:
        return amount, Decimal("1")

    if explicit_rate is not None and explicit_rate > 0:
        rate = Decimal(str(explicit_rate))
    else:
        rate = get_exchange_rate(tenant_id, from_currency_id, to_currency_id, effective_date)

    converted = (Decimal(str(amount)) * rate).quantize(Decimal("0.01"))
    return converted, rate


PAYMENT_RATE_REQUIRED = (
    "أدخل سعر صرف {code} — كم شيكلاً تساوي الوحدة (رقم أكبر من صفر وغير 1)."
)


def payment_currency(currency):
    """`Currency` من كائنٍ أو معرّف — None يبقى None (عملة الأساس في المستندات القديمة)."""
    if currency is None or isinstance(currency, Currency):
        return currency
    obj = Currency.objects.filter(pk=currency).first()
    if obj is None:
        raise ValidationError({"currency": ["عملة غير معروفة."]})
    return obj


def require_payment_rate(currency, rate, *, field: str = "exchange_rate") -> Decimal:
    """سعر صرف الدفعة كما أدخله المستخدم — القاعدة الواحدة لكل مسار دفع.

    عملة الأساس (أو بلا عملة) ⇒ 1 حتماً أيّاً كان المُرسَل: لا خانة ولا خطأ.
    غيرها ⇒ السعر من الطلب إلزامي: غائبٌ أو ≤ 0 **أو 1** ⇒ `ValidationError` على
    الحقل `field`. سعر 1 لعملةٍ أجنبية هو بالضبط الخطأ الصامت الذي كان يُرحِّل الدولار
    بالشيكل؛ فلا افتراضي ولا جدول أسعار ولا سعر المستند الأب.
    """
    cur = payment_currency(currency)
    if cur is None or cur.IsBaseCurrency:
        return Decimal("1")
    try:
        value = Decimal(str(rate).strip()) if rate not in (None, "") else None
    except (InvalidOperation, ValueError):
        value = None
    if value is None or not value.is_finite() or value <= 0 or value == 1:
        logger.info("payment rate rejected currency=%s rate=%r field=%s", cur.Code, rate, field)
        raise ValidationError({field: [PAYMENT_RATE_REQUIRED.format(code=cur.Code)]})
    return value


def allocation_in_invoice_currency(
    amount, *, pay_currency, pay_rate, invoice_currency, stated_in_invoice=None,
) -> tuple[Decimal, Decimal]:
    """(المبلغ بعملة الفاتورة، معامل التحويل) لتوزيع سندٍ على فاتورة — بلا جدول أسعار الصرف.

    - العملة نفسها ⇒ المبلغ نفسه، معامل 1.
    - الفاتورة بالشيكل والسند أجنبي ⇒ سعر السند الذي أدخله المستخدم (`require_payment_rate`).
    - غير ذلك (سند شيكل على فاتورة دولار، أو عملتان أجنبيتان) ⇒ سعر السند لا يكفي:
      يذكر المستخدم كم يسدّد هذا التوزيع من الفاتورة بعملتها (`stated_in_invoice`)
      والمعامل نسبتُه. كان كل ذلك يقرأ جدول الأسعار بتاريخ الدفعة ويتجاهل سعر السند.
    """
    amount = Decimal(str(amount))
    pay_cur = payment_currency(pay_currency)
    inv_cur = payment_currency(invoice_currency)
    pay_base = pay_cur is None or pay_cur.IsBaseCurrency
    inv_base = inv_cur is None or inv_cur.IsBaseCurrency
    if (pay_base and inv_base) or (
            pay_cur is not None and inv_cur is not None and pay_cur.pk == inv_cur.pk):
        return amount, Decimal("1")
    if inv_base:
        factor = require_payment_rate(pay_cur, pay_rate)
        return (amount * factor).quantize(Decimal("0.01")), factor
    try:
        stated = Decimal(str(stated_in_invoice)) if stated_in_invoice not in (None, "") else None
    except (InvalidOperation, ValueError):
        stated = None
    if stated is None or not stated.is_finite() or stated <= 0 or amount <= 0:
        pay_code = pay_cur.Code if pay_cur is not None else "الشيكل"
        raise ValidationError(
            f"حدّد كم يسدّد هذا التوزيع من الفاتورة بعملتها ({inv_cur.Code}) — "
            f"لا سعر صرف ضمني بين {pay_code} و{inv_cur.Code}."
        )
    stated = stated.quantize(Decimal("0.01"))
    return stated, (stated / amount).quantize(Decimal("0.000001"))


def resolve_forex_account(tenant_id: int) -> Account | None:
    """
    يبحث عن حساب فروقات العملة (Forex Gain/Loss).
    يبحث عن حساب باسم يحتوي 'فرق عمل' أو 'forex' أو 'exchange' ضمن Expense أو Revenue.
    """
    keywords = ["فرق عمل", "فروق عمل", "forex", "exchange diff", "exchange gain"]
    for kw in keywords:
        acc = Account.objects.filter(
            tenant_id=tenant_id,
            is_active=True,
            name__icontains=kw,
        ).first()
        if acc:
            return acc
    return None
