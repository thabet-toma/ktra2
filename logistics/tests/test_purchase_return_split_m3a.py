"""اختبارات تخزين أساس العكس عند ترحيل فاتورة الشراء ومسحه عند الإلغاء (تذكرة PRET-M3a-POSTED-BASIS)."""
import logging
from decimal import Decimal

import pytest
from django.db import IntegrityError
from rest_framework.test import APIClient

from accounting.models import Account, JournalLine
from inventory.models import Product, Warehouse
from logistics.models import (
    LocalShipment,
    LogisticsClearance,
    LogisticsDeal,
    LogisticsDealItem,
    LogisticsPayment,
    LogisticsShipment,
    LogisticsShipmentDeal,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseReturnBackfill,
)
from logistics.tests.test_purchase_return_split_m1 import (
    _post_local_invoice_via_api,
    env,  # noqa: F401 — fixture reused from M1
)
from tenants.models import Currency

pytestmark = pytest.mark.django_db

BASIS_FIELDS = (
    "posted_account_id",
    "posted_net_base",
    "posted_tax_base",
    "posted_clearing_base",
    "returned_net_base",
    "returned_tax_base",
    "returned_clearing_base",
)


def _api_client(tenant):
    client = APIClient()
    client.force_authenticate(user=tenant._owner)
    return client, {"HTTP_X_TENANT_ID": str(tenant.TenantID)}


def _setup_international_invoice(tenant, supplier, product):
    """ينشئ صفقة وشحنة وتخليصاً ويستورد فاتورة دولية مسودة (نمط test_recalculate_landed_items)."""
    Currency.objects.get_or_create(Code="USD", defaults={"Name": "دولار", "Symbol": "$"})
    tenant.import_enabled = True
    tenant.save(update_fields=["import_enabled"])

    deal = LogisticsDeal.objects.create(
        tenant=tenant,
        ref_number="D-M3A-1",
        partner=supplier,
        order_date="2026-06-01",
        total_amount=Decimal("2000"),
        description="صفقة M3a",
        total_cbm=Decimal("5"),
    )
    LogisticsDealItem.objects.create(
        deal=deal, product=product, quantity=Decimal("4"), unit_price=Decimal("500"),
    )
    shipment = LogisticsShipment.objects.create(
        tenant=tenant,
        shipment_number="SH-M3A-1",
        shipment_name="شحنة M3a",
        total_shipping_cost_usd=Decimal("100"),
    )
    LogisticsShipmentDeal.objects.create(shipment=shipment, deal=deal)
    LogisticsPayment.objects.create(
        shipment=shipment, amount=Decimal("100"), usd_to_ils=Decimal("3.6"), status="Confirmed",
    )
    LogisticsPayment.objects.create(
        deal=deal, amount=Decimal("2000"), usd_to_ils=Decimal("3.7"), status="Confirmed",
    )
    clearance = LogisticsClearance.objects.create(
        tenant=tenant, shipment=shipment, declaration_number="CL-M3A-1",
    )

    client, headers = _api_client(tenant)
    imp = client.post(
        "/api/logistics/purchase-invoices/import-from-clearance/",
        {
            "clearance_id": clearance.id,
            "deal_ids": [deal.id],
            "deal_remaining_rate": "3.7",
            "shipment_remaining_rate": "3.65",
        },
        format="json",
        **headers,
    )
    assert imp.status_code == 201, imp.content
    inv = PurchaseInvoice.objects.get(tenant=tenant, deal=deal)
    return inv, shipment, clearance


# ── (a) فاتورة محلية GR/IR: 4 × 100، ضريبة 16% ────────────────────────────────

def test_a_local_gr_ir_posting_stores_per_line_basis(env):
    tenant, supplier, product, _ap, _inv, _cash = env

    inv = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M3A-A",
        items_data=[
            {
                "product": product,
                "name": product.name_ar,
                "quantity": 4,
                "unit_price": 100,
                "total_price": 400,
                "is_taxable": True,
                "vat_percent": 16,
            }
        ],
        tax_amount=Decimal("64.00"),
        receive_on_post=False,
    )

    gr_ir = Account.objects.get(tenant=tenant, code="2110")
    item = inv.items.get()
    assert item.posted_account_id == gr_ir.id
    assert item.posted_net_base == Decimal("400.00")
    assert item.posted_tax_base == Decimal("64.00")
    assert item.posted_clearing_base == Decimal("400.00")
    assert item.returned_net_base == Decimal("0.00")
    assert item.returned_tax_base == Decimal("0.00")
    assert item.returned_clearing_base == Decimal("0.00")
    assert PurchaseReturnBackfill.objects.count() == 0


# ── (b) فاتورة مختلطة (بضاعة + مصروف + خصم رأس + ضريبة) ─────────────────────

def test_b_mixed_invoice_posting_stores_exact_basis_per_line(env):
    from logistics.purchase_return_basis import compute_invoice_line_basis

    tenant, supplier, product, _ap, _inv, _cash = env
    product2 = Product.objects.create(
        tenant=tenant, sku="SKU-M3A-B2", name_ar="صنف-ثاني-M3a",
        quantity_on_hand=Decimal("50"), avg_cost=Decimal("30"),
    )
    exp_acc = Account.objects.filter(tenant=tenant, account_type="Expense").first()
    if exp_acc is None:
        exp_acc = Account.objects.create(
            tenant=tenant, code="5399", name="مصروف اختبار", account_type="Expense", is_active=True,
        )

    inv = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M3A-B",
        items_data=[
            {
                "product": None,
                "name": "خدمة شحن",
                "quantity": 1,
                "unit_price": 100,
                "total_price": 100,
                "is_taxable": True,
                "vat_percent": 16,
                "expense_account": exp_acc,
            },
            {
                "product": product,
                "name": product.name_ar,
                "quantity": 2,
                "unit_price": 100,
                "total_price": 200,
                "is_taxable": True,
                "vat_percent": 16,
            },
            {
                "product": product2,
                "name": product2.name_ar,
                "quantity": 3,
                "unit_price": 100,
                "total_price": 300,
                "is_taxable": True,
                "vat_percent": 16,
            },
        ],
        discount_amount=Decimal("60.00"),
        tax_amount=Decimal("86.40"),
        receive_on_post=False,
    )

    basis = compute_invoice_line_basis(inv)
    items = list(inv.items.order_by("id"))
    for it in items:
        lb = basis[it.id]
        assert it.posted_account_id == lb.account_id
        assert it.posted_net_base == lb.net_base
        assert it.posted_tax_base == lb.tax_base
        assert it.posted_clearing_base == lb.clearing_base
        assert it.returned_net_base == Decimal("0.00")
        assert it.returned_tax_base == Decimal("0.00")
        assert it.returned_clearing_base == Decimal("0.00")

    exp_item = inv.items.get(expense_account=exp_acc)
    assert exp_item.posted_account_id == exp_acc.id
    assert exp_item.posted_clearing_base == Decimal("0.00")

    total_journal_debit = sum(
        (Decimal(str(jl.base_debit)) for jl in JournalLine.objects.filter(journal=inv.journal)),
        Decimal("0.00"),
    )
    total_stored = sum((it.posted_net_base for it in items), Decimal("0.00")) + sum(
        (it.posted_tax_base for it in items), Decimal("0.00")
    )
    assert total_stored == total_journal_debit


# ── (c) التقريب: 3 بنود × 33.33 بضريبة 16% ───────────────────────────────────

def test_c_rounding_tax_matches_journal_vat_debit_exactly(env):
    from logistics.purchase_return_basis import compute_invoice_line_basis
    from logistics.services import resolve_purchase_vat_input_account

    tenant, supplier, product, _ap, _inv, _cash = env
    vat_acc = resolve_purchase_vat_input_account(tenant)
    assert vat_acc is not None

    inv = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M3A-C",
        items_data=[
            {"product": product, "name": "أ", "quantity": 1, "unit_price": "33.33", "total_price": "33.33",
             "is_taxable": True, "vat_percent": 16},
            {"product": product, "name": "ب", "quantity": 1, "unit_price": "33.33", "total_price": "33.33",
             "is_taxable": True, "vat_percent": 16},
            {"product": product, "name": "ج", "quantity": 1, "unit_price": "33.33", "total_price": "33.33",
             "is_taxable": True, "vat_percent": 16},
        ],
        tax_amount=Decimal("16.00"),
        receive_on_post=False,
    )

    basis = compute_invoice_line_basis(inv)
    items = list(inv.items.order_by("id"))
    vat_debit = sum(
        (
            Decimal(str(jl.base_debit))
            for jl in JournalLine.objects.filter(journal=inv.journal, account=vat_acc)
        ),
        Decimal("0.00"),
    )
    assert vat_debit == Decimal("16.00")
    assert sum((it.posted_tax_base for it in items), Decimal("0.00")) == vat_debit
    for it in items:
        lb = basis[it.id]
        assert it.posted_account_id == lb.account_id
        assert it.posted_net_base == lb.net_base
        assert it.posted_tax_base == lb.tax_base
        assert it.posted_clearing_base == lb.clearing_base


# ── (d) فاتورة دولية عبر المسار العادي ────────────────────────────────────────

def test_d_international_invoice_posting_stores_basis_and_matches_journal(env):
    from logistics.purchase_return_basis import basis_matches_journal, compute_invoice_line_basis

    tenant, supplier, product, _ap, _inv, _cash = env
    inv, _shipment, _clearance = _setup_international_invoice(tenant, supplier, product)

    client, headers = _api_client(tenant)
    res = client.post(
        f"/api/logistics/purchase-invoices/{inv.pk}/post-to-accounting/",
        {"receive_on_post": False},
        format="json",
        **headers,
    )
    assert res.status_code == 201, res.content
    inv.refresh_from_db()

    basis = compute_invoice_line_basis(inv)
    ok, reason = basis_matches_journal(inv, basis)
    assert ok, reason

    item = inv.items.get()
    lb = basis[item.id]
    assert item.posted_account_id == lb.account_id
    assert item.posted_net_base == lb.net_base
    assert item.posted_tax_base == lb.tax_base
    assert item.posted_clearing_base == lb.clearing_base
    assert item.returned_net_base == Decimal("0.00")


# ── (e) إلغاء الترحيل يمسح الحقول السبعة، وإعادة الترحيل تعيد تعبئتها ─────────

def test_e_unpost_clears_basis_and_repost_refills(env):
    tenant, supplier, product, _ap, _inv, _cash = env
    inv = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M3A-E",
        items_data=[
            {
                "product": product,
                "name": product.name_ar,
                "quantity": 4,
                "unit_price": 100,
                "total_price": 400,
                "is_taxable": True,
                "vat_percent": 16,
            }
        ],
        tax_amount=Decimal("64.00"),
        receive_on_post=False,
    )
    before = {f: getattr(inv.items.get(), f) for f in BASIS_FIELDS}
    assert before["posted_net_base"] == Decimal("400.00")

    client, headers = _api_client(tenant)
    unpost_res = client.post(
        f"/api/logistics/purchase-invoices/{inv.pk}/unpost/",
        {},
        format="json",
        **headers,
    )
    assert unpost_res.status_code == 200, unpost_res.content

    item = inv.items.get()
    for f in BASIS_FIELDS:
        assert getattr(item, f) is None, f"{f} should be NULL after unpost"

    repost_res = client.post(
        f"/api/logistics/purchase-invoices/{inv.pk}/post-to-accounting/",
        {"receive_on_post": False},
        format="json",
        **headers,
    )
    assert repost_res.status_code == 201, repost_res.content

    item.refresh_from_db()
    after = {f: getattr(item, f) for f in BASIS_FIELDS}
    assert after == before


# ── (f) القيد المحاسبي لا يتغيّر إطلاقاً ───────────────────────────────────────

def test_f_journal_lines_identical_with_and_without_store_call(env, monkeypatch):
    from logistics.services import resolve_purchase_vat_input_account

    tenant, supplier, product, ap, _inv, _cash = env
    vat_acc = resolve_purchase_vat_input_account(tenant)
    assert vat_acc is not None

    inv_with = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M3A-F1",
        items_data=[
            {
                "product": product,
                "name": product.name_ar,
                "quantity": 4,
                "unit_price": 100,
                "total_price": 400,
                "is_taxable": True,
                "vat_percent": 16,
            }
        ],
        tax_amount=Decimal("64.00"),
        receive_on_post=False,
    )
    gr_ir = Account.objects.get(tenant=tenant, code="2110")
    lines_with = {
        (jl.account_id, Decimal(str(jl.debit)), Decimal(str(jl.credit)))
        for jl in JournalLine.objects.filter(journal=inv_with.journal)
    }
    expected = {
        (gr_ir.id, Decimal("400.00"), Decimal("0.00")),
        (vat_acc.id, Decimal("64.00"), Decimal("0.00")),
        (ap.id, Decimal("0.00"), Decimal("464.00")),
    }
    assert lines_with == expected

    # مقارنة مع تخطّي store_posted_basis
    import logistics.views.invoices as invoices_views

    monkeypatch.setattr(invoices_views, "store_posted_basis", lambda _inv: True)
    inv_without = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M3A-F2",
        items_data=[
            {
                "product": product,
                "name": product.name_ar,
                "quantity": 4,
                "unit_price": 100,
                "total_price": 400,
                "is_taxable": True,
                "vat_percent": 16,
            }
        ],
        tax_amount=Decimal("64.00"),
        receive_on_post=False,
    )
    lines_without = {
        (jl.account_id, Decimal(str(jl.debit)), Decimal(str(jl.credit)))
        for jl in JournalLine.objects.filter(journal=inv_without.journal)
    }
    assert lines_with == lines_without


# ── (g) عدم التطابق أو الأساس الفارغ: لا يمنع الترحيل، يترك الحقول فارغة، ويحذّر ─

@pytest.mark.parametrize("mode", ["mismatch", "empty"])
def test_g_mismatch_or_empty_basis_leaves_fields_null_warns_and_does_not_block(
    env, monkeypatch, caplog, mode,
):
    import logging

    import logistics.purchase_return_basis as prb

    tenant, supplier, product, _ap, _inv, _cash = env
    if mode == "mismatch":
        monkeypatch.setattr(prb, "basis_matches_journal", lambda _inv, _b: (False, "M3A-SENTINEL"))
    else:
        monkeypatch.setattr(prb, "compute_invoice_line_basis", lambda _inv: {})

    with caplog.at_level(logging.WARNING, logger="logistics.purchase_return_basis"):
        inv = _post_local_invoice_via_api(
            tenant,
            supplier,
            number=f"PINV-M3A-G-{mode}",
            items_data=[
                {
                    "product": product,
                    "name": product.name_ar,
                    "quantity": 4,
                    "unit_price": 100,
                    "total_price": 400,
                    "is_taxable": True,
                    "vat_percent": 16,
                }
            ],
            tax_amount=Decimal("64.00"),
            receive_on_post=False,
        )

    assert inv.is_posted is True
    assert inv.journal_id is not None
    item = inv.items.get()
    for f in BASIS_FIELDS:
        assert getattr(item, f) is None, f"{f} must stay NULL on {mode}"

    warnings = [
        r for r in caplog.records
        if r.levelno == logging.WARNING and r.name == "logistics.purchase_return_basis"
    ]
    assert any(f"PURCHASE_INVOICE:{inv.id}" in r.getMessage() for r in warnings)
    if mode == "mismatch":
        assert any(
            f"PURCHASE_INVOICE:{inv.id}" in r.getMessage() and "M3A-SENTINEL" in r.getMessage()
            for r in warnings
        )


# ── (h) إعادة الترحيل الآلية بعد إعادة احتساب التكلفة الواصلة تعيد تعبئة الحقول ─

def test_h_landed_cost_auto_repost_refills_basis_fields(env):
    from logistics.purchase_return_basis import basis_matches_journal, compute_invoice_line_basis

    tenant, supplier, product, _ap, _inv, _cash = env
    inv, shipment, clearance = _setup_international_invoice(tenant, supplier, product)

    client, headers = _api_client(tenant)
    post_res = client.post(
        f"/api/logistics/purchase-invoices/{inv.pk}/post-to-accounting/",
        {"receive_on_post": False},
        format="json",
        **headers,
    )
    assert post_res.status_code == 201, post_res.content
    item_before = inv.items.get()
    net_before = item_before.posted_net_base
    assert net_before is not None

    # إضافة تكلفة نقل محلي مرسملة لتتغير التكلفة الواصلة
    LocalShipment.objects.create(
        tenant=tenant,
        shipment=shipment,
        clearance=clearance,
        carrier=supplier,
        amount=Decimal("450"),
        currency=tenant._cur,
        exchange_rate=Decimal("1"),
        status="delivered",
        capitalize_to_inventory=True,
    )

    recalc = client.post(
        "/api/logistics/purchase-invoices/recalculate-landed-cost/",
        {"shipment_id": shipment.id, "auto_repost": True},
        format="json",
        **headers,
    )
    assert recalc.status_code == 200, recalc.content
    assert recalc.json()["reconciliation"]["reposted"] == 1

    inv.refresh_from_db()
    assert inv.is_posted is True
    item_after = inv.items.get()
    assert item_after.posted_account_id is not None
    assert item_after.posted_net_base is not None
    assert item_after.posted_net_base > net_before
    assert item_after.posted_clearing_base is not None

    basis = compute_invoice_line_basis(inv)
    ok, reason = basis_matches_journal(inv, basis)
    assert ok, reason


# ── (i) بندٌ له returned_quantity > 0 (مرتجع قديم) عند إعادة الترحيل ──────────

def test_i_repost_preserves_already_reversed_basis_from_returned_quantity(env):
    from logistics.purchase_return_basis import already_reversed_basis

    tenant, supplier, product, _ap, _inv, _cash = env
    inv = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M3A-I",
        items_data=[
            {
                "product": product,
                "name": product.name_ar,
                "quantity": 4,
                "unit_price": 100,
                "total_price": 400,
                "is_taxable": True,
                "vat_percent": 16,
            }
        ],
        tax_amount=Decimal("64.00"),
        receive_on_post=False,
    )

    client, headers = _api_client(tenant)
    unpost_res = client.post(
        f"/api/logistics/purchase-invoices/{inv.pk}/unpost/",
        {},
        format="json",
        **headers,
    )
    assert unpost_res.status_code == 200, unpost_res.content

    item = inv.items.get()
    PurchaseInvoiceItem.objects.filter(pk=item.pk).update(returned_quantity=Decimal("2.0000"))

    repost_res = client.post(
        f"/api/logistics/purchase-invoices/{inv.pk}/post-to-accounting/",
        {"receive_on_post": False},
        format="json",
        **headers,
    )
    assert repost_res.status_code == 201, repost_res.content

    item.refresh_from_db()
    assert item.posted_net_base == Decimal("400.00")
    assert item.posted_tax_base == Decimal("64.00")
    assert item.posted_clearing_base == Decimal("400.00")
    assert item.returned_net_base == already_reversed_basis(
        item.posted_net_base, quantity=Decimal("4"), returned=Decimal("2"),
    )
    assert item.returned_net_base == Decimal("200.00")
    assert item.returned_tax_base == Decimal("32.00")
    assert item.returned_clearing_base == Decimal("200.00")


# ── (j) استلام كامل لفاتورة محلية غير مرحّلة عبر /receive/ يخزّن الأساس ──────

def _create_unposted_local_invoice(tenant, supplier, product, *, number: str):
    inv = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number=number,
        invoice_date="2026-06-01",
        partner=supplier,
        currency=tenant._cur,
        exchange_rate=Decimal("1"),
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        subtotal=Decimal("400.00"),
        discount_amount=Decimal("0.00"),
        tax_amount=Decimal("64.00"),
        grand_total=Decimal("464.00"),
    )
    item = PurchaseInvoiceItem.objects.create(
        invoice=inv,
        product=product,
        name=product.name_ar,
        quantity=Decimal("4"),
        received_quantity=Decimal("0"),
        unit_price=Decimal("100"),
        total_price=Decimal("400"),
        is_taxable=True,
        vat_percent=Decimal("16"),
    )
    return inv, item


def test_j_unposted_local_full_receive_stores_basis_and_matches_journal(env):
    from logistics.purchase_return_basis import basis_matches_journal, compute_invoice_line_basis

    tenant, supplier, product, _ap, _inv, _cash = env
    wh = Warehouse.objects.get(tenant=tenant, is_default=True)
    inv, item = _create_unposted_local_invoice(tenant, supplier, product, number="PINV-M3A-J")

    client, headers = _api_client(tenant)
    res = client.post(
        f"/api/logistics/purchase-invoices/{inv.pk}/receive/",
        {"lines": [{"item_id": item.pk, "quantity": 4, "warehouse_id": wh.pk}]},
        format="json",
        **headers,
    )
    assert res.status_code == 200, res.content

    inv.refresh_from_db()
    assert inv.is_posted is True
    assert inv.journal_id is not None

    basis = compute_invoice_line_basis(inv)
    ok, reason = basis_matches_journal(inv, basis)
    assert ok, reason

    item.refresh_from_db()
    lb = basis[item.id]
    assert item.posted_account_id == lb.account_id
    assert item.posted_net_base == lb.net_base
    assert item.posted_tax_base == lb.tax_base
    assert item.posted_clearing_base == lb.clearing_base
    assert item.returned_net_base == Decimal("0.00")
    assert item.returned_tax_base == Decimal("0.00")
    assert item.returned_clearing_base == Decimal("0.00")


# ── (k) استلام جزئي لفاتورة غير مرحّلة: لا يمنع الترحيل، الحقول NULL، تحذير ───

def test_k_unposted_local_partial_receive_leaves_basis_null_and_warns(env, caplog):
    tenant, supplier, product, _ap, _inv, _cash = env
    wh = Warehouse.objects.get(tenant=tenant, is_default=True)
    inv, item = _create_unposted_local_invoice(tenant, supplier, product, number="PINV-M3A-K")

    client, headers = _api_client(tenant)
    with caplog.at_level(logging.WARNING, logger="logistics.purchase_return_basis"):
        res = client.post(
            f"/api/logistics/purchase-invoices/{inv.pk}/receive/",
            {"lines": [{"item_id": item.pk, "quantity": 2, "warehouse_id": wh.pk}]},
            format="json",
            **headers,
        )
    assert 200 <= res.status_code < 300, res.content

    inv.refresh_from_db()
    assert inv.is_posted is True
    assert inv.journal_id is not None

    item.refresh_from_db()
    for f in BASIS_FIELDS:
        assert getattr(item, f) is None, f"{f} must stay NULL when partial receive journal mismatches full basis"

    warnings = [
        r for r in caplog.records
        if r.levelno == logging.WARNING and r.name == "logistics.purchase_return_basis"
    ]
    assert any(f"PURCHASE_INVOICE:{inv.id}" in r.getMessage() for r in warnings)


# ── نقطة الحفظ الداخلية في store_posted_basis تتراجع عن الكتابة الجزئية ─────

def test_store_posted_basis_savepoint_rolls_back_partial_write_on_second_item_error(
    env, monkeypatch, caplog,
):
    import logistics.purchase_return_basis as prb

    tenant, supplier, product, _ap, _inv, _cash = env
    product2 = Product.objects.create(
        tenant=tenant, sku="SKU-M3A-SP2", name_ar="صنف-ثاني-نقطة-حفظ",
        quantity_on_hand=Decimal("50"), avg_cost=Decimal("30"),
    )
    inv = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PINV-M3A-SP",
        invoice_date="2026-06-01",
        partner=supplier,
        currency=tenant._cur,
        exchange_rate=Decimal("1"),
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        subtotal=Decimal("500.00"),
        discount_amount=Decimal("0.00"),
        tax_amount=Decimal("80.00"),
        grand_total=Decimal("580.00"),
    )
    PurchaseInvoiceItem.objects.create(
        invoice=inv, product=product, name=product.name_ar,
        quantity=Decimal("2"), received_quantity=Decimal("0"),
        unit_price=Decimal("100"), total_price=Decimal("200"),
        is_taxable=True, vat_percent=Decimal("16"),
    )
    PurchaseInvoiceItem.objects.create(
        invoice=inv, product=product2, name=product2.name_ar,
        quantity=Decimal("3"), received_quantity=Decimal("0"),
        unit_price=Decimal("100"), total_price=Decimal("300"),
        is_taxable=True, vat_percent=Decimal("16"),
    )

    orig_arb = prb.already_reversed_basis
    calls = {"n": 0}

    def flaky_arb(posted, *, quantity, returned):
        calls["n"] += 1
        # البند الأول يستهلك النداءات 1..3 ثم يُنفَّذ UPDATE عليه؛ الرابع في البند الثاني.
        if calls["n"] >= 4:
            raise IntegrityError("boom")
        return orig_arb(posted, quantity=quantity, returned=returned)

    monkeypatch.setattr(prb, "already_reversed_basis", flaky_arb)

    client, headers = _api_client(tenant)
    with caplog.at_level(logging.WARNING, logger="logistics.purchase_return_basis"):
        res = client.post(
            f"/api/logistics/purchase-invoices/{inv.pk}/post-to-accounting/",
            {"receive_on_post": False},
            format="json",
            **headers,
        )
    assert res.status_code == 201, res.content

    inv.refresh_from_db()
    assert inv.is_posted is True
    assert inv.journal_id is not None

    items = list(inv.items.order_by("id"))
    assert len(items) == 2
    for it in items:
        for f in BASIS_FIELDS:
            assert getattr(it, f) is None, f"{f} on item {it.id} must be NULL after savepoint rollback"

    warnings = [
        r for r in caplog.records
        if r.levelno == logging.WARNING and r.name == "logistics.purchase_return_basis"
    ]
    assert any(f"PURCHASE_INVOICE:{inv.id}" in r.getMessage() for r in warnings)
