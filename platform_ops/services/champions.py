"""أبطال KTRA (§١٠): الفئات الشهرية واللوحة واعتراضات الأداء وإعادة الالتقاط."""
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from ..models import (
    AcquisitionCommissionLine,
    PerformanceReviewRequest,
    PerformanceSnapshot,
    PlatformActivityLog,
    PlatformEmployee,
    WalletLineStatus,
)
from .foundation import PlatformOpsError
from .performance import (
    PILOT_AXIS_TASK_COMPLETION,
    PILOT_AXIS_QUALITY,
    PILOT_AXIS_SLA,
    PILOT_AXIS_SATISFACTION,
)
from .pilot_performance import (
    calculate_employee_pilot_performance,
    capture_pilot_performance_snapshot,
)
from .activity import log_platform_activity

# ==============================================================================
# KTRA Champions (§١٠) — لوحةٌ إيجابيّةٌ شهريّةٌ بستّ فئات
# ==============================================================================

CHAMPION_CATEGORY_QUALITY = "quality"
CHAMPION_CATEGORY_SLA = "sla"
CHAMPION_CATEGORY_SATISFACTION = "satisfaction"
CHAMPION_CATEGORY_COMPLETION = "approved_completion"
CHAMPION_CATEGORY_ACQUISITION = "paid_acquisition"
CHAMPION_CATEGORY_IMPROVEMENT = "documented_improvement"

CHAMPION_CATEGORY_LABELS = {
    CHAMPION_CATEGORY_QUALITY: "الجودة",
    CHAMPION_CATEGORY_SLA: "الالتزام بالـSLA",
    CHAMPION_CATEGORY_SATISFACTION: "رضا العملاء",
    CHAMPION_CATEGORY_COMPLETION: "الإنجاز المعتمد",
    CHAMPION_CATEGORY_ACQUISITION: "الاكتساب المدفوع",
    CHAMPION_CATEGORY_IMPROVEMENT: "التحسّن الموثّق",
}

# أربعُ فئاتٍ تقابل محاورَ الـpilot مباشرةً — **لا الدرجةَ المركّبة**، فـ§١٠ تمنع
# «استخدام الدرجة المركبة وحدها»، وفئةٌ لكلّ محورٍ تُظهر أين برع كلُّ واحدٍ بعينه.
CHAMPION_AXIS_CATEGORIES = {
    CHAMPION_CATEGORY_QUALITY: PILOT_AXIS_QUALITY,
    CHAMPION_CATEGORY_SLA: PILOT_AXIS_SLA,
    CHAMPION_CATEGORY_SATISFACTION: PILOT_AXIS_SATISFACTION,
    CHAMPION_CATEGORY_COMPLETION: PILOT_AXIS_TASK_COMPLETION,
}

#: حدُّ التحسّن الذي يُعدّ «موثّقاً» — نقاطٌ مئويّةٌ على الدرجة المركّبة بين شهرين.
CHAMPION_IMPROVEMENT_MIN_DELTA = Decimal("5.00")

#: كم اسماً يُعرض لكلّ فئة. **قِمّةٌ فقط**: §١٠ تمنع «ترتيب الأسوأ»، وقائمةٌ كاملةٌ
#: مرتَّبةٌ تنتج ترتيبَ الأسوأ ضمناً مهما سُمّيت.
CHAMPION_TOP_N = 3


def build_champions_board(*, period_year: int, period_month: int, top_n: int = CHAMPION_TOP_N) -> dict:
    """لوحةُ Champions لشهرٍ واحد (§١٠).

    **ما لا يظهر فيها، بنصّ المواصفة**: «لا رواتب، لا قيم عمولات، لا أسماء عملاء،
    لا ترتيب للأسوأ، ولا دخول لمن لا يملك حد العينة». فالاكتسابُ يُعَدّ **عدداً**
    لا مبلغاً، ولا اسمَ شركةٍ في أيّ دليل، ولا تُعاد إلا القمّةُ لكلّ فئة.

    و«التحسّن الموثّق» — الفئةُ السادسة التي لا تعرّفها المواصفة — يُقرأ هنا **فرقَ
    الدرجة المركّبة بين هذا الشهر والذي قبله** بما لا يقلّ عن
    `CHAMPION_IMPROVEMENT_MIN_DELTA` نقطة. والدليلُ هو الرقمان نفساهما، ولقطتاهما
    المجمَّدتان قائمتان — فهو «موثّق» بالمعنى الحرفيّ لا بتقديرٍ بشريّ. وهذا
    اجتهادٌ مُعلَنٌ لا نصٌّ منقول: إن أراد المالكُ تعريفاً آخر فمكانُه هنا وحدَه.
    """
    employees = list(
        PlatformEmployee.objects.filter(status=PlatformEmployee.Status.ACTIVE).select_related("user")
    )
    if not employees:
        return {"period_year": period_year, "period_month": period_month, "categories": []}

    prev_year, prev_month = (period_year, period_month - 1) if period_month > 1 else (period_year - 1, 12)

    # حسابٌ حيٌّ لكلّ موظّف: اللقطةُ المجمَّدة تحفظ الدرجةَ المركّبة وحجمَ العينة
    # ولا تحفظ المحاورَ مفصَّلةً، والفئاتُ محاورُ لا مركَّب. عددُ موظّفي الـpilot
    # صغيرٌ بحكم المرحلة، وإن كبر فمكانُ العلاج لقطةٌ تحفظ المحاور لا كاشٌ هنا.
    per_employee: dict[int, dict] = {}
    for employee in employees:
        try:
            per_employee[employee.pk] = calculate_employee_pilot_performance(
                employee=employee, period_year=period_year, period_month=period_month,
            )
        except Exception:  # noqa: BLE001 — موظّفٌ بلا بياناتٍ لا يُسقط اللوحةَ لبقيّة الفريق
            continue

    names = {e.pk: e.user.username for e in employees}
    categories: list[dict] = []

    for category, axis in CHAMPION_AXIS_CATEGORIES.items():
        entries = []
        for employee_pk, result in per_employee.items():
            # **حدُّ العينة شرطُ دخول**: لا مركزَ لمن لا دليلَ كافٍ عليه.
            if result.get("status") != PerformanceSnapshot.Status.CALCULATED:
                continue
            detail = (result.get("axes") or {}).get(axis)
            if not detail or not detail.get("applicable"):
                continue
            score = Decimal(str(detail.get("score_pct") or 0))
            entries.append({
                "employee_id": employee_pk,
                "employee_name": names.get(employee_pk, ""),
                "value": float(score),
                "evidence": (
                    f"{detail.get('numerator')} من {detail.get('denominator')} "
                    f"خلال {period_year}/{period_month}"
                ),
            })
        entries.sort(key=lambda row: -row["value"])
        categories.append({
            "category": category,
            "category_label": CHAMPION_CATEGORY_LABELS[category],
            "unit": "%",
            "entries": entries[:top_n],
        })

    # الاكتسابُ المدفوع: **عدداً لا مبلغاً**، وبلا اسم شركة.
    paid_counts: dict[int, int] = {}
    for row in AcquisitionCommissionLine.objects.filter(
        period_year=period_year,
        period_month=period_month,
        status__in=[WalletLineStatus.APPROVED, WalletLineStatus.PAYABLE, WalletLineStatus.PAID],
    ).values_list("employee_id", flat=True):
        paid_counts[row] = paid_counts.get(row, 0) + 1
    acquisition_entries = [
        {
            "employee_id": pk,
            "employee_name": names.get(pk, ""),
            "value": float(count),
            "evidence": f"{count} عميلاً باستحقاقٍ مؤكَّدٍ في {period_year}/{period_month}",
        }
        for pk, count in paid_counts.items()
        if pk in names
    ]
    acquisition_entries.sort(key=lambda row: -row["value"])
    categories.append({
        "category": CHAMPION_CATEGORY_ACQUISITION,
        "category_label": CHAMPION_CATEGORY_LABELS[CHAMPION_CATEGORY_ACQUISITION],
        "unit": "عميل",
        "entries": acquisition_entries[:top_n],
    })

    # التحسّنُ الموثّق: فرقُ الدرجة المركّبة عن الشهر السابق.
    previous = {
        row.employee_id: row.composite_score
        for row in PerformanceSnapshot.objects.filter(
            period_year=prev_year, period_month=prev_month, status=PerformanceSnapshot.Status.CALCULATED,
        )
        if row.composite_score is not None
    }
    improvement_entries = []
    for employee_pk, result in per_employee.items():
        if result.get("status") != PerformanceSnapshot.Status.CALCULATED:
            continue
        current = result.get("composite_score")
        before = previous.get(employee_pk)
        if current is None or before is None:
            continue
        delta = Decimal(str(current)) - Decimal(str(before))
        if delta < CHAMPION_IMPROVEMENT_MIN_DELTA:
            continue
        improvement_entries.append({
            "employee_id": employee_pk,
            "employee_name": names.get(employee_pk, ""),
            "value": float(delta),
            "evidence": (
                f"من {before}% في {prev_year}/{prev_month} إلى {current}% في {period_year}/{period_month}"
            ),
        })
    improvement_entries.sort(key=lambda row: -row["value"])
    categories.append({
        "category": CHAMPION_CATEGORY_IMPROVEMENT,
        "category_label": CHAMPION_CATEGORY_LABELS[CHAMPION_CATEGORY_IMPROVEMENT],
        "unit": "نقطة",
        "entries": improvement_entries[:top_n],
    })

    return {"period_year": period_year, "period_month": period_month, "categories": categories}


def request_performance_review(*, employee, period_year: int, period_month: int, axis: str = "", reason: str):
    """اعتراضُ الموظّف على نتيجةِ شهرٍ بسببٍ مكتوب (القصة ٤٤).

    **السببُ إلزاميّ**: «طلب مراجعة نتيجة **مع سبب**» — وطلبٌ بلا سببٍ لا يُصحّح
    خطأَ بياناتٍ ولا تصنيفاً، بل يفتح صفّاً لا يعرف المديرُ ماذا يفعل به.

    **وطلبٌ مفتوحٌ واحدٌ لكلّ (موظّف، فترة، محور)**: الحارسُ في الخدمة لا في قيدٍ
    شرطيّ — MySQL تتجاهل القيودَ الشرطيّة بصمت، وقد سبق أن كلّف ذلك هذا المستودعَ
    قيداً ظنَّه قائماً. والطلبُ المردودُ لا يمنع طلباً جديداً: الردُّ قد يكشف بياناتٍ
    جديدة.
    """
    reason = str(reason or "").strip()
    if not reason:
        raise PlatformOpsError("reason_required", "سبب طلب المراجعة مطلوب.")
    axis = str(axis or "").strip()
    with transaction.atomic():
        existing = (
            PerformanceReviewRequest.objects.select_for_update()
            .filter(
                employee=employee,
                period_year=period_year,
                period_month=period_month,
                axis=axis,
                status=PerformanceReviewRequest.Status.OPEN,
            )
            .first()
        )
        if existing is not None:
            raise PlatformOpsError(
                "review_request_already_open",
                "لديك طلبُ مراجعةٍ مفتوحٌ لهذه الفترة بالفعل.",
            )
        created = PerformanceReviewRequest.objects.create(
            employee=employee,
            period_year=period_year,
            period_month=period_month,
            axis=axis,
            reason=reason,
        )
    log_platform_activity(
        employee=employee,
        action=PlatformActivityLog.Action.OTHER,
        description=f"طلبُ مراجعة نتيجة {period_year}/{period_month} — {reason[:200]}",
        entity_type="performance_review_request",
        entity_id=created.pk,
        details={"operation": "request_performance_review", "axis": axis},
    )
    return created


def resolve_performance_review(*, review_request, accepted: bool, resolution_note: str, actor=None):
    """ردُّ مدير العمليات على اعتراض: قبولٌ مع تصحيحٍ عند المصدر، أو رفضٌ مُعلَّل.

    **ولا يمسّ هذا الفعلُ الدرجةَ إطلاقاً.** القبولُ يعني أنّ المديرَ سيصحّح بيانةً
    أو تصنيفَ ردٍّ عند مصدره ثمّ تُعاد اللقطة — فلو رفع هذا الفعلُ الدرجةَ مباشرةً
    لصار طلبُ المراجعة باباً خلفيّاً يلتفّ على الحساب من الأعمال.
    """
    note = str(resolution_note or "").strip()
    if not note:
        raise PlatformOpsError("resolution_note_required", "ردُّ المدير مطلوب.")
    with transaction.atomic():
        locked = PerformanceReviewRequest.objects.select_for_update().get(pk=review_request.pk)
        if locked.status != PerformanceReviewRequest.Status.OPEN:
            raise PlatformOpsError("review_request_not_open", "هذا الطلبُ مردودٌ عليه سلفاً.")
        locked.status = (
            PerformanceReviewRequest.Status.ACCEPTED if accepted else PerformanceReviewRequest.Status.REJECTED
        )
        locked.resolution_note = note
        locked.resolved_by = actor
        locked.resolved_at = timezone.now()
        locked.save(update_fields=["status", "resolution_note", "resolved_by", "resolved_at", "updated_at"])
    log_platform_activity(
        employee=locked.employee,
        action=PlatformActivityLog.Action.OTHER,
        description=f"ردٌّ على اعتراض {locked.period_year}/{locked.period_month}: {locked.get_status_display()}",
        entity_type="performance_review_request",
        entity_id=locked.pk,
        details={
            "operation": "resolve_performance_review",
            "actor_user_id": getattr(actor, "pk", None),
            "accepted": bool(accepted),
        },
    )
    return locked


def recapture_performance_after_accepted_review(*, review_request, actor=None) -> PerformanceSnapshot:
    """إعادةُ التقاط لقطةِ شهرٍ بعد قبولِ اعتراضٍ عليه (القصة ٤٤، تتمّة 210-F).

    **هذه هي الخطوةُ التي كان وعدُها معلَّقاً في الهواء.** `resolve_performance_review`
    لا تمسّ الدرجةَ عمداً — «القبولُ يعني تصحيحاً عند المصدر ثمّ تُعاد اللقطة» —
    لكنّ «تُعاد اللقطة» لم يكن لها مسارٌ واحدٌ في النظام: `force_refresh` موجودةٌ
    في `capture_pilot_performance_snapshot` ولا تستدعيها إلا دالّةُ الإغلاق، والإغلاقُ
    نفسُه idempotent فلا يُعيد الحساب. فكان قبولُ الاعتراض فعلاً بلا أثرٍ إلى الأبد.

    **والصلاحيةُ مقيَّدةٌ بالمبرِّر لا بالرتبة وحدَها**: لا تُعاد لقطةٌ إلا ولها
    اعتراضٌ **مقبولٌ** على الشهر نفسِه. فإعادةُ الالتقاط ليست زرّاً يرفع درجةً
    متى شاء المدير، بل أثرُ قرارٍ مكتوبٍ مُعلَّلٍ مسجَّلٍ في `PerformanceReviewRequest`.

    **ولا تُمسّ المحفظة.** أسطرُ الشهر قد تكون `PAID`، وتصحيحُها بابُه الظاهرُ
    `adjust_wallet_line` الذي يُنشئ سطرَ تسويةٍ يُرى — لا كتابةٌ فوق سطرٍ مدفوع.
    فتعديلُ الدرجةِ هنا يُعيد الرقمَ ويترك المالَ لمساره المُدقَّق.
    """
    with transaction.atomic():
        locked = PerformanceReviewRequest.objects.select_for_update().get(pk=review_request.pk)
        if locked.status != PerformanceReviewRequest.Status.ACCEPTED:
            raise PlatformOpsError(
                "review_request_not_accepted",
                "لا تُعاد اللقطة إلا بعد قبول الاعتراض — القبولُ هو مبرّرُ إعادة الحساب.",
            )
        employee = locked.employee
        # **السياسةُ تبقى سياسةَ الشهر لا سياسةَ اليوم.** بلا تمرير النسخة المجمَّدة
        # كانت `force_refresh` تُعيد قراءةَ السياسة النشطة لحظتَها، فاعتراضٌ يُقبَل
        # اليوم يُعيد تسعيرَ آذار بأوزانٍ نُشرت في نيسان ويمحو نسخةَ آذار المجمَّدة —
        # وتجميدُ اللقطة إنّما بُني ليمنع هذا بالضبط (210-D: «لا أثر رجعي»).
        # التصحيحُ يمسّ **البيانات** لا المقياس.
        frozen = PerformanceSnapshot.objects.filter(
            employee=employee, period_year=locked.period_year, period_month=locked.period_month,
        ).first()
        before = frozen.composite_score if frozen is not None else None
        snapshot = capture_pilot_performance_snapshot(
            employee=employee,
            period_year=locked.period_year,
            period_month=locked.period_month,
            evaluation_policy=frozen.evaluation_policy if frozen is not None else None,
            policy_dict=dict(frozen.policy_snapshot) if frozen is not None and frozen.policy_snapshot else None,
            captured_by=actor,
            force_refresh=True,
        )

    log_platform_activity(
        employee=employee,
        action=PlatformActivityLog.Action.OTHER,
        description=(
            f"إعادةُ التقاط لقطة {locked.period_year}/{locked.period_month} بعد قبول اعتراض"
        ),
        entity_type="performance_snapshot",
        entity_id=snapshot.pk,
        details={
            "operation": "recapture_performance_after_accepted_review",
            "actor_user_id": getattr(actor, "pk", None),
            "review_request_id": locked.pk,
            # الرقمان معاً: تغييرُ درجةٍ بلا «قبلُ وبعدُ» في السجلّ لا يُراجَع.
            "composite_before": str(before) if before is not None else None,
            "composite_after": str(snapshot.composite_score) if snapshot.composite_score is not None else None,
        },
    )
    return snapshot
