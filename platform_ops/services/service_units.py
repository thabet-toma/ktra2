"""كتالوج وحدات الخدمة (210-C): نسخه وتعديل بنوده وتفعيله."""
import datetime
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone

from ..models import (
    ServiceDocumentType,
    ServiceUnitCatalog,
    ServiceUnitCatalogEntry,
    ServiceUnitCatalogEvent,
    ServiceUsageEvent,
)
from .foundation import (
    PlatformOpsError,
    SubscriptionManagementError,
)

def signed_usage_units(event_type, units) -> Decimal:
    """إشارةُ وحدات حدث استخدامٍ — تُقرأ من **نوعه** لا من رقمه.

    `REVERSAL` يخزّن وحداتِه موجبةً كالأصل تماماً (`reverse_usage_event`)، فجمعٌ
    ساذجٌ يَعدّ العكسَ استهلاكاً ثانياً. والقاعدةُ تُقرأ في أكثر من موضعٍ (محورُ
    الإنجاز، اقتراحُ المقام، الربحيّة) فعُرّفت مرّةً واحدةً تُستدعى.
    """
    amount = Decimal(units or 0)
    return amount if event_type == ServiceUsageEvent.EventType.USAGE else -amount


# ==============================================================================
# التذكرة 210-C: كتالوج وحدات الخدمة، ربط المستندات، ودفتر الاستخدام
# ==============================================================================


class ServiceUnitCatalogError(PlatformOpsError):
    """خطأ في كتالوج وحدات الخدمة."""


class ServiceUnitCatalogConflict(ServiceUnitCatalogError):
    def __init__(self, code: str, detail: str, status_code: int = 409):
        super().__init__(code, detail, status_code=status_code)


def _catalog_event_details(catalog: ServiceUnitCatalog) -> dict:
    return {
        "status": catalog.status,
        "effective_from": catalog.effective_from.isoformat() if catalog.effective_from else None,
        "entries": [
            {
                "document_type": row["document_type"],
                "base_units": str(row["base_units"]),
                "per_line_weight": str(row["per_line_weight"]),
                "complexity_low_add": str(row["complexity_low_add"]),
                "complexity_medium_add": str(row["complexity_medium_add"]),
                "complexity_high_add": str(row["complexity_high_add"]),
            }
            for row in catalog.entries.values(
                "document_type", "base_units", "per_line_weight",
                "complexity_low_add", "complexity_medium_add", "complexity_high_add",
            ).order_by("document_type")
        ],
    }


def _log_catalog_event(catalog, *, action, actor=None, correlation_id="", details=None):
    """حدثُ تدقيقٍ للكتالوج داخل معاملة الكتابة نفسها — لا مسار تعديل أو حذف له."""
    return ServiceUnitCatalogEvent.objects.create(
        catalog=catalog,
        action=action,
        actor=actor if getattr(actor, "pk", None) else None,
        correlation_id=str(correlation_id or "")[:64],
        details=details or {},
    )


def get_active_service_unit_catalog(at=None) -> ServiceUnitCatalog | None:
    """نسخةُ الكتالوج الساريةُ الآن — عبر `effective_state` لا `status` وحده."""
    moment = at or timezone.now()
    for candidate in ServiceUnitCatalog.objects.filter(status=ServiceUnitCatalog.Status.ACTIVE).order_by("-version"):
        if candidate.effective_state(moment) == "current":
            return candidate
    return None


def _require_active_service_unit_catalog() -> ServiceUnitCatalog:
    """**لا تُفعَّل خطةٌ بلا كتالوج وحداتٍ صالح** (القصة ١٨).

    البوّابةُ هنا لا عند الاعتماد: كتالوجٌ غائبٌ يُكتشَف لحظةَ اعتماد أوّل مُسلَّم
    يعني أنّ الخدمةَ فُعِّلت وأُسند موظّفٌ وأُنجز عملٌ كامل ثم تبيّن أنّ احتسابَه
    غيرُ معرَّف — وهو عينُ ما تمنعه القصة. فيُرفض التفعيل نفسُه.
    """
    catalog = get_active_service_unit_catalog()
    if catalog is None:
        raise SubscriptionManagementError(
            "service_unit_catalog_required",
            "انشر كتالوج وحدات خدمةٍ ساريًا قبل تفعيل الخدمة؛ لا يبدأ احتسابٌ غيرُ محدَّد.",
        )
    return catalog


@transaction.atomic
def create_service_unit_catalog_draft(*, actor=None, correlation_id: str = "", cloned_from=None) -> ServiceUnitCatalog:
    """ينشئ نسخة مسودة جديدة من كتالوج وحدات الخدمة — بلا بنود بعد.

    لا `select_for_update` لحساب رقم النسخة، كنمط `create_subscription_policy_draft`:
    قفلُ مدى فارغ على MySQL يأخذ gap lock فتتشابك معاملتان تُدرجان معاً. القيدُ
    الفريد على `version` هو الحارس.
    """
    last_version = ServiceUnitCatalog.objects.aggregate(Max("version"))["version__max"] or 0
    try:
        with transaction.atomic():
            catalog = ServiceUnitCatalog.objects.create(
                version=last_version + 1,
                status=ServiceUnitCatalog.Status.DRAFT,
                created_by=actor if getattr(actor, "pk", None) else None,
            )
    except IntegrityError:
        raise ServiceUnitCatalogConflict("catalog_version_conflict", "تعذر إنشاء نسخة كتالوج جديدة؛ أعد المحاولة.")
    details = {"after": _catalog_event_details(catalog)}
    if cloned_from is not None:
        details["source_catalog_id"] = cloned_from.pk
    _log_catalog_event(
        catalog,
        action=(
            ServiceUnitCatalogEvent.Action.CLONED if cloned_from is not None
            else ServiceUnitCatalogEvent.Action.CREATED
        ),
        actor=actor,
        correlation_id=correlation_id,
        details=details,
    )
    return catalog


def clone_service_unit_catalog_to_draft(*, catalog, actor=None, correlation_id: str = "") -> ServiceUnitCatalog:
    """ينسخ نسخة نشطة أو منتهية (وبنودها) إلى مسودة جديدة قابلة للتعديل."""
    source = ServiceUnitCatalog.objects.prefetch_related("entries").get(pk=getattr(catalog, "pk", catalog))
    draft = create_service_unit_catalog_draft(actor=actor, correlation_id=correlation_id, cloned_from=source)
    for entry in source.entries.all():
        ServiceUnitCatalogEntry.objects.create(
            catalog=draft,
            document_type=entry.document_type,
            base_units=entry.base_units,
            per_line_weight=entry.per_line_weight,
            complexity_low_add=entry.complexity_low_add,
            complexity_medium_add=entry.complexity_medium_add,
            complexity_high_add=entry.complexity_high_add,
        )
    return draft


def _validate_catalog_entry_decimal(value, field_name: str) -> Decimal:
    try:
        result = Decimal(str(value if value is not None else "0"))
    except (InvalidOperation, TypeError, ValueError):
        raise ServiceUnitCatalogError(field_name, f"قيمة {field_name} غير صالحة.")
    if not result.is_finite() or result < Decimal("0.00"):
        raise ServiceUnitCatalogError(field_name, f"قيمة {field_name} يجب أن تكون صفراً أو أكبر.")
    return result


@transaction.atomic
def update_service_unit_catalog_entries(
    *, catalog, entries: list[dict], actor=None, correlation_id: str = "",
) -> ServiceUnitCatalog:
    """يستبدل بنود مسودة الكتالوج دفعة واحدة — النسخة النشطة أو المنتهية غير قابلة للتعديل.

    `entries`: قائمة قواميس {document_type, base_units, per_line_weight,
    complexity_low_add, complexity_medium_add, complexity_high_add}. أساسُ الوحدة
    ووزنُ السطر وإضافات التعقيد من هذه الواجهة المخصّصة لا مدفونةً في الكود (القصة ١٧).
    """
    locked = ServiceUnitCatalog.objects.select_for_update().get(pk=getattr(catalog, "pk", catalog))
    if locked.status != ServiceUnitCatalog.Status.DRAFT:
        raise ServiceUnitCatalogConflict("catalog_immutable", "لا يمكن تعديل كتالوج مفعّل أو منتهٍ.")

    before = _catalog_event_details(locked)
    seen_types = set()
    validated = []
    for row in entries or []:
        doc_type = row.get("document_type")
        if doc_type not in ServiceDocumentType.values:
            raise ServiceUnitCatalogError("invalid_document_type", f"نوع مستند غير صالح: {doc_type}")
        if doc_type in seen_types:
            raise ServiceUnitCatalogError("duplicate_document_type", f"نوع المستند مكرر في الكتالوج: {doc_type}")
        seen_types.add(doc_type)
        validated.append({
            "document_type": doc_type,
            "base_units": _validate_catalog_entry_decimal(row.get("base_units"), "base_units").quantize(Decimal("0.01")),
            "per_line_weight": _validate_catalog_entry_decimal(
                row.get("per_line_weight"), "per_line_weight"
            ).quantize(Decimal("0.0001")),
            "complexity_low_add": _validate_catalog_entry_decimal(
                row.get("complexity_low_add"), "complexity_low_add"
            ).quantize(Decimal("0.01")),
            "complexity_medium_add": _validate_catalog_entry_decimal(
                row.get("complexity_medium_add"), "complexity_medium_add"
            ).quantize(Decimal("0.01")),
            "complexity_high_add": _validate_catalog_entry_decimal(
                row.get("complexity_high_add"), "complexity_high_add"
            ).quantize(Decimal("0.01")),
        })

    locked.entries.all().delete()
    for row in validated:
        ServiceUnitCatalogEntry.objects.create(catalog=locked, **row)

    _log_catalog_event(
        locked, action=ServiceUnitCatalogEvent.Action.UPDATED, actor=actor, correlation_id=correlation_id,
        details={"before": before, "after": _catalog_event_details(locked)},
    )
    return locked


@transaction.atomic
def activate_service_unit_catalog(
    *, catalog, actor=None, activation_reason: str = "", correlation_id: str = "", effective_from=None,
) -> ServiceUnitCatalog:
    """يفعّل مسودة كتالوج بسبب إلزامي وبنودٍ غير فارغة (القصة ١٨).

    يمنع تفعيل كتالوج بلا بنود صراحةً — لا يبدأ احتساب غير محدد. على نمط
    `activate_subscription_policy`: منعُ التداخل تحت قفل صريح على كل الصفوف
    لا بقيد شرطي تتجاهله MySQL، وتغيير النسخة يسري على الفترات القادمة فقط.
    """
    activation_reason = str(activation_reason or "").strip()
    if not activation_reason:
        raise ServiceUnitCatalogError("activation_reason_required", "سبب التفعيل مطلوب.")

    locked_catalogs = list(ServiceUnitCatalog.objects.select_for_update().order_by("pk"))
    locked = next((row for row in locked_catalogs if row.pk == getattr(catalog, "pk", catalog)), None)
    if locked is None:
        raise ServiceUnitCatalogError("catalog_not_found", "كتالوج وحدات الخدمة غير موجود.")
    if locked.status != ServiceUnitCatalog.Status.DRAFT:
        raise ServiceUnitCatalogConflict("catalog_not_draft", "لا يمكن تفعيل هذا الكتالوج مرة أخرى.")
    if not locked.entries.exists():
        raise ServiceUnitCatalogError("catalog_empty", "لا يمكن تفعيل كتالوج بلا بنود.")

    now = timezone.now()
    starts_at = effective_from or now
    if timezone.is_naive(starts_at):
        starts_at = timezone.make_aware(starts_at)
    if starts_at < now - datetime.timedelta(minutes=1):
        raise ServiceUnitCatalogError("effective_from_in_past", "تاريخ السريان لا يكون في الماضي.")
    starts_at = max(starts_at, now)

    active_rows = [
        row for row in locked_catalogs
        if row.pk != locked.pk and row.status == ServiceUnitCatalog.Status.ACTIVE
    ]
    later = [row for row in active_rows if row.effective_from and row.effective_from >= starts_at]
    if later:
        raise ServiceUnitCatalogConflict(
            "catalog_overlap",
            f"النسخة v{later[0].version} تسري من تاريخ لاحق أو مساوٍ؛ اختر تاريخ سريان بعده.",
        )
    superseded = []
    for previous in active_rows:
        if previous.effective_to is None or previous.effective_to > starts_at:
            previous.effective_to = starts_at
            previous.save(update_fields=["effective_to", "updated_at"])
            superseded.append(previous.pk)

    locked.status = ServiceUnitCatalog.Status.ACTIVE
    locked.effective_from = starts_at
    locked.effective_to = None
    locked.activated_at = now
    locked.activated_by = actor if getattr(actor, "pk", None) else None
    locked.activation_reason = activation_reason
    locked.save(update_fields=[
        "status", "effective_from", "effective_to", "activated_at", "activated_by", "activation_reason", "updated_at",
    ])
    _log_catalog_event(
        locked, action=ServiceUnitCatalogEvent.Action.ACTIVATED, actor=actor, correlation_id=correlation_id,
        details={
            "reason": activation_reason,
            "effective_from": starts_at.isoformat(),
            "superseded_catalog_ids": superseded,
        },
    )
    for row in locked_catalogs:
        if (
            row.pk != locked.pk
            and row.status == ServiceUnitCatalog.Status.ACTIVE
            and row.effective_to is not None
            and row.effective_to <= now
        ):
            row.status = ServiceUnitCatalog.Status.RETIRED
            row.save(update_fields=["status", "updated_at"])
            _log_catalog_event(
                row, action=ServiceUnitCatalogEvent.Action.RETIRED, actor=actor, correlation_id=correlation_id,
                details={"reason": activation_reason, "effective_to": row.effective_to.isoformat()},
            )
    return locked
