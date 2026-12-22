"""التذكيرات: `ReminderCandidate` وحساب المرشّحين ورسائلهم و`ready_to_send_payload`."""
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

from django.db.models import Exists, OuterRef
from django.utils import timezone

from accounting_office import deadlines
from accounting_office.models import (
    DOCUMENT_STATUS_PARTIAL,
    DOCUMENT_STATUS_REQUIRED,
    OBLIGATION_BADGE_MISSING_DOCS,
    REMINDER_BALANCE,
    REMINDER_COUNTED_KINDS,
    REMINDER_DEADLINE,
    REMINDER_DEFAULT_TEXTS,
    REMINDER_DOCUMENTS,
    REMINDER_LANGUAGE_CHOICES,
    REMINDER_PLACEHOLDERS,
    REMINDER_TIMER_KINDS,
    REMINDER_TYPE_LABELS,
    ClientContact,
    ClientReminderRecipient,
    Contact,
    DocumentChecklistItem,
    OfficeClient,
    OfficeHoliday,
    ReminderLog,
    ReminderPostpone,
    ReminderTemplate,
)
from core.access import (
    OFFICE_CLIENTS_WRITE_KEY,
    user_has_perm,
)

from .office_settings import (
    resolve_setting,
    resolve_settings_for_clients,
    REMINDER_TYPES_ENABLED_KEY,
    REMINDER_MERGE_DAILY_KEY,
    DOCUMENTS_REMINDER_START_DAYS_KEY,
    DOCUMENTS_REMINDER_INTERVAL_DAYS_KEY,
    DOCUMENTS_REMINDER_MAX_KEY,
    APPOINTMENT_REMINDER_DAYS_KEY,
    PAYMENT_NOTICE_ATTACH_KEY,
    PAYMENT_NOTICE_FORMAT_KEY,
    PAYMENT_NOTICE_GRAY_THRESHOLD_KEY,
)
from .foundation import (
    TAX_SYSTEM_KEY,
    visible_clients,
    _GENERATED_REMINDER_TYPES,
    _appointments_module,
    _payments_module,
    _fee_invoices_module,
    _book_exports_module,
)
from .reminder_texts import (
    reminder_absent_text,
    render_reminder_body,
    _assert_reminder_type,
)

# ── الحساب عند القراءة (#280/D5–D9) ──────────────────────────────────────────
@dataclass(frozen=True)
class ReminderCandidate:
    """تذكيرٌ **مستحقٌّ الآن** لزبونٍ في فترة — نتيجةُ حسابٍ لا صفٌّ محفوظ."""

    client: Any
    reminder_type: str
    period_start: Any
    period_end: Any
    missing: tuple[str, ...]
    missing_codes: tuple[str, ...]
    #: `count`/`maximum` = خانةُ «س من ن» في البند، ومعناها بحسب الإيقاع: للأوراق
    #: عدُّ الصفوف الصادرة من حدِّها، وللموعد صفوفُ نافذته السارية من سقفها (١)،
    #: وللموعد الرسميّ موضعُ نافذته من موضعَي (7، 2) — والسقفُ هنا بنيويّ.
    count: int
    maximum: int
    interval_days: int
    next_due: Any
    contact: Any
    #: نظامُ **الزبون صاحب البند** الضريبيّ — يُقرأ مع إعداداته في المسحة نفسها،
    #: ويرافق البندَ إلى الواجهة لأنها تبني منه رابطَ الواتساب (`wa.me` يريد
    #: مفتاحَ دولة، والأرضيُّ لا يُعرف مفتاحُه إلا من النظام) — #280/ب.
    tax_system: Any
    due: bool
    exhausted: bool
    postponed: bool
    #: مفتاحُ شارة البند كما تلوّنه «جاهز للإرسال»: لكل مولّدٍ شارته — نقصُ
    #: الأوراق لنوع الأوراق، و«قريب» لموعدٍ اقترب (موعدُ الزبون أو موعدُ التقديم).
    badge: str = OBLIGATION_BADGE_MISSING_DOCS
    #: اليومُ الذي يُطبع في `{due_date}`: لموعد التقديم تاريخُ تقديمه، وللموعد
    #: تاريخُه، وللأوراق تذكيرُها القادم — وكان هذا الأخير يُحسب في العرض وحده.
    render_due: Any = None
    #: تسميةُ الفترة حين لا تكون فترةً شهرية — «04/05/2026 10:30» لموعدٍ بيومه
    #: ووقته، وغيابُها يعني تسميةَ الفترة المحسوبة (`deadlines.period_label`).
    period_text: str | None = None
    #: المستحقُّ على الزبون في هذه الفترة — `None` حيث لا مبلغَ (أوراقٌ وموعد).
    #: مجموعُ التزامات الفترة في مولّد «موعد رسمي قريب» وحده (#281).
    amount: Decimal | None = None
    #: #285: إشعارُ الدفع المركَّبُ على بند «موعد رسمي قريب» — أسطرٌ ومجموعٌ واتجاه
    #: ورابط. `None` لبندٍ لا إشعارَ له: نوعُ تذكيرٍ آخر، أو زبونٌ أُطفئ إرفاقُه.
    #: ويُركَّب في `ready_to_send_payload` بعد الحواجز كلّها، فلا إشعارَ — ولا
    #: رابطَ يُنشَأ — لبندٍ لن يُرسَل.
    notice: Any = None
    #: #283/ب: سطرُ تفصيلٍ يكتبه الخادم ويُلحَق بنصّ البند بعد نصّ نوعه — إشعارُ
    #: القبض يحمل فيه رقمَه ومبلغَه وباقي الزبون. لا رمزَ جديداً في
    #: `REMINDER_PLACEHOLDERS` ولا قالبَ مكتبٍ يكتب أرقاماً ليست له.
    detail: str = ""
    #: #283/ب: تفصيلُ الإشعار المنظَّم كما يقرؤه البند في «جاهز للإرسال»
    #: (معرّفاتُ الدفعات وأرقامُها ومبلغُها وباقيها) — `None` لغير هذا النوع.
    receipt: Any = None
    #: #282/أ٢: فاتورةُ الأتعاب المركَّبةُ على بند «اللي عليه» — رقمُها ومبلغُها
    #: واستحقاقُها ورابطُ ورقتها. `None` لبندٍ ليس فاتورة (أوراقٌ ومواعيد).
    #: ويُركَّب الرابطُ في `attach_invoice_links` بعد الحواجز كالإشعار.
    invoice: Any = None
    #: #283/ج: كشفُ الشهر المركَّبُ على بند «اللي عليه» — نافذتُه أوّلاً، ثم أرقامُ
    #: `payments.statement_payload` عند بناء الرسالة (لا قبل الحواجز). وبندٌ لا
    #: كشفَ له يبقى `None`، ومفتاحُه في البند كسائر المفاتيح كي يقرأه القالبُ دائماً.
    statement: Any = None
    #: #288/هـ: رابطُ تقريرِ دفترِ الزبون على بند «الأوراق» — عنوانُه وفترتُه
    #: ورابطُه (يُركَّب بعد الحواجز ولمن يرى المبالغ). `None` لبندٍ ليس رابطَ تقرير.
    client_book_report: Any = None


#: الإعداداتُ التي تُقرأ لكل زبونٍ في مسحةٍ واحدةٍ (`resolve_settings_for_clients`) —
#: لا استعلامان لكل مفتاح، ولا محلّلٌ موازٍ يُعيد ترتيبَ القراءة بلا حارسيها.
_REMINDER_CLIENT_KEYS: tuple[str, ...] = (
    REMINDER_TYPES_ENABLED_KEY,
    DOCUMENTS_REMINDER_START_DAYS_KEY,
    DOCUMENTS_REMINDER_INTERVAL_DAYS_KEY,
    DOCUMENTS_REMINDER_MAX_KEY,
    APPOINTMENT_REMINDER_DAYS_KEY,
    # #285: إعداداتُ إشعار الدفع الثلاثة في المسحة نفسها — الإرفاقُ يُقرأ لكل
    # زبون (د6) والحدُّ الرماديُّ يخصّه، فقراءةٌ ثانية لكل مفتاح كانت تضاعف
    # الاستعلامات وتُخالف ترتيب الحلّ الذي حُجب به الحساب.
    PAYMENT_NOTICE_ATTACH_KEY,
    PAYMENT_NOTICE_FORMAT_KEY,
    PAYMENT_NOTICE_GRAY_THRESHOLD_KEY,
    "rest_days",
    # #280/ب: نظامُ الزبون لبند رسالته — يُقرأ في المسحة نفسها، فإضافةُ حقلٍ إلى
    # البند لا تكلّف استعلاماً لكل بند. **ولا يُخمَّن نظامٌ واحدٌ للمستلِم**:
    # رسالةُ شخصٍ قد تجمع بندَي زبونين بنظامين مختلفين.
    TAX_SYSTEM_KEY,
)


def _reminder_contacts(tenant, clients, reminder_types) -> dict[tuple[int, str], Any]:
    """المستلِمُ الفعليُّ لكل (زبون، نوع) — **استعلامان** لا استعلامان لكل زوج.

    نفسُ قاعدة `resolve_reminder_recipient`: التعيينُ إن وُجد، وإلا الرئيسية.
    """
    client_ids = [client.pk for client in clients]
    assigned = {
        (row.client_id, row.reminder_type): row.client_contact
        for row in (
            ClientReminderRecipient.objects
            .filter(
                tenant=tenant,
                client_id__in=client_ids,
                reminder_type__in=list(reminder_types),
            )
            .select_related("client_contact__contact")
        )
    }
    primary = {
        row.client_id: row
        for row in (
            ClientContact.objects
            .filter(tenant=tenant, client_id__in=client_ids, is_primary=True)
            .select_related("contact")
        )
    }
    contacts = {}
    for client_id in client_ids:
        for reminder_type in reminder_types:
            link = assigned.get((client_id, reminder_type)) or primary.get(client_id)
            contacts[(client_id, reminder_type)] = None if link is None else link.contact
    return contacts


def _reminder_log_day(row):
    """يومُ الصفّ — من لحظته المحلّية، فالإيقاعُ يُقاس بأيام العين لا بـUTC.

    والصفوفُ تصل قواميسَ من `.values()` لا كائنات (استعلامُ المسحة الواحد).
    """
    return timezone.localdate(row["created_at"])


def reminder_row_report_id(row):
    """رقمُ تقرير الدفتر الذي كُتب صفُّ السجلّ بشأنه — `None` لصفٍّ ليس بند رابط.

    بندُ رابط التقرير (#288/هـ) نوعُه `documents` ومفتاحُ عدّه (زبون، نوع، من، إلى)
    هو مفتاحُ «الأوراق الناقصة» نفسُه، فرقمُ التقرير في `subject` هو الفاصلُ بين
    العدّادين: مولّدُ الرابط يعدّ صفوفَه وحدها، ومولّدُ الأوراق يستثنيها.
    والصفوفُ تصل قواميسَ من `.values()` (انظر `_reminder_candidates`).
    """
    return (row.get("subject") or {}).get("client_book_report_id")


def reminder_template_bodies(tenant, reminder_type) -> dict[str, str]:
    """نصوصُ مكتبٍ لنوعٍ في لغاته — **استعلامٌ واحد** يُمرَّر لبناء الرسائل."""
    overrides = {
        row.language: row.body
        for row in ReminderTemplate.objects.filter(
            tenant=tenant, reminder_type=reminder_type,
        )
    }
    return {
        language: overrides.get(
            language, REMINDER_DEFAULT_TEXTS.get(reminder_type, {}).get(language, ""),
        )
        for language, _label in REMINDER_LANGUAGE_CHOICES
    }


def _reminder_candidates(
    tenant, clients, *, day, settings_by_client, reminder_type=None,
) -> list:
    """المستحقُّ لكل (زبون، نوع، فترة) — **كلفةٌ ثابتة** لا تكبر بعدد الزبائن.

    **ثلاثةُ مولّداتٍ في مسحةٍ واحدة** (#281): الأوراقُ الناقصة (هنا)، وتذكيرُ
    الموعد، و«موعد رسمي قريب» (في `appointments`) — كلُّها تُرجع
    `ReminderCandidate` فيمرّ الجميعُ في `ready_to_send_payload` بحواجزه نفسها:
    الموافقةُ ويومُ الراحة والعطلةُ والتأجيلُ والحدُّ الأقصى. فلا محرّكٌ موازٍ
    يفترق عن هذا عند أوّل تعديل.

    **والإعداداتُ تُمرَّر محلولةً** (`resolve_settings_for_clients`) لا تُقرأ هنا:
    «جاهز للإرسال» يحتاجها قبل الحساب لحجب يوم الراحة، فقراءتُها مرّتين كانت
    تضاعف الاستعلامات وإن اختلفت النتيجةُ بينهما وقع الحسابُ على غير ما حُجب به.

    والإيقاع: أوّلُ يومٍ = `period_end + start_days`، واليومُ التالي = **آخرُ
    صفٍّ صادر** (إرسالٌ أو تنحية) + `interval_days`، ولا تذكيرَ بعد `max` صفٍّ
    عدّاً صافياً. والصفوفُ المُبطَلة بـ`undo` لا تُعدّ (`reverted` في الاستعلام).
    """
    types = _GENERATED_REMINDER_TYPES
    if reminder_type is not None and _assert_reminder_type(reminder_type) not in types:
        return []
    clients = [client for client in clients if client.pk is not None]
    if not clients:
        return []
    contacts = _reminder_contacts(tenant, clients, types)

    #: الأوراقُ الناقصة وحدها: «وصلت» و«مش لازمة» خارجُ التذكير بطبيعتهما.
    rows = list(
        DocumentChecklistItem.objects
        .filter(
            client_id__in=[client.pk for client in clients],
            status__in=(DOCUMENT_STATUS_REQUIRED, DOCUMENT_STATUS_PARTIAL),
        )
        .values("client_id", "item_code", "name", "period_start", "period_end")
        .order_by("client_id", "period_start", "item_code"),
    )
    grouped: dict[tuple[int, Any, Any], dict] = {}
    for row in rows:
        key = (row["client_id"], row["period_start"], row["period_end"])
        bucket = grouped.setdefault(key, {"names": [], "codes": []})
        bucket["names"].append(row["name"])
        bucket["codes"].append(row["item_code"])

    #: التصحيحُ (`undo`) يشير إلى ما يُبطله — و`Exists` تُنقص المُبطَل من العدّ
    #: داخل الاستعلام نفسه فلا استعلامَ لكل صفّ.
    logs = list(
        ReminderLog.objects
        .filter(
            tenant=tenant,
            client_id__in=[client.pk for client in clients],
            reminder_type__in=types,
            kind__in=REMINDER_TIMER_KINDS,
        )
        .annotate(reverted=Exists(
            ReminderLog.objects.filter(reverts=OuterRef("pk")),
        ))
        .values("client_id", "reminder_type", "kind", "period_start", "period_end",
                "created_at", "reverted", "subject"),
    )
    by_pair: dict[tuple[int, str, Any, Any], list] = {}
    for row in logs:
        if row["reverted"]:
            continue
        key = (row["client_id"], row["reminder_type"], row["period_start"], row["period_end"])
        #: ويومُ الصفّ معه محسوباً: مولّدا #281 يقيسان **نافذةً** بأيّام الصفوف،
        #: و`localdate` مرّةً لكل صفٍّ أرخصُ من إعادتها في كل مولّد.
        by_pair.setdefault(key, []).append({**row, "day": _reminder_log_day(row)})
    #: العدُّ الصافي لكل بند — لمولّد الأوراق وحده: الإيقاعُ فيه عدُّ صفوفٍ لا
    #: نافذةُ أيام، ومولّدا #281 يقرآن `by_pair` بأيّامه. **وبلا صفوف بند رابط
    #: التقرير** (#288): مفتاحُها مفتاحُ الأوراق نفسُه، وعدّادُها في مولّده.
    counted_by_pair = {
        key: sum(
            1 for row in pair
            if row["kind"] in REMINDER_COUNTED_KINDS
            and reminder_row_report_id(row) is None
        )
        for key, pair in by_pair.items()
    }

    postponed = _reminder_postponed_pairs(tenant, clients, types, day)
    #: الفتراتُ مفهرسةٌ بزبونها: الحلقةُ لكل زبونٍ تقرأ فتراتِه وحدها، فلا
    #: مسحٌ كاملٌ لكل زبون (مكتبٌ بألف زبون لا يمرّ على جدول الأوراق مليون مرّة).
    periods_by_client: dict[int, list] = {}
    for (client_id, period_start, period_end), bucket in grouped.items():
        periods_by_client.setdefault(client_id, []).append(
            (period_start, period_end, bucket),
        )
    candidates = []
    for client in clients:
        resolved = settings_by_client[client.pk]
        enabled = resolved.get(REMINDER_TYPES_ENABLED_KEY) or []
        periods = periods_by_client.get(client.pk, ())
        # الأوراقُ وحدها في هذه الحلقة؛ والموعدُ والموعدُ الرسميُّ في
        # `appointments` — ودخولُهما هنا بنداً ثانياً يخنق هذا المسح.
        # وفلترُ الطلب يخصّها أيضاً: طلبُ نوعٍ آخر لا يعرض بندَ أوراق.
        if REMINDER_DOCUMENTS in enabled and reminder_type in (None, REMINDER_DOCUMENTS):
            for period_start, period_end, bucket in periods:
                pairs = [
                    row for row in by_pair.get(
                        (client.pk, REMINDER_DOCUMENTS, period_start, period_end), [],
                    )
                    if reminder_row_report_id(row) is None
                ]
                count = counted_by_pair.get(
                    (client.pk, REMINDER_DOCUMENTS, period_start, period_end), 0,
                )
                interval_days = resolved.get(DOCUMENTS_REMINDER_INTERVAL_DAYS_KEY) or 1
                start_days = resolved.get(DOCUMENTS_REMINDER_START_DAYS_KEY) or 0
                maximum = resolved.get(DOCUMENTS_REMINDER_MAX_KEY) or 1
                last_day = max((row["day"] for row in pairs), default=None)
                next_due = (
                    period_end + timedelta(days=start_days) if last_day is None
                    else last_day + timedelta(days=interval_days)
                )
                candidates.append(ReminderCandidate(
                    client=client,
                    reminder_type=REMINDER_DOCUMENTS,
                    period_start=period_start,
                    period_end=period_end,
                    missing=tuple(bucket["names"]),
                    missing_codes=tuple(bucket["codes"]),
                    count=count,
                    maximum=maximum,
                    interval_days=interval_days,
                    next_due=next_due,
                    contact=contacts.get((client.pk, REMINDER_DOCUMENTS)),
                    tax_system=resolved.get(TAX_SYSTEM_KEY),
                    due=day >= next_due,
                    exhausted=count >= maximum,
                    postponed=(client.pk, REMINDER_DOCUMENTS) in postponed,
                    render_due=day + timedelta(days=interval_days),
                ))
    appointments = _appointments_module()
    candidates.extend(appointments.appointment_reminder_candidates(
        tenant, clients,
        day=day,
        settings_by_client=settings_by_client,
        contacts=contacts,
        by_pair=by_pair,
        postponed_pairs=postponed,
        reminder_type=reminder_type,
    ))
    candidates.extend(appointments.deadline_reminder_candidates(
        tenant, clients,
        day=day,
        settings_by_client=settings_by_client,
        contacts=contacts,
        by_pair=by_pair,
        missing_by_period=grouped,
        postponed_pairs=postponed,
        reminder_type=reminder_type,
    ))
    # #283/ب: إشعارُ القبض — مولّدُه في `payments` (مالُ الدفعات هناك)، ويمرّ
    # هنا فيدخل بحواجز `ready_to_send_payload` نفسها بلا محرّكٍ موازٍ.
    candidates.extend(_payments_module().fee_receipt_reminder_candidates(
        tenant, clients,
        day=day,
        settings_by_client=settings_by_client,
        contacts=contacts,
        by_pair=by_pair,
        postponed_pairs=postponed,
        reminder_type=reminder_type,
    ))
    # #282/أ٢: «اللي عليه» من فاتورةٍ صادرةٍ لم تُلغَ — مقدارُها واستحقاقُها بعد
    # سبعة أيام. مولّدٌ ثالثٌ يُرجع `ReminderCandidate` نفسه، فيمرّ في الحواجز
    # كلّها أدناه (الإذنُ ويومُ الراحة والعطلةُ والتأجيلُ والسقف) بلا استثناء.
    candidates.extend(_fee_invoices_module().invoice_reminder_candidates(
        tenant, clients,
        day=day,
        settings_by_client=settings_by_client,
        contacts=contacts,
        by_pair=by_pair,
        postponed_pairs=postponed,
        reminder_type=reminder_type,
    ))
    # #283/ج: «اللي عليه» بعد الاستحقاق — خيطٌ لكل زبونٍ من استحقاق آخر ورقةٍ
    # صادرة، ودرجتان (3 ثم 7) بسقف اثنتين من السجلّ. مولّدٌ رابعٌ يُرجع
    # `ReminderCandidate` نفسه فيمرّ في الحواجز كلّها بلا محرّكٍ موازٍ.
    candidates.extend(_payments_module().balance_reminder_candidates(
        tenant, clients,
        day=day,
        settings_by_client=settings_by_client,
        contacts=contacts,
        by_pair=by_pair,
        postponed_pairs=postponed,
        reminder_type=reminder_type,
    ))
    # #283/ج: كشفُ أوّل الشهر — بندٌ لكل زبونٍ عليه رصيد. والدَّمجُ مع بندٍ آخر في
    # اليوم نفسه يقع **بعد الحواجز** (`_with_monthly_statements`) كي لا يضيع
    # الكشفُ مع بندٍ حجبه يومُ راحةٍ أو انتهى سقفُه.
    candidates.extend(_payments_module().statement_reminder_candidates(
        tenant, clients,
        day=day,
        settings_by_client=settings_by_client,
        contacts=contacts,
        by_pair=by_pair,
        postponed_pairs=postponed,
        reminder_type=reminder_type,
    ))
    # #288/هـ: رابطُ تقريرِ دفتر الزبون — صفٌّ أُنشئ في `ClientBookReport` ولم
    # يُرسل. بندٌ خامسٌ يُرجع `ReminderCandidate` نفسَه فيمرّ في الحواجز كلّها
    # بلا استثناء، فتقول الشاشةُ «أرسِله» لرابطٍ تعرف أنّ له صفّاً.
    candidates.extend(_book_exports_module().client_book_report_reminder_candidates(
        tenant, clients,
        day=day,
        settings_by_client=settings_by_client,
        contacts=contacts,
        by_pair=by_pair,
        postponed_pairs=postponed,
        reminder_type=reminder_type,
    ))
    return candidates


def day_key_blocked(day, rest_days) -> bool:
    """هل اليومُ عطلةٌ لهذا الزبون؟ — من `rest_days` المحلولة وحدها."""
    return deadlines.weekday_key(day) in set(rest_days or ())


def _reminder_postponed_pairs(tenant, clients, reminder_types, day) -> set[tuple[int, str]]:
    """أزواجٌ مؤجَّلةٌ **يومَ القراءة** — أحدثُ صفٍّ لكل (زبون، نوع) هو الساري."""
    latest: dict[tuple[int, str], Any] = {}
    for row in (
        ReminderPostpone.objects
        .filter(
            tenant=tenant,
            client_id__in=[client.pk for client in clients],
            reminder_type__in=list(reminder_types),
        )
        .order_by("created_at", "id")
        .values("client_id", "reminder_type", "until")
    ):
        latest[(row["client_id"], row["reminder_type"])] = row["until"]
    return {
        key for key, until in latest.items()
        if until is not None and day < until
    }


def office_is_on_holiday(tenant, day) -> bool:
    """عطلةُ مكتبٍ في يومٍ بعينه — **قائمةٌ يكتبها المكتب** لا تقويمٌ مخترَع."""
    return OfficeHoliday.objects.filter(tenant=tenant, date=day).exists()


def _reminder_item_payload(candidate) -> dict:
    """بندٌ واحدٌ في رسالةٍ — بكلّ مفتاحٍ يحتاجه فعلُ الإرسال بعده.

    **ونظامُ الزبون الضريبيُّ في البند لا في المستلِم** (#280/ب): شخصٌ واحدٌ قد
    يكون مستلِماً لزبونين بنظامين مختلفين، فالرابطُ يُبنى من نظام صاحب البند —
    وواجهةُ «جاهز للإرسال» تُمرّره حين تتفق البنودُ عليه وحده.
    """
    return {
        "client_id": candidate.client.pk,
        "client_name": candidate.client.name,
        "tax_system": candidate.tax_system,
        "reminder_type": candidate.reminder_type,
        "reminder_type_label": REMINDER_TYPE_LABELS.get(candidate.reminder_type, ""),
        "badge": candidate.badge,
        "period_start": candidate.period_start.isoformat(),
        "period_end": candidate.period_end.isoformat(),
        "period_label": candidate.period_text or deadlines.period_label(
            candidate.period_start, candidate.period_end,
        ),
        "missing_list": list(candidate.missing),
        "missing_codes": list(candidate.missing_codes),
        "step": candidate.count + 1,
        "max": candidate.maximum,
        "due_date": candidate.next_due.isoformat(),
        # #285: الإشعارُ المركَّبُ على البند. مبالغُه **نصوصٌ مصيغة** لا `Decimal`
        # (قاموسٌ خام يمرّ مع DRF مائعاً)، وهي مكشوفةٌ كما في نصّ الرسالة نفسها:
        # الإشعارُ نصُّه للزبون، فقناعُ البند وحده يُخفي عن الموظف ما يقرؤه من
        # يُرسِل إليه — والقناعُ يبقى حيث كان على صفوف الجداول والحمولات.
        "notice": _appointments_module().payment_notice_item(candidate.notice),
        # #283/ب: تفصيلُ إشعار القبض — أرقامٌ مصيغةٌ كما في `notice` (قاموسٌ خام
        # يمرّ مع DRF مائعاً). ويبقى المفتاحُ موجوداً بقيمة `None` لغير النوع.
        "receipt": candidate.receipt,
        # #282/أ٢: بندُ الفاتورة — نصوصٌ مصيغةٌ ورابطُ ورقتها (يُركَّب بعد
        # الحواجز كالإشعار)، وبلا فاتورةٍ يخرج `None` فيبقى شكلُ البند ثابتاً.
        "invoice": _fee_invoices_module().invoice_item(candidate.invoice),
        # #283/ج: كشفُ الشهر — أرقامُه من `statement_payload` بعد الحواجز، و`None`
        # لبندٍ ليس كشفاً فيبقى شكلُ البند ثابتاً على كلّ نوع.
        "statement": candidate.statement,
        # #288/هـ: رابطُ تقرير الدفتر — عنوانُه وفترتُه ورابطُه (يُركَّب بعد
        # الحواجز). و`None` لبندٍ ليس رابطَ تقرير فيبقى شكلُ البند ثابتاً.
        "client_book_report": _book_exports_module().client_book_report_item(
            candidate.client_book_report,
        ),
        "subject": {"document_item_codes": list(candidate.missing_codes)},
    }


def _reminder_render_values(tenant, candidate, *, language="") -> dict:
    """قيمُ الرموز الستّة لبند — **و`{due_date}` يخصّ نوعَه**.

    للأوراق هو يومُ التذكير **القادم** (وكان يُحسب `day + interval_days` هنا
    لأن `next_due` ماضٍ بيقين بعد يوم راحةٍ أو عطلة)، ولموعد التقديم هو تاريخُ
    تقديمه، ولموعد الزبون تاريخُ موعده. واليومُ المحسوبُ في المولّد
    (`render_due`) لا يُعاد بناؤه هنا.

    **و`{amount}` مبلغُ الفترة المنسَّق** من `candidate.amount` (بخانتين كسائر
    مبالغ الموديول) لا فراغاً دائماً كما كان، و`{missing_list}` أسماءُ الناقص.
    والقيمةُ الغائبةُ تُنطق `REMINDER_ABSENT_TEXT` بلغة المستلِم: نصٌّ مسطَّحٌ بلا
    شرطٍ لا يستطيع حذف عنوانٍ من سطره، فكلمةُ «لا شيء» تُغلق الجملةَ في الحالات
    الثلاث (أوراقٌ وحدها · مبلغٌ وحده · الاثنان) ولا تُبقي كلمةً معلَّقة.
    """
    absent = reminder_absent_text(language)
    return {
        "client_name": candidate.client.name,
        "period": candidate.period_text or deadlines.period_label(
            candidate.period_start, candidate.period_end,
        ),
        "due_date": (candidate.render_due or candidate.next_due).strftime("%d/%m/%Y"),
        "amount": absent if candidate.amount is None else f"{candidate.amount:.2f}",
        "missing_list": "، ".join(candidate.missing) or absent,
        "office_name": tenant.CompanyName,
    }


def _reminder_message(tenant, contact, candidates, *, bodies_by_type) -> dict:
    """رسالةٌ واحدةٌ لشخص: بنودُها ونصُّها بلغته هو — **ولكلّ بندٍ نصُّ نوعه**.

    رسالةٌ قد تجمع بندَي نوعين (أوراقٌ ناقصة وموعدٌ قريب) لشخصٍ واحد، فيُقرأ لكل
    بندٍ نصُّ نوعه من مكتبه — لا نصُّ النوع الأول على الجميع.

    **وإشعارُ الدفع نصٌّ ملحَقٌ ببند «موعد رسمي قريب»** (#285): يُركَّب معه في
    `body` بعد نصّ نوعه، ولا نوعَ تذكيرٍ خامس ولا رمزاً من `REMINDER_PLACEHOLDERS`
    جديد — الإشعارُ يبنيه الخادم من بيانات الزبون، لا يكتبه المكتب في قالب.
    وبندٌ بلا إشعار (`notice is None`) يخرج بنصّه وحده كما كان.
    """
    appointments = _appointments_module()
    parts = []
    for candidate in candidates:
        # #288/هـ: بندُ رابط التقرير **نصُّه سطرُه وحده**. ونصُّ نوع «الأوراق»
        # يتحدّث عن أوراقٍ ناقصةٍ ننتظرها من الزبون، ورابطُ تقريرٍ ورقةٌ تُسلَّم
        # له — فتقديمُه كان يقول «ناقصنا منك: ولا شي» ثم يعطي رابطاً.
        if candidate.client_book_report is None:
            parts.append(render_reminder_body(
                bodies_by_type.get(candidate.reminder_type, {}).get(contact.language, ""),
                _reminder_render_values(tenant, candidate, language=contact.language),
            ))
        if candidate.notice is not None:
            parts.append(appointments.payment_notice_text(candidate.notice))
        # #283/ب: سطرُ إشعار القبض بعد نصّه — رقمُ الإشعار والمبلغ والباقي.
        if candidate.detail:
            parts.append(candidate.detail)
        # #282/أ٢: سطرُ الفاتورة بعد نصّ نوعه كالإشعار — رقمٌ ومبلغٌ واستحقاقٌ
        # ورابط، ولا رمزَ جديداً في قوالب المكتب.
        if candidate.invoice is not None:
            parts.append(_fee_invoices_module().invoice_text(candidate.invoice))
        # #283/ج: سطرُ الكشف الشهريّ بعد الإشعار — أرقامٌ من الورقة نفسها.
        if candidate.statement is not None:
            parts.append(_payments_module().statement_reminder_text(
                candidate.statement, language=contact.language,
            ))
        # #288/هـ: سطرُ رابط التقرير بعد نصّ نوعه — عنوانٌ وفترةٌ ورابط. ولا
        # مبلغَ فيه: الرابطُ يُفتح، والقناعُ يحرس ما فيه لا ما يُقال عنه.
        if candidate.client_book_report is not None:
            parts.append(_book_exports_module().client_book_report_text(
                candidate.client_book_report,
            ))
    body = "\n\n".join(parts)
    return {
        "recipient": {
            "contact_id": contact.pk,
            "name": contact.name,
            "phone": contact.phone,
            "has_phone": bool(contact.phone),
            "language": contact.language,
            "language_label": dict(Contact.LANGUAGE_CHOICES).get(contact.language, ""),
        },
        "items": [_reminder_item_payload(candidate) for candidate in candidates],
        "body": body,
    }


def _with_payment_notices(tenant, candidates, settings_by_client, *, user=None):
    """يُركّب «إشعار الدفع» على بنود «موعد رسمي قريب»، ويترك كلَّ نوعٍ آخر كما هو.

    **بعد الحواجز كلّها** لا قبلها: الإرفاقُ يقرأ إعدادَ **صاحب البند** (د6)،
    ورابطُ الورقة لا يُنشَأ لبندٍ لن يُرسَل (يومُ راحةٍ أو إذنٌ مسحوب). وكلُّ
    الظهور التالي يقرأ النسخةَ المجمَّدة نفسها، فلا حسابَ ثانٍ في العرض.

    **ومفتاحُ الإشعار (زبون، تاريخُ الاستحقاق) لا (زبون، بند)**: بندان لفترتين
    يستحقّان في يومٍ واحد — ربعيّةٌ وشهريّةٌ في 15 — كان الإشعارُ يُركَّب على كلٍّ
    منهما. والرسالةُ تُجمع للمستلِم، فتخرج بعنوانه ومجموعه **مرّتين**، و`items[]`
    بإشعارين متطابقين. فيُركَّب على **أوّل** بندٍ لكلّ مفتاحٍ وحده، والباقي
    `notice=None` — والبندُ نفسُه باقٍ بنصّه.

    **والمجموعةُ تُبنى دفعةً**: استعلامُ التزاماتٍ واحدٌ لكل الأزواج، واستعلامٌ
    واحدٌ للروابط الحيّة — لا ثلاثةُ استعلاماتٍ لكلّ بند.
    """
    first_of_key: dict[tuple[int, object], int] = {}
    for index, candidate in enumerate(candidates):
        if candidate.reminder_type != REMINDER_DEADLINE:
            continue
        first_of_key.setdefault((candidate.client.pk, candidate.render_due), index)
    if not first_of_key:
        return candidates
    notices = _appointments_module().payment_notice_attachments(
        tenant,
        list(first_of_key),
        settings_by_client=settings_by_client,
        user=user,
    )
    attached = list(candidates)
    for key, index in first_of_key.items():
        notice = notices.get(key)
        if notice is not None:
            attached[index] = replace(attached[index], notice=notice)
    return attached


def can_share_payment_notice(tenant, user) -> bool:
    """هل يملك هذا العضو إنشاءَ رابطٍ عامٍّ للإشعار؟ — صلاحيةُ نوع المستند نفسها.

    الرابطُ يُنشَأ في **مسار قراءة** («جاهز للإرسال»)، ومسارُ القراءة يفتحه من لا
    يملك المشاركة أيضاً. بلا هذا الحارس كان عضوٌ للقراءة يُنشئ — بفتح الشاشة —
    صفَّ `DocumentShare` حيّاً وأثراً في `ActivityLog` بمبالغ زبون، وهو فعلٌ
    تمنعه الصلاحية في مسار الكتابة. فمن لا يملكها يقرأ الإشعار **نصّاً** ولا
    يُنشَأ له رابط (انظر `payment_notice_attachments`).
    """
    if user is None:
        return False
    return user_has_perm(user, tenant, OFFICE_CLIENTS_WRITE_KEY)


def _with_monthly_statements(tenant, candidates, *, day):
    """يُدخل الكشفَ الشهريّ في **بندٍ واحدٍ لكل زبون** — بعد الحواجز كلّها.

    **والدمجُ قرارٌ لا صدفة**: كشفُ أوّل الشهر يخصّ الزبون نفسَه الذي قد يكون له
    في اليوم نفسه بندُ فاتورةٍ أو أوراق؛ ورسالتان بمفتاحين لبندٍ واحد تُقرأان
    إلحاحاً ويُرسَل الكشفُ مرّتين. فيُدمج نصُّه في أوّل بندٍ باقٍ للزبون،
    و**بندُ «اللي عليه» يُقدَّم** لأن الكشفَ امتدادُ رسالة الفاتورة في الشهر نفسه.
    وبلا بندٍ آخر يبقى الكشفُ بنداً مستقلاً بمفتاحه الشهريّ.

    **والكلفةُ على قدر المرسَل**: أرقامُ الكشف (`statement_payload`) تُقرأ هنا
    لبندٍ نجا من الحواجز وحده، لا لبندٍ حجبه يومُ راحةٍ أو انتهى سقفُه.
    """
    if not any(candidate.statement is not None for candidate in candidates):
        return candidates
    slots = list(candidates)
    for index, candidate in enumerate(slots):
        if candidate.statement is None:
            continue
        targets = [
            position
            for position, other in enumerate(slots)
            if position != index and other.client.pk == candidate.client.pk
        ]
        if not targets:
            continue
        host = next(
            (
                position for position in targets
                if slots[position].reminder_type == REMINDER_BALANCE
            ),
            targets[0],
        )
        slots[host] = replace(slots[host], statement=slots[index].statement)
        slots[index] = None
    payloads: dict[int, dict] = {}
    rows = []
    for candidate in slots:
        if candidate is None:
            continue
        if candidate.statement is not None:
            payloads.setdefault(
                candidate.client.pk,
                _payments_module().statement_reminder_payload(
                    tenant, candidate.client, day=day,
                ),
            )
            candidate = replace(
                candidate, statement=payloads[candidate.client.pk],
            )
        rows.append(candidate)
    return rows


def ready_to_send_payload(
    tenant, *, user, day, reminder_type=None, assignee=None,
) -> dict:
    """«جاهز للإرسال»: رسالةٌ واحدةٌ لكل شخصٍ في اليوم — لا لكل زبون.

    **التجميعُ على المستلِم** لا على الزبون: شخصٌ مستلِمٌ لزبونين يأخذ رسالةً
    واحدةً فيهما (وكانت رسالتان تُقرأان إلحاحاً وتُرسَلان مرّتين). ومفتاحُ
    `reminder_merge_daily` يقلبها إلى رسالةٍ لكل بند لمن يريد فصلَها.

    **وكلُّ حاجبٍ يُطبَّق هنا** لا في الحساب: يومُ راحة الزبون، وعطلةُ المكتب،
    وتأجيلُ الزوج، ورفضُ الإذن. فالتذكيرُ لا يُلغى بحاجز — يظهر في أوّل يومٍ
    مسموح، لأن الحسابَ من السجلّ لا من صفٍّ محفوظ.
    """
    queryset = (
        visible_clients(tenant, user)
        .filter(status=OfficeClient.STATUS_ACTIVE)
        .select_related("responsible")
        .order_by("id")
    )
    if assignee is not None:
        queryset = queryset.filter(responsible_id=assignee)
    clients = list(queryset)
    merge_daily = resolve_setting(tenant, REMINDER_MERGE_DAILY_KEY)
    payload = {
        "day": day.isoformat(),
        "merge_daily": bool(merge_daily),
        "reminder_type": reminder_type,
        "messages": [],
        "placeholders": list(REMINDER_PLACEHOLDERS),
    }
    if not clients or office_is_on_holiday(tenant, day):
        return payload
    # مرّةٌ واحدةٌ للحمولة كلِّها: الحسابُ يحتاجها ليحجب يومَ الراحة، وبناءُ
    # الرسائل يحتاجها لتاريخ الـ`{due_date}` — فتُقرأ هنا وتُمرَّر.
    settings_by_client = resolve_settings_for_clients(
        tenant, _REMINDER_CLIENT_KEYS, clients,
    )
    candidates = [
        candidate for candidate in _reminder_candidates(
            tenant, clients, day=day,
            settings_by_client=settings_by_client,
            reminder_type=reminder_type,
        )
        if candidate.due
        and not candidate.exhausted
        and not candidate.postponed
        and candidate.contact is not None
        and candidate.contact.allows_reminder(candidate.reminder_type)
        and not day_key_blocked(day, settings_by_client[candidate.client.pk].get("rest_days"))
    ]
    if not candidates:
        return payload
    # #283/ج: الكشفُ الشهريّ يُدمج في بندٍ واحدٍ لكل زبون **بعد الحواجز** — فلا
    # يُنشَأ كشفٌ لبندٍ حجبه يومُ راحةٍ، ولا يضيع كشفُ زبونٍ حُجِب بندُه الآخر.
    candidates = _with_monthly_statements(tenant, candidates, day=day)
    # #285: الإشعارُ يُركَّب هنا — بين الحاجز الأخير وبناء الرسالة — فلا رابطَ
    # يُنشَأ (ولا حسابَ سطرٍ) لبندٍ خارج «جاهز للإرسال». ودفعةً واحدة بمفتاح
    # (زبون، تاريخ) لا بنداً بنداً، فلا عملَ مكرَّرٌ ولا استعلامَ لكلّ زبون.
    candidates = _with_payment_notices(
        tenant, candidates, settings_by_client, user=user,
    )
    # #282/أ٢: رابطُ ورقة الفاتورة — بعد الحواجز كلّها كالإشعار، ولمن يملك
    # مشاركةَ النوع وحده (لا صفَّ مشاركةٍ من مسار قراءةٍ لعضوٍ للقراءة).
    candidates = _fee_invoices_module().attach_invoice_links(
        tenant, candidates, user=user,
    )
    # #288/هـ: رابطُ تقرير الدفتر — بعد الحواجز كلّها كالإشعار والفاتورة، ولمن
    # يرى المبالغ ويكتب: الصفحةُ العامة تُبنى بلا قناع، فمن لا يرى رقماً لا
    # يُعطى عنواناً يفتحه. والبندُ يبقى — عنوانُ التقرير ليس مبلغاً.
    candidates = _book_exports_module().attach_client_book_report_links(
        tenant, candidates, user=user,
    )
    # النصوصُ تُقرأ **مرّةً للنوع** لا مرّةً لكل رسالة: خمسةُ زبائن لا تكلّف
    # خمسَ قراءاتٍ لمكتبٍ واحدٍ في يوم. والأنواعُ من البنود المحسوبة وحدها — فلا
    # استعلامَ لنوعٍ لم يظهر، والرسالةُ المجمَّعةُ تأخذ نصَّ كلّ بندٍ بنوعه.
    bodies_by_type = {
        current_type: reminder_template_bodies(tenant, current_type)
        for current_type in sorted({candidate.reminder_type for candidate in candidates})
    }
    grouped: dict[int, list] = {}
    for candidate in candidates:
        grouped.setdefault(candidate.contact.pk, []).append(candidate)
    messages = []
    for contact_id in sorted(grouped):
        group = grouped[contact_id]
        if merge_daily:
            messages.append(_reminder_message(
                tenant, group[0].contact, group, bodies_by_type=bodies_by_type,
            ))
        else:
            messages.extend(
                _reminder_message(
                    tenant, candidate.contact, [candidate],
                    bodies_by_type=bodies_by_type,
                )
                for candidate in group
            )
    payload["messages"] = messages
    return payload
