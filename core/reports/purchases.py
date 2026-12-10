"""T-REPORTS: محرّك تقارير المنصة — سجل واحد لكل تقرير.

لماذا سجلّ لا صفحة لكل تقرير: التقارير كانت متناثرة (ميزان مراجعة وقائمة دخل
وأعمار ديون…) كلٌّ بشاشته ونقطته، فكل تقرير جديد يعني صفحة كاملة. هنا يُعلن
التقرير مرّةً واحدة — عنوانه وفلاتره وأعمدته ودالّة بنائه — وتُنفَّذه نقطتان
اثنتان (`/api/reports/` للفهرس و`/api/reports/<key>/` للتشغيل)، وتعرضه شاشة
واحدة عامّة. إضافة تقرير لاحقاً = دالّة واحدة في هذا الملف.

كل بانٍ يستقبل `(tenant_id, params)` ويُعيد `list[dict]` بمفاتيح أعمدة التقرير.
المبالغ نصوص (`str(Decimal)`) كبقية المشروع — لا عوائم في المال.
"""
from __future__ import annotations

import dataclasses
import datetime
import logging
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable

from django.db.models import Case, Count, DecimalField, F, Q, Sum, Value, When
from django.db.models.functions import Coalesce

logger = logging.getLogger("core.reports")

from ._framework import (
    DEC,
    ZERO,
    CATEGORIES,
    KIND_MONEY,
    KIND_NUMBER,
    KIND_INT,
    KIND_DATE,
    KIND_TEXT,
    ReportColumn,
    ReportFilter,
    ReportSpec,
    REPORTS,
    register,
    DATE_FILTERS,
    _parse_date,
    _date_range,
    _apply_dates,
    _int_param,
    _money,
    _qty,
    _sum,
    _money_sum,
    compute_totals,
    report_catalog,
    MAX_ROWS,
    run_report,
)
from logistics.models import PurchaseInvoice


def _posted_purchases(tenant_id: int, params: dict, *, returns: bool = False):
    qs = PurchaseInvoice.objects.filter(tenant_id=tenant_id, is_posted=True)
    qs = qs.filter(is_return=returns)
    partner = _int_param(params, "partner")
    if partner:
        qs = qs.filter(partner_id=partner)
    if returns:
        return_mode = str(params.get("return_mode") or "").strip()
        if return_mode in dict(PurchaseInvoice.RETURN_MODE_CHOICES):
            qs = qs.filter(return_mode=return_mode)
    return _apply_dates(qs, "invoice_date", params)


def _purchase_invoice_rows(tenant_id: int, params: dict, *, returns: bool = False):
    from logistics.services import annotate_purchase_supplier_share

    rows = []
    # «الإجمالي» ما يخصّ المورد (حصّته للدولية)، و«التكلفة المحمَّلة» إجمالي المستند
    # نفسه — للدولية بضاعة + شحن + تخليص + نقل، ولغيرها يساوي الإجمالي.
    qs = _posted_purchases(tenant_id, params, returns=returns).select_related("partner")
    if returns:
        # الأصل في نفس الاستعلام — بلا استعلامٍ لكل صفّ.
        qs = qs.select_related("original_invoice")
    qs = annotate_purchase_supplier_share(qs)
    for inv in qs.order_by("invoice_date", "id"):
        row = {
            "id": inv.id,
            "invoice_number": inv.invoice_number,
            "invoice_date": inv.invoice_date,
            "partner_name": inv.partner.name if inv.partner_id else "",
            "supplier_invoice_number": inv.supplier_invoice_number or "",
            "invoice_type": "نقدي" if inv.payment_type == "cash" else "آجل",
            "subtotal": _money(inv.subtotal),
            "discount": _money(inv.discount_amount),
            "tax_amount": _money(inv.tax_amount),
            "shipping_cost": _money(inv.shipping_cost),
            "grand_total": _money(inv.supplier_share),
            "landed_total": _money(inv.grand_total),
        }
        if returns:
            row["return_type"] = inv.get_return_mode_display()
            row["original_invoice_number"] = (
                inv.original_invoice.invoice_number if inv.original_invoice_id else ""
            )
        rows.append(row)
    return rows


_PURCHASE_COLUMNS = (
    ReportColumn("invoice_number", "رقم الفاتورة", width="130px"),
    ReportColumn("invoice_date", "التاريخ", KIND_DATE, width="110px"),
    ReportColumn("partner_name", "المورد"),
    ReportColumn("supplier_invoice_number", "رقم فاتورة المورد", width="140px"),
    ReportColumn("invoice_type", "نوع الدفع", width="90px"),
    ReportColumn("subtotal", "قبل الضريبة", KIND_MONEY, total=True),
    ReportColumn("discount", "الخصم", KIND_MONEY, total=True),
    ReportColumn("tax_amount", "الضريبة", KIND_MONEY, total=True),
    ReportColumn("shipping_cost", "الشحن", KIND_MONEY, total=True),
    ReportColumn("grand_total", "الإجمالي", KIND_MONEY, total=True),
    ReportColumn("landed_total", "التكلفة المحمَّلة", KIND_MONEY, total=True),
)

register(ReportSpec(
    key="purchase-invoices",
    title="سجل فواتير الشراء",
    category="purchases",
    description="كل فاتورة شراء مرحّلة في الفترة بتفاصيل الضريبة والشحن.",
    filters=DATE_FILTERS + (ReportFilter("partner", "المورد", "supplier"),),
    columns=_PURCHASE_COLUMNS,
    permission="purchase.invoice.view",
    build=lambda t, p: _purchase_invoice_rows(t, p),
))

#: مرتجعات الشراء وحدها: نوع المرتجع وفاتورته الأصلية بعد رقمها مباشرةً.
_PURCHASE_RETURN_COLUMNS = (
    _PURCHASE_COLUMNS[:1]
    + (
        ReportColumn("return_type", "نوع المرتجع", KIND_TEXT, width="130px"),
        ReportColumn("original_invoice_number", "الفاتورة الأصلية", width="130px"),
    )
    + _PURCHASE_COLUMNS[1:]
)

register(ReportSpec(
    key="purchase-returns",
    title="مرتجعات الشراء",
    category="purchases",
    description="ما رُدّ للموردين وقيمته.",
    filters=DATE_FILTERS + (
        ReportFilter("partner", "المورد", "supplier"),
        ReportFilter(
            "return_mode", "نوع المرتجع", "select",
            options=(("", "الكل"), *PurchaseInvoice.RETURN_MODE_CHOICES),
        ),
    ),
    columns=_PURCHASE_RETURN_COLUMNS,
    permission="purchase.invoice.view",
    build=lambda t, p: _purchase_invoice_rows(t, p, returns=True),
))


def _goods_return_rows(tenant_id: int, params: dict) -> list[dict]:
    """مرتجعات الإرسالية المرحّلة وحدها — المسوّدة والملغاة خارج التقرير.

    المورد الفعلي `partner`، وإن خلا فمورد الفاتورة. الكلفة المعروضة هي كلفة
    الاستلام المعكوسة (Σ كمية البند × `clearing_unit_cost`)، وهي كلفةٌ يعرفها
    الترحيل أصلاً؛ والتقرير خلف `purchase.invoice.view` كبقية تقارير المشتريات.
    """
    from logistics.models import GoodsReturn

    qs = GoodsReturn.objects.filter(
        tenant_id=tenant_id, status=GoodsReturn.STATUS_POSTED,
    ).select_related("partner", "invoice__partner", "receipt")
    qs = _apply_dates(qs, "return_date", params)
    partner = _int_param(params, "partner")
    if partner:
        qs = qs.filter(
            Q(partner_id=partner)
            | Q(partner__isnull=True, invoice__partner_id=partner)
        )
    qs = qs.annotate(
        lines_count=Count("lines"),
        total_quantity=Coalesce(
            Sum("lines__quantity"), Value(ZERO),
            output_field=DecimalField(max_digits=20, decimal_places=4),
        ),
        cost_total=Coalesce(
            Sum(F("lines__quantity") * F("lines__clearing_unit_cost")),
            Value(ZERO),
            output_field=DecimalField(max_digits=30, decimal_places=8),
        ),
    ).order_by("return_date", "id")

    rows = []
    for gr in qs:
        if gr.partner_id:
            partner_name = gr.partner.name
        elif gr.invoice_id:
            partner_name = gr.invoice.partner.name
        else:
            partner_name = ""
        rows.append({
            "return_number": gr.return_number,
            "return_date": gr.return_date,
            "partner_name": partner_name,
            "invoice_number": gr.invoice.invoice_number if gr.invoice_id else "",
            "supplier_invoice_number": (
                (gr.invoice.supplier_invoice_number or "") if gr.invoice_id else ""
            ),
            "receipt_number": gr.receipt.receipt_number if gr.receipt_id else "",
            "lines_count": gr.lines_count,
            "total_quantity": _qty(gr.total_quantity),
            "cost_total": _money(gr.cost_total),
        })
    return rows


_GOODS_RETURN_COLUMNS = (
    ReportColumn("return_number", "رقم المرتجع", width="130px"),
    ReportColumn("return_date", "التاريخ", KIND_DATE, width="110px"),
    ReportColumn("partner_name", "المورد"),
    ReportColumn("invoice_number", "فاتورة الشراء", width="130px"),
    ReportColumn("supplier_invoice_number", "رقم فاتورة المورد", width="140px"),
    ReportColumn("receipt_number", "سند الاستلام", width="130px"),
    ReportColumn("lines_count", "البنود", KIND_INT, total=True),
    ReportColumn("total_quantity", "الكمية", KIND_NUMBER, total=True),
    ReportColumn("cost_total", "كلفة الاستلام المعكوسة", KIND_MONEY, total=True),
)

register(ReportSpec(
    key="goods-returns",
    title="مرتجعات الإرسالية",
    category="purchases",
    description="ما أُعيد للموردين من بضاعة مستلمة، بكمياته وكلفة استلامه.",
    filters=DATE_FILTERS + (ReportFilter("partner", "المورد", "supplier"),),
    columns=_GOODS_RETURN_COLUMNS,
    permission="purchase.invoice.view",
    build=_goods_return_rows,
))


def _purchases_by_supplier(tenant_id: int, params: dict) -> list[dict]:
    from logistics.services import annotate_purchase_supplier_share

    # الدولية بحصّة المورد — حصص الوكيل والمخلّص والناقل ليست تعاملاً معه.
    qs = annotate_purchase_supplier_share(_posted_purchases(tenant_id, params)).values(
        "partner_id", "partner__name",
    ).annotate(
        invoices=Sum(Value(1), output_field=DecimalField(max_digits=12, decimal_places=0)),
        subtotal=_money_sum("subtotal"),
        tax_amount=_money_sum("tax_amount"),
        grand_total=_money_sum("supplier_share"),
    ).order_by("-grand_total")
    return [{
        "partner_id": r["partner_id"],
        "partner_name": r["partner__name"] or "",
        "invoices": int(r["invoices"] or 0),
        "subtotal": _money(r["subtotal"]),
        "tax_amount": _money(r["tax_amount"]),
        "grand_total": _money(r["grand_total"]),
    } for r in qs]


register(ReportSpec(
    key="purchases-by-supplier",
    title="المشتريات حسب المورد",
    category="purchases",
    description="حجم التعامل مع كل مورد في الفترة.",
    filters=DATE_FILTERS,
    columns=(
        ReportColumn("partner_name", "المورد"),
        ReportColumn("invoices", "عدد الفواتير", KIND_INT, total=True, width="110px"),
        ReportColumn("subtotal", "قبل الضريبة", KIND_MONEY, total=True),
        ReportColumn("tax_amount", "الضريبة", KIND_MONEY, total=True),
        ReportColumn("grand_total", "الإجمالي", KIND_MONEY, total=True),
    ),
    permission="purchase.invoice.view",
    build=_purchases_by_supplier,
))


def _purchases_by_product(tenant_id: int, params: dict, *, group: str = "product") -> list[dict]:
    """#26: مجمَّعة على المنتج افتراضاً — صفٌّ واحد لكل عائلة، بمتوسط سعرٍ
    مشتقٍّ من نسبة المجموعَين (إجمالي القيمة ÷ إجمالي الكمية) لا متوسط
    برانداتها البسيط. منتجٌ بلا أبٍ يبقى صفّاً بمفرده كسابق عهده.
    `group="product_brand"` (التنقيب) لا يجمع — صفٌّ لكل براند فعلياً.
    """
    from inventory.services import family_display_name
    from logistics.models import PurchaseInvoiceItem

    invoices = list(_posted_purchases(tenant_id, params).values_list("id", flat=True))
    qs = PurchaseInvoiceItem.objects.filter(invoice_id__in=invoices).select_related(
        "product", "product__family",
    )
    if group == "product_brand":
        family_id = _int_param(params, "family_id")
        product_id = _int_param(params, "product_id")
        if family_id:
            qs = qs.filter(product__family_id=family_id)
        elif product_id:
            qs = qs.filter(product_id=product_id)
    else:
        product = _int_param(params, "product")
        if product:
            qs = qs.filter(product_id=product)

    buckets: dict = {}
    for item in qs:
        prod = item.product
        # #26-دلتا: فلتر `product` يختار براندًا بعينه — صفّ عائلةٍ منقوصٍ
        # ممنوع؛ يُعرض صفّ براندٍ حقيقيّ بدلاً منه (`sku` كما هو).
        family_id = getattr(prod, "family_id", None) if (group == "product" and not product) else None
        if family_id:
            family = getattr(prod, "family", None)
            name = family_display_name(family, family_id)
            key = f"family:{family_id}"
            label = {"sku": "", "name": name, "family_id": family_id, "product_id": ""}
        else:
            key = item.product_id or f"free:{item.name or item.name_snapshot or ''}"
            label = {
                "sku": getattr(prod, "sku", "") or "",
                "name": (getattr(prod, "name_ar", None) or item.name
                         or item.name_snapshot or ""),
                "family_id": "", "product_id": item.product_id or "",
            }
        bucket = buckets.setdefault(key, {
            **label, "quantity": ZERO, "total_price": ZERO,
        })
        bucket["quantity"] += Decimal(str(item.quantity or 0))
        bucket["total_price"] += Decimal(str(item.total_price or 0))

    rows = []
    for bucket in buckets.values():
        qty = bucket["quantity"]
        rows.append({
            "sku": bucket["sku"],
            "name": bucket["name"],
            "family_id": bucket["family_id"],
            "product_id": bucket["product_id"],
            "quantity": _qty(qty),
            "total_price": _money(bucket["total_price"]),
            "avg_price": _money(bucket["total_price"] / qty if qty else ZERO),
        })
    rows.sort(key=lambda r: Decimal(r["total_price"]), reverse=True)
    return rows


_PURCHASES_BY_PRODUCT_COLUMNS = (
    ReportColumn("sku", "الرمز", width="120px"),
    ReportColumn("name", "المنتج"),
    ReportColumn("quantity", "الكمية", KIND_NUMBER, total=True, width="100px"),
    ReportColumn("total_price", "القيمة", KIND_MONEY, total=True),
    ReportColumn("avg_price", "متوسط السعر", KIND_MONEY, width="120px"),
)

register(ReportSpec(
    key="purchases-by-product",
    title="المشتريات حسب المنتج",
    category="purchases",
    description=(
        "كم اشترينا من كل منتج وبأيّ متوسط سعر — صفٌّ واحد لكل منتج، وينقّب "
        "إلى برانداته."
    ),
    filters=DATE_FILTERS + (ReportFilter("product", "المنتج", "product"),),
    columns=_PURCHASES_BY_PRODUCT_COLUMNS,
    permission="purchase.invoice.view",
    build=lambda t, p: _purchases_by_product(t, p, group="product"),
    drill=lambda t, p: _purchases_by_product(t, p, group="product_brand"),
    drill_keys=("family_id", "product_id"),
    drill_title="برندات هذا المنتج",
    drill_columns=_PURCHASES_BY_PRODUCT_COLUMNS,
))


# ══════════════════════════════════════════════════════════════════════
#  العملاء والموردون
# ══════════════════════════════════════════════════════════════════════

