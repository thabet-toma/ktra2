"""اختبارات تمييز مرتجع الشراء في بطاقة الشريك (تذكرة PRET-M5b2-PARTNER-CARD-RETURNS)."""
from decimal import Decimal

import pytest

from logistics.services import (
    create_purchase_return,
    pay_purchase_invoice,
    post_purchase_return,
)
from logistics.tests.test_purchase_return_split_m1 import (
    _create_legacy_return,
    _post_local_invoice_via_api,
    env,  # noqa: F401 — fixture reused from M1
)
from logistics.tests.test_purchase_return_split_m4a import (
    _api_client,
    _setup_std_invoice_and_return,
)
from logistics.tests.test_purchase_return_split_m4c import _setup_case_3
from logistics.tests.test_purchase_return_split_m5b import _setup_refunded_case_3

pytestmark = pytest.mark.django_db

D = Decimal

_PAYMENT_FIELDS = (
    "amount_paid",
    "remaining_balance",
    "payment_status",
    "payment_status_display",
)


def _card_invoices_by_id(client, headers, partner_id):
    res = client.get(f"/api/partners/{partner_id}/invoices/", **headers)
    assert res.status_code == 200, res.content
    return {
        row["document_id"]: row
        for row in res.json()
        if row["document_type"] == "PURCHASE_INVOICE"
    }


def _purchase_list_by_id(client, headers):
    res = client.get("/api/logistics/purchase-invoices/", **headers)
    assert res.status_code == 200, res.content
    return {row["id"]: row for row in res.json()["results"]}


def test_01_card_row_marks_unsettled_return(env):
    """الحالة 1: صفّ المرتجع في البطاقة يحمل is_return/return_mode وعرض «غير مسوّى»، والأصلية «مدفوعة بالكامل»."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M5B2-01",
    )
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
    by_id = _card_invoices_by_id(client, headers, supplier.pk)

    ret_row = by_id[ret.pk]
    assert ret_row["document_type"] == "PURCHASE_INVOICE"
    assert D(ret_row["grand_total"]) == D("232.00")
    assert ret_row["is_return"] is True
    assert ret_row["return_mode"] == "invoice"
    assert ret_row["amount_paid"] == "0.00"
    assert ret_row["remaining_balance"] == "232.00"
    assert ret_row["payment_status"] == "unpaid"
    assert ret_row["payment_status_display"] == "غير مسوّى"

    orig_row = by_id[orig.pk]
    assert orig_row["is_return"] is False
    assert orig_row["payment_status_display"] == "مدفوعة بالكامل"


def test_02_card_row_matches_purchase_list_for_settled_return(env):
    """حارس التوأم: صفّ البطاقة يطابق قائمة فواتير الشراء للمرتجع المسوّى («مسوّى») والجزئي («مسوّى جزئياً»)."""
    tenant, client, headers, settled_ret = _setup_refunded_case_3(
        env, number="PINV-M5B2-02-SET",
    )
    card_rows = _card_invoices_by_id(client, headers, settled_ret.partner_id)
    list_rows = _purchase_list_by_id(client, headers)

    card_settled = card_rows[settled_ret.pk]
    list_settled = list_rows[settled_ret.pk]
    for field in _PAYMENT_FIELDS:
        assert card_settled[field] == list_settled[field], (
            f"Mismatch on {field}: card={card_settled[field]!r} vs list={list_settled[field]!r}"
        )
    assert card_settled["payment_status_display"] == "مسوّى"
    assert card_settled["is_return"] is True

    _t2, _s2, _p2, _c2, _orig2, partial_ret = _setup_case_3(env, number="PINV-M5B2-02-PRT")
    card_rows = _card_invoices_by_id(client, headers, partial_ret.partner_id)
    list_rows = _purchase_list_by_id(client, headers)

    card_partial = card_rows[partial_ret.pk]
    list_partial = list_rows[partial_ret.pk]
    for field in _PAYMENT_FIELDS:
        assert card_partial[field] == list_partial[field], (
            f"Mismatch on {field}: card={card_partial[field]!r} vs list={list_partial[field]!r}"
        )
    assert card_partial["payment_status_display"] == "مسوّى جزئياً"
    assert card_partial["is_return"] is True


def test_03_legacy_and_draft_return_rows_unchanged(env):
    """المرتجع القديم (legacy_combined) والمسودّة يحملان is_return=True مع عرض document_payment_summary («غير مدفوعة»)."""
    tenant, supplier, product, _ap, _inv, _cash = env

    leg_orig = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M5B2-03-LEG",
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
        invoice_number="PRET-M5B2-03-LEG",
        lines=[{"product": product.id, "quantity": D("1"), "unit_price": D("100")}],
    )
    post_purchase_return(legacy_ret, user=tenant._owner)
    legacy_ret.refresh_from_db()

    _orig_d, _item_d, draft_ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M5B2-03-DRF", post_return=False,
    )

    client, headers = _api_client(tenant)
    by_id = _card_invoices_by_id(client, headers, supplier.pk)

    legacy_row = by_id[legacy_ret.pk]
    assert legacy_row["is_return"] is True
    assert legacy_row["return_mode"] == "legacy_combined"
    assert legacy_row["payment_status_display"] == "غير مدفوعة"

    draft_row = by_id[draft_ret.pk]
    assert draft_row["is_return"] is True
    assert draft_row["return_mode"] == "invoice"
    assert draft_row["is_posted"] is False
    assert draft_row["payment_status_display"] == "غير مدفوعة"


def test_04_profile_total_purchases_nets_posted_returns(env):
    """رأس البطاقة: total_purchases يطرح كل مرتجع مرحّل (فاتورة أو legacy_combined) ويتجاهل المسودّة."""
    tenant, supplier, product, _ap, _inv, _cash = env
    _orig, _item, _posted_ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M5B2-04-A", post_return=True,
    )
    # مرتجع مسودّة ثانٍ على الفاتورة نفسها (قطعة واحدة = 116) لا يدخل المجموع.
    _orig.refresh_from_db()
    orig_item = _orig.items.get()
    draft_ret = create_purchase_return(
        tenant,
        original_invoice=_orig,
        partner=supplier,
        return_date="2026-06-17",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    assert draft_ret.is_posted is False

    client, headers = _api_client(tenant)
    res = client.get(f"/api/partners/{supplier.pk}/profile/", **headers)
    assert res.status_code == 200, res.content
    assert res.json()["total_purchases"] == "232.00"

    # إضافة فاتورة 200 مرحّلة + مرتجع قديم مجمّع مرحّل 100 ⇒ الصافي 232 + 200 - 100 = 332.00.
    leg_orig = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M5B2-04-LEG",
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
        return_date="2026-06-18",
        invoice_number="PRET-M5B2-04-LEG",
        lines=[{"product": product.id, "quantity": D("1"), "unit_price": D("100")}],
    )
    post_purchase_return(legacy_ret, user=tenant._owner)
    legacy_ret.refresh_from_db()
    assert legacy_ret.is_posted is True

    res2 = client.get(f"/api/partners/{supplier.pk}/profile/", **headers)
    assert res2.status_code == 200, res2.content
    assert res2.json()["total_purchases"] == "332.00"


def test_05_profile_total_purchases_nets_international_invoice_return(env):
    """حارس الدولية: total_purchases = حصّة المورد للأصلية − حصّة المورد لمرتجع الفاتورة المرحّل (لا الإجمالي المحمَّل)."""
    from accounting.models import Account
    from logistics.accruals import post_clearance_accrual, post_freight_accrual
    from logistics.models import (
        LogisticsClearance,
        LogisticsClearanceLine,
        LogisticsDeal,
        LogisticsDealItem,
        LogisticsPayment,
        LogisticsShipment,
        LogisticsShipmentDeal,
        PurchaseInvoice,
    )
    from partners.models import Partner
    from tenants.models import Currency

    tenant, supplier, product, _ap, _inv, _cash = env
    tenant.import_enabled = True
    tenant.save(update_fields=["import_enabled"])
    Currency.objects.get_or_create(Code="USD", defaults={"Name": "دولار", "Symbol": "$"})

    agent_acc = Account.objects.create(
        tenant=tenant, code="AP-AG-M5B2", name="ذمم الوكيل", account_type="Liability", is_active=True,
    )
    broker_acc = Account.objects.create(
        tenant=tenant, code="AP-BR-M5B2", name="ذمم المخلص", account_type="Liability", is_active=True,
    )
    agent = Partner.objects.create(
        tenant=tenant, name="وكيل شحن M5B2", partner_type="ShippingAgent", linked_account=agent_acc,
    )
    broker = Partner.objects.create(
        tenant=tenant, name="مخلّص جمركي M5B2", partner_type="CustomsBroker", linked_account=broker_acc,
    )

    # معطيات الصفقة الدولية: 10 وحدات × 100$ بسعر 3.5 ⇒ حصّة المورد = 3500.00 ₪
    # + شحن 1000$ × 3.6 = 3600.00 ₪ + تخليص 500.00 ₪ ⇒ الإجمالي المحمَّل = 7600.00 ₪.
    qty = D("10")
    usd_price = D("100")
    deal_rate = D("3.5")
    freight_usd = D("1000")
    freight_rate = D("3.6")
    clearance_fee = D("500.00")

    shipment = LogisticsShipment.objects.create(
        tenant=tenant,
        shipment_number="SH-M5B2-05",
        shipping_agent=agent,
        chargeable_unit="cbm",
        freight_rate=freight_usd,
        total_shipping_cost_usd=freight_usd,
        departure_date="2026-07-01",
    )
    deal = LogisticsDeal.objects.create(
        tenant=tenant,
        ref_number="D-M5B2-05",
        partner=supplier,
        order_date="2026-06-01",
        total_amount=qty * usd_price,
        total_cbm=D("1"),
    )
    LogisticsDealItem.objects.create(deal=deal, product=product, quantity=qty, unit_price=usd_price)
    LogisticsShipmentDeal.objects.create(shipment=shipment, deal=deal)
    LogisticsPayment.objects.create(
        deal=deal, amount=qty * usd_price, usd_to_ils=deal_rate, status="Confirmed",
    )
    clearance = LogisticsClearance.objects.create(
        tenant=tenant,
        shipment=shipment,
        customs_broker=broker,
        clearance_date="2026-07-05",
        currency=tenant._cur,
    )
    LogisticsClearanceLine.objects.create(
        clearance=clearance,
        seq=1,
        line_type="broker_commission",
        description="عمولة المخلص",
        debit=clearance_fee,
        credit=D("0"),
    )
    shipment.refresh_from_db()
    post_freight_accrual(shipment, freight_rate)
    clearance.refresh_from_db()
    post_clearance_accrual(clearance)

    client, headers = _api_client(tenant)
    imp_res = client.post(
        "/api/logistics/purchase-invoices/import-from-clearance/",
        {
            "clearance_id": clearance.id,
            "deal_ids": [deal.id],
            "deal_remaining_rate": str(deal_rate),
            "shipment_remaining_rate": str(freight_rate),
        },
        format="json",
        **headers,
    )
    assert imp_res.status_code == 201, imp_res.content
    orig = PurchaseInvoice.objects.get(tenant=tenant, deal=deal)
    post_res = client.post(
        f"/api/logistics/purchase-invoices/{orig.pk}/post-to-accounting/",
        {"receive_on_post": False},
        format="json",
        **headers,
    )
    assert post_res.status_code == 201, post_res.content
    orig.refresh_from_db()

    expected_orig_share = (qty * usd_price * deal_rate).quantize(D("0.01"))  # 3500.00
    expected_orig_grand = (
        expected_orig_share + (freight_usd * freight_rate) + clearance_fee
    ).quantize(D("0.01"))  # 7600.00
    assert orig.invoice_type == PurchaseInvoice.INVOICE_TYPE_INTERNATIONAL
    assert orig.grand_total == expected_orig_grand
    assert orig.grand_total != expected_orig_share

    # مرتجع فاتورة لـ 3 وحدات من أصل 10 عبر الخدمة الحقيقية: حصّة المورد للمرتجع = 3/10 × 3500 = 1050.00 ₪.
    ret_qty = D("3")
    orig_item = orig.items.get()
    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-07-10",
        lines=[{"return_of_item": orig_item.id, "quantity": ret_qty}],
        user=tenant._owner,
    )
    assert ret.return_mode == PurchaseInvoice.RETURN_MODE_INVOICE
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    assert ret.is_posted is True

    expected_ret_share = (expected_orig_share * ret_qty / qty).quantize(D("0.01"))  # 1050.00
    assert ret.grand_total == expected_ret_share

    expected_net_share = (expected_orig_share - expected_ret_share).quantize(D("0.01"))  # 2450.00
    wrong_landed_net = (expected_orig_grand - ret.grand_total).quantize(D("0.01"))  # 6550.00
    assert expected_net_share != wrong_landed_net

    prof_res = client.get(f"/api/partners/{supplier.pk}/profile/", **headers)
    assert prof_res.status_code == 200, prof_res.content
    total_purchases = D(prof_res.json()["total_purchases"])
    assert total_purchases == expected_net_share
    assert total_purchases != wrong_landed_net
