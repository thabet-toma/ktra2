"""اختبارات PRET-M3d2a-REVAL-BASIS: مسح أساس العكس بعد إعادة التقييم وحارس مرتجع الفاتورة المرحَّل."""
from unittest.mock import patch

from accounting.models import JournalHeader
from logistics.models import LogisticsClearance, PurchaseInvoice
from logistics.purchase_return_basis import basis_matches_journal, compute_invoice_line_basis
from logistics.tests.test_accrual_adjust import D, _AccrualAdjustBase

BASIS_FIELDS = (
    "posted_account_id",
    "posted_net_base",
    "posted_tax_base",
    "posted_clearing_base",
    "returned_net_base",
    "returned_tax_base",
    "returned_clearing_base",
)


class LandedRevaluationBasisTest(_AccrualAdjustBase):
    """اختبارات مسح أساس العكس وحارس مرتجع الفاتورة المرحَّل لـ PRET-M3d2a-REVAL-BASIS."""

    def _basis_snapshot(self, inv):
        return [
            tuple(getattr(it, f) for f in BASIS_FIELDS)
            for it in inv.items.order_by("id")
        ]

    def _assert_basis_cleared(self, inv):
        items = list(inv.items.order_by("id"))
        self.assertTrue(items)
        for it in items:
            for field in BASIS_FIELDS:
                self.assertIsNone(getattr(it, field), f"{field} should be None after revaluation")

    def _create_return_orm(self, orig, number, *, return_mode, is_posted):
        return PurchaseInvoice.objects.create(
            tenant=self.tenant,
            invoice_number=number,
            invoice_type=orig.invoice_type,
            partner=self.supplier,
            currency=self.ils,
            exchange_rate=D("1"),
            invoice_date="2026-07-15",
            is_return=True,
            return_mode=return_mode,
            is_posted=is_posted,
            original_invoice=orig,
        )

    def test_01_unreceived_invoice_clears_posted_basis_after_revaluation(self):
        inv = self._invoice(receive=False)
        items_before = list(inv.items.order_by("id"))
        self.assertTrue(items_before)
        for it in items_before:
            self.assertIsNotNone(it.posted_clearing_base)

        res = self._adjust_clearance(900)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(
            JournalHeader.objects.filter(
                tenant=self.tenant,
                reference_type="PURCHASE_INVOICE_LANDED_ADJ",
                reference_id=inv.pk,
            ).exists()
        )
        self._assert_basis_cleared(inv)

    def test_02_received_invoice_clears_posted_basis_after_revaluation(self):
        inv = self._invoice(receive=True)
        for it in inv.items.order_by("id"):
            self.assertIsNotNone(it.posted_clearing_base)

        res = self._adjust_clearance(900)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(
            JournalHeader.objects.filter(
                tenant=self.tenant,
                reference_type="PURCHASE_INVOICE_LANDED_ADJ",
                reference_id=inv.pk,
            ).exists()
        )
        self._assert_basis_cleared(inv)

    def test_03_unpost_and_repost_rebuilds_valid_basis_after_revaluation(self):
        inv = self._invoice(receive=False)
        res = self._adjust_clearance(900)
        self.assertEqual(res.status_code, 200, res.content)

        unpost = self.client.post(
            f"/api/logistics/purchase-invoices/{inv.pk}/unpost/", {}, format="json", **self.h
        )
        self.assertEqual(unpost.status_code, 200, unpost.content)

        repost = self.client.post(
            f"/api/logistics/purchase-invoices/{inv.pk}/post-to-accounting/",
            {"receive_on_post": False}, format="json", **self.h
        )
        self.assertEqual(repost.status_code, 201, repost.content)

        inv.refresh_from_db()
        for it in inv.items.order_by("id"):
            for field in BASIS_FIELDS:
                self.assertIsNotNone(getattr(it, field), f"{field} should be rebuilt on repost")
        matched, reason = basis_matches_journal(inv, compute_invoice_line_basis(inv))
        self.assertTrue(matched, reason)

    def test_04_posted_invoice_return_blocks_revaluation_and_rolls_back_all_journals(self):
        inv = self._invoice(receive=False)
        basis_before = self._basis_snapshot(inv)
        journals_before = JournalHeader.objects.filter(tenant=self.tenant).count()

        ret = self._create_return_orm(
            inv, "PRET-M3D2A-1",
            return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
            is_posted=True,
        )
        res = self._adjust_clearance(900)
        self.assertEqual(res.status_code, 400, res.content)
        expected = (
            f"للفاتورة {inv.invoice_number} مرتجع فاتورة مرحَّل ({ret.invoice_number}): "
            f"ألغِ ترحيل المرتجع أولاً، ثم عدّل الاستحقاق."
        )
        self.assertEqual(res.data["error"], expected)
        self.assertEqual(JournalHeader.objects.filter(tenant=self.tenant).count(), journals_before)
        self.assertFalse(
            JournalHeader.objects.filter(
                tenant=self.tenant, reference_type="PURCHASE_INVOICE_LANDED_ADJ"
            ).exists()
        )
        self.assertFalse(
            JournalHeader.objects.filter(
                tenant=self.tenant, reference_type="LOGISTICS_CLEARANCE_ADJUST"
            ).exists()
        )
        self.assertEqual(
            LogisticsClearance.objects.get(pk=self.clearance.pk).lines.get(
                line_type="broker_commission"
            ).debit,
            D("600.00"),
        )
        self.assertEqual(self._basis_snapshot(inv), basis_before)

    def test_05_posted_invoice_return_blocks_preview_with_same_message(self):
        inv = self._invoice(receive=False)
        ret = self._create_return_orm(
            inv, "PRET-M3D2A-2",
            return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
            is_posted=True,
        )
        res = self._adjust_clearance(900, preview=True)
        self.assertEqual(res.status_code, 400, res.content)
        expected = (
            f"للفاتورة {inv.invoice_number} مرتجع فاتورة مرحَّل ({ret.invoice_number}): "
            f"ألغِ ترحيل المرتجع أولاً، ثم عدّل الاستحقاق."
        )
        self.assertEqual(res.data["error"], expected)

    def test_06_draft_and_posted_legacy_combined_returns_do_not_block_revaluation(self):
        inv = self._invoice(receive=False)
        adj_qs = JournalHeader.objects.filter(
            tenant=self.tenant,
            reference_type="PURCHASE_INVOICE_LANDED_ADJ",
            reference_id=inv.pk,
        )
        count_0 = adj_qs.count()

        self._create_return_orm(
            inv, "PRET-M3D2A-DRAFT",
            return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
            is_posted=False,
        )
        res_draft = self._adjust_clearance(900)
        self.assertEqual(res_draft.status_code, 200, res_draft.content)
        count_1 = adj_qs.count()
        self.assertEqual(count_1, count_0 + 1)

        self._create_return_orm(
            inv, "PRET-M3D2A-LEG",
            return_mode=PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED,
            is_posted=True,
        )
        res_legacy = self._adjust_clearance(1100)
        self.assertEqual(res_legacy.status_code, 200, res_legacy.content)
        self.assertEqual(adj_qs.count(), count_1 + 1)

    def test_07_multiple_posted_invoice_returns_listed_with_arabic_comma(self):
        inv = self._invoice(receive=False)
        ret1 = self._create_return_orm(
            inv, "PRET-M3D2A-A",
            return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
            is_posted=True,
        )
        ret2 = self._create_return_orm(
            inv, "PRET-M3D2A-B",
            return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
            is_posted=True,
        )
        res = self._adjust_clearance(900)
        self.assertEqual(res.status_code, 400, res.content)
        expected = (
            f"للفاتورة {inv.invoice_number} مرتجع فاتورة مرحَّل "
            f"({ret1.invoice_number}، {ret2.invoice_number}): "
            f"ألغِ ترحيل المرتجع أولاً، ثم عدّل الاستحقاق."
        )
        self.assertEqual(res.data["error"], expected)

    def test_08_empty_plan_with_posted_invoice_return_does_not_block(self):
        inv = self._invoice(receive=False)
        basis_before = self._basis_snapshot(inv)
        for it in inv.items.order_by("id"):
            for field in BASIS_FIELDS:
                self.assertIsNotNone(getattr(it, field))

        self._create_return_orm(
            inv, "PRET-M3D2A-EMPTY",
            return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
            is_posted=True,
        )

        with patch("logistics.domain.landed_revaluation._plan_invoice", return_value=None):
            res_preview = self._adjust_clearance(900, preview=True)
            self.assertEqual(res_preview.status_code, 200, res_preview.content)

            res = self._adjust_clearance(900)
            self.assertEqual(res.status_code, 200, res.content)

        self.assertFalse(
            JournalHeader.objects.filter(
                tenant=self.tenant,
                reference_type="PURCHASE_INVOICE_LANDED_ADJ",
                reference_id=inv.pk,
            ).exists()
        )
        inv.refresh_from_db()
        self.assertEqual(self._basis_snapshot(inv), basis_before)
        for it in inv.items.order_by("id"):
            for field in BASIS_FIELDS:
                self.assertIsNotNone(
                    getattr(it, field),
                    f"{field} should not be cleared when revaluation plan is empty",
                )
