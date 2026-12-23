"""دفتر اليومية: التحقق والترحيل المركزي وإعادة كتابة نصوص القيود وسجلّ التدقيق."""
import logging

from django.core.exceptions import ValidationError
from django.db import transaction
from ..models import (
    Account,
    JournalHeader,
    JournalLine,
    AccountingAuditLog,
    CostCenter,
    VoidedJournal,
)
from decimal import Decimal
from partners.models import Partner
from core.hooks import run_tax_period_guards

from .numbering import _get_tenant_obj
from .currency import payment_currency
from .fiscal_periods import validate_fiscal_period
from .vat_periods import assert_no_final_vat_statement


def validate_journal_entry(header, lines_data):
    """
    Validates a journal entry using snake_case field names.
    Professional Accounting Rules:
    1. Debits == Credits (Strict)
    2. Active Accounts only.
    3. Correct Tenant context.
    4. Fiscal Period is Open.
    5. Valid Partners and Cost Centers if provided.
    """
    total_debit = Decimal('0.00')
    total_credit = Decimal('0.00')
    
    header_tenant_id = header.tenant_id if header.tenant_id is not None else 0
    
    # 1. Fiscal Period Validation
    if header.transaction_date:
         validate_fiscal_period(header_tenant_id, header.transaction_date)

    for line in lines_data:
        # 'line' can be a dict (from request) or a JournalLine object (from DB updates)
        # We need to normalize access
        is_object = hasattr(line, 'account_id') or hasattr(line, 'account')
        
        if is_object:
            account_id = line.account_id
            partner_id = line.partner_id
            cost_center_id = line.cost_center_id
            debit = line.debit
            credit = line.credit
        else:
            account_id = line.get('account') 
            partner_id = line.get('partner')
            cost_center_id = line.get('cost_center')
            debit = line.get('debit', 0.00)
            credit = line.get('credit', 0.00)
        
        if not account_id:
            raise ValidationError("One or more lines are missing an account.")
            
        try:
            account = Account.objects.get(id=account_id)
        except Account.DoesNotExist:
            raise ValidationError(f"Account with ID {account_id} does not exist.")
        
        if not account.is_active:
            raise ValidationError(f"Account {account.name} is inactive.")
        
        # Validate Tenant Scope
        account_tenant_id = account.tenant_id if account.tenant_id is not None else 0
        if header_tenant_id != 0 and account_tenant_id != 0 and account_tenant_id != header_tenant_id:
            raise ValidationError(f"Account {account.name} belongs to a different tenant.")
        
        # Validate Partner if Present (scoped to the journal's tenant —
        # referencing another company's partner would leak across tenants)
        if partner_id:
            partner_qs = Partner.objects.filter(id=partner_id)
            if header_tenant_id != 0:
                partner_qs = partner_qs.filter(tenant_id=header_tenant_id)
            if not partner_qs.exists():
                raise ValidationError(f"Partner ID {partner_id} does not exist for this tenant.")

        # Validate Cost Center if Present (same tenant scoping)
        if cost_center_id:
            cc_qs = CostCenter.objects.filter(id=cost_center_id)
            if header_tenant_id != 0:
                cc_qs = cc_qs.filter(tenant_id=header_tenant_id)
            if not cc_qs.exists():
                raise ValidationError(f"Cost Center ID {cost_center_id} does not exist for this tenant.")

        total_debit += Decimal(str(debit))
        total_credit += Decimal(str(credit))
    
    # 2. Strict Double Entry check — exact zero after quantize
    total_debit_q = total_debit.quantize(Decimal('0.01'))
    total_credit_q = total_credit.quantize(Decimal('0.01'))
    if total_debit_q != total_credit_q:
        raise ValidationError(
            "القيد غير متوازن: مجموع المدين "
            f"{total_debit_q} ₪ لا يساوي مجموع الدائن {total_credit_q} ₪ "
            f"(الفرق {total_debit_q - total_credit_q} ₪). "
            "لم يُرحَّل شيء. جرّب «إعادة حساب التكلفة» ثم أعد الترحيل، "
            "وإن استمر الفرق فأبلغ الدعم بهذا الرقم."
        )
    
    if total_debit == 0:
        raise ValidationError("Journal entry cannot be empty (zero amount).")

def _truncate_for_field(value, field_name: str):
    """يقصّ النص على طول العمود. MySQL في وضع STRICT يرفض الأطول (خطأ 1406)."""
    if value is None:
        return value
    text = str(value)
    max_length = AccountingAuditLog._meta.get_field(field_name).max_length
    return text[:max_length] if max_length else text


def rewrite_journal_texts(tenant, *, journal_ids=None, reference=None, header=None, line=None,
                          user=None, source: str = "") -> int:
    """نصُّ قيودٍ مرحّلة وحده — حين تُعدَّل ملاحظة مستندٍ مرحَّل اشتُقّ منها وصفُ قيده
    (`core.posted_text`). يُرجع عدد الأوصاف التي تغيّرت.

    القيود: `journal_ids` أو `reference=(reference_type, reference_id)` — محصورةً بالشركة.
    `header(وصف) -> وصفٌ جديد | None` و`line(سطر) -> وصفٌ جديد | None`: None = لا يُمسّ.
    `update()` لا `save()`: حارس `JournalHeader.save` يمنع تعديل القيد المرحّل كلّه، وهذا
    عمود الوصف وحده — لا مبلغ ولا حساب ولا تاريخ ولا طرف. كلّ تغييرٍ في سجلّ التدقيق.
    """
    journals = JournalHeader.objects.filter(tenant=tenant)
    if journal_ids is not None:
        journals = journals.filter(pk__in=[j for j in journal_ids if j])
    elif reference is not None:
        journals = journals.filter(reference_type=reference[0], reference_id=reference[1])
    else:
        return 0
    changed = 0
    for journal in journals.prefetch_related("lines"):
        new = header(journal.description or "") if header else None
        if new is not None and new != (journal.description or ""):
            JournalHeader.objects.filter(pk=journal.pk).update(description=new[:500])
            create_audit_log(tenant, user, "UPDATE", "JournalHeader", journal.pk,
                             f"{source}: الوصف «{journal.description}» ← «{new[:500]}» — النصّ وحده")
            changed += 1
        for jl in (journal.lines.all() if line else ()):
            new = line(jl)
            if new is not None and new != (jl.description or ""):
                JournalLine.objects.filter(pk=jl.pk).update(description=new[:500])
                create_audit_log(tenant, user, "UPDATE", "JournalLine", jl.pk,
                                 f"{source}: وصف السطر «{jl.description}» ← «{new[:500]}» — النصّ وحده")
                changed += 1
    return changed


def create_audit_log(tenant, user, action, model_name, object_id, change_details):
    try:
        auth_user = user if user and user.is_authenticated else None

        # Handle Tenant vs None
        tenant_to_use = tenant
        if not tenant_to_use:
             # Try to find a system tenant or handle optionality
             # Ideally we shouldn't create logs without tenant, but existing logic allows it
             pass

        # We can't really save without a valid tenant FK if strict, so we assume tenant is provided or we fetch default
        if tenant_to_use:
            # savepoint مستقل: فشل سطر تدقيق يجب ألا يُسقط عملية المستدعي. بدونه
            # كان خطأ DB هنا (مثل action أطول من varchar(20)) يُبتلع في except
            # أدناه بينما Django قد وسم المعاملة needs_rollback ⇒ يُلغى القيد
            # المحاسبي وحفظ المستند بصمت بينما الواجهة ترى «تم بنجاح».
            with transaction.atomic():
                AccountingAuditLog.objects.create(
                    tenant=tenant_to_use,
                    user=auth_user,
                    action=_truncate_for_field(action, 'action'),
                    model_name=_truncate_for_field(model_name, 'model_name'),
                    object_id=object_id,
                    change_details=change_details
                )
    except Exception as e:
        import logging as _log
        _log.getLogger(__name__).warning("Failed to create accounting audit log: %s", e)

def post_journal_entry(journal_id, user=None):
    import logging as _log
    _logger = _log.getLogger(__name__)
    try:
        with transaction.atomic():
            header = JournalHeader.objects.select_for_update().get(id=journal_id)
            if header.is_posted:
                _logger.warning("Journal %s already posted.", journal_id)
                raise ValidationError("Journal entry is already posted.")

            header_tenant_id = header.tenant_id if header.tenant_id is not None else 0
            if header.transaction_date:
                validate_fiscal_period(header_tenant_id, header.transaction_date)
                assert_no_final_vat_statement(
                    header_tenant_id, header.transaction_date, f"القيد #{header.id}", posting=True,
                )

            # Re-verify balance on actual saved lines before posting
            lines = list(header.lines.all())
            if lines:
                validate_journal_entry(header, lines)

            header.is_posted = True
            header.save(force_update=True)
            _logger.info("Journal %s set to POSTED.", journal_id)

        create_audit_log(
            tenant=header.tenant,
            user=user,
            action='POST',
            model_name='JournalHeader',
            object_id=header.id,
            change_details="Journal entry posted."
        )
        return header
    except JournalHeader.DoesNotExist:
        raise ValidationError(f"Journal with ID {journal_id} does not exist.")


def foreign_partner_tag_rows(tenant_id: int, lines_data: list[dict]) -> list[tuple]:
    """أسطر تحمل طرفاً على حسابٍ ليس ذمّته — `[(row, account, partner), ...]`.

    `partner_posted_balance` يجمع كل أسطر الطرف بلا فلتر حساب، فسطر صندوق أو
    مصروف موسوم بالطرف يُلغي سطر ذمّته (تكرّر: مشتريات، استيراد، استحقاق النقل
    المحلي). مرآة QuickBooks وOdoo: الطرف يخصّ سطر الذمم.

    - حساب الطرف نفسه (`linked_account`) أو أي حساب ذمم مدينة/دائنة ⇒ سليم
      (ذمم الفاتورة المختارة وذمم المجموعة والافتراضية تمرّ).
    - صندوق/بنك/مخزون أو مصروف/إيراد ⇒ خطأ دائماً.
    - غير ذلك (ضريبة، GR/IR، فروق صرف) ⇒ خطأ إن كان للطرف حسابه؛ الطرف بلا
      حساب يسقط في `_resolve_ap_account` إلى أول خصم نشط فلا يُحكَم عليه.
    """
    from ..account_classification import (
        SUB_TYPE_BANK, SUB_TYPE_CASH_BOX, SUB_TYPE_INVENTORY, SUB_TYPE_PAYABLE,
        SUB_TYPE_RECEIVABLE,
    )

    tagged = [row for row in lines_data if row.get("partner")]
    if not tagged:
        return []
    accounts = Account.objects.filter(
        tenant_id=tenant_id, id__in={row["account"] for row in tagged},
    ).only("id", "code", "name", "account_type", "sub_type").in_bulk()
    partners = Partner.objects.filter(
        tenant_id=tenant_id, id__in={row["partner"] for row in tagged},
    ).only("id", "name", "linked_account_id").in_bulk()

    foreign = []
    for row in tagged:
        account = accounts.get(row["account"])
        partner = partners.get(row["partner"])
        if account is None or partner is None:
            continue  # الانتماء للشركة يفحصه validate_journal_entry
        if account.id == partner.linked_account_id:
            continue
        if account.sub_type in (SUB_TYPE_RECEIVABLE, SUB_TYPE_PAYABLE):
            continue
        never_partner = (
            account.sub_type in (SUB_TYPE_CASH_BOX, SUB_TYPE_BANK, SUB_TYPE_INVENTORY)
            or (account.account_type or "").strip().lower() in ("expense", "revenue")
        )
        if never_partner or partner.linked_account_id:
            foreign.append((row, account, partner))
    return foreign


def _line_amount_currency(row: dict) -> tuple[Decimal | None, str | None]:
    """`amount_currency`/`currency_code` صريحان في سطر `lines_data` — أو (None, None).

    للقيد بالشيكل الذي دولارُه معروف. إشارته إشارة (مدين − دائن) إلزاماً: مبلغٌ
    أجنبيّ بإشارةٍ معاكسة يقلب رصيد الطرف بالدولار بصمت. القيد بعملةٍ أجنبية لا
    يحتاجه: `JournalLine.save` يأخذه من الاسميّ.
    """
    raw = row.get("amount_currency")
    if raw is None:
        return None, None
    amount = Decimal(str(raw)).quantize(Decimal("0.01"))
    code = (row.get("currency_code") or "").strip().upper()
    if not code:
        raise ValidationError("مبلغٌ بعملةٍ أجنبية بلا رمز عملته (currency_code).")
    net = Decimal(str(row.get("debit", 0) or 0)) - Decimal(str(row.get("credit", 0) or 0))
    if (amount > 0) - (amount < 0) != (net > 0) - (net < 0):
        raise ValidationError(
            f"إشارة المبلغ الأجنبي ({amount} {code}) تخالف السطر "
            f"(مدين {row.get('debit', 0)} / دائن {row.get('credit', 0)})."
        )
    return amount, code[:3]


def post_journal(
    *,
    tenant_id: int,
    transaction_date,
    reference_type: str,
    reference_id: int | None,
    description: str,
    lines_data: list[dict],
    currency=None,
    exchange_rate=Decimal("1"),
    user=None,
    idempotent: bool = True,
    branch_id: int | None = None,
    mirrors_posted_lines: bool = False,
) -> JournalHeader:
    """دالة ترحيل مركزية ذرّية — المسار الوحيد لإنشاء + ترحيل أي قيد محاسبي.

    ترفض وسمَ طرفٍ على حسابٍ ليس ذمّته (`foreign_partner_tag_rows`).
    `mirrors_posted_lines=True` لقيد يعادل قيداً مرحّلاً سطراً بسطر (أدوات
    التصحيح) — يَنسخ وسمَه القديم كما يفعل `reverse_journal`، وإلا بقي نصف الوسم.

    سطرٌ يحمل `amount_currency` (موقَّعاً كالمدين − الدائن) و`currency_code` يُحفظ
    بهما — القيد بالشيكل الذي دولارُه معروف (`_line_amount_currency`). وقيدٌ بعملةٍ
    أجنبية يملؤهما `JournalLine.save` من الاسميّ؛ الصريح هناك يُستبدل بالاسميّ.

    تفرض:
    - فترة مالية مفتوحة
    - توازن دقيق (debit == credit بعد quantize)
    - جميع الأسطر تابعة لنفس tenant
    - idempotency عبر (reference_type, reference_id)
    - select_for_update لمنع السباق

    task11 M4: branch_id يَسِم القيد بفرعه — أساس التقارير المالية المستقلة
    لكل فرع. NULL = قيد على مستوى الشركة/الفرع الرئيسي.

    تُرجع JournalHeader مرحّل (is_posted=True) أو القيد الموجود سابقاً إن كان idempotent.
    """
    _logger = logging.getLogger(__name__)

    # ── 1) Validate fiscal period + journal balance (pre-atomic — fast fail) ──
    validate_fiscal_period(tenant_id, transaction_date)
    run_tax_period_guards(tenant_id, transaction_date)
    assert_no_final_vat_statement(tenant_id, transaction_date, posting=True)
    mock_hdr = JournalHeader(tenant_id=tenant_id, transaction_date=transaction_date)
    validate_journal_entry(mock_hdr, lines_data)
    # شبكة أمان لكل مسار: قيدٌ بعملةٍ غير الأساس وسعره 1 هو الدولار مُرحَّلاً بالشيكل —
    # الخطأ الصامت الذي تمنعه `require_payment_rate` في مسارات الدفع، وهنا يُمسك ما نُسي.
    # المرآةُ مستثناة: تعادل قيداً قديماً مرحّلاً كما هو، ورفضُها يُبقي نصفه بلا تصحيح.
    journal_currency = payment_currency(currency) if currency is not None else None
    if (not mirrors_posted_lines
            and journal_currency is not None and not journal_currency.IsBaseCurrency
            and Decimal(str(exchange_rate)) == 1):
        _logger.warning(
            "post_journal refused unit rate: type=%s ref_id=%s currency=%s",
            reference_type, reference_id, journal_currency.Code,
        )
        raise ValidationError(
            f"قيدٌ بعملة {journal_currency.Code} بسعر صرف 1 — أدخل سعر الصرف الحقيقي."
        )
    line_currencies = [_line_amount_currency(row) for row in lines_data]
    foreign = [] if mirrors_posted_lines else foreign_partner_tag_rows(tenant_id, lines_data)
    if foreign:
        _row, account, partner = foreign[0]
        _logger.warning(
            "post_journal refused foreign partner tag: type=%s ref_id=%s account=%s partner=%s",
            reference_type, reference_id, account.id, partner.id,
        )
        raise ValidationError(
            f"لا يُوسَم الطرف «{partner.name}» على الحساب «{account.code} {account.name}» — "
            "الطرف على سطر ذمّته وحده، وإلا ألغى هذا السطرُ رصيدَه في كشف حسابه."
        )

    # ── 2) Atomic: idempotency (select_for_update) + create + post ──
    with transaction.atomic():
        # الـ select_for_update يقفل أي صف موجود بنفس المفتاح ويمنع السباق:
        # إذا كانت معاملتان متزامنتان تصلان هنا بنفس (reference_type, reference_id)،
        # فالأولى تخلق الصف والثانية ترجع الصف الموجود — لا تكرار.
        if idempotent and reference_type and reference_id is not None:
            existing = (
                JournalHeader.objects.select_for_update()
                .filter(
                    tenant_id=tenant_id,
                    reference_type=reference_type,
                    reference_id=reference_id,
                )
                .first()
            )
            if existing:
                _logger.info(
                    "post_journal idempotent hit: type=%s ref_id=%s → journal %s",
                    reference_type, reference_id, existing.id,
                )
                return existing

        # ── Feature 2: إعادة استخدام رقم القيد المحجوز (recycle bin) ──
        # إن كان لهذا المستند حجز في سلّة المحذوفات (أُلغِيَ ترحيله سابقاً ثم
        # أُعيد الآن)، نُعيد إدراج القيد بنفس رقمه الأصلي بدل تخصيص رقم جديد.
        # الإدراج القسري ذرّي داخل نفس المعاملة؛ أي تعارض (رقم مشغول — غير
        # متوقع عملياً) يسقط بأمان إلى رقم تلقائي جديد مع تحذير.
        reservation = None
        if reference_type and reference_id is not None:
            reservation = (
                VoidedJournal.objects.select_for_update()
                .filter(
                    tenant_id=tenant_id,
                    reference_type=reference_type,
                    reference_id=reference_id,
                )
                .first()
            )

        header_kwargs = dict(
            tenant_id=tenant_id,
            branch_id=branch_id,
            transaction_date=transaction_date,
            reference_type=reference_type,
            reference_id=reference_id,
            description=description[:500],
            is_posted=True,
            currency=currency,
            exchange_rate=exchange_rate,
            # A3: المستخدم كان يصل إلى سطر التدقيق فقط ويسقط عن القيد نفسه —
            # فدفتر اليومية لا يعرف صاحب أي قيد. نفس شرط create_audit_log
            # (مستخدم مجهول/غائب ⇒ NULL) كي لا يختلف المصدران.
            created_by=user if user is not None and getattr(
                user, 'is_authenticated', False) else None,
        )

        jh = None
        if reservation is not None:
            reserved_id = reservation.original_journal_id
            if JournalHeader.objects.filter(pk=reserved_id).exists():
                _logger.warning(
                    "post_journal reuse fallback: reserved journal id=%s already "
                    "occupied (type=%s ref_id=%s) — allocating new number.",
                    reserved_id, reference_type, reference_id,
                )
            else:
                jh = JournalHeader(id=reserved_id, **header_kwargs)
                jh.save(force_insert=True)
                _logger.info(
                    "post_journal reused reserved number: id=%s type=%s ref_id=%s",
                    reserved_id, reference_type, reference_id,
                )
            # الحجز استُهلِك (أُعيد استخدامه أو سقط للبديل) — يُحذف في الحالتين.
            reservation.delete()

        if jh is None:
            jh = JournalHeader.objects.create(**header_kwargs)

        # N8-T6: التحقق من طبيعة الحساب (مدين فقط/دائن فقط)
        account_ids = {r["account"] for r in lines_data}
        nature_map = {
            a.id: a.nature
            for a in Account.objects.filter(id__in=account_ids).only("id", "nature")
        }
        for row in lines_data:
            nature = nature_map.get(row["account"])
            debit = Decimal(str(row.get("debit", 0)))
            credit = Decimal(str(row.get("credit", 0)))
            if nature == Account.NATURE_DEBIT_ONLY and credit > 0:
                raise ValidationError(
                    f"الحساب #{row['account']} طبيعته «مدين فقط» — لا يمكن إضافة مبلغ دائن."
                )
            if nature == Account.NATURE_CREDIT_ONLY and debit > 0:
                raise ValidationError(
                    f"الحساب #{row['account']} طبيعته «دائن فقط» — لا يمكن إضافة مبلغ مدين."
                )

        for row, (amount_currency, currency_code) in zip(lines_data, line_currencies):
            JournalLine.objects.create(
                tenant_id=tenant_id,
                journal=jh,
                account_id=row["account"],
                debit=Decimal(str(row.get("debit", 0))),
                credit=Decimal(str(row.get("credit", 0))),
                partner_id=row.get("partner"),
                cost_center_id=row.get("cost_center"),
                description=(row.get("description") or "")[:500],
                amount_currency=amount_currency,
                currency_code=currency_code,
            )

        _logger.info(
            "post_journal created+posted: type=%s ref_id=%s journal=%s lines=%d",
            reference_type, reference_id, jh.id, len(lines_data),
        )

    create_audit_log(
        tenant=_get_tenant_obj(tenant_id),
        user=user,
        action='POST',
        model_name='JournalHeader',
        object_id=jh.id,
        change_details=f"Centralized post: {reference_type} ref={reference_id}",
    )

    return jh
