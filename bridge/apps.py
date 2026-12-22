from django.apps import AppConfig


class BridgeConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'bridge'

    def ready(self):
        """التحام واحد: دور المرآة وكتابة إشعارات الموارد البشرية."""
        from bridge.hooks import register_hooks

        register_hooks()
