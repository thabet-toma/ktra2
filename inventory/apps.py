from django.apps import AppConfig

class InventoryConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'inventory'

    def ready(self):
        """التحام واحد: باذر الشركة الجديدة."""
        from inventory.hooks import register_hooks

        register_hooks()
