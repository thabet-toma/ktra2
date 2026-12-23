"""ترحيل مرتجعات الشراء بأنماطها وإلغاء ترحيلها والتخصيص التلقائي."""

import logging
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction

from django.utils import timezone

from .common import (
    DEC,
    QTY,
)
from .import_charges import resolve_purchase_vat_input_account
from .purchase_payments_summary import (
    purchase_invoice_payment_summary,
    UnpostBlockedError,
    _add_blocker_link,
    guard_purchase_invoice_payments_before_unpost,
)
from .purchase_settings import _resolve_ap_account
from .warehouses import (
    _resolve_default_warehouse,
    resolve_ship_goods_on_post,
    _resolve_inventory_account,
    _resolve_vat_input_account,
)
from .goods_clearing import (
    _resolve_gr_ir_account,
    _resolve_price_variance_account_id,
)
from .receipt_status import refresh_purchase_receipt_status
from .returnable_quantities import _unbackfilled_legacy_returned_by_item
from .return_guards import (
    _is_international_return,
    _international_invoice_mode_eligible,
    _international_return_split,
    _lock_invoice_return_context,
    _assert_invoice_return_original_and_supplier,
    _assert_invoice_return_basis_valid,
    _invoice_effective_exchange_rate,
    _assert_invoice_return_local_base_currency,
    _assert_no_capitalized_goods_charges,
    _assert_international_supplier_shares_valid,
    _assert_no_invoice_return_on_international_original,
    _previous_supplier_reversal_by_item,
    _compute_cumulative_item_supplier_reversal,
    _compute_cumulative_item_reversal,
    _assert_invoice_return_availability,
)

logger = logging.getLogger(__name__)


def _parse_exchange_rate(exchange_rate) -> Decimal:
    """يحلّل سعر الصرف ويتحقّق من كونه رقماً موجباً منتهياً."""
    try:
        base_factor = Decimal(str(exchange_rate if exchange_rate is not None else 1))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError("سعر الصرف (exchange_rate) غير صالح.")
    if not base_factor.is_finite() or base_factor <= 0:
        raise ValidationError("سعر الصرف (exchange_rate) يجب أن يكون رقماً موجباً.")
    return base_factor


def _free_return_missing_warehouse_msg(raw_wh, *, item_label: str = '') -> str:
    """رسالة رفض المستودع غير الموجود أو المعطّل — مشتركة بين إنشاء المرتجع الحرّ وترحيله."""
    prefix = f"البند «{item_label}»: " if item_label else ""
    return f"{prefix}المستودع المحفوظ «{raw_wh}» غير موجود أو غير نشط."


def _resolve_free_return_line_warehouse(tenant, raw_wh, *, item_label: str = ''):
    """يحلّ مستودع بند المرتجع الحرّ من المعرّف المخزَّن أو الاسم، والافتراضي للفارغ وحده."""
    from inventory.models import Warehouse

    text = str(raw_wh or '').strip()
    if not text:
        return _resolve_default_warehouse(tenant)
    wh = None
    if text.isdigit():
        wh = Warehouse.objects.filter(pk=int(text), tenant=tenant, is_active=True).first()
    if wh is None:
        wh = Warehouse.objects.filter(tenant=tenant, name=text, is_active=True).first()
    if wh is None:
        raise ValidationError(_free_return_missing_warehouse_msg(text, item_label=item_label))
    return wh


def _post_free_invoice_mode_return(locked_ret, invoice, *, return_date, user_obj):
    """ترحيل مرتجع حرّ بلا أصل: Dr المورد / Cr 2110 / Cr 1105 + GRR تلقائي بلا receipt_line."""
    from accounting.services import post_journal
    from inventory.serials import normalize_serials, product_tracks_serials, whole_units
    from inventory.services import product_display_name
    from tenants.models import Currency
    from logistics.domain.goods_returns import create_and_post_auto_grr_for_free_return

    _assert_invoice_return_local_base_currency(locked_ret)
    has_base_flag = Currency.objects.filter(IsBaseCurrency=True).exists()
    if locked_ret.currency and has_base_flag and not locked_ret.currency.IsBaseCurrency:
        raise ValidationError("مرتجع الفاتورة الحرّ يدعم عملة الأساس المحلية فقط.")

    if not locked_ret.ship_goods_on_post:
        locked_ret.ship_goods_on_post = True
        locked_ret.save(update_fields=['ship_goods_on_post'])

    ret_items = list(locked_ret.items.select_related('product').order_by('id'))
    if not ret_items:
        raise ValidationError("المرتجع بلا بنود.")

    inv_net = Decimal('0.00')
    inv_vat = Decimal('0.00')
    grr_line_specs: list[dict] = []

    for rit in ret_items:
        if not rit.product_id:
            raise ValidationError("كل سطر في المرتجع الحرّ يجب أن يشير إلى منتج.")
        label = product_display_name(rit.product)
        if getattr(rit.product, 'is_service', False):
            raise ValidationError(
                f"البند «{label}» خدمة: مرتجع الخدمة بلا فاتورة أصلية غير مدعوم — سجّل إشعاراً دائناً على المورد."
            )
        qty = Decimal(str(rit.quantity or 0)).quantize(QTY)
        if qty <= 0:
            raise ValidationError("كمية الإرجاع يجب أن تكون أكبر من صفر.")
        unit_price = Decimal(str(rit.unit_price or 0))
        if unit_price < 0:
            raise ValidationError("سعر الوحدة لا يمكن أن يكون سالباً.")
        vat_pct = Decimal(str(rit.vat_percent or 0)) if rit.is_taxable else Decimal('0')
        if vat_pct < 0 or vat_pct > Decimal('100'):
            raise ValidationError("نسبة الضريبة يجب أن تكون بين 0 و 100.")

        wh = _resolve_free_return_line_warehouse(
            locked_ret.tenant, rit.warehouse, item_label=label,
        )
        serials: list[str] = []
        if product_tracks_serials(rit.product):
            serials = normalize_serials(rit.serials, label=label)
            if not serials:
                logger.warning(
                    "Free return post rejected (missing serials): PURCHASE_RETURN:%s item=%s",
                    locked_ret.id, rit.id,
                )
                raise ValidationError(
                    f"البند «{label}» يتتبّع الأرقام التسلسلية — حدّد الأرقام التسلسلية المرتجعة."
                )
            units = whole_units(qty, label=label)
            if len(serials) != units:
                raise ValidationError(
                    f"البند «{label}»: عدد الأرقام التسلسلية ({len(serials)}) "
                    f"لا يطابق الكمية ({units})."
                )

        line_net = (qty * unit_price).quantize(DEC, rounding=ROUND_HALF_UP)
        line_vat = (
            (line_net * vat_pct / Decimal('100')).quantize(DEC, rounding=ROUND_HALF_UP)
            if vat_pct > 0 else Decimal('0.00')
        )
        inv_net = (inv_net + line_net).quantize(DEC, rounding=ROUND_HALF_UP)
        inv_vat = (inv_vat + line_vat).quantize(DEC, rounding=ROUND_HALF_UP)

        grr_line_specs.append({
            'product': rit.product,
            'warehouse': wh,
            'quantity': qty,
            'unit_clearing_cost': unit_price.quantize(QTY, rounding=ROUND_HALF_UP),
            'serials': serials,
        })

    gross = (inv_net + inv_vat).quantize(DEC, rounding=ROUND_HALF_UP)
    journal = None
    if gross > 0:
        ap_account = _resolve_ap_account(locked_ret.partner)
        lines_payload = [
            {
                'account': ap_account.id,
                'debit': gross,
                'credit': Decimal('0'),
                'partner': locked_ret.partner_id,
            },
        ]
        if inv_net > 0:
            gr_ir_acc = _resolve_gr_ir_account(locked_ret.tenant)
            lines_payload.append({
                'account': gr_ir_acc.id,
                'debit': Decimal('0'),
                'credit': inv_net,
                'partner': None,
            })
        if inv_vat > 0:
            vat_acc = resolve_purchase_vat_input_account(locked_ret.tenant)
            if vat_acc is None:
                raise ValidationError("لم يُعثر على حساب ضريبة المدخلات (1105).")
            lines_payload.append({
                'account': vat_acc.id,
                'debit': Decimal('0'),
                'credit': inv_vat,
                'partner': None,
            })
        journal = post_journal(
            tenant_id=locked_ret.tenant_id,
            transaction_date=return_date,
            reference_type='PURCHASE_RETURN',
            reference_id=locked_ret.id,
            description=f"مرتجع شراء {locked_ret.invoice_number} | {locked_ret.partner.name}"[:500],
            lines_data=lines_payload,
            currency=locked_ret.currency,
            exchange_rate=Decimal('1'),
            user=user_obj,
            idempotent=False,
        )

    create_and_post_auto_grr_for_free_return(
        locked_ret=locked_ret,
        line_specs=grr_line_specs,
        return_date=return_date,
        user=user_obj,
    )

    locked_ret.subtotal = inv_net
    locked_ret.tax_amount = inv_vat
    locked_ret.grand_total = gross
    locked_ret.is_posted = True
    locked_ret.journal = journal
    locked_ret.status = 'completed'
    locked_ret.save(update_fields=[
        'subtotal', 'tax_amount', 'grand_total', 'is_posted', 'journal', 'status',
    ])
    invoice.subtotal = locked_ret.subtotal
    invoice.tax_amount = locked_ret.tax_amount
    invoice.grand_total = locked_ret.grand_total
    invoice.is_posted = locked_ret.is_posted
    invoice.journal = locked_ret.journal
    invoice.status = locked_ret.status
    invoice.ship_goods_on_post = locked_ret.ship_goods_on_post

    logger.info(
        "Purchase return posted (free invoice mode): PURCHASE_RETURN:%s",
        locked_ret.id,
    )
    return locked_ret


def _auto_allocate_invoice_return(locked_ret, original):
    """تخصيص مرتجع الفاتورة تلقائياً على رصيد الأصلية المفتوح (min(قيمة المرتجع، المتبقّي))."""
    from ..models import PurchaseInvoice, PurchaseReturnAllocation

    if (
        locked_ret.return_mode != PurchaseInvoice.RETURN_MODE_INVOICE
        or not locked_ret.original_invoice_id
        or original is None
    ):
        return None
    if locked_ret.original_invoice_id != original.id:
        raise ValidationError("المرتجع لا يتبع الفاتورة الأصلية المحدّدة.")
    if locked_ret.tenant_id != original.tenant_id:
        raise ValidationError("شركة المرتجع لا تطابق شركة الفاتورة الأصلية.")
    if locked_ret.partner_id != original.partner_id:
        raise ValidationError("مورد المرتجع لا يطابق مورد الفاتورة الأصلية.")
    if not original.is_posted or original.is_return:
        raise ValidationError("الفاتورة الأصلية غير صالحة لتخصيص المرتجع.")
    if locked_ret.currency_id != original.currency_id:
        raise ValidationError("عملة المرتجع لا تطابق عملة الفاتورة الأصلية.")

    original._payment_summary_cache = None
    remaining = Decimal(
        str(purchase_invoice_payment_summary(original)["remaining_balance"])
    ).quantize(DEC)
    ret_total = Decimal(str(locked_ret.grand_total or 0)).quantize(DEC)
    amount = min(ret_total, remaining).quantize(DEC)
    if amount <= Decimal("0.00"):
        return None

    rate = _invoice_effective_exchange_rate(original)
    amount_base = (amount * rate).quantize(DEC, rounding=ROUND_HALF_UP)
    alloc = PurchaseReturnAllocation.objects.create(
        tenant_id=original.tenant_id,
        purchase_return=locked_ret,
        invoice=original,
        amount=amount,
        amount_base=amount_base,
    )
    original._payment_summary_cache = None
    logger.info(
        "Purchase return auto-allocated: PURCHASE_RETURN:%s PURCHASE_INVOICE:%s amount=%s amount_base=%s",
        locked_ret.id, original.id, amount, amount_base,
    )
    return alloc


def _post_invoice_mode_return(invoice, *, user=None):
    """ترحيل مرتجع فاتورة (`return_mode='invoice'`) — مع إخراج تلقائي عند الحاجة.

    يشمل المحلية بأصلٍ والحرّة المحلية، والدولية المؤهَّلة (سعر فعلي = 1 + وسيط 2110 + حصص مورد
    مجمّدة على بنود الأصل + لا مرتجع قديم مرحّل). سطر المرتجع الدولي يخزّن ما عكسه من حصّة المورد
    (`posted_supplier_base` و`posted_supplier_amount_currency`) ليطرحه الحساب
    التراكمي لاحقاً ويمسحه إلغاء الترحيل.
    """
    from accounting.services import post_journal, validate_fiscal_period
    from logistics.domain.goods_returns import create_and_post_auto_grrs_for_excess
    from ..models import PurchaseInvoice

    return_date = invoice.invoice_date or timezone.localdate()
    user_obj = user if user and not getattr(user, 'is_anonymous', False) else None

    with transaction.atomic():
        validate_fiscal_period(invoice.tenant_id, return_date)

        original, orig_items_by_id, locked_ret = _lock_invoice_return_context(
            tenant_id=invoice.tenant_id,
            original_id=invoice.original_invoice_id,
            return_id=invoice.pk,
        )
        if locked_ret is None:
            raise ValidationError("المرتجع غير موجود.")
        if locked_ret.is_posted:
            raise ValidationError("المرتجع مرحّل مسبقاً.")

        if not locked_ret.original_invoice_id:
            return _post_free_invoice_mode_return(
                locked_ret, invoice, return_date=return_date, user_obj=user_obj,
            )

        if original is None:
            raise ValidationError("الفاتورة الأصلية غير موجودة.")

        _assert_invoice_return_original_and_supplier(original, locked_ret.partner_id)

        is_intl = _is_international_return(original)
        if original.invoice_type not in (
            PurchaseInvoice.INVOICE_TYPE_LOCAL,
            PurchaseInvoice.INVOICE_TYPE_INTERNATIONAL,
        ):
            raise ValidationError(
                "نوع الفاتورة الأصلية غير مدعوم في مرتجع الفاتورة: مرتجع الفاتورة للفواتير المحلية "
                "والدولية وحدها؛ أنشئ المرتجع بلا ربطٍ بفاتورة أصلية."
            )
        if is_intl and not _international_invoice_mode_eligible(original):
            raise ValidationError(
                "الفاتورة الدولية التي لم تمرّ بوسيط الاستلام (2110)، أو سعر صرفها ≠ 1، "
                "أو رُحّلت قبل تجميد حصص المورد، أو عليها مرتجع قديم مرحّل، "
                "تُرجَع بالمسار القديم: احذف مسودّة المرتجع وأنشئها من جديد فتُنشأ بالمسار القديم."
            )

        _assert_invoice_return_local_base_currency(original)

        effective_ship = resolve_ship_goods_on_post(
            locked_ret.tenant, requested=None, stored=locked_ret.ship_goods_on_post,
        )
        if locked_ret.ship_goods_on_post != effective_ship:
            locked_ret.ship_goods_on_post = effective_ship
            locked_ret.save(update_fields=['ship_goods_on_post'])

        ret_items = list(locked_ret.items.select_related('product').order_by('id'))
        if not ret_items:
            raise ValidationError("المرتجع بلا بنود.")

        r_by_orig_id: dict[int, Decimal] = {}
        for rit in ret_items:
            if not rit.return_of_item_id or rit.return_of_item_id not in orig_items_by_id:
                raise ValidationError("سطر المرتجع غير مربوط ببندٍ صالح من الفاتورة الأصلية.")
            qty = Decimal(str(rit.quantity or 0)).quantize(QTY)
            if qty <= 0:
                raise ValidationError("كمية الإرجاع يجب أن تكون أكبر من صفر.")
            r_by_orig_id[rit.return_of_item_id] = (
                r_by_orig_id.get(rit.return_of_item_id, Decimal('0')) + qty
            ).quantize(QTY)

        involved_items = [orig_items_by_id[iid] for iid in r_by_orig_id]
        _assert_invoice_return_basis_valid(original, involved_items)
        supplier_row = None
        if is_intl:
            supplier_row = _assert_international_supplier_shares_valid(original, involved_items)
        else:
            _assert_no_capitalized_goods_charges(original, orig_items_by_id, involved_items)
        extra_legacy_c = _unbackfilled_legacy_returned_by_item(
            original, list(orig_items_by_id.values()),
        )

        excess_by_orig_id: dict[int, Decimal] = {}
        for iid, req_qty in r_by_orig_id.items():
            orig = orig_items_by_id[iid]
            _assert_invoice_return_availability(
                orig,
                req_qty,
                extra_returned=extra_legacy_c.get(iid, Decimal('0')),
                allow_received_excess=effective_ship,
                doc_ref=f"PURCHASE_RETURN:{locked_ret.id}",
            )
            q = Decimal(str(orig.quantity or 0)).quantize(QTY)
            r_recv = Decimal(str(orig.received_quantity or 0)).quantize(QTY)
            c_prev = (
                Decimal(str(orig.returned_quantity or 0))
                + extra_legacy_c.get(iid, Decimal('0'))
            ).quantize(QTY)
            u = (q - c_prev - r_recv).quantize(QTY)
            excess = (req_qty - u).quantize(QTY)
            if excess > 0:
                excess_by_orig_id[iid] = excess

        if excess_by_orig_id:
            create_and_post_auto_grrs_for_excess(
                locked_ret=locked_ret,
                original=original,
                orig_items_by_id=orig_items_by_id,
                excess_by_orig_id=excess_by_orig_id,
                return_date=return_date,
                user=user_obj,
            )

        # بعد الإخراج التلقائي صار R أقلّ؛ حارس U يُفحص مجدداً بصرامة قبل قيد الفاتورة
        for iid, req_qty in r_by_orig_id.items():
            _assert_invoice_return_availability(
                orig_items_by_id[iid],
                req_qty,
                extra_returned=extra_legacy_c.get(iid, Decimal('0')),
                allow_received_excess=False,
                doc_ref=f"PURCHASE_RETURN:{locked_ret.id}",
            )

        c_running = {
            iid: Decimal(str(orig_items_by_id[iid].returned_quantity or 0)).quantize(QTY)
            for iid in r_by_orig_id
        }
        e_net_running = {
            iid: Decimal(str(orig_items_by_id[iid].returned_net_base or 0)).quantize(DEC)
            for iid in r_by_orig_id
        }
        e_tax_running = {
            iid: Decimal(str(orig_items_by_id[iid].returned_tax_base or 0)).quantize(DEC)
            for iid in r_by_orig_id
        }
        e_clr_running = {
            iid: Decimal(str(orig_items_by_id[iid].returned_clearing_base or 0)).quantize(DEC)
            for iid in r_by_orig_id
        }
        # ما عكسه المرحَّل سابقاً من حصّة المورد (مخزَّن على أسطر المرتجعات)، يُحمل جارياً داخل المرتجع
        sup_running: dict[int, tuple[Decimal, Decimal | None]] = {}
        if is_intl:
            prev_sup_by_item = _previous_supplier_reversal_by_item(
                original.tenant_id, r_by_orig_id.keys(), exclude_return_id=locked_ret.pk,
            )
            sup_running = {
                iid: prev_sup_by_item.get(iid, (Decimal('0.00'), None))
                for iid in r_by_orig_id
            }

        account_credits_base: dict[int, Decimal] = {}
        total_tax_base = Decimal('0.00')
        total_sup_rev = Decimal('0.00')
        total_ac_rev: Decimal | None = None
        for rit in ret_items:
            orig = orig_items_by_id[rit.return_of_item_id]
            r = Decimal(str(rit.quantity or 0)).quantize(QTY)
            c_prev_item = c_running[orig.id]
            rev = _compute_cumulative_item_reversal(
                orig,
                r,
                c_prev=c_prev_item,
                e_net_prev=e_net_running[orig.id],
                e_tax_prev=e_tax_running[orig.id],
                e_clr_prev=e_clr_running[orig.id],
            )
            # حارس: عكسٌ سالب لا يُستبعد من القيد بصمت مع تقديم returned_* — يُرفض الترحيل كله.
            if any(rev[k] < Decimal('0.00') for k in ('net_rev', 'tax_rev', 'clr_rev')):
                raise ValidationError(
                    f"البند «{orig.name}»: عكسٌ سالب في أساس الترحيل؛ تعذّر ترحيل المرتجع."
                )
            sup_rev = None
            ac_rev = None
            if is_intl:
                prev_sup, prev_ac = sup_running[orig.id]
                sup_rev, ac_rev = _compute_cumulative_item_supplier_reversal(
                    orig, c_new=rev['c_new'], prev_sup=prev_sup, prev_ac=prev_ac,
                )
                if sup_rev < Decimal('0.00') or (ac_rev is not None and ac_rev < Decimal('0.00')):
                    raise ValidationError(
                        f"البند «{orig.name}»: عكسٌ سالب في أساس المورد؛ تعذّر ترحيل المرتجع."
                    )
                total_sup_rev = (total_sup_rev + sup_rev).quantize(DEC)
                if ac_rev is not None:
                    total_ac_rev = (
                        (total_ac_rev if total_ac_rev is not None else Decimal('0.00')) + ac_rev
                    ).quantize(DEC)
                sup_running[orig.id] = (
                    (prev_sup + sup_rev).quantize(DEC),
                    (
                        ((prev_ac or Decimal('0.00')) + ac_rev).quantize(DEC)
                        if ac_rev is not None else prev_ac
                    ),
                )

            c_running[orig.id] = rev['c_new']
            e_net_running[orig.id] = rev['new_e_net']
            e_tax_running[orig.id] = rev['new_e_tax']
            e_clr_running[orig.id] = rev['new_e_clr']

            # نحفظ ما عكسه كل سطر مرتجع ليطرحه الإلغاء بدقّة حتى عند إلغاء مرتجعٍ أوسط
            rit.posted_account_id = orig.posted_account_id
            rit.posted_net_base = rev['net_rev']
            rit.posted_tax_base = rev['tax_rev']
            rit.posted_clearing_base = rev['clr_rev']
            # وللدولية: حصّة المورد التي عكسها السطر، فيُحسب منها السابق للمرتجع التالي
            rit.posted_supplier_base = sup_rev
            rit.posted_supplier_amount_currency = ac_rev
            rit.save(update_fields=[
                'posted_account', 'posted_net_base', 'posted_tax_base', 'posted_clearing_base',
                'posted_supplier_base', 'posted_supplier_amount_currency',
            ])

            acc_rev = rev['acc_rev']
            if acc_rev > 0:
                account_credits_base[orig.posted_account_id] = (
                    account_credits_base.get(orig.posted_account_id, Decimal('0.00')) + acc_rev
                ).quantize(DEC)
            total_tax_base = (total_tax_base + rev['tax_rev']).quantize(DEC)

        credit_lines: list[dict] = []
        for acc_id, amt_base in account_credits_base.items():
            amt_nom = amt_base.quantize(DEC)
            if amt_nom > 0:
                credit_lines.append({
                    'account': acc_id,
                    'debit': Decimal('0'),
                    'credit': amt_nom,
                    'partner': None,
                })

        tax_nom = total_tax_base.quantize(DEC)
        if tax_nom > 0:
            vat_acc = resolve_purchase_vat_input_account(original.tenant)
            if vat_acc is None:
                raise ValidationError("لم يُعثر على حساب ضريبة المدخلات (1105).")
            credit_lines.append({
                'account': vat_acc.id,
                'debit': Decimal('0'),
                'credit': tax_nom,
                'partner': None,
            })

        if is_intl:
            credits_sum = sum((l['credit'] for l in credit_lines), Decimal('0.00')).quantize(DEC)
            ap_nom = total_sup_rev.quantize(DEC)
            lines_payload: list[dict] = []
            if ap_nom > 0:
                ap_account = _resolve_ap_account(locked_ret.partner)
                ap_line = {
                    'account': ap_account.id,
                    'debit': ap_nom,
                    'credit': Decimal('0'),
                    'partner': locked_ret.partner_id,
                }
                if total_ac_rev is not None and total_ac_rev != Decimal('0.00'):
                    ap_line['amount_currency'] = total_ac_rev
                    ap_line['currency_code'] = (
                        (supplier_row or {}).get('currency_code') or ''
                    ).strip().upper()
                lines_payload.append(ap_line)
            lines_payload.extend(credit_lines)
            diff = (ap_nom - credits_sum).quantize(DEC)
            if diff != Decimal('0.00'):
                variance_acc_id = _resolve_price_variance_account_id(locked_ret.tenant)
                if diff > Decimal('0.00'):
                    lines_payload.append({
                        'account': variance_acc_id,
                        'debit': Decimal('0'),
                        'credit': diff,
                        'partner': None,
                    })
                else:
                    lines_payload.append({
                        'account': variance_acc_id,
                        'debit': (-diff).quantize(DEC),
                        'credit': Decimal('0'),
                        'partner': None,
                    })
        else:
            ap_nom = sum((l['credit'] for l in credit_lines), Decimal('0.00')).quantize(DEC)
            lines_payload = []
            if ap_nom > 0:
                ap_account = _resolve_ap_account(locked_ret.partner)
                lines_payload = [
                    {
                        'account': ap_account.id,
                        'debit': ap_nom,
                        'credit': Decimal('0'),
                        'partner': locked_ret.partner_id,
                    },
                    *credit_lines,
                ]

        journal = None
        if lines_payload:
            total_debit = sum(
                (Decimal(str(l.get('debit') or 0)) for l in lines_payload), Decimal('0.00'),
            ).quantize(DEC)
            total_credit = sum(
                (Decimal(str(l.get('credit') or 0)) for l in lines_payload), Decimal('0.00'),
            ).quantize(DEC)
            if total_debit != total_credit:
                raise ValidationError(
                    f"قيد مرتجع الفاتورة غير متوازن (مدين={total_debit}، دائن={total_credit}). "
                    "لم يُرحَّل شيء؛ راجع حصص المورد المجمّدة على الفاتورة الأصلية "
                    f"(ألغِ ترحيلها وأعد ترحيلها) أو تواصل مع الدعم برقم المرتجع {locked_ret.invoice_number}."
                )
            journal = post_journal(
                tenant_id=locked_ret.tenant_id,
                transaction_date=return_date,
                reference_type='PURCHASE_RETURN',
                reference_id=locked_ret.id,
                description=f"مرتجع شراء {locked_ret.invoice_number} | {locked_ret.partner.name}"[:500],
                lines_data=lines_payload,
                currency=original.currency,
                exchange_rate=Decimal('1'),
                user=user_obj,
                idempotent=False,
            )

        for orig_id in r_by_orig_id:
            orig = orig_items_by_id[orig_id]
            orig.returned_quantity = c_running[orig_id]
            orig.returned_net_base = e_net_running[orig_id]
            orig.returned_tax_base = e_tax_running[orig_id]
            orig.returned_clearing_base = e_clr_running[orig_id]
            q = Decimal(str(orig.quantity or 0)).quantize(QTY)
            r_recv = Decimal(str(orig.received_quantity or 0)).quantize(QTY)
            if r_recv > (q - orig.returned_quantity).quantize(QTY):
                raise ValidationError(
                    f"انتهاك ثابت الكميات R ≤ Q − C للبند «{orig.name}»."
                )
            orig.save(update_fields=[
                'returned_quantity',
                'returned_net_base',
                'returned_tax_base',
                'returned_clearing_base',
            ])

        refresh_purchase_receipt_status(original)

        net_nom = (ap_nom - tax_nom).quantize(DEC)
        locked_ret.subtotal = net_nom
        locked_ret.tax_amount = tax_nom
        locked_ret.grand_total = ap_nom
        locked_ret.is_posted = True
        locked_ret.journal = journal
        locked_ret.status = 'completed'
        locked_ret.save(update_fields=[
            'subtotal', 'tax_amount', 'grand_total', 'is_posted', 'journal', 'status',
        ])
        _auto_allocate_invoice_return(locked_ret, original)
        invoice.subtotal = locked_ret.subtotal
        invoice.tax_amount = locked_ret.tax_amount
        invoice.grand_total = locked_ret.grand_total
        invoice.is_posted = locked_ret.is_posted
        invoice.journal = locked_ret.journal
        invoice.status = locked_ret.status

    logger.info(
        "Purchase return posted (invoice mode): PURCHASE_RETURN:%s PURCHASE_INVOICE:%s",
        locked_ret.id, original.id,
    )
    return locked_ret


def unpost_purchase_return(invoice, *, user=None) -> dict:
    """إلغاء ترحيل مرتجع فاتورة (`return_mode='invoice'`): يعكس الفاتورة أولاً ثم يلغي الـGRR التلقائية."""
    from accounting.services import assert_dates_open_for_unpost, unpost_document
    from logistics import purchase_return_basis as prb
    from logistics.domain.goods_returns import _void_goods_return_core
    from sales.models import CustomerPayment, PartyRefundAllocation
    from ..models import GoodsReturn, PurchaseInvoice, PurchaseReturnAllocation

    user_obj = user if user and not getattr(user, 'is_anonymous', False) else None

    with transaction.atomic():
        # ترتيب الأقفال العامّ: سند الاسترداد CustomerPayment ← PurchaseInvoice (الأصل ثم المرتجع)
        pre_refund_ids = sorted(set(
            PartyRefundAllocation.objects
            .filter(tenant_id=invoice.tenant_id, source_purchase_return_id=invoice.pk)
            .values_list('refund_id', flat=True)
        ))
        if pre_refund_ids:
            list(
                CustomerPayment.objects.select_for_update()
                .filter(tenant_id=invoice.tenant_id, id__in=pre_refund_ids)
                .order_by('id')
            )

        original, orig_items_by_id, locked_ret = _lock_invoice_return_context(
            tenant_id=invoice.tenant_id,
            original_id=invoice.original_invoice_id,
            return_id=invoice.pk,
        )
        if locked_ret is None or not getattr(locked_ret, 'is_return', False):
            raise ValidationError("هذه ليست فاتورة مرتجع شراء.")
        if locked_ret.return_mode != PurchaseInvoice.RETURN_MODE_INVOICE:
            raise ValidationError("إلغاء هذا المسار يخصّ مرتجع الفاتورة فقط.")
        if not locked_ret.is_posted:
            raise ValidationError("المرتجع غير مرحّل.")

        ret_items = list(locked_ret.items.order_by('id'))
        if locked_ret.original_invoice_id is not None:
            # كل سطر يجب أن يطابق بنداً في الأصل قبل أي كتابة، وإلا حُذف القيد وبقي أساس العكس قائماً.
            for rit in ret_items:
                if not rit.return_of_item_id or rit.return_of_item_id not in orig_items_by_id:
                    raise ValidationError(
                        f"سطر المرتجع «{rit.name}» لا يطابق بنداً في الفاتورة الأصلية؛ "
                        "لا يمكن إلغاء الترحيل."
                    )

        guard_purchase_invoice_payments_before_unpost(locked_ret)

        refund_rows = list(
            PartyRefundAllocation.objects.select_for_update()
            .filter(tenant_id=locked_ret.tenant_id, source_purchase_return=locked_ret)
            .order_by('id')
        )
        blocking_refund_ids = sorted({r.refund_id for r in refund_rows})
        other_alloc_qs = PurchaseReturnAllocation.objects.select_for_update().filter(
            tenant_id=locked_ret.tenant_id,
            purchase_return=locked_ret,
        )
        if locked_ret.original_invoice_id is not None:
            other_alloc_qs = other_alloc_qs.exclude(invoice_id=locked_ret.original_invoice_id)
        other_invoice_ids = list(other_alloc_qs.order_by('id').values_list('invoice_id', flat=True))

        blockers: list[str] = []
        blocker_links: list[dict] = []
        if blocking_refund_ids:
            refund_nums = "، ".join(f"#{rid}" for rid in blocking_refund_ids)
            blockers.append(f"احذف الاسترداد {refund_nums} أولاً.")
            for rid in blocking_refund_ids:
                _add_blocker_link(
                    blocker_links, "CUSTOMER_PAYMENT", rid, f"استرداد #{rid}"
                )
        if other_invoice_ids:
            other_invoice_rows = list(
                PurchaseInvoice.objects.filter(
                    tenant_id=locked_ret.tenant_id,
                    pk__in=other_invoice_ids,
                )
                .order_by('id')
                .values_list('id', 'invoice_number')
            )
            inv_nums = "، ".join(num for _id, num in other_invoice_rows)
            blockers.append(f"احذف تخصيص المرتجع على الفاتورة {inv_nums} أولاً.")
            for inv_id, inv_num in other_invoice_rows:
                _add_blocker_link(
                    blocker_links, "PURCHASE_INVOICE", inv_id, inv_num
                )
        if blockers:
            logger.warning(
                "Purchase return unpost blocked: PURCHASE_RETURN:%s refunds=%s other_allocs=%s",
                locked_ret.id, blocking_refund_ids, other_invoice_ids,
            )
            raise UnpostBlockedError(" ".join(blockers), blocker_links)

        if not locked_ret.journal_id and locked_ret.invoice_date:
            assert_dates_open_for_unpost(
                locked_ret.tenant_id,
                {locked_ret.invoice_date},
                f"مرتجع شراء {locked_ret.invoice_number}",
            )

        # 1) أولاً: عكس مرتجع الفاتورة (القيد، C −= qty، أساس العكس) قبل إلغاء الـGRR
        # التلقائي كي لا يسقط فحص R + C ≤ Q.
        result = unpost_document(
            tenant_id=locked_ret.tenant_id,
            reference_id=locked_ret.pk,
            journal_reference_types=['PURCHASE_RETURN'],
            stock_reference_types=['PURCHASE_RETURN'],
            user=user_obj,
            document_label=f"مرتجع شراء {locked_ret.invoice_number}",
            recycle=True,
        )

        if locked_ret.original_invoice_id is not None:
            for rit in ret_items:
                orig = orig_items_by_id[rit.return_of_item_id]
                r_item = Decimal(str(rit.quantity or 0)).quantize(QTY)
                c_curr = Decimal(str(orig.returned_quantity or 0)).quantize(QTY)
                c_new = (c_curr - r_item).quantize(QTY)
                if c_new < Decimal('0'):
                    raise ValidationError(
                        f"تعارض في أساس العكس للبند «{orig.name}»؛ لا يمكن إلغاء الترحيل."
                    )
                q = Decimal(str(orig.quantity or 0)).quantize(QTY)
                for orig_fld, posted_fld in (
                    ('returned_net_base', 'posted_net_base'),
                    ('returned_tax_base', 'posted_tax_base'),
                    ('returned_clearing_base', 'posted_clearing_base'),
                ):
                    if getattr(rit, posted_fld) is not None:
                        rev_amt = Decimal(str(getattr(rit, posted_fld))).quantize(DEC)
                    else:
                        p_val = Decimal(str(getattr(orig, posted_fld) or 0)).quantize(DEC)
                        rev_amt = (
                            prb.already_reversed_basis(p_val, quantity=q, returned=c_curr)
                            - prb.already_reversed_basis(p_val, quantity=q, returned=c_new)
                        ).quantize(DEC)
                    e_curr = Decimal(str(getattr(orig, orig_fld) or 0)).quantize(DEC)
                    e_next = (e_curr - rev_amt).quantize(DEC)
                    if e_next < Decimal('0.00'):
                        raise ValidationError(
                            f"تعارض في أساس العكس للبند «{orig.name}»؛ لا يمكن إلغاء الترحيل."
                        )
                    setattr(orig, orig_fld, e_next)

                orig.returned_quantity = c_new
                r_recv = Decimal(str(orig.received_quantity or 0)).quantize(QTY)
                if r_recv > (q - orig.returned_quantity).quantize(QTY):
                    raise ValidationError(
                        f"انتهاك ثابت الكميات R ≤ Q − C للبند «{orig.name}»."
                    )
                orig.save(update_fields=[
                    'returned_quantity',
                    'returned_net_base',
                    'returned_tax_base',
                    'returned_clearing_base',
                ])

        prb.clear_posted_basis(locked_ret)
        if original is not None:
            refresh_purchase_receipt_status(original)

        locked_ret.is_posted = False
        locked_ret.journal = None
        locked_ret.status = 'draft'
        locked_ret.save(update_fields=['is_posted', 'journal', 'status'])

        if locked_ret.original_invoice_id is not None:
            deleted_count, _ = PurchaseReturnAllocation.objects.filter(
                tenant_id=locked_ret.tenant_id,
                purchase_return=locked_ret,
                invoice_id=locked_ret.original_invoice_id,
            ).delete()
            if original is not None:
                original._payment_summary_cache = None
            if deleted_count:
                logger.info(
                    "Purchase return auto-allocation deleted on unpost: PURCHASE_RETURN:%s PURCHASE_INVOICE:%s",
                    locked_ret.id, locked_ret.original_invoice_id,
                )

        # 2) ثانياً: إلغاء مرتجعات الإرسالية التلقائية المرتبطة (بحالة posted) عبر المسار الداخلي
        auto_grrs = list(
            GoodsReturn.objects.select_for_update()
            .filter(
                tenant_id=locked_ret.tenant_id,
                auto_created_by=locked_ret,
                status=GoodsReturn.STATUS_POSTED,
            )
            .order_by('id')
        )
        for grr in auto_grrs:
            _void_goods_return_core(
                grr,
                user=user_obj,
                allow_auto_created=True,
                invoice=original,
                items_by_id=orig_items_by_id,
            )

        invoice.is_posted = False
        invoice.journal = None
        invoice.status = 'draft'

    logger.info(
        "Purchase return unposted (invoice mode): PURCHASE_RETURN:%s PURCHASE_INVOICE:%s",
        locked_ret.id, original.id if original else None,
    )
    return result


def post_purchase_return(invoice, *, user=None):
    """ترحيل مرتجع شراء (مسودة):

    - لوضع الفاتورة (`return_mode='invoice'`): عبر `_post_invoice_mode_return` يعكس القيد
      التراكمي للمرتجع المرتبط بأصلٍ (المحلي، أو الدولي المؤهَّل: سعر فعلي = 1 ووسيط 2110 وحصص مورد
      مجمّدة ولا مرتجع قديم مرحّل)
      مع إنشاء وترحيل مرتجع إرسالية تلقائي (GRR) للكمية المستلَمة الزائدة عند تفعيل الإخراج،
      أو يرحّل المرتجع الحرّ المحلي عبر `_post_free_invoice_mode_return` مع GRR تلقائي لكامل كميته.
    - للمسار القديم (`legacy_combined`، وهو غير المؤهَّل، ومنه الدولي بسعر ≠ 1 أو المرحَّل قبل تجميد
      الحصص أو الذي عليه مرتجع قديم): يُخرج الكمية من المخزن (`RETURN_OUT`)
      ويُرحّل قيداً عكسياً للشراء (Dr ذمم المورد الإجمالي / Cr مخزون الصافي + Cr ض.مدخلات).
      ويُرفض ترحيل مسودّته على أصلٍ دولي عليه مرتجع فاتورة مرحّل.
    """
    import datetime
    import logging
    from decimal import Decimal as _D
    from inventory.serials import release_returned_purchase_serials
    from inventory.services import record_stock_movement
    from accounting.services import post_journal, validate_fiscal_period
    from ..models import PurchaseInvoice

    logger = logging.getLogger(__name__)

    if not getattr(invoice, 'is_return', False):
        raise ValidationError("هذه ليست فاتورة مرتجع شراء.")
    if invoice.is_posted:
        raise ValidationError("المرتجع مرحّل مسبقاً.")

    # وضع الفاتورة يشمل المحلي بأصل (مع إخراج تلقائي عند الحاجة) والحرّ المحلي والدولي المؤهَّل
    # (سعر فعلي = 1 + وسيط 2110 + حصص مورد مجمّدة + لا مرتجع قديم مرحّل)؛ أمّا legacy_combined (الدولي
    # غير المؤهَّل: السعر ≠ 1 وما رُحّل قبل تجميد الحصص وما عليه مرتجع قديم، والحرّ بعملة أجنبية
    # وما قبل GR/IR) فيمرّ بالمسار القديم أدناه.
    if invoice.return_mode == PurchaseInvoice.RETURN_MODE_INVOICE:
        return _post_invoice_mode_return(invoice, user=user)

    tenant = invoice.tenant
    partner = invoice.partner
    return_date = invoice.invoice_date or timezone.localdate()
    base_factor = _D(str(invoice.exchange_rate or 1))

    with transaction.atomic():
        validate_fiscal_period(tenant.TenantID, return_date)

        # مسودّة قديمة أُنشئت قبل النشر: لا تجتمع مع مرتجع فاتورة مرحّل على أصلٍ دولي.
        # يُقفل الأصل أولاً (ترتيب الأقفال نفسه) كي لا يسبقه ترحيل مرتجع فاتورة متزامن.
        if invoice.original_invoice_id:
            locked_original = (
                PurchaseInvoice.objects.select_for_update()
                .filter(pk=invoice.original_invoice_id, tenant_id=tenant.TenantID)
                .first()
            )
            if _is_international_return(locked_original):
                _assert_no_invoice_return_on_international_original(locked_original)

        items = list(invoice.items.select_related('product').all())
        if not items:
            raise ValidationError("المرتجع بلا بنود.")

        # البضاعة تعود للمورد ⇒ وحداتها المُرقَّمة تخرج من المخزن معها، وإلا بقي
        # كرت المنتج يقول «في المخزن» عن وحدة غادرت. يسبق أي كتابة: وحدة مُباعة
        # منها تمنع الترحيل.
        release_returned_purchase_serials(invoice)

        inv_net = _D('0')
        inv_vat = _D('0')
        movements = []
        for it in items:
            qty = _D(str(it.quantity or 0))
            if qty <= 0:
                continue
            # الأسطر اسمية بعملة الفاتورة؛ `JournalLine.save` يحوّلها إلى العملة الأساسية مرّةً واحدة بسعر الرأس.
            line_net = (qty * _D(str(it.unit_price or 0))).quantize(DEC)
            vat_pct = _D(str(it.vat_percent or 0)) if it.is_taxable else _D('0')
            inv_net += line_net
            inv_vat += (line_net * vat_pct / _D('100')).quantize(DEC)

            prod = it.product
            if prod and not getattr(prod, 'is_service', False):
                mv = record_stock_movement(
                    product=prod,
                    movement_type='RETURN_OUT',
                    quantity=qty,
                    unit_cost=_D(str(prod.avg_cost or 0)),
                    reference_type='PURCHASE_RETURN',
                    reference_id=invoice.id,
                    partner=partner,
                    movement_date=return_date,
                    notes=f"مرتجع شراء {invoice.invoice_number}",
                    tenant=tenant,
                )
                movements.append(mv)

        gross = (inv_net + inv_vat).quantize(DEC)
        journal = None
        international = _is_international_return(invoice.original_invoice)
        if international and gross > 0:
            split = _international_return_split(
                invoice.original_invoice,
                sum((_D(str(it.quantity or 0)) * _D(str(it.unit_price or 0)) for it in items), _D('0')),
            )
            logger.info(
                "Purchase return #%s international split: supplier=%s inventory=%s vat=%s",
                invoice.id, split['supplier'], split['inventory'], split['vat'],
            )
            journal = post_journal(
                tenant_id=tenant.TenantID,
                transaction_date=return_date,
                reference_type='PURCHASE_RETURN',
                reference_id=invoice.id,
                description=f"مرتجع شراء {invoice.invoice_number} | {partner.name}"[:500],
                lines_data=split['lines'],
                currency=invoice.currency,
                exchange_rate=base_factor,
                user=user if user and not getattr(user, 'is_anonymous', False) else None,
                idempotent=False,
            )
            inv_net, inv_vat, gross = split['supplier'] - split['vat'], split['vat'], split['supplier']
        elif gross > 0:
            ap_account = _resolve_ap_account(partner)
            inventory_account = _resolve_inventory_account(tenant)
            # توجيه الـsubledger: سطر الذمم (الحساب الرقابي) وحده يَحمل المورد.
            lines_payload = [
                {'account': ap_account.id, 'debit': gross, 'credit': _D('0'),
                 'partner': partner.id},
                {'account': inventory_account.id, 'debit': _D('0'), 'credit': inv_net,
                 'partner': None},
            ]
            if inv_vat > 0:
                vat_acc = _resolve_vat_input_account(tenant)
                lines_payload.append({
                    'account': vat_acc.id, 'debit': _D('0'), 'credit': inv_vat,
                    'partner': None,
                })
            journal = post_journal(
                tenant_id=tenant.TenantID,
                transaction_date=return_date,
                reference_type='PURCHASE_RETURN',
                reference_id=invoice.id,
                description=f"مرتجع شراء {invoice.invoice_number} | {partner.name}"[:500],
                lines_data=lines_payload,
                currency=invoice.currency,
                exchange_rate=base_factor,
                user=user if user and not getattr(user, 'is_anonymous', False) else None,
                idempotent=False,
            )

        invoice.subtotal = inv_net
        invoice.tax_amount = inv_vat
        invoice.grand_total = gross
        invoice.is_posted = True
        invoice.journal = journal
        invoice.status = 'completed'
        invoice.save(update_fields=[
            'subtotal', 'tax_amount', 'grand_total', 'is_posted', 'journal', 'status',
        ])

    logger.info(
        "Purchase return #%s posted: %d movement(s), journal=%s, gross=%s",
        invoice.id, len(movements), journal.id if journal else None, gross,
    )
    return invoice
