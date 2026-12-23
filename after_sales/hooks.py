"""جسور `after_sales` إلى `core.hooks` — تُسجَّل عند الإقلاع (`AppConfig.ready`).

- مزوّد فرض الرقم التسلسلي: يُنادى من `inventory.serials` (`effective_serial_mode`، #233).
- امتداد سطر فاتورة الشراء `manufacturer_warranty`: تقرؤه وتكتبه `logistics`
  عبر `core.hooks` دون أن تعرف اسمه (#235).
- مزوّدا المسح (تغطية الكفالة وسجلّ الصيانات): يناديهما `core.scan` بعد فحص
  `scope` وصلاحية الوحدة، فلا يكرّران فحص الترخيص.
- معالجات أحداث فاتورة البيع الخمسة: دوالّ `after_sales/services.py` نفسها،
  يناديها `sales` عبر `core.hooks` (`run_sale_event`) في موضع النداء نفسه.

فحص الترخيص أول سطر في مزوّدي الرقم التسلسلي والشراء، ويبقى داخل كل معالج
حدثٍ كما كان — على نمط `accountant_portal.guards.tax_period_lock_guard`.
و`on_sale_unposted` يفحص بطاقة الاستبدال قبله عمداً: البطاقة قائمةٌ ولو
أُطفئت الوحدة.
"""


def serial_requirement_provider(tenant_id, product_ids) -> dict:
    from core.modules import module_enabled

    if not module_enabled(tenant_id, "after_sales"):
        return {}

    from .models import WarrantyPolicy

    return {
        product_id: "المنتج مكفول بسياسة كفالة «برقم تسلسلي» — إدخال الرقم إجباري عند البيع."
        for product_id in WarrantyPolicy.objects.filter(
            tenant_id=tenant_id,
            product_id__in=list(product_ids),
            method=WarrantyPolicy.METHOD_SERIAL,
        ).values_list("product_id", flat=True)
    }


def purchase_line_warranty_read(tenant_id, items) -> dict:
    """`{item_id: كفالة السطر}` بنداءٍ واحدٍ للفاتورة — الوحدة المطفأة تقرأ فارغاً."""
    from core.modules import module_enabled

    if not module_enabled(tenant_id, "after_sales"):
        return {}

    from .models import PurchaseLineWarranty

    return {
        row.purchase_item_id: {
            "manufacturer_warrantor": row.manufacturer_warrantor_id,
            "manufacturer_months": row.manufacturer_months,
            "supplier_months": row.supplier_months,
        }
        for row in PurchaseLineWarranty.objects.filter(
            tenant_id=tenant_id, purchase_item_id__in=[item.pk for item in items],
        )
    }


def purchase_line_warranty_write(tenant_id, item, payload, user) -> None:
    """يحفظ كفالة السطر داخل معاملة حفظ الفاتورة؛ الخطأ يُسقط الحفظ كلَّه.

    الوحدة المطفأة تُهمل الحمولة بصمت — لا صفَّ يُكتب في جدولٍ لا تراه الشركة.
    """
    from django.core.exceptions import ValidationError as DjangoValidationError
    from rest_framework import serializers

    from core.modules import module_enabled

    if not module_enabled(tenant_id, "after_sales"):
        return

    from .services import purchase_line_label, save_purchase_line_warranty

    try:
        save_purchase_line_warranty(
            tenant_id, item, payload, user, purchase_line_label(item),
        )
    except DjangoValidationError as error:
        raise serializers.ValidationError({"items": error.messages}) from error


def scan_warranty_provider(tenant_id, term) -> dict:
    """تغطية الكفالة بالرقم — الشكل نفسه الذي يستهلكه `core.scan`."""
    from .services import warranty_coverage

    coverage = warranty_coverage(tenant_id, term)
    # `unit` داخل التغطية يكرّر ما في البطاقة أصلاً — نُسقطه كي لا يحمل الردّ
    # رقمَي «العميل» من مصدرين قد يتباعدان على الشاشة.
    return {
        "covered": coverage["covered"],
        "repair_covered": coverage["repair_covered"],
        "supplier_covered": coverage.get("supplier_covered", False),
        "cards": coverage["cards"],
        "replaced_by": coverage["replaced_by"],
    }


def scan_service_order_provider(tenant_id, term, limit) -> list:
    """آخر أوامر الصيانة للرقم — بالترتيب والحدّ وفلتر الشركة كما في `core.scan`."""
    from .models import ServiceOrder

    return [
        {
            "id": order.pk,
            "order_number": order.order_number,
            "order_date": order.order_date.isoformat() if order.order_date else None,
            "status": order.status,
            "status_display": order.get_status_display(),
            "complaint": (order.complaint or "")[:200],
        }
        for order in ServiceOrder.objects
        .filter(tenant_id=tenant_id, serial=term)
        .order_by("-order_date", "-id")[:limit]
    ]


def register_hooks():
    from core.hooks import (
        SALE_CANCELLED,
        SALE_POSTED,
        SALE_RETURN_POSTED,
        SALE_RETURN_UNPOSTED,
        SALE_UNPOSTED,
        register_purchase_line_extension,
        register_sale_event_handler,
        register_scan_service_order_provider,
        register_scan_warranty_provider,
        register_serial_requirement,
    )

    from .services import (
        create_auto_warranty_cards,
        on_sale_cancelled,
        on_sale_unposted,
        on_sales_return_posted,
        on_sales_return_unposted,
    )

    register_serial_requirement(serial_requirement_provider)
    register_purchase_line_extension(
        "manufacturer_warranty", purchase_line_warranty_read, purchase_line_warranty_write,
    )
    register_scan_warranty_provider(scan_warranty_provider)
    register_scan_service_order_provider(scan_service_order_provider)
    register_sale_event_handler(SALE_POSTED, create_auto_warranty_cards)
    register_sale_event_handler(SALE_RETURN_POSTED, on_sales_return_posted)
    register_sale_event_handler(SALE_CANCELLED, on_sale_cancelled)
    register_sale_event_handler(SALE_UNPOSTED, on_sale_unposted)
    register_sale_event_handler(SALE_RETURN_UNPOSTED, on_sales_return_unposted)
