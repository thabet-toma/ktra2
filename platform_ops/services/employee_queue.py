"""طابور الموظف: شركات ارتباطاته النشطة وأوامر العمل في انتظاره."""
import datetime

from ..models import (
    CompanyHealthCheck,
    CompanyHealthCheckItem,
    Engagement,
    ServiceSubscription,
    WorkOrder,
)
from .eligibility import eligible_service_tenant_ids
from .work_orders import WORK_ORDER_PRIORITY_RANK

def list_employee_engaged_companies(user) -> list[dict]:
    """شركاتُ ارتباطات الموظّف النشطة، ولكلٍّ حصّتُها وبنودُ الصحّة المُسنَدةُ إليه.

    القصّتان ٣٩ و٤٠: «أريد رؤية بنود صحة الشركة **المطلوب مني** علاجها» و«أريد رؤية
    وحدات الشركة المستخدمة والمتبقية **لكي لا أعد العميل بخدمة تتجاوز خطته**».

    **الشركاتُ تُشتقّ من الارتباطات لا من الطلب** — كسائر مسارات الوحدة: لا يقبل
    المسارُ معرّفَ شركةٍ، فلا يُفتح البابُ الذي أُغلق. والبنودُ تُضيَّق على
    `owner=user` وعلى الحالتين اللتين تطلبان عملاً (`follow_up`/`risk`): بندٌ سليمٌ
    أو لا ينطبق ليس «مطلوباً منه علاجُه»، وبندُ زميلٍ ليس شغلَه.

    ومصدرُ البنود **أحدثُ فحصٍ معتمد** لكلّ شركة: المسودّةُ قد تُعدَّل أو تُلغى،
    فعرضُها يُحمّل الموظّفَ عملاً لم يُعتمد بعد.
    """
    eligible = list(eligible_service_tenant_ids())
    engagements = (
        Engagement.objects.filter(
            employee__user=user, status=Engagement.Status.ACTIVE, tenant_id__in=eligible,
        )
        .select_related("tenant")
        .order_by("tenant__CompanyName")
    )
    tenant_ids = [e.tenant_id for e in engagements]
    if not tenant_ids:
        return []

    subs = {
        sub.tenant_id: sub
        for sub in ServiceSubscription.objects.filter(tenant_id__in=tenant_ids)
    }

    # أحدثُ فحصٍ معتمدٍ لكلّ شركة — صفٌّ واحدٌ لكلّ شركةٍ لا كلُّ تاريخها.
    latest_check_id: dict[int, int] = {}
    for row in (
        CompanyHealthCheck.objects.filter(
            tenant_id__in=tenant_ids, status=CompanyHealthCheck.Status.APPROVED,
        )
        .order_by("tenant_id", "-approved_at", "-pk")
        .values_list("tenant_id", "pk", named=False)
    ):
        latest_check_id.setdefault(row[0], row[1])

    items_by_tenant: dict[int, list[dict]] = {}
    if latest_check_id:
        actionable = [
            CompanyHealthCheckItem.ItemStatus.FOLLOW_UP,
            CompanyHealthCheckItem.ItemStatus.RISK,
        ]
        for item in (
            CompanyHealthCheckItem.objects.filter(
                health_check_id__in=list(latest_check_id.values()),
                owner=user,
                status__in=actionable,
            )
            .select_related("health_check")
            .order_by("due_date", "pk")
        ):
            items_by_tenant.setdefault(item.health_check.tenant_id, []).append({
                "id": item.pk,
                "code": item.code,
                "status": item.status,
                "status_display": item.get_status_display(),
                "mandatory": item.mandatory,
                "action": item.action,
                "evidence_note": item.evidence_note,
                "due_date": item.due_date,
                "work_order_id": item.work_order_id,
            })

    rows = []
    for engagement in engagements:
        sub = subs.get(engagement.tenant_id)
        included = int(getattr(sub, "included_quota", 0) or 0)
        consumed = int(getattr(sub, "consumed_quota", 0) or 0)
        rows.append({
            "tenant_id": engagement.tenant_id,
            "company_name": engagement.tenant.CompanyName,
            "subscription_status": getattr(sub, "status", "") or "",
            "included_quota": included,
            "consumed_quota": consumed,
            # **لا سالب**: التجاوزُ يُقرأ من `over_quota` لا من رصيدٍ بالسالب، وإلا
            # قرأ الموظّفُ «-٧ متبقّية» وهي ليست كميّةً متبقّيةً بل زيادةً مستهلَكة.
            "remaining_quota": max(included - consumed, 0),
            "over_quota": max(consumed - included, 0),
            "health_items": items_by_tenant.get(engagement.tenant_id, []),
        })
    return rows


def list_employee_work_order_queue(user):
    """طابورٌ موحَّدٌ للموظف عبر شركاته، مرتَّبٌ بالأولوية ثم الأجل (القصة ٣٤).

    الشركاتُ تُشتقّ من ارتباطاته النشطة والمؤهَّلة للخدمة وحدها — لا معامل شركةٍ
    من الطلب. الأوامرُ المغلقة أو الملغاة لا تدخل الطابور.
    """
    engaged_tenant_ids = Engagement.objects.filter(
        employee__user=user, status=Engagement.Status.ACTIVE, tenant_id__in=eligible_service_tenant_ids(),
    ).values_list("tenant_id", flat=True)
    qs = (
        WorkOrder.objects.select_related("tenant", "assignee__user")
        .filter(assignee__user=user, tenant_id__in=engaged_tenant_ids)
        .exclude(status__in=[WorkOrder.Status.CLOSED, WorkOrder.Status.CANCELLED])
    )
    rows = list(qs)
    rows.sort(
        key=lambda wo: (
            -WORK_ORDER_PRIORITY_RANK.get(wo.priority, 0),
            wo.deadline_at or datetime.datetime.max.replace(tzinfo=datetime.timezone.utc),
        )
    )
    return rows
