"""SEC-308: فرض صلاحيات الكتابة الدقيقة على مرتجع الشراء وسندات الصرف وتوزيعها."""
from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from accounting.models import Account
from accounting.services import create_fiscal_year
from inventory.models import Product
from logistics.accruals import post_clearance_accrual
from logistics.models import (
    LogisticsAccrualAllocation,
    LogisticsClearance,
    LogisticsClearanceLine,
    LogisticsShipment,
    PurchaseInvoice,
    PurchaseInvoiceItem,
)
from logistics.services import get_or_create_purchase_settings
from partners.models import Partner
from sales.models import SupplierPayment, SupplierPaymentAllocation
from sales.services import post_supplier_payment
from tenants.models import Currency, UserCompanyMembership
from tenants.services import create_company

pytestmark = pytest.mark.django_db


def _client(user, tenant):
    c = APIClient()
    c.force_authenticate(user=user)
    c.credentials(HTTP_X_TENANT_ID=str(tenant.TenantID))
    return c


def _member(tenant, username, role):
    user = User.objects.create_user(username=username, password="x")
    UserCompanyMembership.objects.create(user=user, tenant=tenant, role=role)
    return user


@pytest.fixture
def env():
    owner = User.objects.create_user(username="sec308-log-owner", password="x")
    ils, _ = Currency.objects.get_or_create(
        Code="ILS", defaults={"Name": "شيكل", "Symbol": "₪", "IsBaseCurrency": True}
    )
    tenant = create_company("شركة صلاحيات المشتريات 308", owner)
    tenant.import_enabled = True
    tenant.save(update_fields=["import_enabled"])
    create_fiscal_year(tenant, 2026)

    ps = get_or_create_purchase_settings(tenant)
    ps.receive_on_post = False
    ps.save(update_fields=["receive_on_post"])

    ap = Account.objects.get(tenant=tenant, code="2101")
    cash = Account.objects.create(
        tenant=tenant, code="1000-L308", name="صندوق 308", account_type="Asset", is_active=True
    )
    expense = Account.objects.get(tenant=tenant, code="5302")
    supplier = Partner.objects.create(
        tenant=tenant, name="مورد 308", partner_type="Supplier", linked_account=ap
    )
    broker = Partner.objects.create(
        tenant=tenant, name="مخلص 308", partner_type="CustomsBroker", linked_account=ap
    )
    product = Product.objects.create(
        tenant=tenant, sku="P308-1", name_ar="صنف 308",
        quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"),
    )

    sales_user = _member(tenant, "sec308-log-sales", "sales")
    proc_user = _member(tenant, "sec308-log-proc", "procurement")
    acct_user = _member(tenant, "sec308-log-acct", "accountant")

    return {
        "owner": owner,
        "tenant": tenant,
        "ils": ils,
        "cash": cash,
        "expense": expense,
        "supplier": supplier,
        "broker": broker,
        "product": product,
        "sales_client": _client(sales_user, tenant),
        "proc_client": _client(proc_user, tenant),
        "acct_client": _client(acct_user, tenant),
        "owner_client": _client(owner, tenant),
    }


def _posted_invoice(env, number="PINV-308-1", total="500"):
    inv = PurchaseInvoice.objects.create(
        tenant=env["tenant"], invoice_number=number,
        partner=env["supplier"], currency=env["ils"],
        invoice_date="2026-06-10", exchange_rate=Decimal("1"),
        subtotal=Decimal(total), tax_rate=Decimal("0"), tax_amount=Decimal("0.00"),
        grand_total=Decimal(total),
        payment_type=PurchaseInvoice.PAYMENT_TYPE_CREDIT,
    )
    item = PurchaseInvoiceItem.objects.create(
        invoice=inv, product=env["product"], name="صنف 308",
        quantity=Decimal("5"), unit_price=Decimal("100"), total_price=Decimal(total),
    )
    res = env["owner_client"].post(
        f"/api/logistics/purchase-invoices/{inv.pk}/post-to-accounting/",
        {"receive_on_post": False}, format="json",
    )
    assert res.status_code == 201, res.content
    inv.refresh_from_db()
    item.refresh_from_db()
    return inv, item


def _voucher(env, *, partner=None, amount="400", posted=False):
    pay = SupplierPayment.objects.create(
        tenant=env["tenant"],
        partner=partner or env["supplier"],
        currency=env["ils"],
        exchange_rate=Decimal("1"),
        amount=Decimal(str(amount)),
        cash_or_bank_account=env["cash"],
        payment_date="2026-06-20",
        notes="ملاحظة أصلية",
        is_posted=False,
    )
    if posted:
        post_supplier_payment(pay, user=env["owner"])
        pay.refresh_from_db()
    return pay


def _posted_clearance(env, number="SH-308-1", amount="600"):
    shipment = LogisticsShipment.objects.create(
        tenant=env["tenant"], shipment_number=number, shipment_name="شحنة 308"
    )
    clearance = LogisticsClearance.objects.create(
        tenant=env["tenant"], shipment=shipment, customs_broker=env["broker"],
        clearance_date="2026-06-10", currency=env["ils"],
    )
    LogisticsClearanceLine.objects.create(
        clearance=clearance, seq=1, line_type="broker_commission",
        account=env["expense"], description="رسوم تخليص",
        debit=Decimal(str(amount)), credit=Decimal("0"),
    )
    post_clearance_accrual(LogisticsClearance.objects.get(pk=clearance.pk))
    return LogisticsClearance.objects.get(pk=clearance.pk)


def test_create_purchase_return_permission(env):
    inv, item = _posted_invoice(env)
    payload = {
        "original_invoice": inv.pk,
        "supplier": env["supplier"].id,
        "return_date": "2026-06-15",
        "lines": [{"return_of_item": item.id, "quantity": 1}],
    }

    deny = env["sales_client"].post("/api/logistics/purchase-invoices/returns/", payload, format="json")
    assert deny.status_code == 403, deny.content
    assert PurchaseInvoice.objects.filter(tenant=env["tenant"], is_return=True).count() == 0

    allow = env["proc_client"].post("/api/logistics/purchase-invoices/returns/", payload, format="json")
    assert allow.status_code == 201, allow.content
    assert PurchaseInvoice.objects.filter(tenant=env["tenant"], is_return=True).count() == 1


def test_supplier_payment_create_permission(env):
    payload = {
        "partner": env["supplier"].id,
        "payment_date": "2026-06-20",
        "amount": "150",
        "currency": env["ils"].CurrencyID,
        "exchange_rate": "1",
        "cash_or_bank_account": env["cash"].id,
        "auto_post": False,
    }

    deny = env["sales_client"].post("/api/logistics/supplier-payments/", payload, format="json")
    assert deny.status_code == 403, deny.content
    assert SupplierPayment.objects.filter(tenant=env["tenant"]).count() == 0

    allow = env["proc_client"].post("/api/logistics/supplier-payments/", payload, format="json")
    assert allow.status_code == 201, allow.content
    assert SupplierPayment.objects.filter(tenant=env["tenant"]).count() == 1


def test_supplier_payment_update_draft_and_posted_notes_permission(env):
    draft = _voucher(env, amount="200", posted=False)

    deny = env["sales_client"].patch(
        f"/api/logistics/supplier-payments/{draft.id}/",
        {"amount": "250", "notes": "تعديل مرفوض"},
        format="json",
    )
    assert deny.status_code == 403, deny.content
    draft.refresh_from_db()
    assert draft.amount == Decimal("200")
    assert draft.notes == "ملاحظة أصلية"

    allow = env["proc_client"].patch(
        f"/api/logistics/supplier-payments/{draft.id}/",
        {"amount": "250", "notes": "تعديل مسموح"},
        format="json",
    )
    assert allow.status_code == 200, allow.content
    draft.refresh_from_db()
    assert draft.amount == Decimal("250")
    assert draft.notes == "تعديل مسموح"

    posted = _voucher(env, amount="300", posted=True)
    deny_posted = env["sales_client"].patch(
        f"/api/logistics/supplier-payments/{posted.id}/",
        {"notes": "ملاحظة مرفوضة على مرحل"},
        format="json",
    )
    assert deny_posted.status_code == 403, deny_posted.content
    posted.refresh_from_db()
    assert posted.notes == "ملاحظة أصلية"

    allow_posted = env["proc_client"].patch(
        f"/api/logistics/supplier-payments/{posted.id}/",
        {"notes": "ملاحظة مقبولة على مرحل"},
        format="json",
    )
    assert allow_posted.status_code == 200, allow_posted.content
    posted.refresh_from_db()
    assert posted.notes == "ملاحظة مقبولة على مرحل"


def test_supplier_payment_destroy_permission(env):
    draft = _voucher(env, amount="120", posted=False)

    deny_draft = env["sales_client"].delete(f"/api/logistics/supplier-payments/{draft.id}/")
    assert deny_draft.status_code == 403, deny_draft.content
    assert SupplierPayment.objects.filter(pk=draft.id).exists()

    allow_draft = env["proc_client"].delete(f"/api/logistics/supplier-payments/{draft.id}/")
    assert allow_draft.status_code == 204, allow_draft.content
    assert not SupplierPayment.objects.filter(pk=draft.id).exists()

    posted = _voucher(env, amount="180", posted=True)

    # دور المبيعات لا يملك purchase.payment.create أصلاً -> 403 قبل التفكير بالترحيل
    deny_posted_sales = env["sales_client"].delete(f"/api/logistics/supplier-payments/{posted.id}/")
    assert deny_posted_sales.status_code == 403, deny_posted_sales.content
    assert "إنشاء سند صرف" in deny_posted_sales.json()["detail"]
    assert SupplierPayment.objects.filter(pk=posted.id, is_posted=True).exists()

    # المشتريات يملك create ولا يملك unpost -> 403 على المرحّل
    deny_posted_proc = env["proc_client"].delete(f"/api/logistics/supplier-payments/{posted.id}/")
    assert deny_posted_proc.status_code == 403, deny_posted_proc.content
    assert "التراجع عن ترحيل سند صرف" in deny_posted_proc.json()["detail"]
    assert SupplierPayment.objects.filter(pk=posted.id, is_posted=True).exists()

    # المحاسب يملك create + unpost -> 204
    allow_posted_acct = env["acct_client"].delete(f"/api/logistics/supplier-payments/{posted.id}/")
    assert allow_posted_acct.status_code == 204, allow_posted_acct.content
    assert not SupplierPayment.objects.filter(pk=posted.id).exists()


def test_supplier_payment_allocate_and_deallocate_permission(env):
    inv, _ = _posted_invoice(env, number="PINV-308-ALLOC", total="500")
    pay = _voucher(env, amount="500", posted=True)

    deny_alloc = env["sales_client"].post(
        f"/api/logistics/supplier-payments/{pay.id}/allocate/",
        {"allocations": [{"invoice": inv.id, "amount": "200"}]},
        format="json",
    )
    assert deny_alloc.status_code == 403, deny_alloc.content
    assert SupplierPaymentAllocation.objects.filter(payment=pay).count() == 0

    allow_alloc = env["proc_client"].post(
        f"/api/logistics/supplier-payments/{pay.id}/allocate/",
        {"allocations": [{"invoice": inv.id, "amount": "200"}]},
        format="json",
    )
    assert allow_alloc.status_code == 200, allow_alloc.content
    alloc = SupplierPaymentAllocation.objects.get(payment=pay, invoice=inv)

    deny_dealloc = env["sales_client"].post(
        f"/api/logistics/supplier-payments/{pay.id}/deallocate/",
        {"allocation": alloc.id},
        format="json",
    )
    assert deny_dealloc.status_code == 403, deny_dealloc.content
    assert SupplierPaymentAllocation.objects.filter(pk=alloc.pk).exists()

    allow_dealloc = env["proc_client"].post(
        f"/api/logistics/supplier-payments/{pay.id}/deallocate/",
        {"allocation": alloc.id},
        format="json",
    )
    assert allow_dealloc.status_code == 200, allow_dealloc.content
    assert not SupplierPaymentAllocation.objects.filter(pk=alloc.pk).exists()


def test_supplier_payment_allocate_and_deallocate_accruals_permission(env):
    clearance = _posted_clearance(env)
    pay = _voucher(env, partner=env["broker"], amount="400", posted=True)

    deny_alloc = env["sales_client"].post(
        f"/api/logistics/supplier-payments/{pay.id}/allocate-accruals/",
        {"allocations": [{"kind": "clearance", "id": clearance.pk, "amount": "300"}]},
        format="json",
    )
    assert deny_alloc.status_code == 403, deny_alloc.content
    assert LogisticsAccrualAllocation.objects.filter(payment=pay).count() == 0

    allow_alloc = env["proc_client"].post(
        f"/api/logistics/supplier-payments/{pay.id}/allocate-accruals/",
        {"allocations": [{"kind": "clearance", "id": clearance.pk, "amount": "300"}]},
        format="json",
    )
    assert allow_alloc.status_code == 200, allow_alloc.content
    alloc = LogisticsAccrualAllocation.objects.get(payment=pay, clearance=clearance)

    deny_dealloc = env["sales_client"].post(
        f"/api/logistics/supplier-payments/{pay.id}/deallocate-accrual/",
        {"allocation": alloc.id},
        format="json",
    )
    assert deny_dealloc.status_code == 403, deny_dealloc.content
    assert LogisticsAccrualAllocation.objects.filter(pk=alloc.pk).exists()

    allow_dealloc = env["proc_client"].post(
        f"/api/logistics/supplier-payments/{pay.id}/deallocate-accrual/",
        {"allocation": alloc.id},
        format="json",
    )
    assert allow_dealloc.status_code == 200, allow_dealloc.content
    assert not LogisticsAccrualAllocation.objects.filter(pk=alloc.pk).exists()
