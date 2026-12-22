from django.test import TestCase

from bridge.hooks import mirror_role_provider, write_notification
from core.hooks import _mirror_role_providers, _notification_writers


class StartupHookRegistrationTest(TestCase):
    def test_bridge_registers_its_hooks_at_startup(self):
        self.assertIn(mirror_role_provider, _mirror_role_providers)
        self.assertIn(write_notification, _notification_writers)
