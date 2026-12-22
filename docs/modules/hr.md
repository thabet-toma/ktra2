# hr — الموظفون والرواتب والمهام والحضور، ودفتر المصاريف الشخصي لكل مستخدم

## الغرض
يجمع الـapp ثلاثة: **الرواتب** (دائم شهري وجزئي بالساعة، ساعات وغيابات، كشوف وسندات عبر `accounting`)، و**المهام والحضور والنقاط** القديمة (`Task` · `AttendanceRecord` · `PointsHistory` بلا خدمات)، و**المصاريف الشخصية** دفتر جيب لكل مستخدم معزول بالمستخدم لا بالشركة وبلا أثر محاسبي. ويستضيف المصادقة والأجهزة والمستخدمين، وفوقه وحدة `hr_suite` المرخَّصة: هيكل وحضور وورديات وإجازات وطلبات وعقود وسلف وESS.

## أهم الملفات
- `hr/models.py` — كل النماذج؛ `hr/serializers.py` — المُسلسِلات وتحققات الأجر.
- `hr/payroll.py` — الشجرة والاحتساب والترحيل والسلف؛ `hr/payroll_api.py` — ViewSets الرواتب وحراسة `hr.payroll.*`.
- `hr/views.py` — المهام والحضور القديم والنقاط والمصاريف؛ `hr/auth_api.py` · `hr/device_api.py` · `hr/authentication.py` — الدخول والأجهزة.
- `hr/urls.py` — `router` و`suite_router` (`SimpleRouter`) والمصادقة وESS؛ `hr/suite.py` — `HrSuiteViewSetBase` والترخيص.
- `hr/org_api.py` · `hr/attendance.py` · `hr/attendance_api.py` — الهيكل والحضور والاستيراد؛ `hr/ess_api.py` — ESS والخنق؛ `hr/leave.py` · `hr/requests.py` · `hr/requests_api.py` — الإجازات والطلبات؛ `hr/contracts.py` · `hr/contracts_api.py` — العقود والمسير؛ `hr/notify.py` — الإشعارات.
- `core/reports/hr.py` · `core/reports/hr_attendance.py` — التقارير؛ `core/modules.py` · `core/plans.py` · `core/access.py` — الترخيص والحدود والصلاحيات.
- الواجهة: `frontend_v2/components/hr/PayrollPage.tsx` · `frontend_v2/components/personal/MyAccountPage.tsx` · `frontend_v2/utils/payroll.ts` · `frontend_v2/utils/printReport.ts`.

## الـModels
كلها في `hr/models.py`، وكل model يحمل `tenant` FK إلا ثمانية: `PersonalExpense` · `PersonalExpenseSheet` · `PersonalExpenseCategory` · `UserDevice` معزولة بـ`user`، و`TaskSubmission` · `ApprovalStep` · `PayslipAdvance` · `ContractComponent` بلا عزلٍ ذاتي فتُفلتر عبر أبيها (`task` · `request` · `payslip` · `contract`).
- `Task` — مهمة قديمة (`tenant`، `assigned_to`).
- `TaskSubmission` — تسليم (`task`، `user`، `status`).
- `AttendanceRecord` — حضور قديم (`user`، `date`، `status`)؛ فريد `(user, date)`.
- `PersonalExpense` — مصروف شخصي (`user` فقط، **بلا tenant ولا FK محاسبي**؛ `date`، `amount`، `category`، `sheet`).
- `PersonalExpenseSheet` — ورقة (`user`، `name`)؛ فريد `(user, name)`.
- `PersonalExpenseCategory` — فئة (`user`، `key`، `label`)؛ فريد `(user, key)`.
- `Employee` — دائم `monthly` أو جزئي `hourly`؛ `account` PROTECT، `user` SET_NULL؛ فريد `(tenant, code)`.
- `WorkLog` — ساعات يوم (`employee`، `date`، `hours`)؛ فريد `(employee, date)`.
- `AttendanceAdjustment` — غياب/تأخير (`kind`، `days`/`minutes`، `is_deductible`).
- `Payslip` — لقطات الكشف (`net`، `advance_deduction`، `net_payable`، `status`)؛ `employee` PROTECT، `run` SET_NULL؛ فريد `(employee, period_start, period_end)`.
- `PayrollPayment` — صرف (`date`، `amount`، `payslip` SET_NULL، `cash_account`).
- `PointsHistory` — نقاط يوم (`user`، `date`، `total_points`)؛ فريد `(user, date)`.
- `Department` — قسم شجري (`parent`، `branch`، `manager` موظف)؛ فريد `(tenant, name)`.
- `JobTitle` — مسمّى (`department`)؛ فريد `(tenant, name)`.
- `WorkLocation` — موقع بصمة (إحداثيات، نصف قطر، جيو/صورة/IP)؛ فريد `(tenant, name)`.
- `Shift` — وردية بفترة أو فترتين (سماح، إضافيّ، عطلة أسبوعية)؛ فريد `(tenant, name)`.
- `ShiftAssignment` — إسناد (`employee`، `shift` PROTECT، `start_date`، `end_date` فارغ=مفتوح).
- `CheckEvent` — بصمة خام لا تُعدَّل/تُحذف (`accepted`، `reject_reason`، `is_voided`).
- `AttendanceDay` — يوم مشتق (`employee`+`date` فريدان، `shift`، `status`، `is_manual_override`).
- `LeaveType` — نوع إجازة باستحقاقه؛ فريد `(tenant, name)`.
- `Holiday` — عطلة (`date`، `name`)؛ فريد `(tenant, date)`.
- `LeaveBalanceAdjustment` — تسوية رصيد (`employee`، `leave_type` PROTECT، `days` موجب/سالب).
- `ApprovalRule` — توجيه (`kind`، `department`، `branch`، `level`، `approver_user` فارغ=أي حامل)؛ `specificity` الأعلى يغلب.
- `EmployeeRequest` — طلب أربعة أنواع (`leave`/`advance`/`expense`/`other`؛ `status`، `date_from`/`date_to`، `amount`، `installments`).
- `ApprovalStep` — مستوى (`request`، `level`، `approver_user`، `status`)؛ فريد `(request, level)`.
- `Advance` — سلفة (`total`، `monthly_installment`، `remaining`، `status`، `is_disbursed` = وجود دفعة).
- `Contract` — عقد (`start_date`/`end_date`، `pay_type`، `overtime_multiplier`، `status`).
- `PayrollRun` — وعاء مسير (`period_start`/`period_end`، `branch`/`department`، `status`).
- `PayslipAdvance` — ربط خصم (`payslip`، `advance`، `amount`)؛ فريد `(payslip, advance)`.
- `ContractComponent` — بند عقد ثابت (`contract`، `kind`، `name`، `amount`).
- `UserDevice` — جهاز دخول (`key` فريد، `is_primary`)؛ `user` فقط **بلا tenant**؛ فرادة `primary_user_key` المُولَّد (أساسي واحد لكل مستخدم، والتنزيل بـ`select_for_update`).

## دوال الـservices العامة
**`hr/payroll.py`** (لا يوجد `hr/services.py`): `money` تقريب قرشين؛ `get_payroll_parent_account` (2112) · `get_payroll_expense_account` (5201) · `next_employee_code` · `ensure_employee_account` (حساب الموظف الابن ويتبع اسمه) · `employee_balances` · `employee_balance` · `attendance_totals` · `advance_installment` · `compute_payslip` · `apply_computation` · `post_payslip`/`unpost_payslip` · `resolve_payment_source` · `post_payroll_payment`/`unpost_payroll_payment`.
**`hr/attendance.py`** — `evaluate_punch` · `resolve_attendance_date` · `recompute_attendance_day` · `haversine_meters` · `ip_is_allowed` · `shift_for` · `open_check_in`.
**`hr/leave.py`** — `leave_balance` · `available_days` · `accrued_days` · `taken_days` · `adjusted_days` · `approved_leave_on`.
**`hr/requests.py`** — `build_steps` · `submit` · `approve` · `reject` · `cancel` · `apply_approval`.
**`hr/contracts.py`** — `effective_terms` · `active_contract` · `daily_rate` · `minute_rate` · `overtime_multiplier` · `expiring_contracts`.
**`hr/notify.py`** — `request_submitted` · `request_decided`؛ **`hr/suite.py`** — `HrSuiteViewSetBase`؛ **`hr/attendance_api.py`** — `parse_attendance_csv`.

## الـendpoints
الجرد الكامل المولَّد في `docs/API_INDEX.md`؛ كل المسارات تحت `/api/hr/` (`hr/urls.py`) ومسارات كل وحدة في قسمها. غير البديهي:
- الرواتب القديم مفتوح لكل شركة: `employees/` (الإنشاء يفحص `hr.employees` ويفتح الحساب في صفقة واحدة، و`statement/` كشف الكشوف والسندات والرصيد، و`ess-access/` خلف `hr_suite` و`admin.members.manage` بلا كلمة مرور صالحة)؛ `payslips/` (الاحتساب في الحفظ و`preview/` من `compute_payslip` و`post_slip/`/`unpost/` بصلاحية `hr.payroll.post`)؛ `payroll-payments/` (الحفظ والترحيل صفقة واحدة، والحذف يلغي القيد ثم يحذف، و`PUT`/`PATCH` 400).
- الصلاحيات `hr.payroll.view`/`manage`/`post`؛ المحاسب القانوني محجوب عن `/api/hr/` عدا `/api/hr/auth/`؛ المصاريف الشخصية وأوراقها وفئاتها من `request.user`؛ `hr_suite` على `suite_router` (`SimpleRouter`) ببوابة `require_module` أولاً (404)؛ ESS تحت `/api/hr/ess/` من `request.user`؛ مصادقة الأجهزة `auth/devices/` بمفتاح لكل جهاز و`Token` + `X-Tenant-Id`.

## الكشفان — مسير الرواتب وكشف الساعات
تقريران في `core/reports/hr.py` خلف `hr.payroll.view` (Excel/CSV/طباعة من الشاشة العامة): `payslips` «كشوف الرواتب» من لقطات `Payslip` والخصم مفكَّكاً، و`timesheet-daily` «كشف الساعات اليومي» صفٌّ لكل موظف وعمودٌ لكل يوم من `WorkLog` و`AttendanceAdjustment` ومجاميعها.
سقف الفترة 31 يوماً (`TIMESHEET_MAX_DAYS`) وتجاوزه 400، والافتراضي «هذا الشهر»؛ التطابق وفوق الدوام في 14، والحارس `hr/tests/test_payroll_reports.py`.

## الورقتان اللتان تُسلَّمان بيد الموظف
تُطبعان من `frontend_v2/components/hr/PayrollPage.tsx` عبر `frontend_v2/utils/printReport.ts` بلا نقطة API جديدة، والبناء في `frontend_v2/utils/payroll.ts` (`buildPayslipPrint` · `buildDailySheet`).
قسيمة الراتب بخمسة أسطر وتوقيعين، وكشف الدوام صفٌّ لكل يوم ومجاميعه؛ القاعدة 14.

## وحدة الموارد البشرية الموسّعة (`hr_suite`) — بابان في تطبيق واحد
سطحٌ **مرخَّص لكل شركة** بمفتاح `hr_suite` (`core/modules.py`)، وسطح الرواتب القديم (`employees` · `payslips` · `work-logs` · `attendance-adjustments` · `payroll-payments`) مفتوح لكل شركة ولا يصير مرخَّصاً.
كل ViewSet جديد يرث `hr/suite.py` (`HrSuiteViewSetBase`) فيمرّ بـ`require_module` ثم `require_perm` على `suite_router`، والحارس `SuiteGateTest` في `hr/tests/test_hr_suite_org.py`.
باب «الحضور والغياب» لغير المرخّصة دعوة ترقية (C2-6) عبر `ModuleLicenseGuard`؛ القاعدة 15.

### الصلاحيات ودور الخدمة الذاتية
مفاتيح الوحدة في `core/access.py` (`PERMISSIONS`) تحمل `"module": "hr_suite"` فتسقط بلا ترخيص: `hr.org.manage` · `hr.shifts.manage` · `hr.attendance.manage` · `hr.leave.manage` · `hr.requests.view` · `hr.requests.approve` · `hr.contracts.view` · `hr.contracts.manage` · `ess.self`.
`ess.self` يملكه كل عامل، والخادم يحلّ الموظف من `request.user`.
دور `ess` أضيق دور (`ess.self` وحدها) مربوط بالوحدة في `ROLE_MODULES` وقيمته في `UserCompanyMembership.ROLE_CHOICES` (`tenants/migrations/0024_hr_settings_and_ess_role.py`)؛ ولماذا لا `employee` في التاريخ؛ القاعدة 16.

### الهيكل التنظيمي (M1)
`Department` شجرة بـ`parent` ومديرها `Employee` لا مستخدم، و`JobTitle`؛ وعلى `Employee` حقول اختيارية `branch` · `department` · `job_title_ref` مع بقاء النصّ `job_title`.
المسارات `/api/hr/departments/` و`/api/hr/job-titles/` (`hr/org_api.py` — `DepartmentViewSet` · `JobTitleViewSet`)؛ القاعدة 19.

### الحضور والانصراف (M2) — سجلٌّ خام ويومٌ مشتقّ
`CheckEvent` بصمة خام بموقعها وصورتها وشبكتها **والمرفوضة أيضاً بسببها**، و`AttendanceDay` يوم مشتق بقيد (موظف، تاريخ) تعيد بناءه `recompute_attendance_day`.
المنطق في `hr/attendance.py`: `evaluate_punch` · `resolve_attendance_date` · `recompute_attendance_day` · `haversine_meters` · `ip_is_allowed` · `shift_for` · `open_check_in`.
المسارات `/api/hr/work-locations/` · `/shifts/` · `/shift-assignments/` · `/check-events/` (+`{id}/void/`) · `/attendance-days/` (+`{id}/override/`، `recompute/`) و`import/` (`hr/attendance_api.py`)؛ القواعد في 17 و18.

### الخدمة الذاتية (M3) — وأساس التطبيق الخارجي
الموظف يُؤخذ من صاحب الجلسة، والقاعدة 16 تحكم السلوك كله.
المسارات تحت `/api/hr/ess/`: `GET me/` · `my-day/` · `my-month/?month=` · `my-schedule/` · `my-payslips/` (المرحّلة وحدها) و`POST check-in/` · `check-out/` عبر `hr/ess_api.py`؛ ثلاث طبقات `hr_suite` ثم `ess.self` ثم ربط الموظف.
عقد التطبيق: `POST /api/hr/auth/login/` يعيد `{token, user}` بمفتاح لكل جهاز منذ #168 (`UserDevice`)، والمفتاح لا تنتهي صلاحيته بل يُبطَل، وصفوف `authtoken` القديمة لا يُصادَق بها (`hr/authentication.py` (`DeviceTokenAuthentication`))، والدخول الفاشل محدود بـ10 كل 15 دقيقة لكل بريد ولكل IP ثم 429 مع `Retry-After`، وكل نداء يحمل `Authorization: Token <t>` و`X-Tenant-Id`، والصورة تُرفع بـ`POST /api/media/upload/` ثم رابطها في `{lat, lng, accuracy?, photo_url?}`؛ شركة بلا `hr_suite` تردّ 404؛ القواعد السلوكية (الرفض، العدّاد، المسودّة، نسبة الحضور، الخنق) في 16.

### الاستيراد والتقارير (M4)
استيراد الحضور عبر `POST /api/hr/attendance-days/import/` (`hr/attendance_api.py` (`parse_attendance_csv`))، بترويسة اختيارية عربية أو إنجليزية بأي ترتيب، والخطأ يُجمَع برقم سطره؛ الصيغة والسقف و`dry_run` في القاعدة 23.
ثلاثة تقارير في `core/reports/hr_attendance.py` (`module="hr_suite"`، 404): `hr-attendance-grid` (سقف 31) · `hr-attendance-summary` · `hr-check-events`.
والفهرس يصفّي بالوحدة ثم الصلاحية في `core/reports_api.py` (`reports_catalog`).

### الإجازات والطلبات والموافقات (M5)
رصيد الإجازة محسوب من دفتره لا مخزَّن في عمود (`hr/leave.py` (`leave_balance`))؛ المعادلة والحجز في القاعدة 20.
آلة حالات واحدة لأربعة أنواع في `hr/requests.py` (`build_steps` · `submit` · `approve` · `reject` · `cancel`) ومساراتها `leave-types/` · `holidays/` · `leave-adjustments/` · `approval-rules/` · `requests/` · `advances/` (`hr/requests_api.py`)؛ القواعد في 20 و21.
الإشعارات خادمية في `hr/notify.py` (`request_submitted` · `request_decided`) عبر `core/hooks.py` (`write_notification`) الذي ينفّذه `bridge/hooks.py` (`write_notification`) ويسجّله `BridgeConfig.ready()`، فلا يستورد `hr/notify.py` `bridge`؛ لا تُسقط الفعل، وتطابق `frontend_v2/types/notification.ts`.

### العقود (M6) — مصدر أرقام الراتب
سؤال واحد لكل من يحتاج رقماً: `effective_terms` في `hr/contracts.py`؛ العقد النشط يتقدّم وحقول `Employee` تبقى fallback بلا هجرة هدّامة؛ بنود العقد مبالغ ثابتة (`ContractComponent`) بلا لغة صيغ.
المسار `/api/hr/contracts/` (`hr/contracts_api.py` — `ContractViewSet`)؛ القاعدة 22.

### تكامل الرواتب والسلف والمسير (M7)
`compute_payslip` يجمع ثلاثة مصادر: الشروط من `hr/contracts.py` · الحضور من `AttendanceDay` · المدخلات اليدوية (`AttendanceAdjustment` و`WorkLog`).
`net` للدفاتر و`net_payable` لما يستلمه الموظف؛ معادلة الإضافي في 22.ب.
السلفة تُصرف بـ`PayrollPayment` بمرجع `advance`، والمسير في `/api/hr/payroll-runs/` (`hr/contracts_api.py` (`PayrollRunViewSet`)) يمرّ كل قسيمةٍ فيه بـ`compute_payslip` و`post_payslip`؛ القاعدتان 22.ج و22.د.

### الحدود والتقارير (M8)
حدّ خطة `hr.employees` في `core/plans.py` (`enforce_limits`): Basic 10 · Pro 50 · Enterprise ∞، ويعدّ النشطين وحدهم ويُفحص قبل الإنشاء في `EmployeeViewSet.perform_create`.
تقرير رابع `hr-leave-balances` في `core/reports/hr_attendance.py`.

## الاعتماديات
**يعتمد على:** `accounting` عبر services (`post_journal` · `resolve_default_cash_account` · `unpost_document`) ونماذج `Account`/`JournalLine` للقراءة و`allocate_child_account_code` (`hr/payroll.py`)؛ `tenants` (`ensure_operational_account` لحساب 5201)؛ `core` (`BaseTenantViewSet` · `get_tenant` · `require_perm` · `require_module` · `enforce_limits` · `TenantScopedPrimaryKeyRelatedField` · `core/hooks.py` (`write_notification`))؛ `accountant_portal` (`LegalAccountantRoutePermission`)؛ `bridge` (`FirestoreMirrorDoc` في `hr/auth_api.py` وحده؛ `hr/notify.py` يكتب عبر `core.hooks`).
**يعتمد عليه:** `core/reports/hr.py` و`core/reports/hr_attendance.py` يقرآن نماذج `hr`؛ واجهة `frontend_v2` تستهلك `/api/hr/`.

## قواعد لا يجوز كسرها
التفصيل والأسباب في `docs/history/modules/hr.md`.

1. **لا مسار محاسبي موازٍ:** كل قيد عبر `post_journal` وكل تراجع عبر `unpost_document` بلا `JournalLine` مباشرة؛ `hr/payroll.py` (`post_payslip`).
2. **اعتماد الكشف سطران:** مدين 5201 ودائن حساب الموظف 2112x بـ`net`، والصرف مدين حسابه ودائن الصندوق/البنك؛ `hr/payroll.py` (`post_payslip`) و`hr/payroll.py` (`post_payroll_payment`).
3. **الاحتساب خادمي:** الحفظ (`perform_create`/`perform_update`) والمعاينة من `apply_computation` و`compute_payslip` نفسها؛ `hr/payroll.py` (`compute_payslip`)؛ يحرسه `test_preview_matches_the_saved_slip`.
4. **الكشف المرحّل مجمَّد:** لا تعديل ولا حذف ولا إعادة احتساب، ولا يُرحَّل صافيه ≤ 0؛ `hr/payroll_api.py` (`PayslipViewSet`).
5. **لا إلغاء ترحيل كشف صُرفت منه دفعات**؛ `hr/payroll.py` (`unpost_payslip`).
6. **موظف دخل الدفاتر يُعطَّل ولا يُحذف**؛ `hr/payroll_api.py` (`EmployeeViewSet`).
7. **سند الصرف يُرحَّل مع الحفظ في صفقة واحدة** ولا يُعدَّل بل يُحذف ويُنشأ غيره؛ `hr/payroll_api.py` (`PayrollPaymentViewSet`).
8. **ثلاث صلاحيات:** `hr.payroll.view` قراءة و`hr.payroll.manage` كتابة و`hr.payroll.post` ترحيل وكل كتابة على سندات الصرف؛ `hr/payroll_api.py` (`require_perm`).
9. **الكتابة لا تقبل موظف شركة أخرى** ولو مرّ المعرّف في الجسم؛ `hr/serializers.py` (`EmployeeRefMixin`).
10. **المصاريف الشخصية معزولة بالمستخدم لا بالشركة**، بلا قيد، ومدير الشركة ليس استثناءً؛ `hr/views.py` (`PersonalExpenseViewSet`).
11. **شاشتها في «حسابي» (مسار `/my-account`) لا قوائم الشركة** — إعادتها لقائمة الشركة تُوهم أنها مصروف شركة؛ `frontend_v2/components/personal/MyAccountPage.tsx`.
12. **`PersonalExpenseCategory.key` خادمي** يُولَّد بـ`next_key` ولا يُعدَّل من العميل؛ `hr/views.py` (`PersonalExpenseCategoryViewSet`)؛ يحرسه `test_key_is_server_owned_and_cannot_be_rewritten`.
13. **المحاسب القانوني محجوب عن `/api/hr/`** عدا `/api/hr/auth/`؛ `accountant_portal/permissions.py` (`LegalAccountantRoutePermission`).
14. **الكشفان والورقتان:** كشف الساعات اليومي ومسير الرواتب يقرآن المقياس نفسه لكل نوع: ساعات الجزئي `worked_hours`، وغياب الدائم وتأخيره `absence_days`/`late_minutes`. لكن الكشف اليومي يقرأ `WorkLog` و`AttendanceAdjustment` وحدهما، و`compute_payslip` يضيف غياب `AttendanceDay` وتأخيره، فالتطابق مضمون لشركةٍ بلا أيام حضور مشتقة فقط. وعمود «فوق الدوام» في الكشف معلومة لا تُسعَّر، والمسعَّر `AttendanceDay.overtime_minutes`. الورقتان المطبوعتان لا تشتقّان مبلغاً ولا «المتبقّي» بل تطبعان `paid_total`/`balance` كما وردا، وتطبعان الصفر، وفي ورقة الدوام صفٌّ لكل يوم وعمود الساعات للجزئي وحده؛ `core/reports/hr.py` (`_timesheet_daily`) و`frontend_v2/utils/payroll.ts` (`buildPayslipPrint`).
15. **بوابة `hr_suite`:** كل ViewSet يرث `HrSuiteViewSetBase` فيفحص `require_module` أولاً (404 لا 403) ثم `require_perm` ومساراتها على `SimpleRouter`؛ السطح القديم غير مرخّص ولا يصير كذلك؛ `hr/suite.py` (`HrSuiteViewSetBase`).
16. **الخدمة الذاتية:** الموظف يُؤخذ من `request.user` لا من معرّفٍ في الطلب، وغياب الربط 404. البصمة المرفوضة ردّها 200 مع `accepted=false` والسبب، و4xx لخطأ الترتيب وحده (دخولٌ فوق دخولٍ مفتوح، أو خروجٌ بلا دخول). العدّاد يُحسب من `open_session.since` و`server_now` لا من ساعة الجهاز. القسيمة المسودّة لا تُعرض. نسبة الحضور على الأيام المتوقَّعة وحدها، و`null` حين لا يوم متوقَّع. الخنق 120/دقيقة (`EssThrottle`) و10/دقيقة للبصمة (`EssPunchThrottle`)، وكلاهما يرث `UserRateThrottle` لأن `ScopedRateThrottle` لا يخنق `@api_view`. و`ess-access/` ينشئ حساباً بلا كلمة مرور قابلة للاستعمال؛ `hr/ess_api.py` (`EssThrottle`).
17. **البصمة الخام واليوم المشتق:** `CheckEvent` لا يُعدَّل ولا يُحذف: المرفوضة تُحفظ بسببها، والتصحيح إبطالٌ عبر `void/` (`is_voided`)، وكلتاهما خارج حساب اليوم. `AttendanceDay` لا يُدخل ولا يُعدَّل مباشرة، وتصحيحه عبر `override/` الذي يرفع `is_manual_override` فلا تمسّه `recompute_attendance_day` بعدها، وإرسال `is_manual_override=false` يعيده لحكم بصماته. `recompute_attendance_day` حتمية ومقفولة. الوردية الليلية تُنسب ليوم بدايتها، ومعها كل بصمة حتى 4 ساعات بعد **نهاية الوردية** (`OVERNIGHT_GRACE`). ومصدر اليوم `timezone.localdate()` وحدها؛ `hr/attendance.py` (`resolve_attendance_date`).
18. **سياسات الحضور والحياد المالي:** يومٌ بلا وردية لا يُعلَن غياباً (`hr_absence_requires_shift` يقلبها). قائمة IP الفارغة تعني بلا قيد شبكة. نافذة التاريخ فلترٌ لـ`list` وحدها، لأن تطبيقها على السجل المفرد يردّ `void/` و`override/` على شهرٍ ماضٍ بـ404. إحداثيات المتصفّح ادّعاءٌ لا إثبات. وكود الحضور لا يكتب قيداً ولا حساباً ولا مبلغاً، والأثر المالي يبدأ حين يقرأ `compute_payslip` صفوف `AttendanceDay`؛ `hr/attendance.py` (`evaluate_punch`).
19. **الهيكل التنظيمي:** قسم يضم موظفين أو أقساماً تابعة يُعطَّل ولا يُمحى ومسمّى مستعمل كذلك؛ `parent` لا يكون القسم ولا أحد فروعه؛ وكل FK عبر `TenantScopedPrimaryKeyRelatedField`؛ `core/api_defaults.py` (`TenantScopedPrimaryKeyRelatedField`).
20. **رصيد الإجازة مشتق من دفتره:** الرصيد = منحة السنة + استحقاق شهري × شهور الخدمة + تسويات − المعتمَد هذه السنة. السنة تقويمية، وشهور الاستحقاق تُعدّ من الأحدث بين بدايتها وتاريخ التعيين. والطلب قيد المراجعة يحجز من `available_days`؛ `hr/leave.py` (`leave_balance`).
21. **الطلبات والاعتمادات:** الحالة تتغيّر بأفعالٍ صريحة (`submit`/`approve`/`reject`/`cancel`) لا بـ`PATCH`، وقيد المراجعة لا يعدّله صاحبه، والمسودّة وحدها تُحذف، والمعتمَد لا يُلغى بـ`cancel`. مستويات الاعتماد (بحدّ `MAX_LEVELS`) تُنشأ كاملةً عند التقديم، والرفض يقطع السلسلة. المعتمِد المسمّى لا يتجاوزه أحد، والمستوى بلا اسم يبتّه أي حامل `hr.requests.approve`. القاعدة الأخصّ (`ApprovalRule.specificity`) تغلب، وبلا قواعد مستوى واحد مفتوح. من لا يملك `hr.requests.view` ولا `hr.requests.approve` يرى طلباته وحدها ولا ينشئ طلباً باسم غيره (403). والسلف تُقرأ وتُصرف بـ`hr.payroll.post` ولا تُنشأ مباشرة (405)؛ `hr/requests.py` (`build_steps`) و`hr/requests_api.py` (`EmployeeRequestViewSet`).
22. **العقود والرواتب والسلف:** `hr/contracts.py` (`effective_terms`) و`hr/payroll.py` (`compute_payslip`).
    - **22.أ العقد:** `effective_terms` مصدر أرقام الراتب: العقد النشط أولاً ثم حقول `Employee`. الحالة بـ`activate`/`terminate` وحدهما، و`activate` ينهي العقد السابق عشيّة الجديد، والعقد النشط لا يُحذف.
    - **22.ب الاحتساب:** `compute_payslip` يجمع العقد والحضور المشتق والمدخلات اليدوية. الإضافي = الدقائق × أجر الدقيقة × المضاعف، والمضاعف من العقد ثم الوردية ثم 1.
    - **22.ج السلفة:** اعتماد طلبها ينشئها ولا يصرف مالاً، وتُصرف بـ`PayrollPayment`. القسيمة مدين 5201 ودائن حساب الموظف بـ`net` كاملاً، والقسط بلا قيد. لا يُخصم إلا من سلفةٍ مصروفة، عند ترحيل القسيمة، وبما لا يتجاوز المتبقّي ولا الصافي، والإلغاء يعيد ما في `PayslipAdvance`.
    - **22.د المسير:** وعاءُ قسائم: فشل موظفٍ لا يُسقط الباقي، وحذف المسير غير المرحّل يحرّر قسائمه ولا يحذفها، والمرحّل لا يُحذف. و`ensure_employee_account` تعيد قراءة الموظف من القاعدة قبل إنشاء حسابه.
23. **الاستيراد والتقارير والحدود:** استيراد الحضور CSV لا XLSX وبسقف 2 ميغابايت، ويقرؤه `parse_attendance_csv` بلا لمس القاعدة. الصفّ الخاطئ لا يُسقط الملف، والخروج الأبكر من الدخول ورديةٌ ليلية، و`dry_run` لا يكتب، والواجهة تفرضه قبل الاستيراد. تقارير `core/reports/hr_attendance.py` كلها `module="hr_suite"` فتردّ 404 بلا الوحدة. وحدّ `hr.employees` يعدّ النشطين ويُفحص قبل الإنشاء؛ `core/reports_api.py` (`reports_catalog`).

## الاختبارات
تحت `hr/tests/` ما لم يُذكر غيره:
- الرواتب: `hr/tests/test_payroll*.py`، و`frontend_v2/utils/payroll.test.ts`، و`frontend_v2/e2e/payroll-print.spec.ts`؛ المصاريف الشخصية: `hr/tests/test_personal_expenses.py`.
- `hr_suite`: `hr/tests/test_hr_suite_org.py` · `test_ess.py` · `test_requests.py`.
- الحضور: `hr/tests/test_attendance_*.py`؛ المصادقة والأجهزة: `hr/tests/test_auth_devices.py` · `test_device_revocation_is_real.py` · `test_login_rate_limit.py` · `test_user_detail_scope.py`.
