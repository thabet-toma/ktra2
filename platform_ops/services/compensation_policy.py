"""سياسة تعويض الموظف (210-D): النسخ والتحقق والمعاينة والتفعيل وشروط الأجر."""
import datetime
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.db.models import Max, Q
from django.utils import timezone

from ..models import (
    EmployeeCompensationPolicy,
    EmployeeCompensationPolicyEvent,
    PlatformEmployee,
)
from .foundation import (
    _UNSET,
    EmployeeCompensationPolicyError,
    EmployeeCompensationPolicyConflict,
)

# ==============================================================================
# التذكرة 210-D (تابع): سياسة تعويض الموظف — إدارة النسخ (§٧، §٨، §١١)
# ==============================================================================


def _resolve_compensation_employee(employee):
    if employee is None:
        return None
    emp_pk = getattr(employee, "pk", employee)
    resolved = PlatformEmployee.objects.filter(pk=emp_pk).first()
    if resolved is None:
        raise EmployeeCompensationPolicyError("employee_not_found", "موظف المنصة غير موجود.")
    return resolved


def _validate_compensation_decimal(value, field_name: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise EmployeeCompensationPolicyError(field_name, f"قيمة {field_name} غير صالحة.")
    if not result.is_finite() or result < Decimal("0.00"):
        raise EmployeeCompensationPolicyError(field_name, f"قيمة {field_name} يجب أن تكون صفراً أو أكبر.")
    return result.quantize(Decimal("0.01"))


def _compensation_policy_event_details(policy: EmployeeCompensationPolicy) -> dict:
    return {
        "employee_id": policy.employee_id,
        "base_salary": str(policy.base_salary),
        "daily_hours": str(policy.daily_hours),
        "weekly_days": policy.weekly_days,
        "acquisition_commission_amount": str(policy.acquisition_commission_amount),
        "acquisition_commission_months": policy.acquisition_commission_months,
        "accrual_day_of_month": policy.accrual_day_of_month,
        "pay_terms_note": policy.pay_terms_note,
    }


def _log_compensation_policy_event(policy, *, action, actor=None, correlation_id="", details=None):
    return EmployeeCompensationPolicyEvent.objects.create(
        policy=policy,
        action=action,
        actor=actor if getattr(actor, "pk", None) else None,
        correlation_id=str(correlation_id or "")[:64],
        details=details or {},
    )


def get_active_employee_compensation_policy(employee=None, at: datetime.datetime | None = None):
    """نسخة سياسة التعويض السارية لموظفٍ بعينه، وإلا العامة — لا تخمين افتراضي."""
    moment = at or timezone.now()
    in_effect = (
        EmployeeCompensationPolicy.objects
        .filter(status=EmployeeCompensationPolicy.Status.ACTIVE, effective_from__lte=moment)
        .filter(Q(effective_to__isnull=True) | Q(effective_to__gt=moment))
    )
    emp_id = getattr(employee, "pk", employee)
    if emp_id:
        specific = in_effect.filter(employee_id=emp_id).order_by("-version").first()
        if specific is not None:
            return specific
    return in_effect.filter(employee__isnull=True).order_by("-version").first()


def get_employee_pay_terms(*, employee) -> dict:
    """شروطُ الأجر السارية على هذا الموظّف — بلاغُ المالك #214-ج.

    «بدي بصفحة الموظفين الشخصية خيار اسمو الراتب الذي يُصرف للموظف يبيّنلو».

    كان الموظّف يرى **الحصيلة** في محفظته (`get_employee_wallet_summary`) ولا
    يرى **القاعدة** أبداً: `base_salary` و`acquisition_commission_amount`
    محروسان بـ`IsPlatformOperationsManager` وحدَه، فالرقمُ الذي يُصرف له مشتقٌّ
    من أرقامٍ لا تُعرَض عليه — وهذا ما يجعل كلَّ سؤالٍ عن الراتب يمرّ بالمدير.

    والمصدرُ واحدٌ لا ثانيَ له: `get_active_employee_compensation_policy` هي
    نفسُها التي يحتسب بها محرّكُ الاستحقاق. ولو نُسخت القراءةُ هنا لافترق
    ما يُعرَض عمّا يُصرَف يومَ تتغيّر القاعدة — وهو أسوأُ من ألّا يُعرض شيء.
    """
    policy = get_active_employee_compensation_policy(employee)
    if policy is not None:
        terms = {
            "base_salary": policy.base_salary,
            "daily_hours": policy.daily_hours,
            "weekly_days": policy.weekly_days,
            "acquisition_commission_amount": policy.acquisition_commission_amount,
            "acquisition_commission_months": policy.acquisition_commission_months,
            "accrual_day_of_month": policy.accrual_day_of_month,
            "pay_terms_note": policy.pay_terms_note,
        }
        # «خاصّةٌ بي» أو «عامّةٌ للمنصّة» فرقٌ يقرؤه الموظّف لا زينةَ عرض:
        # عليه يعرف هل رقمُه متّفَقٌ عليه معه أم هو الافتراضُ الذي يسري للجميع.
        source = "employee" if policy.employee_id else "platform"
        version = policy.version
    else:
        # لا نسخةَ منشورةً بعد — وهو حالُ الـpilot قبل أوّل نشر. تُقرأ
        # الافتراضاتُ من تعريف الحقول لا تُكتب هنا ثانيةً (نفس حجّة
        # `get_default_compensation_policy_dict`): نسختان تفترقان بصمت.
        terms = get_default_compensation_policy_dict()
        source = "default"
        version = None
    return {
        "employee_id": getattr(employee, "pk", employee),
        "source": source,
        "policy_version": version,
        **terms,
    }


def get_default_compensation_policy_dict() -> dict:
    """افتراضيّات الـpilot (جدول القيم الافتراضية) حين لا توجد نسخة منشورة بعد.

    **القيمُ تُقرأ من تعريف الحقول لا تُكتب هنا ثانيةً:** كانت مكتوبةً حرفيّاً
    (500/3/6/100/3/1) وهي نفسُها defaults الحقول في `EmployeeCompensationPolicy`،
    فصار للراتب والعمولة **مصدرا حقيقةٍ اثنان**: تعديلُ default الحقل وحدَه يُبقي
    هذا المسارَ — مسارَ «لا سياسة منشورة بعد»، وهو مسارُ الـpilot كلِّه قبل أوّل
    نشر — يدفع الرقمَ القديمَ بصمت، ولا اختبارٌ يكشفه لأنّ كلا الرقمين متساويان
    اليوم. والنمطُ الصحيح مستعملٌ سلفاً في `create_employee_compensation_policy_draft`.
    """
    field = EmployeeCompensationPolicy._meta.get_field
    return {
        "base_salary": Decimal(str(field("base_salary").default)),
        "daily_hours": Decimal(str(field("daily_hours").default)),
        "weekly_days": field("weekly_days").default,
        "acquisition_commission_amount": Decimal(str(field("acquisition_commission_amount").default)),
        "acquisition_commission_months": field("acquisition_commission_months").default,
        "accrual_day_of_month": field("accrual_day_of_month").default,
        "pay_terms_note": field("pay_terms_note").default,
    }


def create_employee_compensation_policy_draft(
    *,
    actor=None,
    employee=None,
    base_salary=_UNSET,
    daily_hours=_UNSET,
    weekly_days=_UNSET,
    acquisition_commission_amount=_UNSET,
    acquisition_commission_months=_UNSET,
    accrual_day_of_month=_UNSET,
    pay_terms_note=_UNSET,
    correlation_id: str = "",
    cloned_from=None,
) -> EmployeeCompensationPolicy:
    """ينشئ نسخة مسودة مؤرخة من سياسة تعويض — لا `select_for_update` لحساب رقم النسخة."""
    resolved_employee = _resolve_compensation_employee(employee)
    field = EmployeeCompensationPolicy._meta.get_field
    if base_salary is _UNSET:
        base_salary = field("base_salary").default
    if daily_hours is _UNSET:
        daily_hours = field("daily_hours").default
    if weekly_days is _UNSET:
        weekly_days = field("weekly_days").default
    if acquisition_commission_amount is _UNSET:
        acquisition_commission_amount = field("acquisition_commission_amount").default
    if acquisition_commission_months is _UNSET:
        acquisition_commission_months = field("acquisition_commission_months").default
    if accrual_day_of_month is _UNSET:
        accrual_day_of_month = field("accrual_day_of_month").default
    if pay_terms_note is _UNSET:
        pay_terms_note = field("pay_terms_note").default
    # يُقَصّ ولا يُرفَض: نسخةُ سياسةٍ تُرفَض لأنّ شرحَها طويل تُضيّع الأرقامَ
    # كلَّها معه — نفس قرار `create_applicant_invitation`.
    pay_terms_note = str(pay_terms_note or "").strip()[:4000]

    base_salary = _validate_compensation_decimal(base_salary, "base_salary")
    daily_hours = _validate_compensation_decimal(daily_hours, "daily_hours")
    acquisition_commission_amount = _validate_compensation_decimal(
        acquisition_commission_amount, "acquisition_commission_amount",
    )
    try:
        weekly_days = int(weekly_days)
        acquisition_commission_months = int(acquisition_commission_months)
        accrual_day_of_month = int(accrual_day_of_month)
    except (TypeError, ValueError):
        raise EmployeeCompensationPolicyError("invalid_integer", "الحقول العددية يجب أن تكون أعداداً صحيحة.")
    if not 1 <= weekly_days <= 7:
        raise EmployeeCompensationPolicyError("weekly_days", "أيام الدوام الأسبوعية بين 1 و7.")
    if acquisition_commission_months < 1:
        raise EmployeeCompensationPolicyError("acquisition_commission_months", "مدة العمولة شهر واحد على الأقل.")
    if not 1 <= accrual_day_of_month <= 28:
        raise EmployeeCompensationPolicyError("accrual_day_of_month", "يوم الاستحقاق بين 1 و28.")

    last_version = EmployeeCompensationPolicy.objects.aggregate(Max("version"))["version__max"] or 0
    try:
        with transaction.atomic():
            policy = EmployeeCompensationPolicy.objects.create(
                version=last_version + 1,
                status=EmployeeCompensationPolicy.Status.DRAFT,
                employee=resolved_employee,
                base_salary=base_salary,
                daily_hours=daily_hours,
                weekly_days=weekly_days,
                acquisition_commission_amount=acquisition_commission_amount,
                acquisition_commission_months=acquisition_commission_months,
                accrual_day_of_month=accrual_day_of_month,
                pay_terms_note=pay_terms_note,
                created_by=actor if getattr(actor, "pk", None) else None,
            )
    except IntegrityError:
        raise EmployeeCompensationPolicyConflict(
            "policy_version_conflict", "تعذر إنشاء نسخة سياسة تعويض جديدة؛ أعد المحاولة.",
        )
    details = {"after": _compensation_policy_event_details(policy)}
    if cloned_from is not None:
        details["source_policy_id"] = cloned_from.pk
    _log_compensation_policy_event(
        policy,
        action=(
            EmployeeCompensationPolicyEvent.Action.CLONED if cloned_from is not None
            else EmployeeCompensationPolicyEvent.Action.CREATED
        ),
        actor=actor, correlation_id=correlation_id, details=details,
    )
    return policy


def clone_employee_compensation_policy_to_draft(*, policy, actor=None, correlation_id: str = ""):
    source = EmployeeCompensationPolicy.objects.get(pk=getattr(policy, "pk", policy))
    return create_employee_compensation_policy_draft(
        actor=actor,
        employee=source.employee_id,
        base_salary=source.base_salary,
        daily_hours=source.daily_hours,
        weekly_days=source.weekly_days,
        acquisition_commission_amount=source.acquisition_commission_amount,
        acquisition_commission_months=source.acquisition_commission_months,
        accrual_day_of_month=source.accrual_day_of_month,
        pay_terms_note=source.pay_terms_note,
        correlation_id=correlation_id,
        cloned_from=source,
    )


@transaction.atomic
def update_employee_compensation_policy_draft(*, policy, actor=None, correlation_id: str = "", **changes):
    allowed = {
        "employee", "base_salary", "daily_hours", "weekly_days",
        "acquisition_commission_amount", "acquisition_commission_months", "accrual_day_of_month",
        "pay_terms_note",
    }
    if set(changes) - allowed:
        raise EmployeeCompensationPolicyError("unsupported_field", "يوجد حقل سياسة غير مسموح بتعديله.")
    locked = EmployeeCompensationPolicy.objects.select_for_update().get(pk=getattr(policy, "pk", policy))
    if locked.status != EmployeeCompensationPolicy.Status.DRAFT:
        raise EmployeeCompensationPolicyConflict("policy_immutable", "لا يمكن تعديل سياسة مفعلة أو منتهية.")

    before = _compensation_policy_event_details(locked)
    employee = (
        _resolve_compensation_employee(changes["employee"]) if "employee" in changes else locked.employee
    )
    base_salary = _validate_compensation_decimal(changes.get("base_salary", locked.base_salary), "base_salary")
    daily_hours = _validate_compensation_decimal(changes.get("daily_hours", locked.daily_hours), "daily_hours")
    acquisition_commission_amount = _validate_compensation_decimal(
        changes.get("acquisition_commission_amount", locked.acquisition_commission_amount),
        "acquisition_commission_amount",
    )
    try:
        weekly_days = int(changes.get("weekly_days", locked.weekly_days))
        acquisition_commission_months = int(
            changes.get("acquisition_commission_months", locked.acquisition_commission_months)
        )
        accrual_day_of_month = int(changes.get("accrual_day_of_month", locked.accrual_day_of_month))
    except (TypeError, ValueError):
        raise EmployeeCompensationPolicyError("invalid_integer", "الحقول العددية يجب أن تكون أعداداً صحيحة.")
    if not 1 <= weekly_days <= 7:
        raise EmployeeCompensationPolicyError("weekly_days", "أيام الدوام الأسبوعية بين 1 و7.")
    if acquisition_commission_months < 1:
        raise EmployeeCompensationPolicyError("acquisition_commission_months", "مدة العمولة شهر واحد على الأقل.")
    if not 1 <= accrual_day_of_month <= 28:
        raise EmployeeCompensationPolicyError("accrual_day_of_month", "يوم الاستحقاق بين 1 و28.")

    # القَصُّ والتشذيبُ هنا كما في الإنشاء — لا في موضعٍ واحدٍ منهما: بابان
    # يكتبان الحقلَ نفسَه، وقاعدةٌ في أحدهما وحدَه تعني أنّ التعديل يقبل ما
    # يرفضه الإنشاء.
    pay_terms_note = str(changes.get("pay_terms_note", locked.pay_terms_note) or "").strip()[:4000]

    locked.employee = employee
    locked.base_salary = base_salary
    locked.daily_hours = daily_hours
    locked.weekly_days = weekly_days
    locked.acquisition_commission_amount = acquisition_commission_amount
    locked.acquisition_commission_months = acquisition_commission_months
    locked.accrual_day_of_month = accrual_day_of_month
    locked.pay_terms_note = pay_terms_note
    # `update_fields` قائمةٌ مكتوبةٌ باليد: حقلٌ يُسنَد أعلاه ويُنسى هنا **يُكتب
    # في الذاكرة ولا يصل القاعدة**، والنقطةُ تردّ ٢٠٠ وقد كتبت لا شيء. وقعت
    # فعلاً في أوّل صياغةٍ لهذا التغيير، وأمسكها الاختبار.
    locked.save(update_fields=[
        "employee", "base_salary", "daily_hours", "weekly_days", "acquisition_commission_amount",
        "acquisition_commission_months", "accrual_day_of_month", "pay_terms_note", "updated_at",
    ])
    _log_compensation_policy_event(
        locked, action=EmployeeCompensationPolicyEvent.Action.UPDATED, actor=actor, correlation_id=correlation_id,
        details={"before": before, "after": _compensation_policy_event_details(locked)},
    )
    return locked


def preview_employee_compensation_policy(*, policy) -> dict:
    draft = EmployeeCompensationPolicy.objects.get(pk=getattr(policy, "pk", policy))
    active = get_active_employee_compensation_policy(employee=draft.employee_id)
    compared_fields = (
        "employee_id", "base_salary", "daily_hours", "weekly_days",
        "acquisition_commission_amount", "acquisition_commission_months", "accrual_day_of_month",
        "pay_terms_note",
    )
    diff = {}
    for field in compared_fields:
        draft_value = getattr(draft, field)
        active_value = getattr(active, field) if active else None
        if draft_value != active_value:
            money = field in {"base_salary", "daily_hours", "acquisition_commission_amount"}
            diff[field] = {
                "active": str(active_value) if money and active_value is not None else active_value,
                "draft": str(draft_value) if money and draft_value is not None else draft_value,
            }
    return {
        "draft": draft,
        "active": active,
        "diff": diff,
        "note": "معاينة فقط: لا يتغيّر أيُّ سطرِ محفظةٍ مُنشأٍ سابقاً؛ الأثر يسري على الأشهر القادمة فقط.",
    }


@transaction.atomic
def activate_employee_compensation_policy(
    *, policy, actor=None, activation_reason: str = "", correlation_id: str = "", effective_from=None,
) -> EmployeeCompensationPolicy:
    """يفعّل مسودة سياسة تعويض بسبب إلزامي — نطاق التداخل هنا هو الموظف المستهدَف
    (`employee_id`، لا `specialty`)."""
    activation_reason = str(activation_reason or "").strip()
    if not activation_reason:
        raise EmployeeCompensationPolicyError("activation_reason_required", "سبب التفعيل مطلوب.")
    locked_policies = list(EmployeeCompensationPolicy.objects.select_for_update().order_by("pk"))
    locked = next((row for row in locked_policies if row.pk == getattr(policy, "pk", policy)), None)
    if locked is None:
        raise EmployeeCompensationPolicyError("policy_not_found", "سياسة التعويض غير موجودة.")
    if locked.status != EmployeeCompensationPolicy.Status.DRAFT:
        raise EmployeeCompensationPolicyConflict("policy_not_draft", "لا يمكن تفعيل هذه السياسة مرة أخرى.")

    now = timezone.now()
    starts_at = effective_from or now
    if timezone.is_naive(starts_at):
        starts_at = timezone.make_aware(starts_at)
    if starts_at < now - datetime.timedelta(minutes=1):
        raise EmployeeCompensationPolicyError("effective_from_in_past", "تاريخ السريان لا يكون في الماضي.")
    starts_at = max(starts_at, now)

    same_scope = [
        row for row in locked_policies
        if row.pk != locked.pk and row.status == EmployeeCompensationPolicy.Status.ACTIVE
        and row.employee_id == locked.employee_id
    ]
    later = [row for row in same_scope if row.effective_from and row.effective_from >= starts_at]
    if later:
        raise EmployeeCompensationPolicyConflict(
            "policy_overlap",
            f"النسخة v{later[0].version} لنفس النطاق تسري من تاريخ لاحق أو مساوٍ؛ اختر تاريخ سريان بعده.",
        )
    superseded = []
    for previous in same_scope:
        if previous.effective_to is None or previous.effective_to > starts_at:
            previous.effective_to = starts_at
            previous.save(update_fields=["effective_to", "updated_at"])
            superseded.append(previous.pk)

    locked.status = EmployeeCompensationPolicy.Status.ACTIVE
    locked.effective_from = starts_at
    locked.effective_to = None
    locked.activated_at = now
    locked.activated_by = actor if getattr(actor, "pk", None) else None
    locked.activation_reason = activation_reason
    locked.save(update_fields=[
        "status", "effective_from", "effective_to", "activated_at", "activated_by", "activation_reason", "updated_at",
    ])
    _log_compensation_policy_event(
        locked, action=EmployeeCompensationPolicyEvent.Action.ACTIVATED, actor=actor, correlation_id=correlation_id,
        details={"reason": activation_reason, "effective_from": starts_at.isoformat(), "superseded_policy_ids": superseded},
    )
    for row in locked_policies:
        if (
            row.pk != locked.pk and row.status == EmployeeCompensationPolicy.Status.ACTIVE
            and row.effective_to is not None and row.effective_to <= now
        ):
            row.status = EmployeeCompensationPolicy.Status.RETIRED
            row.save(update_fields=["status", "updated_at"])
            _log_compensation_policy_event(
                row, action=EmployeeCompensationPolicyEvent.Action.RETIRED, actor=actor, correlation_id=correlation_id,
                details={"reason": activation_reason, "effective_to": row.effective_to.isoformat()},
            )
    return locked
