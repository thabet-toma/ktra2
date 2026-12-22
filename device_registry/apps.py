from django.apps import AppConfig


class DeviceRegistryConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "device_registry"
    verbose_name = "تسجيل وتتبع الأجهزة الحساسة"

    def ready(self):
        """التحام واحد: مدقّق IMEI ومزوّد بحث الأجهزة."""
        from device_registry.hooks import register_hooks

        register_hooks()
