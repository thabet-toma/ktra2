"""اختبارات ربط مرتجع الشراء وسند استرداده ووسم شحنته في كشف حساب المورد (PRET-M5d)."""
from decimal import Decimal

import pytest

from accounting.models import JournalHeader, JournalLine
from accounting.services import partner_account_statement
from logistics.domain.party_accruals import journal_reference_shipment_labels
from logistics.models import PurchaseInvoice
from logistics.services import create_purchase_return, pay_purchase_invoice, post_purchase_return
from sales.models import CustomerPayment
from sales.services import post_customer_payment
from sales.services.party_surplus import attach_refund_sources
from logistics.tests.test_accrual_adjust import _AccrualAdjustBase
from logistics.tests.test_purchase_return_split_m1 import (
    _create_legacy_return,
    _post_local_invoice_via_api,
    _setup_tenant,
    env,  # noqa: F401 — fixture reused from M1
)
from logistics.tests.test_purchase_return_split_m3d2b import _TwoItemInternationalMixin
from logistics.tests.test_purchase_return_split_m4a import (
    _api_client,
    _setup_std_invoice_and_return,
)
from logistics.tests.test_purchase_return_split_m4b import _create_posted_free_return
from logistics.tests.test_purchase_return_split_m4c import (
    _post_refund_api,
    _setup_case_3,
)
from logistics.tests.test_purchase_return_split_m5b import _setup_refunded_case_3

pytestmark = pytest.mark.django_db

D = Decimal


def _statement_rows(client, headers, partner_id, *, ordering="oldest"):
    res = client.get(
        f"/api/partners/{partner_id}/statement/?ordering={ordering}",
        **headers,
    )
    assert res.status_code == 200, res.content
    return res.json()


def test_01_invoice_return_row_has_number_kind_and_joins_original(env):
    """سطر PURCHASE_RETURN في كشف المورد يحمل رقمه ونوعه وينضمّ لمرساة فاتورته الأصلية."""
    tenant, supplier, product, _ap, _inv, _cash = env
    orig, _item, ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M5D-01", post_return=True,
    )
    ret.refresh_from_db()

    client, headers = _api_client(tenant)
    stmt = _statement_rows(client, headers, supplier.pk)
    rows = stmt["results"]

    (orig_row,) = [r for r in rows if r["reference_type"] == "PURCHASE_INVOICE"]
    (ret_row,) = [r for r in rows if r["reference_type"] == "PURCHASE_RETURN"]

    expected_key = f"PURCHASE_INVOICE:{orig.pk}"
    assert ret_row["document_number"] == ret.invoice_number
    assert ret_row["reference_kind"] == "purchase_return"
    assert ret_row["link_key"] == expected_key
    assert ret_row["link_label"] == orig.invoice_number
    assert ret_row["link_count"] == 1
    assert orig_row["link_key"] == expected_key


def test_02_free_return_anchors_on_itself(env):
    """مرتجع الفاتورة الحرّ بلا أصل يرسو على نفسه (PURCHASE_RETURN:<id>)."""
    tenant, supplier, product, _ap, _inv, _cash = env
    free_ret = _create_posted_free_return(tenant, supplier, product)

    client, headers = _api_client(tenant)
    stmt = _statement_rows(client, headers, supplier.pk)
    (ret_row,) = [r for r in stmt["results"] if r["reference_type"] == "PURCHASE_RETURN"]

    assert ret_row["document_number"] == free_ret.invoice_number
    assert ret_row["reference_kind"] == "purchase_return"
    assert ret_row["link_key"] == f"PURCHASE_RETURN:{free_ret.pk}"
    assert ret_row["link_label"] == free_ret.invoice_number
    assert ret_row["link_count"] == 1


def test_03_legacy_combined_kind(env):
    """المرتجع القديم المجمّع يأخذ reference_kind='purchase_return_legacy' ويرسو على أصله."""
    tenant, supplier, product, _ap, _inv, _cash = env
    orig = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M5D-03",
        items_data=[{
            "product": product,
            "name": product.name_ar,
            "quantity": D("2"),
            "unit_price": D("100"),
            "total_price": D("200"),
        }],
        receive_on_post=True,
    )
    legacy_ret = _create_legacy_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-16",
        invoice_number="PRET-M5D-LEG",
        lines=[{"product": product.id, "quantity": D("1"), "unit_price": D("100")}],
    )
    post_purchase_return(legacy_ret, user=tenant._owner)
    legacy_ret.refresh_from_db()
    assert legacy_ret.return_mode == PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED

    stmt = partner_account_statement(
        tenant_id=tenant.TenantID, partner_id=supplier.pk, is_supplier=True, ordering="oldest",
    )
    (ret_row,) = [r for r in stmt["results"] if r["reference_type"] == "PURCHASE_RETURN"]

    assert ret_row["document_number"] == legacy_ret.invoice_number
    assert ret_row["reference_kind"] == "purchase_return_legacy"
    assert ret_row["link_key"] == f"PURCHASE_INVOICE:{orig.pk}"
    assert ret_row["link_label"] == orig.invoice_number
    assert ret_row["link_count"] == 1


def test_04_refund_receipt_links_to_return_anchor(env):
    """سند الاسترداد من مرتجع فاتورة يرتبط بمرساة المرتجع مع بقاء نص details كما هو."""
    tenant, client, headers, ret = _setup_refunded_case_3(env, number="PINV-M5D-04")
    orig = ret.original_invoice

    stmt = _statement_rows(client, headers, ret.partner_id)
    (receipt_row,) = [r for r in stmt["results"] if r["reference_type"] == "CUSTOMER_PAYMENT"]

    assert receipt_row["link_key"] == f"PURCHASE_INVOICE:{orig.pk}"
    assert receipt_row["link_label"] == orig.invoice_number
    assert receipt_row["link_count"] == 1
    assert receipt_row["link_targets"] == []
    assert receipt_row["details"] == [
        {"text": f"استرداد من مرتجع فاتورة {ret.invoice_number}", "amount": "68.00"}
    ]


def test_04b_duplicate_return_allocations_merge_and_free_return_refund_links_to_return(env):
    """توزيعان على المرتجع نفسه يندمجان في هدف واحد، واسترداد المرتجع الحرّ يرسو على المرتجع."""
    tenant, supplier, product, _ap, _inv, cash = env
    _orig, _item, ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M5D-04B",
    )
    pay_purchase_invoice(
        _orig, cash=D("300.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()

    client, headers = _api_client(tenant)
    dup_res = _post_refund_api(
        client, headers,
        partner_id=supplier.pk,
        amount="68",
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[
            {"source": "purchase_return", "id": ret.pk, "amount": "30"},
            {"source": "purchase_return", "id": ret.pk, "amount": "38"},
        ],
        auto_post=True,
    )
    assert dup_res.status_code == 201, dup_res.content

    free_ret = _create_posted_free_return(tenant, supplier, product)
    free_res = _post_refund_api(
        client, headers,
        partner_id=supplier.pk,
        amount=str(free_ret.grand_total),
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[{"source": "purchase_return", "id": free_ret.pk, "amount": str(free_ret.grand_total)}],
        auto_post=True,
    )
    assert free_res.status_code == 201, free_res.content

    stmt = _statement_rows(client, headers, supplier.pk)
    by_ref = {
        r["reference_id"]: r for r in stmt["results"] if r["reference_type"] == "CUSTOMER_PAYMENT"
    }
    dup_row = by_ref[dup_res.json()["id"]]
    assert dup_row["link_count"] == 1
    assert dup_row["link_key"] == f"PURCHASE_INVOICE:{_orig.pk}"
    assert dup_row["link_targets"] == []

    free_row = by_ref[free_res.json()["id"]]
    assert free_row["link_count"] == 1
    assert free_row["link_key"] == f"PURCHASE_RETURN:{free_ret.pk}"
    assert free_row["link_label"] == free_ret.invoice_number


def test_04c_fx_multi_anchor_refund_uses_amount_base_and_merges_same_original(env):
    """سند استرداد بسعر صرف != 1 على مرتجعين لأصلٍ واحد ومرتجع حرّ يدمج الأصل ويستخدم amount_base."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M5D-04C",
        items_data=[
            {
                "product": product,
                "name": product.name_ar,
                "quantity": D("4"),
                "unit_price": D("100"),
                "total_price": D("400"),
                "is_taxable": True,
                "vat_percent": D("16"),
            }
        ],
        tax_amount=D("64.00"),
        receive_on_post=False,
    )
    orig_item = orig.items.get()
    pay_purchase_invoice(
        orig,
        cash=D("464.00"),
        cash_account_id=cash.id,
        payment_date="2026-06-02",
        user=tenant._owner,
    )
    ret1 = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    post_purchase_return(ret1, user=tenant._owner)
    ret1.refresh_from_db()

    ret2 = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-16",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    post_purchase_return(ret2, user=tenant._owner)
    ret2.refresh_from_db()

    free_ret = _create_posted_free_return(tenant, supplier, product)

    # سند استرداد بسعر صرف 2.5 (يختلف amount عن amount_base) عبر الخدمات القائمة
    refund = CustomerPayment.objects.create(
        tenant=tenant,
        partner=supplier,
        kind=CustomerPayment.KIND_RECEIPT,
        payment_date="2026-06-21",
        amount=D("42.00"),
        currency=tenant._cur,
        exchange_rate=D("2.5"),
        cash_or_bank_account=cash,
    )
    attach_refund_sources(
        refund,
        [
            {"source": "purchase_return", "id": ret1.pk, "amount": "20"},
            {"source": "purchase_return", "id": free_ret.pk, "amount": "10"},
            {"source": "purchase_return", "id": ret2.pk, "amount": "12"},
        ],
        user=tenant._owner,
    )
    post_customer_payment(refund, user=tenant._owner)

    client, headers = _api_client(tenant)
    stmt = _statement_rows(client, headers, supplier.pk)
    (receipt_row,) = [
        r for r in stmt["results"]
        if r["reference_type"] == "CUSTOMER_PAYMENT" and r["reference_id"] == refund.pk
    ]

    assert receipt_row["link_key"] is None
    assert receipt_row["link_count"] == 2
    assert receipt_row["link_targets"] == [
        {
            "key": f"PURCHASE_INVOICE:{orig.pk}",
            "label": orig.invoice_number,
            "amount": "80.00",
            "open": None,
        },
        {
            "key": f"PURCHASE_RETURN:{free_ret.pk}",
            "label": free_ret.invoice_number,
            "amount": "25.00",
            "open": None,
        },
    ]
    assert receipt_row["details"] == [
        {"text": f"استرداد من مرتجع فاتورة {ret1.invoice_number}", "amount": "20.00"},
        {"text": f"استرداد من مرتجع فاتورة {free_ret.invoice_number}", "amount": "10.00"},
        {"text": f"استرداد من مرتجع فاتورة {ret2.invoice_number}", "amount": "12.00"},
    ]


# حارس انحدار (يمرّ على الأصل عمداً؛ يسقط لو أُبدِل `all` بـ `any` في شرط مصادر الاسترداد).
def test_05_mixed_source_refund_stays_unlinked(env):
    """سند استرداد بمصدرين (مرتجع فاتورة + إشعار مدين) يبقى بلا رابط وتبقى تفاصيله."""
    tenant, supplier, _product, cash, _orig, ret = _setup_case_3(env, number="PINV-M5D-05")
    client, headers = _api_client(tenant)

    note_create = client.post(
        "/api/sales/credit-debit-notes/",
        {
            "note_date": "2026-06-05",
            "note_type": "debit",
            "partner": supplier.pk,
            "currency": tenant._cur.pk,
            "exchange_rate": "1",
            "amount": "20.00",
            "reason": "خصم مورد M5d",
        },
        format="json",
        **headers,
    )
    assert note_create.status_code == 201, note_create.content
    note_post = client.post(
        f"/api/sales/credit-debit-notes/{note_create.json()['id']}/post/",
        {},
        format="json",
        **headers,
    )
    assert note_post.status_code == 200, note_post.content
    note = note_post.json()
    res = _post_refund_api(
        client, headers,
        partner_id=supplier.pk,
        amount="88",
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[
            {"source": "purchase_return", "id": ret.pk, "amount": "68"},
            {"source": "note", "id": note["id"], "amount": "20"},
        ],
        auto_post=True,
    )
    assert res.status_code == 201, res.content

    stmt = _statement_rows(client, headers, supplier.pk)
    (receipt_row,) = [r for r in stmt["results"] if r["reference_type"] == "CUSTOMER_PAYMENT"]
    assert receipt_row["link_key"] is None
    assert receipt_row["link_label"] is None
    assert receipt_row["link_count"] == 0
    assert receipt_row["link_targets"] == []
    assert receipt_row["details"] == [
        {"text": f"استرداد من مرتجع فاتورة {ret.invoice_number}", "amount": "68.00"},
        {"text": f"استرداد من إشعار {note['note_number']}", "amount": "20.00"},
    ]


def test_06_balances_unchanged(env):
    """الرصيد الجاري وclosing_balance وonly_payments لا تتغيّر بالربط."""
    tenant, supplier, product, _ap, _inv, cash = env

    # سيناريو test_01: فاتورة 464 + مرتجع 232
    _orig, _item, _ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M5D-06A", post_return=True,
    )
    st_1 = partner_account_statement(
        tenant_id=tenant.TenantID, partner_id=supplier.pk, is_supplier=True, ordering="oldest",
    )
    assert [r["running_balance"] for r in st_1["results"]] == ["464.00", "232.00"]
    assert st_1["closing_balance"] == "232.00"

    # سيناريو test_04 على مورد ثانٍ: فاتورة 464 + دفع 300 + مرتجع 232 + استرداد 68
    from partners.models import Partner

    supplier2 = Partner.objects.create(
        tenant=tenant, name="مورد أرصدة M5d", partner_type="Supplier", linked_account=_ap,
    )
    orig2, _item2, ret2 = _setup_std_invoice_and_return(
        tenant, supplier2, product, number="PINV-M5D-06B",
    )
    pay_purchase_invoice(
        orig2, cash=D("300.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    post_purchase_return(ret2, user=tenant._owner)
    client, headers = _api_client(tenant)
    ref_res = _post_refund_api(
        client, headers,
        partner_id=supplier2.pk,
        amount="68",
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[{"source": "purchase_return", "id": ret2.pk, "amount": "68"}],
        auto_post=True,
    )
    assert ref_res.status_code == 201, ref_res.content

    st_4 = partner_account_statement(
        tenant_id=tenant.TenantID, partner_id=supplier2.pk, is_supplier=True, ordering="oldest",
    )
    assert [r["running_balance"] for r in st_4["results"]] == [
        "464.00", "164.00", "-68.00", "0.00",
    ]
    assert st_4["closing_balance"] == "0.00"

    # D7: only_payments يُبقي PURCHASE_RETURN ظاهراً ولا يمسّ الرصيد.
    st_only_pay = partner_account_statement(
        tenant_id=tenant.TenantID, partner_id=supplier2.pk, is_supplier=True,
        ordering="oldest", only_payments=True,
    )
    assert "PURCHASE_RETURN" in [r["reference_type"] for r in st_only_pay["results"]]
    assert st_only_pay["closing_balance"] == "0.00"


# حارس انحدار (يمرّ على الأصل عمداً؛ يسقط لو أُزيل فلتر الشركة `tenant_id` عن قراءة المرتجعات).
def test_07_tenant_isolation(env):
    """سطر PURCHASE_RETURN في الشركة A يشير لمعرّف مرتجع في الشركة B لا يسرّب رقم المستند ولا رابطه."""
    tenant, supplier, _product, ap, _inv, cash = env
    other_tenant, other_supplier, other_product, _oap, _oinv, _ocash = _setup_tenant(
        "m5d_other_owner", "شركة أخرى M5d", tenant._cur,
    )
    _orig_b, _item_b, ret_b = _setup_std_invoice_and_return(
        other_tenant, other_supplier, other_product,
        number="PINV-SECRET-B", post_return=True,
    )
    ret_b.refresh_from_db()

    # قيد PURCHASE_RETURN في الشركة A يحمل reference_id=ret_b.pk من الشركة B
    jh = JournalHeader.objects.create(
        tenant=tenant,
        transaction_date="2026-06-20",
        description="قيد مرتجع معزول",
        reference_type="PURCHASE_RETURN",
        reference_id=ret_b.pk,
        is_posted=True,
        exchange_rate=D("1"),
    )
    JournalLine.objects.create(
        tenant=tenant, journal=jh, account=ap, debit=D("50.00"), credit=D("0.00"), partner=supplier,
    )
    JournalLine.objects.create(
        tenant=tenant, journal=jh, account=cash, debit=D("0.00"), credit=D("50.00"), partner=None,
    )

    stmt = partner_account_statement(
        tenant_id=tenant.TenantID, partner_id=supplier.pk, is_supplier=True,
    )
    (bad_row,) = [r for r in stmt["results"] if r["reference_type"] == "PURCHASE_RETURN"]
    assert bad_row["document_number"] is None
    assert bad_row["reference_kind"] is None
    assert bad_row["link_key"] is None
    assert bad_row["link_label"] is None
    assert bad_row["link_count"] == 0
    assert ret_b.invoice_number not in str(bad_row)


class InternationalReturnShipmentLabelTest(_TwoItemInternationalMixin, _AccrualAdjustBase):
    """وسم الشحنة لسطر PURCHASE_RETURN الدولي (D5 وtest_08)."""

    def test_08_international_return_shipment_label(self):
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)
        item1 = inv.items.order_by("id").first()

        ret = create_purchase_return(
            self.tenant,
            original_invoice=inv,
            partner=self.supplier,
            return_date="2026-07-10",
            lines=[{"return_of_item": item1.id, "quantity": D("3")}],
            user=self.user,
        )
        post_purchase_return(ret, user=self.user)
        ret.refresh_from_db()

        stmt = _statement_rows(self.client, self.h, self.supplier.pk)
        (inv_row,) = [
            r for r in stmt["results"]
            if r["reference_type"] == "PURCHASE_INVOICE" and r["reference_id"] == inv.pk
        ]
        (ret_row,) = [
            r for r in stmt["results"]
            if r["reference_type"] == "PURCHASE_RETURN" and r["reference_id"] == ret.pk
        ]

        expected_label = self.shipment.display_label
        self.assertEqual(inv_row["shipment_label"], expected_label)
        self.assertEqual(ret_row["link_key"], f"PURCHASE_INVOICE:{inv.pk}")
        self.assertEqual(ret_row["document_number"], ret.invoice_number)
        self.assertEqual(ret_row["reference_kind"], "purchase_return")

        self.assertIsNone(ret.shipment_id)
        self.assertEqual(ret_row["shipment_label"], expected_label)

        # D5/F1: عندما يحمل مستند `PURCHASE_RETURN` شحنةً على فاتورته الأصلية تقرؤها
        # `journal_reference_shipment_labels` وتكتب المفتاح بنوع المرجع الحقيقي
        # (`PURCHASE_RETURN`) دون نسبته إلى `PURCHASE_INVOICE`.
        labels = journal_reference_shipment_labels(
            self.tenant.TenantID,
            [("PURCHASE_INVOICE", inv.pk), ("PURCHASE_RETURN", ret.pk)],
        )
        self.assertEqual(labels.get(("PURCHASE_INVOICE", inv.pk)), expected_label)
        self.assertEqual(labels.get(("PURCHASE_RETURN", ret.pk)), expected_label)
        self.assertNotIn(("PURCHASE_INVOICE", ret.pk), labels)
