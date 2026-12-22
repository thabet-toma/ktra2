# accountant_portal — بوابة المحاسب القانوني الخارجي: ارتباط بعدة شركات، مراجعة مالية، وفترات ضريبية

## الغرض
بوابة لمحاسب/مكتب خارجي يخدم عدة شركات: يسجّل ملفاً مهنياً، يطلب الارتباط بشركة أو تدعوه هي، وبعد التفعيل يفتح ملف كل زبون **قراءةً** (فواتير، مصاريف، قائمة دخل، ميزانية، منحنى أشهر)، ويجهّز الفترات الضريبية، ويرفع طلبات توضيح، ويصدّر حزمة المراجعة.
الوصول كله محكوم بـ`AccountantEngagement` النشط: هو ما يخلق عضوية `legal_accountant` ويحدّد نطاق صلاحياتها، وسحبه يحذفها؛ والوحدة مرخَّصة لكل شركة على حدة وغير المرخّصة لا ترى المسار أصلاً.
طبقة المكتب القديمة (`PracticeClient` وما بعدها) أُزيلت في `#291`؛ الوحدة الباقية بوابة المحاسب الخارجي وحدها، ومكتب المحاسبة يعمل على موديول `accounting_office`.
الخريطة الحيّة هنا، والنصّ التاريخي الكامل في `docs/history/modules/accountant_portal.md`.

## أهم الملفات
- `accountant_portal/services.py` — منطق الأعمال: الارتباطات، النطاق، المراجعة، الفترات الضريبية، ملفات الزبون، الإعدادات.
- `accountant_portal/views.py` — كل الـviews (APIView يدوية لا ViewSets)، الحصص والحراسة.
- `accountant_portal/models.py` — الملف المهني، الارتباط، الإعدادات، مراجعة الفترة، طلب التوضيح.
- `accountant_portal/readiness.py` — فحوص جاهزية **مشتقّة** للفترة الضريبية (≤6 استعلامات).
- `accountant_portal/permissions.py` — الصلاحيات المحرّمة، حجب المسارات التشغيلية، و`EngagementInactive`.
- `accountant_portal/identity.py` — رموز تحقق البريد ورسائل الدعوة.
- `accountant_portal/guards.py` — حارس قفل الفترة المسجَّل في `core.hooks`.
- `accountant_portal/audit.py` — أكواد التدقيق المسموحة وكتابتها.
- `accountant_portal/urls.py` — مسارات الوحدة تحت `/api/accountant/` (مركّبة في `core/urls.py`).

## الـModels
- `AccountantProfile` — الملف المهني؛ `user` OneToOne، `professional_type`، `tax_registration_number` (فريد)، `verification_status` (unverified/pending_review/verified/rejected/barred)، `email_verified_at`، `barred_until`؛ جدول `acct_portal_profiles`.
- `AccountantEngagement` — الارتباط؛ `accountant` (PROTECT) + `tenant` (CASCADE)، `status` (pending/active/suspended/revoked/declined/expired)، `initiated_by`، `invitation_token_hash` (SHA-256)، `invitation_expires_at`، `invitation_used_at`، `approved_scope_snapshot` (JSON)؛ `UniqueConstraint(accountant, tenant)`.
- `PortalSettings` — إعدادات الشركة؛ `tenant` OneToOne؛ `require_reauth_for_sensitive`، `reauth_window_minutes`، `allow_grant_cost_view`، `invitation_expiry_days`، `max_active_engagements`، `lock_blocks_posting`، `default_grant_profile`، `filing_due_days`، `allow_accountant_reopen`، `export_formats`.
- `TaxPeriodReview` — مراجعة فترة ضريبية؛ `tenant`، `vat_statement` OneToOne → `sales.VatStatement`، `period_from/to`، `status` (in_review/needs_company_action/ready/approved/submitted/locked)، `submission_reference`، `locked_at`، `reopen_count`؛ `UniqueConstraint(tenant, period_from, period_to)`. «OPEN» ليست حالة مخزَّنة بل غياب الصف.
- `ReviewQuery` — طلب توضيح؛ `tenant`، `engagement`، `period_review` (SET_NULL)، `entity_type`/`entity_id`، `severity` (blocker/warning/info)، `status` (open/answered/resolved/withdrawn)، `title`، `body`، `answer_body`.
تبقى `default_service_types` في `accountant_portal/models.py` لأن الهجرة `0003` المطبَّقة تستوردها.

## دوال الـservices العامة
**`accountant_portal/services.py`**
- `EngagementConflict` — استثناء الأخطاء الموحَّد (`code`, `detail`, `status_code=409`) تحوّله الـviews إلى `{"code","detail"}` عبر `_conflict_response`.
- `get_portal_settings` — إعدادات الشركة (get_or_create؛ الغياب = الافتراضات).
- `require_reauth` — يطلب إعادة كلمة المرور للفعل الحسّاس ضمن نافذة مخبّأة (`reauth_required` 403).
- `internal_membership` — عضوية المحاسب الداخلية غير `legal_accountant` أو None.
- `default_engagement_scope` — النطاق الافتراضي المنقّى من المحرّم وفق حزمة المنح.
- `validate_scope` — يرفض المحرّم والمجهول و`inventory.cost.view` إن مُنع.
- `sanitize_log_value` — يزيل CR/LF ويقصّ قبل أي كتابة في السجل.
- `request_company_engagement` — طلب المحاسب (pending) مع التدقيق والسجل.
- `create_company_invitation` — دعوة الشركة → `(engagement, token)`؛ الرمز الخام للبريد والمخزَّن مجزّأً.
- `accept_company_invitation` — قبول الدعوة تحت `select_for_update`.
- `approve_accountant_request` — موافقة الشركة وتفعيل (بلا نطاق = الافتراضي المهني).
- `suspend_engagement` / `resume_engagement` / `revoke_engagement` / `decline_engagement` — دورة حياة الارتباط؛ التعليق/الإلغاء يسحب عضوية `legal_accountant`، والاستئناف يعيد من اللقطة المحفوظة.
- `set_engagement_scope` — تعديل نطاق ارتباط نشط وتحديث العضوية واللقطة.
- `active_engagement` — الارتباط النشط للمستخدم في الشركة أو None.
- `create_review_query` — طلب توضيح (يلزمه ارتباط نشط، وربط الكيان يتحقق من ملكيته للشركة).
- `answer_review_query` / `close_review_query` — الرد والإغلاق (resolved/withdrawn) مع تحديث حالة الفترة.
- `refresh_period_status` — الحالة تُشتق من الموانع القائمة؛ المعتمدة وما بعدها لا تتحرك تلقائياً.
- `build_review_package` — صفوف حزمة المراجعة (استعلام واحد).
- `record_package_export` — تدقيق وسجل تصدير الحزمة.
- `prepare_tax_period` — يفتح مراجعة فترة ويولّد كشف ض.ق.م؛ التكرار/التقاطع 409.
- `period_readiness` — يشغّل `run_readiness_checks` ويُعيد `Finding` مرتّبة.
- `approve_tax_period` — لا اعتماد مع موانع مفتوحة (re-auth).
- `reopen_tax_period` — بسبب إلزامي؛ المقدَّمة/المقفلة لا رجعة فيها.
- `submit_tax_period` — تسجيل مرجع التقديم ثم القفل فوراً (re-auth).
- `client_invoice_rows` / `client_expense_rows` — فواتير الزبون (بيع/شراء) ومصاريفه من الأستاذ.
- `client_financial_summary` — الربح والضريبة والميزانية؛ الضريبة من `vat_period_totals` وحدها.
- `client_statements` — قائمة الدخل للفترة والميزانية التراكمية.
- `client_monthly_trend` — إيراد/مصروف/ربح لآخر أشهر.
- `portal_settings_payload` / `update_portal_settings` — قراءة/تعديل إعدادات البوابة مع التدقيق (الحارس `admin.settings.manage` في الـview).

**`accountant_portal/readiness.py`**
- `run_readiness_checks` — فحوص جاهزية مشتقّة للفترة الضريبية (≤6 استعلامات).
- `has_blockers` — هل توجد نتائج `blocker`.

## أهم الـAPI endpoints
الجرد الكامل المولَّد في `docs/API_INDEX.md`؛ كلها تحت `/api/accountant/` (`accountant_portal/urls.py`). غير البديهي:
- كل المسارات ترث `PortalAPIView`: `guard_module_surface` يردّ 404 للشركة غير المرخّصة؛ مسارات الشركة ترث `TenantScopedView.tenant_for` (وحدة + اشتراك + صلاحية)، وسطح الشركة (`CompanyContextView`) يشترط `admin.members.manage`.
- `verify-email/` و`resend-verification/` بلا مصادقة بحصة `accountant_verify` 10/hour؛ `resend-verification/` يردّ 202 دائماً؛ الرمز أحاديّ الاستعمال؛ `/api/accountant/signup/` محذوف (ISSUE #60).
- `me/` يرفض 403 `email_unverified` إذا كان `ACCOUNTANT_REQUIRE_EMAIL_VERIFICATION` مفعّلاً والبريد غير محقق؛ `PATCH me/` يقبل الحقول القابلة للتعديل ويرفض تكرار `tax_registration_number` 400.
- `companies/lookup/?q=` مطابقة تامة للاسم فقط (لا معرّف ولا قائمة)، أقل من 3 أحرف 400، وغير الموجودة/غير المرخّصة 404 نفسها، بحصة مستقلة `accountant_company_lookup` 60/hour.
- `engagements/request/` بحصة `accountant_engagement_request` 10/hour عبر `SuccessOnlyScopedThrottle` (تُحسب على النجاح وحده)؛ `accept-invite/` يستهلك الدعوة تحت `select_for_update`؛ `withdraw/` لـ`pending` و`resign/` لـ`active` وكلاهما يمرّ بـ`revoke_engagement`.
- `company/engagements/invite/` بحصة `accountant_invite` 20/hour ويرسل الرمز خاماً بالبريد ويخزّن مجزّأً؛ `company/engagements/{id}/scope/` يلزمه re-auth؛ `scope-catalog/` يعيد الصلاحيات والافتراضي والحزم الثلاث.
- `company/settings/` لمدير الشركة وحده (`admin.settings.manage`) مع حارس الاشتراك؛ المحاسب لا يملك المفتاح.
- `client/documents/` يختار الصلاحية بحسب `kind` (`sales.invoice.view` / `purchase.invoice.view` / `accounting.journal.view`)؛ `client/statements|trend|summary/` تشترط `accounting.report.view`؛ النوافذ غير الصالحة 400، و`months` محصورة 3..24؛ الضريبة في `summary` من `vat_period_totals` وحدها.
- `review/queries/` يتطلب `review.query.create` أو `review.query.respond`، والإنشاء يتطلب ارتباطاً نشطاً؛ `entity_type="other"` مستعمل من زر «ناقِش» لأن `expense_voucher`/`revenue_voucher` غير مسجَّلين في `REVIEW_ENTITY_MODELS`؛ `review/export/` يقبل الصيغ المسموحة في `PortalSettings.export_formats` (csv ملف، وغير csv صفوف تطبعها الواجهة) ويسجّل `PKG_EXPORTED`.
- `tax/periods/...` تعمل على أي دفتر يصل إليه المستخدم بـ`X-Tenant-Id` (لا تفترض دفتر مكتب)؛ `tax/clearance/` يعيد 501 دائماً (المقاصة يدوية بلا ربط حكومي).
- `activity/`: المحاسب يرى عملياته وحدها، والمدير (`admin.activity.view`) يرى عمليات محاسبي الشركة.

## كيف يُمنَح المحاسب وصولاً لشركة
1. **ملف مهني** للمحاسب (القاعدة 21).
2. **ارتباط** بطلب المحاسب أو دعوة الشركة (رمزها: القاعدة 7).
3. **التفعيل** بـ`_activate_locked` (القاعدة 22).
4. **العضوية** والصلاحيات من النطاق (القاعدة 23).
5. **الفحص عند كل طلب** (القاعدة 24).
6. **السحب** بالتعليق أو الإلغاء (القاعدة 25).

## الاعتماديات
**يعتمد على:** `core` — `permission_keys`/`log_activity` (`accountant_portal/services.py`)، `require_perm`/`user_tenant_role`/`user_has_perm`/`permission_catalog`/`guard_module_surface`/`require_module` (`accountant_portal/views.py`)، `module_enabled`/`register_tax_period_guard` (`accountant_portal/guards.py`)، `require_active_subscription` (`core/permissions.py`)، `get_tenant` (`core/tenant_utils.py`)، `ActivityLog`/`TenantModule` (`core/models.py`)؛ `tenants` — نماذج `MemberPermission`/`UserCompanyMembership`/`Tenant` مباشرةً (`accountant_portal/services.py`، `accountant_portal/models.py`)؛ `accounting` — `AccountingAuditLog` (`accountant_portal/audit.py`)، و`JournalLine` قراءةً، و`vat_period_totals` (issue #79: مصدر أرقام الضريبة الوحيد في `client_financial_summary`، `accountant_portal/services.py`)، و`Account`/`JournalLine` قراءةً في `accountant_portal/readiness.py`؛ `sales` — `build_vat_statement` (`sales/services/supplier_vat.py`) و`SalesInvoice` قراءةً (`accountant_portal/services.py`، `accountant_portal/readiness.py`)، و`VatStatement` OneToOne في `accountant_portal/models.py`؛ `partners` — `Partner` عبر `accountant_portal/services.py` (`REVIEW_ENTITY_MODELS`).
**يعتمد عليه:** `core/tenant_utils.py` (فحص الارتباط النشط)، `core/permissions.py` و`core/access.py` و`core/permissions_api.py` (تنقية الصلاحيات المحرّمة)، `core/platform_admin_api.py`، و`hr/views.py` + `hr/payroll_api.py` + `hr/auth_api.py` + `hr/suite.py`.

## قواعد لا يجوز كسرها
تفصيل كل قاعدةٍ ونصّها الكامل في `docs/history/modules/accountant_portal.md` تحت الرقم نفسه.

1. **العزل بين الشركات هو المخاطرة الأولى هنا**: المحاسب الواحد يحمل عضويات في عدة شركات، فأي مسار يقرأ بيانات دون `get_tenant` + `require_module` + `require_perm` (`accountant_portal/views.py` (`TenantScopedView`)) هو تسريب بين شركات؛ وكل استعلام في `accountant_portal/services.py` يبدأ بـ`tenant=` — لا استثناء، ولا فلترة بمعرّف قادم من العميل وحده.
2. **ربط كيان بطلب توضيح يُتحقق من ملكيته للشركة** (`accountant_portal/services.py` (`create_review_query`)) وبنفس رسالة «غير موجود» لمنع التعداد (T2/IDOR).
3. **البحث عن شركة بالمطابقة التامة فقط ولا يعيد قائمة** (`accountant_portal/views.py` (`CompanyLookupView`)) — منعاً لتعداد شركات المنصة (T8).
4. **الصلاحيات المحرّمة** (`accountant_portal/permissions.py` (`LEGAL_ACCOUNTANT_FORBIDDEN`)، منها `hr.*` و`import.*` و`admin.members.manage` و`admin.permissions.manage` و`admin.settings.manage`) لا تُمنح للمحاسب بأي طريق: يرفضها `accountant_portal/services.py` (`validate_scope`)، وينقّيها `default_engagement_scope` و`_replace_membership_scope` في الملف نفسه، وتصفّيها `core/access.py`.
5. **`/api/inventory/` و`/api/hr/` و`/api/logistics/` محجوبة** عن المحاسب (`accountant_portal/permissions.py` (`_RESTRICTED_ROUTE_PREFIXES`)) — عدا `/api/hr/auth/` — وكل كتابة له خارج `/api/accountant/` مرفوضة، عدا إنشاء شركةٍ على `/api/tenants/companies` (`core/permissions.py` (`TenantRolePermission`)).
6. **حارس انتهاء الاشتراك يُستدعى يدوياً هنا**: مسارات الوحدة تعلن `permission_classes = [IsAuthenticated]` فلا يمرّ بها `TenantRolePermission`، ومعه يغيب منع الكتابة على شركةٍ انتهى اشتراكها (القراءة تبقى مسموحة)؛ تُستدعى `require_active_subscription` في `accountant_portal/views.py` (`TenantScopedView`) عبر `tenant_for`، وفي `accountant_portal/views.py` (`CompanyContextView`) عبر `company` فتُمنع كتابات جهة الشركة كلها (الدعوة والقرارات والنطاق)، وفي `accountant_portal/views.py` (`CompanyPortalSettingsView`) عبر `_tenant`. ومسارات هوية المحاسب — `accountant_portal/views.py` (`RequestEngagementView`) و`accountant_portal/views.py` (`AcceptInvitationView`) والانسحاب والاستقالة — مستثناة عمداً لأنها تعمل بهوية المحاسب لا بسياق شركة، والقبول لا يفتح كتابةً لأن `accountant_portal/views.py` (`TenantScopedView`) يمنعها بعده. وأي مسار جديد يحلّ شركةً بنفسه دون هذه المواضع يفتح الباب الخلفي من جديد.
7. **رمز الدعوة لا يُخزَّن خاماً** — SHA-256 فقط، ويُستهلك مرة واحدة تحت `select_for_update` (`accountant_portal/services.py` (`accept_company_invitation`)).
8. **دفاتر الزبون قراءة فقط** — لا مسار كتابة على مستندات الشركة في هذه الوحدة (`accountant_portal/views.py` (`ClientDocumentsView`) وأخواتها)؛ وطبقة المكتب التي كانت تكتب بيانات مكتبها أُزيلت في `#291`.
9. **طبقة المكتب أُزيلت في `#291` ولا تعود**: لا نماذج `Practice*` ولا مسارات `practice/*` ولا العلَم `ACCOUNTANT_PRACTICE_ENABLED` ولا أوامر ترحيل ولا معرّفات سالبة؛ مكتب المحاسبة على موديول `accounting_office` (`accountant_portal/tests/test_legacy_office_removed.py` (`LegacyOfficeRemovedTest`)).
10. سقطت مع القاعدة 9 (`#291`): القراءة الانتقالية من `PracticeClient`، والنموذج نفسه أُزيل.
11. سقطت مع القاعدة 9 (`#291`): العَلَم `ACCOUNTANT_PRACTICE_ENABLED`.
12. سقطت مع القاعدة 9 (`#291`): استثناء `practice/dashboard/`.
13. **الفترة المقدَّمة مقفلة نهائياً**: `submit_tax_period` يضع `locked`، وإعادة الفتح ترفض `submitted`/`locked` (`reopen_tax_period`)؛ وحارس `tax_period_lock_guard` يمنع أي ترحيل بتاريخ داخلها، إلا إن أطفأت الشركة `lock_blocks_posting` أو كانت وحدة `accountant_portal` غير مرخّصة لها، فسحب الترخيص يرفع القفل (`accountant_portal/services.py` (`submit_tax_period`)؛ `accountant_portal/guards.py` (`tax_period_lock_guard`)).
14. **لا اعتماد مع موانع مفتوحة** (`approve_tax_period`)، ولا تقديم قبل الاعتماد (`submit_tax_period`)، وسبب إعادة الفتح إلزامي (`reopen_tax_period`) — `accountant_portal/services.py`. وإعادة الفتح بمفتاح `tax.period.reopen` ومعه `admin.members.manage`، إلا إن فعّلت الشركة `allow_accountant_reopen`؛ وهذا الفحص في `accountant_portal/views.py` (`TaxPeriodActionView`) لا في الدالّة.
15. **الأفعال الحسّاسة تلزمها إعادة كلمة المرور**: الاعتماد والتقديم وتعديل النطاق (`accountant_portal/services.py` (`require_reauth`))، ولا تُسجَّل كلمة المرور ولا طولها. الشرط يتبع `require_reauth_for_sensitive`، ولا تُطلب كلمة المرور ثانيةً ضمن `reauth_window_minutes`.
16. **كل فعل حسّاس يكتب صفّ تدقيق بكود من `AUDIT_ACTION_CODES`** والمجهول يرفع `ValueError` (`accountant_portal/audit.py` (`AUDIT_ACTION_CODES`))؛ وكل قيمة مستخدم تدخل السجل تُنقّى من CR/LF (`accountant_portal/services.py` (`sanitize_log_value`)).
17. **إعدادات البوابة لمدير الشركة وحده** (`admin.settings.manage`، `accountant_portal/views.py` (`CompanyPortalSettingsView`)) — والمحاسب لا يملك هذا المفتاح أبداً لأنه محرّم عليه (`accountant_portal/permissions.py` (`LEGAL_ACCOUNTANT_FORBIDDEN`)).
18. **الشركة غير المرخّصة لا ترى المسار** — `guard_module_surface` في `accountant_portal/views.py` (`PortalAPIView`).
19. **عضوية `legal_accountant` تُخلق من `AccountantEngagement` وحده وبنطاقه** (`accountant_portal/services.py` (`_replace_membership_scope`))؛ ومسارات أعضاء الشركة ترفض إسناد هذا الدور (`tenants/views.py` (`_assert_role_assignable`)).
20. **مسارات الفترات الضريبية لا تفترض دفتر المكتب**: تعمل على أي دفتر يصل إليه المستخدم بـ`X-Tenant-Id`، لدفتر عميل مُدار أو مربوط أو شركة عادية (`core/tenant_utils.py` (`get_tenant`)). شاشاتها أُزيلت في `#291` وتُعاد لاحقاً، فالنقاط ودوالّها بلا مستهلك في الواجهة عمداً وليست كوداً ميّتاً.
21. **ملف مهني شرط دائم؛ تحقق البريد اختياري خلف `ACCOUNTANT_REQUIRE_EMAIL_VERIFICATION`** (افتراضه false — `core/settings.py`، و`accountant_portal/services.py` (`_require_verified_profile`)).
22. **التفعيل حصراً بـ`_activate_locked`**: ترخيص الوحدة، الحالة `pending`، الدعوة غير منتهية، المحاسب غير ممنوع، حدّ الارتباطات النشطة، ثم النطاق والتدقيق؛ والاستئناف عبر `resume_engagement` (`accountant_portal/services.py` (`_activate_locked`)).
23. **العضوية**: `_replace_membership_scope` ينشئ `UserCompanyMembership` بدور `legal_accountant` + `MemberPermission` لكل مفتاح مرئي غير محرّم بقيمة `allowed` حسب النطاق؛ ومن له عضوية داخلية في الشركة نفسها لا يُمَسّ دورها ولا تخصيصاتها (`accountant_portal/services.py` (`_replace_membership_scope`، `internal_membership`)).
24. **الفحص عند كل طلب**: يُرفع `EngagementInactive` لعضو `legal_accountant` بلا ارتباط نشط أو بلا ترخيص وحدة — هذا مصدر الحقيقة لا اللقطة (`core/tenant_utils.py` (`_validate_user_tenant_access`)؛ `accountant_portal/permissions.py` (`EngagementInactive`)).
25. **السحب**: التعليق/الإلغاء يحذف عضوية `legal_accountant` وحدها (`accountant_portal/services.py` (`_drop_engagement_membership`)).
26. **لا باب تسجيل خارجي منفصل**: `/api/accountant/signup/` محذوف في ISSUE #60 ولا يُعاد (`accountant_portal/urls.py`)؛ من يريد مكتب محاسبة يُنشئ شركةً بقالب `accounting_office` (`tenants/company_templates.py` (`COMPANY_TEMPLATES`)).

## الاختبارات
تحت `accountant_portal/tests/` ما لم يُذكر غيره:
- النماذج والصلاحيات والتدقيق: `test_m1_foundation.py`، `test_m7_hardening.py`.
- الارتباطات والهوية ولوحة الشركات: `test_m2_engagements.py`، `test_m2_identity.py`، `test_m3_workspace.py`.
- المراجعة والفترة الضريبية والجاهزية والقفل: `test_m4_review.py`، `test_m5_periods.py`، `test_client_book_tax_periods.py`.
- ملف الزبون قراءةً فقط: `test_office_client_files.py`.
- إزالة طبقة المكتب (`#291`): `test_legacy_office_removed.py`.
- التكامل والمنصة وMySQL: `test_demo_workspace.py`، `test_platform_modules.py`، `test_mysql_m2_concurrency.py`، `test_mysql_audit.py`.
