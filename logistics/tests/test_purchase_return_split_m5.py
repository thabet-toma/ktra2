"""اختبارات تضمين الرصيد المفتوح لمرتجع الفاتورة في أعمار الذمم الدائنة (تذكرة PRET-M5a-PAYABLES-AGING-RETURNS)."""
from decimal import Decimal

import pytest
from django.db.models import Sum

from accounting.models import JournalLine
from core.reports import run_report
from logistics.services import (
    pay_purchase_invoice,
    post_purchase_return,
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
    _setup_std_invoice_and_return,
)
from logistics.tests.test_purchase_return_split_m4c import (
    _post_refund_api,
    _setup_case_3,
)

pytestmark = pytest.mark.django_db

D = Decimal


def _ledger_balance(tenant, partner) -> Decimal:
    """رصيد الدفتر بالأساس على حساب الطرف: دائن − مدين (موجب = دائن لنا، سالب = مدين لنا)."""
    agg = JournalLine.objects.filter(
        tenant=tenant, journal__is_posted=True, partner=partner,
    ).aggregate(c=Sum("base_credit"), d=Sum("base_debit"))
    return (D(str(agg["c"] or 0)) - D(str(agg["d"] or 0))).quantize(D("0.01"))


def _aging_totals_by_partner(tenant) -> dict[int, Decimal]:
    report = run_report("payables-aging", tenant.TenantID, {"as_of": "2026-12-31"})
    return {row["partner_id"]: D(str(row["total"])).quantize(D("0.01")) for row in report["rows"]}


def test_01_case_1_open_return_appears_negative_and_matches_ledger(env):
    """الحالة 1: دفع 464 ثم ترحيل مرتجع 232 ⇒ إجمالي المورد −232.00 ويطابق رصيد الدفتر."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M5-C1")
    pay_purchase_invoice(
        orig,
        cash=D("464.00"),
        cash_account_id=cash.id,
        payment_date="2026-06-02",
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)

    totals = _aging_totals_by_partner(tenant)
    assert supplier.id in totals
    assert totals[supplier.id] == D("-232.00")
    assert totals[supplier.id] == _ledger_balance(tenant, supplier)


def test_02_fully_allocated_return_adds_no_row(env):
    """الحالة 2: فاتورة غير مدفوعة 464 ومرتجع 232 (تخصيص تلقائي كامل) ⇒ 232.00 بلا طرح مزدوج."""
    tenant, supplier, product, _ap, _inv, _cash = env
    _orig, _item, ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M5-C2", post_return=True,
    )
    assert purchase_return_settlement(ret)["open_balance"] == D("0.00")

    totals = _aging_totals_by_partner(tenant)
    assert totals.get(supplier.id) == D("232.00")
    assert totals[supplier.id] == _ledger_balance(tenant, supplier)


def test_03_partially_settled_return_shows_only_open_part(env):
    """الحالة 3: 464 مدفوع 300 ومرتجع 232 (تلقائي 164، مفتوح 68) ⇒ −68.00 ويطابق الدفتر."""
    tenant, supplier, _product, _cash, _orig, ret = _setup_case_3(env, number="PINV-M5-C3")
    assert purchase_return_settlement(ret)["open_balance"] == D("68.00")

    totals = _aging_totals_by_partner(tenant)
    assert totals.get(supplier.id) == D("-68.00")
    assert totals[supplier.id] == _ledger_balance(tenant, supplier)


def test_04_refunded_return_drops_out(env):
    """الحالة 3 ثم استرداد نقدي 68 مرحّل ⇒ لا رصيد للمورد (لا صفّ أو 0) ويطابق الدفتر."""
    tenant, supplier, _product, cash, _orig, ret = _setup_case_3(env, number="PINV-M5-C4")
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
    assert purchase_return_settlement(ret)["open_balance"] == D("0.00")

    totals = _aging_totals_by_partner(tenant)
    assert totals.get(supplier.id, D("0.00")) == D("0.00")
    assert totals.get(supplier.id, D("0.00")) == _ledger_balance(tenant, supplier)


def test_05_legacy_and_draft_returns_excluded(env):
    """مرتجع legacy_combined مرحّل ومرتجع فاتورة مسوّدة يُستبعدان من unapplied_purchase_return_credits."""
    from logistics.services import unapplied_purchase_return_credits

    tenant, supplier, product, _ap, _inv, _cash = env

    orig = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M5-LEG",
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
        invoice_number="PRET-M5-LEG",
        lines=[{"product": product.id, "quantity": D("1"), "unit_price": D("100")}],
    )
    post_purchase_return(legacy_ret, user=tenant._owner)
    legacy_ret.refresh_from_db()
    assert legacy_ret.is_posted is True

    _orig_d, _item_d, draft_ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M5-DRAFT", post_return=False,
    )
    assert draft_ret.is_posted is False

    credits = unapplied_purchase_return_credits(tenant.TenantID)
    returned_ids = {ret.pk for ret, _open in credits}
    assert legacy_ret.pk not in returned_ids
    assert draft_ret.pk not in returned_ids
    assert credits == []


def test_06_tenant_isolation(env):
    """مرتجع مفتوح في شركة أخرى لا يظهر في unapplied_purchase_return_credits ولا في تقرير الشركة الأولى."""
    from logistics.services import unapplied_purchase_return_credits

    tenant1, _sup1, _prod1, _ap1, _inv1, _cash1 = env
    tenant2, sup2, prod2, _ap2, _inv2, cash2 = _setup_tenant("m5ret2", "شركة M5 ثانية", tenant1._cur)

    orig2, _item2, ret2 = _setup_std_invoice_and_return(tenant2, sup2, prod2, number="PINV-M5-T2")
    pay_purchase_invoice(
        orig2,
        cash=D("464.00"),
        cash_account_id=cash2.id,
        payment_date="2026-06-02",
        user=tenant2._owner,
    )
    post_purchase_return(ret2, user=tenant2._owner)

    t1_credit_ids = {r.pk for r, _ in unapplied_purchase_return_credits(tenant1.TenantID)}
    assert ret2.pk not in t1_credit_ids

    t1_totals = _aging_totals_by_partner(tenant1)
    assert sup2.id not in t1_totals

    t2_credit_ids = {r.pk for r, _ in unapplied_purchase_return_credits(tenant2.TenantID)}
    assert ret2.pk in t2_credit_ids
    assert _aging_totals_by_partner(tenant2).get(sup2.id) == D("-232.00")
