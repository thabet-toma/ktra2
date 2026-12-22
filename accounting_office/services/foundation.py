"""الأساس المشترك: ثوابت الموديول والمبالغ، والرؤية والقناع، و`_UNSET` و`_first_of_month` ومداخل الاستيراد المؤجّل."""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Q

from accounting_office import settings_registry
from accounting_office.models import (
    REMINDER_APPOINTMENT,
    REMINDER_BALANCE,
    REMINDER_DEADLINE,
    REMINDER_DOCUMENTS,
    #: #283/ب: نوعُ إشعار القبض — مولّدُه في `payments` ويُنادى من هنا.
    REMINDER_FEE_RECEIPT,
    ClientContact,
    Contact,
    OfficeClient,
    PeriodTask,
)
from core.access import (
    OFFICE_AMOUNTS_VIEW_KEY,
    OFFICE_CLIENTS_ALL_KEY,
    user_has_perm,
)

MODULE_KEY = "accounting_office"

#: الإعداد الذي يحكم اختيارات كل بطاقة — يُذكر مرةً واحدةً هنا لأن له مساراً
#: جانبيّاً: تغييره يُفرّغ ما لم يعد صالحاً في البطاقة.
TAX_SYSTEM_KEY = "tax_system"

#: أكبر مبيَعاتٍ سنوية يقبلها `DecimalField(max_digits=14, decimal_places=2)`:
#: 12 خانةً صحيحةً وخانتان عشريتان.
MAX_ANNUAL_SALES = Decimal("999999999999.99")

#: سقفُ `PositiveSmallIntegerField` — حدودُ الحقل نفسها، مكرَّرةً حيث تُنادَى
#: الخدمة مباشرةً بلا serializer.
MAX_EMPLOYEES_COUNT = 32767

#: مصادر القيمة الفعلية — تُسلَّم للواجهة كي تعرف من أين جاءت.
SOURCE_ITEM = settings_registry.LEVEL_ITEM
SOURCE_CLIENT = settings_registry.LEVEL_CLIENT
SOURCE_OFFICE = settings_registry.LEVEL_OFFICE
SOURCE_DEFAULT = "default"

#: «لا قيمة» — ثابتٌ واحدٌ في الخادم، والواجهة تقرؤه في `value_label` بدل نسخه.
NOT_CHOSEN_LABEL = settings_registry.NOT_CHOSEN_LABEL

#: قائمةُ أيامٍ فارغة مقصودة: «بلا أيام عطلة» — ليست «غير مختار».
NO_REST_DAYS_LABEL = "بلا أيام عطلة"


# ── الرؤية والمبالغ: مصدرٌ واحد لكلٍّ منهما (#272) ─────────────────────────
#
# **لا يُكتب شرطُ «زبائن هذا العضو» في نقطةٍ ثانية.** كلُّ قائمةٍ أو نقطةٍ تُرجع
# زبوناً تمرّ بـ`visible_clients`، وكلُّ مبلغٍ يمرّ بـ`can_see_amounts` و
# `mask_amounts`. نسخةٌ ثانيةٌ من الشرط تفترق عن الأولى عند أوّل تعديلٍ بصمت —
# وهي بعينها الطريقة التي تُسرَّب بها بيانات مكتبٍ إلى غيره.
#
# **استثناءٌ واحدٌ مقصود (#281): نصُّ الرسالة.** `{amount}` في نصّ «جاهز للإرسال»
# (`ready_to_send_payload` ← `messages[].body`) وفي وصفِّ سجلّ التذكير المحفوظ
# (`reminder_log_row` ← `body`) يحمل مبلغَ الفترة **ولو لعضوٍ بلا `office.amounts.view`**:
# النصُّ رسالةٌ إلى **الزبون نفسه** عن مبلغٍ عليه، وقنعُه عن الموظّف كان يُرسل «—»
# إلى الزبون بدل مبلغه. وما سوى النصّ يبقى مقنَّعاً: بنودُ `items` المهيكلة بلا
# مبلغٍ أصلاً. مبلغٌ جديدٌ في نصّ رسالةٍ يُقرَّر هنا قراراً لا يمرّ بالصمت.
# **والرابطُ العامّ في النصّ ليس مبلغاً بل مفتاحُ ورقةٍ بكل مبالغها** (#282fix2/١):
# `reminder_log_row(row, masked=...)` يحذفه من `body` لمن لا يملك المبالغ.

#: مفاتيح المبالغ في حمولة البطاقة الضريبية. مبلغٌ جديدٌ يُضاف هنا **أولاً**،
#: وإلا سقط حارسُ `accounting_office/tests/test_amounts_guard.py`.
TAX_CARD_AMOUNT_KEYS: tuple[str, ...] = ("annual_sales",)

#: مفاتيح مبالغ الباقات — الباقة تُقترح بسعرٍ اختياريّ، وهو مبلغُ تسويقٍ لا مبلغُ
#: زبون، لكنه يُعرض لعضوٍ قد لا يملك رؤية المبالغ فيمرّ بالقناع كغيره.
PACKAGE_AMOUNT_KEYS: tuple[str, ...] = ("suggested_price",)

#: مبلغُ الالتزام (#275): ما على الزبون أو له في فترةٍ — **يُقفل عند «انقدّم»**.
#: و`computed_amount` (#287/٤) المبلغُ المحسوبُ من الدفتر: محفوظٌ إلى جانب
#: المعدَّل لا مكانه، فالسؤال «كم قال الدفتر وكم قُدّم؟» يبقى مقروءاً.
OBLIGATION_AMOUNT_KEYS: tuple[str, ...] = ("amount", "computed_amount")

#: مبالغُ بنود دفتر الزبون (#286): مدينُ البند ودائنه، **والأساسُ الخاضعُ للضريبة
#: وقيمتُها** (#288/ب-٢). تُقنَّع كسائر مبالغ الموديول — من لا يملك «يرى المبالغ»
#: لا يقرأ أرقامَ دفترٍ ولا يكتبها، والقاعدةُ نفسُها في القراءة
#: (`client_books.entry_row`) والكتابة (`create_entry`).
BOOK_ENTRY_AMOUNT_KEYS: tuple[str, ...] = (
    "debit", "credit", "tax_base", "tax_amount",
)

#: مبالغُ الأتعاب (#282): مبلغُ الاشتراك وسعرُ خدمة الزبون وسطرُ الإضافة وسطرُ
#: المسودّة ومجموعاها، **وقيمةُ ضريبة فاتورة الأتعاب** (أ٢). `total` و`subtotal`
#: مفتاحان لا واحد: المسودّةُ تحمل مجموعهما ظاهراً في القائمة، ومن لا يرى المبالغ
#: يقرأ `null` فيهما وفي كل سطرٍ تحته — والفاتورةُ كذلك في `total` و`tax_total`.
FEE_AMOUNT_KEYS: tuple[str, ...] = ("amount", "subtotal", "total", "tax_total")

#: مبالغُ الدفعات و«اللي عليه» (#283): مبلغُ الدفعة وتخصيصُها، والمتبقّي على
#: المسودّة، والمدفوعُ عليها والمشطوبُ منها، و`due`/`credit`، ومجموعا الكشف،
#: وسطرُ العلم الضريبيّ. **كلُّها مشتقّةٌ لا مخزَّنة** ومع ذلك مبالغ: تُقنَّع في
#: الحمولات كسائر مبالغ الموديول، ومفتاحٌ جديدٌ فيها يُضاف هنا **أولاً**.
PAYMENT_AMOUNT_KEYS: tuple[str, ...] = (
    "amount",
    "paid_amount",
    "written_amount",
    # #292: ما خُصم على الفاتورة بإشعارٍ دائنٍ — يُخصَم من متبقّيها، فمفتاحُ مبلغٍ
    # في صفّ الكشف يُقنَّع كسائرها.
    "credited_amount",
    "remaining",
    "due",
    "credit",
    "invoices_total",
    "paid_total",
    "tax_note",
    # #283/ب: كشفُ الحساب — الرصيدُ الافتتاحيُّ والختاميُّ والجارِي، ومجموعُ
    # الحركة الصافية. أربعةُ مفاتيحِ مبلغٍ تُقنَّع كما تُقنَّع بقيّةُ المبالغ:
    # كشفٌ يقنّع صفوفَه ويُظهر رصيدَه الختامي لا يقنّع شيئاً.
    "opening_balance",
    "closing_balance",
    "balance",
    "movements",
    # #289: مجموعُ «اللي عليه» في لوحة صاحب المكتب — مجموعُ `due` نفسه لا مبلغٌ
    # ثانٍ، لكنه **مفتاحُ مبلغٍ في حمولة** فيُقنَّع كسائرها.
    "due_total",
)

#: كلُّ مفاتيح المبالغ في الموديول — يقارنها الحارس بحقول `DecimalField`
#: المعلَنة في مُسلسِلات الموديول وبمفاتيح حمولاته العشرية، فتضطرّ كلُّ تذكرةٍ
#: لاحقة فيها مبلغٌ أن تمرّ بالقناع.
AMOUNT_KEYS: frozenset[str] = frozenset(
    TAX_CARD_AMOUNT_KEYS
    + PACKAGE_AMOUNT_KEYS
    + OBLIGATION_AMOUNT_KEYS
    + BOOK_ENTRY_AMOUNT_KEYS
    + FEE_AMOUNT_KEYS
    + PAYMENT_AMOUNT_KEYS,
)


def visible_clients(tenant, user):
    """**مصدر الرؤية الوحيد**: كلُّ قائمةٍ أو نقطةٍ تُرجع زبوناً تمرّ من هنا.

    بلا `office.clients.all` («يرى زبائن غيره») لا تُرجع إلا زبائنَ هذا العضو
    (`responsible=user`) **والزبائن الذين حُوِّلت له شغلةٌ منهم** (`PeriodTask`
    بـ`assignee=user`)، ومعها كلُّ زبائن المكتب. والتفصيلُ المحجوب يُترجم في
    الـview إلى **404 لا 403**: 403 يثبت وجودَ الزبون، و404 لا يثبت شيئاً.

    **التوسيعُ (#275) في هذا الموضع وحده** — هو الموضعُ الذي وصفته النسخةُ
    السابقة: شغلةٌ تُحوَّل إلى موظّفٍ تُريهِ زبونَها ولو لم يكن مسؤولَه. شرطٌ
    جديدٌ في نقطةٍ ثانية كان يفترق عن هذا بصمت. و`.distinct()` لأن الزبون قد
    يطابق الشرطين معاً (مسؤولٌ عنه وله عنده شغلات) فيأتي مرّتين.
    """
    queryset = OfficeClient.objects.filter(tenant=tenant)
    if user_has_perm(user, tenant, OFFICE_CLIENTS_ALL_KEY):
        return queryset
    if user is None or not getattr(user, "is_authenticated", False):
        return queryset.none()
    assigned = PeriodTask.objects.filter(
        tenant=tenant, assignee=user,
    ).values("client_id")
    return queryset.filter(Q(responsible=user) | Q(pk__in=assigned)).distinct()


def visible_contacts(tenant, user):
    """**مصدر رؤية الجهات الوحيد**: ما يراه العضو من دفتر جهات المكتب.

    بلا `office.clients.all` تبقى له جهتان: **مربوطةٌ بزبونٍ يراه** (فهو يعمل
    عليه)، و**غيرُ مربوطةٍ بأيّ زبون** (وإلا لم يجد المنتقي جهةً جديدة فأنشأها
    مكرَّرة). وأمّا جهةٌ مربوطةٌ بزبونٍ لا يراه فاسمُها وهاتفُها ليسا له — حجبُ
    الزبون وحده كان يترك دفترَ الجهات كاملاً مفتوحاً على أسماء وهواتف.
    """
    queryset = Contact.objects.filter(tenant=tenant)
    if user_has_perm(user, tenant, OFFICE_CLIENTS_ALL_KEY):
        return queryset
    if user is None or not getattr(user, "is_authenticated", False):
        return queryset.none()
    linked_to_visible = ClientContact.objects.filter(
        client__in=visible_clients(tenant, user).values("pk"),
    ).values("contact_id")
    linked_at_all = ClientContact.objects.filter(tenant=tenant).values("contact_id")
    return queryset.filter(Q(pk__in=linked_to_visible) | ~Q(pk__in=linked_at_all))


def can_see_amounts(tenant, user) -> bool:
    """هل يملك هذا العضو «يرى المبالغ»؟ كلُّ قراءةِ مبلغٍ وكتابتِه تمرّ من هنا."""
    return user_has_perm(user, tenant, OFFICE_AMOUNTS_VIEW_KEY)


def mask_amounts(row: dict, keys=AMOUNT_KEYS) -> dict:
    """نسخةٌ من الصفّ بمفاتيح المبالغ `None` — لا حذفَ للمفتاح.

    الشكلُ يبقى ثابتاً بين من يرى ومن لا يرى: الواجهةُ تعرض «—» على `null`،
    وغيابُ المفتاح كان يجعلها تخمّن.
    """
    masked = dict(row)
    for key in keys:
        if key in masked:
            masked[key] = None
    return masked


def user_display_name(user) -> str:
    """اسمُ الموظف كما يُعرض ويُسجَّل: الاسمُ الكامل، وإلا اسم المستخدم."""
    if user is None:
        return ""
    return (user.get_full_name() or "").strip() or user.username


# ── المحلّل: القراءة الوحيدة للإعدادات ─────────────────────────────────────
def assert_client_of_tenant(tenant, client) -> None:
    """زبونٌ من شركةٍ أخرى لا يُمرَّر للمحلّل — وإلا قرأ إعداداً عابراً للشركات."""
    if tenant is None or client is None:
        raise ValidationError({"client": "الزبون والمكتب مطلوبان معاً."})
    if client.tenant_id != tenant.pk:
        raise ValidationError({"client": "هذا الزبون ليس من زبائن هذا المكتب."})


# ── الباقات الجاهزة (#273) ──────────────────────────────────────────────────
#: «لم يُرسَل» — تُميَّز به الكتابةُ الفارغةُ عن `None` الذي يمسح السعر المقترح.
_UNSET = object()


def _first_of_month(day):
    return day.replace(day=1)


#: الأنواعُ التي لها **مولّدٌ** اليوم: الأوراق (#280)، وتذكيرُ الموعد، و«موعد
#: رسمي قريب» (#281)، و«اللي عليه» من فواتير الأتعاب (#282/أ٢)، وإشعارُ القبض
#: (#283/ب). والرابعُ كان بقالبٍ وإعدادٍ بلا مولّدٍ حتى صار له أوّله — فاتورةٌ
#: صادرةٌ تُطالب بمبلغها.
_GENERATED_REMINDER_TYPES: tuple[str, ...] = (
    REMINDER_DOCUMENTS, REMINDER_APPOINTMENT, REMINDER_DEADLINE, REMINDER_BALANCE,
    REMINDER_FEE_RECEIPT,
)


def _appointments_module():
    """الوحدةُ الجارة (#281) — **استيرادٌ مؤجَّل** يفكّ دورةً حقيقيّة.

    `appointments` يستورد `services` في أعلاه (المحلّلُ والرؤيةُ والسجلّ)، فلو
    استوردها هذا الملفُّ في أعلاه لدارت الدورةُ عند أوّل تحميل. والنداءُ هنا وقتَ
    الحاجة فقط، فلا ترتيبُ تحميلٍ يفترق.
    """
    from accounting_office import appointments

    return appointments


def _payments_module():
    """وحدةُ الدفعات (#283/ب) — استيرادٌ مؤجَّلٌ لدورةٍ حقيقيّة كذلك.

    `payments` يستورد `services` في أعلاه (المحلّلُ والقناعُ)، فاستيرادُه هنا في
    الأعلى يُدير الدورةَ عند أوّل تحميل. والنداءُ في `_reminder_candidates` وحده.
    """
    from accounting_office import payments

    return payments


def _fee_invoices_module():
    """وحدةُ فاتورة الأتعاب (#282/أ٢) — **استيرادٌ مؤجَّل** للسبب نفسه.

    `fee_invoices` يستورد `services` (الرؤيةُ والقناعُ و`ReminderCandidate`)،
    فالنداءُ وقتَ الحاجة فقط.
    """
    from accounting_office import fee_invoices

    return fee_invoices


def _book_exports_module():
    """وحدةُ مستخرجات الدفتر (#288/هـ) — **استيرادٌ مؤجَّل** كأخواتها.

    `book_exports` يستورد `services` في أعلاه (الإعدادُ والقناعُ والمبلغ)، فنداؤها
    هنا وقتَ الحاجة يفكّ دورةً حقيقيّة. ومولّدُ بند رابط التقرير يعيش مع الصفّ
    الذي يقرؤه (`ClientBookReport`) كما يعيش مولّدُ الفاتورة في `fee_invoices`.
    """
    from accounting_office import book_exports

    return book_exports
