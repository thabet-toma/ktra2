"""SEC-311: فرض صلاحيات الكتابة على شاشات المشتريات وعروض الأسعار ولوحة الأسعار."""
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from django.utils import timezone
from rest_framework.test import APIClient

from accounting.models import Account
from accounting.services import create_fiscal_year
from core.access import PERMISSIONS
from docshare.models import DOC_PURCHASE_RFQ, DocumentShare
from inventory.models import Product
from logistics.models import (
    PriceBoard,
    PriceBoardItem,
    PriceBoardPrice,
    PriceBoardSupplier,
    PublicSupplierQuoteRequest,
    PublicSupplierQuoteRequestLine,
    PurchaseInvoice,
    PurchaseOrder,
    PurchaseOrderLine,
    PurchaseRFQ,
    PurchaseRFQLine,
    PurchaseRFQRecipient,
    PurchaseSettings,
    SupplierQuotation,
    SupplierQuotationLine,
)
from partners.models import Partner
from tenants.models import Currency, MemberPermission, UserCompanyMembership
from tenants.services import create_company

pytestmark = pytest.mark.django_db

PERM_LABELS = {entry["key"]: entry["label"] for entry in PERMISSIONS}


def _client(user, tenant):
    c = APIClient()
    c.force_authenticate(user=user)
    c.credentials(HTTP_X_TENANT_ID=str(tenant.TenantID))
    return c


def _member(tenant, username, role):
    user = User.objects.create_user(username=username, password="x")
    UserCompanyMembership.objects.create(user=user, tenant=tenant, role=role)
    return user


def _make_quotation(tenant, supplier, currency, product, *, scope=SupplierQuotation.SCOPE_LOCAL,
                    status=SupplierQuotation.STATUS_DRAFT, number="PQ-311-1"):
    q = SupplierQuotation.objects.create(
        tenant=tenant,
        quotation_number=number,
        scope=scope,
        supplier=supplier,
        quotation_date="2026-06-01",
        status=status,
        currency=currency,
        exchange_rate=Decimal("1"),
        subtotal=Decimal("100"),
        grand_total=Decimal("100"),
    )
    line = SupplierQuotationLine.objects.create(
        tenant=tenant,
        quotation=q,
        product=product,
        seq=1,
        name_snapshot=product.name_ar,
        quantity=Decimal("2"),
        unit_price=Decimal("50"),
        line_total=Decimal("100"),
    )
    return q, line


def _make_rfq(tenant, product, *, scope=PurchaseRFQ.SCOPE_LOCAL,
              status=PurchaseRFQ.STATUS_DRAFT, number=None):
    rfq = PurchaseRFQ.objects.create(
        tenant=tenant,
        rfq_number=number,
        scope=scope,
        rfq_date="2026-06-01",
        status=status,
    )
    line = PurchaseRFQLine.objects.create(
        tenant=tenant,
        rfq=rfq,
        product=product,
        seq=1,
        name_snapshot=product.name_ar,
        quantity=Decimal("2"),
        unit_of_measure="قطعة",
    )
    return rfq, line


def _make_order(tenant, supplier, currency, product, *,
                status=PurchaseOrder.STATUS_DRAFT, number="PO-311-1"):
    po = PurchaseOrder.objects.create(
        tenant=tenant,
        order_number=number,
        supplier=supplier,
        order_date="2026-06-01",
        status=status,
        currency=currency,
        exchange_rate=Decimal("1"),
        subtotal=Decimal("100"),
        grand_total=Decimal("100"),
    )
    PurchaseOrderLine.objects.create(
        tenant=tenant,
        order=po,
        product=product,
        seq=1,
        name_snapshot=product.name_ar,
        quantity=Decimal("2"),
        unit_price=Decimal("50"),
        line_total=Decimal("100"),
    )
    return po


@pytest.fixture
def env():
    owner = User.objects.create_user(username="sec311-owner", password="x")
    ils, _ = Currency.objects.get_or_create(
        Code="ILS", defaults={"Name": "شيكل", "Symbol": "₪", "IsBaseCurrency": True}
    )
    usd, _ = Currency.objects.get_or_create(
        Code="USD", defaults={"Name": "دولار", "Symbol": "$", "IsBaseCurrency": False}
    )
    tenant = create_company("شركة صلاحيات المشتريات 311", owner)
    tenant.import_enabled = True
    tenant.save(update_fields=["import_enabled"])
    create_fiscal_year(tenant, 2026)

    PurchaseSettings.objects.update_or_create(
        tenant=tenant,
        defaults={"use_purchase_orders": True},
    )

    ap = Account.objects.get(tenant=tenant, code="2101")
    supplier = Partner.objects.create(
        tenant=tenant, name="مورد 311", partner_type="Supplier", linked_account=ap
    )
    supplier2 = Partner.objects.create(
        tenant=tenant, name="مورد ثان 311", partner_type="Supplier", linked_account=ap
    )
    product = Product.objects.create(
        tenant=tenant,
        sku="P311-1",
        name_ar="صنف 311",
        quantity_on_hand=Decimal("0"),
        avg_cost=Decimal("0"),
    )

    sales_user = _member(tenant, "sec311-sales", "sales")
    staff_user = _member(tenant, "sec311-staff", "staff")
    acct_user = _member(tenant, "sec311-acct", "accountant")
    proc_user = _member(tenant, "sec311-proc", "procurement")

    staff_no_inv_user = _member(tenant, "sec311-staff-noinv", "staff")
    staff_no_inv_membership = UserCompanyMembership.objects.get(
        user=staff_no_inv_user, tenant=tenant
    )
    MemberPermission.objects.create(
        membership=staff_no_inv_membership,
        permission_key="purchase.invoice.create",
        allowed=False,
    )

    return {
        "owner": owner,
        "tenant": tenant,
        "ils": ils,
        "usd": usd,
        "supplier": supplier,
        "supplier2": supplier2,
        "product": product,
        "sales_user": sales_user,
        "staff_user": staff_user,
        "acct_user": acct_user,
        "proc_user": proc_user,
        "staff_no_inv_user": staff_no_inv_user,
        "sales_client": _client(sales_user, tenant),
        "staff_client": _client(staff_user, tenant),
        "acct_client": _client(acct_user, tenant),
        "proc_client": _client(proc_user, tenant),
        "staff_no_inv_client": _client(staff_no_inv_user, tenant),
        "owner_client": _client(owner, tenant),
    }


def _prepare_sales_deny_case(env, case_name):
    tenant = env["tenant"]
    supplier = env["supplier"]
    supplier2 = env["supplier2"]
    ils = env["ils"]
    product = env["product"]

    if case_name == "sq_create":
        before = SupplierQuotation.objects.filter(tenant=tenant).count()
        return (
            "post",
            "/api/logistics/supplier-quotations/",
            {
                "scope": "local",
                "supplier": supplier.pk,
                "quotation_date": "2026-06-15",
                "currency": ils.CurrencyID,
                "lines": [{"product": product.pk, "quantity": "2", "unit_price": "25"}],
            },
            "purchase.invoice.edit",
            lambda: SupplierQuotation.objects.filter(tenant=tenant).count() == before,
        )

    if case_name == "sq_update":
        q, _ = _make_quotation(tenant, supplier, ils, product, number="PQ-311-UPD")
        return (
            "patch",
            f"/api/logistics/supplier-quotations/{q.pk}/",
            {"notes": "تعديل مرفوض"},
            "purchase.invoice.edit",
            lambda: (q.refresh_from_db(), q.notes == "")[1],
        )

    if case_name == "sq_destroy":
        q, _ = _make_quotation(tenant, supplier, ils, product, number="PQ-311-DEL")
        return (
            "delete",
            f"/api/logistics/supplier-quotations/{q.pk}/",
            None,
            "purchase.invoice.edit",
            lambda: SupplierQuotation.objects.filter(pk=q.pk).exists(),
        )

    if case_name == "sq_internal_note":
        q, line = _make_quotation(tenant, supplier, ils, product, number="PQ-311-NOTE")
        return (
            "post",
            f"/api/logistics/supplier-quotations/{q.pk}/lines/{line.pk}/internal-note/",
            {"internal_note": "ملاحظة مرفوضة"},
            "purchase.invoice.edit",
            lambda: (line.refresh_from_db(), line.internal_note == "")[1],
        )

    if case_name == "sq_convert_to_po":
        q, _ = _make_quotation(
            tenant, supplier, ils, product,
            status=SupplierQuotation.STATUS_ACCEPTED, number="PQ-311-CPO",
        )
        po_before = PurchaseOrder.objects.filter(tenant=tenant).count()
        return (
            "post",
            f"/api/logistics/supplier-quotations/{q.pk}/convert-to-purchase-order/",
            {},
            "purchase.invoice.edit",
            lambda: (
                q.refresh_from_db(),
                q.status == SupplierQuotation.STATUS_ACCEPTED
                and PurchaseOrder.objects.filter(tenant=tenant).count() == po_before,
            )[1],
        )

    if case_name == "sq_convert_to_pi":
        q, _ = _make_quotation(
            tenant, supplier, ils, product,
            status=SupplierQuotation.STATUS_ACCEPTED, number="PQ-311-CPI",
        )
        pi_before = PurchaseInvoice.objects.filter(tenant=tenant).count()
        return (
            "post",
            f"/api/logistics/supplier-quotations/{q.pk}/convert-to-purchase-invoice/",
            {},
            "purchase.invoice.edit",
            lambda: (
                q.refresh_from_db(),
                q.status == SupplierQuotation.STATUS_ACCEPTED
                and PurchaseInvoice.objects.filter(tenant=tenant).count() == pi_before,
            )[1],
        )

    if case_name == "rfq_create":
        before = PurchaseRFQ.objects.filter(tenant=tenant).count()
        return (
            "post",
            "/api/logistics/purchase-rfqs/",
            {
                "scope": "local",
                "rfq_date": "2026-06-15",
                "lines": [{"product": product.pk, "quantity": "3", "unit_of_measure": "قطعة"}],
            },
            "purchase.invoice.edit",
            lambda: PurchaseRFQ.objects.filter(tenant=tenant).count() == before,
        )

    if case_name == "rfq_update":
        rfq, _ = _make_rfq(tenant, product)
        return (
            "patch",
            f"/api/logistics/purchase-rfqs/{rfq.pk}/",
            {"notes": "تعديل طلبية مرفوض"},
            "purchase.invoice.edit",
            lambda: (rfq.refresh_from_db(), rfq.notes == "")[1],
        )

    if case_name == "rfq_destroy":
        rfq, _ = _make_rfq(tenant, product)
        return (
            "delete",
            f"/api/logistics/purchase-rfqs/{rfq.pk}/",
            None,
            "purchase.invoice.edit",
            lambda: PurchaseRFQ.objects.filter(pk=rfq.pk).exists(),
        )

    if case_name == "rfq_send":
        rfq, _ = _make_rfq(tenant, product)
        return (
            "post",
            f"/api/logistics/purchase-rfqs/{rfq.pk}/send/",
            {"supplier_ids": [supplier.pk]},
            "purchase.invoice.edit",
            lambda: (
                rfq.refresh_from_db(),
                rfq.status == PurchaseRFQ.STATUS_DRAFT and rfq.rfq_number is None,
            )[1],
        )

    if case_name == "rfq_cancel":
        rfq, _ = _make_rfq(tenant, product, status=PurchaseRFQ.STATUS_SENT, number="RFQ-311-CAN")
        return (
            "post",
            f"/api/logistics/purchase-rfqs/{rfq.pk}/cancel/",
            {},
            "purchase.invoice.edit",
            lambda: (rfq.refresh_from_db(), rfq.status == PurchaseRFQ.STATUS_SENT)[1],
        )

    if case_name == "rfq_public_link":
        rfq, _ = _make_rfq(tenant, product, status=PurchaseRFQ.STATUS_SENT, number="RFQ-311-PUB")
        shares_before = DocumentShare.objects.filter(tenant=tenant, doc_type=DOC_PURCHASE_RFQ).count()
        return (
            "post",
            f"/api/logistics/purchase-rfqs/{rfq.pk}/public-link/",
            {},
            "purchase.invoice.edit",
            lambda: DocumentShare.objects.filter(tenant=tenant, doc_type=DOC_PURCHASE_RFQ).count() == shares_before,
        )

    if case_name == "rfq_stop_public_link":
        rfq, _ = _make_rfq(tenant, product, status=PurchaseRFQ.STATUS_SENT, number="RFQ-311-STOP")
        share = DocumentShare.objects.create(
            tenant=tenant,
            doc_type=DOC_PURCHASE_RFQ,
            doc_id=rfq.pk,
            token="sec311-stop-tok",
            is_public=True,
            expires_at=timezone.now() + timedelta(days=7),
        )
        return (
            "post",
            f"/api/logistics/purchase-rfqs/{rfq.pk}/stop-public-link/",
            {},
            "purchase.invoice.edit",
            lambda: (share.refresh_from_db(), share.revoked_at is None)[1],
        )

    if case_name == "rfq_add_recipient":
        rfq, _ = _make_rfq(tenant, product, status=PurchaseRFQ.STATUS_SENT, number="RFQ-311-REC")
        before = PurchaseRFQRecipient.objects.filter(rfq=rfq).count()
        return (
            "post",
            f"/api/logistics/purchase-rfqs/{rfq.pk}/recipients/",
            {"supplier": supplier2.pk},
            "purchase.invoice.edit",
            lambda: PurchaseRFQRecipient.objects.filter(rfq=rfq).count() == before,
        )

    if case_name == "rfq_duplicate":
        rfq, _ = _make_rfq(tenant, product, status=PurchaseRFQ.STATUS_SENT, number="RFQ-311-DUP")
        before = PurchaseRFQ.objects.filter(tenant=tenant).count()
        return (
            "post",
            f"/api/logistics/purchase-rfqs/{rfq.pk}/duplicate/",
            {},
            "purchase.invoice.edit",
            lambda: PurchaseRFQ.objects.filter(tenant=tenant).count() == before,
        )

    if case_name == "rfq_award":
        rfq, _ = _make_rfq(tenant, product, status=PurchaseRFQ.STATUS_SENT, number="RFQ-311-AWD")
        q, _ = _make_quotation(
            tenant, supplier, ils, product,
            status=SupplierQuotation.STATUS_SENT, number="PQ-311-AWD",
        )
        q.rfq = rfq
        q.save(update_fields=["rfq"])
        PurchaseRFQRecipient.objects.create(tenant=tenant, rfq=rfq, supplier=supplier, quotation=q)
        return (
            "post",
            f"/api/logistics/purchase-rfqs/{rfq.pk}/award/",
            {"supplier": supplier.pk},
            "purchase.invoice.edit",
            lambda: (
                rfq.refresh_from_db(),
                q.refresh_from_db(),
                rfq.status == PurchaseRFQ.STATUS_SENT and q.status == SupplierQuotation.STATUS_SENT,
            )[2],
        )

    if case_name == "pub_req_approve":
        rfq, rfq_line = _make_rfq(tenant, product, status=PurchaseRFQ.STATUS_SENT, number="RFQ-311-PAPP")
        req = PublicSupplierQuoteRequest.objects.create(
            tenant=tenant,
            rfq=rfq,
            supplier_name="مورد عام 311",
            supplier_email="pub311@example.com",
            currency=ils,
        )
        PublicSupplierQuoteRequestLine.objects.create(
            tenant=tenant,
            request=req,
            rfq_line=rfq_line,
            name_snapshot=product.name_ar,
            seq_snapshot=1,
            unit_price=Decimal("40"),
        )
        sq_before = SupplierQuotation.objects.filter(tenant=tenant).count()
        return (
            "post",
            f"/api/logistics/public-supplier-quote-requests/{req.pk}/approve/",
            {},
            "purchase.invoice.edit",
            lambda: (
                req.refresh_from_db(),
                req.status == PublicSupplierQuoteRequest.STATUS_PENDING
                and SupplierQuotation.objects.filter(tenant=tenant).count() == sq_before,
            )[1],
        )

    if case_name == "pub_req_reject":
        rfq, _ = _make_rfq(tenant, product, status=PurchaseRFQ.STATUS_SENT, number="RFQ-311-PREJ")
        req = PublicSupplierQuoteRequest.objects.create(
            tenant=tenant,
            rfq=rfq,
            supplier_name="مورد عام مرفوض 311",
            supplier_email="pub311r@example.com",
            currency=ils,
        )
        return (
            "post",
            f"/api/logistics/public-supplier-quote-requests/{req.pk}/reject/",
            {},
            "purchase.invoice.edit",
            lambda: (req.refresh_from_db(), req.status == PublicSupplierQuoteRequest.STATUS_PENDING)[1],
        )

    if case_name == "po_create":
        before = PurchaseOrder.objects.filter(tenant=tenant).count()
        return (
            "post",
            "/api/logistics/purchase-orders/",
            {
                "supplier": supplier.pk,
                "order_date": "2026-06-15",
                "currency": ils.CurrencyID,
                "lines": [{"product": product.pk, "quantity": "2", "unit_price": "50"}],
            },
            "purchase.invoice.edit",
            lambda: PurchaseOrder.objects.filter(tenant=tenant).count() == before,
        )

    if case_name == "po_update":
        po = _make_order(tenant, supplier, ils, product, number="PO-311-UPD")
        return (
            "patch",
            f"/api/logistics/purchase-orders/{po.pk}/",
            {"notes": "تحديث مرفوض"},
            "purchase.invoice.edit",
            lambda: (po.refresh_from_db(), po.notes == "")[1],
        )

    if case_name == "po_destroy":
        po = _make_order(tenant, supplier, ils, product, number="PO-311-DEL")
        return (
            "delete",
            f"/api/logistics/purchase-orders/{po.pk}/",
            None,
            "purchase.invoice.edit",
            lambda: PurchaseOrder.objects.filter(pk=po.pk).exists(),
        )

    if case_name == "po_confirm":
        po = _make_order(tenant, supplier, ils, product, number="PO-311-CNF")
        return (
            "post",
            f"/api/logistics/purchase-orders/{po.pk}/confirm/",
            {},
            "purchase.invoice.edit",
            lambda: (po.refresh_from_db(), po.status == PurchaseOrder.STATUS_DRAFT)[1],
        )

    if case_name == "po_cancel":
        po = _make_order(tenant, supplier, ils, product, number="PO-311-CAN")
        return (
            "post",
            f"/api/logistics/purchase-orders/{po.pk}/cancel/",
            {"reason": "سبب"},
            "purchase.invoice.edit",
            lambda: (po.refresh_from_db(), po.status == PurchaseOrder.STATUS_DRAFT)[1],
        )

    if case_name == "po_convert_to_invoice":
        po = _make_order(
            tenant, supplier, ils, product,
            status=PurchaseOrder.STATUS_CONFIRMED, number="PO-311-INV",
        )
        pi_before = PurchaseInvoice.objects.filter(tenant=tenant).count()
        return (
            "post",
            f"/api/logistics/purchase-orders/{po.pk}/convert-to-invoice/",
            {},
            "purchase.invoice.edit",
            lambda: (
                po.refresh_from_db(),
                po.status == PurchaseOrder.STATUS_CONFIRMED
                and PurchaseInvoice.objects.filter(tenant=tenant).count() == pi_before,
            )[1],
        )

    if case_name == "pb_create":
        before = PriceBoard.objects.filter(tenant=tenant).count()
        return (
            "post",
            "/api/logistics/price-boards/",
            {"title": "لوحة مرفوضة 311"},
            "import.deal.manage",
            lambda: PriceBoard.objects.filter(tenant=tenant).count() == before,
        )

    if case_name == "pb_update":
        board = PriceBoard.objects.create(tenant=tenant, title="لوحة قائمة")
        return (
            "patch",
            f"/api/logistics/price-boards/{board.pk}/",
            {"title": "تعديل مرفوض"},
            "import.deal.manage",
            lambda: (board.refresh_from_db(), board.title == "لوحة قائمة")[1],
        )

    if case_name == "pb_destroy":
        board = PriceBoard.objects.create(tenant=tenant, title="لوحة للحذف")
        return (
            "delete",
            f"/api/logistics/price-boards/{board.pk}/",
            None,
            "import.deal.manage",
            lambda: PriceBoard.objects.filter(pk=board.pk).exists(),
        )

    if case_name == "pb_add_items":
        board = PriceBoard.objects.create(tenant=tenant, title="لوحة بنود")
        before = PriceBoardItem.objects.filter(board=board).count()
        return (
            "post",
            f"/api/logistics/price-boards/{board.pk}/items/",
            {"items": [{"name": "بند مرفوض"}]},
            "import.deal.manage",
            lambda: PriceBoardItem.objects.filter(board=board).count() == before,
        )

    if case_name == "pb_item_patch":
        board = PriceBoard.objects.create(tenant=tenant, title="لوحة تعديل بند")
        item = PriceBoardItem.objects.create(tenant=tenant, board=board, seq=1, name="بند أصلي")
        return (
            "patch",
            f"/api/logistics/price-boards/{board.pk}/items/{item.pk}/",
            {"name": "بند معدل"},
            "import.deal.manage",
            lambda: (item.refresh_from_db(), item.name == "بند أصلي")[1],
        )

    if case_name == "pb_item_delete":
        board = PriceBoard.objects.create(tenant=tenant, title="لوحة حذف بند")
        item = PriceBoardItem.objects.create(tenant=tenant, board=board, seq=1, name="بند للحذف")
        return (
            "delete",
            f"/api/logistics/price-boards/{board.pk}/items/{item.pk}/",
            None,
            "import.deal.manage",
            lambda: PriceBoardItem.objects.filter(pk=item.pk).exists(),
        )

    if case_name == "pb_add_supplier":
        board = PriceBoard.objects.create(tenant=tenant, title="لوحة موردين")
        before = PriceBoardSupplier.objects.filter(board=board).count()
        return (
            "post",
            f"/api/logistics/price-boards/{board.pk}/suppliers/",
            {"supplier_name": "مورد لوحة", "currency": ils.CurrencyID},
            "import.deal.manage",
            lambda: PriceBoardSupplier.objects.filter(board=board).count() == before,
        )

    if case_name == "pb_supplier_patch":
        board = PriceBoard.objects.create(tenant=tenant, title="لوحة تعديل مورد")
        col = PriceBoardSupplier.objects.create(
            tenant=tenant, board=board, seq=1, supplier_name="عمود أصلي",
            currency=ils, exchange_rate=Decimal("1"),
        )
        return (
            "patch",
            f"/api/logistics/price-boards/{board.pk}/suppliers/{col.pk}/",
            {"supplier_name": "عمود معدل"},
            "import.deal.manage",
            lambda: (col.refresh_from_db(), col.supplier_name == "عمود أصلي")[1],
        )

    if case_name == "pb_supplier_delete":
        board = PriceBoard.objects.create(tenant=tenant, title="لوحة حذف مورد")
        col = PriceBoardSupplier.objects.create(
            tenant=tenant, board=board, seq=1, supplier_name="عمود للحذف",
            currency=ils, exchange_rate=Decimal("1"),
        )
        return (
            "delete",
            f"/api/logistics/price-boards/{board.pk}/suppliers/{col.pk}/",
            None,
            "import.deal.manage",
            lambda: PriceBoardSupplier.objects.filter(pk=col.pk).exists(),
        )

    if case_name == "pb_set_cell":
        board = PriceBoard.objects.create(tenant=tenant, title="لوحة خلية")
        item = PriceBoardItem.objects.create(tenant=tenant, board=board, seq=1, name="بند خلية")
        col = PriceBoardSupplier.objects.create(
            tenant=tenant, board=board, seq=1, supplier_name="مورد خلية",
            currency=ils, exchange_rate=Decimal("1"),
        )
        before = PriceBoardPrice.objects.filter(board_item=item, board_supplier=col).count()
        return (
            "post",
            f"/api/logistics/price-boards/{board.pk}/set-cell/",
            {"item": item.pk, "board_supplier": col.pk, "unit_price": "12.50"},
            "import.deal.manage",
            lambda: PriceBoardPrice.objects.filter(board_item=item, board_supplier=col).count() == before,
        )

    raise AssertionError(f"Unknown case {case_name}")


SALES_DENY_CASES = [
    "sq_create",
    "sq_update",
    "sq_destroy",
    "sq_internal_note",
    "sq_convert_to_po",
    "sq_convert_to_pi",
    "rfq_create",
    "rfq_update",
    "rfq_destroy",
    "rfq_send",
    "rfq_cancel",
    "rfq_public_link",
    "rfq_stop_public_link",
    "rfq_add_recipient",
    "rfq_duplicate",
    "rfq_award",
    "pub_req_approve",
    "pub_req_reject",
    "po_create",
    "po_update",
    "po_destroy",
    "po_confirm",
    "po_cancel",
    "po_convert_to_invoice",
    "pb_create",
    "pb_update",
    "pb_destroy",
    "pb_add_items",
    "pb_item_patch",
    "pb_item_delete",
    "pb_add_supplier",
    "pb_supplier_patch",
    "pb_supplier_delete",
    "pb_set_cell",
]


@pytest.mark.parametrize("case_name", SALES_DENY_CASES)
def test_sales_denied_all_procurement_writes(env, case_name):
    method, url, payload, expected_perm, unchanged_fn = _prepare_sales_deny_case(env, case_name)
    client = env["sales_client"]
    res = getattr(client, method)(url, payload, format="json") if payload is not None else getattr(client, method)(url)
    assert res.status_code == 403, f"{case_name} -> {res.status_code} {res.content}"
    assert PERM_LABELS[expected_perm] in res.json()["detail"]
    assert unchanged_fn(), f"{case_name} mutated database on 403"


def test_staff_scope_separation_local_allowed_import_denied(env):
    tenant = env["tenant"]
    staff = env["staff_client"]
    ils = env["ils"]
    supplier = env["supplier"]
    product = env["product"]

    # المحلي مسموح للموظف العام (staff)
    r_local_sq = staff.post(
        "/api/logistics/supplier-quotations/",
        {
            "scope": "local",
            "supplier": supplier.pk,
            "quotation_date": "2026-06-15",
            "currency": ils.CurrencyID,
            "lines": [{"product": product.pk, "quantity": "1", "unit_price": "20"}],
        },
        format="json",
    )
    assert r_local_sq.status_code == 201, r_local_sq.content

    r_local_rfq = staff.post(
        "/api/logistics/purchase-rfqs/",
        {
            "scope": "local",
            "rfq_date": "2026-06-15",
            "lines": [{"product": product.pk, "quantity": "2", "unit_of_measure": "قطعة"}],
        },
        format="json",
    )
    assert r_local_rfq.status_code == 201, r_local_rfq.content

    # الاستيراد ممنوع على staff
    sq_count_before = SupplierQuotation.objects.filter(tenant=tenant).count()
    r_imp_sq = staff.post(
        "/api/logistics/supplier-quotations/",
        {
            "scope": "import",
            "supplier": supplier.pk,
            "quotation_date": "2026-06-15",
            "currency": ils.CurrencyID,
            "lines": [{"product": product.pk, "quantity": "1", "unit_price": "20"}],
        },
        format="json",
    )
    assert r_imp_sq.status_code == 403, r_imp_sq.content
    assert PERM_LABELS["import.deal.manage"] in r_imp_sq.json()["detail"]
    assert SupplierQuotation.objects.filter(tenant=tenant).count() == sq_count_before

    rfq_count_before = PurchaseRFQ.objects.filter(tenant=tenant).count()
    r_imp_rfq = staff.post(
        "/api/logistics/purchase-rfqs/",
        {
            "scope": "import",
            "rfq_date": "2026-06-15",
            "lines": [{"product": product.pk, "quantity": "2", "unit_of_measure": "قطعة"}],
        },
        format="json",
    )
    assert r_imp_rfq.status_code == 403, r_imp_rfq.content
    assert PERM_LABELS["import.deal.manage"] in r_imp_rfq.json()["detail"]
    assert PurchaseRFQ.objects.filter(tenant=tenant).count() == rfq_count_before

    pb_count_before = PriceBoard.objects.filter(tenant=tenant).count()
    r_pb = staff.post(
        "/api/logistics/price-boards/",
        {"title": "لوحة استيراد مرفوضة"},
        format="json",
    )
    assert r_pb.status_code == 403, r_pb.content
    assert PERM_LABELS["import.deal.manage"] in r_pb.json()["detail"]
    assert PriceBoard.objects.filter(tenant=tenant).count() == pb_count_before

    # تعديل وحذف عرض استيراد قائم ممنوع على staff
    imp_q, _ = _make_quotation(
        tenant, supplier, ils, product,
        scope=SupplierQuotation.SCOPE_IMPORT, number="IQ-311-EXIST",
    )
    r_imp_patch = staff.patch(
        f"/api/logistics/supplier-quotations/{imp_q.pk}/",
        {"notes": "محاولة تعديل استيراد"},
        format="json",
    )
    assert r_imp_patch.status_code == 403, r_imp_patch.content
    assert PERM_LABELS["import.deal.manage"] in r_imp_patch.json()["detail"]
    imp_q.refresh_from_db()
    assert imp_q.notes == ""

    r_imp_del = staff.delete(f"/api/logistics/supplier-quotations/{imp_q.pk}/")
    assert r_imp_del.status_code == 403, r_imp_del.content
    assert PERM_LABELS["import.deal.manage"] in r_imp_del.json()["detail"]
    assert SupplierQuotation.objects.filter(pk=imp_q.pk).exists()


def test_accountant_can_read_price_board_but_cannot_write(env):
    tenant = env["tenant"]
    acct = env["acct_client"]
    board = PriceBoard.objects.create(tenant=tenant, title="لوحة للمحاسب قراءة فقط")

    r_list = acct.get("/api/logistics/price-boards/")
    assert r_list.status_code == 200, r_list.content
    r_get = acct.get(f"/api/logistics/price-boards/{board.pk}/")
    assert r_get.status_code == 200, r_get.content

    pb_before = PriceBoard.objects.filter(tenant=tenant).count()
    r_create = acct.post("/api/logistics/price-boards/", {"title": "لوحة محاسب"}, format="json")
    assert r_create.status_code == 403, r_create.content
    assert PERM_LABELS["import.deal.manage"] in r_create.json()["detail"]
    assert PriceBoard.objects.filter(tenant=tenant).count() == pb_before

    r_patch = acct.patch(
        f"/api/logistics/price-boards/{board.pk}/",
        {"title": "تعديل محاسب"},
        format="json",
    )
    assert r_patch.status_code == 403, r_patch.content
    assert PERM_LABELS["import.deal.manage"] in r_patch.json()["detail"]
    board.refresh_from_db()
    assert board.title == "لوحة للمحاسب قراءة فقط"


def test_staff_cannot_move_local_quotation_or_rfq_to_import_scope(env):
    tenant = env["tenant"]
    staff = env["staff_client"]
    q, _ = _make_quotation(
        tenant, env["supplier"], env["ils"], env["product"],
        scope=SupplierQuotation.SCOPE_LOCAL, number="PQ-311-MOVE",
    )
    r_q = staff.patch(
        f"/api/logistics/supplier-quotations/{q.pk}/",
        {"scope": "import"},
        format="json",
    )
    assert r_q.status_code == 403, r_q.content
    assert PERM_LABELS["import.deal.manage"] in r_q.json()["detail"]
    q.refresh_from_db()
    assert q.scope == SupplierQuotation.SCOPE_LOCAL

    rfq, _ = _make_rfq(tenant, env["product"], scope=PurchaseRFQ.SCOPE_LOCAL)
    r_rfq = staff.patch(
        f"/api/logistics/purchase-rfqs/{rfq.pk}/",
        {"scope": "import"},
        format="json",
    )
    assert r_rfq.status_code == 403, r_rfq.content
    assert PERM_LABELS["import.deal.manage"] in r_rfq.json()["detail"]
    rfq.refresh_from_db()
    assert rfq.scope == PurchaseRFQ.SCOPE_LOCAL


def test_purchase_invoice_create_required_for_invoice_converting_actions(env):
    tenant = env["tenant"]
    supplier = env["supplier"]
    ils = env["ils"]
    product = env["product"]
    client = env["staff_no_inv_client"]

    # 1. convert-to-purchase-invoice ممنوع بلا purchase.invoice.create
    q_inv, _ = _make_quotation(
        tenant, supplier, ils, product,
        status=SupplierQuotation.STATUS_ACCEPTED, number="PQ-311-NOINV1",
    )
    pi_before = PurchaseInvoice.objects.filter(tenant=tenant).count()
    r_sq_inv = client.post(
        f"/api/logistics/supplier-quotations/{q_inv.pk}/convert-to-purchase-invoice/",
        {},
        format="json",
    )
    assert r_sq_inv.status_code == 403, r_sq_inv.content
    assert PERM_LABELS["purchase.invoice.create"] in r_sq_inv.json()["detail"]
    assert PurchaseInvoice.objects.filter(tenant=tenant).count() == pi_before

    # 2. purchase-orders/{pk}/convert-to-invoice/ ممنوع بلا purchase.invoice.create
    po = _make_order(
        tenant, supplier, ils, product,
        status=PurchaseOrder.STATUS_CONFIRMED, number="PO-311-NOINV",
    )
    r_po_inv = client.post(
        f"/api/logistics/purchase-orders/{po.pk}/convert-to-invoice/",
        {},
        format="json",
    )
    assert r_po_inv.status_code == 403, r_po_inv.content
    assert PERM_LABELS["purchase.invoice.create"] in r_po_inv.json()["detail"]
    assert PurchaseInvoice.objects.filter(tenant=tenant).count() == pi_before

    # 3. award محلّي مع use_purchase_orders=False ممنوع بلا purchase.invoice.create
    PurchaseSettings.objects.filter(tenant=tenant).update(use_purchase_orders=False)
    rfq_no_po, _ = _make_rfq(
        tenant, product, scope=PurchaseRFQ.SCOPE_LOCAL,
        status=PurchaseRFQ.STATUS_SENT, number="RFQ-311-AWD-INV",
    )
    q_awd, _ = _make_quotation(
        tenant, supplier, ils, product,
        status=SupplierQuotation.STATUS_SENT, number="PQ-311-AWD-INV",
    )
    q_awd.rfq = rfq_no_po
    q_awd.save(update_fields=["rfq"])
    PurchaseRFQRecipient.objects.create(
        tenant=tenant, rfq=rfq_no_po, supplier=supplier, quotation=q_awd
    )
    r_awd_inv = client.post(
        f"/api/logistics/purchase-rfqs/{rfq_no_po.pk}/award/",
        {"supplier": supplier.pk},
        format="json",
    )
    assert r_awd_inv.status_code == 403, r_awd_inv.content
    assert PERM_LABELS["purchase.invoice.create"] in r_awd_inv.json()["detail"]
    assert PurchaseInvoice.objects.filter(tenant=tenant).count() == pi_before
    rfq_no_po.refresh_from_db()
    q_awd.refresh_from_db()
    assert rfq_no_po.status == PurchaseRFQ.STATUS_SENT
    assert q_awd.status == SupplierQuotation.STATUS_SENT

    # 4. السماح بتحويل إلى طلبية شراء وaward محلّي مع use_purchase_orders=True
    PurchaseSettings.objects.filter(tenant=tenant).update(use_purchase_orders=True)
    q_po, _ = _make_quotation(
        tenant, supplier, ils, product,
        status=SupplierQuotation.STATUS_ACCEPTED, number="PQ-311-OKPO",
    )
    r_sq_po = client.post(
        f"/api/logistics/supplier-quotations/{q_po.pk}/convert-to-purchase-order/",
        {},
        format="json",
    )
    assert r_sq_po.status_code == 201, r_sq_po.content

    rfq_po, _ = _make_rfq(
        tenant, product, scope=PurchaseRFQ.SCOPE_LOCAL,
        status=PurchaseRFQ.STATUS_SENT, number="RFQ-311-AWD-PO",
    )
    q_awd_po, _ = _make_quotation(
        tenant, supplier, ils, product,
        status=SupplierQuotation.STATUS_SENT, number="PQ-311-AWD-PO",
    )
    q_awd_po.rfq = rfq_po
    q_awd_po.save(update_fields=["rfq"])
    PurchaseRFQRecipient.objects.create(
        tenant=tenant, rfq=rfq_po, supplier=supplier, quotation=q_awd_po
    )
    po_before = PurchaseOrder.objects.filter(tenant=tenant).count()
    r_awd_po = client.post(
        f"/api/logistics/purchase-rfqs/{rfq_po.pk}/award/",
        {"supplier": supplier.pk},
        format="json",
    )
    assert r_awd_po.status_code == 200, r_awd_po.content
    assert r_awd_po.json()["awarded_document"]["type"] == "purchase_order"
    assert PurchaseOrder.objects.filter(tenant=tenant).count() == po_before + 1


def test_public_quote_requests_follow_rfq_scope(env):
    tenant = env["tenant"]
    staff = env["staff_client"]
    product = env["product"]
    ils = env["ils"]

    imp_rfq, imp_line = _make_rfq(
        tenant, product, scope=PurchaseRFQ.SCOPE_IMPORT,
        status=PurchaseRFQ.STATUS_SENT, number="IRFQ-311-PUB",
    )
    imp_req_app = PublicSupplierQuoteRequest.objects.create(
        tenant=tenant, rfq=imp_rfq, supplier_name="مجهول استيراد 1",
        supplier_email="imp1@example.com", currency=ils,
    )
    PublicSupplierQuoteRequestLine.objects.create(
        tenant=tenant, request=imp_req_app, rfq_line=imp_line,
        name_snapshot=product.name_ar, seq_snapshot=1, unit_price=Decimal("10"),
    )
    imp_req_rej = PublicSupplierQuoteRequest.objects.create(
        tenant=tenant, rfq=imp_rfq, supplier_name="مجهول استيراد 2",
        supplier_email="imp2@example.com", currency=ils,
    )

    sq_before = SupplierQuotation.objects.filter(tenant=tenant).count()
    r_imp_app = staff.post(
        f"/api/logistics/public-supplier-quote-requests/{imp_req_app.pk}/approve/",
        {},
        format="json",
    )
    assert r_imp_app.status_code == 403, r_imp_app.content
    assert PERM_LABELS["import.deal.manage"] in r_imp_app.json()["detail"]
    imp_req_app.refresh_from_db()
    assert imp_req_app.status == PublicSupplierQuoteRequest.STATUS_PENDING
    assert SupplierQuotation.objects.filter(tenant=tenant).count() == sq_before

    r_imp_rej = staff.post(
        f"/api/logistics/public-supplier-quote-requests/{imp_req_rej.pk}/reject/",
        {},
        format="json",
    )
    assert r_imp_rej.status_code == 403, r_imp_rej.content
    assert PERM_LABELS["import.deal.manage"] in r_imp_rej.json()["detail"]
    imp_req_rej.refresh_from_db()
    assert imp_req_rej.status == PublicSupplierQuoteRequest.STATUS_PENDING

    # على طلبية محلية: staff مسموح له الاعتماد والرفض
    loc_rfq, loc_line = _make_rfq(
        tenant, product, scope=PurchaseRFQ.SCOPE_LOCAL,
        status=PurchaseRFQ.STATUS_SENT, number="RFQ-311-PUB-LOC",
    )
    loc_req_app = PublicSupplierQuoteRequest.objects.create(
        tenant=tenant, rfq=loc_rfq, supplier_name="مجهول محلي 1",
        supplier_email="loc1@example.com", currency=ils,
    )
    PublicSupplierQuoteRequestLine.objects.create(
        tenant=tenant, request=loc_req_app, rfq_line=loc_line,
        name_snapshot=product.name_ar, seq_snapshot=1, unit_price=Decimal("15"),
    )
    loc_req_rej = PublicSupplierQuoteRequest.objects.create(
        tenant=tenant, rfq=loc_rfq, supplier_name="مجهول محلي 2",
        supplier_email="loc2@example.com", currency=ils,
    )

    r_loc_app = staff.post(
        f"/api/logistics/public-supplier-quote-requests/{loc_req_app.pk}/approve/",
        {},
        format="json",
    )
    assert r_loc_app.status_code == 200, r_loc_app.content
    loc_req_app.refresh_from_db()
    assert loc_req_app.status == PublicSupplierQuoteRequest.STATUS_APPROVED

    r_loc_rej = staff.post(
        f"/api/logistics/public-supplier-quote-requests/{loc_req_rej.pk}/reject/",
        {},
        format="json",
    )
    assert r_loc_rej.status_code == 200, r_loc_rej.content
    loc_req_rej.refresh_from_db()
    assert loc_req_rej.status == PublicSupplierQuoteRequest.STATUS_REJECTED


def test_procurement_and_owner_regression_allow_both_scopes(env):
    supplier = env["supplier"]
    ils = env["ils"]
    product = env["product"]

    for client, tag in [(env["proc_client"], "proc"), (env["owner_client"], "owner")]:
        # محلي: إنشاء وتعديل وحذف
        r_loc = client.post(
            "/api/logistics/supplier-quotations/",
            {
                "scope": "local",
                "supplier": supplier.pk,
                "quotation_date": "2026-06-15",
                "currency": ils.CurrencyID,
                "lines": [{"product": product.pk, "quantity": "1", "unit_price": "30"}],
            },
            format="json",
        )
        assert r_loc.status_code == 201, r_loc.content
        loc_id = r_loc.json()["id"]
        assert client.patch(
            f"/api/logistics/supplier-quotations/{loc_id}/",
            {"notes": f"محدث {tag}"},
            format="json",
        ).status_code == 200
        assert client.delete(
            f"/api/logistics/supplier-quotations/{loc_id}/"
        ).status_code == 204

        # استيراد: إنشاء وتعديل وحذف
        r_imp = client.post(
            "/api/logistics/supplier-quotations/",
            {
                "scope": "import",
                "supplier": supplier.pk,
                "quotation_date": "2026-06-15",
                "currency": ils.CurrencyID,
                "lines": [{"product": product.pk, "quantity": "1", "unit_price": "40"}],
            },
            format="json",
        )
        assert r_imp.status_code == 201, r_imp.content
        imp_id = r_imp.json()["id"]
        assert client.patch(
            f"/api/logistics/supplier-quotations/{imp_id}/",
            {"notes": f"استيراد محدث {tag}"},
            format="json",
        ).status_code == 200
        assert client.delete(
            f"/api/logistics/supplier-quotations/{imp_id}/"
        ).status_code == 204

        # تحويل إلى فاتورة شراء
        q_conv, _ = _make_quotation(
            env["tenant"], supplier, ils, product,
            status=SupplierQuotation.STATUS_ACCEPTED,
            number=f"PQ-311-CONV-{tag}",
        )
        r_conv = client.post(
            f"/api/logistics/supplier-quotations/{q_conv.pk}/convert-to-purchase-invoice/",
            {},
            format="json",
        )
        assert r_conv.status_code == 201, r_conv.content
