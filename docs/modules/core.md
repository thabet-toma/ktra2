# core — الطبقة المشتركة

## الغرض
`core` بنية تحت الدومينات: العزل والصلاحيات والترقيم والكاش والتقارير والوحدات والخطط وأسعارها والداشبورد والمساعد الذكي؛ وموطن `settings.py` و`urls.py`.
كل ViewSet يرث حلّ الشركة والصلاحيات من هنا؛ والتاريخ في `docs/history/modules/core.md`.

## أهم الملفات
- `core/tenant_utils.py` — حلّ الشركة والفرع؛ العزل الوحيد.
- `core/mixins.py` — `BaseTenantViewSet` و`DocumentAttachmentsMixin`.
- `core/access.py` — الصلاحيات والأدوار والإنفاذ.
- `core/permissions.py` و`core/permissions_api.py` — صلاحيات DRF و`/api/permissions/me/`.
- `core/modules.py` — ترخيص الوحدات.
- `core/plans.py` — حدود الخطط وأسعارها وعمر الاشتراك.
- `core/public_pricing.py` و`core/plan_usage_api.py` — الأسعار العامة و«خطّتي».
- `core/reports/` — حزمة التقارير: `core/reports/_framework.py` ووحدات الدومين (وتقارير `after_sales` تسكن `after_sales/reports.py` وتُسجَّل في `AfterSalesConfig.ready()`).
- `core/reports_api.py` — نقاط التقارير وكاشها.
- `core/replenishment.py` — تجديد المخزون والتنبّؤ.
- `core/scan.py` — T-SCAN حلّال «ما في يدي؟».
- `core/hooks.py` — سجلّات الخطّافات التي تسجّلها التطبيقات العليا في `AppConfig.ready()`: حارس الفترة الضريبية، ومتطلّب الرقم التسلسلي، وامتداد سطر فاتورة الشراء، ودور المرآة، وكتابة إشعارات HR، وIMEI وبحث الأجهزة، ومزوّدا المسح (الكفالة وأوامر الصيانة)، ومعالجات أحداث فاتورة البيع، وباذر الشركة الجديدة، وتكلفة بنود الشراء، وإثراء رحلة الاستيراد.
- `core/payments.py` — الدفع المشترك.
- `core/active_guard.py` — حارس «غير نشط».
- `core/concurrency.py` — التزامن المتفائل.
- `core/posted_text.py` — نصوص المستند المرحّل.
- `core/api_defaults.py` — مصادقة ومكوّنات مشتركة.
- `core/pagination.py` — ترقيم صفحات opt-in موحّد (`OptionalPageNumberPagination` و`EnforcedPageNumberPagination`).
- `core/throttles.py` — `ClientIpScopedThrottle`.
- `core/cache_backends.py` — كاش مقاوم.
- `core/store_cache.py` — مخبأ كتالوج المتجر: نسخة لكل شركة وإبطالها و`InvalidatesStoreCacheMixin`.
- `core/dashboard_api.py` — الداشبورد التجاري المعزول بالشركة.
- `core/activity.py` و`core/activity_views.py` — سجلّ النشاط.
- `core/date_ranges.py` — المدى الزمني المحلي.
- `core/assistant_views.py` و`core/assistant_tools.py` و`core/ollama_assistant.py` — المساعد وأدواته.
- `core/platform_admin_api.py` — لوحة السوبر أدمن.
- `core/platform_audit.py` — الكتابة الوحيدة إلى `PlatformAuditLog`.
- `core/support_access.py` و`core/support_access_api.py` — إذن دخول فريق كترا وإنفاذه.
- `core/usage.py` — استعمال الشركات.
- `core/media_views.py` — الرفع والجلب الوحيدان إلى Cloudinary وسجلّ البايتات.
- `core/management/commands/backfill_tenant_assets.py` — استرجاع `TenantAsset`.
- `core/management/commands/recompute_demand_forecast.py` — كتابة تنبّؤ هولت.
- `core/settings.py` و`core/urls.py` — الإعدادات وجذر المسارات.
- `frontend_v2/components/PricingPage.tsx` و`frontend_v2/utils/planPricingDisplay.ts` و`frontend_v2/components/MyPlanCard.tsx` — الأسعار و«خطّتي» وحارس الحدّ.
- `frontend_v2/components/PlanLimitReachedGuard.tsx` — حارس «بلغتَ حدَّ خطّتك»: حوار يحمل رسالة الخادم حرفياً وزرّ «عرض خطّتي».
- `frontend_v2/components/superadmin/console/` و`frontend_v2/components/superadmin/PlatformCompanyPanel.tsx` — لوحة المنصة.
- `frontend_v2/utils/supportSession.ts` و`frontend_v2/components/layout/SupportSessionBanner.tsx` و`frontend_v2/components/settings/SupportAccessPage.tsx` — جلسة الدعم.

## الـModels
`core/models.py` (المركزية للعزل في `tenants`):
- `SystemAttachment` — مرفقات موحّدة (`related_table`/`related_id` + `tenant`)؛ `managed=True`.
- `ActivityLog` — سجلّ نشاط؛ `is_view` للعرض؛ يُكتب عبر `log_activity`.
- `TenantModule` — ترخيص وحدة؛ فريد `(tenant, module_key)`.
- `TenantLimit` — تجاوز حدّ خطة؛ `max_value=NULL` = «بلا حدّ» لا «غير مضبوط».
- `PlanPricing` — تجاوز سعر خطة؛ `plan_key` فريد؛ الحذف استعادة.
- `AssistantLesson` — درس سلوكي عام بلا شركة؛ `is_active=False` فلا يُحقن إلا بتفعيل يدوي.
- `DevelopmentNote` — ملاحظة تطوير؛ `completed_at` عند `done`؛ `images` JSON.
- `DevelopmentNoteComment` — ردّ على ملاحظة تطوير.
- `TenantAsset` — بايتات المرفوعات (`public_id` فريد، `bytes` من Cloudinary)؛ `tenant=NULL` أصول المنصة ومكتب المحاسبة.
- `ActivityLogPartner` — ربط الحدث بالجهات؛ فريد `(activity, partner)`.
- `PlatformAuditLog` — تدقيق المنصة append-only؛ `tenant`/`target_user` بـ`SET_NULL` ولقطتا اسم.
- `SupportAccessGrant` — إذن دخول فريق كترا (خمس حالات، `is_emergency`, `expires_at`)؛ شخصيّ لـ`requested_by`.

### الوسائط وقياس التخزين — `core/media_views.py`
`stream_stored_asset` الجلب؛ `TenantAsset` يسجّل `bytes` من رد Cloudinary، و`tenant=None` خارج الحد.
- `backfill_tenant_assets` يسرد أسطح الروابط ولا يُكتب حجم لم يُقَس.
الحكم في القاعدة 7.

### سعر الخطة (211-L · 211-M)
`PLAN_PRICING_DEFAULTS` (60/100/200 ₪) الافتراض.
`Tenant.SubscriptionPlan` نصّ.
الحكم في القاعدة 3.1.

### الخطة التجريبية وعمر الاشتراك
`PLAN_DEFAULTS`: Trial بحدود Pro ثم Basic وPro وEnterprise؛ القيد عمر التجربة لا مزاياها.
`TRIAL_PERIOD_DAYS` (14) طول التجربة الافتراضي يُملأ به تاريخ انتهاء Trial، و`EXPIRY_WARNING_DAYS` (7) نافذة `expiring_soon`.
الحكم في القاعدة 34.

### لوحة المنصة — التجميع بعدد استعلامات ثابت
- عمود المستندات شهر الحدّ و`storage` بلا نداء Cloudinary، و`unattributed_bytes` باسم «تخزين مرفوع لا يخصّ شركة بعينها» لا «غير منسوب».
الحكم في القاعدة 30.

### كرت الشركة الواحدة وسجلّ أحداثها
`platform_company_detail` يحمل `branches` و`storage_bytes` و`last_activity_at`، و`platform_company_activity` آخر ١٠٠ حدث، و`is_view=True` مستبعد. `ActivityLog` سجلّ الشركة و`AccountingAuditLog` التدقيق المالي و`PlatformAuditLog` سجلّ المنصة.
- `CompanyPage.tsx` تبويبات في `?tab=` تستخدم `PlatformCompanyPanel.tsx`، وآخر الحركات تُجلب عند فتح السجل وحده وشكلها من `activityMeta.tsx` (`ENTITY_LABELS`).
الحكم في القاعدة 8.

## دوال الـservices العامة
- `core/tenant_utils.py`: `get_tenant` (ترويسة الشركة ← شركة المستخدم ← الوحيدة) · `get_branch` (X-Branch-Id، يرفض فرع شركة أخرى).
- `core/access.py`: `user_has_perm` · `require_perm` · `@requires_perm` · `user_ui_mode` — الصلاحيات ووضع العرض.
- `core/plans.py`: `plan_price` · `public_plan_rows` · `subscription_expiry` · `current_usage`/`bulk_usage`/`bulk_overrides`/`limit_rows`/`tenant_usage_rows`/`near_limit_rows` · `check_limit`/`enforce_limits` · `limit_exceeded_message` — الأسعار والحدود.
- `core/reports/_framework.py`: `register` · `run_report` · `report_catalog` · `run_drill` · `ReportSpec` — التقارير وتشغيلها.
- `core/payments.py`: `validate_payment` · `post_payment` · `document_payment_summary` · `CHEQUE_DUE_DATE_REQUIRED`.
- `core/terminology.py`: `term` مصطلح القالب (`template`) و`terms_payload` قاموسه؛ و`template` يبدّل المعجم والقناع.
- `core/shell_manifest.py`: `shell_manifest` — بيان الشريط (`None` لـ`general`).
- `core/platform_audit.py`: `record_platform_event` و`record_platform_event_safely`.
- `core/support_access.py`: `enforce_support_access` — إنفاذ الإذن.
- `core/media_views.py`: `upload_media_file` · `stream_stored_asset` · `destroy_cloudinary_asset` — الرفع والجلب والحذف.
- `core/scan.py`: `resolve_scan` · `scan_scope` — حلّ النصّ ونطاقه.

## أهم الـAPI endpoints
الفهرس في `docs/API_INDEX.md`؛ غير البديهي:
- `/api/reports/<key>/drill/` بلا كاش وبحارس التشغيل (`_authorize`)، و`/api/reports/stock-replenishment/` بأربعة أعمدة و`?details=1` يكشف الباقي.
- `/api/permissions/me/` (`template` · `modules` · `terms` · `shell`) للعرض فقط لا تحمي endpoint.
- `/api/scan/?q=` بلا نوع؛ 403 لمن لا مصدر له ويعيد `scope`.
- `/api/pricing/plans/` بلا مصادقة ولا شركة؛ `/api/platform/plan-pricing/` للسوبر أدمن وقيمة الافتراض تحذف التجاوز.
- `/api/my-plan/usage/` لكل عضو: الحدّ الفعّال وعزله بـ`get_tenant`.
- `/api/platform/…` محروسة بـ`IsPlatformAdmin`: `audit-log/` قراءة فقط 50/صفحة؛ `usage/` الكل من الكاش (`?refresh=1`) والشركة الآن؛ `companies/<pk>/support-access/` POST `{reason, scope, hours}` أو طارئ `{reason, emergency: true}`؛ `companies/` POST عبر `create_company` بمالك مسجّل وإلا `owner_not_registered`؛ `health/` لقطة (بلا CPU/RAM، «متأخرة» بعد 26 ساعة).
- `/api/support-access/` جهة الشركة: الموافقة تقصّر المدة وتخفّض النطاق فقط.

## الاعتماديات
**يعتمد على:** `tenants` (النماذج المركزية) · `accounting` (قراءات التقارير).
**يعتمد عليه:** كل الـapps — عبر `get_tenant` و`BaseTenantViewSet` و`require_perm`.

## قواعد لا يجوز كسرها
النصّ الكامل لكل قاعدة وقصّتها في `docs/history/modules/core.md` تحت الرقم نفسه؛ ومصادر 24..34 في رأسه.

1. `get_queryset` بلا فلتر شركة تسريب؛ وعند غياب الشركة أعِد `.none()`؛ `core/mixins.py` (`BaseTenantViewSet`).
2. أعلام الصلاحيات و`ui_mode` للواجهة فقط؛ الإنفاذ خادمي بـ`require_perm`، و`ui_mode` لا يقرؤه قيد ولا مخزون ولا حارس؛ `core/access.py` (`require_perm`).
3. الوحدة المرخّصة غير المفعّلة ترد 404 لا 403 كي لا يُكشف وجودها؛ `core/modules.py` (`require_module`).
3.1. صفحة الأسعار العامة من `PLAN_DEFAULTS` و`MODULES` لا نسخة يدوية؛ و`PlanPricing` فروق حذفها استعادة لا تصفير، والتجريبية بلا سعر وسعر العمليّة الزائدة `None`؛ `core/plans.py` (`public_plan_rows`).
3.1.1. النقطة العامة تُعلن `authentication_classes = []` لا `AllowAny` وحدها كي لا يرد توكن قديم 401؛ ونقاط الأسعار ثلاث: العامة، والمنصة خلف `IsPlatformAdmin`، وهذه الشركة لعضوها؛ `core/public_pricing.py` (`public_pricing_plans`).
3.2. تجاوزات السعر تُقرأ مرة واحدة للطلب لا لكل خطة، ويحرسه `assertNumQueries` مطلقاً؛ `core/plans.py` (`plan_price`).
4. الكاش مسرّع لا مصدر حقيقة: تعثّره لا يُسقط طلباً أبداً وكل مفتاح كاش يحمل الشركة؛ `core/cache_backends.py` (`ResilientFileBasedCache`).
4.1. كاش «الشركة الواحدة» بالهوية لا بالعدد: `get_tenant` يحتفظ بالوحيدة، و`count() == 1` لا يحدد أيّ شركة؛ والتحقق يعيد الصف مرة في الطلب؛ `core/tenant_utils.py` (`_resolve_the_only_tenant`).
5. تقرير جديد = `ReportSpec` واحد يُسجَّل في وحدة الدومين داخل `core/reports/` (أو في `reports.py` للتطبيق الأعلى المسجَّل في `AppConfig.ready()`، مثل `after_sales/reports.py`) ولا يُلمس `core/reports_api.py`؛ `core/reports/_framework.py` (`register`).
6. سقف صفوف التقرير يُقصّ بعد حساب الإجماليات كي لا يكذب المجموع؛ `core/reports/_framework.py` (`run_report`).
6.1. أعمدة التقرير الديناميكي من ناتج التشغيل لا الفهرس؛ `columns_for` يُعلن ملخصه الثابت وكل مستهلك يقرأ `ReportResultDto.columns`؛ `core/reports/_framework.py` (`ReportSpec`).
6.1.1. التنقيب من مجموعة التقرير نفسها: صفوفه وتفاصيله من دالة فلترة واحدة، ونقطته بحارس التشغيل وبلا كاش؛ `core/reports/inventory.py` (`_stock_dimension_queryset`), `core/reports_api.py` (`_authorize`).
6.2. مُدخل التقرير المرفوض 400 برسالته لا 500 (`ValidationError` كما كتبها التقرير)؛ `core/reports_api.py` (`report_run`).
6.3. الفعل الذي يغيّر أرقام تقرير يُبطل كاشه بزيادة نسخة المفتاح (`invalidate_tenant_reports`؛ كاش 60 ثانية ملفّي بلا حذف بنمط)؛ `core/reports_api.py` (`_report_cache_version`).
6.4. حساب الطرف ليس نقداً ولا يدخل تقرير الخزينة: حسابات السلالة (`1101`/`1102`/`1110`) تُؤخذ كما هي، وفرع مطابقة الاسم (`صندوق`/`بنك`) وحده يمرّ بـ`_without_partner_accounts`. ولا يُضاف فلتر `is_active=True`، لأن حركة صندوقٍ عُطّل حقيقيةٌ مرحّلة؛ `core/reports/treasury.py` (`_cash_movements`).
7. كل رفع يمرّ عبر `upload_media_file`، وصفّ `TenantAsset` يُملأ من ردّ Cloudinary، وفشل تسجيله لا يُسقط الرفع. وحدّ تخزين الشركة يُفحص قبل الرفع، وتجاوزه يردّ 400 بلا نداء Cloudinary. ولا يُسجَّل `bytes=0` لرابطٍ مكسور. وفشل الجلب يُترجم: 401/403 وسائر أخطاء المخزن ⇒ 502 `StorageRefused`، و404 ⇒ 404، والمهلة ⇒ 504 `StorageUnreachable`، ولا يُكتب الرابط في السجلّ. و`REGISTRY` يشمل كل عمود يحمل رابطاً؛ `core/media_views.py` (`upload_media_file`).
8. كل مسار تحت `/api/platform/` محروس بـ`IsPlatformAdmin` بلا استثناء (`PlatformRouter` للجذر) ويحرسه اختبار؛ و`PlatformAuditLog` append-only عبر `record_platform_event` بكتالوج مغلق (`PLATFORM_EVENTS`) وفشل كتابة السجلّ يُرجع الفعل نفسه إلا مع `record_platform_event_safely`، وحفظة بلا فرق لا تكتب حدثاً، وفعل السوبر أدمن بالشركة في `ActivityLog` و`AccountingAuditLog` معاً؛ `core/platform_admin_api.py` (`IsPlatformAdmin`).
9. «اليوم» = `timezone.localdate()` لا `date.today()`، وللمدى المحلي `local_day_start` بديلاً عن `__date`؛ يحرسه `core/tests/test_docs_freshness.py`؛ `core/date_ranges.py` (`local_day_start`).
10. حلّال المسح يُرتّب بالشكل ولا يُصفّي: `guess_kind` (Luhn للـIMEI وEAN-13 للباركود) لافتة لا مصفاة؛ Luhn يُنادى عبر `core/hooks.py` (`imei_is_valid`) ويسجّله `device_registry/hooks.py` فلا يستورده `core`، وEAN-13 من `inventory.serials` لا نسخة ثالثة؛ `core/scan.py` (`guess_kind`).
11. كل مصدر في المسح بصلاحيته ومن لا يملك شيئاً يُرفض 403: المنتجات والوحدات بـ`inventory.item.view` والأجهزة والكفالة والصيانة بترخيص وحدتها ثم صلاحيتها، ويعود `scope`؛ وبحث الأجهزة يُنادى عبر `core/hooks.py` (`scan_devices`) بعد فحص `scope["devices"]` ويسجّله `device_registry/hooks.py`، والكفالة وأوامر الصيانة عبر `scan_warranty`/`scan_service_orders` بعد فحص `scope["warranty"]`/`scope["orders"]` ويسجّلها `after_sales/hooks.py`؛ `core/scan.py` (`resolve_scan`).
12. المعجم مصدر خادمي وحيد: لا يُكتب مصطلح أو كلمة قالب محسومة خارج `core/terminology.py` (`term`)، ويُسلَّم `terms` على `/api/permissions/me/`. ويحرسه `core/tests/test_terminology_guard.py` على العبارات المركّبة خارج `ALLOWLIST`، ولا يفحص الكلمة المفردة ولا أوصاف النشاط المخزّنة ولا `verbose_name` في الهجرات.
13. بيان الشريط عرض لا تصريح: `shell_manifest` قد يذكر شاشة يرفضها القناع (`TEMPLATE_HIDDEN_VIEWS`) أو وحدة غير مرخّصة فتقصيها الواجهة (`filterShellGroups`) بلا نسخة مقنَّعة خادمية؛ `general` بلا بيان فيبقى `Sidebar.tsx`؛ و`TemplateSurfacePermission` يخفي مسارات القالب بـ404 بلا اشتراط `X-Tenant-Id`؛ `core/shell_manifest.py` (`shell_manifest`).
14. رسالة الحدّ تدلّ على المخرج: `plan_limit` يعرض رسالة الخادم وزرّ «عرض خطّتي»، والحارس (`PlanLimitReachedGuard`) مركّب في `AppLayout` وفي قشرة مكتب المحاسب معاً، ولكل قشرة وجهتها: `/settings#my-plan` في الرئيسة، و`/pricing` عبر `onViewPlan` في قشرة المكتب لأن الأولى لا تُصيَّر لحسابه. وحدود المكتب هي المفروضة على دفاتر زبائنه (`_billing_tenant`)؛ `core/plans.py` (`enforce_limits`).
15. زر «ابدأ بهذه الخطّة» يقود إلى الهبوط لا `/signup`؛ `PUBLIC_AUTH_ROUTES` فارغة عمداً ويحرس اختبار فراغها؛ `frontend_v2/utils/publicAuthRoutes.ts` (`PUBLIC_AUTH_ROUTES`).
16. رسالة المنع تدل على باب يملكه قارئها: `limit_exceeded_message` لا توجّه إلى «لوحة المنصة» خلف `IsPlatformAdmin` ولا تسمّي الخطة بمفتاح إنجليزي، وحارس الأسماء على `PLAN_DEFAULTS` و`_plan_of` لا ترجع إلا مفتاحاً منها؛ `core/plans.py` (`limit_exceeded_message`).
17. بطاقة «خطّتي» تعرض الخطة المفروضة لا حقل الصف: `_billing_tenant` ترجع مكتب الدفتر المُدار لحدوده، ولا يُقرآن الاسم والسعر من `SubscriptionPlan` مع حدود الخادم، والمفتاح من `usage.plan`؛ `frontend_v2/components/MyPlanCard.tsx` (`MyPlanCard`).
18. الحد المعروض هو المفروض: `tenant_usage_rows` من `limit_rows` لا من الأسعار العامة (لا تعرف `TenantLimit`)، بلا `plan_default`/`has_override`، والسعر من العامة، ولكل عضو لأن `enforce_limits` يمنع أي مستخدم؛ `core/plans.py` (`tenant_usage_rows`).
19. عزل «خطّتي» بالعضوية: دالة لا ViewSet فعزلها `get_tenant` لا `get_queryset`؛ يحرسه اختبار ترويسة شركة أخرى 403 مع شركة ثانية في القاعدة؛ `core/plan_usage_api.py` (`my_plan_usage`).
20. كشف الطرف يعرض رقم الإشعار المدين/الدائن (`document_number`) ويربطه بما وُزِّع عليه (`CreditDebitNoteAllocation` والمستحقّات اللوجستية)، وإلا بفاتورته أو مستحقّه. وفي الأعمار: الإشعار المسوّي (مدينٌ على دائن، أو دائنٌ على عميل) يظهر غير الموزَّع منه وحده سالباً، بعد طرح ما رُدّ نقداً (`refunded_totals`)، لأن الموزَّع دخل متبقّي مستنداته؛ والإشعار المعاكس يظهر موجباً، إلا دائناً على دائنٍ مربوطاً بمستندٍ رفع مستحقّه فلا يظهر. وحساب ضريبة المخرجات للسند والإشعار من `resolve_output_vat_account` وحدها؛ `core/reports/financial.py` (`_open_note_rows`).
21. أعمار الذمم الدائنة تطابق الدفتر: `_aging` تجمع فواتير الشراء، ومستحقّات التخليص والشحن والنقل غير المسدّدة (`tenant_open_accruals`)، والرصيد **المفتوح** وحده لمرتجعات الفاتورة المرحّلة سالباً بتاريخ المرتجع (`unapplied_purchase_return_credits`)، لا قيمة المرتجع كلّها. وسند المورد «تحت الحساب» غير الموزَّع لا يُطرح، بخلاف الجانب المدين الذي يطرح رصيده الدائن: فرقٌ معروف. وتقرير «أرصدة الموردين» يشمل كل الأنواع الدائنة؛ `core/reports/financial.py` (`_aging`).
22. تقرير `stock-movements`: `reference` بالعربية عبر `get_reference_type_display()` (منها `GOODS_RETURN` و`PURCHASE_RETURN`) وفلتر `reference_type` يتجاهل المجهول؛ `core/reports/inventory.py` (`_stock_movements`).
23. «مرتجعات الشراء» بأعمدة مستقلة (`return_type` و`original_invoice_number` بعد `invoice_number`) وفلتر `return_mode` يتجاهل المجهول و`purchase-invoices` لم يتغير؛ و«مرتجعات الإرسالية» (`goods-returns`) تعرض `GoodsReturn` المرحّلة بتاريخ `return_date` بفلترَي الفترة والمورد وباستعلام ثابت، وكلفة الاستلام المعكوسة فيها Σ كمية البند × `clearing_unit_cost`؛ `core/reports/purchases.py` (`_purchase_invoice_rows`).
24. `DocumentAttachmentsMixin` يخدم `attachments/` عبر `SystemAttachment` (جدوله `attachment_table`) مُنطاقةً بالشركة والمستند معاً، ويحفظ فوراً ولو رُحّل المستند. والكتابة لا تُحرس بصلاحية إلا إن ضبط الـViewSet `attachments_write_perm`، فاضبطه في كل ViewSet جديد؛ `core/mixins.py` (`DocumentAttachmentsMixin`).
25. نصوص المستند المرحّل قائمة بيضاء: `POSTED_TEXT_FIELDS` يحدد حقول التعديل بعد الترحيل وحقل جديد يبقى مقفلاً حتى يُضاف عمداً، وأي حقل آخر يرد `POSTED_DOC_WARNING` مع `locked_fields`؛ والحفظ على المسموح ووصف القيد يتبع وكل تعديل مسجَّل؛ `core/posted_text.py` (`PostedTextEditMixin`).
26. `OptimisticConcurrencyMixin` يوضع أولاً في قواعد الـViewSet: إن أُرسلت ترويسة `If-Match` فحصها في `update` وردّ 412 `stale_document` قبل أي كتابة، وبلا الترويسة لا يفحص. والـViewSet الذي يعرّف `update` بنفسه (مثل `DeliveryOrderViewSet`) يستدعي `precondition_failed` صراحةً. والتوكن من `updated_at` بلا عمود جديد؛ `core/concurrency.py` (`OptimisticConcurrencyMixin`).
27. `assert_active_for_posting` مصدر واحد لحارس «غير نشط» بلا استيراد نماذج ولا كتابة، يرفع `ValidationError` يسمّي كل صنف وطرف موقوف؛ ومواضع الاستدعاء وما أُعفي في `docs/modules/sales.md` و`docs/modules/logistics.md`؛ `core/active_guard.py` (`assert_active_for_posting`).
28. `DRF_NUM_PROXIES` يقرر نطاق `ClientIpScopedThrottle`: عند ضبطه الهوية من العنوان رقم `NUM_PROXIES` من آخر `X-Forwarded-For`، وعند غيابه `REMOTE_ADDR` وحده؛ `core/throttles.py` (`ClientIpScopedThrottle`).
29. السوبر أدمن الذي ليس عضواً في الشركة ولا مديراً لمكتبٍ يديرها يلزمه إذن دعمٍ سارٍ باسمه هو. «قراءة فقط» ترفض كل كتابة؛ والنطاق الكامل لا يمنح إدارة الأعضاء ولا الصلاحيات ولا مفاتيح التكامل الضريبي (`SUPPORT_FORBIDDEN_PERMS`)، ولا التصدير ولو قراءةً، ولا قرارات الدعم نفسها (`SUPPORT_BLOCKED_PATH_PARTS`). والموافقة تقصّر المدة وتخفّض النطاق ولا ترفعهما، والطلب المعلّق يسقط بعد `PENDING_TTL` (72 ساعة)، والطارئ 4 ساعات بلا موافقة وبسببٍ إلزامي؛ `core/support_access.py` (`enforce_support_access`).
30. عدد استعلامات لوحة المنصة لا يتبع عدد الشركات: لا `limit_rows` ولا `current_usage` في حلقة على الشركات، والمصادر المجمّعة واحدة (`LimitSpec.sums`)؛ يحرسه `core/tests/test_platform_admin.py`؛ `core/platform_admin_api.py` (`platform_dashboard`).
31. الحدّان المقترحان يُحسبان من `ProductDemandForecast` للمنتج `reorder_mode == "auto"` وحده، وبلا صفّ تنبّؤ يعودان صفراً مع سببٍ معلَن؛ و`manual` (الافتراضي) يبقى بحسابه القديم، والتنبّؤ يُعرض له ولا يغيّر حدّيه. و`replenishment_params` المحمّل الوحيد لمقابض `PurchaseSettings`. والكمية المقترحة الموجبة دون `SupplierProduct.min_order_qty` تُرفع إليه ويُؤشَّر السطر، والحدّ من `_moq_map`: حدّ المورّد المفلتر، وإلا أدنى حدود مورّدي المنتج؛ `core/replenishment.py` (`_suggested_levels`).
32. الأسعار و«خطّتي» بلا رقم مكتوب: كل رقم وحدّ من حمولة الخادم، وكل بادئة حدّ مسمّاة في `LIMIT_SECTION_LABELS_BY_PREFIX` وإلا فـ«مزايا أخرى»؛ و`barWidth.ts` أصناف حرفية لا `style` سطرياً؛ `frontend_v2/utils/planPricingDisplay.ts` (`buildPlanComparisonSections`).
33. `CountedQuantityField` مشترك بين `inventory` و`docshare`: الغياب ليس قيمة و`null` تمسح؛ والمصادقة `DeviceTokenAuthentication` بمفتاح لكل جهاز وترويسة `Authorization: Token <مفتاح>`؛ `core/api_defaults.py` (`CountedQuantityField`).
34. انتهاء الاشتراك يمنع الكتابة وحدها لا الدخول: المنتهي يقرأ ويصدّر، بخلاف `Status='Suspended'`. ومصدر الحقيقة `subscription_expiry(tenant)`: `Tenant.subscription_ends_at=NULL` بلا انتهاء، والتاريخ شامل، والدفتر المُدار ينتهي بتاريخ مكتبه (`_billing_tenant`)، ورسالة المنع تعرض تاريخ المكتب لا تاريخ الدفتر. والـview الذي يستبدل `permission_classes` يستدعي `require_active_subscription` بنفسه؛ `core/plans.py` (`subscription_expiry`). والـview الذي يحلّ الشركة من `pk` أو من جسم الطلب يستدعي `raise_if_tenant_suspended` و`require_active_subscription` على الشركة الهدف بنفسه، لأن الحارس العام يفحص شركة الترويسة وحدها (`tenants/views.py` (`TenantViewSet.get_object`)). والإيقاف يسري على مدير المكتب المالك كأي عضو فيرفض `core/tenant_utils.py` (`_validate_user_tenant_access`) دخوله الدفتر المُدار الموقوف، بينما لا يحجب الإيقاف السوبر أدمن، لكنه يحتاج إذن دعمٍ سارياً إن لم يكن عضواً (`core/support_access.py` (`enforce_support_access`)).

## الاختبارات المهمة
في `core/tests/`:
- **العزل والصلاحيات:** `test_single_tenant_cache*` · `test_permissions_*` · `test_viewer_role.py`.
- **الخطط والأسعار:** `test_plan_*` · `test_my_plan_usage.py` · `test_pricing_*`.
- **المنصة والدعم:** `test_platform_*` · `test_support_access.py`.
- **التقارير:** `test_reports*` · `test_demand_forecast.py`.
- **الوسائط:** `test_media_upload.py` · `test_backfill_*`.
- **المستندات والنشاط:** `test_active_guard.py` · `test_posted_text_edit.py`.
- **المعجم والبيان والمسح:** `test_terminology*.py` · `test_shell_*` · `test_scan_lookup.py`.
- **الكاش والحدود والداشبورد:** `test_cache_resilience.py` · `test_global_throttle.py` · `test_throttle*` · `test_dashboard_*`.
- **الحُرّاس:** `test_docs_*` · `test_domain_*` · `test_date_ranges.py`.
