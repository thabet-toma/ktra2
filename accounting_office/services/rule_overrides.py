"""تعديل المكتب على اللائحة، والتمديد، وإعادة الحساب، ونتيجة التزام الحدث."""
from dataclasses import replace
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounting_office.models import (
    FREQUENCY_MONTHLY,
    OBLIGATION_CHANGE_EXTENSION,
    OBLIGATION_CHANGE_EXTENSION_CLEARED,
    OBLIGATION_CHANGE_OFFICE_OVERRIDE,
    OBLIGATION_CHANGE_PLATFORM_UPDATE,
    OBLIGATION_ORIGIN_EVENT,
    OBLIGATION_STATUS_NOT_REQUIRED,
    OBLIGATION_STATUS_PENDING,
    OBLIGATION_STATUS_SUBMITTED,
    OFFICE_ALERT_KIND_OVERRIDE_PLATFORM_CHANGED,
    OFFICE_ALERT_KIND_SCHEDULE_DATES_CHANGED,
    RULE_KIND_DAYS_AFTER_EVENT,
    RULE_KIND_END_OF_PERIOD,
    RULE_KIND_MONTH_DAY_NEXT_YEAR,
    DeadlineRule,
    DeadlineSchedule,
    Obligation,
    ObligationDateChange,
    OfficeAlert,
    OfficeRuleOverride,
    PeriodTask,
)
from core.activity import log_activity

from .office_calendar import (
    active_rule_overrides,
    calendar_context,
    _deadline_result,
    _periods_for_service,
    _override_row,
    _based_on_matches,
)
from .foundation import TAX_SYSTEM_KEY
from .office_settings import (
    tax_system_label,
    _assert_tax_system,
)
from .alerts import (
    _office_owner_ids,
    _new_alert_rows,
)
from .obligations import SUBMITTED_LOCKED

# ── تعديل المكتب على اللائحة، والتمديد، والتزامات المكتب، والأحداث (#277) ────
#
# **اللائحةُ بياناتُ منصّةٍ لا تُعدَّل**، وتعديلُ المكتب عليها **صفٌّ إلحاقيّ** في
# `OfficeRuleOverride`: الساري = أحدثُ صفٍّ لكل (مكتب، نظام، كود)، و«رجّع للمنصة»
# صفٌّ `cleared` لا حذف — فالسجلُّ لا يُمحى.
#
# **والحسابُ واحد**: `_deadline_result` هي مدخلاتُ المحرّك الوحيدة، يقرؤها المولّد
# (`_deadline_items`) **وإعادةُ الحساب** (`_recompute_obligations`) معاً — فلا
# نسختان تفترقان عند أول تعديل. وما قُدِّم (`submitted`) لا يدخل إعادةَ الحساب
# أصلاً: «ما قُدِّم لا يغيّره تحديث اللائحة».

#: الحقولُ التي تُعاد كتابتها في الالتزام المحفوظ — ولا `status` ولا مبلغَ ولا لقطةَ
#: اسم. و`rule` معها: تحديثُ المنصة ينقل الصفَّ إلى السطر الجديد فيُكتب معه.
RECOMPUTED_OBLIGATION_FIELDS: tuple[str, ...] = (
    "rule",
    "legal_date",
    "official_date",
    "actual_deadline",
    "internal_deadline",
    "postponed",
    "warnings",
    "platform_official_date",
    "updated_at",
)

#: نصُّ سطرٍ سُحب من النسخة الجديدة — يُضاف إلى `warnings` ولا يغيّر تاريخاً.
PLATFORM_MISSING_LINE_WARNING = "السطر لم يعد في لائحة المنصة — راجع"

#: حدُّ التمديد الإلكترونيّ الذي يقبله تعديلُ المكتب (يوماً).
MAX_OVERRIDE_EXTENSION_DAYS = 60

#: سقفُ أيام سطر الحدث («بعد N يوماً من الحدث») — مدىً لا يومَ شهر. وحدُّه
#: معقوليّةٌ لا تاريخُ قانون: القانونُ في `rule_day` الأصليّ في اللائحة.
MAX_OVERRIDE_EVENT_DAYS = 180


def _latest_platform_rule(tax_system, rule_code):
    """سطرُ الكود في **أحدث نسخةٍ نُشرت** لنظام — مصدرُ اللقطة والتحقّق.

    الترتيبُ بتاريخ النشر لا بالسنة: «النسخة الجديدة» هي آخرُ ما نشرته المنصة لهذا
    السطر، وتصحيحُ 2026 يُنشر بعد لائحة 2027 فيكون هو الأحدث. والسنةُ والنسخةُ
    يكسران التعادل.
    """
    return (
        DeadlineRule.objects
        .filter(schedule__tax_system=tax_system, code=rule_code)
        .select_related("schedule")
        .order_by(
            "-schedule__published_on", "-schedule__year", "-schedule__version",
        )
        .first()
    )


def _override_based_on(rule) -> dict:
    """لقطةُ قيم المنصة وقت التعديل — بها يُقال «المنصة غيّرت موعداً أنت معدّله»."""
    return {
        "rule_kind": rule.rule_kind,
        "rule_day": rule.rule_day,
        "rule_month": rule.rule_month,
        "electronic_extension_days": rule.electronic_extension_days,
        "schedule_id": rule.schedule_id,
    }


def _clean_override_number(value, field, *, minimum, maximum):
    """عددٌ صحيحٌ في حدّيه، أو `None` («كالمنصة») — وإلا رفضٌ بالحقل."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValidationError({field: "عددٌ صحيحٌ مطلوب."})
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValidationError({field: "عددٌ صحيحٌ مطلوب."}) from None
    if not minimum <= number <= maximum:
        raise ValidationError({field: f"القيمةُ بين {minimum} و{maximum}."})
    return number


def _dates_snapshot(obligation) -> dict:
    """التواريخُ التي تُكتب في سجلّ التغيّر — نصوصاً ISO فلا تنسيقَ JSON يفترق."""
    snapshot = {
        "legal_date": obligation.legal_date.isoformat(),
        "official_date": obligation.official_date.isoformat(),
        "actual_deadline": obligation.actual_deadline.isoformat(),
        "internal_deadline": obligation.internal_deadline.isoformat(),
        "postponed": obligation.postponed,
        "platform_official_date": (
            None if obligation.platform_official_date is None
            else obligation.platform_official_date.isoformat()
        ),
    }
    if obligation.extended_to is not None:
        snapshot["extended_to"] = obligation.extended_to.isoformat()
    return snapshot


def _stream_obligation_result(
    obligation, *, client_service, context, system, bounds, streams,
):
    """نتيجةُ التزامٍ **دوريّ**: فترتُه من مجاري خدمته، ثم `_deadline_result`.

    مجاري كل خدمةٍ تُحسب مرّةً في النداء (`streams`) بمداها الكامل (`bounds`) —
    فلا استعلامَ لكل التزام. وفترةٌ لم تعد في المجاري (دوريةٌ تبدّلت أو سطرٌ
    سُحب) تُرجع `None`: لا تاريخَ يُخترَع.
    """
    periods = streams.get(client_service.pk)
    if periods is None:
        floor, end = bounds[client_service.pk]
        periods = {
            (start, finish): cadence
            for start, finish, _source, cadence in _periods_for_service(
                client_service,
                client_service.service.code,
                list(client_service.frequencies.all()),
                system=system,
                floor=min(
                    client_service.starts_on, client_service.responsible_from, floor,
                ),
                end=end,
                context=context,
            )
        }
        streams[client_service.pk] = periods
    cadence = periods.get((obligation.period_start, obligation.period_end))
    if cadence is None:
        return None
    return _deadline_result(
        obligation.client,
        rule=obligation.rule,
        custom_rule=obligation.custom_rule,
        override=(
            None if obligation.rule_id is None
            else context.overrides.get((system, obligation.rule_code))
        ),
        period_start=obligation.period_start,
        period_end=obligation.period_end,
        cadence=cadence,
        context=context,
        system=system,
    )


def _recomputed_warnings(obligation, result) -> list:
    """تحذيراتُ الإعادة: ما يحسبه المحرّك، ومعه «السطر لم يعد في اللائحة» إن كان مكتوباً.

    ذلك التحذيرُ يكتبه تحديثُ المنصة لا المحرّك، فالإعادةُ التي تستبدل `warnings`
    بنتيجة المحرّك وحدها كانت تمحوه. وحين ينقل التحديثُ الالتزامَ إلى نسخةٍ فيها
    السطرُ يُسقطه قبل الإعادة (`_apply_platform_updates`) فلا يبقى كاذباً.
    """
    warnings = list(result.warnings)
    if (
        PLATFORM_MISSING_LINE_WARNING in (obligation.warnings or [])
        and PLATFORM_MISSING_LINE_WARNING not in warnings
    ):
        warnings.append(PLATFORM_MISSING_LINE_WARNING)
    return warnings


def _recompute_obligations(obligations, *, context, reason, actor=None):
    """يُعيد حسابَ مواعيد التزاماتٍ محفوظة **بدالّة المحرّك نفسها** — بلا نسخةٍ ثانية.

    كلُّ التزامٍ يُطابَق بفترته في مجاري خدمته (`_periods_for_service`) فتُعرف
    دوريةُ الفترة (وهي ما يحكم أيامَ الإعداد)، ثم يُنادى `_deadline_result` بمدخلات
    المولّد نفسها. وما تغيّر فعلاً يُسجَّل في `ObligationDateChange`، ويُرجع النداءُ
    قائمةَ ما تغيّر وحدها.

    **ودفعةٌ واحدة**: مجاري كل خدمةٍ تُحسب مرّةً، والكتابةُ `bulk_update` واحدة،
    وأبكرُ داخليٍّ لكل شغلةٍ استعلامٌ واحد ثم `bulk_update` ثانٍ — فالكلفةُ لا تكبر
    بعدد الالتزامات. و`submitted` لا يدخل هنا أصلاً.
    """
    processed: list = []
    changed: list = []
    befores: dict[int, dict] = {}
    streams: dict[int, dict[tuple, str]] = {}
    # مدى كل خدمةٍ **من كل التزاماتها** لا من أوّلها: مكتبةٌ تُقرأ بترتيبٍ عشوائيّ
    # كانت تُسقط فتراتٍ لاحقة فتخرج الإعادةُ ناقصة.
    bounds: dict[int, tuple] = {}
    for obligation in obligations:
        service_id = obligation.client_service_id
        floor, end = bounds.get(
            service_id, (obligation.period_start, obligation.period_end),
        )
        bounds[service_id] = (
            min(floor, obligation.period_start),
            max(end, obligation.period_end),
        )
    for obligation in obligations:
        client = obligation.client
        system = context.setting(client, TAX_SYSTEM_KEY)
        if not system:
            continue
        if obligation.origin == OBLIGATION_ORIGIN_EVENT and obligation.event_id:
            # **فترةُ الحدث ليست في أيّ مجرى لائحة**، فتُحسب بالدالّة التي يقرؤها
            # التوليدُ نفسُه — وإلا سقطت الإعادةُ عليها بصمت (#277).
            result = _event_obligation_result(
                client, rule=obligation.rule,
                occurred_on=obligation.period_end,
                context=context, system=system,
            )
        else:
            result = _stream_obligation_result(
                obligation,
                client_service=obligation.client_service,
                context=context,
                system=system,
                bounds=bounds,
                streams=streams,
            )
        if result is None:
            continue
        before = _dates_snapshot(obligation)
        obligation.legal_date = result.legal_date
        obligation.official_date = result.official_date
        obligation.actual_deadline = result.actual_deadline
        obligation.internal_deadline = result.internal_deadline
        obligation.postponed = result.postponed
        obligation.warnings = _recomputed_warnings(obligation, result)
        obligation.platform_official_date = result.platform_official_date
        obligation.updated_at = timezone.now()
        processed.append(obligation)
        if _dates_snapshot(obligation) != before:
            befores[obligation.pk] = before
            changed.append(obligation)
    if processed:
        Obligation.objects.bulk_update(
            list(processed), list(RECOMPUTED_OBLIGATION_FIELDS),
        )
    if changed:
        actor_row = actor if getattr(actor, "pk", None) else None
        ObligationDateChange.objects.bulk_create([
            ObligationDateChange(
                tenant_id=obligation.tenant_id,
                obligation=obligation,
                reason=reason,
                before=befores[obligation.pk],
                after=_dates_snapshot(obligation),
                changed_by=actor_row,
            )
            for obligation in changed
        ])
        _reset_task_internal_deadlines({row.task_id for row in changed})
    return changed


def _reset_task_internal_deadlines(task_ids) -> None:
    """أبكرُ موعدٍ داخليٍّ لالتزامات كل شغلةٍ متغيّرة — استعلامٌ واحد وكتابةٌ واحدة."""
    if not task_ids:
        return
    earliest: dict[int, Any] = {}
    for task_id, internal in (
        Obligation.objects
        .filter(task_id__in=task_ids)
        .values_list("task_id", "internal_deadline")
    ):
        if task_id not in earliest or internal < earliest[task_id]:
            earliest[task_id] = internal
    touched = []
    for task in PeriodTask.objects.filter(pk__in=task_ids):
        earliest_day = earliest.get(task.pk)
        if earliest_day is None or earliest_day == task.internal_deadline:
            continue
        task.internal_deadline = earliest_day
        touched.append(task)
    if touched:
        PeriodTask.objects.bulk_update(touched, ["internal_deadline"])


def _recompute_for_code(tenant, rule_code, *, reason, actor=None, tax_system=None):
    """إعادةُ حساب كل التزامات المكتب **غير المقدَّمة** لكود سطرٍ — لا المقدَّم.

    و`tax_system` يقصرها على التزامات أسطر ذلك النظام: تعديلُ المكتب مفتاحُه
    `(النظام، الكود)`، فلا يمسّ التزاماً بالكود نفسه في النظام الآخر. والتزامُ
    المكتب الخاص (`rule=None`) يُنادى بلا نظام فيبقى داخلاً.
    """
    obligations = Obligation.objects.filter(
        tenant=tenant,
        rule_code=rule_code,
        status__in=(OBLIGATION_STATUS_PENDING, OBLIGATION_STATUS_NOT_REQUIRED),
    )
    if tax_system is not None:
        obligations = obligations.filter(rule__schedule__tax_system=tax_system)
    obligations = list(
        obligations
        .select_related(
            "client",
            "client_service__service",
            "task",
            "rule",
            "custom_rule",
        )
        .prefetch_related("client_service__frequencies")
    )
    if not obligations:
        return []
    context = calendar_context(tenant, [row.client for row in obligations])
    return _recompute_obligations(
        obligations, context=context, reason=reason, actor=actor,
    )


def set_rule_override(
    tenant, *, tax_system, rule_code, rule_day=None, rule_month=None,
    electronic_extension_days=None, note="", actor,
) -> dict:
    """**يعدّل المكتب سطرَ اللائحة** على مسؤوليته: صفٌّ جديد، ثم إعادةُ حساب غير المقدَّم.

    المكتبُ يعدّل الأيامَ وحدها: `rule_day`/`rule_month`/`electronic_extension_days`،
    و`None` تعني «كالمنصة». ونوعُ القاعدة (`rule_kind`) يبقى من اللقطة — تغييرُه
    تغييرُ قانونٍ لا تأخيرُ موعد.

    **والملاحظةُ إلزامية**: التعديلُ قرارٌ على مسؤوليّة المكتب، وقرارٌ بلا سببٍ
    مكتوبٍ لا يُفسَّر بعد شهرين — والواجهةُ تطلبه، والخادمُ يرفض غيابه.

    وتحقّقان قبل الكتابة: الكودُ موجودٌ في نسخة المنصة (وإلا كان تعديلاً على لا
    شيء)، والقيمُ في حدودها.

    ويُرجع `{"override": …، "changed_obligations": N}` — و`N` عدّادُ ما تغيّر
    تاريخُه فعلاً، لا كلَّ ما مُسّ.
    """
    _assert_tax_system(tax_system)
    rule = _latest_platform_rule(tax_system, rule_code)
    if rule is None:
        raise ValidationError({
            "code": (
                f"السطر «{rule_code}» غير موجود في لائحة "
                f"{tax_system_label(tax_system)}."
            ),
        })
    if rule.rule_kind == RULE_KIND_DAYS_AFTER_EVENT:
        # سطرُ الحدث: `rule_day` **مدىً بالأيام بعد الحدث** لا يومَ شهر.
        clean_day = _clean_override_number(
            rule_day, "rule_day", minimum=0, maximum=MAX_OVERRIDE_EVENT_DAYS,
        )
    else:
        clean_day = _clean_override_number(
            rule_day, "rule_day", minimum=1, maximum=31,
        )
    if clean_day is not None and rule.rule_kind == RULE_KIND_END_OF_PERIOD:
        # المحرّكُ يُرجع نهايةَ الفترة لهذا النوع ولا يقرأ اليوم — فقبولُه كتابةٌ بلا أثر.
        raise ValidationError({
            "rule_day": "هذا الموعد آخرُ يومٍ في الفترة — لا يومَ يُعدَّل فيه.",
        })
    clean_month = _clean_override_number(rule_month, "rule_month", minimum=1, maximum=12)
    if clean_month is not None and rule.rule_kind != RULE_KIND_MONTH_DAY_NEXT_YEAR:
        raise ValidationError({
            "rule_month": (
                "شهرُ القاعدة لسطر «يوم في السنة التالية» وحده — غيره يومٌ في شهر."
            ),
        })
    clean_extension = _clean_override_number(
        electronic_extension_days, "electronic_extension_days",
        minimum=0, maximum=MAX_OVERRIDE_EXTENSION_DAYS,
    )
    clean_note = (note or "").strip()
    if not clean_note:
        raise ValidationError({"note": "ملاحظة التعديل مطلوبة — القرارُ يُفسَّر بها."})
    with transaction.atomic():
        override = OfficeRuleOverride.objects.create(
            tenant=tenant,
            tax_system=tax_system,
            rule_code=rule_code,
            rule_day=clean_day,
            rule_month=clean_month,
            electronic_extension_days=clean_extension,
            based_on=_override_based_on(rule),
            note=clean_note,
            created_by=actor if getattr(actor, "pk", None) else None,
        )
        changed = _recompute_for_code(
            tenant, rule_code, reason=OBLIGATION_CHANGE_OFFICE_OVERRIDE, actor=actor,
            tax_system=tax_system,
        )
    return {"override": _override_row(override), "changed_obligations": len(changed)}


def clear_rule_override(tenant, *, tax_system, rule_code, actor) -> dict:
    """**«رجّع لتاريخ المنصة»** — صفٌّ `cleared=True` ثم الإعادةُ نفسها. لا حذف."""
    _assert_tax_system(tax_system)
    rule = _latest_platform_rule(tax_system, rule_code)
    if rule is None:
        raise ValidationError({
            "code": f"السطر «{rule_code}» غير موجود في لائحة المنصة.",
        })
    with transaction.atomic():
        override = OfficeRuleOverride.objects.create(
            tenant=tenant,
            tax_system=tax_system,
            rule_code=rule_code,
            cleared=True,
            based_on=_override_based_on(rule),
            note="رجّع للمنصة",
            created_by=actor if getattr(actor, "pk", None) else None,
        )
        changed = _recompute_for_code(
            tenant, rule_code, reason=OBLIGATION_CHANGE_OFFICE_OVERRIDE, actor=actor,
            tax_system=tax_system,
        )
    return {"override": _override_row(override), "changed_obligations": len(changed)}


def keep_rule_override(tenant, *, tax_system, rule_code, actor) -> dict:
    """**«أُبقي تاريخي»** — صفٌّ بالقيم نفسها ولقطةٍ من النسخة السارية.

    فيصير الساري الجديد ويسقط تنبيهُ «تُبقي تاريخك أم تأخذ الجديد؟» بلا أن يتغيّر
    تاريخُ التزامٍ واحد. ولا تعديلَ ساري ⇒ رفضٌ بالطريق الصحيح: «تأخذ الجديد» هو
    `clear_rule_override`.
    """
    _assert_tax_system(tax_system)
    current = active_rule_overrides(tenant).get((tax_system, rule_code))
    if current is None:
        raise ValidationError({
            "code": (
                "لا تعديلَ سارياً لهذا السطر — و«تأخذ الجديد» هو «رجّع للمنصة»."
            ),
        })
    rule = _latest_platform_rule(tax_system, rule_code)
    with transaction.atomic():
        override = OfficeRuleOverride.objects.create(
            tenant=tenant,
            tax_system=tax_system,
            rule_code=rule_code,
            rule_day=current.rule_day,
            rule_month=current.rule_month,
            electronic_extension_days=current.electronic_extension_days,
            based_on=(
                _override_based_on(rule) if rule is not None else dict(current.based_on)
            ),
            note=current.note,
            created_by=actor if getattr(actor, "pk", None) else None,
        )
        changed = _recompute_for_code(
            tenant, rule_code, reason=OBLIGATION_CHANGE_OFFICE_OVERRIDE, actor=actor,
            tax_system=tax_system,
        )
    return {"override": _override_row(override), "changed_obligations": len(changed)}


def _append_warnings(obligations, warning) -> int:
    """يُضيف تنبيهاً **مرّةً**: تشغيلٌ ثانٍ لا يكرّره، ولا يمحو تنبيهات المحرّك."""
    touched = []
    for obligation in obligations:
        warnings = list(obligation.warnings or [])
        if warning in warnings:
            continue
        obligation.warnings = [*warnings, warning]
        obligation.updated_at = timezone.now()
        touched.append(obligation)
    if touched:
        Obligation.objects.bulk_update(touched, ["warnings", "updated_at"])
    return len(touched)


def _override_conflict_candidates(overrides, *, label) -> list[tuple[str, str, str]]:
    """«المنصة غيّرت موعداً أنت معدّله» — **مستقلٌّ عن نقل الالتزامات**.

    التنبيهُ قرارُ مكتبٍ لا نتيجةَ تحديث: يُفحص **كلُّ تعديلٍ ساري × سطرِه في
    النسخة السارية لنظامه**، ولو لم يكن للمكتب التزامٌ غيرُ مقدَّمٍ يُنقل أصلاً.

    والشرط: نسخةٌ **أحدث** (بـ`version` أعلى) من نسخة اللقطة، وقيمُ سطرها لا
    تطابق `based_on`. فنسخةٌ جديدةٌ نسخت السطر حرفاً لا تُنبِّه؛ والتعديلُ يسري على
    كل سنوات نظامه، فنسخةٌ أحدثُ لأيّ سنةٍ يخالف سطرُها `based_on` تُنبِّه.

    والكلفةُ ثابتة: نسخُ الأنظمة المعنيّة استعلامٌ واحد، ونسخُ اللقطات استعلامٌ
    واحد، وأسطرُها استعلامٌ واحد — لا استعلامَ لكل تعديل.
    """
    systems = {override.tax_system for override in overrides.values()}
    if not systems:
        return []
    current: dict[tuple[str, int], Any] = {}
    for schedule in (
        DeadlineSchedule.objects
        .filter(tax_system__in=systems)
        .order_by("tax_system", "year", "-version")
    ):
        current.setdefault((schedule.tax_system, schedule.year), schedule)
    snapshot_ids = {
        (override.based_on or {}).get("schedule_id")
        for override in overrides.values()
    } - {None}
    snapshot_versions = dict(
        DeadlineSchedule.objects
        .filter(pk__in=snapshot_ids)
        .values_list("pk", "version"),
    )
    codes = {code for _system, code in overrides}
    rules = {
        (rule.schedule_id, rule.code): rule
        for rule in DeadlineRule.objects.filter(
            schedule__in=list(current.values()), code__in=codes,
        )
    }
    candidates: list[tuple[str, str, str]] = []
    for (system, code), override in overrides.items():
        snapshot = override.based_on or {}
        snapshot_version = snapshot_versions.get(snapshot.get("schedule_id"), 0)
        for (tax_system, _year), schedule in current.items():
            if tax_system != system or schedule.version <= snapshot_version:
                continue
            rule = rules.get((schedule.pk, code))
            if rule is None or _based_on_matches(snapshot, rule):
                continue
            candidates.append((
                OFFICE_ALERT_KIND_OVERRIDE_PLATFORM_CHANGED,
                f"override:{override.pk}:schedule:{schedule.pk}",
                (
                    f"المنصة غيّرت موعداً أنت معدّله: {rule.name} ({label(system)}) "
                    "— تُبقي تاريخك أم تأخذ الجديد؟"
                ),
            ))
            break
    return candidates


def _apply_platform_updates(tenant, *, day, context) -> dict:
    """**تحديثُ المنصة للائحة**: «التحديث» = نسخةٌ أحدث، والالتزامُ غيرُ المقدَّم يلحقها.

    كلُّ التزامٍ `pending`/`not_required` يشير إلى نسخةٍ ليست السارية لنظام زبونه
    وسنة `period_end`:

    - سطرُ كوده موجودٌ في النسخة السارية ⇒ يُنقل إليه ويُعاد حسابه (`platform_update`).
    - سطرُه غاب من الجديد ⇒ لا تاريخَ يتغيّر، وتُضاف `warnings` وحدها.

    **والمقدَّمُ لا يُمسّ** ولا يُنقل سطرُه. والكلفةُ ثابتة: التزاماتُ المكتب استعلامٌ
    واحد، وأسطرُ النسخ الجديدة استعلامٌ واحد مجمَّعةً بالكود، والكتابةُ دفعةٌ واحدة
    (`_recompute_obligations`). ولا `UPDATE … WHERE id IN (SELECT … من الجدول نفسه)`.

    ويُرجع `{schedule_id: (schedule, عددُ ما تغيّر تاريخُه)}` لتُبنى عليه تنبيهاتُ
    اللائحة.
    """
    obligations = list(
        Obligation.objects
        .filter(
            tenant=tenant,
            status__in=(OBLIGATION_STATUS_PENDING, OBLIGATION_STATUS_NOT_REQUIRED),
            rule__isnull=False,
        )
        .select_related(
            "rule__schedule",
            "client",
            "client_service__service",
            "task",
        )
        .prefetch_related("client_service__frequencies")
    )
    stale = []
    for obligation in obligations:
        system = context.setting(obligation.client, TAX_SYSTEM_KEY)
        if not system:
            continue
        schedule = context.schedule(system, obligation.period_end.year)[0]
        if schedule is None or obligation.rule.schedule_id == schedule.pk:
            continue
        stale.append((obligation, schedule))
    if not stale:
        return {}
    wanted: dict[int, set] = {}
    for obligation, schedule in stale:
        wanted.setdefault(schedule.pk, set()).add(obligation.rule_code)
    rules = {
        (rule.schedule_id, rule.code): rule
        for rule in DeadlineRule.objects.filter(
            schedule_id__in=list(wanted),
            code__in={code for codes in wanted.values() for code in codes},
        )
    }
    moved: list = []
    missing: list = []
    schedules: dict[int, Any] = {}
    for obligation, schedule in stale:
        rule = rules.get((schedule.pk, obligation.rule_code))
        if rule is None:
            missing.append(obligation)
            continue
        obligation.rule = rule
        # السطرُ عاد في النسخة السارية: تحذيرُ «لم يعد» السابقُ لم يعد صادقاً.
        obligation.warnings = [
            warning for warning in (obligation.warnings or [])
            if warning != PLATFORM_MISSING_LINE_WARNING
        ]
        moved.append(obligation)
        schedules[schedule.pk] = schedule
    _append_warnings(missing, PLATFORM_MISSING_LINE_WARNING)
    if not moved:
        return {}
    changed = _recompute_obligations(
        moved, context=context, reason=OBLIGATION_CHANGE_PLATFORM_UPDATE,
    )
    counts: dict[int, int] = {pk: 0 for pk in schedules}
    for obligation in changed:
        schedule_id = obligation.rule.schedule_id
        if schedule_id in counts:
            counts[schedule_id] += 1
    return {
        schedule_id: (schedules[schedule_id], count)
        for schedule_id, count in counts.items()
    }


def _generate_schedule_alerts(tenant, *, day, context, schedule_changes=None) -> int:
    """تنبيهاتُ اللائحة لأصحاب المكتب (`MANAGER_ROLE` النشطون) — بلا زبونٍ ولا مبلغ.

    - `schedule_dates_changed` **مرّةً لكل نسخةٍ** تغيّر بها التزامٌ واحدٌ على الأقل
      («تغيّر موعد N التزامات»)، و`ref_key="schedule:<id>"` — فالفرادةُ غيرُ
      المشروطة تمنع التكرار بتشغيلٍ ثانٍ.
    - `override_platform_changed` لكل تعديلٍ ساري تختلف لقطتُه `based_on` عن قيم
      السطر في النسخة السارية — «تُبقي تاريخك أم تأخذ الجديد؟»،
      و`ref_key="override:<id>:schedule:<sid>"`.

    ونوعاهما خارج `RESOLVED_ALERT_KINDS` فيبقيان حتى «شفته» — ويسقط الثاني وحده
    على القراءة إن لم يعد التعديلُ سارياً (`_live_override_alerts_q`).
    """
    recipients = _office_owner_ids(tenant)
    if not recipients:
        return 0
    candidates: list[tuple[str, str, str]] = []
    for schedule, count in (schedule_changes or {}).values():
        if count <= 0:
            continue
        candidates.append((
            OFFICE_ALERT_KIND_SCHEDULE_DATES_CHANGED,
            f"schedule:{schedule.pk}",
            (
                f"تغيّر موعد {count} التزامات في لائحة "
                f"{tax_system_label(schedule.tax_system)} لسنة {schedule.year}"
            ),
        ))
    # **قرارُ المكتب مستقلٌّ عن النقل**: يُفحص كلُّ تعديلٍ ساري ولو لم يُنقل التزام.
    candidates.extend(
        _override_conflict_candidates(context.overrides, label=tax_system_label),
    )
    if not candidates:
        return 0
    ref_keys = {ref_key for _kind, ref_key, _message in candidates}
    existing = set(
        OfficeAlert.objects
        .filter(
            tenant=tenant,
            kind__in=(
                OFFICE_ALERT_KIND_SCHEDULE_DATES_CHANGED,
                OFFICE_ALERT_KIND_OVERRIDE_PLATFORM_CHANGED,
            ),
            ref_key__in=ref_keys,
        )
        .values_list("recipient_id", "kind", "ref_key"),
    )
    rows: list = []
    for kind, ref_key, message in candidates:
        rows.extend(_new_alert_rows(
            tenant=tenant,
            kind=kind,
            ref_key=ref_key,
            recipients=recipients,
            message=message,
            day=day,
            client=None,
            task=None,
            obligation=None,
            existing=existing,
        ))
    if not rows:
        return 0
    OfficeAlert.objects.bulk_create(rows, ignore_conflicts=True)
    return len(rows)


def _log_obligation_change(obligation, *, description, metadata, actor) -> None:
    """أثرُ التمديد وإلغائه في سجلّ **الزبون** — الوجهةُ التي يفتحها المكتب."""
    log_activity(
        action="update",
        entity_type="office_client",
        entity_id=obligation.client_id,
        entity_label=obligation.client.name,
        description=description,
        metadata=metadata,
        tenant=obligation.tenant,
        user=actor,
    )


def extend_obligation(obligation, *, until, note, actor) -> Obligation:
    """**«مدّد»**: تاريخٌ وملاحظة — يُسكِت الأحمرَ إلى الموعد الجديد.

    المنتظرُ وحده يُمدَّد: «انقدّم» نهائيٌّ، و«مش لازم هالفترة» تُرجَّع أوّلاً.
    والموعدُ الجديد **بعد الفعليّ** وملاحظتُه مطلوبة — تمديدٌ بلا سببٍ مكتوبٍ رقمٌ
    لا يُفسَّر بعد شهرين. والتاريخُ الرسميُّ لا يُكتب فوقه: التمديدُ قرارٌ زائدٌ
    يُلغى فيُرجع الفعليَّ كما كان.
    """
    if obligation.status == OBLIGATION_STATUS_SUBMITTED:
        raise ValidationError({"status": SUBMITTED_LOCKED})
    if obligation.status != OBLIGATION_STATUS_PENDING:
        raise ValidationError({"status": "مش لازم: رجّعها أولاً ثم مدّد."})
    if until is None:
        raise ValidationError({"until": "تاريخ التمديد مطلوب."})
    if until <= obligation.actual_deadline:
        raise ValidationError({
            "until": "التمديد بعد الموعد الفعلي — وما قبله تقديمٌ لا تمديد.",
        })
    clean_note = (note or "").strip()
    if not clean_note:
        raise ValidationError({"note": "ملاحظة التمديد مطلوبة."})
    before = _dates_snapshot(obligation)
    with transaction.atomic():
        obligation.extended_to = until
        obligation.extension_note = clean_note
        obligation.extended_by = actor if getattr(actor, "pk", None) else None
        obligation.extended_at = timezone.now()
        obligation.save(update_fields=[
            "extended_to",
            "extension_note",
            "extended_by",
            "extended_at",
            "updated_at",
        ])
        ObligationDateChange.objects.create(
            tenant=obligation.tenant,
            obligation=obligation,
            reason=OBLIGATION_CHANGE_EXTENSION,
            before=before,
            after=_dates_snapshot(obligation),
            changed_by=obligation.extended_by,
        )
    _log_obligation_change(
        obligation,
        description=(
            f"تمديد «{obligation.name}» في {obligation.client.name} إلى {until}"
        ),
        metadata={
            "obligation": obligation.pk,
            "until": until.isoformat(),
            "from": obligation.actual_deadline.isoformat(),
        },
        actor=actor,
    )
    return obligation


def clear_obligation_extension(obligation, *, actor) -> Obligation:
    """**«ألغِ التمديد»**: يرجع إلى الموعد الفعليّ، بصفٍّ `extension_cleared`."""
    if obligation.status == OBLIGATION_STATUS_SUBMITTED:
        raise ValidationError({"status": SUBMITTED_LOCKED})
    if obligation.extended_to is None:
        raise ValidationError({"status": "لا تمديدَ لهذا الالتزام لتُلغى."})
    before = _dates_snapshot(obligation)
    with transaction.atomic():
        obligation.extended_to = None
        obligation.extension_note = ""
        obligation.extended_by = None
        obligation.extended_at = None
        obligation.save(update_fields=[
            "extended_to",
            "extension_note",
            "extended_by",
            "extended_at",
            "updated_at",
        ])
        ObligationDateChange.objects.create(
            tenant=obligation.tenant,
            obligation=obligation,
            reason=OBLIGATION_CHANGE_EXTENSION_CLEARED,
            before=before,
            after=_dates_snapshot(obligation),
            changed_by=actor if getattr(actor, "pk", None) else None,
        )
    _log_obligation_change(
        obligation,
        description=(
            f"إلغاء تمديد «{obligation.name}» في {obligation.client.name} — "
            f"الموعد الفعليّ {obligation.actual_deadline}"
        ),
        metadata={
            "obligation": obligation.pk,
            "to": obligation.actual_deadline.isoformat(),
        },
        actor=actor,
    )
    return obligation


def _event_obligation_result(client, *, rule, occurred_on, context, system):
    """موعدُ التزام حدثٍ — **دالّةٌ واحدة** يقرؤها التوليدُ وإعادةُ الحساب.

    فترةُ الحدث (يومُ وقوعه، يومُ وقوعه) ليست في أيّ مجرى لائحةٍ، فتُحسب بقاعدة
    `days_after_event` وأيامِ الدورية الشهرية، وموعدُها الداخليُّ **لا يسبق يومَ
    الحدث** (`max`) — فلا نسخةَ ثانية من هذا الحساب في مسارٍ آخر ولا في الإعادة.
    """
    result = _deadline_result(
        client,
        rule=rule,
        override=context.overrides.get((system, rule.code)),
        period_start=occurred_on,
        period_end=occurred_on,
        cadence=FREQUENCY_MONTHLY,
        context=context,
        system=system,
    )
    if result is None:
        return None
    return replace(
        result, internal_deadline=max(occurred_on, result.internal_deadline),
    )
