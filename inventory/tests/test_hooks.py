from django.test import TestCase

from core.hooks import _new_company_seeders
from inventory.hooks import seed_new_company


class StartupHookRegistrationTest(TestCase):
    def test_inventory_registers_the_new_company_seeder_at_startup(self):
        self.assertIn(seed_new_company, _new_company_seeders)
