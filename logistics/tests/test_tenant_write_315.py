"""SEC-315: منع الكتابة العابرة للشركات عبر حقول العلاقات في الشحن المحلي."""
from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from accounting.models import Account
from accounting.services import create_fiscal_year
from logistics.models import (
    LocalShipment,
    LogisticsClearance,
    LogisticsShipment,
    PurchaseInvoice,
)
from partners.models import Partner
from tenants.models import Currency, UserCompanyMembership
from tenants.services import create_company

pytestmark = pytest.mark.django_db


def _client(user, tenant):
    c = APIClient()
    c.force_authenticate(user=user)
    c.credentials(HTTP_X_TENANT_ID=str(tenant.TenantID))
    return c


def _make_tenant_bundle(prefix: str, owner_username: str, ils):
    owner = User.objects.create_user(username=owner_username, password="x")
    tenant = create_company(f"شركة {prefix}", owner)
    tenant.import_enabled = True
    tenant.save(update_fields=["import_enabled"])
    create_fiscal_year(tenant, 2026)

    ap = Account.objects.get(tenant=tenant, code="2101")
    expense = Account.objects.create(
        tenant=tenant,
        code=f"5390-{prefix}",
        name=f"مصروف نقل محلي {prefix}",
        account_type="Expense",
        is_active=True,
    )
    bank = Account.objects.create(
        tenant=tenant,
        code=f"1010-{prefix}",
        name=f"بنك {prefix}",
        account_type="Asset",
        is_active=True,
    )
    supplier = Partner.objects.create(
        tenant=tenant, name=f"مورد {prefix}", partner_type="Supplier", linked_account=ap
    )
    broker = Partner.objects.create(
        tenant=tenant, name=f"مخلص {prefix}", partner_type="CustomsBroker", linked_account=ap
    )
    carrier = Partner.objects.create(
        tenant=tenant,
        name=f"ناقل {prefix}",
        partner_type="LocalTransporter",
        linked_account=ap,
    )
    shipment = LogisticsShipment.objects.create(
        tenant=tenant,
        shipment_number=f"SH-{prefix}-1",
        shipment_name=f"شحنة {prefix}",
        chargeable_unit=LogisticsShipment.CHARGEABLE_CBM,
        departure_date="2026-06-15",
    )
    clearance = LogisticsClearance.objects.create(
        tenant=tenant,
        shipment=shipment,
        customs_broker=broker,
        declaration_number=f"CL-{prefix}-1",
        clearance_date="2026-06-15",
        currency=ils,
    )
    purchase_invoice = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number=f"PI-{prefix}-1",
        partner=supplier,
        currency=ils,
    )
    return {
        "owner": owner,
        "tenant": tenant,
        "ap": ap,
        "expense_account": expense,
        "cash_or_bank_account": bank,
        "supplier": supplier,
        "broker": broker,
        "carrier": carrier,
        "shipment": shipment,
        "clearance": clearance,
        "purchase_invoice": purchase_invoice,
    }


@pytest.fixture
def env():
    ils, _ = Currency.objects.get_or_create(
        Code="ILS", defaults={"Name": "شيكل", "Symbol": "₪", "IsBaseCurrency": True}
    )
    a = _make_tenant_bundle("315A", "sec315-owner-a", ils)
    b = _make_tenant_bundle("315B", "sec315-owner-b", ils)

    # نسخة ثانية من كائنات A لاختبار PATCH بنجاح إلى قيم جديدة داخل نفس الشركة.
    expense_a2 = Account.objects.create(
        tenant=a["tenant"],
        code="5391-315A",
        name="مصروف نقل بديل A",
        account_type="Expense",
        is_active=True,
    )
    bank_a2 = Account.objects.create(
        tenant=a["tenant"],
        code="1011-315A",
        name="بنك بديل A",
        account_type="Asset",
        is_active=True,
    )
    carrier_a2 = Partner.objects.create(
        tenant=a["tenant"],
        name="ناقل بديل A",
        partner_type="LocalTransporter",
        linked_account=a["ap"],
    )
    shipment_a2 = LogisticsShipment.objects.create(
        tenant=a["tenant"],
        shipment_number="SH-315A-2",
        shipment_name="شحنة بديلة A",
        chargeable_unit=LogisticsShipment.CHARGEABLE_CBM,
        departure_date="2026-06-16",
    )
    clearance_a2 = LogisticsClearance.objects.create(
        tenant=a["tenant"],
        shipment=shipment_a2,
        customs_broker=a["broker"],
        declaration_number="CL-315A-2",
        clearance_date="2026-06-16",
        currency=ils,
    )
    invoice_a2 = PurchaseInvoice.objects.create(
        tenant=a["tenant"],
        invoice_number="PI-315A-2",
        partner=a["supplier"],
        currency=ils,
    )

    # ناقل في B بلا حساب ذمم مربوط للتحقق من عدم استدعاء ensure_partner_account.
    unlinked_carrier_b = Partner.objects.create(
        tenant=b["tenant"],
        name="ناقل أجنبي بلا حساب 315B",
        partner_type="LocalTransporter",
    )
    if unlinked_carrier_b.linked_account_id:
        auto_acc_id = unlinked_carrier_b.linked_account_id
        Partner.objects.filter(pk=unlinked_carrier_b.pk).update(linked_account=None)
        Account.objects.filter(pk=auto_acc_id).delete()
        unlinked_carrier_b.refresh_from_db()
    assert unlinked_carrier_b.linked_account_id is None

    draft_local_a = LocalShipment.objects.create(
        tenant=a["tenant"],
        clearance=a["clearance"],
        shipment=a["shipment"],
        carrier=a["carrier"],
        amount=Decimal("250.00"),
        currency=ils,
        exchange_rate=Decimal("1"),
        payment_type="cash",
        expense_account=a["expense_account"],
        cash_or_bank_account=a["cash_or_bank_account"],
        purchase_invoice=a["purchase_invoice"],
    )

    proc_user = User.objects.create_user(username="sec315-proc-a", password="x")
    UserCompanyMembership.objects.create(
        user=proc_user, tenant=a["tenant"], role="procurement"
    )

    return {
        "ils": ils,
        "a": a,
        "b": b,
        "a2": {
            "clearance": clearance_a2,
            "shipment": shipment_a2,
            "carrier": carrier_a2,
            "expense_account": expense_a2,
            "cash_or_bank_account": bank_a2,
            "purchase_invoice": invoice_a2,
        },
        "unlinked_carrier_b": unlinked_carrier_b,
        "draft_local_a": draft_local_a,
        "client": _client(proc_user, a["tenant"]),
    }


FOREIGN_FIELDS = [
    ("clearance", "clearance"),
    ("shipment", "shipment"),
    ("carrier", "carrier"),
    ("expense_account", "expense_account"),
    ("cash_or_bank_account", "cash_or_bank_account"),
    ("purchase_invoice", "purchase_invoice"),
]


@pytest.mark.parametrize("field_name,bundle_key", FOREIGN_FIELDS)
def test_local_shipment_create_rejects_foreign_fks(env, field_name, bundle_key):
    a, b, ils = env["a"], env["b"], env["ils"]
    total_before = LocalShipment.objects.count()
    a_before = LocalShipment.objects.filter(tenant=a["tenant"]).count()
    b_before = LocalShipment.objects.filter(tenant=b["tenant"]).count()

    payload = {
        "clearance": a["clearance"].pk,
        "shipment": a["shipment"].pk,
        "carrier": a["carrier"].pk,
        "amount": "300.00",
        "currency": ils.CurrencyID,
        "exchange_rate": "1",
        "payment_type": "cash",
        "expense_account": a["expense_account"].pk,
        "cash_or_bank_account": a["cash_or_bank_account"].pk,
        "purchase_invoice": a["purchase_invoice"].pk,
    }
    payload[field_name] = b[bundle_key].pk

    res = env["client"].post("/api/logistics/local-shipments/", payload, format="json")

    assert res.status_code == 400, f"{field_name}: {res.status_code} {res.content}"
    assert field_name in res.json(), res.json()
    assert LocalShipment.objects.count() == total_before
    assert LocalShipment.objects.filter(tenant=a["tenant"]).count() == a_before
    assert LocalShipment.objects.filter(tenant=b["tenant"]).count() == b_before


@pytest.mark.parametrize("field_name,bundle_key", FOREIGN_FIELDS)
def test_local_shipment_patch_rejects_foreign_fks(env, field_name, bundle_key):
    a, b = env["a"], env["b"]
    local = env["draft_local_a"]
    expected_id = getattr(local, f"{field_name}_id")

    res = env["client"].patch(
        f"/api/logistics/local-shipments/{local.pk}/",
        {field_name: b[bundle_key].pk},
        format="json",
    )

    assert res.status_code == 400, f"{field_name}: {res.status_code} {res.content}"
    assert field_name in res.json(), res.json()
    local.refresh_from_db()
    assert getattr(local, f"{field_name}_id") == expected_id
    assert local.tenant_id == a["tenant"].TenantID


def test_local_shipment_create_foreign_carrier_does_not_create_partner_account(env):
    a, b, ils = env["a"], env["b"], env["ils"]
    unlinked_carrier_b = env["unlinked_carrier_b"]
    total_before = LocalShipment.objects.count()
    b_accounts_before = Account.objects.filter(tenant=b["tenant"]).count()

    res = env["client"].post(
        "/api/logistics/local-shipments/",
        {
            "carrier": unlinked_carrier_b.pk,
            "amount": "200.00",
            "currency": ils.CurrencyID,
            "exchange_rate": "1",
        },
        format="json",
    )

    assert res.status_code == 400, res.content
    assert "carrier" in res.json(), res.json()
    assert LocalShipment.objects.count() == total_before
    unlinked_carrier_b.refresh_from_db()
    assert unlinked_carrier_b.linked_account_id is None
    assert Account.objects.filter(tenant=b["tenant"]).count() == b_accounts_before


def test_local_shipment_same_tenant_writes_and_clearance_derivation_succeed(env):
    a, a2, ils = env["a"], env["a2"], env["ils"]
    total_before = LocalShipment.objects.count()

    # 1. POST بالحقول الستة كلها من A
    res_create = env["client"].post(
        "/api/logistics/local-shipments/",
        {
            "clearance": a["clearance"].pk,
            "shipment": a["shipment"].pk,
            "carrier": a["carrier"].pk,
            "amount": "450.00",
            "currency": ils.CurrencyID,
            "exchange_rate": "1",
            "payment_type": "cash",
            "expense_account": a["expense_account"].pk,
            "cash_or_bank_account": a["cash_or_bank_account"].pk,
            "purchase_invoice": a["purchase_invoice"].pk,
        },
        format="json",
    )
    assert res_create.status_code == 201, res_create.content
    assert LocalShipment.objects.count() == total_before + 1
    created = LocalShipment.objects.get(pk=res_create.json()["id"])
    assert created.tenant_id == a["tenant"].TenantID
    assert created.clearance_id == a["clearance"].pk
    assert created.shipment_id == a["shipment"].pk
    assert created.carrier_id == a["carrier"].pk
    assert created.expense_account_id == a["expense_account"].pk
    assert created.cash_or_bank_account_id == a["cash_or_bank_account"].pk
    assert created.purchase_invoice_id == a["purchase_invoice"].pk

    # 2. PATCH بكلٍّ من الحقول الستة من A (إلى قيم جديدة من A)
    local = env["draft_local_a"]
    for field_name, _ in FOREIGN_FIELDS:
        new_obj = a2[field_name]
        res_patch = env["client"].patch(
            f"/api/logistics/local-shipments/{local.pk}/",
            {field_name: new_obj.pk},
            format="json",
        )
        assert res_patch.status_code == 200, f"{field_name}: {res_patch.status_code} {res_patch.content}"
        local.refresh_from_db()
        assert getattr(local, f"{field_name}_id") == new_obj.pk

    # 3. POST بـ clearance من A بلا shipment يشتق shipment من التخليص
    res_derived = env["client"].post(
        "/api/logistics/local-shipments/",
        {
            "clearance": a["clearance"].pk,
            "carrier": a["carrier"].pk,
            "amount": "175.00",
            "currency": ils.CurrencyID,
            "exchange_rate": "1",
        },
        format="json",
    )
    assert res_derived.status_code == 201, res_derived.content
    derived = LocalShipment.objects.get(pk=res_derived.json()["id"])
    assert derived.tenant_id == a["tenant"].TenantID
    assert derived.clearance_id == a["clearance"].pk
    assert derived.shipment_id == a["clearance"].shipment_id
