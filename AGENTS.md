# AGENTS.md — K.T.R.A

قواعد المشروع لكل وكيلٍ يعمل هنا، قارئاً أو منفّذاً أو مراجعاً، أياً كان موديله أو أداته.
دورُك في الجلسة يحدّده موجزك. سيرُ العمل وأدوار الوكلاء والإيداع والنشر للمنسّق في `CLAUDE.md`.

## قواعد السلوك

- نفّذ ما طُلب بالضبط: لا أقل ولا أكثر.
- عدّل ملفاً قائماً بدل إنشاء جديد. لا ملف جديد إلا لضرورة، ولا docs ولا README إلا بطلبٍ صريح.
- اقرأ الملف قبل تعديله.
- الأسرار وملفات `.env` والـcredentials تبقى خارج git.
- الأوامر المستقلة والقراءات المستقلة تُجمع معاً، والمترابطة بالتسلسل.

## قراءة السياق: ابدأ من هنا

السياق من مصدرين، و**اقرأ منهما الأقسام التي يسمّيها موجزك**. وبلا تسمية: جدول «أين أبدأ؟» والقواعد
العابرة في الأول، ثم أقسام الموديول التي تمسّ مهمتك من الثاني:

1. `ARCHITECTURE.md`: خريطة الـapps، ومخطط الاعتماديات، والقواعد العابرة للنظام، وجدول «أين أبدأ؟».
2. `docs/modules/<الموديول المعني>.md`: الملفات والـmodels والـservices والـendpoints وقواعد لا يجوز كسرها.

المتاح:
<!-- AUTO:module_index:START -->
`accountant_portal` · `accounting` · `accounting_office` · `after_sales` · `core` · `crm` · `docshare` · `employee_ops` · `frontend` · `hr` · `import_file` · `inventory` · `logistics` · `partners` · `platform_ops` · `sales` · `store` · `tenants`
<!-- AUTO:module_index:END -->

عند الحاجة فقط:

- `docs/API_INDEX.md`: كل مسار API ← الـView ← الملف. **مولَّد من جانغو نفسه**، فهو أوثق من البحث في الكود.
- `docs/CHANGELOG.md`: ماذا تغيّر مؤخراً ولماذا.
- `docs/decisions/`: القرارات المعمارية وخطط المشاريع.
- `docs/REFACTOR_PROMPTS.md`: خطة الفصل وجاهزية التوسّع.
- `docs/history/PROJECT_MAP.md`: سجلٌّ تاريخي طويل، يُفتح فقط للبحث عن سبب قرارٍ قديم.

## خريطة الكود: codebase-memory-mcp

رسمٌ بياني للمستودع (المشروع `C-Users-asus-Desktop-ktra`). استعلامه بنحو 500 توكن مقابل عشرات
الآلاف لقراءة الملفات. حين تتوفّر أدواته في جلستك:

| السؤال | الأداة |
|---|---|
| من يستدعي X؟ ماذا يستدعي X؟ | `trace_path` |
| أين عُرِّف X؟ دوالٌّ تطابق Y | `search_graph` |
| ما الذي ينكسر إن غيّرتُ X؟ (قبل التعديل) | `detect_changes` |
| نظرة معمارية | `get_architecture` |
| جسم دالة بعينها | `get_code_snippet` |

- **grep/Read بدلاً منه** للنصوص الحرفية، ورسائل الأخطاء، والإعدادات، والتعليقات، ونصوص الواجهة
  العربية، وما يتجاهله git. وللتحقّق من نتيجة الرسم قبل البناء عليها (دقّته نحو 83%).
- **الكود الميّت لا يُحكم عليه بالرسم وحده:** إشارات جانغو وموجّهات DRF ومهام celery ومراجع
  القوالب غير مرئية للتحليل الساكن.
- لمسارات الـAPI، `docs/API_INDEX.md` أوثق من عُقَد Route في الرسم.
- بعد أي تعديل على `logistics/landed_cost.py` أو كود المحاسبة: `detect_changes`، ويُذكر نطاق الأثر
  في التقرير.

## التقنيات

- **Backend:** Django 6.1.1 وDRF 3.18، وMySQL 8.4 في الإنتاج وSQLite في الاختبار. Python ≥3.12
  وMySQL ≥8.4 شرطان، وقاعدة MySQL 8.0 المحلية لا تعمل.
- **Frontend:** React 19.2 وTypeScript 5.8 وVite 6.2 وTailwind CSS 4.3.

### بنية الكود

- الـapps وجداول مسؤولياتها في `ARCHITECTURE.md`. الأكبر: `logistics/` (الاستيراد والمشتريات)،
  `sales/`، `core/` (العزل والصلاحيات والتقارير)، `accounting/`، `inventory/`، `partners/`،
  و`frontend_v2/` (React SPA).
- models وviews وserializers وservices في **جذر كل app** (`sales/views.py`). الملفات التي كبرت صارت
  **حِزَماً** بالاسم نفسه (`logistics/views/`، `sales/services/`، `logistics/serializers/`،
  `core/reports/`) مع `__init__.py` يعيد تصدير الأسماء العامة. الكود الجديد يذهب لوحدة الدومين
  المناسبة داخل الحزمة.
- الهجرات في `migrations/` والاختبارات في `<app>/tests/` داخل كل app.
- الواجهة في `frontend_v2/` مباشرةً (`components/`، `services/`، `utils/`)، و`restApi.ts` هو الـclient
  الأساسي، والتنسيق بـTailwind وحده.

### ثوابت لا تُكسر

- **كل قيد محاسبي يمرّ عبر `accounting.services.post_journal`.** لا كتابة مباشرة لـ`JournalHeader`
  أو `JournalLine`.
- **كل تغيير مخزون يمرّ عبر `inventory.services.record_stock_movement`.**
- **العزل بالشركة:** كل model يحمل `tenant` FK، وكل ViewSet يفلتر عليه في `get_queryset`. queryset
  بلا فلتر شركة تسريبُ بيانات.

## الاختبارات والبوّابات

الاختبارات بـ**pytest لا `manage.py test`**. الأخير يكتشف أصناف `TestCase` وحدها ويفوّت الاختبارات
المكتوبة دوالَّ (ومنها الكفالات والأرقام التسلسلية ومرتجع الشراء)، فتمرّ خضراء وهي لم تعمل.
الإعدادات `core.test_settings`. وعدد الاختبارات لا يُكتب في الوثائق لأنه يتغيّر.

| ماذا | الأمر |
|---|---|
| أثناء التعديل | `python -m pytest <app>/tests -q` |
| backend كاملاً | `python -m pytest -q -n auto 2>&1 \| tail -25` |
| الهجرات | `$env:KTRA_MIGRATIONS_DB="<مسار>.sqlite3" ; python manage.py makemigrations --check --dry-run --settings=core.test_settings` |
| حدود الاستيراد بين الـapps | `lint-imports`، وإن لم يكن على PATH: `python -c "import sys; from importlinter.cli import lint_imports_command; sys.argv=['lint-imports']; lint_imports_command()"` |
| frontend | `cd frontend_v2 && npx tsc --noEmit && npx eslint components services hooks && npm test && npm run build` |
| e2e المعنيّ | `cd frontend_v2 && npx playwright test e2e/<spec>.spec.ts --reporter=line` |
| الوثائق | `python manage.py sync_docs` (محلياً بلا MySQL: `--settings=core.test_settings`) |

- **اختبارات موديولك ومستورديه.** `accounting` مستوردة من ثماني apps، وتعديلٌ في app يُسقط اختبارات
  app أخرى روتينياً، فشغّل مجموعة كل app تستورد ما عدّلته. والبوّابة الكاملة حين يطلبها موجزك.
- **الـlint كما يشغّله CI:** `lint-imports` يحرس عقود الاستيراد في `.importlinter`، وESLint يحرس
  `components` و`services` و`hooks`. كلاهما خارج pytest وtsc، ويُسقط CI وحده.
- **بوّابة الهجرات بلا `KTRA_MIGRATIONS_DB` اسميّة:** `core/test_settings.py` يُطفئ الهجرات، فتصدر
  «No changes detected» بلا مقارنة. بالمتغيّر تُعاد الهجرات وتُقارن فعلاً، وهكذا يشغّلها CI.
- **حدود البوّابات:** `npm test` يشغّل دوالَّ خالصة (`utils/*.test.ts`) ولا يصيّر مكوّناً، فلا يرى CSS
  ولا JSX ولا تخطيطاً. واختبارات Playwright في `frontend_v2/e2e/` خارج كل بوّابة، وتُشغَّل يدوياً.

## الوثائق عند انتهاء التذكرة

- حدّث `ARCHITECTURE.md` و`docs/modules/<الموديول>.md` حين يتغيّر **وصفٌ** فيهما، وأضف سطراً في
  `docs/CHANGELOG.md`، ثم `python manage.py sync_docs`.
- **وثيقة الموديول تصف ما هو قائم الآن:** الملفات والـmodels والـendpoints، وكل قاعدةٍ سطرٌ يقول ما
  يجب مع مرجعه. الوصف الذي تغيّر يُستبدل في موضعه. وقصة الحادثة وسبب القرار تذهب إلى
  `docs/history/` أو `docs/decisions/`، وتشير القاعدة إليها.
- **سطر CHANGELOG** جملةٌ أو جملتان: ماذا تغيّر ولماذا، ومعرّف التذكرة.
- الإشارة بـ`` `الملف.py` (`الرمز`) `` لا بأرقام الأسطر، لأن الرقم ينزاح ويكذب بصمت. يحرس ذلك
  `core/tests/test_docs_freshness.py`.

## قواعد التنفيذ

- **الاختبار أولاً:** يُكتب ويُرى فاشلاً للسبب المذكور في الموجز، ثم التنفيذ. والاختبار يُعدَّل لخطأٍ
  فيه، لا ليمرّ.
- **الـstub يطابق الـAPI الحقيقي:** يردّ بشكله نفسه ويرفض ما يرفضه، فـstub يقبل كل شيء يخبّئ أخطاء
  الإنتاج.
- **اختبار الوقت يفحص ترتيب الأحداث:** المدة وحدها لا تثبت شيئاً إن كانت العملية أطول من الانتظار.
- **كل أمرٍ في المقدّمة وينتظره**، وأمرٌ ثقيلٌ واحد في كل مرة. والعمليات التي لم تشغّلها تبقى كما هي.
- **المخرجات قصيرة** (`| tail -25`، وPlaywright بـ`--reporter=line`)، لأن امتلاء السياق يُميت الجلسة.
- **الموديل النصّي** (DeepSeek مثلاً) لا يفتح الصور (PNG/JPG/WebP)، لأنها تقطع جلسته.
- **النطاق نظيف:** لا ملفات شاردة في جذر المستودع ولا specs مؤقتة. والـcommit والـpush والنشر للمنسّق.
- **التقرير الختامي:** الملفات، وكل أمرٍ مع سطر نتيجته الحقيقي، والافتراضات، والانحرافات وسببها،
  وأيّ خطرٍ وجدته، وما بقي مفتوحاً.

## قواعد القراءة والمراجعة

- **قراءة فقط:** القارئ والمراجع يعودان بمعلومات أو ملاحظات، بلا تعديل.
- **كل ادّعاءٍ بمرجعه:** `` `الملف.py` (`الرمز`) ``، مع تمييز ما تحقّقتَ منه بالقراءة عمّا استنتجته.
- **المراجع يحكم على الفرق والتذكرة:** كل ملاحظة بموضعها، وخطورتها، وسيناريو فشلٍ ملموس.
