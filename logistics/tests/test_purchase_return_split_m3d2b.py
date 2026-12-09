"""اختبارات PRET-M3d2b-SUPPLIER-SHARE: تجميد حصّة المورد لكل بند عند ترحيل الفاتورة الدولية."""
import logging
from decimal import Decimal
from unittest.mock import patch

from accounting.models import Account, JournalLine
from inventory.models import Product
from logistics.domain.allocation import reconcile
from logistics.models import (
    LogisticsDealItem,
    LogisticsPayment,
    PurchaseInvoice,
    PurchaseInvoiceFee,
    PurchaseInvoiceItem,
)
from logistics.purchase_return_basis import compute_invoice_line_basis
from logistics.tests.test_accrual_adjust import D, _AccrualAdjustBase

ALL_NINE_BASIS_FIELDS = (
    "posted_account_id",
    "posted_net_base",
    "posted_tax_base",
    "posted_clearing_base",
    "returned_net_base",
    "returned_tax_base",
    "returned_clearing_base",
    "posted_supplier_base",
    "posted_supplier_amount_currency",
)

SEVEN_BASIS_FIELDS = ALL_NINE_BASIS_FIELDS[:7]


class _TwoItemInternationalMixin:
    """مساعد مشترك لبناء صفقة بصنفين وقراءة أسطر المورد من قيد الفاتورة."""

    def _prepare_two_item_deal(self):
        product2 = Product.objects.create(
            tenant=self.tenant,
            sku="ADJ-2",
            name_ar="صنف ثانٍ",
            quantity_on_hand=D("0"),
            avg_cost=D("0"),
        )
        LogisticsDealItem.objects.create(
            deal=self.deal,
            product=product2,
            quantity=D("5"),
            unit_price=D("60"),
        )
        self.deal.refresh_from_db()
        self.deal.total_amount = D("1300")
        self.deal.save(update_fields=["total_amount"])
        LogisticsPayment.objects.filter(deal=self.deal).update(amount=D("1300"))
        return product2

    def _supplier_lines(self, invoice):
        return list(
            JournalLine.objects.filter(
                tenant_id=self.tenant.TenantID,
                journal_id=invoice.journal_id,
                partner_id=invoice.partner_id,
                account_id=invoice.partner.linked_account_id,
                credit__gt=0,
            ).order_by("id")
        )


class InternationalSupplierShareBasisTest(_TwoItemInternationalMixin, _AccrualAdjustBase):
    """اختبارات تجميد حصّة المورد لكل بند على الفاتورة الدولية ومسحها عند الإلغاء."""

    def test_01_international_two_items_supplier_base_sums_to_supplier_line(self):
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)

        items = list(inv.items.order_by("id"))
        self.assertEqual(len(items), 2)
        for it in items:
            self.assertIsNotNone(it.posted_supplier_base)

        supplier_line = self._supplier_lines(inv)[-1]
        total_supplier_base = sum((it.posted_supplier_base for it in items), D("0.00"))
        self.assertEqual(total_supplier_base, supplier_line.base_credit)

    def test_02_international_supplier_base_matches_reconcile_and_basis_ratio(self):
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)

        items = list(inv.items.order_by("id"))
        basis = compute_invoice_line_basis(inv)
        weights = [basis[it.id].clearing_base + basis[it.id].net_base for it in items]
        supplier_line = self._supplier_lines(inv)[-1]

        expected = reconcile(supplier_line.base_credit, weights)
        self.assertEqual([it.posted_supplier_base for it in items], expected)

        actual_ratio = items[0].posted_supplier_base / items[1].posted_supplier_base
        expected_ratio = weights[0] / weights[1]
        self.assertAlmostEqual(float(actual_ratio), float(expected_ratio), delta=0.01)

    def test_03_international_supplier_amount_currency_positive_sums_to_deal_total(self):
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)

        items = list(inv.items.order_by("id"))
        supplier_line = self._supplier_lines(inv)[-1]
        self.assertIsNotNone(supplier_line.amount_currency)
        self.assertLess(supplier_line.amount_currency, D("0.00"))

        for it in items:
            self.assertIsNotNone(it.posted_supplier_amount_currency)
            self.assertGreater(it.posted_supplier_amount_currency, D("0.00"))

        total_ac = sum((it.posted_supplier_amount_currency for it in items), D("0.00"))
        self.assertEqual(total_ac, self.deal.total_amount)
        self.assertEqual(total_ac, abs(supplier_line.amount_currency))

    def test_04_fee_with_credit_partner_equal_supplier_uses_last_supplier_line(self):
        self._prepare_two_item_deal()
        inv = self._invoice(post=False, receive=False)
        misc_fees = Account.objects.get(tenant=self.tenant, code="5307")
        PurchaseInvoiceFee.objects.create(
            tenant=self.tenant,
            invoice=inv,
            description="رسم طرفه المورد نفسه",
            amount=D("100.00"),
            expense_account=misc_fees,
            capitalize_to_inventory=True,
            credit_partner=self.supplier,
        )

        res = self.client.post(
            f"/api/logistics/purchase-invoices/{inv.pk}/post-to-accounting/",
            {"receive_on_post": False},
            format="json",
            **self.h,
        )
        self.assertEqual(res.status_code, 201, res.content)
        inv.refresh_from_db()

        lines = self._supplier_lines(inv)
        self.assertEqual(len(lines), 2)
        fee_line, supplier_line = lines[0], lines[1]
        self.assertEqual(fee_line.base_credit, D("100.00"))
        self.assertGreater(supplier_line.base_credit, D("100.00"))

        items = list(inv.items.order_by("id"))
        total_supplier_base = sum((it.posted_supplier_base for it in items), D("0.00"))
        self.assertEqual(total_supplier_base, supplier_line.base_credit)
        total_ac = sum((it.posted_supplier_amount_currency for it in items), D("0.00"))
        self.assertEqual(total_ac, abs(supplier_line.amount_currency))

    def test_05_local_invoice_leaves_supplier_share_fields_none(self):
        inv = PurchaseInvoice.objects.create(
            tenant=self.tenant,
            invoice_number="PINV-LOC-M3D2B",
            invoice_date="2026-07-05",
            partner=self.supplier,
            currency=self.ils,
            exchange_rate=D("1"),
            invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
            subtotal=D("400.00"),
            discount_amount=D("0.00"),
            tax_amount=D("0.00"),
            grand_total=D("400.00"),
        )
        PurchaseInvoiceItem.objects.create(
            invoice=inv,
            product=self.product,
            name=self.product.name_ar,
            quantity=D("4"),
            unit_price=D("100.00"),
            total_price=D("400.00"),
            is_taxable=False,
        )

        res = self.client.post(
            f"/api/logistics/purchase-invoices/{inv.pk}/post-to-accounting/",
            {"receive_on_post": False},
            format="json",
            **self.h,
        )
        self.assertEqual(res.status_code, 201, res.content)
        item = inv.items.get()
        for f in SEVEN_BASIS_FIELDS:
            self.assertIsNotNone(getattr(item, f))
        self.assertIsNone(item.posted_supplier_base)
        self.assertIsNone(item.posted_supplier_amount_currency)

    def test_06_unpost_international_invoice_clears_supplier_share_fields(self):
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)
        for it in inv.items.order_by("id"):
            self.assertIsNotNone(it.posted_supplier_base)
            self.assertIsNotNone(it.posted_supplier_amount_currency)

        res = self.client.post(
            f"/api/logistics/purchase-invoices/{inv.pk}/unpost/",
            {},
            format="json",
            **self.h,
        )
        self.assertEqual(res.status_code, 200, res.content)
        for it in inv.items.order_by("id"):
            for f in ALL_NINE_BASIS_FIELDS:
                self.assertIsNone(getattr(it, f), f"{f} must be None after unpost")

    def test_07_basis_mismatch_leaves_all_nine_fields_none(self):
        self._prepare_two_item_deal()
        inv = self._invoice(post=False, receive=False)

        with patch(
            "logistics.purchase_return_basis.basis_matches_journal",
            return_value=(False, "x"),
        ):
            res = self.client.post(
                f"/api/logistics/purchase-invoices/{inv.pk}/post-to-accounting/",
                {"receive_on_post": False},
                format="json",
                **self.h,
            )
        self.assertEqual(res.status_code, 201, res.content)
        inv.refresh_from_db()
        self.assertTrue(inv.is_posted)
        for it in inv.items.order_by("id"):
            for f in ALL_NINE_BASIS_FIELDS:
                self.assertIsNone(getattr(it, f), f"{f} must stay None when basis mismatches")

    def test_08_missing_supplier_line_warns_and_stores_seven_basis_fields(self):
        from logistics.purchase_return_basis import clear_posted_basis, store_posted_basis

        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)
        JournalLine.objects.filter(
            tenant_id=self.tenant.TenantID,
            journal_id=inv.journal_id,
            partner_id=inv.partner_id,
            account_id=inv.partner.linked_account_id,
            credit__gt=0,
        ).delete()

        clear_posted_basis(inv)
        for it in inv.items.order_by("id"):
            for f in ALL_NINE_BASIS_FIELDS:
                self.assertIsNone(getattr(it, f))

        with self.assertLogs("logistics.purchase_return_basis", level=logging.WARNING) as cm:
            ok = store_posted_basis(inv)
        self.assertTrue(ok)
        self.assertTrue(
            any(
                f"PURCHASE_INVOICE:{inv.pk}" in m and "تعذّر تحديد سطر المورد" in m
                for m in cm.output
            )
        )
        for it in inv.items.order_by("id"):
            for f in SEVEN_BASIS_FIELDS:
                self.assertIsNotNone(getattr(it, f))
            self.assertIsNone(it.posted_supplier_base)
            self.assertIsNone(it.posted_supplier_amount_currency)
