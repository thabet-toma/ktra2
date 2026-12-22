"""سياسة تقييم الأداء (210-D): نسخها والتحقق منها ومعاينتها وتفعيلها."""
import datetime
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.db.models import Max, Q
from django.utils import timezone

from ..models import (
    PerformanceEvaluationPolicy,
    PerformanceEvaluationPolicyEvent,
)
from .foundation import (
    _UNSET,
    PerformanceEvaluationPolicyError,
    PerformanceEvaluationPolicyConflict,
)
from .performance import (
    ALL_PILOT_PERFORMANCE_AXES,
    DEFAULT_PILOT_AXIS_WEIGHTS,
)

# ==============================================================================
# التذكرة 210-D (تابع): سياسة تقييم الـpilot — إدارة النسخ (§٥، §٨، §١١)
# ==============================================================================


def _validate_pilot_weights(weights) -> dict[str, Decimal]:
    """يتحقق أن أوزان المحاور الأربعة أرقامٌ غير سالبة ومجموعها 100.00% بالضبط.

    فحصُ المجموع هنا **لحظة الكتابة** (مسودة/تفعيل) — منفصلٌ عن إعادة التوزيع
    وقت الحساب الشهري (`redistribute_axis_weights`) التي تُسقط محوراً غير منطبق
    وتعيد توزيع وزنه؛ فحصنا هنا يضمن أن ما يكتبه السوبر أدمن نفسه صحيحٌ ابتداءً.
    """
    weights = weights or {}
    validated: dict[str, Decimal] = {}
    total = Decimal("0.00")
    for axis in ALL_PILOT_PERFORMANCE_AXES:
        raw = weights.get(axis, DEFAULT_PILOT_AXIS_WEIGHTS[axis])
        try:
            dec = Decimal(str(raw))
        except (InvalidOperation, TypeError, ValueError):
            raise PerformanceEvaluationPolicyError("invalid_weight", f"وزن غير صالح للمحور {axis}.")
        if not dec.is_finite() or dec < Decimal("0.00"):
            raise PerformanceEvaluationPolicyError("invalid_weight", f"وزن المحور {axis} لا يكون سالباً.")
        validated[axis] = dec
        total += dec
    if total != Decimal("100.00"):
        raise PerformanceEvaluationPolicyError(
            "weights_must_total_100",
            f"مجموع أوزان المحاور يجب أن يساوي 100% بالضبط (الحالي {total}).",
        )
    return validated


def _evaluation_policy_event_details(policy: PerformanceEvaluationPolicy) -> dict:
    return {
        "specialty": policy.specialty,
        "weights": policy.weights,
        "min_sample_size": policy.min_sample_size,
        "review_grace_period_hours": policy.review_grace_period_hours,
        "presence_min_hours_per_day": str(policy.presence_min_hours_per_day),
        "presence_day_cap_percent": policy.presence_day_cap_percent,
    }


def _log_evaluation_policy_event(policy, *, action, actor=None, correlation_id="", details=None):
    return PerformanceEvaluationPolicyEvent.objects.create(
        policy=policy,
        action=action,
        actor=actor if getattr(actor, "pk", None) else None,
        correlation_id=str(correlation_id or "")[:64],
        details=details or {},
    )


def get_active_performance_evaluation_policy(specialty: str = "", at: datetime.datetime | None = None):
    """نسخة سياسة تقييم الـpilot السارية لتخصص، بنفس اصطلاح `get_active_subscription_policy`."""
    moment = at or timezone.now()
    in_effect = (
        PerformanceEvaluationPolicy.objects
        .filter(status=PerformanceEvaluationPolicy.Status.ACTIVE, effective_from__lte=moment)
        .filter(Q(effective_to__isnull=True) | Q(effective_to__gt=moment))
    )
    specialty = str(specialty or "").strip()[:100]
    if specialty:
        specific = in_effect.filter(specialty=specialty).order_by("-version").first()
        if specific is not None:
            return specific
    return in_effect.filter(specialty="").order_by("-version").first()


def get_default_pilot_policy_dict(specialty: str = "") -> dict:
    """قاموس سياسة الـpilot الافتراضي (جدول القيم الافتراضية) حين لا توجد نسخة منشورة بعد."""
    return {
        "specialty": specialty,
        "weights": {k: float(v) for k, v in DEFAULT_PILOT_AXIS_WEIGHTS.items()},
        "min_sample_size": 5,
        "review_grace_period_hours": 48,
        # من `_meta` لا رقماً مكتوباً: نسخةٌ ثانيةٌ من الافتراض تتباعد عن النموذج
        # بصمتٍ عند أوّل تعديل (عيبٌ أُصلح في 210-D بعينه).
        "presence_min_hours_per_day": float(
            PerformanceEvaluationPolicy._meta.get_field("presence_min_hours_per_day").default
        ),
        "presence_day_cap_percent": int(
            PerformanceEvaluationPolicy._meta.get_field("presence_day_cap_percent").default
        ),
    }


def _validate_presence_policy(min_hours, cap_percent) -> tuple[Decimal, int]:
    """عتبةُ الحضورِ اليوميّةُ وسقفُ درجةِ اليوم — بمداهما المعنويّ.

    **والسقفُ لا ينزل تحت المئة**: سقفٌ 90٪ يعني أن الموظّفَ الذي أدّى العتبةَ
    كاملةً يُخصَم منه عشرةٌ في المئة أبداً، وهو خصمٌ لا يستطيع أحدٌ الخروجَ منه —
    نقيضُ «ما زاد علاماتٌ أكثر». وصفرُ عتبةٍ مسموحٌ وهو إطفاءُ الأثرِ كلِّه.
    """
    try:
        hours = Decimal(str(min_hours))
        cap = int(cap_percent)
    except (TypeError, ValueError, InvalidOperation):
        raise PerformanceEvaluationPolicyError(
            "invalid_presence_policy", "عتبةُ الحضور ساعاتٌ عشريّةٌ وسقفُها عددٌ صحيح.",
        )
    if hours < Decimal("0") or hours > Decimal("24"):
        raise PerformanceEvaluationPolicyError(
            "invalid_presence_policy", "عتبةُ الحضور بين صفرٍ و٢٤ ساعة (والصفرُ يُطفئ أثرَ الحضور).",
        )
    if cap < 100 or cap > 300:
        raise PerformanceEvaluationPolicyError(
            "invalid_presence_policy", "سقفُ درجةِ اليوم بين ١٠٠٪ و٣٠٠٪ — وما دون المئة خصمٌ لا مخرجَ منه.",
        )
    return hours.quantize(Decimal("0.01")), cap


def create_performance_evaluation_policy_draft(
    *,
    actor=None,
    specialty: str = "",
    weights=None,
    min_sample_size=_UNSET,
    review_grace_period_hours=_UNSET,
    presence_min_hours_per_day=_UNSET,
    presence_day_cap_percent=_UNSET,
    correlation_id: str = "",
    cloned_from=None,
) -> PerformanceEvaluationPolicy:
    """ينشئ نسخة مسودة مؤرخة من سياسة تقييم الـpilot — لا `select_for_update`
    لحساب رقم النسخة، كنمط `create_service_unit_catalog_draft` بالضبط.
    """
    validated_weights = _validate_pilot_weights(
        weights if weights is not None else {k: float(v) for k, v in DEFAULT_PILOT_AXIS_WEIGHTS.items()}
    )
    if min_sample_size is _UNSET:
        min_sample_size = PerformanceEvaluationPolicy._meta.get_field("min_sample_size").default
    if review_grace_period_hours is _UNSET:
        review_grace_period_hours = PerformanceEvaluationPolicy._meta.get_field("review_grace_period_hours").default
    if presence_min_hours_per_day is _UNSET:
        presence_min_hours_per_day = PerformanceEvaluationPolicy._meta.get_field("presence_min_hours_per_day").default
    if presence_day_cap_percent is _UNSET:
        presence_day_cap_percent = PerformanceEvaluationPolicy._meta.get_field("presence_day_cap_percent").default
    presence_min_hours_per_day, presence_day_cap_percent = _validate_presence_policy(
        presence_min_hours_per_day, presence_day_cap_percent,
    )
    try:
        min_sample_size = int(min_sample_size)
        review_grace_period_hours = int(review_grace_period_hours)
    except (TypeError, ValueError):
        raise PerformanceEvaluationPolicyError("invalid_integer", "حد العينة ومهلة المراجعة أعداد صحيحة.")
    if min_sample_size < 1 or review_grace_period_hours < 0:
        raise PerformanceEvaluationPolicyError("invalid_integer", "حد العينة ومهلة المراجعة يجب أن تكونا صالحتين.")

    last_version = PerformanceEvaluationPolicy.objects.aggregate(Max("version"))["version__max"] or 0
    try:
        with transaction.atomic():
            policy = PerformanceEvaluationPolicy.objects.create(
                version=last_version + 1,
                status=PerformanceEvaluationPolicy.Status.DRAFT,
                specialty=str(specialty or "").strip()[:100],
                weights={k: str(v) for k, v in validated_weights.items()},
                min_sample_size=min_sample_size,
                review_grace_period_hours=review_grace_period_hours,
                presence_min_hours_per_day=presence_min_hours_per_day,
                presence_day_cap_percent=presence_day_cap_percent,
                created_by=actor if getattr(actor, "pk", None) else None,
            )
    except IntegrityError:
        raise PerformanceEvaluationPolicyConflict(
            "policy_version_conflict", "تعذر إنشاء نسخة سياسة تقييم جديدة؛ أعد المحاولة.",
        )
    details = {"after": _evaluation_policy_event_details(policy)}
    if cloned_from is not None:
        details["source_policy_id"] = cloned_from.pk
    _log_evaluation_policy_event(
        policy,
        action=(
            PerformanceEvaluationPolicyEvent.Action.CLONED if cloned_from is not None
            else PerformanceEvaluationPolicyEvent.Action.CREATED
        ),
        actor=actor, correlation_id=correlation_id, details=details,
    )
    return policy


def clone_performance_evaluation_policy_to_draft(*, policy, actor=None, correlation_id: str = ""):
    """ينسخ نسخة نشطة أو منتهية إلى مسودة جديدة — النسخ الأخرى لا تُعدَّل أبداً."""
    source = PerformanceEvaluationPolicy.objects.get(pk=getattr(policy, "pk", policy))
    return create_performance_evaluation_policy_draft(
        actor=actor,
        specialty=source.specialty,
        weights=source.weights,
        min_sample_size=source.min_sample_size,
        review_grace_period_hours=source.review_grace_period_hours,
        presence_min_hours_per_day=source.presence_min_hours_per_day,
        presence_day_cap_percent=source.presence_day_cap_percent,
        correlation_id=correlation_id,
        cloned_from=source,
    )


@transaction.atomic
def update_performance_evaluation_policy_draft(*, policy, actor=None, correlation_id: str = "", **changes):
    """يعدّل المسودة فقط؛ النسخ النشطة والمنتهية غير قابلة للتغيير."""
    allowed = {
        "specialty", "weights", "min_sample_size", "review_grace_period_hours",
        "presence_min_hours_per_day", "presence_day_cap_percent",
    }
    if set(changes) - allowed:
        raise PerformanceEvaluationPolicyError("unsupported_field", "يوجد حقل سياسة غير مسموح بتعديله.")
    locked = PerformanceEvaluationPolicy.objects.select_for_update().get(pk=getattr(policy, "pk", policy))
    if locked.status != PerformanceEvaluationPolicy.Status.DRAFT:
        raise PerformanceEvaluationPolicyConflict("policy_immutable", "لا يمكن تعديل سياسة مفعلة أو منتهية.")

    before = _evaluation_policy_event_details(locked)
    validated_weights = _validate_pilot_weights(changes.get("weights", locked.weights))
    try:
        min_sample_size = int(changes.get("min_sample_size", locked.min_sample_size))
        review_grace_period_hours = int(changes.get("review_grace_period_hours", locked.review_grace_period_hours))
    except (TypeError, ValueError):
        raise PerformanceEvaluationPolicyError("invalid_integer", "حد العينة ومهلة المراجعة أعداد صحيحة.")
    if min_sample_size < 1 or review_grace_period_hours < 0:
        raise PerformanceEvaluationPolicyError("invalid_integer", "حد العينة ومهلة المراجعة يجب أن تكونا صالحتين.")

    presence_hours, presence_cap = _validate_presence_policy(
        changes.get("presence_min_hours_per_day", locked.presence_min_hours_per_day),
        changes.get("presence_day_cap_percent", locked.presence_day_cap_percent),
    )

    locked.specialty = str(changes.get("specialty", locked.specialty) or "").strip()[:100]
    locked.weights = {k: str(v) for k, v in validated_weights.items()}
    locked.min_sample_size = min_sample_size
    locked.review_grace_period_hours = review_grace_period_hours
    locked.presence_min_hours_per_day = presence_hours
    locked.presence_day_cap_percent = presence_cap
    locked.save(update_fields=[
        "specialty", "weights", "min_sample_size", "review_grace_period_hours",
        "presence_min_hours_per_day", "presence_day_cap_percent", "updated_at",
    ])
    _log_evaluation_policy_event(
        locked, action=PerformanceEvaluationPolicyEvent.Action.UPDATED, actor=actor, correlation_id=correlation_id,
        details={"before": before, "after": _evaluation_policy_event_details(locked)},
    )
    return locked


def preview_performance_evaluation_policy(*, policy) -> dict:
    """يعيد أثر المسودة: النسخة النشطة الحالية وفروق الحقول — قراءة صرفة."""
    draft = PerformanceEvaluationPolicy.objects.get(pk=getattr(policy, "pk", policy))
    active = get_active_performance_evaluation_policy(specialty=draft.specialty)
    compared_fields = ("specialty", "weights", "min_sample_size", "review_grace_period_hours")
    diff = {}
    for field in compared_fields:
        draft_value = getattr(draft, field)
        active_value = getattr(active, field) if active else None
        if draft_value != active_value:
            diff[field] = {"active": active_value, "draft": draft_value}
    return {
        "draft": draft,
        "active": active,
        "diff": diff,
        "note": "معاينة فقط: لا تتغيّر أي لقطةٍ محسوبة سابقاً؛ الأثر يسري على الفترات القادمة فقط.",
    }


@transaction.atomic
def activate_performance_evaluation_policy(
    *, policy, actor=None, activation_reason: str = "", correlation_id: str = "", effective_from=None,
) -> PerformanceEvaluationPolicy:
    """يفعّل مسودة سياسة تقييم بسبب إلزامي — على نمط `activate_service_unit_catalog` بالضبط.

    منعُ تداخل الإصدارات لكل نطاق (`specialty`) تحت قفل صريح، ورفضُ مجموع أوزانٍ
    لا يساوي 100% (`_validate_pilot_weights` أعلاه، مُطبَّقٌ مسبقاً في الكتابة).
    """
    activation_reason = str(activation_reason or "").strip()
    if not activation_reason:
        raise PerformanceEvaluationPolicyError("activation_reason_required", "سبب التفعيل مطلوب.")
    locked_policies = list(PerformanceEvaluationPolicy.objects.select_for_update().order_by("pk"))
    locked = next((row for row in locked_policies if row.pk == getattr(policy, "pk", policy)), None)
    if locked is None:
        raise PerformanceEvaluationPolicyError("policy_not_found", "سياسة التقييم غير موجودة.")
    if locked.status != PerformanceEvaluationPolicy.Status.DRAFT:
        raise PerformanceEvaluationPolicyConflict("policy_not_draft", "لا يمكن تفعيل هذه السياسة مرة أخرى.")
    _validate_pilot_weights({k: Decimal(str(v)) for k, v in (locked.weights or {}).items()})

    now = timezone.now()
    starts_at = effective_from or now
    if timezone.is_naive(starts_at):
        starts_at = timezone.make_aware(starts_at)
    if starts_at < now - datetime.timedelta(minutes=1):
        raise PerformanceEvaluationPolicyError("effective_from_in_past", "تاريخ السريان لا يكون في الماضي.")
    starts_at = max(starts_at, now)

    same_scope = [
        row for row in locked_policies
        if row.pk != locked.pk and row.status == PerformanceEvaluationPolicy.Status.ACTIVE
        and row.specialty == locked.specialty
    ]
    later = [row for row in same_scope if row.effective_from and row.effective_from >= starts_at]
    if later:
        raise PerformanceEvaluationPolicyConflict(
            "policy_overlap",
            f"النسخة v{later[0].version} لنفس النطاق تسري من تاريخ لاحق أو مساوٍ؛ اختر تاريخ سريان بعده.",
        )
    superseded = []
    for previous in same_scope:
        if previous.effective_to is None or previous.effective_to > starts_at:
            previous.effective_to = starts_at
            previous.save(update_fields=["effective_to", "updated_at"])
            superseded.append(previous.pk)

    locked.status = PerformanceEvaluationPolicy.Status.ACTIVE
    locked.effective_from = starts_at
    locked.effective_to = None
    locked.activated_at = now
    locked.activated_by = actor if getattr(actor, "pk", None) else None
    locked.activation_reason = activation_reason
    locked.save(update_fields=[
        "status", "effective_from", "effective_to", "activated_at", "activated_by", "activation_reason", "updated_at",
    ])
    _log_evaluation_policy_event(
        locked, action=PerformanceEvaluationPolicyEvent.Action.ACTIVATED, actor=actor, correlation_id=correlation_id,
        details={"reason": activation_reason, "effective_from": starts_at.isoformat(), "superseded_policy_ids": superseded},
    )
    for row in locked_policies:
        if (
            row.pk != locked.pk and row.status == PerformanceEvaluationPolicy.Status.ACTIVE
            and row.effective_to is not None and row.effective_to <= now
        ):
            row.status = PerformanceEvaluationPolicy.Status.RETIRED
            row.save(update_fields=["status", "updated_at"])
            _log_evaluation_policy_event(
                row, action=PerformanceEvaluationPolicyEvent.Action.RETIRED, actor=actor, correlation_id=correlation_id,
                details={"reason": activation_reason, "effective_to": row.effective_to.isoformat()},
            )
    return locked
