"""SEC-312: منع الكتابة العابرة للشركات عبر حقول العلاقات وقفل حقول الشركة والقيد في الاستيراد."""
from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from accounting.models import Account
from accounting.services import create_fiscal_year, post_journal
from inventory.models import Product
from logistics.models import (
    LogisticsClearance,
    LogisticsDeal,
    LogisticsDealItem,
    LogisticsPayment,
    LogisticsShipment,
)
from partners.models import Partner
from sales.models import VatStatement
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
    expense = Account.objects.get(tenant=tenant, code="5302")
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
    agent = Partner.objects.create(
        tenant=tenant, name=f"وكيل {prefix}", partner_type="ShippingAgent", linked_account=ap
    )
    broker = Partner.objects.create(
        tenant=tenant, name=f"مخلص {prefix}", partner_type="CustomsBroker", linked_account=ap
    )
    product = Product.objects.create(
        tenant=tenant,
        sku=f"SKU-{prefix}",
        name_ar=f"صنف {prefix}",
        quantity_on_hand=Decimal("0"),
        avg_cost=Decimal("0"),
    )
    deal = LogisticsDeal.objects.create(
        tenant=tenant,
        ref_number=f"D-{prefix}-1",
        partner=supplier,
        order_date="2026-06-01",
        total_amount=Decimal("1000"),
        total_cbm=Decimal("5"),
        stage=LogisticsDeal.STAGE_DRAFT,
    )
    LogisticsDealItem.objects.create(
        deal=deal,
        product=product,
        quantity=Decimal("10"),
        unit_price=Decimal("100"),
    )
    shipment = LogisticsShipment.objects.create(
        tenant=tenant,
        shipment_number=f"SH-{prefix}-1",
        shipment_name=f"شحنة {prefix}",
        shipping_agent=agent,
        chargeable_unit=LogisticsShipment.CHARGEABLE_CBM,
        freight_rate=Decimal("10"),
        total_shipping_cost_usd=Decimal("50"),
        departure_date="2026-06-15",
    )
    free_shipment = LogisticsShipment.objects.create(
        tenant=tenant,
        shipment_number=f"SH-{prefix}-FREE",
        shipment_name=f"شحنة حرة {prefix}",
        shipping_agent=agent,
        chargeable_unit=LogisticsShipment.CHARGEABLE_CBM,
    )
    vat_statement = VatStatement.objects.create(
        tenant=tenant,
        statement_number=f"VAT-{prefix}-1",
        period_from="2026-06-01",
        period_to="2026-06-30",
    )
    journal = post_journal(
        tenant_id=tenant.TenantID,
        transaction_date="2026-06-15",
        reference_type="MANUAL",
        reference_id=int(f"91{tenant.TenantID}"),
        description=f"قيد {prefix}",
        currency=ils,
        exchange_rate=Decimal("1"),
        lines_data=[
            {"account": expense.pk, "debit": Decimal("100"), "credit": Decimal("0")},
            {"account": bank.pk, "debit": Decimal("0"), "credit": Decimal("100")},
        ],
    )
    return {
        "owner": owner,
        "tenant": tenant,
        "bank": bank,
        "supplier": supplier,
        "agent": agent,
        "broker": broker,
        "product": product,
        "deal": deal,
        "shipment": shipment,
        "free_shipment": free_shipment,
        "vat_statement": vat_statement,
        "journal": journal,
    }


@pytest.fixture
def env():
    ils, _ = Currency.objects.get_or_create(
        Code="ILS", defaults={"Name": "شيكل", "Symbol": "₪", "IsBaseCurrency": True}
    )
    a = _make_tenant_bundle("312A", "sec312-owner-a", ils)
    b = _make_tenant_bundle("312B", "sec312-owner-b", ils)

    clearance_a = LogisticsClearance.objects.create(
        tenant=a["tenant"],
        shipment=a["shipment"],
        customs_broker=a["broker"],
        declaration_number="CL-312A-1",
        clearance_date="2026-06-15",
        currency=ils,
    )
    draft_deal_payment_a = LogisticsPayment.objects.create(
        tenant=a["tenant"],
        deal=a["deal"],
        payment_number=1,
        title="دفعة مسودة 312",
        amount=Decimal("100"),
        usd_to_ils=Decimal("3.6"),
        transfer_date="2026-06-15",
        status="Confirmed",
        is_posted=False,
        bank_account=a["bank"],
    )
    draft_agent_payment_a = LogisticsPayment.objects.create(
        tenant=a["tenant"],
        shipment=a["shipment"],
        deal=None,
        payment_number=10,
        title="دفعة وكيل مسودة 312",
        amount=Decimal("40"),
        usd_to_ils=Decimal("3.6"),
        transfer_date="2026-06-15",
        status="Confirmed",
        is_posted=False,
        bank_account=a["bank"],
    )

    proc_user = User.objects.create_user(username="sec312-proc-a", password="x")
    UserCompanyMembership.objects.create(
        user=proc_user, tenant=a["tenant"], role="procurement"
    )

    return {
        "ils": ils,
        "a": a,
        "b": b,
        "clearance_a": clearance_a,
        "draft_deal_payment_a": draft_deal_payment_a,
        "draft_agent_payment_a": draft_agent_payment_a,
        "client": _client(proc_user, a["tenant"]),
    }


@pytest.mark.parametrize(
    "case_name,expected_field,payload_fn",
    [
        (
            "deal_from_b",
            "deal",
            lambda a, b: {
                "deal": b["deal"].pk,
                "payment_number": 21,
                "title": "دفعة بصفقة أجنبية",
                "amount": "50.00",
                "transfer_date": "2026-06-15",
            },
        ),
        (
            "shipment_from_b",
            "shipment",
            lambda a, b: {
                "shipment": b["shipment"].pk,
                "payment_number": 22,
                "title": "دفعة بشحنة أجنبية",
                "amount": "50.00",
                "transfer_date": "2026-06-15",
            },
        ),
        (
            "bank_account_from_b",
            "bank_account",
            lambda a, b: {
                "deal": a["deal"].pk,
                "bank_account": b["bank"].pk,
                "payment_number": 23,
                "title": "دفعة بحساب أجنبي",
                "amount": "50.00",
                "transfer_date": "2026-06-15",
            },
        ),
    ],
)
def test_payment_create_rejects_foreign_fks(env, case_name, expected_field, payload_fn):
    total_before = LogisticsPayment.objects.count()
    b_before = LogisticsPayment.objects.filter(tenant=env["b"]["tenant"]).count()

    res = env["client"].post(
        "/api/logistics/payments/",
        payload_fn(env["a"], env["b"]),
        format="json",
    )

    assert res.status_code == 400, f"{case_name}: {res.status_code} {res.content}"
    assert expected_field in res.json(), res.json()
    assert LogisticsPayment.objects.count() == total_before
    assert LogisticsPayment.objects.filter(tenant=env["b"]["tenant"]).count() == b_before


def test_payment_create_ignores_foreign_tenant_field(env):
    a, b = env["a"], env["b"]
    b_before = LogisticsPayment.objects.filter(tenant=b["tenant"]).count()

    res = env["client"].post(
        "/api/logistics/payments/",
        {
            "deal": a["deal"].pk,
            "tenant": b["tenant"].TenantID,
            "payment_number": 24,
            "title": "دفعة بتزوير الشركة",
            "amount": "50.00",
            "transfer_date": "2026-06-15",
        },
        format="json",
    )

    assert res.status_code == 201, res.content
    created = LogisticsPayment.objects.get(pk=res.json()["id"])
    assert created.tenant_id == a["tenant"].TenantID
    assert LogisticsPayment.objects.filter(tenant=b["tenant"]).count() == b_before


def test_payment_patch_ignores_foreign_tenant_and_rejects_foreign_fks(env):
    a, b = env["a"], env["b"]
    payment = env["draft_deal_payment_a"]

    res_tenant = env["client"].patch(
        f"/api/logistics/payments/{payment.pk}/",
        {"tenant": b["tenant"].TenantID, "notes": "ملاحظة مسموح"},
        format="json",
    )
    assert res_tenant.status_code == 200, res_tenant.content
    payment.refresh_from_db()
    assert payment.tenant_id == a["tenant"].TenantID

    for field, foreign_pk in (
        ("deal", b["deal"].pk),
        ("bank_account", b["bank"].pk),
    ):
        res_bad = env["client"].patch(
            f"/api/logistics/payments/{payment.pk}/",
            {field: foreign_pk},
            format="json",
        )
        assert res_bad.status_code == 400, f"{field}: {res_bad.status_code} {res_bad.content}"
        assert field in res_bad.json(), res_bad.json()
        payment.refresh_from_db()
        assert payment.deal_id == a["deal"].pk
        assert payment.bank_account_id == a["bank"].pk
        assert payment.tenant_id == a["tenant"].TenantID


def test_deal_create_payment_ignores_foreign_tenant_and_rejects_foreign_bank(env):
    a, b = env["a"], env["b"]
    b_before = LogisticsPayment.objects.filter(tenant=b["tenant"]).count()

    res_ok = env["client"].post(
        f"/api/logistics/deals/{a['deal'].pk}/payments/",
        {
            "tenant": b["tenant"].TenantID,
            "payment_number": 31,
            "title": "دفعة صفقة محمية",
            "amount": "60.00",
            "transfer_date": "2026-06-15",
        },
        format="json",
    )
    assert res_ok.status_code == 201, res_ok.content
    created = LogisticsPayment.objects.get(pk=res_ok.json()["id"])
    assert created.tenant_id == a["tenant"].TenantID
    assert LogisticsPayment.objects.filter(tenant=b["tenant"]).count() == b_before

    total_before = LogisticsPayment.objects.count()
    res_bad = env["client"].post(
        f"/api/logistics/deals/{a['deal'].pk}/payments/",
        {
            "bank_account": b["bank"].pk,
            "payment_number": 32,
            "title": "دفعة ببنك أجنبي",
            "amount": "60.00",
            "transfer_date": "2026-06-15",
        },
        format="json",
    )
    assert res_bad.status_code == 400, res_bad.content
    assert "bank_account" in res_bad.json(), res_bad.json()
    assert LogisticsPayment.objects.count() == total_before


def test_deal_update_payment_rejects_foreign_bank(env):
    a, b = env["a"], env["b"]
    payment = env["draft_deal_payment_a"]

    res = env["client"].patch(
        f"/api/logistics/deals/{a['deal'].pk}/payments/{payment.pk}/",
        {"bank_account": b["bank"].pk},
        format="json",
    )
    assert res.status_code == 400, res.content
    assert "bank_account" in res.json(), res.json()
    payment.refresh_from_db()
    assert payment.bank_account_id == a["bank"].pk


def test_deal_add_item_rejects_foreign_product_and_allows_own_product(env):
    a, b = env["a"], env["b"]
    items_before = LogisticsDealItem.objects.count()

    res_bad = env["client"].post(
        f"/api/logistics/deals/{a['deal'].pk}/add_item/",
        {"product": b["product"].pk, "quantity": "2", "unit_price": "50"},
        format="json",
    )
    assert res_bad.status_code == 400, res_bad.content
    assert "product" in res_bad.json(), res_bad.json()
    assert LogisticsDealItem.objects.count() == items_before

    res_ok = env["client"].post(
        f"/api/logistics/deals/{a['deal'].pk}/add_item/",
        {"product": a["product"].pk, "quantity": "2", "unit_price": "50"},
        format="json",
    )
    assert res_ok.status_code == 201, res_ok.content
    assert LogisticsDealItem.objects.count() == items_before + 1


def test_shipment_nested_payments_ignores_foreign_tenant_and_rejects_foreign_bank(env):
    a, b = env["a"], env["b"]
    shipment = a["shipment"]
    existing_pay = env["draft_agent_payment_a"]
    b_before = LogisticsPayment.objects.filter(tenant=b["tenant"]).count()

    res_tenant = env["client"].patch(
        f"/api/logistics/shipments/{shipment.pk}/",
        {
            "payments": [
                {
                    "id": existing_pay.pk,
                    "payment_number": existing_pay.payment_number,
                    "title": "تحديث وكيل",
                    "amount": "45.00",
                    "transfer_date": "2026-06-15",
                    "tenant": b["tenant"].TenantID,
                },
                {
                    "payment_number": 11,
                    "title": "إنشاء وكيل",
                    "amount": "55.00",
                    "transfer_date": "2026-06-15",
                    "tenant": b["tenant"].TenantID,
                },
            ]
        },
        format="json",
    )
    assert res_tenant.status_code == 200, res_tenant.content
    existing_pay.refresh_from_db()
    assert existing_pay.tenant_id == a["tenant"].TenantID
    created_pay = LogisticsPayment.objects.get(shipment=shipment, payment_number=11)
    assert created_pay.tenant_id == a["tenant"].TenantID
    assert LogisticsPayment.objects.filter(tenant=b["tenant"]).count() == b_before

    count_before = LogisticsPayment.objects.count()
    res_bad = env["client"].patch(
        f"/api/logistics/shipments/{shipment.pk}/",
        {
            "payments": [
                {
                    "id": existing_pay.pk,
                    "payment_number": existing_pay.payment_number,
                    "title": "دفعة ببنك أجنبي",
                    "amount": "45.00",
                    "transfer_date": "2026-06-15",
                    "bank_account": b["bank"].pk,
                }
            ]
        },
        format="json",
    )
    assert res_bad.status_code == 400, res_bad.content
    err_body = res_bad.json()
    assert "payments" in err_body, err_body
    assert "bank_account" in err_body["payments"]["0"], err_body
    assert LogisticsPayment.objects.count() == count_before
    existing_pay.refresh_from_db()
    assert existing_pay.bank_account_id == a["bank"].pk

    res_bad_create = env["client"].patch(
        f"/api/logistics/shipments/{shipment.pk}/",
        {
            "payments": [
                {
                    "payment_number": 12,
                    "title": "دفعة جديدة ببنك أجنبي",
                    "amount": "55.00",
                    "transfer_date": "2026-06-15",
                    "bank_account": b["bank"].pk,
                }
            ]
        },
        format="json",
    )
    assert res_bad_create.status_code == 400, res_bad_create.content
    err_create = res_bad_create.json()
    assert "payments" in err_create, err_create
    assert "bank_account" in err_create["payments"]["0"], err_create
    assert LogisticsPayment.objects.count() == count_before


@pytest.mark.parametrize(
    "case_name,expected_field,payload_fn",
    [
        (
            "shipment_from_b",
            "shipment",
            lambda a, b, ils: {
                "shipment": b["shipment"].pk,
                "customs_broker": a["broker"].pk,
                "declaration_number": "CL-X-1",
                "clearance_date": "2026-06-15",
                "currency": ils.CurrencyID,
            },
        ),
        (
            "customs_broker_from_b",
            "customs_broker",
            lambda a, b, ils: {
                "shipment": a["free_shipment"].pk,
                "customs_broker": b["broker"].pk,
                "declaration_number": "CL-X-2",
                "clearance_date": "2026-06-15",
                "currency": ils.CurrencyID,
            },
        ),
        (
            "vat_statement_from_b",
            "vat_statement",
            lambda a, b, ils: {
                "shipment": a["free_shipment"].pk,
                "customs_broker": a["broker"].pk,
                "vat_statement": b["vat_statement"].pk,
                "declaration_number": "CL-X-3",
                "clearance_date": "2026-06-15",
                "currency": ils.CurrencyID,
            },
        ),
    ],
)
def test_clearance_create_rejects_foreign_fks(env, case_name, expected_field, payload_fn):
    total_before = LogisticsClearance.objects.count()
    b_before = LogisticsClearance.objects.filter(tenant=env["b"]["tenant"]).count()

    res = env["client"].post(
        "/api/logistics/clearances/",
        payload_fn(env["a"], env["b"], env["ils"]),
        format="json",
    )

    assert res.status_code == 400, f"{case_name}: {res.status_code} {res.content}"
    assert expected_field in res.json(), res.json()
    assert LogisticsClearance.objects.count() == total_before
    assert LogisticsClearance.objects.filter(tenant=env["b"]["tenant"]).count() == b_before


def test_clearance_duplicate_shipment_returns_arabic_message(env):
    a = env["a"]
    total_before = LogisticsClearance.objects.count()

    res = env["client"].post(
        "/api/logistics/clearances/",
        {
            "shipment": a["shipment"].pk,
            "customs_broker": a["broker"].pk,
            "declaration_number": "CL-312A-DUP",
            "clearance_date": "2026-06-16",
            "currency": env["ils"].CurrencyID,
        },
        format="json",
    )

    assert res.status_code == 400, res.content
    body = res.json()
    assert "shipment" in body, body
    msg = body["shipment"][0] if isinstance(body["shipment"], list) else body["shipment"]
    assert msg == "لهذه الشحنة تخليصٌ جمركي مسجَّل مسبقاً."
    assert LogisticsClearance.objects.count() == total_before


def test_clearance_patch_ignores_journal(env):
    a, b = env["a"], env["b"]
    clearance = env["clearance_a"]
    assert clearance.journal_id is None

    for journal_pk in (b["journal"].pk, a["journal"].pk):
        res = env["client"].patch(
            f"/api/logistics/clearances/{clearance.pk}/",
            {"journal": journal_pk, "notes": "تحديث تخليص"},
            format="json",
        )
        assert res.status_code == 200, res.content
        clearance.refresh_from_db()
        assert clearance.journal_id is None


def test_shipment_patch_rejects_foreign_fks_and_ignores_transit_journal(env):
    a, b = env["a"], env["b"]
    shipment = a["shipment"]
    assert shipment.transit_journal_id is None

    for field, foreign_pk in (
        ("shipping_agent", b["agent"].pk),
        ("vat_statement", b["vat_statement"].pk),
    ):
        res_bad = env["client"].patch(
            f"/api/logistics/shipments/{shipment.pk}/",
            {field: foreign_pk},
            format="json",
        )
        assert res_bad.status_code == 400, f"{field}: {res_bad.status_code} {res_bad.content}"
        assert field in res_bad.json(), res_bad.json()
        shipment.refresh_from_db()
        assert shipment.shipping_agent_id == a["agent"].pk
        assert shipment.vat_statement_id is None

    for journal_pk in (b["journal"].pk, a["journal"].pk):
        res_tj = env["client"].patch(
            f"/api/logistics/shipments/{shipment.pk}/",
            {"transit_journal": journal_pk, "notes": "تحديث شحنة"},
            format="json",
        )
        assert res_tj.status_code == 200, res_tj.content
        shipment.refresh_from_db()
        assert shipment.transit_journal_id is None


def test_same_tenant_writes_succeed(env):
    a = env["a"]

    r_pay = env["client"].post(
        "/api/logistics/payments/",
        {
            "deal": a["deal"].pk,
            "bank_account": a["bank"].pk,
            "payment_number": 51,
            "title": "دفعة صالحة",
            "amount": "50.00",
            "transfer_date": "2026-06-15",
        },
        format="json",
    )
    assert r_pay.status_code == 201, r_pay.content

    r_ship_pay = env["client"].post(
        "/api/logistics/payments/",
        {
            "shipment": a["shipment"].pk,
            "bank_account": a["bank"].pk,
            "payment_number": 53,
            "title": "دفعة شحنة صالحة",
            "amount": "50.00",
            "transfer_date": "2026-06-15",
        },
        format="json",
    )
    assert r_ship_pay.status_code == 201, r_ship_pay.content
    created_ship_pay = LogisticsPayment.objects.get(pk=r_ship_pay.json()["id"])
    assert created_ship_pay.shipment_id == a["shipment"].pk
    assert created_ship_pay.deal_id is None
    assert created_ship_pay.tenant_id == a["tenant"].TenantID

    r_pay_patch = env["client"].patch(
        f"/api/logistics/payments/{env['draft_deal_payment_a'].pk}/",
        {"deal": a["deal"].pk, "bank_account": a["bank"].pk},
        format="json",
    )
    assert r_pay_patch.status_code == 200, r_pay_patch.content
    env["draft_deal_payment_a"].refresh_from_db()
    assert env["draft_deal_payment_a"].deal_id == a["deal"].pk
    assert env["draft_deal_payment_a"].bank_account_id == a["bank"].pk
    assert env["draft_deal_payment_a"].tenant_id == a["tenant"].TenantID

    r_deal_pay = env["client"].post(
        f"/api/logistics/deals/{a['deal'].pk}/payments/",
        {
            "bank_account": a["bank"].pk,
            "payment_number": 52,
            "title": "دفعة صفقة صالحة",
            "amount": "50.00",
            "transfer_date": "2026-06-15",
        },
        format="json",
    )
    assert r_deal_pay.status_code == 201, r_deal_pay.content

    r_upd_pay = env["client"].patch(
        f"/api/logistics/deals/{a['deal'].pk}/payments/{env['draft_deal_payment_a'].pk}/",
        {"bank_account": a["bank"].pk},
        format="json",
    )
    assert r_upd_pay.status_code == 200, r_upd_pay.content

    r_ship_patch = env["client"].patch(
        f"/api/logistics/shipments/{a['shipment'].pk}/",
        {
            "shipping_agent": a["agent"].pk,
            "vat_statement": a["vat_statement"].pk,
            "payments": [
                {
                    "id": env["draft_agent_payment_a"].pk,
                    "payment_number": env["draft_agent_payment_a"].payment_number,
                    "title": "دفعة وكيل صالحة",
                    "amount": "40.00",
                    "transfer_date": "2026-06-15",
                    "bank_account": a["bank"].pk,
                },
                {
                    "payment_number": 54,
                    "title": "دفعة وكيل جديدة صالحة",
                    "amount": "35.00",
                    "transfer_date": "2026-06-15",
                    "bank_account": a["bank"].pk,
                },
            ],
        },
        format="json",
    )
    assert r_ship_patch.status_code == 200, r_ship_patch.content
    created_nested_pay = LogisticsPayment.objects.get(
        shipment=a["shipment"], payment_number=54
    )
    assert created_nested_pay.bank_account_id == a["bank"].pk
    assert created_nested_pay.tenant_id == a["tenant"].TenantID

    r_cl = env["client"].post(
        "/api/logistics/clearances/",
        {
            "shipment": a["free_shipment"].pk,
            "customs_broker": a["broker"].pk,
            "vat_statement": a["vat_statement"].pk,
            "declaration_number": "CL-312A-OK",
            "clearance_date": "2026-06-15",
            "currency": env["ils"].CurrencyID,
        },
        format="json",
    )
    assert r_cl.status_code == 201, r_cl.content
