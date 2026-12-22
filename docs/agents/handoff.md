# ملف التسليم

«الآن بالضبط» وحده، يُستبدل كاملاً بعد كل تذكرة وكل جولة تصليح وقبل أي توقّف (`CLAUDE.md`، السجلّات).
التاريخ السابق في `docs/agents/archive/` وgit.

## ▶ الآن بالضبط — 2026-12-22

- **المشروع الجاري:** تنحيف وثائق الموديولات (`docs/decisions/module_docs_slimming.md`، والبطاقة في رأسه).
  طلب المالك: «ساويهم كلهم»، أي DOCS-2..8. وثائق فقط، بلا نشر.
- **في origin:** حتى 7e7957db (DOCS-1). **مودَعٌ محلياً ولم يُدفع:** DOCS-2 (463da357)، وDOCS-3 (19d3e479)،
  وDOCS-4 (1b656dcc)، وDOCS-5 (71e50b13)، وDOCS-6 كاملةً: المتجر (8daecdda)، و`after_sales` (e898b3ca)،
  و`accounting` (46ceabbd)، و`sales` (56a82c0c)، مع commits أرقامها.
- **الجاري** (المخرجات في الـscratchpad، ونسخ ما قبل التصليح `pre_fix*_<m>.md`):
  - **توقّف العمل عند حدّ الاستخدام (2026-12-22).** المراجعات الستّ أدناه أُطلقت ثم أُوقفت قبل أن تكتمل، فتُطلق من
    جديد (Opus high، وكيلٌ لكلٍّ) بطلباتها المحفوظة كما هي: `review-prompt-<الاسم>.txt`، والتقرير في `review-<الاسم>.md`.
  - DOCS-7 `accountant_portal`: تصليح 1 تمّ، وتلزمه إعادة مراجعة (`docs7-accountant_portal-2`).
  - DOCS-7 `core` و`docshare` و`hr` و`employee_ops`: تلزمها المراجعة الأولى (`docs7-<m>`).
  - DOCS-8 نصف `ARCHITECTURE.md`: تلزمه المراجعة (`docs8-arch`). ونصف `docs/CHANGELOG.md` موجزه جاهز
    (`brief-docs8-changelog.txt`) ويُطلق بعد دخول أسطر كل التذاكر.
  - DOCS-7 `tenants`: تصليح 1 أُطلق بـDeepSeek max (`fix-docs7-tenants.txt`)، ونتيجته في
    `run-fix1-docs7-tenants/result.json`. يُقرأ فرقه مقابل `pre_fix1_tenants.md`، ثم إعادة مراجعة.
- **التالي:** المراجعات ثم التصليح والإيداع لكل وثيقة، ثم صفوف `docs/CHANGELOG.md` الأقدم من 2026-12، ثم
  `sync_docs` والبوّابة الكاملة وpush وCI حين تهدأ الشجرة.
- **`sync_docs`** يُشغَّل مرةً بعد انتهاء كل المنفّذين المتوازيين، لا أثناءهم.
- **أدوات الفحص في الـscratchpad:** `lost.py` و`refcheck2.py <m>`، والأصول `old_<m>.md`.
- **عطلٌ معروف في البوّابة المحلية:** `accounting_office/tests/test_documents_api.py` (`PaperAmountsPayloadTest`)
  يسقط تحت `-n auto` وحده، وCI يمرّ.
- **ملاحظة خارج النطاق:** docstring الدالة `_resolve_vat_account_ids` ما زال يقول إن سندات الإيراد تكتب على
  `2104` مباشرةً، ويُصحَّح مع أول تذكرة محاسبة.
- **ثغرة ثبتت بالقراءة، وتذكرتها ACC-EXPIRY (عالية):** `accountant_portal/views.py` (`CompanyContextView.company`) لا
  يستدعي `require_active_subscription`، و`require_perm` يفحص الدور وحده، فتُكتب الدعوات والصلاحيات لشركةٍ
  انتهى اشتراكها. القرار: كل كتابةٍ تُمنع كبقية الشركة، والقراءة تمرّ. دفعةٌ وحدها بمراجعَين ونشر.
- **ثغرة ثانية بالقراءة (عالية):** `core/tenant_utils.py` (`_validate_user_tenant_access`): مدير المكتب المالك لدفترٍ
  مُدار يمرّ بـ`return` قبل فحص `Status == 'suspended'`، فالدفتر الموقوف من المنصة يبقى مفتوحاً له. تُصلَح مع
  ACC-EXPIRY في الدفعة نفسها.
- **ينتظر المالك:** لا شيء.
- **آخر نشر:** الإنتاج `modern` ← 83d2429d (PRET-FREE-RETURN-UI، 2026-12-18).
