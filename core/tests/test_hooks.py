from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase

from accounting.models import JournalHeader
from accounting.services import post_journal
from core.hooks import register_tax_period_guard, run_tax_period_guards


class TaxPeriodHookRegistryTest(TestCase):
    def test_empty_registry_is_a_zero_query_noop(self):
        with patch("core.hooks._tax_period_guards", []):
            with self.assertNumQueries(0):
                run_tax_period_guards(7, "2026-08-01")

    def test_registration_is_idempotent(self):
        calls = []

        def guard(tenant_id, transaction_date):
            calls.append((tenant_id, transaction_date))

        with patch("core.hooks._tax_period_guards", []):
            register_tax_period_guard(guard)
            register_tax_period_guard(guard)
            run_tax_period_guards(7, "2026-08-01")

        self.assertEqual(calls, [(7, "2026-08-01")])

    def test_post_journal_runs_guard_before_creating_a_journal(self):
        with patch("accounting.services.validate_fiscal_period"), patch(
            "accounting.services.run_tax_period_guards",
            side_effect=ValidationError("الفترة مقفلة"),
        ) as guard:
            with self.assertRaisesMessage(ValidationError, "الفترة مقفلة"):
                post_journal(
                    tenant_id=77,
                    transaction_date="2026-08-01",
                    reference_type="TEST",
                    reference_id=1,
                    description="اختبار الحارس",
                    lines_data=[],
                )

        guard.assert_called_once_with(77, "2026-08-01")
        self.assertFalse(JournalHeader.objects.exists())


class PurchaseLineCostProviderTest(TestCase):
    """`inventory` يسأل عن تكلفة بنود الفاتورة الدولية عبر السجل لا باستيراد `logistics`."""

    def test_logistics_registers_posted_goods_line_costs_at_startup(self):
        from core.hooks import _purchase_line_cost_providers
        from logistics.services import posted_goods_line_costs

        self.assertIn(posted_goods_line_costs, _purchase_line_cost_providers)

    def test_first_non_none_answer_wins_and_empty_registry_is_none(self):
        from core.hooks import purchase_line_costs, register_purchase_line_cost_provider

        with patch("core.hooks._purchase_line_cost_providers", []):
            self.assertIsNone(purchase_line_costs(object()))
            register_purchase_line_cost_provider(lambda invoice: None)
            register_purchase_line_cost_provider(lambda invoice: {1: 5})
            self.assertEqual(purchase_line_costs(object()), {1: 5})


class ImportJourneyEnricherRegistryTest(TestCase):
    """سجلّ إثراء ملخّص رحلة الاستيراد — يصل `import_file` بـ`logistics` بلا استيراد معاكس."""

    def test_non_callable_enricher_is_rejected(self):
        from core.hooks import register_import_journey_enricher

        with patch("core.hooks._import_journey_enrichers", []):
            with self.assertRaises(TypeError):
                register_import_journey_enricher("not callable")

    def test_registration_is_idempotent(self):
        from core.hooks import (
            register_import_journey_enricher,
            run_import_journey_enrichers,
        )

        calls = []

        def enricher(summary, tenant):
            calls.append((summary, tenant))

        summary = {"deals": {"rows": []}, "shipments": []}
        with patch("core.hooks._import_journey_enrichers", []):
            register_import_journey_enricher(enricher)
            register_import_journey_enricher(enricher)
            run_import_journey_enrichers(summary, "tenant")

        self.assertEqual(calls, [(summary, "tenant")])

    def test_empty_registry_leaves_summary_unchanged(self):
        from core.hooks import run_import_journey_enrichers

        summary = {
            "deals": {"rows": [{"id": 1, "shipment_id": None}]},
            "shipments": [{"id": 2}],
        }
        expected = {
            "deals": {"rows": [{"id": 1, "shipment_id": None}]},
            "shipments": [{"id": 2}],
        }
        with patch("core.hooks._import_journey_enrichers", []):
            with self.assertNumQueries(0):
                run_import_journey_enrichers(summary, None)
        self.assertEqual(summary, expected)
