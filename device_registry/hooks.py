"""جسور `device_registry` إلى `core.hooks` — تُسجَّل عند الإقلاع (`AppConfig.ready`)."""


def imei_validator(value) -> bool:
    from .models import imei_is_valid

    return imei_is_valid(value)


def scan_device_provider(tenant_id, term, limit) -> list:
    from django.db.models import Q

    from .models import SensitiveDevice

    return [
        {
            "id": device.pk,
            "model_name": device.model_name,
            "serial_number": device.serial_number,
            "imei": device.imei,
            "status": device.status,
            "status_display": device.get_status_display(),
            "customer_name": device.customer_name,
            "customer_phone": device.customer_phone,
            "registered_at": (
                device.created_at.isoformat() if device.created_at else None
            ),
        }
        for device in SensitiveDevice.objects
        .filter(tenant_id=tenant_id)
        .filter(Q(serial_number=term) | Q(imei=term))
        .order_by("-created_at")[:limit]
    ]


def register_hooks():
    from core.hooks import register_imei_validator, register_scan_device_provider

    register_imei_validator(imei_validator)
    register_scan_device_provider(scan_device_provider)
