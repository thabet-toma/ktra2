from django.test import TestCase

from core.hooks import (
    SALE_CANCELLED,
    SALE_POSTED,
    SALE_RETURN_POSTED,
    SALE_RETURN_UNPOSTED,
    SALE_UNPOSTED,
    _sale_event_handlers,
    _scan_service_order_providers,
    _scan_warranty_providers,
)


class StartupHookRegistrationTest(TestCase):
    def test_after_sales_registers_its_hooks_at_startup(self):
        from after_sales import hooks, services

        self.assertIn(hooks.scan_warranty_provider, _scan_warranty_providers)
        self.assertIn(
            hooks.scan_service_order_provider, _scan_service_order_providers,
        )
        self.assertIn(services.create_auto_warranty_cards, _sale_event_handlers[SALE_POSTED])
        self.assertIn(
            services.on_sales_return_posted, _sale_event_handlers[SALE_RETURN_POSTED],
        )
        self.assertIn(services.on_sale_cancelled, _sale_event_handlers[SALE_CANCELLED])
        self.assertIn(services.on_sale_unposted, _sale_event_handlers[SALE_UNPOSTED])
        self.assertIn(
            services.on_sales_return_unposted,
            _sale_event_handlers[SALE_RETURN_UNPOSTED],
        )
