# خطة تقسيم الملفات الضخمة وفكّ التشابك

- **التاريخ:** 2026-12-22
- **الطلب:** المالك بعد تشخيص بطء التطوير: «بدي تحل المشكلتين بحذر بلش شو بدك تعمل ؟».
- **الحالة:** البطاقة موافَقٌ عليها من المالك (2026-12-22). الدفعات 1–4 مكتملة ومنشورة (2026-12-23). SPLIT-8 (`sales/services/flow.py`) بموافقة المالك مكتملة (`0d8e88b0`، 2026-12-23) وCI أخضر، ونشرها باقٍ. والدفعة 5 مؤجّلة: تُقترح مع أول فيتشر يمسّها (`CLAUDE.md`، «فحص التنظيف»).

## بطاقة الأدوار (موافَق عليها 2026-12-22)

| الدور     | الموديل                           | الأداة / المهارة                         | الجهد |
|-----------|-----------------------------------|------------------------------------------|-------|
| القارئ    | DeepSeek V4.1 Flash (opencode-go) | `opencode-delegate` (للقراءة فقط)        | max   |
| المنفّذ   | DeepSeek V4.1 Flash (opencode-go) | `opencode-delegate`؛ تصليح 2 Sonnet high، و3 فما فوق Opus high | max   |
| المراجعان | Opus                              | وكيلان فرعيان + `code-review`؛ واحدٌ للتذكرة العادية | high  |

## لماذا

- **ملفات ضخمة:** `platform_ops/services.py` فيه 11,942 سطراً (595KB)، و`accounting_office/services.py` 8,423،
  و`logistics/services.py` 6,471، و`accounting/services.py` 5,199. الوكيل يبحث في الملف كله ليغيّر موضوعاً
  واحداً، وتذكرتان في موضوعين مختلفين تتصادمان في الملف نفسه.
- **تشابك:** 16 app في حلقة استيرادٍ واحدة (13 بعدّ الاستيراد أعلى الملف وحده). فتعديلٌ في app يستدعي
  اختبارات الباقي. `platform_ops` و`crm` خارج الحلقة.

## ثوابت لا تُكسر

**في التقسيم (SPLIT):**

1. **نقلٌ بحت:** لا تغيير سلوكٍ ولا اسمٍ ولا رسالة، ولا تحسين في الطريق. ما يُرى أثناء النقل يُسجَّل في التقرير.
2. **مسار الاستيراد العام ثابت:** `services.py` يصير حزمة `services/`، و`__init__.py` يعيد تصدير كل اسمٍ كان
   في الملف، والخاصّ (`_name`) والمستورَد الذي تستعمله الاختبارات (`timezone`) منه. النمط قائم في
   `sales/services/` (`docs/REFACTOR_PROMPTS.md`، المرحلة 3).
3. **دليل التطابق:** سكربتٌ في الـscratchpad يقارن كل دالة وصنف وثابت بنصّه قبل النقل وبعده. المسموح أن يختلف:
   مستوى الاستيراد النسبي، واستيرادٌ محلي يكسر حلقة، ويُذكر كلٌّ منها باسمه في التقرير.
4. **ترتيب بلا حلقات داخل الحزمة:** الأساس لا يستورد من إخوته. والاتجاه المعاكس الوحيد المسموح استيرادٌ داخل الدالة
   حيث الرابط متبادل أصلاً.
5. **الـpatch في الاختبارات** يُعاد توجيهه إلى الوحدة التي يُقرأ فيها الاسم. ولا يتغيّر تأكيد أي اختبار.
6. **في التذكرة نفسها:** المراجع في `docs/modules/` و`ARCHITECTURE.md` و`docs/DEPENDENCIES.md`، و`.importlinter`
   (إعادة توجيه الاستثناء القائم إلى وحدته الجديدة، بلا استثناءٍ جديد)، وسطر CHANGELOG.

**في التشابك (CYCLE):**

1. **الاتجاه:** الأساس لا يعرف من فوقه. يعرض نقطة تسجيل، والأعلى يسجّل نفسه في `AppConfig.ready()`. النمط قائم في
   `core/hooks.py` و`after_sales/hooks.py`. وحيث يكفي نقل الدالة إلى صاحبها، تُنقل.
2. **السلوك محفوظ باختبارٍ قبل القطع:** المسار الذي يمرّ بالرابط له اختبارٌ أخضر قبل التذكرة وبعدها، ويُكتب إن غاب.
3. **القفل:** كل رابطٍ مقطوع يأخذ عقداً `forbidden` في `.importlinter` بلا استثناءات، فلا يعود.
4. **استيرادٌ داخل دالة ليس قطعاً:** يبقى رابطاً ويُعدّ كذلك.

## التذاكر

### الدفعة 1: ملف المنصة (نقطة نشر بعدها)

| التذكرة | الخطر | النطاق |
|---|---|---|
| SPLIT-1 | عادية | `platform_ops/services.py` ← حزمة. تخرج: الأساس (الاستثناءات، و`is_platform_employee`، و`build_user_identity_snapshot`، و`_UNSET`)، واجتماعات المتقدّمين، وملف المهمة، ومهام الموظفين، ومتابعة المتقدّمين، وبوّابة التوظيف. قاعدة ترتيب الأقفال في docstring الملف تنتقل إلى `__init__.py` |
| SPLIT-2 | عالية: مال وصلاحيات | الاشتراكات، وفوترتها، والموظفون والارتباطات، وسياسة التعويض، والمحفظة والعمولة وإقفال الشهر |
| SPLIT-3 | عادية | الباقي: أوامر العمل، والمفاتيح، والإشعارات، والمقاييس، وسياسة التقييم، ومحاور Pilot، والتقييم اليومي، وصحّة الدفاتر، والكتالوج، والربحية، وأبطال KTRA. بعدها لا يبقى ملفٌ جامع |

**بعدها يُقاس:** وقت أول تذكرةٍ عادية في المنصة وعدد جولاتها مقابل سطور `docs/agents/runs.md` السابقة، ويُعرض على المالك
قبل الدفعات الأثقل (4 و5).

### الدفعة 2: ملف المكتب المحاسبي (نقطة نشر بعدها)

| التذكرة | الخطر | النطاق |
|---|---|---|
| SPLIT-4 | عادية | `accounting_office/services.py` ← حزمة: الإعدادات، والتذكيرات، والتنبيهات الداخلية. `test_settings_guard.py` (`ALLOWED_FILES`) يُشار فيه إلى وحدة الإعدادات وحدها |
| SPLIT-5 | عادية | الباقي: العملاء والبطاقة الضريبية، وجهات الاتصال، والكتالوج والباقات، والمواعيد والتقويم، ومحرّك الالتزامات، والتمديدات، والمستندات |

### الدفعة 3: الروابط الرفيعة (نقطة نشر بعدها)

| التذكرة | الخطر | الروابط |
|---|---|---|
| CYCLE-1 | عادية | `inventory/views.py` → `store.cache`؛ `logistics/views/reports.py` → `import_file`؛ أمر `seed_load_test_data` من `tenants` إلى مكانٍ فوق الجميع |
| CYCLE-2 | عالية: صلاحيات ودخول | `core/user_roles.py` و`hr/{auth_api,notify}.py` → `bridge`؛ `core/scan.py` → `device_registry`؛ `tenants/services.py` → `inventory` |
| CYCLE-3 | عادية | `core/{scan,reports/after_sales}` و`sales/{services/flow,views}` → `after_sales` |

`hr/auth_api.py` و`hr/urls.py` معدّلان على الخادم بلا إيداع بقرار المالك (2026-11-26). إن مسّهما CYCLE-2 تعارض الدمج
هناك، فيُستثنى `hr/auth_api.py` من التذكرة ما لم يقرّر المالك غير ذلك.

### الدفعة 4: ملفّا المال والمخزون (نقطة نشر بعد كل تذكرة)

| التذكرة | الخطر | النطاق |
|---|---|---|
| SPLIT-6 | عالية | `accounting/services.py` ← حزمة: الترقيم، والنواة (`post_journal`)، والشيكات، وكشف البنك، والصندوق، وسندات الصرف والقبض، والباقي |
| SPLIT-7 | عالية | `logistics/services.py` ← حزمة. بلا عناوين داخلية، فتسبقها خريطة دوالّ من القارئ تُكتب هنا قبل الموجز |

#### خريطة SPLIT-6 (الأسطر من الملف قبل التقسيم، والاعتماد محسوبٌ بـ`ast` وبلا دوائر)

| الوحدة | الأسطر |
|---|---|
| `numbering.py` | 21–83 و1504–1512 |
| `currency.py` | 84–263 |
| `named_accounts.py` | 264–433 |
| `fiscal_periods.py` | 434–630 |
| `journal.py` | 631–1101 (فيها `post_journal` و`create_audit_log`) |
| `vat_periods.py` | 1102–1335 |
| `unposting.py` | 1336–1503 |
| `year_end.py` | 1513–1644 |
| `cheque_states.py` | 1645–1859 |
| `cash_accounts.py` | 1860–2010 |
| `cheque_posting.py` | 2011–2389 |
| `cheques.py` | 2390–2744 |
| `document_cheques.py` | 2745–2868 |
| `cheque_reports.py` | 2869–3064 |
| `bank_accounts.py` | 3065–3214 |
| `cash_boxes.py` | 3215–3712 |
| `expense_vouchers.py` | 3713–3906 |
| `revenue_vouchers.py` | 3907–4144 |
| `voucher_batches.py` | 4145–4265 |
| `bank_reconciliation.py` | 4266–4408 |
| `partner_statement.py` | 4409–5056 |
| `partner_balances.py` | 5057–5199 |

- `journal` ← `fiscal_periods`، `vat_periods`، `currency`، `numbering`. و`unposting` ← `vat_periods`، `fiscal_periods`، `journal`، `numbering`. و`year_end` ← `journal`.
- `cheque_posting` ← `cash_accounts`، `currency`، `journal`. و`cheque_states` ← `cheque_posting`. و`cheques` ← `cheque_states`، `cheque_posting`، `journal`.
- `cash_boxes` ← `journal`، `currency`. و`revenue_vouchers` ← `currency`، `journal`، `named_accounts`، `numbering`، `cash_accounts`، `cash_boxes`، `unposting`. و`expense_vouchers` ← هذه كلها ومعها `revenue_vouchers`. و`voucher_batches` ← `expense_vouchers`، `revenue_vouchers`.
- `bank_reconciliation` ← `bank_accounts`، `journal`، `expense_vouchers`، `revenue_vouchers`. و`partner_statement` ← `currency`.
- الباقي لا يستورد شقيقة.

#### خريطة SPLIT-7 (الأسطر من الملف قبل التقسيم، والاعتماد محسوبٌ بـ`ast` وبلا دوائر)

| الوحدة | الأسطر |
|---|---|
| `common.py` | 18–41 (الثوابت المشتركة و`_fmt_qty`) |
| `documents.py` | 42–765 و834–928 |
| `rfq_sharing.py` | 766–833 |
| `import_charges.py` | 929–1232 |
| `purchase_payments_summary.py` | 1233–2083 و2380–2402 (`purchase_invoice_pending_payment_total`) |
| `purchase_settings.py` | 2084–2141 |
| `supplier_payments.py` | 2142–2379 و2403–2624 |
| `warehouses.py` | 2625–2706 |
| `goods_clearing.py` | 2707–2963 |
| `receipt_status.py` | 2964–3122 |
| `goods_receipts.py` | 3123–4036 |
| `returnable_quantities.py` | 4037–4207 |
| `return_guards.py` | 4208–4747 |
| `purchase_returns.py` | 4748–5393 |
| `purchase_return_posting.py` | 5394–6376 |
| `price_board.py` | 6377–6471 |

- `documents` ← `common`، `purchase_settings`. و`import_charges` ← `common`. و`purchase_payments_summary` ← `common`، `import_charges`. و`supplier_payments` ← `common`، `purchase_payments_summary`، `import_charges`.
- `warehouses` ← `purchase_settings`. و`goods_clearing` ← `common`، `purchase_settings`، `import_charges`. و`receipt_status` ← `common`. و`goods_receipts` ← `common`، `receipt_status`، `goods_clearing`، `warehouses`، `purchase_settings`.
- `return_guards` ← `common`، `goods_clearing`، `warehouses`. و`returnable_quantities` ← `common`، `return_guards`.
- `purchase_return_posting` ← `common`، `warehouses`، `return_guards`، `purchase_settings`، `goods_clearing`، `import_charges`، `purchase_payments_summary`، `returnable_quantities`، `receipt_status`.
- `purchase_returns` ← `common`، `return_guards`، `goods_clearing`، `warehouses`، `returnable_quantities`، `purchase_return_posting` (`_free_return_missing_warehouse_msg` و`_parse_exchange_rate`).
- `rfq_sharing` و`price_board` لا تستوردان شقيقة.

### SPLIT-8: خدمة فاتورة البيع (عالية، نقطة نشر بعدها)

بموافقة المالك 2026-12-23: «اه … حاليا اشتغل عملف البيع ابو ٣٠٠٠». خادمٌ فقط، ونقلٌ بحت بقواعد SPLIT أعلاه. عالية لأن
الملف يحمل الترحيل والقبض والتسليم، ومراجعان وبوّابة كاملة.

`sales/services/flow.py` (3,653 سطراً) يُحذف، ووحداته شقيقاتٌ مباشرة في `sales/services/`. والأسماء التي تصدّرها
`sales/services/__init__.py` تبقى كما هي. الأسطر من `1f1067d8`، والاعتماد محسوبٌ بـ`ast` وبلا دوائر:

| الوحدة | الأسطر | تستورد من الشقيقات الجديدة |
|---|---|---|
| `journal_text.py` | 67–69 و87–130 | — |
| `allocation_guards.py` | 300–569 | — |
| `returnable_quantities.py` | 570–687 | — |
| `settlement_checks.py` | 295–299 و688–800 | — |
| `delivery.py` | 70–86 و2221–2915 | — |
| `customer_payments.py` | 957–1040 و2916–3653 | `allocation_guards`، `journal_text`، `settlement_checks` |
| `cash_settlement.py` | 801–847 و1041–1272 | `allocation_guards`، `settlement_checks`، `customer_payments` |
| `sales_return_refunds.py` | 848–956 و1273–1497 | `allocation_guards`، `cash_settlement`، `customer_payments` |
| `invoice_posting.py` | 1498–1957 | `journal_text`، `allocation_guards`، `delivery`، `cash_settlement`، `sales_return_refunds` |
| `invoice_collection.py` | 131–294 و1958–2220 | `settlement_checks`، `customer_payments`، `cash_settlement`، `invoice_posting` |

### مؤجَّل حتى يمسّه فيتشر

لا يُبدأ شيءٌ منها وحده. تُفحص مع كل خطة فيتشر (`CLAUDE.md`، «فحص التنظيف»)، وتُقترح بوقتها إن مسّها. الأرقام من 2026-12-23 وتُقاس من جديد:

- **شاشة فاتورة البيع** `frontend_v2/components/sales/SalesInvoiceEditor.tsx` (4,966 سطراً): خطتها جاهزة في «الدفعة 5» أدناه.
- **شاشة فاتورة الشراء** `InvoiceForm.tsx` (4,629 سطراً): بلا خطة بعد.
- **الروابط الثقيلة:** `accounting` ← `sales` (36 موضعاً) و`accounting` ← `logistics` (26 موضعاً).
- **المكتب المحاسبي:** `accounting_office/models.py` (5,003 أسطر) و`accounting_office/views.py` (3,528 سطراً).

### الدفعة 5: شاشة فاتورة البيع (مؤجّلة، نقطة نشر بعدها)

بطلب المالك 2026-12-23: «اعملي خطه للبيع بحذر شديد ونفذ وفهمني كيف التقسم لانو في شغل جاي حاليا عالبيع».
`frontend_v2/components/sales/SalesInvoiceEditor.tsx` (4,966 سطراً، منها مكوّنٌ واحد من 4,500) يبقى المدخل، والقطع في
`frontend_v2/components/sales/invoice/`. أرقام الأسطر من `400149e1`.

| التذكرة | الخطر | النطاق |
|---|---|---|
| **SALES-1** | عادية | ما لا يملك حالة: `invoice/invoiceTypes.ts` (163–288 و443–455)، و`invoice/LineNotesModal.tsx` (290–388)، و`utils/salesInvoiceJournalPreview.ts` دالةٌ خالصة باختباراتها (1027–1247)، و`invoice/SalesInvoiceBanners.tsx` (3593–3686)، و`invoice/SalesInvoiceJournalTab.tsx` و`SalesInvoiceOtherTab.tsx` (3714–3818) |
| **SALES-2** | عادية | البنود: `invoice/useSalesInvoiceLines.ts` (1996–2339) و`invoice/useSalesInvoiceGrid.tsx` (2490–2955) |
| **SALES-3** | عادية، وبمراجعَين لأنها مسار القبض | القبض: `invoice/useSalesInvoiceCollect.ts` (2959–3432) و`invoice/SalesInvoiceCollectPanel.tsx` (4056–4139) |
| **SALES-4** | عادية | العرض: `SalesInvoiceHeader` و`SalesInvoiceDocumentView` و`SalesInvoiceTotals` و`SalesInvoiceStatusBar` و`SalesInvoiceDialogs` وشريط الأزرار، كلها في `invoice/` |

الترتيب ملزِم: كل تذكرةٍ تبني على سابقتها، وكلٌّ منها commit واحد يُرجَع وحده.

#### قرارات محسومة

- **النقل حرفي:** لا يتغيّر نصٌّ ولا `className` ولا `data-testid` ولا شرطٌ ولا ترتيب نداءٍ للخادم. ما يتغيّر هو الاستيراد،
  والغلاف، ومن أين تأتي القيمة.
- **ما يبقى في الملف الأصلي:** الحالة كلها، والتحميل، والحفظ والترحيل وإلغاؤه والتفريغ، والتنقّل ولوحة المفاتيح. هذه تتشارك
  الحالة نفسها، وفصلها يخلق خيوطاً أكثر مما يقطع. المتوقّع نحو 2,000–2,300 سطر، وهو سبب تجاوزه 1,500.
- **المدخل العام ثابت:** `SalesInvoiceEditor` و`duplicateSalesInvoice` والأنواع تُستورَد من المسار نفسه.
- **لا دائرة:** لا ملف في `invoice/` يستورد من `SalesInvoiceEditor.tsx`، و`SalesInvoicePrintView.tsx` يأخذ أنواعه من
  `invoice/invoiceTypes.ts`.
- **ترتيب الـhooks والتأثيرات كما كان:** كل hook جديد يُنادى في موضع الكتلة التي حلّ محلّها. حالة القبض (557–574) تبقى مُعلنةً
  في الملف الأصلي لأن تأثيرَين قبل الكتلة (993–1024) يقرآنها.
- **المكوّنات على مستوى الملف لا داخل مكوّن،** وإلا أُعيد تركيب الحقول مع كل حرفٍ وضاع التركيز.
- **`viewMode ? undefined : <X/>`** تبقى عند `header` و`totals` لأن الغلاف يفحص وجودهما، وترتيب مصفوفة `tabs` ثابت لأنها
  تُتَتبَّع بالرقم.
- **حارس اسم الصنف:** كل ملفٍ جديد فيه تسمية أصناف يُضاف إلى `SALES_LINE_NAMING_SOURCES` في
  `frontend_v2/utils/productDisplayName.test.ts`.

#### التحقّق من كل تذكرة

1. سكربت مطابقة: مجموع أسطر القطع = أسطر الأصل، وما زاد أو نقص يُحكم عليه سطراً سطراً.
2. بوّابات الواجهة كاملة، وقراءة الفرق، والمراجعة.
3. اختبارات المتصفح لشاشة البيع (19 ملفاً، 96 اختباراً) مقابل نتيجتها قبل البدء.
4. صور الشاشة قبل وبعد: جديدة، ومسودة، ومرحّلة، ومرتجع، والواجهة المبسّطة.

#### لم يُطلب

- `InvoiceForm.tsx` (4,629)، والروابط الثقيلة: `accounting` → `sales` (36) و`logistics` (26)، و`core` → الجميع،
  و`inventory` → `sales`، و`partners` → الثلاثة. تُفصَّل بقرارٍ من المالك.

## معيار الإنجاز

- **كل SPLIT:** سكربت التطابق نظيف؛ مجموعة أسماء الوحدة قبل النقل محتواةٌ في الحزمة بعده؛ اختبارات الـapp ومستورديه؛
  `lint-imports`؛ `core/tests/test_docs_freshness.py`؛ بوّابة الهجرات بـ`KTRA_MIGRATIONS_DB`؛ ولا وحدة جديدة فوق نحو
  1,500 سطر إلا بسببٍ مكتوب.
- **كل CYCLE:** العقد الجديد أخضر، ويسقط إن أُعيد الاستيراد (يُجرَّب مرّة)؛ واختبار المسار أخضر قبل وبعد.
- **نهاية كل دفعة:** البوّابة الكاملة، وpush، وCI أخضر، والنشر (`docs/agents/deploy.md`). لا هجرات في الخطة كلها.
- **التراجع:** كل تذكرة commit واحد يُعكس وحده.

## خارج الخطة

ACC-EXPIRY-2 مؤجّلة بمواصفتها في `docs/agents/handoff.md`، ولا تدخل هنا. وما يُكتشف من أعطالٍ أثناء النقل يُسجَّل
ويُعالَج بتذكرته، والثغرة الأمنية تسبق غيرها.
