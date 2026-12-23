"""سندات الاستلام واستلام الفواتير وإلغاء الإرساليات وربط مرتجعاتها."""

import logging
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction

from core.active_guard import assert_active_for_posting
from django.utils import timezone

from .common import DEC
from .purchase_settings import _resolve_ap_account
from .warehouses import (
    _resolve_inventory_account,
    _resolve_vat_input_account,
)
from .goods_clearing import (
    _resolve_gr_ir_account,
    goods_clearing_unit_costs,
    open_goods_clearing,
)
from .receipt_status import (
    purchase_item_receipt_quantities,
    refresh_purchase_receipt_status,
)

logger = logging.getLogger(__name__)


def next_goods_receipt_number(tenant_id, branch=None) -> str:
    """رقم إرسالية الشراء التالي — عبر دفاتر الترقيم المركزية (GRN-0001)."""
    from accounting.services import next_document_number

    seq = next_document_number(
        tenant_id, 'goods_receipt', branch_id=branch.id if branch else None,
    )
    return f"GRN-{seq:04d}"


def next_goods_return_number(tenant_id, branch=None) -> str:
    """رقم مرتجع الإرسالية التالي — عبر دفاتر الترقيم المركزية (GRR-0001)."""
    from accounting.services import next_document_number

    seq = next_document_number(
        tenant_id, 'goods_return', branch_id=branch.id if branch else None,
    )
    return f"GRR-{seq:04d}"


def create_goods_receipt_document(
    tenant, *, lines, invoice=None, partner=None, branch=None, user=None,
    receipt_date=None, notes='', supplier_ref='', auto_created=False, journal=None,
    receipt=None, allow_empty=False,
):
    """يوثّق حدث الاستلام كمستند «إرسالية شراء» ببنوده.

    lines: [{'item': PurchaseInvoiceItem|None, 'product_id': int, 'quantity': Decimal,
             'warehouse': Warehouse|None, 'unit_price': Decimal, 'movement': StockMovement|None,
             'replacement_quantity': Decimal (اختياري — الجزء البديل لمرتجع إرسالية),
             'replacement_value': Decimal (اختياري — ما دائن به ذلك الجزء 2110 فعلاً)}]

    مصدر واحد يستدعيه: الاستلام اليدوي، والاستلام التلقائي مع الترحيل، وسند
    الاستلام المستقل — فلا يوجد استلام بلا مستند يوثّقه. `receipt` مُمرَّراً =
    إعادة بناء بنود إرسالية قائمة (تعديل) بنفس رقمها.
    """
    import datetime
    from ..models import GoodsReceipt, GoodsReceiptLine

    if not lines and not allow_empty:
        return None
    tenant_id = getattr(tenant, 'TenantID', tenant)
    default_date = (invoice.invoice_date if invoice else None) or timezone.localdate()
    if receipt is None:
        receipt = GoodsReceipt.objects.create(
            tenant=tenant,
            branch=branch,
            receipt_number=next_goods_receipt_number(tenant_id, branch),
            invoice=invoice,
            partner=partner or (invoice.partner if invoice else None),
            supplier_ref=(supplier_ref or '')[:100],
            receipt_date=receipt_date or default_date,
            notes=(notes or '')[:500],
            auto_created=auto_created,
            journal=journal,
            created_by=user if (user and not getattr(user, 'is_anonymous', False)) else None,
        )
    else:
        receipt.lines.all().delete()
        receipt.receipt_date = receipt_date or receipt.receipt_date
        receipt.notes = (notes or '')[:500]
        receipt.supplier_ref = (supplier_ref or '')[:100]
        receipt.partner = partner or (invoice.partner if invoice else receipt.partner)
        receipt.journal = journal
        receipt.save(update_fields=[
            'receipt_date', 'notes', 'supplier_ref', 'partner', 'journal', 'updated_at',
        ])
    for row in lines:
        if not row.get('product_id'):
            continue
        GoodsReceiptLine.objects.create(
            tenant=receipt.tenant,
            receipt=receipt,
            item=row.get('item'),
            product_id=row['product_id'],
            warehouse=row.get('warehouse'),
            quantity=row['quantity'],
            unit_price=row.get('unit_price') or Decimal('0'),
            replacement_quantity=row.get('replacement_quantity') or Decimal('0'),
            replacement_value=row.get('replacement_value') or Decimal('0'),
            movement=row.get('movement'),
        )
    return receipt


def receive_purchase_invoice(invoice, *, lines, branch=None, user=None, movement_date=None,
                             receipt_date=None, notes='', supplier_ref='',
                             existing_receipt=None, reactivate_returned_serials: bool = False):
    """استلام بضاعة فاتورة شراء إلى المخزن (انعكاس على المستودع + قيد).

    المحلية والدولية سواء. الدولية تُستلَم **بعد ترحيلها** وحده: تكلفتها
    المستوردة (شحن + تخليص + نقل) لا تثبت إلا بالترحيل، فتكلفتها من توزيع مدين
    الوسيط كالمحلية تماماً. دولية مرحّلة قبل هذا المسار (مدين المخزون مباشرةً،
    بلا وسيط) تُستلَم بتكلفة الوحدة المستوردة **بلا قيد** — قيمتها في المخزون سلفاً.

    lines: قائمة [{'item_id': int, 'quantity': Decimal, 'warehouse_id': int}].
    لكل بند ذي منتج مخزون: تُنشأ حركة IN (متوسط مرجح) موسومة بالفرع والمستودع،
    ويُحدَّث received_quantity. ثم يُرحَّل قيد استلام للقيمة المستلمة في هذا النداء:

    - فاتورة **مرحّلة** (الاستلام مؤجَّل عن الترحيل): مدين المخزون / دائن وسيط
      الاستلام (GR/IR) — ذمم المورد دُوئنت في قيد الفاتورة، فتكرارها هنا يُضاعف
      دينه. التكلفة من توزيع مدين الوسيط نفسه فيُصفَّر تماماً عند اكتمال الاستلام.
    - فاتورة **غير مرحّلة** (المسار القديم): مدين مخزون + ضريبة مدخلات / دائن
      ذمم المورد، ويُعدّ الاستلام ترحيلاً للفاتورة.

    العملية ذرّية. إعادة الإرسال مرفوضة ضمنياً: لا يمكن استلام أكثر من المطلوب،
    فإن استُلمت الكميات كلها يرفض النداء التالي «لا يوجد ما يُستلَم».
    """
    import datetime
    import logging
    from inventory.models import Product, Warehouse
    from inventory.serials import apply_purchase_serials
    from inventory.services import record_stock_movement
    from accounting.services import post_journal
    from ..models import (
        GoodsReceipt, GoodsReceiptLine, GoodsReturn, GoodsReturnLine, PurchaseInvoice,
        PurchaseInvoiceItem,
    )

    logger = logging.getLogger(__name__)

    if invoice.is_return:
        raise ValidationError(
            "لا يُستلَم مستند مرتجع — المرتجع يُخرج البضاعة من المخزن، لا يُدخلها."
        )

    is_import = bool(invoice.deal_id or invoice.shipment_id or invoice.clearance_id)
    if is_import and not invoice.is_posted:
        raise ValidationError(
            "رحّل الفاتورة المستوردة أولاً — تكلفتها المستوردة (الشحن والتخليص) "
            "تثبت بالترحيل، ثم تُستلَم بضاعتها."
        )

    if not lines:
        raise ValidationError("حدّد البنود والكميات المراد استلامها.")

    if movement_date is None:
        movement_date = invoice.invoice_date or timezone.localdate()

    inv_net = Decimal('0')   # صافي قيمة المخزون المستلمة (بالعملة الأساس)
    inv_vat = Decimal('0')   # ضريبة المدخلات على المستلَم (المسار غير المرحّل فقط)
    rep_total = Decimal('0')  # الجزء الذي يصفّي 2110 بديلاً لمرتجع إرسالية (وضع المرتجع وحده)
    movements = []

    with transaction.atomic():
        # أقفال §10.1.3 بالترتيب الثابت: الفاتورة ← بنودها بالـid ← الإرسالية القائمة
        invoice = PurchaseInvoice.objects.select_for_update().select_related('partner', 'tenant').get(pk=invoice.pk)
        items_by_id = {
            it.id: it
            for it in PurchaseInvoiceItem.objects.select_for_update()
            .select_related('product')
            .filter(invoice=invoice)
            .order_by('id')
        }
        if existing_receipt is not None:
            existing_receipt = GoodsReceipt.objects.select_for_update().filter(pk=existing_receipt.pk).first()

        # المسار القديم: استلامُ فاتورةٍ غير مرحّلة **هو** ترحيلها (قيدٌ + إثباتٌ لذمم
        # المورد) — فيخضع لحارس «غير نشط» كترحيلها. أمّا استلامُ فاتورةٍ مرحّلة أصلاً
        # فتسوية بضاعةٍ لا مستند جديد، ويبقى مسموحاً لمورّدٍ أو صنفٍ موقوف.
        if not invoice.is_posted and not invoice.is_return:
            assert_active_for_posting(
                partner=invoice.partner,
                products=[it.product for it in items_by_id.values()],
                document_label='الفاتورة',
            )

        base_factor = Decimal(str(invoice.exchange_rate or 1))

        # الفاتورة المرحّلة: التكلفة من توزيع مدين وسيط الاستلام (كي يتطابق المخزون
        # الفعلي مع الدفتر ويُصفَّر الوسيط)، وقيدها يدائن الوسيط لا ذمم المورد.
        gr_ir_account, gr_ir_total, gr_ir_open = (
            open_goods_clearing(invoice) if invoice.is_posted else (None, Decimal('0'), Decimal('0'))
        )
        use_clearing = bool(invoice.is_posted and gr_ir_account and gr_ir_open > 0)
        grr_only_clearing = bool(use_clearing and gr_ir_total <= 0)
        clearing_costs: dict[int, tuple[Decimal, Decimal]] = {}
        # وضع «المرتجع وحده» (فاتورة مرحّلة بلا مدين 2110 في قيدها): الرصيد المفتوح مصدره
        # مرتجعات الإرسالية المرحّلة، فيُقسَم كل استلام **بالبند** بين الجزء البديل
        # (يصفّي 2110 بالمتوسط المرجّح لتكلفة مرتجعات البند) وما عداه (المسار العادي: مدين
        # مخزون/ضريبة، دائن ذمم المورد). المتتبَّع: `GoodsReceiptLine.replacement_quantity`.
        grr_qty: dict[int, Decimal] = {}          # كمية مرتجعات الإرسالية المرحّلة لكل بند
        grr_debit: dict[int, Decimal] = {}        # مدين 2110 لمرتجعاتها (D_i) بتقريب القيد
        outstanding_left: dict[int, Decimal] = {}  # البديل المعلّق لكل بند = مرتجَع − بديلٌ سبق
        prev_credit: dict[int, Decimal] = {}      # ما دُوئن من 2110 ببدائل سابقة (Σ `replacement_value` المخزَّن)
        if use_clearing:
            if grr_only_clearing:
                num_by_item: dict[int, Decimal] = {}
                for row in GoodsReturnLine.objects.filter(
                    tenant_id=invoice.tenant_id,
                    goods_return__invoice_id=invoice.pk,
                    goods_return__status=GoodsReturn.STATUS_POSTED,
                    item_id__isnull=False,
                ).values('item_id', 'quantity', 'clearing_unit_cost'):
                    iid = row['item_id']
                    q = Decimal(str(row['quantity'] or 0))
                    c = Decimal(str(row['clearing_unit_cost'] or 0))
                    if q > 0:
                        num_by_item[iid] = num_by_item.get(iid, Decimal('0')) + (q * c)
                        grr_qty[iid] = grr_qty.get(iid, Decimal('0')) + q
                        grr_debit[iid] = grr_debit.get(iid, Decimal('0')) + (q * c).quantize(
                            DEC, rounding=ROUND_HALF_UP)
                for iid, q_sum in grr_qty.items():
                    if q_sum > 0:
                        clearing_costs[iid] = (num_by_item[iid] / q_sum, Decimal('0'))
                prev_rep_qty: dict[int, Decimal] = {}
                prev_rep_rows = GoodsReceiptLine.objects.filter(
                    tenant_id=invoice.tenant_id,
                    receipt__invoice_id=invoice.pk,
                    item_id__isnull=False,
                    replacement_quantity__gt=0,
                )
                if existing_receipt is not None:
                    prev_rep_rows = prev_rep_rows.exclude(receipt_id=existing_receipt.pk)
                for row in prev_rep_rows.values('item_id', 'replacement_quantity', 'replacement_value'):
                    iid = row['item_id']
                    rq = Decimal(str(row['replacement_quantity'] or 0))
                    prev_rep_qty[iid] = prev_rep_qty.get(iid, Decimal('0')) + rq
                    # المبلغ الذي دائن به السطر فعلاً لا إعادة حسابه بالمتوسط الحالي: المتوسط
                    # يتغيّر بمرتجعٍ جديد، وتسوية الكسور السابقة لا تُستعاد من الكمية.
                    prev_credit[iid] = prev_credit.get(iid, Decimal('0')) + Decimal(
                        str(row['replacement_value'] or 0))
                for iid, q_sum in grr_qty.items():
                    outstanding_left[iid] = max(q_sum - prev_rep_qty.get(iid, Decimal('0')), Decimal('0'))
            else:
                clearing_costs = goods_clearing_unit_costs(invoice, gr_ir_total)

        # مرحلة أولى: تحقّق واحسب — كي تُعرف الكميات كلها قبل الترحيل، فيُصفَّى
        # الوسيط بالضبط عند الاستلام الأخير بلا كسور تقريب متروكة.
        planned = []
        requested_by_item: dict[int, Decimal] = {}
        for raw in lines:
            item_id = raw.get('item_id')
            item = items_by_id.get(int(item_id)) if item_id is not None else None
            if not item:
                raise ValidationError(f"البند {item_id} لا ينتمي لهذه الفاتورة.")
            if not item.product_id:
                raise ValidationError(
                    f"البند «{item.name}» بلا منتج مخزون مربوط — لا يمكن استلامه."
                )

            try:
                qty = Decimal(str(raw.get('quantity', 0)))
            except Exception:
                raise ValidationError(f"كمية غير صالحة للبند «{item.name}».")
            if qty <= 0:
                continue

            requested_by_item[item.id] = requested_by_item.get(item.id, Decimal('0')) + qty
            ordered, _already, remaining = purchase_item_receipt_quantities(item)
            if requested_by_item[item.id] > remaining:
                raise ValidationError(
                    f"البند «{item.name}»: الكمية المطلوب استلامها ({requested_by_item[item.id]}) "
                    f"تتجاوز المتبقي ({remaining})."
                )

            wh = Warehouse.objects.filter(
                pk=raw.get('warehouse_id'), tenant=invoice.tenant
            ).first()
            if not wh:
                raise ValidationError(f"المستودع المحدد للبند «{item.name}» غير موجود.")

            rep = Decimal('0')
            rep_value = Decimal('0')
            rest_net = Decimal('0')
            if use_clearing and not grr_only_clearing:
                unit_cost = clearing_costs.get(item.id, (Decimal('0'), Decimal('0')))[0]
                line_vat = Decimal('0')
                line_net = (qty * unit_cost).quantize(DEC)
                journal_net = line_net
            else:
                if is_import:
                    # دولية مرحّلة على المخزون مباشرةً (قبل الوسيط): القيمة في الدفتر
                    # سلفاً، فالحركة بالتكلفة المستوردة ولا قيد (انظر أدناه).
                    normal_unit_cost = Decimal(str(item.landed_unit_price_ils or 0))
                    vat_pct = Decimal('0')
                else:
                    unit_price = Decimal(str(item.unit_price or 0))
                    if unit_price <= 0:
                        # احتياطي: اشتقاق تكلفة الوحدة من إجمالي السطر إن كان سعر الوحدة صفراً
                        total_price = Decimal(str(item.total_price or 0))
                        if total_price > 0 and ordered > 0:
                            unit_price = total_price / ordered
                    normal_unit_cost = (unit_price * base_factor)
                    vat_pct = (
                        Decimal(str(item.vat_percent or 0)) if item.is_taxable else Decimal('0')
                    )
                if grr_only_clearing:
                    # الجزء البديل لمرتجع إرسالية مرحّل لهذا البند يصفّي 2110 بمتوسط تكلفة
                    # مرتجعاته؛ وما زاد عليه (وحدات لم تصل أصلاً) يمرّ المسار العادي.
                    rep = min(qty, max(outstanding_left.get(item.id, Decimal('0')), Decimal('0')))
                    if rep > 0:
                        outstanding_left[item.id] -= rep
                        rep_value = (rep * clearing_costs[item.id][0]).quantize(
                            DEC, rounding=ROUND_HALF_UP)
                rest_net = ((qty - rep) * normal_unit_cost).quantize(DEC)
                line_vat = (rest_net * vat_pct / Decimal('100')).quantize(DEC)
                line_net = rep_value + rest_net
                # الدولية بلا وسيط: قيمة بقية الكمية في الدفتر سلفاً فلا تدخل القيد
                journal_net = rep_value + (Decimal('0') if is_import else rest_net)
                if rep > 0:
                    unit_cost = line_net / qty
                else:
                    unit_cost = normal_unit_cost
                    line_net = (qty * unit_cost).quantize(DEC)
                    journal_net = Decimal('0') if is_import else line_net
            planned.append({
                'item': item, 'qty': qty, 'warehouse': wh,
                'unit_cost': unit_cost,
                'line_net': line_net,
                'journal_net': journal_net,
                'line_vat': line_vat,
                'rep': rep, 'rep_value': rep_value, 'rest_net': rest_net,
            })

        if not planned:
            raise ValidationError("لا يوجد ما يُستلَم — تحقق من الكميات.")

        # هل تكتمل الفاتورة بهذا الاستلام؟ عندها يُصفَّى الوسيط بالكامل — يُحمَّل
        # الفارق (كسور التوزيع) على آخر بند فيتطابق الدفتر مع قيمة المخزون.
        planned_qty = {}
        for p in planned:
            planned_qty[p['item'].id] = planned_qty.get(p['item'].id, Decimal('0')) + p['qty']
        completes_invoice = all(
            Decimal(str(it.received_quantity or 0))
            + Decimal(str(it.returned_quantity or 0))
            + planned_qty.get(it.id, Decimal('0'))
            >= Decimal(str(it.quantity or 0))
            for it in items_by_id.values() if it.product_id
        )

        def _set_rep_value(p, new_value):
            """يغيّر قيمة الجزء البديل وحده (دائن 2110) ويعيد اشتقاق قيمة السطر وتكلفة وحدته؛
            لا يمسّ تكلفة الوحدات العادية (`rest_net`)."""
            p['rep_value'] = new_value
            p['line_net'] = new_value + p['rest_net']
            p['journal_net'] = new_value + (Decimal('0') if is_import else p['rest_net'])
            p['unit_cost'] = p['line_net'] / p['qty']

        if use_clearing and grr_only_clearing:
            # عند اكتمال بديل بندٍ يُصفَّر ما بقي من مدين مرتجعاته (كسور التقريب) على
            # جزئه البديل وحده: المطلوب = D_i − ما دُوئن سابقاً (Σ `replacement_value`)
            # − بقية أسطره البديلة في هذه الإرسالية، بشرط ألّا تقلب القيمة سالبة. لا
            # شبكة أمان على الفاتورة كلها: رصيد 2110 المفتوح هنا = Σ (D_i − دائن بدائل
            # البند) بالضبط، فإغلاق كل بندٍ بنفسه يُصفّيه، وأي فارقٍ باقٍ لن يُحمَّل على
            # سطر بندٍ آخر.
            for iid, left in outstanding_left.items():
                if left > 0:
                    continue
                item_reps = [p for p in planned if p['item'].id == iid and p['rep'] > 0]
                if not item_reps:
                    continue
                diff = (grr_debit.get(iid, Decimal('0')) - prev_credit.get(iid, Decimal('0'))
                        - sum((p['rep_value'] for p in item_reps), Decimal('0')))
                last = item_reps[-1]
                if diff:
                    if last['rep_value'] + diff >= 0:
                        _set_rep_value(last, (last['rep_value'] + diff).quantize(
                            DEC, rounding=ROUND_HALF_UP))
                    else:
                        logger.warning(
                            'grr_only true-up skipped: invoice=%s/%s item=%s diff=%s',
                            invoice.id, invoice.invoice_number, iid, diff,
                        )
        elif use_clearing and completes_invoice:
            residual = gr_ir_open - sum((p['line_net'] for p in planned), Decimal('0'))
            # يُحمَّل على آخر بند له قيمة موجبة، وبشرط ألّا يقلبها سالبة: بقاء
            # كسر في الوسيط أهون من مدين مخزون سالب.
            target = next(
                (p for p in reversed(planned)
                 if p['qty'] > 0 and p['item'].id in clearing_costs), None,
            )
            if residual and target is not None and target['line_net'] + residual >= 0:
                target['line_net'] = (target['line_net'] + residual).quantize(DEC)
                target['journal_net'] = target['line_net']
                target['unit_cost'] = target['line_net'] / target['qty']

        prod_ids = sorted({p['item'].product_id for p in planned if p['item'].product_id})
        if prod_ids:
            list(
                Product.objects.select_for_update()
                .filter(tenant_id=invoice.tenant_id, pk__in=prod_ids)
                .order_by('pk')
            )

        for p in planned:
            item, qty, wh = p['item'], p['qty'], p['warehouse']
            p['movement'] = mv = record_stock_movement(
                product=item.product,
                movement_type='IN',
                quantity=qty,
                unit_cost=p['unit_cost'],
                reference_type='PURCHASE_INVOICE',
                reference_id=invoice.id,
                partner=invoice.partner,
                movement_date=movement_date,
                notes=f"استلام فاتورة {invoice.invoice_number} | مستودع {wh.name}",
                tenant=invoice.tenant,
                branch=branch,
                warehouse=wh,
            )
            movements.append(mv)

            item.received_quantity = Decimal(str(item.received_quantity or 0)) + qty
            item.warehouse = wh.name
            item.save(update_fields=['received_quantity', 'warehouse'])

            inv_net += p['journal_net']
            inv_vat += p['line_vat']
            rep_total += p['rep_value']

        # ── ترحيل قيد الاستلام للقيمة المستلمة في هذا النداء ──
        # استلام بقيمة صفرية (فاتورة كمية فقط بلا أسعار) مشروع: ينعكس على المخزن
        # دون قيد محاسبي (لا قيد فارغ يُرفض من post_journal).
        gross = (inv_net + inv_vat).quantize(DEC)
        journal = None
        # الدولية بلا وسيط مفتوح دَيَّنت المخزون عند ترحيلها — قيدٌ هنا يضاعف
        # المخزون وذمم المورّد معاً.
        if gross > 0 and not (is_import and not use_clearing):
            inventory_account = _resolve_inventory_account(invoice.tenant)
            if use_clearing and not grr_only_clearing:
                # قيد استلام مستقل: مدين المخزون / دائن الوسيط. لا شريك على أيّ
                # منهما — ليسا حسابين رقابيين، ووسمهما بالمورد يلوّث كشف حسابه.
                lines_payload = [
                    {'account': inventory_account.id, 'debit': inv_net,
                     'credit': Decimal('0'), 'partner': None,
                     'description': f"مخزون مستلَم — {invoice.invoice_number}"[:500]},
                    {'account': gr_ir_account.id, 'debit': Decimal('0'),
                     'credit': inv_net, 'partner': None,
                     'description': f"تصفية وسيط الاستلام — {invoice.invoice_number}"[:500]},
                ]
                reference_type = 'PURCHASE_GRN'
            else:
                # Feature 2: قيد الاستلام يدين المخزون/الضريبة ويدائن ذمم المورد بالكامل
                # فقط — لا يُسوّي النقدية. الدفع للمورد يُسجَّل كوصل دفع مستقل
                # (SupplierPayment، Dr ذمم المورد / Cr صندوق) بعد الاستلام.
                # توجيه الـsubledger (مرآة post_to_accounting): سطر الذمم وحده يَحمل
                # المورد — مدين المخزون/الضريبة الموسوم به يُلغي دائنه فيظهر رصيده صفراً.
                ap_account = _resolve_ap_account(invoice.partner)
                lines_payload = [
                    {'account': inventory_account.id, 'debit': inv_net, 'credit': Decimal('0'),
                     'partner': None},
                ]
                if inv_vat > 0:
                    vat_acc = _resolve_vat_input_account(invoice.tenant)
                    lines_payload.append({
                        'account': vat_acc.id, 'debit': inv_vat, 'credit': Decimal('0'),
                        'partner': None,
                    })

                # وضع المرتجع وحده: الجزء البديل لمرتجع إرسالية يدائن 2110 (لا شريك عليه)
                # والباقي ذمم المورد. بلا جزء بديل يبقى القيد القديم كما هو.
                ap_credit = gross - rep_total
                if rep_total > 0:
                    lines_payload.append({
                        'account': gr_ir_account.id, 'debit': Decimal('0'),
                        'credit': rep_total, 'partner': None,
                        'description': f"تصفية وسيط الاستلام — {invoice.invoice_number}"[:500],
                    })
                # دائن ذمم المورد بكامل القيمة المستلمة غير البديلة
                if ap_credit > 0:
                    lines_payload.append({
                        'account': ap_account.id, 'debit': Decimal('0'), 'credit': ap_credit,
                        'partner': invoice.partner_id,
                    })
                reference_type = 'PURCHASE_INVOICE' if ap_credit > 0 else 'PURCHASE_GRN'

            journal = post_journal(
                tenant_id=invoice.tenant_id,
                transaction_date=movement_date,
                reference_type=reference_type,
                reference_id=invoice.id,
                description=f"استلام بضاعة فاتورة {invoice.invoice_number} | {invoice.partner.name}"[:500],
                lines_data=lines_payload,
                branch_id=branch.id if branch else None,
                user=user if user and not getattr(user, 'is_anonymous', False) else None,
                idempotent=False,
            )

        # ── تحديث حالة الاستلام للفاتورة ──
        refresh_purchase_receipt_status(invoice)
        if journal is not None and not invoice.is_posted:
            invoice.is_posted = True
            invoice.journal = journal
            invoice.save(update_fields=['is_posted', 'journal'])
            if journal.reference_type == 'PURCHASE_INVOICE':
                from logistics.purchase_return_basis import store_posted_basis
                store_posted_basis(invoice)

        # مستند الإرسالية يوثّق ما استُلم في هذا النداء (بنوده وكمياته ومستودعاته).
        receipt = create_goods_receipt_document(
            invoice.tenant,
            invoice=invoice,
            lines=[{
                'item': p['item'],
                'product_id': p['item'].product_id,
                'quantity': p['qty'],
                'warehouse': p['warehouse'],
                'unit_price': p['unit_cost'],
                'replacement_quantity': p['rep'],
                'replacement_value': p['rep_value'],
                'movement': p.get('movement'),
            } for p in planned],
            branch=branch, user=user, receipt_date=receipt_date or movement_date,
            notes=notes, supplier_ref=supplier_ref, journal=journal,
            receipt=existing_receipt,
        )

        # الوحدات المُرقَّمة تدخل المخزن مع بضاعتها — لا قبل ذلك: بندٌ يحمل أرقاماً
        # ولم يُستلَم بعد ليس مخزوناً. مُطفأ ما لم تطلبه الشركة من إعدادات الشراء.
        # بعد إنشاء الإرسالية كي تحمل كل وحدة سطرها (`received_by_receipt_line`)،
        # فيحرّر إلغاؤها وحداتها هي بالضبط. الخطأ هنا يُرجع الذرّية كلها.
        line_by_mv = {ln.movement_id: ln for ln in receipt.lines.all()} if receipt else {}
        apply_purchase_serials(
            tenant=invoice.tenant,
            rows=[
                (p['item'], p['qty'], p['warehouse'],
                 line_by_mv.get(getattr(p.get('movement'), 'pk', None)))
                for p in planned
            ],
            reactivate_returned=reactivate_returned_serials,
        )

    logger.info(
        "Purchase invoice #%s received: %d movement(s), receipt_status=%s, journal=%s, receipt=%s",
        invoice.id, len(movements), invoice.receipt_status,
        journal.id if journal else None, receipt.receipt_number if receipt else None,
    )
    return {
        'movements': movements, 'journal': journal,
        'receipt_status': invoice.receipt_status, 'receipt': receipt,
    }


def create_standalone_goods_receipt(
    tenant, *, partner, lines, branch=None, user=None, receipt_date=None,
    notes='', supplier_ref='', receipt=None,
):
    """سند استلام مستقل — بضاعة وصلت قبل فاتورتها (GR/IR الكلاسيكي).

    lines: [{'product_id': int, 'quantity': Decimal, 'unit_price': Decimal,
             'warehouse_id': int}]

    القيد: مدين المخزون / دائن «بضاعة مُستلَمة لم تُفوتَر» (2110) — فحين تصل
    الفاتورة لاحقاً يُدين قيدُها الوسيطَ نفسه فيُصفَّر. بلا أسعار (استلام كمية
    فقط) ينعكس على المخزن دون قيد، كاستلام الفاتورة صفرية القيمة.
    """
    import datetime
    from inventory.models import Warehouse
    from inventory.services import record_stock_movement
    from accounting.services import post_journal
    from inventory.models import Product

    if not lines:
        raise ValidationError('حدّد المنتجات والكميات المستلمة.')
    if partner is None:
        raise ValidationError('حدّد المورد لسند الاستلام المستقل.')

    movement_date = receipt_date or timezone.localdate()
    tenant_id = getattr(tenant, 'TenantID', tenant)
    products = {
        p.id: p for p in Product.objects.filter(
            tenant_id=tenant_id,
            pk__in=[row.get('product_id') for row in lines if row.get('product_id')],
        )
    }

    from inventory.services import product_display_name

    planned = []
    total_value = Decimal('0')
    for raw in lines:
        product = products.get(int(raw.get('product_id') or 0))
        if product is None:
            raise ValidationError(f"المنتج {raw.get('product_id')} غير موجود في هذه الشركة.")
        name = product_display_name(product)
        try:
            qty = Decimal(str(raw.get('quantity', 0)))
        except Exception:
            raise ValidationError(f"كمية غير صالحة للمنتج «{name}».")
        if qty <= 0:
            continue
        try:
            unit_cost = Decimal(str(raw.get('unit_price', 0) or 0))
        except Exception:
            unit_cost = Decimal('0')
        wh = Warehouse.objects.filter(
            pk=raw.get('warehouse_id'), tenant_id=tenant_id,
        ).first()
        if not wh:
            raise ValidationError(f"المستودع المحدد للمنتج «{name}» غير موجود.")
        planned.append({
            'product': product, 'qty': qty, 'warehouse': wh, 'unit_cost': unit_cost,
        })
        total_value += (qty * unit_cost).quantize(DEC)

    if not planned:
        raise ValidationError('لا يوجد ما يُستلَم — تحقق من الكميات.')

    # السند المستقل لا يحمل أرقاماً تسلسلية: تحت «إجباري» يُرفض بدل أن يُدخل
    # مخزوناً غير متتبَّع يرفض البيعُ بيعه لاحقاً.
    from inventory.serials import assert_receipt_without_serials_allowed
    assert_receipt_without_serials_allowed(tenant_id, [p['product'] for p in planned])

    with transaction.atomic():
        journal = None
        doc = receipt
        if doc is None:
            # الرأس أولاً كي تحمل حركات المخزون مرجعه، ثم تُملأ بنوده بعد الحركات.
            doc = create_goods_receipt_document(
                tenant, invoice=None, partner=partner, lines=[], branch=branch,
                user=user, receipt_date=movement_date, notes=notes,
                supplier_ref=supplier_ref, allow_empty=True,
            )
        for p in planned:
            p['movement'] = record_stock_movement(
                product=p['product'],
                movement_type='IN',
                quantity=p['qty'],
                unit_cost=p['unit_cost'],
                reference_type='GOODS_RECEIPT',
                reference_id=(doc.id if doc else 0),
                partner=partner,
                movement_date=movement_date,
                notes=f"سند استلام | مستودع {p['warehouse'].name}",
                tenant=tenant,
                branch=branch,
                warehouse=p['warehouse'],
            )

        if total_value > 0:
            inventory_account = _resolve_inventory_account(tenant)
            gr_ir_account = _resolve_gr_ir_account(tenant)
            journal = post_journal(
                tenant_id=tenant_id,
                transaction_date=movement_date,
                reference_type='GOODS_RECEIPT',
                reference_id=doc.id,
                description=f"سند استلام {doc.receipt_number} | {partner.name}"[:500],
                lines_data=[
                    {'account': inventory_account.id, 'debit': total_value,
                     'credit': Decimal('0'), 'partner': None,
                     'description': f"مخزون مستلَم — {doc.receipt_number}"[:500]},
                    {'account': gr_ir_account.id, 'debit': Decimal('0'),
                     'credit': total_value, 'partner': None,
                     'description': f"بضاعة مستلَمة لم تُفوتَر — {doc.receipt_number}"[:500]},
                ],
                branch_id=branch.id if branch else None,
                user=user if user and not getattr(user, 'is_anonymous', False) else None,
                idempotent=False,
            )

        create_goods_receipt_document(
            tenant, invoice=None, partner=partner,
            lines=[{
                'item': None,
                'product_id': p['product'].id,
                'quantity': p['qty'],
                'warehouse': p['warehouse'],
                'unit_price': p['unit_cost'],
                'movement': p['movement'],
            } for p in planned],
            branch=branch, user=user, receipt_date=movement_date, notes=notes,
            supplier_ref=supplier_ref, journal=journal, receipt=doc,
        )

    logger.info(
        'Standalone goods receipt %s: %d line(s), value=%s, journal=%s',
        doc.receipt_number, len(planned), total_value, journal.id if journal else None,
    )
    return {'receipt': doc, 'journal': journal, 'movements': [p['movement'] for p in planned]}


def detach_void_goods_returns(receipt_ids, *, tenant_id: int) -> list[int]:
    """يفكّ ربط مرتجعات الإرسالية الملغاة بالإرساليات قبل حذفها دون مساس بسجلّها التاريخي."""
    from django.db.models import Q
    from ..models import GoodsReturn, GoodsReturnLine

    clean_ids = sorted({int(rid) for rid in receipt_ids if rid is not None})
    if not clean_ids:
        return []

    void_ids = list(
        GoodsReturn.objects.filter(tenant_id=tenant_id, status=GoodsReturn.STATUS_VOID)
        .filter(
            Q(receipt_id__in=clean_ids) | Q(lines__receipt_line__receipt_id__in=clean_ids)
        )
        .distinct()
        .values_list('id', flat=True)
    )
    if void_ids:
        GoodsReturnLine.objects.filter(
            tenant_id=tenant_id,
            goods_return_id__in=void_ids,
            receipt_line__receipt_id__in=clean_ids,
        ).update(receipt_line=None)
        GoodsReturn.objects.filter(
            tenant_id=tenant_id,
            pk__in=void_ids,
            receipt_id__in=clean_ids,
        ).update(receipt=None)
    return void_ids


def detach_void_goods_returns_from_invoice(*, tenant_id: int, invoice_id=None, item_ids=()) -> list[int]:
    """يفكّ ربط مرتجعات الإرسالية الملغاة ببنود فاتورة الشراء أو بالفاتورة قبل حذفها.

    شقيق `detach_void_goods_returns` للحذف من جهة الفاتورة: `GoodsReturn.invoice` و
    `GoodsReturnLine.item` محميّان (PROTECT)، فمرتجعٌ ملغى كان يُسقط حذف فاتورةٍ مسودة أو
    حذف بندٍ منها بعد إلغاء ترحيلها بخطأ 500. الملغى يبقى سجلاً تاريخياً: سطره بلا بند
    (المنتج والكمية باقيان) ورأسه بلا فاتورة. والمرتجع غير الملغى (مسودة/مرحّل) يرفض
    الحذف برسالةٍ تسمّيه بدل كسر سجلّه.

    item_ids: بنود ستُحذف. invoice_id: فاتورة ستُحذف كلها (بنودها ضمناً).
    """
    from django.db.models import Q
    from ..models import GoodsReturn, GoodsReturnLine

    clean_items = sorted({int(i) for i in item_ids if i is not None})
    line_q = Q(item_id__in=clean_items) if clean_items else Q(pk__in=[])
    if invoice_id is not None:
        line_q |= Q(item__invoice_id=invoice_id)
    grr_q = Q(pk__in=GoodsReturnLine.objects.filter(tenant_id=tenant_id).filter(line_q)
              .values('goods_return_id'))
    if invoice_id is not None:
        grr_q |= Q(invoice_id=invoice_id)
    linked = list(
        GoodsReturn.objects.filter(tenant_id=tenant_id).filter(grr_q)
        .order_by('id').values_list('id', 'status', 'return_number')
    )
    active = [r for r in linked if r[1] != GoodsReturn.STATUS_VOID]
    if active:
        logger.warning(
            'invoice/item delete blocked: invoice=%s items=%s by goods return %s (%s)',
            invoice_id, clean_items, active[0][2], active[0][1],
        )
        step = "احذف مسودته أولاً." if active[0][1] == GoodsReturn.STATUS_DRAFT else "ألغِه أولاً."
        raise ValidationError(
            f"لا يمكن الحذف: مرتجع الإرسالية {active[0][2]} مرتبط بهذه الفاتورة أو "
            f"بنودها — {step}"
        )
    void_ids = [r[0] for r in linked]
    if void_ids:
        GoodsReturnLine.objects.filter(
            tenant_id=tenant_id, goods_return_id__in=void_ids,
        ).filter(line_q).update(item=None)
        if invoice_id is not None:
            GoodsReturn.objects.filter(
                tenant_id=tenant_id, pk__in=void_ids, invoice_id=invoice_id,
            ).update(invoice=None)
    return void_ids


def _goods_return_blocking_step(goods_return) -> str:
    """الخطوة المطلوبة قبل إلغاء إرسالية يمنعها مرتجع: المسودة تُحذف والمرحّل يُلغى."""
    from ..models import GoodsReturn

    if goods_return.status == GoodsReturn.STATUS_DRAFT:
        return f"احذف مسودة مرتجع الإرسالية {goods_return.return_number} أولاً."
    return f"ألغِ مرتجع الإرسالية {goods_return.return_number} أولاً."


def void_goods_receipt(receipt, *, user=None):
    """يعكس أثر إرسالية واحدة: حركاتها وقيدها وكمياتها المستلمة — دون غيرها.

    التتبّع عبر `GoodsReceiptLine.movement`، فلا تُمسّ إرساليات أخرى لنفس
    الفاتورة (بخلاف الحذف بالمرجع الذي يطالها كلها).
    """
    from accounting.models import JournalHeader
    from accounting.services import assert_dates_open_for_unpost
    from django.db.models import Q
    from inventory.models import StockMovement
    from inventory.serials import release_purchase_serials
    from inventory.services import (
        _assert_layers_not_consumed_elsewhere,
        _recompute_product_stock,
        _reverse_provisional_reconciliations,
        _unlayered_inbound_quantities,
    )
    from ..models import GoodsReceipt, GoodsReturn, PurchaseInvoice, PurchaseInvoiceItem

    with transaction.atomic():
        # أقفال §10.1.3 بالترتيب الثابت: الفاتورة ← بنودها بالـid ← المرتجعات ← الإرسالية
        invoice = None
        items_by_id: dict[int, PurchaseInvoiceItem] = {}
        if receipt.invoice_id:
            invoice = PurchaseInvoice.objects.select_for_update().get(
                pk=receipt.invoice_id, tenant_id=receipt.tenant_id,
            )
            items_by_id = {
                it.id: it
                for it in PurchaseInvoiceItem.objects.select_for_update()
                .filter(invoice_id=invoice.id)
                .order_by('id')
            }
        grr_ids = list(
            GoodsReturn.objects.filter(tenant_id=receipt.tenant_id).filter(
                Q(receipt_id=receipt.pk) | Q(lines__receipt_line__receipt_id=receipt.pk)
            ).distinct().values_list('id', flat=True)
        )
        linked_grrs = (
            list(
                GoodsReturn.objects.select_for_update()
                .filter(tenant_id=receipt.tenant_id, pk__in=grr_ids).order_by('id')
            )
            if grr_ids else []
        )
        receipt = GoodsReceipt.objects.select_for_update().select_related('journal').get(pk=receipt.pk, tenant_id=receipt.tenant_id)
        # إرسالية مستقلة بلا فاتورة: قراءة المرتجعات أعلاه سبقت أي قفل، فمرتجعٌ أُنشئ
        # بينها وبين قفل الإرسالية لم يُرَ. تُعاد القراءة بعد القفل (دون قلب ترتيب الأقفال).
        new_grr_ids = set(
            GoodsReturn.objects.filter(tenant_id=receipt.tenant_id).filter(
                Q(receipt_id=receipt.pk) | Q(lines__receipt_line__receipt_id=receipt.pk)
            ).distinct().values_list('id', flat=True)
        ) - set(grr_ids)
        if new_grr_ids:
            fresh = GoodsReturn.objects.filter(
                tenant_id=receipt.tenant_id, pk__in=new_grr_ids,
            ).order_by('id').first()
            logger.warning(
                'goods receipt void blocked: receipt=%s invoice=%s/%s new goods return %s',
                receipt.receipt_number, invoice.id if invoice else None,
                invoice.invoice_number if invoice else None, fresh.return_number,
            )
            raise ValidationError(_goods_return_blocking_step(fresh))

        # حارس مرتجعات الإرسالية: الفعّالة (مسودة/مرحّلة) تمنع الإلغاء مع التسمية (حالة 16)،
        # والملغاة يُفكّ ربطها بالإرسالية قبل حذف الإرسالية فتبقى سجلاً تاريخياً.
        active_grrs = [g for g in linked_grrs if g.status != GoodsReturn.STATUS_VOID]
        if active_grrs:
            logger.warning(
                'goods receipt void blocked: receipt=%s invoice=%s/%s goods return %s (%s)',
                receipt.receipt_number, invoice.id if invoice else None,
                invoice.invoice_number if invoice else None,
                active_grrs[0].return_number, active_grrs[0].status,
            )
            raise ValidationError(_goods_return_blocking_step(active_grrs[0]))
        detach_void_goods_returns([receipt.pk], tenant_id=receipt.tenant_id)

        lines = list(receipt.lines.select_related('item', 'product', 'movement'))
        movement_ids = [l.movement_id for l in lines if l.movement_id]
        products = {l.product_id: l.product for l in lines if l.product_id}

        movements = list({l.movement_id: l.movement for l in lines if l.movement_id}.values())
        # الإلغاءُ يحذف القيدَ والحركات — تعديلٌ على الفترة كإلغاء الترحيل (THA-184).
        assert_dates_open_for_unpost(
            receipt.tenant_id,
            {m.movement_date for m in movements}
            | ({receipt.journal.transaction_date} if receipt.journal_id else set()),
            f"الإرسالية {receipt.receipt_number}",
        )
        # حذفُ الحركة يمحو طبقتها وصفوفَ استهلاك مبيعاتٍ لاحقة معها (CASCADE) —
        # فبضاعةٌ بيعت منها تمنع الإلغاء، كإلغاء ترحيل فاتورة الشراء نفسِها.
        _assert_layers_not_consumed_elsewhere(movement_ids)
        unlayered_inbound = _unlayered_inbound_quantities(movements)

        # الوحدات المُرقَّمة تخرج مع بضاعتها بثلاث خطوات: (1) التي أدخلتها أسطر هذه الإرسالية
        # بعينها (`received_by_receipt_line`)، (2) ثم للباقي وحداتٌ قديمة بلا رابط ما زالت
        # `in_stock` (الأحدث أولاً)، (3) ثم بلا رابط بأي حالةٍ أخرى لا يحبسها مرتجع إرسالية،
        # فيسمّيها الحارس ويرفض — لا بيع لوحدة يُمحى أصلها. وما بقي نقصٌ مشروع يُسجَّل
        # تحذيراً للبند الذي له وحداتٌ مرقّمة فقط (البند بلا أرقام لا يُسجّل شيئاً).
        quantities_by_item: dict[int, Decimal] = {}
        for line in lines:
            if not line.item_id:
                continue
            quantities_by_item[line.item_id] = (
                quantities_by_item.get(line.item_id, Decimal('0'))
                + Decimal(str(line.quantity or 0))
            )
        if quantities_by_item:
            release_purchase_serials(
                tenant_id=receipt.tenant_id,
                quantities_by_item=quantities_by_item,
                document_label=f"إلغاء الإرسالية {receipt.receipt_number}",
                receipt_line_ids=[l.id for l in lines],
            )

        if movement_ids:
            # ما سدّته من طبقاتٍ مؤقّتة يُفتح، وقيدُ فرقه يُحذف — قبل حذف الحركة.
            _reverse_provisional_reconciliations(movements)
            StockMovement.objects.filter(pk__in=movement_ids).delete()

        # قيد هذه الإرسالية وحدها (قد تشترك عدة إرساليات في مرجع الفاتورة).
        if receipt.journal_id:
            JournalHeader.objects.filter(pk=receipt.journal_id).delete()

        if invoice is not None:
            for line in lines:
                if line.item_id is None:
                    continue
                item = items_by_id.get(line.item_id) or line.item
                item.received_quantity = max(
                    Decimal('0'),
                    Decimal(str(item.received_quantity or 0)) - Decimal(str(line.quantity or 0)),
                )
                item.save(update_fields=['received_quantity'])

        receipt_id = receipt.id
        receipt_number = receipt.receipt_number
        receipt.delete()

        for product in products.values():
            _recompute_product_stock(product, unlayered_inbound=unlayered_inbound.get(product.pk))

        if invoice is not None:
            refresh_purchase_receipt_status(invoice)

    logger.info(
        'Goods receipt %s (#%s) voided: %d movement(s) reversed',
        receipt_number, receipt_id, len(movement_ids),
    )
    return {'movements_reversed': len(movement_ids)}
