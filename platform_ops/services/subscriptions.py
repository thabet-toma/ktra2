"""دورة حياة اشتراك الخدمة: البدء والتفعيل والتعليق والاستئناف والإلغاء وتعديل الشروط."""
import datetime

from django.db import IntegrityError, transaction
from django.utils import timezone

from tenants.models import Tenant

from ..models import (
    ServiceSubscriptionEvent,
    ServiceSubscription,
)
from .foundation import (
    logger,
    DEFAULT_SERVICE_PLAN,
    PlatformOpsError,
    BillingConfigurationError,
    SubscriptionManagementError,
    SubscriptionManagementConflict,
)
from .eligibility import _log_subscription_event
from .subscription_policies import (
    _validate_subscription_decimal,
    _validate_included_quota,
    _normalize_plan,
    get_active_subscription_policy,
    validate_billing_customer_for_subscription,
)
from .subscription_billing import _first_billing_period_after_activation
from .engagements import (
    resume_engagement,
    deactivate_service_subscription,
)
from .service_units import _require_active_service_unit_catalog

def _default_scheduled_cancellation_date(subscription) -> datetime.date:
    """نهاية الدورة الحالية أو التجربة — بلا prorating في الـpilot (قرار §1)."""
    in_trial = subscription.status == ServiceSubscription.Status.TRIAL or (
        subscription.status == ServiceSubscription.Status.SUSPENDED
        and subscription.pre_suspension_status == ServiceSubscription.Status.TRIAL
    )
    if in_trial and subscription.trial_ends_at:
        return timezone.localtime(subscription.trial_ends_at).date()
    if subscription.period_start and timezone.localdate() < subscription.period_start:
        return subscription.period_start - datetime.timedelta(days=1)
    if subscription.period_end:
        return subscription.period_end
    return timezone.localdate()


@transaction.atomic
def start_service_trial(
    *, tenant, plan: str | None = None, actor=None, correlation_id: str = "",
) -> ServiceSubscription:
    """يبدأ تجربة مجانية لشركة بلا أي صف اشتراك سابق — تجربة واحدة مدى حياة الشركة."""
    # قفلُ صفّ الشركة الموجود أولاً يُسلسل التفعيل: قفلُ صفّ اشتراكٍ غير موجود على MySQL
    # يأخذ gap lock فتتشابك معاملتان تُدرجان معاً (1213) بدل أن تنتظر إحداهما الأخرى.
    try:
        tenant_obj = Tenant.objects.select_for_update().get(pk=getattr(tenant, "pk", tenant))
    except Tenant.DoesNotExist:
        raise SubscriptionManagementError("tenant_not_found", "الشركة غير موجودة.")
    existing = ServiceSubscription.objects.select_for_update().filter(tenant_id=tenant_obj.pk).first()
    if existing:
        code = "trial_already_used" if existing.trial_started_at else "subscription_already_exists"
        raise SubscriptionManagementConflict(code, "لا يمكن بدء تجربة جديدة لهذه الشركة.")

    plan_name = _normalize_plan(plan) or DEFAULT_SERVICE_PLAN
    active_policy = get_active_subscription_policy(plan=plan_name)
    if active_policy is None:
        raise SubscriptionManagementError("subscription_policy_missing", "فعّل سياسة اشتراك قبل بدء تجربة.")
    if not active_policy.trial_days:
        raise SubscriptionManagementError("trial_not_configured", "السياسة الفعالة لا تمنح أيام تجربة.")
    _require_active_service_unit_catalog()

    now = timezone.now()
    try:
        subscription = ServiceSubscription.objects.create(
            tenant=tenant_obj,
            status=ServiceSubscription.Status.TRIAL,
            plan=plan_name,
            fixed_fee_product_id=active_policy.fixed_fee_product_id,
            overage_product_id=active_policy.overage_product_id,
            monthly_fee=active_policy.monthly_fee,
            included_quota=active_policy.included_quota,
            overage_unit_price=active_policy.overage_unit_price,
            trial_days=active_policy.trial_days,
            trial_started_at=now,
            trial_ends_at=now + datetime.timedelta(days=active_policy.trial_days),
            billing_tenant=active_policy.billing_tenant,
            subscription_policy_version=active_policy.version,
        )
    except IntegrityError:
        raise SubscriptionManagementConflict(
            "subscription_activation_conflict",
            "يوجد تفعيل متزامن لهذه الشركة؛ أعد تحميل الاشتراك.",
        )
    _log_subscription_event(
        subscription,
        action=ServiceSubscriptionEvent.Action.TRIAL_STARTED,
        from_status="",
        to_status=ServiceSubscription.Status.TRIAL,
        actor=actor,
        correlation_id=correlation_id,
        details={"trial_days": active_policy.trial_days},
    )
    return subscription


@transaction.atomic
def activate_paid_subscription(
    *, tenant, billing_customer=None, plan: str | None = None, actor=None, correlation_id: str = "",
) -> ServiceSubscription:
    """يفعّل اشتراكاً مدفوعاً من لا شيء أو من تجربة أو من ملغى — لا يمنح تجربة ثانية أبداً.

    يخدم هذا المسار كلاً من «تفعيل مدفوع مباشر» و«تحويل التجربة إلى مدفوع»:
    الفارق بينهما حالة المصدر وحدها، والانتقال والسجل نفسهما. تحويل التجربة
    **يبقي لقطة أسعارها** كما التُقطت لحظة بدئها، بينما التفعيل من لا شيء أو
    من اشتراكٍ ملغىً يلتقط نسخة السياسة الفعّالة الآن (§٣: الأسعار القديمة
    المجمَّدة على صفٍّ ملغىً لا تصحّ لإحيائه). وكل دخولٍ إلى `active` هنا يضبط
    دورة فوترة أولى جديدة تبدأ أول الشهر الميلادي التالي بلا استثناء
    (`_first_billing_period_after_activation`) — لا فوترة جزئية لبقيّة شهر
    التفعيل نفسه.
    """
    # قفلُ صفّ الشركة الموجود أولاً يُسلسل التفعيل: قفلُ صفّ اشتراكٍ غير موجود على MySQL
    # يأخذ gap lock فتتشابك معاملتان تُدرجان معاً (1213) بدل أن تنتظر إحداهما الأخرى.
    try:
        tenant_obj = Tenant.objects.select_for_update().get(pk=getattr(tenant, "pk", tenant))
    except Tenant.DoesNotExist:
        raise SubscriptionManagementError("tenant_not_found", "الشركة غير موجودة.")
    locked = ServiceSubscription.objects.select_for_update().filter(tenant_id=tenant_obj.pk).first()
    if locked and locked.status == ServiceSubscription.Status.ACTIVE:
        raise SubscriptionManagementConflict("subscription_already_active", "اشتراك الشركة نشط بالفعل.")
    if locked and locked.status == ServiceSubscription.Status.SUSPENDED:
        raise SubscriptionManagementConflict("subscription_suspended", "استأنف الاشتراك المعلق أولاً.")

    previous_status = locked.status if locked else ""
    is_trial_conversion = previous_status == ServiceSubscription.Status.TRIAL
    cleared_scheduled_cancellation_date = locked.scheduled_cancellation_date if locked else None
    # إعادة التفعيل من "لا شيء" أو من "ملغى" تلتقط سياسة اليوم؛ تحويل التجربة وحده يُبقي لقطتها.
    needs_fresh_snapshot = not is_trial_conversion
    requested_plan = _normalize_plan(plan)
    if is_trial_conversion and requested_plan and requested_plan != locked.plan:
        raise SubscriptionManagementError(
            "plan_fixed_by_trial",
            "تحويل التجربة يُبقي خطتها وأسعارها الملتقطة؛ لتغيير الخطة ألغِ التجربة ثم فعّل اشتراكاً جديداً.",
        )
    plan_name = (
        locked.plan if is_trial_conversion
        else requested_plan or (locked.plan if locked else "") or DEFAULT_SERVICE_PLAN
    )

    active_policy = get_active_subscription_policy(plan=plan_name) if needs_fresh_snapshot else None
    if needs_fresh_snapshot and active_policy is None:
        raise SubscriptionManagementError(
            "subscription_policy_missing", "فعّل سياسة اشتراك قبل إنشاء اشتراك خدمة جديد.",
        )
    _require_active_service_unit_catalog()

    billing_tenant_id = active_policy.billing_tenant_id if needs_fresh_snapshot else locked.billing_tenant_id
    if billing_customer is None:
        raise BillingConfigurationError("billing_customer_required", "عميل الفوترة مطلوب للتفعيل المدفوع.", status_code=400)
    validate_billing_customer_for_subscription(
        customer=billing_customer, tenant_id=tenant_obj.pk, billing_tenant_id=billing_tenant_id,
    )

    period_start, period_end = _first_billing_period_after_activation(timezone.localdate())

    locked_existed = locked is not None
    if locked is None:
        try:
            locked = ServiceSubscription.objects.create(
                tenant=tenant_obj,
                status=ServiceSubscription.Status.ACTIVE,
                plan=plan_name,
                monthly_fee=active_policy.monthly_fee,
                included_quota=active_policy.included_quota,
                overage_unit_price=active_policy.overage_unit_price,
                billing_customer=billing_customer,
                billing_tenant=active_policy.billing_tenant,
                subscription_policy_version=active_policy.version,
                fixed_fee_product_id=active_policy.fixed_fee_product_id,
                overage_product_id=active_policy.overage_product_id,
                period_start=period_start,
                period_end=period_end,
            )
        except IntegrityError:
            raise SubscriptionManagementConflict(
                "subscription_activation_conflict",
                "يوجد تفعيل متزامن لهذه الشركة؛ أعد تحميل الاشتراك.",
            )
    else:
        previous_terms = {
            "plan": locked.plan,
            "monthly_fee": str(locked.monthly_fee),
            "included_quota": locked.included_quota,
            "overage_unit_price": str(locked.overage_unit_price),
            "billing_tenant_id": locked.billing_tenant_id,
            "billing_customer_id": locked.billing_customer_id,
            "subscription_policy_version": locked.subscription_policy_version,
        }
        locked.status = ServiceSubscription.Status.ACTIVE
        locked.scheduled_cancellation_date = None
        locked.cancellation_reason = ""
        locked.pre_suspension_status = ""
        locked.consumed_quota = 0
        locked.period_start = period_start
        locked.period_end = period_end
        update_fields = [
            "status", "scheduled_cancellation_date", "cancellation_reason", "pre_suspension_status",
            "consumed_quota", "period_start", "period_end", "updated_at",
        ]
        locked.billing_customer = billing_customer
        locked.plan = plan_name
        update_fields += ["billing_customer", "plan"]
        if needs_fresh_snapshot:
            locked.monthly_fee = active_policy.monthly_fee
            locked.included_quota = active_policy.included_quota
            locked.overage_unit_price = active_policy.overage_unit_price
            locked.billing_tenant = active_policy.billing_tenant
            locked.subscription_policy_version = active_policy.version
            locked.fixed_fee_product_id = active_policy.fixed_fee_product_id
            locked.overage_product_id = active_policy.overage_product_id
            update_fields += [
                "monthly_fee", "included_quota", "overage_unit_price",
                "billing_tenant", "subscription_policy_version", "fixed_fee_product", "overage_product",
            ]
        locked.save(update_fields=update_fields)

    action = (
        ServiceSubscriptionEvent.Action.TRIAL_CONVERTED
        if is_trial_conversion
        else ServiceSubscriptionEvent.Action.ACTIVATED
    )
    _log_subscription_event(
        locked,
        action=action,
        from_status=previous_status,
        to_status=ServiceSubscription.Status.ACTIVE,
        actor=actor,
        correlation_id=correlation_id,
        details={
            "period_start": period_start.isoformat(),
            "period_end": period_end.isoformat(),
            **({"cleared_scheduled_cancellation_date": cleared_scheduled_cancellation_date.isoformat()}
               if is_trial_conversion and cleared_scheduled_cancellation_date else {}),
            # إعادة تفعيل صفٍّ ملغى تستبدل شروطه التجارية — الشروط السابقة تبقى هنا لا تُمحى.
            **({"previous_terms": previous_terms} if locked_existed and needs_fresh_snapshot else {}),
        },
    )
    return locked


@transaction.atomic
def suspend_service_subscription(
    *, subscription, reason: str, actor=None, correlation_id: str = "",
) -> ServiceSubscription:
    """يعلّق تجربة أو اشتراكاً نشطاً فوراً — يوقف عملاً جديداً ويحفظ الدورة والتاريخ."""
    reason = str(reason or "").strip()
    if not reason:
        raise SubscriptionManagementError("reason_required", "سبب التعليق مطلوب.")
    return deactivate_service_subscription(
        subscription=subscription,
        new_status=ServiceSubscription.Status.SUSPENDED,
        reason=reason,
        actor=actor,
        correlation_id=correlation_id,
    )


@transaction.atomic
def resume_service_subscription(*, subscription, actor=None, correlation_id: str = "") -> ServiceSubscription:
    """يعيد اشتراكاً معلقاً إلى حالته السابقة الصالحة ويستأنف ما علّقه ذلك التعليق — لا يحيي ملغى.

    الاستئناف مقصور على الارتباطات التي سجّلها حدث التعليق الأخير
    (`suspended_engagement_ids`): ما علّقه مديرٌ يدوياً قبل تعليق الاشتراك يبقى معلَّقاً.
    وفشلُ ارتباطٍ بعينه (موظف خرج من الخدمة مثلاً) لا يُسقط الاستئناف — يُسجَّل في الحدث.
    """
    locked = ServiceSubscription.objects.select_for_update().get(pk=getattr(subscription, "pk", subscription))
    if locked.status != ServiceSubscription.Status.SUSPENDED:
        raise SubscriptionManagementConflict("subscription_not_suspended", "الاشتراك ليس معلقاً.")
    target_status = locked.pre_suspension_status or ServiceSubscription.Status.ACTIVE
    locked.status = target_status
    locked.pre_suspension_status = ""
    locked.save(update_fields=["status", "pre_suspension_status", "updated_at"])

    last_suspension = (
        ServiceSubscriptionEvent.objects.filter(
            subscription=locked, action=ServiceSubscriptionEvent.Action.SUSPENDED,
        )
        .order_by("-pk")
        .first()
    )
    to_resume = list((last_suspension.details or {}).get("suspended_engagement_ids", []) if last_suspension else [])
    resumed_engagement_ids, failed_engagements = [], []
    for engagement_id in to_resume:
        try:
            resume_engagement(engagement=engagement_id, actor=actor, correlation_id=correlation_id)
            resumed_engagement_ids.append(engagement_id)
        except PlatformOpsError as exc:
            failed_engagements.append({"engagement": engagement_id, "code": exc.code})

    _log_subscription_event(
        locked,
        action=ServiceSubscriptionEvent.Action.RESUMED,
        from_status=ServiceSubscription.Status.SUSPENDED,
        to_status=target_status,
        actor=actor,
        correlation_id=correlation_id,
        details={
            "resumed_engagement_ids": resumed_engagement_ids,
            "failed_engagements": failed_engagements,
        },
    )
    return locked


@transaction.atomic
def schedule_service_subscription_cancellation(
    *, subscription, reason: str, actor=None, correlation_id: str = "", immediate: bool = False,
) -> ServiceSubscription:
    """يجدول الإلغاء لنهاية الدورة/التجربة افتراضياً، أو يلغي فوراً إن طُلب صراحةً."""
    reason = str(reason or "").strip()
    if not reason:
        raise SubscriptionManagementError("reason_required", "سبب الإلغاء مطلوب.")
    locked = ServiceSubscription.objects.select_for_update().get(pk=getattr(subscription, "pk", subscription))
    if locked.status == ServiceSubscription.Status.CANCELLED:
        raise SubscriptionManagementConflict("subscription_already_cancelled", "الاشتراك ملغى بالفعل.")

    if immediate:
        return deactivate_service_subscription(
            subscription=locked,
            new_status=ServiceSubscription.Status.CANCELLED,
            reason=reason,
            actor=actor,
            correlation_id=correlation_id,
        )

    scheduled_for = _default_scheduled_cancellation_date(locked)
    locked.scheduled_cancellation_date = scheduled_for
    locked.cancellation_reason = reason
    locked.save(update_fields=["scheduled_cancellation_date", "cancellation_reason", "updated_at"])
    _log_subscription_event(
        locked,
        action=ServiceSubscriptionEvent.Action.CANCELLATION_SCHEDULED,
        from_status=locked.status,
        to_status=locked.status,
        reason=reason,
        actor=actor,
        correlation_id=correlation_id,
        details={"scheduled_cancellation_date": scheduled_for.isoformat()},
    )
    return locked


@transaction.atomic
def withdraw_scheduled_service_cancellation(
    *, subscription, actor=None, correlation_id: str = "",
) -> ServiceSubscription:
    """يسحب إلغاءً مجدولاً لم يُطبَّق بعد."""
    locked = ServiceSubscription.objects.select_for_update().get(pk=getattr(subscription, "pk", subscription))
    if not locked.scheduled_cancellation_date:
        raise SubscriptionManagementError("no_scheduled_cancellation", "لا يوجد إلغاء مجدول لسحبه.")
    locked.scheduled_cancellation_date = None
    locked.cancellation_reason = ""
    locked.save(update_fields=["scheduled_cancellation_date", "cancellation_reason", "updated_at"])
    _log_subscription_event(
        locked,
        action=ServiceSubscriptionEvent.Action.CANCELLATION_WITHDRAWN,
        from_status=locked.status,
        to_status=locked.status,
        actor=actor,
        correlation_id=correlation_id,
    )
    return locked


def apply_due_subscription_cancellations(now: datetime.datetime | None = None) -> dict:
    """يطبّق كل إلغاء مجدول حان أجله — idempotent، ولا يُستدعى من مسار dry-run.

    `scheduled_cancellation_date` هو **آخر يوم خدمةٍ يشمله**، فيُطبَّق الإلغاء
    بعد انقضائه فعلاً (`< اليوم` لا `<=`) — وإلا سقطت الخدمة قبل نهاية اليوم
    الذي لا يزال العميل يملك حقاً فيه. يُستدعى هذا **بعد** تمرير الفوترة الشهرية
    لا قبله: تجميدُ الاشتراك أولاً كان يُسقط فاتورة آخر شهرٍ مستحقّ بالكامل رغم
    أن المواصفة §١ تنصّ على بقاء الخدمة حتى نهاية الدورة بلا استرداد جزئي.

    **ولا يُلغى اشتراك نشط قبل فوترة دورته الأخيرة**: الفوترة الناجحة تنقل
    `period_start` إلى الشهر التالي، فإن بقي `period_start <= scheduled_cancellation_date`
    فالدورة التي تضم آخر يوم خدمة لم تُفوتر بعد (تشغيل محصور بـ`--tenant`/`--subscription`،
    أو خطأ إعداد، أو دورة خاطئة) — يُؤجَّل الإلغاء إلى تشغيل لاحق بدل أن يُسقط فاتورتها
    للأبد (`billing_preflight` لا يفوتر إلا `active`). المعلّق والتجربة لا يُفوتران أصلاً.

    كل صف يُقفل ويُعاد فحصه في معاملته، وخطأ النطاق (`PlatformOpsError`) في صف واحد يُسجَّل
    في `failed` ولا يوقف بقية الدفعة.
    """
    moment = now or timezone.now()
    today = timezone.localtime(moment).date() if timezone.is_aware(moment) else moment.date()
    candidates = ServiceSubscription.objects.filter(
        scheduled_cancellation_date__isnull=False,
        scheduled_cancellation_date__lt=today,
    ).exclude(status=ServiceSubscription.Status.CANCELLED)

    applied_ids = []
    awaiting_final_billing_ids = []
    failed = []
    for sub in candidates:
        try:
            with transaction.atomic():
                locked = ServiceSubscription.objects.select_for_update().get(pk=sub.pk)
                if locked.status == ServiceSubscription.Status.CANCELLED:
                    continue
                if not locked.scheduled_cancellation_date or locked.scheduled_cancellation_date >= today:
                    continue
                if (
                    locked.status == ServiceSubscription.Status.ACTIVE
                    and locked.period_start
                    and locked.period_start <= locked.scheduled_cancellation_date
                ):
                    awaiting_final_billing_ids.append(locked.pk)
                    continue
                reason = locked.cancellation_reason or "تطبيق إلغاء مجدول تلقائياً عند نهاية الدورة"
                deactivate_service_subscription(
                    subscription=locked,
                    new_status=ServiceSubscription.Status.CANCELLED,
                    reason=reason,
                    actor=None,
                    correlation_id=f"auto-cancel-{locked.pk}",
                )
                applied_ids.append(locked.pk)
        except PlatformOpsError as exc:
            # خطأ نطاق في صفّ واحد (مثل تعارض حالة) لا يوقف بقية الدفعة ولا يُسقط الأمر بعد فوترةٍ اعتُمدت.
            failed.append({"subscription_id": sub.pk, "code": exc.code})
            logger.warning(
                "platform.subscription_auto_cancel_failed subscription=%s code=%s", sub.pk, exc.code,
            )
    return {
        "applied_count": len(applied_ids),
        "applied_subscription_ids": applied_ids,
        "awaiting_final_billing_subscription_ids": awaiting_final_billing_ids,
        "failed": failed,
    }


@transaction.atomic
def update_subscription_commercial_settings(
    *, subscription, actor=None, correlation_id: str = "", reason: str = "", **changes,
) -> ServiceSubscription:
    """يحدّث شروط اشتراك بعينه (تفاوض خاص) بسبب إلزامي دون تغيير حالته.

    تعديل الأسعار هنا استثناء لهذا الصف لا تعديلٌ للسياسة: `subscription_policy_version`
    يبقى مصدر اللقطة الأصلية، والانحراف عنها وسببه في حدث `settings_updated`.
    الاشتراك الملغى لا تُعدَّل شروطه — إعادة تفعيله تلتقط السياسة السارية.
    """
    subscription_id = getattr(subscription, "pk", subscription)
    locked = ServiceSubscription.objects.select_for_update().get(pk=subscription_id)
    allowed = {"plan", "monthly_fee", "included_quota", "overage_unit_price", "billing_customer"}
    unknown = set(changes) - allowed
    if unknown:
        raise SubscriptionManagementError("unsupported_field", "يوجد حقل تجاري غير مسموح بتعديله.")
    if not changes:
        return locked
    if locked.status == ServiceSubscription.Status.CANCELLED:
        raise SubscriptionManagementConflict(
            "subscription_cancelled", "لا تُعدَّل شروط اشتراك ملغى؛ أعد تفعيله باشتراك مدفوع جديد.",
        )
    if "billing_customer" in changes:
        if changes["billing_customer"] is None and locked.status != ServiceSubscription.Status.TRIAL:
            # اشتراكٌ مدفوع بلا عميل فوترة لا يُفوتَر أبداً — لا يُسمح بتفريغه.
            raise SubscriptionManagementError("billing_customer_required", "عميل الفوترة مطلوب للاشتراك المدفوع.")
        # سياسةُ نطاق الخطة نفسِها لا العامّة — وإلا تحقّقنا بشركةِ فوترةٍ غير التي يبحث فيها المنتقي.
        billing_tenant_id = locked.billing_tenant_id or getattr(
            get_active_subscription_policy(plan=locked.plan), "billing_tenant_id", None,
        )
        validate_billing_customer_for_subscription(
            customer=changes["billing_customer"],
            tenant_id=locked.tenant_id,
            billing_tenant_id=billing_tenant_id,
        )
    if "plan" in changes:
        changes["plan"] = str(changes["plan"] or "").strip()
        if not changes["plan"]:
            raise SubscriptionManagementError("plan", "اسم الباقة مطلوب.")
    if "monthly_fee" in changes:
        changes["monthly_fee"] = _validate_subscription_decimal(changes["monthly_fee"], "monthly_fee")
    if "overage_unit_price" in changes:
        changes["overage_unit_price"] = _validate_subscription_decimal(changes["overage_unit_price"], "overage_unit_price")
    if "included_quota" in changes:
        changes["included_quota"] = _validate_included_quota(changes["included_quota"])
    def audit_value(field, value):
        # JSONField لا يشفّر Decimal؛ نمثل المال نصاً دقيقاً لا float.
        return str(value) if field in {"monthly_fee", "overage_unit_price"} and value is not None else value

    def stored_value(field):
        return getattr(locked, f"{field}_id" if field == "billing_customer" else field)

    def incoming_value(field):
        value = changes[field]
        return getattr(value, "pk", value) if field == "billing_customer" else value

    # حقلٌ أُرسل بقيمته الحالية ليس تعديلاً: لا يدخل الحفظ ولا حدث التدقيق.
    changes = {field: value for field, value in changes.items() if incoming_value(field) != stored_value(field)}
    if not changes:
        return locked
    reason = str(reason or "").strip()
    if not reason:
        raise SubscriptionManagementError("reason_required", "سبب تعديل شروط الاشتراك مطلوب.")

    before = {field: audit_value(field, stored_value(field)) for field in changes}
    for field, value in changes.items():
        setattr(locked, field, value)
    locked.save(update_fields=[*changes.keys(), "updated_at"])
    _log_subscription_event(
        locked,
        action=ServiceSubscriptionEvent.Action.SETTINGS_UPDATED,
        from_status=locked.status,
        to_status=locked.status,
        reason=reason,
        actor=actor,
        correlation_id=correlation_id,
        details={
            "changes": {
                field: {
                    "before": before[field],
                    "after": audit_value(
                        field,
                        getattr(locked, f"{field}_id" if field == "billing_customer" else field),
                    ),
                }
                for field in sorted(changes)
            },
        },
    )
    logger.info(
        "platform.subscription_settings_updated subscription=%s tenant=%s fields=%s actor=%s",
        locked.pk,
        locked.tenant_id,
        ",".join(sorted(changes)),
        getattr(actor, "pk", None),
    )
    return locked
