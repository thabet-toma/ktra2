"""أهلية اشتراك الخدمة وحدث تدقيق انتقالاته: المؤهَّل والنشط والتجربة."""
import datetime

from django.db.models import Q
from django.utils import timezone

from ..models import (
    ServiceSubscriptionEvent,
    ServiceSubscription,
)

def _log_subscription_event(
    subscription: ServiceSubscription,
    *,
    action: str,
    from_status: str = "",
    to_status: str = "",
    reason: str = "",
    actor=None,
    correlation_id: str = "",
    details: dict | None = None,
):
    """يكتب حدث تدقيق واحد داخل معاملة الانتقال الحالية — لا مسار تعديل أو حذف له لاحقاً."""
    return ServiceSubscriptionEvent.objects.create(
        subscription=subscription,
        action=action,
        from_status=from_status or "",
        to_status=to_status or "",
        reason=str(reason or "")[:500],
        actor=actor if getattr(actor, "pk", None) else None,
        correlation_id=str(correlation_id or "")[:64],
        details=details or {},
    )


def is_service_subscription_eligible(subscription, at: datetime.datetime | None = None) -> bool:
    """محور الأهلية الوحيد: نشط دوماً مؤهَّل، وتجربة لم تنتهِ بعد مؤهَّلة أيضاً."""
    if not subscription:
        return False
    if subscription.status == ServiceSubscription.Status.ACTIVE:
        return True
    if subscription.status == ServiceSubscription.Status.TRIAL:
        moment = at or timezone.now()
        return bool(subscription.trial_ends_at and moment < subscription.trial_ends_at)
    return False


def eligible_service_tenant_ids(at: datetime.datetime | None = None):
    """معرّفات الشركات المؤهلة للخدمة باستعلام SQL واحد."""
    moment = at or timezone.now()
    return ServiceSubscription.objects.filter(
        Q(status=ServiceSubscription.Status.ACTIVE)
        | Q(status=ServiceSubscription.Status.TRIAL, trial_ends_at__gt=moment)
    ).values_list("tenant_id", flat=True)


def is_service_active(tenant, at: datetime.datetime | None = None) -> bool:
    """هل خدمة المتابعة والإدخال نشطة (فعلياً نشطة أو داخل نافذة تجربة) لهذه الشركة؟

    تفعيل الخدمة هو البوابة الوحيدة لإسناد موظف منصة للشركة، ولدخولها أوامر
    العمل والصحة والاستخدام والتقييم ومركز القيادة.
    """
    if tenant is None:
        return False
    tenant_id = getattr(tenant, "pk", tenant)
    subscription = ServiceSubscription.objects.filter(tenant_id=tenant_id).first()
    return is_service_subscription_eligible(subscription, at=at)


def is_service_trial(subscription, at: datetime.datetime | None = None) -> bool:
    """هل الاشتراك في حالة تجربة لم تنتهِ بعد؟"""
    return bool(subscription and subscription.status == ServiceSubscription.Status.TRIAL and is_service_subscription_eligible(subscription, at))
