"""التنبيهات الداخلية: مستلِمو التأخير وتوليد تنبيهات الالتزامات والمهامّ."""
from django.db.models import Q

from accounting_office import deadlines, settings_registry
from accounting_office.models import (
    OBLIGATION_STATUS_PENDING,
    OFFICE_ALERT_KIND_OBLIGATION_LATE,
    OFFICE_ALERT_KIND_TASK_LATE_INTERNAL,
    Obligation,
    OfficeAlert,
)
from core.access import (
    MANAGER_ROLE,
)
from tenants.models import UserCompanyMembership

from .office_settings import resolve_setting

# ── التنبيهات الداخلية (#276) ───────────────────────────────────────────────
#
# **التنبيهُ يُولَّد داخل «حدّث المكتب» لا بساعة**: `ensure_office_refreshed` تعمل
# مرّةً في اليوم، فالمستحقُّ الجديد يأخذ تنبيهَه مرّةً، والمرجعُ الذي نُبِّه عليه
# سابقاً لا يتكرّر — الفرادةُ في القاعدة تحرس ذلك ولو نُودِي التوليد مرّتين.

#: إعدادا المستلِمين — مستوى المكتب وحده، ويُقرآن مرّةً لكل توليد.
LATE_INTERNAL_ALERT_KEY = "late_internal_alert_to"
LATE_OFFICIAL_ALERT_KEY = "late_official_alert_to"


def _office_owner_ids(tenant) -> set[int]:
    """أعضاءُ المكتب النشطون بدور «صاحب المكتب» — التعريفُ القائم نفسه."""
    return set(
        UserCompanyMembership.objects
        .filter(tenant=tenant, role=MANAGER_ROLE, user__is_active=True)
        .values_list("user_id", flat=True),
    )


def _alert_recipient_ids(choice, *, assignee_id, owners) -> set[int]:
    """مستلِمو تنبيهٍ واحد من قيمة الإعداد — **مجموعةٌ فلا تكرار**.

    «المسؤول» = `effective_assignee`، وإن غاب (زبونٌ بلا مسؤول) ذهب لصاحب المكتب
    بدلاً منه: تنبيهٌ لا يبلغ أحداً أسوأ من تنبيهٍ يبلغ رئيسَ المكتب. ومستلِمٌ هو
    المسؤولُ وصاحبُ المكتب معاً يأخذ تنبيهاً واحداً.
    """
    owner_ids = set(owners)
    responsible = {assignee_id} if assignee_id else set(owner_ids)
    if choice == settings_registry.ALERT_TO_OWNER:
        return owner_ids
    if choice == settings_registry.ALERT_TO_ASSIGNEE_OWNER:
        return responsible | owner_ids
    return responsible


def _new_alert_rows(
    *, tenant, kind, ref_key, recipients, message, day,
    client, task, obligation, existing,
) -> list[OfficeAlert]:
    """صفوفُ التنبيه غير الموجودة — والمفاتيحُ القائمة تُمرَّر مجموعةً واحدةً.

    `existing` مجموعةُ `(recipient_id, kind, ref_key)` المقروءة باستعلامٍ واحد
    لمراجع المرشّحين وحدها (`ref_key__in`) لا لتنبيهات المكتب كلّها، ويُضاف إليها
    المرشّحُ فور قبوله فلا يُكرَّر داخل النداء نفسه.
    """
    rows = []
    for recipient_id in sorted(recipients):
        key = (recipient_id, kind, ref_key)
        if key in existing:
            continue
        existing.add(key)
        rows.append(OfficeAlert(
            tenant=tenant,
            recipient_id=recipient_id,
            kind=kind,
            ref_key=ref_key,
            client=client,
            task=task,
            obligation=obligation,
            message=message,
            day=day,
        ))
    return rows


def _generate_late_alerts(tenant, *, day) -> int:
    """يولّد تنبيهات التأخير ليومٍ صريح ويُرجع **ما أنشأه هذا النداء**.

    - كلُّ التزامٍ `pending` و`due_date < day` ⇒ «التزام تجاوز موعده الرسمي ولم
      يُقدَّم» لمستلِمي `late_official_alert_to`. و`due_date` هو
      `extended_to or actual_deadline` (#277): التمديدُ يُسكِت الأحمرَ إلى موعده.
    - كلُّ شغلةٍ فيها التزامٌ منتظرٌ و`internal_deadline < day` ⇒ «شغلة تجاوزت
      موعدها الداخلي» لمستلِمي `late_internal_alert_to` — وشغلةٌ صار التزامُها
      أحمرَ تأخذ الأحمرَ أيضاً (مرجعان مختلفان، والفرادةُ تمنع التكرار).

    **والكلفةُ ثابتة**: الإعدادُ يُقرأ مرّةً للمكتب، والمستلِمون استعلامٌ واحد،
    والمفاتيحُ القائمة استعلامٌ واحدٌ محصورٌ بمراجع المرشّحين (`ref_key__in`) لا
    بتاريخ المكتب كلِّه، ثم `bulk_create(ignore_conflicts=True)` دفعةً — فلا
    استعلامَ لكل التزام. والإعداداتُ تُقرأ **بلا زبونٍ ولا شغلة** (مستوى المكتب
    وحده)، والمسؤولُ من `effective_assignee` وحدها.
    """
    internal_to = resolve_setting(tenant, LATE_INTERNAL_ALERT_KEY)
    official_to = resolve_setting(tenant, LATE_OFFICIAL_ALERT_KEY)
    owners = _office_owner_ids(tenant)
    candidates = list(
        Obligation.objects
        .filter(tenant=tenant, status=OBLIGATION_STATUS_PENDING)
        # المتأخّرُ وحده يُحمَّل: الرسميُّ (أو الممدَّد) أو شغلتُه الداخليّ — والقصُّ
        # في SQL لا في بايثون، فمكتبٌ بآلاف الالتزامات المنتظِرة لا يُحمَّل كلُّها
        # كلَّ يوم. والتعبيرُ هو `due_date` نفسُه: الممدَّدُ يُقارَن بتمدیده.
        .filter(
            Q(extended_to__isnull=True, actual_deadline__lt=day)
            | Q(extended_to__lt=day)
            | Q(task__internal_deadline__lt=day),
        )
        .select_related(
            "client",
            "client__responsible",
            "task",
            "task__assignee",
            "task__client__responsible",
            "task__client_service__service",
        )
    )
    # المفاتيحُ القائمة لهذه المراجع وحدها — لا تاريخُ المكتب كلِّه: المراجعُ
    # التي سيُحاول النداءُ كتابتها (المنتظِرةُ المتأخّرة وشغلاتُها المتأخّرة داخلياً)،
    # والقراءةُ استعلامٌ واحد.
    ref_keys = {
        f"obligation:{obligation.pk}"
        for obligation in candidates
        if obligation.due_date < day
    }
    ref_keys |= {
        f"task:{obligation.task_id}"
        for obligation in candidates
        if obligation.task.internal_deadline < day
    }
    existing = set(
        OfficeAlert.objects
        .filter(tenant=tenant, ref_key__in=ref_keys)
        .values_list("recipient_id", "kind", "ref_key"),
    ) if ref_keys else set()
    rows: list[OfficeAlert] = []
    counted_tasks: set[int] = set()
    for obligation in candidates:
        task = obligation.task
        client = obligation.client
        assignee = task.effective_assignee
        assignee_id = getattr(assignee, "pk", None)
        if obligation.due_date < day:
            rows.extend(_new_alert_rows(
                tenant=tenant,
                kind=OFFICE_ALERT_KIND_OBLIGATION_LATE,
                ref_key=f"obligation:{obligation.pk}",
                recipients=_alert_recipient_ids(
                    official_to, assignee_id=assignee_id, owners=owners,
                ),
                message=(
                    f"{client.name} — {obligation.name} "
                    f"({deadlines.period_label(obligation.period_start, obligation.period_end)})"
                ),
                day=day,
                client=client,
                task=task,
                obligation=obligation,
                existing=existing,
            ))
        if task.internal_deadline >= day or task.pk in counted_tasks:
            continue
        counted_tasks.add(task.pk)
        rows.extend(_new_alert_rows(
            tenant=tenant,
            kind=OFFICE_ALERT_KIND_TASK_LATE_INTERNAL,
            ref_key=f"task:{task.pk}",
            recipients=_alert_recipient_ids(
                internal_to, assignee_id=assignee_id, owners=owners,
            ),
            message=(
                f"{client.name} — {task.client_service.service.name} "
                f"({deadlines.period_label(task.period_start, task.period_end)})"
            ),
            day=day,
            client=client,
            task=task,
            obligation=None,
            existing=existing,
        ))
    if not rows:
        return 0
    OfficeAlert.objects.bulk_create(rows, ignore_conflicts=True)
    return len(rows)
