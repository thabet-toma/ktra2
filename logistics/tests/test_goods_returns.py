"""اختبارات مرتجع الإرسالية (PRET-M2-GRR): الخدمة، القيود، المخزون، الأرقام التسلسلية، الحراس، والعزل."""
from decimal import Decimal
import logging

import pytest
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db.models import Sum
from rest_framework.test import APIClient

from accounting.models import Account, FiscalPeriod, JournalHeader, JournalLine
from accounting.services import create_fiscal_year, partner_posted_balance
from inventory.models import Product, ProductSerial, StockLayer, StockMovement, Warehouse
from inventory.serials import SERIAL_MODE_OPTIONAL, SERIAL_MODE_REQUIRED, apply_purchase_serials
from inventory.services import record_stock_movement
from logistics.models import (
    GoodsReceipt,
    GoodsReturn,
    GoodsReturnLine,
    PurchaseInvoice,
    PurchaseInvoiceItem,
)
from logistics.services import (
    GR_IR_ACCOUNT_CODE,
    _resolve_gr_ir_account,
    get_or_create_purchase_settings,
    open_goods_clearing,
    purchase_item_receipt_quantities,
    receive_purchase_invoice,
    void_goods_receipt,
)
from partners.models import Partner
from sales.models import SalesSettings
from tenants.models import Currency, UserCompanyMembership
from tenants.services import create_company

pytestmark = pytest.mark.django_db


def _setup_company(username: str, company_name: str, *, ils=None):
    if ils is None:
        ils, _ = Currency.objects.get_or_create(
            Code="ILS", defaults={"Name": "شيكل", "Symbol": "₪", "IsBaseCurrency": True}
        )
    user = User.objects.create_user(username=username, password="x")
    tenant = create_company(company_name, user)
    create_fiscal_year(tenant, 2026)
    ps = get_or_create_purchase_settings(tenant)
    ps.receive_on_post = False
    ps.save(update_fields=["receive_on_post"])
    ap = Account.objects.get(tenant=tenant, code="2101")
    inv_acc = Account.objects.get(tenant=tenant, code="1104")
    vat_acc = Account.objects.get(tenant=tenant, code="1105")
    gr_ir = _resolve_gr_ir_account(tenant)
    wh = Warehouse.objects.get(tenant=tenant, is_default=True)
    supplier = Partner.objects.create(
        tenant=tenant, name=f"مورّد-{username}", partner_type="Supplier", linked_account=ap,
    )
    product = Product.objects.create(
        tenant=tenant, sku=f"GRR-{username}", name_ar=f"إطار-{username}",
        quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"),
    )
    client = APIClient()
    client.force_authenticate(user=user)
    headers = {"HTTP_X_TENANT_ID": str(tenant.TenantID)}
    return {
        "user": user, "ils": ils, "tenant": tenant, "ap": ap,
        "inv_acc": inv_acc, "vat_acc": vat_acc, "gr_ir": gr_ir,
        "wh": wh, "supplier": supplier, "product": product,
        "client": client, "headers": headers,
    }


def _create_and_post_invoice(env, *, qty="4", price="100", vat="16", number="INV-GRR-1", serials=None):
    q = Decimal(qty)
    p = Decimal(price)
    v = Decimal(vat)
    subtotal = (q * p).quantize(Decimal("0.01"))
    tax_amt = (subtotal * v / Decimal("100")).quantize(Decimal("0.01")) if v > 0 else Decimal("0.00")
    grand = (subtotal + tax_amt).quantize(Decimal("0.01"))
    inv = PurchaseInvoice.objects.create(
        tenant=env["tenant"], invoice_number=number,
        partner=env["supplier"], currency=env["ils"],
        invoice_date="2026-06-10", exchange_rate=Decimal("1"),
        subtotal=subtotal, tax_rate=v, tax_amount=tax_amt, grand_total=grand,
    )
    item = PurchaseInvoiceItem.objects.create(
        invoice=inv, product=env["product"], name=env["product"].name_ar,
        quantity=q, unit_price=p, total_price=subtotal,
        is_taxable=(v > 0), vat_percent=v, serials=serials or [],
    )
    res = env["client"].post(
        f"/api/logistics/purchase-invoices/{inv.pk}/post-to-accounting/",
        {"receive_on_post": False}, format="json", **env["headers"],
    )
    assert res.status_code == 201, res.content
    inv.refresh_from_db()
    item.refresh_from_db()
    return inv, item


def _receive(env, inv, item, qty, *, wh=None, date="2026-06-11", reactivate=False):
    kwargs = {}
    if reactivate:
        kwargs["reactivate_returned_serials"] = True
    return receive_purchase_invoice(
        inv,
        lines=[{
            "item_id": item.id,
            "quantity": Decimal(str(qty)),
            "warehouse_id": (wh or env["wh"]).id,
        }],
        user=env["user"],
        movement_date=date,
        receipt_date=date,
        **kwargs,
    )["receipt"]


def _journal_lines_map(journal):
    rows = {}
    for ln in journal.lines.select_related("account").all():
        code = ln.account.code
        dr, cr = rows.get(code, (Decimal("0.00"), Decimal("0.00")))
        rows[code] = (dr + ln.debit, cr + ln.credit)
    return rows


# ── Case 4: FIFO, cost 100, GRR 2 → Dr 2110 200 / Cr 1104 200, no variance ──

def test_case_4_fifo_grr_journal_and_stock():
    from logistics.domain.goods_returns import create_goods_return, post_goods_return

    env = _setup_company("grr-c4", "شركة حالة 4")
    inv, item = _create_and_post_invoice(env, qty="4", price="100", vat="16")
    receipt = _receive(env, inv, item, 2)
    rl = receipt.lines.get()

    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": rl, "quantity": Decimal("2")}],
        user=env["user"],
    )
    assert grr.status == GoodsReturn.STATUS_DRAFT
    assert grr.return_number.startswith("GRR-")

    post_goods_return(grr, user=env["user"])
    grr.refresh_from_db()
    assert grr.status == GoodsReturn.STATUS_POSTED
    assert grr.journal is not None
    assert grr.journal.reference_type == "GOODS_RETURN"
    assert grr.journal.reference_id == grr.id

    jmap = _journal_lines_map(grr.journal)
    assert jmap == {
        GR_IR_ACCOUNT_CODE: (Decimal("200.00"), Decimal("0.00")),
        "1104": (Decimal("0.00"), Decimal("200.00")),
    }
    env["product"].refresh_from_db()
    assert env["product"].quantity_on_hand == Decimal("0.0000")
    mv = StockMovement.objects.get(reference_type="GOODS_RETURN", reference_id=grr.id)
    assert mv.movement_type == "RETURN_OUT"
    assert mv.quantity == Decimal("2.0000")


# ── Case 5: AVCO average 110, GRR 2 → Dr 2110 200 + Dr variance 20 / Cr 1104 220 ──

def test_case_5_avco_variance_uses_purchase_settings_account():
    from logistics.domain.goods_returns import create_goods_return, post_goods_return

    env = _setup_company("grr-c5a", "شركة حالة 5 أ")
    ss, _ = SalesSettings.objects.get_or_create(tenant=env["tenant"])
    ss.cogs_cost_method = "avco"
    ss.save(update_fields=["cogs_cost_method"])

    p_var = Account.objects.create(
        tenant=env["tenant"], code="5910", name="فروقات أسعار شراء",
        account_type="Expense", is_active=True,
    )
    ps = get_or_create_purchase_settings(env["tenant"])
    ps.price_variance_account = p_var
    ps.save(update_fields=["price_variance_account"])

    # مخزون سابق 2@120 ثم استلام 2@100 => متوسط 110
    record_stock_movement(
        product=env["product"], movement_type="IN", quantity=Decimal("2"),
        unit_cost=Decimal("120"), movement_date="2026-06-01",
        tenant=env["tenant"], warehouse=env["wh"],
    )
    inv, item = _create_and_post_invoice(env, qty="4", price="100", vat="16")
    receipt = _receive(env, inv, item, 2)
    rl = receipt.lines.get()

    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": rl, "quantity": Decimal("2")}],
        user=env["user"],
    )
    post_goods_return(grr, user=env["user"])
    grr.refresh_from_db()

    jmap = _journal_lines_map(grr.journal)
    assert jmap[GR_IR_ACCOUNT_CODE] == (Decimal("200.00"), Decimal("0.00"))
    assert jmap["5910"] == (Decimal("20.00"), Decimal("0.00"))
    assert jmap["1104"] == (Decimal("0.00"), Decimal("220.00"))


def test_case_5_avco_variance_falls_back_to_cogs_variance_account():
    from logistics.domain.goods_returns import create_goods_return, post_goods_return

    env = _setup_company("grr-c5b", "شركة حالة 5 ب")
    c_var = Account.objects.create(
        tenant=env["tenant"], code="5920", name="فروقات تكلفة مبيعات",
        account_type="Expense", is_active=True,
    )
    ss, _ = SalesSettings.objects.get_or_create(tenant=env["tenant"])
    ss.cogs_cost_method = "avco"
    ss.cost_variance_account = c_var
    ss.save(update_fields=["cogs_cost_method", "cost_variance_account"])

    ps = get_or_create_purchase_settings(env["tenant"])
    assert ps.price_variance_account is None

    record_stock_movement(
        product=env["product"], movement_type="IN", quantity=Decimal("2"),
        unit_cost=Decimal("120"), movement_date="2026-06-01",
        tenant=env["tenant"], warehouse=env["wh"],
    )
    inv, item = _create_and_post_invoice(env, qty="4", price="100", vat="16")
    receipt = _receive(env, inv, item, 2)
    rl = receipt.lines.get()

    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": rl, "quantity": Decimal("2")}],
        user=env["user"],
    )
    post_goods_return(grr, user=env["user"])
    grr.refresh_from_db()

    jmap = _journal_lines_map(grr.journal)
    assert jmap[GR_IR_ACCOUNT_CODE] == (Decimal("200.00"), Decimal("0.00"))
    assert jmap["5920"] == (Decimal("20.00"), Decimal("0.00"))
    assert jmap["1104"] == (Decimal("0.00"), Decimal("220.00"))


def test_case_5_avco_variance_without_any_variance_setting_auto_creates_5105():
    from logistics.domain.goods_returns import create_goods_return, post_goods_return

    env = _setup_company("grr-c5c", "شركة حالة 5 ج")
    ss, _ = SalesSettings.objects.get_or_create(tenant=env["tenant"])
    ss.cogs_cost_method = "avco"
    ss.save(update_fields=["cogs_cost_method"])
    assert ss.cost_variance_account_id is None
    assert get_or_create_purchase_settings(env["tenant"]).price_variance_account_id is None
    assert not Account.objects.filter(tenant=env["tenant"], code="5105").exists()

    record_stock_movement(
        product=env["product"], movement_type="IN", quantity=Decimal("2"),
        unit_cost=Decimal("120"), movement_date="2026-06-01",
        tenant=env["tenant"], warehouse=env["wh"],
    )
    inv, item = _create_and_post_invoice(env, qty="4", price="100", vat="16")
    receipt = _receive(env, inv, item, 2)
    rl = receipt.lines.get()

    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": rl, "quantity": Decimal("2")}],
        user=env["user"],
    )
    post_goods_return(grr, user=env["user"])
    grr.refresh_from_db()

    assert grr.status == GoodsReturn.STATUS_POSTED
    var_acc = Account.objects.get(tenant=env["tenant"], code="5105")
    assert var_acc.name == "فروقات أسعار الشراء"
    assert var_acc.account_type == "Expense"
    jmap = _journal_lines_map(grr.journal)
    assert jmap[GR_IR_ACCOUNT_CODE] == (Decimal("200.00"), Decimal("0.00"))
    assert jmap["5105"] == (Decimal("20.00"), Decimal("0.00"))
    assert jmap["1104"] == (Decimal("0.00"), Decimal("220.00"))


# ── Case 6: R updates & receipt status (not_received / partially_received) ──

def test_case_6_receipt_quantities_and_invoice_receipt_status():
    from logistics.domain.goods_returns import create_goods_return, post_goods_return

    env = _setup_company("grr-c6", "شركة حالة 6")
    inv, item = _create_and_post_invoice(env, qty="4", price="100", vat="16")

    # receive 2 then GRR 2 -> R=0 -> not_received
    r1 = _receive(env, inv, item, 2)
    grr1 = create_goods_return(
        env["tenant"], invoice=inv, receipt=r1, return_date="2026-06-12",
        lines=[{"receipt_line": r1.lines.get(), "quantity": Decimal("2")}],
        user=env["user"],
    )
    post_goods_return(grr1, user=env["user"])
    inv.refresh_from_db()
    item.refresh_from_db()
    assert item.received_quantity == Decimal("0.0000")
    assert inv.receipt_status == PurchaseInvoice.RECEIPT_NOT

    # receive 4, GRR 2 -> R=2 -> partially_received
    r2 = _receive(env, inv, item, 4)
    inv.refresh_from_db()
    assert inv.receipt_status == PurchaseInvoice.RECEIPT_FULL
    grr2 = create_goods_return(
        env["tenant"], invoice=inv, receipt=r2, return_date="2026-06-13",
        lines=[{"receipt_line": r2.lines.get(), "quantity": Decimal("2")}],
        user=env["user"],
    )
    post_goods_return(grr2, user=env["user"])
    inv.refresh_from_db()
    item.refresh_from_db()
    assert item.received_quantity == Decimal("2.0000")
    assert inv.receipt_status == PurchaseInvoice.RECEIPT_PARTIAL


# ── Case 7: receive 2 → GRR 2 → replacement GRN 2 leaves 2110 open as after first GRN, AP unchanged ──

def test_case_7_replacement_grn_clears_2110_and_leaves_ap_unchanged():
    from logistics.domain.goods_returns import create_goods_return, post_goods_return

    env = _setup_company("grr-c7", "شركة حالة 7")
    inv, item = _create_and_post_invoice(env, qty="4", price="100", vat="16")
    ap_before = partner_posted_balance(env["tenant"].TenantID, env["supplier"].id)
    assert ap_before == (Decimal("0"), Decimal("464"))  # دائن 464

    r1 = _receive(env, inv, item, 2)
    _, _, open_after_grn1 = open_goods_clearing(inv)
    assert open_after_grn1 == Decimal("200.00")
    assert partner_posted_balance(env["tenant"].TenantID, env["supplier"].id) == ap_before

    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=r1, return_date="2026-06-12",
        lines=[{"receipt_line": r1.lines.get(), "quantity": Decimal("2")}],
        user=env["user"],
    )
    post_goods_return(grr, user=env["user"])
    _, _, open_after_grr = open_goods_clearing(inv)
    assert open_after_grr == Decimal("400.00")
    assert partner_posted_balance(env["tenant"].TenantID, env["supplier"].id) == ap_before

    _receive(env, inv, item, 2, date="2026-06-13")
    _, _, open_after_replacement = open_goods_clearing(inv)
    assert open_after_replacement == open_after_grn1
    assert partner_posted_balance(env["tenant"].TenantID, env["supplier"].id) == ap_before


# ── Receive capped at U = Q - C - R, and FULL when R + C >= Q ──

def test_receive_capped_at_u_and_full_status_with_returned_quantity():
    env = _setup_company("grr-capu", "شركة سقف U")
    inv, item = _create_and_post_invoice(env, qty="4", price="100", vat="16")
    PurchaseInvoiceItem.objects.filter(pk=item.pk).update(returned_quantity=Decimal("1"))
    item.refresh_from_db()
    _receive(env, inv, item, 2)
    item.refresh_from_db()

    ordered, received, remaining = purchase_item_receipt_quantities(item)
    assert ordered == Decimal("4.0000")
    assert received == Decimal("2.0000")
    assert remaining == Decimal("1.0000")

    with pytest.raises(ValidationError, match="تتجاوز المتبقي"):
        _receive(env, inv, item, 2)

    _receive(env, inv, item, 1, date="2026-06-12")
    inv.refresh_from_db()
    assert inv.receipt_status == PurchaseInvoice.RECEIPT_FULL


# ── Case 10: GRR 2 when warehouse has 1 → ValidationError naming qty & warehouse ──

def test_case_10_insufficient_warehouse_stock_names_qty_and_warehouse():
    from logistics.domain.goods_returns import create_goods_return, post_goods_return

    env = _setup_company("grr-c10", "شركة حالة 10")
    other_wh = Warehouse.objects.create(tenant=env["tenant"], name="مستودع فرعي")
    inv, item = _create_and_post_invoice(env, qty="4", price="100", vat="16")
    receipt = _receive(env, inv, item, 2)
    rl = receipt.lines.get()

    # نُخرج وحدة واحدة من المستودع الافتراضي، ونضع مخزوناً في مستودع آخر ليثبت فحص المستودع نفسه
    record_stock_movement(
        product=env["product"], movement_type="OUT", quantity=Decimal("1"),
        movement_date="2026-06-12", tenant=env["tenant"], warehouse=env["wh"],
    )
    record_stock_movement(
        product=env["product"], movement_type="IN", quantity=Decimal("5"),
        unit_cost=Decimal("100"), movement_date="2026-06-12",
        tenant=env["tenant"], warehouse=other_wh,
    )

    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-13",
        lines=[{"receipt_line": rl, "quantity": Decimal("2"), "warehouse": env["wh"]}],
        user=env["user"],
    )
    with pytest.raises(ValidationError) as exc_info:
        post_goods_return(grr, user=env["user"])
    msg = " ".join(exc_info.value.messages)
    assert "لا يمكن إرجاع 2" in msg
    assert "الرصيد المتاح في المستودع: 1." in msg
    assert env["wh"].name in msg


# ── Case 11: Serials (sold blocks, returned_supplier kept, re-receipt rejected, void restores) ──

def test_case_11_serial_sold_blocked_and_returned_supplier_lifecycle():
    from logistics.domain.goods_returns import (
        create_goods_return,
        post_goods_return,
        void_goods_return,
    )

    env = _setup_company("grr-c11", "شركة حالة 11")
    ps = get_or_create_purchase_settings(env["tenant"])
    ps.serial_entry_mode = SERIAL_MODE_OPTIONAL
    ps.save(update_fields=["serial_entry_mode"])
    env["product"].is_serialized = True
    env["product"].save(update_fields=["is_serialized"])

    inv, item = _create_and_post_invoice(
        env, qty="2", price="100", vat="16",
        serials=["SN-GRR-1", "SN-GRR-2"],
    )
    receipt = _receive(env, inv, item, 2)
    rl = receipt.lines.get()

    # بيع SN-GRR-1
    s1 = ProductSerial.objects.get(tenant=env["tenant"], product=env["product"], serial="SN-GRR-1")
    s1.status = ProductSerial.STATUS_SOLD
    s1.save(update_fields=["status"])

    # محاولة إرجاع SN-GRR-1 تُرفض باسم الرقم التسلسلي وحالته
    bad_grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": rl, "quantity": Decimal("1"), "serials": ["SN-GRR-1"]}],
        user=env["user"],
    )
    with pytest.raises(ValidationError) as exc_info:
        post_goods_return(bad_grr, user=env["user"])
    msg = " ".join(exc_info.value.messages)
    assert "SN-GRR-1" in msg
    assert s1.get_status_display() in msg

    # إرجاع SN-GRR-2 (في المخزن) يرحّل ويُبقي الصف بحالة returned_supplier ومستودعه
    good_grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": rl, "quantity": Decimal("1"), "serials": ["SN-GRR-2"]}],
        user=env["user"],
    )
    post_goods_return(good_grr, user=env["user"])
    s2 = ProductSerial.objects.get(tenant=env["tenant"], product=env["product"], serial="SN-GRR-2")
    assert s2.status == "returned_supplier"
    assert s2.get_status_display() == "مُرجعة للمورد"
    assert s2.warehouse_id == env["wh"].id

    # استلام لاحق بنفس الرقم التسلسلي يُرفض افتراضياً
    inv2, item2 = _create_and_post_invoice(
        env, qty="1", price="100", vat="16", number="INV-GRR-2",
        serials=["SN-GRR-2"],
    )
    with pytest.raises(ValidationError) as exc_dup:
        _receive(env, inv2, item2, 1, date="2026-06-13")
    assert "SN-GRR-2" in " ".join(exc_dup.value.messages)

    # إلغاء مرتجع الإرسالية يعيد الوحدة إلى in_stock ويُفرّغ returned_by_grr_line
    void_goods_return(good_grr, user=env["user"])
    s2.refresh_from_db()
    assert s2.status == ProductSerial.STATUS_IN_STOCK
    assert s2.returned_by_grr_line is None

    # إعادة إرجاع SN-GRR-2 ثم استلامها في فاتورة أخرى بعلم إعادة التفعيل صراحةً
    good_grr_re = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": rl, "quantity": Decimal("1"), "serials": ["SN-GRR-2"]}],
        user=env["user"],
    )
    post_goods_return(good_grr_re, user=env["user"])
    _receive(env, inv2, item2, 1, date="2026-06-13", reactivate=True)
    s2.refresh_from_db()
    assert s2.status == ProductSerial.STATUS_IN_STOCK
    # G2: إعادة التفعيل تُبقي الرابط (الحالة وحدها تحدّد «مُرجَع حالياً») ليرفض إلغاء المرتجع الأصلي
    assert s2.returned_by_grr_line_id == good_grr_re.lines.get().id

    # اختبار الإلغاء على مرتجع إرسالية آخر (اختيار تلقائي أحدث أولاً) يعيد in_stock ويُفرّغ الرابط
    good_grr2 = create_goods_return(
        env["tenant"], invoice=inv2, receipt=inv2.receipts.get(), return_date="2026-06-14",
        lines=[{"receipt_line": inv2.receipts.get().lines.get(), "quantity": Decimal("1")}],
        user=env["user"],
    )
    post_goods_return(good_grr2, user=env["user"])
    s2.refresh_from_db()
    assert s2.status == "returned_supplier"

    void_goods_return(good_grr2, user=env["user"])
    s2.refresh_from_db()
    assert s2.status == ProductSerial.STATUS_IN_STOCK
    assert s2.returned_by_grr_line is None


# ── Case 16: void GRN consumed by posted GRR → rejected ──

def test_case_16_void_grn_with_posted_grr_rejected():
    from logistics.domain.goods_returns import create_goods_return, post_goods_return

    env = _setup_company("grr-c16", "شركة حالة 16")
    inv, item = _create_and_post_invoice(env, qty="4", price="100", vat="16")
    receipt = _receive(env, inv, item, 2)
    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": receipt.lines.get(), "quantity": Decimal("2")}],
        user=env["user"],
    )
    post_goods_return(grr, user=env["user"])

    with pytest.raises(ValidationError) as exc_info:
        void_goods_receipt(receipt, user=env["user"])
    assert f"ألغِ مرتجع الإرسالية {grr.return_number}" in " ".join(exc_info.value.messages)

    # بعد إلغاء مرتجع الإرسالية ينجح إلغاء الإرسالية ويبقى سجل المرتجع الملغى مع receipt=None
    from logistics.domain.goods_returns import void_goods_return
    void_goods_return(grr, user=env["user"])
    void_goods_receipt(receipt, user=env["user"])
    assert not GoodsReceipt.objects.filter(pk=receipt.pk).exists()
    grr.refresh_from_db()
    assert grr.status == GoodsReturn.STATUS_VOID
    assert grr.receipt is None
    assert grr.lines.get().receipt_line is None


# ── Case 20: GRR void making R + C > Q → rejected ──

def test_case_20_void_grr_exceeding_q_minus_c_rejected():
    from logistics.domain.goods_returns import (
        create_goods_return,
        post_goods_return,
        void_goods_return,
    )

    env = _setup_company("grr-c20", "شركة حالة 20")
    inv, item = _create_and_post_invoice(env, qty="4", price="100", vat="16")
    receipt = _receive(env, inv, item, 4)
    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": receipt.lines.get(), "quantity": Decimal("2")}],
        user=env["user"],
    )
    post_goods_return(grr, user=env["user"])
    # محاكاة مرتجع فاتورة بكمية 2 (C=2, R=2, Q=4) ⇒ إعادة R=2 تجعل R+C = 6 > 4
    PurchaseInvoiceItem.objects.filter(pk=item.pk).update(returned_quantity=Decimal("2"))

    with pytest.raises(ValidationError) as exc_info:
        void_goods_return(grr, user=env["user"])
    assert "ألغِ مرتجع الفاتورة أولاً" in " ".join(exc_info.value.messages)


# ── Case 22: post and void inside closed fiscal period → rejected ──

def test_case_22_closed_fiscal_period_blocks_post_and_void():
    from logistics.domain.goods_returns import (
        create_goods_return,
        post_goods_return,
        void_goods_return,
    )

    env = _setup_company("grr-c22", "شركة حالة 22")
    inv, item = _create_and_post_invoice(env, qty="4", price="100", vat="16")
    receipt = _receive(env, inv, item, 2)
    rl = receipt.lines.get()
    grr_closed = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": rl, "quantity": Decimal("1")}],
        user=env["user"],
    )
    FiscalPeriod.objects.filter(tenant=env["tenant"]).update(is_closed=True)
    with pytest.raises(ValidationError, match="مغلقة"):
        post_goods_return(grr_closed, user=env["user"])

    FiscalPeriod.objects.filter(tenant=env["tenant"]).update(is_closed=False)
    post_goods_return(grr_closed, user=env["user"])
    FiscalPeriod.objects.filter(tenant=env["tenant"]).update(is_closed=True)
    with pytest.raises(ValidationError, match="تعذّر التراجع عن ترحيل"):
        void_goods_return(grr_closed, user=env["user"])


# ── Void restores FIFO/AVCO layers and stock quantity ──

def test_void_grr_restores_stock_layers_and_quantity():
    from logistics.domain.goods_returns import (
        create_goods_return,
        post_goods_return,
        void_goods_return,
    )

    env = _setup_company("grr-layers", "شركة استعادة الطبقات")
    inv, item = _create_and_post_invoice(env, qty="4", price="100", vat="16")
    receipt = _receive(env, inv, item, 4)
    layer = StockLayer.objects.get(product=env["product"])
    assert layer.remaining_qty == Decimal("4.0000")

    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": receipt.lines.get(), "quantity": Decimal("2")}],
        user=env["user"],
    )
    post_goods_return(grr, user=env["user"])
    layer.refresh_from_db()
    env["product"].refresh_from_db()
    assert layer.remaining_qty == Decimal("2.0000")
    assert env["product"].quantity_on_hand == Decimal("2.0000")

    void_goods_return(grr, user=env["user"])
    grr.refresh_from_db()
    layer.refresh_from_db()
    env["product"].refresh_from_db()
    item.refresh_from_db()
    inv.refresh_from_db()
    assert grr.status == GoodsReturn.STATUS_VOID
    assert grr.journal is None
    assert not JournalHeader.objects.filter(
        tenant=env["tenant"], reference_type="GOODS_RETURN", reference_id=grr.id,
    ).exists()
    assert layer.remaining_qty == Decimal("4.0000")
    assert env["product"].quantity_on_hand == Decimal("4.0000")
    assert item.received_quantity == Decimal("4.0000")
    assert inv.receipt_status == PurchaseInvoice.RECEIPT_FULL


# ── Auto GRR void rejected ──

def test_auto_created_grr_void_is_rejected():
    from logistics.domain.goods_returns import (
        create_goods_return,
        post_goods_return,
        void_goods_return,
    )

    env = _setup_company("grr-auto", "شركة مرتجع آلي")
    inv, item = _create_and_post_invoice(env, qty="4", price="100", vat="16")
    receipt = _receive(env, inv, item, 2)
    ret_inv = PurchaseInvoice.objects.create(
        tenant=env["tenant"], invoice_number="PRET-AUTO-1",
        partner=env["supplier"], currency=env["ils"],
        invoice_date="2026-06-12", is_return=True, original_invoice=inv,
    )
    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": receipt.lines.get(), "quantity": Decimal("2")}],
        user=env["user"],
    )
    GoodsReturn.objects.filter(pk=grr.pk).update(auto_created_by=ret_inv)
    grr.refresh_from_db()
    post_goods_return(grr, user=env["user"])

    with pytest.raises(ValidationError) as exc_info:
        void_goods_return(grr, user=env["user"])
    assert "هذا مرتجع آلي، يُلغى من مستنده الأصلي" in " ".join(exc_info.value.messages)


# ── Invoice unpost rejected while posted GRR exists; succeeds if voided ──

def test_invoice_unpost_blocked_by_posted_grr_and_allowed_after_void():
    env = _setup_company("grr-unpost", "شركة إلغاء فاتورة")
    inv, item = _create_and_post_invoice(env, qty="4", price="100", vat="16")
    receipt = _receive(env, inv, item, 2)

    res = env["client"].post(
        "/api/logistics/goods-returns/",
        {
            "invoice": inv.id,
            "receipt": receipt.id,
            "return_date": "2026-06-12",
            "post": True,
            "lines": [{"receipt_line": receipt.lines.get().id, "quantity": "2"}],
        },
        format="json", **env["headers"],
    )
    assert res.status_code == 201, res.content
    grr_id = res.json()["id"]

    unpost_res = env["client"].post(
        f"/api/logistics/purchase-invoices/{inv.pk}/unpost/", {},
        format="json", **env["headers"],
    )
    assert unpost_res.status_code == 400, unpost_res.content
    assert "error" in unpost_res.json()

    # بعد إلغاء مرتجع الإرسالية يُسمح بإلغاء ترحيل الفاتورة بلا خطأ ProtectedError
    void_res = env["client"].post(
        f"/api/logistics/goods-returns/{grr_id}/void/", {},
        format="json", **env["headers"],
    )
    assert void_res.status_code == 200, void_res.content

    unpost_ok = env["client"].post(
        f"/api/logistics/purchase-invoices/{inv.pk}/unpost/", {},
        format="json", **env["headers"],
    )
    assert unpost_ok.status_code == 200, unpost_ok.content


# ── Tenant isolation (API) ──

def test_tenant_isolation_on_goods_returns_api():
    env_a = _setup_company("grr-ta", "شركة أ")
    env_b = _setup_company("grr-tb", "شركة ب", ils=env_a["ils"])
    inv_a, item_a = _create_and_post_invoice(env_a, qty="4", price="100", vat="16")
    receipt_a = _receive(env_a, inv_a, item_a, 2)
    rl_a = receipt_a.lines.get()

    inv_b, item_b = _create_and_post_invoice(env_b, qty="4", price="100", vat="16", number="INV-GRR-B1")
    receipt_b = _receive(env_b, inv_b, item_b, 2)
    rl_b = receipt_b.lines.get()

    res_create = env_a["client"].post(
        "/api/logistics/goods-returns/",
        {
            "invoice": inv_a.id,
            "receipt": receipt_a.id,
            "return_date": "2026-06-12",
            "lines": [{"receipt_line": rl_a.id, "quantity": "1"}],
        },
        format="json", **env_a["headers"],
    )
    assert res_create.status_code == 201, res_create.content
    grr_a_id = res_create.json()["id"]

    # قائمة شركة B تستبعد مرتجع شركة A
    list_res = env_b["client"].get("/api/logistics/goods-returns/", **env_b["headers"])
    assert list_res.status_code == 200
    payload = list_res.json()
    rows = payload.get("results", payload) if isinstance(payload, dict) else payload
    assert grr_a_id not in [r["id"] for r in rows]

    # قراءة/ترحيل/إلغاء مرتجع شركة A من شركة B -> 404
    assert env_b["client"].get(
        f"/api/logistics/goods-returns/{grr_a_id}/", **env_b["headers"],
    ).status_code == 404
    assert env_b["client"].post(
        f"/api/logistics/goods-returns/{grr_a_id}/post/", {}, format="json", **env_b["headers"],
    ).status_code == 404
    assert env_b["client"].post(
        f"/api/logistics/goods-returns/{grr_a_id}/void/", {}, format="json", **env_b["headers"],
    ).status_code == 404

    # معرف فاتورة شركة A عند الإنشاء من شركة B -> 400
    cross_inv = env_b["client"].post(
        "/api/logistics/goods-returns/",
        {
            "invoice": inv_a.id,
            "return_date": "2026-06-12",
            "lines": [{"receipt_line": rl_b.id, "quantity": "1"}],
        },
        format="json", **env_b["headers"],
    )
    assert cross_inv.status_code in (400, 404), cross_inv.content
    assert "error" in cross_inv.json()

    # معرف سطر إرسالية شركة A عند الإنشاء من شركة B -> 400
    cross_rl = env_b["client"].post(
        "/api/logistics/goods-returns/",
        {
            "return_date": "2026-06-12",
            "lines": [{"receipt_line": rl_a.id, "quantity": "1"}],
        },
        format="json", **env_b["headers"],
    )
    assert cross_rl.status_code in (400, 404), cross_rl.content
    assert "error" in cross_rl.json()

    # معرف مستودع شركة A عند الإنشاء من شركة B -> 400
    cross_wh = env_b["client"].post(
        "/api/logistics/goods-returns/",
        {
            "invoice": inv_b.id,
            "receipt": receipt_b.id,
            "return_date": "2026-06-12",
            "lines": [{"receipt_line": rl_b.id, "quantity": "1", "warehouse": env_a["wh"].id}],
        },
        format="json", **env_b["headers"],
    )
    assert cross_wh.status_code in (400, 404), cross_wh.content
    assert "error" in cross_wh.json()


# ── Permissions: create+post, post, and void enforced ──

def test_permissions_enforced_on_post_action():
    env = _setup_company("grr-perm", "شركة صلاحيات GRR")
    inv, item = _create_and_post_invoice(env, qty="4", price="100", vat="16")
    receipt = _receive(env, inv, item, 2)
    rl = receipt.lines.get()

    staff_user = User.objects.create_user(username="grr-staff", password="x")
    UserCompanyMembership.objects.create(user=staff_user, tenant=env["tenant"], role="staff")
    staff_client = APIClient()
    staff_client.force_authenticate(user=staff_user)

    # staff يملك purchase.goods_return.create ولا يملك purchase.goods_return.post
    cp_res = staff_client.post(
        "/api/logistics/goods-returns/",
        {
            "invoice": inv.id,
            "receipt": receipt.id,
            "return_date": "2026-06-12",
            "post": True,
            "lines": [{"receipt_line": rl.id, "quantity": "1"}],
        },
        format="json", **env["headers"],
    )
    assert cp_res.status_code == 403, cp_res.content

    c_res = staff_client.post(
        "/api/logistics/goods-returns/",
        {
            "invoice": inv.id,
            "receipt": receipt.id,
            "return_date": "2026-06-12",
            "lines": [{"receipt_line": rl.id, "quantity": "1"}],
        },
        format="json", **env["headers"],
    )
    assert c_res.status_code == 201, c_res.content
    grr_id = c_res.json()["id"]

    p_res = staff_client.post(
        f"/api/logistics/goods-returns/{grr_id}/post/", {},
        format="json", **env["headers"],
    )
    assert p_res.status_code == 403, p_res.content

    # ترحيل عبر المدير ثم محاولة الإلغاء بموظف مشتريات لا يملك purchase.goods_return.void -> 403
    assert env["client"].post(
        f"/api/logistics/goods-returns/{grr_id}/post/", {},
        format="json", **env["headers"],
    ).status_code == 200

    proc_user = User.objects.create_user(username="grr-proc", password="x")
    UserCompanyMembership.objects.create(user=proc_user, tenant=env["tenant"], role="procurement")
    proc_client = APIClient()
    proc_client.force_authenticate(user=proc_user)

    v_res = proc_client.post(
        f"/api/logistics/goods-returns/{grr_id}/void/", {},
        format="json", **env["headers"],
    )
    assert v_res.status_code == 403, v_res.content


# ── No zero journal & unposted invoice rejected ──

def test_zero_price_line_on_posted_invoice_creates_no_journal_and_unposted_rejected():
    from logistics.domain.goods_returns import create_goods_return, post_goods_return

    env = _setup_company("grr-free", "شركة مجانية")
    prod_free = Product.objects.create(
        tenant=env["tenant"], sku="GRR-FREE-P", name_ar="بند مجاني",
        quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"),
    )

    # فاتورة غير مرحّلة (حتى بمبلغ صفر) تُرفض عند إنشاء GRR
    unposted_inv = PurchaseInvoice.objects.create(
        tenant=env["tenant"], invoice_number="INV-UNPOSTED-0",
        partner=env["supplier"], currency=env["ils"],
        invoice_date="2026-06-10", exchange_rate=Decimal("1"),
        subtotal=Decimal("0.00"), tax_rate=Decimal("0"), tax_amount=Decimal("0.00"),
        grand_total=Decimal("0.00"),
    )
    unposted_item = PurchaseInvoiceItem.objects.create(
        invoice=unposted_inv, product=prod_free, name=prod_free.name_ar,
        quantity=Decimal("2"), unit_price=Decimal("0"), total_price=Decimal("0.00"),
    )
    unposted_receipt = _receive(env, unposted_inv, unposted_item, 2)
    with pytest.raises(ValidationError):
        create_goods_return(
            env["tenant"], invoice=unposted_inv, receipt=unposted_receipt,
            return_date="2026-06-12",
            lines=[{"receipt_line": unposted_receipt.lines.get(), "quantity": Decimal("2")}],
            user=env["user"],
        )

    # فاتورة مرحّلة ببند مسعّر وبند مجاني: GRR على البند المجاني فقط لا ينشئ قيداً
    inv = PurchaseInvoice.objects.create(
        tenant=env["tenant"], invoice_number="INV-MIX-ZERO",
        partner=env["supplier"], currency=env["ils"],
        invoice_date="2026-06-10", exchange_rate=Decimal("1"),
        subtotal=Decimal("100.00"), tax_rate=Decimal("0"), tax_amount=Decimal("0.00"),
        grand_total=Decimal("100.00"),
    )
    priced_item = PurchaseInvoiceItem.objects.create(
        invoice=inv, product=env["product"], name=env["product"].name_ar,
        quantity=Decimal("1"), unit_price=Decimal("100"), total_price=Decimal("100.00"),
        is_taxable=False, vat_percent=Decimal("0"),
    )
    free_item = PurchaseInvoiceItem.objects.create(
        invoice=inv, product=prod_free, name=prod_free.name_ar,
        quantity=Decimal("2"), unit_price=Decimal("0"), total_price=Decimal("0.00"),
        is_taxable=False, vat_percent=Decimal("0"),
    )
    res_post = env["client"].post(
        f"/api/logistics/purchase-invoices/{inv.pk}/post-to-accounting/",
        {"receive_on_post": False}, format="json", **env["headers"],
    )
    assert res_post.status_code == 201, res_post.content
    inv.refresh_from_db()

    receipt = receive_purchase_invoice(
        inv,
        lines=[
            {"item_id": priced_item.id, "quantity": Decimal("1"), "warehouse_id": env["wh"].id},
            {"item_id": free_item.id, "quantity": Decimal("2"), "warehouse_id": env["wh"].id},
        ],
        user=env["user"], movement_date="2026-06-11", receipt_date="2026-06-11",
    )["receipt"]
    free_rl = receipt.lines.get(item=free_item)

    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": free_rl, "quantity": Decimal("2")}],
        user=env["user"],
    )
    post_goods_return(grr, user=env["user"])
    grr.refresh_from_db()
    assert grr.status == GoodsReturn.STATUS_POSTED
    assert grr.journal is None
    assert not JournalHeader.objects.filter(
        tenant=env["tenant"], reference_type="GOODS_RETURN", reference_id=grr.id,
    ).exists()


# ── G1: استلام بعد مرتجع إرسالية على فاتورة بلا مدين 2110 — يُقسَم بالمتتبَّع لا بالفاتورة كلها ──

def _unposted_invoice(env, specs, *, number):
    """فاتورة شراء غير مرحّلة بلا ضريبة؛ specs = [(product, qty, price)] وتُرجَع بنودها بالترتيب."""
    subtotal = sum((Decimal(str(q)) * Decimal(str(pr)) for _, q, pr in specs), Decimal("0"))
    inv = PurchaseInvoice.objects.create(
        tenant=env["tenant"], invoice_number=number,
        partner=env["supplier"], currency=env["ils"],
        invoice_date="2026-06-10", exchange_rate=Decimal("1"),
        subtotal=subtotal, tax_rate=Decimal("0"), tax_amount=Decimal("0.00"),
        grand_total=subtotal,
    )
    items = []
    for product, q, pr in specs:
        q, pr = Decimal(str(q)), Decimal(str(pr))
        items.append(PurchaseInvoiceItem.objects.create(
            invoice=inv, product=product, name=product.name_ar,
            quantity=q, unit_price=pr, total_price=(q * pr).quantize(Decimal("0.01")),
            is_taxable=False, vat_percent=Decimal("0"),
        ))
    return inv, items


def _inventory_ledger_value(env):
    agg = JournalLine.objects.filter(
        journal__tenant=env["tenant"], account=env["inv_acc"],
    ).aggregate(d=Sum("debit"), c=Sum("credit"))
    return (agg["d"] or Decimal("0")) - (agg["c"] or Decimal("0"))


def _ap_credit_balance(env):
    debit, credit = partner_posted_balance(env["tenant"].TenantID, env["supplier"].id)
    return credit - debit


def _g1_probe_setup(env):
    """فاتورة 3×100 غير مرحّلة ← استلام 2 (يرحّلها) ← مرتجع إرسالية لوحدة واحدة."""
    from logistics.domain.goods_returns import create_goods_return, post_goods_return

    inv, (item,) = _unposted_invoice(env, [(env["product"], 3, 100)], number="INV-G1-1")
    r1 = _receive(env, inv, item, 2, date="2026-06-10")
    inv.refresh_from_db()
    assert inv.is_posted
    assert _ap_credit_balance(env) == Decimal("200")
    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=r1, return_date="2026-06-12",
        lines=[{"receipt_line": r1.lines.get(), "quantity": Decimal("1")}],
        user=env["user"],
    )
    post_goods_return(grr, user=env["user"])
    _, _, open_after_grr = open_goods_clearing(inv)
    assert open_after_grr == Decimal("100.00")
    return inv, item, r1, grr


def test_g1_receive_after_grr_splits_replacement_from_undelivered_remainder():
    env = _setup_company("grr-g1a", "شركة G1 أ")
    inv, item, _r1, _grr = _g1_probe_setup(env)

    # المتبقي 2 = وحدة لم تصل أصلاً (تُدين المورّد بـ100) + وحدة بديلة (تُصفّي 2110)
    r2 = _receive(env, inv, item, 2, date="2026-06-13")

    assert _ap_credit_balance(env) == Decimal("300")
    assert _inventory_ledger_value(env) == Decimal("300.00")
    _, _, open_after = open_goods_clearing(inv)
    assert open_after == Decimal("0.00")
    env["product"].refresh_from_db()
    assert env["product"].avg_cost == Decimal("100.0000")
    rl2 = r2.lines.get()
    assert rl2.replacement_quantity == Decimal("1.0000")
    assert rl2.movement.unit_cost == Decimal("100.0000")


def test_g1_void_replacement_receipt_restores_outstanding_and_can_be_received_again():
    env = _setup_company("grr-g1c", "شركة G1 ج")
    inv, item, _r1, _grr = _g1_probe_setup(env)
    r2 = _receive(env, inv, item, 2, date="2026-06-13")
    assert _ap_credit_balance(env) == Decimal("300")

    void_goods_receipt(r2, user=env["user"])

    _, _, open_after_void = open_goods_clearing(inv)
    assert open_after_void == Decimal("100.00")
    assert _ap_credit_balance(env) == Decimal("200")

    r3 = _receive(env, inv, item, 2, date="2026-06-14")
    assert _ap_credit_balance(env) == Decimal("300")
    assert _inventory_ledger_value(env) == Decimal("300.00")
    _, _, open_final = open_goods_clearing(inv)
    assert open_final == Decimal("0.00")
    assert r3.lines.get().replacement_quantity == Decimal("1.0000")
    env["product"].refresh_from_db()
    assert env["product"].avg_cost == Decimal("100.0000")


def test_g1_second_item_without_grr_is_received_on_normal_path_while_first_is_open():
    from logistics.domain.goods_returns import create_goods_return, post_goods_return

    env = _setup_company("grr-f1", "شركة F1")
    prod2 = Product.objects.create(
        tenant=env["tenant"], sku="GRR-F1-P2", name_ar="بند ثانٍ",
        quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"),
    )
    inv, (item1, item2) = _unposted_invoice(
        env, [(env["product"], 2, 100), (prod2, 1, 100)], number="INV-F1-1",
    )
    # المسار القديم: استلام البند الأول قبل الترحيل يرحّل الفاتورة على المخزون مباشرة بلا مدين 2110
    r1 = _receive(env, inv, item1, 2, date="2026-06-10")
    inv.refresh_from_db()
    assert inv.is_posted
    _, gr_ir_total, gr_ir_open = open_goods_clearing(inv)
    assert gr_ir_total == Decimal("0.00")
    assert gr_ir_open == Decimal("0.00")
    assert _ap_credit_balance(env) == Decimal("200")

    # مرتجع إرسالية للبند الأول يفتح 2110 بقيمة 200 (clearing_unit_cost = 100)
    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=r1, return_date="2026-06-12",
        lines=[{"receipt_line": r1.lines.get(), "quantity": Decimal("2")}],
        user=env["user"],
    )
    post_goods_return(grr, user=env["user"])
    grr_line = grr.lines.get()
    assert grr_line.clearing_unit_cost == Decimal("100.0000")

    # البند الثاني ليس له مرتجع إرسالية: يُستلم على المسار العادي ويُدين المورّد
    r2 = _receive(env, inv, item2, 1, date="2026-06-13")
    rl2 = r2.lines.get()
    assert rl2.replacement_quantity == Decimal("0.0000")
    assert _ap_credit_balance(env) == Decimal("300")
    _, _, open_mid = open_goods_clearing(inv)
    assert open_mid == Decimal("200.00")

    # الاستلام البديل للبند الأول يسعّر الحركة بتكلفة مرتجع الإرسالية ويُغلق 2110 دون مساس بالمورّد
    r_rep = _receive(env, inv, item1, 2, date="2026-06-14")
    rl_rep = r_rep.lines.get()
    rep_mv = rl_rep.movement
    assert rep_mv.unit_cost == grr_line.clearing_unit_cost
    assert rl_rep.replacement_quantity == Decimal("2.0000")
    _, _, open_after = open_goods_clearing(inv)
    assert open_after == Decimal("0.00")
    assert _ap_credit_balance(env) == Decimal("300")


# ── G2: إلغاء مرتجع إرسالية قديم لرقم أُعيد استلامه لا يُفكّ تزامن الكمية والأرقام ──

def _serial_env(username, company):
    env = _setup_company(username, company)
    ps = get_or_create_purchase_settings(env["tenant"])
    ps.serial_entry_mode = SERIAL_MODE_OPTIONAL
    ps.save(update_fields=["serial_entry_mode"])
    env["product"].is_serialized = True
    env["product"].save(update_fields=["is_serialized"])
    return env


def _serial_a_returned_on_grr1(env, tag):
    """inv1 يستلم الرقم A ← GRR-1 يعيده للمورّد. يُرجع (inv1, receipt1, grr1)."""
    from logistics.domain.goods_returns import create_goods_return, post_goods_return

    inv1, item1 = _create_and_post_invoice(
        env, qty="1", price="100", vat="0", number=f"INV-{tag}-1", serials=["SN-A"],
    )
    r1 = _receive(env, inv1, item1, 1)
    grr1 = create_goods_return(
        env["tenant"], invoice=inv1, receipt=r1, return_date="2026-06-12",
        lines=[{"receipt_line": r1.lines.get(), "quantity": Decimal("1"), "serials": ["SN-A"]}],
        user=env["user"],
    )
    post_goods_return(grr1, user=env["user"])
    return inv1, r1, grr1


def _serial_a(env):
    return ProductSerial.objects.get(tenant=env["tenant"], product=env["product"], serial="SN-A")


def test_f4_void_grr1_rejected_when_serial_reactivated_and_returned_again_on_grr2():
    from logistics.domain.goods_returns import (
        create_goods_return,
        post_goods_return,
        void_goods_return,
    )

    env = _serial_env("grr-f4", "شركة F4")
    _inv1, _r1, grr1 = _serial_a_returned_on_grr1(env, "F4")

    inv2, item2 = _create_and_post_invoice(
        env, qty="1", price="100", vat="0", number="INV-F4-2", serials=["SN-A"],
    )
    r2 = _receive(env, inv2, item2, 1, date="2026-06-13", reactivate=True)
    grr2 = create_goods_return(
        env["tenant"], invoice=inv2, receipt=r2, return_date="2026-06-14",
        lines=[{"receipt_line": r2.lines.get(), "quantity": Decimal("1"), "serials": ["SN-A"]}],
        user=env["user"],
    )
    post_goods_return(grr2, user=env["user"])
    grr2_line = grr2.lines.get()
    env["product"].refresh_from_db()
    qty_before = env["product"].quantity_on_hand

    with pytest.raises(ValidationError):
        void_goods_return(grr1, user=env["user"])

    grr1.refresh_from_db()
    assert grr1.status == GoodsReturn.STATUS_POSTED
    env["product"].refresh_from_db()
    assert env["product"].quantity_on_hand == qty_before
    serial_obj = _serial_a(env)
    assert serial_obj.status == ProductSerial.STATUS_RETURNED_SUPPLIER
    assert serial_obj.returned_by_grr_line_id == grr2_line.id


def test_g2_void_grr1_rejected_while_serial_is_reactivated_on_another_invoice():
    from logistics.domain.goods_returns import void_goods_return

    env = _serial_env("grr-g2a", "شركة G2 أ")
    _inv1, _r1, grr1 = _serial_a_returned_on_grr1(env, "G2A")
    inv2, item2 = _create_and_post_invoice(
        env, qty="1", price="100", vat="0", number="INV-G2A-2", serials=["SN-A"],
    )
    _receive(env, inv2, item2, 1, date="2026-06-13", reactivate=True)
    env["product"].refresh_from_db()
    assert env["product"].quantity_on_hand == Decimal("1.0000")

    with pytest.raises(ValidationError) as exc:
        void_goods_return(grr1, user=env["user"])
    assert " ".join(exc.value.messages) == (
        "الرقم التسلسلي SN-A أُعيد استلامه في الفاتورة INV-G2A-2؛ ألغِ ذلك الاستلام أولاً."
    )

    grr1.refresh_from_db()
    assert grr1.status == GoodsReturn.STATUS_POSTED
    env["product"].refresh_from_db()
    assert env["product"].quantity_on_hand == Decimal("1.0000")
    serial_obj = _serial_a(env)
    assert serial_obj.status == ProductSerial.STATUS_IN_STOCK
    assert ProductSerial.objects.filter(
        tenant=env["tenant"], product=env["product"], status=ProductSerial.STATUS_IN_STOCK,
    ).count() == 1


def test_g2_void_reactivating_receipt_first_restores_serial_then_grr1_void_succeeds():
    from logistics.domain.goods_returns import void_goods_return

    env = _serial_env("grr-g2b", "شركة G2 ب")
    _inv1, _r1, grr1 = _serial_a_returned_on_grr1(env, "G2B")
    grr1_line = grr1.lines.get()
    inv2, item2 = _create_and_post_invoice(
        env, qty="1", price="100", vat="0", number="INV-G2B-2", serials=["SN-A"],
    )
    r2 = _receive(env, inv2, item2, 1, date="2026-06-13", reactivate=True)

    void_goods_receipt(r2, user=env["user"])

    serial_obj = _serial_a(env)
    assert serial_obj.status == ProductSerial.STATUS_RETURNED_SUPPLIER
    assert serial_obj.returned_by_grr_line_id == grr1_line.id
    assert serial_obj.purchase_item_id == grr1_line.receipt_line.item_id
    env["product"].refresh_from_db()
    assert env["product"].quantity_on_hand == Decimal("0.0000")

    void_goods_return(grr1, user=env["user"])

    serial_obj = _serial_a(env)
    assert serial_obj.status == ProductSerial.STATUS_IN_STOCK
    env["product"].refresh_from_db()
    in_stock = ProductSerial.objects.filter(
        tenant=env["tenant"], product=env["product"], status=ProductSerial.STATUS_IN_STOCK,
    ).count()
    assert env["product"].quantity_on_hand == Decimal(in_stock) == Decimal("1")


# ── F5: Serial recorded in W1 can be returned from W2 and updates warehouse to W2 ──

def test_f5_explicit_serial_from_w1_returned_from_w2_updates_warehouse():
    from logistics.domain.goods_returns import create_goods_return, post_goods_return

    env = _setup_company("grr-f5", "شركة F5")
    ps = get_or_create_purchase_settings(env["tenant"])
    ps.serial_entry_mode = SERIAL_MODE_OPTIONAL
    ps.save(update_fields=["serial_entry_mode"])
    env["product"].is_serialized = True
    env["product"].save(update_fields=["is_serialized"])

    wh2 = Warehouse.objects.create(tenant=env["tenant"], name="مستودع W2")
    inv, item = _create_and_post_invoice(
        env, qty="1", price="100", vat="0", number="INV-F5-1", serials=["SN-F5-1"],
    )
    receipt = _receive(env, inv, item, 1, wh=env["wh"])
    # تحويل كمي من W1 إلى W2 لا يحدّث ProductSerial.warehouse
    record_stock_movement(
        product=env["product"], movement_type="OUT", quantity=Decimal("1"),
        movement_date="2026-06-12", tenant=env["tenant"], warehouse=env["wh"],
    )
    record_stock_movement(
        product=env["product"], movement_type="IN", quantity=Decimal("1"),
        unit_cost=Decimal("100"), movement_date="2026-06-12",
        tenant=env["tenant"], warehouse=wh2,
    )

    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-13",
        lines=[{
            "receipt_line": receipt.lines.get(),
            "quantity": Decimal("1"),
            "warehouse": wh2,
            "serials": ["SN-F5-1"],
        }],
        user=env["user"],
    )
    post_goods_return(grr, user=env["user"])
    serial_obj = ProductSerial.objects.get(
        tenant=env["tenant"], product=env["product"], serial="SN-F5-1",
    )
    assert serial_obj.status == ProductSerial.STATUS_RETURNED_SUPPLIER
    assert serial_obj.warehouse_id == wh2.id


# ── F6: Zero-value GRR blocked in closed fiscal period ──

def test_f6_zero_value_grr_blocked_in_closed_fiscal_period():
    from logistics.domain.goods_returns import create_goods_return, post_goods_return

    env = _setup_company("grr-f6", "شركة F6")
    prod_free = Product.objects.create(
        tenant=env["tenant"], sku="GRR-F6-FREE", name_ar="بند مجاني F6",
        quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"),
    )
    inv = PurchaseInvoice.objects.create(
        tenant=env["tenant"], invoice_number="INV-F6-1",
        partner=env["supplier"], currency=env["ils"],
        invoice_date="2026-06-10", exchange_rate=Decimal("1"),
        subtotal=Decimal("100.00"), tax_rate=Decimal("0"), tax_amount=Decimal("0.00"),
        grand_total=Decimal("100.00"),
    )
    priced = PurchaseInvoiceItem.objects.create(
        invoice=inv, product=env["product"], name=env["product"].name_ar,
        quantity=Decimal("1"), unit_price=Decimal("100"), total_price=Decimal("100.00"),
        is_taxable=False, vat_percent=Decimal("0"),
    )
    free = PurchaseInvoiceItem.objects.create(
        invoice=inv, product=prod_free, name=prod_free.name_ar,
        quantity=Decimal("1"), unit_price=Decimal("0"), total_price=Decimal("0.00"),
        is_taxable=False, vat_percent=Decimal("0"),
    )
    assert env["client"].post(
        f"/api/logistics/purchase-invoices/{inv.pk}/post-to-accounting/",
        {"receive_on_post": False}, format="json", **env["headers"],
    ).status_code == 201
    inv.refresh_from_db()

    receipt = receive_purchase_invoice(
        inv,
        lines=[
            {"item_id": priced.id, "quantity": Decimal("1"), "warehouse_id": env["wh"].id},
            {"item_id": free.id, "quantity": Decimal("1"), "warehouse_id": env["wh"].id},
        ],
        user=env["user"], movement_date="2026-06-11", receipt_date="2026-06-11",
    )["receipt"]
    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": receipt.lines.get(item=free), "quantity": Decimal("1")}],
        user=env["user"],
    )
    FiscalPeriod.objects.filter(tenant=env["tenant"]).update(is_closed=True)
    with pytest.raises(ValidationError, match="مغلقة"):
        post_goods_return(grr, user=env["user"])


# ── F9: NaN quantity via API returns 400 with error, not 500 ──

def test_f9_nan_quantity_returns_400_not_500():
    env = _setup_company("grr-f9", "شركة F9")
    inv, item = _create_and_post_invoice(env, qty="2", price="100", vat="0")
    receipt = _receive(env, inv, item, 2)
    rl = receipt.lines.get()

    res = env["client"].post(
        "/api/logistics/goods-returns/",
        {
            "invoice": inv.id,
            "receipt": receipt.id,
            "return_date": "2026-06-12",
            "lines": [{"receipt_line": rl.id, "quantity": "NaN"}],
        },
        format="json", **env["headers"],
    )
    assert res.status_code == 400, res.content
    assert "error" in res.json()


# ── F5b: Implicit serial selection across warehouses (W_line -> NULL -> other, newest first) ──

def test_f5_implicit_serial_orders_line_wh_then_null_then_other():
    from logistics.domain.goods_returns import create_goods_return, post_goods_return

    env = _setup_company("grr-f5b", "شركة F5b")
    ps = get_or_create_purchase_settings(env["tenant"])
    ps.serial_entry_mode = SERIAL_MODE_OPTIONAL
    ps.save(update_fields=["serial_entry_mode"])
    env["product"].is_serialized = True
    env["product"].save(update_fields=["is_serialized"])

    wh2 = Warehouse.objects.create(tenant=env["tenant"], name="مستودع F5b-2")
    inv, item = _create_and_post_invoice(
        env, qty="3", price="100", vat="0", number="INV-F5B",
        serials=["SN-OTHER", "SN-NULL", "SN-WH2"],
    )
    receipt = _receive(env, inv, item, 3, wh=env["wh"])
    # نُحدث مستودعات الوحدات: SN-OTHER في W1 (wh)، SN-NULL بلا مستودع، SN-WH2 في wh2
    ProductSerial.objects.filter(
        tenant=env["tenant"], product=env["product"], serial="SN-NULL",
    ).update(warehouse=None)
    ProductSerial.objects.filter(
        tenant=env["tenant"], product=env["product"], serial="SN-WH2",
    ).update(warehouse=wh2)

    # نقل الرصيد إلى wh2 لإتاحة إرجاع 3 وحدات من wh2
    record_stock_movement(
        product=env["product"], movement_type="OUT", quantity=Decimal("3"),
        movement_date="2026-06-12", tenant=env["tenant"], warehouse=env["wh"],
    )
    record_stock_movement(
        product=env["product"], movement_type="IN", quantity=Decimal("3"),
        unit_cost=Decimal("100"), movement_date="2026-06-12",
        tenant=env["tenant"], warehouse=wh2,
    )

    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-13",
        lines=[{
            "receipt_line": receipt.lines.get(),
            "quantity": Decimal("3"),
            "warehouse": wh2,
        }],
        user=env["user"],
    )
    post_goods_return(grr, user=env["user"])
    grr_line = grr.lines.get()
    assert grr_line.serials == ["SN-WH2", "SN-NULL", "SN-OTHER"]
    for sn in ["SN-WH2", "SN-NULL", "SN-OTHER"]:
        obj = ProductSerial.objects.get(tenant=env["tenant"], product=env["product"], serial=sn)
        assert obj.status == ProductSerial.STATUS_RETURNED_SUPPLIER
        assert obj.warehouse_id == wh2.id


# ── F13: StockMovement origin & list queryset annotations ──

def test_f13_grr_movement_origin_is_local_and_list_annotates():
    env = _setup_company("grr-f13", "شركة F13")
    inv, item = _create_and_post_invoice(env, qty="2", price="100", vat="0")
    receipt = _receive(env, inv, item, 2)
    res = env["client"].post(
        "/api/logistics/goods-returns/",
        {
            "invoice": inv.id,
            "receipt": receipt.id,
            "return_date": "2026-06-12",
            "post": True,
            "lines": [{"receipt_line": receipt.lines.get().id, "quantity": "2"}],
        },
        format="json", **env["headers"],
    )
    assert res.status_code == 201, res.content
    grr_id = res.json()["id"]

    mv = StockMovement.objects.get(reference_type="GOODS_RETURN", reference_id=grr_id)
    assert mv.origin == "local"

    mv_res = env["client"].get(
        "/api/inventory/stock-movements/?origin=local", **env["headers"],
    )
    assert mv_res.status_code == 200
    mv_data = mv_res.json()
    mv_rows = mv_data.get("results", mv_data) if isinstance(mv_data, dict) else mv_data
    assert any(r["id"] == mv.id for r in mv_rows)

    list_res = env["client"].get("/api/logistics/goods-returns/", **env["headers"])
    assert list_res.status_code == 200
    list_data = list_res.json()
    list_rows = list_data.get("results", list_data) if isinstance(list_data, dict) else list_data
    row = next(r for r in list_rows if r["id"] == grr_id)
    assert row["lines_count"] == 1
    assert Decimal(row["total_quantity"]) == Decimal("2")


# ── Logging: assertLogs contains GOODS_RETURN:<id> ──

def test_logging_includes_goods_return_correlation_id():
    import unittest
    from logistics.domain.goods_returns import create_goods_return, post_goods_return

    env = _setup_company("grr-log", "شركة تسجيل GRR")
    inv, item = _create_and_post_invoice(env, qty="4", price="100", vat="16")
    receipt = _receive(env, inv, item, 2)
    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": receipt.lines.get(), "quantity": Decimal("2")}],
        user=env["user"],
    )
    tc = unittest.TestCase()
    with tc.assertLogs("logistics.domain.goods_returns", level="INFO") as cm:
        post_goods_return(grr, user=env["user"])
    assert any(f"GOODS_RETURN:{grr.id}" in msg for msg in cm.output)


# ── G3: مرتجع إرسالية لسند استلام مستقل (بلا فاتورة) ──

def _standalone_receipt(env, *, unit_price, qty="3"):
    from logistics.services import create_standalone_goods_receipt

    return create_standalone_goods_receipt(
        env["tenant"], partner=env["supplier"], user=env["user"], receipt_date="2026-06-10",
        lines=[{
            "product_id": env["product"].id, "quantity": Decimal(qty),
            "unit_price": Decimal(unit_price), "warehouse_id": env["wh"].id,
        }],
    )["receipt"]


def test_g3_priced_standalone_receipt_grr_posts_journal_and_void_restores():
    from logistics.domain.goods_returns import (
        create_goods_return,
        post_goods_return,
        void_goods_return,
    )

    env = _setup_company("grr-g3a", "شركة G3 أ")
    receipt = _standalone_receipt(env, unit_price="100", qty="3")
    assert receipt.invoice_id is None
    rl = receipt.lines.get()

    grr = create_goods_return(
        env["tenant"], receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": rl, "quantity": Decimal("2")}],
        user=env["user"],
    )
    assert grr.invoice_id is None
    # مسودة ثانية تُنشأ قبل ترحيل الأولى، فتُرفض عند ترحيلها لا عند إنشائها
    over = create_goods_return(
        env["tenant"], receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": rl, "quantity": Decimal("2")}],
        user=env["user"],
    )
    post_goods_return(grr, user=env["user"])
    grr.refresh_from_db()
    assert grr.status == GoodsReturn.STATUS_POSTED
    assert grr.journal is not None
    assert _journal_lines_map(grr.journal) == {
        GR_IR_ACCOUNT_CODE: (Decimal("200.00"), Decimal("0.00")),
        "1104": (Decimal("0.00"), Decimal("200.00")),
    }
    env["product"].refresh_from_db()
    assert env["product"].quantity_on_hand == Decimal("1.0000")

    # لا يُرجَع أكثر من المتبقي على بند السند
    with pytest.raises(ValidationError, match="تتجاوز المتاح من سطر الإرسالية"):
        post_goods_return(over, user=env["user"])

    void_goods_return(grr, user=env["user"])
    env["product"].refresh_from_db()
    assert env["product"].quantity_on_hand == Decimal("3.0000")
    assert not JournalHeader.objects.filter(
        tenant=env["tenant"], reference_type="GOODS_RETURN", reference_id=grr.id,
    ).exists()
    grr.refresh_from_db()
    assert grr.status == GoodsReturn.STATUS_VOID


def test_g3_unpriced_standalone_receipt_grr_has_no_journal_and_void_restores_stock():
    from logistics.domain.goods_returns import (
        create_goods_return,
        post_goods_return,
        void_goods_return,
    )

    env = _setup_company("grr-g3b", "شركة G3 ب")
    receipt = _standalone_receipt(env, unit_price="0", qty="3")
    rl = receipt.lines.get()

    grr = create_goods_return(
        env["tenant"], receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": rl, "quantity": Decimal("2")}],
        user=env["user"],
    )
    post_goods_return(grr, user=env["user"])
    grr.refresh_from_db()
    assert grr.journal is None
    assert not JournalHeader.objects.filter(
        tenant=env["tenant"], reference_type="GOODS_RETURN", reference_id=grr.id,
    ).exists()
    env["product"].refresh_from_db()
    assert env["product"].quantity_on_hand == Decimal("1.0000")

    void_goods_return(grr, user=env["user"])
    env["product"].refresh_from_db()
    assert env["product"].quantity_on_hand == Decimal("3.0000")


def test_g3_standalone_receipt_grr_rejects_explicit_serials():
    from logistics.domain.goods_returns import create_goods_return

    env = _setup_company("grr-g3c", "شركة G3 ج")
    receipt = _standalone_receipt(env, unit_price="100", qty="2")
    with pytest.raises(ValidationError) as exc:
        create_goods_return(
            env["tenant"], receipt=receipt, return_date="2026-06-12",
            lines=[{"receipt_line": receipt.lines.get(), "quantity": Decimal("1"), "serials": ["X-1"]}],
            user=env["user"],
        )
    assert "تسلسلية" in " ".join(exc.value.messages)


# ── G4: أرقام تسلسلية لمنتج غير متتبَّع → 400 لا حفظ صامت ──

def test_g4_serials_for_untracked_product_rejected_with_400():
    env = _setup_company("grr-g4", "شركة G4")
    inv, item = _create_and_post_invoice(env, qty="2", price="100", vat="0")
    receipt = _receive(env, inv, item, 2)

    res = env["client"].post(
        "/api/logistics/goods-returns/",
        {
            "invoice": inv.id, "receipt": receipt.id, "return_date": "2026-06-12",
            "lines": [{"receipt_line": receipt.lines.get().id, "quantity": "1", "serials": ["NOPE-1"]}],
        },
        format="json", **env["headers"],
    )
    assert res.status_code == 400, res.content
    assert res.json()["error"].endswith(".")
    assert not GoodsReturn.objects.filter(tenant=env["tenant"]).exists()


# ── G7: رسالة إلغاء المرتجع حين يكون السبب استلاماً بديلاً ──

def test_g7_void_grr_names_tracked_replacement_receipt():
    from logistics.domain.goods_returns import (
        create_goods_return,
        post_goods_return,
        void_goods_return,
    )

    env = _setup_company("grr-g7a", "شركة G7 أ")
    inv, (item,) = _unposted_invoice(env, [(env["product"], 2, 100)], number="INV-G7A-1")
    r1 = _receive(env, inv, item, 2, date="2026-06-10")
    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=r1, return_date="2026-06-12",
        lines=[{"receipt_line": r1.lines.get(), "quantity": Decimal("1")}],
        user=env["user"],
    )
    post_goods_return(grr, user=env["user"])
    r_rep = _receive(env, inv, item, 1, date="2026-06-13")
    assert r_rep.lines.get().replacement_quantity == Decimal("1.0000")

    with pytest.raises(ValidationError) as exc:
        void_goods_return(grr, user=env["user"])
    msg = " ".join(exc.value.messages)
    assert f"ألغِ إرسالية الاستلام البديلة {r_rep.receipt_number} أولاً." in msg
    assert "مرتجع الفاتورة" not in msg


def test_g7_void_grr_names_later_receipt_on_normal_invoice_without_invoice_return():
    from logistics.domain.goods_returns import (
        create_goods_return,
        post_goods_return,
        void_goods_return,
    )

    env = _setup_company("grr-g7b", "شركة G7 ب")
    inv, item = _create_and_post_invoice(env, qty="2", price="100", vat="0", number="INV-G7B-1")
    r1 = _receive(env, inv, item, 2)
    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=r1, return_date="2026-06-12",
        lines=[{"receipt_line": r1.lines.get(), "quantity": Decimal("1")}],
        user=env["user"],
    )
    post_goods_return(grr, user=env["user"])
    r_rep = _receive(env, inv, item, 1, date="2026-06-13")

    with pytest.raises(ValidationError) as exc:
        void_goods_return(grr, user=env["user"])
    msg = " ".join(exc.value.messages)
    assert f"ألغِ إرسالية الاستلام اللاحقة {r_rep.receipt_number} أولاً." in msg
    assert "البديلة" not in msg
    assert "مرتجع الفاتورة" not in msg


# ── G5: واجهة المرتجعات — لا PUT/PATCH، ومرشّحات الاستعلام غير الرقمية ──

def test_g5_put_patch_not_allowed_and_garbage_filters_return_empty():
    from logistics.domain.goods_returns import create_goods_return

    env = _setup_company("grr-g5", "شركة G5")
    inv, item = _create_and_post_invoice(env, qty="2", price="100", vat="0", number="INV-G5-1")
    receipt = _receive(env, inv, item, 2)
    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": receipt.lines.get(), "quantity": Decimal("1")}],
        user=env["user"],
    )
    client, headers = env["client"], env["headers"]
    url = f"/api/logistics/goods-returns/{grr.id}/"
    assert client.put(url, {}, format="json", **headers).status_code == 405
    assert client.patch(url, {}, format="json", **headers).status_code == 405

    res = client.get("/api/logistics/goods-returns/?invoice=abc", **headers)
    assert res.status_code == 200
    data = res.json()
    assert (data.get("results", data) if isinstance(data, dict) else data) == []
    res = client.get(f"/api/logistics/goods-returns/?invoice={inv.id}", **headers)
    data = res.json()
    assert len(data.get("results", data) if isinstance(data, dict) else data) == 1


# ── Fix round 3 ──

def _required_serial_env(username, company, *, mode=SERIAL_MODE_REQUIRED):
    env = _setup_company(username, company)
    ps = get_or_create_purchase_settings(env["tenant"])
    ps.serial_entry_mode = mode
    ps.save(update_fields=["serial_entry_mode"])
    env["product"].is_serialized = True
    env["product"].save(update_fields=["is_serialized"])
    return env


def _post_grr(env, *, invoice, receipt, receipt_line, qty, serials=None, date="2026-06-12"):
    from logistics.domain.goods_returns import create_goods_return, post_goods_return

    row = {"receipt_line": receipt_line, "quantity": Decimal(str(qty))}
    if serials is not None:
        row["serials"] = serials
    grr = create_goods_return(
        env["tenant"], invoice=invoice, receipt=receipt, return_date=date,
        lines=[row], user=env["user"],
    )
    post_goods_return(grr, user=env["user"])
    grr.refresh_from_db()
    return grr


def _receive_lines(env, inv, rows, *, date="2026-06-13", reactivate=False):
    kwargs = {"reactivate_returned_serials": True} if reactivate else {}
    return receive_purchase_invoice(
        inv,
        lines=[
            {"item_id": item.id, "quantity": Decimal(str(q)), "warehouse_id": env["wh"].id}
            for item, q in rows
        ],
        user=env["user"], movement_date=date, receipt_date=date, **kwargs,
    )["receipt"]


def _in_stock_serials(env):
    return ProductSerial.objects.filter(
        tenant=env["tenant"], product=env["product"], status=ProductSerial.STATUS_IN_STOCK,
    ).count()


def _stock_qty(env):
    env["product"].refresh_from_db()
    return int(env["product"].quantity_on_hand)


def _same_invoice_s1_returned(env, tag):
    """فاتورة 2 بالرقمين S1/S2 ← R1 يستلم 2 ← مرتجع إرسالية يعيد S1 صراحةً."""
    inv, item = _create_and_post_invoice(
        env, qty="2", price="100", vat="0", number=f"INV-{tag}-1", serials=["S1", "S2"],
    )
    r1 = _receive(env, inv, item, 2)
    grr = _post_grr(env, invoice=inv, receipt=r1, receipt_line=r1.lines.get(), qty=1, serials=["S1"])
    return inv, item, r1, grr


def _serial(env, value):
    return ProductSerial.objects.get(tenant=env["tenant"], product=env["product"], serial=value)


# F1 — بديل منتجٍ مرقّم على الفاتورة نفسها لا يُدخل وحدةً بلا رقم

def test_f1_required_replacement_without_flag_rejects_returned_serial_and_writes_nothing():
    env = _required_serial_env("grr-f1a", "شركة F1 أ")
    inv, item, _r1, _grr = _same_invoice_s1_returned(env, "F1A")
    receipts_before = GoodsReceipt.objects.filter(tenant=env["tenant"]).count()
    assert _stock_qty(env) == 1 and _in_stock_serials(env) == 1

    with pytest.raises(ValidationError) as exc:
        _receive(env, inv, item, 1, date="2026-06-13")
    msg = " ".join(exc.value.messages)
    assert "S1" in msg
    assert "أُعيدت إلى المورّد" in msg

    assert _stock_qty(env) == 1
    assert _in_stock_serials(env) == 1
    assert _serial(env, "S1").status == ProductSerial.STATUS_RETURNED_SUPPLIER
    assert GoodsReceipt.objects.filter(tenant=env["tenant"]).count() == receipts_before


def test_f1_required_replacement_with_flag_reactivates_s1_on_same_item():
    env = _required_serial_env("grr-f1b", "شركة F1 ب")
    inv, item, _r1, _grr = _same_invoice_s1_returned(env, "F1B")

    _receive(env, inv, item, 1, date="2026-06-13", reactivate=True)

    s1 = _serial(env, "S1")
    assert s1.status == ProductSerial.STATUS_IN_STOCK
    assert s1.purchase_item_id == item.id
    assert _stock_qty(env) == 2
    assert _in_stock_serials(env) == _stock_qty(env)


def test_f1_optional_replacement_never_leaves_stock_and_serials_out_of_sync():
    env = _required_serial_env("grr-f1c", "شركة F1 ج", mode=SERIAL_MODE_OPTIONAL)
    inv, item, _r1, _grr = _same_invoice_s1_returned(env, "F1C")

    with pytest.raises(ValidationError) as exc:
        _receive(env, inv, item, 1, date="2026-06-13")
    assert "S1" in " ".join(exc.value.messages)
    assert _stock_qty(env) == _in_stock_serials(env) == 1

    _receive(env, inv, item, 1, date="2026-06-13", reactivate=True)
    assert _stock_qty(env) == _in_stock_serials(env) == 2


def test_f1_receive_endpoint_accepts_reactivate_flag_and_rejects_non_bool():
    env = _required_serial_env("grr-f1d", "شركة F1 د")
    inv, item, _r1, _grr = _same_invoice_s1_returned(env, "F1D")
    url = f"/api/logistics/purchase-invoices/{inv.id}/receive/"
    body = {"lines": [{"item_id": item.id, "quantity": "1", "warehouse_id": env["wh"].id}]}

    res = env["client"].post(url, {**body, "reactivate_returned_serials": "maybe"}, format="json", **env["headers"])
    assert res.status_code == 400, res.content
    assert "reactivate_returned_serials" in res.json()["error"]

    res = env["client"].post(url, body, format="json", **env["headers"])
    assert res.status_code == 400, res.content
    assert "S1" in res.json()["error"]

    res = env["client"].post(url, {**body, "reactivate_returned_serials": True}, format="json", **env["headers"])
    assert res.status_code == 200, res.content
    assert _serial(env, "S1").status == ProductSerial.STATUS_IN_STOCK
    assert _in_stock_serials(env) == _stock_qty(env) == 2


# F2 — إلغاء الإرسالية يحرّر وحداتها هي لا أحدث المعرّفات

def test_f2_void_receipt_releases_its_own_reactivated_unit_across_invoices():
    from logistics.domain.goods_returns import void_goods_return

    env = _serial_env("grr-f2a", "شركة F2 أ")
    _inv1, r1_inv1, grr1 = _serial_a_returned_on_grr1(env, "F2A")
    assert _stock_qty(env) == _in_stock_serials(env) == 0

    inv2, item2 = _create_and_post_invoice(
        env, qty="2", price="100", vat="0", number="INV-F2A-2", serials=["SN-A", "SN-B9"],
    )
    r1 = _receive(env, inv2, item2, 1, date="2026-06-13", reactivate=True)
    assert _serial(env, "SN-A").received_by_receipt_line_id == r1.lines.get().id
    assert _stock_qty(env) == _in_stock_serials(env) == 1
    r2 = _receive(env, inv2, item2, 1, date="2026-06-14")
    sn_b9 = _serial(env, "SN-B9")
    assert sn_b9.received_by_receipt_line_id == r2.lines.get().id
    assert _stock_qty(env) == _in_stock_serials(env) == 2

    void_goods_receipt(r1, user=env["user"])

    sn_b9.refresh_from_db()
    assert sn_b9.status == ProductSerial.STATUS_IN_STOCK
    assert sn_b9.received_by_receipt_line_id == r2.lines.get().id
    sn_a = _serial(env, "SN-A")
    assert sn_a.status == ProductSerial.STATUS_RETURNED_SUPPLIER
    assert sn_a.received_by_receipt_line_id == r1_inv1.lines.get().id
    assert _stock_qty(env) == _in_stock_serials(env) == 1

    void_goods_return(grr1, user=env["user"])
    grr1.refresh_from_db()
    assert grr1.status == GoodsReturn.STATUS_VOID
    assert _serial(env, "SN-A").status == ProductSerial.STATUS_IN_STOCK
    assert _stock_qty(env) == _in_stock_serials(env) == 2


def test_f2_void_same_invoice_replacement_restores_s1_and_keeps_s2():
    from logistics.domain.goods_returns import void_goods_return

    env = _required_serial_env("grr-f2b", "شركة F2 ب")
    inv, item, r1, grr = _same_invoice_s1_returned(env, "F2B")
    r2 = _receive(env, inv, item, 1, date="2026-06-13", reactivate=True)
    assert _stock_qty(env) == _in_stock_serials(env) == 2

    void_goods_receipt(r2, user=env["user"])

    s1, s2 = _serial(env, "S1"), _serial(env, "S2")
    assert s1.status == ProductSerial.STATUS_RETURNED_SUPPLIER
    assert s1.received_by_receipt_line_id == r1.lines.get().id
    assert s2.status == ProductSerial.STATUS_IN_STOCK
    assert _stock_qty(env) == _in_stock_serials(env) == 1

    void_goods_return(grr, user=env["user"])
    assert _serial(env, "S1").status == ProductSerial.STATUS_IN_STOCK
    assert _stock_qty(env) == _in_stock_serials(env) == 2


# F3 — دائن 2110 للبديل دقيق بما دائنته البدائل فعلاً

def _raw_gr_ir(env):
    agg = JournalLine.objects.filter(
        journal__tenant=env["tenant"], account=env["gr_ir"],
    ).aggregate(d=Sum("debit"), c=Sum("credit"))
    return (agg["d"] or Decimal("0")) - (agg["c"] or Decimal("0"))


def _second_product(env, sku):
    return Product.objects.create(
        tenant=env["tenant"], sku=sku, name_ar=f"منتج-{sku}",
        quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"),
    )


def test_f3_repeating_clearing_cost_two_items_partial_replacements_close_2110_exactly():
    env = _setup_company("grr-f3a", "شركة F3 أ")
    prod_b = _second_product(env, "F3A-B")
    inv, (item_a, item_b) = _unposted_invoice(
        env, [(env["product"], 3, "66.6667"), (prod_b, 3, "66.6667")], number="INV-F3A-1",
    )
    r0 = _receive_lines(env, inv, [(item_a, 3), (item_b, 3)], date="2026-06-10")
    inv.refresh_from_db()
    line_a, line_b = r0.lines.get(item=item_a), r0.lines.get(item=item_b)

    def open_2110():
        return open_goods_clearing(inv)[2]

    # تكلفة الوحدة 66.6667: مرتجع وحدتين يُقيَّد 133.33 وكل وحدة منفردة 66.67، فاكتمال
    # بديل A أول مرة يُسوّى كسراً (66.66) — والمعادلة القديمة تنساه حين يُفتح A من جديد.
    _post_grr(env, invoice=inv, receipt=r0, receipt_line=line_a, qty=2)
    assert open_2110() == Decimal("133.33")
    _post_grr(env, invoice=inv, receipt=r0, receipt_line=line_b, qty=1)
    assert open_2110() == Decimal("200.00")
    rep1 = _receive_lines(env, inv, [(item_a, 1)])
    assert rep1.lines.get().replacement_value == Decimal("66.6700")
    assert open_2110() == Decimal("133.33")
    rep2 = _receive_lines(env, inv, [(item_a, 1)])
    assert rep2.lines.get().replacement_value == Decimal("66.6600")
    # بديل A اكتمل: ما بقي = قيمة وحدة B المعلّقة بالضبط
    assert open_2110() == Decimal("66.67")
    _post_grr(env, invoice=inv, receipt=r0, receipt_line=line_a, qty=1, date="2026-06-14")
    assert open_2110() == Decimal("133.34")
    _receive_lines(env, inv, [(item_a, 1)], date="2026-06-15")
    assert open_2110() == Decimal("66.67")
    _receive_lines(env, inv, [(item_b, 1)], date="2026-06-16")
    assert open_2110() == Decimal("0")
    assert _raw_gr_ir(env) == Decimal("0")
    assert _inventory_ledger_value(env) == _ap_credit_balance(env) == Decimal("400.00")


def test_f3_two_grrs_with_different_clearing_cost_credit_exactly_what_was_debited():
    from django.db.models import F

    env = _setup_company("grr-f3b", "شركة F3 ب")
    prod_b = _second_product(env, "F3B-B")
    inv, (item_a, item_b) = _unposted_invoice(
        env, [(env["product"], 3, 100), (prod_b, 1, 100)], number="INV-F3B-1",
    )
    r0 = _receive_lines(env, inv, [(item_a, 3), (item_b, 1)], date="2026-06-10")
    inv.refresh_from_db()
    line_a, line_b = r0.lines.get(item=item_a), r0.lines.get(item=item_b)

    _post_grr(env, invoice=inv, receipt=r0, receipt_line=line_b, qty=1)
    _post_grr(env, invoice=inv, receipt=r0, receipt_line=line_a, qty=1)
    rep1 = _receive_lines(env, inv, [(item_a, 1)])
    assert rep1.lines.get().replacement_value == Decimal("100.0000")
    grr2 = _post_grr(env, invoice=inv, receipt=r0, receipt_line=line_a, qty=1, date="2026-06-14")
    # لا مسار واقعياً في الاختبار يعطي مرتجعَين بتكلفة تصفية مختلفة لنفس البند،
    # فتُبنى تكلفة سطر المرتجع الثاني وقيده معاً متّسقَين: 150 مدين 2110 / 150 دائن مخزون.
    grr2.lines.update(clearing_unit_cost=Decimal("150"))
    JournalLine.objects.filter(journal=grr2.journal, account=env["gr_ir"]).update(debit=F("debit") + 50)
    JournalLine.objects.filter(journal=grr2.journal, account=env["inv_acc"]).update(credit=F("credit") + 50)
    assert open_goods_clearing(inv)[2] == Decimal("250.00")

    rep2 = _receive_lines(env, inv, [(item_a, 1)], date="2026-06-15")
    assert rep2.lines.get().replacement_value == Decimal("150.0000")
    assert open_goods_clearing(inv)[2] == Decimal("100.00")

    _receive_lines(env, inv, [(item_b, 1)], date="2026-06-16")
    assert open_goods_clearing(inv)[2] == Decimal("0")
    assert _raw_gr_ir(env) == Decimal("0")


# S2 — مرتجعٌ يظهر بين القراءة الأولى وقفل الإرسالية يُكتشف

def test_s2_void_standalone_receipt_rechecks_grrs_after_receipt_lock():
    from unittest import mock

    from logistics.domain.goods_returns import create_goods_return

    env = _setup_company("grr-s2", "شركة S2")
    receipt = _standalone_receipt(env, unit_price="100", qty="3")
    original = GoodsReceipt.objects.select_for_update
    created = {}

    def racing_select_for_update(*args, **kwargs):
        if not created:
            created["grr"] = None
            created["grr"] = create_goods_return(
                env["tenant"], receipt=receipt, return_date="2026-06-12",
                lines=[{"receipt_line": receipt.lines.get(), "quantity": Decimal("1")}],
                user=env["user"],
            )
        return original(*args, **kwargs)

    with mock.patch.object(GoodsReceipt.objects, "select_for_update", racing_select_for_update):
        with pytest.raises(ValidationError) as exc:
            void_goods_receipt(receipt, user=env["user"])
    assert f"احذف مسودة مرتجع الإرسالية {created['grr'].return_number} أولاً." in " ".join(exc.value.messages)
    assert GoodsReceipt.objects.filter(pk=receipt.pk).exists()


# F5 — رفض الإلغاء بسبب مرتجع مرحّل يُسجَّل تحذيراً

def test_f5_void_receipt_and_unpost_blocked_by_posted_grr_log_warning():
    import unittest

    env = _setup_company("grr-f5log", "شركة F5 سجل")
    inv, item = _create_and_post_invoice(env, qty="2", price="100", vat="0", number="INV-F5L-1")
    receipt = _receive(env, inv, item, 2)
    grr = _post_grr(env, invoice=inv, receipt=receipt, receipt_line=receipt.lines.get(), qty=1)
    tc = unittest.TestCase()

    with tc.assertLogs("logistics.services", level="WARNING") as cm:
        with pytest.raises(ValidationError):
            void_goods_receipt(receipt, user=env["user"])
    out = "\n".join(cm.output)
    assert receipt.receipt_number in out and grr.return_number in out and "INV-F5L-1" in out

    with tc.assertLogs("logistics.views", level="WARNING") as cm:
        res = env["client"].post(
            f"/api/logistics/purchase-invoices/{inv.id}/unpost/", {}, format="json", **env["headers"],
        )
    assert res.status_code == 400, res.content
    assert "ألغِ المرحّل منها واحذف المسودات أولاً." in res.json()["error"]
    out = "\n".join(cm.output)
    assert "INV-F5L-1" in out and grr.return_number in out


# S3 — حذف مسودة مرتجع رُحّلت بعد قراءتها يُرفض

def test_s3_destroy_stale_draft_grr_that_was_posted_meanwhile_is_rejected():
    from unittest import mock

    from logistics.domain.goods_returns import create_goods_return, post_goods_return
    from logistics.views.goods_returns import GoodsReturnViewSet

    env = _setup_company("grr-s3", "شركة S3")
    inv, item = _create_and_post_invoice(env, qty="2", price="100", vat="0", number="INV-S3-1")
    receipt = _receive(env, inv, item, 2)
    grr = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": receipt.lines.get(), "quantity": Decimal("1")}],
        user=env["user"],
    )
    stale = GoodsReturn.objects.get(pk=grr.pk)
    post_goods_return(grr, user=env["user"])
    assert stale.status == GoodsReturn.STATUS_DRAFT

    with mock.patch.object(GoodsReturnViewSet, "get_object", return_value=stale):
        res = env["client"].delete(f"/api/logistics/goods-returns/{grr.id}/", **env["headers"])
    assert res.status_code == 400, res.content
    assert "مرحّل أو ملغى" in res.json()["error"]
    grr.refresh_from_db()
    assert grr.status == GoodsReturn.STATUS_POSTED


# F6 — المرتجعات الملغاة لا تمنع تعديل بنود الفاتورة بعد التراجع ولا حذفها

def _f6_unposted_with_void_grr(env, tag):
    from logistics.domain.goods_returns import void_goods_return

    prod_b = _second_product(env, f"{tag}-B")
    inv, (item_a, item_b) = _unposted_invoice(
        env, [(env["product"], 2, 100), (prod_b, 1, 50)], number=f"INV-{tag}-1",
    )
    r0 = _receive_lines(env, inv, [(item_a, 2), (item_b, 1)], date="2026-06-10")
    inv.refresh_from_db()
    grr = _post_grr(env, invoice=inv, receipt=r0, receipt_line=r0.lines.get(item=item_a), qty=1)
    void_goods_return(grr, user=env["user"])
    res = env["client"].post(
        f"/api/logistics/purchase-invoices/{inv.id}/unpost/", {}, format="json", **env["headers"],
    )
    assert res.status_code == 200, res.content
    return inv, item_a, item_b, prod_b, grr


def test_f6_edit_after_unpost_removing_item_with_void_grr_detaches_it():
    env = _setup_company("grr-f6a", "شركة F6 أ")
    inv, item_a, item_b, prod_b, grr = _f6_unposted_with_void_grr(env, "F6A")

    res = env["client"].patch(
        f"/api/logistics/purchase-invoices/{inv.id}/",
        {"items": [{"id": item_b.id, "product": prod_b.id, "name": prod_b.name_ar,
                    "quantity": "1", "unit_price": "50", "total_price": "50"}]},
        format="json", **env["headers"],
    )
    assert res.status_code == 200, res.content[:400]
    assert not PurchaseInvoiceItem.objects.filter(pk=item_a.pk).exists()
    line = GoodsReturnLine.objects.get(goods_return=grr)
    assert line.item_id is None
    assert line.product_id == env["product"].id
    assert line.quantity == Decimal("1.0000")
    grr.refresh_from_db()
    assert grr.status == GoodsReturn.STATUS_VOID


def test_f6_delete_draft_invoice_with_void_grr_keeps_grr_history():
    env = _setup_company("grr-f6b", "شركة F6 ب")
    inv, _item_a, _item_b, _prod_b, grr = _f6_unposted_with_void_grr(env, "F6B")

    res = env["client"].delete(f"/api/logistics/purchase-invoices/{inv.id}/", **env["headers"])
    assert res.status_code == 204, res.content[:400]
    assert not PurchaseInvoice.objects.filter(pk=inv.pk).exists()
    grr.refresh_from_db()
    assert grr.invoice_id is None
    assert grr.status == GoodsReturn.STATUS_VOID
    line = grr.lines.get()
    assert line.item_id is None
    assert line.product_id == env["product"].id
    assert line.quantity == Decimal("1.0000")


def test_f6_delete_draft_invoice_refused_with_400_when_non_void_grr_references_it():
    env = _setup_company("grr-f6c", "شركة F6 ج")
    inv, _item_a, _item_b, _prod_b, grr = _f6_unposted_with_void_grr(env, "F6C")
    # مسودة مرتجعٍ ما زالت مسجّلة على الفاتورة (يُصطنع وضعها بالـORM) — تُمنع برسالة لا بـ500.
    GoodsReturn.objects.filter(pk=grr.pk).update(status=GoodsReturn.STATUS_DRAFT)

    res = env["client"].delete(f"/api/logistics/purchase-invoices/{inv.id}/", **env["headers"])
    assert res.status_code == 400, res.content[:400]
    assert grr.return_number in res.json()["detail"]
    assert PurchaseInvoice.objects.filter(pk=inv.pk).exists()


# ── Fix round 4 ──

# R4-F1 — قيد المرتجع وتكلفته المخزّنة متّفقان بالبناء، فيُغلق 2110 الخام بلا كسر

def _r4_rounding_invoice(env, *, total, number, qty=300):
    """فاتورة غير مرحّلة: بندٌ واحد إجماليه `total` على `qty` وحدة (سعر الوحدة كسرٌ لا ينتهي)."""
    q, total = Decimal(str(qty)), Decimal(str(total))
    inv = PurchaseInvoice.objects.create(
        tenant=env["tenant"], invoice_number=number,
        partner=env["supplier"], currency=env["ils"],
        invoice_date="2026-06-10", exchange_rate=Decimal("1"),
        subtotal=total, tax_rate=Decimal("0"), tax_amount=Decimal("0.00"), grand_total=total,
    )
    item = PurchaseInvoiceItem.objects.create(
        invoice=inv, product=env["product"], name=env["product"].name_ar,
        quantity=q, unit_price=(total / q).quantize(Decimal("0.0001")), total_price=total,
        is_taxable=False, vat_percent=Decimal("0"),
    )
    return inv, item


@pytest.mark.parametrize(
    "total,grr_qty",
    [("1000.00", 300), ("200.00", 300), ("1000.00", 299), ("200.00", 299)],
)
def test_r4_f1_grr_and_replacement_close_raw_2110_to_the_cent(total, grr_qty):
    from decimal import ROUND_HALF_UP

    tag = f"{total.split('.')[0]}-{grr_qty}"
    env = _setup_company(f"grr-r4f1-{tag}", f"شركة R4 F1 {tag}")
    inv, item = _r4_rounding_invoice(env, total=total, number=f"INV-R4F1-{tag}")
    r0 = _receive(env, inv, item, 300, date="2026-06-10")
    inv.refresh_from_db()
    assert inv.is_posted

    grr = _post_grr(env, invoice=inv, receipt=r0, receipt_line=r0.lines.get(), qty=grr_qty)
    gl = grr.lines.get()
    grr_debit = JournalLine.objects.filter(
        journal=grr.journal, account=env["gr_ir"],
    ).aggregate(d=Sum("debit"))["d"]
    # القيد = الكمية × التكلفة المخزّنة مقرّبةً للقرش — وهو نفسه ما يعيد الاستلام البديل بناءه
    assert grr_debit == (Decimal(grr_qty) * gl.clearing_unit_cost).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP,
    )

    _receive(env, inv, item, grr_qty, date="2026-06-13")

    assert open_goods_clearing(inv)[2] == Decimal("0")
    assert _raw_gr_ir(env) == Decimal("0")
    assert _inventory_ledger_value(env) == _ap_credit_balance(env)


# R4-F2 — لا يُلغى مرتجع إرسالية استُلم بديله (فاتورة grr_only)

def _r4_grr_only_replaced(env, tag, *, q=4, receive=2, grr_qtys=(1,)):
    """فاتورة q×100 غير مرحّلة ← استلام `receive` ← مرتجعات `grr_qtys` ← استلام بديل لوحدة."""
    inv, (item,) = _unposted_invoice(env, [(env["product"], q, 100)], number=f"INV-{tag}-1")
    r0 = _receive(env, inv, item, receive, date="2026-06-10")
    inv.refresh_from_db()
    grrs = [
        _post_grr(env, invoice=inv, receipt=r0, receipt_line=r0.lines.get(), qty=g)
        for g in grr_qtys
    ]
    r_rep = _receive(env, inv, item, 1, date="2026-06-13")
    assert r_rep.lines.get().replacement_quantity == Decimal("1.0000")
    return inv, item, r0, grrs, r_rep


def test_r4_f2_void_grr_after_its_replacement_was_received_is_rejected(caplog):
    from logistics.domain.goods_returns import void_goods_return

    env = _setup_company("grr-r4f2a", "شركة R4 F2 أ")
    _inv, _item, _r0, (grr,), r_rep = _r4_grr_only_replaced(env, "R4F2A")
    assert _raw_gr_ir(env) == Decimal("0")
    assert _stock_qty(env) == 2

    with caplog.at_level(logging.WARNING, logger="logistics.domain.goods_returns"):
        with pytest.raises(ValidationError) as exc:
            void_goods_return(grr, user=env["user"])
    assert exc.value.messages == [
        f"لا يمكن إلغاء مرتجع الإرسالية {grr.return_number}: استُلمت بضاعة بديلة عنه في "
        f"إرسالية الاستلام البديلة {r_rep.receipt_number} — ألغِ الإرسالية البديلة أولاً."
    ]
    assert grr.return_number in caplog.text
    grr.refresh_from_db()
    assert grr.status == GoodsReturn.STATUS_POSTED
    assert _raw_gr_ir(env) == Decimal("0")
    assert _stock_qty(env) == 2


def test_r4_f2_void_replacement_receipt_first_then_grr_void_succeeds():
    from logistics.domain.goods_returns import void_goods_return

    env = _setup_company("grr-r4f2b", "شركة R4 F2 ب")
    _inv, _item, _r0, (grr,), r_rep = _r4_grr_only_replaced(env, "R4F2B")

    void_goods_receipt(r_rep, user=env["user"])
    void_goods_return(grr, user=env["user"])

    grr.refresh_from_db()
    assert grr.status == GoodsReturn.STATUS_VOID
    assert _raw_gr_ir(env) == Decimal("0")
    assert _stock_qty(env) == 2
    assert _inventory_ledger_value(env) == _ap_credit_balance(env) == Decimal("200.00")


@pytest.mark.parametrize("which", [0, 1])
def test_r4_f2_two_grrs_one_replacement_either_grr_can_be_voided(which):
    from logistics.domain.goods_returns import void_goods_return

    env = _setup_company(f"grr-r4f2c{which}", f"شركة R4 F2 ج{which}")
    _inv, _item, _r0, grrs, _r_rep = _r4_grr_only_replaced(
        env, f"R4F2C{which}", receive=3, grr_qtys=(1, 1),
    )

    void_goods_return(grrs[which], user=env["user"])

    grrs[which].refresh_from_db()
    assert grrs[which].status == GoodsReturn.STATUS_VOID
    assert _raw_gr_ir(env) == Decimal("0")
    assert _stock_qty(env) == 3


# R4-F4 — واجهة الإرساليات تمرّر علم إعادة تفعيل الأرقام المُعادة

def test_r4_f4_edit_replacement_receipt_with_reactivate_flag_relinks_s1():
    env = _required_serial_env("grr-r4f4", "شركة R4 F4")
    ps = get_or_create_purchase_settings(env["tenant"])
    ps.allow_edit_receipt = True
    ps.save(update_fields=["allow_edit_receipt"])
    inv, item, _r1, _grr = _same_invoice_s1_returned(env, "R4F4")
    r2 = _receive(env, inv, item, 1, date="2026-06-13", reactivate=True)
    assert _serial(env, "S1").status == ProductSerial.STATUS_IN_STOCK
    url = f"/api/logistics/goods-receipts/{r2.id}/"
    body = {
        "invoice": inv.id, "receipt_date": "2026-06-14",
        "lines": [{"item_id": item.id, "quantity": "1", "warehouse_id": env["wh"].id}],
    }

    res = env["client"].put(
        url, {**body, "reactivate_returned_serials": "maybe"}, format="json", **env["headers"],
    )
    assert res.status_code == 400, res.content
    assert "reactivate_returned_serials" in res.json()["error"]
    assert GoodsReceipt.objects.filter(pk=r2.pk).exists()

    res = env["client"].put(
        url, {**body, "reactivate_returned_serials": True}, format="json", **env["headers"],
    )
    assert res.status_code == 200, res.content
    new_line = GoodsReceipt.objects.get(pk=res.json()["id"]).lines.get()
    s1 = _serial(env, "S1")
    assert s1.status == ProductSerial.STATUS_IN_STOCK
    assert s1.received_by_receipt_line_id == new_line.id
    assert _in_stock_serials(env) == _stock_qty(env) == 2


# 5(b) — الاستلام التلقائي مع الترحيل يربط الأرقام ببند إرساليته

def test_r4_5b_auto_receive_on_post_links_serials_to_receipt_line():
    env = _serial_env("grr-r4s5b", "شركة R4 S5 ب")
    inv = PurchaseInvoice.objects.create(
        tenant=env["tenant"], invoice_number="INV-R4S5B-1",
        partner=env["supplier"], currency=env["ils"],
        invoice_date="2026-06-10", exchange_rate=Decimal("1"),
        subtotal=Decimal("200.00"), tax_rate=Decimal("0"), tax_amount=Decimal("0.00"),
        grand_total=Decimal("200.00"),
    )
    PurchaseInvoiceItem.objects.create(
        invoice=inv, product=env["product"], name=env["product"].name_ar,
        quantity=Decimal("2"), unit_price=Decimal("100"), total_price=Decimal("200.00"),
        is_taxable=False, vat_percent=Decimal("0"), serials=["AR-1", "AR-2"],
    )
    res = env["client"].post(
        f"/api/logistics/purchase-invoices/{inv.pk}/post-to-accounting/",
        {"receive_on_post": True}, format="json", **env["headers"],
    )
    assert res.status_code == 201, res.content

    receipt = GoodsReceipt.objects.get(tenant=env["tenant"], invoice=inv)
    line = receipt.lines.get()
    serials = list(ProductSerial.objects.filter(tenant=env["tenant"], product=env["product"]))
    assert sorted(s.serial for s in serials) == ["AR-1", "AR-2"]
    assert all(s.received_by_receipt_line_id == line.id for s in serials)


# 6 — رسالة منع الإلغاء تسمّي الإرسالية البديلة لا أحدث إرسالية عادية بعدها

def test_r4_6_void_blocked_names_replacement_receipt_not_later_ordinary_receipt():
    from logistics.domain.goods_returns import void_goods_return

    env = _setup_company("grr-r46", "شركة R4 6")
    inv, (item,) = _unposted_invoice(env, [(env["product"], 3, 100)], number="INV-R46-1")
    r0 = _receive(env, inv, item, 2, date="2026-06-10")
    inv.refresh_from_db()
    grr = _post_grr(env, invoice=inv, receipt=r0, receipt_line=r0.lines.get(), qty=1)
    r_rep = _receive(env, inv, item, 1, date="2026-06-13")
    assert r_rep.lines.get().replacement_quantity == Decimal("1.0000")
    r_ord = _receive(env, inv, item, 1, date="2026-06-14")
    assert r_ord.lines.get().replacement_quantity == Decimal("0.0000")

    with pytest.raises(ValidationError) as exc:
        void_goods_return(grr, user=env["user"])
    msg = " ".join(exc.value.messages)
    assert f"ألغِ إرسالية الاستلام البديلة {r_rep.receipt_number} أولاً." in msg
    assert r_ord.receipt_number not in msg


# 7 — فعل الرفض بحسب حالة المرتجع: المسودة تُحذف والمرحّل يُلغى

def test_r4_7_delete_invoice_refusal_tells_to_delete_draft_grr():
    env = _setup_company("grr-r47", "شركة R4 7")
    inv, _item_a, _item_b, _prod_b, grr = _f6_unposted_with_void_grr(env, "R47")
    GoodsReturn.objects.filter(pk=grr.pk).update(status=GoodsReturn.STATUS_DRAFT)

    res = env["client"].delete(f"/api/logistics/purchase-invoices/{inv.id}/", **env["headers"])
    assert res.status_code == 400, res.content[:400]
    assert f"مرتجع الإرسالية {grr.return_number}" in res.json()["detail"]
    assert "احذف مسودته أولاً." in res.json()["detail"]


# R5-FA — لا يُلغى مرتجعٌ يترك في 2110 فرق قيمة البدائل عن مدين المرتجعات الباقية

def _r5_fa_setup(env, tag):
    """فاتورة 6 وحدات بإجمالي 8.00 (تكلفة الوحدة 1.3333) ← استلام 6 ← GRR1 3 وGRR2 3 ← ثلاثة بدائل بوحدة."""
    inv, item = _r4_rounding_invoice(env, total="8.00", number=f"INV-{tag}-1", qty=6)
    r0 = _receive(env, inv, item, 6, date="2026-06-10")
    inv.refresh_from_db()
    assert inv.is_posted
    line = r0.lines.get()
    grr1 = _post_grr(env, invoice=inv, receipt=r0, receipt_line=line, qty=3)
    grr2 = _post_grr(env, invoice=inv, receipt=r0, receipt_line=line, qty=3)
    reps = [_receive(env, inv, item, 1, date=f"2026-06-1{3 + i}") for i in range(3)]
    for rep in reps:
        assert rep.lines.get().replacement_value == Decimal("1.33")
    # مدين المرتجعين 4.00 + 4.00، ودائن البدائل 3 × 1.33: المعلّق لم يبلغ صفراً فلا تسوية
    assert _raw_gr_ir(env) == Decimal("4.01")
    return inv, item, grr1, grr2, reps


def test_r5_fa_void_grr_refused_when_replacements_value_differs_from_remaining_grr_debit(caplog):
    from logistics.domain.goods_returns import void_goods_return

    env = _setup_company("grr-r5fa-a", "شركة R5 FA أ")
    _inv, _item, _grr1, grr2, reps = _r5_fa_setup(env, "R5FAA")

    with caplog.at_level(logging.WARNING, logger="logistics.domain.goods_returns"):
        with pytest.raises(ValidationError) as exc:
            void_goods_return(grr2, user=env["user"])
    assert exc.value.messages == [
        f"لا يمكن إلغاء مرتجع الإرسالية {grr2.return_number}: استُلمت بضاعة بديلة عنه في "
        f"إرسالية الاستلام البديلة {reps[-1].receipt_number} — ألغِ الإرسالية البديلة أولاً."
    ]
    assert grr2.return_number in caplog.text
    grr2.refresh_from_db()
    assert grr2.status == GoodsReturn.STATUS_POSTED
    assert _raw_gr_ir(env) == Decimal("4.01")


def test_r5_fa_void_newest_replacement_then_grr_then_rereceive_closes_raw_2110_exactly():
    from logistics.domain.goods_returns import void_goods_return

    env = _setup_company("grr-r5fa-b", "شركة R5 FA ب")
    inv, item, _grr1, grr2, reps = _r5_fa_setup(env, "R5FAB")

    void_goods_receipt(reps[-1], user=env["user"])
    void_goods_return(grr2, user=env["user"])
    grr2.refresh_from_db()
    assert grr2.status == GoodsReturn.STATUS_VOID
    assert _raw_gr_ir(env) == Decimal("1.34")

    r_last = _receive(env, inv, item, 1, date="2026-06-20")

    assert r_last.lines.get().replacement_value == Decimal("1.34")
    assert _raw_gr_ir(env) == Decimal("0")


# R5-FB — إلغاء إرساليةٍ قديمة (وحداتها بلا رابط) لا يتخطّى وحداتها المُباعة بصمت

def test_r5_fb_void_legacy_receipt_with_sold_unlinked_serials_is_refused_naming_them():
    env = _serial_env("grr-r5fb-a", "شركة R5 FB أ")
    sns = [f"LG-{i}" for i in range(1, 6)]
    inv, item = _create_and_post_invoice(
        env, qty="5", price="100", vat="0", number="INV-R5FBA-1", serials=sns,
    )
    r_a = _receive(env, inv, item, 5)
    units = ProductSerial.objects.filter(tenant=env["tenant"], product=env["product"])
    assert units.count() == 5
    # بياناتٌ سابقة لرابط الإرسالية، وثلاث وحداتٍ منها بيعت برقمها
    units.update(received_by_receipt_line=None)
    units.filter(serial__in=sns[:3]).update(status=ProductSerial.STATUS_SOLD)

    with pytest.raises(ValidationError) as exc:
        void_goods_receipt(r_a, user=env["user"])

    msg = " ".join(exc.value.messages)
    assert "ليست في المخزن" in msg
    for sn in sns[:3]:
        assert sn in msg
    for sn in sns[3:]:
        assert sn not in msg
    assert GoodsReceipt.objects.filter(pk=r_a.pk).exists()
    assert units.count() == 5
    assert _stock_qty(env) == 5


def test_r5_fb_void_receipt_skips_unlinked_unit_held_by_goods_return():
    env = _serial_env("grr-r5fb-b", "شركة R5 FB ب")
    inv, item = _create_and_post_invoice(
        env, qty="2", price="100", vat="0", number="INV-R5FBB-1", serials=["HB-1"],
    )
    r_a = _receive(env, inv, item, 1, date="2026-06-11")
    r_b = _receive(env, inv, item, 1, date="2026-06-12")
    ProductSerial.objects.filter(tenant=env["tenant"], serial="HB-1").update(
        received_by_receipt_line=None,
    )
    grr = _post_grr(
        env, invoice=inv, receipt=r_a, receipt_line=r_a.lines.get(), qty=1,
        serials=["HB-1"], date="2026-06-13",
    )

    void_goods_receipt(r_b, user=env["user"])

    assert not GoodsReceipt.objects.filter(pk=r_b.pk).exists()
    hb1 = _serial(env, "HB-1")
    assert hb1.status == ProductSerial.STATUS_RETURNED_SUPPLIER
    assert hb1.returned_by_grr_line_id == grr.lines.get().id
    assert _stock_qty(env) == _in_stock_serials(env) == 0


def test_r5_fb_void_receipt_with_fewer_serials_than_quantity_warns_and_proceeds(caplog):
    env = _serial_env("grr-r5fb-c", "شركة R5 FB ج")
    inv, item = _create_and_post_invoice(
        env, qty="3", price="100", vat="0", number="INV-R5FBC-1", serials=["SH-1"],
    )
    r = _receive(env, inv, item, 3)
    assert _stock_qty(env) == 3
    assert _in_stock_serials(env) == 1

    with caplog.at_level(logging.WARNING, logger="inventory.serials"):
        void_goods_receipt(r, user=env["user"])

    assert not GoodsReceipt.objects.filter(pk=r.pk).exists()
    assert _stock_qty(env) == 0
    assert not ProductSerial.objects.filter(tenant=env["tenant"], product=env["product"]).exists()
    shortfall = [rec for rec in caplog.records if "shortfall" in rec.getMessage()]
    assert len(shortfall) == 1
    text = shortfall[0].getMessage()
    assert f"product={env['product'].id}" in text
    assert f"receipts=[{r.id}]" in text
    assert "expected=3 found=1" in text


# R5-M2 — اختيار وحدات المرتجع تلقائياً يفضّل وحدات إرساليته هو

def test_r5_m2_grr_auto_pick_prefers_units_of_its_own_receipt():
    env = _serial_env("grr-r5m2", "شركة R5 M2")
    inv, item = _create_and_post_invoice(
        env, qty="2", price="100", vat="0", number="INV-R5M2-1", serials=["RA-1", "RB-1"],
    )
    r_a = _receive(env, inv, item, 1, date="2026-06-11")
    r_b = _receive(env, inv, item, 1, date="2026-06-12")
    line_a = r_a.lines.get()
    assert _serial(env, "RA-1").received_by_receipt_line_id == line_a.id
    assert _serial(env, "RB-1").received_by_receipt_line_id == r_b.lines.get().id

    grr = _post_grr(env, invoice=inv, receipt=r_a, receipt_line=line_a, qty=1, date="2026-06-13")

    assert grr.lines.get().serials == ["RA-1"]
    ra = _serial(env, "RA-1")
    assert ra.status == ProductSerial.STATUS_RETURNED_SUPPLIER
    assert ra.received_by_receipt_line_id == line_a.id

    void_goods_receipt(r_b, user=env["user"])

    assert not GoodsReceipt.objects.filter(pk=r_b.pk).exists()
    assert not ProductSerial.objects.filter(tenant=env["tenant"], serial="RB-1").exists()
    assert _stock_qty(env) == _in_stock_serials(env) == 0


# علم `post` صارم: قيمةٌ ملتبسة لا تُفسَّر «مسودة» بصمت

def test_r5_create_grr_rejects_non_boolean_post_flag_with_400():
    env = _setup_company("grr-r5post", "شركة R5 post")
    inv, item = _create_and_post_invoice(env, qty="2", price="100", vat="0", number="INV-R5POST-1")
    receipt = _receive(env, inv, item, 2)

    res = env["client"].post(
        "/api/logistics/goods-returns/",
        {
            "invoice": inv.id,
            "receipt": receipt.id,
            "return_date": "2026-06-12",
            "post": "maybe",
            "lines": [{"receipt_line": receipt.lines.get().id, "quantity": "1"}],
        },
        format="json", **env["headers"],
    )

    assert res.status_code == 400, res.content
    assert res.json()["error"] == "post يجب أن تكون true أو false."
    assert not GoodsReturn.objects.filter(tenant=env["tenant"]).exists()


# FIX6-F1 — إلغاء إرساليةٍ لصنفٍ بلا أرقام تسلسلية لا يُسجّل «نقصاً» وهمياً

def test_fix6_void_receipt_of_plain_product_logs_no_serial_shortfall(caplog):
    env = _setup_company("grr-fix6-f1", "شركة FIX6 F1")
    inv, item = _create_and_post_invoice(env, qty="2", price="100", vat="0", number="INV-FIX6F1-1")
    r = _receive(env, inv, item, 2)
    assert not ProductSerial.objects.filter(tenant=env["tenant"], product=env["product"]).exists()

    with caplog.at_level(logging.WARNING, logger="inventory.serials"):
        void_goods_receipt(r, user=env["user"])

    assert not GoodsReceipt.objects.filter(pk=r.pk).exists()
    assert _stock_qty(env) == 0
    assert [rec for rec in caplog.records if "shortfall" in rec.getMessage()] == []


# FIX6-N1 — قيمة البديل تُقرَّب HALF_UP كمدين 2110 للمرتجع، فلا يُرفض إلغاءٌ مشروع بفرق قرش

def test_fix6_replacement_value_rounds_half_up_like_grr_debit_and_grr_void_is_allowed():
    from logistics.domain.goods_returns import void_goods_return

    env = _setup_company("grr-fix6-n1", "شركة FIX6 N1")
    ps = get_or_create_purchase_settings(env["tenant"])
    ps.price_variance_account = Account.objects.create(
        tenant=env["tenant"], code="5910", name="فروقات أسعار شراء",
        account_type="Expense", is_active=True,
    )
    ps.save(update_fields=["price_variance_account"])
    # 4 وحدات بإجمالي 40.02: تكلفة الوحدة 10.0050 بالضبط — الخانة الثالثة 5
    inv, item = _r4_rounding_invoice(env, total="40.02", number="INV-FIX6N1-1", qty=4)
    r0 = _receive(env, inv, item, 3, date="2026-06-10")
    inv.refresh_from_db()
    assert inv.is_posted
    line = r0.lines.get()
    grr_a = _post_grr(env, invoice=inv, receipt=r0, receipt_line=line, qty=1)
    grr_b = _post_grr(env, invoice=inv, receipt=r0, receipt_line=line, qty=1)
    assert grr_a.lines.get().clearing_unit_cost == Decimal("10.0050")
    for grr in (grr_a, grr_b):
        assert JournalLine.objects.filter(
            journal=grr.journal, account=env["gr_ir"],
        ).aggregate(d=Sum("debit"))["d"] == Decimal("10.01")

    # بديلٌ لوحدةٍ من اثنتين: المعلّق لا يبلغ صفراً فلا تسوية تخفي التقريب
    r_rep = _receive(env, inv, item, 1, date="2026-06-13")
    assert r_rep.lines.get().replacement_value == Decimal("10.01")
    assert _raw_gr_ir(env) == Decimal("10.01")

    # البديل (10.01) يساوي مدين المرتجع الباقي (10.01): الإلغاء مسموح ويُصفّي 2110 الخام
    void_goods_return(grr_a, user=env["user"])

    grr_a.refresh_from_db()
    assert grr_a.status == GoodsReturn.STATUS_VOID
    assert _raw_gr_ir(env) == Decimal("0")
