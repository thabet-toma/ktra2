"""SEC-309: فرض صلاحيات الكتابة على نسخ الفاتورة وأسعار الزبائن وعروض الأسعار والطلبيات."""
from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from accounting.models import Account
from accounting.services import create_fiscal_year
from inventory.models import Product
from partners.models import Partner
from sales.models import (
    CustomerPayment,
    CustomerProductQuote,
    SalesInvoice,
    SalesInvoiceLine,
    SalesOrder,
    SalesOrderLine,
    SalesQuotation,
    SalesQuotationLine,
)
from sales.services import get_or_create_sales_settings
from tenants.models import Currency, MemberPermission, UserCompanyMembership
from tenants.services import create_company

pytestmark = pytest.mark.django_db


def _client(user, tenant):
    c = APIClient()
    c.force_authenticate(user=user)
    c.credentials(HTTP_X_TENANT_ID=str(tenant.TenantID))
    return c


def _member(tenant, username, role, *, grant=()):
    user = User.objects.create_user(username=username, password="x")
    membership = UserCompanyMembership.objects.create(user=user, tenant=tenant, role=role)
    for key in grant:
        MemberPermission.objects.create(membership=membership, permission_key=key, allowed=True)
    return user


@pytest.fixture
def env():
    owner = User.objects.create_user(username="sec309-sales-owner", password="x")
    ils, _ = Currency.objects.get_or_create(
        Code="ILS", defaults={"Name": "شيكل", "Symbol": "₪", "IsBaseCurrency": True}
    )
    tenant = create_company("شركة صلاحيات المبيعات 309", owner)
    create_fiscal_year(tenant, 2026)

    ss = get_or_create_sales_settings(tenant)
    ss.allow_document_delete = True
    ss.save(update_fields=["allow_document_delete"])

    ar = Account.objects.create(
        tenant=tenant, code="1101-S309", name="ذمم عملاء 309", account_type="Asset", is_active=True
    )
    cash = Account.objects.create(
        tenant=tenant, code="1000-S309", name="صندوق مبيعات 309", account_type="Asset", is_active=True
    )
    customer = Partner.objects.create(
        tenant=tenant, name="عميل 309", partner_type="Customer", linked_account=ar
    )
    product = Product.objects.create(
        tenant=tenant, sku="S309-1", name_ar="صنف 309",
        quantity_on_hand=Decimal("100"), avg_cost=Decimal("10"),
    )

    proc_user = _member(tenant, "sec309-sales-proc", "procurement")
    proc_quot_user = _member(
        tenant, "sec309-sales-proc-quot", "procurement", grant=("sales.quotation.manage",)
    )
    proc_quot_pay_user = _member(
        tenant,
        "sec309-sales-proc-qpay",
        "procurement",
        grant=("sales.quotation.manage", "sales.payment.create"),
    )
    sales_user = _member(tenant, "sec309-sales-seller", "sales")

    return {
        "owner": owner,
        "tenant": tenant,
        "ils": ils,
        "cash": cash,
        "customer": customer,
        "product": product,
        "proc_client": _client(proc_user, tenant),
        "proc_quot_client": _client(proc_quot_user, tenant),
        "proc_quot_pay_client": _client(proc_quot_pay_user, tenant),
        "sales_client": _client(sales_user, tenant),
    }


def _make_quotation(env, *, number="QT-309-1", notes="ملاحظة عرض أصلية"):
    q = SalesQuotation.objects.create(
        tenant=env["tenant"],
        quotation_number=number,
        customer=env["customer"],
        quotation_date="2026-06-15",
        currency=env["ils"],
        exchange_rate=Decimal("1"),
        subtotal=Decimal("200.00"),
        grand_total=Decimal("200.00"),
        notes=notes,
        status=SalesQuotation.STATUS_DRAFT,
    )
    SalesQuotationLine.objects.create(
        tenant=env["tenant"],
        quotation=q,
        product=env["product"],
        quantity=Decimal("2"),
        unit_price=Decimal("100"),
        line_total=Decimal("200.00"),
    )
    return q


def _make_order(env, *, number="SO-309-1", notes="ملاحظة طلبية أصلية"):
    order = SalesOrder.objects.create(
        tenant=env["tenant"],
        order_number=number,
        customer=env["customer"],
        order_date="2026-06-15",
        currency=env["ils"],
        exchange_rate=Decimal("1"),
        subtotal=Decimal("300.00"),
        grand_total=Decimal("300.00"),
        notes=notes,
        status=SalesOrder.STATUS_DRAFT,
    )
    SalesOrderLine.objects.create(
        tenant=env["tenant"],
        order=order,
        product=env["product"],
        quantity=Decimal("3"),
        unit_price=Decimal("100"),
        line_total=Decimal("300.00"),
    )
    return order


def test_sales_invoice_duplicate_permission(env):
    src = SalesInvoice.objects.create(
        tenant=env["tenant"],
        invoice_number="SI-309-SRC",
        customer=env["customer"],
        currency=env["ils"],
        invoice_date="2026-06-15",
        invoice_type=SalesInvoice.INVOICE_CREDIT,
        grand_total=Decimal("100.00"),
        status=SalesInvoice.STATUS_DRAFT,
    )
    SalesInvoiceLine.objects.create(
        tenant=env["tenant"],
        invoice=src,
        product=env["product"],
        quantity=Decimal("1"),
        unit_price=Decimal("100"),
        line_total_excl_tax=Decimal("100.00"),
    )

    deny = env["proc_client"].post(f"/api/sales/invoices/{src.id}/duplicate/", {}, format="json")
    assert deny.status_code == 403, deny.content
    assert "إنشاء فاتورة بيع" in deny.json()["detail"]
    assert SalesInvoice.objects.filter(tenant=env["tenant"]).count() == 1

    allow = env["sales_client"].post(f"/api/sales/invoices/{src.id}/duplicate/", {}, format="json")
    assert allow.status_code == 201, allow.content
    assert SalesInvoice.objects.filter(tenant=env["tenant"]).count() == 2


@pytest.mark.parametrize("method", ["post", "put"])
def test_customer_price_list_save_permission(env, method):
    payload = {
        "customer": env["customer"].id,
        "entries": [{"product": env["product"].id, "unit_price": "55.00"}],
    }

    deny = getattr(env["proc_client"], method)(
        "/api/sales/customer-price-list/save/", payload, format="json"
    )
    assert deny.status_code == 403, deny.content
    assert "عروض الأسعار والطلبيات" in deny.json()["detail"]
    assert CustomerProductQuote.objects.filter(tenant=env["tenant"]).count() == 0

    allow = getattr(env["sales_client"], method)(
        "/api/sales/customer-price-list/save/", payload, format="json"
    )
    assert allow.status_code == 200, allow.content
    quote = CustomerProductQuote.objects.get(
        tenant=env["tenant"], customer=env["customer"], product=env["product"]
    )
    assert quote.unit_price == Decimal("55.0000")


def test_sales_quotation_create_permission(env):
    payload = {
        "customer": env["customer"].id,
        "quotation_date": "2026-06-15",
        "lines": [{"product": env["product"].id, "quantity": "2", "unit_price": "50"}],
    }

    deny = env["proc_client"].post("/api/sales/quotations/", payload, format="json")
    assert deny.status_code == 403, deny.content
    assert "عروض الأسعار والطلبيات" in deny.json()["detail"]
    assert SalesQuotation.objects.filter(tenant=env["tenant"]).count() == 0

    allow = env["sales_client"].post("/api/sales/quotations/", payload, format="json")
    assert allow.status_code == 201, allow.content
    assert SalesQuotation.objects.filter(tenant=env["tenant"]).count() == 1


def test_sales_quotation_update_permission(env):
    q = _make_quotation(env)

    deny = env["proc_client"].patch(
        f"/api/sales/quotations/{q.id}/", {"notes": "تعديل مرفوض"}, format="json"
    )
    assert deny.status_code == 403, deny.content
    assert "عروض الأسعار والطلبيات" in deny.json()["detail"]
    q.refresh_from_db()
    assert q.notes == "ملاحظة عرض أصلية"

    allow = env["sales_client"].patch(
        f"/api/sales/quotations/{q.id}/", {"notes": "تعديل مقبول"}, format="json"
    )
    assert allow.status_code == 200, allow.content
    q.refresh_from_db()
    assert q.notes == "تعديل مقبول"


def test_sales_quotation_destroy_permission(env):
    q = _make_quotation(env)

    deny = env["proc_client"].delete(f"/api/sales/quotations/{q.id}/")
    assert deny.status_code == 403, deny.content
    assert "عروض الأسعار والطلبيات" in deny.json()["detail"]
    assert SalesQuotation.objects.filter(pk=q.pk).exists()

    allow = env["sales_client"].delete(f"/api/sales/quotations/{q.id}/")
    assert allow.status_code == 204, allow.content
    assert not SalesQuotation.objects.filter(pk=q.pk).exists()


def test_sales_quotation_cancel_permission(env):
    q = _make_quotation(env)

    deny = env["proc_client"].post(
        f"/api/sales/quotations/{q.id}/cancel/", {"reason": "اختبار"}, format="json"
    )
    assert deny.status_code == 403, deny.content
    assert "عروض الأسعار والطلبيات" in deny.json()["detail"]
    q.refresh_from_db()
    assert q.status == SalesQuotation.STATUS_DRAFT

    allow = env["sales_client"].post(
        f"/api/sales/quotations/{q.id}/cancel/", {"reason": "اختبار"}, format="json"
    )
    assert allow.status_code == 200, allow.content
    q.refresh_from_db()
    assert q.status == SalesQuotation.STATUS_CANCELLED


def test_sales_quotation_convert_to_order_permission(env):
    q = _make_quotation(env, number="QT-309-ORD")

    deny = env["proc_client"].post(
        f"/api/sales/quotations/{q.id}/convert/", {"target": "order"}, format="json"
    )
    assert deny.status_code == 403, deny.content
    assert "عروض الأسعار والطلبيات" in deny.json()["detail"]
    assert SalesOrder.objects.filter(tenant=env["tenant"]).count() == 0
    q.refresh_from_db()
    assert q.status == SalesQuotation.STATUS_DRAFT

    # target=order لا يشترط sales.invoice.create
    allow = env["proc_quot_client"].post(
        f"/api/sales/quotations/{q.id}/convert/", {"target": "order"}, format="json"
    )
    assert allow.status_code == 200, allow.content
    assert SalesOrder.objects.filter(tenant=env["tenant"], quotation=q).count() == 1
    q.refresh_from_db()
    assert q.status == SalesQuotation.STATUS_CONVERTED


def test_sales_quotation_convert_to_invoice_permission(env):
    q = _make_quotation(env, number="QT-309-INV")

    deny_quot = env["proc_client"].post(
        f"/api/sales/quotations/{q.id}/convert/", {}, format="json"
    )
    assert deny_quot.status_code == 403, deny_quot.content
    assert "عروض الأسعار والطلبيات" in deny_quot.json()["detail"]
    assert SalesInvoice.objects.filter(tenant=env["tenant"]).count() == 0
    q.refresh_from_db()
    assert q.status == SalesQuotation.STATUS_DRAFT

    deny_inv = env["proc_quot_client"].post(
        f"/api/sales/quotations/{q.id}/convert/", {}, format="json"
    )
    assert deny_inv.status_code == 403, deny_inv.content
    assert "إنشاء فاتورة بيع" in deny_inv.json()["detail"]
    assert SalesInvoice.objects.filter(tenant=env["tenant"]).count() == 0
    q.refresh_from_db()
    assert q.status == SalesQuotation.STATUS_DRAFT

    allow = env["sales_client"].post(
        f"/api/sales/quotations/{q.id}/convert/", {}, format="json"
    )
    assert allow.status_code == 200, allow.content
    assert SalesInvoice.objects.filter(tenant=env["tenant"]).count() == 1
    q.refresh_from_db()
    assert q.status == SalesQuotation.STATUS_CONVERTED


def test_sales_order_create_permission(env):
    payload = {
        "customer": env["customer"].id,
        "order_date": "2026-06-15",
        "lines": [{"product": env["product"].id, "quantity": "2", "unit_price": "50"}],
    }

    deny = env["proc_client"].post("/api/sales/orders/", payload, format="json")
    assert deny.status_code == 403, deny.content
    assert "عروض الأسعار والطلبيات" in deny.json()["detail"]
    assert SalesOrder.objects.filter(tenant=env["tenant"]).count() == 0

    allow = env["sales_client"].post("/api/sales/orders/", payload, format="json")
    assert allow.status_code == 201, allow.content
    assert SalesOrder.objects.filter(tenant=env["tenant"]).count() == 1


def test_sales_order_update_permission(env):
    order = _make_order(env)

    deny = env["proc_client"].patch(
        f"/api/sales/orders/{order.id}/", {"notes": "تعديل مرفوض"}, format="json"
    )
    assert deny.status_code == 403, deny.content
    assert "عروض الأسعار والطلبيات" in deny.json()["detail"]
    order.refresh_from_db()
    assert order.notes == "ملاحظة طلبية أصلية"

    allow = env["sales_client"].patch(
        f"/api/sales/orders/{order.id}/", {"notes": "تعديل مقبول"}, format="json"
    )
    assert allow.status_code == 200, allow.content
    order.refresh_from_db()
    assert order.notes == "تعديل مقبول"


def test_sales_order_destroy_permission(env):
    order = _make_order(env)

    deny = env["proc_client"].delete(f"/api/sales/orders/{order.id}/")
    assert deny.status_code == 403, deny.content
    assert "عروض الأسعار والطلبيات" in deny.json()["detail"]
    assert SalesOrder.objects.filter(pk=order.pk).exists()

    allow = env["sales_client"].delete(f"/api/sales/orders/{order.id}/")
    assert allow.status_code == 204, allow.content
    assert not SalesOrder.objects.filter(pk=order.pk).exists()


def test_sales_order_confirm_permission(env):
    order = _make_order(env)

    deny = env["proc_client"].post(f"/api/sales/orders/{order.id}/confirm/", {}, format="json")
    assert deny.status_code == 403, deny.content
    assert "عروض الأسعار والطلبيات" in deny.json()["detail"]
    order.refresh_from_db()
    assert order.status == SalesOrder.STATUS_DRAFT

    allow = env["sales_client"].post(f"/api/sales/orders/{order.id}/confirm/", {}, format="json")
    assert allow.status_code == 200, allow.content
    order.refresh_from_db()
    assert order.status == SalesOrder.STATUS_CONFIRMED


def test_sales_order_cancel_permission(env):
    order = _make_order(env)

    deny = env["proc_client"].post(
        f"/api/sales/orders/{order.id}/cancel/", {"reason": "اختبار"}, format="json"
    )
    assert deny.status_code == 403, deny.content
    assert "عروض الأسعار والطلبيات" in deny.json()["detail"]
    order.refresh_from_db()
    assert order.status == SalesOrder.STATUS_DRAFT

    allow = env["sales_client"].post(
        f"/api/sales/orders/{order.id}/cancel/", {"reason": "اختبار"}, format="json"
    )
    assert allow.status_code == 200, allow.content
    order.refresh_from_db()
    assert order.status == SalesOrder.STATUS_CANCELLED


def test_sales_order_convert_permission(env):
    order = _make_order(env, number="SO-309-CONV")

    deny_quot = env["proc_client"].post(f"/api/sales/orders/{order.id}/convert/", {}, format="json")
    assert deny_quot.status_code == 403, deny_quot.content
    assert "عروض الأسعار والطلبيات" in deny_quot.json()["detail"]
    assert SalesInvoice.objects.filter(tenant=env["tenant"]).count() == 0
    order.refresh_from_db()
    assert order.status == SalesOrder.STATUS_DRAFT

    deny_inv = env["proc_quot_client"].post(
        f"/api/sales/orders/{order.id}/convert/", {}, format="json"
    )
    assert deny_inv.status_code == 403, deny_inv.content
    assert "إنشاء فاتورة بيع" in deny_inv.json()["detail"]
    assert SalesInvoice.objects.filter(tenant=env["tenant"]).count() == 0
    order.refresh_from_db()
    assert order.status == SalesOrder.STATUS_DRAFT

    allow = env["sales_client"].post(f"/api/sales/orders/{order.id}/convert/", {}, format="json")
    assert allow.status_code == 200, allow.content
    assert SalesInvoice.objects.filter(tenant=env["tenant"]).count() == 1
    order.refresh_from_db()
    assert order.status == SalesOrder.STATUS_CONVERTED


def test_sales_order_deposit_permission(env):
    order = _make_order(env, number="SO-309-DEP")
    payload = {"amount": "100", "cash_or_bank_account": env["cash"].id}

    deny_quot = env["proc_client"].post(
        f"/api/sales/orders/{order.id}/deposit/", payload, format="json"
    )
    assert deny_quot.status_code == 403, deny_quot.content
    assert "عروض الأسعار والطلبيات" in deny_quot.json()["detail"]
    assert CustomerPayment.objects.filter(tenant=env["tenant"], sales_order=order).count() == 0
    order.refresh_from_db()
    assert order.deposit_amount == Decimal("0.00")

    deny_create = env["proc_quot_client"].post(
        f"/api/sales/orders/{order.id}/deposit/", payload, format="json"
    )
    assert deny_create.status_code == 403, deny_create.content
    assert "إنشاء سند قبض" in deny_create.json()["detail"]
    assert CustomerPayment.objects.filter(tenant=env["tenant"], sales_order=order).count() == 0
    order.refresh_from_db()
    assert order.deposit_amount == Decimal("0.00")

    deny_post = env["proc_quot_pay_client"].post(
        f"/api/sales/orders/{order.id}/deposit/", payload, format="json"
    )
    assert deny_post.status_code == 403, deny_post.content
    assert "ترحيل سند قبض" in deny_post.json()["detail"]
    assert CustomerPayment.objects.filter(tenant=env["tenant"], sales_order=order).count() == 0
    order.refresh_from_db()
    assert order.deposit_amount == Decimal("0.00")

    allow = env["sales_client"].post(
        f"/api/sales/orders/{order.id}/deposit/", payload, format="json"
    )
    assert allow.status_code == 200, allow.content
    pay = CustomerPayment.objects.get(tenant=env["tenant"], sales_order=order)
    assert pay.is_posted is True
    order.refresh_from_db()
    assert order.deposit_amount == Decimal("100.00")
