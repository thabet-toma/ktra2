"""اكتساب العميل (210-B): قراءة سجلّ من جلب الشركة وضبطه."""
from django.db import IntegrityError, transaction
from django.utils import timezone

from tenants.models import Tenant

from ..models import (
    CustomerAcquisition,
    PlatformEmployee,
    PlatformOperationEvent,
)
from .foundation import PlatformOpsError
from .activity import _log_operation_event

class AcquisitionError(PlatformOpsError):
    """خطأ في تسجيل اكتساب العميل."""


class AcquisitionConflict(AcquisitionError):
    def __init__(self, code: str, detail: str):
        super().__init__(code, detail, status_code=409)


def get_customer_acquisition(tenant) -> CustomerAcquisition | None:
    tenant_id = getattr(tenant, "pk", tenant)
    return CustomerAcquisition.objects.select_related("acquired_by__user").filter(tenant_id=tenant_id).first()


@transaction.atomic
def set_customer_acquisition(
    *,
    tenant,
    acquired_by,
    acquired_at=None,
    note: str = "",
    actor=None,
    correlation_id: str = "",
) -> CustomerAcquisition:
    """يسجّل أو يعدّل من جلب الشركة كزبون — صفٌّ واحدٌ لكل شركة، مستقلٌّ عن من يخدمها الآن."""
    tenant_obj = Tenant.objects.select_for_update().get(pk=getattr(tenant, "pk", tenant))
    emp_pk = getattr(acquired_by, "pk", acquired_by)
    employee = PlatformEmployee.objects.filter(pk=emp_pk).first()
    if employee is None:
        raise AcquisitionError("employee_not_found", "موظف العمليات غير موجود.")

    acquired_at = acquired_at or timezone.localdate()
    note = str(note or "")[:500]
    existing = CustomerAcquisition.objects.filter(tenant_id=tenant_obj.pk).first()
    if existing is None:
        try:
            with transaction.atomic():
                record = CustomerAcquisition.objects.create(
                    tenant=tenant_obj,
                    acquired_by=employee,
                    acquired_at=acquired_at,
                    note=note,
                    created_by=actor if getattr(actor, "pk", None) else None,
                )
        except IntegrityError:
            raise AcquisitionConflict("acquisition_conflict", "يوجد سجلّ اكتساب لهذه الشركة بالفعل؛ أعد التحميل.")
        change_kind = "created"
    else:
        record = CustomerAcquisition.objects.select_for_update().get(pk=existing.pk)
        record.acquired_by = employee
        record.acquired_at = acquired_at
        record.note = note
        record.save(update_fields=["acquired_by", "acquired_at", "note", "updated_at"])
        change_kind = "updated"

    _log_operation_event(
        tenant_obj,
        domain=PlatformOperationEvent.Domain.ACQUISITION,
        action=PlatformOperationEvent.Action.ACQUISITION_SET,
        subject_id=record.pk,
        actor=actor,
        correlation_id=correlation_id,
        details={"acquired_by": employee.pk, "acquired_at": acquired_at.isoformat(), "change": change_kind},
    )
    return record
