"""اجتماعات المتقدّمين (212-S1): النوافذ الزمنية والحضور والدعوات وتسجيل الحضور."""
import datetime

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.fields import DateTimeField

from core.date_ranges import filter_local_date_range

from ..models import (
    ApplicantMeeting,
    ApplicantMeetingAttendee,
    JobApplicant,
)
from .foundation import logger

# ==============================================================================
# 212-S1: اجتماعاتُ المتقدّمين — القواعدُ هنا لا في الشاشة
# ==============================================================================


#: مُحوِّلُ الوقت الوحيدُ في هذه المجموعة — مُسلسِلُ DRF نفسُه الذي يقرأ به
#: بقيّةُ المستودع حقولَ الوقت، فالصيغُ المقبولةُ واحدةٌ في كلّ باب.
_MEETING_DATETIME_FIELD = DateTimeField()


def _as_meeting_datetime(value, field):
    """نصُّ الشبكة إلى `datetime` — **قبل** أيّ مقارنة.

    ما يصل من `request.data` نصٌّ، وما يُقرأ من الصفّ `datetime`. ومقارنةُ
    الاثنين (`end <= start` وأحدُهما نصٌّ جاء من العميل والآخرُ حقلٌ من القاعدة
    عند تعديلِ طرفٍ واحد) ترفع `TypeError` فيردّ الخادمُ خمسمئةً على طلبٍ
    مشوّهٍ مكانُه أربعمئة. ومقارنةُ نصَّين تكذب أصلاً: `+03:00` و`Z` يرتّبان
    حرفيّاً لا زمنيّاً.
    """
    if value is None or value == "":
        raise ValidationError({field: "بدايةُ الاجتماع ونهايتُه مطلوبتان."})
    if isinstance(value, datetime.datetime):
        return value
    try:
        return _MEETING_DATETIME_FIELD.to_internal_value(value)
    except ValidationError:
        raise ValidationError({field: "صيغةُ التاريخ والوقت غير مفهومة."})


def _clean_meeting_window(start, end):
    """نافذةُ الاجتماع — تُفحص هنا وعلى القاعدة معاً.

    القيدُ في `Meta.constraints` يحمي الكتابةَ المباشرة، وهذا الفحصُ يحوّل
    الانتهاكَ إلى ٤٠٠ بنصٍّ عربيّ بدل `IntegrityError` بخمسمئة.
    """
    start = _as_meeting_datetime(start, "start")
    end = _as_meeting_datetime(end, "end")
    # باللحظة لا بالساعة الحائطيّة: الطرفان إذا وصلا معاً في الطلب يعودان من
    # `DateTimeField` بنفس `tzinfo` (`Asia/Hebron`) فيقارن بايثون الحائطَ
    # ويتجاهل `fold` — فالساعةُ المتكرّرة (01:00–02:00 ليلة 2026-10-24) كانت
    # ترفض نافذةً صحيحةً، وتمرّر مقلوباً حتى يصدّه قيدُ القاعدة بخمسمئة.
    if end.timestamp() <= start.timestamp():
        raise ValidationError({"end": "نهايةُ الاجتماع يجب أن تكون بعد بدايته."})
    return start, end


@transaction.atomic
def create_applicant_meeting(*, actor, title, start, end, location="", agenda="", notes=""):
    """جدولةُ اجتماعٍ مع متقدّمين — بلا حاضرين، يُضافون بعدها."""
    title = (title or "").strip()
    if not title:
        raise ValidationError({"title": "عنوانُ الاجتماع مطلوب."})
    start, end = _clean_meeting_window(start, end)
    meeting = ApplicantMeeting.objects.create(
        title=title,
        agenda=(agenda or "").strip(),
        start=start,
        end=end,
        location=(location or "").strip(),
        notes=(notes or "").strip(),
        created_by=actor if getattr(actor, "is_authenticated", False) else None,
    )
    logger.info("applicant_meeting_created meeting=%s by=%s", meeting.pk, getattr(actor, "pk", None))
    return meeting


@transaction.atomic
def update_applicant_meeting(*, meeting, **fields):
    """تعديلُ اجتماعٍ — الحقولُ المرسَلةُ وحدَها تُكتب.

    ‏`None` تعني «لم يُرسَل» لا «امسحه»: نصٌّ يُمحى بإرسال `""` صراحةً، وهو
    الفرقُ الذي يمنع مسحَ جدول الأعمال كلَّما عُدّل الوقتُ وحدَه.
    """
    dirty = []
    for name in ("title", "agenda", "location", "notes"):
        value = fields.get(name)
        if value is None:
            continue
        value = str(value).strip()
        if name == "title" and not value:
            raise ValidationError({"title": "عنوانُ الاجتماع مطلوب."})
        setattr(meeting, name, value)
        dirty.append(name)
    start = fields.get("start") or meeting.start
    end = fields.get("end") or meeting.end
    if fields.get("start") or fields.get("end"):
        meeting.start, meeting.end = _clean_meeting_window(start, end)
        dirty += ["start", "end"]
    status_value = fields.get("status")
    if status_value:
        if status_value not in ApplicantMeeting.Status.values:
            raise ValidationError({"status": "حالةُ اجتماعٍ غيرُ معروفة."})
        meeting.status = status_value
        dirty.append("status")
    if dirty:
        meeting.save(update_fields=[*dict.fromkeys(dirty), "updated_at"])
    return meeting


@transaction.atomic
def add_meeting_attendee(*, meeting, applicant_id=None, guest_name=""):
    """إضافةُ حاضرٍ — متقدّمٌ من الرابط **أو** اسمٌ حرّ، لا الاثنان ولا لا شيء."""
    guest_name = (guest_name or "").strip()
    if bool(applicant_id) == bool(guest_name):
        raise ValidationError(
            {"applicant": "اختر متقدّماً من القائمة أو اكتب اسماً حرّاً — واحداً منهما لا كليهما."}
        )

    applicant = None
    if applicant_id:
        applicant = JobApplicant.objects.filter(pk=applicant_id).first()
        if applicant is None:
            raise ValidationError({"applicant": "لا متقدّمَ بهذا المعرّف."})
        # **لحظةَ الإضافة وحدَها**: من وُظِّف بعد الاجتماع يبقى في سجلّه
        # التاريخيّ، والفحصُ الرجعيُّ يمحو تاريخاً وقع فعلاً.
        if applicant.status == JobApplicant.Status.HIRED:
            raise ValidationError(
                {"applicant": "هذه الاجتماعاتُ لمن لم يُوظَّف بعد — وهذا المتقدّمُ صار موظّفاً."}
            )

    duplicate = ApplicantMeetingAttendee.objects.filter(meeting=meeting)
    duplicate = (
        duplicate.filter(applicant=applicant)
        if applicant is not None
        else duplicate.filter(applicant__isnull=True, guest_name=guest_name)
    )
    if duplicate.exists():
        raise ValidationError({"applicant": "هذا الشخصُ مُضافٌ إلى الاجتماع سلفاً."})

    try:
        # ‏**الفحصُ أعلاه يسابق نفسَه**: طلبان متزامنان يعبران `exists()` كلاهما
        # قبل أن يكتب أيٌّ منهما، فيصير للشخص الواحد صفّان في الاجتماع الواحد —
        # أي ملاحظتان متنافستان عليه. والقيدُ في القاعدة يمسك الثانيَ الآن،
        # و`IntegrityError` عارياً يخرج للمستخدم **خمسمئة** على طلبٍ مشروعٍ خسر
        # السباق. والحراسةُ البايثونيّةُ تبقى: هي مصدرُ الرسالة العربيّة
        # المفهومة، والقيدُ مصدرُ الضمان — والرسالةُ واحدةٌ في المسارين.
        #
        # ولا نقطةَ حفظٍ إضافيّةً هنا: `@transaction.atomic` أعلى الدالّة هي
        # نقطةُ الحفظ، فالخروجُ بـ`ValidationError` يرتدّ إليها وتبقى معاملةُ
        # المستدعي صالحةً للكتابة.
        return ApplicantMeetingAttendee.objects.create(
            meeting=meeting,
            applicant=applicant,
            guest_name="" if applicant else guest_name,
        )
    except IntegrityError:
        raise ValidationError({"applicant": "هذا الشخصُ مُضافٌ إلى الاجتماع سلفاً."})


#: نافذةُ مصفوفةِ الحضور الافتراضيّة، وسقفُها (#213-ج).
#:
#: الافتراضُ «ستّون يوماً مضت وثلاثون آتية»: دفترُ التوظيف ينشط حول اليوم —
#: المقابلاتُ الماضيةُ هي التي تُقيَّم، والمجدولةُ هي التي تُحضَّر. وشهرٌ تقويميٌّ
#: واحدٌ كان سيشطر مرشَّحاً قُوبل آخرَ الشهر الماضي وأوّلَ هذا.
#:
#: والسقفُ ليس تجميلاً: المصفوفةُ حاصلُ ضربِ صفوفٍ في أعمدة، فنافذةٌ بلا حدٍّ
#: تعني حمولةً تكبر تربيعيّاً مع عمر المنصّة في طلبٍ واحد.
ATTENDANCE_MATRIX_DEFAULT_PAST_DAYS = 60
ATTENDANCE_MATRIX_DEFAULT_FUTURE_DAYS = 30
ATTENDANCE_MATRIX_MAX_SPAN_DAYS = 366


def build_applicant_attendance_matrix(*, date_from=None, date_to=None) -> dict:
    """صفٌّ لكلّ شخصٍ وعمودٌ لكلّ اجتماع — «نظرةً واحدةً على حضور كلِّ واحد» (#213-ج).

    طلبُ المالك: جدولٌ يُقرأ مرّةً واحدةً فيُعرَف منه انتظامُ كلِّ مرشَّح، ومن كلِّ
    خليّةٍ يُفتَح اجتماعُها ومن كلِّ صفٍّ يُفتَح ملفُّ صاحبه. فالحمولةُ تحمل
    **المعرّفات** التي يحتاجها ذلك الضغط (`meeting` في كلّ خليّة و`applicant` في
    كلّ صفّ) لا الأسماءَ وحدَها.

    **هويّةُ الصفّ `identity_key` لا الاسمُ المعروض**: العمودُ المولَّد في
    `ApplicantMeetingAttendee` (‏`a:<pk>` للمتقدّم و`g:<اسم>` للضيف) هو نفسُه الذي
    تفرض عليه القاعدةُ فرادةَ الحاضر في الاجتماع. والتجميعُ على الاسم كان سيدمج
    متقدّمَين متشابهَي الاسم في صفٍّ واحد — أي نسبةَ حضورِ رجلٍ تُقرأ لآخر.

    **واستعلامان لا استعلامٌ لكلّ صفّ**: الاجتماعاتُ في النافذة، وحاضروها كلُّهم
    بجلبٍ واحد. الجدولُ كلُّه — عشرةُ اجتماعاتٍ في ثلاثين مرشَّحاً — يُقرأ كما
    يُقرأ اجتماعٌ واحد.

    ومن لم يُدعَ إلى اجتماعٍ **لا خليّةَ له فيه**: «لم يُدعَ» ليست «لم يحضر»،
    وخلطُهما يحسب غياباً على من لم يُطلَب حضورُه أصلاً.
    """
    today = timezone.localdate()
    if date_from is None:
        date_from = today - datetime.timedelta(days=ATTENDANCE_MATRIX_DEFAULT_PAST_DAYS)
    if date_to is None:
        date_to = today + datetime.timedelta(days=ATTENDANCE_MATRIX_DEFAULT_FUTURE_DAYS)
    if date_from > date_to:
        raise ValidationError({"from": "بدايةُ النافذة بعد نهايتها."})
    if (date_to - date_from).days > ATTENDANCE_MATRIX_MAX_SPAN_DAYS:
        raise ValidationError({
            "from": f"النافذةُ أطولُ من {ATTENDANCE_MATRIX_MAX_SPAN_DAYS} يوماً — حدّدها أضيق.",
        })

    # النافذةُ عبر `filter_local_date_range` لا `start__date__range`: الثاني
    # يترجَم إلى `CONVERT_TZ` وجداولُ المناطق فارغةٌ في نشرِنا فيعود **صفرُ
    # صفوفٍ بصمت** (الحكايةُ كاملةً في رأس `core/date_ranges.py`).
    meetings = list(
        filter_local_date_range(
            ApplicantMeeting.objects.all(), "start", date_from, date_to,
        ).order_by("start", "id")
    )
    meeting_ids = [meeting.pk for meeting in meetings]

    rows_by_identity: dict[str, dict] = {}
    attendees = (
        ApplicantMeetingAttendee.objects
        .filter(meeting_id__in=meeting_ids)
        .select_related("applicant")
        .order_by("id")
    )
    for attendee in attendees:
        row = rows_by_identity.get(attendee.identity_key)
        if row is None:
            row = rows_by_identity[attendee.identity_key] = {
                "identity_key": attendee.identity_key,
                # `applicant` هو ما يُفتَح به ملفُّ الشخص، و`null` للضيف الحرّ:
                # لا ملفَّ له، فالواجهةُ تعرض اسمَه بلا رابطٍ ميّت.
                "applicant": attendee.applicant_id,
                "name": attendee.display_name,
                # الرمزُ ونصُّه معاً كسائر `*_display` في هذه الحمولة: الشبكةُ
                # عربيّةٌ، ورمزٌ بلا نصِّه يدفع الشاشةَ إلى قاموسٍ ثانٍ يتخلّف
                # عن `choices` أوّلَ ما تُضاف حالة.
                "applicant_status": getattr(attendee.applicant, "status", "") or "",
                "applicant_status_display": (
                    attendee.applicant.get_status_display() if attendee.applicant_id else ""
                ),
                "attended": 0,
                "absent": 0,
                "invited": 0,
                "total": 0,
                "cells": {},
            }
        row["cells"][str(attendee.meeting_id)] = {
            "attendee": attendee.pk,
            "meeting": attendee.meeting_id,
            "status": attendee.status,
            "status_display": attendee.get_status_display(),
            "note": attendee.note,
        }
        row["total"] += 1
        if attendee.status == ApplicantMeetingAttendee.Status.ATTENDED:
            row["attended"] += 1
        elif attendee.status == ApplicantMeetingAttendee.Status.ABSENT:
            row["absent"] += 1
        else:
            row["invited"] += 1

    rows = sorted(rows_by_identity.values(), key=lambda row: (row["name"], row["identity_key"]))

    return {
        "from": date_from.isoformat(),
        "to": date_to.isoformat(),
        "meetings": [
            {
                "id": meeting.pk,
                "title": meeting.title,
                "start": meeting.start,
                "end": meeting.end,
                "status": meeting.status,
                "status_display": meeting.get_status_display(),
                "location": meeting.location,
            }
            for meeting in meetings
        ],
        "rows": rows,
    }


@transaction.atomic
def record_meeting_attendee(*, attendee, status=None, note=None):
    """تسجيلُ الحضور والملاحظة — الفعلُ الذي من أجله بُني الجدول."""
    dirty = []
    if status is not None:
        if status not in ApplicantMeetingAttendee.Status.values:
            raise ValidationError({"status": "حالةُ حضورٍ غيرُ معروفة."})
        attendee.status = status
        dirty.append("status")
    if note is not None:
        attendee.note = str(note).strip()
        dirty.append("note")
    if dirty:
        attendee.save(update_fields=[*dirty, "updated_at"])
    return attendee
