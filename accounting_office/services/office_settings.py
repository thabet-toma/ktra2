"""خدمات مكتب المحاسبة — المحلّل الواحد، ودورة حياة الزبون، والجهات.

**المحلّل هو القانون:** `resolve_setting` يقرأ بالترتيب
**تخصيص الشغلة ← تخصيص الزبون ← قيمة المكتب ← الافتراضي**، ويرفض مستوىً غير
مسموحٍ للمفتاح. ولا كود خارج هذا الملفّ يقرأ `OfficeSettingValue` أو
`ClientSettingOverride` — النسخةُ الثانية من الترتيب تفترق عن الأولى بصمت.

**والكتابة تُتحقَّق قبلها**: كل ضبطٍ يمرّ بـ`settings_registry.validate_value`
(نوعُ الإعداد ومُتحقِّقه)، فيستحيل أن يدخل الجدولَ ما لا يعرفه السجلّ.
"""
import copy

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count

from accounting_office import settings_registry
from accounting_office.models import (
    TAX_SYSTEM_CHOICES,
    ClientSettingOverride,
    OfficeClient,
    OfficeSettingValue,
    TaxCard,
    tax_card_choices,
)

from .foundation import (
    TAX_SYSTEM_KEY,
    SOURCE_ITEM,
    SOURCE_CLIENT,
    SOURCE_OFFICE,
    SOURCE_DEFAULT,
    NOT_CHOSEN_LABEL,
    NO_REST_DAYS_LABEL,
    visible_clients,
    assert_client_of_tenant,
)

# ── الأتعاب: مفاتيحُ الإعداد وحارسا الاختيار (#282) ──────────────────────────
#
# **الطريقةُ إعدادٌ والاعتمادُ إعدادٌ مقفل** — والمفاتيحُ هنا قبل قسم التذكيرات
# لأن `LOCKED_SETTING_MESSAGES` يُبنى عند الاستيراد، فيحتاج مفتاحَه معرَّفاً.
FEE_METHOD_KEY = "fee_method"
FEE_AUTO_APPROVE_KEY = "fee_auto_approve"

# ── التشغيل والنسخ (#290): مفاتيحُ مجموعةٍ ثابتةٍ هنا لا نصوصاً في الكود ──────
#
# المفتاحان الأوّلان **مقفلان مطفأين** (`settings_registry.LOCKED_SETTING_NOTE`)
# وتذكيرُ النسخة مفتوحٌ شهريٌّ افتراضاً. وثوابتُها هنا لا في `office_exports`:
# حارسُ القفل يُبنى عند الاستيراد فيحتاج مفاتيحَه معرَّفةً قبله (كـ`fee_method`).
OPERATIONS_OFFICIAL_INVOICING_KEY = "official_invoicing"
OPERATIONS_AUTO_SEND_KEY = "auto_send"
DATA_EXPORT_REMINDER_KEY = "data_export_reminder"

#: «بالساعة» معروضةٌ في الاختيار ومرفوضةٌ برسالتها: يراها المكتب فيعرف أنها
#: ليست متاحةً بعد، ولا يظنّ الطريقةَ الوحيدةَ هي الاشتراك.
FEE_HOURLY_LOCKED = "الأتعاب بالساعة غير متاحة قبل المرحلة الثانية"
FEE_AUTO_APPROVE_LOCKED = (
    "الاعتماد التلقائي لمسودّات الأتعاب غير متاح قبل المرحلة الثانية"
)

#: قيمُ اختيارٍ معروضةٌ مرفوضةٌ بقرار — مفتاحُ الإعداد ← (القيمة, رسالتُها).
#: البابُ الواحدُ لفتحها في المرحلة الثانية هو حذفُ الصفّ من هنا؛ لا فرعٌ في
#: الـview ولا استثناءٌ لمستوى الزبون.
FORBIDDEN_SETTING_VALUES: dict[str, tuple[str, str]] = {
    FEE_METHOD_KEY: (settings_registry.FEE_METHOD_HOURLY, FEE_HOURLY_LOCKED),
}


def _assert_choice_available(key, value) -> None:
    """قيمةُ اختيارٍ مرفوضةٌ بقرار (لا بنوعها) — تُرفض برسالتها المعلَنة."""
    forbidden = FORBIDDEN_SETTING_VALUES.get(key)
    if forbidden is None:
        return
    locked_value, message = forbidden
    if value == locked_value:
        raise ValidationError({"value": message})


def resolve_setting_with_source(tenant, key, client=None, item=None):
    """القيمة الفعلية ومصدرها — `(None, None)` حين لا افتراضيَّ ولا قيمة.

    رفضُ المستوى **قبل** أيّ قراءة: تمرير زبون لإعدادٍ مكتبيٍّ فقط خطأُ مناداةٍ
    لا حالةٌ فارغة تُسكت عنه.
    """
    definition = settings_registry.get_definition(key)

    if item is not None:
        settings_registry.validate_level(definition, settings_registry.LEVEL_ITEM)
    if client is not None:
        assert_client_of_tenant(tenant, client)
        settings_registry.validate_level(definition, settings_registry.LEVEL_CLIENT)

    if item is not None:
        overrides = getattr(item, "setting_overrides", None) or {}
        if key in overrides:
            return settings_registry.validate_value(definition, overrides[key]), SOURCE_ITEM

    if client is not None:
        row = ClientSettingOverride.objects.filter(
            tenant=tenant, client=client, key=key,
        ).first()
        if row is not None:
            return row.value, SOURCE_CLIENT

    row = OfficeSettingValue.objects.filter(tenant=tenant, key=key).first()
    if row is not None:
        return row.value, SOURCE_OFFICE

    if definition.has_no_default:
        return None, None
    # نسخةٌ لا مرجعٌ إلى السجلّ: قاموسٌ/قائمةٌ مشتركة تُعدَّل عرضاً فتفسد كل طلب.
    return copy.deepcopy(definition.default), SOURCE_DEFAULT


def resolve_setting(tenant, key, client=None, item=None):
    """القيمة الفعلية وحدها — الواجهةُ التي يستهلكها كلُّ شيء."""
    return resolve_setting_with_source(tenant, key, client=client, item=item)[0]


def resolve_settings_for_clients(tenant, keys, clients) -> dict[int, dict]:
    """قيمُ مجموعة مفاتيح لمجموعة زبائن في **استعلامين** — لا استعلامين لكل مفتاح.

    نفسُ ترتيب المحلّل (تخصيصُ الزبون ← قيمةُ المكتب ← الافتراضي) **وبحارسين
    نفسيهما**: `validate_level` لكل مفتاح قبل أيّ قراءة (فتمريرُ إعدادٍ مكتبيٍّ
    لمجموعة زبائن خطأُ مناداةٍ لا قيمةٌ تُقرأ)، و`assert_client_of_tenant` لكل
    زبون (فمجموعةٌ فيها زبونُ مكتبٍ آخر تقرأ إعداداً عابراً). ولا مستوى الشغلة:
    الشغلةُ كائنٌ واحد يُمرَّر، لا مجموعة.

    **والقيمُ تُنسخ لكل زبون**: قائمةُ أيام العطلة الافتراضية مشتركةٌ في السجلّ،
    وقيمُ المكتب تُخزَّن JSON — فقراءةٌ بلا نسخةٍ تُعدَّل عرضاً فتفسد غيرها.
    """
    keys = list(dict.fromkeys(keys))
    definitions = {}
    for key in keys:
        definition = settings_registry.get_definition(key)
        settings_registry.validate_level(definition, settings_registry.LEVEL_CLIENT)
        definitions[key] = definition

    clients = list(clients)
    for client in clients:
        assert_client_of_tenant(tenant, client)

    client_ids = [client.pk for client in clients]
    overrides = {
        (client_id, key): copy.deepcopy(value)
        for client_id, key, value in (
            ClientSettingOverride.objects
            .filter(tenant=tenant, key__in=keys, client_id__in=client_ids)
            .values_list("client_id", "key", "value")
        )
    }
    office_values = dict(
        OfficeSettingValue.objects
        .filter(tenant=tenant, key__in=keys)
        .values_list("key", "value"),
    )
    resolved: dict[int, dict] = {}
    for client_id in client_ids:
        row = {}
        for key in keys:
            if (client_id, key) in overrides:
                row[key] = overrides[(client_id, key)]
                continue
            definition = definitions[key]
            if key in office_values:
                row[key] = copy.deepcopy(office_values[key])
            elif definition.has_no_default:
                row[key] = None
            else:
                row[key] = copy.deepcopy(definition.default)
        resolved[client_id] = row
    return resolved


def resolve_setting_for_clients(tenant, key, clients) -> dict[int, object]:
    """القيمة الفعلية لمجموعة زبائن في **استعلامين** — لا استعلامين لكل زبون.

    تُستعمل في القوائم: صفُّ القائمة يقرأ من هنا بدل نداء `resolve_setting`
    مرّتين أو ثلاثاً لكل زبون. والحارسُ والمستوياتُ في
    `resolve_settings_for_clients` التي تُقرأ لها هذه — نسخةٌ واحدة من القاعدة
    لا نسختان تفترقان عند أوّل تعديل.
    """
    return {
        client_id: row[key]
        for client_id, row in resolve_settings_for_clients(
            tenant, [key], clients,
        ).items()
    }


# ── الكتابة: تُتحقَّق بالنوع والمستوى قبل أن تلمس الجدول ────────────────────
def set_office_setting(tenant, key, value):
    definition = settings_registry.get_definition(key)
    settings_registry.validate_level(definition, settings_registry.LEVEL_OFFICE)
    clean = settings_registry.validate_value(definition, value)
    # حارسا القرار لا النوع: إعدادٌ مقفلٌ مطفأ، ونافذةُ إرسالٍ زوجٌ مرتَّب.
    _assert_locked_setting(key, clean)
    _assert_choice_available(key, clean)
    _assert_send_window(tenant, key, clean)
    with transaction.atomic():
        row, _created = OfficeSettingValue.objects.update_or_create(
            tenant=tenant, key=key, defaults={"value": clean},
        )
        _propagate_tax_system(tenant, key, _clients_without_override(tenant, key))
    return row.value


def reset_office_setting(tenant, key) -> None:
    """«ارجع للافتراضي» — حذفُ قيمة المكتب لا كتابةُ الافتراضيِّ مكانها.

    الكتابةُ مكانها تُجمِّد الافتراضيَّ عند قيمته اليوم، فمتى تغيّر في السجلّ لم
    يصل المكتب. والحذف يُعيده إلى التتبّع.

    **إعدادٌ بلا افتراضيٍّ لا يُرجَع إلى شيء**: حذفُ `tax_system` يُعيد المكتب إلى
    أول تشغيلٍ ويُبطل اختيارات كل بطاقة — فيُرفض، ويُختار غيره بدلاً منه.

    **وطرفا نافذة الإرسال** يرجع أحدهما إلى افتراضيّه فتنقلب النافذة (نهاية 23
    وبداية 20، ثم مسحُ النهاية ⇒ 20→19): يُرفض بحارس الكتابة نفسه.
    """
    definition = settings_registry.get_definition(key)
    settings_registry.validate_level(definition, settings_registry.LEVEL_OFFICE)
    if definition.has_no_default:
        raise ValidationError({
            "value": (
                f"«{definition.label}» بلا افتراضيٍّ يُرجَع إليه — "
                "اختر له قيمةً بدلاً من مسحها."
            ),
        })
    # الحذفُ يحرّك الطرف إلى افتراضيّه، فالنافذةُ الناتجة تُفحص كما تُفحص الكتابة.
    _assert_send_window(tenant, key, definition.default)
    with transaction.atomic():
        OfficeSettingValue.objects.filter(tenant=tenant, key=key).delete()
        _propagate_tax_system(tenant, key, _clients_without_override(tenant, key))


def set_client_setting(client, key, value, *, tenant=None):
    tenant = tenant if tenant is not None else client.tenant
    assert_client_of_tenant(tenant, client)
    definition = settings_registry.get_definition(key)
    settings_registry.validate_level(definition, settings_registry.LEVEL_CLIENT)
    clean = settings_registry.validate_value(definition, value)
    # و«بالساعة» مرفوضةٌ على المستويين: تخصيصُ زبونٍ لا يفتح طريقةً مقفلة.
    _assert_choice_available(key, clean)
    with transaction.atomic():
        row, _created = ClientSettingOverride.objects.update_or_create(
            tenant=tenant, client=client, key=key, defaults={"value": clean},
        )
        _propagate_tax_system(tenant, key, [client])
    return row.value


def reset_client_setting(client, key, *, tenant=None) -> None:
    """«ارجع لإعداد المكتب» — حذفُ التخصيص فيرتفع الترتيب إلى قيمة المكتب."""
    tenant = tenant if tenant is not None else client.tenant
    assert_client_of_tenant(tenant, client)
    definition = settings_registry.get_definition(key)
    # المستوى يُفحص هنا كما في `set_client_setting`: حذفُ تخصيصٍ مكتبيٍّ كذبٌ —
    # لا تخصيصَ له أصلاً، والردُّ 400 أنفع من «نجاح» لا أثر له.
    settings_registry.validate_level(definition, settings_registry.LEVEL_CLIENT)
    with transaction.atomic():
        ClientSettingOverride.objects.filter(tenant=tenant, client=client, key=key).delete()
        _propagate_tax_system(tenant, key, [client])


def clients_customized_for(tenant, key, *, user):
    """«مخصَّص عند N زبون» — القائمة نفسها، لا عدّاً منفصلاً يفترق عنها.

    تمرّ بـ`visible_clients` حين يُمرَّر عضو: قائمةُ المخصِّصين تُرجع زبائن،
    ومن لا يرى زبائنَ غيره لا يقرأ أسماءهم من هنا. و`user` **مطلوبٌ بلا افتراضي**:
    افتراضُ `None` كان يُرجع التصفية الكاملة لمن ينسى تمريره. و`user=None` صراحةً
    نداءٌ داخليٌّ بلا طلب (كل زبائن المكتب).
    """
    settings_registry.get_definition(key)
    base = (
        OfficeClient.objects.filter(tenant=tenant) if user is None
        else visible_clients(tenant, user)
    )
    return (
        base.filter(setting_overrides__key=key)
        .distinct()
        .order_by("name", "id")
    )


def clients_customized_payload(tenant, key, *, user) -> list[dict]:
    """صفوفُ قائمة المخصِّصين — تُبنى هنا لا في الـview (مصدرٌ واحد للشكل)."""
    return [
        {
            "id": client.pk,
            "name": client.name,
            "status": client.status,
            "status_label": client.get_status_display(),
        }
        for client in clients_customized_for(tenant, key, user=user)
    ]


def _customization_counts(tenant, *, user) -> dict[str, int]:
    """عددُ الزبائن المخصِّصين لكل مفتاح — **فوق الزبائن الذين يراهم العضو**.

    الرقمُ يقول شيئاً عن الزبائن، فيمرّ بالقاعدة نفسها التي تمرّ بها قائمةُ
    `settings/<key>/clients/`: عدٌّ على كل المكتب كان يخبر عضوٌ بلا
    `office.clients.all` كم زبوناً لغير يخصَّص، ويخالف القائمةَ المفلترة تحته.
    """
    queryset = ClientSettingOverride.objects.filter(tenant=tenant)
    if user is not None:
        queryset = queryset.filter(
            client__in=visible_clients(tenant, user).values("pk"),
        )
    rows = queryset.values("key").annotate(total=Count("id"))
    return {row["key"]: row["total"] for row in rows}


# ── تغييرُ النظام الضريبي يُفرّغ ما لا يصلح في البطاقة ──────────────────────
def _clients_without_override(tenant, key):
    """زبائنٌ لا تخصيصَ لهم على هذا المفتاح — يتأثّرون بقيمة المكتب وحدها."""
    return OfficeClient.objects.filter(tenant=tenant).exclude(setting_overrides__key=key)


def _clear_stale_tax_card_fields(card, tax_system) -> list[str]:
    """يُفرّغ من البطاقة ما لم يعد ضمن اختيارات النظام الجديد — ويُبقي المشترك."""
    allowed_entity = {value for value, _label in tax_card_choices(tax_system, "entity_type")}
    allowed_vat = {
        value for value, _label in tax_card_choices(tax_system, "vat_classification")
    }
    cleared = []
    if card.entity_type and card.entity_type not in allowed_entity:
        card.entity_type = ""
        cleared.append("entity_type")
    if card.vat_classification and card.vat_classification not in allowed_vat:
        card.vat_classification = ""
        cleared.append("vat_classification")
    return cleared


def _propagate_tax_system(tenant, key, clients) -> int:
    """بعد أيّ تغييرٍ لـ`tax_system`: طابِق البطاقات بنظامها الفعليّ الجديد.

    **قراءةٌ ثابتة لا تكبر بالزبائن، ثم `UPDATE` لكل بطاقةٍ تغيّرت وحدها**: نظامُ
    المجموعة من المحلّل الجماعيّ (استعلامان)، والبطاقات باستعلامٍ واحد مع زبونها
    (`select_related`) — فحفظُ البطاقة لا يقرأ زبونها من جديد في
    `_fill_tenant_from_client`. وبطاقةٌ لم يتغيّر فيها شيء لا تُكتب.
    """
    if key != TAX_SYSTEM_KEY:
        return 0
    clients = list(clients)
    if not clients:
        return 0

    systems = resolve_setting_for_clients(tenant, TAX_SYSTEM_KEY, clients)
    cards = TaxCard.objects.filter(
        client_id__in=[client.pk for client in clients],
    ).select_related("client")
    cleared = 0
    for card in cards:
        fields = _clear_stale_tax_card_fields(card, systems.get(card.client_id))
        if not fields:
            continue
        card.save(update_fields=[*fields, "updated_at"])
        cleared += 1
    return cleared


# ── حمولات الشاشات ────────────────────────────────────────────────────────
def setting_choice_label(definition, value) -> str:
    """تسميةُ قيمةِ اختيار — ومنها تسمية النظام الضريبي."""
    if value is None or value == "":
        return NOT_CHOSEN_LABEL
    return definition.labels.get(value, value)


def setting_value_label(definition, value) -> str:
    """نصُّ القيمة كما يُعرض — **مصدرٌ واحد**، والواجهة ترسمه بلا نسخةٍ منه.

    أيامُ الأسبوع من تسميات السجلّ نفسها، والنصُّ الفارغ ثابتٌ واحد
    (`NOT_CHOSEN_LABEL`)، فلو غيّر المكتبُ مصطلحاً لم يبق في الشاشات نصٌّ قديم.
    """
    if value is None or value == "":
        return NOT_CHOSEN_LABEL
    if definition.kind == settings_registry.KIND_WEEKDAYS:
        days = value if isinstance(value, (list, tuple)) else []
        labels = dict(settings_registry.WEEKDAYS)
        return "، ".join(labels.get(day, day) for day in days) or NO_REST_DAYS_LABEL
    if definition.kind == settings_registry.KIND_BOOL:
        return "نعم" if value else "لا"
    if definition.kind == settings_registry.KIND_CHOICE:
        return setting_choice_label(definition, value)
    if definition.kind == settings_registry.KIND_MULTI_CHOICE:
        keys = value if isinstance(value, (list, tuple)) else []
        labels = definition.labels
        return "، ".join(labels.get(key, key) for key in keys) or NOT_CHOSEN_LABEL
    return str(value)


def tax_system_label(value) -> str:
    """تسميةُ النظام الضريبي — من السجلّ نفسه، لا نسخةٌ في الـserializer."""
    return setting_choice_label(settings_registry.SETTINGS_REGISTRY[TAX_SYSTEM_KEY], value)


def _setting_row(definition, *, level=settings_registry.LEVEL_OFFICE) -> dict:
    return {
        "key": definition.key,
        "label": definition.label_for(level),
        "client_label": definition.client_label,
        "kind": definition.kind,
        "levels": list(definition.levels),
        "group": definition.group,
        "note": definition.note,
        "choices": definition.choice_options(),
        "has_default": not definition.has_no_default,
        "default": None if definition.has_no_default else copy.deepcopy(definition.default),
        # حدُّ الطول للنصوص (`KIND_TEXT`) — العمودُ يحكم، والضابطُ يمنع التجاوز
        # قبل الطلب، فلا يقتطع MySQL النصَّ بصمتٍ ولا يردّ الخادمُ 400 بعد كتابة.
        "max_length": definition.max_length,
        # #290: القفلُ من السجلّ لا قائمةً في الواجهة — الضابطُ يُطفأ به،
        # والحكمُ في `set_office_setting` وحده.
        "locked": definition.locked,
    }


def first_run_status(tenant) -> dict:
    """أول تشغيل: ما دام النظام أو الحجم غير مختارٍ تبقى الخطوة أمام القائمة."""
    missing = [
        key for key in settings_registry.FIRST_RUN_KEYS
        if resolve_setting(tenant, key) is None
    ]
    return {
        "first_run_required": bool(missing),
        "missing_settings": missing,
    }


def office_settings_payload(tenant, *, user) -> dict:
    """سجلّ الإعدادات بقيمة المكتب الفعليّة والافتراضيِّ وعدد المخصِّصين.

    و`user` يُمرَّر من الـview بلا افتراضي: عدّادُ المخصِّصين يُحسب على ما يراه
    العضو وحده (`_customization_counts`)، فمَن لا يرى زبائن غيره لا يقرأ عددهم.
    """
    counts = _customization_counts(tenant, user=user)
    return {
        **first_run_status(tenant),
        "groups": [
            {"id": group_id, "label": label}
            for group_id, label in settings_registry.SETTING_GROUPS
        ],
        "settings": [
            office_setting_row(tenant, key, counts=counts, user=user)
            for key in settings_registry.SETTINGS_REGISTRY
        ],
    }


def office_setting_row(tenant, key, *, counts=None, user) -> dict:
    """سطرُ إعدادٍ واحدٍ على مستوى المكتب — يستعمله العرض وردُّ الضبط والمسح.

    **والقيمةُ المخزَّنة تُقرأ بقاعدة قراءتها** (#282fix/٣): نصٌّ يحمل عبارةً
    ممنوعة لا يُعرض على الشاشة كأنه مقبول، بل يُقرأ فراغاً (أي «الافتراضيّ») —
    وهو ما تُصدره الورقةُ فعلاً (`fee_invoices.invoice_title`). والصفُّ يبقى في
    القاعدة حتى يُمحى أو يُستبدل.
    """
    definition = settings_registry.get_definition(key)
    stored = OfficeSettingValue.objects.filter(tenant=tenant, key=key).first()
    has_office_value = stored is not None
    stored_value = None
    if has_office_value:
        # النصوصُ وحدها تمرّ بقاعدة القراءة؛ الأنواعُ الأخرى (بوليان/عدد/قائمة)
        # تُقرأ كما هي — `readable_text` قاعدةُ `KIND_TEXT` لا قاعدةَ كلّ إعداد.
        stored_value = (
            settings_registry.readable_text(key, stored.value)
            if isinstance(stored.value, str)
            else copy.deepcopy(stored.value)
        )
    value = (
        stored_value if has_office_value
        else (None if definition.has_no_default else copy.deepcopy(definition.default))
    )
    default = None if definition.has_no_default else copy.deepcopy(definition.default)
    counts = counts if counts is not None else _customization_counts(tenant, user=user)
    return {
        **_setting_row(definition),
        "value": value,
        "value_label": setting_value_label(definition, value),
        "office_value": stored_value,
        "has_office_value": has_office_value,
        "differs_from_default": has_office_value and value != default,
        # «ارجع للافتراضي» لمن له افتراضيٌّ فعلاً — وإلا كان الزرُّ يُعيد المكتب
        # إلى أول تشغيل. الواجهة تُخفيه بهذا العلم، والخادم يرفضه 400.
        "can_reset": has_office_value and not definition.has_no_default,
        "client_customization_count": counts.get(key, 0),
    }


def client_setting_row(client, key) -> dict:
    """سطرُ إعدادٍ واحدٍ من منظور زبون: قيمته الفعليّة، ومصدرها، وهل هي تخصيص."""
    definition = settings_registry.get_definition(key)
    value, source = resolve_setting_with_source(
        client.tenant, definition.key, client=client,
    )
    return {
        **_setting_row(definition, level=settings_registry.LEVEL_CLIENT),
        "value": value,
        "value_label": setting_value_label(definition, value),
        "source": source,
        "is_customized": source == SOURCE_CLIENT,
    }


def client_settings_payload(client) -> dict:
    """قيم الزبون الفعلية، ومن أين جاءت، وهل هي تخصيصٌ عنه.

    تُعرض الإعدادات التي **تقبل مستوى الزبون** وحدها: `office_size` إعدادٌ مكتبيٌّ
    لا معنى له في ملفّ زبون، وعرضُه بقيمةٍ موروثة يُغرِق الشاشة بما لا يُخصَّص.
    """
    return {
        "client": client.pk,
        "settings": [
            client_setting_row(client, key)
            for key, definition in settings_registry.SETTINGS_REGISTRY.items()
            if definition.allows_client_level
        ],
    }


def _assert_tax_system(tax_system) -> str:
    """نظامٌ ضريبيّ معروف — تحقّقٌ واحدٌ لثلاثة أفعالٍ على اللائحة."""
    if tax_system not in dict(TAX_SYSTEM_CHOICES):
        raise ValidationError({"system": "النظام الضريبي غير معروف."})
    return tax_system


# ── التذكيرات والرسائل (#280) ───────────────────────────────────────────────
#
# **قاعدةُ الموديول نفسها**: ما يختلف من مكتبٍ لمكتب = إعداد، وما يختلف من زبونٍ
# لزبون = تخصيصٌ فوقه. إيقاعُ التذكير (أوّلُ يومٍ، والمسافةُ بين تذكيرين، والحدُّ
# الأقصى) ثلاثةُ إعداداتٍ تُقرأ من المحلّل — لا أرقامَ في الكود تلزم من لم يطلبها.
#
# **ولا يُخزَّن «متى التذكير القادم»**: يُحسب من السجلّ والإعداد عند كل قراءة
# (`_reminder_candidates`). تخزينُه كان يحتاج مهمةً تُحدّثه كلَّ يوم، وتصحيحُ
# إعدادٍ كان يترك المواعيد القديمة على حالها. الحسابُ عند القراءة يعني أن
# إطفاءَ بندٍ أو تغييرَ الإيقاع يسري فوراً، وأن يومَ العطلة يُزحزح الظهورَ لا
# يُلغي التذكير.
#
# **والتاريخُ يُمرَّر صريحاً** (`day`) من الـview في كل دالّةٍ عامة، فلا ساعةَ في
# الخدمة تُفاجئ الاختبار.

REMINDER_TYPES_ENABLED_KEY = "reminder_types_enabled"
REMINDER_AUTO_SEND_KEY = "reminder_auto_send"
REMINDER_MERGE_DAILY_KEY = "reminder_merge_daily"
DOCUMENTS_REMINDER_START_DAYS_KEY = "documents_reminder_start_days"
DOCUMENTS_REMINDER_INTERVAL_DAYS_KEY = "documents_reminder_interval_days"
DOCUMENTS_REMINDER_MAX_KEY = "documents_reminder_max"
REMINDER_SEND_HOUR_START_KEY = "reminder_send_hour_start"
REMINDER_SEND_HOUR_END_KEY = "reminder_send_hour_end"
REMINDER_ESCALATION_OWNER_DAYS_KEY = "reminder_escalation_owner_days"
REMINDER_DEFAULT_CONSENT_TYPES_KEY = "reminder_default_consent_types"
#: #281: قبل كم يومٍ يُذكَّر الموعد — يُقرأ في المسحة نفسها (`_REMINDER_CLIENT_KEYS`)
#: ويُشتقّ منه اسمُه في `appointments`، فلا مفتاحان لنفس الإعداد.
APPOINTMENT_REMINDER_DAYS_KEY = "appointment_reminder_days"
#: #285: إعداداتُ «إشعار الدفع» الثلاثة — تُقرأ **لكل زبون** في مسحة الحساب نفسها
#: (`_REMINDER_CLIENT_KEYS`): إطفاءُ الإرفاق لزبونٍ واحد لا يمرّ بقراءةٍ ثانية،
#: والحدُّ الرماديُّ يخصّ زبونَه وحده.
PAYMENT_NOTICE_ATTACH_KEY = "payment_notice_attach"
PAYMENT_NOTICE_FORMAT_KEY = "payment_notice_format"
PAYMENT_NOTICE_GRAY_THRESHOLD_KEY = "payment_notice_gray_threshold"
#: #283/ج: حجبُ التسليم حتى الدفع — إعدادُ مكتبٍ مطفأٌ افتراضاً، وعلامتُه الواحدة
#: ورسالةُ رفضه. الثلاثةُ هنا لأن الحمولةَ (`payments.client_dues_payload`) والحارسَ
#: (`mark_client_delivered`) يقرؤون نصّاً واحداً لا نسختين تفترقان.
DELIVERY_HOLD_UNPAID_KEY = "delivery_hold_unpaid"
DELIVERY_HELD_LABEL = "لم يُسلَّم بعد"
DELIVERY_HOLD_MESSAGE = (
    "الزبون عليه رصيد — «حجب التسليم حتى الدفع» مفعّل، "
    "فلا يُعلَّم «تم التسليم» قبل سداد كامل رصيده."
)
#: والصيغتان مُشتقّتان من السجلّ — لا نسختان تفترقان عند إضافة صيغةٍ ثالثة.
PAYMENT_NOTICE_FORMAT_PDF = settings_registry.PAYMENT_NOTICE_FORMAT_PDF
PAYMENT_NOTICE_FORMAT_BOTH = settings_registry.PAYMENT_NOTICE_FORMAT_BOTH

#: رسالةُ القفل — ثابتٌ واحدٌ يقارنه الاختبار وتقرؤه الواجهة كما هو.
REMINDER_AUTO_SEND_LOCKED = "الإرسال التلقائي غير متاح قبل المرحلة الثانية"

#: إعداداتٌ **مطفأةٌ بقرار**: قيمتُها تُخزَّن `False` وحده، وأيُّ قيمةٍ أخرى
#: تُرفَض برسالتها. بابٌ واحدٌ للفتح لاحقاً: حذفُ المفتاح من هنا في تذكرة المرحلة
#: الثانية — لا مسارٌ ثانٍ في الـview.
LOCKED_SETTING_MESSAGES: dict[str, str] = {
    REMINDER_AUTO_SEND_KEY: REMINDER_AUTO_SEND_LOCKED,
    # #282: الاعتمادُ التلقائيُّ لمسودّات الأتعاب مقفلٌ مطفأً — المسودّةُ يراها
    # صاحبُ المكتب أو مديرُ المكتب قبل اعتمادها.
    FEE_AUTO_APPROVE_KEY: FEE_AUTO_APPROVE_LOCKED,
    # #290: مجموعتُه «التشغيل والنسخ» — الفوترةُ الرسمية والإرسالُ التلقائي
    # يُعرضان مطفأين ويُرفضان: قرارُ مرحلةٍ لا قرارُ مكتب، والرسالةُ واحدةٌ
    # تقول «يُفتح بقرارٍ من المنصة» بدل «غير متاحٍ بعد» المبهمة.
    OPERATIONS_OFFICIAL_INVOICING_KEY: settings_registry.LOCKED_SETTING_NOTE,
    OPERATIONS_AUTO_SEND_KEY: settings_registry.LOCKED_SETTING_NOTE,
}

#: زوجُ النافذة (`setting.key` ← نظيرُه): بدايةٌ لا تلحق نهايتَها. **والطرفان في
#: الخريطة**: كتابةُ أحدهما تُقارَن بالآخر، وإلا قُبلت بدايةُ 20 على نهاية 19.
_SEND_WINDOW_PREVIOUS: dict[str, str] = {
    REMINDER_SEND_HOUR_END_KEY: REMINDER_SEND_HOUR_START_KEY,
    REMINDER_SEND_HOUR_START_KEY: REMINDER_SEND_HOUR_END_KEY,
}


def _assert_locked_setting(key, value) -> None:
    """إعدادٌ مطفأٌ بقرار يرفض أيّ قيمةٍ غير المطفأة — برسالةٍ واحدةٍ معلَنة."""
    message = LOCKED_SETTING_MESSAGES.get(key)
    if message is None or value is False:
        return
    raise ValidationError({"value": message})


def _assert_send_window(tenant, key, value) -> None:
    """النافذةُ زوجٌ مرتَّب: طرفٌ يلحق الآخرَ همٌّ يُقصّ بصمت — يُرفَض صراحةً.

    **والفحصُ متساوٍ على الطرفين**: فحصُ النهاية وحدها يقبل بدايةَ 20 على نهاية
    19، فتُكتب نافذةٌ لا وجودَ لها. والرسالةُ واحدةٌ للحالتين وتدلّ على الاتجاهين.
    """
    other_key = _SEND_WINDOW_PREVIOUS.get(key)
    if other_key is None:
        return
    other = resolve_setting(tenant, other_key)
    if not isinstance(other, int):
        return
    if key == REMINDER_SEND_HOUR_START_KEY:
        start, end = value, other
    else:
        start, end = other, value
    if start >= end:
        raise ValidationError({
            "value": (
                "بداية نافذة الإرسال قبل نهايتها — اختر ساعةً «أبكر» للنهاية "
                "أو «أبعد» للبداية."
            ),
        })
