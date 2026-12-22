"""بوّابة التوظيف المنصّية: انتقالات المتقدّم والمجنِّدين والإعلانات والتقديم وتغيير الحالة والتقييم."""
import secrets

from django.conf import settings
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from ..models import (
    JobApplicant,
    JobApplicantInvitation,
    JobPosting,
    PlatformRecruiter,
)
from .foundation import JobGone
from .applicant_followup import record_applicant_status_update

# ==============================================================================
# المرحلة الثامنة (م٨-ب): بوّابة التوظيف المنصّيّة
# ==============================================================================

#: انتقالات آلة حالات المتقدم المعلنة والصريحة
APPLICANT_TRANSITIONS: dict[str, set[str]] = {
    JobApplicant.Status.NEW: {
        JobApplicant.Status.SCREENING,
        JobApplicant.Status.REJECTED,
    },
    JobApplicant.Status.SCREENING: {
        JobApplicant.Status.INTERVIEW,
        JobApplicant.Status.REJECTED,
    },
    JobApplicant.Status.INTERVIEW: {
        JobApplicant.Status.OFFERED,
        JobApplicant.Status.REJECTED,
    },
    JobApplicant.Status.OFFERED: {
        JobApplicant.Status.HIRED,
        JobApplicant.Status.REJECTED,
    },
    JobApplicant.Status.HIRED: set(),
    JobApplicant.Status.REJECTED: {
        JobApplicant.Status.SCREENING,
    },
}


def is_platform_recruiter(user) -> bool:
    """هل المستخدم مسؤول توظيف في المنصة؟"""
    if not user or not getattr(user, "is_authenticated", False):
        return False
    return PlatformRecruiter.objects.filter(user=user, is_active=True).exists()


def create_platform_recruiter(user: User) -> PlatformRecruiter:
    """تعيين مستخدم كمسؤول توظيف للمنصة."""
    recruiter, _ = PlatformRecruiter.objects.get_or_create(user=user, defaults={"is_active": True})
    if not recruiter.is_active:
        recruiter.is_active = True
        recruiter.save(update_fields=["is_active", "updated_at"])
    return recruiter


def revoke_platform_recruiter(user: User) -> None:
    """إلغاء صلاحية مسؤول توظيف المنصة."""
    PlatformRecruiter.objects.filter(user=user).update(is_active=False)


def create_job_posting(
    *,
    title: str,
    description: str,
    created_by=None,
    specialty: str = "",
    requirements: str = "",
    location: str = "",
    employment_type: str = "",
    salary_range: str = "",
    expires_at=None,
) -> JobPosting:
    """إنشاء إعلان وظيفة منصي مع توليد مفتاح عشوائي غير قابل للتخمين.

    **نقطةُ الكتابة الوحيدة** لإعلان الوظيفة: توليدُ المفتاح هنا لا في الـview،
    فلا تتباعد نسختان من التوليد ولا يبقى سلوكٌ يُختبَر عبر HTTP وحدَه.
    """
    if not title or not title.strip():
        raise ValidationError({"title": "عنوان الوظيفة إلزامي."})
    if not description or not description.strip():
        raise ValidationError({"description": "وصف الوظيفة إلزامي."})

    token = secrets.token_urlsafe(32)
    return JobPosting.objects.create(
        title=title.strip(),
        specialty=(specialty or "").strip()[:100],
        description=description.strip(),
        requirements=(requirements or "").strip(),
        location=(location or "").strip(),
        employment_type=employment_type or "",
        salary_range=(salary_range or "").strip(),
        token=token,
        is_open=True,
        expires_at=expires_at,
        created_by=created_by if getattr(created_by, "is_authenticated", False) else None,
    )


def close_job_posting(*, job: JobPosting) -> JobPosting:
    """إغلاق التقديم على الوظيفة يدوياً."""
    if job.is_open:
        job.is_open = False
        job.closed_at = timezone.now()
        job.save(update_fields=["is_open", "closed_at", "updated_at"])
    return job


def reopen_job_posting(*, job: JobPosting) -> JobPosting:
    """إعادة فتح التقديم على الوظيفة."""
    if not job.is_open:
        job.is_open = True
        job.closed_at = None
        job.save(update_fields=["is_open", "closed_at", "updated_at"])
    return job


def regenerate_job_posting_token(*, job: JobPosting) -> JobPosting:
    """إبطال الرابط العام السابق وتوليد رابط جديد فوراً."""
    job.token = secrets.token_urlsafe(32)
    job.save(update_fields=["token", "updated_at"])
    return job


def job_is_live(job: JobPosting, *, now=None) -> bool:
    """هل الوظيفةُ مفتوحةٌ وصالحةٌ للتقديم — **بتفويضٍ للنموذج لا بنسخةٍ عنه**.

    القاعدةُ تسكن `JobPosting.is_live` لأنّ المُسلسِلَ والقوالبَ تسألها هناك؛
    ونسخةٌ ثانيةٌ هنا تتباعد بصمت. ويبقى المُغلِّفُ لأنّه يقبل `now` للاختبار.
    """
    return job.is_live(now=now)


def resolve_public_job(token: str) -> JobPosting:
    """جلب الوظيفة خلف المفتاح العام أو إطلاق استثناء بحسب حالتها."""
    job = JobPosting.objects.filter(token=token).first()
    if job is None:
        raise NotFound("لا توجد وظيفة خلف هذا الرابط.")
    if not job_is_live(job):
        raise JobGone("انتهت فترة التقديم على هذه الوظيفة أو تم إغلاقها.")
    return job


def job_public_url(token: str) -> str:
    """الرابطُ المنسوخُ للإعلان — **صفحةُ جانغو** لا مسارُ الـSPA (#214-أ).

    ما يُلصَق على فيسبوك يجب أن يُصيَّر من الخادم: الزاحفُ لا ينفّذ JavaScript،
    والخادمُ الأمامي يخدم `index.html` لكلّ ما ليس `/api/` — فكان كلُّ إعلانٍ
    يظهر بعنوان المنصّة العامّ «K.T.R.A — نظام متكامل…» ووصفِها، لا بعنوان
    الوظيفة. و`job_apply_url` أدناه يبقى على مسار الـSPA: التقديمُ شاشةٌ حيّةٌ
    برفعِ ملفٍّ وتأكيدٍ، لا صفحةٌ ساكنة.
    """
    base = str(getattr(settings, "PLATFORM_JOB_PUBLIC_BASE_URL", "")).rstrip("/")
    path = str(getattr(settings, "PLATFORM_JOB_SHARE_PATH", "/api/careers/j")).rstrip("/")
    return f"{base}{path}/{token}"


def job_apply_url(token: str) -> str:
    """رابطُ شاشةِ التقديم (الـSPA) — وجهةُ زرِّ «قدّم» في صفحة الإعلان."""
    base = str(getattr(settings, "PLATFORM_JOB_PUBLIC_BASE_URL", "")).rstrip("/")
    path = str(getattr(settings, "PLATFORM_JOB_PUBLIC_PATH", "/careers/job")).rstrip("/")
    return f"{base}{path}/{token}"


def invitation_public_url(raw_token: str) -> str:
    """بناء الرابط العام لصفحة قبول الدعوة (صفحة ويب لا نقطة API)."""
    base = str(getattr(settings, "PLATFORM_HIRING_INVITATION_BASE_URL", "")).rstrip("/")
    path = str(getattr(settings, "PLATFORM_HIRING_INVITATION_PATH", "/careers/invite")).rstrip("/")
    return f"{base}{path}/{raw_token}"


@transaction.atomic
def submit_application(
    *,
    job: JobPosting,
    name: str,
    phone: str,
    email: str = "",
    about: str = "",
    cv_url: str = "",
    cv_name: str = "",
) -> JobApplicant:
    """تقديم طلب توظيف على وظيفة منصية بحالة 'new' محجورة."""
    if not job_is_live(job):
        raise JobGone("انتهت فترة التقديم على هذه الوظيفة.")

    clean_name = (name or "").strip()
    clean_phone = (phone or "").strip()
    if not clean_name:
        raise ValidationError({"name": "اسم المتقدم إلزامي."})
    if not clean_phone:
        raise ValidationError({"phone": "رقم التواصل إلزامي."})

    for _ in range(5):
        try:
            with transaction.atomic():
                applicant = JobApplicant.objects.create(
                    job=job,
                    name=clean_name,
                    phone=clean_phone,
                    email=(email or "").strip(),
                    about=(about or "").strip(),
                    cv_url=(cv_url or "").strip(),
                    cv_name=(cv_name or "").strip(),
                    status=JobApplicant.Status.NEW,
                    reference_code=secrets.token_hex(4).upper(),
                )
                # ‏#215: سطرٌ أوّلُ في دفتره، وإلّا فتح صفحةَ متابعته على فراغٍ
                # لا يقول له إن كان طلبُه وصل أصلاً.
                record_applicant_status_update(
                    applicant=applicant,
                    from_status="",
                    to_status=JobApplicant.Status.NEW,
                )
                return applicant
        except IntegrityError:
            continue
    raise ValidationError({"detail": "تعذّر تسجيل الطلب، حاول مرة أخرى."})


@transaction.atomic
def transition_applicant_status(
    *,
    applicant: JobApplicant,
    target_status: str,
    actor=None,
) -> JobApplicant:
    """تحريك المتقدم بين مراحل الفرز المعلنة في آلة الحالات.

    ترتيب القفل الصارم:
    JobApplicantInvitation -> JobApplicant.
    ملاحظة: لا select_related مع select_for_update.
    """
    if target_status == JobApplicant.Status.HIRED:
        raise ValidationError(
            {"status": "حالة «مقبول» تُبلَغ بقبول المتقدّم للدعوة وإنشاء حسابه."}
        )

    # 1. قفل الدعوات النشطة أولاً بحسب ترتيب القفل المعلَن
    active_invitations = list(
        JobApplicantInvitation.objects.select_for_update().filter(
            applicant_id=applicant.pk,
            accepted_at__isnull=True,
            revoked_at__isnull=True,
        )
    )

    # 2. قفل المتقدم والتحقق من الانتقال المسموح
    locked_applicant = JobApplicant.objects.select_for_update().get(pk=applicant.pk)

    allowed = APPLICANT_TRANSITIONS.get(locked_applicant.status, set())
    if target_status not in allowed:
        raise ValidationError(
            {"status": f"الانتقال من {locked_applicant.status} إلى {target_status} غير مسموح به."}
        )

    # إبطال أي دعوات نشطة إذا خرج المتقدم من حالة العرض
    if locked_applicant.status == JobApplicant.Status.OFFERED and target_status != JobApplicant.Status.OFFERED:
        now = timezone.now()
        for inv in active_invitations:
            inv.revoked_at = now
            inv.save(update_fields=["revoked_at"])

    previous_status = locked_applicant.status
    locked_applicant.status = target_status
    locked_applicant.save(update_fields=["status", "updated_at"])
    # ‏#215: الحالةُ عمودٌ يُكتب فوقه، فبلا هذا السطر لا تاريخَ للمراحل إطلاقاً.
    # ويُكتب **داخل** القفل: صفٌّ يُكتب بعد تحرّره قد يسبقه انتقالٌ آخر فيقلب
    # ترتيبَ الدفتر الذي يقرؤه صاحبُه.
    record_applicant_status_update(
        applicant=locked_applicant,
        from_status=previous_status,
        to_status=target_status,
        actor=actor,
    )
    applicant.status = locked_applicant.status
    applicant.updated_at = locked_applicant.updated_at
    return locked_applicant


def rate_applicant(
    *,
    applicant: JobApplicant,
    rating=None,
    notes=None,
) -> JobApplicant:
    """تقييم المتقدم وتسجيل ملاحظات مسؤول التوظيف."""
    fields = ["updated_at"]
    if rating is not None:
        try:
            r = int(rating)
        except (ValueError, TypeError):
            raise ValidationError({"rating": "التقييم يجب أن يكون عدداً صحيحاً."})
        if not 0 <= r <= 5:
            raise ValidationError({"rating": "التقييم من صفر إلى 5 نجوم."})
        applicant.rating = r
        fields.append("rating")
    if notes is not None:
        applicant.notes = str(notes)
        fields.append("notes")
    applicant.save(update_fields=fields)
    return applicant
