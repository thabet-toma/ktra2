"""SEC-310: فرض صلاحيات الكتابة والترحيل والدفع على وحدة الاستيراد والمرفقات."""
from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from accounting.models import Account, CashBoxLedgerAccount, JournalHeader
from accounting.services import create_fiscal_year
from core.access import PERMISSIONS
from core.models import SystemAttachment
from inventory.models import Product
from logistics.models import (
    LocalShipment,
    LocalShipmentPayment,
    LogisticsClearance,
    LogisticsClearanceLine,
    LogisticsClearancePayment,
    LogisticsDeal,
    LogisticsDealItem,
    LogisticsPayment,
    LogisticsShipment,
    LogisticsShipmentDeal,
)
from partners.models import Partner
from tenants.models import Currency, MemberPermission, UserCompanyMembership
from tenants.services import create_company

pytestmark = pytest.mark.django_db

PERM_LABELS = {entry["key"]: entry["label"] for entry in PERMISSIONS}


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
    owner = User.objects.create_user(username="sec310-log-owner", password="x")
    ils, _ = Currency.objects.get_or_create(
        Code="ILS", defaults={"Name": "شيكل", "Symbol": "₪", "IsBaseCurrency": True}
    )
    usd, _ = Currency.objects.get_or_create(
        Code="USD", defaults={"Name": "دولار", "Symbol": "$", "IsBaseCurrency": False}
    )
    tenant = create_company("شركة صلاحيات الاستيراد 310", owner)
    tenant.import_enabled = True
    tenant.save(update_fields=["import_enabled"])
    create_fiscal_year(tenant, 2026)

    ap = Account.objects.get(tenant=tenant, code="2101")
    expense = Account.objects.get(tenant=tenant, code="5302")
    cash = Account.objects.create(
        tenant=tenant, code="1000-L310", name="صندوق 310", account_type="Asset", is_active=True
    )
    cash_box = CashBoxLedgerAccount.objects.create(
        tenant=tenant,
        external_id="cb-310-ils",
        name="صندوق 310",
        currency_code="ILS",
        account=cash,
        is_default=True,
    )
    supplier = Partner.objects.create(
        tenant=tenant, name="مورد 310", partner_type="Supplier", linked_account=ap
    )
    agent = Partner.objects.create(
        tenant=tenant, name="وكيل شحن 310", partner_type="ShippingAgent", linked_account=ap
    )
    broker = Partner.objects.create(
        tenant=tenant, name="مخلص 310", partner_type="CustomsBroker", linked_account=ap
    )
    carrier = Partner.objects.create(
        tenant=tenant, name="ناقل 310", partner_type="LocalTransporter", linked_account=ap
    )
    product = Product.objects.create(
        tenant=tenant,
        sku="P310-1",
        name_ar="صنف 310",
        quantity_on_hand=Decimal("0"),
        avg_cost=Decimal("0"),
    )

    deal = LogisticsDeal.objects.create(
        tenant=tenant,
        ref_number="D-310-1",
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

    ready_deal = LogisticsDeal.objects.create(
        tenant=tenant,
        ref_number="D-310-RDY",
        partner=supplier,
        order_date="2026-06-02",
        total_amount=Decimal("500"),
        total_cbm=Decimal("2"),
        stage=LogisticsDeal.STAGE_READY_TO_SHIP,
    )
    LogisticsDealItem.objects.create(
        deal=ready_deal,
        product=product,
        quantity=Decimal("5"),
        unit_price=Decimal("100"),
    )

    deal_payment = LogisticsPayment.objects.create(
        deal=deal,
        payment_number=1,
        title="دفعة صفقة 1",
        amount=Decimal("100"),
        usd_to_ils=Decimal("3.6"),
        transfer_date="2026-06-15",
        status="Confirmed",
        is_posted=False,
    )
    jh_deal_pay = JournalHeader.objects.create(
        tenant=tenant,
        transaction_date="2026-06-15",
        reference_type="LOGISTICS_PAYMENT",
        reference_id=9901,
        description="قيد دفعة صفقة 310",
        is_posted=True,
    )
    posted_deal_payment = LogisticsPayment.objects.create(
        deal=deal,
        payment_number=2,
        title="دفعة صفقة مرحّلة",
        amount=Decimal("200"),
        usd_to_ils=Decimal("3.6"),
        transfer_date="2026-06-15",
        status="Confirmed",
        is_posted=True,
        journal=jh_deal_pay,
    )

    shipment = LogisticsShipment.objects.create(
        tenant=tenant,
        shipment_number="SH-310-1",
        shipment_name="شحنة 310",
        shipping_agent=agent,
        chargeable_unit=LogisticsShipment.CHARGEABLE_CBM,
        freight_rate=Decimal("10"),
        total_shipping_cost_usd=Decimal("50"),
        departure_date="2026-06-15",
    )
    LogisticsShipmentDeal.objects.create(shipment=shipment, deal=deal)

    free_shipment = LogisticsShipment.objects.create(
        tenant=tenant,
        shipment_number="SH-310-FREE",
        shipment_name="شحنة حرة 310",
        shipping_agent=agent,
        chargeable_unit=LogisticsShipment.CHARGEABLE_CBM,
    )

    agent_payment = LogisticsPayment.objects.create(
        shipment=shipment,
        deal=None,
        payment_number=1,
        title="دفعة وكيل 1",
        amount=Decimal("50"),
        usd_to_ils=Decimal("3.6"),
        transfer_date="2026-06-15",
        status="Confirmed",
        is_posted=False,
    )
    jh_agent_pay = JournalHeader.objects.create(
        tenant=tenant,
        transaction_date="2026-06-15",
        reference_type="LOGISTICS_PAYMENT",
        reference_id=9902,
        description="قيد دفعة وكيل 310",
        is_posted=True,
    )
    posted_agent_payment = LogisticsPayment.objects.create(
        shipment=shipment,
        deal=None,
        payment_number=2,
        title="دفعة وكيل مرحّلة",
        amount=Decimal("50"),
        usd_to_ils=Decimal("3.6"),
        transfer_date="2026-06-15",
        status="Confirmed",
        is_posted=True,
        journal=jh_agent_pay,
    )

    clearance = LogisticsClearance.objects.create(
        tenant=tenant,
        shipment=shipment,
        customs_broker=broker,
        declaration_number="CL-310-1",
        clearance_date="2026-06-15",
        currency=ils,
    )
    LogisticsClearanceLine.objects.create(
        clearance=clearance,
        seq=1,
        line_type="broker_commission",
        account=expense,
        description="عمولة مخلص",
        debit=Decimal("300"),
        credit=Decimal("0"),
    )
    jh_cl_pay = JournalHeader.objects.create(
        tenant=tenant,
        transaction_date="2026-06-15",
        reference_type="CLEARANCE_PAYMENT",
        reference_id=9903,
        description="قيد دفعة تخليص 310",
        is_posted=True,
    )
    clearance_payment = LogisticsClearancePayment.objects.create(
        tenant=tenant,
        clearance=clearance,
        customs_broker=broker,
        amount=Decimal("100"),
        currency=ils,
        exchange_rate=Decimal("1"),
        payment_date="2026-06-15",
        cash_box_external_id=cash_box.external_id,
        is_posted=True,
        journal=jh_cl_pay,
    )

    local = LocalShipment.objects.create(
        tenant=tenant,
        shipment=shipment,
        clearance=clearance,
        carrier=carrier,
        amount=Decimal("300"),
        currency=ils,
        exchange_rate=Decimal("1"),
        status="delivered",
    )
    jh_loc_pay = JournalHeader.objects.create(
        tenant=tenant,
        transaction_date="2026-06-15",
        reference_type="LOCAL_SHIPMENT_PAYMENT",
        reference_id=9904,
        description="قيد دفعة نقل 310",
        is_posted=True,
    )
    local_payment = LocalShipmentPayment.objects.create(
        tenant=tenant,
        local_shipment=local,
        amount=Decimal("100"),
        currency=ils,
        exchange_rate=Decimal("1"),
        payment_date="2026-06-15",
        cash_box_external_id=cash_box.external_id,
        is_posted=True,
        journal=jh_loc_pay,
    )

    ship_att = SystemAttachment.objects.create(
        tenant=tenant,
        related_table="logistics_shipments",
        related_id=shipment.pk,
        file_path="https://example.com/ship-310.pdf",
        file_type="PDF",
    )
    cl_att = SystemAttachment.objects.create(
        tenant=tenant,
        related_table="logistics_clearance",
        related_id=clearance.pk,
        file_path="https://example.com/cl-310.pdf",
        file_type="PDF",
    )
    loc_att = SystemAttachment.objects.create(
        tenant=tenant,
        related_table="logistics_local_shipments",
        related_id=local.pk,
        file_path="https://example.com/loc-310.pdf",
        file_type="PDF",
    )

    sales_user = _member(tenant, "sec310-sales", "sales")
    proc_user = _member(tenant, "sec310-proc", "procurement")
    acct_user = _member(tenant, "sec310-acct", "accountant")

    return {
        "owner": owner,
        "tenant": tenant,
        "ils": ils,
        "usd": usd,
        "cash": cash,
        "cash_box": cash_box,
        "supplier": supplier,
        "agent": agent,
        "broker": broker,
        "carrier": carrier,
        "product": product,
        "deal": deal,
        "ready_deal": ready_deal,
        "deal_payment": deal_payment,
        "posted_deal_payment": posted_deal_payment,
        "shipment": shipment,
        "free_shipment": free_shipment,
        "agent_payment": agent_payment,
        "posted_agent_payment": posted_agent_payment,
        "clearance": clearance,
        "clearance_payment": clearance_payment,
        "local": local,
        "local_payment": local_payment,
        "ship_att": ship_att,
        "cl_att": cl_att,
        "loc_att": loc_att,
        "sales_user": sales_user,
        "proc_user": proc_user,
        "acct_user": acct_user,
        "sales_client": _client(sales_user, tenant),
        "proc_client": _client(proc_user, tenant),
        "acct_client": _client(acct_user, tenant),
        "owner_client": _client(owner, tenant),
    }


def _build_cases(env):
    deal = env["deal"]
    ready_deal = env["ready_deal"]
    deal_pay = env["deal_payment"]
    posted_deal_pay = env["posted_deal_payment"]
    shipment = env["shipment"]
    free_shipment = env["free_shipment"]
    agent_pay = env["agent_payment"]
    posted_agent_pay = env["posted_agent_payment"]
    clearance = env["clearance"]
    cl_pay = env["clearance_payment"]
    local = env["local"]
    loc_pay = env["local_payment"]
    ils = env["ils"]
    cash = env["cash"]
    box_ext = env["cash_box"].external_id

    return {
        # ── deals.py : LogisticsDealViewSet ──
        "deal_create": (
            "post",
            "/api/logistics/deals/",
            {
                "partner": env["supplier"].pk,
                "order_date": "2026-06-15",
                "items": [{"product": env["product"].pk, "quantity": "2", "unit_price": "50"}],
            },
            "import.deal.manage",
            "procurement",
        ),
        "deal_update": (
            "patch",
            f"/api/logistics/deals/{deal.pk}/",
            {"notes": "تحديث صفقة"},
            "import.deal.manage",
            "procurement",
        ),
        "deal_destroy": (
            "delete",
            f"/api/logistics/deals/{deal.pk}/",
            None,
            "import.deal.manage",
            "procurement",
        ),
        "deal_add_item": (
            "post",
            f"/api/logistics/deals/{deal.pk}/add_item/",
            {"product": env["product"].pk, "quantity": "1", "unit_price": "40"},
            "import.deal.manage",
            "procurement",
        ),
        "deal_create_payment": (
            "post",
            f"/api/logistics/deals/{deal.pk}/payments/",
            {"payment_number": 5, "title": "دفعة جديدة", "amount": "50", "transfer_date": "2026-06-15"},
            "import.deal.manage",
            "procurement",
        ),
        "deal_update_payment": (
            "patch",
            f"/api/logistics/deals/{deal.pk}/payments/{deal_pay.pk}/",
            {"notes": "ملاحظة محدثة"},
            "import.deal.manage",
            "procurement",
        ),
        "deal_remove_payment": (
            "post",
            f"/api/logistics/deals/{deal.pk}/remove_payment/{deal_pay.pk}/",
            {},
            "import.deal.manage",
            "procurement",
        ),
        "deal_post_payment": (
            "post",
            f"/api/logistics/deals/{deal.pk}/post_payment/{deal_pay.pk}/",
            {"bank_account_id": cash.pk},
            "purchase.payment.post",
            "accountant",
        ),
        "deal_link_payment_journal": (
            "post",
            f"/api/logistics/deals/{deal.pk}/link_payment_journal/{deal_pay.pk}/",
            {"journal_id": 999999},
            "purchase.payment.post",
            "accountant",
        ),
        # ── deals.py : LogisticsPaymentViewSet ──
        "payment_create_deal": (
            "post",
            "/api/logistics/payments/",
            {
                "deal": deal.pk,
                "payment_number": 11,
                "title": "دفعة صفقة عبر payments",
                "amount": "80",
                "transfer_date": "2026-06-15",
            },
            "import.deal.manage",
            "procurement",
        ),
        "payment_update_draft_deal": (
            "patch",
            f"/api/logistics/payments/{deal_pay.pk}/",
            {"notes": "تحديث دفعة صفقة"},
            "import.deal.manage",
            "procurement",
        ),
        "payment_update_posted_deal": (
            "patch",
            f"/api/logistics/payments/{posted_deal_pay.pk}/",
            {"notes": "نص دفعة صفقة مرحّلة"},
            "import.deal.manage",
            "procurement",
        ),
        "payment_destroy_deal": (
            "delete",
            f"/api/logistics/payments/{deal_pay.pk}/",
            None,
            "import.deal.manage",
            "procurement",
        ),
        "payment_create_agent": (
            "post",
            "/api/logistics/payments/",
            {
                "shipment": shipment.pk,
                "payment_number": 12,
                "title": "دفعة وكيل عبر payments",
                "amount": "60",
                "transfer_date": "2026-06-15",
            },
            "import.shipment.manage",
            "procurement",
        ),
        "payment_update_draft_agent": (
            "patch",
            f"/api/logistics/payments/{agent_pay.pk}/",
            {"notes": "تحديث دفعة وكيل"},
            "import.shipment.manage",
            "procurement",
        ),
        "payment_update_posted_agent": (
            "patch",
            f"/api/logistics/payments/{posted_agent_pay.pk}/",
            {"notes": "نص دفعة وكيل مرحّلة"},
            "import.shipment.manage",
            "procurement",
        ),
        "payment_destroy_agent": (
            "delete",
            f"/api/logistics/payments/{agent_pay.pk}/",
            None,
            "import.shipment.manage",
            "procurement",
        ),
        # ── shipments.py : LogisticsShipmentViewSet ──
        "shipment_create": (
            "post",
            "/api/logistics/shipments/",
            {"shipment_name": "شحنة اختبار 310", "chargeable_unit": "cbm"},
            "import.shipment.manage",
            "procurement",
        ),
        "shipment_update": (
            "patch",
            f"/api/logistics/shipments/{shipment.pk}/",
            {"notes": "تحديث شحنة"},
            "import.shipment.manage",
            "procurement",
        ),
        "shipment_destroy": (
            "delete",
            f"/api/logistics/shipments/{shipment.pk}/",
            None,
            "import.shipment.manage",
            "procurement",
        ),
        "shipment_create_from_deals": (
            "post",
            "/api/logistics/shipments/create-from-deals/",
            {"deal_ids": [ready_deal.pk], "chargeable_unit": "cbm", "freight_rate": "5"},
            "import.shipment.manage",
            "procurement",
        ),
        "shipment_set_freight": (
            "patch",
            f"/api/logistics/shipments/{shipment.pk}/freight/",
            {"chargeable_unit": "cbm", "freight_rate": "12"},
            "import.shipment.manage",
            "procurement",
        ),
        "shipment_recalculate_distribution": (
            "post",
            f"/api/logistics/shipments/{shipment.pk}/recalculate-distribution/",
            {},
            "import.shipment.manage",
            "procurement",
        ),
        "shipment_add_deal": (
            "post",
            f"/api/logistics/shipments/{shipment.pk}/add_deal/",
            {"deal_id": ready_deal.pk},
            "import.shipment.manage",
            "procurement",
        ),
        "shipment_remove_deal": (
            "post",
            f"/api/logistics/shipments/{shipment.pk}/remove_deal/",
            {"deal_id": deal.pk},
            "import.shipment.manage",
            "procurement",
        ),
        "shipment_attach_post": (
            "post",
            f"/api/logistics/shipments/{shipment.pk}/attachments/",
            {"url": "https://example.com/new-ship.pdf"},
            "import.shipment.manage",
            "procurement",
        ),
        "shipment_attach_delete": (
            "delete",
            f"/api/logistics/shipments/{shipment.pk}/attachments/{env['ship_att'].pk}/",
            None,
            "import.shipment.manage",
            "procurement",
        ),
        "shipment_post_agent_payment": (
            "post",
            f"/api/logistics/shipments/{shipment.pk}/post_agent_payment/{agent_pay.pk}/",
            {"bank_account_id": cash.pk},
            "purchase.payment.post",
            "accountant",
        ),
        "shipment_link_agent_payment_journal": (
            "post",
            f"/api/logistics/shipments/{shipment.pk}/link_agent_payment_journal/{agent_pay.pk}/",
            {"journal_id": 999999},
            "purchase.payment.post",
            "accountant",
        ),
        "shipment_pay_agent_from_cashbox": (
            "post",
            f"/api/logistics/shipments/{shipment.pk}/pay_agent_from_cashbox/",
            {"amount": "50", "usd_to_ils": "3.6", "cash_box_external_id": box_ext},
            "purchase.payment.create",
            "accountant",
        ),
        "shipment_post_to_accounting": (
            "post",
            f"/api/logistics/shipments/{shipment.pk}/post_to_accounting/",
            {"shipping_cost": "100"},
            "purchase.invoice.post",
            "accountant",
        ),
        "shipment_post_freight_accrual": (
            "post",
            f"/api/logistics/shipments/{shipment.pk}/post-freight-accrual/",
            {"freight_exchange_rate": "3.6"},
            "purchase.invoice.post",
            "accountant",
        ),
        # ── clearance.py : LogisticsClearanceViewSet ──
        "clearance_create": (
            "post",
            "/api/logistics/clearances/",
            {
                "shipment": free_shipment.pk,
                "customs_broker": env["broker"].pk,
                "declaration_number": "CL-310-NEW",
                "clearance_date": "2026-06-15",
                "currency": ils.CurrencyID,
            },
            "import.shipment.manage",
            "procurement",
        ),
        "clearance_update": (
            "patch",
            f"/api/logistics/clearances/{clearance.pk}/",
            {"notes": "تحديث تخليص"},
            "import.shipment.manage",
            "procurement",
        ),
        "clearance_destroy": (
            "delete",
            f"/api/logistics/clearances/{clearance.pk}/",
            None,
            "import.shipment.manage",
            "procurement",
        ),
        "clearance_update_payment_text": (
            "patch",
            f"/api/logistics/clearances/{clearance.pk}/payments/{cl_pay.pk}/",
            {"notes": "ملاحظة دفعة تخليص"},
            "import.shipment.manage",
            "procurement",
        ),
        "clearance_attach_post": (
            "post",
            f"/api/logistics/clearances/{clearance.pk}/attachments/",
            {"url": "https://example.com/new-cl.pdf"},
            "import.shipment.manage",
            "procurement",
        ),
        "clearance_attach_delete": (
            "delete",
            f"/api/logistics/clearances/{clearance.pk}/attachments/{env['cl_att'].pk}/",
            None,
            "import.shipment.manage",
            "procurement",
        ),
        "clearance_post_to_accounting": (
            "post",
            f"/api/logistics/clearances/{clearance.pk}/post-to-accounting/",
            {},
            "purchase.invoice.post",
            "accountant",
        ),
        "clearance_pay_from_cashbox": (
            "post",
            f"/api/logistics/clearances/{clearance.pk}/pay_from_cashbox/",
            {"amount": "50", "cash_box_external_id": box_ext},
            "purchase.payment.create",
            "accountant",
        ),
        # ── transport.py : LocalShipmentViewSet ──
        "local_create": (
            "post",
            "/api/logistics/local-shipments/",
            {
                "carrier": env["carrier"].pk,
                "amount": "250",
                "currency": ils.CurrencyID,
                "exchange_rate": "1",
            },
            "import.shipment.manage",
            "procurement",
        ),
        "local_update": (
            "patch",
            f"/api/logistics/local-shipments/{local.pk}/",
            {"notes": "تحديث نقل محلي"},
            "import.shipment.manage",
            "procurement",
        ),
        "local_destroy": (
            "delete",
            f"/api/logistics/local-shipments/{local.pk}/",
            None,
            "import.shipment.manage",
            "procurement",
        ),
        "local_update_payment_text": (
            "patch",
            f"/api/logistics/local-shipments/{local.pk}/payments/{loc_pay.pk}/",
            {"notes": "ملاحظة دفعة نقل"},
            "import.shipment.manage",
            "procurement",
        ),
        "local_attach_post": (
            "post",
            f"/api/logistics/local-shipments/{local.pk}/attachments/",
            {"url": "https://example.com/new-loc.pdf"},
            "import.shipment.manage",
            "procurement",
        ),
        "local_attach_delete": (
            "delete",
            f"/api/logistics/local-shipments/{local.pk}/attachments/{env['loc_att'].pk}/",
            None,
            "import.shipment.manage",
            "procurement",
        ),
        "local_post_to_accounting": (
            "post",
            f"/api/logistics/local-shipments/{local.pk}/post-to-accounting/",
            {},
            "purchase.invoice.post",
            "accountant",
        ),
        "local_pay_from_cashbox": (
            "post",
            f"/api/logistics/local-shipments/{local.pk}/pay_from_cashbox/",
            {"amount": "50", "cash_box_external_id": box_ext},
            "purchase.payment.create",
            "accountant",
        ),
    }


ALL_CASE_KEYS = [
    "deal_create",
    "deal_update",
    "deal_destroy",
    "deal_add_item",
    "deal_create_payment",
    "deal_update_payment",
    "deal_remove_payment",
    "deal_post_payment",
    "deal_link_payment_journal",
    "payment_create_deal",
    "payment_update_draft_deal",
    "payment_update_posted_deal",
    "payment_destroy_deal",
    "payment_create_agent",
    "payment_update_draft_agent",
    "payment_update_posted_agent",
    "payment_destroy_agent",
    "shipment_create",
    "shipment_update",
    "shipment_destroy",
    "shipment_create_from_deals",
    "shipment_set_freight",
    "shipment_recalculate_distribution",
    "shipment_add_deal",
    "shipment_remove_deal",
    "shipment_attach_post",
    "shipment_attach_delete",
    "shipment_post_agent_payment",
    "shipment_link_agent_payment_journal",
    "shipment_pay_agent_from_cashbox",
    "shipment_post_to_accounting",
    "shipment_post_freight_accrual",
    "clearance_create",
    "clearance_update",
    "clearance_destroy",
    "clearance_update_payment_text",
    "clearance_attach_post",
    "clearance_attach_delete",
    "clearance_post_to_accounting",
    "clearance_pay_from_cashbox",
    "local_create",
    "local_update",
    "local_destroy",
    "local_update_payment_text",
    "local_attach_post",
    "local_attach_delete",
    "local_post_to_accounting",
    "local_pay_from_cashbox",
]


def _call(client, method, url, payload):
    fn = getattr(client, method)
    if payload is None:
        return fn(url)
    return fn(url, payload, format="json")


@pytest.mark.parametrize("case_key", ALL_CASE_KEYS)
def test_sales_denied_parametrized(env, case_key):
    method, url, payload, expected_perm, _allowed_role = _build_cases(env)[case_key]
    res = _call(env["sales_client"], method, url, payload)
    assert res.status_code == 403, f"{case_key}: expected 403, got {res.status_code} ({res.content})"
    assert PERM_LABELS[expected_perm] in res.json()["detail"]


def test_denied_writes_have_no_side_effects(env):
    cases = _build_cases(env)
    deals_before = LogisticsDeal.objects.filter(tenant=env["tenant"]).count()
    shipments_before = LogisticsShipment.objects.filter(tenant=env["tenant"]).count()
    clearances_before = LogisticsClearance.objects.filter(tenant=env["tenant"]).count()
    locals_before = LocalShipment.objects.filter(tenant=env["tenant"]).count()
    payments_before = LogisticsPayment.objects.count()
    journals_before = JournalHeader.objects.filter(tenant=env["tenant"]).count()

    for key in (
        "deal_create",
        "shipment_create",
        "clearance_create",
        "local_create",
        "deal_create_payment",
        "deal_destroy",
        "shipment_destroy",
        "clearance_pay_from_cashbox",
        "shipment_pay_agent_from_cashbox",
    ):
        method, url, payload, expected_perm, _ = cases[key]
        res = _call(env["sales_client"], method, url, payload)
        assert res.status_code == 403, f"{key}: {res.status_code} {res.content}"
        assert PERM_LABELS[expected_perm] in res.json()["detail"]

    assert LogisticsDeal.objects.filter(tenant=env["tenant"]).count() == deals_before
    assert LogisticsShipment.objects.filter(tenant=env["tenant"]).count() == shipments_before
    assert LogisticsClearance.objects.filter(tenant=env["tenant"]).count() == clearances_before
    assert LocalShipment.objects.filter(tenant=env["tenant"]).count() == locals_before
    assert LogisticsPayment.objects.count() == payments_before
    assert JournalHeader.objects.filter(tenant=env["tenant"]).count() == journals_before
    assert LogisticsDeal.objects.filter(pk=env["deal"].pk).exists()
    assert LogisticsShipment.objects.filter(pk=env["shipment"].pk).exists()


def test_denied_updates_leave_state_unchanged(env):
    cases = _build_cases(env)
    shipment = env["shipment"]
    deal = env["deal"]
    ready_deal = env["ready_deal"]
    deal_pay = env["deal_payment"]
    clearance = env["clearance"]
    local = env["local"]
    tenant = env["tenant"]

    freight_rate_before = shipment.freight_rate
    total_freight_before = shipment.total_shipping_cost_usd
    deal_pay_notes_before = deal_pay.notes
    links_before = LogisticsShipmentDeal.objects.filter(shipment=shipment).count()
    cl_payments_before = LogisticsClearancePayment.objects.filter(tenant=tenant).count()
    loc_payments_before = LocalShipmentPayment.objects.filter(tenant=tenant).count()
    journals_before = JournalHeader.objects.filter(tenant=tenant).count()
    cl_atts_before = SystemAttachment.objects.filter(
        tenant=tenant, related_table="logistics_clearance", related_id=clearance.pk
    ).count()
    loc_atts_before = SystemAttachment.objects.filter(
        tenant=tenant, related_table="logistics_local_shipments", related_id=local.pk
    ).count()

    for key in (
        "shipment_set_freight",
        "shipment_add_deal",
        "shipment_remove_deal",
        "deal_update_payment",
        "deal_remove_payment",
        "clearance_pay_from_cashbox",
        "local_pay_from_cashbox",
        "clearance_attach_post",
        "clearance_attach_delete",
        "local_attach_post",
        "local_attach_delete",
    ):
        method, url, payload, expected_perm, _ = cases[key]
        res = _call(env["sales_client"], method, url, payload)
        assert res.status_code == 403, f"{key}: {res.status_code} {res.content}"
        assert PERM_LABELS[expected_perm] in res.json()["detail"]

    shipment.refresh_from_db()
    assert shipment.freight_rate == freight_rate_before
    assert shipment.total_shipping_cost_usd == total_freight_before
    assert LogisticsShipmentDeal.objects.filter(shipment=shipment).count() == links_before
    assert not LogisticsShipmentDeal.objects.filter(shipment=shipment, deal=ready_deal).exists()
    assert LogisticsShipmentDeal.objects.filter(shipment=shipment, deal=deal).exists()

    deal_pay.refresh_from_db()
    assert deal_pay.notes == deal_pay_notes_before
    assert LogisticsPayment.objects.filter(pk=deal_pay.pk).exists()

    assert LogisticsClearancePayment.objects.filter(tenant=tenant).count() == cl_payments_before
    assert LocalShipmentPayment.objects.filter(tenant=tenant).count() == loc_payments_before
    assert JournalHeader.objects.filter(tenant=tenant).count() == journals_before

    assert SystemAttachment.objects.filter(
        tenant=tenant, related_table="logistics_clearance", related_id=clearance.pk
    ).count() == cl_atts_before
    assert SystemAttachment.objects.filter(pk=env["cl_att"].pk).exists()
    assert SystemAttachment.objects.filter(
        tenant=tenant, related_table="logistics_local_shipments", related_id=local.pk
    ).count() == loc_atts_before
    assert SystemAttachment.objects.filter(pk=env["loc_att"].pk).exists()


@pytest.mark.parametrize("case_key", ALL_CASE_KEYS)
def test_intended_role_allowed_parametrized(env, case_key):
    method, url, payload, _expected_perm, allowed_role = _build_cases(env)[case_key]
    client = env["proc_client"] if allowed_role == "procurement" else env["acct_client"]
    res = _call(client, method, url, payload)
    assert res.status_code != 403, f"{case_key} ({allowed_role}): unexpected 403 ({res.content})"


def test_stacked_pay_from_cashbox_checks_second_perm_post(env):
    membership = UserCompanyMembership.objects.get(
        user=env["acct_user"], tenant=env["tenant"]
    )
    MemberPermission.objects.create(
        membership=membership, permission_key="purchase.payment.post", allowed=False
    )
    box_ext = env["cash_box"].external_id
    for url, payload in (
        (
            f"/api/logistics/shipments/{env['shipment'].pk}/pay_agent_from_cashbox/",
            {"amount": "50", "usd_to_ils": "3.6", "cash_box_external_id": box_ext},
        ),
        (
            f"/api/logistics/clearances/{env['clearance'].pk}/pay_from_cashbox/",
            {"amount": "50", "cash_box_external_id": box_ext},
        ),
        (
            f"/api/logistics/local-shipments/{env['local'].pk}/pay_from_cashbox/",
            {"amount": "50", "cash_box_external_id": box_ext},
        ),
    ):
        res = env["acct_client"].post(url, payload, format="json")
        assert res.status_code == 403, f"{url}: {res.status_code} {res.content}"
        assert PERM_LABELS["purchase.payment.post"] in res.json()["detail"]


def test_procurement_full_create_returns_201_and_persists(env):
    deals_before = LogisticsDeal.objects.filter(tenant=env["tenant"]).count()
    r_deal = env["proc_client"].post(
        "/api/logistics/deals/",
        {
            "partner": env["supplier"].pk,
            "order_date": "2026-06-20",
            "items": [{"product": env["product"].pk, "quantity": "3", "unit_price": "80"}],
        },
        format="json",
    )
    assert r_deal.status_code == 201, r_deal.content
    assert LogisticsDeal.objects.filter(tenant=env["tenant"]).count() == deals_before + 1
    assert LogisticsDeal.objects.filter(pk=r_deal.json()["id"]).exists()

    shipments_before = LogisticsShipment.objects.filter(tenant=env["tenant"]).count()
    r_ship = env["proc_client"].post(
        "/api/logistics/shipments/",
        {"shipment_name": "شحنة كاملة 310", "chargeable_unit": "cbm"},
        format="json",
    )
    assert r_ship.status_code == 201, r_ship.content
    assert LogisticsShipment.objects.filter(tenant=env["tenant"]).count() == shipments_before + 1
    assert LogisticsShipment.objects.filter(pk=r_ship.json()["id"]).exists()

    clearances_before = LogisticsClearance.objects.filter(tenant=env["tenant"]).count()
    r_cl = env["proc_client"].post(
        "/api/logistics/clearances/",
        {
            "shipment": env["free_shipment"].pk,
            "customs_broker": env["broker"].pk,
            "declaration_number": "CL-310-201",
            "clearance_date": "2026-06-20",
            "currency": env["ils"].CurrencyID,
        },
        format="json",
    )
    assert r_cl.status_code == 201, r_cl.content
    assert LogisticsClearance.objects.filter(tenant=env["tenant"]).count() == clearances_before + 1
    assert LogisticsClearance.objects.filter(pk=r_cl.json()["id"]).exists()

    locals_before = LocalShipment.objects.filter(tenant=env["tenant"]).count()
    r_loc = env["proc_client"].post(
        "/api/logistics/local-shipments/",
        {
            "carrier": env["carrier"].pk,
            "amount": "450",
            "currency": env["ils"].CurrencyID,
            "exchange_rate": "1",
        },
        format="json",
    )
    assert r_loc.status_code == 201, r_loc.content
    assert LocalShipment.objects.filter(tenant=env["tenant"]).count() == locals_before + 1
    assert LocalShipment.objects.filter(pk=r_loc.json()["id"]).exists()


def test_accountant_denied_document_writes(env):
    r_deal = env["acct_client"].post(
        "/api/logistics/deals/",
        {
            "partner": env["supplier"].pk,
            "order_date": "2026-06-20",
            "items": [{"product": env["product"].pk, "quantity": "1", "unit_price": "50"}],
        },
        format="json",
    )
    assert r_deal.status_code == 403, r_deal.content
    assert PERM_LABELS["import.deal.manage"] in r_deal.json()["detail"]

    r_ship = env["acct_client"].post(
        "/api/logistics/shipments/",
        {"shipment_name": "شحنة مرفوضة للمحاسب", "chargeable_unit": "cbm"},
        format="json",
    )
    assert r_ship.status_code == 403, r_ship.content
    assert PERM_LABELS["import.shipment.manage"] in r_ship.json()["detail"]


def test_member_override_deny_blocks_procurement_on_deal_create(env):
    membership = UserCompanyMembership.objects.get(
        user=env["proc_user"], tenant=env["tenant"]
    )
    MemberPermission.objects.create(
        membership=membership, permission_key="import.deal.manage", allowed=False
    )
    res = env["proc_client"].post(
        "/api/logistics/deals/",
        {
            "partner": env["supplier"].pk,
            "order_date": "2026-06-20",
            "items": [{"product": env["product"].pk, "quantity": "1", "unit_price": "50"}],
        },
        format="json",
    )
    assert res.status_code == 403, res.content
    assert PERM_LABELS["import.deal.manage"] in res.json()["detail"]


def test_shipment_attachments_permissions(env):
    shipment = env["shipment"]
    att = env["ship_att"]
    att_before = SystemAttachment.objects.filter(
        tenant=env["tenant"], related_table="logistics_shipments", related_id=shipment.pk
    ).count()

    deny_post = env["sales_client"].post(
        f"/api/logistics/shipments/{shipment.pk}/attachments/",
        {"url": "https://example.com/sales-deny.pdf"},
        format="json",
    )
    assert deny_post.status_code == 403, deny_post.content
    assert PERM_LABELS["import.shipment.manage"] in deny_post.json()["detail"]

    deny_del = env["sales_client"].delete(
        f"/api/logistics/shipments/{shipment.pk}/attachments/{att.pk}/"
    )
    assert deny_del.status_code == 403, deny_del.content
    assert PERM_LABELS["import.shipment.manage"] in deny_del.json()["detail"]

    assert SystemAttachment.objects.filter(
        tenant=env["tenant"], related_table="logistics_shipments", related_id=shipment.pk
    ).count() == att_before
    assert SystemAttachment.objects.filter(pk=att.pk).exists()

    allow_get = env["sales_client"].get(
        f"/api/logistics/shipments/{shipment.pk}/attachments/"
    )
    assert allow_get.status_code == 200, allow_get.content

    allow_post = env["proc_client"].post(
        f"/api/logistics/shipments/{shipment.pk}/attachments/",
        {"url": "https://example.com/proc-ok.pdf"},
        format="json",
    )
    assert allow_post.status_code == 201, allow_post.content
    assert SystemAttachment.objects.filter(
        tenant=env["tenant"], related_table="logistics_shipments", related_id=shipment.pk
    ).count() == att_before + 1


def test_logistics_payment_viewset_agent_payment_follows_parent_perm(env):
    membership = UserCompanyMembership.objects.get(
        user=env["proc_user"], tenant=env["tenant"]
    )
    MemberPermission.objects.create(
        membership=membership, permission_key="import.shipment.manage", allowed=False
    )
    res = env["proc_client"].patch(
        f"/api/logistics/payments/{env['agent_payment'].pk}/",
        {"notes": "ممنوع بلا صلاحية الشحنة"},
        format="json",
    )
    assert res.status_code == 403, res.content
    assert PERM_LABELS["import.shipment.manage"] in res.json()["detail"]


def test_payment_update_cannot_move_agent_payment_to_deal_without_deal_perm(env):
    membership = UserCompanyMembership.objects.get(
        user=env["proc_user"], tenant=env["tenant"]
    )
    MemberPermission.objects.create(
        membership=membership, permission_key="import.deal.manage", allowed=False
    )
    agent_pay = env["agent_payment"]
    res = env["proc_client"].patch(
        f"/api/logistics/payments/{agent_pay.pk}/",
        {"deal": env["deal"].pk},
        format="json",
    )
    assert res.status_code == 403, res.content
    assert PERM_LABELS["import.deal.manage"] in res.json()["detail"]
    agent_pay.refresh_from_db()
    assert agent_pay.deal_id is None


def test_payment_update_cannot_move_deal_payment_to_shipment_without_shipment_perm(env):
    membership = UserCompanyMembership.objects.get(
        user=env["proc_user"], tenant=env["tenant"]
    )
    MemberPermission.objects.create(
        membership=membership, permission_key="import.shipment.manage", allowed=False
    )
    deal_pay = env["deal_payment"]
    res = env["proc_client"].patch(
        f"/api/logistics/payments/{deal_pay.pk}/",
        {"deal": None, "shipment": env["shipment"].pk},
        format="json",
    )
    assert res.status_code == 403, res.content
    assert PERM_LABELS["import.shipment.manage"] in res.json()["detail"]
    deal_pay.refresh_from_db()
    assert deal_pay.deal_id == env["deal"].pk
