"""المستودع الافتراضي وخيار إخراج البضاعة وحسابا المخزون والضريبة."""

import logging

from django.core.exceptions import ValidationError

from accounting.models import Account

from .purchase_settings import get_or_create_purchase_settings

logger = logging.getLogger(__name__)


def _find_default_warehouse(tenant):
    """المستودع الافتراضي (أو أول مستودع نشط بالاسم)؛ `None` إن لم يوجد مستودع نشط.

    القاعدة الوحيدة لـ«الافتراضي»: يستعملها `_resolve_default_warehouse` وفحص رصيد GRR
    (`logistics/domain/goods_returns.py`، `_warehouse_product_balances`) فلا تتباعدان.
    """
    from inventory.models import Warehouse

    return (
        Warehouse.objects.filter(tenant=tenant, is_active=True)
        .order_by('-is_default', 'name')
        .first()
    )


def _resolve_default_warehouse(tenant, *, error_message: str | None = None):
    """المستودع الافتراضي (أو أول مستودع نشط بالاسم)؛ يرفض إن لم يوجد مستودع نشط."""
    warehouse = _find_default_warehouse(tenant)
    if not warehouse:
        logger.warning(
            "No active default warehouse for tenant=%s",
            getattr(tenant, 'TenantID', tenant),
        )
        raise ValidationError(
            error_message
            or "لا يوجد مستودع نشط لاستلام البضاعة. أنشئ مستودعاً (أو اجعله الافتراضي) أولاً."
        )
    return warehouse


def resolve_ship_goods_on_post(tenant, *, requested=None, stored=None) -> bool:
    """يحسم خيار الإخراج عند الترحيل: الإعداد (always/never) ثم قيمة الطلب ثم المحفوظة."""
    from ..models import PurchaseSettings

    setting = get_or_create_purchase_settings(tenant).return_goods_on_post
    if setting == PurchaseSettings.RETURN_GOODS_ALWAYS:
        return True
    if setting == PurchaseSettings.RETURN_GOODS_NEVER:
        return False
    if requested is not None:
        if isinstance(requested, bool):
            return requested
        return str(requested).strip().lower() in ('1', 'true', 'yes', 'on')
    if stored is not None:
        return bool(stored)
    return True


def _resolve_inventory_account(tenant) -> Account:
    """حساب المخزون لقيد استلام البضاعة — 1104 ثم مخزون بالاسم ثم أصل."""
    acc = (
        Account.objects.filter(tenant=tenant, code="1104").first()
        or Account.objects.filter(
            tenant=tenant, account_type="Asset", name__icontains="مخزون",
        ).first()
        or Account.objects.filter(
            tenant=tenant, account_type="Asset", is_active=True,
        ).first()
    )
    if not acc:
        raise ValidationError(
            "لم يُعثر على حساب مخزون (1104). أكمل شجرة الحسابات أولاً."
        )
    return acc


def _resolve_vat_input_account(tenant) -> Account:
    """حساب ضريبة المدخلات (1105) — مطلوب عند وجود ضريبة على الاستلام."""
    acc = (
        Account.objects.filter(tenant=tenant, code="1105").first()
        or Account.objects.filter(
            tenant=tenant, account_type="Asset", name__icontains="ضريبة",
        ).first()
    )
    if not acc or acc.account_type != "Asset":
        raise ValidationError(
            "ضريبة المدخلات > 0 تتطلب حساب «1105 ضريبة مدخلات» من نوع Asset."
        )
    return acc
