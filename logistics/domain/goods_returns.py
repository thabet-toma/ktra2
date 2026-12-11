"""خدمة مرتجع الإرسالية (GRR — PRET-M2): إنشاء، ترحيل، وإلغاء.

مرتجع الإرسالية يعكس استلام البضاعة للمخزن (RETURN_OUT) ويُعيد فتح وسيط
الاستلام 2110 بتكلفة التسوية دون المساس بفاتورة الشراء أو بذمّة المورد (AP).
كل فرقٍ بين كلفة الطبقات المستهلكة وقيمة 2110 يذهب إلى حساب الفروقات.
"""
from __future__ import annotations

import logging
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from accounting.services import (
    assert_dates_open_for_unpost,
    post_journal,
    unpost_document,
    validate_fiscal_period,
)
from inventory.models import Product, ProductSerial, StockMovement, Warehouse
from inventory.serials import (
    assert_receipt_without_serials_allowed,
    normalize_serials,
    product_tracks_serials,
    restock_goods_return_serials,
    return_goods_serials,
    whole_units,
)
from inventory.services import (
    INBOUND_TYPES,
    product_display_name,
    record_stock_movement,
)
from logistics.models import (
    GoodsReceipt,
    GoodsReceiptLine,
    GoodsReturn,
    GoodsReturnLine,
    PurchaseInvoice,
    PurchaseInvoiceItem,
)
from logistics.services import DEC, QTY, _find_default_warehouse, _fmt_qty

logger = logging.getLogger(__name__)


def _item_net_unit_price_base(invoice: PurchaseInvoice, item: PurchaseInvoiceItem) -> Decimal:
    """صافي سعر الوحدة بالعملة الأساسية (احتياطي عندما لا يوجد توزيع وسيط 2110)."""
    qty = Decimal(str(item.quantity or 0))
    if qty <= 0:
        return Decimal('0')
    line_total = Decimal(str(item.total_price if item.total_price is not None else qty * Decimal(str(item.unit_price or 0))))
    subtotal = Decimal(str(invoice.subtotal or 0))
    discount = Decimal(str(invoice.discount_amount or 0))
    if subtotal > 0 and discount > 0:
        line_total = line_total - (line_total / subtotal * discount)
    rate = Decimal(str(invoice.exchange_rate or 1))
    return (line_total * rate / qty) if line_total > 0 else Decimal('0')


def _warehouse_product_balances(
    tenant_id: int, product_ids: list[int], warehouse_ids: list[int],
) -> dict[tuple[int, int], Decimal]:
    """أرصدة (منتج، مستودع) من جدول `StockMovement`.

    الحركات القديمة بلا مستودع (`warehouse_id` NULL) تُعدّ في رصيد **المستودع الافتراضي
    للشركة** وحده، إن كان ضمن `warehouse_ids`؛ وإن لم يكن للشركة مستودعٌ نشط فلا تُعدّ
    في أي مستودع.
    """
    if not product_ids or not warehouse_ids:
        return {}
    default_wh = _find_default_warehouse(tenant_id)
    default_wh_id = default_wh.pk if default_wh is not None and default_wh.pk in warehouse_ids else None
    scope = Q(warehouse_id__in=warehouse_ids)
    if default_wh_id is not None:
        scope |= Q(warehouse_id__isnull=True)
    rows = (
        StockMovement.objects.filter(
            scope, tenant_id=tenant_id, product_id__in=product_ids,
        )
        .values('product_id', 'warehouse_id', 'movement_type')
        .annotate(total=Sum('quantity'))
    )
    balances: dict[tuple[int, int], Decimal] = {}
    null_products: set[int] = set()
    for row in rows:
        wh_id = row['warehouse_id']
        if wh_id is None:
            wh_id = default_wh_id
            null_products.add(row['product_id'])
        key = (row['product_id'], wh_id)
        qty = Decimal(str(row['total'] or 0))
        sign = Decimal('1') if row['movement_type'] in INBOUND_TYPES else Decimal('-1')
        balances[key] = balances.get(key, Decimal('0')) + (sign * qty)
    if null_products:
        logger.debug(
            "GRR stock check: NULL-warehouse movements counted in default warehouse "
            "tenant=%s default_wh=%s products=%s",
            tenant_id, default_wh_id, len(null_products),
        )
    return {k: v.quantize(QTY) for k, v in balances.items()}


def _receipt_ids_for(goods_return: GoodsReturn) -> list[int]:
    """معرّفات إرساليات المرتجع (رأسه وأسطره) لقفلها في الترحيل والإلغاء."""
    line_receipt_ids = list(
        GoodsReturnLine.objects.filter(
            tenant_id=goods_return.tenant_id, goods_return_id=goods_return.pk,
        )
        .exclude(receipt_line__isnull=True)
        .values_list('receipt_line__receipt_id', flat=True)
    )
    return ([goods_return.receipt_id] if goods_return.receipt_id else []) + line_receipt_ids


def _lock_grr_context(
    *,
    tenant_id: int,
    invoice_id: int | None = None,
    goods_return_id: int | None = None,
    receipt_ids: list[int] | tuple[int, ...] = (),
):
    """أقفال §10.1.3 بالترتيب الثابت: الفاتورة ← بنودها بالـid ← المرتجع ← الإرساليات."""
    invoice = None
    items_by_id: dict[int, PurchaseInvoiceItem] = {}
    if invoice_id is not None:
        invoice = (
            PurchaseInvoice.objects.select_for_update()
            .select_related('partner', 'tenant')
            .filter(pk=invoice_id, tenant_id=tenant_id)
            .first()
        )
        items_by_id = {
            it.id: it
            for it in PurchaseInvoiceItem.objects.select_for_update()
            .select_related('product')
            .filter(invoice_id=invoice_id, invoice__tenant_id=tenant_id)
            .order_by('id')
        }

    gr = None
    if goods_return_id is not None:
        gr = (
            GoodsReturn.objects.select_for_update()
            .select_related('tenant', 'branch', 'partner', 'invoice', 'receipt')
            .filter(pk=goods_return_id, tenant_id=tenant_id)
            .first()
        )

    clean_receipt_ids = sorted({int(rid) for rid in receipt_ids if rid is not None})
    receipts_by_id: dict[int, GoodsReceipt] = {}
    if clean_receipt_ids:
        receipts_by_id = {
            r.id: r
            for r in GoodsReceipt.objects.select_for_update()
            .filter(pk__in=clean_receipt_ids, tenant_id=tenant_id)
            .order_by('id')
        }
    return invoice, items_by_id, gr, receipts_by_id


def _posted_returned_by_receipt_line(
    receipt_line_ids: list[int], *, tenant_id: int,
) -> dict[int, Decimal]:
    if not receipt_line_ids:
        return {}
    rows = (
        GoodsReturnLine.objects.filter(
            tenant_id=tenant_id,
            receipt_line_id__in=receipt_line_ids,
            goods_return__status=GoodsReturn.STATUS_POSTED,
        )
        .values('receipt_line_id')
        .annotate(total=Sum('quantity'))
    )
    return {
        row['receipt_line_id']: Decimal(str(row['total'] or 0)).quantize(QTY)
        for row in rows
    }


def _receipt_line_caps(
    receipt_line_ids: list[int], *, tenant_id: int,
) -> dict[int, dict]:
    """الأرقام الخام التي يبني عليها حارس الترحيل وعرض الـAPI.

    تعيد لكل معرّف سطر: `returned` (المرتجع إرسالياً المرحّل عليه)،
    و`line_available` (كمية السطر − `returned`)، و`received` (R الحالية لبند
    الفاتورة إن ارتبط السطر ببند، وإلا `None`).
    """
    ids = sorted({int(rid) for rid in receipt_line_ids if rid is not None})
    if not ids:
        return {}
    returned_by_id = _posted_returned_by_receipt_line(ids, tenant_id=tenant_id)
    rows = (
        GoodsReceiptLine.objects.filter(tenant_id=tenant_id, pk__in=ids)
        .values('id', 'quantity', 'item_id', 'item__received_quantity')
    )
    caps: dict[int, dict] = {}
    for row in rows:
        quantity = Decimal(str(row['quantity'] or 0)).quantize(QTY)
        returned = returned_by_id.get(row['id'], Decimal('0')).quantize(QTY)
        caps[row['id']] = {
            'returned': returned,
            'line_available': (quantity - returned).quantize(QTY),
            'received': (
                Decimal(str(row['item__received_quantity'] or 0)).quantize(QTY)
                if row['item_id'] is not None else None
            ),
        }
    return caps


def returnable_by_receipt_line(
    receipt_line_ids: list[int], *, tenant_id: int,
) -> dict[int, tuple[Decimal, Decimal]]:
    """سقف الإرجاع **لكل سطر وحده** الآن: (المرتجع إرسالياً المرحّل، المتاح).

    المتاح = min(كمية السطر − المرتجع إرسالياً المرحّل عليه، R الحالية لبند
    الفاتورة) مقصوصاً عند صفر. ليس مطابقاً تماماً لحارس الترحيل: الحارس يفحص R
    **مجموعاً لكل بند** على أسطر المرتجع كلها، فلا تُجمع قيم أسطرٍ متعددة لبندٍ
    واحد. ورصيد المستودع والأرقام التسلسلية غير محسوبين هنا ويُفحصان عند
    الترحيل، فقد يردّ الترحيل 400 رغم القيمة المعروضة.
    """
    caps = _receipt_line_caps(receipt_line_ids, tenant_id=tenant_id)
    zero = Decimal('0').quantize(QTY)
    out: dict[int, tuple[Decimal, Decimal]] = {}
    for rl_id, cap in caps.items():
        available = cap['line_available']
        if cap['received'] is not None:
            available = min(available, cap['received'])
        out[rl_id] = (cap['returned'], available if available > 0 else zero)
    return out


def _validate_grr_quantities(
    *,
    tenant_id: int,
    gr_id_for_log: int | str,
    planned_lines: list[dict],
    items_by_id: dict[int, PurchaseInvoiceItem],
) -> None:
    """يتحقّق بعد القفل من سقف كل سطر إرسالية (المستلم − المرتجع إرسالياً) ومن R >= qty.

    لا يحسب أرصدة المستودعات: فحص «الرصيد غير كافٍ في المستودع X» مضمَّن في
    `_post_goods_return_core` وهو مصدر تلك الرسالة الوحيد.
    """
    rl_ids = [p['receipt_line'].id for p in planned_lines]
    caps_by_rl = _receipt_line_caps(rl_ids, tenant_id=tenant_id)

    req_by_rl: dict[int, Decimal] = {}
    req_by_item: dict[int, Decimal] = {}
    for p in planned_lines:
        rl = p['receipt_line']
        qty = p['quantity']
        req_by_rl[rl.id] = req_by_rl.get(rl.id, Decimal('0')) + qty
        if p['item'] is not None:
            item_id = p['item'].id
            req_by_item[item_id] = req_by_item.get(item_id, Decimal('0')) + qty

    for p in planned_lines:
        rl = p['receipt_line']
        avail_rl = caps_by_rl[rl.id]['line_available']
        req_rl = req_by_rl[rl.id]
        if req_rl > avail_rl:
            logger.warning(
                "GRR guard rejected (receipt line cap): GOODS_RETURN:%s receipt_line=%s req=%s avail=%s",
                gr_id_for_log, rl.id, req_rl, avail_rl,
            )
            raise ValidationError(
                f"الكمية المرتجعة ({_fmt_qty(req_rl)}) للبند «{product_display_name(rl.product)}» "
                f"تتجاوز المتاح من سطر الإرسالية ({_fmt_qty(avail_rl)})."
            )

    for item_id, req_qty in req_by_item.items():
        item = items_by_id.get(item_id)
        if item is None:
            logger.warning(
                "GRR guard rejected (missing invoice item): GOODS_RETURN:%s item=%s",
                gr_id_for_log, item_id,
            )
            raise ValidationError(f"بند الفاتورة #{item_id} غير موجود.")
        r_qty = Decimal(str(item.received_quantity or 0)).quantize(QTY)
        if req_qty > r_qty:
            logger.warning(
                "GRR guard rejected (exceeds received R): GOODS_RETURN:%s item=%s req=%s r=%s",
                gr_id_for_log, item_id, req_qty, r_qty,
            )
            raise ValidationError(
                f"البند «{item.name}»: الكمية المرتجعة ({_fmt_qty(req_qty)}) "
                f"تتجاوز الكمية المستلمة الصافية ({_fmt_qty(r_qty)})."
            )


def _holder_document(serial: ProductSerial) -> str:
    """المستند الذي يحتجز الرقم التسلسلي حالياً (فاتورته) لرسالة الرفض."""
    item = serial.purchase_item
    if item is not None and item.invoice_id and item.invoice is not None:
        return f"الفاتورة {item.invoice.invoice_number}"
    return "إرسالية لاحقة"


def _assert_grr_serials_voidable(gr: GoodsReturn, gr_lines: list[GoodsReturnLine]) -> None:
    """يمنع إلغاء المرتجع إن لم تعد وحداته التسلسلية «مُعادة حالياً» بسطره هو (G2).

    «مُعادة حالياً» = حالتها `returned_supplier` ومرتبطة بسطر هذا المرتجع. أيّ وحدة
    مرتبطة به أو مدرجة في `serials` سطره يجب أن تحقّق ذلك، وإلا انفصلت الكمية
    (التي يستعيدها `unpost_document`) عن الأرقام (التي تستعيدها `restock_goods_return_serials`).
    """
    for ln in gr_lines:
        if not product_tracks_serials(ln.product):
            continue
        linked = list(
            ProductSerial.objects.filter(
                tenant_id=gr.tenant_id, returned_by_grr_line_id=ln.id,
            ).select_related('purchase_item__invoice')
        )
        for s in linked:
            if s.status != ProductSerial.STATUS_RETURNED_SUPPLIER:
                raise ValidationError(
                    f"الرقم التسلسلي {s.serial} أُعيد استلامه في {_holder_document(s)}؛ "
                    f"ألغِ ذلك الاستلام أولاً."
                )
        linked_names = {s.serial for s in linked}
        listed = [sn for sn in (ln.serials or []) if sn not in linked_names]
        if not listed:
            continue
        found = {
            s.serial: s
            for s in ProductSerial.objects.filter(
                tenant_id=gr.tenant_id, product_id=ln.product_id, serial__in=listed,
            ).select_related('returned_by_grr_line__goods_return', 'purchase_item__invoice')
        }
        for sn in listed:
            s = found.get(sn)
            if s is None:
                raise ValidationError(
                    f"الرقم التسلسلي {sn} لم يعد مسجّلاً؛ لا يمكن إلغاء مرتجع الإرسالية."
                )
            other = s.returned_by_grr_line
            if s.status == ProductSerial.STATUS_RETURNED_SUPPLIER and other is not None:
                raise ValidationError(
                    f"الرقم التسلسلي {sn} أُعيد إلى المورّد بمرتجع آخر "
                    f"({other.goods_return.return_number})؛ ألغِ ذلك المرتجع أولاً."
                )
            raise ValidationError(
                f"الرقم التسلسلي {sn} لم يعد مرتبطاً بهذا المرتجع "
                f"(حالته الحالية: {s.get_status_display()})؛ راجع حالته أولاً."
            )


def _latest_replacement_line(gr: GoodsReturn, item_id: int):
    """أحدث سطر إرساليةٍ قائمة استُلم بديلاً لمرتجع (replacement_quantity > 0) لهذا البند."""
    return (
        GoodsReceiptLine.objects.filter(
            tenant_id=gr.tenant_id, item_id=item_id, replacement_quantity__gt=0,
        )
        .select_related('receipt')
        .order_by('-receipt__receipt_date', '-receipt_id')
        .first()
    )


def _void_blocked_message(
    gr: GoodsReturn, item_id: int, *, q: Decimal, r: Decimal, c: Decimal, add_qty: Decimal,
) -> str:
    """رسالة رفض الإلغاء حين R + qty + C > Q: استلامٌ بديل أم مرتجع فاتورة؟ (G7)."""
    # أسطر الإرساليات القائمة وحدها: إلغاء الإرسالية يحذفها بأسطرها (CASCADE)، فلا
    # يبقى في المجموع بديلٌ أُلغي.
    rep_total = Decimal(str(
        GoodsReceiptLine.objects.filter(tenant_id=gr.tenant_id, item_id=item_id)
        .aggregate(total=Sum('replacement_quantity'))['total'] or 0
    ))

    def replacement_message() -> str:
        # بديلٌ قائم: تُسمّى أحدث إرسالية بديلة بعينها لا أحدث إرسالية عادية بعدها.
        if rep_total > 0:
            latest, kind = _latest_replacement_line(gr, item_id), 'البديلة'
        else:
            latest = (
                GoodsReceiptLine.objects.filter(tenant_id=gr.tenant_id, item_id=item_id)
                .exclude(receipt_id=gr.receipt_id)
                .select_related('receipt')
                .order_by('-receipt__receipt_date', '-receipt_id')
                .first()
            )
            kind = 'اللاحقة'
        if latest is None:
            return "ألغِ إرسالية الاستلام اللاحقة أولاً."
        return f"ألغِ إرسالية الاستلام {kind} {latest.receipt.receipt_number} أولاً."

    if c == 0:
        return replacement_message()
    if rep_total > 0 and (r - rep_total) + add_qty + c <= q:
        return replacement_message()
    return "ألغِ مرتجع الفاتورة أولاً."


def create_goods_return(
    tenant,
    *,
    lines: list[dict],
    invoice: PurchaseInvoice | None = None,
    receipt: GoodsReceipt | None = None,
    return_date=None,
    branch=None,
    notes: str = '',
    user=None,
) -> GoodsReturn:
    """يُنشئ مرتجع إرسالية بحالة مسوّدة (draft) — لا يمسّ المخزون ولا القيود.

    `invoice` و`receipt` كائنان لا معرّفان. إرسالية بلا فاتورة (سند استلام مستقل)
    مسموحة: المرتجع حينئذٍ بلا فاتورة ولا أرقام تسلسلية صريحة.
    """
    from logistics.services import next_goods_return_number

    if not lines or not isinstance(lines, list):
        raise ValidationError("حدّد بنداً واحداً على الأقل لمرتجع الإرسالية.")

    tenant_id = getattr(tenant, 'TenantID', tenant)

    raw_rl_ids: list[int] = []
    for row in lines:
        rl_ref = row.get('receipt_line')
        rl_id = getattr(rl_ref, 'id', rl_ref)
        if not rl_id:
            raise ValidationError("كل سطر في مرتجع الإرسالية يجب أن يشير إلى سطر إرسالية.")
        raw_rl_ids.append(int(rl_id))

    rls_by_id = {
        rl.id: rl
        for rl in GoodsReceiptLine.objects.select_related(
            'receipt', 'receipt__invoice', 'item', 'product', 'warehouse',
        ).filter(tenant_id=tenant_id, pk__in=raw_rl_ids)
    }
    if len(rls_by_id) != len(set(raw_rl_ids)):
        raise ValidationError("سطر الإرسالية المحدد غير موجود لهذه الشركة.")

    receipt_ids = {rls_by_id[rl_id].receipt_id for rl_id in raw_rl_ids}
    if len(receipt_ids) != 1:
        raise ValidationError("يجب أن تنتمي كل أسطر مرتجع الإرسالية إلى إرسالية واحدة.")
    inferred_receipt = rls_by_id[raw_rl_ids[0]].receipt

    if receipt is not None:
        if receipt.id != inferred_receipt.id:
            raise ValidationError("أسطر مرتجع الإرسالية لا تنتمي إلى الإرسالية المحددة.")
        if inferred_receipt.tenant_id != tenant_id:
            raise ValidationError("الإرسالية المحددة لا تتبع هذه الشركة.")
    resolved_receipt = inferred_receipt

    standalone = not resolved_receipt.invoice_id
    resolved_invoice = None
    if standalone:
        if invoice is not None:
            raise ValidationError("الإرسالية سند استلام مستقل ولا ترتبط بفاتورة شراء.")
        if any(row.get('serials') for row in lines):
            raise ValidationError(
                "سند الاستلام المستقل لا يدعم الأرقام التسلسلية الصريحة؛ "
                "تُسجَّل الأرقام التسلسلية عند ربط الفاتورة."
            )
    else:
        resolved_invoice = resolved_receipt.invoice
        if invoice is not None:
            if invoice.id != resolved_invoice.id or resolved_invoice.tenant_id != tenant_id:
                raise ValidationError("الإرسالية لا تتبع فاتورة الشراء المحددة.")
        if resolved_invoice.is_return:
            raise ValidationError("لا يمكن إنشاء مرتجع إرسالية لمستند مرتجع.")
        if not resolved_invoice.is_posted:
            raise ValidationError("يجب أن تكون فاتورة الشراء مرحّلة قبل إنشاء مرتجع إرسالية.")

    parsed_lines: list[dict] = []
    for row in lines:
        rl_ref = row.get('receipt_line')
        rl_id = getattr(rl_ref, 'id', rl_ref)
        rl = rls_by_id[int(rl_id)]
        try:
            qty = Decimal(str(row.get('quantity', 0)))
        except (InvalidOperation, ValueError, TypeError):
            raise ValidationError(f"كمية غير صالحة للبند «{product_display_name(rl.product)}».")
        if not qty.is_finite():
            raise ValidationError(f"كمية غير صالحة للبند «{product_display_name(rl.product)}».")
        if qty <= 0:
            raise ValidationError(f"الكمية يجب أن تكون أكبر من صفر للبند «{product_display_name(rl.product)}».")

        wh_ref = row.get('warehouse')
        if wh_ref is None and 'warehouse_id' in row:
            wh_ref = row.get('warehouse_id')
        if wh_ref is not None:
            wh_id = getattr(wh_ref, 'id', wh_ref)
            wh = Warehouse.objects.filter(pk=wh_id, tenant_id=tenant_id).first()
            if wh is None:
                raise ValidationError("المستودع المحدد غير موجود لهذه الشركة.")
        else:
            wh = rl.warehouse
        if wh is None:
            raise ValidationError(f"حدّد المستودع للبند «{product_display_name(rl.product)}».")

        raw_serials = row.get('serials')
        serials: list[str] = []
        if raw_serials:
            label = product_display_name(rl.product)
            if not product_tracks_serials(rl.product):
                raise ValidationError(
                    f"البند «{label}» غير مُتتبَّع بالأرقام التسلسلية؛ "
                    f"لا يمكن تحديد أرقام تسلسلية له."
                )
            serials = normalize_serials(raw_serials, label=label)
            units = whole_units(qty, label=label)
            if len(serials) != units:
                raise ValidationError(
                    f"البند «{label}»: عدد الأرقام التسلسلية ({len(serials)}) "
                    f"لا يطابق الكمية ({units})."
                )

        parsed_lines.append({
            'receipt_line': rl,
            'item': rl.item,
            'product': rl.product,
            'warehouse': wh,
            'quantity': qty.quantize(QTY),
            'serials': serials,
        })

    if standalone:
        assert_receipt_without_serials_allowed(tenant_id, [p['product'] for p in parsed_lines])

    effective_date = return_date or timezone.localdate()
    user_obj = user if getattr(user, 'is_authenticated', False) else None

    with transaction.atomic():
        locked_inv, items_by_id, _gr, _receipts = _lock_grr_context(
            tenant_id=tenant_id,
            invoice_id=resolved_invoice.id if resolved_invoice is not None else None,
            receipt_ids=[resolved_receipt.id],
        )
        # إعادة قراءة البنود بعد القفل
        for p in parsed_lines:
            if p['item'] is not None:
                p['item'] = items_by_id.get(p['item'].id)

        _validate_grr_quantities(
            tenant_id=tenant_id,
            gr_id_for_log='new',
            planned_lines=parsed_lines,
            items_by_id=items_by_id,
        )

        return_number = next_goods_return_number(tenant_id, branch)
        gr = GoodsReturn.objects.create(
            tenant_id=tenant_id,
            branch=branch,
            return_number=return_number,
            return_date=effective_date,
            partner=locked_inv.partner if locked_inv is not None else resolved_receipt.partner,
            invoice=locked_inv,
            receipt=resolved_receipt,
            status=GoodsReturn.STATUS_DRAFT,
            notes=(notes or '')[:500],
            created_by=user_obj,
        )
        for p in parsed_lines:
            GoodsReturnLine.objects.create(
                tenant_id=tenant_id,
                goods_return=gr,
                receipt_line=p['receipt_line'],
                item=p['item'],
                product=p['product'],
                warehouse=p['warehouse'],
                quantity=p['quantity'],
                serials=p['serials'],
            )
    return gr


def _post_goods_return_core(
    goods_return: GoodsReturn,
    *,
    user=None,
    invoice: PurchaseInvoice | None = None,
    items_by_id: dict[int, PurchaseInvoiceItem] | None = None,
    allow_without_receipt_line: bool = False,
    clearing_unit_cost_overrides: dict[int, Decimal] | None = None,
) -> GoodsReturn:
    """جوهر ترحيل مرتجع الإرسالية (مشترك بين المسار العام والآلي).

    عند تمرير `invoice` و`items_by_id` المقفلَين مسبقاً من مسار الفاتورة،
    لا يُعاد قفلهما حفاظاً على ترتيب أقفال §10.1.3.
    """
    from logistics.services import (
        _resolve_gr_ir_account,
        _resolve_inventory_account,
        _resolve_price_variance_account_id,
        goods_clearing_unit_costs,
        open_goods_clearing,
        refresh_purchase_receipt_status,
    )

    with transaction.atomic():
        already_locked_invoice = invoice is not None or items_by_id is not None
        locked_inv, locked_items, gr, receipts_by_id = _lock_grr_context(
            tenant_id=goods_return.tenant_id,
            invoice_id=(None if already_locked_invoice else goods_return.invoice_id),
            goods_return_id=goods_return.pk,
            receipt_ids=_receipt_ids_for(goods_return),
        )
        if not already_locked_invoice:
            invoice = locked_inv
            items_by_id = locked_items
        elif items_by_id is None:
            items_by_id = {}
        if gr is None:
            raise ValidationError("مرتجع الإرسالية غير موجود.")
        standalone = gr.invoice_id is None
        is_free_auto = standalone and allow_without_receipt_line and gr.auto_created_by_id is not None

        if gr.status != GoodsReturn.STATUS_DRAFT:
            logger.warning(
                "GRR post rejected (non-draft): GOODS_RETURN:%s status=%s",
                gr.id, gr.status,
            )
            raise ValidationError("لا يمكن ترحيل مرتجع إرسالية غير مسودة.")

        gr_lines = list(
            gr.lines.select_related('receipt_line', 'item', 'product', 'warehouse')
            .order_by('id')
        )
        if not gr_lines:
            logger.warning("GRR post rejected (no lines): GOODS_RETURN:%s", gr.id)
            raise ValidationError("لا توجد بنود في مرتجع الإرسالية.")

        if standalone:
            if any(
                (receipts_by_id.get(ln.receipt_line.receipt_id) is None
                 or receipts_by_id[ln.receipt_line.receipt_id].invoice_id is not None)
                for ln in gr_lines if ln.receipt_line_id is not None
            ):
                logger.warning("GRR post rejected (receipt not standalone): GOODS_RETURN:%s", gr.id)
                raise ValidationError("أسطر المرتجع لا تتبع سند استلام مستقل.")
        elif invoice is None or invoice.is_return or not invoice.is_posted:
            logger.warning("GRR post rejected (invalid invoice): GOODS_RETURN:%s", gr.id)
            raise ValidationError("فاتورة الشراء المرتبطة غير صالحة أو غير مرحّلة.")

        try:
            validate_fiscal_period(gr.tenant_id, gr.return_date)
        except ValidationError:
            logger.warning("GRR post rejected (closed period): GOODS_RETURN:%s", gr.id)
            raise

        planned = []
        for ln in gr_lines:
            if ln.receipt_line_id is None and not is_free_auto:
                logger.warning("GRR post rejected (missing receipt_line): GOODS_RETURN:%s", gr.id)
                raise ValidationError("كل سطر في مرتجع الإرسالية يجب أن يرتبط بسطر إرسالية.")
            if ln.warehouse_id is None:
                logger.warning("GRR post rejected (missing warehouse): GOODS_RETURN:%s", gr.id)
                raise ValidationError(f"حدّد المستودع للبند «{product_display_name(ln.product)}».")
            planned.append({
                'line': ln,
                'receipt_line': ln.receipt_line,
                'item': items_by_id.get(ln.item_id) if ln.item_id else None,
                'product': ln.product,
                'warehouse': ln.warehouse,
                'quantity': Decimal(str(ln.quantity or 0)).quantize(QTY),
            })

        if standalone and not is_free_auto:
            assert_receipt_without_serials_allowed(gr.tenant_id, [p['product'] for p in planned])

        receipt_planned = [p for p in planned if p['receipt_line'] is not None]
        if receipt_planned:
            _validate_grr_quantities(
                tenant_id=gr.tenant_id,
                gr_id_for_log=gr.id,
                planned_lines=receipt_planned,
                items_by_id=items_by_id,
            )

        # فحص رصيد المستودع قبل الصرف (حالة 10)
        prod_ids = sorted({p['product'].id for p in planned})
        locked_products = {
            prod.id: prod
            for prod in Product.objects.select_for_update()
            .filter(tenant_id=gr.tenant_id, pk__in=prod_ids)
            .order_by('pk')
        }
        req_by_prod_wh: dict[tuple[int, int], Decimal] = {}
        wh_map: dict[int, Warehouse] = {}
        for p in planned:
            key = (p['product'].id, p['warehouse'].id)
            req_by_prod_wh[key] = req_by_prod_wh.get(key, Decimal('0')) + p['quantity']
            wh_map[p['warehouse'].id] = p['warehouse']

        wh_balances = _warehouse_product_balances(
            gr.tenant_id, prod_ids, sorted(wh_map.keys()),
        )
        for (pid, wh_id), req_qty in req_by_prod_wh.items():
            prod = locked_products[pid]
            wh = wh_map[wh_id]
            wh_avail = wh_balances.get((pid, wh_id), Decimal('0').quantize(QTY))
            prod_avail = Decimal(str(prod.quantity_on_hand or 0)).quantize(QTY)
            avail = min(wh_avail, prod_avail)
            if avail < req_qty:
                logger.warning(
                    "GRR post rejected (insufficient stock): GOODS_RETURN:%s product=%s wh=%s",
                    gr.id, pid, wh_id,
                )
                raise ValidationError(
                    f"لا يمكن إرجاع {_fmt_qty(req_qty)} من المنتج «{product_display_name(prod)}» "
                    f"من مستودع «{wh.name}» — الرصيد المتاح في المستودع: {_fmt_qty(avail)}."
                )

        # الأرقام التسلسلية: التحقق + التوسيم بـ returned_supplier (حالة 11)
        try:
            return_goods_serials(tenant_id=gr.tenant_id, lines=gr_lines)
        except ValidationError:
            logger.warning("GRR post rejected (serial guard): GOODS_RETURN:%s", gr.id)
            raise

        # تكلفة وسيط الاستلام (2110) لكل بند؛ سند الاستلام المستقل بلا فاتورة فتكلفته سعر سطره
        if standalone:
            gr_ir_account, gr_ir_total, clearing_costs = None, Decimal('0'), {}
        else:
            gr_ir_account, gr_ir_total, _open = open_goods_clearing(invoice)
            clearing_costs = (
                goods_clearing_unit_costs(invoice, gr_ir_total)
                if (gr_ir_account is not None and gr_ir_total > 0)
                else {}
            )

        total_clearing = Decimal('0')
        total_inventory_cost = Decimal('0')
        item_decrements: dict[int, Decimal] = {}

        for p in planned:
            ln = p['line']
            qty = p['quantity']
            item = p['item']
            wh = p['warehouse']

            if clearing_unit_cost_overrides and ln.id in clearing_unit_cost_overrides:
                unit_clearing = clearing_unit_cost_overrides[ln.id]
            elif item is not None and item.id in clearing_costs:
                unit_clearing = clearing_costs[item.id][0]
            elif item is not None and gr_ir_total <= 0:
                unit_clearing = _item_net_unit_price_base(invoice, item)
            elif ln.receipt_line is not None:
                unit_clearing = Decimal(str(ln.receipt_line.unit_price or 0))
            else:
                unit_clearing = Decimal(str(ln.clearing_unit_cost or 0))
            # تُقرَّب مرةً واحدة: مدين 2110 و`clearing_unit_cost` المخزّنة قيمةٌ واحدة، فيعيد
            # الاستلام البديل بناء مدين 2110 من المخزَّن بلا قرشٍ زائد أو ناقص. أمّا دائن المخزون
            # (1104) فتكلفة طبقات حركة RETURN_OUT المستهلكة، والفرق بينهما لحساب الفروقات.
            unit_clearing = Decimal(str(unit_clearing)).quantize(QTY, rounding=ROUND_HALF_UP)

            line_clearing = (qty * unit_clearing).quantize(DEC, rounding=ROUND_HALF_UP)
            total_clearing += line_clearing

            mv = record_stock_movement(
                product=locked_products[p['product'].id],
                movement_type='RETURN_OUT',
                quantity=qty,
                unit_cost=unit_clearing,
                reference_type='GOODS_RETURN',
                reference_id=gr.id,
                partner=gr.partner or (invoice.partner if invoice is not None else None),
                movement_date=gr.return_date,
                notes=f"مرتجع إرسالية {gr.return_number} | مستودع {wh.name}",
                tenant=gr.tenant,
                branch=gr.branch,
                warehouse=wh,
            )

            ln.clearing_unit_cost = unit_clearing
            ln.movement = mv
            ln.save(update_fields=['clearing_unit_cost', 'movement'])

            total_inventory_cost += Decimal(str(mv.total_cost or 0))
            if item is not None:
                item_decrements[item.id] = item_decrements.get(item.id, Decimal('0')) + qty

        clearing_amt = total_clearing.quantize(DEC, rounding=ROUND_HALF_UP)
        inv_amt = total_inventory_cost.quantize(DEC, rounding=ROUND_HALF_UP)
        variance = (inv_amt - clearing_amt).quantize(DEC, rounding=ROUND_HALF_UP)

        journal = None
        if clearing_amt > 0 or inv_amt > 0:
            gr_ir_acc = gr_ir_account or _resolve_gr_ir_account(gr.tenant)
            inv_acc = _resolve_inventory_account(gr.tenant)
            lines_data: list[dict] = []
            if clearing_amt > 0:
                lines_data.append({
                    'account': gr_ir_acc.id,
                    'debit': clearing_amt,
                    'credit': Decimal('0'),
                    'partner': None,
                    'description': f"عكس وسيط الاستلام — {gr.return_number}"[:500],
                })
            var_acc_id = None
            if variance != 0:
                var_acc_id = _resolve_price_variance_account_id(gr.tenant)
            if variance > 0:
                lines_data.append({
                    'account': var_acc_id,
                    'debit': variance,
                    'credit': Decimal('0'),
                    'partner': None,
                    'description': f"فرق تكلفة مرتجع إرسالية — {gr.return_number}"[:500],
                })
            if inv_amt > 0:
                lines_data.append({
                    'account': inv_acc.id,
                    'debit': Decimal('0'),
                    'credit': inv_amt,
                    'partner': None,
                    'description': f"مخزون مرتجع للمورد — {gr.return_number}"[:500],
                })
            if variance < 0:
                lines_data.append({
                    'account': var_acc_id,
                    'debit': Decimal('0'),
                    'credit': -variance,
                    'partner': None,
                    'description': f"فرق تكلفة مرتجع إرسالية — {gr.return_number}"[:500],
                })

            if gr.partner_id:
                partner_name = gr.partner.name
            elif invoice is not None and invoice.partner_id:
                partner_name = invoice.partner.name
            else:
                partner_name = ''
            user_obj = user if getattr(user, 'is_authenticated', False) else None
            journal = post_journal(
                tenant_id=gr.tenant_id,
                transaction_date=gr.return_date,
                reference_type='GOODS_RETURN',
                reference_id=gr.id,
                description=f"مرتجع إرسالية {gr.return_number} | {partner_name}"[:500],
                lines_data=lines_data,
                branch_id=gr.branch_id,
                user=user_obj,
                idempotent=True,
            )

        for item_id, dec_qty in item_decrements.items():
            item = items_by_id[item_id]
            item.received_quantity = (Decimal(str(item.received_quantity or 0)) - dec_qty).quantize(QTY)
            item.save(update_fields=['received_quantity'])

        if invoice is not None:
            refresh_purchase_receipt_status(invoice)

        gr.journal = journal
        gr.status = GoodsReturn.STATUS_POSTED
        gr.save(update_fields=['journal', 'status', 'updated_at'])

    if gr.auto_created_by_id:
        logger.info(
            "Auto GRR posted: GOODS_RETURN:%s parent=PURCHASE_RETURN:%s lines=%d",
            gr.id, gr.auto_created_by_id, len(gr_lines),
        )
    else:
        logger.info("GRR posted: GOODS_RETURN:%s lines=%d", gr.id, len(gr_lines))
    return gr


def post_goods_return(goods_return: GoodsReturn, *, user=None) -> GoodsReturn:
    """يرحّل مرتجع إرسالية: يخرج المخزون (RETURN_OUT)، يوسم السيريلات، ويقيّد Dr 2110 / Cr 1104 (± فروقات)."""
    return _post_goods_return_core(goods_return, user=user)


def _void_goods_return_core(
    goods_return: GoodsReturn,
    *,
    user=None,
    allow_auto_created: bool = False,
    invoice: PurchaseInvoice | None = None,
    items_by_id: dict[int, PurchaseInvoiceItem] | None = None,
) -> GoodsReturn:
    """جوهر إلغاء مرتجع الإرسالية؛ يُستدعى داخلياً لمرتجع الإرسالية التلقائي عبر `allow_auto_created=True`."""
    from logistics.services import refresh_purchase_receipt_status

    with transaction.atomic():
        already_locked_invoice = invoice is not None or items_by_id is not None
        locked_inv, locked_items, gr, _receipts = _lock_grr_context(
            tenant_id=goods_return.tenant_id,
            invoice_id=(None if already_locked_invoice else goods_return.invoice_id),
            goods_return_id=goods_return.pk,
            receipt_ids=_receipt_ids_for(goods_return),
        )
        if not already_locked_invoice:
            invoice = locked_inv
            items_by_id = locked_items
        elif items_by_id is None:
            items_by_id = {}
        if gr is None:
            raise ValidationError("مرتجع الإرسالية غير موجود.")

        if gr.status != GoodsReturn.STATUS_POSTED:
            logger.warning(
                "GRR void rejected (non-posted): GOODS_RETURN:%s status=%s",
                gr.id, gr.status,
            )
            raise ValidationError("لا يمكن إلغاء مرتجع إرسالية غير مرحّل.")

        if gr.auto_created_by_id is not None and not allow_auto_created:
            logger.warning("GRR void rejected (auto-created): GOODS_RETURN:%s", gr.id)
            raise ValidationError("هذا مرتجع آلي، يُلغى من مستنده الأصلي.")

        gr_lines = list(gr.lines.select_related('item', 'product').order_by('id'))
        restore_by_item: dict[int, Decimal] = {}
        for ln in gr_lines:
            if ln.item_id:
                restore_by_item[ln.item_id] = (
                    restore_by_item.get(ln.item_id, Decimal('0')) + Decimal(str(ln.quantity or 0))
                )

        for item_id, add_qty in restore_by_item.items():
            item = items_by_id.get(item_id)
            if item is None:
                continue
            q = Decimal(str(item.quantity or 0)).quantize(QTY)
            r = Decimal(str(item.received_quantity or 0)).quantize(QTY)
            c = Decimal(str(item.returned_quantity or 0)).quantize(QTY)
            if r + add_qty + c > q:
                logger.warning(
                    "GRR void rejected (R+C>Q): GOODS_RETURN:%s item=%s",
                    gr.id, item_id,
                )
                raise ValidationError(
                    _void_blocked_message(gr, item_id, q=q, r=r, c=c, add_qty=add_qty)
                )

        # بديلٌ استُلم عن هذا المرتجع: إن زادت كميات البدائل القائمة للبند على ما تغطيه
        # المرتجعات المرحّلة الأخرى، فإلغاء هذا المرتجع يُبقي دائن 2110 للبديل بلا مدينٍ يقابله.
        # وعند تساوي الكميات تُقارن القيمتان أيضاً: البدائل لم تبلغ بالمعلّق صفراً فلم تُسوَّ،
        # وفرق قرشٍ بين دائنها ومدين المرتجعات الباقية يبقى في 2110 بلا تسويةٍ تأتي بعده.
        for item_id in restore_by_item:
            rep_qty = Decimal(str(
                GoodsReceiptLine.objects.filter(tenant_id=gr.tenant_id, item_id=item_id)
                .aggregate(total=Sum('replacement_quantity'))['total'] or 0
            ))
            other_lines = GoodsReturnLine.objects.filter(
                tenant_id=gr.tenant_id, item_id=item_id,
                goods_return__status=GoodsReturn.STATUS_POSTED,
            ).exclude(goods_return_id=gr.id)
            other_qty = Decimal(str(
                other_lines.aggregate(total=Sum('quantity'))['total'] or 0
            ))
            blocked = rep_qty > other_qty
            rep_value = other_debit = None
            if not blocked and rep_qty > 0 and rep_qty == other_qty:
                rep_value = Decimal(str(
                    GoodsReceiptLine.objects.filter(tenant_id=gr.tenant_id, item_id=item_id)
                    .aggregate(total=Sum('replacement_value'))['total'] or 0
                ))
                # التقريب نفسه لكل سطر الذي يكتب به `post_goods_return` القيد وتعيد به التسوية بناءه.
                other_debit = sum(
                    (
                        (Decimal(str(q or 0)) * Decimal(str(c or 0))).quantize(DEC, rounding=ROUND_HALF_UP)
                        for q, c in other_lines.values_list('quantity', 'clearing_unit_cost')
                    ),
                    Decimal('0'),
                )
                blocked = other_debit != rep_value
            if blocked:
                latest = _latest_replacement_line(gr, item_id)
                logger.warning(
                    "GRR void rejected (replacement received): GOODS_RETURN:%s %s item=%s "
                    "replacement=%s other_posted=%s replacement_value=%s other_debit=%s",
                    gr.id, gr.return_number, item_id, rep_qty, other_qty, rep_value, other_debit,
                )
                raise ValidationError(
                    f"لا يمكن إلغاء مرتجع الإرسالية {gr.return_number}: استُلمت بضاعة بديلة عنه "
                    f"في إرسالية الاستلام البديلة {latest.receipt.receipt_number} — "
                    f"ألغِ الإرسالية البديلة أولاً."
                )

        try:
            assert_dates_open_for_unpost(
                gr.tenant_id,
                {gr.return_date},
                f"مرتجع الإرسالية {gr.return_number}",
            )
        except ValidationError:
            logger.warning("GRR void rejected (closed period): GOODS_RETURN:%s", gr.id)
            raise

        _assert_grr_serials_voidable(gr, gr_lines)

        unpost_document(
            tenant_id=gr.tenant_id,
            reference_id=gr.id,
            journal_reference_types=['GOODS_RETURN'],
            stock_reference_types=['GOODS_RETURN'],
            user=user,
            document_label=f"مرتجع الإرسالية {gr.return_number}",
        )

        restock_goods_return_serials(tenant_id=gr.tenant_id, lines=gr_lines)

        for item_id, add_qty in restore_by_item.items():
            item = items_by_id[item_id]
            item.received_quantity = (Decimal(str(item.received_quantity or 0)) + add_qty).quantize(QTY)
            item.save(update_fields=['received_quantity'])

        if invoice is not None:
            refresh_purchase_receipt_status(invoice)

        GoodsReturnLine.objects.filter(
            tenant_id=gr.tenant_id, goods_return_id=gr.id,
        ).update(movement=None)
        gr.journal = None
        gr.status = GoodsReturn.STATUS_VOID
        gr.save(update_fields=['journal', 'status', 'updated_at'])

    if gr.auto_created_by_id:
        logger.info(
            "Auto GRR voided: GOODS_RETURN:%s parent=PURCHASE_RETURN:%s",
            gr.id, gr.auto_created_by_id,
        )
    else:
        logger.info("GRR voided: GOODS_RETURN:%s", gr.id)
    return gr


def void_goods_return(goods_return: GoodsReturn, *, user=None) -> GoodsReturn:
    """يلغي مرتجع إرسالية مرحّلاً: يعكس حركاته (يستعيد الطبقات) وقيده وكميات R والسيريلات."""
    return _void_goods_return_core(goods_return, user=user, allow_auto_created=False)


def create_and_post_auto_grrs_for_excess(
    *,
    locked_ret: PurchaseInvoice,
    original: PurchaseInvoice,
    orig_items_by_id: dict[int, PurchaseInvoiceItem],
    excess_by_orig_id: dict[int, Decimal],
    return_date,
    user=None,
) -> list[GoodsReturn]:
    """ينشئ ويرحّل مرتجعات الإرسالية التلقائية للكمية المستلمة الزائدة (الأحدث أولاً، GRR لكل إرسالية)."""
    from logistics.services import _resolve_default_warehouse, next_goods_return_number

    if not excess_by_orig_id:
        return []

    user_obj = user if getattr(user, 'is_authenticated', False) else None
    lines_by_receipt: dict[int, list[tuple[GoodsReceiptLine, Decimal]]] = {}
    receipt_order: list[int] = []

    for orig_id, excess in excess_by_orig_id.items():
        if excess <= 0:
            continue
        orig_item = orig_items_by_id[orig_id]
        rls = list(
            GoodsReceiptLine.objects.select_related('receipt', 'receipt__branch', 'warehouse', 'product')
            .filter(tenant_id=original.tenant_id, item_id=orig_id)
            .order_by('-receipt__receipt_date', '-receipt_id', '-id')
        )
        already_by_rl = _posted_returned_by_receipt_line(
            [rl.id for rl in rls], tenant_id=original.tenant_id,
        )
        rem = Decimal(str(excess)).quantize(QTY)
        for rl in rls:
            if rem <= 0:
                break
            avail_rl = (
                Decimal(str(rl.quantity or 0)) - already_by_rl.get(rl.id, Decimal('0'))
            ).quantize(QTY)
            if avail_rl <= 0:
                continue
            take = min(rem, avail_rl).quantize(QTY)
            rid = rl.receipt_id
            if rid not in lines_by_receipt:
                lines_by_receipt[rid] = []
                receipt_order.append(rid)
            lines_by_receipt[rid].append((rl, take))
            rem = (rem - take).quantize(QTY)

        if rem > 0:
            logger.warning(
                "Auto GRR rejected (receipt lines do not cover excess): "
                "PURCHASE_RETURN:%s item=%s excess=%s uncovered=%s",
                locked_ret.id, orig_id, excess, rem,
            )
            raise ValidationError(
                f"البند «{orig_item.name}»: الكمية المطلوبة ({_fmt_qty(excess)}) "
                "لا تغطيها أسطر الاستلام المتاحة."
            )

    created_grrs: list[GoodsReturn] = []
    for rid in receipt_order:
        entries = lines_by_receipt[rid]
        receipt_obj = entries[0][0].receipt
        gr = GoodsReturn.objects.create(
            tenant_id=original.tenant_id,
            branch=receipt_obj.branch,
            return_number=next_goods_return_number(original.tenant_id, receipt_obj.branch),
            return_date=return_date,
            partner=original.partner,
            invoice=original,
            receipt=receipt_obj,
            status=GoodsReturn.STATUS_DRAFT,
            auto_created_by=locked_ret,
            notes=f"مرتجع إرسالية تلقائي — {locked_ret.invoice_number}"[:500],
            created_by=user_obj,
        )
        for rl, take in entries:
            orig_item = orig_items_by_id[rl.item_id]
            wh = rl.warehouse or _resolve_default_warehouse(original.tenant)
            GoodsReturnLine.objects.create(
                tenant_id=original.tenant_id,
                goods_return=gr,
                receipt_line=rl,
                item=orig_item,
                product=rl.product or orig_item.product,
                warehouse=wh,
                quantity=take,
            )
        logger.info(
            "Auto GRR created: GOODS_RETURN:%s parent=PURCHASE_RETURN:%s receipt=GOODS_RECEIPT:%s",
            gr.id, locked_ret.id, receipt_obj.id,
        )
        _post_goods_return_core(
            gr, user=user_obj, invoice=original, items_by_id=orig_items_by_id,
        )
        created_grrs.append(gr)
    return created_grrs


def create_and_post_auto_grr_for_free_return(
    *,
    locked_ret: PurchaseInvoice,
    line_specs: list[dict],
    return_date,
    user=None,
) -> GoodsReturn | None:
    """ينشئ ويرحّل مرتجع إرسالية تلقائي لمرتجع حرّ (بلا أصل وبأسطر دون `receipt_line`)."""
    from logistics.services import next_goods_return_number

    if not line_specs:
        return None
    user_obj = user if getattr(user, 'is_authenticated', False) else None
    gr = GoodsReturn.objects.create(
        tenant_id=locked_ret.tenant_id,
        branch=None,
        return_number=next_goods_return_number(locked_ret.tenant_id),
        return_date=return_date,
        partner=locked_ret.partner,
        invoice=None,
        receipt=None,
        status=GoodsReturn.STATUS_DRAFT,
        auto_created_by=locked_ret,
        notes=f"مرتجع إرسالية تلقائي — {locked_ret.invoice_number}"[:500],
        created_by=user_obj,
    )
    cost_overrides: dict[int, Decimal] = {}
    for spec in line_specs:
        grl = GoodsReturnLine.objects.create(
            tenant_id=locked_ret.tenant_id,
            goods_return=gr,
            receipt_line=None,
            item=None,
            product=spec['product'],
            warehouse=spec['warehouse'],
            quantity=spec['quantity'],
            serials=list(spec.get('serials') or []),
        )
        cost_overrides[grl.id] = spec['unit_clearing_cost']
    logger.info(
        "Auto GRR created (free return): GOODS_RETURN:%s parent=PURCHASE_RETURN:%s lines=%d",
        gr.id, locked_ret.id, len(line_specs),
    )
    _post_goods_return_core(
        gr,
        user=user_obj,
        allow_without_receipt_line=True,
        clearing_unit_cost_overrides=cost_overrides,
    )
    return gr
