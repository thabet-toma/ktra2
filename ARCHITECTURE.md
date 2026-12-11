# ARCHITECTURE — K.T.R.A

> خريطة معمارية مضغوطة، مبنية على قراءة الكود مباشرةً بتاريخ 2026-08-11.
> **عند تعارض هذا الملف مع الكود، الكود هو المرجع.**
>
> **كيف تُستخدم:** اقرأ هذا الملف + `docs/modules/<الموديول المعني>.md` فقط.
> `docs/history/PROJECT_MAP.md` سجلّ تاريخي للمهام — لا يُقرأ افتراضياً.

## نظرة عامة

منصة ERP عربية متعددة الشركات (multi-tenant): محاسبة، مبيعات، مشتريات واستيراد، مخزون، رواتب، وبوابة محاسب خارجي.
Backend: Django 6.1.1 + DRF 3.18 على MySQL 8.4 (إنتاج) / SQLite ذاكرة (اختبار).
Frontend: React 19 + TypeScript + Vite في `frontend_v2/` (بلا `src/`).
كل الـAPI تحت `/api/`، ومصادقة `TokenAuthentication` + `SessionAuthentication`.

## الـApps

الأسطر = Python بدون `migrations/`. «كود» = بدون ملفات الاختبار.
**الأرقام مقرَّبة للمئة ومولَّدة** (`python manage.py sync_docs`) — قيمتها ترتيبية
لا محاسبية. عمود «المسؤولية» مكتوب بيد ولا يمسّه التوليد.

<!-- AUTO:apps_table:START -->
| App | المسؤولية | كود | اختبار | مسار الـAPI |
|---|---|---:|---:|---|
| `logistics` | الاستيراد والمشتريات: صفقة ← شحنة ← تخليص ← نقل ← فاتورة دولية + التكلفة المستوردة، و**مرتجعا الشراء (إرسالية للمخزون، فاتورة للمال) وتسويتهما** | 37,600 | 44,400 | `/api/logistics/` |
| `accounting_office` | موديول مكتب المحاسبة الجديد (#271–#272): زبون المكتب وبطاقته الضريبية وجهاته وسجلّ الإعدادات والمحلّل الواحد، **وأدوارُ المكتب الأربعة والموظف المسؤول** (رؤيةٌ ومبالغُ بمصدرٍ واحد خادمي) — **وحدة مرخّصة**، و**خدماتُ المكتب وباقاتُه ودورياتُ الزبون المؤرَّخة** (#273)، و**لائحةُ مواعيد المنصّة والمحرّك النقيّ للمواعيد والتقويم المحسوب** (#274)، و**الالتزاماتُ والشغلاتُ المحفوظة وشاشةُ «اليوم» ومحرّكُ «حدّث المكتب ليوم X»** (#275)، و**التأخيرُ بدرجتين والتنبيهاتُ الداخلية وجرسُها** (#276)، و**تعديلُ المكتب على اللائحة والتمديدُ والتزاماتُ المكتب والأحداث** (#277)، و**قائمةُ الأوراق الشهرية والسنوية وشبكةُ الأشهر وحالاتُها الأربع وملفاتُها ومددُ الحفظ** (#278)، و**متابعةُ استحقاق الرواتب: نسختا اللائحة v2/v3 ونصفُ السنويُّ وإعدادُ بنودها ودوريةُ خدمتها وبنودُ أوراقها** (#279)، و**التذكيراتُ و«جاهز للإرسال»: إذنُ الجهة ونصوصُ المكتب وسجلٌّ إلحاقيٌّ وإيقاعٌ يُحسب عند القراءة وتصعيدٌ بعد الحدّ** (#280، الجزء الأول)، و**المواعيدُ مع الزبون وتذكيرا الموعد والموعد الرسميّ القريب: نوافذُ من اليوم لا عدّادات، وبندٌ واحدٌ لكل (زبون، فترة)** (#281)، و**أتعابُ المكتب: الاشتراكُ بسعرٍ مؤرَّخ وأسعارُ خدمات الزبائن والمسودّاتُ الشهرية واعتمادُها وتنبيهُ الثلاثة أيام** (#282، الأجزاء أ١ وأ٢/١ — والفاتورةُ الورقيةُ وترقيمُها وحقولُها القانونيةُ وإشعارُها الدائنُ منشورة، وشاشةُ المسودّات في أ٢/٢)، و**إشعارُ الدفع — مركَّبٌ على «موعد رسمي قريب»: أسطرٌ موقَّعةٌ بالاتجاه ومجموعٌ وألوانٌ ثابتة، وورقةُ `docshare` ملوّنة** (#285)، و**تقاريرُ دفتر الزبون (#288، الجزء أ — الخادم): سبعةُ أنواعٍ محسوبةٍ من القائم بلا هجرةٍ — قبضٌ ودفعٌ على أصول الشجرة البسيطة، وإيراداتٌ ومصاريف، وذممٌ بالطرفِ من منظوره، وميزانُ مراجعةٍ وربحٌ وخسارةٌ وميزانيةٌ وكشفُ حسابٍ بعلامة «نسخة عمل» وقَصِّ فترة العهد المزدوج معلَناً**، و**الدفعاتُ و«اللي عليه» وكشفُ الحساب: تخصيصُ الأقدمِ أوّلَاً، ورصيدٌ دائنٌ مشتقٌّ يُستهلك بتخصيصٍ جديد، وشطبٌ بصاحب المكتب وحده، وترقيمُ إشعارٍ بعدّادٍ مقفول** (#283، الأجزاء أ وب — الدفعاتُ و«اللي عليه» وكشفُ الحساب، وإشعارُ القبض المرقّمُ ورابطُ الكشف)، و**القيدُ التلقائيُّ للدفعات والشطب في دفاتر المكتب (#284، الجزء أ — الخادم): `office_fee_payment`/`office_fee_writeoff` عبر `post_journal` بحسابٍ لكل طريقة دفعٍ يُضبط كودُه في الإعدادات، ووسمُ الطرف على سطر الذمّم وحده، وشيكٌ واردٌ بحالة مسودّة برقم الإشعار، والذرّيةُ تُرجع الدفعةَ كلَّها عند فشل القيد — وقيودُ الفاتورة والإشعار الدائن في أ٢**، و**لوحةُ صاحب المكتب (#289): «على الناس» من دالّة «اللي عليه» الواحدة، و«متأخّرٌ علينا»، وجدولُ الموظفين بالاحمرار على عتبتين من السجلّ، و«بانتظارك» باعتماد الكل، وتحويلُ الزبون** | 32,200 | 32,800 | `/api/accounting-office/` |
| `platform_ops` | عمليات المنصة: فحص صحة دفاتر الشركة المعتمد، وإسناد موظفي المنصة ونقلهم حسب الطاقة، وإدارة الخدمة واشتراكاتها، ودورة أوامر العمل (طابور ← نقل حالة ← تسليم ← مراجعة) مع كتالوج وحدات خدمة بنسخٍ مؤرَّخة ودفتر استخدامٍ لا يُعِدّ إلا بعد الاعتماد، وسياسة تقييم pilot بمحاور 40/30/20/10 ومحفظة عملياتية (راتب وعمولة اكتساب) بإغلاقٍ شهري idempotent، واجتماعاتُ المنصّة بدفتر حضورٍ مستقلٍّ عن دوام `hr` (دخولٌ ضمن نافذة، واعتذارٌ يبتّ فيه المدير)، و**اجتماعاتُ المتقدّمين قبل التوظيف** بدفترٍ ثالثٍ منفصلٍ عنهما: حاضرٌ متقدّمٌ أو اسمٌ حرّ، وملاحظةٌ على كلّ حاضرٍ في كلّ اجتماع، **وشبكةُ حضورٍ** صفُّها شخصٌ وعمودُها اجتماعٌ تُقرأ نظرةً واحدةً وتُصدَّر CSV، **وصفحةُ متابعةٍ عامّةٌ للمتقدّم** على رابط الإعلان نفسِه يفتحها برقم التتبّع وهاتفه فيقرأ حالتَه واجتماعَه ورسائلَ الفريق ويردّ عليها — **وحدة منصة غير مرخصة للشركات، ولا payroll قانوني فيها** | 24,100 | 25,700 | `/api/platform/ops/` · `/api/my-agent/` |
| `core` | طبقة مشتركة: عزل الشركة، الصلاحيات، التقارير، الوحدات المرخّصة وحدود الخطط **وأسعارها**، الداشبورد، المساعد الذكي | 21,200 | 15,000 | `/api/` (متفرّق) |
| `accounting` | دفتر الأستاذ: شجرة الحسابات، القيود، الشيكات، البنوك، الفترات المالية، العملات، الضريبة | 17,500 | 10,700 | `/api/accounting/` |
| `sales` | دورة البيع (عرض ← طلبية ← فاتورة ← تسليم ← تحصيل) + سندات صرف المورّدين | 16,100 | 18,500 | `/api/sales/` |
| `inventory` | المنتجات والمستودعات و`StockMovement` (المصدر الوحيد للرصيد) وطبقات كلفة FIFO (`fifo.py` — والمتوسّط مشتقٌّ منها للعرض) والأرقام التسلسلية وحالة المخزون وحدود التجديد وروابط عدّ الجرد العامة (`StocktakeCountLink`) | 12,200 | 14,300 | `/api/inventory/` |
| `after_sales` | بطاقات الكفالة وأوامر الصيانة — **وحدة مرخّصة**، ولبطاقة الكفالة صفحة تحقق **عامة بلا مصادقة** يفتحها الزبون بمسح QR (#237) | 8,000 | 12,100 | `/api/after-sales/` · `/api/w/` |
| `hr` | الموظفون والرواتب والحضور الجغرافي والورديات والعقود والطلبات والسلف والخدمة الذاتية | 7,700 | 4,500 | `/api/hr/` |
| `employee_ops` | متابعة الموظفين: المهامّ والنقاط والتوظيف الآمن (تقديمٌ عام وسيرةٌ محميّة) — **وحدة مرخّصة، معزولة** | 5,700 | 5,500 | `/api/employee-ops/` |
| `docshare` | مشاركة المستند برابط عام: صفحة **بلا مصادقة** يفتحها الزبون **أو المورّد** (‏HTML خادمي بوسوم Open Graph لمعاينة واتساب) + قبول/رفض عرض السعر منها، وعدّ جردٍ JSON لموظف المستودع (K3)، وورقة «إشعار دفع» تُبنى من التزامات مكتب المحاسبة (#285)، وورقةُ «فاتورة الأتعاب» (#282/أ٢/١)، وإشعارُ القبض وكشفُ الحساب (#283/ب)، وتقريرُ دفتر الزبون (#288/ب-١) بجدولٍ محسوبٍ يُطبع من المتصفح، ونسخةُ بيانات المكتب وبيانُ أسماء زبائنه (#290) بجمهورٍ داخليّ، و«مرتجع إرسالية» كمياتٍ بلا أسعار (PRET-M5f). خمسة وعشرون نوعاً بأربعة جماهير وخمسة مفاتيح صلاحية | 5,600 | 3,700 | `/s/` · `/api/share/` · `/api/document-shares/` |
| `tenants` | تعريف الشركة وعزلها: الأعضاء، الأدوار، الفروع، دفاتر الترقيم، إقلاع شركة جديدة | 3,800 | 3,200 | `/api/tenants/` |
| `accountant_portal` | بوابة محاسب قانوني خارجي يخدم عدة شركات: ارتباطات، مراجعة، فترات ضريبية — وفوقها **طبقة مكتب** بنطاق `accountant=` لا `tenant=`: زبائن المكتب (ولو لم يكونوا شركات على المنصة) وبرامجه ومواعيده ومستنداته | 3,200 | 3,200 | `/api/accountant/` |
| `store` | المتجر العام: خمس نقاط قراءة **بلا مصادقة** مُقيَّدة بـ`Tenant.store_slug`، ولوحة إدارته المصادَق عليها (مظهر · صور · حملات · منتجات متجر) | 3,100 | 4,100 | `/api/store/` |
| `crm` | نواةُ CRM كترا التسويقيّة: زبائنُ كترا المحتمَلون (محلّات) قبل أن يصيروا شركاتٍ على المنصّة — مفتاحُهم رقمُ الهاتف المطبَّع، حارسُ ملكيةٍ يمنع عمل موظّفين على عميلٍ واحد، سجلُّ تواصلٍ لا يُحذَف، ونقلٌ رسميٌّ بسببٍ مكتوب، وستاتستكسُ كلِّ رقمٍ مجمَّعةٌ في الخادم (تواصلٌ فعليٌّ لا كلُّ صفٍّ في السجلّ). **وحدةٌ داخليّة لموظّفي كترا أنفسِهم لا للشركات** | 1,800 | 2,000 | `/api/platform/crm/` |
| `partners` | بطاقة الطرف الموحّدة (عميل/مورّد/…) وحساباتها البنكية وربطها بشجرة الحسابات | 1,700 | 1,700 | `/api/partners/` |
| `import_file` | ملف الاستيراد: قائمة تحقّق مستندات ومهامّ لكل صفقة، ترسو على الصفقة أو على شحنتها — **وحدة مرخّصة، محايدة مالياً بالكامل** | 800 | 1,000 | `/api/import-file/` |
| `realestate` | العمارات والوحدات وعدادات الكهرباء | 600 | 0 | `/api/realestate/` |
| `device_registry` | سجل الأجهزة الحساسة — **وحدة مرخّصة، محايدة مالياً بالكامل** | 600 | 500 | `/api/devices/` |
| `bridge` | جسر مزامنة Firestore القديم (`FirestoreMirrorDoc`) | 600 | 500 | `/api/mapper/` |
<!-- AUTO:apps_table:END -->

## مخطط الاعتماديات

```
                    ┌──────────┐
                    │ tenants  │  ← بلا اعتماديات على apps أخرى
                    └────▲─────┘     (يصحّ استيراده من الجميع بلا دورة)
                         │ الكل
     ┌───────────────────┼───────────────────┐
     │                   │                   │
┌────┴─────┐      ┌──────┴──────┐     ┌──────┴──────┐
│ partners │◄─────│ accounting  │◄────│  inventory  │
└────▲─────┘      └──────▲──────┘     └──────▲──────┘
     │                   │  ▲                │
     │            ┌──────┴──┴────┐           │
     └────────────│    sales     │───────────┘
                  └──────▲───────┘
                         │  (SupplierPayment)
                  ┌──────┴───────┐
                  │  logistics   │──► accounting · inventory · partners
                  └──────────────┘

hr · accountant_portal · after_sales · core  ──►  accounting (+ غيره)
platform_ops ──► core · tenants · sales · partners · inventory · hr
accounting_office ──► core · tenants   ← لا شيء يستورده بعد (#271–#277)
```

**`accounting` هو الـgod module**: مستورد مباشرةً من `sales`, `logistics`, `inventory`, `partners`, `hr`, `tenants`, `accountant_portal`, `core`.
`sales/models.py` و `logistics/models.py` يستوردان `Account/JournalHeader/TaxRate` كـFKs على مستوى الوحدة — أي تغيير سكيمة يموّج في migrations أربعة apps.

**ISSUE #86:** `accountant_portal` صار يستورد `partners.models.Partner` مباشرةً
(طبقةُ المكتب القديمة، **أُزيلت في `#291`**) — زبون مكتب المحاسبة صار طرفاً لا سجلّاً
منفصلاً. الاتجاه يبقى وحيداً: `partners` لا يستورد `accountant_portal` بكود
حقيقي أبداً — حقلا `Partner.engagement`/`Partner.managed_tenant` **أُزيلا في `#291`**، وكانا مراجع نصّية
(`'accountant_portal.AccountantEngagement'`) يحلّها جانغو عبر سجلّ الـapps لا
استيراداً فعلياً، فلا دورة اعتماديات.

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

## أين أبدأ؟

| المهمة | اقرأ | ابدأ من |
|---|---|---|
| فاتورة بيع: إنشاء/ترحيل/إلغاء ترحيل | `modules/sales.md` + `modules/accounting.md` | `sales/services/` (`post_sales_invoice`), `sales/views.py` |
| قيد محاسبي أو شجرة حسابات | `modules/accounting.md` | `accounting/services.py` (`post_journal`) |
| شيكات / بنوك / مطابقة | `modules/accounting.md` | `accounting/services.py` (`transfer_cheque`), `accounting/services.py` (`INCOMING_TRANSITIONS`) |
| صندوق نقدي: إنشاء/كشف/تحويل/جرد | `modules/accounting.md` §الخزينة | `accounting/services.py` (`create_cash_box`, `cash_box_statement`), `frontend_v2/components/finance/CashBoxList.tsx` |
| «من أي صندوق يُدفع؟» | `modules/accounting.md` §الخزينة | `accounting/services.py` (`resolve_cash_account`), `frontend_v2/utils/cashBox.ts` |
| حركة مخزون أو تكلفة | `modules/inventory.md` | `inventory/services.py` (`record_stock_movement`) |
| أرقام تسلسلية | `modules/inventory.md` | `inventory/serials.py` |
| «ما هذا الرقم؟» — مسح باركود/سيريال/IMEI | `modules/core.md` + `modules/frontend.md` | `core/scan.py` (`resolve_scan`), `frontend_v2/components/shared/ScanLookupPanel.tsx` |
| رحلة استيراد / مرحلة صفقة | `modules/logistics.md` | `logistics/domain/stages.py` (`advance_deal_stage`) |
| التكلفة المستوردة (landed cost) | `modules/logistics.md` | `logistics/landed_cost.py` |
| فاتورة شراء ومرتجعاها: إرسالية للمخزون (GRR) وفاتورة للمال وتسويتهما | `modules/logistics.md` | `logistics/services.py` (`create_purchase_return`, `post_purchase_return`), `logistics/domain/goods_returns.py` (`post_goods_return`) |
| عميل/مورّد وربطه بالحسابات | `modules/partners.md` | `partners/views.py`, `partners/signals.py` |
| رواتب ومسير وسلف | `modules/hr.md` | `hr/payroll.py` (`compute_payslip`), `hr/contracts.py` (`effective_terms`) |
| حضور وانصراف وورديات | `modules/hr.md` | `hr/attendance.py` (`recompute_attendance_day`, `evaluate_punch`) |
| إجازات وطلبات واعتمادها | `modules/hr.md` | `hr/leave.py` (`leave_balance`), `hr/requests.py` (`approve`) |
| شركة جديدة / أعضاء / أدوار | `modules/tenants.md` | `tenants/services.py` (`create_company`), `tenants/company_templates.py` (`COMPANY_TEMPLATES`) |
| صلاحيات | `modules/tenants.md` | `core/access.py` |
| محاسب خارجي / ارتباطات | `modules/accountant_portal.md` | `accountant_portal/services.py` |
| موديول مكتب المحاسبة الجديد (#271–#283، الأجزاء الأولى) — بخدماته وباقاته وخدمات زبائنه ومواعيده والتزاماته وشغلاته وتنبيهاته وأوراقه واستحقاق رواتبه وتذكيراته وأتعابه ودفعاته: زبون المكتب وبطاقته وإعداداته وأدواره ومسؤوله، **ودفترِ زبونه (#286) — وهو لا يمرّ بمحرّك القيود العام (`post_journal`/`JournalHeader`/`JournalLine`): دفترُ منشأةِ الزبون سجلٌّ يملكه المكتب عن غيره، وإدخالُه في دفتر الشركة يضع أرصدةَ منشآتٍ غريبة في ميزانها وإقرارها؛ استثناءٌ موثَّقٌ في `docs/decisions/client_books.md` ويحرسه مسحُ `ast`** | `modules/accounting_office.md` | `accounting_office/services.py` (`resolve_setting`, `visible_clients`, `visible_contacts`, `mask_amounts`, `frequency_on`, `suggest_frequency`, `client_deadlines`, `calendar_context`, `refresh_office`, `today_payload`, `submit_obligation`, `set_obligation_amount`, `_generate_late_alerts`, `alerts_payload`, `set_rule_override`, `clear_rule_override`, `keep_rule_override`, `_recompute_obligations`, `extend_obligation`, `record_client_event`, `custom_rules_payload`, `rule_applies`, `_assert_payroll_frequency`, `_document_items_for`, `_generate_document_rows`, `set_contact_consent`, `render_reminder_body`, `_reminder_candidates`, `ready_to_send_payload`, `_generate_reminder_alerts`, `_generate_fee_drafts`), `accounting_office/client_books.py` (`create_book`, `create_entry`, `reverse_entry`, `change_kind`, `pending_entry_payload`, `entry_row`, `opening_is_locked`, `update_settings`), `accounting_office/fees.py` (`generate_fee_drafts`, `subscription_on`, `approve_fee_draft`, `approve_all_fee_drafts`, `cancel_fee_draft`, `draft_row`, `subscription_row`, `extra_row`, `service_price_row`, `set_client_service_price`), `accounting_office/payments.py` (`client_due`, `client_due_tax_note`, `invoice_summaries`, `next_receipt_number`, `create_payment`, `apply_open_credit`, `write_off_fee_draft`, `payments_payload`, `ledger_payload`), `accounting_office/book_reports.py` (`report_payload`, `available_reports`, `period_for`, `fiscal_year_start`, `double_entry_start`, `_trial_balance`, `_balance_sheet`, `_vat`), `accounting_office/book_imports.py` (`import_tree_and_balances`, `template_bytes`), `accounting_office/deadlines.py` (`compute_deadline`, `periods_for`, `service_periods`), `accounting_office/settings_registry.py` (`SETTINGS_REGISTRY`, `PAYROLL_OBLIGATION_CHOICES`, `REMINDER_TYPE_CHOICES`, `FEE_METHOD_CHOICES`), `accounting_office/management/commands/refresh_accounting_offices.py`, `core/access.py` (`ROLE_DEFAULTS`, `OFFICE_MANAGER_ROLE`), `core/activity.py` (`register_document_history_guard`) |
| تنبيهُ تأخيرٍ داخليّ: مَن يستلمه، ومتى يُولَّد، ولماذا لا يتكرّر | `modules/accounting_office.md` §التأخير بدرجتين والتنبيهات والجرس | `accounting_office/services.py` (`_badge_keys`, `_generate_late_alerts`, `_alert_recipient_ids`, `alerts_payload`, `mark_alert_seen`), `accounting_office/models.py` (`OfficeAlert`), `frontend_v2/components/accounting-office/OfficeAlertsBell.tsx` |
| موعدُ التزامٍ محسوب: من أين تاريخه، ولماذا أُجّل، وهل هو «تقديري» | `modules/accounting_office.md` §لائحة المواعيد والمحرّك والتقويم | `accounting_office/deadlines.py` (`compute_deadline`, `service_periods`), `accounting_office/models.py` (`DeadlineSchedule`, `DeadlineRule`), هجرة البيانات `accounting_office/migrations/0004_deadline_schedules.py` |
| التزامٌ محفوظ: من ولّده، ولِمَ تاريخُه لا يتغيّر، وكيف تُقرأ حالته | `modules/accounting_office.md` §الالتزامات والشغلات ومحرّك «حدّث المكتب» | `accounting_office/models.py` (`PeriodTask`, `Obligation`, `OfficeRefreshRun`), `accounting_office/services.py` (`_deadline_items`, `refresh_office`, `ensure_office_refreshed`, `obligation_row`) |
| تعديلُ المكتب على سطر لائحة، أو تمديدُ التزام، أو حدثٌ («صار حدث»): أين يُخزَّن، وكيف يُعاد الحساب، وأيُّ تنبيهٍ يخرج | `modules/accounting_office.md` §تعديل المكتب على اللائحة والتمديد والتزامات المكتب والأحداث | `accounting_office/models.py` (`OfficeRuleOverride`, `OfficeCustomRule`, `ClientEvent`, `ObligationDateChange`), `accounting_office/services.py` (`set_rule_override`, `_recompute_obligations`, `_apply_platform_updates`, `extend_obligation`, `record_client_event`), هجرة البيانات `accounting_office/migrations/0007_office_rule_override.py` |
| قيدُ فاتورةٍ أو دفعةٍ أو شطبٍ أو إشعارٍ دائنٍ في دفاتر المكتب: بأيّ حسابٍ، ومن يُنشئ الطرفَ، ولماذا تُرجع الفاتورةُ والدفعةُ كلُّهما عند فشل القيد | `modules/accounting_office.md` §القيد التلقائي للدفعات والشطب | `accounting_office/office_journal.py` (`post_payment_journal`, `post_writeoff_journal`, `partner_for`, `journal_entry_ids`), `accounting/api.py` (`ensure_incoming_cheque`) |
| تقارير | `modules/core.md` | `core/reports/` (`run_report`), `core/reports_api.py` |
| عزل الشركة / حلّ الـtenant | `modules/core.md` + هذا الملف §1 | `core/tenant_utils.py` (`get_tenant`) |
| صلاحيات / وحدات مرخّصة / كاش | `modules/core.md` | `core/access.py`, `core/modules.py` |
| مشاركة مستند برابط عام / معاينة واتساب | `modules/docshare.md` | `docshare/services.py` (`create_share`), `docshare/documents/` (`DOC_TYPES`) |
| استبدال الجهاز تحت الكفالة: سطر `replaces_device` ونتيجة «استُبدل» وتبديل الوحدتين عند التسليم (#245) | `modules/after_sales.md` | `after_sales/service_orders.py` (`replacement_blocker`, `complete_replacement`), `inventory/serials.py` (`swap_sold_unit`, `assert_no_defective_units`), `sales/views.py` (`unpost_invoice`) |
| كفالة الإصلاح: بطاقة `source=repair` عند التسليم وحكمها وطباعتها (#244) | `modules/after_sales.md` | `after_sales/service_orders.py` (`repair_warranty_decision`, `apply_repair_warranty`, `intake_verdict`), `after_sales/certificates.py` (`LAYOUT_REPAIR`, `single_card_layout`), `frontend_v2/components/aftersales/RepairWarrantyPrint.tsx` |
| تمديد كفالة التاجر بأيام الصيانة عند التسليم ومعاينته (#243) | `modules/after_sales.md` | `after_sales/service_orders.py` (`delivery_effects`, `apply_shop_days_extension`), `after_sales/views.py` (`ServiceOrderViewSet.delivery_effects`), `frontend_v2/utils/warranty.ts` (`warrantyShopDaysLine`) |
| مصير الجهاز المعطوب بعد الاستبدال (#246) | `modules/after_sales.md` | `after_sales/service_orders.py` (`set_returned_unit_state`), `after_sales/views.py` (`ServiceOrderViewSet.returned_unit`), `inventory/serials.py` (`restock_defective_unit`), `core/reports/after_sales.py`, `frontend_v2/components/aftersales/ReturnedUnitBox.tsx` |
| ورقة إحالة الكفالة إلى الوكيل (#241) | `modules/after_sales.md` | `after_sales/certificates.py` (`LAYOUT_REFERRAL`), `after_sales/views.py` (`WarrantyCardViewSet.referral_slip`), `after_sales/services.py` (`mark_card_referred`) |
| طباعة شهادة الكفالة A5 وسحب البطاقة اليدوية (#238) | `modules/after_sales.md` | `after_sales/certificates.py` (`certificate_context`), `after_sales/views.py` (`WarrantyCardViewSet.print_certificate`), `tenants/letterhead.py` (`company_card`) |
| صفحة التحقق العامة من الكفالة (QR) وحلّ الرمز الممسوح (#237) | `modules/after_sales.md` | `after_sales/public_views.py` (`WarrantyVerifyPublicView`), `after_sales/verify.py` (`public_view_model`, `resolve_scan`) |
| معاينة رابط إعلان وظيفة على فيسبوك/واتساب | `modules/platform_ops.md` | `platform_ops/public_hiring/views.py` (`PublicJobPageView`), `platform_ops/services.py` (`job_public_url`) |
| متابعةُ المتقدّم لطلبه برقم التتبّع (#215) | `modules/platform_ops.md` | `platform_ops/public_hiring/views.py` (`PublicApplicantTrackView`), `platform_ops/services.py` (`resolve_applicant_tracking`) |
| أي شاشة أو خدمة في الواجهة | `modules/frontend.md` | `frontend_v2/services/restApi.ts` |
| «الوضع السهل» — قناع الواجهة المبسّطة | `modules/frontend.md` + `modules/tenants.md` | `frontend_v2/utils/uiMode.ts`, `core/access.py` (`user_ui_mode`) |
| نافذة عائمة (سحب/تحجيم) أو موضع شريط الإجراءات | `modules/frontend.md` §T-WIN | `frontend_v2/utils/windowGeometry.ts`, `frontend_v2/components/kit/KitFloatWindow.tsx`, `frontend_v2/components/layout/ActionBarRail.tsx` |
| مسودّة مستند محلية (ما كُتب لا يضيع) | `modules/frontend.md` §مسودّات المستندات | `frontend_v2/utils/documentDraft.ts`, `frontend_v2/hooks/useDocumentDraft.ts` |
| **أين نقطة الـAPI؟** | — | `docs/API_INDEX.md` (مولَّد — كل النقاط ← الـView ← الملف) |

## الاختبارات

```bash
python -m pytest <app>/tests -q      # الحلقة الداخلية أثناء التعديل
python -m pytest -q -n auto          # البوابة قبل أي commit (‎~80ث؛ ‎~114 تسلسلياً)
```
> العدد لا يُكتب في الوثائق — يتغيّر مع كل اختبار يُضاف، ومكانه خرج الأمر نفسه.

- **pytest هو المُشغّل لا `manage.py test`.** الأخير يكتشف أصناف `TestCase` وحدها، و253
  اختباراً هنا مكتوبة دوالَّ على مستوى الوحدة فلا يراها (‎18% من المجموعة تبدو خضراء وهي لم
  تعمل). قِيس أن pytest مجموعةٌ فائقة تماماً — بفرق صفر بمقارنة معرِّفات الاختبارات.
- **البوابة لا تُقسَّم بحسب الموديول.** `accounting` مستوردة من ثماني apps، وتعديلٌ في app
  يُسقط اختبارات غيرها روتينياً هنا — جلسةٌ واحدة أعطت مثالين: تعديل نموذج في `logistics`
  أسقط اختباراً في `core`، وكنسةٌ في `accounting/services.py` أسقطت ثمانية اختبارات شيكات.
  «شغّل موديولك فقط» كان سيمرّر الاثنين. التقسيم للحلقة الداخلية السريعة وحدها.
- `core/test_settings.py`: SQLite في الذاكرة، `DummyCache`، هجرات معطّلة (`run_syncdb`)،
  وتهشير MD5 — كلّها سرعةٌ بلا تنازل عن الصحة. الإنتاج يبقى على PBKDF2.
  **والهجرات تُحرَس في خطوةٍ مستقلّة من CI** لأن المجموعة لا تشغّلها: `makemigrations --check
  --dry-run` ثم `migrate --noinput` على ملف SQLite جديد، بالإعدادات نفسها مع
  `KTRA_MIGRATIONS_DB=<مسار الملف>` الذي يُعيد الهجرات (`core/test_settings.py`).
- `pytest.ini` يجمع كل `<app>/tests`؛ يحرس اكتمالَ قائمته `core/tests/test_docs_freshness.py`
  بعد أن سقطت منها ثلاث apps فغابت عن CI بصمت. CI تشغّل pytest تسلسلياً تحت `coverage`
  (‎`-n auto` يحتاج تركيب تغطية موزَّعة، ولا يستحقّه زمنٌ صار مقبولاً بعد المُجزِّئ السريع).
- **الإنفاذ آلي لا طوعي:** CI تعمل على `main` و`newktra` (كانت على `main` وحده وهو متوقف
  منذ 2026-07-19). وهي تثبّت `requirements.txt` أي Django 6.1.1 على Python 3.12 —
  نسخةَ الإنتاج نفسها. **CI هي البوابة الآلية الوحيدة الآن** بعد حذف سكربت النشر
  (2026-08-12): لم يعد في المستودع أي مسار نشر آلي إلى الإنتاج (`ktra-pro.tech`).

## اصطلاحات

- الـmodels/views/serializers/services في **جذر كل app** (`sales/views.py`) — لا مجلد `api/`.
- ملفات الاختبار في `<app>/tests/`.
- الوثائق: هذا الملف + `docs/modules/` (حالي) · `docs/decisions/` (قرارات) · `docs/history/` (تاريخي).
- Frontend: `frontend_v2/` مباشرةً (`components/`, `services/`, `utils/`) — بلا `src/`. الـbase client هو `services/restApi.ts`. Tailwind فقط، لا inline styles — **ونطاقُ القاعدة `frontend_v2/`**: الصفحاتُ
  المُصيَّرةُ من الخادم لزاحفٍ لا ينفّذ JavaScript (`docshare/templates/`،
  و`platform_ops/templates/platform_ops/careers/` منذ #214-أ) لا حزمةَ Vite لها
  أصلاً، فأنماطُها داخلها — و‏CSP يسمح بذلك صراحةً (`style-src 'self'
  'unsafe-inline'` في `core/security_headers_middleware.py`).

## الديون المعمارية المعروفة

| الدين | الموقع | المرجع |
|---|---|---|
| ~~قيود تُكتب يدوياً متجاوزةً `post_journal`~~ ✅ عولج (المرحلة 2) | كل الكتابة عبر `accounting.api`/`post_journal` | `docs/REFACTOR_PROMPTS.md` مرحلة 2 |
| ~~`logistics` يستورد داخليات `sales.serializers`/`partners.serializers`~~ ✅ عولج 2026-09-17 — `PartnerSerializer` كان ميتاً، والثابت انتقل | `core/payments.py` (`CHEQUE_DUE_DATE_REQUIRED`) | `docs/DEPENDENCIES.md` §6 |
| 5 نماذج دفع منفصلة | `logistics/`, `sales/`, `accounting/` | `docs/decisions/payment_model_unification.md` |
| مرفقات كحقول URL متفرّقة بلا نموذج موحّد | `logistics/models.py` | `docs/decisions/attachments_model.md` |
| ~~ملفات عملاقة~~ ✅ عولج (المرحلة 3) — الأربعة الكبرى صارت حزماً | `logistics/views/`, `sales/services/`, `logistics/serializers/`, `core/reports/` | `docs/REFACTOR_PROMPTS.md` مرحلة 3 |
| ~~اختناقات التوسّع (كاش ملفّي، ترقيم opt-in، فهارس ناقصة)~~ ✅ عولجت (المرحلة 5) — و**قِيست** في المرحلة 6: الاختناق المتبقي **واحد فقط وهو سعة الـworkers لا الكود** | `core/settings.py` | `docs/LOAD_TEST_RESULTS.md` |
| ~~القاعدة لا تُبنى من الهجرات~~ ✅ عولج 2026-08-12 — انظر الملاحظة أسفل الجدول | `core/models.py` (`SystemAttachment`) | `docs/SCALABILITY_AUDIT.md` (P0-14) |
| ~~`accountant_portal.PracticeClient` مجمَّدٌ بموعد حذف~~ ✅ **حُذف في `#291`** — زبون المكتب صار `partners.Partner` (ISSUE #86) | `accountant_portal/models.py` (هجرة `0007_delete_legacy_office_models`) | `docs/decisions/practice_client_retirement.md` |

> ### ✅ البناء من صفر يعمل — وكان مكسوراً حتى 2026-08-12
> `SystemAttachment` (`core/models.py`) كان معرَّفاً بـ**`managed = False`** —
> النموذج الوحيد كذلك في المشروع. جانغو يسجّل `core/migrations/0001_initial.py`
> مطبَّقةً `[X]` **بلا أن يُنشئ جدول `system_attachments` إطلاقاً**، والإنتاج نجا
> لأن جدوله أُنشئ يدوياً خارج جانغو.
>
> **والأخطر أن مُكتشِف الهجرات يتجاهل حقول النماذج غير المُدارة**، فحقل `tenant`
> عاش في النموذج ولم يدخل الهجرة قطّ — أي أن قلب `managed` وحده كان سيُنشئ
> جدولاً بلا عمود `TenantID`. أُصلح الأمران معاً، وتُحقّق بـ`migrate` كامل على
> قاعدة MySQL فارغة: الجدول يُبنى بأعمدته السبعة ومفتاحه الأجنبي إلى `tenants`.
>
> القلب آمن على الإنتاج لأن الهجرة مسجَّلة في `django_migrations` فلا تُنفَّذ
> ثانيةً — نفس النمط المطبَّق سلفاً على `partners` و`tenants`.
