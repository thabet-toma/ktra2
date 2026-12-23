"""الشيكات: حركة الشيك (`transfer_cheque`) وإيداع دفعة شيكات (`deposit_cheques_batch`)."""
import logging
import uuid

from django.core.exceptions import ValidationError
from django.db import transaction
from decimal import Decimal
from django.utils import timezone

from .journal import create_audit_log
from .cheque_states import (
    transitions_for,
    STATUS_MAP,
    CHEQUE_MOVEMENTS_NEEDING_BANK_ACCOUNT,
    tenant_has_active_bank_accounts,
    status_label,
)
from .cheque_posting import (
    cheque_is_linked_to_document,
    cheque_document_is_posted,
    post_cheque_movement_journal,
)


#: CHQ-1 — الحركات التي لها قيدٌ دائماً أياً كانت الحالة المصدر.
_CHEQUE_GL_MOVEMENTS = frozenset({
    'collect', 'withdraw', 'bounce', 'settle', 'redeposit', 'endorse', 'cancel',
})
#: وحركتان قيدُهما مشروط بالحالة المصدر: من `Received` وحدها. من `Draft`
#: (شيك legacy يتيم) أو من `Bounced` تبقيان حركة ورقية بلا قيد كما كانتا.
_CHEQUE_GL_FROM_RECEIVED_ONLY = frozenset({'deposit', 'return_to_customer'})


def transfer_cheque(cheque_id, movement_type, *, user=None, notes='',
                    account_id=None, movement_date=None, bank_account_id=None,
                    endorsed_to_id=None, sales_return_id=None, exchange_rate=None):
    """task11 R2-A3 — تحويل حالة شيك مع القيد المحاسبي المرافق.

    كانت آلة الحالات بلا قيود محاسبية (والواجهة تتجاوزها أصلاً بـ PATCH خام)
    فتبقى المبالغ في «شيكات برسم التحصيل» للأبد. قيود الوارد الآن:
      - deposit (من Received) : مدين شيكات برسم التحصيل ÷ دائن شيكات في المحفظة
      - collect / withdraw    : مدين صندوق/بنك ÷ دائن حساب الورقة الحالي
      - bounce                : مدين ذمم العميل ÷ دائن شيكات برسم التحصيل
      - redeposit             : مدين شيكات برسم التحصيل ÷ دائن ذمم العميل
      - endorse               : مدين ذمم المستفيد ÷ دائن شيكات في المحفظة
      - return_to_customer (من Received) : مدين ذمم العميل ÷ دائن شيكات في المحفظة
      - settle                : مدين صندوق/بنك ÷ دائن ذمم العميل
      - deposit (من Draft) / return_to_customer (من Bounced) : بلا قيد

    T-CHQ2: الجانب الصادر مرآة كاملة — كان بلا قيد إطلاقاً، فيبقى التزام
    «شيكات برسم الدفع» في الميزانية حتى بعد أن يصرف المورد الشيك:
      - collect / withdraw : مدين شيكات برسم الدفع ÷ دائن صندوق/بنك
      - bounce / cancel    : مدين شيكات برسم الدفع ÷ دائن ذمم المورد
      - settle             : مدين ذمم المورد ÷ دائن صندوق/بنك

    يُرحَّل القيد فقط إذا كان الشيك داخل الدفاتر أصلاً (مربوط بفاتورة أو
    سند) — الشيكات المستقلة legacy تتحول حالتها فقط مع تحذير في اللوغ.
    Idempotent عبر (CHEQUE_<MOVE>, movement_id).
    """
    import datetime as _dt
    from ..models import Cheque, ChequeMovement

    cheque = Cheque.objects.select_related(
        'tenant', 'partner', 'partner__group', 'sales_invoice', 'currency',
        'supplier_payment', 'supplier_payment__partner',
        'customer_payment', 'purchase_invoice', 'endorsed_to',
    ).get(pk=cheque_id)
    allowed = transitions_for(cheque.direction).get(cheque.status, set())
    if movement_type not in allowed:
        raise ValidationError(
            f"لا يمكن تنفيذ «{movement_type}» على شيك بحالة «{cheque.status}»."
        )
    next_status = STATUS_MAP[movement_type]

    # CHQ-1: لا حركة على ورقةٍ لم يدخل سندُها الدفاتر بعد. بدون هذا الحارس
    # يُحصَّل شيكٌ سندُه غير مرحّل فيُدائَن حسابُ الشيكات الذي لم يُدَّن قط ⇒
    # رصيده سالب والعميل يبقى مديناً رغم أن النقد وصل.
    if cheque_document_is_posted(cheque) is False:
        raise ValidationError(
            f"لا يمكن تحريك الشيك {cheque.cheque_number} قبل ترحيل السند/الفاتورة "
            "المرتبطة به — رحّل المستند أولاً ثم أعد المحاولة."
        )

    # CHQ-4: ورقةٌ مسودة **مربوطة بمستند** لا تُصرَف مباشرةً. حالة `Draft` تعني
    # أن الورقة لم تدخل الدفاتر بعد (لا 1109 مدين ولا 2111 دائن)، فقيدُ الصرف
    # يدائن/يدين حساباً لم يُقيَّد قط ⇒ رصيده سالب. تقع الحالة فعلاً حين يُرحَّل
    # المستند ولا يُكنَس شيكه إلى سند (مرتجع الشراء مثلاً — `logistics/services.py`
    # يتخطّى الكنس صراحةً)، فيبقى `Draft` والمستند مرحّل فيمرّ حارس السند أعلاه.
    # الورقة اليتيمة (legacy، بلا مستند) تكمل مسارها القديم حرفياً.
    if (cheque.status == 'Draft'
            and movement_type in _CHEQUE_GL_MOVEMENTS
            and cheque_is_linked_to_document(cheque)):
        raise ValidationError(
            f"الشيك {cheque.cheque_number} ما زال مسودةً داخل مستنده — لم يدخل "
            "الدفاتر بعد. رحّل المستند (أو أعِد ترحيله) فتُسجَّل الورقة، ثم "
            "حرّكها."
        )

    # CHQ-4: تاريخ الحركة كان يُمرَّر إلى `post_journal` كما وصل، بلا حارس إلا
    # الفترة المالية. فتحصيلٌ بتاريخ الغد يدخل الدفاتر، وتحصيلٌ بتاريخٍ أسبق من
    # إيداعه يجعل مسار الورقة يقرأ عكس ما حدث.
    if movement_date:
        today = timezone.localdate()
        as_date = movement_date
        if isinstance(as_date, str):
            as_date = _dt.date.fromisoformat(as_date)
        if as_date > today:
            raise ValidationError(
                "تاريخ الحركة في المستقبل — الشيكات تُسجَّل بما حدث لا بما سيحدث."
            )
        last_dated = (
            ChequeMovement.objects
            .filter(cheque=cheque, journal__isnull=False)
            .select_related('journal')
            .order_by('-id').first()
        )
        previous = last_dated.journal.transaction_date if last_dated else None
        if previous and as_date < previous:
            raise ValidationError(
                f"تاريخ الحركة ({as_date}) أسبق من آخر حركة مرحّلة على الشيك "
                f"({previous}) — مسار الورقة لا يعود إلى الوراء."
            )

    # CHQ-4: «أودعتُه في أي بنك؟» سؤالٌ لا جواب له في الدفاتر (القيد 1107 ÷ 1109
    # بحسابٍ واحد)، فلو لم يُسأل هنا لضاع إلى الأبد: لا مطالبة بالورقة، ولا
    # اقتراح لبنك التحصيل، ولا قسيمة إيداع. يُلزَم فقط حين للشركة بنوك مسجَّلة —
    # وإلا فالإلزام حقلٌ بلا خيارات يوقف العمل.
    if (movement_type in CHEQUE_MOVEMENTS_NEEDING_BANK_ACCOUNT
            and not bank_account_id
            and tenant_has_active_bank_accounts(cheque.tenant_id)):
        raise ValidationError(
            "حدّد الحساب البنكي الذي أُودع فيه الشيك — بدونه لا يُعرف أين "
            "الورقة ولا يمكن مطابقة كشف البنك."
        )

    # CHQ-1: التظهير يحتاج مستفيداً؛ يُقبل من الطلب أو من قيمة سابقة على الشيك.
    endorsee_changed = False
    if movement_type == 'endorse' and endorsed_to_id:
        from partners.models import Partner
        endorsee = Partner.objects.filter(
            pk=endorsed_to_id, tenant_id=cheque.tenant_id).first()
        if endorsee is None:
            raise ValidationError("الطرف المستفيد من التظهير غير موجود أو لا يتبع هذه الشركة.")
        if cheque.endorsed_to_id != endorsee.pk:
            cheque.endorsed_to = endorsee
            endorsee_changed = True
    when = movement_date or timezone.localdate()
    amount = Decimal(str(cheque.amount or 0)).quantize(Decimal("0.01"))

    # T-BANKS: وجهة الإيداع/الصرف حساب بنكي مسجَّل — حسابه في الشجرة هو
    # الطرف النقدي للقيد، ويُسجَّل على الشيك ليظهر في كشف البنك ومطابقته.
    deposit_account_changed = False
    if bank_account_id:
        from ..models import BankAccount
        ba = (
            BankAccount.objects
            .filter(pk=bank_account_id, tenant_id=cheque.tenant_id, is_active=True)
            .select_related('account').first()
        )
        if ba is None:
            raise ValidationError("الحساب البنكي المحدد غير موجود أو لا يتبع هذه الشركة.")
        account_id = ba.account_id
        if cheque.deposit_bank_account_id != ba.pk:
            cheque.deposit_bank_account = ba
            deposit_account_changed = True

    # GL يخص الشيكات المسجَّلة دفترياً فقط — كل اتجاه ومستنداته.
    in_books = cheque_is_linked_to_document(cheque)
    needs_gl = amount > 0 and (
        movement_type in _CHEQUE_GL_MOVEMENTS
        or (movement_type in _CHEQUE_GL_FROM_RECEIVED_ONLY
            and cheque.status == 'Received')
    )
    if needs_gl and not in_books:
        logging.getLogger(__name__).warning(
            "transfer_cheque: cheque %s has no invoice/payment link — status-only transfer",
            cheque.pk,
        )
        needs_gl = False

    journal = None
    with transaction.atomic():
        # CHQ-1: الحركة تُكتب أولاً لأن مفتاح الـidempotency صار مفتاحها —
        # وقيدها يُرحَّل قبل تغيير الحالة، فـ`_cheque_movement_gl` يقرأ الحالة
        # المصدر (هي التي تحسم: المحفظة 1109 أم برسم التحصيل 1107).
        movement = ChequeMovement.objects.create(
            cheque=cheque,
            movement_type=movement_type,
            notes=notes,
            created_by=user,
            # ISSUE #167: حين يُنتج ترحيلُ مرتجع بيعٍ هذه الحركةَ، تُختَم بمرتجعها
            # هنا — عند الإنشاء، لا بالبحث عن الصفّ بعد كتابته.
            sales_return_id=sales_return_id,
        )
        if needs_gl:
            journal = post_cheque_movement_journal(
                cheque, movement_type, when=when, user=user,
                movement_id=movement.pk,
                account_id=account_id,
                branch_id=(cheque.sales_invoice.branch_id
                           if cheque.sales_invoice_id else None),
                exchange_rate=exchange_rate,
            )
            movement.journal = journal
            movement.save(update_fields=['journal'])

        cheque.status = next_status
        update_fields = ['status']
        if deposit_account_changed:
            update_fields.append('deposit_bank_account')
        if endorsee_changed:
            update_fields.append('endorsed_to')
        cheque.save(update_fields=update_fields)
        create_audit_log(
            tenant=cheque.tenant,
            user=user,
            action='UPDATE',
            model_name='Cheque',
            object_id=cheque.id,
            change_details=(
                f"Cheque status → {next_status} via {movement_type}"
                + (f" (journal {journal.id})" if journal else "")
            ),
        )
    return cheque


#: CHQ-4: سقف الدفعة الواحدة. الإيداع اليومي في أي شركة عشراتٌ لا مئات، وقسيمة
#: بأكثر من هذا لا تُقرأ ولا تُطبع في ورقة — والسقف يمنع طلباً يقفل الجدول.
CHEQUE_DEPOSIT_BATCH_LIMIT = 200


class ChequeBatchRejected(Exception):
    """CHQ-4: رفضُ دفعة إيداع مع سببٍ **لكل ورقة**.

    `ValidationError` كان سيسطّح قائمة المخالفين إلى نصوص (Django يلفّ كل قيمة
    في القاموس ويحوّلها) فيضيع ربط السبب برقم شيكه — وهو بالضبط ما يحتاجه
    المستخدم ليعرف أي ورقة يستثنيها من التحديد.
    """

    def __init__(self, rejected: list, detail: str):
        super().__init__(detail)
        self.rejected = rejected
        self.detail = detail


def deposit_cheques_batch(
    tenant_id: int, cheque_ids, *, bank_account_id=None, user=None,
    movement_date=None, notes: str = '',
) -> dict:
    """CHQ-4: إيداع عدّة شيكات في البنك دفعةً واحدة — وقسيمةٌ تُسلَّم مع الأوراق.

    إيداع الصباح في أي شركة حزمةُ شيكات لا ورقة: عشرون نافذة وعشرون نداءً كان
    عملاً يدوياً بلا مقابل، وأسوأ منه أن فشل الورقة السابعة يترك ستّاً مودَعة
    وستّاً لا — حالةٌ لا يملك المستخدم تصحيحها. فهنا **الكلّ أو لا شيء**:
    التحقّق كاملاً قبل أي كتابة، ثم `transfer_cheque` لكل ورقة داخل معاملة
    واحدة — فترث الدفعةُ الحُرّاسَ والقيود وidempotency بلا مسار قيدٍ ثانٍ.

    العملة واحدة عمداً: القسيمة ورقةٌ تُقدَّم للبنك بمجموعٍ واحد، ومجموعُ
    عملتين رقمٌ لا معنى له. عملتان ⇒ قسيمتان.
    """
    from ..models import BankAccount, Cheque

    ids = list(dict.fromkeys(int(i) for i in (cheque_ids or [])))
    if not ids:
        raise ValidationError("لم تُحدَّد أي شيكات للإيداع.")
    if len(ids) > CHEQUE_DEPOSIT_BATCH_LIMIT:
        raise ValidationError(
            f"الحد الأقصى {CHEQUE_DEPOSIT_BATCH_LIMIT} شيكاً في الدفعة الواحدة — "
            f"حُدِّد {len(ids)}. قسّمها إلى دفعات."
        )

    cheques = list(
        Cheque.objects.filter(tenant_id=tenant_id, pk__in=ids)
        .select_related('partner', 'currency', 'customer_payment', 'sales_invoice',
                        'supplier_payment', 'purchase_invoice', 'bank')
    )
    found = {c.pk for c in cheques}
    rejected = [
        {'cheque_id': i, 'cheque_number': None,
         'reason': 'الشيك غير موجود أو لا يتبع هذه الشركة.'}
        for i in ids if i not in found
    ]

    for cheque in cheques:
        reason = None
        if cheque.direction != 'Incoming':
            reason = 'الإيداع للشيكات الواردة فقط.'
        elif cheque.status != 'Received':
            reason = (
                f"لا يمكن الإيداع من حالة «{status_label(cheque.direction, cheque.status)}»."
            )
        elif cheque_document_is_posted(cheque) is False:
            reason = 'سند الشيك غير مرحّل — رحّله أولاً.'
        if reason:
            rejected.append({
                'cheque_id': cheque.pk,
                'cheque_number': cheque.cheque_number,
                'reason': reason,
            })

    currencies = {c.currency_id for c in cheques}
    if len(currencies) > 1:
        rejected.append({
            'cheque_id': None, 'cheque_number': None,
            'reason': 'القسيمة الواحدة بعملة واحدة — أودع كل عملة في دفعة.',
        })

    bank_account = None
    if bank_account_id:
        bank_account = (
            BankAccount.objects
            .filter(pk=bank_account_id, tenant_id=tenant_id, is_active=True)
            .select_related('bank', 'currency').first()
        )
        if bank_account is None:
            rejected.append({
                'cheque_id': None, 'cheque_number': None,
                'reason': 'الحساب البنكي المحدد غير موجود أو لا يتبع هذه الشركة.',
            })
    elif tenant_has_active_bank_accounts(tenant_id):
        rejected.append({
            'cheque_id': None, 'cheque_number': None,
            'reason': 'حدّد الحساب البنكي المُودَع فيه.',
        })

    if rejected:
        # الذرّية تُقال قبل أن تُنفَّذ: لا كتابة إطلاقاً، والرسالة تعدّ المخالفين
        # بأرقام شيكاتهم كي يعرف المستخدم ما يستثنيه بدل أن يخمّن.
        raise ChequeBatchRejected(
            rejected, 'تعذّر إيداع الدفعة — لم تُودَع أي ورقة.')

    batch_ref = uuid.uuid4().hex[:8]
    batch_note = f"{notes} [batch:{batch_ref}]".strip()
    deposited = []
    with transaction.atomic():
        for cheque in cheques:
            deposited.append(transfer_cheque(
                cheque.pk, 'deposit', user=user, notes=batch_note[:500],
                movement_date=movement_date,
                bank_account_id=bank_account.pk if bank_account else None,
            ))

    total = sum(
        (Decimal(str(c.amount or 0)) for c in deposited), Decimal('0'),
    ).quantize(Decimal('0.01'))
    first = deposited[0]
    return {
        'deposited_count': len(deposited),
        'batch_ref': batch_ref,
        'slip': {
            'slip_date': str(movement_date or timezone.localdate()),
            'batch_ref': batch_ref,
            'notes': notes,
            'bank_account': ({
                'id': bank_account.pk,
                'bank_name': bank_account.bank.name if bank_account.bank_id else '',
                'name': bank_account.name,
                'account_number': bank_account.account_number or '',
            } if bank_account else None),
            'currency_code': getattr(first.currency, 'Code', '') if first.currency_id else '',
            'total': str(total),
            'cheques': [{
                'id': c.pk,
                'cheque_number': c.cheque_number,
                'drawer_bank': (c.bank.name if c.bank_id else None) or c.bank_name or '',
                'payee_name': c.payee_name or '',
                'partner_name': c.partner.name if c.partner_id else '',
                'due_date': str(c.due_date) if c.due_date else '',
                'amount': str(c.amount),
            } for c in deposited],
        },
    }
