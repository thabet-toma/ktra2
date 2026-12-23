"""اختبارات مرتجع الفاتورة المحلية بلا حركة مخزون (تذكرة PRET-M3b-INVOICE-RETURN-LOCAL)."""
import logging
from decimal import Decimal

import pytest
from django.db.models import Sum
from rest_framework.test import APIClient

from accounting.models import Account, FiscalPeriod, JournalHeader, JournalLine
from accounting.services import create_fiscal_year, post_journal
from inventory.models import Product, StockMovement, Warehouse
from logistics.models import (
    LocalShipment,
    PurchaseInvoice,
    PurchaseInvoiceItem,
)
from logistics.services import (
    create_purchase_return,
    get_or_create_purchase_settings,
    pay_purchase_invoice,
    post_purchase_return,
    receive_purchase_invoice,
)
from logistics.tests.test_goods_returns import _receive
from logistics.tests.test_purchase_return_split_m1 import (
    _post_local_invoice_via_api,
    env,  # noqa: F401 — fixture reused from M1
)
from logistics.tests.test_purchase_return_split_m3a import _setup_international_invoice

pytestmark = pytest.mark.django_db


def _api_client(tenant):
    client = APIClient()
    client.force_authenticate(user=tenant._owner)
    return client, {"HTTP_X_TENANT_ID": str(tenant.TenantID)}


def _grn_env(tenant, supplier, product, wh=None):
    return {
        "tenant": tenant,
        "supplier": supplier,
        "product": product,
        "wh": wh or Warehouse.objects.get(tenant=tenant, is_default=True),
        "user": tenant._owner,
    }


def _post_std_local_invoice(tenant, supplier, product, *, number="PINV-M3B-1", qty="4", price="100", vat="16"):
    q = Decimal(str(qty))
    p = Decimal(str(price))
    v = Decimal(str(vat))
    net = (q * p).quantize(Decimal("0.01"))
    tax = (net * v / Decimal("100")).quantize(Decimal("0.01")) if v > 0 else Decimal("0.00")
    return _post_local_invoice_via_api(
        tenant,
        supplier,
        number=number,
        items_data=[
            {
                "product": product,
                "name": product.name_ar,
                "quantity": q,
                "unit_price": p,
                "total_price": net,
                "is_taxable": v > 0,
                "vat_percent": v,
            }
        ],
        tax_amount=tax,
        receive_on_post=False,
    )


def _jl_map(journal):
    rows = {}
    for jl in JournalLine.objects.filter(journal=journal):
        key = (jl.account_id, jl.partner_id)
        d, c = rows.get(key, (Decimal("0.00"), Decimal("0.00")))
        rows[key] = (d + Decimal(str(jl.base_debit)), c + Decimal(str(jl.base_credit)))
    return rows


# ── 1) الحالة 1: مدفوعة 464، استُلم 2، إرجاع 2 غير مستلمتين ──────────────────

def test_01_case_1_paid_invoice_partial_receive_return_unreceived(env):
    tenant, supplier, product, ap, _inv, cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-C1")
    pay_purchase_invoice(
        orig, cash=Decimal("464.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    orig_item = orig.items.get()
    _receive(_grn_env(tenant, supplier, product), orig, orig_item, "2")

    client, headers = _api_client(tenant)
    create_res = client.post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "original_invoice": orig.pk,
            "supplier": supplier.id,
            "return_date": "2026-06-15",
            "lines": [{"return_of_item": orig_item.id, "quantity": 2}],
        },
        format="json",
        **headers,
    )
    assert create_res.status_code == 201, create_res.content
    ret = PurchaseInvoice.objects.get(pk=create_res.json()["id"])
    assert ret.return_mode == PurchaseInvoice.RETURN_MODE_INVOICE
    assert ret.items.get().return_of_item_id == orig_item.id

    post_res = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/post-to-accounting/",
        {},
        format="json",
        **headers,
    )
    assert post_res.status_code == 200, post_res.content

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
    assert not StockMovement.objects.filter(
        tenant=tenant, reference_type="PURCHASE_RETURN", reference_id=ret.id,
    ).exists()
    assert orig_item.received_quantity == Decimal("2.0000")
    assert orig_item.returned_quantity == Decimal("2.0000")
    assert orig.receipt_status == PurchaseInvoice.RECEIPT_FULL

    # رصيد 2110 الخاص بهذه الفاتورة = صفر (400 مدين - 200 استلام - 200 مرتجع)
    inv_2110_agg = JournalLine.objects.filter(
        tenant=tenant,
        account=gr_ir,
        journal_id__in=[orig.journal_id, ret.journal_id] + list(
            orig.receipts.values_list("journal_id", flat=True)
        ),
    ).aggregate(d=Sum("base_debit"), c=Sum("base_credit"))
    assert (inv_2110_agg["d"] or Decimal("0")) - (inv_2110_agg["c"] or Decimal("0")) == Decimal("0.00")


# ── 2) الحالة 2: غير مدفوعة، نفس الإرجاع ─────────────────────────────────────

def test_02_case_2_unpaid_invoice_same_journal(env):
    tenant, supplier, product, ap, _inv, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-C2")
    orig_item = orig.items.get()
    _receive(_grn_env(tenant, supplier, product), orig, orig_item, "2")

    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 2}],
        user=tenant._owner,
    )
    assert ret.return_mode == PurchaseInvoice.RETURN_MODE_INVOICE
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()

    gr_ir = Account.objects.get(tenant=tenant, code="2110")
    vat_acc = Account.objects.get(tenant=tenant, code="1105")
    assert _jl_map(ret.journal) == {
        (ap.id, supplier.id): (Decimal("232.00"), Decimal("0.00")),
        (gr_ir.id, None): (Decimal("0.00"), Decimal("200.00")),
        (vat_acc.id, None): (Decimal("0.00"), Decimal("32.00")),
    }


# ── 3) الحالة 8: يتجاوز غير المستلم (2 مستلمة من 4) ──────────────────────────

def test_03_case_8_exceeds_unreceived_refuses_with_received_excess(env):
    tenant, supplier, product, _ap, _inv, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-C8")
    orig_item = orig.items.get()
    _receive(_grn_env(tenant, supplier, product), orig, orig_item, "2")

    client, headers = _api_client(tenant)
    before_count = PurchaseInvoice.objects.filter(tenant=tenant, is_return=True).count()

    res4 = client.post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "original_invoice": orig.pk,
            "supplier": supplier.id,
            "return_date": "2026-06-15",
            "ship_goods_on_post": False,
            "lines": [{"return_of_item": orig_item.id, "quantity": 4}],
        },
        format="json",
        **headers,
    )
    assert res4.status_code == 400
    assert res4.json()["error"] == "2 مستلمة: أنشئ مرتجع إرسالية أولاً أو اختر الإخراج عند الترحيل"
    assert PurchaseInvoice.objects.filter(tenant=tenant, is_return=True).count() == before_count

    res3 = client.post(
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
    assert res3.status_code == 400
    assert res3.json()["error"] == "1 مستلمة: أنشئ مرتجع إرسالية أولاً أو اختر الإخراج عند الترحيل"


# ── 4) تجاوز الكمية المفوترة (5 من 4) ───────────────────────────────────────

def test_04_over_return_exceeding_q_minus_c_refuses_with_available(env):
    tenant, supplier, product, _ap, _inv, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-OVR")
    orig_item = orig.items.get()

    client, headers = _api_client(tenant)
    res = client.post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "original_invoice": orig.pk,
            "supplier": supplier.id,
            "return_date": "2026-06-15",
            "lines": [{"return_of_item": orig_item.id, "quantity": 5}],
        },
        format="json",
        **headers,
    )
    assert res.status_code == 400
    assert res.json()["error"] == (
        f"البند «{orig_item.name}»: الكمية المرتجعة (5) تتجاوز المتاح "
        "القابل للإرجاع (4 من أصل 4)."
    )


# ── 5) التقريب التراكمي (§10.1.2): 3 × 33.33 بضريبة 16% ─────────────────────

def test_05_cumulative_rounding_three_returns_close_to_exact_posted_basis(env):
    tenant, supplier, product, ap, _inv, _cash = env
    orig = _post_std_local_invoice(
        tenant, supplier, product, number="PINV-M3B-RND", qty="3", price="33.33", vat="16",
    )
    orig_item = orig.items.get()
    assert orig_item.posted_net_base == Decimal("99.99")
    assert orig_item.posted_tax_base == Decimal("16.00")
    assert orig_item.posted_clearing_base == Decimal("99.99")

    gr_ir = Account.objects.get(tenant=tenant, code="2110")
    vat_acc = Account.objects.get(tenant=tenant, code="1105")

    tax_credits = []
    net_credits = []
    for idx in range(3):
        ret = create_purchase_return(
            tenant,
            original_invoice=orig,
            partner=supplier,
            return_date=f"2026-06-1{5 + idx}",
            lines=[{"return_of_item": orig_item.id, "quantity": 1}],
            user=tenant._owner,
        )
        post_purchase_return(ret, user=tenant._owner)
        ret.refresh_from_db()
        jmap = _jl_map(ret.journal)
        tax_credits.append(jmap[(vat_acc.id, None)][1])
        net_credits.append(jmap[(gr_ir.id, None)][1])
        assert jmap[(ap.id, supplier.id)][0] == net_credits[-1] + tax_credits[-1]

    assert tax_credits == [Decimal("5.33"), Decimal("5.34"), Decimal("5.33")]
    assert sum(tax_credits) == orig_item.posted_tax_base
    assert sum(net_credits) == orig_item.posted_net_base
    assert sum(net_credits) == orig_item.posted_clearing_base

    orig_item.refresh_from_db()
    assert orig_item.returned_quantity == Decimal("3.0000")
    assert orig_item.returned_net_base == Decimal("99.99")
    assert orig_item.returned_tax_base == Decimal("16.00")
    assert orig_item.returned_clearing_base == Decimal("99.99")


# ── 6) بند مصروف (بلا منتج): يعكس على posted_account لا 2110 ─────────────────

def test_06_expense_item_credits_posted_expense_account_not_2110(env):
    tenant, supplier, _product, ap, _inv, _cash = env
    exp_acc = Account.objects.filter(tenant=tenant, account_type="Expense").first()
    if exp_acc is None:
        exp_acc = Account.objects.create(
            tenant=tenant, code="5398", name="مصروف صيانة", account_type="Expense", is_active=True,
        )
    orig = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M3B-EXP",
        items_data=[
            {
                "product": None,
                "name": "خدمة استشارية",
                "quantity": 2,
                "unit_price": 100,
                "total_price": 200,
                "is_taxable": True,
                "vat_percent": 16,
                "expense_account": exp_acc,
            }
        ],
        tax_amount=Decimal("32.00"),
        receive_on_post=False,
    )
    orig_item = orig.items.get()
    assert orig_item.posted_account_id == exp_acc.id

    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()

    vat_acc = Account.objects.get(tenant=tenant, code="1105")
    assert _jl_map(ret.journal) == {
        (ap.id, supplier.id): (Decimal("116.00"), Decimal("0.00")),
        (exp_acc.id, None): (Decimal("0.00"), Decimal("100.00")),
        (vat_acc.id, None): (Decimal("0.00"), Decimal("16.00")),
    }


# ── 7) قفل السعر: تجاهل unit_price المُرسل (999) واستخدام الأساس ─────────────

def test_07_price_lock_ignores_client_unit_price_and_uses_basis(env):
    tenant, supplier, product, ap, _inv, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-PRC")
    orig_item = orig.items.get()

    client, headers = _api_client(tenant)
    res = client.post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "original_invoice": orig.pk,
            "supplier": supplier.id,
            "return_date": "2026-06-15",
            "lines": [{"return_of_item": orig_item.id, "quantity": 2, "unit_price": 999}],
        },
        format="json",
        **headers,
    )
    assert res.status_code == 201, res.content
    ret = PurchaseInvoice.objects.get(pk=res.json()["id"])
    assert Decimal(str(ret.items.get().unit_price)) == Decimal("100.00")

    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    gr_ir = Account.objects.get(tenant=tenant, code="2110")
    vat_acc = Account.objects.get(tenant=tenant, code="1105")
    assert _jl_map(ret.journal) == {
        (ap.id, supplier.id): (Decimal("232.00"), Decimal("0.00")),
        (gr_ir.id, None): (Decimal("0.00"), Decimal("200.00")),
        (vat_acc.id, None): (Decimal("0.00"), Decimal("32.00")),
    }


# ── 8) حارس الأساس (§10.5): NULL، عدم تطابق، ثم إلغاء وإعادة ترحيل الأصل ────

def test_08_basis_guard_null_and_mismatch_then_unpost_repost_allows_return(env, monkeypatch, caplog):
    from django.core.exceptions import ValidationError
    import logistics.purchase_return_basis as prb

    tenant, supplier, product, _ap, _inv, _cash = env
    wh = Warehouse.objects.get(tenant=tenant, is_default=True)

    # أ) فاتورة غير مرحّلة رُحّلت باستلام جزئي => أساسها NULL (M3a)
    partial_orig = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PINV-M3B-PART",
        invoice_date="2026-06-01",
        partner=supplier,
        currency=tenant._cur,
        exchange_rate=Decimal("1"),
        subtotal=Decimal("400.00"),
        tax_amount=Decimal("64.00"),
        grand_total=Decimal("464.00"),
    )
    part_item = PurchaseInvoiceItem.objects.create(
        invoice=partial_orig,
        product=product,
        name=product.name_ar,
        quantity=Decimal("4"),
        unit_price=Decimal("100"),
        total_price=Decimal("400"),
        is_taxable=True,
        vat_percent=Decimal("16"),
    )
    receive_purchase_invoice(
        partial_orig,
        lines=[{"item_id": part_item.id, "quantity": Decimal("2"), "warehouse_id": wh.id}],
        user=tenant._owner,
        movement_date="2026-06-01",
        receipt_date="2026-06-01",
    )
    partial_orig.refresh_from_db()
    part_item.refresh_from_db()
    assert part_item.posted_net_base is None

    expected_msg = (
        f"لا يوجد أساس عكسٍ مطابقٌ لقيد الفاتورة الأصلية {partial_orig.invoice_number}: "
        "ألغِ ترحيلها وأعد ترحيلها ثم أنشئ المرتجع"
    )
    with caplog.at_level(logging.WARNING, logger="logistics"):
        with pytest.raises(ValidationError) as exc_null:
            create_purchase_return(
                tenant,
                original_invoice=partial_orig,
                partner=supplier,
                return_date="2026-06-15",
                lines=[{"return_of_item": part_item.id, "quantity": 1}],
                user=tenant._owner,
            )
    assert exc_null.value.messages[0] == expected_msg
    assert any(
        r.levelno == logging.WARNING and f"PURCHASE_INVOICE:{partial_orig.id}" in r.getMessage()
        for r in caplog.records
    )

    # ب) أساس غير مطابق للقيد (monkeypatch) عند الإنشاء وعند الترحيل، ثم إلغاء وإعادة ترحيل
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-MISM")
    orig_item = orig.items.get()
    draft_ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 2}],
        user=tenant._owner,
    )

    with monkeypatch.context() as mp:
        mp.setattr(prb, "basis_matches_journal", lambda _inv, _b: (False, "M3B-SENTINEL"))
        expected_mism_msg = (
            f"لا يوجد أساس عكسٍ مطابقٌ لقيد الفاتورة الأصلية {orig.invoice_number}: "
            "ألغِ ترحيلها وأعد ترحيلها ثم أنشئ المرتجع"
        )
        with pytest.raises(ValidationError) as exc_create:
            create_purchase_return(
                tenant,
                original_invoice=orig,
                partner=supplier,
                return_date="2026-06-15",
                lines=[{"return_of_item": orig_item.id, "quantity": 1}],
                user=tenant._owner,
            )
        assert exc_create.value.messages[0] == expected_mism_msg

        with pytest.raises(ValidationError) as exc_post:
            post_purchase_return(draft_ret, user=tenant._owner)
        assert exc_post.value.messages[0] == expected_mism_msg

    # إلغاء ترحيل الفاتورة جزئية الاستلام وإعادة ترحيلها بدون استلام -> يُخزَّن الأساس -> ينجح المرتجع
    client, headers = _api_client(tenant)
    unpost_res = client.post(
        f"/api/logistics/purchase-invoices/{partial_orig.pk}/unpost/", {}, format="json", **headers,
    )
    assert unpost_res.status_code == 200, unpost_res.content
    repost_res = client.post(
        f"/api/logistics/purchase-invoices/{partial_orig.pk}/post-to-accounting/",
        {"receive_on_post": False}, format="json", **headers,
    )
    assert repost_res.status_code == 201, repost_res.content
    part_item.refresh_from_db()
    assert part_item.posted_net_base == Decimal("400.00")

    ok_ret = create_purchase_return(
        tenant,
        original_invoice=partial_orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": part_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    post_purchase_return(ok_ret, user=tenant._owner)
    assert ok_ret.is_posted is True


# ── 9) الأقفال: ترتيب الأقفال، القراءة بعد القفل، والمستندات المتنافسة ─────────

def test_09_locks_order_reread_after_lock_and_competing_documents(env, monkeypatch):
    from django.core.exceptions import ValidationError
    from django.db.models.query import QuerySet

    tenant, supplier, product, _ap, _inv, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-LCK")
    orig_item = orig.items.get()
    _receive(_grn_env(tenant, supplier, product), orig, orig_item, "2")  # R=2, U=2

    # مستندان متنافسان على نفس القطعتين غير المستلمتين (U=2)
    ret1 = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 2}],
        user=tenant._owner,
    )
    ret2 = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-16",
        lines=[{"return_of_item": orig_item.id, "quantity": 2}],
        ship_goods_on_post=False,
        user=tenant._owner,
    )

    calls: list[tuple[str, tuple]] = []
    real_sfu = QuerySet.select_for_update

    def spy_sfu(qs, *args, **kwargs):
        calls.append((qs.model.__name__, tuple(qs.query.order_by)))
        return real_sfu(qs, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(QuerySet, "select_for_update", spy_sfu)
        post_purchase_return(ret1, user=tenant._owner)

    # الترتيب: الفاتورة الأصلية ← بنودها بالـid ← مستند المرتجع (قبل قفل القيد)
    pi_item_calls = [(m, o) for m, o in calls if m in ("PurchaseInvoice", "PurchaseInvoiceItem")]
    assert pi_item_calls[:3] == [
        ("PurchaseInvoice", ()),
        ("PurchaseInvoiceItem", ("id",)),
        ("PurchaseInvoice", ()),
    ]

    # الثاني يُرفض لأن U صار 0 (2 مستلمة من 4 وC=2)
    with pytest.raises(
        ValidationError,
        match="2 مستلمة: أنشئ مرتجع إرسالية أولاً أو اختر الإخراج عند الترحيل",
    ) as exc2:
        post_purchase_return(ret2, user=tenant._owner)
    assert exc2.value.messages[0] == "2 مستلمة: أنشئ مرتجع إرسالية أولاً أو اختر الإخراج عند الترحيل"

    # إثبات إعادة القراءة بعد القفل (قيمة Q/R/C المتغيّرة بعد القفل تُقرأ من القفل لا من كائن سابق)
    orig2 = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-LCK2")
    orig2_item = orig2.items.get()
    ret3 = create_purchase_return(
        tenant,
        original_invoice=orig2,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig2_item.id, "quantity": 2}],
        user=tenant._owner,
    )
    # نعدّل returned_quantity في القاعدة لحظة أخذ أول قفل للفاتورة
    hook_fired = {"done": False}

    def racer_sfu(qs, *args, **kwargs):
        if qs.model.__name__ == "PurchaseInvoice" and not hook_fired["done"]:
            hook_fired["done"] = True
            PurchaseInvoiceItem.objects.filter(pk=orig2_item.pk).update(returned_quantity=Decimal("3.0000"))
        return real_sfu(qs, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(QuerySet, "select_for_update", racer_sfu)
        with pytest.raises(ValidationError, match="تتجاوز المتاح القابل للإرجاع"):
            post_purchase_return(ret3, user=tenant._owner)


# ── 10) إلغاء ترحيل مرتجع الفاتورة ثم إعادة ترحيله ──────────────────────────

def test_10_unpost_invoice_return_resets_c_and_basis_and_repost_works(env):
    tenant, supplier, product, ap, _inv, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-UNP")
    orig_item = orig.items.get()
    _receive(_grn_env(tenant, supplier, product), orig, orig_item, "2")

    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 2}],
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    orig.refresh_from_db()
    assert orig.receipt_status == PurchaseInvoice.RECEIPT_FULL

    client, headers = _api_client(tenant)
    unpost_res = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/unpost/", {}, format="json", **headers,
    )
    assert unpost_res.status_code == 200, unpost_res.content

    ret.refresh_from_db()
    orig.refresh_from_db()
    orig_item.refresh_from_db()
    assert ret.is_posted is False
    assert ret.journal_id is None
    assert ret.status == "draft"
    assert not JournalHeader.objects.filter(
        tenant=tenant, reference_type="PURCHASE_RETURN", reference_id=ret.pk,
    ).exists()
    assert orig_item.returned_quantity == Decimal("0.0000")
    assert orig_item.returned_net_base == Decimal("0.00")
    assert orig_item.returned_tax_base == Decimal("0.00")
    assert orig_item.returned_clearing_base == Decimal("0.00")
    assert orig.receipt_status == PurchaseInvoice.RECEIPT_PARTIAL

    # إعادة الترحيل تعمل بنفس الدقة
    repost_res = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/post-to-accounting/", {}, format="json", **headers,
    )
    assert repost_res.status_code == 200, repost_res.content
    orig.refresh_from_db()
    orig_item.refresh_from_db()
    assert orig_item.returned_quantity == Decimal("2.0000")
    assert orig_item.returned_net_base == Decimal("200.00")
    assert orig.receipt_status == PurchaseInvoice.RECEIPT_FULL


# ── 11) الحالة 18: إلغاء ترحيل الأصل وعليه مرتجع مرحّل (مباشر + recalculate_landed_cost) ──

def test_11_case_18_unpost_original_with_posted_return_refused_and_recalculate_blocked(env):
    tenant, supplier, product, _ap, _inv, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-C18")
    orig_item = orig.items.get()

    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)

    client, headers = _api_client(tenant)
    res = client.post(
        f"/api/logistics/purchase-invoices/{orig.pk}/unpost/", {}, format="json", **headers,
    )
    assert res.status_code == 400
    assert ret.invoice_number in res.json()["error"]
    orig.refresh_from_db()
    assert orig.is_posted is True

    # نفس الحارس عبر recalculate-landed-cost مع auto_repost=True
    intl_inv, shipment, clearance = _setup_international_invoice(tenant, supplier, product)
    post_intl = client.post(
        f"/api/logistics/purchase-invoices/{intl_inv.pk}/post-to-accounting/",
        {"receive_on_post": False},
        format="json",
        **headers,
    )
    assert post_intl.status_code == 201, post_intl.content
    intl_inv.refresh_from_db()

    intl_ret = create_purchase_return(
        tenant,
        original_invoice=intl_inv,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"product": product.id, "quantity": 1, "unit_price": 100}],
        user=tenant._owner,
    )
    post_purchase_return(intl_ret, user=tenant._owner)

    LocalShipment.objects.create(
        tenant=tenant,
        shipment=shipment,
        clearance=clearance,
        carrier=supplier,
        amount=Decimal("200"),
        currency=tenant._cur,
        exchange_rate=Decimal("1"),
        status="delivered",
        capitalize_to_inventory=True,
    )
    recalc_res = client.post(
        "/api/logistics/purchase-invoices/recalculate-landed-cost/",
        {"shipment_id": shipment.id, "auto_repost": True},
        format="json",
        **headers,
    )
    assert recalc_res.status_code == 409
    assert intl_ret.invoice_number in recalc_res.json()["error"]
    intl_inv.refresh_from_db()
    assert intl_inv.is_posted is True


# ── 12) الحالة 21: مرتجع قديم legacy_combined مرحّل لا يتغيّر ويُلغى بالمسار القديم ──

def test_12_case_21_legacy_combined_return_untouched_and_unposts_via_legacy_path(env):
    from inventory.services import record_stock_movement

    tenant, supplier, _product, _ap, inv_acc, _cash = env
    product = Product.objects.create(
        tenant=tenant, sku="SKU-M3B-C21", name_ar="صنف-M3B-21",
        quantity_on_hand=Decimal("0"), avg_cost=Decimal("50"),
    )
    wh = Warehouse.objects.get(tenant=tenant, is_default=True)
    record_stock_movement(
        product=product,
        movement_type="IN",
        quantity=Decimal("5"),
        unit_cost=Decimal("50"),
        reference_type="ADJUSTMENT",
        reference_id=1,
        movement_date="2026-06-01",
        notes="طبقة افتتاحية لاختبار legacy_combined",
        tenant=tenant,
        warehouse=wh,
    )
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-C21")

    legacy_ret = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PRET-LEG-21",
        invoice_date="2026-06-15",
        partner=supplier,
        currency=tenant._cur,
        exchange_rate=Decimal("1"),
        is_return=True,
        original_invoice=orig,
        return_mode=PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED,
        subtotal=Decimal("100.00"),
        tax_amount=Decimal("16.00"),
        grand_total=Decimal("116.00"),
    )
    PurchaseInvoiceItem.objects.create(
        invoice=legacy_ret,
        product=product,
        name=product.name_ar,
        quantity=Decimal("1"),
        unit_price=Decimal("100"),
        total_price=Decimal("100"),
        is_taxable=True,
        vat_percent=Decimal("16"),
    )

    product.refresh_from_db()
    qty_before = product.quantity_on_hand

    post_purchase_return(legacy_ret, user=tenant._owner)
    legacy_ret.refresh_from_db()
    product.refresh_from_db()
    assert legacy_ret.is_posted is True
    assert product.quantity_on_hand == qty_before - Decimal("1")
    assert StockMovement.objects.filter(
        tenant=tenant, reference_type="PURCHASE_RETURN", reference_id=legacy_ret.pk,
    ).exists()
    # قيد legacy_combined يمسّ 1104 لا 2110
    assert JournalLine.objects.filter(journal=legacy_ret.journal, account=inv_acc).exists()
    assert orig.items.get().returned_quantity == Decimal("0.0000")

    client, headers = _api_client(tenant)
    unpost_res = client.post(
        f"/api/logistics/purchase-invoices/{legacy_ret.pk}/unpost/", {}, format="json", **headers,
    )
    assert unpost_res.status_code == 200, unpost_res.content
    product.refresh_from_db()
    assert product.quantity_on_hand == qty_before
    assert not StockMovement.objects.filter(
        tenant=tenant, reference_type="PURCHASE_RETURN", reference_id=legacy_ret.pk,
    ).exists()


# ── 13) الحالة 22: تاريخ المرتجع في فترة مالية مغلقة ──────────────────────────

def test_13_case_22_closed_period_on_return_date_refused_even_when_original_open(env):
    from django.core.exceptions import ValidationError

    tenant, supplier, product, _ap, _inv, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-C22")
    orig_item = orig.items.get()

    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-07-10",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    FiscalPeriod.objects.filter(
        tenant=tenant, start_date__lte="2026-07-10", end_date__gte="2026-07-10",
    ).update(is_closed=True)

    with pytest.raises(ValidationError, match="مغلقة"):
        post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    assert ret.is_posted is False


# ── 14) الترقيم عبر next_document_number('purchase_return') ──────────────────

def test_14_numbering_uses_next_document_number_purchase_return(env):
    from tenants.models import TenantBook

    tenant, supplier, product, _ap, _inv, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-NUM")
    orig_item = orig.items.get()

    book = TenantBook.objects.filter(tenant=tenant, document_type="purchase_return", book_number=0).first()
    start_seq = book.last_used_number if book else 0

    ret1 = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    ret2 = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-16",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    book = TenantBook.objects.get(tenant=tenant, document_type="purchase_return", book_number=0)
    assert ret1.invoice_number == f"PRET-{start_seq + 1:04d}"
    assert ret2.invoice_number == f"PRET-{start_seq + 2:04d}"
    assert book.last_used_number == start_seq + 2


# ── 15) سطر بـ product فقط مع تكرّر المنتج بالأصل، وبند أجنبي ─────────────────

def test_15_product_only_with_duplicate_product_or_foreign_item_id_refused(env):
    from django.core.exceptions import ValidationError

    tenant, supplier, product, _ap, _inv, _cash = env
    orig = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M3B-DUP",
        items_data=[
            {"product": product, "name": product.name_ar, "quantity": 2, "unit_price": 100, "total_price": 200},
            {"product": product, "name": product.name_ar, "quantity": 3, "unit_price": 120, "total_price": 360},
        ],
        receive_on_post=False,
    )
    other_orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-OTH")
    foreign_item = other_orig.items.get()

    with pytest.raises(ValidationError, match="مكرّر في أكثر من بند") as exc_dup:
        create_purchase_return(
            tenant,
            original_invoice=orig,
            partner=supplier,
            return_date="2026-06-15",
            lines=[{"product": product.id, "quantity": 1}],
            user=tenant._owner,
        )
    assert product.name_ar in str(exc_dup.value)

    with pytest.raises(ValidationError, match="لا ينتمي للفاتورة الأصلية"):
        create_purchase_return(
            tenant,
            original_invoice=orig,
            partner=supplier,
            return_date="2026-06-15",
            lines=[{"return_of_item": foreign_item.id, "quantity": 1}],
            user=tenant._owner,
        )


# ── 16) نقطة returnable-lines: صفّ لكل بند مع Q/R/C/U/returnable/locked_unit_price ─

def test_16_returnable_lines_endpoint_per_item_with_q_r_c_u_and_locked_price(env):
    tenant, supplier, product, _ap, _inv, _cash = env
    orig = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M3B-RL",
        items_data=[
            {
                "product": product,
                "name": "إطار سطر 1",
                "quantity": 4,
                "unit_price": 100,
                "total_price": 400,
                "is_taxable": True,
                "vat_percent": 16,
            },
            {
                "product": product,
                "name": "إطار سطر 2",
                "quantity": 3,
                "unit_price": 120,
                "total_price": 360,
                "is_taxable": True,
                "vat_percent": 16,
            },
        ],
        tax_amount=Decimal("121.60"),
        receive_on_post=False,
    )
    i1, i2 = list(orig.items.order_by("id"))
    _receive(_grn_env(tenant, supplier, product), orig, i1, "2")
    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": i1.id, "quantity": 1}],
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)

    # مسودّة مرتجع غير مرحّلة لا تُحسب في C
    create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-16",
        lines=[{"return_of_item": i2.id, "quantity": 1}],
        user=tenant._owner,
    )

    client, headers = _api_client(tenant)
    res = client.get(f"/api/logistics/purchase-invoices/{orig.pk}/returnable-lines/", **headers)
    assert res.status_code == 200, res.content
    rows = res.json()["lines"]
    assert len(rows) == 2

    r1, r2 = rows[0], rows[1]
    assert r1["return_of_item"] == i1.id
    assert Decimal(r1["Q"]) == Decimal("4")
    assert Decimal(r1["R"]) == Decimal("2")
    assert Decimal(r1["C"]) == Decimal("1")
    assert Decimal(r1["U"]) == Decimal("1")
    assert Decimal(r1["returnable"]) == Decimal("3")
    assert Decimal(r1["locked_unit_price"]) == Decimal("100")
    assert Decimal(r1["invoiced_qty"]) == Decimal("4")
    assert Decimal(r1["returned_qty"]) == Decimal("1")
    assert Decimal(r1["remaining_qty"]) == Decimal("3")

    assert r2["return_of_item"] == i2.id
    assert Decimal(r2["Q"]) == Decimal("3")
    assert Decimal(r2["R"]) == Decimal("0")
    assert Decimal(r2["C"]) == Decimal("0")
    assert Decimal(r2["U"]) == Decimal("3")
    assert Decimal(r2["returnable"]) == Decimal("3")
    assert Decimal(r2["locked_unit_price"]) == Decimal("120")


# ── 17) سقف الاستلام: بعد إرجاع 2 غير مستلمتين من 4، استلام 3 يُرفض بالمتاح (2) ──

def test_17_receive_cap_refuses_exceeding_u_after_invoice_return(env):
    from django.core.exceptions import ValidationError

    tenant, supplier, product, _ap, _inv, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-RCV")
    orig_item = orig.items.get()
    wh = Warehouse.objects.get(tenant=tenant, is_default=True)

    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 2}],
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)

    with pytest.raises(ValidationError, match="تتجاوز المتبقي") as exc:
        receive_purchase_invoice(
            orig,
            lines=[{"item_id": orig_item.id, "quantity": Decimal("3"), "warehouse_id": wh.id}],
            user=tenant._owner,
            movement_date="2026-06-16",
            receipt_date="2026-06-16",
        )
    assert exc.value.messages[0] == (
        f"البند «{orig_item.name}»: الكمية المطلوب استلامها (3) تتجاوز المتبقي (2.0000)."
    )


# ── 18) ترحيل M3a (13a): أول قيد من receive_purchase_invoice ليس PURCHASE_INVOICE ──

def test_18_m3a_carryover_receive_first_journal_not_purchase_invoice_keeps_basis_null(env, monkeypatch):
    import accounting.services as acc_services

    tenant, supplier, product, _ap, _inv, _cash = env
    wh = Warehouse.objects.get(tenant=tenant, is_default=True)
    orig = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PINV-M3B-13A",
        invoice_date="2026-06-01",
        partner=supplier,
        currency=tenant._cur,
        exchange_rate=Decimal("1"),
        subtotal=Decimal("400.00"),
        tax_amount=Decimal("64.00"),
        grand_total=Decimal("464.00"),
    )
    item = PurchaseInvoiceItem.objects.create(
        invoice=orig,
        product=product,
        name=product.name_ar,
        quantity=Decimal("4"),
        unit_price=Decimal("100"),
        total_price=Decimal("400"),
        is_taxable=True,
        vat_percent=Decimal("16"),
    )

    real_post_journal = acc_services.post_journal

    def grn_ref_post_journal(*args, **kwargs):
        kwargs["reference_type"] = "PURCHASE_GRN"
        return real_post_journal(*args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(acc_services, "post_journal", grn_ref_post_journal)
        receive_purchase_invoice(
            orig,
            lines=[{"item_id": item.id, "quantity": Decimal("4"), "warehouse_id": wh.id}],
            user=tenant._owner,
            movement_date="2026-06-01",
            receipt_date="2026-06-01",
        )

    orig.refresh_from_db()
    item.refresh_from_db()
    assert orig.is_posted is True
    assert orig.journal.reference_type == "PURCHASE_GRN"
    for field in (
        "posted_account_id",
        "posted_net_base",
        "posted_tax_base",
        "posted_clearing_base",
        "returned_net_base",
        "returned_tax_base",
        "returned_clearing_base",
    ):
        assert getattr(item, field) is None, f"{field} must remain NULL when first journal is not PURCHASE_INVOICE"

    # الكمية كلها مستلمة والأساس فارغ: مرتجع الفاتورة يُرفض ولا يُنشأ مستند مرتجع.
    from django.core.exceptions import ValidationError
    assert item.received_quantity == Decimal("4.0000")
    with pytest.raises(ValidationError, match="لا يوجد أساس عكسٍ مطابقٌ لقيد الفاتورة الأصلية"):
        create_purchase_return(
            tenant,
            original_invoice=orig,
            partner=supplier,
            return_date="2026-06-15",
            lines=[{"return_of_item": item.id, "quantity": 1}],
            user=tenant._owner,
        )
    assert not PurchaseInvoice.objects.filter(
        tenant=tenant, is_return=True, original_invoice=orig,
    ).exists()


# ── 19) B1 تقريب فقط: 3 × 50 وخصم رأس 50 ───────────────────────────────────

def test_19_b1_rounding_3x50_discount_50_uses_clearing_basis_and_closes_2110(env):
    tenant, supplier, product, ap, _inv, _cash = env
    orig = _post_local_invoice_via_api(
        tenant,
        supplier,
        number="PINV-M3B-B1R",
        items_data=[
            {"product": product, "name": "بند أ", "quantity": 1, "unit_price": 50, "total_price": 50, "is_taxable": True, "vat_percent": 16},
            {"product": product, "name": "بند ب", "quantity": 1, "unit_price": 50, "total_price": 50, "is_taxable": True, "vat_percent": 16},
            {"product": product, "name": "بند ج", "quantity": 1, "unit_price": 50, "total_price": 50, "is_taxable": True, "vat_percent": 16},
        ],
        discount_amount=Decimal("50.00"),
        tax_amount=Decimal("16.00"),
        receive_on_post=False,
    )
    i1, i2, i3 = list(orig.items.order_by("id"))
    assert [i1.posted_net_base, i2.posted_net_base, i3.posted_net_base] == [
        Decimal("33.34"), Decimal("33.33"), Decimal("33.33"),
    ]
    assert [i1.posted_clearing_base, i2.posted_clearing_base, i3.posted_clearing_base] == [
        Decimal("33.33"), Decimal("33.33"), Decimal("33.34"),
    ]

    gr_ir = Account.objects.get(tenant=tenant, code="2110")
    vat_acc = Account.objects.get(tenant=tenant, code="1105")

    ret1 = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": i1.id, "quantity": 1}],
        user=tenant._owner,
    )
    post_purchase_return(ret1, user=tenant._owner)
    ret1.refresh_from_db()
    jmap1 = _jl_map(ret1.journal)
    cr_2110_1 = jmap1[(gr_ir.id, None)][1]
    cr_vat_1 = jmap1[(vat_acc.id, None)][1]
    dr_ap_1 = jmap1[(ap.id, supplier.id)][0]
    assert cr_2110_1 == Decimal("33.33")
    assert dr_ap_1 == Decimal("33.33") + cr_vat_1
    assert ret1.subtotal == Decimal("33.33")
    assert ret1.grand_total == dr_ap_1

    ret2 = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-16",
        lines=[{"return_of_item": i2.id, "quantity": 1}],
        user=tenant._owner,
    )
    post_purchase_return(ret2, user=tenant._owner)

    ret3 = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-17",
        lines=[{"return_of_item": i3.id, "quantity": 1}],
        user=tenant._owner,
    )
    post_purchase_return(ret3, user=tenant._owner)

    total_cr_2110 = Decimal("0.00")
    total_ap_net = Decimal("0.00")
    for r in (ret1, ret2, ret3):
        r.refresh_from_db()
        jm = _jl_map(r.journal)
        total_cr_2110 += jm[(gr_ir.id, None)][1]
        total_ap_net += jm[(ap.id, supplier.id)][0] - jm[(vat_acc.id, None)][1]

    for it in (i1, i2, i3):
        it.refresh_from_db()
        assert it.returned_clearing_base == it.posted_clearing_base

    assert total_cr_2110 == (i1.posted_clearing_base + i2.posted_clearing_base + i3.posted_clearing_base)
    assert total_ap_net == Decimal("100.00")


# ── 20) B1 رسوم مرسملة على البضاعة تُرفض عند الإنشاء والترحيل ─────────────────

def test_20_b1_capitalized_fee_refused_for_goods_at_create_and_post_but_expense_allowed(env):
    from django.core.exceptions import ValidationError
    from logistics.models import PurchaseInvoiceFee

    tenant, supplier, product, ap, _inv, _cash = env
    exp_acc = Account.objects.filter(tenant=tenant, account_type="Expense").first()
    if exp_acc is None:
        exp_acc = Account.objects.create(
            tenant=tenant, code="5397", name="مصروف شحن", account_type="Expense", is_active=True,
        )

    orig = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PINV-M3B-CAP",
        invoice_date="2026-06-01",
        partner=supplier,
        currency=tenant._cur,
        exchange_rate=Decimal("1"),
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        subtotal=Decimal("500.00"),
        tax_amount=Decimal("0.00"),
        grand_total=Decimal("500.00"),
    )
    goods_item = PurchaseInvoiceItem.objects.create(
        invoice=orig,
        product=product,
        name=product.name_ar,
        quantity=Decimal("4"),
        unit_price=Decimal("100"),
        total_price=Decimal("400"),
    )
    exp_item = PurchaseInvoiceItem.objects.create(
        invoice=orig,
        product=None,
        name="خدمة تركيب",
        quantity=Decimal("1"),
        unit_price=Decimal("100"),
        total_price=Decimal("100"),
        expense_account=exp_acc,
    )
    PurchaseInvoiceFee.objects.create(
        tenant=tenant,
        invoice=orig,
        expense_account=exp_acc,
        description="رسم محلي مرسمل",
        amount=Decimal("40.00"),
        capitalize_to_inventory=True,
    )
    client, headers = _api_client(tenant)
    post_orig = client.post(
        f"/api/logistics/purchase-invoices/{orig.pk}/post-to-accounting/",
        {"receive_on_post": False},
        format="json",
        **headers,
    )
    assert post_orig.status_code == 201, post_orig.content

    expected_err = (
        "الفاتورة الأصلية تحمل رسوماً أو عمولة أو ضريبة مرسملة على البضاعة؛ "
        "مرتجع الفاتورة لبنود البضاعة فيها غير مدعوم بعد."
    )
    res_create = client.post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "original_invoice": orig.pk,
            "supplier": supplier.id,
            "return_date": "2026-06-15",
            "lines": [{"return_of_item": goods_item.id, "quantity": 1}],
        },
        format="json",
        **headers,
    )
    assert res_create.status_code == 400
    assert res_create.json()["error"] == expected_err

    # مسودّة سابقة في القاعدة لبند بضاعة يُرفض ترحيلها بالرسالة نفسها دون قيد أو تغيير C
    draft_ret = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PRET-CAP-DRF",
        invoice_date="2026-06-15",
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        partner=supplier,
        currency=tenant._cur,
        exchange_rate=Decimal("1"),
        is_return=True,
        original_invoice=orig,
        return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
        subtotal=Decimal("100.00"),
        tax_amount=Decimal("0.00"),
        grand_total=Decimal("100.00"),
    )
    PurchaseInvoiceItem.objects.create(
        invoice=draft_ret,
        product=product,
        return_of_item=goods_item,
        name=goods_item.name,
        quantity=Decimal("1"),
        unit_price=Decimal("100"),
        total_price=Decimal("100"),
    )
    with pytest.raises(ValidationError, match="مرسملة على البضاعة") as exc_post:
        post_purchase_return(draft_ret, user=tenant._owner)
    assert exc_post.value.messages[0] == expected_err
    draft_ret.refresh_from_db()
    goods_item.refresh_from_db()
    assert draft_ret.is_posted is False
    assert not JournalHeader.objects.filter(
        tenant=tenant, reference_type="PURCHASE_RETURN", reference_id=draft_ret.pk,
    ).exists()
    assert goods_item.returned_quantity == Decimal("0.0000")

    # بند المصروف وحده في فاتورةٍ كهذه يبقى مسموحاً
    exp_ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": exp_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    post_purchase_return(exp_ret, user=tenant._owner)
    exp_ret.refresh_from_db()
    assert exp_ret.is_posted is True
    assert _jl_map(exp_ret.journal) == {
        (ap.id, supplier.id): (Decimal("100.00"), Decimal("0.00")),
        (exp_acc.id, None): (Decimal("0.00"), Decimal("100.00")),
    }


# ── 21) I1: تعريف C واحد للحارس والـendpoint لمرتجعات legacy_combined ─────────

def test_21_i1_unbackfilled_legacy_combined_counted_in_guard_and_endpoint_draft_ignored(env):
    from django.core.exceptions import ValidationError

    tenant, supplier, product, _ap, _inv, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-I1", qty="4", price="100")
    orig_item = orig.items.get()

    # مرتجع legacy_combined مرحّل بكمية 3 غير مُسنَد (returned_quantity ما زالت 0)
    legacy_posted = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PRET-I1-POSTED",
        invoice_date="2026-06-14",
        partner=supplier,
        currency=tenant._cur,
        exchange_rate=Decimal("1"),
        is_return=True,
        is_posted=True,
        status="completed",
        original_invoice=orig,
        return_mode=PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED,
        subtotal=Decimal("300.00"),
        tax_amount=Decimal("48.00"),
        grand_total=Decimal("348.00"),
    )
    PurchaseInvoiceItem.objects.create(
        invoice=legacy_posted,
        product=product,
        name=product.name_ar,
        quantity=Decimal("3"),
        unit_price=Decimal("100"),
        total_price=Decimal("300"),
    )

    # مسودّة legacy غير مرحّلة بكمية 1 — لا تُحتسب في C
    legacy_draft = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PRET-I1-DRAFT",
        invoice_date="2026-06-14",
        partner=supplier,
        currency=tenant._cur,
        exchange_rate=Decimal("1"),
        is_return=True,
        is_posted=False,
        status="draft",
        original_invoice=orig,
        return_mode=PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED,
        subtotal=Decimal("100.00"),
        tax_amount=Decimal("16.00"),
        grand_total=Decimal("116.00"),
    )
    PurchaseInvoiceItem.objects.create(
        invoice=legacy_draft,
        product=product,
        name=product.name_ar,
        quantity=Decimal("1"),
        unit_price=Decimal("100"),
        total_price=Decimal("100"),
    )

    # سجلّ إسناد خلفي على فاتورة أخرى في الشركة نفسها لا يؤثّر في هذه الفاتورة
    from logistics.models import PurchaseReturnBackfill
    other_orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-I1-OTH")
    other_legacy = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PRET-I1-OTH",
        invoice_date="2026-06-14",
        partner=supplier,
        currency=tenant._cur,
        exchange_rate=Decimal("1"),
        is_return=True,
        is_posted=True,
        status="completed",
        original_invoice=other_orig,
        return_mode=PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED,
        subtotal=Decimal("100.00"),
        tax_amount=Decimal("16.00"),
        grand_total=Decimal("116.00"),
    )
    other_legacy_item = PurchaseInvoiceItem.objects.create(
        invoice=other_legacy,
        product=product,
        name=product.name_ar,
        quantity=Decimal("1"),
        unit_price=Decimal("100"),
        total_price=Decimal("100"),
    )
    PurchaseReturnBackfill.objects.create(
        tenant=tenant,
        run_id="i1-other-inv",
        unit_key=f"qty:{other_orig.id}:{product.id}",
        invoice_id=other_orig.id,
        item_id=other_orig.items.get().id,
        source_return_item=other_legacy_item,
        field="returned_quantity",
        value_before="0",
        value_after="1",
        status=PurchaseReturnBackfill.STATUS_APPLIED,
    )

    orig_item.refresh_from_db()
    assert orig_item.returned_quantity == Decimal("0.0000")

    client, headers = _api_client(tenant)
    rl_res = client.get(f"/api/logistics/purchase-invoices/{orig.pk}/returnable-lines/", **headers)
    assert rl_res.status_code == 200
    row = rl_res.json()["lines"][0]
    assert Decimal(row["C"]) == Decimal("3")
    assert Decimal(row["returnable"]) == Decimal("1")
    assert Decimal(row["U"]) == Decimal("1")

    with pytest.raises(ValidationError, match="تتجاوز المتاح القابل للإرجاع \\(1 من أصل 4\\)"):
        create_purchase_return(
            tenant,
            original_invoice=orig,
            partner=supplier,
            return_date="2026-06-15",
            lines=[{"return_of_item": orig_item.id, "quantity": 2}],
            user=tenant._owner,
        )

    ok_ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    post_purchase_return(ok_ret, user=tenant._owner)
    assert ok_ret.is_posted is True


# ── 22) I4: سعر صرف ≠ 1 مرفوض عند الإنشاء والترحيل ──────────────────────────

def test_22_i4_foreign_exchange_rate_not_one_refused_at_create_and_post(env):
    from django.core.exceptions import ValidationError
    from tenants.models import Currency

    tenant, supplier, product, _ap, _inv, _cash = env
    usd, _ = Currency.objects.get_or_create(Code="USD", defaults={"Name": "دولار", "Symbol": "$"})
    orig = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PINV-M3B-FX",
        invoice_date="2026-06-01",
        partner=supplier,
        currency=usd,
        exchange_rate=Decimal("3.5"),
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        subtotal=Decimal("200.00"),
        tax_amount=Decimal("0.00"),
        grand_total=Decimal("200.00"),
    )
    orig_item = PurchaseInvoiceItem.objects.create(
        invoice=orig,
        product=product,
        name=product.name_ar,
        quantity=Decimal("2"),
        unit_price=Decimal("100"),
        total_price=Decimal("200"),
    )
    client, headers = _api_client(tenant)
    post_orig = client.post(
        f"/api/logistics/purchase-invoices/{orig.pk}/post-to-accounting/",
        {"receive_on_post": False},
        format="json",
        **headers,
    )
    assert post_orig.status_code == 201, post_orig.content

    expected_msg = "مرتجع الفاتورة لفاتورةٍ بعملة أجنبية غير مدعوم بعد."
    with pytest.raises(ValidationError, match="بعملة أجنبية غير مدعوم بعد") as exc_fx:
        create_purchase_return(
            tenant,
            original_invoice=orig,
            partner=supplier,
            return_date="2026-06-15",
            lines=[{"return_of_item": orig_item.id, "quantity": 1}],
            user=tenant._owner,
        )
    assert exc_fx.value.messages[0] == expected_msg

    # وكذلك ترحيل مسودّة سابقة لفاتورة بعملة أجنبية يُرفض بالرسالة نفسها
    draft_fx = PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PRET-FX-DRF",
        invoice_date="2026-06-15",
        invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
        partner=supplier,
        currency=usd,
        exchange_rate=Decimal("3.5"),
        is_return=True,
        original_invoice=orig,
        return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
        subtotal=Decimal("100.00"),
        tax_amount=Decimal("0.00"),
        grand_total=Decimal("100.00"),
    )
    PurchaseInvoiceItem.objects.create(
        invoice=draft_fx,
        product=product,
        return_of_item=orig_item,
        name=orig_item.name,
        quantity=Decimal("1"),
        unit_price=Decimal("100"),
        total_price=Decimal("100"),
    )
    with pytest.raises(ValidationError, match="بعملة أجنبية غير مدعوم بعد") as exc_fx_post:
        post_purchase_return(draft_fx, user=tenant._owner)
    assert exc_fx_post.value.messages[0] == expected_msg


# ── 23) F1: الترقيم يرفع TenantBook لأعلى لاحقة PRET-<n> موجودة ──────────────

def test_23_f1_numbering_seeds_tenant_book_from_existing_max_pret(env):
    from tenants.models import TenantBook

    tenant, supplier, product, _ap, _inv, _cash = env
    TenantBook.objects.filter(tenant=tenant, document_type="purchase_return").delete()

    PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PRET-0007",
        invoice_date="2026-06-02",
        partner=supplier,
        currency=tenant._cur,
        is_return=True,
    )
    PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PRET-LEG-99",
        invoice_date="2026-06-02",
        partner=supplier,
        currency=tenant._cur,
        is_return=True,
    )

    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-F1")
    orig_item = orig.items.get()
    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    assert ret.invoice_number == "PRET-0008"
    book = TenantBook.objects.get(tenant=tenant, document_type="purchase_return", book_number=0)
    assert book.last_used_number == 8


# ── 24) F4: مدخلات NaN/Infinity ترد 400 لا 500 ──────────────────────────────

@pytest.mark.parametrize("bad_qty", ["NaN", "Infinity", "-Infinity"])
def test_24_f4_nan_and_infinity_quantities_return_400_not_500(env, bad_qty):
    tenant, supplier, product, _ap, _inv, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number=f"PINV-M3B-F4-{bad_qty}")
    orig_item = orig.items.get()

    client, headers = _api_client(tenant)
    res = client.post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "original_invoice": orig.pk,
            "supplier": supplier.id,
            "return_date": "2026-06-15",
            "lines": [{"return_of_item": orig_item.id, "quantity": bad_qty}],
        },
        format="json",
        **headers,
    )
    assert res.status_code == 400
    assert res.json()["error"] == "كمية غير صالحة في أحد البنود."


# ── 25) ملاحظة 2: تعارض أساس العكس عند إلغاء الترحيل يرفع ValidationError ────

def test_25_unpost_basis_conflict_raises_validation_error_instead_of_silent_clip(env):
    from django.core.exceptions import ValidationError
    from logistics.services import unpost_purchase_return

    tenant, supplier, product, _ap, _inv, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-CONF")
    orig_item = orig.items.get()

    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    PurchaseInvoiceItem.objects.filter(pk=orig_item.pk).update(returned_net_base=Decimal("0.00"))

    with pytest.raises(ValidationError, match="تعارض في أساس العكس للبند") as exc_conf:
        unpost_purchase_return(ret, user=tenant._owner)
    assert exc_conf.value.messages[0] == (
        f"تعارض في أساس العكس للبند «{orig_item.name}»؛ لا يمكن إلغاء الترحيل."
    )
    ret.refresh_from_db()
    assert ret.is_posted is True


# ── 26) ملاحظة 7: إلغاء ترحيل مرتجع أوسط من ثلاثة يعيد الأساس والكمية بدقّة ───

def test_26_unpost_middle_return_of_three_restores_exact_returned_basis_and_qty(env):
    from logistics.services import unpost_purchase_return

    tenant, supplier, product, _ap, _inv, _cash = env
    orig = _post_std_local_invoice(
        tenant, supplier, product, number="PINV-M3B-MID", qty="3", price="33.33", vat="16",
    )
    orig_item = orig.items.get()

    rets = []
    for idx in range(3):
        r = create_purchase_return(
            tenant,
            original_invoice=orig,
            partner=supplier,
            return_date=f"2026-06-1{5 + idx}",
            lines=[{"return_of_item": orig_item.id, "quantity": 1}],
            user=tenant._owner,
        )
        post_purchase_return(r, user=tenant._owner)
        rets.append(r)

    unpost_purchase_return(rets[1], user=tenant._owner)
    orig_item.refresh_from_db()
    assert orig_item.returned_quantity == Decimal("2.0000")
    assert orig_item.returned_net_base == Decimal("66.66")
    assert orig_item.returned_tax_base == Decimal("10.66")
    assert orig_item.returned_clearing_base == Decimal("66.66")


# ── 27) F1 (مال): مورد المرتجع يجب أن يطابق مورد الفاتورة الأصلية ──────────────

def _second_supplier(tenant, ap):
    from partners.models import Partner

    return Partner.objects.create(
        tenant=tenant, name="مورد-آخر-M3B", partner_type="Supplier", linked_account=ap,
    )


def test_27_f1_return_supplier_must_match_original_invoice_supplier_on_create(env):
    from django.core.exceptions import ValidationError

    tenant, supplier, product, ap, _inv, _cash = env
    other = _second_supplier(tenant, ap)
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-F1S")
    orig_item = orig.items.get()
    expected = f"مورد مرتجع الفاتورة يجب أن يطابق مورد الفاتورة الأصلية {orig.invoice_number}."
    before = PurchaseInvoice.objects.filter(tenant=tenant, is_return=True).count()

    with pytest.raises(ValidationError) as exc:
        create_purchase_return(
            tenant,
            original_invoice=orig,
            partner=other,
            return_date="2026-06-15",
            lines=[{"return_of_item": orig_item.id, "quantity": 2}],
            user=tenant._owner,
        )
    assert exc.value.messages[0] == expected

    client, headers = _api_client(tenant)
    res = client.post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "original_invoice": orig.pk,
            "supplier": other.id,
            "return_date": "2026-06-15",
            "lines": [{"return_of_item": orig_item.id, "quantity": 2}],
        },
        format="json",
        **headers,
    )
    assert res.status_code == 400
    assert res.json()["error"] == expected
    assert PurchaseInvoice.objects.filter(tenant=tenant, is_return=True).count() == before


def test_28_f1_post_refuses_draft_whose_supplier_changed_after_create(env):
    from django.core.exceptions import ValidationError

    tenant, supplier, product, ap, _inv, _cash = env
    other = _second_supplier(tenant, ap)
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-F1P")
    orig_item = orig.items.get()
    draft = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 2}],
        user=tenant._owner,
    )
    PurchaseInvoice.objects.filter(pk=draft.pk).update(partner=other)
    draft.refresh_from_db()

    with pytest.raises(ValidationError) as exc:
        post_purchase_return(draft, user=tenant._owner)
    assert exc.value.messages[0] == (
        f"مورد مرتجع الفاتورة يجب أن يطابق مورد الفاتورة الأصلية {orig.invoice_number}."
    )
    draft.refresh_from_db()
    orig_item.refresh_from_db()
    assert draft.is_posted is False
    assert not JournalHeader.objects.filter(
        tenant=tenant, reference_type="PURCHASE_RETURN", reference_id=draft.pk,
    ).exists()
    assert orig_item.returned_quantity == Decimal("0.0000")
    assert orig_item.returned_net_base == Decimal("0.00")
    assert orig_item.returned_tax_base == Decimal("0.00")
    assert orig_item.returned_clearing_base == Decimal("0.00")


# ── 29) F2: رسالة أوضح لأصلٍ هو مرتجع أو غير مرحّل ───────────────────────────

def test_29_f2_original_that_is_a_return_refused_with_clear_message(env):
    from django.core.exceptions import ValidationError

    tenant, supplier, product, _ap, _inv, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-F2R")
    orig_item = orig.items.get()
    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    ret_item = ret.items.get()

    with pytest.raises(ValidationError) as exc:
        create_purchase_return(
            tenant,
            original_invoice=ret,
            partner=supplier,
            return_date="2026-06-16",
            lines=[{"return_of_item": ret_item.id, "quantity": 1}],
            user=tenant._owner,
        )
    assert exc.value.messages[0] == "لا يمكن إنشاء مرتجع فاتورة لمستند مرتجع."


def test_30_f2_unposted_original_refused_with_clear_message_on_create_and_post(env):
    from django.core.exceptions import ValidationError

    tenant, supplier, product, _ap, _inv, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-F2U")
    orig_item = orig.items.get()
    draft = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    PurchaseInvoice.objects.filter(pk=orig.pk).update(is_posted=False)
    orig.refresh_from_db()
    expected = (
        f"الفاتورة الأصلية {orig.invoice_number} غير مرحّلة: "
        "رحّلها أولاً ثم أنشئ مرتجع الفاتورة."
    )

    with pytest.raises(ValidationError) as exc_create:
        create_purchase_return(
            tenant,
            original_invoice=orig,
            partner=supplier,
            return_date="2026-06-16",
            lines=[{"return_of_item": orig_item.id, "quantity": 1}],
            user=tenant._owner,
        )
    assert exc_create.value.messages[0] == expected

    with pytest.raises(ValidationError) as exc_post:
        post_purchase_return(draft, user=tenant._owner)
    assert exc_post.value.messages[0] == expected


# ── 31) F3: مانع المرتجعات يظهر مع مانع الدفعات في رسالة واحدة ─────────────────

def test_31_f3_unpost_original_with_payment_and_posted_return_message_carries_both(env):
    tenant, supplier, product, _ap, _inv, cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-F3")
    pay_purchase_invoice(
        orig, cash=Decimal("100.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    orig_item = orig.items.get()
    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)

    client, headers = _api_client(tenant)
    res = client.post(
        f"/api/logistics/purchase-invoices/{orig.pk}/unpost/", {}, format="json", **headers,
    )
    assert res.status_code == 400
    err = res.json()["error"]
    assert "توجد سندات صرف مرحّلة عليها" in err
    assert f"ألغِ ترحيل مرتجع الفاتورة {ret.invoice_number} أولاً." in err
    orig.refresh_from_db()
    assert orig.is_posted is True


# ── 32) F4: unpost مرتجع الفاتورة — استثناء غير متوقع 500 بلا تسريب نصه ────────

def test_32_f4_unpost_invoice_return_unexpected_error_is_500_without_leak(env, monkeypatch):
    import logistics.services as lsvc

    tenant, supplier, product, _ap, _inv, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-F4U")
    orig_item = orig.items.get()
    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)

    def boom(*_a, **_k):
        raise RuntimeError("SECRET-INTERNAL-DETAIL-123")

    monkeypatch.setattr(lsvc, "unpost_purchase_return", boom)
    client, headers = _api_client(tenant)
    res = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/unpost/", {}, format="json", **headers,
    )
    assert res.status_code == 500
    assert "SECRET-INTERNAL-DETAIL-123" not in res.content.decode()


def test_33_f4_unpost_invoice_return_validation_error_stays_400_with_message(env, monkeypatch):
    from django.core.exceptions import ValidationError
    import logistics.services as lsvc

    tenant, supplier, product, _ap, _inv, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-F4V")
    orig_item = orig.items.get()
    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)

    def refuse(*_a, **_k):
        raise ValidationError("رفض M3B تجريبي")

    monkeypatch.setattr(lsvc, "unpost_purchase_return", refuse)
    client, headers = _api_client(tenant)
    res = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/unpost/", {}, format="json", **headers,
    )
    assert res.status_code == 400
    assert res.json()["error"] == "رفض M3B تجريبي"


# ── 34) F5: البذر من أعلى PRET مرّةً واحدة عند إنشاء الدفتر فقط ────────────────

def test_34_f5_numbering_seeds_only_when_book_is_first_created(env):
    from tenants.models import TenantBook

    tenant, supplier, product, _ap, _inv, _cash = env
    TenantBook.objects.filter(tenant=tenant, document_type="purchase_return").delete()
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-F5")
    orig_item = orig.items.get()

    first = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    assert first.invoice_number == "PRET-0001"

    # رقمٌ أعلى مُدخَل بالـORM بعد إنشاء الدفتر لا يُرفع إليه التسلسل (لا مسح في كل استدعاء)
    PurchaseInvoice.objects.create(
        tenant=tenant,
        invoice_number="PRET-0099",
        invoice_date="2026-06-02",
        partner=supplier,
        currency=tenant._cur,
        is_return=True,
    )
    second = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-16",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    assert second.invoice_number == "PRET-0002"


# ── 35) N3: بند مرتجع لا يطابق بنداً في الأصل يرفض الإلغاء ذرّياً بدل تخطّيه بصمت ──

def test_35_n3_unpost_refuses_return_line_not_in_original_atomically(env):
    from django.core.exceptions import ValidationError
    from logistics.services import unpost_purchase_return

    tenant, supplier, product, _ap, _inv, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-N3")
    orig_item = orig.items.get()
    other = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-N3-OTHER")
    foreign_item = other.items.get()

    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    journal_id = ret.journal_id
    assert journal_id is not None
    orig_item.refresh_from_db()
    before = (
        orig_item.returned_quantity,
        orig_item.returned_net_base,
        orig_item.returned_tax_base,
        orig_item.returned_clearing_base,
    )
    assert before[0] == Decimal("1.0000")

    PurchaseInvoiceItem.objects.filter(invoice=ret).update(return_of_item=foreign_item)

    with pytest.raises(ValidationError, match="لا يطابق بنداً في الفاتورة الأصلية"):
        unpost_purchase_return(ret, user=tenant._owner)

    ret.refresh_from_db()
    orig_item.refresh_from_db()
    assert ret.is_posted is True
    assert ret.journal_id == journal_id
    assert JournalHeader.objects.filter(pk=journal_id).exists()
    assert (
        orig_item.returned_quantity,
        orig_item.returned_net_base,
        orig_item.returned_tax_base,
        orig_item.returned_clearing_base,
    ) == before


# ── 36) Spec N1: عكسٌ سالب في net/tax/clearing يرفض الترحيل بلا قيد وبلا تقديم returned_* ──

@pytest.mark.parametrize("negative_key", ["net_rev", "tax_rev", "clr_rev"])
def test_36_spec_n1_negative_reversal_refuses_post_without_journal(env, monkeypatch, negative_key):
    from django.core.exceptions import ValidationError
    from logistics.services import purchase_return_posting

    tenant, supplier, product, _ap, _inv, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3B-NEG")
    orig_item = orig.items.get()
    ret = create_purchase_return(
        tenant,
        original_invoice=orig,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{"return_of_item": orig_item.id, "quantity": 1}],
        user=tenant._owner,
    )
    orig_item.refresh_from_db()
    before = (
        orig_item.returned_quantity,
        orig_item.returned_net_base,
        orig_item.returned_tax_base,
        orig_item.returned_clearing_base,
    )

    real = purchase_return_posting._compute_cumulative_item_reversal

    def negative_reversal(*args, **kwargs):
        rev = dict(real(*args, **kwargs))
        rev[negative_key] = Decimal("-0.01")
        return rev

    monkeypatch.setattr(purchase_return_posting, "_compute_cumulative_item_reversal", negative_reversal)

    with pytest.raises(ValidationError, match="عكسٌ سالب"):
        post_purchase_return(ret, user=tenant._owner)

    ret.refresh_from_db()
    orig_item.refresh_from_db()
    assert ret.is_posted is False
    assert ret.journal_id is None
    assert not JournalHeader.objects.filter(
        tenant=tenant, reference_type="PURCHASE_RETURN", reference_id=ret.pk,
    ).exists()
    assert (
        orig_item.returned_quantity,
        orig_item.returned_net_base,
        orig_item.returned_tax_base,
        orig_item.returned_clearing_base,
    ) == before
