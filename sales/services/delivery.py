"""تسليم بنود الفاتورة والإرساليات المستقلة وحالة التسليم ومستنداتها."""

from __future__ import annotations

import logging
from collections import defaultdict
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from accounting.models import Account
from accounting.services import (
    create_audit_log,
    post_journal,
)
from inventory.cogs_method import is_sale_issue
from inventory.models import (
    Product,
    StockMovement,
    COGS_METHOD_FIFO,
    COGS_METHOD_STANDARD,
    COGS_METHOD_LAST_PURCHASE,
)
from inventory.services import product_display_name, record_stock_movement

from sales.models import (
    DeliveryOrder,
    DeliveryOrderLine,
    SalesInvoice,
    SalesInvoiceLine,
    SalesSettings,
)

from .foundation import get_or_create_sales_settings
from .pricing import SALES_STOCK_REFERENCE_TYPES
from .calc import _build_cogs_journal_line_dicts, _lock_products_for_lines

logger = logging.getLogger("sales.services")


def _cogs_warnings(invoice, movements):
    settings = SalesSettings.objects.filter(tenant_id=invoice.tenant_id).first()
    method = settings.cogs_cost_method if settings else None
    reasons = {COGS_METHOD_STANDARD: 'no_standard_cost', COGS_METHOD_LAST_PURCHASE: 'no_prior_purchase'}
    if method not in reasons:
        return []
    warnings = []
    seen = set()
    for mv in movements:
        if (is_sale_issue(mv.movement_type, mv.reference_type)
                and mv.cogs_method == COGS_METHOD_FIFO and mv.product_id not in seen):
            seen.add(mv.product_id)
            warnings.append({'product_id': mv.product_id, 'product_name': product_display_name(mv.product),
                             'method': method, 'reason': reasons[method]})
    return warnings


def _post_stock_out_for_invoice(
    invoice: SalesInvoice,
    lines: list[SalesInvoiceLine],
    *,
    user=None,
) -> list[StockMovement]:
    """يخصم مخزون بنود الفاتورة (منتجاتها لا خدماتها)، ويُعيد الحركات المُنشأة.

    FIFO-137: القيمة المُعادة تغذّي `costs_by_product` في `post_sales_invoice`
    (`StockMovement.total_cost` الفعلي — لا `Product.avg_cost`) لبناء قيد
    ت.ب.م منها مباشرةً بعد هذا الاستدعاء.

    Idempotency: استدعاءٌ ثانٍ لنفس الفاتورة (حركاتها موجودة أصلاً) يُعيد تلك
    الحركات القائمة دون إنشاء غيرها — لا `None` كما كان، وإلا خسر المستدعي
    كلفتها فبنى قيداً بلا كلفة.
    """
    existing = list(
        StockMovement.objects.filter(
            tenant_id=invoice.tenant_id, reference_type="SALE", reference_id=invoice.id,
        ).select_related("product")
    )
    if existing:
        return existing
    movements: list[StockMovement] = []
    for line in lines:
        if getattr(line.product, "is_service", False):
            continue
        if line.product.tenant_id != invoice.tenant_id:
            raise ValidationError(f"المنتج {line.product_id} لا يتبع نفس الشركة.")
        try:
            movements.append(record_stock_movement(
                product=line.product,
                movement_type="OUT",
                quantity=line.quantity,
                reference_type="SALE",
                reference_id=invoice.id,
                partner=invoice.customer,
                movement_date=invoice.invoice_date,
                notes=f"بيع فاتورة {invoice.invoice_number}",
                tenant=invoice.tenant,
                branch=invoice.branch,
            ))
        except ValidationError as e:
            raise ValidationError(f"مخزون المنتج {line.product.sku}: {e}")
    return movements


def issue_stock_from_invoice(invoice: SalesInvoice, *, user=None):
    """T4-05: إصدار إذن صرف صريح للمبيعات (STOCK_ISSUE).

    Idempotent: إن وُجد StockMovement بـ STOCK_ISSUE لنفس الفاتورة يُرجع مبكراً.
    يُستدعى من frontend_v2 بعد ترحيل الفاتورة وقبل التسليم.
    """
    if StockMovement.objects.filter(
        reference_type="STOCK_ISSUE", reference_id=invoice.id
    ).exists():
        return
    lines = list(invoice.lines.select_related("product"))
    for line in lines:
        if getattr(line.product, "is_service", False):
            continue
        try:
            record_stock_movement(
                product=line.product,
                movement_type="OUT",
                quantity=line.quantity,
                reference_type="STOCK_ISSUE",
                reference_id=invoice.id,
                partner=invoice.customer,
                movement_date=invoice.invoice_date,
                notes=f"إذن صرف من فاتورة {invoice.invoice_number}",
                tenant=invoice.tenant,
                branch=invoice.branch,
            )
        except Exception as e:
            raise ValidationError(f"خطأ في إذن الصرف لمنتج {line.product.sku}: {e}")


def _create_auto_delivery_document(
    invoice: SalesInvoice, lines: list[SalesInvoiceLine],
) -> DeliveryOrder | None:
    """إرسالية تلقائية بكامل الكمية للفاتورة التي تخصم المخزون عند الترحيل.

    توثيق فقط — لا حركة مخزون ولا قيد هنا (الترحيل أنجزهما)، فلا ازدواج.
    """
    goods = [l for l in lines if not getattr(l.product, "is_service", False)]
    if not goods:
        return None
    from django.utils import timezone

    delivery = DeliveryOrder.objects.create(
        tenant=invoice.tenant,
        branch=invoice.branch,
        delivery_number=next_delivery_number(invoice.tenant_id, invoice.branch),
        delivery_date=invoice.invoice_date,
        invoice=invoice,
        auto_created=True,
        status=DeliveryOrder.STATUS_DELIVERED,
        delivered_at=timezone.now(),
        notes="إرسالية تلقائية مع ترحيل الفاتورة",
    )
    for line in goods:
        DeliveryOrderLine.objects.create(
            tenant=invoice.tenant,
            delivery=delivery,
            invoice_line=line,
            product=line.product,
            quantity=line.quantity,
        )
    return delivery


def _resolve_delivery_warehouse(tenant_id: int, raw: dict):
    """مستودع سطر الإرسالية — يُتحقَّق من تبعيته للشركة (مرآة استلام الشراء).

    اختياري خلافاً للشراء: حركة الخروج عند ترحيل الفاتورة بلا مستودع أصلاً، وشركة
    بلا مستودعات يجب أن تبقى قادرة على التسليم. المُرسَل يُعتمد ويُثبَّت على السطر.
    """
    from inventory.models import Warehouse

    wh_id = raw.get("warehouse_id")
    if not wh_id:
        return None
    wh = Warehouse.objects.filter(pk=wh_id, tenant_id=tenant_id).first()
    if wh is None:
        raise ValidationError(f"المستودع المحدد ({wh_id}) غير موجود في هذه الشركة.")
    return wh


def _delivery_movement_type(invoice: SalesInvoice) -> str:
    """اتجاه حركة المخزون عند التسليم — نفس قاعدة الترحيل (نوع الفاتورة يحكمه)."""
    kind = invoice.invoice_kind
    if kind == SalesInvoice.INVOICE_KIND_SALE_RETURN:
        return "RETURN_IN"
    if kind == SalesInvoice.INVOICE_KIND_PURCHASE_RETURN:
        return "RETURN_OUT"
    return "OUT"


def sync_invoice_delivery_status(
    invoice: SalesInvoice,
    lines: list[SalesInvoiceLine] | None = None,
    *,
    save: bool = True,
) -> str:
    """يشتقّ حالة التسليم من الكميات المسلَّمة — مصدر حقيقة واحد لا حقل يدوي.

    بنود الخدمات لا تُسلَّم مادياً فتُستثنى؛ فاتورة خدمات صرفة تُعدّ مسلَّمة.
    """
    if lines is None:
        lines = list(invoice.lines.select_related("product"))
    goods = [l for l in lines if not getattr(l.product, "is_service", False)]
    if not goods:
        new_status = SalesInvoice.DELIVERY_FULL
    elif all(
        Decimal(str(l.delivered_quantity or 0)) >= Decimal(str(l.quantity or 0))
        for l in goods
    ):
        new_status = SalesInvoice.DELIVERY_FULL
    elif any(Decimal(str(l.delivered_quantity or 0)) > 0 for l in goods):
        new_status = SalesInvoice.DELIVERY_PARTIAL
    else:
        new_status = SalesInvoice.DELIVERY_NOT
    if save and invoice.delivery_status != new_status:
        invoice.delivery_status = new_status
        invoice.save(update_fields=["delivery_status"])
    else:
        invoice.delivery_status = new_status
    return new_status


def next_delivery_number(tenant_id: int, branch=None) -> str:
    """رقم إرسالية البيع التالي — عبر دفاتر الترقيم المركزية (DN-0001)."""
    from accounting.services import next_document_number

    seq = next_document_number(
        tenant_id, "delivery_note", branch_id=branch.id if branch else None,
    )
    return f"DN-{seq:04d}"


def _return_origins_by_product(invoice, movement_type) -> dict[int, list]:
    """اجمع حركات البيع الأصلي حسب المنتج لاستعادة طبقات المرتجع المرتبط."""
    origins = defaultdict(list)
    if movement_type == "RETURN_IN" and invoice.original_invoice_id:
        for movement in StockMovement.objects.filter(
            tenant_id=invoice.tenant_id,
            reference_type__in=SALES_STOCK_REFERENCE_TYPES,
            reference_id=invoice.original_invoice_id,
        ):
            origins[movement.product_id].append(movement)
    return origins


def deliver_invoice_lines(
    invoice: SalesInvoice,
    *,
    lines,
    user=None,
    notes: str = "",
    delivery: DeliveryOrder | None = None,
    delivery_date=None,
) -> DeliveryOrder:
    """تسليم بنود فاتورة بيع للعميل (إرسالية) — خصم المخزون وقيد التكلفة للمُسلَّم فقط.

    lines: قائمة [{'line_id': int, 'quantity': Decimal, 'warehouse_id': int|None}].
    الكمية أكبر من المتبقي مرفوضة، فإعادة الإرسال لا تُكرّر الخصم. المستودع
    اختياري ويُثبَّت على الحركة والسطر (مرآة استلام الشراء).

    حصري للفواتير المرحّلة التي **لا** تخصم المخزون عند الترحيل — الفاتورة التي
    تخصمه عند الترحيل سُلّمت بالكامل لحظتها (مرآة استلام فاتورة الشراء).

    العملية ذرّية: حركات المخزون + قيد التكلفة + بنود الإرسالية معاً أو لا شيء.
    """
    if invoice.status != SalesInvoice.STATUS_POSTED:
        raise ValidationError("الفاتورة غير مرحّلة.")
    if invoice.stock_on_post:
        raise ValidationError(
            "هذه الفاتورة تخصم المخزون عند الترحيل — بنودها مسلَّمة بالفعل."
        )
    if not lines:
        raise ValidationError("حدّد البنود والكميات المراد تسليمها.")

    mv_type = _delivery_movement_type(invoice)
    is_return = invoice.invoice_kind in (
        SalesInvoice.INVOICE_KIND_SALE_RETURN,
        SalesInvoice.INVOICE_KIND_PURCHASE_RETURN,
    )

    with transaction.atomic():
        inv_lines = list(
            invoice.lines.select_related(
                "product",
                "product__category",
                "product__category__cogs_account",
                "product__category__inventory_account",
            )
        )
        products_by_id = _lock_products_for_lines(inv_lines)
        for line in inv_lines:
            line.product = products_by_id[line.product_id]
        lines_by_id = {l.id: l for l in inv_lines}

        from inventory.services import product_display_name

        delivered_now: dict[int, Decimal] = {}
        warehouse_by_line: dict[int, object] = {}
        for raw in lines:
            line_id = raw.get("line_id")
            line = lines_by_id.get(int(line_id)) if line_id is not None else None
            if not line:
                raise ValidationError(f"البند {line_id} لا ينتمي لهذه الفاتورة.")
            name = product_display_name(line.product)
            try:
                qty = Decimal(str(raw.get("quantity", 0)))
            except Exception:
                raise ValidationError(f"كمية غير صالحة للبند «{name}».")
            if qty <= 0:
                continue
            if getattr(line.product, "is_service", False):
                raise ValidationError(
                    f"البند «{name}» خدمة — لا يُسلَّم من المخزن."
                )
            ordered = Decimal(str(line.quantity or 0))
            already = Decimal(str(line.delivered_quantity or 0))
            remaining = ordered - already
            if qty > remaining:
                raise ValidationError(
                    f"البند «{name}»: الكمية المطلوب تسليمها ({qty}) "
                    f"تتجاوز المتبقي ({remaining})."
                )
            delivered_now[line.id] = delivered_now.get(line.id, Decimal("0")) + qty
            # سطر مُرسَل مرتين: الكميات تُجمع والمستودع الأخير المحدَّد هو المعتمد.
            warehouse_by_line[line.id] = (
                _resolve_delivery_warehouse(invoice.tenant_id, raw)
                or warehouse_by_line.get(line.id)
            )

        if not delivered_now:
            raise ValidationError("لا يوجد ما يُسلَّم — تحقق من الكميات.")

        if delivery is None:
            delivery = DeliveryOrder.objects.create(
                tenant=invoice.tenant,
                branch=invoice.branch,
                delivery_number=next_delivery_number(invoice.tenant_id, invoice.branch),
                delivery_date=delivery_date or invoice.invoice_date,
                invoice=invoice,
                notes=(notes or "")[:500],
            )
        elif delivery.status == DeliveryOrder.STATUS_DELIVERED:
            raise ValidationError("تم تسليم هذه الإرسالية مسبقاً.")
        elif not delivery.delivery_number:
            # إرسالية قديمة أُنشئت قبل الترقيم — تُرقَّم عند تسليمها.
            delivery.delivery_number = next_delivery_number(
                invoice.tenant_id, invoice.branch,
            )
            delivery.delivery_date = delivery.delivery_date or invoice.invoice_date
            delivery.save(update_fields=["delivery_number", "delivery_date", "updated_at"])

        costs_by_product: dict[int, Decimal] = defaultdict(Decimal)
        cogs_by_product: dict[int, Decimal] = defaultdict(Decimal)
        stock_movements = []
        origins_by_product = _return_origins_by_product(invoice, mv_type)
        for line_id, qty in delivered_now.items():
            line = lines_by_id[line_id]
            warehouse = warehouse_by_line.get(line_id)
            try:
                movement = record_stock_movement(
                    product=line.product,
                    movement_type=mv_type,
                    quantity=qty,
                    reference_type="SALE",
                    reference_id=invoice.id,
                    partner=invoice.customer,
                    movement_date=invoice.invoice_date,
                    notes=(
                        f"تسليم إرسالية {delivery.delivery_number or f'#{delivery.id}'} "
                        f"— فاتورة {invoice.invoice_number}"
                    ),
                    tenant=invoice.tenant,
                    branch=invoice.branch,
                    warehouse=warehouse,
                    restores_movement=origins_by_product.get(line.product_id) or None,
                )
            except ValidationError as e:
                raise ValidationError(f"مخزون المنتج {line.product.sku}: {e}")
            stock_movements.append(movement)
            # FIFO-137: الكلفة الفعليّة لهذا التسليم من حركته نفسها — لا من
            # `product.avg_cost` الذي حدّثته الحركة للتوّ (رقمٌ مشتقٌّ للعرض،
            # قد يستقرّ على صفر إن استُهلكت كل الطبقات المفتوحة).
            costs_by_product[line.product_id] += Decimal(str(movement.total_cost))
            cogs_by_product[line.product_id] += Decimal(str(movement.effective_cogs))
            DeliveryOrderLine.objects.create(
                tenant=invoice.tenant,
                delivery=delivery,
                invoice_line=line,
                product=line.product,
                warehouse=warehouse,
                quantity=qty,
                movement=movement,
            )
            line.delivered_quantity = (
                Decimal(str(line.delivered_quantity or 0)) + qty
            )
            line.save(update_fields=["delivered_quantity"])

        # قيد تكلفة المبيعات للكمية المسلَّمة في هذه الإرسالية وحدها.
        cogs_rows = _build_cogs_journal_line_dicts(
            invoice, inv_lines, products_by_id,
            costs_by_product=costs_by_product, cogs_by_product=cogs_by_product,
            quantities=delivered_now,
        )
        cogs_journal = None
        if cogs_rows:
            if is_return:
                for row in cogs_rows:
                    row["debit"], row["credit"] = row["credit"], row["debit"]
            cogs_journal = post_journal(
                tenant_id=invoice.tenant_id,
                transaction_date=invoice.invoice_date,
                reference_type="SALES_DELIVERY_COGS",
                reference_id=invoice.id,
                description=(
                    f"تكلفة مبيعات عند التسليم — {invoice.invoice_number} "
                    f"(إرسالية {delivery.delivery_number or f'#{delivery.id}'})"
                )[:500],
                lines_data=cogs_rows,
                currency=invoice.currency,
                exchange_rate=invoice.exchange_rate,
                user=user,
                branch_id=invoice.branch_id,
                # كل إرسالية قيد تكلفة مستقل — بلا هذا يُعاد أول قيد للإرسالية الثانية.
                idempotent=False,
            )

        delivery.status = DeliveryOrder.STATUS_DELIVERED
        from django.utils import timezone

        delivery.delivered_at = timezone.now()
        delivery.journal = cogs_journal
        delivery.save(update_fields=["status", "delivered_at", "journal", "updated_at"])

        sync_invoice_delivery_status(invoice, inv_lines)

        create_audit_log(
            tenant=invoice.tenant,
            user=user,
            action="UPDATE",
            model_name="DeliveryOrder",
            object_id=delivery.id,
            change_details=(
                f"Delivered {len(delivered_now)} line(s) for invoice "
                f"{invoice.invoice_number} → {invoice.delivery_status}"
            ),
        )

    invoice._cogs_warnings = _cogs_warnings(invoice, stock_movements)
    logger.info(
        "Sales invoice #%s delivery #%s: %d line(s), delivery_status=%s",
        invoice.id, delivery.id, len(delivered_now), invoice.delivery_status,
    )
    return delivery


def resolve_goods_delivered_unbilled_account(tenant_id: int) -> Account:
    """حساب «بضاعة مسلَّمة لم تُفوتَر» (كود 1108) — مرآة وسيط الاستلام 2106.

    يستقبل تكلفة البضاعة التي خرجت بسند تسليم مستقل قبل فوترتها، فحين تُفوتَر
    لاحقاً يُدائنه قيدُ تكلفة الفاتورة فيُصفَّر. يُنشأ تلقائياً إن لم يوجد.
    """
    acc = Account.objects.filter(tenant_id=tenant_id, code="1108").first()
    if acc:
        return acc
    parent = Account.objects.filter(tenant_id=tenant_id, code="11").first()
    acc, _ = Account.objects.get_or_create(
        tenant_id=tenant_id,
        code="1108",
        defaults={
            "name": "بضاعة مسلَّمة لم تُفوتَر",
            "account_type": "Asset",
            "parent": parent,
            "is_active": True,
        },
    )
    return acc


def create_standalone_delivery_note(
    tenant, *, partner, lines, branch=None, user=None, delivery_date=None,
    notes="", customer_ref="", delivery=None,
):
    """سند تسليم مستقل — بضاعة خرجت قبل فوترتها (مرآة سند الاستلام).

    lines: [{'product_id': int, 'quantity': Decimal, 'warehouse_id': int|None}]
    القيد: مدين «بضاعة مسلَّمة لم تُفوتَر» (1108) / دائن المخزون بمتوسط التكلفة —
    لا إيراد هنا، الإيراد يأتي مع الفاتورة لاحقاً.
    """
    import datetime
    from django.utils import timezone

    if not lines:
        raise ValidationError("حدّد المنتجات والكميات المسلَّمة.")
    if partner is None:
        raise ValidationError("حدّد العميل لسند التسليم المستقل.")

    movement_date = delivery_date or timezone.localdate()
    tenant_id = getattr(tenant, "TenantID", tenant)
    products = {
        p.id: p
        for p in Product.objects.select_for_update()
        .select_related("category", "category__inventory_account")
        .filter(
            tenant_id=tenant_id,
            pk__in=[row.get("product_id") for row in lines if row.get("product_id")],
        )
    }

    from inventory.services import product_display_name

    planned = []
    for raw in lines:
        product = products.get(int(raw.get("product_id") or 0))
        if product is None:
            raise ValidationError(f"المنتج {raw.get('product_id')} غير موجود في هذه الشركة.")
        name = product_display_name(product)
        if getattr(product, "is_service", False):
            raise ValidationError(f"المنتج «{name}» خدمة — لا يُسلَّم من المخزن.")
        try:
            qty = Decimal(str(raw.get("quantity", 0)))
        except Exception:
            raise ValidationError(f"كمية غير صالحة للمنتج «{name}».")
        if qty <= 0:
            continue
        planned.append({
            "product": product,
            "qty": qty,
            "warehouse": _resolve_delivery_warehouse(tenant_id, raw),
        })

    if not planned:
        raise ValidationError("لا يوجد ما يُسلَّم — تحقق من الكميات.")

    with transaction.atomic():
        doc = delivery
        if doc is None:
            doc = DeliveryOrder.objects.create(
                tenant=tenant,
                branch=branch,
                delivery_number=next_delivery_number(tenant_id, branch),
                delivery_date=movement_date,
                invoice=None,
                partner=partner,
                customer_ref=(customer_ref or "")[:100],
                status=DeliveryOrder.STATUS_DELIVERED,
                delivered_at=timezone.now(),
                notes=(notes or "")[:500],
            )
        else:
            doc.lines.all().delete()
            doc.delivery_date = movement_date
            doc.partner = partner
            doc.customer_ref = (customer_ref or "")[:100]
            doc.notes = (notes or "")[:500]
            doc.save(update_fields=[
                "delivery_date", "partner", "customer_ref", "notes", "updated_at",
            ])

        for p in planned:
            try:
                movement = record_stock_movement(
                    product=p["product"],
                    movement_type="OUT",
                    quantity=p["qty"],
                    reference_type="DELIVERY_NOTE",
                    reference_id=doc.id,
                    partner=partner,
                    movement_date=movement_date,
                    notes=f"سند تسليم {doc.delivery_number}",
                    tenant=tenant,
                    branch=branch,
                    warehouse=p["warehouse"],
                )
            except ValidationError as e:
                raise ValidationError(f"مخزون المنتج {p['product'].sku}: {e}")
            # FIFO-137: الكلفة الفعليّة من الحركة التي أنشأها record_stock_movement
            # للتوّ — لا `product.avg_cost` (رقمٌ مشتقٌّ للعرض قد يُحدَّثه هذا
            # الاستهلاك نفسه إلى صفر إن لم تبقَ طبقات مفتوحة). كانت تُحسب قبل
            # هذا الاستدعاء — بل قبل `transaction.atomic()` بأكملها — فتحمل
            # كلفةً قديمة قد لا تطابق ما استهلكته الحركة الفعلية.
            p["cost"] = Decimal(str(movement.total_cost))
            DeliveryOrderLine.objects.create(
                tenant=tenant,
                delivery=doc,
                invoice_line=None,
                product=p["product"],
                warehouse=p["warehouse"],
                quantity=p["qty"],
                movement=movement,
            )

        total_cost = sum((p["cost"] for p in planned), Decimal("0"))

        journal = None
        if total_cost > 0:
            ss = get_or_create_sales_settings(tenant_id)
            clearing = resolve_goods_delivered_unbilled_account(tenant_id)
            rows = []
            for p in planned:
                if p["cost"] <= 0:
                    continue
                cat = p["product"].category
                inv_id = (
                    cat.inventory_account_id
                    if cat and cat.inventory_account_id
                    else ss.default_inventory_account_id
                )
                if not inv_id:
                    raise ValidationError(
                        f"المنتج «{p['product']}»: عيّن حساب المخزون في فئة المنتج "
                        "أو حساباً افتراضياً في إعدادات المبيعات."
                    )
                rows.append({
                    "account": inv_id, "partner": None,
                    "debit": Decimal("0"), "credit": p["cost"],
                    "description": f"تخفيض مخزون — سند تسليم {doc.delivery_number}"[:500],
                })
            rows.insert(0, {
                "account": clearing.id, "partner": None,
                "debit": total_cost, "credit": Decimal("0"),
                "description": f"بضاعة مسلَّمة لم تُفوتَر — {doc.delivery_number}"[:500],
            })
            journal = post_journal(
                tenant_id=tenant_id,
                transaction_date=movement_date,
                reference_type="DELIVERY_NOTE",
                reference_id=doc.id,
                description=f"سند تسليم {doc.delivery_number} | {partner.name}"[:500],
                lines_data=rows,
                user=user,
                branch_id=branch.id if branch else None,
                idempotent=False,
            )
            doc.journal = journal
            doc.save(update_fields=["journal"])

    logger.info(
        "Standalone delivery note %s: %d line(s), cost=%s, journal=%s",
        doc.delivery_number, len(planned), total_cost, journal.id if journal else None,
    )
    return doc


def void_delivery_note(delivery: DeliveryOrder, *, user=None) -> dict:
    """يعكس أثر إرسالية بيع واحدة: حركاتها وقيدها وكمياتها المسلَّمة — دون غيرها.

    التتبّع عبر `DeliveryOrderLine.movement`، فلا تُمسّ إرساليات أخرى لنفس الفاتورة.
    """
    from accounting.models import JournalHeader
    from accounting.services import assert_dates_open_for_unpost
    from inventory.services import _recompute_product_stock, _restore_outbound_layers, _undo_layer_restorations

    with transaction.atomic():
        lines = list(delivery.lines.select_related("invoice_line", "product", "movement"))
        movement_ids = [l.movement_id for l in lines if l.movement_id]
        products = {l.product_id: l.product for l in lines if l.product_id}

        # الإلغاءُ يحذف القيدَ والحركات — تعديلٌ على الفترة كإلغاء الترحيل (THA-184).
        assert_dates_open_for_unpost(
            delivery.tenant_id,
            {l.movement.movement_date for l in lines if l.movement_id}
            | ({delivery.journal.transaction_date} if delivery.journal_id else set()),
            f"الإرسالية {delivery.delivery_number or delivery.id}",
        )

        unrestored = {}
        if movement_ids:
            # اعكس استرداد المرتجع ثم أعد استهلاك الصادر إلى طبقاته قبل الحذف،
            # كما في `reverse_stock_movements` وضمن المعاملة نفسها.
            _undo_layer_restorations(tenant_id=delivery.tenant_id, movement_ids=movement_ids)
            unrestored = _restore_outbound_layers(
                list({l.movement_id: l.movement for l in lines if l.movement_id}.values())
            )
            StockMovement.objects.filter(pk__in=movement_ids).delete()
        if delivery.journal_id:
            JournalHeader.objects.filter(pk=delivery.journal_id).delete()

        invoice = delivery.invoice
        if invoice is not None:
            for line in lines:
                if line.invoice_line_id is None:
                    continue
                inv_line = line.invoice_line
                inv_line.delivered_quantity = max(
                    Decimal("0"),
                    Decimal(str(inv_line.delivered_quantity or 0))
                    - Decimal(str(line.quantity or 0)),
                )
                inv_line.save(update_fields=["delivered_quantity"])

        number = delivery.delivery_number or f"#{delivery.id}"
        delivery.delete()

        for product in products.values():
            _recompute_product_stock(product, unrestored.get(product.pk))

        if invoice is not None:
            sync_invoice_delivery_status(invoice)

    logger.info(
        "Delivery note %s voided: %d movement(s) reversed", number, len(movement_ids),
    )
    return {"movements_reversed": len(movement_ids)}


def remaining_delivery_lines(invoice: SalesInvoice) -> list[dict]:
    """بنود الفاتورة مع (المفوتر · المسلَّم · المتبقي) — يغذّي نافذة التسليم.

    مصدر حقيقة واحد مع حارس التسليم، فلا تعرض الواجهة ما يرفضه الخادم.
    """
    from inventory.services import product_display_name

    rows: list[dict] = []
    for line in invoice.lines.select_related("product"):
        if getattr(line.product, "is_service", False):
            continue
        ordered = Decimal(str(line.quantity or 0))
        delivered = Decimal(str(line.delivered_quantity or 0))
        rows.append({
            "line_id": line.id,
            "product": line.product_id,
            "product_name": product_display_name(line.product),
            "quantity": ordered,
            "delivered_quantity": delivered,
            "remaining_quantity": max(Decimal("0"), ordered - delivered),
        })
    return rows


def deliver_delivery_order(delivery: DeliveryOrder, *, user=None) -> DeliveryOrder:
    """تسليم إرسالية قائمة بكامل المتبقي من بنود فاتورتها (المسار القديم).

    يُفوِّض لـ`deliver_invoice_lines` كي لا يوجد منطق تسليم مكرّر.
    """
    inv = delivery.invoice
    if delivery.status == DeliveryOrder.STATUS_DELIVERED:
        raise ValidationError("تم التسليم مسبقاً.")
    lines = [
        {"line_id": r["line_id"], "quantity": r["remaining_quantity"]}
        for r in remaining_delivery_lines(inv)
        if r["remaining_quantity"] > 0
    ]
    return deliver_invoice_lines(inv, lines=lines, user=user, delivery=delivery)
