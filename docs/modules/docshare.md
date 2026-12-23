# docshare — مشاركة المستندات برابط عام (سطح بلا مصادقة فوق مستندات النظام)

> مبني على قراءة الكود مباشرةً بتاريخ 2026-08-24 (DOC-SHARE). عند تعارض هذا الملف مع الكود، الكود هو المرجع.

## الغرض
تحويل مستند داخلي إلى صفحة يفتحها **الطرف الآخر** — زبوناً أو مورّداً — بلا حساب ولا تطبيق: يراها ويحمّلها PDF ويطبعها، ويقبل عرض السعر أو الطلبية أو يرفضهما، ويسعّر طلب عرض السعر، ويعدّ الجرد.
`docshare` app مستقلة (ليست وحدة مرخّصة في `core/modules.py`) ليعيش كل `AllowAny` في مجلد واحد يقرؤه مراجع الأمن.

## أهم الملفات
- `docshare/models.py` — `DocumentShare` و`DOC_TYPE_CHOICES` و`DOC_TYPE_MAX_LENGTH = 40`.
- `docshare/services.py` — كل كتابة على الرابط (إنشاء، حلّ، إبطال، مشاهدة، قرار، تسعير).
- `docshare/views.py` — العام (`DocSharePublicView`، `DocShareDecisionView`، `DocShareQuoteView`، `StocktakeCountView`) والإدارة (`DocumentShareViewSet`).
- `docshare/urls.py` و`docshare/urls_public.py` — الإدارة `api/document-shares/`، والعام مرتين `s/` و`api/share/` في `core/urls.py`.
- `docshare/documents/` — السجلّ: `docshare/documents/__init__.py` (`DOC_TYPES`)، `_contract.py` (العقد و`payload`)، ووحدات لكل جمهور (`sales_docs.py`، `purchase_docs.py`، `accounting_docs.py`، …).
- `docshare/templates/docshare/` — `base.html` و`share.html` و`notice.html`؛ `docshare/templatetags/docshare_fmt.py`.
- الواجهة: `frontend_v2/services/docShareApi.ts`، `frontend_v2/components/shared/ShareDocumentModal.tsx`، `frontend_v2/components/shared/ShareRowButton.tsx`.

## الـModels
- `DocumentShare` (`docshare/models.py`) — المستند بـ`(doc_type, doc_id)` نصّاً وعدداً بلا FK ولا `GenericForeignKey`؛ `doc_type` بسقف `DOC_TYPE_MAX_LENGTH = 40`؛ `token` فريد خام؛ `is_public` راية جمهور صريحة؛ `expires_at` إلزامي؛ `revoked_at` و`decision`/`decided_*`/`decided_note`؛ `is_live` = لا مُبطَل ولا منتهٍ؛ بلا فرادة على `(tenant, doc_type, doc_id)`.
- `DOC_TYPE_CHOICES` و`DOC_TYPE_MAX_LENGTH` يطابقان `DOC_TYPES` (يحرسه `docshare/tests/test_registry.py`).

## دوال الـservices العامة
- `docshare/services.py` (`create_share`) — ينشئ رابطاً أو يعيد الحيّ ضمن الجمهور نفسه (`dedupe`)، ويشغّل `on_share` للإنشاء الجديد فقط.
- `docshare/services.py` (`active_share`) — أحدث رابط حيّ ضمن جمهوره؛ `resolve_share` — يحوّل التوكن إلى `(الصفّ، المستند، الحمولة)` ويرفع `ShareNotFound` (404) و`ShareGone` (410).
- `revoke_share` — إبطال فوري يُبقي الصفّ؛ `record_view` — مشاهدة بـ`F()` لا ترمي؛ `is_crawler` — كشف الزواحف؛ `record_decision` — قرار مرّة واحدة داخل `select_for_update`؛ `submit_quote` — تسعير متكرّر.
- `public_url_for_token` — الرابط من `DOCSHARE_PUBLIC_BASE_URL`/`DOCSHARE_PUBLIC_PATH` لا من `Host`؛ `client_ip` — IP الزائر.
- `docshare/documents/_contract.py` (`payload`) — المُنشئ الواحد (`PAYLOAD_FIELDS`)؛ `docshare/documents/inventory_docs.py` (`read_stocktake_count`) و`write_stocktake_count` — عدّ الجرد.

## الـendpoints
الجرد الكامل المولَّد في `docs/API_INDEX.md`. المسارات في `docshare/views.py`: `GET s/<token>` و`api/share/<token>/` (`DocSharePublicView`)، `POST …/decision/` (`DocShareDecisionView`)، `POST …/quote/` (`DocShareQuoteView`)، `GET/POST api/share/<token>/count/` (`StocktakeCountView`)، `GET/POST api/document-shares/` (`DocumentShareViewSet`)، `POST api/document-shares/<id>/revoke/`.

غير البديهي:
- السطح العام بلا مصادقة (`authentication_classes = []` في `docshare/views.py` (`DocSharePublicBase`))، وخانقاه `doc_share_public` (60/د) و`doc_share_public_quote` (20/د)؛ وعدّ الجرد في القاعدة 10.
- السطح العام مركّب مرتين (`s/` و`api/share/`)؛ `docshare/views.py` (`_mount_urls`) يشتقّ النموذج والتحويل من `resolver_match.namespace`.
- `api/document-shares/` سطح `ReadOnlyModelViewSet`؛ الإنشاء يرفض 400 الأنواع ذات الباب الخاص (القاعدة 5)، والمستند غير الموجود 404، والترخيص قبل الصلاحية (404 لا 403).

## مفتاح التشغيل: صفّ `DocumentShare` حيّ
`docshare/models.py` (`DocumentShare`) — `DocumentShare.is_live` = لا مُبطَل (`revoked_at`) ولا منتهٍ (`expires_at`).
المستند مربوط بـ`(doc_type, doc_id)` لا بمفتاح أجنبي ولا `GenericForeignKey`.
الحكم في القاعدتين 1 و2. والأنواع الخمسة والعشرون في `docshare/documents/__init__.py` (`DOC_TYPES`)، وإضافة نوعٍ سطرٌ فيه بلا هجرة ما دام المفتاح يسع العمود.

## الأنواع الخمسة والعشرون — والجمهور هو ما يحكم ما يخرج
`docshare/documents/` حزمة: العقد في `docshare/documents/_contract.py` بلا استيراد نموذج، والأنواع في وحدة لكل جمهور؛ وأنواع `after_sales` وأنواع مكتب المحاسبة (`payment_notice`، `client_book_report`، `fee_*`، `office_*`) مرخّصة (`page`/`scope` للمكتب) ولا تُنشأ أنواع المكتب من الباب العام.

| `doc_type` | الجمهور | الصلاحية | ملاحظة |
|---|---|---|---|
| `sales_invoice` | زبون | `sales.document.share` | — |
| `sales_quotation` | زبون | `sales.document.share` | قرار؛ مسودّته ترسل عند المشاركة |
| `sales_order` | زبون | `sales.document.share` | قرار — التأكيد يحجز الكمية |
| `delivery_order` | زبون | `sales.document.share` | بلا أسعار |
| `customer_payment` | زبون | `sales.document.share` | المرحَّل وحده؛ بلا بنود |
| `credit_debit_note` | زبون | `sales.document.share` | بلا بنود؛ السبب هو المتن |
| `warranty_card` | زبون | `sales.document.share` | `page`؛ `expired`؛ `on_share` |
| `warranty_certificate` | زبون | `sales.document.share` | `page`؛ `on_share`؛ `doc_id` هو `SalesInvoice`، و404 إن لم يكن لها بطاقة غير منتهية قابلة للطباعة |
| `service_order` | زبون | `sales.document.share` | التقدير بعد اعتماده |
| `purchase_invoice` | مورّد | `purchase.document.share` | يخدم مرجع الشراء (`is_return`) |
| `goods_return` | مورّد | `purchase.document.share` | `GRR-XXXX`؛ كميات بلا أسعار ولا تكلفة ولا سريالات |
| `purchase_order` | مورّد | `purchase.document.share` | قرار؛ زرّه في محرِّر العرض |
| `logistics_deal` | مورّد | `purchase.document.share` | أغنى نموذج بالحقول الحسّاسة |
| `supplier_quotation` | مورّد | `purchase.document.share` | الطرف قد يكون اسماً بلا صفّ |
| `local_purchase_invoice` | مورّد | `purchase.document.share` | بلا شاشة — يعمل عبر الـAPI |
| `supplier_payment` | مورّد | `purchase.document.share` | المرحَّل وحده؛ مرآة سند القبض |
| `purchase_rfq` | مورّد | `purchase.document.share` | تسعير (`quote`)؛ رابط لكل مستقبِل أو عامّ (`is_public`) |
| `stocktake_count` | موظف مستودع | `inventory.item.manage` | عدّ (`count`) JSON بلا مال؛ `docs/modules/inventory.md` |
| `payment_notice` | زبون | `office.clients.write` | `doc_id` هو `Obligation` |
| `client_book_report` | زبون | `office.clients.write` | `doc_id` هو `ClientBookReport`؛ نطاقه `none()` لمن لا يرى المبالغ |
| `fee_receipt` | زبون | `office.clients.write` | `doc_id` هو `FeePayment` |
| `fee_statement` | زبون | `office.clients.write` | `doc_id` هو `FeeStatement` |
| `fee_invoice` | زبون | `office.clients.write` | نطاقه يشترط `office.amounts.view` |
| `office_data_export` | مكتب | `office.clients.all` | `doc_id == tenant_id`؛ باب `exports/full-link/` |
| `office_client_names` | مكتب | `office.clients.all` | فلسطين وحده؛ `doc_id == tenant_id`؛ باب `exports/client-names/` |

## القرار: من يقبل، وماذا يتحرّك
**القرار خاصية النوع** (`DOC_TYPES[…]["decision"]`)، وثلاثة أنواع وحدها تحمله: `sales_quotation` ينتقل من `sent` إلى `accepted` أو `rejected`؛ و`sales_order` يؤكَّد بقبول الزبون وتُحجز كميته (`confirm_sales_order`)؛ و`purchase_order` يؤكَّد بقبول المورّد (`confirm_purchase_order`). ورفض الطلبيتين يُسجَّل ولا يغيّر حالتهما.
القاعدة في خدمة واحدة (`confirm_purchase_order` في `logistics/services/documents.py`، يحرسه `logistics/tests/test_purchase_orders.py`)؛ و«مؤكدة» واحدة مهما كان المُقِرّ، ومن أقرّ ومتى في `DocumentShare` و`ActivityLog`.
الرفض لا يُلغي لأن `cancelled` بلا رجعة وإلغاء طلبية البيع يُفرِج عن الكمية المحجوزة؛ والإلغاء لصاحب المستند؛ و`decided_note` اختياري، و`ValidationError` تلفّها `record_decision` إلى `DecisionRefused` فتعيد الصفحة بـ409.

## تسعير المورّد على طلب عرض سعر (ISSUE #115، مواصفة #108 §٥)
الفروع والحمولة في القاعدة 7. و`docshare/services.py` (`submit_quote`) لا يعرف `PurchaseRFQ`، لأن الاتجاه `PurchaseRFQRecipient.share → DocumentShare`.
كل مستقبِلٍ مسمّى له رابطه بـ`dedupe=False` من `logistics/views/procurement.py` (`_wire_rfq_recipient_shares`). والرابط العام واحدٌ حيّ لكل طلب، بلا سقفٍ لعدد الردود ولا CAPTCHA عن قصد.
يُغلَق الرابط العام بثلاثة: انتهاؤه، وهو `reply_deadline` مقرَّباً **إلى أعلى** لأقرب قيمة في `ALLOWED_EXPIRY_DAYS` (أقصاها 90، و30 بلا موعد أو بموعدٍ فات) في `logistics/services/rfq_sharing.py` (`public_rfq_share_expiry_days`)؛ والترسية أو الإلغاء؛ والإيقاف اليدوي `POST purchase-rfqs/{pk}/stop-public-link/`. والأخيران يُبطلان الصفّ ولا يحذفانه (`revoke_live_public_rfq_share`).

## سلّم الأخطاء — رسالة صريحة لا صمت
| الحالة | الرد |
|---|---|
| توكن غير موجود، أو المستند حُذف، أو نوعه لم يعد يُشارَك | **404** بصفحة «الرابط غير صالح» |
| الرابط منتهٍ أو مُبطَل، أو وحدة نوعه المرخّصة أُطفئت | **410** بصفحة «انتهت صلاحية هذا الرابط» |
| قرار مرفوض (مكرّر · بلا اسم · مستند لا يقبل قراراً · عرض لم يعد «أُرسل») | **409** والصفحة تُعاد بالسبب في مكانه |

410 سابقة في `accountant_portal/services.py`.

## الحمولة العامة — قائمة بيضاء إيجابية بثلاث طبقات
الحكم في القاعدة 3. ومحمّلات `.only()`: `docshare/documents/sales_docs.py` (`load_sales_invoice`)، و`docshare/documents/purchase_docs.py` (`load_purchase_invoice`) و`load_logistics_deal`؛ و«المدفوع» من `sales/services/note_allocation.py` (`posted_invoice_settled_total`).

## الصفحة: أول قالب Django في المشروع
`docshare/templates/docshare/base.html` و`share.html` و`notice.html`؛ خادمية بلا Tailwind لأن زواحف واتساب/فيسبوك لا تنفّذ JavaScript، وأنماطها `<style>` داخل القالب (الحالة الوحيدة خارج `frontend_v2/`).
وسم `og:image` يُحذف بلا شعار؛ منع الفهرسة `X-Robots-Tag` من `docshare/views.py` (`_harden`) و`<meta name="robots">`، و`Cache-Control: no-store` في الـview لا الـmiddleware؛ و«حفظ PDF» طباعة المتصفح (`@page{size:A4}`).
الأرقام والتواريخ عبر `docshare/templatetags/docshare_fmt.py` — مرآة `frontend_v2/utils/formatNumber.ts` وتاريخ `YYYY-MM-DD`.

## قرار الزبون على عرض السعر
الحكم في القاعدة 6، ومفاتيح `expired` و`page` و`on_share` في القاعدة 11. مشاركة عرضٍ مسودة تنقله إلى «أُرسل» (`create_share`)، و`valid_until` المنقضي يُخفي الأزرار بلا تغيير الحالة، ويُسجَّل اسم المُقِرّ والتوقيت وIP في `ActivityLog` (`core/activity.py` (`log_activity`)). و`page(document, share)` تعيد HTML بـ`_harden`.

## «شوهد» لا تكذب
`docshare/services.py` (`record_view`) و`docshare/services.py` (`is_crawler`) — جلب الزاحف لا يُحتسب مشاهدة (واتساب يجلب الرابط أثناء الكتابة)، والمشاهدة بـ`F()` ولا ترمي أبداً.

## الجمهور والصلاحية — مفتاحان لا واحد
الحكم في القاعدة 4. الجمهور في `DOC_TYPES` (`audience`): زبون، أو مورّد، أو موظف مستودع، أو مكتب؛ والدور `viewer` لا يأخذ صلاحية مشاركةٍ أبداً.
أنواع المكتب السبعة تتبع وحدة `accounting_office` المرخّصة، ونطاقها من `visible_clients`/`visible_payments`، ونطاق `client_book_report` هو `none()` لمن لا يرى المبالغ.

## الواجهة
`frontend_v2/services/docShareApi.ts` عميل سطح الإدارة وحده ويحلّ الشركة داخله (`resolveTenantId`)؛ `frontend_v2/components/shared/ShareDocumentModal.tsx` نافذة واحدة تخدم كل الأنواع؛ `frontend_v2/components/shared/ShareRowButton.tsx` زرّ الصفّ والنافذة تُركَّب عند الفتح فقط.
الزرّ في `toolbarActions` بجوار «طباعة» ومعطَّل قبل الحفظ ويبقى ظاهراً.

## خطوة نشر يملكها المالك
لتشغيل الرابط القصير `https://ktra-pro.tech/s/<token>` يُضاف إلى `/etc/nginx/sites-available/ktra-pro.tech`:

```nginx
location /s/ { proxy_pass http://127.0.0.1:8000; proxy_set_header Host $host;
               proxy_set_header X-Forwarded-Proto $scheme; }
```

**وإن رُفض هذا السطر**: `DOCSHARE_PUBLIC_PATH=/api/share` في البيئة يكفي (الافتراضي `/s`)؛ وأساس الرابط يُقرأ من `DOCSHARE_PUBLIC_BASE_URL` في `core/settings.py` لا من ترويسة `Host`.

## الاعتماديات
**يعتمد على:** `core`؛ `tenants` (`models`، `letterhead`)؛ `sales` و`logistics` و`inventory` (`models`، `services`)؛ `after_sales` (`models`، `services`، `certificates`)؛ و`accounting_office` (`models` أعلى الملف، والباقي كسولاً)، و`accounting/services/currency.py` (`get_exchange_rate`) كسولاً. `.importlinter` يمنعه من `sales.serializers`/`sales.views`/`logistics.views`/`accounting.models`.
**يعتمد عليه:** `accounting_office` (روابط المكتب وأوراقه)؛ `logistics` (`logistics/services/`، `logistics/serializers/procurement.py`، `logistics/views/procurement.py`)؛ `inventory` (`inventory/services.py`، `inventory/views.py`)؛ `store/views.py` (`is_crawler`)؛ و`core/urls.py` (المسارات)؛ و`logistics/models.py` في وصف عطل `doc_type`/`ActivityLog.action`.

## قواعد لا يجوز كسرها
قصّة كل قاعدة وأسبابها في `docs/history/modules/docshare.md` تحت القسم الذي يحمل موضوعها.

1. **لا يُفتح رابط إلا بصفّ حيّ، والانتهاء إلزامي**: `resolve_share` يرفع `ShareNotFound` (404) للتوكن المجهول والمستند المحذوف والنوع الذي لم يعد يُشارَك، و`ShareGone` (410) للمنتهي والمُبطَل ولوحدةٍ أُطفئت. التوكن فريد ومخزَّن خاماً ليُعاد نسخ الرابط. `expires_at` إلزامي من `ALLOWED_EXPIRY_DAYS`، والافتراضي 30 يوماً. والإبطال فوري ويُبقي الصفّ، فلا قيد فرادة على `(tenant, doc_type, doc_id)`. `docshare/services.py` (`resolve_share`).
2. **`doc_type` لا يتجاوز عموده والاختبار هو الحكم**: `DOC_TYPE_MAX_LENGTH = 40` (الأطول يُلغي القيد صامتاً على MySQL)؛ `test_doc_type_keys_fit_the_column` يقيس أطول مفتاح مقابل العمود. `docshare/models.py` (`DOC_TYPE_MAX_LENGTH`)؛ يحرسه `docshare/tests/test_registry.py`.
3. **الحمولة العامة قائمة بيضاء إيجابية بثلاث طبقات**: `.only()` لا يحمّل من القاعدة ما لا يخرج (التكلفة و`amount_paid` و`exchange_rate` وحسابا الإيراد والصندوق)، ثم بانٍ واحد `payload` يقيس المفاتيح على `PAYLOAD_FIELDS`، ثم اختبارا التسريب. **ولا يخرج للمورّد أبداً:** `fees_percentage` و`shipping_cost_estimate` و`remaining_amount` على الصفقة؛ و`alibaba_link` و`price_offer_id` و`original_offer_number`؛ و`import_*_remaining_rate` و`import_use_cost_lines` و`attached_cash_*` و`cash_or_bank_account` و`journal`؛ و`landed_*` على البنود؛ و`received_quantity` و`warehouse` و`serials`، و`clearing_unit_cost` في مرتجع الإرسالية. و`SalesInvoice` يحمل أربعة أنواع يحصرها `SHAREABLE_INVOICE_KINDS` ومقابله `LOCAL_PURCHASE_KINDS`، ويُقرأ منه `customer_note` دون `internal_note`، و«المدفوع» من `posted_invoice_settled_total` لا `amount_paid`، وعرض السعر لا يبني صفّي «المدفوع» و«المتبقي» أصلاً. `docshare/documents/_contract.py` (`payload`)؛ يحرسه `docshare/tests/test_public_leakage.py` و`docshare/tests/test_purchase_leakage.py`.
4. **الجمهور راية صريحة، والصلاحية من النوع، والوحدة المرخّصة تُفحَص قبلها**: `is_public` لا يُستنتج، و`active_share` يضمّه في الاستعلام، و`dedupe` يدوّر ضمن الجمهور نفسه وحده. `audience` و`permission` من `DOC_TYPES`، والقائمة مفلترة بما يملك المستخدم صلاحيته. و`scope` يقصر القائمة والقراءة والإبطال، فرابط الزميل 404 لا 403؛ ونطاق `fee_invoice` فارغ بلا `office.amounts.view`، فيسقط إنشاء رابطها أيضاً. والوحدة المطفأة لها ردّان: سطح الإدارة **404** لا 403 (`require_module`)، والرابط العام الحيّ **410** (`resolve_share` يرفع `ShareGone`). `docshare/services.py` (`active_share`)؛ يحرسه `docshare/tests/test_admin_api.py` (`test_permission_is_taken_from_the_type_not_hardcoded`).
5. **الأنواع التي لها باب خاصّ لا تُنشأ من الباب العام**: `POST api/document-shares/` يردّ 400 على `purchase_rfq` و`stocktake_count` و`payment_notice` و`fee_invoice` و`fee_receipt` و`fee_statement` و`client_book_report` و`office_data_export` و`office_client_names`. وموضوع النوعين الأخيرين المكتب نفسه (`doc_id == tenant_id` وإلا 404، و`office_client_names` لفلسطين وحدها)، وباباهما يشترطان الدور و`office.clients.all` ورؤية المبالغ معاً. ومستندات المكتب تُبنى عند القراءة من دوالّها (`receipt_payload`، `statement_payload`، `report_payload`، `table_payload`، `render_sheet`)، ولا يُولَّد رقمٌ عند العرض. `docshare/views.py` (`DocumentShareViewSet`).
6. **القرار خاصية النوع ويسكن الخدمة الواحدة**: `DOC_TYPES[…]["decision"]`؛ `record_decision` بـ`select_for_update` مرّةً واحدة (الثاني 409) و`ValidationError` تُلفّ `DecisionRefused` فتعيد الصفحة بـ409؛ والرفض لا يُلغي والإلغاء لصاحب المستند؛ و`confirm_purchase_order` في `logistics/services/documents.py`؛ و`ActivityLog.action` من `choices` (`"update"`) والتفصيل في `metadata` لأن الأطول يُلغي القيد صامتاً على MySQL. `docshare/services.py` (`record_decision`)؛ يحرسه `logistics/tests/test_purchase_orders.py` (`test_confirm_rule_lives_in_the_service_not_in_the_view`).
7. **التسعير مستقلّ عن القرار وقابل للتكرار، والرابط العام لا يُنشئ عرضاً ولا مورّداً**: `submit_quote` (لا `record_decision`) يكتب الأسعار ويعدّلها ما دام الطلب `sent`. الفروع في `_apply_purchase_rfq_quote` **بهذا الترتيب**: مستقبِلٌ مسمّى ⇒ `submit_rfq_supplier_quote`، وردّه الثاني يحدّث عرضه نفسه؛ ثم رابط عام ⇒ `record_public_quote_request` يكتب صفّ انتظارٍ فقط؛ ثم الرفض. والمسمّى أولاً كي لا ينزل مورّدٌ معروف إلى جدول الانتظار. حمولة `purchase_rfq` هي `{id, seq, name, specs, quantity, unit, image_url}` للمسمّى والعام معاً، و`estimated_price` لا يُحمَّل من القاعدة، والمقارنة لا تصل هذا السطح، والتعبئة المسبقة معطّلة على العام. `docshare/documents/purchase_docs.py` (`_apply_purchase_rfq_quote`)؛ يحرسه `docshare/tests/test_purchase_rfq_comparison_not_shareable.py`.
8. **قواعد العرض الثلاث**: `show_lines=False` لكل مستندٍ بلا جدول بنود عام: السندات والإشعارات والكفالة وأمر الصيانة وعدّ الجرد و`purchase_rfq` ومستندات المكتب عدا `fee_invoice`؛ `show_line_prices=False` لسند التسليم ومرتجع الإرسالية (تُحذف أعمدة السعر لا تُصفَّر)؛ والسند غير المرحَّل لا يُشارَك (`_posted_only`). `docshare/documents/_contract.py` (`line_row`)؛ `docshare/documents/voucher_docs.py` (`_posted_only`).
9. **السطح العام بلا مصادقة ولا مسار مثبَّت**: `authentication_classes = []` في `DocSharePublicBase` فلا يغيّر التوكن المرسل حرفاً؛ و`_mount_urls` يشتقّ النموذج والتحويل من `resolver_match.namespace`. `docshare/views.py` (`_mount_urls`)؛ يحرسه `docshare/tests/test_mount_parity.py`.
10. **عدّ الجرد رابط JSON مستقلّ بسقفين وبلا مال**: `StocktakeCountView` على `api/share/<token>/count/` محدودٌ لكل IP بـ60 قراءة و30 كتابة **في الدقيقة** (`doc_share_count_read` و`doc_share_count_write` في `core/settings.py`، عبر `ClientIpScopedThrottle`). الجسم الذي يتجاوز 256 ك.ب يُردّ 413 قبل أي تحليل، والطلب الواحد لا يحمل أكثر من 500 سطر (`MAX_COUNT_ENTRIES`). ورمز العدّ يردّ 404 على `/s/<token>` قبل `record_view`، والعقد في `docs/modules/inventory.md`. `docshare/views.py` (`StocktakeCountView`).
11. **المشاهدة لا تُحتسب للزاحف، والصفحة لا تُفهرَس ولا تُخزَّن، ومفاتيح النوع الاختيارية لها مواضعها**: `record_view` يزيد العدّاد بـ`F()` ولا يرمي، ويتخطّى ما يكشفه `is_crawler`. ترويستا `X-Robots-Tag` و`Cache-Control: no-store` يضعهما `_harden` في الـview لا الـmiddleware. و`expired` يستدعيه `_page_context` بدل مقارنة `valid_until`، وهو لـ`warranty_card` وحدها. و`page` يعمل بعد الحرّاس و`record_view`، ويعيد HTML لا يمرّ بـ`payload`، أو `None` فتُعرض الصفحة العامة. و`on_share` يعمل للإنشاء الجديد فقط. `docshare/views.py` (`DocSharePublicView`).
12. **الواجهة تحلّ الشركة داخلها وزرّ المشاركة معطَّل قبل الحفظ**: `docShareApi.ts` يحلّ الشركة داخله (`resolveTenantId`)؛ `ShareDocumentModal` نافذة واحدة والنوع خاصية؛ و`procurementShareTarget` يشتقّ النوع والمعرّف معاً. `frontend_v2/services/docShareApi.ts`.

## الاختبارات
- **التسريب والحمولة:** `docshare/tests/test_public_leakage.py`، `docshare/tests/test_purchase_leakage.py`.
- **السجلّ ودورة الحياة:** `docshare/tests/test_registry.py`، `docshare/tests/test_lifecycle.py`.
- **القرار والتسعير:** `docshare/tests/test_decision.py`، `docshare/tests/test_order_decisions.py`، `docshare/tests/test_purchase_rfq_quote.py`، `docshare/tests/test_purchase_rfq_comparison_not_shareable.py`.
- **الإدارة والتركيب:** `docshare/tests/test_admin_api.py`، `docshare/tests/test_mount_parity.py`.
- **السندات والكفالات ومكتب المحاسبة:** `docshare/tests/test_voucher_and_aftersales.py`، `docshare/tests/test_office_export_links.py`، `accounting_office/tests/test_fee_invoices.py`.
- **عدّ الجرد (K3):** `inventory/tests/test_stocktake_count_link.py`؛ **حارس الخدمة:** `logistics/tests/test_purchase_orders.py`.
