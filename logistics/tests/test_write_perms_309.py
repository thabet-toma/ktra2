"""SEC-309: فرض صلاحية purchase.invoice.post على الاستلام وإعادة احتساب الكلفة المستوردة."""
from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from accounting.models import Account
from accounting.services import create_fiscal_year
from inventory.models import Product, StockMovement, Warehouse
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
)
from logistics.services import get_or_create_purchase_settings
from partners.models import Partner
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
    owner = User.objects.create_user(username="sec309-log-owner", password="x")
    ils, _ = Currency.objects.get_or_create(
        Code="ILS", defaults={"Name": "شيكل", "Symbol": "₪", "IsBaseCurrency": True}
    )
    usd, _ = Currency.objects.get_or_create(
        Code="USD", defaults={"Name": "دولار", "Symbol": "$", "IsBaseCurrency": False}
    )
    tenant = create_company("شركة صلاحيات المشتريات 309", owner)
    tenant.import_enabled = True
    tenant.save(update_fields=["import_enabled"])
    create_fiscal_year(tenant, 2026)

    ps = get_or_create_purchase_settings(tenant)
    ps.receive_on_post = False
    ps.save(update_fields=["receive_on_post"])

    warehouse = Warehouse.objects.get(tenant=tenant, is_default=True)
    ap = Account.objects.get(tenant=tenant, code="2101")
    supplier = Partner.objects.create(
        tenant=tenant, name="مورد 309", partner_type="Supplier", linked_account=ap
    )
    product = Product.objects.create(
        tenant=tenant, sku="P309-1", name_ar="صنف 309",
        quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"),
    )

    sales_user = _member(tenant, "sec309-log-sales", "sales")
    proc_user = _member(tenant, "sec309-log-proc", "procurement")

    return {
        "owner": owner,
        "tenant": tenant,
        "ils": ils,
        "usd": usd,
        "warehouse": warehouse,
        "supplier": supplier,
        "product": product,
        "sales_client": _client(sales_user, tenant),
        "proc_client": _client(proc_user, tenant),
        "owner_client": _client(owner, tenant),
    }


def test_purchase_invoice_receive_permission(env):
    inv = PurchaseInvoice.objects.create(
        tenant=env["tenant"],
        invoice_number="PINV-309-RCV",
        partner=env["supplier"],
        currency=env["ils"],
        invoice_date="2026-06-10",
        exchange_rate=Decimal("1"),
        subtotal=Decimal("500"),
        tax_rate=Decimal("0"),
        tax_amount=Decimal("0.00"),
        grand_total=Decimal("500"),
        payment_type=PurchaseInvoice.PAYMENT_TYPE_CREDIT,
    )
    item = PurchaseInvoiceItem.objects.create(
        invoice=inv,
        product=env["product"],
        name="صنف 309",
        quantity=Decimal("5"),
        unit_price=Decimal("100"),
        total_price=Decimal("500"),
    )
    post_res = env["owner_client"].post(
        f"/api/logistics/purchase-invoices/{inv.pk}/post-to-accounting/",
        {"receive_on_post": False},
        format="json",
    )
    assert post_res.status_code == 201, post_res.content
    inv.refresh_from_db()
    assert inv.receipt_status == PurchaseInvoice.RECEIPT_NOT

    payload = {
        "lines": [
            {
                "item_id": item.id,
                "quantity": 5,
                "warehouse_id": env["warehouse"].id,
            }
        ]
    }
    deny = env["sales_client"].post(
        f"/api/logistics/purchase-invoices/{inv.pk}/receive/", payload, format="json"
    )
    assert deny.status_code == 403, deny.content
    assert "ترحيل فاتورة شراء" in deny.json()["detail"]
    assert StockMovement.objects.filter(
        tenant=env["tenant"], reference_type="PURCHASE_INVOICE", reference_id=inv.pk
    ).count() == 0
    inv.refresh_from_db()
    assert inv.receipt_status == PurchaseInvoice.RECEIPT_NOT

    allow = env["proc_client"].post(
        f"/api/logistics/purchase-invoices/{inv.pk}/receive/", payload, format="json"
    )
    assert allow.status_code == 200, allow.content
    assert StockMovement.objects.filter(
        tenant=env["tenant"], reference_type="PURCHASE_INVOICE", reference_id=inv.pk
    ).count() == 1
    inv.refresh_from_db()
    assert inv.receipt_status == PurchaseInvoice.RECEIPT_FULL


def test_purchase_invoice_recalculate_landed_cost_permission(env):
    deal = LogisticsDeal.objects.create(
        tenant=env["tenant"],
        ref_number="D-309",
        partner=env["supplier"],
        order_date="2026-06-01",
        total_amount=Decimal("2000"),
        description="صفقة 309",
        total_cbm=Decimal("5"),
    )
    LogisticsDealItem.objects.create(
        deal=deal,
        product=env["product"],
        quantity=Decimal("10"),
        unit_price=Decimal("200"),
    )
    shipment = LogisticsShipment.objects.create(
        tenant=env["tenant"],
        shipment_number="SH-309",
        shipment_name="شحنة 309",
        total_shipping_cost_usd=Decimal("100"),
    )
    LogisticsShipmentDeal.objects.create(shipment=shipment, deal=deal)
    LogisticsPayment.objects.create(
        shipment=shipment, amount=Decimal("100"), usd_to_ils=Decimal("3.6"), status="Confirmed"
    )
    LogisticsPayment.objects.create(
        deal=deal, amount=Decimal("2000"), usd_to_ils=Decimal("3.7"), status="Confirmed"
    )
    clearance = LogisticsClearance.objects.create(
        tenant=env["tenant"], shipment=shipment, declaration_number="CL-309"
    )
    imp = env["owner_client"].post(
        "/api/logistics/purchase-invoices/import-from-clearance/",
        {
            "clearance_id": clearance.id,
            "deal_ids": [deal.id],
            "deal_remaining_rate": "3.7",
            "shipment_remaining_rate": "3.65",
        },
        format="json",
    )
    assert imp.status_code == 201, imp.content
    inv = PurchaseInvoice.objects.get(tenant=env["tenant"], deal=deal)
    LocalShipment.objects.create(
        tenant=env["tenant"],
        shipment=shipment,
        clearance=clearance,
        carrier=env["supplier"],
        amount=Decimal("450"),
        currency=env["ils"],
        exchange_rate=Decimal("1"),
        status="delivered",
        capitalize_to_inventory=True,
    )
    total_before = inv.grand_total

    deny = env["sales_client"].post(
        "/api/logistics/purchase-invoices/recalculate-landed-cost/",
        {"shipment_id": shipment.id},
        format="json",
    )
    assert deny.status_code == 403, deny.content
    assert "ترحيل فاتورة شراء" in deny.json()["detail"]
    inv.refresh_from_db()
    assert inv.grand_total == total_before

    allow = env["proc_client"].post(
        "/api/logistics/purchase-invoices/recalculate-landed-cost/",
        {"shipment_id": shipment.id},
        format="json",
    )
    assert allow.status_code == 200, allow.content
    assert allow.json()["updated"] >= 1
    inv.refresh_from_db()
    assert inv.grand_total > total_before
