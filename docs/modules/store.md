# store — المتجر العام للمنتجات (سطح بلا مصادقة فوق كتالوج المنتجات)

## الغرض
app تخدم زائراً مجهولاً بنقاط `/api/store/<slug>/` ومديراً بنقاط `/api/store/admin/…`؛ والسطح العام لا يكتب في الـERP سوى العدّادات ولقطات النيّة.
**لماذا app مستقلة:** الحجة أمنية — كل `AllowAny` في مجلد واحد ويبقى `inventory/views.py` خلف المصادقة.

## أهم الملفات
- `store/models.py` — الـModels؛ `store/views.py` — النقاط و`published_products` والفلترة والكاش والاستيراد وكتل الرئيسية؛ `store/serializers.py` — القوائم البيضاء وحارس `store.pricing` وعزل المراجع.
- `store/cache.py` — نسخة الكاش وإبطالها؛ `store/slugs.py` — `build_unique_slug`؛ `store/urls.py` — router `/api/store/`؛ `store/migrations/` و`tenants/migrations/0033_grant_store_pricing.py`؛ `tenants/models.py`/`tenants/views.py` — `Tenant.store_slug`.
- الواجهة: `frontend_v2/index.tsx`، `frontend_v2/services/storeApi.ts`، `storeAdminApi.ts`، `frontend_v2/utils/storeLinks.ts`، `campaignCountdown.ts`، `frontend_v2/contexts/StoreCartContext.tsx`، و`frontend_v2/components/store/` و`frontend_v2/components/settings/`.

## الـModels
كلها في `store/models.py` ب`tenant` FK؛ ومعها `Tenant.store_slug` في `tenants/models.py`.
- `StoreProduct` — الكتالوج المستقلّ: `slug` فريد، `brand`/`categories`، `price`/`sale_price`، `stock_state`، `imported_from_product_id` بلا FK، بلا `sku`.
- `StoreBrand` — فريد `(tenant, name)`؛ `StoreCategory` — شجرة مستقلّة بمستويين عن `inventory.ProductCategory`، `parent`→self، فريد `(tenant, slug)`.
- `StorePriceHistory` — سجلّ سعر؛ `StoreCollection` — تواريخ وخصم و`priority`، والمنتج المميّز القديم والجديد؛ `StoreCollectionItem` — عضوية.
- `StoreSettings` — OneToOne (المظهر، `show_prices`، `new_product_days`)؛ `StoreProductImage` — صور (غلاف، `cover_overlay`).
- `StoreProductView`/`StoreCollectionView` — تجميعان يوميان للمشاهدات؛ `StoreOrderIntent` — `collection` nullable، `items` JSON، `total`، `created_at`.
- `StoreHomeBlock` — كتل الرئيسية بأنواعها وسقف `MAX_ACTIVE_BLOCKS = 10`.
- `Tenant.store_slug` — فريد، NULL مقفل، `^[a-z0-9-]{3,40}$`، كلمات محجوزة (`RESERVED_STORE_SLUGS`).

## دوال الـservices العامة
لا يوجد `store/services.py`؛ الدوال المحورية في مواضعها:
- `store/views.py` (`published_products`) — الاستعلام العام الوحيد: `StoreProduct` النشط، خصم SQL، حجب الأسعار؛ و`_store_media_context`/`_home_block_context`.
- `tenants/models.py` (`validate_store_slug`)، `tenants/views.py` (`set_store_slug`)، `store/slugs.py` (`build_unique_slug`)، `store/cache.py` (`invalidate_products`)، `docshare/services.py` (`is_crawler`).

## الـendpoints
الجرد الكامل في `docs/API_INDEX.md`؛ المسارات تحت `/api/store/` (`store/urls.py`).

| الطريقة | المسار | ماذا تُرجع |
|---|---|---|
| GET | `store/<slug>/` | البطاقة والمظهر والعملة و`show_prices` |
| GET | `store/<slug>/products/` | المنشورة: فلاتر ورايات وفرز وترقيم و`facets`/`price_range` |
| GET | `store/<slug>/products/<id>/` | منتج + عدّاد |
| GET | `store/<slug>/categories/<id>/` | رأس الفئة: `id, name, slug, image_url, parent` |
| GET | `store/<slug>/collections/` | الحملات النشطة وعدد منتجاتها |
| GET | `store/<slug>/collections/<collection_slug>/` | الهبوط (+`ends_at`): المميّز ومنتجاتها بعدّاداتها + عدّاد |
| GET | `store/<slug>/home/` | `{"blocks":[...]}` |
| POST | `store/<slug>/order-intent/` | نيّة طلب `{items, collection_slug?}` |

غير البديهي: بلا مصادقة، الشركة من الـslug، 404 لا 403، ترقيم إلزامي، وخنق `store_public` (1)؛ و`/admin/…` بـ`store.manage` و`store.pricing` (4–5).

## مفتاح التشغيل: `Tenant.store_slug`
`store_slug` فريد بنمط `^[a-z0-9-]{3,40}$` و**NULL = مقفل** بلا `store_enabled` ولا backfill؛ الكتابة من `set_store_slug` بـ`store.manage` والفارغ يُقفل، وهو `read_only` في `TenantSerializer`؛ وتغييره يكسر الروابط بلا redirect.

## القائمة البيضاء — ثلاث طبقات لمنع التسريب
**17 حقلاً** منذ م٢ (`PROFILE_WHITELIST` للبروفايل)؛ الطبقات: `published_products` النشط مستبعداً المعطَّل، `StoreProductSerializer` مصرَّح، و`test_public_leakage.py` يقارن المفاتيح ويمسح JSON.

## التوفّر حالة لا رقم
`stock_state` مصدره (`get_availability`: `in_stock`→`available`، `out_of_stock`→`out`، `preorder`→`preorder`، و`limited` سقطت)؛ والسعر الفعلي خصم SQL الأكبر بين `sale_price` و`discount_percent` حملة سارية، والعملة على البطاقة (`StoreProfileSerializer.currency`).

## الفلترةُ بعدّادات (THA-166 م٤)
ردّ واحد مع `facets`/`price_range`؛ العدّادات سياقية بالاستثناء الانفصالي (`_filtered(exclude_axis=…)`)؛ الفئات شجرية **والعدّ شامل للأبناء** (`_category_facet`)؛ التعدّد OR/AND؛ العدّادات في الأولى فقط والاستعلامات ثابتة؛ الحارس `test_store_facets.py`.

## الصور
Cloudinary عامة و`core/media_views.py` (`media_upload`) للرفع لا التسليم؛ المصدر `SystemAttachment(related_table='products')` بحصر إيجابي `PRODUCT_IMAGE_TYPES`، و`StoreProductImage` أولوية ثم `_store_media_context`.

## الخنق وعدّاد المشاهدات
`throttle_scope = "store_public"` بمعدل `THROTTLE_RATE_STORE` (افتراضه `120/min`) فوق `AnonRateThrottle` العام والأضيق يفوز؛ والقائمة تُكاش 60 ثانية وصفحة المنتج لا تُكاش (تكتب العدّاد اليومي).

## قياسُ الحملة — مشاهدات وطلبات (THA-166 م٥)
`StoreCollectionView` نظير يومي بـupsert ذرّي و**ترشيح روبوتات إلزامي** (`is_crawler`)؛ `StoreOrderIntent` لقطة محروسة بسقوف و`total` خادمي؛ و`StoreCollectionAdminViewSet` بـ`Subquery` منفصلة؛ وفشل التسجيل لا يمنع واتساب.

## كتلُ الصفحة الرئيسية (THA-166 م٦)
`StoreHomeBlock` بأنواع ستة (`hero` دائماً، `campaign_row` حملة سارية بمنتجات منشورة، `category_row` فئة بمنتجات منشورة، `featured` عناصر مجموعة بلا نافذة، `most_viewed` منتج منشور بمشاهدة ≥1، `active_campaigns` حملة سارية ≥1) و`link_kind` مصنَّف و`source_id`/`link_id` بلا FK؛ حرّاس حفظ/حذف وسقف 10 مفعَّلة؛ بلا كتلة مفعَّلة لا يتغيّر `/products/` و`/` والكتلة الفارغة تُحذف؛ `GET /home/` بكاش 5 دقائق.

## الواجهةُ الإدارية والعامة (THA-166 م٦)
`StoreSettingsPage.tsx` كسبت تبويب «الصفحة الرئيسية» (ترتيب `sort_order`، «س/١٠»، نافذة بمنتقي وجهة حسب `link_kind`)؛ `StoreHomeBlocks.tsx` يصيِّرها في `StorefrontPage.tsx` ببطاقة `StoreProductCard` وبلا `components/kit`.

## الواجهة العامة (ST-2)
`frontend_v2/components/store/` تُوجَّه من `frontend_v2/index.tsx` **خارج `AuthProvider`/`CompanyProvider`** بخمسة مسارات (`/store`، `/store/<slug>`، `/p/<id[-slug]>`، `/c/<collectionSlug>`، `/cat/<id[-slug]>`)؛ `frontend_v2/services/storeApi.ts` فوق `restApi.ts` على عقد THA-166 م٢، و`storeLinks.ts` للواتساب وروابط `id[-slug]` (القديم `/p/42` يعمل).

## شاشة «متجري» ومفتاح `store.manage` (ST-3)
`StoreSettingsPage.tsx` على `/store-settings` في `components/settings/` ومفتاح `store.manage` في `core/access.py`؛ تكتب على `StoreProduct` مباشرة، و**المستورَد يصل بلا فئة** والاستيراد جسر وحيد والواجهة تنبّه صراحةً؛ `StoreCategoriesPage.tsx` بـ`store.manage`.

## شقّ صلاحيّة التسعير — `store.pricing` (THA-166 م٥)
`store.manage` للمحتوى و`store.pricing` في `core/access.py` للمال (`price`/`sale_price`، `discount_percent`/`starts_at`/`ends_at`)، والحملة حالة مختلطة؛ الحارس (`_reject_unauthorized_pricing_changes`) يردّ 400 تسمّي الحقل عند تغيير فعلي ولا يرفض القيمة غير المتغيّرة؛ وهجرة `0033` تمنحه لكل من كان يمنح `store.manage`؛ و`StoreProductCard.tsx` يعرض شارة الخصم.

## المظهر والحملات والسلة ولوحة الإدارة (ST-5)
`StoreSettings` OneToOne يسقط إلى افتراضيات و`theme_preset`/`allow_cart` محجوزان بلا أثر (`allow_cart=false` لا يُخفي السلة)؛ المنتج المميّز للحملة من `published_products`؛ السلة في المتصفح وحده (`StoreCartContext.tsx`) وتنتهي عند واتساب — لا طلب ولا فاتورة ولا مخزون.

## إظهار/إخفاء الأسعار — `StoreSettings.show_prices`
`show_prices` (افتراضه `True`) يحجب في `published_products` وحدها بـ`_hidden_price_expression()` مع `.defer("price", "sale_price")`؛ تبقى الحقول الثلاثة `null` معاً والبروفايل يُعلن `show_prices` وإخفاء السعر لا يُخفي المنتجات.

## كتالوجُ المتجر المستقلّ (THA-166) — م١ نماذجٌ وهجرة، م٢ القراءةُ العامة والخصم
**قرار المالك: كتالوج المتجر مستقلّ تماماً عن `inventory.Product` بلا مخزون ولا محاسبة.** منذ م٢ القراءة والكتابة معاً؛ هجرة `0006` مُضيفة محضة قابلة لإعادة التشغيل ومعيارها أوسع من `is_for_sale_online`؛ `StoreCategory` مستويان بالتحقّق (`_reject_third_level`)، و`StorePriceHistory` غير منشور، و**لا استيراد متبادل**.

## واجهةُ المتجر والتصميم (THA-166 م٧)
خادمياً ثلاثة حدود: نشر `ends_at` وحده، نقطة `GET /categories/<id>/` العامة (`StoreCategoryDetailView`)، و`facets`/`price_range` للحملة في `StoreCollectionDetailView` على `base_qs` بمنتجاتها. `StoreProductCard.tsx` بمنطقة سعر محجوزة وشارة خصم وأصلي مشطوب، سعر `null` ⇒ واتساب؛ و`useStoreCatalog.ts`/`StoreFacetFilters.tsx`/`StoreCatalogGrid.tsx` جسد مشترك؛ `campaignCountdown.ts` بحدّ 14 يوماً؛ وألوان `storeTheme.ts` متغيّرات CSS.

## ما لا تفعله هذه الـapp
لا تكتب قيداً ولا حركة مخزون (`StoreProduct` بلا `quantity_on_hand`/`StockMovement`)، ولا طلب شراء ولا دفع ولا تحصيل (السلة تنتهي عند واتساب)؛ والإدارة تكتب `StoreProduct`/`StoreBrand`/`StoreCategory`/`StoreCollection` حصراً بـ`store.manage` لا `inventory.Product`، والسطح العام قراءة فقط عدا العدّادات ولقطات النيّة.

## الاعتماديات
**يعتمد على:** `tenants`، `inventory` (قراءة `Product` فقط)، `core` (`BaseTenantViewSet`، `EnforcedPageNumberPagination`، `TemplateSurfacePermission`، `require_perm`، `get_tenant`، `SystemAttachment`، `media_upload`)، `docshare` (`is_crawler`).
**يعتمد عليه:** `inventory/views.py` (`store.cache.InvalidatesStoreCacheMixin`؛ لذا الملف لا يستورد النماذج/المخزون)، `core/access.py` (المفتاحان)، والواجهة (`frontend_v2/index.tsx` و`storeApi.ts`/`storeAdminApi.ts`).

## قواعد لا يجوز كسرها
1. **السطح العام بلا مصادقة والشركة من الـslug و404 لا 403 والترقيم إلزامي:** `StorePublicView` بـ`authentication_classes = []` (`AllowAny`، وخنق `store_public` بـ`THROTTLE_RATE_STORE` افتراضه `120/min` فوق `AnonRateThrottle` العام والأضيق يفوز)، والشركة من `slug` المسار لا `X-Tenant-Id`، وكل غير موجود 404؛ والترقيم إلزامي `EnforcedPageNumberPagination` و`page_size` مسقوف. `store/views.py` (`StorePublicView`). (التفصيل: docs/history/modules/store.md §«النقاط» و§«الخنق وعدّاد المشاهدات»)
2. **القائمة البيضاء ثلاث طبقات:** 17 حقلاً عبر `StoreProductSerializer` ومصدرها `published_products` على `StoreProduct` النشط مستبعداً النسخ التي أصلها (`imported_from_product_id`) صنفٌ مخزني معطَّل؛ و`test_public_leakage.py` يقارن المفاتيح ويمسح JSON؛ والجديد لا يُنشَر تلقائياً، و`.defer("price", "sale_price")` عند الحجب. `store/views.py` (`published_products`). (التفصيل: docs/history/modules/store.md §«القائمة البيضاء — ثلاث طبقات لمنع التسريب»)
3. **`store_slug` مفتاح التفعيل وNULL = مقفل والكتابة من `set_store_slug` وحدها:** النمط `^[a-z0-9-]{3,40}$` والكلمات المحجوزة مرفوضة بلا backfill، والفارغ يُقفل بـ`store.manage`، و`store_slug` للقراءة فقط في `TenantSerializer`، و`unique` يسمح بتعدد NULL في MySQL. `tenants/models.py` (`validate_store_slug`). (التفصيل: docs/history/modules/store.md §«مفتاح التشغيل: `Tenant.store_slug`»)
4. **`store.manage` و`store.pricing` منفصلان والحارس خادمي:** `store.manage` للمحتوى و`priority` و`store.pricing` للمال (`price`/`sale_price`، `discount_percent`/`starts_at`/`ends_at`)، و`store.manage` نفسه مستقل عن `admin.settings.manage` (`store/tests/test_store_slug.py`)؛ الحارس في المُسلسِل يردّ 400 تسمّي الحقل عند تغيير فعلي ولا يرفض القيمة غير المتغيّرة؛ وهجرة `0033` تمنحه لكل من كان يمنح `store.manage` (المدير `"*"` مستثنى) بلا أثر عام. `store/serializers.py` (`_reject_unauthorized_pricing_changes`)، `test_store_pricing_permission.py`. (التفصيل: docs/history/modules/store.md §«شقّ صلاحيّة التسعير — `store.pricing` (THA-166 م٥)»)
5. **الإدارة تعزل وتكتب الكتالوج المستقلّ، والاستيراد نسخة واحدة بلا فئات:** مراجع الكتابة الإدارية مقيَّدة بشركة الطلب بـ`TenantScopedPrimaryKeyRelatedField`، والكتابة على `StoreProduct`/`StoreBrand`/`StoreCategory`/`StoreCollection` لا `inventory.Product`، وكل نقطة بـ`store.manage`. `import_from_inventory` بقاعدة `0006` للسعر و`stock_state` (`preorder` إن `allow_preorder` وإلا `in_stock`)، يرفض الطلب كلَّه (400، لا استيراد جزئي) إن احتوى صنفاً غير نشط ويسمّيه، يتخطّى المستورد، بسقف `IMPORT_MAX_IDS = 500` و`transaction.atomic()` بلا كتابة في `inventory.Product`؛ ولا تُنسخ الفئات: المستورَد بلا فئة والواجهة تنبّه. `store/views.py` (`import_from_inventory`)، `test_store_import_from_inventory.py`. (التفصيل: docs/history/modules/store.md §«شاشة «متجري» ومفتاح `store.manage` (ST-3)»)
6. **الكاش معزول بالشركة وبصمته كاملة:** مفتاح القائمة `store:<slug>:products:v<version>:<fingerprint>` 60 ثانية وكل كتابة تُبطل نسخة الشركة عبر `InvalidatesStoreCacheMixin`، وكل معامل يقرؤه `_filtered` في `CACHE_PARAMS`، وصفحة المنتج لا تُكاش، وكاش الرئيسية 5 دقائق بمفتاح `store:<slug>:home:v<version>`. `store/cache.py` (`InvalidatesStoreCacheMixin`)، `test_store_facets.py`. (التفصيل: docs/history/modules/store.md §«الفلترةُ بعدّادات (THA-166 م٤)» و§«الخنق وعدّاد المشاهدات»)
7. **التوفّر حالة لا رقم والعملة على البطاقة:** `stock_state` مصدرها و`get_availability` يطابق `in_stock`→`available` و`out_of_stock`→`out` و`preorder`→`preorder` و`limited` سقطت؛ ولا مخزون ولا محاسبة على `StoreProduct`؛ و`StoreProfileSerializer.currency` الرمز وإلا الدولي وإلا `null`. `store/serializers.py` (`get_availability`). (التفصيل: docs/history/modules/store.md §«التوفّر حالة لا رقم»)
8. **السعر الفعلي خصم SQL وحرّاس الحفظ:** الأكبر خصماً بين `sale_price` المطلق و`discount_percent` حملة `is_active` في نافذة `starts_at`/`ends_at` بمقارنة `datetime` بلا `__date` (`core/date_ranges.py`)؛ ولا خصم إلا إذا كان الفعلي أصغر من `price`، و`original_price`/`discount_percent` `null` إلا حينها، والنسبة مقرَّبة للشارة و`price` لا يُقرَّب؛ والتصنيف يُفلتر بالاسم أو المعرّف عبر M2M مفلتراً بالشركة أولاً مع `distinct()`؛ و`sale_price ≤ 0` و`discount_percent ≥ 100` يُرفضان من `clean()` و`save()` بـ`ValidationError` ويعودان 400 عبر `_ConvertsModelValidationErrors`. `store/views.py` (`published_products`). (التفصيل: docs/history/modules/store.md §«التوفّر حالة لا رقم»)
9. **العدّادات سياقية بالاستثناء الانفصالي والفئات الشجرية شاملة وفي الأولى فقط:** كل محور يُعدّ بعد إسقاط فلتر نفسه، ومجموع عدّادات M2M قد يتجاوز `count`؛ التعدّد OR داخل المحور وAND بينهما بالمعرّفات (أو الاسم المفرد)، والنتائج والعدّادات `distinct`؛ تُحذف بعد الأولى و`include_facets=1` يفتحها، والاستعلامات ثابتة (13 للأولى). `_category_facet` باتحاد مجموعتَي الأب والابن لا `SUM`؛ `on_sale` (`effective_price < price`)، `in_stock` (`in_stock` دون `preorder`)، `is_new` (بلا `__date`، `new_product_days` 30)، و`price_range` على `effective_price` سياقي ويغيب عند `show_prices=false` (ومعاملاه يُهملان). `store/views.py` (`_category_facet`)، `test_store_facets.py`. (التفصيل: docs/history/modules/store.md §«الفلترةُ بعدّادات (THA-166 م٤)»)
10. **الصور من مصدرين بحصر إيجابي:** `StoreProductImage` أولوية ثم `SystemAttachment(related_table='products')` المحصور بـ`PRODUCT_IMAGE_TYPES` عبر `_store_media_context` باستعلامين؛ و`media_upload` للرفع لا التسليم. `store/views.py` (`_store_media_context`). (التفصيل: docs/history/modules/store.md §«الصور»)
11. **عدّادات جانبية يومية ونيّة الطلب لقطة محروسة:** `StoreProductView` زيادة ذرّية `F('count') + 1` عند فتح المنتج فقط؛ `StoreCollectionView` upsert ذرّي بمعالجة `IntegrityError` وترشيح روبوتات بـ`is_crawler`. `StoreOrderIntent` بلا بيانات زبون/حالة/حجز/قيد: `MAX_ITEMS = 50` (400)، `MAX_QUANTITY_PER_ITEM` يُقصّ صامتاً، `total` خادمي من `published_products` (وعند `show_prices=false` الوحدة `null` وتُحتسب صفراً)، ومعرّفات الغير/غير المنشورة تُسقط بصمت ولا يُرفض إلا إن لم يبقَ بند، والروبوت 201 بلا كتابة، وفشل التسجيل لا يمنع واتساب؛ وعدّادات الحملة `Subquery` منفصلة و`conversion_rate` لعُشر و`null` بلا مشاهدات. `store/models.py` (`StoreOrderIntent`)، `test_store_measurement.py`. (التفصيل: docs/history/modules/store.md §«قياسُ الحملة — مشاهدات وطلبات (THA-166 م٥)»)
12. **كتل الرئيسية والحرّاس والسقف والسقوط ونقطتها المنفصلة:** `link_kind ∈ {collection, category, product, url, none}` و`source_id`/`link_id` بلا FK؛ `_reject_invalid_source`/`_reject_invalid_link` يتحقّقان من هدف من الشركة وموجود ويردّان 400؛ حذف المستهدَف بكتلة يمنعه `_raise_if_blocks_reference` وإلا 204؛ `MAX_ACTIVE_BLOCKS = 10` يُفحص عند التفعيل و`limit` افتراضه 12 لعناصر الصفّ؛ و`/products/` و`/` لا يقرآن `StoreHomeBlock` إطلاقاً، فمتجرٌ بلا كتلةٍ مفعَّلة لا يتغيّر، والكتلة الفارغة تُحذف؛ `GET /home/` بكاش 5 دقائق (`HOME_CACHE_SECONDS`) ومفتاح `store:<slug>:home:v<version>` والحمولة بمفاتيح ثابتة ولا مُسلسِل ثانٍ، و`_home_block_context` بـ11 استعلاماً بلا `__date`. `store/views.py` (`StoreHomeView`)، `test_store_home.py`. (التفصيل: docs/history/modules/store.md §«كتلُ الصفحة الرئيسية (THA-166 م٦)»)
13. **إخفاء الأسعار في `published_products` وحدها:** `show_prices=false` يستبدل حساب الخصم بـ`effective_price=_hidden_price_expression()` (`Value(None)`) مع `.defer("price", "sale_price")` فلا يُقرآن ولا يُبني ضمّ الحملات؛ تبقى الحقول الثلاثة `null` معاً والبروفايل يُعلن `show_prices` وإخفاء السعر لا يُخفي المنتجات. `store/views.py` (`_hidden_price_expression`)، `test_price_visibility.py`. (التفصيل: docs/history/modules/store.md §«إظهار/إخفاء الأسعار — `StoreSettings.show_prices`»)
14. **الكتالوج مستقلّ تماماً بلا استيراد متبادل:** لا استيراد من `inventory` إلى `store/models.py` ولا العكس و`imported_from_product_id` رقم مجرّد؛ هجرة `0006` مُضيفة محضة قابلة لإعادة التشغيل ومعيارها أوسع من `is_for_sale_online` وتسطّح الفئات بلا رابط دائم؛ والمنتج المميّز من `published_products` لا الـFK؛ `StoreCategory` مستويان بالتحقّق (`_reject_third_level` من `clean()` و`save()` و`bulk_create` خارجه)، و`StorePriceHistory` غير منشور، و`build_unique_slug` حيّ و`_build_unique_slug_frozen` مجمَّد في الهجرة، ولا `sku` و`slug` للقراءة فقط. `store/models.py` (`_reject_third_level`)، `store/migrations/0006_migrate_catalog_to_store_product.py` (`_build_unique_slug_frozen`). (التفصيل: docs/history/modules/store.md §«كتالوجُ المتجر المستقلّ (THA-166) — م١ نماذجٌ وهجرة، م٢ القراءةُ العامة والخصم»)
15. **الواجهة العامة خارج سياقَي المصادقة والشركة والسلة في المتصفح وحده:** `frontend_v2/index.tsx` يوجّه المسارات خارج `AuthProvider`/`CompanyProvider`، و`components/store/` لا تستورد من `components/kit` ما يجرّ سياقاً، والشاشات لا تعرف المسارات؛ روابط `id[-slug]` تقرأ المعرّف من المقدّمة والشقّ زخرفة، وغير الدولي زر اتصال بلا `wa.me`؛ `StoreCartContext` في `localStorage` بمفتاح الـslug وينتهي عند واتساب بلا طلب/فاتورة/مخزون؛ `theme_preset`/`allow_cart` محجوزان بلا أثر (`allow_cart=false` لا يُخفي السلة). `frontend_v2/contexts/StoreCartContext.tsx`، `store/models.py` (`StoreSettings`). (التفصيل: docs/history/modules/store.md §«الواجهة العامة (ST-2)» و§«المظهر والحملات والسلة ولوحة الإدارة (ST-5)»)
16. **شاشات الإدارة ومفتاحها وحقول المنتج:** «متجري» و`StoreCategoriesPage.tsx` في `components/settings/` لا `components/store/` وبـ`store.manage`؛ أول فتح يستأذن على المنتجات المعلَّمة `is_for_sale_online` القديمة وتغيير المعرّف/الإقفال يحذّر؛ ولا حصر حقول على `StoreProductAdminSerializer` و`stock_state` يبدأ `in_stock`. `store/serializers.py` (`StoreProductAdminSerializer`)، `test_store_slug.py`. (التفصيل: docs/history/modules/store.md §«شاشة «متجري» ومفتاح `store.manage` (ST-3)»)
17. **تعديل م٧ الخادمي محدود بثلاثة حدود وعدّاد الانتهاء من `ends_at`:** نشر `ends_at` وحده بلا `starts_at`/`discount_percent`/`priority`؛ نقطة `GET /categories/<id>/` العامة (`StoreCategoryDetailView`، `StoreCategoryPublicSerializer`) بلا كتالوج ثانٍ (`facets.categories` بلا `slug`/`image_url`)؛ `facets`/`price_range` للحملة على `base_qs` مقيَّد بمنتجاتها؛ `campaignCountdown.ts` من `ends_at` وحده ويختفي بلا `ends_at`/منتهية/تجاوز `COUNTDOWN_MAX_DAYS = 14` ولا تاريخ بدء. `store/views.py` (`StoreCategoryDetailView`)، `test_store_campaign_facets.py`، `test_store_category_detail.py`. (التفصيل: docs/history/modules/store.md §«واجهةُ المتجر والتصميم (THA-166 م٧)»)

## الاختبارات
تحت `store/tests/` ما لم يُذكر غيره:
- الكتالوج والتسريب: `store/tests/test_public_leakage.py`، `test_store_catalog_*.py`، `test_store_api.py`، `test_store_advanced.py`، `test_store_surface.py`، `test_publish_flow.py`، `test_view_counter.py`.
- الفلترة: `test_store_facets.py`، `test_store_campaign_facets.py`، `test_store_category_detail.py`.
- الرئيسية والقياس: `test_store_home.py`، `test_store_measurement.py`.
- الإدارة: `test_store_admin_*.py`، `test_store_slug.py`، `test_store_pricing_permission.py`، `test_store_import_from_inventory.py`، `test_store_inactive_products.py`، `test_price_visibility.py`.
- الواجهة: `frontend_v2/utils/campaignCountdown.test.ts`؛ e2e: `frontend_v2/e2e/store-*.spec.ts`.
