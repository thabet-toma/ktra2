"""PRET-UNPOST-BLOCKER-LINKS — روابط المستندات المانعة لإلغاء ترحيل مستندات الشراء."""
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework.test import APIClient

from accounting.models import FiscalPeriod
from inventory.models import Warehouse
from logistics.domain.goods_returns import create_goods_return, post_goods_return
from logistics.models import (
    GoodsReturn,
    PurchaseInvoice,
    PurchaseInvoicePayment,
    PurchaseReturnAllocation,
)
from logistics.services import (
    UnpostBlockedError,
    _add_blocker_link,
    guard_purchase_invoice_payments_before_unpost,
    pay_purchase_invoice,
)
from logistics.tests.test_goods_returns import (
    _create_and_post_invoice,
    _receive,
)
from logistics.tests.test_purchase_return_split_m1 import (
    _post_local_invoice_via_api,
    env,  # noqa: F401 — fixture reused from M1
)
from logistics.tests.test_purchase_return_split_m4a import _setup_std_invoice_and_return
from sales.models import (
    CustomerPayment,
    PartyRefundAllocation,
    SupplierPayment,
    SupplierPaymentAllocation,
)

pytestmark = pytest.mark.django_db

D = Decimal


def _api_client(tenant):
    client = APIClient()
    client.force_authenticate(user=tenant._owner)
    return client, {"HTTP_X_TENANT_ID": str(tenant.TenantID)}


def _simple_invoice(tenant, supplier, product, number):
    """فاتورة محلية منشورة: 4 × 100 + 16% = 464."""
    return _post_local_invoice_via_api(
        tenant,
        supplier,
        number=number,
        items_data=[
            {
                "product": product,
                "name": product.name_ar,
                "quantity": D("4"),
                "unit_price": D("100"),
                "total_price": D("400"),
                "is_taxable": True,
                "vat_percent": D("16"),
            }
        ],
        tax_amount=D("64.00"),
        receive_on_post=False,
    )


def _expected_supplier_payment_error(invoice_number, payment):
    return (
        f"تعذّر إلغاء ترحيل فاتورة الشراء {invoice_number}: "
        f"توجد سندات صرف مرحّلة عليها (سند #{payment.id} (464.00)). "
        "ألغِ ترحيل هذه السندات (أو احذفها) أولاً ثم أعد المحاولة."
    )


def test_01_posted_supplier_payment_returns_blocker_link(env):
    tenant, supplier, product, _ap, _inv, cash = env
    inv = _simple_invoice(tenant, supplier, product, "PINV-UBL-1")
    payment = pay_purchase_invoice(
        inv, cash=D("464.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )

    client, headers = _api_client(tenant)
    res = client.post(
        f"/api/logistics/purchase-invoices/{inv.pk}/unpost/",
        {}, format="json", **headers,
    )
    assert res.status_code == 400, res.content
    assert res.data["error"] == _expected_supplier_payment_error(inv.invoice_number, payment)
    assert res.data["blockers"] == [{
        "type": "SUPPLIER_PAYMENT",
        "id": payment.id,
        "label": f"سند #{payment.id}",
    }]


def test_02_posted_invoice_return_returns_blocker_link(env):
    tenant, supplier, product, *_ = env
    orig, _item, ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-UBL-2", post_return=True,
    )

    client, headers = _api_client(tenant)
    res = client.post(
        f"/api/logistics/purchase-invoices/{orig.pk}/unpost/",
        {}, format="json", **headers,
    )
    assert res.status_code == 400, res.content
    assert res.data["error"] == (
        f"تعذّر إلغاء ترحيل فاتورة الشراء {orig.invoice_number}: "
        f"ألغِ ترحيل مرتجع الفاتورة {ret.invoice_number} أولاً."
    )
    assert res.data["blockers"] == [{
        "type": "PURCHASE_INVOICE",
        "id": ret.id,
        "label": ret.invoice_number,
    }]


def test_03_other_return_allocation_returns_blocker_link(env):
    tenant, supplier, product, *_ = env
    _orig, _item, ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-UBL-3A", post_return=True,
    )
    target = _simple_invoice(tenant, supplier, product, "PINV-UBL-3B")
    PurchaseReturnAllocation.objects.create(
        tenant=tenant, purchase_return=ret, invoice=target,
        amount=D("30.00"), amount_base=D("30.00"),
    )

    client, headers = _api_client(tenant)
    res = client.post(
        f"/api/logistics/purchase-invoices/{target.pk}/unpost/",
        {}, format="json", **headers,
    )
    assert res.status_code == 400, res.content
    assert res.data["error"] == (
        f"تعذّر إلغاء ترحيل فاتورة الشراء {target.invoice_number}: "
        f"احذف تخصيص المرتجع {ret.invoice_number} على هذه الفاتورة أولاً."
    )
    assert res.data["blockers"] == [{
        "type": "PURCHASE_INVOICE",
        "id": ret.id,
        "label": ret.invoice_number,
    }]


def test_04_active_goods_return_returns_blocker_link(env):
    tenant, supplier, product, *_ = env
    client, headers = _api_client(tenant)
    env_dict = {
        "tenant": tenant,
        "supplier": supplier,
        "product": product,
        "ils": tenant._cur,
        "wh": Warehouse.objects.get(tenant=tenant, is_default=True),
        "user": tenant._owner,
        "client": client,
        "headers": headers,
    }
    inv, item = _create_and_post_invoice(
        env_dict, qty="4", price="100", vat="16", number="PINV-UBL-4",
    )
    receipt = _receive(env_dict, inv, item, 2)
    receipt_line = receipt.lines.get()
    grr = create_goods_return(
        tenant, invoice=inv, receipt=receipt, return_date="2026-06-12",
        lines=[{"receipt_line": receipt_line, "quantity": D("1")}],
        user=tenant._owner,
    )
    expected = [{
        "type": "GOODS_RETURN",
        "id": grr.id,
        "label": grr.return_number,
    }]
    expected_error = (
        f"تعذّر التراجع عن ترحيل الفاتورة {inv.invoice_number}: "
        f"توجد مرتجعات إرسالية مرتبطة بها ({grr.return_number}) — "
        "ألغِ المرحّل منها واحذف المسودات أولاً."
    )

    res = client.post(
        f"/api/logistics/purchase-invoices/{inv.pk}/unpost/",
        {}, format="json", **headers,
    )
    assert res.status_code == 400, res.content
    assert res.data["error"] == expected_error
    assert res.data["blockers"] == expected

    post_goods_return(grr, user=tenant._owner)
    grr.refresh_from_db()
    assert grr.status == GoodsReturn.STATUS_POSTED
    res = client.post(
        f"/api/logistics/purchase-invoices/{inv.pk}/unpost/",
        {}, format="json", **headers,
    )
    assert res.status_code == 400, res.content
    assert res.data["error"] == expected_error
    assert res.data["blockers"] == expected


def test_05_refund_on_return_invoice_returns_blocker_link(env):
    tenant, supplier, product, _ap, _inv, cash = env
    _orig, _item, ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-UBL-5", post_return=True,
    )
    refund = CustomerPayment.objects.create(
        tenant=tenant,
        partner=supplier,
        kind=CustomerPayment.KIND_RECEIPT,
        payment_date="2026-06-20",
        amount=D("10.00"),
        currency=tenant._cur,
        exchange_rate=D("1"),
        cash_or_bank_account=cash,
        is_posted=False,
    )
    PartyRefundAllocation.objects.create(
        tenant=tenant,
        refund=refund,
        source_purchase_return=ret,
        amount=D("10.00"),
        amount_base=D("10.00"),
    )

    client, headers = _api_client(tenant)
    res = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/unpost/",
        {}, format="json", **headers,
    )
    assert res.status_code == 400, res.content
    assert res.data["error"] == f"احذف الاسترداد #{refund.id} أولاً."
    assert res.data["blockers"] == [{
        "type": "CUSTOMER_PAYMENT",
        "id": refund.id,
        "label": f"استرداد #{refund.id}",
    }]


def test_06_return_allocated_to_other_invoice_returns_blocker_link(env):
    tenant, supplier, product, *_ = env
    _orig, _item, ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-UBL-6A", post_return=True,
    )
    other = _simple_invoice(tenant, supplier, product, "PINV-UBL-6B")
    PurchaseReturnAllocation.objects.create(
        tenant=tenant, purchase_return=ret, invoice=other,
        amount=D("30.00"), amount_base=D("30.00"),
    )

    client, headers = _api_client(tenant)
    res = client.post(
        f"/api/logistics/purchase-invoices/{ret.pk}/unpost/",
        {}, format="json", **headers,
    )
    assert res.status_code == 400, res.content
    assert res.data["error"] == (
        f"احذف تخصيص المرتجع على الفاتورة {other.invoice_number} أولاً."
    )
    assert res.data["blockers"] == [{
        "type": "PURCHASE_INVOICE",
        "id": other.id,
        "label": other.invoice_number,
    }]


def test_07_legacy_purchase_payment_returns_blocker_link(env):
    tenant, supplier, product, _ap, _inv, cash = env
    inv = _simple_invoice(tenant, supplier, product, "PINV-UBL-7")
    legacy = PurchaseInvoicePayment.objects.create(
        tenant=tenant,
        invoice=inv,
        payment_date="2026-06-20",
        amount=D("100.00"),
        currency=tenant._cur,
        exchange_rate=D("1"),
        payment_method="bank_transfer",
        cash_or_bank_account=cash,
        is_posted=True,
    )

    client, headers = _api_client(tenant)
    res = client.post(
        f"/api/logistics/purchase-invoices/{inv.pk}/unpost/",
        {}, format="json", **headers,
    )
    assert res.status_code == 400, res.content
    assert res.data["error"] == (
        f"تعذّر إلغاء ترحيل فاتورة الشراء {inv.invoice_number}: "
        f"توجد سندات صرف مرحّلة عليها (دفعة #{legacy.id} (100.00)). "
        "ألغِ ترحيل هذه السندات (أو احذفها) أولاً ثم أعد المحاولة."
    )
    assert res.data["blockers"] == [{
        "type": "LEGACY_PURCHASE_PAYMENT",
        "id": legacy.id,
        "label": f"دفعة #{legacy.id}",
    }]


def test_08_rejection_without_blockers_omits_key(env):
    tenant, supplier, product, *_ = env
    inv = _simple_invoice(tenant, supplier, product, "PINV-UBL-8")
    # إقفال الفترة يمرّ بـ`assert_dates_open_for_unpost` داخل الـtry فيمسّ
    # `_unpost_error_payload` برفضٍ عادي بلا `blockers`.
    FiscalPeriod.objects.filter(tenant=tenant).update(is_closed=True)

    client, headers = _api_client(tenant)
    res = client.post(
        f"/api/logistics/purchase-invoices/{inv.pk}/unpost/",
        {}, format="json", **headers,
    )
    assert res.status_code == 400, res.content
    assert "error" in res.data and res.data["error"]
    assert "مغلقة" in res.data["error"]
    assert "blockers" not in res.data


def test_09_guard_raises_structured_validation_error(env):
    tenant, supplier, product, _ap, _inv, cash = env
    inv = _simple_invoice(tenant, supplier, product, "PINV-UBL-9")
    payment = pay_purchase_invoice(
        inv, cash=D("464.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    expected_message = _expected_supplier_payment_error(inv.invoice_number, payment)

    with pytest.raises(UnpostBlockedError) as exc_info:
        guard_purchase_invoice_payments_before_unpost(inv)

    exc = exc_info.value
    assert isinstance(exc, DjangoValidationError)
    assert exc.messages == [expected_message]
    assert exc.blockers == [{
        "type": "SUPPLIER_PAYMENT",
        "id": payment.id,
        "label": f"سند #{payment.id}",
    }]


def test_10_payment_and_return_blockers_follow_message_order(env):
    tenant, supplier, product, _ap, _inv, cash = env
    orig, _item, ret = _setup_std_invoice_and_return(
        tenant, supplier, product, number="PINV-UBL-10", post_return=True,
    )
    payment = pay_purchase_invoice(
        orig, cash=D("232.00"), cash_account_id=cash.id,
        payment_date="2026-06-16", user=tenant._owner,
    )

    client, headers = _api_client(tenant)
    res = client.post(
        f"/api/logistics/purchase-invoices/{orig.pk}/unpost/",
        {}, format="json", **headers,
    )
    assert res.status_code == 400, res.content
    assert res.data["error"] == (
        f"تعذّر إلغاء ترحيل فاتورة الشراء {orig.invoice_number}: "
        f"توجد سندات صرف مرحّلة عليها (سند #{payment.id} (232.00)). "
        "ألغِ ترحيل هذه السندات (أو احذفها) أولاً ثم أعد المحاولة. "
        f"ألغِ ترحيل مرتجع الفاتورة {ret.invoice_number} أولاً."
    )
    assert res.data["blockers"] == [
        {
            "type": "SUPPLIER_PAYMENT",
            "id": payment.id,
            "label": f"سند #{payment.id}",
        },
        {
            "type": "PURCHASE_INVOICE",
            "id": ret.id,
            "label": ret.invoice_number,
        },
    ]


def test_11_single_payment_appears_once_in_blockers(env):
    tenant, supplier, product, _ap, _inv, cash = env
    inv = _simple_invoice(tenant, supplier, product, "PINV-UBL-11")
    payment = pay_purchase_invoice(
        inv, cash=D("464.00"), cash_account_id=cash.id,
        payment_date="2026-06-02", user=tenant._owner,
    )
    # `SupplierPaymentAllocation` يقيّد (payment, invoice) بفريدٍ فلا يمكن إنشاء
    # تخصيصين على الفاتورة نفسها؛ أقرب حالة ممكنة: سندٌ مرتبط بالفاتورة عبر
    # `purchase_invoice` أيضاً وبتخصيصه الوحيد.
    assert SupplierPayment.objects.get(pk=payment.pk).purchase_invoice_id == inv.pk
    assert SupplierPaymentAllocation.objects.filter(
        payment=payment, invoice=inv,
    ).count() == 1
    expected_blocker = {
        "type": "SUPPLIER_PAYMENT",
        "id": payment.id,
        "label": f"سند #{payment.id}",
    }

    client, headers = _api_client(tenant)
    res = client.post(
        f"/api/logistics/purchase-invoices/{inv.pk}/unpost/",
        {}, format="json", **headers,
    )
    assert res.status_code == 400, res.content
    assert res.data["error"].count(f"سند #{payment.id}") == 1
    assert res.data["blockers"] == [expected_blocker]

    links: list[dict] = []
    _add_blocker_link(links, "SUPPLIER_PAYMENT", payment.id, f"سند #{payment.id}")
    _add_blocker_link(links, "SUPPLIER_PAYMENT", payment.id, f"سند #{payment.id}")
    assert links == [expected_blocker]
