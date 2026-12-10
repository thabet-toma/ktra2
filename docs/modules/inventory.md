# inventory — المنتجات والمخزون: الحركة الوحيدة التي تغيّر الرصيد والتكلفة، والوحدات المُرقَّمة

> مبني على قراءة الكود مباشرةً بتاريخ 2026-09-28. عند تعارض هذا الملف مع الكود، الكود هو المرجع.

## الغرض
يملك هذا الـapp بطاقة المنتج (`Product`)، تصنيفاته ووحداته وشرائح أسعاره، المستودعات،
وسجلّ حركة المخزون (`StockMovement`) الذي هو **المصدر الوحيد** لتغيير `quantity_on_hand`
و`avg_cost`. والكلفةُ منذ #137 **بطبقات FIFO** لا بمتوسّطٍ مرجَّح: `StockLayer` لكلّ ورود،
و`StockLayerConsumption` تسجّل أيَّ طبقةٍ أكل منها أيُّ صرفٍ وكم — وهي ما يجعل إلغاء الترحيل
يردّ البضاعة إلى طبقتها **وموقعِها في الرتل** بالضبط لا بالتقريب. و`StockLayerReconciliation` نظيرُها للسدّ: أيُّ وارِدٍ سدّ أيَّ طبقةٍ مؤقّتة وكم — فإلغاءُ ترحيل الوارد يفتح الطبقةَ التي سدّها بعينها. كل **حركة مخزون** — البيع ومرتجعه، والشراء ومرتجع إرساليته (GRR)، والاستلام والتسليم، والتحويل والجرد، والرصيد الافتتاحي، والصيانة والحركات اليدوية —
تمرّ من `record_stock_movement()` الذي يحدّث الرصيد ومتوسط التكلفة ذرّياً ويحفظ لقطات
قبل/بعد على الحركة نفسها. أمّا **مرتجع الفاتورة** بوضع `invoice` فماليٌّ بلا حركة مخزون فلا يمرّ منها —
الجزء المخزني منه يأتي من مرتجع الإرسالية (GRR) — بينما المرتجع القديم المجمّع (`legacy_combined`) ما زال يُخرج
`RETURN_OUT` بنفسه عبر `record_stock_movement` في `logistics/services.py` (`post_purchase_return`). ويستضيف كذلك تتبّع الوحدة المُرقَّمة (`ProductSerial`) في ملف
`serials.py` المستقل، ومستندَي `WarehouseTransfer` و`Stocktake`.

## أهم الملفات
| الملف | الغرض | أسطر |
|---|---|---|
| `inventory/services.py` | `record_stock_movement` + التحام FIFO، عكس الحركات، بطاقة المنتج، نماذج التكلفة، ترحيل التحويل والجرد | 3329 |
| `inventory/cogs_method.py` | `method_unit_cost` يقرأ سعر الطريقة، و`last_purchase_unit_costs` يقرؤه دفعةً واحدةً لقائمة منتجات (`method_unit_cost` يتّكئ عليها مصدراً واحداً)، و`tenant_cogs_method` تقرأ طريقة الشركة مع السقوط إلى FIFO، و`apply_sale_cogs_snapshot` يحدد لقطة صرف البيع، مع `FIXED_SNAPSHOT_METHODS` و`cost_variance_account_id` و`MISSING_COST_VARIANCE_ACCOUNT_ERROR` لتوجيه تصحيحات اللقطة الثابتة، و`build_cogs_adjustment_lines` لبناء أسطر قيد تسوية ت.ب.م/الفروقات/المخزون، وتستدعيها `inventory/services.py` (`_post_provisional_reconciliation_diff`)، والمساعدين `is_sale_issue` و`sync_fifo_snapshot` | 148 |
| `inventory/views.py` | ViewSets: المنتجات، الحركات، المستودعات، التحويلات، الجرد | 2453 |
| `inventory/serials.py` | كل منطق الأرقام التسلسلية للشراء والبيع (وحدة مستقلة عن services) | 1716 |
| `inventory/models.py` | 21 موديل: المنتج (البراند)، المنتج الأب (`ProductFamily`)، الفئة، الوحدة، المستودع، الحركة، الشرائح، الوحدة المُرقَّمة، التحويل، الجرد، وسلسلة الطلب الأسبوعية المحسوبة (`ProductDemandForecast`، #32)، وموقعُ التخزين لكلّ مخزن (`ProductStorageLocation`، TASK-2a) | 1269 |
| `inventory/fifo.py` | **محرّك طبقات FIFO** (#137، نظير `accounting/fx_fifo.py`): إنشاء طبقة · استهلاكٌ بالأقدم أوّلاً ونمط AVCO تناسبي · ردٌّ دقيقٌ إلى الطبقة وموقعِها · طبقةٌ افتتاحيّةٌ كسولة للبضاعة القائمة · تسويةُ الطبقات المؤقّتة · متوسّطٌ مشتقّ |
| `inventory/stock_status.py` | **مصدر الحقيقة الوحيد لحالة المخزون** (نفذ/منخفض/فائض/متوفّر): تعبير ORM ودالّة بايثون وفلتر — يستهلكها السيريالايزر والجدول والداشبورد والتقارير | 366 |

| `inventory/serializers.py` | تمثيل المنتج والحركة والمستندات | 1236 |
| `inventory/urls.py` | 10 تسجيلات على `DefaultRouter` واحد لـ`/api/inventory/` (`core/urls.py`) | 23 |
| `inventory/agent_api.py` | نقطة بوت الفواتير للمنتجات (`/api/agent/products/`، مسجَّلة في `core/urls.py`). تسكن هنا لا في `core` لأن `.importlinter` يمنع `core` من استيراد `inventory.serializers`؛ ولا تستورد `sales`/`logistics` (عقد الاتجاه المعكوس) | 125 |

## الـModels
| Model | الحقول المفتاحية | العلاقات المهمة |
|---|---|---|
| `Product` | `sku`, `barcode`, `variant_group`, `brand`, `quantity_on_hand`, `avg_cost`, `standard_cost` (**M1A / M1B-3a** — التكلفة المعيارية الاختيارية `Decimal(18,4)` غيرُ سالبة؛ `NULL` = «لم تُحدَّد» والصفرُ كلفةٌ صريحة؛ يقرأها `inventory/cogs_method.py` (`method_unit_cost`)، وتُعرض وتُحرَّر في `inventory/serializers.py` (`ProductSerializer`) وتُسجَّل تغييراتها في سجل النشاط عبر `inventory/views.py` (`ProductViewSet`) بوسم «السعر الثابت»)، `sale_price`, `is_serialized`, `is_service`, `is_active` (T2 — نشط/غير نشط، الافتراضي `True`)، `min_stock_level`/`max_stock_level` (ثنائي إعادة الطلب: الأدنى **هو** نقطة الطلب، والأقصى هو المستوى الذي يُطلَب حتى بلوغه) | `category→ProductCategory`, `uom→UnitOfMeasure`، و6 FKs تجاوز حسابات على `accounting.Account`؛ فريد `(tenant, sku)`. `family→ProductFamily` **قابلٌ للفراغ** (task20) — البراند هذا هو `Product` الكلاسيكي بلا حذف حقل. **لا حقلَي كفالة على هذا النموذج (#231)** — `warranty_months`/`supplier_warranty_months` انتقلا إلى `after_sales.WarrantyPolicy` (صفٌّ مستقل، OneToOne على `Product`)؛ الهجرة `inventory/migrations/0039_remove_warranty_months_fields.py` حذفتهما بعد أن نقلت `after_sales/migrations/0008_backfill_warranty_policies.py` كل قيمةٍ قائمة |
| `ProductFamily` (task20) | `name_ar`, `name_en`, `min_stock_level`/`max_stock_level`, `is_serialized`, `is_service` | «المنتج» — الأب فوق `Product` (الشكل أ، #17). **بلا رقم إطلاقاً**: لا رصيد ولا تكلفة ولا FK من حركة؛ كل مجموعٍ يُشتقّ عند القراءة من `brands` (`Product.family` معكوساً). `category→ProductCategory`, `uom→UnitOfMeasure`، و6 FKs تجاوز حسابات على `accounting.Account` — نفس الأعمدة فيزيائياً موجودة أيضاً على `Product` (قاعدة التعايش، `inventory.services.resolve_family_field`) |
| `StockMovement` | `movement_type` (IN/OUT/ADJUST_IN/ADJUST_OUT/RETURN_IN/RETURN_OUT), `quantity`, `unit_cost`, `total_cost`, `cogs_cost`/`cogs_method` (لقطة تكلفة المبيع وطريقتها؛ `NULL` في الاثنين تاريخية أو لم تُلتقط، والصفر قيمة صريحة؛ يكتبها صرف البيع والمرتجع، واختلاط طرق الأصول يترك الطريقة `NULL` مع وجود التكلفة؛ وكل صرفٍ غير بيعٍ تحت AVCO يحمل `cogs_method='avco'` و`cogs_cost` `NULL`)، `reference_type`, `reference_id`, `quantity_before/after`, `avg_cost_before/after` | `product` (PROTECT)، `warehouse` (PROTECT)، `branch→tenants.Branch`، `partner→partners.Partner`؛ خاصيتا `origin` و`effective_cogs` (تقرأ `cogs_cost` إن وُجدت وإلا `total_cost`) |
| `ProductCategory` | `name`, `parent` | `revenue_account`, `cogs_account`, `inventory_account` → `accounting.Account` |
| `StockLayer` | كميات الطبقة وكلفة وحدتها | المنتج وحركة الورود |
| `StockLayerConsumption` | كمية الاستهلاك ولقطة الكلفة | حركة الصرف والطبقة |
| `StockLayerRestoration` | كمية الاستعادة ولقطة الكلفة | حركة المرتجع وحركة الأصل والطبقة |
| `Warehouse` | `code`, `code_key` (مُولَّد), `is_default`, `is_active` | `branch→tenants.Branch` (اختياري)؛ فريد `(tenant, code_key)` **بلا شرط** — و`code_key` = `NULLIF(code,'')` فالرمزُ الفارغ يتكرّر كما ينبغي. كان القيدُ شرطيّاً وMySQL تتجاهله بصمت، أي أنّ رمزين متطابقين في شركةٍ واحدة كانا يُقبلان فعلاً. والرسالةُ العربيّةُ من `WarehouseViewSet` (`_reject_duplicate_code`) — **حارسٌ لم يكن موجوداً** |
| `ProductSerial` | `serial`, `status` (`in_stock`/`sold`/`issued`/`defective`/`returned_supplier` — الأخيرة لـPRET-M2: أُعيدت للمورد بمرتجع إرسالية؛ و`warehouse` هو **آخر مستودع معروف** للوحدة، يُضبط عند الاستلام وعند مرتجع الإرسالية ولا تحدّثه التحويلات المستودعية لأنها كميّةٌ لا تسلسلية) | `purchase_item→logistics.PurchaseInvoiceItem`، `warehouse→Warehouse`، `returned_by_grr_line→logistics.GoodsReturnLine`، `received_by_receipt_line→logistics.GoodsReceiptLine` (سطر الإرسالية التي استلمت الوحدة أو أعادت تفعيلها — `SET_NULL`)، `sales_line→sales.SalesInvoiceLine`، `return_line→sales.SalesInvoiceLine` (بند مرجع البيع الذي أعادها — انظر «مرجع البيع لا يمحو أثر البيع»)، `issued_to→after_sales.ServiceOrderPart` (بند المستند الذي صرفها خارج البيع، #223 — مرجعٌ نصّي كنظيريه أعلاه، لا استيراد)؛ فريد `(tenant, product, serial)`، وفهرس `(tenant, serial)` لبحث المسح الذي لا يعرف المنتج (`prodserial_tenant_serial`) |
| `ProductPriceTier` | `tier_type` (sale/purchase), `tier_number`, `price`, `tax_inclusive` | فريد `(product, tier_type, tier_number)` |
| `ProductMerge` (task24) | `snapshot` (JSON: لكل براند مُضموم `family_id`/`brand`/`name_ar`/`name_en` قبل الضمّ), `undone_at` | سلّة محذوفات على نمط `accounting.VoidedJournal` — `target_family→ProductFamily` (لا يُحذف أبداً)؛ `undo_product_merge` يعكسها حرفياً من `snapshot` |
| `ProductDemandForecast` (#32) | `level`, `trend` (ستّ خانات عشرية)، `weeks_observed`, `mad`, `last_week_start`, `computed_at` | `product→Product` (`OneToOneField` — صفٌّ واحد لكل منتج). يكتبه حصراً `python manage.py recompute_demand_forecast` (`core/replenishment.py` — `holt_forecast`/`weekly_demand_series`)؛ يقرأه المسار `auto` (#33) في `core/replenishment.py` (`_product_row`) دفعةً واحدة للشركة (`_forecast_map`) |
| `SupplierProduct` | `supplier_sku`, `supplier_name`, `min_order_qty` (#34، اختياري) | `supplier→partners.Partner`، `product→Product`؛ فريد `(tenant, supplier, supplier_sku)` — **لا** على `(tenant, supplier, product)`: للمورّد أن يحمل أكثر من رقم للمنتج الواحد، والممنوع عكسُه (رقمٌ واحد لمنتجين يجعل المطابقة تخميناً). محايد مالياً بالكامل. `min_order_qty` خاصّية العلاقة لا الصنف — المورّد الصيني يفرض خمسين والمحلّي يبيع بالقطعة، للصنف نفسه |
| `WarehouseTransfer` / `WarehouseTransferLine` | `transfer_number`, `is_posted`, `quantity` | `source_warehouse` / `dest_warehouse` (PROTECT) — بلا قيد محاسبي (`:384`) |
| `Stocktake` / `StocktakeLine` | `is_posted`, `counted_quantity` (`null` = لم يُعدّ بعد، K1)، `counted_by_name`/`counted_at` (مَن عدّ ومتى)، `system_quantity`, `variance`, `scope` (JSON نطاق التوليد — `null` = يدوي وكل صفٍّ قائم)، `created_by` | `journal→accounting.JournalHeader` — قيد فرق الجرد |
| `StocktakeCountLink` (K3) | `counter_name` (≤80، اسم العادّ)، `categories` (JSON: تصنيفات مباشرة، `null` = الجرد كلّه)، `finished_at`، `created_by` | `stocktake→Stocktake` (`related_name='count_links'`, CASCADE) و`share→docshare.DocumentShare` (`OneToOne`, CASCADE) — **التوكن والانتهاء والإبطال في المشاركة وحدها**، لا عمودَ توكنٍ ثانٍ ولا آلةَ صلاحيةٍ ثانية |
| `ProductStorageLocation` (TASK-2a) | `kind` (`grid` = عمود وصف، `code` = رمز القسم)، `column` (≤20)، `row` (≤20)، `code` (≤50)، وخاصّية `label` (النصّ المعروض وحده: `عمود {column} · صف {row}` أو `code`) | `product→Product` (CASCADE، `related_name='storage_locations'`)، `warehouse→Warehouse` (CASCADE، `related_name='product_locations'`)؛ فريد `(product, warehouse)` (`idx_product_storage_location_unique`). **إرشاديٌّ محض**: لا رصيدَ لكل موقع ولا حركةَ مخزونٍ ولا قيد — الرصيد يبقى رقمَ الشركة الواحد، و`Product.storage_location` النصّيّ القديم يبقى حقلَه وعمودَه وسلوكَه في `ProductSerializer` بلا تغيير. **وأين يُرى (TASK-2b)**: يُحرَّر في قسم «موقع التخزين» بتبويب «بيانات أخرى» في `frontend_v2/components/items/ItemForm.tsx` (سطرٌ لكل مخزن، والتحقّق والتحويل في `frontend_v2/utils/storageLocations.ts`)، ويُعرض في `ProductOverview` بـ`frontend_v2/components/items/ProductInsightTabs.tsx` باسم المخزن و`label` الموقع — ومنها في `ProductCardModal` نفسِه، ويُخفى للخدمة |

## دوال الـservices العامة
```python
# التوقيعات فقط — منسوخة حرفياً من inventory/services.py
def record_stock_movement(
    *,
    product: Product,
    movement_type: str,
    quantity: Decimal,
    unit_cost: Decimal = Decimal('0'),
    reference_type: str = 'MANUAL',
    reference_id: int | None = None,
    partner=None,
    movement_date,
    notes: str = '',
    tenant=None,
    branch=None,
    warehouse=None,
) -> StockMovement:  # القلب: يقفل المنتج، يطبّق WAC، يُنشئ الحركة ويحدّث الرصيد ذرّياً (سطر 154)
def reverse_stock_movements(*, tenant_id, reference_id, reference_types) -> int:  # حذف حركات مستند + إعادة احتساب (302)
def find_stock_dependents(*, tenant_id, reference_id, reference_types) -> list[dict]:  # من بنى على هذه البضاعة (371)
def receive_shipment_stock(shipment, movement_date=None):  # استلام شحنة استيراد — مسارٌ قديم: لم تعد إشارة «Cleared» تستدعيه، البضاعة تُستلَم من الفاتورة الدولية (431)
def product_profile(*, tenant_id: int, product_id: int) -> dict:  # بطاقة المنتج (710) — ومعه `storage_locations` (TASK-2a)
def product_storage_locations(*, tenant_id: int, product_id: int) -> list[dict]:  # مواقع التخزين لكل مخزن، استعلامٌ واحد (`select_related('warehouse')`) مرتّبٌ باسم المخزن ثم id — يقرؤه إجراءُ `storage-locations/` وكرتُ المنتج معاً، ويختلف شكلُ مفتاح المخزن وحده (`warehouse` في النقطة، `warehouse_id` في الكرت)
def category_descendant_ids(*, tenant_id: int, category_id: int) -> list[int]:  # التصنيف وكل أحفاده — نسخة واحدة يقرؤها الكرت المجمّع وفلتر `?category=` معاً
def category_descendant_product_ids(*, tenant_id: int, category_id: int) -> list[int]:  # منتجات تصنيفٍ وأحفاده — الخادم يشتقّها بدل تعدادها في الطلب
def product_group_profile(*, tenant_id: int, product_ids: list[int]) -> dict:  # الكرت المجمّع (823)
def product_stock_ledger(*, tenant_id, product_id=None, product_ids=None, limit=50, offset=0) -> dict:  # (887)
def partner_stock_movements(*, tenant_id, partner_id, limit=50, offset=0) -> dict:  # حركات مخزون الشريك مجمَّعةً تحت المستند المسبِّب (تبويب «المال» في كرته)
def document_stock_movements(*, tenant_id, reference_types, reference_id) -> dict:  # المحور الثالث: حركات **مستندٍ واحد** — أثر الفاتورة على المخزون داخل شاشتها، بلقطتَي `quantity_before`/`quantity_after` المخزَّنتين. بلا ترقيم: بنود المستند محدودة بطبعها
def product_linked_invoices(*, tenant_id, product_id=None, product_ids=None) -> list[dict]:  # (929)
# ‏#214-ب: صفُّ `SALES_INVOICE` يحمل `invoice_kind` (بيع/مرتجع بيع/شراء/مرتجع
# شراء). `SalesInvoice` نموذجٌ واحدٌ لأربعة أنواع، وتسطيحُها إلى `document_type`
# وحدَه كان يجعل الواجهةَ تكتب «بيع» على المرتجع في كرت الصنف وملفّ الطرف.
def product_cost_breakdown(*, tenant_id: int, product_id: int) -> dict:  # تفصيل تكلفة المشتريات المرحّلة للعرض
def sync_avg_cost_from_layers(product, *, apply: bool = False) -> dict:  # يزامن Product.avg_cost من متوسط طبقات FIFO المفتوحة ويتخطّى غير المغطّى ومن لا تبقى له طبقة حقيقية (غير مؤقتة) عندما يكون الهدف صفراً
def repair_zeroed_avg_cost(product, *, apply: bool = False) -> dict:  # يستعيد الكلفة المصفّرة من لقطات الحركات مع مراجعة التعارضات
def set_owner_avg_cost(product, cost, *, apply: bool = False) -> dict:  # يضبط كلفة المالك لمنتجٍ مصفَّر فقط
def warehouse_stock_summary(*, tenant_id: int, warehouse_id: int) -> dict:  # (78)
def generate_next_sku(tenant) -> str:  # (140)
def create_product_with_family(*, tenant=None, tenant_id=None, **fields) -> tuple[ProductFamily, Product]:  # نقطة الإنشاء الموحّدة الوحيدة (task20) — أربعة مسارات حيّة تمرّ من هنا: واجهة المنتجات، وتجسيد عرض المورّد، ومنتج الأجرة في `after_sales`، وجسر المزامنة `bridge`
def sync_family_from_product(product) -> bool:  # (task20) الأب مرآةٌ تتبع صفّ البراند — اتجاه الكتابة واحدٌ لا اثنان أثناء الانتقال، ونزولُه على إخوته مقيَّدٌ بشركة العائلة في `inventory/services.py` (`_push_family_fields_to_siblings`) فلا يمسّ صفّاً دخيلاً من شركةٍ أخرى؛ **ولا تقع المزامنة نفسها** (ولا الدفعة `sync_families_from_products`) على براندٍ يخالف `tenant_id` أبيه: المفردة `sync_family_from_product` تُعيد `False` بلا كتابة، والدفعة تُسقط ذلك الصفّ بتحذيرٍ بمعرّفاتٍ فقط وتُكمل بقية الصفوف، و`add_brand_to_family` ترفض شركةً مخالفة وتقرأ براندات الأب بفلتر شركته فلا تُسمّي صفّاً دخيلاً ولا تعدّه
def resolve_family_field(product, field_name: str):  # قاعدة التعايش (task20) — من الأب إن وُجد، وإلا من صفّ البراند نفسه
def normalize_product_name(name) -> str:  # (task21) تطبيعٌ إملائي عربي — تشكيل/تطويل/مسافات/ألف-همزة، بلا مطابقة صوتية
def find_by_normalized_name(queryset, name, *, fields=('name_ar', 'name_en')):  # (task21) مطابقةٌ واحدة — شاشة التسجيل عبر `check-name`
def build_normalized_name_index(queryset, *, fields=('name_ar', 'name_en')) -> dict:  # (task21) فهرسٌ يُبنى مرّةً — تجسيد عرض المورّد داخل حلقة البنود
def add_brand_to_family(*, family, brand_name, tenant=None, sku=None):  # (task21) يلحق براندًا بأبٍ قائم — أوّل براندٍ صريح يُسمّي الضمنيّ (تحديث)، والثاني فصاعداً صفٌّ جديد
def merge_products(*, tenant, target_product_id, product_ids, brands=None, user=None):  # (task24) يضمّ براندات قائمة تحت أب واحد — بلا حركة مخزون ولا قيد؛ يطبّع الاسم على اسم الهدف ويسجّل `ProductMerge` للتراجع. `brands` يشمل الهدف نفسه (دلتا ٢) — منفصلٌ عن `moved` لكن في نفس `snapshot`
def undo_product_merge(*, tenant, merge_id):  # (task24) يعكس ضمّاً بالكامل من `ProductMerge.snapshot` — الأب والاسم والبراند كما كانوا حرفياً
def post_warehouse_transfer(transfer, user=None):  # يقيّم الوارد بكلفة الصادر بلا قيد
def unpost_warehouse_transfer(transfer, user=None):  # يقيّم الوارد بكلفة الصادر بلا قيد
def create_stocktake_from_scope(*, tenant, user, stocktake_date, warehouse, notes, scope) -> Stocktake:  # K1 — يتحقّق من النطاق (تصنيفات الشركة ومنتجاتها الصريحة — ST-1) ويولّد بنداً `counted_quantity=None` لكل منتجٍ مطابق؛ الترقيم يبقى في `post_stocktake`
def post_stocktake(stocktake, user=None, uncounted_as_zero=False):  # الأسطر `null` تُستثنى افتراضاً (لقطة رصيدٍ للتدقيق بلا حركة)، أو تُعتبر صفراً بالعلم (ق٢)
def _next_stocktake_number(tenant_id):  # رقم الجرد من دفتر `stocktake` في `TenantBook`، مع زرعٍ متواصلٍ من أعلى رقمٍ قائم عند غياب الدفتر
def stocktake_count_scope_category_ids(categories):  # K3 — نطاق رابط العدّ: `None` = الجرد كلّه، وقيمةٌ معطوبة ⇒ مجموعة فارغة (فشلٌ آمن)
def stocktake_line_in_count_scope(line, category_ids) -> bool:  # التصنيف **المباشر** للمنتج وحده يدخل النطاق — لا أحفاد ضمنياً
```
```python
# inventory/serials.py — الأرقام التسلسلية (نيّة على البند ← حالة في ProductSerial)
SERIAL_MODE_OFF = 'off'; SERIAL_MODE_OPTIONAL = 'optional'; SERIAL_MODE_REQUIRED = 'required'  # (23-25)
def product_tracks_serials(product) -> bool:  # (41)
def normalize_serials(raw, *, label: str = '') -> list[str]:  # تنظيف + منع التكرار (50)
def generate_serial_range(start: str, count) -> list[str]:  # يحفظ البادئة وخانات الصفر (93)
def purchase_serial_mode(tenant_id) -> str:  # من logistics.PurchaseSettings (148)
def sales_serial_mode(tenant_id) -> str:  # من sales.SalesSettings.serial_entry_mode (160)
def effective_serial_mode(tenant_id, product, side: str, *, requirement_map=None) -> str:  # #233: النمط الفعّال لبندٍ واحد — بيعٌ يُفرَض `required` إن سمّاه `core.hooks.serial_requirements`، وشراءٌ يُفرَض `optional` على الأقل (لا `required` إلا بنمط الشركة). كل قرار نمطٍ في هذا الملف يمرّ من هنا لا من `purchase_serial_mode`/`sales_serial_mode` مباشرة
def strip_serials_when_off(rows, tenant_id, side: str) -> None:  # #233: يفرّغ `serials` على بندٍ نمطه الفعّال `off` — لكل بند حسابه لا نمط الشركة وحده؛ يستدعيه `sales.serializers`/`logistics.serializers.invoices` قبل الحفظ
def assert_purchase_serials_declared(invoice) -> None:  # حارس «إجباري» قبل ترحيل الشراء (176)
def assert_sales_return_serials_declared(return_invoice, lines) -> None:  # مرآتها على المرجع — «إجباري» يُسمّي الوحدة المرتجعة قبل الترحيل (#222)
def apply_purchase_serials(*, tenant, rows, reactivate_returned: bool = False) -> int:  # الصفوف (item, qty, warehouse, receipt_line)؛ الاستلام يُنشئ الوحدات in_stock مع مستودعها ويربطها بـ received_by_receipt_line؛ يُحسب «المستلَم مسبقاً» دون returned_supplier فيُعاد طلب الرقم المرتجع، ونقص «إجباري» يُرفض قبل أي تخطٍّ؛ يرفض returned_supplier افتراضياً إلا مع reactivate_returned=True، وإعادة التفعيل تُبقي returned_by_grr_line (الحالة وحدها تحدّد «مرتجع الآن»: status == returned_supplier)
def return_goods_serials(*, tenant_id, lines) -> int:  # PRET-M2: ترحيل مرتجع الإرسالية يقبل السيريل الصريح بغضّ النظر عن مستودعه المسجّل، وتلقائياً يختار (وحدات إرسالية السطر ← بلا رابط ← إرسالياتٍ أخرى، ثم مستودع السطر ← NULL ← غيره، الأحدث أولاً)، ويضبط warehouse على مستودع السطر وstatus=returned_supplier
def restock_goods_return_serials(*, tenant_id, lines) -> int:  # PRET-M2: إلغاء مرتجع الإرسالية يعيد فقط الوحدات المرتبطة بـ returned_by_grr_line إلى in_stock
def register_existing_serials(*, tenant_id, product, serials) -> int:  # ترقيم مخزون قائم، سقفه الرصيد (228)
def unnumbered_serial_balance(tenant_id, product) -> int:  # #233: رصيد المنتج غير المرقَّم الآن — للعرض (معاينة سياسة كفالة) لا حارساً وقت الحفظ
def release_purchase_serials(*, tenant_id, quantities_by_item, document_label='', action_label='التراجع عن', restore_reactivated: bool = True, receipt_line_ids=None, exclude_returned_supplier: bool = False) -> int:  # يمنع لكل حالة غير in_stock لا `sold` وحدها (#223)، و`returned_supplier` يُستثنى بـ`exclude_returned_supplier=True` (لا يُختار فلا يحجب ولا يُحذف)؛ مع receipt_line_ids تُختار أولاً وحدات هذه الإرسالية (received_by_receipt_line) ثم غير المربوطة التي ما زالت in_stock للباقي، ثم إن بقي نقص غير المربوطة بأي حالةٍ أخرى عدا ما يحبسه مرتجع إرسالية (returned_by_grr_line) فيسمّيها الحارس ويرفض، وما بقي بعدها نقصٌ مشروع (رقمٌ اختياري) يُسجَّل تحذيراً `release_purchase_serials shortfall` ولا يمنع (للبند الذي له وحداتٌ مرقّمة فقط؛ البند بلا أي وحدة لا يُسجّل)
def consume_sales_serials(invoice, lines) -> int:  # ترحيل البيع: المختار صريحاً ثم FIFO للباقي — يستعلم in_stock وحدها فلن يخصّص وحدة `issued` أبداً؛ رصيد ما قبل حركة هذا البيع محسوبٌ صراحةً (`_pre_sale_on_hand`، #233-r1) (507)
def release_sales_serials(invoice) -> int:  # إلغاء ترحيل البيع: عودة in_stock مع تفريغ الرابط (596)
def assert_issue_serials_declared(tenant_id, parts) -> None:  # #223: مرآة assert_sales_serials_declared لصرفٍ خارج البيع (بند مستندٍ في app آخر) — «إجباري» يُرفض قبل أي كتابة
def issue_serials(tenant_id, parts) -> int:  # #223: يستهلك وحدات صرفٍ خارج البيع — الوحدة تصير `STATUS_ISSUED` لا `STATUS_SOLD`
def unissue_serials(tenant_id, parts) -> int:  # #223: يعيد وحدات صرفٍ خارج البيع إلى in_stock — مرآة release_sales_serials
def restore_returned_sales_serials(return_invoice, lines) -> int:  # مرجع البيع يُعيد ما سمّاه `line.serials` (أو FIFO احتياطاً تحت optional) ويسجّل return_line (#222)
def revert_returned_sales_serials(return_invoice) -> int:  # إلغاء ترحيل المرجع: وحداته «مُباعة» على بيعها الأصلي، أو رفضٌ إن تحرّكت
def product_serials(*, tenant_id, product_id, status=None, sales_invoice=None, limit=500) -> list[dict]:  # `status` أو وحدات فاتورة بيعٍ بعينها `sold` (#222 مراجعة) (904)
def search_serials(*, tenant_id, q='', status=None, product_id=None, limit=100) -> list[dict]:  # (712)
def generate_product_barcode(tenant_id, *, attempts: int = 40) -> str:  # EAN-13 (747)
```

## أهم الـAPI endpoints
كلها تحت البادئة `/api/inventory/` (`core/urls.py`)، عدا `/api/lookup/products/` (أسفله).

| Method | المسار | الـview |
|---|---|---|
| GET/POST/PUT/PATCH/DELETE | `products/` | `ProductViewSet` (`views.py`). **القائمة (`list`) تُخفي المنتج المعطَّل افتراضياً** (T2): `?status=active\|inactive\|all` و`?include_inactive=1\|true` (= `all`)؛ قيمةٌ مجهولة تسقط إلى `active` لا إلى `all`. الفلتر على `list` وحده (عادياً أو `view=lookup` أو `/api/lookup/products/`) — `retrieve` وسائر الإجراءات بلا فلتر حالة، فكرت المعطَّل وسجلّه وبطاقته تُفتح. **`DELETE`** على منتجٍ واحدٍ يشترط `inventory.item.manage` — أما `POST` (الإنشاء) و`PUT`/`PATCH` (التعديل) فباقية على قاعدة الأدوار العامة (البائع يعدّل من الفاتورة؛ قرار المالك 2026-10-21) |
| GET | `/api/lookup/products/` (خارج `/api/inventory/`، مركَّبة في `core/urls.py`) | `ProductLookupViewSet` (`views.py`) — ISSUE #88: فرعٌ من `ProductViewSet` يفرض عقد `?view=lookup` دائماً (`_is_lookup`)، بلا نسخة ثانية من الفلاتر أو السيريالايزر. يخدم منتقي المستندات كلَّه (`listPickerProducts`، `frontend_v2/services/inventoryApi.ts`) — بادئةٌ مستقلة كي لا يبتلعها قناع قالب `accounting_firm`/`client_book` (`TemplateSurfacePermission` يفحص بادئة المسار لا معاملات الاستعلام)، وإلا استحال على تلك القوالب اختيار بنودها الخدمية (#78) من شاشة الفاتورة. `GET` وحده — لا كتابة على هذه النقطة. العزل والصلاحية موروثان من `ProductViewSet` كأي نقطة أخرى (تصفية `tenant` + `DEFAULT_PERMISSION_CLASSES`) |
| GET | `products/{id}/profile/` · `products/{id}/stock-ledger/` · `products/{id}/cost-breakdown/` | (405) · (411) · (433) |
| GET/**PUT** | `products/{id}/storage-locations/` | **TASK-2a**: مواقع تخزين المنتج في المخازن — `ProductViewSet` (`storage_locations`). `GET` قائمةٌ مرتّبة باسم المخزن ثم id، كلُّ صفٍّ `{id, warehouse, warehouse_name, kind, column, row, code, label}`؛ و`PUT` جسمُه **قائمة** `[{warehouse, kind, column?, row?, code?}]` **تستبدل** كلَّ مواقع المنتج داخل `transaction.atomic()` (الباقي يُحدَّث في مكانه بلا تغيير معرّفه، والغائب يُحذف، و`[]` يمسح الكلّ) ويردّ 200 بالقائمة الجديدة بشكل `GET`. كلُّ 400 **قبل أيّ كتابة**: جسمٌ ليس قائمة، أكثر من 200 موقع، `warehouse` بـ`TenantScopedPrimaryKeyRelatedField` (مخزن شركةٍ أخرى ⇒ غير موجود)، مخزنٌ مكرَّرٌ في القائمة (والرسالة تسمّيه)، `grid` بلا `column` و`row` غير فارغين بعد القصّ، و`code` بلا رمزٍ غير فارغ. ويُفرَّغ الحقلُ الذي لا يخصّ النوع (`grid` ⇒ `code=''`، و`code` ⇒ `column`/`row` فارغان). الصلاحية **قاعدة تعديل المنتج** لا `inventory.item.manage` (قرار المالك 2026-10-21): «مستعرض» يقرأ ولا يكتب (403)، والمنتج يُجلَب بـ`get_object` فيُردّ منتجُ شركةٍ أخرى 404. لا حركةَ مخزونٍ ولا قيد ولا `record_stock_movement` — موقعٌ إرشاديٌّ وحده |
| GET | `products/{id}/stock-movements/` · `products/{id}/invoices/` | (398) · (426) |
| GET | `products/{id}/serials/` · POST `products/{id}/serials/register/` | (559) · (570) |
| **POST** | `products/bulk-set-group/` | تعيين «النوع» (`variant_group`) و/أو البراند على منتجاتٍ محدَّدة دفعةً واحدة — `ProductViewSet` (`bulk_set_group`). الحقل الغائب من الجسم لا يُمَسّ، والفارغ يُمحى. يشترط `inventory.item.manage` |
| **POST** | `products/bulk-set-category/` | **C3**: نقل منتجاتٍ محدَّدة إلى تصنيف — `{product_ids: [...], category: id\|null}` — `ProductViewSet` (`bulk_set_category`). يشترط `inventory.item.manage` وليس في `read_only_post_actions`. `category` حقلُ **منتجٍ** (عائلة) لا حقلُ براند: الكتابة على صفّ البراند ثم `sync_family_from_product` تنزل على كل براندات المنتج — **لا كتابة مباشرةً على `ProductFamily`** من الـview. تصنيف شركةٍ أخرى ⇒ 400 قبل أيّ كتابة (ولا شيء يُكتب على أيّ 400)، ومعرّف منتجٍ من شركةٍ أخرى **يُتجاهل** ويُعاد في `skipped`، والمنتج الذي تصنيفه هو الهدف أصلاً لا يُعدّ منقولاً. الردّ `{moved, brands_moved, skipped}`: `moved` ما طُلب وتغيّر فعلاً، و`brands_moved` **عدد صفوف البراندات التي تغيّر تصنيفها فعلاً** — فرقُ عدد الصفوف المخالفة للهدف في نطاق (المطلوب ∪ عائلاته) قبل الكتابة وبعدها داخل المعاملة نفسها، فالعائلة المتناقضة (مرآتها على الهدف وصفوفها على غيره) لا تُحصي إخوةً لم يتحرّكوا؛ و`skipped` غير الموجود لهذه الشركة. القائمة مسقوفةٌ بـ**1000 معرّف** (`{"error": "الحدّ الأقصى 1000 منتج في الطلب الواحد"}` قبل أيّ استعلام)، و`category: null` يمحو التصنيف. أشكالُ الـ400: كلُّها `{"error": "…"}` عدا «تصنيفٌ غير موجود لهذه الشركة» فـ`{"category": ["…"]}` — شكلُ حقل DRF نفسه في `_validate_category_tenant`، و`handle` في `inventoryApi` يعرض الرسالتين (عبر `humanizeDrfError`) |
| **POST** | `products/{id}/set-active/` | (T2) `{"is_active": bool}` ⇒ المنتج مُسلسَلاً — `ProductViewSet` (`set_active`). علامةٌ على الكتالوج فقط: لا حركة مخزون ولا قيد، محروسٌ بـ`inventory.item.manage`. التعطيل بوجود رصيد **مسموح** (قرار المالك)؛ `get_object` لا يفلتر بالحالة فيُعاد تفعيل المعطَّل. يُسجَّل في `ActivityLog` وفي `logger` (شركة · معرّفات · مستخدم · الحالة) ويُبطل كاش المتجر كأي POST |
| **POST** | `products/bulk-set-active/` | (T2) `{"ids": [...], "is_active": bool}` ⇒ `{"updated": n}` — `ProductViewSet` (`bulk_set_active`). معرّفات شركةٍ أخرى **تُتجاهل بصمت** كـ`bulk-set-group` (الفلتر بالشركة في الاستعلام) و`updated` عدد ما طابق فعلاً. المحدِّد في **جسم** الطلب. محروسٌ بـ`inventory.item.manage` كـ`set-active` |
| GET | `products/{id}/deactivation-impact/` | (T2) `{quantity_on_hand, draft_documents_count, draft_documents[≤20]}` — `ProductViewSet` (`deactivation_impact`) عبر `services.product_deactivation_impact` ← `services.draft_documents_holding` (المصدر نفسه لأثر إيقاف الطرف في `partners/views.py`). تُغذّي تحذير الواجهة قبل التعطيل. «مسوّدة» = غير مرحَّلة ومفتوحة: فواتير بيع/شراء، عروض أسعار وطلبيات بيع/شراء، عروض الموردين وطلباتها (RFQ)، تحويلات المستودعات والجرد. الأحدث أولاً والعدد إجماليٌّ حقيقي. قراءةٌ بلا أثر |
| **POST** | `products/apply-replenishment/` | تثبيت الحدّين المقترَحين على منتجاتٍ محدَّدة — `ProductViewSet` (`apply_replenishment`). كتابةٌ حقيقية: تشترط `inventory.item.manage` وليست في `read_only_post_actions`، والمحدِّد في **جسم** الطلب |
| **POST** | `products/add-brand/` | (task21) يضيف براندًا إلى منتجٍ قائم (`{family_id | product_id, brand, sku?}`) — `ProductViewSet` (`add_brand`)، عبر `services.add_brand_to_family`. `product_id` لمنتجٍ بلا أب (أغلبُ الكتالوج القديم) يتبنّى له أباً (`adopt_family_for_product`) **داخل معاملة الإضافة نفسِها** — فشلُ الإضافة لا يترك أباً. الكتابة على جانب البراند عمداً — لا على `product-families/` القرائي. يشترط `inventory.item.manage` |
| **POST** | `products/merge/` | (task24) ضمٌّ جماعي: `{target_product_id, product_ids: [...], brands?: {id: اسم}}` — `ProductViewSet` (`merge`)، عبر `services.merge_products`. المحدِّد في **جسم** الطلب (≥1500 معرّف)؛ يشترط `inventory.item.manage`؛ يطبّع اسم كل براندٍ مُضموم على اسم الهدف ويرفض اختلاف الوحدة أو التتبّع التسلسلي فقط — بلا حركة مخزون ولا قيد. `brands` يقبل مفتاح الهدف نفسه (دلتا ٢) — لا الإخوة المنقولين وحدهم |
| **POST** | `products/merge-undo/` | (task24) `{merge_id}` — `ProductViewSet` (`merge_undo`)، عبر `services.undo_product_merge`. يعيد كل براندٍ لأبيه واسمه وبراندِه كما كانوا حرفياً؛ سجلٌّ متراجَعٌ عنه لا يُقبل ثانيةً |
| GET | `product-families/check-name/?name=` | (task21) اقتراح «هذا موجود» — مطابقةٌ مطبَّعة لا حرفية (`services.find_by_normalized_name`)، اقتراحٌ لا منع. الردّ `{id, family_id, product_id, name_ar, name_en}`: أبٌ يطابق ⇒ `family_id` (و`id` نفسُه)؛ وإلّا منتجٌ **بلا أب** يطابق ⇒ `product_id` و`id` فارغ — كان يبحث في الآباء وحدها فلا يرى 1760 منتجاً قديماً. مجموعةٌ صريحة `brands__isnull=False` لا `get_queryset()` (تلك `select_related`، وهذه تستدعي `find_by_normalized_name` التي تستعمل `only` — جانغو يرفض الجمع)؛ الحجب نفسه: أبٌ يتيمٌ من ضمٍّ (task24) لا يُقترَح أبداً |
| POST | `products/generate_barcode/` · `products/generate_serials/` | (522) · (541) |
| GET | `products/groups/` · `products/brands/` | (468) · (460) |
| GET/**POST** | `products/group-profile/` · `products/group-ledger/` · `products/group-invoices/` | الكرت المجمّع — المحدِّد في **جسم** الطلب |
| GET | `serials/` | `ProductSerialViewSet` (598) |
| GET/POST/DELETE | `supplier-products/?product=&supplier=&sku=` | `SupplierProductViewSet` |
| GET/POST | `stock-movements/` · GET `stock-movements/summary/` | `inventory/views.py` (`StockMovementViewSet`) · (`StockMovementViewSet.summary`) — نقطة الإنشاء اليدوية تقبل `reference_type` بقيمة `MANUAL` فقط (`inventory/models.py` (`StockMovement.MANUAL_REFERENCE_TYPES`)) |
| GET | `warehouses/` · `warehouses/{id}/stock/` | `WarehouseViewSet` (615) · (662) |
| POST | `warehouse-transfers/{id}/post/` · `warehouse-transfers/{id}/unpost/` | `WarehouseTransferViewSet` (`post_doc`) · (`unpost_doc`) — يشترطان `inventory.doc.post` · `inventory.doc.unpost`. `DELETE` على تحويلٍ مرحَّل يُرفض بـ400 (`POSTED_DOC_WARNING`)؛ ومنتجات البنود والمستودعان حقولُ `TenantScopedPrimaryKeyRelatedField` فـpk شركةٍ أخرى يُرفض 400 |
| GET/POST/PUT/PATCH/DELETE | `stocktakes/` · `stocktakes/{id}/` | `StocktakeViewSet` (`views.py`). **K1**: الإنشاء إمّا `scope` (الخادم يولّد البنود) أو `lines` (يدوي — وقد تكون فارغة = «يدوي (فارغ)»)، ولا الاثنان معاً؛ `scope` في التعديل: مطابقٌ للمخزَّن يُقبل ويُهمَل والمختلف 400. التعديل upsert مفتاحه `product`: البند الذي تغيّرت كميته يُختم بـ`counted_by_name`/`counted_at`، والذي لم يتغيّر يبقى بخاتمه، وما لم يُرسَل يبقى ما دام `replace_lines` غائباً (`true` يحذفه)، و`counted_quantity` إلزاميٌّ في كل بندٍ مُرسَل (`null` تمسح). القائمة ملخّصٌ بلا `lines` مع `line_count`/`counted_count` مُرمَّزين في `get_queryset`، والبطاقة/الإنشاء/التعديل تحمل `ETag` ويقبل التعديل `If-Match` (412 `stale_document`)، وتعديلُ المسودّة يقفل صفّ الجرد ويعيد فحص `is_posted` عليه. |
| POST | `stocktakes/{id}/post/` | `StocktakeViewSet` (`post_doc`) — يشترط `inventory.doc.post` (دورا `staff` و`sales` يكتبان المسودّة ويعدّلانها ولا يرحّلانها: 403). الجسم اختياري `{"uncounted_as_zero": bool}` — `true` يعتبر الأسطر غير المعدودة صفراً ويختمها باسم المستخدم؛ غيابه يستثنيها بلا حركة ولا أثرٍ في القيد. كل الأسطر `null` بلا العلم ⇒ 400 قبل أي كتابة. جسمٌ غير Boolean ⇒ 400 `{"error": …}`. `DELETE` على جردٍ مرحَّل يُرفض بـ400 (الحذف كان يُسقط البنود ويُبقي الحركات والقيد)، والمسودّة تُحذف 204. المنتج والمستودع حقلا `TenantScopedPrimaryKeyRelatedField`. بندان لمنتجٍ واحد يُرفضان في `StocktakeSerializer` (`validate_lines`) وفي `post_stocktake` (صفوفٌ قديمة) — الرصيد يُقرأ مرة واحدة فكان المخزون يُسوّى مرتين |
| GET | `stocktakes/scope-counts/` | **K2**: عدّادات «ما سنجرده» قبل إنشاء الجرد — `StocktakeViewSet` (`scope_counts`) ← `services.stocktake_scope_counts`. الردّ `{"categories": {"<id>": n}, "uncategorized": n, "all": n}` لمنتجات كل تصنيفٍ **المباشرة**، بلا خدمات، ونشطة إلا بـ`include_inactive=true` (غيابه `false`، وأي قيمةٍ أخرى ⇒ 400 عربي). القراءة تمرّ بـ`services._stocktake_scope_products` نفسِها التي تبني البنود، و`create_stocktake_from_scope` يستعملها، فلا يختلف العدّاد عن عدد البنود المولَّدة. استعلامٌ تجميعيٌّ واحد (`values('category_id').annotate(Count('id'))`) بعد فحص الشركة |
| GET | `stocktakes/scope-products/` | **ST-1**: المنتجات المباشرة لتصنيفٍ واحد — لاختيار منتجاتٍ صريحة في نطاق الجرد — `StocktakeViewSet` (`scope_products`) ← `services._stocktake_scope_products`. المعاملان `category` و`include_inactive`؛ `category=none` تعني «بلا تصنيف» (`category__isnull=True`) وغيابُها 400 لا «الكلّ». الردّ قائمةٌ **بلا ترقيم**، كل صفٍّ `{id, name, sku, is_active}` حرفاً (`name` من `services.product_display_name`) بلا عمود كلفةٍ أو سعر — و`.only()` يسمّي كل حقلٍ يُقرأ لأن المؤجَّل يُقرأ باستعلامٍ لكل صفّ — مرتّبة `name_ar` ثم `id`. غياب `category` أو قيمةٌ ليست عدداً صحيحاً ⇒ 400 `{"category": ["معرّف التصنيف يجب أن يكون عدداً صحيحاً أو none"]}`، وتصنيف شركةٍ أخرى ⇒ 400 `{"category": ["تصنيف غير موجود لهذه الشركة"]}`، و`include_inactive` غير الصالح برسالة `scope-counts` نفسها — مساعدٌ واحد (`_scope_include_inactive`) يتقاسمانه. الدلالة مباشرة كالتوليد (قرار ٣): لا منتجَ ابنٍ ولا خدمة، والمعطَّل بالعلم وحده |
| GET/POST | `stocktakes/{id}/count-links/` | **K3**: روابط عدّ الموظفين — `StocktakeViewSet` (`count_links`). `POST {counter_name, days ∈ {1,3,7}, categories?: [ids] \| null}` ⇒ 201 بصفّ القائمة نفسه من `_count_link_row` `{id, token, url_path, counter_name, categories, status, expires_at, finished_at, progress, created_at}` (الاسم إلزاميٌّ مطبَّع ≤80، والافتراضي 3 أيام، و`categories` تصنيفاتٌ **للشركة ولها بندٌ في هذا الجرد** وإلا 400، و`[]` ⇒ 400، و`null` ⇒ الجرد كلّه)؛ و`GET` قائمةٌ بالحالة (`revoked` ← `expired` ← `finished` ← `active` بأولويةٍ تفصل الميّت عن المكتمل) والتقدّم `{lines, counted}` **على نطاق الرابط نفسه**. جردٌ مُرحَّل ⇒ 400. الصلاحية شرطُ `PATCH` نفسه (غير «مستعرض»)، وقراءةُ القائمة ترفض «مستعرض» 403 لأن الصفّ يحمل توكناً حيّاً يكتب |
| POST | `stocktakes/{id}/count-links/{link_id}/revoke/` | **K3**: `revoke_share` فوراً (الصفّ يبقى أثراً) — والجرد/الرابط محصوران بالشركة (رابط شركةٍ أخرى ⇒ 404) |
| GET/POST/PUT/PATCH/DELETE | `categories/` · `uom/` | `CategoryViewSet` · `UnitOfMeasureViewSet` (`views.py`). كتابةُ التصنيفات (إنشاء/تعديل/إعادة ربط/حذف) تشترط `inventory.item.manage` — القراءة لكلّ عضوٍ كما هي. `uom/` قراءةٌ فقط |
| GET | `product-families/` | `ProductFamilyViewSet` (task20) — «المنتج» الأب، **قراءةٌ فقط عمداً**: يُنشأ حصراً مع براندِه الضمنيّ عبر `products/` (`create_product_with_family`) فلا يوجد «منتج بلا براندات»، والكتابة عليه مباشرةً تفتح اتجاه كتابةٍ ثانياً يترك القرّاء الحاليين (وكلّهم يقرأ من صفّ البراند) على قيمةٍ قديمة. `get_queryset` (task24) يستثني الأب اليتيم (فقد كل برانداته بالضمّ، `brands__isnull=False`) — باقٍ في القاعدة للتراجع، محجوبٌ عن كل قراءة. ويقبل `?search=` على الاسمين (`name_ar`/`name_en`، `SearchFilter`) — بحثُ منتقي «المنتج» في فلاتر التقارير داخل الخادم لا بتنزيل الكتالوج، ومقيَّدٌ بالشركة عبر `get_queryset` |

### نقل المنتج بين التصنيفات من الشجرة والجدول (C3)
`InvoiceCategoryTree` يحمل خاصية `allowCatalogEdit` — شاشة المنتجات وحدها تمرّرها (ومعها
`onCatalogChanged` لإعادة جلب الصفوف بعد النقل)، فتظهر «نقل إلى تصنيف…» في قائمة المنتج
و«نقل تحت…» في قائمة التصنيف **بصلاحية `inventory.item.manage` وحدها**. لا تظهر على
صفّ «بدون تصنيف» ولا على قائمة الفراغ (كلتاهما `kind: 'empty'`)، وشاشات الفواتير ومنتقي
التصنيف لا تمرّر الخاصية فلا تتغيّر قوائمها. النافذة `CategoryMoveModal` واحدةٌ للحالتين
(منتقي `CategoryTreeSelect` بوضع `single`). وفيها **«بدون تصنيف» قرارٌ
صريح**: خانةُ «إزالة التصنيف (بدون تصنيف)» تحت المنتقي تُعطّل المنتقي وتجعل الهدف `null` —
وإفراغُ المنتقي وحده ليس اختياراً، فلا يُفعَّل «نقل» إلا بخانةٍ مؤشَّرة أو بتصنيفٍ يختلف عن
الحالي (تُخفى الخانة لمنتجٍ بلا تصنيف، وتُعرض لمجموعةٍ مختلطةٍ من الجدول حيث `initialValue`
غائب لأن بين المحدَّد ما له تصنيف). وفي حالة التصنيف يبقى الإفراغ هو اختيار «تصنيف رئيسي
(بلا أب)» كما كان، ويُفعَّل «نقل» متى اختلف عن الأب الحالي، ويُقال ذلك سطراً تحت المنتقي.
وفي إعادة الربط تُصفّى الخيارات بـ`eligibleParents` (العقدة وأحفادها خارج القائمة)، وفي نقل
منتجٍ له أكثر من براند يظهر تحذير «ينتقل المنتج كلّه ببراندَاته الـN — التصنيف للمنتج لا
لهذا البراند وحده» (N بـ`formatNumber`). إعادة الربط تمرّ بالـ`PATCH` القائم
`categories/{id}/ {parent}` ولا نقطةَ ثانية له. وEsc داخل المنتقي تُغلق قائمته وحدها **ما
دامت مفتوحة**: الحقل يستهلكها بـ`preventDefault` حينها فقط، وكذلك البحث وصفوف الشجرة
ونموذج الإنشاء، والنافذة تتجاهل `defaultPrevented`؛ فإن كانت القائمة مغلقة **لم يُستهلك
الحدث**، فيصل إلى مستمع `document` في النافذة وEsc الثانية تُغلقها. وفي جدول المنتجات:
وضع التحديد صار «تحديد منتجات»، وبجانب «ضمّ المحدَّد (n)» زرُّ «نقل المحدَّد إلى تصنيف… (n)»
(بصلاحية الإدارة، ومعرّفٌ واحد على الأقل)، وبعد النجاح يُفرَّغ التحديد ويُعرض شريط
«نُقل N منتجاً» مع «(ومعه M براند)» حين تحرّك إخوة، أو «لا تغيير — المنتجات المحدَّدة في هذا
التصنيف أصلاً» حين `moved` صفر، ويُلحَق به «· تُجوهل K غير موجود» إن سقط معرّفٌ من الطلب.
لا سحب وإفلات — القائمة اليمنى وحدها. وفي **نقل المنتجات وحده** تمرّر النافذة `allowCreate`
إلى المنتقي، فيظهر آخرَ خيارات نتيجة البحث «أضف «X»»: تصنيفٌ **رئيسي** (`parent: null`) يُنشأ
بالاسم المقصوص عبر نقطة `categories/` القائمة نفسها (لا نداءَ ثانياً للإنشاء: `submitCreate`
القديم وخيارُ البحث يمرّان من `createCategory` واحدة)، ويُختار فوراً هدفاً — تُغلق لوحة
المنتقي وحدها وتبقى النافذة على «نقل» ليؤكّد المستخدم، ويُعاد جلب تصنيفات الشجرة بعد النقل
(`loadCats` في فرع المنتجات، و`reload()` في شاشة المنتجات يجلبها أصلاً) فيظهر التصنيف
الجديد بلا إعادة تحميل الصفحة. ولا يظهر الخيار حين يوجد في القائمة **كلّها** تصنيفٌ اسمُه
المطبَّع (آخر مقطع) هو الاستعلام المطبَّع حرفاً — «اطارات» اسمٌ موجود إن كان «إطارات» — ولا
لدورٍ بلا `inventory.item.manage`؛ وبلا نتيجةٍ إطلاقاً يكون هو الخيار الوحيد بدل «لا تطابق»،
وأثناء الإنشاء يُعطَّل بنصّ «جارٍ الإضافة…» فلا إرسالَ مزدوج، وخطأُ الخادم يُعرض داخل اللوحة
والاستعلام كما هو (بلا إغلاقها). و«نقل تحت…» لا إنشاءَ من داخله. وبحثُ المنتقي — وكل مستهلكي
`searchCategories` ومنهم بحث الوضع `multi` — يطابق **بداية أيّ كلمةٍ في أيّ مقطع** من المسار
لا «يحوي» في أيّ موضع («ش» تصيب «شواحن» و«قطع شاحنات» ولا تصيب «مشاحن»، و«شاحن» تجد
«إطارات ‹ شاحنات ‹ ثقيلة»)، والاستعلام يُقارن **كاملاً بمسافته** بكلّ موضع بداية كلمة —
«قطع غيار» تصيب «قطع غيار» و«زيت قطع غيار» ولا تصيبها «طع غيار» — بتطبيعٍ عربي على الطرفين
لفظاً واحداً في `normalizeArabic` (همزاتٌ وألفٌ مقصورة وتاءٌ مربوطة وتشكيلٌ وتطويل، والمسافات
تُقصّ وتُوحَّد إلى واحدة، والنصّ المعروض يبقى الأصل). والترتيب
بالرتب: اسمُ التصنيف نفسه يبدأ بالاستعلام، فالاستعلامُ يبدأ عند كلمةٍ غير أولى فيه، فمقطعٌ
أعلى في المسار — وبالمسار (`localeCompare(…, 'ar')`) داخل كل رتبة كما كان. والاسمُ
المُنشأ من «أضف» مقصوصٌ بمسافاتٍ موحَّدةٍ وبأحرفه الأصلية، ولخطئه حالةٌ مستقلة (`addError`)
عن خطأ نموذج التذييل فلا تظهر رسالةٌ واحدة في موضعين.

### الجرد من نطاق تصنيفات (K1)
`POST stocktakes/` يقبل `scope` بدل `lines`، فيولّد الخادم بنداً لكل منتجٍ مطابق —
نهاية تنزيل الكتالوج كاملاً في العميل. شكل النطاق:
`{"all": bool, "categories": [int], "products": [int], "uncategorized": bool, "include_inactive": bool}`؛
كل مفتاحٍ اختياري وافتراضه `false`/`[]`، و`all` امتدادٌ لخيار «كل المنتجات» في الشاشة
حتى لا يرسل العميل كل معرّفات التصنيفات. **الدلالة صريحة لا ضمنية** (قرار ٣): التصنيف
المختار يعني منتجاته المباشرة وحدها؛ منتجٌ في تصنيفٍ ابنٍ غير مختار **لا يدخل**.
`uncategorized` يضيف منتجات بلا تصنيف. و`products` (ST-1) منتجاتٌ **صريحة** تُقرأ
اتحاداً مع التصنيفات و«بدون تصنيف»: يضيفها العميل واحداً واحداً من
`stocktakes/scope-products/`، فمنتجُ تصنيفٍ ابنٍ غير مختار يدخل بها وحدها. والمنتج
الذي يغطّيه اختيارٌ آخر — تصنيفه في `categories`، أو بلا تصنيفٍ مع `uncategorized` —
**يُسقَط لا يُرفض**، و`all` يُسقط `products` كاملة؛ فالمفتاح يُخزَّن **فقط إن بقي غير
فارغ**. الخدمات تُستبعد دائماً (`Product.is_service`)، والمعطَّلة تُستبعد إلا
بـ`include_inactive`. النطاق يُخزَّن معيارياً على الجرد (`categories`/`products`
مرتّبة، والأعلام الثلاثة + `categories` كلها، و`products` حين يبقى له معنى) في
`Stocktake.scope`، و`null` لجردٍ يدوي.

**الرفض (400 على حقل `scope`):** نطاقٌ ليس كائناً، مفتاحٌ مجهول، علمٌ ليس `bool` حصراً
(`1` و`"true"` مرفوضان — قبولهما يفتح نطاقاً بلا قصد)، `categories` ليست قائمة أو تحوي
غير عددٍ صحيح، أكثر من 2000 تصنيف، تصنيفٌ ليس لهذه الشركة (الرسالة تسمّي المعرّفات
المرفوضة: «تصنيفات غير موجودة لهذه الشركة: 12، 40»)؛ وكذلك `products`: ليست قائمة
(«قائمة المنتجات في نطاق الجرد غير صالحة») أو تحوي غير عددٍ صحيح («معرّفات المنتجات
يجب أن تكون أعداداً صحيحة»)، أكثر من 5000 منتج («الحد الأقصى 5000 منتج في الجرد
الواحد»)، منتجٌ ليس لهذه الشركة («منتجات غير موجودة لهذه الشركة: 12، 40»)، ومنتجٌ
خدمةٌ أو غير فعّال بلا `include_inactive` («منتجات لا تدخل هذا الجرد (خدمة أو غير
فعّال): 7» — والخدمة لا تدخل أبداً). والوجودُ والأهلية **قبل** الإسقاط: المكرَّر
يُسقَط وحدَه، وغيرُ الصالح يُرفض ولو كان مكرَّراً. والتحقّق كلّه قبل أي إنشاء فيُحفظ
العزل، ويقرأ معرّفات المنتجات المطلوبة باستعلامٍ واحد (`pk`/`category_id`/`is_service`/
`is_active`). وشرطُ الفراغ يضمّ `products` (لا جردَ بلا أيّ اختيار). نطاقٌ بلا اختيار
⇒ «اختر تصنيفاً واحداً على الأقل»، وصفر منتجات ⇒ «لا منتجات في هذا الاختيار».
`scope` و`lines` معاً ⇒ 400.

**البنود تولَّد بـ`counted_quantity = null`** (لم تُعدّ) داخل معاملةٍ واحدة عبر
`bulk_create`، ولا رقم للجرد هنا — `post_stocktake` يرقّمه عند الترحيل كما كان.
والشرط اتحادٌ واحد `Q(category_id__in=…) | Q(pk__in=products)` (و`| Q(category__isnull=True)`
مع «بدون تصنيف») فوق `_stocktake_scope_products` نفسها — مصدرٌ واحد لقاعدة الأهلية
بين التوليد والعدّادات والنقطة، فلا يبلغ المرء من الشاشة منتجاً لا يقبله الخادم.
والتحقّق من النطاق وقراءة المنتجات المطابقة يجريان **داخل المعاملة نفسها** التي
تكتب: قائمةٌ مقروءة قبلها تُقرأ على لقطةٍ تسبق الإنشاء.

**التعديل upsert لا استبدال (D4).** الحذف وإعادة الإنشاء كانا سيمحوان `counted_by_name`
و`counted_at` اللذين كتبهما موظف رابط العدّ بصمت. الآن: البند الذي تغيّرت كميته يُحدَّث
ويُختم باسم المستخدم الحالي ووقته، والبند الذي أُرسل بلا تغييرٍ لا يُمَسّ، والبند غير
المُرسَل يبقى — ويُحذف فقط بـ`replace_lines: true`. و`counted_quantity` **إلزاميٌّ في
كل بندٍ مُرسَل** (`null` صريحة تمسح الخاتمين، والغياب 400 حتى في `PATCH` — وإلا قُرئ
«امسح العدّ» ومحا خاتمَ من عدّه بصمت). `scope` في التعديل: تُقارَن القيمة بالمخزَّن
**بالشكل المعياري** لا خاماً — `services.stocktake_scope_signature` (دالةٌ صرفة بلا
استعلام) تُرتّب `categories`/`products`، وتملأ المفاتيح الخمسة افتراضاتها
(`all`/`uncategorized`/`include_inactive` = `false`، و`categories`/`products` = `[]`)،
وتبقي المفاتيح المجهولة فلا يُساوي نطاقٌ بمفتاحٍ زائد نطاقاً بلا المفتاح. فالصدى المكافئ (ترتيبُ تصنيفاتٍ
مختلف، أو مفتاحُ افتراضٍ غائب، أو `products: []` في صدى عميلٍ قديم) **يُقبل ويُهمَل**
بلا كتابة — بما فيه `null` = `null` لجردٍ يدوي — والمختلفة فعلاً ⇒ 400 «النطاق يُحدَّد
عند إنشاء الجرد فقط». الحفظ الكامل للرأس يحرّك
`updated_at` دائماً لأن `ETag` مشتقٌّ منه.

**الترحيل (ق٢).** الأسطر غير المعدودة تُستثنى افتراضاً: لا حركة مخزون ولا أثر في القيد،
`variance = 0`، لكن `system_quantity` يُحفظ كلقطةٍ للتدقيق. `post/` يقبل
`{"uncounted_as_zero": true}` فيعتبرها صفراً ويختمها باسم المستخدم؛ وكل الأسطر `null`
بلا العلم ⇒ 400 قبل أي كتابة. كل حركةٍ ما زالت عبر `record_stock_movement` وكل قيدٍ عبر
`post_journal`.

**التزامن.** `StocktakeViewSet` صار `(OptimisticConcurrencyMixin, ModelViewSet)`:
`ETag` على البطاقة والإنشاء والتعديل، و`If-Match` بائت ⇒ 412 `stale_document` بلا كتابة —
فلا يمحو تعديلُ المدير عدَّ الموظف. **وهذا الفحص نفسه ليس تحت قفل الصفّ** (تصميم
`OptimisticConcurrencyMixin` القائم: يقارن `updated_at` من قراءةٍ سابقة، ولا يقفل)؛
الحارس داخل الكتابة هو **قفلُ صفّ الجرد**: `update()` يأخذ `select_for_update` على الصفّ
ويعيد فحص `is_posted` عليه قبل حفظ الرأس أو مسّ البنود، فتتسلسل الكتابات المتزامنة على
الصفّ نفسه (ومعها كتابات K3 المقفولة عليه)، وترحيلٌ وقع بين القراءة والكتابة يُرفض 400.
القائمة ترمّز `line_count` و`counted_count` في `get_queryset` (بلا `prefetch` للبنود ولا
استعلامٍ لكل صفّ)، والبطاقة تجلب `lines__product` مرةً واحدة فتثبت استعلاماتها مهما كثرت
البنود. الردّ التفصيلي يضيف `created_by`/`created_by_name` و`scope` و
`line_count`/`counted_count`، وبندُه يضيف `counted_by_name`/`counted_at` و
`product_sku`/`product_category`/`product_quantity_on_hand` و`product_is_active`،
بلا أي حقل تكلفةٍ أو سعر. و**`product_quantity_on_hand` رصيد الشركة** لا رصيد المستودع —
المستودع المجرود وسمٌ على الحركات كما كان (`Stocktake.warehouse`).

**عكس هجرة 0043** يقتضي أن تكون كل `StocktakeLine.counted_quantity` غير `null` أوّلاً:
`AlterField` يُعيد العمود إلى NOT NULL ويفشل إن بقي سطرٌ بلا كمية، ولا عملية بياناتٍ
عكسية فيها.

### واجهة الجرد: «جرد جديد» من الشجرة، وورقةٌ بلا كتالوج (K2)
`frontend_v2/components/inventory/StocktakePage.tsx` **لا تنادي `getAllProducts` إطلاقاً**:
البنود تأتي من بطاقة الجرد (`getStocktake`)، والقائمة ملخّص. «جرد جديد» يفتح
`NewStocktakeModal.tsx` في خطوتين — الرأس (التاريخ/المستودع/الملاحظات) ثم «ماذا سنجرد؟»
بثلاثة أوضاع: **تصنيفات محدّدة** (الافتراضي)، كل المنتجات، يدوي (فارغ). الشجرة
`CategoryTreeSelect` بوضع `multi` وعدّادات `stocktakes/scope-counts/`، وخانة «بدون تصنيف»
منفصلة (الشجرة لا تحتويها)، و«شمل المنتجات غير الفعّالة» يعيد جلب العدّادات. الملخّص
الوحيد «سيُجرد N منتجاً في M تصنيفات» يُمرَّر إلى المنتقي عبر خاصية `summary` بدل ملخّصه
الافتراضي، فلا يقرأ المستخدم رقمين؛ وصياغته تتبع قواعد العدد العربية (`arabicCount`:
منتجٌ واحد/منتجان/3 منتجات/11 منتجاً). و«إنشاء» معطّل عند صفر منتجات برسالة «لا منتجات في
هذا الاختيار»، ومُعطَّلٌ أثناء تحميل العدّادات في وضعي «كل المنتجات» و«تصنيفات محدّدة»
(اليدوي لا ينتظرها ولا يعتمد على نجاحها). فشلُ العدّادات يعرض شريطاً واحداً بـ«إعادة
المحاولة» في الوضعين، وردُّ طلبٍ قديم لا يغلب ردَّ أحدث طلب. جسم الإنشاء مفاتيح K1 بالحرف
لـ`scope`، واليدوي بلا `scope` وبلا `lines`.

**ST-2 — منتجاتٌ صريحة تحت كل تصنيف:** زرُّ «منتجات» في صفّ التصنيف (وفي صفّ «بدون تصنيف»
المستقلّ) يفتح لوحة `StocktakeScopeProducts.tsx` **كسولاً**: تُطلب منتجاتُ ذلك التصنيف وحدها من
`stocktakes/scope-products/` أوّلَ مرّة، بكاشٍ في `NewStocktakeModal.tsx` مفتاحُه
`(category, include_inactive)` وحارسِ تسابقٍ لكل مفتاح. اللوحة تُفتح **بلا أيّ تأشير**، وفيها
بحثٌ محلي («ابحث في منتجات هذا التصنيف») و«تحديد الكل/مسح الكل» على مستوى التصنيف
(`setCategoryProducts`) وعدّاد «محدَّد X من Y» بـ`formatNumber` وشارة «غير فعّال» للمعطَّل وخطأٌ
مع «إعادة المحاولة». والحالة كلها (`categories` + `products` + `uncategorized`) تُدار بدوالّ
`utils/stocktake.ts` وحدها (`toggleScopeProduct` · `setCategoryProducts` ·
`reconcileScopeProducts` · `pruneInactiveScopeProducts` · `partialCategoryIds`): إلغاءُ منتجٍ من
تصنيفٍ مشمولٍ يجعله «جزئياً» (`aria-checked="mixed"`)، واختيارُ كلّ منتجات التصنيف يرقّيه إلى
التصنيف نفسه فلا يُرسَل صريحاً. والملخّص و`buildStocktakeCreateBody` يستقبلان `products`،
وإطفاء «شمل المنتجات غير الفعّالة» يُمرّر ما حُمِّل إلى `pruneInactiveScopeProducts` ويُعلن خروجَ
كلّ غير فعّالٍ من الاختيار. وقاعدة `CategoryTreeSelect.tsx` كسبت أربع خصائص **اختيارية**
(`partialIds` · `renderRowAction` · `renderRowPanel` · `onClearAll`) فلا يتغيّر DOM أيّ مستدعٍ
لا يمرّرها.

الورقة تجمّع البنود بـ`utils/stocktake.ts` (`groupStocktakeLines`) تحت مسار تصنيفها الكامل
و«بدون تصنيف» أخيراً، وفيها بحثٌ محلي (الاسم/الرمز) وفلتر المراجعة (الكل/المعدود/غير
المعدود/الفروقات) وشريط «معدود X / Y»، وعمود رصيد النظام وخانة العدّ والفرق. الكمية
تُعرض نصّاً رقمياً خاماً بتطبيع الوحدة نفسه لا بمُنسّق العرض (`normalizeQuantity`:
«4.0000» ⇒ «4»، «2.5000» ⇒ «2.5» — لا قصٌّ يخسر رقماً ولا تجميع)، و«عدّه» نصٌّ واحد
(`stocktakeStampText`) يستعمله الجدول والطباعة معاً: `counted_by_name · formatDateTimeValue`
لأن العدّ قد يكون من يومٍ آخر؛ وإن كانت القيمة الحالية تعديلاً محلياً غير محفوظ (أو
أُضيف السطر محلياً) يقول «تعديلك — غير محفوظ» بدل خاتم قيمةٍ استُبدلت. «تحديث» يعيد
قراءة البطاقة ثم يدمج التعديلات المحلية فوقها بـ`rebaseDraftRestore` (البنود) و`rebaseHeader`
(الرأس)؛ والحالة تُقرأ مرّةً واحدة عند وصول الردّ لأن كل ضوابط التعديل — خانات العدّ
وأزرار الحذف ومنتقي الإضافة وحقول الرأس الثلاثة — معطّلة (`sheetBusy`) حتى يُطبَّق الدمج.
وإذا ساوى التعديلُ المحلي ما وصل من الخادم لا يُحتسب «معاد التطبيق» ولا يُمسح خاتم الخادم
(القيمة واحدة).
الإضافة اليدوية تبحث في الخادم (`getProducts` بـ`search`، مهلة 300ms، صفحة ≤20) وتستثني
الخدمات والموجود في الورقة.

**وقائمةُ الجرود قسمٌ مستقلّ «سجل الجرد»** (`<section>` بعنوان `h2` وعدد الصفوف بـ
`formatNumber` وتلميح «الأحدث أولاً»، وزرٌّ بـ`aria-expanded`/`aria-controls` نصُّه «طيّ السجل»
/«إظهار السجل»): مفتوحٌ حين لا ورقة مفتوحة، و**مطويٌّ حين تُفتح ورقة** — فلا تُقرأ صفوفُ
الجرود القديمة بنوداً للجرد المفتوح؛ وزرُّ المستخدم يقلب الافتراضي حتى الانتقال التالي (فتحُ
ورقةٍ أو إغلاقها) ثم يعود الاشتقاق من وجود الورقة. الجدول نفسُه لم يتغيّر: نفس الصفوف
والأعمدة ونفس `ktra-grid`/`data-variant="list"` والنقر على الصف.

**الحفظ** `PATCH` بـ`If-Match` = توكن آخر قراءة/حفظ، وجسمه من `buildStocktakeLinesPayload`:
البنود المضافة أو التي تغيّرت كميتها فقط (`null` تمسح)، وإن حُذف بندٌ فكلُّ الحالي مع
`replace_lines: true`. الكمية غير الصالحة (سالب، غير رقم، أو أكثر من 4 منازل — والفراغ
«لم يُعدّ») تُعلَّم `aria-invalid` وتُعطّل «حفظ»/«ترحيل» مع سببٍ ظاهر بعدد البنود
(`validateCountedQuantity`). 412 يفتح `StaleStocktakeModal`؛ «تحديث» يقرأ الجديد ويعيد
تطبيق تعديلات المستخدم فوقه ويقول «أُعيد تطبيق تعديلاتك على N بنداً» — لا تعديلَ يضيع
بصمت. **واستعادة المسودّة المحلية** (تلقائياً أو من «استعرض مسودتي») لا تضع قيم المسودّة
ومرجعياتها القديمة فوق توكنٍ جديد: تُعاد على بنود الخادم المحمَّلة الآن بـ
`rebaseDraftRestore` (المرجعية من الخادم، والقيمة المحلية حيث اختلفت عن مرجعية المسودّة
نفسها، والحذف فقط لمنتجٍ ما زال على الخادم؛ وسطرٌ أُضيف محلياً ولم يُعدّ لا يمحو عدّاً
وصل من عاملٍ آخر). **والرأس يتبع قاعدة البنود نفسها**
(`rebaseHeader`): الحقل (التاريخ/المستودع/الملاحظات) الذي يختلف عن مرجعيته — الرأس الذي
بُنيت عليه قيم الشاشة (`headerBaseline`) — هو تعديل المستخدم فيبقى، وغير المعدَّل يأخذ قيمة
الخادم الجديدة؛ فلا تمحو «تحديث» ولا الاستعادة ملاحظاتٍ كُتبت على الخادم بعد فتح الجرد،
ولا يبقى رأسٌ قديمٌ بلا سبب (والحقول التي بقيت تُحتسب في «أُعيد تطبيق تعديلاتك على N»).
والدمج يقرأ البنود والرأس ومرجعيته من الحالة الحيّة **بعد** وصول الردّ؛ وإن فُتح جردٌ آخر
أثناء القراءة لا يُطبَّق الردّ إطلاقاً (حارس هويّة `editingIdRef`) فلا يُكتب توكن جردٍ فوق غيره.
وحمولة المسودّة تحمل `v: 3` و`docId` و`headerBaseline`: لا تُطبَّق إلا على الجرد نفسه
وبالإصدار الحالي (`isApplicableStocktakeDraft`)، فمسودّة جردٍ آخر أو مسودّة الصفحة القديمة
(بلا مرجعيات، وربما صفوف بلا منتج) تُهمَل ولا يُعرض شريطها — فلا يُطبَّق «استعرض مسودتي»
على جردٍ لم تُكتب له. وفتحُ جردٍ آخر أو «جرد جديد» أو «إغلاق» وثمّة تعديلٌ غير محفوظ يسأل
أولاً بحوار `useConfirm` («لديك تعديلات غير محفوظة على هذا الجرد — تجاهلها والمتابعة؟»)،
والإلغاء يُبقي الورقة كما هي، والتأكيد يمحو مسودّة الجرد المتروك المحلية أيضاً (وفي «جرد
جديد» عند الإنشاء لا عند السؤال) فلا تعود التعديلات المُتجاهَلة عند فتحه التالي؛ وكذلك «استعرض مسودتي» في شريط المستند المتأخّر (مكوّن
`DocumentDraftBanners` المشترك، لكل شاشات المستندات): مع تعديلٍ غير محفوظ على الشاشة يسأل
بالحارس نفسه (`wouldOpeningOrphanClobberUnsavedWork`) قبل أن تستبدل المسودّةُ تعديلات هذه
الجلسة. وفي الخطّاف المشترك `useDocumentDraft`: شريط المستند يُمسح
فور تغيّر مفتاح المستند — فلا يبقى شريط «تغيّر المستند» لجردٍ فوق آخر، ولا يطبّق زرّه
حمولةَ مستندٍ على غيره (يخصّ كل شاشات المستندات، لا الجرد وحده). **الترحيل** يحفظ أولاً ثم يفتح نافذةً تعرض عدد غير المعدود؛
«اعتبرها صفراً» افتراضاً مطفأة (ق٢)، وكل البنود غير معدودة بلاها تعطّل الزر. لا زرَّ
«ترحيل» في صفّ القائمة: «فتح» وحده، والترحيل من الورقة بعد الحفظ (الصفّ المُرحَّل يعرض
«مُرحَّل #…»). كل الأرقام `formatNumber` وكل الأوقات `formatDate`. المسودّة المحلية
(`useDocumentDraft`) تغطّي الرأس ومرجعيته والبنود — بما فيها الإضافات اليدوية غير المحفوظة —
وحذفاتها المحلية. وقوالب نوافذ الجرد الثلاث (جديد/ترحيل/تقادم) مكوّنٌ واحد
`StocktakeDialog.tsx` موصولٌ بـ`useDialogFocusTrap` (الحبس وEsc وعودة التركيز).

### رابط عدّ الموظف: سطحٌ عامٌّ يكتب كمياتٍ لا مالاً (K3)
`StocktakeCountLink` (هجرة `0044_stocktake_count_link`) يربط جرداً مسودّةً بمشاركة
`docshare.DocumentShare` من نوع `stocktake_count` — **التوكن والانتهاء والإبطال في
`DocumentShare` وحده**، والنموذج يحمل فقط `counter_name` و`categories`. نطاق الرابط
تصنيفاتٌ **مباشرة** (`line.product.category_id`)، `null` = الجرد كلّه؛ والتحقّق عند
الإنشاء: كل تصنيفٍ للشركة **وله بندٌ في هذا الجرد**، وإلا 400 (`[]` مرفوضة).
`create_share(..., dedupe=False)` — لكل موظفٍ رابطه، ولا يُعاد رابط غيره.

**الإداري** (داخل `StocktakeViewSet` بصلاحية تعديل الجرد نفسها): `POST/GET
stocktakes/{id}/count-links/` و`POST …/{link}/revoke/`. القائمة تحمل الحالة
(`revoked` ← `expired` ← `finished` ← `active`) والتقدّم `{lines, counted}` على نطاق
الرابط، ومفتاح `url_path` هو مسار الـAPI العامّ (يُبنى بـ`reverse` لا نصاً مثبَّتاً).
جردٌ مُرحَّل ⇒ 400. **وقراءةُ القائمة ترفض «مستعرض» 403**: الصفّ يحمل توكناً حيّاً
يكتب، و`TenantRolePermission` يعدّ GET قراءةً فلا يسأله — وهو الشرط نفسه الذي يمنعه
من `PATCH`.

**العام** (`docshare/views.py` — `StocktakeCountView`، `authentication_classes=[]`،
`AllowAny`، `ClientIpScopedThrottle` بسقفَي `doc_share_count_read` 60/د و
`doc_share_count_write` 30/د — الهوية `REMOTE_ADDR` بلا `DRF_NUM_PROXIES`، وآخرُ
`X-Forwarded-For` بإزاحة عدد الوكلاء معه):
- `GET /api/share/<token>/count/` ⇒ مفاتيح **قائمة سماح**: `{company_name,
  stocktake_number, date, warehouse, counter_name, finished, lines}`، وكل سطر
  `{line_id, sku, name, brand, category_path, uom, system_quantity,
  counted_quantity, counted_by_name}`. `system_quantity` = **رصيد الشركة الحالي**
  (`Product.quantity_on_hand`) وقت القراءة — المستودع على الجرد وسمٌ للحركات،
  والرصيد في هذا النظام على مستوى الشركة. لا تكلفة ولا سعر ولا قيمة، والأعمدة
  المالية **لا تُحمَّل من القاعدة أصلاً** (`.only` صريح).
- `POST` بجسم `{entries: [{line_id, counted_quantity}], finished?: bool}`:
  داخل `transaction.atomic` مع `select_for_update` على الجرد ثم المشاركة ثم الأسطر؛
  الكتابة على أسطر **هذا الجرد وفي نطاق الرابط** فقط، وما عداها يُتجاهل ويُعدّ في
  `ignored` (لا خطأ — رسالةُ خطأٍ تكشف وجود معرّف شركةٍ أخرى). `line_id` معرّفٌ
  صحيحٌ ≥1 (`int` ليس `bool`، أو نصٌّ ASCII من 1–18 خانة — لا `isdigit` الذي
  يقبل `²` و`①`)، و`counted_quantity` بقاعدة `CountedQuantityField` نفسها: ≥0
  وبحدود العمود `max_digits=18, decimal_places=4` (14 رقماً صحيحاً) أو `null`
  (تمسح الخاتمين) — وأي خطأ ⇒ 400 ولا شيء يُكتب.
  الكتابة عبر `StocktakeLine.set_count` فتختم `counted_by_name = counter_name`
  و`counted_at`، ثم `save(update_fields=['updated_at'])` **فيحرّك ETag المدير** ⇒
  حفظُه القديم 412 ويكمل K2 بالدمج (عقد التزامن). `finished: true` يضبط
  `finished_at` مرّةً (idempotent) ولا يقفل الكتابة — الباب يُقفل بالترحيل.
  `ActivityLog` بـ`user=None` باسم العادّ، وآخر نشاطٍ على المشاركة في
  `decided_name`/`decided_ip`/`decided_at` (نمط `submit_quote`).
  الحدود: 500 سطرٍ ⇒ 400، وجسمٌ >256 ك.ب ⇒ 413 **قبل** التفسير، وجسمٌ متداخلٌ
  بعمقٍ يُسقط محلّل JSON بالعودية ⇒ 400 لا 500. توكن مجهول ⇒ 404،
  ومنتهٍ/مُبطَل/جردٌ مُرحَّل ⇒ 410.
- **الترحيل يُبطل كل روابط الجرد** داخل معاملة `post_stocktake` نفسها؛ والمسار
  العامّ لا يُرحّل ولا يُنشئ سطراً ولا يمسّ إلا `counted_quantity` والخاتمين.
- **لا بوابة وحدةٍ هنا**: `inventory` ليس وحدةً مرخّصة في `core/modules.py` (تطبيقٌ
  جوهريّ لكل شركة)، فالحالات التي تُغلق الرابط هي انتهاؤه أو إبطاله أو ترحيل الجرد —
  لا «وحدةٌ أُطفئت». بوابةُ `DOC_TYPES[…]["module"]` القائمة تعمل تلقائياً لأيّ نوعٍ
  يعلنها مستقبلاً.

### الواجهتان: نافذة المدير وصفحة العدّ (K4)
عقد K3 لم يتغيّر؛ أُضيف سطحاه في الواجهة. **نافذة «رابط للموظف»** في ورقة الجرد
(تظهر لجردٍ محفوظٍ غير مُرحَّل ولمن ليس «مستعرضاً») تجمع الإنشاء والقائمة: اسمٌ
إلزامي وصلاحية 1/3/7، ونطاقٌ افتراضيّه الجرد كلّه أو شجرةٌ **مقصوصة على تصنيفات
بنود هذا الجرد** — تُعرض العُقدة وأسلافها، ويُرسل ما له بندٌ مباشر فقط لأن الخادم
يرفض غيره؛ والبنود بلا تصنيف تُعدّ في «كل الجرد» وحده. بعد الإنشاء بطاقةُ الرابط
الكامل مع نسخٍ وواتساب (بلا QR: لا مكتبة QR في المشروع)، والقائمة تحمل الحالة
العربية والتقدّم والانتهاء والإبطال بتأكيد. **صفحة `/count/:token`** صفحةٌ عامّة
خارج المصادقة والشركة، بلا `constants/publicPages` و`noindex`: تجمّع البنود
بالمسار، وتعرض كمية النظام والفرق، وتحفظ تلقائياً كل 1500ms دفعاتٍ ≤500 بطلبٍ
واحد في الطيران؛ ونسخةُ `localStorage` تحفظ ما لم يتأكّد وترسله عند العودة،
و400 تُوزَّع على الأسطر ولا تحجب سطراً صُحّح أثناء الطيران، وردُّ `ignored`
(سطرٌ خرج من النطاق) لا يُعلَّم محفوظاً لكنه يُبقي نسخته المحلية ويُظهر شريط
إعادة تحميل، و429/الشبكة تُعيد بعد 10 ث، و410 تُغلق الصفحة برسالة
انتهاء. **ولا يظهر للموظف مالٌ قطّ**: القائمة البيضاء في `inventory_docs.py` هي
الحدّ، والواجهة ترسم ما وصل ولا تطلبه. وورقة المدير تعرض «عدّه: الاسم · الوقت»
في عمود «عدّه» القائم، وتتحدّث كل 30 ث **ما دام رابطٌ `active` أو `finished`**
(المنهي ما زال يعدّل) بنفس مسار «تحديث» الذي يحفظ تعديلاتها المحلية، **والدورة
التلقائية لا تلمس حالة busy** فلا تُعطّل الخانة التي يكتب فيها المدير (تتخطّى
التركيز داخل الورقة وآخر تعديلٍ <5 ث ودورةً في الطيران).

### الكرت المجمّع: المحدِّد في الجسم لا في العنوان
النقاط الثلاث تقبل `POST` بجسم JSON فيه أحد محدِّدَين:

| المحدِّد | المعنى |
|---|---|
| `{"category": 3}` | التصنيف **وكل أحفاده** — الخادم يشتقّ المنتجات (`category_descendant_product_ids`) |
| `{"family": 7}` | (#23) كل براندات منتجٍ (أب) بعينه — يشتقّها الخادم مباشرةً (`ProductViewSet._group_ids`)؛ كرت المنتج المفرد يفتح كرت إخوته به |
| `{"ids": [1, 2, 3]}` | تعدادٌ صريح — مجموعات `group_key`، أو أسطر جردٍ بعينها |

(و`group-ledger` يقبل `limit`/`offset` في الجسم نفسه.)

**لماذا POST لقراءة؟** كان التعداد يسافر في سطر الطلب (`?ids=1,2,3…`): تصنيفُ
جذرٍ فيه ~1500 منتج ⇒ عنوانٌ ~7.5KB، فوق `large_client_header_buffers 8k` في
nginx ⇒ **414/400 في الإنتاج بينما التطوير يمرّ**. `GET` مع `?ids=`/`?category=`
يبقى مفهوماً لتوافق الروابط القديمة (`/product-group?ids=…`).

هذه الـPOST **قراءة لا كتابة**: الـview يعلنها في `read_only_post_actions`،
فيفحصها `core/permissions.py` (`is_read_only_post`) كأنها `GET` — «مستعرض»
يبقى يراها، والمسار يبقى مقيَّداً على المحاسب القانوني الخارجي كما كان — ولا
يُبطل `store/cache.py` كاش الكتالوج عندها.

## الاعتماديات
**يعتمد على:** (كل الاستيرادات عبر أبواب أخرى **كسولة داخل الدوال** — الملف يستورد على مستوى الوحدة من `tenants` و`partners` فقط، `models.py:2-3`)
- `sales.models.SalesSettings` — لقرار السماح بالمخزون السالب داخل `record_stock_movement` (`inventory/services.py`)، ولنمط الأرقام التسلسلية (`inventory/serials.py`)، ولنموذج التكلفة (`inventory/services.py`).
- `sales.services` — `reserved_quantity_map` و`last_sale_price` في بطاقة المنتج (`inventory/services.py` و`:748`)، و`reserved_quantity_map` في العرض (`inventory/views.py`).
- `logistics.models` — `PurchaseInvoice/PurchaseInvoiceItem/PurchaseSettings` (`inventory/services.py` (`receive_shipment_stock`، `product_cost_breakdown`)، و`inventory/serials.py` (`purchase_serial_mode`))؛ و`accounting.services.post_journal` لقيد الجرد وفرق تسوية الطبقة المؤقتة (`inventory/services.py` (`post_stocktake`، `_post_provisional_reconciliation_diff`)).
- `accounting.models.Account` عبر FKs بسلسلة نصية (`'accounting.Account'`) في `ProductCategory` و`Product` — لا استيراد مباشر.

**يعتمد عليه:** `sales` (`models.py:6-7`, `sales/services/flow.py` (`deliver_invoice_lines`))، `logistics` (`models.py:4-5`, `logistics/services.py` (`receive_purchase_invoice`، `void_goods_receipt`), `views.py:3455-4123`)، `accounting` (`services.py`)، `core` (`dashboard_api.py`, `reports.py`, `pricing.py`, `plans.py`)، `after_sales` (`after_sales/services.py` (`warranty_coverage`))، `bridge`.

## حالة المخزون والتجديد (T-REORDER)

**قاعدة الحالة تعيش في `inventory/stock_status.py` وحدها.** كانت مكتوبة ستّ مرّات
(السيريالايزر · فلتر الجدول · الداشبورد · تقرير تحت حدّ الطلب · `StockLevelsPage` ·
`ItemsManagement`) وتباعدت فعلاً: الداشبورد كان يشترط حدّاً أدنى **قبل** أن يعدّ
منتجاً نافداً فيخفي أغلب النافد، والشاشة كانت تصبغ كلّ رصيدٍ صفر «منخفضاً» بينما
الخادم يسمّيه «نفذ».

| القرار | أين يعيش |
|---|---|
| الحالة تُقاس على **المتاح** (الرصيد − المحجوز) لا على الرصيد | `stock_status.py` (`available_of`, `available_expression`) |
| «نفذ» **لا يشترط** حدّاً أدنى — المتاح ≤ 0 نفادٌ سواء ضُبط حدّ أم لا | `stock_status.py` (`stock_status_of`) |
| الحدّ الفعّال = اليدوي إن ضُبط، وإلّا المقترَح المحسوب | `stock_status.py` (`effective_min`) |
| المقترَح يصل شاشة الأصناف فعلاً — لا موضعاً واحداً (تقرير التجديد) يمرّره | `core/replenishment.py` (`suggested_min_maps`) عبر `ProductViewSet._suggested_min_maps` |
| الخدمة «متوفّرة» دائماً — بلا مخزونٍ يُقاس | `stock_status.py` (`stock_status_of`) |
| المعادلات (الصرف اليومي · مخزون الأمان · الحدّان) | `core/replenishment.py` (`suggest_levels`) |
| مهلة التوريد: وسيط (تاريخ أول وارد لفاتورة الطلبية − تاريخ الطلبية)، للمنتج ثم للمورّد ثم للشركة ثم إعداد | `core/replenishment.py` (`_lead_time_samples`, `_lead_for`) |
| قرار الطلب من المنتج **ونوعه** معاً: عاجل/مؤجَّل/راكد | `core/replenishment.py` (`_urgency_of`) |
| الكتابة الوحيدة — بفعلٍ صريح من المستخدم | `core/replenishment.py` (`apply_suggested_levels`) |

بارامترات الشركة على `logistics.PurchaseSettings` — التجديد قرارٌ شرائي، فإعداداته
حيث تعيش إعدادات الشراء: الثلاثة الأصلية (نافذة التحليل · المهلة الافتراضية · مدة
المراجعة) بالإضافة إلى خمسة مقابض هولت (#34 — `forecast_alpha/beta/history_weeks/
trend_cap_ratio/safety_factor`)، تُقرأ جميعاً عبر مُحمِّلٍ واحد
(`ReplenishmentParams`/`replenishment_params`) — لا قارئ إعداداتٍ ثانٍ.

**#32 — سلسلةٌ أسبوعية موازية.** المتوسط أعلاه (ADU) يدفن صنفاً باع أربعاً مرّتين
خلال شهرين تحت «أقلّ من قطعة بالأسبوع». `core/replenishment.py` (`holt_forecast`,
`weekly_demand_series`) يشتقّ رقمين موازيين — المستوى والاتجاه بتنعيمٍ أسّي مزدوج
(هولت) على نفس صافي `OUT − RETURN_IN`، وأسبوع الصفر جزءٌ من السلسلة لا فجوة —
ويكتبهما `python manage.py recompute_demand_forecast` أسبوعياً في
`inventory.ProductDemandForecast` (لا Celery؛ مجدول النظام).

**#33 — مفتاحٌ لكل صنف يقرأ الرقمين.** `Product.reorder_mode` (`manual` الافتراضي
على الكتالوج كلّه، `auto` باختيار المستخدم من كرت الصنف) يحكم فرعاً داخل نفس
`_product_row` — لا بانٍ ثانٍ. `manual` هو معادلة `suggest_levels` أعلاه حرفياً؛
`auto` يحوّل المستوى/الاتجاه المخزَّنين إلى حدٍّ وكميةٍ: أسابيع التغطية = مهلة
التوريد + فترة المراجعة، والاحتياج = `المستوى×W + الاتجاه المسقوف×W(W+1)/2`
(الاتجاه مسقوفٌ صعوداً بـ`المستوى/3` وبلا سقفٍ نازلاً)، ومخزون الأمان من خطأ
التوقّع (`1.28×1.25×MAD×√W`، وإلا قاعدة الذروة القديمة حين يغيب `MAD`)، وطرحُ
«قيد الطلب» قبل العرض. صفٌّ تلقائيٌّ لا يطلب شيئاً (`order_qty≤0`) يسقط من
العرض الافتراضي لـ`stock-replenishment` — لا من المحرّك — وفلتر «راكد» يبقى
يُظهره عمداً؛ المسار اليدوي لا يتأثر بهذا الإخفاء إطلاقاً.

**#34 — المقابض السبعة، حدّ المورّد الأدنى، وتحذير الأرقام القديمة.** الثوابت
التي كانت مطبوعةً في `core/replenishment.py` (`HOLT_ALPHA`, `HOLT_BETA`,
`FORECAST_HISTORY_WEEKS`, سقف الاتجاه، عامل الأمان) صارت الخمسة `forecast_*` في
`logistics.PurchaseSettings`، يقرأها `ReplenishmentParams` في مكانٍ واحد
وتصل إلى `holt_forecast` (α/β) و`weekly_demand_series` (عمق السلسلة) و`_product_row`
(سقف الاتجاه وعامل الأمان) — وأمر `recompute_demand_forecast` يحمّلها **لكل شركةٍ
يعالجها** لا افتراضاً ثابتاً. `SupplierProduct.min_order_qty` (اختياري) يرفع كمية
مقترحة دون حدّ المورّد الأدنى إليه ويُؤشِّر السطر بذلك (`_moq_map` — استعلامٌ واحد
للشركة)؛ فلتر المورّد في التقرير يختار حدّ ذاك المورّد، وغيابه يختار الأقلّ تقييداً
بين موردي الصنف. وتقرير `stock-replenishment` يحمل تنبيهاً (`ReportSpec.notice`)
حين يتجاوز عمر آخر تنبّؤٍ محفوظ عشرة أيام — قراءةٌ لـ`computed_at` بلا إعادة حساب.

**والمحرّك يسكن في `core/` لا هنا**: حسابه يحتاج `sales.services` (المحجوز) و
`logistics.models` (مهلة التوريد)، و`.importlinter` يمنع `inventory` من استيرادهما
(عقد «الاتجاه المعكوس»). ما بقي هنا هو `stock_status.py` وحده — قاعدةُ **حالة**
المخزون لا تحتاج غير `inventory`.

**«النوع» (`variant_group`) كان بلا مدخل**: الحقل والنقطة (`products/groups/`)
موجودان منذ task31، ولا شاشةَ تكتبه — فبقي فارغاً على **كل** منتجٍ في كل شركة،
وبفراغه يسقط `product_group_key` على مقاس الإطار المُستخرَج من الاسم ثم البراند
ثم الاسم. صار له مدخلان: حقلٌ في كرت المنتج (`ItemForm.tsx`)، وتعيينٌ جماعي
للمحدَّد من «أرصدة المخزون» (`StockLevelsPage.tsx` ← `products/bulk-set-group/`).

**#25: مفتاح الأب (`ProductFamily`) درجةٌ أولى فوق هذا السلّم كلّه** —
`product_group_key` يقرأ `product.family` أولاً (اسم الأب)، وإلا فالسلّم
القديم كاملاً بلا حذف درجة. بلا هذه الدرجة، برندان أُضيفا تحت **نفس** الأب
(`add_brand_to_family`، #21) يحملان مفتاحين مختلفين (اسميهما كبراند) فلا
يتجمّعان — وهو ما كان يُفرغ محور «البدائل» في محرّك التجديد من أي معنى لكل
منتجٍ متعدّد البراندات. وحالة المخزون (`stock_status_of`) تقبل الآن
`family_totals` اختيارية (من `family_available_map` — استعلامٌ واحدٌ للشركة
كلّها لا واحدٌ لكل صفّ) فتُحسب من **مجموع** أرصدة الإخوة مقابل حدّ **الأب** —
لا رصيد البراند وحده مقابل حدّه هو، وإلا ظهر كل براندٍ «منخفضاً» كذباً في
منتجٍ وفير. مُفعَّلةٌ في `ProductSerializer` (القائمة والبطاقة) وفي
`core/replenishment.py`.

**الضمّ يبدأ من الصفر: هدفٌ بلا أبٍ يكتسب أباً.** كل منتجٍ سُجّل قبل #20 يحمل
`family_id` فارغاً — وهي **كل** بيانات الإنتاج القائمة. وكانت `merge_products`
تشترط أباً للهدف سلفاً فترفض كل ضمٍّ على الكتالوج القديم («بلا منتجٍ أبٍ فوقه»)،
أي أن أداة التنظيف عجزت عن لمس ما بُنيت لتنظيفه. `inventory/services.py`
(`adopt_family_for_product`) تمنح المنتج القائم أباً مرآةً لصفّه — لا مسار آخر
في النظام يفعل ذلك (`create_product_with_family` تُنشئ الاثنين معاً لمنتجٍ
**جديد**). ولقطة الضمّ تسجّل `family_id` السابق (`None`) فيُرجع التراجعُ الهدفَ
إلى «بلا أب» حرفياً — وإلا بقي تحت أبٍ لم يكن له.

**«أضف براند» تسكن قسم «براندات هذا المنتج» لا طيّ «متقدم».** كانت في قائمة
حقول `ItemForm.tsx` خلف مِفصل «▸ متقدم» المغلق افتراضياً — فيبحث عنها المستخدم
ثم ييأس فيُنشئ صنفاً جديداً، وهو الخلل الذي جاء النموذج كلّه ليمنعه. صارت داخل
القسم الذي يعرض البراندات نفسها في «نظرة عامة» (`ProductInsightTabs.tsx` —
`FamilyBrandsSection`). ويُمرَّر الحقل **عنصراً جاهزاً** (`addBrandSlot`) عبر
`useProductInsights` و`ProductOverview` لا دالّةً: `ProductInsightTabs` لا يجوز
أن تستورد من `ItemForm` (تلك تستورد منها، فيصير الاستيراد دائرياً). والقسم كان
يصمت لمنتجٍ ببراندٍ واحد فصار يظهر متى وُجد المقبس — وهو بالضبط المنتج الذي
يريد صاحبه أن يضيف له ثانياً. و`ProductCardModal` لا تمرّره فتبقى كرتاً للقراءة.

**الخادم يُكمل عائلات الصفحة بعد التقسيم — شرط استقامة صفّ المنتج (#30).**
التجميع يقع عند الرسم (#23) على الصفوف الواصلة وحدها، والشاشة الجدولية تُرقَّم
عند 50. فمنتجٌ تتوزّع براندَاته على صفحتين كان يُرسَم صفَّ منتجٍ **بمجموعٍ
جزئي معروضٍ على أنه مجموع المنتج** — وليست حالة حدّ: الترتيب الافتراضي `-id`
ومعرّفات الإخوة متباعدة. الإصلاح لا ينقل التجميع بل يضمن اكتمال مدخلاته:
`inventory/views.py` (`_complete_families`) يجلب كل إخوة عائلات الصفحة في
**استعلامٍ واحد ثابت** لا واحدٍ لكل صفّ. **اختياري** (`complete_families=1`)
فشاشة الأصناف وحدها ترسله ولا يُمَسّ عقد `?view=lookup`، ولا يُخزَّن رقم —
جلبُ صفوفٍ لا حسابُ مجموع. وترتيب `-id` **يبقى**: الترتيب على الاسم كان حيلةً
تجعل الاكتمال مصادفةً، وقد صار مضموناً. والفلترة تتبع تفريق #26 حرفياً:
مرشِّحٌ يختار **أيّ البراندات** لا إكمالَ معه في الخادم ولا تجميعَ في الواجهة
(`GroupedItemsTable.tsx` — `brandFilterActive`) — صفوف براندٍ صريحة، وإلا
لأظهر إخوةً لا يطابقون في صفٍّ يدّعي أنه المنتج.

و**`stock_status` لم يعد منها بعد #28**: صار حكماً على **الأب** (مجموع
البراندات مقابل حدّ الأب) لا على البراند، فيُعيد الفلتر كل براندات المنتج
المطابق لا بعضها — فصفّ المنتج مكتملٌ ولا يدّعي، والإكمال يجمع ما فرّقه
التقسيم إلى صفحات. بقي **البحث** وحده مُسقِطاً للتجميع، وهو أيضاً مسار الضمّ:
تُكتب المقاس فتظهر النسخ المكرّرة صفّاً صفّاً لتُؤشَّر وتُضمّ، ومربّع التحديد
لا يعيش إلا على صفّ البراند.

وتصدير PDF من الشاشة نفسها (`ItemsManagement.tsx`) يطبع **منتجات** لا براندات،
من نفس دالّة التجميع (`utils/familyGrouping.ts`) لا نسخةٍ ثانية منها: كان يطبع
صفوف البراندات خاماً فيظهر المقاس الواحد مرّتين بكميةِ كلِّ براندٍ على حدة
بينما شارته حكمٌ على المنتج كلّه — رقمان لسؤالٍ واحد في الصفّ ذاته. وعمود سعره
يطبع الرقم الذي يختاره `SalesSettings.product_price_column` تحت عنوان ذلك الخيار
(نفس رقم الخليّة الأساسية في الجدول)، عبر `frontend_v2/utils/productPriceColumn.ts`
(`productPriceColumnLabel`, `productPriceValue`)، ويوسم صفَّ العائلة المجمّع
بـ«براند مرجعي» فيسمّي صاحب السعر.

**صفٌّ واحد بلغةٍ واحدة: المنتج ببراندٍ واحد كإخوته.** كان `GroupedItemsTable.tsx`
(`renderGroupNodes`) يقطع مبكّراً عند `members.length <= 1` فيسقط المنتج ذا
البراند الواحد إلى **صفّ براندٍ عارٍ**، فيقرأ المستخدم في الجدول الواحد لغتين
(«205/70/15» بجانب «185/55/16 (دانتير تريستار)»). والحالة ليست نادرة — أكثر من
نصف كتالوجٍ مُهاجَر. وهي عابرة أيضاً: براندٌ ثانٍ غداً يقلب شكل الصفّ بلا سبب.
الآن كل منتجٍ **له أبٌ** صفُّ منتجٍ ومعه «إظهار البراندات (ن)»، و`ن = 1` عددٌ
مشروع. منتجٌ **بلا أبٍ** (قديمٌ لم يُضَمّ بعد) يبقى صفّاً مفرداً — ليس منتجاً
بالنموذج الجديد أصلاً. ويترتّب على ذلك قاعدةٌ واحدة بلا استثناء: **مربّع تحديد
الضمّ والتحرير المباشر للاسم يعيشان على صفّ البراند دائماً** ولا يحملهما صفّ
المنتج مهما كان عدد برانداته — معرّفه مرجعيٌّ لا يمثّل الكلّ، والاسم مشترك.

**#26: تقارير المنتجات تتجمّع على المنتج افتراضاً، لا على البراند.** `تقييم
المخزون`/`تحت حدّ الطلب`/`المبيعات حسب المنتج`/`المشتريات حسب المنتج`
(`core/reports/inventory.py`, `sales.py`, `purchases.py`) تصدر صفّاً واحداً
لكل عائلة (مجموع كمياتها، ومتوسط تكلفةٍ **مرجَّح بالكمية** — Σqty×cost ÷ Σqty،
لا متوسطاً بسيطاً)، وتنقّب إلى برانداتها عبر محرّك `ReportSpec.drill` القائم —
لا محرّك ثانٍ. `core/replenishment.py` (`_product_row`) يحمل الآن `family_id`/
`family_name`/`family_available` في كل صفّ لهذا الغرض وحده. واسم الأب المعروض
يُشتقّ من `inventory/services.py` (`family_display_name`) وحدها — كُتبت القاعدة
أربع مرات بثلاثة مآلاتٍ مختلفة عند الفراغ قبل أن تُوحَّد، وهو النمط الذي كلّف
#18 ثلاث صيغٍ لاسم البند؛ ليست هي `product_group_key` (تلك تُنتج **مفتاح**
تجميعٍ لا لافتةً تُقرأ). محور «الأنواع
المتبادلة» (`group_key`/`level=group`) لم يُمسّ. `stock-movements`/
`reserved-stock`/`stock-by-dimension`/`sales-by-brand`/`stock-replenishment`
تبقى عمداً على البراند — حركةٌ أو حجزٌ وقعا على براندٍ بعينه، و`stock-replenishment`
مجمَّعةٌ أصلاً عبر `group_key` (الأب درجتها الأولى منذ #25). منتجٌ بلا أبٍ يبقى
صفّاً بمفرده كسابق عهده تماماً.

**قاعدة صارمة تحكم صفّ العائلة: أرقامه مجموع كل أبنائها، أو لا يظهر أصلاً —
لا صفّ عائلةٍ منقوص.** `family_available` (لا مجموع الإخوة الظاهرين/المفلترين)
هو **نفس** المتاح الذي قاسته `stock_status_of` فعلاً عبر `family_totals`؛
فبلا فلترة الحالة قبل التجميع في `low-stock` (تجميعٌ ثم تصفية، لا العكس)
يظهر صفّ العائلة إن تأهّل **أيّ** ابنٍ، وينقّب على **كل** الإخوة — حتى
المتوفّرين — كي يطابق مجموع تنقيبه رقم الصفّ حرفياً. وفلتر `product`
(`?product=`) يختار **براندًا بعينه** لا حقيقةً عن العائلة، فتُلغى العائلة
تماماً وقتها ويُعاد صفّ براندٍ حقيقي (`sku`/`brand` كما هما) على التقارير
الأربعة كلّها — لا صفّ عائلةٍ فارغ الهويّة يحمل رقم برندٍ واحد.

و**منتقي المستندات (`view=lookup`) يبقى على حالة البراند وحده عمداً لا سهواً**:
البند يبيع براندًا بعينه، فبراندٌ رصيده صفرٌ داخل منتجٍ وفير «نفذ» حقيقةً لمن
يريد بيعه — «هل عندي من هذا المنتج شيء» سؤال شاشة الأصناف لا سؤال سطر الفاتورة.
اختلافُ دلالةٍ لا حقلٌ محذوف: العقد يعرض `stock_status` كما كان.

**#23: الشجرة في `GroupedItemsTable.tsx` تنتهي عند المنتج لا البراند.** صفوف
`family_id` المشتركة تتجمّع في صفٍّ واحدٍ يعرض **مجموع** أرصدة برانداته (مشتقٌّ
عند الرسم — `utils/familyGrouping.ts`، لا رقم مخزَّن)، وعنصر كشفٍ صغير داخل
الصفّ يُنزل كل براندٍ صفّاً مستقلاً تحته حين يُطلَب. منتجٌ بلا أبٍ (بياناتٌ
قديمة) يبقى صفّه الفردي كما كان. `product_has_explicit_group` (`has_group`)
كانت تقرأ `variant_group` وحده فتتجاهل الأب كلياً؛ صارت تقبل `family_sibling_counts`
اختيارية (من `services.family_brand_counts` — استعلامٌ واحدٌ للشركة كلّها،
`ProductViewSet._family_brand_counts`) فتُبلِّغ `True` أيضاً لمنتجٍ بأكثر من
براند. `ProductSerializer` يكسب `family_id`/`family_name` (كانا حصراً في
`ProductLookupSerializer`) لتقدر الشاشة على التجميع. وكرت المنتج المفرد
(`ProductInsightTabs.tsx` — `ProductOverview`) يعرض قسم «براندات هذا المنتج»
حين لأبيه أكثر من براند، عبر محدِّد `family` الجديد على نقاط الكرت المجمّع —
لا منطق تجميعٍ ثانٍ.

**C2: تصنيف المنتج حقلٌ واحد، وعددُ برانداته رقمٌ على العقد.** `category` حقلُ
**عائلة** لا حقلُ صفّ (`FAMILY_FIELD_NAMES` · `sync_family_from_product`): تغييره
على براندٍ واحد ينقل كل براندات المنتج نفسه — والواجهة كانت لا تقول ذلك. فصار
`ProductSerializer` يُصدر `family_brand_count` (قراءةً فقط): من خريطة
`family_brand_counts` الجاهزة في السياق (نفس ما يُغذّي `has_group`، بلا استعلامٍ
لكل صفّ)، وإلّا استعلامٌ واحدٌ لهذا الأب **مقيَّدٌ بالشركة** — الـFK لا يعرف
الشركة، وصفٌّ دخيلٌ يشير إلى أبٍ ليس لنا لا يُعدّ. وبراندٌ بلا أبٍ (بياناتٌ قبل
#20) = 1. **وليس على عقد `view=lookup`**: `ProductLookupSerializer.Meta.fields`
قائمةٌ صريحة، فالعقد الضيّق لا يتّسع. وفي الكرت حقلُ تصنيفٍ **واحد** في «بيانات
عامة»: أُزيل منتقي الشريط الثاني فبقي واحد (والمسار في
`utils/categoryTree.categoryPathLabel` وحدها، لا نسخةً ثانية للحساب)، والمنتقي
نفسه يعرض المسار الكامل في حقله فلا سطرَ يكرّره تحته — وتحتَه سطر «يحدّد حسابات
الإيراد والتكلفة والمخزون»، وتحذيرٌ في التعديل وحده — حين يختلف المختار عن
المحفوظ وللمنتج أكثر من براند — «ينتقل المنتج كلّه ببراندَاته الـN». والشريطُ شارةُ مسارٍ
(`.badge` صغيرة بحدودٍ محايدة وأيقونة شجرة، لا `ktra-input` الذي كان يقرأ
كحقلٍ ثانٍ) تقفز إلى الحقل. والمنتقي نفسه `CategoryTreeSelect` (C1) خلف
`CategoryPicker`، فيستفيد منه `ItemQuickEditModal` و`ItemQuickCreateModal`
(الأخير صار يعرضه ويأخذ `category` من قيمته وحدها — إفراغُه لا يُرسل المفتاح)،
وقبل استقرار قائمة الغلاف الأولى يُعرض شكلٌ معطَّل «جارٍ التحميل…» بدل منتقٍ
يُظهر «—» لمنتجٍ له تصنيف.

**#28: فلتر `?stock_status=` والداشبورد صارا يوافقان الشارة.** `filter_by_stock_status`
يقبل الآن `family_statuses` اختيارية (من `stock_status.family_status_map` —
استعلامان اثنان للشركة كلّها: `family_available_map` ثم حدود `ProductFamily`)؛
منتجٌ له أبٌ يُفلتَر بحالة **أبيه** فيتّفق تماماً مع الشارة على نفس الصفّ، لا
رصيد براندٍ وحده مقابل حدّه هو. غائبةً أو فارغةً (كما في `?view=lookup` — القرار
لم يتغيّر، انظر أعلاه) السلوك حرفياً كما قبل #28. «متوفّر» يُبنى من متمّم
الحالات الشاذّة لا تعداد كل عائلةٍ متوفّرة، فقائمة المعرّفات في SQL محدودةٌ
بعدد العائلات الشاذّة لا بحجم الكتالوج. `ProductViewSet._family_statuses`
(`inventory/views.py`) و`core/dashboard_api.py` يستهلكانها معاً — لا نسخة
ثانية من سلّم القرار؛ `stock_status.py` (`_status_for`) هو ما يستدعيه
`stock_status_of` و`family_status_map` كلاهما.

**#35: الرقم المعروض على صفّ المنتج صار نفس الرقم الذي حَكَم على شارته.**
`buildFamilyRow` (`utils/familyGrouping.ts`) كان يأخذ `min_stock_level`/
`max_stock_level` من البراند المرجعي (أصغر معرّف) خاماً، بينما الشارة
(`stock_status`) حُوكِمت بحدّ **الأب** (#25) — يتطابقان في المسار العادي
(كل كاتبٍ يصعد إلى الأب عبر `sync_family_from_product`) ويتباعدان بعد ضمٍّ
(#24) لا يمسّ حدود إخوته أصلاً. `stock_status.py` (`family_status_and_thresholds`)
تبني الحالة والحدّين معاً من نفس استعلام `ProductFamily` (`family_status_map`
غلافٌ رقيقٌ فوقها الآن، بنفس عدد الاستعلامات)؛ `ProductViewSet._family_thresholds`
تشارك الاستدعاء المخبوء مع `_family_statuses` (`_family_status_and_thresholds`،
استدعاءٌ واحدٌ لكلٍّ منهما، فلا يتضاعف الاستعلام)، وتُبطِله `update()` حين يُغيّر
الحفظ حقلاً أبوياً فعلاً — وإلا عرض ردّ الـPATCH حدّاً بائتاً من قبل المزامنة.
`ProductSerializer` يكسب `effective_min_stock_level`/`effective_max_stock_level`
(قراءةٌ فقط، بجانب `min_stock_level`/`max_stock_level` الكاتبين كما هما — لا
تبديل معنى حقلٍ يبعثه نموذج التحرير)، ومنتجٌ بلا أبٍ يعرض حدّه هو كما اليوم.
`view=lookup` خارج النطاق عمداً (لا يعرض الحدود أصلاً، #25/#28).

**#44: الحدّ المحسوب كان محبوساً في تقرير التجديد — الشاشة تحكم بحدٍّ صفريّ
بصمت.** `effective_min` تقبل `suggested_min` منذ اليوم الأول، لكن الموضع
الوحيد الذي مرّره كان `core/replenishment.py` (تقرير التجديد) — فأي منتجٍ بلا
حدٍّ يدوي (معظم الكتالوج) كان حدّه على شاشة الأصناف صفراً، و`_status_for` لا
تُرجع `low_stock` إلا حين `minimum > 0`، أي أن «منخفض» لا تظهر له إطلاقاً.
الإصلاح لا يمسّ `effective_min`/`effective_max`/`_status_for` — الناقص وصولُ
الرقم إليها لا صحّة القاعدة. `core/replenishment.py` (`suggested_min_maps`)
تعيد `(خريطة منتج، خريطة عائلة)` للشركة كلّها من **نفس** الخرائط المجمَّعة
التي يبنيها التقرير (`_demand_profiles`, `_lead_time_samples`, `_forecast_map`)
— لا مصدر حقيقةٍ ثانٍ، ولا نسخة على `ProductDemandForecast` (نسخةٌ مجمَّدة
أسبوعياً تنحرف عن حسابٍ حيٍّ عند أوّل تغيير في مهلة مورّد). خريطة العائلة
مجموع الحدود المحسوبة لإخوة كل أبٍ — نفس نمط الجمع الذي تجمعه `_group_rows`
(بمفتاح `family_id` بدل `group_key`)، لا قاعدةٌ ثانية. `ProductViewSet`
يخبّئها لكل طلب (`_suggested_min_maps` بنفس نمط `_reserved_map`/
`_family_available_map`) ويمرّرها إلى `stock_status_of` (الشارة) و
`filter_by_stock_status` (الفلتر، عبر `annotate_available`/
`_effective_min_expression` — حقنٌ بـ`Case` على معرّفات المنتجات بلا أبٍ، لا
عمود مخزَّن ولا استعلامٌ لكل صفّ). قيمةٌ مركّبة جديدة في الفلتر والتصدير
(`stock_status.FILTER_UNDER_MIN`، «تحت الحدّ الأدنى») تطابق `out_of_stock`
و`low_stock` معاً؛ حالة المخزون فلترٌ على مستوى **الأب** منذ #28 فلا تُسقط
التجميع (خلافاً لمرشِّحات اختيار البراند، #26/#30). `?view=lookup` بلا مساس:
لا يمرَّر إليه `suggested_min_map` إطلاقاً، فيبقى على `min_stock_level` الخام
حرفياً كما قبل #44.

## قواعد لا يجوز كسرها
- **الفرض عبر الوحدة يمرّ من `core.hooks.serial_requirements` لا استيراد `after_sales` (#233)**:
  `effective_serial_mode` هو المكان الوحيد الذي يقرأ الفرض — منتجٌ عليه سياسة كفالة
  `serial` (والوحدة مفعَّلة) يُفرَض `required` على البيع بصرف النظر عن نمط الشركة،
  و`optional` على الأقل على الشراء (لا `required` إلا بنمط الشركة نفسه). النداء
  دفعةٌ واحدة لكل مستند (`core.hooks.serial_requirements(tenant_id, product_ids)`) لا
  نداءً لكل بند. `inventory` لا يستورد `after_sales` مطلقاً — `after_sales/hooks.py`
  يسجّل مزوّده عند `AppConfig.ready()`.
- **رقمٌ تسلسليٌّ غير مسجَّل يُقبل عند البيع ضمن الرصيد غير المرقَّم (#233)**:
  `consume_sales_serials` يسجّل ويستهلك أي رقمٍ جديد بشرط ألا يتجاوز مجموع الجدد
  رصيدَ `quantity_on_hand` (قبل حركة هذا البيع) ناقص الوحدات المُرقَّمة `in_stock`
  حالياً — تجاوزٌ يُرفض بـ400 يسمّي البند والعدد. الرصيد «قبل حركة هذا البيع» **يُحسب
  صراحةً** (`_pre_sale_on_hand`: `quantity_on_hand` منعَشٌ من القاعدة زائد ما صرفته
  حركات `StockMovement` لهذه الفاتورة نفسها) لا اعتماداً على بقاء `product.quantity_on_hand`
  في الذاكرة بلا تحديث — مراجعة #233-r1 طلبت إزالة هذا الافتراض الهشّ رغم عدم رصد
  عطبٍ فعلي منه وقت المراجعة. القاعدة نفسها التي يحكمها `register_existing_serials`
  عبر مساعدٍ مشترك (`_tracked_in_stock_count`)، لا نسخةٌ ثانية منها.
- **إلغاء تتبّع منتجٍ عليه سياسة كفالة `serial` مرفوضٌ في السيريالايزر — والفحص
  يشمل العائلة كلّها لا الصفّ المعدَّل وحده (#233، مراجعة #233-r1)**:
  `ProductSerializer._validate_serial_tracking_toggle` يستشير نفس
  `core.hooks.serial_requirements` قبل قبول `is_serialized: false` — لا استيراد
  `after_sales`، وحذف السياسة وحده لا يُخفِض `is_serialized` (`inventory.services.
  ensure_product_is_serialized`/`ensure_products_are_serialized`، عبر مزامنة العائلة
  فترتفع على الإخوة أيضاً، ولا تُخفَض أبداً من هذا المسار). **الحارس يسأل الخطّاف عن
  المنتج المعدَّل وكل إخوته تحت الأب معاً في نداءٍ واحد**: `is_serialized` حقلٌ أبويّ
  (`FAMILY_FIELD_NAMES`) تُنزِله مزامنة العائلة (`sync_family_from_product` ←
  `_push_family_fields_to_siblings`) على كل الإخوة بعد كل حفظ — فحصٌ يقتصر على
  `self.instance` كان يسمح لبراندٍ شقيقٍ بلا سياسة بإطفاء `is_serialized: false` على
  نفسه، والقيمة تنزل تلقائياً على أخيه المفروض دون أن يمرّ الطلب من حارسه مطلقاً؛
  الرفض الآن يسمّي البراند الشقيق المفروض. مسارات أخرى تُنزل قيماً على صفوفٍ قائمة
  فُحصت ولا تحتاج حارساً مماثلاً: `add_brand_to_family`/`adopt_family_for_product`
  ينسخان قيمةً إلى صفٍّ **جديد** فقط ولا يكتبان أبداً على شقيقٍ قائم، و`merge_products`
  (`MERGE_GUARD_FIELDS`) يرفض أصلاً دمج منتجٍ يختلف `is_serialized` عن الهدف قبل أي
  كتابة — لا يمكنه هيكلياً تغيير القيمة على أي صفّ.
- **وحدةٌ تسلسلية بحالةٍ غير `in_stock` لا تُحذف أبداً (#223)**: `release_purchase_serials`
  (ومستهلِكاه — إلغاء ترحيل فاتورة الشراء، وإلغاء سند الاستلام عبر `void_goods_receipt`)
  يفحص كل حالةٍ غير `in_stock` — `sold` أو `issued` (صُرفت خارج البيع، #223) سواء — لا
  `sold` وحدها، ويسمّي الوحدة وحالتها في رسالة الرفض قبل أي حذف. ومرتجع الشراء القديم
  المجمّع (`legacy_combined`) وحده يستدعي `release_returned_purchase_serials`، الذي يمرّر
  `exclude_returned_supplier=True` فتُستثنى `returned_supplier` من الاختيار أصلاً — لا
  تحجب ولا تُحذف — ويبقى `sold`/`issued` يمنع. أمّا مرتجع الفاتورة (`return_mode='invoice'`)
  فسيريالاته تتحرّك عبر مرتجع الإرسالية (`logistics/domain/goods_returns.py`).
- **`STATUS_DEFECTIVE`** (#245): وحدةٌ حلّ محلّها بديلٌ تحت الكفالة (`swap_sold_unit`) — لا تعود
  للمخزن ولا تُباع، وتحتفظ بـ`sales_line` أثراً؛ `release_sales_serials` يفرّغ `sold` وحدها، و
  `assert_no_defective_units` يمنع إلغاء ترحيل فاتورتها.
- **`STATUS_ISSUED` ليس `STATUS_SOLD`**: `consume_sales_serials`/التخصيص التلقائي FIFO
  للبيع يستعلمان `in_stock` وحدها، فوحدةٌ صُرفت خارج البيع (`issue_serials`، #223) لا
  يخصّصها بيعٌ لاحق أبداً — الفرق حالةٌ لا مجرّد علم.
- **كتّاب الرصيد والكلفة:** يتغيّر `quantity_on_hand` عبر `inventory/services.py` (`record_stock_movement`, `_recompute_product_stock`)؛ ويكتب `avg_cost` هذان أيضاً و`inventory/services.py` (`sync_avg_cost_from_layers`) و`logistics/domain/landed_revaluation.py` (`apply`)، ولمرّةٍ واحدة أمر الصيانة `inventory/services.py` (`repair_zeroed_avg_cost`, `set_owner_avg_cost`). تقفل `record_stock_movement` المنتج داخل `transaction.atomic` وتحفظ لقطات before/after على الحركة.
- **إصلاح الكلفة القديمة:** `inventory/management/commands/repair_zeroed_avg_cost.py` (`Command`) يعاين أو يطبّق `inventory/services.py` (`repair_zeroed_avg_cost`)، ويستثني المنتجات بـ`--exclude` ويضبط كلفة المالك لمنتجات مصفَّرة مسمّاة بـ`--set`، ويعرض حركات الصادر الصفرية دون تعديلها.
- **ترحيل الجرد يقفل صفّه ويُرقَّم من دفتر `stocktake`** (`inventory/services.py` — `post_stocktake`):
  **القفل وإعادة الفحص هما الحارس** — الفحص الأوّلي على `is_posted` لا يكفي (نسخةٌ قديمة
  تمرّ منه)؛ داخل المعاملة يُعاد جلب صفّ الجرد بـ`select_for_update()` ويُعاد فحص `is_posted`
  على الصفّ المقفول، ورصيد النظام لكل بندٍ **سيُرحَّل** يُقرأ من صفوف منتجاته المقفولة في
  المعاملة نفسها (`_lock_stocktake_products` بـ`order_by('pk')` حتى لا يتصادم ترحيلان
  بترتيبَي بنودٍ مختلفين) — لا من `ln.product` المجلوب قبل القفل. والأسطر **المستثناة**
  (غير معدودةٍ بلا «اعتبرها صفراً») لا تُقفل: لقطتها للتدقيق من قراءةٍ مقيَّدة بالشركة بلا
  قفل، وتُكتب بكتابةٍ واحدة مجمّعة (`bulk_update(['system_quantity', 'variance'])`) بدل
  UPDATE لكل سطر — فبندُ نطاقٍ كبيرٍ غير معدود لا يُثقل حلقة الأقفال. **وترتيب الأقفال:
  الجرد ← الشركة/الدفتر ← المنتجات** — الرقم يُؤخذ قبل
  قفل المنتجات لأن إدخال الدفتر يأخذ قفلاً مشتركاً على صفّ الشركة (مفتاح أجنبي في InnoDB)،
  فقفلُ منتجٍ قبله يُغلق الحلقة مع بيعٍ يمسك الشركة وينتظر المنتج (خطأ 1213). الحركة دلتا بينما
  `post_journal` idempotent على `(tenant, reference_type, reference_id)`، فبلا القفل يمرّ
  ترحيلان ويُسوَّى المخزون مرتين بقيدٍ واحد. `stocktake_number` من
  `accounting.services.next_document_number(tenant_id, 'stocktake')` بصيغة `JRD-{n:04d}`؛
  وعند غياب الدفتر يُقفل صفّ الشركة أوّلاً ثم يُعاد الفحص
  ويُزرع آخرُ رقمٍ مستعمل من **أعلى** رقم جردٍ قائم للشركة (`_next_stocktake_number`) فلا
  يتكرّر `JRD-0001` ولا يُنشأ دفتران: `branch=NULL` يُبطل قيد الفرادة على MySQL فالقفل هو ما
  يُسلسِل الزرع. **لا قيد فرادة على `(tenant, stocktake_number)` بعد** — ينتظر فحص تكرارات
  قاعدة الإنتاج.
- **«آخر سعر شراء» خريطةٌ دفعيّة، و«أقلّ شراء (آخر ٥)» مستقلٌّ عنها** (ITEM-PURCHASE-DISPLAY، `core/pricing.py` (`last_purchase_prices_base_currency`)): **أحدثُ** فاتورة شراء **مرحَّلة** لكل منتج (بلا مرتجعات الشراء `is_return=True`، كما في `core/pricing.py` (`resolve_purchase_price`) و`core/pricing.py` (`_purchase_lowest_prices_base_currency`)) — لا الأقلّ ولا متوسطاً وبلا نافذة فواتير — بالعملة **الأساسية**: سعرُ المورد (`_supplier_unit_price`: البند المحمَّل × حصّة المورد في الفاتورة الدولية) محوَّلاً بسعر صرف **سطر** الفاتورة أو فاتورتها (`_src_purchase_rate`). الاختيار مطابقٌ حرفياً لـ`resolve_purchase_price(LAST_PURCHASE)` (الأحدث بـ`-invoice_date, -invoice_id, -id` — فالتاريخ المتساوي يُحسم بمعرّف الفاتورة ثم السطر)، **بلا سقوطٍ إلى `avg_cost`**: منتجٌ بلا شراءٍ مرحَّل يغيب من الخريطة ويعرضه المُسلسِل والواجهة «—». **ولا تُستعمل `purchase_price_list` لهذا العرض**: «آخر شراء» فيها قد يسقط إلى متوسط التكلفة، ورقمُها خامٌّ بعملة الفاتورة لا بالعملة الأساسية. `ProductSerializer` يكسب `last_purchase_price` (قراءةً فقط) من خريطةٍ واحدةٍ في `context` الطلب (`_last_purchase_price_map`) — استعلامان ثابتان للصفحة كلّها لا N+1، **محصوران بصفوف الطلب وحدها** (`last_purchase_price_product_ids` يمرّره العرض: صفحةٌ مكتملةُ العائلات أو منتجٌ مفرد) فلا تمسح قائمةٌ مُرشَّحة ولا `retrieve` بنودَ الشركة كلها، بنفس نمط `_indicative_purchase_price_map`. **والكرت يقرأ الخريطة نفسها** (`product_profile`) فلا يفترق رقمُه عن رقم القائمة. «أقلّ شراء (آخر ٥)» (`indicative_purchase_prices`/`_purchase_lowest_prices_base_currency`) **لم يتغيّر رقمُه ولا نافذته** (`INDICATIVE_PRICE_INVOICE_WINDOW`)؛ وفي جدول الأصناف (`ItemsManagement.tsx`) وتقرير الطباعة يتبع عنوان العمود وقيمته الأساسية إعدادَ الشركة `SalesSettings.product_price_column` عبر `frontend_v2/utils/productPriceColumn.ts`، فيما تسكن الخيارات الأربعة الأخرى داخل `<details>` «تفاصيل السعر» في خليّة الجدول نفسها. ورأسُ الكرت (`ItemForm.tsx`) يعرض خارج كل تبويب: «آخر سعر شراء» · «أقلّ شراء (آخر ٥)» · «متوسط تكلفة المخزون»؛ و`avg_cost` يبقى رقماً تقييمياً مشتقاً من المخزون **لا سعراً للشراء** (وتسميةُ «سعر التكلفة» في النظرة العامة والتبويب والمجاميع صارت «متوسط تكلفة المخزون» مع تصحيح التلميح القديم «المتوسط المرجّح لمشتريات المنتج المرحّلة»). و`ProductLookupSerializer` (منتقي المستندات) لم يُمَس.
- **عمود السعر القابل للاختيار وحقلا الكلفة الدفعيّان (M3-COGS):** يكسب `inventory/serializers.py` (`ProductSerializer`) حقلَي قراءةٍ فقط دفعيَّين على نطاق `last_purchase_price_product_ids` نفسه (بلا N+1، وعند غياب مفتاح النطاق تُحسَب الخريطتان مرّةً واحدةً لكلّ منتجات الشركة في `context` عبر `product_ids=None`، ويعود الحقلان `None` عند غياب الطلب/الشركة في `context`): `inventory_avg_cost` ويُشتقّ دفعيّاً عبر `inventory/fifo.py` (`derived_avg_costs` — مصدر الحقيقة الوحيد الذي تفوّض إليه `derived_avg_cost` أيضاً فلا يقع تباعد تقريبٍ عند الخانة الرابعة، ويعيد `null` عند كميّةٍ مفتوحة `<= 0`؛ وقد وُحِّد `Product.avg_cost` عليه في تذكرة M0)، و`method_cost` ويُحسب حسب طريقة تكلفة المبيعات للشركة عبر `inventory/cogs_method.py` (`tenant_cogs_method`) — فـ`standard` يقرأ `standard_cost`، و`last_purchase` يقرأ من `inventory/cogs_method.py` (`last_purchase_unit_costs`) بتاريخ اليوم، و`fifo`/`avco` أو غياب سعر الطريقة يسقطان إلى `inventory_avg_cost`. وتقود الواجهةُ العمودَ وتقريرَ الطباعة عبر `frontend_v2/utils/productPriceColumn.ts` (`productPriceColumnLabel` و`productPriceColumnHint` و`productPriceValue` و`productPriceDetails`) بقراءة `SalesSettings.product_price_column`.
- **صفّ العائلة المجمَّع يحتفظ بمعنى البراند المرجعي** (ITEM-PURCHASE-DISPLAY): `utils/familyGrouping.ts` (`buildFamilyRow`) يُبقي سعر الصفّ قيمةَ العمود المختار **لأوّل براند** (أصغر معرّف) لا مجموعَ أسعارٍ ولا متوسطَها — الجدول يعرض قيمة العمود المختار للبراند المرجعي للصفّ، ويسمّي تلميحُه (`title`) عنوانَ العمود المختار لذلك البراند وحده، ويسمّي صاحبه صراحةً في «تفاصيل السعر» («الصفّ مجمّع من N براندات — السعر لبراند «X» وحده»)، والطباعة توسمه «براند مرجعي»، فلا يُقرأ رقمُ براندٍ واحدٍ سعراً للمنتج كلّه. لا حسابَ خمسٍ عالميّ ولا مدى أسعارٍ مُختلَق.
- **المنتج المعطَّل (`is_active=False`, T2) يغيب عن قوائم المستندات الجديدة ولا يُحذف ولا يُصفَّر** (زوهو · BC «Blocked» · دفترة · أودو Archive): `ProductViewSet.get_queryset` يفلتر على `action == 'list'` وحده (`_active_status_param`)؛ المستندات القديمة والتقارير وكرت المنتج وشاشات المخزون تبقى تراه، ورصيده يبقى في مجاميع العائلة. **حارس الترحيل (T3)**: مستندٌ مسوّدة يحمل منتجاً عُطِّل **لا يُرحَّل ولا يُؤكَّد ولا يتحوّل** (`core/active_guard.py` — `assert_active_for_posting`؛ مواضعه في `modules/sales.md` و`modules/logistics.md`)، أمّا المرتجعات وتسليم/استلام المرحَّل وحركات المخزون والتحويل والجرد المباشرة فتبقى مسموحة ولا حارس في `record_stock_movement`؛ و`deactivation-impact` يُبيّن للمستخدم تلك المسوّدات قبل التعطيل. الفرق عن `is_for_sale_online` (نشر المتجر) و`is_store_only`: هذا الحقل يخصّ المنتج في كل واجهات المخزون والمستندات. `agent_products` (`/api/agent/products/`) يعرض النشط وحده؛ وفي المتجر `published_products` تحجب نسخة `StoreProduct` من منتجٍ معطَّل و`import_from_inventory` يرفضه (`docs/modules/store.md`). **الواجهة (T4)**: قائمة المنتجات تحمل مرشّح «نشط/غير نشط/الكل» (`status=`) وإيقافاً/تنشيطاً بنافذة تأكيد من `deactivation-impact/` (`useProductActive`)، وكرت المنتج يعرض شريط «غير نشط»؛ والجرد وحركات المخزون والتحويل بين المستودعات وأرصدة المخزون وفلاتر التقارير تطلب `status=all` فيبقى الموقوف فيها ظاهراً بوسم «(غير نشط)»؛ ومحرّرات المستندات القديمة تجلب منتجها الموقوف فرداً (`GET products/{id}/` غير مفلتر) فلا يظهر سطرها فارغاً (`docs/modules/frontend.md`).
- **الكمية موجبة دائماً**: `record_stock_movement` يرفض `quantity <= 0` (`services.py`) — الاتجاه يأتي من `movement_type` لا من إشارة الكمية.
- **الكلفة بطبقات المخزون (#137، M5-2)**: كلُّ واردٍ يُنشئ `StockLayer` بكلفته،
  وكلُّ صادرٍ يستهلك الطبقات المفتوحة تناسبياً في `avco` وبترتيب الورود في غيره (`inventory/fifo.py` (`consume`))
  فيحمل `total_cost` مجموعَ ما استهلكه فعلاً. و**`Product.avg_cost` صار رقماً مشتقّاً
  للعرض** (`derived_avg_cost`: قيمة الطبقات المفتوحة ÷ كميّتها) — **لا مصدرَ كلفةٍ يُبنى
  عليه قيدٌ أو تقرير**. من قرأه ليحسب ت.ب.م أعاد عطبَ «الدفتر يقول رقماً والتقرير يقول
  غيره»: تحت المتوسّط كان الرقمان يتطابقان حكماً، وتحت FIFO يفترقان كلّما عبرت البيعةُ
  طبقتين بسعرين. والاستثناء: عند هدف صفر تُبقي `inventory/services.py` (`sync_avg_cost_from_layers`)
  و`inventory/services.py` (`_recompute_product_stock`) و`inventory/services.py` (`record_stock_movement`) الكلفة السابقة غير الصفرية عند غياب طبقة حقيقية؛ فالطبقات المؤقتة لا تُحسب، ويحتفظ أول بيع سالب بكلفة المنتج القديم، عبر `inventory/services.py` (`_keeps_cost_without_layers`).
- **لقطة تكلفة صرف البيع**: `inventory/services.py` (`record_stock_movement`) يستدعي `inventory/cogs_method.py` (`apply_sale_cogs_snapshot`) لحركة `OUT` بمرجع `SALE` أو `STOCK_ISSUE` فقط. آخر شراء هو أحدث طبقة شراء غير مؤقتة بتاريخ لا يتجاوز الحركة، بتكلفتها الحالية؛ عند غياب السعر يسقط إلى FIFO. بيع AVCO يحمل `cogs_method=avco` و`cogs_cost = total_cost`. إعادة كتابة التكلفة تزامن لقطات FIFO وبيع AVCO، وتترك لقطة AVCO غير البيعية NULL ولقطات standard وlast_purchase الثابتة دون تغيير.
- **أثر استعادة المرتجع**: `inventory/models.py` (`StockLayerRestoration`) يحفظ الطبقة والكمية ولقطة الكلفة وحركة الصرف الأصلية لكل جزء استُعيد عبر `inventory/fifo.py` (`restore_partial`). يعكس `sales/services/flow.py` (`void_delivery_note`) الأثر أيضاً عند إلغاء إرسالية مرتجع مرتبط أو تعديلها عبر `inventory/services.py` (`_undo_layer_restorations`) تحت حارس المرتجع اللاحق نفسه. يعكس `inventory/services.py` (`reverse_stock_movements`) الأثر عند إلغاء الترحيل؛ حارس نقص الطبقة دفاع إضافي لأن `accounting/services.py` (`unpost_document`) يستدعي `find_stock_dependents` ويمنع المستهلك اللاحق أولاً. وحارس ترتيب المرتجعات يمنع إلغاء مرتجع قبل مرتجع لاحق استعاد للمنتج نفسه من مستند البيع الأصلي نفسه؛ ترتيب القفل: المنتجات ثم استعادات المرتجع فالاستعادات اللاحقة ثم استهلاكات الأصل فالطبقات. المرتجع التاريخي اللاحق بلا سجلات استعادة لا يمكن كشفه، والمرتجع القديم بلا سجلات يبقى على سلوك الإلغاء السابق.
- **المرتجعُ للأصول غير AVCO يُفكّ بعكس ترتيب الاستهلاك** (`fifo.restore_partial`): بيعُ ٦٠ استهلك ٥٠ من
  طبقةِ العشرة وعشراً من طبقةِ الستّين؛ ومرتجعُ ١٥ يفكّ العشرَ الغالية أوّلاً ثمّ خمساً
  رخيصة — فتصير حالةُ الرتل **مطابقةً حرفاً بحرف** لما لو بيعت ٤٥ ابتداءً. الردُّ
  بترتيب الاستهلاك نفسِه يترك وحداتٍ من الطبقة الأحدث مستهلَكةً بلا سبب ويقلب كلفةَ
  ما تبقّى. وصفُّ استهلاكٍ يُفكّ جزئياً **تُنقَص كميّتُه ولا يُحذف**، فمرتجعٌ ثانٍ يجد
  ما يفكّه. و`restores_movement` في `record_stock_movement` يقبل حركةً أو قائمةَ حركات
  (مستندٌ واحدٌ قد يُنتج أكثر من حركةٍ للمنتج نفسه).
- في `inventory/fifo.py` (`consume`) و`inventory/fifo.py` (`restore_partial`) نمط AVCO مربوط بكل صادر عبر `inventory/services.py` (`record_stock_movement`): توزيع تناسبي على الطبقات المفتوحة، بالتقريب نزولاً إلى أربع منازل (ROUND_DOWN) وإعطاء الباقي للطبقة الأخيرة والفائض للسابقات رجوعاً؛ وتُردّ أصول AVCO تناسبياً بترتيب الطبقات. يحمل الصادر غير البيعي وسم `avco` بلا `cogs_cost`؛ الصادر غير البيعي في الطرق الأخرى بلا وسم أو لقطة.
- **الثابت: Σ`remaining_qty` − المعلَّقُ المؤقّت = `quantity_on_hand`.** الطبقة لا تحمل
  كميّةً سالبة، فالمخزونُ السالب يُمثَّل بطبقةٍ `is_provisional=True` معلَّقة
  (`original_qty − reconciled_qty`) لا بكميّةٍ سالبةٍ في الرتل.
- **بضاعةٌ قائمةٌ بلا طبقات تُرأب كسولاً وبحيادٍ تامّ** (`backfill_opening_layer`): كلُّ
  صنفٍ في قاعدةٍ سابقةٍ لـ#137 يحمل رصيداً وكلفةً وصفرَ طبقات. فقبل أيّ استهلاك تُنشأ
  طبقةٌ افتتاحيّةٌ بالفرق بكلفة `avg_cost` الجارية وبتاريخ `OPENING_LAYER_DATE` (أقدمِ
  الرتل). **بدونها تُصفَّر كلفةُ الصنف من أوّل بيعة** — تُصنَّف بضاعتُه «غيرَ مغطّاة»
  فتصير طبقةً مؤقّتة تُستهلَك فوراً، فيقسم `derived_avg_cost` صفراً على صفر. وهي محايدةٌ
  على الميزانية بالبناء (كميّة × متوسّط = القيمة الدفتريّة نفسُها)، فلا يلزم تشغيلُ
  `rebuild_fifo_layers` قبل النشر.
- **وإلغاءُ الترحيل يرأب أيضاً لا الترحيلُ وحده** (`_recompute_product_stock`): بعد حذف
  حركات مستند، رصيدٌ لا تغطّيه الطبقات كان يُشتقّ من رتلٍ فارغٍ **صفراً** فيُعاد ترحيلُ
  مبيعاته بكلفة صفر (شركة 6، 16/09/2026). فالرأبُ يمرّ بـ`backfill_opening_layer` نفسِها
  على مرحلتين: اليتيمُ القائمُ بـ`avg_cost` الملتقطة قبل الكتابة فوقه، ثمّ وحداتُ صرفٍ
  أُلغي بلا صفوف استهلاك (سبق FIFO) **بكلفة حركتها** (`_restore_outbound_layers`) —
  عينُ ما يعود لحساب المخزون بحذف قيدها، لا المتوسّطُ الجاري. ويقيس الفجوةَ بعد
  `fifo.restore_partial` فلا يُضاعف ما أُعيد. وإلغاءُ إرساليّة بيع (`void_delivery_note`)
  يردّ إلى الطبقات قبل الحذف كذلك — كان يحذف بلا ردٍّ فيعود الرصيدُ بلا كلفة.
  وعند هدف صفر بلا طبقة حقيقية (غير مؤقتة)، تُبقي `inventory/services.py` (`_recompute_product_stock`)
  و`inventory/services.py` (`sync_avg_cost_from_layers`) و`inventory/services.py` (`record_stock_movement`)
  الكلفة السابقة عبر `inventory/services.py` (`_keeps_cost_without_layers`)، حتى بعد أول بيع سالب لمنتج قديم، لتسعير الطبقة المؤقتة لاحقاً.
- **والعكس: حذفُ وارِدٍ سبق FIFO يقصّ الافتتاحيّة** (`fifo.trim_opening_layers`): بضاعتُه
  بلا طبقة ذابت في الطبقة الافتتاحيّة، فحذفُه كان ينقص الرصيدَ ويترك الطبقاتِ أكبرَ منه.
  يُقصّ الافتتاحيُّ وحدَه وبحدِّ كميّة ذلك الوارد (`_unlayered_inbound_quantities` — و`RETURN_IN`
  مستثنًى لأن المرتجعَ العائدَ لطبقته الأصليّة بلا طبقةٍ خاصّة أيضاً)، ويُنقص `original_qty`
  معه فيبقى الفرقُ = المستهلَك. **وتنقص قيمتُها بكلفة الوارد المحذوف لا بمتوسّطها** — عينُ ما
  يخرج من حساب المخزون بحذف قيده — فتُعاد كلفةُ الباقي منها؛ إلّا أن تحمل صفوفَ استهلاك أو لا
  يبقى منها شيء أو تكون الكلفةُ صفراً/الناتجُ سالباً، فتبقى كلفتُها. وفائضٌ يبقى بعد القصّ
  (سببُه غيرُ وارِدٍ محذوف) يُسجَّل تحذيراً (`FIFO LAYERS EXCEED STOCK`) ولا يُقصّ.
- **الثابتُ يُفحص بأمر** (`manage.py check_fifo_layers [--tenant N] [--apply]`، على
  `fifo.layer_balance_gaps`): يطبع كلَّ صنفٍ طبقاتُه **أكثرُ** من max(الرصيد، 0) (فائض — لا يُصلَح
  آليّاً أبداً: أيُّ طبقةٍ هي الوهميّة يُعرف من الحركات لا من سكربت) أو **أقلُّ** منه (غيرُ مغطّى).
  معاينةٌ افتراضياً؛ و`--apply` (يلزمه `--tenant`) يرأب غيرَ المغطّى وحده بـ`backfill_opening_layer`
  — بلا قيدٍ ولا تغييرٍ في الرصيد أو `avg_cost`. يُشغَّل بعد أيّ تصحيحٍ كبير. وهو غيرُ
  `rebuild_fifo_layers` الذي يُعيد تقييم الطبقات من دفتر الحركات فيُحرّك القيمة.
- **حارسُ «طبقةٌ استُهلكت من خارج المستند» واحد** (`_assert_layers_not_consumed_elsewhere`):
  يمرّ به `reverse_stock_movements` و`logistics.services.void_goods_receipt` معاً.
- **وإلغاءُ وارِدٍ سدّ طبقاتٍ مؤقّتة يردّ السدَّ ويحذف قيدَ فرقه** (`_reverse_provisional_reconciliations`
  ← `fifo.unreconcile`، قبل حذف الحركة): `reconciled_qty` ينقص على الطبقة التي سدّها بعينها
  (من سجلّ `StockLayerReconciliation`)، وقيدُ `STOCK_PROVISIONAL_RECONCILE` بمرجع الحركة يُحذف —
  كان يبقى يتيماً لأن `unpost_document` يحذف قيودَ المستند بأنواعه وحدها، وإعادةُ الترحيل تُطلع
  قيداً ثانياً للفرق نفسه. وسدٌّ جرى قبل السجلّ تُشتقّ كميّتُه من طبقة الوارد (الأصل − المتبقّي −
  المستهلَك) وتُفتح من المسدودات السابقة لطبقته، الأحدثُ أوّلاً — تقريبٌ للبيانات القديمة وحدها.
- **الطبقةُ على مستوى الشركة والمنتج لا المستودع**: `quantity_on_hand` رقمٌ واحدٌ على
  مستوى الشركة، والمستودعُ يُسجَّل على الطبقة **للأثر لا للتقسيم**. طبقاتٌ لكلّ مستودع
  تُنشئ فكرةً ثانيةً للمخزون تناقضه.
- **المخزونُ السالب يُصحَّح بتاريخ وصول البضاعة دائماً** (#136): البيعُ على السالب يأخذ
  آخرَ كلفةٍ معروفة في طبقةٍ مؤقّتة، وحين تصل البضاعة الحقيقيّة تُسدّ الحفرةُ ويُطلَع
  **قيدُ فرقٍ بتاريخ الورود بلا استثناء** — لا فحصَ لفترة البيعة ولا طلبَ فتحِ فترةٍ
  مقفولة، ولا يسقط القيد إلا إذا كان الفرق الإجماليّ وحصّةُ الفروقات صفراً معاً
  (فإجماليٌّ صفريٌّ مع فروقاتٍ غير صفريّة يُرحَّل بلا سطر مخزون، مثلاً مدين ت.ب.م / دائن الفروقات). ويُقسَّم الفرق لكل طبقةٍ في `inventory/fifo.py`
  (`reconcile_provisional`، `ReconcileDetail`) داخل `inventory/services.py`
  (`_post_provisional_reconciliation_diff`) حسب `cogs_method` لحركة البيع: اللقطات الثابتة
  (`inventory/cogs_method.py` (`FIXED_SNAPSHOT_METHODS`)) تذهب إلى
  `inventory/cogs_method.py` (`cost_variance_account_id`)، وسواها إلى ت.ب.م،
  والمخزونُ بالمجموع؛ وغياب الحساب عند فرقٍ ثابتٍ يرفع `ValidationError` ويلغي حركة الورود.
  و`WAREHOUSE_TRANSFER` مستثنىً من التسوية: صافي أثره
  صفرٌ وبلا قيد، فتسويةُ استلامِه لحفرةٍ خلقها صرفُه نفسُه تُصفّر طبقتَه الجديدة.
- **تكلفة البيع والمرتجع**: `sales/services/pricing.py` (`sales_cogs_map`) يجمع لقطة
  `cogs_cost` إن وجدت وإلا `total_cost`. ويعيد `inventory/fifo.py` (`restore_partial`)
  تفصيل الكمية والكلفة لكل حركة أصلية؛ ووجود `cogs_cost` مع `cogs_method` فارغة
  يدل على مرتجع يخلط أصولاً بطرق مختلفة. وتُحفظ لقطة المرتجع في `inventory/services.py`
  (`record_stock_movement`) للطرق الثابتة، فيما يأخذ أصل FIFO أو AVCO كلفة الطبقات المستعادة.
- **المخزون السالب سياسةُ شركةٍ واحدة**: يُرفض الصرف إن `qty_before < quantity` إلا إذا كانت `SalesSettings.negative_stock_policy` = `allow` (الصرف هو الترحيل، فيُمنع عند `save_only` و`block` معاً؛ قاعدة `SalesSettings.policy_blocks`) (`inventory/services.py` (`record_stock_movement`)) — أي أن قرار مخزون يعيش في `sales` لا هنا. **ولا علامةَ تجاوزٍ على المنتج**: كانت `Product.allow_negative_stock`/`ProductFamily.allow_negative_stock` تغلب الإعداد بلا زرٍّ في أيّ شاشة يكشفها — شركةٌ تقول «ممنوع» وأصنافٌ تبيع بالسالب بلا سببٍ ظاهر (قيس على الإنتاج: 1,490 صنفاً من 1,556 وضعها سكربتُ استيراد على الكلّ). حُذف الحقلان (هجرة `0037`).
- **لا تُكتب قاعدة «منخفض/نفذ» في أي مكان آخر** — استورد من `inventory/stock_status.py`.
  ستّ نسخٍ متباعدة هي ما استدعى الوحدة، والسابعة ستتباعد كما تباعدت أخواتها.
- **الاقتراح يُعرَض ولا يُكتب.** `min_stock_level` اليدوي يسبق المقترَح دائماً
  (`effective_min`)، والكتابة لا تحدث إلا عبر `apply_suggested_levels` بفعلٍ صريح.
  ومنتجٌ بلا اقتراح (سجلّ أقصر من `MIN_HISTORY_DAYS` أو بلا مبيعات) **لا يُكتب عليه
  صفر**: «لا أعرف بعد» ليست «لا تطلب أبداً».
- **أرقام «النوع» مجاميعُ أرقام أفراده** لا حسابٌ ثانٍ عليها — كي يساوي مجموع
  التنقيب رقمَ الصفّ (`docs/modules/core.md` — 6.1.1).
- **المنتج يُحفَظ تحت التصنيف المختار حرفياً — بلا اختراع تصنيفٍ فرعي.** كان
  كرت المنتج يُنشئ عند كل حفظٍ يحمل `variant_group` تصنيفاً باسمه ويجعل
  المختارَ أباً له (`_auto_create_group_category`) — إنشاءٌ صامت بمطابقةٍ نصّية
  على الشركة كلها. **حُذفت بلا بديل في task20** (#20): التصنيف الآن **اختياري**
  دائماً، والتجميع وظيفة `variant_group` وحدها كحقلٍ ظاهر يُكتب بقصد — لا صلة له
  بالتصنيف بعد الحذف.
- **لا حقلَ يُعرض ولا يُحفظ.** كان في كرت المنتج نحو 25 حقلاً تُملأ ويُقال
  «تم الحفظ» ولا أثر لها: لا وجود لها في `ProductSerializer.Meta.fields` فيرميها
  DRF بصمت. القاعدة الآن: ما تعرضه الشاشة يصل الخادم، وما لا مكان له يُحذف من
  الشاشة. الحكم بمعيار المنتجات الاحترافية لا بما يسهل: الوحدات المتعدّدة
  والوصف وموقع التخزين وشرائح الأسعار وتجاوزات الحسابات **وُصلت** (بهجرة حين
  لزم)، و«رقم الكتلوج» (بديله `SupplierProduct`) والكميات المجانية ومعادلات
  التصنيع (موديول تصنيعٍ كامل في Odoo لا حقل) **حُذفت**.
- **شرائح الأسعار ليست حقلاً مخزَّناً فحسب**: `core/pricing.py`
  (`resolve_sales_price`) يقرأ شريحة البيع الأولى كمصدره الخامس، فحفظُها من
  الكرت يُدخلها تسعير الفواتير فعلياً. الكتابة المتداخلة تصف **الحالة النهائية**:
  ما ورد يُنشأ أو يُحدَّث بمفتاح `(tier_type, tier_number)` — وهو نفسه قيد
  التفرّد — وما غاب يُحذف. وغيابُ المفتاح كلّه ≠ قائمةٌ فارغة: الأول «لا تمسّ»
  والثاني «امسح»، وبلا هذا التمييز كان كل PATCH لاسمٍ يمسح الشرائح.
- **تجاوز الحساب على المنتج يُفحص بالشركة** (`_validate_account_overrides`)
  كالتصنيف تماماً: الـFK لا يعرف الشركة، فمعرّفٌ من شركةٍ أخرى يُرحّل بيع المنتج
  على دفترٍ ليس دفترها.
- **خوارزمية شجرة التصنيفات نسخةٌ واحدة في الواجهة**:
  `frontend_v2/utils/categoryTree.ts` (`buildCategoryIndex`، `sortCategoryRows`،
  `descendantIds`، `categoryPathLabel`، `eligibleParents`). أربع نسخ متباعدة هي
  ما استدعى الوحدة، واختلافها كان يظهر عند الحالة الحدّية: التصنيف اليتيم يبقى
  جذراً قابلاً للاختيار في واحدة ويختفي من الشجرة في أخرى.
- **المصطلح — ثلاث طبقات لا اثنتان (T-PRODUCT، يَنسخ قرار T-ITEMS M2)**:
  «تصنيف» = فئةٌ في الشجرة (`Category`) · «صنف» = العائلة/الموديل
  (`Product.variant_group`) · «منتج» = السجلّ القابل للبيع (`Product`). كان
  «صنف» يسمّي السجلَّ نفسه و«النوع» يسمّي عائلته، فلم يبقَ اسمٌ للطبقة الوسطى
  وصار كلُّ حديثٍ عن الهرمية غامضاً. الترتيب الآن يطابق فصل Odoo بين
  `product.template` والمتغيّرات.
- **تعديل المنتج من المستند: معالِجٌ واحد بنصفين.** لكل محرّر مستندٍ
  `applyProductUpdate` واحدة تُمرَّر بنفس المرجع إلى `ItemQuickEditModal`
  و`ProductCardModal` (عبر `onProductSaved`) — فالقلم والبطاقة يسلّمان نفس
  الحمولة لنفس المعالِج. النصفان: **الكتالوج** (تجاوزُ الصفّ لا إلحاقُه — إلحاقٌ
  مشروطٌ بالغياب يُسقط كلَّ منتجٍ موجود، أي كلَّ ما يمسّه التعديل) و**السطور**
  (إعادة تطبيق الاسم حيث يكون ملتقَطاً نسخةً على السطر: الشراء وعرض السعر؛
  محرّر البيع يقرأ من `productsById` فلا يحتاجه).
  حرّاسه: `frontend_v2/e2e/product-quick-edit-propagation.spec.ts` — ويُثبِّت
  مسارَ جلب الكتالوج على الاسم القديم كي يقيس الآلية المحلية لا الجلب الثقيل.
- **اسم المنتج في جدول المنتجات يُحرَّر في مكانه** (`ItemsManagement`): نقرتان
  أو F2، حفظٌ متشائم عبر `dirtySimplePayload` نفسها (لا مسار حفظٍ ثانٍ)،
  والنقرة المفردة لا تنقُل — وإلّا كان قولُ «ليس رابطاً» كذباً.
- **ولا اسمَ منتجٍ بشكل الرابط في شاشةٍ أخرى** (`StockLevelsPage`): «أرصدة
  المخزون» كانت تعرض الاسم زرّاً أزرقَ مسطَّراً يَعِد بالانتقال ولا يفتح طريقاً
  للتعديل. صار نصّاً، ووجهتاه أيقونتان صريحتان بجانبه — قلمٌ يفتح
  `ItemQuickEditModal` (نفس نافذة المستند والبطاقة، لا مسار ثالث) وسهمٌ يفتح
  حركة المخزون في تبويب مستقل. والترقيع بعد الحفظ **حقول الاسم وحدها**: صفّ هذه
  الشاشة يحمل الرصيد والمحجوز والقيمة، وهي محسوبةٌ لا يعيدها ردّ التعديل.
- **تعريف «الوضع البسيط» نسخةٌ واحدة**: `frontend_v2/utils/itemSimpleFields.ts`
  (`simplePayload`، `dirtySimplePayload`) يستعمله التحرير السريع والإنشاء السريع
  وتعديل الاسم في مكانه (`ItemsManagement`). ثلاث شاشات تبني حمولتها بيدها = ثلاث
  حمولات متباعدة، وقد كان ذلك حاصلاً: الإنشاء السريع يرسل وحدة القياس باسمٍ ليس
  في العقد فتُبتلع.
  **و`brand` من حقوله (B2)**: حقلُ صفٍّ تعرفه النافذتان السريعتان وتعديلُ الاسم
  في مكانه (يُقرأ من الصفّ فيبقى كما هو في حمولة الفرق)، ويُحرَّر في النافذتين
  بمنتقٍ واحد (`ValuePicker`)، وفي الكرت الكامل من «بيانات عامة»؛
  و`dirtySimplePayload` لا يُصدره إذا تغيّر الاسم وحده. و`ValuePicker` لا يكتب
  فراغاً على القيمة القائمة: «+» يحفظ السابقة و«إلغاء» يردّها، وما يُكتب يُحفظ
  حيّاً حتى لو ضغط المستخدم «تخزين» بلا «✓».
- **شجرة التصنيفات لا تقبل حلقة**: `CategorySerializer` (`_validate_parent`) يرفض
  أن يكون الأب العقدةَ نفسها أو أحدَ أحفادها أو تصنيفاً من شركة أخرى، ويرفض الاسم
  الفارغ. الحلقة تُدوِّر كلّ من يمشي الشجرة، ومجموعةُ `seen` في القارئ الناجي
  تُخفيها ولا تمنعها — فالمنع عند الكتابة.
- **التصنيف محدِّدٌ يعني شجرته** أينما ظهر: فلتر `?category=` وكرت المجموعة كلاهما
  يمرّ بـ`category_descendant_ids`. كان الأول exact-id والثاني شجرةً، فتصنيفُ أبٍ
  يعرض «لا منتجات» بينما كرته المجمّع يعدّ المئات.
- **`RETURN_IN` بلا تكلفة يأخذ المتوسط الحالي** كي لا ينحرف WAC (`inventory/services.py` (`record_stock_movement`)).
- **عكس الحركات محصور بالمستند**: `reverse_stock_movements` يفلتر بـ`(tenant, reference_id, reference_type ∈ types)` ثم يُعيد احتساب كل منتج متأثر (`inventory/services.py` (`reverse_stock_movements`)) — فلا تُمَسّ حركات مستند آخر.
- **`Product.avg_cost` في وقت التشغيل هو متوسط الطبقات المفتوحة مع استثناء غياب الطبقات الحقيقية غير المؤقتة (M0):** كُتّاب وقت التشغيل لـ`Product.avg_cost` (كل حركة، والاستلام، وإعادة تقييم التكلفة المستوردة، ومساعد/أمر المزامنة) هم `inventory/services.py` (`record_stock_movement`)، و`inventory/services.py` (`_recompute_product_stock`)، و`logistics/domain/landed_revaluation.py` (`apply`)، و`inventory/services.py` (`sync_avg_cost_from_layers`) — وكلّهم يضبطونه على `inventory/fifo.py` (`derived_avg_cost`). وأُزيلت `apply_purchase_cost_model`/`set_avg_cost_from_purchases` ومواضع استدعائهما. وتبقى `inventory/services.py` (`product_cost_breakdown`) لنقطة تفصيل التكلفة، ويصلها بند الفاتورة الدولية المرحّلة بقيمته في المخزون (`logistics/services.py` (`posted_goods_line_costs`): بالعمولة والرسوم المرسملة) عبر `core/hooks.py` (`purchase_line_costs`) الذي تملؤه `logistics/apps.py` (`LogisticsConfig`)، فلا يستورد inventory خدماتِ logistics (عقد import-linter 3). ولمزامنة القائم يُشغَّل `inventory/management/commands/sync_avg_cost_from_layers.py` (`Command`) الذي يتخطّى الرصيد غير المغطّى بالطبقات (`skipped_uncovered`) حفاظاً على كلفة `inventory/fifo.py` (`backfill_opening_layer`). وفي الجرد (`inventory/services.py` (`post_stocktake`)) يأخذ قيد العجز `total_cost` حركة `ADJUST_OUT`، وتأخذ حركة الفائض `ADJUST_IN` كلفة `avg_cost` إن كانت موجبة وإلا `inventory/services.py` (`_last_layer_unit_cost`) وإلا صفراً وتُقيّد بـ`total_cost` الحركة. وتطبّق `inventory/services.py` (`sync_avg_cost_from_layers`) و`inventory/services.py` (`_recompute_product_stock`) و`inventory/services.py` (`record_stock_movement`) استثناء إبقاء الكلفة السابقة غير الصفرية عند هدف صفر لمنتجٍ لا تبقى له طبقة حقيقية غير مؤقتة، ومنها أول بيع سالب لمنتج قديم عبر `inventory/services.py` (`_keeps_cost_without_layers`)، لأنها الكلفة الوحيدة المعروفة لتسعير الطبقة المؤقتة التالية، وتُرجع المزامنة الحالة `skipped_no_layers`.
- **أنواع مراجع `StockMovement` تشمل `GOODS_RETURN` («مرتجع إرسالية») و`PURCHASE_RETURN` («مرتجع شراء قديم مجمّع»):** أُضيف `GOODS_RETURN` إلى `inventory/models.py` (`StockMovement.REFERENCE_TYPES`) وإلى `StockMovement.LOCAL_REFERENCE_TYPES` (فمصدره `local` كـ`PURCHASE_INVOICE`/`GOODS_RECEIPT`) وإلى `inventory/services.py` (`_REFERENCE_LABELS`) وإلى `accounting/serializers.py` (`SOURCE_LABEL_MAP`)، وأُضيف `PURCHASE_RETURN` إلى `inventory/models.py` (`StockMovement.REFERENCE_TYPES`) (هجرة `inventory/migrations/0049_alter_stockmovement_reference_type.py`) وإلى `inventory/services.py` (`_REFERENCE_LABELS`) لحركات `RETURN_OUT` للمرتجع القديم المجمّع (مرتجع الفاتورة لا يحرّك المخزون). وتقرير حركة المخزون `core/reports/inventory.py` (`_stock_movements`) يعرض عمود `reference` عبر `get_reference_type_display()` ويدعم فلتر `reference_type` من خيارات `StockMovement.REFERENCE_TYPES`. كما أُضيف للوحدات المُرقَّمة في `inventory/models.py` (`ProductSerial`) حالة `STATUS_RETURNED_SUPPLIER` (`returned_supplier` / «مُرجعة للمورد») وحقلا `warehouse` و`returned_by_grr_line` في `inventory/migrations/0048_productserial_returned_by_grr_line_and_more.py`: `ProductSerial.warehouse` هو **آخر مستودع معروف** للوحدة (يُضبط عند الاستلام وعند مرتجع الإرسالية، ولا تحدّثه التحويلات بين المستودعات لأنها كميةٌ لا تسلسلية). فترحيل مرتجع الإرسالية عبر `inventory/serials.py` (`return_goods_serials`) يقبل السيريل الصريح دون اشتراط تطابق مستودعه المسجّل، وعند الاختيار التلقائي يرتّب المرشّحين (وحدات إرسالية سطر المرتجع أولاً ← ثم بلا رابط ← ثم إرسالياتٍ أخرى، ثم مستودع السطر ← ثم `NULL` ← ثم غيره، الأحدث أولاً) ويضبط `warehouse` على مستودع السطر، وإلغاؤه عبر `inventory/serials.py` (`restock_goods_return_serials`) يعيد حصراً الوحدات المرتبطة بـ`returned_by_grr_line` إلى `in_stock`، واستلام رقم `returned_supplier` لاحقاً يُرفض في `inventory/serials.py` (`apply_purchase_serials`) ما لم يُمرَّر `reactivate_returned=True`، وعند إعادة التفعيل يبقى `returned_by_grr_line` كما هو ويُعدّ الرقم «مرتجعاً الآن» بحالته `returned_supplier` وحدها. ويُكشف القرار للمستخدم عبر علم `reactivate_returned_serials` في `logistics/views/invoices.py` (`PurchaseInvoiceViewSet.receive`) و`logistics/views/goods_receipts.py` (`GoodsReceiptViewSet._apply`) بمحلّلٍ منطقيٍّ صارم واحد `logistics/views/invoices.py` (`parse_strict_bool`، يشاركه علم `post` لمرتجع الإرسالية): `true`/`false` (قيمةً منطقية أو نصّاً) وإلا 400، وغيابه = `false` فيُرفض الرقم المرتجع برسالةٍ تسمّيه وتطلب إعادة تفعيل صريحة (`_assert_serials_free` مصدر القاعدة الوحيد). وتُسجّل كل وحدةٍ تُستلم أو يُعاد تفعيلها سطرَ إرساليتها في `received_by_receipt_line`، فإلغاء الإرسالية عبر `logistics/services.py` (`void_goods_receipt`) يمرّر `receipt_line_ids` لـ`release_purchase_serials` فيختار بثلاث خطوات لا الأحدث للبند عشوائياً: (1) وحدات هذه الإرسالية تحديداً، (2) ثم للباقي من العدد غير المربوطة التي ما زالت `in_stock` (بيانات ما قبل الحقل)، (3) ثم إن بقي نقص غير المربوطة بأي حالةٍ أخرى (مُباعة أو مصروفة) عدا ما يحبسه مرتجع إرسالية (`returned_by_grr_line`)، فيسمّيها الحارس ويرفض الإلغاء. وما بقي بعدها نقصٌ مشروع (الرقم اختياري) يُسجَّل تحذير `release_purchase_serials shortfall` ولا يمنع — للأصناف التي لها وحداتٌ مرقّمة فقط، فالصنف بلا أي وحدةٍ مرقّمة لا يُسجّل شيئاً. ومسار الاستلام التلقائي مع الترحيل `logistics/views/invoices.py` (`PurchaseInvoiceViewSet._post_grn_and_receive`) يستدعي `apply_purchase_serials` بعد إنشاء إرساليته التلقائية فيربط كل وحدة بسطرها (بمطابقة `GoodsReceiptLine.movement`) كالاستلام المؤجَّل. وإلغاء استلامٍ أعاد تفعيل رقمٍ (`release_purchase_serials`) يعيده إلى `returned_supplier` لا يحذفه (مسار مرتجع الشراء الفاتورة يمرّر `restore_reactivated=False` فيحتفظ بسلوكه). وفحص إلغاء مرتجع الإرسالية للأرقام يسبق `unpost_document`.
- **الوحدة المُرقَّمة تُستهلَك بترحيل البيع لا بخروجها**: `consume_sales_serials` يتخطّى البند الذي استُهلكت وحداته فعلاً فإعادة الترحيل idempotent؛ والمختار صريحاً يجب أن يكون `in_stock` ولنفس المنتج وإلا رُفض (`serials.py` — `consume_sales_serials`).
- **«إجباري» في البيع يعني الاختيار لا التخصيص**: التخصيص التلقائي FIFO حكرٌ على `optional`؛ تحت `required` يجب أن يحمل كل بند تسلسليٍّ أرقاماً بعدد كميته، وإلّا رُفض الترحيل **قبل أي كتابة** (`serials.py` — `assert_sales_serials_declared`، مُستدعى من `sales/services/flow.py` — `post_sales_invoice`)، و`consume_sales_serials` خط الدفاع الثاني. السبب: FIFO يقول «خرجت أقدم وحدة» لا «خرجت هذه الوحدة»، فمطالبةُ كفالةٍ لاحقة تُطابَق برقمٍ لم يره أحد على العلبة. مخرج المخزون القديم بلا أرقام هو `register_existing_serials` من كرت المنتج، والرسالة تسمّيه.
- **مرجع البيع لا يمحو أثر البيع، وإلغاءُ ترحيله يعكسه** (`serials.py` — `restore_returned_sales_serials`/`revert_returned_sales_serials`): المرجع يعيد الوحدة `in_stock` ويُبقي `sales_line` على بند البيع الأصلي ويسجّل بندَه في `return_line`. **الوحدة المرتجعة تُسمّى لا تُخمَّن (#222):** `line.serials` هو الجواب على «أيُّ وحدةٍ رجعت»، مُتحقَّقاً أنها مُباعة على الفاتورة الأصلية ولنفس المنتج، وإجبارياً تحت `required` (`assert_sales_return_serials_declared`، مُستدعاة من `sales/services/flow.py` — `post_sales_invoice`) — والترتيب يبقى احتياطاً لـ`optional` وحده. إلغاءُ ترحيل المرجع (`sales/views.py` — `unpost_invoice`) يعيد تلك الوحدات «مُباعة» على بيعها الأصلي؛ ووحدةٌ تحرّكت بعده — بِيعت ثانيةً أو انفصلت عن بند بيعها الأصلي — تُسمّى ويُرفض الإلغاء بـ400 (مرآة حارس `release_purchase_serials`). **الحالة هي ما يُسمّي الزبون لا الرابط**: `_serial_row` و`after_sales/services.py` (`warranty_coverage`) لا يعرضان بيعاً ولا زبوناً لوحدةٍ `in_stock`، وبطاقةُ كفالتها تنتهي بواقعةٍ (`after_sales/services.py` — `on_sales_return_posted`) لا تبقى «سارية». **حدودٌ معلومة:** مرجعٌ رُحِّل قبل وجود `return_line` بلا أثر، فإلغاءُ ترحيله يترك وحداته في المخزن ولا يُعيدها تخميناً؛ ومرجعٌ ثانٍ على بيعٍ لاحقٍ للوحدة نفسها يكتب `return_line` فوق الأوّل، فإلغاءُ ترحيل الأوّل بعدها لا يرى تلك الوحدة.
- **`_serial_row` هو المصدر الواحد لرحلة الوحدة** (`serials.py`): بطاقة المنتج
  وشاشة الوحدات وحلّال المسح (`core/scan.py`) يقرؤونه جميعاً، والمسح **يُثريه**
  بالكفالة والصيانات وسعر الشراء ولا ينسخه — استعلامٌ ثانٍ هنا كان سيتباعد عنه
  بعد أول حقلٍ يُضاف هناك. والإثراء يُحسب **مرّةً للرقم لا مرّةً لكل وحدة**: كل
  الوحدات المطابقة تحمل الرقم نفسه (به طابقت)، فحسابُه داخل الحلقة كان N+1.
- **رقم المنتج عند المورّد جدولُ ربط لا حقل على المنتج** (`SupplierProduct`): المنتج الواحد يأتي من أكثر من مورّد ولكلٍّ ترقيمه — وهو ما استقرّ عليه Odoo (`product.supplierinfo.product_code`) وNetSuite (`itemvendor.vendorCode`). **ولا يُحشَر رقمٌ في `name_en`** (معناه اسم المنتج بالإنجليزية)؛ النقل من الحشوة القديمة عبر `migrate_supplier_sku_from_name_en` وهو معاينةٌ بلا `--commit`. البحث يشمل الرقم (`ProductViewSet.search_fields`)، ويصل منتقي بنود المستندات عبر `supplier_codes_text` في عقد `view=lookup` وحده — العقد الكامل لا يحمله. و**لقطةُ الرقم على المستند تبقى في `logistics.PurchaseInvoiceItem.catalog_number`**: البيانات الرئيسية تتغيّر والمستند المرحّل لا يتغيّر معها.
- **الترقيم يصف مخزوناً قائماً ولا يخلقه**: `register_existing_serials` سقفه رصيد المنتج ولا يُنشئ حركة مخزون ولا قيداً (`serials.py:247-259`).
- **التحويل بين المستودعات بلا قيد محاسبي** — صافي أثره على إجمالي الشركة صفر (`inventory/models.py` (`WarehouseTransfer`)). يقيّم `inventory/services.py` (`post_warehouse_transfer`، `unpost_warehouse_transfer`) الوارد بكلفة الصادر الفعلية عند الترحيل وعكسه، فلا ينشأ أو يضيع من القيمة إلا فرق تقريب Q4.
- **`ProductFamily` (المنتج، الأب) لا يحمل رقماً أبداً** (task20، #17): لا رصيد،
  لا تكلفة، لا FK من حركةٍ أو بند مستند. أي مجموعٍ على مستوى المنتج (رصيدٌ كلي،
  تكلفةٌ مرجَّحة…) يُشتقّ عند القراءة من `brands` (`Product.family` معكوساً) —
  تخزينُ رقمٍ هنا يكرّر العطب الذي بُني هذا النموذج ليمنعه.
- **كل مسار إنشاء منتجٍ في الخادم يمرّ بـ`create_product_with_family` وحدها**
  (`inventory/services.py`): تُنشئ الأب وبراندَه الضمنيّ معاً ذرّياً. مسارا
  اليوم — `ProductSerializer.create` و`logistics.services.materialize_quotation_draft_parties`
  — كلاهما يستدعيها؛ مسارٌ ثالثٌ ينشئ `Product` مباشرةً يُسرّب براندًا بلا أبٍ فوقه.
- **قاعدة التعايش الانتقالية** (`resolve_family_field`): حقول #9 «على المنتج»
  (التصنيف، الوحدة، حدّا التجديد، طبيعة الصنف، الحسابات الستّة) فيزيائياً لا
  تزال أعمدةً على صفّ `Product` أيضاً — تُنسَخ إليه دفاعياً عند الإنشاء عبر
  `create_product_with_family` كي لا ينكسر مستهلكٌ قائم يقرأ منها مباشرةً. لا
  تُحذف تلك الأعمدة، ولا تُبنَ فرادةُ `(family, brand)` على فهرسٍ شرطي (MySQL
  لا يدعمه) — لا فرادة من هذا النوع في هذا النطاق أصلاً.
- **إلحاق براندٍ بأبٍ قائم مختلفٌ عن إنشاء منتجٍ جديد** (task21، #21):
  `add_brand_to_family` — لا `create_product_with_family` — هي الأداة، لأن
  الأخيرة تصنع أباً **جديداً**. أوّل براندٍ صريح تحت أبٍ لا يزال بلا اسمٍ على
  برانده الضمني (`Product.brand` فارغ) **يُسمّيه بتحديث صفّه القائم**، فيرث
  رصيده وتكلفته وحركاته وفواتيره كاملةً — لا صفّاً جديداً فارغاً بجانب رصيدٍ
  قديم. الثاني فصاعداً يُنشئ صفّاً جديداً تحت **نفس** الأب برصيدٍ وتكلفةٍ
  مستقلَّين (صفر). بلا حركة مخزون ولا قيد محاسبي في الحالتين.
- **الضمّ الجماعي يعيد ربط `family` فقط — بلا حركة مخزون ولا قيد محاسبي، ولا نقل
  رصيدٍ بين براندات** (task24، #13/#24): `merge_products` يُمنع فقط عند اختلاف
  الوحدة أو `is_serialized` (مقارنةً عبر `resolve_family_field`) — هذان فقط،
  بلا موانع مخترَعة؛ الحقول الأخرى (التصنيف، السعر، التكلفة، SKU، الباركود)
  تبقى كما هي. **الاسم يُطبَّع لا يُترَك مختلفاً**: القرار المسجَّل على #24
  يعكس أن `_push_family_fields_to_siblings` (#23) كانت ستُطبّعه صامتاً في أول
  تعديلٍ لاحق أصلاً — فالتطبيع الفوري تحت نظر المستخدم أفضل من مفاجأةٍ لاحقة،
  والسبب الأصلي لمنع لمس الاسم في #13 (بند فاتورة البيع بلا لقطة اسم) ارتفع
  فعلاً بعد `SalesInvoiceLine.name_snapshot` (#18). `brand` يتغيّر فقط إن
  مرّره المستخدم صراحةً — بلا اقتراحٍ آلي إطلاقاً. كل ضمٍّ يسجَّل في
  `ProductMerge.snapshot` (الحالة قبل الضمّ لكل براند)، و`undo_product_merge`
  يعيدها حرفياً — الأب القديم لا يُحذف عند الضمّ فيبقى موجوداً للتراجع إليه،
  لكنه **يُحجب عن كل قراءة** (`ProductFamilyViewSet.get_queryset`/`check-name`،
  `brands__isnull=False`) — «منتجٌ بلا براندات» يبقى بلا مكانٍ في النموذج (#20)
  حتى وهو صفٌّ حيّ.
  **دلتا ٢ — الهدف براندٌ كباقي البراندات**: بعد أن يتوحّد الاسم، البراند وحده
  يميّز الصفوف في المنتقي («اسم المنتج (البراند)»، `product_display_name`) —
  فترك الهدف بلا وسيلةٍ لتسميته من داخل الضمّ كان يُنتج صفّاً بلا تمييز. لذلك
  `brands[target_product_id]` يُطبَّق على الهدف نفسه أيضاً (منفصلاً عن حلقة
  الإخوة `others` — الهدف لا يدخل `moved`/`merged_product_ids` لأن أباه لا
  يتغيّر، لكن لقطته قبل التعديل تدخل نفس `snapshot` العام فيعيدها `undo_product_merge`
  بلا أي كودٍ إضافي). **الواجهة**: `ItemsManagement.tsx` (زر «ضمّ منتجات») يفتح
  وضع تحديدٍ يُظهر عمود اختيارٍ في `GroupedItemsTable.tsx` (`selection` prop) —
  صفوف المنتج المفرد فقط، لا صفوف التصنيف ولا ملخّص مجموعةٍ مطويّ (معرّفه
  مرجعيٌّ لا يمثّل كل أعضائها). `MergeProductsModal.tsx` يعرض معاينةً كاملة قبل
  أي طلبٍ خادمي — من سينتقل تحت أيّ هدفٍ **يختاره المستخدم صراحةً بلا افتراضٍ
  مسبق**، وأن أسماءهم ستُطبَّع، ولكل مرفوضٍ سببه — عبر دالّةٍ خالصة
  (`utils/productMerge.ts` — `buildMergePreview`، مُختبَرة بـ`node --test`) لا
  منطقٍ داخل المكوّن. كل صفٍّ يحمل حقل براندٍ (الهدف كأي عضوٍ آخر) مُعبَّأً
  بالبراند الحالي وفارغاً غير ذلك — بلا أي تخمين؛ و`findBrandCollisions`
  (نفس الملف) تحذّر — لا تمنع — من صفوفٍ ستنتهي ببراندٍ واحدٍ لا يميّزها
  (فراغين معاً أيضاً) قبل أي طلبٍ للخادم. بعد النجاح بانرٌ يحمل زرّ «تراجع»
  يبقى ظاهراً حتى يُغلَق المستخدم أو يتراجع — لا توستاً عابراً كالباقي.
- **عقد المنتقي (`ProductLookupSerializer`، `view=lookup`) يحمل `family_id`/`family_name`** (#22):
  حقلان فقط — العقد الضيّق مقصود ومقيسٌ (609ك/331مِلّي على 1490 منتجاً). المنتج
  (الأب) نفسه **لا يظهر أبداً** كصفٍّ في هذا العقد بنيوياً — هو مبنيٌّ فوق `Product`
  (البراند) لا `ProductFamily`. «اسم المنتج (البراند)» في المنتقي والطباعة يأتي
  من `display_name` (`product_display_name`) الموجودة أصلاً — لم تُبنَ لهذه
  التذكرة. (#41 عمّم استعمالها لاحقاً خارج `inventory`: بند الإرسالية وفاتورة
  الشراء في `logistics`، بنود المبيعات والمرتجع والتسليم في `sales`، والكفالة
  وأمر الصيانة وتقاريرهما في `after_sales` — كلها كانت تعرض `str(product)`،
  وهي البراند وحده الذي يميّز إخوة الأب الواحد.) `family_name` يُقرأ عبر
  `select_related('family')` على queryset
  `ProductViewSet` — بلا هذا الجلب صار استعلاماً لكل صفّ. كما يحمل `ProductSerializer` (ومنه `ProductLookupSerializer`) حقل القراءة فقط `cogs_method_unit_cost` (M2-COGS: قيمة `standard_cost` أو `_last_purchase_unit_cost_map` بصيغة Q4 عندما تكون طريقة الشركة في `FIXED_SNAPSHOT_METHODS`، و`None` عند غيابها أو في `fifo` أو بلا سياق شركة — بلا سقوط إلى `avg_cost` في الخادم).
- **قاعدة مطابقة اسمٍ واحدة لاقتراح «هذا موجود»** (task21): `find_by_normalized_name`
  (فوق `normalize_product_name`) — تطبيعٌ إملائي عربي (تشكيل/تطويل/مسافات/
  ألف-همزة/ألف مقصورة/تاء مربوطة) **بلا مطابقة صوتية** (سامسونج ≠ سامسونغ عمداً).
  موضعان يستدعيانها لا نسخةٌ ثانية: `product-families/check-name/` و
  `logistics.services.materialize_quotation_draft_parties`.
- **مطابقةٌ واحدة (شاشة التسجيل) تُمسَح بـ`find_by_normalized_name`، ومطابقاتٌ
  كثيرة داخل حلقة (تجسيد عرض المورّد) تُبنى فهرساً مرّةً بـ
  `build_normalized_name_index` قبل الحلقة لا داخلها** — التطبيع العربي
  بايثونيٌّ حتماً (لا SQL يوحّد الألف/الهمزة والتشكيل)، فمسحٌ لكل بند كان
  يحمّل أصناف الشركة كاملةً لكل سطر (74,500 صفّاً على عرضٍ بخمسين بنداً وشركةٍ
  بـ1490 صنفاً). يحرسه `logistics/tests/test_quotation_draft_parties.py`
  (`QuotationMaterializationScanTest`) بعدّ استعلامات المسح، لا بقياس زمن.
- **`product_profile` يكشف `family_id`** (task21): كرت المنتج في الواجهة
  (`ItemForm.tsx`) يحتاج أب المنتج المفتوح ليعرض «أضف براند إلى هذا المنتج» —
  `ProductSerializer` لا يحمل `family` أصلاً، فأُضيف الحقل لناتج `product_profile`
  بدل توسيع عقد المنتج الكامل (أثرٌ أضيق).
- **أفعالُ البراند في الواجهة قاعدةٌ واحدة**: `frontend_v2/utils/brandActions.ts` — `brandTargetOf`
  (الأبُ أوّلاً وإلّا صفُّ المنتج: هدفُ `add-brand`)، `createProductWithBrands` (منتجٌ جديدٌ بعدّة براندات:
  الأوّلُ مع الإنشاء والباقي بالتتابع، وفشلُ براندٍ يُسمّى لا يُبتلَع)، و`attachBrandToExisting` (الإنشاءُ السريع
  من مستندٍ باسمٍ موجود: براندٌ تحته ثمّ **الصفُّ الكامل** للمستدعي، لا ردُّ `add-brand` المختصر). واقتراحُ
  «هذا موجود» في `frontend_v2/hooks/useProductNameOffer.ts` يتقاسمه كرتُ المنتج (`ItemForm.tsx`) ونافذةُ
  الإنشاء السريع (`ItemQuickCreateModal.tsx`). **ومنافذُ الإضافة كلُّها مشروطةٌ بـ`inventory.item.manage`**
  (شرطُ `products/add-brand/` نفسه): زرُّ «+ براند» في الشريط وفي صفّ الجدول، واقتراحُ «هذا موجود» في
  الشاشتين — يُخفى الفعلُ ويبقى التنبيهُ بأنّ الاسم مسجَّل؛ و**براندٌ واحدٌ عند الإنشاء** لغير المالك
  (الباقي كان يُنشئ المنتج ثمّ يفشل بـ403).

## الاختبارات المهمة
| الملف | ما يغطيه |
|---|---|
| `sales/tests/test_sale_return_unpost_layers.py` | عكس استعادة المرتجع، الحارسان وترتيب المرتجعات، السلوك التاريخي وإعادة الترحيل، وإلغاء ترحيل AVCO وإعادة ترحيله بالطريقة الحالية وإلغاء ترحيل مرتجعه |
| `core/tests/test_reports_stock_dimension.py` | تقرير «حركة المخزون حسب بُعد»: المحاور الخمسة، والتنقيب الذي يطابق مجموعُه رقمَ الصفّ |
| `core/tests/test_reports_family_rollup.py` (#26 + دلتا) | صفٌّ واحد للمنتج في أربعة تقارير، متوسط تكلفةٍ مرجَّح يفشل مع البسيط، مجموع التنقيب = رقم الصفّ، منتجٌ بلا أبٍ بلا تغيير، ثبات عدد الاستعلامات، عزل الشركات؛ ودلتا: عائلةٌ بحدٍّ منحرفٍ بين الإخوة (متاح العائلة كاملاً لا نصيب البرند المُنذِر، والتنقيب يسرد المتوفّر أيضاً)، وفلتر `product` يعيد صفّ براندٍ حقيقياً لا عائلةً منقوصة |
| `inventory/tests/test_fifo_engine.py` | محرّك الطبقات: مثال المالك (٥٠ بـ١٠ ثمّ ٢٠ بـ٦٠)، عبورُ طبقتين، الردُّ الدقيق، حارسُ التآكل بعشر دورات، نفادُ الرتل بلا استثناء، عزلُ الشركات، واستعلامٌ واحد للقيمة، واختبارات صرف AVCO وردّه التناسبي |
| `inventory/tests/test_fifo_movements.py` | الالتحام بـ`record_stock_movement`: الكلفةُ من الطبقات لا من المتوسّط، الردُّ عبر `reverse_stock_movements`، حارسُ حذفِ طبقةٍ استُهلكت، الطبقةُ المؤقّتة، و`restores_movement`، وسقف استعلامات AVCO لخمسين بنداً |
| `inventory/tests/test_legacy_stock_backfill.py` | **بضاعةٌ قائمةٌ بلا طبقات**: أوّلُ بيعةٍ لا تُصفّر الكلفة، الطبقةُ الافتتاحيّة محايدةٌ وأقدمُ الرتل وغيرُ مؤقّتة (فلا قيدَ فرقٍ وهميّ)، والثابتُ يصمد عند السالب الحقيقيّ |
| `inventory/tests/test_unpost_provisional_reconciliation.py` | إلغاءُ وارِدٍ سدّ مؤقّتة: الطبقةُ تعود معلَّقةً وقيدُ الفرق يُحذف، إعادةُ الترحيل تُقيّد الفرقَ مرّةً لا مرّتين، مع واردَين بكلفتين يُفتح ما سدّه الملغى بعينه، وسدٌّ سبق السجلّ يُردّ اشتقاقاً |
| `inventory/tests/test_reversal_opening_layer_trim.py` | حذفُ وارِدٍ سبق FIFO: الافتتاحيّةُ تُقصّ حتى تطابق الطبقاتُ الرصيد، لا يُمسّ غيرُ الافتتاحيّ ولا ما استُهلك منها، والوارِدُ ذو الطبقة لا يُقصّ له شيء؛ **سلسلةُ الإنتاج كاملةً** (بيع ← إلغاؤه ← إلغاءُ الشراء ← إعادتُهما) تُبقي الطبقاتِ = الرصيد؛ القصُّ بكلفة الوارد لا بالمتوسّط (وتبقى الكلفةُ إن كانت الطبقةُ مستهلَكة)؛ وفائضٌ باقٍ يُحذَّر منه؛ والبيعُ السالب الأول وعكسُه يحفظان الكلفة للبيع التالي، وتتخطّى المزامنة من له طبقات مؤقتة فقط، وتُصفَّر الكلفة مع طبقة حقيقية مستهلكة |
| `inventory/tests/test_check_fifo_layers.py` | `check_fifo_layers`: المعاينةُ تُبلغ الفائضَ وغيرَ المغطّى ولا تكتب؛ `--apply` يرأب غيرَ المغطّى بكلفته الدفتريّة بلا قيد ولا يمسّ الفائض؛ محصورٌ بالشركة؛ و`--apply` بلا `--tenant` يُرفض |
| `sales/tests/test_unpost_orphan_stock_cost.py` | **إلغاءُ الترحيل على رصيدٍ بلا طبقات**: حالةُ الإنتاج (7 بـ190) لا تُصفَّر وإعادةُ الترحيل تُقيّد 760، تغطيةٌ جزئيّة لا تنحرف قيمتُها، لا طبقةَ زائدة لبيعةٍ من عصر FIFO، وإلغاءُ إرساليّة البيع يعيد البضاعةَ بكلفتها، وإلغاءُ أول إرسالية سالبة يحفظ الكلفة للإرسالية التالية |
| `inventory/tests/test_provisional_reconciliation.py` | تسويةُ المؤقّت عند الوصول: الثابت، اتجاها قيد الفرق، صفرٌ ⟵ لا قيد، النجاحُ رغم فترةٍ مقفولة، تسويةٌ جزئيّة، وعزلُ الشركات |
| `inventory/tests/test_rebuild_fifo_layers.py` | أمرُ «قِس أوّلاً»: الحالةُ المطابقة، **الفرقُ البنيويّ بلا كميّةٍ يتيمة**، الكميّةُ اليتيمة، وحارسُ «لا يكتب صفّاً» |
| `inventory/tests/test_product_serials.py` | مصفوفة الأنماط (بدون/اختياري/إجباري) على الجانبين، دورة بيع ⇄ إلغاء ترحيل، تخصيص FIFO |
| `inventory/tests/test_serial_invoice_journey.py` | نفس الرحلة عبر HTTP بحمولة المحرِّرين (`items[].serials` / `lines[].serials`) |
| `inventory/tests/test_inventory_documents.py` | التحويل (أثر صفري، حركتان موسومتان) والجرد (تسوية + قيد الفرق، وقفل الصفّ/رفض الترحيل بنسخةٍ قديمة مع بقاء رابط القيد، وترقيم `TenantBook` مع الزرع المتواصل، وحارس منتج شركةٍ أخرى) |
| `inventory/tests/test_stocktake_scope.py` | الجرد من نطاق تصنيفات (دلالةٌ صريحة لا أحفاد، وعزل الشركة، ورسائل رفض النطاق كلٌّ بنصّه، وصفر منتجات)، ومنتجاتٌ صريحة في النطاق (**ST-1**: توليدُ المنتجات وحدها، اتحادُها مع التصنيفات و«بدون تصنيف»، إسقاطُ المكرَّر لا رفضه وبقاءُ النطاق بأربعة مفاتيح، `all` يُسقطها، رفضُ منتج شركةٍ أخرى بلا إنشاء، الخدمةُ لا تُقبل أبداً وغيرُ الفعّال بالعلم وحده، ورسائل التحقّق: ليست قائمة/`bool`/سقف 5000)، ونقطة `scope-products/` (مباشرةٌ فقط مع الترتيب، `category=none`، رفضُ الغياب/غير العدد/تصنيف شركةٍ أخرى، قائمةُ السماح `{id, name, sku, is_active}` حرفاً، ثباتُ عدد الاستعلامات بين ٢ و٢٠ منتجاً، ومطابقةُ معرّفاتها لبنود جردٍ نطاقه `{"categories": [id]}`)، والتعديل upsert (كميةٌ إلزامية حتى في `PATCH` مع بقاء الخاتمين، ونطاقٌ مطابقٌ يُقبل والمختلف 400، و`replace_lines`، والذرّية والقفل/إعادة الفحص على الصفّ المقفول)، و`ETag`/`If-Match` ⇒ 412، والقائمة المختصرة بلا بنود مع ثبات عدد الاستعلامات، والترحيل (الاستثناء أو الصفر، ورفضُ ما لا كمية فيه قبل الترقيم والدفتر، وقفل منتجات ما سيُرحَّل وحده بكتابة لقطةٍ مجمّعة)، ودورة هجرة 0043 ذهاباً وإياباً |
| `inventory/tests/test_stocktake_count_link.py` (K3) | رابط العدّ العامّ: إنشاء/قائمة/إبطال إداريّاً (أيام 1/3/7 فقط، تصنيفات الشركة **التي لها بندٌ في الجرد**، جردٌ مُرحَّل 400، «مستعرض» 403 على القائمة والإنشاء، شركةٌ أخرى 404)، وعزل الشركة قراءةً وكتابةً (وتوكن شركةٍ أخرى لا يكتب بنودنا)، ونطاق الرابط الجزئي (خارج النطاق يُتجاهل ويُعدّ)، وذرّية الكمية غير الصالحة، وحدود العمود (`1e15`/`123456789012345` ⇒ 400 و`99999999999999.9999` ⇒ 200)، ومعرّفات بنودٍ يونيكودية أو أطول من الحدّ ⇒ 400، وجسمُ JSON متداخلٌ ⇒ 400، وختم الاسم/الوقت وتحريك `updated_at` ⇒ 412 على حفظ المدير، والمسح بـ`null`، و`finished` idempotent، والانتهاء/الإبطال/الترحيل (410) والمجهول (404)، وسقفا 500 سطر و256 ك.ب (413)، والخانق (سكوب الكتابة مستقلاً عن القراءة)، ورمزُ العدّ لا يخدم `/s/` ولا يسجّل مشاهدة، ومساواة مفاتيح JSON حرفياً وخلوّه من أيّ حقلٍ ماليّ، ومنع إنشاء النوع من `/api/document-shares/` |
| `inventory/tests/test_product_profile.py` | بطاقة المنتج: المؤشرات، سجلّ الحركة (الرصيد الجاري يطابق on-hand)، الفواتير المرتبطة |
| `inventory/tests/test_item_aggregates.py` | التجميعات من `StockMovement` كمصدر وحيد (وارد تراكمي، متوسط مبيعات 90/28 يوماً) |
| `inventory/tests/test_account_overrides.py` | سلسلة الحسابات: تجاوز المنتج ← تجاوز الفئة ← الافتراضي |
| `inventory/tests/test_brand_grouping.py` · `test_group_card_performance.py` | تجميع البراندات بـ`group_key` (الأب درجةٌ أولى، #25)، حالة المخزون من مجموع الإخوة مقابل حدّ الأب، محور «البدائل»، وثبات عدد الاستعلامات (كان N+1) |
| `inventory/tests/test_product_api.py` | توليد SKU خادمي، ترتيب/بحث/ترقيم صفحات، عزل الشركات |
| `inventory/tests/test_product_lookup_endpoint.py` | ISSUE #88: `/api/inventory/products/` يبقى مقنَّعاً لقالب `accounting_firm`، `/api/lookup/products/` يتخطّى القناع ويحمل خدمات #78، تطابق حرفي مع عقد `?view=lookup` القديم لـ`general`، عزل الشركات، رفض الكتابة، ورحلةٌ كاملة عبر HTTP: اختيار «مسك دفاتر شهري» من المنتقي ← إنشاء الفاتورة ← ترحيلها على `4103` |
| `inventory/tests/test_product_active.py` (T2) | نشط/غير نشط: القائمة تُخفي المعطَّل افتراضياً (`status`/`include_inactive`)، المنتقي والمسار المستقل `/api/lookup/products/`، `retrieve`/`profile` تُفتح، `set-active` و`bulk-set-active` وعزل الشركات، `deactivation-impact` (الرصيد والمسوّدات المفتوحة دون المرحَّل/الملغى/المحوَّل، سقف ٢٠ مع العدد الكامل)؛ و`test_agent_products.py` يحجب المعطَّل عن الوكيل |
| `inventory/tests/test_product_family.py` | task20: الإنشاء الذرّي (الأب + البراند الضمني) من مساري التسجيل معاً، عزل الشركات على `ProductFamily`، وقاعدة التعايش (مع/بلا أب) |
| `inventory/tests/test_product_offer_and_brand.py` | task21: اقتراح «هذا موجود» مطبَّعاً لا حرفياً (وعدم منعه)، أوّل براندٍ يُسمّي الضمنيّ والثاني يُنشئ صفّاً تحت نفس الأب، بلا حركة مخزون ولا قيد محاسبي، وعزل الشركات على الاقتراح — والمطابقة نفسها من موضع تجسيد عرض المورّد؛ (2026-09-17) المنتجُ بلا أب: يُقترَح بـ`product_id` ولا يُقترَح منتجُ شركةٍ أخرى (`ProductNameOfferForLegacyProductsTest`)، و`add-brand` بـ`product_id` يتبنّى أباً ويُسمّي أو يُضيف، وفشلُ الإضافة لا يترك أباً (`AddBrandToLegacyProductTest`) |
| `inventory/tests/test_product_merge.py` | task24: ضمٌّ جماعي تحت أبٍ واحد بمحدِّدٍ في الجسم (≥1500 معرّف)، بلا حركة مخزون ولا قيد (عدّاً قبل/بعد)، منعٌ عند اختلاف الوحدة أو التتبّع التسلسلي فقط، تراجعٌ كامل بلا أثر (ولا يُقبل مرّتين)، وعزل الشركات على الهدف والمصدر معاً؛ `OrphanFamilyIsHiddenAfterMergeTest` — الأب اليتيم يبقى في القاعدة (تراجعٌ لاحقٌ سليم) ويغيب عن `product-families/` و`check-name/` معاً؛ (دلتا ٢) براندٌ مُمرَّرٌ للهدف وللأخ معاً يُطبَّق على كليهما (لا الأخ وحده)، والتراجع يعيد براند الهدف أيضاً ضمن `restored_product_ids` |
| `frontend_v2/utils/productMerge.test.ts` | task24: معاينة الضمّ الخالصة (`buildMergePreview`) — الهدف الغائب، التوافق الكامل مع تطبيع الاسم، منعا الوحدة/التتبّع التسلسلي وسببهما، عدم اختراع موانع أخرى، وخليط قابلٍ/مرفوضٍ في معاينةٍ واحدة؛ (دلتا ٢) `findBrandCollisions` — فراغان يتصادمان، براندٌ مكرَّر حرفياً، لا تصادم عند الاختلاف، القصّ يطابق ما يفعله الخادم، وتصادمٌ واحد وسط أعضاءَ فريدين |
| `inventory/tests/test_supplier_products.py` | أرقام الموردين: المنتج من مورّدين، ورقمان لمورّد، ومنع الرقم الواحد لمنتجين، والبحث بالرقم بلا تكرار صفّ |
