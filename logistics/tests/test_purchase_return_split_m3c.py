"""اختبارات الإخراج التلقائي عند ترحيل مرتجع الفاتورة، والمرتجع الحرّ مجمّعاً (PRET-M3c-AUTO-GRR)."""
import re
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db.models import Sum

from accounting.models import Account, JournalHeader, JournalLine
from accounting.services import post_journal
from inventory.models import Product, ProductSerial, StockLayer, StockMovement, Warehouse
from inventory.serials import (
    SERIAL_MODE_OPTIONAL,
    SERIAL_MODE_REQUIRED,
    apply_purchase_serials,
    register_existing_serials,
    release_returned_purchase_serials,
)
from inventory.services import record_stock_movement
from logistics.domain.goods_returns import (
    create_goods_return,
    post_goods_return,
    void_goods_return,
)
from logistics.models import (
    GoodsReturn,
    GoodsReturnLine,
    PurchaseInvoice,
    PurchaseInvoiceItem,
)
from logistics.purchase_return_basis import store_posted_basis
from logistics.services import (
    GR_IR_ACCOUNT_CODE,
    _resolve_gr_ir_account,
    create_purchase_return,
    get_or_create_purchase_settings,
    post_purchase_return,
    unpost_purchase_return,
)
from logistics.tests.test_goods_returns import _receive
from logistics.tests.test_purchase_return_split_m1 import env  # noqa: F401
from logistics.tests.test_purchase_return_split_m3b import (
    _api_client,
    _grn_env,
    _jl_map,
    _post_std_local_invoice,
)
from sales.models import SalesSettings

pytestmark = pytest.mark.django_db


def _inv_2110_balance(tenant, orig, ret=None, extra_grrs=()):
    gr_ir = Account.objects.get(tenant=tenant, code=GR_IR_ACCOUNT_CODE)
    j_ids = [orig.journal_id] + list(orig.receipts.values_list("journal_id", flat=True))
    if ret is not None and ret.journal_id:
        j_ids.append(ret.journal_id)
    for g in extra_grrs:
        if g.journal_id:
            j_ids.append(g.journal_id)
    j_ids = [jid for jid in j_ids if jid is not None]
    agg = JournalLine.objects.filter(
        tenant=tenant, account=gr_ir, journal_id__in=j_ids,
    ).aggregate(d=Sum("base_debit"), c=Sum("base_credit"))
    return (agg["d"] or Decimal("0.00")) - (agg["c"] or Decimal("0.00"))


def _ensure_variance_account(tenant):
    p_var = Account.objects.create(
        tenant=tenant, code="5910", name="فروقات أسعار شراء",
        account_type="Expense", is_active=True,
    )
    ps = get_or_create_purchase_settings(tenant)
    ps.price_variance_account = p_var
    ps.save(update_fields=["price_variance_account"])
    return p_var


# ── 1) الحالة 4: استُلم 4 (استلامان × 2)، إرجاع 2 مجمّعاً، FIFO كلفة 100 ──────

def test_01_case_4_combined_fifo_exhausts_latest_receipt_and_closes_2110(env):
    tenant, supplier, product, ap, inv_acc, _cash = env
    # رصيد صفر قبل الفاتورة حتى يكون كل المخزون من الاستلامين بكلفة 100
    Product.objects.filter(pk=product.pk).update(quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"))
    product.refresh_from_db()

    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3C-C4")
    orig_item = orig.items.get()
    grn1 = _receive(_grn_env(tenant, supplier, product), orig, orig_item, "2", date="2026-06-05")
    grn2 = _receive(_grn_env(tenant, supplier, product), orig, orig_item, "2", date="2026-06-10")

    client, headers = _api_client(tenant)
    c_res = client.post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "original_invoice": orig.pk,
            "supplier": supplier.id,
            "return_date": "2026-06-15",
            "ship_goods_on_post": True,
            "lines": [{"return_of_item": orig_item.id, "quantity": 2}],
        },
        format="json",
        **headers,
    )
    assert c_res.status_code == 201, c_res.content
    ret = PurchaseInvoice.objects.get(pk=c_res.json()["id"])
    assert ret.return_mode == PurchaseInvoice.RETURN_MODE_INVOICE
    assert ret.ship_goods_on_post is True

    p_res = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/post-to-accounting/",
        {},
        format="json",
        **headers,
    )
    assert p_res.status_code == 200, p_res.content

    ret.refresh_from_db()
    orig.refresh_from_db()
    orig_item.refresh_from_db()

    gr_ir = Account.objects.get(tenant=tenant, code="2110")
    vat_acc = Account.objects.get(tenant=tenant, code="1105")
    assert _jl_map(ret.journal) == {
        (ap.id, supplier.id): (Decimal("232.00"), Decimal("0.00")),
        (gr_ir.id, None): (Decimal("0.00"), Decimal("200.00")),
        (vat_acc.id, None): (Decimal("0.00"), Decimal("32.00")),
    }

    auto_grrs = list(GoodsReturn.objects.filter(tenant=tenant, auto_created_by=ret))
    assert len(auto_grrs) == 1
    grr = auto_grrs[0]
    assert grr.status == GoodsReturn.STATUS_POSTED
    assert grr.receipt_id == grn2.id  # الأحدث أولاً
    assert grr.auto_created_by_id == ret.id
    assert _jl_map(grr.journal) == {
        (gr_ir.id, None): (Decimal("200.00"), Decimal("0.00")),
        (inv_acc.id, None): (Decimal("0.00"), Decimal("200.00")),
    }

    mv = StockMovement.objects.get(tenant=tenant, reference_type="GOODS_RETURN", reference_id=grr.id)
    assert mv.movement_type == "RETURN_OUT"
    assert mv.quantity == Decimal("2.0000")
    assert not StockMovement.objects.filter(
        tenant=tenant, reference_type="PURCHASE_RETURN", reference_id=ret.id,
    ).exists()

    assert orig_item.received_quantity == Decimal("2.0000")
    assert orig_item.returned_quantity == Decimal("2.0000")
    assert orig.receipt_status == PurchaseInvoice.RECEIPT_FULL
    assert _inv_2110_balance(tenant, orig, ret, [grr]) == Decimal("0.00")
    # المتاح على الإرسالية الأولى بقي 2، والثانية استُنفدت
    assert grn1.lines.get().return_lines.count() == 0
    assert grn2.lines.get().return_lines.get().quantity == Decimal("2.0000")


# ── 2) الحالة 5: AVCO بكلفة طبقة 110 ─────────────────────────────────────────

def test_02_case_5_combined_avco_variance_to_price_variance_account(env):
    tenant, supplier, product, ap, inv_acc, _cash = env
    Product.objects.filter(pk=product.pk).update(quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"))
    product.refresh_from_db()

    ss, _ = SalesSettings.objects.get_or_create(tenant=tenant)
    ss.cogs_cost_method = "avco"
    ss.save(update_fields=["cogs_cost_method"])
    p_var = _ensure_variance_account(tenant)

    wh = Warehouse.objects.get(tenant=tenant, is_default=True)
    # 4 @ 120 ثم استلام 4 @ 100 => متوسط AVCO = 110
    record_stock_movement(
        product=product, movement_type="IN", quantity=Decimal("4"),
        unit_cost=Decimal("120"), movement_date="2026-06-01",
        tenant=tenant, warehouse=wh,
    )
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3C-C5")
    orig_item = orig.items.get()
    _receive(_grn_env(tenant, supplier, product, wh), orig, orig_item, "2", date="2026-06-05")
    _receive(_grn_env(tenant, supplier, product, wh), orig, orig_item, "2", date="2026-06-10")

    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 2}],
        ship_goods_on_post=True,
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    orig_item.refresh_from_db()
    orig.refresh_from_db()

    gr_ir = Account.objects.get(tenant=tenant, code="2110")
    vat_acc = Account.objects.get(tenant=tenant, code="1105")
    assert _jl_map(ret.journal) == {
        (ap.id, supplier.id): (Decimal("232.00"), Decimal("0.00")),
        (gr_ir.id, None): (Decimal("0.00"), Decimal("200.00")),
        (vat_acc.id, None): (Decimal("0.00"), Decimal("32.00")),
    }

    grr = GoodsReturn.objects.get(tenant=tenant, auto_created_by=ret)
    assert _jl_map(grr.journal) == {
        (gr_ir.id, None): (Decimal("200.00"), Decimal("0.00")),
        (p_var.id, None): (Decimal("20.00"), Decimal("0.00")),
        (inv_acc.id, None): (Decimal("0.00"), Decimal("220.00")),
    }
    assert orig_item.received_quantity == Decimal("2.0000")
    assert orig_item.returned_quantity == Decimal("2.0000")
    assert orig.receipt_status == PurchaseInvoice.RECEIPT_FULL
    assert _inv_2110_balance(tenant, orig, ret, [grr]) == Decimal("0.00")


# ── 3) الحالة 9 و9b: استُلم 2 من 4، إرجاع 3 ────────────────────────────────────

def test_03_case_9_partial_received_return_3_creates_single_grr_for_excess_1(env):
    tenant, supplier, product, ap, inv_acc, _cash = env
    Product.objects.filter(pk=product.pk).update(quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"))
    product.refresh_from_db()

    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3C-C9")
    orig_item = orig.items.get()
    _receive(_grn_env(tenant, supplier, product), orig, orig_item, "2", date="2026-06-05")

    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 3}],
        ship_goods_on_post=True,
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    orig_item.refresh_from_db()
    orig.refresh_from_db()

    gr_ir = Account.objects.get(tenant=tenant, code="2110")
    vat_acc = Account.objects.get(tenant=tenant, code="1105")
    assert _jl_map(ret.journal) == {
        (ap.id, supplier.id): (Decimal("348.00"), Decimal("0.00")),
        (gr_ir.id, None): (Decimal("0.00"), Decimal("300.00")),
        (vat_acc.id, None): (Decimal("0.00"), Decimal("48.00")),
    }

    auto_grrs = list(GoodsReturn.objects.filter(tenant=tenant, auto_created_by=ret))
    assert len(auto_grrs) == 1
    grr = auto_grrs[0]
    assert grr.lines.get().quantity == Decimal("1.0000")
    assert _jl_map(grr.journal) == {
        (gr_ir.id, None): (Decimal("100.00"), Decimal("0.00")),
        (inv_acc.id, None): (Decimal("0.00"), Decimal("100.00")),
    }
    mv = StockMovement.objects.get(tenant=tenant, reference_type="GOODS_RETURN", reference_id=grr.id)
    assert mv.movement_type == "RETURN_OUT"
    assert mv.quantity == Decimal("1.0000")
    assert orig_item.received_quantity == Decimal("1.0000")
    assert orig_item.returned_quantity == Decimal("3.0000")
    assert orig.receipt_status == PurchaseInvoice.RECEIPT_FULL
    assert _inv_2110_balance(tenant, orig, ret, [grr]) == Decimal("0.00")


def test_04_case_9b_ship_false_refuses_with_received_excess_and_writes_nothing(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3C-C9B")
    orig_item = orig.items.get()
    _receive(_grn_env(tenant, supplier, product), orig, orig_item, "2", date="2026-06-05")

    client, headers = _api_client(tenant)
    before_ret = PurchaseInvoice.objects.filter(tenant=tenant, is_return=True).count()
    before_grr = GoodsReturn.objects.filter(tenant=tenant).count()
    before_mv = StockMovement.objects.filter(tenant=tenant).count()
    before_jh = JournalHeader.objects.filter(tenant=tenant).count()

    res = client.post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "original_invoice": orig.pk,
            "supplier": supplier.id,
            "return_date": "2026-06-15",
            "ship_goods_on_post": False,
            "lines": [{"return_of_item": orig_item.id, "quantity": 3}],
        },
        format="json",
        **headers,
    )
    assert res.status_code == 400
    assert res.json()["error"] == "1 مستلمة: أنشئ مرتجع إرسالية أولاً أو اختر الإخراج عند الترحيل"

    # وحتى لو أُنشئت مسودة بـ ship_goods_on_post=True ثم طلب الترحيل False: يُرفض بلا قيد ولا حركة
    c_res = client.post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "original_invoice": orig.pk,
            "supplier": supplier.id,
            "return_date": "2026-06-15",
            "ship_goods_on_post": True,
            "lines": [{"return_of_item": orig_item.id, "quantity": 3}],
        },
        format="json",
        **headers,
    )
    assert c_res.status_code == 201
    ret_id = c_res.json()["id"]

    p_res = client.post(
        f"/api/logistics/purchase-invoices/{ret_id}/post-to-accounting/",
        {"ship_goods_on_post": False},
        format="json",
        **headers,
    )
    assert p_res.status_code == 400
    assert p_res.json()["error"] == "1 مستلمة: أنشئ مرتجع إرسالية أولاً أو اختر الإخراج عند الترحيل"

    ret = PurchaseInvoice.objects.get(pk=ret_id)
    assert ret.is_posted is False
    assert ret.ship_goods_on_post is False
    assert PurchaseInvoice.objects.filter(tenant=tenant, is_return=True).count() == before_ret + 1
    assert GoodsReturn.objects.filter(tenant=tenant).count() == before_grr
    assert StockMovement.objects.filter(tenant=tenant).count() == before_mv
    assert JournalHeader.objects.filter(tenant=tenant).count() == before_jh


# ── 4) الحالة 12: المرتجع الحرّ بلا أصل ────────────────────────────────────────

def test_05_case_12_free_return_local_combined_with_auto_grr_without_receipt_line(env):
    tenant, supplier, product, ap, inv_acc, _cash = env
    Product.objects.filter(pk=product.pk).update(quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"))
    product.refresh_from_db()

    wh = Warehouse.objects.get(tenant=tenant, is_default=True)
    record_stock_movement(
        product=product, movement_type="IN", quantity=Decimal("3"),
        unit_cost=Decimal("100"), movement_date="2026-06-01",
        tenant=tenant, warehouse=wh,
    )
    p_var = _ensure_variance_account(tenant)

    # حتى لو كان الإعداد never والطلب False: المرتجع الحرّ يفرض ship_goods_on_post=True دائماً
    ps = get_or_create_purchase_settings(tenant)
    ps.return_goods_on_post = "never"
    ps.save(update_fields=["return_goods_on_post"])

    client, headers = _api_client(tenant)
    c_res = client.post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "supplier": supplier.id,
            "return_date": "2026-06-15",
            "ship_goods_on_post": False,
            "lines": [{
                "product": product.id,
                "quantity": 1,
                "unit_price": 90,
                "vat_percent": 16,
            }],
        },
        format="json",
        **headers,
    )
    assert c_res.status_code == 201, c_res.content
    ret = PurchaseInvoice.objects.get(pk=c_res.json()["id"])
    assert ret.return_mode == PurchaseInvoice.RETURN_MODE_INVOICE
    assert ret.original_invoice_id is None
    assert ret.ship_goods_on_post is True

    p_res = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/post-to-accounting/",
        {"ship_goods_on_post": False},
        format="json",
        **headers,
    )
    assert p_res.status_code == 200, p_res.content

    ret.refresh_from_db()
    product.refresh_from_db()
    gr_ir = Account.objects.get(tenant=tenant, code="2110")
    vat_acc = Account.objects.get(tenant=tenant, code="1105")
    assert _jl_map(ret.journal) == {
        (ap.id, supplier.id): (Decimal("104.40"), Decimal("0.00")),
        (gr_ir.id, None): (Decimal("0.00"), Decimal("90.00")),
        (vat_acc.id, None): (Decimal("0.00"), Decimal("14.40")),
    }
    assert ret.subtotal == Decimal("90.00")
    assert ret.tax_amount == Decimal("14.40")
    assert ret.grand_total == Decimal("104.40")

    grr = GoodsReturn.objects.get(tenant=tenant, auto_created_by=ret)
    assert grr.status == GoodsReturn.STATUS_POSTED
    assert grr.invoice_id is None
    assert grr.receipt_id is None
    grr_line = grr.lines.get()
    assert grr_line.receipt_line_id is None
    assert grr_line.clearing_unit_cost == Decimal("90.0000")
    assert grr_line.warehouse_id == wh.id

    assert _jl_map(grr.journal) == {
        (gr_ir.id, None): (Decimal("90.00"), Decimal("0.00")),
        (p_var.id, None): (Decimal("10.00"), Decimal("0.00")),
        (inv_acc.id, None): (Decimal("0.00"), Decimal("100.00")),
    }
    mv = StockMovement.objects.get(tenant=tenant, reference_type="GOODS_RETURN", reference_id=grr.id)
    assert mv.movement_type == "RETURN_OUT"
    assert mv.quantity == Decimal("1.0000")
    assert product.quantity_on_hand == Decimal("2.0000")


def test_06_free_return_validations_and_public_grr_still_requires_receipt_line(env):
    from tenants.models import Currency

    tenant, supplier, product, _ap, _inv_acc, _cash = env

    # vat_percent خارج 0-100 يُرفض
    with pytest.raises(ValidationError, match="بين 0 و 100"):
        create_purchase_return(
            tenant, original_invoice=None, partner=supplier, return_date="2026-06-15",
            lines=[{"product": product.id, "quantity": 1, "unit_price": 90, "vat_percent": 120}],
            user=tenant._owner,
        )

    # غياب مستودع افتراضي عند عدم تحديد warehouse => ValidationError
    Warehouse.objects.filter(tenant=tenant).update(is_active=False)
    with pytest.raises(ValidationError, match="لا يوجد مستودع نشط"):
        create_purchase_return(
            tenant, original_invoice=None, partner=supplier, return_date="2026-06-15",
            lines=[{"product": product.id, "quantity": 1, "unit_price": 90}],
            user=tenant._owner,
        )
    Warehouse.objects.filter(tenant=tenant).update(is_active=True)

    # منتج متتبّع بلا سيريلات في المرتجع الحرّ => رفض واضح
    ser_prod = Product.objects.create(
        tenant=tenant, sku="FREE-SER-1", name_ar="صنف تسلسلي حر",
        quantity_on_hand=Decimal("2"), avg_cost=Decimal("50"), is_serialized=True,
    )
    with pytest.raises(ValidationError, match="حدّد الأرقام التسلسلية المرتجعة"):
        create_purchase_return(
            tenant, original_invoice=None, partner=supplier, return_date="2026-06-15",
            lines=[{"product": ser_prod.id, "quantity": 1, "unit_price": 50}],
            user=tenant._owner,
        )

    # الحرّ بعملة أجنبية يبقى على المسار القديم legacy_combined
    usd = Currency.objects.create(Code="USD", Name="دولار", Symbol="$", IsBaseCurrency=False)
    fx_ret = create_purchase_return(
        tenant, original_invoice=None, partner=supplier, return_date="2026-06-15",
        lines=[{"product": product.id, "quantity": 1, "unit_price": 50}],
        currency=usd, exchange_rate=Decimal("3.7"),
        user=tenant._owner,
    )
    assert fx_ret.return_mode == PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED

    # مسار GRR العام لا يزال يشترط receipt_line
    with pytest.raises(ValidationError, match="سطر إرسالية"):
        create_goods_return(
            tenant, return_date="2026-06-15",
            lines=[{"product": product.id, "quantity": Decimal("1")}],
            user=tenant._owner,
        )
    orphan_grr = GoodsReturn.objects.create(
        tenant=tenant, return_number="GRR-ORPHAN-1", return_date="2026-06-15",
        partner=supplier, status=GoodsReturn.STATUS_DRAFT,
    )
    wh = Warehouse.objects.get(tenant=tenant, is_default=True)
    GoodsReturnLine.objects.create(
        tenant=tenant, goods_return=orphan_grr, receipt_line=None,
        product=product, warehouse=wh, quantity=Decimal("1"),
    )
    with pytest.raises(ValidationError, match="سطر إرسالية"):
        post_goods_return(orphan_grr, user=tenant._owner)


# ── 5) الحالتان 19 و19b: إلغاء الترحيل المجمّع ──────────────────────────────────

def test_07_case_19_unpost_case_9_reverses_invoice_return_then_voids_auto_grr(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    Product.objects.filter(pk=product.pk).update(quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"))
    product.refresh_from_db()

    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3C-C19")
    orig_item = orig.items.get()
    _receive(_grn_env(tenant, supplier, product), orig, orig_item, "2", date="2026-06-05")

    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 3}],
        ship_goods_on_post=True,
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    grr = GoodsReturn.objects.get(tenant=tenant, auto_created_by=ret)
    assert grr.status == GoodsReturn.STATUS_POSTED
    ret_jid = ret.journal_id
    grr_jid = grr.journal_id

    client, headers = _api_client(tenant)
    u_res = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/unpost/", {}, format="json", **headers,
    )
    assert u_res.status_code == 200, u_res.content

    ret.refresh_from_db()
    grr.refresh_from_db()
    orig.refresh_from_db()
    orig_item.refresh_from_db()
    product.refresh_from_db()

    assert ret.is_posted is False
    assert ret.status == "draft"
    assert ret.journal_id is None
    assert not JournalHeader.objects.filter(pk=ret_jid).exists()

    assert grr.status == GoodsReturn.STATUS_VOID
    assert grr.journal_id is None
    assert not JournalHeader.objects.filter(pk=grr_jid).exists()
    assert not StockMovement.objects.filter(
        tenant=tenant, reference_type="GOODS_RETURN", reference_id=grr.id,
    ).exists()
    assert orig_item.received_quantity == Decimal("2.0000")
    assert orig_item.returned_quantity == Decimal("0.0000")
    assert orig.receipt_status == PurchaseInvoice.RECEIPT_PARTIAL
    assert product.quantity_on_hand == Decimal("2.0000")
    # الطبقات مستعادة بالكامل
    assert StockLayer.objects.filter(tenant=tenant, product=product).aggregate(
        rem=Sum("remaining_qty")
    )["rem"] == Decimal("2.0000")


def test_08_case_19b_unpost_case_12_free_return_restores_stock_and_layers(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    Product.objects.filter(pk=product.pk).update(quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"))
    product.refresh_from_db()
    _ensure_variance_account(tenant)
    wh = Warehouse.objects.get(tenant=tenant, is_default=True)
    record_stock_movement(
        product=product, movement_type="IN", quantity=Decimal("3"),
        unit_cost=Decimal("100"), movement_date="2026-06-01",
        tenant=tenant, warehouse=wh,
    )

    ret = create_purchase_return(
        tenant,
        original_invoice=None,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"product": product.id, "quantity": 1, "unit_price": 90, "vat_percent": 16}],
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    product.refresh_from_db()
    assert product.quantity_on_hand == Decimal("2.0000")

    unpost_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    product.refresh_from_db()
    grr = GoodsReturn.objects.get(tenant=tenant, auto_created_by=ret)
    assert ret.is_posted is False
    assert ret.journal_id is None
    assert grr.status == GoodsReturn.STATUS_VOID
    assert grr.journal_id is None
    assert product.quantity_on_hand == Decimal("3.0000")
    assert StockLayer.objects.filter(tenant=tenant, product=product).aggregate(
        rem=Sum("remaining_qty")
    )["rem"] == Decimal("3.0000")


# ── 6) إعدادات return_goods_on_post (always / never / ask) وvoid العام ────────

def test_09_return_goods_on_post_setting_always_never_ask_via_api(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    Product.objects.filter(pk=product.pk).update(quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"))
    product.refresh_from_db()
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3C-SET")
    orig_item = orig.items.get()
    _receive(_grn_env(tenant, supplier, product), orig, orig_item, "2", date="2026-06-05")

    client, headers = _api_client(tenant)
    ps = get_or_create_purchase_settings(tenant)

    # 1) always يفرض True ولو أرسل الطلب False
    ps.return_goods_on_post = "always"
    ps.save(update_fields=["return_goods_on_post"])
    r1 = client.post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "original_invoice": orig.pk,
            "supplier": supplier.id,
            "return_date": "2026-06-15",
            "ship_goods_on_post": False,
            "lines": [{"return_of_item": orig_item.id, "quantity": 3}],
        },
        format="json",
        **headers,
    )
    assert r1.status_code == 201, r1.content
    ret1 = PurchaseInvoice.objects.get(pk=r1.json()["id"])
    assert ret1.ship_goods_on_post is True

    # وحتى عند الترحيل يفرض True ولو أرسل الطلب False
    p1 = client.post(
        f"/api/logistics/purchase-invoices/{ret1.pk}/post-to-accounting/",
        {"ship_goods_on_post": False},
        format="json",
        **headers,
    )
    assert p1.status_code == 200, p1.content
    ret1.refresh_from_db()
    assert ret1.ship_goods_on_post is True
    assert GoodsReturn.objects.filter(tenant=tenant, auto_created_by=ret1, status="posted").exists()
    unpost_purchase_return(ret1, user=tenant._owner)

    # 2) never يفرض False ولو أرسل الطلب True
    ps.return_goods_on_post = "never"
    ps.save(update_fields=["return_goods_on_post"])
    r2 = client.post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "original_invoice": orig.pk,
            "supplier": supplier.id,
            "return_date": "2026-06-15",
            "ship_goods_on_post": True,
            "lines": [{"return_of_item": orig_item.id, "quantity": 3}],
        },
        format="json",
        **headers,
    )
    assert r2.status_code == 400
    assert r2.json()["error"] == "1 مستلمة: أنشئ مرتجع إرسالية أولاً أو اختر الإخراج عند الترحيل"

    # وحتى لمسودة محفوظة بـ True، الترحيل تحت never يفرض False ويرفض
    p2 = client.post(
        f"/api/logistics/purchase-invoices/{ret1.pk}/post-to-accounting/",
        {"ship_goods_on_post": True},
        format="json",
        **headers,
    )
    assert p2.status_code == 400
    assert p2.json()["error"] == "1 مستلمة: أنشئ مرتجع إرسالية أولاً أو اختر الإخراج عند الترحيل"
    ret1.refresh_from_db()
    assert ret1.ship_goods_on_post is False

    # 3) ask يأخذ قيمة الطلب، وإلا المحفوظة على المستند (عند الإنشاء والترحيل عبر الـAPI)
    ps.return_goods_on_post = "ask"
    ps.save(update_fields=["return_goods_on_post"])
    # ret1 محفوظة بـ False وبكمية 3 (excess=1): ترحيلها بلا الحقل يسقط إلى False المحفوظة ويرفض
    p_ask_stored_false = client.post(
        f"/api/logistics/purchase-invoices/{ret1.pk}/post-to-accounting/",
        {},
        format="json",
        **headers,
    )
    assert p_ask_stored_false.status_code == 400
    assert p_ask_stored_false.json()["error"] == "1 مستلمة: أنشئ مرتجع إرسالية أولاً أو اختر الإخراج عند الترحيل"
    ret1.refresh_from_db()
    assert ret1.ship_goods_on_post is False

    r3 = client.post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "original_invoice": orig.pk,
            "supplier": supplier.id,
            "return_date": "2026-06-15",
            "ship_goods_on_post": False,
            "lines": [{"return_of_item": orig_item.id, "quantity": 1}],
        },
        format="json",
        **headers,
    )
    assert r3.status_code == 201
    ret3 = PurchaseInvoice.objects.get(pk=r3.json()["id"])
    assert ret3.ship_goods_on_post is False

    # إنشاء مسودة تحت ask بلا الحقل يسقط إلى True، وترحيلها بلا الحقل يُخرج الفائض بـ GRR تلقائي
    r_ask_omit = client.post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "original_invoice": orig.pk,
            "supplier": supplier.id,
            "return_date": "2026-06-15",
            "lines": [{"return_of_item": orig_item.id, "quantity": 3}],
        },
        format="json",
        **headers,
    )
    assert r_ask_omit.status_code == 201, r_ask_omit.content
    ret_ask = PurchaseInvoice.objects.get(pk=r_ask_omit.json()["id"])
    assert ret_ask.ship_goods_on_post is True
    p_ask_omit = client.post(
        f"/api/logistics/purchase-invoices/{ret_ask.pk}/post-to-accounting/",
        {},
        format="json",
        **headers,
    )
    assert p_ask_omit.status_code == 200, p_ask_omit.content
    assert GoodsReturn.objects.filter(tenant=tenant, auto_created_by=ret_ask, status="posted").exists()


def test_10_public_void_goods_return_on_auto_grr_still_refused(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    Product.objects.filter(pk=product.pk).update(quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"))
    product.refresh_from_db()
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3C-VBLK")
    orig_item = orig.items.get()
    _receive(_grn_env(tenant, supplier, product), orig, orig_item, "2", date="2026-06-05")

    ret = create_purchase_return(
        tenant, original_invoice=orig, partner=supplier, return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 3}],
        ship_goods_on_post=True, user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    grr = GoodsReturn.objects.get(tenant=tenant, auto_created_by=ret)

    with pytest.raises(ValidationError, match="مرتجع آلي"):
        void_goods_return(grr, user=tenant._owner)
    grr.refresh_from_db()
    assert grr.status == GoodsReturn.STATUS_POSTED


# ── 7) توزيع على إرساليتين (1 ثم 2) واستنفاد الأحدث أولاً ────────────────────

def test_11_excess_3_across_two_receipts_1_then_2_creates_two_grrs_latest_first(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    Product.objects.filter(pk=product.pk).update(quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"))
    product.refresh_from_db()
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3C-2GRN")
    orig_item = orig.items.get()
    grn1 = _receive(_grn_env(tenant, supplier, product), orig, orig_item, "1", date="2026-06-05")
    grn2 = _receive(_grn_env(tenant, supplier, product), orig, orig_item, "2", date="2026-06-10")

    ret = create_purchase_return(
        tenant, original_invoice=orig, partner=supplier, return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 4}],  # R=3, U=1 => excess=3
        ship_goods_on_post=True, user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    orig_item.refresh_from_db()
    assert orig_item.received_quantity == Decimal("0.0000")
    assert orig_item.returned_quantity == Decimal("4.0000")

    grrs = {
        g.receipt_id: g
        for g in GoodsReturn.objects.filter(tenant=tenant, auto_created_by=ret)
    }
    assert set(grrs.keys()) == {grn1.id, grn2.id}
    assert grrs[grn2.id].lines.get().quantity == Decimal("2.0000")
    assert grrs[grn1.id].lines.get().quantity == Decimal("1.0000")
    assert _inv_2110_balance(tenant, orig, ret, list(grrs.values())) == Decimal("0.00")


# ── 8) الأرقام التسلسلية: الحالة 4، إلغاء الترحيل، وحدة مباعة، release_returned ──

def test_12_serials_case_4_marks_latest_returned_and_unpost_restores_and_sold_blocks(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    Product.objects.filter(pk=product.pk).update(
        is_serialized=True, quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"),
    )
    product.refresh_from_db()
    ps = get_or_create_purchase_settings(tenant)
    ps.serial_entry_mode = SERIAL_MODE_REQUIRED
    ps.save(update_fields=["serial_entry_mode"])

    serials = ["SN-M3C-1", "SN-M3C-2", "SN-M3C-3", "SN-M3C-4"]
    orig = PurchaseInvoice.objects.create(
        tenant=tenant, invoice_number="PINV-M3C-SER", invoice_date="2026-06-01",
        partner=supplier, currency=tenant._cur, exchange_rate=Decimal("1"),
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        subtotal=Decimal("400.00"), tax_amount=Decimal("64.00"), grand_total=Decimal("464.00"),
    )
    orig_item = PurchaseInvoiceItem.objects.create(
        invoice=orig, product=product, name=product.name_ar,
        quantity=Decimal("4"), unit_price=Decimal("100"), total_price=Decimal("400"),
        is_taxable=True, vat_percent=Decimal("16"), serials=serials,
    )
    client, headers = _api_client(tenant)
    res_p = client.post(
        f"/api/logistics/purchase-invoices/{orig.pk}/post-to-accounting/",
        {"receive_on_post": False}, format="json", **headers,
    )
    assert res_p.status_code == 201, res_p.content
    orig.refresh_from_db()
    orig_item.refresh_from_db()

    _receive(_grn_env(tenant, supplier, product), orig, orig_item, "2", date="2026-06-05")
    _receive(_grn_env(tenant, supplier, product), orig, orig_item, "2", date="2026-06-10")

    ret = create_purchase_return(
        tenant, original_invoice=orig, partner=supplier, return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 2}],
        ship_goods_on_post=True, user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)

    # الوحدتان الأحدث صارتا مُرجعة للمورد
    s_map = {
        s.serial: s.status
        for s in ProductSerial.objects.filter(tenant=tenant, product=product)
    }
    assert s_map == {
        "SN-M3C-1": ProductSerial.STATUS_IN_STOCK,
        "SN-M3C-2": ProductSerial.STATUS_IN_STOCK,
        "SN-M3C-3": ProductSerial.STATUS_RETURNED_SUPPLIER,
        "SN-M3C-4": ProductSerial.STATUS_RETURNED_SUPPLIER,
    }

    # إلغاء الترحيل يعيدهما in_stock
    unpost_purchase_return(ret, user=tenant._owner)
    s_map_after = {
        s.serial: s.status
        for s in ProductSerial.objects.filter(tenant=tenant, product=product)
    }
    assert all(st == ProductSerial.STATUS_IN_STOCK for st in s_map_after.values())

    # نوسم 3 وحدات (SN-M3C-4 وSN-M3C-3 وSN-M3C-2) كمباعة، فتبقى وحدة واحدة في المخزن مقابل 2 مطلوبة للمرتجع، فيُرفض الترحيل
    ProductSerial.objects.filter(
        tenant=tenant, product=product, serial__in=["SN-M3C-4", "SN-M3C-3", "SN-M3C-2"],
    ).update(status=ProductSerial.STATUS_SOLD)
    before_jh = JournalHeader.objects.filter(tenant=tenant).count()
    before_grr = GoodsReturn.objects.filter(tenant=tenant, auto_created_by=ret).count()
    with pytest.raises(ValidationError, match="ليست في المخزن"):
        post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    orig_item.refresh_from_db()
    assert ret.is_posted is False
    assert JournalHeader.objects.filter(tenant=tenant).count() == before_jh
    assert GoodsReturn.objects.filter(tenant=tenant, auto_created_by=ret).count() == before_grr
    assert orig_item.returned_quantity == Decimal("0.0000")


def test_13_free_return_with_serials_marks_returned_and_unpost_restores(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    wh = Warehouse.objects.get(tenant=tenant, is_default=True)
    Product.objects.filter(pk=product.pk).update(
        is_serialized=True, quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"),
    )
    product.refresh_from_db()
    record_stock_movement(
        product=product, movement_type="IN", quantity=Decimal("2"),
        unit_cost=Decimal("50"), movement_date="2026-06-01",
        tenant=tenant, warehouse=wh,
    )
    product.refresh_from_db()
    register_existing_serials(tenant_id=tenant.TenantID, product=product, serials=["FR-1", "FR-2"])

    ret = create_purchase_return(
        tenant, original_invoice=None, partner=supplier, return_date="2026-06-15",
        lines=[{"product": product.id, "quantity": 1, "unit_price": 50, "serials": ["FR-2"]}],
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    assert ProductSerial.objects.get(tenant=tenant, serial="FR-2").status == ProductSerial.STATUS_RETURNED_SUPPLIER
    assert ProductSerial.objects.get(tenant=tenant, serial="FR-1").status == ProductSerial.STATUS_IN_STOCK

    unpost_purchase_return(ret, user=tenant._owner)
    assert ProductSerial.objects.get(tenant=tenant, serial="FR-2").status == ProductSerial.STATUS_IN_STOCK


def test_14_release_returned_purchase_serials_skips_returned_supplier_and_picks_next(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    Product.objects.filter(pk=product.pk).update(
        is_serialized=True, quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"),
    )
    product.refresh_from_db()
    ps = get_or_create_purchase_settings(tenant)
    ps.serial_entry_mode = SERIAL_MODE_OPTIONAL
    ps.save(update_fields=["serial_entry_mode"])

    orig = PurchaseInvoice.objects.create(
        tenant=tenant, invoice_number="PINV-M3C-RELSER", invoice_date="2026-06-01",
        partner=supplier, currency=tenant._cur, exchange_rate=Decimal("1"),
        subtotal=Decimal("200.00"), grand_total=Decimal("200.00"), is_posted=True,
    )
    orig_item = PurchaseInvoiceItem.objects.create(
        invoice=orig, product=product, name=product.name_ar,
        quantity=Decimal("2"), unit_price=Decimal("100"), total_price=Decimal("200"),
        serials=["REL-1", "REL-2"],
    )
    wh = Warehouse.objects.get(tenant=tenant, is_default=True)
    apply_purchase_serials(tenant=tenant, rows=[(orig_item, Decimal("2"), wh)])
    # REL-2 أُرجعت بمرتجع إرسالية (يجب تجاوزها وعدم حذفها)
    ProductSerial.objects.filter(tenant=tenant, serial="REL-2").update(
        status=ProductSerial.STATUS_RETURNED_SUPPLIER,
    )

    legacy_ret = PurchaseInvoice.objects.create(
        tenant=tenant, invoice_number="PRET-M3C-LEG-SER", invoice_date="2026-06-15",
        partner=supplier, currency=tenant._cur, exchange_rate=Decimal("1"),
        is_return=True, original_invoice=orig,
        return_mode=PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED,
    )
    PurchaseInvoiceItem.objects.create(
        invoice=legacy_ret, product=product, name=product.name_ar,
        quantity=Decimal("1"), unit_price=Decimal("100"), total_price=Decimal("100"),
    )
    deleted = release_returned_purchase_serials(legacy_ret)
    assert deleted == 1
    assert ProductSerial.objects.filter(tenant=tenant, serial="REL-2").exists()
    assert ProductSerial.objects.get(tenant=tenant, serial="REL-2").status == ProductSerial.STATUS_RETURNED_SUPPLIER
    assert not ProductSerial.objects.filter(tenant=tenant, serial="REL-1").exists()


# ── 9) فاتورة قديمة قبل GR/IR والخلط وبند المصروف ────────────────────────────

def test_15_pre_gr_ir_invoice_routes_to_legacy_combined_and_mixing_refused_and_expense_safe(env):
    tenant, supplier, product, ap, inv_acc, _cash = env
    p2 = Product.objects.create(
        tenant=tenant, sku="SKU-M3C-P2", name_ar="صنف GR/IR",
        quantity_on_hand=Decimal("10"), avg_cost=Decimal("100"),
    )
    exp_acc = Account.objects.filter(tenant=tenant, account_type="Expense").first()
    if exp_acc is None:
        exp_acc = Account.objects.create(
            tenant=tenant, code="5399", name="مصروف عام", account_type="Expense", is_active=True,
        )
    gr_ir = _resolve_gr_ir_account(tenant)

    # فاتورة أصلية فيها: بند قديم قبل GR/IR (1104) + بند GR/IR (2110) + بند مصروف
    orig = PurchaseInvoice.objects.create(
        tenant=tenant, invoice_number="PINV-M3C-PRE", invoice_date="2026-06-01",
        partner=supplier, currency=tenant._cur, exchange_rate=Decimal("1"),
        subtotal=Decimal("300.00"), tax_amount=Decimal("0.00"), grand_total=Decimal("300.00"),
        is_posted=True, status="completed",
    )
    jh = post_journal(
        tenant_id=tenant.TenantID, transaction_date="2026-06-01",
        reference_type="PURCHASE_INVOICE", reference_id=orig.pk,
        description="فاتورة مختلطة قبل/بعد GR/IR",
        lines_data=[
            {"account": inv_acc.id, "debit": Decimal("100.00"), "credit": Decimal("0"), "partner": None},
            {"account": gr_ir.id, "debit": Decimal("100.00"), "credit": Decimal("0"), "partner": None},
            {"account": exp_acc.id, "debit": Decimal("100.00"), "credit": Decimal("0"), "partner": None},
            {"account": ap.id, "debit": Decimal("0"), "credit": Decimal("300.00"), "partner": supplier.id},
        ],
        currency=tenant._cur, exchange_rate=Decimal("1"),
    )
    orig.journal = jh
    orig.save(update_fields=["journal"])

    pre_item = PurchaseInvoiceItem.objects.create(
        invoice=orig, product=product, name=product.name_ar,
        quantity=Decimal("1"), unit_price=Decimal("100"), total_price=Decimal("100"),
        is_taxable=False, vat_percent=Decimal("0"),
        posted_account=inv_acc, posted_net_base=Decimal("100.00"),
        posted_tax_base=Decimal("0.00"), posted_clearing_base=Decimal("100.00"),
    )
    grir_item = PurchaseInvoiceItem.objects.create(
        invoice=orig, product=p2, name=p2.name_ar,
        quantity=Decimal("1"), unit_price=Decimal("100"), total_price=Decimal("100"),
        is_taxable=False, vat_percent=Decimal("0"),
        posted_account=gr_ir, posted_net_base=Decimal("100.00"),
        posted_tax_base=Decimal("0.00"), posted_clearing_base=Decimal("100.00"),
    )
    exp_item = PurchaseInvoiceItem.objects.create(
        invoice=orig, product=None, expense_account=exp_acc, name="خدمة نقل",
        quantity=Decimal("1"), unit_price=Decimal("100"), total_price=Decimal("100"),
        is_taxable=False, vat_percent=Decimal("0"),
        posted_account=exp_acc, posted_net_base=Decimal("100.00"),
        posted_tax_base=Decimal("0.00"), posted_clearing_base=Decimal("0.00"),
    )

    # خلط GR/IR مع ما قبله يُرفض
    with pytest.raises(ValidationError, match="افصل البنود في مرتجعين"):
        create_purchase_return(
            tenant, original_invoice=orig, partner=supplier, return_date="2026-06-15",
            lines=[
                {"return_of_item": pre_item.id, "quantity": 1},
                {"return_of_item": grir_item.id, "quantity": 1},
            ],
            user=tenant._owner,
        )

    # بند ما قبل GR/IR يذهب إلى legacy_combined ويُخرج المخزون ويعكس على 1104
    pre_ret = create_purchase_return(
        tenant, original_invoice=orig, partner=supplier, return_date="2026-06-15",
        lines=[{"return_of_item": pre_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    assert pre_ret.return_mode == PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED
    post_purchase_return(pre_ret, user=tenant._owner)
    pre_ret.refresh_from_db()
    assert _jl_map(pre_ret.journal) == {
        (ap.id, supplier.id): (Decimal("100.00"), Decimal("0.00")),
        (inv_acc.id, None): (Decimal("0.00"), Decimal("100.00")),
    }
    assert StockMovement.objects.filter(
        tenant=tenant, reference_type="PURCHASE_RETURN", reference_id=pre_ret.id,
        movement_type="RETURN_OUT",
    ).exists()

    # بند المصروف لا يدخل فرع ما قبل GR/IR ولا ينشئ GRR
    exp_orig = PurchaseInvoice.objects.create(
        tenant=tenant, invoice_number="PINV-M3C-EXP", invoice_date="2026-06-01",
        partner=supplier, currency=tenant._cur, exchange_rate=Decimal("1"),
        subtotal=Decimal("100.00"), tax_amount=Decimal("0.00"), grand_total=Decimal("100.00"),
        is_posted=True, status="completed",
    )
    jh_exp = post_journal(
        tenant_id=tenant.TenantID, transaction_date="2026-06-01",
        reference_type="PURCHASE_INVOICE", reference_id=exp_orig.pk,
        description="فاتورة مصروف",
        lines_data=[
            {"account": exp_acc.id, "debit": Decimal("100.00"), "credit": Decimal("0"), "partner": None},
            {"account": ap.id, "debit": Decimal("0"), "credit": Decimal("100.00"), "partner": supplier.id},
        ],
        currency=tenant._cur, exchange_rate=Decimal("1"),
    )
    exp_orig.journal = jh_exp
    exp_orig.save(update_fields=["journal"])
    exp_only = PurchaseInvoiceItem.objects.create(
        invoice=exp_orig, product=None, expense_account=exp_acc, name="خدمة",
        quantity=Decimal("1"), unit_price=Decimal("100"), total_price=Decimal("100"),
        is_taxable=False, vat_percent=Decimal("0"),
    )
    store_posted_basis(exp_orig)
    exp_only.refresh_from_db()
    assert exp_only.posted_account_id == exp_acc.id

    exp_ret = create_purchase_return(
        tenant, original_invoice=exp_orig, partner=supplier, return_date="2026-06-15",
        lines=[{"return_of_item": exp_only.id, "quantity": 1}],
        user=tenant._owner,
    )
    assert exp_ret.return_mode == PurchaseInvoice.RETURN_MODE_INVOICE
    post_purchase_return(exp_ret, user=tenant._owner)
    assert not GoodsReturn.objects.filter(tenant=tenant, auto_created_by=exp_ret).exists()
    assert _jl_map(exp_ret.journal) == {
        (ap.id, supplier.id): (Decimal("100.00"), Decimal("0.00")),
        (exp_acc.id, None): (Decimal("0.00"), Decimal("100.00")),
    }


# ── 10) المسودة: True يُقبل حتى Q - C؛ أكثر يُرفض ─────────────────────────────

def test_16_draft_with_ship_true_allows_up_to_q_minus_c_and_rejects_above(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3C-DRF")
    orig_item = orig.items.get()
    _receive(_grn_env(tenant, supplier, product), orig, orig_item, "4", date="2026-06-05")

    # R=4 من 4 (U=0)، ومع ship_goods_on_post=True يُقبل حتى Q - C = 4
    ret_ok = create_purchase_return(
        tenant, original_invoice=orig, partner=supplier, return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 4}],
        ship_goods_on_post=True, user=tenant._owner,
    )
    assert ret_ok.return_mode == PurchaseInvoice.RETURN_MODE_INVOICE

    with pytest.raises(ValidationError, match="تتجاوز المتاح القابل للإرجاع \\(4 من أصل 4\\)"):
        create_purchase_return(
            tenant, original_invoice=orig, partner=supplier, return_date="2026-06-15",
            lines=[{"return_of_item": orig_item.id, "quantity": 5}],
            ship_goods_on_post=True, user=tenant._owner,
        )


# ── 11) الذرّية: فشل GRR التلقائي أو إلغائه لا يترك أي أثر جزئي ────────────────

def test_17_atomicity_auto_grr_failure_leaves_no_return_journal_or_c_change(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    Product.objects.filter(pk=product.pk).update(quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"))
    product.refresh_from_db()

    wh1 = Warehouse.objects.get(tenant=tenant, is_default=True)
    wh2 = Warehouse.objects.create(tenant=tenant, name="مستودع فرعي فارغ", code="WH2-M3C")
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3C-ATM")
    orig_item = orig.items.get()
    # استُلمت 2 في wh1 ثم حُوّلت/صُرفت أو استُلمت في wh2 بلا رصيد فيه
    _receive(_grn_env(tenant, supplier, product, wh1), orig, orig_item, "2", date="2026-06-05")
    # نقل الرصيد إلى wh2 عبر حركة OUT من wh1 و IN إلى wh2 حتى يصبح رصيد wh1 صفراً
    record_stock_movement(
        product=product, movement_type="OUT", quantity=Decimal("2"),
        unit_cost=Decimal("100"), movement_date="2026-06-06",
        tenant=tenant, warehouse=wh1,
    )
    record_stock_movement(
        product=product, movement_type="IN", quantity=Decimal("2"),
        unit_cost=Decimal("100"), movement_date="2026-06-06",
        tenant=tenant, warehouse=wh2,
    )

    ret = create_purchase_return(
        tenant, original_invoice=orig, partner=supplier, return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 3}],
        ship_goods_on_post=True, user=tenant._owner,
    )
    before_jh = JournalHeader.objects.filter(tenant=tenant).count()
    before_grr = GoodsReturn.objects.filter(tenant=tenant).count()

    with pytest.raises(ValidationError, match="الرصيد المتاح في المستودع"):
        post_purchase_return(ret, user=tenant._owner)

    ret.refresh_from_db()
    orig_item.refresh_from_db()
    assert ret.is_posted is False
    assert ret.journal_id is None
    assert orig_item.returned_quantity == Decimal("0.0000")
    assert orig_item.received_quantity == Decimal("2.0000")
    assert JournalHeader.objects.filter(tenant=tenant).count() == before_jh
    assert GoodsReturn.objects.filter(tenant=tenant).count() == before_grr


def test_18_atomicity_unpost_rolls_back_completely_if_auto_grr_void_fails(env, monkeypatch):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    Product.objects.filter(pk=product.pk).update(quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"))
    product.refresh_from_db()
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3C-UATM")
    orig_item = orig.items.get()
    _receive(_grn_env(tenant, supplier, product), orig, orig_item, "2", date="2026-06-05")

    ret = create_purchase_return(
        tenant, original_invoice=orig, partner=supplier, return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 3}],
        ship_goods_on_post=True, user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    orig_item.refresh_from_db()
    grr = GoodsReturn.objects.get(tenant=tenant, auto_created_by=ret)

    ret_jid = ret.journal_id
    grr_jid = grr.journal_id
    before_returned_net = orig_item.returned_net_base
    before_returned_tax = orig_item.returned_tax_base
    before_returned_clr = orig_item.returned_clearing_base
    before_mv_count = StockMovement.objects.filter(
        tenant=tenant, reference_type="GOODS_RETURN", reference_id=grr.id,
    ).count()
    before_rem_qty = StockLayer.objects.filter(
        tenant=tenant, product=product,
    ).aggregate(rem=Sum("remaining_qty"))["rem"]

    # تبقى الفترة مفتوحة ليُعكس قيد المرتجع أولاً، ثم يُفشل إلغاء GRR التلقائي وحده
    void_calls = []

    def _fail_auto_grr_void(*args, **kwargs):
        void_calls.append((args, kwargs))
        raise ValidationError("فشل إلغاء مرتجع الإرسالية")

    monkeypatch.setattr("logistics.domain.goods_returns._void_goods_return_core", _fail_auto_grr_void)

    with pytest.raises(ValidationError, match="فشل إلغاء مرتجع الإرسالية"):
        unpost_purchase_return(ret, user=tenant._owner)

    assert len(void_calls) >= 1

    ret.refresh_from_db()
    grr.refresh_from_db()
    orig_item.refresh_from_db()
    assert ret.is_posted is True
    assert ret.status == "completed"
    assert ret.journal_id == ret_jid
    assert JournalHeader.objects.filter(pk=ret_jid, is_posted=True).exists()
    assert JournalLine.objects.filter(journal_id=ret_jid).exists()
    assert grr.status == GoodsReturn.STATUS_POSTED
    assert grr.journal_id == grr_jid
    assert orig_item.returned_quantity == Decimal("3.0000")
    assert orig_item.received_quantity == Decimal("1.0000")
    assert orig_item.returned_net_base == before_returned_net
    assert orig_item.returned_tax_base == before_returned_tax
    assert orig_item.returned_clearing_base == before_returned_clr
    assert StockMovement.objects.filter(
        tenant=tenant, reference_type="GOODS_RETURN", reference_id=grr.id,
    ).count() == before_mv_count
    assert StockLayer.objects.filter(
        tenant=tenant, product=product,
    ).aggregate(rem=Sum("remaining_qty"))["rem"] == before_rem_qty


# ── 12) جولة التصليح 1: الخدمة الحرّ، تقريب HALF_UP، مدخلات 400، المستودع المحذوف ──

def test_19_free_return_rejects_service_product_on_create_and_post(env):
    tenant, supplier, _product, _ap, _inv_acc, _cash = env
    srv_prod = Product.objects.create(
        tenant=tenant, sku="SRV-M3C-1", name_ar="خدمة استشارة",
        is_service=True, quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"),
    )

    with pytest.raises(
        ValidationError,
        match="مرتجع الخدمة بلا فاتورة أصلية غير مدعوم — سجّل إشعاراً دائناً على المورد",
    ):
        create_purchase_return(
            tenant, original_invoice=None, partner=supplier, return_date="2026-06-15",
            lines=[{"product": srv_prod.id, "quantity": 1, "unit_price": 100}],
            user=tenant._owner,
        )

    # سجلٌّ قائم أُنشئ لمنتجٍ عادي ثم قُلب المنتج إلى خدمة قبل الترحيل
    good_prod = Product.objects.create(
        tenant=tenant, sku="GOOD-TO-SRV", name_ar="بند انقلب خدمة",
        is_service=False, quantity_on_hand=Decimal("2"), avg_cost=Decimal("50"),
    )
    ret = create_purchase_return(
        tenant, original_invoice=None, partner=supplier, return_date="2026-06-15",
        lines=[{"product": good_prod.id, "quantity": 1, "unit_price": 100}],
        user=tenant._owner,
    )
    Product.objects.filter(pk=good_prod.pk).update(is_service=True)

    before_jh = JournalHeader.objects.filter(tenant=tenant).count()
    before_grr = GoodsReturn.objects.filter(tenant=tenant).count()
    with pytest.raises(
        ValidationError,
        match="مرتجع الخدمة بلا فاتورة أصلية غير مدعوم — سجّل إشعاراً دائناً على المورد",
    ):
        post_purchase_return(ret, user=tenant._owner)

    ret.refresh_from_db()
    assert ret.is_posted is False
    assert ret.status == "draft"
    assert ret.journal_id is None
    assert JournalHeader.objects.filter(tenant=tenant).count() == before_jh
    assert GoodsReturn.objects.filter(tenant=tenant).count() == before_grr


def test_20_free_return_half_up_rounding_closes_2110_and_matches_ap(env):
    tenant, supplier, product, ap, _inv_acc, _cash = env
    Product.objects.filter(pk=product.pk).update(quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"))
    product.refresh_from_db()
    _ensure_variance_account(tenant)
    wh = Warehouse.objects.get(tenant=tenant, is_default=True)
    record_stock_movement(
        product=product, movement_type="IN", quantity=Decimal("2"),
        unit_cost=Decimal("10.125"), movement_date="2026-06-01",
        tenant=tenant, warehouse=wh,
    )

    ret = create_purchase_return(
        tenant, original_invoice=None, partner=supplier, return_date="2026-06-15",
        lines=[{
            "product": product.id,
            "quantity": 1,
            "unit_price": Decimal("10.125"),
            "vat_percent": 16,
        }],
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    grr = GoodsReturn.objects.get(tenant=tenant, auto_created_by=ret)

    assert ret.subtotal == Decimal("10.13")
    assert ret.tax_amount == Decimal("1.62")
    assert ret.grand_total == Decimal("11.75")

    gr_ir = Account.objects.get(tenant=tenant, code="2110")
    agg_2110 = JournalLine.objects.filter(
        tenant=tenant, account=gr_ir, journal_id__in=[ret.journal_id, grr.journal_id],
    ).aggregate(d=Sum("base_debit"), c=Sum("base_credit"))
    net_2110 = (agg_2110["d"] or Decimal("0.00")) - (agg_2110["c"] or Decimal("0.00"))
    assert net_2110 == Decimal("0.00")

    ap_line = JournalLine.objects.get(journal=ret.journal, account=ap)
    assert ap_line.base_debit == ret.subtotal + ret.tax_amount


def test_21_invalid_client_inputs_return_400_and_validation_error(env):
    from logistics.services import _normalize_pre_gr_ir_legacy_lines

    tenant, supplier, product, _ap, _inv_acc, _cash = env
    client, headers = _api_client(tenant)

    res = client.post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "supplier": supplier.id,
            "return_date": "2026-06-15",
            "exchange_rate": "abc",
            "lines": [{"product": product.id, "quantity": 1, "unit_price": 50}],
        },
        format="json",
        **headers,
    )
    assert res.status_code == 400
    assert res.json()["error"] == "سعر الصرف (exchange_rate) غير صالح."

    with pytest.raises(ValidationError, match=re.escape("معرّف المنتج (product) غير صالح: abc.")):
        create_purchase_return(
            tenant, original_invoice=None, partner=supplier, return_date="2026-06-15",
            lines=[{"product": "abc", "quantity": 1, "unit_price": 50}],
            user=tenant._owner,
        )

    with pytest.raises(ValidationError, match=re.escape("معرّف المستودع (warehouse) غير صالح: abc.")):
        create_purchase_return(
            tenant, original_invoice=None, partner=supplier, return_date="2026-06-15",
            lines=[{"product": product.id, "quantity": 1, "unit_price": 50, "warehouse": "abc"}],
            user=tenant._owner,
        )

    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3C-INVIN")
    with pytest.raises(ValidationError, match=re.escape("معرّف البند الأصلي (return_of_item) غير صالح: abc.")):
        _normalize_pre_gr_ir_legacy_lines(orig, [{"return_of_item": "abc", "quantity": 1}])
    with pytest.raises(ValidationError, match=re.escape("معرّف المنتج (product) غير صالح: abc.")):
        _normalize_pre_gr_ir_legacy_lines(orig, [{"product": "abc", "quantity": 1}])


def test_22_free_return_saved_warehouse_deleted_or_inactive_rejected_on_post(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    wh_temp = Warehouse.objects.create(tenant=tenant, name="مستودع مؤقت للحذف", code="TMP-WH-DEL")

    ret = create_purchase_return(
        tenant, original_invoice=None, partner=supplier, return_date="2026-06-15",
        lines=[{"product": product.id, "quantity": 1, "unit_price": 50, "warehouse": wh_temp.id}],
        user=tenant._owner,
    )
    deleted_wh_id = str(wh_temp.id)
    wh_temp.delete()

    before_jh = JournalHeader.objects.filter(tenant=tenant).count()
    before_grr = GoodsReturn.objects.filter(tenant=tenant).count()
    with pytest.raises(ValidationError) as exc_del:
        post_purchase_return(ret, user=tenant._owner)
    assert product.name_ar in str(exc_del.value)
    assert deleted_wh_id in str(exc_del.value)

    ret.refresh_from_db()
    assert ret.is_posted is False
    assert ret.journal_id is None
    assert JournalHeader.objects.filter(tenant=tenant).count() == before_jh
    assert GoodsReturn.objects.filter(tenant=tenant).count() == before_grr

    # وكذلك المستودع المعطّل قبل الترحيل
    wh_inact = Warehouse.objects.create(tenant=tenant, name="مستودع معطل", code="TMP-WH-INA")
    ret2 = create_purchase_return(
        tenant, original_invoice=None, partner=supplier, return_date="2026-06-15",
        lines=[{"product": product.id, "quantity": 1, "unit_price": 50, "warehouse": wh_inact.id}],
        user=tenant._owner,
    )
    wh_inact.is_active = False
    wh_inact.save(update_fields=["is_active"])
    with pytest.raises(ValidationError) as exc_inact:
        post_purchase_return(ret2, user=tenant._owner)
    assert product.name_ar in str(exc_inact.value)
    assert str(wh_inact.id) in str(exc_inact.value)
    ret2.refresh_from_db()
    assert ret2.is_posted is False
    assert JournalHeader.objects.filter(tenant=tenant).count() == before_jh
    assert GoodsReturn.objects.filter(tenant=tenant).count() == before_grr


# ── 6) حركات المخزون القديمة بلا مستودع تُعدّ في الافتراضي عند فحص GRR ────────────

def _zero_stock(product):
    Product.objects.filter(pk=product.pk).update(quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"))
    product.refresh_from_db()


def _null_wh_move(tenant, product, movement_type, qty, *, cost="100"):
    """حركةٌ بلا مستودع كما في بيانات الإنتاج القديمة (`warehouse_id` NULL)."""
    mv = record_stock_movement(
        product=product, movement_type=movement_type, quantity=Decimal(str(qty)),
        unit_cost=Decimal(cost), movement_date="2026-06-01", tenant=tenant,
    )
    assert mv.warehouse_id is None
    return mv


def _free_return(tenant, supplier, product, qty, *, warehouse=None):
    line = {"product": product.id, "quantity": qty, "unit_price": 100}
    if warehouse is not None:
        line["warehouse"] = warehouse.id
    return create_purchase_return(
        tenant, original_invoice=None, partner=supplier, return_date="2026-06-15",
        lines=[line], user=tenant._owner,
    )


def test_23_free_return_counts_null_warehouse_movements_in_default_warehouse(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    _zero_stock(product)
    wh = Warehouse.objects.get(tenant=tenant, is_default=True)
    _null_wh_move(tenant, product, "IN", 100)

    ret = _free_return(tenant, supplier, product, 4)
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    product.refresh_from_db()

    assert ret.is_posted is True
    grr = GoodsReturn.objects.get(tenant=tenant, auto_created_by=ret)
    assert grr.status == GoodsReturn.STATUS_POSTED
    assert grr.lines.get().warehouse_id == wh.id
    mv = StockMovement.objects.get(tenant=tenant, reference_type="GOODS_RETURN", reference_id=grr.id)
    assert mv.movement_type == "RETURN_OUT"
    assert mv.warehouse_id == wh.id
    assert product.quantity_on_hand == Decimal("96.0000")


def test_24_free_return_from_non_default_warehouse_does_not_see_null_movements(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    _zero_stock(product)
    _null_wh_move(tenant, product, "IN", 100)
    wh2 = Warehouse.objects.create(tenant=tenant, name="مستودع فرعي نشط", code="M3C-WH-2", is_active=True)

    ret = _free_return(tenant, supplier, product, 4, warehouse=wh2)
    before_jh = JournalHeader.objects.filter(tenant=tenant).count()
    before_mv = StockMovement.objects.filter(tenant=tenant).count()
    with pytest.raises(ValidationError, match="الرصيد المتاح في المستودع"):
        post_purchase_return(ret, user=tenant._owner)

    ret.refresh_from_db()
    assert ret.is_posted is False
    assert ret.journal_id is None
    assert not GoodsReturn.objects.filter(
        tenant=tenant, auto_created_by=ret, status=GoodsReturn.STATUS_POSTED,
    ).exists()
    assert JournalHeader.objects.filter(tenant=tenant).count() == before_jh
    assert StockMovement.objects.filter(tenant=tenant).count() == before_mv


def test_25_null_warehouse_credit_is_capped_by_total_product_balance(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    _zero_stock(product)
    _null_wh_move(tenant, product, "IN", 10)
    _null_wh_move(tenant, product, "OUT", 8)
    product.refresh_from_db()
    assert product.quantity_on_hand == Decimal("2.0000")

    ret_over = _free_return(tenant, supplier, product, 5)
    with pytest.raises(ValidationError, match="الرصيد المتاح في المستودع: 2"):
        post_purchase_return(ret_over, user=tenant._owner)
    ret_over.refresh_from_db()
    assert ret_over.is_posted is False

    ret_ok = _free_return(tenant, supplier, product, 2)
    post_purchase_return(ret_ok, user=tenant._owner)
    ret_ok.refresh_from_db()
    product.refresh_from_db()
    assert ret_ok.is_posted is True
    assert product.quantity_on_hand == Decimal("0.0000")


def test_26_mixed_default_warehouse_and_null_warehouse_movements_add_up(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    _zero_stock(product)
    wh = Warehouse.objects.get(tenant=tenant, is_default=True)
    record_stock_movement(
        product=product, movement_type="IN", quantity=Decimal("3"),
        unit_cost=Decimal("100"), movement_date="2026-06-01", tenant=tenant, warehouse=wh,
    )
    _null_wh_move(tenant, product, "IN", 4)

    ret_over = _free_return(tenant, supplier, product, 8)
    with pytest.raises(ValidationError, match="الرصيد المتاح في المستودع: 7"):
        post_purchase_return(ret_over, user=tenant._owner)

    ret_ok = _free_return(tenant, supplier, product, 7)
    post_purchase_return(ret_ok, user=tenant._owner)
    ret_ok.refresh_from_db()
    product.refresh_from_db()
    assert ret_ok.is_posted is True
    assert product.quantity_on_hand == Decimal("0.0000")


def test_27_null_warehouse_movements_of_another_tenant_never_count(env):
    from logistics.domain.goods_returns import _warehouse_product_balances
    from logistics.tests.test_purchase_return_split_m1 import _setup_tenant

    tenant, supplier, product, _ap, _inv_acc, _cash = env
    _zero_stock(product)
    wh = Warehouse.objects.get(tenant=tenant, is_default=True)
    _null_wh_move(tenant, product, "IN", 3)

    tenant_b, _sup_b, product_b, _ap_b, _inv_b, _cash_b = _setup_tenant(
        "m3cfix2b", "شركة M3c الثانية", tenant._cur,
    )
    _zero_stock(product_b)
    _null_wh_move(tenant_b, product_b, "IN", 100)

    balances = _warehouse_product_balances(
        tenant.pk, [product.id, product_b.id], [wh.id],
    )
    assert balances == {(product.id, wh.id): Decimal("3.0000")}

    ret = _free_return(tenant, supplier, product, 4)
    with pytest.raises(ValidationError, match="الرصيد المتاح في المستودع: 3"):
        post_purchase_return(ret, user=tenant._owner)


# ── 7) جولة التصليح 3: حساب فروقات أسعار الشراء 5105 يُنشأ تلقائياً ────────────

def _no_variance_settings(tenant):
    assert get_or_create_purchase_settings(tenant).price_variance_account_id is None
    assert not SalesSettings.objects.filter(
        tenant=tenant, cost_variance_account__isnull=False,
    ).exists()


def _free_return_with_price_variance(tenant, supplier, product):
    """مرتجع حرّ 2 بسعر 100 من طبقة كلفتها 80: 2110 مدين 200، 1104 دائن 160، والفرق 40 دائن."""
    _zero_stock(product)
    wh = Warehouse.objects.get(tenant=tenant, is_default=True)
    record_stock_movement(
        product=product, movement_type="IN", quantity=Decimal("3"),
        unit_cost=Decimal("80"), movement_date="2026-06-01",
        tenant=tenant, warehouse=wh,
    )
    return _free_return(tenant, supplier, product, 2)


def test_28_free_return_without_variance_settings_auto_creates_5105(env):
    tenant, supplier, product, _ap, inv_acc, _cash = env
    _no_variance_settings(tenant)
    assert not Account.objects.filter(tenant=tenant, code="5105").exists()

    ret = _free_return_with_price_variance(tenant, supplier, product)
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    assert ret.is_posted is True

    from logistics.services import PRICE_VARIANCE_ACCOUNT_CODE, PRICE_VARIANCE_ACCOUNT_NAME

    assert PRICE_VARIANCE_ACCOUNT_CODE == "5105"
    var_acc = Account.objects.get(tenant=tenant, code="5105")
    assert var_acc.name == PRICE_VARIANCE_ACCOUNT_NAME == "فروقات أسعار الشراء"
    assert var_acc.account_type == "Expense"
    assert var_acc.is_active is True
    parent = Account.objects.filter(tenant=tenant, code="51").first()
    assert var_acc.parent_id == (parent.id if parent else None)

    grr = GoodsReturn.objects.get(tenant=tenant, auto_created_by=ret)
    assert grr.status == GoodsReturn.STATUS_POSTED
    gr_ir = Account.objects.get(tenant=tenant, code=GR_IR_ACCOUNT_CODE)
    assert _jl_map(grr.journal) == {
        (gr_ir.id, None): (Decimal("200.00"), Decimal("0.00")),
        (inv_acc.id, None): (Decimal("0.00"), Decimal("160.00")),
        (var_acc.id, None): (Decimal("0.00"), Decimal("40.00")),
    }
    agg = JournalLine.objects.filter(
        tenant=tenant, account=gr_ir, journal_id__in=[ret.journal_id, grr.journal_id],
    ).aggregate(d=Sum("base_debit"), c=Sum("base_credit"))
    assert agg["d"] - agg["c"] == Decimal("0.00")
    # لا تغيير إعدادات صامت
    assert get_or_create_purchase_settings(tenant).price_variance_account_id is None


def test_29_second_posting_reuses_the_single_5105(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    _no_variance_settings(tenant)

    ret1 = _free_return_with_price_variance(tenant, supplier, product)
    post_purchase_return(ret1, user=tenant._owner)
    ret2 = _free_return(tenant, supplier, product, 1)
    post_purchase_return(ret2, user=tenant._owner)
    ret2.refresh_from_db()
    assert ret2.is_posted is True

    assert Account.objects.filter(tenant=tenant, code="5105").count() == 1
    var_acc = Account.objects.get(tenant=tenant, code="5105")
    grr2 = GoodsReturn.objects.get(tenant=tenant, auto_created_by=ret2)
    assert JournalLine.objects.get(journal=grr2.journal, account=var_acc).base_credit == Decimal("20.00")


def test_30_price_variance_setting_wins_and_5105_is_not_created(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    p_var = _ensure_variance_account(tenant)
    c_var = Account.objects.create(
        tenant=tenant, code="5920", name="فروقات تكلفة مبيعات",
        account_type="Expense", is_active=True,
    )
    ss, _ = SalesSettings.objects.get_or_create(tenant=tenant)
    ss.cost_variance_account = c_var
    ss.save(update_fields=["cost_variance_account"])

    ret = _free_return_with_price_variance(tenant, supplier, product)
    post_purchase_return(ret, user=tenant._owner)
    grr = GoodsReturn.objects.get(tenant=tenant, auto_created_by=ret)

    assert JournalLine.objects.get(journal=grr.journal, account=p_var).base_credit == Decimal("40.00")
    assert not JournalLine.objects.filter(journal=grr.journal, account=c_var).exists()
    assert not Account.objects.filter(tenant=tenant, code="5105").exists()


def test_31_cost_variance_setting_alone_is_used_and_5105_is_not_created(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    c_var = Account.objects.create(
        tenant=tenant, code="5920", name="فروقات تكلفة مبيعات",
        account_type="Expense", is_active=True,
    )
    ss, _ = SalesSettings.objects.get_or_create(tenant=tenant)
    ss.cost_variance_account = c_var
    ss.save(update_fields=["cost_variance_account"])
    assert get_or_create_purchase_settings(tenant).price_variance_account_id is None

    ret = _free_return_with_price_variance(tenant, supplier, product)
    post_purchase_return(ret, user=tenant._owner)
    grr = GoodsReturn.objects.get(tenant=tenant, auto_created_by=ret)

    assert JournalLine.objects.get(journal=grr.journal, account=c_var).base_credit == Decimal("40.00")
    assert not Account.objects.filter(tenant=tenant, code="5105").exists()


def test_32_5105_code_collision_refuses_and_writes_nothing(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    _no_variance_settings(tenant)
    Account.objects.create(
        tenant=tenant, code="5105", name="حساب آخر", account_type="Expense", is_active=True,
    )

    ret = _free_return_with_price_variance(tenant, supplier, product)
    with pytest.raises(ValidationError, match="5105"):
        post_purchase_return(ret, user=tenant._owner)

    ret.refresh_from_db()
    assert ret.is_posted is False
    assert ret.journal_id is None
    assert not GoodsReturn.objects.filter(tenant=tenant, status=GoodsReturn.STATUS_POSTED).exists()
    assert not JournalHeader.objects.filter(
        tenant=tenant, reference_type__in=["PURCHASE_RETURN", "GOODS_RETURN"],
    ).exists()
    assert Account.objects.filter(tenant=tenant, code="5105").count() == 1


def test_33_5105_is_created_per_tenant(env):
    from logistics.tests.test_purchase_return_split_m1 import _setup_tenant

    tenant, supplier, product, _ap, _inv_acc, _cash = env
    tenant_b, supplier_b, product_b, _ap_b, _inv_b, _cash_b = _setup_tenant(
        "m3cfix3b", "شركة M3c الثالثة", tenant._cur,
    )
    _no_variance_settings(tenant)
    _no_variance_settings(tenant_b)

    ret = _free_return_with_price_variance(tenant, supplier, product)
    post_purchase_return(ret, user=tenant._owner)
    acc_a = Account.objects.get(tenant=tenant, code="5105")
    assert not Account.objects.filter(tenant=tenant_b, code="5105").exists()

    ret_b = _free_return_with_price_variance(tenant_b, supplier_b, product_b)
    post_purchase_return(ret_b, user=tenant_b._owner)
    acc_b = Account.objects.get(tenant=tenant_b, code="5105")
    assert acc_b.id != acc_a.id
    assert Account.objects.filter(tenant=tenant, code="5105").count() == 1
    grr_b = GoodsReturn.objects.get(tenant=tenant_b, auto_created_by=ret_b)
    assert JournalLine.objects.get(journal=grr_b.journal, account=acc_b).base_credit == Decimal("40.00")
    assert not JournalLine.objects.filter(journal=grr_b.journal, account=acc_a).exists()
