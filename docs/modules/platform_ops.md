# platform_ops — مركز قيادة شؤون الموظفين والمهام وعمليات المنصة

## الغرض
وحدة داخلية للمنصة لإدارة موظفي عمليات كترا وخدمة متابعة الزبائن والإدخال؛ ليست مرخّصة للشركات فلا تدخل `core/modules.py` ولا تعتمد `X-Tenant-Id`. مساراتها `/api/platform/ops/` بصلاحيات المنصة، وسطحا المستأجر والموظف `/api/my-agent/` و`/api/platform-staff/`. الكود مرجع.

## أهم الملفات
- `platform_ops/models.py` — الـmodels.
- `platform_ops/services/` — منطق المنصة موزّعاً على وحدات:
  - `platform_ops/services/__init__.py` — قاعدة ترتيب الأقفال وإعادة تصدير كل الأسماء.
  - `platform_ops/services/foundation.py` — الأساس المشترك: السجل والاستثناءات والهوية الموظفية.
  - `platform_ops/services/hiring.py` — بوّابة التوظيف: الإعلانات والتقديم والحالة والتقييم.
  - `platform_ops/services/applicant_followup.py` — متابعة المتقدّم (#215): التتبّع والتبليغات والردود والدعوات.
  - `platform_ops/services/staff_tasks.py` — مهامّ موظّفي المنصة وملاحظاتهم (212-E).
  - `platform_ops/services/task_files.py` — ملفّ المهمة (213-ب): المرفقات والخيط واللوح.
  - `platform_ops/services/applicant_meetings.py` — اجتماعات المتقدّمين (212-S1).
  - `platform_ops/services/eligibility.py` — أهلية اشتراك الخدمة وحدث تدقيق انتقالاته.
  - `platform_ops/services/subscription_policies.py` — سياسات اشتراك الخدمة: النسخ والتحقق والمعاينة والتفعيل والبحث عن عملاء الفوترة.
  - `platform_ops/services/subscriptions.py` — دورة حياة اشتراك الخدمة: البدء والتفعيل والتعليق والاستئناف والإلغاء وتعديل الشروط.
  - `platform_ops/services/engagements.py` — ارتباطات موظفي المنصّة والوكلاء: الإسناد والتعليق والاستئناف والإلغاء والإيقاف والنقل.
  - `platform_ops/services/subscription_billing.py` — فوترة اشتراكات الخدمة (المرحلة 8A): الحساب والاستحقاق والفحص المسبق وإصدار الفواتير.
  - `platform_ops/services/compensation_policy.py` — سياسة تعويض الموظف (210-D): النسخ والتحقق والمعاينة والتفعيل وشروط الأجر.
  - `platform_ops/services/wallet.py` — المحفظة وعمولة الاكتساب وإغلاق الشهر (210-D): السطور والتحويلات والاستحقاق والشهر.
  - `platform_ops/services/activity.py` — النشاط والإشعارات وآخر ظهور وحدث التدقيق.
  - `platform_ops/services/dashboard.py` — اللوحة وشريط التدخل: الشذوذات وملخّص اللوحة.
  - `platform_ops/services/work_orders.py` — أوامر العمل: الإنشاء والإسناد والانتقالات والتسليم والتعليقات والأجل والأولوية.
  - `platform_ops/services/integration_keys.py` — مفاتيح القنوات: التوليد والتدوير والإبطال والمصادقة والاستقبال.
  - `platform_ops/services/performance.py` — أداء الموظف (م٥): المحاور والمقاييس والأوزان والحساب والترتيب واللقطات.
  - `platform_ops/services/evaluation_policy.py` — سياسة تقييم الأداء (210-D): النسخ والتحقق والمعاينة والتفعيل.
  - `platform_ops/services/pilot_performance.py` — أداء الـpilot (210-D): الحضور والمحاور الأربعة واللقطة الشهرية.
  - `platform_ops/services/daily_rating.py` — التقييم اليومي (م٧): الروابط والتقييم وتبويب «من يمسك دفاتري» ودرجتا الصحة.
  - `platform_ops/services/health_checks.py` — فحص صحة الدفاتر (210-B): الكتالوج والمسودّات والاعتماد والمقارنة بالأساس.
  - `platform_ops/services/acquisition.py` — اكتساب العميل (210-B): قراءة سجلّ من جلب الشركة وضبطه.
  - `platform_ops/services/capacity.py` — طاقة الموظف والمستهدفات (210-B): الحِمل والحدود والمقترحات والمستهدف.
  - `platform_ops/services/employee_profile.py` — ملفّ الموظف (212): أهدافه الشهرية وبطاقة تعريفه.
  - `platform_ops/services/service_units.py` — كتالوج وحدات الخدمة (210-C): النسخ والتعديل والتفعيل.
  - `platform_ops/services/usage_ledger.py` — دفتر الاستخدام (210-C): ربط المستندات وتوليد الأحداث وعكسها.
  - `platform_ops/services/profitability.py` — ربحية العميل ومطابقة الخطة (§٩): التصنيف والتكلفة والاقتراحات.
  - `platform_ops/services/champions.py` — أبطال KTRA (§١٠): الفئات واللوحة واعتراضات الأداء وإعادة الالتقاط.
  - `platform_ops/services/platform_meetings.py` — اجتماعات المنصّة: الإنشاء والتحديث والإلغاء والحضور والاعتذارات.
  - `platform_ops/services/employee_queue.py` — طابور الموظف: شركات ارتباطاته النشطة وأوامر العمل المنتظرة.
- `platform_ops/views.py` · `serializers.py` · `urls.py` · `urls_tenant.py` · `urls_staff.py` — الـViewSets والمُسلسلات.
- `platform_ops/permissions.py` · `authentication.py` · `throttles.py` — الحراس والمصادقة والخانق.
- `platform_ops/public_hiring/` — كل `AllowAny` للتوظيف (`views.py` · `cv_validation.py` · `serializers.py` · `urls.py` · `urls_page.py`) و`platform_ops/templates/platform_ops/careers/`.
- `platform_ops/management/commands/bill_service_subscriptions.py` — أمر الفوترة الشهرية.
- `frontend_v2/components/platform/PlatformOpsDashboard.tsx` — مركز القيادة الداكن (`ops-shell`)؛ و`PlatformEmployeeWorkspace.tsx` · `StaffLoginPage.tsx` · `frontend_v2/components/platform/staff/` — مساحة الموظف وقشرة `/staff`.
- `frontend_v2/components/platform/` — `PilotSettingsPanel.tsx` · `EmployeeProfileDrawer.tsx` · `WorkOrdersPanel.tsx` · `MeetingsPanel.tsx` · `CompanyHealthCheckSection.tsx` · `BillingRecordsScreen.tsx`.
- `frontend_v2/components/platform-hiring/` · `frontend_v2/components/my-agent/` — `ApplicantAttendanceMatrix.tsx` · `PlatformPublicJobPage.tsx` · `MyAgentBooksPage.tsx` · `PublicRatingPage.tsx`.
- `frontend_v2/services/` · `frontend_v2/hooks/` · `frontend_v2/utils/` · `frontend_v2/styles/index.css` — العملاء والخطافات والدوال (`staffAccess.ts` · `staffDoor.ts`) والجلد.
- `frontend_v2/index.tsx` · `frontend_v2/App.tsx` — تركيب المسارات و`/staff`.

## الـModels
كلها في `platform_ops/models.py`.
- `PlatformEmployee` — موظف المنصة.
- `ServiceSubscription` — اشتراك شركة.
- `ServiceSubscriptionPolicy` — سياسة اشتراك مؤرخة.
- `ServiceSubscriptionEvent` — تدقيق الاشتراك.
- `ServiceSubscriptionPolicyEvent` — تدقيق السياسة.
- `Engagement` — ارتباط موظف بشركة.
- `AgentGrantedMembership` — عضويات وكيل.
- `WorkOrder` — أمر عمل بحالات وأجل.
- `WorkOrderDeliverable` — مخرج ومراجعة.
- `WorkOrderComment` — تعليق بـ`visibility`.
- `WorkOrderDocumentLink` — مرجع احتساب.
- `PolicyProfile` — سياسة المحاور الخمسة.
- `PerformanceSnapshot` — لقطة أداء شهرية.
- `PerformanceEvaluationPolicy` — سياسة تقييم الـpilot.
- `PerformanceEvaluationPolicyEvent` — تدقيقها.
- `EmployeeCompensationPolicy` — سياسة تعويض.
- `EmployeeCompensationPolicyEvent` — تدقيقها.
- `WalletLineStatus` — حالات سطر المحفظة.
- `MonthlyCompensationClose` — إغلاق الشهر.
- `EmployeeSalaryLine` — سطر راتب.
- `AcquisitionCommissionLine` — عمولة اكتساب.
- `PlatformNotification` — إشعار منصي.
- `PlatformActivityLog` — نشاط عابر للشركات.
- `DailyRating` — تقييم يوم عمل.
- `DailyRatingToken` — رابط تقييم مهشّر.
- `SubscriptionBillingRecord` — سجل فوترة دورة.
- `IntegrationKey` — مفتاح قناة مهشّر.
- `PlatformPresenceDay` — دفتر حضور كترا.
- `CompanyHealthCheck` — فحص صحة مخزّن.
- `CompanyHealthCheckItem` — بند كتالوج ثابت.
- `CustomerAcquisition` — من جلب الشركة.
- `PlatformOperationEvent` — تدقيق موحّد.
- `ServiceUnitCatalog` — كتالوج وحدات مؤرخ.
- `ServiceUnitCatalogEntry` — صيغة نوع مستند.
- `ServiceUnitCatalogEvent` — تدقيق الكتالوج.
- `ServiceUsageEvent` — دفتر استخدام.
- `PlatformRecruiter` — دور التوظيف.
- `JobPosting` — إعلان.
- `JobApplicant` — متقدم.
- `JobApplicantUpdate` — دفتر متابعة.
- `JobApplicantInvitation` — دعوة قبول مهشّرة.
- `ApplicantMeeting` — مقابلة متقدم.
- `ApplicantMeetingAttendee` — حاضر بملاحظته.
- `PerformanceReviewRequest` — اعتراض على نتيجة.
- `PlatformMeeting` — اجتماع فريق المنصة.
- `PlatformMeetingAttendance` — حضور خمس حالات.
- `PlatformTask` — مهمة فريق.
- `PlatformTaskAssignment` — إسناد مهمة.
- `PlatformTaskSubmission` — تسليم ومراجعة.
- `PlatformTaskAttachment` — مرفق بقيد قاعدة.
- `PlatformEmployeeNote` — ملاحظة على موظف.
- `PlatformWorkspaceNote` — ملاحظة مساحة أو مهمة.

بلا `tenant` الاستثناءات المعلنة، وهي افتراضيات منصة لا شركة (الموظفون والتوظيف والاجتماعات والسياسات والمهام والملاحظات وكتالوج الوحدات ودفتر الحضور والإغلاق والرواتب والعمولات ولقطات الأداء وطلبات مراجعة الأداء)، و`CompanyHealthCheckItem` بيانات شركة تُعزل عبر فحصها الأب.

## دوال الـservices العامة
- `platform_ops/services/` — أبرزها، وليست حصراً: أوامر العمل `create_work_order` · `assign_work_order` · `submit_work_order_deliverable` · `calculate_work_order_sla`؛ التوظيف `submit_application` · `transition_applicant_status` · `promote_user_to_platform_employee`؛ المهام `create_platform_task` · `claim_platform_task` · `submit_platform_task`؛ الاجتماعات `create_platform_meeting` · `decide_meeting_excuse`؛ الفوترة `bill_subscriptions_for_period`؛ الإشعار والسجل `create_platform_notification` · `log_platform_activity`؛ والاشتراك والإسناد والحضور: `apply_due_subscription_cancellations` · `activate_subscription_policy` · `assign_platform_employee` · `record_presence_heartbeat`.
- `platform_ops/public_hiring/views.py` — `PublicJobPageView` · `PublicInvitationAcceptView`.

## الـendpoints
الجرد الكامل في `docs/API_INDEX.md`؛ غير البديهي:
- `/api/platform/ops/` بصلاحيات `IsPlatformOperationsManager`/`IsPlatformOperationsStaff`/`IsPlatformRecruiter`؛ `/api/my-agent/` لمدير الشركة؛ `/api/platform-staff/me/` لأي مصادَق؛ `/api/careers/` وحده `AllowAny` بخانق `ClientIpScopedThrottle`.
- `promote/` بلا حساب؛ `profile-card/` يرد `job_title` 403 لغير المدير؛ `my-companies/` ترفض معرّف شركة 400؛ `resolve/` لا يغيّر الدرجة؛ الاشتراكات lifecycle لا CRUD؛ صفحة `/api/careers/j/{token}/` HTML مفهرسة؛ التتبّع `POST` برمز+هاتف وفشل موحّد؛ `broadcast/` لإعلان واحد بسقف 500؛ القبول ينشئ الحساب ويرد جلسة.
- `reverse/` حدث جديد؛ الاجتماعات للمدير و`check-in/` يعيد الرابط.

## عدّادُ الحضور على المنصّة (#212 212-D)
`platform_ops/models.py` (`PlatformPresenceDay`) و`usePlatformPresenceHeartbeat.ts`؛ القواعد في 167.

## مهامُّ موظّفي كترا وملاحظاتُهم (#212 212-E)
`PlatformTask` و`PlatformTaskAssignment` و`PlatformTaskSubmission` و`PlatformTaskAttachment` و`PlatformEmployeeNote` و`PlatformWorkspaceNote`؛ الجمهور أربعة (فردي · محدَّدون · كل النشطين · مجمَع يُطالب به الموظف) والقواعد في 168.
`claimed_count` من الحمولة، والعرض في `PlatformTasksAdminPanel.tsx` و`StaffTasksPanel.tsx`.

### ملفُّ المهمّة: مرفقاتٌ وخيطٌ ولوحٌ وإجباريّة (#213-ب)
التنزيل عبر `stream_stored_asset`؛ القواعد في 168.

### شبكةُ حضور المتقدّمين للاجتماعات (#213-ج)
فوق `ApplicantMeeting` و`ApplicantMeetingAttendee`: `build_applicant_attendance_matrix` و`ApplicantAttendanceMatrix.tsx`؛ القواعد في 169.

## بابُ CRM التسويق من مركز القيادة (#212-H)
تبويب «العملاء» في `PlatformOpsDashboard.tsx` يُركّب `CrmPanel` في `ops-shell` (`isManager` و`myEmployeeId={null}`).
التبويب في الرابط `?tab=crm` و`&lead=`، والنطاق من وجود دفتر الموظف.
التفاصيل في `docs/modules/crm.md`.

## ملاحظاتُ الموظّف في ملفّه الشخصيّ (#212-J)
تبويب «الملاحظات» في `EmployeeProfileDrawer.tsx` و`PlatformEmployeeNoteViewSet`؛ القواعد في 170.

## الاعتماديات
**يعتمد على:** `core.platform_admin_api` (`IsPlatformAdmin`) · `core.models` (`TenantAsset`) · `core.tenant_utils` (`get_tenant`) · `tenants.models` (`Tenant`، `UserCompanyMembership`) · `partners.models` (`Partner`) · `inventory.models` (`Product`) · `sales.models`/`sales.serializers`/`sales.services` (`SalesInvoiceSerializer`، `post_sales_invoice`) · `inventory.fifo` (`pending_provisional_layers`) · `hr.auth_api` (`issue_login_session`) · `core.media_views` (`stream_stored_asset`) · `core.date_ranges` (`filter_local_date_range`).
**يعتمد عليه:** لا شيء؛ حارس العزل يمنع الاستيراد الوارد.

## قواعد لا يجوز كسرها
تفصيل كل قاعدةٍ ونصّها الكامل في `docs/history/modules/platform_ops.md` تحت الرقم نفسه.

1. `PlatformEmployee` هوية صريحة لا من `is_superuser` ولا دور شركة. `platform_ops/models.py` (`PlatformEmployee`)
2. موظف العمليات بلا `IsPlatformAdmin`؛ مدير العمليات وحده يستعمل الحارس الإداري. `platform_ops/permissions.py` (`IsPlatformOperationsManager`)
3. `ServiceSubscription` صف لكل شركة، والنشط بوابة الإسناد الوحيدة. `platform_ops/models.py` (`ServiceSubscription`)
4. `trial` صريحة و`INACTIVE` بلا صف؛ المؤهلة `active` أو `trial` حتى `trial_ends_at` فقط؛ الأسطح (بطاقات القيادة وارتباطات الموظف وشريط التدخل و`WorkOrderViewSet` و`CompanyHealthView`) تستعلم المؤهلة في SQL لا `status==ACTIVE` (التجربة المنتهية تُبقي ارتباطها نشطًا لكنها تخرج من هذه الأسطح، و404 على الصحة)، وكل موضع تشغيلي آخر يمر بالمحور نفسه. `platform_ops/services/eligibility.py` (`is_service_subscription_eligible`)
5. تجربة واحدة مدى الحياة: `start_service_trial` يرفض من له صف سابق و`activate_paid_subscription` لا يمنح تجربة ثانية ولا يعيد ضبط نافذة تجربة محفوظة. `platform_ops/services/subscriptions.py` (`start_service_trial`)
6. الاستئناف يعيد `pre_suspension_status` لا `active` ولا يُحيي `cancelled`. `platform_ops/services/subscriptions.py` (`resume_service_subscription`)
7. الاستئناف يعيد `suspended_engagement_ids` فقط بـ`resume_engagement`؛ والفشل في `failed_engagements` ولا يُسقط العملية، وما علّقه مديرٌ يدويًّا يبقى معلّقًا. `platform_ops/services/subscriptions.py` (`resume_service_subscription`)
8. الإلغاء مجدول افتراضاً بـ`scheduled_cancellation_date` (آخر يوم خدمة شامل، وقبل أول دورة `period_start−1`) والفوري `immediate=True`. `apply_due_subscription_cancellations` تعمل بعد الفوترة الشهرية لا في `--dry-run`، وتؤجّل الاشتراك النشط ما دام `period_start <= scheduled_cancellation_date` (أي لم تُفوتَر دورة آخر يوم خدمة بعد) وتبلّغ به، وخطأ الصفّ يُسجَّل في `failed` ولا يوقف الدفعة. `platform_ops/services/subscriptions.py` (`apply_due_subscription_cancellations`)
9. كل انتقال اشتراك يكتب `ServiceSubscriptionEvent` في المعاملة بمعرّف ارتباط؛ لا تعديل/حذف. `platform_ops/services/subscriptions.py` (`start_service_trial`)
10. كتابة الاشتراك بخدمات lifecycle السبع فقط (`start_service_trial` · `activate_paid_subscription` · `suspend_service_subscription` · `resume_service_subscription` · `schedule_service_subscription_cancellation` · `withdraw_scheduled_service_cancellation` · `update_subscription_commercial_settings`، لا CRUD)؛ التفعيل المدفوع/تحويل التجربة يلزمهما `billing_customer` والتجربة بلا عميل؛ تعديل الشروط يسري على الفوترة التالية. `platform_ops/services/subscriptions.py` (`update_subscription_commercial_settings`)
11. السياسة بلا تداخل نوافذ لكل نطاق خطة بقفل صفوفها؛ `get_active_subscription_policy(at, plan)` للسارية لنطاقها وإلا العامة؛ التفعيل بسبب وتاريخ غير ماضٍ يغلق السابقة ويرفض التداخل 409؛ يلزمه صنف شهري خدمي وصنف تجاوز إن سعره >0؛ النشطة والمنتهية لا تُعدَّل بل تُستنسخ (`clone_subscription_policy_to_draft`)؛ ولا `UniqueConstraint(condition=…)` (تتجاهله MySQL)؛ ورقم نسخة المسودة بلا `select_for_update` (gap lock/1213) والتزامن 409 من القيد الفريد على `version`؛ وكل كتابة على السياسة تكتب `ServiceSubscriptionPolicyEvent` في المعاملة نفسها بمعرّف الارتباط، ومعرّف شركة فوترة غير صالح يردّ 400 عبر `SubscriptionManagementError` لا 500. `platform_ops/services/subscription_policies.py` (`activate_subscription_policy`)
12. `start_service_trial`/`activate_paid_subscription` يقفلان `Tenant` قبل الاشتراك، و`activate_subscription_policy` يقفل صفوف السياسة مرتبة؛ `IntegrityError` 409. `platform_ops/services/subscription_policies.py` (`activate_subscription_policy`)
13. SLA مؤجل إلى #210-C؛ الخطة تحدد الأسعار والصنفين وأيام التجربة والفوترة شهرية. `platform_ops/models.py` (`ServiceSubscriptionPolicy`)
14. أصناف الفوترة من لقطة الاشتراك لا سطر الأمر؛ `resolve_subscription_billing_products` يقرأ التجاوز ثم اللقطة ثم البيئة، والنقص بكود `billing_preflight`. `platform_ops/services/subscription_billing.py` (`resolve_subscription_billing_products`)
15. شروط اشتراكٍ بعينه تُعدَّل استثناءً ويلزمها `reason` متى تغيّر حقل، والملغى مرفوض؛ `subscription_policy_version` مصدر اللقطة والانحراف عنها في حدث `settings_updated`؛ تحويل التجربة يحفظ خطته (`plan_fixed_by_trial`) وإعادة الملغى `previous_terms`؛ وقيم النموذج الافتراضية (300/300/7) بذرة مسودة فقط والسارية دائمًا من نسخة مفعّلة. `platform_ops/services/subscriptions.py` (`update_subscription_commercial_settings`)
16. الأسعار تُحفظ على الاشتراك؛ التفعيل/إعادة التفعيل أول الشهر التالي بلا prorating (`subscription_not_yet_billable`)؛ تحويل التجربة يحفظ لقطتها والملغى يلتقط السياسة النشطة. `platform_ops/services/subscriptions.py` (`activate_paid_subscription`)
17. لا `require_module` ولا `get_tenant` على مسارات المنصة العابرة. `platform_ops/urls.py`
18. كل كيان شركة يحمل `tenant` ويُفلتر عليه في `get_queryset`؛ بلا `tenant` الاستثناءات المعلنة أعلاه، و`SubscriptionBillingRecord`/`ServiceSubscriptionEvent` عبر `subscription.tenant`. `platform_ops/models.py` (`ServiceSubscriptionEvent`)
19. فرادة الارتباط النشط (موظف، شركة) بقفل `select_for_update` في `transaction.atomic` لا قيد شرطي. `platform_ops/services/engagements.py` (`assign_platform_employee`)
20. الإلغاء/التعليق يسحب عضوية الارتباط (`created_membership=True`) فقط لا عضوية الزبون. `platform_ops/services/engagements.py` (`revoke_engagement`)
21. إيقاف/تعليق الاشتراك يعلّق الارتباطات النشطة ولا يحذفها. `platform_ops/services/subscriptions.py` (`suspend_service_subscription`)
22. أوامر العمل: الموظف يرى شركات ارتباطاته النشطة من `Engagement` لا الطلب، والمدير كل المؤهلة. `platform_ops/views.py` (`WorkOrderViewSet`)
23. حالة أمر العمل عبر `transition_work_order_status` و`WORK_ORDER_TRANSITIONS` لا كتابة `status`. `platform_ops/services/work_orders.py` (`transition_work_order_status`)
24. `offboard_platform_employee` ذرية idempotent. `platform_ops/services/engagements.py` (`offboard_platform_employee`)
25. قائمة الاستيراد البيضاء لا تضمّ `employee_ops` وتتوسع لحاجة موثقة؛ اتسعت بـ`sales.models` · `sales.serializers` · `sales.services` · `inventory.models` لمسار فاتورة الخدمة. `platform_ops/tests/test_isolation_guard.py`
26. ترتيب الأقفال في `DECLARED_LOCK_ORDER` (محروس بـ`LockOrderSourceGuardTest`)، والحارس الساكن يفحص كل دالة وحدها ولا يرى تركيب الأقفال عبر الدوال، ولذلك `approve_work_order_deliverable_with_usage` تقفل `ServiceSubscription` قبل `review_work_order_deliverable`. `platform_ops/tests/test_engagement_lifecycle.py` (`LockOrderSourceGuardTest`)
27. انتقالات حالة أمر العمل المسموحة من خريطة `WORK_ORDER_TRANSITIONS` الصريحة وحدها. `platform_ops/services/work_orders.py` (`transition_work_order_status`)
28. الأجل من `received_at` إلى `approved_at`؛ `waiting_customer` يوقف العداد ويسجّل `waiting_seconds_total` ويمدده. `platform_ops/models.py` (`WorkOrder`)
29. `policy_snapshot` وقت الإنشاء و`content_snapshot` وقت التقديم ولا تُعدَّلان خارجياً. `platform_ops/models.py` (`WorkOrderDeliverable`)
30. `visibility` إلزامي على `WorkOrderComment` والداخلي لا يظهر لأي استعلام زبون. `platform_ops/models.py` (`WorkOrderComment`)
31. لا `__date` على أعمدة الوقت؛ الفلترة عبر `core/date_ranges.py`. `core/date_ranges.py` (`filter_local_date_range`)
32. كل قيد محاسبي عبر `post_journal` وكل حركة مخزون عبر `record_stock_movement`. `accounting/services/journal.py` (`post_journal`) · `inventory/services.py` (`record_stock_movement`)
33. المفتاح مهشّر SHA-256 فقط؛ الرمز الخام يظهر مرة واحدة ولا يُحفظ. `platform_ops/services/integration_keys.py` (`generate_integration_key`)
34. الاستقبال ليس `AllowAny` ويُصادق بالمفتاح لا بجلسة/توكن. `platform_ops/authentication.py` (`HasValidIntegrationKey`)
35. الشركة من المفتاح لا الحمولة. `platform_ops/services/integration_keys.py` (`authenticate_integration_key`)
36. الحمولة بلا مُسنَد/حالة/سعر وإلا تُرفض. `platform_ops/services/integration_keys.py` (`receive_channel_work_order`)
37. المرفقات بمعرفات أصول عبر خدمة الوسائط، ويُرفض حقل مرفق يحمل رابطاً (`url`/`file_url` وأخواته) في أي عمق؛ ذكر رابط في نص الزبون مشروع. `platform_ops/services/integration_keys.py` (`receive_channel_work_order`)
38. حقول التحكم (`assignee`/`status`/`price` وأخواتها) تُرفض في المستوى الأعلى فقط لا المتداخل. `platform_ops/services/integration_keys.py` (`receive_channel_work_order`)
39. خانق الاستقبال مربوط بالمفتاح. `platform_ops/throttles.py` (`IntegrationKeyThrottle`)
40. سقف الحجم بالبايتات الحقيقية لا بالترويسة. `platform_ops/services/integration_keys.py` (`receive_channel_work_order`)
41. `external_ref` فريد لكل (شركة، قناة)، وإعادة الطلب تعيد نفس أمر العمل بلا احتساب ثانٍ. `platform_ops/services/integration_keys.py` (`receive_channel_work_order`)
42. الاستقبال لا يُفوتِر: لا يمس `consumed_quota`؛ الفوترة بوحدات المستندات بعد الاعتماد فقط، والأهلية حالة الاشتراك. `platform_ops/services/integration_keys.py` (`receive_channel_work_order`)
43. `PolicyProfile` صف لكل تخصص بأوزان المحاور وأهدافها، لا أوزان لموظف، وتعديله لا يمس الماضي. `platform_ops/models.py` (`PolicyProfile`)
44. المقاييس الستة مغلقة من أوامر العمل ومُسلَّماتها القائمة. `platform_ops/services/performance.py` (`calculate_employee_performance`)
45. العرض والدخول ليسا عملاً، والإنشاء يدخل الأداء بعد الاعتماد فقط. `platform_ops/services/performance.py` (`calculate_employee_performance`)
46. الإلغاء لا يعاقب؛ معدل إعادة العمل رقم تشخيصي منفصل لا يُخصم من المركب. `platform_ops/services/performance.py` (`calculate_employee_performance`)
47. الجودة «نسبة القبول من أول مراجعة» بمقام وحجم عينة معلنين، والرقم المالي «قيمة مبيعات عالجها» عرض لا استحقاق. `platform_ops/services/performance.py` (`calculate_employee_performance`)
48. العينة < `min_sample_size` تُخرج من الترتيب وتعيد `insufficient_data` مع `composite_score=None`. `platform_ops/services/performance.py` (`rank_employees_performance`)
49. المحور غير المنطبق يُسقط ويُوزَّع وزنه بالتناسب ليبقى المجموع 100%. `platform_ops/services/performance.py` (`redistribute_axis_weights`)
50. التقاط `PerformanceSnapshot` idempotent مجمد بالأوزان السارية؛ التكرار للشهر لا يكرر لقطة ولا أثراً. `platform_ops/services/performance.py` (`capture_performance_snapshot`)
51. التحليل العابر مشروع ومحصور بالخدمة، والشركات من `Engagement` حصراً ووسيط شركة يُرفض 400. `platform_ops/views.py` (`_reject_cross_tenant_from_request`)
52. `PlatformNotification` مفلترة خادمياً فلا يرى المستخدم غير إشعاراته، وتُحدَّث كل 60 ثانية ما دام التبويب ظاهراً. `platform_ops/views.py` (`PlatformNotificationViewSet`)
53. `PlatformActivityLog` مستقل عن `ActivityLog` المستأجر ويُقرأ بسقف `PLATFORM_ACTIVITY_PAGE_CAP`. `platform_ops/views.py` (`PlatformActivityLogViewSet`)
54. الإشعارات منتجان: `notify_quota_exceeded` عند عبور الحد في `_apply_usage_event_to_quota`، و`notify_sla_breach` عند الاعتماد. `platform_ops/services/activity.py` (`notify_quota_exceeded`) · `platform_ops/services/activity.py` (`notify_sla_breach`)
55. «آخر ظهور» طابع وقت لا مصباح؛ التاريخ عبر `utils/formatDate` لا `toLocaleString('ar-SA')`. `platform_ops/services/activity.py` (`get_employee_last_active`)
56. التنقيب يقبل `company`/`work_order` تضييقاً داخل النطاق المشتق ويرفض `tenant*` بـ400. `platform_ops/views.py` (`WorkOrderViewSet`)
57. اللوحة على `/super-admin/platform-ops` في `App.tsx`. `frontend_v2/App.tsx`
58. شريط التدخل أربعة شذوذات فقط (`critical_delay`, `absent_with_work`, `overloaded`, `low_score`) مرتبة الأسوأ أولاً. `platform_ops/services/dashboard.py` (`detect_platform_anomalies`)
59. عتبة النشاط الأخير 15 دقيقة من `hr.models.UserDevice.last_active_at`. `platform_ops/services/activity.py` (`is_recently_active`)
60. تنقيب اللوحة يرفض `tenant`/`tenants`/`tenant_id`/`tenant_ids` بـ400 ويعتمد الاشتقاق الخادمي. `platform_ops/views.py` (`_reject_cross_tenant_from_request`)
61. سطح المستأجر خارج `/api/platform/` قطعاً: لا نقطة تحته لغير سوبر أدمن، فنقاط الزبون في `/api/my-agent/` عبر `urls_tenant.py`. `core/tests/test_platform_admin.py` (`PlatformRouteGuardTest`)
62. التقييم شهادة الزبون: الموظف يقرأ ولا يكتب، ولا حذف (`DELETE` 405). `platform_ops/views.py` (`DailyRatingViewSet`)
63. لا تقييم ليوم بلا عمل: `has_employee_worked_on_date` شرط للرابط والإرسال، والارتباط وحده لا يكفي. `platform_ops/services/daily_rating.py` (`has_employee_worked_on_date`)
64. التعديل مرة: `edited_once` والثانية 400 `already_edited`؛ والرابط العام يقرأ تقييم اليوم الحقيقي بمفتاح `(tenant, employee, service_date)` لا `token.rating`. `platform_ops/services/daily_rating.py` (`decide_rating_update`)
65. رابط واحد حي لليوم: الجديد يبطل سابقه `revoked_at`. `platform_ops/services/daily_rating.py` (`generate_daily_rating_token`)
66. العمل الفعلي لا يشمل `received_at`/`cancelled_at`؛ أدلته `approved_at` و`closed_at` و`waiting_entered_at` وحركات المُسلَّمات وسجل النشاط. `platform_ops/services/daily_rating.py` (`has_employee_worked_on_date`)
67. الإلغاء لا يخصم من صحة الخدمة؛ رقم تشخيصي في `rework_diagnostic`. `platform_ops/services/daily_rating.py` (`calculate_two_health_scores`)
68. التقييم المنخفض لا يخصم قبل `RATING_HEALTH_MIN_SAMPLE`، وحالة العينة في `ratings_sample`. `platform_ops/services/daily_rating.py` (`calculate_two_health_scores`)
69. التزامن تعارض لا 500: قيد القاعدة حارس والخدمة تترجمه (`already_rated`/409). `platform_ops/services/daily_rating.py` (`submit_daily_rating`)
70. الرمز الخام لا يُحفظ، والمنتهي 410 لا 404. `platform_ops/services/daily_rating.py` (`resolve_daily_rating_token`)
71. الشركة عبر `get_tenant` وحده لا `first()`: الترويسة غير المحلولة تُرد، والموقوفة لا تُفتح، وتعدد العضويات يلزم `X-Tenant-Id`. `core/tenant_utils.py` (`get_tenant`)
72. الدرجتان لا تُخلطان ولا متوسط لهما ولا استهلاك الباقة/حالة الاشتراك تدخل فيهما. `platform_ops/services/daily_rating.py` (`calculate_two_health_scores`)
73. أسماء المستندات من `term(tenant, key)` لا حرفياً؛ يحرسه `core/tests/test_terminology_guard.py`. `core/terminology.py` (`term`)
74. «من ماذا إلى ماذا» عبر `describe_activity_changes` لا بواصف ثانٍ لأن بنود الأسطر (`line_changed`/`line_added`) فيها المال. `core/activity.py` (`describe_activity_changes`)
75. `company` تضييق مشروع: `CROSS_TENANT_FROM_REQUEST_KEYS` تبقى `tenant*`، وسطح المستأجر يضيف `company`/`companies` في `TENANT_SURFACE_FORBIDDEN_KEYS`. `platform_ops/views.py` (`_reject_cross_tenant_from_request`)
76. تعليق الوكيل بـ`engagement_id` في `TenantAgentBooksViewSet`→`suspend_engagement`؛ توافق لوكيل واحد، و400 لعدة وكلاء بلا تحديد، و404 لشركة أخرى. `platform_ops/services/engagements.py` (`suspend_engagement`)
77. `decide_rating_update`: ملاحظة لملاحظة فارغة مع بقاء النجوم لا تحرق الفرصة؛ تغيير النجوم أو ملاحظة غير فارغة يستهلكها؛ المطابق 200 بلا استهلاك. `platform_ops/services/daily_rating.py` (`decide_rating_update`)
78. `calculate_employee_performance`: خمسة محاور `ALL_PERFORMANCE_AXES`؛ الزبائن (20) إن كانت العينة ≥ `min_sample_size`، والحضور (10) من `AttendanceDay` المجدولة في شركاته وزمنياً؛ وغياب صفوف الحضور المجدولة (لا غياب الموظف) يسقط المحور ويعيد توزيع وزنه ليبقى 100%. `platform_ops/services/performance.py` (`calculate_employee_performance`)
79. رابط التقييم صفحة لا API: `rating_public_url` من `PLATFORM_RATING_PUBLIC_BASE_URL`/`PLATFORM_RATING_PUBLIC_PATH` لا ترويسة `Host`، والرد يحمل `api_path`. `platform_ops/services/daily_rating.py` (`rating_public_url`)
80. `get_my_books_tab_data` يعيد كل الوكلاء النشطين لا أولهم (الفرادة على موظف×شركة) ولكل `today_rating` و`worked_today`. `platform_ops/services/daily_rating.py` (`get_my_books_tab_data`)
81. تقييم اليوم و`worked_today` يصلان مع التبويب، وإلا فُتحت النجوم فارغة لصاحب شركة قيّم من الرابط فتُقرأ نقرته التالية تعديلاً يحرق تعديله الوحيد، أو عُرضت ليوم بلا عمل فردّ الخادم 400. `platform_ops/services/daily_rating.py` (`get_my_books_tab_data`)
82. الفوترة: `monthly_fee + max(consumed_quota - included_quota, 0) * overage_unit_price`؛ الرسم الثابت سطر منفصل، وسطر التجاوز يُحذف عند استهلاك ≤ الباقة. `platform_ops/services/subscription_billing.py` (`calculate_subscription_billing`)
83. `platform_ops` لا تستورد `JournalHeader`/`JournalLine`/`post_journal`؛ كل أثر مالي عبر `SalesInvoiceSerializer` ثم `post_sales_invoice` في شركة المنصة. `platform_ops/services/subscription_billing.py` (`bill_subscription_for_period`)
84. كل دورة فوترة مقفولة بـ`SubscriptionBillingRecord` فرادة `(subscription, period_start, period_end)`؛ التكرار يعيد السجل بلا فواتير ولا تدوير مضاعف. `platform_ops/services/subscription_billing.py` (`bill_subscription_for_period`)
85. التدوير: تصفير `consumed_quota` وتقديم `period_start`/`period_end` في المعاملة تحت `select_for_update`؛ وخطأ الفاتورة/الترحيل يُرجع المعاملة ويحفظ العداد والدورة. `platform_ops/services/subscription_billing.py` (`bill_subscription_for_period`)
86. `billing_customer` وأصناف الفوترة تتبع شركة المنصة المفوترة لا الزبون ولا غيرها، والأصناف `is_service=True`. `platform_ops/services/subscription_billing.py` (`billing_preflight`)
87. الدعوة لـ`offered` فقط ومن لا `hired_employee` له؛ الإصدار يبطل كل دعوة حية (`revoked_at`)، والصلاحية 1..168 ساعة وإلا 400. `platform_ops/services/applicant_followup.py` (`create_applicant_invitation`)
88. حذف إعلان له متقدمون 400 لأن `JobApplicant.job` `CASCADE` فيسقطهم وسيرهم. `platform_ops/views.py` (`JobPostingViewSet`)
89. باب الموظف: القبول يعيد جلسةً (`token`/`user`)، والدخول يقبل اسم المستخدم، و`platformTenantlessPath`/`firstCompanyGate` تمنعان نموذج التأسيس، و`/staff` خارج المزوّدات يحوّل موظّف المنصّة ذا الجلسة (`is_platform_employee` أو `is_platform_admin`) إلى `/staff/home`، ومستخدم الشركة ذو الجلسة يرى النموذج ليدخل بحساب آخر، ومن يدخل منه وليس موظّف منصّة يُرسَل إلى `/` بلا رسالة، وليس بوّابةَ صلاحيّة: الحراسة خادميّة، وغير مذكورٍ في صفحة الهبوط ولا `PublicNavbar` بقرار المالك. `platform_ops/public_hiring/views.py` (`PublicInvitationAcceptView`)
90. مغادرة `offered` تبطل الدعوات الحية تحت القفل؛ `accept_applicant_invitation` لا يقبل إلا `offered` وإلا 410 بلا إنشاء مستخدم؛ `validate_password` وسباق الاسم 400 لا 500. `platform_ops/services/applicant_followup.py` (`accept_applicant_invitation`)
91. الدورة الصفرية: `bill_subscription_for_period` تنشئ `SubscriptionBillingRecord` بلا فاتورة وتقدّم الدورة وتصفّر العداد في المعاملة نفسها. `platform_ops/services/subscription_billing.py` (`bill_subscription_for_period`)
92. `billing_preflight` بوابة التشغيل والمعاينة، وعميل الفوترة ليس من شركة الاشتراك (`billing_customer_same_tenant`). `platform_ops/services/subscription_billing.py` (`billing_preflight`)
93. `JobPostingSerializer` يجعل `is_open` للقراءة فقط؛ الإغلاق/الفتح بـ`close`/`reopen` وحدهما. `platform_ops/serializers.py` (`JobPostingSerializer`)
94. صفحة المتابعة لا تُخرج للمتقدم شيئاً من الاسم/الهاتف/البريد/`about`/`notes`/`rating`/`cv_url`، ومفاتيح التحديث العام محصورة بمجموعة. `platform_ops/public_hiring/serializers.py` (`PublicApplicantUpdateSerializer`)
95. نص حالة المتقدم من `APPLICANT_PUBLIC_STATUS_LABELS` والواجهة تعرض `status_display`؛ «مرفوض» = «لم يقع الاختيار على ملفّك هذه المرّة». `platform_ops/services/applicant_followup.py` (`applicant_public_status_label`)
96. رابط الرسالة يُفحص في الخدمة (`publish_applicant_notice`) لأن `objects.create()` لا يشغّل المدقّقات و`URLField` لا يمنع `javascript:`. `platform_ops/services/applicant_followup.py` (`publish_applicant_notice`)
97. شروط الرسالة في `_clean_notice_payload` للفردية والجماعية؛ الجماعي لإعلان واحد، والحالة المكتوبة غلطاً تُرد باسمها لا تطابق صفراً. `platform_ops/services/applicant_followup.py` (`_clean_notice_payload`)
98. `applicant_upcoming_meetings` فوق `ApplicantMeetingAttendee` لا جدول ثانٍ؛ الإضافة للحاضرين هي الدعوة، وحالة الحضور لا تخرج للمتقدم. `platform_ops/services/applicant_followup.py` (`applicant_upcoming_meetings`)
99. لا إسناد بلا أساس معتمد: `assign_platform_employee` يرفض `standard` بلا `CompanyHealthCheck` تأسيسي `approved` (`baseline_required`) إلا `onboarding` بـ`onboarding_expires_at` (حدّه `MAX_ONBOARDING_DAYS`)؛ ولا يُخلط الأساس المعتمد بدرجتي «صحة الخدمة»/«تعاون الزبون» المشتقّتين حيًّا في `CompanyHealthView`. `platform_ops/services/engagements.py` (`assign_platform_employee`)
100. الحِمل مجموع وحدات شركات الارتباطات النشطة (`employee_capacity_snapshot`)، والشركة من تعقيد أحدث أساس معتمد (1/2/3 أو `medium`)؛ تجاوز `capacity_target` 409 إلا بـ`capacity_override_reason`؛ وصفرها «لم تُضبط» لا «طاقة صفر». `platform_ops/services/capacity.py` (`_would_exceed_capacity`)
101. `approve_health_check` يرفض بلا `complexity` (`complexity_required`) وبند إلزامي بلا `evidence_value` و`evidence_note` معاً (`evidence_missing`)؛ وبعده لا تعديل (`health_check_immutable`، 409). `platform_ops/services/health_checks.py` (`approve_health_check`)
102. `transfer_engagement` يغلق القديم بـ`_execute_revoke` ويفتح جديداً بـ`predecessor`، و`reason` إلزامي، ولا يمس `CustomerAcquisition`؛ لا يُنقل إلا نشط (`not_active` 409) و`onboarding_expires_at` يُورَّث. `platform_ops/services/engagements.py` (`transfer_engagement`)
103. `compare_health_baseline` قراءة صرفة تقارن آخر فحصين تأسيسيين معتمدين بلا نسبة لموظف. `platform_ops/services/health_checks.py` (`compare_health_baseline`)
104. `create_health_check_draft` يرفض خارج `eligible_service_tenant_ids()` بـ`subscription_not_eligible`. `platform_ops/services/health_checks.py` (`create_health_check_draft`)
105. كل فعل 210-B يكتب `PlatformOperationEvent` بفاعل `SET_NULL` ومعرّف ارتباط (`X-Correlation-ID`/`uuid4`) و`domain`، بخلاف `ServiceSubscriptionEvent`. `platform_ops/services/activity.py` (`_log_operation_event`)
106. `deactivate_service_subscription` و`offboard_platform_employee` تكتبان حدث الارتباط بـ`details.source` (`subscription_deactivation`/`employee_offboarding`) وبفاعل العملية ومعرّف ارتباطها. `platform_ops/services/engagements.py` (`deactivate_service_subscription`)
107. لا gamification في لوحة المنصة. `platform_ops/views.py` (`PlatformDashboardView`)
108. `generate_usage_events_for_deliverable` لا تُستدعى إلا من `approve_work_order_deliverable_with_usage` ولا تُنتج حدثاً إلا لمُسلَّم `approved`؛ الرد والتعليق لا يحتسبان. `platform_ops/services/usage_ledger.py` (`generate_usage_events_for_deliverable`)
109. رفض `employee_error` يعيد المُسلَّم لنفس `WorkOrderDocumentLink` (`document_link_ids`) فمفتاحه يمنع حدثاً ثانياً؛ و`customer_new_info` ينشئ رابطاً جديداً فيُحتسب مستقلاً. `platform_ops/services/usage_ledger.py` (`generate_usage_events_for_deliverable`)
110. `consumed_quota` من الدفتر وحده لا `receive_channel_work_order`، وإشعار التجاوز في `_apply_usage_event_to_quota`؛ يحرسه `platform_ops/tests/test_usage_ledger.py` (`ChannelWorkOrderIsBilledOnlyByTheLedgerTest`)؛ والعدّاد مسقط تزايدي لا `SUM`. `platform_ops/services/usage_ledger.py` (`_apply_usage_event_to_quota`)
111. الكسور: `_apply_usage_event_to_quota` يزيد العدّاد بفرق تقريب مجموع الدفتر (`_ledger_chargeable_total`) بـ`ROUND_HALF_UP`؛ عكس جزئي يترك 0.50 ⇒ وحدة، و`ROUND_FLOOR` قرار تسعير. `platform_ops/services/usage_ledger.py` (`_apply_usage_event_to_quota`)
112. `_classify_usage_flags`: `source=channel` يستهلك حصة العميل ولا يمنح الموظف إنجازاً إلا لأمر `review` بوزن مستقل؛ و`staff`/`admin` يمنح الاثنين. `platform_ops/services/usage_ledger.py` (`_classify_usage_flags`)
113. `start_service_trial` و`activate_paid_subscription` يمران بـ`_require_active_service_unit_catalog` ويرفضان بـ`service_unit_catalog_required` بلا كتالوج سارٍ. `platform_ops/services/service_units.py` (`_require_active_service_unit_catalog`)
114. ربط مستند له حدث استخدام لنفس الأمر يُرفض بـ`document_already_charged` (409) إلا بـ`recount_reason` لمدير العمليات وحده (`manager_only`، 403) ويُحفظ على الرابط. `platform_ops/services/usage_ledger.py` (`link_work_order_document`)
115. الكتالوج لا يُعدَّل بعد التفعيل: نسخة جديدة تُستنسخ (`clone_service_unit_catalog_to_draft`) وتفعيلها يُنهي نافذة السابقة عند السريان. `platform_ops/services/service_units.py` (`activate_service_unit_catalog`)
116. `expected_updated_at` اختياري في `transition/`؛ عدم تطابقه مع `updated_at` ⇒ 409 (`conflict_stale_version`) مع الصف في `current`. `platform_ops/views.py` (`WorkOrderViewSet`)
117. النقل/التعليق/ربط المستند/التسليم للمسؤول `assignee` أو `IsPlatformOperationsManager`؛ زميل له ارتباط بالشركة ليس المسؤول ⇒ 403 لا 404. `platform_ops/views.py` (`WorkOrderViewSet`)
118. `PerformanceEvaluationPolicy` لا تمس `PolicyProfile`/`DEFAULT_AXIS_WEIGHTS` بأثر رجعي؛ لقطات #207 تبقى، ولقطات الـpilot تستعمل المحاور الأربعة (40/30/20/10)، ومحور الحضور يسقط منها فقط. `platform_ops/models.py` (`PerformanceEvaluationPolicy`)
119. استبعاد الإجازة المعتمدة غير منفَّذ (لا رابط بين `PlatformEmployee` و`hr`)؛ والاستبعادات الثلاثة الأخرى (onboarding، انتظار العميل، النقل قبل الاستحقاق) في `calculate_employee_pilot_performance`. `platform_ops/services/pilot_performance.py` (`calculate_employee_pilot_performance`)
120. مقام الإنجاز = مجموع `ServiceUnitCatalogEntry.units_for()` على روابط الأوامر المسندة بالصيغة نفسها للبسط؛ غير المكتلج في `uncatalogued_document_links`؛ الفائض في `raw_percent` والدرجة تُقص 100؛ والبسط والمقام لشركات `standard_tenant_ids`. `platform_ops/services/pilot_performance.py` (`calculate_employee_pilot_performance`)
121. لا payroll/ضرائب/قيود؛ `platform_ops` لا تستورد `accounting` (يحرسه `test_isolation_guard.py`)؛ السطر المالي لا يُحذف والتصحيح تسوية (`adjustment_of`) أو معكوس (`REVERSED`). `platform_ops/services/wallet.py` (`adjust_wallet_line`)
122. `EmployeeSalaryLine`/`AcquisitionCommissionLine` نموذجان لا عمود NULL لأن الفرادة المركبة لا تمنع تكرار NULL. `platform_ops/models.py` (`EmployeeSalaryLine`)
123. العمولة لـ`acquisition.acquired_by` وقت الإنشاء؛ النقل لا يغيّر المستفيد ولا الأشهر؛ وبعد `acquisition_commission_months` (3) لا سطر جديد. `platform_ops/services/wallet.py` (`_create_commission_line_for_acquisition`)
124. `REVERSED` لا تستهلك شهر عمولة؛ `PENDING` يستهلك. `platform_ops/services/wallet.py` (`_create_commission_line_for_acquisition`)
125. `reverse_wallet_line`/`adjust_wallet_line` تكتبان `PlatformActivityLog` بـ`entity_type=wallet_line:{kind}` والفاعل في `details.actor_user_id`. `platform_ops/services/wallet.py` (`reverse_wallet_line`)
126. الأهلية الشهرية: انقضاء التجربة إن وُجدت (بلا تجربة `trial_ends_at` فارغ مستحق)، ودفع مسجل (`amount_paid >= grand_total`)، والخدمة نشطة حتى نهاية الفترة؛ وإلا `PENDING` بسبب صريح. `platform_ops/services/wallet.py` (`close_compensation_month`)
127. `MonthlyCompensationClose` فرادة `(period_year, period_month)`؛ التكرار يعيد القائم؛ وتعديل السياسات لا يعيد شهراً مغلقاً؛ وتسليم معلّق ضمن الشهر يمنع الإغلاق (`MonthCloseBlockedError`/`blockers`). `platform_ops/services/wallet.py` (`close_compensation_month`)
128. `review_grace_period_hours` (48) إعلامية فقط؛ والتسليمات المعلّقة تمنع الإغلاق دوماً. `platform_ops/models.py` (`PerformanceEvaluationPolicy`)
129. إغلاق واحد للمنصة؛ أي `WorkOrderDeliverable` معلّق قُدّم خلال الشهر في أي شركة/موظف يمنع إغلاق الجميع؛ والقرار معلّق عند المالك. `platform_ops/services/wallet.py` (`close_compensation_month`)
130. `adjust_wallet_line` تولّد `PENDING` بلا `approved_by`/`approved_at`؛ الاعتماد عبر `transition_wallet_line`. `platform_ops/services/wallet.py` (`adjust_wallet_line`)
131. `get_default_compensation_policy_dict` تقرأ `_meta.get_field(...).default` لا أرقاماً مكررة. `platform_ops/services/compensation_policy.py` (`get_default_compensation_policy_dict`)
132. العزل ببابين: `IsPlatformOperationsStaff` وتضييق كل `get_queryset` يدوياً، و`DailyRatingViewSet` تحت `/api/my-agent/` لائحته `[IsAuthenticated]` ويضيّق في `get_queryset`؛ يحرسهما `platform_ops/tests/test_staff_scope_guard.py`. `platform_ops/views.py` (`DailyRatingViewSet`)
133. قشرة المنصة السماوية `.platform-surface` على جذر كل شاشة منصة (إلا `/staff` بغلافها `.staff-shell`) ولا تبلغ شاشات الزبائن؛ وهي تجاوزات للأدوات لا إعادة تعريف `--color-*` لأن Tailwind v4 يحذفها خارج `@theme`، وخارج الطبقات لتغلب `@layer utilities`، و`--color-primary` في `@theme` يبقى أزرق الشركات؛ يحرسه `platform_ops/tests/test_platform_skin.py`؛ ومركز القيادة داكن منذ 212-G، وشاشات المتقدّم العامة الثلاث (`PlatformPublicJobPage` · `PlatformInvitationPage` · `PublicApplicantTrackingPanel`) فاتحة عمداً. `frontend_v2/styles/index.css`
134. `/staff` ينتظر جواب صلاحيات هذا المستخدم لا انتهاء نداء: `usePlatformStaffCapabilitiesState` يفرّق «لم أسأل» عن «قيل لا» بـ`answeredFor` وقاعدة خالصة. `frontend_v2/hooks/usePlatformStaffCapabilities.ts`
135. الجلد كحلي مشبع (`rail #00102b`/`bg #011632`/`panel #0a2543`/`line #22476f`، `oklch` 253)، والكتلة مشتركة بين `.staff-shell` و`.ops-shell`، وتحرس الزرقةَ `test_every_skin_surface_is_navy_not_neutral_charcoal`. `frontend_v2/styles/index.css`
136. مركز القيادة بغلاف `ops-shell` مع `platform-surface` والمحددات تحمل الغلافين؛ أول قاعدة جلد بعد آخر سلم، والأرضية على `.ops-shell`، وأرضيات الغرفة الحرفية وأصناف variant محروسة. `platform_ops/tests/test_platform_skin.py`
137. حضور الاجتماع خمس حالات (حضر/غائب/عذر معلّق/مقبول/مرفوض)؛ الصفوف سلفاً غائبة، و«غائب» لا يُقيَّم قبل `meeting.end`، ولا حضور لملغى. `platform_ops/services/platform_meetings.py` (`check_in_to_meeting`)
138. `get_employee_wallet_summary`: `confirmed` و`pending` و`expected`=المؤكد+المعلّق؛ و`REVERSED` خارجها مشطوباً. `platform_ops/services/wallet.py` (`get_employee_wallet_summary`)
139. فشل القدرات يُعلَن: `usePlatformStaffCapabilitiesState` يرجع `failed`/`reload` و`WorkOrdersPanel` يعرض السبب وإعادة المحاولة. `frontend_v2/hooks/usePlatformStaffCapabilities.ts`
140. `weight_original_pct` و`raw_percent` و`uncatalogued_document_links` تُعرض في `EmployeeSelfWalletCard.tsx` و`EmployeeWalletPanel.tsx` («الأصلي ← الفعلي» والفائض سطراً وغير المكتلج تحذيراً). `platform_ops/services/pilot_performance.py` (`calculate_employee_pilot_performance`)
141. قيدٌ مقبول للـpilot: `billing_customer` من شاشة السوبر أدمن عبر خدمة الإعدادات فقط ويرفض شركة الاشتراك؛ `billing_preflight` الحارس النهائي. `platform_ops/services/subscription_billing.py` (`billing_preflight`)
142. قيدٌ مقبول للـpilot: `consumed_quota` على الدورة الجارية لحظة الاعتماد، فمُسلَّم بين `period_end` والتشغيل يُفوتر على المنتهية؛ يُشغَّل `bill_service_subscriptions` صباح أول الشهر. `platform_ops/management/commands/bill_service_subscriptions.py` (`Command`)
143. قيد pilot مقبول: مسؤول التوظيف يرى رابط الدعوة الخام؛ فيستطيع تقنيًّا قبولها بنفسه، والحساب الناتج `PlatformEmployee` بـ`hired_employee`، والدعوة تُبطل بالرفض أو بإصدار أخرى. `platform_ops/services/applicant_followup.py` (`create_applicant_invitation`)
144. قيد pilot مقبول: نقطتان يتيمتان من #207 بلا مستدعٍ من الواجهة: `ranking/` و`performance-snapshots/`؛ أمّا `performance/` (الستة القديمة) فيستدعيها `EmployeeProfileDrawer.tsx`؛ اللوحة ترتب محلياً (`sortEmployeesWorstFirst`). `platform_ops/views.py` (`PlatformEmployeeViewSet`)
145. الربحية: إيراد = الاشتراك + تجاوز بسعره؛ تكلفة تقديرية = راتب السياسة السارية في الشهر ÷ كل وحداته المعتمدة × وحدات الشركة (صفر وحدات لا يوزَّع)؛ النفقات المخصّصة مُدخَل؛ التصنيف بنسبة الهامش لا بمبلغه (`classify_profitability`) وإيراد صفري بتكلفة موجبة خاسر. `platform_ops/services/profitability.py` (`compute_customer_profitability`)
146. `REVERSAL` يخزن وحداته موجبة كالأصل فكل تجميع يقرأ `event_type` ويطرحها لا يجمعها (`signed_usage_units`). `platform_ops/services/usage_ledger.py` (`reverse_usage_event`)
147. `build_plan_fit_suggestions` خمس قواعد deterministic والترقية بالتكرار لا المقدار (تجاوز شهر يُشترى وشهران متتاليان يُرقّى)؛ و`GET` وحدها على `/profitability/`. `platform_ops/services/profitability.py` (`build_plan_fit_suggestions`)
148. الربحية لمدير العمليات وحده (`CustomerProfitabilityView`) لأنها تحمل تكلفة رواتب، بخلاف `ChampionsBoardView`. `platform_ops/views.py` (`CustomerProfitabilityView`)
149. Champions إيجابية فقط: ست فئات شهرية بلا رواتب/قيم عمولات ولا أسماء عملاء ولا ترتيب للأسوأ — القمة وحدها ولا دخول دون حد العينة. `platform_ops/services/champions.py` (`build_champions_board`)
150. `capacity_target` لوحدات حِمل الشركات (1/2/3) وأوامر العمل، و`monthly_units_target` سقف مقام الإنجاز بوحدات الكتالوج شهرياً؛ وصفر كلٍّ «لم يُضبط» لا «طاقة صفر». `platform_ops/models.py` (`PlatformEmployee`)
151. المستهدف سقف على مقام الإنجاز: `min(monthly_units_target, assigned_eligible_units)`، فخفضه يرفع الدرجة؛ والمقادير من وحدات العمل المُسنَد (`received_at`) لا المعتمَد. `platform_ops/services/capacity.py` (`suggest_monthly_units_targets`)
152. `basis=self` للأدنى/الوسيط/الأعلى للأشهر المكتملة، `peers` بلا تاريخ، `no_history` بـ`targets=None`؛ الشهر الجاري لا يُقاس؛ الضبط للمدير (`manager_only`) والمقادير `null` لصاحبها؛ وكل تغيير في `PlatformActivityLog`. `platform_ops/services/employee_profile.py` (`set_employee_targets`)
153. المستهدف في `policy_snapshot["monthly_units_target"]` ويُقرأ عند إعادة الالتقاط فلا يغيّر تسعير شهر مغلق. `platform_ops/services/pilot_performance.py` (`capture_pilot_performance_snapshot`)
154. قبول الاعتراض لا يمس الدرجة؛ التصحيح عند المصدر ثم إعادة اللقطة عبر `POST /performance-review-requests/{pk}/recapture/` بطلب مقبول لنفس الشهر (`review_request_not_accepted`)، ولا تمس المحفظة. `platform_ops/services/champions.py` (`recapture_performance_after_accepted_review`)
155. الحضور من `request.user`؛ الاجتماع عبر `get_queryset` المضيَّقة (404 لغير المدعو)؛ النافذة `start−15` دقيقة حتى `end`؛ والاعتذار `excused_pending` دائماً والجديد يمحو بتاً سابقاً. `platform_ops/services/platform_meetings.py` (`check_in_to_meeting`)
156. `invite_employees_to_meeting` بـ`bulk_create(..., ignore_conflicts=True)` لا التقاط `IntegrityError` الذي يتراجع عن الدفعة كلها. `platform_ops/services/platform_meetings.py` (`invite_employees_to_meeting`)
157. الإلغاء يُقيَّد على كل مدعوّ والفاعل في `details.actor_user_id`، والمدعو يرى الإلغاء، والتكرار لا يكتب سجلاً ثانياً. `platform_ops/services/platform_meetings.py` (`cancel_platform_meeting`)
158. الغرفة من `data.employees` كاملة لا `filteredEmployees`، و«في اجتماع» من `is_in_meeting` المحسوب خادمياً. `frontend_v2/components/platform/PlatformOpsDashboard.tsx`
159. حارس ساكن يقرأ `WorkspaceRoom.tsx` و`index.css` ويعيد حساب الصناديق على ثلاثة عشر عرضاً. `platform_ops/tests/test_workspace_room.py`
160. الغياب `absent` وحدها لا `total - attended`؛ وزر الدخول لا يُعطَّل بساعة المتصفح والخادم يرد `outside_check_in_window`. `frontend_v2/utils/meetingAttendanceTally.ts`
161. `specialty` مفتاح سياسة يُطابَق بـ`PolicyProfile.specialty`؛ و`job_title` عرض بلا أثر حسابي. `platform_ops/models.py` (`PlatformEmployee`)
162. `save()` لا يستدعي المدقّقات وSQLite يبتلع الطويل بينما MySQL يرد 1406؛ `field.clean(...)` ترد 400 برسالة عربية. `platform_ops/services/employee_profile.py` (`set_employee_profile_card`)
163. `is_in_meeting` حضور `ATTENDED` على غير ملغى نافذته `start <= now <= end` شاملة الحدين؛ نافذة التسجيل المبكر ليست اجتماعاً؛ واستعلام واحد قبل الحلقة. `platform_ops/services/dashboard.py` (`get_platform_dashboard_summary`)
164. الحقل الغائب عن حمولة اللوحة لا يُرى؛ والصورة داخل دائرة الوجه نفسها. `platform_ops/services/dashboard.py` (`get_platform_dashboard_summary`)
165. لا رقم مال مخترع: حمولة `get_platform_dashboard_summary` بلا مبيعات/إيراد، ويحرسه `platform_ops/tests/test_dashboard_shell_contract.py`. `platform_ops/services/dashboard.py` (`get_platform_dashboard_summary`)
166. البطاقة لا تُرسَم قبل حمولتها؛ المجاميع من `data.employees` وغيابها أصدق من صفر يُقرأ «لا أمر متأخر». `frontend_v2/components/platform/PlatformOpsDashboard.tsx`
167. `PlatformPresenceDay` دفتر حضور كترا لا `hr.AttendanceDay`، يُجمع بالفجوات بين النبضات مسقوفةً بـ`PRESENCE_HEARTBEAT_GRACE_SECONDS` لا بعدّ النبضات؛ أثره معامل على المركّب (`presence_discipline_factor`) لا محور خامس، متوسّطه على الأيام ذات النبضة فقط، وعتبة الصفر تطفئه، وسقف اليوم لا ينزل تحت 100٪ (`_validate_presence_policy`)، والعتبة والسقف مجمّدان في `policy_snapshot` وينسخهما `clone_performance_evaluation_policy_to_draft` يدوياً حقلاً حقلاً فالمنسيّ يرتدّ للافتراض؛ ونقطة السجلّ تقرأ `calculate_employee_pilot_performance` لا الدالّة مباشرةً؛ والنبضة (`usePlatformPresenceHeartbeat.ts`) تُركَّب في `AppLayout` لموظّف المنصّة وحده بعد حسم الجواب. `platform_ops/models.py` (`PlatformPresenceDay`)
168. مهام المنصة: الحالة من الإسنادات و`completed_at` عند اكتمال الكل؛ `ALL` للنشطين والمجمَع للنشط؛ القبول/التسليم لصاحب الإسناد؛ الرفض يعيدها مفتوحة (`RETURNED` أو حذف إسناد المجمَع) بلا `REJECTED`؛ والقبول الجزئي («مقبول بس لسّا ما خلص») يعيد الإسناد `IN_PROGRESS` ولا يُقفله؛ وملاحظة المراجع إلزامية على الرفض وعلى القبول الجزئي؛ الفردي إجباري والمجمَع اختياري دائماً، والجماعية (محدَّدون · الجميع) وحدها يختار المدير إجباريّتها، واختياريّتها تولد `OFFERED`؛ دور المرفق بقيد قاعدة (`platform_ops_task_attachment_role_is_coherent`)؛ الخيط يُرشَّح لكل قارئ واللوح أربعة استعلامات ولا يُرشَّح على «نشط»؛ وملاحظة المدير يراها الموظف افتراضًا و`MANAGER_ONLY` لا تخرج إليه؛ و`?employee=` على `assignments/` يُطبَّق بعد تضييق غير المدير؛ ورفع الموظف شرطه إسناد قائم لا مقبول، ويُرفض قبل البايتات (`assert_platform_task_is_assigned_to` قبل `upload_media_file`)؛ والمسندة شخصيًّا تولد `ACCEPTED`. `platform_ops/services/staff_tasks.py` (`review_platform_task_submission`)
169. شبكة الحضور: صف لكل `identity_key`؛ خلية غائبة «لم يُدعَ»؛ النافذة 60 يوماً خلفاً و30 أماماً وسقف 366 بـ`filter_local_date_range`؛ تاريخ مستحيل 400؛ التصدير فعل مستقل مع تهريب الخلايا؛ ومسؤول التوظيف وحده. `platform_ops/services/applicant_meetings.py` (`build_applicant_attendance_matrix`)
170. `PlatformEmployeeNoteViewSet` يقبل `?employee=`/`?task=` بعد تضييق غير المدير وغير الرقمي 400؛ و`task` مُسند للموظف وإلا `task_not_assigned_to_employee`؛ والإضافة لـ`is_platform_admin`. `/staff` المدخل الوحيد للقشرة الداكنة مع `staffDoorFor` وزر العودة. `platform_ops/views.py` (`PlatformEmployeeNoteViewSet`)

## الاختبارات المهمة
- **الاشتراك والارتباط:** `platform_ops/tests/test_subscription_management.py` · `test_subscription_billing.py` · `test_engagement_lifecycle.py` · `test_health_and_capacity.py`.
- **العمل والأداء:** `platform_ops/tests/test_work_orders.py` · `test_usage_ledger.py` · `test_pilot_performance_wallet.py` · `test_customer_profitability.py`.
- **اليومي والحضور والتوظيف:** `platform_ops/tests/test_daily_ratings_and_books.py` · `test_dashboard_and_notifications.py` · `test_platform_presence.py` · `test_hiring_portal.py` · `test_applicant_meetings.py`.
- **الواجهة والبوابة:** `platform_ops/tests/test_employee_door.py` · `test_staff_scope_guard.py` · `test_platform_skin.py`؛ وe2e `frontend_v2/e2e/platform-ops-full-journey.spec.ts`.
