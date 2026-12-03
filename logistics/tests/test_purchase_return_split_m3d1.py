"""اختبارات PRET-M3d1-VARIANCE-CLEANUP: حساب فروقات إعادة التقييم وبقايا M3c."""
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from accounting.models import Account, JournalHeader, JournalLine
from inventory.models import Product, Warehouse
from inventory.services import record_stock_movement
from logistics.domain import landed_revaluation
from logistics.models import PurchaseInvoice
from logistics.services import create_purchase_return, get_or_create_purchase_settings
from logistics.tests.test_accrual_adjust import D, _AccrualAdjustBase
from logistics.tests.test_goods_returns import _receive
from logistics.tests.test_purchase_return_split_m1 import env  # noqa: F401
from logistics.tests.test_purchase_return_split_m3b import (
    _api_client,
    _grn_env,
    _post_std_local_invoice,
)
from sales.models import SalesSettings


class LandedRevaluationVarianceTest(_AccrualAdjustBase):
    """اختبارات 1–4: حلّ حساب الفروقات في `landed_revaluation`."""

    def test_01_fixed_snapshot_without_settings_auto_creates_5105(self):
        self.assertIsNone(get_or_create_purchase_settings(self.tenant).price_variance_account_id)
        self.assertFalse(
            SalesSettings.objects.filter(
                tenant=self.tenant, cost_variance_account__isnull=False,
            ).exists()
        )
        self.assertFalse(Account.objects.filter(tenant=self.tenant, code="5105").exists())

        inv = self._invoice()
        Product.objects.filter(pk=self.product.pk).update(standard_cost=D("500"))
        SalesSettings.objects.update_or_create(
            tenant=self.tenant,
            defaults={"cogs_cost_method": "standard", "cost_variance_account": None},
        )
        self._sell("4")

        res = self._adjust_clearance(900)
        self.assertEqual(res.status_code, 200, res.content)
        [reval] = res.data["revaluations"]
        self.assertEqual(reval["variance"], "120.00")
        self.assertEqual(reval["cogs"], "0.00")

        var_acc = Account.objects.get(tenant=self.tenant, code="5105")
        self.assertEqual(var_acc.name, "فروقات أسعار الشراء")
        self.assertEqual(var_acc.account_type, "Expense")

        journal = JournalHeader.objects.get(pk=reval["journal_id"])
        self.assertEqual(
            (journal.reference_type, journal.reference_id),
            ("PURCHASE_INVOICE_LANDED_ADJ", inv.pk),
        )
        var_line = JournalLine.objects.get(journal=journal, account=var_acc)
        self.assertEqual((var_line.debit, var_line.credit), (D("120.00"), D("0.00")))
        lines = list(JournalLine.objects.filter(journal=journal))
        self.assertEqual(
            sum(l.debit for l in lines),
            sum(l.credit for l in lines),
        )

    def test_02_purchase_settings_variance_account_wins_over_sales_settings(self):
        p_var = Account.objects.create(
            tenant=self.tenant, code="5911", name="فروقات أسعار الشراء مخصصة",
            account_type="Expense", is_active=True,
        )
        c_var = Account.objects.create(
            tenant=self.tenant, code="5921", name="فروقات تكلفة المبيعات مخصصة",
            account_type="Expense", is_active=True,
        )
        ps = get_or_create_purchase_settings(self.tenant)
        ps.price_variance_account = p_var
        ps.save(update_fields=["price_variance_account"])

        inv = self._invoice()
        Product.objects.filter(pk=self.product.pk).update(standard_cost=D("500"))
        SalesSettings.objects.update_or_create(
            tenant=self.tenant,
            defaults={"cogs_cost_method": "standard", "cost_variance_account": c_var},
        )
        self._sell("4")

        res = self._adjust_clearance(900)
        self.assertEqual(res.status_code, 200, res.content)
        [reval] = res.data["revaluations"]
        journal = JournalHeader.objects.get(pk=reval["journal_id"])
        self.assertEqual(
            (journal.reference_type, journal.reference_id),
            ("PURCHASE_INVOICE_LANDED_ADJ", inv.pk),
        )
        self.assertEqual(
            JournalLine.objects.get(journal=journal, account=p_var).debit,
            D("120.00"),
        )
        self.assertFalse(JournalLine.objects.filter(journal=journal, account=c_var).exists())
        self.assertFalse(Account.objects.filter(tenant=self.tenant, code="5105").exists())

    def test_03_plan_without_apply_does_not_create_5105_and_does_not_raise(self):
        self.assertFalse(Account.objects.filter(tenant=self.tenant, code="5105").exists())
        self._invoice()
        Product.objects.filter(pk=self.product.pk).update(standard_cost=D("500"))
        SalesSettings.objects.update_or_create(
            tenant=self.tenant,
            defaults={"cogs_cost_method": "standard", "cost_variance_account": None},
        )
        self._sell("4")

        preview_res = self._adjust_clearance(900, preview=True)
        self.assertEqual(preview_res.status_code, 200, preview_res.content)
        self.assertEqual(preview_res.data["revaluations"][0]["variance"], "120.00")
        self.assertFalse(Account.objects.filter(tenant=self.tenant, code="5105").exists())

        snapshots = landed_revaluation.capture(self.tenant.TenantID, self.shipment.pk)
        line = self.clearance.lines.get(line_type="broker_commission")
        line.debit = D("900")
        line.save(update_fields=["debit"])
        plans = landed_revaluation.plan(snapshots)
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0].summary()["variance"], "120.00")
        self.assertFalse(Account.objects.filter(tenant=self.tenant, code="5105").exists())

    def test_04_revaluation_without_fixed_sold_does_not_create_5105(self):
        self.assertFalse(Account.objects.filter(tenant=self.tenant, code="5105").exists())
        self._invoice()
        self._sell("4")  # FIFO (ليست لقطة ثابتة)

        res = self._adjust_clearance(900)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.data["revaluations"][0]["variance"], "0.00")
        self.assertFalse(Account.objects.filter(tenant=self.tenant, code="5105").exists())


@pytest.mark.django_db
def test_v1_free_return_with_inactive_warehouse_rejected_on_create(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    wh_inact = Warehouse.objects.create(
        tenant=tenant, name="مستودع معطّل", code="WH-INACT-V1", is_active=False,
    )
    before = PurchaseInvoice.objects.filter(tenant=tenant, is_return=True).count()

    with pytest.raises(ValidationError) as exc:
        create_purchase_return(
            tenant,
            original_invoice=None,
            partner=supplier,
            return_date="2026-06-15",
            lines=[{
                "product": product.id,
                "quantity": 1,
                "unit_price": 50,
                "warehouse": wh_inact.id,
            }],
            user=tenant._owner,
        )

    assert "غير موجود أو غير نشط" in str(exc.value)
    assert str(wh_inact.id) in str(exc.value)
    assert PurchaseInvoice.objects.filter(tenant=tenant, is_return=True).count() == before


@pytest.mark.django_db
def test_v2_invalid_ship_goods_on_post_returns_400(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    orig = _post_std_local_invoice(tenant, supplier, product, number="PINV-M3D1-V2")
    orig_item = orig.items.get()
    _receive(_grn_env(tenant, supplier, product), orig, orig_item, "2", date="2026-06-05")

    client, headers = _api_client(tenant)
    ps = get_or_create_purchase_settings(tenant)
    ps.return_goods_on_post = "ask"
    ps.save(update_fields=["return_goods_on_post"])

    before = PurchaseInvoice.objects.filter(tenant=tenant, is_return=True).count()
    for bad_val in ("maybe", 5):
        res = client.post(
            "/api/logistics/purchase-invoices/returns/",
            {
                "original_invoice": orig.pk,
                "supplier": supplier.id,
                "return_date": "2026-06-15",
                "ship_goods_on_post": bad_val,
                "lines": [{"return_of_item": orig_item.id, "quantity": 1}],
            },
            format="json",
            **headers,
        )
        assert res.status_code == 400, res.content
        assert res.json()["error"] == "ship_goods_on_post يجب أن تكون قيمة منطقية صالحة (true أو false)."
        assert PurchaseInvoice.objects.filter(tenant=tenant, is_return=True).count() == before

    # null وغياب الحقل = لا طلب (يسقط إلى الافتراضي True)؛ و"off"/"yes" مقبولتان كـ receive_on_post
    r_null = client.post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "original_invoice": orig.pk,
            "supplier": supplier.id,
            "return_date": "2026-06-15",
            "ship_goods_on_post": None,
            "lines": [{"return_of_item": orig_item.id, "quantity": 1}],
        },
        format="json",
        **headers,
    )
    assert r_null.status_code == 201, r_null.content
    assert PurchaseInvoice.objects.get(pk=r_null.json()["id"]).ship_goods_on_post is True

    r_off = client.post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "original_invoice": orig.pk,
            "supplier": supplier.id,
            "return_date": "2026-06-15",
            "ship_goods_on_post": "off",
            "lines": [{"return_of_item": orig_item.id, "quantity": 1}],
        },
        format="json",
        **headers,
    )
    assert r_off.status_code == 201, r_off.content
    assert PurchaseInvoice.objects.get(pk=r_off.json()["id"]).ship_goods_on_post is False


@pytest.mark.django_db
def test_v3_non_numeric_supplier_or_original_invoice_returns_400(env):
    tenant, supplier, product, _ap, _inv_acc, _cash = env
    client, headers = _api_client(tenant)

    r_sup = client.post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "supplier": "abc",
            "return_date": "2026-06-15",
            "lines": [{"product": product.id, "quantity": 1, "unit_price": 50}],
        },
        format="json",
        **headers,
    )
    assert r_sup.status_code == 400, r_sup.content
    assert r_sup.json()["error"] == "معرّف المورد غير صالح."

    r_orig = client.post(
        "/api/logistics/purchase-invoices/returns/",
        {
            "supplier": supplier.id,
            "original_invoice": "abc",
            "return_date": "2026-06-15",
            "lines": [{"product": product.id, "quantity": 1, "unit_price": 50}],
        },
        format="json",
        **headers,
    )
    assert r_orig.status_code == 400, r_orig.content
    assert r_orig.json()["error"] == "معرّف الفاتورة الأصلية غير صالح."


@pytest.mark.django_db
def test_v4_free_return_rounding_33_335_x_3_vat_16_matches_posting_exactly(env):
    tenant, supplier, product, ap, _inv_acc, _cash = env
    Product.objects.filter(pk=product.pk).update(quantity_on_hand=Decimal("0"), avg_cost=Decimal("0"))
    product.refresh_from_db()
    wh = Warehouse.objects.get(tenant=tenant, is_default=True)
    record_stock_movement(
        product=product, movement_type="IN", quantity=Decimal("5"),
        unit_cost=Decimal("30"), movement_date="2026-06-01",
        tenant=tenant, warehouse=wh,
    )

    ret = create_purchase_return(
        tenant,
        original_invoice=None,
        partner=supplier,
        return_date="2026-06-15",
        lines=[{
            "product": product.id,
            "quantity": 3,
            "unit_price": Decimal("33.335"),
            "vat_percent": 16,
        }],
        user=tenant._owner,
    )
    item = ret.items.get()
    assert item.total_price == Decimal("100.01")
    assert ret.subtotal == Decimal("100.01")
    assert ret.tax_amount == Decimal("16.00")
    assert ret.grand_total == Decimal("116.01")

    from logistics.services import post_purchase_return
    post_purchase_return(ret, user=tenant._owner)
    ret.refresh_from_db()
    ap_line = JournalLine.objects.get(journal=ret.journal, account=ap)
    assert ap_line.base_debit == ret.grand_total == Decimal("116.01")
