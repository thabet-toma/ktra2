# accounting — دفتر الأستاذ المركزي: شجرة الحسابات، القيود، الشيكات، البنوك، الفترات المالية والعملات

## الغرض
`accounting` المصدر الوحيد للحقيقة المحاسبية: الحسابات والقيود والتقارير والشيكات والبنوك وصناديق FIFO؛ وغيره يستدعي `accounting.services.post_journal` أو `accounting.api`؛ والكود هو الحكم.

## أهم الملفات
- `accounting/api.py` — واجهة الكتابة/القراءة من خارج `accounting`.
- `accounting/services/` — حزمة الخدمات:
  - `accounting/services/numbering.py` — ترقيم المستندات.
  - `accounting/services/currency.py` — العملات وأسعار الصرف والتحويل وفحص سعر الدفع.
  - `accounting/services/named_accounts.py` — الحسابات المسمّاة وحلّها وإنشاؤها.
  - `accounting/services/fiscal_periods.py` — الفترات المالية والتحقق ومنع التداخل.
  - `accounting/services/journal.py` — الترحيل المركزي والتحقق وإعادة كتابة نصوص القيود والتدقيق.
  - `accounting/services/vat_periods.py` — فترات ضريبة القيمة المضافة وحارس الإقرار النهائي.
  - `accounting/services/unposting.py` — إلغاء ترحيل المستندات وحرّاس الفترة.
  - `accounting/services/year_end.py` — إغلاق السنة المالية.
  - `accounting/services/cheque_states.py` — حالات الشيك وانتقالاتها وتسمياتها.
  - `accounting/services/cash_accounts.py` — حلّ حساب الصندوق/البنك الافتراضي.
  - `accounting/services/cheque_posting.py` — ترحيل حركات الشيك وحساباتها.
  - `accounting/services/cheques.py` — تحويل الشيكات وإيداع دفعاتها.
  - `accounting/services/document_cheques.py` — شيكات المستندات وحارسها.
  - `accounting/services/cheque_reports.py` — محفظة الشيكات وآجال استحقاقها.
  - `accounting/services/bank_accounts.py` — الحسابات البنكية وكشوفها.
  - `accounting/services/cash_boxes.py` — الصناديق النقدية وحركاتها.
  - `accounting/services/expense_vouchers.py` — سندات المصروف.
  - `accounting/services/revenue_vouchers.py` — سندات الإيراد.
  - `accounting/services/voucher_batches.py` — السندات الدفعية وقواعد الترميز.
  - `accounting/services/bank_reconciliation.py` — المطابقة البنكية وقيود التسوية.
  - `accounting/services/partner_statement.py` — كشف حساب الشريك وأزواج العكس.
  - `accounting/services/partner_balances.py` — أرصدة الشركاء وربطها بالقيود.
- `accounting/views.py` — الـViewSets والتقارير.
- `accounting/models.py` — النماذج.
- `accounting/serializers.py` — عقود الـAPI.
- `accounting/opening_balance.py` — الأرصدة الافتتاحية.
- `accounting/fx_fifo.py` — طبقات FIFO للعملة الأجنبية.
- `accounting/cashbox.py` — حساب أب الصناديق وحساب رأس المال وتوليد أكواد الأبناء؛ وحساب الدفع من `resolve_cash_account` لا منه.
- `accounting/account_classification.py` — اشتقاق `Account.sub_type` وbackfillه.
- `accounting/urls.py` — الـrouter.
- `accounting/management/commands/open_fx_box_lot.py` — طبقة افتتاحية لصندوق FX.
- `accounting/management/commands/fix_logistics_unpost_cycles.py` — تصحيح دورات الإلغاء القديمة.

### تصحيح دورات إلغاء الترحيل القديمة (`fix_logistics_unpost_cycles`)
`fix_logistics_unpost_cycles [--tenant N] [--apply]` يشترط تعاكس الأسطر، وضماناته في القاعدة 38.
`repost`: الفترة مفتوحة والأثر بالأساس متعادل فيُرحَّل الأصل بـ`post_journal_entry`؛ `adjust`: الفترة مقفلة أو الأثر لا يتعادل أو الاختلاف في وسم الطرف وحده (فتُنفى أسطر العكس)، بقيد تسوية بمرجع `LOGISTICS_PAYMENT` والأصل غير مرحّل موسوم؛ `skip`/`report`: تخطٍّ وتقرير.

## الـModels
كلها في `accounting/models.py`، وكلٌّ يحمل `tenant` FK إلا `ChequeMovement` و`BankReconciliationLine` فيُنطاقان عبر الأب (`cheque`/`reconciliation`).
- `Account` — شجرة الحسابات؛ `sub_type` وفريد `(tenant, code)`.
- `JournalHeader` — القيد؛ `branch`/`currency` PROTECT.
- `JournalLine` — سطره؛ `amount_currency` موقَّع، `currency_code` NULL للأساس.
- `VoidedJournal` — الملغى؛ فريد `(tenant, reference_type, reference_id)`.
- `Cheque` — شيك؛ `partner` RESTRICT و`endorsed_to` SET_NULL.
- `ChequeMovement` — حركته؛ `cheque` CASCADE.
- `Bank` و`BankBranch` — البنك وفرعه.
- `BankAccount` — حساب بنكي؛ `account` OneToOne PROTECT.
- `BankReconciliation` — مطابقة الكشف.
- `BankReconciliationLine` — `journal_line` OneToOne (مرة واحدة).
- `CashBoxLedgerAccount` — الصندوق؛ `account` OneToOne تحت «1110»، فريد `(tenant, external_id)`.
- `CashBoxUserDefault` — افتراضي المستخدم؛ فريد `(tenant, user)`.
- `CashBoxFxLot` — طبقة FIFO؛ `source` و`remaining_fc`.
- `CashBoxFxConsumption` — استهلاك طبقة بمرجع القيد و`restored_at`.
- `CashTransfer` — تحويل؛ `amount`/`rate`.
- `CashCount` — جرد؛ `difference`/`status`.
- `ExpenseVoucher` — سند مصروف (#56)؛ `kind` (`normal`/`return`) و`beneficiary_partner` اختياري.
- `RevenueVoucher` — سند إيراد (#80)؛ مرآة المصروف.
- `PartnerAccountCodingRule` — ترميز؛ فريد `(tenant, partner)`.
- `FiscalPeriod` — فترة؛ `status`/`is_closed`.
- `ExchangeRate` — سعر؛ فريد `(tenant, from_currency, to_currency, effective_date)`.
- `TaxRate` — ضريبة؛ `tax_account` PROTECT وفريد `(tenant, code)`.
- `CostCenter` — مركز كلفة.
- `AccountingAuditLog` — تدقيق؛ `action`/`model_name`/`object_id`.
- `OpeningBalance` — افتتاح واحد لكل شركة؛ `entry_date` = البدء − يوم.
- `OpeningBalanceAccountLine` — بند حساب؛ طرف واحد؛ فريد `(opening, account)`.
- `OpeningBalanceStockLine` — بند بضاعة؛ `warehouse` إلزامي؛ فريد `(opening, product, warehouse)`.

### `Account.sub_type` — التصنيف الوظيفي
`sub_type` غرض مخزَّن للمنتقيات (خمس قيم أو NULL) يشتقّه `accounting/account_classification.py` (`classify_tenant_accounts`) روابط الخادم ← السلالة ← الاسم؛ و`backfill_account_sub_types` يملأ الفارغ فقط (القاعدة 37).

### الخزينة — الصندوق كيانٌ أول، وحسابُه في الشجرة وجهُه المحاسبي
`CashBoxLedgerAccount` يُنشأ بـ`create_cash_box` (حساب «1110» و`sub_type='cash_box'` ومرآة `bridge` مشتقّة)؛ `update_cash_box` يرفض تغيير عملة صندوق له طبقات FIFO؛ `set_default_cash_box` افتراضي واحد لكل شركة في معاملة؛ ولا حذف (القواعد 21–24).
`resolve_cash_account` المحلّ الوحيد: صريح ← افتراضي المستخدم (يُتخطّى إن خالف عملة المستند) ← الشركة ← الإعدادات ← الشجرة ← خطأ إرشادي (القواعد 20–24 و39).

### الأرصدة الافتتاحية — قيد موحّد واحد لكل شركة
`accounting/opening_balance.py`: `OpeningBalance` يُرحَّل مرة واحدة فيُنتج قيداً بمرجع `OPENING_BALANCE` وحركات `IN` عبر `record_stock_movement` بتاريخ `entry_date` (= `start_date − 1`) لا `today`؛ والأطراف بمرجع `PARTNER_OPENING`.
`assert_account_allowed` يرفض الذمم والمخزون و«3300» وحساب الطرف حفظاً وترحيلاً، و«3300» يستقبل الفرق عبر `resolve_opening_offset_account`؛ و`entry_date` بلا فترة مفتوحة يُفشل الترحيل ولا ينزلق التاريخ؛ والعكس بـ`unpost_document` يُرفض إن بيعت البضاعة؛ والمنتج التسلسلي لا تُنشأ له `ProductSerial`، و`serial_items` في الملخّص إرشاد لا يمنع الترحيل (القواعد 26–28).

## دوال الـservices العامة
التوقيعات الكاملة في `docs/history/modules/accounting.md`؛ الاسم وما يفعله مجمّعةً بالملف.
**`accounting/opening_balance.py`**
- `opening_balance_summary`؛ `save_opening_lines` (`None` لا يمسّ الرِّجل)؛ `get_or_create_opening`؛ `post_opening_balance` (ذرّياً)؛ `unpost_opening_balance`؛ `resolve_opening_offset_account` («3300»)؛ `assert_account_allowed`.
**`accounting/services/`**
- `post_journal` المسار الوحيد للإنشاء والترحيل ويرفض وسم طرف على غير ذمته إلا لقيد يعادل مرحلاً سطراً بسطر؛ `foreign_partner_tag_rows` حارسه؛ `unpost_document` حذف قيود مستند وعكس مخزونه ذرّياً بعد حارس الفترة.
- أسماؤها تصفها: `validate_journal_entry`، `validate_fiscal_period`، `assert_dates_open_for_unpost`، `assert_period_open_for_unpost`، `assert_no_final_vat_statement`، `create_fiscal_year`، `fiscal_year_start`، `assert_no_period_overlap`، `post_journal_entry`، `year_end_close`.
- `vat_period_totals` (مصدر ض.ق.م الوحيد من `JournalLine`)؛ `account_period_net`؛ `next_document_number`؛ `get_exchange_rate`؛ `convert_amount` (لا لدفعة)؛ `require_payment_rate` (غير الشيكل سعره مُدخَل)؛ `allocation_in_invoice_currency`.
- `transfer_cheque` (يحوّل الحالة ويقيّدها)؛ `deposit_cheques_batch`؛ `cheque_source_document`؛ `cheque_exchange_rate`؛ `post_cheque_movement_journal`؛ `cheque_wallet`.
- `create_bank_account` («1102»)؛ `bank_account_statement`؛ `close_bank_reconciliation` (لا إقفال بفرق)؛ `record_reconciliation_adjustment`؛ `rewrite_journal_texts` (استثناء على القاعدة 3: نصّ الوصف وحده في المرحّل، بسطر تدقيق).
- `partner_account_statement` (كشف الطرف بالمرصدة والمرساة والروابط)؛ `set_lines_amount_currency`؛ `statement_reversal_pairs`؛ `partner_posted_balance`؛ `attach_partner_posted_balance` (للقوائم)؛ `annotate_partner_posted_balance` (للصف الواحد والفلترة لا للقوائم).
- `resolve_expense_account`؛ `resolve_revenue_account`؛ `resolve_import_expense_account`؛ `create_expense_voucher` (فوراً، المستفيد اختياري)؛ `unpost_expense_voucher`؛ `create_revenue_voucher`/`unpost_revenue_voucher`؛ `upsert_coding_rule`؛ `batch_save_vouchers`.
- `resolve_cash_account` السلّم الوحيد؛ `resolve_default_cash_account`؛ `create_cash_box`؛ `update_cash_box`؛ `set_default_cash_box`؛ `cash_box_statement`؛ `cash_box_balance`؛ `cash_box_adjustment`؛ `create_cash_transfer`؛ `post_cash_count`؛ `resolve_forex_account`؛ `create_audit_log`.

## أهم الـAPI endpoints
الجرد المولَّد في `docs/API_INDEX.md`؛ غير البديهي:
- `journals/` (GET/POST) — `reference_kind` (#214-ب) بلا استعلام إضافي ويُرسَل ولو `None`؛ `post/` بـ`accounting.journal.post` و`reverse/` بـ`.unpost`.
- `cheques/` (GET/POST) — `DELETE cheques/{id}/` يرفض ذا حركة مرحّلة أو مستند مرحّل أو حالة تجاوزت اليد؛ `deposit-batch/` (POST) ذرّي و400 بـ`rejected` لكل ورقة.
- `vat-statements/` (GET/POST) — الاعتماد بـ`accounting.period.manage` وإعادة الفتح لدور `manager`؛ `fiscal-periods/` — `close/` 409 مع قيود غير مرحّلة إلا بـ`force`، و`status`/`is_closed` للقراءة فقط.
- `opening-balance/` (GET/PUT/POST) — `lines/` استبدال جماعي (الرِّجل الغائبة لا تُمَسّ، والبند الغائب من رِجل مُرسلة يُحذف، والمرحَّل يُرفض)؛ والترحيل بـ`accounting.journal.post` والعكس بـ`.unpost`.
- `bank-reconciliations/{id}/adjustment/` (POST) — `accounting.journal.create` + `finance.expense.create`/`finance.revenue.create`؛ `cash-box-accounts/` (GET/POST/PATCH) — إنشاء ذرّي، **لا DELETE** و`PUT`→`PATCH`، وصلاحيات `finance.cashbox.*`.
- `expense-vouchers/` و`revenue-vouchers/` (GET/POST) `create` يرحّل فوراً ولا PATCH/DELETE؛ `vouchers/batch-save/` (POST) 200 دائماً و`failed` لا يُسقط الباقي؛ `coding-rules/` لا POST.
- `cash-transfers/` لا تعديل ولا حذف؛ `cash-counts/` المرحّل لا يُعدَّل؛ `fiscal-periods/create-year/` يأخذ `start` أو `year` ويغلب `start` إن أُرسلا.
- **«قيد التسوية»** ليس نوعاً ثانياً ولا شاشة: وسم على القيد اليدوي `reference_type='ADJUSTMENT'` في `accounting/serializers.py` (`SOURCE_LABEL_MAP`).

## الاعتماديات
**يعتمد على:** `partners` و`tenants` (models مباشرة: `Partner`، `Tenant`/`Currency`/`TenantBook`)؛ `core` (services و`access`/`api_defaults`/`tenant_utils`)؛ واستيرادات كسولة: `inventory.services`، `sales`/`logistics` models وservices في `unpost_document`، و`SalesSettings`/`VatStatement` في حرّاس الضريبة.
**يعتمد عليه:** `sales`، `logistics`، `inventory`، `partners`، `core`، `hr`، `tenants`، `accountant_portal`، `accounting_office`، `after_sales`، `docshare`.

## قواعد لا يجوز كسرها
1. **كل قيد عبر `post_journal`** (فترة مفتوحة، توازن، idempotency، قفل)؛ ولا كتابة مباشرة لـ`JournalHeader`/`JournalLine`. `accounting/services/journal.py` (`post_journal`). (التفصيل: docs/history/modules/accounting.md §1)
2. **الكتابة من خارج accounting عبر `accounting.api` فقط**: `post_document`، `reverse_journal` (تجاوز وحيد لغارد المرحّل عند `unpost_original=True`)، `purge_journals`؛ و`no-direct-accounting-models` يمنع استيراد `accounting.models`. `accounting/api.py` (`post_document`). (التفصيل: docs/history/modules/accounting.md §2)
3. **لا تعديل على قيد مرحّل** (`JournalHeader.save` يرمي `ValidationError`)؛ التصحيح بقيد عكسي. `accounting/models.py` (`JournalHeader`). (التفصيل: docs/history/modules/accounting.md §3)
4. **التوازن دقيق بعد `quantize('0.01')`** ولا قيد بمجموع صفر. `accounting/services/journal.py` (`validate_journal_entry`). (التفصيل: docs/history/modules/accounting.md §4)
5.أ **سعر كل دفعة بعملة غير الشيكل من المستخدم لا افتراضي صامت**: كل مسارات الدفع بـ`require_payment_rate`؛ والشيك بسعر سنده، والتوزيع على فاتورة بعملة أخرى بـ`allocation_in_invoice_currency` لا بجدول الأسعار؛ والتسوية المولودة مع ترحيل الفاتورة النقدية وحدها تأخذ سعر الفاتورة.
5.ب **شبكة `post_journal`**: قيد بعملة غير الأساس بسعر 1 يُرفض. `accounting/services/currency.py` (`require_payment_rate`). (التفصيل: docs/history/modules/accounting.md §5)
6. **`base_debit`/`base_credit` من `exchange_rate` الرأس في `JournalLine.save`** وسعر ≤ 0 أو مفقود يفشل ولا يسقط إلى 1. `accounting/models.py` (`JournalLine`). (التفصيل: docs/history/modules/accounting.md §6)
7. **`amount_currency` عمود موقَّع واحد (مدين − دائن)**: يملؤه `JournalLine.save` من الاسميّ لغير سعر 1؛ وقيد الشيكل المعروف دولارُه يمرّره مساره في `lines_data`، و`post_journal` يرفض الإشارة المخالفة أو الرمز الغائب؛ والعكس (`reverse_journal` واليدوي) يقلب إشارته، واليدوي ينسخ عملة الأصل وسعره. `accounting/services/journal.py` (`_line_amount_currency`). (التفصيل: docs/history/modules/accounting.md §7)
8. **`nature` مفروضة**: `debit_only` يرفض الدائن و`credit_only` المدين. `accounting/services/journal.py` (`post_journal`). (التفصيل: docs/history/modules/accounting.md §8)
9. **`JournalLine.account` بـ`PROTECT`** ولا `debit`/`credit` سالبين (`CheckConstraint`). `accounting/models.py` (`JournalLine`). (التفصيل: docs/history/modules/accounting.md §9)
10.أ **الشريك على سطر الحساب الرقابي وحده**: `partner_posted_balance` يجمع أسطر الشريك بلا فلتر حساب، فوسم مخزون/ضريبة/وسيط يلغي الدائن.
10.ب **`post_journal` يفرضه** (`foreign_partner_tag_rows`): وسم على حساب الطرف أو حساب ذمم يمرّ؛ على صندوق/بنك/مخزون أو مصروف/إيراد يُرفض؛ وعلى غيره يُرفض إن كان للطرف حساب؛ معفًى `reverse_journal` و`mirrors_posted_lines=True`؛ والقيد اليدوي (`JournalHeaderSerializer` ثم `post_journal_entry`) لا يمرّ بالحارس.
10.ج **القديم يصلحه `fix_purchase_partner_tags`** (عرض افتراضاً، `--apply`): يزيل وسم غير الرقابي ويترك الملتبس. `accounting/services/journal.py` (`foreign_partner_tag_rows`). (التفصيل: docs/history/modules/accounting.md §10)
11. **اسم المستند من نوعه لا نوع مرجعه** (#214-ب): مرتجع البيع قيده `SALES_INVOICE` كالبيعة (وتغييره يمسّ idempotency)؛ والتفرقة عرضاً بـ`RETURN_KIND_LABELS` المطابق حرفاً لـ`frontend_v2/utils/documentTypeLabels.ts` (`invoiceKindLabel`). `accounting/serializers.py` (`RETURN_KIND_LABELS`). (التفصيل: docs/history/modules/accounting.md §11)
12. **كل قراءة مُنطاقة بالشركة**: `tenant is None ⇒ .none()`. `accounting/views.py` (`JournalViewSet`). (التفصيل: docs/history/modules/accounting.md §12)
13. **وكل مرساة تُكتب مُنطاقة**: حقول الـpk الكاتبة `TenantScopedPrimaryKeyRelatedField`؛ معرّف شركة أخرى «غير موجود». `core/api_defaults.py` (`TenantScopedPrimaryKeyRelatedField`). (التفصيل: docs/history/modules/accounting.md §13)
14.أ **الشيك لا يتحرك خارج جدول اتجاهه**: `INCOMING_TRANSITIONS`/`OUTGOING_TRANSITIONS`، و`transfer_cheque` ترفض الانتقال غير المسموح والحركة على سند غير مرحّل وتكتب `ChequeMovement` بقيدها؛ المظهَّر مخرجه `bounce`.
14.ب **استثناء تحرير المستند**: `record_document_cheque_unposting` يعيد `Draft` و`release_auto_sales_return_refund` يعيد `Received` بحركة `revert`؛ و`Returned`/`Draft` لا يبلغهما المستخدم بزرّ، والوسم `ChequeMovement.sales_return` بنيوي.
14.ج **تسوية مرتجع البيع تقرأ الحركة الفعّالة وحدها**: `linked_return_credit_summary` لا يعدّ حركة فُكّ قيدها أو فُرّغ وسمها سداداً. `sales/services/calc.py` (`linked_return_credit_summary`). (التفصيل: docs/history/modules/accounting.md §14)
15. **ما يعلنه الخادم للشاشة هو ما يقبله**: `allowed_movement_options` فارغة لورقة سندها غير مرحّل، و`needs_document_post`/`source_document` للمصدر. `accounting/services/cheque_states.py` (`allowed_movement_options`). (التفصيل: docs/history/modules/accounting.md §15)
16. **بنك الإيداع على الورقة لا في القيد**: القيد 1107 ÷ 1109، و`deposit_bank_account` المصدر الوحيد ويُلزَم مع بنوك نشطة. `accounting/services/cheque_states.py` (`CHEQUE_MOVEMENTS_NEEDING_BANK_ACCOUNT`). (التفصيل: docs/history/modules/accounting.md §16)
17. **`endorsed_to` و`deposit_bank_account` قراءة فقط**: يكتبهما `transfer_cheque` مع قيد الحركة؛ وما يقرأه القيد (المبلغ، الاتجاه، الطرف، العملة) مقفول ما دام المستند مرحّلاً. `accounting/serializers.py` (`ChequeSerializer`). (التفصيل: docs/history/modules/accounting.md §17)
18. **لا إقفال مطابقة بفرق ≥ 0.01**، وكل `JournalLine` تُطابَق مرة واحدة. `accounting/services/bank_reconciliation.py` (`close_bank_reconciliation`). (التفصيل: docs/history/modules/accounting.md §18)
19. **الفترة المُقفَلة لا تتغيّر إلا بـ`reopen/` بسبب مسجَّل**: لا تعديل ولا حذف، وحذف فترة فيها قيد مرحّل مرفوض، والتغيير مدقّق. `accounting/views.py` (`FiscalPeriodViewSet`). (التفصيل: docs/history/modules/accounting.md §19)
20. **حساب صندوق الدفع من `resolve_cash_account` وحدها** — لا «أول حساب نقدي»، وحساب طرف لا يُنتقى صندوقاً، و`attached_cash_account` يغلب `cash_or_bank_account`. `accounting/services/cash_accounts.py` (`resolve_cash_account`). (التفصيل: docs/history/modules/accounting.md §20)
21. **الصندوق يُنشأ بـ`create_cash_box` وحدها** (حساب وربط ومرآة بنداء ذرّي). `accounting/services/cash_boxes.py` (`create_cash_box`). (التفصيل: docs/history/modules/accounting.md §21)
22. **الافتراضي واحد لكل شركة مفروض في الخدمة داخل معاملة** لا بقيد شرطي. `accounting/services/cash_boxes.py` (`set_default_cash_box`). (التفصيل: docs/history/modules/accounting.md §22)
23. **لا حذف لصندوق** (التعطيل يخفيه)، و`PUT` يوجَّه إلى `PATCH`. `accounting/views.py` (`CashBoxLedgerViewSet`). (التفصيل: docs/history/modules/accounting.md §23)
24. **رصيد الصندوق من دفتر الأستاذ لا من المرآة** (`cash_box_balance`). `accounting/services/cash_boxes.py` (`cash_box_balance`). (التفصيل: docs/history/modules/accounting.md §24)
25. **`create_audit_log` معزول**: فشل سطر التدقيق لا يُرجِع معاملة المستدعي. `accounting/services/journal.py` (`create_audit_log`)؛ يحرسه `accounting/tests/test_audit_log_isolation.py`. (التفصيل: docs/history/modules/accounting.md §25)
26. **قيد افتتاحي مرحّل واحد لكل شركة** — مفروض في `post_opening_balance` تحت `select_for_update` لا بقيد شرطي؛ ولا ثانٍ إلا بعد عكس الأول. `accounting/opening_balance.py` (`post_opening_balance`). (التفصيل: docs/history/modules/accounting.md §26)
27. **أرصدة الذمم والمخزون لا تُدخل في بنود حسابات الافتتاح**: `assert_account_allowed` يرفضها (و`3300` وأي حساب مربوط بطرف) حفظاً وترحيلاً. `accounting/opening_balance.py` (`assert_account_allowed`). (التفصيل: docs/history/modules/accounting.md §27)
28. **بضاعة أول المدة بتاريخ `entry_date` لا `today`**. `accounting/opening_balance.py` (`post_opening_balance`). (التفصيل: docs/history/modules/accounting.md §28)
29. **سند المصروف (#56) بلا مورّد إلزامي**: `beneficiary_partner` اختياري، و«على الحساب» بلا مستفيد على «2101»؛ الترحيل حصراً عبر `create_expense_voucher` والتراجع بـ`unpost_expense_voucher`. `accounting/services/expense_vouchers.py` (`create_expense_voucher`). (التفصيل: docs/history/modules/accounting.md §29)
30. **سند الإيراد (#80) مرآة المصروف بعكس الاتجاه**: `payer_partner` اختياري و«على الحساب» على «1103» أو ذمّة الدافع؛ الترحيل عبر `create_revenue_voucher`/`unpost_revenue_voucher`؛ وضريبته على `TaxRate.tax_account` (sales/both) ثم `2104`، وهي السلسلة التي تقرؤها `vat_period_totals`؛ و`kind` يقلب مدين↔دائن بمبلغ موجب. `accounting/services/revenue_vouchers.py` (`create_revenue_voucher`). (التفصيل: docs/history/modules/accounting.md §30)
31. **`next_document_number`/`TenantBook.get_next_number` ينشئان الدفتر كسولاً**: شركة سبقت نوع مستند جديد لا تُعطَّل (`book_number=0`). `accounting/services/numbering.py` (`next_document_number`). (التفصيل: docs/history/modules/accounting.md §31)
32. **حساب السند نص حر أو ربط بالشجرة**: `voucher_account_entry_mode` (`free` افتراضاً · `linked`) تقرؤه `_voucher_account_entry_is_linked`؛ في `linked` يُرفض الاسم الحر ولا يُنبَت حساب، وفي `free` سلوك #56/#80؛ والغياب `free`. `accounting/services/revenue_vouchers.py` (`_voucher_account_entry_is_linked`). (التفصيل: docs/history/modules/accounting.md §32)
33.أ **مصدر واحد لض.ق.م (#79)**: `vat_period_totals` تقرأ `JournalLine` وحدها لا `SalesInvoice.tax_amount`، ولا مصدر سواها لـ`build_vat_statement` و`finalize_vat_statement` و`VatReportView` و`client_financial_summary`.
33.ب **حسابات الضريبة اتحاد**: المخرجات = `TaxRate.tax_account` (sales/both) ∪ (`2104` إن وُجد، وإلا كل `Liability` باسم يحوي «ضريبة»/«VAT»)؛ والمدخلات = `SalesSettings.vat_input_account` ∪ `TaxRate.tax_account` (purchase/both) ∪ (`1105` إن وُجد، وإلا كل `Asset` باسم يحوي «ضريبة»/«VAT»).
33.ج **لا أثر رجعي**: الكشف المحفوظ لا تُعاد كتابة أرقامه، و`vat_statement_diff_report` تقرأ الفرق بلا كتابة.
33.د **قفل الإقرار النهائي (A2-1)**: `assert_no_final_vat_statement` يرفض فكّ الترحيل **والترحيل** داخل فترة `final`؛ `final` حصراً بـ`finalize_vat_statement` ويُفتح بـ`reopen_vat_statement` بسبب مسجّل وللمدير. `accounting/services/vat_periods.py` (`vat_period_totals`). (التفصيل: docs/history/modules/accounting.md §33)
34.أ **كل استهلاك لطبقات صندوق FX مسجَّل ويُرجَع عند فكّ الترحيل**: `consume_fifo` يكتب `CashBoxFxConsumption` لكل طبقة بمرجع القيد، و`release_fifo_for_unpost` يردّ لنفس الطبقات ويختم `restored_at` ولا يحذف.
34.ب **دفعة رُحّلت قبل السجل** يُرفض فكّها (`UNTRACKED_CONSUMPTION_MESSAGE`) إن كان لصندوقها طبقة أقدم من القيد؛ وكل عكس لقيد مستهلِك يمرّ بـ`release_fifo_for_unpost`، وعكسٌ تتبعه إعادة ترحيل بالأسطر نفسها بلا استهلاك (`split_logistics_overpayments`، `audit_deal_payment_currency`) لا يُرجِع، لأن العملة لم تعد للصندوق. `accounting/fx_fifo.py` (`consume_fifo`). (التفصيل: docs/history/modules/accounting.md §34)
35. **طبقة افتتاحية لصندوق بلا طبقات**: `open_box_with_counted_lot`/`open_fx_box_lot` تنفّذ ذرّياً قيد `FX_BOX_OPENING_ADJUST` يصفّر الرصيد ثم طبقة `opening` بقيد `FX_BOX_OPENING` مقابل حساب يختاره المالك؛ يرفض صندوقاً له طبقات أو حركة صافية بعد التاريخ. `accounting/fx_fifo.py` (`open_box_with_counted_lot`). (التفصيل: docs/history/modules/accounting.md §35)
36. **القيد وعكسه في كشف الطرف زوج يُسمّى ولا يُحذف**: `statement_reversal_pairs` يعرف العكس بـ`JOURNAL_REVERSAL` أو «عكس (ال)قيد #N» أو نوع `_UNPOST`/`_REVERSAL`، **ويقرن فقط إن صفا على الطرف صفراً**. `accounting/services/partner_statement.py` (`statement_reversal_pairs`). (التفصيل: docs/history/modules/accounting.md §36)
37. **`Account.sub_type` تصنيف مشتق لا قيمة حرة**: قيمه الخمسة أو NULL، ويُشتقّ عند الإنشاء وفقط إن كان فارغاً، والصريح أقوى؛ وحساب الطرف يأخذ تصنيفه من نوع الطرف وينتقل معه عند تغيير النوع (`sync_partner_accounting`)؛ و`backfill_account_sub_types` يملأ الفارغ فقط؛ **لا قيم جديدة في `ACCOUNT_TYPES`**. `accounting/account_classification.py` (`classify_tenant_accounts`). (التفصيل: docs/history/modules/accounting.md §Account.sub_type)
38. **`fix_logistics_unpost_cycles` تقرير افتراضاً ولا يكتب إلا بـ`--apply`**: يطابق الأصل بعكسه بالرقم في الوسم لا بالمرجع وحده، وينفّذ كل صف في معاملة ذرّية وسطر تدقيق، والتشغيل الثاني بلا عمل ولا يُحذف قيد. `accounting/management/commands/fix_logistics_unpost_cycles.py` (`Command`). (التفصيل: docs/history/modules/accounting.md §تصحيح دورات إلغاء الترحيل القديمة)
39. **قيود الخزينة**: تغيير عملة صندوق له طبقات FIFO مرفوض، والسحب فوق الرصيد مرفوض، والتحويل بين عملتين أجنبيتين مرفوض؛ وتحويل الشيكل إلى صندوق أجنبي عبر `fx_fifo.transfer_ils_to_fx` وحدها (قيد مباشر بجانبها يفسد طبقات FIFO)، والعكس بتكلفة FIFO عبر `build_fx_payment_lines`. `accounting/services/cash_boxes.py` (`update_cash_box`، `cash_box_adjustment`، `create_cash_transfer`). (التفصيل: docs/history/modules/accounting.md §الخزينة)

## الاختبارات
تحت `accounting/tests/` ما لم يُذكر غيره:
- الضريبة والفترات: `test_vat_*`، `test_fiscal_period_lock.py`؛ القيود والعزل والصلاحيات: `test_unpost_document.py`، `test_journal_*`، `test_accounting_permissions.py`، `test_audit_log_isolation.py`، `test_account_list_perf.py`.
- الشيكات والبنوك والافتتاحية: `test_cheque*`، `test_banks_and_reconciliation.py`، `test_opening_balance.py`.
- السندات والخزينة وFIFO: `test_expense_voucher_api.py`، `test_revenue_voucher_api.py`، `test_voucher_*`، `test_cash_box_*`، `test_fx_fifo.py`، `test_open_fx_box_lot.py`، `logistics/tests/test_attach_payment_box_selection.py`.
- كشف الطرف والعكس: `test_partner_statement.py`، `test_statement_reversal_pairs.py`، `logistics/tests/test_partner_statement_usd.py`، `sales/tests/test_invoice_context_tabs.py`.
- الإصلاح والتصنيف: `test_fix_*`، `test_account_sub_type*.py`، `test_payment_rate_*.py`.
