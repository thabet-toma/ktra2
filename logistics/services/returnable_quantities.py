"""بنود فاتورة الشراء القابلة للإرجاع وكمياتها، ومرتجعات قديمة لم تُسنَد لبنودها."""

from decimal import Decimal, ROUND_HALF_UP

from accounting.models import Account

from .common import (
    GR_IR_ACCOUNT_CODE,
    QTY,
)
from .return_guards import (
    _is_international_return,
    _international_invoice_mode_eligible,
)


def _unbackfilled_legacy_returned_by_item(
    original_invoice, items: list | None = None,
) -> dict[int, Decimal]:
    """تحسب كميات مرتجعات `legacy_combined` المرحّلة غير المُسنَدة بعد، موزَّعةً على بنود الأصل."""
    from decimal import Decimal as _D
    from ..models import PurchaseInvoice, PurchaseInvoiceItem, PurchaseReturnBackfill

    if original_invoice is None:
        return {}
    if items is None:
        items = list(original_invoice.items.order_by('id'))
    if not items:
        return {}

    legacy_items = list(
        PurchaseInvoiceItem.objects.filter(
            invoice__tenant_id=original_invoice.tenant_id,
            invoice__original_invoice=original_invoice,
            invoice__is_return=True,
            invoice__is_posted=True,
            invoice__return_mode=PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED,
        ).order_by('id')
    )
    if not legacy_items:
        return {}

    legacy_item_ids = [rit.id for rit in legacy_items]
    applied_legacy_item_ids = set(
        PurchaseReturnBackfill.objects.filter(
            tenant_id=original_invoice.tenant_id,
            status=PurchaseReturnBackfill.STATUS_APPLIED,
            field='returned_quantity',
            source_return_item_id__in=legacy_item_ids,
        ).values_list('source_return_item_id', flat=True)
    )

    items_by_id = {it.id: it for it in items}
    extra_returned: dict[int, _D] = {}
    for rit in legacy_items:
        if rit.id in applied_legacy_item_ids:
            continue
        q_ret = _D(str(rit.quantity or 0)).quantize(QTY)
        if q_ret <= 0:
            continue
        if rit.return_of_item_id and rit.return_of_item_id in items_by_id:
            extra_returned[rit.return_of_item_id] = (
                extra_returned.get(rit.return_of_item_id, _D('0')) + q_ret
            )
        elif rit.product_id:
            matching = [it for it in items if it.product_id == rit.product_id]
            rem = q_ret
            for idx, it in enumerate(matching):
                if rem <= 0:
                    break
                already_c = _D(str(it.returned_quantity or 0)) + extra_returned.get(it.id, _D('0'))
                cap = max(_D(str(it.quantity or 0)) - already_c, _D('0'))
                take = rem if idx == len(matching) - 1 else min(rem, cap)
                if take > 0:
                    extra_returned[it.id] = extra_returned.get(it.id, _D('0')) + take
                    rem -= take
    return extra_returned


def _is_pre_gr_ir_item(item, gr_ir_acc_id) -> bool:
    """بند بضاعة في فاتورة قديمة رُحّلت قبل وسيط الاستلام (2110).

    بلا `expense_account` ومرحَّلٌ على حسابٍ غير وسيط الاستلام — الحالة التي يعيدها
    `_create_invoice_mode_return` إلى `legacy_combined`. المصدر الوحيد للشرط: يستدعيه
    الإنشاء والتنبؤ (`returnable_lines_for_invoice`) معاً كي لا يفترقا.

    يأخذ **رقم** حساب 2110 لا كائنه: التنبؤ يقرأ الحساب قراءةً فقط، وإن غاب فكل بندٍ
    مرحَّل على حساب وبلا حساب مصروف «قبل GR/IR» — وهو ما سيفعله الإنشاء فعلاً حين
    يُنشئ 2110 جديداً لا يطابق أيّ `posted_account_id` قديم.
    """
    return (
        item.expense_account_id is None
        and item.posted_account_id is not None
        and item.posted_account_id != gr_ir_acc_id
    )


def returnable_lines_for_invoice(original_invoice):
    """W6 + PRET-M3b: بنود الفاتورة الأصلية القابلة للإرجاع، صفّاً لكل بندٍ أصلي.

    تعيد لكل بند: `return_of_item`, `product`, `name`, `Q`, `R`, `C`, `U` (مقصوصاً عند 0),
    `returnable` (= Q − C), `locked_unit_price` (`posted_net_base / Q` نصّاً أو `None`),
    `return_mode` (ما سيُنشئه `create_purchase_return` لهذا البند: `invoice` أو
    `legacy_combined` — الدولية المؤهَّلة كلها `invoice` وغير المؤهَّلة كلها
    `legacy_combined`، والمحلية البند قبل GR/IR وحده `legacy_combined`)،
    ومفاتيح التوافق السابقة (`invoiced_qty`, `returned_qty`, `remaining_qty`, `unit_price`).
    تحتسب C من `returned_quantity` (مرتجعات الفاتورة المرحّلة والقديم المجمّع المُسنَد)
    مع إضافة أيّ مرتجعات `legacy_combined` مرحّلة غير مُسنَدة بعد دون ازدواج.
    قراءةٌ فقط: تقرأ 2110 إن وُجد ولا تُنشئه ولا تفشل على تعارض رمزه.
    """
    from decimal import Decimal as _D
    from inventory.services import product_display_name

    if original_invoice is None:
        return []

    items = list(original_invoice.items.select_related('product').order_by('id'))
    if not items:
        return []

    from ..models import PurchaseInvoice

    international = _is_international_return(original_invoice)
    international_eligible = (
        _international_invoice_mode_eligible(original_invoice) if international else False
    )
    # قراءةٌ فقط: لا `_resolve_gr_ir_account` هنا كي لا تُنشئ حساباً أو تُسقط على تعارض رمزه.
    gr_ir_acc_id = None
    if not international:
        gr_ir_acc = Account.objects.filter(
            tenant=original_invoice.tenant, code=GR_IR_ACCOUNT_CODE,
        ).first()
        gr_ir_acc_id = gr_ir_acc.id if gr_ir_acc else None

    extra_returned = _unbackfilled_legacy_returned_by_item(original_invoice, items)

    zero_q = _D('0').quantize(QTY)
    out = []
    for it in items:
        q = _D(str(it.quantity or 0)).quantize(QTY)
        r_recv = _D(str(it.received_quantity or 0)).quantize(QTY)
        c_ret = (_D(str(it.returned_quantity or 0)) + extra_returned.get(it.id, _D('0'))).quantize(QTY)
        u_raw = (q - c_ret - r_recv).quantize(QTY)
        u_clipped = u_raw if u_raw > 0 else zero_q
        returnable_raw = (q - c_ret).quantize(QTY)
        returnable = returnable_raw if returnable_raw > 0 else zero_q

        if it.posted_net_base is not None and q > 0:
            locked_unit_price = str(
                (_D(str(it.posted_net_base)) / q).quantize(QTY, rounding=ROUND_HALF_UP)
            )
        else:
            locked_unit_price = None

        display_unit_price = (
            locked_unit_price if locked_unit_price is not None
            else str(_D(str(it.unit_price or 0)))
        )
        name = it.name or (product_display_name(it.product) if it.product_id else str(it.id))
        if international:
            return_mode = (
                PurchaseInvoice.RETURN_MODE_INVOICE if international_eligible
                else PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED
            )
        elif _is_pre_gr_ir_item(it, gr_ir_acc_id):
            return_mode = PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED
        else:
            return_mode = PurchaseInvoice.RETURN_MODE_INVOICE
        out.append({
            'return_of_item': it.id,
            'product': it.product_id,
            'name': name,
            'Q': str(q),
            'R': str(r_recv),
            'C': str(c_ret),
            'U': str(u_clipped),
            'returnable': str(returnable),
            'locked_unit_price': locked_unit_price,
            'return_mode': return_mode,
            'invoiced_qty': str(q),
            'returned_qty': str(c_ret),
            'remaining_qty': str(returnable),
            'unit_price': display_unit_price,
        })
    return out
