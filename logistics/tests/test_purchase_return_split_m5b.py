"""اختبارات تطابق ملخّص الدفع لمرتجع الفاتورة المرحّل مع تسويته (تذكرة PRET-M5b-RETURN-PAYMENT-SUMMARY)."""
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from accounting.models import Account
from accounting.services import create_fiscal_year
from core.payments import document_payment_summary
from logistics.models import PurchaseInvoice, PurchaseReturnAllocation
from logistics.services import (
    pay_purchase_invoice,
    post_purchase_return,
    purchase_invoice_fees_total,
    purchase_invoice_payment_summary,
    purchase_invoice_recorded_paid,
    purchase_return_settlement,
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
from logistics.tests.test_purchase_return_split_m4c import (
    _post_refund_api,
    _setup_case_3,
)
from partners.models import Partner
from sales.models import CustomerPayment, PartyRefundAllocation, SupplierPayment, SupplierPaymentAllocation
from sales.services import allocate_supplier_payment, post_supplier_payment
from tenants.services import create_company

pytestmark = pytest.mark.django_db

D = Decimal

_PAYMENT_FIELDS = (
    "amount_paid",
    "remaining_balance",
    "payment_status",
    "payment_status_display",
)


def _both(client, headers, pk):
    """يجلب صفّ القائمة وتفصيل الفاتورة/المرتجع ويؤكّد تساوي حقول الدفع الأربعة."""
    detail_res = client.get(f"/api/logistics/purchase-invoices/{pk}/", **headers)
    assert detail_res.status_code == 200, detail_res.content
    detail = detail_res.json()

    list_res = client.get("/api/logistics/purchase-invoices/", **headers)
    assert list_res.status_code == 200, list_res.content
    results = list_res.json()["results"]
    matches = [row for row in results if row["id"] == pk]
    assert len(matches) == 1, f"id={pk} not found in list results: {[r['id'] for r in results]}"
    list_row = matches[0]

    for field in _PAYMENT_FIELDS:
        assert list_row[field] == detail[field], (
            f"Mismatch on {field}: list={list_row[field]!r} vs detail={detail[field]!r}"
        )
    return list_row, detail


def _setup_refunded_case_3(env, *, number):
    tenant, supplier, _product, cash, _orig, ret = _setup_case_3(env, number=number)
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
    post_res = client.post(f"/api/sales/payments/{refund_id}/post/", {}, format="json", **headers)
    assert post_res.status_code == 200, post_res.content
    ret.refresh_from_db()
    return tenant, client, headers, ret


def test_01_unsettled_return_shows_open_balance_and_label(env):
    """الحالة 1: فاتورة 464 مدفوعة ومرتجع 232 بلا تخصيص ⇒ غير مسوّى بمتبقٍ 232.00."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M5B-01")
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
    list_row, detail = _both(client, headers, ret.pk)
    assert list_row["amount_paid"] == "0.00"
    assert list_row["remaining_balance"] == "232.00"
    assert list_row["payment_status"] == "unpaid"
    assert list_row["payment_status_display"] == "غير مسوّى"
    assert detail["payable_total"] == "232.00"


def test_02_partially_settled_return(env):
    """الحالة 3: تخصيص تلقائي 164 ومفتوح 68 ⇒ مسوّى جزئياً بمدفوع 164.00 ومتبقٍ 68.00."""
    tenant, _supplier, _product, _cash, _orig, ret = _setup_case_3(env, number="PINV-M5B-02")
    client, headers = _api_client(tenant)
    list_row, _detail = _both(client, headers, ret.pk)
    assert list_row["amount_paid"] == "164.00"
    assert list_row["remaining_balance"] == "68.00"
    assert list_row["payment_status"] == "partially_paid"
    assert list_row["payment_status_display"] == "مسوّى جزئياً"


def test_03_refunded_return_is_settled(env):
    """الحالة 3 ثم استرداد نقدي 68 مرحّل ⇒ مسوّى بمدفوع 232.00 ومتبقٍ 0.00."""
    _tenant, client, headers, ret = _setup_refunded_case_3(env, number="PINV-M5B-03")
    list_row, _detail = _both(client, headers, ret.pk)
    assert list_row["amount_paid"] == "232.00"
    assert list_row["remaining_balance"] == "0.00"
    assert list_row["payment_status"] == "paid"
    assert list_row["payment_status_display"] == "مسوّى"


def test_04_fully_allocated_return_is_settled(env):
    """فاتورة غير مدفوعة 464 ومرتجع 232 مخصَّص تلقائياً كاملاً ⇒ مسوّى بمتبقٍ 0.00."""
    tenant, supplier, product, _ap, _inv, _cash = env
    _orig, _item, ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M5B-04", post_return=True,
    )
    client, headers = _api_client(tenant)
    list_row, _detail = _both(client, headers, ret.pk)
    assert list_row["amount_paid"] == "232.00"
    assert list_row["remaining_balance"] == "0.00"
    assert list_row["payment_status"] == "paid"
    assert list_row["payment_status_display"] == "مسوّى"


def test_05_list_filter_by_payment_status_includes_settled_return(env):
    """المرتجع المسوّى يظهر تحت ?payment_status=paid ولا يظهر تحت ?payment_status=unpaid."""
    _tenant, client, headers, ret = _setup_refunded_case_3(env, number="PINV-M5B-05")

    paid_res = client.get("/api/logistics/purchase-invoices/?payment_status=paid", **headers)
    assert paid_res.status_code == 200, paid_res.content
    paid_ids = {row["id"] for row in paid_res.json()["results"]}
    assert ret.pk in paid_ids

    unpaid_res = client.get("/api/logistics/purchase-invoices/?payment_status=unpaid", **headers)
    assert unpaid_res.status_code == 200, unpaid_res.content
    unpaid_ids = {row["id"] for row in unpaid_res.json()["results"]}
    assert ret.pk not in unpaid_ids


def test_06_legacy_and_draft_returns_unchanged(env):
    """حارس: مرتجع legacy_combined المرحّل ومرتجع الفاتورة المسوّدة يبقيان على الملخّص القديم."""
    tenant, supplier, product, _ap, _inv, _cash = env

    orig = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M5B-06-LEG",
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
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-16",
        invoice_number="PRET-M5B-LEG",
        lines=[{"product": product.id, "quantity": D("1"), "unit_price": D("100")}],
    )
    post_purchase_return(legacy_ret, user=tenant._owner)
    legacy_ret.refresh_from_db()

    _orig_d, _item_d, draft_ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M5B-06-DRF", post_return=False,
    )

    client, headers = _api_client(tenant)
    for ret_obj in (legacy_ret, draft_ret):
        expected_payable = (
            D(str(ret_obj.grand_total or 0)) + purchase_invoice_fees_total(ret_obj)
        ).quantize(D("0.01"))
        expected_doc = document_payment_summary(
            expected_payable, purchase_invoice_recorded_paid(ret_obj),
        )
        summary = purchase_invoice_payment_summary(ret_obj)
        assert summary["amount_paid"] == expected_doc["amount_paid"]
        assert summary["remaining_balance"] == expected_doc["remaining_balance"]
        assert summary["payment_status"] == expected_doc["payment_status"]
        assert summary["payment_status_display"] == expected_doc["payment_status_display"]
        assert summary["payment_status_display"] == "غير مدفوعة"

        list_row, _detail = _both(client, headers, ret_obj.pk)
        assert list_row["payment_status_display"] == "غير مدفوعة"


def test_07_original_invoice_summary_unchanged(env):
    """حارس: في الحالة 3 ملخّص الفاتورة الأصلية (464) يبقى مدفوعاً بالكامل في القائمة والتفصيل."""
    tenant, _supplier, _product, _cash, orig, _ret = _setup_case_3(env, number="PINV-M5B-07")
    client, headers = _api_client(tenant)
    list_row, _detail = _both(client, headers, orig.pk)
    assert list_row["amount_paid"] == "464.00"
    assert list_row["remaining_balance"] == "0.00"
    assert list_row["payment_status"] == "paid"
    assert list_row["payment_status_display"] == "مدفوعة بالكامل"


def _post_draft_refund_api(env, *, number, amount):
    """حالة 1 (أصلية مدفوعة 464 ومرتجع 232 بلا تخصيص) + سند استرداد **مسودة** عبر الـAPI."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(tenant, supplier, product, number=number)
    pay_purchase_invoice(
        orig, cash=D("464.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    client, headers = _api_client(tenant)
    create_res = _post_refund_api(
        client,
        headers,
        partner_id=supplier.pk,
        amount=amount,
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[{"source": "purchase_return", "id": ret.pk, "amount": amount}],
        auto_post=False,
    )
    assert create_res.status_code == 201, create_res.content
    assert create_res.json()["is_posted"] is False
    return tenant, client, headers, ret


def test_08_supplier_payment_cannot_be_allocated_to_a_return(env):
    """سند دفع المورد لا يُخصَّص على مرتجع: بعد M5b صار متبقّيه = رصيده المفتوح
    ولا يطرح التخصيصَ، فكان يتكرّر بلا سقف. الرفض في الخدمة وفي الـAPI، ولا صفّ يُنشأ."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M5B-08",
    )
    pay_purchase_invoice(
        orig, cash=D("464.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    assert purchase_return_settlement(ret)["open_balance"] == D("232.00")

    payment = SupplierPayment.objects.create(
        tenant=tenant,
        partner=supplier,
        payment_date="2026-06-19",
        amount=D("100.00"),
        currency=tenant._cur,
        exchange_rate=D("1"),
        cash_or_bank_account=cash,
    )
    post_supplier_payment(payment, user=tenant._owner)

    with pytest.raises(ValidationError) as exc:
        allocate_supplier_payment(
            payment, [{"invoice": ret.pk, "amount": "100.00"}], user=tenant._owner,
        )
    assert exc.value.messages[0] == (
        f"فاتورة الشراء #{ret.invoice_number} مرتجع؛ لا يُخصَّص عليها سند دفع. "
        "سوِّ المرتجع بتطبيقه على فاتورته الأصلية أو باستردادٍ نقدي."
    )
    assert not SupplierPaymentAllocation.objects.filter(invoice=ret).exists()

    client, headers = _api_client(tenant)
    res = client.post(
        f"/api/logistics/supplier-payments/{payment.pk}/allocate/",
        {"allocations": [{"invoice": ret.pk, "amount": "100.00"}]},
        format="json",
        **headers,
    )
    assert res.status_code == 400, res.content
    assert "مرتجع" in res.json()["error"]
    assert not SupplierPaymentAllocation.objects.filter(invoice=ret).exists()
    assert purchase_return_settlement(ret)["open_balance"] == D("232.00")


def test_09_draft_cash_refund_does_not_settle_return(env):
    """استرداد نقدي **مسودة** على مرتجع مرحّل لا يُحتسب: غير مسوّى ومدفوع 0 في القائمة والتفصيل."""
    _tenant, client, headers, ret = _post_draft_refund_api(env, number="PINV-M5B-09", amount="232")
    list_row, detail = _both(client, headers, ret.pk)
    for row in (list_row, detail):
        assert row["amount_paid"] == "0.00"
        assert row["remaining_balance"] == "232.00"
        assert row["payment_status"] == "unpaid"
        assert row["payment_status_display"] == "غير مسوّى"


def test_10_mixed_applied_and_posted_refund_is_partially_settled(env):
    """الحالة 3 (مطبَّق 164 من 232) + استرداد نقدي مرحّل 30 ⇒ مسوّى جزئياً: مدفوع 194.00 ومتبقٍ 38.00."""
    tenant, supplier, _product, cash, _orig, ret = _setup_case_3(env, number="PINV-M5B-10")
    client, headers = _api_client(tenant)
    create_res = _post_refund_api(
        client,
        headers,
        partner_id=supplier.pk,
        amount="30",
        currency_id=tenant._cur.pk,
        cash_account_id=cash.pk,
        sources=[{"source": "purchase_return", "id": ret.pk, "amount": "30"}],
        auto_post=False,
    )
    assert create_res.status_code == 201, create_res.content
    post_res = client.post(
        f"/api/sales/payments/{create_res.json()['id']}/post/", {}, format="json", **headers,
    )
    assert post_res.status_code == 200, post_res.content

    list_row, detail = _both(client, headers, ret.pk)
    for row in (list_row, detail):
        assert row["amount_paid"] == "194.00"
        assert row["remaining_balance"] == "38.00"
        assert row["payment_status"] == "partially_paid"
        assert row["payment_status_display"] == "مسوّى جزئياً"


def _other_tenant_with_posted_refund(env_tenant):
    """شركة أخرى بسند استرداد **مرحّل** خاصّ بها، لبناء صفوف غريبة على مرتجع الشركة الأولى."""
    other_owner = env_tenant._owner.__class__.objects.create_user(username="m5b_other", password="x")
    other_tenant = create_company("شركة أخرى M5b", other_owner)
    create_fiscal_year(other_tenant, 2026)
    other_ap = Account.objects.filter(tenant=other_tenant, code="2101").first()
    other_cash = Account.objects.create(
        tenant=other_tenant, code="1110-M5B", name="صندوق آخر",
        account_type="Asset", is_active=True,
    )
    other_supplier = Partner.objects.create(
        tenant=other_tenant, name="مورد آخر", partner_type="Supplier", linked_account=other_ap,
    )
    refund = CustomerPayment.objects.create(
        tenant=other_tenant,
        partner=other_supplier,
        kind=CustomerPayment.KIND_RECEIPT,
        payment_date="2026-06-21",
        amount=D("50.00"),
        currency=env_tenant._cur,
        exchange_rate=D("1"),
        cash_or_bank_account=other_cash,
        is_posted=True,
    )
    return other_tenant, refund


def test_11_other_tenant_rows_do_not_enter_return_summary(env):
    """عزل الشركة: تطبيقٌ واسترداد مرحّل مسجَّلان باسم شركة أخرى على مرتجع هذه الشركة
    لا يدخلان ملخّصه — يبقى غير مسوّى بمدفوع 0 في القائمة والتفصيل."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M5B-11",
    )
    pay_purchase_invoice(
        orig, cash=D("464.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()

    other_tenant, foreign_refund = _other_tenant_with_posted_refund(tenant)
    PurchaseReturnAllocation.objects.create(
        tenant=other_tenant,
        purchase_return=ret,
        invoice=orig,
        amount=D("100.00"),
        amount_base=D("100.00"),
    )
    # (أ) صفّ تخصيص باسم شركة أخرى، وسندُه لها أيضاً
    PartyRefundAllocation.objects.create(
        tenant=other_tenant,
        refund=foreign_refund,
        source_purchase_return=ret,
        amount=D("50.00"),
        amount_base=D("50.00"),
    )
    # (ب) صفّ تخصيص باسم شركة المرتجع، لكنّ سندَه مرحّلٌ في شركة أخرى
    PartyRefundAllocation.objects.create(
        tenant=tenant,
        refund=foreign_refund,
        source_purchase_return=ret,
        amount=D("20.00"),
        amount_base=D("20.00"),
    )

    assert purchase_return_settlement(ret)["allocated"] == D("0.00")
    assert purchase_return_settlement(ret)["refunded"] == D("0.00")
    client, headers = _api_client(tenant)
    list_row, detail = _both(client, headers, ret.pk)
    for row in (list_row, detail):
        assert row["amount_paid"] == "0.00"
        assert row["remaining_balance"] == "232.00"
        assert row["payment_status"] == "unpaid"
        assert row["payment_status_display"] == "غير مسوّى"


def _attach_settlement_inputs(tenant, supplier, cash, ret, orig):
    """مدخلاتُ تسويةٍ غير صفرية على المرتجع: تطبيق 100 على أصليته واسترداد مرحّل 50."""
    PurchaseReturnAllocation.objects.create(
        tenant=tenant, purchase_return=ret, invoice=orig,
        amount=D("100.00"), amount_base=D("100.00"),
    )
    refund = CustomerPayment.objects.create(
        tenant=tenant,
        partner=supplier,
        kind=CustomerPayment.KIND_RECEIPT,
        payment_date="2026-06-21",
        amount=D("50.00"),
        currency=tenant._cur,
        exchange_rate=D("1"),
        cash_or_bank_account=cash,
        is_posted=True,
    )
    PartyRefundAllocation.objects.create(
        tenant=tenant, refund=refund, source_purchase_return=ret,
        amount=D("50.00"), amount_base=D("50.00"),
    )


def test_12_sql_guard_ignores_draft_and_legacy_returns_with_settlement_inputs(env):
    """الحارس `invoice_return_doc` في SQL: مرتجعٌ مسوّدة أو legacy_combined مرحّل له تطبيقٌ
    واسترداد مرحّل لا يُقرأ «مسوّى»، فتبقى القائمة مطابقةً للتفصيل وللسلوك القديم (غير مدفوعة، 0)."""
    tenant, supplier, product, _ap, _inv, cash = env

    draft_orig, _item, draft_ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M5B-12-DRF", post_return=False,
    )
    _attach_settlement_inputs(tenant, supplier, cash, draft_ret, draft_orig)

    leg_orig = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M5B-12-LEG",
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
        invoice_number="PRET-M5B-12-LEG",
        lines=[{"product": product.id, "quantity": D("1"), "unit_price": D("100")}],
    )
    post_purchase_return(legacy_ret, user=tenant._owner)
    legacy_ret.refresh_from_db()
    assert legacy_ret.is_posted is True
    _attach_settlement_inputs(tenant, supplier, cash, legacy_ret, leg_orig)

    client, headers = _api_client(tenant)
    for ret_obj in (draft_ret, legacy_ret):
        ret_obj = PurchaseInvoice.objects.get(pk=ret_obj.pk)
        assert purchase_return_settlement(ret_obj) is None
        list_row, detail = _both(client, headers, ret_obj.pk)
        for row in (list_row, detail):
            assert row["amount_paid"] == "0.00"
            assert row["payment_status"] == "unpaid"
            assert row["payment_status_display"] == "غير مدفوعة"
        assert list_row["remaining_balance"] == detail["remaining_balance"]
        assert detail["remaining_balance"] == str(D(str(ret_obj.grand_total)).quantize(D("0.01")))
