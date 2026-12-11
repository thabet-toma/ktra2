"""PRET-M6b2-RETURN-MODE-HINT — `return_mode` في `returnable-lines` يطابق ما يُنشئه المرتجع فعلاً."""
from decimal import Decimal

import pytest

from accounting.models import Account
from inventory.models import Product
from logistics.models import PurchaseInvoice, PurchaseInvoiceItem
from logistics.services import (
    GR_IR_ACCOUNT_CODE,
    create_purchase_return,
    returnable_lines_for_invoice,
)
from logistics.tests.test_goods_returns import _create_and_post_invoice, _setup_company
from logistics.tests.test_purchase_return_split_m3a import (
    _api_client,
    _setup_international_invoice,
)

pytestmark = pytest.mark.django_db


def _post_local_two_item_invoice(env, *, number: str):
    """فاتورة محلية ببندَي بضاعة مرحّلة عبر GR/IR، ثم يُعلَّم الثاني «قبل GR/IR».

    العلامة تحاكي فاتورةً قديمة رُحّلت قبل وسيط الاستلام: `posted_account` غير 2110
    بلا `expense_account` — وهي الحالة التي يعيدها `_create_invoice_mode_return` للقديم.
    """
    q = Decimal("4")
    p = Decimal("100")
    subtotal = (q * p).quantize(Decimal("0.01"))
    product2 = Product.objects.create(
        tenant=env["tenant"], sku=f"PRE-{number}", name_ar=f"صنف قديم {number}",
        quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"),
    )
    inv = PurchaseInvoice.objects.create(
        tenant=env["tenant"], invoice_number=number,
        partner=env["supplier"], currency=env["ils"],
        invoice_date="2026-06-10", exchange_rate=Decimal("1"),
        subtotal=subtotal * 2, tax_rate=Decimal("0"), tax_amount=Decimal("0"),
        grand_total=subtotal * 2,
    )
    item_gr = PurchaseInvoiceItem.objects.create(
        invoice=inv, product=env["product"], name=env["product"].name_ar,
        quantity=q, unit_price=p, total_price=subtotal,
    )
    item_pre = PurchaseInvoiceItem.objects.create(
        invoice=inv, product=product2, name=product2.name_ar,
        quantity=q, unit_price=p, total_price=subtotal,
    )
    res = env["client"].post(
        f"/api/logistics/purchase-invoices/{inv.pk}/post-to-accounting/",
        {"receive_on_post": False}, format="json", **env["headers"],
    )
    assert res.status_code == 201, res.content
    inv.refresh_from_db()
    item_pre.refresh_from_db()
    item_pre.posted_account_id = env["inv_acc"].id
    item_pre.save(update_fields=["posted_account"])
    return inv, item_gr, item_pre


def _posted_international(env, *, number: str):
    """أصل دولي مرحّل عبر المسار الحقيقي (2110 + حصص مورد مجمّدة)."""
    env["tenant"]._owner = env["user"]  # `_setup_international_invoice` يبني عميله من `tenant._owner`
    inv, _shipment, _clearance = _setup_international_invoice(
        env["tenant"], env["supplier"], env["product"],
    )
    inv.invoice_number = number
    inv.save(update_fields=["invoice_number"])
    client, headers = _api_client(env["tenant"])
    res = client.post(
        f"/api/logistics/purchase-invoices/{inv.pk}/post-to-accounting/",
        {"receive_on_post": False}, format="json", **headers,
    )
    assert res.status_code == 201, res.content
    inv.refresh_from_db()
    return inv


# ── أصل محلي GR/IR عادي: كل الصفوف invoice ────────────────────────────────────

def test_local_gr_ir_original_marks_all_lines_invoice():
    env = _setup_company("m6b2-local-ok", "شركة M6b2 أ")
    inv, item = _create_and_post_invoice(env, qty="4", price="100", number="INV-M6B2-A")

    rows = returnable_lines_for_invoice(inv)

    assert [r["return_mode"] for r in rows] == [
        PurchaseInvoice.RETURN_MODE_INVOICE,
    ]
    created = create_purchase_return(
        env["tenant"], original_invoice=inv, partner=env["supplier"],
        return_date="2026-06-20",
        lines=[{"return_of_item": item.id, "quantity": 1}],
        user=env["user"],
    )
    assert created.return_mode == PurchaseInvoice.RETURN_MODE_INVOICE


# ── أصل محلي فيه بند قبل GR/IR: الصفّ legacy والآخر invoice ───────────────────

def test_local_pre_gr_ir_line_is_legacy_and_gr_ir_line_is_invoice():
    env = _setup_company("m6b2-local-pre", "شركة M6b2 ب")
    inv, item_gr, item_pre = _post_local_two_item_invoice(env, number="INV-M6B2-B")

    rows = {r["return_of_item"]: r["return_mode"] for r in returnable_lines_for_invoice(inv)}

    assert rows[item_pre.id] == PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED
    assert rows[item_gr.id] == PurchaseInvoice.RETURN_MODE_INVOICE

    legacy = create_purchase_return(
        env["tenant"], original_invoice=inv, partner=env["supplier"],
        return_date="2026-06-20",
        lines=[{"return_of_item": item_pre.id, "quantity": 1}],
        user=env["user"],
    )
    assert legacy.return_mode == PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED

    invoice_mode = create_purchase_return(
        env["tenant"], original_invoice=inv, partner=env["supplier"],
        return_date="2026-06-20",
        lines=[{"return_of_item": item_gr.id, "quantity": 1}],
        user=env["user"],
    )
    assert invoice_mode.return_mode == PurchaseInvoice.RETURN_MODE_INVOICE


# ── الدولية: مؤهَّلة ⇒ invoice، وسعر صرف فعلي ≠ 1 ⇒ legacy ─────────────────────

def test_international_eligible_original_marks_all_lines_invoice():
    env = _setup_company("m6b2-intl-ok", "شركة M6b2 ج")
    inv = _posted_international(env, number="INV-M6B2-INTL-OK")
    item = inv.items.order_by("id").first()

    rows = returnable_lines_for_invoice(inv)

    assert rows and [r["return_mode"] for r in rows] == [
        PurchaseInvoice.RETURN_MODE_INVOICE for _ in rows
    ]
    created = create_purchase_return(
        env["tenant"], original_invoice=inv, partner=env["supplier"],
        return_date="2026-06-20",
        lines=[{"return_of_item": item.id, "quantity": 1}],
        user=env["user"],
    )
    assert created.return_mode == PurchaseInvoice.RETURN_MODE_INVOICE


def test_international_foreign_rate_marks_all_lines_legacy():
    env = _setup_company("m6b2-intl-fx", "شركة M6b2 د")
    inv = _posted_international(env, number="INV-M6B2-INTL-FX")
    from accounting.models import JournalHeader

    PurchaseInvoice.objects.filter(pk=inv.pk).update(exchange_rate=Decimal("3.7"))
    JournalHeader.objects.filter(pk=inv.journal_id).update(exchange_rate=Decimal("3.7"))
    inv.refresh_from_db()
    item = inv.items.order_by("id").first()
    rows = returnable_lines_for_invoice(inv)

    assert rows and [r["return_mode"] for r in rows] == [
        PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED for _ in rows
    ]
    created = create_purchase_return(
        env["tenant"], original_invoice=inv, partner=env["supplier"],
        return_date="2026-06-20",
        lines=[{
            "return_of_item": item.id,
            "product": env["product"].id,
            "quantity": 1,
            "unit_price": 100,
        }],
        user=env["user"],
    )
    assert created.return_mode == PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED


# ── نقطة HTTP تمرّر المفتاح في كل صف ─────────────────────────────────────────

def test_returnable_lines_endpoint_exposes_return_mode_per_line():
    env = _setup_company("m6b2-http", "شركة M6b2 هـ")
    inv, _item = _create_and_post_invoice(env, qty="4", price="100", number="INV-M6B2-E")

    res = env["client"].get(
        f"/api/logistics/purchase-invoices/{inv.pk}/returnable-lines/",
        **env["headers"],
    )

    assert res.status_code == 200, res.content
    rows = res.json()["lines"]
    assert rows and all(row.get("return_mode") == PurchaseInvoice.RETURN_MODE_INVOICE for row in rows)


# ── التنبؤ قراءةٌ فقط: لا يُنشئ 2110 ولا يسقط على تعارض رمزه ─────────────────

def _posted_local_item_with_account(env, *, number: str, account):
    inv = PurchaseInvoice.objects.create(
        tenant=env["tenant"], invoice_number=number,
        partner=env["supplier"], currency=env["ils"],
        invoice_date="2026-06-10", exchange_rate=Decimal("1"),
        subtotal=Decimal("400"), grand_total=Decimal("400"), is_posted=True,
    )
    PurchaseInvoiceItem.objects.create(
        invoice=inv, product=env["product"], name=env["product"].name_ar,
        quantity=Decimal("4"), unit_price=Decimal("100"), total_price=Decimal("400"),
        posted_account=account,
    )
    return inv


def test_returnable_lines_read_only_when_gr_ir_account_is_missing():
    env = _setup_company("m6b2-no-grir", "شركة M6b2 و")
    Account.objects.filter(tenant=env["tenant"], code=GR_IR_ACCOUNT_CODE).delete()
    inv = _posted_local_item_with_account(
        env, number="INV-M6B2-NO-GRIR", account=env["inv_acc"],
    )

    res = env["client"].get(
        f"/api/logistics/purchase-invoices/{inv.pk}/returnable-lines/",
        **env["headers"],
    )

    assert res.status_code == 200, res.content
    assert [r["return_mode"] for r in res.json()["lines"]] == [
        PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED,
    ]
    assert not Account.objects.filter(
        tenant=env["tenant"], code=GR_IR_ACCOUNT_CODE,
    ).exists()


def test_returnable_lines_tolerates_gr_ir_code_collision():
    env = _setup_company("m6b2-grir-collision", "شركة M6b2 ز")
    inv, _item = _create_and_post_invoice(
        env, qty="4", price="100", number="INV-M6B2-Z",
    )
    Account.objects.filter(tenant=env["tenant"], code=GR_IR_ACCOUNT_CODE).update(
        name="حساب آخر", account_type="Expense",
    )

    res = env["client"].get(
        f"/api/logistics/purchase-invoices/{inv.pk}/returnable-lines/",
        **env["headers"],
    )

    assert res.status_code == 200, res.content
