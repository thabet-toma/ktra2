# docshare — ملف التاريخ (النصّ الكامل قبل تنحيف DOCS-7)

هذا الملف أرشيف النصّ الكامل لوثيقة الموديول: القصص والأسباب والتفاصيل التي أُخرجت من الخريطة الحيّة في DOCS-7 (2026-12-22).
القواعد الحيّة وقائمة الملفات والـModels والـservices ونقاط الدخول في `docs/modules/docshare.md`.

# docshare — مشاركة المستندات برابط عام (سطح بلا مصادقة فوق مستندات المبيعات)

> مبني على قراءة الكود مباشرةً بتاريخ 2026-08-24 (DOC-SHARE). عند تعارض هذا الملف مع الكود، الكود هو المرجع.

## الغرض
تحويل مستندٍ داخلي إلى صفحة يفتحها **الطرف الآخر** — زبوناً كان أو مورّداً — على أي جهاز بلا حساب وبلا تطبيق: يراها، ويحمّلها PDF، ويطبعها — **ولعرض السعر: يقبله أو يرفضه فتنتقل حالته في النظام**.
قبل هذه الوحدة كانت المشاركة تحدث خارج المنصة (لقطة شاشة على واتساب)، ولم يكن في المستودع مكتبة PDF واحدة ولا قالب Django واحد.

**لماذا app مستقلة ولم تُضَف إلى `sales`:** الحجّة أمنية لا تنظيمية، وهي نفس حجّة `store` حرفياً — كل كود `AllowAny` يعيش في مجلد يقرؤه مراجع الأمن كاملاً في جلسة، ويبقى `sales/views.py` مئة بالمئة خلف المصادقة.
ويفرضها `.importlinter` أيضاً: `docshare` ممنوعة من استيراد `sales.serializers` و`sales.views`، فتبني قائمتها البيضاء الخاصة من `sales.models` — وهو المطلوب بالضبط.

**ليست وحدة مرخّصة** (`core/modules.py` لا يعرفها) — مثل المتجر تماماً. لا عَلَم تشغيل ثانٍ يمكن أن يتناقض مع الواقع: الرابط إمّا حيٌّ أو لا.

## مفتاح التشغيل: صفّ `DocumentShare` حيّ
`docshare/models.py` (`DocumentShare`) — جدول `document_shares`. «حيّ» تعريفه في مكان واحد: `DocumentShare.is_live` = لا مُبطَل (`revoked_at`) ولا منتهٍ (`expires_at`).

**المستند مربوط بـ`(doc_type, doc_id)` نصّاً وعدداً، لا بمفتاح أجنبي ولا بـ`GenericForeignKey`.**
الأنواع اليوم **الخامسة والعشرون** في `sales` و`logistics` و`after_sales` و`inventory` و`accounting_office`: مفتاحٌ أجنبيّ اختياريّ لكل نوع كان يعني عموداً جديداً مع كل توسيع، بينما النصّ + العدد يجعلان التوسيع **سطراً في `docshare/documents/` (`DOC_TYPES`) ودالّتين**.

**وتصحيحٌ لوعدٍ كان هنا: التوسيع ليس «بلا هجرة».** العمود كان `varchar(20)` يوم كان النوعان مبيعاتٍ فقط، و`local_purchase_invoice` اثنان وعشرون محرفاً. مفتاحٌ أطول من العمود **لا يرمي على MySQL بل يُلغي القيد بصمت**، وSQLite في مجموعة الاختبارات لا يكشفه أبداً — فتمرّ خضراءَ على ميزةٍ لا تحفظ شيئاً (نفس عطل `ActivityLog.action`). العمود الآن أربعون، والسقف يحرسه `docshare/tests/test_registry.py` (`test_doc_type_keys_fit_the_column`) بقياس أطول مفتاح في السجلّ مقابل `max_length` الفعلي. فالقاعدة الصحيحة: **التوسيع بلا هجرة ما دام المفتاح يسع العمود، والاختبار هو من يقول ذلك لا الذاكرة.**

**التوكن مخزَّن خاماً** — بخلاف دعوة المحاسب (`accountant_portal/models.py` (`AccountantEngagement`) تُهشِّر `invitation_token_hash`).
الفارق وظيفي: تلك تُستهلَك مرة واحدة، وهذه تُفتح مراراً و**يجب** أن يقدر المالك على إعادة نسخ الرابط من نافذة المشاركة بعد أسبوع — وذلك مستحيل مع تهشيرٍ أحادي. وهو اختيار Odoo نفسه (`access_token` خام على السجل).
المقابل معلوم ومقبول: تسريب نسخة القاعدة يسرّب الروابط الحيّة؛ يخفّفه الانتهاء الإلزامي (**لا خيار «بلا انتهاء»**) والإبطال الفوري و`secrets.token_urlsafe(32)` (‏256 بت).

**لا قيد فرادة على `(tenant, doc_type, doc_id)`:** الروابط المُبطَلة تبقى صفوفاً، لأن «من شارك هذا المستند ومتى؟» سؤالٌ يُسأل بعد الإبطال لا قبله. الفرادة على التوكن وحده.

## الأنواع الخمسة والعشرون — والجمهور هو ما يحكم ما يخرج
`docshare/documents/` **حزمة لا ملف** (نمط `logistics/views/` و`core/reports/`): العقد في `_contract.py` بلا استيراد نموذجٍ واحد (وترويسة الشركة `COMPANY_FIELDS`/`company_card` صارت في `tenants/letterhead.py` منذ #238 — يعيد `_contract.py` تصديرهما فلا يتغيّر مستورد)، والأنواع في وحدةٍ لكل جمهور. الفائدة ليست الحجم بل أن **حدود الجمهور صارت حدود ملف**: من يراجع «ماذا يرى المورّد؟» يقرأ `purchase_docs.py` كاملاً في جلسة.

| `doc_type` | النموذج | الطرف | الجمهور | ملاحظة |
|---|---|---|---|---|
| `sales_invoice` | `sales.SalesInvoice` (بيع/مرجع بيع) | `customer` | زبون | — |
| `sales_quotation` | `sales.SalesQuotation` | `customer` | زبون | **يقبل قراراً**؛ ومشاركةُ مسودّته تُرسلها |
| `sales_order` | `sales.SalesOrder` | `customer` | زبون | **يقبل قراراً** — التأكيد يحجز الكمية |
| `delivery_order` | `sales.DeliveryOrder` | `partner` | زبون | **كمياتٌ بلا أسعار** — `show_line_prices=False` |
| `customer_payment` | `sales.CustomerPayment` | `partner` | زبون | **المرحَّل وحده**؛ بلا جدول بنود |
| `credit_debit_note` | `sales.CreditDebitNote` | `customer` | زبون | بلا جدول بنود؛ السبب هو المتن |
| `purchase_invoice` | `logistics.PurchaseInvoice` | `partner` | مورّد | يخدم مرجعَ الشراء أيضاً (`is_return`): مرتجعُ الفاتورة (`return_mode='invoice'`) يُعنون «مرتجع فاتورة مشتريات» ويذكر رقمَي الفاتورة الأصلية، والقديمُ المجمّع «مرتجع شراء» |
| `goods_return` | `logistics.GoodsReturn` | `partner` أو `invoice.partner` | مورّد | **PRET-M5f**: مرتجعُ الإرسالية (`GRR-XXXX`) — **كمياتٌ بلا أسعار**، وبلا تكلفةٍ أو سريالاتٍ أو مستودع، كسند التسليم |
| `purchase_order` | `logistics.PurchaseOrder` | `supplier` | مورّد | **يقبل قراراً**؛ وزرُّه في محرِّر العرض — انظر أسفل |
| `logistics_deal` | `logistics.LogisticsDeal` | `partner` | مورّد | أغنى نموذجٍ بالحقول الحسّاسة |
| `supplier_quotation` | `logistics.SupplierQuotation` | `supplier` أو `supplier_draft_name` | مورّد | الطرف قد يكون **اسماً** بلا صفّ |
| `supplier_payment` | `sales.SupplierPayment` | `partner` | مورّد | **المرحَّل وحده**؛ مرآةُ سند القبض |
| `local_purchase_invoice` | `sales.SalesInvoice` (شراء/مرجع شراء) | `customer` (وهو المورّد) | مورّد | بلا شاشة — انظر أسفل |
| `warranty_card` | `after_sales.WarrantyCard` | `partner` أو `customer_name` | زبون | **وحدة مرخّصة**؛ صفحتها شهادة #238 بطاقةً واحدة عبر `page` (المنتهية تبقى على القالب العام) |
| `warranty_certificate` | `sales.SalesInvoice` (معرّف الفاتورة) | `partner` أو `customer_name` على البطاقات | زبون | **وحدة مرخّصة**؛ لا تُشارَك فاتورةٌ بلا بطاقةٍ قابلة للطباعة؛ `page` = شهادة الفاتورة، و`on_share` يكتب `issued` بقناة `share` |
| `service_order` | `after_sales.ServiceOrder` | `partner` أو `customer_name` | زبون | **وحدة مرخّصة**؛ التقدير بعد اعتماده |
| `purchase_rfq` | `logistics.PurchaseRFQ` | — (لا طرف واحد؛ الرابط إمّا خاصٌّ **بمستقبِل** عبر `PurchaseRFQRecipient.share`، وإمّا **عامٌّ** بـ`DocumentShare.is_public` — مواصفة #147) | مورّد | **لا يقبل قراراً — يقبل تسعيراً** (`quote` لا `decision`)؛ انظر §«تسعير المورّد» أدناه |
| `stocktake_count` | `inventory.Stocktake` | `inventory.StocktakeCountLink` (اسم العادّ ونطاقه) | موظف مستودع (`warehouse` — جمهورٌ ثالث) | **K3**: يقبل **عدّاً** (`count` لا `decision`/`quote`)؛ لا يرى مالاً؛ صفحته JSON في المسار `count/` لا القالب العامّ — ورمزُه يردّ 404 على `/s/<token>` قبل تسجيل مشاهدة. تفصيل العقد في `modules/inventory.md` |
| `payment_notice` | `accounting_office.Obligation` (الالتزامُ مرجعَ الإشعار) | `OfficeClient` (اسمُه ورقمُ ملفّه الضريبيّ) | زبون | **#285**: `doc_id` **التزامٌ** لا زبون — (الزبون، تاريخُ الاستحقاق) يُشتقّان منه فلا حقلَ إضافيّ في `DocumentShare`؛ `page` = ورقةٌ بأسطرٍ ملوّنة (أحمر «عليك» · أخضر «إلك» · رماديّ قريبٌ من الصفر) لأن قائمةَ `line_row` البيضاء بلا حقل نبرة؛ صلاحيتُه `office.clients.write`، **ووحدةٌ مرخّصة** (`"module": "accounting_office"`) و**نطاقُ `visible_clients` في سطح الإدارة** (`"scope"`) و**لا يُنشَأ من الباب العامّ** (§«الجمهور والصلاحية») |
| `client_book_report` | `accounting_office.ClientBookReport` (صفُّ الرابط نفسه) | `ClientBook` → `OfficeClient` (اسمُ الزبون) | زبون | **#288/ب-١**: `doc_id` **صفُّ رابطٍ** لا تقريراً محفوظاً — الأرقامُ تُحسَب عند كل فتح من `book_reports.report_payload` على الفترة المخزَّنة (محلولةً)، فلا تفترق الورقةُ عن حمولة الـAPI؛ `page` = جدولُ التقرير من `book_reports.table_payload` (تعريفُ الأعمدة الواحد مع ملفّ Excel) + «نسخة عمل»؛ صلاحيتُه `office.clients.write`، **ووحدةٌ مرخّصة** و**نطاقُ `visible_clients`** و**لا يُنشَأ من الباب العامّ**، وبابُه `POST client-books/<id>/reports/<kind>/share/` وحده. **ونطاقُه `none()` لمن لا يرى المبالغ** (`client_book_report_doc_ids`): الصفحةُ تُبنى بلا قناع، فالرقمُ الذي لا يراه العضوُ في الشاشة لا يُقرأ من رابطٍ في سطح الإدارة |
| `fee_receipt` | `accounting_office.FeePayment` | `OfficeClient` | زبون | **#283/ب**: `page` = ورقةُ إشعار قبضٍ بأسطر تخصيصاتها؛ الرقمُ من `FeePayment.receipt_number` المخزَّن — **لا يُولَّد ولا يُستهلك رقمٌ عند العرض**؛ والمبالغُ من `payments.receipt_payload` وحده؛ صلاحيةُ النوع نفسها، ووحدةٌ مرخّصة، ونطاقُ `visible_payments`، ولا إنشاءَ من الباب العامّ |
| `fee_statement` | `accounting_office.FeeStatement` (زبونٌ + فترة) | `OfficeClient` | زبون | **#283/ب**: `page` = ورقةُ كشف حسابٍ بثلاث مجموعات (فواتير · دفعات · شطوب) ورصيدٍ جارٍ وختاميّ من `payments.statement_payload`؛ `doc_id` صفُّ الكشف لأن الفترة تُجمَّد (والأرقامُ تُحسب عند القراءة)؛ نفسُ الصلاحية والوحدة والنطاق (`fee_statement_doc_ids`) |
| `fee_invoice` | `accounting_office.FeeInvoice` (الفاتورةُ نفسُها مستنداً) | `OfficeClient` (اسمُه ورقمُ ملفّه الضريبيّ) | زبون | **#282/أ٢/١**: `doc_id` **فاتورةٌ** لا زبون — الورقةُ تُبنى من الصفّ المرقَّم (مبلغٌ وضريبةٌ مؤرَّخة وسطورٌ من مسودّتها)؛ `page` = ورقةُ `fee_invoice.html` بحقول م4/1 الثمانية المبنيّة من التسعة (فلسطين، نسختان؛ وسعرُ الصرف مؤجَّل لغياب العملة) أو `§9א` السبعة (إسرائيل) وسطرِ «ليست فاتورة ضريبية» الثابت تحت العنوان؛ الصلاحيةُ والوحدة والنطاقُ كإشعار الدفع، **ولا يُنشَأ من الباب العامّ**، **ولا يكشف الرابطُ إلا فاتورته** |
| `office_data_export` | `tenants.Tenant` (المكتبُ نفسُه — لا صفُّ مستند) | — (الملفُّ كلُّه) | مكتب (`office` — جمهورٌ رابع، `AUDIENCE_OFFICE`) | **#290**: `doc_id == tenant_id` والمُحمِّل يرفض غيرَه فيصير مكتبٌ آخر **404**؛ `page` = تسعُ جداول المكتب (زباين · بطاقات · خدمات · التزامات · أوراق · تذكيرات · فواتير · دفعات · دفاتر) من `office_exports.full_export_tables` — نفسِ بناء ملفّ Excel بالجدول الواحد؛ صلاحيتُه `office.clients.all`، وبابُه `POST exports/full-link/` وحده (**ورفضٌ صريح في `DocumentShareViewSet.create`**: الرفضُ يمنع توليدَه بمفتاحٍ واحدٍ بلا شرط الدور ورؤية المبالغ) |
| `office_client_names` | `tenants.Tenant` (المكتب) | — | مكتب (`office`) | **#290**: بيانُ أسماء زبائن المكتب وعناوينهم (م111) — **لمكتبٍ نظامُه فلسطينيٌّ وحده** (`400` لغيره)؛ `doc_id == tenant_id` بالحارس نفسه؛ `page` جدولٌ من `office_exports.client_names_rows` (الاسمُ والعنوانُ من طرف الزبون ورقمُ الملفّ الضريبيّ)؛ صلاحيتُه `office.clients.all` وبابُه `POST exports/client-names/` وحده |

**ثلاث قواعد عرضٍ تعمّمت من هذه الأنواع، وكلٌّ منها منعٌ مقصود:**
- **`show_lines=False`** للسندات والإشعارات والكفالة: جدولٌ بعناوين «الصنف/الوحدة/الكمية/ض.%» فوق إيصال قبضٍ ضجيجٌ يُربك من يقرؤه. وتوزيعاتُ السند تنزل **صفوفَ بيانات** (فاتورةً فاتورةً بمبلغها)، و«على الحساب» **يُشتقّ طرحاً** لا يُقرأ من عمودٍ ثانٍ قد يخالفه.
- **`show_line_prices=False`** لسند التسليم **ومرتجع الإرسالية**: أعمدةُ السعر **تُحذف** لا تُملأ أصفاراً — عمودُ «السعر» تحته صفرٌ يقول للمستلم إن البضاعة مجّانية، وهو أسوأ من غياب العمود. ولنفس السبب لا يذكر وسمُ `og:description` الإجماليَ إلا متى وُجد.
- **السند غير المرحَّل لا يُشارَك أصلاً** (‏`_posted_only` في `voucher_docs.py`): ورقةُ إيصالٍ بيد الزبون على دفعةٍ لم تدخل الدفاتر تُنازَع لاحقاً، ولا سبيل لسحبها من هاتفه.

**والوحدة المرخّصة تُفحَص قبل الصلاحية** (`docshare/views.py` و`services.resolve_share`): شركةٌ لا تشترك بـ`after_sales` تتلقّى **404** لا 403 — قرارٌ قائم في `core/modules.py` (`require_module`): الوحدة غير المرخّصة تختفي كمسارٍ غير موجود بدل أن تُعلن عن نفسها. وترتيبُ الفحصين هو ما يجعل ذلك صادقاً: لو سبقت الصلاحيةُ الترخيصَ لردّ السطح 403 على مديرٍ يملك `"*"` — وهو إقرارٌ بوجود الوحدة. **ورابطٌ حيّ لوحدةٍ أُطفئت بعد إنشائه يردّ 410**: كان حيّاً يوماً فيفهم الزائر، وإبقاؤه عاملاً كان يعني أن وحدةً غير مشترَك بها تخدم صفحاتٍ للعالم.

**ما لا يخرج إلى المورّد** — لأنه سرُّنا لا سرُّه: `fees_percentage` و`shipping_cost_estimate` و`remaining_amount` على الصفقة (نسبةُ ربحنا وتقديرُنا وخطّةُ سيولتنا) · `alibaba_link` و`price_offer_id` و`original_offer_number` (من أين جئنا به، وبكم عرضه علينا غيرُه) · `import_*_remaining_rate` و`attached_cash_*` و`cash_or_bank_account` و`journal` (توزيعُ التكلفة المستوردة ودفاترُنا) · `landed_*` على البنود · `received_quantity` و`warehouse` و`serials` (ما جرى للبضاعة عندنا بعد وصولها). يحرسها `docshare/tests/test_purchase_leakage.py` بزرع القيم والبحث عنها **بكل صور تنسيقها** في الصفحة المُصيَّرة — البحث عن `7777.77` وحده يمرّ كاذباً لأن مرشّح `money` يطبعها «7,777.77».

## القرار: من يقبل، وماذا يتحرّك
**القرار خاصية النوع** (`DOC_TYPES[…]["decision"]`) لا فرعٌ في مكانين. كان اسم عرض السعر مثبَّتاً حرفياً في القالب **وفي** `services.record_decision` — موضعان متباعدان لحقيقةٍ واحدة، وأولُ نوعٍ ثانٍ يقبل قراراً كان سينسى أحدَهما.

| النوع | مَن يقرّر | القبول يفعل | الرفض يفعل |
|---|---|---|---|
| `sales_quotation` | الزبون | `sent` ← `accepted` | `sent` ← `rejected` |
| `sales_order` | الزبون | `confirm_sales_order` — تأكيدٌ **وحجزُ كمية** | **لا شيء في المستند** |
| `purchase_order` | المورّد | `confirm_purchase_order` — تأكيد | **لا شيء في المستند** |

**والقاعدة تعيش في خدمة واحدة يستدعيها الطرفان.** شروطُ تأكيد أمر الشراء كانت محبوسةً **داخل `PurchaseOrderViewSet.confirm`**، و`.importlinter` يمنع `docshare` من استيراد `logistics.views` — فكان البديل نسخَها (قاعدتان تنحرفان عند أول تعديل). استُخرجت إلى `logistics/services.py` (`confirm_purchase_order`)، ويحرس ذلك `logistics/tests/test_purchase_orders.py` (`test_confirm_rule_lives_in_the_service_not_in_the_view`) بقراءة مصدر الـview. **والحارس يسكن `logistics` لا هنا**: كان في `docshare/tests/test_order_decisions.py` فيستورد `logistics.views` استيراداً ساكناً — وهو نفسه العقد الذي يشرحه هذا السطر — فيكسر `lint-imports`. وما يقيسه بنيةُ `logistics` الداخلية، فالـapp يحرسها بنفسه؛ وما يخصّ `docshare` (أن القبول من الرابط يؤكّد الطلبية فعلاً) مقيسٌ سلوكياً في ملفه.

**وحالةُ «مؤكدة» واحدةٌ مهما كان المُقِرّ:** أن نضغط نحن «تأكيد» بعد مكالمةٍ مع المصنع، أو أن يضغط المصنع «موافق» على الرابط — كلاهما يقول إن الطلبية مُتَّفقٌ عليها. **ومَن أقرّ ومتى** يُسجَّل في `DocumentShare` (الاسم والتوقيت وIP والسبب) وفي `ActivityLog`، لا في عمود الحالة.

**ولماذا الرفضُ لا يُلغي — خلافاً لـOdoo:** `cancelled` في هذا المستودع **طريقٌ بلا رجعة** — لا مسار «إلغاء الإلغاء» في شاشةٍ ولا في خدمة، والطلبية الملغاة لا تُحوَّل إلى فاتورة، **وإلغاء طلبية البيع يُفرِج عن الكمية المحجوزة** (أثرٌ في المخزون). فجعلُ ضغطةٍ من رابطٍ بلا تحقّق هويّة تغلق ذلك الباب مخاطرةٌ لا يقابلها مكسب. بوابةُ Odoo خلف حساب مورّدٍ معروف؛ وهذا رابطٌ يحمله من يحمله. الرفض يُسجَّل باسمه وسببه وتوقيته، **والإلغاء قرارُ صاحب المستند** في شاشته وهو يرى السبب.

**والسبب حقلٌ حقيقيّ** (`DocumentShare.decided_note`): «رفض المصنع» بلا «لماذا» تُلزم الموظف بمكالمةٍ ليعرف ما كان يسع الحقل أن يقوله. اختياريّ لا إلزاميّ (Odoo يُلزمه): ضغطةٌ تُمنَع على جوّالٍ بطيء أسوأ من سببٍ ناقص — والقرار نفسه هو المعلومة التي لا يجوز أن تضيع. يظهر في الصفحة بعد القرار، وفي نافذة المشاركة للمالك، وفي وصف `ActivityLog`.

**وقواعدُ العمل ترفض أحياناً، والزائر يقرأ لماذا:** تأكيدُ طلبيةٍ بكميةٍ لا تكفي يرمي `ValidationError` من `confirm_sales_order` — تلفّه `record_decision` إلى `DecisionRefused` فتُعاد الصفحة كاملةً بالسبب العربي وحالة 409. **وسببُ الرفض يُعرَض خارج صندوق القرار وقبله**: كان بداخله فكان يظهر في الحالة الوحيدة التي لا يحتاجه فيها أحد (البابُ مفتوح) ويختفي في كل حالةٍ وقع فيها الرفض فعلاً — فيضغط الزائر ثانيةً وثالثة بلا كلمةٍ تشرح.

## النقاط

| الطريقة | المسار | ماذا يفعل |
|---|---|---|
| GET | `s/<token>` · `api/share/<token>/` | صفحة المستند (HTML خادمي) — `docshare/views.py` (`DocSharePublicView`) |
| POST | `s/<token>/decision/` | قبول الزبون أو رفضه لعرض السعر — `docshare/views.py` (`DocShareDecisionView`) |
| POST | `s/<token>/quote/` | تسعير المورّد على طلب عرض سعر — `docshare/views.py` (`DocShareQuoteView`)، ISSUE #115 |
| GET/POST | `api/share/<token>/count/` | **K3**: عدّ الجرد العامّ — `docshare/views.py` (`StocktakeCountView`)، JSON بلا مصادقة: قراءةُ أسطر نطاق الرابط وكتابةُ كمياتها على مسودّة الجرد. سقفان (قراءة 60/د، كتابة 30/د) بهوية `ClientIpScopedThrottle` — `REMOTE_ADDR` بلا `DRF_NUM_PROXIES`، وآخرُ `X-Forwarded-For` بإزاحة عدد الوكلاء معه — وجسمٌ >256 ك.ب ⇒ 413 قبل التفسير. ورمزُ العدّ لا يخدم صفحة `/s/<token>`: يردّ 404 قبل `record_view`. العقد الكامل في `modules/inventory.md` |
| GET/POST | `api/document-shares/` | سطح الإدارة: قائمة الروابط وإنشاؤها — `docshare/views.py` (`DocumentShareViewSet`). **الإنشاء يرفض `purchase_rfq` بـ400**: هذا السطح يُنشئ بجمهورٍ خاصّ ويعيد الحيّ القائم، فكان يُسلِّم رابطَ آخر مورّدٍ مسمّى (وصفحتُه معبّأةٌ بأسعاره) لنداءٍ مباشر؛ للطلبية بابان خاصّان: رابطُ المستقبِل عند الإرسال و`logistics/views/procurement.py` (`PurchaseRFQViewSet.public_link`). و**يرفض `stocktake_count` بـ400**: رابط العدّ بلا `StocktakeCountLink` توكنٌ ميت يردّ 404 على صفحة العدّ — بابه `POST /api/inventory/stocktakes/<id>/count-links/` وحده. **ويرفض `payment_notice` و`fee_invoice` بـ400 كذلك**: بابُهما «جاهز للإرسال» في مكتب المحاسبة، لأن هذا السطح يأخذ أيَّ `doc_id` متسلسلٍ يُخمَّن (§«الجمهور والصلاحية») |
| POST | `api/document-shares/<id>/revoke/` | إبطال فوري |

## تسعير المورّد على طلب عرض سعر (ISSUE #115، مواصفة #108 §٥)

**مسارٌ ثانٍ مستقلّ تماماً عن §«القرار» أعلاه — لا تمديدٌ لـ`record_decision`.**
تمديدُها كان يغيّر توقيع `apply` لأربعةَ عشرَ نوعاً لأجل نوعٍ واحد. الفروق
جوهرية لا تفصيلية:

| | القرار (`decision`) | التسعير (`quote`) |
|---|---|---|
| الكتابة | قبول/رفض | أسعارُ بنود |
| التكرار | مرّةً واحدة ثم يُقفل | يُعدَّل مراراً حتى إغلاق الطلبية |
| السبب | القرار نهائيّ بطبعه | السعر بيانٌ يُصحَّح |

**الآلية موازيةٌ حرفياً للقرار** لكن بمفاتيح خاصة بها: `DOC_TYPES[…]["quote"]`
(بدل `["decision"]`)، بمواصفة `QUOTE_DISPLAY_KEYS`/`QUOTE_LOGIC_KEYS`
(`docshare/documents/_contract.py`) و`docshare/services.py` (`submit_quote`)
بدل `record_decision`. الحمولة العامة اكتسبت مفتاح `quote` (إلى جانب
`decision` القائم) — `None` لكل نوعٍ لا يقبل تسعيراً.

**الاتجاه `PurchaseRFQRecipient.share → DocumentShare` لا العكس** —
`docshare` لا يستورد شيئاً من `logistics` غير `PurchaseRFQ` (للعرض) في
`documents/purchase_docs.py` وحدها؛ الكتابة الفعلية (`_apply_purchase_rfq_quote`)
تستدعي `logistics.services.submit_rfq_supplier_quote` — نفس نمط
`_apply_purchase_order_decision` مع `confirm_purchase_order`. `docshare/services.py`
العامّة لا تعرف بوجود `PurchaseRFQ` إطلاقاً.

**حمولة `purchase_rfq` قائمة سماحٍ منفصلة عن بقية الأنواع**: بنودها
`{id, seq, name, specs, quantity, unit}` — لا `unit_price`/`line_total`
(المورّد يكتب السعر، لا يقرأه) ولا `catalog_no`/`note`. مطابقةٌ حرفية
لـ`SUPPLIER_ALLOWED_KEYS` في `frontend_v2/utils/procurementColumns.ts`
(`getSupplierColumns`) — و`estimated_price` على `PurchaseRFQLine` **لا يُحمَّل
من القاعدة أصلاً** في استعلام الباني، فلا تسريب ممكن حتى بخطأ عرضٍ لاحق.
(الملاحظتان — عامة الطلبية ولكلّ بند — تُلحَقان في طبقة العرض لا في هذا
الباني نفسه، أدناه.)

**كلّ نصٍّ ثابتٍ في كتلة تسعير الطلبية ثنائيّ اللغة الآن** (ISSUE #133) —
عربيةٌ فوق إنجليزية في عنصرين منفصلين بـ`dir` كلٌّ له، لا اتجاهين في عقدة
نصٍّ واحدة، ومنها رسائل التحقّق التي يقدر المورّد أن يستحضرها فعلياً.
أسماء الأصناف تبقى بلا ترجمة. المواصفات (`specs`) انتقلت إلى سطرٍ صغير تحت
اسم الصنف، والعمودُ الذي أخلته صار عمود الملاحظة التي يكتبها المورّد لكلّ
بند (`note_<line_id>`). وعنوان الصفحة نفسه يتبع نطاق الطلبية (استيراد/شراء
محلّي) لا عنواناً ثابتاً. ثنائيّةُ اللغة هذه مقصورةٌ على كتلة تسعير الطلبية
وحدها — لا بقية أنواع المستند المشتركة في نفس القالب.

**رابطٌ خاصٌّ لكلّ مستقبِل لا رابطٌ واحد للطلبية**: `docshare/services.py`
(`create_share`) اكتسبت `dedupe: bool = True` — الافتراض يبقى «أعد استعمال
الرابط الحيّ» (لا إغراق مستندٍ بروابط عند ضغط «شارك» مرتين)، لكن طلبيةً واحدة
تخرج لعدّة موردين وكلٌّ يحتاج توكِنه **الخاص**؛ `logistics/views/procurement.py`
(`_wire_rfq_recipient_shares`، تُستدعى من `send/` و`recipients/`) يمرّر
`dedupe=False` فيمنح كلّ `PurchaseRFQRecipient` بلا `share` رابطاً جديداً.
هذا يتّكئ على أن `DocumentShare` **بلا قيد فرادة** على `(tenant, doc_type,
doc_id)` أصلاً — عدّة روابط لمستندٍ واحد مسموحٌ بنيوياً بلا هجرة.

**وجمهورُ الرابط راية صريحة لا استنتاج** (مواصفة #147): `DocumentShare.is_public`.
**لا يجوز** استنتاج «عامّ» من غياب صفّ المستقبِل — أيُّ عطبٍ يحذف مستقبِلاً كان
سيحوّل صامتاً رابطَ مورّدٍ مسمّى إلى رابطٍ عامّ، وهو عطبُ Odoo الموثَّق (بحاملِ
رمزٍ فقط، كلُّ مُرسِلٍ مجهولٍ يُنسَب إلى طرف السجلّ نفسِه).

**والجمهورُ جزءٌ من استعلام `active_share` لا فلترةٌ لاحقة** — وهذا **إصلاحُ عطبٍ
حيّ** كان قائماً: طلبيةٌ خرجت لموردين مسمَّين (`dedupe=False`) ثم طُلب لها رابطٌ
عامّ (`dedupe=True`) كانت تُعاد فيها **رابطُ أحدهم الخاصّ**، فيُوزَّع على العموم
و`_rfq_quote_prefill` تعرض أسعار ذلك المورّد لكلّ من يفتحه. الآن: `dedupe` يدوّر
**ضمن الجمهور وحده**، ورابطٌ عامٌّ حيٌّ **واحد** لكلّ طلبية.

**وثلاثةُ فروعٍ في `_apply_purchase_rfq_quote` بالترتيب**: مستقبِلٌ مسمّى ⇒ المسارُ
القائم بلا تغيير · مشارَكةٌ عامّة ⇒ `logistics.services.record_public_quote_request`
(صفٌّ في الانتظار، **لا عرضَ سعرٍ ولا مورّد**) · غيرُ ذلك ⇒ الرفضُ القائم. الترتيب
يمنع خفضَ مورّدٍ مسمّى إلى جدول الانتظار لو حمل رابطُه الرايةَ بعطبٍ لاحق.
**والتعبئةُ (`prefill`) معطَّلةٌ على الرابط العامّ بلا استثناء** — معناها «أسعارُ
صاحب هذا الرابط»، ولا صاحبَ واحدَ له؛ والفحصُ في موضعٍ واحد (`_rfq_public_share`)
يخدم التطبيقَ والتعبئة معاً فلا ينحرفان.

**وخانقُ الكتابة منفصلٌ عن خانق القراءة**: `doc_share_public_quote`
(‏`THROTTLE_RATE_DOC_SHARE_QUOTE`) — `doc_share_public` مضبوطٌ لرابطٍ يُقرأ مرّةً
أو مرّتين، وإعادةُ استعماله للإرسال كانت تعني عشراتِ العروض في الدقيقة من عنوانٍ
واحد. **ولا سقفَ على عدد الردود ولا إغلاقَ تلقائيّاً بالحجم ولا CAPTCHA** في هذا
الإصدار — مخالفةٌ واعيةٌ موثَّقة لا سهو.

**وثلاثةُ أبوابٍ تُغلق الرابط العامّ**: انتهاءُ الصلاحية (يتبع `reply_deadline`
لا الشهرَ الافتراضي — رابطُ **كتابةٍ** يجول بين مجهولين غيرُ فاتورةٍ تُقرأ مرّة) ·
الترسيةُ أو الإلغاء (تلقائياً) · «أوقف استقبال العروض» يدوياً
(`purchase-rfqs/{pk}/stop-public-link/`). **والصفُّ يُبطَل ولا يُحذَف** في الحالات
الثلاث — نفسُ قاعدة هذا الملفّ.

**وصورةُ المنتج تصل المورّد** (`Product.image_url` في `build_purchase_rfq` عبر
`.only(...)`) — بينما `estimated_price` يبقى **غيرَ محمَّلٍ من القاعدة أصلاً**،
ويقيس ذلك `tests/test_purchase_leakage.py` بالحقول المؤجَّلة. **المسارُ العامُّ
يمرّ من نفس البنّاء ونفس الاختبار** — بنّاءٌ موازٍ هو بالضبط كيف يعود التسريب.

**الردّ يولّد `SupplierQuotation`**: `logistics.services.submit_rfq_supplier_quote`
— مرّةً واحدة لكل مستقبِل (`PurchaseRFQRecipient.quotation` `OneToOne`)، والردّ
الثاني من نفس الرابط **يُحدِّث** بنود نفس العرض لا ينشئ عرضاً ثانياً. الاسم
المُدخَل يُسجَّل على `SupplierQuotation.supplier_contact`، والاسم/الـIP أيضاً
على `DocumentShare.decided_name`/`decided_ip` (تُحدَّث في كل إرسال، لا مرّةً
واحدة كحقل `decision`).

**ومصفوفة مقارنة الموردين (ISSUE #116، مواصفة #108 §٨) لا تصل هذا السطح
إطلاقاً** — قرارٌ مقصود لا سهوٌ: `GET /api/logistics/purchase-rfqs/<id>/comparison/`
داخليّةٌ بحتة، وليس لها `doc_type` في `documents.DOC_TYPES` ولا مرشَّحٌ لأن
يكون — الموردُ يرى بنودَه في رابطه الخاص وحده (`purchase_rfq` أعلاه)، لا
عروضَ غيره ولا «أقل سعر» ولا ورقة المقارنة. `docshare/tests/test_purchase_rfq_comparison_not_shareable.py`
يحرس القرار نفسه: يسمّي مرشَّح المفتاح ويثبت غيابه من السجلّ، لا مجرّد أن
سلسلةً عشوائية تُرفَض.

**السطح العام مسجَّل مرتين عمداً:** nginx على الإنتاج يخدم الـSPA من القرص ويمرّر `/api/` و`/admin/` و`/media/` و`/django-static/` وحدها إلى جانغو؛ وأي مسار آخر — ومنه `/s/…` — يسقط في `location /` فيردّ **صفحة الـSPA بحالة 200**. فالمسار القصير يحتاج سطر `location` جديداً (خطوة نشر أدناه)، وحتى يُضاف يعمل `/api/share/<token>/` كاملاً.

**ولا مسار مثبَّت في الصفحة إطلاقاً:** نموذج القرار والتحويل بعده يُشتقّان من التركيب الذي خُدمت منه الصفحة (`docshare/views.py` (`_mount_urls`)، عبر `resolver_match.namespace`).
هذا ليس تجميلاً: تثبيت `/s/` في النموذج كان يعني أن الصفحة تُعرض سليمةً من `/api/share/…` بينما يذهب ضغطُ «موافق» إلى `/s/…/decision/` فيردّ nginx صفحة الـSPA بحالة 200 — **لا خطأ ولا تسجيل ولا أثر**. عطلٌ صامت لا يكشفه اختبارٌ أخضر ولا فحصٌ بصري، ويحرسه الآن `docshare/tests/test_mount_parity.py` (يشغّل كل مسار على التركيبين).

النقطتان العامّتان بلا مصادقة إطلاقاً (`authentication_classes = []` في `docshare/views.py` (`DocSharePublicBase`)): توكنٌ يُرسَل إليهما لا يقدر أن يغيّر حرفاً في الرد. سقفهما `doc_share_public` (‏60/دقيقة، `core/settings.py`).

## سلّم الأخطاء — رسالة صريحة لا صمت

| الحالة | الرد |
|---|---|
| توكن غير موجود، أو المستند حُذف بعد المشاركة، أو نوعه لم يعد يُشارَك | **404** بصفحة «الرابط غير صالح» |
| الرابط منتهٍ أو مُبطَل | **410** بصفحة «انتهت صلاحية هذا الرابط» |
| قرار مرفوض (مكرّر · بلا اسم · على مستند لا يقبل قراراً · على عرض لم يعد في «أُرسل») | **409** والصفحة تُعاد كاملةً بالسبب في مكانه |

410 سابقةٌ قائمة في `accountant_portal/services.py`. تمييزه عن 404 لا يكشف أكثر من أن توكناً كان موجوداً يوماً، ومقابله زبونٌ يفهم ما جرى فيطلب رابطاً جديداً بدل أن يقف أمام صمت.

## الحمولة العامة — قائمة بيضاء إيجابية بثلاث طبقات
نفس معمار `store`: استعلام `.only()` ⇐ بانٍ صريح حقلاً حقلاً ⇐ اختبار يقارن **مجموعة** المفاتيح.

1. **الاستعلام** — `docshare/documents/sales_docs.py` (`load_sales_invoice`) و`docshare/documents/purchase_docs.py` (`load_purchase_invoice`, `load_logistics_deal`): `.only()` بأعمدة محصورة. التكلفة و`amount_paid` و`exchange_rate` وحسابا الإيراد والصندوق **لا تُحمَّل من القاعدة أصلاً** (محروسٌ بـ`get_deferred_fields`).
2. **البانِي** — `docshare/documents/_contract.py` (`payload`): **مُنشئٌ واحد لكل الأنواع**، لا قاموسٌ يجمّعه كل بانٍ بنفسه. الفرق ليس أناقة: حين كان كل نوع يبني قاموسه، كان مفتاحٌ زائد في نوعٍ واحد يمرّ ما دام اختبارُ ذلك النوع لم يُحدَّث. الآن **مجموعة المفاتيح خاصيةُ المُنشئ** (`PAYLOAD_FIELDS`)، فتسري على كل نوع جديد يوم كتابته. وبانٍ صريح لا `serializers.Serializer` لأن هذا السطح يُصيَّر HTML لا JSON.
3. **الاختبار** — `docshare/tests/test_public_leakage.py`: `assert set(keys) == WHITELIST` لا غياباً فردياً، ثم بحثٌ حرفي في الصفحة المُصيَّرة عن التكلفة المزروعة وعن الملاحظة الداخلية.

**فخّان أُغلقا صراحةً:**
- **`SalesInvoice` يخدم أربعة أنواع** — بيع، مرجع بيع، **شراء**، مرجع شراء. مشاركة سجلّ شراءٍ **كفاتورة بيع** تسرّب اسم المورّد وسعر التكلفة إلى زبون. الحصر إيجابي في `docshare/documents/sales_docs.py` (`SHAREABLE_INVOICE_KINDS`) ومحروس باختبار — **ولم يُرفَع مع توسيع السطح إلى الشراء، بل قُرِن بمرآته**: `purchase_docs.py` (`LOCAL_PURCHASE_KINDS`) يحصر الاتجاه الآخر إيجابياً كذلك، فلا يمرّ نوعٌ من بابٍ ليس بابه.
- **`SalesInvoiceLine` فيه ملاحظتان لا واحدة** — `internal_note` للموظف و`customer_note` للزبون، والفصل بنيوي في `sales/models.py`. السطح العام يقرأ `customer_note` وحده.

**«المدفوع» يُشتقّ لا يُقرأ:** `SalesInvoice.amount_paid` ليس مصدر حقيقة في هذا المستودع — يُستعمل `sales.services` (`posted_invoice_settled_total` — السندات والإشعارات الدائنة الموزَّعة)، وإلا عرض الرابط رقماً يخالف شاشة الموظف.
**وعرض السعر لا يعرض «مدفوع/متبقٍ»** إطلاقاً (`show_payment=False`): المستند غير مُحصَّل، والرقم عليه كذبة.

## الصفحة: أول قالب Django في المشروع
`docshare/templates/docshare/{base,share,notice}.html` (‏`APP_DIRS=True` مضبوط أصلاً، فلا تغيير في `TEMPLATES`).

**لماذا خادمية ولماذا بلا Tailwind:** زاحف واتساب/فيسبوك **لا ينفّذ JavaScript**، فصفحة SPA تُعطيه عنواناً فارغاً بلا معاينة. والصفحة الخادمية لا تمرّ ببناء Vite، فأنماطها في `<style>` داخل القالب — وهي الحالة الوحيدة في المنصة التي تسقط فيها قاعدة «Tailwind فقط» (نطاقها `frontend_v2/`).
`core/security_headers_middleware.py` يسمح بذلك: `style-src 'self' 'unsafe-inline'` و`img-src 'self' data: https:` (شعار Cloudinary يمرّ).

- **وسوم Open Graph** في `share.html`: العنوان والوصف والرابط، و`og:image` = شعار الشركة. **يُحذف الوسم كاملاً إن لم يكن للشركة شعار** — وسمٌ بقيمة فارغة يُنتج معاينةً مكسورة.
  قيد واتساب المعروف: الصورة ≥300px وبنسبة ≤4:1 وأقل من 600KB؛ شعارٌ أصغر لن يظهر في المعاينة.
- **منع الفهرسة بطبقتين:** ترويسة `X-Robots-Tag` (‏`docshare/views.py` (`_harden`)) + `<meta name="robots">`. و`Cache-Control: no-store` تُضبط في الـview لا بالـmiddleware، لأن `NoStoreAPIMiddleware` يغطّي `/api/*` وحده ومسار `/s/` خارجه.
- **«حفظ PDF» = طباعة المتصفح** (`@media print` بـ`@page{size:A4}`) — بلا مكتبة PDF على الخادم ولا في الحزمة. عربيةٌ مثالية، ويعمل على الجوال.
- **الأرقام والتواريخ** عبر `docshare/templatetags/docshare_fmt.py` — مرآةٌ خادمية دقيقة لقاعدة `frontend_v2/utils/formatNumber.ts` (‏`30490.00` تصير «30490»). التاريخ ميلادي صريح `YYYY-MM-DD` لأن التنسيق المحلّي بالعربية يُخرج هجرياً على بعض الأنظمة.

## قرار الزبون على عرض السعر
`docshare/services.py` (`record_decision`).

- **مشاركة عرضٍ ما زال مسودة تنقله إلى «أُرسل»** (`create_share`). بدون ذلك يضغط الزبون «موافق» فيسقط على آلة حالات `sales/models.py` (`SalesQuotation._assert_valid_workflow_transition`) — القبول لا يجوز إلا من «أُرسل». وهذا هو معنى الإرسال نفسه عند Odoo وZoho، ونافذة المشاركة تُعلنه قبل الضغط.
- **القرار لمرة واحدة**: `select_for_update` داخل معاملة — ضغطتان على «موافق» من جوالٍ بطيء طلبان، والثاني يرتدّ بـ409 لا يُعيد الكتابة.
- **`valid_until` المنقضي يُخفي الأزرار بلا تغيير الحالة في القاعدة** — إسقاط العرض إلى «منتهي» قرارُ النظام لا قرارُ زائرٍ فتح صفحة.
- **نوعٌ يعرف انتهاءه أفضل من مقارنة تاريخ يُصرِّح بمفتاح `DOC_TYPES[…]["expired"]`** (اختياري، #222): `docshare/views.py` (`_page_context`) يستدعيه إن وُجد بدل `valid_until < today` الافتراضية. `warranty_card` وحده يُصرِّح به الآن (`docshare/documents/aftersales_docs.py` — `warranty_card_expired`) لأن انتهاءها واقعةٌ (مرجع/إلغاء ترحيل) لا انقضاء مدّة — بطاقةُ جهازٍ أُرجع تبقى نهايتها في المستقبل ومع ذلك «غير سارية».
- **نوعٌ يُصيِّر صفحته بنفسه يُصرِّح بمفتاح `DOC_TYPES[…]["page"]`** (اختياري، #239): دالةٌ `page(document, share) -> html | None`. `docshare/views.py` (`DocSharePublicView`) يستدعيها **بعد** كل حرّاس الرابط (التوكن، الانتهاء/الإبطال، ترخيص الوحدة، الخانق) وبعد `record_view`، فيعيد HTML بـ`_harden` نفسها (`X-Robots-Tag`، `no-store`)؛ وإن أعادت `None` أو لم يصرّح النوع بها سقط الطلب إلى القالب العام كما كان بايتاً ببايت. يستعملها `warranty_card` و`warranty_certificate` (`docshare/documents/aftersales_docs.py` — `page_warranty_card`، `page_warranty_certificate`) لصفحة الشهادة المطبوعة من `after_sales/certificates.py`، و`payment_notice` (#285) لورقتها الملوّنة، و`fee_invoice` (#282/أ٢) لورقة فاتورة الأتعاب (`accounting_office.fee_invoices.render_sheet`) — وسببُ الثاني عقديٌّ لا جمالي: قائمةُ مفاتيح السطر في `line_row` عشرةٌ **بلا حقل نبرة**، وتلوينُها في القالب العامّ كان يوسّع عقداً يخدم ثمانيةَ عشرَ نوعاً لقاعدةٍ تخصّ واحداً. **والصفحة لا تمرّ بحمولة `payload`**: الحمولة تبقى تحرس القائمة البيضاء لواجهة JSON (`/api/share/<token>/`)، والقائمة البيضاء للشهادة في `certificate_context`.
- **خطّاف `on_share(document, user=None)`** (اختياري): يُستدعى عند إنشاء رابطٍ **جديد** فقط (لا عند إعادة رابطٍ حيٍّ قائم — `dedupe`)، ويستقبل المستخدم المنشئ. عرض السعر يرسل المسودة (`_send_draft_quotation`)، و`warranty_certificate` يكتب `issued` بقناة `share` لكل بطاقة غير منتهية (`after_sales/services.py` (`mark_card_issued`) مرةً واحدة للبطاقة مهما تكرّرت المشاركة أو سبقتها طباعة).
- **يُسجَّل**: الاسم المُدخَل (إلزامي)، والتوقيت، وIP — وفي `ActivityLog` عبر `core/activity.py` (`log_activity`). قيمة `action` من `choices` النموذج (`"update"`) والتفصيل في `metadata`: قيمة أطول من عمود `action` تُلغي القيد **بصمت** على MySQL وSQLite لا تكشفه.
- **المخاطرة المعلومة:** من يملك الرابط يستطيع أن يقرّر — لازمُ قرار «رابط عام بلا تحقّق هوية»، وهو سلوك Odoo نفسه.

## «شوهد» لا تكذب
`docshare/services.py` (`record_view`, `is_crawler`) — جلبُ الزاحف **لا يُحتسب مشاهدة**.
واتساب يجلب الرابط أثناء الكتابة **قبل الإرسال**، فاحتسابه يجعل المالك يرى «شوهدت الفاتورة» قبل أن يضغط هو زرّ الإرسال. المشاهدة تُكتب بـ`F()` لا بقراءةٍ ثم كتابة، ولا ترمي أبداً — العرض أهمّ من العدّاد.

## الجمهور والصلاحية — مفتاحان لا واحد
**الجمهور خاصيةٌ في `DOC_TYPES` (`audience`) لا تعليقٌ عليها**، لأن «تسريب» ليست صفة حقلٍ في ذاته بل علاقةً بينه وبين من يفتح الرابط: سعرُ الشراء سرٌّ أمام الزبون وحقيقةٌ يعرفها المورّد أصلاً (هو من كتبها لنا)، ونسبةُ ربحنا سرٌّ أمام الاثنين.

| المفتاح | الأنواع | من يأخذه افتراضياً |
|---|---|---|
| `sales.document.share` | `sales_invoice` · `sales_quotation` · `sales_order` · `delivery_order` · `customer_payment` · `credit_debit_note` · `warranty_card` · `warranty_certificate` · `service_order` | موظف المبيعات · `manager` بـ`"*"` |
| `purchase.document.share` | `purchase_invoice` · `goods_return` · `purchase_order` · `logistics_deal` · `supplier_quotation` · `local_purchase_invoice` · `supplier_payment` | موظف المشتريات · `manager` بـ`"*"` |
| `office.clients.write` | `payment_notice` (#285) · `fee_invoice` (#282/أ٢) · `fee_receipt` و`fee_statement` (#283/ب) · `client_book_report` (#288/ب-١) | مكتب المحاسبة: `accountant` و`office_manager` و`manager` بـ`"*"` · و`viewer` لا يأخذه |

`viewer` لا يأخذ أياً منهما. ولا مال في الرابط على الجانبين: يعرض ولا يكتب، وأقصى أثره نقلُ عرضٍ من «مسودة» إلى «أُرسل».

**و`payment_notice` استثناءٌ في ثلاثة أوجه، وكلُّها حرّاسُ تسريبٍ لا تفاصيل** (#285)، **و`fee_invoice` يتبعه فيها جميعاً** (#282/أ٢/١):

- **وحدةٌ مرخّصة**: النوعُ يعلن `"module": "accounting_office"`، فشركةٌ أُطفئ ترخيصُها لا تُصيَّر لها ورقةٌ تحمل أسماءَ زبائنها ومبالغهم: رابطٌ حيٌّ يردّ **410** (`resolve_share`) كشهادة ما بعد البيع، والنوعُ يخرج من `_allowed_doc_types` ومن القراءة والإبطال (`require_module` فيهما، **404**). وأمّا `POST` فيردّ **400** أصلاً (البند التالي) — قبل الترخيص، فلا يُقاس عليه.
- **ولا يُنشَأ من الباب العامّ**: `POST /api/document-shares/` يردّ **400** لهذا النوع كما لرابط عدّ الجرد. بابُه الوحيد «جاهز للإرسال» في مكتب المحاسبة (`accounting_office.appointments`)، وهو يختار الالتزامَ من `visible_clients`. وهذا السطح يأخذ **أيّ** `doc_id` (متسلسلٌ يُخمَّن)، فصلاحيةُ النوع وحدها — `office.clients.write` — كانت تكفي محاسباً ليتّخذ رابطاً عامّاً بأسماء زملائه ومبالغهم: صلاحيتُه لا تحمل `office.clients.all` ولا `office.amounts.view`.
- **ونطاقٌ في سطح الإدارة**: `"scope": payment_notice_doc_ids` يقصُر القائمةَ والقراءةَ والإبطالَ على `doc_id` المنتمي إلى التزامات `visible_clients(tenant, user)` — في `DocumentShareViewSet` (`_scoped_queryset`، وداخله `get_object` فتشمل الثلاثة). ورابطُ زميلٍ يردّ **404 لا 403**. والنوعان الوحيدان اللذان يعلنان هذا المفتاح اليوم (`payment_notice` و`fee_invoice` بنطاق `fee_invoice_doc_ids` على فواتير الزبائن المرئيّين)، والأنواعُ التي لا تعلنه لا تُفلتَر. **ونطاقُ `fee_invoice` يضمّ شرطاً ثانياً (#282fix/١)**: بلا `office.amounts.view` يُرجع `fee_invoice_doc_ids` فراغاً — الورقةُ تُفتح على `/s/` بلا مصادقة وبكل مبالغها، فسطرُ مشاركةٍ يُعطي العضوَ المقنَّع توكنَها للقراءة أو الإبطال. وإنشاءُ الرابط نفسِه (`fee_invoices.invoice_urls`) يسقط لهذا الشرط، فلا تُنشأ مشاركةٌ أصلاً.

**و`fee_receipt` و`fee_statement` على الاستثناء نفسه بحرفه** (#283/ب): وحدةٌ مرخّصة (`accounting_office`) و`400` من الباب العامّ و`"scope"` (`fee_receipt_doc_ids` على `visible_payments`، و`fee_statement_doc_ids` على `visible_clients`). وبابُهما الوحيد مكتبُ المحاسبة: `POST fees/payments/<id>/share/` و`POST fees/ledger/share/` — وكلاهما يمرّ بـ`visible_payments`/`visible_clients` ويسجّل صفَّ `FeeStatement` قبل الرابط. والفرقُ الوحيد عن `payment_notice` أن **إنشاءهما ليس في مسار قراءة**: الإشعارُ يُنشَأ من كبسةٍ صريحةٍ في ملفّ الزبون، لا من فتح شاشة.

**والصلاحية تُقرأ من النوع، ولم تكن.** كانت `DOC_TYPES[…]["permission"]` معلَنةً في السجلّ و**مهملةً** في `docshare/views.py`: الصلاحية المبيعاتية مثبَّتةً حرفياً في `list`/`retrieve`/`create`/`revoke`. لم يكن ذلك نزيفاً يوم كُتب (النوعان مبيعات)، لكنه كان يعني أن أول نوع شراء يجعل **موظف المبيعات يشارك فواتير المورّدين** وموظف المشتريات لا يقدر أن يشارك مستنده. الآن تُقرأ من السجلّ، والقائمة **مفلترةٌ** بما يملكه المستخدم لا محجوبةً كلَّها. يحرسه `docshare/tests/test_admin_api.py` (`test_permission_is_taken_from_the_type_not_hardcoded`) — وقد أُثبت أنه يُخفق على الكود القديم قبل أن يُعتمد.

## الواجهة
- `frontend_v2/services/docShareApi.ts` — عميل سطح الإدارة وحده. **الشركة تُحلّ داخل الوحدة** (`resolveTenantId`) على نمط `afterSalesApi.ts`، لا عند كل مستدعٍ: تركُها خياراً كان يعني رأس `X-Tenant-Id` مفقوداً بلا كسرِ بناءٍ ولا نوع — فيردّ الإنشاء «لم يتم تحديد الشركة»، و**الأسوأ** أن القائمة تُرجع `.none()` بصمت فتقول النافذة «لا رابط» ولو كان هناك رابط حيّ، فتُنشَأ روابط مكرّرة.
- `frontend_v2/components/shared/ShareDocumentModal.tsx` — نافذة واحدة تخدم كل الأنواع (النوع خاصية لا فرع): نسخ الرابط · إرسال واتساب · مدّة الصلاحية · الإبطال · «شوهد» · قرار الزبون.
- نقاط الالتحام — كلها في مصفوفة `toolbarActions` بجوار «طباعة»، والزرّ **معطَّل قبل الحفظ** (الرابط يشير إلى صفٍّ في القاعدة، ومسوّدةٌ في الذاكرة لا صفَّ لها) ويبقى **ظاهراً** لا مخفياً: زرٌّ يظهر ويختفي يجعل المستخدم يبحث عمّا رآه مرة.

| الشاشة | النوع |
|---|---|
| `frontend_v2/components/sales/SalesInvoiceEditor.tsx` | `sales_invoice` |
| `frontend_v2/components/sales/SalesQuotationsPage.tsx` (صفوف القائمة) | `sales_quotation` |
| `frontend_v2/components/procurement/invoices/InvoiceForm.tsx` | `purchase_invoice` (وهو نفسه مرجعُ الشراء حين `is_return`) |
| `frontend_v2/components/procurement/deals/DealForm.tsx` | `logistics_deal` |
| `frontend_v2/components/procurement/price-offers/PriceOfferForm.tsx` | `supplier_quotation` أو `purchase_order` — بحسب المستند المفتوح (`utils/documentBadges.ts` (`procurementShareTarget`)) |
| `frontend_v2/components/sales/SalesOrdersPage.tsx` | `sales_order` |
| `frontend_v2/components/sales/DeliveryNotesPage.tsx` | `delivery_order` |
| `frontend_v2/components/sales/SalesCustomerPaymentsPage.tsx` | `customer_payment` (المرحَّل وحده) |
| `frontend_v2/components/sales/SupplierPaymentsPage.tsx` | `supplier_payment` (المرحَّل وحده) |
| `frontend_v2/components/accounting/CreditDebitNotesPage.tsx` | `credit_debit_note` |
| `frontend_v2/components/aftersales/WarrantyCardsScreen.tsx` | `warranty_card` |
| `frontend_v2/components/aftersales/WarrantySendButton.tsx` («أرسل») — في `WarrantyPrintBar.tsx` و`WarrantyCardModal.tsx`؛ وشريط أدوات `SalesInvoiceEditor.tsx` بنافذةٍ خاصة | `warranty_certificate` (الفاتورة) · `warranty_card` (نافذة البطاقة)؛ يظهر بشرط الترخيص + `sales.document.share` (`useCanSendWarranty`) |
| `frontend_v2/components/aftersales/ServiceOrdersScreen.tsx` | `service_order` |

- `frontend_v2/components/shared/ShareRowButton.tsx` — زرُّ الصفّ في شاشات القوائم، يحمل حالته ونافذته معه. شاشاتُ القوائم لا محرّرَ لها بشريط أدوات، وتكرارُ ثلاثيّة «حالة + نافذة + زرّ» في ثمان شاشات كان يعني ثماني نسخٍ تنحرف. **والنافذة تُركَّب عند الفتح فقط**، فقائمةٌ بمئة صفّ لا تُطلق مئة نداء `listDocumentShares`.

**`purchase_order` بلا شاشةٍ خاصة لكن له زرّ:** قائمةُ «عروض الأسعار» (`PriceOfferManagement.tsx`) تعرض طلبياتِ الشراء المحلية (`order-7`) بجانب العروض (`quote-12`)، وكلاهما يُفتح في `PriceOfferForm.tsx`. كان زرُّ «مشاركة» فيه يرسل `Number("quote-12")` = `NaN` بنوع `supplier_quotation` ثابتاً حتى لطلبية — فصار النوعُ والمعرّفُ الرقميّ يُشتقّان معاً من معرّف الواجهة (`procurementShareTarget`)، ومعرّفٌ لا يُحلَّل (مستندٌ لم يُحفَظ) يُعطّل الزرّ. **نوعٌ بلا شاشة — مقصودٌ وموثَّق:** `local_purchase_invoice` (`SalesInvoice` بنوع شراء) لا مُنشئ له في الواجهة اليوم — جانب الشراء يمرّ عبر `logistics.PurchaseInvoice`. يعمل عبر الـAPI، وينتظر شاشته.

## خطوة نشر يملكها المالك
لتشغيل الرابط القصير `https://ktra-pro.tech/s/<token>` يُضاف إلى `/etc/nginx/sites-available/ktra-pro.tech`:

```nginx
location /s/ { proxy_pass http://127.0.0.1:8000; proxy_set_header Host $host;
               proxy_set_header X-Forwarded-Proto $scheme; }
```

**وإن رُفض هذا السطر** (تعديل ملف نظام خارج المشروع قرارٌ مشروع): `DOCSHARE_PUBLIC_PATH=/api/share` في البيئة يكفي — الرابط المنسوخ يصير `https://ktra-pro.tech/api/share/<token>` وتعمل الميزة كاملةً بقبولها ورفضها، بلا تغيير كود وبلا لمس الخادم. الافتراضي `/s`.

أساس الرابط يُقرأ من `DOCSHARE_PUBLIC_BASE_URL` (‏`core/settings.py`) لا من ترويسة `Host` الواردة: الرابط يُلصق في واتساب ويعيش شهراً، فلا يجوز أن يتحدّد بما يرسله العميل.

## الاختبارات
`docshare/tests/` — التسريب (المرجع الأهمّ)، ودورة الحياة (‏410 للمنتهي والمُبطَل، إعادة استعمال الحيّ، الزاحف لا يُحتسب)، والقرار (‏FSM · مرة واحدة · بلا اسم · على مستند لا يقبله)، وسطح الإدارة (‏الصلاحية · عزل الشركة · 404 لا 403). **ونوعُ `fee_invoice` (#282/أ٢)** له عيّنةٌ في `SAMPLE_FIXTURES` (فيُقاس بالمِجموعة لا بالنوعين المسمَّين)، واختباراتُه السلوكية في `accounting_office/tests/test_fee_invoices.py`: 400 على الإنشاء من الباب العامّ، ونطاقُ `visible_clients` في القائمة والقراءة، والرابطُ لا يكشف إلا فاتورته. و`test_purchase_rfq_comparison_not_shareable.py` (ISSUE #116) — حارسُ قرارٍ لا سلوك: ورقة مقارنة الموردين بلا `doc_type` في السجلّ، ومحاولة مشاركتها عبر سطح الإدارة ترتدّ 400. و`test_purchase_rfq_quote.py` (ISSUE #115 · #122 · #133) — أشمل ملفّ اختبارٍ للرابط العام هنا: التسريب والتفرّد بين المستقبِلين، توليد/تحديث العرض من الردّ، ثنائيّة اللغة في رسالة خطأٍ يقدر المورّد أن يستحضرها فعلياً، عنوان الصفحة يتبع النطاق، خيارُ عملةٍ يستبعد ما لا سعر صرف له ويرفض تقديمها لا يُخزّنها بسعر 1، وملاحظتا المورّد (عامة/لكل بند) تُخزَّنان ولا يمسّهما تعليقنا الداخليّ ولا يتسرّب هو إلى الصفحة العامة. و**K3** في `inventory/tests/test_stocktake_count_link.py`: عزل الشركة قراءةً وكتابةً، ونطاق الرابط الجزئي (خارج النطاق يُتجاهل ويُعدّ ولا يُكتب)، وذرّية الطلب عند كميةٍ غير صالحة، و`ETag`/412 بعد كتابة الموظف، والانتهاء/الإبطال/الترحيل (410) والمجهول (404)، وسقفَي 500 سطر و256 ك.ب، والخانق، ومساواة مفاتيح JSON حرفياً (مفتاحٌ جديد يسقط الاختبار) وخلوّه من أيّ حقلٍ ماليّ.
