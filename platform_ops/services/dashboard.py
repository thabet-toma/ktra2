"""اللوحة وشريط التدخل: ثوابت الشذوذات وكشف الشذوذ وملخّص لوحة المنصة."""
from decimal import Decimal

from django.db.models import Count, Max
from django.utils import timezone

from hr.models import UserDevice
from tenants.models import Tenant

from ..models import (
    Engagement,
    PlatformPresenceDay,
    PerformanceSnapshot,
    PlatformEmployee,
    PlatformMeeting,
    PlatformMeetingAttendance,
    PlatformTaskAssignment,
    ServiceSubscription,
    WorkOrder,
)
from .activity import (
    get_employee_last_active,
    is_recently_active,
)
from .performance import calculate_employee_performance
from .eligibility import eligible_service_tenant_ids
from .evaluation_policy import (
    get_active_performance_evaluation_policy,
    get_default_pilot_policy_dict,
)

# ==============================================================================
# خدمات المرحلة السادسة (م٦): الإشعارات، النشاط العابر، اللوحة وشريط التدخل
# ==============================================================================

ANOMALY_CRITICAL_DELAY = "critical_delay"
ANOMALY_OVERLOADED = "overloaded"
ANOMALY_ABSENT_WITH_WORK = "absent_with_work"
ANOMALY_LOW_SCORE = "low_score"


def detect_platform_anomalies(
    *,
    employee: PlatformEmployee | None = None,
    last_active_by_user: dict | None = None,
    tenant_ids: list[int] | None = None,
    now=None,
) -> list[dict]:
    """كشف الشذوذ في مركز قيادة العمليات (أربعة أنواع لا أكثر — م٦).

    1. تأخر حرج (critical_delay): أمر عمل تجاوز الأجل النهائي (deadline_at < now) وهو قيد التشغيل.
    2. حمل زائد (overloaded): حجم العمل النشط يتجاوز مستهدف السعة الموزون (capacity_target).
    3. موظف غائب وعليه عمل (absent_with_work): آخر ظهور > 15 دقيقة ولديه أوامر عمل معلقة.
    4. درجة هابطة (low_score): الدرجة المركبة أقل من 70%.

    الترتيب: الأسوأ أولاً.
    """
    current_time = now or timezone.now()
    anomalies = []

    # 1. الموظفون المفحوصون
    emp_qs = PlatformEmployee.objects.select_related("user").filter(
        status=PlatformEmployee.Status.ACTIVE
    )
    if employee:
        emp_qs = emp_qs.filter(pk=employee.pk)

    active_employees = list(emp_qs)

    # 2. فحص أوامر العمل المتأخرة (تأخر حرج)
    wo_qs = WorkOrder.objects.select_related("tenant", "assignee__user").filter(
        status__in=[
            WorkOrder.Status.RECEIVED,
            WorkOrder.Status.SCREENING,
            WorkOrder.Status.DATA_ENTRY,
            WorkOrder.Status.REVIEW,
        ],
        deadline_at__isnull=False,
        deadline_at__lt=current_time,
    )
    if employee:
        wo_qs = wo_qs.filter(assignee=employee)
    if tenant_ids is not None:
        wo_qs = wo_qs.filter(tenant_id__in=tenant_ids)

    for wo in wo_qs:
        delay_seconds = int((current_time - wo.deadline_at).total_seconds())
        delay_hours = round(delay_seconds / 3600, 1)
        anomalies.append({
            "type": ANOMALY_CRITICAL_DELAY,
            "anomaly_type": ANOMALY_CRITICAL_DELAY,
            "type_display": "تأخر حرج",
            "severity": "critical",
            "severity_weight": 100,
            "sort_metric": delay_seconds,
            "employee_id": wo.assignee_id,
            "employee_name": wo.assignee.user.username if wo.assignee and wo.assignee.user else "غير مسند",
            "tenant_id": wo.tenant_id,
            "tenant_name": wo.tenant.CompanyName if wo.tenant else "",
            "work_order_id": wo.pk,
            "work_order_title": wo.title,
            "message": f"أمر العمل '{wo.title}' متأخر عن موعده بـ {delay_hours} ساعة",
            "created_at": wo.deadline_at.isoformat(),
        })

    # 3. فحص الموظفين
    for emp in active_employees:
        emp_work_orders = WorkOrder.objects.filter(
            assignee=emp,
            status__in=[
                WorkOrder.Status.RECEIVED,
                WorkOrder.Status.SCREENING,
                WorkOrder.Status.DATA_ENTRY,
                WorkOrder.Status.REVIEW,
                WorkOrder.Status.WAITING_CUSTOMER,
            ],
        )
        if tenant_ids is not None:
            emp_work_orders = emp_work_orders.filter(tenant_id__in=tenant_ids)

        active_count = emp_work_orders.count()

        # أ) حمل زائد: موزون بهدف سعة التخصص
        if emp.capacity_target and emp.capacity_target > Decimal("0.00"):
            if Decimal(active_count) > emp.capacity_target:
                overload_diff = float(Decimal(active_count) - emp.capacity_target)
                anomalies.append({
                    "type": ANOMALY_OVERLOADED,
                    "anomaly_type": ANOMALY_OVERLOADED,
                    "type_display": "حمل زائد",
                    "severity": "high",
                    "severity_weight": 80,
                    "sort_metric": overload_diff,
                    "employee_id": emp.pk,
                    "employee_name": emp.user.username if emp.user else "",
                    "tenant_id": None,
                    "tenant_name": None,
                    "work_order_id": None,
                    "work_order_title": None,
                    "message": f"الموظف يحمل {active_count} أمر عمل وتجاوز سعته المستهدفة ({emp.capacity_target})",
                    "created_at": current_time.isoformat(),
                })

        # ب) موظف غائب وعليه عمل (عتبة 15 دقيقة)
        # الخريطةُ المحسوبةُ مرّةً واحدةً تُمرَّر من اللوحة؛ وبلاها يُستعلَم لموظّفٍ واحد.
        if last_active_by_user is not None:
            last_active = last_active_by_user.get(emp.user_id)
        else:
            last_active = get_employee_last_active(emp.user)
        active_recently = is_recently_active(last_active, now=current_time, threshold_minutes=15)
        if not active_recently and active_count > 0:
            if last_active:
                absent_minutes = int((current_time - last_active).total_seconds() / 60)
                absent_text = f"غائب منذ {absent_minutes} دقيقة"
            else:
                absent_minutes = 999999
                absent_text = "لم يسجل دخولاً بعد"

            anomalies.append({
                "type": ANOMALY_ABSENT_WITH_WORK,
                "anomaly_type": ANOMALY_ABSENT_WITH_WORK,
                "type_display": "موظف غائب وعليه عمل",
                "severity": "high",
                "severity_weight": 85,
                "sort_metric": absent_minutes,
                "employee_id": emp.pk,
                "employee_name": emp.user.username if emp.user else "",
                "tenant_id": None,
                "tenant_name": None,
                "work_order_id": None,
                "work_order_title": None,
                "message": f"الموظف {absent_text} ولديه {active_count} أمر عمل معلق",
                "created_at": current_time.isoformat(),
            })

        # ج) درجة هابطة (أداء أقل من 70%)
        perf = calculate_employee_performance(employee=emp)
        score = perf.get("composite_score")
        if score is None:
            latest_snapshot = (
                PerformanceSnapshot.objects.filter(employee=emp)
                .order_by("-period_year", "-period_month")
                .first()
            )
            if latest_snapshot and latest_snapshot.composite_score is not None:
                score = latest_snapshot.composite_score

        if score is not None and score < Decimal("70.00"):
            score_deficit = float(Decimal("70.00") - score)
            anomalies.append({
                "type": ANOMALY_LOW_SCORE,
                "anomaly_type": ANOMALY_LOW_SCORE,
                "type_display": "درجة هابطة",
                "severity": "medium" if score >= Decimal("50.00") else "high",
                "severity_weight": 60 if score >= Decimal("50.00") else 75,
                "sort_metric": score_deficit,
                "employee_id": emp.pk,
                "employee_name": emp.user.username if emp.user else "",
                "tenant_id": None,
                "tenant_name": None,
                "work_order_id": None,
                "work_order_title": None,
                "message": f"درجة الأداء المركبة هبطت إلى {score}% (الحد المستهدف 70%)",
                "created_at": current_time.isoformat(),
            })

    # ترتيب الأسوأ أولاً: severity_weight تنازلياً ثم sort_metric تنازلياً
    anomalies.sort(key=lambda a: (a["severity_weight"], a["sort_metric"]), reverse=True)
    return anomalies


def get_platform_dashboard_summary(*, user, now=None) -> dict:
    """توليد ملخص اللوحة التفاعلية لمركز قيادة العمليات (م٦).

    القواعد:
    - الوحدة الموظف لا الشركة (المبدل موظف/شركة متاح).
    - الترتيب الأسوأ أولاً.
    - شريط التدخل: شذوذ فقط (أربعة أنواع لا أكثر).
    - عزل الشركات: موظف المنصة يرى شركات ارتباطاته النشطة فقط، والمدير يرى الكل.
    - استخراج آخر ظهور من hr.models.UserDevice (طابع وقت، لا مصباح، عتبة 15 دقيقة).
    - لا نقاط لموظفي المنصة.
    """
    from ..permissions import IsPlatformOperationsManager

    current_time = now or timezone.now()
    is_manager = IsPlatformOperationsManager().has_permission(
        type("DummyRequest", (), {"user": user})(), None
    ) if hasattr(user, "is_authenticated") and user.is_authenticated else False

    # نطاق مركز القيادة لا يدخل إلا الشركات المؤهلة، باستعلام SQL واحد.
    eligible_tenant_ids = eligible_service_tenant_ids(current_time)

    # تحديد نطاق الموظفين والشركات
    if is_manager:
        emp_qs = PlatformEmployee.objects.select_related("user").filter(
            status=PlatformEmployee.Status.ACTIVE
        )
        engaged_tenant_ids = eligible_tenant_ids
    else:
        emp_qs = PlatformEmployee.objects.select_related("user").filter(
            user=user,
            status=PlatformEmployee.Status.ACTIVE,
        )
        engaged_tenant_ids = list(
            Engagement.objects.filter(
                employee__user=user,
                status=Engagement.Status.ACTIVE,
                tenant_id__in=eligible_tenant_ids,
            ).values_list("tenant_id", flat=True)
        )

    active_employees = list(emp_qs)

    # **آخرُ ظهورٍ للجميع باستعلامٍ واحد**: `get_employee_last_active` تُصدِر استعلاماً
    # لكلّ موظّف، وهذه شاشةٌ تُفتَح على عشرات البطاقات. والدرسُ مسجَّلٌ في هذا المستودع
    # (٣٥٠١ استعلامٍ صارت ٣): الدمجُ في SQL لا في بايثون.
    last_active_by_user = dict(
        UserDevice.objects.filter(user_id__in=[e.user_id for e in active_employees])
        .values_list("user_id")
        .annotate(latest=Max("last_active_at"))
    )

    # **«في اجتماعٍ الآن» باستعلامٍ واحدٍ أيضاً**، لا مطابقةً في الحلقة: «حضر»
    # لا «مدعوّ» (صفوفُ الحضور تُنشأ سلفاً بحالة «غائب» لكل مدعوّ)، ونافذةُ
    # الاجتماع الحقيقية `start..end` لا نافذةُ السماح بتسجيل الدخول المبكرة،
    # والملغى مستثنًى صراحةً كما يفعل `check_in_to_meeting`.
    employee_ids_in_meeting_now = set(
        PlatformMeetingAttendance.objects.filter(
            employee_id__in=[e.pk for e in active_employees],
            status=PlatformMeetingAttendance.Status.ATTENDED,
            meeting__start__lte=current_time,
            meeting__end__gte=current_time,
        )
        .exclude(meeting__status=PlatformMeeting.Status.CANCELLED)
        .values_list("employee_id", flat=True)
    )

    # **وعدّادُ حضورِ اليوم باستعلامٍ واحدٍ أيضاً** (#212 212-D): المالكُ يطلبه
    # «فوق صورة الموظّف في الطاولة»، والطاولةُ عشراتُ البطاقات — فاستعلامٌ لكلّ
    # بطاقةٍ هو بعينه العيبُ الذي صيّر ٣٥٠١ استعلامٍ ثلاثةً في هذا المستودع.
    presence_seconds_today = dict(
        PlatformPresenceDay.objects.filter(
            employee_id__in=[e.pk for e in active_employees],
            date=timezone.localdate(current_time),
        ).values_list("employee_id", "active_seconds")
    )

    # **ومهامُّ الموظّف المفتوحةُ بتجميعةٍ واحدة** (#212 212-O2): المالكُ يطلب
    # «مهامّ كلّ واحد على طاولته»، والطاولةُ عشراتُ البطاقات. و«مفتوحة» =
    # كلُّ ما لم يكتمل: `RETURNED` عملٌ عاد إلى صاحبه لا عملٌ انتهى، وعدُّها
    # منتهيةً كان يُظهر طاولةً فارغةً وأصحابُها يعملون.
    open_platform_tasks = dict(
        PlatformTaskAssignment.objects
        .filter(employee_id__in=[e.pk for e in active_employees])
        .exclude(status=PlatformTaskAssignment.STATUS_COMPLETED)
        .values("employee_id")
        .annotate(open_count=Count("id"))
        .values_list("employee_id", "open_count")
    )

    # وعتبةُ الحضورِ لكلّ تخصّصٍ مرّةً واحدةً لا لكلّ بطاقة: الرقاقةُ تُلوَّن
    # بالقاعدةِ **النشطة**، وقد صارت قابلةً للضبط من شاشة السياسة — فثلاثةٌ
    # مكتوبةٌ في الواجهة تُلوِّن أخضرَ حضوراً دون المطلوب، أي شاشةٌ تكذب على المدير.
    presence_target_by_specialty: dict[str, float] = {}
    for specialty in {emp.specialty for emp in active_employees}:
        specialty_policy = get_active_performance_evaluation_policy(
            specialty=specialty, at=current_time,
        )
        presence_target_by_specialty[specialty] = float(
            specialty_policy.presence_min_hours_per_day if specialty_policy is not None
            else get_default_pilot_policy_dict()["presence_min_hours_per_day"]
        )

    # 1. بطاقات الموظفين
    employee_cards = []
    for emp in active_employees:
        wo_qs = WorkOrder.objects.filter(
            assignee=emp,
            status__in=[
                WorkOrder.Status.RECEIVED,
                WorkOrder.Status.SCREENING,
                WorkOrder.Status.DATA_ENTRY,
                WorkOrder.Status.REVIEW,
                WorkOrder.Status.APPROVAL,
                WorkOrder.Status.WAITING_CUSTOMER,
            ],
        )
        wo_qs = wo_qs.filter(tenant_id__in=engaged_tenant_ids)

        active_count = wo_qs.count()
        overdue_count = wo_qs.filter(
            deadline_at__isnull=False,
            deadline_at__lt=current_time,
        ).exclude(status__in=[WorkOrder.Status.CLOSED, WorkOrder.Status.CANCELLED, WorkOrder.Status.APPROVAL]).count()

        perf = calculate_employee_performance(employee=emp)
        last_active = last_active_by_user.get(emp.user_id)
        active_recently = is_recently_active(last_active, now=current_time, threshold_minutes=15)

        emp_anomalies = detect_platform_anomalies(
            employee=emp,
            tenant_ids=engaged_tenant_ids,
            now=current_time,
            last_active_by_user=last_active_by_user,
        )

        engagements = Engagement.objects.filter(
            employee=emp,
            status=Engagement.Status.ACTIVE,
        ).select_related("tenant")
        engagements = engagements.filter(tenant_id__in=engaged_tenant_ids)

        companies_list = [
            {"id": eng.tenant_id, "name": eng.tenant.CompanyName}
            for eng in engagements
        ]

        score_val = perf.get("composite_score")
        # **«بيانات غير كافية» ليست مئةً**: كان الغيابُ يُترجَم `100.0` في مفتاح
        # الترتيب، فيبدو موظّفٌ لا بياناتِ له **كاملَ الدرجة** ويُدفَع إلى ذيل
        # «الأسوأ أوّلاً» حيث لا يراه أحد — وهو عكسُ ما تقوله المواصفة: العيّنةُ
        # الناقصةُ **تُخرجه من الترتيب** لا تضعه على قمّته. فيُفصَل المرتَّبون عن
        # غيرِ المرتَّبين بدل تلفيقِ رقمٍ لهم.
        has_score = score_val is not None
        numeric_score = float(score_val) if has_score else 0.0

        employee_cards.append({
            "id": emp.pk,
            "user_id": emp.user_id,
            "name": emp.user.get_full_name() or emp.user.username,
            "username": emp.user.username,
            "email": emp.user.email,
            "specialty": emp.specialty,
            # الصورةُ والمسمّى هنا لا في نقطةِ الموظّف وحدَها: الغرفةُ والبطاقةُ
            # تُرسمان من هذه الحمولة، فحقلٌ غائبٌ عنها يعني وجهاً بأحرفٍ أولى
            # وصورةً محفوظةً لا يراها أحد.
            "photo_url": emp.photo_url,
            "job_title": emp.job_title,
            "capacity_target": float(emp.capacity_target),
            "status": emp.status,
            "active_work_orders_count": active_count,
            "overdue_work_orders_count": overdue_count,
            "last_active_at": last_active.isoformat() if last_active else None,
            "is_recently_active": active_recently,
            "is_active_now": active_recently,
            "is_in_meeting": emp.pk in employee_ids_in_meeting_now,
            # الثوانيُ للعدّاد الحيّ والساعاتُ للعرض — تُحسَب هنا مرّةً واحدةً كي
            # لا تُقسَم على 3600 في كلّ مكوّنٍ يعرضها فتتباعد التقريبات.
            "presence_seconds_today": presence_seconds_today.get(emp.pk, 0),
            "presence_hours_today": round(presence_seconds_today.get(emp.pk, 0) / 3600, 2),
            "presence_target_hours": presence_target_by_specialty.get(emp.specialty),
            # مهامُّ المنصّة غيرُ أوامر العمل: `active_work_orders_count` أعلاه
            # يعدّ `WorkOrder`، وهذا يعدّ `PlatformTaskAssignment`. خلطُهما كان
            # يُري المديرَ رقماً واحداً عن نظامين لا يلتقيان.
            "open_platform_tasks_count": open_platform_tasks.get(emp.pk, 0),
            "performance": {
                "status": perf.get("status"),
                "status_message": perf.get("status_message"),
                "composite_score": float(score_val) if score_val is not None else None,
                "sample_size": perf.get("sample_size", 0),
                "min_sample_size": perf.get("min_sample_size", 5),
                "rework_rate": float(perf.get("rework_rate", 0)),
                "processed_sales_value": float(perf.get("processed_sales_value", 0)),
            },
            "anomalies_count": len(emp_anomalies),
            "anomalies": emp_anomalies,
            "engaged_tenants_count": len(companies_list),
            "companies": companies_list,
            "is_ranked": has_score,
            "_sort_key": (
                -len(emp_anomalies),
                -overdue_count,
                # المرتَّبون أوّلاً (الأسوأُ درجةً قبل الأفضل)، ثمّ غيرُ المرتَّبين
                # مجموعين في ذيلٍ واحدٍ بلا رقمٍ ملفَّق.
                0 if has_score else 1,
                numeric_score,
            ),
        })

    # ترتيب الموظفين: الأسوأ أولاً
    employee_cards.sort(key=lambda c: c["_sort_key"])
    for c in employee_cards:
        c.pop("_sort_key", None)

    # 2. بطاقات الشركات (لمبدل العرض)
    tenant_qs = Tenant.objects.filter(pk__in=engaged_tenant_ids)

    company_cards = []
    subscriptions = {
        sub.tenant_id: sub
        for sub in ServiceSubscription.objects.filter(tenant__in=tenant_qs)
    }
    active_engagements = {
        eng.tenant_id: eng
        for eng in Engagement.objects.filter(
            tenant__in=tenant_qs,
            status=Engagement.Status.ACTIVE,
        ).select_related("employee__user")
    }

    for t in tenant_qs:
        t_active_wo = WorkOrder.objects.filter(
            tenant=t,
            status__in=[
                WorkOrder.Status.RECEIVED,
                WorkOrder.Status.SCREENING,
                WorkOrder.Status.DATA_ENTRY,
                WorkOrder.Status.REVIEW,
                WorkOrder.Status.APPROVAL,
                WorkOrder.Status.WAITING_CUSTOMER,
            ],
        )
        t_active_count = t_active_wo.count()
        t_overdue_count = t_active_wo.filter(
            deadline_at__isnull=False,
            deadline_at__lt=current_time,
        ).exclude(status__in=[WorkOrder.Status.CLOSED, WorkOrder.Status.CANCELLED, WorkOrder.Status.APPROVAL]).count()

        sub = subscriptions.get(t.pk)
        eng = active_engagements.get(t.pk)

        assigned_emp = None
        if eng and eng.employee and eng.employee.user:
            assigned_emp = {
                "id": eng.employee_id,
                "name": eng.employee.user.get_full_name() or eng.employee.user.username,
                "specialty": eng.employee.specialty,
            }

        company_cards.append({
            "id": t.pk,
            "name": t.CompanyName,
            "subscription_status": sub.status if sub else "unknown",
            "subscription_plan": sub.plan if sub else "",
            "active_work_orders_count": t_active_count,
            "overdue_work_orders_count": t_overdue_count,
            "assigned_employee": assigned_emp,
            "_sort_key": (-t_overdue_count, -t_active_count),
        })

    company_cards.sort(key=lambda c: c["_sort_key"])
    for c in company_cards:
        c.pop("_sort_key", None)

    # 3. شريط التدخل: جميع الشذوذ
    all_anomalies = detect_platform_anomalies(
        tenant_ids=engaged_tenant_ids,
        now=current_time,
        last_active_by_user=last_active_by_user,
    )

    return {
        "view_unit": "employee",
        "employees": employee_cards,
        "companies": company_cards,
        "anomalies": all_anomalies,
        "total_anomalies_count": len(all_anomalies),
        "generated_at": current_time.isoformat(),
    }
