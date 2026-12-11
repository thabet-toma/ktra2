"""PRET-M6d — عقد `return_of_item` في بند فاتورة الشراء (قراءة فقط).

الواجهة تحسب Y (الجزء المستلم الذي يلزمه إخراجٌ عند الترحيل) من ربط سطر
المرتجع ببنده الأصلي. كان الحقل موجوداً في النموذج ويكتبه
`create_purchase_return` وحده، لكن `PurchaseInvoiceItemSerializer` لم يعرضه،
فـY = 0 دائماً في الإنتاج. هنا يُثبَت العقد: يظهر في التفاصيل بقيمة البند
الأصلي، و`None` لفاتورة عادية، ولا يُكتب عبر PATCH.
"""
from decimal import Decimal

import pytest

from logistics.models import PurchaseInvoiceItem
from logistics.tests.test_goods_returns import (
    _create_and_post_invoice,
    _receive,
    _setup_company,
)
from logistics.tests.test_purchase_return_split_m6a import (
    _purchase_return_via_api,
)

pytestmark = pytest.mark.django_db


def _detail_items(env, invoice_id):
    res = env["client"].get(
        f"/api/logistics/purchase-invoices/{invoice_id}/", **env["headers"],
    )
    assert res.status_code == 200, res.content
    return res.json()["items"]


# ── أ) مرتجع فاتورة: كل بندٍ يحمل بنده الأصلي ────────────────────────────────

def test_01_return_item_exposes_original_item_link():
    env = _setup_company("m6d-a", "شركة M6d أ")
    inv, item = _create_and_post_invoice(
        env, qty="4", price="100", vat="16", number="INV-M6D-A",
    )
    _receive(env, inv, item, "2")

    created = _purchase_return_via_api(env, inv, item)
    rows = _detail_items(env, created["id"])

    assert len(rows) == 1
    row = rows[0]
    assert "return_of_item" in row, "المفتاح return_of_item غائب من البند"
    assert row["return_of_item"] == item.id


# ── ب) فاتورة شراء عادية: المفتاح موجود وقيمته None ─────────────────────────

def test_02_regular_invoice_item_link_is_null():
    env = _setup_company("m6d-b", "شركة M6d ب")
    inv, _item = _create_and_post_invoice(
        env, qty="2", price="50", vat="0", number="INV-M6D-B",
    )

    rows = _detail_items(env, inv.id)
    assert len(rows) == 1
    assert "return_of_item" in rows[0], "المفتاح return_of_item غائب من البند"
    assert rows[0]["return_of_item"] is None


# ── ج) حارس القراءة فقط: PATCH لا يغيّر الرابط ───────────────────────────────

def test_03_patch_cannot_change_return_item_link():
    env = _setup_company("m6d-c", "شركة M6d ج")
    inv, item = _create_and_post_invoice(
        env, qty="4", price="100", vat="16", number="INV-M6D-C",
    )
    _receive(env, inv, item, "2")
    created = _purchase_return_via_api(env, inv, item)
    ret = created["id"]
    ret_item = PurchaseInvoiceItem.objects.get(invoice_id=ret)

    # بندٌ أصلي آخر حقيقي — لو مرّ الحقل للكتابة لانتقل الربط إليه.
    other = PurchaseInvoiceItem.objects.create(
        invoice=inv, product=env["product"], name="بند ثانٍ",
        quantity=Decimal("1"), unit_price=Decimal("10"),
        total_price=Decimal("10"), is_taxable=False, vat_percent=Decimal("0"),
    )

    res = env["client"].patch(
        f"/api/logistics/purchase-invoices/{ret}/",
        {"items": [{"id": ret_item.id, "return_of_item": other.id}]},
        format="json", **env["headers"],
    )
    assert res.status_code == 200, res.content

    ret_item.refresh_from_db()
    assert ret_item.return_of_item_id == item.id
