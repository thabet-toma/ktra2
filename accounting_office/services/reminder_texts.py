"""نصوص التذكيرات: الموافقات والقوالب وأسماء الغائب و`render_reminder_body`."""
import re

from django.core.exceptions import ValidationError
from django.utils import timezone

from accounting_office.models import (
    CONSENT_CHANNEL_LABELS,
    REMINDER_DEFAULT_TEXTS,
    REMINDER_LANGUAGE_CHOICES,
    REMINDER_LANGUAGES,
    REMINDER_PLACEHOLDERS,
    REMINDER_TYPE_CHOICES,
    REMINDER_TYPE_LABELS,
    REMINDER_TYPES,
    Contact,
    ReminderTemplate,
)

from .office_settings import (
    resolve_setting,
    REMINDER_DEFAULT_CONSENT_TYPES_KEY,
)
from .foundation import user_display_name

# ── الموافقة على التذكير (#280/D2) ──────────────────────────────────────────
def _clean_consent_types(types) -> list[str]:
    if types is None:
        return []
    if not isinstance(types, (list, tuple)):
        raise ValidationError({"types": "الأنواع تُرسَل قائمةً."})
    clean = list(types)
    for reminder_type in clean:
        if reminder_type not in REMINDER_TYPES:
            raise ValidationError({
                "types": f"نوع تذكير غير معروف: {reminder_type}.",
            })
    return [key for key in REMINDER_TYPES if key in set(clean)]


def _clean_consent_channel(channel) -> str:
    value = (channel or "").strip()
    if value and value not in CONSENT_CHANNEL_LABELS:
        raise ValidationError({
            "channel": f"قناةُ إذنٍ غير معروفة: {value}.",
        })
    return value


def set_contact_consent(
    contact, *, consent, types=None, channel="", actor, day=None,
) -> Contact:
    """يُسجَّل الإذنُ بالتاريخ والطريق — والسحبُ لا يمحو الإذن.

    الإذن: `consent_on` و`consent_channel` ويُمسح أثرُ السحب. والسحبُ:
    `consent_withdrawn_on` و`consent_withdrawn_by` ويبقى تاريخُ الإذن قارئاً.
    و`types=None` في الإذن يعني «أبقِ الأنواع الحالية» — تعديلُ القناة وحدها
    لا يُعيد كتابة ما وافق عليه.
    """
    day = day or timezone.localdate()
    clean_types = _clean_consent_types(types)
    clean_channel = _clean_consent_channel(channel)
    fields = ["reminders_consent", "updated_at"]
    if consent:
        contact.reminders_consent = True
        if types is not None:
            contact.consent_types = clean_types
        elif not contact.consent_types:
            contact.consent_types = resolve_setting(
                contact.tenant, REMINDER_DEFAULT_CONSENT_TYPES_KEY,
            ) or []
        contact.consent_on = day
        contact.consent_channel = clean_channel
        contact.consent_withdrawn_on = None
        contact.consent_withdrawn_by = None
        fields += [
            "consent_types", "consent_on", "consent_channel",
            "consent_withdrawn_on", "consent_withdrawn_by",
        ]
    else:
        contact.reminders_consent = False
        contact.consent_withdrawn_on = day
        contact.consent_withdrawn_by = actor
        fields += ["consent_withdrawn_on", "consent_withdrawn_by"]
    contact.save(update_fields=fields)
    return contact


def contact_consent_payload(contact) -> dict:
    """جوابُ «بتحب نذكّرك؟» كما يُعرض ويُعدَّل — مسمّىً لا أرقاماً."""
    return {
        "contact_id": contact.pk,
        "name": contact.name,
        "reminders_consent": contact.reminders_consent,
        "consent_types": list(contact.consent_types or []),
        "consent_types_labels": [
            REMINDER_TYPE_LABELS[key]
            for key in (contact.consent_types or [])
            if key in REMINDER_TYPE_LABELS
        ],
        "consent_on": None if contact.consent_on is None else contact.consent_on.isoformat(),
        "consent_channel": contact.consent_channel,
        "consent_channel_label": CONSENT_CHANNEL_LABELS.get(contact.consent_channel, ""),
        "consent_withdrawn_on": (
            None if contact.consent_withdrawn_on is None
            else contact.consent_withdrawn_on.isoformat()
        ),
        "consent_withdrawn_by": (
            None if contact.consent_withdrawn_by_id is None
            else {
                "id": contact.consent_withdrawn_by_id,
                "name": user_display_name(contact.consent_withdrawn_by),
            }
        ),
        "type_choices": [
            {"value": key, "label": label} for key, label in REMINDER_TYPE_CHOICES
        ],
        "channel_choices": [
            {"value": key, "label": label}
            for key, label in sorted(CONSENT_CHANNEL_LABELS.items())
        ],
    }


def create_contact(tenant, *, name, phone="", language="ar") -> Contact:
    """جهةٌ جديدة **بأنواع الإذن الافتراضية للمكتب** — لا بقائمةٍ في الكود.

    تُقرأ مرّةً هنا عند الإنشاء وتُنسَخ على الصفّ؛ تغييرُ الإعداد بعدها لا يعيد
    كتابة مَن أذن قبله (الإذنُ فعلُ شخصٍ بتاريخه لا قيمةَ إعدادٍ تتبدّل).
    """
    if language not in dict(Contact.LANGUAGE_CHOICES):
        raise ValidationError({"language": "لغة غير معروفة."})
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValidationError({"name": "الاسم مطلوب."})
    return Contact.objects.create(
        tenant=tenant,
        name=clean_name,
        phone=(phone or "").strip(),
        language=language,
        consent_types=resolve_setting(tenant, REMINDER_DEFAULT_CONSENT_TYPES_KEY) or [],
    )


# ── النصوص: الافتراضي في الكود وبديلُ المكتب (#280/D3) ───────────────────────
#: كلمةُ «لا شيء» بلغة المستلِم — تُوضع مكان قيمةٍ غائبة (`{amount}` بلا مبلغ،
#: `{missing_list}` بلا أوراقٍ ناقصة) في نصٍّ مسطَّحٍ لا يحذف عنوانه: بدونها يبقى
#: العنوانُ معلَّقاً («أوراق ناقصة: ») أو يظهر فراغٌ مزدوج.
REMINDER_ABSENT_TEXT: dict[str, str] = {"ar": "ولا شي", "he": "אין"}


def reminder_absent_text(language) -> str:
    """«لا شيء» بلغة المستلِم — **عُرفٌ واحدٌ لكل نوع** (أوراقٌ وموعدٌ ورسميّ).

    العربيةُ احتياطاً: لغةٌ خارج الاثنتين كانت تُعيد عنواناً بلا قيمةٍ (وكانت
    العناوينُ المعلَّقة هي العلّةَ التي أُعيدت الصياغةُ من أجلها).
    """
    return REMINDER_ABSENT_TEXT.get(language) or REMINDER_ABSENT_TEXT["ar"]


def render_reminder_body(body, values) -> str:
    """يستبدل الرموزَ المعروفة ويترك ما سواها كما هو (بلا `str.format`).

    **`str.format` ممنوع على نصٍّ يكتبه المستخدم**: قوسٌ واحدٌ زائد يُسقط الطلب
    500، و`{0}` أو `{office_name!r}` بابٌ لقراءة ما لا يُقصد. فالاستبدالُ هنا
    `str.replace` على الستّة المعتمدة وحدها، وما ليس منها يبقى نصّاً حرفياً.
    """
    rendered = body or ""
    for placeholder in REMINDER_PLACEHOLDERS:
        rendered = rendered.replace(
            "{" + placeholder + "}", str(values.get(placeholder, "") or ""),
        )
    return rendered


def validate_reminder_body(body) -> str:
    """نصُّ قالبٍ صالح: غيرُ فارغٍ، وكلُّ `{…}` فيه من الستّة المعتمدة.

    والرفضُ يسمّي الرمزَ المجهول — «نصٌّ غير صالح» لا تدلّ كاتبَه على خطئه.
    """
    text = (body or "").strip()
    if not text:
        raise ValidationError({"body": "نصُّ التذكير مطلوب."})
    for match in re.finditer(r"\{([^{}]*)\}", text):
        if match.group(1) not in REMINDER_PLACEHOLDERS:
            raise ValidationError({
                "body": f"رمزٌ غير معروف في النص: {{{match.group(1)}}}.",
            })
    return text


def _assert_reminder_type(reminder_type) -> str:
    if reminder_type not in REMINDER_TYPES:
        raise ValidationError({"reminder_type": "نوع تذكير غير معروف."})
    return reminder_type


def _assert_reminder_language(language) -> str:
    if language not in REMINDER_LANGUAGES:
        raise ValidationError({"language": "لغة تذكير غير معروفة."})
    return language


def reminder_templates_payload(tenant) -> dict:
    """كلُّ نوعٍ في كل لغة: النصَّ الفعليَّ والافتراضيَّ وعلمَ التخصيص.

    صفٌّ واحدٌ لكل زوج (نوع × لغة) — والواجهةُ تعرضها شبكةً بلا حسابٍ فيها.
    والقائمةُ تُقرأ لكل عضوٍ: معرفةُ ما سيُرسَل ليست صلاحيةَ إعدادات.
    """
    overrides = {
        (row.reminder_type, row.language): row
        for row in ReminderTemplate.objects.filter(tenant=tenant)
    }
    rows = []
    for reminder_type, type_label in REMINDER_TYPE_CHOICES:
        for language, language_label in REMINDER_LANGUAGE_CHOICES:
            override = overrides.get((reminder_type, language))
            default_body = REMINDER_DEFAULT_TEXTS.get(reminder_type, {}).get(language, "")
            rows.append({
                "reminder_type": reminder_type,
                "reminder_type_label": type_label,
                "language": language,
                "language_label": language_label,
                "body": override.body if override is not None else default_body,
                "default_body": default_body,
                "is_custom": override is not None,
                "updated_at": (
                    None if override is None else override.updated_at.isoformat()
                ),
                "updated_by": (
                    None if override is None or override.updated_by_id is None
                    else user_display_name(override.updated_by)
                ),
            })
    return {"placeholders": list(REMINDER_PLACEHOLDERS), "rows": rows}


def set_reminder_template(
    tenant, *, reminder_type, language, body, actor,
) -> ReminderTemplate:
    """بديلُ المكتب — يُتحقَّق نصُّه ثم يُكتب صفّاً واحداً لكل (نوع، لغة)."""
    _assert_reminder_type(reminder_type)
    _assert_reminder_language(language)
    clean_body = validate_reminder_body(body)
    row, _created = ReminderTemplate.objects.update_or_create(
        tenant=tenant,
        reminder_type=reminder_type,
        language=language,
        defaults={"body": clean_body, "updated_by": actor},
    )
    return row


def reset_reminder_template(tenant, *, reminder_type, language) -> None:
    """«ارجع للافتراضي» = **حذفُ البديل** لا كتابةُ الافتراضيِّ مكانه."""
    _assert_reminder_type(reminder_type)
    _assert_reminder_language(language)
    ReminderTemplate.objects.filter(
        tenant=tenant, reminder_type=reminder_type, language=language,
    ).delete()
