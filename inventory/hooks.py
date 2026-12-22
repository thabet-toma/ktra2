"""جسور `inventory` إلى `core.hooks` — تُسجَّل عند الإقلاع (`AppConfig.ready`)."""


def seed_new_company(*, tenant, services, account_map) -> None:
    """ينشئ المستودع الرئيسي وأصناف خدمات القالب داخل معاملة إنشاء الشركة."""
    from .models import Product, Warehouse

    # 4.6 Default warehouse — وجهة استلام البضاعة الافتراضية
    Warehouse.objects.create(
        tenant=tenant, name="المستودع الرئيسي", code="MAIN",
        is_default=True, is_active=True)

    # 4.7 Seed template services (ISSUE #78) — بند خدميّ لكل حساب أتعابٍ في
    # بذرة القالب، وإلا بقيت `4103`-`4106` حسابات ميتة بلا بندٍ يرحّل إليها.
    # `general` بلا `services` (`None`) فلا شيء يُزرع — لا خدمات تجارية مفترَضة.
    for sku, name_ar, account_code in services:
        Product.objects.create(
            tenant=tenant, sku=sku, name_ar=name_ar, is_service=True,
            quantity_on_hand=0, avg_cost=0,
            sale_account_override=account_map.get(account_code),
        )


def register_hooks():
    from core.hooks import register_new_company_seeder

    register_new_company_seeder(seed_new_company)
