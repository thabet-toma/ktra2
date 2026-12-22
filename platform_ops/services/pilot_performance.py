"""أداء الـpilot (210-D): حضور النبضات وحساب المحاور الأربعة والتقاط لقطته الشهرية."""
import calendar
import datetime
from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction
from django.db.models import Avg, Sum
from django.utils import timezone

from core.date_ranges import filter_local_date_range

from ..models import (
    DailyRating,
    Engagement,
    PerformanceEvaluationPolicy,
    PlatformPresenceDay,
    PerformanceSnapshot,
    PlatformActivityLog,
    PlatformEmployee,
    ServiceUsageEvent,
    WorkOrderDeliverable,
)
from .performance import (
    PILOT_AXIS_TASK_COMPLETION,
    PILOT_AXIS_QUALITY,
    PILOT_AXIS_SLA,
    PILOT_AXIS_SATISFACTION,
    ALL_PILOT_PERFORMANCE_AXES,
    DEFAULT_PILOT_AXIS_WEIGHTS,
    redistribute_axis_weights,
    _make_json_safe,
)
from .evaluation_policy import (
    get_active_performance_evaluation_policy,
    get_default_pilot_policy_dict,
)
from .capacity import assigned_eligible_units_by_employee
from .service_units import signed_usage_units
from .work_orders import calculate_work_order_sla
from .activity import log_platform_activity

# ==============================================================================
# التذكرة 210-D (تابع): محاور تقييم الـpilot الأربعة — الحساب (§٥)
# ==============================================================================


def month_date_bounds(year: int, month: int) -> tuple[datetime.date, datetime.date]:
    """أوّلُ الشهر وآخرُه. دالّةٌ واحدةٌ لأنّ «آخرَ يومٍ في الشهر» قاعدةٌ لا تُكتب
    مرّتين: النسخةُ الثانيةُ تُكتب عادةً `+31 يوماً ثمّ رجوعاً`، وهي تصيب اليومَ
    وتخالف الأولى في شباط الكبيس عند أوّل تعديل.
    """
    _, last_day = calendar.monthrange(year, month)
    return datetime.date(year, month, 1), datetime.date(year, month, last_day)


#: أقصى فجوةٍ بين نبضتين تُحتسَب حضوراً. النبضةُ كلَّ دقيقةٍ من الواجهة، فالفجوةُ
#: الطبيعيّةُ ستّون ثانية؛ ومئةٌ وثمانون تتّسع لتأخّرِ شبكةٍ أو لسانٍ مُجمَّدٍ لحظةً
#: دون أن تحتسب غيابَ ساعةٍ حضوراً. من غاب أطولَ من ذلك تُحتسَب عودتُه نبضةً أولى.
PRESENCE_HEARTBEAT_GRACE_SECONDS = 180

#: سقفُ ما تضيفه نبضةٌ واحدة — هو الفجوةُ المسموحة نفسُها، فلا سطرَ ثانياً يُضبَط.
PRESENCE_MAX_SECONDS_PER_BEAT = PRESENCE_HEARTBEAT_GRACE_SECONDS


@transaction.atomic
def record_presence_heartbeat(*, employee, now=None) -> PlatformPresenceDay:
    """تُسجّل نبضةَ حضورٍ وتُعيد صفَّ اليوم.

    **الجمعُ بالفجوات لا بالنبضات**، ولهذا سببان:

    * لسانان مفتوحان ينبضان في الثانية نفسِها يضيفان فجوةً واحدةً لا فجوتين —
      فلا يُضاعِف فتحُ لسانٍ ثانٍ ساعاتَ الموظّف. ولو عُدَّت النبضاتُ (`+60` لكلّ
      نبضة) لصار عددُ الألسنة مضروبَ الوقت.
    * الفرقُ بين أوّل نبضةٍ وآخرِها ليس حضوراً: من نبض صباحاً ثمّ عاد عند المغيب
      لم يحضر يوماً كاملاً. فتُجمَع الفجواتُ المتقاربةُ وحدَها.

    ذرّيّةٌ مع `select_for_update` لأنّها قراءةٌ ثمّ كتابةٌ على صفٍّ واحد، و
    `ATOMIC_REQUESTS` غيرُ مضبوطٍ في هذا المستودع: نبضتان متزامنتان بلا القفل
    تقرآن القيمةَ نفسَها فتضيع إحداهما.
    """
    moment = now or timezone.now()
    today = timezone.localdate(moment)

    row = (
        PlatformPresenceDay.objects.select_for_update()
        .filter(employee=employee, date=today)
        .first()
    )
    if row is None:
        # `get_or_create` لا يصلح هنا: القفلُ يجب أن يسبق القراءةَ التي نبني عليها.
        row, created = PlatformPresenceDay.objects.get_or_create(
            employee=employee, date=today,
            defaults={"active_seconds": 0, "first_seen_at": moment, "last_seen_at": moment},
        )
        if created:
            return row
        row = (
            PlatformPresenceDay.objects.select_for_update()
            .get(employee=employee, date=today)
        )

    elapsed = int((moment - row.last_seen_at).total_seconds())
    if elapsed < 0:
        # ساعةٌ رجعت إلى الوراء (تعديلُ مِنطقةٍ أو مزامنة) — لا تُخصَم ثوانٍ.
        elapsed = 0
    row.active_seconds += min(elapsed, PRESENCE_MAX_SECONDS_PER_BEAT)
    row.last_seen_at = moment
    row.save(update_fields=["active_seconds", "last_seen_at", "updated_at"])
    return row


def presence_discipline_factor(
    *, employee, start_date=None, end_date=None,
    min_hours_per_day=None, day_cap_percent=None,
) -> dict:
    """معاملُ الحضور على الدرجة المركَّبة، وتفصيلُه المعروض.

    **معامِلٌ لا محورٌ خامس**، وذلك نصُّ قرار المالك: «ما زاد علاماتٌ أكثر، وما
    قلّ **خصم**» — والخصمُ تعديلٌ على المركَّب. ومحاورُ الـpilot أربعةٌ أوزانُها
    40/30/20/10 يرفض `_validate_pilot_weights` مجموعاً غيرَ المئة، فمحورٌ خامسٌ
    كان يستلزم إعادةَ كتابةِ أوزانٍ قرّرها المالكُ بنفسِه.

    درجةُ اليوم = `ساعات ÷ العتبة`، مسقوفةً بسقف السياسة؛ والمعامِلُ متوسّطُ
    الأيّام **التي فيها نبضةٌ فعلاً**. ويومٌ بلا نبضةٍ لا يُحتسَب صفراً: لا يعرف
    هذا الدفترُ عطلةً من إجازةٍ من يومٍ لم يُطلَب فيه عمل، واحتسابُ الجُمَع
    أصفاراً كان يجعل الانضباطَ دالّةَ التقويم لا دالّةَ الموظّف.
    """
    threshold = Decimal(str(min_hours_per_day if min_hours_per_day is not None else "3.00"))
    cap = Decimal(str(day_cap_percent if day_cap_percent is not None else 125)) / Decimal("100")

    rows = PlatformPresenceDay.objects.filter(employee=employee)
    if start_date:
        rows = rows.filter(date__gte=start_date)
    if end_date:
        rows = rows.filter(date__lte=end_date)
    rows = list(rows.order_by("date"))

    total_seconds = sum(row.active_seconds for row in rows)
    detail = {
        "is_applicable": False,
        "factor": 1.0,
        "days_counted": len(rows),
        "total_hours": float((Decimal(total_seconds) / Decimal("3600")).quantize(Decimal("0.01"))),
        "min_hours_per_day": float(threshold),
        "day_cap_percent": int(Decimal(str(day_cap_percent if day_cap_percent is not None else 125))),
        "days": [
            {"date": row.date.isoformat(), "hours": float(row.active_hours)} for row in rows
        ],
    }
    # عتبةُ صفرٍ = إطفاءٌ صريحٌ للأثر، ولا أيّامَ = لا معلومةَ نحكم بها.
    if threshold <= Decimal("0.00") or not rows:
        return detail

    day_factors = [
        min(cap, (row.active_hours / threshold)) for row in rows
    ]
    factor = (sum(day_factors, Decimal("0.00")) / Decimal(len(day_factors))).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP,
    )
    detail["is_applicable"] = True
    detail["factor"] = float(factor)
    return detail


def calculate_employee_pilot_performance(
    *,
    employee: PlatformEmployee,
    period_year: int,
    period_month: int,
    policy_dict: dict | None = None,
) -> dict:
    """حساب أداء موظف الإدخال عبر محاور الـpilot الأربعة (40/30/20/10) — §٥.

    **توسيعٌ للمحرّك القائم لا محرّكٌ ثانٍ**: يُعاد استعمال `redistribute_axis_weights`
    (بعد تعميمها بـ`all_axes`) و`PerformanceSnapshot` و`calculate_work_order_sla`
    نفسها؛ الجديد هنا حصراً هو مصادر البسط/المقام (دفتر الاستخدام وتصنيف الرفض
    من 210-C) التي لا وجود لها في محرك #207 القديم إطلاقاً.

    استبعاداتٌ مُنفَّذة من §٥: `onboarding` (`Engagement.kind`)، انتظار العميل
    (عبر `WorkOrder.Status.WAITING_CUSTOMER` واستبعاد ثواني الانتظار من SLA)،
    والعمل الذي نُقل قبل الاستحقاق (بقراءة `assignee` **الحالي** فقط — عملٌ
    نُقل لموظفٍ آخر لم يعد يظهر أصلاً ضمن أعمال هذا الموظف).
    **استبعاد وقت الإجازة المعتمدة TODO — سؤال مفتوح غير منفَّذ (§٦ من التذكرة):
    لا رابط بين PlatformEmployee وموظف hr المرتبط بشركة.**
    """
    start_date, end_date = month_date_bounds(period_year, period_month)

    if policy_dict is None:
        p_policy = get_active_performance_evaluation_policy(specialty=employee.specialty)
        policy_dict = _pilot_policy_dict(p_policy, employee.specialty)

    min_sample_size = int(policy_dict.get("min_sample_size", 5))
    raw_weights = policy_dict.get("weights") or {k: float(v) for k, v in DEFAULT_PILOT_AXIS_WEIGHTS.items()}

    # الشركات المؤهَّلة: ارتباطاتٌ standard فقط — onboarding مستبعد (§٥).
    standard_tenant_ids = list(
        Engagement.objects.filter(
            employee=employee, kind=Engagement.Kind.STANDARD,
        ).values_list("tenant_id", flat=True)
    )

    # ── المحور ١: إنجاز العمل المقبول (40%) ──────────────────────────────
    # **البسطُ محصورٌ بشركات المقام نفسِها**: توحيدُ الوحدة لا يكفي إن اختلف المجتمع —
    # مقامٌ محصورٌ بارتباطات `standard` وبسطٌ يجمع كلَّ وحدات الموظّف يُدخل وحداتِ
    # `onboarding` (المستبعدَ صراحةً في §٥) في البسط بلا نظيرٍ في المقام، فترتفع
    # النسبةُ فوق المئة بلا عملٍ إضافيٍّ حقيقيّ.
    usage_qs = ServiceUsageEvent.objects.filter(
        employee=employee, creditable_to_employee=True, tenant_id__in=standard_tenant_ids,
    )
    usage_qs = filter_local_date_range(usage_qs, "approved_at", date_from=start_date, date_to=end_date)
    approved_creditable_units = Decimal("0.00")
    for row in usage_qs.values("event_type").annotate(units_sum=Sum("units")):
        approved_creditable_units += signed_usage_units(row["event_type"], row["units_sum"])

    assigned_units_map, uncatalogued_map = assigned_eligible_units_by_employee(
        [employee.pk],
        {(employee.pk, tenant_id) for tenant_id in standard_tenant_ids},
        date_from=start_date, date_to=end_date,
    )

    # **المقامُ بالوحدات لا بعددِ الأوامر**: البسطُ مجموعُ `units` من دفتر الاستخدام،
    # فمقامٌ بعددِ الصفوف يقيس جنساً آخر — أمرُ عملٍ واحدٌ بعشرِ وحداتٍ يُنتج 1000%
    # تُقصُّ بصمتٍ إلى 100 فتبدو طاقةً مكتملة، وأمرٌ بنصفِ وحدةٍ أُنجز كاملاً يُنتج 50%.
    # والصيغةُ هنا **هي عينُها** التي يحتسب بها الدفترُ البسط
    # (`ServiceUnitCatalogEntry.units_for`) لا صيغةٌ ثانيةٌ تُشتق، وإلّا عاد عيبُ
    # مصدرَي الحقيقة. وروابطُ المستندات تُنشأ «تمهيداً للتسليم» و`deliverable` فيها
    # يُملأ لحظةَ التسليم — فهي نطاقُ العملِ المُسند لا أثرُ المُنجَز، ولذلك يبقى
    # عملٌ أُسند ولم يُسلَّم حاضراً في المقام كما يقتضي المحور.
    assigned_eligible_units = assigned_units_map[employee.pk]
    uncatalogued_links = uncatalogued_map[employee.pk]

    # **المقياسُ المجمَّدُ يغلب الحيَّ**: لقطةٌ تُعاد (`recapture`) تُحسب على المستهدَف
    # الذي كان ساريَ الشهرَ نفسَه لا على اليوم — وإلاّ رفع ضبطُ مستهدَفٍ اليوم درجةَ
    # شهرٍ أُغلق ودُفع، وهو بعينه «لا أثر رجعي» (210-د). والقراءةُ الحيّةُ للشهر
    # الجاري تقرأ الحقلَ لأنّه لم يُجمَّد بعد.
    frozen_target = (policy_dict or {}).get("monthly_units_target")
    if frozen_target is not None:
        employee_units_target = Decimal(str(frozen_target))
    else:
        employee_units_target = employee.monthly_units_target or Decimal("0.00")

    # **مقامُ الوحدات له حقلُه، لا `capacity_target`.** ذاك الحقلُ يُقاس بمجموع وحدات
    # حِمل الشركات المرتبطة (١/٢/٣ للشركة) وبعدد أوامر العمل النشطة — أرقامٌ آحادُها
    # عشرات، ووحداتُ المستندات في الشهر مئات. فرقمٌ صالحٌ لأحد السُلَّمين يُعطّل الآخر
    # بصمت: قيمةُ إسنادٍ معقولةٌ (١٠) تقصّ المقامَ إلى ١٠ وحداتٍ فترفع الدرجة، وقيمةُ
    # وحداتٍ معقولةٌ (٢٠٠) تُطفئ حارسَ الإسناد وكاشفَ الحمل الزائد إلى الأبد (210-ز).
    if employee_units_target > Decimal("0.00"):
        eligible_target_units = min(employee_units_target, assigned_eligible_units)
    else:
        # صفرٌ يعني «لم يُضبط بعد» لا «طاقة صفر» (قرار 210-B، منقولٌ إلى حقله في 210-ز).
        eligible_target_units = assigned_eligible_units

    completion_numerator = float(max(Decimal("0.00"), approved_creditable_units))
    completion_denominator = float(eligible_target_units)
    completion_score = None
    completion_raw_percent = None
    if eligible_target_units > Decimal("0.00"):
        # الفائضُ فوق المئة يُعرض ولا يُطوى: الدرجةُ تبقى مقصوصةً عند 100 لأنّ المركَّبَ
        # الموزونَ لا يقبل أكثر، لكنّ القصَّ وحدَه يخفي طاقةً فائضةً حقيقيّة — والفرقُ
        # بين «أنجز المُسندَ إليه» و«أنجز ضعفَه» قرارُ إدارةٍ لا تفصيلُ حساب.
        completion_raw_percent = (
            approved_creditable_units / eligible_target_units * Decimal("100.00")
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        completion_score = min(Decimal("100.00"), max(Decimal("0.00"), completion_raw_percent))

    # ── المحور ٢: الدقة والجودة (30%) ────────────────────────────────────
    reviewed_qs = WorkOrderDeliverable.objects.filter(
        work_order__assignee=employee,
        work_order__tenant_id__in=standard_tenant_ids,
        review_status__in=[
            WorkOrderDeliverable.ReviewStatus.APPROVED,
            WorkOrderDeliverable.ReviewStatus.REJECTED,
        ],
    ).exclude(
        review_status=WorkOrderDeliverable.ReviewStatus.REJECTED,
        rejection_category__in=[
            WorkOrderDeliverable.RejectionCategory.CUSTOMER_NEW_INFO,
            WorkOrderDeliverable.RejectionCategory.OTHER,
        ],
    )
    reviewed_qs = filter_local_date_range(reviewed_qs, "reviewed_at", date_from=start_date, date_to=end_date)
    # **الاسمُ يقول ما يَعِدّ**: هذان عددا **مُسلَّمات** مُراجَعة لا وحداتِ خدمة؛ وتسميتُهما
    # `_units` هي بعينها المزلقُ الذي أنتج خلطَ المحور الأوّل (بسطٌ بالوحدات ومقامٌ
    # بالصفوف)، فلا تُترك لتضلّ القارئَ التالي. ودلالةُ «المراجعة الأولى» في §٥ مسألةٌ
    # مفتوحةٌ مرفوعةٌ للمالك: إعادةُ عملٍ رُفض ثم اعتُمد تُقرأ الآن 50% لا سقوطاً في
    # المرّة الأولى — تغييرُها تغييرُ مقياسٍ لا إصلاحُ خطأ.
    first_reviewed_deliverables = reviewed_qs.count()
    first_pass_approved_deliverables = reviewed_qs.filter(
        review_status=WorkOrderDeliverable.ReviewStatus.APPROVED
    ).count()
    quality_score = None
    if first_reviewed_deliverables > 0:
        quality_score = (
            Decimal(first_pass_approved_deliverables) / Decimal(first_reviewed_deliverables) * Decimal("100.00")
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    # ── المحور ٣: الالتزام بالـSLA (20%) — لا إعادة كتابة لحساب الأجل ────
    accepted_qs = WorkOrderDeliverable.objects.filter(
        work_order__assignee=employee,
        work_order__tenant_id__in=standard_tenant_ids,
        review_status=WorkOrderDeliverable.ReviewStatus.APPROVED,
    ).select_related("work_order")
    accepted_qs = filter_local_date_range(accepted_qs, "reviewed_at", date_from=start_date, date_to=end_date)
    accepted_list = list(accepted_qs)
    eligible_accepted_deliverables = len(accepted_list)
    on_time_count = 0
    for deliv in accepted_list:
        sla_info = calculate_work_order_sla(work_order=deliv.work_order)
        if not sla_info["is_overdue"]:
            on_time_count += 1
    sla_score = None
    if eligible_accepted_deliverables > 0:
        sla_score = (
            Decimal(on_time_count) / Decimal(eligible_accepted_deliverables) * Decimal("100.00")
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    # ── المحور ٤: رضا العملاء (10%) — نفس مصدر محور #207 بالضبط ─────────
    # `service_date` عمود `DateField` صريح — لا `filter_local_date_range` هنا
    # (تلك للحقول الزمنية `DateTimeField` وحدها)، بلا `__date` بحال.
    ratings_qs = DailyRating.objects.filter(
        employee=employee, tenant_id__in=standard_tenant_ids,
        service_date__gte=start_date, service_date__lte=end_date,
    )
    ratings_sample_size = ratings_qs.count()
    satisfaction_score = None
    if ratings_sample_size >= min_sample_size:
        avg_stars = ratings_qs.aggregate(Avg("stars"))["stars__avg"] or 0.0
        satisfaction_score = (
            (Decimal(str(avg_stars)) / Decimal("5.00")) * Decimal("100.00")
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    axis_raw_scores: dict[str, Decimal] = {}
    applicable_axes: set[str] = set()
    axis_details: dict[str, dict] = {
        PILOT_AXIS_TASK_COMPLETION: {
            "numerator": completion_numerator,
            "denominator": completion_denominator,
            "exclusions": ["onboarding", "waiting_customer", "transferred_before_due"],
            # الدرجةُ مقصوصةٌ عند 100 والنسبةُ الخامُ كما هي — يُقرأ منها الفائضُ فوق الطاقة.
            "raw_percent": float(completion_raw_percent) if completion_raw_percent is not None else None,
            # روابطُ مستنداتٍ لا بندَ لها في الكتالوج النشط: مقامٌ ناقصٌ يرفع الدرجةَ بغير حقّ.
            "uncatalogued_document_links": uncatalogued_links,
        },
        PILOT_AXIS_QUALITY: {
            "numerator": first_pass_approved_deliverables,
            "denominator": first_reviewed_deliverables,
            "exclusions": ["customer_new_info", "other"],
        },
        PILOT_AXIS_SLA: {
            "numerator": on_time_count,
            "denominator": eligible_accepted_deliverables,
            "exclusions": ["waiting_customer"],
        },
        PILOT_AXIS_SATISFACTION: {
            "numerator": float(ratings_qs.aggregate(Sum("stars"))["stars__sum"] or 0),
            "denominator": 5 * ratings_sample_size,
            "exclusions": [],
            "sample_size": ratings_sample_size,
            "min_sample_size": min_sample_size,
        },
    }
    if completion_score is not None:
        applicable_axes.add(PILOT_AXIS_TASK_COMPLETION)
        axis_raw_scores[PILOT_AXIS_TASK_COMPLETION] = completion_score
    if quality_score is not None:
        applicable_axes.add(PILOT_AXIS_QUALITY)
        axis_raw_scores[PILOT_AXIS_QUALITY] = quality_score
    if sla_score is not None:
        applicable_axes.add(PILOT_AXIS_SLA)
        axis_raw_scores[PILOT_AXIS_SLA] = sla_score
    if satisfaction_score is not None:
        applicable_axes.add(PILOT_AXIS_SATISFACTION)
        axis_raw_scores[PILOT_AXIS_SATISFACTION] = satisfaction_score

    redistributed_weights = redistribute_axis_weights(
        raw_weights, applicable_axes, all_axes=ALL_PILOT_PERFORMANCE_AXES, default_weights=DEFAULT_PILOT_AXIS_WEIGHTS,
    )

    axes_breakdown = {}
    weighted_sum = Decimal("0.00")
    for axis in ALL_PILOT_PERFORMANCE_AXES:
        is_app = axis in applicable_axes
        w = redistributed_weights.get(axis, Decimal("0.00"))
        sc = axis_raw_scores.get(axis, Decimal("0.00"))
        contrib = (w * sc / Decimal("100.00")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if is_app:
            weighted_sum += contrib
        # §٥ تطلب عرضَ «الوزن الأصلي والفعلي» معاً: الفعليُّ وحدَه يُخفي أنّ محوراً غيرَ
        # منطبقٍ أُسقط وأُعيد توزيعُ وزنه، فيقرأ الموظّفُ وزناً لم تضعه السياسةُ قطّ
        # ولا يعرف أنّ محوراً غاب. (هذه حلقةُ الـpilot وحدَها — لمحرّك #207 حلقتُه.)
        original_w = Decimal(str(raw_weights.get(axis, 0) or 0))
        axes_breakdown[axis] = {
            "applicable": is_app,
            "weight": w,
            "weight_pct": float(w),
            "weight_original": original_w,
            "weight_original_pct": float(original_w),
            "score": sc,
            "score_pct": float(sc),
            "weighted_contribution": contrib,
            **axis_details[axis],
        }

    # حجم العينة الإجمالي: مقام محور الجودة، أشمل مقياسٍ لـ«هل عمل مراجَع هذا الشهر».
    sample_size = first_reviewed_deliverables
    if sample_size < min_sample_size:
        status = PerformanceSnapshot.Status.INSUFFICIENT_DATA
        composite_score = None
        status_message = "بيانات غير كافية"
    else:
        status = PerformanceSnapshot.Status.CALCULATED
        composite_score = min(Decimal("100.00"), max(Decimal("0.00"), weighted_sum)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        status_message = "محسوبة"

    # ── الحضورُ على المنصّة: معامِلٌ على المركَّب (#212 212-D) ────────────────
    # قرارُ المالك: «العدّادُ يؤثّر على التقييم — حدٌّ أدنى ثلاثُ ساعات، وما زاد
    # علاماتٌ أكثر، وما قلّ خصم». و«الخصم» تعديلٌ على المركَّب **لا محورٌ خامس**:
    # محاورُ الـpilot أربعةٌ ومجموعُ أوزانها مئةٌ يرفض `_validate_pilot_weights`
    # غيرَها، فمحورٌ خامسٌ كان يستلزم إعادةَ كتابة أوزانٍ قرّرها المالكُ بنفسِه.
    #
    # ولا يُغذَّى `attendance_regularity` القديم: ذاك محورُ حاسبةٍ أخرى
    # (`calculate_employee_performance`) لا تُعرَض للموظّف — واجهتُه تعرض محاورَ
    # الـpilot، فتغذيةُ محورٍ لا يراه أحدٌ أثرُها صفرٌ على الشاشة.
    #
    # والنتيجةُ **تُعرَض قبل وبعد**: خصمٌ لا يرى صاحبُه مقدارَه ولا سببَه شكوى
    # قادمةٌ لا تقييم.
    presence = presence_discipline_factor(
        employee=employee, start_date=start_date, end_date=end_date,
        min_hours_per_day=policy_dict.get("presence_min_hours_per_day"),
        day_cap_percent=policy_dict.get("presence_day_cap_percent"),
    )
    score_before_presence = composite_score
    if composite_score is not None and presence["is_applicable"]:
        composite_score = min(
            Decimal("100.00"),
            max(Decimal("0.00"), composite_score * Decimal(str(presence["factor"]))),
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    presence["score_before"] = float(score_before_presence) if score_before_presence is not None else None
    presence["score_after"] = float(composite_score) if composite_score is not None else None

    return {
        "status": status,
        "status_message": status_message,
        "composite_score": composite_score,
        "score_before_presence": score_before_presence,
        "presence": presence,
        "sample_size": sample_size,
        "min_sample_size": min_sample_size,
        "axes": axes_breakdown,
        "weights_sum": sum(redistributed_weights.values()) if redistributed_weights else Decimal("0.00"),
        "policy_used": policy_dict,
    }


def _pilot_policy_dict(policy: PerformanceEvaluationPolicy | None, specialty: str = "") -> dict:
    if policy is None:
        return get_default_pilot_policy_dict(specialty)
    return {
        "policy_id": policy.pk,
        "version": policy.version,
        "specialty": policy.specialty,
        "weights": policy.weights or {k: float(v) for k, v in DEFAULT_PILOT_AXIS_WEIGHTS.items()},
        "min_sample_size": policy.min_sample_size,
        "review_grace_period_hours": policy.review_grace_period_hours,
        "presence_min_hours_per_day": float(policy.presence_min_hours_per_day),
        "presence_day_cap_percent": int(policy.presence_day_cap_percent),
    }


@transaction.atomic
def capture_pilot_performance_snapshot(
    *,
    employee: PlatformEmployee,
    period_year: int,
    period_month: int,
    evaluation_policy: PerformanceEvaluationPolicy | None = None,
    captured_by=None,
    force_refresh: bool = False,
    policy_dict: dict | None = None,
) -> PerformanceSnapshot:
    """التقاط لقطة شهرية بمحاور الـpilot الأربعة — idempotent، بنفس اصطلاح
    `capture_performance_snapshot` (#207) واستعمال نفس نموذج `PerformanceSnapshot`.

    **لقطة مجمَّدة لا تتغيّر بتعديل السياسة لاحقاً**: `policy_snapshot` يحمل
    نسخةً ثابتةً من الأوزان وقت الالتقاط، و`evaluation_policy` يحمل فقط مرجع
    أيّ نسخة استُعملت — تعديل تلك النسخة لاحقاً (ممنوعٌ أصلاً، تُستنسخ لا تُعدَّل)
    لا يمسّ هذا الصفّ بحال.

    و`policy_dict` (210-F) يُمرَّر حين تُعاد لقطةٌ قائمةٌ فتُحسب على **سياستها
    المجمَّدة** لا على السارية اليوم: بدونه كانت `force_refresh` تقرأ السياسةَ
    النشطةَ لحظتَها فتُعيد تسعيرَ شهرٍ قديمٍ بأوزانٍ نُشرت بعده — وهو بعينه
    «لا أثر رجعي» الذي بُني عليه تجميدُ اللقطة.
    """
    emp_pk = getattr(employee, "pk", employee)
    locked_emp = PlatformEmployee.objects.select_for_update().get(pk=emp_pk)

    existing = PerformanceSnapshot.objects.filter(
        employee=locked_emp, period_year=period_year, period_month=period_month,
    ).first()
    if existing and not force_refresh:
        return existing

    if policy_dict is None:
        if evaluation_policy is None:
            evaluation_policy = get_active_performance_evaluation_policy(specialty=locked_emp.specialty)
        # **المستهدَفُ جزءٌ من مقياس الشهر فيُجمَّد معه.** الأوزانُ وحدَها لا تكفي:
        # مقامُ محور الإنجاز مقصوصٌ بـ`monthly_units_target`، فتركُه حيّاً يعني أنّ
        # ضبطَه اليومَ يُعيد تسعيرَ كلّ شهرٍ يُعاد التقاطُه — «لا أثر رجعي» (210-د).
        policy_dict = {
            **_pilot_policy_dict(evaluation_policy, locked_emp.specialty),
            "monthly_units_target": str(locked_emp.monthly_units_target or Decimal("0.00")),
        }

    perf_result = calculate_employee_pilot_performance(
        employee=locked_emp, period_year=period_year, period_month=period_month, policy_dict=policy_dict,
    )

    now = timezone.now()
    if existing and force_refresh:
        existing.status = perf_result["status"]
        existing.composite_score = perf_result["composite_score"]
        existing.sample_size = perf_result["sample_size"]
        existing.policy_profile = None
        existing.evaluation_policy = evaluation_policy
        existing.policy_snapshot = _make_json_safe(policy_dict)
        existing.metrics_data = {}
        existing.axes_data = _make_json_safe(perf_result["axes"])
        existing.rework_rate = Decimal("0.00")
        existing.processed_sales_value = Decimal("0.00")
        existing.captured_by = captured_by
        existing.captured_at = now
        existing.save()
        return existing

    snapshot = PerformanceSnapshot.objects.create(
        employee=locked_emp,
        period_year=period_year,
        period_month=period_month,
        status=perf_result["status"],
        composite_score=perf_result["composite_score"],
        sample_size=perf_result["sample_size"],
        policy_profile=None,
        evaluation_policy=evaluation_policy,
        policy_snapshot=_make_json_safe(policy_dict),
        metrics_data={},
        axes_data=_make_json_safe(perf_result["axes"]),
        rework_rate=Decimal("0.00"),
        processed_sales_value=Decimal("0.00"),
        captured_by=captured_by,
        captured_at=now,
    )
    log_platform_activity(
        employee=locked_emp,
        tenant=None,
        action=PlatformActivityLog.Action.SNAPSHOT_CAPTURED,
        entity_type="performance_snapshot",
        entity_id=snapshot.pk,
        description=f"التقاط لقطة أداء (pilot) لشهر {period_year}/{period_month}",
        details={
            "period_year": period_year,
            "period_month": period_month,
            "status": snapshot.status,
            "composite_score": str(snapshot.composite_score) if snapshot.composite_score is not None else None,
        },
        created_at=now,
    )
    return snapshot
