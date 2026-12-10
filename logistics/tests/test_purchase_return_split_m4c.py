"""اختبارات الاسترداد النقدي لفائض مرتجع الفاتورة (تذكرة PRET-M4c-CASH-REFUND)."""
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from accounting.models import JournalLine
from logistics.services import (
    pay_purchase_invoice,
    post_purchase_return,
    purchase_return_settlement,
    unpost_purchase_return,
)
from logistics.tests.test_purchase_return_split_m1 import (
    _create_legacy_return,
    _post_local_invoice_via_api,
    _setup_tenant,
    env,  # noqa: F401 — fixture reused from M1
)
from logistics.tests.test_purchase_return_split_m4a import (
    _api_client,
    _setup_std_invoice_and_return,
)
from partners.models import Partner
from sales.models import CustomerPayment, PartyRefundAllocation, PaymentAllocation, SalesInvoice
from sales.services.party_surplus import party_surplus_rows
from tenants.models import Currency

pytestmark = pytest.mark.django_db

D = Decimal


def _post_refund_api(
    client,
    headers,
    *,
    partner_id,
    amount,
    currency_id,
    cash_account_id,
    sources,
    payment_date="2026-06-20",
    exchange_rate="1",
    auto_post=False,
    kind="receipt",
):
    return client.post(
        "/api/sales/payments/",
        {
            "partner": partner_id,
            "payment_date": payment_date,
            "amount": str(amount),
            "currency": currency_id,
            "exchange_rate": str(exchange_rate),
            "cash_or_bank_account": cash_account_id,
            "kind": kind,
            "auto_post": auto_post,
            "refund_sources": sources,
        },
        format="json",
        **headers,
    )


def _setup_case_3(env, *, number="PINV-M4C-C3"):
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(tenant, supplier, product, number=number)
    pay_purchase_invoice(
        orig,
        cash=D("300.00"),
        cash_account_id=cash.id,
        payment_date="2026-06-02",
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    orig.refresh_from_db()
    return tenant, supplier, product, cash, orig, ret


def test_01_case_3_surplus_and_cash_refund_settles_return(env):
    """الحالة 3 بأرقامها: 464 مدفوع 300 ومرتجع 232 (تلقائي 164، فائض 68) ← استرداد نقدي 68 يغلق التسوية."""
    tenant, supplier, _product, cash, _orig, ret = _setup_case_3(env, number="PINV-M4C-01")
    settlement_before = purchase_return_settlement(ret)
    assert settlement_before == {
        "total": D("232.00"),
        "allocated": D("164.00"),
        "refunded": D("0.00"),
        "open_balance": D("68.00"),
        "status": "partially_settled",
    }

    surplus = party_surplus_rows(tenant.TenantID, supplier)
    assert len(surplus) == 1
    assert surplus[0]["source"] == "purchase_return"
    assert surplus[0]["id"] == ret.pk
    assert surplus[0]["unallocated"] == "68.00"
    assert surplus[0]["amount"] == "232.00"
    assert surplus[0]["label"] == f"مرتجع فاتورة {ret.invoice_number}"
    assert surplus[0]["currency"] == ret.currency_id

    client, headers = _api_client(tenant)
    surplus_res = client.get(f"/api/partners/{supplier.pk}/surplus/", **headers)
    assert surplus_res.status_code == 200
    assert surplus_res.json()["rows"] == surplus

    create_res = _post_refund_api(
        client,
        headers,
        partner_id=supplier.pk,
        amount="68",
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[{"source": "purchase_return", "id": ret.pk, "amount": "68"}],
        auto_post=False,
    )
    assert create_res.status_code == 201, create_res.content
    refund_id = create_res.json()["id"]
    assert create_res.json()["is_posted"] is False

    post_res = client.post(f"/api/sales/payments/{refund_id}/post/", {}, format="json", **headers)
    assert post_res.status_code == 200, post_res.content
    assert post_res.json()["is_posted"] is True

    ret.refresh_from_db()
    assert purchase_return_settlement(ret) == {
        "total": D("232.00"),
        "allocated": D("164.00"),
        "refunded": D("68.00"),
        "open_balance": D("0.00"),
        "status": "settled",
    }
    assert party_surplus_rows(tenant.TenantID, supplier) == []

    # قيد الاسترداد عبر المسار القائم: Dr الصندوق 68 / Cr ذمم المورد 68
    refund_obj = CustomerPayment.objects.get(pk=refund_id)
    lines = list(JournalLine.objects.filter(journal=refund_obj.journal).select_related("account"))
    assert any(l.account_id == cash.pk and l.debit == D("68.00") and l.partner_id is None for l in lines)
    assert any(l.partner_id == supplier.pk and l.credit == D("68.00") for l in lines)


def test_02_over_refund_rejected_with_no_payment_or_allocation_created(env):
    """تجاوز الفائض: استرداد 68.02 من فائض 68 يُرفض 400 ولا ينشئ سنداً ولا صف تخصيص."""
    tenant, supplier, _product, cash, _orig, ret = _setup_case_3(env, number="PINV-M4C-02")
    client, headers = _api_client(tenant)

    before_payments = CustomerPayment.objects.count()
    before_allocs = PartyRefundAllocation.objects.count()

    res = _post_refund_api(
        client,
        headers,
        partner_id=supplier.pk,
        amount="68.02",
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[{"source": "purchase_return", "id": ret.pk, "amount": "68.02"}],
        auto_post=False,
    )
    assert res.status_code == 400, res.content
    assert "يتجاوز فائضه" in res.content.decode()
    assert CustomerPayment.objects.count() == before_payments
    assert PartyRefundAllocation.objects.count() == before_allocs


def test_03_currency_mismatch_rejected(env):
    """عملة مختلفة: سند بعملة غير عملة المرتجع يُرفض 400 بـ«بعملةٍ غير عملة السند»."""
    tenant, supplier, _product, cash, _orig, ret = _setup_case_3(env, number="PINV-M4C-03")
    usd, _ = Currency.objects.get_or_create(Code="USD", defaults={"Name": "دولار", "Symbol": "$"})
    client, headers = _api_client(tenant)

    res = _post_refund_api(
        client,
        headers,
        partner_id=supplier.pk,
        amount="68",
        currency_id=usd.pk,
        exchange_rate="3.7",
        cash_account_id=cash.pk,
        sources=[{"source": "purchase_return", "id": ret.pk, "amount": "68"}],
        auto_post=False,
    )
    assert res.status_code == 400, res.content
    assert "بعملةٍ غير عملة السند" in str(res.content.decode())


def test_04_invalid_return_sources_rejected(env):
    """مرتجع غير صالح كمصدر: مسوّدة، أو legacy_combined، أو لمورد آخر، أو لشركة أخرى ← 400."""
    tenant, supplier, product, ap, _inv, cash = env
    client, headers = _api_client(tenant)

    # 1) مسوّدة مرتجع (غير مرحّل)
    _orig_d, _item_d, draft_ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M4C-04D", post_return=False,
    )
    # 2) مرتجع legacy_combined مرحّل
    orig_leg = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M4C-04L",
        items_data=[{"product": product, "name": product.name_ar, "quantity": D("2"), "unit_price": D("100"), "total_price": D("200")}],
        receive_on_post=True,
    )
    legacy_ret = _create_legacy_return(
        tenant,
        original_invoice=orig_leg,
        partner=supplier,
        return_date="2026-06-16",
        invoice_number="PRET-M4C-LEG",
        lines=[{"product": product.id, "quantity": D("1"), "unit_price": D("100")}],
    )
    post_purchase_return(legacy_ret, user=tenant._owner)
    legacy_ret.refresh_from_db()

    # 3) مرتجع مرحّل لمورد آخر في نفس الشركة
    other_supplier = Partner.objects.create(
        tenant=tenant, name="مورد آخر M4c", partner_type="Supplier", linked_account=ap,
    )
    _orig_os, _item_os, other_sup_ret = _setup_std_invoice_and_return(
        tenant, other_supplier, product, number="PINV-M4C-04S", post_return=True,
    )

    # 4) مرتجع مرحّل لشركة أخرى
    other_tenant, other_t_supplier, other_t_prod, _oap, _oinv, _ocash = _setup_tenant(
        "m4c_other_owner", "شركة أخرى M4c", tenant._cur,
    )
    _orig_ot, _item_ot, other_tenant_ret = _setup_std_invoice_and_return(
        other_tenant, other_t_supplier, other_t_prod, number="PINV-M4C-04T", post_return=True,
    )

    for label, bad_ret in (
        ("draft", draft_ret),
        ("legacy", legacy_ret),
        ("other_supplier", other_sup_ret),
        ("other_tenant", other_tenant_ret),
    ):
        res = _post_refund_api(
            client,
            headers,
            partner_id=supplier.pk,
            amount="10",
            currency_id=tenant._cur.pk,
            cash_account_id=cash.pk,
            sources=[{"source": "purchase_return", "id": bad_ret.pk, "amount": "10"}],
            auto_post=False,
        )
        assert res.status_code == 400, (label, res.content)
        assert "ليس فائضاً مرحَّلاً لهذا الطرف" in str(res.content.decode()), label


def test_05_guard_at_post_blocks_double_refund_of_same_surplus(env):
    """الحارس عند الترحيل: سندان مسوّدتان كلّ بـ68 على المرتجع نفسه؛ الأول يُرحّل والثاني يُرفض."""
    tenant, supplier, _product, cash, _orig, ret = _setup_case_3(env, number="PINV-M4C-05")
    client, headers = _api_client(tenant)

    r1 = _post_refund_api(
        client,
        headers,
        partner_id=supplier.pk,
        amount="68",
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[{"source": "purchase_return", "id": ret.pk, "amount": "68"}],
        auto_post=False,
    )
    assert r1.status_code == 201, r1.content
    r2 = _post_refund_api(
        client,
        headers,
        partner_id=supplier.pk,
        amount="68",
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[{"source": "purchase_return", "id": ret.pk, "amount": "68"}],
        auto_post=False,
    )
    assert r2.status_code == 201, r2.content

    p1 = client.post(f"/api/sales/payments/{r1.json()['id']}/post/", {}, format="json", **headers)
    assert p1.status_code == 200, p1.content

    p2 = client.post(f"/api/sales/payments/{r2.json()['id']}/post/", {}, format="json", **headers)
    assert p2.status_code == 400, p2.content
    assert "ليس فائضاً مرحَّلاً لهذا الطرف" in str(p2.content.decode())


def test_06_case_17_draft_and_posted_refund_block_unpost_until_deleted(env):
    """الحالة 17: استرداد مسوّدة أو مرحّل يمنع إلغاء ترحيل المرتجع بـ«احذف الاسترداد #N أولاً.» وبعد الحذف يُلغى."""
    tenant, supplier, _product, cash, _orig, ret = _setup_case_3(env, number="PINV-M4C-06")
    client, headers = _api_client(tenant)

    res = _post_refund_api(
        client,
        headers,
        partner_id=supplier.pk,
        amount="68",
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[{"source": "purchase_return", "id": ret.pk, "amount": "68"}],
        auto_post=False,
    )
    assert res.status_code == 201, res.content
    refund_id = res.json()["id"]

    # 1) مسوّدة استرداد تمنع إلغاء ترحيل المرتجع
    with pytest.raises(ValidationError) as exc_draft:
        unpost_purchase_return(ret, user=tenant._owner)
    assert f"احذف الاسترداد #{refund_id} أولاً." in exc_draft.value.messages[0]

    api_draft = client.post(f"/api/logistics/purchase-invoices/{ret.pk}/unpost/", {}, format="json", **headers)
    assert api_draft.status_code == 400
    assert f"احذف الاسترداد #{refund_id} أولاً." in api_draft.json()["error"]

    # 2) وبعد ترحيله أيضاً يمنع
    post_res = client.post(f"/api/sales/payments/{refund_id}/post/", {}, format="json", **headers)
    assert post_res.status_code == 200, post_res.content

    api_posted = client.post(f"/api/logistics/purchase-invoices/{ret.pk}/unpost/", {}, format="json", **headers)
    assert api_posted.status_code == 400
    assert f"احذف الاسترداد #{refund_id} أولاً." in api_posted.json()["error"]

    # 3) وبعد حذف السند (بإلغاء ترحيله ثم حذفه أو عبر DELETE) يُلغى ترحيل المرتجع بنجاح
    del_res = client.delete(f"/api/sales/payments/{refund_id}/", **headers)
    assert del_res.status_code in (200, 204), del_res.content

    unpost_ok = client.post(f"/api/logistics/purchase-invoices/{ret.pk}/unpost/", {}, format="json", **headers)
    assert unpost_ok.status_code == 200, unpost_ok.content
    ret.refresh_from_db()
    assert ret.is_posted is False


def test_07_statement_details_label_shows_purchase_return_not_none(env):
    """وسم الكشف: سطر سند القبض في كشف حساب المورد يحوي «استرداد من مرتجع فاتورة <رقمه>» بلا «#None»."""
    tenant, supplier, _product, cash, _orig, ret = _setup_case_3(env, number="PINV-M4C-07")
    client, headers = _api_client(tenant)

    res = _post_refund_api(
        client,
        headers,
        partner_id=supplier.pk,
        amount="68",
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[{"source": "purchase_return", "id": ret.pk, "amount": "68"}],
        auto_post=True,
    )
    assert res.status_code == 201, res.content
    assert res.json()["is_posted"] is True

    stmt_res = client.get(f"/api/partners/{supplier.pk}/statement/", **headers)
    assert stmt_res.status_code == 200, stmt_res.content
    rows = stmt_res.json()["results"]
    (receipt,) = [r for r in rows if r["reference_type"] == "CUSTOMER_PAYMENT"]
    assert receipt["details"] == [
        {"text": f"استرداد من مرتجع فاتورة {ret.invoice_number}", "amount": "68.00"}
    ]
    assert "#None" not in str(receipt)


def test_08_duplicate_source_rows_summed_at_create(env):
    """B1 (إنشاء): تكرار المصدر نفسه في سند واحد يُجمع قبل فحص الفائض ← 400 بلا كتابة."""
    tenant, supplier, _product, cash, _orig, ret = _setup_case_3(env, number="PINV-M4C-08")
    client, headers = _api_client(tenant)

    before_payments = CustomerPayment.objects.count()
    before_allocs = PartyRefundAllocation.objects.count()

    res = _post_refund_api(
        client,
        headers,
        partner_id=supplier.pk,
        amount="80",
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[
            {"source": "purchase_return", "id": ret.pk, "amount": "40"},
            {"source": "purchase_return", "id": ret.pk, "amount": "40"},
        ],
        auto_post=False,
    )
    assert res.status_code == 400, res.content
    assert "يتجاوز فائضه" in res.content.decode()
    assert CustomerPayment.objects.count() == before_payments
    assert PartyRefundAllocation.objects.count() == before_allocs


def test_09_duplicate_source_rows_within_surplus_accepted(env):
    """B1 (انحدار): صفّان للمرتجع نفسه مجموعهما ضمن الفائض (30+38=68) يُقبلان ويغلقان التسوية."""
    tenant, supplier, _product, cash, _orig, ret = _setup_case_3(env, number="PINV-M4C-09")
    client, headers = _api_client(tenant)

    res = _post_refund_api(
        client,
        headers,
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
    assert res.status_code == 201, res.content
    assert res.json()["is_posted"] is True

    ret.refresh_from_db()
    settlement = purchase_return_settlement(ret)
    assert settlement["status"] == "settled"
    assert settlement["open_balance"] == D("0.00")


def test_10_duplicate_source_rows_summed_at_post(env):
    """B1 (ترحيل): صفّ ثانٍ للمصدر نفسه عبر ORM يتجاوز بمجموعه الفائض يُرفض عند الترحيل 400."""
    tenant, supplier, _product, cash, _orig, ret = _setup_case_3(env, number="PINV-M4C-10")
    client, headers = _api_client(tenant)

    create_res = _post_refund_api(
        client,
        headers,
        partner_id=supplier.pk,
        amount="68",
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[{"source": "purchase_return", "id": ret.pk, "amount": "68"}],
        auto_post=False,
    )
    assert create_res.status_code == 201, create_res.content
    refund_id = create_res.json()["id"]

    PartyRefundAllocation.objects.create(
        tenant=tenant,
        refund_id=refund_id,
        source_purchase_return=ret,
        amount=D("10.00"),
        amount_base=D("10.00"),
    )

    post_res = client.post(f"/api/sales/payments/{refund_id}/post/", {}, format="json", **headers)
    assert post_res.status_code == 400, post_res.content
    assert "يتجاوز فائضه" in post_res.content.decode()

    refund_obj = CustomerPayment.objects.get(pk=refund_id)
    assert refund_obj.is_posted is False


def test_11_refund_amount_edited_below_allocations_rejected_at_post(env):
    """I-1 (ترحيل): تعديل مبلغ السند المسوّدة دون مجموع صفوف مصادره يُرفض عند الترحيل 400 بلا قيد."""
    tenant, supplier, _product, cash, _orig, ret = _setup_case_3(env, number="PINV-M4C-11")
    client, headers = _api_client(tenant)

    create_res = _post_refund_api(
        client,
        headers,
        partner_id=supplier.pk,
        amount="68",
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[{"source": "purchase_return", "id": ret.pk, "amount": "68"}],
        auto_post=False,
    )
    assert create_res.status_code == 201, create_res.content
    refund_id = create_res.json()["id"]

    patch_res = client.patch(f"/api/sales/payments/{refund_id}/", {"amount": "10"}, format="json", **headers)
    assert patch_res.status_code == 200, patch_res.content
    assert CustomerPayment.objects.get(pk=refund_id).amount == D("10.00")

    lines_before = JournalLine.objects.count()
    post_res = client.post(f"/api/sales/payments/{refund_id}/post/", {}, format="json", **headers)
    assert post_res.status_code == 400, post_res.content
    assert "يتجاوز مبلغ السند" in post_res.content.decode()

    refund_obj = CustomerPayment.objects.get(pk=refund_id)
    assert refund_obj.is_posted is False
    assert JournalLine.objects.count() == lines_before
    ret.refresh_from_db()
    assert purchase_return_settlement(ret)["open_balance"] == D("68.00")


def test_12_refund_kind_patched_rejected_at_post(env):
    """F-1 (ترحيل): تغيير kind لمسوّدة الاسترداد إلى refund عبر PATCH يُرفض عند الترحيل 400 بلا قيد."""
    tenant, supplier, _product, cash, _orig, ret = _setup_case_3(env, number="PINV-M4C-12")
    client, headers = _api_client(tenant)

    create_res = _post_refund_api(
        client,
        headers,
        partner_id=supplier.pk,
        amount="68",
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[{"source": "purchase_return", "id": ret.pk, "amount": "68"}],
        auto_post=False,
    )
    assert create_res.status_code == 201, create_res.content
    refund_id = create_res.json()["id"]

    patch_res = client.patch(f"/api/sales/payments/{refund_id}/", {"kind": "refund"}, format="json", **headers)
    assert patch_res.status_code == 200, patch_res.content
    assert CustomerPayment.objects.get(pk=refund_id).kind == CustomerPayment.KIND_REFUND

    lines_before = JournalLine.objects.count()
    post_res = client.post(f"/api/sales/payments/{refund_id}/post/", {}, format="json", **headers)
    assert post_res.status_code == 400, post_res.content
    assert "بسند قبض" in post_res.content.decode()

    refund_obj = CustomerPayment.objects.get(pk=refund_id)
    assert refund_obj.is_posted is False
    assert JournalLine.objects.count() == lines_before
    ret.refresh_from_db()
    assert purchase_return_settlement(ret)["open_balance"] == D("68.00")


def test_13_refund_draft_allocate_to_invoice_rejected(env):
    """F-2 (توزيع): توزيع سند استرداد مسوّدة بمصادر فائض على فاتورة يُرفض 400 ولا ينشئ PaymentAllocation."""
    tenant, supplier, _product, cash, _orig, ret = _setup_case_3(env, number="PINV-M4C-13")
    client, headers = _api_client(tenant)

    # مبلغ السند أكبر من مصدر الفائض (80 مقابل 68) حتى لا يُرفض بسبب تجاوز المبلغ قبل حارس الاسترداد.
    create_res = _post_refund_api(
        client,
        headers,
        partner_id=supplier.pk,
        amount="80",
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[{"source": "purchase_return", "id": ret.pk, "amount": "68"}],
        auto_post=False,
    )
    assert create_res.status_code == 201, create_res.content
    refund_id = create_res.json()["id"]

    inv = SalesInvoice.objects.create(
        tenant=tenant,
        invoice_number="SI-M4C-13",
        customer=supplier,
        currency=tenant._cur,
        invoice_date="2026-06-15",
        invoice_type=SalesInvoice.INVOICE_CREDIT,
        grand_total=D("100.00"),
        status=SalesInvoice.STATUS_POSTED,
    )

    allocs_before = PaymentAllocation.objects.count()
    alloc_res = client.post(
        f"/api/sales/payments/{refund_id}/allocate/",
        {"allocations": [{"invoice": inv.pk, "amount": "10"}]},
        format="json",
        **headers,
    )
    assert alloc_res.status_code == 400, alloc_res.content
    assert "لا يُوزَّع على فواتير" in alloc_res.content.decode()
    assert PaymentAllocation.objects.count() == allocs_before


def test_14_invoice_allocation_on_refund_rejected_at_post(env):
    """F-2 (ترحيل): سند استرداد مسوّدة عليه PaymentAllocation بالـORM يُرفض عند الترحيل 400 بلا قيد."""
    tenant, supplier, _product, cash, _orig, ret = _setup_case_3(env, number="PINV-M4C-14")
    client, headers = _api_client(tenant)

    create_res = _post_refund_api(
        client,
        headers,
        partner_id=supplier.pk,
        amount="68",
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[{"source": "purchase_return", "id": ret.pk, "amount": "68"}],
        auto_post=False,
    )
    assert create_res.status_code == 201, create_res.content
    refund_id = create_res.json()["id"]

    inv = SalesInvoice.objects.create(
        tenant=tenant,
        invoice_number="SI-M4C-14",
        customer=supplier,
        currency=tenant._cur,
        invoice_date="2026-06-15",
        invoice_type=SalesInvoice.INVOICE_CREDIT,
        grand_total=D("100.00"),
        status=SalesInvoice.STATUS_POSTED,
    )
    PaymentAllocation.objects.create(
        tenant=tenant,
        payment_id=refund_id,
        invoice=inv,
        amount=D("10.00"),
    )

    lines_before = JournalLine.objects.count()
    post_res = client.post(f"/api/sales/payments/{refund_id}/post/", {}, format="json", **headers)
    assert post_res.status_code == 400, post_res.content
    assert "لا يُوزَّع على فواتير" in post_res.content.decode()

    refund_obj = CustomerPayment.objects.get(pk=refund_id)
    assert refund_obj.is_posted is False
    assert JournalLine.objects.count() == lines_before
