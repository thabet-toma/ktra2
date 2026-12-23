"""المطابقة البنكية: الملخص والإقفال وقيود التسوية."""
import datetime
import logging

from django.core.exceptions import ValidationError
from django.db import transaction
from ..models import (
    Account,
    JournalLine,
)
from decimal import Decimal

from .journal import create_audit_log
from .bank_accounts import bank_account_statement
from .expense_vouchers import create_expense_voucher
from .revenue_vouchers import create_revenue_voucher

logger = logging.getLogger(__name__)


def bank_reconciliation_summary(reconciliation):
    """ملخص المطابقة: رصيد الدفاتر، المؤشَّر، رصيد الكشف، والفرق."""
    stmt = bank_account_statement(
        reconciliation.bank_account, end_date=reconciliation.statement_date,
    )
    statement_balance = Decimal(str(reconciliation.statement_balance or 0))
    cleared = stmt["cleared_balance"]
    return {
        "book_balance": stmt["book_balance"],
        "cleared_balance": cleared,
        "statement_balance": statement_balance,
        "difference": (statement_balance - cleared).quantize(Decimal("0.01")),
        "uncleared_count": sum(1 for r in stmt["rows"] if not r["is_cleared"]),
        "rows": stmt["rows"],
    }


def close_bank_reconciliation(reconciliation, *, user=None):
    """إقفال المطابقة — يُرفض ما لم يكن الفرق صفراً."""
    from django.utils import timezone
    from ..models import BankReconciliation

    if reconciliation.status == BankReconciliation.STATUS_CLOSED:
        return reconciliation
    summary = bank_reconciliation_summary(reconciliation)
    if abs(summary["difference"]) >= Decimal("0.01"):
        raise ValidationError(
            f"لا يمكن إقفال المطابقة والفرق {summary['difference']} — "
            "أشِّر باقي الحركات أو صحّح رصيد الكشف."
        )
    reconciliation.status = BankReconciliation.STATUS_CLOSED
    reconciliation.closed_at = timezone.now()
    reconciliation.save(update_fields=["status", "closed_at"])
    create_audit_log(
        tenant=reconciliation.tenant, user=user, action="POST",
        model_name="BankReconciliation", object_id=reconciliation.pk,
        change_details=(
            f"إقفال مطابقة الحساب {reconciliation.bank_account_id} "
            f"حتى {reconciliation.statement_date} برصيد {reconciliation.statement_balance}"
        ),
    )
    logger.info(
        "close_bank_reconciliation: id=%s bank_account=%s balance=%s",
        reconciliation.pk, reconciliation.bank_account_id, reconciliation.statement_balance,
    )
    return reconciliation


RECONCILIATION_ADJUSTMENT_EXPENSE = "expense"
RECONCILIATION_ADJUSTMENT_REVENUE = "revenue"


def record_reconciliation_adjustment(
    reconciliation, *, kind, amount, account_id, date=None, description="",
    exchange_rate=None, user=None,
):
    """A2-3 — «قيد تسوية» من داخل مطابقة مفتوحة: عمولة بنكية أو فائدة ظهرت في كشف
    البنك ولا قيد لها في الدفاتر.

    لا قيدٌ خامٌ جديد: يُنشئ **سند مصروف** (`create_expense_voucher`) أو **سند إيراد**
    (`create_revenue_voucher`) طرفُه النقدي حسابُ البنك المطابَق نفسه — فيمرّ بـ`post_journal`
    وحرّاسه، ويظهر في شاشة سنداته ويُتراجع عنه من هناك (حذف القيد يُسقط سطر المطابقة
    بالـCASCADE). ثم يُؤشَّر سطرُ البنك من قيده مطابَقاً في هذه المطابقة — كل ذلك ذرّياً.

    يُرفض: مطابقة مُقفلة · تاريخ بعد تاريخ الكشف (لن يدخل ملخّصها) · حساب مقابل من شركة
    أخرى أو من غير نوعه (`Expense` للمصروف، `Revenue` للإيراد).
    """
    from ..models import BankReconciliation, BankReconciliationLine, ExpenseVoucher, RevenueVoucher

    if kind not in (RECONCILIATION_ADJUSTMENT_EXPENSE, RECONCILIATION_ADJUSTMENT_REVENUE):
        raise ValidationError("نوع قيد التسوية غير صالح — مصروف بنكي أو إيراد بنكي.")
    expected_type = "Expense" if kind == RECONCILIATION_ADJUSTMENT_EXPENSE else "Revenue"

    with transaction.atomic():
        rec = (
            BankReconciliation.objects.select_for_update()
            .select_related("tenant", "bank_account", "bank_account__currency")
            .get(pk=reconciliation.pk)
        )
        if rec.status == BankReconciliation.STATUS_CLOSED:
            raise ValidationError("المطابقة مُقفلة — أعِد فتحها قبل تسجيل قيد تسوية.")
        when = date or rec.statement_date
        if isinstance(when, str):
            when = datetime.datetime.strptime(when, "%Y-%m-%d").date()
        if when > rec.statement_date:
            raise ValidationError(
                f"تاريخ قيد التسوية ({when}) بعد تاريخ الكشف ({rec.statement_date}) — "
                "لن يدخل هذه المطابقة."
            )
        counter = Account.objects.filter(
            pk=account_id, tenant_id=rec.tenant_id, is_active=True,
        ).first()
        if counter is None:
            raise ValidationError("الحساب المقابل غير موجود في هذه الشركة.")
        if counter.account_type != expected_type:
            label = "مصروف" if expected_type == "Expense" else "إيراد"
            raise ValidationError(f"الحساب المقابل يجب أن يكون حساب {label}.")

        bank = rec.bank_account
        # حسابُ بنكٍ بعملةٍ أجنبية لا يُرحَّل بسعرٍ مفترَض: السعرُ 1 الصامت يقيّد
        # عمولةَ 15 دولاراً 15 بالعملة الأساسية. الغيابُ مقبولٌ للعملة الأساسية وحدها.
        if exchange_rate is None:
            if bank.currency_id and not bank.currency.IsBaseCurrency:
                raise ValidationError(
                    f"حساب البنك بعملة {bank.currency.Code} — أدخل سعر الصرف إلى العملة الأساسية."
                )
            exchange_rate = Decimal("1")
        common = dict(
            tenant=rec.tenant, date=when, amount=amount, currency=bank.currency,
            exchange_rate=exchange_rate, cash_or_bank_account_id=bank.account_id,
            user=user,
        )
        if kind == RECONCILIATION_ADJUSTMENT_EXPENSE:
            voucher = create_expense_voucher(
                **common, payment_method=ExpenseVoucher.PAYMENT_CASH, expense_account=counter,
                description=description or "مصروف بنكي — تسوية مطابقة",
            )
        else:
            voucher = create_revenue_voucher(
                **common, payment_method=RevenueVoucher.PAYMENT_CASH, revenue_account=counter,
                description=description or "إيراد بنكي — تسوية مطابقة",
            )

        bank_lines = list(
            JournalLine.objects.filter(journal_id=voucher.journal_id, account_id=bank.account_id)
        )
        if not bank_lines:
            raise ValidationError("تعذّر إيجاد سطر حساب البنك في قيد التسوية.")
        for line in bank_lines:
            BankReconciliationLine.objects.create(reconciliation=rec, journal_line=line)

    create_audit_log(
        tenant=rec.tenant, user=user, action="UPDATE",
        model_name="BankReconciliation", object_id=rec.pk,
        change_details=(
            f"قيد تسوية ({kind}) بمبلغ {voucher.amount} — سند #{voucher.id} "
            f"قيد #{voucher.journal_id} مؤشَّر مطابَقاً"
        ),
    )
    return voucher
