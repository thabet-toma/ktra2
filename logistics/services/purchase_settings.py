"""إعدادات الشراء وحساب ذمم المورد."""

import logging

from django.core.exceptions import ValidationError

from accounting.models import Account

logger = logging.getLogger(__name__)


def get_or_create_purchase_settings(tenant):
    """FEAT-1: يُعيد (أو يُنشئ) إعدادات الشراء للشركة بقيم افتراضية."""
    from logistics.models import PurchaseSettings

    tenant_id = getattr(tenant, "TenantID", tenant)
    obj = PurchaseSettings.objects.filter(tenant_id=tenant_id).first()
    if obj is None:
        obj = PurchaseSettings.objects.create(tenant_id=tenant_id)
    # T-DEFACC: الصندوق الافتراضي يُملأ من مصدر الشركة الواحد (إعدادات المبيعات ثم
    # الشجرة) بدل أن يبقى فارغاً فيرفض حفظ أي دفعة نقدية على فاتورة شراء.
    if obj.default_cash_account_id is None:
        from accounting.services import resolve_default_cash_account

        acc = resolve_default_cash_account(tenant_id)
        if acc:
            obj.default_cash_account = acc
            obj.save(update_fields=["default_cash_account"])
            logger.info(
                "purchase.settings.default_cash_filled tenant=%s account=%s",
                tenant_id, acc.pk,
            )
    return obj


def _resolve_ap_account(partner) -> Account:
    """P-H-3: يحلّ حساب الذمم الدائنة للمورد بسلسلة أولويات.

    1. حساب مرتبط بالمورد مباشرة (partner.linked_account)
    2. حساب ذمم مجموعة المورد (partner.group.account_payable)
    3. حساب برمز 2101 (حساب ذمم موردين معياري)
    4. أول حساب خصوم (Liability) نشط في الشركة
    """
    # T-DEFACC: المورد بلا حساب مربوط يُنشأ له حسابه تحت «الدائنون» أولاً — بلا
    # هذا كان القيد يقع على الأب العام فيختلط كل الموردين في حساب واحد.
    from accounting.api import ensure_partner_account

    partner = ensure_partner_account(partner) or partner
    if partner.linked_account_id:
        return partner.linked_account
    if partner.group_id:
        from partners.models import PartnerGroup
        g = PartnerGroup.objects.filter(pk=partner.group_id).first()
        if g and g.account_payable_id:
            return g.account_payable
    ap = Account.objects.filter(tenant_id=partner.tenant_id, code="2101").first()
    if ap:
        return ap
    ap = Account.objects.filter(
        tenant_id=partner.tenant_id, account_type="Liability", is_active=True,
    ).first()
    if ap:
        return ap
    raise ValidationError(
        f"لم يُعثر على حساب ذمم دائنة للمورد «{partner.name}». "
        "اربط المورد بحساب، أو حدد حساب ذمم للمجموعة، أو أنشئ حساب 2101."
    )
