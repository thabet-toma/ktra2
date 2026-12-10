"""اختبارات تفصيل ملخّص دفع فاتورة الشراء (تذكرة PRET-M5c-ORIGINAL-SUMMARY-BREAKDOWN)."""
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from accounting.models import Account
from accounting.services import create_fiscal_year
from logistics.landed_cost import compute_live_purchase_invoice_read_payload
from logistics.models import LogisticsPayment, PurchaseInvoice, PurchaseReturnAllocation
from logistics.services import (
    import_deal_payments_ap_debit,
    pay_purchase_invoice,
    post_purchase_return,
    purchase_invoice_payment_summary,
    purchase_invoice_recorded_paid,
)
from logistics.tests.test_accrual_adjust import _AccrualAdjustBase
from logistics.tests.test_purchase_return_split_m1 import (
    _create_legacy_return,
    _post_local_invoice_via_api,
    env,  # noqa: F401 — fixture reused from M1
)
from logistics.tests.test_purchase_return_split_m3d2b import _TwoItemInternationalMixin
from logistics.tests.test_purchase_return_split_m4a import (
    _api_client,
    _setup_std_invoice_and_return,
)
from logistics.tests.test_purchase_return_split_m4b import _post_simple_invoice
from logistics.tests.test_purchase_return_split_m4c import (
    _post_refund_api,
    _setup_case_3,
)
from logistics.tests.test_purchase_return_split_m5b import _setup_refunded_case_3
from partners.models import Partner
from sales.models import CreditDebitNote, CustomerPayment, PartyRefundAllocation
from sales.services.note_allocation import allocate_note
from tenants.services import create_company

pytestmark = pytest.mark.django_db

D = Decimal

_NEW_DETAIL_KEYS = (
    "cash_paid",
    "applied_credit",
    "returns_total",
    "net_payable",
    "refunded_total",
)


def _detail_json(client, headers, pk):
    res = client.get(f"/api/logistics/purchase-invoices/{pk}/", **headers)
    assert res.status_code == 200, res.content
    return res.json()


def _create_posted_debit_note_on_invoice(client, headers, partner_id, invoice_id, amount):
    payload = {
        "note_date": "2026-06-05",
        "note_type": "debit",
        "partner": partner_id,
        "amount": str(amount),
        "reason": "خصم مورد M5c",
    }
    if invoice_id is not None:
        payload["related_purchase_invoice"] = invoice_id
    create_res = client.post(
        "/api/sales/credit-debit-notes/",
        payload,
        format="json",
        **headers,
    )
    assert create_res.status_code == 201, create_res.content
    note_id = create_res.json()["id"]
    post_res = client.post(
        f"/api/sales/credit-debit-notes/{note_id}/post/",
        {},
        format="json",
        **headers,
    )
    assert post_res.status_code == 200, post_res.content
    return post_res.json()


def test_01_case_1_cash_paid_unallocated_return_then_refunds(env):
    """الحالة 1: 464 نقداً + مرتجع 232 بلا تخصيص، ثم استرداد 100 (مع مسودّة 50) ثم 132."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M5C-01")
    pay_purchase_invoice(
        orig,
        cash=D("464.00"),
        cash_account_id=cash.id,
        payment_date="2026-06-02",
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()

    client, headers = _api_client(tenant)
    detail = _detail_json(client, headers, orig.pk)
    assert detail["payable_total"] == "464.00"
    assert detail["cash_paid"] == "464.00"
    assert detail["applied_credit"] == "0.00"
    assert detail["returns_allocated"] == "0.00"
    assert detail["returns_total"] == "232.00"
    assert detail["net_payable"] == "232.00"
    assert detail["refunded_total"] == "0.00"
    assert detail["due_from_supplier"] == "232.00"
    assert detail["amount_paid"] == "464.00"
    assert detail["remaining_balance"] == "0.00"

    # استرداد مسودّة 50 لا يُحتسب + استرداد مرحّل 100 يُحتسب
    draft_res = _post_refund_api(
        client,
        headers,
        partner_id=supplier.pk,
        amount="50",
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[{"source": "purchase_return", "id": ret.pk, "amount": "50"}],
        auto_post=False,
    )
    assert draft_res.status_code == 201, draft_res.content
    assert draft_res.json()["is_posted"] is False

    ref1_res = _post_refund_api(
        client,
        headers,
        partner_id=supplier.pk,
        amount="100",
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[{"source": "purchase_return", "id": ret.pk, "amount": "100"}],
        auto_post=False,
    )
    assert ref1_res.status_code == 201, ref1_res.content
    post1 = client.post(
        f"/api/sales/payments/{ref1_res.json()['id']}/post/", {}, format="json", **headers,
    )
    assert post1.status_code == 200, post1.content

    detail1 = _detail_json(client, headers, orig.pk)
    assert detail1["refunded_total"] == "100.00"
    assert detail1["due_from_supplier"] == "132.00"

    # استرداد الباقي 132
    ref2_res = _post_refund_api(
        client,
        headers,
        partner_id=supplier.pk,
        amount="132",
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[{"source": "purchase_return", "id": ret.pk, "amount": "132"}],
        auto_post=False,
    )
    assert ref2_res.status_code == 201, ref2_res.content
    post2 = client.post(
        f"/api/sales/payments/{ref2_res.json()['id']}/post/", {}, format="json", **headers,
    )
    assert post2.status_code == 200, post2.content

    detail2 = _detail_json(client, headers, orig.pk)
    assert detail2["refunded_total"] == "232.00"
    assert detail2["due_from_supplier"] == "0.00"


def test_02_case_2_unpaid_auto_allocated(env):
    """الحالة 2: 464 غير مدفوعة + مرتجع 232 مخصّص تلقائياً."""
    tenant, supplier, product, _ap, _inv, _cash = env
    orig, _item, _ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M5C-02", post_return=True,
    )

    client, headers = _api_client(tenant)
    detail = _detail_json(client, headers, orig.pk)
    assert detail["cash_paid"] == "0.00"
    assert detail["applied_credit"] == "232.00"
    assert detail["returns_allocated"] == "232.00"
    assert detail["returns_total"] == "232.00"
    assert detail["net_payable"] == "232.00"
    assert detail["refunded_total"] == "0.00"
    assert detail["due_from_supplier"] == "0.00"
    assert detail["amount_paid"] == "232.00"
    assert detail["remaining_balance"] == "232.00"


def test_03_case_3_partial_cash_then_manual_allocation_elsewhere(env):
    """الحالة 3: نقد 300 + مرتجع 232 (تلقائي 164)، ثم تخصيص يدوي 40 على فاتورة B."""
    tenant, supplier, product, _cash, orig, ret = _setup_case_3(env, number="PINV-M5C-03")
    client, headers = _api_client(tenant)

    detail_before = _detail_json(client, headers, orig.pk)
    assert detail_before["cash_paid"] == "300.00"
    assert detail_before["applied_credit"] == "164.00"
    assert detail_before["returns_allocated"] == "164.00"
    assert detail_before["returns_total"] == "232.00"
    assert detail_before["net_payable"] == "232.00"
    assert detail_before["refunded_total"] == "0.00"
    assert detail_before["due_from_supplier"] == "68.00"

    inv_b = _post_simple_invoice(
        tenant, supplier, product,
        number="PINV-M5C-03-B", unit_price=D("200.00"), invoice_date="2026-06-12",
    )
    alloc_res = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/allocate-return/",
        {"invoice_id": inv_b.pk, "amount": "40.00"},
        format="json",
        **headers,
    )
    assert alloc_res.status_code == 200, alloc_res.content

    detail_after = _detail_json(client, headers, orig.pk)
    assert detail_after["applied_credit"] == "164.00"
    assert detail_after["due_from_supplier"] == "28.00"

    detail_b = _detail_json(client, headers, inv_b.pk)
    assert detail_b["applied_credit"] == "40.00"
    assert detail_b["returns_allocated"] == "40.00"


def test_04_debit_note_counts_as_applied_credit(env):
    """نقد 100 + إشعار مدين مخصّص 50 + مرتجع مخصّص 80 ⇒ cash_paid=100, applied_credit=130."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M5C-04",
        items_data=[
            {
                "product": product,
                "name": product.name_ar,
                "quantity": D("4"),
                "unit_price": D("80"),
                "total_price": D("320"),
            }
        ],
        receive_on_post=False,
    )
    pay_purchase_invoice(
        orig,
        cash=D("100.00"),
        cash_account_id=cash.id,
        payment_date="2026-06-02",
        user=tenant._owner,
    )
    client, headers = _api_client(tenant)
    _create_posted_debit_note_on_invoice(client, headers, supplier.pk, orig.pk, "50.00")

    orig_item = orig.items.get()
    from logistics.services import create_purchase_return

    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)

    detail = _detail_json(client, headers, orig.pk)
    assert detail["cash_paid"] == "100.00"
    assert detail["applied_credit"] == "130.00"
    assert detail["returns_allocated"] == "80.00"
    assert detail["amount_paid"] == "230.00"
    assert detail["remaining_balance"] == "90.00"


def test_05_return_document_keys(env):
    """مرتجع الفاتورة المرحّل (الحالة 3 المستردّة): المفاتيح الجديدة بقيم D3."""
    _tenant, client, headers, ret = _setup_refunded_case_3(env, number="PINV-M5C-05")
    detail = _detail_json(client, headers, ret.pk)
    assert detail["payable_total"] == "232.00"
    assert detail["cash_paid"] == "0.00"
    assert detail["applied_credit"] == "0.00"
    assert detail["returns_allocated"] == "0.00"
    assert detail["returns_total"] == "0.00"
    assert detail["net_payable"] == "232.00"
    assert detail["refunded_total"] == "68.00"
    assert detail["due_from_supplier"] == "0.00"


def _assert_recorded_invariant(
    inv,
    *,
    expected_cash_paid,
    expected_applied_credit,
    expected_amount_paid,
    expected_remaining,
    expected_status,
):
    fresh = PurchaseInvoice.objects.get(pk=inv.pk)
    summary = purchase_invoice_payment_summary(fresh)
    expected_total_paid = (
        purchase_invoice_recorded_paid(fresh) + import_deal_payments_ap_debit(fresh)
    ).quantize(D("0.01"))
    assert (summary["cash_paid"] + summary["applied_credit"]).quantize(D("0.01")) == expected_total_paid
    assert summary["cash_paid"] == expected_cash_paid
    assert summary["applied_credit"] == expected_applied_credit
    assert summary["amount_paid"] == expected_amount_paid
    assert summary["remaining_balance"] == expected_remaining
    assert summary["payment_status"] == expected_status
    return summary


def test_06_invariant_recorded_paid_equals_cash_plus_credit(env):
    """الثابت: recorded_paid + deal_paid == cash_paid + applied_credit على الأصليات والمسودّات والمرتجع القديم."""
    tenant, supplier, product, _ap, _inv, cash = env

    # 1) الحالة 1 + الحالة 2 + الحالة 3
    orig1, _i1, _r1 = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M5C-06-1")
    pay_purchase_invoice(
        orig1, cash=D("464.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    post_purchase_return(orig1.return_invoices.get(), user=tenant._owner)
    _assert_recorded_invariant(
        orig1,
        expected_cash_paid=D("464.00"),
        expected_applied_credit=D("0.00"),
        expected_amount_paid=D("464.00"),
        expected_remaining=D("0.00"),
        expected_status="paid",
    )

    orig2, _i2, _r2 = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M5C-06-2", post_return=True,
    )
    _assert_recorded_invariant(
        orig2,
        expected_cash_paid=D("0.00"),
        expected_applied_credit=D("232.00"),
        expected_amount_paid=D("232.00"),
        expected_remaining=D("232.00"),
        expected_status="partially_paid",
    )

    _t3, _s3, _p3, _c3, orig3, _r3 = _setup_case_3(env, number="PINV-M5C-06-3")
    _assert_recorded_invariant(
        orig3,
        expected_cash_paid=D("300.00"),
        expected_applied_credit=D("164.00"),
        expected_amount_paid=D("464.00"),
        expected_remaining=D("0.00"),
        expected_status="paid",
    )

    # 2) مسودّة فاتورة محلية
    draft_inv = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PINV-M5C-06-DRF",
        invoice_date="2026-06-03",
        partner=supplier,
        currency=tenant._cur,
        exchange_rate=D("1"),
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        subtotal=D("150.00"),
        grand_total=D("150.00"),
        is_posted=False,
        status="draft",
    )
    draft_summary = _assert_recorded_invariant(
        draft_inv,
        expected_cash_paid=D("0.00"),
        expected_applied_credit=D("0.00"),
        expected_amount_paid=D("0.00"),
        expected_remaining=D("150.00"),
        expected_status="unpaid",
    )
    assert draft_summary["net_payable"] == D("150.00")

    # 3) مرتجع قديم مجمّع (legacy_combined)
    leg_orig = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M5C-06-LEG",
        items_data=[
            {
                "product": product,
                "name": product.name_ar,
                "quantity": D("2"),
                "unit_price": D("100"),
                "total_price": D("200"),
            }
        ],
        receive_on_post=True,
    )
    legacy_ret = _create_legacy_return(
        tenant,
        original_invoice=leg_orig,
        partner=supplier,
        return_date="2026-06-16",
        invoice_number="PRET-M5C-06-LEG",
        lines=[{"product": product.id, "quantity": D("1"), "unit_price": D("100")}],
    )
    post_purchase_return(legacy_ret, user=tenant._owner)
    _assert_recorded_invariant(
        legacy_ret,
        expected_cash_paid=D("0.00"),
        expected_applied_credit=D("0.00"),
        expected_amount_paid=D("0.00"),
        expected_remaining=D("100.00"),
        expected_status="unpaid",
    )
    leg_orig_summary = _assert_recorded_invariant(
        leg_orig,
        expected_cash_paid=D("0.00"),
        expected_applied_credit=D("0.00"),
        expected_amount_paid=D("0.00"),
        expected_remaining=D("200.00"),
        expected_status="unpaid",
    )
    assert leg_orig_summary["returns_total"] == D("0.00")

    # 4) فاتورة بإشعار مدين مخصّص (مثل test_04)
    cdn_inv = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M5C-06-CDN",
        items_data=[
            {
                "product": product,
                "name": product.name_ar,
                "quantity": D("2"),
                "unit_price": D("100"),
                "total_price": D("200"),
            }
        ],
        receive_on_post=False,
    )
    pay_purchase_invoice(
        cdn_inv, cash=D("50.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    client, headers = _api_client(tenant)
    _create_posted_debit_note_on_invoice(client, headers, supplier.pk, cdn_inv.pk, "40.00")
    _assert_recorded_invariant(
        cdn_inv,
        expected_cash_paid=D("50.00"),
        expected_applied_credit=D("40.00"),
        expected_amount_paid=D("90.00"),
        expected_remaining=D("110.00"),
        expected_status="partially_paid",
    )


class Test06InternationalInvariantM5c(_TwoItemInternationalMixin, _AccrualAdjustBase):
    """الثابت نفسه على الفاتورة الدولية (m4a test_12) ومسودتها الحيّة."""

    def test_06_international_invoice_invariant(self):
        self._prepare_two_item_deal()
        # دفعة صفقة مرحّلة جزئيّاً (500$ × 3.5 = 1750.00 ₪) + متبقّي مؤكّد (800$ × 3.5 = 2800.00 ₪)
        # فيبقى رصيد مفتوح 2800.00 يسمح بالتخصيص التلقائي الكامل للمرتجع (1050.00).
        pay1 = LogisticsPayment.objects.get(deal=self.deal)
        LogisticsPayment.objects.filter(pk=pay1.pk).update(
            amount=D("500"), transfer_date="2026-06-05",
        )
        LogisticsPayment.objects.create(
            deal=self.deal, amount=D("800"), usd_to_ils=D("3.5"), status="Confirmed",
        )
        deal_pay_res = self.client.post(
            f"/api/logistics/deals/{self.deal.pk}/post_payment/{pay1.pk}/",
            {"cash_box_external_id": "adj-box"},
            format="json",
            **self.h,
        )
        self.assertEqual(deal_pay_res.status_code, 200, deal_pay_res.content)

        draft_intl = self._invoice(post=False, receive=False)
        draft_res = self.client.get(
            f"/api/logistics/purchase-invoices/{draft_intl.pk}/", **self.h,
        )
        self.assertEqual(draft_res.status_code, 200, draft_res.content)
        self.assertEqual(draft_res.json()["net_payable"], draft_res.json()["payable_total"])
        draft_intl.delete()

        inv = self._invoice(post=True, receive=False)
        item1 = inv.items.order_by("id").first()

        res = self.client.post(
            "/api/logistics/purchase-invoices/returns/",
            {
                "original_invoice": inv.pk,
                "supplier": inv.partner_id,
                "return_date": "2026-07-10",
                "lines": [{"return_of_item": item1.id, "quantity": "3"}],
            },
            format="json",
            **self.h,
        )
        self.assertEqual(res.status_code, 201, res.content)
        ret_id = res.json()["id"]
        post_res = self.client.post(
            f"/api/logistics/purchase-invoices/{ret_id}/post-to-accounting/",
            {},
            format="json",
            **self.h,
        )
        self.assertEqual(post_res.status_code, 200, post_res.content)

        fresh = PurchaseInvoice.objects.get(pk=inv.pk)
        summary = purchase_invoice_payment_summary(fresh)
        expected_total_paid = (
            purchase_invoice_recorded_paid(fresh) + import_deal_payments_ap_debit(fresh)
        ).quantize(D("0.01"))
        self.assertEqual(
            (summary["cash_paid"] + summary["applied_credit"]).quantize(D("0.01")),
            expected_total_paid,
        )
        self.assertEqual(summary["cash_paid"], D("1750.00"))
        self.assertEqual(summary["returns_allocated"], D("1050.00"))
        self.assertEqual(summary["applied_credit"], D("1050.00"))
        self.assertEqual(summary["returns_total"], D("1050.00"))
        self.assertEqual(summary["amount_paid"], D("2800.00"))
        self.assertEqual(summary["remaining_balance"], D("1750.00"))
        self.assertEqual(summary["payment_status"], "partially_paid")

        detail = _detail_json(self.client, self.h, inv.pk)
        self.assertEqual(detail["payable_total"], "4550.00")
        self.assertEqual(detail["cash_paid"], "1750.00")
        self.assertEqual(detail["applied_credit"], "1050.00")
        self.assertEqual(detail["returns_allocated"], "1050.00")
        self.assertEqual(detail["returns_total"], "1050.00")
        self.assertEqual(detail["net_payable"], "3500.00")
        self.assertEqual(detail["amount_paid"], "2800.00")
        self.assertEqual(detail["remaining_balance"], "1750.00")
        self.assertEqual(detail["payment_status"], "partially_paid")

    def test_06b_live_draft_updates_stale_stored_net_payable(self):
        """F1: مسودة دولية بقيمة مخزّنة قديمة يُحدَّث `net_payable` فيها من الحساب الحيّ."""
        self._prepare_two_item_deal()
        draft_intl = self._invoice(post=False, receive=False)
        PurchaseInvoice.objects.filter(pk=draft_intl.pk).update(grand_total=D("100.00"))
        stale_draft = PurchaseInvoice.objects.get(pk=draft_intl.pk)
        self.assertIsNotNone(compute_live_purchase_invoice_read_payload(stale_draft))
        stored_net_payable = str(purchase_invoice_payment_summary(stale_draft)["net_payable"])
        self.assertEqual(stored_net_payable, "100.00")

        detail = _detail_json(self.client, self.h, draft_intl.pk)
        self.assertEqual(detail["payable_total"], "9200.00")
        self.assertEqual(detail["net_payable"], detail["payable_total"])
        self.assertNotEqual(detail["net_payable"], stored_net_payable)


def test_07_tenant_isolation(env):
    """عزل الشركة: تخصيص/استرداد/مرتجع/إشعار باسم شركة أخرى لا يدخل الملخّص."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M5C-07")
    pay_purchase_invoice(
        orig, cash=D("300.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()

    other_owner = tenant._owner.__class__.objects.create_user(username="m5c_other", password="x")
    other_tenant = create_company("شركة أخرى M5c", other_owner)
    create_fiscal_year(other_tenant, 2026)
    other_ap = Account.objects.filter(tenant=other_tenant, code="2101").first()
    other_cash = Account.objects.create(
        tenant=other_tenant, code="1110-M5C", name="صندوق آخر",
        account_type="Asset", is_active=True,
    )
    other_supplier = Partner.objects.create(
        tenant=other_tenant, name="مورد آخر", partner_type="Supplier", linked_account=other_ap,
    )
    other_ret = PurchaseInvoice.objects.create(
        tenant=other_tenant,
        invoice_number="PRET-M5C-OTHER",
        invoice_date="2026-06-15",
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        partner=other_supplier,
        currency=tenant._cur,
        exchange_rate=D("1"),
        is_return=True,
        original_invoice=orig,
        return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
        grand_total=D("90.00"),
        is_posted=True,
        status="completed",
    )
    PurchaseReturnAllocation.objects.create(
        tenant=other_tenant,
        purchase_return=other_ret,
        invoice=orig,
        amount=D("90.00"),
        amount_base=D("90.00"),
    )
    foreign_refund = CustomerPayment.objects.create(
        tenant=other_tenant,
        partner=other_supplier,
        kind=CustomerPayment.KIND_RECEIPT,
        payment_date="2026-06-21",
        amount=D("50.00"),
        currency=tenant._cur,
        exchange_rate=D("1"),
        cash_or_bank_account=other_cash,
        is_posted=True,
    )
    PartyRefundAllocation.objects.create(
        tenant=other_tenant,
        refund=foreign_refund,
        source_purchase_return=ret,
        amount=D("50.00"),
        amount_base=D("50.00"),
    )

    # محاولة إنشاء/تخصيص إشعار مدين من الشركة الأخرى على فاتورة هذه الشركة عبر المساعد/الـAPI تُرفض
    from rest_framework.test import APIClient

    other_client = APIClient()
    other_client.force_authenticate(user=other_owner)
    other_headers = {"HTTP_X_TENANT_ID": str(other_tenant.TenantID)}
    cdn_res = other_client.post(
        "/api/sales/credit-debit-notes/",
        {
            "note_date": "2026-06-20",
            "note_type": "debit",
            "partner": other_supplier.pk,
            "amount": "40.00",
            "reason": "عزل",
            "related_purchase_invoice": orig.pk,
        },
        format="json",
        **other_headers,
    )
    assert cdn_res.status_code == 400
    other_note = _create_posted_debit_note_on_invoice(
        other_client, other_headers, other_supplier.pk, None, "40.00",
    )
    other_note_obj = CreditDebitNote.objects.get(pk=other_note["id"])
    with pytest.raises(ValidationError):
        allocate_note(
            other_note_obj,
            [{"kind": "purchase_invoice", "id": orig.pk, "amount": "40.00"}],
        )

    client, headers = _api_client(tenant)
    detail = _detail_json(client, headers, orig.pk)
    assert detail["applied_credit"] == "164.00"
    assert detail["returns_allocated"] == "164.00"
    assert detail["returns_total"] == "232.00"
    assert detail["refunded_total"] == "0.00"
    assert detail["due_from_supplier"] == "68.00"


def test_08_list_shape_unchanged(env):
    """صفّ القائمة للأصلية في الحالة 1 لا يحمل الحقول التفصيلية الجديدة."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M5C-08")
    pay_purchase_invoice(
        orig,
        cash=D("464.00"),
        cash_account_id=cash.id,
        payment_date="2026-06-02",
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)

    client, headers = _api_client(tenant)
    list_res = client.get("/api/logistics/purchase-invoices/", **headers)
    assert list_res.status_code == 200, list_res.content
    rows = {r["id"]: r for r in list_res.json()["results"]}
    assert orig.pk in rows
    orig_row = rows[orig.pk]
    for key in _NEW_DETAIL_KEYS:
        assert key not in orig_row, f"Unexpected detail key {key!r} in list row"
