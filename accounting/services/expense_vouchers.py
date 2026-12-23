"""سندات المصروف: إنشاؤها وترحيلها وإلغاء ترحيلها."""
import logging

from django.core.exceptions import ValidationError
from django.db import transaction
from ..models import Account
from decimal import Decimal
from django.utils import timezone

from .numbering import next_document_number
from .currency import require_payment_rate
from .named_accounts import (
    EXPENSE_VOUCHER_PARENT_CODE,
    resolve_expense_account,
)
from .journal import (
    create_audit_log,
    post_journal,
)
from .unposting import unpost_document
from .cash_accounts import resolve_cash_account
from .cash_boxes import _ensure_coa_account
from .revenue_vouchers import _voucher_account_entry_is_linked

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────
#  issue #56 — سند مصروف: مستند مصاريف عام لكل الشركات
# ─────────────────────────────────────────────────────────

#: كودا الحسابين المعياريين اللذين يُدائنهما سند المصروف خارج «صندوق/بنك».
EXPENSE_VOUCHER_VAT_INPUT_CODE = "1105"
EXPENSE_VOUCHER_TRADE_PAYABLES_CODE = "2101"


def create_expense_voucher(
    *, tenant, date, amount, currency, tax_amount=Decimal("0"), exchange_rate=None,
    payment_method, expense_account=None, expense_account_name=None, expense_parent_code=None,
    cash_or_bank_account_id=None, beneficiary_partner=None, beneficiary_name="",
    description="", attachment_url="", kind=None, user=None,
):
    """ينشئ سند مصروف ويرحّله فوراً — نداءٌ واحد ذرّي (نمط `create_cash_transfer`).

    الترحيل حصراً عبر `post_journal`:
        مدين: حساب المصروف
        مدين: 1105 ض.ق.م مدخلات        (إن وُجدت ضريبة)
            دائن: الصندوق/البنك · 2111 شيكات برسم الدفع · 2101/حساب المستفيد

    `beneficiary_partner` اختياري تماماً — الفرق الجوهري عن `SupplierPayment`
    الذي يفرض مورّداً. بلا مستفيد ولا شريك، «على الحساب» يقع على 2101 العام.

    `kind` (issue #80): `KIND_NORMAL` (افتراضي) أو `KIND_RETURN` — الأخير يقلب
    اتجاه كل أسطر القيد (مدين↔دائن) بعد بنائها بالمبلغ الموجب نفسه، مرآة عكس
    إشارات فروع `SalesInvoice.invoice_kind` الأربعة في `sales/services/invoice_posting.py`.
    """
    from ..models import ExpenseVoucher

    tenant_id = tenant.pk
    amount = Decimal(str(amount or 0)).quantize(Decimal("0.01"))
    if amount <= 0:
        raise ValidationError("مبلغ المصروف يجب أن يكون أكبر من صفر.")
    tax_amount = Decimal(str(tax_amount or 0)).quantize(Decimal("0.01"))
    if tax_amount < 0 or tax_amount > amount:
        raise ValidationError("ضريبة المدخلات غير صالحة.")
    # الشيكل 1؛ وغيره سعر السند المُدخَل إلزاماً — لا `or 1` صامت.
    exchange_rate = require_payment_rate(currency, exchange_rate)
    when = date or timezone.localdate()
    kind = kind or ExpenseVoucher.KIND_NORMAL
    if kind not in (ExpenseVoucher.KIND_NORMAL, ExpenseVoucher.KIND_RETURN):
        raise ValidationError("نوع السند غير صالح.")

    if expense_account is None:
        if _voucher_account_entry_is_linked(tenant_id):
            raise ValidationError(
                "إعدادات الشركة تُلزم بربط سند المصروف بحسابٍ من شجرة الحسابات "
                "— اختر الحساب بدل كتابة اسمه."
            )
        if not expense_account_name:
            raise ValidationError("حدّد حساب المصروف أو اكتب اسمه لإنشائه.")
        expense_account, _created = resolve_expense_account(
            tenant_id, expense_account_name,
            expense_parent_code or EXPENSE_VOUCHER_PARENT_CODE,
        )
        if expense_account is None:
            raise ValidationError(
                "تعذّر تحديد حساب المصروف — تأكد من وجود «52 المصاريف التشغيلية» "
                "في شجرة الحسابات."
            )
    elif expense_account.tenant_id != tenant_id:
        raise ValidationError("حساب المصروف لا يتبع هذه الشركة.")

    credit_partner_id = None
    if payment_method == ExpenseVoucher.PAYMENT_CHEQUE:
        from sales.services.calc import resolve_cheques_payable_account
        credit_account = resolve_cheques_payable_account(tenant_id)
    elif payment_method == ExpenseVoucher.PAYMENT_ON_ACCOUNT:
        if beneficiary_partner is not None:
            if beneficiary_partner.tenant_id != tenant_id:
                raise ValidationError("المستفيد لا يتبع هذه الشركة.")
            from logistics.services import _resolve_ap_account
            credit_account = _resolve_ap_account(beneficiary_partner)
            credit_partner_id = beneficiary_partner.id
        else:
            credit_account = _ensure_coa_account(tenant, EXPENSE_VOUCHER_TRADE_PAYABLES_CODE)
            if credit_account is None:
                raise ValidationError(
                    "تعذّر تحديد حساب الدائنين (2101) للمصروف على الحساب."
                )
    else:
        credit_account = resolve_cash_account(
            tenant_id, explicit_account_id=cash_or_bank_account_id, user=user, required=True)

    net_expense = (amount - tax_amount).quantize(Decimal("0.01"))
    label = description or "سند مصروف"
    beneficiary_label = beneficiary_name or (beneficiary_partner.name if beneficiary_partner else "")

    debit_lines = [{
        "account": expense_account.id, "partner": None,
        "debit": net_expense, "credit": Decimal("0"),
        "description": label,
    }]
    if tax_amount > 0:
        vat_account = Account.objects.filter(
            tenant_id=tenant_id, code=EXPENSE_VOUCHER_VAT_INPUT_CODE, account_type="Asset",
        ).first()
        if not vat_account:
            raise ValidationError(
                "ضريبة المدخلات > 0 تتطلب حساب «1105 ضريبة القيمة المضافة - مدخلات» "
                "من نوع Asset."
            )
        debit_lines.append({
            "account": vat_account.id, "partner": None,
            "debit": tax_amount, "credit": Decimal("0"),
            "description": "ضريبة مدخلات — سند مصروف",
        })

    journal_lines = [
        *debit_lines,
        {
            "account": credit_account.id, "partner": credit_partner_id,
            "debit": Decimal("0"), "credit": amount,
            "description": f"سند مصروف — {beneficiary_label or 'بلا مستفيد'}",
        },
    ]
    # issue #80: المرتجع يقلب مدين↔دائن بعد بناء الأسطر بالمبلغ الموجب نفسه —
    # مرآة عكس إشارات القيد للمراجيع في `sales/services/invoice_posting.py`.
    if kind == ExpenseVoucher.KIND_RETURN:
        for jl in journal_lines:
            jl["debit"], jl["credit"] = jl["credit"], jl["debit"]

    kind_label = "مرتجع " if kind == ExpenseVoucher.KIND_RETURN else ""

    with transaction.atomic():
        voucher = ExpenseVoucher.objects.create(
            tenant=tenant, date=when, expense_account=expense_account,
            amount=amount, tax_amount=tax_amount, currency=currency,
            exchange_rate=exchange_rate, payment_method=payment_method, kind=kind,
            cash_or_bank_account_id=(
                cash_or_bank_account_id if payment_method == ExpenseVoucher.PAYMENT_CASH else None
            ),
            beneficiary_partner=beneficiary_partner, beneficiary_name=beneficiary_name or "",
            description=description or "", attachment_url=attachment_url or "",
            created_by=user if getattr(user, "is_authenticated", False) else None,
        )
        voucher.number = next_document_number(tenant_id, "expense_voucher")

        jh = post_journal(
            tenant_id=tenant_id, transaction_date=when,
            reference_type="EXPENSE_VOUCHER", reference_id=voucher.id,
            description=(
                f"{kind_label}{label} — {beneficiary_label}" if beneficiary_label
                else f"{kind_label}{label}"
            ),
            lines_data=journal_lines,
            currency=currency, exchange_rate=exchange_rate, user=user,
        )
        voucher.journal = jh
        voucher.is_posted = True
        voucher.save(update_fields=["number", "journal", "is_posted"])

    create_audit_log(
        tenant=tenant, user=user, action="POST", model_name="ExpenseVoucher",
        object_id=voucher.id, change_details=f"Posted expense voucher journal={jh.id}",
    )
    logger.info(
        "create_expense_voucher: tenant=%s voucher=%s amount=%s method=%s kind=%s",
        tenant_id, voucher.id, amount, payment_method, kind,
    )
    return voucher


def unpost_expense_voucher(voucher, *, user=None) -> dict:
    """التراجع عن ترحيل سند مصروف — مرآة `unpost_supplier_payment` لكن بلا شيكات."""
    from ..models import ExpenseVoucher

    if not voucher.is_posted:
        raise ValidationError("السند غير مرحّل.")
    with transaction.atomic():
        voucher = ExpenseVoucher.objects.select_for_update().get(pk=voucher.pk)
        if not voucher.is_posted:
            raise ValidationError("السند غير مرحّل.")
        result = unpost_document(
            tenant_id=voucher.tenant_id, reference_id=voucher.id,
            journal_reference_types=["EXPENSE_VOUCHER"], user=user,
            document_label=f"سند مصروف #{voucher.id}",
        )
        voucher.is_posted = False
        voucher.journal = None
        voucher.save(update_fields=["is_posted", "journal"])
        create_audit_log(
            tenant=voucher.tenant, user=user, action="UNPOST", model_name="ExpenseVoucher",
            object_id=voucher.id,
            change_details=(
                f"Unposted expense voucher {voucher.id}: {result['journals_deleted']} journal(s)"
            ),
        )
    logger.info("unpost_expense_voucher: tenant=%s voucher=%s", voucher.tenant_id, voucher.id)
    return result
