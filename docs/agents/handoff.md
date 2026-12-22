# ملف التسليم

«الآن بالضبط» وحده، يُستبدل كاملاً بعد كل تذكرة وكل جولة تصليح وقبل أي توقّف (`CLAUDE.md`، السجلّات).
التاريخ السابق في `docs/agents/archive/` وgit.

## ▶ الآن بالضبط — 2026-12-22

- **المشروع الجاري:** تنحيف وثائق الموديولات (`docs/decisions/module_docs_slimming.md`، والبطاقة في رأسه).
  طلب المالك: «ساويهم كلهم»، أي DOCS-2..8. وثائق فقط، بلا نشر.
- **في origin:** حتى 7e7957db (DOCS-1). **مودَعٌ محلياً ولم يُدفع:** DOCS-4 (1b656dcc)، وDOCS-5 (71e50b13)،
  وDOCS-6 المتجر (8daecdda)، وDOCS-2 (463da357)، وDOCS-3 (19d3e479)،
  وDOCS-6 `after_sales` (e898b3ca)، مع commits أرقامها.
- **الجاري في الخلفية** (المخرجات في الـscratchpad، ونسخ ما قبل التصليح `pre_fix*_<m>.md`):
  - DOCS-6 `accounting` و`sales`: تصليح 2 (Sonnet high) بالموجز `fix-docs6-<m>-2.txt`. بعده الفحص
    وإعادة مراجعة Opus ثم الإيداع، كلٌّ وحده.
  - DOCS-7 `accountant_portal`: تصليح 1 (DeepSeek max) ← `run-fix1-accountant_portal/result.json`، وبعده إعادة مراجعة.
  - DOCS-7 `tenants`: التنفيذ والفحص تمّا، والمراجعة جارية ← `review-docs7-tenants.md`. و`core` و`docshare` و`hr` و`employee_ops`: التنفيذ
    (DeepSeek max) ← `run-docs7-<m>/result.json`. بعده الفحص ثم مراجعة Opus لكلٍّ.
  - DOCS-8 نصف `ARCHITECTURE.md`: التنفيذ (DeepSeek max) ← `run-docs8-arch/result.json`. ونصف `docs/CHANGELOG.md`
    موجزه جاهز (`brief-docs8-changelog.txt`) ويُطلق بعد دخول أسطر كل التذاكر.
- **التالي:** البوّابة الكاملة وpush الدفعة وCI حين تهدأ الشجرة، ثم إكمال DOCS-6 وDOCS-7، ثم DOCS-8 (القواعد
  العابرة في `ARCHITECTURE.md`، وصفوف `docs/CHANGELOG.md` الأقدم من 2026-12 إلى `docs/history/` مع بقاء مسار الملف).
- **`sync_docs`** يُشغَّل مرةً بعد انتهاء كل المنفّذين المتوازيين، لا أثناءهم.
- **أدوات الفحص في الـscratchpad:** `lost.py` و`refcheck2.py <m>`، والأصول `old_<m>.md`.
- **عطلٌ معروف في البوّابة المحلية:** `accounting_office/tests/test_documents_api.py` (`PaperAmountsPayloadTest`)
  يسقط تحت `-n auto` وحده، وCI يمرّ.
- **ملاحظة خارج النطاق:** docstring الدالة `_resolve_vat_account_ids` ما زال يقول إن سندات الإيراد تكتب على
  `2104` مباشرةً، ويُصحَّح مع أول تذكرة محاسبة.
- **ثغرة ثبتت بالقراءة، وتذكرتها ACC-EXPIRY (عالية):** `accountant_portal/views.py` (`CompanyContextView.company`) لا
  يستدعي `require_active_subscription`، و`require_perm` يفحص الدور وحده، فتُكتب الدعوات والصلاحيات لشركةٍ
  انتهى اشتراكها. القرار: كل كتابةٍ تُمنع كبقية الشركة، والقراءة تمرّ. دفعةٌ وحدها بمراجعَين ونشر.
- **ينتظر المالك:** لا شيء.
- **آخر نشر:** الإنتاج `modern` ← 83d2429d (PRET-FREE-RETURN-UI، 2026-12-18).
