"""النشاط والإشعارات وآخر ظهور: سجل النشاط العابر وتنبيهات التجاوز والـSLA وحدث التدقيق."""
import datetime

from django.utils import timezone

from hr.models import UserDevice
from tenants.models import Tenant

from ..models import (
    PlatformActivityLog,
    PlatformEmployee,
    PlatformNotification,
    PlatformOperationEvent,
    ServiceSubscription,
    WorkOrder,
)

def log_platform_activity(
    *,
    employee: PlatformEmployee,
    action: str,
    description: str = "",
    tenant: Tenant | None = None,
    entity_type: str = "",
    entity_id: str | int = "",
    details: dict | None = None,
    created_at: datetime.datetime | None = None,
) -> PlatformActivityLog:
    """تسجيل نشاط موظف المنصة عابراً كل الشركات في جدول واحد (القصة رقم ١٣ - م٦).

    - بنية خاصة بوحدة عمليات المنصة وليست توسيعاً لـ ActivityLog؛
      لأن ActivityLog لا يتسع لحدث بلا شركة وفهارسه تبدأ بـ tenant.
    - مفهرس زمنياً للقراءة العابرة للشركات: (employee, -created_at) و(-created_at).
    """
    if details is None:
        details = {}
    return PlatformActivityLog.objects.create(
        employee=employee,
        tenant=tenant,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id else "",
        description=description,
        details=details,
        created_at=created_at or timezone.now(),
    )


def create_platform_notification(
    *,
    recipient,
    notification_type: str,
    title: str,
    message: str = "",
    tenant: Tenant | None = None,
    data: dict | None = None,
) -> PlatformNotification:
    """إنشاء إشعار منصي لموظف أو مدير عمليات المنصة (م٦).

    - الفلترة على الخادم حصراً: المستخدم لا يستقبل إلا إشعاراته.
    - أنواع مغلقة: sla_breach, low_score, quota_exceeded.
    """
    if data is None:
        data = {}
    return PlatformNotification.objects.create(
        recipient=recipient,
        tenant=tenant,
        notification_type=notification_type,
        title=title,
        message=message,
        data=data,
    )


def _platform_operations_managers():
    """مديرو المنصّة — مستقبِلو إشعارات ما يخصّ المنصّةَ كلَّها."""
    from django.contrib.auth import get_user_model

    return get_user_model().objects.filter(is_superuser=True, is_active=True)


def notify_quota_exceeded(*, subscription: ServiceSubscription) -> int:
    """إشعارُ تجاوزِ الباقة لمديري المنصّة — مرّةً عند العبور لا في كلّ عمليّة."""
    created = 0
    for manager in _platform_operations_managers():
        create_platform_notification(
            recipient=manager,
            notification_type=PlatformNotification.NotificationType.QUOTA_EXCEEDED,
            title=f"تجاوزت {subscription.tenant.CompanyName} باقتها",
            message=(
                f"المستهلَك {subscription.consumed_quota} من {subscription.included_quota} "
                "عمليّةً مشمولة."
            ),
            tenant=subscription.tenant,
            data={
                "subscription_id": subscription.pk,
                "consumed_quota": subscription.consumed_quota,
                "included_quota": subscription.included_quota,
            },
        )
        created += 1
    return created


def notify_sla_breach(*, work_order: WorkOrder) -> int:
    """إشعارُ تجاوزِ الأجل — للمسؤول عن الأمر ولمديري المنصّة."""
    recipients = []
    if work_order.assignee_id:
        assignee_user = (
            PlatformEmployee.objects.select_related("user")
            .filter(pk=work_order.assignee_id)
            .first()
        )
        if assignee_user and assignee_user.user:
            recipients.append(assignee_user.user)
    recipients.extend(_platform_operations_managers())

    seen = set()
    created = 0
    for user in recipients:
        if user.pk in seen:
            continue
        seen.add(user.pk)
        create_platform_notification(
            recipient=user,
            notification_type=PlatformNotification.NotificationType.SLA_BREACH,
            title=f"تجاوزَ الأجلَ: {work_order.title}",
            message=(
                f"اعتُمد أمرُ العمل بعد أجله لدى {work_order.tenant.CompanyName}."
            ),
            tenant=work_order.tenant,
            data={"work_order_id": work_order.pk, "deadline_at": work_order.deadline_at.isoformat()
                  if work_order.deadline_at else None},
        )
        created += 1
    return created


def get_employee_last_active(target) -> datetime.datetime | None:
    """قراءة طابع آخر ظهور (last_active_at) للمستخدم من hr.models.UserDevice.

    - لا نبضة جديدة: UserDevice.last_active_at يُكتب أصلاً على كل طلب مصادق بنافذة 5 دقائق.
    - طابع وقت حقيقي وليس مصباحاً أخضر.
    """
    if not target:
        return None
    user = getattr(target, "user", target)
    return (
        UserDevice.objects.filter(user=user)
        .order_by("-last_active_at")
        .values_list("last_active_at", flat=True)
        .first()
    )


def is_recently_active(target, now=None, threshold_minutes: int = 15) -> bool:
    """فحص عتبة النشاط (15 دقيقة).

    يقبل target كـ datetime أو PlatformEmployee أو User.
    إذا كان آخر ظهور خلال 15 دقيقة = نشط مؤخراً.
    أكثر من 15 دقيقة = غير نشط.
    """
    if target is None:
        return False
    if isinstance(target, datetime.datetime):
        last_active_at = target
    elif hasattr(target, "user"):
        last_active_at = get_employee_last_active(target.user)
    elif hasattr(target, "pk"):
        last_active_at = get_employee_last_active(target)
    else:
        last_active_at = target

    if not last_active_at:
        return False
    current_time = now or timezone.now()
    if last_active_at > current_time:
        return True
    return (current_time - last_active_at).total_seconds() <= threshold_minutes * 60


def _log_operation_event(
    tenant,
    *,
    domain: str,
    action: str,
    subject_id: int,
    actor=None,
    correlation_id: str = "",
    reason: str = "",
    details: dict | None = None,
):
    """حدثُ تدقيقٍ واحد غير قابل للمحو لعمليات الإسناد/الصحة/الاكتساب — نمط `_log_subscription_event`."""
    return PlatformOperationEvent.objects.create(
        tenant_id=getattr(tenant, "pk", tenant),
        domain=domain,
        action=action,
        subject_id=subject_id,
        reason=str(reason or "")[:500],
        actor=actor if getattr(actor, "pk", None) else None,
        correlation_id=str(correlation_id or "")[:64],
        details=details or {},
    )
