"""خدمات عمليات المنصة (المراحل الأولى والثانية والثالثة والرابعة والخامسة والسادسة والسابعة والثامنة، والتذاكر 210-B و210-C و210-D).

ترتيب الأقفال الصارم لمنع التعارضات والـ Deadlocks على MySQL:
Tenant -> ServiceSubscriptionPolicy -> ServiceUnitCatalog -> PerformanceEvaluationPolicy
-> EmployeeCompensationPolicy -> IntegrationKey -> ServiceSubscription -> CompanyHealthCheck
-> CompanyHealthCheckItem -> CustomerAcquisition -> PlatformEmployee -> Engagement -> WorkOrder
-> WorkOrderDeliverable -> WorkOrderDocumentLink -> ServiceUsageEvent -> MonthlyCompensationClose
-> EmployeeSalaryLine -> AcquisitionCommissionLine -> UserCompanyMembership -> DailyRating -> JobPosting -> JobApplicantInvitation -> JobApplicant
ملاحظة: لا يُستعمل select_related مع select_for_update لتجنب قفل جداول غير مقصودة.
الوحدات: foundation (الأساس المشترك)، hiring (بوّابة التوظيف)، applicant_followup (متابعة المتقدّم)،
staff_tasks (مهامّ الموظفين)، task_files (ملفّ المهمّة)، applicant_meetings (اجتماعات المتقدّمين)،
eligibility (أهلية الاشتراك)، subscription_policies (سياسات الاشتراك)، subscriptions (دورة حياة الاشتراك)،
engagements (الارتباطات والموظفون)، subscription_billing (فوترة الاشتراكات)، compensation_policy (سياسة التعويض)،
wallet (المحفظة وإغلاق الشهر)، activity (النشاط والإشعارات وآخر ظهور)، dashboard (الشذوذات ولوحة العمليات)،
work_orders (أوامر العمل وتسليماتها)، integration_keys (مفاتيح القنوات واستقبال الطلبات)، performance (المقاييس والأداء)،
evaluation_policy (سياسة تقييم الأداء)، pilot_performance (أداء الـpilot)، daily_rating (التقييم اليومي وصحّة الخدمة)،
health_checks (فحص صحة الدفاتر)، acquisition (اكتساب العميل)، capacity (الطاقة والمستهدفات)، employee_profile (ملفّ الموظف وأهدافه)،
service_units (كتالوج وحدات الخدمة)، usage_ledger (دفتر الاستخدام)، profitability (ربحية العميل)، champions (أبطال KTRA)،
platform_meetings (اجتماعات المنصّة)، employee_queue (طابور الموظف)؛ الاعتماد باتجاهٍ واحد: foundation ثم ما يعتمد عليها.
"""

from django.utils import timezone

from .foundation import (
    logger,
    _UNSET,
    DEFAULT_SERVICE_PLAN,
    PlatformOpsError,
    IntegrationKeyError,
    IntegrationKeyConflict,
    WorkOrderError,
    WorkOrderTransitionError,
    EngagementError,
    EngagementConflict,
    DailyRatingError,
    DailyRatingConflict,
    BillingError,
    BillingConfigurationError,
    SubscriptionManagementError,
    SubscriptionManagementConflict,
    PerformanceEvaluationPolicyError,
    PerformanceEvaluationPolicyConflict,
    EmployeeCompensationPolicyError,
    EmployeeCompensationPolicyConflict,
    WalletError,
    WalletConflict,
    MonthCloseBlockedError,
    PlatformTaskError,
    BillingPeriodError,
    RatingTokenNotFound,
    RatingTokenGone,
    JobGone,
    InvitationGone,
    TrackingSessionExpired,
    ApplicantReplyClosed,
    is_platform_employee,
    build_user_identity_snapshot,
)

from .hiring import (
    APPLICANT_TRANSITIONS,
    is_platform_recruiter,
    create_platform_recruiter,
    revoke_platform_recruiter,
    create_job_posting,
    close_job_posting,
    reopen_job_posting,
    regenerate_job_posting_token,
    job_is_live,
    resolve_public_job,
    job_public_url,
    job_apply_url,
    invitation_public_url,
    submit_application,
    transition_applicant_status,
    rate_applicant,
)

from .applicant_followup import (
    TrackingDenied,
    TRACKING_DENIED_DETAIL,
    TRACKING_FAILURE_LIMIT,
    TRACKING_FAILURE_WINDOW_SECONDS,
    TRACKING_SESSION_MAX_AGE,
    TRACKING_SESSION_SALT,
    APPLICANT_MESSAGE_MAX_LENGTH,
    APPLICANT_PUBLIC_STATUS_LABELS,
    APPLICANT_REPLY_CLOSED_STATUSES,
    _EASTERN_DIGITS,
    applicant_public_status_label,
    normalize_tracking_code,
    normalize_phone_digits,
    phones_match,
    _tracking_failure_key,
    _record_tracking_failure,
    resolve_applicant_tracking,
    issue_tracking_session,
    resolve_tracking_session,
    record_applicant_status_update,
    BROADCAST_MAX_RECIPIENTS,
    _clean_notice_payload,
    publish_applicant_notice,
    broadcast_applicant_notice,
    record_applicant_reply,
    mark_applicant_replies_read,
    applicant_public_updates,
    applicant_upcoming_meetings,
    applicant_can_reply,
    create_applicant_invitation,
    resolve_public_invitation,
    accept_applicant_invitation,
)

from .staff_tasks import (
    _assert_assignment_belongs_to_actor,
    _recompute_platform_task_status,
    create_platform_task,
    claim_platform_task,
    accept_platform_task_assignment,
    submit_platform_task,
    review_platform_task_submission,
    add_platform_employee_note,
    add_platform_workspace_note,
)

from .task_files import (
    assert_platform_task_is_assigned_to,
    attach_to_platform_task,
    platform_task_thread,
    platform_task_board,
)

from .applicant_meetings import (
    _MEETING_DATETIME_FIELD,
    _as_meeting_datetime,
    _clean_meeting_window,
    create_applicant_meeting,
    update_applicant_meeting,
    add_meeting_attendee,
    ATTENDANCE_MATRIX_DEFAULT_PAST_DAYS,
    ATTENDANCE_MATRIX_DEFAULT_FUTURE_DAYS,
    ATTENDANCE_MATRIX_MAX_SPAN_DAYS,
    build_applicant_attendance_matrix,
    record_meeting_attendee,
)

from .eligibility import (
    _log_subscription_event,
    is_service_subscription_eligible,
    eligible_service_tenant_ids,
    is_service_active,
    is_service_trial,
)

from .subscription_policies import (
    _validate_subscription_decimal,
    _validate_included_quota,
    _normalize_plan,
    get_active_subscription_policy,
    _resolve_billing_product,
    _validate_policy_billing_products,
    search_policy_billing_products,
    _resolve_billing_tenant,
    _validate_subscription_policy_values,
    _policy_event_details,
    _log_subscription_policy_event,
    create_subscription_policy_draft,
    clone_subscription_policy_to_draft,
    update_subscription_policy_draft,
    preview_subscription_policy,
    activate_subscription_policy,
    validate_billing_customer_for_subscription,
    search_platform_billing_customers,
)

from .subscriptions import (
    _default_scheduled_cancellation_date,
    start_service_trial,
    activate_paid_subscription,
    suspend_service_subscription,
    resume_service_subscription,
    schedule_service_subscription_cancellation,
    withdraw_scheduled_service_cancellation,
    apply_due_subscription_cancellations,
    update_subscription_commercial_settings,
)

from .engagements import (
    record_agent_granted_membership,
    _execute_suspend,
    _execute_revoke,
    assign_platform_employee,
    suspend_engagement,
    resume_engagement,
    revoke_engagement,
    deactivate_service_subscription,
    offboard_platform_employee,
    promote_user_to_platform_employee,
    transfer_engagement,
)

from .subscription_billing import (
    calculate_subscription_billing,
    get_tenant_quota_usage,
    _calendar_month_bounds,
    _first_day_of_next_month,
    _first_billing_period_after_activation,
    resolve_subscription_billing_products,
    resolve_billing_period_bounds,
    billing_preflight,
    bill_subscription_for_period,
    bill_subscriptions_for_period,
)

from .compensation_policy import (
    _resolve_compensation_employee,
    _validate_compensation_decimal,
    _compensation_policy_event_details,
    _log_compensation_policy_event,
    get_active_employee_compensation_policy,
    get_employee_pay_terms,
    get_default_compensation_policy_dict,
    create_employee_compensation_policy_draft,
    clone_employee_compensation_policy_to_draft,
    update_employee_compensation_policy_draft,
    preview_employee_compensation_policy,
    activate_employee_compensation_policy,
)

from .wallet import (
    _wallet_idempotency_key,
    _resolve_employee_compensation,
    _compensation_field,
    _create_salary_line_for_employee,
    _subscription_paid_for_period,
    _create_commission_line_for_acquisition,
    preview_compensation_month_close,
    close_compensation_month,
    _wallet_line_model,
    _WALLET_ALLOWED_TRANSITIONS,
    transition_wallet_line,
    reverse_wallet_line,
    adjust_wallet_line,
    get_employee_wallet_summary,
)

from .activity import (
    log_platform_activity,
    create_platform_notification,
    _platform_operations_managers,
    notify_quota_exceeded,
    notify_sla_breach,
    get_employee_last_active,
    is_recently_active,
    _log_operation_event,
)

from .dashboard import (
    ANOMALY_CRITICAL_DELAY,
    ANOMALY_OVERLOADED,
    ANOMALY_ABSENT_WITH_WORK,
    ANOMALY_LOW_SCORE,
    detect_platform_anomalies,
    get_platform_dashboard_summary,
)

from .work_orders import (
    DEFAULT_WORK_ORDER_SLA_POLICY,
    WORK_ORDER_TRANSITIONS,
    WAITING_CUSTOMER_ENTRY_STATUSES,
    resolve_policy_snapshot_for_work_order,
    create_work_order,
    assign_work_order,
    transition_work_order_status,
    submit_work_order_deliverable,
    review_work_order_deliverable,
    add_work_order_comment,
    list_work_order_comments,
    calculate_work_order_sla,
    WorkOrderDocumentLinkError,
    change_work_order_priority,
    WORK_ORDER_PRIORITY_RANK,
)

from .integration_keys import (
    hash_integration_token,
    generate_integration_key,
    rotate_integration_key,
    revoke_integration_key,
    authenticate_integration_key,
    receive_channel_work_order,
)

from .performance import (
    AXIS_KPI_RESULTS,
    AXIS_QUALITY,
    AXIS_CUSTOMER_RATING,
    AXIS_SLA_COMPLIANCE,
    AXIS_ATTENDANCE_REGULARITY,
    AXIS_PRODUCTIVITY,
    AXIS_ATTENDANCE,
    AXIS_SPEED_EFFICIENCY,
    AXIS_SALES_VALUE,
    ALL_PERFORMANCE_AXES,
    DEFAULT_AXIS_WEIGHTS,
    METRIC_FIRST_TIME_APPROVAL,
    METRIC_SLA_COMPLIANCE,
    METRIC_COMPLETED_WORK_VOLUME,
    METRIC_REWORK_RATE,
    METRIC_PROCESSED_SALES_VALUE,
    METRIC_AVERAGE_HANDLING_TIME,
    ALL_SIX_METRICS,
    PILOT_AXIS_TASK_COMPLETION,
    PILOT_AXIS_QUALITY,
    PILOT_AXIS_SLA,
    PILOT_AXIS_SATISFACTION,
    ALL_PILOT_PERFORMANCE_AXES,
    DEFAULT_PILOT_AXIS_WEIGHTS,
    redistribute_axis_weights,
    resolve_policy_profile_for_employee,
    get_default_policy_dict,
    SALES_VALUE_PAYLOAD_KEYS,
    _extract_work_order_sales_value,
    calculate_employee_performance,
    rank_employees_performance,
    _make_json_safe,
    capture_performance_snapshot,
)

from .evaluation_policy import (
    _validate_pilot_weights,
    _evaluation_policy_event_details,
    _log_evaluation_policy_event,
    get_active_performance_evaluation_policy,
    get_default_pilot_policy_dict,
    _validate_presence_policy,
    create_performance_evaluation_policy_draft,
    clone_performance_evaluation_policy_to_draft,
    update_performance_evaluation_policy_draft,
    preview_performance_evaluation_policy,
    activate_performance_evaluation_policy,
)

from .pilot_performance import (
    month_date_bounds,
    PRESENCE_HEARTBEAT_GRACE_SECONDS,
    PRESENCE_MAX_SECONDS_PER_BEAT,
    record_presence_heartbeat,
    presence_discipline_factor,
    calculate_employee_pilot_performance,
    _pilot_policy_dict,
    capture_pilot_performance_snapshot,
)

from .daily_rating import (
    RATING_TOKEN_LIFETIME,
    RATING_HEALTH_MIN_SAMPLE,
    MY_BOOKS_ACTIVITY_PAGE_CAP,
    has_employee_worked_on_date,
    rating_public_url,
    generate_daily_rating_token,
    resolve_daily_rating_token,
    decide_rating_update,
    submit_daily_rating,
    update_daily_rating,
    calculate_employee_ratings_summary,
    STATIC_ENTITY_LABELS,
    _entity_label_for,
    _human_readable_activity_description,
    get_my_books_tab_data,
    calculate_two_health_scores,
)

from .health_checks import (
    HealthCheckError,
    HealthCheckConflict,
    HEALTH_CHECK_ITEM_CATALOG,
    _compute_auto_health_evidence,
    create_health_check_draft,
    ALLOWED_HEALTH_CHECK_UPDATE_FIELDS,
    update_health_check,
    refresh_health_check_auto_items,
    ALLOWED_HEALTH_ITEM_UPDATE_FIELDS,
    update_health_check_item,
    latest_approved_baseline,
    approve_health_check,
    _HEALTH_ITEM_WORK_ORDER_KIND,
    convert_health_check_item_to_work_order,
    compare_health_baseline,
)

from .acquisition import (
    AcquisitionError,
    AcquisitionConflict,
    get_customer_acquisition,
    set_customer_acquisition,
)

from .capacity import (
    CAPACITY_LOAD_UNITS,
    DEFAULT_CAPACITY_LOAD_UNITS,
    _tenant_load_units_map,
    _tenant_load_units,
    _would_exceed_capacity,
    employee_capacity_snapshot,
    MONTHLY_UNITS_TARGET_LOOKBACK_MONTHS,
    assigned_eligible_units_by_employee,
    _monthly_units_samples,
    _complete_months_before,
    suggest_monthly_units_targets,
    list_assignment_candidates,
)

from .employee_profile import (
    set_employee_targets,
    set_employee_profile_card,
)

from .service_units import (
    signed_usage_units,
    ServiceUnitCatalogError,
    ServiceUnitCatalogConflict,
    _catalog_event_details,
    _log_catalog_event,
    get_active_service_unit_catalog,
    _require_active_service_unit_catalog,
    create_service_unit_catalog_draft,
    clone_service_unit_catalog_to_draft,
    _validate_catalog_entry_decimal,
    update_service_unit_catalog_entries,
    activate_service_unit_catalog,
)

from .usage_ledger import (
    UsageLedgerError,
    _observe_document_line_count,
    _ledger_chargeable_total,
    link_work_order_document,
    _classify_usage_flags,
    _apply_usage_event_to_quota,
    generate_usage_events_for_deliverable,
    approve_work_order_deliverable_with_usage,
    reverse_usage_event,
)

from .profitability import (
    PROFITABILITY_PROFITABLE,
    PROFITABILITY_WATCH,
    PROFITABILITY_REPRICE,
    PROFITABILITY_LOSING,
    PROFITABILITY_LABELS,
    PROFITABILITY_MARGIN_HEALTHY,
    PROFITABILITY_MARGIN_WATCH,
    PLAN_FIT_UPGRADE,
    PLAN_FIT_EXTRA_UNITS,
    PLAN_FIT_ADJUST_SLA,
    PLAN_FIT_REQUEST_DATA,
    PLAN_FIT_HEALTH_PLAN,
    PLAN_FIT_LABELS,
    PLAN_FIT_REPEAT_MONTHS,
    classify_profitability,
    _monthly_base_salary_for,
    _chargeable_units_in_month,
    build_plan_fit_suggestions,
    compute_customer_profitability,
)

from .champions import (
    CHAMPION_CATEGORY_QUALITY,
    CHAMPION_CATEGORY_SLA,
    CHAMPION_CATEGORY_SATISFACTION,
    CHAMPION_CATEGORY_COMPLETION,
    CHAMPION_CATEGORY_ACQUISITION,
    CHAMPION_CATEGORY_IMPROVEMENT,
    CHAMPION_CATEGORY_LABELS,
    CHAMPION_AXIS_CATEGORIES,
    CHAMPION_IMPROVEMENT_MIN_DELTA,
    CHAMPION_TOP_N,
    build_champions_board,
    request_performance_review,
    resolve_performance_review,
    recapture_performance_after_accepted_review,
)

from .platform_meetings import (
    MEETING_CHECK_IN_EARLY_WINDOW_MINUTES,
    create_platform_meeting,
    update_platform_meeting,
    cancel_platform_meeting,
    invite_employees_to_meeting,
    check_in_to_meeting,
    submit_meeting_excuse,
    decide_meeting_excuse,
)

from .employee_queue import (
    list_employee_engaged_companies,
    list_employee_work_order_queue,
)
