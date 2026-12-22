"""فحص صحة الدفاتر (210-B): الكتالوج والمسودّات والتحديث والاعتماد والمقارنة بالأساس."""
from decimal import Decimal

from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone

from core.terminology import term
from tenants.models import Tenant

from ..models import (
    CompanyHealthCheck,
    CompanyHealthCheckItem,
    PlatformOperationEvent,
    WorkOrder,
)
from .foundation import PlatformOpsError
from .eligibility import eligible_service_tenant_ids
from .activity import _log_operation_event
from .work_orders import create_work_order

# ==============================================================================
# التذكرة 210-B: فحص صحة الدفاتر والتشغيل، والإسناد والطاقة، واكتساب العميل
# ==============================================================================


class HealthCheckError(PlatformOpsError):
    """خطأ في عمليات فحص صحة الشركة."""


class HealthCheckConflict(HealthCheckError):
    def __init__(self, code: str, detail: str):
        super().__init__(code, detail, status_code=409)


#: كتالوج بنود فحص صحة الشركة — ثابتٌ في الكود لا إدخالاً حرّاً (§٦، §١١).
#: `auto=True` تعني أن `_compute_auto_health_evidence` تملأ دليله عند الإنشاء/التحديث،
#: وغير الآلي يبدأ `FOLLOW_UP` بلا دليل حتى يُدخله السوبر أدمن يدوياً.
HEALTH_CHECK_ITEM_CATALOG: dict[str, dict] = {
    "opening_balance_completeness": {"label": "اكتمال القيد الافتتاحي", "mandatory": True, "auto": False},
    "unposted_sales_documents": {"label": "مستندات مبيعات غير مرحَّلة", "mandatory": True, "auto": True},
    "bank_reconciliation": {"label": "مطابقة الحسابات البنكية", "mandatory": True, "auto": False},
    "receivables_aging": {"label": "تقادم ذمم العملاء", "mandatory": False, "auto": True},
    "fiscal_periods": {"label": "ضبط الفترات المالية", "mandatory": True, "auto": False},
    "inventory_provisional_layers": {"label": "طبقات تكلفة مخزون مؤقتة", "mandatory": False, "auto": True},
    "review_errors": {"label": "أخطاء مراجعة سابقة", "mandatory": False, "auto": False},
}


def _compute_auto_health_evidence(tenant_obj: Tenant) -> dict[str, dict]:
    """يحسب أدلة البنود الآلية فقط — قراءةٌ صرفة بلا أي كتابة.

    كل بندٍ لا يمكن قياسُه بأمانٍ هنا (افتتاحية قد تُنشئ صفاً بصمت، مطابقة بنكية،
    فترات مالية، أخطاء مراجعة تلزمها بيانات بوابة المحاسب) يبقى **يدوياً** عمداً —
    القرار المسجَّل في تقرير التسليم لا تخميناً.
    """
    from sales.models import SalesInvoice

    evidence: dict[str, dict] = {}

    unposted_count = (
        SalesInvoice.objects.filter(tenant=tenant_obj)
        .exclude(status=SalesInvoice.STATUS_POSTED)
        .count()
    )
    evidence["unposted_sales_documents"] = {
        "evidence_value": Decimal(unposted_count),
        "evidence_note": f"{unposted_count} {term(tenant_obj, 'doc.sales_invoice')} غير مرحَّلة",
        "status": (
            CompanyHealthCheckItem.ItemStatus.HEALTHY if unposted_count == 0
            else CompanyHealthCheckItem.ItemStatus.RISK if unposted_count > 10
            else CompanyHealthCheckItem.ItemStatus.FOLLOW_UP
        ),
    }

    today = timezone.localdate()
    overdue_count = (
        SalesInvoice.objects.filter(tenant=tenant_obj, status=SalesInvoice.STATUS_POSTED)
        .filter(Q(due_date__lt=today) | Q(due_date__isnull=True, invoice_date__lt=today))
        .exclude(amount_paid__gte=models.F("grand_total"))
        .count()
    )
    evidence["receivables_aging"] = {
        "evidence_value": Decimal(overdue_count),
        "evidence_note": f"{overdue_count} فاتورة متأخرة السداد",
        "status": (
            CompanyHealthCheckItem.ItemStatus.HEALTHY if overdue_count == 0
            else CompanyHealthCheckItem.ItemStatus.RISK if overdue_count > 5
            else CompanyHealthCheckItem.ItemStatus.FOLLOW_UP
        ),
    }

    from inventory.fifo import pending_provisional_layers

    layers_count = len(pending_provisional_layers(tenant_id=tenant_obj.pk))
    evidence["inventory_provisional_layers"] = {
        "evidence_value": Decimal(layers_count),
        "evidence_note": f"{layers_count} طبقة تكلفة مؤقتة معلَّقة",
        "status": (
            CompanyHealthCheckItem.ItemStatus.HEALTHY if layers_count == 0
            else CompanyHealthCheckItem.ItemStatus.RISK if layers_count > 20
            else CompanyHealthCheckItem.ItemStatus.FOLLOW_UP
        ),
    }
    return evidence


@transaction.atomic
def create_health_check_draft(
    *,
    tenant,
    kind: str = CompanyHealthCheck.Kind.BASELINE,
    period=None,
    notes: str = "",
    actor=None,
) -> CompanyHealthCheck:
    """ينشئ فحص صحة مسودة لشركةٍ مؤهَّلة للخدمة وحدها — يملأ البنود الآلية فوراً.

    فحصٌ جديدٌ صفٌّ جديدٌ دوماً (لا تعديل على صفّ سابق) — التاريخ يبقى كاملاً.
    """
    tenant_obj = tenant if isinstance(tenant, Tenant) else Tenant.objects.filter(pk=tenant).first()
    if tenant_obj is None:
        raise HealthCheckError("tenant_not_found", "الشركة غير موجودة.")
    if tenant_obj.pk not in set(eligible_service_tenant_ids()):
        raise HealthCheckError(
            "subscription_not_eligible", "خدمة المتابعة والإدخال غير مؤهَّلة لهذه الشركة.",
        )
    if kind not in CompanyHealthCheck.Kind.values:
        raise HealthCheckError("invalid_kind", f"نوع الفحص غير صالح: {kind}")

    check_period = period or timezone.localdate()
    if kind == CompanyHealthCheck.Kind.MONTHLY:
        check_period = check_period.replace(day=1)

    check = CompanyHealthCheck.objects.create(
        tenant=tenant_obj,
        kind=kind,
        status=CompanyHealthCheck.Status.DRAFT,
        period=check_period,
        notes=str(notes or ""),
        created_by=actor if getattr(actor, "pk", None) else None,
    )
    auto_evidence = _compute_auto_health_evidence(tenant_obj)
    for code, meta in HEALTH_CHECK_ITEM_CATALOG.items():
        signal = auto_evidence.get(code) if meta["auto"] else None
        CompanyHealthCheckItem.objects.create(
            health_check=check,
            code=code,
            status=signal["status"] if signal else CompanyHealthCheckItem.ItemStatus.FOLLOW_UP,
            evidence_value=signal["evidence_value"] if signal else None,
            evidence_note=signal["evidence_note"] if signal else "",
            source=CompanyHealthCheckItem.Source.AUTO if meta["auto"] else CompanyHealthCheckItem.Source.MANUAL,
            mandatory=meta["mandatory"],
        )
    return check


ALLOWED_HEALTH_CHECK_UPDATE_FIELDS = frozenset({"complexity", "notes", "period"})


@transaction.atomic
def update_health_check(*, check, **changes) -> CompanyHealthCheck:
    """يعدّل حقول الفحص نفسه (التعقيد والملاحظات) على مسودة — التعقيد إلزامي قبل الاعتماد."""
    unknown = set(changes) - ALLOWED_HEALTH_CHECK_UPDATE_FIELDS
    if unknown:
        raise HealthCheckError("unsupported_field", f"حقل غير مسموح بتعديله: {', '.join(sorted(unknown))}")
    if changes.get("complexity") and changes["complexity"] not in CompanyHealthCheck.Complexity.values:
        raise HealthCheckError("invalid_complexity", f"تعقيد غير صالح: {changes['complexity']}")

    check_pk = getattr(check, "pk", check)
    locked_check = CompanyHealthCheck.objects.select_for_update().get(pk=check_pk)
    if locked_check.status != CompanyHealthCheck.Status.DRAFT:
        raise HealthCheckConflict("health_check_immutable", "لا يمكن تعديل فحصٍ معتمد.")
    for field, value in changes.items():
        setattr(locked_check, field, value)
    locked_check.save(update_fields=[*changes.keys(), "updated_at"])
    return locked_check


@transaction.atomic
def refresh_health_check_auto_items(*, check) -> CompanyHealthCheck:
    """يعيد حساب البنود الآلية فقط على مسودة — لا يمسّ البنود اليدوية ولا يعمل على فحصٍ معتمد."""
    check_pk = getattr(check, "pk", check)
    locked_check = CompanyHealthCheck.objects.select_for_update().get(pk=check_pk)
    if locked_check.status != CompanyHealthCheck.Status.DRAFT:
        raise HealthCheckConflict("health_check_immutable", "لا يمكن تحديث بنود فحصٍ معتمد.")
    tenant_obj = Tenant.objects.get(pk=locked_check.tenant_id)
    auto_evidence = _compute_auto_health_evidence(tenant_obj)
    now = timezone.now()
    for code, signal in auto_evidence.items():
        CompanyHealthCheckItem.objects.filter(health_check=locked_check, code=code).update(
            status=signal["status"],
            evidence_value=signal["evidence_value"],
            evidence_note=signal["evidence_note"],
            updated_at=now,
        )
    return locked_check


ALLOWED_HEALTH_ITEM_UPDATE_FIELDS = frozenset({
    "status", "evidence_value", "evidence_note", "action", "owner", "due_date",
})


@transaction.atomic
def update_health_check_item(*, item, **changes) -> CompanyHealthCheckItem:
    """يعدّل بنداً واحداً على مسودة — الفحص المعتمد غير قابل للتعديل."""
    unknown = set(changes) - ALLOWED_HEALTH_ITEM_UPDATE_FIELDS
    if unknown:
        raise HealthCheckError("unsupported_field", f"حقل غير مسموح بتعديله: {', '.join(sorted(unknown))}")
    if "status" in changes and changes["status"] not in CompanyHealthCheckItem.ItemStatus.values:
        raise HealthCheckError("invalid_item_status", f"حالة بند غير صالحة: {changes['status']}")

    item_pk = getattr(item, "pk", item)
    locked_item = CompanyHealthCheckItem.objects.select_for_update().get(pk=item_pk)
    check_status = (
        CompanyHealthCheck.objects.filter(pk=locked_item.health_check_id).values_list("status", flat=True).first()
    )
    if check_status != CompanyHealthCheck.Status.DRAFT:
        raise HealthCheckConflict("health_check_immutable", "لا يمكن تعديل بندٍ في فحصٍ معتمد.")

    for field, value in changes.items():
        setattr(locked_item, field, value)
    locked_item.save(update_fields=[*changes.keys(), "updated_at"])
    return locked_item


def latest_approved_baseline(tenant) -> CompanyHealthCheck | None:
    """أحدث فحصٍ تأسيسيٍّ معتمد لشركة — «الأساس الحالي» في كل مكانٍ يُستعمل فيه."""
    tenant_id = getattr(tenant, "pk", tenant)
    return (
        CompanyHealthCheck.objects.filter(
            tenant_id=tenant_id,
            kind=CompanyHealthCheck.Kind.BASELINE,
            status=CompanyHealthCheck.Status.APPROVED,
        )
        .order_by("-approved_at")
        .first()
    )


@transaction.atomic
def approve_health_check(*, check, actor=None, correlation_id: str = "") -> CompanyHealthCheck:
    """يعتمد فحصاً — ذرّيّ ومقفول، ويرفض بوضوح نقص الدليل أو التعقيد قبل الاعتماد."""
    check_pk = getattr(check, "pk", check)
    locked_check = CompanyHealthCheck.objects.select_for_update().get(pk=check_pk)
    if locked_check.status == CompanyHealthCheck.Status.APPROVED:
        raise HealthCheckConflict("already_approved", "الفحص معتمد بالفعل.")
    if not locked_check.complexity:
        raise HealthCheckError("complexity_required", "قدّر تعقيد الشركة قبل اعتماد الفحص.")

    missing = list(
        locked_check.items.filter(mandatory=True, evidence_value__isnull=True)
        .filter(Q(evidence_note__isnull=True) | Q(evidence_note=""))
        .values_list("code", flat=True)
    )
    if missing:
        raise HealthCheckError(
            "evidence_missing", f"بنود إلزامية بلا دليل رقمي أو ملاحظة: {', '.join(missing)}",
        )

    locked_check.status = CompanyHealthCheck.Status.APPROVED
    locked_check.approved_by = actor if getattr(actor, "pk", None) else None
    locked_check.approved_at = timezone.now()
    locked_check.save(update_fields=["status", "approved_by", "approved_at", "updated_at"])
    _log_operation_event(
        locked_check.tenant_id,
        domain=PlatformOperationEvent.Domain.HEALTH_CHECK,
        action=PlatformOperationEvent.Action.HEALTH_CHECK_APPROVED,
        subject_id=locked_check.pk,
        actor=actor,
        correlation_id=correlation_id,
        details={"kind": locked_check.kind, "complexity": locked_check.complexity},
    )
    return locked_check


#: رمزُ البند ← نوعُ أمر العمل الأنسب لمعالجته — تقريبٌ معقول لا حسمٌ نهائي (خارج 210-B تدقيقه).
_HEALTH_ITEM_WORK_ORDER_KIND = {
    "opening_balance_completeness": WorkOrder.Kind.DATA_ENTRY,
    "unposted_sales_documents": WorkOrder.Kind.DATA_ENTRY,
    "bank_reconciliation": WorkOrder.Kind.REVIEW,
    "receivables_aging": WorkOrder.Kind.REVIEW,
    "fiscal_periods": WorkOrder.Kind.ADMIN_DIRECTIVE,
    "inventory_provisional_layers": WorkOrder.Kind.REVIEW,
    "review_errors": WorkOrder.Kind.REVIEW,
}


@transaction.atomic
def convert_health_check_item_to_work_order(*, item, actor=None, correlation_id: str = "") -> WorkOrder:
    """يحوّل بند FOLLOW_UP/RISK إلى أمر عمل ويربطه — تكرار الاستدعاء idempotent يعيد نفس الأمر."""
    item_pk = getattr(item, "pk", item)
    locked_item = CompanyHealthCheckItem.objects.select_for_update().get(pk=item_pk)
    if locked_item.work_order_id:
        return locked_item.work_order
    if locked_item.status not in (CompanyHealthCheckItem.ItemStatus.FOLLOW_UP, CompanyHealthCheckItem.ItemStatus.RISK):
        raise HealthCheckError("item_not_convertible", "لا يجوز تحويل بندٍ سليم أو غير منطبق إلى أمر عمل.")

    check = CompanyHealthCheck.objects.select_related("tenant").get(pk=locked_item.health_check_id)
    label = HEALTH_CHECK_ITEM_CATALOG.get(locked_item.code, {}).get("label", locked_item.code)
    work_order = create_work_order(
        tenant=check.tenant,
        title=f"معالجة بند صحة: {label}",
        kind=_HEALTH_ITEM_WORK_ORDER_KIND.get(locked_item.code, WorkOrder.Kind.ADMIN_DIRECTIVE),
        source=WorkOrder.Source.ADMIN,
        description=locked_item.evidence_note or locked_item.action or "",
        created_by=actor if getattr(actor, "pk", None) else None,
    )
    locked_item.work_order = work_order
    locked_item.save(update_fields=["work_order", "updated_at"])
    _log_operation_event(
        check.tenant_id,
        domain=PlatformOperationEvent.Domain.HEALTH_CHECK,
        action=PlatformOperationEvent.Action.HEALTH_CHECK_ITEM_CONVERTED,
        subject_id=locked_item.pk,
        actor=actor,
        correlation_id=correlation_id,
        details={"code": locked_item.code, "work_order_id": work_order.pk},
    )
    return work_order


def compare_health_baseline(*, tenant) -> dict:
    """يقارن آخر فحصين تأسيسيين معتمدين بنداً بنداً — قراءةٌ صرفة لا تُنسَب لأي موظف (§٦)."""
    tenant_id = getattr(tenant, "pk", tenant)
    approved = list(
        CompanyHealthCheck.objects.filter(
            tenant_id=tenant_id,
            kind=CompanyHealthCheck.Kind.BASELINE,
            status=CompanyHealthCheck.Status.APPROVED,
        )
        .order_by("-approved_at")[:2]
    )
    if not approved:
        return {"baseline": None, "current": None, "changes": []}

    current = approved[0]
    baseline = approved[1] if len(approved) > 1 else None
    current_items = {row.code: row for row in current.items.all()}
    baseline_items = {row.code: row for row in baseline.items.all()} if baseline else {}

    changes = []
    for code, row in current_items.items():
        previous = baseline_items.get(code)
        previous_status = previous.status if previous else None
        if previous_status != row.status:
            changes.append({"code": code, "from_status": previous_status, "to_status": row.status})
    return {"baseline": baseline, "current": current, "changes": changes}
