"""شاشة «اليوم» وتحديث المكتب والتنبيهات الداخلية والجرس."""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from accounting_office.models import (
    OBLIGATION_BADGE_LATE,
    OBLIGATION_BADGE_LATE_INTERNAL,
    OBLIGATION_STATUS_PENDING,
    OFFICE_ALERT_DEFAULT_OPENS,
    OFFICE_ALERT_KIND_BADGES,
    OFFICE_ALERT_KIND_FEE_DRAFT_PENDING,
    OFFICE_ALERT_KIND_LABELS,
    OFFICE_ALERT_KIND_OBLIGATION_LATE,
    OFFICE_ALERT_KIND_OPENS,
    OFFICE_ALERT_KIND_OVERRIDE_PLATFORM_CHANGED,
    OFFICE_ALERT_KIND_TASK_LATE_INTERNAL,
    REMINDER_ALERT_KINDS,
    Obligation,
    OfficeAlert,
    OfficeClient,
    OfficeRefreshRun,
)

from .office_calendar import (
    active_rule_overrides,
    calendar_context,
)
from .obligations import (
    TODAY_FILTERS,
    TODAY_FILTER_HINT,
    _save_due_for_clients,
    obligation_direction_choices,
    _badge_keys,
    _obligation_row,
    _visible_pending_obligations,
    _in_near_window,
    _effective_assignee_id,
)
from .alerts import _generate_late_alerts
from .rule_overrides import (
    _apply_platform_updates,
    _generate_schedule_alerts,
)
from .reminder_alerts import (
    _live_reminder_alert_refs,
    _generate_reminder_alerts,
    _generate_fee_drafts,
    _sync_self_obligations,
    _generate_data_export_reminders,
    _live_fee_draft_refs,
)
from .documents import document_progress
from .foundation import (
    visible_clients,
    can_see_amounts,
    _appointments_module,
)

def refresh_office(tenant, *, day) -> dict:
    """«حدّث المكتب ليوم X» — يحفظ ما حان وقته، **idempotent وبلا ساعة**.

    **ما حان وقتُه**: كلُّ التزامٍ انتهت فترتُه قبل `day` (`period_end < day`) —
    فق.م كانون الثاني تظهر في 1 شباط ولا تظهر في 31 كانون الثاني.

    **والأرضيةُ `max(starts_on, responsible_from)` بلا سقف 24 شهراً**: تشغيلٌ
    متأخّرٌ يلحق كلَّ ما فات، وزبونٌ جديدٌ بفترةٍ ماضيةٍ تُولَّد كلُّ فتراتها.
    والتقويمُ يقرأ المولّدَ نفسه بسقفه — **محرّكٌ واحد**.

    **والصفُّ القائم لا يُحدَّث**: `get_or_create` للشغلة بـ`(client_service,
    period_start, period_end)` وللالتزام بـ`(client_service, rule_code,
    period_end)`. فتشغيلُ اليوم نفسه مرّتين لا يكتب صفّاً، وتشغيلُ يومٍ لاحقٍ
    يضيف الجديد فقط. **ومعاملةٌ لكل زبون**: مكتبٌ بألف زبون لا يُحبَس في واحدة.

    **وقبل حفظ الجديد** يُطبَّق تحديثُ المنصة (#277): كلُّ التزامٍ غيرِ مقدَّمٍ
    يشير إلى نسخةِ لائحةٍ لم تبقَ ساريةً ينتقل إلى سطر الكود نفسه في النسخة
    السارية ويُعاد حسابه بالدالّة الواحدة — والمقدَّمُ لا يُمسّ، وسطرٌ غاب من
    الجديد يُضاف إلى `warnings` وحده.

    ويُسجَّل `OfficeRefreshRun` لليوم (`get_or_create`)، فالسجلُّ صفٌّ واحدٌ لكل
    (مكتب، يوم) وعدّادُه ما أنشأه أوّلُ تشغيل. ويُرجع ما أنشأه **هذا** النداء:
    صفراً في اليوم نفسه، والجديدَ في يومٍ لاحق.

    **ومعه — لا في مسارٍ ثانٍ (#290)** — يُزامَن التزامُ المكتب نفسه من لائحته
    الثابتة (`self_obligations.sync_self_obligations`)، ويُولَّد تذكيرُ نسخة
    البيانات الشهريُّ إن كان إعدادُه مفعّلاً. كلاهما مفتاحُه الطبيعيُّ يمنع
    التكرار، فلا يخرج هذا النداء عن كونه idempotent.
    """
    clients = list(
        OfficeClient.objects
        .filter(tenant=tenant)
        .select_related("tax_card", "responsible")
        .prefetch_related("services__service", "services__frequencies")
        .order_by("id"),
    )
    context = calendar_context(tenant, clients)
    # **قبل حفظ الجديد**: الالتزامُ غيرُ المقدَّم يلحق نسخةَ المنصة السارية (#277)،
    # فلا يبقى صفٌّ محفوظٌ على نسخةٍ سُحبت. وما تغيّر تاريخُه يُبنى عليه تنبيهُ
    # «تغيّر موعد N التزامات».
    with transaction.atomic():
        schedule_changes = _apply_platform_updates(tenant, day=day, context=context)
    created_tasks, created_obligations, created_documents = _save_due_for_clients(
        tenant, clients, day=day, context=context,
    )

    OfficeRefreshRun.objects.get_or_create(
        tenant=tenant, day=day, defaults={"created_obligations": created_obligations},
    )
    # التنبيهاتُ بعد حفظ الالتزامات: تقرأ ما صار محفوظاً في هذا النداء أيضاً.
    created_alerts = _generate_late_alerts(tenant, day=day)
    created_alerts += _generate_schedule_alerts(
        tenant, day=day, context=context, schedule_changes=schedule_changes,
    )
    # #280: تصعيدُ التذكير بعد الحدّ — يُقرأ من السجلّ المحفوظ، فيأتي بعد التنبيهات.
    created_alerts += _generate_reminder_alerts(tenant, day=day)
    # #282: مسودّاتُ الأتعاب لدورة الشهر نفسه — فرادةُ `(زبون، سنة، شهر)` تجعلها
    # مسودّةً واحدةً مهما تكرّر التشغيل، وتنبيهُ «مرّ عليها ثلاثة أيام» يُولَّد
    # هنا لأن لا ساعةَ في الموديول.
    fee_drafts = _generate_fee_drafts(tenant, day=day)
    created_alerts += fee_drafts["created_alerts"]
    # #290: **التزامُ المكتب نفسه** — لائحتُه في الكود، والتوليدُ `get_or_create`
    # على (مكتب، قاعدة، فترة). ولا يمسّ التزامات الزبائن ولا عدّاداتها بشيء.
    created_self_obligations = _sync_self_obligations(tenant, day=day)
    # #290: تذكيرُ نسخة البيانات — تنبيهٌ واحدٌ في الشهر لأصحاب المكتب، تقرؤه
    # الشاشةُ من هذا النوع وتُسكِته نقطةُ التصدير الكامل.
    created_alerts += _generate_data_export_reminders(tenant, day=day)
    return {
        "day": day.isoformat(),
        "created_tasks": created_tasks,
        "created_obligations": created_obligations,
        # #278: أوراقُ الفترات التي صارت مستحقّة — عدّادٌ بجانب عدّاداتها.
        "created_documents": created_documents,
        "created_alerts": created_alerts,
        # #282: عددُ المسودّات التي أنشأها هذا النداء (لا تحديثَ لمعتمدةٍ ولا ملغاة).
        "created_fee_drafts": fee_drafts["created_drafts"],
        # #290: بنودُ التزام المكتب نفسِه التي أُنشئت الآن (واحدٌ في السنة عادةً).
        "created_self_obligations": created_self_obligations,
    }


def ensure_office_refreshed(tenant, *, day):
    """مرّةٌ في اليوم: ليومٍ له سجلٌّ **لا عمل** (تُرجع `None`)، وإلا `refresh_office`.

    تُرجع `None` ليومٍ مسجَّلٍ سابقاً (لا تشغيلَ ولا عدّادات)، وعدّاداتِ
    `refresh_office` (`created_tasks`/`created_obligations`/`created_documents`/
    `created_alerts`/`created_fee_drafts`) ليومٍ جديد — فالمُنادي إن أراد الأرقام
    فليقرأها من قيمتها المُعادة لا من `None`.

    تُنادى عند أول فتحٍ لشاشة «اليوم» **ولجرس التنبيهات** (`GET alerts/`)، فيصير
    أولُ فتحٍ لأيٍّ منهما تشغيلاً يومياً بلا مُجدوِلٍ في المستودع (الـcron على
    الخادم خطوةُ نشر) — والجرسُ لا يعتمد على أن يفتح أحدٌ «اليوم».
    """
    if OfficeRefreshRun.objects.filter(tenant=tenant, day=day).exists():
        return None
    return refresh_office(tenant, day=day)


def today_payload(tenant, *, user, day, filter="") -> dict:
    """شاشةُ «اليوم»: صفوفُ المنتظِر مرتَّبةً بالميل، وعدّاداتُه الستّة قبل الفلتر.

    **العدّاداتُ (`late` · `late_internal` · `week` · `missing_docs` ·
    `appointments` · `all`) على كل الميل المحفوظ** ثم يقصّ الفلترُ الصفوفَ وحدها —
    فكبسةُ «متأخّر رسمي» لا تُصفّر «متأخّر داخليّ». و`appointments` (#281) عدّةُ
    مواعيدِ اليوم المحجوزة، وقائمتُها في `appointments` **لا يقصّها الفلتر**: الفلترُ
    للالتزامات، والموعدُ ليس التزاماً. والفلاترُ ستةٌ: `mine` (المسؤولُ الفعليُّ هو
    العضو) · `week` (نافذةُ `due_date` = `extended_to or actual_deadline` مستقلّةً
    عن الشارة) · `late` (الأحمرُ وحده) · `late_internal` (الأصفرُ وحده) ·
    `missing_docs` («ناقصه أوراق» #278)، والفارغُ «الكل»؛ وغيرُها **400**.

    **و`docs` لكل صفّ** (`{"received": n, "required": m}` أو `null`) يُحسب
    لالتزامات الطلب كلّها باستعلامين ثابتين (`document_progress`) — لا صفّاً صفّاً.

    و`day` يُمرَّر صريحاً ولا يُقرأ من الساعة: الشاراتُ تُحسب عنه، فالصفُّ نفسُه
    «قريب» في يومٍ وليس في آخر بلا أن يتغيّر في القاعدة.
    """
    if filter not in TODAY_FILTERS:
        raise ValidationError({"filter": TODAY_FILTER_HINT})
    masked = user is not None and not can_see_amounts(tenant, user)
    tagged = [
        (obligation, _badge_keys(obligation, day, task=obligation.task))
        for obligation in _visible_pending_obligations(tenant, user)
    ]
    # #278: «ناقصه أوراق» — استعلامان لكل الصفحة، تمرّ بهما عدّاداتُها وصفوفُها.
    progress = document_progress(tenant, [row for row, _keys in tagged])
    # #281: «مواعيد اليوم» قرارُ المكتب لا قرارُ فلتر الالتزامات — تُقرأ كاملةً
    # قبل الفلتر كسائر العدّادات، ولا يقصّها `filter` الذي يخصّ صفوفَ الالتزامات.
    appointments_today = _appointments_module().appointments_for_day(tenant, user, day)
    counters = {
        "late": sum(1 for _row, keys in tagged if OBLIGATION_BADGE_LATE in keys),
        "late_internal": sum(
            1 for _row, keys in tagged if OBLIGATION_BADGE_LATE_INTERNAL in keys
        ),
        "week": sum(1 for row, _keys in tagged if _in_near_window(row, day)),
        "missing_docs": sum(
            1 for row, _keys in tagged
            if progress.get(row.pk, {}).get("missing")
        ),
        "appointments": len(appointments_today),
        "all": len(tagged),
    }
    user_id = getattr(user, "pk", None)
    rows = []
    for obligation, keys in tagged:
        docs = progress.get(obligation.pk)
        if filter == "mine" and _effective_assignee_id(obligation) != user_id:
            continue
        if filter == "week" and not _in_near_window(obligation, day):
            continue
        if filter == "late" and OBLIGATION_BADGE_LATE not in keys:
            continue
        if filter == "late_internal" and OBLIGATION_BADGE_LATE_INTERNAL not in keys:
            continue
        if filter == "missing_docs" and not (docs or {}).get("missing"):
            continue
        rows.append(_obligation_row(
            obligation,
            day=day,
            client=obligation.client,
            task=obligation.task,
            masked=masked,
            # المفاتيحُ حُسبت في المسحة أعلاه (عدّاداتاً وفلترةً) فلا تُعاد للصفّ.
            badge_keys=keys,
            docs=docs,
        ))
    return {
        "day": day.isoformat(),
        "filter": filter,
        "counters": counters,
        "rows": rows,
        "appointments": appointments_today,
        "direction_choices": obligation_direction_choices(),
    }


#: أنواعُ التنبيه التي **تُسقطها القراءةُ** إذا انحلّ سببُها. نوعٌ جديد لا يُضاف
#: هنا: يُضاف صفّاً في `OFFICE_ALERT_KIND_CHOICES` ويُعرض كما هو (`~Q(kind__in=…)`).
RESOLVED_ALERT_KINDS: tuple[str, ...] = (
    OFFICE_ALERT_KIND_OBLIGATION_LATE,
    OFFICE_ALERT_KIND_TASK_LATE_INTERNAL,
)


def _live_override_alerts_q(tenant):
    """شرطُ بقاء تنبيه «تُبقي تاريخك أم تأخذ الجديد؟» — تعديلٌ ما زال سارياً.

    النوعُ خارج `RESOLVED_ALERT_KINDS` فلا يسقط بالحالة، لكنه يسقط على القراءة إن
    رُجّع التعديلُ أو أُكِّد: `ref_key` يبدأ بـ`"override:<id>:"`، والمُقارَنةُ
    بمجموعة تعديلاتٍ ساريةٍ **مقروءةٍ مرّة** (لا استعلامَ لكل صفّ).
    """
    alive = [
        Q(ref_key__startswith=f"override:{override.pk}:")
        for override in active_rule_overrides(tenant).values()
    ]
    if not alive:
        return Q(pk__in=[])
    condition = alive[0]
    for clause in alive[1:]:
        condition |= clause
    return Q(kind=OFFICE_ALERT_KIND_OVERRIDE_PLATFORM_CHANGED) & condition


def visible_alerts(tenant, user, day=None):
    """تنبيهاتُ هذا المستخدم وحدها، **المعروضُ له وحده وبلا المحسوم**.

    **والرؤيةُ تتبع الزبون**: تنبيهُ زبونٍ لا يراه العضو لا يُعرض — وإلا بقي
    تنبيهُ زبونٍ حُوِّل لغيره في جرسه بعد أن حُرِم زبونَه. والشرطُ استعلامٌ
    فرعيٌّ واحد على `visible_clients` (مصدرُ الرؤية الوحيد)، فلا N+1؛ وتنبيهٌ بلا
    زبون يبقى ظاهراً لمستلِمه — ونوعا اللائحة (#277) بلا زبونٍ أصلاً.

    وتنبيهُ التزامٍ لا يُعرض إن لم يبقَ الالتزامُ منتظراً **أو صار موعدُه الساريّ
    بعد اليوم** (مُدَّد)، وتنبيهُ شغلةٍ لا يُعرض إن لم يبقَ فيها التزامٌ منتظرٌ —
    بـ`Exists` كذلك. و`day` يُمرَّر صريحاً من الـview (لا ساعةً في الخدمة).

    **وتنبيهُ التذكير (#280)** يُسقطه اكتمالُ أوراق الفترة عند القراءة: يُقرأ
    مراجعُ ما لم يكتمل مجموعةً واحدة، فيسقط الصفُّ بلا كتابةٍ ولا حذف —
    كتنبيه الالتزام الذي يُسقطه التقديم.

    **وتنبيهُ مسودّة الأتعاب (#282)** يُسقطه اعتمادُها أو إلغاؤها بالقراءة نفسها:
    مسودّةٌ اعتُمدت لا تنبيهَ لها، والصفُّ يبقى أثراً لا يُمحى.
    """
    day = day or timezone.localdate()
    pending_obligation = Obligation.objects.filter(
        pk=OuterRef("obligation_id"), status=OBLIGATION_STATUS_PENDING,
    ).filter(Q(extended_to__isnull=True, actual_deadline__lt=day) | Q(extended_to__lt=day))
    pending_task = Obligation.objects.filter(
        task_id=OuterRef("task_id"), status=OBLIGATION_STATUS_PENDING,
    )
    live_reminders = _live_reminder_alert_refs(tenant)
    live_fee_drafts = _live_fee_draft_refs(tenant)
    return (
        OfficeAlert.objects
        .filter(tenant=tenant, recipient=user)
        .filter(
            Q(client__isnull=True)
            | Q(client__in=visible_clients(tenant, user).values("pk")),
        )
        .annotate(
            obligation_pending=Exists(pending_obligation),
            task_pending=Exists(pending_task),
        )
        .filter(
            Q(kind=OFFICE_ALERT_KIND_OBLIGATION_LATE, obligation_pending=True)
            | Q(kind=OFFICE_ALERT_KIND_TASK_LATE_INTERNAL, task_pending=True)
            # نوعُ اللائحة المعدَّلة يُحكم بشرطه وحده — لا بشرط «كل ما لم يُحسَم».
            | _live_override_alerts_q(tenant)
            # ونوعا التذكير ببقاء الأوراق ناقصةٍ في فترتها وحدها.
            | Q(kind__in=REMINDER_ALERT_KINDS, ref_key__in=live_reminders)
            # ومسودّةُ الأتعاب ببقائها غيرَ معتمدةٍ وحدها.
            | Q(
                kind=OFFICE_ALERT_KIND_FEE_DRAFT_PENDING,
                ref_key__in=live_fee_drafts,
            )
            | (
                ~Q(kind__in=RESOLVED_ALERT_KINDS)
                & ~Q(kind=OFFICE_ALERT_KIND_OVERRIDE_PLATFORM_CHANGED)
                & ~Q(kind__in=REMINDER_ALERT_KINDS)
                & ~Q(kind=OFFICE_ALERT_KIND_FEE_DRAFT_PENDING)
            )
        )
    )


def alert_row(alert) -> dict:
    """سطرُ الجرس — **بلا مبلغ**، و`client` مكانُ الفتح لا سندُ التنبيه.

    و`badge` **مفتاحُ شارة النوع من الخادم** (`OFFICE_ALERT_KIND_BADGES`)، فتُلوَّن
    الشارةُ في الواجهة بلا معرفة أنواعٍ فيها: نوعٌ لاحقٌ يُضاف صفّاً في الخريطة
    ويأخذ محايداً (`""`) حتى يُلوَّن. و`opens` (#277) خريطةُ الوجهة من الخادم
    كذلك: `"client"` أو `"deadline_rules"` أو `"client_documents"` (#280).
    """
    return {
        "id": alert.pk,
        "kind": alert.kind,
        "kind_label": OFFICE_ALERT_KIND_LABELS.get(alert.kind, ""),
        "badge": OFFICE_ALERT_KIND_BADGES.get(alert.kind, ""),
        "opens": OFFICE_ALERT_KIND_OPENS.get(alert.kind, OFFICE_ALERT_DEFAULT_OPENS),
        "message": alert.message,
        "client": (
            None if alert.client is None
            else {"id": alert.client_id, "name": alert.client.name}
        ),
        "task_id": alert.task_id,
        "obligation_id": alert.obligation_id,
        "day": alert.day.isoformat(),
        "seen": alert.seen_at is not None,
        "created_at": alert.created_at.isoformat(),
    }


def alerts_payload(tenant, *, user, day=None, limit=50) -> dict:
    """حمولةُ الجرس: `{"unseen": عددُ غير المرئيّ وغير المحسوم, "rows": [...]}`.

    **تنبيهاتُ هذا المستخدم وحده** (`recipient=user`) الأحدثُ أوّلاً، والمحسومُ
    مستبعَدٌ عند القراءة (`visible_alerts`). و`unseen` يُعدّ على المجموعة كلّها
    لا على الصفحة المعروضة، فالسقفُ لا يكذب على العدّاد. و`day` يومُ القياس
    (يُمرَّر من الـview) فتمديدُ التزامٍ يُسقط تنبيهَه بلا كتابة.
    """
    queryset = visible_alerts(tenant, user, day=day)
    unseen = queryset.filter(seen_at__isnull=True).count()
    rows = [
        alert_row(alert)
        for alert in queryset.select_related("client")[:limit]
    ]
    return {"unseen": unseen, "rows": rows}


def mark_alert_seen(alert, *, user):
    """«شفته» — يُكتب `seen_at` مرّةً، والقراءةُ التالية تُنقص العدّاد.

    تنبيهُ غيرك يُرفض هنا احتياطاً؛ والـAPI يُحلّ الكائن بمستلِمِه فيردّ **404**
    قبل أن يبلغ هذه الدالّة.
    """
    if alert.recipient_id != getattr(user, "pk", None):
        raise ValidationError({"alert": "التنبيهُ ليس لهذا المستخدم."})
    if alert.seen_at is None:
        alert.seen_at = timezone.now()
        alert.save(update_fields=["seen_at"])
    return alert


def mark_all_alerts_seen(tenant, *, user, day=None) -> int:
    """«شفتهم كلهم» — **المعروضُ وحده**: عددُ ما كُتب له `seen_at`.

    يمرّ بـ`visible_alerts` نفسها، فلا يُكتب على تنبيهٍ محسوم: «رجّعها» بعدها
    تُعيد تنبيهاً **غيرَ مقروء** ويُعدّه العدّاد. ولو كُتب على المحسوم لضحك
    العدّادُ على الحال: صفٌّ رجع إلى الجرس وهو «مقروء» بلا أن يراه أحد.
    """
    # المعرّفاتُ تُقرأ أولاً ثم تُكتب: `UPDATE … WHERE id IN (SELECT … FROM` الجدولِ
    # نفسِه يرفضه MySQL (خطأ 1093) ويقبله SQLite — فيمرّ الاختبارُ ويسقط الإنتاج.
    ids = list(
        visible_alerts(tenant, user, day=day)
        .filter(seen_at__isnull=True)
        .values_list("pk", flat=True),
    )
    if not ids:
        return 0
    return OfficeAlert.objects.filter(pk__in=ids).update(seen_at=timezone.now())
