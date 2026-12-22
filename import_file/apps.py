from django.apps import AppConfig


class ImportFileConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "import_file"
    verbose_name = "ملف الاستيراد"

    def ready(self):
        """التحام واحد: تسجيل مُثري ملخّص رحلة الاستيراد عند الإقلاع."""
        from import_file.hooks import register_hooks

        register_hooks()
