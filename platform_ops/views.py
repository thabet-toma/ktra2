"""واجهات برمجة تطبيقات عمليات المنصة (المرحلة الأولى).

**قراءةٌ فقط في هذه المرحلة.** تغييرُ الحالة في هذه الوحدة يمرّ بطبقة الخدمات
(`platform_ops/services/`) لا بـ`ModelViewSet` عامّ: الإسنادُ وتفعيلُ الخدمة
لهما قواعدُ لا يعرفها المُسلسِل — بوّابةُ الاشتراك النشط، وفرادةُ الارتباط تحت
قفل، وسجلُّ النشاط. فنقاطُ الكتابة تُفتح في مرحلتها ومعها خدمتُها.

**ولا فلترَ شركةٍ هنا عن قصد.** قاعدةُ المستودع أنّ `get_queryset` بلا فلتر
شركة تسريبُ بيانات، وهي قاعدةُ مسارات المستأجرين. هذه مساراتُ منصّةٍ تحت
`/api/platform/` بلا `X-Tenant-Id` أصلاً، محروسةٌ بـ`IsPlatformOperationsManager`،
وغرضُها بالضبط أن يرى مديرُ العمليات كلَّ الشركات في جدولٍ واحد.
"""
import csv
import io
import re
import uuid
from decimal import Decimal, InvalidOperation

from django.db.models import Count, IntegerField, OuterRef, Prefetch, Q, Subquery, Value
from django.db.models.functions import Coalesce
from django.http import Http404, HttpResponse
from django.utils.dateparse import parse_date
from django.urls import reverse
from django.utils import timezone
from rest_framework import status, viewsets

from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.media_views import (
    MediaUploadError,
    MediaUploadThrottle,
    stream_stored_asset,
    upload_media_file,
)
from core.models import TenantAsset
from core.tenant_utils import get_tenant
from tenants.models import Tenant, UserCompanyMembership

from .authentication import HasValidIntegrationKey, IntegrationKeyAuthentication
from .services import (
    DailyRatingError,
    IntegrationKeyError,
    PlatformOpsError,
    RatingTokenGone,
    RatingTokenNotFound,
    WorkOrderError,
    add_meeting_attendee,
    build_applicant_attendance_matrix,
    approve_health_check,
    assign_platform_employee,
    record_presence_heartbeat,
    calculate_employee_performance,
    calculate_employee_ratings_summary,
    calculate_two_health_scores,
    cancel_platform_meeting,
    capture_performance_snapshot,
    check_in_to_meeting,
    close_job_posting,
    compare_health_baseline,
    convert_health_check_item_to_work_order,
    create_applicant_invitation,
    create_applicant_meeting,
    create_health_check_draft,
    create_job_posting,
    create_platform_meeting,
    create_platform_recruiter,
    promote_user_to_platform_employee,
    decide_meeting_excuse,
    activate_paid_subscription,
    activate_subscription_policy,
    clone_subscription_policy_to_draft,
    create_subscription_policy_draft,
    generate_daily_rating_token,
    generate_integration_key,
    get_customer_acquisition,
    get_my_books_tab_data,
    get_tenant_quota_usage,
    get_platform_dashboard_summary,
    eligible_service_tenant_ids,
    invitation_public_url,
    invite_employees_to_meeting,
    list_assignment_candidates,
    rank_employees_performance,
    broadcast_applicant_notice,
    mark_applicant_replies_read,
    publish_applicant_notice,
    rate_applicant,
    record_meeting_attendee,
    receive_channel_work_order,
    refresh_health_check_auto_items,
    regenerate_job_posting_token,
    reopen_job_posting,
    resolve_daily_rating_token,
    rating_public_url,
    resume_engagement,
    resume_service_subscription,
    revoke_engagement,
    revoke_integration_key,
    revoke_platform_recruiter,
    rotate_integration_key,
    schedule_service_subscription_cancellation,
    search_platform_billing_customers,
    set_customer_acquisition,
    start_service_trial,
    submit_daily_rating,
    submit_meeting_excuse,
    suspend_engagement,
    suspend_service_subscription,
    transfer_engagement,
    transition_applicant_status,
    update_applicant_meeting,
    update_daily_rating,
    update_health_check,
    update_health_check_item,
    update_platform_meeting,
    update_subscription_policy_draft,
    update_subscription_commercial_settings,
    withdraw_scheduled_service_cancellation,
    is_platform_employee,
    is_platform_recruiter,
    preview_subscription_policy,
    search_policy_billing_products,
    activate_service_unit_catalog,
    add_work_order_comment,
    approve_work_order_deliverable_with_usage,
    assign_work_order,
    change_work_order_priority,
    clone_service_unit_catalog_to_draft,
    create_service_unit_catalog_draft,
    create_work_order,
    get_active_service_unit_catalog,
    link_work_order_document,
    list_employee_engaged_companies,
    build_champions_board,
    compute_customer_profitability,
    request_performance_review,
    recapture_performance_after_accepted_review,
    resolve_performance_review,
    set_employee_targets,
    set_employee_profile_card,
    suggest_monthly_units_targets,
    list_employee_work_order_queue,
    log_platform_activity,
    list_work_order_comments,
    review_work_order_deliverable,
    reverse_usage_event,
    submit_work_order_deliverable,
    transition_work_order_status,
    update_service_unit_catalog_entries,
    WORK_ORDER_TRANSITIONS,
    WorkOrderTransitionError,
    MonthCloseBlockedError,
    PerformanceEvaluationPolicyConflict,
    PerformanceEvaluationPolicyError,
    EmployeeCompensationPolicyConflict,
    EmployeeCompensationPolicyError,
    WalletConflict,
    WalletError,
    activate_employee_compensation_policy,
    activate_performance_evaluation_policy,
    adjust_wallet_line,
    calculate_employee_pilot_performance,
    clone_employee_compensation_policy_to_draft,
    clone_performance_evaluation_policy_to_draft,
    close_compensation_month,
    create_employee_compensation_policy_draft,
    create_performance_evaluation_policy_draft,
    get_employee_pay_terms,
    get_employee_wallet_summary,
    preview_compensation_month_close,
    preview_employee_compensation_policy,
    preview_performance_evaluation_policy,
    reverse_wallet_line,
    transition_wallet_line,
    update_employee_compensation_policy_draft,
    update_performance_evaluation_policy_draft,
    accept_platform_task_assignment,
    add_platform_employee_note,
    add_platform_workspace_note,
    assert_platform_task_is_assigned_to,
    attach_to_platform_task,
    claim_platform_task,
    create_platform_task,
    platform_task_board,
    platform_task_thread,
    review_platform_task_submission,
    submit_platform_task,
)
from .throttles import ClientIpScopedThrottle, IntegrationKeyThrottle

from core.platform_admin_api import IsPlatformAdmin

from .models import (
    AcquisitionCommissionLine,
    ApplicantMeeting,
    CompanyHealthCheck,
    CompanyHealthCheckItem,
    DailyRating,
    Engagement,
    EmployeeCompensationPolicy,
    EmployeeSalaryLine,
    IntegrationKey,
    JobApplicant,
    JobApplicantUpdate,
    JobPosting,
    MonthlyCompensationClose,
    PerformanceEvaluationPolicy,
    PerformanceReviewRequest,
    PerformanceSnapshot,
    PlatformActivityLog,
    PlatformEmployee,
    PlatformPresenceDay,
    PlatformMeeting,
    PlatformMeetingAttendance,
    PlatformNotification,
    PlatformRecruiter,
    PlatformTask,
    PlatformTaskAssignment,
    PlatformTaskSubmission,
    PlatformTaskAttachment,
    PlatformEmployeeNote,
    PlatformWorkspaceNote,
    PolicyProfile,
    ServiceSubscription,
    ServiceSubscriptionEvent,
    ServiceSubscriptionPolicy,
    ServiceUnitCatalog,
    ServiceUsageEvent,
    SubscriptionBillingRecord,
    WorkOrder,
    WorkOrderComment,
    WorkOrderDeliverable,
)
from .permissions import (
    IsPlatformOperationsManager,
    IsPlatformOperationsStaff,
    IsPlatformRecruiter,
)
from .public_hiring.cv_validation import guess_cv_content_type
from .serializers import (
    ApplicantMeetingSerializer,
    AssignEngagementSerializer,
    CompanyHealthCheckItemSerializer,
    CompanyHealthCheckSerializer,
    CreateHealthCheckDraftSerializer,
    CustomerAcquisitionSerializer,
    DailyRatingCreateSerializer,
    DailyRatingSerializer,
    DailyRatingUpdateSerializer,
    EngagementSerializer,
    GenerateRatingLinkSerializer,
    IntegrationKeySerializer,
    OpenPerformanceReviewSerializer,
    PerformanceReviewRequestSerializer,
    ResolvePerformanceReviewSerializer,
    CreatePlatformMeetingSerializer,
    DecideMeetingExcuseSerializer,
    InviteToMeetingSerializer,
    PlatformMeetingAttendanceSerializer,
    PlatformMeetingSerializer,
    SubmitMeetingExcuseSerializer,
    UpdatePlatformMeetingSerializer,
    JobApplicantSerializer,
    JobApplicantUpdateSerializer,
    JobPostingSerializer,
    PerformanceSnapshotSerializer,
    PlatformActivityLogSerializer,
    PlatformEmployeeSerializer,
    PromotePlatformEmployeeSerializer,
    PlatformNotificationSerializer,
    PlatformRecruiterSerializer,
    PolicyProfileSerializer,
    PublicRatingSubmitSerializer,
    ActivatePaidNewSubscriptionSerializer,
    ActivatePaidSubscriptionSerializer,
    ActivateSubscriptionPolicySerializer,
    SetCustomerAcquisitionSerializer,
    ServiceSubscriptionCancelSerializer,
    ServiceSubscriptionEventSerializer,
    ServiceSubscriptionSerializer,
    ServiceSubscriptionSettingsSerializer,
    SubscriptionPolicyDraftSerializer,
    SubscriptionPolicySerializer,
    StartServiceTrialSerializer,
    SubscriptionReasonSerializer,
    SubscriptionBillingRecordSerializer,
    TransferEngagementSerializer,
    UpdateHealthCheckItemSerializer,
    UpdateHealthCheckSerializer,
    WorkOrderSerializer,
    ActivateServiceUnitCatalogSerializer,
    AddWorkOrderCommentSerializer,
    AssignWorkOrderSerializer,
    ChangeWorkOrderPrioritySerializer,
    CreateWorkOrderSerializer,
    LinkWorkOrderDocumentSerializer,
    ReverseUsageEventSerializer,
    ReviewWorkOrderDeliverableSerializer,
    ServiceUnitCatalogSerializer,
    ServiceUsageEventSerializer,
    SubmitWorkOrderDeliverableSerializer,
    TransitionWorkOrderStatusSerializer,
    UpdateServiceUnitCatalogEntriesSerializer,
    WorkOrderCommentSerializer,
    WorkOrderDeliverableSerializer,
    WorkOrderDocumentLinkSerializer,
    AcquisitionCommissionLineSerializer,
    ActivatePolicySerializer,
    AdjustWalletLineSerializer,
    CloseCompensationMonthSerializer,
    DraftEmployeeCompensationPolicySerializer,
    DraftPerformanceEvaluationPolicySerializer,
    EmployeeCompensationPolicySerializer,
    EmployeeSalaryLineSerializer,
    MonthlyCompensationCloseSerializer,
    PerformanceEvaluationPolicySerializer,
    ReverseWalletLineSerializer,
    TransitionWalletLineSerializer,
    CreatePlatformEmployeeNoteSerializer,
    CreatePlatformTaskSerializer,
    CreatePlatformWorkspaceNoteSerializer,
    PlatformEmployeeNoteSerializer,
    PlatformTaskAssignmentSerializer,
    PlatformTaskSerializer,
    PlatformTaskSubmissionSerializer,
    PlatformTaskAttachmentSerializer,
    UploadPlatformTaskAttachmentSerializer,
    PlatformWorkspaceNoteSerializer,
    ReviewPlatformTaskSubmissionSerializer,
    SubmitPlatformTaskSerializer,
)


#: رسالةُ رفضِ تحديدِ الشركات من الطلب — الشركاتُ تُشتقّ من الارتباطات وحدَها.
#: سقفُ صفوفِ سجلّ النشاط في استجابةٍ واحدة — تحرٍّ لا تفريغُ جدول.
PLATFORM_ACTIVITY_PAGE_CAP = 200

CROSS_TENANT_FROM_REQUEST_KEYS = ("tenant", "tenants", "tenant_ids", "tenant_id")

#: نقاطُ **سطح المستأجر** (م٧) تُضيف `company`/`companies` إلى المرفوض: شركتُها
#: من الجلسة لا من الطلب، فأيُّ تسميةٍ للشركة فيه محاولةُ عبور.
#: **ولا تُضاف إلى التُّرسانة المشتركة**: `WorkOrderViewSet` يقبل `company`
#: **تضييقاً داخل النطاق المشتقّ** — عقدُ م٦ («كلُّ رقمٍ يصل إلى صفوفه»)، وإدراجُها
#: هناك يجعل كلَّ نقرةِ بطاقةِ شركةٍ تردّ 400 ويُميت الفرعَ الذي يقرؤها بعد أسطر.
TENANT_SURFACE_FORBIDDEN_KEYS = CROSS_TENANT_FROM_REQUEST_KEYS + ("company", "companies")


def _service_error(exc):
    """ردُّ خطأِ خدمةٍ بعقدِ الوحدة: الرمزُ في الجسم، والحالةُ من الاستثناء لا مثبّتة."""
    return Response({"detail": exc.detail, "code": exc.code}, status=exc.status_code)


def _reject_cross_tenant_from_request(request):
    """رفضُ أيِّ وسيطِ شركةٍ يرسله العميل — في المسار أو الجسم — بـ400 لا بتجاهلٍ صامت."""
    body = request.data if isinstance(getattr(request, "data", None), dict) else {}
    for forbidden_key in TENANT_SURFACE_FORBIDDEN_KEYS:
        if forbidden_key in request.query_params or forbidden_key in body:
            raise ValidationError({
                "detail": "تحديد وسائط الشركات غير مسموح.",
                "code": "cross_tenant_query_disallowed_from_request",
            })


def _resolve_caller_tenant(request):
    """حلُّ شركةِ المستخدم عبر المصدر الواحد `core.tenant_utils.get_tenant`.

    لا تُلفَّق الشركةُ أبداً: `get_tenant` يتحقّق من العضوية ويرفض شركةً موقوفةً أو
    ترويسةً مشوَّهة. وحين لا تُرسَل الترويسةُ **ولا** يملك المستخدمُ إلا عضويّةً
    واحدة، تُتَّخذ هي — وإن تعدّدت عضويّاتُه لزمته الترويسةُ صراحةً، فاختيارُ
    «أوّلِ صفٍّ يعيده المحرّك» انقلابُ شركةٍ صامت.

    **وترويسةٌ أُرسلت ولم تُحَلّ تُرَدّ ولا تسقط على البديل**: `get_tenant` بلا
    `raise_on_missing` يكتفي بسطرِ تحذيرٍ ويعيد `None` عند الترويسة المشوَّهة أو
    المجهولة — فلو تلاها البديلُ لعاد 200 ببياناتِ شركةٍ غيرِ التي طُلبت.
    """
    header_sent = bool(request.headers.get("X-Tenant-Id") or request.META.get("HTTP_X_TENANT_ID"))
    tenant = get_tenant(request, raise_on_missing=header_sent)
    if tenant is not None:
        return tenant

    memberships = list(
        UserCompanyMembership.objects.filter(user=request.user)
        .select_related("tenant")
        .order_by("tenant_id")[:2]
    )
    if len(memberships) == 1:
        return memberships[0].tenant
    if len(memberships) > 1:
        raise PermissionDenied("لديك أكثر من شركة؛ أرسل X-Tenant-Id لتحديد الشركة المقصودة.")
    raise PermissionDenied("لا توجد شركة مرتبطة بهذا الحساب.")


def _require_tenant_manager(request, tenant):
    """صاحبُ الشركة (`manager`) وحده — أو السوبر أدمن. عضويّةٌ عاديّةٌ لا تكفي."""
    user = request.user
    if user.is_superuser or IsPlatformOperationsManager().has_permission(request, None):
        return
    is_manager = UserCompanyMembership.objects.filter(
        user=user, tenant=tenant, role="manager",
    ).exists()
    if not is_manager:
        raise PermissionDenied("هذا الإجراء متاح لصاحب الشركة وحده.")


def _resolve_period(raw_year, raw_month):
    """(سنة، شهر) أو خطأٌ صريح — **ولا فترةَ نصفَ محدَّدة**.

    كان `?year=2026` بلا شهرٍ يسقط في الفرع الافتراضيّ فيُعيد أداءَ **كلّ الأزمان**
    وكأنّه أداءُ تلك السنة — إجابةٌ خاطئةٌ صامتة، وهي أسوأُ من خطأ.
    """
    if raw_year in (None, "") and raw_month in (None, ""):
        return None, None, None
    if raw_year in (None, "") or raw_month in (None, ""):
        return None, None, "السنة والشهر يُمرَّران معاً أو لا يُمرَّران — لا أحدُهما وحدَه."
    try:
        year = int(raw_year)
        month = int(raw_month)
    except (TypeError, ValueError):
        return None, None, "السنة والشهر يجب أن يكونا رقمين صحيحين."
    if not (1 <= month <= 12):
        return None, None, "الشهر يجب أن يكون بين ١ و١٢."
    if not (2000 <= year <= 2100):
        return None, None, "السنة خارج المدى المقبول."
    return year, month, None


class PlatformEmployeeViewSet(viewsets.ReadOnlyModelViewSet):
    """عرضُ موظفي عمليات المنصة وتقييم الأداء — مدير العمليات وفريق العمليات."""

    permission_classes = [IsPlatformOperationsManager | IsPlatformOperationsStaff]
    serializer_class = PlatformEmployeeSerializer
    queryset = PlatformEmployee.objects.select_related("user").all().order_by("-created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        if IsPlatformOperationsManager().has_permission(self.request, self):
            return qs
        return qs.filter(user=self.request.user)

    @action(detail=False, methods=["post"], url_path="promote")
    def promote(self, request):
        """ضمُّ مستخدمٍ مسجَّلٍ إلى فريق المنصّة — مدير العمليات وحدَه (212-Q4).

        الطريقُ الوحيدُ إلى صفِّ `PlatformEmployee` كان `accept_job_invitation`
        وحدَه: إعلانٌ ← متقدّمٌ ← دعوةٌ ← قبول. فمن له حسابٌ أصلاً لم يكن يُضَمّ
        إلّا باختلاق إعلانٍ وهميٍّ أو بكتابةِ صفٍّ من الـshell.

        **ولا يُنشئ حساباً**: بابُ إنشاء الحسابات هو الدعوةُ وحدَها، حيث يختار
        صاحبُها كلمةَ مروره ويُتحقَّق منها.
        """
        if not IsPlatformOperationsManager().has_permission(request, self):
            return Response(
                {"detail": "ضمُّ موظّفٍ إلى المنصّة لمدير العمليات وحده.", "code": "manager_only"},
                status=status.HTTP_403_FORBIDDEN,
            )
        payload = PromotePlatformEmployeeSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        data = payload.validated_data
        try:
            employee, created = promote_user_to_platform_employee(
                user=data["identifier"],
                specialty=data.get("specialty", ""),
                job_title=data.get("job_title", ""),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        body = PlatformEmployeeSerializer(employee).data
        # `created` يفرّق الضمَّ عن الإحياء: الواجهةُ تقول «أُعيد إلى الفريق»
        # لا «أُضيف»، فمن يقرأ تاريخَ الشخص لا يظنّه جديداً.
        body["created"] = created
        return Response(body, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)

    @action(detail=False, methods=["get"], url_path="my-companies")
    def my_companies(self, request):
        """شركاتُ ارتباطات الموظّف النشطة: حصّتُها وبنودُ الصحّة المُسنَدةُ إليه (القصّتان ٣٩، ٤٠).

        `detail=False` ولا تقبل معرّفَ موظّفٍ ولا معرّفَ شركة: النطاقُ **هو المستدعي**
        نفسُه (`request.user`) والشركاتُ تُشتقّ من ارتباطاته. فمديرُ العمليات يرى
        شركاتِ ارتباطاته هو إن وُجدت، لا شركاتِ الجميع — وهذه قراءةٌ ذاتيّةٌ لا
        سطحٌ إداريّ؛ السطحُ الإداريُّ في `dashboard/` و`work-orders/`.
        """
        params = request.query_params
        for forbidden_key in CROSS_TENANT_FROM_REQUEST_KEYS:
            if forbidden_key in params:
                return Response(
                    {
                        "detail": "تحديد الشركات غير مسموح؛ تُشتق الشركات تلقائياً من الارتباطات.",
                        "code": "cross_tenant_query_disallowed_from_request",
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
        return Response(list_employee_engaged_companies(request.user))

    @action(detail=True, methods=["get", "patch"], url_path="targets")
    def targets(self, request, pk=None):
        """مستهدفا الموظّف: قراءتُهما لصاحبهما وللمدير، وضبطُهما للمدير وحدَه.

        هذان الحقلان كانا بلا بابٍ في النظام كلِّه — لا شاشة ولا نقطة ولا `admin.py` —
        فيُضبطان من الـshell أو لا يُضبطان. ومعنى ذلك أنّ مقامَ درجةِ كلّ موظّفٍ حقيقيٍّ
        صفرٌ، وأنّ حارسَ طاقة الإسناد مُطفأٌ للجميع.

        والضبطُ للمدير وحدَه: الموظّفُ الذي يخفض مقامَه يرفع درجتَه، ودرجتُه مالٌ في
        المحفظة. أمّا القراءةُ فمشروعةٌ لصاحبها — `get_queryset` يضيّق غيرَ المدير على
        صفّه، فلا يقرأ أحدٌ مستهدفَ غيره.

        و`GET` يُرفق للمدير وحدَه ثلاثةَ مقاديرَ مقترحةٍ **مشتقّةٍ من إنتاجٍ وقع
        فعلاً** (أشهرُ الموظّف المكتملة، أو توزيعُ زملائه إن كان جديداً) — لا
        ثوابتَ مخترَعة؛ وتصل الموظّفَ نفسَه `null` لأنّ بديلَ الزملاء أرقامُ غيره.
        """
        employee = self.get_object()
        is_manager = IsPlatformOperationsManager().has_permission(request, self)
        if request.method.upper() == "PATCH":
            if not is_manager:
                return Response(
                    {"detail": "ضبطُ المستهدفات لمدير العمليات وحده.", "code": "manager_only"},
                    status=status.HTTP_403_FORBIDDEN,
                )
            try:
                employee = set_employee_targets(
                    employee=employee,
                    capacity_target=request.data.get("capacity_target"),
                    monthly_units_target=request.data.get("monthly_units_target"),
                    actor=request.user,
                )
            except PlatformOpsError as exc:
                return _service_error(exc)

        return Response(
            {
                "employee_id": employee.pk,
                "employee_name": employee.user.username if employee.user else "",
                # **`str` لا `Decimal` خامّاً**: هذه حمولةٌ مكتوبةٌ باليد لا تمرّ
                # بمُسلسِل، ومُرمِّزُ DRF يحوّل `Decimal` إلى `float` — فيصل الواجهةَ
                # `0.0` لا `"0.00"`، و`String.trim()` عليه يرمي في المتصفّح.
                "capacity_target": str(employee.capacity_target),
                "monthly_units_target": str(employee.monthly_units_target),
                # **المقاديرُ للمدير وحدَه**: بديلُ الزملاء يشتقّها من إنتاج زملاءِ
                # الموظّف، و§١٠ تمنع أرقامَ غيره عنه. فتصل الموظّفَ `null` لا رقماً.
                "monthly_units_suggestion": suggest_monthly_units_targets(employee) if is_manager else None,
            },
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=["patch"], url_path="profile-card")
    def profile_card(self, request, pk=None):
        """بطاقةُ الموظّف الشخصيّة: صورتُه وهاتفُه ومسمّاه الوظيفيّ (211-Q).

        `get_queryset` يضيّق غيرَ المدير على صفّه وحدَه — فموظّفٌ يحاول بطاقةَ
        زميله يصطدم بـ404 قبل أن يصل هذا الفعل أصلاً. أمّا `job_title` فيُرفض
        403 من الخدمة حتى لصاحب الصفّ نفسِه إن لم يكن مديراً: المسمّى تعيينُ
        صاحب العمل لا بياناتٌ شخصيّة.
        """
        employee = self.get_object()
        is_manager = IsPlatformOperationsManager().has_permission(request, self)
        try:
            employee = set_employee_profile_card(
                employee=employee,
                photo_url=request.data.get("photo_url"),
                phone=request.data.get("phone"),
                job_title=request.data.get("job_title"),
                is_manager=is_manager,
                actor=request.user,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(PlatformEmployeeSerializer(employee).data, status=status.HTTP_200_OK)

    @action(
        detail=True, methods=["post"], url_path="photo",
        parser_classes=[MultiPartParser, FormParser], throttle_classes=[MediaUploadThrottle],
    )
    def photo(self, request, pk=None):
        """رفعُ صورة الموظّف وحفظُ رابطها في الصفّ في العمليّة نفسِها (211-Q).

        `tenant=None` مقصود: صورةُ موظّفِ المنصّة ليست أصلاً لأيّ شركة، ولو مرّ
        الرفعُ بالنقطة العامّة `/api/media/upload/` لحُمِّلت شركةٌ بريئةٌ بايتاتِها
        في نشرٍ أحاديّ الشركة (`get_tenant` يحلّ تلك الشركةَ تلقائياً).
        """
        employee = self.get_object()
        is_manager = IsPlatformOperationsManager().has_permission(request, self)
        upload = request.FILES.get("file")
        if upload is None:
            return Response(
                {"detail": "حقل file مطلوب.", "code": "missing_file"}, status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            photo_url = upload_media_file(
                upload, folder="ktra_platform_employee_photos", tenant=None, uploaded_by=request.user,
            )
        except MediaUploadError as exc:
            return Response({"detail": exc.detail, "code": "upload_failed"}, status=exc.status_code)
        try:
            employee = set_employee_profile_card(
                employee=employee, photo_url=photo_url, is_manager=is_manager, actor=request.user,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response({"photo_url": employee.photo_url}, status=status.HTTP_200_OK)

    @action(detail=True, methods=["get"], url_path="performance")
    def performance(self, request, pk=None):
        """استعلام أداء الموظف عبر المقاييس الستة والمحاور الخمسة والدرجة المركبة.

        قاعدة عزل الشركات:
        - الاستعلام العابر للشركات مشروع، لكن الشركات تُشتق من الارتباطات حصراً.
        - لا يُقبل أي وسيط شركة (tenant, tenant_ids, tenants) من الطلب؛ والمحاولة الصريحة تُرفض بـ 400.
        """
        params = request.query_params
        for forbidden_key in CROSS_TENANT_FROM_REQUEST_KEYS:
            if forbidden_key in params:
                return Response(
                    {
                        "detail": "تحديد الشركات غير مسموح؛ تُشتق الشركات تلقائياً من الارتباطات.",
                        "code": "cross_tenant_query_disallowed_from_request",
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        emp = self.get_object()
        # موظف المنصة العادي لا يرى إلا أداءه فقط
        is_manager = IsPlatformOperationsManager().has_permission(request, self)
        if not is_manager and emp.user_id != request.user.id:
            return Response(
                {"detail": "غير مصرح لك باستعراض أداء موظف آخر."},
                status=status.HTTP_403_FORBIDDEN,
            )

        year, month, period_error = _resolve_period(
            params.get("year") or params.get("period_year"),
            params.get("month") or params.get("period_month"),
        )
        if period_error:
            return Response({"detail": period_error}, status=status.HTTP_400_BAD_REQUEST)

        perf_data = calculate_employee_performance(
            employee=emp,
            period_year=year,
            period_month=month,
        )
        return Response(perf_data, status=status.HTTP_200_OK)

    @action(detail=False, methods=["get"], url_path="ranking")
    def ranking(self, request):
        """ترتيب موظفي المنصة — مدير العمليات فقط."""
        if not IsPlatformOperationsManager().has_permission(request, self):
            return Response(
                {"detail": "ترتيب الموظفين متاح لمدير العمليات فقط."},
                status=status.HTTP_403_FORBIDDEN,
            )

        params = request.query_params
        year, month, period_error = _resolve_period(
            params.get("year") or params.get("period_year"),
            params.get("month") or params.get("period_month"),
        )
        if period_error:
            return Response({"detail": period_error}, status=status.HTTP_400_BAD_REQUEST)

        ranking_data = rank_employees_performance(
            period_year=year,
            period_month=month,
        )
        return Response(ranking_data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["get"], url_path="activity")
    def activity(self, request, pk=None):
        """سجل نشاط الموظف عابراً كل الشركات — للمدير أو الموظف نفسه."""
        params = request.query_params
        for forbidden_key in CROSS_TENANT_FROM_REQUEST_KEYS:
            if forbidden_key in params:
                return Response(
                    {
                        "detail": "تحديد الشركات غير مسموح؛ تُشتق الشركات تلقائياً من الارتباطات.",
                        "code": "cross_tenant_query_disallowed_from_request",
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        emp = self.get_object()
        is_manager = IsPlatformOperationsManager().has_permission(request, self)
        if not is_manager and emp.user_id != request.user.id:
            return Response(
                {"detail": "غير مصرح لك باستعراض سجل نشاط موظف آخر."},
                status=status.HTTP_403_FORBIDDEN,
            )

        # **بسقفٍ صريح**: القائمةُ كانت تُسلسِل كلَّ صفوف الموظّف بلا حدّ، والصفحةُ
        # غيرُ مصفَّحةٍ افتراضياً (`OptionalPageNumberPagination` اختياريّة). موظّفٌ
        # بعامٍ من العمل يعني آلافَ الصفوف في استجابةٍ واحدة. والسقفُ نفسُه المعمولُ
        # به في تبويب نشاط `employee_ops`.
        logs = PlatformActivityLog.objects.filter(employee=emp).order_by(
            "-created_at"
        )[:PLATFORM_ACTIVITY_PAGE_CAP]
        serializer = PlatformActivityLogSerializer(logs, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["get"], url_path="pilot-performance")
    def pilot_performance(self, request, pk=None):
        """تفصيل محاور الـpilot الأربعة (40/30/20/10) — «كيف يُحسب تقييمي؟» (210-D، §٥).

        نفس قاعدة عزل `performance` أعلاه بالضبط: مدير العمليات أو الموظف نفسه.
        """
        params = request.query_params
        for forbidden_key in CROSS_TENANT_FROM_REQUEST_KEYS:
            if forbidden_key in params:
                return Response(
                    {
                        "detail": "تحديد الشركات غير مسموح؛ تُشتق الشركات تلقائياً من الارتباطات.",
                        "code": "cross_tenant_query_disallowed_from_request",
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        emp = self.get_object()
        is_manager = IsPlatformOperationsManager().has_permission(request, self)
        if not is_manager and emp.user_id != request.user.id:
            return Response(
                {"detail": "غير مصرح لك باستعراض تقييم موظف آخر."}, status=status.HTTP_403_FORBIDDEN,
            )

        now = timezone.now()
        year, month, period_error = _resolve_period(
            params.get("year") or params.get("period_year") or now.year,
            params.get("month") or params.get("period_month") or now.month,
        )
        if period_error:
            return Response({"detail": period_error}, status=status.HTTP_400_BAD_REQUEST)

        perf_data = calculate_employee_pilot_performance(employee=emp, period_year=year, period_month=month)
        return Response(perf_data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["get"], url_path="wallet")
    def wallet(self, request, pk=None):
        """محفظة الموظف الشهرية: مؤكَّد/معلَّق مع فتح مصدر كلّ سطر (210-D، §٧، §٨)."""
        emp = self.get_object()
        is_manager = IsPlatformOperationsManager().has_permission(request, self)
        if not is_manager and emp.user_id != request.user.id:
            return Response(
                {"detail": "غير مصرح لك باستعراض محفظة موظف آخر."}, status=status.HTTP_403_FORBIDDEN,
            )
        now = timezone.now()
        params = request.query_params
        # المحفظةُ تقرأ سطوراً مالية مشتقّةً من ارتباطات الموظّف بالشركات، فتلزمها
        # قاعدةُ العزل نفسُها التي تحرس `performance`: الشركاتُ تُشتق من الارتباطات
        # حصراً، ووسيطُ شركةٍ صريحٌ من الطلب يُرفض بـ400 لا يُتجاهل بصمت.
        for forbidden_key in CROSS_TENANT_FROM_REQUEST_KEYS:
            if forbidden_key in params:
                return Response(
                    {
                        "detail": "تحديد الشركات غير مسموح؛ تُشتق الشركات تلقائياً من الارتباطات.",
                        "code": "cross_tenant_query_disallowed_from_request",
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
        year, month, period_error = _resolve_period(
            params.get("year") or params.get("period_year") or now.year,
            params.get("month") or params.get("period_month") or now.month,
        )
        if period_error:
            return Response({"detail": period_error}, status=status.HTTP_400_BAD_REQUEST)

        summary = get_employee_wallet_summary(employee=emp, period_year=year, period_month=month)
        return Response({
            "employee_id": summary["employee_id"],
            "period_year": summary["period_year"],
            "period_month": summary["period_month"],
            "totals": {
                "confirmed": str(summary["totals"]["confirmed"]),
                "pending": str(summary["totals"]["pending"]),
            },
            "salary_lines": EmployeeSalaryLineSerializer(summary["salary_lines"], many=True).data,
            "commission_lines": AcquisitionCommissionLineSerializer(summary["commission_lines"], many=True).data,
        }, status=status.HTTP_200_OK)

    @action(detail=True, methods=["get"], url_path="pay-terms")
    def pay_terms(self, request, pk=None):
        """الراتبُ الذي يُصرف للموظّف والقاعدةُ التي يُحتسب بها (#214-ج).

        **حارسٌ واحدٌ لا نسختان**: نفسُ شرطِ `wallet` و`performance` حرفاً —
        المديرُ يرى أيَّ موظّف، والموظّفُ يرى نفسَه وحدَه. و`get_queryset` تحصر
        غيرَ المدير في صفّه أصلاً، وهذا الشرطُ حزامٌ فوق الحمّالة: لو وُسّعت
        تلك يوماً لغرضٍ آخر، لا يصير راتبُ الناس مكشوفاً بأثرٍ جانبيّ.
        """
        emp = self.get_object()
        is_manager = IsPlatformOperationsManager().has_permission(request, self)
        if not is_manager and emp.user_id != request.user.id:
            return Response(
                {"detail": "غير مصرح لك باستعراض راتب موظف آخر."}, status=status.HTTP_403_FORBIDDEN,
            )
        terms = get_employee_pay_terms(employee=emp)
        return Response({
            "employee_id": terms["employee_id"],
            "source": terms["source"],
            "policy_version": terms["policy_version"],
            # نصّاً لا `Decimal`: تعريبُ جانغو يقلب النقطةَ العشريّةَ فاصلةً في
            # التصيير، وهي نفسُ العلّة التي عولجت في `docshare` — والواجهةُ
            # تُنسّق بـ`formatNumber` فتحتاج رقماً نظيفاً لا مُعرَّباً.
            "base_salary": str(terms["base_salary"]),
            "daily_hours": str(terms["daily_hours"]),
            "weekly_days": terms["weekly_days"],
            "acquisition_commission_amount": str(terms["acquisition_commission_amount"]),
            "acquisition_commission_months": terms["acquisition_commission_months"],
            "accrual_day_of_month": terms["accrual_day_of_month"],
            # شرحُ المدير للأرقام أعلاه — بلاغُ المالك: «الراتب لازم عليه شرح
            # لأنو ممكن الأساسي قليل ويكون عمولات عالتسويق، مو رقم وخلص».
            "pay_terms_note": terms["pay_terms_note"],
        }, status=status.HTTP_200_OK)


#: ترويسةُ الارتباط تُقبل بمجموعة أحرف قصيرة وآمنة، وإلا وُلّد `uuid4` بدلاً منها.
_CORRELATION_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _resolve_correlation_id(request) -> str:
    supplied = request.headers.get("X-Correlation-ID", "")
    if supplied and _CORRELATION_ID_PATTERN.match(supplied):
        return supplied
    return str(uuid.uuid4())


class ServiceSubscriptionViewSet(viewsets.ReadOnlyModelViewSet):
    """قراءة اشتراكات الخدمة وأفعال دورة حياتها — مدير العمليات فقط."""

    permission_classes = [IsPlatformOperationsManager]
    serializer_class = ServiceSubscriptionSerializer
    queryset = ServiceSubscription.objects.select_related("tenant", "billing_customer").all().order_by("-created_at")

    def get_queryset(self):
        active_engagements = (
            Engagement.objects.filter(
                tenant_id=OuterRef("tenant_id"),
                status=Engagement.Status.ACTIVE,
            )
            .order_by()
            .values("tenant_id")
            .annotate(total=Count("pk"))
            .values("total")
        )
        qs = super().get_queryset().annotate(
            active_engagements_count=Coalesce(
                Subquery(active_engagements, output_field=IntegerField()),
                Value(0),
            )
        )
        # `company` تضييق مشروع (نمط `SubscriptionBillingRecordViewSet`) — بطاقة
        # الشركة تجلب اشتراكها الواحد بلا سحب كل الاشتراكات إلى المتصفح.
        company_id = self.request.query_params.get("company")
        if company_id:
            try:
                qs = qs.filter(tenant_id=int(company_id))
            except (TypeError, ValueError):
                raise ValidationError({"company": ["يجب أن يكون معرّف الشركة رقماً صحيحاً."]})
        status_param = self.request.query_params.get("status")
        if status_param:
            # حالةٌ مجهولة كانت تعيد 200 فارغةً فتُقرأ «لا اشتراكات» — تُرفض كما يُرفض
            # معرّفُ شركةٍ غيرُ رقميّ، لأن الصمتَ هنا يكذب.
            if status_param not in ServiceSubscription.Status.values:
                raise ValidationError({"status": ["حالة اشتراك غير معروفة."]})
            qs = qs.filter(status=status_param)
        return qs

    def _response(self, subscription, response_status=status.HTTP_200_OK):
        return Response(self.get_serializer(subscription).data, status=response_status)

    @action(detail=False, methods=["post"], url_path="start-trial")
    def start_trial(self, request):
        payload = StartServiceTrialSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            tenant = Tenant.objects.get(pk=payload.validated_data["tenant"])
        except Tenant.DoesNotExist:
            return Response({"tenant": ["الشركة غير موجودة."]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            subscription = start_service_trial(
                tenant=tenant,
                plan=payload.validated_data.get("plan"),
                actor=request.user,
                correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return self._response(subscription, status.HTTP_201_CREATED)

    @action(detail=False, methods=["post"], url_path="activate-paid")
    def activate_paid_new(self, request):
        activation = ActivatePaidNewSubscriptionSerializer(data=request.data)
        activation.is_valid(raise_exception=True)
        try:
            tenant = Tenant.objects.get(pk=activation.validated_data["tenant"])
        except Tenant.DoesNotExist:
            return Response({"tenant": ["الشركة غير موجودة."]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            subscription = activate_paid_subscription(
                tenant=tenant,
                billing_customer=activation.validated_data["billing_customer"],
                plan=activation.validated_data.get("plan"),
                actor=request.user,
                correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return self._response(subscription, status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="activate-paid")
    def activate_paid_existing(self, request, pk=None):
        subscription = self.get_object()
        payload = ActivatePaidSubscriptionSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            subscription = activate_paid_subscription(
                tenant=subscription.tenant,
                billing_customer=payload.validated_data.get("billing_customer"),
                plan=payload.validated_data.get("plan"),
                actor=request.user,
                correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return self._response(subscription)

    @action(detail=True, methods=["post"], url_path="suspend")
    def suspend(self, request, pk=None):
        payload = SubscriptionReasonSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            subscription = suspend_service_subscription(
                subscription=self.get_object(),
                reason=payload.validated_data["reason"],
                actor=request.user,
                correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return self._response(subscription)

    @action(detail=True, methods=["post"], url_path="resume")
    def resume(self, request, pk=None):
        try:
            subscription = resume_service_subscription(
                subscription=self.get_object(), actor=request.user,
                correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return self._response(subscription)

    @action(detail=True, methods=["post"], url_path="cancel")
    def cancel(self, request, pk=None):
        payload = ServiceSubscriptionCancelSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            subscription = schedule_service_subscription_cancellation(
                subscription=self.get_object(),
                reason=payload.validated_data["reason"],
                immediate=payload.validated_data["immediate"],
                actor=request.user,
                correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return self._response(subscription)

    @action(detail=True, methods=["post"], url_path="withdraw-cancellation")
    def withdraw_cancellation(self, request, pk=None):
        try:
            subscription = withdraw_scheduled_service_cancellation(
                subscription=self.get_object(), actor=request.user,
                correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return self._response(subscription)

    @action(detail=True, methods=["post"], url_path="update-settings")
    def update_settings(self, request, pk=None):
        subscription = self.get_object()
        payload = ServiceSubscriptionSettingsSerializer(data=request.data, partial=True)
        payload.is_valid(raise_exception=True)
        try:
            subscription = update_subscription_commercial_settings(
                subscription=subscription,
                actor=request.user,
                correlation_id=_resolve_correlation_id(request),
                **payload.validated_data,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return self._response(subscription)

    @action(detail=True, methods=["get"], url_path="events")
    def events(self, request, pk=None):
        subscription = self.get_object()
        events = ServiceSubscriptionEvent.objects.select_related("actor").filter(subscription=subscription)
        return Response(ServiceSubscriptionEventSerializer(events, many=True).data)

    @action(detail=False, methods=["get"], url_path="billing-customers")
    def billing_customers(self, request):
        query = request.query_params.get("q", "")
        subscription_id = request.query_params.get("subscription")
        if subscription_id:
            try:
                subscription_id = int(subscription_id)
            except (TypeError, ValueError):
                raise ValidationError({"subscription": ["يجب أن يكون معرّف الاشتراك رقماً صحيحاً."]})
        # `plan`: نطاقُ الخطة الذي سيتحقّق منه الحفظ — بدونه يعرض المنتقي عملاء شركة
        # فوترةٍ أخرى ثم يرفضهم التفعيل بـ`billing_customer_wrong_platform_tenant`.
        customers = search_platform_billing_customers(
            query=query,
            subscription=subscription_id,
            plan=request.query_params.get("plan", ""),
        )
        return Response([
            {"id": customer.pk, "name": customer.name, "phone": customer.phone, "email": customer.email}
            for customer in customers
        ])


class SubscriptionPolicyViewSet(viewsets.ReadOnlyModelViewSet):
    """سجل سياسات افتراضيات الاشتراك وأفعال المسودة/الاستنساخ/المعاينة/التفعيل."""

    permission_classes = [IsPlatformOperationsManager]
    serializer_class = SubscriptionPolicySerializer
    queryset = ServiceSubscriptionPolicy.objects.select_related(
        "billing_tenant", "created_by", "activated_by", "fixed_fee_product", "overage_product",
    ).all().order_by("-version")

    @action(detail=False, methods=["post"], url_path="draft")
    def create_draft(self, request):
        payload = SubscriptionPolicyDraftSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        if "billing_tenant" not in payload.validated_data:
            return Response(
                {"billing_tenant": ["هذا الحقل مطلوب لإنشاء سياسة الاشتراك."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            policy = create_subscription_policy_draft(
                actor=request.user, correlation_id=_resolve_correlation_id(request), **payload.validated_data,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(policy).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="update-draft")
    def update_draft(self, request, pk=None):
        payload = SubscriptionPolicyDraftSerializer(data=request.data, partial=True)
        payload.is_valid(raise_exception=True)
        try:
            policy = update_subscription_policy_draft(
                policy=self.get_object(), actor=request.user,
                correlation_id=_resolve_correlation_id(request), **payload.validated_data
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(policy).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="clone")
    def clone(self, request, pk=None):
        try:
            policy = clone_subscription_policy_to_draft(
                policy=self.get_object(), actor=request.user, correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(policy).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="preview")
    def preview(self, request, pk=None):
        try:
            impact = preview_subscription_policy(policy=self.get_object())
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response({
            "draft": self.get_serializer(impact["draft"]).data,
            "active": self.get_serializer(impact["active"]).data if impact["active"] else None,
            "diff": impact["diff"],
            "note": impact["note"],
        })

    @action(detail=True, methods=["get"], url_path="billing-products")
    def billing_products(self, request, pk=None):
        """أصناف خدمية في شركة فوترة هذه النسخة وحدها — لمنتقي صنفَي الفوترة في المسودة."""
        products = search_policy_billing_products(policy=self.get_object(), query=request.query_params.get("q", ""))
        return Response([
            {"id": product.pk, "sku": product.sku, "name": product.name_ar or product.sku}
            for product in products
        ])

    @action(detail=True, methods=["post"], url_path="activate")
    def activate(self, request, pk=None):
        payload = ActivateSubscriptionPolicySerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            policy = activate_subscription_policy(
                policy=self.get_object(), actor=request.user,
                change_reason=payload.validated_data["change_reason"],
                effective_from=payload.validated_data.get("effective_from"),
                correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(policy).data, status=status.HTTP_200_OK)


class SubscriptionBillingRecordViewSet(viewsets.ReadOnlyModelViewSet):
    """سجلُّ ما فُوتر فعلاً — قراءةٌ لمدير العمليات وحدَه.

    **قراءةٌ لا كتابة**: الفواتيرُ تُصدَر بأمر الإدارة `bill_service_subscriptions`
    وحدَه (المواصفة: «التوليدُ أمرُ إدارةٍ idempotent — لا توليدٌ كسولٌ عند فتح
    شاشة»)، وهذه النقطةُ نافذةٌ على الناتج لا بابٌ ثانٍ لإنتاجه.
    """

    permission_classes = [IsPlatformOperationsManager]
    serializer_class = SubscriptionBillingRecordSerializer
    queryset = (
        SubscriptionBillingRecord.objects.select_related("invoice", "subscription__tenant")
        .all()
        .order_by("-period_end", "-id")
    )

    def get_queryset(self):
        qs = super().get_queryset()
        subscription_id = self.request.query_params.get("subscription")
        if subscription_id:
            qs = qs.filter(subscription_id=subscription_id)
        # `company` لا `tenant`: عميلُ الواجهة يُسقط مفاتيحَ `tenant*` من كلّ نداءٍ
        # لهذه الوحدة عمداً (`buildCleanQueryString`)، فمرشِّحٌ باسمها لا يصل أبداً.
        # والتسميةُ نفسُها سابقةُ التنقيب في لوحة القيادة.
        company_id = self.request.query_params.get("company")
        if company_id:
            qs = qs.filter(subscription__tenant_id=company_id)
        return qs


class ChampionsBoardView(APIView):
    """لوحةُ KTRA Champions لشهرٍ واحد (§١٠).

    **جمهورُها موظّفو المنصّة المسجَّلون** لا السوبر أدمن وحدَه — وهذا نصُّ §١٠:
    «الجمهور الافتراضي موظفو المنصة المسجلون». ولا معاملَ موظّفٍ ولا شركةٍ: اللوحةُ
    شهريّةٌ للفريق كلِّه، والشهرُ وحدَه ما يُختار.

    ولا شيءَ فيها من المحظور: لا رواتب، ولا قيمَ عمولات (الاكتسابُ عددٌ لا مبلغ)،
    ولا أسماءَ عملاء، ولا ترتيبَ للأسوأ (قِمّةٌ فقط)، ولا دخولَ لمن دون حدّ العينة.
    """

    permission_classes = [IsPlatformOperationsStaff | IsPlatformOperationsManager]

    def get(self, request):
        now = timezone.now()
        try:
            year = int(request.query_params.get("year") or now.year)
            month = int(request.query_params.get("month") or now.month)
        except (TypeError, ValueError):
            return Response(
                {"detail": "السنة والشهر يجب أن يكونا رقمين.", "code": "invalid_period"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not 1 <= month <= 12:
            return Response(
                {"detail": "الشهر بين 1 و12.", "code": "invalid_period"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(build_champions_board(period_year=year, period_month=month))


class PlatformPresenceHeartbeatView(APIView):
    """نبضةُ حضورِ الموظّف على المنصّة (#212 212-D).

    **الموظّفُ ينبض عن نفسِه فقط**: لا معامِلَ `employee` في هذه النقطة إطلاقاً،
    فلا يستطيع أحدٌ أن يُثبت حضوراً لغيره — والصفُّ مُشتقٌّ من `request.user`.

    والمديرُ ينبض أيضاً إن كان له صفُّ موظّفٍ: هو يعمل على المنصّة كذلك. ومن لا
    صفَّ له (سوبر أدمن بلا ملفِّ موظّف) يأخذ 200 بلا تسجيل — النبضةُ ليست فعلاً
    يفشل، والواجهةُ تنبض كلَّ دقيقةٍ فلا تُحوَّل إلى تيّارٍ من 403 في السجلّ.
    """

    permission_classes = [IsPlatformOperationsStaff | IsPlatformOperationsManager]

    def post(self, request):
        employee = PlatformEmployee.objects.filter(user=request.user).first()
        if employee is None:
            return Response({"recorded": False, "reason": "not_a_platform_employee"})
        row = record_presence_heartbeat(employee=employee)
        return Response({
            "recorded": True,
            "date": row.date.isoformat(),
            "active_seconds": row.active_seconds,
            "active_hours": float(row.active_hours),
        })


class PlatformPresenceLogView(APIView):
    """سجلُّ الحضورِ اليوميّ وأثرُه في التقييم.

    بلا معامِلٍ = صفوفُ الطالبِ نفسِه. وبمعامِل `employee` = صفوفُ موظّفٍ آخر،
    **للمدير وحدَه** — فسجلُّ ساعاتِ زميلٍ ليس من شأن زميله، وهو بعينه ما تمنعه
    §١٠ عن لوحة الموظفين.

    والمعامِلُ يُقرأ من الطلب، فلذلك يُفحَص التصعيدُ هنا صراحةً لا في الحارس
    العامّ: صلاحيّةُ الموظّفِ تكفي لفتح النقطة، ولا تكفي لتسميةِ موظّفٍ غيره.
    """

    permission_classes = [IsPlatformOperationsStaff | IsPlatformOperationsManager]

    def get(self, request):
        is_manager = IsPlatformOperationsManager().has_permission(request, self)
        requested = request.query_params.get("employee")
        if requested and not is_manager:
            return Response(
                {"detail": "لا صلاحيةَ لك لسجلّ حضور موظّفٍ آخر.", "code": "not_a_manager"},
                status=status.HTTP_403_FORBIDDEN,
            )
        if requested:
            employee = PlatformEmployee.objects.filter(pk=requested).first()
            if employee is None:
                return Response(
                    {"detail": "موظف العمليات غير موجود.", "code": "employee_not_found"},
                    status=status.HTTP_404_NOT_FOUND,
                )
        else:
            employee = PlatformEmployee.objects.filter(user=request.user).first()
            if employee is None:
                return Response(
                    {"detail": "لا ملفَّ موظّف منصّةٍ مرتبطٌ بحسابك.", "code": "not_a_platform_employee"},
                    status=status.HTTP_403_FORBIDDEN,
                )

        now = timezone.now()
        year, month, period_error = _resolve_period(
            request.query_params.get("year") or now.year,
            request.query_params.get("month") or now.month,
        )
        if period_error:
            return Response({"detail": period_error}, status=status.HTTP_400_BAD_REQUEST)

        # **الأرقامُ من حاسبةِ التقييم نفسِها لا من حسابٍ ثانٍ هنا.** ونداءُ
        # `presence_discipline_factor` مباشرةً كان يكسر شيئين: العتبةُ والسقفُ
        # يعودان إلى افتراضِ الدالّة فتقول الشاشةُ «المطلوب ٣ ساعات» والسياسةُ
        # النشطةُ تقول أربعاً — قاعدةٌ لم يُحاسَب بها؛ و`score_before/after`
        # لا يوجدان في تلك الدالّة أصلاً، فكان سطرُ «قبل ← بعد» في اللوحة فرعاً
        # ميّتاً لا يُصيَّر أبداً، أي أنّ «وبالتقييم يكون واضح» غيرُ مُسلَّم.
        perf = calculate_employee_pilot_performance(
            employee=employee, period_year=year, period_month=month,
        )
        detail = perf["presence"]
        today = timezone.localdate(now)
        today_row = PlatformPresenceDay.objects.filter(employee=employee, date=today).first()
        return Response({
            "employee_id": employee.pk,
            "period_year": year,
            "period_month": month,
            "today": {
                "date": today.isoformat(),
                "active_seconds": today_row.active_seconds if today_row else 0,
                "active_hours": float(today_row.active_hours) if today_row else 0.0,
            },
            **detail,
        })


class CustomerProfitabilityView(APIView):
    """ربحيّةُ العميل ومطابقةُ الخطة لشهرٍ واحد (§٩).

    **جمهورُها مديرُ العمليات وحدَه**: الصفُّ يحمل إيرادَ الشركة وتكلفتَها البشريّةَ
    المشتقّةَ من رواتب الموظفين، وهي بالضبط ما تمنعه §١٠ عن لوحة الموظفين. فلا
    `IsPlatformOperationsStaff` هنا.

    **و`GET` وحدَها**: «الاقتراح لا ينفذ نفسه ولا يغير سعراً أو اشتراكاً دون تأكيد
    السوبر أدمن» — فلا فعلَ يُشتَقُّ من هذه النقطة، والترقيةُ تبقى قراراً يدوياً
    عبر مسار الاشتراك القائم.
    """

    permission_classes = [IsPlatformOperationsManager]

    def get(self, request):
        now = timezone.now()
        try:
            year = int(request.query_params.get("year") or now.year)
            month = int(request.query_params.get("month") or now.month)
        except (TypeError, ValueError):
            return Response(
                {"detail": "السنة والشهر يجب أن يكونا رقمين.", "code": "invalid_period"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not 1 <= month <= 12:
            return Response(
                {"detail": "الشهر بين 1 و12.", "code": "invalid_period"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        raw_expenses = request.query_params.get("allocated_expenses")
        try:
            expenses = Decimal(str(raw_expenses)) if raw_expenses not in (None, "") else Decimal("0")
        except (InvalidOperation, ValueError):
            return Response(
                {"detail": "النفقات المخصّصة يجب أن تكون رقماً.", "code": "invalid_allocated_expenses"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if expenses < 0:
            return Response(
                {"detail": "النفقات المخصّصة لا تكون سالبة.", "code": "invalid_allocated_expenses"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        rows = compute_customer_profitability(
            period_year=year, period_month=month, allocated_expenses_per_tenant=expenses,
        )
        return Response({
            "period_year": year,
            "period_month": month,
            "allocated_expenses_per_tenant": float(expenses),
            "rows": rows,
        })



class PerformanceReviewRequestViewSet(viewsets.ReadOnlyModelViewSet):
    """اعتراضاتُ الموظفين على نتائجهم (القصة ٤٤).

    **النطاقُ يفرّق بين جمهورين تحت حارسٍ واحد**: مديرُ العمليات يرى كلَّ
    الاعتراضات (هو من يردّ عليها)، والموظّفُ يرى اعتراضاتِه هو وحدَه — كما في
    `PlatformEmployeeViewSet`. ولا معاملَ موظّفٍ من الطلب لغير المدير: لو قُبل
    لقرأ موظّفٌ اعتراضَ زميلِه وسببَه.
    """

    permission_classes = [IsPlatformOperationsStaff | IsPlatformOperationsManager]
    serializer_class = PerformanceReviewRequestSerializer
    queryset = (
        PerformanceReviewRequest.objects.select_related("employee__user", "resolved_by")
        .all()
        .order_by("-created_at")
    )

    def get_queryset(self):
        qs = super().get_queryset()
        if IsPlatformOperationsManager().has_permission(self.request, self):
            employee_id = self.request.query_params.get("employee")
            return qs.filter(employee_id=employee_id) if employee_id else qs
        return qs.filter(employee__user=self.request.user)

    @action(detail=False, methods=["post"], url_path="open")
    def open_request(self, request):
        """فتحُ اعتراضٍ — الموظّفُ على نتيجته هو، لا على نتيجةِ غيره."""
        employee = PlatformEmployee.objects.filter(user=request.user).first()
        if employee is None:
            return Response(
                {"detail": "لا ملفَّ موظّف منصّةٍ مرتبطٌ بحسابك.", "code": "not_a_platform_employee"},
                status=status.HTTP_403_FORBIDDEN,
            )
        payload = OpenPerformanceReviewSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            created = request_performance_review(
                employee=employee,
                period_year=payload.validated_data["period_year"],
                period_month=payload.validated_data["period_month"],
                axis=payload.validated_data.get("axis", ""),
                reason=payload.validated_data["reason"],
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(created).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="resolve")
    def resolve(self, request, pk=None):
        """ردُّ مدير العمليات — قبولاً أو رفضاً، بردٍّ مكتوبٍ في الحالتين."""
        if not IsPlatformOperationsManager().has_permission(request, self):
            return Response(
                {"detail": "الردُّ على الاعتراضات لمدير العمليات وحده.", "code": "manager_only"},
                status=status.HTTP_403_FORBIDDEN,
            )
        payload = ResolvePerformanceReviewSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            updated = resolve_performance_review(
                review_request=self.get_object(),
                accepted=payload.validated_data["accepted"],
                resolution_note=payload.validated_data["resolution_note"],
                actor=request.user,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(updated).data)

    @action(detail=True, methods=["post"], url_path="recapture")
    def recapture(self, request, pk=None):
        """إعادةُ التقاط لقطة الشهر بعد قبول الاعتراض — الخطوةُ الثانيةُ من القبول.

        الردُّ بالقبول لا يمسّ الدرجة (وهذا مقصود: وإلاّ صار الاعتراضُ باباً خلفيّاً
        يرفع به الموظّفُ درجتَه). فالتصحيحُ يقع عند المصدر — رابطُ مستندٍ يُعاد
        تقييمُه، أو حدثُ استخدامٍ يُعكس، أو تصنيفُ رفضٍ يُصحَّح — ثمّ تُطلب هذه
        النقطةُ فتُعاد اللقطة على البيانات المصحَّحة.

        ولها مبرّرٌ مسجَّلٌ لا رتبةٌ وحدَها: طلبٌ **مقبولٌ** على الشهر نفسِه شرطُ
        قبولها، وإلاّ 400 بـ`review_request_not_accepted`.
        """
        if not IsPlatformOperationsManager().has_permission(request, self):
            return Response(
                {"detail": "إعادةُ اللقطة لمدير العمليات وحده.", "code": "manager_only"},
                status=status.HTTP_403_FORBIDDEN,
            )
        try:
            snapshot = recapture_performance_after_accepted_review(
                review_request=self.get_object(), actor=request.user,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        # **المُسلسِلُ القائمُ لا حمولةٌ مكتوبةٌ باليد**: فعلا `open`/`resolve` المجاوران
        # يمرّان بمُسلسِلهما، وحمولةٌ يدويّةٌ هنا تُعيد كتابةَ حقولٍ يُصدّرها
        # `PerformanceSnapshotSerializer` سلفاً — ثمّ تنحرف عنه في نوعِ `composite_score`
        # (`Decimal` يُصيَّر رقماً لا نصّاً) بلا ما يُمسكها.
        return Response(PerformanceSnapshotSerializer(snapshot).data, status=status.HTTP_200_OK)


class IntegrationKeyViewSet(viewsets.ReadOnlyModelViewSet):
    """مفاتيحُ قنوات الاستقبال — قراءةٌ للمدير، وثلاثةُ أفعالٍ تمرّ بطبقة الخدمات.

    **ولمَ أفعالٌ على viewset للقراءة؟** القاعدةُ في هذه الوحدة أنّ تغييرَ الحالة
    يمرّ بالخدمة لا بـCRUD عامّ — والأفعالُ الثلاثةُ هنا نداءاتٌ مباشرةٌ للخدمات
    نفسِها، فلا تفتح طريقاً يلتفّ عليها. **وبلا هذا الباب** لا يكون المفتاحُ
    «قابلاً للإبطال والتدوير **فوراً** عند تسرّبه» كما تطلب المواصفة، بل عبر
    `manage.py shell` وحدَه — وهذا ليس إبطالاً فوريّاً.

    والرمزُ الخامُّ يظهر **مرّةً واحدةً** في ردّ الإصدار أو التدوير، ولا يُحفَظ.
    """

    permission_classes = [IsPlatformOperationsManager]
    serializer_class = IntegrationKeySerializer
    queryset = IntegrationKey.objects.select_related("tenant").all().order_by("-created_at")

    @action(detail=False, methods=["post"], url_path="issue")
    def issue(self, request):
        """إصدارُ مفتاحٍ لقناةِ شركة. الرمزُ الخامُّ في الردّ ولن يظهر ثانيةً."""
        try:
            key, raw_token = generate_integration_key(
                tenant=request.data.get("tenant"),
                channel=str(request.data.get("channel", "")).strip(),
                name=str(request.data.get("name", "")).strip(),
            )
        except IntegrationKeyError as exc:
            return _service_error(exc)
        except Tenant.DoesNotExist:
            return Response({"detail": "الشركة غير موجودة."}, status=status.HTTP_404_NOT_FOUND)

        data = IntegrationKeySerializer(key).data
        data["raw_token"] = raw_token
        return Response(data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="rotate")
    def rotate(self, request, pk=None):
        """تدويرُ الرمز: الجديدُ يعمل والقديمُ يسقط فوراً."""
        try:
            key, raw_token = rotate_integration_key(key=self.get_object())
        except IntegrationKeyError as exc:
            return _service_error(exc)

        data = IntegrationKeySerializer(key).data
        data["raw_token"] = raw_token
        return Response(data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="revoke")
    def revoke(self, request, pk=None):
        """إبطالُ المفتاح نهائيّاً — الصفُّ يبقى لأثر المراجعة."""
        try:
            key = revoke_integration_key(
                key=self.get_object(),
                revoked_by=request.user,
                reason=str(request.data.get("reason", "")).strip(),
            )
        except IntegrationKeyError as exc:
            return _service_error(exc)

        return Response(IntegrationKeySerializer(key).data, status=status.HTTP_200_OK)


class WorkOrderViewSet(viewsets.ReadOnlyModelViewSet):
    """عرضُ أوامر العمل — قراءة فقط لموظفي ومديري عمليات المنصة.

    **وهذه النقطةُ مفلترةٌ بخلاف أختَيها أعلاه، والفرقُ مقصود**: النقطتان السابقتان
    لمدير المنصّة وحدَه (`IsPlatformOperationsManager`) فيرى كلَّ شيءٍ بحكم موقعه.
    أمّا هنا فيدخل **موظّفُ المنصّة** أيضاً، وهو ليس مالكَ منصّةٍ بل موظّفُ تشغيل:
    فلو بقي `queryset` بلا فلترٍ لرأى أوامرَ **كلِّ الشركات** لا شركاتِه — وهو تسريبٌ
    عابرٌ للشركات داخل الوحدة نفسِها.

    والشركاتُ **تُشتقّ من الارتباطات النشطة** (`Engagement`) لا من الطلب: لا يقبل
    المسارُ قائمةَ شركاتٍ حرّةً، وإلّا صار البابُ الذي أُغلق.
    """

    permission_classes = [IsPlatformOperationsStaff | IsPlatformOperationsManager]
    serializer_class = WorkOrderSerializer
    queryset = (
        WorkOrder.objects.select_related("tenant", "assignee__user", "created_by")
        .all()
        .order_by("-created_at")
    )

    def get_queryset(self):
        # 1. فحص وسائط الشركات الممنوعة من الطلب
        params = self.request.query_params
        for forbidden_key in CROSS_TENANT_FROM_REQUEST_KEYS:
            if forbidden_key in params:
                from rest_framework.exceptions import ValidationError
                raise ValidationError({
                    "detail": "تحديد الشركات غير مسموح؛ تُشتق الشركات تلقائياً من الارتباطات.",
                    "code": "cross_tenant_query_disallowed_from_request",
                })

        qs = super().get_queryset()
        user = self.request.user

        # لا تدخل أوامرَ العمل شركةٌ بلا اشتراكٍ مؤهَّل (§١) — للمدير والموظّف معاً؛
        # فالتجربةُ المنتهية تُبقي ارتباطاتِها نشطةً لكنها تخرج من هنا.
        eligible_tenant_ids = eligible_service_tenant_ids()
        if IsPlatformOperationsManager().has_permission(self.request, self):
            # مديرُ المنصّة يرى كلَّ الشركات المؤهَّلة — هو صاحبُ المنصّة لا موظّفٌ فيها.
            base_qs = qs.filter(tenant_id__in=eligible_tenant_ids)
        else:
            # وموظّفُ المنصّة يرى شركاتِ ارتباطاتِه النشطة وحدَها.
            engaged_tenant_ids = Engagement.objects.filter(
                employee__user=user,
                status=Engagement.Status.ACTIVE,
                tenant_id__in=eligible_tenant_ids,
            ).values_list("tenant_id", flat=True)
            base_qs = qs.filter(tenant_id__in=engaged_tenant_ids)

        # 2. فلاتر التنقيب (company, work_order, assignee, status, is_overdue, metric, kind)
        #
        # **تضييقٌ داخل نطاقٍ مشتقٍّ لا اختيارُ شركةٍ من الطلب**: بطاقةُ الشركة كانت
        # تنقر على رقمِها فتصل قائمةَ **كلّ** الشركات، لأنّ المسارَ يرفض `tenant*` كلَّها.
        # والرفضُ في محلّه — الشركاتُ لا تُختار من الطلب — لكنّ التنقيبَ يلزمه أن يقول
        # «هذه الشركة». فالمفتاحُ اسمُه `company` ويُطبَّق **بعد** الفلترة بالنطاق:
        # شركةٌ خارجَ ارتباطاتك تُعيد صفراً لا تسريباً، فالخاصّيّةُ الأمنيّةُ باقية.
        company_id = params.get("company")
        if company_id:
            base_qs = base_qs.filter(tenant_id=company_id)

        # ورقمُ أمرِ عملٍ بعينه: شذوذُ «تأخّرٌ حرج» ينقر على أمرٍ واحدٍ لا على قائمة.
        work_order_id = params.get("work_order")
        if work_order_id:
            base_qs = base_qs.filter(pk=work_order_id)

        assignee_id = params.get("assignee") or params.get("employee_id")
        if assignee_id:
            base_qs = base_qs.filter(assignee_id=assignee_id)

        status_param = params.get("status")
        if status_param:
            base_qs = base_qs.filter(status=status_param)

        kind_param = params.get("kind")
        if kind_param:
            base_qs = base_qs.filter(kind=kind_param)

        is_overdue = params.get("is_overdue")
        if is_overdue in ("true", "1", True):
            now = timezone.now()
            base_qs = base_qs.filter(
                deadline_at__isnull=False,
                deadline_at__lt=now,
            ).exclude(status__in=[WorkOrder.Status.CLOSED, WorkOrder.Status.CANCELLED, WorkOrder.Status.APPROVAL])

        metric = params.get("metric")
        if metric == "active":
            base_qs = base_qs.filter(status__in=[
                WorkOrder.Status.RECEIVED,
                WorkOrder.Status.SCREENING,
                WorkOrder.Status.DATA_ENTRY,
                WorkOrder.Status.REVIEW,
                WorkOrder.Status.APPROVAL,
                WorkOrder.Status.WAITING_CUSTOMER,
            ])
        elif metric == "overdue":
            now = timezone.now()
            base_qs = base_qs.filter(
                deadline_at__isnull=False,
                deadline_at__lt=now,
            ).exclude(status__in=[WorkOrder.Status.CLOSED, WorkOrder.Status.CANCELLED, WorkOrder.Status.APPROVAL])
        elif metric == "completed":
            base_qs = base_qs.filter(status__in=[WorkOrder.Status.APPROVAL, WorkOrder.Status.CLOSED])
        elif metric in ("cancelled", "rework"):
            base_qs = base_qs.filter(status=WorkOrder.Status.CANCELLED)

        return base_qs

    # --------------------------------------------------------------------
    # التذكرة 210-C: أفعالُ الكتابة — الإنشاء، الإسناد، الانتقال، المُسلَّمات
    # ومراجعتها، ربطُ المستندات، التعليقات، والأولوية.
    # --------------------------------------------------------------------

    def _require_assignee_or_manager(self, request, work_order):
        """المسؤولُ المُسنَد نفسُه أو مديرُ العمليات — لا موظّفٌ آخر."""
        if IsPlatformOperationsManager().has_permission(request, self):
            return
        user = request.user
        if work_order.assignee and work_order.assignee.user_id == user.pk:
            return
        raise PermissionDenied("هذا الإجراء متاح لمسؤول أمر العمل أو مدير العمليات فقط.")

    @action(detail=False, methods=["post"], url_path="create")
    def create_order(self, request):
        """فتحُ أمر عمل — مدير العمليات وحده (القصة ١٣)."""
        if not IsPlatformOperationsManager().has_permission(request, self):
            return Response(
                {"detail": "فتح أمر عمل متاح لمدير العمليات فقط.", "code": "manager_only"},
                status=status.HTTP_403_FORBIDDEN,
            )
        payload = CreateWorkOrderSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        data = payload.validated_data
        try:
            tenant = Tenant.objects.get(pk=data["tenant"], pk__in=eligible_service_tenant_ids())
        except Tenant.DoesNotExist:
            return Response(
                {"detail": "الشركة غير موجودة أو خدمة الإدخال غير مفعّلة لها.", "code": "subscription_not_eligible"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        assignee = None
        if data.get("assignee"):
            assignee = PlatformEmployee.objects.filter(pk=data["assignee"]).first()
            if assignee is None:
                return Response({"assignee": ["موظف المنصة غير موجود."]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            work_order = create_work_order(
                tenant=tenant,
                title=data["title"],
                description=data.get("description", ""),
                kind=data.get("kind", WorkOrder.Kind.DATA_ENTRY),
                priority=data.get("priority", WorkOrder.Priority.NORMAL),
                source=WorkOrder.Source.ADMIN,
                assignee=assignee,
                created_by=request.user,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(work_order).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["get"], url_path="queue")
    def queue(self, request):
        """طابورُ الموظّف الموحَّد عبر شركاته، مرتَّبٌ بالأولوية ثم الأجل (القصة ٣٤)."""
        rows = list_employee_work_order_queue(request.user)
        return Response(self.get_serializer(rows, many=True).data)

    @action(detail=True, methods=["post"], url_path="assign")
    def assign(self, request, pk=None):
        """إسنادُ مسؤولٍ واحد أو إعادةٌ للطابور — مدير العمليات وحده."""
        if not IsPlatformOperationsManager().has_permission(request, self):
            return Response(
                {"detail": "الإسناد متاح لمدير العمليات فقط.", "code": "manager_only"},
                status=status.HTTP_403_FORBIDDEN,
            )
        work_order = self.get_object()
        payload = AssignWorkOrderSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        assignee = None
        assignee_id = payload.validated_data.get("assignee")
        if assignee_id:
            assignee = PlatformEmployee.objects.filter(pk=assignee_id).first()
            if assignee is None:
                return Response({"assignee": ["موظف المنصة غير موجود."]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            updated = assign_work_order(work_order=work_order, assignee=assignee)
        except PlatformOpsError as exc:
            return _service_error(exc)
        actor_emp = getattr(request.user, "platform_employee", None) or PlatformEmployee.objects.filter(
            user=request.user
        ).first()
        if actor_emp:
            log_platform_activity(
                employee=actor_emp,
                tenant=updated.tenant,
                action=PlatformActivityLog.Action.WORK_ORDER_ASSIGNED,
                entity_type="work_order",
                entity_id=updated.pk,
                description=(
                    f"إسناد أمر العمل '{updated.title}' إلى {assignee.user.get_full_name()}"
                    if assignee else f"إعادة أمر العمل '{updated.title}' للطابور"
                ),
                details={"assignee_id": assignee.pk if assignee else None},
            )
        return Response(self.get_serializer(updated).data)

    @action(detail=True, methods=["post"], url_path="change-priority")
    def change_priority(self, request, pk=None):
        """تعديل أولوية أمر العمل — مدير العمليات وحده."""
        if not IsPlatformOperationsManager().has_permission(request, self):
            return Response(
                {"detail": "تعديل الأولوية متاح لمدير العمليات فقط.", "code": "manager_only"},
                status=status.HTTP_403_FORBIDDEN,
            )
        work_order = self.get_object()
        payload = ChangeWorkOrderPrioritySerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            updated = change_work_order_priority(
                work_order=work_order, priority=payload.validated_data["priority"], changed_by=request.user,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(updated).data)

    @action(detail=True, methods=["post"], url_path="transition")
    def transition(self, request, pk=None):
        """نقلُ حالة أمر العمل ضمن الحالات المسموحة وحدها (القصة ٣٥).

        Optimistic conflict handling: `expected_updated_at` اختياريّ؛ إن أُرسل
        ولم يطابق آخرَ تحديثٍ محفوظ تُردّ 409 مع النسخة الحالية بدل الكتابة فوق تغييرٍ لم يره طالبُه.
        """
        work_order = self.get_object()
        self._require_assignee_or_manager(request, work_order)
        payload = TransitionWorkOrderStatusSerializer(data=request.data)
        payload.is_valid(raise_exception=True)

        expected_updated_at = request.data.get("expected_updated_at")
        if expected_updated_at:
            from django.utils.dateparse import parse_datetime
            expected_dt = parse_datetime(str(expected_updated_at))
            if expected_dt and work_order.updated_at != expected_dt:
                return Response(
                    {
                        "detail": "تغيّرت حالة أمر العمل منذ آخر قراءة؛ أعد تحميل النسخة الحالية.",
                        "code": "conflict_stale_version",
                        "current": self.get_serializer(work_order).data,
                    },
                    status=status.HTTP_409_CONFLICT,
                )
        try:
            updated = transition_work_order_status(
                work_order=work_order, target_status=payload.validated_data["target_status"],
            )
        except WorkOrderTransitionError as exc:
            return Response(
                {
                    "detail": exc.detail,
                    "code": exc.code,
                    "allowed_next": sorted(WORK_ORDER_TRANSITIONS.get(work_order.status, set())),
                },
                status=exc.status_code,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(updated).data)

    @action(detail=True, methods=["get", "post"], url_path="comments")
    def comments(self, request, pk=None):
        work_order = self.get_object()
        if request.method == "GET":
            rows = list_work_order_comments(work_order=work_order, for_client=False)
            return Response(WorkOrderCommentSerializer(rows, many=True).data)

        self._require_assignee_or_manager(request, work_order)
        payload = AddWorkOrderCommentSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            comment = add_work_order_comment(
                work_order=work_order,
                author=request.user,
                content=payload.validated_data["content"],
                visibility=payload.validated_data["visibility"],
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(WorkOrderCommentSerializer(comment).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="link-document")
    def link_document(self, request, pk=None):
        """ربطُ مستندٍ مُدخَل بأمر العمل (القصة ٣٦)."""
        work_order = self.get_object()
        self._require_assignee_or_manager(request, work_order)
        payload = LinkWorkOrderDocumentSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        data = dict(payload.validated_data)
        # «طلبٌ جديدٌ **يعتمده السوبر أدمن**» (المواصفة §٤): إعادةُ احتساب مستندٍ
        # محتسَبٍ سلفاً ليست قراراً يمنحه الموظّفُ المنفّذ لنفسه.
        if data.get("recount_reason") and not IsPlatformOperationsManager().has_permission(request, self):
            return Response(
                {
                    "detail": "إعادةُ احتساب مستندٍ محتسَبٍ سلفاً متاحةٌ لمدير العمليات وحدَه.",
                    "code": "manager_only",
                },
                status=status.HTTP_403_FORBIDDEN,
            )
        try:
            link = link_work_order_document(
                work_order=work_order,
                linked_by=request.user,
                **data,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(WorkOrderDocumentLinkSerializer(link).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get"], url_path="document-links")
    def document_links(self, request, pk=None):
        work_order = self.get_object()
        rows = work_order.document_links.select_related("linked_by").order_by("-created_at")
        return Response(WorkOrderDocumentLinkSerializer(rows, many=True).data)

    @action(detail=True, methods=["get", "post"], url_path="deliverables")
    def deliverables(self, request, pk=None):
        work_order = self.get_object()
        if request.method == "GET":
            rows = work_order.deliverables.select_related("reviewed_by", "submitted_by").prefetch_related(
                "document_links"
            ).order_by("-created_at")
            return Response(WorkOrderDeliverableSerializer(rows, many=True).data)

        self._require_assignee_or_manager(request, work_order)
        payload = SubmitWorkOrderDeliverableSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        data = payload.validated_data
        try:
            deliverable = submit_work_order_deliverable(
                work_order=work_order,
                kind=data.get("kind", WorkOrderDeliverable.Kind.NOTE),
                content=data.get("content", ""),
                payload=data.get("payload"),
                file_url=data.get("file_url", ""),
                submitted_by=request.user,
                document_link_ids=data.get("document_link_ids") or None,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(WorkOrderDeliverableSerializer(deliverable).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path=r"deliverables/(?P<deliverable_id>\d+)/review")
    def review_deliverable(self, request, pk=None, deliverable_id=None):
        """اعتمادٌ أو ردٌّ بسببٍ مصنَّفٍ ومكتوب — مدير العمليات وحده (القصة ١٤).

        الاعتمادُ يولّد أحداث دفتر الاستخدام من روابط المستندات المُسلَّمة، ذرّياً
        مع تغيير حالة المُسلَّم.
        """
        if not IsPlatformOperationsManager().has_permission(request, self):
            return Response(
                {"detail": "مراجعة التسليم متاحة لمدير العمليات فقط.", "code": "manager_only"},
                status=status.HTTP_403_FORBIDDEN,
            )
        work_order = self.get_object()
        deliverable = WorkOrderDeliverable.objects.filter(pk=deliverable_id, work_order=work_order).first()
        if deliverable is None:
            raise Http404("المُسلَّم غير موجود لهذا الأمر.")
        if deliverable.review_status != WorkOrderDeliverable.ReviewStatus.PENDING:
            return Response(
                {
                    "detail": "هذا المُسلَّم رُوجع بالفعل؛ لا مراجعة مكررة.",
                    "code": "already_reviewed",
                    "current": WorkOrderDeliverableSerializer(deliverable).data,
                },
                status=status.HTTP_409_CONFLICT,
            )
        payload = ReviewWorkOrderDeliverableSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        data = payload.validated_data
        correlation_id = _resolve_correlation_id(request)
        try:
            if data["review_status"] == WorkOrderDeliverable.ReviewStatus.APPROVED:
                updated, events = approve_work_order_deliverable_with_usage(
                    deliverable=deliverable, reviewed_by=request.user, correlation_id=correlation_id,
                )
                return Response({
                    "deliverable": WorkOrderDeliverableSerializer(updated).data,
                    "usage_events": ServiceUsageEventSerializer(events, many=True).data,
                })
            updated = review_work_order_deliverable(
                deliverable=deliverable,
                review_status=WorkOrderDeliverable.ReviewStatus.REJECTED,
                reviewed_by=request.user,
                rejection_reason=data.get("rejection_reason", ""),
                rejection_category=data.get("rejection_category", ""),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(WorkOrderDeliverableSerializer(updated).data)


class ServiceUnitCatalogViewSet(viewsets.ReadOnlyModelViewSet):
    """كتالوج وحدات الخدمة بنسخٍ مؤرَّخة — مدير العمليات وحده (القصص ١٦-١٨)."""

    permission_classes = [IsPlatformOperationsManager]
    serializer_class = ServiceUnitCatalogSerializer
    queryset = ServiceUnitCatalog.objects.prefetch_related("entries").all()

    @action(detail=False, methods=["post"], url_path="draft")
    def draft(self, request):
        catalog = create_service_unit_catalog_draft(
            actor=request.user, correlation_id=_resolve_correlation_id(request),
        )
        return Response(self.get_serializer(catalog).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="clone")
    def clone(self, request, pk=None):
        try:
            draft = clone_service_unit_catalog_to_draft(
                catalog=self.get_object(), actor=request.user, correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(draft).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="update-entries")
    def update_entries(self, request, pk=None):
        payload = UpdateServiceUnitCatalogEntriesSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            catalog = update_service_unit_catalog_entries(
                catalog=self.get_object(),
                entries=payload.validated_data["entries"],
                actor=request.user,
                correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(catalog).data)

    @action(detail=True, methods=["post"], url_path="activate")
    def activate(self, request, pk=None):
        payload = ActivateServiceUnitCatalogSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            catalog = activate_service_unit_catalog(
                catalog=self.get_object(),
                actor=request.user,
                activation_reason=payload.validated_data["activation_reason"],
                effective_from=payload.validated_data.get("effective_from"),
                correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(catalog).data)

    @action(detail=False, methods=["get"], url_path="active")
    def active(self, request):
        catalog = get_active_service_unit_catalog()
        if catalog is None:
            return Response({"detail": "لا يوجد كتالوج وحدات خدمة نشط حالياً."}, status=status.HTTP_404_NOT_FOUND)
        return Response(self.get_serializer(catalog).data)


class ServiceUsageEventViewSet(viewsets.ReadOnlyModelViewSet):
    """دفترُ استخدامٍ غيرُ قابلٍ للمحو — مدير العمليات وحده (القصة ١٩، ٥٦)."""

    permission_classes = [IsPlatformOperationsManager]
    serializer_class = ServiceUsageEventSerializer
    queryset = ServiceUsageEvent.objects.select_related("tenant", "employee__user", "approved_by").all()

    def get_queryset(self):
        qs = super().get_queryset()
        company_id = self.request.query_params.get("company")
        if company_id:
            try:
                qs = qs.filter(tenant_id=int(company_id))
            except (TypeError, ValueError):
                raise ValidationError({"company": ["يجب أن يكون معرّف الشركة رقماً صحيحاً."]})
        work_order_id = self.request.query_params.get("work_order")
        if work_order_id:
            qs = qs.filter(work_order_id=work_order_id)
        return qs

    @action(detail=True, methods=["post"], url_path="reverse")
    def reverse(self, request, pk=None):
        payload = ReverseUsageEventSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            reversal = reverse_usage_event(
                usage_event=self.get_object(),
                reason=payload.validated_data["reason"],
                actor=request.user,
                correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(reversal).data, status=status.HTTP_201_CREATED)


class PolicyProfileViewSet(viewsets.ReadOnlyModelViewSet):
    """عرض ملفات سياسات الأداء — مدير العمليات وفريق العمليات."""

    permission_classes = [IsPlatformOperationsManager | IsPlatformOperationsStaff]
    serializer_class = PolicyProfileSerializer
    queryset = PolicyProfile.objects.all().order_by("specialty")


class PerformanceSnapshotViewSet(viewsets.ReadOnlyModelViewSet):
    """عرض اللقطات الشهرية المجمدة — قراءة فقط للموظف، والتقاط للمدير."""

    permission_classes = [IsPlatformOperationsManager | IsPlatformOperationsStaff]
    serializer_class = PerformanceSnapshotSerializer
    queryset = (
        PerformanceSnapshot.objects.select_related("employee__user", "policy_profile", "captured_by")
        .all()
        .order_by("-period_year", "-period_month")
    )

    def get_queryset(self):
        qs = super().get_queryset()
        if IsPlatformOperationsManager().has_permission(self.request, self):
            return qs
        return qs.filter(employee__user=self.request.user)

    @action(detail=False, methods=["post"], url_path="capture")
    def capture(self, request):
        """التقاط لقطة أداء شهرية (idempotent) — مدير العمليات فقط."""
        if not IsPlatformOperationsManager().has_permission(request, self):
            return Response(
                {"detail": "التقاط لقطة الأداء متاح لمدير العمليات فقط."},
                status=status.HTTP_403_FORBIDDEN,
            )

        data = request.data
        for forbidden_key in CROSS_TENANT_FROM_REQUEST_KEYS:
            if forbidden_key in data or forbidden_key in request.query_params:
                return Response(
                    {
                        "detail": "تحديد الشركات غير مسموح؛ تُشتق الشركات تلقائياً من الارتباطات.",
                        "code": "cross_tenant_query_disallowed_from_request",
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        emp_id = data.get("employee") or data.get("employee_id")
        force = bool(data.get("force_refresh", False))

        if not emp_id:
            return Response(
                {"detail": "الموظف حقل إلزامي لالتقاط اللقطة."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # سنةٌ أو شهرٌ فاسدان كانا يبلغان `datetime.date(y, 13, 1)` فيرتدّان ٥٠٠
        year, month, period_error = _resolve_period(
            data.get("period_year") or data.get("year"),
            data.get("period_month") or data.get("month"),
        )
        if period_error or year is None:
            return Response(
                {"detail": period_error or "السنة والشهر حقلان إلزاميان لالتقاط اللقطة."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            employee = PlatformEmployee.objects.get(pk=emp_id)
        except (PlatformEmployee.DoesNotExist, TypeError, ValueError):
            return Response({"detail": "موظف المنصة غير موجود."}, status=status.HTTP_404_NOT_FOUND)

        existed = PerformanceSnapshot.objects.filter(
            employee=employee, period_year=year, period_month=month
        ).exists()
        snapshot = capture_performance_snapshot(
            employee=employee,
            period_year=year,
            period_month=month,
            captured_by=request.user,
            force_refresh=force,
        )
        # ٢٠١ تعني «أُنشئ». إعادةُ لقطةٍ قائمةٍ ليست إنشاءً، والعمليّةُ idempotent.
        return Response(
            PerformanceSnapshotSerializer(snapshot).data,
            status=status.HTTP_200_OK if existed else status.HTTP_201_CREATED,
        )


# ==============================================================================
# التذكرة 210-D: سياسة تقييم الـpilot، سياسة التعويض، والمحفظة
# ==============================================================================


class PerformanceEvaluationPolicyViewSet(viewsets.ReadOnlyModelViewSet):
    """نسخ سياسة تقييم الـpilot (40/30/20/10) — مدير العمليات وحده (§٥، §٨)."""

    permission_classes = [IsPlatformOperationsManager]
    serializer_class = PerformanceEvaluationPolicySerializer
    queryset = PerformanceEvaluationPolicy.objects.all()

    @action(detail=False, methods=["post"], url_path="draft")
    def draft(self, request):
        payload = DraftPerformanceEvaluationPolicySerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            policy = create_performance_evaluation_policy_draft(
                actor=request.user, correlation_id=_resolve_correlation_id(request), **payload.validated_data,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(policy).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="clone")
    def clone(self, request, pk=None):
        try:
            draft = clone_performance_evaluation_policy_to_draft(
                policy=self.get_object(), actor=request.user, correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(draft).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="update-draft")
    def update_draft(self, request, pk=None):
        payload = DraftPerformanceEvaluationPolicySerializer(data=request.data, partial=True)
        payload.is_valid(raise_exception=True)
        try:
            policy = update_performance_evaluation_policy_draft(
                policy=self.get_object(), actor=request.user, correlation_id=_resolve_correlation_id(request),
                **payload.validated_data,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(policy).data)

    @action(detail=True, methods=["post"], url_path="preview")
    def preview(self, request, pk=None):
        try:
            result = preview_performance_evaluation_policy(policy=self.get_object())
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response({
            "draft": self.get_serializer(result["draft"]).data,
            "active": self.get_serializer(result["active"]).data if result["active"] else None,
            "diff": result["diff"],
            "note": result["note"],
        })

    @action(detail=True, methods=["post"], url_path="activate")
    def activate(self, request, pk=None):
        payload = ActivatePolicySerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            policy = activate_performance_evaluation_policy(
                policy=self.get_object(), actor=request.user,
                activation_reason=payload.validated_data["activation_reason"],
                effective_from=payload.validated_data.get("effective_from"),
                correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(policy).data)


class EmployeeCompensationPolicyViewSet(viewsets.ReadOnlyModelViewSet):
    """نسخ سياسة تعويض الموظف — مدير العمليات وحده (§٧، §٨)."""

    permission_classes = [IsPlatformOperationsManager]
    serializer_class = EmployeeCompensationPolicySerializer
    queryset = EmployeeCompensationPolicy.objects.select_related("employee__user").all()

    def get_queryset(self):
        qs = super().get_queryset()
        employee_id = self.request.query_params.get("employee")
        if employee_id:
            qs = qs.filter(employee_id=employee_id)
        return qs

    @action(detail=False, methods=["post"], url_path="draft")
    def draft(self, request):
        payload = DraftEmployeeCompensationPolicySerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            policy = create_employee_compensation_policy_draft(
                actor=request.user, correlation_id=_resolve_correlation_id(request), **payload.validated_data,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(policy).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="clone")
    def clone(self, request, pk=None):
        try:
            draft = clone_employee_compensation_policy_to_draft(
                policy=self.get_object(), actor=request.user, correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(draft).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="update-draft")
    def update_draft(self, request, pk=None):
        payload = DraftEmployeeCompensationPolicySerializer(data=request.data, partial=True)
        payload.is_valid(raise_exception=True)
        try:
            policy = update_employee_compensation_policy_draft(
                policy=self.get_object(), actor=request.user, correlation_id=_resolve_correlation_id(request),
                **payload.validated_data,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(policy).data)

    @action(detail=True, methods=["post"], url_path="preview")
    def preview(self, request, pk=None):
        try:
            result = preview_employee_compensation_policy(policy=self.get_object())
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response({
            "draft": self.get_serializer(result["draft"]).data,
            "active": self.get_serializer(result["active"]).data if result["active"] else None,
            "diff": result["diff"],
            "note": result["note"],
        })

    @action(detail=True, methods=["post"], url_path="activate")
    def activate(self, request, pk=None):
        payload = ActivatePolicySerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            policy = activate_employee_compensation_policy(
                policy=self.get_object(), actor=request.user,
                activation_reason=payload.validated_data["activation_reason"],
                effective_from=payload.validated_data.get("effective_from"),
                correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(policy).data)


class _WalletLineActionsMixin:
    """أفعالُ الانتقال/العكس/التسوية المشتركة بين سطور الراتب وعمولة الاكتساب."""

    wallet_kind: str = ""

    @action(detail=True, methods=["post"], url_path="transition")
    def transition(self, request, pk=None):
        payload = TransitionWalletLineSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            line = transition_wallet_line(
                kind=self.wallet_kind, line=self.get_object(),
                to_status=payload.validated_data["to_status"], actor=request.user,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(line).data)

    @action(detail=True, methods=["post"], url_path="reverse")
    def reverse(self, request, pk=None):
        payload = ReverseWalletLineSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            line = reverse_wallet_line(
                kind=self.wallet_kind, line=self.get_object(),
                reason=payload.validated_data["reason"], actor=request.user,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(line).data)

    @action(detail=True, methods=["post"], url_path="adjust")
    def adjust(self, request, pk=None):
        payload = AdjustWalletLineSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            line = adjust_wallet_line(
                kind=self.wallet_kind, line=self.get_object(),
                amount=payload.validated_data["amount"], reason=payload.validated_data["reason"],
                actor=request.user,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(line).data, status=status.HTTP_201_CREATED)


class EmployeeSalaryLineViewSet(_WalletLineActionsMixin, viewsets.ReadOnlyModelViewSet):
    """سطور رواتب الموظفين — مدير العمليات وحده. لا مسار حذف (§٧: لا حذف لسطرٍ ماليٍّ أبداً)."""

    wallet_kind = "salary"
    permission_classes = [IsPlatformOperationsManager]
    serializer_class = EmployeeSalaryLineSerializer
    queryset = EmployeeSalaryLine.objects.select_related("employee__user").all().order_by("-period_year", "-period_month")

    def get_queryset(self):
        qs = super().get_queryset()
        employee_id = self.request.query_params.get("employee")
        if employee_id:
            qs = qs.filter(employee_id=employee_id)
        return qs


class AcquisitionCommissionLineViewSet(_WalletLineActionsMixin, viewsets.ReadOnlyModelViewSet):
    """سطور عمولات الاكتساب — مدير العمليات وحده. لا مسار حذف (§٧: لا حذف لسطرٍ ماليٍّ أبداً)."""

    wallet_kind = "commission"
    permission_classes = [IsPlatformOperationsManager]
    serializer_class = AcquisitionCommissionLineSerializer
    queryset = (
        AcquisitionCommissionLine.objects.select_related("employee__user", "acquisition__tenant")
        .all().order_by("-period_year", "-period_month")
    )

    def get_queryset(self):
        qs = super().get_queryset()
        employee_id = self.request.query_params.get("employee")
        if employee_id:
            qs = qs.filter(employee_id=employee_id)
        company_id = self.request.query_params.get("company")
        if company_id:
            qs = qs.filter(acquisition__tenant_id=company_id)
        return qs


class CompensationMonthCloseView(APIView):
    """معاينةُ إغلاق الشهر ثمّ إغلاقُه idempotently — مدير العمليات وحده (§٥، §٧)."""

    permission_classes = [IsPlatformOperationsManager]

    def get(self, request):
        payload = CloseCompensationMonthSerializer(data=request.query_params)
        payload.is_valid(raise_exception=True)
        result = preview_compensation_month_close(**payload.validated_data)
        return Response({
            "already_closed": result["already_closed"],
            "close": MonthlyCompensationCloseSerializer(result["close"]).data if result["close"] else None,
            "blockers": result["blockers"],
            "eligible_employees": result["eligible_employees"],
            "review_grace_period_hours": result["review_grace_period_hours"],
        })

    def post(self, request):
        payload = CloseCompensationMonthSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            close, created = close_compensation_month(
                actor=request.user, correlation_id=_resolve_correlation_id(request), **payload.validated_data,
            )
        except MonthCloseBlockedError as exc:
            return Response({"detail": exc.detail, "code": exc.code, "blockers": exc.blockers}, status=exc.status_code)
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(
            MonthlyCompensationCloseSerializer(close).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


# ==============================================================================
# نقطة استقبال أوامر العمل من القنوات الخارجية (المرحلة الرابعة م٤)
# ==============================================================================

MAX_INTAKE_PAYLOAD_BYTES = 256 * 1024  # 256 KB

#: حقولُ **التحكُّم** في أمر العمل التي لا يمليها الزبون — الجدولةُ والتسعيرُ قرارُ المنصّة.
#:
#: **والفحصُ على المستوى الأعلى وحدَه، والقائمةُ ضيّقةٌ عمداً.** الغرضُ الأوّلُ للقناة أن
#: يرسل الزبونُ **مستنداً** (فاتورةً غالباً)، والفاتورةُ تحمل مبالغَ وأسعارَ بنودٍ بطبيعتها.
#: فقائمةٌ تضمّ `amount` أو `cost`، أو فحصٌ يغوص في البنود، كان يردُّ كلَّ فاتورةٍ حقيقيّة —
#: أي يُبطل الوحدةَ التي بُنيت لاستقبالها. المنعُ عن إملاء **مُسنَدِ أمر العمل وحالتِه
#: وسعرِ خدمتِنا**، لا عن ذكر مالٍ في مستند الزبون.
FORBIDDEN_INTAKE_CONTROL_FIELDS = frozenset({
    "assignee",
    "assignee_id",
    "status",
    "return_status",
    "price",
    "unit_price",
    "service_price",
})

#: حقولُ المرفقات التي يُمنَع أن تحمل رابطاً — المرفقُ يُرفع أوّلاً وتُرسَل معرّفاتُه.
#:
#: **وهذه تُفحَص في كلّ عمقٍ** بخلاف حقول التحكُّم: `{"attachments": [{"url": "…"}]}`
#: مرفقٌ برابطٍ مهما دُفن، وقصرُ الفحص على المستوى الأعلى يترك البابَ الخلفيَّ مفتوحاً.
#: والمفحوصُ **اسمُ الحقل** لا كلُّ نصٍّ فيه رابط: رسالةُ زبونٍ تذكر رابطاً حمولةٌ مشروعة.
ATTACHMENT_LINK_FIELDS = frozenset({
    "url", "file_url", "link", "links", "attachment_url", "attachment_urls", "file_links",
})


def _first_matching_key(data, names, *, deep):
    """أوّلُ مفتاحٍ في `data` اسمُه ضمن `names` — في المستوى الأعلى أو في كلّ عمق."""
    if isinstance(data, dict):
        for k, v in data.items():
            if str(k).strip().lower() in names:
                return str(k)
            if deep:
                found = _first_matching_key(v, names, deep=True)
                if found:
                    return found
    elif deep and isinstance(data, list):
        for item in data:
            found = _first_matching_key(item, names, deep=True)
            if found:
                return found
    return None


class WorkOrderIntakeView(APIView):
    """نقطة استقبال أوامر العمل من القنوات (م٤).

    القواعد الصارمة:
    1. ليست AllowAny: تُصادق بمفتاح القناة حصراً.
    2. الشركة تُشتق من المفتاح لا من الحمولة.
    3. الحمولة لا تحمل مُسنَداً ولا حالة ولا سعراً؛ وإلا تُرفض صراحة.
    4. لا روابط إنترنت عشوائية؛ المرفقات بمعرفات أصول فقط.
    5. خانق مربوط بالمفتاح.
    6. فحص سقف الحجم بالبايتات الحقيقية (لا بالترويسة).
    7. فرادة external_ref لضمان idempotency: إعادة الطلب ترجع نفس الأمر
       دون احتساب عملية مفوترة ثانية.
    """

    authentication_classes = [IntegrationKeyAuthentication]
    permission_classes = [HasValidIntegrationKey]
    throttle_classes = [IntegrationKeyThrottle]

    def post(self, request):
        key = getattr(request, "auth", None)
        if not key or not hasattr(key, "tenant"):
            return Response(
                {"detail": "مفتاح القناة غير متوفر أو غير صالح."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        # 1. سقفُ الحجم بالبايتات — **قبل** قراءة الجسم ثمّ عليه
        #
        # `CONTENT_LENGTH` ترويسةٌ يكتبها المرسِل فلا تُصدَّق وحدَها، لكنّها تُغني عن
        # تحميلِ حمولةٍ ضخمةٍ في الذاكرة قبل ردِّها. والحكمُ النهائيُّ على **البايتات
        # المقروءة فعلاً**. (وما كان هنا من استنطاقِ `wsgi.input` بـ`getbuffer`/`getvalue`
        # داخل `except Exception: pass` كان مسرحاً: هذه سماتُ `FakePayload` في عميل
        # الاختبار وحدَه، وتحت خادمٍ حقيقيٍّ يقطع جانغو القراءةَ عند `CONTENT_LENGTH`
        # فلا يمكن أن يزيد الجسمُ عن المعلَن أصلاً.)
        declared = request.META.get("CONTENT_LENGTH")
        if declared:
            try:
                if int(declared) > MAX_INTAKE_PAYLOAD_BYTES:
                    return Response(
                        {"detail": f"حجم الحمولة يتجاوز الحد الأقصى المسموح ({MAX_INTAKE_PAYLOAD_BYTES} بايت)."},
                        status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    )
            except (TypeError, ValueError):
                pass

        if len(request.body) > MAX_INTAKE_PAYLOAD_BYTES:
            return Response(
                {"detail": f"حجم الحمولة يتجاوز الحد الأقصى المسموح ({MAX_INTAKE_PAYLOAD_BYTES} بايت)."},
                status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )

        # 2. فحص الحقول الممنوعة (assignee, status, price وما يكافئها)
        forbidden_key = _first_matching_key(
            request.data, FORBIDDEN_INTAKE_CONTROL_FIELDS, deep=False
        )
        if forbidden_key:
            return Response(
                {"detail": f"الحمولة لا يجوز أن تحمل حقلاً ممنوعاً: {forbidden_key}."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # 3. منع حقول المرفقات التي تحمل روابط
        link_field = _first_matching_key(
            request.data, ATTACHMENT_LINK_FIELDS, deep=True
        )
        if link_field:
            return Response(
                {
                    "detail": f"روابط المرفقات غير مسموحة في الحقل {link_field}: تُرفع "
                    "المرفقات عبر خدمة الوسائط ثمّ تُرسَل معرّفاتها في attachment_ids."
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # 4. فحص والتحقق من معرفات المرفقات
        attachment_ids = request.data.get("attachment_ids")
        if attachment_ids is not None:
            if not isinstance(attachment_ids, list):
                return Response(
                    {"detail": "حقل attachment_ids يجب أن يكون قائمة معرفات رقمية."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            for aid in attachment_ids:
                if not isinstance(aid, int) or isinstance(aid, bool):
                    return Response(
                        {"detail": "كل عنصر في attachment_ids يجب أن يكون معرفاً رقمياً صحيحاً."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

            valid_ids = set(
                TenantAsset.objects.filter(
                    id__in=attachment_ids,
                    tenant=key.tenant,
                ).values_list("id", flat=True)
            )
            invalid_ids = [aid for aid in attachment_ids if aid not in valid_ids]
            if invalid_ids:
                return Response(
                    {"detail": f"المرفق {invalid_ids[0]} غير موجود أو لا يتبع لهذه الشركة."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        # 5. استخراج البيانات (الشركة حصراً من المفتاح، والبيانات المزعومة للشركة تُتجاهل)
        external_ref = str(request.data.get("external_ref", "")).strip()
        if not external_ref:
            return Response(
                {"detail": "حقل المرجع الخارجي (external_ref) إلزامي."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        title = str(request.data.get("title", "")).strip()
        description = str(request.data.get("description", "")).strip()
        kind = str(request.data.get("kind", WorkOrder.Kind.DATA_ENTRY)).strip()

        try:
            work_order, created = receive_channel_work_order(
                key=key,
                title=title,
                external_ref=external_ref,
                description=description,
                kind=kind,
                attachment_ids=attachment_ids,
                intake_payload=request.data if isinstance(request.data, dict) else {},
            )
        except WorkOrderError as exc:
            return Response({"detail": exc.detail}, status=exc.status_code)
        except PlatformOpsError as exc:
            return Response({"detail": exc.detail}, status=exc.status_code)

        # **ردٌّ نحيفٌ لا مُسلسِلُ الإدارة**: `WorkOrderSerializer` يحمل `assignee`
        # و`policy_snapshot` و`waiting_seconds_total` — تفاصيلُ تشغيلٍ داخليّةٌ لا شأنَ
        # لقناةٍ خارجيّةٍ بها. القناةُ تحتاج أن تعرف: وصل، ومرجعُه، وأينَ صار.
        data = {
            "id": work_order.pk,
            "external_ref": work_order.external_ref,
            "channel": work_order.channel,
            "status": work_order.status,
            "received_at": work_order.received_at,
            "created": created,
        }
        response_status = status.HTTP_201_CREATED if created else status.HTTP_200_OK
        return Response(data, status=response_status)


# ==============================================================================
# المرحلة السادسة (م٦): صندوق الإشعارات، السجل العابر، واللوحة التفاعلية
# ==============================================================================

class PlatformNotificationViewSet(viewsets.ReadOnlyModelViewSet):
    """صندوق إشعارات منصي مفلتر على الخادم حصراً (م٦).

    - الفلترة على الخادم حصراً: المستخدم لا يستقبل إلا إشعاراته.
    - أنواع مغلقة: تجاوز أجل (sla_breach)، تقييم منخفض (low_score)، تجاوز باقة (quota_exceeded).
    - تحديث كل 60 ثانية ما دام التبويب ظاهراً في الواجهة.
    """

    permission_classes = [IsPlatformOperationsStaff | IsPlatformOperationsManager]
    serializer_class = PlatformNotificationSerializer
    queryset = (
        PlatformNotification.objects.select_related("recipient", "tenant")
        .all()
        .order_by("-created_at")
    )

    def get_queryset(self):
        params = self.request.query_params
        for forbidden_key in CROSS_TENANT_FROM_REQUEST_KEYS:
            if forbidden_key in params:
                from rest_framework.exceptions import ValidationError
                raise ValidationError({
                    "detail": "تحديد الشركات غير مسموح؛ تُشتق الشركات تلقائياً من الارتباطات.",
                    "code": "cross_tenant_query_disallowed_from_request",
                })
        # فلترة خادمية صارمة لا استثناء فيها: لا يرى المستخدم إلا إشعاراته
        return super().get_queryset().filter(recipient=self.request.user)

    @action(detail=True, methods=["post"], url_path="mark-read")
    def mark_read(self, request, pk=None):
        """تعليم إشعار واحد كمقروء."""
        notification = self.get_object()
        if not notification.is_read:
            notification.is_read = True
            notification.read_at = timezone.now()
            notification.save(update_fields=["is_read", "read_at", "updated_at"])
        return Response(PlatformNotificationSerializer(notification).data, status=status.HTTP_200_OK)

    @action(detail=False, methods=["post"], url_path="mark-all-read")
    def mark_all_read(self, request):
        """تعليم كافة إشعارات المستخدم كمقروءة."""
        now = timezone.now()
        count = self.get_queryset().filter(is_read=False).update(
            is_read=True, read_at=now, updated_at=now
        )
        return Response({"marked_count": count}, status=status.HTTP_200_OK)

    @action(detail=False, methods=["get"], url_path="unread-count")
    def unread_count(self, request):
        """عدد الإشعارات غير المقروءة للمستخدم الحالي."""
        count = self.get_queryset().filter(is_read=False).count()
        return Response({"unread_count": count}, status=status.HTTP_200_OK)


class PlatformActivityLogViewSet(viewsets.ReadOnlyModelViewSet):
    """سجل نشاط موظف المنصة عابراً كل الشركات في جدول واحد (القصة رقم ١٣ - م٦).

    - بنية خاصة بوحدة عمليات المنصة وليست توسيعاً لـ ActivityLog.
    - مفهرس زمنياً للقراءة العابرة للشركات.
    - يرفض وسائط الشركات من الطلب بـ 400.
    """

    permission_classes = [IsPlatformOperationsStaff | IsPlatformOperationsManager]
    serializer_class = PlatformActivityLogSerializer
    queryset = (
        PlatformActivityLog.objects.select_related("employee__user", "tenant")
        .all()
        .order_by("-created_at")
    )

    def get_queryset(self):
        params = self.request.query_params
        for forbidden_key in CROSS_TENANT_FROM_REQUEST_KEYS:
            if forbidden_key in params:
                from rest_framework.exceptions import ValidationError
                raise ValidationError({
                    "detail": "تحديد الشركات غير مسموح؛ تُشتق الشركات تلقائياً من الارتباطات.",
                    "code": "cross_tenant_query_disallowed_from_request",
                })

        qs = super().get_queryset()
        user = self.request.user
        is_manager = IsPlatformOperationsManager().has_permission(self.request, self)

        if not is_manager:
            qs = qs.filter(employee__user=user)
        else:
            employee_id = params.get("employee") or params.get("employee_id")
            if employee_id:
                qs = qs.filter(employee_id=employee_id)

        action_param = params.get("action")
        if action_param:
            qs = qs.filter(action=action_param)

        return qs


class PlatformDashboardView(APIView):
    """اللوحة التفاعلية وشريط التدخل والتنقيب (م٦).

    - بطاقة لكل موظف افتراضاً، مع مبدل (موظف / شركة).
    - الترتيب الأسوأ أولاً.
    - شريط التدخل: شذوذ فقط (أربعة أنواع لا أكثر).
    - التنقيب: كل رقم ينقر إلى صفوفه.
    - عزل الشركات: مشتقة من الارتباطات، وتحديد الشركات من الطلب مرفوض بـ 400.
    """

    permission_classes = [IsPlatformOperationsStaff | IsPlatformOperationsManager]

    def get(self, request):
        params = request.query_params
        for forbidden_key in CROSS_TENANT_FROM_REQUEST_KEYS:
            if forbidden_key in params:
                return Response(
                    {
                        "detail": "تحديد الشركات غير مسموح؛ تُشتق الشركات تلقائياً من الارتباطات.",
                        "code": "cross_tenant_query_disallowed_from_request",
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        data = get_platform_dashboard_summary(user=request.user)
        return Response(data, status=status.HTTP_200_OK)


def _rating_for_token(token_obj):
    """التقييمُ القائمُ لمفتاح (شركة، موظف، يوم) — مصدرُ حقيقةٍ واحدٌ للرابط العام."""
    return DailyRating.objects.filter(
        tenant_id=token_obj.tenant_id,
        employee_id=token_obj.employee_id,
        service_date=token_obj.service_date,
    ).first()


class PublicDailyRatingView(APIView):
    """الرابط اليومي العام للتقييم المهشر بلا تسجيل دخول (م٧).

    - لا يتطلب مصادقة (AllowAny).
    - محمي بالخانق ClientIpScopedThrottle (هويّة `core.throttles`: `REMOTE_ADDR`
      بلا `DRF_NUM_PROXIES`، وآخر `X-Forwarded-For` بإزاحة الوكلاء معه).
    - يعيد 404 للرمز غير الصالح، و410 صريحة للرمز المنتهي أو المبطل.
    - حمولة الرد مقيدة بقائمة بيضاء صارمة لمنع أي تسريب لمعلومات الشركة أو الموظف.
    """

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ClientIpScopedThrottle]
    throttle_scope = "platform_ops_public_rating"

    def get(self, request, token):
        try:
            token_obj = resolve_daily_rating_token(token)
        except RatingTokenNotFound:
            return Response(
                {"detail": "الرابط غير صالح أو غير موجود."},
                status=status.HTTP_404_NOT_FOUND,
            )
        except RatingTokenGone:
            return Response(
                {"detail": "انتهت صلاحية هذا الرابط."},
                status=status.HTTP_410_GONE,
            )

        emp = token_obj.employee
        # **لا `token_obj.rating`**: الرمزُ يُولَّد فارغاً، فتقييمٌ سُجّل من داخل
        # التطبيق لنفس (الشركة، الموظف، اليوم) كان يبدو للرابط «لم يُقيَّم بعد» —
        # فيصفه فاتحُ الرابط تعديلاً يمحو نجماتِ صاحب الشركة **ويحرق** حقَّ التعديل.
        rating = _rating_for_token(token_obj)
        payload = {
            "company_name": token_obj.tenant.CompanyName,
            "employee_name": emp.user.get_full_name() or emp.user.username if emp and emp.user else "",
            "service_date": token_obj.service_date.isoformat(),
            "stars": rating.stars if rating else None,
            "note": rating.note if rating else "",
            "already_rated": bool(rating),
            "can_rate": not bool(rating),
            "can_edit": bool(rating and not rating.edited_once),
        }
        return Response(payload, status=status.HTTP_200_OK)

    def post(self, request, token):
        try:
            token_obj = resolve_daily_rating_token(token)
        except RatingTokenNotFound:
            return Response(
                {"detail": "الرابط غير صالح أو غير موجود."},
                status=status.HTTP_404_NOT_FOUND,
            )
        except RatingTokenGone:
            return Response(
                {"detail": "انتهت صلاحية هذا الرابط."},
                status=status.HTTP_410_GONE,
            )

        serializer = PublicRatingSubmitSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        stars = serializer.validated_data["stars"]
        note = serializer.validated_data.get("note", "")

        try:
            rating = submit_daily_rating(
                tenant=token_obj.tenant,
                employee=token_obj.employee,
                service_date=token_obj.service_date,
                stars=stars,
                note=note,
                source=DailyRating.Source.TOKEN,
                token_obj=token_obj,
            )
        except DailyRatingError as exc:
            return _service_error(exc)

        emp = token_obj.employee
        payload = {
            "company_name": token_obj.tenant.CompanyName,
            "employee_name": emp.user.get_full_name() or emp.user.username if emp and emp.user else "",
            "service_date": token_obj.service_date.isoformat(),
            "stars": rating.stars,
            "note": rating.note,
            "already_rated": True,
            "can_rate": False,
            "can_edit": not rating.edited_once,
        }
        return Response(payload, status=status.HTTP_200_OK)


class DailyRatingViewSet(viewsets.ModelViewSet):
    """التقييم اليومي لموظفي المنصة داخل التطبيق (م٧).

    - لصاحب الشركة وهو مسجل الدخول، أو موظفي/مديري المنصة.
    - ترفض وسائط الشركات الصريحة بـ 400.
    - تعتمد عزل الشركة والتحقق من العمل الفعلي في اليوم المقيم.
    - التعديل مسموح مرة واحدة فقط.

    **التقييمُ شهادةُ الزبون لا سجلٌّ داخليّ**: موظّفُ المنصّة يقرأ تقييماتِه ولا
    يكتبها، ولا يحذفها أحد — فمقياسٌ يملك المُقاسُ محوَه ليس مقياساً.
    """

    serializer_class = DailyRatingSerializer
    permission_classes = [IsAuthenticated]
    queryset = DailyRating.objects.select_related("tenant", "employee__user", "rated_by").all().order_by("-service_date")

    def _resolve_tenant(self, request):
        _reject_cross_tenant_from_request(request)
        if IsPlatformOperationsManager().has_permission(request, self):
            return get_tenant(request)
        return _resolve_caller_tenant(request)

    def _is_rated_employee(self, request):
        """هل المستخدمُ موظَّفَ منصّةٍ يقرأ تقييماتِ نفسِه؟ فحينها لا يكتب ولا يحذف."""
        return (
            not IsPlatformOperationsManager().has_permission(request, self)
            and IsPlatformOperationsStaff().has_permission(request, self)
            and hasattr(request.user, "platform_employee")
        )

    def destroy(self, request, *args, **kwargs):
        """التقييمُ لا يُحذَف — لا من المنصّة ولا من الشركة."""
        return Response(
            {"detail": "لا يجوز حذف تقييم يومي.", "code": "rating_delete_forbidden"},
            status=status.HTTP_405_METHOD_NOT_ALLOWED,
        )

    def get_queryset(self):
        _reject_cross_tenant_from_request(self.request)

        user = self.request.user
        qs = super().get_queryset()

        if IsPlatformOperationsManager().has_permission(self.request, self):
            employee_id = self.request.query_params.get("employee") or self.request.query_params.get("employee_id")
            if employee_id:
                qs = qs.filter(employee_id=employee_id)
            return qs

        if IsPlatformOperationsStaff().has_permission(self.request, self) and hasattr(user, "platform_employee"):
            return qs.filter(employee=user.platform_employee)

        tenant = self._resolve_tenant(self.request)
        if tenant:
            return qs.filter(tenant=tenant)
        return qs.none()

    def create(self, request, *args, **kwargs):
        tenant = self._resolve_tenant(request)
        if not tenant:
            return Response({"detail": "يجب تحديد شركة صالحة لإرسال التقييم."}, status=status.HTTP_400_BAD_REQUEST)
        _require_tenant_manager(request, tenant)

        serializer = DailyRatingCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            emp = PlatformEmployee.objects.get(pk=data["employee_id"])
        except PlatformEmployee.DoesNotExist:
            return Response({"detail": "موظف المنصة غير موجود."}, status=status.HTTP_404_NOT_FOUND)

        try:
            rating = submit_daily_rating(
                tenant=tenant,
                employee=emp,
                service_date=data["service_date"],
                stars=data["stars"],
                note=data.get("note", ""),
                source=DailyRating.Source.IN_APP,
                user=request.user,
            )
        except DailyRatingError as exc:
            return _service_error(exc)

        return Response(DailyRatingSerializer(rating).data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        if self._is_rated_employee(request):
            raise PermissionDenied("موظف المنصة لا يعدّل التقييم الصادر بحقه.")
        instance = self.get_object()
        # الشهادةُ شهادةُ صاحب الشركة: عضوٌ عاديٌّ لا يملك إنشاءها فلا يملك إعادةَ كتابتها.
        if not IsPlatformOperationsManager().has_permission(request, self):
            _require_tenant_manager(request, instance.tenant)
        serializer = DailyRatingUpdateSerializer(data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            rating = update_daily_rating(
                rating_id=instance.pk,
                stars=data.get("stars", instance.stars),
                note=data.get("note", instance.note),
            )
        except DailyRatingError as exc:
            return _service_error(exc)

        return Response(DailyRatingSerializer(rating).data, status=status.HTTP_200_OK)

    @action(detail=False, methods=["post"], url_path="generate-link")
    def generate_link(self, request):
        tenant = self._resolve_tenant(request)
        if not tenant:
            return Response({"detail": "يجب تحديد شركة صالحة."}, status=status.HTTP_400_BAD_REQUEST)
        # الرابطُ يفتح سطحاً **بلا مصادقة** يكشف اسمَ الشركة واسمَ الموظف — فسكّه
        # لصاحب الشركة وحدَه، لا لكلّ من يملك عضويّةً فيها.
        _require_tenant_manager(request, tenant)

        serializer = GenerateRatingLinkSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            emp = PlatformEmployee.objects.get(pk=data["employee_id"])
        except PlatformEmployee.DoesNotExist:
            return Response({"detail": "موظف المنصة غير موجود."}, status=status.HTTP_404_NOT_FOUND)

        try:
            token_obj, raw_token = generate_daily_rating_token(
                tenant=tenant,
                employee=emp,
                service_date=data["service_date"],
            )
        except DailyRatingError as exc:
            return _service_error(exc)

        return Response({
            "token": raw_token,
            # بناءُ الرابط في الخدمة لا هنا: النقطةُ تُسلّم ما تحسبه الخدمة (عقدُ الوحدة
            # في رأس `platform_ops/services/`)، وأساسُه إعدادٌ صريحٌ لا ترويسةُ `Host`.
            "public_url": rating_public_url(raw_token),
            "api_path": reverse("tenant-public-rating", kwargs={"token": raw_token}),
            "expires_at": token_obj.expires_at.isoformat(),
        }, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["get"], url_path="summary")
    def summary(self, request):
        employee_id = request.query_params.get("employee") or request.query_params.get("employee_id")
        if not employee_id:
            return Response({"detail": "معرف الموظف مطلوب."}, status=status.HTTP_400_BAD_REQUEST)

        # `get(pk="abc")` يرفع `ValueError` لا `DoesNotExist` — أي 500 على وسيطٍ من المستخدم.
        try:
            employee_id = int(employee_id)
        except (TypeError, ValueError):
            return Response({"detail": "معرف الموظف يجب أن يكون رقماً."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            emp = PlatformEmployee.objects.get(pk=employee_id)
        except PlatformEmployee.DoesNotExist:
            return Response({"detail": "موظف المنصة غير موجود."}, status=status.HTTP_404_NOT_FOUND)

        tenant = None
        if not IsPlatformOperationsManager().has_permission(request, self):
            tenant = self._resolve_tenant(request)

        summary_data = calculate_employee_ratings_summary(
            employee=emp,
            tenant=tenant,
        )
        return Response(summary_data, status=status.HTTP_200_OK)


class TenantAgentBooksViewSet(viewsets.ViewSet):
    """تبويب «من يمسك دفاتري» لصاحب الشركة (م٧).

    - المصدر الوحيد لمعرفة الوكيل هو صف Engagement النشط (لا جدول العضويات).
    - يقال للزبون صراحةً إن الوكيل يعمل بصلاحية مدير.
    - نشاط الوكيل داخل هذه الشركة وحدها، مع استبعاد view و login.
    - التغيير المالي يظهر «من ماذا إلى ماذا».
    - تظهر قائمة AgentGrantedMembership.
    - لصاحب الشركة تعليق وصول الوكيل بنفسه عبر نقطة suspend.
    - درجتا الصحة منفصلتان (صحة الخدمة، وتعاون الزبون) دون خلط وبأعلى 3 أسباب.
    """

    permission_classes = [IsAuthenticated]

    def _resolve_tenant(self, request):
        _reject_cross_tenant_from_request(request)
        return _resolve_caller_tenant(request)

    def list(self, request):
        tenant = self._resolve_tenant(request)
        # التبويبُ يعرض نشاطَ الوكيل الماليَّ «من ماذا إلى ماذا» ودرجتَي الصحّة —
        # قصصُ المواصفة ٤٩–٥٥ كلُّها «كصاحب شركة»، فلا يفتحه `viewer`.
        _require_tenant_manager(request, tenant)
        books_data = get_my_books_tab_data(tenant)
        health_scores = calculate_two_health_scores(tenant)

        payload = {
            "tenant_id": tenant.pk,
            "tenant_name": tenant.CompanyName,
            "agents": books_data["agents"],
            "service_date": books_data["service_date"],
            "granted_memberships": books_data["granted_memberships"],
            "activity_log": books_data["activity_log"],
            "total_activities_count": books_data["total_activities_count"],
            "activity_page_cap": books_data["activity_page_cap"],
            "health_scores": health_scores,
            "can_suspend": books_data["can_suspend"],
        }
        return Response(payload, status=status.HTTP_200_OK)

    @action(detail=False, methods=["get"], url_path="quota")
    def quota(self, request):
        """استهلاكُ الشركة من باقتها — القصّة ٦٢، «حتى لا تفاجئني الفاتورة».

        الأرقامُ من دالّة الفوترة نفسِها لا من حسبةٍ ثانية، و`viewer` لا يفتحها:
        قيمةُ الفاتورة شأنُ صاحب الشركة.
        """
        tenant = self._resolve_tenant(request)
        _require_tenant_manager(request, tenant)
        return Response(get_tenant_quota_usage(tenant), status=status.HTTP_200_OK)

    @action(detail=False, methods=["post"], url_path="suspend")
    def suspend(self, request):
        tenant = self._resolve_tenant(request)
        _require_tenant_manager(request, tenant)
        reason = str(request.data.get("reason", "تعليق وصول الوكيل بطلب من صاحب الشركة")).strip()
        engagement_id = request.data.get("engagement_id")

        if engagement_id is not None:
            try:
                engagement_id_int = int(engagement_id)
            except (TypeError, ValueError):
                return Response(
                    {"detail": "معرف الارتباط غير صالح.", "code": "invalid_engagement_id"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            engagement = Engagement.objects.filter(pk=engagement_id_int, tenant=tenant).first()
            if not engagement:
                return Response(
                    {"detail": "الارتباط غير موجود لهذه الشركة.", "code": "engagement_not_found"},
                    status=status.HTTP_404_NOT_FOUND,
                )
            if engagement.status != Engagement.Status.ACTIVE:
                return Response(
                    {"detail": "الارتباط ليس نشطاً ليتم تعليقه.", "code": "engagement_not_active"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            suspend_engagement(engagement=engagement, reason=reason)
            return Response(
                {
                    "detail": "تم تعليق وصول الوكيل للشركة بنجاح.",
                    "suspended_count": 1,
                    "engagement_id": engagement.pk,
                },
                status=status.HTTP_200_OK,
            )

        active_engagements = list(
            Engagement.objects.filter(tenant=tenant, status=Engagement.Status.ACTIVE).order_by("pk")
        )
        if not active_engagements:
            return Response(
                {"detail": "لا يوجد ارتباط وكيل نشط لهذه الشركة ليتم تعليقه."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if len(active_engagements) > 1:
            return Response(
                {
                    "detail": "يوجد أكثر من وكيل نشط لهذه الشركة، يجب تحديد معرف الارتباط (engagement_id) لتعليقه.",
                    "code": "engagement_id_required",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        single_engagement = active_engagements[0]
        suspend_engagement(engagement=single_engagement, reason=reason)
        return Response(
            {
                "detail": "تم تعليق وصول الوكيل للشركة بنجاح.",
                "suspended_count": 1,
                "engagement_id": single_engagement.pk,
            },
            status=status.HTTP_200_OK,
        )


class CompanyHealthView(APIView):
    """عرض درجتي الصحة لشركة معينة في مسار السوبر أدمن (م٧ - قصص ٢٣-٢٤).

    - صلاحيتها كصلاحية WorkOrderViewSet: موظف المنصة يقرأ شركات ارتباطاته النشطة وحدها،
      والمدير يقرأ جميع الشركات — وكلاهما داخل الشركات المؤهَّلة للخدمة وحدها.
    - شركة خارج نطاق الموظف أو غير موجودة ⇒ 404 (دون تلميح لوجودها).
    - مستخدم مصادق عادي ليس موظفاً ولا مديراً ⇒ 403 (حارس الجذر).
    - تُطلب عند الفتح لتجنب N+1 في اللوحة.
    """

    permission_classes = [IsPlatformOperationsStaff | IsPlatformOperationsManager]

    def get(self, request, tenant_id: int):
        user = request.user
        is_manager = IsPlatformOperationsManager().has_permission(request, self)
        # شركةٌ بلا اشتراكٍ مؤهَّل (لا صفّ، معلّق، ملغى، تجربةٌ منتهية) خارجُ النطاق للدورين (§١).
        tenant = Tenant.objects.filter(pk=tenant_id, pk__in=eligible_service_tenant_ids()).first()
        if tenant is None:
            raise Http404("الشركة غير موجودة أو خارج نطاق العمليات.")

        if not is_manager:
            has_active_engagement = Engagement.objects.filter(
                employee__user=user,
                tenant_id=tenant.pk,
                status=Engagement.Status.ACTIVE,
            ).exists()
            if not has_active_engagement:
                raise Http404("الشركة غير موجودة أو خارج نطاق العمليات.")

        # `health_scores` مفتاحاً واحداً بنفس شكله في `/api/my-agent/` — لا نسخةً ثانيةً
        # مسطّحةً بجانبه: حمولةٌ تحمل الرقمَ مرّتين تدعو قارئاً لأن يقرأ النسخةَ الأخرى.
        return Response({
            "tenant_id": tenant.pk,
            "company_name": tenant.CompanyName,
            "health_scores": calculate_two_health_scores(tenant),
        }, status=status.HTTP_200_OK)


# ==============================================================================
# التذكرة 210-B: فحص صحة الشركة، والإسناد والطاقة، واكتساب العميل
# ==============================================================================


class CompanyHealthCheckViewSet(viewsets.ReadOnlyModelViewSet):
    """فحوص صحة الدفاتر والتشغيل (baseline/monthly) — مدير العمليات وحده.

    منفصلةٌ تماماً عن `CompanyHealthView` (درجتا «صحة الخدمة» و«تعاون الزبون»
    المشتقّتان حيّاً من `calculate_two_health_scores`) — هذه سجلّاتٌ معتمدة
    تُخزَّن وتاريخها يبقى.
    """

    permission_classes = [IsPlatformOperationsManager]
    serializer_class = CompanyHealthCheckSerializer
    queryset = (
        CompanyHealthCheck.objects.select_related("tenant", "created_by", "approved_by")
        .prefetch_related("items", "items__owner")
        .all()
    )

    def get_queryset(self):
        qs = super().get_queryset()
        company_id = self.request.query_params.get("company")
        if company_id:
            try:
                qs = qs.filter(tenant_id=int(company_id))
            except (TypeError, ValueError):
                raise ValidationError({"company": ["يجب أن يكون معرّف الشركة رقماً صحيحاً."]})
        kind = self.request.query_params.get("kind")
        if kind:
            qs = qs.filter(kind=kind)
        return qs

    @action(detail=False, methods=["post"], url_path="create-draft")
    def create_draft(self, request):
        payload = CreateHealthCheckDraftSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            tenant = Tenant.objects.get(pk=payload.validated_data["tenant"])
        except Tenant.DoesNotExist:
            return Response({"tenant": ["الشركة غير موجودة."]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            check = create_health_check_draft(
                tenant=tenant,
                kind=payload.validated_data.get("kind", CompanyHealthCheck.Kind.BASELINE),
                notes=payload.validated_data.get("notes", ""),
                actor=request.user,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(check).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="update")
    def update_check(self, request, pk=None):
        payload = UpdateHealthCheckSerializer(data=request.data, partial=True)
        payload.is_valid(raise_exception=True)
        try:
            check = update_health_check(check=self.get_object(), **payload.validated_data)
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(check).data)

    @action(detail=True, methods=["post"], url_path="refresh")
    def refresh(self, request, pk=None):
        try:
            check = refresh_health_check_auto_items(check=self.get_object())
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(check).data)

    @action(detail=True, methods=["post"], url_path="approve")
    def approve(self, request, pk=None):
        try:
            check = approve_health_check(
                check=self.get_object(), actor=request.user, correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(check).data)

    def _get_owned_item(self, check, item_id):
        item = CompanyHealthCheckItem.objects.filter(pk=item_id, health_check=check).first()
        if item is None:
            raise Http404("بند الفحص غير موجود في هذا الفحص.")
        return item

    @action(detail=True, methods=["post"], url_path="update-item")
    def update_item(self, request, pk=None):
        check = self.get_object()
        item_id = request.data.get("item")
        if not item_id:
            return Response({"item": ["هذا الحقل مطلوب."]}, status=status.HTTP_400_BAD_REQUEST)
        item = self._get_owned_item(check, item_id)
        payload = UpdateHealthCheckItemSerializer(data=request.data, partial=True)
        payload.is_valid(raise_exception=True)
        try:
            updated = update_health_check_item(item=item, **payload.validated_data)
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(CompanyHealthCheckItemSerializer(updated).data)

    @action(detail=True, methods=["post"], url_path="item-to-work-order")
    def item_to_work_order(self, request, pk=None):
        check = self.get_object()
        item_id = request.data.get("item")
        if not item_id:
            return Response({"item": ["هذا الحقل مطلوب."]}, status=status.HTTP_400_BAD_REQUEST)
        item = self._get_owned_item(check, item_id)
        try:
            work_order = convert_health_check_item_to_work_order(
                item=item, actor=request.user, correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(WorkOrderSerializer(work_order).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["get"], url_path="compare")
    def compare(self, request):
        company_id = request.query_params.get("company")
        if not company_id:
            return Response({"company": ["هذا الحقل مطلوب."]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            tenant = Tenant.objects.get(pk=int(company_id))
        except (Tenant.DoesNotExist, TypeError, ValueError):
            return Response({"company": ["الشركة غير موجودة."]}, status=status.HTTP_400_BAD_REQUEST)
        result = compare_health_baseline(tenant=tenant)
        return Response({
            "baseline": self.get_serializer(result["baseline"]).data if result["baseline"] else None,
            "current": self.get_serializer(result["current"]).data if result["current"] else None,
            "changes": result["changes"],
        })


class EngagementViewSet(viewsets.ReadOnlyModelViewSet):
    """ارتباطات موظفي المنصة وأفعال الإسناد/النقل/التعليق/الاستئناف/الإلغاء — مدير العمليات وحده."""

    permission_classes = [IsPlatformOperationsManager]
    serializer_class = EngagementSerializer
    queryset = Engagement.objects.select_related("employee__user", "tenant", "predecessor").all().order_by("-created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        company_id = self.request.query_params.get("company")
        if company_id:
            try:
                qs = qs.filter(tenant_id=int(company_id))
            except (TypeError, ValueError):
                raise ValidationError({"company": ["يجب أن يكون معرّف الشركة رقماً صحيحاً."]})
        employee_id = self.request.query_params.get("employee")
        if employee_id:
            try:
                qs = qs.filter(employee_id=int(employee_id))
            except (TypeError, ValueError):
                raise ValidationError({"employee": ["يجب أن يكون معرّف الموظف رقماً صحيحاً."]})
        status_param = self.request.query_params.get("status")
        if status_param:
            if status_param not in Engagement.Status.values:
                raise ValidationError({"status": ["حالة ارتباط غير معروفة."]})
            qs = qs.filter(status=status_param)
        return qs

    @action(detail=False, methods=["post"], url_path="assign")
    def assign(self, request):
        payload = AssignEngagementSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            employee = PlatformEmployee.objects.get(pk=payload.validated_data["employee"])
        except PlatformEmployee.DoesNotExist:
            return Response({"employee": ["موظف العمليات غير موجود."]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            tenant = Tenant.objects.get(pk=payload.validated_data["tenant"])
        except Tenant.DoesNotExist:
            return Response({"tenant": ["الشركة غير موجودة."]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            engagement = assign_platform_employee(
                employee=employee,
                tenant=tenant,
                assigned_by=request.user,
                kind=payload.validated_data.get("kind", Engagement.Kind.STANDARD),
                capacity_override_reason=payload.validated_data.get("capacity_override_reason", ""),
                correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(engagement).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="transfer")
    def transfer(self, request, pk=None):
        payload = TransferEngagementSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            to_employee = PlatformEmployee.objects.get(pk=payload.validated_data["to_employee"])
        except PlatformEmployee.DoesNotExist:
            return Response({"to_employee": ["موظف العمليات غير موجود."]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            engagement = transfer_engagement(
                engagement=self.get_object(),
                to_employee=to_employee,
                reason=payload.validated_data["reason"],
                actor=request.user,
                correlation_id=_resolve_correlation_id(request),
                capacity_override_reason=payload.validated_data.get("capacity_override_reason", ""),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(engagement).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="suspend")
    def suspend(self, request, pk=None):
        payload = SubscriptionReasonSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            engagement = suspend_engagement(
                engagement=self.get_object(),
                reason=payload.validated_data["reason"],
                actor=request.user,
                correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(engagement).data)

    @action(detail=True, methods=["post"], url_path="resume")
    def resume(self, request, pk=None):
        try:
            engagement = resume_engagement(
                engagement=self.get_object(), actor=request.user, correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(engagement).data)

    @action(detail=True, methods=["post"], url_path="revoke")
    def revoke(self, request, pk=None):
        payload = SubscriptionReasonSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            engagement = revoke_engagement(
                engagement=self.get_object(),
                revoked_by=request.user,
                reason=payload.validated_data["reason"],
                correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(engagement).data)

    @action(detail=False, methods=["get"], url_path="candidates")
    def candidates(self, request):
        company_id = request.query_params.get("company")
        if not company_id:
            return Response({"company": ["هذا الحقل مطلوب."]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            tenant = Tenant.objects.get(pk=int(company_id))
        except (Tenant.DoesNotExist, TypeError, ValueError):
            return Response({"company": ["الشركة غير موجودة."]}, status=status.HTTP_400_BAD_REQUEST)
        candidates = list_assignment_candidates(tenant=tenant)
        return Response([
            {
                "employee": row["employee"].pk,
                "employee_name": row["employee"].user.get_full_name() or row["employee"].user.username,
                "specialty": row["employee"].specialty,
                "load": row["load"],
                "capacity_target": row["capacity_target"],
                "remaining": row["remaining"],
                "active_engagements_count": row["active_engagements_count"],
                "projected_load_if_assigned": row["projected_load_if_assigned"],
                "would_exceed_capacity": row["would_exceed_capacity"],
            }
            for row in candidates
        ])


class CustomerAcquisitionView(APIView):
    """من جلب الشركة كزبون — مستقلّ عن مَن يخدمها الآن؛ مدير العمليات وحده."""

    permission_classes = [IsPlatformOperationsManager]

    def get(self, request):
        company_id = request.query_params.get("company")
        if not company_id:
            return Response({"company": ["هذا الحقل مطلوب."]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            tenant_id = int(company_id)
        except (TypeError, ValueError):
            return Response({"company": ["يجب أن يكون معرّف الشركة رقماً صحيحاً."]}, status=status.HTTP_400_BAD_REQUEST)
        record = get_customer_acquisition(tenant_id)
        if record is None:
            return Response(None)
        return Response(CustomerAcquisitionSerializer(record).data)

    def post(self, request):
        payload = SetCustomerAcquisitionSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            tenant = Tenant.objects.get(pk=payload.validated_data["tenant"])
        except Tenant.DoesNotExist:
            return Response({"tenant": ["الشركة غير موجودة."]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            record = set_customer_acquisition(
                tenant=tenant,
                acquired_by=payload.validated_data["acquired_by"],
                acquired_at=payload.validated_data.get("acquired_at"),
                note=payload.validated_data.get("note", ""),
                actor=request.user,
                correlation_id=_resolve_correlation_id(request),
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(CustomerAcquisitionSerializer(record).data, status=status.HTTP_200_OK)


class PlatformRecruiterViewSet(viewsets.ModelViewSet):
    """إدارة مسؤولي التوظيف المنصي — محصورة بمدير العمليات المنصية / السوبر أدمن.

    الإسنادُ والإلغاءُ يمرّان بطبقة الخدمات لا بـCRUD عامّ: `create_platform_recruiter`
    تُعيد تفعيلَ صفٍّ مُلغىً بدل أن تسقط بتصادم الفرادة، و`revoke_platform_recruiter`
    **تُعطّل ولا تحذف** فيبقى أثرُ من أُسند إليه الدور.
    """

    permission_classes = [IsPlatformOperationsManager]
    serializer_class = PlatformRecruiterSerializer
    queryset = PlatformRecruiter.objects.select_related("user").order_by("-created_at")
    #: لا `PUT`/`PATCH`: تفعيلُ الدور بكتابة `is_active` مباشرةً يلتفّ على الخدمة.
    #: الإسنادُ `POST` والإلغاءُ `DELETE`، وإعادةُ الإسناد `POST` ثانيةً تُعيد التفعيل.
    http_method_names = ["get", "post", "delete", "head", "options"]

    def perform_create(self, serializer):
        # `identifier` حُلَّ إلى مستخدمٍ في `validate_identifier`.
        user = serializer.validated_data["identifier"]
        serializer.instance = create_platform_recruiter(user)

    def perform_destroy(self, instance):
        revoke_platform_recruiter(instance.user)


class JobPostingViewSet(viewsets.ModelViewSet):
    """إدارة إعلانات الوظائف المنصية — متاحة لمسؤولي التوظيف ومديري المنصة."""

    permission_classes = [IsPlatformRecruiter]
    serializer_class = JobPostingSerializer

    def get_queryset(self):
        qs = JobPosting.objects.prefetch_related("applicants").order_by("-created_at")
        is_open = self.request.query_params.get("is_open")
        if is_open is not None:
            if str(is_open).lower() in ("true", "1"):
                qs = qs.filter(is_open=True)
            elif str(is_open).lower() in ("false", "0"):
                qs = qs.filter(is_open=False)
        return qs

    def perform_create(self, serializer):
        # الكتابةُ عبر الخدمة لا عبر المُسلسِل: توليدُ المفتاح ونصُّ الإلزام
        # يسكنان `create_job_posting` وحدَها، فلا تتباعد نسختان.
        user = self.request.user if getattr(self.request, "user", None) and self.request.user.is_authenticated else None
        data = serializer.validated_data
        serializer.instance = create_job_posting(
            title=data.get("title", ""),
            description=data.get("description", ""),
            created_by=user,
            specialty=data.get("specialty", ""),
            requirements=data.get("requirements", ""),
            location=data.get("location", ""),
            employment_type=data.get("employment_type", ""),
            salary_range=data.get("salary_range", ""),
            expires_at=data.get("expires_at"),
        )

    def perform_destroy(self, instance):
        if instance.applicants.exists():
            raise ValidationError("لا يمكن حذف إعلان وظيفة له متقدمون. أغلق الإعلانَ بدل حذفه.")
        instance.delete()

    @action(detail=True, methods=["post"])
    def close(self, request, pk=None):
        job = self.get_object()
        job = close_job_posting(job=job)
        return Response(self.get_serializer(job).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"])
    def reopen(self, request, pk=None):
        job = self.get_object()
        job = reopen_job_posting(job=job)
        return Response(self.get_serializer(job).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="regenerate-link")
    def regenerate_link(self, request, pk=None):
        job = self.get_object()
        job = regenerate_job_posting_token(job=job)
        return Response(self.get_serializer(job).data, status=status.HTTP_200_OK)


class JobApplicantViewSet(viewsets.ReadOnlyModelViewSet):
    """متابعةُ المتقدّمين على الوظائف المنصّية — **قراءةٌ وأفعالٌ لا CRUD**.

    - متاحة لمسؤولي التوظيف ومديري المنصة (`IsPlatformRecruiter`).
    - **لا إنشاءَ ولا حذفَ من هنا**: المتقدّمُ يولد من الصفحة العامّة وحدَها
      («التقديمُ من صفحةٍ عامّةٍ بلا حساب»)، وقد كان `POST` هنا يسقط بـ500 أصلاً
      لأنّ `job` قراءةٌ فقط فيُنشأ الصفُّ بلا وظيفة.
    - **ولا تحريرَ مباشراً**: الحالةُ تتحرّك بـ`transition-status` والتقييمُ بـ`rate`،
      فيمرّان بجدول الانتقالات وبحارس «حالةُ المقبول تُبلَغ بقبول الدعوة».
    - رابط السيرة الذاتية لا يُعاد في البيانات؛ الوصول له عبر `cv/` الذي يمرّر
      البايتاتِ ولا يسلّم رابطَ التخزين.
    """

    permission_classes = [IsPlatformRecruiter]
    serializer_class = JobApplicantSerializer

    def get_queryset(self):
        qs = JobApplicant.objects.select_related("job", "hired_employee__user").annotate(
            # ‏#215: شارةُ الردّ غيرِ المقروء. `annotate` لا `SerializerMethodField`
            # يستعلم: القائمةُ تعرض عشراتِ الصفوف، واستعلامٌ لكلّ صفٍّ هو عطبُ
            # N+1 نفسُه الذي أُصلح مرّتين في هذا المستودع.
            unread_reply_count=Count(
                "updates",
                filter=Q(
                    updates__author_kind=JobApplicantUpdate.AuthorKind.APPLICANT,
                    updates__read_at__isnull=True,
                ),
                distinct=True,
            )
        ).order_by("-created_at")
        job_id = self.request.query_params.get("job") or self.request.query_params.get("job_id")
        if job_id:
            qs = qs.filter(job_id=job_id)
        status_filter = self.request.query_params.get("status")
        if status_filter:
            qs = qs.filter(status=status_filter)
        return qs

    @action(detail=True, methods=["get"], url_path="updates")
    def updates(self, request, pk=None):
        """دفترُ المتقدّم كاملاً — المنشورُ والمحجوبُ معاً، لفريق التوظيف.

        **وفتحُه يُعلّم ردودَ المتقدّم مقروءةً.** أثرٌ جانبيٌّ على `GET` مقصودٌ
        ومحدود: البديلُ زرُّ «علّم كمقروء» يُنسى فتبقى الشارةُ تصرخ على رسالةٍ
        قُرئت، أو ربطُ القراءة بالردّ وحدَه فتبقى الشارةُ على من لا يحتاج رداً.
        والبابُ محروسٌ بـ`IsPlatformRecruiter` فلا زاحفَ يبلغه.
        """
        applicant = self.get_object()
        mark_applicant_replies_read(applicant=applicant)
        rows = (
            JobApplicantUpdate.objects.filter(applicant=applicant)
            .select_related("author")
            .order_by("created_at", "id")
        )
        return Response({"results": JobApplicantUpdateSerializer(rows, many=True).data})

    @action(detail=False, methods=["post"], url_path="broadcast")
    def broadcast(self, request):
        """رسالةٌ واحدةٌ إلى كلّ متقدّمي إعلانٍ — أو إلى حالةٍ منهم.

        **مقصورةٌ على إعلانٍ واحد** (`job` إلزاميّ): «أرسل للكلّ» بلا حدٍّ تعني
        متقدّمي كلّ إعلانٍ في المنصّة، وهو ما لا يريده أحدٌ ولا يُتراجَع عنه.
        """
        job_id = request.data.get("job")
        job = JobPosting.objects.filter(pk=job_id).first() if job_id else None
        if job is None:
            return Response(
                {"job": "الوظيفة المستهدَفة إلزامية."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        raw_statuses = request.data.get("statuses") or []
        if isinstance(raw_statuses, str):
            raw_statuses = [raw_statuses]
        try:
            sent = broadcast_applicant_notice(
                job=job,
                body=request.data.get("body") or "",
                statuses=raw_statuses,
                link=request.data.get("link") or "",
                phone=request.data.get("phone") or "",
                actor=request.user,
                include_closed=bool(request.data.get("include_closed")),
            )
        except ValidationError as exc:
            return Response(
                exc.detail if hasattr(exc, "detail") else str(exc),
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(
            {"detail": "تم إرسال الرسالة.", "sent": sent},
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["post"], url_path="notice")
    def notice(self, request, pk=None):
        """رسالةٌ إلى المتقدّم يقرؤها في صفحة متابعته."""
        applicant = self.get_object()
        try:
            update = publish_applicant_notice(
                applicant=applicant,
                body=request.data.get("body") or "",
                link=request.data.get("link") or "",
                phone=request.data.get("phone") or "",
                actor=request.user,
            )
        except ValidationError as exc:
            return Response(
                exc.detail if hasattr(exc, "detail") else str(exc),
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(
            JobApplicantUpdateSerializer(update).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["post"], url_path="transition-status")
    def transition_status(self, request, pk=None):
        applicant = self.get_object()
        target_status = request.data.get("status")
        if not target_status:
            return Response({"status": "الحالة المستهدفة مطلوبة."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            applicant = transition_applicant_status(
                applicant=applicant,
                target_status=target_status,
                actor=request.user,
            )
        except ValidationError as exc:
            return Response(exc.detail if hasattr(exc, "detail") else str(exc), status=status.HTTP_400_BAD_REQUEST)
        return Response(self.get_serializer(applicant).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"])
    def rate(self, request, pk=None):
        applicant = self.get_object()
        rating = request.data.get("rating")
        notes = request.data.get("notes")
        try:
            applicant = rate_applicant(applicant=applicant, rating=rating, notes=notes)
        except ValidationError as exc:
            return Response(exc.detail if hasattr(exc, "detail") else str(exc), status=status.HTTP_400_BAD_REQUEST)
        return Response(self.get_serializer(applicant).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"])
    def invite(self, request, pk=None):
        applicant = self.get_object()
        raw_hours = request.data.get("expires_in_hours", 72)
        if raw_hours is None or raw_hours == "":
            raw_hours = 72
        try:
            expires_in_hours = int(raw_hours)
        except (ValueError, TypeError):
            return Response(
                {"expires_in_hours": "مدة الصلاحية يجب أن تكون عدداً صحيحاً بالساعات بين 1 و168."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not 1 <= expires_in_hours <= 168:
            return Response(
                {"expires_in_hours": "مدة الصلاحية يجب أن تكون بين 1 و168 ساعة (أسبوع كحد أقصى)."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            invitation, raw_token = create_applicant_invitation(
                applicant=applicant,
                created_by=request.user,
                expires_in_hours=expires_in_hours,
                # ‏#214-د: اختياريّان — دعوةٌ بلا شرحٍ تبقى دعوةً صالحة، فلا
                # تُكسَر نداءاتٌ قائمةٌ ولا تُفرَض كتابةٌ على من لا شيءَ عنده.
                note=request.data.get("note") or "",
                contact_phone=request.data.get("contact_phone") or "",
            )
        except ValidationError as exc:
            return Response(
                exc.detail if hasattr(exc, "detail") else str(exc),
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                "detail": "تم إصدار رابط الدعوة بنجاح.",
                "invitation_id": invitation.pk,
                "token": raw_token,
                "invite_url": invitation_public_url(raw_token),
                "expires_at": invitation.expires_at.isoformat(),
                "applicant_id": applicant.pk,
                # يعودان في الردّ ليرى المُصدِرُ ما سيقرؤه المدعوُّ بالضبط —
                # بعد القصّ والتشذيب، لا كما كتبه في الحقل.
                "note": invitation.note,
                "contact_phone": invitation.contact_phone,
            },
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["get"])
    def cv(self, request, pk=None):
        """السيرةُ خلف صلاحية، **ورابطُ التخزين لا يغادر الخادم**.

        **بايتاتٌ لا إعادةُ توجيه**: ترويسةُ `Location` **هي** رابطُ التخزين
        حرفيّاً، فالردُّ يحمل ما تقول المواصفةُ إنّه «لا يُسلَّم بأيّ حال»، ويبقى
        في سجلّ المتصفّح صالحاً للنسخ بعد انتهاء الجلسة — والرابطُ عند المزوّد
        **هو** الصلاحية، فتسليمُه تسليمٌ دائم. هذا العيبُ وقع في `employee_ops`
        وأُصلح هناك بالنمط نفسِه، فلا يُعاد هنا.
        """
        applicant = self.get_object()
        if not applicant.cv_url:
            raise Http404("لا توجد سيرة ذاتية لهذا المتقدم.")

        safe_name = (applicant.cv_name or "cv").replace('"', "").replace("\\", "")
        # ‏**النسخةُ المشتركة**: كان هنا نظيرُ شيفرةِ `employee_ops` حرفيّاً — بما
        # فيها `except RequestException` التي تبتلع منعَ التخزين وتردّ خمسمئة.
        return stream_stored_asset(
            applicant.cv_url,
            filename=safe_name,
            content_type_fallback=guess_cv_content_type(applicant.cv_url),
            owner="platform_job_applicant_cv",
            owner_pk=applicant.pk,
        )


class PlatformStaffCapabilitiesView(APIView):
    """قدراتُ المستخدم الحاليّ على المنصّة — لتعرف الواجهةُ أيَّ بابٍ تُظهر له (م٨-ب).

    **خارج `/api/platform/` عمداً**: ذلك الجذرُ يردّ 403 لكلّ من ليس سوبر أدمن،
    وحارسُه يعدّ مساراتِه كلَّها، وهذا سؤالٌ يطرحه **كلُّ** مستخدمٍ عن نفسه. وبدونه
    لا تعرف الواجهةُ أنّ مسؤولَ التوظيف — وليس سوبر أدمن — له شاشةٌ يدخلها، فيبقى
    الدورُ الذي بُني له الاستثناءُ الوحيدُ بلا باب: حمولةُ المصادقة تسكن `hr` التي
    يمنعها حارسُ العزل من استيراد هذه الوحدة.

    يُجيب عن المستخدم نفسِه وحدَه ولا يقبل معرّفاً من الطلب.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        return Response(
            {
                "is_platform_admin": bool(IsPlatformAdmin().has_permission(request, self)),
                "is_platform_recruiter": bool(is_platform_recruiter(user)),
                "is_platform_employee": bool(is_platform_employee(user)),
            },
            status=status.HTTP_200_OK,
        )


class PlatformMeetingViewSet(viewsets.ReadOnlyModelViewSet):
    """اجتماعاتُ المنصّة — إنشاءٌ ودعوةٌ وبتٌّ لمدير العمليات، ودخولٌ واعتذارٌ للموظّف (211-F).

    **النطاقُ يفرّق بين جمهورين تحت حارسٍ واحد** كـ`PerformanceReviewRequestViewSet`:
    المديرُ يرى كلَّ الاجتماعات بحكم موقعه، والموظّفُ يرى اجتماعاتِه المدعوَّ إليها
    وحدَها — مشتقّةً من صفوف الحضور (`attendances__employee__user`) لا من معاملٍ
    في الطلب، فلا سبيل لتمرير اجتماعِ زميلٍ والوصول إليه.
    """

    permission_classes = [IsPlatformOperationsStaff | IsPlatformOperationsManager]
    serializer_class = PlatformMeetingSerializer
    queryset = PlatformMeeting.objects.all().order_by("-start")

    def get_queryset(self):
        qs = super().get_queryset()
        if IsPlatformOperationsManager().has_permission(self.request, self):
            return qs
        return qs.filter(attendances__employee__user=self.request.user).distinct()

    def _require_manager(self, request):
        if not IsPlatformOperationsManager().has_permission(request, self):
            return Response(
                {"detail": "هذا الإجراء متاح لمدير العمليات وحده.", "code": "manager_only"},
                status=status.HTTP_403_FORBIDDEN,
            )
        return None

    def _current_employee(self, request):
        employee = PlatformEmployee.objects.filter(user=request.user).first()
        if employee is None:
            return None, Response(
                {"detail": "لا ملفَّ موظّف منصّةٍ مرتبطٌ بحسابك.", "code": "not_a_platform_employee"},
                status=status.HTTP_403_FORBIDDEN,
            )
        return employee, None

    @action(detail=False, methods=["post"], url_path="create")
    def create_meeting(self, request):
        """إنشاءُ اجتماعٍ — مدير العمليات وحده («أنشئ اجتماع كسوبر أدمن»)."""
        denial = self._require_manager(request)
        if denial is not None:
            return denial
        payload = CreatePlatformMeetingSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            meeting = create_platform_meeting(created_by=request.user, **payload.validated_data)
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(meeting).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="update")
    def update_meeting(self, request, pk=None):
        """تعديلُ حقول اجتماعٍ أساسيّة — لا الحالة؛ الإلغاءُ من `cancel` وحدها."""
        denial = self._require_manager(request)
        if denial is not None:
            return denial
        payload = UpdatePlatformMeetingSerializer(data=request.data, partial=True)
        payload.is_valid(raise_exception=True)
        try:
            meeting = update_platform_meeting(meeting=self.get_object(), **payload.validated_data)
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(meeting).data)

    @action(detail=True, methods=["post"], url_path="cancel")
    def cancel(self, request, pk=None):
        """إلغاءُ اجتماعٍ — يرفض بعدها الدخولَ والاعتذارَ الجديد (رقابةٌ في الخدمة لا النموذج)."""
        denial = self._require_manager(request)
        if denial is not None:
            return denial
        meeting = cancel_platform_meeting(meeting=self.get_object(), actor=request.user)
        return Response(self.get_serializer(meeting).data)

    @action(detail=True, methods=["post"], url_path="invite")
    def invite(self, request, pk=None):
        """تحديدُ قائمة المدعوّين — يُنشئ صفوفَ حضورٍ «غائب» افتراضيّةً، idempotent."""
        denial = self._require_manager(request)
        if denial is not None:
            return denial
        payload = InviteToMeetingSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            meeting = invite_employees_to_meeting(
                meeting=self.get_object(), employee_ids=payload.validated_data["employees"],
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(meeting).data)

    @action(detail=True, methods=["get"], url_path="attendance")
    def attendance(self, request, pk=None):
        """دفترُ الحضور الكامل — «كلّه محفوظ» الذي طلبه المالك؛ مدير العمليات وحده."""
        denial = self._require_manager(request)
        if denial is not None:
            return denial
        rows = (
            self.get_object().attendances
            .select_related("employee__user", "excuse_decided_by")
            .order_by("employee__user__username")
        )
        return Response(PlatformMeetingAttendanceSerializer(rows, many=True).data)

    @action(detail=True, methods=["post"], url_path="decide-excuse")
    def decide_excuse(self, request, pk=None):
        """بتُّ المدير في عذرٍ معلّق — قبولاً أو رفضاً، مدير العمليات وحده."""
        denial = self._require_manager(request)
        if denial is not None:
            return denial
        payload = DecideMeetingExcuseSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        attendance = PlatformMeetingAttendance.objects.filter(
            pk=payload.validated_data["attendance"], meeting=self.get_object(),
        ).first()
        if attendance is None:
            return Response(
                {"detail": "صفُّ الحضور غير موجود في هذا الاجتماع.", "code": "attendance_not_found"},
                status=status.HTTP_404_NOT_FOUND,
            )
        try:
            updated = decide_meeting_excuse(
                attendance=attendance, accepted=payload.validated_data["accepted"], actor=request.user,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(PlatformMeetingAttendanceSerializer(updated).data)

    @action(detail=True, methods=["post"], url_path="check-in")
    def check_in(self, request, pk=None):
        """«يحطّ دخول» — تسجيلُ الحضور وإرجاعُ رابط الاجتماع معاً، فعلٌ واحدٌ لا فعلين.

        الموظّفُ يُشتقّ من الجلسة (`request.user`) لا من معاملٍ يمكن تزويرُه، فلا
        سبيل لتسجيل حضورٍ باسم زميل. و`get_object()` هنا محكومٌ بـ`get_queryset()`
        المضيَّقة فوق: اجتماعٌ لم يُدعَ إليه الموظّفُ يردّ 404 قبل بلوغ الخدمة أصلاً.
        """
        employee, denial = self._current_employee(request)
        if denial is not None:
            return denial
        meeting = self.get_object()
        try:
            attendance = check_in_to_meeting(meeting=meeting, employee=employee)
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response({
            "status": attendance.status,
            "checked_in_at": attendance.checked_in_at,
            "meeting_link": meeting.meeting_link,
        })

    @action(detail=True, methods=["post"], url_path="excuse")
    def excuse(self, request, pk=None):
        """اعتذارُ الموظّف — نفسُ اشتقاقِ الهويّة والنطاق أعلاه بالضبط."""
        employee, denial = self._current_employee(request)
        if denial is not None:
            return denial
        payload = SubmitMeetingExcuseSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            attendance = submit_meeting_excuse(
                meeting=self.get_object(), employee=employee, note=payload.validated_data["note"],
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(PlatformMeetingAttendanceSerializer(attendance).data)


# ==============================================================================
# مهامّ موظّفي المنصّة وملاحظاتُهم (212-E)
# ==============================================================================


def _current_platform_employee(request):
    """ملفُّ موظّف المنصّة للمستخدم الحاليّ — أو 403 صريح، كنمط `PlatformMeetingViewSet`."""
    employee = PlatformEmployee.objects.filter(user=request.user).first()
    if employee is None:
        return None, Response(
            {"detail": "لا ملفَّ موظّف منصّةٍ مرتبطٌ بحسابك.", "code": "not_a_platform_employee"},
            status=status.HTTP_403_FORBIDDEN,
        )
    return employee, None


#: بوادئُ تجعل خليّةَ CSV **صيغةً** في إكسل وLibreOffice لا نصّاً.
_CSV_FORMULA_LEAD = ("=", "+", "-", "@")


def _csv_safe(value):
    """اسمُ متقدّمٍ يبدأ بـ`=` ليس صيغةً — ولا يُنفَّذ عند فتح الملفّ.

    الاسمُ يكتبه المتقدّمُ نفسُه في نموذج التوظيف، ويخرج هنا إلى ملفٍّ يفتحه
    مسؤولُ التوظيف بنقرة. والتهريبُ بمسافةٍ سابقةٍ يشوّه النصّ؛ فالفاصلةُ
    العلويّةُ هي ما يتعارف عليه الجدولان لإبقاء الخليّة نصّاً.
    """
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(_CSV_FORMULA_LEAD) else text


def _thread_event_is_visible_to(event: dict, *, employee_id: int) -> bool:
    """ماذا يرى الموظّفُ من ملفِّ المهمّة (#213-ب).

    القاعدةُ واحدةٌ مكتوبةٌ مرّةً: ما لا صاحبَ له فهو للجميع (شرحُ المدير)، وما له
    صاحبٌ فلصاحبه وللمدير. وملاحظةُ المدير تزيد شرطاً: `MANAGER_ONLY` لا تُرى ولو
    كانت عن هذا الموظّف نفسِه — وهي أوّلُ شكوى في #212 وما زالت القاعدة.
    """
    if event["type"] == "manager_note":
        if event.get("visibility") == PlatformEmployeeNote.VISIBILITY_MANAGER_ONLY:
            return False
    owner = event.get("employee")
    return owner is None or owner == employee_id


class PlatformTaskViewSet(viewsets.ReadOnlyModelViewSet):
    """مهامُّ منصّةٍ — إنشاءٌ لمدير العمليات وحده، ومطالبةُ مهامّ المجمَع للموظّف (212-E).

    **لا تُخلَط بـ`employee_ops.Task`**: تلك مهامُّ موظّفي شركةِ زبونٍ (`tenant`
    FK)، وهذه مهامُّ فريق كترا الداخليّ — استثناءٌ من قاعدة `tenant FK` كنظيرَتها
    `PlatformEmployee`. القراءةُ للموظّف مضيَّقةٌ على إسناداته ومهامِّ المجمَع
    المفتوحة وحدها؛ `get_queryset` بلا هذا التضييق يُري الموظّفَ مهامَّ زملائه.
    """

    permission_classes = [IsPlatformOperationsManager | IsPlatformOperationsStaff]
    serializer_class = PlatformTaskSerializer
    # عددُ المطالبين بمهمّةِ المجمَع **باستعلامٍ فرعيٍّ مستقلٍّ عن مرشّح النطاق**.
    # و`Count("assignments")` يصحّ هنا اليومَ لأنّ جانغو يفتح وصلةً جديدةً لفلترٍ
    # يأتي **بعد** `annotate` على علاقةٍ متعدّدة — أي أنّ صحّةَ الرقم معلَّقةٌ على
    # ترتيبِ سطرين في ملفّين: هذا، وفلترُ النطاق في `get_queryset` أدناه. فلو
    # قُدِّم الفلترُ يوماً صار العدُّ عدَّ إسنادِ المستدعي وحدَه — رقمٌ يبدو سليماً
    # ولا يسقط له اختبارُ نطاق. والاستعلامُ الفرعيُّ لا يعتمد على ذلك الترتيب،
    # وهو استعلامٌ واحدٌ لا غير (محروسٌ في `test_platform_tasks.py`).
    queryset = (
        PlatformTask.objects.select_related("created_by")
        # شرحُ المدير يخرج مع كلّ بطاقة (#213-ب)، فجلبُه مسبقاً استعلامٌ واحدٌ
        # للقائمة كلِّها بدل واحدٍ لكلّ صفّ. و`to_attr` يجعل المُسلسِلَ يعرف أنّ
        # القائمةَ جاهزةٌ فلا يستعلم من جديد.
        .prefetch_related(
            Prefetch(
                "attachments",
                queryset=PlatformTaskAttachment.objects.filter(
                    kind=PlatformTaskAttachment.Kind.BRIEF
                ).select_related("employee__user", "uploaded_by"),
                to_attr="brief_attachment_rows",
            )
        )
        .annotate(
            claimed_count_annotated=Coalesce(
                Subquery(
                    PlatformTaskAssignment.objects.filter(task=OuterRef("pk"))
                    .order_by().values("task").annotate(total=Count("id")).values("total"),
                    output_field=IntegerField(),
                ),
                Value(0),
            )
        )
        .order_by("-created_at")
    )

    def get_queryset(self):
        qs = super().get_queryset()
        if IsPlatformOperationsManager().has_permission(self.request, self):
            return qs
        return qs.filter(
            Q(assignments__employee__user=self.request.user) | Q(audience=PlatformTask.AUDIENCE_OPEN)
        ).distinct()

    @action(detail=False, methods=["post"], url_path="create")
    def create_task(self, request):
        """إنشاءُ مهمّةٍ — مدير العمليات وحده («بنفس الطريقة القديمة» على مستوى الشركة)."""
        if not IsPlatformOperationsManager().has_permission(request, self):
            return Response(
                {"detail": "إنشاءُ المهامّ متاحٌ لمدير العمليات وحده.", "code": "manager_only"},
                status=status.HTTP_403_FORBIDDEN,
            )
        payload = CreatePlatformTaskSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            task = create_platform_task(actor=request.user, **payload.validated_data)
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(task).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="claim")
    def claim(self, request, pk=None):
        """مطالبةُ الموظّف بمهمّةِ مجمَع — `get_object()` محكومٌ بالنطاق أعلاه فلا يُطالَب بمهمّةٍ مُسندةٍ أصلاً."""
        employee, denial = _current_platform_employee(request)
        if denial is not None:
            return denial
        try:
            assignment = claim_platform_task(task=self.get_object(), employee=employee)
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(PlatformTaskAssignmentSerializer(assignment).data, status=status.HTTP_201_CREATED)

    #: مجلّدُ مرفقات المهامّ في التخزين — مستقلٌّ عن مجلّدات الشركات: هذه ملفّاتُ
    #: فريق كترا الداخليّ لا ملفّاتُ زبون.
    ATTACHMENT_FOLDER = "ktra_platform_task_files"

    @action(
        detail=True, methods=["post"], url_path="attachments",
        parser_classes=[MultiPartParser, FormParser], throttle_classes=[MediaUploadThrottle],
    )
    def upload_attachment(self, request, pk=None):
        """رفعُ ملفٍّ على المهمّة وتسجيلُ صفِّه في العمليّة نفسِها (#213-ب).

        `tenant=None` مقصودٌ كما في صورة الموظّف (211-Q): ملفُّ مهمّةٍ داخليّةٍ
        ليس أصلاً لأيّ شركة، ولو مرّ بالنقطة العامّة `/api/media/upload/` لحُمِّلت
        شركةٌ بريئةٌ بايتاتِه في نشرٍ أحاديّ الشركة.

        **والدورُ يُشتقّ من الفاعل لا يُرسَل معه**: المديرُ يرفع شرحاً (`brief`)،
        والموظّفُ يرفع ملفَّ عملٍ (`work`) على مهمّةٍ مُسندةٍ له — ولو لم يقبلها
        بعد، وهو نصُّ الطلب حرفيّاً. قبولُ `kind` من الشبكة كان سيجعل موظّفاً
        يكتب «شرحَ المدير» على مهمّةٍ يراها زملاؤه.
        """
        task = self.get_object()
        payload = UploadPlatformTaskAttachmentSerializer(data=request.data)
        payload.is_valid(raise_exception=True)

        upload = request.FILES.get("file")
        if upload is None:
            return Response(
                {"detail": "حقل file مطلوب.", "code": "missing_file"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        is_manager = IsPlatformOperationsManager().has_permission(request, self)
        if is_manager:
            kind, employee = PlatformTaskAttachment.Kind.BRIEF, None
        else:
            employee, denial = _current_platform_employee(request)
            if denial is not None:
                return denial
            kind = PlatformTaskAttachment.Kind.WORK
            # **يُرفَض قبل البايتات لا بعدها**: مهمّةُ المجمَع يراها كلُّ موظّفٍ،
            # فبلا هذا السطر يصير رقمُ أيّ مهمّةٍ في العنوان باباً يُرفَع منه ملفٌّ
            # إلى حساب التخزين ثمّ يُرفَض صفُّه — الرفضُ يحفظ الجدول ولا يستردّ
            # البايتات. والقاعدةُ نفسُها تُنادى ثانيةً داخلَ `attach_to_platform_task`.
            try:
                assert_platform_task_is_assigned_to(task=task, employee=employee)
            except PlatformOpsError as exc:
                return _service_error(exc)

        try:
            url = upload_media_file(
                upload, folder=self.ATTACHMENT_FOLDER, tenant=None, uploaded_by=request.user,
            )
        except MediaUploadError as exc:
            return Response({"detail": exc.detail, "code": "upload_failed"}, status=exc.status_code)

        try:
            attachment = attach_to_platform_task(
                task=task,
                actor=request.user,
                url=url,
                kind=kind,
                name=payload.validated_data["name"] or getattr(upload, "name", ""),
                content_type=getattr(upload, "content_type", "") or "",
                employee=employee,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(
            PlatformTaskAttachmentSerializer(attachment).data, status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["get"], url_path=r"attachments/(?P<attachment_id>\d+)/download")
    def download_attachment(self, request, pk=None, attachment_id=None):
        """تمريرُ بايتات المرفق — **لا إعادةُ توجيهٍ إلى التخزين**.

        نفسُ قاعدة السيرة الذاتيّة: ترويسةُ `Location` هي رابطُ التخزين حرفيّاً،
        وهو صلاحيّةٌ بذاته. والتمريرُ يمرّ بـ`core.media_views.stream_stored_asset`
        فيُشخَّص فشلُ المزوّد كما هو (رفضُ تخزينٍ ٥٠٢، ملفٌّ ذهب ٤٠٤، مهلةٌ ٥٠٤)
        بدل خمسمئةٍ عمياء.
        """
        task = self.get_object()
        attachment = task.attachments.filter(pk=attachment_id).first()
        if attachment is None:
            # **يُبحَث داخل المهمّة لا في الجدول كلِّه**: معرّفٌ من مهمّةٍ أخرى كان
            # ليُقرأ من هنا رغم أنّ نطاقَ `get_object` يحرس المهمّةَ وحدَها.
            return Response(
                {"detail": "لا مرفقَ بهذا المعرّف في هذه المهمّة.", "code": "attachment_not_found"},
                status=status.HTTP_404_NOT_FOUND,
            )
        if not IsPlatformOperationsManager().has_permission(request, self):
            employee, denial = _current_platform_employee(request)
            if denial is not None:
                return denial
            # الشرحُ للجميع، وملفُّ الموظّف له وللمدير — لا لزميلٍ على المهمّة نفسِها.
            if attachment.kind != PlatformTaskAttachment.Kind.BRIEF and attachment.employee_id != employee.pk:
                return Response(
                    {"detail": "هذا المرفقُ ليس لك.", "code": "not_your_attachment"},
                    status=status.HTTP_403_FORBIDDEN,
                )
        return stream_stored_asset(
            attachment.url,
            filename=attachment.name or f"task-{task.pk}-file",
            content_type_fallback=attachment.content_type or "application/octet-stream",
            owner="platform_task_attachment",
            owner_pk=attachment.pk,
        )

    @action(detail=True, methods=["get"], url_path="thread")
    def thread(self, request, pk=None):
        """ملفُّ المهمّة الكامل — حديثٌ واحدٌ مرتَّبٌ بدل أربع شاشات (#213-ب).

        **والترشيحُ بالرائي هنا لا في الخدمة**: الخدمةُ تجمع التاريخَ كلَّه لأنّها
        تُنادى من بابٍ آخر غداً، وهذا البابُ وحدَه يعرف من يسأل. المديرُ يرى كلَّ
        شيء؛ والموظّفُ يرى الشرحَ وملفّاتِه وملاحظاتِه وتسليماتِه ومراجعاتِها،
        وملاحظاتِ المدير الموجَّهةَ إليه والمعلَنةَ له (`visibility=EMPLOYEE`).
        """
        task = self.get_object()
        events = platform_task_thread(task)
        if not IsPlatformOperationsManager().has_permission(request, self):
            employee, denial = _current_platform_employee(request)
            if denial is not None:
                return denial
            events = [
                event for event in events
                if _thread_event_is_visible_to(event, employee_id=employee.pk)
            ]
        return Response({"task": task.pk, "events": events})

    @action(detail=False, methods=["get"], url_path="board")
    def board(self, request):
        """من معه ماذا — لوحُ المدير. عدٌّ في القاعدة لا في المتصفّح."""
        if not IsPlatformOperationsManager().has_permission(request, self):
            return Response(
                {"detail": "لوحُ المهامّ متاحٌ لمدير العمليات وحده.", "code": "manager_only"},
                status=status.HTTP_403_FORBIDDEN,
            )
        return Response({"rows": platform_task_board()})


class PlatformTaskAssignmentViewSet(viewsets.ReadOnlyModelViewSet):
    """إسناداتُ مهامّ المنصّة — قبولٌ وتسليمٌ للموظّف صاحب الإسناد وحده.

    ملكيّةٌ صريحةٌ في الأفعال لا في `permission_classes` وحدها: مديرٌ يملك صفَّ
    موظّفٍ صدفةً لا يقبل ولا يسلّم إسنادَ غيره — الفاعلُ يجب أن يكون
    `assignment.employee.user` بعينه.
    """

    permission_classes = [IsPlatformOperationsManager | IsPlatformOperationsStaff]
    serializer_class = PlatformTaskAssignmentSerializer
    queryset = (
        PlatformTaskAssignment.objects
        .select_related("task", "employee", "employee__user")
        .order_by("-offered_at")
    )

    def get_queryset(self):
        qs = super().get_queryset()
        if not IsPlatformOperationsManager().has_permission(self.request, self):
            # **التضييقُ أوّلاً**: المرشِّحُ أدناه يختار موظّفاً ولا يمنح رؤية،
            # فلو استبدل مجموعةَ الاستعلام بدل أن يضيّقها لقرأ موظّفٌ إسنادات
            # زميله بمعرّفٍ في العنوان (درسُ `?employee=` في 212-J).
            qs = qs.filter(employee__user=self.request.user)
        raw = self.request.query_params.get("employee")
        if raw:
            if not str(raw).isdigit():
                raise ValidationError({"employee": ["يجب أن يكون معرّف الموظّف رقماً صحيحاً."]})
            qs = qs.filter(employee_id=int(raw))
        return qs

    def _require_owner(self, request, assignment):
        if assignment.employee.user_id != request.user.id:
            return Response(
                {"detail": "هذا الإسنادُ ليس لك.", "code": "not_your_assignment"},
                status=status.HTTP_403_FORBIDDEN,
            )
        return None

    @action(detail=True, methods=["post"], url_path="accept")
    def accept(self, request, pk=None):
        assignment = self.get_object()
        denial = self._require_owner(request, assignment)
        if denial is not None:
            return denial
        try:
            updated = accept_platform_task_assignment(assignment=assignment, actor=request.user)
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(updated).data)

    @action(detail=True, methods=["post"], url_path="submit")
    def submit(self, request, pk=None):
        assignment = self.get_object()
        denial = self._require_owner(request, assignment)
        if denial is not None:
            return denial
        payload = SubmitPlatformTaskSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            submission = submit_platform_task(
                assignment=assignment,
                actor=request.user,
                body=payload.validated_data["body"],
                attachment_ids=payload.validated_data["attachment_ids"],
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(PlatformTaskSubmissionSerializer(submission).data, status=status.HTTP_201_CREATED)


class PlatformTaskSubmissionViewSet(viewsets.ReadOnlyModelViewSet):
    """تسليماتُ مهامّ المنصّة — المراجعةُ لمدير العمليات وحده."""

    permission_classes = [IsPlatformOperationsManager | IsPlatformOperationsStaff]
    serializer_class = PlatformTaskSubmissionSerializer
    queryset = (
        PlatformTaskSubmission.objects
        .select_related("task", "employee", "employee__user", "reviewer")
        .order_by("-created_at")
    )

    def get_queryset(self):
        qs = super().get_queryset()
        if IsPlatformOperationsManager().has_permission(self.request, self):
            return qs
        return qs.filter(employee__user=self.request.user)

    @action(detail=True, methods=["post"], url_path="review")
    def review(self, request, pk=None):
        if not IsPlatformOperationsManager().has_permission(request, self):
            return Response(
                {"detail": "مراجعةُ التسليمات متاحةٌ لمدير العمليات وحده.", "code": "manager_only"},
                status=status.HTTP_403_FORBIDDEN,
            )
        payload = ReviewPlatformTaskSubmissionSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            updated = review_platform_task_submission(
                submission=self.get_object(), actor=request.user, **payload.validated_data,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(updated).data)


class PlatformEmployeeNoteViewSet(viewsets.ReadOnlyModelViewSet):
    """ملاحظاتُ السوبر أدمن على موظّفي المنصّة — يكتبها المدير، ويقرأ الموظّفُ ما `visibility=EMPLOYEE` له وحده.

    الشكوى الأولى في #212 كانت أنّ الموظّفَ رأى ملاحظاتِ تطويرٍ ليست له؛
    `MANAGER_ONLY` مستبعَدةٌ من قائمة الموظّف صراحةً، لا مضمَّنةً بالخطأ.
    """

    permission_classes = [IsPlatformOperationsManager | IsPlatformOperationsStaff]
    serializer_class = PlatformEmployeeNoteSerializer
    queryset = (
        PlatformEmployeeNote.objects
        .select_related("author", "employee", "task")
        .order_by("-created_at")
    )

    def get_queryset(self):
        qs = super().get_queryset()
        if not IsPlatformOperationsManager().has_permission(self.request, self):
            qs = qs.filter(
                employee__user=self.request.user,
                visibility=PlatformEmployeeNote.VISIBILITY_EMPLOYEE,
            )
        # ‏`?employee=` — **ترشيحٌ في الخادم لا في الشاشة.** درجُ ملفِّ الموظّف
        # يسأل عن ملاحظاتِ موظّفٍ واحد؛ وبلا هذا المرشّح كان عليه أن يجلب
        # ملاحظاتِ **كلِّ** الموظّفين ويُسقِط ما ليس له في المتصفّح — حمولةٌ تكبر
        # بعدد فريق كترا كلِّه لعرضِ سطرَين، ونصُّ ملاحظةٍ عن زميلٍ يعبر الشبكةَ
        # بلا داعٍ. ولا يوسّع المرشّحُ الرؤيةَ: يُطبَّق **بعد** تضييق غير المدير.
        raw = self.request.query_params.get("employee")
        if raw:
            if not str(raw).isdigit():
                # قيمةٌ غير رقميّة تصل `filter(employee_id=…)` فترفع `ValueError`
                # فيصير خطأَ خادمٍ 500 على مُعامِلٍ خاطئ — ٤٠٠ هي الجواب.
                raise ValidationError({"employee": ["يجب أن يكون معرّف الموظّف رقماً صحيحاً."]})
            qs = qs.filter(employee_id=int(raw))
        # ‏`?task=` — خيطُ الحديث على مهمّةٍ بعينها في درج تفصيلها (212-M1).
        # ويُطبَّق **بعد** تضييق غير المدير كنظيره، فلا يوسّع رؤيةَ أحد.
        raw_task = self.request.query_params.get("task")
        if raw_task:
            if not str(raw_task).isdigit():
                raise ValidationError({"task": ["يجب أن يكون معرّف المهمّة رقماً صحيحاً."]})
            qs = qs.filter(task_id=int(raw_task))
        return qs

    @action(detail=False, methods=["post"], url_path="create")
    def create_note(self, request):
        if not IsPlatformOperationsManager().has_permission(request, self):
            return Response(
                {"detail": "كتابةُ ملاحظاتٍ على الموظّفين متاحةٌ لمدير العمليات وحده.", "code": "manager_only"},
                status=status.HTTP_403_FORBIDDEN,
            )
        payload = CreatePlatformEmployeeNoteSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        employee = PlatformEmployee.objects.filter(pk=payload.validated_data["employee"]).first()
        if employee is None:
            return Response(
                {"detail": "موظّفُ المنصّة غير موجود.", "code": "employee_not_found"},
                status=status.HTTP_404_NOT_FOUND,
            )
        task = None
        task_id = payload.validated_data.get("task")
        if task_id is not None:
            task = PlatformTask.objects.filter(pk=task_id).first()
            if task is None:
                return Response(
                    {"detail": "المهمّةُ غير موجودة.", "code": "task_not_found"},
                    status=status.HTTP_404_NOT_FOUND,
                )
        try:
            note = add_platform_employee_note(
                employee=employee,
                author=request.user,
                body=payload.validated_data["body"],
                visibility=payload.validated_data["visibility"],
                task=task,
            )
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(note).data, status=status.HTTP_201_CREATED)


class PlatformWorkspaceNoteViewSet(viewsets.ReadOnlyModelViewSet):
    """ملاحظاتُ مساحة عمل الموظّف — يكتبها ويقرأ ملاحظاتِه هو وحدَه؛ عمومية أو على مهمّةٍ مُسندةٍ له."""

    permission_classes = [IsPlatformOperationsManager | IsPlatformOperationsStaff]
    serializer_class = PlatformWorkspaceNoteSerializer
    queryset = (
        PlatformWorkspaceNote.objects
        .select_related("employee", "employee__user", "task")
        .order_by("-created_at")
    )

    def get_queryset(self):
        qs = super().get_queryset()
        if IsPlatformOperationsManager().has_permission(self.request, self):
            return qs
        return qs.filter(employee__user=self.request.user)

    @action(detail=False, methods=["post"], url_path="create")
    def create_note(self, request):
        employee, denial = _current_platform_employee(request)
        if denial is not None:
            return denial
        payload = CreatePlatformWorkspaceNoteSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        task = None
        task_id = payload.validated_data.get("task")
        if task_id is not None:
            task = PlatformTask.objects.filter(pk=task_id).first()
            if task is None:
                return Response(
                    {"detail": "المهمّةُ غير موجودة.", "code": "task_not_found"},
                    status=status.HTTP_404_NOT_FOUND,
                )
        try:
            note = add_platform_workspace_note(employee=employee, body=payload.validated_data["body"], task=task)
        except PlatformOpsError as exc:
            return _service_error(exc)
        return Response(self.get_serializer(note).data, status=status.HTTP_201_CREATED)


class ApplicantMeetingViewSet(viewsets.ReadOnlyModelViewSet):
    """اجتماعاتُ المتقدّمين — تبويبٌ رابعٌ على شاشة التوظيف المنصّيّ (212-S1).

    البابُ `IsPlatformRecruiter` نفسُه الذي يفتح بقيّةَ الشاشة (والسوبر أدمن
    يمرّ منه) — لا بابٌ رابعٌ يُحرس لتبويبٍ في شاشةٍ محروسةٍ أصلاً. وبادئةُ
    المسار مُعلَنةٌ في `PlatformRecruiterRouteScopeTest.HIRING_PREFIXES`، وبلا
    ذلك يسقط جردُ المسارات — وهو ما يجب أن يفعل.

    **قراءةٌ وأفعالٌ لا CRUD**، كنظيرِه `JobApplicantViewSet`: الكتابةُ تمرّ
    بالخدمات حيث القواعدُ (النافذةُ، وهويّةُ الحاضر الواحدة، و«لم يُوظَّف بعد»)،
    فلا يفتح مُسلسِلٌ قابلٌ للكتابة بابَ تجاوزها.
    """

    permission_classes = [IsPlatformRecruiter]
    serializer_class = ApplicantMeetingSerializer

    def get_queryset(self):
        qs = (
            ApplicantMeeting.objects.select_related("created_by")
            .prefetch_related("attendees__applicant__job")
            .order_by("-start", "-id")
        )
        status_filter = self.request.query_params.get("status")
        if status_filter:
            qs = qs.filter(status=status_filter)
        return qs

    @action(detail=False, methods=["post"], url_path="create")
    def create_meeting(self, request):
        meeting = create_applicant_meeting(
            actor=request.user,
            title=request.data.get("title"),
            start=request.data.get("start"),
            end=request.data.get("end"),
            location=request.data.get("location") or "",
            agenda=request.data.get("agenda") or "",
            notes=request.data.get("notes") or "",
        )
        return Response(self.get_serializer(meeting).data, status=status.HTTP_201_CREATED)

    #: ما يقبله `update` من العميل — **قائمةٌ صريحةٌ لا `**request.data`**:
    #: نثرُ حمولةٍ من الشبكة على وسائطَ مسمّاة يجعل مفتاحاً اسمُه `meeting`
    #: يصطدم بالوسيط نفسِه، فيردّ الخادمُ خمسمئةً على طلبٍ مشوّهٍ مكانُه أربعمئة.
    EDITABLE_MEETING_FIELDS = ("title", "agenda", "location", "notes", "start", "end", "status")

    @action(detail=True, methods=["post"], url_path="update")
    def update_meeting(self, request, pk=None):
        fields = {
            name: request.data[name]
            for name in self.EDITABLE_MEETING_FIELDS
            if name in request.data
        }
        meeting = update_applicant_meeting(meeting=self.get_object(), **fields)
        return Response(self.get_serializer(meeting).data)

    @action(detail=True, methods=["post"], url_path="attendees")
    def add_attendee(self, request, pk=None):
        add_meeting_attendee(
            meeting=self.get_object(),
            applicant_id=request.data.get("applicant"),
            guest_name=request.data.get("guest_name") or "",
        )
        # الاجتماعُ كاملاً لا الصفُّ وحدَه: الشاشةُ تعرض الجدولَ فتُحدَّثُ مرّةً.
        return Response(
            self.get_serializer(self.get_object()).data, status=status.HTTP_201_CREATED
        )

    @action(detail=True, methods=["post"], url_path="record")
    def record_attendee(self, request, pk=None):
        """تسجيلُ حضورِ شخصٍ وملاحظتِه — الفعلُ الأساسيُّ في هذه الشاشة."""
        meeting = self.get_object()
        attendee = meeting.attendees.filter(pk=request.data.get("attendee")).first()
        if attendee is None:
            # **يُبحَث داخلَ الاجتماع لا في الجدول كلِّه**: معرّفٌ من اجتماعٍ آخر
            # كان ليُكتَب عليه من هنا.
            return Response(
                {"attendee": "لا حاضرَ بهذا المعرّف في هذا الاجتماع."},
                status=status.HTTP_404_NOT_FOUND,
            )
        record_meeting_attendee(
            attendee=attendee,
            status=request.data.get("status"),
            note=request.data.get("note"),
        )
        return Response(self.get_serializer(self.get_object()).data)

    #: أعمدةُ ملفّ التصدير الثابتةُ قبل أعمدةِ الاجتماعات — مصدرٌ واحدٌ يقرؤه
    #: الرأسُ والصفُّ معاً، فلا ينزاح أحدُهما عن الآخر بإضافةِ عمودٍ في موضعٍ واحد.
    ATTENDANCE_EXPORT_LEADING_COLUMNS = (
        ("name", "الاسم"),
        ("attended", "حضر"),
        ("absent", "لم يحضر"),
        ("invited", "مدعوّ"),
        ("total", "إجمالي الدعوات"),
    )

    def _attendance_window(self, request) -> dict:
        """المصفوفةُ بحدودِ الطلب — والتاريخُ المشوَّهُ يُردّ 400 لا يُتجاهَل بصمت.

        و`parse_date` تفشل بوجهين لا بوجهٍ واحد: تعيد `None` لما لا يشبه تاريخاً
        («أمس»)، و**ترمي `ValueError`** لما يشبهه ولا يوجد (`2026-13-40`) — فهي
        تنادي `date.fromisoformat` وتدع خطأَها يمرّ. وبلا الوجهين معاً يصير
        شهرٌ ثالثَ عشرَ **خمسمئةً** في وجه المستخدم مكان أربعمئةٍ تقول له ما العطب.
        """
        bounds = {}
        for key, name in (("from", "date_from"), ("to", "date_to")):
            raw = (request.query_params.get(key) or "").strip()
            if not raw:
                continue
            try:
                parsed = parse_date(raw)
            except ValueError:
                parsed = None
            if parsed is None:
                raise ValidationError({key: "تاريخٌ غيرُ صالح — الصيغةُ YYYY-MM-DD."})
            bounds[name] = parsed
        return build_applicant_attendance_matrix(**bounds)

    @action(detail=False, methods=["get"], url_path="attendance-matrix")
    def attendance_matrix(self, request):
        """جدولُ الحضور: صفٌّ لكلّ شخصٍ وعمودٌ لكلّ اجتماع (#213-ج).

        **لا تسلسلَ عبر مُسلسِلِ الاجتماع**: هذه ليست قائمةَ اجتماعاتٍ بل إسقاطٌ
        مبنيٌّ في الخدمة، ولو مرّ بالمُسلسِل لحمل كلُّ عمودٍ حاضريه كاملين —
        وهو بالضبط ما تتجنّبه المصفوفة.
        """
        return Response(self._attendance_window(request))

    @action(detail=False, methods=["get"], url_path="attendance-matrix/export")
    def export_attendance_matrix(self, request):
        """نفسُ الجدول ملفَّ CSV — زرُّ «تصدير» في صورة المالك.

        `utf-8-sig` لا `utf-8`: إكسل على ويندوز يقرأ ملفّاً بلا BOM بترميز النظام
        فتصير العربيّةُ رموزاً، والملفُّ يبدو للمستخدم عطباً في المنصّة.
        """
        matrix = self._attendance_window(request)
        meetings = matrix["meetings"]

        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow([
            *[header for _key, header in self.ATTENDANCE_EXPORT_LEADING_COLUMNS],
            *[_csv_safe(meeting["title"]) for meeting in meetings],
        ])
        for row in matrix["rows"]:
            writer.writerow([
                *[_csv_safe(row[key]) for key, _header in self.ATTENDANCE_EXPORT_LEADING_COLUMNS],
                *[
                    # الخليّةُ الغائبةُ فراغٌ لا «لم يحضر» — من لم يُدعَ لا يُحسَب غائباً.
                    (row["cells"].get(str(meeting["id"])) or {}).get("status_display", "")
                    for meeting in meetings
                ],
            ])

        response = HttpResponse(
            buffer.getvalue().encode("utf-8-sig"), content_type="text/csv; charset=utf-8",
        )
        response["Content-Disposition"] = (
            f'attachment; filename="applicant-attendance-{matrix["from"]}-{matrix["to"]}.csv"'
        )
        return response

    @action(detail=True, methods=["post"], url_path="remove-attendee")
    def remove_attendee(self, request, pk=None):
        meeting = self.get_object()
        attendee = meeting.attendees.filter(pk=request.data.get("attendee")).first()
        if attendee is None:
            return Response(
                {"attendee": "لا حاضرَ بهذا المعرّف في هذا الاجتماع."},
                status=status.HTTP_404_NOT_FOUND,
            )
        attendee.delete()
        return Response(self.get_serializer(self.get_object()).data)
