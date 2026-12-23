"""سندات الإيراد: إنشاؤها وترحيلها وإلغاء ترحيلها."""
import logging

from django.core.exceptions import ValidationError
from django.db import transaction
from ..models import (
    Account,
    TaxRate,
)
from decimal import Decimal
from django.utils import timezone

from .numbering import next_document_number
from .currency import require_payment_rate
from .named_accounts import (
    REVENUE_VOUCHER_PARENT_CODE,
    resolve_revenue_account,
)
from .journal import (
    create_audit_log,
    post_journal,
)
from .unposting import unpost_document
from .cash_accounts import resolve_cash_account
from .cash_boxes import _ensure_coa_account

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────
#  issue #80 — سند إيراد: مرآة سند المصروف بعكس الاتجاه
# ─────────────────────────────────────────────────────────

#: كودا الحسابين المعياريين اللذين يَدين بهما سند الإيراد خارج «صندوق/بنك».
REVENUE_VOUCHER_VAT_OUTPUT_CODE = "2104"
REVENUE_VOUCHER_TRADE_RECEIVABLES_CODE = "1103"


def resolve_output_vat_account(tenant_id: int):
    """حساب ضريبة المخرجات: `TaxRate.tax_account` باتجاه sales/both، وإلا الكود `2104`.

    issue #80 (مراجعة الالتزام): النسبة أولاً — كي يكتب السند حيث تكتب فاتورة البيع
    فعلاً في شركةٍ نسبتُها على حسابٍ غير «2104» — ثم الكود المعياري. يقرؤه سند الإيراد
    والإشعار المدين/الدائن على العميل. `None` حين لا يوجد أيٌّ منهما.
    """
    vat_account = (
        TaxRate.objects.filter(
            tenant_id=tenant_id, direction__in=["sales", "both"],
        )
        .exclude(tax_account__isnull=True)
        .values_list("tax_account_id", flat=True)
        .first()
    )
    return (
        Account.objects.filter(pk=vat_account).first() if vat_account else None
    ) or Account.objects.filter(
        tenant_id=tenant_id, code=REVENUE_VOUCHER_VAT_OUTPUT_CODE, account_type="Liability",
    ).first()


def _voucher_account_entry_is_linked(tenant_id: int) -> bool:
    """أيُلزِم إعدادُ الشركة كاتبَ السند بحسابٍ من الشجرة بدل النصّ الحرّ؟

    مصدرٌ واحد للقاعدة يقرأه سندا المصروف والإيراد معاً وترميزُ المستندات
    الدفعيّ — فلا تنحرف بوابةٌ عن أخرى. غياب صفّ الإعدادات = `free` (السلوك
    القائم منذ issue #56).
    """
    from tenants.models import TenantSettings

    mode = (
        TenantSettings.objects.filter(tenant_id=tenant_id)
        .values_list("voucher_account_entry_mode", flat=True)
        .first()
    )
    return mode == TenantSettings.VOUCHER_ACCOUNT_ENTRY_LINKED


def create_revenue_voucher(
    *, tenant, date, amount, currency, tax_amount=Decimal("0"), exchange_rate=None,
    payment_method, revenue_account=None, revenue_account_name=None, revenue_parent_code=None,
    cash_or_bank_account_id=None, payer_partner=None, payer_name="",
    description="", attachment_url="", kind=None, user=None,
):
    """ينشئ سند إيراد ويرحّله فوراً — مرآة حرفية لـ`create_expense_voucher` (issue #80).

    الترحيل حصراً عبر `post_journal`:
        مدين: الصندوق/البنك · 1107 شيكات برسم التحصيل · 1103/حساب الدافع
            دائن: حساب الإيراد
            دائن: ضريبة مخرجات (`TaxRate.tax_account` sales/both، وإلا 2104)     (إن وُجدت ضريبة)

    `payer_partner` اختياري تماماً — لا فاتورة بيع ولا عميلٌ ملزَم. بلا دافع
    ولا شريك، «على الحساب» يقع على 1103 العام ويَدين ذمّة العميل باسمه إن وُجد
    (مرآة فرع الدائنين في `create_expense_voucher`).

    **حساب ضريبة المخرجات (issue #80، مراجعة الالتزام)**: `TaxRate.tax_account`
    باتجاه `sales`/`both` أولاً — نفس الحساب الذي تكتب عليه فاتورة البيع فعلاً،
    فلا يختلف السند عنها في شركةٍ نسبتُها على حسابٍ غير `2104` — ثم سقوطٌ إلى
    الكود المعياري `2104`. `vat_period_totals` (`_resolve_vat_account_ids`)
    تقرأ نفس السلسلة بالضبط للمخرجات، فالكاتب والقارئ يتّفقان دائماً.

    `kind` (issue #80): `KIND_NORMAL` (افتراضي) أو `KIND_RETURN` — الأخير يقلب
    اتجاه كل أسطر القيد (مدين↔دائن) بعد بنائها بالمبلغ الموجب نفسه، مرآة عكس
    إشارات فروع `SalesInvoice.invoice_kind` الأربعة في `sales/services/invoice_posting.py`.
    """
    from ..models import RevenueVoucher

    tenant_id = tenant.pk
    amount = Decimal(str(amount or 0)).quantize(Decimal("0.01"))
    if amount <= 0:
        raise ValidationError("مبلغ الإيراد يجب أن يكون أكبر من صفر.")
    tax_amount = Decimal(str(tax_amount or 0)).quantize(Decimal("0.01"))
    if tax_amount < 0 or tax_amount > amount:
        raise ValidationError("ضريبة المخرجات غير صالحة.")
    # الشيكل 1؛ وغيره سعر السند المُدخَل إلزاماً — لا `or 1` صامت.
    exchange_rate = require_payment_rate(currency, exchange_rate)
    when = date or timezone.localdate()
    kind = kind or RevenueVoucher.KIND_NORMAL
    if kind not in (RevenueVoucher.KIND_NORMAL, RevenueVoucher.KIND_RETURN):
        raise ValidationError("نوع السند غير صالح.")

    if revenue_account is None:
        if _voucher_account_entry_is_linked(tenant_id):
            raise ValidationError(
                "إعدادات الشركة تُلزم بربط سند الإيراد بحسابٍ من شجرة الحسابات "
                "— اختر الحساب بدل كتابة اسمه."
            )
        if not revenue_account_name:
            raise ValidationError("حدّد حساب الإيراد أو اكتب اسمه لإنشائه.")
        revenue_account, _created = resolve_revenue_account(
            tenant_id, revenue_account_name,
            revenue_parent_code or REVENUE_VOUCHER_PARENT_CODE,
        )
        if revenue_account is None:
            raise ValidationError(
                "تعذّر تحديد حساب الإيراد — تأكد من وجود «42 إيرادات أخرى» "
                "في شجرة الحسابات."
            )
    elif revenue_account.tenant_id != tenant_id:
        raise ValidationError("حساب الإيراد لا يتبع هذه الشركة.")

    debit_partner_id = None
    if payment_method == RevenueVoucher.PAYMENT_CHEQUE:
        from sales.services.calc import resolve_cheques_under_collection_account
        debit_account = resolve_cheques_under_collection_account(tenant_id)
    elif payment_method == RevenueVoucher.PAYMENT_ON_ACCOUNT:
        if payer_partner is not None:
            if payer_partner.tenant_id != tenant_id:
                raise ValidationError("الدافع لا يتبع هذه الشركة.")
            from sales.services.customer_payments import _resolve_ar_account_for_partner
            debit_account = _resolve_ar_account_for_partner(payer_partner)
            debit_partner_id = payer_partner.id
        else:
            debit_account = _ensure_coa_account(tenant, REVENUE_VOUCHER_TRADE_RECEIVABLES_CODE)
            if debit_account is None:
                raise ValidationError(
                    "تعذّر تحديد حساب المدينين (1103) للإيراد على الحساب."
                )
    else:
        debit_account = resolve_cash_account(
            tenant_id, explicit_account_id=cash_or_bank_account_id, user=user, required=True)

    net_revenue = (amount - tax_amount).quantize(Decimal("0.01"))
    label = description or "سند إيراد"
    payer_label = payer_name or (payer_partner.name if payer_partner else "")

    credit_lines = [{
        "account": revenue_account.id, "partner": None,
        "debit": Decimal("0"), "credit": net_revenue,
        "description": label,
    }]
    if tax_amount > 0:
        vat_account = resolve_output_vat_account(tenant_id)
        if not vat_account:
            raise ValidationError(
                "ضريبة المخرجات > 0 تتطلب نسبة ضريبة مخرجات (TaxRate) أو حساب "
                "«2104 ضريبة القيمة المضافة - مخرجات» من نوع Liability."
            )
        credit_lines.append({
            "account": vat_account.id, "partner": None,
            "debit": Decimal("0"), "credit": tax_amount,
            "description": "ضريبة مخرجات — سند إيراد",
        })

    journal_lines = [
        {
            "account": debit_account.id, "partner": debit_partner_id,
            "debit": amount, "credit": Decimal("0"),
            "description": f"سند إيراد — {payer_label or 'بلا دافع'}",
        },
        *credit_lines,
    ]
    # issue #80: المرتجع يقلب مدين↔دائن بعد بناء الأسطر بالمبلغ الموجب نفسه —
    # مرآة عكس إشارات القيد للمراجيع في `sales/services/invoice_posting.py`.
    if kind == RevenueVoucher.KIND_RETURN:
        for jl in journal_lines:
            jl["debit"], jl["credit"] = jl["credit"], jl["debit"]

    kind_label = "مرتجع " if kind == RevenueVoucher.KIND_RETURN else ""

    with transaction.atomic():
        voucher = RevenueVoucher.objects.create(
            tenant=tenant, date=when, revenue_account=revenue_account,
            amount=amount, tax_amount=tax_amount, currency=currency,
            exchange_rate=exchange_rate, payment_method=payment_method, kind=kind,
            cash_or_bank_account_id=(
                cash_or_bank_account_id if payment_method == RevenueVoucher.PAYMENT_CASH else None
            ),
            payer_partner=payer_partner, payer_name=payer_name or "",
            description=description or "", attachment_url=attachment_url or "",
            created_by=user if getattr(user, "is_authenticated", False) else None,
        )
        voucher.number = next_document_number(tenant_id, "revenue_voucher")

        jh = post_journal(
            tenant_id=tenant_id, transaction_date=when,
            reference_type="REVENUE_VOUCHER", reference_id=voucher.id,
            description=(
                f"{kind_label}{label} — {payer_label}" if payer_label
                else f"{kind_label}{label}"
            ),
            lines_data=journal_lines,
            currency=currency, exchange_rate=exchange_rate, user=user,
        )
        voucher.journal = jh
        voucher.is_posted = True
        voucher.save(update_fields=["number", "journal", "is_posted"])

    create_audit_log(
        tenant=tenant, user=user, action="POST", model_name="RevenueVoucher",
        object_id=voucher.id, change_details=f"Posted revenue voucher journal={jh.id}",
    )
    logger.info(
        "create_revenue_voucher: tenant=%s voucher=%s amount=%s method=%s kind=%s",
        tenant_id, voucher.id, amount, payment_method, kind,
    )
    return voucher


def unpost_revenue_voucher(voucher, *, user=None) -> dict:
    """التراجع عن ترحيل سند إيراد — مرآة `unpost_expense_voucher`."""
    from ..models import RevenueVoucher

    if not voucher.is_posted:
        raise ValidationError("السند غير مرحّل.")
    with transaction.atomic():
        voucher = RevenueVoucher.objects.select_for_update().get(pk=voucher.pk)
        if not voucher.is_posted:
            raise ValidationError("السند غير مرحّل.")
        result = unpost_document(
            tenant_id=voucher.tenant_id, reference_id=voucher.id,
            journal_reference_types=["REVENUE_VOUCHER"], user=user,
            document_label=f"سند إيراد #{voucher.id}",
        )
        voucher.is_posted = False
        voucher.journal = None
        voucher.save(update_fields=["is_posted", "journal"])
        create_audit_log(
            tenant=voucher.tenant, user=user, action="UNPOST", model_name="RevenueVoucher",
            object_id=voucher.id,
            change_details=(
                f"Unposted revenue voucher {voucher.id}: {result['journals_deleted']} journal(s)"
            ),
        )
    logger.info("unpost_revenue_voucher: tenant=%s voucher=%s", voucher.tenant_id, voucher.id)
    return result
