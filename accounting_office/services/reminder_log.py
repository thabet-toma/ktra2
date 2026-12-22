"""سجلّ التذكيرات: أفعال الإرسال والتنحية والتأجيل والتصحيح وصفوف السجلّ."""
from datetime import date
from typing import Any
from uuid import uuid4

from django.core.exceptions import ValidationError

from accounting_office import deadlines
from accounting_office.models import (
    DOCUMENT_STATUS_PARTIAL,
    DOCUMENT_STATUS_REQUIRED,
    REMINDER_CHANNEL_LABELS,
    REMINDER_CHANNEL_WHATSAPP,
    REMINDER_COUNTED_KINDS,
    REMINDER_DOCUMENTS,
    REMINDER_KIND_DISMISSED,
    REMINDER_KIND_LABELS,
    REMINDER_KIND_MANUAL,
    REMINDER_KIND_SENT,
    REMINDER_KIND_UNDO,
    REMINDER_MANUAL_CHANNELS,
    REMINDER_TYPE_LABELS,
    ClientBookReport,
    ClientContact,
    Contact,
    DocumentChecklistItem,
    ReminderLog,
    ReminderPostpone,
)

from .foundation import (
    visible_clients,
    user_display_name,
    _fee_invoices_module,
)
from .reminder_texts import _assert_reminder_type
from .reminders import _reminder_contacts

# ── الأفعال: الإرسال والتنحية والتأجيل والتصحيح (#280/D4، D5، D9) ────────────
class ReminderClientNotVisible(ValidationError):
    """زبونٌ لا يراه هذا العضو — والـview يترجمها **404** لا 400.

    القاعدةُ القائمة منذ #272: 403 يثبت وجودَ الزبون، و404 لا يثبت شيئاً. وهذا
    الصنفُ يُميّز «غير موجودٍ لك» عن «حمولةٌ فاسدة» (400) داخل الخدمة نفسها،
    فتبقى الصلاحيةُ والرؤيةُ قرارَ طبقةٍ واحدة.
    """


def _visible_client_or_raise(tenant, user, client_id):
    """زبونٌ يراه هذا العضو — وإلا `ReminderClientNotVisible` (404 في الـview)."""
    try:
        pk = int(client_id)
    except (TypeError, ValueError):
        raise ValidationError({"client_id": "معرّفُ زبونٍ غير صالح."}) from None
    client = (
        visible_clients(tenant, user)
        .filter(pk=pk)
        .select_related("responsible")
        .first()
    )
    if client is None:
        raise ReminderClientNotVisible({"client_id": "الزبون غير موجود."})
    return client


def _clean_reminder_items(tenant, user, items) -> list[dict]:
    """بنودُ فعلٍ واحد: زبونٌ مرئيٌّ، ونوعٌ معروفٌ، وفترةٌ **كاملةُ الطرفين**.

    و`period_end` **مطلوبةٌ لا مستنتَجة**: مفتاحُ العدّ `(period_start, period_end)`
    لأن القائمةَ السنوية تبدأ في 1 يناير كالشهرية، واستنتاجُ النهاية عند غيابها
    يخلط أوراقَ السنة بأوراق كانون الثاني ويكتب في السجلّ فترةً غيرَ التي أُرسلت.
    ورسالةُ «جاهز للإرسال» تحمل المفتاحين، فالشاشةُ لا تحتاج تخميناً.
    """
    if not isinstance(items, (list, tuple)) or not items:
        raise ValidationError({"items": "اختر بنداً واحداً على الأقل."})
    clean = []
    for raw in items:
        if not isinstance(raw, dict):
            raise ValidationError({"items": "كلُّ بندٍ قاموس."})
        reminder_type = _assert_reminder_type(raw.get("reminder_type"))
        client = _visible_client_or_raise(tenant, user, raw.get("client_id"))
        if not raw.get("period_end"):
            raise ValidationError({
                "period_end": "نهايةُ الفترة مطلوبةٌ مع بدايتها — التاريخان معاً مفتاحُ التذكير.",
            })
        period_start = _reminder_period_date(raw.get("period_start"), "period_start")
        period_end = _reminder_period_date(raw.get("period_end"), "period_end")
        clean.append({
            "client": client,
            "reminder_type": reminder_type,
            "period_start": period_start,
            "period_end": period_end,
            "client_book_report_id": _reminder_book_report_id(
                tenant, client, reminder_type, period_start, period_end,
                raw.get("client_book_report_id"),
            ),
        })
    return clean


def _reminder_book_report_id(
    tenant, client, reminder_type, period_start, period_end, raw,
):
    """رقمُ تقرير الدفتر على **بند رابطٍ** (#288/هـ) — `None` لما ليس برابط.

    الرقمُ هو ما يفصل عدّادَ الرابط عن عدّاد «الأوراق الناقصة» على المفتاح
    نفسِه (`reminder_row_report_id`)، فلا يُقبل **ثقةً بالطلب**: يجب أن يكون
    تقريراً من **هذا المكتب** لـ**هذا الزبون** على **هذه الفترة**، وبند نوعِه
    `documents`. وإلا رقمٌ لتقريرٍ غريب يُخفي بنداً لا يخصّه أو يُظهر آخر.
    """
    if raw is None or raw == "":
        return None
    invalid = ValidationError({
        "client_book_report_id": "ليس هذا تقريراً لهذا الزبون على هذه الفترة.",
    })
    if isinstance(raw, bool):
        raise invalid
    try:
        report_id = int(raw)
    except (TypeError, ValueError):
        raise invalid from None
    if reminder_type != REMINDER_DOCUMENTS or not ClientBookReport.objects.filter(
        tenant=tenant,
        pk=report_id,
        client_book__client=client,
        period_from=period_start,
        period_to=period_end,
    ).exists():
        raise invalid
    return report_id


def _reminder_period_date(raw, field):
    if isinstance(raw, date):
        return raw
    try:
        return date.fromisoformat(str(raw))
    except (TypeError, ValueError):
        raise ValidationError({field: "تاريخٌ مطلوبٌ بالصيغة YYYY-MM-DD."}) from None


def _reminder_contact_of_tenant(tenant, contact_id) -> Contact:
    contact = Contact.objects.filter(tenant=tenant, pk=contact_id).first()
    if contact is None:
        raise ValidationError({"contact_id": "هذه الجهة ليست من جهات هذا المكتب."})
    return contact


def _reminder_missing_metadata(items) -> dict[tuple[int, Any, Any], dict]:
    """أكوادُ الأوراق الناقصة وأسماؤها وقت الإرسال — **استعلامٌ واحد** لكل البنود.

    لقطةٌ لا حساباً لاحقاً: ما كان ناقصاً حين أُرسل يُقرأ بعد سنة كما كان، ولو
    وصلت الورقةُ غداً.
    """
    wanted = {(item["client"].pk, item["period_start"], item["period_end"]) for item in items}
    rows = (
        DocumentChecklistItem.objects
        .filter(
            client_id__in={client_id for client_id, _start, _end in wanted},
            status__in=(DOCUMENT_STATUS_REQUIRED, DOCUMENT_STATUS_PARTIAL),
        )
        .order_by("item_code")
        .values_list("client_id", "period_start", "period_end", "item_code", "name")
    )
    meta: dict[tuple[int, Any, Any], dict] = {
        key: {"codes": [], "names": []} for key in wanted
    }
    for client_id, period_start, period_end, code, name in rows:
        bucket = meta.get((client_id, period_start, period_end))
        if bucket is None:
            continue
        bucket["codes"].append(code)
        bucket["names"].append(name)
    return meta


def _write_reminder_logs(
    *, tenant, actor, items, kind, channel, body, reason="",
):
    """صفوفُ السجلّ دفعةً واحدة — **المسارُ الوحيد** لكتابة `ReminderLog`.

    **والعائدُ استعلامٌ يُعاد قراءتُه بمعرّف الدفعة** (`batch`) لا ما أرجعه
    `bulk_create`: MySQL لا يُسنِد المفاتيحَ بعده، فالجوابُ كان يخرج بـ`id: null`
    فلا تستطيع الشاشةُ التراجعَ — وSQLite يُسنِدها فيُخفي العيب. قراءةٌ واحدة.

    **وكلُّ بندٍ يحمل `contact` مستلِمَه**: الإرسالُ يعطي جهةً واحدة للرسالة كلّها،
    والتنحيةُ تُحلّ لكل بندٍ مستلِمَه قبل النداء — فالمسارُ واحدٌ لا نسختان،
    والدفعةُ واحدةٌ مهما بلغ عددُ البنود.

    ولا `update` ولا `delete` هنا ولا في الـAPI: الصفُّ يُكتب مرّةً ويبقى،
    والتصحيحُ صفٌّ جديد يشير إليه.
    """
    meta_by_key = _reminder_missing_metadata(items)
    batch = uuid4()
    rows = []
    for item in items:
        contact = item.get("contact")
        meta = meta_by_key.get(
            (item["client"].pk, item["period_start"], item["period_end"]),
            {"codes": [], "names": []},
        )
        # بندُ رابط التقرير يحمل رقمَه ولا يدّعي أوراقاً ناقصةً: صفُّه يخصّ ورقةً
        # تُسلَّم لا أوراقاً تُنتظر، ورقمُه هو ما يعدّه مولّدُه (`reminder_row_report_id`).
        report_id = item.get("client_book_report_id")
        subject = {
            "document_item_codes": [] if report_id else meta["codes"],
            "document_item_names": [] if report_id else meta["names"],
        }
        if report_id:
            subject["client_book_report_id"] = report_id
        rows.append(ReminderLog(
            tenant=tenant,
            client=item["client"],
            contact=contact,
            recipient_name="" if contact is None else contact.name,
            recipient_phone="" if contact is None else contact.phone,
            reminder_type=item["reminder_type"],
            kind=kind,
            channel=channel,
            body=body,
            period_start=item["period_start"],
            period_end=item["period_end"],
            subject=subject,
            reason=reason,
            created_by=actor,
            batch=batch,
        ))
    ReminderLog.objects.bulk_create(rows)
    return (
        ReminderLog.objects
        .filter(tenant=tenant, batch=batch)
        .select_related("client", "created_by")
        .order_by("id")
    )


def _assert_contact_serves_items(contact, items) -> None:
    """الجهةُ المستلِمة مربوطةٌ بكلّ زبونٍ في الرسالة — وإلا فهي رسالةٌ لغير أهلها.

    **واستعلامٌ واحد**: زبائنُ الرسالة تُقرأ مرّةً ثم تُقارَن، فلا استعلامَ لكل
    بندٍ في رسالةٍ مجمَّعة.
    """
    client_ids = [item["client"].pk for item in items]
    linked = set(
        ClientContact.objects
        .filter(contact=contact, client_id__in=client_ids)
        .values_list("client_id", flat=True),
    )
    for item in items:
        if item["client"].pk not in linked:
            raise ValidationError({
                "contact_id": (
                    f"الجهة {contact.name} غير مربوطةٍ بالزبون "
                    f"{item['client'].name}."
                ),
            })


def mark_reminders_sent(tenant, *, user, contact_id, body, items, channel=""):
    """«انبعثت»: صفُّ `sent` لكل بندٍ بالنصّ نفسه — والواتسابُ قناتُه الوحيدة."""
    clean_channel = (channel or "").strip() or REMINDER_CHANNEL_WHATSAPP
    if clean_channel != REMINDER_CHANNEL_WHATSAPP:
        raise ValidationError({
            "channel": "«انبعثت» إرسالٌ بالواتساب وحده — وما عداه «كلّمناه».",
        })
    clean_body = (body or "").strip()
    if not clean_body:
        # السجلُّ إلحاقيٌّ لا يُمحى: صفُّ `sent` بلا نصٍّ لا يُصحَّح إلا بصفٍّ آخر.
        raise ValidationError({"body": "نصُّ الرسالة المُرسَلة مطلوب."})
    clean_items = _clean_reminder_items(tenant, user, items)
    contact = _reminder_contact_of_tenant(tenant, contact_id)
    _assert_contact_serves_items(contact, clean_items)
    return _write_reminder_logs(
        tenant=tenant,
        actor=user,
        items=[dict(item, contact=contact) for item in clean_items],
        kind=REMINDER_KIND_SENT,
        channel=clean_channel,
        body=clean_body,
    )


def mark_reminders_manual(tenant, *, user, contact_id, body, channel, items):
    """«كلّمناه»: هاتفٌ أو زيارة — والواتسابُ ليس «كلّمناه»."""
    if channel not in REMINDER_MANUAL_CHANNELS:
        raise ValidationError({
            "channel": "قناةُ التواصل اليدويّ: تلفون أو بالزيارة.",
        })
    clean_items = _clean_reminder_items(tenant, user, items)
    contact = _reminder_contact_of_tenant(tenant, contact_id)
    _assert_contact_serves_items(contact, clean_items)
    return _write_reminder_logs(
        tenant=tenant,
        actor=user,
        items=[dict(item, contact=contact) for item in clean_items],
        kind=REMINDER_KIND_MANUAL,
        channel=channel,
        body=(body or "").strip(),
    )


def dismiss_reminders(tenant, *, user, items, reason=""):
    """«شيل لهذه المرة»: يُعيد المؤقّت ولا يُعدّ في الحدّ الأقصى.

    والمستلِمُ يُحلّ هنا بالقاعدة نفسها التي تحلّه في القائمة (`_reminder_contacts`):
    التنحيةُ قرارُ مكتبٍ لا رسالة، فلا يُطلب معرّفُ جهةٍ من الشاشة. **والكتابةُ
    دفعةٌ واحدة**: كلُّ بندٍ يحمل مستلِمَه، فيبقى استعلامُ البيانات الوصفية و
    `bulk_create` واحدين مهما بلغ عددُ البنود.
    """
    clean_items = _clean_reminder_items(tenant, user, items)
    clients = [item["client"] for item in clean_items]
    contacts = _reminder_contacts(
        tenant, clients, {item["reminder_type"] for item in clean_items},
    )
    return _write_reminder_logs(
        tenant=tenant,
        actor=user,
        items=[
            dict(item, contact=contacts.get((item["client"].pk, item["reminder_type"])))
            for item in clean_items
        ],
        kind=REMINDER_KIND_DISMISSED,
        channel="",
        body="",
        reason=(reason or "").strip(),
    )


def postpone_reminder(
    tenant, *, user, day, client_id, reminder_type, until=None, reason="",
):
    """«أجّل التذكير لتاريخ…» — صفٌّ جديد، و`until=None` يمسح التأجيل."""
    _assert_reminder_type(reminder_type)
    client = _visible_client_or_raise(tenant, user, client_id)
    if until is not None:
        until = _reminder_period_date(until, "until")
        if until <= day:
            raise ValidationError({
                "until": "تاريخُ التأجيل يجب أن يكون بعد اليوم.",
            })
    return ReminderPostpone.objects.create(
        tenant=tenant,
        client=client,
        reminder_type=reminder_type,
        until=until,
        reason=(reason or "").strip(),
        created_by=user,
    )


def undo_reminder_log(row, *, actor):
    """«ما انبعتت» — صفُّ `undo` جديدٌ يشير إلى ما يُبطله، ولا يُبطل تصحيحاً.

    والصفُّ الأصلِيُّ يبقى: العدُّ يستثني المُبطَل، والسطرُ يبقى أثراً. وإبطالُ
    `undo` بمثابة إبطالٍ لإبطال — يُرفَض صراحةً حتى لا يدور السجلُّ في حلقة.
    """
    if row.kind not in REMINDER_COUNTED_KINDS:
        raise ValidationError({
            "row": "لا يُبطَل إلا تذكيرٌ أُرسل أو كلّمناه — هذا الصفُّ ليس إرسالاً.",
        })
    if ReminderLog.objects.filter(reverts=row).exists():
        raise ValidationError({"row": "هذا الصفُّ أُبطل مرّةً — لا يُبطل مرّتين."})
    return ReminderLog.objects.create(
        tenant=row.tenant,
        client=row.client,
        contact=row.contact,
        recipient_name=row.recipient_name,
        recipient_phone=row.recipient_phone,
        reminder_type=row.reminder_type,
        kind=REMINDER_KIND_UNDO,
        channel="",
        body="",
        period_start=row.period_start,
        period_end=row.period_end,
        subject=dict(row.subject or {}),
        reverts=row,
        created_by=actor,
    )


def reminder_log_row(row, *, masked) -> dict:
    """سطرُ السجلّ كما تعرضه شاشةُ الزبون — بالمسمّيات لا بالمفاتيح.

    **و`masked` مطلوبةٌ بلا قيمةٍ افتراضية** (#282fix2/١): `body` يحفظ نصَّ الرسالة
    كما أُرسل، وفيه رابطُ الورقة العامّ (`/s/<token>`) الذي يفتحها بكل مبالغها بلا
    دخول — فمن لا يملك `office.amounts.view` لا يقرؤه. نداءٌ جديدٌ ينسى القناعَ
    يسقط عند الاستدعاء لا يُسرِّب بصمت. والمبلغُ في نصّ الرسالة نفسه يبقى
    (الاستثناءُ المقصود في أعلى الملف)؛ الرابطُ وحده يُحذف.
    """
    return {
        "id": row.pk,
        "client": {"id": row.client_id, "name": row.client.name},
        "contact_id": row.contact_id,
        "recipient_name": row.recipient_name,
        "recipient_phone": row.recipient_phone,
        "reminder_type": row.reminder_type,
        "reminder_type_label": REMINDER_TYPE_LABELS.get(row.reminder_type, ""),
        "kind": row.kind,
        "kind_label": REMINDER_KIND_LABELS.get(row.kind, ""),
        "channel": row.channel,
        "channel_label": REMINDER_CHANNEL_LABELS.get(row.channel, ""),
        "body": _fee_invoices_module().strip_public_links(row.body) if masked else row.body,
        "period_start": None if row.period_start is None else row.period_start.isoformat(),
        "period_end": None if row.period_end is None else row.period_end.isoformat(),
        "period_label": (
            "" if row.period_start is None or row.period_end is None
            else deadlines.period_label(row.period_start, row.period_end)
        ),
        "subject": dict(row.subject or {}),
        "reason": row.reason,
        "reverts_id": row.reverts_id,
        "created_by": (
            None if row.created_by_id is None
            else {"id": row.created_by_id, "name": user_display_name(row.created_by)}
        ),
        "created_at": row.created_at.isoformat(),
    }


def visible_reminder_logs(tenant, user):
    """**مصدر رؤية السجلّ الوحيد**: صفوفُ زبائن يراهم هذا العضو.

    ولا فلترةَ بغيره في أيّ نقطة: سطرُ سجلٍّ لزبونٍ لا يراه العضو **404**،
    وسطرٌ لا يمرّ من هنا لا يُقرأ ولا يُبطَل.
    """
    return (
        ReminderLog.objects
        .filter(
            tenant=tenant,
            client__in=visible_clients(tenant, user).values("pk"),
        )
        .select_related("client", "created_by")
    )


def reminder_log_payload(tenant, *, user, limit=100) -> dict:
    """سجلُّ المكتب كما يراه هذا العضو — الأحدثُ أوّلاً وبسقفٍ معلَن."""
    from accounting_office import fees

    masked = fees.amounts_masked(tenant, user)
    rows = visible_reminder_logs(tenant, user)[:limit]
    return {
        "rows": [reminder_log_row(row, masked=masked) for row in rows],
        "limit": limit,
    }


def client_reminder_log_payload(client, *, user, limit=100) -> dict:
    """سجلُّ زبونٍ واحدٍ لتبويب ملفّه — الأحدثُ أوّلاً.

    الرؤيةُ مسؤوليةُ الـview (`get_object` عبر `visible_clients`)، والقائمةُ
    مقيَّدةٌ بالزبون نفسه لا بكلّ ما يراه العضو. **و`user` مطلوبٌ** ليُحسب القناعُ
    مرّةً (`fees.amounts_masked`) ويُمرَّر إلى كلّ سطر (#282fix2/١).
    """
    from accounting_office import fees

    masked = fees.amounts_masked(client.tenant, user)
    rows = (
        ReminderLog.objects
        .filter(tenant=client.tenant, client=client)
        .select_related("client", "created_by")
        .order_by("-created_at", "-id")[:limit]
    )
    return {
        "client": {"id": client.pk, "name": client.name},
        "rows": [reminder_log_row(row, masked=masked) for row in rows],
        "limit": limit,
    }


def reminder_postpone_row(row) -> dict:
    """تأجيلٌ كما يُعاد لصاحبه بعد كتابته — الشاشةُ تستبدل حالتها به."""
    return {
        "id": row.pk,
        "client_id": row.client_id,
        "reminder_type": row.reminder_type,
        "reminder_type_label": REMINDER_TYPE_LABELS.get(row.reminder_type, ""),
        "until": None if row.until is None else row.until.isoformat(),
        "reason": row.reason,
        "created_at": row.created_at.isoformat(),
    }


def office_holiday_row(row) -> dict:
    return {
        "id": row.pk,
        "date": row.date.isoformat(),
        "name": row.name,
    }
