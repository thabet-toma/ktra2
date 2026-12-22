# ملف التسليم

«الآن بالضبط» وحده، يُستبدل كاملاً بعد كل تذكرة وكل جولة تصليح وقبل أي توقّف (`CLAUDE.md`، السجلّات).
التاريخ السابق في `docs/agents/archive/` وgit.

## ▶ الآن بالضبط — 2026-12-22

- **المشروع الجاري:** تنحيف وثائق الموديولات (`docs/decisions/module_docs_slimming.md`، والبطاقة في رأسه).
  طلب المالك: «ساويهم كلهم»، أي DOCS-2..8. وثائق فقط، بلا نشر.
- **في origin:** حتى 7e7957db (DOCS-1). **مودَعٌ محلياً ولم يُدفع:** DOCS-2 (463da357)، وDOCS-3 (19d3e479)،
  وDOCS-4 (1b656dcc)، وDOCS-5 (71e50b13)، وDOCS-6 كاملةً: المتجر (8daecdda)، و`after_sales` (e898b3ca)،
  و`accounting` (46ceabbd)، و`sales` (56a82c0c)، ومن DOCS-7: `accountant_portal` (d3e692da) و`tenants` (118bdaa3)،
  ومن DOCS-8: القواعد العابرة في `ARCHITECTURE.md` (04eb66a3)، مع commits أرقامها.
- **الجاري** (المخرجات في الـscratchpad، ونسخ ما قبل التصليح `pre_fix*_<m>.md`):
  - **المراجعة بالمجموعات** (مراجع Opus high واحد في كل وقت، يُطلق التالي بعد أن ينتهي سابقه). الموجزات
    `grp1.txt` ثم `grp2.txt` ثم `grp3.txt` (مولّدها `mkgrp.py`)، والتقارير `rev2-<m>.md` و`rev2-arch.md`:
    1. `tenants` و`accountant_portal` و`ARCHITECTURE.md`: **أُودعت**. الكلفة نحو 518 ألف توكن موزون للوثيقة، مقابل
       815 ألفاً للمراجعة المنفردة.
    2. `hr` و`employee_ops`: رُوجعتا وصُلّحتا وأُودعتا.
    3. `core`: رُوجعت وصُلّحت وأُودعت. `docshare`: تُحقّق من تقريرها (`rev2-docshare.md`) على الكود، وجولة التصليح **تعمل** (`fx1-docshare.txt`، ومخرجها `out-fx1-docshare/result.json`). بعدها: قراءة الفرق مقابل `pre_fix2_docshare.md`، ثم `lost.py` و`refcheck2.py` واختبارا الوثائق، ثم `commit_doc.sh`.
  - DOCS-8 نصف `docs/CHANGELOG.md`: موجزه `brief-docs8-changelog.txt` يُطلق بعد دخول أسطر كل التذاكر.
- **التالي:** بعد كل مجموعة: التصليح ثم الإيداع لكل وثيقة. ثم صفوف `docs/CHANGELOG.md` الأقدم من 2026-12، ثم
  `sync_docs` والبوّابة الكاملة وpush وCI حين تهدأ الشجرة، ثم ACC-EXPIRY.
- **`sync_docs`** يُشغَّل مرةً بعد انتهاء كل المنفّذين المتوازيين، لا أثناءهم.
- **أدوات الفحص في الـscratchpad:** `lost.py` و`refcheck2.py <m>`، والأصول `old_<m>.md`.
- **عطلٌ معروف في البوّابة المحلية:** `accounting_office/tests/test_documents_api.py` (`PaperAmountsPayloadTest`)
  يسقط تحت `-n auto` وحده، وCI يمرّ.
- **ملاحظة خارج النطاق:** docstring الدالة `_resolve_vat_account_ids` ما زال يقول إن سندات الإيراد تكتب على
  `2104` مباشرةً، ويُصحَّح مع أول تذكرة محاسبة. وتعليق `employee_ops/views.py` (`PublicJobApplyView`) يقول إن القراءة
  تبقى مع إطفاء الوحدة، والكود يردّ 410.
- **الجزء الرابع في موجز ACC-EXPIRY (أُضيف):** `core/permissions.py` (`subscription_block_reason`) يقرّر الانتهاء بتاريخ المكتب ثم ينسّق رسالته من تاريخ الدفتر نفسه؛ `NULL` فيه يعطي 500 بدل 403 (بالقراءة، لم يُشغَّل). الإصلاح: التاريخ من `subscription_expiry(tenant)["ends_at"]`.
- **ثغرة ثبتت بالقراءة، وتذكرتها ACC-EXPIRY (عالية):** `accountant_portal/views.py` (`CompanyContextView.company`) لا
  يستدعي `require_active_subscription`، و`require_perm` يفحص الدور وحده، فتُكتب الدعوات والصلاحيات لشركةٍ
  انتهى اشتراكها. القرار: كل كتابةٍ تُمنع كبقية الشركة، والقراءة تمرّ. دفعةٌ وحدها بمراجعَين ونشر.
- **ثغرة ثانية بالقراءة (عالية):** `core/tenant_utils.py` (`_validate_user_tenant_access`): مدير المكتب المالك لدفترٍ
  مُدار يمرّ بـ`return` قبل فحص `Status == 'suspended'`، فالدفتر الموقوف من المنصة يبقى مفتوحاً له. تُصلَح مع
  ACC-EXPIRY في الدفعة نفسها.
- **ثغرة ثالثة بالقراءة (عالية):** `tenants/views.py`: الكتابة العامة على `tenants/settings/{id}/` و`tenants/books/`
  و`books/seed/` بلا `require_perm`، فأي عضوٍ غير «مستعرض» يغيّر ترقيم الدفاتر ونسبة الضريبة. داخل الشركة الواحدة، لا بين الشركات.
- **موجز الثلاث جاهز:** `brief-acc-expiry.txt` في الـscratchpad، يُطلق بعد دفع دفعة الوثائق.
- **ينتظر المالك (لا يوقف العمل):** هل يبقى إيقاف المحاسب وإلغاؤه مسموحاً لشركةٍ انتهى اشتراكها؟ المعتمد الآن: لا.
- **آخر نشر:** الإنتاج `modern` ← 83d2429d (PRET-FREE-RETURN-UI، 2026-12-18).
