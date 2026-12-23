"""البنوك: الحسابات البنكية وكشف الحساب وتمييز حسابات النقد والبنوك."""
import logging

from django.core.exceptions import ValidationError
from django.db import transaction
from ..models import (
    Account,
    JournalLine,
    CashBoxLedgerAccount,
)
from decimal import Decimal

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────
#  T-BANKS: البنوك وحساباتها والمطابقة البنكية
# ─────────────────────────────────────────────────────────

BANK_PARENT_ACCOUNT_CODE = "1102"


def is_cash_or_bank_account(account) -> bool:
    """حساب صندوقٍ أو بنك: مربوطٌ بصندوق أو حساب بنكي، أو تحت «النقدية»/«البنوك»/
    «صناديق النقدية» في الشجرة. الدائن عليه دفعٌ لا التزام — فلا يكون طرفاً دائناً لرسم."""
    from django.conf import settings
    from ..models import BankAccount

    if account is None:
        return False
    if (CashBoxLedgerAccount.objects.filter(account_id=account.pk).exists()
            or BankAccount.objects.filter(account_id=account.pk).exists()):
        return True
    roots = {"1101", BANK_PARENT_ACCOUNT_CODE,
             str(getattr(settings, "CASH_BOX_PARENT_ACCOUNT_CODE", None) or "1110").strip()}
    node, seen = account, set()
    while node is not None and node.pk not in seen:
        if str(node.code or "") in roots:
            return True
        seen.add(node.pk)
        node = node.parent
    return False


def get_bank_parent_account(tenant):
    """حساب الأب «البنوك» في الشجرة — يُنشأ تحت الأصول المتداولة إن غاب.

    بلا أب لا مكان لحسابات البنوك، وإنشاؤه مرة واحدة أفضل من رفض العملية
    على شركة قديمة بُذرت قبل هذا الحساب.
    """
    acc = Account.objects.filter(tenant=tenant, code=BANK_PARENT_ACCOUNT_CODE).first()
    if acc:
        return acc
    current_assets = Account.objects.filter(tenant=tenant, code="11").first()
    if current_assets is None:
        return (
            Account.objects.filter(tenant=tenant, account_type="Asset",
                                   code__startswith="11").order_by("code").first()
            or Account.objects.filter(tenant=tenant, account_type="Asset").order_by("code").first()
        )
    acc = Account.objects.create(
        tenant=tenant, code=BANK_PARENT_ACCOUNT_CODE, name="البنوك (Banks)",
        parent=current_assets, account_type="Asset", is_active=True,
    )
    logger.info("get_bank_parent_account: created 1102 for tenant=%s", getattr(tenant, "TenantID", tenant))
    return acc


def create_bank_account(*, tenant, bank, name, currency, branch=None, account_number=None,
                        iban=None, is_default=False, notes=None, user=None):
    """ينشئ حساباً بنكياً وحسابه في الشجرة تحت «1102 البنوك» في معاملة واحدة."""
    from ..account_classification import SUB_TYPE_BANK
    from ..cashbox import allocate_child_account_code
    from ..models import BankAccount

    parent = get_bank_parent_account(tenant)
    if parent is None:
        raise ValidationError(
            "لا يوجد حساب أب للبنوك في شجرة الحسابات — أنشئ «11 الأصول المتداولة» أولاً."
        )
    label = (name or "").strip()
    if not label:
        raise ValidationError("اسم الحساب البنكي مطلوب.")
    with transaction.atomic():
        code = allocate_child_account_code(
            parent, tenant,
            marker="K",
            seed=BankAccount.objects.filter(tenant=tenant).count() + 1,
            fallback_prefix=BANK_PARENT_ACCOUNT_CODE,
        )
        gl = Account.objects.create(
            tenant=tenant, code=code, name=f"{bank.name} — {label}"[:100],
            parent=parent, account_type=parent.account_type or "Asset", is_active=True,
            # THA-111: التصنيف يواكب البيانات الجديدة بلا backfill ثانٍ — هذا
            # الحساب بنكيٌّ بحكم إنشائه، لا بحكم رمزه أو اسمه.
            sub_type=SUB_TYPE_BANK,
        )
        if is_default:
            BankAccount.objects.filter(tenant=tenant, is_default=True).update(is_default=False)
        ba = BankAccount.objects.create(
            tenant=tenant, bank=bank, branch=branch, name=label[:150],
            account_number=(account_number or None), iban=(iban or None),
            currency=currency, account=gl, is_default=bool(is_default),
            notes=(notes or None),
        )
    logger.info(
        "create_bank_account: tenant=%s bank=%s account=%s gl=%s(%s)",
        getattr(tenant, "TenantID", tenant), bank.pk, ba.pk, gl.pk, code,
    )
    return ba


def bank_account_statement(bank_account, *, start_date=None, end_date=None, posted_only=True):
    """حركة الحساب البنكي من دفتر الأستاذ + حالة المطابقة لكل سطر.

    يعيد: opening (رصيد ما قبل start_date)، rows، وbook_balance (رصيد الدفاتر
    حتى end_date)، وcleared_balance (المؤشَّر منه فقط).
    """
    from django.db.models import Sum

    qs = (
        JournalLine.objects
        .filter(tenant_id=bank_account.tenant_id, account_id=bank_account.account_id)
        .select_related("journal", "partner")
    )
    if posted_only:
        qs = qs.filter(journal__is_posted=True)

    opening = Decimal("0.00")
    if start_date:
        agg = qs.filter(journal__transaction_date__lt=start_date).aggregate(
            d=Sum("debit"), c=Sum("credit"),
        )
        opening = (agg["d"] or Decimal("0")) - (agg["c"] or Decimal("0"))
        qs = qs.filter(journal__transaction_date__gte=start_date)
    if end_date:
        qs = qs.filter(journal__transaction_date__lte=end_date)

    rows = []
    balance = opening
    cleared = opening
    for line in qs.order_by("journal__transaction_date", "journal_id", "id"):
        movement = (line.debit or Decimal("0")) - (line.credit or Decimal("0"))
        balance += movement
        rec_line = getattr(line, "bank_reconciliation_line", None)
        if rec_line is not None:
            cleared += movement
        rows.append({
            "journal_line_id": line.id,
            "journal_id": line.journal_id,
            "date": line.journal.transaction_date,
            "description": line.description or line.journal.description or "",
            "partner": line.partner.name if line.partner_id else None,
            "debit": line.debit,
            "credit": line.credit,
            "balance": balance,
            "is_cleared": rec_line is not None,
            "reconciliation_id": rec_line.reconciliation_id if rec_line is not None else None,
        })
    return {
        "opening_balance": opening,
        "book_balance": balance,
        "cleared_balance": cleared,
        "rows": rows,
    }
