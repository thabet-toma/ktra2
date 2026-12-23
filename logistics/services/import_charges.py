"""رسوم فواتير الاستيراد والضريبة وربط حساباتها وسطر دائنها في القيد."""

import logging
from decimal import Decimal

from accounting.models import Account

from .common import DEC

logger = logging.getLogger(__name__)


def purchase_journal_settlement_debit(invoice) -> Decimal:
    """ما سُوّي **داخل قيد فاتورة الشراء نفسه** — مجموع مدين ذمم المورد فيه.

    قبل Feature 2 كانت الفاتورة النقدية تُرحَّل بقسمين: إثباتٌ يدائن الذمم ثم
    «Section B» يدينها ويدائن الصندوق — تسويةٌ داخل القيد بلا سند صرف. تلك
    القيود متوازنة وصحيحة، فحسابُها «مدفوعاً» حقٌّ لا افتراض؛ وحذفُ القاعدة كان
    سيقلب فواتير تاريخية مسدَّدة إلى «غير مدفوعة».

    اليوم لا يُنتج الترحيل هذا السطر إطلاقاً (يثبته `test_pi_subledger_routing`)،
    فالقيمة صفرٌ لكل فاتورة جديدة وتبقى القاعدة واحدة للزمنين.

    المرجع مستثنى: هو يدين الذمم **بحكم تعريفه** لا تسويةً. مرآة
    `sales/services/settlement_checks.py` (`invoice_journal_settlement_credit`).
    """
    from django.db.models import Sum

    from accounting.models import JournalLine

    if getattr(invoice, "is_return", False):
        return Decimal("0")
    if not invoice.journal_id:
        return Decimal("0")
    ap_account_id = getattr(invoice.partner, "linked_account_id", None)
    if not ap_account_id:
        return Decimal("0")
    total = JournalLine.objects.filter(
        journal_id=invoice.journal_id, account_id=ap_account_id, debit__gt=0,
    ).aggregate(total=Sum("debit"))["total"]
    return Decimal(str(total or 0)).quantize(DEC)


def _is_import_supplier_doc(invoice) -> bool:
    from logistics.models import PurchaseInvoice

    return (
        invoice.invoice_type == PurchaseInvoice.INVOICE_TYPE_INTERNATIONAL
        and not getattr(invoice, "is_return", False)
    )


def import_deal_payments_ap_debit(invoice) -> Decimal:
    """3ب: دفعات صفقة الفاتورة الدولية المرحّلة — مدينُها على ذمم المورد.

    الدفعة تُرحَّل قبل الفاتورة غالباً (`deals.post_payment`: مدين ذمم المورد /
    دائن البنك) فلا يربطها سندٌ بالفاتورة، وكانت الفاتورة «غير مدفوعة» والمورد
    مسدَّد. تُقرأ من سطر الذمم في قيدها — ما سدّدته الدفاتر فعلاً بسعر الترحيل.
    مرآة `annotate_purchase_invoice_payment_summary` (`list_deal_paid`).

    تُقرأ **بالأساس** (`base_debit`): قيد الدفعة دولارٌ اسمي بسعرها، والاسميّ 690
    لدفعةٍ قيمتها 2,235.60 ₪ (INV-0021 على الإنتاج) — والتكلفة المقابلة بالشيكل.
    """
    from django.db.models import Sum

    from accounting.models import JournalLine

    if not _is_import_supplier_doc(invoice) or not invoice.deal_id:
        return Decimal("0")
    ap_account_id = getattr(invoice.partner, "linked_account_id", None)
    if not ap_account_id:
        return Decimal("0")
    total = JournalLine.objects.filter(
        tenant_id=invoice.tenant_id, account_id=ap_account_id, debit__gt=0,
        journal__logisticspayment__deal_id=invoice.deal_id,
        journal__logisticspayment__is_posted=True,
    ).aggregate(total=Sum("base_debit"))["total"]
    return Decimal(str(total or 0)).quantize(DEC)


def import_invoice_ap_credit(invoice) -> Decimal | None:
    """ما دائن به ترحيلُ الفاتورة الدولية ذممَ المورد — حصّته وحده منذ أن صار
    الترحيل يُعيد حصص الشحن والتخليص والنقل إلى استحقاقاتها. None لغير المرحّلة.
    مرآة `annotate_purchase_invoice_payment_summary` (`list_import_ap_credit`)."""
    from django.db.models import Sum

    from accounting.models import JournalLine

    if not _is_import_supplier_doc(invoice) or not invoice.is_posted or not invoice.journal_id:
        return None
    ap_account_id = getattr(invoice.partner, "linked_account_id", None)
    if not ap_account_id:
        return None
    total = JournalLine.objects.filter(
        journal_id=invoice.journal_id, account_id=ap_account_id, credit__gt=0,
    ).aggregate(total=Sum("base_credit"))["total"]
    return Decimal(str(total)).quantize(DEC) if total else None


def purchase_invoice_fees_total(invoice) -> Decimal:
    """رسوم الفاتورة التي يدائن بها **المورد** — بلا رسمٍ له طرفٌ دائن غيره
    (`PurchaseInvoiceFee.credit_partner`/`credit_account`): ذاك يُدائَن لجهته في قيد
    الترحيل، فلا يدخل ذمّة المورد ولا مستحقّه ولا مدفوعه/متبقّيه. نسخة SQL في
    `annotate_purchase_invoice_payment_summary`."""
    return sum(
        (Decimal(str(f.amount or 0)) for f in invoice.fees.all() if not f.has_credit_party),
        Decimal("0"),
    ).quantize(DEC)


def purchase_invoice_vat_base_fees_total(invoice, fees=None) -> Decimal:
    """مبالغ الرسوم «ضمن أساس الضريبة» (`is_taxable`) — تُضاف لأساس ضريبة الفاتورة.
    مرآتها في الواجهة `frontend_v2/utils/invoiceTaxesAndFees.ts` (`vatBaseFeesIls`)."""
    rows = invoice.fees.all() if fees is None else fees
    return sum(
        (Decimal(str(f.amount or 0)) for f in rows if f.is_taxable),
        Decimal("0"),
    ).quantize(DEC)


def fee_credit_party_error(fee, invoice) -> str | None:
    """سبب رفض الطرف الدائن لرسم، أو None. مصدرٌ واحد للحفظ (`serializers/invoices.py`)
    وللترحيل. يقبل صفّ رسمٍ أو قاموس حقوله."""
    from accounting.services import is_cash_or_bank_account

    get = (fee.get if isinstance(fee, dict) else (lambda k, d=None: getattr(fee, k, d)))
    partner, account = get('credit_partner'), get('credit_account')
    if partner is not None and account is not None:
        return 'الطرف الدائن للرسم جهةٌ أو حساب — لا الاثنان معاً.'
    if partner is None and account is None:
        return None
    if get('is_taxable'):
        # ضريبة الرسم تدخل ضريبة الفاتورة التي يُدائَن بها المورد — لا جهتُه.
        return 'رسمٌ دائنُه جهةٌ غير المورد لا يدخل أساس ضريبة الفاتورة.'
    if partner is not None:
        if partner.tenant_id != invoice.tenant_id:
            return 'الجهة الدائنة من شركةٍ أخرى.'
        if not partner.linked_account_id:
            return f'الجهة «{partner.name}» بلا حساب ذمم مربوط — اربطها بحسابها أولاً.'
        target = partner.linked_account
    else:
        if account.tenant_id != invoice.tenant_id:
            return 'الحساب الدائن من شركةٍ أخرى.'
        target = account
    if is_cash_or_bank_account(target):
        return ('الطرف الدائن لا يكون صندوقاً أو بنكاً — ذاك دفعٌ لا تحميل؛ '
                'سجّل الرسم على جهته ثم ادفعه بسند صرف.')
    if invoice.deal_id:
        from logistics.payment_posting import live_archive_deal_journals
        if live_archive_deal_journals(invoice.tenant_id, [invoice.deal_id]):
            return 'فاتورة صفقة أرشيف — ترحيلها مقفل، فلا رسم بطرفٍ دائن عليها.'
    return None


def import_fee_credit_account(invoice, description):
    """دائن رسم الفاتورة الدولية = حسابُه هو: ذمّةٌ باسم الرسم تحت «مستحقات رسوم
    الاستيراد» (`accounting.services.resolve_import_fee_accrual_account`، يُنشأ إن غاب).
    None لغير الدولية (رسم المحلية على المورد كما كان) أو لاسمٍ فارغ."""
    from logistics.models import PurchaseInvoice

    if invoice.invoice_type != PurchaseInvoice.INVOICE_TYPE_INTERNATIONAL or invoice.is_return:
        return None
    if not str(description or '').strip():
        return None
    if invoice.deal_id:
        # صفقة أرشيف: ترحيلها مقفل — لا ربط، فيبقى تعديلُ رسومها كما كان.
        from logistics.payment_posting import live_archive_deal_journals
        if live_archive_deal_journals(invoice.tenant_id, [invoice.deal_id]):
            return None
    from accounting.services import resolve_import_fee_accrual_account

    account, created = resolve_import_fee_accrual_account(invoice.tenant_id, description)
    if created:
        logger.info('import fee accrual account created invoice=%s fee=%s account=%s',
                    invoice.pk, description, account.code)
    return account


def import_invoice_capitalizes_all(invoice) -> bool:
    """قرار المالك (2026-10-07): كل ما في الفاتورة الدولية تكلفةُ بضاعتها — ضريبتها
    (ض.ق.م الأساسية) وكل رسومها (والضريبة المستقلة رسمٌ) فوق المورد والشحن والتخليص
    والنقل والعمولات؛ لا مصروف ولا ضريبة مدخلات. المحلية بخيار رسمها و1105 كما هي.
    المرتجع يعكس قيد أصله (`_international_return_split`) فلا تمرّ عليه القاعدة."""
    from logistics.models import PurchaseInvoice

    return (invoice.invoice_type == PurchaseInvoice.INVOICE_TYPE_INTERNATIONAL
            and not invoice.is_return)


def purchase_fee_capitalized(invoice, fee) -> bool:
    """يدخل الرسم تكلفة البضاعة؟ المرحّلة كما رُحِّلت (`capitalize_to_inventory` — يثبّته
    الترحيل، فرسمٌ رُحِّل مصروفاً قبل القرار يبقى كذلك حتى «أعد الاحتساب والترحيل»)؛
    والمسودة الدولية دائماً، والمحلية بخيارها."""
    if fee.capitalize_to_inventory:
        return True
    return not invoice.is_posted and import_invoice_capitalizes_all(invoice)


def capitalize_import_fees(invoice, fees) -> None:
    """يثبّت رسملة كل رسمٍ دوليّ قبل قيده (يحفظ) — رسمٌ قديم الخيار يُرحَّل تكلفةً."""
    if not import_invoice_capitalizes_all(invoice):
        return
    for fee in fees:
        if fee.capitalize_to_inventory:
            continue
        fee.capitalize_to_inventory = True
        fee.save(update_fields=['capitalize_to_inventory'])
        logger.info('import fee capitalized invoice=%s fee=%s amount=%s',
                    invoice.pk, fee.pk, fee.amount)


def resolve_purchase_vat_input_account(tenant):
    """حساب ضريبة المدخلات لقيد فاتورة الشراء — أو None: ربط إعدادات المبيعات
    (`SalesSettings.vat_input_account`)، ثم ضريبة شراء فعّالة بحساب أصول، ثم 1105."""
    from accounting.models import TaxRate
    from sales.models import SalesSettings

    ss = SalesSettings.objects.filter(tenant=tenant).first()
    if ss and ss.vat_input_account_id:
        return ss.vat_input_account
    purchase_tax = TaxRate.objects.filter(
        tenant=tenant, is_active=True, direction='purchase',
    ).select_related('tax_account').first()
    if purchase_tax and purchase_tax.tax_account and purchase_tax.tax_account.account_type == 'Asset':
        return purchase_tax.tax_account
    return Account.objects.filter(tenant=tenant, code="1105").first()


def import_invoice_capitalized_tax(invoice) -> Decimal:
    """ضريبة الفاتورة التي في تكلفة بضاعتها (`import_invoice_capitalizes_all`): المسودة
    كلّها؛ والمرحّلة ما لم يُدِنه قيدُها ضريبةَ مدخلات — رُحّلت قبل القرار ⇒ صفر حتى
    «أعد الاحتساب والترحيل». صفرٌ لغير الدولية."""
    from django.db.models import Sum

    tax = Decimal(str(invoice.tax_amount or 0)).quantize(DEC)
    if tax <= 0 or not import_invoice_capitalizes_all(invoice):
        return Decimal('0')
    if not invoice.is_posted or not invoice.journal_id:
        return tax
    vat_account = resolve_purchase_vat_input_account(invoice.tenant)
    if vat_account is None:
        return tax
    agg = invoice.journal.lines.filter(account=vat_account).aggregate(d=Sum('debit'), c=Sum('credit'))
    posted_vat = Decimal(str(agg['d'] or 0)) - Decimal(str(agg['c'] or 0))
    return max(tax - posted_vat, Decimal('0')).quantize(DEC)


def import_invoice_tax_payable(invoice) -> Decimal:
    """ضريبة الفاتورة الدولية التي دائنُها «ضريبة الاستيراد المستحقة» لا ذمّة المورد (قرار
    المالك: المورد الأجنبي لا يقبضها): المسودة كلّها — ما سيكتبه ترحيلها؛ والمرحّلة ما دائن
    به قيدُها الحسابَ فعلاً، فقيدٌ قديم دائن المورد بها يُبقيها عليه حتى «أعد الاحتساب
    والترحيل». صفرٌ لغير الدولية."""
    from django.db.models import Sum

    from accounting.services import resolve_import_tax_payable_account

    tax = Decimal(str(invoice.tax_amount or 0)).quantize(DEC)
    if tax <= 0 or not import_invoice_capitalizes_all(invoice):
        return Decimal('0')
    if not invoice.is_posted:
        return tax
    account, _created = resolve_import_tax_payable_account(invoice.tenant_id, create=False)
    if account is None or not invoice.journal_id:
        return Decimal('0')
    agg = invoice.journal.lines.filter(account=account).aggregate(d=Sum('debit'), c=Sum('credit'))
    credited = Decimal(str(agg['c'] or 0)) - Decimal(str(agg['d'] or 0))
    return min(max(credited, Decimal('0')), tax).quantize(DEC)


def import_invoice_posted_off_cost(invoice) -> dict:
    """ما رحّله قيدُ فاتورةٍ دولية خلاف القاعدة: {'tax': ضريبةٌ على المدخلات، 'fees': [(الرسم،
    مبلغه)] مصروفاً، 'tax_on_supplier': ضريبةٌ دائنُها ذمّة المورد لا «ضريبة الاستيراد
    المستحقة»}. فارغٌ ⇒ قيدها على القاعدة. «أعد الاحتساب والترحيل» يعيد بناءه
    (`landed_cost._posted_capitalization_drifted`)."""
    if not invoice.is_posted or not import_invoice_capitalizes_all(invoice):
        return {'tax': Decimal('0'), 'fees': [], 'tax_on_supplier': Decimal('0')}
    tax = (Decimal(str(invoice.tax_amount or 0)) - import_invoice_capitalized_tax(invoice)).quantize(DEC)
    fees = [(f, Decimal(str(f.amount or 0)).quantize(DEC)) for f in invoice.fees.all()
            if not f.capitalize_to_inventory and Decimal(str(f.amount or 0)) > 0]
    on_supplier = (Decimal(str(invoice.tax_amount or 0)) - import_invoice_tax_payable(invoice)).quantize(DEC)
    return {'tax': max(tax, Decimal('0')), 'fees': fees,
            'tax_on_supplier': max(on_supplier, Decimal('0'))}


def bind_import_fee_credit_accounts(invoice, fees) -> None:
    """يربط كلَّ رسمٍ دوليٍّ بلا طرفٍ دائن بحسابه (يحفظ) — الرسوم القديمة تُربط عند
    الترحيل فلا يُدائَن المورد برسمٍ ليس له."""
    for fee in fees:
        if fee.has_credit_party:
            continue
        account = import_fee_credit_account(invoice, fee.description)
        if account is None:
            continue
        fee.credit_account = account
        fee.save(update_fields=['credit_account'])
        logger.info('import fee bound to its accrual account invoice=%s fee=%s account=%s',
                    invoice.pk, fee.pk, account.code)


def purchase_invoice_fee_credit_line(fee, invoice_number) -> dict:
    """سطر الدائن لرسمٍ له طرفٌ دائن: حساب الجهة المربوط بوسمها، أو الحساب بلا طرف."""
    if fee.credit_partner_id:
        account_id, partner_id = fee.credit_partner.linked_account_id, fee.credit_partner_id
        who = fee.credit_partner.name
    else:
        account_id, partner_id = fee.credit_account_id, None
        who = fee.credit_account.name
    return {
        'account': account_id,
        'debit': Decimal('0'),
        'credit': Decimal(str(fee.amount or 0)).quantize(DEC),
        'partner': partner_id,
        'description': f"{fee.description} — دائن {who} — {invoice_number}"[:500],
    }
