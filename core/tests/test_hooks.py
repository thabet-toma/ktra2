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
        with patch("accounting.services.journal.validate_fiscal_period"), patch(
            "accounting.services.journal.run_tax_period_guards",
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


class MirrorRoleProviderRegistryTest(TestCase):
    def test_non_callable_provider_is_rejected(self):
        from core.hooks import register_mirror_role_provider

        with patch("core.hooks._mirror_role_providers", []):
            with self.assertRaisesRegex(
                TypeError, "mirror role provider must be callable",
            ):
                register_mirror_role_provider("not callable")

    def test_registration_is_idempotent(self):
        from core.hooks import mirror_role_for, register_mirror_role_provider

        def provider(user):
            return "manager"

        with patch("core.hooks._mirror_role_providers", []) as registry:
            register_mirror_role_provider(provider)
            register_mirror_role_provider(provider)
            self.assertEqual(registry, [provider])
            self.assertEqual(mirror_role_for("user"), "manager")

    def test_empty_registry_returns_none(self):
        from core.hooks import mirror_role_for

        with patch("core.hooks._mirror_role_providers", []):
            self.assertIsNone(mirror_role_for("user"))


class NotificationWriterRegistryTest(TestCase):
    def test_non_callable_writer_is_rejected(self):
        from core.hooks import register_notification_writer

        with patch("core.hooks._notification_writers", []):
            with self.assertRaisesRegex(
                TypeError, "notification writer must be callable",
            ):
                register_notification_writer("not callable")

    def test_registration_is_idempotent(self):
        from core.hooks import register_notification_writer, write_notification

        def writer(*, tenant_id, collection, data):
            pass

        with patch("core.hooks._notification_writers", []) as registry:
            register_notification_writer(writer)
            register_notification_writer(writer)
            self.assertEqual(registry, [writer])
            write_notification(tenant_id=7, collection="notifications", data={"x": 1})

    def test_empty_registry_raises_a_clear_runtime_error(self):
        from core.hooks import write_notification

        with patch("core.hooks._notification_writers", []):
            with self.assertRaisesRegex(RuntimeError, "notification writer"):
                write_notification(
                    tenant_id=7, collection="notifications", data={"x": 1},
                )


class ImeiValidatorRegistryTest(TestCase):
    def test_non_callable_validator_is_rejected(self):
        from core.hooks import register_imei_validator

        with patch("core.hooks._imei_validators", []):
            with self.assertRaisesRegex(
                TypeError, "IMEI validator must be callable",
            ):
                register_imei_validator("not callable")

    def test_registration_is_idempotent(self):
        from core.hooks import imei_is_valid, register_imei_validator

        def validator(value):
            return True

        with patch("core.hooks._imei_validators", []) as registry:
            register_imei_validator(validator)
            register_imei_validator(validator)
            self.assertEqual(registry, [validator])
            self.assertTrue(imei_is_valid("356938035643809"))

    def test_empty_registry_returns_false(self):
        from core.hooks import imei_is_valid

        with patch("core.hooks._imei_validators", []):
            self.assertIs(imei_is_valid("356938035643809"), False)


class ScanDeviceProviderRegistryTest(TestCase):
    def test_non_callable_provider_is_rejected(self):
        from core.hooks import register_scan_device_provider

        with patch("core.hooks._scan_device_providers", []):
            with self.assertRaisesRegex(
                TypeError, "scan device provider must be callable",
            ):
                register_scan_device_provider("not callable")

    def test_registration_is_idempotent(self):
        from core.hooks import register_scan_device_provider, scan_devices

        def provider(tenant_id, term, limit):
            return [{"id": 1}]

        with patch("core.hooks._scan_device_providers", []) as registry:
            register_scan_device_provider(provider)
            register_scan_device_provider(provider)
            self.assertEqual(registry, [provider])
            self.assertEqual(scan_devices(7, "SN-1", 5), [{"id": 1}])

    def test_empty_registry_returns_empty_list(self):
        from core.hooks import scan_devices

        with patch("core.hooks._scan_device_providers", []):
            self.assertEqual(scan_devices(7, "SN-1", 5), [])


class NewCompanySeederRegistryTest(TestCase):
    def test_non_callable_seeder_is_rejected(self):
        from core.hooks import register_new_company_seeder

        with patch("core.hooks._new_company_seeders", []):
            with self.assertRaisesRegex(
                TypeError, "new company seeder must be callable",
            ):
                register_new_company_seeder("not callable")

    def test_registration_is_idempotent(self):
        from core.hooks import register_new_company_seeder, run_new_company_seeders

        calls = []

        def seeder(*, tenant, services, account_map):
            calls.append((tenant, services, account_map))

        with patch("core.hooks._new_company_seeders", []):
            register_new_company_seeder(seeder)
            register_new_company_seeder(seeder)
            run_new_company_seeders(
                tenant="t", services=["s"], account_map={"4102": "acc"},
            )
            self.assertEqual(calls, [("t", ["s"], {"4102": "acc"})])

    def test_empty_registry_raises_a_clear_runtime_error(self):
        from core.hooks import run_new_company_seeders

        with patch("core.hooks._new_company_seeders", []):
            with self.assertRaisesRegex(RuntimeError, "new-company seeder"):
                run_new_company_seeders(
                    tenant="t", services=[], account_map={},
                )


class ScanWarrantyProviderRegistryTest(TestCase):
    def test_non_callable_provider_is_rejected(self):
        from core.hooks import register_scan_warranty_provider

        with patch("core.hooks._scan_warranty_providers", []):
            with self.assertRaisesRegex(
                TypeError, "scan warranty provider must be callable",
            ):
                register_scan_warranty_provider("not callable")

    def test_registration_is_idempotent(self):
        from core.hooks import register_scan_warranty_provider, scan_warranty

        def provider(tenant_id, term):
            return {"covered": True, "tenant_id": tenant_id, "term": term}

        with patch("core.hooks._scan_warranty_providers", []) as registry:
            register_scan_warranty_provider(provider)
            register_scan_warranty_provider(provider)
            self.assertEqual(registry, [provider])
            self.assertEqual(
                scan_warranty(7, "SN-1"),
                {"covered": True, "tenant_id": 7, "term": "SN-1"},
            )

    def test_empty_registry_returns_none(self):
        from core.hooks import scan_warranty

        with patch("core.hooks._scan_warranty_providers", []):
            self.assertIsNone(scan_warranty(7, "SN-1"))


class ScanServiceOrderProviderRegistryTest(TestCase):
    def test_non_callable_provider_is_rejected(self):
        from core.hooks import register_scan_service_order_provider

        with patch("core.hooks._scan_service_order_providers", []):
            with self.assertRaisesRegex(
                TypeError, "scan service order provider must be callable",
            ):
                register_scan_service_order_provider("not callable")

    def test_registration_is_idempotent(self):
        from core.hooks import (
            register_scan_service_order_provider,
            scan_service_orders,
        )

        def provider(tenant_id, term, limit):
            return [{"id": 1, "tenant_id": tenant_id, "term": term, "limit": limit}]

        with patch("core.hooks._scan_service_order_providers", []) as registry:
            register_scan_service_order_provider(provider)
            register_scan_service_order_provider(provider)
            self.assertEqual(registry, [provider])
            self.assertEqual(
                scan_service_orders(7, "SN-1", 5),
                [{"id": 1, "tenant_id": 7, "term": "SN-1", "limit": 5}],
            )

    def test_empty_registry_returns_empty_list(self):
        from core.hooks import scan_service_orders

        with patch("core.hooks._scan_service_order_providers", []):
            self.assertEqual(scan_service_orders(7, "SN-1", 5), [])


class SaleEventHookRegistryTest(TestCase):
    def test_non_callable_handler_is_rejected(self):
        from core.hooks import SALE_POSTED, register_sale_event_handler

        with patch("core.hooks._sale_event_handlers", {}):
            with self.assertRaisesRegex(
                TypeError, "sale event handler must be callable",
            ):
                register_sale_event_handler(SALE_POSTED, "not callable")

    def test_registration_is_idempotent(self):
        from core.hooks import (
            SALE_POSTED,
            register_sale_event_handler,
            run_sale_event,
        )

        calls = []

        def handler(invoice):
            calls.append(invoice)

        with patch("core.hooks._sale_event_handlers", {}) as registry:
            register_sale_event_handler(SALE_POSTED, handler)
            register_sale_event_handler(SALE_POSTED, handler)
            self.assertEqual(registry, {SALE_POSTED: [handler]})
            run_sale_event(SALE_POSTED, "invoice")
            self.assertEqual(calls, ["invoice"])

    def test_every_known_event_is_accepted(self):
        from core.hooks import (
            SALE_CANCELLED,
            SALE_POSTED,
            SALE_RETURN_POSTED,
            SALE_RETURN_UNPOSTED,
            SALE_UNPOSTED,
            register_sale_event_handler,
        )

        events = (
            SALE_POSTED, SALE_RETURN_POSTED, SALE_CANCELLED,
            SALE_UNPOSTED, SALE_RETURN_UNPOSTED,
        )

        def handler(invoice):
            pass

        with patch("core.hooks._sale_event_handlers", {}) as registry:
            for event in events:
                register_sale_event_handler(event, handler)
            self.assertEqual(set(registry), set(events))

    def test_unknown_event_is_rejected_at_registration_and_dispatch(self):
        from core.hooks import register_sale_event_handler, run_sale_event

        with patch("core.hooks._sale_event_handlers", {}):
            with self.assertRaisesRegex(ValueError, "unknown sale event"):
                register_sale_event_handler("not_an_event", lambda invoice: None)
            with self.assertRaisesRegex(ValueError, "unknown sale event"):
                run_sale_event("not_an_event", object())

    def test_empty_registry_is_a_noop(self):
        from core.hooks import SALE_POSTED, run_sale_event

        with patch("core.hooks._sale_event_handlers", {}):
            self.assertIsNone(run_sale_event(SALE_POSTED, object()))

    def test_handler_exception_propagates(self):
        from core.hooks import (
            SALE_POSTED,
            register_sale_event_handler,
            run_sale_event,
        )

        def handler(invoice):
            raise ValidationError("فشل إنشاء البطاقة")

        with patch("core.hooks._sale_event_handlers", {}):
            register_sale_event_handler(SALE_POSTED, handler)
            with self.assertRaisesMessage(ValidationError, "فشل إنشاء البطاقة"):
                run_sale_event(SALE_POSTED, object())
