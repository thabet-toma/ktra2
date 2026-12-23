# after_sales — خدمة ما بعد البيع: بطاقات الكفالة وأوامر الصيانة (وحدة مرخّصة)

## الغرض
`after_sales` (`core/modules.py`) وحدة مرخّصة للكفالات (`WarrantyCard`) والصيانة (`ServiceOrder`)؛ `require_module` قبل `require_perm` فغير المرخّص **404 لا 403** بلا صفوف.

## أهم الملفات
- `after_sales/models.py` — الجداول و`add_months` و`phone_digits`/`looks_like_phone`/`phone_key_of`.
- `after_sales/services.py` — محرّك الكفالة والبيع.
- `after_sales/service_orders.py` — أمر الصيانة: FSM والتسليم والقطع والفاتورة.
- `after_sales/views.py` — `WarrantyCardViewSet` و`ServiceOrderViewSet`.
- `after_sales/serializers.py` — عقود الـAPI والتحقق.
- `after_sales/certificates.py` — الشهادة A5 والإصلاح والإحالة.
- `after_sales/verify.py` — التحقق وQR والقائمة البيضاء؛ لا يستورد `models` في أعلاه (استيراد دائري).
- `after_sales/public_views.py` · `after_sales/public_urls.py` — العامة `AllowAny` (`/api/w/<token>`).
- `after_sales/urls.py` — `SimpleRouter` لا `DefaultRouter`: جذر الأخير لا يحرسه `require_module` فيكشف الوحدة.
- `after_sales/management/commands/repair_warranty_lifecycle.py` — إصلاح ما قبل #222، بلا كتابة إلا بـ`--apply`.
- `after_sales/hooks.py` — جسور `core.hooks`: الرقم التسلسلي والشراء، ومزوّدا المسح (الكفالة وأوامر الصيانة)، ومعالجات أحداث فاتورة البيع الخمسة.
- `after_sales/reports.py` — تقارير الوحدة الثلاثة (تُسجَّل عند الإقلاع في `AfterSalesConfig.ready()`).

## الـModels
- `WarrantyCard` — حالة مشتقّة بـ`status_on`، شروط ومصنع مجمّدان إلا بداية المصنع، بطاقة فاتورة (`method=invoice`) بلا `product_serial`، `verify_token` فريد لا يدور.
- `WarrantyCardEvent` — سجلّ إلحاقي؛ `card` PROTECT، `service_order`/`actor` SET_NULL، لا تحديث/حذف API.
- `ServiceOrder` — `status`/`outcome` منفصلان، `returned_unit_state` لمصير المعطوب؛ علاقاته SET_NULL.
- `ServiceOrderPart` — `billing`، `serials` JSON، `issued_cost` (الكلفة الفعلية للصرف، تُفرَّغ بالتراجع)، `materialized_at` قفل التجسّد، `replaces_device` سطر البديل (مغطّى، كمية 1، مرقّم، سيريال).
- `ServiceOrderEvent` — أحداث الأمر؛ `order` CASCADE و`actor`.
- `ManufacturerWarrantor` — الاسم فريد للشركة؛ مراجعه PROTECT فتُؤرشف ولا تُحذف.
- `AfterSalesSettings` — OneToOne: شروط (2000)، تمديد أيام الصيانة، كفالة إصلاح (90، 0 يطفئه، 1–730).
- `WarrantyPolicy` — على `inventory.Product`: `serial`/`invoice`، مدد 0–600 (المصنع >0 ⇔ جهة)، شروط override (2000)؛ يلزم تاجر أو مصنع >0؛ ولا سياسة = لا بطاقة.
- `PurchaseLineWarranty` — كفالة سطر الشراء (#235) عبر `core.hooks`، والجهة PROTECT.

## دوال الـservices العامة
**`after_sales/services.py`** — `create_auto_warranty_cards` بطاقات الفاتورة وطبقة المصنع؛ `log_warranty_event` نقطة كتابة الحدث الوحيدة؛ `warranty_coverage` التغطية (`repair_covered`/`replaced_by`).
`get_or_create_after_sales_settings`، `on_sale_unposted`، `on_sale_cancelled`، `on_sales_return_posted`، `on_sales_return_unposted`، `replacement_summary`، `void_impact`، `void_dealer_warranty`، `unvoid_dealer_warranty`، `refuse_order_coverage`، `restore_order_coverage`، `order_coverage_refused`، `shorten_dealer_warranty`، `clean_purchase_line_warranty`، `save_purchase_line_warranty`، `latest_purchase_line_warranties`، `mark_card_issued`، `mark_card_referred`، `withdraw_card`، `unwithdraw_card`.
**`after_sales/service_orders.py`** — `transition_status` البوابة (`delivered`: `apply_shop_days_extension` ثم `apply_repair_warranty` ثم `complete_replacement`)؛ `delivery_effects`؛ `intake_lookup`/`intake_card_lookup`/`intake_verdict`/`find_duplicate_open_order`.
`repair_warranty_decision`، `replacement_blocker`، `validate_replacement_line`، `replacement_effects`، `post_covered_parts`، `unpost_covered_parts`، `returned_unit_serial`، `set_returned_unit_state`، `generate_service_invoice`، `detach_service_invoice`، `resolve_warranty_expense_account`، `resolve_labour_product`، `card_service_history`.
**`after_sales/verify.py`** — `new_verify_token`، `mask_serial`، `public_view_model`، `verify_url`، `qr_svg`، `resolve_scan`.
**`after_sales/hooks.py`** — `serial_requirement_provider`، `purchase_line_warranty_read`/`purchase_line_warranty_write`، `scan_warranty_provider`، `scan_service_order_provider`، `register_hooks` (يسجّل معالجات الأحداث الخمسة من `after_sales/services.py`).

## الـendpoints
الجرد في `docs/API_INDEX.md`؛ تحت `/api/after-sales/` عدا `/api/w/<token>`:
- `warranties/`: فلاتر `WarrantyCardQuerySet`؛ `resolve-scan/` لشركة الطالب؛ `qr/` `{verify_url, svg}`؛ `PATCH` على بطاقة ملغاة أو منتهية بواقعة لا يقبل إلا `notes` وإلا 400.
- `warranties/print/`: `{cards}` أو `{sales_invoice}`، HTML بلا تخزين؛ منتهية وحيدة/الفاتورة كلها ⇒ 400، والمنتهية تسقط، وبطاقة شركة أخرى ⇒ 404، وزبائن مختلفون ⇒ 400؛ `withdraw/`/`unwithdraw/` بـ`aftersales.warranty.manage`؛ `void/`/`unvoid/`/`void-impact/`/`shorten/` بـ`aftersales.warranty.void`؛ `referral-slip/` بحكم «إحالة» ويكتب `referred` كل طباعة.
- `manufacturer-warrantors/`: كلها، والقراءة منها، بـ`aftersales.settings.manage` إلا `lookup/` فبـ`purchase.invoice.edit` أو `aftersales.warranty.view`.
- `warranty-policies/`: قراءة `aftersales.warranty.view` (و`for-products/` به أو بـ`purchase.invoice.edit`)، وكتابة و`serial-impact/` بـ`aftersales.settings.manage`؛ `settings/` GET لكل مستخدم في شركة مرخّصة وPATCH بـ`aftersales.settings.manage`؛ `purchase-line-warranties/` PATCH بـ`aftersales.warranty.manage` لفاتورة مرحّلة فقط ولا يمسّ البطاقات الصادرة.
- `service-orders/`: `refuse-coverage/`/`restore-coverage/` بـ`aftersales.warranty.void`، وإضافة سطر البديل وتعديله بـ`aftersales.warranty.replace`؛ `refuse-coverage/` يرفع التغطية عن الأمر وحده وتبقى البطاقة سارية والصفحة العامة كما هي؛ `returned-unit/` بـ`aftersales.order.post` لـ`restocked`/التراجع و`aftersales.order.edit` لغيرهما؛ `lookup/?q=` أو `?card=<id>` بـ`aftersales.order.view` أو `create`؛ الإنشاء يقبل `paid_despite_referral` و`invoice_piece_confirmed` و`duplicate_open_reason` (تكرار ⇒ 409 `duplicate_open_order` بلا سبب).
- `/api/w/<token>` `AllowAny` بلا JS، `noindex`/`no-store`/`no-referrer`، خنق 30/دقيقة؛ مجهول/مشوَّه/مطفأة ⇒ 404، ونصّ المطفأة لا يحمل اسم الشركة؛ لا بحث بالرقم التسلسلي ولا عدّاد مشاهدات ولا كتابة.

## التقارير
ثلاثة في `after_sales/reports.py` (فئة «خدمة ما بعد البيع»، تُسجَّل في `AfterSalesConfig.ready()`) بلا شاشة خاصة:
- `after-sales-warranties-expiring` — تنتهي خلال `days` (30 افتراضاً، بلا المنتهية بواقعة)، `aftersales.warranty.view`.
- `after-sales-open-orders` — عندنا بعمرها وما ينقص لإغلاقها، `aftersales.order.view`.
- `after-sales-warranty-cost` — `SERVICE_ISSUE` بالتكلفة التاريخية وعمود «مصدر الكفالة» و`SERVICE_RESTOCK` سالبة بعمود «استبدال»، `aftersales.order.view`.

## الواجهة (`frontend_v2/`)
- المكوّنات في `frontend_v2/components/aftersales/`: `WarrantyCardsScreen.tsx` و`ServiceOrdersScreen.tsx` (ومفتاحاهما المستقلان في `frontend_v2/utils/viewPermissions.ts`)، `WarrantySettingsScreen.tsx`، `ManufacturerWarrantorModal.tsx`، `WarrantyPolicyModal.tsx`، `WarrantyPolicyBulkModal.tsx`، `ProductWarrantyPolicyLine.tsx`، `WarrantyCardModal.tsx`، `WarrantyVoidDialog.tsx`، `WarrantyPrintBar.tsx`، `useInvoiceWarrantyCount.ts`، `ServiceOrderIntakeModal.tsx`، `ServiceOrderDocument.tsx`، `ReturnedUnitBox.tsx`.
- معاينة `serial-impact` قبل `serial`، `count` للطباعة من الخادم، الروابط `?card=`/`?serial=`/`?order=`، والطباعة تفتح النافذة مع النقر (العميل الوحيد `frontend_v2/services/afterSalesApi.ts`)؛ والمنطق في `frontend_v2/utils/serviceOrder.ts` و`frontend_v2/utils/warranty.ts`، ومنه `warrantyQrImageSrc` يعرض QR صورةَ data URI لا SVG مضمَّناً، فلا يعمل سكربت داخله.

## الاعتماديات
**يعتمد على:** `accounting` — api فقط (`post_document`، `unpost_document`، `ensure_account`) لا `accounting.models` (`.importlinter`)؛ `inventory` — services (`record_stock_movement`، `inventory/serials.py`، `inventory/services.py`)؛ `sales` — services (`get_or_create_sales_settings`، `next_invoice_number`، `recalculate_invoice_amounts`) وmodels؛ `core` — `modules`/`access`/`api_defaults` و`core/hooks.py`؛ `device_registry` — models قراءة فقط بلا FK، خلف فحص ترخيص الوحدة.
**يعتمد عليه:** `docshare/documents/aftersales_docs.py` (`build_warranty_card`)؛ و`sales` ينادي أحداث فاتورة البيع الخمسة عبر `core/hooks.py` (`run_sale_event`) التي يسجّلها `after_sales/hooks.py` في `AfterSalesConfig.ready()`، و`core/scan.py` يقرأ الكفالة وأوامر الصيانة عبر `core/hooks.py` (`scan_warranty`/`scan_service_orders`) — فلا يستورد `core` ولا `sales` `after_sales`.

## قواعد لا يجوز كسرها
تفصيل كل قاعدةٍ ونصّها الكامل في `docs/history/modules/after_sales.md` تحت الرقم نفسه.
1. **الصفحة العامة قائمة بيضاء:** `public_view_model` وحده يحدد المنشور والقالب لا يقرأ البطاقة، والشركة تُؤخذ من البطاقة لا من الطلب؛ حقل جديد يمر منه وباختبار `test_warranty_verify.py`. `after_sales/verify.py` (`public_view_model`).
2. **بطاقة الإصلاح «كفالة إصلاح»:** على العامة بلا نطاق ولا رقم أمر؛ هما للداخل والمسح والشهادة. `after_sales/verify.py` (`public_view_model`).
3. **كل انتهاء بواقعة وكل إحياء حدث:** الانتهاء `ended` بـ`reason_code=end_reason` والإحياء `revived`؛ والسجل أحداث فقط فلا `ended_on` بلا حدث. `after_sales/services.py` (`log_warranty_event`).
4. **«مغطّى» مجاملة مسجّلة:** يكتب `log_courtesy_coverage` حدث `warranty` عند الإنشاء والقلب إلا لحكم `dealer`/`repair`؛ و`PATCH` يمر بتأكيدَي الإنشاء (`invoice_piece_confirmed`/`repair_fault_confirmed`) وإلا 400. `after_sales/service_orders.py` (`log_courtesy_coverage`).
5. **سقوط التغطية يسقط البديل غير المرحّل:** `_bill_order_parts` يقلبه مدفوعاً وإلا صار «استبدالاً مرحّلاً» لا يُسلَّم. `after_sales/services.py` (`_bill_order_parts`).
6. **المشاركة تصدر مرة:** `issue_card_on_share` يكتب `issued` مرة للبطاقة الحية بقناة المشاركة. `docshare/documents/aftersales_docs.py` (`issue_card_on_share`).
7. **الفارغة الشروط تطبع بشروط الشركة الحالية:** `_terms_groups` يقرأ `repair_terms` للإصلاح و`default_terms` لغيره بلا كتابة. `after_sales/certificates.py` (`_terms_groups`).
8. **العد على الخادم:** `warranties/?sales_invoice=<id>&live=1` يصفّي غير المنتهية و`useInvoiceWarrantyCount` يأخذ `count`. `after_sales/views.py` (`WarrantyCardViewSet`).
9. **الشهادة المطبوعة قائمة بيضاء:** `certificate_context` وحده يحدد المطبوع؛ لا سعر ولا مورّد ولا ملاحظات ولا رقم ملفّ الضريبة ولا رقم المشتغل المرخّص، ولو حملتهما `company_card` مصدر الترويسة؛ حقل جديد يمر منه وباختبار `test_warranty_certificate.py`، و`issued` مرة. `after_sales/certificates.py` (`certificate_context`).
10. **بطاقة صدرت لا تحذف:** لها حدث ⇒ `perform_destroy` 400 «اسحبها»؛ الحذف ليدوية بلا أحداث فقط؛ والسحب يبقي الرمز والرقم والصفحة «غير سارية». `after_sales/views.py` (`WarrantyCardViewSet`).
11. **`verify_token` لا يدور ولا يكشف:** لا يعاد توليده بإحياء أو إعادة ترحيل ولا يخرج حقلاً لأي serializer؛ `verify_url` وحده يخرج. `after_sales/models.py` (`WarrantyCard`).
12. **نطاق `WARRANTY_VERIFY_BASE_URL` ثابت:** الرابط المطبوع يحمله فتغييره يحتاج تحويلاً دائماً؛ يُضبط في `.env` وإلا سقط لرابط المشاركة. `after_sales/verify.py` (`verify_url`).
13. **`require_module` قبل `require_perm` في `initial()`** وإلا 403 يثبت وجود الوحدة لغير المرخّص. `after_sales/views.py` (`WarrantyCardViewSet`).
14. **البطاقة بتاريخ الفاتورة** لا الترحيل ولا التسليم؛ تاريخ المستند هو المقيد وحالة التسليم مشتقة قد تغيب. `after_sales/services.py` (`create_auto_warranty_cards`).
15. **تعطيل لا حذف:** `on_sale_unposted` يعلّق الحيّة بـ`invoice_unposted` ولا يحذف صفاً، ويرفض ما دامت على الفاتورة بطاقة `replacement` غير منتهية؛ إعادة الترحيل تحيي بمطابقة `(sales_invoice, product_serial)` لا بالبند؛ وبطاقة `returned` لا تحيا بترحيل. `after_sales/services.py` (`on_sale_unposted`).
16. **الوحدة المرتجعة من `ProductSerial.return_line` لا ترتيب `id`:** `restore_returned_sales_serials` يقرأ `line.serials` (إجباري تحت `required`) و`on_sales_return_posted` ينهي بطاقة تلك الوحدة. `inventory/serials.py` (`restore_returned_sales_serials`).
17. **المشتري الثاني بطاقة جديدة:** السؤال «غير منتهية للوحدة على هذه الفاتورة» لا مطلقاً، و`auto_sale` حيّة للوحدة على فاتورة أخرى تُنهى `superseded` بتاريخ الفاتورة الجديدة، واليدوية لا تمس. `after_sales/services.py` (`create_auto_warranty_cards`).
18. **لا فرادة شرطية على MySQL:** «بطاقة حيّة واحدة لكل وحدة على فاتورة واحدة» محصورة في الكود لا في القاعدة، ورقم أمر الصيانة عليه فهرس لا قيد وتفرّده من `next_document_number` بقفل الدفتر. `after_sales/models.py` (`ServiceOrder`).
19. **التمديد لا يقصّر:** `resolved_end_date` يرفض `new_end <= card.end_date` و`extend` يرفض بطاقةً منتهية بواقعة أو ملغاة؛ التقصير بنقطة `shorten/` بصلاحية `aftersales.warranty.void` وسبب إلزامي؛ و`PATCH` بنهاية أبكر على بطاقة نظام (`auto_sale`/`repair`/`replacement`) يُردّ بـ400، ويُجمَّد عليها كل حقل خارج `_AUTO_CARD_EDITABLE`؛ واليدوية وحدها حرّة التعديل. `after_sales/serializers.py` (`WarrantyExtendSerializer`)، و`after_sales/views.py` (`WarrantyCardViewSet.perform_update`).
20. **الإلغاء كله أو لا شيء:** أمر مفتوح بقطع مغطاة مرحّلة يمنع الإلغاء ويسمّي الأمر؛ والتراجع عن الإلغاء لا يعيد قطعةً حُوِّلت إلى «مفوترة»؛ `post_covered_parts` يرفض الملغاة/المنتهية و`ServiceOrderSerializer.validate` يرفض `warranty_covered=True` على ملغاة؛ والأمر المغطّى المفتوح `in_repair`/`ready` يعود إلى `awaiting_approval` وتُمسح موافقته؛ والمعاينة والتنفيذ كلاهما من `void_impact`. `after_sales/services.py` (`void_dealer_warranty`).
21. **التمديد يكتب حدثاً لا ملاحظة:** `extend` ينادي `log_warranty_event` بـ`extend` و`courtesy` والتاريخين ولا يمس `card.notes`، والأحداث على `WarrantyCardEvent`. `after_sales/views.py` (`WarrantyCardViewSet`).
22. **الصفحة العامة بلا ملاحظات ولا سبب انتهاء:** `build_warranty_card` يفرغ `notes` والحالة من `status_on` لا `end_date`؛ صفحة `warranty_card` الحيّة شهادة #238 بقائمة `certificate_context`، والمنتهية (`ended_on`) تبقى على القالب العام، وصفحة الرابط لا تُوسم «إعادة طباعة» (`mark_reprint=False`). `docshare/documents/aftersales_docs.py` (`build_warranty_card`).
23. **قفل التجسّد:** `post_covered_parts` يقفل `covered` و`generate_service_invoice` يقفل `billable`؛ والمقفول لا يعدل ولا يحذف ولا يعاد تصنيفه (`part_detail` في `after_sales/views.py`). `after_sales/service_orders.py` (`post_covered_parts`).
24. **وجود فاتورة لا يعني حسم الفوترة:** الفحص لكل `billable` بلا `materialized_at`؛ وقطعة أضيفت بعد الفاتورة (والإضافة مسموحة ما لم يُسلَّم الأمر أو يُلغَ) تمنع التسليم ما لم يكتب `billing_waived_reason`. `after_sales/service_orders.py` (`billing_is_resolved`).
25. **القطعة المغطاة المرقّمة تستهلك رقمها:** `post_covered_parts` يفحص `assert_issue_serials_declared` قبل الكتابة ثم `issue_serials` فتصير `STATUS_ISSUED` لا `STATUS_SOLD` فلا يخصّصها بيع FIFO؛ `unpost_covered_parts` يعيدها `in_stock`؛ والفرض عبر `effective_serial_mode`: `sales_serial_mode` للشركة، أو `required` لمنتج عليه سياسة كفالة `serial`، أيّهما فرض. `after_sales/service_orders.py` (`post_covered_parts`).
26. **سعر صفري لقطعة مفوترة مرفوض لا مجاني:** `generate_service_invoice` يرد 400 على أي `billable` ≤0، و`validate_billing` يفحص `billing` مقابل `BILLING_CHOICES` عند الإضافة والتعديل معاً فلا تسقط بصمت. `after_sales/service_orders.py` (`generate_service_invoice`).
27. **الصرف بتاريخ الترحيل لا الاستقبال:** `post_covered_parts` يستعمل `timezone.localdate()` لـ`SERVICE_ISSUE` وقيدها، و`validate_fiscal_period` قبل الكتابة ولو بكلفة صفرية. `after_sales/service_orders.py` (`post_covered_parts`).
28. **`SERVICE_ISSUE` مرجع مستقل** لا يدخل `sales_cogs_map` (`sales/services/pricing.py`، تفلتر `SALE`/`STOCK_ISSUE`)، فمصروف الكفالة تشغيلي لا COGS؛ ولا يُستعمل `STOCK_ISSUE` هنا. `after_sales/service_orders.py` (`post_covered_parts`).
29. **الحالة لا تغيّر بـPATCH:** `status`/`outcome`/`covered_posted_at`/`sales_invoice` `read_only` والانتقال من `transition` وحدها. `after_sales/serializers.py` (`ServiceOrderSerializer`).
30. **لا حذف لأمر صيانة** — الإلغاء بديله، وممنوع مع ترحيل قائم أو فاتورة مرتبطة. `after_sales/service_orders.py` (`cancellation_blockers`).
31. **المسلّم مجمّد:** لا تعديل ولا نقل حالة ولا تراجع عن صرف قطعه. `after_sales/service_orders.py` (`transition_status`).
32. **صرف بكلفة صفرية يسجل حركة بلا قيد** — البضاعة خرجت والقيد الصفري مرفوض من `post_journal`. `after_sales/service_orders.py` (`post_covered_parts`).
33. **`device_registry` بلا FK**: الرابط نصي وحده؛ أي FK يكسر إطفاء الوحدتين وحياد سجله مالياً. `after_sales/service_orders.py` (`intake_lookup`).
34. **حذف جهة المصنع فحص عام لا قائمة:** `perform_destroy` يلتقط `ProtectedError` فيرد 400 لا 500؛ وأي مرجع جديد يُعرَّف بـ`on_delete=PROTECT` يُحمى تلقائياً. `after_sales/views.py` (`ManufacturerWarrantorViewSet`).
35. **لا سياسة = لا بطاقة:** `create_auto_warranty_cards` يسأل `WarrantyPolicy` لكل منتج؛ بلا صف لا بطاقة مهما كان `is_serialized`، ووجودها وحده الشرط — و`dealer_months=0` صالح بمدّة صفر ولا يمنع المصنع/المورّد. `after_sales/services.py` (`create_auto_warranty_cards`).
36. **`terms_text` مجمّد عند الإنشاء ولا يتبع السياسة:** تعديل `terms_override` بعد الصدور لا يغير المحفوظ. `after_sales/services.py` (`create_auto_warranty_cards`).
37. **حقلا الكفالة على `inventory.Product` (`warranty_months`/`supplier_warranty_months`) محذوفان:** القارئ لـ`WarrantyPolicy` بـ`product_id`؛ والهجرة 0039 في `inventory/migrations/` تعتمد 0008 في `after_sales/migrations/`. `after_sales/models.py` (`WarrantyPolicy`).
38. **`bulk/` كل أو لا شيء:** فشل أي براند 400 بلا كتابة صف ولا تصفية صامتة. `after_sales/views.py` (`WarrantyPolicyViewSet`).
39. **طبقة المصنع مجمّدة إلا البداية:** الجهة والمدّة مجمّدتان على البطاقة التلقائية؛ `_AUTO_CARD_EDITABLE` يفتح `manufacturer_start_date` وحدها والنهاية من المدة المجمّدة (قيمة العميل تُتجاهل)؛ و`manufacturer_status_on` مستقلة و`None` بلا جهة. `after_sales/models.py` (`manufacturer_status_on`)، و`after_sales/views.py` (`WarrantyCardViewSet.perform_update`).
40. **طبقة المصنع مصدر واحد:** `_resolve_manufacturer_layer` تحسم الوحدات باستعلام واحد: آخر `auto_sale` سابقة وقف بيعها فعلاً (حيّة أو منتهية وتنسخ)، وإلا `PurchaseLineWarranty` (ولو فارغة الجهة)، وإلا `WarrantyPolicy`؛ وما لم يقف بيعه (`sale_cancelled`/`invoice_unposted`) يستبعد فيسقط للأقدم. `after_sales/services.py` (`_resolve_manufacturer_layer`).
41. **سياسة `serial` تفرض الرقم بخطاف لا استيراد:** `effective_serial_mode` المستهلك الوحيد؛ ويمنع إلغاء تتبّع منتج عليه السياسة (`_validate_serial_tracking_toggle` في `inventory/serializers.py`) ويسأل عن المنتج وإخوته تحت الأب معاً لأن `is_serialized` أبوي تنزله مزامنة العائلة. `after_sales/hooks.py` (`serial_requirement_provider`).
42. **حفظ سياسة `serial` يرفع `is_serialized` ولا يخفضه:** الحفظ ينادي ضمان الترقيم على البراند وإخوته بمزامنة العائلة، وحذف السياسة لا يمس القيمة. `after_sales/views.py` (`WarrantyPolicyViewSet`).
43. **بطاقة «كفالة على الفاتورة» بلا `product_serial`:** بطاقة كمية لكل `(sales_invoice, product)` بلا مطابقة وحدة؛ والمرجع الجزئي يمسّها عبر `_apply_invoice_card_return` فيزيد/ينقص `returned_quantity` بحدث جزئي (`ended`/`revived` مع `quantity`)، وبلوغ الصفر ينهيها `returned`؛ وكل قارئ للتسلسلي يستبعدها (`serial=""` أو `None`). `after_sales/services.py` (`_apply_invoice_card_return`).
44. **بطاقة الفاتورة تطابق بمرساة الفاتورة لا بالسياسة الحالية:** تُطلب البطاقة القائمة بـ`sales_invoice` أياً كانت سياسة المنتج اليوم؛ فالسياسة تقرّر إنشاء بطاقة جديدة وحده، لا إحياء القائمة ولا إنقاصها؛ وتغيّرها أو حذفها بعد البيع لا يُسقطها؛ ولا قصّ (`min`) لأن `guard_sales_return_quantities` (`sales/services/returnable_quantities.py`) يمنع تجاوز القابل للإرجاع؛ وكمية كسرية لمنتج `method=invoice` تُرفض بـ400. `after_sales/services.py` (`_apply_invoice_card_return`).
45. **`device_name` التلقائي والبحث بالتسلسلي عبر `product_display_name` لا `str(product)`:** القيمة مجمّدة من الآن فقط والأقدم بلا backfill؛ والكتابة تقص بحد العمود. `inventory/services.py` (`product_display_name`).
46. **الحكم في الخادم وحده:** `intake_verdict` الوحيد يقرر؛ `sales_invoice` لا يُعبَّأ مسبقاً أبداً، و`warranty_covered` لا يُعبَّأ إلا لحكم `dealer`، والبطاقة المنتهية لا تعبّئ الزبون؛ حكم «إحالة» لا تفتح له الواجهة أمراً إلا «إصلاحاً مدفوعاً بطلب الزبون» (`paid_despite_referral`: يفرض `warranty_covered=False`، و400 لغير حكم الإحالة)، والخادم لا يمنع أمراً بلا العلَم؛ وحكم `repair` لا يغطّي إلا ببطاقة سارية و`repair_fault_confirmed` معاً (`ServiceOrderSerializer.create`)، وإلا بقي الأمر مدفوعاً مرتبطاً بالبطاقة؛ ونتائج البحث صفٌّ لكل بطاقة فلا تُدمج بطاقة الإصلاح مع بطاقة البيع. `after_sales/service_orders.py` (`intake_verdict`).
47. **`phone_key` مشتق لا يكتب من الخارج:** `editable=False` يحفظه الحفظ والـbulk_create؛ وأي إنشاء آخر يمر `phone_key_of`؛ وهجرة `0019` تحمل نسخة تطبيع مستقلة لا يغيّرها تعديل `phone_key_of`، وتعديلهما معاً يستلزم هجرة ملء جديدة؛ والبحث بالهاتف لـ9–14 رقماً فقط. `after_sales/models.py` (`phone_key_of`).
48. **المعطوب لا يعود بأعلى من كلفة دخوله:** كلفة `SERVICE_RESTOCK` الأصغر من صرف البديل وكلفة الوحدة التاريخية، وغياب إحداهما يحكم للأخرى وإلا فلا قيد؛ و`SERVICE_RESTOCK` و`SERVICE_WARRANTY_RECOVERY` خارج `sales_cogs_map`، والتراجع عنهما بـ`unpost_document` بهذين النوعين وحدهما؛ و«أتلف» لا يمس مخزوناً ولا قيداً وتبقى `defective`. `after_sales/service_orders.py` (`set_returned_unit_state`).
49. **الأمر المفتوح المكرر يحتاج سبباً:** `perform_create` غير محصّن ضد السباق، و`duplicate_open_reason` يكتب حدثاً بالسبب وإلا 409. `after_sales/views.py` (`ServiceOrderViewSet`).
50. **تقارير الوحدة محروسة بالترخيص:** الثلاثة في `after_sales/reports.py` تحمل `module="after_sales"` فيرد `report_run` **404 لا 403** وتختفي من الفهرس. `core/reports_api.py` (`report_run`). (التفصيل: docs/history/modules/after_sales.md §التقارير)
51. **حالة الكفالة مشتقّة لا مخزّنة:** `status_on` يقدّم الانتهاء بواقعة (`ended_on`) ثم الإلغاء (`voided_at`، طبقة التاجر وحدها) ثم `end_date`؛ وكل فلترة على `end_date` تمرّ من `active_on`/`expired_on`، وهما تستثنيان المنتهية بواقعة والملغاة، ولا مقارنة حرّة في مكان آخر. `after_sales/models.py` (`WarrantyCardQuerySet`). (التفصيل: docs/history/modules/after_sales.md §الغرض)

## الاختبارات
تحت `after_sales/tests/` ما لم يذكر غيره:
- `test_warranty*.py` (الكفالة ودوراتها وأحداثها وشهادتها وتحققها وإلغاؤها وسياساتها)، `test_service_orders.py`، `test_repair_warranty.py`، `test_replacement.py`، `test_shop_days_extension.py`، `test_returned_unit.py`.
- `test_manufacturer_*.py`، `test_purchase_line_warranty.py`، `test_intake.py`، `test_reports.py`، `test_referral.py`، `test_product_display_name_parity.py`.
- خارجها: `logistics/tests/test_issued_serial_purchase_guards.py`، `docshare/tests/test_voucher_and_aftersales.py`.
