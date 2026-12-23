"""حالة استلام الفاتورة وكميات الاستلام ومزامنة الاستيراد."""

import logging
from decimal import Decimal

from .common import QTY

logger = logging.getLogger(__name__)


def purchase_item_receipt_quantities(item):
    """(المطلوب، المستلَم، الباقي) لبند فاتورة شراء — القاعدة الوحيدة في النظام.

    الباقي U = Q − C − R (المفوتر − المرتجع بالفاتورة − المستلَم الصافي)،
    **مقصوصاً عند الصفر**: استلامٌ زائد (تصحيح يدوي أو إرسالية أُعيد تطبيقها)
    لا يصنع باقياً سالباً يُطرَح من بندٍ آخر.
    """
    ordered = Decimal(str(item.quantity or 0)).quantize(QTY)
    received = Decimal(str(item.received_quantity or 0)).quantize(QTY)
    returned = Decimal(str(item.returned_quantity or 0)).quantize(QTY)
    remaining = ordered - returned - received
    return ordered, received, remaining if remaining > 0 else Decimal('0').quantize(QTY)


def purchase_invoice_receipt_summary(invoice, items=None):
    """ملخّص استلام الفاتورة: «استُلم X من Y — باقي Z» بمصدرٍ واحد.

    مرآةُ `purchase_invoice_payment_summary` على بُعد المخزن بدل بُعد المال.
    تُحتسب **بنود المنتجات المخزنية وحدها** — بند خدمة بلا منتج لا يدخل مستودعاً
    فلا يصحّ أن يُبقي الفاتورة «ناقصة الاستلام» إلى الأبد (نفس استثناء
    `GoodsReceiptViewSet.outstanding`).

    `items` اختيارية لتفادي استعلام ثانٍ حين تكون البنود محمّلة سلفاً.
    """
    rows = invoice.items.all() if items is None else items
    ordered_total = received_total = remaining_total = Decimal('0')
    lines_total = lines_remaining = 0
    for it in rows:
        if not it.product_id:
            continue
        ordered, received, remaining = purchase_item_receipt_quantities(it)
        ordered_total += ordered
        received_total += received
        remaining_total += remaining
        lines_total += 1
        if remaining > 0:
            lines_remaining += 1
    return {
        'ordered': ordered_total,
        'received': received_total,
        'remaining': remaining_total,
        'lines_total': lines_total,
        'lines_remaining': lines_remaining,
    }


def refresh_purchase_receipt_status(invoice):
    """يشتقّ `receipt_status` من الكميات المستلمة والمرتجعة (كامل حين R + C >= Q) ويحفظه."""
    from ..models import PurchaseInvoice, PurchaseInvoiceItem

    product_items = list(
        PurchaseInvoiceItem.objects.filter(
            invoice_id=invoice.pk,
            invoice__tenant_id=invoice.tenant_id,
            product_id__isnull=False,
        )
    )
    fully = bool(product_items) and all(
        Decimal(str(it.received_quantity or 0)) + Decimal(str(it.returned_quantity or 0))
        >= Decimal(str(it.quantity or 0))
        for it in product_items
    )
    any_received = any(Decimal(str(it.received_quantity or 0)) > 0 for it in product_items)
    invoice.receipt_status = (
        PurchaseInvoice.RECEIPT_FULL if fully
        else PurchaseInvoice.RECEIPT_PARTIAL if any_received
        else PurchaseInvoice.RECEIPT_NOT
    )
    invoice.save(update_fields=['receipt_status'])
    return invoice.receipt_status


def legacy_shipment_deal_notes_q(ref_number):
    """مطابقة صفقة في ملاحظة حركة `SHIPMENT` القديمة — بصيغتيها.

    `receive_shipment_stock` كتب «شحنة X | صفقة REF | تكلفة: ...»، و`backfill_stock`
    كتب «[backfill] شحنة X | صفقة REF» بلا فاصل ختامي. حدّ الصفقة إمّا « |» بعدها
    أو نهاية النصّ — فلا يطابق D-1 صفقةَ D-10 في أيٍّ من الصيغتين.
    """
    from django.db.models import Q

    token = f"| صفقة {ref_number}"
    return (
        Q(notes__contains=f"{token} |")
        | Q(notes__endswith=token)
        | Q(notes__endswith=f"{token} ")
    )


def import_shipment_legacy_stock_by_product(invoice):
    """ما دخل المخزن لكل منتج من حركات `SHIPMENT` القديمة لصفقة هذه الفاتورة.

    `None` = لا حركات أصلاً (الحالة الغالبة). مفصولةٌ عن الكتابة كي تقرأها
    أداةُ الكشف (`audit_import_double_receipt`) تشغيلاً تجريبياً بلا أثر.
    """
    from inventory.models import StockMovement

    if not invoice.shipment_id or getattr(invoice, 'is_return', False):
        return None
    moves = StockMovement.objects.filter(
        tenant_id=invoice.tenant_id, reference_type='SHIPMENT',
        reference_id=invoice.shipment_id, movement_type='IN',
    )
    if invoice.deal_id:
        moves = moves.filter(legacy_shipment_deal_notes_q(invoice.deal.ref_number))
    by_product: dict[int, Decimal] = {}
    for pid, qty in moves.values_list('product_id', 'quantity'):
        by_product[pid] = by_product.get(pid, Decimal('0')) + Decimal(str(qty or 0))
    return by_product or None


def import_receipt_quantities_from_shipment_stock(invoice):
    """كم يُعَدّ مستلَماً لكل بند من حركات الشحنة القديمة — حساباً بلا كتابة.

    القسمة نفسها التي يكتبها `sync_import_receipt_from_shipment_stock`: توزيعٌ
    على بنود المنتج الواحد بالترتيب، مسقوفاً بكمية كلٍّ منها. `None` = لا
    حركات `SHIPMENT` لهذه الفاتورة.
    """
    by_product = import_shipment_legacy_stock_by_product(invoice)
    if by_product is None:
        return None
    planned: dict[int, Decimal] = {}
    for it in invoice.items.filter(product_id__isnull=False).order_by('id'):
        available = by_product.get(it.product_id, Decimal('0'))
        if available <= 0:
            continue
        take = min(available, Decimal(str(it.quantity or 0)))
        by_product[it.product_id] = available - take
        planned[it.pk] = take
    return planned


def sync_import_receipt_from_shipment_stock(invoice):
    """الفاتورة الدولية التي دخلت بضاعتها من الشحنة (المسار القديم) تُعرَف مستلَمة.

    قبل أن تُستلَم الدولية من فاتورتها كانت إشارة «Cleared» تُدخل البضاعة بحركات
    `SHIPMENT` لا تلمس الفاتورة، فتبقى «غير مستلمة» وبضاعتها في المخزن — ويَعرض
    عليها الاستلامُ الجديد إدخالها ثانيةً. هنا تُحسب تلك الحركات للبنود
    (`import_receipt_quantities_from_shipment_stock`)، ولا تنقص الكميةُ عمّا
    استُلم بمسارٍ آخر. idempotent. يُستدعى عند الإنشاء من التخليص، وبعد إلغاء
    الترحيل، وبعد إعادة احتساب التكلفة الواصلة، وفي هجرة البيانات.
    """
    planned = import_receipt_quantities_from_shipment_stock(invoice)
    if planned is None:
        return None

    for it in invoice.items.filter(pk__in=planned.keys()):
        take = planned[it.pk]
        if take > Decimal(str(it.received_quantity or 0)):
            it.received_quantity = take
            it.save(update_fields=['received_quantity'])
    status_ = refresh_purchase_receipt_status(invoice)
    logger.info(
        "import invoice %s receipt synced from shipment %s stock: %s",
        invoice.pk, invoice.shipment_id, status_,
    )
    return status_
