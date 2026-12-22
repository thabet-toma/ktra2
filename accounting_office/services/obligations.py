"""الالتزامات والشغلات: التوليد والتحديث والحالات والمبالغ وصفوف العرض."""
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounting_office import deadlines
from accounting_office.models import (
    OBLIGATION_BADGE_LABELS,
    OBLIGATION_BADGE_LATE,
    OBLIGATION_BADGE_LATE_INTERNAL,
    OBLIGATION_BADGE_MISSING_DOCS,
    OBLIGATION_BADGE_NEAR,
    OBLIGATION_DIRECTION_CHOICES,
    OBLIGATION_DIRECTION_DUE,
    OBLIGATION_DIRECTION_LABELS,
    OBLIGATION_DIRECTION_REFUND,
    OBLIGATION_ORIGIN_LABELS,
    OBLIGATION_STATUS_LABELS,
    OBLIGATION_STATUS_NOT_REQUIRED,
    OBLIGATION_STATUS_PENDING,
    OBLIGATION_STATUS_SUBMITTED,
    Obligation,
    PeriodTask,
    is_tenant_member,
)

from .foundation import (
    TAX_SYSTEM_KEY,
    OBLIGATION_AMOUNT_KEYS,
    visible_clients,
    can_see_amounts,
    mask_amounts,
    user_display_name,
)
from .office_calendar import (
    calendar_context,
    _deadline_items,
    client_services_of,
    _streams_for_service,
)
from .documents import (
    _generate_document_rows,
    document_progress,
)
from .office_settings import resolve_setting

# ── الالتزامات والشغلات ومحرّك «حدّث المكتب ليوم X» (#275) ──────────────────
#
# **المحرّكُ واحد**: `_deadline_items` هو المولّدُ الوحيد للفترات والقواعد
# والنتائج. التقويمُ يقصّه على `actual_deadline`، والتحديثُ يقصّه على
# `period_end < today` — فلا نسختان تفترقان عند أول تصحيحٍ في اللائحة.
#
# **والمشتقُّ لا يُخزَّن**: شارةٌ واحدةٌ لكل صفّ — أحمرُ `late` (`due_date < day`) ثم أصفرُ
# `late_internal` (`task.internal_deadline < day`) ثم `near`؛ و`week` نافذةُ `due_date` مستقلّة (`_in_near_window`).
# والموعدُ الساري `due_date` = `extended_to or actual_deadline`: الأحمرُ ونافذةُ `week` عليه،
# والأصفرُ وحده على `task.internal_deadline`.

#: نافذةُ «قريب هالأسبوع»: من اليوم إلى ستة أيامٍ بعده (اليومُ السابع يومُ عملٍ آخر).
NEAR_WINDOW_DAYS = 6

#: فلاترُ شاشة «اليوم» — الفارغ «الكل»، والبقيةُ تُقصّ الصفوفَ بعد العدّ.
#: `late` الأحمرُ وحده، و`late_internal` الأصفرُ وحده (#276)، و`missing_docs`
#: «ناقصه أوراق» (#278).
TODAY_FILTERS: tuple[str, ...] = (
    "", "mine", "week", "late", "late_internal", "missing_docs",
)
TODAY_FILTER_HINT = (
    "فلترٌ غير معروف — mine أو week أو late أو late_internal أو missing_docs."
)

#: نصُّ رفض التراجع عن «انقدّم» — واحدٌ في الخدمة والاختبار.
SUBMITTED_LOCKED = "انقدّم لا يُتراجَع عنه"


def last_period_of_stream(periods, *, ends_on):
    """**آخرُ فترةٍ في سلسلة**: `(البداية, النهاية)` أو `None` — دالّةٌ نقيّة.

    التعريف: الفترةُ التي `period_end <= ends_on` **وتنتهي التي تليها بعد**
    `ends_on`. فالسلسلةُ الشهرية المقطوعة في 31 آذار آخرُها آذار، والمقطوعة في
    15 شباط آخرُها كانون الثاني — الفترةُ التي تحتوي تاريخَ الإيقاف ليست
    «منتهية» فلا تُحسب. والسلسلةُ متّصلةٌ ومحاذاة (`deadlines.periods_for`
    و`service_periods`)، فغيابُ التالي في قائمةٍ مقطوعةٍ يعني أنها الأخيرة.
    """
    last = None
    for index, (start, end) in enumerate(periods):
        if end > ends_on:
            break
        following = periods[index + 1] if index + 1 < len(periods) else None
        if following is None or following[1] > ends_on:
            last = (start, end)
    return last


def _last_periods_of_service(client_service, *, client=None, context=None) -> set[tuple]:
    """آخرُ فترةٍ في **كل سلسلة** (دورية الخدمة، ولكلِّ سطرٍ ثابت) للخدمة.

    تُقرأ من `_streams_for_service` نفسها التي يقرؤها المحرّك — فلا نسخةً ثانية
    من توليد الفترات. وتُرجع مجموعةً من `(البداية, النهاية)` لأن المقارنةَ
    بالفترة لا بمصدرها: سطران بدوريةٍ واحدةٍ فترتُهما واحدة.
    """
    ends_on = client_service.ends_on
    if ends_on is None:
        return set()
    client = client_service.client if client is None else client
    # سياقُ الطلب يُمرَّر من `refresh_office` (زبائنُه كلُّهم) وإلا بُني لزبونٍ واحد.
    context = context or calendar_context(client.tenant, [client])
    system = context.setting(client, TAX_SYSTEM_KEY)
    if not system:
        return set()
    streams = _streams_for_service(
        client_service,
        client_service.service.code,
        list(client_service.frequencies.all()),
        system=system,
        floor=max(client_service.starts_on, client_service.responsible_from),
        end=ends_on,
        context=context,
    )
    lasts: set[tuple] = set()
    for periods in streams.values():
        last = last_period_of_stream(
            [(start, end) for start, end, _cadence in periods], ends_on=ends_on,
        )
        if last is not None:
            lasts.add(last)
    return lasts


def _close_pending_last_periods(client_service) -> int:
    """كلُّ التزامٍ منتظرٍ لآخر فترةٍ ⇒ «مش لازم هالفترة» — **لا حذف**.

    الصفُّ يبقى بتاريخه ومن حُوِّل إليه، والحالةُ وحدها تتغيّر — فسؤالُ «لماذا لم
    نقدّم آذار؟» له جوابٌ في الشاشة بدل أن يختفي الصفُّ بصمت.
    """
    periods = _last_periods_of_service(client_service)
    if not periods:
        return 0
    condition = Q()
    for period_start, period_end in periods:
        condition |= Q(period_start=period_start, period_end=period_end)
    return client_service.obligations.filter(
        condition, status=OBLIGATION_STATUS_PENDING,
    ).update(
        status=OBLIGATION_STATUS_NOT_REQUIRED, updated_at=timezone.now(),
    )


def _obligation_defaults(
    tenant, client, *, task, result, origin, name, rule=None, custom_rule=None,
    event=None,
) -> dict:
    """حقولُ `Obligation` المشتقّة من نتيجة المحرّك — **موضعُها الوحيد**.

    يقرؤها التوليدُ الدوريّ والحدثُ معاً، فلا نسختان تفترقان عند أول حقلٍ يُضاف
    إلى الالتزام. و`tenant` يُمرَّر صريحاً: الزبونُ يُحمَّل بلا `tenant` في مسح
    التحديث، وقراءتُه من الصفّ استعلامٌ لكل زبون.
    """
    return {
        "tenant": tenant,
        "client": client,
        "task": task,
        "rule": rule,
        "custom_rule": custom_rule,
        "event": event,
        "origin": origin,
        "name": name,
        "period_start": result.period_start,
        "legal_date": result.legal_date,
        "official_date": result.official_date,
        "actual_deadline": result.actual_deadline,
        "internal_deadline": result.internal_deadline,
        "platform_official_date": result.platform_official_date,
        "estimated": result.estimated,
        "postponed": result.postponed,
        "warnings": list(result.warnings),
    }


def _refresh_client(client, *, tenant, day, end, context, skip):
    """زبونٌ واحد: يحفظ شغلاته والتزاماتِه وقائمةَ أوراقه — الثلاثةَ جديدةً.

    **القائمُ يُقرأ استعلامين لا بنداً بنداً**: شغلاتُ خدمات الزبون في قاموسٍ
    بمفتاح `(client_service, period_start, period_end)`، والتزاماتُها في مجموعة
    مفاتيح `(client_service, rule_code, period_end)`. فالكلفةُ لا تكبر بتاريخ
    الزبون: مكتبٌ بسنتين تاريخ لا يدفع آلافَ الاستعلامات في خيط الطلب. والبندُ
    الغائب وحده يُنشأ بـ`get_or_create` (حمايةً من تشغيلين متزامنين) ثم يُضاف إلى
    القاموس/المجموعة فوراً فلا يُقرأ مرّتين في المسحة نفسها.

    **وأوراقُ الفترة (#278) تُولَّد في المعاملة نفسها** بعد الالتزامات
    (`_generate_document_rows`): القائمةُ نتيجةُ الحفظ نفسِه، فلا مسارَ ثانٍ لها.

    معاملةُ النداء في `refresh_office` (واحدةٌ لكل زبون). و`skip` فتراتُ
    الخدمات التي رُفع عنها «آخر فترة علينا».
    """
    service_rows = client_services_of(client, context)
    if not service_rows:
        return 0, 0, 0
    floor = min(
        min(row.starts_on for row in service_rows),
        min(row.responsible_from for row in service_rows),
    )
    service_ids = [row.pk for row in service_rows]
    known_tasks = {
        (row.client_service_id, row.period_start, row.period_end): row
        for row in PeriodTask.objects.filter(client_service_id__in=service_ids)
    }
    known_obligations = set(
        Obligation.objects
        .filter(client_service_id__in=service_ids)
        .values_list("client_service_id", "rule_code", "period_end"),
    )
    created_tasks = 0
    created_obligations = 0
    for item in _deadline_items(client, floor=floor, end=end, context=context):
        result = item.result
        client_service = item.client_service
        # **ما حان وقتُه = فترةٌ انتهت قبل اليوم**: تقريرُ كانون الثاني يظهر في
        # 1 شباط لا في 31 كانون الثاني، والفترةُ التي تحتوي اليوم لم تنتهِ بعد.
        if result.period_end >= day:
            continue
        # زبونٌ منتهٍ: لا فترةَ تنتهي بعد تاريخ إنهائه — ما انقضى قبلها يبقى.
        if client.ended_on is not None and result.period_end > client.ended_on:
            continue
        if (result.period_start, result.period_end) in skip.get(client_service.pk, ()):
            continue
        task_key = (client_service.pk, result.period_start, result.period_end)
        task = known_tasks.get(task_key)
        if task is None:
            task, task_created = PeriodTask.objects.get_or_create(
                client_service=client_service,
                period_start=result.period_start,
                period_end=result.period_end,
                defaults={
                    "tenant": tenant,
                    "client": client,
                    "internal_deadline": result.internal_deadline,
                },
            )
            known_tasks[task_key] = task
            if task_created:
                created_tasks += 1
        obligation_key = (client_service.pk, item.code, result.period_end)
        if obligation_key in known_obligations:
            # **صفٌّ قائمٌ لا يُحدَّث**: تواريخُه ما رآه الموظف، وتصحيحُها تذكرة.
            continue
        _obligation, obligation_created = Obligation.objects.get_or_create(
            client_service=client_service,
            rule_code=item.code,
            period_end=result.period_end,
            defaults=_obligation_defaults(
                tenant, client,
                task=task,
                result=result,
                origin=item.origin,
                name=item.name,
                # الالتزامُ يشير إلى **نسخة اللائحة الفعلية** التي حُسب عليها،
                # فلا يصير يتيماً حين تُنشر نسخةُ سنةٍ أعلى. والتزامُ المكتب
                # يشير إلى قاعدته هو (`custom_rule`) ويبقى `rule` فارغاً.
                rule=item.rule,
                custom_rule=item.custom_rule,
            ),
        )
        known_obligations.add(obligation_key)
        if not obligation_created:
            continue
        created_obligations += 1
        # الموعدُ الداخليُّ للشغلة **أبكرُ** التزاماتها: ينخفض إن انضمّ أبكر،
        # ولا يتأخّر أبداً بعد أن رآه الموظف.
        if result.internal_deadline < task.internal_deadline:
            task.internal_deadline = result.internal_deadline
            task.save(update_fields=["internal_deadline"])
    created_documents = _generate_document_rows(
        client, tenant=tenant, service_rows=service_rows, end=end,
        context=context, skip=skip,
    )
    return created_tasks, created_obligations, created_documents


def _save_due_for_clients(tenant, clients, *, day, context) -> tuple[int, int, int]:
    """يحفظ المستحقَّ لكل زبونٍ في معاملته — `(شغلات, التزامات, أوراق)` جديدة.

    **موضعُ الحفظ الوحيد**: يقرؤه `refresh_office` لكل زبائن المكتب، ويقرؤه
    إنشاءُ قاعدة المكتب لزبائن خدمتها وحدهم (#277) — فلا مسارَ ثانٍ للتوليد.
    """
    end = day - timedelta(days=1)
    created_tasks = 0
    created_obligations = 0
    created_documents = 0
    for client in clients:
        skip = {
            row.pk: _last_periods_of_service(row, client=client, context=context)
            for row in client_services_of(client, context)
            if not row.last_period_ours and row.ends_on is not None
        }
        with transaction.atomic():
            tasks, obligations, documents = _refresh_client(
                client, tenant=tenant, day=day, end=end, context=context, skip=skip,
            )
        created_tasks += tasks
        created_obligations += obligations
        created_documents += documents
    return created_tasks, created_obligations, created_documents


def _clean_obligation_amount(value):
    """مبلغُ الالتزام: فارغٌ ⇒ `None` (مسح)، وسالبٌ أو أكثر من خانتين ⇒ رفض."""
    if value is None or value == "":
        return None
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError({"amount": "مبلغٌ غير صالح."}) from None
    if not amount.is_finite() or amount < 0:
        raise ValidationError({"amount": "المبلغ لا يكون سالباً."})
    if amount != amount.quantize(Decimal("0.01")):
        raise ValidationError({"amount": "المبلغ بخانتين عشريتين على الأكثر."})
    return amount


def _assert_not_submitted(obligation, field="status"):
    """«انقدّم» نهائيٌّ: أيُّ انتقالٍ منه مرفوض — والمبلغُ معه."""
    if obligation.status == OBLIGATION_STATUS_SUBMITTED:
        raise ValidationError({field: SUBMITTED_LOCKED})


def _assert_transition(obligation, allowed, message) -> None:
    """الانتقالُ من حالةٍ واحدةٍ مسموحة: الخروجُ من «انقدّم» برسالته، وغيرُه برسالةٍ تقول الطريق."""
    if obligation.status == OBLIGATION_STATUS_SUBMITTED:
        raise ValidationError({"status": SUBMITTED_LOCKED})
    if obligation.status not in allowed:
        raise ValidationError({"status": message})


def submit_obligation(obligation, *, actor, submitted_on=None, number="") -> Obligation:
    """«انقدّم»: من المنتظِر إلى المُقدَّم، بتاريخ التقديم ومَن قدّمه ورقمه.

    `submitted_on` افتراضُه اليوم، **ولا يكون في المستقبل** — تقديمٌ بتاريخٍ لم
    يأتِ بعد يكذب على السجلّ. والانتقالُ من **المنتظِر وحده**: «مش لازم هالفترة»
    تُرجَّع أوّلاً، و«انقدّم» نهائيٌّ (`SUBMITTED_LOCKED`).
    """
    _assert_transition(
        obligation,
        {OBLIGATION_STATUS_PENDING},
        "«مش لازم هالفترة» — رجّعها أوّلاً ثم قدّم.",
    )
    today = timezone.localdate()
    day = submitted_on or today
    if day > today:
        raise ValidationError({"submitted_on": "تاريخ التقديم لا يكون في المستقبل."})
    obligation.status = OBLIGATION_STATUS_SUBMITTED
    obligation.submitted_on = day
    obligation.submitted_by = actor if getattr(actor, "pk", None) else None
    obligation.submission_number = (number or "").strip()
    obligation.save(update_fields=[
        "status", "submitted_on", "submitted_by", "submission_number", "updated_at",
    ])
    # #287/٥: «انقدّم» يقفل فترةَ الدفتر — إن كان الإعدادُ مفعّلاً وثمّة دفتر.
    # استيرادٌ كسول: `client_books` يستورد هذه الوحدة، فالاستيرادُ أعلى الملفّ دورة.
    from accounting_office import client_books

    client_books.close_period_on_submit(obligation, actor=actor, day=day)
    return obligation


def mark_obligation_not_required(obligation, *, actor) -> Obligation:
    """«مش لازم هالفترة» — من المنتظِر وحده، وتُفتح بـ`reopen_obligation`.

    `actor` في التوقيع توحيداً مع `submit_obligation`: هذان الانتقالان لا يكتبان
    عموداً لمن فعلهما في هذه الشريحة (الحالةُ والتاريخُ يكفيان). والانتقالُ من
    **المنتظِر وحده**: ما عُلِّم سابقاً لا يُعلَّم ثانيةً، و«انقدّم» مرفوض.
    """
    _assert_transition(
        obligation,
        {OBLIGATION_STATUS_PENDING},
        "الالتزامُ معلَّمٌ «مش لازم هالفترة» — «رجّعها» تُعيده منتظراً.",
    )
    obligation.status = OBLIGATION_STATUS_NOT_REQUIRED
    obligation.submitted_on = None
    obligation.submitted_by = None
    obligation.submission_number = ""
    obligation.save(update_fields=[
        "status", "submitted_on", "submitted_by", "submission_number", "updated_at",
    ])
    return obligation


def reopen_obligation(obligation, *, actor) -> Obligation:
    """«رجّعها»: من «مش لازم هالفترة» وحدها إلى المنتظِر — **لا من «انقدّم»**."""
    _assert_transition(
        obligation,
        {OBLIGATION_STATUS_NOT_REQUIRED},
        "«رجّعها» لـ«مش لازم هالفترة» وحدها — والالتزام منتظرٌ أصلاً.",
    )
    obligation.status = OBLIGATION_STATUS_PENDING
    obligation.save(update_fields=["status", "updated_at"])
    return obligation


def set_obligation_amount(obligation, *, amount, direction) -> Obligation:
    """مبلغُ الالتزام واتجاهه — **يُقفل عند «انقدّم»**: ما قُدّم لا يُعاد تسعيره.

    `amount=None` (أو سلسلةٌ فارغة) يمسح المبلغَ والاتجاه معاً، وإلا فالاتجاه
    **مطلوب**: «عليه» أم «إله» — رقمٌ بلا اتجاهٍ لا يُقرأ في كشف.
    """
    _assert_not_submitted(obligation, field="amount")
    clean = _clean_obligation_amount(amount)
    if clean is None:
        obligation.amount = None
        obligation.direction = ""
    else:
        if direction not in dict(OBLIGATION_DIRECTION_CHOICES):
            raise ValidationError({
                "direction": "اتجاه المبلغ مطلوب: «عليه» أو «إله».",
            })
        obligation.amount = clean
        obligation.direction = direction
    obligation.save(update_fields=["amount", "direction", "updated_at"])
    return obligation


def set_obligation_client_paid(obligation, *, paid) -> Obligation:
    """«الزبون دفع» — **في كلّ الحالات**: الدفعُ خبرٌ عن الزبون لا عن التقديم."""
    obligation.client_paid = bool(paid)
    obligation.save(update_fields=["client_paid", "updated_at"])
    return obligation


#: #287/٤: إعدادُ «حساب المبلغ من الدفتر» — فعّالاً يُتاح الحساب، وكلُّ حسابٍ يُخزَّن.
OBLIGATION_FROM_BOOK_KEY = "obligation_amount_from_book"


def _client_book_for(obligation):
    """دفترُ زبون الالتزام — أو 400 برسالته: لا دفترَ فلا حسابَ من لا شيء."""
    from accounting_office.models import ClientBook

    book = ClientBook.objects.filter(client=obligation.client).first()
    if book is None:
        raise ValidationError({
            "client": "لا دفترَ لهذا الزبون — لا مبلغَ يُحسب من دفترٍ غير موجود.",
        })
    return book


def compute_obligation_amount(obligation, *, actor=None, day=None):
    """**المبلغُ المحسوبُ من الدفتر**: ض.ق.م = مبيعات − مدخلاتٍ معترفاً بها.

    ثلاثةُ شروطٍ قبله: الإعدادُ مفعّلٌ للزبون، وله دفتر، والالتزام لم يُقدَّم
    («انقدّم» نهائيٌّ كما في المبلغ اليدويّ). والنتيجةُ تُحفظ في `computed_amount`
    **ولا تلمس `amount`**: التأكيدُ فعلٌ ثانٍ صريح (`confirm_obligation_amount`)،
    فالفرقُ بين ما قاله الدفترُ وما قُدِّم فعلاً يبقى مقروءاً.

    وتُعيد `(الالتزام، تفصيلَ الحساب)` — التفصيلُ يراه الموظف فيؤكّد أو يعدّل:
    تأكيدُ رقمٍ لم يُقرأ تفصيلُه ليس تأكيداً.

    و`المدخلاتُ المعترف بها` تُقرأ من `book_reports.vat_from_book` — لا حسابٌ
    ثانٍ هنا: تقريرُ ض.ق.م ومبلغُ الالتزام يجب أن يقولا الرقمَ نفسه.
    """
    from accounting_office import book_reports

    if not resolve_setting(
        obligation.tenant, OBLIGATION_FROM_BOOK_KEY, client=obligation.client,
    ):
        raise ValidationError({
            "amount": (
                "«حساب مبلغ الالتزام من الدفتر» غير مفعّل لهذا الزبون — "
                "فعّله من إعدادات المكتب، أو اكتب المبلغ يدوياً."
            ),
        })
    _assert_not_submitted(obligation, field="amount")
    book = _client_book_for(obligation)
    computed = book_reports.vat_from_book(
        book,
        period_start=obligation.period_start,
        period_end=obligation.period_end,
    )
    obligation.computed_amount = Decimal(computed["vat_due"])
    obligation.save(update_fields=["computed_amount", "updated_at"])
    return obligation, computed


def confirm_obligation_amount(obligation, *, actor=None) -> Obligation:
    """**تأكيدُ الموظف**: المحسوبُ يصير المبلغَ المعدَّل — والاثنان يبقيان.

    الاتجاهُ من إشارة المحسوب: موجبٌ «عليه» وسالبٌ «إله» (كإشعار الدفع)، والصفرُ
    يُقبل مبلغاً صفرياً بلا اتجاه — التزامٌ صفريٌّ نتيجةٌ صحيحة، لا فراغ.
    """
    _assert_not_submitted(obligation, field="amount")
    if obligation.computed_amount is None:
        raise ValidationError({
            "amount": "لا مبلغَ محسوباً بعد — احسبه من الدفتر أوّلاً.",
        })
    amount = obligation.computed_amount
    obligation.amount = abs(amount)
    if amount > 0:
        obligation.direction = OBLIGATION_DIRECTION_DUE
    elif amount < 0:
        obligation.direction = OBLIGATION_DIRECTION_REFUND
    else:
        obligation.direction = ""
    obligation.save(update_fields=["amount", "direction", "updated_at"])
    return obligation


def close_prior_obligations(client, *, before, actor) -> int:
    """«هدول انقدّموا قبل ما يجي علينا» — تُسكِت المنتظِرَ الذي سبق تاريخاً.

    كلُّ التزامٍ **منتظر** فترتُه تنتهي قبل `before` يصير مُقدَّماً مع
    `prior_to_office=True`، **بلا تاريخ تقديمٍ ولا رقم**: لم يُقدَّم من المكتب
    بل وجدناه مقدَّماً. وما ليس منتظراً (أُرسل أو «مش لازم») لا يُمسّ.
    """
    if before is None:
        raise ValidationError({"before": "تاريخ الحدّ مطلوب."})
    # قاعدةُ `submit_obligation` نفسها: تاريخٌ لم يأتِ بعد لا يُغلق شيئاً.
    if before > timezone.localdate():
        raise ValidationError({"before": "تاريخ «قبل» لا يكون في المستقبل."})
    return client.obligations.filter(
        status=OBLIGATION_STATUS_PENDING, period_end__lt=before,
    ).update(
        status=OBLIGATION_STATUS_SUBMITTED,
        prior_to_office=True,
        submitted_on=None,
        submitted_by=actor if getattr(actor, "pk", None) else None,
        updated_at=timezone.now(),
    )


def assign_task(task, *, assignee) -> PeriodTask:
    """تحويلُ شغلةٍ لعضوٍ آخر — أو `None` للعودة إلى وراثة مسؤول الزبون.

    `assignee` عضوٌ في **نفس المكتب** (`is_tenant_member`)، وإلا كانت الشغلةُ
    تُحال إلى موظّفٍ لا يراه أحد. والوراثةُ لا تحتاج كتابةً، فالـ`None` يمسح
    التحويل ويُعيد القاعدة.
    """
    if assignee is not None and not is_tenant_member(
        task.tenant_id, getattr(assignee, "pk", None),
    ):
        raise ValidationError({
            "assignee": "الموظف المحوَّل إليه الشغلة ليس عضواً في هذا المكتب.",
        })
    task.assignee = assignee
    task.save(update_fields=["assignee"])
    return task


def obligation_direction_choices() -> list[dict]:
    """اتجاهُ المبلغ — **تسمياتُه من الخادم وحده**، فلا جدولَ في الشاشة."""
    return [
        {"value": value, "label": label}
        for value, label in OBLIGATION_DIRECTION_CHOICES
    ]


def _badge_keys(obligation, day, *, task=None) -> list[str]:
    """مفتاحُ الشارة الواحدة المشتقّة — **من الحالة واليوم، ولا عمودَ لها**.

    **درجتان لا واحدة (#276)، والأولوية محسومة:**

    - **أحمر `late`**: منتظرٌ و`due_date < day` — الموعدُ الساري (مع التمديد
      الإلكترونيّ، ومع التمديد اليدويّ إن وُجد #277) تجاوز ولم يُقدَّم.
    - **أصفر `late_internal`**: منتظرٌ و`internal_deadline` لشغلتِه قبل اليوم،
      وليس أحمر — الموعدُ الداخليُّ هو ما يراه الموظف قبل الرسميّ.
    - **`near`**: منتظرٌ وموعدُه الساريّ من اليوم إلى ستة أيامٍ بعده، ودونهما.

    وشارةٌ **واحدةٌ على الأكثر** لكل صفّ: الأحمرُ يسبق الأصفر، والأصفرُ يسبق
    «قريب» — فصفٌّ تجاوز داخليُّه لا يقول «قريب هالأسبوع» أيضاً. والمُقدَّمُ
    والمُستثنى بلا شارة: ما انتهى أمرُه لا يُنبَّه عليه.
    """
    if obligation.status != OBLIGATION_STATUS_PENDING:
        return []
    due = obligation.due_date
    if due < day:
        return [OBLIGATION_BADGE_LATE]
    task = obligation.task if task is None else task
    if task.internal_deadline < day:
        return [OBLIGATION_BADGE_LATE_INTERNAL]
    if 0 <= (due - day).days <= NEAR_WINDOW_DAYS:
        return [OBLIGATION_BADGE_NEAR]
    return []


def _badge_payloads(obligation, day, *, keys=None, task=None) -> list[dict]:
    """شاراتُ السطر — و`keys` يُمرَّر حين حُسبت مرّةً في الحمولة (لا تُعاد)."""
    return [
        {"key": key, "label": OBLIGATION_BADGE_LABELS[key]}
        for key in (_badge_keys(obligation, day, task=task) if keys is None else keys)
    ]


def _assignee_payload(assignee):
    if assignee is None:
        return None
    return {"id": assignee.pk, "name": user_display_name(assignee)}


def _obligation_row(
    obligation, *, day, client, task, masked, badge_keys=None, docs=None,
) -> dict:
    """سطرُ التزامٍ — **الزبونُ والشغلةُ يُمرَّران محمَّلين** (لا استعلامَ لكل صفّ).

    **و«ناقصه أوراق» (#278) شارةٌ إضافية**: تُضاف إلى مفاتيح التأخير المحسوبة ولا
    تُزاحمها — `docs` يمرّرها المنادي محسوبةً لصفوف الطلب كلها (استعلامان)،
    ونداءُ الصفّ الواحد يحسبها لنفسه (`obligation_row`). و`badge_keys` مفاتيحُ
    التأخير التي حسبها المنادي مرّةً في مسحته فلا تُعاد للصفّ.
    """
    amount = None if obligation.amount is None else f"{obligation.amount:.2f}"
    # #287/٤: المحسوبُ من الدفتر يُعرض إلى جانب المعدَّل — مفتاحُ مبلغٍ مسجَّل
    # فيمرّ بالقناع، وصفرُه `"0.00"` لا `None`: «حُسب فكان صفراً» خبرٌ آخر عن
    # «لم يُحسب بعد».
    computed = (
        None if obligation.computed_amount is None
        else f"{obligation.computed_amount:.2f}"
    )
    keys = list(
        _badge_keys(obligation, day, task=task) if badge_keys is None else badge_keys,
    )
    if (docs or {}).get("missing") and OBLIGATION_BADGE_MISSING_DOCS not in keys:
        keys.append(OBLIGATION_BADGE_MISSING_DOCS)
    # الشكلُ المنشور `{"received", "required"}` وحده — و`missing` قرارُ شارةٍ
    # داخليّ لا يُرسَل، فالواجهةُ تقرأ العدّاد ولا تعيد الحكم.
    docs_payload = (
        None if docs is None
        else {
            "received": docs.get("received", 0),
            "required": docs.get("required", 0),
        }
    )
    row = {
        "id": obligation.pk,
        "client": {"id": client.pk, "name": client.name},
        "task": {
            "id": task.pk,
            "internal_deadline": task.internal_deadline.isoformat(),
            "assignee": _assignee_payload(task.effective_assignee),
        },
        "name": obligation.name,
        "rule_code": obligation.rule_code,
        "origin": obligation.origin,
        "origin_label": OBLIGATION_ORIGIN_LABELS.get(obligation.origin, ""),
        "period_label": deadlines.period_label(
            obligation.period_start, obligation.period_end,
        ),
        "official_date": obligation.official_date.isoformat(),
        "actual_deadline": obligation.actual_deadline.isoformat(),
        "internal_deadline": obligation.internal_deadline.isoformat(),
        # #277: الموعدُ الساري (الممدَّد أو الفعليّ) وتاريخُ المنصة حين اختلف.
        "due_date": obligation.due_date.isoformat(),
        "extended_to": (
            None if obligation.extended_to is None
            else obligation.extended_to.isoformat()
        ),
        "extension_note": obligation.extension_note,
        "platform_official_date": (
            None if obligation.platform_official_date is None
            else obligation.platform_official_date.isoformat()
        ),
        "estimated": obligation.estimated,
        "warnings": list(obligation.warnings or []),
        "badges": _badge_payloads(obligation, day, keys=keys, task=task),
        # #278: `وصل n / م` — `null` حين لا صفَّ ورقةٍ محسوباً لهذا الالتزام.
        "docs": docs_payload,
        "amount": amount,
        "computed_amount": computed,
        "direction": obligation.direction,
        "direction_label": OBLIGATION_DIRECTION_LABELS.get(obligation.direction, ""),
        "client_paid": obligation.client_paid,
        "status": obligation.status,
        "status_label": OBLIGATION_STATUS_LABELS.get(obligation.status, ""),
    }
    return mask_amounts(row, OBLIGATION_AMOUNT_KEYS) if masked else row


def obligation_row(obligation, *, day, masked=False) -> dict:
    """سطرُ التزامٍ واحد — بردٍّ من فعلٍ بعد حفظه، أو لنداءٍ داخليّ.

    **والمبلغُ يمرّ بالقناع**: `amount` مفتاحُ مبلغٍ مسجَّل، ومن لا يملك رؤية
    المبالغ يصله `None` وتعرض الشاشة «—». وتقدّمُ الأوراق يُحسب لهذا الصفّ وحده.
    """
    return _obligation_row(
        obligation,
        day=day,
        client=obligation.client,
        task=obligation.task,
        masked=masked,
        docs=document_progress(obligation.tenant, [obligation]).get(obligation.pk),
    )


def task_row(task, *, obligations=None) -> dict:
    """سطرُ شغلةٍ — باسِم خدمتها (شغلتا «كانون الثاني» لق.م وللرواتب لا تُميَّزان
    بغيره) وموعدها الداخليّ ومسؤولها الفعليّ. والعلاقةُ تُحمَّل في الاستعلام."""
    row = {
        "id": task.pk,
        "service": {
            "id": task.client_service.service_id,
            "name": task.client_service.service.name,
        },
        "period_start": task.period_start.isoformat(),
        "period_end": task.period_end.isoformat(),
        "period_label": deadlines.period_label(task.period_start, task.period_end),
        "internal_deadline": task.internal_deadline.isoformat(),
        "assignee": _assignee_payload(task.effective_assignee),
    }
    if obligations is not None:
        row["obligations"] = obligations
    return row


def _visible_pending_obligations(tenant, user):
    """الميلُ المنتظِرُ الذي يراه العضو — **قراءةٌ واحدة لا تكبر بعدد الصفوف**.

    الزبائنُ من `visible_clients` وحدها، والعلاقاتُ المطلوبة للصفّ كلِّه
    select_related: الزبونُ ومسؤولُه (للمسؤول الفعليّ)، والشغلةُ ومن حُوِّلت له.
    """
    return (
        Obligation.objects
        .filter(
            client__in=visible_clients(tenant, user).values("pk"),
            status=OBLIGATION_STATUS_PENDING,
        )
        .select_related(
            "client__responsible",
            "task",
            "task__assignee",
            "task__client__responsible",
        )
        .order_by(
            # #277: الترتيبُ بالموعد الساري — الممدَّدُ إلى أيار لا يتصدّر صفَّ
            # اليوم على أنه متأخّر.
            Coalesce("extended_to", "actual_deadline"),
            "internal_deadline",
            "client__name",
        )
    )


def _in_near_window(obligation, day) -> bool:
    """هل يقع الموعدُ الساري في نافذة «قريب هالأسبوع»؟ — **مستقلٌّ عن الشارة**.

    عدّادُ `week` وفلترُه يُحسبان بهذا الشرط وحده: صفٌّ صفرتُه «متأخّر داخليّ»
    وموعدُه الفعليُّ داخل النافذة يُعدّ ويظهر تحت `week` — فالشارةُ واحدةٌ
    بالأولوية، والنافذةُ سؤالٌ آخر («ماذا يستحقّ هذا الأسبوع؟»). ولولا ذلك لصار
    «قريب» مستحيلاً للربعيّ (7 أيامٍ داخليّة) والسنويّ (30).

    والموعدُ الساري (`due_date`) هو المقصود: تمديدٌ إلى ما بعد الأسبوع يُخرج
    الصفَّ من النافذة (#277).
    """
    return 0 <= (obligation.due_date - day).days <= NEAR_WINDOW_DAYS


def _effective_assignee_id(obligation):
    """معرّفُ المسؤول الفعليّ للصفّ — بلا استعلامٍ إضافيّ (المسؤولُ محمَّل)."""
    assignee = obligation.task.assignee or obligation.client.responsible
    return getattr(assignee, "pk", None)


def client_obligations_payload(client, *, user, day) -> dict:
    """تبويبُ «الالتزامات والشغلات»: شغلاتُ الزبون **الأحدثَ فترةً أولاً**.

    كلُّ شغلةٍ بموعدها الداخليّ ومسؤولها الفعليّ وبكلِّ التزاماتها **في كلّ
    الحالات** (لا المنتظِرة وحدها: الملفُّ يعرض ما انقدّم وما استُثني أيضاً).
    والمبلغُ يمرّ بالقناع مرّةً واحدةً للحمولة، وتقدّمُ الأوراق يُحسب للزبون
    باستعلامين (#278).
    """
    masked = user is not None and not can_see_amounts(client.tenant, user)
    tasks = list(
        client.tasks
        .select_related("assignee", "client__responsible", "client_service__service")
        .prefetch_related("obligations"),
    )
    obligations = [row for task in tasks for row in task.obligations.all()]
    progress = document_progress(client.tenant, obligations)
    return {
        "client": {"id": client.pk, "name": client.name},
        "day": day.isoformat(),
        "tasks": [
            task_row(task, obligations=[
                _obligation_row(
                    obligation, day=day, client=client, task=task, masked=masked,
                    docs=progress.get(obligation.pk),
                )
                for obligation in task.obligations.all()
            ])
            for task in tasks
        ],
        "direction_choices": obligation_direction_choices(),
    }
