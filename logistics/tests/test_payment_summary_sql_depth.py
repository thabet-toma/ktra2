"""حارس عمق SQL: يمسك انفجار تعشيش التعبير قبل أن يسقط محلّل SQLite 3.45.1 في CI.

المحلّل في SQLite 3.45.1 ثابت المكدّس، بينما SQLite 3.49.1 على Windows ينمو مكدّسه
فلا تظهر المشكلة محلياً. قياسٌ فعلي على WSL (SQLite 3.45.1): استعلام القائمة قبل
الإصلاح بعمق 45-46 قوساً يسقط بـ `parser stack overflow`، بينما العمق 44 يُحلَّل.
السقف 30 يترك هامش 15 مستوى تحت عتبة السقوط المقاسة.
"""
from datetime import date
from decimal import Decimal

import pytest

from logistics.models import PurchaseInvoice
from logistics.services import annotate_purchase_invoice_payment_summary
from logistics.views.invoices import PurchaseInvoiceViewSet
from partners.models import Partner
from tenants.models import Currency, Tenant

pytestmark = pytest.mark.django_db

# أقصى عمق أقواس مسموح في SQL قائمة الفواتير المفلترة بحالة الدفع.
MAX_SQL_PAREN_DEPTH = 30
STATUSES = ("paid", "partially_paid", "unpaid", "overdue")


def _max_paren_depth(sql):
    current = peak = 0
    for ch in sql:
        if ch == "(":
            current += 1
            peak = max(peak, current)
        elif ch == ")":
            current -= 1
    assert current == 0, "unbalanced parentheses in SQL"
    return peak


@pytest.fixture
def intl_invoice():
    tenant = Tenant.objects.create(TenantID=991, CompanyName="SQL Depth")
    currency = Currency.objects.create(Code="SDC", Symbol="$", IsBaseCurrency=False)
    partner = Partner.objects.create(
        tenant=tenant, name="Depth Supplier", partner_type="Supplier",
    )
    return PurchaseInvoice.objects.create(
        tenant=tenant,
        partner=partner,
        currency=currency,
        invoice_number="PI-DEPTH-1",
        invoice_type=PurchaseInvoice.INVOICE_TYPE_INTERNATIONAL,
        grand_total=Decimal("100.00"),
        due_date=date(2020, 1, 1),
    )


@pytest.mark.parametrize("wanted", STATUSES)
def test_list_payment_status_sql_depth_below_sqlite_parser_limit(
    intl_invoice, monkeypatch, wanted,
):
    matched_ok = True

    def fake_display(inv):
        if not matched_ok:
            return {"payment_status": "__none__", "remaining_balance": Decimal("0.00")}
        return {"payment_status": wanted, "remaining_balance": Decimal("1.00")}

    monkeypatch.setattr(
        "logistics.domain.import_settlement.import_invoice_display_payment",
        fake_display,
    )
    for matched_ok in (True, False):
        qs = annotate_purchase_invoice_payment_summary(PurchaseInvoice.objects.all())
        filtered = PurchaseInvoiceViewSet._filter_payment_status(qs, wanted)
        sql, _params = filtered.query.sql_with_params()
        depth = _max_paren_depth(sql)
        assert depth <= MAX_SQL_PAREN_DEPTH, (
            f"payment_status={wanted} matched={matched_ok}: "
            f"SQL paren depth {depth} > {MAX_SQL_PAREN_DEPTH}"
        )
