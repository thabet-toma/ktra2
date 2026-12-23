# tenants — الشركة (Tenant) وعزلها: الهوية والأعضاء والأدوار والصلاحيات والفروع ودفاتر الترقيم

## الغرض
`tenants` يعرّف `Tenant` — وحدة العزل التي يحمل مفتاحها كل model — وإعداداتها وفروعها ودفاتر ترقيمها وعضوياتها وأدوارها وتجاوزات صلاحياتها.
و`create_company` يقلع شركة كاملة (إعدادات، دفاتر حسب القالب، شجرة، فرع، مستودع، فترات مالية، عضوية مدير) على تجربة 14 يوماً (`core/plans.py` (`trial_end_date`)).
ويشمل القوالب (`general` · `accounting_office` · `tyres`)، والقناع الحيّ، والدفاتر المُدارة وتسليمها، و`Currency`؛ والتفصيل الكامل في `docs/history/modules/tenants.md`.

## آلية عزل الشركات (القاعدة العابرة للنظام)
**لا middleware للشركة** (`core/settings.py`)؛ العزل ثلاثي الطبقات لكل طلب:
1. **الحل** — `get_tenant` (`core/tenant_utils.py`): `X-Tenant-Id` أولاً، ثم `user.tenant_id`، ثم auto-resolve إن وُجدت شركة واحدة فقط؛ لا سقوط عشوائي، والفشل `None` (أو `PermissionDenied` مع `raise_on_missing=True`).
2. **العضوية** — `_validate_user_tenant_access` (`core/tenant_utils.py`): `UserCompanyMembership(user, tenant)` شرط؛ غيابها `PermissionDenied` مع `SECURITY ALERT`؛ والسوبر أدمن غير العضو يلزمه إذن دعم ساري منذ SA-2 (`core/support_access.py` (`enforce_support_access`))؛ وشركة `Status='suspended'` تُرفض لغير السوبر أدمن.
3. **الفلترة** — `TenantQuerySetMixin` (`core/mixins.py`) يطبّق `qs.filter(tenant=tenant)` و`.none()` إن لم تُحلّ الشركة؛ و`TenantCreateMixin` يحقن الشركة ويرفع 400 بدل `tenant_id=1`؛ و`BaseTenantViewSet` يجمعهما وترثه ViewSets الـapps.
فوق ذلك `DEFAULT_PERMISSION_CLASSES = [IsAuthenticated, TenantRolePermission, TemplateSurfacePermission]`: `TenantRolePermission` (`core/permissions.py`) يمنع الكتابة من `viewer` ويقيّد `legal_accountant` بمسارات `/api/accountant/`؛ و`TemplateSurfacePermission` يخفي مسارات القناع بـ404.
**الأدوار والصلاحيات:** الترتيب افتراضي الدور (`ROLE_DEFAULTS` في `core/access.py`) ← تجاوز الدور (`RolePermission`) ← تجاوز العضو (`MemberPermission`، الأعلى)، والمدير مستثنى من كل تجاوز؛ والإنفاذ خادمي عبر `require_perm`/`@requires_perm`، و`/api/permissions/me` للعرض فقط؛ ووحدة الاستيراد طبقة ثانية: `Tenant.import_enabled` × `UserCompanyMembership.can_access_import` (`core/import_access.py`).
**`ui_mode` تفضيل عرض لا صلاحية:** على العضوية (مستخدم × شركة)، افتراضه `advanced` بلا backfill، يقرأه `user_ui_mode` (`core/access.py`) وينشر في `/api/permissions/me/`، ويكتبه `set_ui_mode` (`tenants/views.py`) على عضوية المستدعي وحدها.

## أهم الملفات
- `tenants/views.py` — ViewSets الإعدادات والدفاتر والعملات والشركات والأعضاء والفروع والتسليم.
- `tenants/services.py` — `create_company` و`COA_DATA` والقوالب والفروع والتسليم.
- `tenants/company_templates.py` — سجل `COMPANY_TEMPLATES` (`general` · `accounting_office` · `tyres`) وبذرة كل قالب ودفاتره والقناع.
- `tenants/letterhead.py` — ترويسة الشركة: `COMPANY_FIELDS` و`company_card`؛ مصدر واحد لـ`docshare` و`after_sales`.
- `tenants/models.py` — الـmodels.
- `tenants/serializers.py` — تمثيل الشركة والإعدادات والدفاتر والعضوية والتسليم.
- `tenants/urls.py` — router تحت `/api/tenants/`.
- `core/tenant_utils.py` — حلّ الشركة والتحقق من العضوية (منفّذ العزل خارج الـapp).
- `core/access.py` — كتالوج الصلاحيات و`ROLE_DEFAULTS` و`require_perm`.

## الـModels
كلها في `tenants/models.py`. بلا `tenant` FK: `Tenant` نفسه، و`Currency` (عام)، و`MemberPermission` (يُعزل عبر `membership__tenant`)، و`BookHandoverRequest` (عبر `book`/`office`).
- `Tenant` — `TenantID`, `CompanyName`, `Status` (Active/Suspended/Trial), `SubscriptionPlan` (Trial/Basic/Pro/Enterprise), `subscription_ends_at` (NULL = بلا انتهاء), `import_enabled`, `is_example`, `managed_by` (FK لذاته — دفتر مُدار), `store_slug` فريد، `template`.
- `Currency` — `Code`, `Symbol`, `IsBaseCurrency`؛ عام بلا tenant؛ تستورده accounting/sales/logistics.
- `TenantSettings` — OneToOne لـ`tenant`: ضريبة (16)، فترة مالية، مظهر، خمول (5..1440)، أرقام رسمية، عملة، حساب شحن افتراضي، `voucher_account_entry_mode`.
- `Branch` — `name`, `code`, `is_main`, `is_active`؛ `unique_together (tenant, code)`؛ يشارك الشجرة/المنتجات/الشركاء ويعزل الفواتير والمخزون والقيود بـ`branch`.
- `TenantBook` — `document_type`, `book_number`, `last_used_number`, `is_active`, `branch` (NULL = دفتر شركة)؛ `unique_together (tenant, branch, document_type, book_number)`؛ `get_next_number` ذرّي.
- `UserCompanyMembership` — `role` (قيمه من `ROLE_CHOICES`: `tenants/models.py` (`ROLE_CHOICES`)), `is_default`, `can_access_import`, `is_example_access`, `ui_mode` (`simple`/`advanced`، افتراضي `advanced`)؛ `unique_together (user, tenant)`.
- `RolePermission` — `role`, `permission_key`, `allowed`؛ `unique_together (tenant, role, permission_key)`.
- `MemberPermission` — `permission_key`, `allowed`؛ `unique_together (membership, permission_key)`.
- `WhatsAppContact` — `phone_number` فريد، `is_active`؛ حارس العزل الوحيد على واتساب.
- `BookHandoverRequest` — `status` (pending/accepted/expired/cancelled), `expires_at`, `accepted_at`؛ `book`/`office` → Tenant، `invited_user` (القابل للقبول وحده).

## دوال الـservices العامة
**`tenants/services.py`**
- `create_company` — إقلاع شركة كاملة (إعدادات، دفاتر حسب القالب، الشجرة، فرع، مستودع، فترات مالية، عضوية مدير، ورخصة وحدة القالب)؛ المستودع وأصناف خدمات القالب عبر باذر `inventory/hooks.py` المسجَّل في `core/hooks.py` (`run_new_company_seeders`).
- `switch_company_template` — يبدّل `tenant.template` ذرّياً ويزرع الناقص فقط بلا نزع ويسجّل `TEMPLATE_SWITCH`.
- `ensure_operational_accounts` — يضمن الحسابات التشغيلية من بذرة القالب؛ `ensure_operational_account` المفردة تنشئ الحساب ولو غاب أبوه.
- `ensure_base_currencies` — يزرع ILS/USD ويعيد الأساسية.
- `set_example_company` / `ensure_example_company_access` — تعيين شركة المثال ومزامنة عضويات الوصول.
- `member_payload` — تمثيل عضوية موحّد؛ `is_last_manager` — هل هي آخر مدير؟
- `create_branch` — فرع تحت شركة أم.
- `create_handover_request` / `accept_handover_request` — فتح طلب تسليم دفتر مُدار (صلاحية أسبوعين، لمستخدم مسجّل)؛ والقبول وحده يُسقط `managed_by` ويمنح المدعوّ `manager` بلا أثر محاسبي.
**`tenants/models.py`**
- `TenantBook.get_next_number` — يزيد `last_used_number` ذرّياً بـ`select_for_update` داخل `transaction.atomic` (يفصل الفرع بـ`branch_id` ويرفض غير النشط).

## أهم الـAPI endpoints
الجرد الكامل في `docs/API_INDEX.md`؛ كلها تحت `/api/tenants/` (`tenants/urls.py`). غير البديهي:
- `settings/` — قراءةٌ فقط (`tenants/views.py` (`TenantSettingsViewSet`))؛ `POST` على `settings/` و`PUT`/`PATCH`/`DELETE` على `settings/{id}/` ترد 405 حتى للمدير، والكتابة عبر `settings/current/` وحده حيث `GET` ينشئ الصف كسولاً و`PUT`/`PATCH` يتطلبان `admin.settings.manage`.
- `books/` — القراءة (`list` و`retrieve`) مفتوحة للأعضاء، وكل كتابة (`POST`/`PUT`/`PATCH`/`DELETE`) و`books/seed/` تتطلب `admin.settings.manage` (`tenants/views.py` (`TenantBookViewSet`))؛ `books/seed/` يزرع 10 دفاتر لكل نوع idempotent؛ `currencies/` قراءة فقط؛ `branches/` إنشاؤه بـ`admin.settings.manage` وحدّ الخطة، وحذفه تعطيل فقط لا الرئيسي.
- `companies/` — القائمة لعضويات المستخدم ودفاتر مكتبه وما له فيه إذن دعم ساري (والدفتر الموقوف يظهر فيها)؛ الإنشاء manager-only مع bootstrap لمن لا عضوية له (عضوية شركة المثال ودور `legal_accountant` لا تُحسبان)؛ `PUT/PATCH` بـ`admin.settings.manage` و`companies/{pk}/` يفحص الإيقاف على الشركة الهدف لكل الطرق (والسوبر أدمن مستثنى) والانتهاء على الكتابة وحدها؛ و`DELETE` محظور دائماً.
- `companies/{pk}/members/` — GET لأي عضو، POST يتطلب `admin.members.manage` وحدّ الخطة؛ `change-role/` و`remove/` يحميان آخر مدير؛ `set-import-enabled/` سوبر أدمن؛ `members/set-import-access/` يتطلب `admin.members.manage` ويشترط `import_enabled`.
- إسناد الدور (`members/` و`change-role/`): دور وحدته غير مرخّصة أو `legal_accountant` (من دورة الارتباط وحدها) يُرفض 400.
- `companies/{pk}/set-template/` — يتطلب `admin.settings.manage` ويقبل `template` مسجّلاً فقط ويبدّل القناع بزرع الناقص بلا نزع.
- `companies/{pk}/set-store-slug/` — يفتح المتجر أو يقفله (قيمة فارغة) بصلاحية `store.manage` لا `admin.settings.manage`.
- `companies/my-companies/` — يستثني الدفاتر المُدارة؛ `set-default/` للافتراضية؛ `set-ui-mode/` كتابة ذاتية بلا صلاحية إدارية، وقيمة باطلة أو بلا عضوية 400 و`viewer` 403 من حارس المنصة.
- `handover-requests/` — مدير المكتب ينشئ للدفتر المُدار ويرفض 403 إن كان الدفتر موقوفاً أو انتهى اشتراك مكتبه؛ والقائمة تُري المكتب ما أرسله والعميل ما ورده؛ `accept/` للعميل المدعوّ وحده ويسقط `managed_by` ذرّياً بلا مساس بوصول المكتب.

## الاعتماديات
**يعتمد على:** `accounting` (models `Account`/`Currency` + `create_fiscal_year`)؛ `core` (`require_perm`, `invalidate_tenant_cache`, `TenantModule`, `invalidate_module_cache`, `SupportAccessGrant`، و`core/hooks.py` (`run_new_company_seeders`) لبذر المستودع الرئيسي وأصناف خدمات القالب عبر `inventory/hooks.py` فلا يستورد `tenants` `inventory`)؛ `accountant_portal` (استيراد مؤجل في `core/tenant_utils.py`). `tenants/models.py` بلا اعتماد على apps أخرى فيُستورد من الجميع بلا دورة.
**يعتمد عليه:** كل app: `sales`, `logistics`, `accounting`, `inventory`, `partners`, `hr`, `realestate`, `after_sales`, `bridge`, `device_registry`, `accountant_portal`, `core`.

## قواعد لا يجوز كسرها
تفصيل القواعد 1..25 ونصّها الكامل في `docs/history/modules/tenants.md` تحت الرقم نفسه، وتفصيل 26..31 تحت «الغرض» فيه.

1. كل model يحمل `tenant` FK وكل ViewSet يفلتر عليه عبر `BaseTenantViewSet`؛ لا `get_queryset` بلا فلتر شركة. `core/mixins.py` (`BaseTenantViewSet`).
2. لا سقوط افتراضي إلى شركة: `get_tenant` يعيد `None` لا شركة عشوائية، و`TenantQuerySetMixin` يعيد `.none()` عند غياب الحل، و`TenantCreateMixin` يحقن الشركة ويرفع 400 بدل `tenant_id=1`. `core/tenant_utils.py` (`get_tenant`).
3. العضوية شرط الوصول: `_validate_user_tenant_access` يرفع `PermissionDenied` لغير العضو، والسوبر أدمن غير العضو لا يدخل إلا بإذن دعم ساري (`SupportAccessGrant`). ومسارات `companies/<pk>/…` تحلّ الشركة من `pk` لا من `get_tenant`، فيجلبها كل إجراء بـ`get_object` لا بـ`Tenant.objects`، إلا `set_import_enabled` (للسوبر أدمن وحده، تجلبها بـ`pk` مباشرةً): `get_queryset` فيه يعيد شركات العضوية، ودفاتر المكتب الذي يديره المستخدم (`managed_by`)، وللسوبر أدمن ما له فيه إذن دعم ساري، وغيرها 404؛ و`get_object` يمرّر جلسة الدعم بـ`enforce_support_access` (قراءة فقط والمسارات المغلقة). `core/tenant_utils.py` (`_validate_user_tenant_access`)، و`tenants/views.py` (`TenantViewSet`).
4. الصلاحية تُفحص خادمياً بـ`require_perm`/`@requires_perm`؛ إخفاء زر الواجهة ليس حماية. `core/access.py` (`require_perm`).
5. المدير لا يُجرَّد بصلاحية: `user_permissions` يعود مبكراً للمدير قبل أي تجاوز. `core/access.py` (`user_permissions`).
6. لا تُترك الشركة بلا مدير: `is_last_manager` و`_assert_not_last_manager` يمنعان تخفيض آخر مدير أو إزالته. `tenants/services.py` (`is_last_manager`).
7. حذف الشركة ممنوع نهائياً من الـAPI ويردّ برفض دائم. `tenants/views.py` (`TenantViewSet`).
8. الترقيم عبر `TenantBook.get_next_number` فقط (`select_for_update` داخل `transaction.atomic`، ويرفض الدفتر غير النشط)؛ لا `last_used_number + 1` يدوياً. `tenants/models.py` (`get_next_number`).
9. الفرع يشارك الشجرة والمنتجات والشركاء ويعزل الفواتير والمخزون والقيود بـ`branch`؛ لا تنسخ شجرة حسابات لفرع. `tenants/models.py` (`Branch`).
10. `viewer` قراءة فقط على مستوى المنصة، و`legal_accountant` يكتب من `/api/accountant/` فقط، إلا `POST /api/tenants/companies` لإنشاء مكتبه. `core/permissions.py` (`TenantRolePermission`).
11. الشركة الجديدة تولد بفترات مالية مفتوحة: `create_company` ينادي `create_fiscal_year` داخل معاملته، ولا خيار تخطٍّ. `tenants/services.py` (`create_company`).
   - الافتراضي سنة تبدأ أول كانون الثاني الجاري بـ12 فترة شهرية؛ و`fiscal_start`/`fiscal_granularity` يغيّران تاريخ البدء والتفصيل فقط.
   - البدء من أي تاريخ، وتُحسب كل فترة بإزاحة من تاريخ البدء الأصلي لا من الفترة السابقة.
   - سنة البدء خارج 2000–2100 أو تاريخ مستحيل تقويمياً يُرفض برسالة عربية قبل المعاملة؛ والفترات التاريخية تُنشأ من شاشة الفترات المالية بلا هذا الحد.
   - الشركة القديمة بلا فترة تغطّي اليوم يصلحها `heal_company_seed` (خطوة 5) بزرع سنة اليوم، ولا يلمس فترة مقفلة.
12. الشركة الجديدة تجريبية: `SubscriptionPlan='Trial'` و`Status='Trial'` و`subscription_ends_at` بعد `TRIAL_PERIOD_DAYS`؛ الترقية أو التمديد من لوحة المنصة والحدود تتبع الخطة. `tenants/services.py` (`create_company`). والخطة والحالة وتاريخ الانتهاء للقراءة فقط في `tenants/serializers.py` (`TenantSerializer`)، وتُكتب من لوحة المنصة وحدها.
13. انتهاء الاشتراك يمنع الكتابة وحدها (قراءة وطباعة وتصدير تبقى، كتابة 403)؛ ويوم `subscription_ends_at` نفسه يوم عمل، والمنع يبدأ في اليوم التالي. والقرار عبر `subscription_expiry` وحده، وتعديل التاريخ من لوحة المنصة فقط (`subscription_ends_at` للقراءة في `TenantSerializer`)؛ ومسار يستبدل `permission_classes` يستدعي `require_active_subscription` صراحةً. `core/permissions.py` (`require_active_subscription`).
14. `ui_mode` تفضيل عرض لا صلاحية: لا يمنح وصولاً ولا يحجب مساراً ولا يُستشار خادمياً؛ كتابته ذاتية على عضوية المستدعي في الشركة المحلولة وحدها، ورفض `viewer` 403 مقبول ومعالَج في الواجهة. `tenants/views.py` (`set_ui_mode`).
15. القناع الحيّ طرحيّ لا إضافي: لإخفاء شاشة جوهرية عن قالب أضِف بادئة مسارها إلى `TEMPLATE_HIDDEN_PATH_PREFIXES`، ولا تُدرجها في `MODULES` (`core/modules.py`). ومسار يصرّح بـ`permission_classes` لا يرث `DEFAULT_PERMISSION_CLASSES`، فيضع `TemplateSurfacePermission` في قائمته صراحةً أو يستعمل `ApiAuthAndUser` الذي يحمله. `tenants/company_templates.py` (`TEMPLATE_HIDDEN_PATH_PREFIXES`).
16. تبديل القالب لا ينزع شيئاً: `switch_company_template` تزرع الناقص من بذرة الجديد فوق الموجود — لا حذف ولا `is_active=False` ولا إعادة تسمية حساب بكود مشترك — والقناع يخفي الشاشات بلا محو صف؛ واستدعِ `invalidate_tenant_cache()` بعد أي تعديل يدوي على `tenant.template` خارجها وإلا قرأ القناع القديم. `tenants/services.py` (`switch_company_template`).
17. خدمات القالب تُزرع من مفتاح `services` في `create_company` وحدها لا في `switch_company_template`، عبر باذر `inventory/hooks.py` (`seed_new_company`) المسجَّل في `core/hooks.py`؛ بلا باذرٍ مسجَّل يرفع `run_new_company_seeders` `RuntimeError` فتتراجع المعاملة كلها. ولا قالب مسجّل يحملها اليوم (`services=None` للثلاثة)؛ و`ACCOUNTING_FIRM_SERVICES` بيانات كتالوج تقرؤها الاختبارات منذ #291. `tenants/company_templates.py` (`COMPANY_TEMPLATES`).
18. ترخيص وحدة القالب يُزرع في `create_company` وحدها من `_TEMPLATE_MODULE_LICENCES`: قالب `accounting_office` يأخذ وحدة `accounting_office`، وبلا صفّ `TenantModule` ترد `/api/accounting-office/` 404. والتبديل عبر `switch_company_template` لا يمنح ترخيصاً رجعياً. `tenants/services.py` (`create_company`).
19. السجل مكرر في `tenants/company_templates.py` و`frontend_v2/utils/companyTemplates.ts` (ومعه اتّحاد النوع `CompanyTemplateKey`) ويجب تطابقهما؛ قالب بايثون وحده لا يظهر لأن الشاشات الثلاث `FirstCompanyOnboarding` و`CompanyManagementModal` و`CompanySwitcher` تقرأ السجل الأمامي، وفي كلٍّ منها نسختها من `TEMPLATE_ICONS` فتُسجَّل الأيقونة في الثلاث وإلا سقطت إلى `Building2`؛ والعرفان مختلفان عمداً: kebab-case في بايثون وPascalCase في الواجهة. `tenants/company_templates.py` (`COMPANY_TEMPLATES`).
20. أمر النقل `python manage.py switch_company_template --tenant-id N --template KEY` معاينة افتراضاً بلا كتابة، و`--apply` ينادي `switch_company_template` نفسها. `tenants/management/commands/switch_company_template.py` (`Command`).
21. القالب غير المسجّل في `COMPANY_TEMPLATES` يُرفض 400 عند بابَي `companies/` و`set-template/`، ولا يُسقَط بصمت إلى `general`. و`accounting_firm` و`client_book` حُذفا في #291 ولا يُعادان: قد يبقى نصّهما في صفوف قديمة فيُقرأ ولا يُزرع. `tenants/company_templates.py` (`assert_self_serve_template`).
22. `TenantSettings.voucher_account_entry_mode`: `free` (الافتراضي) أو `linked`؛ تقرأه `accounting/services/revenue_vouchers.py` (`_voucher_account_entry_is_linked`) لسندي المصروف والإيراد فيرفض `expense_account_name`/`revenue_account_name` حين يلزم الربط؛ غياب صف الإعدادات = `free` عمداً (تفشل القاعدة مفتوحةً كي لا تتوقّف شركة قائمة عن إدخال مصاريفها). `tenants/models.py` (`TenantSettings`).
23. `ensure_operational_accounts` تحترم بذرة القالب: الحسابات المضمونة (`1107`/`1109`/`1110`/`2106-2109`/`2111`) من بذرة القالب لا من `COA_DATA`؛ و`general` (`coa=None`) يعني `COA_DATA`؛ و`ensure_operational_account` المفردة (لمسارات الترحيل كالشيكات والرواتب وعجز الصندوق) تنشئ الحساب ولو غاب أبوه أو لم يحمله القالب. `tenants/services.py` (`ensure_operational_accounts`).
24. الدفتر المُدار لا يُحذف من الـAPI ولا مسار موازياً لإنشائه: `create_company` وحدها تزرعه (كلمة `managed_by`)، ولا نقطة API تنشئه منذ #291. حدّ `office.managed_books` باقٍ في `core/plans.py` بلا مستدعٍ لـ`enforce_limits`، فأي باب إنشاء جديد يفحصه قبل الإنشاء. ولا بُعد عزل ثانٍ غير `tenant`: الوصول عضوية صريحة أو مدير المكتب المالك. `tenants/services.py` (`create_company`).
25. التسليم لا يمسّ صفاً محاسبياً واحداً: `accept_handover_request` يُسقط `managed_by` ويمنح المدعوّ `manager`، ويعيد بدء التجربة إن كانت خطة الدفتر `Trial` — لا `post_journal` ولا `record_stock_movement` ولا قيد يُعاد؛ الصفقة ذرّية حول قفل الطلب والدفتر وفحص الانتهاء خارجها عمداً كي يبقى `expired` ولو رُفض القبول؛ ولا تسليم بلا قبول العميل المدعوّ حصراً؛ والقبول يُرفض 403 إن كان الدفتر موقوفاً، والفحص داخل الصفقة على صفّ الدفتر المقفول فيبقى الطلب `pending`؛ وإلغاء وصول المكتب بعده منفصل صريح لا تلقائياً (`members/remove`). `tenants/services.py` (`accept_handover_request`).
26. بذرة كل قالب من `COMPANY_TEMPLATES`، و10 دفاتر لكل نوع مستند: `general` يزرع `COA_DATA` وكل `TenantBook.DOCUMENT_TYPES`؛ و`tyres` مفتاح مستقل بالبذرة نفسها (`coa=None` و`document_types=None`)؛ و`accounting_office` شجرة أتعاب مهنية بلا مخزون ولا استيراد و7 أنواع مستندات. `tenants/company_templates.py` (`COMPANY_TEMPLATES`).
27. تبديل القالب من الـAPI عبر `companies/{pk}/set-template/` وحده بصلاحية `admin.settings.manage`: `template` للقراءة فقط في `TenantSerializer`، والتبديل ذرّي ويسجّل `TEMPLATE_SWITCH` في `AccountingAuditLog` كل مرة. `tenants/views.py` (`set_template`).
28. تسمية المصطلحات بحسب القالب مكانها معجم مستقل `core/terminology.py` (`term`, `terms_payload`) لا داخل `company_templates.py`، وتصل على حمولة `/api/permissions/me` التي تحمل `template` مع `modules`. ولا قالب يتجاوز المعجم اليوم (`TEMPLATE_TERM_OVERRIDES` فارغ منذ #291)، والتجاوز الجديد يُضاف فيه. `core/terminology.py` (`terms_payload`).
29. `accounting_office` القالب المقنَّع الوحيد: تُخفى عنه مسارات المخزون واللوجستيات والمشتريات والاستيراد والأجهزة وما بعد البيع والمتجر. ومسارات `/api/logistics/` مسمّاة واحداً واحداً لا ببادئة جامعة، فالمسار الجديد فيها يُدرج في `_GOODS_MOVEMENT_HIDDEN_PATHS` وإلا بقي مكشوفاً. ويبقى `supplier-payments` مفتوحاً عمداً لأن سند الصرف تحته، ومنتقي المستندات يقرأ `GET /api/lookup/products/` خارج القناع لأن الفحص على بادئة المسار لا على الاستعلام. والمخفيّ يرد 404 لا 403. `tenants/company_templates.py` (`TEMPLATE_HIDDEN_PATH_PREFIXES`).
30. مدير المكتب المالك يرى كل دفاتره المُدارة ويدخلها بلا عضوية (`get_queryset` و`_validate_user_tenant_access`)، إلا الدفتر الموقوف (`Status='Suspended'`) فالإيقاف يسري على مدير المكتب كأي عضو (`core/tenant_utils.py` (`_validate_user_tenant_access`))، وحال السوبر أدمن مع الإيقاف في `docs/modules/core.md` قاعدة 34؛ والموظف غير المُسند لا يراها: 404 على `companies/{pk}/`، و403 على أي نداء بـ`X-Tenant-Id`. والدفتر الموقوف يظهر في القائمة ولا يُدخل ولا يُقرأ ولا يُكتب عبر `companies/{pk}/`، ولا يُنشأ له طلب تسليم؛ والإيقاف وانتهاء الاشتراك يُفحصان على الشركة الهدف في `tenants/views.py` (`TenantViewSet.get_object`) و`tenants/views.py` (`BookHandoverRequestViewSet.create`) لا على شركة الترويسة وحدها. والدفتر المُدار لا يظهر في `my-companies/` ولا يُعدّ شركةً في خطة أحد، وخطته وانتهاؤه يُقرآن من مكتبه (`_billing_tenant` في `core/plans.py`). `tenants/views.py` (`TenantViewSet`).
31. طلب التسليم ينشئه مدير المكتب المالك وحده، على دفتر مُدار ولمستخدم مسجّل، ويُرفض 403 إن كان الدفتر موقوفاً أو انتهى اشتراك مكتبه، والفحص على الدفتر المستهدف لا على شركة الترويسة؛ ويسري أسبوعين (`expires_at`) ولا يمسّ `managed_by`. وغير المدعوّ يُردّ عليه «غير موجود». وبالقبول تتحرر حصة `office.managed_books` لأنها عدّ حيّ. والسطح مستقل (`handover-requests/`) لأن العميل قبل القبول بلا عضوية على الدفتر. `tenants/services.py` (`create_handover_request`).

## الاختبارات المهمة
- **العزل والقراءة والفروع:** `tenants/tests/test_*isolation.py`، `tenants/tests/test_import_access.py` — رفض غير العضو، الشجرة المعزولة، قوائم فارغة، عزل الفرع والاستيراد.
- **الإدارة والعضوية ووضع العرض:** `tenants/tests/test_company_admin.py`، `tenants/tests/test_member_activity_log.py`، `tenants/tests/test_ui_mode.py` — manager-only، منع الحذف، آخر مدير، سجل النشاط، و`ui_mode`.
- **التأسيس والترقيم والحسابات:** `tenants/tests/test_company_seeding.py`، `tenants/tests/test_tenant_book_concurrent.py`، `tenants/tests/test_operational_accounts.py` — التأسيس والفترات، تزامن `get_next_number`، والحسابات التشغيلية.
- **الإعدادات المحفوظة:** `tenants/tests/test_*settings.py` — مهلة الخمول والمظهر خادمياً ومعزولين وضمن النطاق.
- **القوالب والقناع:** `tenants/tests/test_*template*.py` — الإنشاء من السجل، القناع 404، التبديل بلا نزع، وتطابق `tyres`.
- **الدفتر المُدار والتسليم:** `tenants/tests/test_book_handover_api.py`، `tenants/tests/test_legacy_office_commands.py` — التسليم والذرّية وتحرير الحصة وأوامر الطبقة القديمة.
- **ملصق الدور وخدمات المكتب:** `core/tests/test_header_role_label.py`، `sales/tests/test_office_service_fee_accounts.py` — أسماء الأدوار بلا تكرار، وربط خدمات المكتب بحساباتها.
