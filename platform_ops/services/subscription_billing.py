"""فوترة اشتراكات الخدمة (المرحلة 8A): الحساب والاستحقاق والفحص المسبق وإصدار الفواتير."""
import calendar
import datetime
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction

from tenants.models import Currency

from ..models import (
    ServiceSubscription,
    SubscriptionBillingRecord,
)
from .foundation import (
    BillingError,
    BillingConfigurationError,
    BillingPeriodError,
)

# ==============================================================================
# المرحلة 8A: فوترة اشتراكات الخدمة الشهرية (Issue #207 Stage 8A)
# ==============================================================================


def calculate_subscription_billing(
    subscription: ServiceSubscription,
) -> dict:
    """حساب مستحقات الفوترة لاشتراك الخدمة وفق المعادلة المعتمدة:

    Monthly charge = monthly_fee + max(consumed_quota - included_quota, 0) * overage_unit_price
    """
    monthly_fee = Decimal(str(subscription.monthly_fee or 0)).quantize(Decimal("0.01"))
    included_quota = int(subscription.included_quota or 0)
    consumed_quota = int(subscription.consumed_quota or 0)
    overage_unit_price = Decimal(str(subscription.overage_unit_price or 0)).quantize(Decimal("0.01"))

    overage_units = max(consumed_quota - included_quota, 0)
    overage_fee = (Decimal(overage_units) * overage_unit_price).quantize(Decimal("0.01"))
    total_amount = (monthly_fee + overage_fee).quantize(Decimal("0.01"))

    return {
        "monthly_fee": monthly_fee,
        "included_quota": included_quota,
        "consumed_quota": consumed_quota,
        "overage_units": overage_units,
        "overage_unit_price": overage_unit_price,
        "overage_fee": overage_fee,
        "total_amount": total_amount,
    }


def get_tenant_quota_usage(tenant) -> dict:
    """استهلاكُ الشركة من باقتها واقترابُها من الحدّ — **للزبون نفسِه**.

    القصّة ٦٢: «أريد أن أرى استهلاكي من الباقة واقترابي من الحدّ، حتى لا تفاجئني
    الفاتورة». فالأرقامُ المعروضةُ هي أرقامُ الفوترة نفسُها (`calculate_subscription_billing`)
    لا حسبةٌ ثانيةٌ تتباعد عنها.

    شركةٌ بلا اشتراكٍ تُعيد `has_subscription=False` بدل أن تسقط — الشاشةُ تعرض
    حالةً لا خطأً.
    """
    subscription = ServiceSubscription.objects.filter(tenant=tenant).first()
    if subscription is None:
        return {"has_subscription": False}

    calc = calculate_subscription_billing(subscription)
    included = calc["included_quota"]
    consumed = calc["consumed_quota"]
    remaining = max(included - consumed, 0)
    # نسبةُ الاستهلاك بلا قسمةٍ على صفر: باقةٌ بلا حدٍّ تعني أنّ كلّ عمليّةٍ زائدة.
    usage_percent = round((consumed / included) * 100, 2) if included > 0 else None

    # المبالغُ نصوصٌ عشريّةٌ مقرَّبة ("290.00") كما تُسلسلها حقولُ `DecimalField` في
    # بقيّة الوحدة — لا أعدادٌ عائمةٌ يُقرّبها المتصفّحُ على هواه.
    return {
        "has_subscription": True,
        "status": subscription.status,
        "status_display": subscription.get_status_display(),
        "plan": subscription.plan,
        "period_start": subscription.period_start,
        "period_end": subscription.period_end,
        "monthly_fee": str(calc["monthly_fee"]),
        "included_quota": included,
        "consumed_quota": consumed,
        "remaining_quota": remaining,
        "usage_percent": usage_percent,
        "overage_units": calc["overage_units"],
        "overage_unit_price": str(calc["overage_unit_price"]),
        "overage_fee": str(calc["overage_fee"]),
        "projected_total": str(calc["total_amount"]),
    }


def _calendar_month_bounds(day: datetime.date) -> tuple[datetime.date, datetime.date]:
    """أول وآخر يوم في الشهر الميلادي المحتوي على `day` — حاسبة الشهر الوحيدة.

    تستعملها الفوترة لتقديم الدورة بعد كل تحصيل، والتفعيل المدفوع لضبط أول
    دورة فوترة قبل أي تحصيل — بدل حاسبتين قد تختلفان لاحقاً.
    """
    _, last_day = calendar.monthrange(day.year, day.month)
    return datetime.date(day.year, day.month, 1), datetime.date(day.year, day.month, last_day)


def _first_day_of_next_month(day: datetime.date) -> datetime.date:
    if day.month == 12:
        return datetime.date(day.year + 1, 1, 1)
    return datetime.date(day.year, day.month + 1, 1)


def _first_billing_period_after_activation(activation_day: datetime.date) -> tuple[datetime.date, datetime.date]:
    """دورة الفوترة الأولى لاشتراك مدفوع: الشهر الميلادي التالي لشهر التفعيل كاملاً.

    قرارٌ صريحٌ للـpilot بلا prorating (§١): بقيّة شهر التفعيل لا تُفوتَر، وأول
    دورةٍ حقيقيّة تبدأ في اليوم الأول من الشهر التالي — فشركةٌ فُعِّلت في ٣٠ من
    الشهر لا تُحاسَب على شهرٍ كامل لم تستهلكه.
    """
    return _calendar_month_bounds(_first_day_of_next_month(activation_day))


def resolve_subscription_billing_products(
    subscription, *, fixed_fee_product_id: int | None = None, overage_product_id: int | None = None,
) -> tuple[int | None, int | None]:
    """أصناف فوترة الاشتراك: تجاوز صريح من الأمر، ثم لقطة الاشتراك من سياسته، ثم إعدادات الخادم للصفوف القديمة."""
    fixed = (
        fixed_fee_product_id
        or subscription.fixed_fee_product_id
        or getattr(settings, "PLATFORM_OPS_BILLING_FIXED_FEE_PRODUCT_ID", None)
    )
    overage = (
        overage_product_id
        or subscription.overage_product_id
        or getattr(settings, "PLATFORM_OPS_BILLING_OVERAGE_PRODUCT_ID", None)
    )
    return fixed, overage


def resolve_billing_period_bounds(period_str: str) -> tuple[datetime.date, datetime.date]:
    """تحليل نص الفترة بصيغة YYYY-MM واستخراج تاريخ البداية والنهاية الميلاديين بأمان."""
    raw = str(period_str or "").strip()
    import re
    m = re.match(r"^(\d{4})-(\d{2})$", raw)
    if not m:
        raise BillingPeriodError(
            "invalid_period_format",
            f"صيغة الفترة «{period_str}» غير صالحة؛ يجب أن تكون YYYY-MM (مثال: 2026-08).",
            status_code=400,
        )
    year, month = int(m.group(1)), int(m.group(2))
    if not (1 <= month <= 12):
        raise BillingPeriodError(
            "invalid_period_month",
            f"الشهر {month} غير صالح؛ يجب أن يكون بين 1 و 12.",
            status_code=400,
        )
    _, last_day = calendar.monthrange(year, month)
    return datetime.date(year, month, 1), datetime.date(year, month, last_day)


def billing_preflight(
    *,
    subscription: ServiceSubscription,
    period_start: datetime.date,
    period_end: datetime.date,
    fixed_fee_product_id: int | None = None,
    overage_product_id: int | None = None,
    check_already_billed: bool = True,
    raise_exception: bool = False,
) -> BillingError | None:
    """فحص مسبق موحد لصلاحية فوترة اشتراك خدمة لدورة معينة.

    يتحقق من:
    1. حالة الاشتراك نشطة.
    2. عدم الفوترة مسبقاً لنفس الدورة (إن طُلبت).
    3. مطابقة دورة الاشتراك للدورة المطلوبة.
    4. ربط الاشتراك بعميل فوترة.
    5. أن عميل الفوترة لا يتبع نفس شركة الاشتراك (أ٥).
    6. وجود صنف الرسم الثابت وأنه خدمي ويتبع شركة المنصة.
    7. إذا وُجد استهلاك زائد، التحقق من تحديد صنف العمليات الزائدة ووجوده وأنه خدمي ويتبع شركة المنصة.
    """
    from inventory.models import Product

    if subscription.status == ServiceSubscription.Status.TRIAL:
        err = BillingPeriodError(
            "subscription_in_trial",
            f"اشتراك الشركة «{subscription.tenant}» في فترة تجربة ولا يجوز فوترته.",
            status_code=400,
        )
        if raise_exception:
            raise err
        return err

    if subscription.status != ServiceSubscription.Status.ACTIVE:
        err = BillingPeriodError(
            "subscription_inactive",
            f"اشتراك الشركة «{subscription.tenant}» غير نشط ({subscription.get_status_display()}).",
            status_code=400,
        )
        if raise_exception:
            raise err
        return err

    if check_already_billed:
        if SubscriptionBillingRecord.objects.filter(
            subscription=subscription,
            period_start=period_start,
            period_end=period_end,
        ).exists():
            err = BillingPeriodError(
                "already_billed",
                f"تمت فوترة اشتراك الشركة «{subscription.tenant}» للدورة ({period_start} إلى {period_end}) مسبقاً.",
                status_code=400,
            )
            if raise_exception:
                raise err
            return err

    if subscription.period_start and subscription.period_start > period_end:
        err = BillingPeriodError(
            "subscription_not_yet_billable",
            f"دورة اشتراك الشركة «{subscription.tenant}» تبدأ في {subscription.period_start}، "
            f"بعد نهاية الدورة المطلوبة ({period_end}) — لم تحن دورته الأولى بعد.",
            status_code=400,
        )
        if raise_exception:
            raise err
        return err

    if subscription.period_start and subscription.period_end:
        if (
            subscription.period_start != period_start
            or subscription.period_end != period_end
        ):
            err = BillingPeriodError(
                "period_mismatch",
                f"دورة الاشتراك الحالية ({subscription.period_start} إلى {subscription.period_end}) "
                f"لا تطابق دورة الفوترة المطلوبة ({period_start} إلى {period_end}).",
                status_code=400,
            )
            if raise_exception:
                raise err
            return err

    if not subscription.billing_customer_id:
        err = BillingConfigurationError(
            "missing_billing_customer",
            f"الاشتراك للشركة «{subscription.tenant}» غير مربوط بعميل فوترة في شركة المنصة.",
            status_code=400,
        )
        if raise_exception:
            raise err
        return err

    customer = subscription.billing_customer
    if customer.tenant_id == subscription.tenant_id:
        err = BillingPeriodError(
            "billing_customer_same_tenant",
            f"عميل الفوترة يتبع نفس شركة الاشتراك ({subscription.tenant_id})؛ يجب أن يكون في شركة المنصة.",
            status_code=400,
        )
        if raise_exception:
            raise err
        return err

    platform_tenant = customer.tenant

    if not fixed_fee_product_id:
        err = BillingConfigurationError(
            "missing_fixed_fee_product",
            "يجب تحديد معرّف صنف الرسم الثابت (fixed_fee_product_id).",
            status_code=400,
        )
        if raise_exception:
            raise err
        return err

    fixed_product = Product.objects.filter(pk=fixed_fee_product_id).first()
    if not fixed_product:
        err = BillingConfigurationError(
            "fixed_fee_product_not_found",
            f"صنف الرسم الثابت برقم {fixed_fee_product_id} غير موجود.",
            status_code=400,
        )
        if raise_exception:
            raise err
        return err

    if fixed_product.tenant_id != platform_tenant.TenantID:
        err = BillingConfigurationError(
            "fixed_fee_product_cross_tenant",
            f"صنف الرسم الثابت يتبع شركة أخرى ({fixed_product.tenant_id}) غير شركة المنصة المفوترة ({platform_tenant.TenantID}).",
            status_code=400,
        )
        if raise_exception:
            raise err
        return err

    if not getattr(fixed_product, "is_service", False):
        err = BillingConfigurationError(
            "fixed_fee_product_not_service",
            f"صنف الرسم الثابت «{fixed_product.sku}» ليس صنفاً خدمياً (is_service=True).",
            status_code=400,
        )
        if raise_exception:
            raise err
        return err

    calc = calculate_subscription_billing(subscription)
    if calc["overage_units"] > 0 and not overage_product_id:
        err = BillingConfigurationError(
            "missing_overage_product",
            f"توجد عمليات زائدة ({calc['overage_units']}) ولكن لم يُحدد صنف للعمليات الزائدة.",
            status_code=400,
        )
        if raise_exception:
            raise err
        return err

    if overage_product_id:
        overage_product = Product.objects.filter(pk=overage_product_id).first()
        if not overage_product:
            err = BillingConfigurationError(
                "overage_product_not_found",
                f"صنف العمليات الزائدة برقم {overage_product_id} غير موجود.",
                status_code=400,
            )
            if raise_exception:
                raise err
            return err

        if overage_product.tenant_id != platform_tenant.TenantID:
            err = BillingConfigurationError(
                "overage_product_cross_tenant",
                f"صنف العمليات الزائدة يتبع شركة أخرى ({overage_product.tenant_id}) غير شركة المنصة المفوترة ({platform_tenant.TenantID}).",
                status_code=400,
            )
            if raise_exception:
                raise err
            return err

        if not getattr(overage_product, "is_service", False):
            err = BillingConfigurationError(
                "overage_product_not_service",
                f"صنف العمليات الزائدة «{overage_product.sku}» ليس صنفاً خدمياً (is_service=True).",
                status_code=400,
            )
            if raise_exception:
                raise err
            return err

    return None


@transaction.atomic
def bill_subscription_for_period(
    *,
    subscription_id: int,
    period_start: datetime.date,
    period_end: datetime.date,
    fixed_fee_product_id: int | None = None,
    overage_product_id: int | None = None,
    currency_id: int | None = None,
    user=None,
) -> tuple[SubscriptionBillingRecord, bool]:
    """إصدار فاتورة بيعٍ حقيقيّة لاشتراك خدمة المتابعة والإدخال عن دورة محددة وترحيلها.

    الضمانات الصارمة:
    1. الذرية التامة (transaction.atomic): نجاح كل شيء أو لا شيء.
    2. عدم التكرار (Idempotency): التحقق من وجود SubscriptionBillingRecord لنفس الدورة،
       والقيد الفريد في قاعدة البيانات يحمي من التسابق (race condition).
    3. عزل الشركات: لا تخمين لشركة المنصة، بل تُستنتج حصراً من billing_customer.tenant.
       تُرفض الأصناف التابعة لشركة أخرى أو غير الخدمية قبل أي تعديل.
    4. ترحيل حقيقي: عبر SalesInvoiceSerializer ثم post_sales_invoice الذي يمر عبر post_journal.
       لا كتابة مباشرة لقيود المحاسبة إطلاقاً.
    5. إعادة ضبط العداد والدورة: فقط بعد نجاح الترحيل، يُعاد consumed_quota إلى 0
       وتتقدّم الدورة إلى الشهر التالي.
    """
    from inventory.models import Product
    from sales.models import SalesInvoice, SalesSettings
    from sales.serializers import SalesInvoiceSerializer
    from sales.services import post_sales_invoice

    # 1. قفل صف الاشتراك بدون select_related
    try:
        subscription = ServiceSubscription.objects.select_for_update().get(pk=subscription_id)
    except ServiceSubscription.DoesNotExist:
        raise BillingConfigurationError(
            "subscription_not_found",
            f"اشتراك الخدمة برقم {subscription_id} غير موجود.",
            status_code=404,
        )

    # الأصناف: تجاوز صريح، وإلا لقطة الاشتراك من سياسته، وإلا إعدادات الخادم للصفوف القديمة.
    fixed_fee_product_id, overage_product_id = resolve_subscription_billing_products(
        subscription, fixed_fee_product_id=fixed_fee_product_id, overage_product_id=overage_product_id,
    )

    # 2. فحص idempotency السريع
    existing_record = (
        SubscriptionBillingRecord.objects.select_related("invoice")
        .filter(
            subscription=subscription,
            period_start=period_start,
            period_end=period_end,
        )
        .first()
    )
    if existing_record:
        return existing_record, False

    # 3. الفحص الشامل الموحد
    billing_preflight(
        subscription=subscription,
        period_start=period_start,
        period_end=period_end,
        fixed_fee_product_id=fixed_fee_product_id,
        overage_product_id=overage_product_id,
        check_already_billed=False,
        raise_exception=True,
    )

    customer = subscription.billing_customer
    platform_tenant = customer.tenant
    fixed_product = Product.objects.filter(pk=fixed_fee_product_id).first()
    overage_product = Product.objects.filter(pk=overage_product_id).first() if overage_product_id else None

    calc = calculate_subscription_billing(subscription)

    # أ٤: إذا كان المبلغ الإجمالي صفراً أو دون الحد وبلا رسم ثابت:
    # إنشاء سجل فوترة بدون فاتورة، وتقديم الدورة، وتصفير العداد ضمن المعاملة الذرية
    if calc["total_amount"] <= 0:
        try:
            with transaction.atomic():
                billing_record = SubscriptionBillingRecord.objects.create(
                    subscription=subscription,
                    period_start=period_start,
                    period_end=period_end,
                    invoice=None,
                    monthly_fee=calc["monthly_fee"],
                    included_quota=calc["included_quota"],
                    consumed_quota=calc["consumed_quota"],
                    overage_units=calc["overage_units"],
                    overage_unit_price=calc["overage_unit_price"],
                    overage_fee=calc["overage_fee"],
                    total_amount=Decimal("0.00"),
                )
        except IntegrityError:
            raise BillingPeriodError(
                "billing_record_conflict",
                f"دورة الفوترة ({period_start} إلى {period_end}) لهذا الاشتراك فُوترت "
                f"في معاملةٍ متزامنة؛ أُلغيت الفاتورة المكرّرة ولم تُعتمد.",
                status_code=409,
            )

        next_start, next_end = _calendar_month_bounds(period_end + datetime.timedelta(days=1))

        subscription.consumed_quota = 0
        subscription.period_start = next_start
        subscription.period_end = next_end
        subscription.save(
            update_fields=["consumed_quota", "period_start", "period_end", "updated_at"]
        )

        return billing_record, True

    # 7. حل العملة
    curr = None
    if currency_id:
        curr = Currency.objects.filter(pk=currency_id).first()
    if not curr:
        ss = SalesSettings.objects.filter(tenant=platform_tenant).first()
        if ss and ss.default_currency:
            curr = ss.default_currency
    if not curr:
        curr = Currency.objects.filter(IsBaseCurrency=True).first() or Currency.objects.first()
    if not curr:
        raise BillingConfigurationError(
            "missing_currency",
            "لم يتم العثور على عملة صالحة لإصدار الفاتورة.",
            status_code=400,
        )

    # 8. بناء سطور الفاتورة
    lines_data = []
    # سطر الرسم الشهري الثابت
    if calc["monthly_fee"] > 0 or calc["overage_units"] == 0:
        lines_data.append({
            "product": fixed_product.pk,
            "quantity": Decimal("1.00"),
            "unit_price": calc["monthly_fee"],
            "customer_note": f"اشتراك خدمة المتابعة والإدخال - باقة {subscription.plan} ({period_start} إلى {period_end})",
        })

    # سطر العمليات الزائدة (يُحذف تماماً إن كانت 0)
    if calc["overage_units"] > 0 and overage_product:
        lines_data.append({
            "product": overage_product.pk,
            "quantity": Decimal(str(calc["overage_units"])),
            "unit_price": calc["overage_unit_price"],
            "customer_note": f"عمليات إضافية زائدة عن الباقة ({calc['overage_units']} عملية × {calc['overage_unit_price']})",
        })

    # 9. إنشاء الفاتورة عبر SalesInvoiceSerializer
    invoice_payload = {
        "invoice_kind": SalesInvoice.INVOICE_KIND_SALE,
        "invoice_type": SalesInvoice.INVOICE_CREDIT,
        "customer": customer.pk,
        "currency": curr.pk,
        "invoice_date": period_end,
        "due_date": period_end,
        "stock_on_post": False,
        "notes": f"فاتورة خدمة المتابعة والإدخال لشركة «{subscription.tenant}» عن الفترة {period_start} إلى {period_end}",
        "lines": lines_data,
    }

    serializer = SalesInvoiceSerializer(data=invoice_payload)
    serializer.is_valid(raise_exception=True)
    invoice = serializer.save(tenant=platform_tenant)

    # 10. ترحيل الفاتورة محاسبياً عبر الخدمة المعتمدة
    posted_invoice = post_sales_invoice(invoice, user=user)

    # 11. تسجيل سجل التدقيق والفوترة (مع حماية DB UniqueConstraint)
    #
    # الحارسُ الأوّلُ لعدم التكرار هو القفلُ على صفّ الاشتراك في الخطوة ١: معاملتان
    # متزامنتان تصطفّان، فترى الثانيةُ سجلَّ الأولى في الخطوة ٢ وتعود بلا فاتورة.
    # والقيدُ الفريدُ في القاعدة هو الحارسُ الأخير. فإن سقط الأخيرُ رغم الأوّل فهذا
    # **ليس موضعَ تعافٍ صامت**: الفاتورةُ رُحّلت للتوّ في هذه المعاملة نفسِها، فالعودةُ
    # بـ«السجلّ القائم» تعني اعتمادَ المعاملة وتركَ فاتورةٍ مرحَّلةٍ في الدفاتر لا
    # يذكرها أيُّ سجلِّ فوترة — أي فاتورةٌ مكرَّرةٌ صامتةٌ على الزبون. ولذلك نرفع
    # الخطأ فترتدّ المعاملةُ كاملةً بالفاتورة وقيدِها.
    #
    # و`transaction.atomic` الداخليّةُ نقطةُ حفظ: بدونها يترك خطأُ القاعدة المعاملةَ
    # الخارجيّةَ في حالةٍ معطوبةٍ فيرتدّ أيُّ استعلامٍ لاحقٍ بـ`TransactionManagementError`
    # بدل الخطأ الحقيقيّ.
    try:
        with transaction.atomic():
            billing_record = SubscriptionBillingRecord.objects.create(
                subscription=subscription,
                period_start=period_start,
                period_end=period_end,
                invoice=posted_invoice,
                monthly_fee=calc["monthly_fee"],
                included_quota=calc["included_quota"],
                consumed_quota=calc["consumed_quota"],
                overage_units=calc["overage_units"],
                overage_unit_price=calc["overage_unit_price"],
                overage_fee=calc["overage_fee"],
                total_amount=calc["total_amount"],
            )
    except IntegrityError:
        raise BillingPeriodError(
            "billing_record_conflict",
            f"دورة الفوترة ({period_start} إلى {period_end}) لهذا الاشتراك فُوترت "
            f"في معاملةٍ متزامنة؛ أُلغيت الفاتورة المكرّرة ولم تُعتمد.",
            status_code=409,
        )

    # 12. تدوير دورة الاشتراك وتصفير العداد بأمان
    next_start, next_end = _calendar_month_bounds(period_end + datetime.timedelta(days=1))

    subscription.consumed_quota = 0
    subscription.period_start = next_start
    subscription.period_end = next_end
    subscription.save(
        update_fields=["consumed_quota", "period_start", "period_end", "updated_at"]
    )

    return billing_record, True


def bill_subscriptions_for_period(
    *,
    period_start: datetime.date,
    period_end: datetime.date,
    fixed_fee_product_id: int | None = None,
    overage_product_id: int | None = None,
    currency_id: int | None = None,
    subscription_id: int | None = None,
    tenant_id: int | None = None,
    user=None,
) -> dict:
    """تشغيل الفوترة لمجموعة الاشتراكات المستحقة للدورة المحددة.

    - تفلتر الاشتراكات النشطة فقط.
    - تقبل التصفية باشتراك بعينه أو شركة بعينها.
    - تتجاهل الاشتراكات غير المستحقة أو التي فُوّترت مسبقاً دون إيقاف باقي الدفعة.
    """
    qs = ServiceSubscription.objects.all()
    if subscription_id:
        qs = qs.filter(pk=subscription_id)
    if tenant_id:
        qs = qs.filter(tenant_id=tenant_id)

    billed = []
    already_billed = []
    skipped = []
    errors = []

    candidates = list(qs.order_by("id"))
    for sub in candidates:
        # فحص مسبق للاشتراكات غير المحددة صراحة
        is_targeted = bool(subscription_id or tenant_id)

        if sub.status != ServiceSubscription.Status.ACTIVE:
            if is_targeted:
                errors.append({
                    "subscription_id": sub.id,
                    "tenant_id": sub.tenant_id,
                    "error": f"الاشتراك غير نشط ({sub.get_status_display()})",
                })
            else:
                skipped.append({
                    "subscription_id": sub.id,
                    "tenant_id": sub.tenant_id,
                    "reason": f"غير نشط ({sub.get_status_display()})",
                })
            continue

        # فحص الدورة إن كان مسجلاً
        if sub.period_start and sub.period_end:
            if sub.period_start != period_start or sub.period_end != period_end:
                # تحقق مما إذا كان قد فُوّتر لهذه الدورة مسبقاً
                existing = (
                    SubscriptionBillingRecord.objects.select_related("invoice")
                    .filter(
                        subscription=sub,
                        period_start=period_start,
                        period_end=period_end,
                    )
                    .first()
                )
                if existing:
                    already_billed.append({
                        "subscription_id": sub.id,
                        "tenant_id": sub.tenant_id,
                        "invoice_id": existing.invoice_id,
                        "invoice_number": existing.invoice.invoice_number if existing.invoice else "",
                        "total_amount": str(existing.total_amount),
                    })
                    continue
                if is_targeted:
                    errors.append({
                        "subscription_id": sub.id,
                        "tenant_id": sub.tenant_id,
                        "error": (
                            f"دورة الاشتراك ({sub.period_start} إلى {sub.period_end}) "
                            f"لا تطابق دورة الفوترة ({period_start} إلى {period_end})"
                        ),
                    })
                else:
                    skipped.append({
                        "subscription_id": sub.id,
                        "tenant_id": sub.tenant_id,
                        "reason": f"دورة الاشتراك ({sub.period_start} إلى {sub.period_end}) لا تطابق الدورة المطلوبة",
                    })
                continue

        # محاولة الفوترة
        try:
            record, created = bill_subscription_for_period(
                subscription_id=sub.id,
                period_start=period_start,
                period_end=period_end,
                fixed_fee_product_id=fixed_fee_product_id,
                overage_product_id=overage_product_id,
                currency_id=currency_id,
                user=user,
            )
            item = {
                "subscription_id": sub.id,
                "tenant_id": sub.tenant_id,
                "invoice_id": record.invoice_id,
                "invoice_number": record.invoice.invoice_number if record.invoice else "",
                "total_amount": str(record.total_amount),
            }
            if created:
                billed.append(item)
            else:
                already_billed.append(item)
        except Exception as exc:
            errors.append({
                "subscription_id": sub.id,
                "tenant_id": sub.tenant_id,
                "error": str(exc),
            })

    return {
        "period_start": str(period_start),
        "period_end": str(period_end),
        "candidates_count": len(candidates),
        "billed_count": len(billed),
        "already_billed_count": len(already_billed),
        "skipped_count": len(skipped),
        "error_count": len(errors),
        "billed": billed,
        "already_billed": already_billed,
        "skipped": skipped,
        "errors": errors,
    }
