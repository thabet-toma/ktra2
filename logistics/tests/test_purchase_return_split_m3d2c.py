"""اختبارات PRET-M3d2c-INTL-INVOICE-RETURN: مرتجع الفاتورة للفاتورة الدولية (الحالتان 13 و14)."""
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError
from django.db.models import Q, Sum

from accounting.models import Account, JournalHeader, JournalLine
from inventory.models import StockMovement, Warehouse
from inventory.services import record_stock_movement
from logistics.models import (
    GoodsReturn,
    LogisticsDealItem,
    LogisticsPayment,
    PurchaseInvoice,
    PurchaseInvoiceItem,
)
from logistics.purchase_return_basis import (
    already_reversed_basis,
    clear_posted_basis,
    store_posted_basis,
)
from logistics.services import (
    GR_IR_ACCOUNT_CODE,
    PRICE_VARIANCE_ACCOUNT_CODE,
    _resolve_price_variance_account_id,
    create_purchase_return,
    open_goods_clearing,
    post_purchase_return,
    receive_purchase_invoice,
)
from logistics.tests.test_accrual_adjust import D, _AccrualAdjustBase
from logistics.tests.test_purchase_return_posting import _posted_international
from logistics.tests.test_purchase_return_posting import env as posting_env
from logistics.tests.test_purchase_return_split_m3d2b import _TwoItemInternationalMixin
from partners.models import Partner

# إعادة تصدير مثبّت pytest لدالة test_07
env = posting_env


class InternationalInvoiceModeReturnTest(_TwoItemInternationalMixin, _AccrualAdjustBase):
    """الحالتان 13 و14: مرتجع الفاتورة للفاتورة الدولية المؤهَّلة (2110)."""

    def _create_return_api(self, original_invoice, lines, *, return_date="2026-07-10", ship_goods_on_post=None):
        payload = {
            "original_invoice": original_invoice.pk,
            "supplier": original_invoice.partner_id,
            "return_date": return_date,
            "lines": lines,
        }
        if ship_goods_on_post is not None:
            payload["ship_goods_on_post"] = ship_goods_on_post
        return self.client.post(
            "/api/logistics/purchase-invoices/returns/",
            payload,
            format="json",
            **self.h,
        )

    def _post_return_api(self, ret_id):
        return self.client.post(
            f"/api/logistics/purchase-invoices/{ret_id}/post-to-accounting/",
            {},
            format="json",
            **self.h,
        )

    def _unpost_return_api(self, ret_id):
        return self.client.post(
            f"/api/logistics/purchase-invoices/{ret_id}/unpost/",
            {},
            format="json",
            **self.h,
        )

    def _expected_reversal(self, orig_item, qty, *, c_prev):
        q = Decimal(str(orig_item.quantity)).quantize(Decimal("0.0001"))
        c_new = (c_prev + Decimal(str(qty))).quantize(Decimal("0.0001"))
        sup_rev = (
            already_reversed_basis(orig_item.posted_supplier_base, quantity=q, returned=c_new)
            - already_reversed_basis(orig_item.posted_supplier_base, quantity=q, returned=c_prev)
        )
        clr_rev = (
            already_reversed_basis(orig_item.posted_clearing_base, quantity=q, returned=c_new)
            - already_reversed_basis(orig_item.posted_clearing_base, quantity=q, returned=c_prev)
        )
        tax_rev = (
            already_reversed_basis(orig_item.posted_tax_base, quantity=q, returned=c_new)
            - already_reversed_basis(orig_item.posted_tax_base, quantity=q, returned=c_prev)
        )
        ac_rev = None
        if orig_item.posted_supplier_amount_currency is not None:
            ac_rev = (
                already_reversed_basis(orig_item.posted_supplier_amount_currency, quantity=q, returned=c_new)
                - already_reversed_basis(orig_item.posted_supplier_amount_currency, quantity=q, returned=c_prev)
            )
        return sup_rev, clr_rev, tax_rev, ac_rev

    def test_01_international_2110_return_is_invoice_mode(self):
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)
        item1 = inv.items.order_by("id").first()

        res = self._create_return_api(inv, [{"return_of_item": item1.id, "quantity": "3"}])
        self.assertEqual(res.status_code, 201, res.content)
        ret = PurchaseInvoice.objects.get(pk=res.json()["id"])
        self.assertEqual(ret.return_mode, PurchaseInvoice.RETURN_MODE_INVOICE)
        self.assertEqual(ret.original_invoice_id, inv.pk)

    def test_02_partial_return_journal_lines(self):
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)
        item1 = inv.items.order_by("id").first()

        sup_rev, clr_rev, tax_rev, ac_rev = self._expected_reversal(item1, "3", c_prev=D("0.0000"))
        self.assertGreater(clr_rev, sup_rev)

        res = self._create_return_api(inv, [{"return_of_item": item1.id, "quantity": "3"}])
        self.assertEqual(res.status_code, 201, res.content)
        ret_id = res.json()["id"]

        post_res = self._post_return_api(ret_id)
        self.assertEqual(post_res.status_code, 200, post_res.content)

        ret = PurchaseInvoice.objects.get(pk=ret_id)
        self.assertTrue(ret.is_posted)
        self.assertEqual(ret.grand_total, sup_rev)
        self.assertEqual(ret.tax_amount, tax_rev)
        self.assertEqual(ret.subtotal, sup_rev - tax_rev)

        gr_ir = Account.objects.get(tenant=self.tenant, code=GR_IR_ACCOUNT_CODE)
        vat_acc = Account.objects.get(tenant=self.tenant, code="1105")
        var_acc_id = _resolve_price_variance_account_id(self.tenant)

        j_lines = list(JournalLine.objects.filter(journal_id=ret.journal_id).order_by("id"))
        total_dr = sum((l.debit for l in j_lines), D("0.00"))
        total_cr = sum((l.credit for l in j_lines), D("0.00"))
        self.assertEqual(total_dr, total_cr)

        ap_line = JournalLine.objects.get(journal_id=ret.journal_id, partner=self.supplier)
        self.assertEqual(ap_line.debit, sup_rev)
        self.assertEqual(ap_line.credit, D("0.00"))
        self.assertEqual(ap_line.amount_currency, ac_rev)
        self.assertEqual(ap_line.currency_code, "USD")

        clr_line = JournalLine.objects.get(journal_id=ret.journal_id, account=gr_ir)
        self.assertEqual(clr_line.credit, clr_rev)
        self.assertEqual(clr_line.debit, D("0.00"))

        self.assertEqual(tax_rev, D("0.00"))
        self.assertFalse(JournalLine.objects.filter(journal_id=ret.journal_id, account=vat_acc).exists())

        diff = sup_rev - (clr_rev + tax_rev)
        var_line = JournalLine.objects.get(journal_id=ret.journal_id, account_id=var_acc_id)
        self.assertEqual(var_line.debit, -diff)
        self.assertEqual(var_line.credit, D("0.00"))

        # لا سطر على حسابات استحقاق الشحن/الجمارك/النقل
        accrual_accs = Account.objects.filter(tenant=self.tenant, code__in=("5301", "5302", "5305"))
        self.assertFalse(JournalLine.objects.filter(journal_id=ret.journal_id, account__in=accrual_accs).exists())

        # تحقق حرفي من الأرقام الأساسية المحسوبة
        self.assertEqual(sup_rev, D("1050.00"))
        self.assertEqual(clr_rev, D("2123.08"))
        self.assertEqual(ac_rev, D("300.00"))

    def test_03_two_returns_cumulative_reach_exact_supplier_share(self):
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)
        item1 = inv.items.order_by("id").first()

        r1 = self._create_return_api(inv, [{"return_of_item": item1.id, "quantity": "3"}])
        self.assertEqual(r1.status_code, 201, r1.content)
        p1 = self._post_return_api(r1.json()["id"])
        self.assertEqual(p1.status_code, 200, p1.content)

        r2 = self._create_return_api(inv, [{"return_of_item": item1.id, "quantity": "7"}])
        self.assertEqual(r2.status_code, 201, r2.content)
        p2 = self._post_return_api(r2.json()["id"])
        self.assertEqual(p2.status_code, 200, p2.content)

        ret1 = PurchaseInvoice.objects.get(pk=r1.json()["id"])
        ret2 = PurchaseInvoice.objects.get(pk=r2.json()["id"])
        ap_lines = JournalLine.objects.filter(
            journal_id__in=[ret1.journal_id, ret2.journal_id],
            partner=self.supplier,
        )
        sum_debit = ap_lines.aggregate(s=Sum("debit"))["s"]
        sum_ac = ap_lines.aggregate(s=Sum("amount_currency"))["s"]

        item1.refresh_from_db()
        self.assertEqual(item1.returned_quantity, D("10.0000"))
        self.assertEqual(sum_debit, item1.posted_supplier_base)
        self.assertEqual(sum_ac, item1.posted_supplier_amount_currency)
        self.assertEqual(sum_debit, D("3500.00"))
        self.assertEqual(sum_ac, D("1000.00"))

    def test_04_unpost_return_restores_and_rereturn_matches(self):
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)
        item1 = inv.items.order_by("id").first()

        r1 = self._create_return_api(inv, [{"return_of_item": item1.id, "quantity": "4"}])
        self.assertEqual(r1.status_code, 201, r1.content)
        ret1_id = r1.json()["id"]
        self.assertEqual(self._post_return_api(ret1_id).status_code, 200)
        ret1 = PurchaseInvoice.objects.get(pk=ret1_id)
        ap1 = JournalLine.objects.get(journal_id=ret1.journal_id, partner=self.supplier)
        first_vals = (ret1.grand_total, ret1.tax_amount, ap1.debit, ap1.amount_currency)

        unpost = self._unpost_return_api(ret1_id)
        self.assertEqual(unpost.status_code, 200, unpost.content)
        item1.refresh_from_db()
        self.assertEqual(item1.returned_quantity, D("0.0000"))

        r2 = self._create_return_api(inv, [{"return_of_item": item1.id, "quantity": "4"}])
        self.assertEqual(r2.status_code, 201, r2.content)
        ret2_id = r2.json()["id"]
        self.assertEqual(self._post_return_api(ret2_id).status_code, 200)
        ret2 = PurchaseInvoice.objects.get(pk=ret2_id)
        ap2 = JournalLine.objects.get(journal_id=ret2.journal_id, partner=self.supplier)
        second_vals = (ret2.grand_total, ret2.tax_amount, ap2.debit, ap2.amount_currency)

        self.assertEqual(second_vals, first_vals)
        self.assertEqual(first_vals[0], D("1400.00"))
        self.assertEqual(first_vals[3], D("400.00"))

    def test_05_null_supplier_base_refused(self):
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)
        item1 = inv.items.order_by("id").first()

        # مرتجع مسودة أُنشئ قبل تصفير posted_supplier_base
        draft_res = self._create_return_api(inv, [{"return_of_item": item1.id, "quantity": "2"}])
        self.assertEqual(draft_res.status_code, 201, draft_res.content)
        draft_id = draft_res.json()["id"]

        PurchaseInvoiceItem.objects.filter(pk=item1.pk).update(posted_supplier_base=None)

        create_blocked = self._create_return_api(inv, [{"return_of_item": item1.id, "quantity": "1"}])
        self.assertEqual(create_blocked.status_code, 400)
        self.assertIn("ألغِ ترحيل الفاتورة وأعد ترحيلها", create_blocked.json()["error"])

        post_blocked = self._post_return_api(draft_id)
        self.assertEqual(post_blocked.status_code, 400)
        self.assertIn("ألغِ ترحيل الفاتورة وأعد ترحيلها", post_blocked.json()["error"])

    def test_06_supplier_line_without_currency_stores_none_and_return_posts(self):
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)
        JournalLine.objects.filter(
            tenant_id=self.tenant.TenantID,
            journal_id=inv.journal_id,
            partner_id=inv.partner_id,
            account_id=inv.partner.linked_account_id,
            credit__gt=0,
        ).update(amount_currency=None, currency_code=None)

        clear_posted_basis(inv)
        ok = store_posted_basis(inv)
        self.assertTrue(ok)

        items = list(inv.items.order_by("id"))
        for it in items:
            self.assertIsNotNone(it.posted_supplier_base)
            self.assertIsNone(it.posted_supplier_amount_currency)

        item1 = items[0]
        res = self._create_return_api(inv, [{"return_of_item": item1.id, "quantity": "3"}])
        self.assertEqual(res.status_code, 201, res.content)
        ret_id = res.json()["id"]
        post_res = self._post_return_api(ret_id)
        self.assertEqual(post_res.status_code, 200, post_res.content)

        ret = PurchaseInvoice.objects.get(pk=ret_id)
        ap_line = JournalLine.objects.get(journal_id=ret.journal_id, partner=self.supplier)
        self.assertEqual(ap_line.debit, D("1050.00"))
        self.assertIsNone(ap_line.amount_currency)
        self.assertIsNone(ap_line.currency_code)

    def test_08_case_14_received_partially_auto_grr(self):
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)
        items = list(inv.items.order_by("id"))
        item1, item2 = items[0], items[1]
        wh = Warehouse.objects.get(tenant=self.tenant, is_default=True)

        receive_purchase_invoice(
            inv,
            lines=[{"item_id": item1.id, "quantity": D("4"), "warehouse_id": wh.id}],
            user=self.user,
        )
        item1.refresh_from_db()
        self.assertEqual(item1.received_quantity, D("4.0000"))

        # غير المستلَم = 6؛ نُرجع 7 مع ship_goods_on_post=True -> GRR تلقائي بـ 1 وحدة
        res = self._create_return_api(
            inv,
            [{"return_of_item": item1.id, "quantity": "7"}],
            ship_goods_on_post=True,
        )
        self.assertEqual(res.status_code, 201, res.content)
        ret_id = res.json()["id"]

        post_res = self._post_return_api(ret_id)
        self.assertEqual(post_res.status_code, 200, post_res.content)

        ret = PurchaseInvoice.objects.get(pk=ret_id)
        self.assertEqual(ret.return_mode, PurchaseInvoice.RETURN_MODE_INVOICE)
        self.assertTrue(ret.is_posted)

        grr = GoodsReturn.objects.get(tenant=self.tenant, auto_created_by=ret)
        self.assertEqual(grr.status, GoodsReturn.STATUS_POSTED)
        self.assertEqual(grr.lines.get().quantity, D("1.0000"))

        item1.refresh_from_db()
        self.assertEqual(item1.returned_quantity, D("7.0000"))
        self.assertEqual(item1.received_quantity, D("3.0000"))

        # المتوقَّع لوسيط 2110 المفتوح: البند 1 استُلم منه 3 وأُرجع 7 (فالمفتوح له = 0.00 بالضبط)،
        # والبند 2 لم يُستلم ولم يُرجع فمفتوحه يساوي posted_clearing_base للبند 2.
        expected_open = item2.posted_clearing_base
        _acc, _total, actual_open = open_goods_clearing(inv)
        self.assertEqual(actual_open, expected_open)

    def test_09_legacy_return_on_original_keeps_new_return_legacy(self):
        """«ما بدأ legacy يبقى legacy»: مرتجع قديم مرحّل على الأصل يجعل المرتجع الجديد `legacy_combined`."""
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)
        wh = Warehouse.objects.get(tenant=self.tenant, is_default=True)
        record_stock_movement(
            product=self.product,
            movement_type="IN",
            quantity=D("2"),
            unit_cost=D("100"),
            reference_type="ADJUSTMENT",
            reference_id=1,
            movement_date="2026-07-08",
            tenant=self.tenant,
            warehouse=wh,
        )

        # محاكاة مرتجع legacy_combined مرحّل على الأصل كما في _create_legacy_return
        legacy_ret = create_purchase_return(
            self.tenant,
            original_invoice=None,
            partner=self.supplier,
            return_date="2026-07-09",
            invoice_number="PRET-LEG-M3D2C",
            lines=[{"product": self.product.id, "quantity": 1, "unit_price": 100}],
        )
        PurchaseInvoice.objects.filter(pk=legacy_ret.pk).update(
            return_mode=PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED,
            original_invoice=inv,
            currency=inv.currency,
            exchange_rate=inv.exchange_rate,
        )
        legacy_ret.refresh_from_db()
        post_purchase_return(legacy_ret, user=self.user)

        ret = create_purchase_return(
            self.tenant,
            original_invoice=inv,
            partner=self.supplier,
            return_date="2026-07-10",
            lines=[{"product": self.product.id, "quantity": 1, "unit_price": 100}],
        )
        self.assertEqual(ret.return_mode, PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED)
        self.assertEqual(ret.original_invoice_id, inv.pk)

        post_purchase_return(ret, user=self.user)
        ret.refresh_from_db()
        self.assertTrue(ret.is_posted)
        self.assertIsNotNone(ret.journal_id)

    def test_10_local_invoice_return_unchanged(self):
        loc = PurchaseInvoice.objects.create(
            tenant=self.tenant,
            invoice_number="PINV-LOC-M3D2C",
            invoice_date="2026-07-05",
            partner=self.supplier,
            currency=self.ils,
            exchange_rate=D("1"),
            invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
            subtotal=D("400.00"),
            discount_amount=D("0.00"),
            tax_amount=D("64.00"),
            grand_total=D("464.00"),
        )
        loc_item = PurchaseInvoiceItem.objects.create(
            invoice=loc,
            product=self.product,
            name=self.product.name_ar,
            quantity=D("4"),
            unit_price=D("100.00"),
            total_price=D("400.00"),
            is_taxable=True,
            vat_percent=D("16"),
        )
        post_loc = self.client.post(
            f"/api/logistics/purchase-invoices/{loc.pk}/post-to-accounting/",
            {"receive_on_post": False},
            format="json",
            **self.h,
        )
        self.assertEqual(post_loc.status_code, 201, post_loc.content)

        res = self._create_return_api(loc, [{"return_of_item": loc_item.id, "quantity": "1"}])
        self.assertEqual(res.status_code, 201, res.content)
        ret_id = res.json()["id"]
        self.assertEqual(self._post_return_api(ret_id).status_code, 200)

        ret = PurchaseInvoice.objects.get(pk=ret_id)
        self.assertEqual(ret.grand_total, D("116.00"))
        self.assertEqual(ret.tax_amount, D("16.00"))
        self.assertEqual(ret.subtotal, D("100.00"))

        gr_ir = Account.objects.get(tenant=self.tenant, code=GR_IR_ACCOUNT_CODE)
        vat_acc = Account.objects.get(tenant=self.tenant, code="1105")
        lines = list(JournalLine.objects.filter(journal_id=ret.journal_id).order_by("id"))
        self.assertEqual(len(lines), 3)
        ap_line = JournalLine.objects.get(journal_id=ret.journal_id, partner=self.supplier)
        self.assertEqual(ap_line.debit, D("116.00"))
        self.assertIsNone(ap_line.amount_currency)
        self.assertIsNone(ap_line.currency_code)
        self.assertEqual(JournalLine.objects.get(journal_id=ret.journal_id, account=gr_ir).credit, D("100.00"))
        self.assertEqual(JournalLine.objects.get(journal_id=ret.journal_id, account=vat_acc).credit, D("16.00"))
        self.assertFalse(
            JournalLine.objects.filter(
                journal_id=ret.journal_id, account__code=PRICE_VARIANCE_ACCOUNT_CODE,
            ).exists()
        )

    def test_11_final_receipt_after_invoice_return_zeroes_2110(self):
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)
        items = list(inv.items.order_by("id"))
        item1, item2 = items[0], items[1]
        wh = Warehouse.objects.get(tenant=self.tenant, is_default=True)

        # استلام كامل البند 2 + استلام جزئي للبند 1 (4 من 10)
        grn1 = receive_purchase_invoice(
            inv,
            lines=[
                {"item_id": item1.id, "quantity": D("4"), "warehouse_id": wh.id},
                {"item_id": item2.id, "quantity": D("5"), "warehouse_id": wh.id},
            ],
            user=self.user,
        )
        mv1_item1 = next(m for m in grn1["movements"] if m.product_id == item1.product_id)
        mv1_item2 = next(m for m in grn1["movements"] if m.product_id == item2.product_id)

        # مرتجع فاتورة لجزء من الباقي من البند 1 (3 وحدات، بلا GRR)
        ret_res = self._create_return_api(
            inv,
            [{"return_of_item": item1.id, "quantity": "3"}],
            ship_goods_on_post=False,
        )
        self.assertEqual(ret_res.status_code, 201, ret_res.content)
        ret_id = ret_res.json()["id"]
        post_ret = self._post_return_api(ret_id)
        self.assertEqual(post_ret.status_code, 200, post_ret.content)
        self.assertFalse(GoodsReturn.objects.filter(tenant=self.tenant, auto_created_by_id=ret_id).exists())

        ret = PurchaseInvoice.objects.get(pk=ret_id)
        ret_item = ret.items.get()

        # استلام بقيّة البند 1 المكمِّل (3 وحدات)
        final_recv = receive_purchase_invoice(
            inv,
            lines=[{"item_id": item1.id, "quantity": D("3"), "warehouse_id": wh.id}],
            user=self.user,
        )
        final_journal = final_recv["journal"]
        self.assertIsNotNone(final_journal)

        gr_ir = Account.objects.get(tenant=self.tenant, code=GR_IR_ACCOUNT_CODE)
        inv_acc = Account.objects.get(tenant=self.tenant, code="1104")

        net_2110 = JournalLine.objects.filter(
            tenant=self.tenant,
            account=gr_ir,
        ).filter(
            Q(journal__reference_type__in=("PURCHASE_INVOICE", "PURCHASE_GRN"), journal__reference_id=inv.pk)
            | Q(journal__reference_type="PURCHASE_RETURN", journal__reference_id=ret_id)
        ).aggregate(d=Sum("debit"), c=Sum("credit"))
        net_2110_bal = (net_2110["d"] or D("0.00")) - (net_2110["c"] or D("0.00"))
        self.assertEqual(net_2110_bal, D("0.00"))

        _acc, _total_2110, open_after = open_goods_clearing(inv)
        self.assertEqual(open_after, D("0.00"))

        # كلفة الاستلام الأخير = حصّة التصفية المتبقية للوحدات المستلَمة فقط
        expected_remaining_item1 = (
            item1.posted_clearing_base - D(str(mv1_item1.total_cost)) - ret_item.posted_clearing_base
        )
        self.assertEqual(item1.posted_clearing_base, D("7076.92"))
        self.assertEqual(mv1_item1.total_cost, D("2830.77"))
        self.assertEqual(mv1_item2.total_cost, item2.posted_clearing_base)
        self.assertEqual(mv1_item2.total_cost, D("2123.08"))
        self.assertEqual(ret_item.posted_clearing_base, D("2123.08"))
        self.assertEqual(expected_remaining_item1, D("2123.07"))
        final_dr_inv = JournalLine.objects.get(journal=final_journal, account=inv_acc)
        final_cr_2110 = JournalLine.objects.get(journal=final_journal, account=gr_ir)
        self.assertEqual(final_dr_inv.debit, D("2123.07"))
        self.assertEqual(final_cr_2110.credit, D("2123.07"))
        final_mv = final_recv["movements"][0]
        self.assertEqual(final_mv.total_cost, D("2123.07"))

    def test_12_cumulative_rounding_across_three_returns(self):
        LogisticsDealItem.objects.filter(deal=self.deal).update(
            quantity=D("3"), unit_price=D("100"),
        )
        self.deal.refresh_from_db()
        self.deal.discount_amount = D("2.00")
        self.deal.total_amount = D("298.00")
        self.deal.save(update_fields=["discount_amount", "total_amount"])
        LogisticsPayment.objects.filter(deal=self.deal).update(amount=D("298.00"))

        inv = self._invoice(post=True, receive=False)
        item1 = inv.items.get()
        self.assertEqual(item1.quantity, D("3.0000"))
        self.assertEqual(item1.posted_supplier_base, D("1043.00"))
        self.assertEqual(item1.posted_supplier_amount_currency, D("298.00"))

        ap_debits = []
        ap_acs = []
        for _ in range(3):
            res = self._create_return_api(
                inv, [{"return_of_item": item1.id, "quantity": "1"}],
            )
            self.assertEqual(res.status_code, 201, res.content)
            ret_id = res.json()["id"]
            post_res = self._post_return_api(ret_id)
            self.assertEqual(post_res.status_code, 200, post_res.content)
            ret = PurchaseInvoice.objects.get(pk=ret_id)
            ap_line = JournalLine.objects.get(journal_id=ret.journal_id, partner=self.supplier)
            ap_debits.append(ap_line.debit)
            ap_acs.append(ap_line.amount_currency)

        # ROUND_HALF_UP التراكمي على 1043.00 ÷ 3: (347.67، 347.66، 347.67) = 1043.00
        # وعلى 298.00 ÷ 3: (99.33، 99.34، 99.33) = 298.00
        self.assertEqual(ap_debits, [D("347.67"), D("347.66"), D("347.67")])
        self.assertEqual(ap_acs, [D("99.33"), D("99.34"), D("99.33")])
        self.assertEqual(sum(ap_debits, D("0.00")), item1.posted_supplier_base)
        self.assertEqual(sum(ap_acs, D("0.00")), item1.posted_supplier_amount_currency)

    def _three_unit_invoice(self):
        """بند دولي كميته 3 وحصّة مورده 1043.00 (298.00 بالعملة) لا تقسم على 3."""
        LogisticsDealItem.objects.filter(deal=self.deal).update(
            quantity=D("3"), unit_price=D("100"),
        )
        self.deal.refresh_from_db()
        self.deal.discount_amount = D("2.00")
        self.deal.total_amount = D("298.00")
        self.deal.save(update_fields=["discount_amount", "total_amount"])
        LogisticsPayment.objects.filter(deal=self.deal).update(amount=D("298.00"))
        inv = self._invoice(post=True, receive=False)
        item1 = inv.items.get()
        self.assertEqual(item1.posted_supplier_base, D("1043.00"))
        self.assertEqual(item1.posted_supplier_amount_currency, D("298.00"))
        return inv, item1

    def _create_and_post_one_unit_return(self, inv, item1):
        res = self._create_return_api(inv, [{"return_of_item": item1.id, "quantity": "1"}])
        self.assertEqual(res.status_code, 201, res.content)
        ret_id = res.json()["id"]
        post_res = self._post_return_api(ret_id)
        self.assertEqual(post_res.status_code, 200, post_res.content)
        return PurchaseInvoice.objects.get(pk=ret_id)

    def test_13_unpost_middle_return_then_rereturn_keeps_supplier_share_exact(self):
        inv, item1 = self._three_unit_invoice()
        r1 = self._create_and_post_one_unit_return(inv, item1)
        r2 = self._create_and_post_one_unit_return(inv, item1)
        r3 = self._create_and_post_one_unit_return(inv, item1)

        def ap_line(ret):
            return JournalLine.objects.get(journal_id=ret.journal_id, partner=self.supplier)

        # ROUND_HALF_UP التراكمي: 347.67 ثم 347.66 ثم 347.67 (والعملة 99.33 ثم 99.34 ثم 99.33)
        self.assertEqual(ap_line(r1).debit, D("347.67"))
        mid_debit, mid_ac = ap_line(r2).debit, ap_line(r2).amount_currency
        self.assertEqual(mid_debit, D("347.66"))
        self.assertEqual(mid_ac, D("99.34"))
        self.assertEqual(ap_line(r3).debit, D("347.67"))

        self.assertEqual(self._unpost_return_api(r2.pk).status_code, 200)
        r2_item = PurchaseInvoiceItem.objects.get(invoice_id=r2.pk)
        self.assertIsNone(r2_item.posted_supplier_base)
        self.assertIsNone(r2_item.posted_supplier_amount_currency)

        r4 = self._create_and_post_one_unit_return(inv, item1)

        # الأخير يعكس ما عكسه الأوسط بالضبط فيُغلق البند على حصّته كاملةً
        r4_line = ap_line(r4)
        self.assertEqual(r4_line.debit, D("347.66"))
        self.assertEqual(r4_line.amount_currency, D("99.34"))
        self.assertEqual(r4_line.debit, mid_debit)
        self.assertEqual(r4_line.amount_currency, mid_ac)

        posted = [r1, r3, r4]
        debits = [ap_line(r).debit for r in posted]
        acs = [ap_line(r).amount_currency for r in posted]
        self.assertEqual(debits, [D("347.67"), D("347.67"), D("347.66")])
        self.assertEqual(sum(debits, D("0.00")), D("1043.00"))
        self.assertEqual(sum(debits, D("0.00")), item1.posted_supplier_base)
        self.assertEqual(sum(acs, D("0.00")), D("298.00"))
        self.assertEqual(sum(acs, D("0.00")), item1.posted_supplier_amount_currency)

        # سطر المرتجع يخزّن ما عكسه
        stored = [
            PurchaseInvoiceItem.objects.get(invoice_id=r.pk).posted_supplier_base for r in posted
        ]
        self.assertEqual(stored, debits)

        gr_ir = Account.objects.get(tenant=self.tenant, code=GR_IR_ACCOUNT_CODE)
        net_2110 = JournalLine.objects.filter(
            tenant=self.tenant, account=gr_ir,
        ).filter(
            Q(journal__reference_type__in=("PURCHASE_INVOICE", "PURCHASE_GRN"), journal__reference_id=inv.pk)
            | Q(journal__reference_type="PURCHASE_RETURN", journal__reference_id__in=[r.pk for r in posted])
        ).aggregate(d=Sum("debit"), c=Sum("credit"))
        self.assertEqual((net_2110["d"] or D("0.00")) - (net_2110["c"] or D("0.00")), D("0.00"))

    def test_14_draft_after_unpost_uses_stored_previous_not_quantity_derived(self):
        """مسودّة أُنشئت قبل إلغاء الأوسط يُحسب مبلغها عند الترحيل لا عند الإنشاء."""
        inv, item1 = self._three_unit_invoice()
        self._create_and_post_one_unit_return(inv, item1)
        r2 = self._create_and_post_one_unit_return(inv, item1)
        self._create_and_post_one_unit_return(inv, item1)
        self.assertEqual(self._unpost_return_api(r2.pk).status_code, 200)

        res = self._create_return_api(inv, [{"return_of_item": item1.id, "quantity": "1"}])
        self.assertEqual(res.status_code, 201, res.content)
        draft = PurchaseInvoice.objects.get(pk=res.json()["id"])
        # مبلغ المسودّة (grand_total) يطابق ما سيُرحَّل: 347.66 لا 347.67
        self.assertEqual(draft.grand_total, D("347.66"))
        self.assertEqual(self._post_return_api(draft.pk).status_code, 200)
        draft.refresh_from_db()
        self.assertEqual(draft.grand_total, D("347.66"))

    def test_15_legacy_draft_post_blocked_after_posted_invoice_mode_return(self):
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)
        item1 = inv.items.order_by("id").first()
        wh = Warehouse.objects.get(tenant=self.tenant, is_default=True)
        record_stock_movement(
            product=self.product,
            movement_type="IN",
            quantity=D("2"),
            unit_cost=D("100"),
            reference_type="ADJUSTMENT",
            reference_id=1,
            movement_date="2026-07-08",
            tenant=self.tenant,
            warehouse=wh,
        )
        # مسودّة قديمة أُنشئت قبل النشر كما في test_09 (لم تُرحَّل بعد)
        legacy_ret = create_purchase_return(
            self.tenant,
            original_invoice=None,
            partner=self.supplier,
            return_date="2026-07-09",
            invoice_number="PRET-LEG-DRAFT-M3D2C",
            lines=[{"product": self.product.id, "quantity": 1, "unit_price": 100}],
        )
        PurchaseInvoice.objects.filter(pk=legacy_ret.pk).update(
            return_mode=PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED,
            original_invoice=inv,
            currency=inv.currency,
            exchange_rate=inv.exchange_rate,
        )
        legacy_ret.refresh_from_db()

        res = self._create_return_api(inv, [{"return_of_item": item1.id, "quantity": "1"}])
        self.assertEqual(res.status_code, 201, res.content)
        inv_ret_id = res.json()["id"]
        self.assertEqual(self._post_return_api(inv_ret_id).status_code, 200)
        inv_ret = PurchaseInvoice.objects.get(pk=inv_ret_id)

        movements_before = StockMovement.objects.filter(tenant=self.tenant).count()
        with self.assertRaises(ValidationError) as ctx:
            post_purchase_return(legacy_ret, user=self.user)
        msg = " ".join(ctx.exception.messages)
        self.assertIn("مرتجعُ فاتورة مرحّل", msg)
        self.assertIn(inv_ret.invoice_number, msg)
        self.assertIn(inv.invoice_number, msg)

        legacy_ret.refresh_from_db()
        self.assertFalse(legacy_ret.is_posted)
        self.assertIsNone(legacy_ret.journal_id)
        self.assertFalse(
            JournalHeader.objects.filter(
                tenant_id=self.tenant.TenantID,
                reference_type="PURCHASE_RETURN",
                reference_id=legacy_ret.pk,
            ).exists()
        )
        self.assertEqual(StockMovement.objects.filter(tenant=self.tenant).count(), movements_before)

    def test_16_empty_supplier_currency_code_rejected_by_guard(self):
        inv, item1 = self._three_unit_invoice()
        supplier_line = JournalLine.objects.filter(
            journal_id=inv.journal_id,
            partner=self.supplier,
            account_id=inv.partner.linked_account_id,
            credit__gt=0,
        ).order_by("-id").first()
        self.assertIsNotNone(supplier_line)
        self.assertNotEqual(supplier_line.amount_currency, D("0.00"))
        JournalLine.objects.filter(pk=supplier_line.pk).update(currency_code="")

        res = self._create_return_api(inv, [{"return_of_item": item1.id, "quantity": "1"}])
        self.assertEqual(res.status_code, 400, res.content)
        err = res.json()["error"]
        self.assertIn("رمز عملة حصّة المورد", err)
        self.assertIn(inv.invoice_number, err)
        self.assertFalse(PurchaseInvoice.objects.filter(original_invoice=inv, is_return=True).exists())

    def test_17_eligible_international_with_foreign_rate_stays_legacy(self):
        """دولية مرّت بوسيط 2110 لكن سعرها الفعلي ≠ 1: غير مؤهَّلة، فتُرجَع بالمسار القديم كما قبل M3d-2c."""
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)
        self.assertGreater(open_goods_clearing(inv)[1], D("0"))
        PurchaseInvoice.objects.filter(pk=inv.pk).update(exchange_rate=D("3.7"))
        JournalHeader.objects.filter(pk=inv.journal_id).update(exchange_rate=D("3.7"))
        inv.refresh_from_db()
        wh = Warehouse.objects.get(tenant=self.tenant, is_default=True)
        record_stock_movement(
            product=self.product,
            movement_type="IN",
            quantity=D("2"),
            unit_cost=D("100"),
            reference_type="ADJUSTMENT",
            reference_id=1,
            movement_date="2026-07-08",
            tenant=self.tenant,
            warehouse=wh,
        )

        ret = create_purchase_return(
            self.tenant,
            original_invoice=inv,
            partner=self.supplier,
            return_date="2026-07-10",
            lines=[{"product": self.product.id, "quantity": 1, "unit_price": 100}],
        )
        self.assertEqual(ret.return_mode, PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED)

        post_purchase_return(ret, user=self.user)
        ret.refresh_from_db()
        self.assertTrue(ret.is_posted)
        self.assertIsNotNone(ret.journal_id)

    def test_18_invoice_draft_post_on_ineligible_original_says_delete_and_recreate(self):
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)
        item1 = inv.items.order_by("id").first()
        res = self._create_return_api(inv, [{"return_of_item": item1.id, "quantity": "1"}])
        self.assertEqual(res.status_code, 201, res.content)
        ret_id = res.json()["id"]

        with patch("logistics.services.purchase_return_posting._international_invoice_mode_eligible", return_value=False):
            post_res = self._post_return_api(ret_id)
        self.assertEqual(post_res.status_code, 400, post_res.content)
        err = post_res.json()["error"]
        self.assertIn("بالمسار القديم", err)
        self.assertIn("احذف مسودّة المرتجع", err)
        self.assertFalse(PurchaseInvoice.objects.get(pk=ret_id).is_posted)

    def test_19_supplier_share_above_clearing_posts_credit_5105(self):
        """حصّة المورد المعكوسة (5723.00) أكبر من تصفية 2110 المعكوسة (5693.00) ⇒ Cr 5105 بالفرق 30.00."""
        inv, item1 = self._three_unit_invoice()
        self.assertEqual(item1.posted_clearing_base, D("5693.00"))
        self.assertEqual(item1.posted_tax_base, D("0.00"))
        # تعديل الحصّة المجمّدة في الاختبار وحده؛ الحارس لا يقارنها بسطر المورد فيمرّ
        PurchaseInvoiceItem.objects.filter(pk=item1.pk).update(posted_supplier_base=D("5723.00"))

        res = self._create_return_api(inv, [{"return_of_item": item1.id, "quantity": "3"}])
        self.assertEqual(res.status_code, 201, res.content)
        ret_id = res.json()["id"]
        post_res = self._post_return_api(ret_id)
        self.assertEqual(post_res.status_code, 200, post_res.content)

        ret = PurchaseInvoice.objects.get(pk=ret_id)
        gr_ir = Account.objects.get(tenant=self.tenant, code=GR_IR_ACCOUNT_CODE)
        var_acc_id = _resolve_price_variance_account_id(self.tenant)
        self.assertEqual(
            Account.objects.get(pk=var_acc_id).code, PRICE_VARIANCE_ACCOUNT_CODE,
        )
        lines = list(JournalLine.objects.filter(journal_id=ret.journal_id))
        self.assertEqual(
            sum((l.debit for l in lines), D("0.00")),
            sum((l.credit for l in lines), D("0.00")),
        )
        ap_line = JournalLine.objects.get(journal_id=ret.journal_id, partner=self.supplier)
        self.assertEqual((ap_line.debit, ap_line.credit), (D("5723.00"), D("0.00")))
        clr_line = JournalLine.objects.get(journal_id=ret.journal_id, account=gr_ir)
        self.assertEqual((clr_line.debit, clr_line.credit), (D("0.00"), D("5693.00")))
        var_line = JournalLine.objects.get(journal_id=ret.journal_id, account_id=var_acc_id)
        self.assertEqual((var_line.debit, var_line.credit), (D("0.00"), D("30.00")))
        self.assertEqual(len(lines), 3)

    def test_20_two_lines_same_item_in_one_return_carry_running_supplier_share(self):
        """سطران للبند نفسه (1 + 1): الثاني يطرح ما عكسه الأول داخل المرتجع نفسه."""
        inv, item1 = self._three_unit_invoice()
        res = self._create_return_api(
            inv,
            [
                {"return_of_item": item1.id, "quantity": "1"},
                {"return_of_item": item1.id, "quantity": "1"},
            ],
        )
        self.assertEqual(res.status_code, 201, res.content)
        ret_id = res.json()["id"]
        # الإنشاء يجمع أسطر البند الواحد في سطرٍ واحد (`_resolve_invoice_return_lines`: agg_by_item)؛
        # يُقسم هنا إلى سطرين ليُختبر الجاري في الترحيل على مسودّةٍ بسطرين للبند نفسه.
        only = PurchaseInvoiceItem.objects.get(invoice_id=ret_id)
        self.assertEqual(only.quantity, D("2.0000"))
        PurchaseInvoiceItem.objects.filter(pk=only.pk).update(quantity=D("1"))
        only.pk = None
        only.quantity = D("1")
        only.save()

        post_res = self._post_return_api(ret_id)
        self.assertEqual(post_res.status_code, 200, post_res.content)

        ret = PurchaseInvoice.objects.get(pk=ret_id)
        ap_line = JournalLine.objects.get(journal_id=ret.journal_id, partner=self.supplier)
        self.assertEqual(ap_line.debit, D("695.33"))
        self.assertEqual(ap_line.amount_currency, D("198.67"))
        ret_items = list(PurchaseInvoiceItem.objects.filter(invoice_id=ret_id).order_by("id"))
        self.assertEqual(
            [it.posted_supplier_base for it in ret_items], [D("347.67"), D("347.66")],
        )
        self.assertEqual(
            [it.posted_supplier_amount_currency for it in ret_items], [D("99.33"), D("99.34")],
        )

    def test_21_supplier_currency_code_cleared_after_draft_blocks_post(self):
        inv, item1 = self._three_unit_invoice()
        res = self._create_return_api(inv, [{"return_of_item": item1.id, "quantity": "1"}])
        self.assertEqual(res.status_code, 201, res.content)
        draft = PurchaseInvoice.objects.get(pk=res.json()["id"])

        supplier_line = JournalLine.objects.filter(
            journal_id=inv.journal_id,
            partner=self.supplier,
            account_id=inv.partner.linked_account_id,
            credit__gt=0,
        ).order_by("-id").first()
        self.assertNotEqual(supplier_line.amount_currency, D("0.00"))
        JournalLine.objects.filter(pk=supplier_line.pk).update(currency_code="")

        journals_before = JournalHeader.objects.filter(tenant_id=self.tenant.TenantID).count()
        with self.assertRaises(ValidationError) as ctx:
            post_purchase_return(draft, user=self.user)
        self.assertIn("رمز عملة حصّة المورد", " ".join(ctx.exception.messages))
        self.assertEqual(
            JournalHeader.objects.filter(tenant_id=self.tenant.TenantID).count(), journals_before,
        )
        draft.refresh_from_db()
        self.assertFalse(draft.is_posted)
        self.assertIsNone(draft.journal_id)

    def test_22_international_posted_before_supplier_share_freeze_stays_legacy(self):
        """دولية مؤهَّلة (2110، سعر 1) رُحّلت قبل M3d-2b فلا حصّة مورد مجمّدة على أي بند: تُرجَع legacy."""
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)
        self.assertGreater(open_goods_clearing(inv)[1], D("0"))
        PurchaseInvoiceItem.objects.filter(invoice=inv).update(
            posted_supplier_base=None, posted_supplier_amount_currency=None,
        )
        wh = Warehouse.objects.get(tenant=self.tenant, is_default=True)
        record_stock_movement(
            product=self.product,
            movement_type="IN",
            quantity=D("2"),
            unit_cost=D("100"),
            reference_type="ADJUSTMENT",
            reference_id=1,
            movement_date="2026-07-08",
            tenant=self.tenant,
            warehouse=wh,
        )

        ret = create_purchase_return(
            self.tenant,
            original_invoice=inv,
            partner=self.supplier,
            return_date="2026-07-10",
            lines=[{"product": self.product.id, "quantity": 1, "unit_price": 100}],
        )
        self.assertEqual(ret.return_mode, PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED)

        post_purchase_return(ret, user=self.user)
        ret.refresh_from_db()
        self.assertTrue(ret.is_posted)
        self.assertIsNotNone(ret.journal_id)

    def test_23_invoice_draft_post_blocked_after_legacy_return_posted_on_original(self):
        """مسودّة فاتورة أُنشئت ثم رُحّل مرتجع قديم على الأصل قبلها: ترحيلها يُرفض بـ«احذف مسودّة المرتجع»."""
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)
        item1 = inv.items.order_by("id").first()
        res = self._create_return_api(inv, [{"return_of_item": item1.id, "quantity": "1"}])
        self.assertEqual(res.status_code, 201, res.content)
        draft_id = res.json()["id"]

        wh = Warehouse.objects.get(tenant=self.tenant, is_default=True)
        record_stock_movement(
            product=self.product,
            movement_type="IN",
            quantity=D("2"),
            unit_cost=D("100"),
            reference_type="ADJUSTMENT",
            reference_id=1,
            movement_date="2026-07-08",
            tenant=self.tenant,
            warehouse=wh,
        )
        legacy_ret = create_purchase_return(
            self.tenant,
            original_invoice=None,
            partner=self.supplier,
            return_date="2026-07-09",
            invoice_number="PRET-LEG-AFTER-DRAFT",
            lines=[{"product": self.product.id, "quantity": 1, "unit_price": 100}],
        )
        PurchaseInvoice.objects.filter(pk=legacy_ret.pk).update(
            return_mode=PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED,
            original_invoice=inv,
            currency=inv.currency,
            exchange_rate=inv.exchange_rate,
        )
        legacy_ret.refresh_from_db()
        post_purchase_return(legacy_ret, user=self.user)

        journals_before = JournalHeader.objects.filter(tenant_id=self.tenant.TenantID).count()
        post_res = self._post_return_api(draft_id)
        self.assertEqual(post_res.status_code, 400, post_res.content)
        self.assertIn("احذف مسودّة المرتجع", post_res.json()["error"])
        self.assertEqual(
            JournalHeader.objects.filter(tenant_id=self.tenant.TenantID).count(), journals_before,
        )
        self.assertFalse(PurchaseInvoice.objects.get(pk=draft_id).is_posted)

    def test_24_supplier_linked_account_changed_after_post_blocks_return(self):
        """تغيّر حساب المورد المربوط بعد ترحيل الدولية: يُرفض الإنشاء والترحيل قبل أي قيد."""
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)
        item1 = inv.items.order_by("id").first()
        res = self._create_return_api(inv, [{"return_of_item": item1.id, "quantity": "1"}])
        self.assertEqual(res.status_code, 201, res.content)
        draft_id = res.json()["id"]

        new_ap = Account.objects.create(
            tenant=self.tenant, code="AP-NEW", name="ذمم المورد الجديدة",
            account_type="Liability", is_active=True)
        Partner.objects.filter(pk=self.supplier.pk).update(linked_account=new_ap)

        returns_before = PurchaseInvoice.objects.filter(original_invoice=inv, is_return=True).count()
        create_blocked = self._create_return_api(inv, [{"return_of_item": item1.id, "quantity": "1"}])
        self.assertEqual(create_blocked.status_code, 400, create_blocked.content)
        self.assertIn("حساب المورد المربوط", create_blocked.json()["error"])
        self.assertEqual(
            PurchaseInvoice.objects.filter(original_invoice=inv, is_return=True).count(), returns_before,
        )

        journals_before = JournalHeader.objects.filter(tenant_id=self.tenant.TenantID).count()
        post_blocked = self._post_return_api(draft_id)
        self.assertEqual(post_blocked.status_code, 400, post_blocked.content)
        self.assertIn("حساب المورد المربوط", post_blocked.json()["error"])
        self.assertEqual(
            JournalHeader.objects.filter(tenant_id=self.tenant.TenantID).count(), journals_before,
        )
        self.assertFalse(PurchaseInvoice.objects.get(pk=draft_id).is_posted)


class LocalFinalReceiptAfterInvoiceReturnTest(_AccrualAdjustBase):
    """الاستلام الأخير المكمِّل بعد مرتجع فاتورة محلي جزئي (بلا GRR)."""

    def test_final_receipt_after_invoice_return_uses_100_and_zeroes_2110(self):
        loc = PurchaseInvoice.objects.create(
            tenant=self.tenant,
            invoice_number="PINV-LOC-FIN-1",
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
        loc_item = PurchaseInvoiceItem.objects.create(
            invoice=loc,
            product=self.product,
            name=self.product.name_ar,
            quantity=D("4"),
            unit_price=D("100.00"),
            total_price=D("400.00"),
            is_taxable=False,
        )
        post_loc = self.client.post(
            f"/api/logistics/purchase-invoices/{loc.pk}/post-to-accounting/",
            {"receive_on_post": False},
            format="json",
            **self.h,
        )
        self.assertEqual(post_loc.status_code, 201, post_loc.content)
        loc.refresh_from_db()

        wh = Warehouse.objects.get(tenant=self.tenant, is_default=True)
        # استلام جزئي أول: 2 وحدة
        receive_purchase_invoice(
            loc,
            lines=[{"item_id": loc_item.id, "quantity": D("2"), "warehouse_id": wh.id}],
            user=self.user,
        )

        # مرتجع فاتورة بكمية 1 من غير المستلَم (بلا GRR)
        ret_res = self.client.post(
            "/api/logistics/purchase-invoices/returns/",
            {
                "original_invoice": loc.pk,
                "supplier": loc.partner_id,
                "return_date": "2026-07-10",
                "ship_goods_on_post": False,
                "lines": [{"return_of_item": loc_item.id, "quantity": "1"}],
            },
            format="json",
            **self.h,
        )
        self.assertEqual(ret_res.status_code, 201, ret_res.content)
        ret_id = ret_res.json()["id"]
        post_ret = self.client.post(
            f"/api/logistics/purchase-invoices/{ret_id}/post-to-accounting/",
            {},
            format="json",
            **self.h,
        )
        self.assertEqual(post_ret.status_code, 200, post_ret.content)
        self.assertFalse(GoodsReturn.objects.filter(tenant=self.tenant, auto_created_by_id=ret_id).exists())

        _acc, _total_2110, open_before_final = open_goods_clearing(loc)
        self.assertEqual(open_before_final, D("100.00"))

        # الاستلام الأخير المكمِّل: 1 وحدة
        final_recv = receive_purchase_invoice(
            loc,
            lines=[{"item_id": loc_item.id, "quantity": D("1"), "warehouse_id": wh.id}],
            user=self.user,
        )
        final_journal = final_recv["journal"]
        self.assertIsNotNone(final_journal)

        gr_ir = Account.objects.get(tenant=self.tenant, code=GR_IR_ACCOUNT_CODE)
        inv_acc = Account.objects.get(tenant=self.tenant, code="1104")
        final_dr_inv = JournalLine.objects.get(journal=final_journal, account=inv_acc)
        final_cr_2110 = JournalLine.objects.get(journal=final_journal, account=gr_ir)
        self.assertEqual(final_dr_inv.debit, D("100.00"))
        self.assertEqual(final_dr_inv.credit, D("0.00"))
        self.assertEqual(final_cr_2110.credit, D("100.00"))
        self.assertEqual(final_cr_2110.debit, D("0.00"))

        last_mv = StockMovement.objects.filter(
            tenant=self.tenant,
            reference_type="PURCHASE_INVOICE",
            reference_id=loc.pk,
            movement_type="IN",
        ).order_by("id").last()
        self.assertIsNotNone(last_mv)
        self.assertEqual(last_mv.quantity, D("1.0000"))
        self.assertEqual(last_mv.unit_cost, D("100"))

        net_2110 = JournalLine.objects.filter(
            tenant=self.tenant,
            account=gr_ir,
        ).filter(
            Q(journal__reference_type__in=("PURCHASE_INVOICE", "PURCHASE_GRN"), journal__reference_id=loc.pk)
            | Q(journal__reference_type="PURCHASE_RETURN", journal__reference_id=ret_id)
        ).aggregate(d=Sum("debit"), c=Sum("credit"))
        net_2110_bal = (net_2110["d"] or D("0.00")) - (net_2110["c"] or D("0.00"))
        self.assertEqual(net_2110_bal, D("0.00"))

        _acc, _total_2110, open_after_final = open_goods_clearing(loc)
        self.assertEqual(open_after_final, D("0.00"))


# دالّة pytest لا صنف: فكستشر `env` من test_purchase_return_posting يبني أصلاً دولياً بلا 2110 لا يوفّره _AccrualAdjustBase.
@pytest.mark.django_db
def test_07_international_without_2110_stays_legacy(env):
    tenant, supplier, product, ap, inv = env
    orig, freight, clearance = _posted_international(tenant, supplier, product, ap, inv)
    assert open_goods_clearing(orig)[1] == D("0")

    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"product": product.id, "quantity": 3, "unit_price": 999}],
    )
    assert ret.return_mode == PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED
    assert ret.grand_total == D("210.00")

    post_purchase_return(ret, user=None)
    ret.refresh_from_db()
    lines = {
        (l.account_id, l.partner_id): (Decimal(str(l.debit)), Decimal(str(l.credit)))
        for l in JournalLine.objects.filter(journal=ret.journal)
    }
    assert lines == {
        (supplier.linked_account_id, supplier.id): (D("210.00"), D("0")),
        (freight.id, None): (D("60.00"), D("0")),
        (clearance.id, None): (D("30.00"), D("0")),
        (inv.id, None): (D("0"), D("300.00")),
    }
