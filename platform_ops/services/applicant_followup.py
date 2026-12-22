"""متابعة المتقدّم (#215): التتبّع والتبليغات والردود والدعوات."""
import datetime
import hashlib
import secrets

from django.contrib.auth.models import User
from django.core import signing
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from ..models import (
    ApplicantMeeting,
    JobApplicant,
    JobApplicantInvitation,
    JobApplicantUpdate,
    JobPosting,
    PlatformEmployee,
)
from .foundation import (
    InvitationGone,
    TrackingSessionExpired,
    ApplicantReplyClosed,
)

# ==============================================================================
# التذكرة #215: صفحةُ متابعةِ المتقدّم — دفترُ التحديثات والبابُ العامّ
# ==============================================================================


class TrackingDenied(Exception):
    """رقمُ التتبّع أو الهاتفُ لا يطابق — **سببٌ واحدٌ معلَنٌ لكلّ الأسباب**.

    التمييزُ بين «رمزٌ غيرُ موجود» و«رمزٌ صحيحٌ بهاتفٍ خاطئ» يحوّل الصفحةَ إلى
    عرّافٍ يؤكّد وجودَ الرموز لمن يجرّبها — ورابطُ الإعلان منشورٌ على فيسبوك
    عمداً (#214-أ) فالرمزُ هو الحارسُ الوحيد. لذلك استثناءٌ واحدٌ بنصٍّ واحد.
    """


#: نصُّ الرفض الموحَّد. مصدرٌ واحدٌ كي لا يتباعد نصّان فيصيرا فرقاً يُقرأ.
TRACKING_DENIED_DETAIL = "رقمُ التتبّع أو رقمُ الهاتف غير صحيح."

#: بعد هذا العدد من المحاولات الفاشلة على **الرمز نفسِه** يُغلق البابُ — ساعةً في
#: القصد (`TRACKING_FAILURE_WINDOW_SECONDS`)، وأقصرَ في الإنتاج (انظر أدناه).
#: الخانقُ على عنوان الشبكة لا يكفي وحدَه: مهاجمٌ يعرف رمزاً صحيحاً ويجرّب
#: الهواتفَ من ألف عنوانٍ لا يبلغ حدَّ أيٍّ منها. والعدّادُ على الرمز يوقفه.
#:
#: **وهو مطبٌّ لا سور، ويُقال صراحةً:** يسكن الذاكرةَ المؤقّتة، والإنتاجُ بلا
#: `REDIS_URL` — فـ`CACHES` هناك `ResilientFileBasedCache` (`core/settings.py`):
#: - `add` ثمّ `incr` في `_record_tracking_failure` **ليسا ذرّيَّين** بين عمّال
#:   gunicorn: `incr` في هذه الخلفية قراءةٌ ثمّ كتابة، ففشلان متزامنان قد يُعدّان
#:   واحداً (العدّادُ يَنقص لا يزيد).
#: - وأخطاءُ نظام الملفات تُبتلَع: قراءةٌ متعثّرةٌ تُعَدّ «لا فشلَ»، وتعثّرُها داخل
#:   `incr` يرفع `ValueError` فيُعيد فرعُ الالتقاط العدّادَ إلى ١.
#: - و`incr` هنا يكتب بمهلة الكاش الافتراضيّة (`TIMEOUT` = 300) لا بـ
#:   `TRACKING_FAILURE_WINDOW_SECONDS`: فالإغلاقُ فعلياً نحوُ خمس دقائق بعد آخر
#:   فشلٍ محسوب، لا ساعة.
#: ما يبقى بعده: الهاتفُ عاملاً ثانياً (الضمانُ الحقيقيّ)، وخانقُ النقطة على عنوان
#: الشبكة (`platform_ops_track` — 30/ساعة لكلّ `REMOTE_ADDR`، وهو في الكاش نفسِه).
#: يضيّق نافذةَ التخمين ولا يغلقها، فلا يُبنى عليه أكثرُ من ذلك.
TRACKING_FAILURE_LIMIT = 10
TRACKING_FAILURE_WINDOW_SECONDS = 3600

#: عمرُ جلسة المتابعة. قصيرٌ عمداً: الصفحةُ تُفتَح على هاتفٍ قد يُترَك مفتوحاً.
TRACKING_SESSION_MAX_AGE = 30 * 60
TRACKING_SESSION_SALT = "platform_ops.careers.track"

#: سقفُ نصّ الرسالة الواحدة — يطابق ما يعلنه المُسلسِل.
APPLICANT_MESSAGE_MAX_LENGTH = 4000

#: نصُّ الحالة **كما يقرؤه المتقدّم**، لا كما يقرؤها فريقُ التوظيف.
#: مصدرٌ واحدٌ هنا لا قاموسٌ ثانٍ في الواجهة (قاعدةُ «النصُّ يخرج مع رمزه»).
#: و«مرفوض» تُكتب له بصيغةٍ لا تُهين: الحقيقةُ نفسُها بلا كلمةٍ تبقى على شاشته.
APPLICANT_PUBLIC_STATUS_LABELS = {
    JobApplicant.Status.NEW: "تمّ استلامُ طلبك",
    JobApplicant.Status.SCREENING: "طلبُك قيدَ الفرز",
    JobApplicant.Status.INTERVIEW: "طلبُك في مرحلة المقابلات",
    JobApplicant.Status.OFFERED: "قُدّم لك عرضُ عمل",
    JobApplicant.Status.HIRED: "تمّ قبولُك — أهلاً بك",
    JobApplicant.Status.REJECTED: "لم يقع الاختيارُ على ملفّك هذه المرّة",
}

#: طلبٌ أُغلق: يُقرأ للأبد ولا يُكتب فيه. وإلّا صار صندوقَ بريدٍ لمئات
#: المرفوضين لا يقرؤه أحد — وبابٌ مفتوحٌ لا يُجاب أسوأُ من بابٍ مغلقٍ بوضوح.
APPLICANT_REPLY_CLOSED_STATUSES = {
    JobApplicant.Status.HIRED,
    JobApplicant.Status.REJECTED,
}

#: أرقامٌ عربيّةٌ وفارسيّةٌ إلى لاتينيّة. المتقدّمُ يكتب هاتفَه بلوحة مفاتيحه
#: العربيّة فيصل «٠٧٩…» ولا يطابق «079…» أبداً وهو الرقمُ نفسُه.
_EASTERN_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def applicant_public_status_label(status: str) -> str:
    """نصُّ الحالة للمتقدّم، وإلّا فنصُّ `choices` كما هو."""
    key = (status or "").strip()
    if key in APPLICANT_PUBLIC_STATUS_LABELS:
        return APPLICANT_PUBLIC_STATUS_LABELS[key]
    return dict(JobApplicant.Status.choices).get(key, key)


def normalize_tracking_code(value) -> str:
    """رقمُ التتبّع كما يُخزَّن: حروفٌ وأرقامٌ بحالةٍ كبيرة.

    يُقرأ من ورقةٍ أو رسالة، فيصل بمسافاتٍ أو شرطاتٍ أو بحروفٍ صغيرة.
    """
    raw = str(value or "").translate(_EASTERN_DIGITS)
    return "".join(ch for ch in raw if ch.isalnum()).upper()


def normalize_phone_digits(value) -> str:
    """أرقامُ الهاتف وحدَها — بلا مسافةٍ ولا شرطةٍ ولا `+`."""
    raw = str(value or "").translate(_EASTERN_DIGITS)
    return "".join(ch for ch in raw if ch in "0123456789")


def phones_match(entered, stored) -> bool:
    """هل الرقمان رقمٌ واحد؟ مقارنةٌ على آخر تسع خاناتٍ حين يكفيان.

    «+962791234567» و«0791234567» رقمٌ واحدٌ يكتبه صاحبُه بالشكلين، ومطابقةٌ
    حرفيّةٌ ترفض صاحبَ الطلب نفسَه. وتسعٌ لا خمسٌ: الأقصرُ يجمع أرقاماً مختلفة.
    """
    entered_digits = normalize_phone_digits(entered)
    stored_digits = normalize_phone_digits(stored)
    if not entered_digits or not stored_digits:
        return False
    span = min(9, len(entered_digits), len(stored_digits))
    if span < 9:
        return secrets.compare_digest(entered_digits, stored_digits)
    return secrets.compare_digest(entered_digits[-span:], stored_digits[-span:])


def _tracking_failure_key(code: str) -> str:
    return f"platform_ops:careers:track_fail:{code}"


def _record_tracking_failure(code: str) -> None:
    """عدّادُ فشلٍ على الرمز. الذاكرةُ المؤقّتةُ تكفي: القفلُ ساعةٌ لا سجلٌّ دائم."""
    key = _tracking_failure_key(code)
    try:
        cache.add(key, 0, TRACKING_FAILURE_WINDOW_SECONDS)
        cache.incr(key)
    except ValueError:
        # المفتاحُ انتهى بين `add` و`incr` — محاولةٌ واحدةٌ ضاعت من العدّاد
        # ولا أثرَ لها على الصحّة.
        cache.set(key, 1, TRACKING_FAILURE_WINDOW_SECONDS)


def resolve_applicant_tracking(*, job_token: str, reference_code, phone) -> JobApplicant:
    """المتقدّمُ صاحبُ هذا الرمز على هذه الوظيفة، بعد إثبات الهاتف.

    يرفع `TrackingDenied` **لكلّ** سببٍ: رمزٌ فارغ، رمزٌ معدوم، رمزٌ من وظيفةٍ
    أخرى، هاتفٌ مخالف، أو عدّادُ فشلٍ بلغ حدَّه. لا يميّز المستدعي بينها.
    """
    code = normalize_tracking_code(reference_code)
    if not code:
        raise TrackingDenied(TRACKING_DENIED_DETAIL)

    failures = cache.get(_tracking_failure_key(code)) or 0
    if failures >= TRACKING_FAILURE_LIMIT:
        raise TrackingDenied(TRACKING_DENIED_DETAIL)

    applicant = (
        JobApplicant.objects.select_related("job")
        .filter(reference_code=code, job__token=(job_token or "").strip())
        .first()
    )
    if applicant is None or not phones_match(phone, applicant.phone):
        _record_tracking_failure(code)
        raise TrackingDenied(TRACKING_DENIED_DETAIL)
    return applicant


def issue_tracking_session(applicant: JobApplicant) -> str:
    """جلسةُ متابعةٍ موقَّعةٌ قصيرةُ العمر — **بلا صفٍّ في القاعدة**.

    الرمزُ المهشَّرُ في جدولٍ هو نمطُ `docshare` و`DailyRatingToken`، وهما
    رابطان يُرسَلان ويُبطَلان. وهذه جلسةُ نصفِ ساعةٍ تُولَد بعد إثباتِ عاملين،
    فجدولٌ لها صفوفٌ تتراكم بلا قارئٍ وعمليّةُ كنسٍ لا تحرس شيئاً.
    """
    return signing.dumps({"applicant": applicant.pk}, salt=TRACKING_SESSION_SALT)


def resolve_tracking_session(session: str) -> JobApplicant:
    """المتقدّمُ صاحبُ الجلسة، أو `TrackingSessionExpired` إن انتهت أو عُبث بها."""
    try:
        payload = signing.loads(
            str(session or ""),
            salt=TRACKING_SESSION_SALT,
            max_age=TRACKING_SESSION_MAX_AGE,
        )
    except signing.BadSignature:
        raise TrackingSessionExpired("انتهت الجلسة. أدخل رقمك مرّةً أخرى.")
    applicant = (
        JobApplicant.objects.select_related("job")
        .filter(pk=payload.get("applicant")).first()
    )
    if applicant is None:
        raise TrackingSessionExpired("انتهت الجلسة. أدخل رقمك مرّةً أخرى.")
    return applicant


def record_applicant_status_update(
    *,
    applicant: JobApplicant,
    from_status: str,
    to_status: str,
    actor=None,
) -> JobApplicantUpdate:
    """صفُّ مرحلةٍ في دفتر المتقدّم — يُكتب مع الانتقال لا بعده."""
    return JobApplicantUpdate.objects.create(
        applicant=applicant,
        kind=JobApplicantUpdate.Kind.STATUS,
        author_kind=JobApplicantUpdate.AuthorKind.SYSTEM,
        body=applicant_public_status_label(to_status),
        from_status=(from_status or "").strip(),
        to_status=(to_status or "").strip(),
        author=actor if getattr(actor, "pk", None) else None,
        is_public=True,
    )


#: سقفُ المستقبِلين في الإرسالة الواحدة. فعلٌ لا رجعةَ فيه على مئاتِ الناس
#: يستحقّ حدّاً: خطأٌ في اختيار الوظيفة أو الحالة يصير مئةَ رسالةٍ لا تُسحَب.
BROADCAST_MAX_RECIPIENTS = 500


def _clean_notice_payload(body: str, link: str, phone: str) -> tuple[str, str, str]:
    """قواعدُ الرسالة في موضعٍ واحد — الفرديّةُ والجماعيّةُ تقرآنها معاً.

    نسخةٌ ثانيةٌ من هذه الشروط تعني أنّ أحدَ البابين سيقبل غداً ما يرفضه الآخر.
    """
    clean_body = (body or "").strip()
    if not clean_body:
        raise ValidationError({"body": "نصُّ الرسالة إلزامي."})
    if len(clean_body) > APPLICANT_MESSAGE_MAX_LENGTH:
        raise ValidationError(
            {"body": f"نصُّ الرسالة أطول من {APPLICANT_MESSAGE_MAX_LENGTH} حرف."}
        )
    clean_link = (link or "").strip()[:500]
    if clean_link and not clean_link.lower().startswith(("http://", "https://")):
        # ‏`URLField` يرفض `javascript:` — لكنّ `objects.create()` و`bulk_create`
        # **لا يشغّلان مدقّقات الحقول أصلاً**، فالقيدُ المعلَن على العمود لا
        # يحرس شيئاً هنا. والقيمةُ تُصيَّر `href` في صفحةٍ عامّة.
        raise ValidationError({"link": "الرابط يجب أن يبدأ بـ http:// أو https://"})
    return clean_body, clean_link, (phone or "").strip()[:40]


def publish_applicant_notice(
    *,
    applicant: JobApplicant,
    body: str,
    link: str = "",
    phone: str = "",
    actor=None,
    is_public: bool = True,
) -> JobApplicantUpdate:
    """رسالةٌ من فريق التوظيف إلى المتقدّم، ويُعلَّم ردُّه مقروءاً بها.

    الردُّ يُقرأ بالردّ: من كتب جواباً فقد قرأ السؤال، وزرُّ «علّم كمقروء»
    منفصلاً زرٌّ يُنسى فيبقى العدّادُ يصرخ على لا شيء.
    """
    clean_body, clean_link, clean_phone = _clean_notice_payload(body, link, phone)
    update = JobApplicantUpdate.objects.create(
        applicant=applicant,
        kind=JobApplicantUpdate.Kind.NOTICE,
        author_kind=JobApplicantUpdate.AuthorKind.TEAM,
        body=clean_body,
        link=clean_link,
        phone=clean_phone,
        author=actor if getattr(actor, "pk", None) else None,
        is_public=bool(is_public),
    )
    mark_applicant_replies_read(applicant=applicant)
    return update


@transaction.atomic
def broadcast_applicant_notice(
    *,
    job: JobPosting,
    body: str,
    statuses=None,
    link: str = "",
    phone: str = "",
    actor=None,
    include_closed: bool = False,
) -> int:
    """رسالةٌ واحدةٌ إلى كلّ متقدّمٍ يطابق الاختيار — ويعيد عددَ من وصلته.

    **صفٌّ لكلّ شخصٍ لا صفٌّ مشترك:** يبقى دفترُ كلٍّ منهم دفترَه، فيردّ عليها
    وحدَه، وتُحذَف نسخةُ واحدٍ بلا مسّ الباقين. والمشتركُ كان سيحتاج جدولَ ربطٍ
    وحالةَ قراءةٍ لكلّ طرفٍ — أي هذا الجدولَ نفسَه بخطوةٍ زائدة.

    **والمغلقةُ تُستثنى افتراضاً:** «تأجّلت المقابلات» تصل مرفوضاً جرحاً بلا
    سبب. و`include_closed` يشملها لمن أرادها صراحةً (إعلانُ نتيجةٍ نهائيّة مثلاً).

    **ولا يُعلَّم شيءٌ مقروءاً هنا** خلافاً لأختها الفرديّة: تلك جوابٌ على سؤالٍ
    بعينه فقراءتُه مؤكّدة، وهذه إعلانٌ عامّ — وتعليمُها يبتلع ردودَ مئةِ شخصٍ
    لم يقرأها أحد.
    """
    clean_body, clean_link, clean_phone = _clean_notice_payload(body, link, phone)

    rows = JobApplicant.objects.filter(job=job)
    if statuses:
        declared = {value for value, _ in JobApplicant.Status.choices}
        wanted = {str(value).strip() for value in statuses if str(value).strip()}
        unknown = wanted - declared
        if unknown:
            raise ValidationError({"statuses": f"حالةٌ غير معروفة: {', '.join(sorted(unknown))}"})
        rows = rows.filter(status__in=wanted)
    if not include_closed:
        rows = rows.exclude(status__in=APPLICANT_REPLY_CLOSED_STATUSES)

    applicant_ids = list(rows.values_list("pk", flat=True))
    if not applicant_ids:
        raise ValidationError({"detail": "لا يوجد متقدّمٌ يطابق هذا الاختيار."})
    if len(applicant_ids) > BROADCAST_MAX_RECIPIENTS:
        raise ValidationError(
            {"detail": f"الحدُّ الأقصى {BROADCAST_MAX_RECIPIENTS} متقدّماً في الإرسالة الواحدة."}
        )

    author = actor if getattr(actor, "pk", None) else None
    JobApplicantUpdate.objects.bulk_create(
        [
            JobApplicantUpdate(
                applicant_id=applicant_id,
                kind=JobApplicantUpdate.Kind.NOTICE,
                author_kind=JobApplicantUpdate.AuthorKind.TEAM,
                body=clean_body,
                link=clean_link,
                phone=clean_phone,
                author=author,
                is_public=True,
            )
            for applicant_id in applicant_ids
        ]
    )
    return len(applicant_ids)


def record_applicant_reply(*, applicant: JobApplicant, body: str) -> JobApplicantUpdate:
    """ردُّ المتقدّم نفسِه — بلا `author` لأنّه لا حسابَ له في النظام أصلاً."""
    if applicant.status in APPLICANT_REPLY_CLOSED_STATUSES:
        raise ApplicantReplyClosed("انتهى النظرُ في هذا الطلب، ولم يعد بابُ الردّ مفتوحاً.")
    clean_body = (body or "").strip()
    if not clean_body:
        raise ValidationError({"body": "نصُّ الرسالة إلزامي."})
    if len(clean_body) > APPLICANT_MESSAGE_MAX_LENGTH:
        raise ValidationError(
            {"body": f"نصُّ الرسالة أطول من {APPLICANT_MESSAGE_MAX_LENGTH} حرف."}
        )
    return JobApplicantUpdate.objects.create(
        applicant=applicant,
        kind=JobApplicantUpdate.Kind.NOTICE,
        author_kind=JobApplicantUpdate.AuthorKind.APPLICANT,
        body=clean_body,
        is_public=True,
    )


def mark_applicant_replies_read(*, applicant: JobApplicant) -> int:
    """يعيد عددَ الردود التي عُلّمت مقروءةً الآن."""
    return JobApplicantUpdate.objects.filter(
        applicant=applicant,
        author_kind=JobApplicantUpdate.AuthorKind.APPLICANT,
        read_at__isnull=True,
    ).update(read_at=timezone.now())


def applicant_public_updates(applicant: JobApplicant):
    """ما يراه المتقدّم: المنشورُ وحدَه، الأقدمُ أوّلاً — يُقرأ كمحادثة."""
    return JobApplicantUpdate.objects.filter(
        applicant=applicant, is_public=True
    ).order_by("created_at", "id")


def applicant_upcoming_meetings(applicant: JobApplicant):
    """اجتماعاتُه القادمةُ من دفتر الاجتماعات القائم — لا جدولٌ ثانٍ يُملأ باليد.

    وإضافتُه إلى قائمة الحاضرين **هي** الدعوة: من لا يُراد إخبارُه لا يوضَع
    فيها. ولذلك لا علَمَ نشرٍ هنا.
    """
    return (
        ApplicantMeeting.objects.filter(
            attendees__applicant=applicant,
            status=ApplicantMeeting.Status.SCHEDULED,
            start__gte=timezone.now(),
        )
        .order_by("start", "id")
        .distinct()
    )


def applicant_can_reply(applicant: JobApplicant) -> bool:
    return applicant.status not in APPLICANT_REPLY_CLOSED_STATUSES


@transaction.atomic
def create_applicant_invitation(
    *,
    applicant: JobApplicant,
    created_by=None,
    expires_in_hours: int = 72,
    note: str = "",
    contact_phone: str = "",
) -> tuple[JobApplicantInvitation, str]:
    """إصدار دعوة قبول التوظيف للمرشح مع توليد رمز مهشر (SHA-256) وإبطال الدعوات السابقة.

    ترتيب القفل الصارم:
    `JobApplicantInvitation -> JobApplicant`.
    ملاحظة: لا يُستعمل select_related مع select_for_update.
    """
    if not isinstance(expires_in_hours, int) or not (1 <= expires_in_hours <= 168):
        raise ValidationError({"expires_in_hours": "مدة صلاحية الدعوة يجب أن تكون بين 1 و168 ساعة."})

    now = timezone.now()

    # 1. قفل الدعوات السابقة غير المستهلكة وإبطالها
    # بترتيب الأقفال الصارم المعلَن: JobApplicantInvitation -> JobApplicant
    active_invitations = list(
        JobApplicantInvitation.objects.select_for_update()
        .filter(
            applicant_id=applicant.pk,
            accepted_at__isnull=True,
            revoked_at__isnull=True,
        )
    )
    for prev_inv in active_invitations:
        prev_inv.revoked_at = now
        prev_inv.save(update_fields=["revoked_at"])

    # 2. قفل المتقدم والتحقق من حالته
    locked_applicant = (
        JobApplicant.objects.select_for_update()
        .get(pk=applicant.pk)
    )

    if locked_applicant.hired_employee_id is not None:
        raise ValidationError({"status": "تم توظيف هذا المتقدم مسبقاً ولا يمكن إصدار دعوة له."})

    if locked_applicant.status != JobApplicant.Status.OFFERED:
        raise ValidationError({"status": "لا يمكن إصدار دعوة إلا لمتقدم في حالة عرض عمل (offered)."})

    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    expires_at = now + datetime.timedelta(hours=expires_in_hours)

    invitation = JobApplicantInvitation.objects.create(
        applicant=locked_applicant,
        token_hash=token_hash,
        expires_at=expires_at,
        # ‏#214-د: الشرحُ ورقمُ التواصل يُكتبان مع الدعوة لا مع المتقدّم:
        # `JobApplicant.notes` ملاحظاتُ مسؤول التوظيف الداخليّة ولا يجوز أن
        # تُعرَض على صاحبها. وكلُّ دعوةٍ تحمل شرحَها هي، فدعوةٌ ثانيةٌ بعد
        # إبطال الأولى تستطيع أن تقول شيئاً آخر.
        note=str(note or "").strip()[:2000],
        contact_phone=str(contact_phone or "").strip()[:40],
        created_by=created_by if getattr(created_by, "is_authenticated", False) else None,
    )

    return invitation, raw_token


def resolve_public_invitation(token: str) -> JobApplicantInvitation:
    """التحقق من رابط الدعوة وإعادته أو إطلاق استثناء 404 أو 410."""
    token_hash = hashlib.sha256(token.strip().encode("utf-8")).hexdigest()
    inv = JobApplicantInvitation.objects.select_related("applicant__job").filter(
        token_hash=token_hash
    ).first()

    if inv is None:
        raise NotFound("رمز الدعوة غير موجود.")

    if inv.is_consumed:
        raise InvitationGone("انتهت صلاحية رابط الدعوة أو تم استخدامه مسبقاً.")

    return inv


@transaction.atomic
def accept_applicant_invitation(
    *,
    token: str,
    password: str,
    username: str = "",
) -> tuple[User, PlatformEmployee, JobApplicant]:
    """قبول دعوة المرشح وإنشاء حسابه وموظف المنصة ومتابعة حالته.

    ترتيب القفل الصارم: JobApplicantInvitation -> JobApplicant
    ملاحظة: لا select_related مع select_for_update.
    """
    token_hash = hashlib.sha256(token.strip().encode("utf-8")).hexdigest()

    # 1. قفل الدعوة
    locked_inv = (
        JobApplicantInvitation.objects.select_for_update()
        .filter(token_hash=token_hash)
        .first()
    )
    if locked_inv is None:
        raise NotFound("رمز الدعوة غير موجود.")

    if locked_inv.is_consumed:
        raise InvitationGone("انتهت صلاحية رابط الدعوة أو تم استخدامه مسبقاً.")

    # 2. قفل المتقدم
    locked_applicant = (
        JobApplicant.objects.select_for_update()
        .get(pk=locked_inv.applicant_id)
    )
    if locked_applicant.status == JobApplicant.Status.HIRED:
        raise InvitationGone("تم قبول هذا الطلب مسبقاً.")
    if locked_applicant.status != JobApplicant.Status.OFFERED:
        raise InvitationGone("طلب التوظيف ليس في حالة عرض عمل.")

    # 3. التحقق من كلمة المرور واسم المستخدم
    chosen_username = (username or "").strip()
    if not chosen_username:
        if locked_applicant.email and not User.objects.filter(username=locked_applicant.email).exists():
            chosen_username = locked_applicant.email
        else:
            base_user = (locked_applicant.email.split("@")[0] if locked_applicant.email else "staff").replace(".", "_")
            chosen_username = f"{base_user}_{secrets.token_hex(3)}"

    if User.objects.filter(username=chosen_username).exists():
        raise ValidationError({"username": "اسم المستخدم موجود بالفعل."})

    if not password:
        raise ValidationError({"password": "كلمة المرور مطلوبة."})

    from django.contrib.auth.password_validation import validate_password
    from django.core.exceptions import ValidationError as DjangoValidationError

    user_for_validation = User(username=chosen_username, email=locked_applicant.email)
    try:
        validate_password(password, user=user_for_validation)
    except DjangoValidationError as exc:
        raise ValidationError({"password": list(exc.messages)})

    # 4. إنشاء المستخدم داخل نقطة ذرية لحماية المعاملة من فشل سباق اسم المستخدم
    try:
        with transaction.atomic():
            user = User.objects.create_user(
                username=chosen_username,
                email=locked_applicant.email,
                password=password,
            )
    except IntegrityError:
        raise ValidationError({"username": "اسم المستخدم موجود بالفعل."})

    # 5. إنشاء موظف المنصة
    #
    # **التخصّصُ من حقل الوظيفة لا من عنوانها**: العنوانُ نصٌّ حرٌّ بطول ٢٠٠ محرف
    # والعمودُ الهدفُ ١٠٠، فكتابتُه فيه تُخطئ على MySQL وتُبتَر صامتاً على SQLite.
    # وأهمُّ منه أنّ `PolicyProfile` يُطابَق بالتخصّص: عنوانٌ حرٌّ لا يطابق شيئاً
    # فيُحتسب أداءُ الموظّف الجديد بسياسةٍ افتراضيّةٍ بلا أن يلاحظ أحد.
    job = locked_applicant.job
    specialty = ((job.specialty if job else "") or "").strip()[:100]
    employee = PlatformEmployee.objects.create(
        user=user,
        specialty=specialty,
        status=PlatformEmployee.Status.ACTIVE,
    )

    # 6. تحديث المتقدم
    previous_status = locked_applicant.status
    locked_applicant.status = JobApplicant.Status.HIRED
    locked_applicant.hired_employee = employee
    locked_applicant.save(update_fields=["status", "hired_employee", "updated_at"])
    # ‏#215: «مقبول» لا تمرّ بـ`transition_applicant_status` (تلك ترفضها صراحةً)،
    # فبلا هذا السطر يبقى دفترُ من قُبل مفتوحاً على «عرض عمل» إلى الأبد.
    record_applicant_status_update(
        applicant=locked_applicant,
        from_status=previous_status,
        to_status=JobApplicant.Status.HIRED,
        actor=user,
    )

    # 7. استهلاك الدعوة
    locked_inv.accepted_at = timezone.now()
    locked_inv.save(update_fields=["accepted_at"])

    return user, employee, locked_applicant
