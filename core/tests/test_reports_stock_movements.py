"""تقرير «حركة المخزون» — تسمية أنواع المستندات بالعربية وفلتر نوع المستند."""
from decimal import Decimal

from django.contrib.auth.models import User
from rest_framework.test import APITestCase

from inventory.models import Product, Warehouse
from inventory.services import record_stock_movement
from partners.models import Partner
from tenants.services import create_company


class StockMovementsReportTest(APITestCase):
    """ثلاث حركات للشركة + حركة لشركة أخرى عبر record_stock_movement."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="sm-reporter", password="x")
        cls.other_user = User.objects.create_user(username="sm-outsider", password="x")
        cls.tenant = create_company("شركة الحركات", cls.user)
        cls.other_tenant = create_company("شركة حركات الجوار", cls.other_user)
        cls.main = Warehouse.objects.get(tenant=cls.tenant, is_default=True)
        cls.other_main = Warehouse.objects.get(tenant=cls.other_tenant, is_default=True)

        cls.supplier = Partner.objects.create(
            tenant=cls.tenant, name="مورد الحركات", partner_type="Supplier",
        )
        cls.customer = Partner.objects.create(
            tenant=cls.tenant, name="زبون الحركات", partner_type="Customer",
        )
        cls.product = Product.objects.create(
            tenant=cls.tenant, sku="SM-1", name_ar="إطار قياس 16", brand="ميشلان",
            quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"),
        )

        # 1) شراء يوفّر الرصيد أولاً (10 وحدات)
        record_stock_movement(
            product=cls.product,
            movement_type="IN",
            quantity=Decimal("10"),
            unit_cost=Decimal("50"),
            reference_type="PURCHASE_INVOICE",
            reference_id=101,
            partner=cls.supplier,
            movement_date="2026-06-10",
            tenant=cls.tenant,
            warehouse=cls.main,
        )
        # 2) مرتجع إرسالية (GRR)
        record_stock_movement(
            product=cls.product,
            movement_type="RETURN_OUT",
            quantity=Decimal("2"),
            unit_cost=Decimal("50"),
            reference_type="GOODS_RETURN",
            reference_id=12,
            partner=cls.supplier,
            movement_date="2026-06-12",
            tenant=cls.tenant,
            warehouse=cls.main,
        )
        # 3) بيع
        record_stock_movement(
            product=cls.product,
            movement_type="OUT",
            quantity=Decimal("1"),
            unit_cost=Decimal("50"),
            reference_type="SALE",
            reference_id=201,
            partner=cls.customer,
            movement_date="2026-06-14",
            tenant=cls.tenant,
            warehouse=cls.main,
        )

        # شركة أخرى: توريد ثم مرتجع إرسالية
        other_supplier = Partner.objects.create(
            tenant=cls.other_tenant, name="مورد الجوار", partner_type="Supplier",
        )
        other_product = Product.objects.create(
            tenant=cls.other_tenant, sku="SM-OTH", name_ar="منتج الجوار",
            quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"),
        )
        record_stock_movement(
            product=other_product,
            movement_type="IN",
            quantity=Decimal("5"),
            unit_cost=Decimal("30"),
            reference_type="PURCHASE_INVOICE",
            reference_id=901,
            partner=other_supplier,
            movement_date="2026-06-11",
            tenant=cls.other_tenant,
            warehouse=cls.other_main,
        )
        record_stock_movement(
            product=other_product,
            movement_type="RETURN_OUT",
            quantity=Decimal("1"),
            unit_cost=Decimal("30"),
            reference_type="GOODS_RETURN",
            reference_id=999,
            partner=other_supplier,
            movement_date="2026-06-13",
            tenant=cls.other_tenant,
            warehouse=cls.other_main,
        )

    def setUp(self):
        self.client.force_authenticate(user=self.user)

    def _headers(self):
        return {"HTTP_X_TENANT_ID": str(self.tenant.TenantID)}

    def _params(self, **over):
        params = {"from": "2026-01-01", "to": "2026-12-31"}
        params.update(over)
        return params

    def _run(self, **over):
        res = self.client.get(
            "/api/reports/stock-movements/", self._params(**over), **self._headers(),
        )
        self.assertEqual(res.status_code, 200, res.content)
        return res.data

    def test_goods_return_movement_is_labelled_in_arabic(self):
        data = self._run()
        refs = [r["reference"] for r in data["rows"]]
        self.assertIn("مرتجع إرسالية #12", refs)

    def test_legacy_purchase_return_movement_is_labelled(self):
        record_stock_movement(
            product=self.product,
            movement_type="RETURN_OUT",
            quantity=Decimal("1"),
            unit_cost=Decimal("50"),
            reference_type="PURCHASE_RETURN",
            reference_id=15,
            partner=self.supplier,
            movement_date="2026-06-15",
            tenant=self.tenant,
            warehouse=self.main,
        )
        data = self._run()
        refs = [r["reference"] for r in data["rows"]]
        self.assertIn("مرتجع شراء قديم مجمّع #15", refs)

    def test_reference_type_filter_keeps_only_that_type(self):
        unfiltered = self._run()
        self.assertEqual(len(unfiltered["rows"]), 3)

        filtered = self._run(reference_type="GOODS_RETURN")
        self.assertEqual(len(filtered["rows"]), 1)
        self.assertEqual(filtered["rows"][0]["reference"], "مرتجع إرسالية #12")

    def test_unknown_reference_type_is_ignored(self):
        data = self._run(reference_type="NOPE")
        self.assertEqual(len(data["rows"]), 3)

    def test_spec_declares_reference_type_filter(self):
        from core.reports import REPORTS

        spec = REPORTS["stock-movements"]
        ref_filter = next(
            (f for f in spec.filters if f.key == "reference_type"), None,
        )
        self.assertIsNotNone(ref_filter)
        self.assertEqual(ref_filter.kind, "select")
        self.assertEqual(ref_filter.options[0], ("", "الكل"))
        self.assertIn(("GOODS_RETURN", "مرتجع إرسالية"), ref_filter.options)
        self.assertIn(
            ("PURCHASE_RETURN", "مرتجع شراء قديم مجمّع"), ref_filter.options,
        )

    def test_foreign_tenant_movement_never_appears(self):
        for params in ({}, {"reference_type": "GOODS_RETURN"}):
            data = self._run(**params)
            skus = {r["sku"] for r in data["rows"]}
            refs = {r["reference"] for r in data["rows"]}
            self.assertNotIn("SM-OTH", skus)
            self.assertFalse(any("999" in ref for ref in refs), refs)

    def test_drill_label_for_legacy_return(self):
        record_stock_movement(
            product=self.product,
            movement_type="RETURN_OUT",
            quantity=Decimal("1"),
            unit_cost=Decimal("50"),
            reference_type="PURCHASE_RETURN",
            reference_id=15,
            partner=self.supplier,
            movement_date="2026-06-15",
            tenant=self.tenant,
            warehouse=self.main,
        )
        dim_res = self.client.get(
            "/api/reports/stock-by-dimension/",
            self._params(group_by="supplier"),
            **self._headers(),
        )
        self.assertEqual(dim_res.status_code, 200, dim_res.content)
        row = next(
            r for r in dim_res.data["rows"] if r["dim_label"] == "مورد الحركات"
        )
        drill_res = self.client.get(
            "/api/reports/stock-by-dimension/drill/",
            self._params(
                group_by="supplier",
                dim_key=row["dim_key"],
                row_product=row["row_product"],
            ),
            **self._headers(),
        )
        self.assertEqual(drill_res.status_code, 200, drill_res.content)
        docs = [r["document"] for r in drill_res.data["rows"]]
        self.assertIn("مرتجع شراء قديم مجمّع #15", docs)
