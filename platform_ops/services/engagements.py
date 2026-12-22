"""ارتباطات موظفي المنصّة والوكلاء: الإسناد والتعليق والاستئناف والإلغاء والإيقاف والنقل."""
import datetime
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from tenants.models import Tenant, UserCompanyMembership

from ..models import (
    MAX_ONBOARDING_DAYS,
    AgentGrantedMembership,
    Engagement,
    PlatformEmployee,
    PlatformOperationEvent,
    ServiceSubscriptionEvent,
    ServiceSubscription,
)
from .foundation import (
    logger,
    PlatformOpsError,
    EngagementError,
    EngagementConflict,
    SubscriptionManagementConflict,
    build_user_identity_snapshot,
)
from .eligibility import (
    _log_subscription_event,
    is_service_subscription_eligible,
)
from .activity import _log_operation_event
from .capacity import (
    _tenant_load_units,
    _would_exceed_capacity,
    employee_capacity_snapshot,
)
from .health_checks import latest_approved_baseline

@transaction.atomic
def record_agent_granted_membership(
    *,
    engagement: Engagement,
    membership: UserCompanyMembership,
    role_after: str,
    role_before: str = "",
) -> AgentGrantedMembership:
    """تسجيل منح أو تغيير دور عضوية بواسطة وكيل منصة مع لقطة هوية ثابتة.

    تُشتق الشركة والموظف الفاعل والمستخدم المتأثر مباشرة من (engagement + membership)
    تحت قفل لمنع أي تناقض بين المعاملات.

    ترتيب القفل: PlatformEmployee -> Engagement — كما يعلنه رأسُ الحزمة.
    ويُقرأ `employee_id` بلا قفلٍ أوّلاً ليُقفَل الموظفُ قبل الارتباط: لو قُفل
    الارتباطُ أوّلاً لصار هذا المسارُ يأخذ (Engagement ثمّ PlatformEmployee)
    بينما يأخذ `assign_platform_employee` عكسَهما — وهو تشابكٌ ABBA تكشفه
    MySQL بإسقاطِ إحدى المعاملتين. والقراءةُ بلا قفلٍ آمنة لأنّ `employee_id`
    لا يتغيّر بعد الإنشاء، والحالاتُ تُتحقَّق بعد اكتمال القفلين.
    """
    pre_eng = (
        Engagement.objects.filter(pk=engagement.pk).values("employee_id").first()
    )
    if not pre_eng:
        raise EngagementError("not_found", "الارتباط غير موجود.")

    # 1. قفل موظف المنصة
    employee = PlatformEmployee.objects.select_for_update().get(pk=pre_eng["employee_id"])
    if employee.status != PlatformEmployee.Status.ACTIVE:
        raise EngagementError("employee_not_active", "موظف المنصة ليس نشطاً.")

    # 2. قفل الارتباط
    locked_eng = Engagement.objects.select_for_update().get(pk=engagement.pk)
    if locked_eng.status != Engagement.Status.ACTIVE:
        raise EngagementError("engagement_not_active", "الارتباط ليس نشطاً.")
    if locked_eng.employee_id != employee.pk:
        raise EngagementError("employee_changed", "تغيّر موظفُ الارتباط أثناء القفل.")

    if membership.tenant_id != locked_eng.tenant_id:
        raise EngagementError("tenant_mismatch", "الشركة لا تطابق شركة الارتباط.")

    target_user = membership.user
    user_id = target_user.pk
    snapshot = build_user_identity_snapshot(target_user)

    return AgentGrantedMembership.objects.create(
        tenant_id=locked_eng.tenant_id,
        acting_employee=employee,
        engagement=locked_eng,
        membership=membership,
        user=target_user,
        target_user_id=user_id,
        identity_snapshot=snapshot,
        role_before=role_before or "",
        role_after=role_after,
    )


def _execute_suspend(locked_eng: Engagement, reason: str = "") -> Engagement:
    """تنفيذ التعليق على ارتباط مقفول مسبقاً دون إعادة طلب الأقفال."""
    locked_eng.status = Engagement.Status.SUSPENDED
    locked_eng.suspended_at = timezone.now()
    locked_eng.suspension_reason = str(reason)[:2000]

    if locked_eng.managed_membership_id:
        target_mem = (
            UserCompanyMembership.objects.select_for_update()
            .filter(pk=locked_eng.managed_membership_id)
            .first()
        )
        if target_mem:
            if locked_eng.created_membership:
                target_mem.delete()
            else:
                if locked_eng.previous_role:
                    target_mem.role = locked_eng.previous_role
                    target_mem.save(update_fields=["role"])
        locked_eng.managed_membership = None

    locked_eng.save(
        update_fields=[
            "status",
            "suspended_at",
            "suspension_reason",
            "managed_membership",
            "updated_at",
        ]
    )
    return locked_eng


def _execute_revoke(
    locked_eng: Engagement, revoked_by=None, reason: str = "", end_reason: str | None = None,
) -> Engagement:
    """تنفيذ الإلغاء على ارتباط مقفول مسبقاً دون إعادة طلب الأقفال.

    `ended_at`/`end_reason` (210-B) طابعُ نهاية الارتباط العامّ — يُكتب في كل مسار
    إلغاءٍ مهما كان مصدره (مباشر، نقل، مغادرة موظف، أو تعليق اشتراك)، بينما
    `revoked_at`/`revocation_reason` يبقيان الحقل التاريخي المحدَّد.
    """
    now = timezone.now()
    locked_eng.status = Engagement.Status.REVOKED
    locked_eng.revoked_at = now
    locked_eng.revoked_by = revoked_by
    locked_eng.revocation_reason = str(reason)[:2000]
    locked_eng.ended_at = now
    locked_eng.end_reason = str(end_reason if end_reason is not None else reason)[:500]

    if locked_eng.managed_membership_id:
        target_mem = (
            UserCompanyMembership.objects.select_for_update()
            .filter(pk=locked_eng.managed_membership_id)
            .first()
        )
        if target_mem:
            if locked_eng.created_membership:
                target_mem.delete()
            else:
                if locked_eng.previous_role:
                    target_mem.role = locked_eng.previous_role
                    target_mem.save(update_fields=["role"])
        locked_eng.managed_membership = None

    locked_eng.save(
        update_fields=[
            "status",
            "revoked_at",
            "revoked_by",
            "revocation_reason",
            "ended_at",
            "end_reason",
            "managed_membership",
            "updated_at",
        ]
    )
    return locked_eng


@transaction.atomic
def assign_platform_employee(
    *,
    employee: PlatformEmployee,
    tenant: Tenant,
    assigned_by=None,
    kind: str = Engagement.Kind.STANDARD,
    capacity_override_reason: str = "",
    correlation_id: str = "",
) -> Engagement:
    """إسناد موظف منصة لشركة زبون.

    القواعد:
    1. ترتيب القفل: Subscription -> PlatformEmployee -> Engagement -> UserCompanyMembership.
    2. الإسناد مسموح فقط لاشتراك خدمة نشط ولموظف منصة نشط.
    3. فرادة الارتباط النشط تُفرض تحت قفل داخل معاملة ذرية.
    4. يوفر دور 'manager' للوكيل: إذا وُجدت عضوية قائمة بدور آخر، يُحفظ دورها السابق
       وتُرقى إلى 'manager'؛ أما إذا لم توجد، تُنشأ عضوية 'manager' جديدة ويسجل created_membership=True.
    5. (210-B) بلا فحصٍ تأسيسي معتمد يُرفض الإسناد العادي — استثناءً لـ`kind=onboarding`
       الموسوم والمؤرَّخ بحدٍّ أقصى `MAX_ONBOARDING_DAYS`. والطاقة المتوقّعة بعد الإسناد
       (حِملُ الموظف الحالي + وحدات حِمل هذه الشركة) تُرفض إن تجاوزت `capacity_target`
       بلا `capacity_override_reason`.
    """
    tenant_obj = tenant if isinstance(tenant, Tenant) else Tenant.objects.get(pk=tenant)
    emp_pk = getattr(employee, "pk", employee)

    # 1. قفل والتحقق من اشتراك الخدمة
    subscription = (
        ServiceSubscription.objects.select_for_update()
        .filter(tenant=tenant_obj)
        .first()
    )
    if not is_service_subscription_eligible(subscription):
        raise EngagementError(
            "subscription_not_active",
            "خدمة المتابعة والإدخال غير نشطة لهذه الشركة.",
        )

    # 2. قفل والتحقق من موظف المنصة
    locked_employee = (
        PlatformEmployee.objects.select_for_update()
        .get(pk=emp_pk)
    )
    if locked_employee.status != PlatformEmployee.Status.ACTIVE:
        raise EngagementError("employee_not_active", "موظف عمليات المنصة غير نشط.")

    # 3. قفل والتحقق من عدم وجود ارتباط نشط مسبق
    existing_active = (
        Engagement.objects.select_for_update()
        .filter(
            employee=locked_employee,
            tenant=tenant_obj,
            status=Engagement.Status.ACTIVE,
        )
        .first()
    )
    if existing_active:
        raise EngagementConflict(
            "already_active",
            "يوجد ارتباط نشط بالفعل لهذا الموظف مع هذه الشركة.",
        )

    kind = kind or Engagement.Kind.STANDARD
    if kind not in Engagement.Kind.values:
        raise EngagementError("invalid_kind", f"نوع الارتباط غير صالح: {kind}")

    onboarding_expires_at = None
    if kind == Engagement.Kind.ONBOARDING:
        onboarding_expires_at = timezone.now() + datetime.timedelta(days=MAX_ONBOARDING_DAYS)
    elif latest_approved_baseline(tenant_obj) is None:
        raise EngagementError(
            "baseline_required",
            "يلزم فحص صحة تأسيسي معتمد قبل الإسناد التشغيلي؛ استخدم إسناد onboarding مؤقتاً بدلاً منه.",
        )

    capacity_override_reason = str(capacity_override_reason or "").strip()
    projected_load = Decimal(employee_capacity_snapshot(locked_employee)["load"]) + Decimal(_tenant_load_units(tenant_obj))
    if _would_exceed_capacity(locked_employee.capacity_target, projected_load) and not capacity_override_reason:
        raise EngagementConflict(
            "capacity_exceeded",
            "إسناد هذه الشركة يتجاوز الطاقة المستهدفة للموظف؛ أضف سبب تجاوز للمتابعة.",
        )

    # 4. قفل والتعامل مع عضوية الشركة
    existing_membership = (
        UserCompanyMembership.objects.select_for_update()
        .filter(user_id=locked_employee.user_id, tenant=tenant_obj)
        .first()
    )

    if existing_membership is None:
        membership = UserCompanyMembership.objects.create(
            user_id=locked_employee.user_id,
            tenant=tenant_obj,
            role="manager",
        )
        created_membership = True
        previous_role = ""
    else:
        membership = existing_membership
        created_membership = False
        previous_role = existing_membership.role
        if existing_membership.role != "manager":
            existing_membership.role = "manager"
            existing_membership.save(update_fields=["role"])

    engagement = Engagement.objects.create(
        employee=locked_employee,
        tenant=tenant_obj,
        status=Engagement.Status.ACTIVE,
        assigned_by=assigned_by,
        kind=kind,
        onboarding_expires_at=onboarding_expires_at,
        capacity_override_reason=capacity_override_reason,
        created_membership=created_membership,
        managed_membership=membership,
        previous_role=previous_role,
    )
    _log_operation_event(
        tenant_obj,
        domain=PlatformOperationEvent.Domain.ENGAGEMENT,
        action=PlatformOperationEvent.Action.ASSIGNED,
        subject_id=engagement.pk,
        actor=assigned_by,
        correlation_id=correlation_id,
        details={"employee_id": locked_employee.pk, "kind": kind},
    )

    return engagement


@transaction.atomic
def suspend_engagement(
    *,
    engagement: Engagement,
    reason: str = "",
    actor=None,
    correlation_id: str = "",
) -> Engagement:
    """تعليق ارتباط موظف المنصة مؤقتاً.

    ترتيب القفل: Subscription -> Engagement -> UserCompanyMembership
    يحذف فقط العضوية التي أنشأها هذا الارتباط (created_membership=True) عبر معرّفها الدقيق.
    إذا كانت العضوية مسبقة، يستعيد دورها السابق ولا يحذفها.
    """
    eng_pk = getattr(engagement, "pk", engagement)

    # 1. قفل الاشتراك
    pre_eng = Engagement.objects.filter(pk=eng_pk).values("tenant_id").first()
    if pre_eng:
        ServiceSubscription.objects.select_for_update().filter(
            tenant_id=pre_eng["tenant_id"]
        ).first()

    # 2. قفل الارتباط
    locked = Engagement.objects.select_for_update().get(pk=eng_pk)
    if locked.status == Engagement.Status.REVOKED:
        raise EngagementConflict("already_revoked", "الارتباط ملغى نهائياً ولا يمكن تعليقه.")
    if locked.status != Engagement.Status.ACTIVE:
        raise EngagementConflict("not_active", "الارتباط ليس نشطاً ليتم تعليقه.")

    result = _execute_suspend(locked, reason=reason)
    _log_operation_event(
        result.tenant_id,
        domain=PlatformOperationEvent.Domain.ENGAGEMENT,
        action=PlatformOperationEvent.Action.SUSPENDED,
        subject_id=result.pk,
        actor=actor,
        correlation_id=correlation_id,
        reason=reason,
    )
    return result


@transaction.atomic
def resume_engagement(
    *,
    engagement: Engagement,
    actor=None,
    correlation_id: str = "",
) -> Engagement:
    """استئناف ارتباط معلق.

    ترتيب القفل: Subscription -> PlatformEmployee -> Engagement -> UserCompanyMembership
    يعيد حساب created_membership: يكون True فقط إذا أنشأ الاستئناف صفاً جديداً؛
    ويكون False إذا وجد صفاً قائماً للزبون ويرقيه لـ manager مع حفظ دوره السابق.
    """
    eng_pk = getattr(engagement, "pk", engagement)

    pre_eng = (
        Engagement.objects.filter(pk=eng_pk)
        .values("tenant_id", "employee_id")
        .first()
    )
    if not pre_eng:
        raise EngagementError("not_found", "الارتباط غير موجود.")

    # 1. قفل اشتراك الخدمة
    subscription = (
        ServiceSubscription.objects.select_for_update()
        .filter(tenant_id=pre_eng["tenant_id"])
        .first()
    )
    if not is_service_subscription_eligible(subscription):
        raise EngagementError(
            "subscription_not_active",
            "خدمة المتابعة والإدخال غير نشطة لهذه الشركة.",
        )

    # 2. قفل موظف المنصة
    locked_employee = (
        PlatformEmployee.objects.select_for_update()
        .get(pk=pre_eng["employee_id"])
    )
    if locked_employee.status != PlatformEmployee.Status.ACTIVE:
        raise EngagementError("employee_not_active", "موظف عمليات المنصة غير نشط.")

    # 3. قفل الارتباط
    locked = Engagement.objects.select_for_update().get(pk=eng_pk)
    if locked.status == Engagement.Status.REVOKED:
        raise EngagementConflict("already_revoked", "الارتباط ملغى نهائياً ولا يمكن استئنافه.")
    if locked.status != Engagement.Status.SUSPENDED:
        raise EngagementConflict("not_suspended", "الارتباط ليس معلقاً ليتم استئنافه.")

    # 4. التأكد من عدم وجود ارتباط نشط آخر لنفس (الموظف، الشركة)
    existing_active = (
        Engagement.objects.select_for_update()
        .filter(
            employee_id=locked.employee_id,
            tenant_id=locked.tenant_id,
            status=Engagement.Status.ACTIVE,
        )
        .exclude(pk=locked.pk)
        .first()
    )
    if existing_active:
        raise EngagementConflict(
            "already_active",
            "يوجد ارتباط نشط بالفعل لهذا الموظف مع هذه الشركة.",
        )

    # 5. قفل والتعامل مع العضوية
    current_membership = (
        UserCompanyMembership.objects.select_for_update()
        .filter(user_id=locked_employee.user_id, tenant_id=locked.tenant_id)
        .first()
    )

    if current_membership is None:
        new_membership = UserCompanyMembership.objects.create(
            user_id=locked_employee.user_id,
            tenant_id=locked.tenant_id,
            role="manager",
        )
        locked.created_membership = True
        locked.previous_role = ""
        locked.managed_membership = new_membership
    else:
        locked.created_membership = False
        locked.previous_role = current_membership.role
        if current_membership.role != "manager":
            current_membership.role = "manager"
            current_membership.save(update_fields=["role"])
        locked.managed_membership = current_membership

    locked.status = Engagement.Status.ACTIVE
    locked.suspended_at = None
    locked.save(
        update_fields=[
            "status",
            "suspended_at",
            "created_membership",
            "previous_role",
            "managed_membership",
            "updated_at",
        ]
    )
    _log_operation_event(
        locked.tenant_id,
        domain=PlatformOperationEvent.Domain.ENGAGEMENT,
        action=PlatformOperationEvent.Action.RESUMED,
        subject_id=locked.pk,
        actor=actor,
        correlation_id=correlation_id,
    )

    return locked


@transaction.atomic
def revoke_engagement(
    *,
    engagement: Engagement,
    revoked_by=None,
    reason: str = "",
    correlation_id: str = "",
) -> Engagement:
    """إلغاء ارتباط موظف المنصة نهائياً.

    ترتيب القفل: Subscription -> Engagement -> UserCompanyMembership
    يحذف فقط العضوية الدقيقة المدارة التي أنشأها الارتباط، ويستعيد الدور السابق للعضوية المسبقة دون حذفها.
    """
    eng_pk = getattr(engagement, "pk", engagement)

    # 1. قفل الاشتراك
    pre_eng = Engagement.objects.filter(pk=eng_pk).values("tenant_id").first()
    if pre_eng:
        ServiceSubscription.objects.select_for_update().filter(
            tenant_id=pre_eng["tenant_id"]
        ).first()

    # 2. قفل الارتباط
    locked = Engagement.objects.select_for_update().get(pk=eng_pk)
    if locked.status == Engagement.Status.REVOKED:
        raise EngagementConflict("already_revoked", "الارتباط ملغى سابقاً.")

    result = _execute_revoke(locked, revoked_by=revoked_by, reason=reason)
    _log_operation_event(
        result.tenant_id,
        domain=PlatformOperationEvent.Domain.ENGAGEMENT,
        action=PlatformOperationEvent.Action.REVOKED,
        subject_id=result.pk,
        actor=revoked_by,
        correlation_id=correlation_id,
        reason=reason,
    )
    return result


@transaction.atomic
def deactivate_service_subscription(
    *,
    subscription,
    new_status: str = ServiceSubscription.Status.SUSPENDED,
    reason: str = "تعليق/إلغاء اشتراك الخدمة",
    actor=None,
    correlation_id: str = "",
) -> ServiceSubscription:
    """إيقاف أو تعليق اشتراك خدمة المتابعة مع تعليق ارتباطاتها النشطة دون حذفها.

    ترتيب القفل: Subscription -> Engagements -> Memberships
    يستدعي _execute_suspend مباشرة على الارتباطات المقفولة لتجنب إعادة طلب الأقفال.
    المسار المنخفض المشترك بين تعليق مباشر وإلغاء فوري (مجدولاً كان أو مباشراً)؛
    الجدولة لنهاية الدورة تمر بـ`schedule_service_subscription_cancellation` لا هنا.
    """
    sub_obj = subscription
    if isinstance(subscription, Tenant):
        sub_obj = getattr(subscription, "service_subscription", None)
    elif hasattr(subscription, "pk") and not isinstance(subscription, ServiceSubscription):
        sub_obj = ServiceSubscription.objects.filter(tenant=subscription).first()

    if not sub_obj:
        raise EngagementError("no_subscription", "لا يوجد اشتراك خدمة لهذه الشركة.")

    if new_status not in (
        ServiceSubscription.Status.SUSPENDED,
        ServiceSubscription.Status.CANCELLED,
    ):
        raise ValueError(f"الحالة المستهدفة يجب أن تكون معلق أو ملغى: {new_status}")

    locked_sub = (
        ServiceSubscription.objects.select_for_update()
        .get(pk=sub_obj.pk)
    )
    previous_status = locked_sub.status
    if new_status == ServiceSubscription.Status.CANCELLED and previous_status == ServiceSubscription.Status.CANCELLED:
        raise SubscriptionManagementConflict("subscription_already_cancelled", "الاشتراك ملغى بالفعل.")
    if new_status == ServiceSubscription.Status.SUSPENDED and previous_status not in (
        ServiceSubscription.Status.TRIAL, ServiceSubscription.Status.ACTIVE,
    ):
        raise SubscriptionManagementConflict("subscription_not_suspendable", "لا يمكن تعليق اشتراك بهذه الحالة.")

    update_fields = ["status", "updated_at"]
    if new_status == ServiceSubscription.Status.SUSPENDED:
        locked_sub.pre_suspension_status = previous_status
        update_fields.append("pre_suspension_status")
    if new_status == ServiceSubscription.Status.CANCELLED:
        locked_sub.scheduled_cancellation_date = None
        locked_sub.cancellation_reason = reason
        update_fields.extend(["scheduled_cancellation_date", "cancellation_reason"])
    locked_sub.status = new_status
    locked_sub.save(update_fields=update_fields)

    # قفل وتعليق كافة الارتباطات النشطة لهذه الشركة
    active_engagements = (
        Engagement.objects.select_for_update()
        .filter(tenant_id=locked_sub.tenant_id, status=Engagement.Status.ACTIVE)
        .order_by("pk")
    )
    # المعرّفات تُحفظ في الحدث كي يستأنف `resume_service_subscription` ما علّقه التعليق
    # وحده — لا كلَّ ارتباطٍ معلَّق، فالمعلَّق يدوياً قبله يبقى معلَّقاً.
    suspended_engagement_ids = []
    for eng in active_engagements:
        _execute_suspend(eng, reason=reason)
        suspended_engagement_ids.append(eng.pk)
        # التعليقُ عبر الاشتراك يكتب حدثَ الارتباط نفسه الذي يكتبه `suspend_engagement`:
        # سجلُّ 210-B الموحّد لا يعرف مَن علّق الارتباط إن سكت هذا المسار.
        _log_operation_event(
            locked_sub.tenant_id,
            domain=PlatformOperationEvent.Domain.ENGAGEMENT,
            action=PlatformOperationEvent.Action.SUSPENDED,
            subject_id=eng.pk,
            actor=actor,
            correlation_id=correlation_id,
            reason=reason,
            details={"source": "subscription_deactivation", "subscription_id": locked_sub.pk},
        )

    _log_subscription_event(
        locked_sub,
        action=(
            ServiceSubscriptionEvent.Action.SUSPENDED
            if new_status == ServiceSubscription.Status.SUSPENDED
            else ServiceSubscriptionEvent.Action.CANCELLED
        ),
        from_status=previous_status,
        to_status=new_status,
        reason=reason,
        actor=actor,
        correlation_id=correlation_id,
        details={"suspended_engagement_ids": suspended_engagement_ids},
    )
    logger.info(
        "platform.subscription_status_changed subscription=%s tenant=%s from_status=%s to_status=%s actor=%s",
        locked_sub.pk,
        locked_sub.tenant_id,
        previous_status,
        new_status,
        getattr(actor, "pk", None),
    )

    return locked_sub


@transaction.atomic
def offboard_platform_employee(
    *,
    employee: PlatformEmployee,
    actor=None,
    reason: str = "إنهاء خدمة موظف المنصة (مغادرة)",
    correlation_id: str = "",
) -> PlatformEmployee:
    """إنهاء خدمة موظف المنصة (مغادرة) بعملية واحدة idempotent.

    ترتيب القفل: PlatformEmployee -> Engagements -> Memberships
    يتجنب إعادة كتابة status/updated_at إذا كان الموظف خارج الخدمة بالفعل،
    مع تنظيف وإلغاء أي ارتباطات غير ملغاة بشكل متسق عبر _execute_revoke.
    """
    emp_pk = getattr(employee, "pk", employee)
    locked_employee = (
        PlatformEmployee.objects.select_for_update()
        .get(pk=emp_pk)
    )

    # 1. تعيين حالة الموظف كخارج الخدمة فقط إذا لم تكن كذلك
    if locked_employee.status != PlatformEmployee.Status.OFFBOARDED:
        locked_employee.status = PlatformEmployee.Status.OFFBOARDED
        locked_employee.save(update_fields=["status", "updated_at"])

    # 2. قفل وإلغاء كافة الارتباطات غير الملغاة
    engagements = (
        Engagement.objects.select_for_update()
        .filter(employee_id=locked_employee.pk)
        .exclude(status=Engagement.Status.REVOKED)
        .order_by("pk")
    )
    for eng in engagements:
        _execute_revoke(
            eng,
            revoked_by=actor,
            reason=reason,
        )
        # كالتعليق عبر الاشتراك: الإلغاءُ عبر المغادرة يكتب حدثَ `revoke_engagement` نفسه،
        # وإلا اختفت شركاتٌ من خدمة موظفٍ بلا أثرٍ في السجل الموحّد.
        _log_operation_event(
            eng.tenant_id,
            domain=PlatformOperationEvent.Domain.ENGAGEMENT,
            action=PlatformOperationEvent.Action.REVOKED,
            subject_id=eng.pk,
            actor=actor,
            correlation_id=correlation_id,
            reason=reason,
            details={"source": "employee_offboarding", "employee_id": locked_employee.pk},
        )

    return locked_employee


def promote_user_to_platform_employee(
    *,
    user,
    specialty: str = "",
    job_title: str = "",
) -> tuple[PlatformEmployee, bool]:
    """جعلُ مستخدمٍ قائمٍ موظّفَ منصّة — **البابُ الثاني** (212-Q4).

    كان الطريقُ الوحيدُ إلى صفِّ `PlatformEmployee` هو `accept_job_invitation`:
    إعلانُ وظيفةٍ ← متقدّمٌ ← دعوةٌ ← قبولٌ يُنشئ الحسابَ والصفَّ معاً. فمن كان
    له حسابٌ على المنصّة أصلاً — شريكٌ أو مؤسِّسٌ أو موظّفٌ قديمٌ عاد — لا سبيلَ
    إلى ضمّه إلّا باختلاق إعلانٍ وهميٍّ ودعوةٍ لنفسه، أو بكتابةِ صفٍّ من الـshell.

    ونظيرُها القائمُ في المستودع `create_platform_recruiter`: ترفع دورَ التوظيف
    على مستخدمٍ مسجَّلٍ ولا تُنشئ حساباً. هذه أختُها للدور الأثقل.

    **ولا تُنشئ حساباً**: إنشاءُ الحسابات بابُه الدعوة، وله كلمةُ مرورٍ يختارها
    صاحبُها ويُتحقّق منها. أمّا هنا فالمستخدمُ موجودٌ ويدخل بما يعرفه.

    **والتخصّصُ مفتاحُ سياسةٍ لا زينة**: يُطابَق بـ`PolicyProfile.specialty` في
    احتساب الأداء، ودرجةُ الأداء مالٌ في المحفظة. فيُقصّ إلى مئة محرفٍ كما في
    باب الدعوة (العمودُ مئة، والقصُّ على SQLite صامتٌ وعلى MySQL خطأ).

    وعودةُ من غادر **إحياءٌ لا صفٌّ ثانٍ**: العلاقةُ `OneToOne`، فصفٌّ ثانٍ
    مستحيلٌ أصلاً، وإنشاءٌ أعمى كان يسقط بتصادم الفرادة. والإحياءُ يُبقي تاريخَه
    كلَّه — مهامَّه وملاحظاته ومحفظته — وهو المقصود: هذا الشخصُ نفسُه لا شخصٌ
    جديدٌ يحمل اسمَه.

    تُعيد `(employee, created)` — و`created=False` تعني إحياءَ صفٍّ قائم.
    """
    if not getattr(user, "is_active", True):
        raise PlatformOpsError(
            "inactive_user",
            "الحسابُ معطَّلٌ؛ فعِّله قبل ضمّه إلى فريق المنصّة.",
            status_code=400,
        )

    clean_specialty = (specialty or "").strip()[:100]
    clean_job_title = (job_title or "").strip()[:100]

    with transaction.atomic():
        existing = (
            PlatformEmployee.objects.select_for_update()
            .filter(user=user)
            .first()
        )
        if existing is not None:
            if existing.status == PlatformEmployee.Status.ACTIVE:
                raise PlatformOpsError(
                    "already_platform_employee",
                    "هذا المستخدمُ موظّفُ منصّةٍ نشطٌ بالفعل.",
                    status_code=409,
                )
            # الحقولُ لا تُمحى بفراغ: إحياءٌ بلا تخصّصٍ جديدٍ يُبقي تخصّصَه القديم
            # ومعه سياسةُ تقييمه، بدل أن يعود بسياسةٍ افتراضيّةٍ بلا أن يلاحظ أحد.
            fields = ["status", "updated_at"]
            existing.status = PlatformEmployee.Status.ACTIVE
            if clean_specialty:
                existing.specialty = clean_specialty
                fields.append("specialty")
            if clean_job_title:
                existing.job_title = clean_job_title
                fields.append("job_title")
            existing.save(update_fields=fields)
            return existing, False

        employee = PlatformEmployee.objects.create(
            user=user,
            specialty=clean_specialty,
            job_title=clean_job_title,
            status=PlatformEmployee.Status.ACTIVE,
        )
        return employee, True


@transaction.atomic
def transfer_engagement(
    *,
    engagement,
    to_employee,
    reason: str,
    actor=None,
    correlation_id: str = "",
    capacity_override_reason: str = "",
) -> Engagement:
    """ينقل شركة من ارتباطٍ قائم إلى موظفٍ آخر بمعاملة واحدة — يُغلق القديم عبر مسار
    الإلغاء الرسمي (قواعد العضوية نفسها) وينشئ جديداً بـ`predecessor`. لا يمسّ الاكتساب.

    ترتيب القفل: Subscription -> PlatformEmployee -> Engagement -> UserCompanyMembership
    (نفس ترتيب `assign_platform_employee`).
    """
    reason = str(reason or "").strip()
    if not reason:
        raise EngagementError("reason_required", "سبب النقل مطلوب.")

    eng_pk = getattr(engagement, "pk", engagement)
    pre_eng = Engagement.objects.filter(pk=eng_pk).values("tenant_id", "kind").first()
    if not pre_eng:
        raise EngagementError("not_found", "الارتباط غير موجود.")

    subscription = ServiceSubscription.objects.select_for_update().filter(tenant_id=pre_eng["tenant_id"]).first()
    if not is_service_subscription_eligible(subscription):
        raise EngagementError("subscription_not_active", "خدمة المتابعة والإدخال غير نشطة لهذه الشركة.")

    emp_pk = getattr(to_employee, "pk", to_employee)
    locked_employee = PlatformEmployee.objects.select_for_update().get(pk=emp_pk)
    if locked_employee.status != PlatformEmployee.Status.ACTIVE:
        raise EngagementError("employee_not_active", "موظف عمليات المنصة غير نشط.")

    locked_old = Engagement.objects.select_for_update().get(pk=eng_pk)
    if locked_old.status == Engagement.Status.REVOKED:
        raise EngagementConflict("already_revoked", "الارتباط ملغى نهائياً ولا يمكن نقله.")
    # المعلَّقُ لا يُنقل: النقلُ كان يُخرج ارتباطاً نشطاً من معلَّقٍ بصمت، فيعود
    # الموظفُ الجديد يخدم شركةً عُلّقت خدمتُها عمداً.
    if locked_old.status != Engagement.Status.ACTIVE:
        raise EngagementConflict("not_active", "الارتباط معلَّق؛ استأنفه أو ألغه بدل نقله.")
    if locked_old.employee_id == locked_employee.pk:
        raise EngagementError("same_employee", "الموظف المستهدف هو نفسه الحالي.")

    tenant_obj = Tenant.objects.get(pk=pre_eng["tenant_id"])
    capacity_override_reason = str(capacity_override_reason or "").strip()
    projected_load = Decimal(employee_capacity_snapshot(locked_employee)["load"]) + Decimal(_tenant_load_units(tenant_obj))
    if _would_exceed_capacity(locked_employee.capacity_target, projected_load) and not capacity_override_reason:
        raise EngagementConflict(
            "capacity_exceeded",
            "نقل هذه الشركة يتجاوز الطاقة المستهدفة للموظف الجديد؛ أضف سبب تجاوز للمتابعة.",
        )

    _execute_revoke(locked_old, revoked_by=actor, reason=reason, end_reason=f"نُقل: {reason}")

    existing_membership = (
        UserCompanyMembership.objects.select_for_update()
        .filter(user_id=locked_employee.user_id, tenant=tenant_obj)
        .first()
    )
    if existing_membership is None:
        membership = UserCompanyMembership.objects.create(user_id=locked_employee.user_id, tenant=tenant_obj, role="manager")
        created_membership, previous_role = True, ""
    else:
        membership = existing_membership
        created_membership = False
        previous_role = existing_membership.role
        if existing_membership.role != "manager":
            existing_membership.role = "manager"
            existing_membership.save(update_fields=["role"])

    # مهلةُ التهيئة لا تُستأنف بالنقل — النقلُ تغييرُ موظفٍ لا استثناءٌ جديدٌ من شرط
    # الأساس المعتمد؛ استئنافُها كان يجعل «لا إسناد بلا أساس» قابلاً للتجاوز بلا نهاية.
    onboarding_expires_at = (
        locked_old.onboarding_expires_at if pre_eng["kind"] == Engagement.Kind.ONBOARDING else None
    )
    new_engagement = Engagement.objects.create(
        employee=locked_employee,
        tenant=tenant_obj,
        status=Engagement.Status.ACTIVE,
        assigned_by=actor,
        kind=pre_eng["kind"],
        onboarding_expires_at=onboarding_expires_at,
        created_membership=created_membership,
        managed_membership=membership,
        previous_role=previous_role,
        predecessor_id=locked_old.pk,
        capacity_override_reason=capacity_override_reason,
    )
    _log_operation_event(
        tenant_obj,
        domain=PlatformOperationEvent.Domain.ENGAGEMENT,
        action=PlatformOperationEvent.Action.TRANSFERRED,
        subject_id=new_engagement.pk,
        actor=actor,
        correlation_id=correlation_id,
        reason=reason,
        details={
            "from_engagement_id": locked_old.pk,
            "from_employee_id": locked_old.employee_id,
            "to_employee_id": locked_employee.pk,
        },
    )
    return new_engagement
