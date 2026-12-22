"""وحدة مؤقتة تفرغها SPLIT-3 من docs/decisions/big_files_and_cycles.md، فلا يُضاف إليها كود."""
import calendar
import copy
import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import secrets

from django.conf import settings
from django.db import IntegrityError, models, transaction
from django.db.models import Avg, Count, Max, Q, Sum
from django.utils import timezone

from core.date_ranges import day_bounds, filter_local_date_range
from core.activity import describe_activity_changes
from core.models import ActivityLog
from core.terminology import term
from hr.models import AttendanceDay, UserDevice
from tenants.models import Tenant

from ..models import (
    AcquisitionCommissionLine,
    AgentGrantedMembership,
    CompanyHealthCheck,
    CompanyHealthCheckItem,
    CustomerAcquisition,
    DailyRating,
    DailyRatingToken,
    Engagement,
    IntegrationKey,
    PerformanceEvaluationPolicy,
    PerformanceEvaluationPolicyEvent,
    PlatformPresenceDay,
    PerformanceReviewRequest,
    PerformanceSnapshot,
    PlatformActivityLog,
    PlatformEmployee,
    PlatformMeeting,
    PlatformMeetingAttendance,
    PlatformNotification,
    PlatformOperationEvent,
    PlatformTaskAssignment,
    PolicyProfile,
    ServiceDocumentType,
    ServiceSubscription,
    ServiceUnitCatalog,
    ServiceUnitCatalogEntry,
    ServiceUnitCatalogEvent,
    ServiceUsageEvent,
    WalletLineStatus,
    WorkOrder,
    WorkOrderComment,
    WorkOrderDeliverable,
    WorkOrderDocumentLink,
    LineCountSource,
)
from .foundation import (
    _UNSET,
    PlatformOpsError,
    IntegrationKeyError,
    IntegrationKeyConflict,
    WorkOrderError,
    WorkOrderTransitionError,
    DailyRatingError,
    DailyRatingConflict,
    SubscriptionManagementError,
    PerformanceEvaluationPolicyError,
    PerformanceEvaluationPolicyConflict,
    RatingTokenNotFound,
    RatingTokenGone,
)
from .eligibility import (
    is_service_subscription_eligible,
    eligible_service_tenant_ids,
    is_service_active,
)
from .compensation_policy import (
    get_active_employee_compensation_policy,
    get_default_compensation_policy_dict,
)

# ==============================================================================
# المرحلة الثالثة (م٣): أوامر العمل ومحطاتها وأجلها وتسليمها وتعليقاتها
# ==============================================================================

DEFAULT_WORK_ORDER_SLA_POLICY = {
    "version": 1,
    "sla_hours_by_kind": {
        "data_entry": 24,
        "review": 12,
        "sales": 48,
        "service": 24,
        "inquiry": 4,
        "admin_directive": 8,
    },
    "default_sla_hours": 24,
}

#: خريطة الانتقالات الصريحة لآلة حالات أمر العمل (المحطة ← مجموعة المحطات التالية المسموحة)
WORK_ORDER_TRANSITIONS: dict[str, set[str]] = {
    WorkOrder.Status.RECEIVED: {
        WorkOrder.Status.SCREENING,
    },
    WorkOrder.Status.SCREENING: {
        WorkOrder.Status.DATA_ENTRY,
        WorkOrder.Status.WAITING_CUSTOMER,
    },
    WorkOrder.Status.DATA_ENTRY: {
        WorkOrder.Status.REVIEW,
        WorkOrder.Status.WAITING_CUSTOMER,
    },
    WorkOrder.Status.REVIEW: {
        WorkOrder.Status.APPROVAL,
        WorkOrder.Status.WAITING_CUSTOMER,
    },
    WorkOrder.Status.APPROVAL: {
        WorkOrder.Status.CLOSED,
        WorkOrder.Status.WAITING_CUSTOMER,
    },
    WorkOrder.Status.WAITING_CUSTOMER: {
        WorkOrder.Status.SCREENING,
        WorkOrder.Status.DATA_ENTRY,
        WorkOrder.Status.REVIEW,
        WorkOrder.Status.APPROVAL,
        WorkOrder.Status.CANCELLED,
    },
    WorkOrder.Status.CLOSED: set(),
    WorkOrder.Status.CANCELLED: set(),
}

#: الحالات التي يُسمح منها بالدخول في انتظار العميل
WAITING_CUSTOMER_ENTRY_STATUSES = frozenset({
    WorkOrder.Status.SCREENING,
    WorkOrder.Status.DATA_ENTRY,
    WorkOrder.Status.REVIEW,
    WorkOrder.Status.APPROVAL,
})


def resolve_policy_snapshot_for_work_order(kind: str, custom_policy: dict | None = None) -> dict:
    """استخراج لقطة سياسة الأجل السارية لأمر العمل وقت الإنشاء.

    في م٣: المصدر هو السياسة الافتراضية المعلنة في الوحدة.
    صُمِّم الحقل ليتكامل مع م٥ (PolicyProfile) لاحقاً بتمرير سياسة مخصصة دون حاجة لهجرة جديدة.
    """
    base = custom_policy or DEFAULT_WORK_ORDER_SLA_POLICY
    hours_map = base.get("sla_hours_by_kind", {})
    sla_hours = int(hours_map.get(kind, base.get("default_sla_hours", 24)))
    return {
        "version": base.get("version", 1),
        "source": "default_module_policy" if custom_policy is None else "custom_policy",
        "kind": kind,
        "sla_hours": sla_hours,
        "captured_at": timezone.now().isoformat(),
    }


@transaction.atomic
def create_work_order(
    *,
    tenant: Tenant,
    title: str,
    kind: str = WorkOrder.Kind.DATA_ENTRY,
    source: str = WorkOrder.Source.STAFF,
    description: str = "",
    assignee: PlatformEmployee | None = None,
    priority: str = WorkOrder.Priority.NORMAL,
    received_at=None,
    created_by=None,
    custom_policy: dict | None = None,
) -> WorkOrder:
    """إنشاء أمر عمل جديد مع حفظ لقطة سياسة الأجل فوراً على الصف.

    ترتيب القفل: PlatformEmployee (إن وُجد) -> WorkOrder
    """
    tenant_obj = tenant if isinstance(tenant, Tenant) else Tenant.objects.get(pk=tenant)
    if not title or not title.strip():
        raise WorkOrderError("title_required", "عنوان أمر العمل إلزامي.")

    if kind not in WorkOrder.Kind.values:
        raise WorkOrderError("invalid_kind", f"نوع أمر العمل غير صالح: {kind}")

    if source not in WorkOrder.Source.values:
        raise WorkOrderError("invalid_source", f"مصدر أمر العمل غير صالح: {source}")

    if priority not in WorkOrder.Priority.values:
        raise WorkOrderError("invalid_priority", f"أولوية أمر العمل غير صالحة: {priority}")

    locked_assignee = None
    if assignee:
        emp_pk = getattr(assignee, "pk", assignee)
        locked_assignee = PlatformEmployee.objects.select_for_update().get(pk=emp_pk)
        if locked_assignee.status != PlatformEmployee.Status.ACTIVE:
            raise WorkOrderError("assignee_not_active", "موظف المنصة المسؤول غير نشط.")

    rec_at = received_at or timezone.now()
    policy_snapshot = resolve_policy_snapshot_for_work_order(kind, custom_policy)
    sla_hours = policy_snapshot.get("sla_hours", 24)
    deadline_at = rec_at + datetime.timedelta(hours=sla_hours)

    return WorkOrder.objects.create(
        tenant=tenant_obj,
        title=title.strip(),
        description=description.strip() if description else "",
        kind=kind,
        source=source,
        assignee=locked_assignee,
        priority=priority,
        status=WorkOrder.Status.RECEIVED,
        received_at=rec_at,
        policy_snapshot=policy_snapshot,
        deadline_at=deadline_at,
        created_by=created_by,
    )


@transaction.atomic
def assign_work_order(
    *,
    work_order: WorkOrder,
    assignee: PlatformEmployee | None,
) -> WorkOrder:
    """إسناد أمر العمل لمسؤول واحد أو إعادته للطابور.

    ترتيب القفل الصارم: PlatformEmployee -> WorkOrder
    """
    wo_pk = getattr(work_order, "pk", work_order)

    locked_assignee = None
    if assignee is not None:
        emp_pk = getattr(assignee, "pk", assignee)
        # 1. قفل موظف المنصة
        locked_assignee = PlatformEmployee.objects.select_for_update().get(pk=emp_pk)
        if locked_assignee.status != PlatformEmployee.Status.ACTIVE:
            raise WorkOrderError("assignee_not_active", "موظف المنصة المسؤول غير نشط.")

    # 2. قفل أمر العمل
    locked_wo = WorkOrder.objects.select_for_update().get(pk=wo_pk)
    locked_wo.assignee = locked_assignee
    locked_wo.save(update_fields=["assignee", "updated_at"])
    return locked_wo


@transaction.atomic
def transition_work_order_status(
    *,
    work_order: WorkOrder,
    target_status: str,
    now=None,
) -> WorkOrder:
    """نقل حالة أمر العمل وفق آلة الحالات الصارمة.

    ترتيب القفل: WorkOrder
    القواعد:
    1. الانتقال مسموح فقط إذا كان target_status ضمن الحالات التالية لـ current_status.
    2. الدخول إلى waiting_customer يحفظ return_status وطابع waiting_entered_at.
    3. الخروج من waiting_customer:
       - إذا كان إلى cancelled: يجمع ثواني الانتظار ويصفر waiting_entered_at و return_status.
       - إذا كان إلى حالة تشغيل: يجب أن تكون مطابقة تماماً لـ return_status. يجمع ثواني الانتظار،
         ويمدد deadline_at بمقدار الانتظار، ويصفر waiting_entered_at و return_status.
    4. الانتقال إلى approval يسجل approved_at.
    5. الانتقال إلى closed يسجل closed_at.
    """
    wo_pk = getattr(work_order, "pk", work_order)
    current_time = now or timezone.now()

    # قفل أمر العمل
    locked_wo = WorkOrder.objects.select_for_update().get(pk=wo_pk)
    current_status = locked_wo.status

    allowed_next = WORK_ORDER_TRANSITIONS.get(current_status, set())
    if target_status not in allowed_next:
        raise WorkOrderTransitionError(
            "invalid_transition",
            f"الانتقال من {current_status} إلى {target_status} غير مسموح به.",
            status_code=400,
        )

    breached_deadline = False

    # معالجة الدخول إلى انتظار العميل
    if target_status == WorkOrder.Status.WAITING_CUSTOMER:
        locked_wo.return_status = current_status
        locked_wo.waiting_entered_at = current_time

    # معالجة الخروج من انتظار العميل
    elif current_status == WorkOrder.Status.WAITING_CUSTOMER:
        elapsed = 0
        if locked_wo.waiting_entered_at:
            if current_time > locked_wo.waiting_entered_at:
                elapsed = int((current_time - locked_wo.waiting_entered_at).total_seconds())
        locked_wo.waiting_seconds_total += elapsed
        locked_wo.waiting_entered_at = None

        if target_status == WorkOrder.Status.CANCELLED:
            locked_wo.return_status = ""
        else:
            # استئناف العمل للحالة السابقة
            if target_status != locked_wo.return_status:
                raise WorkOrderTransitionError(
                    "invalid_return_status",
                    f"لا يمكن استئناف أمر العمل إلى {target_status}؛ حالة العودة المسجلة هي {locked_wo.return_status}.",
                    status_code=400,
                )
            if locked_wo.deadline_at and elapsed > 0:
                locked_wo.deadline_at += datetime.timedelta(seconds=elapsed)
            locked_wo.return_status = ""

    # معالجة الاعتماد
    if target_status == WorkOrder.Status.APPROVAL:
        locked_wo.approved_at = current_time
        breached_deadline = bool(
            locked_wo.deadline_at and current_time > locked_wo.deadline_at
        )

    # معالجة الإغلاق
    elif target_status == WorkOrder.Status.CLOSED:
        locked_wo.closed_at = current_time

    # معالجة الإلغاء
    elif target_status == WorkOrder.Status.CANCELLED:
        locked_wo.cancelled_at = current_time

    locked_wo.status = target_status
    locked_wo.save(
        update_fields=[
            "status",
            "return_status",
            "waiting_entered_at",
            "waiting_seconds_total",
            "approved_at",
            "closed_at",
            "cancelled_at",
            "deadline_at",
            "updated_at",
        ]
    )

    if locked_wo.assignee:
        log_platform_activity(
            employee=locked_wo.assignee,
            tenant=locked_wo.tenant,
            action=PlatformActivityLog.Action.WORK_ORDER_TRANSITION,
            entity_type="work_order",
            entity_id=locked_wo.pk,
            description=f"تغيير حالة أمر العمل '{locked_wo.title}' إلى {locked_wo.get_status_display()}",
            details={"from_status": current_status, "to_status": target_status},
            created_at=current_time,
        )

    # **إشعارُ «تجاوزُ أجل» عند الاعتماد**: هذه اللحظةُ التي يُحسَم فيها الأجلُ
    # نهائيّاً (الأجلُ من `received_at` إلى `approved_at`)، فيُطلَق مرّةً واحدةً
    # لا في كلّ قراءةٍ للوحة.
    if breached_deadline:
        notify_sla_breach(work_order=locked_wo)

    return locked_wo


@transaction.atomic
def submit_work_order_deliverable(
    *,
    work_order: WorkOrder,
    kind: str = WorkOrderDeliverable.Kind.NOTE,
    content: str = "",
    payload: dict | None = None,
    file_url: str = "",
    submitted_by=None,
    document_link_ids: list[int] | None = None,
) -> WorkOrderDeliverable:
    """تسليم مخرج لأمر العمل مع حفظ لقطة ثابتة غير قابلة للتعديل اللاحق.

    `document_link_ids` (٢١٠-ج، القصة ٣٦): روابطُ مستنداتٍ **موجودةٌ سلفاً**
    (`link_work_order_document`) تُعاد تعليقُها على هذا المُسلَّم. إعادةُ تسليمٍ
    بعد رفضٍ بسبب خطأ الموظف تُعيد **نفس** معرّفات الروابط لا روابطَ جديدة، فيبقى
    مفتاح idempotency لدفتر الاستخدام واحداً ولا يُحتسب المصدر مرتين؛ ربطٌ جديدٌ
    (بمعرّف مستندٍ آخر) هو ما يمثّل طلباً جديداً قابلاً للاحتساب من جديد.
    """
    if kind not in WorkOrderDeliverable.Kind.values:
        raise WorkOrderError("invalid_kind", f"نوع المُسلَّم غير صالح: {kind}")

    payload_copy = copy.deepcopy(payload) if payload else {}
    content_snapshot = {
        "kind": kind,
        "content": content or "",
        "payload": payload_copy,
        "file_url": file_url or "",
        "submitted_at": timezone.now().isoformat(),
        "submitted_by_id": getattr(submitted_by, "pk", None),
    }

    deliv = WorkOrderDeliverable.objects.create(
        tenant=work_order.tenant,
        work_order=work_order,
        kind=kind,
        review_status=WorkOrderDeliverable.ReviewStatus.PENDING,
        content=content or "",
        payload=payload_copy,
        file_url=file_url or "",
        content_snapshot=content_snapshot,
        submitted_by=submitted_by,
    )

    if document_link_ids:
        locked_links = list(
            WorkOrderDocumentLink.objects.select_for_update().filter(
                pk__in=document_link_ids, work_order_id=work_order.pk,
            )
        )
        found_ids = {link.pk for link in locked_links}
        missing = [lid for lid in document_link_ids if lid not in found_ids]
        if missing:
            raise WorkOrderDocumentLinkError(
                "document_link_not_found", f"روابط مستندات غير موجودة لهذا الأمر: {missing}",
            )
        WorkOrderDocumentLink.objects.filter(pk__in=found_ids).update(deliverable=deliv)

    if submitted_by:
        emp = getattr(submitted_by, "platform_employee", None)
        if not emp:
            emp = PlatformEmployee.objects.filter(user=submitted_by).first()
        if emp:
            log_platform_activity(
                employee=emp,
                tenant=work_order.tenant,
                action=PlatformActivityLog.Action.DELIVERABLE_SUBMIT,
                entity_type="deliverable",
                entity_id=deliv.pk,
                description=f"تسليم مُسلَّم لأمر العمل '{work_order.title}'",
                details={"work_order_id": work_order.pk, "kind": kind},
            )

    return deliv


@transaction.atomic
def review_work_order_deliverable(
    *,
    deliverable: WorkOrderDeliverable,
    review_status: str,
    reviewed_by,
    rejection_reason: str = "",
    rejection_category: str = "",
) -> WorkOrderDeliverable:
    """مراجعة مُسلَّم أمر العمل (قبول أو رفض مع سبب صريح).

    `rejection_category` (٢١٠-ج، القصة ١٤) اختياريٌّ هنا على مستوى الخدمة كي لا
    ينكسر مسارٌ قديم كان يرفض بسببٍ نصّيٍّ وحده؛ نقطةُ الكتابة الجديدة في الواجهة
    (`WorkOrderViewSet.review_deliverable`) هي التي تفرضه إلزامياً عند الرفض.
    """
    if review_status not in (
        WorkOrderDeliverable.ReviewStatus.APPROVED,
        WorkOrderDeliverable.ReviewStatus.REJECTED,
    ):
        raise WorkOrderError(
            "invalid_review_status",
            f"حالة المراجعة يجب أن تكون مقبول أو مرفوض: {review_status}",
        )

    if review_status == WorkOrderDeliverable.ReviewStatus.REJECTED and not (rejection_reason and rejection_reason.strip()):
        raise WorkOrderError("rejection_reason_required", "سبب الرفض إلزامي عند رفض المُسلَّم.")

    if rejection_category and rejection_category not in WorkOrderDeliverable.RejectionCategory.values:
        raise WorkOrderError("invalid_rejection_category", f"تصنيف سبب الرفض غير صالح: {rejection_category}")

    deliv_pk = getattr(deliverable, "pk", deliverable)
    locked_deliv = WorkOrderDeliverable.objects.select_for_update().get(pk=deliv_pk)
    locked_deliv.review_status = review_status
    locked_deliv.reviewed_by = reviewed_by
    locked_deliv.reviewed_at = timezone.now()
    locked_deliv.rejection_reason = (rejection_reason or "").strip()
    locked_deliv.rejection_category = rejection_category if review_status == WorkOrderDeliverable.ReviewStatus.REJECTED else ""
    locked_deliv.save(
        update_fields=[
            "review_status",
            "reviewed_by",
            "reviewed_at",
            "rejection_reason",
            "rejection_category",
            "updated_at",
        ]
    )

    if reviewed_by:
        emp = getattr(reviewed_by, "platform_employee", None)
        if not emp:
            emp = PlatformEmployee.objects.filter(user=reviewed_by).first()
        if emp:
            log_platform_activity(
                employee=emp,
                tenant=locked_deliv.tenant,
                action=PlatformActivityLog.Action.DELIVERABLE_REVIEW,
                entity_type="deliverable",
                entity_id=locked_deliv.pk,
                description=f"مراجعة مُسلَّم لأمر العمل: {locked_deliv.get_review_status_display()}",
                details={"work_order_id": locked_deliv.work_order_id, "review_status": review_status},
            )

    return locked_deliv


@transaction.atomic
def add_work_order_comment(
    *,
    work_order: WorkOrder,
    author,
    content: str,
    visibility: str,
) -> WorkOrderComment:
    """إضافة تعليق أو استفسار على أمر العمل مع التحقق الصارم من حقل visibility."""
    if visibility not in (
        WorkOrderComment.Visibility.INTERNAL,
        WorkOrderComment.Visibility.CLIENT_VISIBLE,
    ):
        raise WorkOrderError(
            "visibility_required",
            f"مستوى الظهور (visibility) إلزامي ويجب أن يكون internal أو client_visible: {visibility}",
        )

    if not content or not content.strip():
        raise WorkOrderError("content_required", "نص التعليق إلزامي.")

    if not author:
        raise WorkOrderError("author_required", "كاتب التعليق إلزامي.")

    comment = WorkOrderComment.objects.create(
        tenant=work_order.tenant,
        work_order=work_order,
        author=author,
        content=content.strip(),
        visibility=visibility,
    )

    if author:
        emp = getattr(author, "platform_employee", None)
        if not emp:
            emp = PlatformEmployee.objects.filter(user=author).first()
        if emp:
            log_platform_activity(
                employee=emp,
                tenant=work_order.tenant,
                action=PlatformActivityLog.Action.COMMENT_ADDED,
                entity_type="comment",
                entity_id=comment.pk,
                description=f"إضافة تعليق [{visibility}] على أمر العمل '{work_order.title}'",
                details={"work_order_id": work_order.pk, "visibility": visibility},
            )

    return comment


def list_work_order_comments(
    *,
    work_order: WorkOrder,
    for_client: bool = False,
):
    """استرجاع تعليقات أمر العمل مع حجب التعليقات الداخلية عن الزبون."""
    qs = WorkOrderComment.objects.filter(work_order=work_order).order_by("created_at")
    if for_client:
        qs = qs.filter(visibility=WorkOrderComment.Visibility.CLIENT_VISIBLE)
    return qs


def calculate_work_order_sla(*, work_order: WorkOrder, now=None) -> dict:
    """حساب تفاصيل الأجل الفعلي وحالة تجاوزه (SLA) لأمر العمل."""
    cur_now = now or timezone.now()
    effective_seconds = work_order.calculate_effective_duration_seconds(now=cur_now)
    policy = work_order.policy_snapshot or {}
    sla_hours = policy.get("sla_hours", 24)
    target_seconds = sla_hours * 3600
    is_overdue = effective_seconds > target_seconds

    waiting_total = work_order.waiting_seconds_total
    current_waiting = work_order.open_waiting_seconds(now=cur_now)

    return {
        "received_at": work_order.received_at,
        "approved_at": work_order.approved_at,
        "waiting_seconds_total": waiting_total,
        "current_waiting_seconds": current_waiting,
        "effective_duration_seconds": effective_seconds,
        "sla_hours": sla_hours,
        "target_seconds": target_seconds,
        "is_overdue": is_overdue,
        "deadline_at": work_order.deadline_at,
    }


# ==============================================================================
# المرحلة الرابعة (م٤): مفاتيح القنوات وقناة الاستقبال وIdempotency واحتساب الفوترة
# ==============================================================================

def hash_integration_token(raw_token: str) -> str:
    """تجزئة الرمز الخام لمفتاح القناة باستخدام SHA-256."""
    if not raw_token or not isinstance(raw_token, str):
        return ""
    return hashlib.sha256(raw_token.strip().encode("utf-8")).hexdigest()


@transaction.atomic
def generate_integration_key(
    *,
    tenant: Tenant,
    channel: str = IntegrationKey.Channel.WHATSAPP,
    name: str = "",
    created_by=None,
) -> tuple[IntegrationKey, str]:
    """توليد مفتاح قناة جديد لشركة زبون.

    القواعد:
    1. صف لكل (شركة × قناة). إذا وُجد مفتاح مسبق لنفس القناة والشركة، يُرفع خطأ تعارض.
    2. المفتاح يُخزَّن مهشَّراً فقط (SHA-256)؛ الرمز الخام يظهر مرة واحدة فقط لحظة التوليد.
    3. الخدمة يجب أن تكون نشطة للشركة لتوليد المفتاح.
    """
    tenant_obj = tenant if isinstance(tenant, Tenant) else Tenant.objects.get(pk=tenant)

    if channel not in IntegrationKey.Channel.values:
        raise IntegrationKeyError("invalid_channel", f"قناة الاستقبال غير صالحة: {channel}")

    if not is_service_active(tenant_obj):
        raise IntegrationKeyError(
            "subscription_not_active",
            "خدمة المتابعة والإدخال غير نشطة لهذه الشركة.",
            status_code=403,
        )

    # صفٌّ واحدٌ لكلّ (شركة، قناة) — والفرادةُ **غيرُ مشروطة** فتفرضها MySQL فعلاً،
    # بخلاف `UniqueConstraint(condition=…)` التي تتجاهلها بصمت. ولذلك لا يمكن أن
    # يتعايش صفٌّ مبطَلٌ وآخرُ نشطٌ للقناة نفسِها: **المفتاحُ المبطَل يُعاد إصدارُه على
    # صفِّه** بسرٍّ جديدٍ لا يُنشأ صفٌّ ثانٍ. ولولا ذلك لصارت قناةٌ أُبطل مفتاحُها
    # عاجزةً عن الحصول على مفتاحٍ جديدٍ إلى الأبد.
    raw_token = secrets.token_urlsafe(32)
    token_hash = hash_integration_token(raw_token)

    existing = (
        IntegrationKey.objects.select_for_update()
        .filter(tenant=tenant_obj, channel=channel)
        .first()
    )
    if existing:
        if existing.status == IntegrationKey.Status.ACTIVE:
            raise IntegrationKeyConflict(
                "already_exists",
                f"يوجد مفتاح تكامل نشط مسبق لقناة {channel} لهذه الشركة.",
            )

        # إعادةُ الإصدار على الصفّ نفسِه — وأثرُ الإبطال السابق يُحفَظ ولا يُمحى.
        existing.revocation_history = list(existing.revocation_history or []) + [
            {
                "revoked_at": existing.revoked_at.isoformat() if existing.revoked_at else None,
                "revoked_by_id": existing.revoked_by_id,
                "reason": existing.revocation_reason,
            }
        ]
        existing.token_hash = token_hash
        existing.status = IntegrationKey.Status.ACTIVE
        existing.rotated_at = timezone.now()
        existing.revoked_at = None
        existing.revoked_by = None
        existing.revocation_reason = ""
        if name:
            existing.name = name.strip()
        existing.save(
            update_fields=[
                "token_hash",
                "status",
                "rotated_at",
                "revoked_at",
                "revoked_by",
                "revocation_reason",
                "revocation_history",
                "name",
                "updated_at",
            ]
        )
        return existing, raw_token

    # **والقفلُ لا يُغني هنا**: `select_for_update` على صفٍّ غيرِ موجودٍ لا يقفل شيئاً،
    # فإصداران متزامنان لقناةٍ بكرٍ يمرّان معاً ويصطدمان عند الكتابة. القيدُ في القاعدة
    # هو الحارسُ الحقيقيّ، وواجبُ الخدمة أن تترجم اصطدامَه تعارضاً مفهوماً لا خطأَ ٥٠٠.
    try:
        with transaction.atomic():
            key = IntegrationKey.objects.create(
                tenant=tenant_obj,
                channel=channel,
                token_hash=token_hash,
                status=IntegrationKey.Status.ACTIVE,
                name=name.strip() if name else "",
            )
    except IntegrityError:
        raise IntegrationKeyConflict(
            "already_exists",
            f"يوجد مفتاح تكامل نشط مسبق لقناة {channel} لهذه الشركة.",
        )

    return key, raw_token


@transaction.atomic
def rotate_integration_key(
    *,
    key: IntegrationKey,
    rotated_by=None,
) -> tuple[IntegrationKey, str]:
    """تدوير مفتاح القناة: توليد رمز خام جديد وإبطال القديم فوراً.

    ترتيب القفل: IntegrationKey
    يقبل الجديد ويرفض القديم؛ الرمز الخام الجديد يظهر مرة واحدة فقط.
    """
    key_pk = getattr(key, "pk", key)
    locked_key = IntegrationKey.objects.select_for_update().get(pk=key_pk)

    # **المبطَلُ لا يُدوَّر**: التدويرُ كان يقلب الحالةَ إلى نشطٍ ويمسح `revoked_at`
    # و`revoked_by` و`revocation_reason` — فيُحيي مفتاحاً أُبطل لأنّه تسرّب **ويمحو
    # سببَ إبطاله**، وهو نقضٌ لما تَعِد به الدالّةُ المجاورة: «الصفُّ لا يُحذف لضمان
    # أثر المراجعة». وإعادةُ الإصدار بابُها `generate_integration_key` وهي تحفظ الأثر.
    if locked_key.status == IntegrationKey.Status.REVOKED:
        raise IntegrationKeyError(
            "key_revoked",
            "المفتاح مبطل ولا يُدوَّر — أصدِر مفتاحاً جديداً لهذه القناة.",
        )

    new_raw_token = secrets.token_urlsafe(32)
    new_hash = hash_integration_token(new_raw_token)

    locked_key.token_hash = new_hash
    locked_key.rotated_at = timezone.now()
    locked_key.save(
        update_fields=["token_hash", "rotated_at", "updated_at"]
    )

    return locked_key, new_raw_token


@transaction.atomic
def revoke_integration_key(
    *,
    key: IntegrationKey,
    revoked_by=None,
    reason: str = "",
) -> IntegrationKey:
    """إبطال مفتاح القناة نهائياً.

    ترتيب القفل: IntegrationKey
    الصف لا يُحذف لضمان أثر المراجعة والمساءلة.
    """
    key_pk = getattr(key, "pk", key)
    locked_key = IntegrationKey.objects.select_for_update().get(pk=key_pk)

    if locked_key.status == IntegrationKey.Status.REVOKED:
        raise IntegrationKeyError("already_revoked", "مفتاح التكامل مبطل مسبقاً.")

    locked_key.status = IntegrationKey.Status.REVOKED
    locked_key.revoked_at = timezone.now()
    locked_key.revoked_by = revoked_by
    locked_key.revocation_reason = (reason or "").strip()[:2000]
    locked_key.save(
        update_fields=[
            "status",
            "revoked_at",
            "revoked_by",
            "revocation_reason",
            "updated_at",
        ]
    )

    return locked_key


def authenticate_integration_key(raw_token: str) -> tuple[IntegrationKey | None, str]:
    """مصادقة الرمز الخام لمفتاح القناة والتحقق من حالته.

    يعيد (المفتاح, "ok") أو (None, سبب_الرفض).
    """
    if not raw_token or not isinstance(raw_token, str):
        return None, "missing"

    token_hash = hash_integration_token(raw_token)
    key = (
        IntegrationKey.objects.select_related("tenant")
        .filter(token_hash=token_hash)
        .first()
    )

    if not key:
        return None, "invalid"

    if key.status == IntegrationKey.Status.REVOKED:
        return None, "revoked"

    if key.status != IntegrationKey.Status.ACTIVE:
        return None, "inactive"

    return key, "ok"


@transaction.atomic
def receive_channel_work_order(
    *,
    key: IntegrationKey,
    title: str,
    external_ref: str,
    description: str = "",
    kind: str = WorkOrder.Kind.DATA_ENTRY,
    attachment_ids: list[int] | None = None,
    intake_payload: dict | None = None,
    custom_policy: dict | None = None,
) -> tuple[WorkOrder, bool]:
    """استقبال وقبول أمر عمل من قناة التكامل واحتساب العملية المفوترة تحت قفل.

    ترتيب القفل الصارم: ServiceSubscription -> WorkOrder
    القواعد:
    1. الشركة تُستنتج حصراً من المفتاح (key.tenant).
    2. فرادة (tenant, channel, external_ref) تمنع التكرار (idempotency):
       إعادة إرسال نفس المرجع الخارجي تُعيد أمر العمل نفسه دون إنشاء جديد،
       ودون احتساب عملية ثانية.
    3. الاستقبالُ لا يمسّ consumed_quota: الاحتسابُ بوحدات الدفتر بعد اعتماد
       المُسلَّم وحدَها (`_apply_usage_event_to_quota`).
    """
    clean_ref = str(external_ref or "").strip()
    if not clean_ref:
        raise WorkOrderError("external_ref_required", "حقل المرجع الخارجي (external_ref) إلزامي.")

    clean_title = str(title or "").strip()
    if not clean_title:
        clean_title = f"طلب من قناة {key.get_channel_display()} ({clean_ref})"

    if kind not in WorkOrder.Kind.values:
        raise WorkOrderError("invalid_kind", f"نوع أمر العمل غير صالح: {kind}")

    # 1. قفل اشتراك الخدمة للتأكد من نشاطه وحماية عداد العمليات
    subscription = (
        ServiceSubscription.objects.select_for_update()
        .filter(tenant_id=key.tenant_id)
        .first()
    )
    if not is_service_subscription_eligible(subscription):
        raise PlatformOpsError(
            "subscription_not_active",
            "خدمة المتابعة والإدخال غير نشطة لهذه الشركة.",
            status_code=403,
        )

    # 2. فحص idempotency تحت قفل الاشتراك لتجنب التكرار المتزامن
    existing_wo = WorkOrder.objects.filter(
        tenant_id=key.tenant_id,
        channel=key.channel,
        external_ref=clean_ref,
    ).first()

    if existing_wo:
        # إعادة نفس أمر العمل دون احتساب عملية ثانية
        return existing_wo, False

    # 3. لا احتسابَ عند الاستقبال (D-4، قرار المالك): الزبونُ يُفوتَر بوحدات
    # المستندات بعد اعتماد المُسلَّم وحدَها (`_apply_usage_event_to_quota`). كانت
    # هنا زيادةُ `consumed_quota` بواحد، فيُفوتَر أمرُ القناة مرّتين: عند وصوله
    # ثمّ بوحدات دفتره. ولا شيءَ عند الاستقبال يُنفِذ حدّاً بالعدّاد — الأهليّةُ
    # أعلاه حالةُ الاشتراك لا استهلاكُه — فانتقل إشعارُ التجاوز مع الاستهلاك.

    # 4. إنشاء أمر العمل الجديد
    rec_at = timezone.now()
    policy_snapshot = resolve_policy_snapshot_for_work_order(kind, custom_policy)
    sla_hours = policy_snapshot.get("sla_hours", 24)
    deadline_at = rec_at + datetime.timedelta(hours=sla_hours)

    work_order = WorkOrder.objects.create(
        tenant=key.tenant,
        title=clean_title,
        description=description.strip() if description else "",
        kind=kind,
        source=WorkOrder.Source.CHANNEL,
        channel=key.channel,
        external_ref=clean_ref,
        integration_key=key,
        status=WorkOrder.Status.RECEIVED,
        received_at=rec_at,
        policy_snapshot=policy_snapshot,
        deadline_at=deadline_at,
        intake_payload=intake_payload or {},
        attachment_ids=attachment_ids or [],
    )

    # تحديث وقت آخر استخدام للمفتاح
    key.last_used_at = rec_at
    key.save(update_fields=["last_used_at"])

    return work_order, True


# ==============================================================================
# المرحلة الخامسة (م٥): المقاييس الستة، ملفات السياسات، الدرجة المركبة، واللقطات الشهرية
# ==============================================================================

# محاور التقييم الرسمية الخمسة حرفياً وفق #207 §8 و#203
AXIS_KPI_RESULTS = "kpi_results"                  # محور نتائج الأداء والـKPI (الإنتاجية المنجزة) - 30%
AXIS_QUALITY = "quality"                          # محور الجودة (نسبة القبول من أول مراجعة) - 25%
AXIS_CUSTOMER_RATING = "customer_rating"          # محور تقييم الزبون (المرحلة السابعة §١٠) - 20%
AXIS_SLA_COMPLIANCE = "sla_compliance"            # محور الالتزام بالأجل - 15%
AXIS_ATTENDANCE_REGULARITY = "attendance_regularity"  # محور الحضور والانضباط الفعلي - 10%

# توافق رجعي مع التسميات السابقة
AXIS_PRODUCTIVITY = AXIS_KPI_RESULTS
AXIS_ATTENDANCE = AXIS_ATTENDANCE_REGULARITY

# المقاييس التشخيصية القديمة تبقى كثوابت لمن يستوردها ولكن ليست محاور رسمية
AXIS_SPEED_EFFICIENCY = "speed_efficiency"
AXIS_SALES_VALUE = "sales_value"

ALL_PERFORMANCE_AXES = (
    AXIS_KPI_RESULTS,
    AXIS_QUALITY,
    AXIS_CUSTOMER_RATING,
    AXIS_SLA_COMPLIANCE,
    AXIS_ATTENDANCE_REGULARITY,
)

DEFAULT_AXIS_WEIGHTS: dict[str, Decimal] = {
    AXIS_KPI_RESULTS: Decimal("30.00"),
    AXIS_QUALITY: Decimal("25.00"),
    AXIS_CUSTOMER_RATING: Decimal("20.00"),
    AXIS_SLA_COMPLIANCE: Decimal("15.00"),
    AXIS_ATTENDANCE_REGULARITY: Decimal("10.00"),
}

# المقاييس الستة — قائمة مغلقة لأوامر العمل ومُسلَّماتها (والتقييم محورٌ لا مقياس أمر عمل)
METRIC_FIRST_TIME_APPROVAL = "first_time_approval_rate"  # نسبة القبول من أول مراجعة
METRIC_SLA_COMPLIANCE = "sla_compliance_rate"            # الالتزام بالأجل
METRIC_COMPLETED_WORK_VOLUME = "completed_work_volume"    # الإنتاجية المنجزة
METRIC_REWORK_RATE = "rework_rate"                        # معدل إعادة العمل (تشخيصي منفصل لا يخصم)
METRIC_PROCESSED_SALES_VALUE = "processed_sales_value"    # قيمة مبيعات عالجها (مؤشر عرض لا استحقاق)
METRIC_AVERAGE_HANDLING_TIME = "average_handling_time"    # متوسط سرعة الإنجاز

ALL_SIX_METRICS = (
    METRIC_FIRST_TIME_APPROVAL,
    METRIC_SLA_COMPLIANCE,
    METRIC_COMPLETED_WORK_VOLUME,
    METRIC_REWORK_RATE,
    METRIC_PROCESSED_SALES_VALUE,
    METRIC_AVERAGE_HANDLING_TIME,
)

# ==============================================================================
# محاور سياسة تقييم الـpilot (210-D، §٥) — أربعة محاور مستقلة عن #207 عمداً.
#
# **لا تُخلط بـALL_PERFORMANCE_AXES/DEFAULT_AXIS_WEIGHTS أعلاه**: تلك محاور
# #207 الخمسة القديمة وتبقى دون تعديل (§١٣: لا يُعاد بناء لقطاتها ولا يتغيّر
# معناها بأثر رجعي). هذه سياسةٌ جديدة تُقاس بصيغٍ مختلفة تماماً (دفتر الاستخدام
# وتصنيف الرفض بدل عدّ أوامر العمل المعتمدة)، فسُمّيت محاورها بأسماء مختلفة
# عمداً («quality_accuracy» لا «quality») كي لا يظن قارئ policy_snapshot/axes_data
# أنّ رقماً من نظامٍ يقارَن مباشرة برقمٍ من الآخر.
# ==============================================================================
PILOT_AXIS_TASK_COMPLETION = "task_completion"      # إنجاز العمل المقبول - 40%
PILOT_AXIS_QUALITY = "quality_accuracy"             # الدقة والجودة - 30%
PILOT_AXIS_SLA = "sla_adherence"                    # الالتزام بالـSLA - 20%
PILOT_AXIS_SATISFACTION = "customer_satisfaction"   # رضا العملاء - 10%

ALL_PILOT_PERFORMANCE_AXES = (
    PILOT_AXIS_TASK_COMPLETION,
    PILOT_AXIS_QUALITY,
    PILOT_AXIS_SLA,
    PILOT_AXIS_SATISFACTION,
)

DEFAULT_PILOT_AXIS_WEIGHTS: dict[str, Decimal] = {
    PILOT_AXIS_TASK_COMPLETION: Decimal("40.00"),
    PILOT_AXIS_QUALITY: Decimal("30.00"),
    PILOT_AXIS_SLA: Decimal("20.00"),
    PILOT_AXIS_SATISFACTION: Decimal("10.00"),
}


def redistribute_axis_weights(
    raw_weights: dict[str, Decimal | float | int | str],
    applicable_axes: set[str],
    all_axes: tuple[str, ...] = ALL_PERFORMANCE_AXES,
    default_weights: dict[str, Decimal] | None = None,
) -> dict[str, Decimal]:
    """إعادة توزيع الأوزان على المحاور المنطبقة بالتناسب ليكون المجموع 100.00% بالضبط.

    القاعدة:
    - المحور غير المنطبق يُسقط ويعاد توزيع وزنه على الباقي.
    - المجموع يبقى 100% بالضبط دون أي كسور تقريب ضائعة؛ يُضاف فرق التقريب للمحور الأكبر وزناً.

    `all_axes`/`default_weights` توسيعٌ (210-D) يسمح بإعادة استعمال المنطق نفسه
    لعوالم محاورَ أخرى (محاور الـpilot الأربعة) بلا تكرار الخوارزمية — الاستدعاء
    القديم بلا هذين المعطيين يعمل بالضبط كما كان (محاور #207 الخمسة).
    """
    default_weights = default_weights if default_weights is not None else DEFAULT_AXIS_WEIGHTS
    # **محورٌ منطبقٌ غائبٌ عن أوزان السياسة يأخذ وزنَه الافتراضيَّ لا صفراً**: كان
    # `axis in raw_weights` يُسقطه من التوزيع فيبقى «منطبقاً» بوزنٍ صفريّ — المجموعُ
    # يبقى ١٠٠ فيمرّ الاختبارُ المفروض، والتفصيلُ يعرض محوراً منطبقاً لا يساهم بشيء.
    applicable = [axis for axis in all_axes if axis in applicable_axes]
    if not applicable:
        return {}

    def _weight_of(axis: str) -> Decimal:
        raw = raw_weights.get(axis)
        if raw is None:
            if axis == AXIS_KPI_RESULTS:
                raw = raw_weights.get("productivity")
            elif axis == AXIS_ATTENDANCE_REGULARITY:
                raw = raw_weights.get("attendance")
        if raw is None:
            raw = default_weights.get(axis, Decimal("0.00"))
        try:
            return Decimal(str(raw))
        except (InvalidOperation, TypeError, ValueError):
            return default_weights.get(axis, Decimal("0.00"))

    weights_dec = {axis: _weight_of(axis) for axis in applicable}
    total_w = sum(weights_dec.values())

    if total_w <= Decimal("0.00"):
        n = Decimal(len(applicable))
        base = (Decimal("100.00") / n).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        res = {axis: base for axis in applicable}
        diff = Decimal("100.00") - sum(res.values())
        if diff:
            res[applicable[0]] += diff
        return res

    result: dict[str, Decimal] = {}
    for axis in applicable:
        w_norm = (weights_dec[axis] / total_w * Decimal("100.00")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        result[axis] = w_norm

    diff = Decimal("100.00") - sum(result.values())
    if diff != Decimal("0.00"):
        max_axis = max(result, key=lambda k: (result[k], k))
        result[max_axis] += diff

    return result


def resolve_policy_profile_for_employee(employee: PlatformEmployee) -> PolicyProfile | None:
    """استرجاع ملف السياسة النشط لتخصص موظف المنصة."""
    if not employee or not employee.specialty:
        return None
    return PolicyProfile.objects.filter(
        specialty=employee.specialty,
        is_active=True,
    ).first()


def get_default_policy_dict(specialty: str = "") -> dict:
    """الحصول على قاموس السياسة الافتراضية للمنصة عند غياب ملف مخصص."""
    return {
        "specialty": specialty,
        "name": "السياسة الافتراضية للمنصة",
        "weights": {k: float(v) for k, v in DEFAULT_AXIS_WEIGHTS.items()},
        "targets": {
            "capacity_target": 100,
            "sales_target": None,
            "quality_target_pct": 95,
            "sla_target_pct": 95,
        },
        "sla_hours_by_kind": copy.deepcopy(DEFAULT_WORK_ORDER_SLA_POLICY.get("sla_hours_by_kind", {})),
        "min_sample_size": 5,
        "default_sla_hours": 24,
    }


#: مفاتيحُ القيمة الماليّة المقبولةُ في تقرير المُسلَّم المنظَّم.
SALES_VALUE_PAYLOAD_KEYS = ("sales_value", "total_sales", "invoice_total", "deal_value", "amount")


def _extract_work_order_sales_value(work_order: WorkOrder) -> Decimal:
    """«قيمةُ مبيعاتٍ عالجها» — **من مُسلَّمٍ اعتُمد، لا من حمولة الزبون**.

    كانت الدالّةُ تقرأ `intake_payload` أوّلاً، وهو JSON يكتبه المرسِلُ عبر القناة.
    ومنذ م٤ صار `amount` **مسموحاً** في الحمولة عن قصد، لأنّ الفاتورةَ تحمله بطبيعتها
    وردُّها كان يُبطل القناة. فاجتماعُ القرارين يفتح ثغرةً حقيقيّة: **حاملُ مفتاح
    القناة يرفع درجةَ موظّفٍ بكتابة رقمٍ أكبر** — ومقياسُ أداءٍ يمليه الطرفُ المقيَّسُ
    لصالحه ليس مقياساً.

    والمصدرُ هنا مُسلَّماتُ الموظّف التي **راجعها غيرُه واعتمدها** (`approved`): رقمٌ
    كتبه موظّفُنا ووقّع عليه مراجعٌ ثانٍ. وهذا يوافق المواصفة: «مؤشّرُ عرضٍ لا استحقاق»،
    و«كلُّ عمليّةٍ تبقى داخل مبيعات الشركة ومحاسبتها» — لا في حمولةٍ خارجيّة.
    """
    total = Decimal("0.00")
    for deliv in work_order.deliverables.all():
        if deliv.review_status != WorkOrderDeliverable.ReviewStatus.APPROVED:
            continue
        payload = deliv.payload or {}
        if not isinstance(payload, dict):
            continue
        # قيمةٌ واحدةٌ لكلّ مُسلَّم (أوّلُ مفتاحٍ يحمل رقماً موجباً)، **ومجموعُها** عبر
        # المُسلَّمات — لا أوّلُ قيمةٍ ثمّ توقُّف، وإلا خالف الرقمُ اسمَه «مجموع».
        for key in SALES_VALUE_PAYLOAD_KEYS:
            val = payload.get(key)
            if val is None:
                continue
            try:
                dec = Decimal(str(val))
            except (InvalidOperation, TypeError, ValueError):
                continue
            if dec > 0:
                total += dec
                break
    return total


def calculate_employee_performance(
    *,
    employee: PlatformEmployee,
    period_year: int | None = None,
    period_month: int | None = None,
    date_from: datetime.date | None = None,
    date_to: datetime.date | None = None,
    policy_dict: dict | None = None,
) -> dict:
    """حساب أداء موظف المنصة عبر المقاييس الستة والمحاور الخمسة والدرجة المركبة.

    القواعد الصارمة (م٥):
    1. الاستعلام العابر للشركات مشروع ومحصور بالشركات المشتقة من الارتباطات (Engagement) فقط.
    2. العرض والدخول لا يُعدّان عملاً إطلاقاً؛ الإنجاز يُحسب فقط لأوامر العمل المعتمدة (approved_at).
    3. الإنشاء لا يدخل الأداء إلا بعد الاعتماد (لا عند التسليم).
    4. الإلغاء (cancelled) لا يعاقب آلياً بل يظهر معدل إعادة عمل منفصلاً كمعيار تشخيصي.
    5. الجودة اسمها الصادق «نسبة القبول من أول مراجعة» وتُعرض بمقام معلن وحجم عينة.
    6. الرقم المالي اسمه «قيمة مبيعات عالجها» كمؤشر عرض لا استحقاق.
    7. العينة الناقصة (< min_sample_size) تُخرج الموظف من الترتيب وتُعيد حالة 'insufficient_data'
       مع composite_score=None صراحة وليس رقماً مضللاً.
    8. المحور غير المنطبق يُسقط ويُعاد توزيع وزنه بالتناسب مع بقاء المجموع 100% بالضبط.
    9. الفلترة الزمنية عبر core.date_ranges ولا وجود لـ __date إطلاقاً.
    """
    # 1. تحديد النطاق الزمني عبر date_from و date_to
    if period_year is not None and period_month is not None:
        start_date = datetime.date(period_year, period_month, 1)
        _, last_day = calendar.monthrange(period_year, period_month)
        end_date = datetime.date(period_year, period_month, last_day)
    else:
        start_date = date_from
        end_date = date_to

    # 2. الشركات تُشتق حصراً من الارتباطات (Engagement)
    #
    # **وبلا فلترِ حالة، عن قصد**: هذا قياسُ ماضٍ لا بوّابةُ وصول. عملٌ أنجزه الموظّفُ
    # في شركةٍ انتهى ارتباطُه بها اليومَ يبقى عملاً أنجزه، وإسقاطُه يُفقد الشهرَ الملتقَط
    # نصفَه. أمّا **الوصولُ** فمحروسٌ بالارتباط النشط وحدَه في `WorkOrderViewSet`.
    engaged_tenant_ids = list(
        Engagement.objects.filter(employee=employee).values_list("tenant_id", flat=True)
    )

    # أوامر العمل للموظف ضمن شركات ارتباطاته المشروعة فقط
    base_wo_qs = WorkOrder.objects.filter(
        assignee=employee,
        tenant_id__in=engaged_tenant_ids,
    )

    # أوامر العمل المعتمدة فعلياً (الإنشاء والتسليم غير المعتمد لا يدخلان في الأداء)
    approved_wo_qs = base_wo_qs.filter(
        status__in=[WorkOrder.Status.APPROVAL, WorkOrder.Status.CLOSED],
        approved_at__isnull=False,
    )
    if start_date or end_date:
        approved_wo_qs = filter_local_date_range(
            approved_wo_qs, "approved_at", date_from=start_date, date_to=end_date
        )

    # أوامر العمل الملغاة (لمعدل إعادة العمل المنفصل)
    # **بـ`cancelled_at` لا `updated_at`**: الثاني `auto_now`، فلمسةٌ لاحقةٌ لصفٍّ ملغىً
    # تنقله بين الشهور ويتغيّر معدّلُ إعادة العمل لشهرٍ التُقطت لقطتُه — واللقطةُ يُفترَض
    # أنّها مجمَّدة. وبه أيضاً يصير طرفا الكسر على ساعتَي **حدثٍ** لا ساعةِ حدثٍ وساعةِ تعديل.
    cancelled_wo_qs = base_wo_qs.filter(
        status=WorkOrder.Status.CANCELLED, cancelled_at__isnull=False
    )
    if start_date or end_date:
        cancelled_wo_qs = filter_local_date_range(
            cancelled_wo_qs, "cancelled_at", date_from=start_date, date_to=end_date
        )

    # `prefetch_related` لا `select_related`: المُسلَّماتُ علاقةٌ عكسيّةٌ متعدّدة،
    # وبدونها يُصدِر حسابُ القيمة الماليّة استعلاماً لكلّ أمرِ عمل.
    completed_orders = list(approved_wo_qs.prefetch_related("deliverables"))
    sample_size = len(completed_orders)
    cancelled_count = cancelled_wo_qs.count()
    total_processed = sample_size + cancelled_count

    # 3. إعداد السياسة والمستهدفات
    if policy_dict is None:
        p_profile = resolve_policy_profile_for_employee(employee)
        if p_profile:
            policy_dict = {
                "specialty": p_profile.specialty,
                "name": p_profile.name,
                "weights": p_profile.weights or {k: float(v) for k, v in DEFAULT_AXIS_WEIGHTS.items()},
                "targets": p_profile.targets or {},
                "sla_hours_by_kind": p_profile.sla_hours_by_kind or {},
                "min_sample_size": p_profile.min_sample_size,
            }
        else:
            policy_dict = get_default_policy_dict(employee.specialty)

    min_sample_size = int(policy_dict.get("min_sample_size", 5))
    raw_weights = policy_dict.get("weights") or {k: float(v) for k, v in DEFAULT_AXIS_WEIGHTS.items()}
    targets = policy_dict.get("targets") or {}

    # 4. حساب المقاييس الستة
    # مقياس 1: نسبة القبول من أول مراجعة (First-Time Approval Rate)
    # أمر العمل معتمد من أول مراجعة إذا لم يُرفض أي من مُسلَّماته
    order_ids = [wo.id for wo in completed_orders]
    rejected_order_ids = set(
        WorkOrderDeliverable.objects.filter(
            work_order_id__in=order_ids,
            review_status=WorkOrderDeliverable.ReviewStatus.REJECTED,
        ).values_list("work_order_id", flat=True)
    )
    first_time_approved_count = len([wo for wo in completed_orders if wo.id not in rejected_order_ids])
    if sample_size > 0:
        first_time_rate = (Decimal(first_time_approved_count) / Decimal(sample_size) * Decimal("100.00")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    else:
        first_time_rate = Decimal("0.00")

    metric_first_time = {
        "name": "نسبة القبول من أول مراجعة",
        "key": METRIC_FIRST_TIME_APPROVAL,
        "numerator": first_time_approved_count,
        "denominator": sample_size,
        "sample_size": sample_size,
        "rate": first_time_rate,
        "rate_pct": float(first_time_rate),
    }

    # مقياس 2: الالتزام بالأجل (SLA Compliance Rate)
    sla_met_count = 0
    total_effective_seconds = 0
    total_sla_target_seconds = 0
    for wo in completed_orders:
        sla_info = calculate_work_order_sla(work_order=wo)
        if not sla_info["is_overdue"]:
            sla_met_count += 1
        total_effective_seconds += sla_info["effective_duration_seconds"]
        total_sla_target_seconds += sla_info["target_seconds"]

    if sample_size > 0:
        sla_compliance_rate = (Decimal(sla_met_count) / Decimal(sample_size) * Decimal("100.00")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    else:
        sla_compliance_rate = Decimal("0.00")

    metric_sla = {
        "name": "الالتزام بالأجل",
        "key": METRIC_SLA_COMPLIANCE,
        "numerator": sla_met_count,
        "denominator": sample_size,
        "sample_size": sample_size,
        "rate": sla_compliance_rate,
        "rate_pct": float(sla_compliance_rate),
    }

    # مقياس 3: الإنتاجية المنجزة (Completed Work Volume)
    # مستهدف السعة من الموظف أو السياسة
    capacity_target_val = targets.get("capacity_target") or employee.capacity_target or Decimal("100.00")
    try:
        capacity_target_dec = Decimal(str(capacity_target_val))
    except Exception:
        capacity_target_dec = Decimal("100.00")

    if capacity_target_dec > Decimal("0.00"):
        volume_rate = min(
            Decimal("100.00"),
            (Decimal(sample_size) / capacity_target_dec * Decimal("100.00")),
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    else:
        volume_rate = Decimal("100.00")

    metric_volume = {
        "name": "الإنتاجية المنجزة",
        "key": METRIC_COMPLETED_WORK_VOLUME,
        "numerator": sample_size,
        # المقامُ المعلَن هو القاسمُ نفسُه: `int()` كان يعرض ٢٠ ويقسم على ٢٠٫٥٠
        "denominator": float(capacity_target_dec),
        "sample_size": sample_size,
        "rate": volume_rate,
        "rate_pct": float(volume_rate),
    }

    # مقياس 4: معدل إعادة العمل (Rework Rate) — تشخيصي منفصل لا يُخصم من الدرجة
    if total_processed > 0:
        rework_rate = (Decimal(cancelled_count) / Decimal(total_processed) * Decimal("100.00")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    else:
        rework_rate = Decimal("0.00")

    metric_rework = {
        "name": "معدل إعادة العمل",
        "key": METRIC_REWORK_RATE,
        "numerator": cancelled_count,
        "denominator": total_processed,
        "sample_size": total_processed,
        "rate": rework_rate,
        "rate_pct": float(rework_rate),
        "is_diagnostic_only": True,
    }

    # مقياس 5: قيمة مبيعات عالجها (Processed Sales Value) — مؤشر عرض لا استحقاق
    total_sales_value = Decimal("0.00")
    sales_orders_count = 0
    for wo in completed_orders:
        s_val = _extract_work_order_sales_value(wo)
        if s_val > Decimal("0.00") or wo.kind == WorkOrder.Kind.SALES:
            sales_orders_count += 1
            total_sales_value += s_val

    sales_target_val = targets.get("sales_target")
    sales_target_dec = None
    if sales_target_val is not None:
        try:
            sales_target_dec = Decimal(str(sales_target_val))
        except Exception:
            sales_target_dec = None

    if sales_target_dec and sales_target_dec > Decimal("0.00"):
        sales_score = min(
            Decimal("100.00"),
            (total_sales_value / sales_target_dec * Decimal("100.00")),
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    else:
        sales_score = Decimal("100.00") if total_sales_value > Decimal("0.00") else Decimal("0.00")

    metric_sales = {
        "name": "قيمة مبيعات عالجها",
        "key": METRIC_PROCESSED_SALES_VALUE,
        "numerator": float(total_sales_value),
        "denominator": float(sales_target_dec) if sales_target_dec else None,
        "sample_size": sales_orders_count,
        "total_value": total_sales_value,
        "is_display_only": True,
    }

    # مقياس 6: متوسط سرعة الإنجاز (Average Handling Time)
    if sample_size > 0:
        avg_handling_seconds = int(total_effective_seconds / sample_size)
    else:
        avg_handling_seconds = 0

    if total_sla_target_seconds > 0 and total_effective_seconds > 0:
        # الكفاءة: إذا كان الزمن الفعلي أقل من المستهدف فالكفاءة 100%
        speed_efficiency_score = min(
            Decimal("100.00"),
            (Decimal(total_sla_target_seconds) / Decimal(total_effective_seconds) * Decimal("100.00")),
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    elif sample_size > 0:
        speed_efficiency_score = Decimal("100.00")
    else:
        speed_efficiency_score = Decimal("0.00")

    metric_speed = {
        "name": "متوسط سرعة الإنجاز",
        "key": METRIC_AVERAGE_HANDLING_TIME,
        "numerator": total_effective_seconds,
        "denominator": sample_size,
        "sample_size": sample_size,
        "average_seconds": avg_handling_seconds,
        "efficiency_score": speed_efficiency_score,
    }

    all_metrics = {
        METRIC_FIRST_TIME_APPROVAL: metric_first_time,
        METRIC_SLA_COMPLIANCE: metric_sla,
        METRIC_COMPLETED_WORK_VOLUME: metric_volume,
        METRIC_REWORK_RATE: metric_rework,
        METRIC_PROCESSED_SALES_VALUE: metric_sales,
        METRIC_AVERAGE_HANDLING_TIME: metric_speed,
    }

    # 5. تحديد المحاور المنطبقة وإعادة توزيع الأوزان (المحاور الخمسة الرسمية وفق #207 §8 و#203)
    applicable_axes: set[str] = set()
    axis_raw_scores: dict[str, Decimal] = {}

    # 1) محور نتائج الأداء والـKPI (الإنتاجية المنجزة) - 30%
    applicable_axes.add(AXIS_KPI_RESULTS)
    axis_raw_scores[AXIS_KPI_RESULTS] = volume_rate

    # 2) محور الجودة (نسبة القبول من أول مراجعة) - 25%
    applicable_axes.add(AXIS_QUALITY)
    axis_raw_scores[AXIS_QUALITY] = first_time_rate

    # 3) محور الالتزام بالأجل - 15%
    applicable_axes.add(AXIS_SLA_COMPLIANCE)
    axis_raw_scores[AXIS_SLA_COMPLIANCE] = sla_compliance_rate

    # 4) محور الحضور والانضباط الفعلي - 10%
    # ينطبق من صفوف الحضور الفعلية (hr.AttendanceDay) للموظف ضمن شركات ارتباطاته وفترته.
    # الحالات المجدولة: حاضر (present)، متأخر (late)، غائب (absent).
    # الدرجة = حاضر / (حاضر + متأخر + غائب) * 100، محصورة بين 0 و100.
    # إن لم توجد أيام حضور مجدولة، يُسقط المحور ويُعاد توزيع وزنه (10%) بالتناسب.
    attendance_base_qs = AttendanceDay.objects.filter(
        employee__user=employee.user,
        tenant_id__in=engaged_tenant_ids,
    )
    if start_date:
        attendance_base_qs = attendance_base_qs.filter(date__gte=start_date)
    if end_date:
        attendance_base_qs = attendance_base_qs.filter(date__lte=end_date)

    scheduled_qs = attendance_base_qs.filter(
        status__in=[
            AttendanceDay.STATUS_PRESENT,
            AttendanceDay.STATUS_LATE,
            AttendanceDay.STATUS_ABSENT,
        ]
    )
    att_agg = scheduled_qs.aggregate(
        scheduled_count=models.Count("id"),
        present_count=models.Count("id", filter=models.Q(status=AttendanceDay.STATUS_PRESENT)),
    )
    scheduled_count = att_agg["scheduled_count"] or 0
    present_count = att_agg["present_count"] or 0
    if scheduled_count > 0:
        attendance_score = min(
            Decimal("100.00"),
            max(
                Decimal("0.00"),
                (Decimal(present_count) / Decimal(scheduled_count) * Decimal("100.00")),
            ),
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        applicable_axes.add(AXIS_ATTENDANCE_REGULARITY)
        axis_raw_scores[AXIS_ATTENDANCE_REGULARITY] = attendance_score

    # 5) محور تقييم الزبون (المرحلة السابعة §١٠) - 20%
    # ينطبق فقط إن كانت عينة تقييمات الموظف في الفترة >= min_sample_size (من PolicyProfile)
    # ودونها يُسقط ويُعاد توزيع وزنه بالتناسب مع بقية المحاور.
    ratings_base_qs = DailyRating.objects.filter(
        employee=employee,
        tenant_id__in=engaged_tenant_ids,
    )
    if start_date:
        ratings_base_qs = ratings_base_qs.filter(service_date__gte=start_date)
    if end_date:
        ratings_base_qs = ratings_base_qs.filter(service_date__lte=end_date)
    ratings_sample_size = ratings_base_qs.count()
    if ratings_sample_size >= min_sample_size:
        avg_stars = ratings_base_qs.aggregate(Avg("stars"))["stars__avg"] or 0.0
        rating_score = (
            (Decimal(str(avg_stars)) / Decimal("5.00")) * Decimal("100.00")
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        applicable_axes.add(AXIS_CUSTOMER_RATING)
        axis_raw_scores[AXIS_CUSTOMER_RATING] = rating_score

    # إذا كانت السياسة تحدد أوزاناً صفرية لمحور معين، يُسقط المحور
    for axis in list(applicable_axes):
        w = raw_weights.get(axis)
        if w is None and axis == AXIS_KPI_RESULTS:
            w = raw_weights.get("productivity")
        elif w is None and axis == AXIS_ATTENDANCE_REGULARITY:
            w = raw_weights.get("attendance")
        if w is not None:
            try:
                declared = Decimal(str(w))
                if declared <= Decimal("0.00"):
                    applicable_axes.remove(axis)
            except (InvalidOperation, TypeError, ValueError):
                pass

    # إعادة توزيع الأوزان لضمان أن المجموع 100.00% بالضبط
    redistributed_weights = redistribute_axis_weights(raw_weights, applicable_axes)

    axes_breakdown = {}
    weighted_sum = Decimal("0.00")
    for axis in ALL_PERFORMANCE_AXES:
        is_app = axis in applicable_axes
        w = redistributed_weights.get(axis, Decimal("0.00"))
        sc = axis_raw_scores.get(axis, Decimal("0.00"))
        contrib = (w * sc / Decimal("100.00")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if is_app:
            weighted_sum += contrib
        axes_breakdown[axis] = {
            "applicable": is_app,
            "weight": w,
            "weight_pct": float(w),
            "score": sc,
            "score_pct": float(sc),
            "weighted_contribution": contrib,
        }

    # 6. فحص كفاية العينة وتحديد الحالة والدرجة المركبة
    if sample_size < min_sample_size:
        status = PerformanceSnapshot.Status.INSUFFICIENT_DATA
        composite_score = None
        status_message = "بيانات غير كافية"
    else:
        status = PerformanceSnapshot.Status.CALCULATED
        composite_score = min(Decimal("100.00"), max(Decimal("0.00"), weighted_sum)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        status_message = "محسوبة"

    return {
        "status": status,
        "status_message": status_message,
        "composite_score": composite_score,
        "sample_size": sample_size,
        "min_sample_size": min_sample_size,
        "rework_rate": rework_rate,
        "processed_sales_value": total_sales_value,
        "metrics": all_metrics,
        "axes": axes_breakdown,
        "weights_sum": sum(redistributed_weights.values()),
        "policy_used": policy_dict,
    }


def rank_employees_performance(
    *,
    employees: list[PlatformEmployee] | None = None,
    period_year: int | None = None,
    period_month: int | None = None,
    date_from: datetime.date | None = None,
    date_to: datetime.date | None = None,
) -> list[dict]:
    """ترتيب موظفي المنصة وفق أدائهم مع استبعاد العينات الناقصة من الترتيب الرقمي.

    القاعدة الصارمة:
    - العينة الناقصة (< min_sample_size) تُخرج الموظف من الترتيب (rank = None).
    - الموظفون الذين لديهم بيانات كافية يرتبون تصاعدياً برقم ترتيب رسمي (1, 2, 3...).
    """
    if employees is None:
        employees = list(
            PlatformEmployee.objects.select_related("user").filter(
                status=PlatformEmployee.Status.ACTIVE
            )
        )

    calculated_list = []
    insufficient_list = []

    for emp in employees:
        perf = calculate_employee_performance(
            employee=emp,
            period_year=period_year,
            period_month=period_month,
            date_from=date_from,
            date_to=date_to,
        )
        entry = {
            "employee_id": emp.id,
            "employee_name": str(emp.user),
            "specialty": emp.specialty,
            "performance": perf,
        }
        if perf["status"] == PerformanceSnapshot.Status.CALCULATED and perf["composite_score"] is not None:
            calculated_list.append(entry)
        else:
            entry["rank"] = None
            insufficient_list.append(entry)

    # ترتيب المحسوبين تنازلياً حسب الدرجة المركبة
    calculated_list.sort(key=lambda x: x["performance"]["composite_score"], reverse=True)
    for index, entry in enumerate(calculated_list, start=1):
        entry["rank"] = index

    return calculated_list + insufficient_list


def _make_json_safe(obj):
    """تحويل أي كائن Decimal أو كائنات غير قابلة للتسلسل إلى أنواع قياسية لـ JSON."""
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, dict):
        return {k: _make_json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_make_json_safe(v) for v in obj]
    return obj


@transaction.atomic
def capture_performance_snapshot(
    *,
    employee: PlatformEmployee,
    period_year: int,
    period_month: int,
    captured_by=None,
    force_refresh: bool = False,
) -> PerformanceSnapshot:
    """التقاط لقطة أداء شهرية لموظف منصة (عملية idempotent).

    ترتيب القفل الصارم: PlatformEmployee
    القواعد:
    1. القفل على PlatformEmployee لمنع إنشاء لقطتين متزامنتين لنفس الموظف والشهر.
    2. فرادة (employee, period_year, period_month) تضمن عدم وجود تكرار.
    3. إذا وُجدت لقطة سابقة ولم يُطلب force_refresh: تُعاد اللقطة السابقة كما هي (Idempotent).
    4. اللقطة تحفظ نسخة مجمدة من السياسة والأوزان السارية وقت الالتقاط (policy_snapshot).
       تعديل PolicyProfile لاحقاً لا يغير شهراً تم التقاطه.
    """
    emp_pk = getattr(employee, "pk", employee)
    # قفل موظف المنصة وفق ترتيب الأقفال المعلن
    locked_emp = PlatformEmployee.objects.select_for_update().get(pk=emp_pk)

    existing = PerformanceSnapshot.objects.filter(
        employee=locked_emp,
        period_year=period_year,
        period_month=period_month,
    ).first()

    if existing and not force_refresh:
        return existing

    # استخراج ملف السياسة النشط
    p_profile = resolve_policy_profile_for_employee(locked_emp)
    if p_profile:
        policy_dict = {
            "specialty": p_profile.specialty,
            "name": p_profile.name,
            "weights": p_profile.weights or {k: float(v) for k, v in DEFAULT_AXIS_WEIGHTS.items()},
            "targets": p_profile.targets or {},
            "sla_hours_by_kind": p_profile.sla_hours_by_kind or {},
            "min_sample_size": p_profile.min_sample_size,
        }
    else:
        policy_dict = get_default_policy_dict(locked_emp.specialty)

    # حساب الأداء للشهر المعني
    perf_result = calculate_employee_performance(
        employee=locked_emp,
        period_year=period_year,
        period_month=period_month,
        policy_dict=policy_dict,
    )

    now = timezone.now()
    if existing and force_refresh:
        existing.status = perf_result["status"]
        existing.composite_score = perf_result["composite_score"]
        existing.sample_size = perf_result["sample_size"]
        existing.policy_profile = p_profile
        existing.policy_snapshot = _make_json_safe(policy_dict)
        existing.metrics_data = _make_json_safe(perf_result["metrics"])
        existing.axes_data = _make_json_safe(perf_result["axes"])
        existing.rework_rate = perf_result["rework_rate"]
        existing.processed_sales_value = perf_result["processed_sales_value"]
        existing.captured_by = captured_by
        existing.captured_at = now
        existing.save()
        return existing

    snapshot = PerformanceSnapshot.objects.create(
        employee=locked_emp,
        period_year=period_year,
        period_month=period_month,
        status=perf_result["status"],
        composite_score=perf_result["composite_score"],
        sample_size=perf_result["sample_size"],
        policy_profile=p_profile,
        policy_snapshot=_make_json_safe(policy_dict),
        metrics_data=_make_json_safe(perf_result["metrics"]),
        axes_data=_make_json_safe(perf_result["axes"]),
        rework_rate=perf_result["rework_rate"],
        processed_sales_value=perf_result["processed_sales_value"],
        captured_by=captured_by,
        captured_at=now,
    )

    log_platform_activity(
        employee=locked_emp,
        tenant=None,
        action=PlatformActivityLog.Action.SNAPSHOT_CAPTURED,
        entity_type="performance_snapshot",
        entity_id=snapshot.pk,
        description=f"التقاط لقطة أداء لشهر {period_year}/{period_month}",
        details={
            "period_year": period_year,
            "period_month": period_month,
            "status": snapshot.status,
            "composite_score": str(snapshot.composite_score) if snapshot.composite_score is not None else None,
        },
        created_at=now,
    )

    return snapshot


# ==============================================================================
# التذكرة 210-D (تابع): سياسة تقييم الـpilot — إدارة النسخ (§٥، §٨، §١١)
# ==============================================================================


def _validate_pilot_weights(weights) -> dict[str, Decimal]:
    """يتحقق أن أوزان المحاور الأربعة أرقامٌ غير سالبة ومجموعها 100.00% بالضبط.

    فحصُ المجموع هنا **لحظة الكتابة** (مسودة/تفعيل) — منفصلٌ عن إعادة التوزيع
    وقت الحساب الشهري (`redistribute_axis_weights`) التي تُسقط محوراً غير منطبق
    وتعيد توزيع وزنه؛ فحصنا هنا يضمن أن ما يكتبه السوبر أدمن نفسه صحيحٌ ابتداءً.
    """
    weights = weights or {}
    validated: dict[str, Decimal] = {}
    total = Decimal("0.00")
    for axis in ALL_PILOT_PERFORMANCE_AXES:
        raw = weights.get(axis, DEFAULT_PILOT_AXIS_WEIGHTS[axis])
        try:
            dec = Decimal(str(raw))
        except (InvalidOperation, TypeError, ValueError):
            raise PerformanceEvaluationPolicyError("invalid_weight", f"وزن غير صالح للمحور {axis}.")
        if not dec.is_finite() or dec < Decimal("0.00"):
            raise PerformanceEvaluationPolicyError("invalid_weight", f"وزن المحور {axis} لا يكون سالباً.")
        validated[axis] = dec
        total += dec
    if total != Decimal("100.00"):
        raise PerformanceEvaluationPolicyError(
            "weights_must_total_100",
            f"مجموع أوزان المحاور يجب أن يساوي 100% بالضبط (الحالي {total}).",
        )
    return validated


def _evaluation_policy_event_details(policy: PerformanceEvaluationPolicy) -> dict:
    return {
        "specialty": policy.specialty,
        "weights": policy.weights,
        "min_sample_size": policy.min_sample_size,
        "review_grace_period_hours": policy.review_grace_period_hours,
        "presence_min_hours_per_day": str(policy.presence_min_hours_per_day),
        "presence_day_cap_percent": policy.presence_day_cap_percent,
    }


def _log_evaluation_policy_event(policy, *, action, actor=None, correlation_id="", details=None):
    return PerformanceEvaluationPolicyEvent.objects.create(
        policy=policy,
        action=action,
        actor=actor if getattr(actor, "pk", None) else None,
        correlation_id=str(correlation_id or "")[:64],
        details=details or {},
    )


def get_active_performance_evaluation_policy(specialty: str = "", at: datetime.datetime | None = None):
    """نسخة سياسة تقييم الـpilot السارية لتخصص، بنفس اصطلاح `get_active_subscription_policy`."""
    moment = at or timezone.now()
    in_effect = (
        PerformanceEvaluationPolicy.objects
        .filter(status=PerformanceEvaluationPolicy.Status.ACTIVE, effective_from__lte=moment)
        .filter(Q(effective_to__isnull=True) | Q(effective_to__gt=moment))
    )
    specialty = str(specialty or "").strip()[:100]
    if specialty:
        specific = in_effect.filter(specialty=specialty).order_by("-version").first()
        if specific is not None:
            return specific
    return in_effect.filter(specialty="").order_by("-version").first()


def get_default_pilot_policy_dict(specialty: str = "") -> dict:
    """قاموس سياسة الـpilot الافتراضي (جدول القيم الافتراضية) حين لا توجد نسخة منشورة بعد."""
    return {
        "specialty": specialty,
        "weights": {k: float(v) for k, v in DEFAULT_PILOT_AXIS_WEIGHTS.items()},
        "min_sample_size": 5,
        "review_grace_period_hours": 48,
        # من `_meta` لا رقماً مكتوباً: نسخةٌ ثانيةٌ من الافتراض تتباعد عن النموذج
        # بصمتٍ عند أوّل تعديل (عيبٌ أُصلح في 210-D بعينه).
        "presence_min_hours_per_day": float(
            PerformanceEvaluationPolicy._meta.get_field("presence_min_hours_per_day").default
        ),
        "presence_day_cap_percent": int(
            PerformanceEvaluationPolicy._meta.get_field("presence_day_cap_percent").default
        ),
    }


def _validate_presence_policy(min_hours, cap_percent) -> tuple[Decimal, int]:
    """عتبةُ الحضورِ اليوميّةُ وسقفُ درجةِ اليوم — بمداهما المعنويّ.

    **والسقفُ لا ينزل تحت المئة**: سقفٌ 90٪ يعني أن الموظّفَ الذي أدّى العتبةَ
    كاملةً يُخصَم منه عشرةٌ في المئة أبداً، وهو خصمٌ لا يستطيع أحدٌ الخروجَ منه —
    نقيضُ «ما زاد علاماتٌ أكثر». وصفرُ عتبةٍ مسموحٌ وهو إطفاءُ الأثرِ كلِّه.
    """
    try:
        hours = Decimal(str(min_hours))
        cap = int(cap_percent)
    except (TypeError, ValueError, InvalidOperation):
        raise PerformanceEvaluationPolicyError(
            "invalid_presence_policy", "عتبةُ الحضور ساعاتٌ عشريّةٌ وسقفُها عددٌ صحيح.",
        )
    if hours < Decimal("0") or hours > Decimal("24"):
        raise PerformanceEvaluationPolicyError(
            "invalid_presence_policy", "عتبةُ الحضور بين صفرٍ و٢٤ ساعة (والصفرُ يُطفئ أثرَ الحضور).",
        )
    if cap < 100 or cap > 300:
        raise PerformanceEvaluationPolicyError(
            "invalid_presence_policy", "سقفُ درجةِ اليوم بين ١٠٠٪ و٣٠٠٪ — وما دون المئة خصمٌ لا مخرجَ منه.",
        )
    return hours.quantize(Decimal("0.01")), cap


def create_performance_evaluation_policy_draft(
    *,
    actor=None,
    specialty: str = "",
    weights=None,
    min_sample_size=_UNSET,
    review_grace_period_hours=_UNSET,
    presence_min_hours_per_day=_UNSET,
    presence_day_cap_percent=_UNSET,
    correlation_id: str = "",
    cloned_from=None,
) -> PerformanceEvaluationPolicy:
    """ينشئ نسخة مسودة مؤرخة من سياسة تقييم الـpilot — لا `select_for_update`
    لحساب رقم النسخة، كنمط `create_service_unit_catalog_draft` بالضبط.
    """
    validated_weights = _validate_pilot_weights(
        weights if weights is not None else {k: float(v) for k, v in DEFAULT_PILOT_AXIS_WEIGHTS.items()}
    )
    if min_sample_size is _UNSET:
        min_sample_size = PerformanceEvaluationPolicy._meta.get_field("min_sample_size").default
    if review_grace_period_hours is _UNSET:
        review_grace_period_hours = PerformanceEvaluationPolicy._meta.get_field("review_grace_period_hours").default
    if presence_min_hours_per_day is _UNSET:
        presence_min_hours_per_day = PerformanceEvaluationPolicy._meta.get_field("presence_min_hours_per_day").default
    if presence_day_cap_percent is _UNSET:
        presence_day_cap_percent = PerformanceEvaluationPolicy._meta.get_field("presence_day_cap_percent").default
    presence_min_hours_per_day, presence_day_cap_percent = _validate_presence_policy(
        presence_min_hours_per_day, presence_day_cap_percent,
    )
    try:
        min_sample_size = int(min_sample_size)
        review_grace_period_hours = int(review_grace_period_hours)
    except (TypeError, ValueError):
        raise PerformanceEvaluationPolicyError("invalid_integer", "حد العينة ومهلة المراجعة أعداد صحيحة.")
    if min_sample_size < 1 or review_grace_period_hours < 0:
        raise PerformanceEvaluationPolicyError("invalid_integer", "حد العينة ومهلة المراجعة يجب أن تكونا صالحتين.")

    last_version = PerformanceEvaluationPolicy.objects.aggregate(Max("version"))["version__max"] or 0
    try:
        with transaction.atomic():
            policy = PerformanceEvaluationPolicy.objects.create(
                version=last_version + 1,
                status=PerformanceEvaluationPolicy.Status.DRAFT,
                specialty=str(specialty or "").strip()[:100],
                weights={k: str(v) for k, v in validated_weights.items()},
                min_sample_size=min_sample_size,
                review_grace_period_hours=review_grace_period_hours,
                presence_min_hours_per_day=presence_min_hours_per_day,
                presence_day_cap_percent=presence_day_cap_percent,
                created_by=actor if getattr(actor, "pk", None) else None,
            )
    except IntegrityError:
        raise PerformanceEvaluationPolicyConflict(
            "policy_version_conflict", "تعذر إنشاء نسخة سياسة تقييم جديدة؛ أعد المحاولة.",
        )
    details = {"after": _evaluation_policy_event_details(policy)}
    if cloned_from is not None:
        details["source_policy_id"] = cloned_from.pk
    _log_evaluation_policy_event(
        policy,
        action=(
            PerformanceEvaluationPolicyEvent.Action.CLONED if cloned_from is not None
            else PerformanceEvaluationPolicyEvent.Action.CREATED
        ),
        actor=actor, correlation_id=correlation_id, details=details,
    )
    return policy


def clone_performance_evaluation_policy_to_draft(*, policy, actor=None, correlation_id: str = ""):
    """ينسخ نسخة نشطة أو منتهية إلى مسودة جديدة — النسخ الأخرى لا تُعدَّل أبداً."""
    source = PerformanceEvaluationPolicy.objects.get(pk=getattr(policy, "pk", policy))
    return create_performance_evaluation_policy_draft(
        actor=actor,
        specialty=source.specialty,
        weights=source.weights,
        min_sample_size=source.min_sample_size,
        review_grace_period_hours=source.review_grace_period_hours,
        presence_min_hours_per_day=source.presence_min_hours_per_day,
        presence_day_cap_percent=source.presence_day_cap_percent,
        correlation_id=correlation_id,
        cloned_from=source,
    )


@transaction.atomic
def update_performance_evaluation_policy_draft(*, policy, actor=None, correlation_id: str = "", **changes):
    """يعدّل المسودة فقط؛ النسخ النشطة والمنتهية غير قابلة للتغيير."""
    allowed = {
        "specialty", "weights", "min_sample_size", "review_grace_period_hours",
        "presence_min_hours_per_day", "presence_day_cap_percent",
    }
    if set(changes) - allowed:
        raise PerformanceEvaluationPolicyError("unsupported_field", "يوجد حقل سياسة غير مسموح بتعديله.")
    locked = PerformanceEvaluationPolicy.objects.select_for_update().get(pk=getattr(policy, "pk", policy))
    if locked.status != PerformanceEvaluationPolicy.Status.DRAFT:
        raise PerformanceEvaluationPolicyConflict("policy_immutable", "لا يمكن تعديل سياسة مفعلة أو منتهية.")

    before = _evaluation_policy_event_details(locked)
    validated_weights = _validate_pilot_weights(changes.get("weights", locked.weights))
    try:
        min_sample_size = int(changes.get("min_sample_size", locked.min_sample_size))
        review_grace_period_hours = int(changes.get("review_grace_period_hours", locked.review_grace_period_hours))
    except (TypeError, ValueError):
        raise PerformanceEvaluationPolicyError("invalid_integer", "حد العينة ومهلة المراجعة أعداد صحيحة.")
    if min_sample_size < 1 or review_grace_period_hours < 0:
        raise PerformanceEvaluationPolicyError("invalid_integer", "حد العينة ومهلة المراجعة يجب أن تكونا صالحتين.")

    presence_hours, presence_cap = _validate_presence_policy(
        changes.get("presence_min_hours_per_day", locked.presence_min_hours_per_day),
        changes.get("presence_day_cap_percent", locked.presence_day_cap_percent),
    )

    locked.specialty = str(changes.get("specialty", locked.specialty) or "").strip()[:100]
    locked.weights = {k: str(v) for k, v in validated_weights.items()}
    locked.min_sample_size = min_sample_size
    locked.review_grace_period_hours = review_grace_period_hours
    locked.presence_min_hours_per_day = presence_hours
    locked.presence_day_cap_percent = presence_cap
    locked.save(update_fields=[
        "specialty", "weights", "min_sample_size", "review_grace_period_hours",
        "presence_min_hours_per_day", "presence_day_cap_percent", "updated_at",
    ])
    _log_evaluation_policy_event(
        locked, action=PerformanceEvaluationPolicyEvent.Action.UPDATED, actor=actor, correlation_id=correlation_id,
        details={"before": before, "after": _evaluation_policy_event_details(locked)},
    )
    return locked


def preview_performance_evaluation_policy(*, policy) -> dict:
    """يعيد أثر المسودة: النسخة النشطة الحالية وفروق الحقول — قراءة صرفة."""
    draft = PerformanceEvaluationPolicy.objects.get(pk=getattr(policy, "pk", policy))
    active = get_active_performance_evaluation_policy(specialty=draft.specialty)
    compared_fields = ("specialty", "weights", "min_sample_size", "review_grace_period_hours")
    diff = {}
    for field in compared_fields:
        draft_value = getattr(draft, field)
        active_value = getattr(active, field) if active else None
        if draft_value != active_value:
            diff[field] = {"active": active_value, "draft": draft_value}
    return {
        "draft": draft,
        "active": active,
        "diff": diff,
        "note": "معاينة فقط: لا تتغيّر أي لقطةٍ محسوبة سابقاً؛ الأثر يسري على الفترات القادمة فقط.",
    }


@transaction.atomic
def activate_performance_evaluation_policy(
    *, policy, actor=None, activation_reason: str = "", correlation_id: str = "", effective_from=None,
) -> PerformanceEvaluationPolicy:
    """يفعّل مسودة سياسة تقييم بسبب إلزامي — على نمط `activate_service_unit_catalog` بالضبط.

    منعُ تداخل الإصدارات لكل نطاق (`specialty`) تحت قفل صريح، ورفضُ مجموع أوزانٍ
    لا يساوي 100% (`_validate_pilot_weights` أعلاه، مُطبَّقٌ مسبقاً في الكتابة).
    """
    activation_reason = str(activation_reason or "").strip()
    if not activation_reason:
        raise PerformanceEvaluationPolicyError("activation_reason_required", "سبب التفعيل مطلوب.")
    locked_policies = list(PerformanceEvaluationPolicy.objects.select_for_update().order_by("pk"))
    locked = next((row for row in locked_policies if row.pk == getattr(policy, "pk", policy)), None)
    if locked is None:
        raise PerformanceEvaluationPolicyError("policy_not_found", "سياسة التقييم غير موجودة.")
    if locked.status != PerformanceEvaluationPolicy.Status.DRAFT:
        raise PerformanceEvaluationPolicyConflict("policy_not_draft", "لا يمكن تفعيل هذه السياسة مرة أخرى.")
    _validate_pilot_weights({k: Decimal(str(v)) for k, v in (locked.weights or {}).items()})

    now = timezone.now()
    starts_at = effective_from or now
    if timezone.is_naive(starts_at):
        starts_at = timezone.make_aware(starts_at)
    if starts_at < now - datetime.timedelta(minutes=1):
        raise PerformanceEvaluationPolicyError("effective_from_in_past", "تاريخ السريان لا يكون في الماضي.")
    starts_at = max(starts_at, now)

    same_scope = [
        row for row in locked_policies
        if row.pk != locked.pk and row.status == PerformanceEvaluationPolicy.Status.ACTIVE
        and row.specialty == locked.specialty
    ]
    later = [row for row in same_scope if row.effective_from and row.effective_from >= starts_at]
    if later:
        raise PerformanceEvaluationPolicyConflict(
            "policy_overlap",
            f"النسخة v{later[0].version} لنفس النطاق تسري من تاريخ لاحق أو مساوٍ؛ اختر تاريخ سريان بعده.",
        )
    superseded = []
    for previous in same_scope:
        if previous.effective_to is None or previous.effective_to > starts_at:
            previous.effective_to = starts_at
            previous.save(update_fields=["effective_to", "updated_at"])
            superseded.append(previous.pk)

    locked.status = PerformanceEvaluationPolicy.Status.ACTIVE
    locked.effective_from = starts_at
    locked.effective_to = None
    locked.activated_at = now
    locked.activated_by = actor if getattr(actor, "pk", None) else None
    locked.activation_reason = activation_reason
    locked.save(update_fields=[
        "status", "effective_from", "effective_to", "activated_at", "activated_by", "activation_reason", "updated_at",
    ])
    _log_evaluation_policy_event(
        locked, action=PerformanceEvaluationPolicyEvent.Action.ACTIVATED, actor=actor, correlation_id=correlation_id,
        details={"reason": activation_reason, "effective_from": starts_at.isoformat(), "superseded_policy_ids": superseded},
    )
    for row in locked_policies:
        if (
            row.pk != locked.pk and row.status == PerformanceEvaluationPolicy.Status.ACTIVE
            and row.effective_to is not None and row.effective_to <= now
        ):
            row.status = PerformanceEvaluationPolicy.Status.RETIRED
            row.save(update_fields=["status", "updated_at"])
            _log_evaluation_policy_event(
                row, action=PerformanceEvaluationPolicyEvent.Action.RETIRED, actor=actor, correlation_id=correlation_id,
                details={"reason": activation_reason, "effective_to": row.effective_to.isoformat()},
            )
    return locked


# ==============================================================================
# التذكرة 210-D (تابع): محاور تقييم الـpilot الأربعة — الحساب (§٥)
# ==============================================================================


def month_date_bounds(year: int, month: int) -> tuple[datetime.date, datetime.date]:
    """أوّلُ الشهر وآخرُه. دالّةٌ واحدةٌ لأنّ «آخرَ يومٍ في الشهر» قاعدةٌ لا تُكتب
    مرّتين: النسخةُ الثانيةُ تُكتب عادةً `+31 يوماً ثمّ رجوعاً`، وهي تصيب اليومَ
    وتخالف الأولى في شباط الكبيس عند أوّل تعديل.
    """
    _, last_day = calendar.monthrange(year, month)
    return datetime.date(year, month, 1), datetime.date(year, month, last_day)


#: أقصى فجوةٍ بين نبضتين تُحتسَب حضوراً. النبضةُ كلَّ دقيقةٍ من الواجهة، فالفجوةُ
#: الطبيعيّةُ ستّون ثانية؛ ومئةٌ وثمانون تتّسع لتأخّرِ شبكةٍ أو لسانٍ مُجمَّدٍ لحظةً
#: دون أن تحتسب غيابَ ساعةٍ حضوراً. من غاب أطولَ من ذلك تُحتسَب عودتُه نبضةً أولى.
PRESENCE_HEARTBEAT_GRACE_SECONDS = 180

#: سقفُ ما تضيفه نبضةٌ واحدة — هو الفجوةُ المسموحة نفسُها، فلا سطرَ ثانياً يُضبَط.
PRESENCE_MAX_SECONDS_PER_BEAT = PRESENCE_HEARTBEAT_GRACE_SECONDS


@transaction.atomic
def record_presence_heartbeat(*, employee, now=None) -> PlatformPresenceDay:
    """تُسجّل نبضةَ حضورٍ وتُعيد صفَّ اليوم.

    **الجمعُ بالفجوات لا بالنبضات**، ولهذا سببان:

    * لسانان مفتوحان ينبضان في الثانية نفسِها يضيفان فجوةً واحدةً لا فجوتين —
      فلا يُضاعِف فتحُ لسانٍ ثانٍ ساعاتَ الموظّف. ولو عُدَّت النبضاتُ (`+60` لكلّ
      نبضة) لصار عددُ الألسنة مضروبَ الوقت.
    * الفرقُ بين أوّل نبضةٍ وآخرِها ليس حضوراً: من نبض صباحاً ثمّ عاد عند المغيب
      لم يحضر يوماً كاملاً. فتُجمَع الفجواتُ المتقاربةُ وحدَها.

    ذرّيّةٌ مع `select_for_update` لأنّها قراءةٌ ثمّ كتابةٌ على صفٍّ واحد، و
    `ATOMIC_REQUESTS` غيرُ مضبوطٍ في هذا المستودع: نبضتان متزامنتان بلا القفل
    تقرآن القيمةَ نفسَها فتضيع إحداهما.
    """
    moment = now or timezone.now()
    today = timezone.localdate(moment)

    row = (
        PlatformPresenceDay.objects.select_for_update()
        .filter(employee=employee, date=today)
        .first()
    )
    if row is None:
        # `get_or_create` لا يصلح هنا: القفلُ يجب أن يسبق القراءةَ التي نبني عليها.
        row, created = PlatformPresenceDay.objects.get_or_create(
            employee=employee, date=today,
            defaults={"active_seconds": 0, "first_seen_at": moment, "last_seen_at": moment},
        )
        if created:
            return row
        row = (
            PlatformPresenceDay.objects.select_for_update()
            .get(employee=employee, date=today)
        )

    elapsed = int((moment - row.last_seen_at).total_seconds())
    if elapsed < 0:
        # ساعةٌ رجعت إلى الوراء (تعديلُ مِنطقةٍ أو مزامنة) — لا تُخصَم ثوانٍ.
        elapsed = 0
    row.active_seconds += min(elapsed, PRESENCE_MAX_SECONDS_PER_BEAT)
    row.last_seen_at = moment
    row.save(update_fields=["active_seconds", "last_seen_at", "updated_at"])
    return row


def presence_discipline_factor(
    *, employee, start_date=None, end_date=None,
    min_hours_per_day=None, day_cap_percent=None,
) -> dict:
    """معاملُ الحضور على الدرجة المركَّبة، وتفصيلُه المعروض.

    **معامِلٌ لا محورٌ خامس**، وذلك نصُّ قرار المالك: «ما زاد علاماتٌ أكثر، وما
    قلّ **خصم**» — والخصمُ تعديلٌ على المركَّب. ومحاورُ الـpilot أربعةٌ أوزانُها
    40/30/20/10 يرفض `_validate_pilot_weights` مجموعاً غيرَ المئة، فمحورٌ خامسٌ
    كان يستلزم إعادةَ كتابةِ أوزانٍ قرّرها المالكُ بنفسِه.

    درجةُ اليوم = `ساعات ÷ العتبة`، مسقوفةً بسقف السياسة؛ والمعامِلُ متوسّطُ
    الأيّام **التي فيها نبضةٌ فعلاً**. ويومٌ بلا نبضةٍ لا يُحتسَب صفراً: لا يعرف
    هذا الدفترُ عطلةً من إجازةٍ من يومٍ لم يُطلَب فيه عمل، واحتسابُ الجُمَع
    أصفاراً كان يجعل الانضباطَ دالّةَ التقويم لا دالّةَ الموظّف.
    """
    threshold = Decimal(str(min_hours_per_day if min_hours_per_day is not None else "3.00"))
    cap = Decimal(str(day_cap_percent if day_cap_percent is not None else 125)) / Decimal("100")

    rows = PlatformPresenceDay.objects.filter(employee=employee)
    if start_date:
        rows = rows.filter(date__gte=start_date)
    if end_date:
        rows = rows.filter(date__lte=end_date)
    rows = list(rows.order_by("date"))

    total_seconds = sum(row.active_seconds for row in rows)
    detail = {
        "is_applicable": False,
        "factor": 1.0,
        "days_counted": len(rows),
        "total_hours": float((Decimal(total_seconds) / Decimal("3600")).quantize(Decimal("0.01"))),
        "min_hours_per_day": float(threshold),
        "day_cap_percent": int(Decimal(str(day_cap_percent if day_cap_percent is not None else 125))),
        "days": [
            {"date": row.date.isoformat(), "hours": float(row.active_hours)} for row in rows
        ],
    }
    # عتبةُ صفرٍ = إطفاءٌ صريحٌ للأثر، ولا أيّامَ = لا معلومةَ نحكم بها.
    if threshold <= Decimal("0.00") or not rows:
        return detail

    day_factors = [
        min(cap, (row.active_hours / threshold)) for row in rows
    ]
    factor = (sum(day_factors, Decimal("0.00")) / Decimal(len(day_factors))).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP,
    )
    detail["is_applicable"] = True
    detail["factor"] = float(factor)
    return detail


def calculate_employee_pilot_performance(
    *,
    employee: PlatformEmployee,
    period_year: int,
    period_month: int,
    policy_dict: dict | None = None,
) -> dict:
    """حساب أداء موظف الإدخال عبر محاور الـpilot الأربعة (40/30/20/10) — §٥.

    **توسيعٌ للمحرّك القائم لا محرّكٌ ثانٍ**: يُعاد استعمال `redistribute_axis_weights`
    (بعد تعميمها بـ`all_axes`) و`PerformanceSnapshot` و`calculate_work_order_sla`
    نفسها؛ الجديد هنا حصراً هو مصادر البسط/المقام (دفتر الاستخدام وتصنيف الرفض
    من 210-C) التي لا وجود لها في محرك #207 القديم إطلاقاً.

    استبعاداتٌ مُنفَّذة من §٥: `onboarding` (`Engagement.kind`)، انتظار العميل
    (عبر `WorkOrder.Status.WAITING_CUSTOMER` واستبعاد ثواني الانتظار من SLA)،
    والعمل الذي نُقل قبل الاستحقاق (بقراءة `assignee` **الحالي** فقط — عملٌ
    نُقل لموظفٍ آخر لم يعد يظهر أصلاً ضمن أعمال هذا الموظف).
    **استبعاد وقت الإجازة المعتمدة TODO — سؤال مفتوح غير منفَّذ (§٦ من التذكرة):
    لا رابط بين PlatformEmployee وموظف hr المرتبط بشركة.**
    """
    start_date, end_date = month_date_bounds(period_year, period_month)

    if policy_dict is None:
        p_policy = get_active_performance_evaluation_policy(specialty=employee.specialty)
        policy_dict = _pilot_policy_dict(p_policy, employee.specialty)

    min_sample_size = int(policy_dict.get("min_sample_size", 5))
    raw_weights = policy_dict.get("weights") or {k: float(v) for k, v in DEFAULT_PILOT_AXIS_WEIGHTS.items()}

    # الشركات المؤهَّلة: ارتباطاتٌ standard فقط — onboarding مستبعد (§٥).
    standard_tenant_ids = list(
        Engagement.objects.filter(
            employee=employee, kind=Engagement.Kind.STANDARD,
        ).values_list("tenant_id", flat=True)
    )

    # ── المحور ١: إنجاز العمل المقبول (40%) ──────────────────────────────
    # **البسطُ محصورٌ بشركات المقام نفسِها**: توحيدُ الوحدة لا يكفي إن اختلف المجتمع —
    # مقامٌ محصورٌ بارتباطات `standard` وبسطٌ يجمع كلَّ وحدات الموظّف يُدخل وحداتِ
    # `onboarding` (المستبعدَ صراحةً في §٥) في البسط بلا نظيرٍ في المقام، فترتفع
    # النسبةُ فوق المئة بلا عملٍ إضافيٍّ حقيقيّ.
    usage_qs = ServiceUsageEvent.objects.filter(
        employee=employee, creditable_to_employee=True, tenant_id__in=standard_tenant_ids,
    )
    usage_qs = filter_local_date_range(usage_qs, "approved_at", date_from=start_date, date_to=end_date)
    approved_creditable_units = Decimal("0.00")
    for row in usage_qs.values("event_type").annotate(units_sum=Sum("units")):
        approved_creditable_units += signed_usage_units(row["event_type"], row["units_sum"])

    assigned_units_map, uncatalogued_map = assigned_eligible_units_by_employee(
        [employee.pk],
        {(employee.pk, tenant_id) for tenant_id in standard_tenant_ids},
        date_from=start_date, date_to=end_date,
    )

    # **المقامُ بالوحدات لا بعددِ الأوامر**: البسطُ مجموعُ `units` من دفتر الاستخدام،
    # فمقامٌ بعددِ الصفوف يقيس جنساً آخر — أمرُ عملٍ واحدٌ بعشرِ وحداتٍ يُنتج 1000%
    # تُقصُّ بصمتٍ إلى 100 فتبدو طاقةً مكتملة، وأمرٌ بنصفِ وحدةٍ أُنجز كاملاً يُنتج 50%.
    # والصيغةُ هنا **هي عينُها** التي يحتسب بها الدفترُ البسط
    # (`ServiceUnitCatalogEntry.units_for`) لا صيغةٌ ثانيةٌ تُشتق، وإلّا عاد عيبُ
    # مصدرَي الحقيقة. وروابطُ المستندات تُنشأ «تمهيداً للتسليم» و`deliverable` فيها
    # يُملأ لحظةَ التسليم — فهي نطاقُ العملِ المُسند لا أثرُ المُنجَز، ولذلك يبقى
    # عملٌ أُسند ولم يُسلَّم حاضراً في المقام كما يقتضي المحور.
    assigned_eligible_units = assigned_units_map[employee.pk]
    uncatalogued_links = uncatalogued_map[employee.pk]

    # **المقياسُ المجمَّدُ يغلب الحيَّ**: لقطةٌ تُعاد (`recapture`) تُحسب على المستهدَف
    # الذي كان ساريَ الشهرَ نفسَه لا على اليوم — وإلاّ رفع ضبطُ مستهدَفٍ اليوم درجةَ
    # شهرٍ أُغلق ودُفع، وهو بعينه «لا أثر رجعي» (210-د). والقراءةُ الحيّةُ للشهر
    # الجاري تقرأ الحقلَ لأنّه لم يُجمَّد بعد.
    frozen_target = (policy_dict or {}).get("monthly_units_target")
    if frozen_target is not None:
        employee_units_target = Decimal(str(frozen_target))
    else:
        employee_units_target = employee.monthly_units_target or Decimal("0.00")

    # **مقامُ الوحدات له حقلُه، لا `capacity_target`.** ذاك الحقلُ يُقاس بمجموع وحدات
    # حِمل الشركات المرتبطة (١/٢/٣ للشركة) وبعدد أوامر العمل النشطة — أرقامٌ آحادُها
    # عشرات، ووحداتُ المستندات في الشهر مئات. فرقمٌ صالحٌ لأحد السُلَّمين يُعطّل الآخر
    # بصمت: قيمةُ إسنادٍ معقولةٌ (١٠) تقصّ المقامَ إلى ١٠ وحداتٍ فترفع الدرجة، وقيمةُ
    # وحداتٍ معقولةٌ (٢٠٠) تُطفئ حارسَ الإسناد وكاشفَ الحمل الزائد إلى الأبد (210-ز).
    if employee_units_target > Decimal("0.00"):
        eligible_target_units = min(employee_units_target, assigned_eligible_units)
    else:
        # صفرٌ يعني «لم يُضبط بعد» لا «طاقة صفر» (قرار 210-B، منقولٌ إلى حقله في 210-ز).
        eligible_target_units = assigned_eligible_units

    completion_numerator = float(max(Decimal("0.00"), approved_creditable_units))
    completion_denominator = float(eligible_target_units)
    completion_score = None
    completion_raw_percent = None
    if eligible_target_units > Decimal("0.00"):
        # الفائضُ فوق المئة يُعرض ولا يُطوى: الدرجةُ تبقى مقصوصةً عند 100 لأنّ المركَّبَ
        # الموزونَ لا يقبل أكثر، لكنّ القصَّ وحدَه يخفي طاقةً فائضةً حقيقيّة — والفرقُ
        # بين «أنجز المُسندَ إليه» و«أنجز ضعفَه» قرارُ إدارةٍ لا تفصيلُ حساب.
        completion_raw_percent = (
            approved_creditable_units / eligible_target_units * Decimal("100.00")
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        completion_score = min(Decimal("100.00"), max(Decimal("0.00"), completion_raw_percent))

    # ── المحور ٢: الدقة والجودة (30%) ────────────────────────────────────
    reviewed_qs = WorkOrderDeliverable.objects.filter(
        work_order__assignee=employee,
        work_order__tenant_id__in=standard_tenant_ids,
        review_status__in=[
            WorkOrderDeliverable.ReviewStatus.APPROVED,
            WorkOrderDeliverable.ReviewStatus.REJECTED,
        ],
    ).exclude(
        review_status=WorkOrderDeliverable.ReviewStatus.REJECTED,
        rejection_category__in=[
            WorkOrderDeliverable.RejectionCategory.CUSTOMER_NEW_INFO,
            WorkOrderDeliverable.RejectionCategory.OTHER,
        ],
    )
    reviewed_qs = filter_local_date_range(reviewed_qs, "reviewed_at", date_from=start_date, date_to=end_date)
    # **الاسمُ يقول ما يَعِدّ**: هذان عددا **مُسلَّمات** مُراجَعة لا وحداتِ خدمة؛ وتسميتُهما
    # `_units` هي بعينها المزلقُ الذي أنتج خلطَ المحور الأوّل (بسطٌ بالوحدات ومقامٌ
    # بالصفوف)، فلا تُترك لتضلّ القارئَ التالي. ودلالةُ «المراجعة الأولى» في §٥ مسألةٌ
    # مفتوحةٌ مرفوعةٌ للمالك: إعادةُ عملٍ رُفض ثم اعتُمد تُقرأ الآن 50% لا سقوطاً في
    # المرّة الأولى — تغييرُها تغييرُ مقياسٍ لا إصلاحُ خطأ.
    first_reviewed_deliverables = reviewed_qs.count()
    first_pass_approved_deliverables = reviewed_qs.filter(
        review_status=WorkOrderDeliverable.ReviewStatus.APPROVED
    ).count()
    quality_score = None
    if first_reviewed_deliverables > 0:
        quality_score = (
            Decimal(first_pass_approved_deliverables) / Decimal(first_reviewed_deliverables) * Decimal("100.00")
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    # ── المحور ٣: الالتزام بالـSLA (20%) — لا إعادة كتابة لحساب الأجل ────
    accepted_qs = WorkOrderDeliverable.objects.filter(
        work_order__assignee=employee,
        work_order__tenant_id__in=standard_tenant_ids,
        review_status=WorkOrderDeliverable.ReviewStatus.APPROVED,
    ).select_related("work_order")
    accepted_qs = filter_local_date_range(accepted_qs, "reviewed_at", date_from=start_date, date_to=end_date)
    accepted_list = list(accepted_qs)
    eligible_accepted_deliverables = len(accepted_list)
    on_time_count = 0
    for deliv in accepted_list:
        sla_info = calculate_work_order_sla(work_order=deliv.work_order)
        if not sla_info["is_overdue"]:
            on_time_count += 1
    sla_score = None
    if eligible_accepted_deliverables > 0:
        sla_score = (
            Decimal(on_time_count) / Decimal(eligible_accepted_deliverables) * Decimal("100.00")
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    # ── المحور ٤: رضا العملاء (10%) — نفس مصدر محور #207 بالضبط ─────────
    # `service_date` عمود `DateField` صريح — لا `filter_local_date_range` هنا
    # (تلك للحقول الزمنية `DateTimeField` وحدها)، بلا `__date` بحال.
    ratings_qs = DailyRating.objects.filter(
        employee=employee, tenant_id__in=standard_tenant_ids,
        service_date__gte=start_date, service_date__lte=end_date,
    )
    ratings_sample_size = ratings_qs.count()
    satisfaction_score = None
    if ratings_sample_size >= min_sample_size:
        avg_stars = ratings_qs.aggregate(Avg("stars"))["stars__avg"] or 0.0
        satisfaction_score = (
            (Decimal(str(avg_stars)) / Decimal("5.00")) * Decimal("100.00")
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    axis_raw_scores: dict[str, Decimal] = {}
    applicable_axes: set[str] = set()
    axis_details: dict[str, dict] = {
        PILOT_AXIS_TASK_COMPLETION: {
            "numerator": completion_numerator,
            "denominator": completion_denominator,
            "exclusions": ["onboarding", "waiting_customer", "transferred_before_due"],
            # الدرجةُ مقصوصةٌ عند 100 والنسبةُ الخامُ كما هي — يُقرأ منها الفائضُ فوق الطاقة.
            "raw_percent": float(completion_raw_percent) if completion_raw_percent is not None else None,
            # روابطُ مستنداتٍ لا بندَ لها في الكتالوج النشط: مقامٌ ناقصٌ يرفع الدرجةَ بغير حقّ.
            "uncatalogued_document_links": uncatalogued_links,
        },
        PILOT_AXIS_QUALITY: {
            "numerator": first_pass_approved_deliverables,
            "denominator": first_reviewed_deliverables,
            "exclusions": ["customer_new_info", "other"],
        },
        PILOT_AXIS_SLA: {
            "numerator": on_time_count,
            "denominator": eligible_accepted_deliverables,
            "exclusions": ["waiting_customer"],
        },
        PILOT_AXIS_SATISFACTION: {
            "numerator": float(ratings_qs.aggregate(Sum("stars"))["stars__sum"] or 0),
            "denominator": 5 * ratings_sample_size,
            "exclusions": [],
            "sample_size": ratings_sample_size,
            "min_sample_size": min_sample_size,
        },
    }
    if completion_score is not None:
        applicable_axes.add(PILOT_AXIS_TASK_COMPLETION)
        axis_raw_scores[PILOT_AXIS_TASK_COMPLETION] = completion_score
    if quality_score is not None:
        applicable_axes.add(PILOT_AXIS_QUALITY)
        axis_raw_scores[PILOT_AXIS_QUALITY] = quality_score
    if sla_score is not None:
        applicable_axes.add(PILOT_AXIS_SLA)
        axis_raw_scores[PILOT_AXIS_SLA] = sla_score
    if satisfaction_score is not None:
        applicable_axes.add(PILOT_AXIS_SATISFACTION)
        axis_raw_scores[PILOT_AXIS_SATISFACTION] = satisfaction_score

    redistributed_weights = redistribute_axis_weights(
        raw_weights, applicable_axes, all_axes=ALL_PILOT_PERFORMANCE_AXES, default_weights=DEFAULT_PILOT_AXIS_WEIGHTS,
    )

    axes_breakdown = {}
    weighted_sum = Decimal("0.00")
    for axis in ALL_PILOT_PERFORMANCE_AXES:
        is_app = axis in applicable_axes
        w = redistributed_weights.get(axis, Decimal("0.00"))
        sc = axis_raw_scores.get(axis, Decimal("0.00"))
        contrib = (w * sc / Decimal("100.00")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if is_app:
            weighted_sum += contrib
        # §٥ تطلب عرضَ «الوزن الأصلي والفعلي» معاً: الفعليُّ وحدَه يُخفي أنّ محوراً غيرَ
        # منطبقٍ أُسقط وأُعيد توزيعُ وزنه، فيقرأ الموظّفُ وزناً لم تضعه السياسةُ قطّ
        # ولا يعرف أنّ محوراً غاب. (هذه حلقةُ الـpilot وحدَها — لمحرّك #207 حلقتُه.)
        original_w = Decimal(str(raw_weights.get(axis, 0) or 0))
        axes_breakdown[axis] = {
            "applicable": is_app,
            "weight": w,
            "weight_pct": float(w),
            "weight_original": original_w,
            "weight_original_pct": float(original_w),
            "score": sc,
            "score_pct": float(sc),
            "weighted_contribution": contrib,
            **axis_details[axis],
        }

    # حجم العينة الإجمالي: مقام محور الجودة، أشمل مقياسٍ لـ«هل عمل مراجَع هذا الشهر».
    sample_size = first_reviewed_deliverables
    if sample_size < min_sample_size:
        status = PerformanceSnapshot.Status.INSUFFICIENT_DATA
        composite_score = None
        status_message = "بيانات غير كافية"
    else:
        status = PerformanceSnapshot.Status.CALCULATED
        composite_score = min(Decimal("100.00"), max(Decimal("0.00"), weighted_sum)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        status_message = "محسوبة"

    # ── الحضورُ على المنصّة: معامِلٌ على المركَّب (#212 212-D) ────────────────
    # قرارُ المالك: «العدّادُ يؤثّر على التقييم — حدٌّ أدنى ثلاثُ ساعات، وما زاد
    # علاماتٌ أكثر، وما قلّ خصم». و«الخصم» تعديلٌ على المركَّب **لا محورٌ خامس**:
    # محاورُ الـpilot أربعةٌ ومجموعُ أوزانها مئةٌ يرفض `_validate_pilot_weights`
    # غيرَها، فمحورٌ خامسٌ كان يستلزم إعادةَ كتابة أوزانٍ قرّرها المالكُ بنفسِه.
    #
    # ولا يُغذَّى `attendance_regularity` القديم: ذاك محورُ حاسبةٍ أخرى
    # (`calculate_employee_performance`) لا تُعرَض للموظّف — واجهتُه تعرض محاورَ
    # الـpilot، فتغذيةُ محورٍ لا يراه أحدٌ أثرُها صفرٌ على الشاشة.
    #
    # والنتيجةُ **تُعرَض قبل وبعد**: خصمٌ لا يرى صاحبُه مقدارَه ولا سببَه شكوى
    # قادمةٌ لا تقييم.
    presence = presence_discipline_factor(
        employee=employee, start_date=start_date, end_date=end_date,
        min_hours_per_day=policy_dict.get("presence_min_hours_per_day"),
        day_cap_percent=policy_dict.get("presence_day_cap_percent"),
    )
    score_before_presence = composite_score
    if composite_score is not None and presence["is_applicable"]:
        composite_score = min(
            Decimal("100.00"),
            max(Decimal("0.00"), composite_score * Decimal(str(presence["factor"]))),
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    presence["score_before"] = float(score_before_presence) if score_before_presence is not None else None
    presence["score_after"] = float(composite_score) if composite_score is not None else None

    return {
        "status": status,
        "status_message": status_message,
        "composite_score": composite_score,
        "score_before_presence": score_before_presence,
        "presence": presence,
        "sample_size": sample_size,
        "min_sample_size": min_sample_size,
        "axes": axes_breakdown,
        "weights_sum": sum(redistributed_weights.values()) if redistributed_weights else Decimal("0.00"),
        "policy_used": policy_dict,
    }


def _pilot_policy_dict(policy: PerformanceEvaluationPolicy | None, specialty: str = "") -> dict:
    if policy is None:
        return get_default_pilot_policy_dict(specialty)
    return {
        "policy_id": policy.pk,
        "version": policy.version,
        "specialty": policy.specialty,
        "weights": policy.weights or {k: float(v) for k, v in DEFAULT_PILOT_AXIS_WEIGHTS.items()},
        "min_sample_size": policy.min_sample_size,
        "review_grace_period_hours": policy.review_grace_period_hours,
        "presence_min_hours_per_day": float(policy.presence_min_hours_per_day),
        "presence_day_cap_percent": int(policy.presence_day_cap_percent),
    }


@transaction.atomic
def capture_pilot_performance_snapshot(
    *,
    employee: PlatformEmployee,
    period_year: int,
    period_month: int,
    evaluation_policy: PerformanceEvaluationPolicy | None = None,
    captured_by=None,
    force_refresh: bool = False,
    policy_dict: dict | None = None,
) -> PerformanceSnapshot:
    """التقاط لقطة شهرية بمحاور الـpilot الأربعة — idempotent، بنفس اصطلاح
    `capture_performance_snapshot` (#207) واستعمال نفس نموذج `PerformanceSnapshot`.

    **لقطة مجمَّدة لا تتغيّر بتعديل السياسة لاحقاً**: `policy_snapshot` يحمل
    نسخةً ثابتةً من الأوزان وقت الالتقاط، و`evaluation_policy` يحمل فقط مرجع
    أيّ نسخة استُعملت — تعديل تلك النسخة لاحقاً (ممنوعٌ أصلاً، تُستنسخ لا تُعدَّل)
    لا يمسّ هذا الصفّ بحال.

    و`policy_dict` (210-F) يُمرَّر حين تُعاد لقطةٌ قائمةٌ فتُحسب على **سياستها
    المجمَّدة** لا على السارية اليوم: بدونه كانت `force_refresh` تقرأ السياسةَ
    النشطةَ لحظتَها فتُعيد تسعيرَ شهرٍ قديمٍ بأوزانٍ نُشرت بعده — وهو بعينه
    «لا أثر رجعي» الذي بُني عليه تجميدُ اللقطة.
    """
    emp_pk = getattr(employee, "pk", employee)
    locked_emp = PlatformEmployee.objects.select_for_update().get(pk=emp_pk)

    existing = PerformanceSnapshot.objects.filter(
        employee=locked_emp, period_year=period_year, period_month=period_month,
    ).first()
    if existing and not force_refresh:
        return existing

    if policy_dict is None:
        if evaluation_policy is None:
            evaluation_policy = get_active_performance_evaluation_policy(specialty=locked_emp.specialty)
        # **المستهدَفُ جزءٌ من مقياس الشهر فيُجمَّد معه.** الأوزانُ وحدَها لا تكفي:
        # مقامُ محور الإنجاز مقصوصٌ بـ`monthly_units_target`، فتركُه حيّاً يعني أنّ
        # ضبطَه اليومَ يُعيد تسعيرَ كلّ شهرٍ يُعاد التقاطُه — «لا أثر رجعي» (210-د).
        policy_dict = {
            **_pilot_policy_dict(evaluation_policy, locked_emp.specialty),
            "monthly_units_target": str(locked_emp.monthly_units_target or Decimal("0.00")),
        }

    perf_result = calculate_employee_pilot_performance(
        employee=locked_emp, period_year=period_year, period_month=period_month, policy_dict=policy_dict,
    )

    now = timezone.now()
    if existing and force_refresh:
        existing.status = perf_result["status"]
        existing.composite_score = perf_result["composite_score"]
        existing.sample_size = perf_result["sample_size"]
        existing.policy_profile = None
        existing.evaluation_policy = evaluation_policy
        existing.policy_snapshot = _make_json_safe(policy_dict)
        existing.metrics_data = {}
        existing.axes_data = _make_json_safe(perf_result["axes"])
        existing.rework_rate = Decimal("0.00")
        existing.processed_sales_value = Decimal("0.00")
        existing.captured_by = captured_by
        existing.captured_at = now
        existing.save()
        return existing

    snapshot = PerformanceSnapshot.objects.create(
        employee=locked_emp,
        period_year=period_year,
        period_month=period_month,
        status=perf_result["status"],
        composite_score=perf_result["composite_score"],
        sample_size=perf_result["sample_size"],
        policy_profile=None,
        evaluation_policy=evaluation_policy,
        policy_snapshot=_make_json_safe(policy_dict),
        metrics_data={},
        axes_data=_make_json_safe(perf_result["axes"]),
        rework_rate=Decimal("0.00"),
        processed_sales_value=Decimal("0.00"),
        captured_by=captured_by,
        captured_at=now,
    )
    log_platform_activity(
        employee=locked_emp,
        tenant=None,
        action=PlatformActivityLog.Action.SNAPSHOT_CAPTURED,
        entity_type="performance_snapshot",
        entity_id=snapshot.pk,
        description=f"التقاط لقطة أداء (pilot) لشهر {period_year}/{period_month}",
        details={
            "period_year": period_year,
            "period_month": period_month,
            "status": snapshot.status,
            "composite_score": str(snapshot.composite_score) if snapshot.composite_score is not None else None,
        },
        created_at=now,
    )
    return snapshot


# ==============================================================================
# خدمات المرحلة السادسة (م٦): الإشعارات، النشاط العابر، اللوحة وشريط التدخل
# ==============================================================================

ANOMALY_CRITICAL_DELAY = "critical_delay"
ANOMALY_OVERLOADED = "overloaded"
ANOMALY_ABSENT_WITH_WORK = "absent_with_work"
ANOMALY_LOW_SCORE = "low_score"


def log_platform_activity(
    *,
    employee: PlatformEmployee,
    action: str,
    description: str = "",
    tenant: Tenant | None = None,
    entity_type: str = "",
    entity_id: str | int = "",
    details: dict | None = None,
    created_at: datetime.datetime | None = None,
) -> PlatformActivityLog:
    """تسجيل نشاط موظف المنصة عابراً كل الشركات في جدول واحد (القصة رقم ١٣ - م٦).

    - بنية خاصة بوحدة عمليات المنصة وليست توسيعاً لـ ActivityLog؛
      لأن ActivityLog لا يتسع لحدث بلا شركة وفهارسه تبدأ بـ tenant.
    - مفهرس زمنياً للقراءة العابرة للشركات: (employee, -created_at) و(-created_at).
    """
    if details is None:
        details = {}
    return PlatformActivityLog.objects.create(
        employee=employee,
        tenant=tenant,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id else "",
        description=description,
        details=details,
        created_at=created_at or timezone.now(),
    )


def create_platform_notification(
    *,
    recipient,
    notification_type: str,
    title: str,
    message: str = "",
    tenant: Tenant | None = None,
    data: dict | None = None,
) -> PlatformNotification:
    """إنشاء إشعار منصي لموظف أو مدير عمليات المنصة (م٦).

    - الفلترة على الخادم حصراً: المستخدم لا يستقبل إلا إشعاراته.
    - أنواع مغلقة: sla_breach, low_score, quota_exceeded.
    """
    if data is None:
        data = {}
    return PlatformNotification.objects.create(
        recipient=recipient,
        tenant=tenant,
        notification_type=notification_type,
        title=title,
        message=message,
        data=data,
    )


def _platform_operations_managers():
    """مديرو المنصّة — مستقبِلو إشعارات ما يخصّ المنصّةَ كلَّها."""
    from django.contrib.auth import get_user_model

    return get_user_model().objects.filter(is_superuser=True, is_active=True)


def notify_quota_exceeded(*, subscription: ServiceSubscription) -> int:
    """إشعارُ تجاوزِ الباقة لمديري المنصّة — مرّةً عند العبور لا في كلّ عمليّة."""
    created = 0
    for manager in _platform_operations_managers():
        create_platform_notification(
            recipient=manager,
            notification_type=PlatformNotification.NotificationType.QUOTA_EXCEEDED,
            title=f"تجاوزت {subscription.tenant.CompanyName} باقتها",
            message=(
                f"المستهلَك {subscription.consumed_quota} من {subscription.included_quota} "
                "عمليّةً مشمولة."
            ),
            tenant=subscription.tenant,
            data={
                "subscription_id": subscription.pk,
                "consumed_quota": subscription.consumed_quota,
                "included_quota": subscription.included_quota,
            },
        )
        created += 1
    return created


def notify_sla_breach(*, work_order: WorkOrder) -> int:
    """إشعارُ تجاوزِ الأجل — للمسؤول عن الأمر ولمديري المنصّة."""
    recipients = []
    if work_order.assignee_id:
        assignee_user = (
            PlatformEmployee.objects.select_related("user")
            .filter(pk=work_order.assignee_id)
            .first()
        )
        if assignee_user and assignee_user.user:
            recipients.append(assignee_user.user)
    recipients.extend(_platform_operations_managers())

    seen = set()
    created = 0
    for user in recipients:
        if user.pk in seen:
            continue
        seen.add(user.pk)
        create_platform_notification(
            recipient=user,
            notification_type=PlatformNotification.NotificationType.SLA_BREACH,
            title=f"تجاوزَ الأجلَ: {work_order.title}",
            message=(
                f"اعتُمد أمرُ العمل بعد أجله لدى {work_order.tenant.CompanyName}."
            ),
            tenant=work_order.tenant,
            data={"work_order_id": work_order.pk, "deadline_at": work_order.deadline_at.isoformat()
                  if work_order.deadline_at else None},
        )
        created += 1
    return created


def get_employee_last_active(target) -> datetime.datetime | None:
    """قراءة طابع آخر ظهور (last_active_at) للمستخدم من hr.models.UserDevice.

    - لا نبضة جديدة: UserDevice.last_active_at يُكتب أصلاً على كل طلب مصادق بنافذة 5 دقائق.
    - طابع وقت حقيقي وليس مصباحاً أخضر.
    """
    if not target:
        return None
    user = getattr(target, "user", target)
    return (
        UserDevice.objects.filter(user=user)
        .order_by("-last_active_at")
        .values_list("last_active_at", flat=True)
        .first()
    )


def is_recently_active(target, now=None, threshold_minutes: int = 15) -> bool:
    """فحص عتبة النشاط (15 دقيقة).

    يقبل target كـ datetime أو PlatformEmployee أو User.
    إذا كان آخر ظهور خلال 15 دقيقة = نشط مؤخراً.
    أكثر من 15 دقيقة = غير نشط.
    """
    if target is None:
        return False
    if isinstance(target, datetime.datetime):
        last_active_at = target
    elif hasattr(target, "user"):
        last_active_at = get_employee_last_active(target.user)
    elif hasattr(target, "pk"):
        last_active_at = get_employee_last_active(target)
    else:
        last_active_at = target

    if not last_active_at:
        return False
    current_time = now or timezone.now()
    if last_active_at > current_time:
        return True
    return (current_time - last_active_at).total_seconds() <= threshold_minutes * 60


def detect_platform_anomalies(
    *,
    employee: PlatformEmployee | None = None,
    last_active_by_user: dict | None = None,
    tenant_ids: list[int] | None = None,
    now=None,
) -> list[dict]:
    """كشف الشذوذ في مركز قيادة العمليات (أربعة أنواع لا أكثر — م٦).

    1. تأخر حرج (critical_delay): أمر عمل تجاوز الأجل النهائي (deadline_at < now) وهو قيد التشغيل.
    2. حمل زائد (overloaded): حجم العمل النشط يتجاوز مستهدف السعة الموزون (capacity_target).
    3. موظف غائب وعليه عمل (absent_with_work): آخر ظهور > 15 دقيقة ولديه أوامر عمل معلقة.
    4. درجة هابطة (low_score): الدرجة المركبة أقل من 70%.

    الترتيب: الأسوأ أولاً.
    """
    current_time = now or timezone.now()
    anomalies = []

    # 1. الموظفون المفحوصون
    emp_qs = PlatformEmployee.objects.select_related("user").filter(
        status=PlatformEmployee.Status.ACTIVE
    )
    if employee:
        emp_qs = emp_qs.filter(pk=employee.pk)

    active_employees = list(emp_qs)

    # 2. فحص أوامر العمل المتأخرة (تأخر حرج)
    wo_qs = WorkOrder.objects.select_related("tenant", "assignee__user").filter(
        status__in=[
            WorkOrder.Status.RECEIVED,
            WorkOrder.Status.SCREENING,
            WorkOrder.Status.DATA_ENTRY,
            WorkOrder.Status.REVIEW,
        ],
        deadline_at__isnull=False,
        deadline_at__lt=current_time,
    )
    if employee:
        wo_qs = wo_qs.filter(assignee=employee)
    if tenant_ids is not None:
        wo_qs = wo_qs.filter(tenant_id__in=tenant_ids)

    for wo in wo_qs:
        delay_seconds = int((current_time - wo.deadline_at).total_seconds())
        delay_hours = round(delay_seconds / 3600, 1)
        anomalies.append({
            "type": ANOMALY_CRITICAL_DELAY,
            "anomaly_type": ANOMALY_CRITICAL_DELAY,
            "type_display": "تأخر حرج",
            "severity": "critical",
            "severity_weight": 100,
            "sort_metric": delay_seconds,
            "employee_id": wo.assignee_id,
            "employee_name": wo.assignee.user.username if wo.assignee and wo.assignee.user else "غير مسند",
            "tenant_id": wo.tenant_id,
            "tenant_name": wo.tenant.CompanyName if wo.tenant else "",
            "work_order_id": wo.pk,
            "work_order_title": wo.title,
            "message": f"أمر العمل '{wo.title}' متأخر عن موعده بـ {delay_hours} ساعة",
            "created_at": wo.deadline_at.isoformat(),
        })

    # 3. فحص الموظفين
    for emp in active_employees:
        emp_work_orders = WorkOrder.objects.filter(
            assignee=emp,
            status__in=[
                WorkOrder.Status.RECEIVED,
                WorkOrder.Status.SCREENING,
                WorkOrder.Status.DATA_ENTRY,
                WorkOrder.Status.REVIEW,
                WorkOrder.Status.WAITING_CUSTOMER,
            ],
        )
        if tenant_ids is not None:
            emp_work_orders = emp_work_orders.filter(tenant_id__in=tenant_ids)

        active_count = emp_work_orders.count()

        # أ) حمل زائد: موزون بهدف سعة التخصص
        if emp.capacity_target and emp.capacity_target > Decimal("0.00"):
            if Decimal(active_count) > emp.capacity_target:
                overload_diff = float(Decimal(active_count) - emp.capacity_target)
                anomalies.append({
                    "type": ANOMALY_OVERLOADED,
                    "anomaly_type": ANOMALY_OVERLOADED,
                    "type_display": "حمل زائد",
                    "severity": "high",
                    "severity_weight": 80,
                    "sort_metric": overload_diff,
                    "employee_id": emp.pk,
                    "employee_name": emp.user.username if emp.user else "",
                    "tenant_id": None,
                    "tenant_name": None,
                    "work_order_id": None,
                    "work_order_title": None,
                    "message": f"الموظف يحمل {active_count} أمر عمل وتجاوز سعته المستهدفة ({emp.capacity_target})",
                    "created_at": current_time.isoformat(),
                })

        # ب) موظف غائب وعليه عمل (عتبة 15 دقيقة)
        # الخريطةُ المحسوبةُ مرّةً واحدةً تُمرَّر من اللوحة؛ وبلاها يُستعلَم لموظّفٍ واحد.
        if last_active_by_user is not None:
            last_active = last_active_by_user.get(emp.user_id)
        else:
            last_active = get_employee_last_active(emp.user)
        active_recently = is_recently_active(last_active, now=current_time, threshold_minutes=15)
        if not active_recently and active_count > 0:
            if last_active:
                absent_minutes = int((current_time - last_active).total_seconds() / 60)
                absent_text = f"غائب منذ {absent_minutes} دقيقة"
            else:
                absent_minutes = 999999
                absent_text = "لم يسجل دخولاً بعد"

            anomalies.append({
                "type": ANOMALY_ABSENT_WITH_WORK,
                "anomaly_type": ANOMALY_ABSENT_WITH_WORK,
                "type_display": "موظف غائب وعليه عمل",
                "severity": "high",
                "severity_weight": 85,
                "sort_metric": absent_minutes,
                "employee_id": emp.pk,
                "employee_name": emp.user.username if emp.user else "",
                "tenant_id": None,
                "tenant_name": None,
                "work_order_id": None,
                "work_order_title": None,
                "message": f"الموظف {absent_text} ولديه {active_count} أمر عمل معلق",
                "created_at": current_time.isoformat(),
            })

        # ج) درجة هابطة (أداء أقل من 70%)
        perf = calculate_employee_performance(employee=emp)
        score = perf.get("composite_score")
        if score is None:
            latest_snapshot = (
                PerformanceSnapshot.objects.filter(employee=emp)
                .order_by("-period_year", "-period_month")
                .first()
            )
            if latest_snapshot and latest_snapshot.composite_score is not None:
                score = latest_snapshot.composite_score

        if score is not None and score < Decimal("70.00"):
            score_deficit = float(Decimal("70.00") - score)
            anomalies.append({
                "type": ANOMALY_LOW_SCORE,
                "anomaly_type": ANOMALY_LOW_SCORE,
                "type_display": "درجة هابطة",
                "severity": "medium" if score >= Decimal("50.00") else "high",
                "severity_weight": 60 if score >= Decimal("50.00") else 75,
                "sort_metric": score_deficit,
                "employee_id": emp.pk,
                "employee_name": emp.user.username if emp.user else "",
                "tenant_id": None,
                "tenant_name": None,
                "work_order_id": None,
                "work_order_title": None,
                "message": f"درجة الأداء المركبة هبطت إلى {score}% (الحد المستهدف 70%)",
                "created_at": current_time.isoformat(),
            })

    # ترتيب الأسوأ أولاً: severity_weight تنازلياً ثم sort_metric تنازلياً
    anomalies.sort(key=lambda a: (a["severity_weight"], a["sort_metric"]), reverse=True)
    return anomalies


def get_platform_dashboard_summary(*, user, now=None) -> dict:
    """توليد ملخص اللوحة التفاعلية لمركز قيادة العمليات (م٦).

    القواعد:
    - الوحدة الموظف لا الشركة (المبدل موظف/شركة متاح).
    - الترتيب الأسوأ أولاً.
    - شريط التدخل: شذوذ فقط (أربعة أنواع لا أكثر).
    - عزل الشركات: موظف المنصة يرى شركات ارتباطاته النشطة فقط، والمدير يرى الكل.
    - استخراج آخر ظهور من hr.models.UserDevice (طابع وقت، لا مصباح، عتبة 15 دقيقة).
    - لا نقاط لموظفي المنصة.
    """
    from ..permissions import IsPlatformOperationsManager

    current_time = now or timezone.now()
    is_manager = IsPlatformOperationsManager().has_permission(
        type("DummyRequest", (), {"user": user})(), None
    ) if hasattr(user, "is_authenticated") and user.is_authenticated else False

    # نطاق مركز القيادة لا يدخل إلا الشركات المؤهلة، باستعلام SQL واحد.
    eligible_tenant_ids = eligible_service_tenant_ids(current_time)

    # تحديد نطاق الموظفين والشركات
    if is_manager:
        emp_qs = PlatformEmployee.objects.select_related("user").filter(
            status=PlatformEmployee.Status.ACTIVE
        )
        engaged_tenant_ids = eligible_tenant_ids
    else:
        emp_qs = PlatformEmployee.objects.select_related("user").filter(
            user=user,
            status=PlatformEmployee.Status.ACTIVE,
        )
        engaged_tenant_ids = list(
            Engagement.objects.filter(
                employee__user=user,
                status=Engagement.Status.ACTIVE,
                tenant_id__in=eligible_tenant_ids,
            ).values_list("tenant_id", flat=True)
        )

    active_employees = list(emp_qs)

    # **آخرُ ظهورٍ للجميع باستعلامٍ واحد**: `get_employee_last_active` تُصدِر استعلاماً
    # لكلّ موظّف، وهذه شاشةٌ تُفتَح على عشرات البطاقات. والدرسُ مسجَّلٌ في هذا المستودع
    # (٣٥٠١ استعلامٍ صارت ٣): الدمجُ في SQL لا في بايثون.
    last_active_by_user = dict(
        UserDevice.objects.filter(user_id__in=[e.user_id for e in active_employees])
        .values_list("user_id")
        .annotate(latest=Max("last_active_at"))
    )

    # **«في اجتماعٍ الآن» باستعلامٍ واحدٍ أيضاً**، لا مطابقةً في الحلقة: «حضر»
    # لا «مدعوّ» (صفوفُ الحضور تُنشأ سلفاً بحالة «غائب» لكل مدعوّ)، ونافذةُ
    # الاجتماع الحقيقية `start..end` لا نافذةُ السماح بتسجيل الدخول المبكرة،
    # والملغى مستثنًى صراحةً كما يفعل `check_in_to_meeting`.
    employee_ids_in_meeting_now = set(
        PlatformMeetingAttendance.objects.filter(
            employee_id__in=[e.pk for e in active_employees],
            status=PlatformMeetingAttendance.Status.ATTENDED,
            meeting__start__lte=current_time,
            meeting__end__gte=current_time,
        )
        .exclude(meeting__status=PlatformMeeting.Status.CANCELLED)
        .values_list("employee_id", flat=True)
    )

    # **وعدّادُ حضورِ اليوم باستعلامٍ واحدٍ أيضاً** (#212 212-D): المالكُ يطلبه
    # «فوق صورة الموظّف في الطاولة»، والطاولةُ عشراتُ البطاقات — فاستعلامٌ لكلّ
    # بطاقةٍ هو بعينه العيبُ الذي صيّر ٣٥٠١ استعلامٍ ثلاثةً في هذا المستودع.
    presence_seconds_today = dict(
        PlatformPresenceDay.objects.filter(
            employee_id__in=[e.pk for e in active_employees],
            date=timezone.localdate(current_time),
        ).values_list("employee_id", "active_seconds")
    )

    # **ومهامُّ الموظّف المفتوحةُ بتجميعةٍ واحدة** (#212 212-O2): المالكُ يطلب
    # «مهامّ كلّ واحد على طاولته»، والطاولةُ عشراتُ البطاقات. و«مفتوحة» =
    # كلُّ ما لم يكتمل: `RETURNED` عملٌ عاد إلى صاحبه لا عملٌ انتهى، وعدُّها
    # منتهيةً كان يُظهر طاولةً فارغةً وأصحابُها يعملون.
    open_platform_tasks = dict(
        PlatformTaskAssignment.objects
        .filter(employee_id__in=[e.pk for e in active_employees])
        .exclude(status=PlatformTaskAssignment.STATUS_COMPLETED)
        .values("employee_id")
        .annotate(open_count=Count("id"))
        .values_list("employee_id", "open_count")
    )

    # وعتبةُ الحضورِ لكلّ تخصّصٍ مرّةً واحدةً لا لكلّ بطاقة: الرقاقةُ تُلوَّن
    # بالقاعدةِ **النشطة**، وقد صارت قابلةً للضبط من شاشة السياسة — فثلاثةٌ
    # مكتوبةٌ في الواجهة تُلوِّن أخضرَ حضوراً دون المطلوب، أي شاشةٌ تكذب على المدير.
    presence_target_by_specialty: dict[str, float] = {}
    for specialty in {emp.specialty for emp in active_employees}:
        specialty_policy = get_active_performance_evaluation_policy(
            specialty=specialty, at=current_time,
        )
        presence_target_by_specialty[specialty] = float(
            specialty_policy.presence_min_hours_per_day if specialty_policy is not None
            else get_default_pilot_policy_dict()["presence_min_hours_per_day"]
        )

    # 1. بطاقات الموظفين
    employee_cards = []
    for emp in active_employees:
        wo_qs = WorkOrder.objects.filter(
            assignee=emp,
            status__in=[
                WorkOrder.Status.RECEIVED,
                WorkOrder.Status.SCREENING,
                WorkOrder.Status.DATA_ENTRY,
                WorkOrder.Status.REVIEW,
                WorkOrder.Status.APPROVAL,
                WorkOrder.Status.WAITING_CUSTOMER,
            ],
        )
        wo_qs = wo_qs.filter(tenant_id__in=engaged_tenant_ids)

        active_count = wo_qs.count()
        overdue_count = wo_qs.filter(
            deadline_at__isnull=False,
            deadline_at__lt=current_time,
        ).exclude(status__in=[WorkOrder.Status.CLOSED, WorkOrder.Status.CANCELLED, WorkOrder.Status.APPROVAL]).count()

        perf = calculate_employee_performance(employee=emp)
        last_active = last_active_by_user.get(emp.user_id)
        active_recently = is_recently_active(last_active, now=current_time, threshold_minutes=15)

        emp_anomalies = detect_platform_anomalies(
            employee=emp,
            tenant_ids=engaged_tenant_ids,
            now=current_time,
            last_active_by_user=last_active_by_user,
        )

        engagements = Engagement.objects.filter(
            employee=emp,
            status=Engagement.Status.ACTIVE,
        ).select_related("tenant")
        engagements = engagements.filter(tenant_id__in=engaged_tenant_ids)

        companies_list = [
            {"id": eng.tenant_id, "name": eng.tenant.CompanyName}
            for eng in engagements
        ]

        score_val = perf.get("composite_score")
        # **«بيانات غير كافية» ليست مئةً**: كان الغيابُ يُترجَم `100.0` في مفتاح
        # الترتيب، فيبدو موظّفٌ لا بياناتِ له **كاملَ الدرجة** ويُدفَع إلى ذيل
        # «الأسوأ أوّلاً» حيث لا يراه أحد — وهو عكسُ ما تقوله المواصفة: العيّنةُ
        # الناقصةُ **تُخرجه من الترتيب** لا تضعه على قمّته. فيُفصَل المرتَّبون عن
        # غيرِ المرتَّبين بدل تلفيقِ رقمٍ لهم.
        has_score = score_val is not None
        numeric_score = float(score_val) if has_score else 0.0

        employee_cards.append({
            "id": emp.pk,
            "user_id": emp.user_id,
            "name": emp.user.get_full_name() or emp.user.username,
            "username": emp.user.username,
            "email": emp.user.email,
            "specialty": emp.specialty,
            # الصورةُ والمسمّى هنا لا في نقطةِ الموظّف وحدَها: الغرفةُ والبطاقةُ
            # تُرسمان من هذه الحمولة، فحقلٌ غائبٌ عنها يعني وجهاً بأحرفٍ أولى
            # وصورةً محفوظةً لا يراها أحد.
            "photo_url": emp.photo_url,
            "job_title": emp.job_title,
            "capacity_target": float(emp.capacity_target),
            "status": emp.status,
            "active_work_orders_count": active_count,
            "overdue_work_orders_count": overdue_count,
            "last_active_at": last_active.isoformat() if last_active else None,
            "is_recently_active": active_recently,
            "is_active_now": active_recently,
            "is_in_meeting": emp.pk in employee_ids_in_meeting_now,
            # الثوانيُ للعدّاد الحيّ والساعاتُ للعرض — تُحسَب هنا مرّةً واحدةً كي
            # لا تُقسَم على 3600 في كلّ مكوّنٍ يعرضها فتتباعد التقريبات.
            "presence_seconds_today": presence_seconds_today.get(emp.pk, 0),
            "presence_hours_today": round(presence_seconds_today.get(emp.pk, 0) / 3600, 2),
            "presence_target_hours": presence_target_by_specialty.get(emp.specialty),
            # مهامُّ المنصّة غيرُ أوامر العمل: `active_work_orders_count` أعلاه
            # يعدّ `WorkOrder`، وهذا يعدّ `PlatformTaskAssignment`. خلطُهما كان
            # يُري المديرَ رقماً واحداً عن نظامين لا يلتقيان.
            "open_platform_tasks_count": open_platform_tasks.get(emp.pk, 0),
            "performance": {
                "status": perf.get("status"),
                "status_message": perf.get("status_message"),
                "composite_score": float(score_val) if score_val is not None else None,
                "sample_size": perf.get("sample_size", 0),
                "min_sample_size": perf.get("min_sample_size", 5),
                "rework_rate": float(perf.get("rework_rate", 0)),
                "processed_sales_value": float(perf.get("processed_sales_value", 0)),
            },
            "anomalies_count": len(emp_anomalies),
            "anomalies": emp_anomalies,
            "engaged_tenants_count": len(companies_list),
            "companies": companies_list,
            "is_ranked": has_score,
            "_sort_key": (
                -len(emp_anomalies),
                -overdue_count,
                # المرتَّبون أوّلاً (الأسوأُ درجةً قبل الأفضل)، ثمّ غيرُ المرتَّبين
                # مجموعين في ذيلٍ واحدٍ بلا رقمٍ ملفَّق.
                0 if has_score else 1,
                numeric_score,
            ),
        })

    # ترتيب الموظفين: الأسوأ أولاً
    employee_cards.sort(key=lambda c: c["_sort_key"])
    for c in employee_cards:
        c.pop("_sort_key", None)

    # 2. بطاقات الشركات (لمبدل العرض)
    tenant_qs = Tenant.objects.filter(pk__in=engaged_tenant_ids)

    company_cards = []
    subscriptions = {
        sub.tenant_id: sub
        for sub in ServiceSubscription.objects.filter(tenant__in=tenant_qs)
    }
    active_engagements = {
        eng.tenant_id: eng
        for eng in Engagement.objects.filter(
            tenant__in=tenant_qs,
            status=Engagement.Status.ACTIVE,
        ).select_related("employee__user")
    }

    for t in tenant_qs:
        t_active_wo = WorkOrder.objects.filter(
            tenant=t,
            status__in=[
                WorkOrder.Status.RECEIVED,
                WorkOrder.Status.SCREENING,
                WorkOrder.Status.DATA_ENTRY,
                WorkOrder.Status.REVIEW,
                WorkOrder.Status.APPROVAL,
                WorkOrder.Status.WAITING_CUSTOMER,
            ],
        )
        t_active_count = t_active_wo.count()
        t_overdue_count = t_active_wo.filter(
            deadline_at__isnull=False,
            deadline_at__lt=current_time,
        ).exclude(status__in=[WorkOrder.Status.CLOSED, WorkOrder.Status.CANCELLED, WorkOrder.Status.APPROVAL]).count()

        sub = subscriptions.get(t.pk)
        eng = active_engagements.get(t.pk)

        assigned_emp = None
        if eng and eng.employee and eng.employee.user:
            assigned_emp = {
                "id": eng.employee_id,
                "name": eng.employee.user.get_full_name() or eng.employee.user.username,
                "specialty": eng.employee.specialty,
            }

        company_cards.append({
            "id": t.pk,
            "name": t.CompanyName,
            "subscription_status": sub.status if sub else "unknown",
            "subscription_plan": sub.plan if sub else "",
            "active_work_orders_count": t_active_count,
            "overdue_work_orders_count": t_overdue_count,
            "assigned_employee": assigned_emp,
            "_sort_key": (-t_overdue_count, -t_active_count),
        })

    company_cards.sort(key=lambda c: c["_sort_key"])
    for c in company_cards:
        c.pop("_sort_key", None)

    # 3. شريط التدخل: جميع الشذوذ
    all_anomalies = detect_platform_anomalies(
        tenant_ids=engaged_tenant_ids,
        now=current_time,
        last_active_by_user=last_active_by_user,
    )

    return {
        "view_unit": "employee",
        "employees": employee_cards,
        "companies": company_cards,
        "anomalies": all_anomalies,
        "total_anomalies_count": len(all_anomalies),
        "generated_at": current_time.isoformat(),
    }


# ==============================================================================
# المرحلة السابعة (م٧): التقييم اليومي وتبويب «من يمسك دفاتري» ودرجتا الصحة
# ==============================================================================

#: عمرُ الرابط اليوميّ — رقمُ المواصفة نفسُه، ومصدرٌ واحدٌ يستطيع اختبارٌ قياسَه.
RATING_TOKEN_LIFETIME = datetime.timedelta(hours=72)

#: حدُّ العيّنة الأدنى قبل أن تخصم التقييماتُ من «صحّة الخدمة» (§١٠).
RATING_HEALTH_MIN_SAMPLE = 5

#: سقفُ صفوفِ سجلّ نشاطِ الوكيل في تبويب «من يمسك دفاتري» — تحرٍّ لا تفريغُ جدول.
MY_BOOKS_ACTIVITY_PAGE_CAP = 100


def has_employee_worked_on_date(tenant, employee, service_date: datetime.date) -> bool:
    """التحقق من أن موظف المنصة عمل فعلياً في الشركة في هذا اليوم.

    شرط حاسم: لا يُنشأ تقييم ليوم لم يعمل فيه الموظف فعلياً في تلك الشركة
    (أوامر عمل تحركت ذلك اليوم)، وليس مجرد وجود ارتباط.
    تُفحص حركات أوامر العمل ومُسلَّماتها وسجل النشاط الزمني المحلي الآمن (دون __date).
    """
    tenant_id = getattr(tenant, "pk", tenant)
    employee_id = getattr(employee, "pk", employee)

    # 1. نشاط مسجل في PlatformActivityLog لهذا الموظف والشركة في تاريخ الخدمة
    act_qs = PlatformActivityLog.objects.filter(
        employee_id=employee_id,
        tenant_id=tenant_id,
        action__in=[
            PlatformActivityLog.Action.WORK_ORDER_TRANSITION,
            PlatformActivityLog.Action.DELIVERABLE_SUBMIT,
            PlatformActivityLog.Action.DELIVERABLE_REVIEW,
            PlatformActivityLog.Action.COMMENT_ADDED,
        ],
    )
    if filter_local_date_range(act_qs, "created_at", date_from=service_date, date_to=service_date).exists():
        return True

    # 2. حركات أوامر عمل مباشرة في هذا اليوم
    #
    # **`received_at` و`cancelled_at` ليسا عملاً**: الأوّلُ يُختم لحظةَ إرسالِ
    # **الزبون** عبر القناة (م٤)، فرفعُه مستنداً يصنع «يومَ عملٍ» لموظّفٍ لم يلمس
    # شيئاً ثمّ يُطلب منه تقييمُه. والثاني إلغاءٌ قد لا يكون من الموظف أصلاً.
    wo_qs = WorkOrder.objects.filter(assignee_id=employee_id, tenant_id=tenant_id)
    for field in ("approved_at", "closed_at", "waiting_entered_at"):
        if filter_local_date_range(wo_qs, field, date_from=service_date, date_to=service_date).exists():
            return True

    # 3. تسليم أو مراجعة مُسلَّم في هذا اليوم
    deliv_qs = WorkOrderDeliverable.objects.filter(
        tenant_id=tenant_id,
        work_order__assignee_id=employee_id,
    )
    if filter_local_date_range(deliv_qs, "created_at", date_from=service_date, date_to=service_date).exists():
        return True
    if filter_local_date_range(deliv_qs, "reviewed_at", date_from=service_date, date_to=service_date).exists():
        return True

    return False


def rating_public_url(raw_token: str) -> str:
    """رابطُ صفحةِ التقييم المُسلَّم لصاحب الشركة — من إعدادٍ صريحٍ لا من ترويسة الطلب.

    نمطُ `docshare.services.public_url` حرفياً: `request.build_absolute_uri` يبني من
    ترويسة `Host` التي يرسلها العميل، وهذا رابطٌ يُلصَق في واتساب ويعيش ثلاثة أيّام.

    والوجهةُ **صفحةُ الواجهة** (`/rate/<token>`) لا نقطةُ الـAPI: من يفتح الرابط زبونٌ
    يريد نجماتٍ ينقرها، لا JSON.
    """
    base = str(getattr(settings, "PLATFORM_RATING_PUBLIC_BASE_URL", "")).rstrip("/")
    path = str(getattr(settings, "PLATFORM_RATING_PUBLIC_PATH", "/rate")).rstrip("/")
    return f"{base}{path}/{raw_token}"


@transaction.atomic
def generate_daily_rating_token(
    *,
    tenant: Tenant,
    employee: PlatformEmployee,
    service_date: datetime.date,
) -> tuple[DailyRatingToken, str]:
    """توليد رابط يومي مهشر صالح 72 ساعة لتقييم يوم عمل.

    - يتحقق من العمل الفعلي في هذا اليوم؛ ويرفض إذا لم يعمل.
    - الرمز الخام لا يُحفظ في القاعدة إطلاقاً، بل يُخزن مهشراً (SHA-256).
    - يعيد (كائن الرمز في القاعدة، الرمز الخام للرابط).
    """
    tenant_obj = tenant if isinstance(tenant, Tenant) else Tenant.objects.get(pk=tenant)
    emp_obj = employee if isinstance(employee, PlatformEmployee) else PlatformEmployee.objects.get(pk=employee)

    if not has_employee_worked_on_date(tenant_obj, emp_obj, service_date):
        raise DailyRatingError(
            "no_work_on_date",
            "لا يمكن إنشاء تقييم ليوم لم يعمل فيه الموظف في هذه الشركة.",
            status_code=400,
        )

    now = timezone.now()

    # **إبطالُ ما سبق لليوم نفسِه**: رابطان حيّان لنفس (شركة، موظف، يوم) يعني
    # نافذتَي كتابةٍ على شهادةٍ واحدة. وهذا هو الكاتبُ الوحيدُ لـ`revoked_at`،
    # فالحقلُ الذي لا يكتبه أحدٌ وعدٌ في توثيقٍ لا سلوكٌ في كود.
    DailyRatingToken.objects.filter(
        tenant=tenant_obj,
        employee=emp_obj,
        service_date=service_date,
        revoked_at__isnull=True,
        expires_at__gt=now,
    ).update(revoked_at=now)

    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    expires_at = now + RATING_TOKEN_LIFETIME

    token_obj = DailyRatingToken.objects.create(
        tenant=tenant_obj,
        employee=emp_obj,
        service_date=service_date,
        token_hash=token_hash,
        expires_at=expires_at,
        # ربطُ تقييمِ اليومِ القائم إن وُجد — كي لا يبدأ الرابطُ من فراغٍ ويعده تعديلاً.
        rating=DailyRating.objects.filter(
            tenant=tenant_obj, employee=emp_obj, service_date=service_date,
        ).first(),
    )
    return token_obj, raw_token


def resolve_daily_rating_token(raw_token: str) -> DailyRatingToken:
    """حل الرمز الخام والتحقق من صلاحيته.

    يرفع RatingTokenNotFound (404) إذا لم يوجد، أو RatingTokenGone (410) إذا انتهت صلاحيته.
    طابق سابقة المستودع في docshare.
    """
    token_hash = hashlib.sha256((raw_token or "").encode("utf-8")).hexdigest()
    token_obj = (
        DailyRatingToken.objects.select_related("tenant", "employee__user", "rating")
        .filter(token_hash=token_hash)
        .first()
    )
    if not token_obj:
        raise RatingTokenNotFound("الرابط غير صالح أو غير موجود.")

    if not token_obj.is_live:
        raise RatingTokenGone("انتهت صلاحية هذا الرابط.")

    return token_obj


def decide_rating_update(
    *,
    existing: DailyRating,
    new_stars: int,
    new_note: str,
) -> tuple[bool, bool]:
    """تقرير ما إذا كان التحديث تغييراً، وهل يستهلك حق التعديل الواحد (edited_once).

    القواعد الحرفية (المرحلة السابعة §١٠):
    1. إرسالٌ لا يغيّر شيئاً (نفس النجمات ونفس الملاحظة) ⇒ ليس تغييراً ولا يستهلك التعديل
       (حتى لو كان edited_once=True مسبقاً، فالنقرة المكررة أو إعادة الإرسال لا تسقط بـ 400).
    2. إن كان تغييراً وسبق تعديله (edited_once=True) ⇒ يرفع DailyRatingConflict('already_edited').
    3. إلحاق ملاحظة بتقييم ملاحظته فارغة والنجمات نفسها ⇒ تغيير، ولكن لا يستهلك التعديل (تبقى edited_once=False).
    4. تغيير النجمات، أو تغيير ملاحظة غير فارغة ⇒ تغيير يستهلك التعديل (تصبح edited_once=True).

    يعيد: (is_changed: bool, consume_edit: bool)
    """
    clean_existing_note = (existing.note or "").strip()
    clean_new_note = (new_note or "").strip()

    stars_match = (new_stars == existing.stars)
    notes_match = (clean_new_note == clean_existing_note)

    if stars_match and notes_match:
        return False, False

    if existing.edited_once:
        raise DailyRatingConflict(
            "already_edited",
            "تم تعديل هذا التقييم مسبقاً ولا يمكن تعديله مرة ثانية.",
            status_code=400,
        )

    if stars_match and not clean_existing_note and clean_new_note:
        return True, False

    return True, True


@transaction.atomic
def submit_daily_rating(
    *,
    tenant: Tenant,
    employee: PlatformEmployee,
    service_date: datetime.date,
    stars: int,
    note: str = "",
    source: str = DailyRating.Source.IN_APP,
    user=None,
    token_obj: DailyRatingToken | None = None,
) -> DailyRating:
    """إنشاء أو تعديل التقييم اليومي وفق القواعد الصارمة.

    ترتيب القفل: DailyRating
    - النجوم 1..5 إلزامية.
    - التحقق من العمل الفعلي في هذا اليوم (يرفض إذا لم يكن هناك عمل).
    - التعديل مسموح مرة واحدة فقط (edited_once) والمحاولة الثانية تُرفض فوراً.
    - فرادة (tenant, employee, service_date) غير مشروطة.
    """
    if stars < 1 or stars > 5:
        raise DailyRatingError("invalid_stars", "التقييم يجب أن يكون بين 1 و 5 نجوم.", status_code=400)

    tenant_obj = tenant if isinstance(tenant, Tenant) else Tenant.objects.get(pk=tenant)
    emp_obj = employee if isinstance(employee, PlatformEmployee) else PlatformEmployee.objects.get(pk=employee)

    # 1. التحقق من العمل الفعلي في ذلك اليوم
    if not has_employee_worked_on_date(tenant_obj, emp_obj, service_date):
        raise DailyRatingError(
            "no_work_on_date",
            "لا يمكن إنشاء تقييم ليوم لم يعمل فيه الموظف في هذه الشركة.",
            status_code=400,
        )

    # 2. قفل التقييم الحالي إن وُجد لمنع سباق التعديل
    existing = (
        DailyRating.objects.select_for_update()
        .filter(tenant=tenant_obj, employee=emp_obj, service_date=service_date)
        .first()
    )

    clean_note = note.strip() if note else ""

    if existing:
        is_changed, consume_edit = decide_rating_update(
            existing=existing,
            new_stars=stars,
            new_note=clean_note,
        )
        if is_changed:
            existing.stars = stars
            existing.note = clean_note
            if consume_edit:
                existing.edited_once = True
            existing.save(update_fields=["stars", "note", "edited_once", "updated_at"])

        if token_obj and not token_obj.rating_id:
            token_obj.rating = existing
            token_obj.save(update_fields=["rating"])

        return existing

    # إنشاء تقييم جديد.
    #
    # **والقفلُ لا يُغني هنا**: `select_for_update` على صفٍّ غيرِ موجودٍ لا يقفل
    # شيئاً، فإرسالان متزامنان لنفس اليوم يمرّان معاً ويصطدمان بالقيد. القيدُ في
    # القاعدة هو الحارس، وواجبُ الخدمة ترجمةُ اصطدامه — كما في `generate_integration_key`.
    try:
        with transaction.atomic():
            rating = DailyRating.objects.create(
                tenant=tenant_obj,
                employee=emp_obj,
                service_date=service_date,
                stars=stars,
                note=clean_note,
                source=source,
                rated_by=user if getattr(user, "is_authenticated", False) else None,
                edited_once=False,
            )
    except IntegrityError:
        raise DailyRatingConflict(
            "already_rated",
            "سُجّل تقييمٌ لهذا اليوم لتوّه؛ أعد المحاولة لتعديله.",
            status_code=409,
        )
    if token_obj:
        token_obj.rating = rating
        token_obj.save(update_fields=["rating"])

    return rating


@transaction.atomic
def update_daily_rating(
    *,
    rating_id: int,
    stars: int,
    note: str = "",
) -> DailyRating:
    """تعديل تقييم قائم لمرة واحدة فقط وفق قاعدة decide_rating_update الموحدة."""
    if stars < 1 or stars > 5:
        raise DailyRatingError("invalid_stars", "التقييم يجب أن يكون بين 1 و 5 نجوم.", status_code=400)

    locked = DailyRating.objects.select_for_update().filter(pk=rating_id).first()
    if not locked:
        raise DailyRatingError("not_found", "التقييم غير موجود.", status_code=404)

    clean_note = note.strip() if note else ""
    is_changed, consume_edit = decide_rating_update(
        existing=locked,
        new_stars=stars,
        new_note=clean_note,
    )
    if is_changed:
        locked.stars = stars
        locked.note = clean_note
        if consume_edit:
            locked.edited_once = True
        locked.save(update_fields=["stars", "note", "edited_once", "updated_at"])
    return locked


def calculate_employee_ratings_summary(
    *,
    employee: PlatformEmployee,
    tenant: Tenant | None = None,
    date_from: datetime.date | None = None,
    date_to: datetime.date | None = None,
    min_sample_size: int | None = None,
) -> dict:
    """حساب ملخص تقييمات الموظف مع اشتراط حد أدنى للعينة لدخول الأداء."""
    if min_sample_size is None:
        policy = resolve_policy_profile_for_employee(employee)
        min_sample_size = policy.min_sample_size if policy else 5
    emp_id = getattr(employee, "pk", employee)
    qs = DailyRating.objects.filter(employee_id=emp_id)
    if tenant:
        t_id = getattr(tenant, "pk", tenant)
        qs = qs.filter(tenant_id=t_id)
    if date_from:
        qs = qs.filter(service_date__gte=date_from)
    if date_to:
        qs = qs.filter(service_date__lte=date_to)

    sample_size = qs.count()
    if sample_size < min_sample_size:
        return {
            "status": "insufficient_data",
            "average_stars": None,
            "sample_size": sample_size,
            "min_sample_size": min_sample_size,
        }

    avg_stars = qs.aggregate(Avg("stars"))["stars__avg"] or 0.0
    return {
        "status": "sufficient_data",
        "average_stars": round(float(avg_stars), 2),
        "sample_size": sample_size,
        "min_sample_size": min_sample_size,
    }


#: أسماءُ الكيانات التي **لا** مفتاحَ لها في معجم الشركة — تُكتب هنا وحدَها.
#: وما له مفتاحٌ (`doc.sales_invoice` مثلاً) يُقرأ من `term()` لا من هنا: قوالبُ
#: الشركات تسمّيه أسماءً مختلفة، وكتابتُه حرفياً تُري الزبونَ معجمَ شركةٍ غيرِه.
STATIC_ENTITY_LABELS = {
    "sales_quotation": "عرض سعر",
    "sales_order": "طلبية مبيعات",
    "purchase_invoice": "فاتورة مشتريات",
    "purchase_order": "أمر شراء",
    "local_purchase_invoice": "فاتورة شراء محلية",
    "customer_payment": "سند قبض",
    "supplier_payment": "سند صرف",
    "payment": "سند مالي",
    "journal_entry": "قيد محاسبي",
    "journal_header": "قيد محاسبي",
    "work_order": "أمر عمل",
    "deliverable": "مُسلَّم عمل",
    "partner": "طرف تعامل",
    "customer": "عميل",
    "supplier": "مورد",
    "product": "منتج",
    "document_share": "رابط مشاركة",
    "membership": "عضوية",
    "user": "مستخدم",
}


def _entity_label_for(tenant, entity_type: str) -> str:
    """اسمُ نوعِ المستند بمعجمِ هذه الشركة، وإلا فالثابتُ، وإلا «مستند»."""
    key = f"doc.{entity_type}"
    resolved = term(tenant, key)
    if resolved != key:  # `term` تُعيد المفتاحَ نفسَه حين لا تعرفه
        return resolved
    return STATIC_ENTITY_LABELS.get(entity_type, "مستند")


def _human_readable_activity_description(log: ActivityLog, tenant=None) -> str:
    """صياغة وصف النشاط بلغة عربية مفهومة دون JSON ولا أسماء جداول، وإظهار التغيير المالي من ماذا إلى ماذا."""
    actions_map = {
        "create": "إنشاء",
        "update": "تعديل",
        "delete": "حذف",
        "post": "ترحيل",
        "unpost": "إلغاء ترحيل",
        "duplicate": "نسخ",
        "payment": "تسجيل دفعة",
    }

    entity_name = _entity_label_for(tenant if tenant is not None else log.tenant, log.entity_type)
    action_name = actions_map.get(log.action, log.action)
    label = f" {log.entity_label}" if log.entity_label else ""

    meta = log.metadata if isinstance(log.metadata, dict) else {}

    # فحص التغيير المالي من ماذا إلى ماذا.
    #
    # **الواصفُ واصفُ المستودع لا نسخةٌ عنه**: المنتِجون الحقيقيّون (`sales/views.py`
    # وغيرُها) يكتبون `build_activity_changes(...) + build_line_changes(...)`، وبنودُ
    # الأسطر منها `{"kind": "line_changed", "changes": [...]}` — وهناك يسكن المال.
    # وقراءةُ `old`/`new` من المستوى الأعلى وحدَه كانت تُسقطها كلَّها بصمت.
    financial_change_str = ""
    changes = meta.get("changes") or meta.get("diff") or []
    if isinstance(changes, list) and changes:
        try:
            described = describe_activity_changes(
                [c for c in changes if isinstance(c, dict) and c.get("label")]
            )
        except (KeyError, TypeError):
            described = ""
        if described:
            financial_change_str = f" ({described})"

    # حالة 2: مفاتيح مالية مباشرة في metadata
    if not financial_change_str:
        for old_k, new_k, lbl in (
            ("old_total", "new_total", "الإجمالي"),
            ("old_amount", "new_amount", "المبلغ"),
            ("from_amount", "to_amount", "المبلغ"),
            ("old_price", "new_price", "السعر"),
            ("amount_before", "amount_after", "المبلغ"),
            ("before", "after", "القيمة"),
        ):
            if old_k in meta and new_k in meta:
                financial_change_str = f" (تغيير {lbl} من {meta[old_k]} إلى {meta[new_k]})"
                break

    if financial_change_str:
        return f"{action_name} {entity_name}{label}:{financial_change_str}"

    if log.description and not any(k in log.description for k in ("{", "}", '":', "table")):
        return log.description

    return f"{action_name} {entity_name}{label}".strip()


def get_my_books_tab_data(tenant: Tenant) -> dict:
    """بيانات تبويب «من يمسك دفاتري» لصاحب الشركة.

    القواعد الصارمة:
    1. المصدر الوحيد لمعرفة الوكيل هو صف Engagement النشط — لا قراءة لجدول العضويات.
    2. يقال للزبون صراحةً إن الوكيل يعمل بصلاحية مدير بلا تلطيف.
    3. نشاط الوكيل داخل هذه الشركة وحدها — لا يرى شيئاً من شركات أخرى.
    4. العرض والدخول مستبعدان من السجل (view و login).
    5. التغيير المالي يظهر «من ماذا إلى ماذا».
    6. بلغة مفهومة: لا JSON ولا أسماء جداول.
    7. قائمة AgentGrantedMembership (من أضافه الوكيل أو عدل دوره).
    """
    tenant_obj = tenant if isinstance(tenant, Tenant) else Tenant.objects.get(pk=tenant)

    # 1. استخراج الوكلاء النشطين حصراً من Engagement
    #
    # **جمعٌ لا مفرد**: فرادةُ الارتباط على (موظف، شركة) لا على الشركة وحدَها
    # (`assign_platform_employee`)، فشركةٌ يعمل عليها وكيلان حالةٌ مشروعة. وكان
    # التبويبُ يعرض `first()` وحدَه — فيرى صاحبُ الشركة اسماً واحداً بينما اثنان
    # يملكان صلاحيةَ مديرٍ على دفاتره؛ وهذا نقيضُ ما وُجد التبويبُ له (قصة ٤٩).
    active_engagements = list(
        Engagement.objects.filter(tenant=tenant_obj, status=Engagement.Status.ACTIVE)
        .select_related("employee__user")
        .order_by("pk")
    )

    today = timezone.localdate()
    agents = []
    agent_user_ids = []
    for engagement in active_engagements:
        emp = engagement.employee
        user = emp.user
        if user.pk not in agent_user_ids:
            agent_user_ids.append(user.pk)
        # تقييمُ اليوم لهذا الوكيل — **يُرسَل مع التبويب لا تُترَك الواجهةُ تخمّنه**.
        # بدونه تفتح الشاشةُ بنجماتٍ فارغةٍ لصاحب شركةٍ قيّم صباحاً من الرابط، فتظنّ
        # نقرتُه التاليةَ إنشاءً وهي **تعديلٌ يستهلك حقَّه الوحيد** بلا أن يُقال له.
        row = DailyRating.objects.filter(
            tenant=tenant_obj, employee_id=emp.pk, service_date=today,
        ).first()
        agents.append({
            "id": emp.pk,
            "user_id": user.pk,
            "name": user.get_full_name() or user.username,
            "username": user.username,
            "specialty": emp.specialty,
            "assigned_at": engagement.assigned_at.isoformat(),
            "role_title": "مدير النظام والعمليات",
            "authority_notice": "يعمل وكيل المنصة بصلاحية مدير كاملة على حساب الشركة لإدارة الدفاتر المحاسبية والعمليات التشغيلية.",
            "engagement_id": engagement.pk,
            "engagement_status": engagement.status,
            # قصّة ٦٠: «لا يُطلَب منّي تقييمُ يومٍ لم يعمل فيه أحد» — **لا يُطلَب**،
            # لا «يُطلَب ثمّ يُرفَض بـ400». فالشاشةُ تعرف قبل أن تسأل.
            "worked_today": has_employee_worked_on_date(tenant_obj, emp, today),
            "today_rating": {
                "id": row.pk,
                "service_date": row.service_date.isoformat(),
                "stars": row.stars,
                "note": row.note,
                "edited_once": row.edited_once,
            } if row else None,
        })

    # إذا لم يكن هناك ارتباط نشط، نجمع موظفي المنصة الذين ارتبطوا سابقاً بهذه الشركة لعرض سجلهم التاريخي
    all_past_emp_user_ids = list(
        PlatformEmployee.objects.filter(engagements__tenant=tenant_obj)
        .values_list("user_id", flat=True)
        .distinct()
    )
    for uid in all_past_emp_user_ids:
        if uid not in agent_user_ids:
            agent_user_ids.append(uid)

    # 2. سجل العضويات الممنوحة أو المعدلة بواسطة وكيل داخل هذه الشركة
    granted_qs = (
        AgentGrantedMembership.objects.filter(tenant=tenant_obj)
        .select_related("acting_employee__user", "user")
        .order_by("-created_at")
    )
    granted_memberships = []
    for record in granted_qs:
        snap = record.identity_snapshot or {}
        target_name = snap.get("full_name") or snap.get("username") or ""
        if not target_name and record.user:
            target_name = record.user.get_full_name() or record.user.username

        roles_ar = {
            "manager": "مدير",
            "accountant": "محاسب",
            "cashier": "أمين صندوق",
            "sales": "مسؤول مبيعات",
            "purchases": "مسؤول مشتريات",
            "inventory": "أمين مخزن",
            "viewer": "مشاهد",
            "": "عضو جديد",
        }
        role_before_display = roles_ar.get(record.role_before, record.role_before or "عضو جديد")
        role_after_display = roles_ar.get(record.role_after, record.role_after)

        granted_memberships.append({
            "id": record.pk,
            "target_user_name": target_name,
            "role_before": record.role_before,
            "role_before_display": role_before_display,
            "role_after": record.role_after,
            "role_after_display": role_after_display,
            "created_at": record.created_at.isoformat(),
            "acting_employee_name": (
                record.acting_employee.user.get_full_name() or record.acting_employee.user.username
                if record.acting_employee and record.acting_employee.user
                else "وكيل المنصة"
            ),
        })

    # 3. سجل نشاط الوكيل داخل هذه الشركة وحدها (مستبعد منه view و login)
    activity_base_qs = (
        ActivityLog.objects.filter(
            tenant=tenant_obj,
            user_id__in=agent_user_ids,
        )
        .exclude(action__in=["view", "login", "logout"])
        .exclude(is_view=True)
    )
    total_activities_count = activity_base_qs.count()
    # `select_related("user")` لا زينة: الحلقةُ أدناه تقرأ `log.user` لكلّ صفّ،
    # فبدونها مئةُ صفٍّ = مئةُ استعلامٍ إضافيّ.
    activity_qs = activity_base_qs.select_related("user").order_by("-timestamp")[:MY_BOOKS_ACTIVITY_PAGE_CAP]

    activity_items = []
    for log in activity_qs:
        desc = _human_readable_activity_description(log, tenant_obj)
        activity_items.append({
            "id": log.pk,
            "timestamp": log.timestamp.isoformat(),
            "action": log.action,
            "entity_type": log.entity_type,
            "description": desc,
            "actor_name": log.user.get_full_name() or log.user.username if log.user else "الوكيل",
        })

    return {
        "agents": agents,
        # **اليومُ من الخادم لا من المتصفّح**: الواجهةُ كانت ترسل تاريخَ جهاز الزبون،
        # فمن يفتحها من خارج المنطقة — أو قبل منتصف الليل بقليل — يُنشئ تقييماً ليومٍ
        # غيرِ الذي عُرض عليه، فينقسم حقُّ التعديل الواحد على صفَّين. والتوقيت
        # `Asia/Hebron` من الإعدادات (`timezone.localdate`).
        "service_date": today.isoformat(),
        "granted_memberships": granted_memberships,
        "activity_log": activity_items,
        # العددُ الكلّيُّ من القاعدة لا `len` بعد القصّ — وإلا جمد على السقف وكذب.
        "total_activities_count": total_activities_count,
        "returned_activities_count": len(activity_items),
        "activity_page_cap": MY_BOOKS_ACTIVITY_PAGE_CAP,
        "can_suspend": bool(active_engagements),
    }


def calculate_two_health_scores(tenant: Tenant) -> dict:
    """احتساب درجتي الصحة المنفصلتين للشركة (المرحلة السابعة: م٧).

    القواعد الصارمة:
    1. «صحة الخدمة» = تقصيرنا (تجاوز أجل، إعادة عمل، مُسلَّمات مرفوضة، تقييمات منخفضة).
    2. «تعاون الزبون» = تقصيره (أعمال بانتظار العميل، ردود متأخرة، استفسارات معلقة).
    3. الخلط ممنوع: لا تدمج الدرجتين ولا تحسب متوسطاً.
    4. استهلاك الباقة وحالة الاشتراك خارج الصحة تماماً.
    5. أعلى 3 أسباب بقوالب ثابتة مسماة الجهة دون أي نموذج لغة.
    """
    tenant_obj = tenant if isinstance(tenant, Tenant) else Tenant.objects.get(pk=tenant)
    now = timezone.now()

    # --------------------------------------------------------------------------
    # 1. صحة الخدمة (تقصير المنصة والوكيل)
    # --------------------------------------------------------------------------
    service_deductions = 0
    service_reasons = []
    service_breakdown = []

    # أ. أوامر عمل تجاوزت الأجل المحدد من طرفنا
    sla_breaches_count = (
        WorkOrder.objects.filter(tenant=tenant_obj)
        .filter(
            (models.Q(approved_at__gt=models.F("deadline_at")) & models.Q(deadline_at__isnull=False))
            | (models.Q(approved_at__isnull=True) & models.Q(deadline_at__lt=now) & models.Q(deadline_at__isnull=False))
        )
        .exclude(status__in=[WorkOrder.Status.CLOSED, WorkOrder.Status.CANCELLED, WorkOrder.Status.WAITING_CUSTOMER])
        .count()
    )
    if sla_breaches_count > 0:
        deduction = sla_breaches_count * 15
        service_deductions += deduction
        text = f"علينا: {sla_breaches_count} أعمالٍ تجاوزت الأجل"
        service_reasons.append({
            "deduction": deduction,
            "text": text,
        })
        service_breakdown.append({
            "reason_key": "sla_breaches",
            "label": text,
            "count": sla_breaches_count,
            "deduction": deduction,
        })

    # ب. أوامر عمل ملغاة — **رقمٌ تشخيصيٌّ لا خصم**.
    #
    # المواصفة (§٨) تحسمها: «الإلغاءُ يظهر معدَّلَ إعادةِ عملٍ منفصلاً **لا عقوبةً
    # آليّة**، لأنّ سببَ الإلغاء قد لا يكون من الموظف» — وقد التزمت بها م٥ في
    # الدرجة المركّبة، فإعادتُها هنا تحت اسمٍ آخرَ خرقٌ لها بالباب الخلفيّ.
    cancelled_count = WorkOrder.objects.filter(
        tenant=tenant_obj, status=WorkOrder.Status.CANCELLED
    ).count()

    # ج. مُسلَّمات رُفضت في المراجعة
    rejected_deliv_count = WorkOrderDeliverable.objects.filter(
        tenant=tenant_obj,
        review_status=WorkOrderDeliverable.ReviewStatus.REJECTED,
    ).count()
    if rejected_deliv_count > 0:
        deduction = rejected_deliv_count * 10
        service_deductions += deduction
        text = f"علينا: {rejected_deliv_count} مُسلَّماتٍ رُفضت في المراجعة"
        service_reasons.append({
            "deduction": deduction,
            "text": text,
        })
        service_breakdown.append({
            "reason_key": "rejected_deliverables",
            "label": text,
            "count": rejected_deliv_count,
            "deduction": deduction,
        })

    # د. تقييمات يومية منخفضة (نجمتان أو أقل) — **بعد حدٍّ أدنى للعيّنة**.
    #
    # المواصفة (§١٠): «تقييمٌ منفردٌ لا يُستعمل لعقوبةٍ ولا قرارٍ وظيفيّ — يدخل
    # الأداءَ بعد حدٍّ أدنى من العيّنة». فنقرةٌ واحدةٌ بنجمتين كانت تُنزل صحّةَ
    # الخدمة عشرَ درجاتٍ فوراً، وهي بالضبط ما نهت عنه.
    ratings_qs = DailyRating.objects.filter(tenant=tenant_obj)
    ratings_sample = ratings_qs.count()
    low_ratings_count = ratings_qs.filter(stars__lte=2).count()
    if ratings_sample >= RATING_HEALTH_MIN_SAMPLE and low_ratings_count > 0:
        deduction = low_ratings_count * 10
        service_deductions += deduction
        text = f"علينا: {low_ratings_count} تقييماتٍ يوميةٍ منخفضة"
        service_reasons.append({
            "deduction": deduction,
            "text": text,
        })
        service_breakdown.append({
            "reason_key": "low_ratings",
            "label": text,
            "count": low_ratings_count,
            "deduction": deduction,
        })

    service_health_score = max(0, 100 - service_deductions)
    service_reasons.sort(key=lambda r: r["deduction"], reverse=True)
    service_breakdown.sort(key=lambda r: (r["deduction"], r["count"]), reverse=True)
    top_service_reasons = [r["text"] for r in service_reasons[:3]]

    # --------------------------------------------------------------------------
    # 2. تعاون الزبون (تقصير وتأخيرات الزبون)
    # --------------------------------------------------------------------------
    customer_deductions = 0
    customer_reasons = []
    customer_breakdown = []

    # أ. أوامر عمل متوقفة بانتظار العميل حالياً
    waiting_customer_count = WorkOrder.objects.filter(
        tenant=tenant_obj, status=WorkOrder.Status.WAITING_CUSTOMER
    ).count()
    if waiting_customer_count > 0:
        deduction = waiting_customer_count * 15
        customer_deductions += deduction
        text = f"بانتظار الزبون: {waiting_customer_count} أعمالٍ بانتظار الرد"
        customer_reasons.append({
            "deduction": deduction,
            "text": text,
        })
        customer_breakdown.append({
            "reason_key": "waiting_customer",
            "label": text,
            "count": waiting_customer_count,
            "deduction": deduction,
        })

    # ب. أوامر عمل تراكم فيها انتظار الزبون لأكثر من 48 ساعة
    long_waiting_count = WorkOrder.objects.filter(
        tenant=tenant_obj,
        waiting_seconds_total__gte=48 * 3600,
    ).count()
    if long_waiting_count > 0:
        deduction = long_waiting_count * 10
        customer_deductions += deduction
        text = f"بانتظار الزبون: {long_waiting_count} أعمالٍ تأخّر ردّه عليها أكثر من ٤٨ ساعة"
        customer_reasons.append({
            "deduction": deduction,
            "text": text,
        })
        customer_breakdown.append({
            "reason_key": "long_waiting",
            "label": text,
            "count": long_waiting_count,
            "deduction": deduction,
        })

    # ج. استفسارات مرئية للزبون معلقة في أوامر عمل بانتظار العميل
    pending_comments_count = WorkOrderComment.objects.filter(
        tenant=tenant_obj,
        visibility=WorkOrderComment.Visibility.CLIENT_VISIBLE,
        work_order__status=WorkOrder.Status.WAITING_CUSTOMER,
    ).count()
    if pending_comments_count > 0:
        deduction = pending_comments_count * 5
        customer_deductions += deduction
        text = f"بانتظار الزبون: {pending_comments_count} استفساراتٍ معلّقة"
        customer_reasons.append({
            "deduction": deduction,
            "text": text,
        })
        customer_breakdown.append({
            "reason_key": "pending_comments",
            "label": text,
            "count": pending_comments_count,
            "deduction": deduction,
        })

    customer_cooperation_score = max(0, 100 - customer_deductions)
    customer_reasons.sort(key=lambda r: r["deduction"], reverse=True)
    customer_breakdown.sort(key=lambda r: (r["deduction"], r["count"]), reverse=True)
    top_customer_reasons = [r["text"] for r in customer_reasons[:3]]

    return {
        # رقمٌ تشخيصيٌّ يُعرَض ولا يُخصَم — قرارُ المواصفة §٨.
        "rework_diagnostic": {
            "cancelled_work_orders": cancelled_count,
            "counts_against_score": False,
        },
        "ratings_sample": {
            "size": ratings_sample,
            "min_sample_size": RATING_HEALTH_MIN_SAMPLE,
            "counts_against_score": ratings_sample >= RATING_HEALTH_MIN_SAMPLE,
        },
        "service_health": {
            "score": service_health_score,
            "status": "excellent" if service_health_score >= 90 else "good" if service_health_score >= 70 else "needs_attention",
            "top_reasons": top_service_reasons,
            "breakdown": service_breakdown,
        },
        "customer_cooperation": {
            "score": customer_cooperation_score,
            "status": "excellent" if customer_cooperation_score >= 90 else "good" if customer_cooperation_score >= 70 else "needs_attention",
            "top_reasons": top_customer_reasons,
            "breakdown": customer_breakdown,
        },
    }


# ==============================================================================
# التذكرة 210-B: فحص صحة الدفاتر والتشغيل، والإسناد والطاقة، واكتساب العميل
# ==============================================================================


class HealthCheckError(PlatformOpsError):
    """خطأ في عمليات فحص صحة الشركة."""


class HealthCheckConflict(HealthCheckError):
    def __init__(self, code: str, detail: str):
        super().__init__(code, detail, status_code=409)


class AcquisitionError(PlatformOpsError):
    """خطأ في تسجيل اكتساب العميل."""


class AcquisitionConflict(AcquisitionError):
    def __init__(self, code: str, detail: str):
        super().__init__(code, detail, status_code=409)


#: كتالوج بنود فحص صحة الشركة — ثابتٌ في الكود لا إدخالاً حرّاً (§٦، §١١).
#: `auto=True` تعني أن `_compute_auto_health_evidence` تملأ دليله عند الإنشاء/التحديث،
#: وغير الآلي يبدأ `FOLLOW_UP` بلا دليل حتى يُدخله السوبر أدمن يدوياً.
HEALTH_CHECK_ITEM_CATALOG: dict[str, dict] = {
    "opening_balance_completeness": {"label": "اكتمال القيد الافتتاحي", "mandatory": True, "auto": False},
    "unposted_sales_documents": {"label": "مستندات مبيعات غير مرحَّلة", "mandatory": True, "auto": True},
    "bank_reconciliation": {"label": "مطابقة الحسابات البنكية", "mandatory": True, "auto": False},
    "receivables_aging": {"label": "تقادم ذمم العملاء", "mandatory": False, "auto": True},
    "fiscal_periods": {"label": "ضبط الفترات المالية", "mandatory": True, "auto": False},
    "inventory_provisional_layers": {"label": "طبقات تكلفة مخزون مؤقتة", "mandatory": False, "auto": True},
    "review_errors": {"label": "أخطاء مراجعة سابقة", "mandatory": False, "auto": False},
}

#: وحدات حِمل الشركة حسب تعقيد أحدث فحصٍ تأسيسي معتمد لها — ثابتٌ واحد موثَّق (§٦).
#: شركة onboarding أو بلا فحصٍ تأسيسي بعد تُحتسب بوسط `medium` حتى يُعتمد فحصها.
CAPACITY_LOAD_UNITS: dict[str, int] = {
    CompanyHealthCheck.Complexity.LOW: 1,
    CompanyHealthCheck.Complexity.MEDIUM: 2,
    CompanyHealthCheck.Complexity.HIGH: 3,
}
DEFAULT_CAPACITY_LOAD_UNITS = CAPACITY_LOAD_UNITS[CompanyHealthCheck.Complexity.MEDIUM]


def _log_operation_event(
    tenant,
    *,
    domain: str,
    action: str,
    subject_id: int,
    actor=None,
    correlation_id: str = "",
    reason: str = "",
    details: dict | None = None,
):
    """حدثُ تدقيقٍ واحد غير قابل للمحو لعمليات الإسناد/الصحة/الاكتساب — نمط `_log_subscription_event`."""
    return PlatformOperationEvent.objects.create(
        tenant_id=getattr(tenant, "pk", tenant),
        domain=domain,
        action=action,
        subject_id=subject_id,
        reason=str(reason or "")[:500],
        actor=actor if getattr(actor, "pk", None) else None,
        correlation_id=str(correlation_id or "")[:64],
        details=details or {},
    )


def _compute_auto_health_evidence(tenant_obj: Tenant) -> dict[str, dict]:
    """يحسب أدلة البنود الآلية فقط — قراءةٌ صرفة بلا أي كتابة.

    كل بندٍ لا يمكن قياسُه بأمانٍ هنا (افتتاحية قد تُنشئ صفاً بصمت، مطابقة بنكية،
    فترات مالية، أخطاء مراجعة تلزمها بيانات بوابة المحاسب) يبقى **يدوياً** عمداً —
    القرار المسجَّل في تقرير التسليم لا تخميناً.
    """
    from sales.models import SalesInvoice

    evidence: dict[str, dict] = {}

    unposted_count = (
        SalesInvoice.objects.filter(tenant=tenant_obj)
        .exclude(status=SalesInvoice.STATUS_POSTED)
        .count()
    )
    evidence["unposted_sales_documents"] = {
        "evidence_value": Decimal(unposted_count),
        "evidence_note": f"{unposted_count} {term(tenant_obj, 'doc.sales_invoice')} غير مرحَّلة",
        "status": (
            CompanyHealthCheckItem.ItemStatus.HEALTHY if unposted_count == 0
            else CompanyHealthCheckItem.ItemStatus.RISK if unposted_count > 10
            else CompanyHealthCheckItem.ItemStatus.FOLLOW_UP
        ),
    }

    today = timezone.localdate()
    overdue_count = (
        SalesInvoice.objects.filter(tenant=tenant_obj, status=SalesInvoice.STATUS_POSTED)
        .filter(Q(due_date__lt=today) | Q(due_date__isnull=True, invoice_date__lt=today))
        .exclude(amount_paid__gte=models.F("grand_total"))
        .count()
    )
    evidence["receivables_aging"] = {
        "evidence_value": Decimal(overdue_count),
        "evidence_note": f"{overdue_count} فاتورة متأخرة السداد",
        "status": (
            CompanyHealthCheckItem.ItemStatus.HEALTHY if overdue_count == 0
            else CompanyHealthCheckItem.ItemStatus.RISK if overdue_count > 5
            else CompanyHealthCheckItem.ItemStatus.FOLLOW_UP
        ),
    }

    from inventory.fifo import pending_provisional_layers

    layers_count = len(pending_provisional_layers(tenant_id=tenant_obj.pk))
    evidence["inventory_provisional_layers"] = {
        "evidence_value": Decimal(layers_count),
        "evidence_note": f"{layers_count} طبقة تكلفة مؤقتة معلَّقة",
        "status": (
            CompanyHealthCheckItem.ItemStatus.HEALTHY if layers_count == 0
            else CompanyHealthCheckItem.ItemStatus.RISK if layers_count > 20
            else CompanyHealthCheckItem.ItemStatus.FOLLOW_UP
        ),
    }
    return evidence


@transaction.atomic
def create_health_check_draft(
    *,
    tenant,
    kind: str = CompanyHealthCheck.Kind.BASELINE,
    period=None,
    notes: str = "",
    actor=None,
) -> CompanyHealthCheck:
    """ينشئ فحص صحة مسودة لشركةٍ مؤهَّلة للخدمة وحدها — يملأ البنود الآلية فوراً.

    فحصٌ جديدٌ صفٌّ جديدٌ دوماً (لا تعديل على صفّ سابق) — التاريخ يبقى كاملاً.
    """
    tenant_obj = tenant if isinstance(tenant, Tenant) else Tenant.objects.filter(pk=tenant).first()
    if tenant_obj is None:
        raise HealthCheckError("tenant_not_found", "الشركة غير موجودة.")
    if tenant_obj.pk not in set(eligible_service_tenant_ids()):
        raise HealthCheckError(
            "subscription_not_eligible", "خدمة المتابعة والإدخال غير مؤهَّلة لهذه الشركة.",
        )
    if kind not in CompanyHealthCheck.Kind.values:
        raise HealthCheckError("invalid_kind", f"نوع الفحص غير صالح: {kind}")

    check_period = period or timezone.localdate()
    if kind == CompanyHealthCheck.Kind.MONTHLY:
        check_period = check_period.replace(day=1)

    check = CompanyHealthCheck.objects.create(
        tenant=tenant_obj,
        kind=kind,
        status=CompanyHealthCheck.Status.DRAFT,
        period=check_period,
        notes=str(notes or ""),
        created_by=actor if getattr(actor, "pk", None) else None,
    )
    auto_evidence = _compute_auto_health_evidence(tenant_obj)
    for code, meta in HEALTH_CHECK_ITEM_CATALOG.items():
        signal = auto_evidence.get(code) if meta["auto"] else None
        CompanyHealthCheckItem.objects.create(
            health_check=check,
            code=code,
            status=signal["status"] if signal else CompanyHealthCheckItem.ItemStatus.FOLLOW_UP,
            evidence_value=signal["evidence_value"] if signal else None,
            evidence_note=signal["evidence_note"] if signal else "",
            source=CompanyHealthCheckItem.Source.AUTO if meta["auto"] else CompanyHealthCheckItem.Source.MANUAL,
            mandatory=meta["mandatory"],
        )
    return check


ALLOWED_HEALTH_CHECK_UPDATE_FIELDS = frozenset({"complexity", "notes", "period"})


@transaction.atomic
def update_health_check(*, check, **changes) -> CompanyHealthCheck:
    """يعدّل حقول الفحص نفسه (التعقيد والملاحظات) على مسودة — التعقيد إلزامي قبل الاعتماد."""
    unknown = set(changes) - ALLOWED_HEALTH_CHECK_UPDATE_FIELDS
    if unknown:
        raise HealthCheckError("unsupported_field", f"حقل غير مسموح بتعديله: {', '.join(sorted(unknown))}")
    if changes.get("complexity") and changes["complexity"] not in CompanyHealthCheck.Complexity.values:
        raise HealthCheckError("invalid_complexity", f"تعقيد غير صالح: {changes['complexity']}")

    check_pk = getattr(check, "pk", check)
    locked_check = CompanyHealthCheck.objects.select_for_update().get(pk=check_pk)
    if locked_check.status != CompanyHealthCheck.Status.DRAFT:
        raise HealthCheckConflict("health_check_immutable", "لا يمكن تعديل فحصٍ معتمد.")
    for field, value in changes.items():
        setattr(locked_check, field, value)
    locked_check.save(update_fields=[*changes.keys(), "updated_at"])
    return locked_check


@transaction.atomic
def refresh_health_check_auto_items(*, check) -> CompanyHealthCheck:
    """يعيد حساب البنود الآلية فقط على مسودة — لا يمسّ البنود اليدوية ولا يعمل على فحصٍ معتمد."""
    check_pk = getattr(check, "pk", check)
    locked_check = CompanyHealthCheck.objects.select_for_update().get(pk=check_pk)
    if locked_check.status != CompanyHealthCheck.Status.DRAFT:
        raise HealthCheckConflict("health_check_immutable", "لا يمكن تحديث بنود فحصٍ معتمد.")
    tenant_obj = Tenant.objects.get(pk=locked_check.tenant_id)
    auto_evidence = _compute_auto_health_evidence(tenant_obj)
    now = timezone.now()
    for code, signal in auto_evidence.items():
        CompanyHealthCheckItem.objects.filter(health_check=locked_check, code=code).update(
            status=signal["status"],
            evidence_value=signal["evidence_value"],
            evidence_note=signal["evidence_note"],
            updated_at=now,
        )
    return locked_check


ALLOWED_HEALTH_ITEM_UPDATE_FIELDS = frozenset({
    "status", "evidence_value", "evidence_note", "action", "owner", "due_date",
})


@transaction.atomic
def update_health_check_item(*, item, **changes) -> CompanyHealthCheckItem:
    """يعدّل بنداً واحداً على مسودة — الفحص المعتمد غير قابل للتعديل."""
    unknown = set(changes) - ALLOWED_HEALTH_ITEM_UPDATE_FIELDS
    if unknown:
        raise HealthCheckError("unsupported_field", f"حقل غير مسموح بتعديله: {', '.join(sorted(unknown))}")
    if "status" in changes and changes["status"] not in CompanyHealthCheckItem.ItemStatus.values:
        raise HealthCheckError("invalid_item_status", f"حالة بند غير صالحة: {changes['status']}")

    item_pk = getattr(item, "pk", item)
    locked_item = CompanyHealthCheckItem.objects.select_for_update().get(pk=item_pk)
    check_status = (
        CompanyHealthCheck.objects.filter(pk=locked_item.health_check_id).values_list("status", flat=True).first()
    )
    if check_status != CompanyHealthCheck.Status.DRAFT:
        raise HealthCheckConflict("health_check_immutable", "لا يمكن تعديل بندٍ في فحصٍ معتمد.")

    for field, value in changes.items():
        setattr(locked_item, field, value)
    locked_item.save(update_fields=[*changes.keys(), "updated_at"])
    return locked_item


def latest_approved_baseline(tenant) -> CompanyHealthCheck | None:
    """أحدث فحصٍ تأسيسيٍّ معتمد لشركة — «الأساس الحالي» في كل مكانٍ يُستعمل فيه."""
    tenant_id = getattr(tenant, "pk", tenant)
    return (
        CompanyHealthCheck.objects.filter(
            tenant_id=tenant_id,
            kind=CompanyHealthCheck.Kind.BASELINE,
            status=CompanyHealthCheck.Status.APPROVED,
        )
        .order_by("-approved_at")
        .first()
    )


@transaction.atomic
def approve_health_check(*, check, actor=None, correlation_id: str = "") -> CompanyHealthCheck:
    """يعتمد فحصاً — ذرّيّ ومقفول، ويرفض بوضوح نقص الدليل أو التعقيد قبل الاعتماد."""
    check_pk = getattr(check, "pk", check)
    locked_check = CompanyHealthCheck.objects.select_for_update().get(pk=check_pk)
    if locked_check.status == CompanyHealthCheck.Status.APPROVED:
        raise HealthCheckConflict("already_approved", "الفحص معتمد بالفعل.")
    if not locked_check.complexity:
        raise HealthCheckError("complexity_required", "قدّر تعقيد الشركة قبل اعتماد الفحص.")

    missing = list(
        locked_check.items.filter(mandatory=True, evidence_value__isnull=True)
        .filter(Q(evidence_note__isnull=True) | Q(evidence_note=""))
        .values_list("code", flat=True)
    )
    if missing:
        raise HealthCheckError(
            "evidence_missing", f"بنود إلزامية بلا دليل رقمي أو ملاحظة: {', '.join(missing)}",
        )

    locked_check.status = CompanyHealthCheck.Status.APPROVED
    locked_check.approved_by = actor if getattr(actor, "pk", None) else None
    locked_check.approved_at = timezone.now()
    locked_check.save(update_fields=["status", "approved_by", "approved_at", "updated_at"])
    _log_operation_event(
        locked_check.tenant_id,
        domain=PlatformOperationEvent.Domain.HEALTH_CHECK,
        action=PlatformOperationEvent.Action.HEALTH_CHECK_APPROVED,
        subject_id=locked_check.pk,
        actor=actor,
        correlation_id=correlation_id,
        details={"kind": locked_check.kind, "complexity": locked_check.complexity},
    )
    return locked_check


#: رمزُ البند ← نوعُ أمر العمل الأنسب لمعالجته — تقريبٌ معقول لا حسمٌ نهائي (خارج 210-B تدقيقه).
_HEALTH_ITEM_WORK_ORDER_KIND = {
    "opening_balance_completeness": WorkOrder.Kind.DATA_ENTRY,
    "unposted_sales_documents": WorkOrder.Kind.DATA_ENTRY,
    "bank_reconciliation": WorkOrder.Kind.REVIEW,
    "receivables_aging": WorkOrder.Kind.REVIEW,
    "fiscal_periods": WorkOrder.Kind.ADMIN_DIRECTIVE,
    "inventory_provisional_layers": WorkOrder.Kind.REVIEW,
    "review_errors": WorkOrder.Kind.REVIEW,
}


@transaction.atomic
def convert_health_check_item_to_work_order(*, item, actor=None, correlation_id: str = "") -> WorkOrder:
    """يحوّل بند FOLLOW_UP/RISK إلى أمر عمل ويربطه — تكرار الاستدعاء idempotent يعيد نفس الأمر."""
    item_pk = getattr(item, "pk", item)
    locked_item = CompanyHealthCheckItem.objects.select_for_update().get(pk=item_pk)
    if locked_item.work_order_id:
        return locked_item.work_order
    if locked_item.status not in (CompanyHealthCheckItem.ItemStatus.FOLLOW_UP, CompanyHealthCheckItem.ItemStatus.RISK):
        raise HealthCheckError("item_not_convertible", "لا يجوز تحويل بندٍ سليم أو غير منطبق إلى أمر عمل.")

    check = CompanyHealthCheck.objects.select_related("tenant").get(pk=locked_item.health_check_id)
    label = HEALTH_CHECK_ITEM_CATALOG.get(locked_item.code, {}).get("label", locked_item.code)
    work_order = create_work_order(
        tenant=check.tenant,
        title=f"معالجة بند صحة: {label}",
        kind=_HEALTH_ITEM_WORK_ORDER_KIND.get(locked_item.code, WorkOrder.Kind.ADMIN_DIRECTIVE),
        source=WorkOrder.Source.ADMIN,
        description=locked_item.evidence_note or locked_item.action or "",
        created_by=actor if getattr(actor, "pk", None) else None,
    )
    locked_item.work_order = work_order
    locked_item.save(update_fields=["work_order", "updated_at"])
    _log_operation_event(
        check.tenant_id,
        domain=PlatformOperationEvent.Domain.HEALTH_CHECK,
        action=PlatformOperationEvent.Action.HEALTH_CHECK_ITEM_CONVERTED,
        subject_id=locked_item.pk,
        actor=actor,
        correlation_id=correlation_id,
        details={"code": locked_item.code, "work_order_id": work_order.pk},
    )
    return work_order


def compare_health_baseline(*, tenant) -> dict:
    """يقارن آخر فحصين تأسيسيين معتمدين بنداً بنداً — قراءةٌ صرفة لا تُنسَب لأي موظف (§٦)."""
    tenant_id = getattr(tenant, "pk", tenant)
    approved = list(
        CompanyHealthCheck.objects.filter(
            tenant_id=tenant_id,
            kind=CompanyHealthCheck.Kind.BASELINE,
            status=CompanyHealthCheck.Status.APPROVED,
        )
        .order_by("-approved_at")[:2]
    )
    if not approved:
        return {"baseline": None, "current": None, "changes": []}

    current = approved[0]
    baseline = approved[1] if len(approved) > 1 else None
    current_items = {row.code: row for row in current.items.all()}
    baseline_items = {row.code: row for row in baseline.items.all()} if baseline else {}

    changes = []
    for code, row in current_items.items():
        previous = baseline_items.get(code)
        previous_status = previous.status if previous else None
        if previous_status != row.status:
            changes.append({"code": code, "from_status": previous_status, "to_status": row.status})
    return {"baseline": baseline, "current": current, "changes": changes}


def _tenant_load_units_map(tenant_ids) -> dict[int, int]:
    """وحدات حِمل عدّة شركات باستعلامٍ واحد — الصيغةُ الجمعيّة لـ`_tenant_load_units` (§٦).

    شاشةُ الإسناد تقيس كلّ موظفٍ على كلّ شركات ارتباطاته النشطة، فحسابُ الوحدات
    شركةً شركةً يعني استعلاماً لكلّ ارتباطٍ لكلّ موظف. هنا استعلامٌ واحدٌ للجميع.
    """
    ids = {getattr(tenant_id, "pk", tenant_id) for tenant_id in tenant_ids}
    if not ids:
        return {}
    complexity_by_tenant: dict[int, str] = {}
    rows = (
        CompanyHealthCheck.objects.filter(
            tenant_id__in=ids,
            kind=CompanyHealthCheck.Kind.BASELINE,
            status=CompanyHealthCheck.Status.APPROVED,
        )
        .order_by("tenant_id", "-approved_at")
        .values_list("tenant_id", "complexity")
    )
    for tenant_id, complexity in rows:
        # الترتيبُ يضع أحدثَ معتمدٍ أولاً، فأوّلُ صفٍّ لكلّ شركة هو أساسُها الحالي.
        complexity_by_tenant.setdefault(tenant_id, complexity)
    return {
        tenant_id: CAPACITY_LOAD_UNITS.get(
            complexity_by_tenant.get(tenant_id) or "", DEFAULT_CAPACITY_LOAD_UNITS,
        )
        for tenant_id in ids
    }


def _tenant_load_units(tenant) -> int:
    """وحدات حِمل شركة من تعقيد أحدث فحصٍ تأسيسي معتمد لها — وسطٌ إن لم يوجد بعد (§٦)."""
    tenant_id = getattr(tenant, "pk", tenant)
    return _tenant_load_units_map([tenant_id])[tenant_id]


def signed_usage_units(event_type, units) -> Decimal:
    """إشارةُ وحدات حدث استخدامٍ — تُقرأ من **نوعه** لا من رقمه.

    `REVERSAL` يخزّن وحداتِه موجبةً كالأصل تماماً (`reverse_usage_event`)، فجمعٌ
    ساذجٌ يَعدّ العكسَ استهلاكاً ثانياً. والقاعدةُ تُقرأ في أكثر من موضعٍ (محورُ
    الإنجاز، اقتراحُ المقام، الربحيّة) فعُرّفت مرّةً واحدةً تُستدعى.
    """
    amount = Decimal(units or 0)
    return amount if event_type == ServiceUsageEvent.EventType.USAGE else -amount


def _would_exceed_capacity(capacity_target, projected_load) -> bool:
    """هل يتجاوز الحِملُ المتوقَّع طاقةَ الموظف المستهدفة؟

    `capacity_target` صفراً يعني «لم تُضبط بعد» لا «طاقته صفر» — وهو **افتراضُ
    النموذج**، ومعناه نفسُه في مقام «الإنتاجية المنجزة» (#207) وفي كشف الحمل
    الزائد بشريط التدخّل. وتُضبط منذ 210-ز عبر
    `set_employee_targets` (`PATCH /employees/{id}/targets/`) لا من الـshell وحدَه؛
    أمّا مقامُ محور الإنجاز فله حقلُه `monthly_units_target` على سُلَّمٍ آخر.
    بغير هذا يُرفض كلُّ إسنادٍ لكلّ موظفٍ حقيقيٍّ برمز `capacity_exceeded` ويُطلب
    سببُ تجاوزٍ في كلّ مرة — والاختبارات وحدها تنجو لأنها تضبط الطاقة صراحةً.
    """
    target = Decimal(capacity_target or 0)
    if target <= 0:
        return False
    return Decimal(projected_load) > target


def employee_capacity_snapshot(employee, *, load_units_by_tenant: dict[int, int] | None = None) -> dict:
    """حِمل موظف المنصة الحالي وباقي طاقته — مجموع وحدات حِمل شركات ارتباطاته النشطة.

    `load_units_by_tenant` خريطةٌ محسوبةٌ مسبقاً تمرّرها القوائم كي لا يتكرّر استعلامُ
    وحدات الحِمل لكلّ موظف.
    """
    employee_id = getattr(employee, "pk", employee)
    active_tenant_ids = list(
        Engagement.objects.filter(employee_id=employee_id, status=Engagement.Status.ACTIVE)
        .values_list("tenant_id", flat=True)
    )
    load_units = (
        load_units_by_tenant if load_units_by_tenant is not None else _tenant_load_units_map(active_tenant_ids)
    )
    load = sum(load_units.get(tenant_id, DEFAULT_CAPACITY_LOAD_UNITS) for tenant_id in active_tenant_ids)
    capacity_target = (
        PlatformEmployee.objects.filter(pk=employee_id).values_list("capacity_target", flat=True).first()
        or Decimal("0.00")
    )
    return {
        "load": load,
        "capacity_target": capacity_target,
        "remaining": Decimal(capacity_target) - Decimal(load),
        "active_engagements_count": len(active_tenant_ids),
    }


#: كم شهراً مكتملاً يُقرأ لاشتقاق مقاديرِ مقام الإنجاز الثلاثة.
MONTHLY_UNITS_TARGET_LOOKBACK_MONTHS = 3


def assigned_eligible_units_by_employee(
    employee_ids, employee_tenant_pairs, *, date_from, date_to,
) -> tuple[dict[int, Decimal], dict[int, int]]:
    """وحداتُ العمل **المُسنَد** لكلّ موظّفٍ في مدىً — مقامُ محور الإنجاز عينُه.

    مصدرُ حقيقةٍ واحدٌ يستدعيه المحورُ نفسُه واقتراحُ المستهدَف معاً: اقتراحٌ
    يُشتقّ من البسط (الوحداتِ المعتمدة) بدل المقام يقع دائماً **دونه**، فيَربِط
    عبر `min()` ويرفع كلَّ درجةٍ بلا عملٍ إضافيٍّ واحد.

    والرابطُ بلا نظيرٍ في الكتالوج **يُعدّ ولا يُطرح صامتاً**: طرحُه يصغّر المقامَ
    فيرفع الدرجة، فيُعرض العددُ مع النتيجة ليُقرأ النقصُ بدل أن يُجمَّل.
    """
    ids = list(employee_ids)
    units: dict[int, Decimal] = {employee_id: Decimal("0.00") for employee_id in ids}
    uncatalogued: dict[int, int] = {employee_id: 0 for employee_id in ids}
    pairs = set(employee_tenant_pairs)
    if not ids or not pairs:
        return units, uncatalogued

    assigned_qs = WorkOrder.objects.filter(
        assignee_id__in=ids, tenant_id__in={tenant_id for _, tenant_id in pairs},
    ).exclude(status=WorkOrder.Status.WAITING_CUSTOMER)
    assigned_qs = filter_local_date_range(assigned_qs, "received_at", date_from=date_from, date_to=date_to)
    # الشركةُ تُقابَل بصاحبها: مجموعةُ الشركات اتّحادُ الجميع، فبلا هذا الشرط يُنسب
    # عملُ شركةٍ إلى موظّفٍ لا ارتباطَ `standard` له بها.
    owner_by_work_order = {
        pk: assignee_id
        for pk, assignee_id, tenant_id in assigned_qs.values_list("pk", "assignee_id", "tenant_id")
        if (assignee_id, tenant_id) in pairs
    }
    if not owner_by_work_order:
        return units, uncatalogued

    catalog = get_active_service_unit_catalog()
    entries_by_type = (
        {entry.document_type: entry for entry in catalog.entries.all()} if catalog is not None else {}
    )
    for link in WorkOrderDocumentLink.objects.filter(work_order_id__in=owner_by_work_order).only(
        "work_order_id", "document_type", "line_count", "complexity",
    ):
        owner = owner_by_work_order[link.work_order_id]
        entry = entries_by_type.get(link.document_type)
        if entry is None:
            uncatalogued[owner] += 1
            continue
        units[owner] += entry.units_for(link.line_count, link.complexity)
    return units, uncatalogued


def _monthly_units_samples(employee_ids, months) -> dict[int, list[Decimal]]:
    """وحداتُ العمل **المُسنَد** لكلّ موظّفٍ في كلّ شهرٍ من قائمةٍ.

    المستهدَفُ سقفٌ على **المقام**، فعيّنتُه من جنس المقام: وحداتِ المُسنَد لا
    وحداتِ المعتمَد. والمعتمَدُ بسطٌ يقع دائماً دون المقام، فاقتراحٌ مبنيٌّ عليه
    يَربِط عبر `min()` في كلّ شهرٍ ويرفع كلَّ درجةٍ بلا عملٍ إضافيٍّ واحد.

    والشركاتُ محصورةٌ بارتباطات `standard` لكلّ موظّفٍ على حدةٍ كما في المحور (§٥
    تستبعد `onboarding`). والاستعلامُ مجمَّعٌ للجميع لأنّ بديلَ الزملاء يمرّ على
    كلّ موظّفٍ نشطٍ في كلّ نداء `GET`، فحلقةٌ لكلّ موظّفٍ تضرب الاستعلاماتِ في عددهم.
    """
    ids = list(employee_ids)
    samples: dict[int, list[Decimal]] = {employee_id: [] for employee_id in ids}
    if not ids:
        return samples
    pairs = set(
        Engagement.objects.filter(
            employee_id__in=ids, kind=Engagement.Kind.STANDARD,
        ).values_list("employee_id", "tenant_id")
    )
    if not pairs:
        return samples

    for year, month in months:
        totals, _ = assigned_eligible_units_by_employee(
            ids, pairs,
            date_from=datetime.date(year, month, 1),
            date_to=datetime.date(year, month, calendar.monthrange(year, month)[1]),
        )
        for employee_id, total in totals.items():
            if total > Decimal("0.00"):
                samples[employee_id].append(total)
    return samples


def _complete_months_before(year: int, month: int, count: int) -> list[tuple[int, int]]:
    """الأشهرُ المكتملةُ السابقةُ لشهرٍ — الشهرُ الجاري ناقصٌ فلا يُقاس عليه."""
    months: list[tuple[int, int]] = []
    y, m = year, month
    for _ in range(count):
        m -= 1
        if m == 0:
            y, m = y - 1, 12
        months.append((y, m))
    return months


def suggest_monthly_units_targets(employee, *, at=None) -> dict:
    """ثلاثةُ مقاديرَ لمقام الإنجاز، **مشتقّةٌ من إنتاجٍ وقع فعلاً** لا من ثوابتَ مخترَعة.

    مقامُ درجةٍ رقمٌ يقرّر راتباً وترتيباً، ورقمٌ مخترَعٌ فيه يصنع درجةً مخترَعة.
    فالمقاديرُ تُقرأ من أشهر الموظّف المكتملة **بوحدات العمل المُسنَد** (جنسِ المقام
    نفسِه لا جنسِ البسط): الأدنى أضعفُ شهرٍ، والمتوسّط وسيطُها، والأعلى أقواها.
    فـ«الأعلى» يعني «كشهرِك الأقوى» — أشدُّها لا أيسرُها — لا رقماً من الهواء.

    وحين لا تاريخَ للموظّف بعد — أوّلُ شهرٍ له — تُشتقّ من توزيع زملائه للأشهر
    نفسِها (`basis="peers"`). وإن كانت المنصّةُ كلُّها بلا تاريخ، تعود
    `targets=None` بـ`basis="no_history"`: **لا تُخترع أرقام** — يكتب المديرُ رقمَه
    بيده أو يترك الحقلَ صفراً فيكون المقامُ وحداتِ المُسنَد كلَّها.
    """
    moment = at or timezone.localtime()
    months = _complete_months_before(moment.year, moment.month, MONTHLY_UNITS_TARGET_LOOKBACK_MONTHS)
    employee_id = getattr(employee, "pk", employee)

    samples = _monthly_units_samples([employee_id], months)[employee_id]
    basis = "self"
    if not samples:
        basis = "peers"
        peer_ids = list(
            PlatformEmployee.objects.filter(status=PlatformEmployee.Status.ACTIVE)
            .exclude(pk=employee_id).values_list("pk", flat=True)
        )
        for peer_samples in _monthly_units_samples(peer_ids, months).values():
            samples.extend(peer_samples)
    if not samples:
        return {
            "basis": "no_history",
            "months": [{"year": year, "month": month} for (year, month) in months],
            "targets": None,
        }

    ordered = sorted(samples)
    middle = ordered[len(ordered) // 2] if len(ordered) % 2 else (
        (ordered[len(ordered) // 2 - 1] + ordered[len(ordered) // 2]) / Decimal("2")
    )

    def quantize(value):
        return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    return {
        "basis": basis,
        "months": [{"year": year, "month": month} for (year, month) in months],
        "targets": {
            "low": float(quantize(ordered[0])),
            "medium": float(quantize(middle)),
            "high": float(quantize(ordered[-1])),
        },
        "sample_count": len(ordered),
    }


def set_employee_targets(
    *, employee, capacity_target=None, monthly_units_target=None, actor=None,
) -> PlatformEmployee:
    """ضبطُ مستهدفَي الموظّف — الحقلان الوحيدان اللذان لم يكن لهما بابٌ في النظام.

    كلاهما كان يُملأ من الـshell وحدَه: `PlatformEmployeeViewSet` للقراءة فقط، ولا
    `admin.py` في التطبيق، ولا حقلَ تحريرٍ في أيّ شاشة — فمقامُ درجةِ الموظّف وطاقةُ
    إسناده صفرٌ لكلّ موظّفٍ حقيقيّ إلى الأبد.

    **ولا يُمرَّران معاً بلا تمييز**: `capacity_target` يُقاس بالشركات الموزونة وبعدد
    الأوامر، و`monthly_units_target` بوحدات المستندات — فكلٌّ يُضبط وحدَه ويُسجَّل
    وحدَه، ومن يمرّر `None` لا يمسّ حقلَه.

    وتغييرُ أيٍّ منهما يغيّر درجةً ومحفظةً وشريطَ تدخّل، فلا يمرّ بلا أثر: `قبلُ وبعدُ`
    في `PlatformActivityLog`.
    """
    updates: dict[str, Decimal] = {}
    for field_name, raw in (
        ("capacity_target", capacity_target),
        ("monthly_units_target", monthly_units_target),
    ):
        if raw is None:
            continue
        try:
            value = Decimal(str(raw))
        except (InvalidOperation, TypeError, ValueError):
            raise PlatformOpsError("invalid_target", f"قيمةُ «{field_name}» ليست رقماً.")
        if value < Decimal("0.00"):
            raise PlatformOpsError("invalid_target", "المستهدَفُ لا يكون سالباً.")
        updates[field_name] = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    if not updates:
        raise PlatformOpsError("no_target_provided", "لم يُمرَّر أيُّ مستهدَفٍ لضبطه.")

    with transaction.atomic():
        locked = PlatformEmployee.objects.select_for_update().get(pk=getattr(employee, "pk", employee))
        before = {name: getattr(locked, name) for name in updates}
        for name, value in updates.items():
            setattr(locked, name, value)
        locked.save(update_fields=[*updates, "updated_at"])

        # داخلَ المعاملة: سجلٌّ يفشل بعد حفظٍ مُعتمَدٍ يترك مقاماً تغيّر بلا
        # «قبلُ وبعدُ»، فتصير كلُّ درجةٍ حُسبت قبله غيرَ قابلةٍ للمراجعة.
        log_platform_activity(
            employee=locked,
            action=PlatformActivityLog.Action.OTHER,
            description="ضبطُ مستهدفات الموظّف",
            entity_type="employee_targets",
            entity_id=locked.pk,
            details={
                "operation": "set_employee_targets",
                "actor_user_id": getattr(actor, "pk", None),
                "before": {name: str(value) for name, value in before.items()},
                "after": {name: str(value) for name, value in updates.items()},
            },
        )
    return locked


def set_employee_profile_card(
    *, employee, photo_url=None, phone=None, job_title=None, is_manager: bool, actor=None,
) -> PlatformEmployee:
    """ضبطُ حقول بطاقة الموظّف الشخصيّة الثلاثة (211-Q).

    `job_title` لمدير العمليات وحده — عنوانُ العرض تعيينُ صاحب العمل ويظهر على
    لوحة الفريق، خلافاً لـ`specialty` المفتاحيّ. أمّا `photo_url` و`phone` فبياناتُ
    الموظّف هو، يضبطهما بنفسه أو مديرُه. ومن يمرّر `None` لا يمسّ حقلَه.
    """
    if job_title is not None and not is_manager:
        raise PlatformOpsError(
            "job_title_is_manager_only", "المسمّى الوظيفي لمدير العمليات وحده.", status_code=403,
        )

    updates: dict[str, str] = {}
    for field_name, raw in (
        ("photo_url", photo_url),
        ("phone", phone),
        ("job_title", job_title),
    ):
        if raw is None:
            continue
        updates[field_name] = str(raw).strip()

    if not updates:
        raise PlatformOpsError("no_field_provided", "لم يُمرَّر أيُّ حقلٍ لضبطه.")

    # **القيدُ المُعلَن في النموذج لا يُنفَّذ من تلقائه**: `save()` لا يستدعي
    # المدقّقات، فيبقى `max_length` و`URLField` توثيقاً لا حارساً. وSQLite في
    # الاختبارات يبتلع الطويلَ صامتاً بينما MySQL يردّ 1406 في وجه المستخدم —
    # فالعيبُ يمرّ أخضرَ هنا ويقع هناك. نُشغّل مدقّقَ الحقل نفسِه فيُردّ 400
    # برسالةٍ عربيّةٍ بدل خمسمئةٍ صامتة.
    from django.core.exceptions import ValidationError as DjangoValidationError

    for name, value in updates.items():
        field = PlatformEmployee._meta.get_field(name)
        try:
            field.clean(value, None)
        except DjangoValidationError as exc:
            raise PlatformOpsError(
                "invalid_profile_field",
                f"قيمةٌ غير صالحة للحقل «{field.verbose_name}»: " + "، ".join(exc.messages),
            ) from exc

    with transaction.atomic():
        locked = PlatformEmployee.objects.select_for_update().get(pk=getattr(employee, "pk", employee))
        before = {name: getattr(locked, name) for name in updates}
        for name, value in updates.items():
            setattr(locked, name, value)
        locked.save(update_fields=[*updates, "updated_at"])

        log_platform_activity(
            employee=locked,
            action=PlatformActivityLog.Action.OTHER,
            description="ضبطُ بطاقة الموظّف الشخصيّة",
            entity_type="employee_profile_card",
            entity_id=locked.pk,
            details={
                "operation": "set_employee_profile_card",
                "actor_user_id": getattr(actor, "pk", None),
                "before": before,
                "after": updates,
            },
        )
    return locked


def list_assignment_candidates(*, tenant) -> list[dict]:
    """موظفو المنصة النشطون مع حِملهم الحالي وأثر إسناد هذه الشركة عليهم — لشاشة الإسناد.

    عددُ الاستعلامات ثابتٌ (موظفون، ارتباطاتهم، وحدات حِمل شركاتهم) مهما كثر الطرفان.
    """
    tenant_obj = tenant if isinstance(tenant, Tenant) else Tenant.objects.get(pk=tenant)
    employees = list(
        PlatformEmployee.objects.filter(status=PlatformEmployee.Status.ACTIVE).select_related("user")
    )
    engagement_rows = list(
        Engagement.objects.filter(
            employee_id__in=[employee.pk for employee in employees],
            status=Engagement.Status.ACTIVE,
        ).values_list("employee_id", "tenant_id")
    )
    load_units = _tenant_load_units_map({tenant_id for _, tenant_id in engagement_rows} | {tenant_obj.pk})
    tenant_load = load_units[tenant_obj.pk]

    tenants_by_employee: dict[int, list[int]] = {}
    for employee_id, tenant_id in engagement_rows:
        tenants_by_employee.setdefault(employee_id, []).append(tenant_id)

    candidates = []
    for employee in employees:
        served_tenant_ids = tenants_by_employee.get(employee.pk, [])
        load = sum(
            load_units.get(tenant_id, DEFAULT_CAPACITY_LOAD_UNITS) for tenant_id in served_tenant_ids
        )
        capacity_target = employee.capacity_target or Decimal("0.00")
        projected_load = load + tenant_load
        candidates.append({
            "employee": employee,
            "load": load,
            "capacity_target": capacity_target,
            "remaining": Decimal(capacity_target) - Decimal(load),
            "active_engagements_count": len(served_tenant_ids),
            "projected_load_if_assigned": projected_load,
            "would_exceed_capacity": _would_exceed_capacity(capacity_target, projected_load),
        })
    return candidates


def get_customer_acquisition(tenant) -> CustomerAcquisition | None:
    tenant_id = getattr(tenant, "pk", tenant)
    return CustomerAcquisition.objects.select_related("acquired_by__user").filter(tenant_id=tenant_id).first()


@transaction.atomic
def set_customer_acquisition(
    *,
    tenant,
    acquired_by,
    acquired_at=None,
    note: str = "",
    actor=None,
    correlation_id: str = "",
) -> CustomerAcquisition:
    """يسجّل أو يعدّل من جلب الشركة كزبون — صفٌّ واحدٌ لكل شركة، مستقلٌّ عن من يخدمها الآن."""
    tenant_obj = Tenant.objects.select_for_update().get(pk=getattr(tenant, "pk", tenant))
    emp_pk = getattr(acquired_by, "pk", acquired_by)
    employee = PlatformEmployee.objects.filter(pk=emp_pk).first()
    if employee is None:
        raise AcquisitionError("employee_not_found", "موظف العمليات غير موجود.")

    acquired_at = acquired_at or timezone.localdate()
    note = str(note or "")[:500]
    existing = CustomerAcquisition.objects.filter(tenant_id=tenant_obj.pk).first()
    if existing is None:
        try:
            with transaction.atomic():
                record = CustomerAcquisition.objects.create(
                    tenant=tenant_obj,
                    acquired_by=employee,
                    acquired_at=acquired_at,
                    note=note,
                    created_by=actor if getattr(actor, "pk", None) else None,
                )
        except IntegrityError:
            raise AcquisitionConflict("acquisition_conflict", "يوجد سجلّ اكتساب لهذه الشركة بالفعل؛ أعد التحميل.")
        change_kind = "created"
    else:
        record = CustomerAcquisition.objects.select_for_update().get(pk=existing.pk)
        record.acquired_by = employee
        record.acquired_at = acquired_at
        record.note = note
        record.save(update_fields=["acquired_by", "acquired_at", "note", "updated_at"])
        change_kind = "updated"

    _log_operation_event(
        tenant_obj,
        domain=PlatformOperationEvent.Domain.ACQUISITION,
        action=PlatformOperationEvent.Action.ACQUISITION_SET,
        subject_id=record.pk,
        actor=actor,
        correlation_id=correlation_id,
        details={"acquired_by": employee.pk, "acquired_at": acquired_at.isoformat(), "change": change_kind},
    )
    return record


# ==============================================================================
# التذكرة 210-C: كتالوج وحدات الخدمة، ربط المستندات، ودفتر الاستخدام
# ==============================================================================


class ServiceUnitCatalogError(PlatformOpsError):
    """خطأ في كتالوج وحدات الخدمة."""


class ServiceUnitCatalogConflict(ServiceUnitCatalogError):
    def __init__(self, code: str, detail: str, status_code: int = 409):
        super().__init__(code, detail, status_code=status_code)


class WorkOrderDocumentLinkError(WorkOrderError):
    """خطأ في ربط مستند بأمر عمل."""


class UsageLedgerError(PlatformOpsError):
    """خطأ في توليد أو عكس حدث استخدام دفتر الوحدات."""


def _catalog_event_details(catalog: ServiceUnitCatalog) -> dict:
    return {
        "status": catalog.status,
        "effective_from": catalog.effective_from.isoformat() if catalog.effective_from else None,
        "entries": [
            {
                "document_type": row["document_type"],
                "base_units": str(row["base_units"]),
                "per_line_weight": str(row["per_line_weight"]),
                "complexity_low_add": str(row["complexity_low_add"]),
                "complexity_medium_add": str(row["complexity_medium_add"]),
                "complexity_high_add": str(row["complexity_high_add"]),
            }
            for row in catalog.entries.values(
                "document_type", "base_units", "per_line_weight",
                "complexity_low_add", "complexity_medium_add", "complexity_high_add",
            ).order_by("document_type")
        ],
    }


def _log_catalog_event(catalog, *, action, actor=None, correlation_id="", details=None):
    """حدثُ تدقيقٍ للكتالوج داخل معاملة الكتابة نفسها — لا مسار تعديل أو حذف له."""
    return ServiceUnitCatalogEvent.objects.create(
        catalog=catalog,
        action=action,
        actor=actor if getattr(actor, "pk", None) else None,
        correlation_id=str(correlation_id or "")[:64],
        details=details or {},
    )


def get_active_service_unit_catalog(at=None) -> ServiceUnitCatalog | None:
    """نسخةُ الكتالوج الساريةُ الآن — عبر `effective_state` لا `status` وحده."""
    moment = at or timezone.now()
    for candidate in ServiceUnitCatalog.objects.filter(status=ServiceUnitCatalog.Status.ACTIVE).order_by("-version"):
        if candidate.effective_state(moment) == "current":
            return candidate
    return None


def _require_active_service_unit_catalog() -> ServiceUnitCatalog:
    """**لا تُفعَّل خطةٌ بلا كتالوج وحداتٍ صالح** (القصة ١٨).

    البوّابةُ هنا لا عند الاعتماد: كتالوجٌ غائبٌ يُكتشَف لحظةَ اعتماد أوّل مُسلَّم
    يعني أنّ الخدمةَ فُعِّلت وأُسند موظّفٌ وأُنجز عملٌ كامل ثم تبيّن أنّ احتسابَه
    غيرُ معرَّف — وهو عينُ ما تمنعه القصة. فيُرفض التفعيل نفسُه.
    """
    catalog = get_active_service_unit_catalog()
    if catalog is None:
        raise SubscriptionManagementError(
            "service_unit_catalog_required",
            "انشر كتالوج وحدات خدمةٍ ساريًا قبل تفعيل الخدمة؛ لا يبدأ احتسابٌ غيرُ محدَّد.",
        )
    return catalog


def _observe_document_line_count(*, tenant_id: int, document_type: str, document_id: int) -> int | None:
    """يرصد عددَ بنود المستند من مصدره الرسميّ، ويتحقّق أنّه يخصّ الشركة نفسَها.

    يعيد `None` حين يكون النوعُ غيرَ قابلٍ للرصد من هنا — أي أنّ app صاحبَ المستند
    خارجَ القائمة البيضاء لحارس العزل (`accounting` و`logistics` و`import_file`)؛
    فالعددُ يبقى تصريحاً موسوماً `declared` بدل أن نمدّ يدَنا إلى جداول غيرنا أو
    نلتفّ على الحارس بـ`apps.get_model`. وما دام `sales` في القائمة، فلا عذرَ
    لتصديق رقمٍ مكتوبٍ عن فاتورةِ بيعٍ نستطيع عدَّها.

    ويرفع خطأً إن كان المستندُ غيرَ موجودٍ أو لشركةٍ أخرى: لا FK هنا فلا نزاهةَ
    مرجعيّةً تحرسه، ورقمُ مستندٍ من شركةٍ أخرى يُفوتِر هذه الشركةَ بعمل تلك.
    """
    if document_type != ServiceDocumentType.SALES_INVOICE:
        return None
    from sales.models import SalesInvoice

    invoice = SalesInvoice.objects.filter(pk=document_id).only("id", "tenant_id").first()
    if invoice is None:
        raise WorkOrderDocumentLinkError("document_not_found", "المستند غير موجود.")
    if invoice.tenant_id != tenant_id:
        raise WorkOrderDocumentLinkError(
            "document_tenant_mismatch", "المستند يخصّ شركةً أخرى؛ لا يُربط بأمر عملِ هذه الشركة.",
        )
    return invoice.lines.count()


def _ledger_chargeable_total(subscription: ServiceSubscription, *, exclude_event_id: int | None = None) -> Decimal:
    """صافي وحدات الدفتر المحتسَبة على العميل **لدورة الاشتراك الجارية** (استخدامٌ ناقص عكس).

    **الحصرُ بالدورة ليس تفصيلاً:** `consumed_quota` يُصفَّر كلَّ دورةٍ عند التدوير
    (`bill_subscription_for_period`)، فمجموعٌ لكلّ الزمن يجعل الكسورَ تتراكم عبر
    الدورات فتُبتلع أحداثٌ جديدة — مجموعٌ تاريخيٌّ 10.50 وحدثٌ بنصف وحدة يُنتج
    `تقريب(11.00) − تقريب(10.50) = 0` فلا يستهلك الحدثُ شيئاً أبداً. والحصرُ نفسُه
    يمنع أن يخصم عكسُ حدثٍ من دورةٍ **فُوترت سلفاً** من عدّاد الدورة الجارية
    (§٢٧٠: لا إعادة حسابٍ رجعيّة) — حدثُ العكس يحمل دورةَ أصله لا الدورةَ الجارية.
    """
    qs = ServiceUsageEvent.objects.filter(
        subscription_id=subscription.pk,
        chargeable_to_customer=True,
        period_start=subscription.period_start,
        period_end=subscription.period_end,
    )
    if exclude_event_id is not None:
        qs = qs.exclude(pk=exclude_event_id)
    total = Decimal("0.00")
    for row in qs.values("event_type").annotate(units_sum=Sum("units")):
        total += signed_usage_units(row["event_type"], row["units_sum"])
    return total


@transaction.atomic
def create_service_unit_catalog_draft(*, actor=None, correlation_id: str = "", cloned_from=None) -> ServiceUnitCatalog:
    """ينشئ نسخة مسودة جديدة من كتالوج وحدات الخدمة — بلا بنود بعد.

    لا `select_for_update` لحساب رقم النسخة، كنمط `create_subscription_policy_draft`:
    قفلُ مدى فارغ على MySQL يأخذ gap lock فتتشابك معاملتان تُدرجان معاً. القيدُ
    الفريد على `version` هو الحارس.
    """
    last_version = ServiceUnitCatalog.objects.aggregate(Max("version"))["version__max"] or 0
    try:
        with transaction.atomic():
            catalog = ServiceUnitCatalog.objects.create(
                version=last_version + 1,
                status=ServiceUnitCatalog.Status.DRAFT,
                created_by=actor if getattr(actor, "pk", None) else None,
            )
    except IntegrityError:
        raise ServiceUnitCatalogConflict("catalog_version_conflict", "تعذر إنشاء نسخة كتالوج جديدة؛ أعد المحاولة.")
    details = {"after": _catalog_event_details(catalog)}
    if cloned_from is not None:
        details["source_catalog_id"] = cloned_from.pk
    _log_catalog_event(
        catalog,
        action=(
            ServiceUnitCatalogEvent.Action.CLONED if cloned_from is not None
            else ServiceUnitCatalogEvent.Action.CREATED
        ),
        actor=actor,
        correlation_id=correlation_id,
        details=details,
    )
    return catalog


def clone_service_unit_catalog_to_draft(*, catalog, actor=None, correlation_id: str = "") -> ServiceUnitCatalog:
    """ينسخ نسخة نشطة أو منتهية (وبنودها) إلى مسودة جديدة قابلة للتعديل."""
    source = ServiceUnitCatalog.objects.prefetch_related("entries").get(pk=getattr(catalog, "pk", catalog))
    draft = create_service_unit_catalog_draft(actor=actor, correlation_id=correlation_id, cloned_from=source)
    for entry in source.entries.all():
        ServiceUnitCatalogEntry.objects.create(
            catalog=draft,
            document_type=entry.document_type,
            base_units=entry.base_units,
            per_line_weight=entry.per_line_weight,
            complexity_low_add=entry.complexity_low_add,
            complexity_medium_add=entry.complexity_medium_add,
            complexity_high_add=entry.complexity_high_add,
        )
    return draft


def _validate_catalog_entry_decimal(value, field_name: str) -> Decimal:
    try:
        result = Decimal(str(value if value is not None else "0"))
    except (InvalidOperation, TypeError, ValueError):
        raise ServiceUnitCatalogError(field_name, f"قيمة {field_name} غير صالحة.")
    if not result.is_finite() or result < Decimal("0.00"):
        raise ServiceUnitCatalogError(field_name, f"قيمة {field_name} يجب أن تكون صفراً أو أكبر.")
    return result


@transaction.atomic
def update_service_unit_catalog_entries(
    *, catalog, entries: list[dict], actor=None, correlation_id: str = "",
) -> ServiceUnitCatalog:
    """يستبدل بنود مسودة الكتالوج دفعة واحدة — النسخة النشطة أو المنتهية غير قابلة للتعديل.

    `entries`: قائمة قواميس {document_type, base_units, per_line_weight,
    complexity_low_add, complexity_medium_add, complexity_high_add}. أساسُ الوحدة
    ووزنُ السطر وإضافات التعقيد من هذه الواجهة المخصّصة لا مدفونةً في الكود (القصة ١٧).
    """
    locked = ServiceUnitCatalog.objects.select_for_update().get(pk=getattr(catalog, "pk", catalog))
    if locked.status != ServiceUnitCatalog.Status.DRAFT:
        raise ServiceUnitCatalogConflict("catalog_immutable", "لا يمكن تعديل كتالوج مفعّل أو منتهٍ.")

    before = _catalog_event_details(locked)
    seen_types = set()
    validated = []
    for row in entries or []:
        doc_type = row.get("document_type")
        if doc_type not in ServiceDocumentType.values:
            raise ServiceUnitCatalogError("invalid_document_type", f"نوع مستند غير صالح: {doc_type}")
        if doc_type in seen_types:
            raise ServiceUnitCatalogError("duplicate_document_type", f"نوع المستند مكرر في الكتالوج: {doc_type}")
        seen_types.add(doc_type)
        validated.append({
            "document_type": doc_type,
            "base_units": _validate_catalog_entry_decimal(row.get("base_units"), "base_units").quantize(Decimal("0.01")),
            "per_line_weight": _validate_catalog_entry_decimal(
                row.get("per_line_weight"), "per_line_weight"
            ).quantize(Decimal("0.0001")),
            "complexity_low_add": _validate_catalog_entry_decimal(
                row.get("complexity_low_add"), "complexity_low_add"
            ).quantize(Decimal("0.01")),
            "complexity_medium_add": _validate_catalog_entry_decimal(
                row.get("complexity_medium_add"), "complexity_medium_add"
            ).quantize(Decimal("0.01")),
            "complexity_high_add": _validate_catalog_entry_decimal(
                row.get("complexity_high_add"), "complexity_high_add"
            ).quantize(Decimal("0.01")),
        })

    locked.entries.all().delete()
    for row in validated:
        ServiceUnitCatalogEntry.objects.create(catalog=locked, **row)

    _log_catalog_event(
        locked, action=ServiceUnitCatalogEvent.Action.UPDATED, actor=actor, correlation_id=correlation_id,
        details={"before": before, "after": _catalog_event_details(locked)},
    )
    return locked


@transaction.atomic
def activate_service_unit_catalog(
    *, catalog, actor=None, activation_reason: str = "", correlation_id: str = "", effective_from=None,
) -> ServiceUnitCatalog:
    """يفعّل مسودة كتالوج بسبب إلزامي وبنودٍ غير فارغة (القصة ١٨).

    يمنع تفعيل كتالوج بلا بنود صراحةً — لا يبدأ احتساب غير محدد. على نمط
    `activate_subscription_policy`: منعُ التداخل تحت قفل صريح على كل الصفوف
    لا بقيد شرطي تتجاهله MySQL، وتغيير النسخة يسري على الفترات القادمة فقط.
    """
    activation_reason = str(activation_reason or "").strip()
    if not activation_reason:
        raise ServiceUnitCatalogError("activation_reason_required", "سبب التفعيل مطلوب.")

    locked_catalogs = list(ServiceUnitCatalog.objects.select_for_update().order_by("pk"))
    locked = next((row for row in locked_catalogs if row.pk == getattr(catalog, "pk", catalog)), None)
    if locked is None:
        raise ServiceUnitCatalogError("catalog_not_found", "كتالوج وحدات الخدمة غير موجود.")
    if locked.status != ServiceUnitCatalog.Status.DRAFT:
        raise ServiceUnitCatalogConflict("catalog_not_draft", "لا يمكن تفعيل هذا الكتالوج مرة أخرى.")
    if not locked.entries.exists():
        raise ServiceUnitCatalogError("catalog_empty", "لا يمكن تفعيل كتالوج بلا بنود.")

    now = timezone.now()
    starts_at = effective_from or now
    if timezone.is_naive(starts_at):
        starts_at = timezone.make_aware(starts_at)
    if starts_at < now - datetime.timedelta(minutes=1):
        raise ServiceUnitCatalogError("effective_from_in_past", "تاريخ السريان لا يكون في الماضي.")
    starts_at = max(starts_at, now)

    active_rows = [
        row for row in locked_catalogs
        if row.pk != locked.pk and row.status == ServiceUnitCatalog.Status.ACTIVE
    ]
    later = [row for row in active_rows if row.effective_from and row.effective_from >= starts_at]
    if later:
        raise ServiceUnitCatalogConflict(
            "catalog_overlap",
            f"النسخة v{later[0].version} تسري من تاريخ لاحق أو مساوٍ؛ اختر تاريخ سريان بعده.",
        )
    superseded = []
    for previous in active_rows:
        if previous.effective_to is None or previous.effective_to > starts_at:
            previous.effective_to = starts_at
            previous.save(update_fields=["effective_to", "updated_at"])
            superseded.append(previous.pk)

    locked.status = ServiceUnitCatalog.Status.ACTIVE
    locked.effective_from = starts_at
    locked.effective_to = None
    locked.activated_at = now
    locked.activated_by = actor if getattr(actor, "pk", None) else None
    locked.activation_reason = activation_reason
    locked.save(update_fields=[
        "status", "effective_from", "effective_to", "activated_at", "activated_by", "activation_reason", "updated_at",
    ])
    _log_catalog_event(
        locked, action=ServiceUnitCatalogEvent.Action.ACTIVATED, actor=actor, correlation_id=correlation_id,
        details={
            "reason": activation_reason,
            "effective_from": starts_at.isoformat(),
            "superseded_catalog_ids": superseded,
        },
    )
    for row in locked_catalogs:
        if (
            row.pk != locked.pk
            and row.status == ServiceUnitCatalog.Status.ACTIVE
            and row.effective_to is not None
            and row.effective_to <= now
        ):
            row.status = ServiceUnitCatalog.Status.RETIRED
            row.save(update_fields=["status", "updated_at"])
            _log_catalog_event(
                row, action=ServiceUnitCatalogEvent.Action.RETIRED, actor=actor, correlation_id=correlation_id,
                details={"reason": activation_reason, "effective_to": row.effective_to.isoformat()},
            )
    return locked


@transaction.atomic
def link_work_order_document(
    *,
    work_order: WorkOrder,
    document_type: str,
    document_id,
    line_count: int = 1,
    complexity: str = "",
    linked_by=None,
    recount_reason: str = "",
) -> WorkOrderDocumentLink:
    """ربطُ مستندٍ مُدخَل بأمر عمل تمهيداً لتسليمه (القصة ٣٦).

    **لا يغيّر قواعد المستند نفسه ولا يلتفّ على مساره المحاسبي أو المخزوني
    الرسمي** — مرجعٌ للاحتساب فقط، بلا FK لتنوّع نماذج المستندات الممكنة.
    """
    if document_type not in ServiceDocumentType.values:
        raise WorkOrderDocumentLinkError("invalid_document_type", f"نوع مستند غير صالح: {document_type}")
    try:
        doc_id = int(document_id)
    except (TypeError, ValueError):
        raise WorkOrderDocumentLinkError("invalid_document_id", "معرّف المستند غير صالح.")
    if doc_id <= 0:
        raise WorkOrderDocumentLinkError("invalid_document_id", "معرّف المستند غير صالح.")
    try:
        count = int(line_count)
    except (TypeError, ValueError):
        raise WorkOrderDocumentLinkError("invalid_line_count", "عدد البنود غير صالح.")
    if count <= 0:
        raise WorkOrderDocumentLinkError("invalid_line_count", "عدد البنود يجب أن يكون أكبر من صفر.")
    if complexity and complexity not in ServiceUnitCatalogEntry.Complexity.values:
        raise WorkOrderDocumentLinkError("invalid_complexity", f"قيمة تعقيد غير صالحة: {complexity}")

    wo = WorkOrder.objects.select_related("tenant").get(pk=getattr(work_order, "pk", work_order))

    # **لقطةٌ تُرصد لا تُصدَّق**: العددُ المُصرَّح به يحدّد إنجازَ الموظّف نفسِه وفاتورةَ
    # العميل معاً، فما أمكن رصدُه من المستند يغلب ما كُتب في الطلب.
    observed = _observe_document_line_count(
        tenant_id=wo.tenant_id, document_type=document_type, document_id=doc_id,
    )
    if observed is None:
        line_count_source = LineCountSource.DECLARED
    else:
        line_count_source = LineCountSource.OBSERVED
        count = observed

    # **إعادةُ الاحتساب طلبٌ جديدٌ يعتمده المدير** (المواصفة §٤): منعُ الاحتساب
    # المضاعف كان يقوم على اصطلاحِ «أعِد استخدام الرابط» وحدَه، فرابطٌ ثانٍ على
    # المستند نفسِه يُفوتِره مرّةً أخرى ويمنح الموظّفَ إنجازاً ثانياً بلا أيّ حارس.
    recount_reason = str(recount_reason or "").strip()
    # **المصدرُ لا الطلب**: §١٦٧ تقول «المصدر الواحد لا يُحتسب مرتين حتى مع إعادة
    # الطلب» — فالحصرُ بأمر العمل كان يترك البابَ مفتوحاً على مصراعيه: نفسُ الفاتورة
    # تُربط بأمر عملٍ **ثانٍ** فتُفوتَر مرّةً أخرى ويُمنح الموظّفُ إنجازاً ثانياً بلا
    # سببٍ ولا اعتمادِ مدير. والعزلُ بالشركة لا بالمنصّة: فاتورةُ شركةٍ لا تُقاس بأرقام غيرها.
    # وحدثٌ **عُكس** لم يبقَ محتسَباً، فالمستندُ يُربط من جديدٍ بلا سببٍ مكتوب.
    already_charged = ServiceUsageEvent.objects.filter(
        tenant_id=wo.tenant_id,
        source_type=document_type,
        source_id=doc_id,
        event_type=ServiceUsageEvent.EventType.USAGE,
        reversals__isnull=True,
    ).exists()
    if already_charged and not recount_reason:
        raise WorkOrderDocumentLinkError(
            "document_already_charged",
            "هذا المستند احتُسب سلفاً لأمر العمل؛ إعادةُ احتسابه طلبٌ جديدٌ يعتمده مديرُ العمليات بسببٍ مكتوب.",
            status_code=409,
        )

    link = WorkOrderDocumentLink.objects.create(
        tenant=wo.tenant,
        work_order=wo,
        document_type=document_type,
        document_id=doc_id,
        line_count=count,
        line_count_source=line_count_source,
        recount_reason=recount_reason[:500],
        complexity=complexity,
        linked_by=linked_by if getattr(linked_by, "pk", None) else None,
    )

    if linked_by:
        emp = getattr(linked_by, "platform_employee", None)
        if not emp:
            emp = PlatformEmployee.objects.filter(user=linked_by).first()
        if emp:
            log_platform_activity(
                employee=emp,
                tenant=wo.tenant,
                action=PlatformActivityLog.Action.DOCUMENT_LINKED,
                entity_type="work_order_document_link",
                entity_id=link.pk,
                description=f"ربط مستند ({link.get_document_type_display()} #{doc_id}) بأمر العمل '{wo.title}'",
                details={"work_order_id": wo.pk, "document_type": document_type, "document_id": doc_id},
            )

    return link


def _classify_usage_flags(work_order: WorkOrder) -> tuple[bool, bool]:
    """علما الاحتساب (القصة ١٦): هل يستهلك حصة العميل؟ هل يمنح إنجاز الموظف؟

    مستندٌ وصل عبر قناةٍ (source=channel، أي أنشأه العميل بنفسه) يستهلك حصةَ
    العميل دوماً — الاستهلاكُ عن معالجة عمله لا عن هويّة كاتبه — لكنه **لا يمنح
    الموظفَ إنجازاً** إلا إذا كان أمر العمل مراجعةً (kind=review) بوزنٍ مستقل.
    """
    customer_originated = work_order.source == WorkOrder.Source.CHANNEL
    chargeable_to_customer = True
    creditable_to_employee = (not customer_originated) or work_order.kind == WorkOrder.Kind.REVIEW
    return chargeable_to_customer, creditable_to_employee


def _apply_usage_event_to_quota(subscription: ServiceSubscription, *, event: ServiceUsageEvent):
    """يحدّث `consumed_quota` من **مجموع الدفتر** لا بتقريب كلّ حدثٍ على حدة.

    تقريبُ كلّ حدثٍ وحدَه إلى عددٍ صحيح كان يبتلع الكسورَ بلا أثر: كتالوجٌ وزنُه
    `0.05` للسطر على فاتورةِ ثلاثةِ بنودٍ يُنتج `0.15` وحدة ⇒ تُقرَّب إلى صفر،
    فيُنجَز العملُ ولا يُستهلَك شيءٌ من الحصّة مهما تكرّر. فيُحسب الفرقُ بين تقريب
    المجموع قبل الحدث وبعده: تتراكم الكسورُ وتظهر عند عبورها الوحدةَ الكاملة.

    والعكسُ يُطرح تلقائياً لأنّه حدثُ `reversal` داخل المجموع نفسِه — لا حسابَ
    منفصلاً له فلا يختلّ التماثل. والقفلُ محرَزٌ سلفاً في المعاملة نفسِها.
    """
    if not event.chargeable_to_customer:
        return
    locked_sub = ServiceSubscription.objects.select_for_update().get(pk=subscription.pk)
    before = _ledger_chargeable_total(locked_sub, exclude_event_id=event.pk)
    after = _ledger_chargeable_total(locked_sub)
    delta = int(after.to_integral_value(rounding=ROUND_HALF_UP)) - int(
        before.to_integral_value(rounding=ROUND_HALF_UP)
    )
    if delta == 0:
        return
    # `<=` لا `<`: لحظةَ العبور قد يكون المستهلَكُ **مساوياً** للحدّ قبل الزيادة
    # (٢ من ٢)، فشرطُ `<` يُفوّت العبورَ نفسَه فلا يُطلَق الإشعارُ أبداً.
    was_within_quota = (
        locked_sub.included_quota > 0
        and locked_sub.consumed_quota <= locked_sub.included_quota
    )
    locked_sub.consumed_quota = max(0, locked_sub.consumed_quota + delta)
    locked_sub.save(update_fields=["consumed_quota", "updated_at"])

    # **هنا يُولَد إشعارُ «تجاوزُ باقة»** — المُنتِجُ الوحيدُ له، وقد انتقل من
    # `receive_channel_work_order` حين صار الدفترُ وحدَه يستهلك (D-4). يُطلَق مرّةً
    # عند عبور الحدّ لا في كلّ اعتمادٍ بعده؛ والعكسُ (`delta` سالب) لا يعبر صعوداً.
    if was_within_quota and locked_sub.consumed_quota > locked_sub.included_quota:
        notify_quota_exceeded(subscription=locked_sub)


@transaction.atomic
def generate_usage_events_for_deliverable(
    *, deliverable: WorkOrderDeliverable, reviewed_by, correlation_id: str = "",
) -> list[ServiceUsageEvent]:
    """يولّد أحداث دفتر الاستخدام من روابط مستندات مُسلَّمٍ **مُعتمَد** (القصص ١٦-١٩، ٥٦، ٥٨).

    لا وحدات قبل اعتماد السوبر أدمن: هذه الدالّة تُستدعى فقط بعد اعتماد المُسلَّم
    (انظر `approve_work_order_deliverable_with_usage`). مفتاحُ idempotency مبنيٌّ
    على معرّف رابط المستند نفسِه لا على المُسلَّم أو الطلب: رابطٌ واحدٌ ينتج حدثاً
    واحداً مهما تكرّرت المراجعة أو انقطعت الشبكة — وهو ما يمنع الاحتساب المضاعف
    عند إعادة العمل بسبب خطأ الموظف (الرابطُ نفسُه يُعاد استخدامه لا يُعاد إنشاؤه).

    ترتيب القفل: ServiceSubscription — لا تُقفَل روابطُ المستندات ولا الكتالوج هنا.
    """
    wo = deliverable.work_order
    subscription = ServiceSubscription.objects.select_for_update().filter(tenant_id=wo.tenant_id).first()
    if subscription is None or not is_service_subscription_eligible(subscription):
        raise UsageLedgerError(
            "subscription_not_active", "خدمة المتابعة والإدخال غير نشطة لهذه الشركة.", status_code=403,
        )

    links = list(deliverable.document_links.all())
    if not links:
        return []

    catalog = get_active_service_unit_catalog()
    if catalog is None:
        raise UsageLedgerError(
            "service_unit_catalog_required",
            "لا يوجد كتالوج وحدات خدمة نشط؛ لا يبدأ احتساب الوحدات بلا كتالوج صالح.",
        )
    entries_by_type = {entry.document_type: entry for entry in catalog.entries.all()}

    chargeable_to_customer, creditable_to_employee = _classify_usage_flags(wo)
    now = timezone.now()
    created_events: list[ServiceUsageEvent] = []

    for link in links:
        entry = entries_by_type.get(link.document_type)
        if entry is None:
            raise UsageLedgerError(
                "catalog_entry_missing_for_document_type",
                f"لا بند في الكتالوج النشط لنوع المستند: {link.document_type}",
            )
        idempotency_key = f"platform_ops:usage:doclink:{link.pk}"
        existing = ServiceUsageEvent.objects.filter(idempotency_key=idempotency_key).first()
        if existing is not None:
            created_events.append(existing)
            continue

        units = entry.units_for(link.line_count, link.complexity)
        try:
            with transaction.atomic():
                event = ServiceUsageEvent.objects.create(
                    tenant=wo.tenant,
                    subscription=subscription,
                    work_order=wo,
                    deliverable=deliverable,
                    document_link=link,
                    event_type=ServiceUsageEvent.EventType.USAGE,
                    source_type=link.document_type,
                    source_id=link.document_id,
                    line_count_snapshot=link.line_count,
                    # مصدرُ العدد يُثبَّت على الحدث كما يُثبَّت العددُ نفسُه: مَن يراجع
                    # اعتراضاً على الوحدات لاحقاً يحتاج أن يعرف هل رُصد أم صُرِّح به.
                    line_count_source=link.line_count_source,
                    catalog_version=catalog.version,
                    units=units,
                    chargeable_to_customer=chargeable_to_customer,
                    creditable_to_employee=creditable_to_employee,
                    employee=wo.assignee,
                    approved_by=reviewed_by if getattr(reviewed_by, "pk", None) else None,
                    approved_at=now,
                    period_start=subscription.period_start,
                    period_end=subscription.period_end,
                    idempotency_key=idempotency_key,
                    correlation_id=str(correlation_id or "")[:64],
                )
        except IntegrityError:
            # تسابقٌ نادر على نفس مفتاح idempotency: الفائزُ الآخر أنشأ الصفّ، فنقرؤه بدل تكراره.
            created_events.append(ServiceUsageEvent.objects.get(idempotency_key=idempotency_key))
            continue

        _apply_usage_event_to_quota(subscription, event=event)
        created_events.append(event)

    return created_events


@transaction.atomic
def approve_work_order_deliverable_with_usage(
    *, deliverable: WorkOrderDeliverable, reviewed_by, correlation_id: str = "",
) -> tuple[WorkOrderDeliverable, list[ServiceUsageEvent]]:
    """يعتمد مُسلَّماً ويولّد أحداث دفتر استخدامه في معاملة ذرّية واحدة.

    ترتيب القفل: ServiceSubscription -> WorkOrderDeliverable. الاشتراكُ يُقفَل
    هنا **أولاً** كي لا يخالف تركيبُ `review_work_order_deliverable` (يقفل
    WorkOrderDeliverable وحده) مع `generate_usage_events_for_deliverable` (يقفل
    ServiceSubscription وحده) الترتيبَ المعلَن — كلُّ دالّةٍ على حدةٍ تقفل نموذجاً
    واحداً فسلامتُها الذاتيةُ لا تكفي عند التركيب.
    """
    deliv_pk = getattr(deliverable, "pk", deliverable)
    preliminary = WorkOrderDeliverable.objects.select_related("work_order").get(pk=deliv_pk)
    ServiceSubscription.objects.select_for_update().filter(tenant_id=preliminary.work_order.tenant_id).first()

    updated = review_work_order_deliverable(
        deliverable=preliminary,
        review_status=WorkOrderDeliverable.ReviewStatus.APPROVED,
        reviewed_by=reviewed_by,
    )
    events = generate_usage_events_for_deliverable(
        deliverable=updated, reviewed_by=reviewed_by, correlation_id=correlation_id,
    )
    return updated, events


@transaction.atomic
def reverse_usage_event(
    *, usage_event: ServiceUsageEvent, reason: str, actor=None, correlation_id: str = "",
) -> ServiceUsageEvent:
    """يعكس حدث استخدامٍ سابقاً — لا حذف ولا أرقام سالبة مجهولة (القصص ١٩، ٥٨).

    ترتيب القفل: ServiceSubscription -> ServiceUsageEvent.
    """
    reason = str(reason or "").strip()
    if not reason:
        raise UsageLedgerError("reversal_reason_required", "سبب العكس مطلوب.")

    ue_pk = getattr(usage_event, "pk", usage_event)
    preliminary = ServiceUsageEvent.objects.get(pk=ue_pk)
    subscription = ServiceSubscription.objects.select_for_update().get(pk=preliminary.subscription_id)
    locked = ServiceUsageEvent.objects.select_for_update().get(pk=ue_pk)

    if locked.event_type != ServiceUsageEvent.EventType.USAGE:
        raise UsageLedgerError("not_reversible", "لا يمكن عكس حدثٍ ليس من نوع استخدام.")
    if ServiceUsageEvent.objects.filter(reversed_event_id=locked.pk).exists():
        raise UsageLedgerError("already_reversed", "هذا الحدث معكوسٌ بالفعل.")

    idempotency_key = f"platform_ops:usage:reversal:{locked.pk}"
    reversal = ServiceUsageEvent.objects.create(
        tenant=locked.tenant,
        subscription=subscription,
        work_order_id=locked.work_order_id,
        deliverable_id=locked.deliverable_id,
        document_link_id=locked.document_link_id,
        event_type=ServiceUsageEvent.EventType.REVERSAL,
        source_type=locked.source_type,
        source_id=locked.source_id,
        line_count_snapshot=locked.line_count_snapshot,
        # مصدرُ العدد ينتقل مع العكس: دفترٌ يعكس حدثاً مرصوداً ويسجّله «مُصرَّحاً به»
        # يكذب على من يراجع اعتراضاً على الوحدات.
        line_count_source=locked.line_count_source,
        catalog_version=locked.catalog_version,
        units=locked.units,
        chargeable_to_customer=locked.chargeable_to_customer,
        creditable_to_employee=locked.creditable_to_employee,
        employee=locked.employee,
        approved_by=actor if getattr(actor, "pk", None) else None,
        approved_at=timezone.now(),
        period_start=locked.period_start,
        period_end=locked.period_end,
        idempotency_key=idempotency_key,
        reversed_event=locked,
        reason=reason[:500],
        correlation_id=str(correlation_id or "")[:64],
    )
    _apply_usage_event_to_quota(subscription, event=reversal)
    return reversal


@transaction.atomic
def change_work_order_priority(*, work_order: WorkOrder, priority: str, changed_by=None) -> WorkOrder:
    """تعديل أولوية أمر عمل — لترتيب طابور الموظف (القصة ٣٤)."""
    if priority not in WorkOrder.Priority.values:
        raise WorkOrderError("invalid_priority", f"أولوية أمر العمل غير صالحة: {priority}")
    locked = WorkOrder.objects.select_for_update().get(pk=getattr(work_order, "pk", work_order))
    previous_priority = locked.priority
    locked.priority = priority
    locked.save(update_fields=["priority", "updated_at"])

    if changed_by:
        emp = getattr(changed_by, "platform_employee", None)
        if not emp:
            emp = PlatformEmployee.objects.filter(user=changed_by).first()
        if emp:
            log_platform_activity(
                employee=emp,
                tenant=locked.tenant,
                action=PlatformActivityLog.Action.WORK_ORDER_PRIORITY_CHANGED,
                entity_type="work_order",
                entity_id=locked.pk,
                description=f"تغيير أولوية أمر العمل '{locked.title}' إلى {locked.get_priority_display()}",
                details={"from_priority": previous_priority, "to_priority": priority},
            )

    return locked


#: ترتيبُ الأولويّة للطابور الموحَّد — الأعلى قيمةً أولاً، ثم الأجل الأقرب.
WORK_ORDER_PRIORITY_RANK: dict[str, int] = {
    WorkOrder.Priority.URGENT: 3,
    WorkOrder.Priority.HIGH: 2,
    WorkOrder.Priority.NORMAL: 1,
    WorkOrder.Priority.LOW: 0,
}


# ==============================================================================
# ربحيّةُ العميل ومطابقةُ الخطة — Customer Profitability / Plan Fit (§٩)
# ==============================================================================

PROFITABILITY_PROFITABLE = "profitable"
PROFITABILITY_WATCH = "watch"
PROFITABILITY_REPRICE = "reprice_or_upgrade"
PROFITABILITY_LOSING = "losing"

PROFITABILITY_LABELS = {
    PROFITABILITY_PROFITABLE: "مربح",
    PROFITABILITY_WATCH: "يحتاج مراقبة",
    PROFITABILITY_REPRICE: "يحتاج إعادة تسعير أو ترقية",
    PROFITABILITY_LOSING: "خاسر",
}

#: عتباتُ الهامش كنسبةٍ من الإيراد — قواعدُ deterministic قابلةٌ للضبط كما تطلب §٩.
PROFITABILITY_MARGIN_HEALTHY = Decimal("0.35")
PROFITABILITY_MARGIN_WATCH = Decimal("0.15")

#: اقتراحاتُ مطابقة الخطة الخمسةُ بنصّ §٩ — رموزٌ ثابتةٌ تقرؤها الواجهة.
PLAN_FIT_UPGRADE = "upgrade_plan"
PLAN_FIT_EXTRA_UNITS = "buy_extra_units"
PLAN_FIT_ADJUST_SLA = "adjust_sla"
PLAN_FIT_REQUEST_DATA = "request_customer_data"
PLAN_FIT_HEALTH_PLAN = "health_remediation_plan"

PLAN_FIT_LABELS = {
    PLAN_FIT_UPGRADE: "ترقية الخطة",
    PLAN_FIT_EXTRA_UNITS: "شراء وحدات إضافية",
    PLAN_FIT_ADJUST_SLA: "تعديل الـSLA",
    PLAN_FIT_REQUEST_DATA: "طلب بيانات من العميل",
    PLAN_FIT_HEALTH_PLAN: "خطة علاج للصحة",
}

#: «استهلاكٌ مرتفعٌ **متكرّر**» (§٩) — شهرٌ واحدٌ حدثٌ، وشهران نمط.
PLAN_FIT_REPEAT_MONTHS = 2


def classify_profitability(*, revenue: Decimal, total_cost: Decimal) -> str:
    """تصنيفُ الربحيّة بقاعدةٍ واحدةٍ لا باجتهادٍ في كلّ موضع.

    الخسارةُ أوّلاً مهما كان الإيراد؛ ثمّ الهامشُ **نسبةً لا مبلغاً** — فشركةٌ تدفع
    ٣٠٠ وتكلّف ٢٥٠ ليست كأخرى تدفع ٣٠٠٠ وتكلّف ٢٩٥٠ وإن تساوى الفرقُ عددياً.
    وإيرادٌ صفريٌّ بتكلفةٍ موجبةٍ خاسرٌ لا «مراقب»: القسمةُ على صفرٍ لا تُموِّه حقيقة.
    """
    margin = revenue - total_cost
    if margin < 0:
        return PROFITABILITY_LOSING
    if revenue <= 0:
        return PROFITABILITY_PROFITABLE if total_cost <= 0 else PROFITABILITY_LOSING
    ratio = margin / revenue
    if ratio >= PROFITABILITY_MARGIN_HEALTHY:
        return PROFITABILITY_PROFITABLE
    if ratio >= PROFITABILITY_MARGIN_WATCH:
        return PROFITABILITY_WATCH
    return PROFITABILITY_REPRICE


def _monthly_base_salary_for(employee_id: int, at: datetime.datetime | None = None) -> Decimal:
    """الراتبُ الأساسيُّ الشهريُّ من سياسة التعويض السارية — الخاصّةُ بالموظّف أوّلاً.

    ولا قاعدةَ اختيارٍ ثانيةً هنا: `get_active_employee_compensation_policy` هي
    مَن يُرجّح الخاصّةَ على العامّة ويحترم نافذةَ السريان، و`get_default_...` هي
    مَن يقرأ الافتراضيّاتِ من تعريف الحقول. كلاهما من 210-D، ونسخُ منطقِهما هنا
    كان سيُنشئ مصدرَ حقيقةٍ ثالثاً للراتب.
    """
    policy = get_active_employee_compensation_policy(employee_id, at=at)
    if policy is not None:
        return Decimal(str(policy.base_salary))
    return Decimal(str(get_default_compensation_policy_dict()["base_salary"]))


def _chargeable_units_in_month(tenant_ids, year: int, month: int) -> dict:
    """وحداتُ العميل المحسوبةُ عليه في شهرٍ محلّيّ — بلا `__year`/`__month`.

    `approved_at` عمودُ وقتٍ لا تاريخ، ومقارنتُه بسنةٍ أو شهرٍ تمرّ في MySQL عبر
    `CONVERT_TZ`، وجداولُ المناطق الزمنيّة فارغةٌ هنا فتعود **صفرَ صفوف** بصمت.
    فالمدى المحلّيُّ الصريح عبر `core.date_ranges` هو الطريقُ الوحيد.
    """
    _, last_day = calendar.monthrange(year, month)
    qs = ServiceUsageEvent.objects.filter(tenant_id__in=tenant_ids, chargeable_to_customer=True)
    qs = filter_local_date_range(
        qs, "approved_at",
        date_from=datetime.date(year, month, 1),
        date_to=datetime.date(year, month, last_day),
    )
    totals: dict = {}
    for tenant_id, event_type, units in qs.values_list("tenant_id", "event_type", "units"):
        totals[tenant_id] = totals.get(tenant_id, Decimal("0")) + signed_usage_units(event_type, units)
    return totals


def build_plan_fit_suggestions(*, subscription, consumed_units, previous_consumed_units, health) -> list[dict]:
    """اقتراحاتُ مطابقة الخطة — قواعدُ deterministic لا تنفّذ نفسَها (§٩).

    خمسُ قواعدَ بنصّ المواصفة، ولكلٍّ دليلُها في الصفّ نفسِه: «كل رقم قابل للفتح
    إلى مصادره». والترقيةُ تنفصل عن شراء الوحدات بالتكرار لا بالمقدار — تجاوزٌ
    في شهرٍ يُشترى، وتجاوزٌ في شهرين يُرقّى.

    **ولا فعلَ هنا ولا سعرَ يتغيّر**: «الاقتراح لا ينفذ نفسه ولا يغير سعراً أو
    اشتراكاً دون تأكيد السوبر أدمن» — فهذه الدالّةُ قراءةٌ محضة، ونقطةُ الـAPI
    التي تحملها `GET` وحدَها.
    """
    suggestions: list[dict] = []
    included = Decimal(str(subscription.included_quota or 0))

    if included > 0 and consumed_units >= included and previous_consumed_units >= included:
        suggestions.append({
            "code": PLAN_FIT_UPGRADE,
            "label": PLAN_FIT_LABELS[PLAN_FIT_UPGRADE],
            "reason": f"استهلاكٌ بلغ الحصّة في {PLAN_FIT_REPEAT_MONTHS} شهرين متتاليين.",
            "evidence": {
                "included_quota": float(included),
                "consumed_units": float(consumed_units),
                "previous_consumed_units": float(previous_consumed_units),
            },
        })
    elif included > 0 and consumed_units > included:
        suggestions.append({
            "code": PLAN_FIT_EXTRA_UNITS,
            "label": PLAN_FIT_LABELS[PLAN_FIT_EXTRA_UNITS],
            "reason": "تجاوزٌ في هذا الشهر وحدَه — وحداتٌ إضافيّةٌ أرخصُ من ترقيةٍ مبكّرة.",
            "evidence": {
                "included_quota": float(included),
                "consumed_units": float(consumed_units),
                "overage_units": float(consumed_units - included),
            },
        })

    service_rows = {row["reason_key"]: row for row in (health or {}).get("service_health", {}).get("breakdown", [])}
    customer_rows = {row["reason_key"]: row for row in (health or {}).get("customer_cooperation", {}).get("breakdown", [])}

    sla_row = service_rows.get("sla_breaches")
    if sla_row and sla_row.get("count"):
        suggestions.append({
            "code": PLAN_FIT_ADJUST_SLA,
            "label": PLAN_FIT_LABELS[PLAN_FIT_ADJUST_SLA],
            "reason": "أعمالٌ تجاوزت الأجل المتّفَق عليه — الأجلُ نفسُه قد يكون غيرَ واقعيّ.",
            "evidence": {"sla_breaches": sla_row.get("count")},
        })

    waiting = sum(int(customer_rows.get(key, {}).get("count") or 0) for key in ("waiting_customer", "long_waiting", "pending_comments"))
    if waiting:
        suggestions.append({
            "code": PLAN_FIT_REQUEST_DATA,
            "label": PLAN_FIT_LABELS[PLAN_FIT_REQUEST_DATA],
            "reason": "أعمالٌ متوقّفةٌ بانتظار العميل — البياناتُ الناقصةُ هي العُنق.",
            "evidence": {key: int(customer_rows.get(key, {}).get("count") or 0) for key in ("waiting_customer", "long_waiting", "pending_comments")},
        })

    service_score = (health or {}).get("service_health", {}).get("score")
    if service_score is not None and service_score < 70:
        suggestions.append({
            "code": PLAN_FIT_HEALTH_PLAN,
            "label": PLAN_FIT_LABELS[PLAN_FIT_HEALTH_PLAN],
            "reason": "صحّةُ الخدمة دون الحدّ المقبول — خطّةُ علاجٍ قبل أيّ قرارِ تسعير.",
            "evidence": {"service_health_score": service_score},
        })
    return suggestions


def compute_customer_profitability(
    *, period_year: int, period_month: int, allocated_expenses_per_tenant=None, with_suggestions: bool = True,
) -> list[dict]:
    """ربحيّةُ كلّ شركةِ خدمةٍ لشهرٍ واحد (§٩) — مؤشّرٌ تشغيليٌّ **منفصلٌ** عن صحّة
    الشركة وعن تقييم الموظّف.

    **الإيراد**: رسمُ الاشتراك الشهريُّ زائدَ الوحداتِ فوق الحصّة بسعر التجاوز،
    مقروءاً من `ServiceSubscription` نفسِه لا من تقدير.

    **التكلفةُ البشريّة**: «تقديريّةٌ مبنيّةٌ على الوحدات المعتمدة وتكلفة الوحدة/الوقت»
    بنصّ §٩، ومصدرُها `EmployeeCompensationPolicy` الذي أنشأته 210-D: راتبُ الموظّف
    الشهريُّ مقسوماً على **كلّ** ما أنتجه من وحداتٍ ذلك الشهر يعطي تكلفةَ الوحدة،
    ثمّ تُضرب في وحدات هذه الشركة منه. موظّفٌ أنتج مئةَ وحدةٍ براتب ٥٠٠ تكلفةُ
    وحدته ٥، وشركةٌ استهلكت عشرين منه تكلّف ١٠٠.

    **وموظّفٌ بصفر وحداتٍ لا يُوزَّع راتبُه على أحد**: لا قسمةَ على صفر، ولا تكلفةَ
    تُلصَق بشركةٍ لم تستهلك منه شيئاً.

    **والنفقاتُ المخصَّصة مُدخَلٌ لا مُشتَقّ**: لا مصدرَ لها في المستودع، فتُمرَّر
    صراحةً وتكون صفراً حين لا تُمرَّر — رقمٌ مُختلَقٌ هنا كان سيُنتج تصنيفاً يبدو
    دقيقاً وهو تخمين.

    **وسياسةُ الراتب تُقرأ بلحظةٍ داخل الشهر المحسوب** لا بلحظة العرض: حسابُ آذار
    بعد ترقيةِ راتبٍ في نيسان يجب أن يبقى كما كان، وإلا تغيّر تاريخٌ مُغلَق.
    """
    extra = Decimal(str(allocated_expenses_per_tenant or "0"))
    eligible = list(eligible_service_tenant_ids())
    if not eligible:
        return []

    subs = {
        sub.tenant_id: sub
        for sub in ServiceSubscription.objects.filter(tenant_id__in=eligible).select_related("tenant")
    }
    if not subs:
        return []

    _, last_day = calendar.monthrange(period_year, period_month)
    start_date = datetime.date(period_year, period_month, 1)
    end_date = datetime.date(period_year, period_month, last_day)
    _, period_end_moment = day_bounds(start_date, end_date)
    period_moment = period_end_moment - datetime.timedelta(seconds=1)

    # وحداتُ الشهر المعتمدة، مفصولةً: ما يستهلك حصّةَ العميل (للإيراد) وما يدخل
    # إنجازَ الموظّف (للتكلفة) — عَلَمان مستقلّان في `ServiceUsageEvent` عمداً.
    events = filter_local_date_range(
        ServiceUsageEvent.objects.filter(tenant_id__in=eligible),
        "approved_at", date_from=start_date, date_to=end_date,
    ).values_list(
        "tenant_id", "employee_id", "units", "chargeable_to_customer", "creditable_to_employee", "event_type",
    )

    chargeable_units: dict = {}
    employee_total_units: dict = {}
    tenant_employee_units: dict = {}
    for tenant_id, employee_id, units, chargeable, creditable, event_type in events:
        # **العكسُ يطرح لا يضيف**: `REVERSAL` يخزّن وحداتِه موجبةً كالأصل تماماً،
        # فجمعُها بلا إشارةٍ كان يُظهر شركةً عُكست وحداتُها وقد استهلكت ضِعفَها،
        # ويشحن عليها تجاوزاً لم يقع. والقاعدةُ في `signed_usage_units` وحدَها.
        amount = signed_usage_units(event_type, units)
        if chargeable:
            chargeable_units[tenant_id] = chargeable_units.get(tenant_id, Decimal("0")) + amount
        if creditable and employee_id:
            employee_total_units[employee_id] = employee_total_units.get(employee_id, Decimal("0")) + amount
            key = (tenant_id, employee_id)
            tenant_employee_units[key] = tenant_employee_units.get(key, Decimal("0")) + amount

    salaries = {
        employee_id: _monthly_base_salary_for(employee_id, at=period_moment)
        for employee_id in employee_total_units
    }

    previous_units: dict = {}
    if with_suggestions:
        prev_year, prev_month = (period_year - 1, 12) if period_month == 1 else (period_year, period_month - 1)
        previous_units = _chargeable_units_in_month(list(subs), prev_year, prev_month)

    rows = []
    for tenant_id, sub in subs.items():
        included = Decimal(str(sub.included_quota or 0))
        consumed = chargeable_units.get(tenant_id, Decimal("0"))
        overage_units = max(consumed - included, Decimal("0"))
        revenue = Decimal(str(sub.monthly_fee or 0)) + overage_units * Decimal(str(sub.overage_unit_price or 0))

        human_cost = Decimal("0.00")
        contributors = []
        for (row_tenant, employee_id), units in tenant_employee_units.items():
            if row_tenant != tenant_id:
                continue
            produced = employee_total_units.get(employee_id, Decimal("0"))
            if produced <= 0:
                continue
            unit_cost = salaries.get(employee_id, Decimal("0")) / produced
            share = (unit_cost * units).quantize(Decimal("0.01"))
            human_cost += share
            contributors.append({
                "employee_id": employee_id,
                "units": float(units),
                "unit_cost": float(unit_cost.quantize(Decimal("0.01"))),
                "cost": float(share),
            })

        total_cost = human_cost + extra
        margin = revenue - total_cost
        state = classify_profitability(revenue=revenue, total_cost=total_cost)
        suggestions = []
        if with_suggestions:
            suggestions = build_plan_fit_suggestions(
                subscription=sub,
                consumed_units=consumed,
                previous_consumed_units=previous_units.get(tenant_id, Decimal("0")),
                health=calculate_two_health_scores(sub.tenant),
            )
        rows.append({
            "tenant_id": tenant_id,
            "company_name": sub.tenant.CompanyName,
            "period_year": period_year,
            "period_month": period_month,
            "revenue": float(revenue.quantize(Decimal("0.01"))),
            "monthly_fee": float(Decimal(str(sub.monthly_fee or 0))),
            "included_quota": float(included),
            "chargeable_units": float(consumed),
            "overage_units": float(overage_units),
            "human_cost": float(human_cost.quantize(Decimal("0.01"))),
            "allocated_expenses": float(extra),
            "total_cost": float(total_cost.quantize(Decimal("0.01"))),
            "margin": float(margin.quantize(Decimal("0.01"))),
            "margin_pct": float((margin / revenue * 100).quantize(Decimal("0.01"))) if revenue > 0 else None,
            "state": state,
            "state_label": PROFITABILITY_LABELS[state],
            # «كل رقم قابل للفتح إلى مصادره» (§٩) — مساهمةُ كلّ موظّفٍ ووحداتُه.
            "contributors": sorted(contributors, key=lambda row: -row["cost"]),
            "suggestions": suggestions,
        })
    rows.sort(key=lambda row: row["margin"])
    return rows


# ==============================================================================
# KTRA Champions (§١٠) — لوحةٌ إيجابيّةٌ شهريّةٌ بستّ فئات
# ==============================================================================

CHAMPION_CATEGORY_QUALITY = "quality"
CHAMPION_CATEGORY_SLA = "sla"
CHAMPION_CATEGORY_SATISFACTION = "satisfaction"
CHAMPION_CATEGORY_COMPLETION = "approved_completion"
CHAMPION_CATEGORY_ACQUISITION = "paid_acquisition"
CHAMPION_CATEGORY_IMPROVEMENT = "documented_improvement"

CHAMPION_CATEGORY_LABELS = {
    CHAMPION_CATEGORY_QUALITY: "الجودة",
    CHAMPION_CATEGORY_SLA: "الالتزام بالـSLA",
    CHAMPION_CATEGORY_SATISFACTION: "رضا العملاء",
    CHAMPION_CATEGORY_COMPLETION: "الإنجاز المعتمد",
    CHAMPION_CATEGORY_ACQUISITION: "الاكتساب المدفوع",
    CHAMPION_CATEGORY_IMPROVEMENT: "التحسّن الموثّق",
}

# أربعُ فئاتٍ تقابل محاورَ الـpilot مباشرةً — **لا الدرجةَ المركّبة**، فـ§١٠ تمنع
# «استخدام الدرجة المركبة وحدها»، وفئةٌ لكلّ محورٍ تُظهر أين برع كلُّ واحدٍ بعينه.
CHAMPION_AXIS_CATEGORIES = {
    CHAMPION_CATEGORY_QUALITY: PILOT_AXIS_QUALITY,
    CHAMPION_CATEGORY_SLA: PILOT_AXIS_SLA,
    CHAMPION_CATEGORY_SATISFACTION: PILOT_AXIS_SATISFACTION,
    CHAMPION_CATEGORY_COMPLETION: PILOT_AXIS_TASK_COMPLETION,
}

#: حدُّ التحسّن الذي يُعدّ «موثّقاً» — نقاطٌ مئويّةٌ على الدرجة المركّبة بين شهرين.
CHAMPION_IMPROVEMENT_MIN_DELTA = Decimal("5.00")

#: كم اسماً يُعرض لكلّ فئة. **قِمّةٌ فقط**: §١٠ تمنع «ترتيب الأسوأ»، وقائمةٌ كاملةٌ
#: مرتَّبةٌ تنتج ترتيبَ الأسوأ ضمناً مهما سُمّيت.
CHAMPION_TOP_N = 3


def build_champions_board(*, period_year: int, period_month: int, top_n: int = CHAMPION_TOP_N) -> dict:
    """لوحةُ Champions لشهرٍ واحد (§١٠).

    **ما لا يظهر فيها، بنصّ المواصفة**: «لا رواتب، لا قيم عمولات، لا أسماء عملاء،
    لا ترتيب للأسوأ، ولا دخول لمن لا يملك حد العينة». فالاكتسابُ يُعَدّ **عدداً**
    لا مبلغاً، ولا اسمَ شركةٍ في أيّ دليل، ولا تُعاد إلا القمّةُ لكلّ فئة.

    و«التحسّن الموثّق» — الفئةُ السادسة التي لا تعرّفها المواصفة — يُقرأ هنا **فرقَ
    الدرجة المركّبة بين هذا الشهر والذي قبله** بما لا يقلّ عن
    `CHAMPION_IMPROVEMENT_MIN_DELTA` نقطة. والدليلُ هو الرقمان نفساهما، ولقطتاهما
    المجمَّدتان قائمتان — فهو «موثّق» بالمعنى الحرفيّ لا بتقديرٍ بشريّ. وهذا
    اجتهادٌ مُعلَنٌ لا نصٌّ منقول: إن أراد المالكُ تعريفاً آخر فمكانُه هنا وحدَه.
    """
    employees = list(
        PlatformEmployee.objects.filter(status=PlatformEmployee.Status.ACTIVE).select_related("user")
    )
    if not employees:
        return {"period_year": period_year, "period_month": period_month, "categories": []}

    prev_year, prev_month = (period_year, period_month - 1) if period_month > 1 else (period_year - 1, 12)

    # حسابٌ حيٌّ لكلّ موظّف: اللقطةُ المجمَّدة تحفظ الدرجةَ المركّبة وحجمَ العينة
    # ولا تحفظ المحاورَ مفصَّلةً، والفئاتُ محاورُ لا مركَّب. عددُ موظّفي الـpilot
    # صغيرٌ بحكم المرحلة، وإن كبر فمكانُ العلاج لقطةٌ تحفظ المحاور لا كاشٌ هنا.
    per_employee: dict[int, dict] = {}
    for employee in employees:
        try:
            per_employee[employee.pk] = calculate_employee_pilot_performance(
                employee=employee, period_year=period_year, period_month=period_month,
            )
        except Exception:  # noqa: BLE001 — موظّفٌ بلا بياناتٍ لا يُسقط اللوحةَ لبقيّة الفريق
            continue

    names = {e.pk: e.user.username for e in employees}
    categories: list[dict] = []

    for category, axis in CHAMPION_AXIS_CATEGORIES.items():
        entries = []
        for employee_pk, result in per_employee.items():
            # **حدُّ العينة شرطُ دخول**: لا مركزَ لمن لا دليلَ كافٍ عليه.
            if result.get("status") != PerformanceSnapshot.Status.CALCULATED:
                continue
            detail = (result.get("axes") or {}).get(axis)
            if not detail or not detail.get("applicable"):
                continue
            score = Decimal(str(detail.get("score_pct") or 0))
            entries.append({
                "employee_id": employee_pk,
                "employee_name": names.get(employee_pk, ""),
                "value": float(score),
                "evidence": (
                    f"{detail.get('numerator')} من {detail.get('denominator')} "
                    f"خلال {period_year}/{period_month}"
                ),
            })
        entries.sort(key=lambda row: -row["value"])
        categories.append({
            "category": category,
            "category_label": CHAMPION_CATEGORY_LABELS[category],
            "unit": "%",
            "entries": entries[:top_n],
        })

    # الاكتسابُ المدفوع: **عدداً لا مبلغاً**، وبلا اسم شركة.
    paid_counts: dict[int, int] = {}
    for row in AcquisitionCommissionLine.objects.filter(
        period_year=period_year,
        period_month=period_month,
        status__in=[WalletLineStatus.APPROVED, WalletLineStatus.PAYABLE, WalletLineStatus.PAID],
    ).values_list("employee_id", flat=True):
        paid_counts[row] = paid_counts.get(row, 0) + 1
    acquisition_entries = [
        {
            "employee_id": pk,
            "employee_name": names.get(pk, ""),
            "value": float(count),
            "evidence": f"{count} عميلاً باستحقاقٍ مؤكَّدٍ في {period_year}/{period_month}",
        }
        for pk, count in paid_counts.items()
        if pk in names
    ]
    acquisition_entries.sort(key=lambda row: -row["value"])
    categories.append({
        "category": CHAMPION_CATEGORY_ACQUISITION,
        "category_label": CHAMPION_CATEGORY_LABELS[CHAMPION_CATEGORY_ACQUISITION],
        "unit": "عميل",
        "entries": acquisition_entries[:top_n],
    })

    # التحسّنُ الموثّق: فرقُ الدرجة المركّبة عن الشهر السابق.
    previous = {
        row.employee_id: row.composite_score
        for row in PerformanceSnapshot.objects.filter(
            period_year=prev_year, period_month=prev_month, status=PerformanceSnapshot.Status.CALCULATED,
        )
        if row.composite_score is not None
    }
    improvement_entries = []
    for employee_pk, result in per_employee.items():
        if result.get("status") != PerformanceSnapshot.Status.CALCULATED:
            continue
        current = result.get("composite_score")
        before = previous.get(employee_pk)
        if current is None or before is None:
            continue
        delta = Decimal(str(current)) - Decimal(str(before))
        if delta < CHAMPION_IMPROVEMENT_MIN_DELTA:
            continue
        improvement_entries.append({
            "employee_id": employee_pk,
            "employee_name": names.get(employee_pk, ""),
            "value": float(delta),
            "evidence": (
                f"من {before}% في {prev_year}/{prev_month} إلى {current}% في {period_year}/{period_month}"
            ),
        })
    improvement_entries.sort(key=lambda row: -row["value"])
    categories.append({
        "category": CHAMPION_CATEGORY_IMPROVEMENT,
        "category_label": CHAMPION_CATEGORY_LABELS[CHAMPION_CATEGORY_IMPROVEMENT],
        "unit": "نقطة",
        "entries": improvement_entries[:top_n],
    })

    return {"period_year": period_year, "period_month": period_month, "categories": categories}


def request_performance_review(*, employee, period_year: int, period_month: int, axis: str = "", reason: str):
    """اعتراضُ الموظّف على نتيجةِ شهرٍ بسببٍ مكتوب (القصة ٤٤).

    **السببُ إلزاميّ**: «طلب مراجعة نتيجة **مع سبب**» — وطلبٌ بلا سببٍ لا يُصحّح
    خطأَ بياناتٍ ولا تصنيفاً، بل يفتح صفّاً لا يعرف المديرُ ماذا يفعل به.

    **وطلبٌ مفتوحٌ واحدٌ لكلّ (موظّف، فترة، محور)**: الحارسُ في الخدمة لا في قيدٍ
    شرطيّ — MySQL تتجاهل القيودَ الشرطيّة بصمت، وقد سبق أن كلّف ذلك هذا المستودعَ
    قيداً ظنَّه قائماً. والطلبُ المردودُ لا يمنع طلباً جديداً: الردُّ قد يكشف بياناتٍ
    جديدة.
    """
    reason = str(reason or "").strip()
    if not reason:
        raise PlatformOpsError("reason_required", "سبب طلب المراجعة مطلوب.")
    axis = str(axis or "").strip()
    with transaction.atomic():
        existing = (
            PerformanceReviewRequest.objects.select_for_update()
            .filter(
                employee=employee,
                period_year=period_year,
                period_month=period_month,
                axis=axis,
                status=PerformanceReviewRequest.Status.OPEN,
            )
            .first()
        )
        if existing is not None:
            raise PlatformOpsError(
                "review_request_already_open",
                "لديك طلبُ مراجعةٍ مفتوحٌ لهذه الفترة بالفعل.",
            )
        created = PerformanceReviewRequest.objects.create(
            employee=employee,
            period_year=period_year,
            period_month=period_month,
            axis=axis,
            reason=reason,
        )
    log_platform_activity(
        employee=employee,
        action=PlatformActivityLog.Action.OTHER,
        description=f"طلبُ مراجعة نتيجة {period_year}/{period_month} — {reason[:200]}",
        entity_type="performance_review_request",
        entity_id=created.pk,
        details={"operation": "request_performance_review", "axis": axis},
    )
    return created


def resolve_performance_review(*, review_request, accepted: bool, resolution_note: str, actor=None):
    """ردُّ مدير العمليات على اعتراض: قبولٌ مع تصحيحٍ عند المصدر، أو رفضٌ مُعلَّل.

    **ولا يمسّ هذا الفعلُ الدرجةَ إطلاقاً.** القبولُ يعني أنّ المديرَ سيصحّح بيانةً
    أو تصنيفَ ردٍّ عند مصدره ثمّ تُعاد اللقطة — فلو رفع هذا الفعلُ الدرجةَ مباشرةً
    لصار طلبُ المراجعة باباً خلفيّاً يلتفّ على الحساب من الأعمال.
    """
    note = str(resolution_note or "").strip()
    if not note:
        raise PlatformOpsError("resolution_note_required", "ردُّ المدير مطلوب.")
    with transaction.atomic():
        locked = PerformanceReviewRequest.objects.select_for_update().get(pk=review_request.pk)
        if locked.status != PerformanceReviewRequest.Status.OPEN:
            raise PlatformOpsError("review_request_not_open", "هذا الطلبُ مردودٌ عليه سلفاً.")
        locked.status = (
            PerformanceReviewRequest.Status.ACCEPTED if accepted else PerformanceReviewRequest.Status.REJECTED
        )
        locked.resolution_note = note
        locked.resolved_by = actor
        locked.resolved_at = timezone.now()
        locked.save(update_fields=["status", "resolution_note", "resolved_by", "resolved_at", "updated_at"])
    log_platform_activity(
        employee=locked.employee,
        action=PlatformActivityLog.Action.OTHER,
        description=f"ردٌّ على اعتراض {locked.period_year}/{locked.period_month}: {locked.get_status_display()}",
        entity_type="performance_review_request",
        entity_id=locked.pk,
        details={
            "operation": "resolve_performance_review",
            "actor_user_id": getattr(actor, "pk", None),
            "accepted": bool(accepted),
        },
    )
    return locked


def recapture_performance_after_accepted_review(*, review_request, actor=None) -> PerformanceSnapshot:
    """إعادةُ التقاط لقطةِ شهرٍ بعد قبولِ اعتراضٍ عليه (القصة ٤٤، تتمّة 210-F).

    **هذه هي الخطوةُ التي كان وعدُها معلَّقاً في الهواء.** `resolve_performance_review`
    لا تمسّ الدرجةَ عمداً — «القبولُ يعني تصحيحاً عند المصدر ثمّ تُعاد اللقطة» —
    لكنّ «تُعاد اللقطة» لم يكن لها مسارٌ واحدٌ في النظام: `force_refresh` موجودةٌ
    في `capture_pilot_performance_snapshot` ولا تستدعيها إلا دالّةُ الإغلاق، والإغلاقُ
    نفسُه idempotent فلا يُعيد الحساب. فكان قبولُ الاعتراض فعلاً بلا أثرٍ إلى الأبد.

    **والصلاحيةُ مقيَّدةٌ بالمبرِّر لا بالرتبة وحدَها**: لا تُعاد لقطةٌ إلا ولها
    اعتراضٌ **مقبولٌ** على الشهر نفسِه. فإعادةُ الالتقاط ليست زرّاً يرفع درجةً
    متى شاء المدير، بل أثرُ قرارٍ مكتوبٍ مُعلَّلٍ مسجَّلٍ في `PerformanceReviewRequest`.

    **ولا تُمسّ المحفظة.** أسطرُ الشهر قد تكون `PAID`، وتصحيحُها بابُه الظاهرُ
    `adjust_wallet_line` الذي يُنشئ سطرَ تسويةٍ يُرى — لا كتابةٌ فوق سطرٍ مدفوع.
    فتعديلُ الدرجةِ هنا يُعيد الرقمَ ويترك المالَ لمساره المُدقَّق.
    """
    with transaction.atomic():
        locked = PerformanceReviewRequest.objects.select_for_update().get(pk=review_request.pk)
        if locked.status != PerformanceReviewRequest.Status.ACCEPTED:
            raise PlatformOpsError(
                "review_request_not_accepted",
                "لا تُعاد اللقطة إلا بعد قبول الاعتراض — القبولُ هو مبرّرُ إعادة الحساب.",
            )
        employee = locked.employee
        # **السياسةُ تبقى سياسةَ الشهر لا سياسةَ اليوم.** بلا تمرير النسخة المجمَّدة
        # كانت `force_refresh` تُعيد قراءةَ السياسة النشطة لحظتَها، فاعتراضٌ يُقبَل
        # اليوم يُعيد تسعيرَ آذار بأوزانٍ نُشرت في نيسان ويمحو نسخةَ آذار المجمَّدة —
        # وتجميدُ اللقطة إنّما بُني ليمنع هذا بالضبط (210-D: «لا أثر رجعي»).
        # التصحيحُ يمسّ **البيانات** لا المقياس.
        frozen = PerformanceSnapshot.objects.filter(
            employee=employee, period_year=locked.period_year, period_month=locked.period_month,
        ).first()
        before = frozen.composite_score if frozen is not None else None
        snapshot = capture_pilot_performance_snapshot(
            employee=employee,
            period_year=locked.period_year,
            period_month=locked.period_month,
            evaluation_policy=frozen.evaluation_policy if frozen is not None else None,
            policy_dict=dict(frozen.policy_snapshot) if frozen is not None and frozen.policy_snapshot else None,
            captured_by=actor,
            force_refresh=True,
        )

    log_platform_activity(
        employee=employee,
        action=PlatformActivityLog.Action.OTHER,
        description=(
            f"إعادةُ التقاط لقطة {locked.period_year}/{locked.period_month} بعد قبول اعتراض"
        ),
        entity_type="performance_snapshot",
        entity_id=snapshot.pk,
        details={
            "operation": "recapture_performance_after_accepted_review",
            "actor_user_id": getattr(actor, "pk", None),
            "review_request_id": locked.pk,
            # الرقمان معاً: تغييرُ درجةٍ بلا «قبلُ وبعدُ» في السجلّ لا يُراجَع.
            "composite_before": str(before) if before is not None else None,
            "composite_after": str(snapshot.composite_score) if snapshot.composite_score is not None else None,
        },
    )
    return snapshot


#: نافذةُ تسجيل الحضور: من ربع ساعةٍ قبل البداية حتى النهاية. مبكّرةٌ بما يكفي
#: لموظّفٍ فتح الرابطَ قبل الموعد بدقائق كما يفعل الجميع، لكنّها ترفض تسجيلاً
#: اليوم على اجتماعِ الشهر القادم أو تسجيلاً متأخّراً بعد أن انتهى الاجتماعُ فعلياً
#: — النافذةُ هي ما يمنح دفترَ الحضور معناه (211-F، دَينُ 211-E المُحال).
MEETING_CHECK_IN_EARLY_WINDOW_MINUTES = 15


def create_platform_meeting(*, title: str, start, end, meeting_link: str, agenda: str = "", created_by=None):
    """إنشاءُ اجتماعِ منصّةٍ — السوبر أدمن وحده («أنشئ اجتماع كسوبر أدمن» — #211 م٥).

    التحقّقُ هنا استباقيٌّ لا بديلٌ عن `CheckConstraint(end__gt=start)` في القاعدة:
    رسالةٌ عربيّةٌ مفهومة بدل `IntegrityError` خام لو وصل الطلبُ بلا تحقّق مُسلسِل.
    """
    title = str(title or "").strip()
    if not title:
        raise PlatformOpsError("title_required", "عنوان الاجتماع مطلوب.")
    meeting_link = str(meeting_link or "").strip()
    if not meeting_link:
        raise PlatformOpsError("meeting_link_required", "رابط الاجتماع مطلوب.")
    if not start or not end:
        raise PlatformOpsError("start_end_required", "بداية الاجتماع ونهايته مطلوبتان.")
    if end <= start:
        raise PlatformOpsError("meeting_end_before_start", "نهاية الاجتماع يجب أن تكون بعد بدايته.")
    return PlatformMeeting.objects.create(
        title=title, agenda=str(agenda or ""), start=start, end=end,
        meeting_link=meeting_link, created_by=created_by,
    )


def update_platform_meeting(*, meeting, **fields):
    """تعديلُ حقولِ اجتماعٍ أساسيّة — لا الحالة؛ الإلغاءُ من `cancel_platform_meeting` وحدها."""
    with transaction.atomic():
        locked = PlatformMeeting.objects.select_for_update().get(pk=meeting.pk)
        start = fields.get("start", locked.start)
        end = fields.get("end", locked.end)
        if end <= start:
            raise PlatformOpsError("meeting_end_before_start", "نهاية الاجتماع يجب أن تكون بعد بدايته.")
        for field in ("title", "agenda", "start", "end", "meeting_link"):
            if field in fields:
                setattr(locked, field, fields[field])
        locked.save()
    return locked


def cancel_platform_meeting(*, meeting, actor=None):
    """إلغاءُ اجتماعٍ — idempotent، فتكرارُ الإلغاء لا يخطئ.

    الإلغاءُ هو ما يمنع الدخولَ والاعتذارَ الجديد لاحقاً (`check_in_to_meeting`
    و`submit_meeting_excuse` يتحقّقان من هذه الحالة صراحةً — النموذجُ لا يفرضها).

    **ويُقيَّد على دفتر كلِّ مدعوٍّ لا مرّةً واحدة**: `PlatformActivityLog` يلزمه
    موظّفٌ (لا صفَّ بلا `employee`)، والمديرُ الملغي قد لا يملك ملفَّ موظّفٍ أصلاً
    — فالفاعلُ في `details.actor_user_id` كما في بتّ الأعذار. والفائدةُ مزدوجة:
    «كلُّه محفوظ» للسوبر أدمن، والمدعوُّ يرى في سجلّه أنّ اجتماعَه أُلغي بدل أن
    يجد اجتماعاً صامتاً لا يقبل دخولَه.

    والتكرارُ لا يكتب سجلّاً ثانياً: الحارسُ على الحالة يشمل التقييدَ نفسَه.
    """
    logged_rows = []
    with transaction.atomic():
        locked = PlatformMeeting.objects.select_for_update().get(pk=meeting.pk)
        if locked.status != PlatformMeeting.Status.CANCELLED:
            locked.status = PlatformMeeting.Status.CANCELLED
            locked.save(update_fields=["status", "updated_at"])
            logged_rows = list(
                PlatformMeetingAttendance.objects.filter(meeting=locked).select_related("employee")
            )
    for row in logged_rows:
        log_platform_activity(
            employee=row.employee,
            action=PlatformActivityLog.Action.OTHER,
            description=f"إلغاءُ اجتماع: {locked.title}",
            entity_type="platform_meeting",
            entity_id=locked.pk,
            details={
                "operation": "cancel_platform_meeting",
                "actor_user_id": getattr(actor, "pk", None),
            },
        )
    return locked


def invite_employees_to_meeting(*, meeting, employee_ids: list[int]):
    """تحديدُ قائمةِ المدعوّين — ينشئ صفَّ حضورٍ «غائب» لكلّ مدعوٍّ **جديد** فقط.

    **Idempotent عمداً**: إعادةُ دعوة موظّفٍ مدعوٍّ بالفعل فعلٌ بشريٌّ عاديّ
    (نسيانٌ ثمّ محاولةٌ ثانية) لا خطأً برمجيّاً، فلا يصحّ أن يردّ 500 ولا يُكرَّر صفّ.
    القفلُ على صفّ الاجتماع (`select_for_update`) يسلسل نداءَين متزامنَين لنفس
    الاجتماع فيمنع السباقَ عملياً؛ ومع ذلك يبقى القيدُ الفريدُ في القاعدة خطَّ
    الدفاع الأخير لسباقٍ حقيقيٍّ نادرٍ يتجاوز القفل (إعادةُ محاولةٍ بعد قطع اتصالٍ
    مثلاً) — ويُتجاوَز الصفُّ المصطدمُ **وحدَه** بـ`ignore_conflicts` لا بالتراجع
    عن الدفعة كلِّها.
    """
    ids = list(dict.fromkeys(employee_ids or []))
    if not ids:
        raise PlatformOpsError("employee_ids_required", "قائمةُ المدعوّين مطلوبة.")
    with transaction.atomic():
        locked = PlatformMeeting.objects.select_for_update().get(pk=meeting.pk)
        existing_ids = set(
            PlatformMeetingAttendance.objects.filter(meeting=locked, employee_id__in=ids)
            .values_list("employee_id", flat=True)
        )
        new_ids = [pk for pk in ids if pk not in existing_ids]
        if new_ids:
            valid_ids = set(PlatformEmployee.objects.filter(pk__in=new_ids).values_list("pk", flat=True))
            missing = sorted(set(new_ids) - valid_ids)
            if missing:
                raise PlatformOpsError(
                    "employee_not_found", f"موظّفو منصّةٍ غير موجودين: {missing}",
                )
            # `ignore_conflicts` لا التقاطُ `IntegrityError`: الالتقاطُ يتراجع عن
            # **الدفعة كلِّها** (نقطةُ الحفظ تُرجِع العبارةَ الواحدة بتمامها)، فلو
            # اصطدم مدعوٌّ واحدٌ من خمسةٍ ضاع الأربعةُ الباقون **بصمتٍ والطلبُ ناجح**
            # — أي أنّ حارسَ السباق يتحوّل إلى فقدانِ دعواتٍ لا إلى حمايةٍ منه.
            # و`ignore_conflicts` يتخطّى الصفَّ المصطدمَ وحدَه في القاعدة نفسِها.
            PlatformMeetingAttendance.objects.bulk_create(
                [PlatformMeetingAttendance(meeting=locked, employee_id=pk) for pk in new_ids],
                ignore_conflicts=True,
            )
    return locked


def check_in_to_meeting(*, meeting, employee, now=None):
    """«يحطّ دخول» — تُعيد صفَّ الحضور المحدَّث ليقرأ المستدعي رابطَ الاجتماع منه.

    فعلٌ واحدٌ لا فعلين: تسجيلُ الحضور وقراءةُ الرابط طلبٌ واحد، لا نقطتان
    منفصلتان قد ينسى العميلُ ثانيتَهما.
    """
    now = now or timezone.now()
    with transaction.atomic():
        locked_meeting = PlatformMeeting.objects.select_for_update().get(pk=meeting.pk)
        if locked_meeting.status == PlatformMeeting.Status.CANCELLED:
            raise PlatformOpsError("meeting_cancelled", "هذا الاجتماعُ ملغى.")
        window_start = locked_meeting.start - datetime.timedelta(minutes=MEETING_CHECK_IN_EARLY_WINDOW_MINUTES)
        if now < window_start or now > locked_meeting.end:
            raise PlatformOpsError(
                "outside_check_in_window", "تسجيلُ الحضور متاحٌ فقط قُبيل الاجتماع أو خلاله.",
            )
        attendance = (
            PlatformMeetingAttendance.objects.select_for_update()
            .filter(meeting=locked_meeting, employee=employee)
            .first()
        )
        if attendance is None:
            raise PlatformOpsError("not_invited", "أنتَ غيرُ مدعوٍّ لهذا الاجتماع.")
        attendance.status = PlatformMeetingAttendance.Status.ATTENDED
        attendance.checked_in_at = now
        attendance.save(update_fields=["status", "checked_in_at", "updated_at"])
    log_platform_activity(
        employee=employee,
        action=PlatformActivityLog.Action.OTHER,
        description=f"تسجيلُ حضور اجتماع: {locked_meeting.title}",
        entity_type="platform_meeting_attendance",
        entity_id=attendance.pk,
        details={"operation": "check_in_to_meeting", "meeting_id": locked_meeting.pk},
    )
    return attendance


def submit_meeting_excuse(*, meeting, employee, note: str):
    """اعتذارُ الموظّف عن اجتماع — الحالةُ تصير «معلّق» دوماً، لا «مقبول» أبداً من هنا."""
    note = str(note or "").strip()
    if not note:
        raise PlatformOpsError("excuse_note_required", "سببُ الاعتذار مطلوب.")
    with transaction.atomic():
        locked_meeting = PlatformMeeting.objects.select_for_update().get(pk=meeting.pk)
        if locked_meeting.status == PlatformMeeting.Status.CANCELLED:
            raise PlatformOpsError("meeting_cancelled", "هذا الاجتماعُ ملغى.")
        attendance = (
            PlatformMeetingAttendance.objects.select_for_update()
            .filter(meeting=locked_meeting, employee=employee)
            .first()
        )
        if attendance is None:
            raise PlatformOpsError("not_invited", "أنتَ غيرُ مدعوٍّ لهذا الاجتماع.")
        if attendance.status == PlatformMeetingAttendance.Status.ATTENDED:
            raise PlatformOpsError("already_attended", "سجّلتَ حضورَك بالفعل — لا اعتذارَ بعد الحضور.")
        attendance.status = PlatformMeetingAttendance.Status.EXCUSED_PENDING
        attendance.excuse_note = note
        # بتٌّ سابقٌ (إن وُجد من اعتذارٍ أقدم) يُمحى: اعتذارٌ جديدٌ يفتح باباً جديداً
        # للبتّ، لا يرث قراراً على نصٍّ مختلف.
        attendance.excuse_decided_by = None
        attendance.excuse_decided_at = None
        attendance.save(
            update_fields=["status", "excuse_note", "excuse_decided_by", "excuse_decided_at", "updated_at"],
        )
    log_platform_activity(
        employee=employee,
        action=PlatformActivityLog.Action.OTHER,
        description=f"اعتذارٌ عن اجتماع: {locked_meeting.title}",
        entity_type="platform_meeting_attendance",
        entity_id=attendance.pk,
        details={"operation": "submit_meeting_excuse", "meeting_id": locked_meeting.pk},
    )
    return attendance


def decide_meeting_excuse(*, attendance, accepted: bool, actor=None):
    """بتُّ مديرِ العمليات في عذرٍ معلّق — قبولاً أو رفضاً، مسجَّلاً بفاعله ووقته."""
    with transaction.atomic():
        locked = PlatformMeetingAttendance.objects.select_for_update().get(pk=attendance.pk)
        if locked.status != PlatformMeetingAttendance.Status.EXCUSED_PENDING:
            raise PlatformOpsError("excuse_not_pending", "لا عذرَ معلّقاً على هذا الصفّ ليُبتَّ فيه.")
        locked.status = (
            PlatformMeetingAttendance.Status.EXCUSED_ACCEPTED if accepted
            else PlatformMeetingAttendance.Status.EXCUSED_REJECTED
        )
        locked.excuse_decided_by = actor
        locked.excuse_decided_at = timezone.now()
        locked.save(update_fields=["status", "excuse_decided_by", "excuse_decided_at", "updated_at"])
    log_platform_activity(
        employee=locked.employee,
        action=PlatformActivityLog.Action.OTHER,
        description=f"بتٌّ في عذر اجتماع: {locked.get_status_display()}",
        entity_type="platform_meeting_attendance",
        entity_id=locked.pk,
        details={
            "operation": "decide_meeting_excuse",
            "actor_user_id": getattr(actor, "pk", None),
            "accepted": bool(accepted),
        },
    )
    return locked


def list_employee_engaged_companies(user) -> list[dict]:
    """شركاتُ ارتباطات الموظّف النشطة، ولكلٍّ حصّتُها وبنودُ الصحّة المُسنَدةُ إليه.

    القصّتان ٣٩ و٤٠: «أريد رؤية بنود صحة الشركة **المطلوب مني** علاجها» و«أريد رؤية
    وحدات الشركة المستخدمة والمتبقية **لكي لا أعد العميل بخدمة تتجاوز خطته**».

    **الشركاتُ تُشتقّ من الارتباطات لا من الطلب** — كسائر مسارات الوحدة: لا يقبل
    المسارُ معرّفَ شركةٍ، فلا يُفتح البابُ الذي أُغلق. والبنودُ تُضيَّق على
    `owner=user` وعلى الحالتين اللتين تطلبان عملاً (`follow_up`/`risk`): بندٌ سليمٌ
    أو لا ينطبق ليس «مطلوباً منه علاجُه»، وبندُ زميلٍ ليس شغلَه.

    ومصدرُ البنود **أحدثُ فحصٍ معتمد** لكلّ شركة: المسودّةُ قد تُعدَّل أو تُلغى،
    فعرضُها يُحمّل الموظّفَ عملاً لم يُعتمد بعد.
    """
    eligible = list(eligible_service_tenant_ids())
    engagements = (
        Engagement.objects.filter(
            employee__user=user, status=Engagement.Status.ACTIVE, tenant_id__in=eligible,
        )
        .select_related("tenant")
        .order_by("tenant__CompanyName")
    )
    tenant_ids = [e.tenant_id for e in engagements]
    if not tenant_ids:
        return []

    subs = {
        sub.tenant_id: sub
        for sub in ServiceSubscription.objects.filter(tenant_id__in=tenant_ids)
    }

    # أحدثُ فحصٍ معتمدٍ لكلّ شركة — صفٌّ واحدٌ لكلّ شركةٍ لا كلُّ تاريخها.
    latest_check_id: dict[int, int] = {}
    for row in (
        CompanyHealthCheck.objects.filter(
            tenant_id__in=tenant_ids, status=CompanyHealthCheck.Status.APPROVED,
        )
        .order_by("tenant_id", "-approved_at", "-pk")
        .values_list("tenant_id", "pk", named=False)
    ):
        latest_check_id.setdefault(row[0], row[1])

    items_by_tenant: dict[int, list[dict]] = {}
    if latest_check_id:
        actionable = [
            CompanyHealthCheckItem.ItemStatus.FOLLOW_UP,
            CompanyHealthCheckItem.ItemStatus.RISK,
        ]
        for item in (
            CompanyHealthCheckItem.objects.filter(
                health_check_id__in=list(latest_check_id.values()),
                owner=user,
                status__in=actionable,
            )
            .select_related("health_check")
            .order_by("due_date", "pk")
        ):
            items_by_tenant.setdefault(item.health_check.tenant_id, []).append({
                "id": item.pk,
                "code": item.code,
                "status": item.status,
                "status_display": item.get_status_display(),
                "mandatory": item.mandatory,
                "action": item.action,
                "evidence_note": item.evidence_note,
                "due_date": item.due_date,
                "work_order_id": item.work_order_id,
            })

    rows = []
    for engagement in engagements:
        sub = subs.get(engagement.tenant_id)
        included = int(getattr(sub, "included_quota", 0) or 0)
        consumed = int(getattr(sub, "consumed_quota", 0) or 0)
        rows.append({
            "tenant_id": engagement.tenant_id,
            "company_name": engagement.tenant.CompanyName,
            "subscription_status": getattr(sub, "status", "") or "",
            "included_quota": included,
            "consumed_quota": consumed,
            # **لا سالب**: التجاوزُ يُقرأ من `over_quota` لا من رصيدٍ بالسالب، وإلا
            # قرأ الموظّفُ «-٧ متبقّية» وهي ليست كميّةً متبقّيةً بل زيادةً مستهلَكة.
            "remaining_quota": max(included - consumed, 0),
            "over_quota": max(consumed - included, 0),
            "health_items": items_by_tenant.get(engagement.tenant_id, []),
        })
    return rows


def list_employee_work_order_queue(user):
    """طابورٌ موحَّدٌ للموظف عبر شركاته، مرتَّبٌ بالأولوية ثم الأجل (القصة ٣٤).

    الشركاتُ تُشتقّ من ارتباطاته النشطة والمؤهَّلة للخدمة وحدها — لا معامل شركةٍ
    من الطلب. الأوامرُ المغلقة أو الملغاة لا تدخل الطابور.
    """
    engaged_tenant_ids = Engagement.objects.filter(
        employee__user=user, status=Engagement.Status.ACTIVE, tenant_id__in=eligible_service_tenant_ids(),
    ).values_list("tenant_id", flat=True)
    qs = (
        WorkOrder.objects.select_related("tenant", "assignee__user")
        .filter(assignee__user=user, tenant_id__in=engaged_tenant_ids)
        .exclude(status__in=[WorkOrder.Status.CLOSED, WorkOrder.Status.CANCELLED])
    )
    rows = list(qs)
    rows.sort(
        key=lambda wo: (
            -WORK_ORDER_PRIORITY_RANK.get(wo.priority, 0),
            wo.deadline_at or datetime.datetime.max.replace(tzinfo=datetime.timezone.utc),
        )
    )
    return rows
