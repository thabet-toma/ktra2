from django.test import TestCase

from core.hooks import _imei_validators, _scan_device_providers
from device_registry.hooks import imei_validator, scan_device_provider


class StartupHookRegistrationTest(TestCase):
    def test_device_registry_registers_its_hooks_at_startup(self):
        self.assertIn(imei_validator, _imei_validators)
        self.assertIn(scan_device_provider, _scan_device_providers)
