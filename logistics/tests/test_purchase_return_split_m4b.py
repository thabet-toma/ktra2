"""اختبارات التخصيص اليدوي لمرتجع الفاتورة على فواتير المورد (تذكرة PRET-M4b-MANUAL-ALLOCATION)."""
from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from accounting.models import Account, JournalHeader
from inventory.models import Warehouse
from inventory.services import record_stock_movement
from logistics import services as lsvc
from logistics.domain.return_allocations import (
    allocate_purchase_return,
    deallocate_purchase_return,
    return_allocation_targets,
)
from logistics.models import PurchaseInvoice, PurchaseInvoiceItem, PurchaseReturnAllocation
from logistics.services import (
    create_purchase_return,
    pay_purchase_invoice,
    post_purchase_return,
    purchase_invoice_due_from_supplier,
    purchase_invoice_payment_summary,
    purchase_return_settlement,
)
from logistics.tests.test_purchase_return_split_m1 import (
    _create_legacy_return,
    _post_local_invoice_via_api,
    _setup_tenant,
    env,  # noqa: F401 — fixture reused from M1
)
from logistics.tests.test_purchase_return_split_m4a import (
    _api_client,
    _assert_twin_parity,
    _setup_std_invoice_and_return,
)
from partners.models import Partner
from tenants.models import Currency, UserCompanyMembership

pytestmark = pytest.mark.django_db

D = Decimal


def _post_simple_invoice(
    tenant,
    supplier,
    product,
    *,
    number: str,
    unit_price: Decimal,
    quantity: Decimal = D("1"),
    tax_amount: Decimal = D("0.00"),
    invoice_date: str = "2026-06-10",
    receive_on_post: bool = False,
):
    subtotal = (quantity * unit_price).quantize(D("0.01"))
    grand_total = (subtotal + tax_amount).quantize(D("0.01"))
    inv = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number=number,
        invoice_date=invoice_date,
        partner=supplier,
        currency=tenant._cur,
        exchange_rate=D("1"),
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        subtotal=subtotal,
        tax_amount=tax_amount,
        grand_total=grand_total,
    )
    PurchaseInvoiceItem.objects.create(
        invoice=inv,
        product=product,
        name=product.name_ar,
        quantity=quantity,
        received_quantity=D("0"),
        unit_price=unit_price,
        total_price=subtotal,
        is_taxable=tax_amount > 0,
        vat_percent=D("16") if tax_amount > 0 else D("0"),
    )
    client, headers = _api_client(tenant)
    res = client.post(
        f"/api/logistics/purchase-invoices/{inv.pk}/post-to-accounting/",
        {"receive_on_post": receive_on_post},
        format="json",
        **headers,
    )
    assert res.status_code == 201, res.content
    inv.refresh_from_db()
    return inv


def _create_posted_free_return(tenant, supplier, product, *, amount: Decimal = D("100.00")):
    wh = Warehouse.objects.get(tenant=tenant, is_default=True)
    record_stock_movement(
        product=product,
        movement_type="IN",
        quantity=D("10"),
        unit_cost=D("100"),
        reference_type="ADJUSTMENT",
        reference_id=1,
        movement_date="2026-06-01",
        tenant=tenant,
        warehouse=wh,
    )
    free_ret = create_purchase_return(
        tenant,
        original_invoice=None,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"product": product.id, "quantity": 1, "unit_price": D("90"), "vat_percent": D("16"), "warehouse": wh.id}],
        user=tenant._owner,
    )
    post_purchase_return(free_ret, user=tenant._owner)
    free_ret.refresh_from_db()
    return free_ret


def test_01_case_3_manual_allocation_settles_surplus(env):
    """الحالة 3: أصلية 464 مدفوع 300، مرتجع 232 (تلقائي 164، فائض 68) ← تخصيص 68 على B عبر API."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M4B-C3")
    pay_purchase_invoice(
        orig, cash=D("300.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    orig = PurchaseInvoice.objects.get(pk=orig.pk)

    inv_b = _post_simple_invoice(
        tenant, supplier, product,
        number="PINV-M4B-B3", unit_price=D("200.00"), invoice_date="2026-06-12",
    )

    client, headers = _api_client(tenant)
    res = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/allocate-return/",
        {"invoice_id": inv_b.pk, "amount": "68.00"},
        format="json",
        **headers,
    )
    assert res.status_code == 200, res.content
    data = res.json()
    assert data["open_balance"] == "0.00"
    assert data["settlement"] == {
        "total": "232.00",
        "allocated": "232.00",
        "refunded": "0.00",
        "open_balance": "0.00",
        "status": "settled",
    }

    ret.refresh_from_db()
    settlement = purchase_return_settlement(ret)
    assert settlement["status"] == "settled"
    assert settlement["open_balance"] == D("0.00")

    inv_b = PurchaseInvoice.objects.get(pk=inv_b.pk)
    summary_b = purchase_invoice_payment_summary(inv_b)
    assert summary_b["amount_paid"] == D("68.00")
    assert summary_b["remaining_balance"] == D("132.00")
    _assert_twin_parity([inv_b, orig])

    assert purchase_invoice_due_from_supplier(PurchaseInvoice.objects.get(pk=orig.pk)) == D("0.00")

    alloc = PurchaseReturnAllocation.objects.get(purchase_return=ret, invoice=inv_b)
    assert alloc.amount == D("68.00")
    assert alloc.amount_base == D("68.00")


def test_02_case_1_partial_allocation_and_over_allocation_guards(env):
    """الحالة 1: أصلية مدفوعة 464، مرتجع 232، B متبقّيها 116؛ رفض تجاوز المتبقّي ورفض تجاوز الرصيد المفتوح."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M4B-C1")
    pay_purchase_invoice(
        orig, cash=D("464.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()

    inv_b = _post_simple_invoice(
        tenant, supplier, product,
        number="PINV-M4B-B1", unit_price=D("116.00"), invoice_date="2026-06-12",
    )
    inv_c = _post_simple_invoice(
        tenant, supplier, product,
        number="PINV-M4B-C1B", unit_price=D("500.00"), invoice_date="2026-06-14",
    )

    client, headers = _api_client(tenant)
    bad_over_inv = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/allocate-return/",
        {"invoice_id": inv_b.pk, "amount": "150.00"},
        format="json",
        **headers,
    )
    assert bad_over_inv.status_code == 400
    assert "المتبقّي" in bad_over_inv.json()["error"]
    assert not PurchaseReturnAllocation.objects.filter(purchase_return=ret, invoice=inv_b).exists()

    ok = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/allocate-return/",
        {"invoice_id": inv_b.pk, "amount": "116.00"},
        format="json",
        **headers,
    )
    assert ok.status_code == 200, ok.content
    assert ok.json()["settlement"]["status"] == "partially_settled"
    assert ok.json()["settlement"]["open_balance"] == "116.00"
    assert purchase_invoice_due_from_supplier(PurchaseInvoice.objects.get(pk=orig.pk)) == D("116.00")

    bad_over_ret = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/allocate-return/",
        {"invoice_id": inv_c.pk, "amount": "150.00"},
        format="json",
        **headers,
    )
    assert bad_over_ret.status_code == 400
    assert "الرصيد المفتوح" in bad_over_ret.json()["error"]
    assert not PurchaseReturnAllocation.objects.filter(purchase_return=ret, invoice=inv_c).exists()


def test_03_case_12_free_return_manual_allocation_settles(env):
    """الحالة 12: مرتجع حرّ بلا أصلية يُخصَّص يدوياً على B ويصير مسوّى."""
    tenant, supplier, product, _ap, _inv, _cash = env
    free_ret = _create_posted_free_return(tenant, supplier, product, amount=D("104.40"))
    inv_b = _post_simple_invoice(
        tenant, supplier, product,
        number="PINV-M4B-C12", unit_price=D("200.00"), invoice_date="2026-06-16",
    )

    client, headers = _api_client(tenant)
    res = client.post(
        f"/api/logistics/purchase-invoices/{free_ret.pk}/allocate-return/",
        {"invoice_id": inv_b.pk, "amount": "104.40"},
        format="json",
        **headers,
    )
    assert res.status_code == 200, res.content
    assert res.json()["settlement"] == {
        "total": "104.40",
        "allocated": "104.40",
        "refunded": "0.00",
        "open_balance": "0.00",
        "status": "settled",
    }
    _assert_twin_parity([inv_b])


def test_04_validation_rejections_no_rows_created(env):
    """رفض كل الحالات غير الصالحة برسائل واضحة و400 ودون إنشاء أي صف."""
    tenant, supplier, product, ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M4B-REJ")
    pay_purchase_invoice(
        orig, cash=D("464.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()

    other_supplier = Partner.objects.create(
        tenant=tenant, name="مورد آخر M4B", partner_type="Supplier", linked_account=ap,
    )
    other_sup_inv = _post_simple_invoice(
        tenant, other_supplier, product, number="PINV-M4B-OTH-SUP", unit_price=D("200"),
    )
    draft_inv = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PINV-M4B-DRAFT",
        invoice_date="2026-06-11",
        partner=supplier,
        currency=tenant._cur,
        exchange_rate=D("1"),
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        subtotal=D("200"),
        grand_total=D("200"),
        is_posted=False,
    )

    usd, _ = Currency.objects.get_or_create(Code="USD", defaults={"Name": "دولار", "Symbol": "$"})
    fx_currency_inv = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PINV-M4B-USD",
        invoice_date="2026-06-11",
        partner=supplier,
        currency=usd,
        exchange_rate=D("1"),
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        subtotal=D("200"),
        grand_total=D("200"),
        is_posted=True,
        status="completed",
    )
    fx_journal = JournalHeader.objects.create(
        tenant=tenant,
        transaction_date="2026-06-11",
        description="قيد بسعر صرف 3.7",
        currency=usd,
        exchange_rate=D("3.7"),
        is_posted=True,
    )
    same_cur_fx_rate_inv = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PINV-M4B-FXRATE",
        invoice_date="2026-06-11",
        partner=supplier,
        currency=tenant._cur,
        exchange_rate=D("1"),
        journal=fx_journal,
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        subtotal=D("200"),
        grand_total=D("200"),
        is_posted=True,
        status="completed",
    )

    valid_b = _post_simple_invoice(
        tenant, supplier, product, number="PINV-M4B-VALID-REJ", unit_price=D("300"),
    )
    _orig2, _item2, draft_ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M4B-DRET", post_return=False,
    )

    orig_leg = _post_local_invoice_via_api(
        tenant, supplier, number="PINV-M4B-LEG-O",
        items_data=[{"product": product, "name": product.name_ar, "quantity": D("2"), "unit_price": D("100"), "total_price": D("200")}],
        receive_on_post=True,
    )
    legacy_ret = _create_legacy_return(
        tenant, original_invoice=orig_leg, partner=supplier,
        return_date="2026-06-16", invoice_number="PRET-M4B-LEG",
        lines=[{"product": product.id, "quantity": D("1"), "unit_price": D("100")}],
    )
    post_purchase_return(legacy_ret, user=tenant._owner)
    legacy_ret.refresh_from_db()

    client, headers = _api_client(tenant)
    cases = [
        (ret.pk, {"invoice_id": other_sup_inv.pk, "amount": "10.00"}, "مورد المرتجع"),
        (ret.pk, {"invoice_id": draft_inv.pk, "amount": "10.00"}, "غير مرحّلة"),
        (ret.pk, {"invoice_id": ret.pk, "amount": "10.00"}, "مرتجع"),
        (ret.pk, {"invoice_id": fx_currency_inv.pk, "amount": "10.00"}, "لا تطابق عملة المرتجع"),
        (ret.pk, {"invoice_id": same_cur_fx_rate_inv.pk, "amount": "10.00"}, "بعملة أجنبية غير مدعوم بعد"),
        (draft_ret.pk, {"invoice_id": valid_b.pk, "amount": "10.00"}, "غير مرحّل"),
        (legacy_ret.pk, {"invoice_id": valid_b.pk, "amount": "10.00"}, "legacy_combined"),
        (ret.pk, {"invoice_id": valid_b.pk, "amount": "0"}, "أكبر من صفر"),
        (ret.pk, {"invoice_id": valid_b.pk, "amount": "-5.00"}, "أكبر من صفر"),
        (ret.pk, {"invoice_id": valid_b.pk, "amount": "abc"}, "صالح"),
        (ret.pk, {"invoice_id": "abc", "amount": "10.00"}, "صالح"),
    ]
    for ret_id, payload, expected_substr in cases:
        res = client.post(
            f"/api/logistics/purchase-invoices/{ret_id}/allocate-return/",
            payload,
            format="json",
            **headers,
        )
        assert res.status_code == 400, f"payload={payload} got {res.status_code}: {res.content}"
        assert expected_substr in res.json()["error"], f"payload={payload} err={res.json()['error']}"

    assert PurchaseReturnAllocation.objects.filter(purchase_return__in=[ret, draft_ret, legacy_ret]).count() == 0


def test_05_tenant_isolation_n2_and_cross_return_deallocate(env):
    """N2: عزل الشركات على الهدف والمرتجع، ومنع فكّ تخصيص مرتجعٍ آخر."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M4B-ISO1")
    pay_purchase_invoice(
        orig, cash=D("464.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()

    # مرتجع ثانٍ في نفس الشركة بتخصيص تلقائي
    orig2, _item2, ret2 = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M4B-ISO1B", post_return=True,
    )
    alloc_other_ret = PurchaseReturnAllocation.objects.get(purchase_return=ret2, invoice=orig2)

    # شركة ثانية بمورد يحمل نفس الاسم تماماً
    t2, sup2, prod2, ap2, _inv2, _cash2 = _setup_tenant("m4b_t2", "شركة أخرى M4B", tenant._cur)
    sup2.name = supplier.name
    sup2.save(update_fields=["name"])
    inv_t2 = _post_simple_invoice(t2, sup2, prod2, number="PINV-M4B-T2", unit_price=D("300.00"))
    _orig_t2, _it_t2, ret_t2 = _setup_std_invoice_and_return(
        t2, sup2, prod2, number="PINV-M4B-T2R", post_return=True,
    )

    client, headers = _api_client(tenant)

    # 1) invoice_id لشركة أخرى يعطي 400 «غير موجودة في هذه الشركة» بلا صف
    r_cross_inv = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/allocate-return/",
        {"invoice_id": inv_t2.pk, "amount": "10.00"},
        format="json",
        **headers,
    )
    assert r_cross_inv.status_code == 400
    assert "غير موجودة في هذه الشركة" in r_cross_inv.json()["error"]
    assert PurchaseReturnAllocation.objects.filter(purchase_return=ret).count() == 0

    # 2) مرتجع من شركة أخرى عبر API يعطي 404
    assert client.get(
        f"/api/logistics/purchase-invoices/{ret_t2.pk}/return-allocation-targets/",
        **headers,
    ).status_code == 404
    assert client.post(
        f"/api/logistics/purchase-invoices/{ret_t2.pk}/allocate-return/",
        {"invoice_id": inv_t2.pk, "amount": "10.00"},
        format="json",
        **headers,
    ).status_code == 404
    assert client.post(
        f"/api/logistics/purchase-invoices/{ret_t2.pk}/deallocate-return/",
        {"allocation_id": alloc_other_ret.pk},
        format="json",
        **headers,
    ).status_code == 404

    # 3) فكّ تخصيص مرتجع آخر في نفس الشركة يعطي 400 والصف باقٍ
    r_cross_dealloc = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/deallocate-return/",
        {"allocation_id": alloc_other_ret.pk},
        format="json",
        **headers,
    )
    assert r_cross_dealloc.status_code == 400
    assert "التخصيص غير موجود على هذا المرتجع" in r_cross_dealloc.json()["error"]
    assert PurchaseReturnAllocation.objects.filter(pk=alloc_other_ret.pk).exists()


def test_06_duplicate_pair_accumulates_single_row(env):
    """الزوج المكرّر: تخصيصان 30 ثم 20 على B ينتجان صفاً واحداً بـ50.00."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M4B-DUP")
    pay_purchase_invoice(
        orig, cash=D("464.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()

    inv_b = _post_simple_invoice(tenant, supplier, product, number="PINV-M4B-DUP-B", unit_price=D("200"))

    allocate_purchase_return(ret, invoice_id=inv_b.pk, amount=D("30.00"), user=tenant._owner)
    allocate_purchase_return(ret, invoice_id=inv_b.pk, amount=D("20.00"), user=tenant._owner)

    rows = PurchaseReturnAllocation.objects.filter(purchase_return=ret, invoice=inv_b)
    assert rows.count() == 1
    alloc = rows.get()
    assert alloc.amount == D("50.00")
    assert alloc.amount_base == D("50.00")


def test_07_deallocate_manual_and_auto_allocations(env):
    """الفكّ: فكّ B يعيد الأرصدة، وفكّ التلقائي على الأصلية يرفع due_from_supplier ويسمح بالتخصيص على B."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M4B-DEAL")
    pay_purchase_invoice(
        orig, cash=D("300.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    orig = PurchaseInvoice.objects.get(pk=orig.pk)
    auto_alloc = PurchaseReturnAllocation.objects.get(purchase_return=ret, invoice=orig)
    assert auto_alloc.amount == D("164.00")

    inv_b = _post_simple_invoice(tenant, supplier, product, number="PINV-M4B-DEAL-B", unit_price=D("300"))
    client, headers = _api_client(tenant)

    # تخصيص الفائض 68 على B ثم فكّه
    r1 = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/allocate-return/",
        {"invoice_id": inv_b.pk, "amount": "68.00"},
        format="json",
        **headers,
    )
    assert r1.status_code == 200
    b_alloc = PurchaseReturnAllocation.objects.get(purchase_return=ret, invoice=inv_b)

    r_un1 = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/deallocate-return/",
        {"allocation_id": b_alloc.pk},
        format="json",
        **headers,
    )
    assert r_un1.status_code == 200
    assert r_un1.json()["open_balance"] == "68.00"
    assert purchase_invoice_payment_summary(PurchaseInvoice.objects.get(pk=inv_b.pk))["remaining_balance"] == D("300.00")

    # فكّ التخصيص التلقائي على الأصلية
    r_un_auto = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/deallocate-return/",
        {"allocation_id": auto_alloc.pk},
        format="json",
        **headers,
    )
    assert r_un_auto.status_code == 200
    assert r_un_auto.json()["open_balance"] == "232.00"
    assert purchase_invoice_due_from_supplier(PurchaseInvoice.objects.get(pk=orig.pk)) == D("232.00")

    # الآن يمكن تخصيص كامل 232 على B
    r2 = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/allocate-return/",
        {"invoice_id": inv_b.pk, "amount": "232.00"},
        format="json",
        **headers,
    )
    assert r2.status_code == 200
    assert r2.json()["settlement"]["status"] == "settled"
    _assert_twin_parity([inv_b, orig])


def test_08_item10_target_unpost_blocked_and_return_unpost_blocked(env):
    """البند 10: تخصيص يدوي يمنع إلغاء ترحيل B (مجموعاً مع سند صرف)، وبعد الفكّ ينجح؛ وإلغاء المرتجع نفسه مرفوض."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M4B-UNP")
    pay_purchase_invoice(
        orig, cash=D("464.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()

    inv_b = _post_simple_invoice(tenant, supplier, product, number="PINV-M4B-UNP-B", unit_price=D("300"))
    pay_purchase_invoice(
        inv_b, cash=D("50.00"), cash_account_id=cash.id,
        payment_date="2026-06-13", user=tenant._owner,
    )

    client, headers = _api_client(tenant)
    alloc_res = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/allocate-return/",
        {"invoice_id": inv_b.pk, "amount": "68.00"},
        format="json",
        **headers,
    )
    assert alloc_res.status_code == 200
    alloc_id = PurchaseReturnAllocation.objects.get(purchase_return=ret, invoice=inv_b).pk

    # إلغاء ترحيل المرتجع نفسه وعليه تخصيص على B يُرفض
    r_ret_unpost = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/unpost/",
        {},
        format="json",
        **headers,
    )
    assert r_ret_unpost.status_code == 400
    assert inv_b.invoice_number in r_ret_unpost.json()["error"]

    # إلغاء ترحيل B وعليها سند + تخصيص المرتجع اليدوي يُجمع في رسالة واحدة
    r_b_unpost_both = client.post(
        f"/api/logistics/purchase-invoices/{inv_b.pk}/unpost/",
        {},
        format="json",
        **headers,
    )
    assert r_b_unpost_both.status_code == 400
    err_both = r_b_unpost_both.json()["error"]
    assert "سندات صرف مرحّلة" in err_both
    assert f"احذف تخصيص المرتجع {ret.invoice_number} على هذه الفاتورة أولاً." in err_both

    # فاتورة B2 بلا سند صرف وعليها تخصيص يدوي فقط ← يُرفض ثم ينجح بعد الفكّ
    inv_b2 = _post_simple_invoice(tenant, supplier, product, number="PINV-M4B-UNP-B2", unit_price=D("200"))
    client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/allocate-return/",
        {"invoice_id": inv_b2.pk, "amount": "40.00"},
        format="json",
        **headers,
    )
    alloc_b2_id = PurchaseReturnAllocation.objects.get(purchase_return=ret, invoice=inv_b2).pk

    r_b2_blocked = client.post(
        f"/api/logistics/purchase-invoices/{inv_b2.pk}/unpost/",
        {},
        format="json",
        **headers,
    )
    assert r_b2_blocked.status_code == 400
    assert f"احذف تخصيص المرتجع {ret.invoice_number} على هذه الفاتورة أولاً." in r_b2_blocked.json()["error"]

    # فكّ تخصيص B2 ← ينجح إلغاء ترحيل B2
    deallocate_purchase_return(ret, allocation_id=alloc_b2_id, user=tenant._owner)
    r_b2_ok = client.post(
        f"/api/logistics/purchase-invoices/{inv_b2.pk}/unpost/",
        {},
        format="json",
        **headers,
    )
    assert r_b2_ok.status_code == 200, r_b2_ok.content
    assert PurchaseReturnAllocation.objects.filter(pk=alloc_id).exists()


def test_09_permissions_enforced_with_arabic_label(env):
    """الصلاحيات: sales يُمنع 403 من allocate/deallocate بتسمية الصلاحية، وess من targets، وprocurement ينجح."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M4B-PERM")
    pay_purchase_invoice(
        orig, cash=D("464.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()

    inv_b = _post_simple_invoice(tenant, supplier, product, number="PINV-M4B-PERM-B", unit_price=D("200"))

    def _client_for(username, role):
        u = User.objects.create_user(username=username, password="x")
        UserCompanyMembership.objects.create(user=u, tenant=tenant, role=role)
        c = APIClient()
        c.force_authenticate(user=u)
        c.credentials(HTTP_X_TENANT_ID=str(tenant.TenantID))
        return c

    sales_client = _client_for("m4b-sales", "sales")
    ess_client = _client_for("m4b-ess", "ess")
    proc_client = _client_for("m4b-proc", "procurement")

    r_ess_targets = ess_client.get(
        f"/api/logistics/purchase-invoices/{ret.pk}/return-allocation-targets/",
    )
    assert r_ess_targets.status_code == 403
    assert "عرض فواتير الشراء" in r_ess_targets.json()["detail"]

    r_sales_alloc = sales_client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/allocate-return/",
        {"invoice_id": inv_b.pk, "amount": "50.00"},
        format="json",
    )
    assert r_sales_alloc.status_code == 403
    assert "إنشاء سند صرف" in r_sales_alloc.json()["detail"]
    assert PurchaseReturnAllocation.objects.filter(purchase_return=ret).count() == 0

    r_proc_targets = proc_client.get(
        f"/api/logistics/purchase-invoices/{ret.pk}/return-allocation-targets/",
    )
    assert r_proc_targets.status_code == 200

    r_proc_alloc = proc_client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/allocate-return/",
        {"invoice_id": inv_b.pk, "amount": "50.00"},
        format="json",
    )
    assert r_proc_alloc.status_code == 200, r_proc_alloc.content
    alloc_id = PurchaseReturnAllocation.objects.get(purchase_return=ret, invoice=inv_b).pk

    r_sales_dealloc = sales_client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/deallocate-return/",
        {"allocation_id": alloc_id},
        format="json",
    )
    assert r_sales_dealloc.status_code == 403
    assert "إنشاء سند صرف" in r_sales_dealloc.json()["detail"]
    assert PurchaseReturnAllocation.objects.filter(pk=alloc_id).exists()

    r_proc_dealloc = proc_client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/deallocate-return/",
        {"allocation_id": alloc_id},
        format="json",
    )
    assert r_proc_dealloc.status_code == 200
    assert not PurchaseReturnAllocation.objects.filter(pk=alloc_id).exists()


def test_10_return_allocation_targets_fifo_and_filters(env):
    """الأهداف: FIFO، دقّة is_original، استبعاد مورد آخر وشركة أخرى ومسودّة ومتبقٍ 0 ومرتجع."""
    tenant, supplier, product, ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M4B-TGT0")
    pay_purchase_invoice(
        orig, cash=D("300.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()

    # فواتير لنفس المورد بتواريخ مختلفة: الأحدث تُنشأ أولاً ثم الأقدم للتحقق من FIFO
    b_newer = _post_simple_invoice(
        tenant, supplier, product,
        number="PINV-M4B-NEW", unit_price=D("120"), invoice_date="2026-06-20",
    )
    b_older = _post_simple_invoice(
        tenant, supplier, product,
        number="PINV-M4B-OLD", unit_price=D("150"), invoice_date="2026-06-05",
    )
    b_same_date_second = _post_simple_invoice(
        tenant, supplier, product,
        number="PINV-M4B-SAME2", unit_price=D("90"), invoice_date="2026-06-05",
    )
    # مستبعدات: مدفوعة بالكامل (متبقٍ 0)، مسودة، مورد آخر، شركة أخرى، ومرتجع (ret نفسه)
    b_paid = _post_simple_invoice(
        tenant, supplier, product,
        number="PINV-M4B-PAID0", unit_price=D("80"), invoice_date="2026-06-03",
    )
    pay_purchase_invoice(
        b_paid, cash=D("80.00"), cash_account_id=cash.id,
        payment_date="2026-06-03", user=tenant._owner,
    )
    PurchaseInvoice.objects.create(
        tenant=tenant, invoice_number="PINV-M4B-DRF", invoice_date="2026-06-04",
        partner=supplier, currency=tenant._cur, exchange_rate=D("1"),
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        subtotal=D("100"), grand_total=D("100"), is_posted=False,
    )
    other_sup = Partner.objects.create(
        tenant=tenant, name="مورد مختلف", partner_type="Supplier", linked_account=ap,
    )
    _post_simple_invoice(
        tenant, other_sup, product,
        number="PINV-M4B-OTHSUP", unit_price=D("100"), invoice_date="2026-06-04",
    )
    t2, sup2, prod2, _ap2, _inv2, _cash2 = _setup_tenant("m4b_tgt2", "شركة هدف2", tenant._cur)
    _post_simple_invoice(
        t2, sup2, prod2,
        number="PINV-M4B-T2TGT", unit_price=D("100"), invoice_date="2026-06-04",
    )
    fx_j_tgt = JournalHeader.objects.create(
        tenant=tenant,
        transaction_date="2026-06-04",
        description="قيد بسعر صرف 3.7",
        currency=tenant._cur,
        exchange_rate=D("3.7"),
        is_posted=True,
    )
    PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PINV-M4B-FXTGT",
        invoice_date="2026-06-04",
        partner=supplier,
        currency=tenant._cur,
        exchange_rate=D("1"),
        journal=fx_j_tgt,
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        subtotal=D("100"),
        grand_total=D("100"),
        is_posted=True,
        status="completed",
    )

    # تخصيص يدوي جزئي 20 على b_newer ليظهر في allocations بـ is_original=False
    allocate_purchase_return(ret, invoice_id=b_newer.pk, amount=D("20.00"), user=tenant._owner)

    client, headers = _api_client(tenant)
    res = client.get(
        f"/api/logistics/purchase-invoices/{ret.pk}/return-allocation-targets/",
        **headers,
    )
    assert res.status_code == 200, res.content
    payload = res.json()
    assert payload["open_balance"] == "48.00"
    assert payload["settlement"] == {
        "total": "232.00",
        "allocated": "184.00",
        "refunded": "0.00",
        "open_balance": "48.00",
        "status": "partially_settled",
    }
    assert [
        (a["invoice_id"], a["invoice_number"], a["amount"], a["is_original"])
        for a in payload["allocations"]
    ] == [
        (orig.pk, orig.invoice_number, "164.00", True),
        (b_newer.pk, b_newer.invoice_number, "20.00", False),
    ]
    assert [
        (t["id"], t["invoice_number"], t["invoice_date"], t["remaining"])
        for t in payload["targets"]
    ] == [
        (b_older.pk, b_older.invoice_number, "2026-06-05", "150.00"),
        (b_same_date_second.pk, b_same_date_second.invoice_number, "2026-06-05", "90.00"),
        (b_newer.pk, b_newer.invoice_number, "2026-06-20", "100.00"),
    ]


def test_11_large_amount_1e26_rejected_400_and_rounding_half_up(env):
    """مبلغ ضخم (1e26) يُرفض بـ400 لا 500، ومبلغ 10.005 يُقرّب إلى 10.01 (ROUND_HALF_UP)."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M4B-AMT1")
    pay_purchase_invoice(
        orig, cash=D("464.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()

    inv_b = _post_simple_invoice(
        tenant, supplier, product, number="PINV-M4B-AMT-B", unit_price=D("200.00"),
    )
    client, headers = _api_client(tenant)

    res_huge = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/allocate-return/",
        {"invoice_id": inv_b.pk, "amount": "1e26"},
        format="json",
        **headers,
    )
    assert res_huge.status_code == 400, res_huge.content
    assert "صالح" in res_huge.json()["error"]
    assert not PurchaseReturnAllocation.objects.filter(purchase_return=ret, invoice=inv_b).exists()

    res_round = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/allocate-return/",
        {"invoice_id": inv_b.pk, "amount": "10.005"},
        format="json",
        **headers,
    )
    assert res_round.status_code == 200, res_round.content
    alloc = PurchaseReturnAllocation.objects.get(purchase_return=ret, invoice=inv_b)
    assert alloc.amount == D("10.01")
    assert alloc.amount_base == D("10.01")


def test_12_target_other_return_rejected_and_deallocate_unposted_return_rejected(env):
    """رفض التخصيص على مرتجع آخر للمورد نفسه بـ400، ورفض فكّ التخصيص على مرتجع غير مرحّل بـ400."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M4B-R2R1")
    pay_purchase_invoice(
        orig, cash=D("464.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()

    other_ret = _create_posted_free_return(tenant, supplier, product)
    client, headers = _api_client(tenant)

    res_r2r = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/allocate-return/",
        {"invoice_id": other_ret.pk, "amount": "10.00"},
        format="json",
        **headers,
    )
    assert res_r2r.status_code == 400, res_r2r.content
    assert res_r2r.json()["error"] == f"لا يمكن التخصيص على مرتجع الشراء #{other_ret.invoice_number}."
    assert not PurchaseReturnAllocation.objects.filter(purchase_return=ret, invoice=other_ret).exists()

    inv_b = _post_simple_invoice(
        tenant, supplier, product, number="PINV-M4B-UNP-DEAL", unit_price=D("200.00"),
    )
    alloc = allocate_purchase_return(ret, invoice_id=inv_b.pk, amount=D("25.00"), user=tenant._owner)
    PurchaseInvoice.objects.filter(pk=ret.pk).update(is_posted=False)

    res_unposted_dealloc = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/deallocate-return/",
        {"allocation_id": alloc.pk},
        format="json",
        **headers,
    )
    assert res_unposted_dealloc.status_code == 400, res_unposted_dealloc.content
    assert res_unposted_dealloc.json()["error"] == "المرتجع غير مرحّل — التخصيص متاحٌ لمرتجعٍ مرحَّل فقط."
    assert PurchaseReturnAllocation.objects.filter(pk=alloc.pk).exists()
