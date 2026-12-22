# ملف التسليم

«الآن بالضبط» وحده، يُستبدل كاملاً بعد كل تذكرة وكل جولة تصليح وقبل أي توقّف (`CLAUDE.md`، السجلّات).
التاريخ السابق في `docs/agents/archive/` وgit.

## ▶ الآن بالضبط — 2026-12-22

- **تنحيف وثائق الموديولات** (`docs/decisions/module_docs_slimming.md`): DOCS-1..8 مكتملة وفي origin، وثائق فقط بلا نشر.
- **ACC-EXPIRY** (`c95e025c`): مكتملة ومنشورة 2026-12-22.
- **الجارية: تقسيم الملفات الضخمة وفكّ التشابك** (`docs/decisions/big_files_and_cycles.md`)، بطلب المالك 2026-12-22.
  البطاقة موافَقٌ عليها («موافق، ابدأ»). والمالك نائم: «لا توقف ليخلص كلشي»، فتُكمَل الدفعات 1–4 بلا
  سؤال، والدفعة 5 تنتظر قراره.
  - **مُودَعة:** SPLIT-1 وSPLIT-2 وSPLIT-3 (الدفعة 1 كاملة، بوّابتها الكاملة خضراء). **الجارية:** نشر الدفعة 1 (`deploy-split.sh` في الـscratchpad)، وتنفيذ SPLIT-4 بالتوازي.
  - الموجزات الجاهزة في الـscratchpad: `brief-split-4.txt` إلى `brief-split-7.txt`، و`brief-cycle-1.txt` إلى `brief-cycle-3.txt`.
- **مؤجّلة حتى يطلبها المالك: ACC-EXPIRY-2** (عالية: صلاحيات؛ مراجعان متوازيان وبوّابة كاملة ثم نشر). القرار محسوم
  («اسمح بهدول بس»)، ولم يُكتب موجزها ولا كودها. البطاقة: نفسها في `docs/decisions/module_docs_slimming.md`.
  - **السلوك:** مدير شركةٍ انتهى اشتراكها يوقف المحاسب (`suspend`) ويلغيه (`revoke`) وحدهما. الدعوة والموافقة والرفض
    والاستئناف والنطاق تبقى ممنوعة. وفحوص الوحدة و`admin.members.manage` وإيقاف المنصة للشركة تبقى على الاثنين.
  - **الموضع:** `accountant_portal/views.py` (`CompanyContextView.company`) بوّابةٌ واحدة لكل مسارات الشركة. استثناءٌ
    يعلنه `CompanySuspendView` و`CompanyRevokeView` وحدهما، والأصل المنع. الخدمات لا تتغيّر، ولا تغيير متوقّع في الواجهة
    (شاشة المحاسب لم تُفتح للتأكّد).
  - **الاختبارات:** `core/tests/test_subscription_expiry.py` (`AccountantPortalExpiryTest`): اختبارا منع `suspend`
    و`revoke` يصيران سماحاً (200، والحالة، وسقوط عضوية المحاسب)، وبقية اختبارات المنع كما هي. ويُضاف: عضوٌ بلا
    الصلاحية 403، وشركةٌ `Suspended` ممنوعة، و`resume` بعد إيقافٍ مسموح ممنوع.
  - **معها:** إصلاح `PaperAmountsPayloadTest` (أدناه).
  - **الوثائق:** القاعدة 6 في `docs/modules/accountant_portal.md`، وفحص القاعدة 34 في `core.md` و13 في `tenants.md`،
    وسطر CHANGELOG.
- **قبل كل نشر:** شجرة الخادم فيها ملفّا رابط الدخول التجريبي (`hr/auth_api.py` و`hr/urls.py`) غير مودعين **بقرار المالك
  (2026-11-26)**: يُنسخان قبل الدمج ويُطابَق md5 بعده، وأيّ ملفٍ ثالث يوقف النشر.
- **ينتظر المالك (لا يوقف العمل):**
  1. إيقاف المكتب لا يسري على دفاتره المُدارة (شُغِّل): مديره يكتب فيها ويعيد تسميتها ويطلب تسليمها. التوصية: يُمنع مدير
     المكتب الموقوف وحده، ويبقى أعضاء الدفتر.
  2. طلب تسليمٍ أُنشئ قبل انتهاء المكتب يُقبل بعده ويبدأ تجربة (شُغِّل). التوصية: يبقى كما هو.
- **عطلٌ معروف في البوّابة المحلية، وسببه معروف:** `accounting_office/tests/test_documents_api.py`
  (`PaperAmountsPayloadTest`) يمرّر كائن `User` إلى `subTest(user=…)`، وxdist لا يسلسله (`DumpError`)، فيسقط دائماً تحت
  `-n auto` وينجح بدونه (وهكذا CI). الإصلاح سطر: تمرير `username`.
- **خارج النطاق، لم يُصلَح:**
  - `POST tenants/books/` يقبل دفتراً مكرّراً بلا فرع فيردّ `books/seed/` بـ500 (شُغِّل).
  - `book_id` غير رقمي في إنشاء طلب التسليم يردّ 500 بدل 400 (شُغِّل).
  - صلاحية مدير المكتب على دفتره في `companies/{pk}/` تتبع دور شركة الترويسة (`core/access.py`، `user_tenant_role`)
    (شُغِّل، بلا تصعيدٍ معروف).
  - `subscription_block_reason` يعفي `is_superuser` وحده بينما الإيقاف يستعمل `is_super_admin` (بالقراءة).
  - `accountant_portal/views.py` (`RequestEngagementView`) لا يفحص إيقاف الشركة (بالقراءة).
- **ملاحظات وكلاء القراءة، لم تُتحقَّق ولم تُصلَح (تُثبَت قبل أي تذكرة):**
  - `reassign_journal_lines_account.py`: قد لا يفحص أن الحساب الهدف من الشركة نفسها ولا `is_posted`.
  - `accounting/views.py` (`create_year`): يتجاهل `year` حين يُرسل `start`.
  - `after_sales/views.py` (`part_detail`): الحذف بصلاحيةٍ أضعف من الإضافة والتعديل.
  - `accountant_portal/services.py` (`_activate_locked`): حفظ `expired` يتراجع غالباً مع الصفقة.
  - `hr/payroll.py` (`_consume_advances`): يوزّع الأقساط على أقدم سلفةٍ أولاً؛ و`timesheet-daily` يتجاهل `AttendanceDay`.
  - `platform_ops`: القاعدة 147 لا تذكر الفرق بين `>=` و`>`.
  - `DRF_NUM_PROXIES` غير مضبوط محلياً، والإنتاج لم يُفحص.
- **لم يُجرَّب في ACC-EXPIRY:** شركةٌ منتهية على الإنتاج مباشرةً، والتزامن على MySQL.
- **نصوص تُصحَّح مع أول تذكرة تمسّ ملفها:** القاعدة 12 في `docs/modules/tenants.md` وتعليق `TenantSerializer` («من لوحة
  المنصة وحدها» يستثني الإنشاء والقبول)، وسطر `handover-requests/` لا يذكر 403 القبول، وتعليق يشير إلى
  `TenantViewSet.managed_books` المحذوف؛ وdocstring `_resolve_vat_account_ids`؛ وتعليق `employee_ops/views.py`
  (`PublicJobApplyView`).
- **`sync_docs`** يُشغَّل مرةً بعد انتهاء كل المنفّذين المتوازيين، لا أثناءهم.
- **آخر نشر:** الإنتاج `modern` ← 54ba2bba (ACC-EXPIRY، 2026-12-22)، يحمل `d3731965`.
