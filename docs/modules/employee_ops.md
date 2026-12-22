# employee_ops — متابعة الموظفين: المهامّ والنقاط والتوظيف (وحدة مرخّصة)

## الغرض
وحدة مرخّصة (`employee_ops` في `core/modules.py`، Pro/Enterprise): مقاعد ودعوات، مهامّ وتسليمات ومراجعة، نقاط ولوحة شرف، ملاحظات وكرت، وبوابة توظيف.
**عزلٌ أوّلاً**: لا app يستوردها ولا تستورد إلا القائمة البيضاء؛ عطلها لا يوقف الفواتير.
**وفشلٌ مغلق**: `require_module` قبل `require_perm` (404 لغير المرخّص)، والفعل غير المذكور في الجدول 404. القصص في `docs/history/modules/employee_ops.md`.

## أهم الملفات
- `employee_ops/models.py` — 12 model للوحدة (الإعدادات، الموظفون، الدعوة، المهام، التسليمات، النقاط، الملاحظات، التوظيف).
- `employee_ops/services.py` — منطق الموظفين والدعوات والمهام والمراجعة والنقاط والملاحظات والكرت.
- `employee_ops/views.py` — الـViewSets وبوابتا الوحدة والصلاحية وجداول الأفعال والنقاط العامّة.
- `employee_ops/serializers.py` — حقول صريحة وتحقق وسقوف التسليم و`normalize_priority`.
- `employee_ops/hiring.py` — رابط الوظيفة وتحقق السيرة والتقديم ودورة المتقدّم.
- `employee_ops/urls.py` — `SimpleRouter` ومسارات صريحة؛ مركّب في `core/urls.py` تحت `/api/employee-ops/`.
- `employee_ops/checks.py` — فحص `NUM_PROXIES` (تحذير أو خطأ مع `EMPLOYEE_OPS_HIRING_LIVE=1`).
- `employee_ops/throttles.py` — يعيد تصدير `ClientIpScopedThrottle`.
- `employee_ops/management/commands/migrate_employee_ops_mirror.py` — هجرة وثائق `bridge.FirestoreMirrorDoc` بتقرير و`--dry-run`.
- `employee_ops/management/commands/purge_rejected_applicants.py` — حذف المرفوضين وسيرهم بعد أجل الاحتفاظ.
- `frontend_v2/services/employeeOpsApi.ts` — عميل الـAPI للوحدة (ومنها `getApplicantCv`).
- `frontend_v2/components/employee-ops/` — الشاشات والنماذج والصفحتان العامّتان.
- `frontend_v2/utils/employeeOps.ts` — الدوال الخالصة المحروسة بـ`node --test`.

## الـModels
كلها في `employee_ops/models.py`، وكل model يحمل `tenant`.
- `EmployeeOpsSettings` — OneToOne لـ`tenant`؛ `points_full=10` · `points_partial=5` · `points_attendance=1` · `attendance_daily_cap=5` · `leaderboard_highlight_count=5` · `rejected_retention_months=12` (0 = بلا حذف) · `invitation_expiry_days=7`.
- `EmployeeProfile` — OneToOne مع `hr.Employee`؛ `manager` معلومة لا حارس (لا يُفلتر به استعلام).
- `EmployeeInvitation` — `token_hash` فريد (sha256؛ الخام لا يُخزَّن) · `status` pending/accepted/cancelled/expired · `VISIBLE_STATUSES=(pending, accepted)` · `expires_at`.
- `Task` — `priority` LOW..URGENT · `status` NEW/ACCEPTED/IN_PROGRESS/WAITING_FOR_REVIEW/COMPLETED/REJECTED (`ACCEPTED` للهجرة فقط) · `extra` JSON · `source_path` فريد على `(tenant, source_path)`.
- `TaskAssignment` — لكل موظف؛ `status` not_started/in_progress/submitted/completed/rejected · `work_started_at`/`total_work_seconds` · فريد `(task, employee)`.
- `TaskSubmission` — `decision` pending/approved_full/approved_partial/rejected · `reviewer`/`reviewed_at`/`reviewer_notes` · `extra` · `source_path` فريد على `(tenant, source_path)`.
- `TaskSubmissionItem` — بند بحث: `product_link` · `product_price` · `notes` · `attachment_url`/`attachment_name` · `images` · `position`.
- `TaskSubmissionAttachment` — `url` · `name` · `position` (السقف 5).
- `PointEntry` — `points` موقّع · `source` task_full/task_partial/attendance/manual/reversal · `awarded_on` · `submission`/`reverses` SET_NULL · `source_path` فريد على `(tenant, source_path)`.
- `EmployeeNote` — `body` · `author` SET_NULL · `created_at` · `source_path` فريد على `(tenant, source_path)`؛ الأحدث أولاً.
- `JobPosting` — `title`/`description` إلزاميان · `token` فريد (`token_urlsafe(32)`) · `is_open` · `expires_at` اختياري · `closed_at`.
- `JobApplicant` — `name`/`phone` إلزاميان · `status` new/interview/hired/rejected · `rating` 0..5 · `hired_employee` SET_NULL · `reference_code` فريد مع `tenant`؛ `cv_url` لا يُسلَّم.

## دوال الـservices العامة
**`employee_ops/services.py`**
- دوالّ يكفي اسمها: `settings_for_read` (بلا كتابة) · `get_or_create_settings` · `next_employee_code` · `invite_employee` · `resend_invitation` · `cancel_invitation` · `deactivate_employee` · `reactivate_employee` · `create_task` · `update_task` · `delete_task` · `start_task_timer` · `stop_task_timer` · `submit_task` · `review_submission` · `unreview_submission` · `attendance_check_in` · `record_manual_points` · `create_employee_note`.
- `create_employee_with_invitation` — ذرّي: موظف وملحق ودعوة برمز خام يُعاد مرة، بلا حساب.
- `load_pending_invitation` — تحقق واحد: المجهول/الملغى/المستعمل رسالة واحدة، والمنتهي 410 (`InvitationExpired`) ويُعلَّم `expired`، والوحدة المسحوبة 404.
- `accept_invitation` — قفل الدعوة؛ أول قبول ينشئ الحساب وعضوية `field_staff` مع `validate_password`، والعائد يستعيد عضويته.
- `parse_month_bounds` — حدود `YYYY-MM` (الحالي افتراضاً)، وغير الصالح 400.
- `get_leaderboard_data` — لوحة الشهر باستعلام واحد، تعادل الرتب، والمُعطَّل يظهر إن كسب.
- `get_points_summary` — نقاط الشهر ورتبة الموظف ومهامه المفتوحة.
- `employee_activity` — `ActivityLog` بمدى `filter_local_date_range` وسقف `ACTIVITY_TAB_LIMIT`؛ بلا حساب `[]`.
- `employee_card` — الكرت وعدّاداته بعدد استعلامات ثابت بلا ملاحظات/نشاط.
- `ACTIVITY_TAB_LIMIT` و`NOTES_LIST_LIMIT` = 200.

**`employee_ops/hiring.py`**
- دوالّ يكفي اسمها: `create_job` · `regenerate_job_token` · `close_job` · `reopen_job` · `job_is_live` · `guess_cv_content_type` · `rate_applicant`.
- `resolve_public_job` — المجهول 404 والمغلق/المنتهي 410 والترخيص في الـView.
- `validate_cv_upload` — 5MB (`MAX_CV_BYTES`) وامتداد ونوع وبايتات فعلية وبنية `.doc`/`.docx` قبل التخزين؛ و`sniff_content_type` يقرأ النوع من البايتات.
- `submit_application` — متقدّم `new` برقم مرجع عشوائي دون مسّ مقعد/دعوة/موظف.
- `set_applicant_status` — اليدوي `new/interview/rejected`؛ `hired` تُمنع.
- `mark_applicant_hired` — يربط المتقدّم بموظف حقيقي ويضبط `hired`.
- `MAX_APPLICATION_BYTES` = 5MB + 256KB.

## الـendpoints
الجرد في `docs/API_INDEX.md`؛ الكل تحت `/api/employee-ops/` (`employee_ops/urls.py`). غير البديهي:
- **العامّة**: `invitations/accept/<token>/` · `public/jobs/<token>/` · `public/jobs/<token>/apply/` بلا مصادقة وبخانق `ClientIpScopedThrottle` بنطاقات `employee_ops_invite` (10/min) و`employee_ops_job_public` (60/min) و`employee_ops_apply` (5/hour).
- **الحراسة**: `require_module` ثم جدول أفعال مغلق (404)؛ `settings/` صريح GET/PUT/PATCH.
- **الموظفون**: `employees/` يعيد العدّادات و`has_membership`؛ `create`/`invite`/`resend` يعيدان `raw_token` و`invitation_url` مرة؛ `invitations/` يسرد `pending`؛ `card/` و`activity/` لـ`manage` والمدى الخاطئ 400.
- **المهام**: `tasks/mine/` و`start/stop/submit` للموظف (بلا سجلّ `mine` `[]` وغيره 404)؛ `list/create/update/destroy` لـ`manage`؛ `retrieve` للمفتاحين وغير المدير لا يفتح إلا مهمته (404)؛ `submissions/` بفلاتر `?task=` و`?decision=` (غير الصالح 400)؛ `review/` لـ`manage` والسبب إلزامي عند الرفض وحده، و`unreview/` لـ`manage` بسبب إلزامي دائماً.
- **النقاط**: `points/` شهراً حالياً افتراضاً و`?month=YYYY-MM` (المدير الكل و`?employee=` والموظف نقاطه)؛ `summary/` يعيد `rank: null` بلا سجل؛ `manual/` لـ`manage` بسبب؛ `attendance/check-in/` و`leaderboard/` لـ`self` واللوحة كاملة مع `highlight_count`.
- **الملاحظات**: `notes/` قائمة وإنشاء لـ`manage` فقط، `?employee=` رقمي، والكاتب من الجلسة؛ لا تعديل ولا حذف.
- **التوظيف**: `jobs/` و`applicants/` لـ`manage`؛ حذف وظيفة لها متقدّمون 400؛ فلاتر `applicants/` الخاطئة 400؛ `cv/` تمرّر البايتات من الخادم (502/404/504)؛ `hire/` بموظف من الشركة؛ `public/jobs/<token>/` المجهول 404 والمغلق/المنتهي/المطفأة 410، و`apply/` يرفض فوق السقف 413 قبل التحليل ويعيد `reference_code` وحده 201.

## الصلاحيات والدور
- مفتاحان في `core/access.py` بوسم `"module": "employee_ops"`: `self` لمهامّي وتسليمي ونقاطي واللوحة، و`manage` للموظفين والإسناد والمراجعة والنقاط اليدوية والتوظيف والإعدادات. `self` افتراضياً لـ`staff`/`sales`/`procurement`/`accountant`/`field_staff` دون `viewer`/`legal_accountant`، و`manage` للمدير ضمن `"*"`.
- `field_staff` يملك `self` وحدها، ومسجّل في `ROLE_MODULES` (يختفي مع الوحدة) و`ROLE_CHOICES`؛ ومفاتيح الوحدة تختفي من الصلاحيات عند الإطفاء (القاعدة 2).

## المقاعد ودورة الدعوة
- `employee_ops.seats` في `core/plans.py`: Basic 0 · Pro 50 · Enterprise بلا حدّ. والدعوة المنتهية تحرّر مقعدها، و`company.members` يستثني `field_staff`. ودورة المقعد في القاعدة 9.
- الـGET العام للدعوة يعيد `needs_account: false` للعائد، فلا تطلب الصفحة منه كلمة مرور.

## دورةُ المهمّة — محوران لا محور
- إسناد متعدّد؛ حالة `Task` مشتقّة في `_recompute_task_status` وحدها: الكل completed⇒COMPLETED، بلا إسناد⇒NEW، الكل rejected⇒REJECTED، تسليم pending⇒WAITING_FOR_REVIEW، وإلا IN_PROGRESS.
- التسليم: نصّ + حتى 5 مرفقات + حتى 50 بنداً (5 صور لكل بند)؛ الروابط تُفحص كروابط، و`extra` مصبّ هجرة لا حقل إدخال.

## محرّك النقاط — سجلٌّ لا رقم
- مصادر القيد: `task_full`/`task_partial`/`attendance`/`manual`/`reversal`. والسقف اليومي للحضور 5 افتراضاً. وقواعد السجلّ في القاعدة 11.
- لوحة شهرية للجميع بتعادل الرتب واستعلام واحد، والسجلّ للشهر الحالي افتراضاً أو `?month=YYYY-MM`.

## الملاحظات وكرتُ الموظف
- الحالة المعروضة للدعوة `pending` أو `accepted`، وغيرهما «لا دعوة». والموظف بلا حساب نشاطه `[]`. وقواعد الملاحظات والنشاط في القاعدة 12.
- الكرت وعدّاداته الثلاثة بعدد استعلامات ثابت بلا ملاحظات/نشاط؛ قائمة الموظفين بعدّادات فرعية و`has_membership`؛ الملاحظات مسطّحة `?employee=`.

## الشاشات
- قسم «الموظفون»: يومي · المهامّ · الموظفون · النقاط · التوظيف؛ التسميات من `employeeOpsNavLabels`.
- هبوط غير المدير «يومي». والتحويل من الشاشات القديمة في القاعدة 15.
- «يومي» عملٌ أولاً بـ`sortDailyTasks` والدلو بإسنادي أنا (`splitMyDailyTasks`)؛ لوحة المدير الطابور قبل الأرقام؛ الإعدادات السبعة في شاشة النقاط بلا قيم مثبّتة؛ الدوال الخالصة في `employeeOps.ts` وحدها محروسة بـ`npm test`، و`tsc` لا يفحص JSX.

## ترجمات الهجرة
- `normalize_priority` في `employee_ops/serializers.py` يرفع `low` إلى الحروف الكبيرة وتستعمله الهجرة، و`approved` الحيّ يُهاجَر `approved_full`.
- `ACCEPTED` و`REJECTED` على المهمّة يُستوردان كما هما، ولا مسار API يضبط `ACCEPTED`.

## توتّرٌ مفتوحٌ مع المواصفة
- المواصفة §٤ طلبت سطر تدقيق ونشاط؛ المنفَّذ النشاط وحده عبر `core.activity.log_activity`.
- سجلّ التدقيق يعيش في `accounting` الممنوعة صراحةً على الوحدة؛ لا يُسدّ بكسر العزل بل بجدول تدقيق خاص إن ثبت لزومه، وهو قرار لم يُتخذ.

## بوابةُ التوظيف وشروطُها الستّة
- رابط الوظيفة `token_urlsafe(32)`، يُبطَل ويُعاد توليده، وأجله اختياري. المغلق والمنتهي 410 والمجهول 404. وشروط البوابة في القاعدة 13.
- الرفع مع طلب التقديم عبر `upload_media_file`، و`stream_stored_asset` نسخة التمرير الموحّدة (502/404/504 مصنّفة)، والواجهة تعرض السيرة كـ`blob:` محلياً.
- دورة المتقدّم: جديد←للمقابلة←موظَّف و«مرفوض» من أي نقطة؛ «موظَّف» تُبلغ بإنشاء الموظف ثم `hire/`؛ و`purge_rejected_applicants` يحذف المرفوضين وسيرهم بعد الأجل، والصفر بلا حذف.

## الصفحتان العامّتان
- `/join/<token>` و`/jobs/<token>` في `frontend_v2/index.tsx` خارج مزوّد المصادقة وتستعملان `fetch` عارياً لا `restApi` بلا جلسة.
- `PublicJobPage.tsx` يبقي السيرة اختيارية بتأكيد عند غيابها، و`EmployeeOpsHiringScreen.tsx` يعرضها كـ`blob:`.

## هجرةُ بيانات المرآة
- `migrate_employee_ops_mirror [--dry-run] [--tenant <id>]` يقرأ `FirestoreMirrorDoc` عبر `apps.get_model` ولا يمسّ المرآة؛ ذرّي والمعاينة تتراجع.
- النقاط اليومية تصير قيوداً للأصناف غير الصفرية بمسارات `#activity`/`#task`/`#attendance`. ونسب الشركة وإعادة التشغيل في القاعدة 14.

## قراراتٌ معلّقة على جرد الاستعمال #184
- مراحل المواصفة #186 كلها مبنيّة. وتنتظر الجرد ثلاثة قرارات: نزع الشاشات القديمة و`LEGACY_EMPLOYEE_VIEWS` نهائياً، ومصير نماذج `hr` اليتيمة، ومعايرة الهجرة على الإنتاج.

## الاعتماديات
- **يعتمد على:** `tenants` (`Tenant` · `UserCompanyMembership` · `create_company`)، `hr` (`Employee` فقط)، و`core`: `access` · `activity` · `api_defaults` · `date_ranges` · `media_views` · `models` · `modules` · `plans` · `throttles`؛ القائمة البيضاء في `employee_ops/tests/test_isolation_guard.py` (`ALLOWLISTED_PLATFORM_MODULES`).
- **يعتمد عليه:** لا استيراد في الإنتاج؛ `core/urls.py` يضمّن المسارات و`core/plans.py` (`_count_employee_ops_seats`) و`core/access.py` يذكران النماذج/المفاتيح بالاسم؛ `.importlinter` يمنع `accounting.models` وداخليات الـapps.

## قواعد لا يجوز كسرها
التفصيل والأسباب في `docs/history/modules/employee_ops.md`.

1. **العزل باتجاهين**: لا يستورد أحدٌ `employee_ops`، ولا تستورد إلا `ALLOWLISTED_PLATFORM_MODULES` المستعملة اليوم؛ التوسيع قرار يُناقَش و`apps.get_model()` للهجرة. `employee_ops/tests/test_isolation_guard.py` (`ALLOWLISTED_PLATFORM_MODULES`).
2. **`require_module` قبل `require_perm`** في كل نقطة، وجدول الأفعال المغلق يردّ غير المذكور 404؛ ومفتاحا الوحدة يحملان `module` فيختفيان مع الإطفاء، و`field_staff` يملك `self` وحدها ويختفي معها. `employee_ops/views.py` (`initial`)؛ `core/access.py` (`FIELD_STAFF_ROLE`).
3. **`SimpleRouter` وحده، و`DefaultRouter` ممنوع** لأن صفحة جذره لا يحرسها `require_module` فتسرد مسارات الوحدة لغير المرخّص. و`settings/` مسار صريح لا يسجّله الراوتر، فلا يوجد `settings/<pk>/`. `employee_ops/urls.py` (`SimpleRouter`).
4. **`GET` لا يكتب صفّاً**: `settings_for_read` تعيد كائناً غير محفوظ بالافتراضيات. `employee_ops/services.py` (`settings_for_read`).
5. **القبول العامّ بلا مصادقة:** خانقه `employee_ops_invite` (10/دقيقة، يُضبط من البيئة). المجهول والملغى والمستعمل رسالة واحدة كي لا يُستدلّ على وجود الدعوة، والمنتهي 410، والوحدة المسحوبة 404. `validate_password` تُستدعى صراحةً لأن `set_password` لا يشغّل المدقّقات فتُقبل كلمة مرور «1». الرمز الخام يُعاد مرة واحدة لمن أنشأ الدعوة، ورابطها `/join/<token>` وأساسه `DOCSHARE_PUBLIC_BASE_URL` لا `Host`. والصفحتان العامّتان تستعملان `fetch` عارياً خارج الجلسة. `employee_ops/services.py` (`load_pending_invitation`) و`employee_ops/views.py` (`_invitation_url`).
6. **لا `tenant` بـ`default=1`** ولا `fields = "__all__"` في مُسلسِل. `employee_ops/models.py` (`tenant`).
7. **هجرات الوحدة تعلن اعتمادها الصريح**؛ يكشفه `employee_ops/tests/test_migration_graph.py`. `employee_ops/migrations/0006_jobposting_jobapplicant_and_more.py` (`Migration`).
8. **هذه الوحدة لا تعدّل `hr/models.py`:** `hr.Employee` قائمة الموظفين الواحدة، وكل حقل جديد يخصّ الوحدة يذهب إلى جداولها. `hr/models.py` (`Employee`).
9. **المقعد والعضوية:** المقعد عضوية `field_staff` أو دعوة `pending` غير منتهية، والحدّ يُفحص عند الإرسال وعند القبول تحت قفل الدعوة. لا حساب ولا عضوية قبل القبول. المغادرة تعطيلٌ يُلغي الدعوات المعلّقة ويحذف عضوية `field_staff` وحدها، فلا تُمسّ عضوية بدورٍ آخر. و`reactivate_employee` تعيد سجلّ الموظف لا دخوله، والدخول بدعوة جديدة يستعيد بها حسابه نفسه ولا يُنشأ له ثانٍ. `core/plans.py` (`_count_employee_ops_seats`) و`employee_ops/services.py` (`deactivate_employee`).
10. **حالة المهمة** مشتقّة في `_recompute_task_status` وحدها؛ لا تسليم لغير المُسنَد إليه، والمراجعة مرة واحدة، ولا تسليم ثانٍ ينتظر أو بعد القبول (يُعاد بعد الرفض)، والمؤقّت لا يفتح مُسلَّماً/مكتملاً، ولا نزع مُسلِّم ولا حذف مهمة لها تسليمات. `employee_ops/services.py` (`_recompute_task_status`).
11. **النقاط سجلّ لا رقم:** `employee_ops/services.py` (`review_submission`، `unreview_submission`، `attendance_check_in`).
    - **11.أ القيد:** `PointEntry` لكل حدث، والمجموع تجميع. القيمة تُنسخ من الإعدادات لحظة المنح، ونقطة المهمة بتاريخ القبول، والنقاط اليدوية بتاريخ اليوم دائماً وبسبب إلزامي، والرفض بلا قيد. لا فرادة يومية (بخلاف `hr.PointsHistory` الفريد بـ`(user, date)` بلا شركة)، والفرادة `(tenant, source_path)` للهجرة وحدها، ولا تتحوّل النقاط إلى مال.
    - **11.ب الإلغاء:** إلغاء القبول قيد مضادّ بتاريخ الإلغاء، ويبقى القيد الأصلي و`reviewer` و`reviewed_at` و`reviewer_notes`. والقيد المضادّ لا يُلغى.
    - **11.ج الحضور:** ضغطة بفاصل دقيقة على الأقل، والضغطة المرفوضة بلا صفّ. المنحة كاملة أو صفر: بنقطة 3 وسقف يومي 5 تُمنح الضغطة الأولى 3 والثانية 0، وتُسجَّل الثانية صفّاً بصفر. وهذا ليس حضور الدوام في `hr`. والمراجعة والإلغاء والحضور تحت `select_for_update`.
12. **الملاحظات وكرت الموظف:** `employee_ops/services.py` (`create_employee_note`، `employee_activity`).
    - **12.أ السرّية:** كاتب الملاحظة من الجلسة، ولا تُعدَّل ولا تُحذف، ولا يُكتب لها سطر في `ActivityLog` لأنه يكشف وجود رأيٍ سرّي لمن يملك `admin.activity.view` بلا `manage`. وكرت الموظف لا يحمل الملاحظات ولا النشاط، فلكلٍّ نقطته.
    - **12.ب النشاط:** يُفلتر بـ`filter_local_date_range` وبكائنات تاريخ لا نصوص (النصّ يردّ 500)، لا بـ`timestamp__date` الذي يعيد صفر صفوف بصمت على MySQL. وسقف النشاط والملاحظات 200 لكلٍّ.
    - **12.ج المسار والدعوة:** الملاحظات مسار مسطّح `notes/?employee=` لأن `employee_ops/tests/test_module_gate.py` يتخطّى المسار المتداخل فلا يحرسه. وحالة الدعوة تُقرأ من `VISIBLE_STATUSES` وحدها.
13. **شروط بوابة التوظيف الستّة**، والوحدة المطفأة تردّ 410 للقراءة والتقديم:
    - **13.أ الحجم:** الملف حتى 5MB، والجسم كله يُرفض فوق `MAX_APPLICATION_BYTES` بقراءة `CONTENT_LENGTH` قبل أن يحلّل Django الطلب (413). `employee_ops/hiring.py` (`MAX_APPLICATION_BYTES`).
    - **13.ب النوع:** يُفحص الامتداد والنوع والبايتات الفعلية ثم البنية الداخلية لـ`.doc`/`.docx`، لأن توقيع ZIP يطابق أي أرشيف وتوقيع OLE يطابق `.msi`. `employee_ops/hiring.py` (`validate_cv_upload`).
    - **13.ج الخنق:** التقديم محدود بـ5 في الساعة (`employee_ops_apply`). `employee_ops/views.py` (`PublicJobApplyView`).
    - **13.د هوية الخنق:** مع `DRF_NUM_PROXIES` يُؤخذ العنوان بعدد الوكلاء من آخر `X-Forwarded-For`، وبدونه `REMOTE_ADDR`، ولا يُستعمل نصّ الترويسة كاملاً لأن العميل يلفّقه. وفحص الإقلاع تذكير لا يمنع، ولا يعمل تحت WSGI. `core/throttles.py` (`ClientIpScopedThrottle`).
    - **13.هـ الحجر:** المتقدّم يدخل بحالة `new` ولا يمسّ مقعداً ولا دعوة ولا موظفاً. `employee_ops/hiring.py` (`submit_application`).
    - **13.و السيرة:** تُقرأ خلف `manage` وحدها، والخادم يمرّر بايتاتها. ممنوع إعادة التوجيه إليها لأن `Location` تكشف رابطها العام، وممنوع `cv_url` في أي مُسلسِل أو ردّ. `employee_ops/views.py` (`JobApplicantViewSet`).
14. **هجرة المرآة لا تخمّن الشركة:** الشركة من `doc.tenant`، وإلا من صاحب الوثيقة (`createdBy`/`userId` أو مسارها) إن كانت له عضوية واحدة لم تبدأ بعد تاريخ الوثيقة. ولا يُستدلّ بالمُسنَد إليه (`assignedTo`)، ولا تُستعمل شركة افتراضية، وغير المحسوم يُترك بسببه المسمّى. الهجرة لا تكتب في المرآة، وإعادة تشغيلها آمنة بفرادة `(tenant, source_path)`، وغير المفهوم يُحفظ في `extra`. `employee_ops/management/commands/migrate_employee_ops_mirror.py` (`Command`).
15. **الشاشات القديمة والجديدة لا تجتمعان:** غير المرخّص يرى القديمة وحدها، والمرخّص يرى قسم «الموظفون» وحده. وللمرخّص يحوّل `LEGACY_EMPLOYEE_VIEWS` كل مسار قديم إلى مقابله إن ملك المستخدم صلاحيته، وإلا إلى «يومي» إن ملك `employee_ops.self`، وإلا يبقى على القديمة. والتحويل استبدالٌ في التاريخ لا إضافة، والإخفاء من الشريط ليس بوابة. `frontend_v2/App.tsx` (`LEGACY_EMPLOYEE_VIEWS`).

## الاختبارات
- **العزل والبوّابات**: `employee_ops/tests/test_isolation_guard.py` · `employee_ops/tests/test_module_gate.py`.
- **الهجرة**: `employee_ops/tests/test_migration_graph.py` · `employee_ops/tests/test_mirror_migration.py`.
- **المقاعد والدعوات**: `employee_ops/tests/test_seats_and_invitations.py`.
- **المهام والنقاط**: `employee_ops/tests/test_tasks.py` · `employee_ops/tests/test_points.py`.
- **الملاحظات والكرت والعدّادات**: `employee_ops/tests/test_notes_and_card.py` · `employee_ops/tests/test_employee_list_counters.py`.
- **التوظيف والاحتفاظ**: `employee_ops/tests/test_hiring_gate.py` · `employee_ops/tests/test_retention.py`.
- **الواجهة**: `frontend_v2/utils/employeeOps.test.ts` (`npm test`) · `frontend_v2/e2e/employee-ops-hiring-cv.spec.ts` (Playwright يدوي).
