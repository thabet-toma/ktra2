"""أمر بذر بيانات الحمل يُكتشف من `load_tests` ويبقى حصره الصارم قبل أي كتابة."""
from django.core.management import call_command, get_commands
from django.core.management.base import CommandError
from django.test import TestCase

from tenants.models import Tenant


class SeedLoadTestCommandTest(TestCase):
    def test_command_is_discovered_from_load_tests(self):
        self.assertEqual(get_commands().get("seed_load_test_data"), "load_tests")

    def test_refuses_without_ack_flag_and_writes_no_company(self):
        before = Tenant.objects.count()

        with self.assertRaisesMessage(CommandError, "--i-know-what-im-doing"):
            call_command("seed_load_test_data", password="loadtest-pass")

        self.assertEqual(Tenant.objects.count(), before)
        self.assertFalse(
            Tenant.objects.filter(CompanyName__startswith="LOADTEST").exists()
        )
