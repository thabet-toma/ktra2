"""شيكات المستندات: تسجيل الترحيل وإلغاؤه وحارس منع الإلغاء."""
import logging

from django.core.exceptions import ValidationError


# ── CHQ-2: الشيك داخل سنده — الترحيل، إلغاؤه، وحارسه ────────────────────────

#: حركات من إنتاج **ترحيل المستند** لا من `transfer_cheque`: قيدها هو قيد
#: السند نفسه (أو لا قيد لها أصلاً في حالة `revert`). تُستثنى من حارس إلغاء
#: الترحيل — وإلا منع السندُ إلغاءَ نفسه بحركته هو.
DOCUMENT_MOVEMENT_TYPES = frozenset({'receive', 'issue', 'revert'})

#: الحالة التي يبلغها الشيك بترحيل سنده، لكل اتجاه. الوارد يدخل **المحفظة**
#: (1109) لا البنك — الاستلام غير الإيداع، وهذا ما يجعل «قيد الإيداع» ممكناً.
#: الصادر يبقى `Under_Collection` بمعنى «مسلَّم» على 2111 كما كان حرفياً.
DOCUMENT_POSTED_STATUS = {'Incoming': 'Received', 'Outgoing': 'Under_Collection'}
DOCUMENT_POSTED_MOVEMENT = {'Incoming': 'receive', 'Outgoing': 'issue'}

#: الحالات التي يستطيع إلغاء ترحيل المستند إرجاعها إلى `Draft` بأمان: الورقة
#: لم تتحرك بعد بعيداً عن يد صاحبها. ما عداها يعني حدثاً مالياً مستقلاً وقع
#: بعد الترحيل (تحصيل، ارتداد، تظهير…) وله قيده الخاص.
DOCUMENT_REVERSIBLE_STATUSES = ('Received', 'Under_Collection')

# T-INTENT: «مسودة» ليست حركةً بعد الترحيل بل حالُ ما قبل الدفاتر — لا قيد لها
# ولا شيء فيها يُعكَس. الحارس أدناه كان يعدّها مانعاً، فورقةٌ عادت مسودةً
# (أو لم تُرحَّل أصلاً) تمنع إلغاء ترحيل مستندها بلا سبب.
DOCUMENT_UNPOST_SAFE_STATUSES = ('Draft',) + DOCUMENT_REVERSIBLE_STATUSES


def record_document_cheque_posting(cheques, *, journal=None, user=None):
    """ترحيل السند يحرّك شيكاته المسودة — الحالة **وصفّ حركة** مربوط بقيده.

    CHQ-2: كان هذا `Cheque.objects.filter(...).update(status=...)` خاماً في
    ثلاثة مواضع — أهمّ حدث في حياة الشيك (دخوله الدفاتر) غائباً عن سجلّه، ولا
    شيء يربطه بالقيد الذي مدّن حسابه. يعيد قائمة الشيكات التي تحرّكت.
    """
    from ..models import ChequeMovement

    moved = []
    for cheque in cheques:
        if cheque.status != 'Draft':
            # ورقة legacy وصلت البنك قبل هذا التغيير — مسارها القديم كما هو.
            continue
        next_status = DOCUMENT_POSTED_STATUS.get(cheque.direction)
        if next_status is None:
            continue
        ChequeMovement.objects.create(
            cheque=cheque,
            movement_type=DOCUMENT_POSTED_MOVEMENT[cheque.direction],
            journal=journal,
            notes='ترحيل السند',
            created_by=user,
        )
        cheque.status = next_status
        cheque.save(update_fields=['status'])
        moved.append(cheque)
    return moved


def record_document_cheque_unposting(cheques, *, user=None):
    """إلغاء ترحيل السند يعيد شيكاته مسودةً — ويسجّل الرجوع بدل ابتلاعه.

    بلا قيد: قيد السند حُذف، فلا شيء يُعكَس. يسبقه دائماً
    `guard_document_cheques_before_unpost` الذي يمنع الوصول إلى هنا بورقة
    تجاوزت `Received`/`Under_Collection`.
    """
    from ..models import ChequeMovement

    moved = []
    for cheque in cheques:
        if cheque.status not in DOCUMENT_REVERSIBLE_STATUSES:
            continue
        ChequeMovement.objects.create(
            cheque=cheque,
            movement_type='revert',
            notes='إلغاء ترحيل السند',
            created_by=user,
        )
        cheque.status = 'Draft'
        cheque.save(update_fields=['status'])
        moved.append(cheque)
    return moved


def guard_document_cheques_before_unpost(
    cheques, *, document_label: str, action_label: str = 'إلغاء ترحيل',
) -> None:
    """يمنع إلغاء ترحيل مستندٍ تحرّك أحد شيكاته بعد ترحيله.

    العطل المُصلَح: إلغاء الترحيل كان يحذف قيد السند — الذي مدّن حساب الشيكات
    ودائَن الذمم — ويعيد **فقط** ما بقي `Under_Collection` إلى `Draft`. فشيكٌ
    وصل `Collected` يترك قيدَ تحصيله (مدين بنك ÷ دائن حساب الشيكات) وحيداً:
    حساب الشيكات يصير سالباً، والعميل يعود مديناً رغم أن النقد في البنك.

    مانعان مستقلان:
      1. **الحالة** — أي حالة خارج `Draft`/`Received`/`Under_Collection` تعني
         حدثاً مالياً مستقلاً وقع بعد الترحيل. «مسودة» حالُ ما قبل الدفاتر فلا
         تمنع شيئاً.
      2. **قيد حركة مرحَّل** — الورقة قد تبقى `Under_Collection` ولها قيد
         `CHEQUE_DEPOSIT` مستقل (1107 ÷ 1109): حذف قيد السند وحده يترك 1109
         سالباً. حركات المستند نفسه (`receive`/`issue`/`revert`) مستثناة.

    الرسالة تسمّي الشيكات وحالاتها كي يعرف المستخدم ما الذي يعكسه أولاً بدل
    أن يصطدم بجدار.
    """
    from ..models import ChequeMovement

    rows = [c for c in cheques if c.status not in DOCUMENT_UNPOST_SAFE_STATUSES]
    blocked = {c.pk: c for c in rows}
    reversible_ids = [c.pk for c in cheques if c.pk not in blocked]
    if reversible_ids:
        with_journal = set(
            ChequeMovement.objects
            .filter(cheque_id__in=reversible_ids, journal__isnull=False)
            .exclude(movement_type__in=DOCUMENT_MOVEMENT_TYPES)
            .values_list('cheque_id', flat=True)
        )
        for cheque in cheques:
            if cheque.pk in with_journal:
                blocked[cheque.pk] = cheque
    if not blocked:
        return
    listing = "، ".join(
        f"{c.cheque_number} ({dict(c.STATUS_CHOICES).get(c.status, c.status)})"
        for c in sorted(blocked.values(), key=lambda c: c.pk)
    )
    logging.getLogger(__name__).warning(
        "unpost blocked for %s: %d cheque(s) already moved", document_label, len(blocked),
    )
    raise ValidationError(
        f"تعذّر {action_label} {document_label}: توجد شيكات تحرّكت بعد ترحيله "
        f"({listing}). اعكس حركة هذه الشيكات أولاً (إرجاع/تسوية) ثم أعد المحاولة."
    )
