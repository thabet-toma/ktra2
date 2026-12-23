# sales — دورة البيع الكاملة: عرض سعر ← طلبية ← فاتورة ← تسليم ← تحصيل، مع سندات صرف المورّدين

## الغرض
`sales` يملك دورة البيع المالية: العروض والطلبيات وحجزها، وفواتير البيع بأنواعها الأربعة (`invoice_kind`)، والإرساليات والإشعارات وكشف ض.ق.م.
يلتقي الترحيل فيه `accounting` و`inventory` و`partners`، ويستضيف سندات صرف المورّدين التي يستهلكها `logistics`. التفصيل في `docs/history/modules/sales.md`.

## أهم الملفات
- `sales/models.py` — الإعدادات والفاتورة وبنودها والإرسالية والسندات والعروض والطلبيات.
- `sales/services/` — حزمة 19 وحدة لا-دورية و`__init__` يعيد التصدير.
- `sales/views.py` و`sales/serializers.py` — ViewSets والإجراءات وتحقّق الحمولة والبنود.
- `sales/urls.py` — 8 routers و3 مسارات تقارير (`core/urls.py`).
- `sales/agent_api.py` — بوت الفواتير (`/api/agent/...`) بحارس `X-Agent-Key` لأن `.importlinter` يمنع `core` من استيراد `sales.serializers`.

## الـModels
كلها في `sales/models.py`، وكل model يحمل `tenant` FK.
- `SalesSettings` — الإعدادات: سياسات المخزون والخسارة والموافقة، `cogs_cost_method` (`fifo`/`avco`/`standard`/`last_purchase`، يقرأه `inventory/services.py` (`record_stock_movement`))، `product_price_column`، `cost_variance_account`.
- `SalesInvoice` — `invoice_kind` (4 أنواع)، `status`، `amount_paid`، و`attached_cash_amount`/`attached_cash_account` نيّة دفع؛ `customer`، `journal`، `original_invoice`، `vat_statement`، وحقول الموافقة.
- `SalesInvoiceLine` — `serials` و`internal_note`/`customer_note`، و`name_snapshot` لقطة الترحيل (تُمسح بإلغائه، فارغة = `product_display_name`)؛ `product`.
- `DeliveryOrder` / `DeliveryOrderLine` — `delivery_number` و`status`؛ `invoice` nullable (`is_standalone`)، `movement`.
- `CustomerPayment` / `PaymentAllocation` — `amount`، `kind` (`receipt`/`refund`)، `auto_settled_invoice`، `refund_for_invoice`؛ توزيع بـ`conversion_rate`.
- `CustomerApprovalFields` — `customer_approval_status` (`not_required`/`pending`/`approved`/`rejected`)، `_at`/`_by`/`_note`/`_fingerprint` (sha256)؛ يرثه الثلاثة.
- `SupplierPayment` / `SupplierPaymentAllocation` — `amount`، `purchase_invoice`.
- `SalesQuotation` / `SalesOrder` — `status`، `valid_until`، `deposit_amount`؛ `quotation→order→invoice`.
- `CreditDebitNote` — `note_type`، `status`، `amount` (شاملاً الضريبة)، `partner` أي نوع، ربط واحد من `LINK_FIELDS` الخمسة، `journal`.
- `PartyRefundAllocation` — `amount`/`amount_base`؛ `refund→CustomerPayment` بمصدر واحد (`refund_allocation_one_source`) بين الإشعار والسندين ومرتجع الشراء.
- `CreditDebitNoteAllocation` — `amount`/`amount_in_invoice_currency`/`amount_base`؛ هدف واحد (`note_allocation_one_target`) بين فاتورتي البيع والشراء.
- `VatStatement` / `CustomerProductQuote` — `net_vat`/`unit_price`.

## دوال الـservices العامة
- `sales/services/foundation.py`: get_or_create_sales_settings، resolve_default_account، cost_variance_account_error، resolve_default_cost_variance_account.
- `sales/services/pricing.py`: sales_revenue_map، allocate_invoice_discount، sales_cogs_map، invoice_profits، last_sale_price.
- `sales/services/numbering.py`: reserved_quantity_map، reserved_stock_rows، guard_reserved_stock.
- `sales/services/calc.py`: recalculate_invoice_amounts، guard_loss_invoice، resolve_product_revenue_account، resolve_service_revenue_account، linked_return_credit_summary، sales_return_open_credit.
- `sales/services/journal_text.py`: نصوص وصف قيود الفاتورة وسند القبض ومزامنة ملاحظاتهما (`sync_sales_invoice_journal_text`، `sync_customer_payment_journal_text`).
- `sales/services/allocation_guards.py`: حرّاس توزيعات السندات وسقوف ردّ مرتجع البيع وأقفال الفواتير (`posted_allocations_total`، `guard_invoice_allocation_total`، `calculate_sales_return_refund_caps`).
- `sales/services/returnable_quantities.py`: الكميات القابلة للإرجاع من فاتورة البيع وحارسها (`returnable_lines_for_invoice`، `guard_sales_return_quantities`).
- `sales/services/settlement_checks.py`: فحوص تسوية القبض وقيود الذمم وحارس السندات قبل إلغاء الترحيل (`is_auto_cash_settlement`، `guard_invoice_payments_before_unpost`).
- `sales/services/delivery.py`: تسليم بنود الفاتورة والإرساليات المستقلة وحالة التسليم ومستنداتها (`deliver_invoice_lines`، `create_standalone_delivery_note`، `deliver_delivery_order`).
- `sales/services/customer_payments.py`: ترحيل سندات القبض والردّ وفكّ ترحيلها وتوزيعاتها (`post_customer_payment`، `unpost_customer_payment`، `allocate_customer_payment`، `deallocate_customer_payment`).
- `sales/services/cash_settlement.py`: التسوية النقدية التلقائية للبيع النقدي والشيكات المرفقة بالفاتورة (`_auto_settle_cash_sale`، `_settle_attached_cheques`، `release_auto_cash_settlement`).
- `sales/services/sales_return_refunds.py`: ردّ دفعة مرتجع البيع التلقائي وتحريره عند فكّ الترحيل (`release_auto_sales_return_refund`، `_process_sales_return_refund`).
- `sales/services/invoice_posting.py`: ترحيل فواتير البيع وقيدها المحاسبي (`post_sales_invoice`).
- `sales/services/invoice_collection.py`: إرفاق الدفع بالفاتورة والتحقق منه والتحصيل منها (`attach_payment_voucher`، `attach_voucher_and_post`، `collect_invoice_payment`).
- `sales/services/orders.py`: confirm_sales_order، convert_quotation_to_order، convert_order_to_invoice، convert_quotation_to_invoice، post_credit_debit_note، unpost_credit_debit_note، cancel_credit_debit_note، validate_credit_debit_note.
- `sales/services/note_allocation.py`: note_settles، note_unallocated، allocate_note، deallocate_note، auto_allocate_linked، release_note_allocations، note_open_targets، posted_invoice_settled_total.
- `sales/services/party_surplus.py`: party_surplus_rows، attach_refund_sources، guard_refund_sources.
- `sales/services/supplier_vat.py`: post_supplier_payment، unpost_supplier_payment، allocate_supplier_payment، build_vat_statement، finalize_vat_statement، reopen_vat_statement، vat_statement_diff_report.
- `sales/services/customer_approval.py`: record_customer_approval، approval_fingerprint، drop_approval_if_changed.

## أهم الـAPI endpoints
الجرد المولَّد في `docs/API_INDEX.md`؛ الكل تحت `/api/sales/` (`core/urls.py`). غير البديهي:
- `invoices/` و`payments/` و`delivery-orders/`: `If-Match` قديم ⇒ 412 `stale_document`؛ والإرسالية تُستبدل بصفّ (معرّف وETag جديدان).
- `post/` للفاتورة والسند يضيف `customer_approval_warning`؛ `invoices/{id}/delivery-order/` (قيد التنفيذ بلا أثر) بـ`sales.invoice.edit`، وإنشاء `delivery-orders/` المباشر والتسليم بـ`sales.invoice.post`.
- `collect/` بـ`sales.payment.create` (+`sales.invoice.post` مع `post_invoice`)؛ `duplicate/` بـ`sales.invoice.create`؛ `repeat-last-month/` يكتشف المصدر بـ`customer_id`.
- `payments/`: `auto_post=true` بلا `sales.payment.post` ⇒ 403 وإعداد `auto_post_payments` بلاها يبقيها مسودة؛ `deallocate/` بجسم `{"allocation": id}` ونطاق السند (404).
- `customer-approval/`: جسمها `{status, by_name, note}`؛ حالة مجهولة أو ملغى ⇒ 400؛ بصلاحية المستند.
- `quotations/{id}/convert/` و`orders/{id}/confirm/`/`convert/`/`deposit/`؛ وكلّها مع الإنشاء والتعديل والحذف والإلغاء بـ`sales.quotation.manage`، والتحويل لفاتورة +`sales.invoice.create`، و`deposit/` +`sales.payment.create` و`sales.payment.post`.
- `settings/current/` و`restore-defaults/`: FKs مقيّدة بالشركة عدا `default_currency`؛ `restore_defaults` بـ`sales.settings.manage`.
- `credit-debit-notes/` بصلاحيات `accounting.journal.*`: `allocation-targets/` بـ`.view` و`allocate/`/`deallocate/` بـ`.post`؛ ومرفقات الفاتورة تُحفظ فوراً لا معها.

## الاعتماديات
**يعتمد على:** `accounting` (`Account`, `JournalHeader`, `TaxRate`؛ و`post_journal`, `unpost_document`, `validate_fiscal_period`)؛ `inventory` (`record_stock_movement` والسيريال)؛ `partners`؛ `tenants`؛ `core` (`core/hooks.py` (`run_sale_event`) لأحداث فاتورة البيع الخمسة التي يسجّلها `after_sales/hooks.py`).
**يعتمد عليه:** `logistics` (`post_supplier_payment`)؛ `accounting`؛ `inventory`؛ `core`؛ `accountant_portal`؛ `after_sales`؛ `tenants`.

## قواعد لا يجوز كسرها
تفصيل كل قاعدةٍ ونصّها الكامل في `docs/history/modules/sales.md` تحت الرقم نفسه.
1. **الإشعار لأي طرف ودلالته من منظور ذمّته**: المدين Dr ذمّة الطرف والدائن عكسه؛ المقابل يختاره المستخدم، والفارغ يُحلّ من المستند المربوط ثم حسب النوع، ولا يُقبل حساب ذمم أو مخزون أو مجمِّع أو نقد أو بنك أو شيكات (`money_account_kind`)؛ والضريبة جزء من `amount` (مخرجات للعميل، ومدخلات 1105 للدائن)؛ الربط بمستند واحد مرحّل لنفس الطرف بلا مرتجع؛ المسوّي (مدين على دائن، أو دائن على عميل) يُوزَّع على المربوط بحدّ متبقّيه والزائد تحت الحساب، وعكسه لا يُوزَّع؛ المرحّل لا يُعدَّل (إلا سببه) ولا يُحذف؛ وإلغاء ترحيله عبر `unpost_document` يفكّ توزيعاته في المعاملة نفسها، والإلغاء للمسودة وحدها؛ وتوزيعه على فاتورة بيع يمنع إلغاء ترحيلها قبل فكّه. `sales/services/orders.py` (`post_credit_debit_note`).
2. **السالب والخسارة سياستان بثلاث حالات لا منطقيّان**: negative_stock_policy وloss_invoice_policy ∈ allow | save_only (حفظ بلا ترحيل) | block (منع الاثنين)؛ الحكم policy_blocks؛ والسالب يُفحص حفظاً وترحيلاً، وفاتورة `stock_on_post=False` يُفحص سالبها عند تسليمها لا ترحيلها؛ والخروج غير البيعي (تحويل، إخراج يدوي، مرتجع شراء) يعامل `save_only` كـ`block`؛ والخسارة تُقاس بتكلفة الطريقة المعتمدة لا بـ`avg_cost` دائماً؛ الخدمات والمراجيع معفاة. `sales/services/calc.py` (`guard_loss_invoice`).
3. **الخدمة معفاة من نفاد المخزون**: _validate_stock_lines يعفي is_service صراحةً، ومثله orders.py وnumbering.py ويجب أن تتّفق الثلاثة؛ والبضاعة تبقى خاضعة لسياسة السالب. `sales/serializers.py` (`_validate_stock_lines`).
4. **تعديل المحتوى يُسقط موافقة الزبون**: تنفيذ واحد للفاتورة والإرسالية وسند القبض؛ الافتراضي `not_required`؛ والحالة تُكتب من `customer-approval/` وحدها (للقراءة فقط في المُسلسِلات)؛ بصمة المحتوى دون الملاحظات تُسقط الموافقة إلى pending عند التغيّر، والملاحظة وحدها لا؛ الإرسالية تُستبدل بصفّ جديد فتُنقل حقولها. `sales/services/customer_approval.py` (`record_customer_approval`).
5. **الترحيل بلا موافقة الزبون يحكمه الإعداد داخل الخدمة**: customer_approval_post_policy ∈ allow (افتراضي) | save_only (منع)؛ الحارس في أول post_sales_invoice وpost_customer_payment؛ وفي allow تضيف استجابتا post/ customer_approval_warning؛ والإرسالية بلا حارس (شارة فقط)، وسندات الخدمات الداخلية `not_required` دائماً. `sales/services/customer_approval.py` (`assert_customer_approval_allows_post`).
6. **التزامن المتفائل**: ETag من updated_at للفاتورة وسند القبض والإرسالية؛ If-Match قديم ⇒ 412 stale_document قبل أي كتابة؛ ويلزم تحديث updated_at في كل تعديل، فيُذكر في `save(update_fields=[...])`؛ وبغياب الترويسة أو `*` لا فحص. `core/concurrency.py` (`OptimisticConcurrencyMixin`).
7. **لا تعديل ولا حذف لفاتورة غير مسودة**: يُرفضان بـPOSTED_DOC_WARNING مع can_unpost، وسند القبض المرحَّل لا يُعدَّل كذلك؛ والاستثناء الوحيد النصّ: ملاحظة الفاتورة وملاحظة السند وسبب الإشعار، عبر `PostedTextEditMixin` فيُحفظ وحده ويتبعه وصف القيد؛ والمرفقات في SystemAttachment فتبقى بعد الترحيل. `core/posted_text.py` (`PostedTextEditMixin`).
8. **رصيد العميل قبل/بعد لا يُشتقّ من المتبقّي**: `customer_balance_before_invoice` و`customer_balance_after_invoice` تقريب يطرح المتبقّي من رصيد اليوم فلا يطابق كشف الحساب، ولا يُعرضان على أنهما قبل/بعد؛ المصدر invoices/{id}/customer-ledger/ من partner_account_statement. `accounting/services/partner_statement.py` (`partner_account_statement`).
9. **قيد الفاتورة لا يُسوّي**: post_sales_invoice يدين الذمم بالإجمالي ويدائن الإيراد/الضريبة فقط ولا يمسّ amount_paid؛ المرفق يُحصَّل بسند قبض في المعاملة والتحصيل المفصّل يكبت التسويتين التلقائيتين ويحلّ محلّهما سند واحد؛ والبيع النقدي بلا صندوق ValidationError. والاستثناء قيد قديم لا يدين ذمماً (`invoice_journal_debits_ar`). `sales/services/invoice_posting.py` (`post_sales_invoice`).
10. **تبويبات السياق مكوّن واحد للجانبين**: `frontend_v2/components/shared/DocumentContextTabs.tsx` يخدم الجانبين بفارق api وside فقط، ولا جلب قبل فتح التبويب.
11. **لوحة الدفع مكوّن واحد للجانبين**: `frontend_v2/components/shared/DocumentPaymentPanel.tsx` يخدم الجانبين من deriveDocumentPayment وحدها، والزر «تسجيل دفعة» عليهما.
12. **سعر الدفعة بغير الشيكل**: require_payment_rate يشترطه (غيابه أو 1 ⇒ 400 على exchange_rate)؛ وتوزيع سند على فاتورة بعملة أخرى تحسبه `allocation_in_invoice_currency`: فاتورة الشيكل بسعر السند، وغيرها يحمل صفّها `amount_in_invoice_currency`، بلا جدول أسعار. `accounting/services/currency.py` (`require_payment_rate`).
13. **التحصيل من الفاتورة**: collect_invoice_payment يركّب post_sales_invoice ثم post_customer_payment ثم allocate_customer_payment ذرّياً. `sales/services/invoice_collection.py` (`collect_invoice_payment`).
14. **الفاتورة النقدية**: النقد غير المذكور يُكمَّل في السند، والنقص بعد نقد مذكور يرفض العملية كلها. `sales/services/invoice_collection.py` (`collect_invoice_payment`).
15. **نيّة الدفع على المسودة بلا أثر دفتري**: النقد في attached_cash_amount والشيكات Draft بلا أثر دفتري ولا amount_paid؛ تُكتب من attach_payment_voucher ولا تتجاوز الإجمالي؛ وعند الترحيل تُكنس في سند مقصوص على min(intent, remaining)؛ ولا يُمسح `attached_cash_amount` عند الترحيل لأنه سجلّ النيّة الدائم، والذي يُحرَّر مع إلغاء الترحيل هو سند `auto_settled_invoice`؛ وتظهر النيّة في `pending_payment_total` خارج المدفوع و`payment_status`. `sales/services/invoice_collection.py` (`attach_payment_voucher`).
16. **استرداد الفائض**: سند قبض من الدائن (Dr صندوق / Cr ذمّته) أو صرف للعميل (`kind='refund'`، بلا شيكات) يُطفئ مصادر فائض مسمّاة؛ ويُضاف مرتجع الفاتورة المرحّل (return_mode='invoice') من purchase_return_settlement مصدراً رابعاً؛ والأقفال بترتيب واحد: السند ثم مرتجعات الشراء بترتيب `id`؛ ولا يُوزَّع سند له PartyRefundAllocation على فواتير، وإلغاء ترحيل الإشعار يحذف روابط استرداده. `sales/services/party_surplus.py` (`guard_refund_sources`).
17. **amount_paid من التوزيعات المرحّلة**: لا يزيد إلا بتوزيع سند أو إشعار، وposted_allocations_total للسندات سقف الردّ النقدي؛ ويفصل audit_ar_integrity — عرضٌ افتراضي لا يمسّ قيداً — القديم (يُبلَّغ ولا يُصلَح أبداً) من اليتيم (يصلحه --fix/--apply). `sales/management/commands/audit_ar_integrity.py` (`Command`)؛ يحرسه `sales/tests/test_ar_integrity.py`.
18. **لا إلغاء ترحيل ولا حذف لفاتورة عليها سند قبض مرحّل**: guard_invoice_payments_before_unpost، ويُحرَّر قبل الحارس: auto_settled_invoice عبر `release_auto_cash_settlement` وrefund_for_invoice عبر `release_auto_sales_return_refund`؛ وسند الردّ اليدوي لا يُمَس. `sales/services/settlement_checks.py` (`guard_invoice_payments_before_unpost`).
19. **ردّ الدفعة عند مرتجع البيع**: الورق أولاً ثم النقد؛ سقف النقد = التوزيعات المرحّلة ناقص كل ورقة ليست `Collected` ولا `Settled` (مردودةً أو مرتدّةً أيضاً) وناقص ردود المراجيع السابقة؛ وسقف الورق = شيكات الأصل `Received` بأقدم استحقاق، والورقة كاملةً أو لا تُردّ؛ والمرتجع وأصله يُقفلان بترتيب `pk` ويُعاد جلبهما قبل قراءة السقف؛ وإن لزم نقدٌ ولا صندوق يُرفض الترحيل؛ ويقوده auto_refund_on_sales_return ومطفأً لا يقع ردّ بلا `{"refund": {...}}` صريح، ولا تُلفّقه الواجهة لأن غيابه يعني «اقرأ الإعداد». `sales/services/allocation_guards.py` (`calculate_sales_return_refund_caps`).
20. **ذمم الأصل تُقرأ بصافي مرتجعه المرتبط**: linked_return_credit_summary مصدر واحد للأعمار وFIFO؛ المرتجع المرحّل بعملة أصله ليس ديناً مستقلاً؛ رصيده المفتوح = إجماليه ناقص توزيعات الردّ ناقص ورق return_to_customer ذي قيد فعّال، والأصل لا ينزل عن صفر؛ وسند الردّ لا يتجاوز رصيده المفتوح ولا سقف النقد المشترك؛ وسند القبض لا يُوزَّع على مرتجع؛ و`amount_paid` على الأصل تحصيل نقدي لا يعيد المرتجع كتابته؛ والمرتجع الجديد يطابق الأصل شركةً وعميلاً وعملةً؛ ورصيد كل مرتجع من `sales_return_open_credit`، وغير المطبَّق منه (بلا أصل، أو تاريخيّ بعملة تخالف أصله ولا يُعدَّل) يظهر سالباً في `receivables-aging` وحده لا في `reports/aging/`. `sales/services/calc.py` (`linked_return_credit_summary`).
21. **وسم إعادة الورقة**: ChequeMovement.sales_return مرجع فكّ الترحيل (لا وسم في notes)؛ والتحرير يُعيد Received ويكتب revert ويفرّغ الوسم، وReturned نهائية في INCOMING_TRANSITIONS. `accounting/models.py` (`ChequeMovement`).
22. **تنبيه غياب السعر**: post_sales_invoice وdeliver_invoice_lines يجمعان تحذيراً لكل منتج سقط إلى FIFO لغياب التكلفة، ويعيده sales/views.py في cogs_warnings عند الترحيل والتحصيل والتسليم. `sales/services/invoice_posting.py` (`post_sales_invoice`).
23. **إعداد COGS وحساب الفروقات**: حساب فروقات غير فارغ يُرفض 400 إلا إن كان من شركة الإعدادات و`Expense` نشطاً ورقةً بلا أبناء بطبيعة None/both غير مساوٍ لـdefault_cogs_account وببادئته؛ وعند standard/last_purchase بلا حساب يُنشأ أو يُعاد استعمال `G+90` تحت أب حساب التكلفة، وإن وُجد بالكود نفسه حساب مخالف فـ400 بلا تعديله؛ والتغيير يُسجَّل في ActivityLog. `sales/serializers.py` (`SalesSettingsSerializer`).
24. **قيد COGS من حركات المخزون**: _build_cogs_journal_line_dicts يقيّد المخزون بمجموع total_cost والمبيعات بمجموع cogs_cost وإلا total_cost والفرق لحساب الفروقات؛ و`costs_by_product` إلزامي بلا احتياط إلى `avg_cost` لأن المتوسط ينحرف عن الطبقات؛ وcreate_standalone_delivery_note خارج القاعدة. `sales/services/calc.py` (`_build_cogs_journal_line_dicts`).
25. **مرتجع البيع يعود لطبقاته الأصلية**: sale_return المرتبط يجلب عند الترحيل وعند التسليم (`deliver_invoice_lines`) حركات صرف الأصل ويمرّرها `restores_movement`، و`void_delivery_note` يعكس الاسترداد؛ و`restore_partial` يفكّ استهلاك FIFO بعكس ترتيبه ويستعيد AVCO وحده تناسبياً؛ و`record_stock_movement` يعكس التكلفة بطريقة الأصل (تراكمياً لـ`standard`/`last_purchase` وبقيمة الطبقة لسواهما)؛ الكامل كلفته كلفة البيعة، وغير المرتبط أو الأكبر طبقة جديدة للفائض. `sales/services/invoice_posting.py` (`post_sales_invoice`).
26. **إلغاء الترحيل ذرّي**: في معاملة واحدة يُحرَّر السند التلقائي وتُعاد التسلسلات وتُعلَّق بطاقات الكفالة الحيّة بلا حذف عبر `core/hooks.py` (`run_sale_event`) بحدث `SALE_UNPOSTED` (ومرجع البيع بحدث `SALE_RETURN_UNPOSTED`) ثم unpost_document لأنواع SALES_INVOICE وSALES_DELIVERY_COGS وSALE وSTOCK_ISSUE، وتُصفَّر amount_paid وdelivered_quantity وتُحذف الإرساليات وتعود الشيكات Under_Collection → Draft. `sales/views.py` (`unpost_invoice`).
27. **الإيراد رقم واحد**: صافي (فاتورة، منتج) من sales_revenue_map وحدها، وتوزيع الخصم خطي على السطر أو المنتج؛ يستهلكه تقريرا المبيعات وحركة المخزون؛ يحرسه `core/tests/test_reports_stock_dimension.py`. `sales/services/pricing.py` (`sales_revenue_map`).
28. **اسم صنف السطر في الواجهة**: documentLineProductName تعرض اللقطة المجمّدة وإلا formatProductPrimaryName؛ الوجه والطباعة بها، ومطابقا الطلبية والعرض يحملان display_name؛ يحرسه `frontend_v2/utils/productDisplayName.test.ts`. `frontend_v2/utils/productDisplayName.ts` (`documentLineProductName`).
29. **ملاحظتا البند حقلان لا حقل**: internal_note لا تُطبع أبداً وcustomer_note وحدها تُرسَم تحت اسم المنتج في SalesInvoicePrintView.tsx؛ لا تدمجهما. `sales/models.py` (`SalesInvoiceLine`).
30. **الصنف أو العميل الموقوف لا يُرحَّل مستنده ولا يتحوّل**: ولو حُفظت المسودة قبل الإيقاف؛ assert_active_for_posting في post_sales_invoice لـinvoice_kind == SALE، وفي تأكيد الطلبية والتحويلات؛ ويعفى المرتجع والتسليم وسند القبض وسند الصرف والشيك والإشعار. `core/active_guard.py` (`assert_active_for_posting`).
31. **إجباري السيريالات يُرفض قبل الكتابة**: post_sales_invoice يستدعي assert_sales_serials_declared قبل recalculate_invoice_amounts؛ والبيع وحده معنيّ والمرجع يعيد وحدات فاتورته الأصلية. `sales/services/invoice_posting.py` (`post_sales_invoice`).
32. **التوزيعات لا تتجاوز الإجمالي**: guard_invoice_allocation_total بعد select_for_update على الفاتورة داخل معاملة. `sales/services/allocation_guards.py` (`guard_invoice_allocation_total`).
33. **خصم المخزون idempotent**: _post_stock_out_for_invoice يعود مبكراً إن وُجدت حركة reference_type="SALE" للفاتورة؛ ومثله issue_stock_from_invoice لـSTOCK_ISSUE. `sales/services/delivery.py` (`_post_stock_out_for_invoice`).
34. **delivery_status مشتقّ**: sync_invoice_delivery_status المصدر الوحيد وبنود الخدمات تُستثنى. `sales/services/delivery.py` (`sync_invoice_delivery_status`).
35. **المحجوز لزبون آخر ليس متاحاً**: guard_reserved_stock بعد قفل المنتجات ومفتاحه block_reserved_stock_sale. `sales/services/numbering.py` (`guard_reserved_stock`).
36. **رقم الفاتورة فريد**: قيد UniqueConstraint(["tenant","invoice_number"]). `sales/models.py` (`SalesInvoice`).
37. **حقل العميل يُكتب فيه ويُنشئ**: KitAutocomplete قابل للكتابة وسطر الإضافة يفتح CustomerQuickAddModal بالاسم والنوع Customer؛ وقبل الحفظ partners/lookup/?search= بأطول كلمة في الاسم مع تحذير لا منع؛ والمطابق من غير Customer يُعرض ولا يُختار. `frontend_v2/components/kit/KitAutocomplete.tsx` (`KitAutocomplete`).
38. **المرجع يُقيَّد على مشتري الأصل**: _enforce_return_party يرفض عميلاً يخالف original_invoice.customer ويشتقّه من الأصل حين يُغفل قبل العميل الافتراضي؛ الحارس على sale_return وpurchase_return ولا يمسّ مرجعاً بلا أصل. `sales/serializers.py` (`SalesInvoiceSerializer`).
39. **اسم المرتجع من نوعه لا من القيد**: قيد مرتجع البيع يبقى reference_type="SALES_INVOICE"، وpartner_account_statement يرسل reference_kind عبر _attach_statement_document_links وتقرؤه referenceTypeLabel. `accounting/services/partner_statement.py` (`_attach_statement_document_links`).
40. **المرتجع يُرحَّل من شاشته**: SalesReturnEditor.tsx فيه زر «حفظ وترحيل» ويسأل وجهة الردّ (auto_refund_on_sales_return) قبل الترحيل عبر invoices/{id}/post/؛ والفشل أو إلغاء الردّ يعرضان زرّ الترحيل. `frontend_v2/components/sales/SalesReturnEditor.tsx` (`SalesReturnEditor`).
41. **«متأخرة» بُعد مستقلّ عن حالة الدفع**: payment_terms_days على SalesInvoice ويشتق التاريخ بـresolve_due_date (الصريح يسمو)؛ و«متأخرة» بُعد فوق payment_status (document_overdue_state) بشارة ثانية وخيار ?payment_status=overdue. `core/payments.py` (`resolve_due_date`).
42. **المرجع لا يتجاوز القابل للإرجاع**: guard_sales_return_quantities على returnable_lines_for_invoice ومن _enforce_return_quantities؛ القياس بالمنتج لا بالسطر ويستثني المرجعُ المُعدَّل كمياته؛ و`returnable-lines/` تعرض أرقام الحارس نفسها. `sales/services/returnable_quantities.py` (`guard_sales_return_quantities`).
43. **خصم العرض قبل الضريبة ويعبر للفاتورة**: SalesQuotationSerializer._apply_totals يوزّع discount_amount بـallocate_invoice_discount والضريبة على الصافي؛ السالب يُرفض والمتجاوز يُقصّ؛ وconvert_quotation_to_invoice يحمل الخصم؛ و`SalesOrderSerializer` ما زال يخصم بعد الضريبة، فلا يُضاف خصم لشاشة الطلبيات قبل تصحيحه. `sales/serializers.py` (`SalesQuotationSerializer`).
44. **العميل والمنتج من الـtenant نفسه**: يُفحص عند الترحيل. `sales/services/invoice_posting.py` (`post_sales_invoice`).
45. **تجاوز حساب المنتج يسري على الخدمة**: _resolve_revenue_account_for_line يحترم تجاوز منتج الخدمة، والخدمة بلا تجاوز تسقط للحساب العام؛ وتجاوزا الفاتورة والتصنيف محروسَان بـnot is_service. `sales/services/calc.py` (`_resolve_revenue_account_for_line`).
46. **حسابا الإيراد لا على رأس الشجرة**: حقلا default_revenue_account_product/_service فارغان عند الإنشاء وresolve_product_revenue_account/resolve_service_revenue_account يملآنهما من 4101/4102؛ و`resolve_default_account(allow_parent=False)` تستبعد كل حساب له أبناء وتُمرَّر من كل مستدعٍ يقصد هدف ترحيل (الافتراضي `True` لا يستبعد)؛ والذمّة 1103 استثناء مقصود. `sales/services/foundation.py` (`resolve_default_account`).
47. **كشف ض.ق.م يقرأ الدفتر وحده**: build_vat_statement يستدعي vat_period_totals (الدفتر) وحدها؛ `SalesInvoice.vat_statement` للتتبّع لا للاختيار، وحارس الاحتساب المزدوج هو فرادة (شركة، من، إلى)؛ وفترة كشف `final` ترفض فكّ الترحيل في `unpost_document` والترحيل في `post_journal`، ولا يضعه إلا finalize_vat_statement ولا يرفعه إلا reopen_vat_statement. `sales/services/supplier_vat.py` (`build_vat_statement`).

## الاختبارات المهمة
تحت `sales/tests/` ما لم يُذكر غيره:
- الإشعارات: `test_credit_debit_note_any_party.py`.
- الفاتورة والترحيل: `test_sales_post_unpost_*.py`، `test_invoice_*.py`.
- التحصيل والسندات: `test_invoice_collect.py`، `test_payment_*`.
- المرتجعات: `test_sale*_return_*`.
- السياسات والحراس: `test_*polic*.py`، `test_block_loss_invoice.py`، `test_*_guard.py`، `test_ar_integrity.py`، `test_customer_approval.py`، `test_optimistic_concurrency.py`.
- العروض والطلبيات: `test_quotation_*`، `test_sales_orders.py`، `test_sales_price_resolver.py`.
- الحسابات وCOGS وض.ق.م: `test_cogs_*`، `test_default_account*`، `test_*revenue*`، `test_vat_statement_returns.py`، `accounting/tests/test_vat_single_source.py`.
- الصلاحيات والبوت: `test_write_perms_309.py`، `test_agent_last_price.py`.
