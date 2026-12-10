"""تقارير مرتجعات الشراء: نوع المرتجع وفاتورته الأصلية، وتقرير مرتجعات الإرسالية.

الحالة قبل التقريرين: `purchase-returns` كان نسخةً من `purchase-invoices`
بالأعمدة نفسها بلا نوعٍ ولا أصل، و`GoodsReturn` لم يكن له تقريرٌ إطلاقاً.
"""
from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APITestCase

from core.reports import REPORTS, run_report
from inventory.models import Product
from logistics.models import (
    GoodsReceipt,
    GoodsReturn,
    GoodsReturnLine,
    PurchaseInvoice,
)
from partners.models import Partner
from tenants.models import Currency, UserCompanyMembership
from tenants.services import create_company


class PurchaseReturnReportsTest(APITestCase):
    """شركةٌ بمرتجعَي فاتورة + مرتجعات إرسالية بحالاتٍ وأطرافٍ مختلفة."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="pret-reporter", password="x")
        cls.outsider = User.objects.create_user(username="pret-outsider", password="x")
        cls.unprivileged = User.objects.create_user(username="pret-unprivileged", password="x")
        cls.tenant = create_company("شركة تقارير المرتجعات", cls.user)
        cls.other_tenant = create_company("شركة مرتجعات الجوار", cls.outsider)
        # دورٌ بلا `purchase.invoice.view` — لا مستعرض (يملك القراءة أصلاً).
        UserCompanyMembership.objects.create(
            user=cls.unprivileged, tenant=cls.tenant, role="ess",
        )
        cls.currency, _ = Currency.objects.get_or_create(
            Code="PRT", defaults={"Name": "مرتجع", "Symbol": "ر"},
        )
        cls.supplier = Partner.objects.create(
            tenant=cls.tenant, name="مورد المرتجعات", partner_type="Supplier",
        )
        cls.other_supplier = Partner.objects.create(
            tenant=cls.tenant, name="مورد آخر", partner_type="Supplier",
        )
        cls.product = Product.objects.create(
            tenant=cls.tenant, sku="PRT-1", name_ar="منتج المرتجع",
        )

        cls.original = PurchaseInvoice.objects.create(
            tenant=cls.tenant, invoice_number="PI-ORIG-1", partner=cls.supplier,
            currency=cls.currency, invoice_date=date(2026, 5, 1),
            supplier_invoice_number="SUP-77", is_posted=True,
        )
        cls.receipt = GoodsReceipt.objects.create(
            tenant=cls.tenant, receipt_number="GRN-1", invoice=cls.original,
            partner=cls.supplier, receipt_date=date(2026, 5, 2),
        )

        # مرتجع فاتورة + مرتجع قديم مجمّع، كلاهما بأصل.
        cls.invoice_return = PurchaseInvoice.objects.create(
            tenant=cls.tenant, invoice_number="PRET-INV-1", partner=cls.supplier,
            currency=cls.currency, invoice_date=date(2026, 6, 2),
            is_posted=True, is_return=True,
            return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
            original_invoice=cls.original,
        )
        cls.legacy_return = PurchaseInvoice.objects.create(
            tenant=cls.tenant, invoice_number="PRET-LEG-1", partner=cls.supplier,
            currency=cls.currency, invoice_date=date(2026, 6, 3),
            is_posted=True, is_return=True, original_invoice=cls.original,
        )

        cls.posted_grr = cls._grr(
            "GRR-1", date(2026, 6, 10), partner=cls.supplier,
            invoice=cls.original, receipt=cls.receipt,
            lines=((2, "10"), (3, "7.50")),
        )
        # بلا طرفٍ مباشر — مورده من فاتورته.
        cls.no_partner_grr = cls._grr(
            "GRR-NOPARTNER", date(2026, 6, 12),
            invoice=cls.original, lines=((1, "4"),),
        )
        cls.other_supplier_grr = cls._grr(
            "GRR-OTHER-SUPPLIER", date(2026, 6, 12),
            partner=cls.other_supplier, lines=((1, "9"),),
        )
        cls._grr(
            "GRR-DRAFT", date(2026, 6, 11), partner=cls.supplier,
            lines=((1, "100"),), status=GoodsReturn.STATUS_DRAFT,
        )
        cls._grr(
            "GRR-VOID", date(2026, 6, 11), partner=cls.supplier,
            lines=((1, "100"),), status=GoodsReturn.STATUS_VOID,
        )
        cls._grr(
            "GRR-OLD", date(2025, 12, 31), partner=cls.supplier,
            lines=((1, "100"),),
        )
        # كلفة استلامٍ فارغة (D3): تُحسب صفراً لا `None`. خارج 2026 عمداً كي
        # لا تُغيّر إجماليات الاختبارات الأخرى؛ يُستعلم عنها بفترتها.
        cls._grr(
            "GRR-NULL-COST", date(2024, 1, 15), partner=cls.supplier,
            lines=((2, None),),
        )

        # شركة أخرى: مرتجع إرسالية مرحّل لا يجوز أن يظهر هنا.
        cls.foreign_product = Product.objects.create(
            tenant=cls.other_tenant, sku="PRT-OTH", name_ar="منتج الجوار",
        )
        cls._grr(
            "GRR-FOREIGN", date(2026, 6, 13),
            partner=Partner.objects.create(
                tenant=cls.other_tenant, name="مورد الجوار", partner_type="Supplier",
            ),
            tenant=cls.other_tenant, product=cls.foreign_product,
            lines=((1, "2"),),
        )

    @classmethod
    def _grr(
        cls, number, return_date, *, lines, tenant=None, product=None,
        partner=None, invoice=None, receipt=None,
        status=GoodsReturn.STATUS_POSTED,
    ):
        tenant = tenant or cls.tenant
        product = product or cls.product
        gr = GoodsReturn.objects.create(
            tenant=tenant, return_number=number, return_date=return_date,
            partner=partner, invoice=invoice, receipt=receipt, status=status,
        )
        for quantity, cost in lines:
            GoodsReturnLine.objects.create(
                tenant=tenant, goods_return=gr, product=product,
                quantity=Decimal(quantity),
                clearing_unit_cost=Decimal(cost) if cost is not None else None,
            )
        return gr

    def setUp(self):
        self.client.force_authenticate(user=self.user)

    def _headers(self):
        return {"HTTP_X_TENANT_ID": str(self.tenant.TenantID)}

    def _params(self, **over):
        params = {"from": "2026-01-01", "to": "2026-12-31"}
        params.update(over)
        return params

    def _run(self, key, **over):
        res = self.client.get(
            f"/api/reports/{key}/", self._params(**over), **self._headers(),
        )
        self.assertEqual(res.status_code, 200, res.content)
        return res.data

    @staticmethod
    def _numbers(data):
        return [r["invoice_number"] for r in data["rows"]]

    # ── 1) مرتجعات الشراء: النوع والفاتورة الأصلية ────────────────────
    def test_purchase_returns_name_their_kind_and_original_invoice(self):
        """يفشل قبل الإصلاح: المفتاحان `return_type` و`original_invoice_number` غائبان."""
        data = self._run("purchase-returns")
        rows = {r["invoice_number"]: r for r in data["rows"]}
        self.assertEqual(rows["PRET-INV-1"]["return_type"], "مرتجع فاتورة")
        self.assertEqual(rows["PRET-INV-1"]["original_invoice_number"], "PI-ORIG-1")
        self.assertEqual(rows["PRET-LEG-1"]["return_type"], "مرتجع قديم مجمّع")
        self.assertEqual(rows["PRET-LEG-1"]["original_invoice_number"], "PI-ORIG-1")

    def test_purchase_returns_spec_declares_return_columns_and_filter(self):
        """الشاشة ترسم من `spec.columns`، فيُفحص الإعلان لا مفاتيح الصفوف وحدها."""
        spec = REPORTS["purchase-returns"]
        self.assertEqual(
            [c.key for c in spec.columns[:3]],
            ["invoice_number", "return_type", "original_invoice_number"],
        )
        return_mode = next(f for f in spec.filters if f.key == "return_mode")
        self.assertEqual(return_mode.kind, "select")
        self.assertEqual(return_mode.label, "نوع المرتجع")
        self.assertEqual(
            return_mode.options,
            (("", "الكل"), *PurchaseInvoice.RETURN_MODE_CHOICES),
        )

    # ── 2) فلتر نوع المرتجع ───────────────────────────────────────────
    def test_return_mode_filter_selects_one_kind_and_ignores_unknown(self):
        """يفشل قبل الإصلاح في حالتَي التصفية: الفلتر غير موجود فيعود الاثنان."""
        invoices = self._numbers(self._run("purchase-returns", return_mode="invoice"))
        self.assertEqual(invoices, ["PRET-INV-1"])

        legacy = self._numbers(
            self._run("purchase-returns", return_mode="legacy_combined"),
        )
        self.assertEqual(legacy, ["PRET-LEG-1"])

        unknown = self._numbers(self._run("purchase-returns", return_mode="bogus"))
        self.assertEqual(unknown, ["PRET-INV-1", "PRET-LEG-1"])

    # ── 3) حارس انحدار: تقرير الفواتير لا يتغيّر ─────────────────────
    def test_purchase_invoices_report_is_untouched(self):
        """يمرّ قبل الإصلاح — حارس انحدار لا اختبارٌ جديد."""
        spec = REPORTS["purchase-invoices"]
        column_keys = {c.key for c in spec.columns}
        self.assertNotIn("return_type", column_keys)
        self.assertNotIn("original_invoice_number", column_keys)
        self.assertNotIn("return_mode", {f.key for f in spec.filters})

        for row in self._run("purchase-invoices")["rows"]:
            self.assertNotIn("return_type", row)
            self.assertNotIn("original_invoice_number", row)

    # ── 4) تقرير مرتجعات الإرسالية: الأرقام والحالات ─────────────────
    def test_goods_returns_row_totals_and_excluded_statuses(self):
        """يفشل قبل الإصلاح: التقرير غير مسجّل أصلاً."""
        data = self._run("goods-returns")
        row = next(r for r in data["rows"] if r["return_number"] == "GRR-1")
        self.assertEqual(row["lines_count"], 2)
        self.assertEqual(Decimal(row["total_quantity"]), Decimal("5"))
        self.assertEqual(Decimal(row["cost_total"]), Decimal("42.50"))
        self.assertEqual(row["invoice_number"], "PI-ORIG-1")
        self.assertEqual(row["supplier_invoice_number"], "SUP-77")
        self.assertEqual(row["receipt_number"], "GRN-1")

        numbers = {r["return_number"] for r in data["rows"]}
        self.assertNotIn("GRR-DRAFT", numbers)
        self.assertNotIn("GRR-VOID", numbers)

    def test_goods_returns_empty_clearing_cost_is_zero_not_none(self):
        """كلفة الاستلام الفارغة صفرٌ — والكمية وعدد البنود يُحسبان معها."""
        data = self._run(
            "goods-returns", **{"from": "2024-01-01", "to": "2024-12-31"},
        )
        row = next(
            r for r in data["rows"] if r["return_number"] == "GRR-NULL-COST"
        )
        self.assertEqual(row["lines_count"], 1)
        self.assertEqual(Decimal(row["total_quantity"]), Decimal("2"))
        self.assertEqual(Decimal(row["cost_total"]), Decimal("0"))
        self.assertIsInstance(row["cost_total"], str)
        self.assertNotEqual(row["cost_total"], "None")
        self.assertEqual(Decimal(data["totals"]["cost_total"]), Decimal("0"))

    # ── 5) العزل وفلترا المورد والتاريخ ──────────────────────────────
    def test_goods_returns_isolation_and_partner_and_date_filters(self):
        numbers = {r["return_number"] for r in self._run("goods-returns")["rows"]}
        self.assertNotIn("GRR-FOREIGN", numbers)

        filtered = self._run("goods-returns", partner=self.supplier.id)
        filtered_numbers = {r["return_number"] for r in filtered["rows"]}
        self.assertIn("GRR-1", filtered_numbers)
        self.assertIn("GRR-NOPARTNER", filtered_numbers)
        self.assertNotIn("GRR-OTHER-SUPPLIER", filtered_numbers)
        no_partner = next(
            r for r in filtered["rows"] if r["return_number"] == "GRR-NOPARTNER"
        )
        self.assertEqual(no_partner["partner_name"], "مورد المرتجعات")

        in_june_after_post = self._run(
            "goods-returns", **{"from": "2026-06-11", "to": "2026-06-30"},
        )
        june_numbers = {r["return_number"] for r in in_june_after_post["rows"]}
        self.assertEqual(
            june_numbers, {"GRR-NOPARTNER", "GRR-OTHER-SUPPLIER"},
        )

        last_year = self._run(
            "goods-returns", **{"from": "2025-01-01", "to": "2025-12-31"},
        )
        self.assertEqual(
            [r["return_number"] for r in last_year["rows"]], ["GRR-OLD"],
        )

    # ── 6) التسجيل والصلاحية ────────────────────────────────────────
    def test_goods_returns_spec_and_permission(self):
        spec = REPORTS["goods-returns"]
        self.assertEqual(spec.category, "purchases")
        self.assertEqual(spec.permission, "purchase.invoice.view")
        self.assertEqual(
            [f.key for f in spec.filters],
            ["from", "to", "partner"],
        )

        self.client.force_authenticate(user=self.unprivileged)
        res = self.client.get(
            "/api/reports/goods-returns/", self._params(), **self._headers(),
        )
        self.assertEqual(res.status_code, 403, res.content)

    # ── 7) عدد الاستعلامات ثابت ────────────────────────────────────
    def test_goods_returns_query_count_is_constant(self):
        params = self._params()
        with self.assertNumQueries(1):
            run_report("goods-returns", self.tenant.TenantID, params)

        for index in range(2):
            self._grr(
                f"GRR-EXTRA-{index}", date(2026, 7, index + 1),
                partner=self.supplier, lines=((1, "5"),),
            )
        with self.assertNumQueries(1):
            run_report("goods-returns", self.tenant.TenantID, params)

    def test_purchase_returns_query_count_is_constant(self):
        """الأصل يُحمَّل مع الصفّ: إضافة مرتجعٍ لا تضيف استعلاماً."""
        params = self._params()
        with CaptureQueriesContext(connection) as first:
            run_report("purchase-returns", self.tenant.TenantID, params)

        PurchaseInvoice.objects.create(
            tenant=self.tenant, invoice_number="PRET-INV-2", partner=self.supplier,
            currency=self.currency, invoice_date=date(2026, 8, 1),
            is_posted=True, is_return=True,
            return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
            original_invoice=self.original,
        )
        with CaptureQueriesContext(connection) as second:
            run_report("purchase-returns", self.tenant.TenantID, params)
        self.assertEqual(
            len(second), len(first),
            f"عدد الاستعلامات نما مع عدد المرتجعات: {len(first)} → {len(second)}",
        )

    # ── 8) سطر الإجمالي ─────────────────────────────────────────────
    def test_goods_returns_totals_row(self):
        totals = self._run("goods-returns")["totals"]
        self.assertEqual(Decimal(totals["lines_count"]), Decimal("4"))
        self.assertEqual(Decimal(totals["total_quantity"]), Decimal("7"))
        self.assertEqual(Decimal(totals["cost_total"]), Decimal("55.50"))
