"""التخصيص اليدوي لمرتجع فاتورة الشراء على فواتير المورد نفسه (PRET-M4b).

يربط مرتجع فاتورة مرحَّل (`return_mode='invoice'`) — سواء بقي له فائضٌ بعد
التخصيص التلقائي على الأصلية أو كان مرتجعاً حرّاً بلا أصلية — بفواتير شراء
مرحَّلة مفتوحة للمورد نفسه بالعملة نفسها وسعر الصرف الفعلي 1، دون قيدٍ محاسبي
جديد (الترحيل قد خفّض ذمّة المورد بالفعل).
"""
from __future__ import annotations

import logging
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction

from accounting.services import create_audit_log
from logistics.models import PurchaseInvoice, PurchaseReturnAllocation
from logistics.services import (
    DEC,
    _invoice_effective_exchange_rate,
    annotate_purchase_invoice_payment_summary,
    purchase_invoice_payment_summary,
    purchase_return_settlement,
)

logger = logging.getLogger(__name__)

ZERO = Decimal("0.00")


def _parse_int_pk(value, label: str) -> int:
    if isinstance(value, (bool, float)) or value is None:
        raise ValidationError(f"{label} غير صالح.")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{label} غير صالح.")


def _parse_positive_amount(amount) -> Decimal:
    if isinstance(amount, bool) or amount is None or str(amount).strip() == "":
        raise ValidationError("مبلغ التخصيص يجب أن يكون رقماً صالحاً.")
    try:
        parsed = Decimal(str(amount).strip())
        if not parsed.is_finite():
            raise ValidationError("مبلغ التخصيص يجب أن يكون رقماً صالحاً.")
        parsed = parsed.quantize(DEC, rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError("مبلغ التخصيص يجب أن يكون رقماً صالحاً.")
    if parsed <= ZERO:
        raise ValidationError("مبلغ التخصيص يجب أن يكون أكبر من صفر.")
    return parsed


def _assert_valid_return_for_allocation(
    locked_ret: PurchaseInvoice | None, *, correlation_invoice_id: int | None = None,
) -> None:
    ret_id = locked_ret.pk if locked_ret is not None else None
    inv_part = f" PURCHASE_INVOICE:{correlation_invoice_id}" if correlation_invoice_id is not None else ""
    if locked_ret is None or not getattr(locked_ret, "is_return", False):
        logger.warning("Purchase return allocation guard rejected: PURCHASE_RETURN:%s%s reason=not_return", ret_id, inv_part)
        raise ValidationError("هذه ليست فاتورة مرتجع شراء.")
    if not locked_ret.is_posted:
        logger.warning("Purchase return allocation guard rejected: PURCHASE_RETURN:%s%s reason=unposted", ret_id, inv_part)
        raise ValidationError("المرتجع غير مرحّل — التخصيص متاحٌ لمرتجعٍ مرحَّل فقط.")
    if locked_ret.return_mode != PurchaseInvoice.RETURN_MODE_INVOICE:
        logger.warning("Purchase return allocation guard rejected: PURCHASE_RETURN:%s%s reason=legacy_combined", ret_id, inv_part)
        raise ValidationError("التخصيص متاحٌ لمرتجع الفاتورة فقط؛ المرتجع القديم (legacy_combined) غير مدعوم.")


def return_allocation_targets(ret: PurchaseInvoice) -> dict:
    """تخصيصات المرتجع القائمة والأهداف المفتوحة للمورد نفسه بترتيب FIFO."""
    settlement = purchase_return_settlement(ret)
    if settlement is None:
        return {"open_balance": "0.00", "allocations": [], "targets": []}

    allocations = [
        {
            "allocation_id": alloc.pk,
            "invoice_id": alloc.invoice_id,
            "invoice_number": alloc.invoice.invoice_number,
            "amount": str(Decimal(str(alloc.amount)).quantize(DEC)),
            "is_original": bool(ret.original_invoice_id and alloc.invoice_id == ret.original_invoice_id),
        }
        for alloc in (
            PurchaseReturnAllocation.objects
            .filter(tenant_id=ret.tenant_id, purchase_return=ret)
            .select_related("invoice")
            .order_by("id")
        )
    ]

    qs = (
        PurchaseInvoice.objects
        .filter(
            tenant_id=ret.tenant_id,
            partner_id=ret.partner_id,
            currency_id=ret.currency_id,
            is_posted=True,
            is_return=False,
        )
        .select_related("journal")
        .order_by("invoice_date", "id")
    )
    targets = []
    for inv in annotate_purchase_invoice_payment_summary(qs).filter(list_remaining_balance__gt=0):
        if _invoice_effective_exchange_rate(inv) != Decimal("1"):
            continue
        remaining = Decimal(str(inv.list_remaining_balance or 0)).quantize(DEC)
        if remaining <= ZERO:
            continue
        targets.append({
            "id": inv.pk,
            "invoice_number": inv.invoice_number,
            "invoice_date": inv.invoice_date.isoformat() if inv.invoice_date else None,
            "remaining": str(remaining),
        })

    return {
        "open_balance": str(settlement["open_balance"]),
        "allocations": allocations,
        "targets": targets,
    }


def allocate_purchase_return(
    ret: PurchaseInvoice, *, invoice_id, amount, user=None,
) -> PurchaseReturnAllocation:
    """تخصيص مبلغٍ من الرصيد المفتوح لمرتجع فاتورة مرحَّل على فاتورة شراء للمورد نفسه."""
    try:
        parsed_invoice_id = _parse_int_pk(invoice_id, "معرّف فاتورة الشراء")
        parsed_amount = _parse_positive_amount(amount)
    except ValidationError as exc:
        logger.warning(
            "Purchase return allocation guard rejected: PURCHASE_RETURN:%s PURCHASE_INVOICE:%r reason=%s",
            ret.pk, invoice_id, exc.messages[0],
        )
        raise

    target_probe = (
        PurchaseInvoice.objects
        .filter(pk=parsed_invoice_id, tenant_id=ret.tenant_id)
        .values("is_return", "invoice_number")
        .first()
    )
    if target_probe is not None and target_probe["is_return"]:
        logger.warning(
            "Purchase return allocation guard rejected: PURCHASE_RETURN:%s PURCHASE_INVOICE:%s reason=target_is_return",
            ret.pk, parsed_invoice_id,
        )
        raise ValidationError(f"لا يمكن التخصيص على مرتجع الشراء #{target_probe['invoice_number']}.")

    with transaction.atomic():
        # ترتيب الأقفال الثابت: الفاتورة الهدف ← المرتجع ← صف التخصيص
        target = (
            PurchaseInvoice.objects.select_for_update()
            .filter(pk=parsed_invoice_id, tenant_id=ret.tenant_id)
            .first()
        )
        locked_ret = (
            PurchaseInvoice.objects.select_for_update()
            .filter(pk=ret.pk, tenant_id=ret.tenant_id)
            .first()
        )

        _assert_valid_return_for_allocation(locked_ret, correlation_invoice_id=parsed_invoice_id)

        if target is None:
            logger.warning(
                "Purchase return allocation guard rejected: PURCHASE_RETURN:%s PURCHASE_INVOICE:%s reason=target_not_found",
                locked_ret.id, parsed_invoice_id,
            )
            raise ValidationError(f"فاتورة الشراء #{parsed_invoice_id} غير موجودة في هذه الشركة.")
        if not target.is_posted:
            logger.warning(
                "Purchase return allocation guard rejected: PURCHASE_RETURN:%s PURCHASE_INVOICE:%s reason=target_unposted",
                locked_ret.id, target.id,
            )
            raise ValidationError(f"فاتورة الشراء #{target.invoice_number} غير مرحّلة.")
        if target.is_return:
            logger.warning(
                "Purchase return allocation guard rejected: PURCHASE_RETURN:%s PURCHASE_INVOICE:%s reason=target_is_return",
                locked_ret.id, target.id,
            )
            raise ValidationError(f"لا يمكن التخصيص على مرتجع الشراء #{target.invoice_number}.")
        if target.partner_id != locked_ret.partner_id:
            logger.warning(
                "Purchase return allocation guard rejected: PURCHASE_RETURN:%s PURCHASE_INVOICE:%s reason=partner_mismatch",
                locked_ret.id, target.id,
            )
            raise ValidationError(f"فاتورة الشراء #{target.invoice_number} لا تخصّ مورد المرتجع.")
        if target.currency_id != locked_ret.currency_id:
            logger.warning(
                "Purchase return allocation guard rejected: PURCHASE_RETURN:%s PURCHASE_INVOICE:%s reason=currency_mismatch",
                locked_ret.id, target.id,
            )
            raise ValidationError(f"عملة فاتورة الشراء #{target.invoice_number} لا تطابق عملة المرتجع.")

        rate = _invoice_effective_exchange_rate(target)
        if rate != Decimal("1"):
            logger.warning(
                "Purchase return allocation guard rejected: PURCHASE_RETURN:%s PURCHASE_INVOICE:%s reason=fx_unsupported",
                locked_ret.id, target.id,
            )
            raise ValidationError("التخصيص لفاتورةٍ بعملة أجنبية غير مدعوم بعد.")

        existing = (
            PurchaseReturnAllocation.objects.select_for_update()
            .filter(tenant_id=locked_ret.tenant_id, purchase_return=locked_ret, invoice=target)
            .first()
        )

        settlement = purchase_return_settlement(locked_ret)
        open_balance = Decimal(str(settlement["open_balance"])).quantize(DEC)
        if parsed_amount > open_balance:
            logger.warning(
                "Purchase return allocation guard rejected: PURCHASE_RETURN:%s PURCHASE_INVOICE:%s reason=exceeds_return_open_balance",
                locked_ret.id, target.id,
            )
            raise ValidationError(
                f"مبلغ التخصيص ({parsed_amount}) يتجاوز الرصيد المفتوح للمرتجع ({open_balance})."
            )

        target._payment_summary_cache = None
        remaining = Decimal(
            str(purchase_invoice_payment_summary(target)["remaining_balance"])
        ).quantize(DEC)
        if parsed_amount > remaining:
            logger.warning(
                "Purchase return allocation guard rejected: PURCHASE_RETURN:%s PURCHASE_INVOICE:%s reason=exceeds_invoice_remaining",
                locked_ret.id, target.id,
            )
            raise ValidationError(
                f"مبلغ التخصيص ({parsed_amount}) يتجاوز المتبقّي على فاتورة الشراء #{target.invoice_number} ({remaining})."
            )

        amount_base = (parsed_amount * rate).quantize(DEC, rounding=ROUND_HALF_UP)
        if existing is not None:
            existing.amount = (Decimal(str(existing.amount)) + parsed_amount).quantize(DEC)
            existing.amount_base = (Decimal(str(existing.amount_base)) + amount_base).quantize(DEC)
            existing.save(update_fields=["amount", "amount_base"])
            alloc = existing
        else:
            alloc = PurchaseReturnAllocation.objects.create(
                tenant_id=locked_ret.tenant_id,
                purchase_return=locked_ret,
                invoice=target,
                amount=parsed_amount,
                amount_base=amount_base,
            )
        target._payment_summary_cache = None

        create_audit_log(
            tenant=locked_ret.tenant,
            user=user,
            action="ALLOCATE",
            model_name="PurchaseInvoice",
            object_id=locked_ret.id,
            change_details=f"Allocated {parsed_amount} to {target.invoice_number}",
        )

    logger.info(
        "Purchase return allocated: PURCHASE_RETURN:%s PURCHASE_INVOICE:%s amount=%s amount_base=%s",
        locked_ret.id, target.id, parsed_amount, amount_base,
    )
    return alloc


def deallocate_purchase_return(
    ret: PurchaseInvoice, *, allocation_id, user=None,
) -> PurchaseInvoice:
    """فكّ تخصيص مرتجع فاتورة (يدوي أو تلقائي) وعودة مبلغه رصيداً مفتوحاً للمرتجع."""
    try:
        parsed_alloc_id = _parse_int_pk(allocation_id, "معرّف التخصيص")
    except ValidationError as exc:
        logger.warning(
            "Purchase return deallocation guard rejected: PURCHASE_RETURN:%s allocation_id=%r reason=%s",
            ret.pk, allocation_id, exc.messages[0],
        )
        raise

    with transaction.atomic():
        # تحديد صف التخصيص بلا قفل لمعرفة فاتورته قبل أخذ الأقفال بالترتيب الثابت
        probe = (
            PurchaseReturnAllocation.objects
            .filter(pk=parsed_alloc_id, purchase_return_id=ret.pk, tenant_id=ret.tenant_id)
            .values("id", "invoice_id")
            .first()
        )
        if probe is None:
            locked_ret = (
                PurchaseInvoice.objects.select_for_update()
                .filter(pk=ret.pk, tenant_id=ret.tenant_id)
                .first()
            )
            _assert_valid_return_for_allocation(locked_ret)
            logger.warning(
                "Purchase return deallocation guard rejected: PURCHASE_RETURN:%s allocation_id=%s reason=not_found",
                locked_ret.id, parsed_alloc_id,
            )
            raise ValidationError("التخصيص غير موجود على هذا المرتجع.")

        target = (
            PurchaseInvoice.objects.select_for_update()
            .filter(pk=probe["invoice_id"], tenant_id=ret.tenant_id)
            .first()
        )
        locked_ret = (
            PurchaseInvoice.objects.select_for_update()
            .filter(pk=ret.pk, tenant_id=ret.tenant_id)
            .first()
        )
        _assert_valid_return_for_allocation(locked_ret, correlation_invoice_id=probe["invoice_id"])

        alloc = (
            PurchaseReturnAllocation.objects.select_for_update()
            .filter(pk=parsed_alloc_id, purchase_return=locked_ret, tenant_id=locked_ret.tenant_id)
            .first()
        )
        if alloc is None:
            logger.warning(
                "Purchase return deallocation guard rejected: PURCHASE_RETURN:%s PURCHASE_INVOICE:%s allocation_id=%s reason=not_found",
                locked_ret.id, probe["invoice_id"], parsed_alloc_id,
            )
            raise ValidationError("التخصيص غير موجود على هذا المرتجع.")

        amount = Decimal(str(alloc.amount)).quantize(DEC)
        target_id = alloc.invoice_id
        target_number = target.invoice_number if target is not None else str(target_id)
        alloc.delete()
        if target is not None:
            target._payment_summary_cache = None

        create_audit_log(
            tenant=locked_ret.tenant,
            user=user,
            action="DEALLOCATE",
            model_name="PurchaseInvoice",
            object_id=locked_ret.id,
            change_details=f"Deallocated {amount} from {target_number} (allocation #{parsed_alloc_id})",
        )

    logger.info(
        "Purchase return deallocated: PURCHASE_RETURN:%s PURCHASE_INVOICE:%s allocation_id=%s amount=%s",
        locked_ret.id, target_id, parsed_alloc_id, amount,
    )
    return locked_ret


__all__ = [
    "return_allocation_targets",
    "allocate_purchase_return",
    "deallocate_purchase_return",
]
