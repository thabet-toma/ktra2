"""لائحة المواعيد والتقويم: السياق والقواعد والمواعيد وصفوف السجل."""
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Any

from django.utils import timezone

from accounting_office import deadlines
from accounting_office.models import (
    CADENCE_EVENT,
    CADENCE_SEMIANNUAL,
    CADENCE_SERVICE,
    CONDITION_ANNUAL_SALES_ABOVE,
    CONDITION_ENTITY_TYPE_IN,
    CONDITION_HAS_EMPLOYEES,
    CONDITION_IS_SELF_EMPLOYED,
    CONDITION_VAT_CLASSIFICATION_IN,
    FREQUENCY_ANNUAL,
    FREQUENCY_BIMONTHLY,
    FREQUENCY_MONTHLY,
    FREQUENCY_QUARTERLY,
    OBLIGATION_ORIGIN_LABELS,
    OBLIGATION_ORIGIN_OFFICE,
    OBLIGATION_ORIGIN_OFFICIAL,
    OFFICE_RULE_OVERRIDE_FIELDS,
    RULE_KIND_CHOICES,
    SERVICE_CODE_PAYROLL,
    DeadlineSchedule,
    OfficeCustomRule,
    OfficeRuleOverride,
    TaxThreshold,
)

from .foundation import (
    TAX_SYSTEM_KEY,
    visible_clients,
    user_display_name,
    _appointments_module,
)
from .office_settings import (
    resolve_setting,
    resolve_setting_for_clients,
)

def frequency_on(client_service, day, *, rows=None):
    """**القاعدةُ الوحيدة**: الدوريةُ في يومٍ ما = الصفُّ ذو أكبر `effective_from <= day`.

    `rows` تُمرَّر حين تكون الدورياتُ محمَّلةً سلفاً (قائمةُ خدمات الزبون) فلا
    استعلامَ لكل خدمة — والقاعدةُ هي هي، لا نسخةٌ ثانية لها في القائمة.
    """
    if rows is None:
        return (
            client_service.frequencies
            .filter(effective_from__lte=day)
            .order_by("-effective_from", "-id")
            .first()
        )
    eligible = [row for row in rows if row.effective_from <= day]
    return max(eligible, key=lambda row: (row.effective_from, row.pk), default=None)


def _threshold_for(tax_system, kind, day):
    """`(الصفّ, تقديريّ؟)` — سنةٌ بلا سقفٍ منشورٍ تأخذ آخر سقفٍ سابق وتُعلَن تقديرية."""
    row = TaxThreshold.objects.filter(
        tax_system=tax_system, kind=kind, year=day.year,
    ).first()
    if row is not None:
        return row, False
    fallback = (
        TaxThreshold.objects
        .filter(tax_system=tax_system, kind=kind, year__lt=day.year)
        .order_by("-year")
        .first()
    )
    if fallback is None:
        return None, False
    return fallback, True


# ── لائحة المواعيد والتقويم (#274) ──────────────────────────────────────────
#
# **المحرّكُ نقيٌّ في `accounting_office/deadlines.py`، وهذا الموضع يربطه بالقاعدة
# والإعدادات:** يقرأ النسخةَ السارية، ويحلّ إعدادات الزبون **بالمحلّل وحده**،
# ويولّد الفترات من دورية الخدمة المؤرَّخة، ثم ينادي `compute_deadline`.
#
# **ولا يُحفظ شيء**: التقويمُ يُحسب عند كل قراءة، فتغييرُ سطرٍ في اللائحة يظهر في
# الطلب التالي بلا إعادة توليدٍ ولا وظيفةٍ خلفية.

#: أقصى ما يفصل الموعدَ عن نهاية فترته: قاعدتان تُلقيه في السنة التالية
#: (`month_day_next_year`)، فالفترةُ السنوية التي انتهت في 2025 قد يكون موعدُها في
#: 2026. فتُقرأ السلاسل من سنتين قبل بداية المدى كي لا تسقط فترةٌ موعدُها داخله.
DEADLINE_LOOKBACK_MONTHS = 12 * 2

#: أطولُ مدىً يطلبه التقويم — **شهران**: شبكةُ الشهر تصل 42 يوماً، والرُّبع (92)
#: يُرفض. ولا يصير الطلبُ مسحاً لسنوات.
CALENDAR_MAX_SPAN_DAYS = 62

#: إعدادُ أيام الموعد الداخلي بحسب الدورية — «كل شهرين» تأخذ حصّةَ الشهريّ،
#: و«نصف سنوي» (#279) حصّةَ الربعيّ: قاعدتُها أقربُ إلى الربعيّ في المدى ولا
#: إعدادَ سابعاً لها (#279/D1).
INTERNAL_LEAD_SETTING_BY_CADENCE: dict[str, str] = {
    FREQUENCY_MONTHLY: "internal_lead_days_monthly",
    FREQUENCY_BIMONTHLY: "internal_lead_days_monthly",
    FREQUENCY_QUARTERLY: "internal_lead_days_quarterly",
    CADENCE_SEMIANNUAL: "internal_lead_days_quarterly",
    FREQUENCY_ANNUAL: "internal_lead_days_annual",
}

#: إعدادُ «الالتزامات التي تولّدها خدمة الرواتب» (#279) — يقرؤه `rule_applies`.
PAYROLL_OBLIGATIONS_KEY = "payroll_obligations"

#: الإعداداتُ التي تُقرأ **جماعياً** لزبائن التقويم: كلُّها تقبل التخصيص لكل زبون،
#: فتُحلّ مرّةً لكل مفتاح في الطلب (`resolve_setting_for_clients`) لا مرّتين لكل
#: زبون. وأيامُ عطلة المكتب تُقرأ بلا زبونٍ مرّةً واحدة.
CONTEXT_SETTING_KEYS: tuple[str, ...] = (
    TAX_SYSTEM_KEY,
    "rest_days",
    "filing_method",
    PAYROLL_OBLIGATIONS_KEY,
    *INTERNAL_LEAD_SETTING_BY_CADENCE.values(),
)


@dataclass
class ThresholdContext:
    """سياقُ قراءة السقوف لسطرٍ في سنةٍ ما — بمُذكِّرة، فلا يُقرأ السقفُ مرّتين.

    `cache` يُشارَك مع سياق التقويم كلِّه (`CalendarContext.thresholds`)، فسقفُ
    (نظام، نوع، سنة) يُقرأ **مرّةً في الطلب** لا مرّةً لكل فترةٍ لكل زبون.
    """

    tax_system: str
    day: date
    cache: dict = field(default_factory=dict, repr=False)

    def get(self, kind: str):
        """`(صفُّ السقف | None, تقديريّ؟)` — بقاعدة `_threshold_for` وحدها."""
        key = (self.tax_system, kind, self.day.year)
        if key not in self.cache:
            self.cache[key] = _threshold_for(self.tax_system, kind, self.day)
        return self.cache[key]


def schedule_for(tax_system, year) -> tuple[DeadlineSchedule | None, bool]:
    """النسخةُ السارية لسنةٍ — أو آخر سنةٍ سابقة معها، وتُعلَن **تقديرية**.

    «السارية» = أكبر `version` لتلك السنة، فلا تُعدَّل نسخةٌ منشورة. وسنةٌ بلا
    نسخةٍ (2028 اليوم) تأخذ نسخةَ 2027 وتُعلَن تقديرية، فتتجاهل تعديلاتها
    المنشورة لأنها لسنةٍ أخرى. ولا نسخةَ أصلاً ⇒ `(None, False)`.
    """
    current = (
        DeadlineSchedule.objects
        .filter(tax_system=tax_system, year=year)
        .order_by("-version")
        .first()
    )
    if current is not None:
        return current, False
    previous = (
        DeadlineSchedule.objects
        .filter(tax_system=tax_system, year__lt=year)
        .order_by("-year", "-version")
        .first()
    )
    if previous is None:
        return None, False
    return previous, True


def rule_applies(
    rule, card, thresholds_ctx: ThresholdContext, *, payroll_obligations=None,
) -> bool:
    """هل يُولّد هذا السطرُ التزاماً لهذه البطاقة؟ — **الشروطُ من اللائحة**.

    `is_generated=False` («لا يُولَّد») يسقط أوّلاً. ثم كلُّ شرطٍ في
    `rule.conditions`: التصنيفُ ونوعُ الكيان يُشترطان في قائمتهما، والموظفون
    والتعاملُ الذاتيّ تطابقاً، والسقفُ تجاوزاً (`annual_sales > السقف المنشور`).
    وسقفٌ غير منشورٍ لسنةٍ ولا لسابقةٍ لها ⇒ لا يُثبت التجاوز ⇒ لا يُولَّد.

    **وإعدادُ «الالتزامات التي تولّدها خدمة الرواتب» (#279) يُطبَّق هنا وحده**:
    سطرُ خدمة الرواتب الذي أُخرِج من الإعداد لا يُولَّد لصاحبه — فالتوليدُ والتقويمُ
    يقرآن قراراً واحداً من هذه الدالّة. **وأما «اليوم» فيقرأ الصفوف المحفوظة**:
    تقليصُ الإعداد لا يحذف التزاماً وُلد قبلُ ولا يعيد كتابة تاريخه (#275)، فيبقى
    ظاهراً حتى يحسمه المكتب («مش لازم»). و`None` (نداءٌ بلا سياق) تعني «كلُّ
    البنود مفعّلة» — وهي **الافتراضُ في السجلّ**، فلا يفترق المنادي القديم عن
    القرار.
    """
    if not rule.is_generated:
        return False
    if (
        rule.service_code == SERVICE_CODE_PAYROLL
        and payroll_obligations is not None
        and rule.code not in payroll_obligations
    ):
        return False
    conditions = rule.conditions or {}

    for key, field_name in (
        (CONDITION_VAT_CLASSIFICATION_IN, "vat_classification"),
        (CONDITION_ENTITY_TYPE_IN, "entity_type"),
    ):
        allowed = conditions.get(key)
        if allowed is None:
            continue
        if (getattr(card, field_name, "") or "") not in allowed:
            return False

    for key, field_name in (
        (CONDITION_HAS_EMPLOYEES, "has_employees"),
        (CONDITION_IS_SELF_EMPLOYED, "is_self_employed"),
    ):
        expected = conditions.get(key)
        if expected is None:
            continue
        if bool(getattr(card, field_name, False)) != bool(expected):
            return False

    kind = conditions.get(CONDITION_ANNUAL_SALES_ABOVE)
    if kind:
        threshold, _estimated = thresholds_ctx.get(kind)
        if threshold is None or card is None:
            return False
        return card.annual_sales > threshold.amount
    return True


def _service_periods(client_service, *, floor, end, frequencies):
    """فتراتُ خدمةٍ دوريتُها مؤرَّخة — `(البداية, النهاية, الدورية)`.

    الحسابُ في `deadlines.service_periods` (حزمٌ محاذاةٌ للتقويم، والشهرُ تحكمه
    دوريتُه في آخره)، وهذا الربطُ وحده هنا: خدمةُ الزبون ودورياتُها المؤرَّخة.

    والدوريةُ في الثلاثية هي التي **قرأها** المحرّكُ للفترة، لا المستنتَجةُ من
    طولها: فترةٌ قُطعت بتغيير الدورية (نيسان–كانون الأول بعد التحوّل إلى سنوية)
    تبقى بدوريتها.

    والمؤشّرُ الأول أولُ شهرٍ في `max(floor, starts_on, responsible_from)` — أرضيةُ
    المدى يأتي بها المنادي (التقويمُ بسقف 24 شهراً، والتحديثُ بلا سقف)، والحزمُ
    محاذاة، فلا تتغيّر النتيجة ببداية الطلب.
    """
    def frequency_of_month(month):
        return _frequency_at_month_end(client_service, month, frequencies)

    floor = max(floor, client_service.starts_on, client_service.responsible_from)
    return deadlines.service_periods(frequency_of_month, floor, end)


def client_service_periods(client_service, *, floor, end, frequencies=None):
    """**الواجهةُ العامة** لفترات خدمةٍ مؤرَّخة — يقرؤها جرّافُ الأتعاب (#282).

    الربطُ بين خدمة الزبون ودورياتها المؤرَّخة في `_service_periods` وحدها؛ نسخةٌ
    ثانية منه في `accounting_office/fees.py` تفترق عن قاعدة «الدورية في آخر
    الشهر» عند أول تعديلٍ بصمت. و`frequencies` تُمرَّر محمَّلةً سلفاً حين تكون
    القائمةُ تُبنى لزبائن كثيرين، فلا استعلامُ دورياتٍ لكل خدمة.
    """
    if frequencies is None:
        frequencies = list(client_service.frequencies.all())
    return _service_periods(
        client_service, floor=floor, end=end, frequencies=frequencies,
    )


def _frequency_at_month_end(client_service, month, frequencies):
    """الدوريةُ السارية في **آخر** يومٍ من الشهر — بدايةٌ في 15/2 تُدرك شباط.

    `frequency_on` تقارن `effective_from` باليوم، و`effective_from` يساوي
    `starts_on` بلا تطبيعٍ لأول الشهر؛ فقراءةُ أول الشهر تُسقط شهراً بدأ في منتصفه
    (أولُ صفّ دوريةٍ سريانُه 15/2 لا يطابق 1/2). وقراءةُ آخره تُدركه.
    """
    month_end = deadlines.month_start_after(month, 1) - timedelta(days=1)
    current = frequency_on(client_service, month_end, rows=frequencies)
    return current.frequency if current else None


def _period_is_ours(client_service, period_end) -> bool:
    """الفترةُ تخصّ المكتب: انتهت بعد بدئه وبعد مسؤوليته، وقبل إيقاف الخدمة."""
    if period_end < client_service.starts_on:
        return False
    if period_end < client_service.responsible_from:
        return False
    if client_service.ends_on is not None and period_end > client_service.ends_on:
        return False
    return True


def _rules_by_service(schedule) -> dict[str, list]:
    """أسطرُ النسخة مجمَّعةً بكود الخدمة — دورةٌ واحدة لكل نسخة، لا سطرٍ بسطر."""
    grouped: dict[str, list] = {}
    for rule in schedule.rules.all():
        grouped.setdefault(rule.service_code, []).append(rule)
    return grouped


@dataclass
class CalendarContext:
    """سياقُ طلبٍ واحدٍ للتقويم — يمنع N+1 ويُبقي `client_deadlines` صالحةً وحدها.

    يُبنى مرّةً قبل حلقة الزبائن: مُذكِّرةُ النسخ والأسطر، وأيامُ عطلة المكتب،
    والإعداداتُ القابلة للتخصيص مُحلَّلةً **جماعياً** لزبائن الطلب
    (`resolve_setting_for_clients` مفتاحاً مفتاحاً). وخدماتُ الزبائن تُجلب بـ
    `prefetch_related` على استعلام الزبائن الأب.

    **ويحمل تعديلات المكتب وقواعده (#277) قِراءةً واحدة**: الساري لكل
    `(نظام, كود)` وقواعدُ المكتب المفعّلة مجمَّعةً بكود الخدمة — فلا استعلامَ لكل
    سطرٍ ولا لكل زبون.

    و`client_deadlines(client, …)` بلا سياقٍ تبني سياقَها لزبونٍ واحد، فتبقى
    صالحةً منفردةً (اختبارٌ أو نداءٌ داخليّ) بلا كلفةٍ إضافية.
    """

    tenant: Any
    settings: dict[str, dict[int, Any]] = field(default_factory=dict, repr=False)
    office_rest_days: list = field(default_factory=list)
    #: بمفتاح `(النظام, السنة)`: مكتبٌ يضمّ نظامين لا يقرأ نسخةَ أحدِهما للآخر.
    schedules: dict[tuple[str, int], tuple] = field(default_factory=dict, repr=False)
    #: سقوفُ (نظام، نوع، سنة) — مشتركةٌ بين كل فترات الطلب.
    thresholds: dict[tuple[str, str, int], tuple] = field(
        default_factory=dict, repr=False,
    )
    #: #277: الساري من تعديلات المكتب، بمفتاح `(النظام, كود السطر)`.
    overrides: dict[tuple[str, str], Any] = field(default_factory=dict, repr=False)
    #: #277: قواعدُ المكتب المفعّلة، مجمَّعةً بكود خدمة الزبون.
    custom_rules: dict[str, list] = field(default_factory=dict, repr=False)
    #: #278: بنداتُ الأوراق لكل `(النظام, الدورية)` — قراءةٌ واحدة لكل نظامٍ في الطلب.
    document_items: dict[tuple[str, str], list] = field(
        default_factory=dict, repr=False,
    )
    #: #278: خيارُ المكتب على البنود، وخيارُ كل زبونٍ — تُقرأ عند أول حاجةٍ مرّة.
    document_choices: dict[str, bool] | None = field(default=None, repr=False)
    document_client_choices: dict[int, dict[str, bool]] = field(
        default_factory=dict, repr=False,
    )

    def setting(self, client, key):
        """قيمةُ إعدادٍ لزبون — من المجموعة إن حُلّت، وإلا بالمحلّل."""
        resolved = self.settings.get(key)
        if resolved is None or client.pk not in resolved:
            return resolve_setting(self.tenant, key, client=client)
        return resolved[client.pk]

    def lead_days(self, client, setting_key) -> int:
        if not setting_key:
            return 0
        return self.setting(client, setting_key) or 0

    def schedule(self, tax_system, year) -> tuple:
        return _schedule_bundle(self.schedules, tax_system, year)


#: أقصى ما يُعرض من سجلّ تعديلاتٍ لسطرٍ واحد في شاشة اللائحة.
OVERRIDE_HISTORY_LIMIT = 20


def _override_index(tenant):
    """`(الساري, السجلّ)` في مرورٍ واحد — بمفتاح `(النظام, كود السطر)`.

    الصفوفُ مرتَّبةً `-created_at, -id`، فأوّلُ صفٍّ لكل مفتاح هو **الساري**، وما
    بعده تاريخٌ يُعرض ولا يحكم. و«رجّع للمنصة» صفٌّ `cleared` يُسقط المفتاح من
    الساري ولا يُحذف من السجلّ.
    """
    active: dict[tuple[str, str], OfficeRuleOverride] = {}
    history: dict[tuple[str, str], list[dict]] = {}
    for row in (
        OfficeRuleOverride.objects
        .filter(tenant=tenant)
        .select_related("created_by")
        .order_by("-created_at", "-id")
    ):
        key = (row.tax_system, row.rule_code)
        active.setdefault(key, row)
        entries = history.setdefault(key, [])
        if len(entries) < OVERRIDE_HISTORY_LIMIT:
            entries.append(_override_row(row))
    return {key: row for key, row in active.items() if not row.cleared}, history


def active_rule_overrides(tenant) -> dict[tuple[str, str], OfficeRuleOverride]:
    """**الساري** من تعديلات المكتب: أحدثُ صفٍّ لكل (نظام، كود) وغيرُ مُرجَع."""
    return _override_index(tenant)[0]


def _active_custom_rules(tenant) -> dict[str, list]:
    """قواعدُ المكتب المفعّلة مجمَّعةً بكود خدمتها — استعلامٌ واحد."""
    grouped: dict[str, list] = {}
    for row in (
        OfficeCustomRule.objects
        .filter(tenant=tenant, is_active=True)
        .select_related("service")
        .order_by("name", "id")
    ):
        grouped.setdefault(row.service.code, []).append(row)
    return grouped


def calendar_context(tenant, clients) -> CalendarContext:
    """سياقُ الطلب: الإعداداتُ القابلة للتخصيص جماعياً + عطلةُ المكتب مرّةً.

    ومعها تعديلاتُ المكتب وقواعدُه (#277): قراءتان ثابتتان مهما كثر الزبائن.
    """
    clients = list(clients)
    resolved: dict[str, dict[int, Any]] = {}
    if clients:
        for key in dict.fromkeys(CONTEXT_SETTING_KEYS):
            resolved[key] = resolve_setting_for_clients(tenant, key, clients)
    return CalendarContext(
        tenant=tenant,
        settings=resolved,
        office_rest_days=resolve_setting(tenant, "rest_days") or [],
        overrides=active_rule_overrides(tenant),
        custom_rules=_active_custom_rules(tenant),
    )


@dataclass(frozen=True)
class RuleSpec:
    """لقطةُ سطرٍ بالشكل الذي يقرؤه المحرّك — لا نموذجَ ثانٍ للقاعدة.

    `compute_deadline` يقرأ `code`/`rule_kind`/`rule_day`/`rule_month`/
    `electronic_extension_days`/`period_overrides` وحدها، فتكفي هذه اللقطة بدل
    الكائن المحفوظ. وهي لقطةُ قاعدة مكتبٍ كما هي لقطةُ سطر منصةٍ بقيم المكتب —
    **ولقطةٌ لا نسخةٌ من الصفّ**: `copy.copy` على صفّ `DeadlineRule` يتشارك
    `_state`، فأيّ `save()` عليه يكتب قيم المكتب فوق لائحة المنصة.
    """

    code: str
    rule_kind: str
    rule_day: int | None = None
    rule_month: int | None = None
    electronic_extension_days: int = 0
    period_overrides: dict = field(default_factory=dict)


@dataclass(frozen=True)
class DeadlineItem:
    """بندُ موعدٍ واحد كما يُخرجه المولّد الوحيد — للتقويم والتحديث معاً.

    يحمل أصلَه (`official`/`office`) ومصدرَه: سطرُ منصةٍ (`rule`) أو قاعدةُ
    مكتبٍ (`custom_rule`). و`code`/`name` يُقرآن من المصدر صراحةً فلا فرعان في
    كل مستهلك.
    """

    client: Any
    client_service: Any
    result: deadlines.DeadlineResult
    rule: Any = None
    custom_rule: Any = None
    origin: str = OBLIGATION_ORIGIN_OFFICIAL

    @property
    def code(self) -> str:
        return self.rule.code if self.rule is not None else self.custom_rule.code

    @property
    def name(self) -> str:
        return self.rule.name if self.rule is not None else self.custom_rule.name

    @property
    def needs_review(self) -> bool:
        return bool(getattr(self.rule, "needs_review", False))


def custom_rule_spec(custom_rule) -> RuleSpec:
    """لقطةُ قاعدة مكتبٍ للمحرّك — بلا تمديدٍ إلكترونيّ ولا نشرةٍ منشورة."""
    return RuleSpec(
        code=custom_rule.code,
        rule_kind=custom_rule.rule_kind,
        rule_day=custom_rule.rule_day,
        rule_month=custom_rule.rule_month,
    )


def _rule_with_override(rule, override) -> RuleSpec:
    """سطرُ المنصة بقيم المكتب — **لقطةٌ** لا تُحفظ ولا تمسّ الصفّ المحفوظ.

    و`None` في التعديل تعني «كالمنصة». و`period_overrides` المنشورة **تُسقط**
    حين يُعدَّل السطر: قرارُ المكتب يغلب نشرةَ المنصة (#277). وسياسةُ يوم الراحة
    للنسخة تبقى سارية: المكتبُ عدّل التاريخ لا القاعدة.
    """
    return RuleSpec(
        code=rule.code,
        rule_kind=rule.rule_kind,
        rule_day=rule.rule_day if override.rule_day is None else override.rule_day,
        rule_month=(
            rule.rule_month if override.rule_month is None else override.rule_month
        ),
        electronic_extension_days=(
            rule.electronic_extension_days
            if override.electronic_extension_days is None
            else override.electronic_extension_days
        ),
        period_overrides={},
    )


def _deadline_result(
    client, *, period_start, period_end, cadence, context, system,
    rule=None, custom_rule=None, override=None,
):
    """**مدخلاتُ المحرّك الوحيدة** لموعدٍ واحد — يقرؤها المولّد وإعادةُ الحساب.

    تقرأ كلَّ إعدادٍ بالمحلّل والسياق، وتستدعي `deadlines.compute_deadline` بنفس
    الترتيب، ثم تُلحق تحذيرَ السقف التقديري **هنا** لا في مستهلكٍ دون آخر: من
    يُعيد حساب التزامٍ محفوظٍ يأخذ التحذيرَ نفسَه الذي أخذه المولّد، فلا تمحوه
    الإعادة (#277).

    وإذا كان للسطر تعديلُ مكتبٍ حُسب موعدُ المنصة أيضاً، فإن اختلف `official_date`
    حُمِل في `platform_official_date` — وإلا بقي `None` (لا نسخةً ثانية من القيمة
    بلا سبب).

    تُرجع `None` لسنةٍ بلا أيّ نسخةِ لائحة: لا موعدَ بلا قانون.
    """
    schedule, estimated, _grouped = context.schedule(system, period_end.year)
    if schedule is None:
        return None
    inputs = {
        "period_start": period_start,
        "period_end": period_end,
        "estimated": estimated,
        "client_rest_days": context.setting(client, "rest_days") or [],
        "office_rest_days": context.office_rest_days,
        "filing_method": context.setting(client, "filing_method"),
        "internal_lead_days": context.lead_days(
            client, INTERNAL_LEAD_SETTING_BY_CADENCE.get(cadence),
        ),
        "schedule_policy": schedule.rest_day_policy,
        "authority_closed_days": schedule.authority_closed_days or [],
    }
    if custom_rule is not None:
        result = deadlines.compute_deadline(custom_rule_spec(custom_rule), **inputs)
    elif override is not None:
        result = deadlines.compute_deadline(
            _rule_with_override(rule, override), **inputs,
        )
        platform = deadlines.compute_deadline(rule, **inputs)
        if platform.official_date != result.official_date:
            result = replace(result, platform_official_date=platform.official_date)
    else:
        result = deadlines.compute_deadline(rule, **inputs)
    if rule is None:
        return result
    return _with_estimated_threshold_warning(
        result, rule,
        ThresholdContext(tax_system=system, day=period_end, cache=context.thresholds),
    )


def _deadline_items(client, *, floor, end, context):
    """**المولّدُ الوحيد**: بندُ موعدٍ لكل `(الزبون, خدمةُ الزبون, السطر, الفترة)`.

    لكل خدمةٍ عند الزبون، ولكل سطرٍ في **نسخة نظامه** يخصّ خدمتها، فتراتٌ فقاعدته:

    - **`cadence == "service"`**: الفتراتُ من دورية الخدمة المؤرَّخة
      (`deadlines.service_periods`) — حزمٌ محاذاةٌ للتقويم تتبع تغييرَها.
    - **دوريةٌ ثابتة** (`monthly`/`quarterly`/`annual`): الفتراتُ من
      `deadlines.periods_for` على `rule.cadence`، **مستقلّةً عن دورية الخدمة** —
      وإلا وُلّد التقريرُ السنوي اثنتَي عشرة مرّةً لخدمةٍ شهرية، والرُّبعيُّ شهرياً.
    - **`cadence == "event"`** (#277): لا تُولَّد دورياً أبداً — سطرُ الحدث يُولَّد
      من حدثٍ مسجَّلٍ وحده (`record_client_event`).

    ثم تُصفّى بالفترة التي تخصّ المكتب (`_period_is_ours`) — بلا شرطٍ على
    `actual_deadline`: **التقويمُ** يقصّ على المدى، و**التحديثُ** يقصّ على
    `period_end < يومه`. ونسختان من توليد الفترات والقواعد كانتا تفترقان عند
    أول تصحيحٍ في اللائحة: التقويمُ يرى الجديد والتحديثُ يحفظ القديم.

    **وسطرٌ عليه تعديلُ مكتبٍ يُحسب بقيم المكتب** ويُحمل موعدُ المنصة بجانبه إن
    اختلف. و**قواعدُ المكتب الخاصة** تُولَّد بالفترات نفسها وبلا شروط بطاقة —
    المكتبُ عرّفها لنفسه، واللائحةُ لم تشترطها.
    """
    system = context.setting(client, TAX_SYSTEM_KEY)
    if not system:
        return

    # بطاقةٌ غائبةٌ (صفٌّ شُطب يدوياً) لا تُسقِط تقويمَ المكتب: الشروطُ المشروطة
    # بالبطاقة لا تنطبق عليها، فيبقى ما لا شرطَ له (دفترٌ بلا بطاقةٍ لا مواعيدَ له).
    card = getattr(client, "tax_card", None)
    # #279: إعدادُ بنود الرواتب يُقرأ مرّةً للزبون من سياق الطلب (لا استعلامَ لكل
    # سطر)، ويُمرَّر إلى `rule_applies` وحدها — فقرارٌ واحدٌ للتوليد والتقويم.
    payroll_obligations = context.setting(client, PAYROLL_OBLIGATIONS_KEY)

    for client_service in client_services_of(client, context):
        frequencies = list(client_service.frequencies.all())
        service_code = client_service.service.code
        custom_rules = context.custom_rules.get(service_code, [])
        for period_start, period_end, source, cadence in _periods_for_service(
            client_service, service_code, frequencies,
            system=system, floor=floor, end=end, context=context,
        ):
            if not _period_is_ours(client_service, period_end):
                continue
            schedule, _estimated, grouped = context.schedule(system, period_end.year)
            if schedule is None:
                continue
            thresholds = ThresholdContext(
                tax_system=system, day=period_end, cache=context.thresholds,
            )
            for rule in grouped.get(service_code, []):
                # السطرُ يولّد فتراتِ مصدره وحده: سطرٌ سنويّ لا يُولَّد لكل شهر،
                # وسطرُ «service» يولّد فترات دورية الخدمة وحدها. وسطرُ الحدث لا
                # يُولَّد دورياً بحال.
                if rule.cadence == CADENCE_EVENT or rule.cadence != source:
                    continue
                if not rule_applies(
                    rule, card, thresholds, payroll_obligations=payroll_obligations,
                ):
                    continue
                result = _deadline_result(
                    client,
                    rule=rule,
                    override=context.overrides.get((system, rule.code)),
                    period_start=period_start,
                    period_end=period_end,
                    cadence=cadence,
                    context=context,
                    system=system,
                )
                if result is None:
                    continue
                yield DeadlineItem(
                    client=client,
                    client_service=client_service,
                    rule=rule,
                    result=result,
                )
            for custom_rule in custom_rules:
                if custom_rule.cadence != source:
                    continue
                result = _deadline_result(
                    client,
                    custom_rule=custom_rule,
                    period_start=period_start,
                    period_end=period_end,
                    cadence=cadence,
                    context=context,
                    system=system,
                )
                if result is None:
                    continue
                yield DeadlineItem(
                    client=client,
                    client_service=client_service,
                    custom_rule=custom_rule,
                    result=result,
                    origin=OBLIGATION_ORIGIN_OFFICE,
                )


def client_deadlines(client, *, start, end, context=None) -> list[dict]:
    """مواعيدُ زبونٍ في مدى — محسوبةٌ عند القراءة ولا محفوظة.

    تُبنى من المولّد الوحيد (`_deadline_items`) بأرضية **سنتين قبل المدى**:
    قاعدتان تُلقيهما في السنة التالية (`month_day_next_year`)، ففترةٌ انتهت في
    2025 قد يكون موعدُها داخل المدى. ثم تُقصّ على `actual_deadline ∈ [start, end]`.

    **والتحديثُ اليوميّ يقرأ المولّد نفسه** بأرضية خدمة الزبون بلا سقف وبقصٍّ على
    `period_end` — فلا نسختان تفترقان.
    """
    context = context or calendar_context(client.tenant, [client])
    rows: list[dict] = []
    for item in _deadline_items(
        client,
        floor=deadlines.add_months(start, -DEADLINE_LOOKBACK_MONTHS),
        end=end,
        context=context,
    ):
        if not start <= item.result.actual_deadline <= end:
            continue
        rows.append({
            "client": client,
            "service": item.client_service.service,
            "rule": item.rule,
            "custom_rule": item.custom_rule,
            "code": item.code,
            "name": item.name,
            "needs_review": item.needs_review,
            "origin": item.origin,
            "result": item.result,
        })
    return rows


def _with_estimated_threshold_warning(result, rule, thresholds_ctx):
    """يُلحق «تقديري: سقف …» حين يُقرأ سقفُ شرط السطر من سنةٍ سابقة.

    `rule_applies` تبقى منطقيةً والمحرّكُ نقيّاً: العلامةُ تُقرأ من مُذكِّرة
    `ThresholdContext` نفسها (لا استعلامَ ثانياً)، وصيغتُها صيغةُ #273
    (`suggest_frequency`).
    """
    kind = (rule.conditions or {}).get(CONDITION_ANNUAL_SALES_ABOVE)
    if not kind:
        return result
    threshold, estimated = thresholds_ctx.get(kind)
    if threshold is None or not estimated:
        return result
    return replace(
        result, warnings=[*result.warnings, f"تقديري: سقف {threshold.year}"],
    )


def client_services_of(client, context=None):
    """خدماتُ الزبون — من ذاكرة `prefetch_related` حين يكون السياق محمَّلاً.

    ولا `order_by` بعدها: طلبُ ترتيبٍ على مديرٍ مُحمَّلٍ مسبقاً يستعلم من جديد،
    و`ClientService.Meta.ordering` هو الترتيبُ أصلاً.
    """
    if context is not None:
        return list(client.services.all())
    return list(
        client.services.select_related("service").prefetch_related("frequencies"),
    )


def _streams_for_service(
    client_service, service_code, frequencies, *, system, floor, end, context,
) -> dict[str, list[tuple]]:
    """فتراتُ الخدمة **مسقوفةً بمصدرها**: سلسلةٌ لكلِّ سطرٍ ثابتٍ + سلسلةُ الخدمة.

    المفتاحُ هو `source` نفسه (قيمةُ `rule.cadence`)، والقيمةُ ثلاثياتُ
    `(البداية, النهاية, دوريةُ الإعداد)`. وتُستعمل مرّتين بلا نسختين من الحساب:
    يُسطَّحها `_periods_for_service` للمولّد، ويقرأ منها `_last_periods_of_service`
    «آخرَ فترةٍ في كل سلسلة» عند الإيقاف.
    """
    cadences = _cadences_for_service(context, system, service_code, floor, end)
    streams: dict[str, list[tuple]] = {}
    if CADENCE_SERVICE in cadences:
        streams[CADENCE_SERVICE] = [
            (period_start, period_end, cadence)
            for period_start, period_end, cadence in _service_periods(
                client_service, floor=floor, end=end, frequencies=frequencies,
            )
        ]
    for cadence in cadences - {CADENCE_SERVICE}:
        streams[cadence] = [
            (period_start, period_end, cadence)
            for period_start, period_end in deadlines.periods_for(cadence, floor, end)
        ]
    return streams


def _periods_for_service(
    client_service, service_code, frequencies, *, system, floor, end, context,
) -> list[tuple]:
    """فتراتُ الخدمة كلُّها — `(البداية, النهاية, مصدرُ الفترة, دوريةُ الإعداد)`.

    تُسطَّح من `_streams_for_service`: سطرٌ ثابتُ الدورية يولّد فتراتِ قاعدته
    وحدها (`deadlines.periods_for`) مستقلّةً عن دورية الخدمة، وسطرُ `service`
    يولّد فترات دورية الخدمة المؤرَّخة، ودوريةُ الإعداد للفترة المقطوعة هي
    الدوريةُ التي قرأها المحرّكُ لها لا المستنتَجةُ من طولها.
    """
    return [
        (period_start, period_end, source, cadence)
        for source, periods in _streams_for_service(
            client_service, service_code, frequencies,
            system=system, floor=floor, end=end, context=context,
        ).items()
        for period_start, period_end, cadence in periods
    ]


def _cadences_for_service(context, tax_system, service_code, floor, end) -> set:
    """دورياتُ أسطر خدمةٍ في نسخ السنوات التي يمسّها المدى.

    ومعها دورياتُ قواعد المكتب المفعّلة (#277) — تُولَّد بالفترات نفسها، فلا
    نسخةً ثانية من حساب الفترات لهذا المصدر.
    """
    cadences: set[str] = set()
    for schedule, _estimated, grouped in _schedules_for_range(
        context, tax_system, floor, end,
    ):
        if schedule is None:
            continue
        cadences.update(
            rule.cadence
            for rule in grouped.get(service_code, [])
            if rule.is_generated and rule.cadence != CADENCE_EVENT
        )
    cadences.update(
        custom.cadence for custom in context.custom_rules.get(service_code, ())
    )
    return cadences


def _schedules_for_range(context, tax_system, floor, end) -> list[tuple]:
    """نسخُ سنوات المدى من مُذكِّرة السياق — لا استعلامَ جديداً بعد أوّل سنة."""
    return [
        context.schedule(tax_system, year)
        for year in range(floor.year, end.year + 1)
    ]


def _schedule_bundle(cache, tax_system, year) -> tuple:
    """`(النسخة, تقديريّ؟, الأسطرُ مجمَّعةً)` — بمُذكِّرةٍ داخل النداء الواحد.

    والمفتاحُ `(النظام, السنة)` لا السنةَ وحدها: مكتبٌ فيه زبونٌ فلسطينيّ وآخرُ
    إسرائيليّ كان يقرأ نسخةَ أحدِهما للآخر، فتُسقَط سطورُ الخدمة كلُّها.
    """
    key = (tax_system, year)
    if key not in cache:
        schedule, estimated = schedule_for(tax_system, year)
        cache[key] = (
            schedule,
            estimated,
            _rules_by_service(schedule) if schedule is not None else {},
        )
    return cache[key]


def calendar_row(item) -> dict:
    """سطرُ التقويم كما يُعرض — **بلا أيّ مبلغ** فلا حارسَ مبالغ يتأثّر.

    `expected` صحيحٌ دائماً: كلُّ سطرٍ في التقويم محسوبٌ لا محفوظ، والتقويمُ لا
    يحفظ شيئاً ولا يميّز المحفوظ — تمييزُه تذكرةٌ لاحقة.
    """
    result = item["result"]
    return {
        "client": {"id": item["client"].pk, "name": item["client"].name},
        "service": {
            "code": item["service"].code,
            "name": item["service"].name,
        },
        "rule": {
            "code": item["code"],
            "name": item["name"],
            "needs_review": item["needs_review"],
        },
        "origin": item["origin"],
        "origin_label": OBLIGATION_ORIGIN_LABELS.get(item["origin"], ""),
        "period_start": result.period_start.isoformat(),
        "period_end": result.period_end.isoformat(),
        "period_label": deadlines.period_label(result.period_start, result.period_end),
        "legal_date": result.legal_date.isoformat(),
        "official_date": result.official_date.isoformat(),
        "actual_deadline": result.actual_deadline.isoformat(),
        "internal_deadline": result.internal_deadline.isoformat(),
        # #277: تاريخُ المنصة حين يختلف عن موعد المكتب المعدَّل، وإلا `None`.
        "platform_official_date": (
            None if result.platform_official_date is None
            else result.platform_official_date.isoformat()
        ),
        "estimated": result.estimated,
        "postponed": result.postponed,
        "warnings": list(result.warnings),
        "expected": True,
    }


def calendar_payload(
    tenant, *, user, start, end, client=None, member=None, rule_code="", today=None,
) -> dict:
    """تقويمُ المدة — **قراءةٌ خالصة** على ما يراه هذا العضو من زبائن.

    الزبائنُ من `visible_clients` وحدها (فزبونُ غيرك لا يظهر)، و`member` يفلتر
    على المسؤول. والفلترةُ على المدى في `client_deadlines` قبل أيّ تشكيل، فلا
    يُبنى صفٌّ ليُرمى.

    **وسياقٌ واحدٌ قبل الحلقة** (`calendar_context`): الإعداداتُ القابلة للتخصيص
    تُحلّ جماعياً، والنسخُ والأسطرُ بمُذكِّرة، وخدماتُ الزبائن بـ
    `prefetch_related` على هذا الاستعلام — فكلفةُ الطلب لا تكبر بعدد الزبائن.
    """
    today = today or timezone.localdate()
    visible = visible_clients(tenant, user)
    # الفلترةُ في الاستعلام قبل أن يُقيَّم: `prefetch_related` يجلب خدماتِ ما تبقّى
    # وحده، لا خدماتِ كلِّ زبائن المكتب ثم يُرمى أغلبُها.
    if client is not None:
        visible = visible.filter(pk=client)
    if member is not None:
        visible = visible.filter(responsible_id=member)
    clients = list(
        visible
        .select_related("tax_card")
        .prefetch_related("services__service", "services__frequencies")
        .order_by("name", "id"),
    )

    context = calendar_context(tenant, clients)
    rows = []
    for office_client in clients:
        for item in client_deadlines(
            office_client, start=start, end=end, context=context,
        ):
            if rule_code and item["code"] != rule_code:
                continue
            rows.append(calendar_row(item))
    rows.sort(key=lambda row: (
        row["actual_deadline"], row["client"]["name"], row["rule"]["code"],
    ))
    return {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "today": today.isoformat(),
        "rows": rows,
        # #281: مواعيدُ المدى مع التزاماته — التقويمُ يقرأ يومَه كاملاً: ما يجب
        # عمله وما حُجز فيه، ولا شاشةَ مواعيدَ ثانيةً تنافسه. **وبفلترَي التقويم
        # نفسيهما** (الزبون والموظّف) وإلا عرض تقويمٌ مُرشَّحٌ صفوفَ غيره.
        # و`kind_choices`: التقويمُ يحجز أيضاً (الموظّفُ يسجّل الموعد من هنا)،
        # فلا يبني جدولَ أنواعٍ ثانياً في الواجهة.
        "appointments": _appointments_module().calendar_appointments(
            tenant, user, start=start, end=end, client=client, member=member,
        ),
        "kind_choices": _appointments_module().kind_choices(),
    }


def deadline_rules_payload(tax_system, *, tenant=None) -> dict:
    """أسطرُ النسخة السارية لكل سنةٍ متاحةٍ في نظام — للفلتر ولعرض اللائحة.

    **استعلامان لا استعلامان لكل سنة**: النسخُ كلُّها بـ`prefetch_related("rules")`
    مرّةً، والأخذُ من أوّلها لكل سنة (المرتَّبةُ `-version` ⇒ السارية = أكبر نسخة).

    **ومفاتيحُ المكتب (#277) تُضاف بلا حذف مفتاح**: `rule_code` صريحاً (الكودُ
    يتكرّر لكل سنة، فلا مفتاحَ به)، و`platform` قيمُ المنصة، و`override` تعديلُ
    المكتب الساري أو `null`، و`history` آخرُ 20 صفّ تعديل، و`awaiting_decision`
    True حين تكون نسخةُ السطر أحدثَ من نسخة اللقطة وقيمُها تخالفها — **بالمسند
    نفسه** الذي يبني عليه التنبيه (`_based_on_matches`)، فلا تُنسخ القاعدة ولا
    تُقرأ من نصّ التنبيه.

    وتُقرأ مرّةً واحدةً للطلب (لا استعلامَ لكل سطر) — ولا تُقرأ أصلاً حين لا
    يُمرَّر `tenant`، فتبقى قراءةُ التقويم استعلامين كما كانت.
    """
    schedules = (
        DeadlineSchedule.objects
        .filter(tax_system=tax_system)
        .prefetch_related("rules")
        .order_by("year", "-version")
    )
    overrides: dict[tuple[str, str], Any] = {}
    history: dict[tuple[str, str], list[dict]] = {}
    snapshot_versions: dict[int, int] = {}
    if tenant is not None:
        overrides, history = _override_index(tenant)
        snapshot_ids = {
            (override.based_on or {}).get("schedule_id")
            for override in overrides.values()
        } - {None}
        if snapshot_ids:
            snapshot_versions = dict(
                DeadlineSchedule.objects
                .filter(pk__in=snapshot_ids)
                .values_list("pk", "version"),
            )
    kinds = dict(RULE_KIND_CHOICES)
    rows = []
    seen_years: set[int] = set()
    for schedule in schedules:
        if schedule.year in seen_years:
            continue
        seen_years.add(schedule.year)
        for rule in schedule.rules.all():
            key = (tax_system, rule.code)
            override = overrides.get(key)
            awaiting = False
            if override is not None:
                snapshot = override.based_on or {}
                awaiting = (
                    schedule.version > snapshot_versions.get(
                        snapshot.get("schedule_id"), 0,
                    )
                    and not _based_on_matches(snapshot, rule)
                )
            rows.append({
                "code": rule.code,
                "rule_code": rule.code,
                "name": rule.name,
                "service_code": rule.service_code,
                "is_generated": rule.is_generated,
                "needs_review": rule.needs_review,
                "year": schedule.year,
                "version": schedule.version,
                "source_url": rule.source_url,
                "platform": {
                    "rule_kind": rule.rule_kind,
                    "rule_kind_label": kinds.get(rule.rule_kind, ""),
                    "rule_day": rule.rule_day,
                    "rule_month": rule.rule_month,
                    "electronic_extension_days": rule.electronic_extension_days,
                },
                "override": None if override is None else _override_row(override),
                "history": history.get(key, []),
                "awaiting_decision": awaiting,
            })
    return {"system": tax_system, "rules": rows}


def _override_row(override) -> dict:
    """سطرُ تعديلٍ كما يُعرض ويُسجَّل — و`based_on` لقطةُ المنصة وقت التعديل."""
    return {
        "id": override.pk,
        "tax_system": override.tax_system,
        "rule_code": override.rule_code,
        "rule_day": override.rule_day,
        "rule_month": override.rule_month,
        "electronic_extension_days": override.electronic_extension_days,
        "cleared": override.cleared,
        "note": override.note,
        "based_on": dict(override.based_on or {}),
        "created_by_name": user_display_name(override.created_by),
        "created_at": (
            None if override.created_at is None else override.created_at.isoformat()
        ),
    }


def _based_on_matches(based_on, rule) -> bool:
    """هل لقطةُ التعديل تطابق السطرَ الساري؟ — القيمُ التي يعدّلها المكتب وحدها."""
    snapshot = based_on or {}
    return all(
        snapshot.get(field) == getattr(rule, field)
        for field in ("rule_kind", *OFFICE_RULE_OVERRIDE_FIELDS)
    )
