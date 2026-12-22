"""تنبيهات التذكير: التصعيد بعد الحدّ وتوليد تنبيهات النسخ والمسودّات."""
from datetime import timedelta

from django.utils import timezone

from accounting_office import deadlines, settings_registry
from accounting_office.models import (
    DOCUMENT_STATUS_PARTIAL,
    DOCUMENT_STATUS_REQUIRED,
    FEE_DRAFT_STATUS_DRAFT,
    #: #290: تذكيرُ نسخة البيانات الشهرية — نوعُ التنبيه ومفتاحُ شهره.
    OFFICE_ALERT_KIND_DATA_EXPORT_DUE,
    OFFICE_ALERT_KIND_FEE_DRAFT_PENDING,
    OFFICE_ALERT_KIND_REMINDER_LIMIT,
    OFFICE_ALERT_KIND_REMINDER_LIMIT_OWNER,
    REMINDER_ALERT_KINDS,
    REMINDER_DOCUMENTS,
    DocumentChecklistItem,
    FeeDraft,
    OfficeAlert,
    OfficeClient,
    fee_draft_alert_ref,
)
from tenants.models import UserCompanyMembership

from .office_settings import (
    DATA_EXPORT_REMINDER_KEY,
    resolve_setting,
    resolve_settings_for_clients,
    REMINDER_ESCALATION_OWNER_DAYS_KEY,
)
from .reminders import (
    _REMINDER_CLIENT_KEYS,
    _reminder_candidates,
)
from .alerts import (
    _office_owner_ids,
    _alert_recipient_ids,
    _new_alert_rows,
)

# ── التصعيد بعد الحدّ (#280/D11) ────────────────────────────────────────────
def _reminder_alert_ref(client_id, reminder_type, period_start, period_end) -> str:
    """مفتاحُ التنبيه — يحمل الفترةَ بطرفيها نصّاً فيُبحَث عنه بلا عمودٍ جديد.

    **والنهايةُ في المفتاح ليست زينة**: الفترةُ السنوية تبدأ في 1 يناير كما تبدأ
    كانون الثاني، فمفتاحٌ بالبداية وحدها يجعل تنبيهَ السنة وتنبيهَ الشهر صفّاً
    واحداً — فيُسقط أحدهما الآخرَ من الجرس بلا أن يُقرأ.
    """
    return (
        f"reminder:{client_id}:{reminder_type}:"
        f"{period_start.isoformat()}:{period_end.isoformat()}"
    )


def _live_reminder_alert_refs(tenant) -> set[str]:
    """مراجعُ التذكير التي ما زالت أوراقُها ناقصة — يُستبعَد ما اكتمل عند القراءة.

    **ونطاقُ المسح مقيَّدٌ بمن له تنبيهُ تذكيرٍ قائم**: فتحُ الجرس لا يمسح جدولَ
    الأوراق كلَّه، بل فتراتِ الزبائن الذين تنبيهُهم معروضٌ فعلاً. والشرطُ استعلامٌ
    فرعيٌّ واحد (`client_id__in`) لا مسحٌ في بايثون، فعددُ الاستعلامات ثابتٌ ولا
    يكبر بعدد الزبائن. والتنبيهُ «قائمٌ» ما دام صفُّه في القاعدة: إسقاطُه عند
    القراءة لا يمحو الصفّ، فالمفتاحُ يُحسب هنا بقاعدة الأوراق نفسِها.
    """
    return {
        _reminder_alert_ref(client_id, REMINDER_DOCUMENTS, period_start, period_end)
        for client_id, period_start, period_end in (
            DocumentChecklistItem.objects
            .filter(
                tenant=tenant,
                client_id__in=(
                    OfficeAlert.objects
                    .filter(tenant=tenant, kind__in=REMINDER_ALERT_KINDS)
                    .values("client_id")
                ),
                status__in=(DOCUMENT_STATUS_REQUIRED, DOCUMENT_STATUS_PARTIAL),
            )
            .values_list("client_id", "period_start", "period_end")
            .distinct()
        )
    }


def _generate_reminder_alerts(tenant, *, day) -> int:
    """يولّد تصعيدَ التذكير ليومٍ صريح ويُرجع **ما أنشأه هذا النداء**.

    - زبونٌ × أوراق × فترةٌ وصل عدُّها `max` وما زالت ناقصة، وحان يومُ التذكير
      التالي ⇒ تنبيهٌ للمسؤول برسالةٍ تسمّي الزبون والفترة والعدد **بلا مبلغ**.
    - وبعد `reminder_escalation_owner_days` (يومان افتراضاً) وما زالت ناقصة ⇒
      تنبيهٌ لصاحب المكتب — التعريفُ القائم نفسه (`_office_owner_ids`).

    **والكلفةُ ثابتة**: الحسابُ كلُّه مسحةٌ واحدة (`_reminder_candidates`)، ثم
    المفاتيحُ القائمة استعلامٌ واحدٌ محصورٌ بمراجع المرشّحين، ثم `bulk_create`
    دفعةً. والفرادةُ في القاعدة تحرس التكرارَ لو نُودِي النداءُ مرّتين في يوم.
    """
    clients = list(
        OfficeClient.objects
        .filter(tenant=tenant, status=OfficeClient.STATUS_ACTIVE)
        .select_related("responsible")
        .order_by("id"),
    )
    if not clients:
        return 0
    settings_by_client = resolve_settings_for_clients(
        tenant, _REMINDER_CLIENT_KEYS, clients,
    )
    candidates = [
        candidate for candidate in _reminder_candidates(
            tenant, clients, day=day,
            settings_by_client=settings_by_client,
            reminder_type=REMINDER_DOCUMENTS,
        )
        if candidate.exhausted and candidate.due
    ]
    if not candidates:
        return 0
    owner_days = resolve_setting(tenant, REMINDER_ESCALATION_OWNER_DAYS_KEY) or 0
    owners = _office_owner_ids(tenant)
    refs = {
        _reminder_alert_ref(
            candidate.client.pk, candidate.reminder_type,
            candidate.period_start, candidate.period_end,
        )
        for candidate in candidates
    }
    existing = set(
        OfficeAlert.objects
        .filter(tenant=tenant, ref_key__in=refs)
        .values_list("recipient_id", "kind", "ref_key"),
    )
    rows: list[OfficeAlert] = []
    for candidate in candidates:
        client = candidate.client
        responsible = client.responsible
        responsible_id = getattr(responsible, "pk", None)
        period = deadlines.period_label(candidate.period_start, candidate.period_end)
        ref = _reminder_alert_ref(
            client.pk, candidate.reminder_type,
            candidate.period_start, candidate.period_end,
        )
        rows.extend(_new_alert_rows(
            tenant=tenant,
            kind=OFFICE_ALERT_KIND_REMINDER_LIMIT,
            ref_key=ref,
            recipients=_alert_recipient_ids(
                settings_registry.ALERT_TO_ASSIGNEE,
                assignee_id=responsible_id,
                owners=owners,
            ),
            message=(
                f"{client.name} — أوراق ناقصة ({period}) — "
                f"{candidate.count} تذكيرات وما زالت ناقصة."
            ),
            day=day,
            client=client,
            task=None,
            obligation=None,
            existing=existing,
        ))
        if day < candidate.next_due + timedelta(days=owner_days):
            continue
        rows.extend(_new_alert_rows(
            tenant=tenant,
            kind=OFFICE_ALERT_KIND_REMINDER_LIMIT_OWNER,
            ref_key=ref,
            recipients=_alert_recipient_ids(
                settings_registry.ALERT_TO_OWNER,
                assignee_id=responsible_id,
                owners=owners,
            ),
            message=(
                f"{client.name} — أوراق ناقصة ({period}) — "
                f"{candidate.count} تذكيرات بلا نتيجة، والتذكيرُ توقّف."
            ),
            day=day,
            client=client,
            task=None,
            obligation=None,
            existing=existing,
        ))
    if not rows:
        return 0
    OfficeAlert.objects.bulk_create(rows, ignore_conflicts=True)
    return len(rows)


# ── الأتعاب: التوليدُ وقراءةُ الجرس (#282) ────────────────────────────────────
#
# الأتعابُ دومينُها في `accounting_office/fees.py` (كـ`client_books.py`): السعرُ
# المؤرَّخ والتناسبُ ومن يذهب إليه السطر. وما هنا جسران صغيران: نداءُ المولّد من
# «حدّث المكتب»، وقراءةُ بقاء تنبيه المسودّة في الجرس.
def _generate_fee_drafts(tenant, *, day) -> dict:
    """مسودّاتُ الأتعاب لدورة شهر `day` — `{"created_drafts", "created_alerts"}`.

    الاستيرادُ داخل الدالّة لا أعلى الملفّ: `fees` يقرأ `services` (المحلّل
    والقناع والرؤية)، فاستيرادٌ في الأعلى دورةُ استيراد. والجسمُ هناك لأن قواعد
    الأتعاب — السعرُ المؤرَّخ والتناسبُ والخياراتُ الثلاثة — تُقرأ وتُختبَر في
    موضعٍ واحد، لا نصفُها في خدمات الموديول ونصفُها في ملفّه.
    """
    from accounting_office import fees

    return fees.generate_fee_drafts(tenant, day=day)


# ── تذكيرُ نسخة البيانات (#290) ──────────────────────────────────────────────
#
# **تنبيهٌ لا بريدٌ ولا مُجدوِل**: المكتبُ لا يعرف أن نسخته لم تُؤخذ إلا إن قيل
# له، والقولُ في الجرس القائم — بنوعٍ جديدٍ (`data_export_due`) ومفتاحِ شهرٍ
# (`export:YYYY-MM`) تُكفل به فرادةُ `OfficeAlert` «مرّةً في الشهر» مهما تشغّل
# التحديث. وإسكاتُه **بمساره القائم** (`seen_at`): أخذُ النسخة يعلّم صفوفَ الشهر
# مقروءة — لا عمودَ حالةٍ ثانٍ يفترق عنه.
DATA_EXPORT_REMINDER_MESSAGE = (
    "نسخة بيانات المكتب لهذا الشهر — خُذها من الإعدادات ← التشغيل والنسخ"
)


def _sync_self_obligations(tenant, *, day) -> int:
    """جسرُ «حدّث المكتب» إلى `self_obligations` — استيرادٌ كسول كـ`_generate_fee_drafts`.

    `self_obligations` يقرأ `services.resolve_setting` و`client_books`، فاستيرادُه
    أعلى الملفّ دورةُ استيراد. والجسمُ هناك لأن قواعدَ السجلّ المستقلّ — المفتاحُ
    الطبيعيّ و«قُدِّم» النهائيّ — تُقرأ وتُختبَر في موضعٍ واحد.
    """
    from accounting_office import self_obligations

    return self_obligations.sync_self_obligations(tenant, day=day)


def data_export_ref_key(day) -> str:
    """مفتاحُ الشهر للتنبيه — `export:YYYY-MM`، مصدرُه الوحيدُ هنا."""
    return f"export:{day.year:04d}-{day.month:02d}"


def _approver_ids(tenant) -> set[int]:
    """مستلِمو التذكير: أعضاءُ المكتب النشطون بأدوار المستلِم المعتمِد.

    الأدوارُ من `client_books.ENTRY_APPROVER_ROLES` نفسِها — لا قائمةٌ ثانية
    تفترق عن أدوار من يعتمد القيود والمسودّات. والاستيرادُ كسول (دورةُ استيراد).
    """
    from accounting_office.client_books import ENTRY_APPROVER_ROLES

    return set(
        UserCompanyMembership.objects
        .filter(
            tenant=tenant, role__in=ENTRY_APPROVER_ROLES, user__is_active=True,
        )
        .values_list("user_id", flat=True),
    )


def _generate_data_export_reminders(tenant, *, day) -> int:
    """تذكيرُ الشهر — صفٌّ لكل مستلِمٍ إن كان الإعدادُ مفعّلاً، وإلا صفر.

    **ويُرجع ما أنشأه هذا النداء** لا عددَ المستلِمين: المفاتيحُ القائمة
    (`tenant` + النوع + مفتاحُ الشهر) تُقرأ استعلاماً واحداً وتُستبعَد قبل
    `bulk_create` كسائر المولّدات، فتشغيلُ اليوم نفسه مرّتين يعيد صفراً.
    والفرادةُ في القاعدة تبقى الحارسَ لو نُودِي النداءُ مرّتين في اللحظة نفسها.
    """
    if (
        resolve_setting(tenant, DATA_EXPORT_REMINDER_KEY)
        != settings_registry.DATA_EXPORT_REMINDER_MONTHLY
    ):
        return 0
    recipients = _approver_ids(tenant)
    if not recipients:
        return 0
    ref_key = data_export_ref_key(day)
    existing = set(
        OfficeAlert.objects
        .filter(
            tenant=tenant,
            kind=OFFICE_ALERT_KIND_DATA_EXPORT_DUE,
            ref_key=ref_key,
        )
        .values_list("recipient_id", "kind", "ref_key"),
    )
    rows = _new_alert_rows(
        tenant=tenant,
        kind=OFFICE_ALERT_KIND_DATA_EXPORT_DUE,
        ref_key=ref_key,
        recipients=recipients,
        message=DATA_EXPORT_REMINDER_MESSAGE,
        day=day,
        client=None,
        task=None,
        obligation=None,
        existing=existing,
    )
    if not rows:
        return 0
    OfficeAlert.objects.bulk_create(rows, ignore_conflicts=True)
    return len(rows)


def mark_data_export_alerts_seen(tenant, *, day) -> int:
    """أخذُ النسخة يُسكِت تنبيهَ شهره — **كلَّ مستلِمي المكتب** لا مُنشئَه وحده.

    النسخةُ نسخةُ المكتب: صفٌّ يبقى غيرَ مقروءٍ على جرس زميلٍ بعد أن أُخذت
    يُلزمه بالبحث عن نسخةٍ موجودة. والصفوفُ لا تُحذف — «شوهد» كما في الجرس.
    """
    return OfficeAlert.objects.filter(
        tenant=tenant,
        kind=OFFICE_ALERT_KIND_DATA_EXPORT_DUE,
        ref_key=data_export_ref_key(day),
        seen_at__isnull=True,
    ).update(seen_at=timezone.now())


def _live_fee_draft_refs(tenant) -> set[str]:
    """مراجعُ المسودّات غير المعتمدة — يُسقط ما اعتُمد أو أُلغي عند القراءة.

    **ونطاقُ المسح مقيَّدٌ بمن له تنبيهُ مسودّةٍ قائم**: فتحُ الجرس لا يقرأ
    مسودّات المكتب كلَّها، بل مسودّاتِ الزبائن الذين لهم صفُّ تنبيهٍ فعلاً. والشرطُ
    استعلامٌ فرعيٌّ واحد، فعددُ الاستعلامات ثابتٌ ولا يكبر بعدد المسودّات.
    """
    clients_with_alerts = OfficeAlert.objects.filter(
        tenant=tenant, kind=OFFICE_ALERT_KIND_FEE_DRAFT_PENDING,
    ).values("client_id")
    return {
        fee_draft_alert_ref(pk)
        for pk in (
            FeeDraft.objects
            .filter(
                tenant=tenant,
                status=FEE_DRAFT_STATUS_DRAFT,
                client_id__in=clients_with_alerts,
            )
            .values_list("pk", flat=True)
        )
    }
