# ملف التسليم

«الآن بالضبط» وحده، يُستبدل كاملاً بعد كل تذكرة وكل جولة تصليح وقبل أي توقّف (`CLAUDE.md`، السجلّات).
التاريخ السابق في `docs/agents/archive/` وgit.

## ▶ الآن بالضبط — 2026-12-22

- **المشروع الجاري:** تنحيف وثائق الموديولات (`docs/decisions/module_docs_slimming.md`، والبطاقة في رأسه).
  طلب المالك: «ساويهم كلهم»، أي DOCS-2..8. وثائق فقط، بلا نشر.
- **في origin:** حتى 7e7957db (DOCS-1). **مودَعٌ محلياً ولم يُدفع:** DOCS-4 (1b656dcc)، وDOCS-5 (71e50b13)،
  وDOCS-6 المتجر (8daecdda)، مع commits أرقامها.
- **الجاري في الخلفية** (المخرجات في الـscratchpad):
  - DOCS-2 `accounting_office`: تصليح 2 (Sonnet high) ← `report-fix2-docs2.md`. بعده أتحقّق من البنود في الحيّة وأودِع.
  - DOCS-3 `platform_ops`: إعادة مراجعة نهائية (Opus) ← `review-docs3-final2.md`. بعدها إيداع.
  - DOCS-6 `accounting` و`sales` و`after_sales`: تصليح 1 (DeepSeek max) ← `run-fix6-<m>/result.json`. الثلاث فيها
    ملاحظات حاجبة، فتُعاد مراجعتها بـOpus على الحالة النهائية قبل الإيداع.
  - DOCS-7 (`core` و`docshare` و`hr` و`tenants` و`employee_ops` و`accountant_portal`): التنفيذ (DeepSeek max) ←
    `run-docs7-<m>/result.json`. بعده الفحص ثم مراجعة Opus لكلٍّ.
- **التالي:** إيداع DOCS-2 وDOCS-3، ثم البوّابة الكاملة وpush دفعة DOCS-2..5 وCI. ثم إكمال DOCS-6 وDOCS-7، ثم
  DOCS-8 (القواعد العابرة في `ARCHITECTURE.md`، وصفوف `docs/CHANGELOG.md` الأقدم من 2026-12 إلى `docs/history/`
  مع بقاء مسار الملف)، ثم push الدفعة الثانية.
- **`sync_docs`** يُشغَّل مرةً بعد انتهاء كل المنفّذين المتوازيين، لا أثناءهم.
- **أدوات الفحص في الـscratchpad:** `lost.py` و`refcheck2.py <m>`، والأصول `old_<m>.md`.
- **عطلٌ معروف في البوّابة المحلية:** `accounting_office/tests/test_documents_api.py` (`PaperAmountsPayloadTest`)
  يسقط تحت `-n auto` وحده، وCI يمرّ.
- **ملاحظة خارج النطاق:** docstring الدالة `_resolve_vat_account_ids` ما زال يقول إن سندات الإيراد تكتب على
  `2104` مباشرةً، ويُصحَّح مع أول تذكرة محاسبة.
- **ينتظر المالك:** لا شيء.
