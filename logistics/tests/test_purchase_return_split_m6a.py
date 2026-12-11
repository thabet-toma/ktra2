"""PRET-M6a — عقد الباك للواجهة: حقول المرتجع، إعداد الإخراج، وكميات سطر الاستلام."""
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext

from logistics.domain.goods_returns import create_goods_return, post_goods_return
from logistics.models import (
    Product,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseSettings,
)
from logistics.serializers.goods_receipts import GoodsReceiptLineSerializer
from logistics.services import (
    get_or_create_purchase_settings,
    post_purchase_return,
    receive_purchase_invoice,
)
from logistics.tests.test_goods_returns import (
    _create_and_post_invoice,
    _receive,
    _setup_company,
)
from logistics.tests.test_purchase_return_split_m1 import (
    _create_legacy_return,
    _run_backfill,
)

pytestmark = pytest.mark.django_db


def _purchase_return_via_api(env, inv, item, *, ship_goods_on_post=False):
    res = env["client"].post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "original_invoice": inv.id,
            "supplier": env["supplier"].id,
            "return_date": "2026-06-20",
            "lines": [{"return_of_item": item.id, "quantity": "1"}],
            "ship_goods_on_post": ship_goods_on_post,
        },
        format="json", **env["headers"],
    )
    assert res.status_code == 201, res.content
    return res.json()


def _receipt_detail(env, receipt):
    res = env["client"].get(
        f"/api/logistics/goods-receipts/{receipt.pk}/", **env["headers"],
    )
    assert res.status_code == 200, res.content
    return res.json()


def _line_payload(payload, receipt_line):
    return next(row for row in payload["lines"] if row["id"] == receipt_line.id)


# ── a) تفاصيل فاتورة مرتجع: return_mode وship_goods_on_post ──────────────────

def test_a_invoice_return_detail_exposes_return_fields():
    env = _setup_company("m6a-a", "شركة M6a أ")
    inv, item = _create_and_post_invoice(env, qty="4", price="100", vat="16", number="INV-M6A-A")
    _receive(env, inv, item, "2")

    created = _purchase_return_via_api(env, inv, item, ship_goods_on_post=False)
    detail_res = env["client"].get(
        f"/api/logistics/purchase-invoices/{created['id']}/", **env["headers"],
    )
    assert detail_res.status_code == 200, detail_res.content
    detail = detail_res.json()

    assert detail["return_mode"] == PurchaseInvoice.RETURN_MODE_INVOICE
    assert detail["ship_goods_on_post"] is False


# ── b) قائمة الفواتير تحمل الحقلين ───────────────────────────────────────────

def test_b_invoice_list_exposes_return_fields():
    env = _setup_company("m6a-b", "شركة M6a ب")
    inv, item = _create_and_post_invoice(env, qty="4", price="100", vat="16", number="INV-M6A-B")
    _receive(env, inv, item, "2")
    created = _purchase_return_via_api(env, inv, item, ship_goods_on_post=False)

    list_res = env["client"].get("/api/logistics/purchase-invoices/", **env["headers"])
    assert list_res.status_code == 200, list_res.content
    row = next(r for r in list_res.json()["results"] if r["id"] == created["id"])

    assert row["return_mode"] == PurchaseInvoice.RETURN_MODE_INVOICE
    assert row["ship_goods_on_post"] is False


# ── c) PATCH على مسودة لا يغيّر الحقلين (حارس قراءة فقط) ─────────────────────

def test_c_patch_cannot_change_return_fields_on_draft_invoice():
    env = _setup_company("m6a-c", "شركة M6a ج")
    inv = PurchaseInvoice.objects.create(
        tenant=env["tenant"], invoice_number="INV-M6A-C",
        partner=env["supplier"], currency=env["ils"],
        invoice_date="2026-06-10", exchange_rate=Decimal("1"),
    )
    assert inv.return_mode == PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED
    assert inv.ship_goods_on_post is True

    res = env["client"].patch(
        f"/api/logistics/purchase-invoices/{inv.pk}/",
        {"return_mode": PurchaseInvoice.RETURN_MODE_INVOICE, "ship_goods_on_post": False},
        format="json", **env["headers"],
    )
    assert res.status_code == 200, res.content

    inv.refresh_from_db()
    assert inv.return_mode == PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED
    assert inv.ship_goods_on_post is True


def test_c2_post_cannot_set_return_fields_on_regular_invoice():
    env = _setup_company("m6a-c2", "شركة M6a ج2")
    res = env["client"].post(
        "/api/logistics/purchase-invoices/",
        {
            "partner": env["supplier"].pk,
            "currency": env["ils"].Code,
            "invoice_date": "2026-06-20",
            "items": [],
            "return_mode": PurchaseInvoice.RETURN_MODE_INVOICE,
            "ship_goods_on_post": False,
        },
        format="json", **env["headers"],
    )
    assert res.status_code == 201, res.content

    inv = PurchaseInvoice.objects.get(pk=res.json()["id"])
    assert inv.return_mode == PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED
    assert inv.ship_goods_on_post is True


# ── d) إعدادات الشراء: return_goods_on_post قراءة وكتابة وتحقق choices ───────

def test_d_purchase_settings_return_goods_on_post():
    env = _setup_company("m6a-d", "شركة M6a د")
    url = "/api/logistics/purchase-settings/current/"

    get_res = env["client"].get(url, **env["headers"])
    assert get_res.status_code == 200, get_res.content
    assert get_res.json()["return_goods_on_post"] == PurchaseSettings.RETURN_GOODS_ASK

    patch_res = env["client"].patch(
        url, {"return_goods_on_post": PurchaseSettings.RETURN_GOODS_NEVER},
        format="json", **env["headers"],
    )
    assert patch_res.status_code == 200, patch_res.content
    assert patch_res.json()["return_goods_on_post"] == PurchaseSettings.RETURN_GOODS_NEVER
    assert get_or_create_purchase_settings(env["tenant"]).return_goods_on_post == "never"

    bad_res = env["client"].patch(
        url, {"return_goods_on_post": "bogus"}, format="json", **env["headers"],
    )
    assert bad_res.status_code == 400, bad_res.content
    assert get_or_create_purchase_settings(env["tenant"]).return_goods_on_post == "never"


# ── e) returned_quantity من المرحّل وحده، وreturnable_quantity = rl − returned ─

def test_e_receipt_line_returned_and_returnable_quantities():
    env = _setup_company("m6a-e", "شركة M6a هـ")
    inv, item = _create_and_post_invoice(env, qty="5", price="100", vat="16", number="INV-M6A-E")
    receipt = _receive(env, inv, item, "5")
    rl = receipt.lines.get()

    posted = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-20",
        lines=[{"receipt_line": rl, "quantity": Decimal("2")}],
        user=env["user"],
    )
    post_goods_return(posted, user=env["user"])
    create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-21",
        lines=[{"receipt_line": rl, "quantity": Decimal("1")}],
        user=env["user"],
    )

    row = _line_payload(_receipt_detail(env, receipt), rl)
    assert Decimal(row["returned_quantity"]) == Decimal("2")
    assert Decimal(row["returnable_quantity"]) == Decimal("3")


def test_e2_line_serializer_falls_back_when_context_map_misses_the_line():
    env = _setup_company("m6a-e2", "شركة M6a هـ2")
    inv, item = _create_and_post_invoice(env, qty="5", price="100", vat="16", number="INV-M6A-E2")
    receipt = _receive(env, inv, item, "5")
    rl = receipt.lines.get()
    posted = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-20",
        lines=[{"receipt_line": rl, "quantity": Decimal("2")}],
        user=env["user"],
    )
    post_goods_return(posted, user=env["user"])

    other_line_id = rl.id + 1000
    data = GoodsReceiptLineSerializer(
        rl,
        context={'returnable_by_receipt_line': {other_line_id: (Decimal('0'), Decimal('0'))}},
    ).data
    assert Decimal(data["returned_quantity"]) == Decimal("2")
    assert Decimal(data["returnable_quantity"]) == Decimal("3")


# ── f) حدّ R: مرتجع فاتورة مرحّل/مُسنَد خفّض R تحت سقف سطر الإرسالية ──────────

def test_f_returnable_capped_by_invoice_item_received_quantity():
    env = _setup_company("m6a-f", "شركة M6a و")
    inv, item = _create_and_post_invoice(env, qty="5", price="100", vat="16", number="INV-M6A-F")
    receipt = _receive(env, inv, item, "5")
    rl = receipt.lines.get()

    # مرتجع قديم مرحّل: تُنشئه خدمة `create_purchase_return` ثم يأخذ شكله التاريخي
    # (لا مسار خدمةٍ حاليّ يُنتج `legacy_combined` مربوطاً بأصل GR/IR)، وخفضُ R نفسه
    # ينفّذه أمر `backfill_purchase_returns` — لا كتابةً يدوية للحالة تحت الاختبار.
    legacy = _create_legacy_return(
        env["tenant"], original_invoice=inv, partner=env["supplier"],
        return_date="2026-06-20", invoice_number="PRET-M6A-F",
        lines=[{"product": env["product"].id, "quantity": 2, "unit_price": 100}],
    )
    post_purchase_return(legacy, user=env["user"])
    _run_backfill(tenant=env["tenant"].TenantID)

    item.refresh_from_db()
    assert item.received_quantity == Decimal("3.0000")

    row = _line_payload(_receipt_detail(env, receipt), rl)
    # سطر الإرسالية نفسه لم يُرجع إرسالياً (returned=0) وسقفه 5، لكن R المتبقي 3.
    assert Decimal(row["returned_quantity"]) == Decimal("0")
    assert Decimal(row["returnable_quantity"]) == Decimal("3")


def test_f2_r_cap_rejects_displayed_plus_one_and_accepts_displayed():
    env = _setup_company("m6a-f2", "شركة M6a و2")
    inv, item = _create_and_post_invoice(env, qty="5", price="100", vat="16", number="INV-M6A-F2")
    receipt = _receive(env, inv, item, "5")
    rl = receipt.lines.get()

    legacy = _create_legacy_return(
        env["tenant"], original_invoice=inv, partner=env["supplier"],
        return_date="2026-06-20", invoice_number="PRET-M6A-F2",
        lines=[{"product": env["product"].id, "quantity": 2, "unit_price": 100}],
    )
    post_purchase_return(legacy, user=env["user"])
    _run_backfill(tenant=env["tenant"].TenantID)

    displayed = Decimal(
        _line_payload(_receipt_detail(env, receipt), rl)["returnable_quantity"]
    )
    assert displayed == Decimal("3")

    with pytest.raises(ValidationError, match="تتجاوز الكمية المستلمة الصافية"):
        create_goods_return(
            env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-21",
            lines=[{"receipt_line": rl, "quantity": displayed + 1}],
            user=env["user"],
        )

    accepted = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-21",
        lines=[{"receipt_line": rl, "quantity": displayed}],
        user=env["user"],
    )
    post_goods_return(accepted, user=env["user"])
    accepted.refresh_from_db()
    assert accepted.status == "posted"


# ── g) اتساق العرض مع الترحيل: returnable يمرّ، و+1 يُرفض عند الترحيل ────────

def test_g_displayed_returnable_is_accepted_by_post_and_plus_one_rejected():
    env = _setup_company("m6a-g-ok", "شركة M6a ز1")
    inv, item = _create_and_post_invoice(env, qty="5", price="100", vat="16", number="INV-M6A-G1")
    receipt = _receive(env, inv, item, "5")
    rl = receipt.lines.get()
    first = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-20",
        lines=[{"receipt_line": rl, "quantity": Decimal("2")}],
        user=env["user"],
    )
    post_goods_return(first, user=env["user"])

    row = _line_payload(_receipt_detail(env, receipt), rl)
    displayed = Decimal(row["returnable_quantity"])
    assert displayed == Decimal("3")

    accepted = create_goods_return(
        env["tenant"], invoice=inv, receipt=receipt, return_date="2026-06-21",
        lines=[{"receipt_line": rl, "quantity": displayed}],
        user=env["user"],
    )
    post_goods_return(accepted, user=env["user"])
    accepted.refresh_from_db()
    assert accepted.status == "posted"

    # شركة أخرى: المسودة تُنشأ قبل الترحيل (سقفها 5)، ثم يُستهلك 2 ويُرفض ترحيل 4.
    env2 = _setup_company("m6a-g-bad", "شركة M6a ز2")
    inv2, item2 = _create_and_post_invoice(
        env2, qty="5", price="100", vat="16", number="INV-M6A-G2",
    )
    receipt2 = _receive(env2, inv2, item2, "5")
    rl2 = receipt2.lines.get()
    stale = create_goods_return(
        env2["tenant"], invoice=inv2, receipt=receipt2, return_date="2026-06-20",
        lines=[{"receipt_line": rl2, "quantity": Decimal("4")}],
        user=env2["user"],
    )
    consume = create_goods_return(
        env2["tenant"], invoice=inv2, receipt=receipt2, return_date="2026-06-20",
        lines=[{"receipt_line": rl2, "quantity": Decimal("2")}],
        user=env2["user"],
    )
    post_goods_return(consume, user=env2["user"])

    displayed2 = Decimal(
        _line_payload(_receipt_detail(env2, receipt2), rl2)["returnable_quantity"]
    )
    assert displayed2 == Decimal("3")
    stale_qty = stale.lines.get().quantity
    assert stale_qty == displayed2 + 1

    with pytest.raises(ValidationError, match="تتجاوز المتاح من سطر الإرسالية"):
        post_goods_return(stale, user=env2["user"])


# ── h) لا N+1: عدد الاستعلامات ثابت مهما كبر عدد أسطر السند ─────────────────

def _receipt_with_n_lines(env, n, *, number):
    products = [
        Product.objects.create(
            tenant=env["tenant"], sku=f"{number}-P{i}", name_ar=f"صنف {number} {i}",
            quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"),
        )
        for i in range(n)
    ]
    subtotal = Decimal(n) * Decimal("10")
    inv = PurchaseInvoice.objects.create(
        tenant=env["tenant"], invoice_number=number,
        partner=env["supplier"], currency=env["ils"],
        invoice_date="2026-06-10", exchange_rate=Decimal("1"),
        subtotal=subtotal, tax_rate=Decimal("0"), tax_amount=Decimal("0"),
        grand_total=subtotal,
    )
    items = [
        PurchaseInvoiceItem.objects.create(
            invoice=inv, product=product, name=product.name_ar,
            quantity=Decimal("1"), unit_price=Decimal("10"), total_price=Decimal("10"),
        )
        for product in products
    ]
    res = env["client"].post(
        f"/api/logistics/purchase-invoices/{inv.pk}/post-to-accounting/",
        {"receive_on_post": False}, format="json", **env["headers"],
    )
    assert res.status_code == 201, res.content
    return receive_purchase_invoice(
        inv,
        lines=[
            {"item_id": item.id, "quantity": Decimal("1"), "warehouse_id": env["wh"].id}
            for item in items
        ],
        user=env["user"], movement_date="2026-06-11", receipt_date="2026-06-11",
    )["receipt"]


def _query_count(env, receipt):
    with CaptureQueriesContext(connection) as ctx:
        res = env["client"].get(
            f"/api/logistics/goods-receipts/{receipt.pk}/", **env["headers"],
        )
        assert res.status_code == 200, res.content
    return len(ctx.captured_queries)


def test_h_receipt_line_quantities_do_not_add_queries_per_line():
    env = _setup_company("m6a-h", "شركة M6a ح")
    small = _receipt_with_n_lines(env, 3, number="INV-M6A-H3")
    large = _receipt_with_n_lines(env, 6, number="INV-M6A-H6")

    _query_count(env, small)  # تسخين: أول طلب قد يُهيّئ جلسة/صلاحيات
    small_count = _query_count(env, small)
    large_count = _query_count(env, large)
    assert small_count == large_count, (small_count, large_count)


# ── i) العزل: مرتجع شركة أخرى لا يدخل في حساب سطر هذه الشركة ────────────────

def test_i_other_tenant_posted_return_does_not_affect_line():
    env_a = _setup_company("m6a-i-a", "شركة M6a ي أ")
    env_b = _setup_company("m6a-i-b", "شركة M6a ي ب", ils=env_a["ils"])

    inv_a, item_a = _create_and_post_invoice(
        env_a, qty="5", price="100", vat="16", number="INV-M6A-IA",
    )
    receipt_a = _receive(env_a, inv_a, item_a, "5")
    rl_a = receipt_a.lines.get()

    inv_b, item_b = _create_and_post_invoice(
        env_b, qty="5", price="100", vat="16", number="INV-M6A-IB",
    )
    receipt_b = _receive(env_b, inv_b, item_b, "5")
    rl_b = receipt_b.lines.get()
    grr_b = create_goods_return(
        env_b["tenant"], invoice=inv_b, receipt=receipt_b, return_date="2026-06-20",
        lines=[{"receipt_line": rl_b, "quantity": Decimal("2")}],
        user=env_b["user"],
    )
    post_goods_return(grr_b, user=env_b["user"])

    with CaptureQueriesContext(connection) as ctx:
        row = _line_payload(_receipt_detail(env_a, receipt_a), rl_a)
    assert Decimal(row["returned_quantity"]) == Decimal("0")
    assert Decimal(row["returnable_quantity"]) == Decimal("5")

    # الاستعلام مصفّى بالشركة صراحةً، لا بالمعرّف العالمي وحده.
    grr_queries = [
        q["sql"] for q in ctx.captured_queries
        if "purchase_module_goods_return_lines" in q["sql"]
    ]
    assert grr_queries
    assert all('"TenantID"' in sql for sql in grr_queries), grr_queries
