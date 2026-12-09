"""SEC-308: فرض صلاحيات الكتابة الدقيقة على سندات القبض (تعديل/حذف/توزيع/فكّ توزيع)."""
from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from accounting.models import Account, JournalHeader
from accounting.services import create_fiscal_year
from partners.models import Partner
from sales.models import CustomerPayment, PaymentAllocation, SalesInvoice
from sales.services import post_customer_payment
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
    owner = User.objects.create_user(username="sec308-sales-owner", password="x")
    ils, _ = Currency.objects.get_or_create(
        Code="ILS", defaults={"Name": "شيكل", "Symbol": "₪", "IsBaseCurrency": True}
    )
    tenant = create_company("شركة صلاحيات المبيعات 308", owner)
    create_fiscal_year(tenant, 2026)

    ar = Account.objects.create(
        tenant=tenant, code="1101-S308", name="ذمم عملاء 308", account_type="Asset", is_active=True
    )
    cash = Account.objects.create(
        tenant=tenant, code="1000-S308", name="صندوق مبيعات 308", account_type="Asset", is_active=True
    )
    customer = Partner.objects.create(
        tenant=tenant, name="عميل 308", partner_type="Customer", linked_account=ar
    )
    invoice = SalesInvoice.objects.create(
        tenant=tenant,
        invoice_number="SI-308-1",
        customer=customer,
        currency=ils,
        invoice_date="2026-06-15",
        invoice_type=SalesInvoice.INVOICE_CREDIT,
        grand_total=Decimal("500.00"),
        status=SalesInvoice.STATUS_POSTED,
    )

    proc_user = _member(tenant, "sec308-sales-proc", "procurement")
    sales_user = _member(tenant, "sec308-sales-seller", "sales")
    acct_user = _member(tenant, "sec308-sales-acct", "accountant")

    return {
        "owner": owner,
        "tenant": tenant,
        "ils": ils,
        "cash": cash,
        "customer": customer,
        "invoice": invoice,
        "proc_client": _client(proc_user, tenant),
        "sales_client": _client(sales_user, tenant),
        "acct_client": _client(acct_user, tenant),
    }


def _payment(env, *, amount="300", posted=False):
    pay = CustomerPayment.objects.create(
        tenant=env["tenant"],
        partner=env["customer"],
        currency=env["ils"],
        exchange_rate=Decimal("1"),
        amount=Decimal(str(amount)),
        cash_or_bank_account=env["cash"],
        payment_date="2026-06-20",
        notes="ملاحظة قبض أصلية",
        is_posted=False,
    )
    if posted:
        post_customer_payment(pay, user=env["owner"])
        pay.refresh_from_db()
    return pay


def test_customer_payment_update_draft_and_posted_notes_permission(env):
    draft = _payment(env, amount="200", posted=False)

    deny = env["proc_client"].patch(
        f"/api/sales/payments/{draft.id}/",
        {"amount": "250", "notes": "تعديل مرفوض"},
        format="json",
    )
    assert deny.status_code == 403, deny.content
    draft.refresh_from_db()
    assert draft.amount == Decimal("200")
    assert draft.notes == "ملاحظة قبض أصلية"

    allow = env["sales_client"].patch(
        f"/api/sales/payments/{draft.id}/",
        {"amount": "250", "notes": "تعديل مسموح"},
        format="json",
    )
    assert allow.status_code == 200, allow.content
    draft.refresh_from_db()
    assert draft.amount == Decimal("250")
    assert draft.notes == "تعديل مسموح"

    posted = _payment(env, amount="300", posted=True)
    journal_before = JournalHeader.objects.get(
        reference_type="CUSTOMER_PAYMENT", reference_id=posted.id
    ).description

    deny_posted = env["proc_client"].patch(
        f"/api/sales/payments/{posted.id}/",
        {"notes": "ملاحظة مرفوضة على مرحل"},
        format="json",
    )
    assert deny_posted.status_code == 403, deny_posted.content
    posted.refresh_from_db()
    assert posted.notes == "ملاحظة قبض أصلية"
    assert (
        JournalHeader.objects.get(reference_type="CUSTOMER_PAYMENT", reference_id=posted.id).description
        == journal_before
    )

    allow_posted = env["sales_client"].patch(
        f"/api/sales/payments/{posted.id}/",
        {"notes": "ملاحظة مقبولة على مرحل"},
        format="json",
    )
    assert allow_posted.status_code == 200, allow_posted.content
    posted.refresh_from_db()
    assert posted.notes == "ملاحظة مقبولة على مرحل"


def test_customer_payment_destroy_permission(env):
    draft = _payment(env, amount="120", posted=False)

    deny_draft = env["proc_client"].delete(f"/api/sales/payments/{draft.id}/")
    assert deny_draft.status_code == 403, deny_draft.content
    assert CustomerPayment.objects.filter(pk=draft.id).exists()

    allow_draft = env["sales_client"].delete(f"/api/sales/payments/{draft.id}/")
    assert allow_draft.status_code == 204, allow_draft.content
    assert not CustomerPayment.objects.filter(pk=draft.id).exists()

    posted = _payment(env, amount="180", posted=True)

    # المشتريات لا يملك sales.payment.create أصلاً -> 403 قبل فحص الترحيل
    deny_posted_proc = env["proc_client"].delete(f"/api/sales/payments/{posted.id}/")
    assert deny_posted_proc.status_code == 403, deny_posted_proc.content
    assert "إنشاء سند قبض" in deny_posted_proc.json()["detail"]
    assert CustomerPayment.objects.filter(pk=posted.id, is_posted=True).exists()

    # المبيعات يملك create ولا يملك unpost -> 403 على المرحّل
    deny_posted_sales = env["sales_client"].delete(f"/api/sales/payments/{posted.id}/")
    assert deny_posted_sales.status_code == 403, deny_posted_sales.content
    assert "التراجع عن ترحيل سند قبض" in deny_posted_sales.json()["detail"]
    assert CustomerPayment.objects.filter(pk=posted.id, is_posted=True).exists()

    # المحاسب يملك create + unpost -> 204
    allow_posted_acct = env["acct_client"].delete(f"/api/sales/payments/{posted.id}/")
    assert allow_posted_acct.status_code == 204, allow_posted_acct.content
    assert not CustomerPayment.objects.filter(pk=posted.id).exists()


def test_customer_payment_allocate_and_deallocate_permission(env):
    pay = _payment(env, amount="300", posted=True)
    inv = env["invoice"]

    deny_alloc = env["proc_client"].post(
        f"/api/sales/payments/{pay.id}/allocate/",
        {"allocations": [{"invoice": inv.id, "amount": "200"}]},
        format="json",
    )
    assert deny_alloc.status_code == 403, deny_alloc.content
    assert PaymentAllocation.objects.filter(payment=pay).count() == 0

    allow_alloc = env["sales_client"].post(
        f"/api/sales/payments/{pay.id}/allocate/",
        {"allocations": [{"invoice": inv.id, "amount": "200"}]},
        format="json",
    )
    assert allow_alloc.status_code == 200, allow_alloc.content
    alloc = PaymentAllocation.objects.get(payment=pay, invoice=inv)

    deny_dealloc = env["proc_client"].post(
        f"/api/sales/payments/{pay.id}/deallocate/",
        {"allocation": alloc.id},
        format="json",
    )
    assert deny_dealloc.status_code == 403, deny_dealloc.content
    assert PaymentAllocation.objects.filter(pk=alloc.pk).exists()

    allow_dealloc = env["sales_client"].post(
        f"/api/sales/payments/{pay.id}/deallocate/",
        {"allocation": alloc.id},
        format="json",
    )
    assert allow_dealloc.status_code == 200, allow_dealloc.content
    assert not PaymentAllocation.objects.filter(pk=alloc.pk).exists()
