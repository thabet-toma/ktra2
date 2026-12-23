"""إنشاء مرتجعات الشراء وتفريق أنماطها وترقيمها."""

import logging
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction

from django.utils import timezone

from .common import (
    DEC,
    QTY,
)
from .warehouses import (
    _resolve_default_warehouse,
    resolve_ship_goods_on_post,
)
from .goods_clearing import _resolve_gr_ir_account
from .returnable_quantities import (
    _unbackfilled_legacy_returned_by_item,
    _is_pre_gr_ir_item,
)
from .return_guards import (
    _is_international_return,
    _international_invoice_mode_eligible,
    _international_return_split,
    _lock_invoice_return_context,
    _assert_invoice_return_original_and_supplier,
    _assert_invoice_return_basis_valid,
    _assert_invoice_return_local_base_currency,
    _assert_no_capitalized_goods_charges,
    _assert_international_supplier_shares_valid,
    _previous_supplier_reversal_by_item,
    _compute_cumulative_item_supplier_reversal,
    _compute_cumulative_item_reversal,
    _assert_invoice_return_availability,
    _resolve_invoice_return_lines,
)
from .purchase_return_posting import (
    _parse_exchange_rate,
    _free_return_missing_warehouse_msg,
)

logger = logging.getLogger(__name__)


def _next_purchase_return_number(tenant_id: int) -> str:
    """الرقم التالي `PRET-NNNN` من دفتر `TenantBook` للشركة.

    يُبذَر الدفتر من أعلى `PRET-NNNN` موجود **مرّةً واحدة فقط حين يُنشأ صفّه لأول
    مرة** (مرتجعات سبقت الدفتر)، فلا يتصادم الرقم التالي معها؛ بعدها
    `next_document_number` وحده بلا مسحٍ لكل أرقام الشركة في كل إنشاء.
    """
    import re
    from accounting.services import next_document_number
    from tenants.models import TenantBook
    from ..models import PurchaseInvoice

    with transaction.atomic():
        book, created = TenantBook.objects.select_for_update().get_or_create(
            tenant_id=tenant_id,
            branch_id=None,
            document_type='purchase_return',
            book_number=0,
            defaults={
                'name': 'purchase_return [0]',
                'last_used_number': 0,
                'is_active': True,
            },
        )
        if created:
            max_existing = 0
            for num in PurchaseInvoice.objects.filter(
                tenant_id=tenant_id, invoice_number__startswith='PRET-',
            ).values_list('invoice_number', flat=True):
                m = re.fullmatch(r'PRET-(\d+)', str(num or ''))
                if m:
                    max_existing = max(max_existing, int(m.group(1)))
            if max_existing > book.last_used_number:
                book.last_used_number = max_existing
                book.save(update_fields=['last_used_number'])
        seq = next_document_number(tenant_id, 'purchase_return')
        return f"PRET-{seq:04d}"


def _normalize_pre_gr_ir_legacy_lines(original_invoice, raw_lines):
    """يطبع سطور فاتورة قديمة قبل GR/IR لتوافق مسار `legacy_combined`."""
    items_by_id = {
        it.id: it for it in original_invoice.items.select_related('product').order_by('id')
    }
    by_product = {}
    for it in items_by_id.values():
        if it.product_id and it.product_id not in by_product:
            by_product[it.product_id] = it
    out = []
    for raw in raw_lines or []:
        orig_item = None
        if raw.get('return_of_item') not in (None, ''):
            try:
                roi_id = int(raw['return_of_item'])
            except (TypeError, ValueError):
                raise ValidationError(
                    f"معرّف البند الأصلي (return_of_item) غير صالح: {raw['return_of_item']}."
                )
            orig_item = items_by_id.get(roi_id)
        elif raw.get('product') not in (None, ''):
            try:
                pid_val = int(raw['product'])
            except (TypeError, ValueError):
                raise ValidationError(
                    f"معرّف المنتج (product) غير صالح: {raw['product']}."
                )
            orig_item = by_product.get(pid_val)
        entry = dict(raw)
        if orig_item is not None:
            if not entry.get('product') and orig_item.product_id:
                entry['product'] = orig_item.product_id
            if entry.get('unit_price') in (None, ''):
                entry['unit_price'] = orig_item.unit_price
        out.append(entry)
    return out


def _create_invoice_mode_return(
    tenant, *, original_invoice, partner, return_date, lines, notes, invoice_number,
    ship_goods_on_post=None, user=None,
):
    from decimal import Decimal as _D
    from inventory.services import product_display_name
    from ..models import PurchaseInvoice, PurchaseInvoiceItem

    with transaction.atomic():
        locked_orig, orig_items_by_id, _ = _lock_invoice_return_context(
            tenant_id=tenant.TenantID, original_id=original_invoice.pk,
        )
        if locked_orig is None:
            raise ValidationError("الفاتورة الأصلية غير موجودة.")

        _assert_invoice_return_original_and_supplier(
            locked_orig, getattr(partner, 'pk', None),
        )
        # الأهلية حُسبت قبل القفل؛ تُعاد تحته كي لا يُنشأ مرتجع فاتورة لأصلٍ تغيّر بينهما.
        is_intl = _is_international_return(locked_orig)
        if is_intl and not _international_invoice_mode_eligible(locked_orig):
            logger.warning(
                "Purchase return rejected (international original ineligible under lock): PURCHASE_INVOICE:%s",
                locked_orig.id,
            )
            raise ValidationError(
                "الفاتورة الدولية التي لم تمرّ بوسيط الاستلام (2110)، أو سعر صرفها ≠ 1، "
                "أو رُحّلت قبل تجميد حصص المورد، أو عليها مرتجع قديم مرحّل، "
                "تُرجَع بالمسار القديم: أعد إنشاء المرتجع فيُنشأ بالمسار القديم."
            )
        _assert_invoice_return_local_base_currency(locked_orig)
        agg_by_item = _resolve_invoice_return_lines(
            tenant, locked_orig, orig_items_by_id, lines,
        )
        involved_items = [orig_items_by_id[iid] for iid in agg_by_item]

        # فاتورة قديمة قبل GR/IR: بند بضاعة حسابه المرحّل != 2110 يذهب لـ legacy_combined؛
        # خلط بنود GR/IR مع ما قبله يُرفض، وبنود المصروف لا تدخل هذا الفرع.
        gr_ir_acc = _resolve_gr_ir_account(tenant)
        pre_gr_ir_items = [
            it for it in involved_items if _is_pre_gr_ir_item(it, gr_ir_acc.id)
        ]
        if pre_gr_ir_items:
            if len(pre_gr_ir_items) != len(involved_items):
                logger.warning(
                    "Purchase return rejected (mixed GR/IR and pre-GR/IR): PURCHASE_INVOICE:%s",
                    locked_orig.id,
                )
                raise ValidationError(
                    "لا يمكن خلط بنود GR/IR وبنود ما قبل GR/IR في مرتجع واحد — افصل البنود في مرتجعين."
                )
            return None

        _assert_invoice_return_basis_valid(locked_orig, involved_items)
        if is_intl:
            _assert_international_supplier_shares_valid(locked_orig, involved_items)
        else:
            _assert_no_capitalized_goods_charges(locked_orig, orig_items_by_id, involved_items)
        resolved_ship = resolve_ship_goods_on_post(
            tenant, requested=ship_goods_on_post, stored=True,
        )
        extra_legacy_c = _unbackfilled_legacy_returned_by_item(
            locked_orig, list(orig_items_by_id.values()),
        )
        for iid, qty in agg_by_item.items():
            _assert_invoice_return_availability(
                orig_items_by_id[iid],
                qty,
                extra_returned=extra_legacy_c.get(iid, _D('0')),
                allow_received_excess=resolved_ship,
                doc_ref=f"PURCHASE_INVOICE:{locked_orig.id}",
            )

        currency = locked_orig.currency
        if currency is None:
            raise ValidationError("لا توجد عملة معرّفة للفاتورة الأصلية.")

        if not invoice_number:
            invoice_number = _next_purchase_return_number(tenant.TenantID)

        ret = PurchaseInvoice.objects.create(
            tenant=tenant,
            invoice_number=invoice_number,
            invoice_date=return_date,
            invoice_type=locked_orig.invoice_type,
            partner=partner,
            currency=currency,
            exchange_rate=_D('1'),
            is_return=True,
            original_invoice=locked_orig,
            return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
            ship_goods_on_post=resolved_ship,
            payment_type=PurchaseInvoice.PAYMENT_TYPE_CREDIT,
            status='draft',
            is_posted=False,
            notes=notes or '',
            created_by=user if user and not getattr(user, 'is_anonymous', False) else None,
        )

        name_max_length = PurchaseInvoiceItem._meta.get_field('name').max_length
        inv_net_base = _D('0.00')
        inv_vat_base = _D('0.00')
        inv_sup_base = _D('0.00')
        prev_sup_by_item = (
            _previous_supplier_reversal_by_item(tenant.TenantID, agg_by_item.keys())
            if is_intl else {}
        )
        for iid, qty in agg_by_item.items():
            orig_item = orig_items_by_id[iid]
            q_orig = _D(str(orig_item.quantity or 0)).quantize(QTY)
            p_net = _D(str(orig_item.posted_net_base or 0)).quantize(DEC)
            c_prev_item = _D(str(orig_item.returned_quantity or 0)).quantize(QTY)
            rev = _compute_cumulative_item_reversal(
                orig_item,
                qty,
                c_prev=c_prev_item,
                e_net_prev=_D(str(orig_item.returned_net_base or 0)).quantize(DEC),
                e_tax_prev=_D(str(orig_item.returned_tax_base or 0)).quantize(DEC),
                e_clr_prev=_D(str(orig_item.returned_clearing_base or 0)).quantize(DEC),
            )
            inv_net_base += rev['acc_rev']
            inv_vat_base += rev['tax_rev']
            if is_intl:
                prev_sup, prev_ac = prev_sup_by_item.get(iid, (_D('0.00'), None))
                sup_rev, _ = _compute_cumulative_item_supplier_reversal(
                    orig_item, c_new=rev['c_new'], prev_sup=prev_sup, prev_ac=prev_ac,
                )
                inv_sup_base += sup_rev

            # السعر المقفل للعرض فقط: posted_net_base / Q (لا يُستعمل لبناء القيد)
            locked_price = (p_net / q_orig).quantize(QTY, rounding=ROUND_HALF_UP) if q_orig > 0 else _D('0')
            item_name = (
                product_display_name(orig_item.product) if orig_item.product_id
                else (orig_item.name or 'بند مصروف')
            )[:name_max_length]
            vat_pct = _D(str(orig_item.vat_percent or 0)) if orig_item.is_taxable else _D('0')

            PurchaseInvoiceItem.objects.create(
                invoice=ret,
                product=orig_item.product,
                return_of_item=orig_item,
                expense_account=orig_item.expense_account,
                name=item_name,
                quantity=qty,
                unit_price=locked_price,
                total_price=(qty * locked_price).quantize(DEC),
                is_taxable=bool(orig_item.is_taxable),
                vat_percent=vat_pct,
            )

        if is_intl:
            ret.grand_total = inv_sup_base.quantize(DEC)
            ret.tax_amount = inv_vat_base.quantize(DEC)
            ret.subtotal = (ret.grand_total - ret.tax_amount).quantize(DEC)
        else:
            ret.subtotal = inv_net_base.quantize(DEC)
            ret.tax_amount = inv_vat_base.quantize(DEC)
            ret.grand_total = (ret.subtotal + ret.tax_amount).quantize(DEC)
        ret.save(update_fields=['subtotal', 'tax_amount', 'grand_total'])

    logger.info(
        "Purchase return created (invoice mode): PURCHASE_RETURN:%s PURCHASE_INVOICE:%s",
        ret.id, locked_orig.id,
    )
    return ret


def _create_free_invoice_mode_return(
    tenant, *, partner, return_date, lines, notes, invoice_number, currency, user=None,
):
    """مرتجع حرّ بلا أصل وبالعملة المحلية: `return_mode='invoice'` و`ship_goods_on_post=True` دائماً."""
    from decimal import Decimal as _D
    from inventory.models import Product, Warehouse
    from inventory.serials import normalize_serials, product_tracks_serials, whole_units
    from inventory.services import product_display_name
    from ..models import PurchaseInvoice, PurchaseInvoiceItem

    parsed_lines: list[dict] = []
    for raw in lines or []:
        pid = raw.get('product')
        if pid in (None, ''):
            raise ValidationError("حدّد المنتج لكل سطر في المرتجع الحرّ.")
        try:
            pid_int = int(pid)
        except (TypeError, ValueError):
            raise ValidationError(f"معرّف المنتج (product) غير صالح: {pid}.")
        prod = Product.objects.filter(pk=pid_int, tenant=tenant).first()
        if prod is None:
            raise ValidationError(f"المنتج {pid} غير موجود أو لا يتبع الشركة.")
        label = product_display_name(prod)
        if getattr(prod, 'is_service', False):
            raise ValidationError(
                f"البند «{label}» خدمة: مرتجع الخدمة بلا فاتورة أصلية غير مدعوم — سجّل إشعاراً دائناً على المورد."
            )

        try:
            qty = _D(str(raw.get('quantity', 0)))
            price = _D(str(raw.get('unit_price', 0)))
        except (InvalidOperation, TypeError, ValueError):
            raise ValidationError("كمية أو سعر غير صالح في أحد البنود.")
        if not qty.is_finite() or not price.is_finite():
            raise ValidationError("كمية أو سعر غير صالح في أحد البنود.")
        if qty <= 0:
            raise ValidationError("كمية الإرجاع يجب أن تكون أكبر من صفر.")
        if price < 0:
            raise ValidationError("سعر الوحدة لا يمكن أن يكون سالباً.")

        vat_raw = raw.get('vat_percent')
        if vat_raw in (None, ''):
            vat_pct = _D('0')
        else:
            try:
                vat_pct = _D(str(vat_raw))
            except (InvalidOperation, TypeError, ValueError):
                raise ValidationError("نسبة الضريبة غير صالحة في أحد البنود.")
            if not vat_pct.is_finite() or vat_pct < 0 or vat_pct > _D('100'):
                raise ValidationError("نسبة الضريبة يجب أن تكون بين 0 و 100.")

        wh_ref = raw.get('warehouse')
        if wh_ref in (None, '') and 'warehouse_id' in raw:
            wh_ref = raw.get('warehouse_id')
        if wh_ref not in (None, ''):
            if isinstance(wh_ref, Warehouse):
                wh_label = wh_ref.pk
                wh = wh_ref if (wh_ref.tenant_id == tenant.TenantID and wh_ref.is_active) else None
            else:
                wh_id = getattr(wh_ref, 'id', wh_ref)
                try:
                    wh_pk = int(wh_id)
                except (TypeError, ValueError):
                    raise ValidationError(f"معرّف المستودع (warehouse) غير صالح: {wh_ref}.")
                wh_label = wh_pk
                wh = Warehouse.objects.filter(pk=wh_pk, tenant=tenant, is_active=True).first()
            if wh is None:
                raise ValidationError(_free_return_missing_warehouse_msg(wh_label, item_label=label))
        else:
            wh = _resolve_default_warehouse(tenant)

        raw_serials = raw.get('serials')
        serials: list[str] = []
        if product_tracks_serials(prod):
            serials = normalize_serials(raw_serials, label=label)
            if not serials:
                logger.warning(
                    "Free purchase return rejected (missing serials): product=%s", prod.id,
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
        elif raw_serials:
            raise ValidationError(
                f"البند «{label}» غير مُتتبَّع بالأرقام التسلسلية؛ لا يمكن تحديد أرقام تسلسلية له."
            )

        parsed_lines.append({
            'product': prod,
            'qty': qty.quantize(QTY),
            'unit_price': price,
            'vat_percent': vat_pct,
            'warehouse': wh,
            'serials': serials,
        })

    if not parsed_lines:
        raise ValidationError("أضِف بنداً واحداً على الأقل بكمية موجبة.")

    with transaction.atomic():
        if not invoice_number:
            invoice_number = _next_purchase_return_number(tenant.TenantID)

        ret = PurchaseInvoice.objects.create(
            tenant=tenant,
            invoice_number=invoice_number,
            invoice_date=return_date,
            invoice_type=PurchaseInvoice.INVOICE_TYPE_LOCAL,
            partner=partner,
            currency=currency,
            exchange_rate=_D('1'),
            is_return=True,
            original_invoice=None,
            return_mode=PurchaseInvoice.RETURN_MODE_INVOICE,
            ship_goods_on_post=True,
            payment_type=PurchaseInvoice.PAYMENT_TYPE_CREDIT,
            status='draft',
            is_posted=False,
            notes=notes or '',
            created_by=user if user and not getattr(user, 'is_anonymous', False) else None,
        )

        name_max_length = PurchaseInvoiceItem._meta.get_field('name').max_length
        inv_net = _D('0.00')
        inv_vat = _D('0.00')
        for row in parsed_lines:
            prod = row['product']
            qty = row['qty']
            price = row['unit_price']
            vat_pct = row['vat_percent']
            line_net = (qty * price).quantize(DEC, rounding=ROUND_HALF_UP)
            line_vat = (
                (line_net * vat_pct / _D('100')).quantize(DEC, rounding=ROUND_HALF_UP)
                if vat_pct > 0 else _D('0.00')
            )
            inv_net += line_net
            inv_vat += line_vat

            PurchaseInvoiceItem.objects.create(
                invoice=ret,
                product=prod,
                name=product_display_name(prod)[:name_max_length],
                quantity=qty,
                unit_price=price,
                total_price=line_net,
                is_taxable=vat_pct > 0,
                vat_percent=vat_pct,
                warehouse=str(row['warehouse'].id),
                serials=row['serials'],
            )

        ret.subtotal = inv_net.quantize(DEC, rounding=ROUND_HALF_UP)
        ret.tax_amount = inv_vat.quantize(DEC, rounding=ROUND_HALF_UP)
        ret.grand_total = (ret.subtotal + ret.tax_amount).quantize(DEC, rounding=ROUND_HALF_UP)
        ret.save(update_fields=['subtotal', 'tax_amount', 'grand_total'])

    logger.info("Purchase return created (free invoice mode): PURCHASE_RETURN:%s", ret.id)
    return ret


def create_purchase_return(
    tenant, *, original_invoice, partner, return_date, lines, notes='',
    invoice_number=None, currency=None, exchange_rate=None,
    ship_goods_on_post=None, user=None,
):
    """مرتجع شراء: إنشاء فاتورة إرجاع للمورد **كمسودة** (بلا ترحيل).

    لفواتير الشراء المحلية بأصلٍ (أو الحرّة بالعملة المحلية) والدولية المؤهَّلة
    (سعر فعلي = 1 + وسيط 2110 + حصص مورد مجمّدة + لا مرتجع قديم مرحّل) يُنشئ مرتجع فاتورة
    (`return_mode='invoice'`)؛ وغيرها (ما قبل GR/IR، والدولية غير المؤهَّلة: السعر ≠ 1 وما رُحّل
    قبل تجميد الحصص وما عليه مرتجع قديم، والحرّ بعملة أجنبية) يبقى على المسار القديم (`legacy_combined`).
    الترحيل خطوة منفصلة عبر `post_purchase_return` (زر «ترحيل» من فواتير الشراء).
    """
    import datetime
    from decimal import Decimal as _D
    from inventory.models import Product
    from inventory.services import product_display_name
    from ..models import PurchaseInvoice, PurchaseInvoiceItem

    if return_date is None:
        return_date = timezone.localdate()
    if partner is None:
        raise ValidationError("المورد مطلوب لمرتجع الشراء.")
    if partner.tenant_id != tenant.TenantID:
        raise ValidationError("المورد لا يتبع نفس الشركة.")
    if original_invoice is not None and original_invoice.tenant_id != tenant.TenantID:
        raise ValidationError("الفاتورة الأصلية لا تتبع نفس الشركة.")

    international = _is_international_return(original_invoice)
    intl_eligible = _international_invoice_mode_eligible(original_invoice) if international else False
    if original_invoice is not None and (not international or intl_eligible):
        res = _create_invoice_mode_return(
            tenant,
            original_invoice=original_invoice,
            partner=partner,
            return_date=return_date,
            lines=lines,
            notes=notes,
            invoice_number=invoice_number,
            ship_goods_on_post=ship_goods_on_post,
            user=user,
        )
        if res is not None:
            return res
        if intl_eligible:
            logger.warning(
                "Purchase return rejected (international invoice-mode returned None): PURCHASE_INVOICE:%s",
                original_invoice.id,
            )
            raise ValidationError(
                f"تعذّر إنشاء مرتجع الفاتورة للفاتورة الدولية {original_invoice.invoice_number} "
                "عبر مسار الفاتورة لأن بنودها لم تُرحَّل عبر وسيط الاستلام (2110): "
                "ألغِ ترحيل الفاتورة وأعد ترحيلها ثم أنشئ المرتجع."
            )
        lines = _normalize_pre_gr_ir_legacy_lines(original_invoice, lines)

    base_factor = _parse_exchange_rate(exchange_rate)
    if original_invoice is None:
        from tenants.models import Currency

        if currency is None:
            currency = (
                Currency.objects.filter(IsBaseCurrency=True).first()
                or Currency.objects.order_by('CurrencyID').first()
            )
        if currency is None:
            raise ValidationError("لا توجد عملة معرّفة للمرتجع.")
        has_base_flag = Currency.objects.filter(IsBaseCurrency=True).exists()
        is_local_base = base_factor == _D('1') and (
            getattr(currency, 'IsBaseCurrency', False) or not has_base_flag
        )
        if is_local_base:
            return _create_free_invoice_mode_return(
                tenant,
                partner=partner,
                return_date=return_date,
                lines=lines,
                notes=notes,
                invoice_number=invoice_number,
                currency=currency,
                user=user,
            )

    # نسبة الضريبة لكل منتج من الفاتورة الأصلية (لعكسها بدقة عند الترحيل).
    vat_by_product: dict[int, _D] = {}
    if original_invoice is not None:
        for it in original_invoice.items.all():
            if it.product_id and getattr(it, 'is_taxable', False):
                vat_by_product[it.product_id] = _D(str(it.vat_percent or 0))

    clean_lines = []
    for raw in lines or []:
        pid = raw.get('product')
        if not pid:
            continue
        try:
            qty = _D(str(raw.get('quantity', 0)))
            price = _D(str(raw.get('unit_price', 0)))
        except Exception:
            raise ValidationError("كمية أو سعر غير صالح في أحد البنود.")
        if not qty.is_finite() or not price.is_finite():
            raise ValidationError("كمية أو سعر غير صالح في أحد البنود.")
        if qty <= 0:
            continue
        try:
            pid_int = int(pid)
        except (TypeError, ValueError):
            raise ValidationError(f"معرّف المنتج (product) غير صالح: {pid}.")
        clean_lines.append({'product': pid_int, 'quantity': qty, 'unit_price': price})
    if not clean_lines:
        raise ValidationError("أضِف بنداً واحداً على الأقل بكمية موجبة.")

    if international:
        # سعر بند الدولية محمَّلٌ (بضاعة + شحن + تخليص + نقل) — يُقرأ من الأصل لا من
        # المُدخَل، فالنسبة التي يُعكس بها القيد لا تُحرَّف بسعرٍ مكتوب باليد.
        _international_return_split(original_invoice, Decimal('0'))  # حارس: الأصل مرحّل
        landed_price = {}
        for it in original_invoice.items.all():
            if it.product_id and it.product_id not in landed_price:
                landed_price[it.product_id] = _D(str(it.unit_price or 0))
        for l in clean_lines:
            l['unit_price'] = landed_price.get(l['product'], l['unit_price'])
        currency = original_invoice.currency
        exchange_rate = original_invoice.exchange_rate

    products = {
        p.id: p for p in Product.objects.filter(
            tenant=tenant, id__in=[l['product'] for l in clean_lines],
        )
    }
    if international:
        base_factor = _parse_exchange_rate(exchange_rate)

    with transaction.atomic():
        # W6: منع تجاوز الكمية المرتجعة الكمية الأصلية المفوترة (لكل منتج). المتبقّي
        # القابل للإرجاع = المفوتر − (مجموع كل المراجيع السابقة لنفس الفاتورة الأصلية).
        if original_invoice is not None:
            orig_qty: dict[int, _D] = {}
            for it in original_invoice.items.all():
                if it.product_id:
                    orig_qty[it.product_id] = orig_qty.get(it.product_id, _D('0')) + _D(str(it.quantity or 0))
            returned_qty: dict[int, _D] = {}
            prior = PurchaseInvoiceItem.objects.filter(
                invoice__original_invoice=original_invoice,
                invoice__is_return=True,
            ).values_list('product_id', 'quantity')
            for pid, q in prior:
                if pid:
                    returned_qty[pid] = returned_qty.get(pid, _D('0')) + _D(str(q or 0))
            for l in clean_lines:
                pid = l['product']
                allowed = orig_qty.get(pid, _D('0')) - returned_qty.get(pid, _D('0'))
                if l['quantity'] > allowed:
                    prod = products.get(pid)
                    pname = (getattr(prod, 'name_ar', None) or getattr(prod, 'sku', None)
                             or f"#{pid}") if prod else f"#{pid}"
                    remaining = allowed if allowed > 0 else _D('0')
                    raise ValidationError(
                        f"الكمية المرتجعة للمنتج «{pname}» ({l['quantity']}) تتجاوز المتبقّي "
                        f"القابل للإرجاع ({remaining}) من أصل {orig_qty.get(pid, _D('0'))} مفوترة."
                    )

        if not invoice_number:
            invoice_number = _next_purchase_return_number(tenant.TenantID)

        if currency is None:
            currency = getattr(original_invoice, 'currency', None)
        if currency is None:
            from tenants.models import Currency
            currency = Currency.objects.filter(IsBaseCurrency=True).first() \
                or Currency.objects.order_by('CurrencyID').first()
        if currency is None:
            raise ValidationError("لا توجد عملة معرّفة للمرتجع.")

        ret = PurchaseInvoice.objects.create(
            tenant=tenant,
            invoice_number=invoice_number,
            invoice_date=return_date,
            # نوع المرتجع نوع أصله: مرتجع الدولية دوليٌّ يُعكس بنسبة قيدها.
            invoice_type=(
                original_invoice.invoice_type if original_invoice is not None
                else PurchaseInvoice.INVOICE_TYPE_LOCAL
            ),
            partner=partner,
            currency=currency,
            exchange_rate=base_factor,
            is_return=True,
            original_invoice=original_invoice,
            payment_type=PurchaseInvoice.PAYMENT_TYPE_CREDIT,
            status='draft',
            is_posted=False,
            notes=notes or '',
            created_by=user if user and not getattr(user, 'is_anonymous', False) else None,
        )

        inv_net = _D('0')
        inv_vat = _D('0')
        for l in clean_lines:
            prod = products.get(l['product'])
            if prod is None:
                raise ValidationError(f"المنتج {l['product']} غير موجود أو لا يتبع الشركة.")
            qty = l['quantity']
            # المبالغ الاسمية بعملة المستند؛ التحويل للأساس يتم مرّةً واحدة في JournalLine.save عند الترحيل.
            line_net = (qty * l['unit_price']).quantize(DEC)
            vat_pct = vat_by_product.get(prod.id, _D('0'))
            inv_net += line_net
            inv_vat += (line_net * vat_pct / _D('100')).quantize(DEC)

            # #42: `name_ar` وحده هو المقاس بعد #20 (لا لافتة مميِّزة) —
            # `product_display_name` هي الصيغة الصحيحة، لا احتياطها ولا `str(prod)`.
            PurchaseInvoiceItem.objects.create(
                invoice=ret, product=prod,
                name=product_display_name(prod)[
                    :PurchaseInvoiceItem._meta.get_field('name').max_length
                ],
                quantity=qty, unit_price=l['unit_price'],
                total_price=(qty * l['unit_price']).quantize(DEC),
                is_taxable=vat_pct > 0,
                vat_percent=vat_pct,
            )

        ret.subtotal = inv_net
        ret.tax_amount = inv_vat
        ret.grand_total = (inv_net + inv_vat).quantize(DEC)
        if international:
            # المرتجع مستند المورد: إجماليه ما يُردّ عليه (حصّته)، لا المحمَّل.
            split = _international_return_split(
                original_invoice, sum((l['quantity'] * l['unit_price'] for l in clean_lines), _D('0')))
            ret.grand_total = split['supplier']
            ret.tax_amount = split['vat']
            ret.subtotal = split['supplier'] - split['vat']
        ret.save(update_fields=['subtotal', 'tax_amount', 'grand_total'])

    return ret
