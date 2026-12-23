"""حرّاس مرتجع الفاتورة وشروط الأهلية وأساس العكس التراكمي."""

import logging
from decimal import Decimal

from django.core.exceptions import ValidationError

from .common import (
    DEC,
    QTY,
    _fmt_qty,
)
from .warehouses import (
    _resolve_inventory_account,
    _resolve_vat_input_account,
)
from .goods_clearing import open_goods_clearing

logger = logging.getLogger(__name__)


def _is_international_return(original_invoice) -> bool:
    from ..models import PurchaseInvoice
    return (
        original_invoice is not None
        and original_invoice.invoice_type == PurchaseInvoice.INVOICE_TYPE_INTERNATIONAL
    )


def _international_invoice_mode_eligible(original_invoice) -> bool:
    """هل الفاتورة الأصلية دولية مرّت بوسيط الاستلام 2110 فتُرجَع بوضع الفاتورة؟

    السعر الفعلي ≠ 1 يجعلها غير مؤهَّلة فتبقى على المسار القديم كما قبل M3d-2c.
    الأهلية = دولية + سعر فعلي = 1 + وسيط 2110 + حصص مورد مجمّدة + لا مرتجع قديم مرحّل؛
    فما رُحّل قبل تجميد الحصص (لا حصّة على أي بند) وما عليه مرتجع قديم مرحّل يبقى `legacy_combined`.
    الحصص الجزئية (بعض البنود بلا حصّة) تبقى مؤهَّلة فيرفضها حارس الحصص (بيانات تالفة لا تُخفى).
    """
    from ..models import PurchaseInvoice, PurchaseInvoiceItem

    if not _is_international_return(original_invoice):
        return False
    if _invoice_effective_exchange_rate(original_invoice) != Decimal('1'):
        return False
    if not PurchaseInvoiceItem.objects.filter(
        invoice_id=original_invoice.id,
        invoice__tenant_id=original_invoice.tenant_id,
        posted_supplier_base__isnull=False,
    ).exists():
        return False
    if _posted_return_numbers_on_original(
        original_invoice, PurchaseInvoice.RETURN_MODE_LEGACY_COMBINED,
    ):
        return False
    _acc, total_2110_debit, _open = open_goods_clearing(original_invoice)
    return Decimal(str(total_2110_debit or 0)) > Decimal('0')


def _international_return_split(original_invoice, returned_value: Decimal) -> dict:
    """مرتجع الفاتورة الدولية = عكسُ قيدها **بنسبته**، لا الإجمالي المحمَّل على المورد.

    قيد الدولية: Dr بضاعة بالمحمَّل (+ض.مدخلات) / Cr المورد بحصّته وحدها، وCr حسابات
    الشحن والتخليص والنقل بحصصها (`accruals.import_invoice_accrual_credits`). المرتجع
    يعكس كل سطرٍ دائن بالنسبة f = قيمة المرتجع المحمَّلة ÷ بضاعة الفاتورة المحمَّلة:
    Dr المورد f×حصّته وDr كل حساب استحقاق f×حصّته (تكلفةٌ لا تُستردّ من الوكيل والمخلّص
    فتعود مصروفاً)، وCr المخزون f×البضاعة وCr ض.المدخلات f×ضريبتها. كان يدين ذمّة
    المورد بالمحمَّل كاملاً — حصص الغير ليست دَيناً عليه.

    يُرجع {'lines', 'supplier', 'inventory', 'vat'} بعملة الفاتورة؛ الفرق التقريبي على سطر
    المورد فيبقى القيد متوازناً.
    """
    from accounting.models import JournalLine

    if not original_invoice.is_posted or not original_invoice.journal_id:
        raise ValidationError(
            "رحّل الفاتورة الدولية قبل مرتجعها — المرتجع يعكس قيدها بنسبة ما يُرجَع.")
    goods = sum(
        (Decimal(str(it.quantity or 0)) * Decimal(str(it.unit_price or 0))
         for it in original_invoice.items.all()),
        Decimal('0'),
    )
    if goods <= 0:
        raise ValidationError("الفاتورة الدولية بلا قيمة بضاعة — لا نسبة يُعكس بها المرتجع.")
    ratio = Decimal(str(returned_value)) / goods

    tenant = original_invoice.tenant
    inventory_account = _resolve_inventory_account(tenant)
    vat_account_id = _resolve_vat_input_account(tenant).id
    supplier_id = original_invoice.partner_id
    lines, supplier_line = [], None
    supplier_credit = supplier_usd = supplier_code = None
    inventory = vat = Decimal('0')
    for account_id, partner_id, debit, credit, amount_currency, currency_code in JournalLine.objects.filter(
        journal_id=original_invoice.journal_id,
    ).order_by('id').values_list(
        'account_id', 'partner_id', 'debit', 'credit', 'amount_currency', 'currency_code',
    ):
        debit, credit = Decimal(str(debit or 0)), Decimal(str(credit or 0))
        if credit > 0:
            line = {'account': account_id, 'debit': (credit * ratio).quantize(DEC),
                    'credit': Decimal('0'), 'partner': partner_id}
            lines.append(line)
            if partner_id == supplier_id and supplier_line is None:
                supplier_line = line
                supplier_credit, supplier_usd, supplier_code = credit, amount_currency, currency_code
        elif account_id == vat_account_id:
            vat += debit * ratio
        else:
            # البضاعة (أو وسيط الاستلام في قيد الفاتورة) تخرج من المخزون فعلاً.
            inventory += debit * ratio
    if supplier_line is None:
        raise ValidationError("قيد الفاتورة الدولية بلا سطر ذمّة لمورّدها — تعذّر عكسه بنسبته.")
    inventory, vat = inventory.quantize(DEC), vat.quantize(DEC)
    lines.append({'account': inventory_account.id, 'debit': Decimal('0'), 'credit': inventory,
                  'partner': None})
    if vat > 0:
        lines.append({'account': vat_account_id, 'debit': Decimal('0'), 'credit': vat,
                      'partner': None})
    # التقريب على سطر المورد: مجموع المدين = مجموع الدائن بالضبط.
    supplier_line['debit'] += (inventory + vat) - sum((l['debit'] for l in lines), Decimal('0'))
    if supplier_usd is not None and supplier_line['debit'] > 0:
        # دولار المرتجع بنسبة شيكله من دائن الفاتورة — النسبة نفسها التي عُكس بها.
        supplier_line['amount_currency'] = (
            -Decimal(str(supplier_usd)) * supplier_line['debit'] / supplier_credit
        ).quantize(DEC)
        supplier_line['currency_code'] = supplier_code
    lines = [l for l in lines if l['debit'] > 0 or l['credit'] > 0]
    return {'lines': lines, 'supplier': supplier_line['debit'], 'inventory': inventory, 'vat': vat}


def _lock_invoice_return_context(
    *, tenant_id: int, original_id: int | None, return_id: int | None = None,
):
    """أقفال §10.1.3 بالترتيب الثابت: الفاتورة الأصلية ← بنودها بالـid ← مستند المرتجع."""
    from ..models import PurchaseInvoice, PurchaseInvoiceItem

    original = None
    orig_items_by_id: dict[int, PurchaseInvoiceItem] = {}
    if original_id is not None:
        original = (
            PurchaseInvoice.objects.select_for_update()
            .select_related('tenant', 'partner', 'currency', 'journal')
            .filter(pk=original_id, tenant_id=tenant_id)
            .first()
        )
        orig_items_by_id = {
            it.id: it
            for it in PurchaseInvoiceItem.objects.filter(
                invoice_id=original_id, invoice__tenant_id=tenant_id,
            )
            .order_by('id')
            .select_for_update()
            .select_related('product', 'posted_account', 'expense_account')
        }

    ret_inv = None
    if return_id is not None:
        ret_inv = (
            PurchaseInvoice.objects.select_for_update()
            .select_related('tenant', 'partner', 'currency')
            .filter(pk=return_id, tenant_id=tenant_id)
            .first()
        )
    return original, orig_items_by_id, ret_inv


def _assert_invoice_return_original_and_supplier(original, return_partner_id) -> None:
    """يرفض مرتجع الفاتورة لأصلٍ مرتجع أو غير مرحّل، أو لمورّدٍ غير مورّد الأصل.

    يسبق حارس الأساس لتكون الرسالة صادقة (أصلٌ لم يُرحَّل قطّ ليس «أعد ترحيله»)،
    وفحص المورّد مالي: Dr ذمم المورّد يُقيَّد على مورّد المرتجع، فمورّدٌ آخر يُخفّض
    ذمّته هو ويُبقي ذمّة مورّد الأصل كاملة.
    """
    if getattr(original, 'is_return', False):
        raise ValidationError("لا يمكن إنشاء مرتجع فاتورة لمستند مرتجع.")
    if not original.is_posted:
        raise ValidationError(
            f"الفاتورة الأصلية {original.invoice_number} غير مرحّلة: "
            "رحّلها أولاً ثم أنشئ مرتجع الفاتورة."
        )
    if return_partner_id != original.partner_id:
        raise ValidationError(
            "مورد مرتجع الفاتورة يجب أن يطابق مورد الفاتورة الأصلية "
            f"{original.invoice_number}."
        )


def _assert_invoice_return_basis_valid(original, involved_items) -> None:
    """حارس §10.5: يرفض المرتجع إن كان أساس أي بندٍ فارغاً أو لا يطابق قيد الأصل."""
    from logistics import purchase_return_basis as prb

    has_null = any(
        it.posted_account_id is None
        or it.posted_net_base is None
        or it.posted_tax_base is None
        or it.posted_clearing_base is None
        for it in involved_items
    )
    matched = False
    if not has_null:
        basis = prb.compute_invoice_line_basis(original)
        matched, _reason = prb.basis_matches_journal(original, basis)
    if has_null or not matched:
        logger.warning(
            "Purchase return basis guard blocked: PURCHASE_INVOICE:%s",
            original.id,
        )
        raise ValidationError(
            f"لا يوجد أساس عكسٍ مطابقٌ لقيد الفاتورة الأصلية {original.invoice_number}: "
            "ألغِ ترحيلها وأعد ترحيلها ثم أنشئ المرتجع"
        )


def _invoice_effective_exchange_rate(original) -> Decimal:
    """السعر الفعلي للفاتورة: سعرها، ويغلبه سعر قيدها إن كان ≠ 1."""
    rate = Decimal(str(original.exchange_rate or 1))
    if original.journal_id and getattr(original, 'journal', None) is not None:
        j_rate = Decimal(str(original.journal.exchange_rate or rate))
        if j_rate != Decimal('1'):
            rate = j_rate
    return rate


def _assert_invoice_return_local_base_currency(original) -> None:
    """يرفض مرتجع الفاتورة لغير عملة الأساس (سعر صرف ≠ 1) حتى دعم العملة الأجنبية."""
    if _invoice_effective_exchange_rate(original) != Decimal('1'):
        raise ValidationError("مرتجع الفاتورة لفاتورةٍ بعملة أجنبية غير مدعوم بعد.")


def _assert_no_capitalized_goods_charges(
    original, orig_items_by_id: dict, involved_items,
) -> None:
    """يرفض مرتجع الفاتورة لبنود البضاعة إن اختلفت Σ 2110 عن Σ الصافي (رسوم/عمولة/ضريبة مرسملة).

    إن تساويا فالفرق تقريب توزيعٍ فقط ويُعكس كل بندٍ بحصّته من 2110. بنود المصروف تبقى مسموحة.
    """
    if not any(it.expense_account_id is None for it in involved_items):
        return
    goods_items = [it for it in orig_items_by_id.values() if it.expense_account_id is None]
    if not goods_items:
        return

    derived_basis = None
    total_clearing = Decimal('0.00')
    total_net = Decimal('0.00')
    for it in goods_items:
        if it.posted_clearing_base is not None and it.posted_net_base is not None:
            total_clearing += Decimal(str(it.posted_clearing_base)).quantize(DEC)
            total_net += Decimal(str(it.posted_net_base)).quantize(DEC)
        else:
            if derived_basis is None:
                from logistics import purchase_return_basis as prb
                derived_basis = prb.compute_invoice_line_basis(original)
            lb = derived_basis.get(it.id)
            if lb is None:
                raise ValidationError(
                    f"لا يوجد أساس عكسٍ مطابقٌ لقيد الفاتورة الأصلية {original.invoice_number}: "
                    "ألغِ ترحيلها وأعد ترحيلها ثم أنشئ المرتجع"
                )
            total_clearing += Decimal(str(lb.clearing_base)).quantize(DEC)
            total_net += Decimal(str(lb.net_base)).quantize(DEC)

    if total_clearing.quantize(DEC) != total_net.quantize(DEC):
        raise ValidationError(
            "الفاتورة الأصلية تحمل رسوماً أو عمولة أو ضريبة مرسملة على البضاعة؛ "
            "مرتجع الفاتورة لبنود البضاعة فيها غير مدعوم بعد."
        )


def _assert_international_supplier_shares_valid(original, involved_items) -> dict | None:
    """حارس حصّة المورد للدولية المؤهَّلة: يرفض نقص `posted_supplier_base` أو عملته عند وجودها."""
    from logistics import purchase_return_basis as prb

    supplier_row = prb.find_international_supplier_credit_line(original)
    missing_base = any(it.posted_supplier_base is None for it in involved_items)
    has_supplier_fx = (
        supplier_row is not None
        and abs(Decimal(str(supplier_row.get('amount_currency') or 0)).quantize(DEC)) > Decimal('0.00')
    )
    missing_fx = has_supplier_fx and any(
        it.posted_supplier_amount_currency is None for it in involved_items
    )
    if missing_base or missing_fx:
        logger.warning(
            "Purchase return international supplier share guard blocked: PURCHASE_INVOICE:%s",
            original.id,
        )
        raise ValidationError(
            f"لا توجد حصّة مورّد مخزَّنة لقيد الفاتورة الدولية {original.invoice_number}: "
            "ألغِ ترحيل الفاتورة وأعد ترحيلها ثم أنشئ المرتجع."
        )
    # حصصٌ مجمّدة بلا سطر مورد في قيد الأصل = تغيّر حساب المورد المربوط بعد الترحيل؛ يُرفض قبل أي قيد.
    if supplier_row is None:
        logger.warning(
            "Purchase return international supplier account guard blocked: PURCHASE_INVOICE:%s PARTNER:%s",
            original.id, original.partner_id,
        )
        raise ValidationError(
            f"حساب المورد المربوط لا يطابق حسابه في قيد الفاتورة الدولية {original.invoice_number} "
            "(تغيّر بعد ترحيلها): أعِد ربط المورد بحسابه السابق، أو ألغِ ترحيل الفاتورة وأعد ترحيلها "
            "ثم أنشئ المرتجع."
        )
    # مبلغٌ بعملة أجنبية بلا رمز عملة يسقط لاحقاً في post_journal برسالة عامة؛ يُرفض هنا بسببه وخطوته.
    if has_supplier_fx and not (supplier_row.get('currency_code') or '').strip():
        logger.warning(
            "Purchase return international supplier currency code guard blocked: PURCHASE_INVOICE:%s",
            original.id,
        )
        raise ValidationError(
            f"رمز عملة حصّة المورد غير محدّد في قيد الفاتورة الدولية {original.invoice_number}: "
            "ألغِ ترحيل الفاتورة وأعد ترحيلها ثم أنشئ المرتجع."
        )
    return supplier_row


def _posted_return_numbers_on_original(original, return_mode: str) -> list[str]:
    """أرقام المرتجعات المرحّلة على الأصل بوضعٍ بعينه (الشركة نفسها)."""
    from ..models import PurchaseInvoice

    return list(
        PurchaseInvoice.objects.filter(
            tenant_id=original.tenant_id,
            original_invoice_id=original.id,
            is_return=True,
            is_posted=True,
            return_mode=return_mode,
        )
        .order_by('id')
        .values_list('invoice_number', flat=True)
    )


def _assert_no_invoice_return_on_international_original(original) -> None:
    """يرفض ترحيل مرتجع `legacy_combined` للدولية إن وُجد على الأصل مرتجع فاتورة مرحّل."""
    from ..models import PurchaseInvoice

    invoice_nums = _posted_return_numbers_on_original(
        original, PurchaseInvoice.RETURN_MODE_INVOICE,
    )
    if invoice_nums:
        joined = '، '.join(invoice_nums)
        logger.warning(
            "Legacy return post blocked by invoice-mode return on international original: "
            "PURCHASE_INVOICE:%s invoice_mode=%s",
            original.id, joined,
        )
        raise ValidationError(
            f"للفاتورة الدولية {original.invoice_number} مرتجعُ فاتورة مرحّل ({joined}): "
            "أنشئ المرتجع عبر مسار الفاتورة بدل المرتجع القديم، أو ألغِ ترحيل مرتجع الفاتورة أولاً."
        )


def _previous_supplier_reversal_by_item(
    tenant_id: int, item_ids, *, exclude_return_id: int | None = None,
) -> dict[int, tuple[Decimal, Decimal | None]]:
    """ما عكسه فعلاً من حصّة المورد كل بندٍ أصلي: Σ ما خزّنته أسطر مرتجعات الفاتورة المرحّلة.

    الطرح من المخزَّن لا من أساس مشتقّ من `returned_quantity` يُبقي المجموع الكلي مساوياً
    لحصّة البند بالضبط بعد إلغاء مرتجعٍ أوسط (تقريب كل مرتجع فُرض يوم ترحيله).
    """
    from ..models import PurchaseInvoice, PurchaseInvoiceItem

    rows = PurchaseInvoiceItem.objects.filter(
        invoice__tenant_id=tenant_id,
        invoice__is_return=True,
        invoice__is_posted=True,
        invoice__return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
        return_of_item_id__in=list(item_ids),
    )
    if exclude_return_id is not None:
        rows = rows.exclude(invoice_id=exclude_return_id)

    prev: dict[int, tuple[Decimal, Decimal | None]] = {}
    for iid, sup, ac in rows.values_list(
        'return_of_item_id', 'posted_supplier_base', 'posted_supplier_amount_currency',
    ):
        sup_sum, ac_sum = prev.get(iid, (Decimal('0.00'), None))
        sup_sum = (sup_sum + Decimal(str(sup or 0))).quantize(DEC)
        if ac is not None:
            ac_sum = ((ac_sum or Decimal('0.00')) + Decimal(str(ac))).quantize(DEC)
        prev[iid] = (sup_sum, ac_sum)
    return prev


def _compute_cumulative_item_supplier_reversal(
    orig_item,
    *,
    c_new: Decimal,
    prev_sup: Decimal,
    prev_ac: Decimal | None,
) -> tuple[Decimal, Decimal | None]:
    """عكس حصّة المورد (بالأساس وبالعملة الأجنبية إن وُجدت) = الهدف التراكمي عند `c_new` − السابق المخزَّن."""
    from logistics import purchase_return_basis as prb

    q = Decimal(str(orig_item.quantity or 0)).quantize(QTY)
    p_sup = Decimal(str(orig_item.posted_supplier_base or 0)).quantize(DEC)
    sup_rev = (
        prb.already_reversed_basis(p_sup, quantity=q, returned=c_new) - prev_sup
    ).quantize(DEC)
    ac_rev = None
    if orig_item.posted_supplier_amount_currency is not None:
        p_ac = Decimal(str(orig_item.posted_supplier_amount_currency)).quantize(DEC)
        ac_rev = (
            prb.already_reversed_basis(p_ac, quantity=q, returned=c_new)
            - (prev_ac or Decimal('0.00'))
        ).quantize(DEC)
    return sup_rev, ac_rev


def _compute_cumulative_item_reversal(
    orig_item,
    qty: Decimal,
    *,
    c_prev: Decimal,
    e_net_prev: Decimal,
    e_tax_prev: Decimal,
    e_clr_prev: Decimal,
) -> dict:
    """يحسب مبالغ العكس التراكمية لبند مرتجع الفاتورة (للمصروف: الصافي؛ وللبضاعة: 2110)."""
    from logistics import purchase_return_basis as prb

    q = Decimal(str(orig_item.quantity or 0)).quantize(QTY)
    c_new = (c_prev + qty).quantize(QTY)
    p_net = Decimal(str(orig_item.posted_net_base or 0)).quantize(DEC)
    p_tax = Decimal(str(orig_item.posted_tax_base or 0)).quantize(DEC)
    p_clr = Decimal(str(orig_item.posted_clearing_base or 0)).quantize(DEC)

    new_e_net = prb.already_reversed_basis(p_net, quantity=q, returned=c_new)
    new_e_tax = prb.already_reversed_basis(p_tax, quantity=q, returned=c_new)
    new_e_clr = prb.already_reversed_basis(p_clr, quantity=q, returned=c_new)

    net_rev = (new_e_net - e_net_prev).quantize(DEC)
    tax_rev = (new_e_tax - e_tax_prev).quantize(DEC)
    clr_rev = (new_e_clr - e_clr_prev).quantize(DEC)

    if orig_item.expense_account_id is not None:
        if clr_rev != Decimal('0.00'):
            raise ValidationError(
                f"بند المصروف «{orig_item.name}» يحمل رصيد وسيط غير صفري ({clr_rev})؛ تعذّر العكس."
            )
        acc_rev = net_rev
    else:
        acc_rev = clr_rev

    return {
        'c_new': c_new,
        'new_e_net': new_e_net,
        'new_e_tax': new_e_tax,
        'new_e_clr': new_e_clr,
        'net_rev': net_rev,
        'tax_rev': tax_rev,
        'clr_rev': clr_rev,
        'acc_rev': acc_rev,
    }


def _assert_invoice_return_availability(
    orig_item,
    qty: Decimal,
    *,
    extra_returned: Decimal = Decimal('0'),
    allow_received_excess: bool = False,
    doc_ref: str | None = None,
) -> None:
    """يفحص توفر الكمية على البند المقفل (§3.2، §4 حالة 8، وM3c الإخراج التلقائي)."""
    q = Decimal(str(orig_item.quantity or 0)).quantize(QTY)
    r_recv = Decimal(str(orig_item.received_quantity or 0)).quantize(QTY)
    c_prev = (
        Decimal(str(orig_item.returned_quantity or 0)) + Decimal(str(extra_returned or 0))
    ).quantize(QTY)
    u = (q - c_prev - r_recv).quantize(QTY)  # غير مقصوص للفحص
    max_returnable = (q - c_prev).quantize(QTY)
    req = Decimal(str(qty)).quantize(QTY)
    if req <= 0:
        raise ValidationError("كمية الإرجاع يجب أن تكون أكبر من صفر.")
    if req > max_returnable:
        avail = max(max_returnable, Decimal('0').quantize(QTY))
        raise ValidationError(
            f"البند «{orig_item.name}»: الكمية المرتجعة ({_fmt_qty(req)}) تتجاوز المتاح "
            f"القابل للإرجاع ({_fmt_qty(avail)} من أصل {_fmt_qty(q)})."
        )
    if req > u and not allow_received_excess:
        excess = (req - u).quantize(QTY)
        ref_label = doc_ref or f"PURCHASE_INVOICE:{orig_item.invoice_id}"
        logger.warning(
            "Purchase return rejected (received excess without ship_goods_on_post): "
            "%s item=%s excess=%s",
            ref_label, orig_item.id, excess,
        )
        raise ValidationError(
            f"{_fmt_qty(excess)} مستلمة: أنشئ مرتجع إرسالية أولاً أو اختر الإخراج عند الترحيل"
        )


def _resolve_invoice_return_lines(tenant, locked_orig, orig_items_by_id: dict, raw_lines):
    """يحوّل سطور الطلب إلى {orig_item_id: qty} مجمّعةً بالبند الأصلي قبل أي فحص."""
    from inventory.models import Product
    from inventory.services import product_display_name

    agg_by_item: dict[int, Decimal] = {}
    for raw in raw_lines or []:
        try:
            qty = Decimal(str(raw.get('quantity', 0)))
        except Exception:
            raise ValidationError("كمية غير صالحة في أحد البنود.")
        if not qty.is_finite():
            raise ValidationError("كمية غير صالحة في أحد البنود.")
        if qty <= 0:
            raise ValidationError("كمية الإرجاع يجب أن تكون أكبر من صفر.")

        roi_raw = raw.get('return_of_item')
        pid_raw = raw.get('product')
        if roi_raw not in (None, ''):
            try:
                roi_id = int(roi_raw)
            except (TypeError, ValueError):
                raise ValidationError(f"معرّف البند الأصلي غير صالح: {roi_raw}.")
            orig_item = orig_items_by_id.get(roi_id)
            if orig_item is None:
                raise ValidationError(
                    f"البند #{roi_id} لا ينتمي للفاتورة الأصلية {locked_orig.invoice_number}."
                )
            if pid_raw not in (None, '') and orig_item.product_id is not None:
                try:
                    pid_val = int(pid_raw)
                except (TypeError, ValueError):
                    raise ValidationError("معرّف المنتج غير صالح.")
                if pid_val != orig_item.product_id:
                    raise ValidationError("المنتج لا يطابق البند الأصلي المحدّد.")
        elif pid_raw not in (None, ''):
            try:
                pid_val = int(pid_raw)
            except (TypeError, ValueError):
                raise ValidationError("معرّف المنتج غير صالح.")
            matches = [it for it in orig_items_by_id.values() if it.product_id == pid_val]
            if not matches:
                prod = Product.objects.filter(pk=pid_val, tenant=tenant).first()
                pname = product_display_name(prod) if prod else f"#{pid_val}"
                raise ValidationError(
                    f"المنتج «{pname}» غير موجود في بنود الفاتورة الأصلية "
                    f"{locked_orig.invoice_number}."
                )
            if len(matches) > 1:
                prod = matches[0].product
                pname = product_display_name(prod) if prod else (matches[0].name or f"#{pid_val}")
                raise ValidationError(
                    f"المنتج «{pname}» مكرّر في أكثر من بند بالفاتورة الأصلية — "
                    "اختر البند المحدّد."
                )
            orig_item = matches[0]
        else:
            raise ValidationError("حدد البند الأصلي أو المنتج لكل سطر في المرتجع.")

        agg_by_item[orig_item.id] = (
            agg_by_item.get(orig_item.id, Decimal('0')) + qty
        ).quantize(QTY)

    if not agg_by_item:
        raise ValidationError("أضِف بنداً واحداً على الأقل بكمية موجبة.")
    return agg_by_item
