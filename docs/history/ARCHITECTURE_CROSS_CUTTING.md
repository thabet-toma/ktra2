# ARCHITECTURE — قسم «قواعد عابرة للنظام»: النصّ الكامل قبل تنحيف DOCS-8

هذا الملف أرشيف النصّ الكامل لقسم «قواعد عابرة للنظام» من `ARCHITECTURE.md` قبل تنحيف DOCS-8 بتاريخ 2026-12-22.
القواعد الحيّة في `ARCHITECTURE.md`، وأرقام العناوين هنا مطابقة لها (1..8).

## قواعد عابرة للنظام

### 1. عزل الشركة (tenant) — لا middleware
1. **الحلّ:** `core/tenant_utils.py` `get_tenant(request)` — ترويسة `X-Tenant-Id`، ثم `user.tenant_id`، ثم auto-resolve لو كانت شركة واحدة فقط. الفشل = `None`، **لا سقوط عشوائي على شركة**.
2. **التحقق:** `_validate_user_tenant_access` (`core/tenant_utils.py`) يرفع `PermissionDenied` لغير عضو في `UserCompanyMembership`، ويرفض شركة `Status='suspended'`. **وسوبر أدمن المنصة لا يتجاوزه (SA-2):** عضوٌ يدخل كعضو، وغير العضو يلزمه إذن دعمٍ ساري له (`core/support_access.py` — `enforce_support_access`): بموافقة الشركة لمدةٍ محددة، أو دخولٌ طارئ بسببٍ مكتوب تُبلَّغ به الشركة. «قراءة فقط» ترفض الكتابة، والإذن الكامل لا يمنح إدارة الأعضاء والصلاحيات ولا التصدير (`SUPPORT_FORBIDDEN_PERMS`). وفي الواجهة: «دخول الشركة» من لوحة المنصة يفتح جلسة دعمٍ (`frontend_v2/utils/supportSession.ts`) بشريطٍ أحمر وزرّ خروج، والشركة تقرّر من `/settings/support-access`.
3. **الفلترة:** `TenantQuerySetMixin` (`core/mixins.py`) يطبّق `.filter(tenant=…)` ويرجع `.none()` بلا شركة. `BaseTenantViewSet` (`core/mixins.py`) ترثه ViewSets كل الـapps.
4. **الفرع:** `get_branch(request)` (`core/tenant_utils.py`) من `X-Branch-Id`، ويرفض فرعاً من شركة أخرى.

> **كل model يحمل `tenant` FK، وكل ViewSet يفلتر عليه. `get_queryset` بلا فلتر شركة = تسريب بيانات.**

### 2. الصلاحيات
`DEFAULT_PERMISSION_CLASSES = [IsAuthenticated, TenantRolePermission, TemplateSurfacePermission]` (`core/settings.py`).
الكتالوج ومصفوفة الأدوار في `core/access.py`؛ الإنفاذ خادمي عبر `require_perm` / `@requires_perm`.
سلسلة القرار: افتراضي الدور ← `tenants.RolePermission` (تجاوز لكل شركة) ← `MemberPermission` (لكل عضو).
دور `viewer` قراءة فقط. أعلام `/api/permissions/me/` **للعرض فقط** — إخفاء زر لا يحمي endpoint.

**القناع الحيّ (ISSUE #51):** `TemplateSurfacePermission` (`core/permissions.py`) يخفي بادئات مسار
API كاملة (404) لقالب شركة بعينه — طرحيّ لا إضافي (بخلاف `core/modules.py` (`MODULES`) الإضافي:
وحدة تُشترى فتظهر). السِجلّ `TEMPLATE_HIDDEN_PATH_PREFIXES` في `tenants/company_templates.py`،
ومرآته الواجهية `TEMPLATE_HIDDEN_VIEWS` في `frontend_v2/utils/viewPermissions.ts` (سِجلٌّ مستقل
بمفاتيح شاشات لا مسارات). ViewSet يُصرِّح بـ`permission_classes` صراحةً (بدل الاعتماد على
`DEFAULT_PERMISSION_CLASSES`) يلزمه ضمّ `TemplateSurfacePermission` يدوياً — `core/api_defaults.py`
(`ApiAuthAndUser`) يفعل ذلك للمسارات المشتركة.

**والقالب ليس قائمةً واحدة تُعرض في كل باب:** `client_book` دفترٌ يفتحه مكتبُ
محاسبةٍ لزبونه لا شركةٌ يملكها أحد — شاشةُ بدايته وحصّته ووحدته المرخَّصة كلّها
مبنيّة على وجود مكتبٍ فوقه. يفصل البابين `tenants/company_templates.py`
(`BOOK_ONLY_TEMPLATES` + `assert_self_serve_template`/`assert_book_template`)،
ويفرضهما `tenants/views.py` على النقاط الثلاث (`companies/`،
`companies/{id}/set-template/`، `companies/{id}/managed-books/`). مرآته الواجهية
`SELF_SERVE_COMPANY_TEMPLATES`/`CLIENT_BOOK_TEMPLATES`
(`frontend_v2/utils/companyTemplates.ts`) — عرضٌ للقاعدة لا مصدرُها.

**وضع العرض ليس صلاحية.** تحمل الحمولة نفسها حقل `ui_mode` (`core/access.py` — `user_ui_mode`)
المخزَّن على العضوية لكل (مستخدم × شركة). آليتان تعملان فوق قائمة واحدة ولا تتنازعان:
**الصلاحية تحجب، والوضع يُرتّب** — الوضع لا يمنح ما منعته الصلاحية ولا يحجب مساراً، والرابط
المباشر لشاشةٍ خارج «الوضع السهل» يبقى يعمل. والقناع **قناعان**: قائمةُ الشاشات، ثم العناصر
**داخل** كل شاشة (الاستحقاق، الضريبة، خصم السطر، أعمدة الجداول، التبويبات المتقدّمة) — سِجلٌّ
واحد لهما في `frontend_v2/utils/uiMode.ts` وغلافٌ تفاعليّ واحد `hooks/useSimpleUi.ts`. وفوقهما
**قاعدة السقوط للظهور**: عنصرٌ يحمل قيمةً فعلية (ضريبةٌ محسوبة، استحقاقٌ مُدخَل، رصيدٌ محجوز)
يظهر رغم الوضع — الإخفاء يقلّم الصفر ولا يُخفي رقماً يغيّر مالاً. تفصيله في
`docs/modules/frontend.md`.

### 3. الترحيل المحاسبي
**كل قيد يمرّ عبر `accounting.services` (`post_journal`)** — هي وحدها تفرض الفترة المفتوحة والتوازن الدقيق والـidempotency وقفل `select_for_update`، و**القفل الضريبي** (A2-1): لا ترحيل ولا فكّ ترحيل بتاريخٍ داخل فترة كشف ض.ق.م معتمد نهائياً (`assert_no_final_vat_statement`)، والمخرج إعادة فتح الكشف للمدير بسببٍ مسجَّل. و**وسمُ الطرف على سطر ذمّته وحده**: وسمٌ على صندوقٍ أو مصروفٍ أو مخزون يُرفض (`foreign_partner_tag_rows`) لأن `partner_posted_balance` يجمع أسطر الطرف بلا فلتر حساب.
إلغاء الترحيل عبر `unpost_document` — ويمرّ بحرّاس الفترة نفسها (`validate_fiscal_period` + `run_tax_period_guards`) بتاريخ المستند قبل أن يعكس شيئاً: الحذف من شهر مُقفَل تعديلٌ عليه كالإضافة. القيد المرحّل لا يُعدَّل (`accounting/models.py` — حارس في `JournalHeader.save`) — الحل قيد عكسي. الاستثناء الوحيد **نصّ الوصف** حين تُعدَّل ملاحظة مستندٍ مرحَّل اشتُقّ منها (`core/posted_text.py` ← `accounting/services.py` (`rewrite_journal_texts`)): عمود الوصف وحده، مسجَّلاً في `AccountingAuditLog`.
الفترات المالية تُنشأ شهرية افتراضياً (`create_fiscal_year`) **من تاريخ بدء السنة المالية — أوّل كانون الثاني افتراضاً ولا يلزم أن يكون** (#213-أ)، **ولا تتقاطع** (`assert_no_period_overlap`)، وإعادة فتح فترة مغلقة تشترط سبباً يُحفظ في `AccountingAuditLog` — هي الاستثناء المُعلَن الوحيد من القفل.

**صنفٌ أو طرفٌ غير نشط لا يدخل مستنداً تجارياً جديداً**: `core/active_guard.py` (`assert_active_for_posting`) حارسٌ واحد يناديه البيع واللوجستيات عند ترحيل الفاتورة وتأكيد الطلبية وتحويل العرض/الطلبية — ويُعفي المرتجعات وتسليم/استلام المرحَّل والجرد والتحويلات والسندات والشيكات والإشعارات وإعادة الترحيل الآلية، ولا يُنادى من `post_journal` ولا `record_stock_movement`. وسياستا «الرصيد السالب» و«فاتورة البيع بخسارة» ثلاثيتان (سماح · حفظ كمسودة ومنع الترحيل · منع)، قاعدتهما في `sales/models.py` (`SalesSettings.policy_blocks`) وحدها.

المخالفات التاريخية (كتابة قيود مباشرة متجاوزةً `post_journal`) **عولجت في المرحلة 2** — كل الكتابة الخارجية الآن عبر `accounting/api.py`، ويحرسها عقد `no-direct-accounting-models` في `.importlinter`.

### 4. المخزون
`quantity_on_hand` لا يتغيّر إلا عبر `inventory/services.py` (`record_stock_movement`) و`inventory/services.py` (`_recompute_product_stock`). أمّا `Product.avg_cost` فكُتّاب وقت التشغيل له (كل حركة، والاستلام، وإعادة تقييم التكلفة المستوردة، ومساعد/أمر المزامنة) — `inventory/services.py` (`record_stock_movement`)، و`inventory/services.py` (`_recompute_product_stock`)، و`logistics/domain/landed_revaluation.py` (`apply`)، و`inventory/services.py` (`sync_avg_cost_from_layers`) (وعبرها `inventory/management/commands/sync_avg_cost_from_layers.py` (`Command`)) — يضبطونها على متوسط طبقات FIFO المفتوحة عبر `inventory/fifo.py` (`derived_avg_cost`) مع الاستثناء التالي. وتستثني `inventory/services.py` (`sync_avg_cost_from_layers`) و`inventory/services.py` (`_recompute_product_stock`) و`inventory/services.py` (`record_stock_movement`) منتجاً لا تبقى له طبقة حقيقية (غير مؤقتة) عند هدف صفر، فتبقي كلفته السابقة غير الصفرية عبر `inventory/services.py` (`_keeps_cost_without_layers`) (وحالة المزامنة `skipped_no_layers`). ويكتبها خارج هذه القاعدة أمرُ الصيانة لمرّةٍ واحدة `inventory/management/commands/repair_zeroed_avg_cost.py` (`Command`): `inventory/services.py` (`repair_zeroed_avg_cost`) من لقطة حركة، و`inventory/services.py` (`set_owner_avg_cost`) بكلفةٍ يسمّيها المالك (`--set`).

**طرق تكلفة المبيعات:** عقدُ البيانات:
`SalesSettings.cogs_cost_method` (افتراض `fifo`) و`SalesSettings.cost_variance_account`،
و`Product.standard_cost`، ولقطتا `StockMovement.cogs_cost`/`cogs_method`. قائمةُ الاختيارات
(`fifo`/`avco`/`standard`/`last_purchase`) معرَّفةٌ **مرّةً واحدة** في `inventory/models.py`
(`COGS_METHOD_CHOICES`) ويقرؤها `sales` منها. يبني M1B-1 القيد من `cogs_cost`:
مدين تكلفة الطريقة، والفروقات مدينةً أو دائنةً، ودائن المخزون الفعلي، عبر `sales/services/calc.py` (`_build_cogs_journal_line_dicts`).
يكتب M1B-2 اللقطة في `inventory/services.py` (`record_stock_movement`) عبر `inventory/cogs_method.py`
(`apply_sale_cogs_snapshot`) لصرف `OUT` بمرجع `SALE`/`STOCK_ISSUE` فقط؛ غياب التكلفة المعيارية أو شراء سابق يعيد FIFO مع تحذير. وتختار طريقة الشركة استهلاك الطبقات لكل صادر: تناسبياً في AVCO وبترتيب الورود في غيره؛ ويحمل الصادر غير البيعي تحت AVCO الوسم `cogs_method='avco'` مع `cogs_cost` بقيمة NULL.

**وسطحٌ عامٌّ يكتب كمياتٍ لا مالاً (K3):** `StocktakeCountView` في `docshare/views.py`
(`GET|POST /api/share/<token>/count/`) هو السطح الوحيد الجديد بلا مصادقة، ويعيش في
`docshare` مع بقية `AllowAny` — **لا يُضاف `AllowAny` خارج `docshare` و`store`**. الشركة
تُشتقّ من صفّ المشاركة وحده، والتوكن من `DocumentShare`، والكتابة على أسطر جردٍ **مسودّة**
داخل نطاق `StocktakeCountLink` فقط (`counted_quantity` وخاتما العدّ) تحت
`select_for_update`، ثم `updated_at` يتحرّك فيتقادم `ETag` المدير (412). لا تكلفة ولا
سعر ولا قيمة في مخرَجه (قائمة سماحٍ صريحة + أعمدةٌ لا تُحمَّل)، ولا ترحيل ولا إنشاء سطر
من المسار العامّ، وترحيلُ الجرد يُبطل كل روابطه.

### 5. ترقيم المستندات
عبر `tenants.TenantBook.get_next_number` وحده (`tenants/models.py`, `select_for_update` داخل `atomic`) — أو غلافه `accounting.services.next_document_number`. الجرد صار عليه (`inventory/services.py` — `_next_stocktake_number`). الاستثناء المتبقّي: تحويل المستودعات (`post_warehouse_transfer`) ما زال على `_next_doc_number` (MAX+1) ولم يُنقل بعد.
**وعدّادان لكل مكتبٍ في `accounting_office`** بالقفل نفسه لا بـ`MAX+1`: `ClientBookSequence` لأرقام حركات دفتر الزبون (#286)، و`FeeReceiptSequence` لأرقام إشعارات الدفعات (#283 — `{year}-{n:05d}` وفرادةُ `(tenant, receipt_number)`).

### 6. الوحدات المرخّصة
`core/modules.py` يحكم أي وحدة مفعّلة لأي شركة حسب الخطة. الوحدات المرخّصة (`import`, `import_file`, `accountant_portal`, `after_sales`, `sensitive_devices`, `hr_suite`) **ترد 404 لشركة غير مرخّصة** — لا 403.

**و`hr_suite` وحدها بابان في تطبيق واحد**: الحضور والورديات والعقود والطلبات والخدمة الذاتية مرخّصة، وسطحُ الرواتب القديم (`employees`، `payslips`، `work-logs`…) **مفتوحٌ بلا ترخيص ولا يصير مرخّصاً** — حجبُه كان سيُطفئ رواتب شركاتٍ تشتغل عليه. كل ViewSet جديد يرث `hr/suite.py` (`HrSuiteViewSetBase`) ويُسجَّل على `suite_router`، وحارسٌ في `hr/tests/test_hr_suite_org.py` يمشي على الراوتر نفسه فيسقط إن أفلت واحدٌ من الوراثة.

### 7. الترقيم (pagination)
منتجان في `core/pagination.py`:
- `EnforcedPageNumberPagination` — **إلزامي**، يُرقّم دائماً ولو لم يمرَّر `?page=`. مفروض على نقاط «الفئة أ» (حركات المخزون، القيود، فواتير البيع والشراء، الصفقات، المدفوعات) بعد P0-5، وعلى قائمة المتجر العام (`store/views.py`) لأنها كتالوج ينمو بلا حدّ خلف نقطة **مجهولة**.
- `OptionalPageNumberPagination` — **opt-in** (الافتراضي العام): بلا `?page=` يُرجع كل الصفوف. يبقى مقصوداً للقوائم المنسدلة والـautocomplete.

### 8. فلترة التاريخ على أعمدة الوقت — لا `__date` أبداً
`created_at__date=X` تُترجَم في MySQL إلى `DATE(CONVERT_TZ(created_at,'UTC','Asia/Hebron'))`، و`CONVERT_TZ` بمنطقةٍ مُسمّاة تحتاج جداول `mysql.time_zone` مُحمَّلة — **وهي فارغة على خادم الإنتاج**، فتُعيد `NULL` ⇒ الشرط لا يطابق صفاً واحداً ⇒ الشاشة فارغة بلا خطأ ولا أثرٍ في اللوج. هكذا اختفى سجلّ النشاط بالكامل (١٣٤٤ صفاً في الجدول وصفرٌ على الشاشة)، ومعه عدّاد حدود الخطط الذي كان يرجع صفراً فلا يُنفَّذ حدّ.

المصدر الوحيد: `core/date_ranges.py` — `filter_local_date_range(qs, 'created_at', date_from=…, date_to=…)` يحسب حدود اليوم المحلي في بايثون ويقارن بها مباشرةً (`>= بداية اليوم` و`< بداية الغد`). لا اعتماد على إعداد الخادم، **والفهرس على العمود يبقى مستعملاً** بينما `DATE(CONVERT_TZ(...))` يُلغيه. ومعه `resolve_preset` لأسماء المدى الجاهزة (`today`/`yesterday`/`week`/`month`/`quarter`/`year`/`all`) — **والأسبوع يبدأ السبت**.

على `DateField` (مثل `movement_date` و`transaction_date`) لا مسألة: `TruncMonth`/`TruncWeek` عليها لا تمرّ بـ`CONVERT_TZ`. والحارس ساكن بالضرورة — `core/tests/test_date_ranges.py` يمسح كود المشروع بحثاً عن `__date` على عمود `DateTimeField`، لأن المجموعة تعمل على SQLite حيث `__date` تعمل تماماً فلا اختبارَ ديناميكيّ يكشف الانهيار.

