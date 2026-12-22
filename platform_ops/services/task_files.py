"""ملفّ المهمّة (213-ب): صلاحية الإسناد والمرفقات وخيط الحديث ولوح المدير."""
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from ..models import (
    PlatformEmployee,
    PlatformTask,
    PlatformTaskAssignment,
    PlatformTaskSubmission,
    PlatformTaskAttachment,
)
from .foundation import PlatformTaskError

# ==============================================================================
# 213-ب: ملفُّ المهمّة — مرفقاتٌ وخيطُ حديثٍ ولوحُ مدير
# ==============================================================================


def assert_platform_task_is_assigned_to(*, task: PlatformTask, employee: PlatformEmployee) -> None:
    """الموظّفُ يرفع على مهمّةٍ مُسندةٍ له — **ولو لم يقبلها بعد**.

    الشرطُ الإسنادُ لا القبول: بلاغُ المالك أنّ الموظّف يرفع ملفّاتِه ويكتب
    ملاحظاتِه «حتى قبل الاستلام»، فربطُ الرفع بالقبول يمنعه ممّا طُلب له. وحدُّه
    وجودُ صفِّ إسنادٍ باسمه — بلا ذلك يصير رقمُ المهمّة في العنوان باباً يرى منه
    مهامَّ زملائه ويكتب عليها.

    **عامّةٌ لا خاصّةٌ بقصد**: يناديها البابُ (`views.py`) **قبل** أن يرفع بايتاتِ
    الملفّ إلى التخزين، وتناديها `attach_to_platform_task` عند تسجيل الصفّ. قاعدةٌ
    واحدةٌ في موضعٍ واحد، وموضعان للنداء: بدون الأوّل يصير كلُّ مسارِ مهمّةٍ
    يراها الموظّفُ — ومهامُّ المجمَع يراها الجميعُ — باباً يُثقِل به حسابَ التخزين
    بملفّاتٍ تُرفَض بعد وصولها.
    """
    if not PlatformTaskAssignment.objects.filter(task=task, employee=employee).exists():
        raise PlatformTaskError(
            "task_not_assigned_to_you", "هذه المهمّةُ ليست مُسندةً لك.", status_code=403,
        )


@transaction.atomic
def attach_to_platform_task(
    *,
    task: PlatformTask,
    actor,
    url: str,
    kind: str,
    name: str = "",
    content_type: str = "",
    employee: PlatformEmployee | None = None,
    submission: PlatformTaskSubmission | None = None,
) -> PlatformTaskAttachment:
    """يُسجّل مرفقاً على مهمّة — **الدورُ يحدّد من يرفع وماذا يُملأ**.

    `brief` شرحُ المدير: بلا موظّفٍ وبلا تسليم. `work` ملفُّ الموظّف قبل التسليم:
    بموظّفٍ بلا تسليم. `delivery` مرفقُ التسليم: بموظّفٍ وتسليمِه هو. والقيدُ في
    القاعدة يمنع الخلط، وهذه الدالّةُ تمنعه برسالةٍ مفهومةٍ قبل أن يصل إليه.
    """
    url = str(url or "").strip()
    if not url:
        raise PlatformTaskError("url_required", "رابطُ الملفّ مطلوب.")
    if kind not in PlatformTaskAttachment.Kind.values:
        raise PlatformTaskError("invalid_kind", f"دورُ مرفقٍ غيرُ معروف: {kind}")

    if kind == PlatformTaskAttachment.Kind.BRIEF:
        if employee is not None or submission is not None:
            raise PlatformTaskError(
                "brief_has_no_owner", "شرحُ المهمّة ملكُها لا ملكُ موظّفٍ ولا تسليم.",
            )
    else:
        if employee is None:
            raise PlatformTaskError("employee_required", "مرفقُ الموظّف يلزمه صاحبُه.")
        assert_platform_task_is_assigned_to(task=task, employee=employee)
        if kind == PlatformTaskAttachment.Kind.DELIVERY:
            if submission is None:
                raise PlatformTaskError("submission_required", "مرفقُ التسليم يلزمه تسليمُه.")
            # صاحبُ التسليم لا غير، ومن نفس المهمّة: بدون هذا يصير رقمُ تسليمٍ
            # في الحمولة باباً يُعلَّق به ملفٌّ على تسليم زميل.
            if submission.task_id != task.pk or submission.employee_id != employee.pk:
                raise PlatformTaskError(
                    "submission_mismatch", "هذا التسليمُ ليس تسليمَك على هذه المهمّة.",
                )
        elif submission is not None:
            raise PlatformTaskError(
                "work_takes_no_submission", "ملفُّ العمل يُرفع قبل التسليم فلا يُعلَّق بتسليم.",
            )

    return PlatformTaskAttachment.objects.create(
        task=task,
        kind=kind,
        employee=employee,
        submission=submission,
        url=url,
        name=str(name or "")[:255],
        content_type=str(content_type or "")[:120],
        uploaded_by=actor if getattr(actor, "pk", None) else None,
    )


def platform_task_thread(task: PlatformTask) -> list[dict]:
    """خيطُ حديثٍ واحدٌ على المهمّة — **إسقاطُ قراءةٍ لا جدولٌ ثالث**.

    طلبُ المالك «ينفتح ملف كامل للمهمة»: تعليقُ الموظّف وردُّ المدير في مكانٍ
    واحدٍ مرتَّب. والكاتبان موجودان أصلاً في جدولين لسببٍ صحيح — ملاحظةُ المدير
    لها `visibility` وقد تكون عن الموظّف عموماً، وملاحظةُ الموظّف ملكُه — فجدولٌ
    ثالثٌ يجمعهما كان سيشطر كلَّ قاعدةٍ منهما نصفين ويترك للبيانات بابين تُكتب
    منهما. الخيطُ هنا **يُقرأ** من الاثنين ويُرتَّب زمنيّاً.

    والتسليماتُ ومراجعاتُها أحداثٌ في الخيط لا خارجَه: «سلّم» ثمّ «رُدَّ بملاحظة»
    هما أهمُّ ما في تاريخ المهمّة، وقراءتُهما في شاشةٍ ثانيةٍ تُفقد الترتيبَ الذي
    يفسّرهما.

    يُرجِع أحداثاً مرتَّبةً تصاعديّاً، و**لا يُرشِّح بالرؤية**: الترشيحُ مسؤوليّةُ
    المستدعي (`views.py`) الذي وحدَه يعرف من يسأل.
    """
    events: list[dict] = []

    attachments_by_submission: dict[int, list] = {}
    for att in task.attachments.select_related("employee__user", "uploaded_by").all():
        payload = {
            "id": att.pk,
            "kind": att.kind,
            "url": att.url,
            "name": att.name,
            "content_type": att.content_type,
            "employee": att.employee_id,
        }
        if att.submission_id:
            attachments_by_submission.setdefault(att.submission_id, []).append(payload)
            continue
        events.append({
            "type": "attachment",
            "at": att.created_at,
            "author_role": (
                "manager" if att.kind == PlatformTaskAttachment.Kind.BRIEF else "employee"
            ),
            "author_name": getattr(att.uploaded_by, "username", "") or "",
            "employee": att.employee_id,
            "attachments": [payload],
            "body": "",
        })

    for note in task.manager_notes.select_related("author").all():
        events.append({
            "type": "manager_note",
            "at": note.created_at,
            "author_role": "manager",
            "author_name": getattr(note.author, "username", "") or "",
            "employee": note.employee_id,
            "visibility": note.visibility,
            "body": note.body,
            "attachments": [],
        })

    for note in task.workspace_notes.select_related("employee__user").all():
        events.append({
            "type": "employee_note",
            "at": note.created_at,
            "author_role": "employee",
            "author_name": getattr(note.employee.user, "username", "") or "",
            "employee": note.employee_id,
            "body": note.body,
            "attachments": [],
        })

    for sub in task.submissions.select_related("employee__user", "reviewer").all():
        # **ونصُّ القرار الظاهرُ يُرسَل معه**: `decision` رمزٌ إنجليزيٌّ
        # (`APPROVED_PARTIAL`)، والشاشةُ العربيّةُ لا تملك ترجمتَه إلّا أن تكتب
        # قاموساً ثانياً يتخلّف عن `choices` أوّلَ ما يُعدَّل. والقاعدةُ في هذا
        # المستودع أنّ نصَّ الخيار يخرج من الخادم مع رمزه (`*_display`).
        events.append({
            "type": "submission",
            "at": sub.created_at,
            "author_role": "employee",
            "author_name": getattr(sub.employee.user, "username", "") or "",
            "employee": sub.employee_id,
            "submission": sub.pk,
            "decision": sub.decision,
            "decision_display": sub.get_decision_display() if sub.decision else "",
            "body": sub.body,
            "attachments": attachments_by_submission.get(sub.pk, []),
        })
        if sub.reviewed_at is not None:
            events.append({
                "type": "review",
                "at": sub.reviewed_at,
                "author_role": "manager",
                "author_name": getattr(sub.reviewer, "username", "") or "",
                "employee": sub.employee_id,
                "submission": sub.pk,
                "decision": sub.decision,
                "decision_display": sub.get_decision_display() if sub.decision else "",
                "body": sub.reviewer_notes,
                "attachments": [],
            })

    events.sort(key=lambda event: (event["at"], event["type"]))
    return events


def platform_task_board() -> list[dict]:
    """ماذا مع كلِّ واحدٍ وماذا استلم — **بأربعة استعلاماتٍ ثابتةٍ لا واحدٍ لكلّ موظّف**.

    بلاغُ المالك أنّ المدير «يبين له منيح كل واحد شو معو مهام وشو استلم مهام».
    وجمعُ ذلك في الواجهة من قائمة الإسنادات يعني تحميلَ كلِّ إسنادٍ في المنصّة إلى
    المتصفّح ثمّ عدَّه هناك — يكبر مع الزمن بلا سقف. فالعدُّ في القاعدة.

    «متأخّرة» = إسنادٌ لمهمّةٍ مضى استحقاقُها ولم يُكمِلها صاحبُه بعد.
    و«إجباريّة» عدُّ ما أُسند إليه بلا خيار — يُقرأ **بجانب** «مقبولة» لا بدلَها،
    فبدونه يقرأ المديرُ إلزاماً على أنّه قبول.
    """
    today = timezone.localdate()
    counts_by_employee: dict[int, dict] = {}
    mandatory_by_employee: dict[int, int] = {}

    # **لا يُرشَّح على «نشط»**: موظّفٌ أُوقف وبيده مهمّةٌ متأخّرةٌ كان يختفي من
    # اللوح كلِّه — وهو بعينه من يسأل عنه المديرُ حين يقول «يبين لي منيح».
    # والترشيحُ على النشاط مكانُه الإسنادُ الجديدُ (`create_platform_task`) لا
    # قراءةُ ما أُسند فعلاً.
    assigned = PlatformTaskAssignment.objects.all()
    for row in assigned.values("employee_id", "status").annotate(total=Count("id")):
        counts_by_employee.setdefault(row["employee_id"], {})[row["status"]] = row["total"]

    # **و«مقبولة» وحدَها لا تجيب «شو استلم»**: الإجباريّةُ تولد `ACCEPTED` بلا
    # فعلٍ من صاحبها (#213-ب)، فعمودٌ يجمعها بما قَبِله بيده يخلط «أخذ» بـ«أُلزم».
    for row in (
        assigned
        .filter(task__is_mandatory=True)
        .values("employee_id")
        .annotate(total=Count("id"))
    ):
        mandatory_by_employee[row["employee_id"]] = row["total"]

    overdue_by_employee = {
        row["employee_id"]: row["total"]
        for row in (
            assigned
            .filter(task__due_date__lt=today)
            .exclude(status=PlatformTaskAssignment.STATUS_COMPLETED)
            .values("employee_id")
            .annotate(total=Count("id"))
        )
    }

    board = []
    # النشطون كلُّهم — ولو بلا مهمّةٍ واحدة، فصفٌّ بأصفارٍ جوابٌ أيضاً — ومعهم
    # كلُّ من بيده إسنادٌ مهما كانت حالتُه.
    employees = (
        PlatformEmployee.objects
        .filter(
            Q(status=PlatformEmployee.Status.ACTIVE)
            | Q(pk__in=list(counts_by_employee))
        )
        .select_related("user")
        .order_by("pk")
    )
    for employee in employees:
        counts = counts_by_employee.get(employee.pk, {})
        board.append({
            "employee": employee.pk,
            "employee_name": getattr(employee.user, "username", "") or "",
            "employee_status": employee.status,
            "employee_status_display": employee.get_status_display(),
            "offered": counts.get(PlatformTaskAssignment.STATUS_OFFERED, 0),
            "accepted": counts.get(PlatformTaskAssignment.STATUS_ACCEPTED, 0),
            "in_progress": counts.get(PlatformTaskAssignment.STATUS_IN_PROGRESS, 0),
            "submitted": counts.get(PlatformTaskAssignment.STATUS_SUBMITTED, 0),
            "completed": counts.get(PlatformTaskAssignment.STATUS_COMPLETED, 0),
            "returned": counts.get(PlatformTaskAssignment.STATUS_RETURNED, 0),
            "mandatory": mandatory_by_employee.get(employee.pk, 0),
            "overdue": overdue_by_employee.get(employee.pk, 0),
            "total": sum(counts.values()),
        })
    return board
