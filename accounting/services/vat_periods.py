"""فترات ضريبة القيمة المضافة: الحسابات والأرصدة وحارس الإقرار النهائي."""
from django.core.exceptions import ValidationError
from django.db.models import Q, Sum
from ..models import (
    Account,
    JournalLine,
    TaxRate,
)
from decimal import Decimal


def _resolve_vat_account_ids(tenant_id: int) -> tuple[set[int], set[int]]:
    """مجموعتا حسابات ضريبة المدخلات/المخرجات — **اتحاد** كل ما قد يكتب فيه أيّ
    مسار ترحيل قائم، لا اشتقاقٌ واحد فقط (issue #79، مراجعة الالتزام).

    المخرجات: حسابات `TaxRate` باتجاه `sales`/`both` **∪ سلسلة السقوط الحرفية**
    (الكود `2104`، ثم `Liability` باسمٍ يحوي «ضريبة» أو «VAT») — **issue #80،
    مراجعة الالتزام**: `create_revenue_voucher` يكتب على `2104` بالكود مباشرةً
    (مرآة `_resolve_vat_input_account` للمدخلات)، فشركةٌ بلا `TaxRate` إطلاقاً
    (حال «دفتر العميل» في #81: محاسبٌ يرمّز سندات إيرادٍ ومصروفٍ ولا يفتح
    فاتورة بيعٍ واحدة) كانت تُصفِّر مخرجاتها المُرحَّلة فعلاً في الكشف —
    الاشتقاق وحده أعمى عن شركةٍ لا تفتح فواتير بيعٍ أصلاً. كل مسار يُرحِّل
    ضريبة مخرجات من فاتورة (`sales/services/calc.py` — `_build_tax_buckets`)
    يمرّ بحساب نسبة `TaxRate.tax_account` صراحةً فيبقى داخل الاتحاد أصلاً؛
    السقوط يضيف السند وحده.

    المدخلات: `SalesSettings.vat_input_account` ∪ `TaxRate` باتجاه
    `purchase`/`both` **∪ سلسلة السقوط الحرفية** (الكود `1105`، ثم `Asset`
    باسمٍ يحوي «ضريبة») **لأن مسارات الترحيل الفعلية لا تقرأ الاشتقاق
    أعلاه أصلاً**: `logistics/services/warehouses.py` (`_resolve_vat_input_account`)
    و`accounting/views.py` (مسار استلام فاتورة شراء قديم) يجدان الحساب بالكود
    ثم بالاسم مباشرةً بلا مرورٍ بـ`SalesSettings` أو `TaxRate`؛
    `logistics/views/invoices.py` يقرأ `SalesSettings` أولاً لكنه **يسقط** إلى
    نفس الكود إن غاب. فالاشتقاق وحده كان يُصفِّر ضريبة مدخلاتٍ مُرحَّلة فعلاً
    لشركةٍ لم تُعيَّن فيها `SalesSettings.vat_input_account` — وهو الحال
    الافتراضي (لا شيء يملؤه عند إنشاء الشركة) — فيُبالَغ في «الصافي المستحق».
    الاتحاد يبقى صحيحاً حتى لو أُصلحت مسارات الترحيل لاحقاً لتقرأ الاشتقاق؛
    ومن يُوحِّدها فعلاً يحذف هذا السقوط.
    """
    from sales.models import SalesSettings

    input_ids: set[int] = set()
    output_ids: set[int] = set()

    vat_input_id = (
        SalesSettings.objects.filter(tenant_id=tenant_id)
        .exclude(vat_input_account__isnull=True)
        .values_list("vat_input_account_id", flat=True)
        .first()
    )
    if vat_input_id:
        input_ids.add(vat_input_id)

    for direction, account_id in TaxRate.objects.filter(tenant_id=tenant_id).values_list(
        "direction", "tax_account_id"
    ):
        if direction in ("purchase", "both"):
            input_ids.add(account_id)
        if direction in ("sales", "both"):
            output_ids.add(account_id)

    # السقوط نسخةٌ حرفية عمّا كانت `VatReportView` تفعله قبل التوحيد: الكود
    # `1105` إن وُجد، وإلا **كل** حساب أصلٍ اسمه يحوي «ضريبة» أو «VAT» — لا
    # أوّلَ واحدٍ منها. شركةٌ بحسابَي ضريبة مدخلاتٍ بلا كود `1105` كانت تُجمَع
    # حساباها معاً، وتضييقُها إلى واحدٍ يُسقط ضريبةً مُرحَّلة بصمت.
    by_code = list(Account.objects.filter(tenant_id=tenant_id, code="1105"))
    if not by_code:
        by_code = list(
            Account.objects.filter(tenant_id=tenant_id, account_type="Asset").filter(
                Q(name__icontains="ضريبة") | Q(name__icontains="VAT")
            )
        )
    input_ids.update(a.id for a in by_code)

    # مرآة سقوط المدخلات — issue #80: الكود `2104` إن وُجد، وإلا **كل** حساب
    # `Liability` اسمه يحوي «ضريبة» أو «VAT» — لا أوّلَ واحدٍ منها، فشركةٌ
    # بحسابَي ضريبة مخرجاتٍ بلا كود `2104` لا يُسقَط أحدهما بصمت.
    output_by_code = list(Account.objects.filter(tenant_id=tenant_id, code="2104"))
    if not output_by_code:
        output_by_code = list(
            Account.objects.filter(tenant_id=tenant_id, account_type="Liability").filter(
                Q(name__icontains="ضريبة") | Q(name__icontains="VAT")
            )
        )
    output_ids.update(a.id for a in output_by_code)

    return input_ids, output_ids


def vat_period_totals(tenant_id: int, period_from, period_to, *, posted_only: bool = True) -> dict:
    """مصدر الحقيقة الوحيد لأرقام ض.ق.م لفترة — من الدفتر لا من الفواتير (issue #79).

    كل قيدٍ يمرّ عبر `post_journal`، فالدفتر وحده يرى كل مصدر ضريبة: سند
    المصروف، إيصال الاستلام، فاتورة الشراء، فاتورة البيع، واستحقاقات
    اللوجستيات. `sales.services.build_vat_statement` (يحفظ)، `VatReportView`
    (يعرض المعاينة)، و`accountant_portal.services.client_financial_summary`
    (ملخص الزبون) يستدعونها وحدها — فيتّفقون دائماً على الرقم بدل ثلاث حسبات
    منفصلة كانت تختلف.

    Returns: dict بمفاتيح `input`/`output` (كلٌّ منهما `accounts`/`total_debit`/
    `total_credit`/`balance`، والمخرجات معها `balance_payable`)، و`net_payable`،
    و`input_lines`/`output_lines` (تفصيل الحركات).
    """
    input_ids, output_ids = _resolve_vat_account_ids(tenant_id)

    line_filters = {
        "tenant_id": tenant_id,
        "journal__transaction_date__gte": period_from,
        "journal__transaction_date__lte": period_to,
    }
    if posted_only:
        line_filters["journal__is_posted"] = True

    def _summarize(account_ids):
        if not account_ids:
            return {
                "accounts": [],
                "total_debit": Decimal("0.00"),
                "total_credit": Decimal("0.00"),
                "balance": Decimal("0.00"),
            }
        accounts = list(Account.objects.filter(id__in=account_ids).order_by("code"))
        agg = JournalLine.objects.filter(account_id__in=account_ids, **line_filters).aggregate(
            dr=Sum("base_debit"), cr=Sum("base_credit"),
        )
        dr = Decimal(agg["dr"] or 0).quantize(Decimal("0.01"))
        cr = Decimal(agg["cr"] or 0).quantize(Decimal("0.01"))
        return {
            "accounts": [
                {"id": a.id, "code": a.code, "name": a.name, "type": a.account_type}
                for a in accounts
            ],
            "total_debit": dr,
            "total_credit": cr,
            "balance": dr - cr,
        }

    def _lines(account_ids):
        if not account_ids:
            return []
        rows = (
            JournalLine.objects.filter(account_id__in=account_ids, **line_filters)
            .select_related("journal", "partner", "account")
            .order_by("journal__transaction_date", "journal_id", "id")
        )
        out = []
        for r in rows:
            out.append({
                "date": r.journal.transaction_date.isoformat() if r.journal and r.journal.transaction_date else None,
                "journal_id": r.journal_id,
                "reference_type": getattr(r.journal, "reference_type", None),
                "reference_id": getattr(r.journal, "reference_id", None),
                "account_code": r.account.code if r.account else None,
                "description": r.description or (getattr(r.journal, "description", "") or ""),
                "debit": Decimal(r.base_debit or 0),
                "credit": Decimal(r.base_credit or 0),
                "partner": r.partner.name if r.partner else None,
            })
        return out

    input_summary = _summarize(input_ids)
    output_summary = _summarize(output_ids)

    # Input VAT: طبيعتها مدينة — الرصيد = Debit - Credit (موجب).
    # Output VAT: طبيعتها دائنة — المستحق للدولة = Credit - Debit.
    input_balance = input_summary["balance"]
    output_balance_payable = (-output_summary["balance"]).quantize(Decimal("0.01"))
    net_payable = (output_balance_payable - input_balance).quantize(Decimal("0.01"))

    return {
        "period_from": period_from,
        "period_to": period_to,
        "input": input_summary,
        "output": {**output_summary, "balance_payable": output_balance_payable},
        "net_payable": net_payable,
        "input_lines": _lines(input_ids),
        "output_lines": _lines(output_ids),
    }


def account_period_net(
    *,
    tenant_id: int,
    account_id: int | None,
    date_from=None,
    date_to=None,
    branch=None,
) -> Decimal:
    """صافي حركة حسابٍ من الدفتر لفترة: مجموع (المدين − الدائن) بالعملة الأساسية.

    يقرأ أسطر `JournalLine` للقيود المرحَّلة وحدها (`journal__is_posted=True`)
    المحصورة بالشركة والحساب وبحدَّي التاريخ الاختياريَّين؛ ويُقيَّد بـ
    `journal__branch=branch` متى مُرِّر فرعٌ غير رئيسي فقط. يُعيد `Decimal("0.00")`
    عند غياب الحساب (`None`) أو غياب الأسطر المطابقة.
    """
    if not account_id:
        return Decimal("0.00")
    line_filters: dict = {
        "tenant_id": tenant_id,
        "account_id": account_id,
        "journal__is_posted": True,
    }
    if date_from:
        line_filters["journal__transaction_date__gte"] = date_from
    if date_to:
        line_filters["journal__transaction_date__lte"] = date_to
    if branch is not None and not getattr(branch, "is_main", False):
        line_filters["journal__branch"] = branch

    agg = JournalLine.objects.filter(**line_filters).aggregate(
        dr=Sum("base_debit"), cr=Sum("base_credit"),
    )
    dr = Decimal(agg["dr"] or 0).quantize(Decimal("0.01"))
    cr = Decimal(agg["cr"] or 0).quantize(Decimal("0.01"))
    return (dr - cr).quantize(Decimal("0.01"))


def assert_no_final_vat_statement(tenant_id, transaction_date, document_label="", *, posting=False):
    """يمنع ترحيل مستندٍ أو فكّ ترحيله بتاريخٍ داخل فترة كشف ض.ق.م `final` (issue #79 · A2-1).

    الكشف النهائي إقرارٌ مُقدَّم لدائرة الضريبة — **لا أثر رجعي عليه**:
    تصحيحه بإقرارٍ معدَّل لا بتعديل صامت على مستند داخل فترته. الكشوف
    `draft` لا تُقيَّد بشيء هنا. قاعدةٌ واحدة لمسارين: `unpost_document`
    (عبر `assert_dates_open_for_unpost`) و`posting=True` من نقاط الترحيل
    (`post_journal` · `post_journal_entry` · `accounting.api.reverse_journal`) —
    يختلف فعلُ الرسالة وحده. المخرج: `sales.services.reopen_vat_statement`.
    """
    from sales.models import VatStatement

    stmt = VatStatement.objects.filter(
        tenant_id=tenant_id,
        status=VatStatement.STATUS_FINAL,
        period_from__lte=transaction_date,
        period_to__gte=transaction_date,
    ).first()
    if stmt:
        verb = "ترحيل" if posting else "التراجع عن ترحيل"
        raise ValidationError(
            f"تعذّر {verb} {document_label or 'هذا المستند'}: تاريخه "
            f"({transaction_date}) داخل فترة كشف ضريبة نهائي «{stmt.statement_number}» "
            f"({stmt.period_from} → {stmt.period_to}). الكشوف النهائية لا تُعدَّل بأثر "
            f"رجعي — صحّح بإقرار معدَّل لا بتغيير هذا المستند."
        )
