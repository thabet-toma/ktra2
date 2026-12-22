"""المحفظة وعمولة الاكتساب وإغلاق الشهر (210-D): السطور والتحويلات والاستحقاق والشهر."""
import calendar
import datetime
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone

from core.date_ranges import filter_local_date_range

from ..models import (
    AcquisitionCommissionLine,
    CustomerAcquisition,
    EmployeeCompensationPolicy,
    EmployeeSalaryLine,
    MonthlyCompensationClose,
    PlatformActivityLog,
    PlatformEmployee,
    ServiceSubscription,
    SubscriptionBillingRecord,
    WalletLineStatus,
    WorkOrderDeliverable,
)
from .foundation import (
    WalletError,
    WalletConflict,
    MonthCloseBlockedError,
)
from .compensation_policy import (
    get_active_employee_compensation_policy,
    get_default_compensation_policy_dict,
)
from .evaluation_policy import (
    get_active_performance_evaluation_policy,
    get_default_pilot_policy_dict,
)
from .pilot_performance import capture_pilot_performance_snapshot
from .activity import log_platform_activity

# ==============================================================================
# التذكرة 210-D (تابع): المحفظة، عمولة الاكتساب، وإغلاق الشهر (§٧)
# ==============================================================================


def _wallet_idempotency_key(kind: str, *parts) -> str:
    return "platform_ops:wallet:" + kind + ":" + ":".join(str(p) for p in parts)


def _resolve_employee_compensation(employee) -> EmployeeCompensationPolicy | dict:
    return get_active_employee_compensation_policy(employee=employee) or get_default_compensation_policy_dict()


def _compensation_field(comp, field_name):
    if isinstance(comp, EmployeeCompensationPolicy):
        return getattr(comp, field_name)
    return comp[field_name]


def _create_salary_line_for_employee(
    *, employee: PlatformEmployee, period_year: int, period_month: int, monthly_close: MonthlyCompensationClose,
) -> EmployeeSalaryLine | None:
    """سطر راتبٍ واحدٌ لموظفٍ في شهرٍ واحد — `None` إن كان موجوداً بالفعل (idempotent)."""
    comp = _resolve_employee_compensation(employee)
    idempotency_key = _wallet_idempotency_key("salary", employee.pk, period_year, period_month)
    try:
        with transaction.atomic():
            return EmployeeSalaryLine.objects.create(
                employee=employee,
                period_year=period_year,
                period_month=period_month,
                sequence=0,
                amount=_compensation_field(comp, "base_salary"),
                status=WalletLineStatus.ELIGIBLE,
                compensation_policy=comp if isinstance(comp, EmployeeCompensationPolicy) else None,
                monthly_close=monthly_close,
                idempotency_key=idempotency_key,
            )
    except IntegrityError:
        return None


def _subscription_paid_for_period(subscription: ServiceSubscription, period_start, period_end) -> bool:
    """هل سُجِّل دفعُ اشتراك الشهر فعلاً؟ — «مفوتَر» ليس «مدفوع» (§٧).

    يبحث عن سجلّ فوترة تتقاطع دورته مع الشهر التقويمي المطلوب، وفاتورته
    مدفوعةٌ بالكامل. غيابُ السجلّ أو غيابُ الفاتورة (باقة صفرية) أو نقصُ الدفع
    كلّها «غير مدفوع» — لا يُعتبر وجود `SubscriptionBillingRecord` وحده دليلَ دفع.

    **تُفحَص كلُّ السجلّات المتقاطعة لا أحدثُها وحدَه:** كان `.order_by(
    "-period_start").first()` يقرأ سجلّاً واحداً، فشهرٌ فُوتر على سجلَّين
    (دورةٌ مقسومةٌ، أو إعادةُ فوترةٍ تصحيحيّةٌ تُنشئ سجلّاً أحدثَ بفاتورةٍ أخرى)
    يُقرأ «غير مدفوع» ولو كان مدفوعاً بالكامل — والسطرُ يبقى `PENDING` حتى يتدخّل
    مديرٌ يدويّاً. فيكفي **أيُّ** سجلٍّ متقاطعٍ بفاتورةٍ مسدَّدةٍ بالكامل.
    """
    records = (
        SubscriptionBillingRecord.objects
        .filter(subscription=subscription, period_start__lte=period_end, period_end__gte=period_start)
        .select_related("invoice")
    )
    for record in records:
        if record.invoice_id is None:
            continue
        invoice = record.invoice
        if invoice.amount_paid >= invoice.grand_total:
            return True
    return False


def _create_commission_line_for_acquisition(
    *,
    acquisition: CustomerAcquisition,
    period_year: int,
    period_month: int,
    period_start: datetime.date,
    period_end: datetime.date,
    monthly_close: MonthlyCompensationClose,
) -> AcquisitionCommissionLine | None:
    """سطر عمولة اكتسابٍ واحدٌ لعميلٍ في شهرٍ واحد — أو لا شيء إن لم يستحق (§٧).

    ثلاثة شروط: (أ) انتهت التجربة (ب) دفعُ اشتراك الشهر فعلاً (ج) الخدمة نشطة
    حتى نهاية الفترة. (أ) و(ج) يحدّدان **هل يُنشأ سطرٌ أصلاً** (ويستهلكان أحد
    الأشهر الثلاثة)، و(ب) يحدّد فقط **حالة** السطر (`eligible`/`pending`) لا
    وجوده. بعد `acquisition_commission_months` سطوراً لا يُنشأ سطرٌ جديدٌ إطلاقاً.
    """
    subscription = getattr(acquisition.tenant, "service_subscription", None)
    if subscription is None:
        return None
    # **«انتهت تجربة العميل» لا تعني «كانت له تجربة»**: `activate_paid_subscription`
    # لا تضبط `trial_ends_at` إطلاقاً، فعميلٌ فُعِّل مدفوعاً مباشرةً يبقى الحقلُ فيه
    # فارغاً — ورفضُ العمولة حينها يحرم جالبَه منها **إلى الأبد** عن أفضل أنواع
    # العملاء. ولا فراغَ في الحراسة: الشرط (ب) يطلب دفعاً مسجَّلاً والشرط (ج) خدمةً
    # نشطة، فاشتراكٌ لم تبدأ تجربتُه بعد يسقط بـ(ج) لا بهذا السطر.
    if subscription.trial_ends_at and subscription.trial_ends_at.date() > period_end:
        return None
    # **`TRIAL` ليست «خدمةً نشطةً حتى نهاية الفترة»:** الشرط (ج) نشاطٌ فعليّ،
    # والشرط (أ) انتهاءُ التجربة — فقبولُ `TRIAL` هنا يناقض (أ) نفسَه: صفٌّ
    # بقيت حالتُه `trial` بعد انقضاء `trial_ends_at` حالةٌ بائتةٌ لا اشتراكٌ
    # مدفوع، وعدُّها يمنح عمولةً عن شهرٍ لم تُفعَّل فيه الخدمة أصلاً.
    if subscription.status != ServiceSubscription.Status.ACTIVE:
        return None

    comp = _resolve_employee_compensation(acquisition.acquired_by)
    max_months = _compensation_field(comp, "acquisition_commission_months")
    # **السطرُ المعكوس لا يستهلك شهراً من الثلاثة:** العكسُ يعني أنّ العمولةَ لم
    # تُستحق أصلاً (اشتراكٌ أُلغي، اكتسابٌ خاطئ)، فعدُّه ضمن `existing_count`
    # يحرم الموظّفَ شهراً استحقّه ولم يُقبض. والحالةُ `REVERSED` وحدَها تُستثنى:
    # `PENDING` يستهلك سلفاً لأنّه استحقاقٌ قائمٌ ينتظر إثباتَ الدفع لا استحقاقاً مُلغى.
    existing_count = (
        AcquisitionCommissionLine.objects
        .filter(acquisition=acquisition, sequence=0)
        .exclude(status=WalletLineStatus.REVERSED)
        .count()
    )
    if existing_count >= max_months:
        return None

    paid = _subscription_paid_for_period(subscription, period_start, period_end)
    idempotency_key = _wallet_idempotency_key("commission", acquisition.pk, period_year, period_month)
    try:
        with transaction.atomic():
            return AcquisitionCommissionLine.objects.create(
                acquisition=acquisition,
                employee=acquisition.acquired_by,
                period_year=period_year,
                period_month=period_month,
                sequence=0,
                commission_month_index=existing_count + 1,
                amount=_compensation_field(comp, "acquisition_commission_amount"),
                status=WalletLineStatus.ELIGIBLE if paid else WalletLineStatus.PENDING,
                pending_reason="" if paid else "الدفع غير مسجل",
                compensation_policy=comp if isinstance(comp, EmployeeCompensationPolicy) else None,
                monthly_close=monthly_close,
                idempotency_key=idempotency_key,
            )
    except IntegrityError:
        return None


def preview_compensation_month_close(*, period_year: int, period_month: int) -> dict:
    """معاينةٌ بلا كتابة: هل الشهر مُغلَقٌ سلفاً؟ وما التسليمات المعلَّقة التي تمنع الإغلاق؟"""
    existing = MonthlyCompensationClose.objects.filter(period_year=period_year, period_month=period_month).first()
    _, last_day = calendar.monthrange(period_year, period_month)
    period_start = datetime.date(period_year, period_month, 1)
    period_end = datetime.date(period_year, period_month, last_day)
    blockers = list(
        filter_local_date_range(
            WorkOrderDeliverable.objects.filter(review_status=WorkOrderDeliverable.ReviewStatus.PENDING),
            "created_at", date_from=period_start, date_to=period_end,
        ).values_list("id", flat=True)
    )
    active_perf_policy = get_active_performance_evaluation_policy()
    return {
        "already_closed": existing is not None,
        "close": existing,
        "blockers": blockers,
        "eligible_employees": PlatformEmployee.objects.filter(status=PlatformEmployee.Status.ACTIVE).count(),
        "performance_policy": active_perf_policy,
        "review_grace_period_hours": (
            active_perf_policy.review_grace_period_hours if active_perf_policy
            else get_default_pilot_policy_dict()["review_grace_period_hours"]
        ),
    }


@transaction.atomic
def close_compensation_month(
    *, period_year: int, period_month: int, actor=None, correlation_id: str = "",
) -> tuple[MonthlyCompensationClose, bool]:
    """يُغلق مستحقّات شهرٍ واحدٍ لكلّ الموظفين دفعةً واحدة — idempotent (§٥، §٧).

    الحارسُ فرادةُ `MonthlyCompensationClose` على الفترة: استدعاءٌ ثانٍ لنفس
    الشهر يجد الصفَّ القائم ويعود به **دون تنفيذ الحلقة مرّة أخرى** فلا يتكرّر
    أيُّ سطرٍ مالي — لا حتى عند تسابقٍ (يُمسَك بـ`IntegrityError`). التسليماتُ
    المعلَّقةُ المُقدَّمةُ ضمن الشهر تمنع الإغلاق صراحةً بدل أن تُغلَق بصمت.
    """
    existing = MonthlyCompensationClose.objects.filter(period_year=period_year, period_month=period_month).first()
    if existing is not None:
        return existing, False

    _, last_day = calendar.monthrange(period_year, period_month)
    period_start = datetime.date(period_year, period_month, 1)
    period_end = datetime.date(period_year, period_month, last_day)

    blockers = list(
        filter_local_date_range(
            WorkOrderDeliverable.objects.filter(review_status=WorkOrderDeliverable.ReviewStatus.PENDING),
            "created_at", date_from=period_start, date_to=period_end,
        ).values_list("id", flat=True)
    )
    if blockers:
        raise MonthCloseBlockedError(
            "pending_deliverables",
            f"يوجد {len(blockers)} تسليماً بانتظار المراجعة قُدِّم خلال هذا الشهر؛ راجعها قبل الإغلاق.",
            blockers=blockers,
        )

    perf_policy = get_active_performance_evaluation_policy()
    # **ترتيبُ الأقفال يُحترم هنا يدويّاً لأنّ الحارسَ الساكن لا يراه:**
    # `capture_pilot_performance_snapshot` تقفل `PlatformEmployee` (رتبة ١٠) وهي
    # تُنادى بعد إنشاء صفّ `MonthlyCompensationClose` (رتبة ١٥) — أي قفلٌ أدنى بعد
    # أعلى، نقضٌ للعقد المعلَن في رأس الحزمة. و`LockOrderSourceGuardTest` يفحص كلَّ
    # دالّةٍ **على حدة** بتحليلٍ ساكن، فقفلٌ داخل دالّةٍ مُناداةٍ لا يظهر له أصلاً
    # ولا يكسر البوّابة — فالحفاظُ عليه واجبٌ بالقراءة لا بالاختبار. تُقفل صفوفُ
    # الموظفين أوّلاً بترتيب `pk` ثابتٍ (يمنع تشابكَ ABBA بين إغلاقَين متزامنَين)
    # ثمّ يُنشأ صفُّ الإغلاق.
    locked_employees = list(
        PlatformEmployee.objects
        .select_for_update()
        .filter(status=PlatformEmployee.Status.ACTIVE)
        .order_by("pk")
    )
    try:
        with transaction.atomic():
            close = MonthlyCompensationClose.objects.create(
                period_year=period_year,
                period_month=period_month,
                performance_policy=perf_policy,
                closed_by=actor if getattr(actor, "pk", None) else None,
                correlation_id=str(correlation_id or "")[:64],
            )
    except IntegrityError:
        return MonthlyCompensationClose.objects.get(period_year=period_year, period_month=period_month), False

    employees_processed = 0
    snapshots = 0
    salary_lines = 0
    commission_lines = 0
    for employee in locked_employees:
        employees_processed += 1
        capture_pilot_performance_snapshot(
            employee=employee, period_year=period_year, period_month=period_month,
            evaluation_policy=perf_policy, captured_by=actor,
        )
        snapshots += 1
        if _create_salary_line_for_employee(
            employee=employee, period_year=period_year, period_month=period_month, monthly_close=close,
        ) is not None:
            salary_lines += 1

    for acquisition in CustomerAcquisition.objects.select_related("tenant", "acquired_by"):
        if _create_commission_line_for_acquisition(
            acquisition=acquisition, period_year=period_year, period_month=period_month,
            period_start=period_start, period_end=period_end, monthly_close=close,
        ) is not None:
            commission_lines += 1

    close.employees_processed = employees_processed
    close.snapshots_captured = snapshots
    close.salary_lines_created = salary_lines
    close.commission_lines_created = commission_lines
    close.save(update_fields=[
        "employees_processed", "snapshots_captured", "salary_lines_created", "commission_lines_created",
    ])
    return close, True


def _wallet_line_model(kind: str):
    if kind == "salary":
        return EmployeeSalaryLine
    if kind == "commission":
        return AcquisitionCommissionLine
    raise WalletError("invalid_kind", "نوع سطر المحفظة غير معروف.")


_WALLET_ALLOWED_TRANSITIONS = {
    WalletLineStatus.PENDING: {WalletLineStatus.ELIGIBLE},
    WalletLineStatus.ELIGIBLE: {WalletLineStatus.APPROVED},
    WalletLineStatus.APPROVED: {WalletLineStatus.PAYABLE},
    WalletLineStatus.PAYABLE: {WalletLineStatus.PAID},
}


@transaction.atomic
def transition_wallet_line(*, kind: str, line, to_status: str, actor=None) -> EmployeeSalaryLine | AcquisitionCommissionLine:
    """ينقل سطر محفظةٍ (راتب أو عمولة) عبر `PENDING → ELIGIBLE → APPROVED → PAYABLE → PAID`.

    **لا حذف لسطرٍ ماليٍّ أبداً** — لا مسار حذف في هذا الـmodule أصلاً.
    """
    model = _wallet_line_model(kind)
    locked = model.objects.select_for_update().get(pk=getattr(line, "pk", line))
    allowed_targets = _WALLET_ALLOWED_TRANSITIONS.get(locked.status, set())
    if to_status not in allowed_targets:
        raise WalletConflict(
            "invalid_transition", f"لا يمكن الانتقال من {locked.status} إلى {to_status}.",
        )
    locked.status = to_status
    if to_status == WalletLineStatus.APPROVED:
        locked.approved_by = actor if getattr(actor, "pk", None) else None
        locked.approved_at = timezone.now()
        locked.save(update_fields=["status", "approved_by", "approved_at", "updated_at"])
    else:
        locked.save(update_fields=["status", "updated_at"])
    return locked


@transaction.atomic
def reverse_wallet_line(*, kind: str, line, reason: str, actor=None) -> EmployeeSalaryLine | AcquisitionCommissionLine:
    """يعكس سطر محفظةٍ — الحالة تصبح `REVERSED`؛ لا حذف ولا كتابة فوق الأصل."""
    reason = str(reason or "").strip()
    if not reason:
        raise WalletError("reversal_reason_required", "سبب العكس مطلوب.")
    model = _wallet_line_model(kind)
    locked = model.objects.select_for_update().get(pk=getattr(line, "pk", line))
    if locked.status == WalletLineStatus.REVERSED:
        raise WalletConflict("already_reversed", "هذا السطر معكوسٌ بالفعل.")
    if locked.status == WalletLineStatus.PAID:
        raise WalletConflict("cannot_reverse_paid", "لا يمكن عكس سطرٍ مصروفٍ بالفعل؛ استعمل سطر تسوية.")
    locked.status = WalletLineStatus.REVERSED
    locked.reason = reason[:500]
    locked.save(update_fields=["status", "reason", "updated_at"])
    # **عكسُ سطرٍ ماليٍّ لا يمرّ بلا أثرٍ يسمّي فاعلَه**: الصفُّ يحمل السببَ ولا يحمل
    # مَن عكس ولا متى، فيُلغى مبلغٌ مستحقٌّ لموظّفٍ بلا سجلٍّ يُراجَع. والسجلُّ
    # يُعلَّق على موظّف السطر لأنّ `PlatformActivityLog` بنيةٌ موظَّفيّة لا عمودَ
    # فاعلٍ فيها، فيُثبَّت الفاعلُ في `details` صراحةً لا ضمناً.
    log_platform_activity(
        employee=locked.employee,
        action=PlatformActivityLog.Action.OTHER,
        description=f"عكسُ سطر محفظة ({kind}) — {reason[:200]}",
        entity_type=f"wallet_line:{kind}",
        entity_id=locked.pk,
        details={
            "operation": "reverse_wallet_line",
            "actor_user_id": getattr(actor, "pk", None),
            "period_year": locked.period_year,
            "period_month": locked.period_month,
            "amount": str(locked.amount),
        },
    )
    return locked


@transaction.atomic
def adjust_wallet_line(
    *, kind: str, line, amount: Decimal, reason: str, actor=None,
) -> EmployeeSalaryLine | AcquisitionCommissionLine:
    """يُنشئ سطر تسويةٍ ظاهراً مرتبطاً بالأصل — **لا تعديل على الأصل ولا حذف** (§٧).

    التصحيحُ بعد الإغلاق سطرٌ جديدٌ بتسلسلٍ أعلى؛ الأصل يبقى كما التقطه الإغلاق.
    """
    reason = str(reason or "").strip()
    if not reason:
        raise WalletError("adjustment_reason_required", "سبب التسوية مطلوب.")
    model = _wallet_line_model(kind)
    original = model.objects.select_for_update().get(pk=getattr(line, "pk", line))
    next_sequence = (
        model.objects.filter(
            **({"employee_id": original.employee_id} if kind == "salary" else {"acquisition_id": original.acquisition_id}),
            period_year=original.period_year,
            period_month=original.period_month,
        ).aggregate(Max("sequence"))["sequence__max"] or 0
    ) + 1
    idempotency_key = _wallet_idempotency_key(
        "adjustment", kind, original.pk, next_sequence,
    )
    # **سطرُ التسوية يُولد `PENDING` غيرَ معتمَدٍ ولا يعتمد نفسَه:** كان يُولد
    # `ELIGIBLE` وقد خُتم بـ`approved_by`/`approved_at` لحظةَ إنشائه، فمن يملك
    # «تسوية» يمنح نفسَه مبلغاً معتمَداً بقفزةٍ فوق `PENDING → ELIGIBLE →
    # APPROVED` — وهي السلسلةُ التي تفرضها التذكرة على كلّ سطرٍ مالي. والاعتمادُ
    # يبقى فعلاً منفصلاً عبر `transition_wallet_line` بفاعلٍ ووقتٍ مسجَّلَين.
    common_kwargs = dict(
        period_year=original.period_year,
        period_month=original.period_month,
        sequence=next_sequence,
        amount=amount,
        status=WalletLineStatus.PENDING,
        compensation_policy=original.compensation_policy,
        monthly_close=original.monthly_close,
        adjustment_of=original,
        reason=reason[:500],
        idempotency_key=idempotency_key,
    )
    if kind == "salary":
        created = EmployeeSalaryLine.objects.create(employee=original.employee, **common_kwargs)
    else:
        created = AcquisitionCommissionLine.objects.create(
            acquisition=original.acquisition,
            employee=original.employee,
            commission_month_index=original.commission_month_index,
            **common_kwargs,
        )
    # التسويةُ تُدخل مبلغاً جديداً على اسم الموظّف، فيلزمها الأثرُ نفسُه الذي يلزم
    # العكس: مَن أدخله ومتى وعلى أيّ سطرٍ أصليّ — وإلا بقي المبلغُ بلا نسبةٍ لفاعل.
    log_platform_activity(
        employee=created.employee,
        action=PlatformActivityLog.Action.OTHER,
        description=f"سطرُ تسوية محفظة ({kind}) — {reason[:200]}",
        entity_type=f"wallet_line:{kind}",
        entity_id=created.pk,
        details={
            "operation": "adjust_wallet_line",
            "actor_user_id": getattr(actor, "pk", None),
            "adjustment_of_id": original.pk,
            "sequence": next_sequence,
            "amount": str(amount),
        },
    )
    return created


def get_employee_wallet_summary(*, employee: PlatformEmployee, period_year: int, period_month: int) -> dict:
    """محفظة الموظف لشهرٍ واحد: مؤكَّد/معلَّق/متوقَّع مع فتح مصدر كلّ سطر (§٧، §٨)."""
    salary_lines = list(
        EmployeeSalaryLine.objects.filter(
            employee=employee, period_year=period_year, period_month=period_month,
        ).order_by("sequence")
    )
    commission_lines = list(
        AcquisitionCommissionLine.objects.filter(
            employee=employee, period_year=period_year, period_month=period_month,
        ).select_related("acquisition__tenant").order_by("sequence")
    )
    confirmed_statuses = {WalletLineStatus.ELIGIBLE, WalletLineStatus.APPROVED, WalletLineStatus.PAYABLE, WalletLineStatus.PAID}

    def _bucket(lines):
        confirmed = sum((line.amount for line in lines if line.status in confirmed_statuses), Decimal("0.00"))
        pending = sum((line.amount for line in lines if line.status == WalletLineStatus.PENDING), Decimal("0.00"))
        return confirmed, pending

    salary_confirmed, salary_pending = _bucket(salary_lines)
    commission_confirmed, commission_pending = _bucket(commission_lines)

    return {
        "employee_id": employee.pk,
        "period_year": period_year,
        "period_month": period_month,
        "salary_lines": salary_lines,
        "commission_lines": commission_lines,
        "totals": {
            "confirmed": salary_confirmed + commission_confirmed,
            "pending": salary_pending + commission_pending,
            # §٧ تطلب ثلاثةَ أرقامٍ لا اثنين: «مؤكد، معلق، متوقع». والمتوقَّعُ حصيلةُ
            # الشهر **لو تحقّق كلُّ شرطٍ ناقص** — مشتقٌّ لا مُخترَع، و`REVERSED`
            # خارجَه كما هو خارجُ الآخرَين: سطرٌ عُكس ليس مبلغاً يُنتظَر.
            "expected": salary_confirmed + commission_confirmed + salary_pending + commission_pending,
        },
    }
