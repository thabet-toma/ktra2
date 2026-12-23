"""الحسابات المسمّاة: حلّ حسابات المصروف والإيراد والاستيراد وإنشاؤها."""
import logging

from django.db import IntegrityError, transaction
from ..models import Account

logger = logging.getLogger(__name__)


IMPORT_EXPENSE_PARENT_CODE = "53"
#: issue #56 — أب حسابات المصروف العام لكل شركة («52 المصاريف التشغيلية»).
EXPENSE_VOUCHER_PARENT_CODE = "52"
#: issue #80 — أب حسابات الإيراد العام لكل شركة («42 إيرادات أخرى») — مرآة
#: `EXPENSE_VOUCHER_PARENT_CODE`، موجودٌ في كل بذرة شجرة معيارية (بذر الشركة
#: الافتراضي وقالب المكتب المحاسبي معاً).
REVENUE_VOUCHER_PARENT_CODE = "42"


def _normalize_account_name(value: str) -> str:
    """اسم مُطبَّع للمقارنة: بلا فراغات زائدة وبلا الجزء الإنجليزي بين قوسين."""
    text = " ".join(str(value or "").split()).strip()
    if "(" in text:
        text = text.split("(", 1)[0].strip() or text
    return text.casefold()


def _resolve_named_account_under_parent(
    tenant_id: int, name: str, parent_code: str, account_type: str,
):
    """يُرجع (حساب، أُنشئ؟) لحسابٍ بالاسم المكتوب تحت أبٍ معطى — النواة المشتركة
    بين `resolve_expense_account` (issue #56) و`resolve_revenue_account` (issue #80)،
    يفصل بينهما `account_type` وحده.

    إن وُجد حساب بنفس الاسم (تطبيع: فراغات + تجاهل الجزء الإنجليزي) تحت `parent_code`
    يُعاد كما هو، وإلا يُنشأ حساب جديد ابناً مباشراً له. يُرجع (None, False) إن لم
    يكن الاسم صالحاً أو غاب الأب من الشجرة.
    """
    clean = " ".join(str(name or "").split()).strip()
    if not clean:
        return None, False
    parent = Account.objects.filter(tenant_id=tenant_id, code=parent_code).first()
    if parent is None:
        logger.warning("named account parent %s missing tenant=%s", parent_code, tenant_id)
        return None, False

    subtree = list(
        Account.objects.filter(
            tenant_id=tenant_id, code__startswith=parent_code,
        ).exclude(code=parent_code)
    )
    target = _normalize_account_name(clean)
    for account in subtree:
        if _normalize_account_name(account.name) == target:
            return account, False

    used = set()
    for account in subtree:
        code = str(account.code or "")
        suffix = code[len(parent_code):]
        if code.startswith(parent_code) and suffix.isdigit():
            used.add(int(suffix))
    # P1-15 (SCALABILITY_AUDIT): كانت حلقةٌ تصل إلى 9000 دورة، كل دورة استعلام
    # `exists()` مستقل — على قاعدة بعيدة هذا آلاف الرحلات لتخصيص رقم واحد. وهي
    # زائدة أصلاً: `subtree` أعلاه يجلب **كل** حسابات هذا الأب، فمجموعة `used`
    # تعرف المشغول كاملاً بلا استعلام إضافي.
    # ويبقى السباق: طلبان متزامنان يحسبان الرقم نفسه. الحارس الصحيح هو قيد
    # الفريدة (tenant, code) في القاعدة لا الفحص المسبق — فنُعيد المحاولة على
    # IntegrityError بدل أن نراهن على أن أحداً لم يسبقنا بين الفحص والكتابة.
    serial = max(used) + 1 if used else 1
    for _ in range(50):
        candidate = f"{parent_code}{serial:02d}"
        try:
            with transaction.atomic():
                account = Account.objects.create(
                    tenant_id=tenant_id,
                    code=candidate,
                    name=clean,
                    parent=parent,
                    account_type=account_type,
                    is_active=True,
                )
            break
        except IntegrityError:
            # سبقنا طلبٌ آخر لهذا الرقم — جرّب التالي.
            serial += 1
    else:  # pragma: no cover - مساحة الترقيم لا تنفد عملياً
        raise ValueError("تعذّر تخصيص رقم حساب جديد تحت الأب المحدد.")
    logger.info(
        "named account created tenant=%s code=%s name=%s parent=%s type=%s",
        tenant_id, account.code, account.name, parent_code, account_type,
    )
    return account, True


def resolve_expense_account(tenant_id: int, name: str, parent_code: str = EXPENSE_VOUCHER_PARENT_CODE):
    """يُرجع (حساب، أُنشئ؟) لمصروفٍ بالاسم المكتوب تحت أبٍ معطى — تعميم issue #56
    لـ`resolve_import_expense_account` (الذي كان خاصّاً بشجرة الاستيراد «53» وحدها)."""
    return _resolve_named_account_under_parent(tenant_id, name, parent_code, "Expense")


def resolve_revenue_account(tenant_id: int, name: str, parent_code: str = REVENUE_VOUCHER_PARENT_CODE):
    """يُرجع (حساب، أُنشئ؟) لإيرادٍ بالاسم المكتوب تحت أبٍ معطى — مرآة
    `resolve_expense_account` (issue #80)."""
    return _resolve_named_account_under_parent(tenant_id, name, parent_code, "Revenue")


def resolve_import_expense_account(tenant_id: int, name: str):
    """يُرجع (حساب، أُنشئ؟) لمصروف استيراد بالاسم المكتوب تحت شجرة «53».

    غلافٌ رفيع فوق `resolve_expense_account` — يبقى بنفس التوقيع لمستدعيه
    القائمين (`accounting/views.py`، `logistics/serializers/invoices.py`).
    """
    return resolve_expense_account(tenant_id, name, IMPORT_EXPENSE_PARENT_CODE)


IMPORT_FEE_ACCRUALS_PARENT_NAME = "مستحقات رسوم الاستيراد"


def _import_fee_accruals_parent(tenant_id: int):
    """أب «مستحقات رسوم الاستيراد» (Liability) — بالاسم، ويُنشأ تحت «21» بأوّل رمزٍ
    رباعيٍّ شاغر إن غاب. None إن غاب «21» نفسه."""
    target = _normalize_account_name(IMPORT_FEE_ACCRUALS_PARENT_NAME)
    for account in Account.objects.filter(tenant_id=tenant_id, account_type="Liability"):
        if _normalize_account_name(account.name) == target:
            return account
    root = Account.objects.filter(tenant_id=tenant_id, code="21").first()
    if root is None:
        logger.warning("import fee accruals parent: «21» missing tenant=%s", tenant_id)
        return None
    used = {
        code for code in Account.objects.filter(
            tenant_id=tenant_id, code__startswith="21").values_list("code", flat=True)
        if len(str(code)) == 4
    }
    for serial in range(12, 100):
        code = f"21{serial:02d}"
        if code in used:
            continue
        try:
            with transaction.atomic():
                parent = Account.objects.create(
                    tenant_id=tenant_id, code=code, name=IMPORT_FEE_ACCRUALS_PARENT_NAME,
                    parent=root, account_type="Liability", is_active=True,
                )
        except IntegrityError:
            continue
        logger.info("import fee accruals parent created tenant=%s code=%s", tenant_id, code)
        return parent
    return None


def resolve_import_fee_accrual_account(tenant_id: int, name: str):
    """(حساب، أُنشئ؟) ذمّةُ رسمِ الفاتورة الدولية باسمه تحت «مستحقات رسوم الاستيراد».

    دائن الرسم حسابُه هو (قرار المالك): التزامٌ يُسدَّد بسند صرف عليه. البحث تحت الأب
    وحده — فحسابُ مصروفٍ بالاسم نفسه (مدين الرسم تحت «53») لا يُلتقط دائناً.
    """
    parent = _import_fee_accruals_parent(tenant_id)
    if parent is None:
        return None, False
    return _resolve_named_account_under_parent(tenant_id, name, parent.code, "Liability")


IMPORT_TAX_PAYABLE_NAME = "ضريبة الاستيراد المستحقة"


def resolve_import_tax_payable_account(tenant_id: int, *, create: bool = True):
    """(حساب، أُنشئ؟) دائن ضريبة الفاتورة الدولية (قرار المالك): التزامٌ للضريبة لا للمورد
    الأجنبي، يُسدَّد بسند صرف عليه. بالاسم أينما كان في الشجرة (Liability)، وإلا يُنشأ تحت
    «مستحقات رسوم الاستيراد». `create=False` للقراءة: (None, False) إن غاب."""
    target = _normalize_account_name(IMPORT_TAX_PAYABLE_NAME)
    for account in Account.objects.filter(tenant_id=tenant_id, account_type="Liability"):
        if _normalize_account_name(account.name) == target:
            return account, False
    if not create:
        return None, False
    return resolve_import_fee_accrual_account(tenant_id, IMPORT_TAX_PAYABLE_NAME)
