"""كتالوج خدمات المكتب والباقات الجاهزة: الزرع والإنشاء والتعديل والحذف."""
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max

from accounting_office.models import (
    DEFAULT_SERVICES,
    OfficeService,
    ServicePackage,
)

from .foundation import (
    PACKAGE_AMOUNT_KEYS,
    can_see_amounts,
    mask_amounts,
    _UNSET,
)

# ── كتالوج خدمات المكتب (#273) ───────────────────────────────────────────────
#
# الخمسةُ الافتراضية تُزرع بدالّةٍ لا بهجرة بياناتٍ لكل شركة: الهجرةُ تُنشئ صفوفاً
# للمكاتب الموجودة، وكلُّ مكتبٍ يُنشأ بعدها يحتاج زرعاً — فالدالّةُ وحدها تكفي
# الاثنين، لأنها idempotent بفرادة `(tenant, code)`.
def ensure_default_services(tenant) -> list[OfficeService]:
    """يزرع الخدمات الخمس الافتراضية للمكتب — **idempotent** (مرّتان = خمسٌ).

    تُنادى من قائمة الكتالوج ومن كل قراءةٍ تحتاج كود خدمة، فلا يبدأ مكتبٌ جديدٌ
    بكتالوجٍ فارغ، ولا يضاعف الصفوفَ نداءٌ ثانٍ. ولا يمسّ المكتبُ ما زرعه: يغيّر
    الاسمَ ويعطّل — والكودُ يبقى.
    """
    existing = set(
        OfficeService.objects.filter(tenant=tenant).values_list("code", flat=True),
    )
    with transaction.atomic():
        for position, (code, name) in enumerate(DEFAULT_SERVICES):
            if code in existing:
                continue
            OfficeService.objects.get_or_create(
                tenant=tenant,
                code=code,
                defaults={"name": name, "is_builtin": True, "position": position},
            )
    return list(OfficeService.objects.filter(tenant=tenant))


def office_service_row(service) -> dict:
    """سطرُ خدمةٍ كما يراه المنتقي والشاشة — الكودُ فيه لأنه عقدُ الاقتراح."""
    return {
        "id": service.pk,
        "code": service.code,
        "name": service.name,
        "is_active": service.is_active,
        "is_builtin": service.is_builtin,
        "position": service.position,
    }


def services_catalog_payload(tenant) -> list[dict]:
    """كتالوج المكتب — الخمسةُ الافتراضية تُزرع عند أول قراءةٍ لهذه الشاشة."""
    return [
        office_service_row(row) for row in ensure_default_services(tenant)
    ]


#: رسائلُ «ليس من كتالوج المكتب» و«باقةٌ غير موجودة» — **موضعٌ واحد** لكلٍّ منهما،
#: تناديه الخدمةُ والـviews معاً، فلا تفترق صياغتان لنفس الرفض.
SERVICE_NOT_IN_CATALOG = "خدمةٌ ليست من كتالوج هذا المكتب."
_PACKAGE_NOT_FOUND = "باقةٌ غير موجودةٍ في هذا المكتب."


def service_by_code(tenant, code) -> OfficeService:
    """خدمةٌ بكودها — والزرعُ أوّلاً كي يعمل الاقتراحُ على مكتبٍ جديد."""
    ensure_default_services(tenant)
    service = OfficeService.objects.filter(
        tenant=tenant, code=(code or "").strip(),
    ).first()
    if service is None:
        raise ValidationError({"service": "خدمةٌ غير معروفةٍ في كتالوج هذا المكتب."})
    return service


def service_or_raise(tenant, pk) -> OfficeService:
    """خدمةُ كتالوج المكتب بمعرّفها — والـviews تناديها بدل استعلامٍ ثانٍ برسالته."""
    service = OfficeService.objects.filter(tenant=tenant, pk=pk).first()
    if service is None:
        raise ValidationError({"service": SERVICE_NOT_IN_CATALOG})
    return service


def package_or_raise(tenant, pk) -> ServicePackage:
    """باقةُ المكتب بمعرّفها — ورسالةُ الرفض في `_PACKAGE_NOT_FOUND` وحدها."""
    package = ServicePackage.objects.filter(tenant=tenant, pk=pk).first()
    if package is None:
        raise ValidationError({"package": _PACKAGE_NOT_FOUND})
    return package


def _assert_service_of_tenant(tenant, service) -> None:
    if service is None or service.tenant_id != getattr(tenant, "pk", tenant):
        raise ValidationError({"service": SERVICE_NOT_IN_CATALOG})


def _generated_service_code(tenant) -> str:
    """كودٌ مولَّدٌ لخدمةٍ أضافها المكتب — `custom-<8 hex>`، والفرادةُ للقاعدة."""
    for _attempt in range(5):
        code = f"custom-{uuid4().hex[:8]}"
        if not OfficeService.objects.filter(tenant=tenant, code=code).exists():
            return code
    raise ValidationError({"name": "تعذّر توليد كودٍ للخدمة — أعد المحاولة."})


def create_office_service(tenant, *, name, position=None) -> OfficeService:
    """خدمةٌ يضيفها المكتب: `is_builtin=False` وكودٌ مولَّد لا يُكتب باليد."""
    clean = (name or "").strip()
    if not clean:
        raise ValidationError({"name": "اسم الخدمة مطلوب."})
    ensure_default_services(tenant)
    with transaction.atomic():
        if position is None:
            top = OfficeService.objects.filter(tenant=tenant).aggregate(
                top=Max("position"),
            )["top"]
            position = (top or 0) + 1
        return OfficeService.objects.create(
            tenant=tenant,
            code=_generated_service_code(tenant),
            name=clean,
            is_builtin=False,
            position=position,
        )


def update_office_service(service, *, name=None, is_active=None, position=None) -> OfficeService:
    """تعديلُ تسمية الخدمة وتفعيلها وترتيبها — **لا كودَ ولا `is_builtin`**.

    الكودُ عقدٌ يقرؤه الاقتراح، وتغييرُه كان يقلب خدمةً مضافةً إلى «مسك دفاتر»
    أو العكس بكتابةِ كلمةٍ في الشاشة.
    """
    changed = []
    if name is not None:
        clean = name.strip()
        if not clean:
            raise ValidationError({"name": "اسم الخدمة مطلوب."})
        service.name = clean
        changed.append("name")
    if is_active is not None:
        service.is_active = bool(is_active)
        changed.append("is_active")
    if position is not None:
        service.position = position
        changed.append("position")
    if changed:
        service.save(update_fields=[*changed, "updated_at"])
    return service


def _clean_suggested_price(value):
    """سعرُ الباقة: فارغٌ ⇒ `None` (لا سعرَ مقترحاً)، وسالبٌ ⇒ رفض."""
    if value is None or value == "":
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError({"suggested_price": "سعرٌ غير صالح."}) from None
    if amount < 0:
        raise ValidationError({"suggested_price": "السعر المقترح لا يكون سالباً."})
    return amount


def _services_of_ids(tenant, service_ids) -> list[OfficeService]:
    """خدماتُ باقةٍ من معرّفاتها — **كلُّ معرّفٍ يُتحقَّق أنه من كتالوج المكتب**."""
    ids = list(dict.fromkeys(service_ids or []))
    services = list(OfficeService.objects.filter(tenant=tenant, pk__in=ids))
    if len(services) != len(ids):
        raise ValidationError({"services": SERVICE_NOT_IN_CATALOG})
    return services


def _package_row(package, *, masked: bool) -> dict:
    """سطرُ باقةٍ وقرارُ القناع **مُمرَّرٌ جاهزاً** — لا يُحسب لكل صفّ.

    `package.tenant` لا يُلمس هنا: قراءتُه كانت استعلاماً لكل باقة، و
    `can_see_amounts` ثلاثةَ استعلاماتٍ لكل صفّ. القرارُ يُحسب مرّةً في
    `packages_payload`.
    """
    price = None if package.suggested_price is None else f"{package.suggested_price:.2f}"
    row = {
        "id": package.pk,
        "name": package.name,
        "suggested_price": price,
        "services": [office_service_row(item) for item in package.services.all()],
        "created_at": package.created_at,
        "updated_at": package.updated_at,
    }
    return mask_amounts(row, PACKAGE_AMOUNT_KEYS) if masked else row


def package_payload(package, *, user) -> dict:
    """سطرُ باقة — **بتمرير القناع**: `suggested_price` مبلغٌ ولو لم يكن مبلغَ زبون.

    والمبلغُ يُرسَل **نصّاً** كـ`annual_sales` (ردّ الـserializer العشريّ): واجهةٌ
    تقرأ `'1750.00'` لا `1750.0` العائم.
    """
    masked = user is not None and not can_see_amounts(package.tenant, user)
    return _package_row(package, masked=masked)


def packages_payload(tenant, *, user) -> list[dict]:
    """قائمةُ الباقات — **قرارُ القناع مرّةً واحدة**، لا `can_see_amounts` لكل صفّ.

    وكانت `package_payload` تُنادى لكل باقة فتحسب `package.tenant` و
    `can_see_amounts` (استعلاماتِ صلاحياتٍ ثلاثة) لكل صفّ: صفحةٌ بعشر باقات =
    ثلاثون استعلاماً لا واحد.
    """
    masked = user is not None and not can_see_amounts(tenant, user)
    rows = ServicePackage.objects.filter(tenant=tenant).prefetch_related("services")
    return [_package_row(row, masked=masked) for row in rows]


def create_service_package(tenant, *, name, suggested_price=None, service_ids=None) -> ServicePackage:
    clean = (name or "").strip()
    if not clean:
        raise ValidationError({"name": "اسم الباقة مطلوب."})
    services = _services_of_ids(tenant, service_ids)
    with transaction.atomic():
        package = ServicePackage.objects.create(
            tenant=tenant,
            name=clean,
            suggested_price=_clean_suggested_price(suggested_price),
        )
        package.services.set(services)
    return package


def update_service_package(
    package, *, name=None, suggested_price=_UNSET, service_ids=None,
) -> ServicePackage:
    """تعديلُ الباقة — **لا يمسّ خدمةَ زبونٍ واحد**: التطبيقُ نسخٌ لا ربط."""
    changed = []
    if name is not None:
        clean = name.strip()
        if not clean:
            raise ValidationError({"name": "اسم الباقة مطلوب."})
        package.name = clean
        changed.append("name")
    if suggested_price is not _UNSET:
        package.suggested_price = _clean_suggested_price(suggested_price)
        changed.append("suggested_price")
    services = None if service_ids is None else _services_of_ids(package.tenant, service_ids)
    with transaction.atomic():
        if changed:
            package.save(update_fields=[*changed, "updated_at"])
        if services is not None:
            package.services.set(services)
    return package


def delete_service_package(package) -> None:
    """الحذفُ مباحٌ **للباقة وحدها**: قالبٌ لا تاريخَ لزبونٍ فيه."""
    package.delete()
