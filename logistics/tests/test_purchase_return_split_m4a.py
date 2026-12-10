"""اختبارات التخصيص التلقائي لمرتجع الفاتورة وحالة التسوية (تذكرة PRET-M4a-AUTO-ALLOCATION)."""
from decimal import Decimal
import re

import pytest
from django.core.exceptions import ValidationError
from rest_framework.test import APIClient

from accounting.models import Account, FiscalPeriod, JournalHeader
from accounting.services import create_fiscal_year
from inventory.models import Warehouse
from logistics.domain.import_settlement import import_invoice_payment_breakdown
from logistics.models import PurchaseInvoice, PurchaseInvoiceItem, PurchaseReturnAllocation
from logistics import services as lsvc
from logistics.services import (
    annotate_purchase_invoice_payment_summary,
    create_purchase_return,
    import_deal_payments_ap_debit,
    pay_purchase_invoice,
    post_purchase_return,
    purchase_invoice_payment_summary,
    purchase_invoice_recorded_paid,
    unpost_purchase_return,
)
from logistics.tests.test_accrual_adjust import _AccrualAdjustBase
from logistics.tests.test_goods_returns import _receive
from logistics.tests.test_purchase_return_split_m1 import (
    _create_legacy_return,
    _post_local_invoice_via_api,
    env,  # noqa: F401 — fixture reused from M1
)
from logistics.tests.test_purchase_return_split_m3d2b import _TwoItemInternationalMixin
from partners.models import Partner
from sales.models import CustomerPayment, PartyRefundAllocation, SupplierPayment, SupplierPaymentAllocation
from sales.services import allocate_supplier_payment, post_supplier_payment
from tenants.models import Currency
from tenants.services import create_company

pytestmark = pytest.mark.django_db

D = Decimal


def _api_client(tenant):
    client = APIClient()
    client.force_authenticate(user=tenant._owner)
    return client, {"HTTP_X_TENANT_ID": str(tenant.TenantID)}


def _grn_env(tenant, supplier, product):
    return {
        "tenant": tenant,
        "supplier": supplier,
        "product": product,
        "wh": Warehouse.objects.get(tenant=tenant, is_default=True),
        "user": tenant._owner,
    }


def _setup_std_invoice_and_return(tenant, supplier, product, *, number="PINV-M4A-1", post_return=False):
    """فاتورة 4 قطع × 100 + ضريبة 16% = 464، استُلم 2، ومرتجع فاتورة لقطعتين = 232."""
    orig = _post_local_invoice_via_api(
        tenant,
        supplier,
        number=number,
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
    _receive(_grn_env(tenant, supplier, product), orig, orig_item, "2")
    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 2}],
        user=tenant._owner,
    )
    if post_return:
        post_purchase_return(ret, user=tenant._owner)
        ret.refresh_from_db()
        orig.refresh_from_db()
    return orig, orig_item, ret


def _assert_twin_parity(invoices):
    """القرار 2: تطابق التوأم SQL مع ملخّص البايثون حرفاً."""
    ids = [inv.pk for inv in invoices]
    annotated = {
        row.pk: row
        for row in annotate_purchase_invoice_payment_summary(PurchaseInvoice.objects.filter(pk__in=ids))
    }
    for inv in invoices:
        fresh = PurchaseInvoice.objects.get(pk=inv.pk)
        py_summary = purchase_invoice_payment_summary(fresh)
        py_recorded = (
            purchase_invoice_recorded_paid(fresh) + import_deal_payments_ap_debit(fresh)
        ).quantize(D("0.01"))
        sql_row = annotated[inv.pk]
        assert D(sql_row.list_recorded_paid).quantize(D("0.01")) == py_recorded
        assert D(sql_row.list_amount_paid).quantize(D("0.01")) == py_summary["amount_paid"]
        assert D(sql_row.list_remaining_balance).quantize(D("0.01")) == py_summary["remaining_balance"]
        assert sql_row.list_payment_status == py_summary["payment_status"]


def test_01_case_1_paid_invoice_no_allocation_due_from_supplier(env):
    """الحالة 1: مدفوعة 464 بسند مرحّل ← لا تخصيص؛ متبقّي 0؛ مستحق من المورد 232؛ المرتجع غير مسوّى."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M4A-C1")
    pay_purchase_invoice(
        orig, cash=D("464.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )

    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    orig = PurchaseInvoice.objects.get(pk=orig.pk)

    assert PurchaseReturnAllocation.objects.filter(purchase_return=ret).count() == 0

    summary = purchase_invoice_payment_summary(orig)
    assert summary["amount_paid"] == D("464.00")
    assert summary["remaining_balance"] == D("0.00")
    assert summary["payment_status"] == "paid"

    assert lsvc.purchase_invoice_due_from_supplier(orig) == D("232.00")

    settlement = lsvc.purchase_return_settlement(ret)
    assert settlement == {
        "total": D("232.00"),
        "allocated": D("0.00"),
        "refunded": D("0.00"),
        "open_balance": D("232.00"),
        "status": "unsettled",
    }

    client, headers = _api_client(tenant)
    orig_res = client.get(f"/api/logistics/purchase-invoices/{orig.pk}/", **headers)
    assert orig_res.status_code == 200
    assert orig_res.json()["due_from_supplier"] == "232.00"
    assert orig_res.json()["returns_allocated"] == "0.00"
    assert orig_res.json()["return_settlement"] is None

    ret_res = client.get(f"/api/logistics/purchase-invoices/{ret.pk}/", **headers)
    assert ret_res.status_code == 200
    assert ret_res.json()["return_settlement"] == {
        "total": "232.00",
        "allocated": "0.00",
        "refunded": "0.00",
        "open_balance": "232.00",
        "status": "unsettled",
    }


def test_02_case_2_unpaid_invoice_full_auto_allocation(env):
    """الحالة 2: غير مدفوعة ← تخصيص تلقائي 232؛ المتبقّي 232؛ المرتجع مسوّى؛ مستحق من المورد 0."""
    tenant, supplier, product, _ap, _inv, _cash = env
    orig, _item, ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M4A-C2", post_return=True,
    )

    allocs = list(PurchaseReturnAllocation.objects.filter(purchase_return=ret))
    assert len(allocs) == 1
    assert allocs[0].tenant_id == tenant.TenantID
    assert allocs[0].invoice_id == orig.pk
    assert allocs[0].amount == D("232.00")
    assert allocs[0].amount_base == D("232.00")

    summary = purchase_invoice_payment_summary(orig)
    assert summary["amount_paid"] == D("232.00")
    assert summary["remaining_balance"] == D("232.00")
    assert summary["payment_status"] == "partially_paid"

    assert lsvc.purchase_invoice_due_from_supplier(orig) == D("0.00")
    assert lsvc.purchase_return_settlement(ret) == {
        "total": D("232.00"),
        "allocated": D("232.00"),
        "refunded": D("0.00"),
        "open_balance": D("0.00"),
        "status": "settled",
    }

    client, headers = _api_client(tenant)
    orig_res = client.get(f"/api/logistics/purchase-invoices/{orig.pk}/", **headers)
    assert orig_res.status_code == 200
    assert orig_res.json()["returns_allocated"] == "232.00"
    assert orig_res.json()["due_from_supplier"] == "0.00"


def test_03_case_3_partially_paid_invoice_partial_auto_allocation(env):
    """الحالة 3: مدفوع 300 ← تخصيص 164؛ المتبقّي 0؛ المرتجع مسوّى جزئياً برصيد مفتوح 68؛ مستحق 68."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M4A-C3")
    pay_purchase_invoice(
        orig, cash=D("300.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )

    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    orig = PurchaseInvoice.objects.get(pk=orig.pk)

    alloc = PurchaseReturnAllocation.objects.get(purchase_return=ret)
    assert alloc.amount == D("164.00")
    assert alloc.amount_base == D("164.00")

    summary = purchase_invoice_payment_summary(orig)
    assert summary["amount_paid"] == D("464.00")
    assert summary["remaining_balance"] == D("0.00")
    assert summary["payment_status"] == "paid"

    assert lsvc.purchase_return_settlement(ret) == {
        "total": D("232.00"),
        "allocated": D("164.00"),
        "refunded": D("0.00"),
        "open_balance": D("68.00"),
        "status": "partially_settled",
    }
    assert lsvc.purchase_invoice_due_from_supplier(orig) == D("68.00")


def test_04_foreign_currency_local_allocation_amount_base_and_fx_guard(env):
    """عملة أجنبية محلية (3.7): مسار الإنشاء/الترحيل ما زال محجوباً بحارس M3b، ومساعد التخصيص يحسب amount_base × 3.7."""
    tenant, supplier, product, _ap, _inv, _cash = env
    usd, _ = Currency.objects.get_or_create(Code="USD", defaults={"Name": "دولار", "Symbol": "$"})
    orig = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PINV-M4A-FX",
        invoice_date="2026-06-01",
        partner=supplier,
        currency=usd,
        exchange_rate=D("3.7"),
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        subtotal=D("400.00"),
        tax_amount=D("64.00"),
        grand_total=D("464.00"),
        is_posted=True,
        status="completed",
    )
    orig_item = PurchaseInvoiceItem.objects.create(
        invoice=orig,
        product=product,
        name=product.name_ar,
        quantity=D("4"),
        unit_price=D("100"),
        total_price=D("400"),
        is_taxable=True,
        vat_percent=D("16"),
    )
    # التحقّق من الواقع القائم في M3b: ترحيل مرتجع فاتورة لعملة أجنبية محلية ما زال يرفضه الحارس
    with pytest.raises(ValidationError, match="بعملة أجنبية غير مدعوم بعد"):
        create_purchase_return(
            tenant,
            original_invoice=orig,
            partner=supplier,
            return_date="2026-06-15",
            lines=[{"return_of_item": orig_item.id, "quantity": 2}],
            user=tenant._owner,
        )

    # ومع ذلك، دالّة التخصيص التلقائي تحسب amount بعملة الأصلية وamount_base = amount × 3.7
    ret = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PRET-M4A-FX",
        invoice_date="2026-06-15",
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        partner=supplier,
        currency=usd,
        exchange_rate=D("3.7"),
        is_return=True,
        original_invoice=orig,
        return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
        subtotal=D("200.00"),
        tax_amount=D("32.00"),
        grand_total=D("232.00"),
        is_posted=True,
        status="completed",
    )
    alloc = lsvc._auto_allocate_invoice_return(ret, orig)
    assert alloc is not None
    assert alloc.amount == D("232.00")
    assert alloc.amount_base == D("858.40")
    _assert_twin_parity([orig])


def test_05_free_return_and_legacy_combined_no_auto_allocation(env):
    """الحرّ والحالة 21 (`legacy_combined`): بلا تخصيص تلقائي، وحالة التسوية None للقديم وunsettled للحرّ."""
    from inventory.services import record_stock_movement

    tenant, supplier, product, _ap, _inv, _cash = env
    wh = Warehouse.objects.get(tenant=tenant, is_default=True)
    record_stock_movement(
        product=product,
        movement_type="IN",
        quantity=D("5"),
        unit_cost=D("50"),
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
        lines=[{"product": product.id, "quantity": 1, "unit_price": 50, "warehouse": wh.id}],
        user=tenant._owner,
    )
    post_purchase_return(free_ret, user=tenant._owner)
    free_ret.refresh_from_db()
    assert free_ret.return_mode == PurchaseInvoice.RETURN_MODE_INVOICE
    assert PurchaseReturnAllocation.objects.filter(purchase_return=free_ret).count() == 0
    assert lsvc.purchase_return_settlement(free_ret) == {
        "total": D("50.00"),
        "allocated": D("0.00"),
        "refunded": D("0.00"),
        "open_balance": D("50.00"),
        "status": "unsettled",
    }

    # الحالة 21: legacy_combined مرحّل بلا تخصيص وبلا settlement
    orig = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M4A-LEG",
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
        invoice_number="PRET-M4A-LEG",
        lines=[{"product": product.id, "quantity": D("1"), "unit_price": D("100")}],
    )
    post_purchase_return(legacy_ret, user=tenant._owner)
    legacy_ret.refresh_from_db()
    assert legacy_ret.is_posted is True
    assert legacy_ret.return_mode == PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED
    assert PurchaseReturnAllocation.objects.filter(purchase_return=legacy_ret).count() == 0
    assert lsvc.purchase_return_settlement(legacy_ret) is None
    assert lsvc.purchase_invoice_due_from_supplier(orig) == D("0.00")


def test_06_case_19_unpost_deletes_auto_allocation_and_restores_remaining(env):
    """الحالة 19: إلغاء ترحيل مرتجع الحالة 2 يحذف التخصيص ويعيد متبقّي الأصلية إلى 464."""
    tenant, supplier, product, _ap, _inv, _cash = env
    orig, _item, ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M4A-C19", post_return=True,
    )
    assert PurchaseReturnAllocation.objects.filter(purchase_return=ret, invoice=orig).exists()
    assert purchase_invoice_payment_summary(orig)["remaining_balance"] == D("232.00")

    unpost_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    orig = PurchaseInvoice.objects.get(pk=orig.pk)

    assert not ret.is_posted
    assert PurchaseReturnAllocation.objects.filter(purchase_return=ret).count() == 0
    assert lsvc.purchase_return_settlement(ret) is None
    summary = purchase_invoice_payment_summary(orig)
    assert summary["amount_paid"] == D("0.00")
    assert summary["remaining_balance"] == D("464.00")
    assert summary["payment_status"] == "unpaid"
    _assert_twin_parity([orig])


def test_07_case_17_posted_and_draft_refunds_block_unpost(env):
    """الحالة 17: سند استرداد (مسوّدة أو مرحّل) يمنع إلغاء الترحيل باسم رقمه بترتيب id ويبقي المرتجع والتخصيص."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M4A-C17", post_return=True,
    )
    refund_draft = CustomerPayment.objects.create(
        tenant=tenant,
        partner=supplier,
        kind=CustomerPayment.KIND_RECEIPT,
        payment_date="2026-06-20",
        amount=D("50.00"),
        currency=tenant._cur,
        exchange_rate=D("1"),
        cash_or_bank_account=cash,
        is_posted=False,
    )
    PartyRefundAllocation.objects.create(
        tenant=tenant,
        refund=refund_draft,
        source_purchase_return=ret,
        amount=D("50.00"),
        amount_base=D("50.00"),
    )
    # غير مرحّل لا يُحتسب في settlement، لكنه يمنع إلغاء ترحيل المرتجع (الحالة 17: PRET-M4c)
    assert lsvc.purchase_return_settlement(ret)["refunded"] == D("0.00")

    refund_posted = CustomerPayment.objects.create(
        tenant=tenant,
        partner=supplier,
        kind=CustomerPayment.KIND_RECEIPT,
        payment_date="2026-06-21",
        amount=D("40.00"),
        currency=tenant._cur,
        exchange_rate=D("1"),
        cash_or_bank_account=cash,
        is_posted=True,
    )
    PartyRefundAllocation.objects.create(
        tenant=tenant,
        refund=refund_posted,
        source_purchase_return=ret,
        amount=D("40.00"),
        amount_base=D("40.00"),
    )

    refund_posted_2 = CustomerPayment.objects.create(
        tenant=tenant,
        partner=supplier,
        kind=CustomerPayment.KIND_RECEIPT,
        payment_date="2026-06-22",
        amount=D("20.00"),
        currency=tenant._cur,
        exchange_rate=D("1"),
        cash_or_bank_account=cash,
        is_posted=True,
    )
    PartyRefundAllocation.objects.create(
        tenant=tenant,
        refund=refund_posted_2,
        source_purchase_return=ret,
        amount=D("20.00"),
        amount_base=D("20.00"),
    )

    expected_ids = "، ".join(f"#{rid}" for rid in sorted([refund_draft.id, refund_posted.id, refund_posted_2.id]))

    with pytest.raises(ValidationError) as exc:
        unpost_purchase_return(ret, user=tenant._owner)
    msg = exc.value.messages[0]
    assert "احذف الاسترداد" in msg
    assert expected_ids in msg
    assert re.search(rf"#{refund_draft.id}(?!\d)", msg)
    assert re.search(rf"#{refund_posted.id}(?!\d)", msg)
    assert re.search(rf"#{refund_posted_2.id}(?!\d)", msg)

    client, headers = _api_client(tenant)
    api_res = client.post(f"/api/logistics/purchase-invoices/{ret.pk}/unpost/", {}, format="json", **headers)
    assert api_res.status_code == 400
    api_err = api_res.json()["error"]
    assert expected_ids in api_err
    assert re.search(rf"#{refund_draft.id}(?!\d)", api_err)
    assert re.search(rf"#{refund_posted.id}(?!\d)", api_err)
    assert re.search(rf"#{refund_posted_2.id}(?!\d)", api_err)

    ret.refresh_from_db()
    assert ret.is_posted is True
    assert PurchaseReturnAllocation.objects.filter(purchase_return=ret, invoice=orig).exists()


def test_08_other_invoice_allocation_blocks_unpost_and_combines_blockers(env):
    """تخصيص على فاتورة أخرى للمورد يمنع إلغاء الترحيل ويُجمع مع مانع الاسترداد إن اجتمعا."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M4A-OTH-1", post_return=True,
    )
    other = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M4A-OTH-2",
        items_data=[
            {
                "product": product,
                "name": product.name_ar,
                "quantity": D("1"),
                "unit_price": D("100"),
                "total_price": D("100"),
            }
        ],
        receive_on_post=False,
    )
    PurchaseReturnAllocation.objects.create(
        tenant=tenant,
        purchase_return=ret,
        invoice=other,
        amount=D("30.00"),
        amount_base=D("30.00"),
    )

    expected_other_blocker = f"احذف تخصيص المرتجع على الفاتورة {other.invoice_number} أولاً."
    with pytest.raises(ValidationError) as exc1:
        unpost_purchase_return(ret, user=tenant._owner)
    msg1 = exc1.value.messages[0]
    assert expected_other_blocker in msg1

    refund_posted = CustomerPayment.objects.create(
        tenant=tenant,
        partner=supplier,
        kind=CustomerPayment.KIND_RECEIPT,
        payment_date="2026-06-21",
        amount=D("10.00"),
        currency=tenant._cur,
        exchange_rate=D("1"),
        cash_or_bank_account=cash,
        is_posted=True,
    )
    PartyRefundAllocation.objects.create(
        tenant=tenant,
        refund=refund_posted,
        source_purchase_return=ret,
        amount=D("10.00"),
        amount_base=D("10.00"),
    )
    with pytest.raises(ValidationError) as exc2:
        unpost_purchase_return(ret, user=tenant._owner)
    msg2 = exc2.value.messages[0]
    assert f"احذف الاسترداد #{refund_posted.id} أولاً." in msg2
    assert expected_other_blocker in msg2

    ret.refresh_from_db()
    assert ret.is_posted is True
    assert PurchaseReturnAllocation.objects.filter(purchase_return=ret, invoice=orig).exists()


def test_09_overpayment_guard_respects_return_allocation(env):
    """القرار 8: فاتورة 464 عليها مرتجع مخصَّص 232 ← الدفع بـ464 لا يخصّص أكثر من 232، والتوزيع اليدوي الأكبر يُرفض."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, _ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M4A-OVR", post_return=True,
    )
    assert purchase_invoice_payment_summary(orig)["remaining_balance"] == D("232.00")

    payment = pay_purchase_invoice(
        orig, cash=D("464.00"), cash_account_id=cash.id,
        payment_date="2026-06-18", user=tenant._owner,
    )
    orig = PurchaseInvoice.objects.get(pk=orig.pk)
    alloc = SupplierPaymentAllocation.objects.get(payment=payment, invoice=orig)
    assert alloc.amount == D("232.00")
    assert purchase_invoice_payment_summary(orig)["remaining_balance"] == D("0.00")

    extra_pay = SupplierPayment.objects.create(
        tenant=tenant,
        partner=supplier,
        payment_date="2026-06-19",
        amount=D("100.00"),
        currency=tenant._cur,
        exchange_rate=D("1"),
        cash_or_bank_account=cash,
    )
    post_supplier_payment(extra_pay, user=tenant._owner)
    with pytest.raises(ValidationError, match="يتجاوز المتبقي"):
        allocate_supplier_payment(
            extra_pay, [{"invoice": orig.pk, "amount": "50.00"}], user=tenant._owner,
        )


def test_10_sql_twin_parity_and_list_shape_unchanged(env):
    """القرار 2 و7: تطابق التوأم SQL مع البايثون للحالات 1 و2 و3، وبقاء حقول القائمة كما هي."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig1, _, _ = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M4A-TW1")
    pay_purchase_invoice(
        orig1, cash=D("464.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    post_purchase_return(orig1.return_invoices.get(), user=tenant._owner)

    orig2, _, _ = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M4A-TW2", post_return=True,
    )

    orig3, _, _ = _setup_std_invoice_and_return(tenant, supplier, product, number="PINV-M4A-TW3")
    pay_purchase_invoice(
        orig3, cash=D("300.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    post_purchase_return(orig3.return_invoices.get(), user=tenant._owner)

    _assert_twin_parity([orig1, orig2, orig3])

    client, headers = _api_client(tenant)
    list_res = client.get("/api/logistics/purchase-invoices/?is_return=false", **headers)
    assert list_res.status_code == 200
    rows = {r["invoice_number"]: r for r in list_res.json()["results"]}
    assert D(rows["PINV-M4A-TW2"]["amount_paid"]) == D("232.00")
    assert D(rows["PINV-M4A-TW2"]["remaining_balance"]) == D("232.00")
    assert rows["PINV-M4A-TW2"]["payment_status"] == "partially_paid"
    assert "return_settlement" not in rows["PINV-M4A-TW2"]
    assert "due_from_supplier" not in rows["PINV-M4A-TW2"]
    assert "returns_allocated" not in rows["PINV-M4A-TW2"]


def test_11_tenant_isolation_and_defensive_guards(env):
    """العزل: تخصيص لشركة أخرى لا يدخل ملخّص هذه الشركة، والتحقق الدفاعي يرفض الخلط."""
    tenant, supplier, product, _ap, _inv, _cash = env
    orig, _item, ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M4A-ISO", post_return=True,
    )
    other_owner = tenant._owner.__class__.objects.create_user(username="m4a_other", password="x")
    other_tenant = create_company("شركة أخرى M4a", other_owner)
    create_fiscal_year(other_tenant, 2026)
    other_ap = Account.objects.filter(tenant=other_tenant, code="2101").first()
    other_supplier = Partner.objects.create(
        tenant=other_tenant, name="مورد آخر", partner_type="Supplier", linked_account=other_ap,
    )
    other_ret = PurchaseInvoice.objects.create(
        tenant=other_tenant,
        invoice_number="PRET-OTHER-1",
        invoice_date="2026-06-15",
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        partner=other_supplier,
        currency=tenant._cur,
        exchange_rate=D("1"),
        is_return=True,
        original_invoice=orig,
        return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
        grand_total=D("100.00"),
        is_posted=True,
        status="completed",
    )
    # صفّ تخصيص غريب مخترق على فاتورة هذه الشركة
    PurchaseReturnAllocation.objects.create(
        tenant=other_tenant,
        purchase_return=other_ret,
        invoice=orig,
        amount=D("100.00"),
        amount_base=D("100.00"),
    )

    assert purchase_invoice_recorded_paid(orig) == D("232.00")
    assert purchase_invoice_payment_summary(orig)["remaining_balance"] == D("232.00")
    _assert_twin_parity([orig])

    # عزل نصف أجنبي على فاتورة نظيفة بلا تخصيصات صالحة:
    # (أ) تخصيص لشركة أجنبية ومرتجعه من شركة الفاتورة
    iso_orig = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M4A-ISO-HALF",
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
    ret_same_tenant = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PRET-SAME-TENANT-ISO",
        invoice_date="2026-06-15",
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        partner=supplier,
        currency=tenant._cur,
        exchange_rate=D("1"),
        is_return=True,
        original_invoice=iso_orig,
        return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
        grand_total=D("40.00"),
        is_posted=True,
        status="completed",
    )
    alloc_half_a = PurchaseReturnAllocation.objects.create(
        tenant=other_tenant,
        purchase_return=ret_same_tenant,
        invoice=iso_orig,
        amount=D("40.00"),
        amount_base=D("40.00"),
    )
    assert lsvc.purchase_invoice_returns_allocated(iso_orig) == D("0.00")
    sql_half_a = annotate_purchase_invoice_payment_summary(PurchaseInvoice.objects.filter(pk=iso_orig.pk)).get()
    assert D(sql_half_a.list_return_allocated_paid).quantize(D("0.01")) == D("0.00")
    _assert_twin_parity([iso_orig])
    alloc_half_a.delete()

    # (ب) تخصيص من شركة الفاتورة ومرتجعه لشركة أجنبية
    ret_foreign_tenant = PurchaseInvoice.objects.create(
        tenant=other_tenant,
        invoice_number="PRET-OTHER-HALF-B",
        invoice_date="2026-06-15",
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        partner=other_supplier,
        currency=tenant._cur,
        exchange_rate=D("1"),
        is_return=True,
        original_invoice=iso_orig,
        return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
        grand_total=D("55.00"),
        is_posted=True,
        status="completed",
    )
    PurchaseReturnAllocation.objects.create(
        tenant=tenant,
        purchase_return=ret_foreign_tenant,
        invoice=iso_orig,
        amount=D("55.00"),
        amount_base=D("55.00"),
    )
    iso_orig_fresh = PurchaseInvoice.objects.get(pk=iso_orig.pk)
    assert lsvc.purchase_invoice_returns_allocated(iso_orig_fresh) == D("0.00")
    sql_half_b = annotate_purchase_invoice_payment_summary(PurchaseInvoice.objects.filter(pk=iso_orig.pk)).get()
    assert D(sql_half_b.list_return_allocated_paid).quantize(D("0.01")) == D("0.00")
    _assert_twin_parity([iso_orig_fresh])

    with pytest.raises(ValidationError, match=re.escape("شركة المرتجع لا تطابق شركة الفاتورة الأصلية.")):
        lsvc._auto_allocate_invoice_return(other_ret, orig)

    other_same_tenant_supplier = Partner.objects.create(
        tenant=tenant, name="مورد ثانٍ", partner_type="Supplier",
        linked_account=Account.objects.filter(tenant=tenant, code="2101").first(),
    )
    ret_wrong_partner = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PRET-BAD-PARTNER",
        invoice_date="2026-06-15",
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        partner=other_same_tenant_supplier,
        currency=tenant._cur,
        exchange_rate=D("1"),
        is_return=True,
        original_invoice=orig,
        return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
        grand_total=D("50.00"),
        is_posted=True,
        status="completed",
    )
    with pytest.raises(ValidationError, match=re.escape("مورد المرتجع لا يطابق مورد الفاتورة الأصلية.")):
        lsvc._auto_allocate_invoice_return(ret_wrong_partner, orig)


class InternationalAutoAllocationM4aTest(_TwoItemInternationalMixin, _AccrualAdjustBase):
    """الدولية المؤهَّلة (M3d-2c): التخصيص وتطابق breakdown والملخّص والتوأم SQL."""

    def _create_return_api(self, original_invoice, lines, *, return_date="2026-07-10"):
        return self.client.post(
            "/api/logistics/purchase-invoices/returns/",
            {
                "original_invoice": original_invoice.pk,
                "supplier": original_invoice.partner_id,
                "return_date": return_date,
                "lines": lines,
            },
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

    def test_12_international_eligible_auto_allocation_breakdown_and_twin_parity(self):
        self._prepare_two_item_deal()
        inv = self._invoice(post=True, receive=False)
        item1 = inv.items.order_by("id").first()

        before_summary = purchase_invoice_payment_summary(inv)
        before_breakdown = import_invoice_payment_breakdown(inv)
        assert before_breakdown is not None
        assert before_summary["remaining_balance"] > D("0.00")

        res = self._create_return_api(inv, [{"return_of_item": item1.id, "quantity": "3"}])
        self.assertEqual(res.status_code, 201, res.content)
        ret_id = res.json()["id"]

        post_res = self._post_return_api(ret_id)
        self.assertEqual(post_res.status_code, 200, post_res.content)
        ret = PurchaseInvoice.objects.get(pk=ret_id)
        inv = PurchaseInvoice.objects.get(pk=inv.pk)

        alloc = PurchaseReturnAllocation.objects.get(purchase_return=ret, invoice=inv)
        # 1300 USD × 3.5 = 4550.00 على الأصلية؛ حصة البند1 (1000/1300) = 3500.00 × 3/10 = 1050.00
        expected_alloc = D("1050.00")
        self.assertEqual(alloc.amount, expected_alloc)
        self.assertEqual(alloc.amount_base, expected_alloc)

        after_summary = purchase_invoice_payment_summary(inv)
        after_breakdown = import_invoice_payment_breakdown(inv)
        self.assertIsNotNone(after_breakdown)
        self.assertEqual(
            after_breakdown["components"]["supplier"]["paid"],
            before_breakdown["components"]["supplier"]["paid"] + expected_alloc,
        )
        self.assertEqual(
            after_breakdown["components"]["supplier"]["remaining"],
            after_summary["remaining_balance"],
        )
        _assert_twin_parity([inv])


def test_13_case_19_repost_after_unpost_recreates_single_allocation(env):
    """الحالة 19 ذهاباً وإياباً: ترحيل ← إلغاء ترحيل ← إعادة ترحيل تعيد تخصيصاً واحداً بـ232."""
    tenant, supplier, product, _ap, _inv, _cash = env
    orig, _item, ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M4A-C19-RT", post_return=True,
    )
    assert PurchaseReturnAllocation.objects.filter(purchase_return=ret, invoice=orig).count() == 1

    unpost_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    orig = PurchaseInvoice.objects.get(pk=orig.pk)
    assert PurchaseReturnAllocation.objects.filter(purchase_return=ret).count() == 0
    assert purchase_invoice_payment_summary(orig)["remaining_balance"] == D("464.00")

    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    orig = PurchaseInvoice.objects.get(pk=orig.pk)

    allocs = list(PurchaseReturnAllocation.objects.filter(purchase_return=ret))
    assert len(allocs) == 1
    assert allocs[0].invoice_id == orig.pk
    assert allocs[0].amount == D("232.00")
    assert allocs[0].amount_base == D("232.00")
    assert purchase_invoice_payment_summary(orig)["remaining_balance"] == D("232.00")
    assert lsvc.purchase_return_settlement(ret)["status"] == "settled"


def test_14_case_17_draft_refund_alone_blocks_unpost_until_deleted(env):
    """الحالة 17 (PRET-M4c): سند استرداد مسودة وحده يمنع إلغاء الترحيل، وبعد حذفه يُحذف التخصيص ويعود المتبقّي إلى 464."""
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-M4A-C17-D", post_return=True,
    )
    assert PurchaseReturnAllocation.objects.filter(purchase_return=ret, invoice=orig).count() == 1
    assert purchase_invoice_payment_summary(orig)["remaining_balance"] == D("232.00")

    refund_draft = CustomerPayment.objects.create(
        tenant=tenant,
        partner=supplier,
        kind=CustomerPayment.KIND_RECEIPT,
        payment_date="2026-06-20",
        amount=D("50.00"),
        currency=tenant._cur,
        exchange_rate=D("1"),
        cash_or_bank_account=cash,
        is_posted=False,
    )
    PartyRefundAllocation.objects.create(
        tenant=tenant,
        refund=refund_draft,
        source_purchase_return=ret,
        amount=D("50.00"),
        amount_base=D("50.00"),
    )

    with pytest.raises(ValidationError, match=rf"احذف الاسترداد #{refund_draft.id} أولاً\."):
        unpost_purchase_return(ret, user=tenant._owner)

    refund_draft.delete()
    unpost_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    orig = PurchaseInvoice.objects.get(pk=orig.pk)

    assert ret.is_posted is False
    assert PurchaseReturnAllocation.objects.filter(purchase_return=ret).count() == 0
    assert purchase_invoice_payment_summary(orig)["remaining_balance"] == D("464.00")
