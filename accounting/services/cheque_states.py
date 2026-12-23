"""حالات الشيك وحركاته: الانتقالات المسموحة والتسميات والخيارات."""

from .cheque_posting import cheque_document_is_posted


# ── N8-T14: Cheque movements ─────────────────────────────────

# CHQ-1 — المصدر الواحد لآلة حالات الشيك، جدولٌ لكل اتجاه.
#
# كان جدولاً واحداً مشتركاً، فالصادر يقبل «إيداعاً» بلا معنى، ولا يعرف
# «إلغاء»، ولا يميّز الوارد بين ورقة في اليد وورقة في البنك. وكان بجانبه جدول
# ثانٍ في الموديل يناقضه — حُذف (انظر `accounting/models.py` (`Cheque`)).
#
# قاعدة الـcutover: الحالة نفسها هي المميِّز. الشيك القديم في `Under_Collection`
# (قيد استلامه دائن 1107) يكمل مساره القديم حرفياً؛ الجديد يبدأ `Received`
# (قيد سنده دائن 1109) — لا ترحيل بيانات ولا إعادة كتابة قيد.
INCOMING_TRANSITIONS = {
    'Draft':            {'receive', 'deposit', 'withdraw'},
    'Received':         {'deposit', 'collect', 'endorse', 'return_to_customer'},
    'Under_Collection': {'collect', 'bounce'},
    'Collected':        set(),
    'Bounced':          {'redeposit', 'return_to_customer', 'settle'},
    'Returned':         set(),
    'Settled':          set(),
    # CHQ-4: الورقة المظهَّرة ترتدّ في الواقع — البنك يرفضها بيد المورد، فيعود
    # الدين علينا للمورد ويعود على العميل الساحب. كانت `Endorsed` نهائيةً بلا
    # مخرج، فحدثٌ يقع فعلاً لا سبيل لتسجيله: تظلّ ذمّة المورد منخفضة بورقةٍ لم
    # تُصرف، ويظلّ العميل بريئاً من دينٍ لم يُسدَّد.
    'Endorsed':         {'bounce'},
    'Cancelled':        set(),
}

OUTGOING_TRANSITIONS = {
    # لا `deposit` ولا `endorse` ولا `redeposit` للصادر — ورقةٌ نحن كتبناها.
    'Draft':            {'withdraw'},
    # `Received` حالة وارد لا تُبلَغ من الصادر؛ الصفّ موجود صراحةً كي لا يصير
    # شيكٌ وصلها باستيراد أو بمسار مستقبلي عالقاً بلا مخرج ولا رسالة تفسّر.
    'Received':         set(),
    'Under_Collection': {'collect', 'withdraw', 'bounce', 'cancel'},
    'Collected':        set(),
    'Bounced':          {'return_to_customer', 'settle'},
    'Returned':         set(),
    'Settled':          set(),
    'Endorsed':         set(),
    'Cancelled':        set(),
}


def transitions_for(direction: str) -> dict:
    """جدول انتقالات الاتجاه — المدخل الوحيد للخدمات والواجهة والاختبارات."""
    return OUTGOING_TRANSITIONS if direction == 'Outgoing' else INCOMING_TRANSITIONS


def allowed_movements(cheque) -> set:
    """الحركات المسموحة على هذا الشيك الآن — بحالته واتجاهه."""
    return set(transitions_for(cheque.direction).get(cheque.status, set()))


STATUS_MAP = {
    'receive':            'Received',
    'deposit':            'Under_Collection',
    'redeposit':          'Under_Collection',
    'withdraw':           'Collected',
    'collect':            'Collected',
    'endorse':            'Endorsed',
    'bounce':             'Bounced',
    'return_to_customer': 'Returned',
    'cancel':             'Cancelled',
    'settle':             'Settled',
}


# ── CHQ-3: تسميات الحالات والحركات — بدلالة الاتجاه، ومن الخادم وحده ──────
#
# الواجهة كانت تحمل نسختها من الجدول والتسميات (`CHEQUE_MOVES` و
# `CHEQUE_STATUSES` في `AccountingChequesPage.tsx`)، فحالةٌ جديدة في الخادم لا
# تظهر هناك، وحركةٌ مُنعت هنا تبقى زرّاً يعطي 400. المصدر الآن واحد: هذه
# الجداول تسافر في الـserializer مع كل شيك.
#
# الرمز واحد في القاعدة والدلالة تختلف بالاتجاه: `Collected` للوارد «محصَّل»
# (دخل المال) وللصادر «مصروف» (خرج المال) — والقارئ كان يرى «محصَّل» على ورقة
# تخرج من حسابه.

_STATUS_LABELS_BY_DIRECTION = {
    'Incoming': {
        'Draft':            'مسودة',
        'Received':         'مستلَم — في المحفظة',
        'Under_Collection': 'برسم التحصيل',
        'Collected':        'محصَّل',
        'Bounced':          'مرتدّ',
        'Returned':         'مُعاد للعميل',
        'Settled':          'مسوّى نقداً',
        'Endorsed':         'مظهَّر لطرف ثالث',
        'Cancelled':        'ملغى',
    },
    'Outgoing': {
        'Draft':            'محرَّر',
        'Received':         'مستلَم',
        'Under_Collection': 'مسلَّم — بانتظار الصرف',
        'Collected':        'مصروف',
        'Bounced':          'مرتدّ',
        'Returned':         'مسترجَع من المورد',
        'Settled':          'مسوّى نقداً',
        'Endorsed':         'مظهَّر لطرف ثالث',
        'Cancelled':        'ملغى',
    },
}

#: التسمية المحايدة حين لا يكون للاتجاه دلالة خاصة بالحركة.
_MOVEMENT_LABELS_COMMON = {
    'receive':            'استلام ضمن سند القبض',
    'issue':              'تسليم الشيك للمورد',
    'revert':             'إلغاء ترحيل السند',
    'deposit':            'إيداع',
    'redeposit':          'إعادة إيداع',
    'withdraw':           'صرف',
    'collect':            'تحصيل',
    'endorse':            'تظهير',
    'bounce':             'ارتداد',
    'return_to_customer': 'إرجاع',
    'cancel':             'إلغاء',
    'settle':             'تسوية نقدية',
}

_MOVEMENT_LABELS_BY_DIRECTION = {
    'Incoming': {
        'deposit':            'إيداع للتحصيل (بنك)',
        'redeposit':          'إعادة إيداع بعد الارتداد',
        'withdraw':           'تحصيل مباشر',
        'collect':            'تحصيل — دخل الصندوق/البنك',
        'endorse':            'تظهير لطرف ثالث',
        'bounce':             'ارتداد — إعادة الذمم على العميل',
        'return_to_customer': 'إعادة الورقة للعميل',
        'settle':             'تسوية نقدية من العميل',
    },
    'Outgoing': {
        'withdraw':           'صرف مباشر من حسابنا',
        'collect':            'صُرف من حسابنا — إغلاق الالتزام',
        'bounce':             'ارتداد — عاد الدين على المورد',
        'return_to_customer': 'استرجاع الورقة من المورد',
        'cancel':             'إلغاء الشيك — إيقافه قبل صرفه',
        'settle':             'تسوية نقدية للمورد',
    },
}

#: الحركات التي يحلّ قيدُها طرفاً نقدياً (`_resolve_cheque_cash_account` في
#: `_cheque_movement_gl`) — فالواجهة تسأل عن الحساب البنكي قبل الإرسال بدل أن
#: تكتشفه من رسالة خطأ. تُشتق من القيد نفسه؛ أي تغيير هناك يُصحَّح هنا.
CHEQUE_MOVEMENTS_NEEDING_CASH_ACCOUNT = frozenset({'collect', 'withdraw', 'settle'})

#: CHQ-4: الإيداع يقصد بنكاً بعينه ولو لم يقصد حساباً آخر في القيد. قيده يبقى
#: 1107 ÷ 1109 (حسابٌ واحد للشيكات برسم التحصيل بقرار المالك — نهج Odoo بلا
#: تضخيم الشجرة)، لكن **أي بنك** أُودعت فيه الورقة حقيقةٌ تشغيلية: بدونها لا
#: يُعرف أين يُطالَب بالشيك، ولا يُقترح بنك التحصيل لاحقاً، ولا تُطبع قسيمة
#: إيداع. فالبنك وصفيٌّ على الشيك لا في القيد — ومطلوبٌ متى كان للشركة بنوك.
CHEQUE_MOVEMENTS_NEEDING_BANK_ACCOUNT = frozenset({'deposit'})


def tenant_has_active_bank_accounts(tenant_id: int) -> bool:
    """هل للشركة حساب بنكي نشط؟ — شرط إلزام البنك عند الإيداع.

    شركةٌ لم تسجّل بنوكها بعد تودع «ورقياً» كما كانت؛ إلزامها بحقلٍ لا خيارات
    فيه يوقف عملها. تُحسب مرة واحدة للطلب وتُحقن في السيريالايزر (لا استعلام
    لكل صفّ في القائمة).
    """
    from ..models import BankAccount
    return BankAccount.objects.filter(
        tenant_id=tenant_id, is_active=True).exists()

#: ترتيب عرض الحركات — ترتيب دورة حياة الورقة، لا الأبجدية.
_MOVEMENT_ORDER = tuple(STATUS_MAP)


def status_label(direction: str, status: str) -> str:
    """تسمية الحالة بدلالة الاتجاه — مصدر واحد للواجهة والتقارير."""
    table = _STATUS_LABELS_BY_DIRECTION.get(
        direction, _STATUS_LABELS_BY_DIRECTION['Incoming'])
    return table.get(status, status)


def movement_label(direction: str, movement_type: str) -> str:
    """تسمية الحركة بدلالة الاتجاه، وإلا المحايدة، وإلا الرمز نفسه."""
    specific = _MOVEMENT_LABELS_BY_DIRECTION.get(direction, {})
    return (specific.get(movement_type)
            or _MOVEMENT_LABELS_COMMON.get(movement_type)
            or movement_type)


def allowed_movement_options(cheque, *, has_active_bank_accounts=None) -> list:
    """الحركات المتاحة الآن جاهزةً للعرض: الرمز، تسميته، وما يلزمها من مدخلات.

    CHQ-4: ورقةٌ سندُها غير مرحّل لا حركة لها إطلاقاً — `transfer_cheque` يرفضها
    كلها (حارس «رحّل السند أولاً»). كانت تُعرض ثلاث حركات محكومٌ عليها بالـ400،
    فيقف المستخدم أمام قائمة كاذبة بلا مخرج. الجدولان والحارس ينطقان هنا بلسان
    واحد، و`needs_document_post` في السيريالايزر هو الذي يشرح الصمت.
    """
    if cheque_document_is_posted(cheque) is False:
        return []
    moves = allowed_movements(cheque)
    ordered = [m for m in _MOVEMENT_ORDER if m in moves]
    if has_active_bank_accounts is None and (
            CHEQUE_MOVEMENTS_NEEDING_BANK_ACCOUNT & set(ordered)):
        has_active_bank_accounts = tenant_has_active_bank_accounts(cheque.tenant_id)
    return [{
        'value': move,
        'label': movement_label(cheque.direction, move),
        'requires_bank_account': (
            move in CHEQUE_MOVEMENTS_NEEDING_CASH_ACCOUNT
            or (move in CHEQUE_MOVEMENTS_NEEDING_BANK_ACCOUNT
                and bool(has_active_bank_accounts))
        ),
        'requires_endorsee': move == 'endorse',
    } for move in ordered]
