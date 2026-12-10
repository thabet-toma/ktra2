from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models
from django.db.models.functions import NullIf
from tenants.models import Tenant
from partners.models import Partner
from core.user_roles import user_display_name


# ── M1A-COGS: طرق تكلفة المبيعات — مصدرُ الاختيارات الواحد ───────────────────
# تُعرَّف هنا مرّةً واحدة لأن `sales` يستورد `inventory.models` أصلاً، والعكس
# (inventory ← sales) ممنوع. `StockMovement.cogs_method` و
# `SalesSettings.cogs_cost_method` يقرآن القائمةَ نفسها فلا تفترق نسختان.
# صرف البيع (OUT بمرجع SALE/STOCK_ISSUE) يكتب اللقطةَ عند الترحيل عبر
# `inventory/cogs_method.py` (`apply_sale_cogs_snapshot`) بطريقة `SalesSettings.cogs_cost_method`،
# والمرتجع ينسخها من أصله؛ وتُختار الطريقة وتُضبط عبر `SalesSettingsViewSet.current` (والواجهة في M2).
COGS_METHOD_FIFO = 'fifo'
COGS_METHOD_AVCO = 'avco'
COGS_METHOD_STANDARD = 'standard'
COGS_METHOD_LAST_PURCHASE = 'last_purchase'
COGS_METHOD_CHOICES = [
    (COGS_METHOD_FIFO, 'الوارد أولاً صادر أولاً (FIFO)'),
    (COGS_METHOD_AVCO, 'متوسط مرجّح بالكميّة (AVCO)'),
    (COGS_METHOD_STANDARD, 'تكلفة معيارية للمنتج'),
    (COGS_METHOD_LAST_PURCHASE, 'آخر سعر شراء مرحَّل'),
]


class UnitOfMeasure(models.Model):
    id = models.AutoField(primary_key=True, db_column='UOMID')
    code = models.CharField(max_length=10, unique=True, db_column='Code')
    name_ar = models.CharField(max_length=50, db_column='Name_AR')
    name_en = models.CharField(max_length=50, db_column='Name_EN')
    is_active = models.BooleanField(default=True, db_column='IsActive')

    class Meta:
        db_table = 'units_of_measure'
        managed = True
        verbose_name_plural = 'Units of Measure'

    def __str__(self):
        return f"{self.name_ar} ({self.code})"

class ProductCategory(models.Model):
    id = models.AutoField(primary_key=True, db_column='CategoryID')
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, db_column='TenantID')
    name = models.CharField(max_length=100, blank=True, null=True, db_column='Name')
    parent = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True, related_name='children', db_column='ParentID')
    revenue_account = models.ForeignKey(
        'accounting.Account',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        db_column='RevenueAccountID',
        related_name='product_categories_revenue',
    )
    cogs_account = models.ForeignKey(
        'accounting.Account',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        db_column='CogsAccountID',
        related_name='product_categories_cogs',
    )
    inventory_account = models.ForeignKey(
        'accounting.Account',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        db_column='InventoryAccountID',
        related_name='product_categories_inventory',
    )

    class Meta:
        db_table = 'product_categories'
        managed = True
        verbose_name_plural = 'Product Categories'

    def __str__(self):
        return self.name or f"Category {self.id}"

class ProductFamily(models.Model):
    """«المنتج» — الأب فوق البراند (#17/#20، الشكل أ: `Product` الحالي صار البراند).

    **يُمنع من حمل أي رقم**: لا رصيد، ولا تكلفة، ولا مفتاح أجنبي من حركةٍ أو
    بند مستند. كل مجموعٍ على مستوى المنتج (الرصيد الكلي، التكلفة المرجَّحة…)
    يُشتقّ عند القراءة من برانداته (`Product.family`) — تخزينُ رقمٍ هنا هو
    بالضبط العطب الذي بُني هذا النموذج ليمنعه.

    الحقول هنا هي التي حسمها #9 «على المنتج»: الاسم، التصنيف، الوحدة، حدّا
    التجديد، طبيعة الصنف، والحسابات الستّة. فيزيائياً **نفس هذه الأعمدة تبقى
    موجودة أيضاً على صفّ البراند** (`Product`) — قاعدة التعايش الانتقالية تقرأ
    منها إن لم يكن للبراند أبٌ بعد؛ راجع `inventory.services.resolve_family_field`.
    """
    id = models.AutoField(primary_key=True, db_column='ProductFamilyID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='product_families',
    )
    name_ar = models.CharField(max_length=200, blank=True, null=True, db_column='Name_AR')
    name_en = models.CharField(max_length=200, blank=True, null=True, db_column='Name_EN')
    category = models.ForeignKey(
        ProductCategory, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='CategoryID', related_name='product_families',
    )
    uom = models.ForeignKey(
        UnitOfMeasure, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='UOMID', related_name='product_families',
    )
    min_stock_level = models.IntegerField(blank=True, null=True, db_column='MinStockLevel')
    max_stock_level = models.IntegerField(blank=True, null=True, db_column='MaxStockLevel')
    is_serialized = models.BooleanField(default=False, db_column='IsSerialized')
    is_service = models.BooleanField(default=False, db_column='IsService')
    sale_account_override = models.ForeignKey(
        'accounting.Account', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='SaleAccountOverrideID', related_name='product_families_sale_override',
    )
    sale_return_account_override = models.ForeignKey(
        'accounting.Account', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='SaleReturnAccountOverrideID', related_name='product_families_sale_return_override',
    )
    purchase_account_override = models.ForeignKey(
        'accounting.Account', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='PurchaseAccountOverrideID', related_name='product_families_purchase_override',
    )
    purchase_return_account_override = models.ForeignKey(
        'accounting.Account', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='PurchaseReturnAccountOverrideID', related_name='product_families_purchase_return_override',
    )
    supplier_account_override = models.ForeignKey(
        'accounting.Account', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='SupplierAccountOverrideID', related_name='product_families_supplier_override',
    )
    ending_inventory_account_override = models.ForeignKey(
        'accounting.Account', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='EndingInventoryAccountOverrideID', related_name='product_families_ending_inventory_override',
    )
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')

    class Meta:
        db_table = 'product_families'
        managed = True
        verbose_name_plural = 'Product Families'

    def __str__(self):
        return self.name_ar or self.name_en or f"Family {self.id}"


class Product(models.Model):
    id = models.AutoField(primary_key=True, db_column='ProductID')
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, db_column='TenantID')
    sku = models.CharField(max_length=50, db_column='SKU')
    barcode = models.CharField(max_length=50, blank=True, null=True, db_column='Barcode')
    name_ar = models.CharField(max_length=200, blank=True, null=True, db_column='Name_AR')
    name_en = models.CharField(max_length=200, blank=True, null=True, db_column='Name_EN')
    # تجميع البراندات تحت «منتج فرعي» (المقاس/الموديل مثل 185/65/14): المنتجات بنفس
    # variant_group تظهر تحت عقدة أب واحدة في الشجرة/الجرد/الجدول، والبراند يميّز
    # الورقة (يظهر بين قوسين). إن تُرك variant_group فارغاً يُشتقّ group_key خادمياً
    # من الاسم (مقاس الإطار أو الاسم) — توافقاً مع البيانات القديمة.
    variant_group = models.CharField(max_length=120, blank=True, default='', db_column='VariantGroup')
    brand = models.CharField(max_length=100, blank=True, default='', db_column='Brand')
    # #20: «المنتج» فوق «البراند» (الشكل أ) — قابلٌ للفراغ عمداً: الانتقال متدرّج
    # بلا يوم توقّف، وصفوف ما قبل هذه الهجرة تبقى بلا أبٍ (قاعدة التعايش تقرأ
    # حينها من صفّ البراند نفسه). لا تُجعل NOT NULL ولا تُبنَ عليها فرادةٌ شرطية.
    family = models.ForeignKey(
        'ProductFamily', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='ProductFamilyID', related_name='brands',
    )
    category = models.ForeignKey(ProductCategory, on_delete=models.SET_NULL, null=True, blank=True, db_column='CategoryID', related_name='products')
    uom = models.ForeignKey(UnitOfMeasure, on_delete=models.SET_NULL, null=True, blank=True, db_column='UOMID', related_name='products')
    uom_legacy = models.CharField(max_length=20, blank=True, null=True, db_column='UOM')
    # T-ITEMS M5: وحدتان إضافيتان بمعامل تحويلٍ إلى الوحدة الرئيسية (كرتونة = 12
    # قطعة). كانت الحقول الخمسة معروضةً في كرت المنتج ولا تُحفظ إطلاقاً — لا
    # وجود لها في النموذج ولا في العقد؛ يكتبها المستخدم ويقرأ «تم الحفظ».
    # الوحدات المتعدّدة قياسيّةٌ في Odoo وZoho والأصيل، فوُصلت بدل أن تُحذف.
    uom2 = models.ForeignKey(
        UnitOfMeasure, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='UOM2ID', related_name='products_as_uom2',
    )
    uom2_factor = models.DecimalField(
        max_digits=18, decimal_places=6, null=True, blank=True, db_column='UOM2Factor',
        help_text='كم وحدةً رئيسية في الوحدة الثانية (كرتونة = 12 قطعة ⇒ 12)',
    )
    uom3 = models.ForeignKey(
        UnitOfMeasure, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='UOM3ID', related_name='products_as_uom3',
    )
    uom3_factor = models.DecimalField(
        max_digits=18, decimal_places=6, null=True, blank=True, db_column='UOM3Factor',
        help_text='كم وحدةً رئيسية في الوحدة الثالثة',
    )
    # T-ITEMS M5: وصفٌ داخلي للمنتج — منفصلٌ عن `online_description` الذي يخصّ
    # المتجر ويراه العالم. Odoo وZoho يفصلان بينهما للسبب نفسه.
    description = models.TextField(blank=True, null=True, db_column='Description')
    # T-ITEMS M5: موقع التخزين (الرفّ/الممر) — نصّ حرّ لا كيان: لا حركة مخزون
    # عليه ولا رصيد، وهو ما تفعله دفترة وQuickBooks (bin) على كرت المنتج.
    storage_location = models.CharField(
        max_length=100, blank=True, null=True, db_column='StorageLocation',
        help_text='موقع المنتج في المستودع (رفّ/ممر) — نصّ إرشادي بلا أثر مخزني',
    )
    # #147 M2: صورةٌ مرجعيةٌ واحدة للبراند — يراها المورّد على رابط طلب عرض
    # السعر (RFQ) العام حين يقرأ سطراً لا يعرف عنه إلا الاسم والكمية. رابطٌ
    # نصّي لا حقل ملف/صورة (المشروع بلا حقول ملفات عمداً؛ الرفع يمرّ عبر
    # Cloudinary من الواجهة). عمداً على البراند لا على `ProductFamily` —
    # لا سلسلة تراجعٍ عبر الأب هنا.
    image_url = models.CharField(max_length=500, blank=True, default='', db_column='ImageURL')
    weight_kg = models.DecimalField(max_digits=12, decimal_places=4, blank=True, null=True, db_column='Weight_KG')
    volume_cbm = models.DecimalField(max_digits=12, decimal_places=6, blank=True, null=True, db_column='Volume_CBM')
    hs_code = models.CharField(max_length=20, blank=True, null=True, db_column='HS_Code')
    # T-REORDER: الحدّان هما ثنائي إعادة الطلب (نمط min/max): الأدنى **هو** نقطة
    # الطلب — بلوغه يعني «اطلب»، والأقصى هو المستوى الذي يُطلَب حتى بلوغه. لا
    # ثالثَ بينهما عمداً: «حدّ إعادة طلب» منفصلٌ عن الأدنى يخلق سؤال «أيّهما
    # يحكم؟» بلا أن يضيف قراراً. فارغٌ = بلا حدّ يدوي، ويحلّ محلّه الحدّ المقترَح
    # المحسوب من المبيعات (`inventory/replenishment.py`).
    min_stock_level = models.IntegerField(blank=True, null=True, db_column='MinStockLevel')
    max_stock_level = models.IntegerField(blank=True, null=True, db_column='MaxStockLevel')
    # #33: مفتاح لكل صنف — أيّ مسارٍ يحكم اقتراح التجديد. `manual` (الافتراضي
    # على الكتالوج كلّه بالهجرة) هو المسار الحالي حرفياً؛ `auto` يقرأ
    # `ProductDemandForecast` (هولت) بدل معدّل الصرف/الذروة. حقلٌ على المنتج
    # لا إعدادٌ للشركة — المالك يريد التحويل صنفاً صنفاً على راحته
    # (`core/replenishment.py` — القرار ط6 في خريطة #31).
    REORDER_MODE_MANUAL = 'manual'
    REORDER_MODE_AUTO = 'auto'
    REORDER_MODE_CHOICES = [
        (REORDER_MODE_MANUAL, 'يدوي'),
        (REORDER_MODE_AUTO, 'تلقائي'),
    ]
    reorder_mode = models.CharField(
        max_length=10, choices=REORDER_MODE_CHOICES, default=REORDER_MODE_MANUAL,
        db_column='ReorderMode',
    )
    is_serialized = models.BooleanField(default=False, db_column='IsSerialized')
    # THA-24 → #231: العمودان اللذان كانا هنا انتقلا إلى صفٍّ مستقل
    # `after_sales.WarrantyPolicy` (OneToOne على هذا المنتج/البراند)، فلا يمنع
    # تغييرُها ما صُرف من بطاقات. الهجرة `after_sales/migrations/
    # 0008_backfill_warranty_policies.py` نقلت كل قيمةٍ قائمة قبل حذف العمودين.
    is_service = models.BooleanField(
        default=False,
        db_column='IsService',
        help_text='إذا مفعّل: يُعامل المنتج كخدمة — لا يُخصم من المخزون ويُرحّل لحساب مبيعات الخدمات',
    )
    # T2: نشط/غير نشط (زوهو «Mark as Inactive» · BC «Blocked» · أودو Archive).
    # المعطَّل يغيب عن كل قائمة/منتقٍ للمستندات الجديدة ويبقى على المستندات
    # القديمة والتقارير وشاشات المخزون — فلا حذف ولا فقدان تاريخ. يختلف عن
    # `is_for_sale_online` (النشر على المتجر) وعن `is_store_only`.
    is_active = models.BooleanField(
        default=True, db_column='IsActive',
        help_text='المنتج النشط وحده يظهر في قوائم ومنتقيات المستندات الجديدة؛ المعطَّل يبقى على المستندات القديمة والتقارير',
    )
    is_for_sale_online = models.BooleanField(default=False, db_column='IsForSaleOnline')
    is_store_only = models.BooleanField(
        default=False,
        db_column='IsStoreOnly',
        help_text='منتج خاص بالمتجر الإلكتروني فقط — لا يظهر في شاشة المنتجات المخزنية أو محددات فواتير البيع',
    )
    allow_preorder = models.BooleanField(
        default=False,
        db_column='AllowPreorder',
        help_text='إتاحة بيع المنتج كطلب مسبق / عند الطلب حتى لو كان الرصيد صفراً',
    )
    online_price = models.DecimalField(max_digits=18, decimal_places=2, blank=True, null=True, db_column='OnlinePrice')
    online_description = models.TextField(blank=True, null=True, db_column='OnlineDescription')

    # task14 M2 (DEF-A5): فلتر الفترة + ترتيب «الأحدث أولاً» — القديم يأخذ تاريخ الترحيل
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')
    updated_at = models.DateTimeField(auto_now=True, db_column='UpdatedAt')

    quantity_on_hand = models.DecimalField(
        max_digits=18, decimal_places=4, default=0, db_column='QuantityOnHand',
    )
    avg_cost = models.DecimalField(
        max_digits=18, decimal_places=4, default=0, db_column='AvgCost',
        help_text='Weighted average cost per unit (base currency)',
    )
    # M1A-COGS: التكلفة المعيارية للوحدة. `NULL` = «لم تُحدَّد» وليست صفراً، والصفرُ كلفةٌ صريحةٌ صالحة؛
    # يقرؤها `inventory/cogs_method.py` (`method_unit_cost`) في طريقة `standard`، و`NULL` يسقط إلى `fifo` مع تحذير.
    standard_cost = models.DecimalField(
        max_digits=18, decimal_places=4, null=True, blank=True,
        db_column='StandardCost',
        validators=[MinValueValidator(Decimal('0'))],
        help_text='التكلفة المعيارية للوحدة (العملة الأساسية) — فارغة تعني «لم تُحدَّد»',
    )
    # كرت المنتج: «سعر البيع» بجانب «سعر التكلفة» — سعر البيع الافتراضي المعتمد
    # للمنتج (بالعملة الأساسية). فارغ = لا سعر محفوظ، فتُظهر البطاقة آخر سعر بيع
    # فعلي بدلاً منه. لا أثر محاسبي — مرجع تسعير يقترحه المستند.
    sale_price = models.DecimalField(
        max_digits=18, decimal_places=4, blank=True, null=True, db_column='SalePrice',
        help_text='سعر البيع الافتراضي للوحدة (العملة الأساسية) — فارغ يعني الرجوع لآخر سعر بيع',
    )
    # ── N8-T10: Account overrides (6 FKs) ──────────────────────
    sale_account_override = models.ForeignKey(
        'accounting.Account', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='SaleAccountOverrideID', related_name='products_sale_override',
        help_text='حساب البيع البديل — يتجاوز حساب البيع في ثوابت المجموعة',
    )
    sale_return_account_override = models.ForeignKey(
        'accounting.Account', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='SaleReturnAccountOverrideID', related_name='products_sale_return_override',
        help_text='حساب مرجع البيع البديل',
    )
    purchase_account_override = models.ForeignKey(
        'accounting.Account', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='PurchaseAccountOverrideID', related_name='products_purchase_override',
        help_text='حساب الشراء البديل',
    )
    purchase_return_account_override = models.ForeignKey(
        'accounting.Account', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='PurchaseReturnAccountOverrideID', related_name='products_purchase_return_override',
        help_text='حساب مرجع الشراء البديل',
    )
    supplier_account_override = models.ForeignKey(
        'accounting.Account', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='SupplierAccountOverrideID', related_name='products_supplier_override',
        help_text='حساب المورد البديل',
    )
    ending_inventory_account_override = models.ForeignKey(
        'accounting.Account', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='EndingInventoryAccountOverrideID', related_name='products_ending_inventory_override',
        help_text='حساب بضاعة آخر المدة البديل',
    )

    class Meta:
        db_table = 'products'
        managed = True
        constraints = [
            models.UniqueConstraint(fields=['tenant', 'sku'], name='idx_tenant_sku')
        ]

    def __str__(self):
        return self.name_ar or self.name_en or self.sku


class ProductMerge(models.Model):
    """سجلّ ضمٍّ قابل للتراجع (#24) — «سلّة محذوفات» على نمط `accounting.VoidedJournal`.

    الضمّ لا ينقل رصيداً ولا تكلفة ولا يُنشئ حركة مخزون أو قيداً: هو إعادة
    ربط `Product.family` فقط (+تطبيع الاسم، +البراند إن مرَّره المستخدم).
    `snapshot` يحفظ الحالة **قبل** الضمّ لكل براند مُضموم (family_id/brand/
    name_ar/name_en) — نصّاً لا FK، لأن الأب القديم قد يبقى يتيماً بلا
    براندات، فحذفه لاحقاً (إن حدث) لا يجوز أن يكسر التراجع. `target_family`
    وحده FK حقيقي لأنه لا يُحذف أبداً: هو أبٌ حيّ ببراندٍ واحد على الأقل.
    """
    id = models.AutoField(primary_key=True, db_column='ProductMergeID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='product_merges',
    )
    target_family = models.ForeignKey(
        ProductFamily, on_delete=models.CASCADE, db_column='TargetFamilyID',
        related_name='merges',
    )
    snapshot = models.JSONField(
        db_column='Snapshot',
        help_text='لكل براند مُضموم: {product_id, family_id, brand, name_ar, name_en} قبل الضمّ',
    )
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')
    created_by = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='CreatedByUserID', related_name='product_merges',
    )
    undone_at = models.DateTimeField(null=True, blank=True, db_column='UndoneAt')

    class Meta:
        db_table = 'product_merges'
        managed = True

    def __str__(self):
        return f"ProductMerge #{self.id} → family {self.target_family_id}"


class ProductDemandForecast(models.Model):
    """رقما الصنف الحيّان من هولت — البيع الأسبوعي الحالي والاتجاه (#32).

    يكتبها حصراً `python manage.py recompute_demand_forecast`
    (`core/replenishment.py` — `holt_forecast`/`weekly_demand_series`)، ولا
    شيء يقرأها بعد في هذه التذكرة. صفٌّ واحد لكل منتج — `product` علاقةٌ
    فريدة (`OneToOneField`) لا FK متكرّر، لأن إعادة الحساب تُحدِّث نفس الصفّ
    ولا تراكم سجلّاً تاريخياً.
    """

    id = models.AutoField(primary_key=True, db_column='ProductDemandForecastID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='product_demand_forecasts',
    )
    product = models.OneToOneField(
        Product, on_delete=models.CASCADE, db_column='ProductID',
        related_name='demand_forecast',
    )
    # ست خانات عشرية لا أربع كبقية حقول الكميات: الاستقراء (β=0.15) ينتج
    # كسوراً تحتاج دقّةً أعلى، وأربعٌ كانت تقرّب 0.256875 إلى 0.2569 صامتةً.
    level = models.DecimalField(max_digits=18, decimal_places=6, db_column='Level')
    trend = models.DecimalField(max_digits=18, decimal_places=6, db_column='Trend')
    weeks_observed = models.PositiveSmallIntegerField(db_column='WeeksObserved')
    mad = models.DecimalField(
        max_digits=18, decimal_places=6, null=True, blank=True, db_column='MAD',
    )
    last_week_start = models.DateField(db_column='LastWeekStart')
    computed_at = models.DateTimeField(auto_now=True, db_column='ComputedAt')

    class Meta:
        db_table = 'product_demand_forecasts'
        managed = True

    def __str__(self):
        return f"DemandForecast product={self.product_id} level={self.level} trend={self.trend}"


class Warehouse(models.Model):
    """مستودع مستقل لكل شركة — وجهة استلام البضاعة وبُعد على حركات المخزون.

    منفصل عن «الفرع» (tenants.Branch): الفرع وحدة محاسبية مستقلة، بينما المستودع
    موقع تخزين فعلي يمكن أن يتعدد داخل الفرع الواحد. حركة المخزون تحمل البُعدين معاً.
    """
    id = models.AutoField(primary_key=True, db_column='WarehouseID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID', related_name='warehouses')
    branch = models.ForeignKey(
        'tenants.Branch', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='BranchID', related_name='warehouses',
        help_text='الفرع الذي يتبع له المستودع (اختياري)')
    name = models.CharField(max_length=150, db_column='Name')
    code = models.CharField(max_length=30, blank=True, default='', db_column='Code')
    location = models.CharField(max_length=255, blank=True, default='', db_column='Location')
    is_default = models.BooleanField(default=False, db_column='IsDefault')
    is_active = models.BooleanField(default=True, db_column='IsActive')
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')

    #: الرمزُ حين لا يكون فارغاً وإلا `NULL` — كي تُفرَض الفرادةُ في MySQL فعلاً.
    #:
    #: كان القيد أدناه مشروطاً (`condition=~Q(code='')`)، وMySQL تتجاهل الفرادةَ
    #: المشروطة **بصمت** (`models.W036` تحذيرٌ لا خطأ). والاختبارات على SQLite وهي
    #: تدعم الفهارس الجزئية، فلم يُمسَك. وفرادةٌ غيرُ مشروطةٍ على `code` نفسِه
    #: كانت ستكسر الحالةَ المشروعة: مستودعاتٌ كثيرةٌ بلا رمزٍ في الشركة الواحدة —
    #: و`NULL` المكرَّرُ مسموحٌ في الفهرس الفريد، فالفراغُ لا يتزاحم.
    code_key = models.GeneratedField(
        expression=NullIf('code', models.Value('')),
        output_field=models.CharField(max_length=30, null=True),
        db_persist=True,
        db_column='CodeKey',
        verbose_name='مفتاحُ الرمز',
    )

    class Meta:
        db_table = 'warehouses'
        managed = True
        ordering = ['-is_default', 'name']
        constraints = [
            models.UniqueConstraint(
                fields=['tenant', 'code_key'],
                name='idx_tenant_warehouse_code',
            ),
        ]

    def __str__(self):
        return self.name


class StockMovement(models.Model):
    MOVEMENT_TYPES = [
        ('IN', 'استلام بضاعة'),
        ('OUT', 'صرف / بيع'),
        ('ADJUST_IN', 'تسوية إضافة'),
        ('ADJUST_OUT', 'تسوية نقص'),
        ('RETURN_IN', 'مرتجع داخل'),
        ('RETURN_OUT', 'مرتجع خارج'),
    ]

    REFERENCE_TYPES = [
        ('SHIPMENT', 'شحنة'),
        ('DEAL', 'صفقة'),
        ('CLEARANCE', 'تخليص جمركي'),
        ('MANUAL', 'يدوي'),
        ('SALE', 'بيع'),
        ('STOCK_ISSUE', 'إذن صرف'),
        ('PURCHASE_INVOICE', 'فاتورة شراء'),
        ('WAREHOUSE_TRANSFER', 'تحويل مستودعي'),
        ('STOCKTAKE', 'جرد'),
        # مستندا الاستلام/التسليم المستقلان (بلا فاتورة مرتبطة بعد).
        ('GOODS_RECEIPT', 'سند استلام'),
        ('DELIVERY_NOTE', 'سند تسليم'),
        # THA-24: صرف قطع غيار مغطاة بالكفالة — نوعٌ مستقل عن STOCK_ISSUE عمداً:
        # خريطة تكلفة المبيعات تفلتر SALE/STOCK_ISSUE وحدهما، فمصروف الكفالة لا
        # يدخل تكلفة المبيع (مصروف تشغيلي لا COGS) ولا يتقاطع فضاء معرّفاته معها.
        ('SERVICE_ISSUE', 'صرف قطع كفالة'),
        # وحدةٌ معطوبة استُبدلت ثم عادت إلى المخزن — وارد بلا فاتورة شراء، نوعه
        # مستقل فلا يختلط بالمشتريات ولا بمرتجع البيع.
        ('SERVICE_RESTOCK', 'عودة وحدة معطوبة للمخزن'),
        # PRET-M2: مرتجع إرسالية شراء (GRR) — إخراج بضاعة مُستلَمة للمورد دون المساس بالفاتورة.
        ('GOODS_RETURN', 'مرتجع إرسالية'),
        # PRET-M5e: حركات RETURN_OUT للمرتجع القديم المجمّع؛ مرتجع الفاتورة لا يحرّك المخزون.
        ('PURCHASE_RETURN', 'مرتجع شراء قديم مجمّع'),
    ]

    id = models.AutoField(primary_key=True, db_column='MovementID')
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, db_column='TenantID', default=1)
    # task11 M4: مخزون مستقل لكل فرع — NULL = حركة على مستوى الشركة/الفرع الرئيسي
    branch = models.ForeignKey(
        'tenants.Branch', on_delete=models.PROTECT, null=True, blank=True,
        db_column='BranchID', related_name='stock_movements')
    # وجهة/مصدر البضاعة الفعلي — NULL = حركة قديمة قبل تفعيل المستودعات
    warehouse = models.ForeignKey(
        'Warehouse', on_delete=models.PROTECT, null=True, blank=True,
        db_column='WarehouseID', related_name='stock_movements',
        help_text='المستودع الذي وصلت إليه/خرجت منه البضاعة')
    product = models.ForeignKey(Product, on_delete=models.PROTECT, db_column='ProductID', related_name='stock_movements')
    movement_type = models.CharField(max_length=20, choices=MOVEMENT_TYPES, db_column='MovementType')
    quantity = models.DecimalField(max_digits=18, decimal_places=4, db_column='Quantity')
    unit_cost = models.DecimalField(max_digits=18, decimal_places=4, default=0, db_column='UnitCost')
    total_cost = models.DecimalField(max_digits=18, decimal_places=2, default=0, db_column='TotalCost')
    # يكتب اللقطةَ صرفُ البيع (OUT بمرجع SALE/STOCK_ISSUE) عند الترحيل، والمرتجعُ
    # عند وجود لقطة طريقة ثابتة في أصلٍ؛ مسارا القيد
    # وsales_cogs_map يستخدمون
    # cogs_cost إن وُجدت وإلا total_cost، والصفر قيمة صريحة. تكلفة موجودة
    # مع طريقة NULL تعني مرتجعاً خلط أصولاً بطرق مختلفة؛ لا تعبئة للحركات القائمة.
    # في AVCO يحمل كل صادر وسم `avco`، وتقتصر `cogs_cost` على صرف البيع.
    cogs_cost = models.DecimalField(
        max_digits=18, decimal_places=2, null=True, blank=True, db_column='CogsCost',
        validators=[MinValueValidator(Decimal('0'))],
        help_text='تكلفة المبيع الملتقطة على الحركة (قيمة مطلقة) — فارغة تعني «لم تُلتقط»',
    )
    cogs_method = models.CharField(
        max_length=20, choices=COGS_METHOD_CHOICES, null=True, blank=True,
        db_column='CogsMethod',
        help_text='طريقة التكلفة وقت الحركة (لقطة لا تتبع تغيّر الإعدادات) — فارغة تعني تاريخية',
    )
    reference_type = models.CharField(max_length=20, choices=REFERENCE_TYPES, default='MANUAL', db_column='ReferenceType')
    reference_id = models.IntegerField(null=True, blank=True, db_column='ReferenceID')
    partner = models.ForeignKey(Partner, on_delete=models.SET_NULL, null=True, blank=True, db_column='PartnerID')
    movement_date = models.DateField(db_column='MovementDate')
    notes = models.CharField(max_length=500, null=True, blank=True, db_column='Notes')
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')

    quantity_before = models.DecimalField(max_digits=18, decimal_places=4, default=0, db_column='QuantityBefore')
    quantity_after = models.DecimalField(max_digits=18, decimal_places=4, default=0, db_column='QuantityAfter')
    avg_cost_before = models.DecimalField(max_digits=18, decimal_places=4, default=0, db_column='AvgCostBefore')
    avg_cost_after = models.DecimalField(max_digits=18, decimal_places=4, default=0, db_column='AvgCostAfter')

    # تقسيم المخزن: مصدر البضاعة محلي (فاتورة شراء عادية) أو دولي (مسار الاستيراد).
    IMPORT_REFERENCE_TYPES = ('SHIPMENT', 'DEAL', 'CLEARANCE')
    LOCAL_REFERENCE_TYPES = ('PURCHASE_INVOICE', 'GOODS_RECEIPT', 'GOODS_RETURN')
    # نقطة الحركة اليدوية لا يجوز أن تزوّر مراجع المستندات المملوكة للنظام.
    MANUAL_REFERENCE_TYPES = ('MANUAL',)

    class Meta:
        db_table = 'stock_movements'
        managed = True
        ordering = ['-movement_date', '-id']
        # المرحلة 5 / P0-10 (SCALABILITY_AUDIT §3): أضخم جدول في المشروع كان
        # بلا أي فهرس — كل استعلام حركة = full scan. كل فهرس أدناه مربوط
        # باستعلام قائم، والعمود القائد tenant دائماً (كل قراءة مُنطاقة).
        indexes = [
            # كشف حركات منتج/إعادة حساب رصيده: inventory/services.py:901،
            # inventory/views.py:401.
            models.Index(fields=['tenant', 'product', 'movement_date'],
                         name='idx_sm_tenant_prod_date'),
            # قائمة الحركات وتقرير الحركات — نفس ترتيب Meta.ordering:
            # inventory/views.py:733، core/reports.py (تقرير حركات المخزون).
            models.Index(fields=['tenant', '-movement_date', '-id'],
                         name='idx_sm_tenant_date_id'),
            # التتبّع العكسي للمستند المصدر (ترحيل/إلغاء ترحيل، تشخيص):
            # inventory/services.py:312,385,476 · logistics/views المشتريات.
            models.Index(fields=['tenant', 'reference_type', 'reference_id'],
                         name='idx_sm_tenant_ref'),
            # تقييم المخزون لكل مستودع: core/reports (تقرير أرصدة المستودعات).
            models.Index(fields=['tenant', 'warehouse', 'product'],
                         name='idx_sm_tenant_wh_prod'),
        ]

    def __str__(self):
        return f"{self.get_movement_type_display()} | {self.product} | {self.quantity}"

    @property
    def effective_cogs(self):
        # نظير Coalesce في sales/services/pricing.py (sales_cogs_map).
        return self.cogs_cost if self.cogs_cost is not None else self.total_cost

    @property
    def origin(self) -> str:
        """مصدر الحركة: international (استيراد) / local (شراء محلي) / other."""
        if self.reference_type in self.IMPORT_REFERENCE_TYPES:
            return 'international'
        if self.reference_type in self.LOCAL_REFERENCE_TYPES:
            return 'local'
        return 'other'


class ProductPriceTier(models.Model):
    """N8-T9: 5 أسعار بيع + 5 أسعار شراء لكل منتج."""
    TIER_TYPE_SALE = 'sale'
    TIER_TYPE_PURCHASE = 'purchase'
    TIER_TYPE_CHOICES = [
        (TIER_TYPE_SALE, 'بيع'),
        (TIER_TYPE_PURCHASE, 'شراء'),
    ]

    id = models.AutoField(primary_key=True, db_column='PriceTierID')
    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, db_column='ProductID',
        related_name='price_tiers',
    )
    tier_type = models.CharField(
        max_length=10, choices=TIER_TYPE_CHOICES, db_column='TierType',
    )
    tier_number = models.PositiveSmallIntegerField(db_column='TierNumber')
    price = models.DecimalField(max_digits=18, decimal_places=4, db_column='Price')
    currency = models.ForeignKey(
        'tenants.Currency', on_delete=models.PROTECT, db_column='CurrencyID',
    )
    tax_inclusive = models.BooleanField(default=False, db_column='TaxInclusive')

    class Meta:
        db_table = 'product_price_tiers'
        managed = True
        unique_together = [['product', 'tier_type', 'tier_number']]

    def __str__(self):
        return f"{self.product} — {self.tier_type} #{self.tier_number}: {self.price}"


class ProductStorageLocation(models.Model):
    """موقع تخزين المنتج في **مخزنٍ بعينه** — «عمود وصف» أو رمزُ قسم.

    `Product.storage_location` (T-ITEMS M5) عمودٌ نصّيٌّ واحد بلا مخزن: المنتج
    الواحد يُخزَّن في أكثر من مستودع ولكلٍّ عنوانُه، والنصّ الواحد لا يحمل «أيّ
    مستودع»، ولا يفصل «عمود ٣ صف ٧» عن «A86». هذا الصفّ يحمل البُعدين: المخزن،
    وشكلَ العنوان (`kind`) بحقوله — و`label` هي صيغة العرض الوحيدة فلا تختلف
    بين نقطةٍ وأخرى.

    **إرشاديٌّ بالكامل**: لا رصيدَ لكل موقع، ولا حركةَ مخزونٍ ولا قيدَ عليه.
    `Product.quantity_on_hand` يبقى رقمَ الشركة الواحد — نفس مبدأ `StockLayer`
    الذي يتجاهل `warehouse` في الاستهلاك.
    """

    KIND_GRID = 'grid'
    KIND_CODE = 'code'
    KIND_CHOICES = [
        (KIND_GRID, 'عمود وصف'),
        (KIND_CODE, 'رمز القسم'),
    ]

    id = models.AutoField(primary_key=True, db_column='ProductStorageLocationID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='product_storage_locations')
    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, db_column='ProductID',
        related_name='storage_locations')
    warehouse = models.ForeignKey(
        Warehouse, on_delete=models.CASCADE, db_column='WarehouseID',
        related_name='product_locations')
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, db_column='Kind')
    #: `Column`/`Row` أسماءٌ محجوزةٌ في MySQL، وجانغو يقتبس كلَّ معرّفٍ بعلاماتٍ
    #: خلفية فيمرّان كما هما — والتسمية تبقى على نمط بقيّة الأعمدة (PascalCase).
    column = models.CharField(
        max_length=20, blank=True, default='', db_column='Column')
    row = models.CharField(
        max_length=20, blank=True, default='', db_column='Row')
    code = models.CharField(
        max_length=50, blank=True, default='', db_column='Code')
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')
    updated_at = models.DateTimeField(auto_now=True, db_column='UpdatedAt')

    class Meta:
        db_table = 'product_storage_locations'
        managed = True
        constraints = [
            models.UniqueConstraint(
                fields=['product', 'warehouse'],
                name='idx_product_storage_location_unique',
            ),
        ]

    @property
    def label(self):
        """النصّ المعروض: «عمود B · صف 7» أو رمز القسم كما هو."""
        if self.kind == self.KIND_GRID:
            return f'عمود {self.column} · صف {self.row}'
        return self.code

    def __str__(self):
        return f'{self.product_id}@{self.warehouse_id}: {self.label}'


class SupplierProduct(models.Model):
    """رقم المنتج عند المورّد — جدول ربط (شركة × مورّد × رقم).

    مطابقة فواتير المورّد تجري برقم كتالوجه (מק"ט)، وهو ليس رقمنا. حقلٌ واحد
    على `Product` كان سيكذب أوّل مرّة يأتي فيها المنتج من مورّدَين — والإطارات
    هي هذه الحالة بالضبط. ولذلك استقرّ Odoo (`product.supplierinfo.product_code`)
    وNetSuite (`itemvendor.vendorCode`) على جدول ربطٍ لا حقل، كلٌّ منهما استقلالاً.

    **بياناتٌ رئيسية لا مستند.** لقطةُ رقم المورّد على سطر الفاتورة تبقى في
    `PurchaseInvoiceItem.catalog_number`: البيانات الرئيسية تتغيّر، والمستند
    المرحّل يجب ألّا يتغيّر معها.

    **الفرادة على (شركة، مورّد، رقم) لا على (شركة، مورّد، منتج)** عمداً: للمورّد
    الواحد قد يكون أكثر من رقم للمنتج نفسه (ترقيم قديم وجديد)، وهذا مقبول
    ومفيد. الممنوع عكسُه — رقمٌ واحدٌ عند مورّدٍ واحد يشير إلى منتجين، فتصير
    المطابقة تخميناً.

    محايدٌ مالياً بالكامل: لا قيد ولا حركة مخزون ولا سعر.
    """

    id = models.AutoField(primary_key=True, db_column='SupplierProductID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='supplier_products',
    )
    supplier = models.ForeignKey(
        Partner, on_delete=models.CASCADE, db_column='SupplierID',
        related_name='product_codes',
    )
    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, db_column='ProductID',
        related_name='supplier_codes',
    )
    supplier_sku = models.CharField(
        max_length=100, db_column='SupplierSKU',
        help_text='رقم المنتج في كتالوج المورّد (مثال: 3068.82)',
    )
    supplier_name = models.CharField(
        max_length=255, blank=True, default='', db_column='SupplierName',
        help_text='اسم المنتج كما يسمّيه المورّد (اختياري — يساعد على المطابقة)',
    )
    notes = models.CharField(
        max_length=255, blank=True, default='', db_column='Notes',
    )
    # #34/ط9: الحدّ الأدنى للطلبية — خاصّية العلاقة (مورّد، صنف) لا الصنف: المورّد
    # الصيني يفرض خمسين والمحلّي يبيع بالقطعة، للصنف نفسه. `null` = لا حدّ مرصود.
    min_order_qty = models.DecimalField(
        max_digits=18, decimal_places=3, null=True, blank=True, db_column='MinOrderQty',
        help_text='أقلّ كمية يقبلها هذا المورّد لهذا الصنف في الطلبية الواحدة',
    )
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')
    updated_at = models.DateTimeField(auto_now=True, db_column='UpdatedAt')

    class Meta:
        db_table = 'supplier_products'
        managed = True
        ordering = ['supplier_id', 'supplier_sku']
        constraints = [
            models.UniqueConstraint(
                fields=['tenant', 'supplier', 'supplier_sku'],
                name='uniq_supplier_sku_per_supplier',
            ),
        ]
        indexes = [
            # المطابقة العكسية: «هذا الرقم — أيّ منتجٍ هو؟» عبر موردي الشركة.
            models.Index(fields=['tenant', 'supplier_sku'], name='idx_tenant_supplier_sku'),
            models.Index(fields=['tenant', 'product'], name='idx_tenant_supplier_prod'),
        ]

    def __str__(self):
        return f'{self.supplier_sku} @ {self.supplier_id} -> {self.product_id}'


class ProductSerial(models.Model):
    """وحدة واحدة مُرقَّمة من منتج يتتبّع أرقامه التسلسلية (`Product.is_serialized`).

    سجلّ الوحدة الفعلية لا نيّةَ المستخدم: تُنشأ حين تدخل البضاعة المخزن باستلام
    الشراء، وتُوسم «مُباع» حين تُرحَّل فاتورة بيعها — فيُجاب سؤال «أي وحدة ذهبت
    لأي زبون» من الجانبين. الأرقام المدخلة على بند المستند تبقى على البند نفسه
    (`serials`) كنيّةٍ تُتَرجَم إلى صفوف هنا عند الاستلام/الترحيل، تماماً كما
    تُترجَم الكمية إلى `StockMovement`.

    الروابط قابلة للإفراغ: تعديل مستند غير مرحّل يحذف بنوده ويعيد إنشاءها، ووحدةٌ
    موجودة في المخزن فعلاً لا تُمحى لأن ورقتها تغيّرت.
    """

    STATUS_IN_STOCK = 'in_stock'
    STATUS_SOLD = 'sold'
    # صُرفت خارج مسار البيع (بندُ مستندٍ في app آخر يشير إليها بـ`issued_to`) —
    # لا فاتورة بيع، فلا `sales_line`، ولا يجوز أن يخصّصها بيعٌ لاحق بـFIFO.
    STATUS_ISSUED = 'issued'
    # وحدةٌ سلّمها الزبون وحلّت محلّها وحدة (#245): خرجت من عهدته وليست في مخزننا
    # السليم. تحتفظ بـ`sales_line` أثراً لبيعها — فلا يُلغى ترحيل الفاتورة عليها.
    STATUS_DEFECTIVE = 'defective'
    # PRET-M2: وحدةٌ أُعيدت للمورد بمرتجع إرسالية (GRR) — لا تُحذف صفوفها بل تبقى
    # بأثرها ومستودعها، ويُرفض استلام رقمها ثانيةً ما لم يُفعَّل صراحةً.
    STATUS_RETURNED_SUPPLIER = 'returned_supplier'
    STATUS_CHOICES = [
        (STATUS_IN_STOCK, 'في المخزن'),
        (STATUS_SOLD, 'مُباع'),
        (STATUS_ISSUED, 'مصروفة خارج البيع'),
        (STATUS_DEFECTIVE, 'معطوبة لدينا'),
        (STATUS_RETURNED_SUPPLIER, 'مُرجعة للمورد'),
    ]

    id = models.AutoField(primary_key=True, db_column='ProductSerialID')
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, db_column='TenantID')
    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, db_column='ProductID',
        related_name='serials',
    )
    warehouse = models.ForeignKey(
        Warehouse, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='WarehouseID', related_name='serials',
        help_text='المستودع الذي استُلمت فيه الوحدة أو أُرجعت منه',
    )
    serial = models.CharField(max_length=100, db_column='Serial')
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default=STATUS_IN_STOCK,
        db_column='Status',
    )
    purchase_item = models.ForeignKey(
        'logistics.PurchaseInvoiceItem', on_delete=models.SET_NULL,
        null=True, blank=True, db_column='PurchaseInvoiceItemID',
        # `serial_units` لا `serials`: البند يحمل حقلاً بهذا الاسم للأرقام المُعلَنة
        # (نيّة)، وهذه هي الوحدات الفعلية (حالة) — الاسمان يجب أن يتفرّقا.
        related_name='serial_units',
        help_text='بند فاتورة الشراء الذي أدخل هذه الوحدة للمخزن',
    )
    returned_by_grr_line = models.ForeignKey(
        'logistics.GoodsReturnLine', on_delete=models.SET_NULL,
        null=True, blank=True, db_column='ReturnedByGRRLineID',
        related_name='returned_serial_units',
        help_text='سطر مرتجع الإرسالية الذي أرجع هذه الوحدة للمورد',
    )
    received_by_receipt_line = models.ForeignKey(
        'logistics.GoodsReceiptLine', on_delete=models.SET_NULL,
        null=True, blank=True, db_column='ReceivedByReceiptLineID',
        related_name='received_serial_units',
        help_text='سطر الإرسالية الذي أدخل هذه الوحدة للمخزن (أو أعاد تفعيلها)',
    )
    sales_line = models.ForeignKey(
        'sales.SalesInvoiceLine', on_delete=models.SET_NULL,
        null=True, blank=True, db_column='SalesInvoiceLineID',
        related_name='serial_units',
        help_text='بند فاتورة البيع الذي استهلك هذه الوحدة',
    )
    # مرجعُ البيع يُعيد الوحدة للمخزن ولا يمحو `sales_line` (أثرُ بيعها الأصلي)،
    # ويسجّل هنا بندَه — فإلغاءُ ترحيل المرجع يعرف أيَّ وحدةٍ أعاد وإلى أيِّ بيعٍ
    # تعود. قبل هذا الحقل كان الرابطُ يُفرَّغ فيُلغى المرجعُ ووحداتُه في المخزن.
    return_line = models.ForeignKey(
        'sales.SalesInvoiceLine', on_delete=models.SET_NULL,
        null=True, blank=True, db_column='ReturnSalesInvoiceLineID',
        related_name='returned_serial_units',
        help_text='بند مرجع البيع الذي أعاد هذه الوحدة للمخزن',
    )
    # بندُ المستند الذي صرف هذه الوحدة **خارج** مسار البيع (`STATUS_ISSUED`) —
    # مرجعٌ نصّي لموديل app آخر مثل `purchase_item`/`sales_line` أعلاه، لا استيراد.
    issued_to = models.ForeignKey(
        'after_sales.ServiceOrderPart', on_delete=models.SET_NULL,
        null=True, blank=True, db_column='IssuedToServiceOrderPartID',
        related_name='issued_serial_units',
        help_text='بند المستند الذي صرف هذه الوحدة خارج مسار البيع (لا فاتورة)',
    )
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')

    class Meta:
        db_table = 'product_serials'
        managed = True
        unique_together = [['tenant', 'product', 'serial']]
        indexes = [
            models.Index(
                fields=['tenant', 'product', 'status'],
                name='prodserial_tenant_prod_stat',
            ),
            # T-SCAN: المسح يبحث بالرقم وحده (لا يعرف منتجه — هذا سؤاله أصلاً)،
            # والفريد `(tenant, product, serial)` لا يخدمه لأن `product` في
            # وسطه. بلا هذا الفهرس كل مسحة تمسح كل وحدات الشركة.
            models.Index(
                fields=['tenant', 'serial'],
                name='prodserial_tenant_serial',
            ),
        ]

    def __str__(self):
        return f"{self.serial} ({self.get_status_display()})"


# ════════════════════════════════════════════════════════════════════
# Phase 7 (T-I1/T-I2): مستندات المخزون — تحويل بين المستودعات + جرد
# ════════════════════════════════════════════════════════════════════


class WarehouseTransfer(models.Model):
    """T-I1: مستند تحويل بضاعة بين مستودعين.

    الترحيل = حركتا مخزون: صرف من المصدر، واستلام في الوجهة بتكلفة الصرف الفعلية
    (تكلفة الطبقات التي استهلكها الصرف). فتنتقل قيمة المخزون الإجمالية بين
    المستودعين دون تغيّر (ضمن التقريب). لا قيد محاسبي.
    """
    id = models.AutoField(primary_key=True, db_column='TransferID')
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, db_column='TenantID', related_name='warehouse_transfers')
    transfer_number = models.CharField(max_length=30, blank=True, default='', db_column='TransferNumber')
    transfer_date = models.DateField(db_column='TransferDate')
    source_warehouse = models.ForeignKey(
        'Warehouse', on_delete=models.PROTECT, db_column='SourceWarehouseID',
        related_name='transfers_out')
    dest_warehouse = models.ForeignKey(
        'Warehouse', on_delete=models.PROTECT, db_column='DestWarehouseID',
        related_name='transfers_in')
    notes = models.CharField(max_length=500, blank=True, default='', db_column='Notes')
    is_posted = models.BooleanField(default=False, db_column='IsPosted')
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')

    class Meta:
        db_table = 'warehouse_transfers'
        managed = True
        ordering = ['-transfer_date', '-id']

    def __str__(self):
        return f"تحويل {self.transfer_number or self.id}: {self.source_warehouse} → {self.dest_warehouse}"


class WarehouseTransferLine(models.Model):
    id = models.AutoField(primary_key=True, db_column='TransferLineID')
    transfer = models.ForeignKey(WarehouseTransfer, on_delete=models.CASCADE, db_column='TransferID', related_name='lines')
    product = models.ForeignKey(Product, on_delete=models.PROTECT, db_column='ProductID')
    quantity = models.DecimalField(max_digits=18, decimal_places=4, db_column='Quantity')

    class Meta:
        db_table = 'warehouse_transfer_lines'
        managed = True

    def __str__(self):
        return f"{self.product} × {self.quantity}"


class Stocktake(models.Model):
    """T-I2: مستند جرد فعلي. الترحيل يسوّي رصيد كل منتج ليطابق الكمية المعدودة
    (حركات ADJUST_IN/ADJUST_OUT) ويُنشئ قيد فرق الجرد (المخزون مقابل تكلفة
    البضاعة المباعة — المعالجة المعتادة لفرو قات الجرد)."""
    id = models.AutoField(primary_key=True, db_column='StocktakeID')
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, db_column='TenantID', related_name='stocktakes')
    stocktake_number = models.CharField(max_length=30, blank=True, default='', db_column='StocktakeNumber')
    stocktake_date = models.DateField(db_column='StocktakeDate')
    warehouse = models.ForeignKey(
        'Warehouse', on_delete=models.PROTECT, null=True, blank=True,
        db_column='WarehouseID', related_name='stocktakes',
        help_text='المستودع المجرود (وسم على الحركات) — الرصيد على مستوى الشركة')
    notes = models.CharField(max_length=500, blank=True, default='', db_column='Notes')
    is_posted = models.BooleanField(default=False, db_column='IsPosted')
    journal = models.ForeignKey(
        'accounting.JournalHeader', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='JournalID', related_name='stocktakes')
    # K1: نطاق الجرد الذي وُلدت بنوده في الخادم — `null` لجردٍ يدويّ (وكلّ صفٍّ قائم).
    scope = models.JSONField(null=True, blank=True, db_column='Scope')
    created_by = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='CreatedByID', related_name='stocktakes')
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')
    updated_at = models.DateTimeField(auto_now=True, db_column='UpdatedAt')

    class Meta:
        db_table = 'stocktakes'
        managed = True
        ordering = ['-stocktake_date', '-id']

    def __str__(self):
        return f"جرد {self.stocktake_number or self.id}"

    @property
    def created_by_name(self) -> str:
        """اسم مَن أنشأ الجرد للعرض — `""` لجردٍ بلا مستخدم."""
        return user_display_name(self.created_by) if self.created_by_id else ''


class StocktakeLine(models.Model):
    id = models.AutoField(primary_key=True, db_column='StocktakeLineID')
    stocktake = models.ForeignKey(Stocktake, on_delete=models.CASCADE, db_column='StocktakeID', related_name='lines')
    product = models.ForeignKey(Product, on_delete=models.PROTECT, db_column='ProductID')
    # K1: `null` = لم يُعدّ بعد. الأسطر المولَّدة من نطاقٍ تبدأ فارغةً هكذا.
    counted_quantity = models.DecimalField(
        max_digits=18, decimal_places=4, null=True, blank=True, db_column='CountedQuantity')
    # من عدّ هذا السطر ومتى — يكتبهما الخادم من المستخدم أو من رابط العدّ (K3).
    counted_by_name = models.CharField(max_length=120, blank=True, default='', db_column='CountedByName')
    counted_at = models.DateTimeField(null=True, blank=True, db_column='CountedAt')
    # لقطة رصيد النظام لحظة الترحيل (للتدقيق) + الفرق المُرحَّل.
    system_quantity = models.DecimalField(max_digits=18, decimal_places=4, default=0, db_column='SystemQuantity')
    variance = models.DecimalField(max_digits=18, decimal_places=4, default=0, db_column='Variance')

    class Meta:
        db_table = 'stocktake_lines'
        managed = True

    def __str__(self):
        return f"{self.product}: عُدّ {self.counted_quantity}"

    def set_count(self, quantity, counter_name, at):
        """يضبط الكمية المعدودة وخاتمَ مَن عدّها — `None` تمسح الخاتمين.

        لا يحفظ: كل موقعٍ يختار `save`/`update_fields`/`bulk_update` المناسب له.
        """
        self.counted_quantity = quantity
        if quantity is None:
            self.counted_by_name = ''
            self.counted_at = None
        else:
            self.counted_by_name = counter_name
            self.counted_at = at


class StocktakeCountLink(models.Model):
    """K3: رابط عدّ عام **لموظف مستودع مسمّى** على مسودّة جرد.

    النموذج لا يحمل توكناً ولا صلاحية: كلاهما في `docshare.DocumentShare`
    (التوكن، الانتهاء، الإبطال، نشاط آخر كتابة). هنا فقط **مَن** يعدّ
    (`counter_name`) و**ماذا** يرى (`categories`)، على نمط
    `logistics.PurchaseRFQRecipient` (مستقبِلٌ مسمّى خلف مشاركة).

    `categories = null` = الجرد كلّه (القرار ق٤: رابطٌ واحد افتراضاً، وتقسيمٌ
    اختياري بتصنيفات). والقائمة **تصنيفات مباشرة**: سطرٌ يدخل النطاق إذا كان
    `line.product.category_id` فيها — لا أحفاد ضمنياً، بنفس دلالة نطاق الجرد
    في K1 (قرار ٣ في الخطة).
    """

    id = models.AutoField(primary_key=True, db_column='StocktakeCountLinkID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='stocktake_count_links')
    stocktake = models.ForeignKey(
        Stocktake, on_delete=models.CASCADE, db_column='StocktakeID',
        related_name='count_links')
    #: `CASCADE`: رابطٌ بلا صفّ مشاركته لا معنى له (خلافاً لمستقبِل الـRFQ الذي
    #: يسجّل «أُرسلت له» فيبقى بعد إبطال رابطه).
    share = models.OneToOneField(
        'docshare.DocumentShare', on_delete=models.CASCADE,
        db_column='DocumentShareID', related_name='stocktake_count_link')
    #: اسم العادّ كما كتبه المدير — هو ما يُختم على السطر (`counted_by_name`)
    #: ويُسمّى في `ActivityLog`. 80 لأن الاسم على ورقةٍ لا سيرة.
    counter_name = models.CharField(max_length=80, db_column='CounterName')
    categories = models.JSONField(null=True, blank=True, db_column='Categories')
    finished_at = models.DateTimeField(null=True, blank=True, db_column='FinishedAt')
    created_by = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True,
        db_column='CreatedByID', related_name='stocktake_count_links')
    created_at = models.DateTimeField(auto_now_add=True, db_column='CreatedAt')

    class Meta:
        db_table = 'stocktake_count_links'
        managed = True
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(
                fields=['tenant', 'stocktake'], name='stk_count_link_idx'),
        ]

    def __str__(self):
        return f"{self.stocktake_id} ← {self.counter_name}"


# ════════════════════════════════════════════════════════════════════
# مواصفة #137 — المرحلة 1: طبقات FIFO للمخزون (`inventory/fifo.py`)
# ════════════════════════════════════════════════════════════════════


class StockLayer(models.Model):
    """طبقة كلفة واردة — نظير `CashBoxFxLot` (`accounting/fx_fifo.py`) لكن للمخزون.

    كل حركة واردة (استلام شراء، تسوية إضافة، مرتجع) تُنشئ طبقة بسعرها الفعلي
    وقت الورود. الصرف اللاحق يستهلك الطبقات بترتيب الورود (الأقدم أولاً)، أو
    تناسبياً عبر الطبقات المفتوحة حين تكون طريقة الشركة AVCO
    (`inventory/fifo.py` (`consume`))، بدل أن تُحسب الكلفة بمتوسطٍ متحرّك —
    فيُعرف بالضبط أيّ وارِدٍ باعت أيّ حركةُ صرف، وبأيّ سعرٍ، بدل رقمٍ واحدٍ
    مُذاب على كل الوحدات.

    **الطبقة على مستوى (الشركة، المنتج) لا على مستوى المستودع** — قرارٌ محسوم
    عمداً لا سهواً: `Product.quantity_on_hand` رقمٌ واحدٌ على مستوى الشركة
    (لا رصيد لكل مستودع على المنتج نفسه)، فتقسيم طبقات الكلفة حسب المستودع كان
    يُنتج طبقات «مقفلة» في مستودعٍ لا يمكن أن يستهلكها صرفٌ من مستودعٍ آخر رغم
    أن رصيد الشركة الواحد يسمح بذلك فعلياً. لذلك `warehouse` هنا حقل **أثرٍ**
    (أيّ مستودعٍ استقبل هذه الدفعة، للتتبّع والتقارير) لا حقل تقسيمٍ يدخل في
    منطق الاستهلاك — الاستهلاك (`inventory.fifo.consume`) يفلتر بـ(tenant,
    product) فقط ويتجاهل `warehouse` تماماً.
    """

    id = models.AutoField(primary_key=True, db_column='StockLayerID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='stock_layers',
    )
    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, db_column='ProductID',
        related_name='stock_layers',
    )
    warehouse = models.ForeignKey(
        'Warehouse', on_delete=models.PROTECT, null=True, blank=True,
        db_column='WarehouseID', related_name='stock_layers',
        help_text=(
            'المستودع الذي وصلت إليه هذه الدفعة — للأثر والتتبّع فقط، لا للتقسيم: '
            'الطبقة على مستوى الشركة والمنتج معاً (نظير Product.quantity_on_hand '
            'الذي هو رقمٌ واحدٌ على مستوى الشركة)، والاستهلاك لا يُقيَّد بمستودعٍ بعينه.'
        ),
    )
    layer_date = models.DateField(
        db_column='LayerDate', help_text='تاريخ ورود البضاعة (من حركة المخزون المصدر)',
    )
    original_qty = models.DecimalField(
        max_digits=18, decimal_places=4, db_column='OriginalQty',
        help_text='الكمية الأصلية وقت إنشاء الطبقة',
    )
    remaining_qty = models.DecimalField(
        max_digits=18, decimal_places=4, db_column='RemainingQty',
        help_text='المتبقّي غير المُستهلَك بعد (يُستهلَك FIFO)',
    )
    unit_cost = models.DecimalField(
        max_digits=18, decimal_places=4, db_column='UnitCost',
        help_text='كلفة الوحدة الفعلية لهذه الطبقة',
    )
    source_movement = models.ForeignKey(
        StockMovement, on_delete=models.CASCADE, null=True, blank=True,
        db_column='SourceMovementID', related_name='produced_layers',
        help_text='حركة المخزون الواردة التي أنشأت هذه الطبقة — فارغ للطبقات '
                  'الافتتاحية التي ينتجها أمر إعادة بناء الرصيد (مرحلة لاحقة)',
    )
    is_provisional = models.BooleanField(
        default=False, db_column='IsProvisional',
        help_text='طبقة مؤقّتة نتجت عن بيعٍ على مخزون سالب — تُستعمل في مرحلة لاحقة',
    )
    # مواصفة #137/تذكرة #136: الكمية من هذه الطبقة المؤقّتة التي وصلتها بضاعةٌ
    # حقيقيّةٌ وسُوّيت كلفتها — جزئياً أو كلياً (`inventory.fifo.reconcile_provisional`).
    # المعلَّق المتبقي لطبقةٍ = original_qty - reconciled_qty. صفرٌ دائماً على
    # الطبقات غير المؤقّتة (is_provisional=False).
    reconciled_qty = models.DecimalField(
        max_digits=18, decimal_places=4, default=0, db_column='ReconciledQty',
        help_text=(
            'الكمية من هذه الطبقة المؤقّتة التي سُوّيت كلفتها ببضاعةٍ حقيقيّةٍ وصلت لاحقاً '
            '(تسويةٌ جزئية مسموحة). المعلَّق = original_qty - reconciled_qty.'
        ),
    )

    class Meta:
        db_table = 'stock_layers'
        managed = True
        ordering = ['layer_date', 'id']  # ترتيب FIFO — مطابق لـ CashBoxFxLot
        indexes = [
            # استعلام الطبقات المفتوحة لمنتجٍ في شركة: inventory/fifo.py (consume،
            # open_layers_value، open_layers_quantity).
            models.Index(
                fields=['tenant', 'product', 'remaining_qty'],
                name='idx_stocklayer_tenant_prod_rem',
            ),
        ]

    def __str__(self):
        return f"Layer {self.id}: {self.remaining_qty}/{self.original_qty} @ {self.unit_cost}"


class StockLayerConsumption(models.Model):
    """سجلّ استهلاك: أيّ طبقةٍ أكل منها أيّ صرفٍ وكم — نظير تسجيل `consume_fifo`
    (`accounting/fx_fifo.py`) لكن كسجلٍّ صريح لا تعديلٍ مباشر على الطبقة وحدها.

    هذا الجدول هو ما يجعل الرَّدّ (`inventory.fifo.restore`) دقيقاً بالضبط: حين
    يُلغى ترحيل حركة الصرف، القراءة من هذه الصفوف تعرف أيّ طبقةٍ بعينها أُخذ
    منها وبأيّ كمية، فتُعاد الكمية إلى *نفس* الطبقة في *نفس* موقعها في رتل
    FIFO — لا طبقة جديدة تُنشأ في آخر الرتل بكمية الإرجاع، وهو ما كان سيُغيّر
    ترتيب الاستهلاك اللاحق. بدون سجلٍّ منفصل لا يوجد مصدر حقيقة لـ«من أين
    أُخذ» بعد أن تتغيّر `remaining_qty` على الطبقة نفسها.
    """

    id = models.AutoField(primary_key=True, db_column='StockLayerConsumptionID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='stock_layer_consumptions',
    )
    movement = models.ForeignKey(
        StockMovement, on_delete=models.CASCADE, db_column='MovementID',
        related_name='layer_consumptions',
    )
    layer = models.ForeignKey(
        StockLayer, on_delete=models.CASCADE, db_column='StockLayerID',
        related_name='consumptions',
    )
    quantity = models.DecimalField(
        max_digits=18, decimal_places=4, db_column='Quantity',
        help_text='الكمية المأخوذة من هذه الطبقة لهذه الحركة',
    )
    unit_cost = models.DecimalField(
        max_digits=18, decimal_places=4, db_column='UnitCost',
        help_text='كلفة وحدة الطبقة لحظة الاستهلاك — لقطة لا مرجعاً متحرّكاً',
    )

    class Meta:
        db_table = 'stock_layer_consumptions'
        managed = True
        ordering = ['id']
        indexes = [
            # كل استهلاكات حركةٍ بعينها — restore() تقرأها بمفتاح الحركة.
            models.Index(fields=['tenant', 'movement'], name='idx_slc_tenant_movement'),
        ]

    def __str__(self):
        return f"Consumption {self.id}: layer={self.layer_id} qty={self.quantity}"


class StockLayerRestoration(models.Model):
    # يحفظ ما أعاده المرتجع لكل طبقة كي يُعكس بدقة عند إلغاء ترحيله.
    id = models.AutoField(primary_key=True, db_column='StockLayerRestorationID')
    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.CASCADE,
        db_column='TenantID',
        related_name='stock_layer_restorations',
    )
    movement = models.ForeignKey(
        StockMovement,
        on_delete=models.CASCADE,
        db_column='MovementID',
        related_name='layer_restorations',
    )
    # حذف بيع الأصل والمرتجع قائم يمحو الأثر بـCASCADE فيعود المرتجع للسلوك القديم؛ متابعة لاحقة.
    origin_movement = models.ForeignKey(
        StockMovement,
        on_delete=models.CASCADE,
        db_column='OriginMovementID',
        related_name='origin_layer_restorations',
    )
    layer = models.ForeignKey(
        StockLayer,
        on_delete=models.CASCADE,
        db_column='StockLayerID',
        related_name='restorations',
    )
    quantity = models.DecimalField(max_digits=18, decimal_places=4, db_column='Quantity')
    unit_cost = models.DecimalField(max_digits=18, decimal_places=4, db_column='UnitCost')

    class Meta:
        db_table = 'stock_layer_restorations'
        managed = True
        ordering = ['id']
        indexes = [models.Index(fields=['tenant', 'movement'], name='idx_slrest_tenant_movement')]


class StockLayerReconciliation(models.Model):
    """سجلّ سدٍّ: أيُّ وارِدٍ سدّ أيَّ طبقةٍ مؤقّتة وكم — نظيرُ `StockLayerConsumption`.

    `inventory.fifo.reconcile_provisional` يزيد `StockLayer.reconciled_qty` على الطبقات
    المؤقّتة الأقدم فالأقدم؛ وبلا هذا السجلّ لا يُعرف بعدها أيُّ وارِدٍ سدّ أيَّها. فإلغاءُ
    ترحيل وارِدٍ من بين عدّة واردين بكلفٍ مختلفة كان سيفتح طبقةً غيرَ التي سدّها، فيخرج
    قيدُ الفرق عند إعادة الترحيل بكلفةٍ مخمَّنةٍ أخرى. يقرؤه `fifo.unreconcile` قبل حذف
    حركة الوارد، ويسقط معها بالتتالي.
    """

    id = models.AutoField(primary_key=True, db_column='StockLayerReconciliationID')
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, db_column='TenantID',
        related_name='stock_layer_reconciliations',
    )
    movement = models.ForeignKey(
        StockMovement, on_delete=models.CASCADE, db_column='MovementID',
        related_name='layer_reconciliations',
    )
    layer = models.ForeignKey(
        StockLayer, on_delete=models.CASCADE, db_column='StockLayerID',
        related_name='reconciliations',
    )
    quantity = models.DecimalField(
        max_digits=18, decimal_places=4, db_column='Quantity',
        help_text='الكمية التي سدّها هذا الوارد من الطبقة المؤقّتة',
    )
    provisional_unit_cost = models.DecimalField(
        max_digits=18, decimal_places=4, db_column='ProvisionalUnitCost',
        help_text='الكلفة المخمَّنة للطبقة لحظة السدّ — لقطة لا مرجعاً متحرّكاً',
    )

    class Meta:
        db_table = 'stock_layer_reconciliations'
        managed = True
        ordering = ['id']
        indexes = [
            models.Index(fields=['tenant', 'movement'], name='idx_slr_tenant_movement'),
        ]

    def __str__(self):
        return f"Reconciliation {self.id}: layer={self.layer_id} qty={self.quantity}"
