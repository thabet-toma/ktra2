"""
ترحيل فواتير المبيعات، حركة المخزون، وتحصيل العملاء.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum

from accounting.models import Account, JournalLine
from accounting.services import (
    allocation_in_invoice_currency,
    create_audit_log,
    post_journal,
    resolve_forex_account,
    unpost_document,
    validate_fiscal_period,
    validate_journal_entry,
)
from inventory.models import Product, StockMovement
from inventory.serials import (
    consume_sales_serials,
    release_sales_serials,
    restore_returned_sales_serials,
)
from inventory.services import record_stock_movement
from partners.models import Partner, PartnerGroup
from accounting.api import ensure_partner_account
from tenants.models import Tenant

from sales.models import (
    CreditDebitNote,
    CustomerPayment,
    DeliveryOrder,
    DeliveryOrderLine,
    PaymentAllocation,
    SalesInvoice,
    SalesInvoiceLine,
    SalesSettings,
)

logger = logging.getLogger("sales.services")

DEC = Decimal("0.01")



# المرحلة 3: مراجع عبر وحدات الحزمة (نفس الملف سابقاً) — الرسم البياني لا-دوري.
from .calc import resolve_cheques_payable_account
from .customer_payments import allocate_customer_payment

def post_supplier_payment(payment: 'SupplierPayment', *, user=None) -> 'SupplierPayment':
    """ترحيل سند صرف لمورد: Dr AP / Cr Cash."""
    from sales.models import SupplierPayment as SP
    if payment.is_posted:
        raise ValidationError("سند الصرف مرحّل مسبقاً.")
    if payment.partner.tenant_id != payment.tenant_id:
        raise ValidationError("المورد لا يتبع نفس الشركة.")
    validate_fiscal_period(payment.tenant_id, payment.payment_date)

    from logistics.services import _resolve_ap_account
    ap_account = _resolve_ap_account(payment.partner)

    # T-ONEPAY: شيكات داخل السند — مبلغها جزء من مبلغ السند لا إضافة عليه، ولا
    # يخرج من الصندوق بل يصير التزاماً على «شيكات برسم الدفع» حتى يُصرف.
    total = Decimal(str(payment.amount)).quantize(DEC)
    payment_cheques = list(payment.cheques.all()) if payment.pk else []
    cheques_total = sum(
        (Decimal(str(c.amount or 0)) for c in payment_cheques), Decimal("0")
    ).quantize(DEC)
    if cheques_total > total + DEC:
        raise ValidationError(
            f"مجموع الشيكات ({cheques_total}) يتجاوز مبلغ السند ({total})."
        )
    cash_part = (total - cheques_total).quantize(DEC)

    credit_lines: list[dict] = []
    if cash_part > 0:
        credit_lines.append({
            "account": payment.cash_or_bank_account_id,
            # T-CASH2: حساب الصندوق/البنك لا يَحمل المورد — وإلا حُسبت
            # حركة النقدية ضمن ذمم المورد فلا يُصفّر السند رصيده. فقط
            # سطر الذمم (AP) يَحمل الشريك.
            "partner": None,
            "debit": Decimal("0"),
            "credit": cash_part,
            "description": f"من الصندوق — {payment.partner.name}",
        })
    if cheques_total > 0:
        payable_acc = resolve_cheques_payable_account(payment.tenant_id)
        credit_lines.append({
            "account": payable_acc.id,
            "partner": None,
            "debit": Decimal("0"),
            "credit": cheques_total,
            "description": f"شيكات صادرة — {payment.partner.name}",
        })

    with transaction.atomic():
        jh = post_journal(
            tenant_id=payment.tenant_id,
            transaction_date=payment.payment_date,
            reference_type='SUPPLIER_PAYMENT',
            reference_id=payment.id,
            description=f"سند صرف — {payment.partner.name} ({payment.amount})",
            lines_data=[
                {
                    "account": ap_account.id,
                    "partner": payment.partner_id,
                    "debit": total,
                    "credit": Decimal("0"),
                    "description": f"دفع مورد — {payment.partner.name}",
                },
                *credit_lines,
            ],
            currency=payment.currency,
            exchange_rate=payment.exchange_rate,
            user=user,
        )
        payment.journal = jh
        payment.is_posted = True
        payment.save(update_fields=["journal", "is_posted"])
        # الشيكات الصادرة تخرج من المسودة بترحيل السند (كما في الجانب الوارد).
        # CHQ-2: الحساب يبقى 2111 حرفياً — المتغيّر أن الحركة صارت تُسجَّل
        # مربوطةً بقيد السند بدل `.update()` أخرس بلا أثر في سجل الشيك.
        if payment_cheques:
            from accounting.services import record_document_cheque_posting
            record_document_cheque_posting(payment_cheques, journal=jh, user=user)
        create_audit_log(
            tenant=payment.tenant,
            user=user,
            action="POST",
            model_name="SupplierPayment",
            object_id=payment.id,
            change_details=f"Posted supplier payment journal={jh.id}",
        )
    return payment


def unpost_supplier_payment(payment: 'SupplierPayment', *, user=None) -> dict:
    """التراجع عن ترحيل سند صرف: حذف قيوده وإعادة شيكاته إلى مسودة — مرآة
    `unpost_customer_payment`.

    بخلاف الجانب الوارد لا مبالغ تُعكس على فواتير الشراء: «المدفوع» هناك مشتق
    لا مخزَّن — `purchase_invoice_payment_summary` ونظيرتها SQL
    (`annotate_purchase_invoice_payment_summary`) كلتاهما تفلتران على
    `is_posted=True`، فقلبُ الراية يكفي المكانين معاً وتعود الفواتير الموزَّع
    عليها «غير مسدَّدة» تلقائياً. التوزيعات تبقى (ربط بلا قيد) فتُحتسب من جديد
    عند إعادة الترحيل.
    """
    from sales.models import SupplierPayment as SP
    if not payment.is_posted:
        raise ValidationError("السند غير مرحّل.")
    with transaction.atomic():
        payment = SP.objects.select_for_update().get(pk=payment.pk)
        if not payment.is_posted:
            raise ValidationError("السند غير مرحّل.")
        # CHQ-2: مرآة الجانب الوارد — شيكٌ صُرف من البنك (أو أُلغي) بعد ترحيل
        # السند يجعل حذف قيده يترك 2111 معلَّقاً والمورد دائناً مرتين.
        from accounting.services import (
            guard_document_cheques_before_unpost,
            record_document_cheque_unposting,
        )
        payment_cheques = list(payment.cheques.all())
        guard_document_cheques_before_unpost(
            payment_cheques, document_label=f"سند الصرف #{payment.id}")
        result = unpost_document(
            tenant_id=payment.tenant_id,
            reference_id=payment.id,
            journal_reference_types=["SUPPLIER_PAYMENT"],
            user=user,
            document_label=f"سند صرف #{payment.id}",
        )
        payment.is_posted = False
        payment.journal = None
        payment.save(update_fields=["is_posted", "journal"])

        # الشيكات الصادرة تعود مسودةً (عكسُ ما فعله الترحيل تماماً).
        record_document_cheque_unposting(payment_cheques, user=user)

        create_audit_log(
            tenant=payment.tenant,
            user=user,
            action="UNPOST",
            model_name="SupplierPayment",
            object_id=payment.id,
            change_details=(
                f"Unposted supplier payment {payment.id}: "
                f"{result['journals_deleted']} journal(s)"
            ),
        )
    logger.info(
        "Unposted supplier payment %s (journals=%s).",
        payment.id, result["journals_deleted"],
    )
    return result


def allocate_supplier_payment(
    payment: 'SupplierPayment', allocations: list[dict], *, user=None
) -> 'SupplierPayment':
    """T-ONACC (المورد): توزيع سند صرف على فواتير شراء — مرآة
    `allocate_customer_payment`.

    بعد الترحيل التوزيع **ربط فقط بلا قيد جديد**: ذمم المورد دُينت وقت الترحيل
    (Dr AP / Cr صندوق) فالتوزيع لا يغيّر أي رصيد دفتري — يحدّد فقط أي فاتورة
    استهلكت أي جزء من السند (يقود `purchase_invoice_payment_summary`).
    """
    from logistics.models import PurchaseInvoice
    from logistics.services import purchase_invoice_payment_summary
    from sales.models import SupplierPayment as SP, SupplierPaymentAllocation

    rows = [
        (int(a["invoice"]), Decimal(str(a.get("amount") or "0")))
        for a in (allocations or [])
    ]
    # كم يسدّد كل توزيع من فاتورته بعملتها — حين لا يكفي سعر السند للتحويل.
    stated_rows = [a.get("amount_in_invoice_currency") for a in (allocations or [])]
    if not rows:
        raise ValidationError("لا توزيعات مُرسَلة.")
    if any(amt <= 0 for _inv_id, amt in rows):
        raise ValidationError("مبلغ التوزيع يجب أن يكون أكبر من صفر.")

    with transaction.atomic():
        payment = SP.objects.select_for_update().get(pk=payment.pk)
        # والموزَّع على مستحقّات لوجستية (المخلّص/الوكيل/الناقل) من السند نفسه —
        # وإلا وُزِّع السند مرّتين: على المستحقّات ثم على الفواتير.
        from logistics.models import LogisticsAccrualAllocation
        already = (
            SupplierPaymentAllocation.objects.filter(payment=payment).aggregate(
                t=Sum("amount")
            )["t"]
            or Decimal("0")
        ) + (
            LogisticsAccrualAllocation.objects.filter(payment=payment).aggregate(
                t=Sum("amount")
            )["t"]
            or Decimal("0")
        )
        # وما استُردّ منه نقداً لم يعد قابلاً للتوزيع.
        from .party_surplus import refunded_total
        already += refunded_total("supplier_payment", payment.pk)
        total_new = sum((amt for _inv_id, amt in rows), Decimal("0"))
        if already + total_new > Decimal(str(payment.amount)) + DEC:
            raise ValidationError(
                f"مجموع التوزيعات ({already + total_new}) يتجاوز مبلغ السند "
                f"({payment.amount}). المتاح للتوزيع: {Decimal(str(payment.amount)) - already}."
            )

        invoices = {
            inv.pk: inv
            for inv in PurchaseInvoice.objects.select_for_update().filter(
                pk__in={inv_id for inv_id, _amt in rows}, tenant_id=payment.tenant_id
            )
        }
        for (inv_id, amt), stated_in in zip(rows, stated_rows):
            inv = invoices.get(inv_id)
            if inv is None:
                raise ValidationError(f"فاتورة الشراء #{inv_id} غير موجودة في هذه الشركة.")
            if inv.partner_id != payment.partner_id:
                raise ValidationError(
                    f"فاتورة الشراء #{inv.invoice_number} لا تخص نفس المورد."
                )
            if not inv.is_posted:
                raise ValidationError(f"فاتورة الشراء #{inv.invoice_number} غير مرحّلة.")
            if inv.is_return:
                raise ValidationError(
                    f"فاتورة الشراء #{inv.invoice_number} مرتجع؛ لا يُخصَّص عليها سند دفع. "
                    "سوِّ المرتجع بتطبيقه على فاتورته الأصلية أو باستردادٍ نقدي."
                )

            amount_in_inv_curr, conv_rate = allocation_in_invoice_currency(
                amt, pay_currency=payment.currency_id, pay_rate=payment.exchange_rate,
                invoice_currency=inv.currency_id, stated_in_invoice=stated_in,
            )
            remaining = purchase_invoice_payment_summary(inv)["remaining_balance"]
            if amount_in_inv_curr > remaining + DEC:
                raise ValidationError(
                    f"مبلغ التوزيع ({amount_in_inv_curr}) يتجاوز المتبقي على "
                    f"فاتورة الشراء #{inv.invoice_number} ({remaining})."
                )

            SupplierPaymentAllocation.objects.create(
                tenant_id=payment.tenant_id,
                payment=payment,
                invoice=inv,
                amount=amt,
                amount_in_invoice_currency=amount_in_inv_curr,
                conversion_rate=conv_rate,
            )
            # ملخّص الدفع مُخزَّن على الكائن — نُبطله كي يعكس التوزيع الجديد.
            inv._payment_summary_cache = None
            logger.info(
                "Supplier payment %s allocated %s → purchase invoice %s",
                payment.id, amt, inv.invoice_number,
            )

        create_audit_log(
            tenant=payment.tenant,
            user=user,
            action="ALLOCATE",
            model_name="SupplierPayment",
            object_id=payment.id,
            change_details=(
                f"Allocated {total_new} to {len(rows)} purchase invoice(s); "
                f"total allocated={already + total_new} of {payment.amount}"
            ),
        )

    return payment


def deallocate_supplier_payment(allocation, *, user=None) -> 'SupplierPayment':
    """A1-3 (المورد): فكّ توزيعٍ واحد من سند صرف — مرآة `deallocate_customer_payment`.

    بخلاف جانب العميل لا `amount_paid` مخزَّن يُعكَس: «المدفوع» على فاتورة الشراء
    مشتقٌّ من التوزيعات المرحّلة (`purchase_invoice_payment_summary`)، فحذفُ صفّ
    التوزيع يكفي والمبلغ يعود «على الحساب». ولا فرق عملة يُرفض لأجله: ترحيل سند
    الصرف قيدٌ واحد (Dr ذمم / Cr صندوق) لا يعرف التوزيع ولا يقيّد فروقات عملة.
    سند التسوية التلقائية لفاتورة نقدية يُرفض كنظيره — يُحرَّر مع فاتورته.
    """
    from logistics.services import is_auto_cash_purchase_settlement
    from sales.models import SupplierPayment as SP, SupplierPaymentAllocation

    with transaction.atomic():
        payment = SP.objects.select_for_update().get(pk=allocation.payment_id)
        alloc = (
            SupplierPaymentAllocation.objects.select_related("invoice")
            .filter(pk=allocation.pk, payment=payment).first()
        )
        if alloc is None:
            raise ValidationError("التوزيع غير موجود على هذا السند.")
        inv = alloc.invoice
        if payment.is_posted and is_auto_cash_purchase_settlement(payment, inv):
            raise ValidationError(
                f"السند #{payment.id} تسويةٌ تلقائية لفاتورة الشراء النقدية "
                f"{inv.invoice_number} — لا يُفكّ توزيعه. ألغِ ترحيل الفاتورة بدلاً من ذلك."
            )
        amount = alloc.amount
        alloc.delete()
        create_audit_log(
            tenant=payment.tenant,
            user=user,
            action="DEALLOCATE",
            model_name="SupplierPayment",
            object_id=payment.id,
            change_details=(
                f"Deallocated {amount} from purchase invoice {inv.invoice_number} "
                f"(posted={payment.is_posted})"
            ),
        )
    logger.info(
        "Supplier payment %s deallocated %s ← purchase invoice %s",
        payment.id, amount, inv.invoice_number,
    )
    return payment


# ── N8-T13: VatStatement builder ─────────────────────────────

def build_vat_statement(
    tenant_id: int,
    period_from,
    period_to,
    *,
    user=None,
):
    """يُولّد كشف ض.ق.م دوري — الأرقام من `accounting.services.vat_period_totals`
    وحدها (issue #79): الدفتر يرى كل مصدر ضريبة (سند مصروف، إيصال استلام،
    فاتورة شراء، فاتورة بيع) لا فواتير المبيعات وحدها. نفس الدالّة يستدعيها
    `VatReportView` (المعاينة) و`client_financial_summary` (ملخص الزبون في
    `accountant_portal`) فيتّفق الثلاثة دائماً على الرقم.

    P-H-6: مَلفوف بـtransaction.atomic()، ويَرفض الفترات المتداخلة مع كشوف
    موجودة — فرادة (شركة، من، إلى) هي حارس الاحتساب المزدوج الوحيد الآن
    (سقط `vat_statement__isnull=True` كآلية اختيار؛ الحقل يبقى للتاريخ). قفل
    `select_for_update` على فواتير الفترة يبقى لتسلسل مُولِّدَين متزامنَين على
    فترتين متقاطعتين — لا للاحتساب.
    """
    from sales.models import VatStatement
    from accounting.services import next_document_number, vat_period_totals

    with transaction.atomic():
        # P-H-6: reject overlapping period windows for the same tenant.
        # Combined with the DB-level UniqueConstraint on
        # (tenant, period_from, period_to) this catches both exact-match
        # races and accidental overlap.
        overlap = VatStatement.objects.filter(
            tenant_id=tenant_id,
            period_from__lte=period_to,
            period_to__gte=period_from,
        ).first()
        if overlap:
            raise ValidationError(
                f"يوجد كشف ضريبة يُغطّي هذه الفترة بالفعل: «{overlap.statement_number}» "
                f"({overlap.period_from} → {overlap.period_to})."
            )

        # Lock the candidate invoices so a concurrent generator cannot
        # build an overlapping statement while this one is in flight —
        # مُجرّد قفلٍ للتزامن؛ الأرقام أدناه من الدفتر لا من هذه الفواتير.
        invoice_ids = list(
            SalesInvoice.objects.select_for_update().filter(
                tenant_id=tenant_id,
                status=SalesInvoice.STATUS_POSTED,
                invoice_date__gte=period_from,
                invoice_date__lte=period_to,
            ).values_list('pk', flat=True)
        )

        totals = vat_period_totals(tenant_id, period_from, period_to)
        total_sales_vat = totals['output']['balance_payable']
        total_purchase_vat = totals['input']['balance']
        net_vat = totals['net_payable']

        stmt_no = f"VAT-{next_document_number(tenant_id, 'vat_statement')}"

        stmt = VatStatement.objects.create(
            tenant_id=tenant_id,
            statement_number=stmt_no,
            period_from=period_from,
            period_to=period_to,
            total_sales_vat=total_sales_vat,
            total_purchase_vat=total_purchase_vat,
            net_vat=net_vat,
            created_by=user,
        )

        # تاريخٌ لا احتساب: يربط فواتير الفترة بالكشف للتتبّع فقط.
        updated = SalesInvoice.objects.filter(pk__in=invoice_ids).update(vat_statement=stmt)

        create_audit_log(
            tenant=stmt.tenant,
            user=user,
            action="CREATE",
            model_name="VatStatement",
            object_id=stmt.id,
            change_details=f"Created VAT statement {stmt_no}: {updated} invoice(s) tagged, net={net_vat} (ledger-sourced)",
        )
        return stmt


def vat_statement_diff_report(tenant_id: int) -> list[dict]:
    """تقرير فرقٍ للقراءة فقط (issue #79): لكل كشف ض.ق.م محفوظ، المحفوظ مقابل
    ما تحسبه `accounting.services.vat_period_totals` الآن لنفس الفترة. **لا
    يكتب صفاً ولا يمسّ كشفاً محفوظاً** — الكشوف `final` القائمة لا أثر رجعي
    عليها؛ تصحيحها بإقرار معدَّل لا بإعادة احتساب صامتة.
    """
    from sales.models import VatStatement
    from accounting.services import vat_period_totals

    rows = []
    for stmt in VatStatement.objects.filter(tenant_id=tenant_id).order_by('period_from'):
        computed = vat_period_totals(tenant_id, stmt.period_from, stmt.period_to)
        computed_net = computed['net_payable']
        stored_net = Decimal(stmt.net_vat)
        rows.append({
            'statement_id': stmt.id,
            'statement_number': stmt.statement_number,
            'period_from': stmt.period_from,
            'period_to': stmt.period_to,
            'status': stmt.status,
            'stored_sales_vat': Decimal(stmt.total_sales_vat),
            'stored_purchase_vat': Decimal(stmt.total_purchase_vat),
            'stored_net_vat': stored_net,
            'computed_sales_vat': computed['output']['balance_payable'],
            'computed_purchase_vat': computed['input']['balance'],
            'computed_net_vat': computed_net,
            'matches': stored_net == computed_net,
            'difference': computed_net - stored_net,
        })
    return rows




# ── A2-1: «اعتماد نهائي» — قفلٌ ضريبيٌّ حقيقي ─────────────────────────────

def finalize_vat_statement(
    tenant_id: int,
    *,
    statement_id: int | None = None,
    period_from=None,
    period_to=None,
    user=None,
):
    """يعتمد كشف ض.ق.م نهائياً — يحفظ أرقامه من الدفتر ثم يضعه `final`.

    إمّا `statement_id` (كشفٌ محفوظ لهذه الشركة) وإمّا `period_from`/`period_to`:
    يُعتمد الكشف المطابق للفترة حرفياً إن وُجد، وإلا يُولَّد عبر
    `build_vat_statement` (برفض التداخل نفسه). **الأرقام تُحدَّث من
    `accounting.services.vat_period_totals` لحظة الاعتماد** — مسودةٌ حُفظت قبل
    ترحيلاتٍ لاحقة لا تُقفَل بأرقامٍ بائتة. بعد الاعتماد لا أثر رجعي: لا تُعاد
    كتابة الأرقام، و`accounting.services.assert_no_final_vat_statement` يرفض
    **الترحيل** (`post_journal`) و**فكّه** (`unpost_document`) بتاريخٍ داخل الفترة.
    المخرج الوحيد `reopen_vat_statement`.
    """
    from sales.models import VatStatement
    from accounting.services import vat_period_totals

    with transaction.atomic():
        if statement_id is not None:
            stmt = (
                VatStatement.objects.select_for_update()
                .filter(tenant_id=tenant_id, pk=statement_id)
                .first()
            )
            if stmt is None:
                raise VatStatement.DoesNotExist("كشف الضريبة غير موجود في هذه الشركة.")
        else:
            if not period_from or not period_to or period_from > period_to:
                raise ValidationError("حدود فترة الكشف غير صالحة.")
            stmt = (
                VatStatement.objects.select_for_update()
                .filter(tenant_id=tenant_id, period_from=period_from, period_to=period_to)
                .first()
            )
            if stmt is None:
                stmt = build_vat_statement(tenant_id, period_from, period_to, user=user)

        if stmt.status == VatStatement.STATUS_FINAL:
            raise ValidationError(
                f"كشف الضريبة «{stmt.statement_number}» معتمدٌ نهائياً أصلاً."
            )

        totals = vat_period_totals(tenant_id, stmt.period_from, stmt.period_to)
        stmt.total_sales_vat = totals['output']['balance_payable']
        stmt.total_purchase_vat = totals['input']['balance']
        stmt.net_vat = totals['net_payable']
        stmt.status = VatStatement.STATUS_FINAL
        stmt.save(update_fields=['total_sales_vat', 'total_purchase_vat', 'net_vat', 'status'])

        create_audit_log(
            tenant=stmt.tenant,
            user=user,
            action="UPDATE",
            model_name="VatStatement",
            object_id=stmt.id,
            change_details=(
                f"VAT statement {stmt.statement_number} set final "
                f"({stmt.period_from} → {stmt.period_to}) net={stmt.net_vat} — "
                "اعتماد نهائي: الترحيل وفكّه داخل الفترة مقفلان"
            ),
        )
        return stmt


def reopen_vat_statement(statement, *, user=None, reason: str = ""):
    """المخرج الوحيد من القفل الضريبي — يعيد الكشف `draft` بسببٍ مكتوب يُحفظ في
    سجل التدقيق (مرآة `FiscalPeriodViewSet.reopen_period`). صلاحية المدير وحده
    تُفرض في الواجهة البرمجية (`accounting/views.py` — `VatStatementViewSet.reopen`)."""
    from sales.models import VatStatement

    cleaned = (reason or "").strip()
    if not cleaned:
        raise ValidationError("سبب إعادة فتح الكشف مطلوب — يُحفظ في سجل التدقيق.")
    with transaction.atomic():
        stmt = VatStatement.objects.select_for_update().get(pk=statement.pk)
        if stmt.status != VatStatement.STATUS_FINAL:
            raise ValidationError(f"كشف الضريبة «{stmt.statement_number}» ليس معتمداً نهائياً.")
        stmt.status = VatStatement.STATUS_DRAFT
        stmt.save(update_fields=['status'])
        create_audit_log(
            tenant=stmt.tenant,
            user=user,
            action="UPDATE",
            model_name="VatStatement",
            object_id=stmt.id,
            change_details=(
                f"VAT statement {stmt.statement_number} reopened — السبب: {cleaned[:400]}"
            ),
        )
        return stmt
