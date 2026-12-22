"""طاقة الموظف والمستهدفات (210-B): حِمل الشركات والحدود والمقترحات والمستهدف الشهري."""
import calendar
import datetime
from decimal import Decimal, ROUND_HALF_UP

from django.utils import timezone

from core.date_ranges import filter_local_date_range
from tenants.models import Tenant

from ..models import (
    CompanyHealthCheck,
    Engagement,
    PlatformEmployee,
    WorkOrder,
    WorkOrderDocumentLink,
)
from .service_units import get_active_service_unit_catalog

#: وحدات حِمل الشركة حسب تعقيد أحدث فحصٍ تأسيسي معتمد لها — ثابتٌ واحد موثَّق (§٦).
#: شركة onboarding أو بلا فحصٍ تأسيسي بعد تُحتسب بوسط `medium` حتى يُعتمد فحصها.
CAPACITY_LOAD_UNITS: dict[str, int] = {
    CompanyHealthCheck.Complexity.LOW: 1,
    CompanyHealthCheck.Complexity.MEDIUM: 2,
    CompanyHealthCheck.Complexity.HIGH: 3,
}
DEFAULT_CAPACITY_LOAD_UNITS = CAPACITY_LOAD_UNITS[CompanyHealthCheck.Complexity.MEDIUM]


def _tenant_load_units_map(tenant_ids) -> dict[int, int]:
    """وحدات حِمل عدّة شركات باستعلامٍ واحد — الصيغةُ الجمعيّة لـ`_tenant_load_units` (§٦).

    شاشةُ الإسناد تقيس كلّ موظفٍ على كلّ شركات ارتباطاته النشطة، فحسابُ الوحدات
    شركةً شركةً يعني استعلاماً لكلّ ارتباطٍ لكلّ موظف. هنا استعلامٌ واحدٌ للجميع.
    """
    ids = {getattr(tenant_id, "pk", tenant_id) for tenant_id in tenant_ids}
    if not ids:
        return {}
    complexity_by_tenant: dict[int, str] = {}
    rows = (
        CompanyHealthCheck.objects.filter(
            tenant_id__in=ids,
            kind=CompanyHealthCheck.Kind.BASELINE,
            status=CompanyHealthCheck.Status.APPROVED,
        )
        .order_by("tenant_id", "-approved_at")
        .values_list("tenant_id", "complexity")
    )
    for tenant_id, complexity in rows:
        # الترتيبُ يضع أحدثَ معتمدٍ أولاً، فأوّلُ صفٍّ لكلّ شركة هو أساسُها الحالي.
        complexity_by_tenant.setdefault(tenant_id, complexity)
    return {
        tenant_id: CAPACITY_LOAD_UNITS.get(
            complexity_by_tenant.get(tenant_id) or "", DEFAULT_CAPACITY_LOAD_UNITS,
        )
        for tenant_id in ids
    }


def _tenant_load_units(tenant) -> int:
    """وحدات حِمل شركة من تعقيد أحدث فحصٍ تأسيسي معتمد لها — وسطٌ إن لم يوجد بعد (§٦)."""
    tenant_id = getattr(tenant, "pk", tenant)
    return _tenant_load_units_map([tenant_id])[tenant_id]


def _would_exceed_capacity(capacity_target, projected_load) -> bool:
    """هل يتجاوز الحِملُ المتوقَّع طاقةَ الموظف المستهدفة؟

    `capacity_target` صفراً يعني «لم تُضبط بعد» لا «طاقته صفر» — وهو **افتراضُ
    النموذج**، ومعناه نفسُه في مقام «الإنتاجية المنجزة» (#207) وفي كشف الحمل
    الزائد بشريط التدخّل. وتُضبط منذ 210-ز عبر
    `set_employee_targets` (`PATCH /employees/{id}/targets/`) لا من الـshell وحدَه؛
    أمّا مقامُ محور الإنجاز فله حقلُه `monthly_units_target` على سُلَّمٍ آخر.
    بغير هذا يُرفض كلُّ إسنادٍ لكلّ موظفٍ حقيقيٍّ برمز `capacity_exceeded` ويُطلب
    سببُ تجاوزٍ في كلّ مرة — والاختبارات وحدها تنجو لأنها تضبط الطاقة صراحةً.
    """
    target = Decimal(capacity_target or 0)
    if target <= 0:
        return False
    return Decimal(projected_load) > target


def employee_capacity_snapshot(employee, *, load_units_by_tenant: dict[int, int] | None = None) -> dict:
    """حِمل موظف المنصة الحالي وباقي طاقته — مجموع وحدات حِمل شركات ارتباطاته النشطة.

    `load_units_by_tenant` خريطةٌ محسوبةٌ مسبقاً تمرّرها القوائم كي لا يتكرّر استعلامُ
    وحدات الحِمل لكلّ موظف.
    """
    employee_id = getattr(employee, "pk", employee)
    active_tenant_ids = list(
        Engagement.objects.filter(employee_id=employee_id, status=Engagement.Status.ACTIVE)
        .values_list("tenant_id", flat=True)
    )
    load_units = (
        load_units_by_tenant if load_units_by_tenant is not None else _tenant_load_units_map(active_tenant_ids)
    )
    load = sum(load_units.get(tenant_id, DEFAULT_CAPACITY_LOAD_UNITS) for tenant_id in active_tenant_ids)
    capacity_target = (
        PlatformEmployee.objects.filter(pk=employee_id).values_list("capacity_target", flat=True).first()
        or Decimal("0.00")
    )
    return {
        "load": load,
        "capacity_target": capacity_target,
        "remaining": Decimal(capacity_target) - Decimal(load),
        "active_engagements_count": len(active_tenant_ids),
    }


#: كم شهراً مكتملاً يُقرأ لاشتقاق مقاديرِ مقام الإنجاز الثلاثة.
MONTHLY_UNITS_TARGET_LOOKBACK_MONTHS = 3


def assigned_eligible_units_by_employee(
    employee_ids, employee_tenant_pairs, *, date_from, date_to,
) -> tuple[dict[int, Decimal], dict[int, int]]:
    """وحداتُ العمل **المُسنَد** لكلّ موظّفٍ في مدىً — مقامُ محور الإنجاز عينُه.

    مصدرُ حقيقةٍ واحدٌ يستدعيه المحورُ نفسُه واقتراحُ المستهدَف معاً: اقتراحٌ
    يُشتقّ من البسط (الوحداتِ المعتمدة) بدل المقام يقع دائماً **دونه**، فيَربِط
    عبر `min()` ويرفع كلَّ درجةٍ بلا عملٍ إضافيٍّ واحد.

    والرابطُ بلا نظيرٍ في الكتالوج **يُعدّ ولا يُطرح صامتاً**: طرحُه يصغّر المقامَ
    فيرفع الدرجة، فيُعرض العددُ مع النتيجة ليُقرأ النقصُ بدل أن يُجمَّل.
    """
    ids = list(employee_ids)
    units: dict[int, Decimal] = {employee_id: Decimal("0.00") for employee_id in ids}
    uncatalogued: dict[int, int] = {employee_id: 0 for employee_id in ids}
    pairs = set(employee_tenant_pairs)
    if not ids or not pairs:
        return units, uncatalogued

    assigned_qs = WorkOrder.objects.filter(
        assignee_id__in=ids, tenant_id__in={tenant_id for _, tenant_id in pairs},
    ).exclude(status=WorkOrder.Status.WAITING_CUSTOMER)
    assigned_qs = filter_local_date_range(assigned_qs, "received_at", date_from=date_from, date_to=date_to)
    # الشركةُ تُقابَل بصاحبها: مجموعةُ الشركات اتّحادُ الجميع، فبلا هذا الشرط يُنسب
    # عملُ شركةٍ إلى موظّفٍ لا ارتباطَ `standard` له بها.
    owner_by_work_order = {
        pk: assignee_id
        for pk, assignee_id, tenant_id in assigned_qs.values_list("pk", "assignee_id", "tenant_id")
        if (assignee_id, tenant_id) in pairs
    }
    if not owner_by_work_order:
        return units, uncatalogued

    catalog = get_active_service_unit_catalog()
    entries_by_type = (
        {entry.document_type: entry for entry in catalog.entries.all()} if catalog is not None else {}
    )
    for link in WorkOrderDocumentLink.objects.filter(work_order_id__in=owner_by_work_order).only(
        "work_order_id", "document_type", "line_count", "complexity",
    ):
        owner = owner_by_work_order[link.work_order_id]
        entry = entries_by_type.get(link.document_type)
        if entry is None:
            uncatalogued[owner] += 1
            continue
        units[owner] += entry.units_for(link.line_count, link.complexity)
    return units, uncatalogued


def _monthly_units_samples(employee_ids, months) -> dict[int, list[Decimal]]:
    """وحداتُ العمل **المُسنَد** لكلّ موظّفٍ في كلّ شهرٍ من قائمةٍ.

    المستهدَفُ سقفٌ على **المقام**، فعيّنتُه من جنس المقام: وحداتِ المُسنَد لا
    وحداتِ المعتمَد. والمعتمَدُ بسطٌ يقع دائماً دون المقام، فاقتراحٌ مبنيٌّ عليه
    يَربِط عبر `min()` في كلّ شهرٍ ويرفع كلَّ درجةٍ بلا عملٍ إضافيٍّ واحد.

    والشركاتُ محصورةٌ بارتباطات `standard` لكلّ موظّفٍ على حدةٍ كما في المحور (§٥
    تستبعد `onboarding`). والاستعلامُ مجمَّعٌ للجميع لأنّ بديلَ الزملاء يمرّ على
    كلّ موظّفٍ نشطٍ في كلّ نداء `GET`، فحلقةٌ لكلّ موظّفٍ تضرب الاستعلاماتِ في عددهم.
    """
    ids = list(employee_ids)
    samples: dict[int, list[Decimal]] = {employee_id: [] for employee_id in ids}
    if not ids:
        return samples
    pairs = set(
        Engagement.objects.filter(
            employee_id__in=ids, kind=Engagement.Kind.STANDARD,
        ).values_list("employee_id", "tenant_id")
    )
    if not pairs:
        return samples

    for year, month in months:
        totals, _ = assigned_eligible_units_by_employee(
            ids, pairs,
            date_from=datetime.date(year, month, 1),
            date_to=datetime.date(year, month, calendar.monthrange(year, month)[1]),
        )
        for employee_id, total in totals.items():
            if total > Decimal("0.00"):
                samples[employee_id].append(total)
    return samples


def _complete_months_before(year: int, month: int, count: int) -> list[tuple[int, int]]:
    """الأشهرُ المكتملةُ السابقةُ لشهرٍ — الشهرُ الجاري ناقصٌ فلا يُقاس عليه."""
    months: list[tuple[int, int]] = []
    y, m = year, month
    for _ in range(count):
        m -= 1
        if m == 0:
            y, m = y - 1, 12
        months.append((y, m))
    return months


def suggest_monthly_units_targets(employee, *, at=None) -> dict:
    """ثلاثةُ مقاديرَ لمقام الإنجاز، **مشتقّةٌ من إنتاجٍ وقع فعلاً** لا من ثوابتَ مخترَعة.

    مقامُ درجةٍ رقمٌ يقرّر راتباً وترتيباً، ورقمٌ مخترَعٌ فيه يصنع درجةً مخترَعة.
    فالمقاديرُ تُقرأ من أشهر الموظّف المكتملة **بوحدات العمل المُسنَد** (جنسِ المقام
    نفسِه لا جنسِ البسط): الأدنى أضعفُ شهرٍ، والمتوسّط وسيطُها، والأعلى أقواها.
    فـ«الأعلى» يعني «كشهرِك الأقوى» — أشدُّها لا أيسرُها — لا رقماً من الهواء.

    وحين لا تاريخَ للموظّف بعد — أوّلُ شهرٍ له — تُشتقّ من توزيع زملائه للأشهر
    نفسِها (`basis="peers"`). وإن كانت المنصّةُ كلُّها بلا تاريخ، تعود
    `targets=None` بـ`basis="no_history"`: **لا تُخترع أرقام** — يكتب المديرُ رقمَه
    بيده أو يترك الحقلَ صفراً فيكون المقامُ وحداتِ المُسنَد كلَّها.
    """
    moment = at or timezone.localtime()
    months = _complete_months_before(moment.year, moment.month, MONTHLY_UNITS_TARGET_LOOKBACK_MONTHS)
    employee_id = getattr(employee, "pk", employee)

    samples = _monthly_units_samples([employee_id], months)[employee_id]
    basis = "self"
    if not samples:
        basis = "peers"
        peer_ids = list(
            PlatformEmployee.objects.filter(status=PlatformEmployee.Status.ACTIVE)
            .exclude(pk=employee_id).values_list("pk", flat=True)
        )
        for peer_samples in _monthly_units_samples(peer_ids, months).values():
            samples.extend(peer_samples)
    if not samples:
        return {
            "basis": "no_history",
            "months": [{"year": year, "month": month} for (year, month) in months],
            "targets": None,
        }

    ordered = sorted(samples)
    middle = ordered[len(ordered) // 2] if len(ordered) % 2 else (
        (ordered[len(ordered) // 2 - 1] + ordered[len(ordered) // 2]) / Decimal("2")
    )

    def quantize(value):
        return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    return {
        "basis": basis,
        "months": [{"year": year, "month": month} for (year, month) in months],
        "targets": {
            "low": float(quantize(ordered[0])),
            "medium": float(quantize(middle)),
            "high": float(quantize(ordered[-1])),
        },
        "sample_count": len(ordered),
    }


def list_assignment_candidates(*, tenant) -> list[dict]:
    """موظفو المنصة النشطون مع حِملهم الحالي وأثر إسناد هذه الشركة عليهم — لشاشة الإسناد.

    عددُ الاستعلامات ثابتٌ (موظفون، ارتباطاتهم، وحدات حِمل شركاتهم) مهما كثر الطرفان.
    """
    tenant_obj = tenant if isinstance(tenant, Tenant) else Tenant.objects.get(pk=tenant)
    employees = list(
        PlatformEmployee.objects.filter(status=PlatformEmployee.Status.ACTIVE).select_related("user")
    )
    engagement_rows = list(
        Engagement.objects.filter(
            employee_id__in=[employee.pk for employee in employees],
            status=Engagement.Status.ACTIVE,
        ).values_list("employee_id", "tenant_id")
    )
    load_units = _tenant_load_units_map({tenant_id for _, tenant_id in engagement_rows} | {tenant_obj.pk})
    tenant_load = load_units[tenant_obj.pk]

    tenants_by_employee: dict[int, list[int]] = {}
    for employee_id, tenant_id in engagement_rows:
        tenants_by_employee.setdefault(employee_id, []).append(tenant_id)

    candidates = []
    for employee in employees:
        served_tenant_ids = tenants_by_employee.get(employee.pk, [])
        load = sum(
            load_units.get(tenant_id, DEFAULT_CAPACITY_LOAD_UNITS) for tenant_id in served_tenant_ids
        )
        capacity_target = employee.capacity_target or Decimal("0.00")
        projected_load = load + tenant_load
        candidates.append({
            "employee": employee,
            "load": load,
            "capacity_target": capacity_target,
            "remaining": Decimal(capacity_target) - Decimal(load),
            "active_engagements_count": len(served_tenant_ids),
            "projected_load_if_assigned": projected_load,
            "would_exceed_capacity": _would_exceed_capacity(capacity_target, projected_load),
        })
    return candidates
