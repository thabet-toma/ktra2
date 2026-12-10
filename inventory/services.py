"""
Inventory services: stock movement recording with WAC (Weighted Average Cost).

All stock changes go through record_stock_movement() which:
1. Creates a StockMovement row with before/after snapshots
2. Updates Product.quantity_on_hand and Product.avg_cost atomically
"""
import logging
import re
from decimal import Decimal, ROUND_HALF_UP
from django.db import IntegrityError, transaction
from django.db.models import OuterRef, Q, Subquery, Sum
from django.core.exceptions import ValidationError

from .cogs_method import (
    FIXED_SNAPSHOT_METHODS, apply_sale_cogs_snapshot, build_cogs_adjustment_lines,
    cost_variance_account_id, is_sale_issue,
)
from .models import (
    COGS_METHOD_AVCO, COGS_METHOD_FIFO,
    Product, ProductFamily, ProductMerge, ProductStorageLocation, StockLayer,
    StockLayerConsumption, StockLayerRestoration, StockMovement,
)
from django.utils import timezone
from . import fifo

logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────────────────────
# تجميع البراندات: «المقاس/الأساس» مصدر حقيقة واحد (DRY) للشجرة + الجرد + الكرت
# المجمّع. المنتجات بنفس group_key (مثل عجل 185/65/14 بمختلف البراندات) تُجمَّع
# تحت عقدة أب واحدة، والبراند يميّز الورقة.
# ──────────────────────────────────────────────────────────────────────────

# مقاس إطار (عرض/نسبة/قطر مثل 185/65/14 أو 31/10.5/15). الحدّان (?<!\d)/(?!\d)
# يمنعان التقاط جزء من رقم أطول أو تاريخ. مرآة لـ tireSizeKey في الواجهة.
_TIRE_SIZE_RE = re.compile(
    r'(?<!\d)(\d{2,3})\s*/\s*(\d{1,2}(?:\.\d)?)\s*/\s*(\d{2}(?:\.\d)?)(?!\d)'
)


def tire_size_key(name: str) -> str | None:
    """يستخرج مقاس الإطار المعياري «W/A/D» من الاسم، أو None لغير العجال."""
    if not name:
        return None
    m = _TIRE_SIZE_RE.search(name)
    if not m:
        return None
    return f"{m.group(1)}/{m.group(2)}/{m.group(3)}"


def product_group_key(product) -> str:
    """مفتاح تجميع المنتج (اسم المنتج الفرعي/عقدة الأب). الأولوية:
    0) #25: أبوه (`ProductFamily`) إن وُجد — درجةٌ **فوق** السلّم القديم كلّه.
       إخوةٌ تحت نفس الأب يتشاركون مفتاحاً واحداً دائماً، بصرف النظر عن أيّ
       درجةٍ أدنى (المجموعة الصريحة، مقاس الإطار، أو البراند): الأب علاقةٌ
       حقيقية اختارها المستخدم صراحةً («أضف براند») لا تخمينٌ من نصّ. بدون
       هذه الدرجة، برندان أُضيفا تحت **نفس** الأب (#21) يحملان مفتاحين
       مختلفين (اسميهما كبراند) فلا يتجمّعان — العطب الذي وُجدت هذه الدرجة
       لتمنعه.
    1) `variant_group` الصريح الذي يدخله المستخدم (مثل 185/65/14) — يُنشئ مجلّداً
       يتجمّع تحته حتى لو منتج واحد.
    2) مقاس الإطار المُستخرَج من الاسم (توافق مع البيانات القائمة للعجال).
    3) البراند — فالمنتجات بنفس البراند تتجمّع تلقائياً (≥2) دون إدخال إضافي.
    4) الاسم الأساسي. مصدر حقيقة واحد للتجميع.

    **لا درجةٌ من السابقات حُذفت** — قرارٌ صريح (#25): منتجات ما قبل هذا
    النموذج (`family_id` فارغ) تبقى تعمل بالسلّم القديم كاملاً بلا هجرة."""
    family_id = getattr(product, 'family_id', None)
    if family_id:
        family = getattr(product, 'family', None)
        name = ((family.name_ar or family.name_en or '').strip()
                if family is not None else '')
        return name or f'family:{family_id}'
    explicit = (getattr(product, 'variant_group', '') or '').strip()
    if explicit:
        return explicit
    name = (product.name_ar or product.name_en or '').strip()
    size = tire_size_key(name)
    if size:
        return size
    brand = (getattr(product, 'brand', '') or '').strip()
    if brand:
        return brand
    return name or (product.sku or '')


def product_has_explicit_group(product, *, family_sibling_counts=None) -> bool:
    """هل للمنتج مجموعةٌ صريحة تستحقّ عنصر كشفٍ — `variant_group` القديم، أو
    (#23) أبٌ (`family`) له أكثر من براندٍ واحد.

    عدّ الإخوة استعلامٌ إضافي (سبب فصله عن الدالة): يُمرَّر `family_sibling_counts`
    (من `family_brand_counts`، استعلامٌ واحدٌ للشركة كلّها) فيُستعمل، وإلّا
    يُهمَل الشرط الثاني بصمتٍ فيبقى معنى الدالة القديم (`variant_group` وحده)
    لأيّ مستدعٍ لم يُحدَّث بعد — لا يُكسَر `test_has_group_flag_still_reflects_explicit_variant_group`.
    """
    if (getattr(product, 'variant_group', '') or '').strip():
        return True
    family_id = getattr(product, 'family_id', None)
    if family_id and family_sibling_counts:
        return family_sibling_counts.get(family_id, 0) > 1
    return False


def family_brand_counts(tenant_id: int) -> dict:
    """عدد براندات كل منتج (أب) في الشركة — استعلامٌ واحدٌ للشركة كلّها (#23).

    يقرأه `product_has_explicit_group` ليقرّر ظهور عنصر «كشف البراندات» في
    الجدول بلا استعلامٍ لكل صفّ — نفس نمط `stock_status.family_available_map`."""
    from django.db.models import Count
    rows = (
        Product.objects.filter(tenant_id=tenant_id, family_id__isnull=False)
        .values('family_id').annotate(n=Count('id'))
    )
    return {row['family_id']: row['n'] for row in rows}


def product_display_name(product) -> str:
    """اسم العرض للورقة: الاسم + البراند بين قوسين (إن لم يكن مذكوراً أصلاً)."""
    name = (product.name_ar or product.name_en or product.sku or '').strip()
    brand = (getattr(product, 'brand', '') or '').strip()
    if brand and brand not in name:
        return f"{name} ({brand})".strip()
    return name

def family_display_name(family, family_id=None) -> str:
    """اسم المنتج الأب كما يُعرَض للمستخدم — صيغةٌ واحدة لا نسخ.

    كُتبت هذه القاعدة أربع مرات في #26 وحدها (تقاريرُ ثلاثة + `_product_row`)،
    وثلاثتها بمآلٍ مختلف عند الفراغ. والمستودع دفع ثمن هذا النمط من قبل: ثلاث
    صيغٍ لاسم البند في #18 جعلت المسودّة تعرض غير ما تعرضه المرحَّلة. الاحتياط
    هنا معرِّفٌ ظاهر لا فراغٌ صامت — أبٌ بلا اسمٍ عطبٌ يجب أن يُرى.

    ليست هي `product_group_key` — تلك تُنتج **مفتاح** تجميعٍ لا لافتةً تُقرأ.
    """
    if family is not None:
        name = ((family.name_ar or family.name_en or '').strip())
        if name:
            return name
        family_id = family_id or getattr(family, 'id', None)
    return f'عائلة #{family_id}' if family_id else ''


def _has_fixed_cogs_snapshot(origin):
    return origin.cogs_method in FIXED_SNAPSHOT_METHODS and origin.cogs_cost is not None


def _cumulative_cogs(origin, qty):
    return (origin.cogs_cost * qty / origin.quantity).quantize(
        Decimal('0.01'), rounding=ROUND_HALF_UP)


def _fixed_cogs_reversal(
    restored, restore_sources, total_cost,
) -> tuple[Decimal, str | None] | None:
    origins = {src.pk: src for src in restore_sources}
    fixed_pks = [
        pk for pk in restored.by_origin if _has_fixed_cogs_snapshot(origins[pk])
    ]
    if not fixed_pks:
        return None
    consumed_by_origin = {
        row['movement_id']: row['q']
        for row in StockLayerConsumption.objects.filter(movement_id__in=fixed_pks)
        .values('movement_id').annotate(q=Sum('quantity'))
    }
    fixed_value = sum((restored.by_origin[pk][1] for pk in fixed_pks), Decimal('0'))
    reversed_cost = total_cost - fixed_value.quantize(Decimal('0.0001')).quantize(Decimal('0.01'))
    for pk in fixed_pks:
        origin = origins[pk]
        restored_qty = restored.by_origin[pk][0]
        still_consumed = consumed_by_origin.get(pk, Decimal('0'))
        after = origin.quantity - still_consumed
        before = after - restored_qty
        # فرق التراكمي قبل الرد وبعده يجعل المراجيع المتتابعة تتطابق مع الإجمالي.
        reversed_cost += _cumulative_cogs(origin, after) - _cumulative_cogs(origin, before)
    methods = {origins[pk].cogs_method for pk in fixed_pks}
    method = (
        next(iter(methods))
        if len(fixed_pks) == len(restored.by_origin) and len(methods) == 1 else None
    )
    return reversed_cost.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP), method


INBOUND_TYPES = {'IN', 'ADJUST_IN', 'RETURN_IN'}
OUTBOUND_TYPES = {'OUT', 'ADJUST_OUT', 'RETURN_OUT'}


def warehouse_stock_summary(*, tenant_id: int, warehouse_id: int) -> dict:
    """رصيد مستودع وقيمته بالتكلفة المتوسطة الحالية للمنتج."""
    from django.db.models import Sum

    movement_totals = (
        StockMovement.objects.filter(
            tenant_id=tenant_id,
            warehouse_id=warehouse_id,
            product__tenant_id=tenant_id,
        )
        .values('product_id', 'movement_type')
        .annotate(total_quantity=Sum('quantity'))
    )
    balances: dict[int, Decimal] = {}
    for row in movement_totals:
        quantity = Decimal(str(row['total_quantity'] or 0))
        sign = Decimal('1') if row['movement_type'] in INBOUND_TYPES else Decimal('-1')
        balances[row['product_id']] = (
            balances.get(row['product_id'], Decimal('0')) + (sign * quantity)
        )

    products = Product.objects.filter(
        tenant_id=tenant_id,
        id__in=[product_id for product_id, quantity in balances.items() if quantity],
    ).in_bulk()
    items = []
    total_value = Decimal('0')
    for product_id, quantity in balances.items():
        if quantity == 0:
            continue
        product = products.get(product_id)
        if product is None:
            continue
        quantity = quantity.quantize(Decimal('0.0001'))
        avg_cost = Decimal(str(product.avg_cost or 0)).quantize(Decimal('0.0001'))
        stock_value = (quantity * avg_cost).quantize(Decimal('0.01'))
        total_value += stock_value
        items.append({
            'product_id': product.id,
            'sku': product.sku,
            'name': product_display_name(product),
            'quantity': str(quantity),
            'avg_cost': str(avg_cost),
            'stock_value': str(stock_value),
        })
    items.sort(key=lambda item: (item['sku'], item['product_id']))
    logger.info(
        "warehouse_stock_summary tenant=%s warehouse=%s item_count=%s",
        tenant_id, warehouse_id, len(items),
    )
    return {
        'items': items,
        'item_count': len(items),
        'total_value': str(total_value.quantize(Decimal('0.01'))),
        'valuation_method': 'moving_average_cost',
    }


# task14 M2 (DEF-A2/A4): توليد رقم منتج خادمي قصير — أرقام صرفة تسلسلية لكل شركة
SKU_PAD = 6


def generate_next_sku(tenant) -> str:
    """
    أعلى SKU رقمي-صرف للشركة + 1، بصيغة مبطّنة بالأصفار (مثل 000124).
    أرقام الهجرة القديمة (FB-…) لا تدخل في التسلسل. التفرّد النهائي يضمنه
    قيد unique(tenant, sku) — المستدعي يعيد المحاولة عند IntegrityError.
    """
    numeric_skus = (
        Product.objects.filter(tenant=tenant, sku__regex=r'^\d+$')
        .values_list('sku', flat=True)
    )
    highest = max((int(s) for s in numeric_skus), default=0)
    return str(highest + 1).zfill(SKU_PAD)


# ──────────────────────────────────────────────────────────────────────────
# #20: كيان «المنتج» (`ProductFamily`) فوق «البراند» (`Product`) — نقطة
# إنشاءٍ موحّدة، وقاعدة قراءةٍ تعايشية أثناء الانتقال المتدرّج.
# ──────────────────────────────────────────────────────────────────────────

# حقول #9 «على المنتج» — تُكتب على `ProductFamily` عند الإنشاء. أي مفتاحٍ في
# `create_product_with_family(**fields)` غير هذه الأسماء يذهب للبراند وحده.
FAMILY_FIELD_NAMES = (
    'name_ar', 'name_en', 'category', 'uom',
    'min_stock_level', 'max_stock_level',
    'is_serialized', 'is_service',
    'sale_account_override', 'sale_return_account_override',
    'purchase_account_override', 'purchase_return_account_override',
    'supplier_account_override', 'ending_inventory_account_override',
)


def create_product_with_family(*, tenant=None, tenant_id=None, **fields):
    """نقطة الإنشاء الموحّدة الوحيدة لمنتجٍ جديد (#20).

    تُنشئ «المنتج» (`ProductFamily`، الأب) وبراندَه الضمنيّ الأوّل (`Product`)
    معاً في عملية ذرّية واحدة — كل مسار تسجيل منتجٍ في الخادم يمرّ من هنا؛
    تركُ مسارٍ آخر ينشئ `Product` مباشرةً يُسرّب براندًا بلا أبٍ فوقه.

    حقول #9 «على المنتج» (`FAMILY_FIELD_NAMES`) تُكتب على الأب، **وتُنسَخ أيضاً
    على البراند الضمني** لأن نفس الأعمدة لا تزال فيزيائياً على صفّه: كل
    مستهلكٍ قائم (حالة المخزون، محرّك التجديد، بطاقة الكفالة…) يقرأ هذه
    الأعمدة من صفّ البراند مباشرةً ولم يُحدَّث بعد ليقرأ من الأب. النسخ هنا
    يحفظ سلوك هؤلاء بلا تغيير؛ قاعدة التعايش (`resolve_family_field`) قراءةٌ
    مستقلّة لاحقة، لا بديلٌ عن هذا النسخ.
    """
    owner = {'tenant': tenant} if tenant is not None else {'tenant_id': tenant_id}
    family_fields = {k: v for k, v in fields.items() if k in FAMILY_FIELD_NAMES}
    with transaction.atomic():
        family = ProductFamily.objects.create(**owner, **family_fields)
        product = Product.objects.create(**owner, family=family, **fields)
    return family, product


def _warn_foreign_family_sync(product, family) -> None:
    """تحذيرٌ بمعرّفاتٍ فقط حين يشير براندٌ إلى عائلة شركةٍ أخرى (SEC2).

    لا اسمَ ولا رقمَ في السجلّ — المعرّفات تكفي لتتبّع الصفّ الفاسد.
    """
    logger.warning(
        "FAMILY SYNC SKIPPED: product=%s product_tenant=%s family=%s family_tenant=%s",
        product.pk, product.tenant_id, family.pk, family.tenant_id,
    )


def sync_family_from_product(product) -> bool:
    """يُبقي مرآة الأب مطابقةً لصفّ البراند بعد أي تعديلٍ عليه (#20).

    اتجاه الكتابة أثناء الانتقال **واحدٌ لا اثنان**: كل كاتبٍ قائم في النظام
    يكتب على صفّ البراند، فالأب مرآةٌ تتبعه — لا مصدرٌ ثانٍ يُكتب مستقلاً.
    بدون هذا التزامن يقرأ `resolve_family_field` من أبٍ متجمّدٍ على قيمة
    الإنشاء، فيُظهر كرت المنتج تصنيفاً قديماً بعد تعديله فعلاً.

    صفٌّ فاسدٌ يشير إلى عائلة شركةٍ أخرى لا يُكتب على أبٍ ليس له ولا على
    إخوته: المزامنة تُتخطّى بتحذيرٍ وتُعيد `False` (SEC2).

    يُعاد `True` إن تغيّر شيءٌ فعلاً (لتفادي كتابةٍ بلا داعٍ).
    """
    if not product.family_id:
        return False
    family = product.family
    if product.tenant_id != family.tenant_id:
        _warn_foreign_family_sync(product, family)
        return False
    changed = [
        name for name in FAMILY_FIELD_NAMES
        if getattr(family, f'{name}_id', getattr(family, name, None))
        != getattr(product, f'{name}_id', getattr(product, name, None))
    ]
    if not changed:
        return False
    for name in changed:
        attr = f'{name}_id' if hasattr(product, f'{name}_id') else name
        setattr(family, attr, getattr(product, attr))
    fields = [f'{name}_id' if hasattr(family, f'{name}_id') else name for name in changed]
    family.save(update_fields=fields)
    _push_family_fields_to_siblings(family, exclude_id=product.pk, fields=fields)
    return True


def _push_family_fields_to_siblings(family, *, exclude_id, fields) -> int:
    """يُنزل الحقول «الأبوية» من الأب إلى بقية برانداته (#23).

    الحقول هنا حقول **المنتج** لا البراند (الاسم، التصنيف، الوحدة، حدّا
    التجديد، طبيعة الصنف، الحسابات) — فبقاؤها مختلفةً بين إخوةٍ تحت أبٍ واحد
    تناقضٌ في النموذج لا تنويع. وهي ليست نظرية: تعديل الاسم من صفّ براندٍ
    واحد كان يترك أشقّاءه على الاسم القديم، فيعرض صفّ المنتج المدموج اسم
    أحدهم بينما يعرض منتقي المستندات اسمين مختلفين للشيء نفسه.

    تحديثٌ واحد لكل الإخوة (لا صفّاً صفّاً)، ولا يُستدعى إلا حين تغيّر شيءٌ
    فعلاً — فلا كتابة بلا سبب.
    """
    if not fields:
        return 0
    values = {f: getattr(family, f) for f in fields}
    # تعديلُ حقلٍ ظاهرٍ في كرت الأخ — ختمُه يتحرّك كما لو عُدِّل من كرته
    # (`.update()` لا يمرّ بـ`auto_now`).
    values['updated_at'] = timezone.now()
    return (
        Product.objects.filter(tenant_id=family.tenant_id, family_id=family.pk)
        .exclude(pk=exclude_id)
        .update(**values)
    )


def sync_families_from_products(products) -> int:
    """نسخة الدفعة من `sync_family_from_product` — بكتابةٍ واحدة لا واحدةٍ لكل صفّ.

    كلُّ كاتبٍ لحقلٍ «أبويّ» على صفّ البراند يجب أن يمرّ من هنا أو من نظيرتها
    المفردة: القراءة تفضّل الأب، فكاتبٌ لا يزامن يترك الشاشة على قيمةٍ قديمة
    بلا أي خطأٍ ظاهر. (اليوم لكل أبٍ براندٌ واحد، فلا تنازع؛ حين تتعدّد
    البراندات يصير حدّ التجديد قرار #25 لأنه حدُّ الأب لا حدُّ كل براند.)

    صفٌّ يشير إلى عائلة شركةٍ أخرى يُتخطّى بتحذيرٍ (SEC2) — لا يُحدَّث أبوه
    ولا يُدفع إلى إخوته، وبقية الدفعة تُعالَج كما هي.
    """
    families, fields, written = [], set(), {}
    for product in products:
        if not product.family_id:
            continue
        family = product.family
        if product.tenant_id != family.tenant_id:
            _warn_foreign_family_sync(product, family)
            continue
        for name in FAMILY_FIELD_NAMES:
            attr = f'{name}_id' if hasattr(product, f'{name}_id') else name
            if getattr(family, attr) != getattr(product, attr):
                setattr(family, attr, getattr(product, attr))
                fields.add(attr)
        families.append(family)
        written[family.pk] = product.pk
    if not families or not fields:
        return 0
    ProductFamily.objects.bulk_update(families, sorted(fields))
    # وتنزل إلى بقية الإخوة كما في النسخة المفردة — الحقول حقول المنتج، فبقاؤها
    # مختلفةً بين إخوةٍ تحت أبٍ واحد تناقضٌ في النموذج.
    for family in families:
        _push_family_fields_to_siblings(
            family, exclude_id=written.get(family.pk), fields=sorted(fields),
        )
    return len(families)


def ensure_products_are_serialized(products) -> int:
    """يرفع `is_serialized` على منتجاتٍ عبر مزامنة العائلة — لا يخفضه أبداً (#233).

    نقطة الاستدعاء الوحيدة لمزوِّدٍ يفرض الترقيم (إنشاءً أو تعديلاً أو
    تطبيقاً جماعياً) — `after_sales` تنادي هذه الدالة
    بدل الكتابة المباشرة على `Product.is_serialized`، فيمرّ الرفع بمزامنة
    العائلة (`sync_families_from_products`) وتنزل الراية على بقية إخوة
    البراند تلقائياً (#23) — إشارة «البراندات الشقيقة ستُتتبَّع أيضاً».
    """
    to_update = [p for p in products if not p.is_serialized]
    if not to_update:
        return 0
    now = timezone.now()
    for product in to_update:
        product.is_serialized = True
        product.updated_at = now
    Product.objects.bulk_update(to_update, ['is_serialized', 'updated_at'])
    sync_families_from_products(to_update)
    return len(to_update)


def ensure_product_is_serialized(product) -> bool:
    """نسخة المفرد من `ensure_products_are_serialized` (#233)."""
    return ensure_products_are_serialized([product]) > 0


def resolve_family_field(product, field_name: str):
    """قاعدة التعايش (#20): الحقل يُقرأ من الأب إن كان للبراند أب، وإلا من
    صفّ البراند نفسه — لا تُحذف الأعمدة المزدوجة من `Product` في هذا النطاق.

    شبكة أمانٍ للصفوف القديمة (`family_id` فارغ) والتي لن تتحرّك بهذه الهجرة؛
    وللبراندات الجديدة، مصدر الحقيقة الفعلي بعد أن يُعدَّل الأب مباشرةً لاحقاً
    (تعديل الأب مستقلٌّ خارج نطاق هذه التذكرة).
    """
    source = product.family if product.family_id else product
    return getattr(source, field_name)


# ──────────────────────────────────────────────────────────────────────────
# #21: «هذا موجود — أضف براند» — قاعدة مطابقة اسمٍ واحدة، وإلحاق براندٍ بأبٍ
# قائم (لا بديل create_product_with_family الذي يصنع أباً جديداً).
# ──────────────────────────────────────────────────────────────────────────

# مواصفة #147 (المرحلة 3أ): البدائيّة انتقلت إلى `core.text` — `partners`
# تحتاج نفس التطبيع لمطابقة موردٍ مجهول، واستيرادها من `inventory` مباشرةً
# حافّة اعتماديةٍ سيّئة. الاسم والسلوك هنا **حرفيّان** كما كانا، فلا نقطة
# استدعاء تتغيّر.
from core.text import normalize_arabic_text as normalize_product_name  # noqa: E402,F401


def build_normalized_name_index(queryset, *, fields=('name_ar', 'name_en')) -> dict:
    """فهرسُ «اسمٌ مطبَّع ← صفّ» يُبنى **مرّةً** لمن يطابق أسماءً كثيرة.

    التطبيع العربي لا يُنفَّذ في SQL (لا MySQL ولا SQLite تُطبّق الألف/الهمزة
    والتشكيل)، فالمقارنة بايثونية حتماً. ولذلك `find_by_normalized_name` تمسح
    مجموعة النتائج كاملةً في كل نداء — مقبولٌ لنداءٍ واحد (شاشة التسجيل)،
    وكارثةٌ داخل حلقة: تحويل عرضٍ بخمسين بنداً على شركةٍ بـ1490 صنفاً كان
    يحمّل 74,500 صفّاً ويطبّعها. هذه تبني الفهرس مرّةً فتصير المطابقة قاموسية.

    الأوّل يفوز عند تكرار الاسم المطبَّع — كما في المسح المتتابع تماماً.
    """
    index: dict[str, object] = {}
    for row in queryset.only('id', *fields):
        for field in fields:
            value = getattr(row, field, None)
            if not value:
                continue
            key = normalize_product_name(value)
            if key and key not in index:
                index[key] = row
    return index


def find_by_normalized_name(queryset, name: str, *, fields=('name_ar', 'name_en')):
    """قاعدة المطابقة الوحيدة لاقتراح «هذا موجود» (#21) — **موضعان** يستدعيانها
    لا واحد: شاشة تسجيل المنتج (`ProductFamily`، عبر `check-name`) وتجسيد
    المنتج المبدئي عند تحويل عرض المورّد (`logistics.services
    .materialize_quotation_draft_parties`، `Product`). أوّل تطابقٍ بعد
    التطبيع يُعاد، وإلا `None` — لا استعلام SQL يطبّع عربياً عبر MySQL/SQLite
    معاً، فالمقارنة بايثونية على أعمدة الاسم فقط (`only`).
    """
    target = normalize_product_name(name)
    if not target:
        return None
    for row in queryset.only('id', *fields):
        for field in fields:
            value = getattr(row, field, None)
            if value and normalize_product_name(value) == target:
                return row
    return None


def add_brand_to_family(*, family, brand_name: str, tenant=None, sku: str | None = None):
    """يضيف براندًا إلى منتجٍ قائم من داخل شاشة المنتج (#21).

    `create_product_with_family` أداةٌ خاطئة هنا — تصنع أباً **جديداً**. هذه
    الدالة تُلحق براندًا بأبٍ **قائم**:

    - إن كان للمنتج براندٌ ضمنيٌّ واحدٌ لا يزال بلا اسم (`Product.brand` فارغ)،
      أوّل براندٍ صريح **يُسمّيه** — تحديثٌ لصفّه القائم فيرث رصيده وتكلفته
      وحركاته وفواتيره كاملةً، لا صفٌّ جديد يظهر فارغاً بجانب رصيدٍ قديم.
    - غير ذلك (أوّل براندٍ مُسمّىً بالفعل، أو أكثر من براندٍ تحت الأب) يُنشئ
      صفّاً جديداً تحت **نفس** الأب — برصيدٍ وتكلفةٍ مستقلَّين (صفر عند
      الإنشاء)، وبلا أبٍ ثانٍ يُخترع.

    **بلا حركة مخزون ولا قيد محاسبي في الحالتين** — لا نداء هنا لـ
    `record_stock_movement` ولا `accounting.services.post_journal`.

    شركةٌ مفروضةٌ تخالف شركة الأب تُرفض قبل أي استعلامٍ أو كتابة، وبراندات
    الأب تُقرأ بفلتر شركته — صفٌّ دخيلٌ لا يُسمّى ولا يُعدّ (SEC2).
    """
    brand_name = (brand_name or '').strip()
    if not brand_name:
        raise ValidationError('اسم البراند مطلوب.')
    if tenant is not None and tenant.pk != family.tenant_id:
        raise ValidationError('البراند والمنتج من شركتين مختلفتين.')
    tenant = tenant or family.tenant

    with transaction.atomic():
        brands = list(
            Product.objects.select_for_update()
            .filter(tenant_id=family.tenant_id, family=family).order_by('id')
        )
        if len(brands) == 1 and not (brands[0].brand or '').strip():
            product = brands[0]
            product.brand = brand_name
            product.save(update_fields=['brand', 'updated_at'])
            return product, False

        # الثاني فصاعداً: صفٌّ جديدٌ يرث حقول #9 «على المنتج» من الأب — نفس
        # النسخ الدفاعي الذي يفعله `create_product_with_family` عند الإنشاء.
        create_kwargs = {}
        for name in FAMILY_FIELD_NAMES:
            attr = f'{name}_id' if hasattr(family, f'{name}_id') else name
            create_kwargs[attr] = getattr(family, attr)
        create_kwargs['sku'] = sku or generate_next_sku(tenant)

        for _ in range(5):
            try:
                with transaction.atomic():
                    product = Product.objects.create(
                        tenant=tenant, family=family, brand=brand_name, **create_kwargs,
                    )
                return product, True
            except IntegrityError:
                create_kwargs['sku'] = generate_next_sku(tenant)
    raise ValidationError('تعذّر توليد رقم منتج — أعد المحاولة.')


# ──────────────────────────────────────────────────────────────────────────
# #24: الضمّ الجماعي — منتجات قائمة هي في الحقيقة براندات منتجٍ واحد تُجمع
# تحت أبٍ واحد. **بلا حركة مخزون ولا قيد محاسبي إطلاقاً**: لا نداء هنا لـ
# `record_stock_movement` ولا `accounting.services.post_journal` — كل براند
# يحتفظ برصيده وتكلفته وحركاته وفواتيره كما هي، فقط انتساب `family` (وتطبيع
# الاسم، والبراند إن مُرِّر) يتغيّر. راجع القرار المسجَّل على #24 لتبرير
# تطبيع الاسم رغم أن #13 منعه أصلاً — السبب رُفع بعد لقطة اسم بند فاتورة
# البيع (#18).
# ──────────────────────────────────────────────────────────────────────────

MERGE_GUARD_FIELDS = ('uom_id', 'is_serialized')


def adopt_family_for_product(product, *, tenant=None):
    """يُنشئ أباً (`ProductFamily`) لمنتجٍ قديمٍ بلا أب، مرآةً لصفّه (#24-دلتا ٣).

    كل منتجٍ سُجّل قبل #20 يحمل `family_id` فارغاً — وهي **كل** بيانات الإنتاج
    القائمة. و`merge_products` كانت تشترط أن يكون للهدف أبٌ سلفاً، فترفض كل
    ضمٍّ على الكتالوج القديم برسالة «بلا منتجٍ أبٍ فوقه» — أي أن الأداة المبنيّة
    لتنظيف القديم كانت عاجزةً عن لمسه. هذا الحلّ الوحيد المتاح: لا مسار آخر في
    النظام يمنح منتجاً قائماً أباً (`create_product_with_family` تُنشئ الاثنين
    معاً لمنتجٍ **جديد**).

    الأب مرآة الصفّ بالحقول «الأبوية» نفسها التي تنسخها نقطة الإنشاء الموحّدة،
    فلا يختلف عن أبٍ أُنشئ من هناك. ولا يُمَسّ رقمٌ واحد: الأب لا يحمل أرقاماً
    أصلاً، والرصيد والتكلفة يبقيان على صفّ البراند حيث هما.

    يُعاد `False` إن كان للمنتج أبٌ سلفاً (فلا يُنشأ ثانٍ).
    """
    if product.family_id:
        return False
    owner = {'tenant': tenant} if tenant is not None else {'tenant_id': product.tenant_id}
    family_fields = {}
    for name in FAMILY_FIELD_NAMES:
        attr = f'{name}_id' if hasattr(product, f'{name}_id') else name
        family_fields[attr] = getattr(product, attr)
    family = ProductFamily.objects.create(**owner, **family_fields)
    product.family_id = family.id
    product.save(update_fields=['family_id'])
    return True


def merge_products(*, tenant, target_product_id, product_ids, brands=None, user=None):
    """يضمّ عدّة براندات قائمة تحت أبٍ واحد (#24).

    `target_product_id` يحدّد الأب الناجي (`family` الحالي لهذا البراند)؛
    باقي `product_ids` تُعاد ربطها به. المنتجات التي ليست لهذه الشركة، أو
    الموجودة أصلاً تحت نفس الأب، تُتجاهل بصمت — عزل الشركات هنا فلترةٌ لا
    خطأ (نفس اصطلاح `bulk_set_group`)، والضمّ متكرّرٌ آمن (idempotent).

    يُمنع فقط عند اختلاف وحدة القياس أو تتبّع التسلسلي (`MERGE_GUARD_FIELDS`)
    — هذان فقط، بلا موانع مخترَعة (قرار #13). المقارنة عبر `resolve_family_field`
    لأنها تُعامل الحقول «الأبوية» بقاعدة التعايش نفسها التي يقرأ منها كل شيء
    آخر في النظام.

    `brands`: تعيينٌ اختياري `{product_id: اسم البراند}` يكتبه المستخدم
    صراحةً — **بلا اقتراحٍ آلي إطلاقاً** (قرار #13/#24). الحقل الغائب من
    التعيين لا يُمَسّ. **الهدف براندٌ كباقي البراندات** (دلتا ٢): تعيينه في
    `brands[target_product_id]` يُطبَّق عليه هو أيضاً لا على الإخوة المنقولين
    وحدهم — فبعد أن يتوحّد الاسم، البراند هو المميِّز الوحيد بين صفوف المنتقي
    («اسم المنتج (البراند)»)، وترك الهدف بلا وسيلةٍ لتسميته من هنا كان يُنتج
    ضمّاً لا يميَّز صفّه عن بقية إخوته حين يبقى بلا براند.
    """
    ids = {int(i) for i in (product_ids or [])}
    ids.add(int(target_product_id))
    if len(ids) < 2:
        raise ValidationError('اختر منتجين على الأقل للضمّ.')
    brand_overrides = {
        int(k): (v or '').strip() for k, v in (brands or {}).items() if str(v or '').strip()
    }

    with transaction.atomic():
        products = list(
            Product.objects.select_for_update().select_related('family')
            .filter(tenant=tenant, id__in=ids)
        )
        by_id = {p.id: p for p in products}
        target = by_id.get(int(target_product_id))
        if target is None:
            raise ValidationError('المنتج الهدف غير موجود لهذه الشركة.')
        # دلتا ٣: هدفٌ قديمٌ بلا أب يكتسب أباً هنا بدل أن يُرفض الضمّ — انظر
        # `adopt_family_for_product`. لقطة كل منتجٍ تحفظ `family_id` كما كان
        # (وهو `None` للقديم) فالتراجع يُرجعه إلى «بلا أب» حرفياً.
        target_family_before = target.family_id
        adopt_family_for_product(target, tenant=tenant)
        target.refresh_from_db(fields=['family_id'])
        target_family = target.family

        target_guard = {f: resolve_family_field(target, f) for f in MERGE_GUARD_FIELDS}
        others = [p for p in products if p.id != target.id]
        for product in others:
            for field in MERGE_GUARD_FIELDS:
                if resolve_family_field(product, field) != target_guard[field]:
                    label = product.name_ar or product.name_en or product.sku
                    raise ValidationError(
                        f'يتعذّر ضمّ «{label}»: وحدة القياس أو التتبّع التسلسلي مختلفٌ عن الهدف.'
                    )

        snapshot = []
        moved = []

        # دلتا ٢: تعيين براند الهدف نفسه — منفصلٌ عن `moved`/`merged_product_ids`
        # عمداً: تلك تصف من *انتقل* (تغيّر أبوه)، والهدف لا يتغيّر أبوه أبداً.
        # لكن لقطته تدخل نفس `snapshot` كي يعيده `undo_product_merge` العام حرفياً.
        # ولقطته تلزم أيضاً حين اكتسب أباً للتوّ (دلتا ٣): بلا تسجيل
        # `family_id` السابق (`None`) يُبقيه التراجعُ تحت أبٍ لم يكن له — وهو
        # الأثر الذي تشترط التذكرة انعدامه. لقطةٌ واحدة تكفي للسببين معاً.
        new_target_brand = brand_overrides.get(target.id)
        brand_changes = new_target_brand is not None and new_target_brand != (target.brand or '')
        if brand_changes or target_family_before is None:
            snapshot.append({
                'product_id': target.id,
                'family_id': target_family_before,
                'brand': target.brand,
                'name_ar': target.name_ar,
                'name_en': target.name_en,
            })
        if brand_changes:
            target.brand = new_target_brand
            target.save(update_fields=['brand', 'updated_at'])

        for product in others:
            if product.family_id == target_family.id:
                continue
            snapshot.append({
                'product_id': product.id,
                'family_id': product.family_id,
                'brand': product.brand,
                'name_ar': product.name_ar,
                'name_en': product.name_en,
            })
            product.family_id = target_family.id
            product.name_ar = target_family.name_ar
            product.name_en = target_family.name_en
            if product.id in brand_overrides:
                product.brand = brand_overrides[product.id]
            product.updated_at = timezone.now()
            moved.append(product)

        if not moved:
            raise ValidationError('كل المنتجات المحدَّدة تحت المنتج نفسه بالفعل.')

        Product.objects.bulk_update(
            moved, ['family_id', 'name_ar', 'name_en', 'brand', 'updated_at'],
        )
        merge = ProductMerge.objects.create(
            tenant=tenant, target_family=target_family, snapshot=snapshot,
            created_by=user if getattr(user, 'is_authenticated', False) else None,
        )
    return merge, moved


def undo_product_merge(*, tenant, merge_id):
    """يعكس ضمّاً بالكامل من `ProductMerge.snapshot` — بلا أثر (#24).

    كل براندٍ يعود إلى أبيه وبراندِه واسمه كما كانا **حرفياً** قبل الضمّ.
    الأب الذي كان تحته لم يُحذف في الضمّ (يُترك يتيماً)، فالتراجع يجده كما هو.
    آمنٌ من التكرار: سجلّ ضمٍّ مُتراجَعٌ عنه (`undone_at` معبّأ) لا يُقبل ثانيةً.
    """
    with transaction.atomic():
        merge = (
            ProductMerge.objects.select_for_update()
            .filter(tenant=tenant, id=merge_id, undone_at__isnull=True)
            .first()
        )
        if merge is None:
            raise ValidationError('سجلّ الضمّ غير موجود لهذه الشركة، أو أُلغي مسبقاً.')

        rows = {row['product_id']: row for row in merge.snapshot}
        products = {
            p.id: p for p in
            Product.objects.select_for_update().filter(tenant=tenant, id__in=rows.keys())
        }
        restored = []
        for product_id, row in rows.items():
            product = products.get(product_id)
            if product is None:
                continue
            product.family_id = row['family_id']
            product.brand = row['brand']
            product.name_ar = row['name_ar']
            product.name_en = row['name_en']
            product.updated_at = timezone.now()
            restored.append(product)

        if restored:
            Product.objects.bulk_update(
                restored, ['family_id', 'brand', 'name_ar', 'name_en', 'updated_at'],
            )
        merge.undone_at = timezone.now()
        merge.save(update_fields=['undone_at'])
    return merge, restored


def _last_layer_unit_cost(*, tenant_id: int, product_id: int) -> Decimal:
    """آخر كلفة وحدة معروفة لمنتج — كلفة وحدة آخر طبقةٍ أُنشئت له (بصرف النظر
    عن نفادها)، أو صفر إن لم توجد طبقةٌ إطلاقاً.

    تُستعمل في موضعين عندما يكون `avg_cost` الحالي صفراً:
    1) تسعير الطبقة المؤقّتة (`is_provisional`) في `record_stock_movement` عند نفاد
       الطبقات المفتوحة و`avg_cost` صفر معاً (`avg_before` > 0، وإلا هذه الدالة، وإلا صفر).
    2) تسعير حركة فائض الجرد (`ADJUST_IN`) في `post_stocktake` عندما يكون `avg_cost` صفراً.
    """
    last = (
        StockLayer.objects.filter(tenant_id=tenant_id, product_id=product_id)
        .order_by('-layer_date', '-id')
        .only('unit_cost')
        .first()
    )
    return Decimal(str(last.unit_cost)) if last is not None else Decimal('0')


def _keeps_cost_without_layers(*, tenant_id: int, product_id: int, target: Decimal, before: Decimal) -> bool:
    """تُبقى الكلفة السابقة غير الصفرية عند هدف صفر وغياب طبقة غير مؤقتة: المؤقتة تحمل الكلفة السابقة نفسها
    فلا تشهد بكلفة جديدة، والمحفوظة هي الوحيدة لتسعير المؤقتة التالية (والعكس يمحو طبقات مستنده بـCASCADE)."""
    return target == 0 and before != 0 and not StockLayer.objects.filter(
        tenant_id=tenant_id, product_id=product_id, is_provisional=False,
    ).exists()


def _post_provisional_reconciliation_diff(*, movement, prod, real_unit_cost, details):
    """قيدُ الفرق حين يسدّ وارِدٌ طبقاتٍ مؤقّتة معلَّقة (مواصفة #137/تذكرة #136).

    المبلغ = Σ (الكلفة الحقيقية − الكلفة المؤقّتة) × الكمية المسدودة، عبر كل
    طبقةٍ شاركت في السدّ (`details`، من `inventory.fifo.reconcile_provisional`).
    يُوجَّه فرق الطبقات ذات اللقطة الثابتة (`standard`/`last_purchase`) إلى حساب
    فروقات تكلفة المبيعات، والباقي إلى ت.ب.م، والمخزون بالمجموع.

    الاتجاه — نظير `post_stocktake` بالضبط:
      الحقيقية أعلى من المخمَّنة (ت.ب.م سُجِّلت وقت البيع أقلّ من الحقيقة):
        مدين ت.ب.م / فروقات، دائن المخزون بالفرق.
      الحقيقية أقلّ من المخمَّنة: العكس — مدين المخزون / دائن ت.ب.م / فروقات.

    **بلا فحص فترة البيعة الأصلية إطلاقاً** — قرارُ مالكٍ محسوم (#136): التاريخ
    هو تاريخ حركة الورود دائماً (`movement.movement_date`)، و`post_journal`
    يتحقّق من فترة *هذا* التاريخ فقط عبر مسارها المعتاد. فرقٌ صفريٌّ إجمالاً
    (الحالة الغالبة) ⟵ لا قيد إطلاقاً — لا طبقاتٍ معلَّقة أصلاً (`details`
    فارغة) أو تطابقت الكلفتان تماماً.
    """
    if not details:
        return None

    from accounting.services import post_journal

    total_raw = Decimal('0')
    variance_raw = Decimal('0')
    for d in details:
        diff = (real_unit_cost - d.provisional_unit_cost) * d.filled_qty
        total_raw += diff
        if d.cogs_method in FIXED_SNAPSHOT_METHODS:
            variance_raw += diff
    total_diff = total_raw.quantize(Decimal('0.01'))
    variance_diff = variance_raw.quantize(Decimal('0.01'))
    cogs_diff = total_diff - variance_diff
    if not total_diff and not variance_diff:
        return None

    inv_acct = _resolve_line_account(prod, 'inventory', tenant_id=movement.tenant_id) if total_diff else None
    cogs_acct = _resolve_line_account(prod, 'cogs', tenant_id=movement.tenant_id) if cogs_diff else None
    variance_acct_id = cost_variance_account_id(movement.tenant_id) if variance_diff else None
    description = f"فرق تسوية طبقة مؤقّتة — حركة استلام #{movement.id}"
    variance_desc = f"فروقات تكلفة المبيعات — حركة استلام #{movement.id}"

    lines_data = build_cogs_adjustment_lines(
        cogs_diff=cogs_diff,
        variance_diff=variance_diff,
        inv_diff=total_diff,
        cogs_account_id=cogs_acct.id if cogs_acct else None,
        variance_account_id=variance_acct_id,
        inv_account_id=inv_acct.id if inv_acct else None,
        cogs_description=description,
        variance_description=variance_desc,
        inv_description=description,
    )

    return post_journal(
        tenant_id=movement.tenant_id,
        transaction_date=movement.movement_date,
        reference_type='STOCK_PROVISIONAL_RECONCILE',
        reference_id=movement.id,
        description=description,
        lines_data=lines_data,
    )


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
    restores_movement: StockMovement | None = None,
) -> StockMovement:
    """
    Record a stock movement and update Product stock/cost atomically.

    الكلفة من طبقات المخزون (مواصفة #137 وM5-2): كل حركةٍ واردة (IN/ADJUST_IN/
    RETURN_IN) تُنشئ طبقة كلفة (`inventory.fifo.create_layer`) بسعرها الفعلي؛
    وكل حركةٍ صادرة (OUT/ADJUST_OUT/RETURN_OUT) تستهلك الطبقات المفتوحة
    تناسبياً في AVCO وبترتيب الورود في غيره (`inventory.fifo.consume`) فتحمل
    كلفة كل جزءٍ سعر طبقته الفعلي. `Product.avg_cost` صار رقماً **مشتقّاً**
    (`inventory.fifo.derived_avg_cost`: قيمة الطبقات المفتوحة ÷ كميّتها)
    للعرض فقط، لا مصدر كلفةٍ يُبنى عليه أي احتساب، مع استثناء إبقاء الكلفة السابقة عبر `_keeps_cost_without_layers`.

    نفاد الطبقات المفتوحة قبل تغطية صرفٍ كاملاً (مخزون سالب مسموح): تُنشأ
    طبقة مؤقّتة (`is_provisional=True`) بالكمية غير المغطّاة، بآخر كلفةٍ
    معروفة (`avg_before` إن كان > 0، وإلا `_last_layer_unit_cost`، وإلا صفر)،
    ثم تُستهلك فوراً — حارس منع المخزون السالب (`SalesSettings.
    negative_stock_policy`، يمنع الصرف عند `save_only` و`block`) لا يتغيّر بحرف؛
    هذا يعالج فقط ما يتجاوزه أصلاً.

    `restores_movement`: مرّرها مع حركةٍ واردة (مرتجع بيعٍ يشير إلى حركة
    الصرف الأصلية) لاستعادة الاستهلاك عبر `inventory/fifo.py` (`restore_partial`):
    يُفكّ استهلاك أصل FIFO بعكس ترتيبه إلى طبقاته، ويُستعاد استهلاك أصل AVCO
    تناسبياً عبر طبقاته. تُشتقّ `unit_cost`/`total_cost` من كلفة الاستهلاك
    المستعاد فعلاً. يجب أن تكون من نفس الشركة ونفس المنتج، وإلا
    `ValidationError`. إن لم يكن لها صفوف استهلاك (استُعيدت من قبل) تتصرّف
    الدالة كحركةٍ واردةٍ عاديّة.
    """
    quantity = Decimal(str(quantity))
    unit_cost = Decimal(str(unit_cost))

    if quantity <= 0:
        raise ValidationError("الكمية يجب أن تكون أكبر من صفر")

    valid_types = {c[0] for c in StockMovement.MOVEMENT_TYPES}
    if movement_type not in valid_types:
        raise ValidationError(f"نوع الحركة غير صالح: {movement_type}")

    sale_issue = is_sale_issue(movement_type, reference_type)
    is_outbound = movement_type in OUTBOUND_TYPES
    with transaction.atomic():
        products = Product.objects.select_for_update()
        if is_outbound:
            from sales.models import SalesSettings
            products = products.annotate(_outbound_cogs_method=Subquery(
                SalesSettings.objects.filter(tenant_id=OuterRef('tenant_id')).values('cogs_cost_method')[:1]
            ))
        prod = products.get(pk=product.pk)
        outbound_method = prod._outbound_cogs_method if is_outbound else None
        is_avco = outbound_method == COGS_METHOD_AVCO

        qty_before = Decimal(str(prod.quantity_on_hand))
        avg_before = Decimal(str(prod.avg_cost))

        # مواصفة #137: بضاعةٌ قائمةٌ بلا طبقاتٍ تغطّيها (كلُّ صنفٍ في قاعدةٍ
        # سابقةٍ لـFIFO) تُرأب بطبقةٍ افتتاحيّةٍ محايدةٍ على الميزانية قبل أيّ
        # استهلاك — وإلّا صُنِّفت بضاعتُها «غيرَ مغطّاة» فصارت طبقةً مؤقّتة
        # وانهارت كلفةُ الصنف إلى صفرٍ من أوّل بيعة. يقع داخل قفل صفّ المنتج.
        fifo.backfill_opening_layer(
            tenant_id=prod.tenant_id, product_id=prod.pk,
            quantity_on_hand=qty_before, avg_cost=avg_before,
        )

        restore_sources = []
        if restores_movement is not None:
            restore_sources = (
                list(restores_movement)
                if isinstance(restores_movement, (list, tuple, set))
                else [restores_movement]
            )
            for src in restore_sources:
                if src.tenant_id != prod.tenant_id:
                    raise ValidationError(
                        "حركة الاستعادة (restores_movement) من شركةٍ أخرى — غير مسموح."
                    )
                if src.product_id != prod.pk:
                    raise ValidationError(
                        "حركة الاستعادة (restores_movement) تخصّ منتجاً آخر — غير مسموح."
                    )

        if movement_type in INBOUND_TYPES:
            new_qty = qty_before + quantity
        else:
            # ── منعُ المخزون السالب — قرارٌ واحدٌ على مستوى الشركة ──
            # كان للمنتج علامةُ تجاوزٍ (`Product.allow_negative_stock`) تغلب
            # الإعداد العام، بلا زرٍّ في الواجهة يكشفها: شركةٌ تقول «ممنوع»
            # وأصنافٌ تبيع بالسالب ولا سبيل لمعرفة لماذا (قيس على الإنتاج:
            # 1,490 صنفاً من 1,556 في شركةٍ واحدة، وضعها سكربتُ استيرادٍ على
            # الكلّ). حُذفت العلامة — السياسةُ إعدادٌ واحدٌ ظاهرٌ للشركة.
            if qty_before < quantity:
                from sales.models import SalesSettings
                ss = SalesSettings.objects.filter(tenant_id=tenant.TenantID if tenant else prod.tenant_id).first()
                # الصرف هو الترحيل (المسودة لا تحرّك مخزوناً): يُمنع في `save_only`
                # و`block` معاً — قاعدة `SalesSettings.policy_blocks` وحدها.
                policy = ss.negative_stock_policy if ss else SalesSettings.POLICY_ALLOW
                if SalesSettings.policy_blocks(policy, SalesSettings.STAGE_POST):
                    logger.warning(
                        "NEGATIVE STOCK BLOCKED: product=%s sku=%s qty_before=%s outbound=%s policy=%s",
                        prod.pk, prod.sku, qty_before, quantity, policy,
                    )
                    raise ValidationError(
                        f"لا يمكن صرف {quantity} من المنتج «{prod.sku}» — "
                        f"الرصيد المتاح: {qty_before}. "
                        f"تأكد من استلام البضاعة أولاً أو قم بتسوية المخزون. "
                        + SalesSettings.policy_refusal(
                            SalesSettings.NEGATIVE_STOCK_SETTING_LABEL, policy)
                    )
                else:
                    logger.warning(
                        "NEGATIVE STOCK ALLOWED: product=%s sku=%s qty_before=%s outbound=%s policy=%s",
                        prod.pk, prod.sku, qty_before, quantity, policy,
                    )

            new_qty = qty_before - quantity

        new_qty = new_qty.quantize(Decimal('0.0001'))

        # الصفّ يُنشأ أولاً (consume/restore تحتاجانه)؛ unit_cost/total_cost
        # أدناه قيمٌ مؤقّتة تُستبدَل بعد عمليات FIFO عبر save(update_fields=...).
        movement = StockMovement.objects.create(
            tenant=tenant or prod.tenant,
            branch=branch,
            warehouse=warehouse,
            product=prod,
            movement_type=movement_type,
            quantity=quantity,
            unit_cost=unit_cost,
            total_cost=Decimal('0'),
            reference_type=reference_type,
            reference_id=reference_id,
            partner=partner,
            movement_date=movement_date,
            notes=notes or '',
            quantity_before=qty_before,
            quantity_after=new_qty,
            avg_cost_before=avg_before,
            avg_cost_after=avg_before,
        )

        if movement_type in INBOUND_TYPES:
            # مرتجعٌ يشير إلى صرفه الأصليّ: يُستعاد **بمقدار الكميّة الراجعة
            # وحدها** — استهلاكُ أصل FIFO يُفكّ بعكس ترتيب الاستهلاك فتعود
            # البضاعة إلى طبقاتها، واستهلاكُ أصل AVCO يُستعاد تناسبياً عبر
            # طبقاته. والراجعُ الزائد عمّا استُهلك (مرتجعٌ أكبر من البيعة)
            # يسقط إلى المسار العاديّ أدناه بطبقةٍ جديدةٍ للفائض وحده.
            restored = (
                fifo.restore_partial(movements=restore_sources, quantity=quantity, restored_by=movement)
                if restore_sources else None
            )
            if restored is not None and restored.quantity > 0:
                total_cost = restored.cost.quantize(Decimal('0.01'))
                surplus = (quantity - restored.quantity).quantize(Decimal('0.0001'))
                if surplus > 0:
                    surplus_cost = (
                        restored.cost / restored.quantity
                    ).quantize(Decimal('0.0001'))
                    fifo.create_layer(
                        movement=movement, quantity=surplus, unit_cost=surplus_cost,
                    )
                    total_cost = (total_cost + surplus * surplus_cost).quantize(Decimal('0.01'))
                # تعكس الطرق الثابتة لقطة الأصل تراكمياً؛ وغيرها قيمة الطبقة.
                # انظر docs/decisions/cogs_cost_methods.md §3.3.
                if movement_type == 'RETURN_IN':
                    snapshot = _fixed_cogs_reversal(restored, restore_sources, total_cost)
                    if snapshot is not None:
                        movement.cogs_cost, movement.cogs_method = snapshot
                unit_cost = (
                    (total_cost / quantity).quantize(Decimal('0.0001'))
                    if quantity > 0 else Decimal('0')
                )
            else:
                # حركةٌ واردةٌ عادية (بلا restores_movement، أو restores_movement
                # بلا صفوف استهلاك — استُعيدت من قبل): طبقة جديدة كالمعتاد.
                #
                # مرتجعُ بيعٍ بلا كلفةٍ صريحة: كلفتُه المتوسّطُ الجاري — وهو تحت
                # FIFO رقمٌ **مشتقٌّ** من الطبقات المفتوحة (`derived_avg_cost`)
                # لا متوسّطٌ مرجَّح. المسارُ الصادق أن يشير المرتجع إلى حركة
                # الصرف الأصلية عبر `restores_movement` فيعود لطبقته بالضبط؛
                # وهذا احتياطٌ لمن لم يمرّرها بعد. بدونه تدخل البضاعة الراجعة
                # **بكلفة صفر** فتُفرَّغ قيمةُ المخزون ويُنفَخ ربحُ كل بيعةٍ
                # تستهلكها لاحقاً — انحدارٌ صامت لا يكشفه إلا الميزان.
                if movement_type == 'RETURN_IN' and unit_cost == 0:
                    unit_cost = avg_before
                # مواصفة #137/تذكرة #136: سدّ الطبقات المؤقّتة المعلَّقة (بيوعٌ
                # على مخزون سالب) أوّلاً بهذا الوارِد قبل أن تُنشأ طبقةٌ جديدة
                # بالباقي — هذا ما يُصلح ثابت Σ remaining_qty == quantity_on_hand.
                #
                # استثناءٌ واحد: WAREHOUSE_TRANSFER موثَّقٌ صراحةً (`Warehouse
                # Transfer`/`post_warehouse_transfer`) بأنه نقلٌ موقعيٌّ صافي
                # أثره على إجمالي الشركة صفرٌ دائماً وبلا أي قيدٍ محاسبي. صرفُ
                # التحويل نفسه (الخطوة التي سبقت هذه مباشرةً، نفس المستند) هو
                # مصدر أي طبقةٍ مؤقّتة هنا حين يفتقر المنتج لطبقاتٍ حقيقية خلفه
                # (بياناتٌ قديمة سابقة على FIFO) — لو سوّى استلامُ التحويل ذلك
                # المعلَّق الذي خلقه هو نفسه للتوّ لتصفّرت الطبقة الجديدة
                # (remaining_qty) وانكسر افتراض «صافي الشركة لا يتغيّر»، فيبقى
                # المسار القديم (طبقة جديدة عادية بلا تسوية) لهذا النوع وحده.
                if reference_type == 'WAREHOUSE_TRANSFER':
                    fifo.create_layer(movement=movement, quantity=quantity, unit_cost=unit_cost)
                    total_cost = (quantity * unit_cost).quantize(Decimal('0.01'))
                else:
                    reconcile_result = fifo.reconcile_provisional(
                        movement=movement, quantity=quantity, unit_cost=unit_cost,
                    )
                    total_cost = (quantity * unit_cost).quantize(Decimal('0.01'))
                    _post_provisional_reconciliation_diff(
                        movement=movement, prod=prod, real_unit_cost=unit_cost,
                        details=reconcile_result.details,
                    )
        else:
            consume_method = COGS_METHOD_AVCO if is_avco else COGS_METHOD_FIFO
            result = fifo.consume(movement=movement, quantity=quantity, method=consume_method)
            total_consumed_cost = result.cost
            if result.uncovered_qty > 0:
                # آخر كلفة معروفة: avg_before إن كان > 0، وإلا كلفة وحدة آخر
                # طبقةٍ للمنتج (_last_layer_unit_cost)، وإلا صفر.
                last_known_cost = (
                    avg_before if avg_before > 0
                    else _last_layer_unit_cost(tenant_id=prod.tenant_id, product_id=prod.pk)
                )
                fifo.create_layer(
                    movement=movement, quantity=result.uncovered_qty,
                    unit_cost=last_known_cost, provisional=True,
                )
                extra = fifo.consume(movement=movement, quantity=result.uncovered_qty, method=consume_method)
                total_consumed_cost += extra.cost
                logger.warning(
                    "NEGATIVE STOCK ALLOWED: product=%s sku=%s — طبقة مؤقّتة (is_provisional) "
                    "أُنشئت بكلفة وحدة %s لتغطية %s وحدة غير مغطّاة بالطبقات المفتوحة.",
                    prod.pk, prod.sku, last_known_cost, result.uncovered_qty,
                )
            total_cost = total_consumed_cost.quantize(Decimal('0.01'))
            unit_cost = (
                (total_cost / quantity).quantize(Decimal('0.0001'))
                if quantity > 0 else Decimal('0')
            )

        new_avg = fifo.derived_avg_cost(tenant_id=prod.tenant_id, product_id=prod.pk)
        target = new_avg.quantize(Decimal('0.0001'))
        final_avg = avg_before.quantize(Decimal('0.0001')) if _keeps_cost_without_layers(
            tenant_id=prod.tenant_id, product_id=prod.pk, target=target, before=avg_before,
        ) else target

        movement.unit_cost = unit_cost
        movement.total_cost = total_cost
        movement.avg_cost_after = final_avg
        if sale_issue:
            apply_sale_cogs_snapshot(movement, method=outbound_method)
        elif is_avco:
            movement.cogs_method = COGS_METHOD_AVCO
        update_fields = ['unit_cost', 'total_cost', 'avg_cost_after']
        if movement.cogs_cost is not None:
            update_fields.append('cogs_cost')
        if movement.cogs_method is not None:
            update_fields.append('cogs_method')
        movement.save(update_fields=update_fields)

        prod.quantity_on_hand = new_qty
        prod.avg_cost = final_avg
        prod.save(update_fields=['quantity_on_hand', 'avg_cost'])

        logger.info(
            "Stock movement #%d: %s %s of product %s (%s → %s)",
            movement.id, movement_type, quantity,
            prod.sku, qty_before, new_qty,
        )

    return movement


def _restore_outbound_layers(movements) -> dict[int, tuple[Decimal, Decimal]]:
    """يردّ استهلاكَ كلّ حركةٍ صادرة إلى طبقاتها (`fifo.restore_partial`) قبل
    حذفها، ويُرجع ما **لم** يُردّ: {المنتج ← (الكميّة، قيمتها بكلفة حركتها)}.

    صرفٌ سبق FIFO لا صفوفَ استهلاكٍ له، فلا يعود من وحداته شيءٌ إلى طبقة —
    يُمرَّر الناتج إلى `_recompute_product_stock` فتُغطّى تلك الوحدات بكلفة حركتها
    نفسِها: عينُ المبلغ الذي يعود إلى حساب المخزون بحذف قيدها.
    """
    unrestored: dict[int, tuple[Decimal, Decimal]] = {}
    for m in movements:
        if m.movement_type not in OUTBOUND_TYPES:
            continue
        restored = fifo.restore_partial(movements=[m])
        missing = Decimal(str(m.quantity)) - restored.quantity
        if missing <= 0:
            continue
        qty, value = unrestored.get(m.product_id, (Decimal('0'), Decimal('0')))
        unrestored[m.product_id] = (
            qty + missing, value + missing * Decimal(str(m.unit_cost or 0)),
        )
    return unrestored


def _unlayered_inbound_quantities(movements) -> dict[int, tuple[Decimal, Decimal]]:
    """{المنتج ← (كميّة، قيمة) الوارد الذي لا طبقةَ له} — يُقرأ **قبل** الحذف. القيمةُ بكلفة
    الحركة: ما يخرج من حساب المخزون بحذف قيدها، فيُقصّ من الافتتاحيّة بها لا بمتوسّطها.

    كلُّ وارِدٍ بعد FIFO يُنشئ طبقةً (`create_layer` أو `reconcile_provisional`)، فوارِدٌ
    بلا طبقة سبق FIFO وذابت بضاعتُه في الافتتاحيّة. `RETURN_IN` مستثنًى: مرتجعُ بيعٍ
    يعود إلى طبقته الأصليّة (`restores_movement`) لا يُنشئ طبقةً خاصّة به أيضاً.
    """
    inbound = [
        m for m in movements
        if m.movement_type in INBOUND_TYPES and m.movement_type != 'RETURN_IN'
    ]
    if not inbound:
        return {}
    layered = set(
        StockLayer.objects.filter(source_movement_id__in=[m.id for m in inbound])
        .values_list('source_movement_id', flat=True)
    )
    result: dict[int, tuple[Decimal, Decimal]] = {}
    for m in inbound:
        if m.id not in layered:
            qty, value = result.get(m.product_id, (Decimal('0'), Decimal('0')))
            mqty = Decimal(str(m.quantity))
            result[m.product_id] = (qty + mqty, value + mqty * Decimal(str(m.unit_cost or 0)))
    return result


def _reverse_provisional_reconciliations(movements) -> None:
    """قبل حذف حركاتٍ واردة: يُعيد فتحَ ما سدّته من طبقاتٍ مؤقّتة (`fifo.unreconcile`)
    ويحذف قيدَ فرق تسويتها (`STOCK_PROVISIONAL_RECONCILE` بمرجع الحركة).

    القيدُ بمرجع **الحركة** لا المستند، فحذفُ قيود المستند (`unpost_document`) لا يطاله:
    كان يبقى يتيماً في الدفتر، وإعادةُ الترحيل تُطلع قيداً ثانياً للفرق نفسه. وتاريخُه
    تاريخُ الحركة نفسها، فحارسُ الفترة حارسُ المستدعي على تواريخ حركاته
    (`accounting.services.assert_dates_open_for_unpost` في `unpost_document` و`void_goods_receipt`).
    """
    inbound = [m for m in movements if m.movement_type in INBOUND_TYPES]
    if not inbound:
        return
    from accounting.models import JournalHeader

    for m in inbound:
        fifo.unreconcile(m)
    for header in JournalHeader.objects.filter(
        tenant_id=inbound[0].tenant_id,
        reference_type='STOCK_PROVISIONAL_RECONCILE',
        reference_id__in=[m.id for m in inbound],
    ):
        # حذفُ الترويسة يُسقط أسطرها (CASCADE) — نمطُ `unpost_document` نفسُه.
        header.delete()


def _assert_layers_not_consumed_elsewhere(movement_ids) -> None:
    """⚠️ طبقةٌ أنتجتها هذه الحركات واستهلكها صرفٌ من خارجها ⟵ `ValidationError`.

    `StockLayer.source_movement` بـCASCADE: حذفُ حركةٍ واردة يمحو طبقتها **وصفوف
    استهلاكها** (`StockLayerConsumption.layer` بـCASCADE أيضاً) — فيضيع سجلُّ كلفة
    مبيعاتٍ لاحقة بلا إنذار. حارسٌ واحدٌ لكلّ حذفٍ لحركات: `reverse_stock_movements`
    و`logistics.services.void_goods_receipt`.
    """
    produced_layer_ids = list(
        StockLayer.objects.filter(source_movement_id__in=list(movement_ids))
        .values_list('id', flat=True)
    )
    if not produced_layer_ids:
        return
    leaking = (
        StockLayerConsumption.objects
        .filter(layer_id__in=produced_layer_ids)
        .exclude(movement_id__in=list(movement_ids))
        .select_related('layer__product')
        .first()
    )
    if leaking is not None:
        product = leaking.layer.product
        label = product.name_ar or product.name_en or product.sku or f"#{product.pk}"
        raise ValidationError(
            f"يتعذّر التراجع عن هذا المستند — بضاعةٌ منه للمنتج «{label}» "
            "بيعت فعلاً (استُهلكت طبقتها بحركةٍ لاحقة خارج هذا المستند). "
            "ألغِ ترحيل تلك الحركة أولاً."
        )


def _recompute_product_stock(product: Product, unrestored=None, unlayered_inbound=None) -> None:
    """أعد احتساب رصيد منتج بإعادة تشغيل كل حركاته المتبقية، ومتوسط تكلفته من
    طبقات FIFO المفتوحة (مواصفة #137 المرحلة 2).

    تُستدعى بعد حذف حركات مستند ما (إلغاء الترحيل/الحذف) لتعيد ضبط
    quantity_on_hand بالمشي في دفتر الحركات المتبقية (كما كانت دائماً)،
    و avg_cost من `inventory.fifo.derived_avg_cost` (قيمة الطبقات المفتوحة ÷
    كميّتها) بدل صيغة WAC القديمة — الطبقات نفسها **لا تُعاد بناؤها هنا**؛
    حالتها بعد `reverse_stock_movements` (التي تردّ الاستهلاك بـ
    `_restore_outbound_layers` قبل الحذف) هي مصدر الحقيقة.
    وعند هدف صفر لمنتجٍ لا تبقى له طبقة حقيقية (غير مؤقتة) تُحفظ الكلفة السابقة غير الصفرية، فهي
    الوحيدة المعروفة لتسعير الطبقة المؤقتة لاحقاً.

    ورصيدٌ لا تغطّيه الطبقات يُرأب قبل الاشتقاق بـ`fifo.backfill_opening_layer`
    — كما في `record_stock_movement` — وإلّا اشتُقّت الكلفةُ من رتلٍ فارغٍ
    **صفراً** وأُعيد ترحيلُ مبيعات الصنف بكلفة صفر (شركة 6، 16/09/2026). على
    مرحلتين: الكميّةُ اليتيمةُ القائمة بكلفة `avg_cost` الملتقطة قبل الكتابة
    فوقه، ثمّ `unrestored` (كميّة، قيمة) — وحداتُ صرفٍ أُلغي بلا صفوف استهلاك
    (`_restore_outbound_layers`) — بكلفتها المقيَّدة. والرأبُ يقيس الفجوةَ بعد
    الردّ فلا يُضاعف ما أُعيد.

    والعكس: `unlayered_inbound` (كميّةُ وقيمةُ وارِدٍ محذوفٍ سبق FIFO،
    `_unlayered_inbound_quantities`) تُقصّ من الطبقات الافتتاحيّة التي ذابت فيها
    (`fifo.trim_opening_layers`) — وإلّا بقيت الطبقاتُ أكثرَ من الرصيد. وفائضٌ يبقى
    بعد ذلك (سببُه غيرُ وارِدٍ محذوف) يُسجَّل تحذيراً لا يُقصّ: أيُّ طبقةٍ هي الوهميّة
    لا يُعرف من هنا — `manage.py check_fifo_layers` يعرضه.
    """
    with transaction.atomic():
        prod = Product.objects.select_for_update().get(pk=product.pk)
        book_avg = Decimal(str(prod.avg_cost or 0))
        movements = (
            StockMovement.objects.filter(product=prod)
            .order_by('movement_date', 'id')
        )
        qty = Decimal('0')
        for m in movements:
            mqty = Decimal(str(m.quantity))
            if m.movement_type in INBOUND_TYPES:
                qty += mqty
            else:
                qty -= mqty
        prod.quantity_on_hand = qty.quantize(Decimal('0.0001'))
        if unlayered_inbound:
            removed_qty, removed_value = unlayered_inbound
            fifo.trim_opening_layers(
                tenant_id=prod.tenant_id, product_id=prod.pk,
                quantity_on_hand=prod.quantity_on_hand, max_qty=removed_qty,
                removed_value=removed_value,
            )
        returned_qty, returned_value = unrestored or (Decimal('0'), Decimal('0'))
        fifo.backfill_opening_layer(
            tenant_id=prod.tenant_id, product_id=prod.pk,
            quantity_on_hand=prod.quantity_on_hand - returned_qty, avg_cost=book_avg,
        )
        if returned_qty > 0:
            fifo.backfill_opening_layer(
                tenant_id=prod.tenant_id, product_id=prod.pk,
                quantity_on_hand=prod.quantity_on_hand,
                avg_cost=returned_value / returned_qty,
            )
        target = fifo.derived_avg_cost(
            tenant_id=prod.tenant_id, product_id=prod.pk,
        ).quantize(Decimal('0.0001'))
        prod.avg_cost = book_avg if _keeps_cost_without_layers(
            tenant_id=prod.tenant_id, product_id=prod.pk, target=target, before=book_avg,
        ) else target
        prod.save(update_fields=['quantity_on_hand', 'avg_cost'])
        for gap in fifo.layer_balance_gaps(tenant_id=prod.tenant_id, product_ids=[prod.pk]):
            if gap['excess'] > 0:
                logger.warning(
                    "FIFO LAYERS EXCEED STOCK: product=%s sku=%s on_hand=%s open_layers=%s — "
                    "راجع check_fifo_layers.",
                    prod.pk, prod.sku, gap['quantity_on_hand'], gap['open_qty'],
                )


def _undo_layer_restorations(*, tenant_id, movement_ids):
    """اقفل المنتجات ثم استعادات المرتجع فاللاحقة ثم استهلاكات الأصل فالطبقات، واحرس الأثر واعكسه."""
    if not movement_ids or not StockLayerRestoration.objects.filter(
        tenant_id=tenant_id, movement_id__in=movement_ids,
    ).exists():
        return
    product_ids = StockMovement.objects.filter(
        tenant_id=tenant_id, pk__in=movement_ids,
    ).values_list('product_id', flat=True)
    products = {product.pk: product for product in Product.objects.select_for_update().filter(
        tenant_id=tenant_id, pk__in=product_ids,
    ).order_by('pk')}
    restorations = list(StockLayerRestoration.objects.select_for_update().filter(
        tenant_id=tenant_id, movement_id__in=movement_ids,
    ).order_by('-id'))
    if not restorations:
        return
    origin_ids = {row.origin_movement_id for row in restorations}
    origin_keys = {row[0]: tuple(row[1:]) for row in StockMovement.objects.filter(
        tenant_id=tenant_id, pk__in=origin_ids,
    ).values_list('id', 'reference_type', 'reference_id', 'product_id')}
    origin_scope = Q()
    for reference_type, reference_id, product_id in set(origin_keys.values()):
        origin_scope |= Q(origin_movement__reference_type=reference_type,
                          origin_movement__reference_id=reference_id,
                          origin_movement__product_id=product_id)
    later = list(StockLayerRestoration.objects.select_for_update(of=('self',)).filter(
        origin_scope, tenant_id=tenant_id,
        movement__movement_type='RETURN_IN', movement_id__gt=min(movement_ids),
    ).exclude(movement_id__in=movement_ids).values_list(
        'origin_movement__reference_type', 'origin_movement__reference_id',
        'origin_movement__product_id', 'movement_id',
    ))
    for row in restorations:
        if any((reference_type, reference_id, product_id) == origin_keys[row.origin_movement_id]
               and later_id > row.movement_id
               for reference_type, reference_id, product_id, later_id in later):
            product = products[origin_keys[row.origin_movement_id][2]]
            label = product.name_ar or product.name_en or product.sku or f"#{product.pk}"
            raise ValidationError(
                f"لا يمكن إلغاء ترحيل هذا المرتجع للمنتج «{label}»: مرتجعٌ لاحق أعاد كمياتٍ من فاتورة البيع نفسها. ألغِ ترحيل المرتجع اللاحق أولاً."
            )
    layer_ids = {row.layer_id for row in restorations}
    consumptions = {}
    for consumption in StockLayerConsumption.objects.select_for_update().filter(
        tenant_id=tenant_id, movement_id__in=origin_ids, layer_id__in=layer_ids,
    ).order_by('-id'):
        key = (consumption.movement_id, consumption.layer_id, consumption.unit_cost)
        consumptions.setdefault(key, consumption)
    layers = {layer.pk: layer for layer in StockLayer.objects.select_for_update(of=('self',)).filter(
        tenant_id=tenant_id, pk__in=layer_ids,
    ).select_related('product').order_by('id')}
    totals = {}
    for row in restorations:
        totals[row.layer_id] = (totals.get(row.layer_id, Decimal('0')) + row.quantity).quantize(fifo.Q4)
    for layer_id, quantity in totals.items():
        layer = layers[layer_id]
        if quantity > layer.remaining_qty:
            product = layer.product
            label = product.name_ar or product.name_en or product.sku or f"#{product.pk}"
            raise ValidationError(
                f"لا يمكن إلغاء ترحيل المرتجع للمنتج «{label}» لأن بضاعته استُهلكت في حركة لاحقة. ألغِ ترحيل تلك الحركة أولاً."
            )
    changed = {}
    created = []
    for row in restorations:
        layer = layers[row.layer_id]
        layer.remaining_qty = (layer.remaining_qty - row.quantity).quantize(fifo.Q4)
        key = (row.origin_movement_id, row.layer_id, row.unit_cost)
        consumption = consumptions.get(key)
        if consumption:
            consumption.quantity = (consumption.quantity + row.quantity).quantize(fifo.Q4)
        else:
            consumption = StockLayerConsumption(
                tenant_id=tenant_id, movement_id=row.origin_movement_id,
                layer=layer, quantity=row.quantity.quantize(fifo.Q4), unit_cost=row.unit_cost.quantize(fifo.Q4),
            )
            created.append(consumption)
            consumptions[key] = consumption
        if consumption.pk:
            changed[key] = consumption
    # ترتيب القائمة يحفظ ترتيب إنشاء صفوف الاستهلاك الأصلي.
    StockLayerConsumption.objects.bulk_create(created)
    StockLayerConsumption.objects.bulk_update(changed.values(), ['quantity'])
    for layer in layers.values():
        layer.save(update_fields=['remaining_qty'])


def reverse_stock_movements(*, tenant_id, reference_id, reference_types) -> int:
    """احذف حركات المخزون التي ولّدها مستند معيّن وأعد احتساب أرصدة منتجاته.

    أولاً يُعكس أثر استعادة المرتجع بعد حارسَي المرتجع اللاحق ونقص الطبقة؛
    المرتجع القديم بلا سجلات استعادة يبقى على سلوكه السابق.

    تُستخدم في «إلغاء الترحيل»/الحذف لإرجاع المخزون لما كان عليه قبل المستند.
    النطاق محصور تماماً بـ (tenant, reference_id, reference_type ∈ reference_types)
    فلا تُمَسّ حركات أي مستند آخر. تُرجع عدد الحركات المحذوفة.

    مواصفة #137 المرحلة 2 — ثغرةٌ سُدّت هنا: `StockLayer.source_movement` بـ
    `on_delete=CASCADE`، فحذف حركةٍ واردة (هذا المستند) يمحو طبقتها **وصفوف
    استهلاكها** بصمت (`StockLayerConsumption.layer` بـCASCADE أيضاً) — حتى لو
    كانت مبيعاتٌ لاحقة (خارج هذا المستند) قد أكلت منها، فيُفقَد سجلّ كلفة تلك
    المبيعات بلا إنذار. **حارسٌ صريحٌ هنا** (لا اعتماد على `find_stock_dependents`
    القائمة — قد تمسك الحالة وقد لا تمسكها): إن كانت أيُّ طبقةٍ أنتجتها حركةٌ من
    هذا المستند قد استُهلكت بحركةٍ **ليست** ضمنه، تُرفع `ValidationError` قبل
    أي حذف. ثم تُستعاد كل حركةٍ صادرة من هذا المستند إلى طبقاتها الأصلية
    (`inventory.fifo.restore`) قبل الحذف — فلا يُفقَد موضعها في رتل FIFO.
    """
    if not reference_types:
        return 0
    movements = list(
        StockMovement.objects.filter(
            tenant_id=tenant_id,
            reference_id=reference_id,
            reference_type__in=list(reference_types),
        ).select_related('product')
    )
    if not movements:
        return 0

    movement_ids = [m.id for m in movements]

    # ⚠️ الحارس الصريح: طبقةٌ أنتجها هذا المستند واستهلكها صرفٌ من خارجه.
    _assert_layers_not_consumed_elsewhere(movement_ids)
    unlayered_inbound = _unlayered_inbound_quantities(movements)

    affected_products = {m.product_id: m.product for m in movements}
    count = len(movements)
    with transaction.atomic():
        _undo_layer_restorations(tenant_id=tenant_id, movement_ids=movement_ids)
        # الرَّدّ: كل حركةٍ صادرة ضمن هذا المستند تعيد كميّتها إلى طبقاتها
        # الأصلية وموقعها في رتل FIFO — قبل الحذف لا بعده، وضمن نفس المعاملة
        # الذرّية كي لا يبقى ردٌّ جزئيٌّ بلا حذفٍ يتبعه عند أي عطل.
        _reverse_provisional_reconciliations(movements)
        unrestored = _restore_outbound_layers(movements)
        StockMovement.objects.filter(id__in=movement_ids).delete()
    for prod in affected_products.values():
        _recompute_product_stock(
            prod, unrestored.get(prod.pk), unlayered_inbound=unlayered_inbound.get(prod.pk),
        )
    logger.info(
        "reverse_stock_movements: deleted %d movements ref=%s types=%s products=%d",
        count, reference_id, list(reference_types), len(affected_products),
    )
    return count


# أنواع حركات تُورِّد المخزون (يُبنى عليها لاحقاً) مقابل التي تستهلكه.
_SUPPLY_MOVEMENTS = ("IN", "ADJUST_IN", "RETURN_IN")
_CONSUME_MOVEMENTS = ("OUT", "ADJUST_OUT", "RETURN_OUT")

# تسميات عربية لأنواع مراجع الحركات (لرسالة الاعتمادية عند منع التراجع).
_REFERENCE_LABELS = {
    "SALE": "فاتورة بيع",
    "STOCK_ISSUE": "إذن صرف",
    "PURCHASE_INVOICE": "فاتورة شراء",
    "SHIPMENT": "شحنة",
    "DEAL": "صفقة",
    "CLEARANCE": "تخليص جمركي",
    "WAREHOUSE_TRANSFER": "تحويل مستودعي",
    "STOCKTAKE": "جرد",
    "GOODS_RECEIPT": "سند استلام",
    "GOODS_RETURN": "مرتجع إرسالية",
    "PURCHASE_RETURN": "مرتجع شراء قديم مجمّع",
    "DELIVERY_NOTE": "سند تسليم",
    "SERVICE_ISSUE": "أمر صيانة (قطع كفالة)",
    "SERVICE_RESTOCK": "أمر صيانة (عودة وحدة معطوبة)",
    "MANUAL": "حركة يدوية",
}


def _dependent_label(reference_type, reference_id, tenant_id) -> str:
    """تسمية مقروءة للمستند المعتمِد — رقم الفاتورة للبيع/الصرف وإلا «النوع #المعرّف»."""
    noun = _REFERENCE_LABELS.get(reference_type, reference_type)
    number = None
    try:
        if reference_type in ("SALE", "STOCK_ISSUE"):
            from sales.models import SalesInvoice
            inv = (
                SalesInvoice.objects.filter(tenant_id=tenant_id, id=reference_id)
                .only("invoice_number")
                .first()
            )
            if inv:
                number = inv.invoice_number
    except Exception:  # noqa: BLE001 — التسمية تجميلية، لا تُفشل الحارس
        number = None
    return f"{noun} {number}" if number else f"{noun} #{reference_id}"


def find_stock_dependents(*, tenant_id, reference_id, reference_types) -> list[dict]:
    """ابحث عن المستندات اللاحقة المعتمِدة على المخزون/التكلفة الذي وفّره مستند.

    عند التراجع عن ترحيل مستند **مُورِّد للمخزون** (شراء/استلام/تسوية إضافة)، فإن
    أي حركة **صرف/بيع لاحقة** على نفس المنتجات تكون قد استهلكت رصيده وبُنيت تكلفتها
    (COGS) على متوسط التكلفة المتضمِّن هذا المستند. حذف المستند يُيتّم تلك الحركات
    وقيودها (تكلفة المبيعات…). تُرجع قائمة المستندات المعتمِدة (نوع/رقم/منتجات)
    لمنع الحذف. قائمة فارغة ⇒ لا اعتمادية (يجوز التراجع).

    مستند **مستهلِك** (بيع/صرف) لا تابعين له — التراجع عنه يحرّر مخزوناً فقط.
    """
    if not reference_types:
        return []
    own = list(
        StockMovement.objects.filter(
            tenant_id=tenant_id,
            reference_id=reference_id,
            reference_type__in=list(reference_types),
        ).only("id", "product_id", "movement_type")
    )
    if not own:
        return []
    supply_products = {m.product_id for m in own if m.movement_type in _SUPPLY_MOVEMENTS}
    if not supply_products:
        return []
    anchor_id = min(m.id for m in own)
    dependents = (
        StockMovement.objects.filter(
            tenant_id=tenant_id,
            product_id__in=supply_products,
            movement_type__in=_CONSUME_MOVEMENTS,
            id__gt=anchor_id,
        )
        .exclude(reference_type__in=list(reference_types), reference_id=reference_id)
        .select_related("product")
        .order_by("id")
    )
    grouped: dict[tuple, dict] = {}
    for m in dependents:
        key = (m.reference_type, m.reference_id)
        entry = grouped.setdefault(key, {
            "reference_type": m.reference_type,
            "reference_id": m.reference_id,
            "label": _dependent_label(m.reference_type, m.reference_id, tenant_id),
            "products": set(),
        })
        p = m.product
        entry["products"].add(p.name_ar or p.name_en or p.sku or f"#{m.product_id}")
    result = []
    for entry in grouped.values():
        entry["products"] = sorted(entry["products"])
        result.append(entry)
    if result:
        logger.info(
            "find_stock_dependents: ref=%s types=%s -> %d dependent document(s)",
            reference_id, list(reference_types), len(result),
        )
    return result


def receive_shipment_stock(shipment, movement_date=None):
    """
    Create IN movements for all deal items in a cleared shipment.
    Called when shipment status changes to Cleared.

    تكلفة الاستلام (unit_cost) تُحدَّد بترتيب الأولوية:
      1) landed_unit_price_ils من PurchaseInvoiceItem للصفقة/الشحنة (إن وُجد فاتورة شراء
         مُستَوردة من التخليص الجمركي) — هذه هي التكلفة الحقيقية النازلة.
      2) unit_price من LogisticsDealItem (سعر الصفقة الأصلي) — احتياطي إن لم تتم الفوترة بعد.

    ملاحظة محاسبية: هذه الدالة تُحدّث WAC (متوسط التكلفة) في المخزون الفرعي (Subledger) فقط.
    القيد المحاسبي في GL (Dr Inventory / Cr AP) يُنشأ من PurchaseInvoice.post_to_accounting.
    لذا ينبغي استيراد فاتورة الشراء قبل إكمال "Cleared" للحصول على landed cost.
    """
    import datetime
    from decimal import Decimal
    from logistics.models import LogisticsShipmentDeal, PurchaseInvoice, PurchaseInvoiceItem

    if movement_date is None:
        movement_date = shipment.arrival_date or timezone.localdate()

    links = LogisticsShipmentDeal.objects.filter(
        shipment=shipment,
    ).select_related('deal', 'deal__partner')

    created = []
    for link in links:
        deal = link.deal

        # محاولة إيجاد فاتورة شراء لهذه الصفقة/الشحنة — تحتوي على landed_unit_price_ils
        pi_items_by_product: dict[int, PurchaseInvoiceItem] = {}
        pi = (
            PurchaseInvoice.objects
            .filter(tenant=deal.tenant, shipment=shipment, deal=deal)
            .prefetch_related('items')
            .first()
        )
        if pi:
            for pi_item in pi.items.all():
                if pi_item.product_id:
                    pi_items_by_product[pi_item.product_id] = pi_item

        items = deal.items.select_related('product').filter(is_deleted=False)
        for item in items:
            # Idempotency key includes deal to handle same product across multiple deals
            existing = StockMovement.objects.filter(
                reference_type='SHIPMENT',
                reference_id=shipment.pk,
                product=item.product,
                notes__contains=f"صفقة {deal.ref_number}",
            ).exists()
            if existing:
                continue

            # تحديد تكلفة الوحدة — أفضلية لـ landed cost
            pi_item = pi_items_by_product.get(item.product_id) if item.product_id else None
            landed = None
            if pi_item and pi_item.landed_unit_price_ils is not None:
                try:
                    landed = Decimal(str(pi_item.landed_unit_price_ils))
                    if landed <= 0:
                        landed = None
                except Exception:
                    landed = None

            unit_cost = landed if landed else Decimal(str(item.unit_price or 0))
            cost_source = "landed" if landed else "deal_unit_price"

            mv = record_stock_movement(
                product=item.product,
                movement_type='IN',
                quantity=item.quantity,
                unit_cost=unit_cost,
                reference_type='SHIPMENT',
                reference_id=shipment.pk,
                partner=deal.partner,
                movement_date=movement_date,
                notes=(
                    f"شحنة {shipment.shipment_number} | صفقة {deal.ref_number} "
                    f"| تكلفة: {cost_source}"
                ),
                tenant=deal.tenant,
            )
            created.append(mv)

    return created


def warn_landed_cost_mismatch(purchase_invoice):
    """تحذير فقط (لا تسويات تلقائية خطيرة): إن كانت فاتورة الشراء وُرِّدت بعد أن سُلِّمت
    الشحنة (stock IN سُجِّل بسعر الصفقة بدل landed)، نُسجّل تحذيراً في السجلات ليقوم
    المستخدم بمراجعة متوسط التكلفة يدوياً.

    يمكن استدعاؤها من PurchaseInvoice.post_to_accounting لتنبيه المحاسب.
    """
    from decimal import Decimal

    if not purchase_invoice or not purchase_invoice.shipment_id:
        return []

    warnings = []
    for pi_item in purchase_invoice.items.select_related('product').all():
        if not pi_item.product_id or pi_item.landed_unit_price_ils is None:
            continue
        try:
            landed = Decimal(str(pi_item.landed_unit_price_ils))
        except Exception:
            continue
        if landed <= 0:
            continue
        mv = StockMovement.objects.filter(
            reference_type='SHIPMENT',
            reference_id=purchase_invoice.shipment_id,
            product_id=pi_item.product_id,
            movement_type='IN',
        ).order_by('-id').first()
        if not mv:
            continue
        current_cost = Decimal(str(mv.unit_cost or 0))
        diff = (landed - current_cost).quantize(Decimal('0.0001'))
        if abs(diff) < Decimal('0.01'):
            continue
        logger.warning(
            "Landed cost mismatch for product %s (shipment=%s): "
            "landed=%s vs recorded=%s. المخزون سُجِّل قبل استيراد فاتورة الشراء؛ "
            "راجع حركة المخزون لتصحيح متوسط التكلفة.",
            pi_item.product_id, purchase_invoice.shipment_id, landed, current_cost,
        )
        warnings.append({
            'product_id': pi_item.product_id,
            'shipment_id': purchase_invoice.shipment_id,
            'landed': str(landed),
            'recorded': str(current_cost),
        })
    return warnings


def _resolve_line_account(product, account_type='revenue', *, tenant_id=None):
    """P-H-7: يحلّ الحساب المحاسبي لمنتج/بند المخزون بسلسلة أولويات.

    1. Product-level override (حسب account_type)
    2. Category-level account
    3. Settings default (SalesSettings)
    4. Hardcoded fallback (أول حساب نشيط حسب النوع/الكود)

    account_type: 'revenue' | 'cogs' | 'inventory' | 'purchase'
    Returns: Account instance
    Raises: ValidationError if not found
    """
    from accounting.models import Account
    from sales.models import SalesSettings

    tid = tenant_id or (product.tenant_id if hasattr(product, 'tenant_id') else None)

    # ── Level 1: Product-level override ──────────────────────────
    override_map = {
        'revenue': 'sale_account_override',
        'cogs': None,  # not overridable per product
        'inventory': 'ending_inventory_account_override',
        'purchase': 'purchase_account_override',
    }
    override_field = override_map.get(account_type)
    if override_field:
        val = getattr(product, override_field, None)
        if val is not None:
            return val

    # ── Level 2: Category-level account ──────────────────────────
    cat = getattr(product, 'category', None)
    if cat:
        cat_field_map = {
            'revenue': 'revenue_account',
            'cogs': 'cogs_account',
            'inventory': 'inventory_account',
            'purchase': 'inventory_account',  # purchases use inventory account
        }
        cat_field = cat_field_map.get(account_type)
        if cat_field:
            val = getattr(cat, cat_field, None)
            if val is not None:
                return val

    # ── Level 3: Settings default ────────────────────────────────
    if tid:
        ss = SalesSettings.objects.filter(tenant_id=tid).first()
        if ss:
            ss_field_map = {
                'revenue': 'default_revenue_account_product',
                'cogs': 'default_cogs_account',
                'inventory': 'default_inventory_account',
                'purchase': 'default_inventory_account',
            }
            ss_field = ss_field_map.get(account_type)
            if ss_field:
                val = getattr(ss, ss_field, None)
                if val is not None:
                    return val

    # ── Level 4: Hardcoded fallback ──────────────────────────────
    code_fallbacks = {
        'revenue': '4101',
        'cogs': '5101',
        'inventory': '1104',
        'purchase': '1104',
    }
    fb_code = code_fallbacks.get(account_type)
    if fb_code and tid:
        acc = Account.objects.filter(tenant_id=tid, code=fb_code).first()
        if acc:
            return acc

    # Last resort: any matching account type
    type_fallbacks = {
        'revenue': 'Revenue',
        'cogs': 'Expense',
        'inventory': 'Asset',
        'purchase': 'Asset',
    }
    fb_type = type_fallbacks.get(account_type)
    if fb_type and tid:
        acc = Account.objects.filter(tenant_id=tid, account_type=fb_type, is_active=True).first()
        if acc:
            return acc

    raise ValidationError(
        f"لم يُعثر على حساب {account_type} للمنتج «{product.sku or product.name}». "
        "حدد حساباً للمنتج أو للتصنيف أو في إعدادات المبيعات."
    )


# ──────────────────────────────────────────────────────────────────────────
# FEAT-3 — Product profile (KPIs + linked invoices + stock ledger)
# ──────────────────────────────────────────────────────────────────────────
def _purchased_totals_by_product(tenant_id: int, product_ids: list[int]) -> dict:
    """مجاميع المشتريات المرحّلة لكل منتج — استعلام واحد لأي عدد منتجات.

    مصدر واحد لشرط الاحتساب (فاتورة شراء مرحّلة) يخدم البطاقة المفردة والمجمّعة.
    """
    from django.db.models import Sum

    from logistics.models import PurchaseInvoiceItem

    rows = (
        PurchaseInvoiceItem.objects
        .filter(invoice__tenant_id=tenant_id, invoice__is_posted=True,
                product_id__in=product_ids)
        .values('product_id')
        .annotate(q=Sum('quantity'), v=Sum('total_price'))
    )
    return {r['product_id']: (r['q'] or 0, r['v'] or 0) for r in rows}


def _sold_totals_by_product(tenant_id: int, product_ids: list[int]) -> dict:
    """مجاميع المبيعات المرحّلة (فواتير بيع فقط) لكل منتج — استعلام واحد."""
    from django.db.models import Sum

    from sales.models import SalesInvoice, SalesInvoiceLine

    rows = (
        SalesInvoiceLine.objects
        .filter(tenant_id=tenant_id, product_id__in=product_ids,
                invoice__status=SalesInvoice.STATUS_POSTED,
                invoice__invoice_kind=SalesInvoice.INVOICE_KIND_SALE)
        .values('product_id')
        .annotate(q=Sum('quantity'), v=Sum('line_total_excl_tax'))
    )
    return {r['product_id']: (r['q'] or 0, r['v'] or 0) for r in rows}


def product_storage_locations(*, tenant_id: int, product_id: int) -> list[dict]:
    """مواقع تخزين المنتج في مخازن شركته — استعلامٌ واحد مرتّبٌ باسم المخزن ثم id.

    الموقع **إرشادي**: لا رصيدَ لكل موقع ولا حركةَ مخزونٍ ولا قيدَ عليه. يقرؤه
    إجراءُ `products/{id}/storage-locations/` وكرتُ المنتج (`product_profile`)
    معاً، فشكلُ الصفّ — ومنه `label` — مصدرُه واحد. والفلترة بالشركة هنا صريحة
    لا اعتماداً على حقل المنتج: كلُّ استعلامٍ على هذا الجدول مقيَّدٌ بها.
    """
    rows = (
        ProductStorageLocation.objects
        .filter(tenant_id=tenant_id, product_id=product_id)
        .select_related('warehouse')
        .order_by('warehouse__name', 'id')
    )
    return [
        {
            'id': row.id,
            'warehouse': row.warehouse_id,
            'warehouse_name': row.warehouse.name,
            'kind': row.kind,
            'column': row.column,
            'row': row.row,
            'code': row.code,
            'label': row.label,
        }
        for row in rows
    ]


def product_profile(*, tenant_id: int, product_id: int) -> dict:
    """Header KPIs for the product profile. Totals come from posted documents;
    on-hand / valuation come from the canonical Product fields (A4)."""
    from django.db.models import Sum

    p = Product.objects.select_related(
        'category', 'family', 'family__category',
    ).get(id=product_id, tenant_id=tenant_id)

    pq, pv = _purchased_totals_by_product(tenant_id, [product_id]).get(product_id, (0, 0))
    sq, sv = _sold_totals_by_product(tenant_id, [product_id]).get(product_id, (0, 0))
    purchased = {'q': pq, 'v': pv}
    sold = {'q': sq, 'v': sv}

    on_hand = Decimal(str(p.quantity_on_hand or 0))
    avg_cost = Decimal(str(p.avg_cost or 0))

    # W8: معدّلات البيع من StockMovement (المصدر الوحيد، مطابق لجدول المنتجات):
    # أسبوعي = صافي (OUT − RETURN_IN) خلال 28 يوماً ÷ 4؛ شهري = 90 يوماً ÷ 3.
    import datetime as _dt
    from .models import StockMovement
    today = timezone.localdate()

    def _net_rate(days: int, divisor: str) -> Decimal:
        cutoff = today - _dt.timedelta(days=days)
        mv = StockMovement.objects.filter(
            tenant_id=tenant_id, product_id=product_id, movement_date__gte=cutoff)
        out_q = mv.filter(movement_type='OUT').aggregate(q=Sum('quantity'))['q'] or 0
        ret_q = mv.filter(movement_type='RETURN_IN').aggregate(q=Sum('quantity'))['q'] or 0
        net = Decimal(str(out_q)) - Decimal(str(ret_q))
        return (net / Decimal(divisor)).quantize(Decimal('0.01'))

    # T-RESERVE: المحجوز بطلبيات الزبائن المؤكَّدة السارية — نفس مصدر جدول المنتجات
    # (`ProductSerializer`) فلا رقمان لحقيقة واحدة، والمتاح = الرصيد − المحجوز.
    from sales.services import reserved_quantity_map
    reserved = Decimal(str(
        reserved_quantity_map(tenant_id, [product_id]).get(product_id, 0)))

    # كرت المنتج الاحترافي: سعر البيع (المحفوظ أو آخر سعر فعلي) مقابل التكلفة،
    # فالربح والهامش يُشتقّان خادمياً — لا تحسبهما الواجهة فيختلف رقمان لحقيقة واحدة.
    from sales.services import last_sale_price as _last_sale_price

    sale_price = Decimal(str(p.sale_price)) if p.sale_price is not None else None
    last_sale = _last_sale_price(tenant_id=tenant_id, product_id=product_id)
    last_sale_val = Decimal(last_sale['unit_price']) if last_sale['unit_price'] else None

    # ITEM-PURCHASE-DISPLAY: «آخر سعر شراء» من **نفس** خريطة جدول المنتجات
    # (`core.pricing.last_purchase_prices_base_currency`) لا مسترجعٍ ثانٍ قد
    # يفترق عنها. ومنتجٌ بلا تاريخ شراء يبقى فارغاً: الرجوع لمتوسط التكلفة
    # ليس «آخر سعر شراء».
    from core.pricing import last_purchase_prices_base_currency
    last_purchase = last_purchase_prices_base_currency(
        tenant_id=tenant_id, product_ids=[product_id]).get(product_id)
    last_purchase_val = Decimal(last_purchase['unit_price']) if last_purchase else None

    # #133: السعر التقديري — أقلّ سعرٍ ضمن آخر INDICATIVE_PRICE_INVOICE_WINDOW
    # فاتورة شراء مرحَّلة لهذا المنتج. رقمُ قراءةٍ وتفاوضٍ لا تكلفة — لا يمسّ
    # avg_cost ولا طريقة التقييم بأي حال؛ منتجٌ بلا شراء مرحَّل يعرضه فارغاً
    # (لا سقوط إلى avg_cost).
    from core.pricing import indicative_purchase_prices
    indicative = indicative_purchase_prices(
        tenant_id=tenant_id, product_ids=[product_id]).get(product_id)

    if sale_price is not None:
        effective_sale, sale_source = sale_price, 'product'
    elif last_sale_val is not None:
        effective_sale, sale_source = last_sale_val, 'last_invoice'
    else:
        effective_sale, sale_source = None, None

    profit = (effective_sale - avg_cost) if effective_sale is not None else None
    margin = (
        (profit / effective_sale * 100).quantize(Decimal('0.01'))
        if profit is not None and effective_sale else None
    )

    # #20: قاعدة التعايش — «طبيعة الصنف»/حدّ التجديد الأدنى/التصنيف حقولٌ صار
    # مكانها الأب؛ تُقرأ منه إن كان للبراند أب، وإلا من صفّه (كما كانت دائماً).
    resolved_category = resolve_family_field(p, 'category')

    # TASK-2a: مواقع التخزين لكل مخزن — استعلامٌ واحد. المفتاح `warehouse_id`
    # هنا (لا `warehouse` كما في الإجراء) لأن كل صفوف الكرت تسمّي معرّفاتها
    # `..._id`؛ والقيم نفسها و`label` من `product_storage_locations` وحدها.
    storage_locations = [
        {
            'warehouse_id': row['warehouse'],
            'warehouse_name': row['warehouse_name'],
            'kind': row['kind'],
            'column': row['column'],
            'row': row['row'],
            'code': row['code'],
            'label': row['label'],
        }
        for row in product_storage_locations(
            tenant_id=tenant_id, product_id=product_id)
    ]

    return {
        'id': p.id,
        'sku': p.sku,
        'name': p.name_ar or p.name_en or p.sku,
        # #21: يكشف الواجهة على المنتج (الأب) الذي يتبعه هذا البراند — الشرط
        # الوحيد لعرض «أضف براند» من داخل شاشة المنتج. صفوفٌ يتيمة (ما قبل
        # #20) تُرجع `None`، وهو ما يخفي الزرّ عندها بلا خطأ.
        'family_id': p.family_id,
        'brand': (p.brand or '').strip() or None,
        'uom': p.uom_legacy or None,
        'barcode': p.barcode or None,
        'is_service': resolve_family_field(p, 'is_service'),
        'min_stock_level': resolve_family_field(p, 'min_stock_level'),
        'category': resolved_category.name if resolved_category else None,
        'sale_price': str(sale_price) if sale_price is not None else None,
        'last_sale_price': str(last_sale_val) if last_sale_val is not None else None,
        'last_sale_invoice': last_sale['invoice_number'],
        'last_sale_date': last_sale['invoice_date'],
        'last_purchase_price': str(last_purchase_val) if last_purchase_val is not None else None,
        # #133: السعر التقديري (أقلّ شراء ضمن آخر ٥ فواتير) + لافتة نافذته —
        # الرقم بلا نافذته يُقرأ خطأً على أنه أقلّ سعرٍ عبر كل الفترات.
        'indicative_purchase_price': indicative['unit_price'] if indicative else None,
        'indicative_purchase_price_label': indicative['source_label'] if indicative else None,
        'effective_sale_price': str(effective_sale) if effective_sale is not None else None,
        'sale_price_source': sale_source,
        'profit_per_unit': str(profit) if profit is not None else None,
        'profit_margin_pct': str(margin) if margin is not None else None,
        'sale_valuation': (
            str((on_hand * effective_sale).quantize(Decimal('0.01')))
            if effective_sale is not None else None
        ),
        'quantity_on_hand': str(on_hand),
        'reserved_quantity': str(reserved),
        'available_quantity': str((on_hand - reserved).quantize(Decimal('0.0001'))),
        'avg_cost': str(avg_cost),
        'inventory_valuation': str((on_hand * avg_cost).quantize(Decimal('0.01'))),
        'purchased_qty': str(purchased['q'] or 0),
        'purchased_value': str(purchased['v'] or 0),
        'sold_qty': str(sold['q'] or 0),
        'sold_value': str(sold['v'] or 0),
        'avg_weekly_sales': str(_net_rate(28, '4')),
        'avg_monthly_sales': str(_net_rate(90, '3')),
        'storage_locations': storage_locations,
    }


def category_descendant_product_ids(*, tenant_id: int, category_id: int) -> list[int]:
    """معرّفات منتجات تصنيفٍ **وكل أحفاده** — يشتقّها الخادم بدل أن تُعدَّد في الطلب.

    الكرت المجمّع كان يحمل التعداد كاملاً في سطر الطلب (`?ids=1,2,3…`): تصنيفُ
    جذرٍ فيه ~1500 منتج ⇒ ~7.5KB في سطر الطلب ⇒ nginx يردّ 414/400 قبل Django.
    شجرةُ التصنيفات تُقرأ مسطّحةً باستعلام واحد ثم يُنزل الأحفاد في بايثون (لا
    استعلام لكل عقدة)، فالعدد ثابتٌ مهما عمقت الشجرة: استعلامان.

    تصنيفٌ من شركة أخرى (أو غير موجود) ⇒ قائمة فارغة — العزل مضاعف: عضويةُ
    التصنيف في الشركة، وفلترةُ المنتجات بالشركة.
    """
    wanted = category_descendant_ids(tenant_id=tenant_id, category_id=category_id)
    return list(
        Product.objects.filter(tenant_id=tenant_id, category_id__in=wanted)
        .values_list('id', flat=True)
    )


def category_descendant_ids(*, tenant_id: int, category_id: int) -> list[int]:
    """معرّفات تصنيفٍ **وكل أحفاده** (يشمل نفسه) — استعلام مسطّح واحد ثم نزول في بايثون.

    تصنيفٌ من شركة أخرى (أو غير موجود) ⇒ قائمة فارغة. يقرؤها الكرت المجمّع
    (`category_descendant_product_ids`) وفلتر `?category=` في قائمة المنتجات —
    نسخة واحدة من قاعدة «التصنيف يعني شجرته» حيثما ظهر التصنيف كمحدِّد.
    """
    from .models import ProductCategory

    pairs = list(
        ProductCategory.objects.filter(tenant_id=tenant_id)
        .values_list('id', 'parent_id')
    )
    if category_id not in {cid for cid, _ in pairs}:
        return []
    children: dict[int, list[int]] = {}
    for cid, parent_id in pairs:
        children.setdefault(parent_id, []).append(cid)
    wanted: list[int] = []
    seen: set[int] = set()
    stack = [category_id]
    while stack:
        cid = stack.pop()
        if cid in seen:
            continue
        seen.add(cid)
        wanted.append(cid)
        stack.extend(children.get(cid, ()))
    return wanted


def _group_products(tenant_id: int, product_ids: list[int]) -> list:
    """يحلّ ويصفّي قائمة معرّفات إلى منتجات الشركة فقط (عزل المستأجر).

    `family` مجلوبةٌ مسبقاً (#25): `product_group_key` تقرأها الآن كدرجةٍ أولى،
    وبلا هذا الجلب صار استعلاماً لكل عضوٍ في الكرت المجمّع."""
    return list(
        Product.objects.select_related('category', 'family')
        .filter(tenant_id=tenant_id, id__in=product_ids)
        .order_by('brand', 'sku')
    )


def product_group_profile(*, tenant_id: int, product_ids: list[int]) -> dict:
    """الكرت المجمّع: يجمع مؤشّرات كل البراندات (المنتجات) التي تشترك بنفس المقاس/
    الأساس في بطاقة واحدة — المخزون والمشتريات والمبيعات الإجمالية + تفصيل كل براند.

    كان يستدعي `product_profile` لكل عضو: 7 استعلامات × عدد المنتجات (منها 4 لمعدّلات
    بيع لا تظهر هنا أصلاً) — 1490 منتجاً في «منتجات عامة» ⇒ ~10 آلاف استعلام وتجاوز
    مهلة الـ30 ثانية. الآن مجاميع مجمَّعة باستعلامين مشتركين مع البطاقة المفردة،
    والرصيد/التكلفة من حقول المنتج نفسه (بلا استعلام إضافي)."""
    members = _group_products(tenant_id, product_ids)
    if not members:
        return {
            'name': '', 'category': None, 'member_count': 0, 'members': [],
            'quantity_on_hand': '0', 'inventory_valuation': '0.00',
            'purchased_qty': '0', 'purchased_value': '0',
            'sold_qty': '0', 'sold_value': '0',
        }

    member_ids = [p.id for p in members]
    purchased_map = _purchased_totals_by_product(tenant_id, member_ids)
    sold_map = _sold_totals_by_product(tenant_id, member_ids)

    qty = val = pq = pv = sq = sv = Decimal('0')
    member_rows = []
    for p in members:
        m_pq, m_pv = purchased_map.get(p.id, (0, 0))
        m_sq, m_sv = sold_map.get(p.id, (0, 0))
        on_hand = Decimal(str(p.quantity_on_hand or 0))
        avg_cost = Decimal(str(p.avg_cost or 0))
        valuation = (on_hand * avg_cost).quantize(Decimal('0.01'))
        qty += on_hand
        val += valuation
        pq += Decimal(str(m_pq))
        pv += Decimal(str(m_pv))
        sq += Decimal(str(m_sq))
        sv += Decimal(str(m_sv))
        member_rows.append({
            'id': p.id,
            'sku': p.sku,
            'brand': (p.brand or '').strip(),
            'name': product_display_name(p),
            'quantity_on_hand': str(on_hand),
            'avg_cost': str(avg_cost),
            'inventory_valuation': str(valuation),
            'sold_qty': str(m_sq),
        })

    first = members[0]
    return {
        'name': product_group_key(first),
        'category': first.category.name if first.category_id else None,
        'member_count': len(members),
        'members': member_rows,
        'quantity_on_hand': str(qty),
        'inventory_valuation': str(val.quantize(Decimal('0.01'))),
        'purchased_qty': str(pq),
        'purchased_value': str(pv),
        'sold_qty': str(sq),
        'sold_value': str(sv),
    }


_STOCK_IN_TYPES = {'IN', 'ADJUST_IN', 'RETURN_IN'}


def product_stock_ledger(
    *, tenant_id: int, product_id: int | None = None,
    product_ids: list[int] | None = None, limit: int = 50, offset: int = 0,
) -> dict:
    """Chronological stock ledger for a product, with a running balance per row.

    The running balance reuses the movement's stored `quantity_after` — the
    canonical per-product on-hand after that movement — so it reconciles exactly
    to current stock (A4) without a parallel computation. Paginated.

    تمرير `product_ids` يجمع دفتر الحركة لعدة براندات (الكرت المجمّع) ويضيف اسم
    المنتج لكل سطر؛ الرصيد الجاري يبقى رصيد كل منتج على حدة (لقطته بعد حركته).
    """
    if product_ids:
        base = StockMovement.objects.filter(tenant_id=tenant_id, product_id__in=product_ids)
    else:
        base = StockMovement.objects.filter(tenant_id=tenant_id, product_id=product_id)
    base = base.select_related('warehouse', 'partner', 'product').order_by('movement_date', 'id')
    total = base.count()
    rows = []
    for m in base[offset:offset + limit]:
        qty = Decimal(str(m.quantity or 0))
        is_in = m.movement_type in _STOCK_IN_TYPES
        rows.append({
            'id': m.id,
            'date': m.movement_date.isoformat() if m.movement_date else None,
            'movement_type': m.movement_type,
            'movement_type_label': m.get_movement_type_display(),
            'reference_type': m.reference_type,
            'reference_id': m.reference_id,
            # الطرف (المورد في المشتريات / الزبون في المبيعات) — مثل تبويب الفواتير المرتبطة.
            'party': m.partner.name if m.partner_id else None,
            'warehouse': m.warehouse.name if m.warehouse_id else None,
            # اسم البراند للكرت المجمّع (يميّز أي براند يخصّ السطر).
            'product_name': product_display_name(m.product),
            'qty_in': str(qty) if is_in else '0',
            'qty_out': str(qty) if not is_in else '0',
            'running_balance': str(m.quantity_after),
        })
    return {'results': rows, 'count': total, 'limit': limit, 'offset': offset}


def partner_stock_movements(
    *, tenant_id: int, partner_id: int, limit: int = 50, offset: int = 0,
) -> dict:
    """THA-128: حركات مخزون الشريك مجمَّعةً تحت المستند المسبِّب.

    الربط بالمستند قائمٌ أصلاً في `StockMovement` (`reference_type`/`reference_id`)
    ولا يُنشأ هنا شيء — الناقص كان العرض بجانب مال الشريك. والرصيد الجاري يبقى
    `quantity_after` المخزَّن (A4: لا حساب موازٍ يخالف رصيد المنتج).

    التجميع بعد الترقيم لا قبله: الصفحة هي ما يُعرض، وعليها تُبنى المجموعات.
    """
    base = (
        StockMovement.objects
        .filter(tenant_id=tenant_id, partner_id=partner_id)
        .select_related('warehouse', 'product')
        .order_by('-movement_date', '-id')
    )
    total = base.count()
    groups: list[dict] = []
    index: dict = {}
    for m in base[offset:offset + limit]:
        qty = Decimal(str(m.quantity or 0))
        is_in = m.movement_type in _STOCK_IN_TYPES
        key = (m.reference_type, m.reference_id)
        group = index.get(key)
        if group is None:
            group = {
                'reference_type': m.reference_type,
                'reference_id': m.reference_id,
                'movements': [],
            }
            index[key] = group
            groups.append(group)
        group['movements'].append({
            'id': m.id,
            'date': m.movement_date.isoformat() if m.movement_date else None,
            'movement_type': m.movement_type,
            'movement_type_label': m.get_movement_type_display(),
            'product_name': product_display_name(m.product),
            'warehouse': m.warehouse.name if m.warehouse_id else None,
            'qty_in': str(qty) if is_in else '0',
            'qty_out': str(qty) if not is_in else '0',
            'running_balance': str(m.quantity_after),
        })
    return {'results': groups, 'count': total, 'limit': limit, 'offset': offset}


def document_stock_movements(
    *, tenant_id: int, reference_types, reference_id: int,
) -> dict:
    """THA-132: أثر مستندٍ واحد على المخزون — الحركات التي سبّبها **هو**.

    ليست تاريخَ المنتج (ذاك `product_stock_ledger` في كرت المنتج) ولا حركاتِ
    الطرف (`partner_stock_movements` في كرته)، بل المحور الثالث: المستند.
    مرجع «الأصيل» يضع «رقم الحركة المخزنية» على وجه الفاتورة ويجعله مدخلاً
    «للاستعلام عن الحركات» (`docs/aseel_reference/invoices.txt`) — وهذه الدالة
    هي ذلك المدخل.

    لا يُنشأ هنا ربطٌ جديد: `reference_type`/`reference_id` مخزَّنان في
    `StockMovement` أصلاً، والناقص كان القراءة من جهة المستند.

    `quantity_before`/`quantity_after` لقطتان مخزَّنتان لحظة الحركة (A4)، فرصيد
    المنتج قبل هذه الفاتورة وبعدها يُقرأ ولا يُحسب — لا مصدر حقيقة موازٍ.

    بلا ترقيم عمداً: بنود مستندٍ واحد محدودة بطبعها (سقفها بنود الفاتورة)،
    والترقيم هنا تعقيدٌ بلا مقابل.
    """
    rows_qs = (
        StockMovement.objects
        .filter(
            tenant_id=tenant_id,
            reference_type__in=tuple(reference_types),
            reference_id=reference_id,
        )
        .select_related('warehouse', 'product')
        .order_by('movement_date', 'id')
    )
    results = []
    total_cost = Decimal('0')
    for m in rows_qs:
        qty = Decimal(str(m.quantity or 0))
        is_in = m.movement_type in _STOCK_IN_TYPES
        cost = Decimal(str(m.total_cost or 0))
        total_cost += cost
        results.append({
            # رقم الحركة = مسلسل الأصيل نفسه؛ يظهر في الشاشة وشريط الحالة.
            'id': m.id,
            'date': m.movement_date.isoformat() if m.movement_date else None,
            'movement_type': m.movement_type,
            'movement_type_label': m.get_movement_type_display(),
            'reference_type': m.reference_type,
            'product_id': m.product_id,
            'product_name': product_display_name(m.product),
            'warehouse': m.warehouse.name if m.warehouse_id else None,
            'qty_in': str(qty) if is_in else '0',
            'qty_out': str(qty) if not is_in else '0',
            'quantity_before': str(m.quantity_before),
            'running_balance': str(m.quantity_after),
            'unit_cost': str(m.unit_cost or 0),
            'total_cost': str(cost),
        })
    return {
        'results': results,
        'count': len(results),
        'total_cost': str(total_cost.quantize(Decimal('0.01'))),
    }


def product_linked_invoices(
    *, tenant_id: int, product_id: int | None = None,
    product_ids: list[int] | None = None,
) -> list[dict]:
    """All purchase + sales invoices that contain this product (clickable).

    تمرير `product_ids` يجمع فواتير عدة براندات في قائمة واحدة (الكرت المجمّع).

    الحذف المكرر يتم في SQL لا في بايثون: القراءة القديمة كانت تسحب **كل سطر**
    في كل فاتورة تخصّ أي عضو (عشرات الآلاف من الأسطر مع join على الفاتورة والطرف)
    ثم تتجاهل المكرر — 11 ثانية على مجموعة من 1490 منتجاً. الآن: معرّفات الفواتير
    المميّزة أولاً ثم الفواتير نفسها فقط."""
    from logistics.models import PurchaseInvoice, PurchaseInvoiceItem
    from sales.models import SalesInvoice, SalesInvoiceLine

    pid_filter = {'product_id__in': product_ids} if product_ids else {'product_id': product_id}

    out: list[dict] = []
    purchase_ids = (
        PurchaseInvoiceItem.objects.filter(invoice__tenant_id=tenant_id, **pid_filter)
        .values_list('invoice_id', flat=True).distinct()
    )
    pis = (
        PurchaseInvoice.objects.filter(tenant_id=tenant_id, id__in=list(purchase_ids))
        .select_related('partner')
        .order_by('-invoice_date', '-id')
    )
    for inv in pis:
        out.append({
            'document_type': 'PURCHASE_INVOICE',
            'document_id': inv.id,
            'document_number': inv.invoice_number,
            'date': inv.invoice_date.isoformat() if inv.invoice_date else None,
            'party': inv.partner.name if inv.partner_id else None,
            'is_posted': bool(inv.is_posted),
        })
    sales_ids = (
        SalesInvoiceLine.objects.filter(tenant_id=tenant_id, **pid_filter)
        .values_list('invoice_id', flat=True).distinct()
    )
    sls = (
        SalesInvoice.objects.filter(tenant_id=tenant_id, id__in=list(sales_ids))
        .select_related('customer')
        .order_by('-invoice_date', '-id')
    )
    for inv in sls:
        out.append({
            'document_type': 'SALES_INVOICE',
            # ‏#214-ب: النوعُ الحقيقيُّ للمستند. `SalesInvoice` نموذجٌ واحدٌ
            # لأربعة أنواع (`invoice_kind`)، وبلا هذا الحقل كانت كلُّ صفوفِ
            # «الفواتير المرتبطة» تُسمّى «بيع» — فمرتجعُ البيع يُقرأ بيعةً
            # ثانيةً في كرت الصنف وفي ملفّ الطرف، وهو بلاغُ المالك في #214-ب:
            # المرتجعُ يظهر في حركة المخزون باسم مستند البيع نفسِه.
            # (نصُّ البلاغ حرفيّاً في `docs/CHANGELOG.md` — واسمُ المستند يُقنَّن
            #  في المعجم فلا يُكتب هنا حرفيّاً، ويحرسه `test_terminology_guard`.)
            'invoice_kind': inv.invoice_kind,
            'document_id': inv.id,
            'document_number': inv.invoice_number,
            'date': inv.invoice_date.isoformat() if inv.invoice_date else None,
            'party': inv.customer.name if inv.customer_id else None,
            'is_posted': inv.status == 'posted',
        })
    return out


def product_cost_breakdown(*, tenant_id: int, product_id: int) -> dict:
    """واجهة «تكلفة المنتجات»: تكلفة كل فاتورة شراء لهذا المنتج على حدة، ومتوسط سعر
    الوحدة لكل فاتورة (إجمالي الفاتورة ÷ كميتها)، ثم تكلفة المنتج = **متوسط أسعار
    وحدات الفواتير مرجّحاً بكمية كل فاتورة** — أي Σ(سعر وحدة الفاتورة × كميتها) ÷
    Σ(كميات الشراء). المقام هو إجمالي الكمية المشتراة (لا الكمية الحالية المتبقية)،
    فلا يتأثر بما بِيع.

    تكلفة بند الفاتورة: الدولية المرحّلة = قيمته في المخزون
    (`logistics.services.posted_goods_line_costs` — يشمل عمولات التحويل والرسوم المرسملة،
    ويطابق قيد الاستلام وحركته بالقرش؛ يصل عبر `core.hooks.purchase_line_costs` الذي تسجّله
    logistics عند الإقلاع، فلا يستورد inventory خدماتِها)؛ وإلا بأفضلية landed cost:
      landed_line_total_ils ← landed_unit_price_ils × qty ← total_price.
    البنود متعددة لنفس المنتج داخل فاتورة واحدة تُجمَّع في صفّ فاتورة واحد.
    """
    from core.hooks import purchase_line_costs
    from logistics.models import PurchaseInvoiceItem

    items = (
        PurchaseInvoiceItem.objects.filter(
            invoice__tenant_id=tenant_id, product_id=product_id,
            invoice__is_posted=True,
        )
        .select_related('invoice', 'invoice__partner')
        .order_by('invoice__invoice_date', 'invoice_id')
    )

    by_invoice: dict[int, dict] = {}
    order: list[int] = []
    posted_costs: dict[int, dict | None] = {}
    for it in items:
        inv = it.invoice
        if inv.id not in posted_costs:
            posted_costs[inv.id] = purchase_line_costs(inv)
        if inv.id not in by_invoice:
            order.append(inv.id)
            by_invoice[inv.id] = {
                'invoice_id': inv.id,
                'invoice_number': inv.invoice_number,
                'date': inv.invoice_date.isoformat() if inv.invoice_date else None,
                'party': inv.partner.name if inv.partner_id else None,
                'is_posted': bool(inv.is_posted),
                '_qty': Decimal('0'),
                '_cost': Decimal('0'),
            }
        qty = Decimal(str(it.quantity or 0))
        posted = posted_costs[inv.id]
        if posted is not None and it.id in posted:
            cost = posted[it.id]
        elif it.landed_line_total_ils is not None and Decimal(str(it.landed_line_total_ils)) > 0:
            cost = Decimal(str(it.landed_line_total_ils))
        elif it.landed_unit_price_ils is not None and Decimal(str(it.landed_unit_price_ils)) > 0:
            cost = Decimal(str(it.landed_unit_price_ils)) * qty
        else:
            cost = Decimal(str(it.total_price or 0))
        by_invoice[inv.id]['_qty'] += qty
        by_invoice[inv.id]['_cost'] += cost

    rows: list[dict] = []
    weighted_sum = Decimal('0')   # Σ(سعر وحدة الفاتورة × كميتها)
    total_qty = Decimal('0')      # Σ(كميات الشراء)
    for inv_id in order:
        v = by_invoice[inv_id]
        qty = v.pop('_qty')
        cost = v.pop('_cost')
        unit = (cost / qty) if qty > 0 else Decimal('0')
        weighted_sum += unit * qty
        total_qty += qty
        v['quantity'] = str(qty.quantize(Decimal('0.0001')))
        v['invoice_cost'] = str(cost.quantize(Decimal('0.01')))
        v['unit_cost'] = str(unit.quantize(Decimal('0.0001')))
        rows.append(v)

    # تكلفة المنتج = متوسط أسعار وحدات الفواتير مرجّحاً بكمية كل فاتورة.
    if total_qty > 0:
        average_cost = (weighted_sum / total_qty).quantize(Decimal('0.0001'))
    else:
        average_cost = Decimal('0')

    p = Product.objects.get(id=product_id, tenant_id=tenant_id)
    logger.info(
        "product_cost_breakdown product=%s invoices=%d qty=%s weighted_avg=%s",
        product_id, len(rows), total_qty, average_cost,
    )
    return {
        'product_id': p.id,
        'sku': p.sku,
        'name': p.name_ar or p.name_en or p.sku,
        'invoices': rows,
        'invoice_count': len(rows),
        'total_purchased_qty': str(total_qty.quantize(Decimal('0.0001'))),
        'average_cost': str(average_cost),
    }


def sync_avg_cost_from_layers(product, *, apply: bool = False) -> dict:
    """يُزامن `Product.avg_cost` مع متوسّط طبقات FIFO المفتوحة (`derived_avg_cost`).

    تحت `transaction.atomic()` + قفل `select_for_update` على المنتج:
    - إن كان `quantity_on_hand <= 0` أو طابق مجموع `remaining_qty` للطبقات
      المفتوحة `quantity_on_hand`: الهدف = `fifo.derived_avg_cost` مقرَّباً إلى
      4 منازل عشرية (صفرٌ بلا طبقات مفتوحة). الحالة `'synced'` أو `'unchanged'`، إلّا الاستثناء أدناه.
    - أمّا رصيدٌ موجبٌ غير مغطّى بالكامل بالطبقات (بياناتٌ قديمة بلا طبقات)
      فحالته `'skipped_uncovered'` ولا يُكتَب شيءٌ (لأن `backfill_opening_layer`
      يحتاج القيمة السابقة).
    - إن كان الهدف صفراً وكلفته السابقة غير صفرية ولا تبقى للمنتج طبقة حقيقية (غير مؤقتة)، فحالته `'skipped_no_layers'` ولا يُكتَب
      شيءٌ: `avg_cost` هو الكلفة الوحيدة المعروفة وتسعير الطبقة المؤقتة يحتاجه.

    يكتب `avg_cost` فقط عند `apply=True`.
    """
    q4 = Decimal('0.0001')
    with transaction.atomic():
        prod = Product.objects.select_for_update().get(
            pk=product.pk, tenant_id=product.tenant_id,
        )
        before = Decimal(str(prod.avg_cost or 0)).quantize(q4)
        qoh = Decimal(str(prod.quantity_on_hand or 0)).quantize(q4)
        open_qty = fifo.open_layers_quantity(
            tenant_id=prod.tenant_id, product_ids=[prod.pk],
        ).get(prod.pk, Decimal('0')).quantize(q4)
        if qoh > 0 and open_qty != qoh:
            return {
                'product_id': prod.pk,
                'before': before,
                'after': before,
                'status': 'skipped_uncovered',
            }
        target = fifo.derived_avg_cost(
            tenant_id=prod.tenant_id, product_id=prod.pk,
        ).quantize(q4)
        if _keeps_cost_without_layers(
            tenant_id=prod.tenant_id, product_id=prod.pk, target=target, before=before,
        ):
            return {
                'product_id': prod.pk,
                'before': before,
                'after': before,
                'status': 'skipped_no_layers',
            }
        if target == before:
            return {
                'product_id': prod.pk,
                'before': before,
                'after': before,
                'status': 'unchanged',
            }
        if apply:
            prod.avg_cost = target
            prod.save(update_fields=['avg_cost'])
        return {
            'product_id': prod.pk,
            'before': before,
            'after': target,
            'status': 'synced',
        }


def repair_zeroed_avg_cost(product, *, apply: bool = False) -> dict:
    """يستعيد كلفةً صُفّرت خطأً من لقطة حركة، دون تعديل الحركات أو الطبقات.

    تُتخطّى الكلفة غير الصفرية والخدمات والطبقات الحقيقية وغياب التاريخ الإيجابي
    بالحالات `skipped_nonzero` و`skipped_service` و`skipped_real_layer` و
    `skipped_no_history`. تُحال للمراجعة لقطة لاحقة غير صفرية أو طبقة مؤقتة متعارضة
    أو لقطات ملتبسة بالحالات `review_later_positive` و`review_layer_conflict`
    و`review_ambiguous`. الحالة `repaired` تقترح آخر لقطة موثوقة وتكتبها فقط
    عند `apply=True`؛ وتُرفق المراجعة بالمصدر، وتُدرج حركات الصادر الصفرية للعرض وحده.
    """
    q4 = Decimal('0.0001')
    with transaction.atomic():
        prod = Product.objects.select_for_update().get(
            pk=product.pk, tenant_id=product.tenant_id,
        )
        before = Decimal(str(prod.avg_cost or 0)).quantize(q4)
        result = {
            'product_id': prod.pk, 'before': before, 'after': before,
            'status': None, 'source': None, 'source_movement_id': None,
            'zero_cost_movement_ids': [],
        }
        if before != 0:
            result['status'] = 'skipped_nonzero'
            return result
        if prod.is_service:
            result['status'] = 'skipped_service'
            return result

        movements = list(StockMovement.objects.filter(
            tenant_id=prod.tenant_id, product_id=prod.pk,
        ).order_by('created_at', 'id'))
        result['zero_cost_movement_ids'] = [
            m.pk for m in movements
            if m.movement_type in OUTBOUND_TYPES
            and m.effective_cogs == 0
        ]
        layers = StockLayer.objects.filter(tenant_id=prod.tenant_id, product_id=prod.pk)
        if layers.filter(is_provisional=False).exists():
            result['status'] = 'skipped_real_layer'
            return result

        triggers = [
            i for i, m in enumerate(movements)
            if m.movement_type in OUTBOUND_TYPES
            and m.avg_cost_before > 0
            and m.avg_cost_after == 0
        ]
        if triggers:
            index = triggers[-1]
            source = 'trigger'
            target = movements[index].avg_cost_before.quantize(q4)
            review_status = 'review_later_positive'
        else:
            positives = [i for i, m in enumerate(movements) if m.avg_cost_after > 0]
            if not positives:
                result['status'] = 'skipped_no_history'
                return result
            index = positives[-1]
            source = 'last_positive_after'
            target = movements[index].avg_cost_after.quantize(q4)
            review_status = 'review_ambiguous'
        result.update(source=source, source_movement_id=movements[index].pk)
        if any(
            m.avg_cost_before != 0 or m.avg_cost_after != 0
            for m in movements[index + 1:]
        ):
            result['status'] = review_status
            return result

        later_ids = [m.pk for m in movements[index:]]
        conflict = layers.filter(
            is_provisional=True,
            source_movement_id__in=later_ids,
            unit_cost__gt=0,
        ).exclude(unit_cost=target).exists()
        if conflict:
            result['status'] = 'review_layer_conflict'
            return result
        if apply:
            prod.avg_cost = target
            prod.save(update_fields=['avg_cost'])
        result.update(status='repaired', after=target)
        return result


def set_owner_avg_cost(product, cost, *, apply: bool = False) -> dict:
    """يضبط كلفة حدّدها المالك لمنتجٍ مصفَّر فقط، دون تغيير الحركات أو الطبقات.

    لا يكتب إلا عند `apply=True`؛ والكلفة غير الصفرية تُتخطّى بـ`skipped_nonzero`.
    """
    q4 = Decimal('0.0001')
    with transaction.atomic():
        prod = Product.objects.select_for_update().get(
            pk=product.pk, tenant_id=product.tenant_id,
        )
        before = Decimal(str(prod.avg_cost or 0)).quantize(q4)
        target = Decimal(str(cost)).quantize(q4)
        if target <= 0:
            raise ValueError(f'كلفة المالك يجب أن تكون موجبة: {cost}')
        if before != 0:
            return {
                'product_id': prod.pk, 'before': before, 'after': before,
                'status': 'skipped_nonzero',
            }
        if apply:
            prod.avg_cost = target
            prod.save(update_fields=['avg_cost'])
        return {
            'product_id': prod.pk, 'before': before, 'after': target,
            'status': 'owner_set',
        }


# ════════════════════════════════════════════════════════════════════
# Phase 7 (T-I1/T-I2): ترحيل مستندات المخزون — تحويل + جرد
# ════════════════════════════════════════════════════════════════════

def _doc_number_suffix(number):
    """ذيل رقم مستند بصيغة PREFIX-nnnn، و`None` إن لم يكن رقمياً."""
    try:
        return int(str(number).rsplit('-', 1)[-1])
    except ValueError:
        return None


def _next_doc_number(tenant_id, model, field, prefix):
    """رقم تسلسلي بسيط لكل شركة: PREFIX-0001 (مرآة منطق توليد SKU)."""
    last = (
        model.objects.filter(tenant_id=tenant_id)
        .exclude(**{f'{field}': ''})
        .order_by('-id')
        .values_list(field, flat=True)
        .first()
    )
    n = 0
    if last:
        n = _doc_number_suffix(last)
        if n is None:
            n = model.objects.filter(tenant_id=tenant_id).count()
    return f"{prefix}-{n + 1:04d}"


STOCKTAKE_SCOPE_KEYS = {
    'all', 'categories', 'products', 'uncategorized', 'include_inactive'}
STOCKTAKE_SCOPE_MAX_CATEGORIES = 2000
STOCKTAKE_SCOPE_MAX_PRODUCTS = 5000


def _scope_error(message):
    """خطأ نطاق الجرد بشكل حقل `scope` نفسه — 400 لا 500.

    خطأُ جانغو (`message_dict`) يحوّله `core.exception_handler.custom_exception_handler`
    إلى خطأ DRF بالشكل نفسه، فلا يستورد `services.py` إطارَ REST لخطأٍ واحد.
    """
    return ValidationError({'scope': [message]})


def _scope_flag(value):
    """علمُ النطاق كما هو إن كان `bool`، وإلا موسوماً بنوعه.

    `1 == True` في بايثون: بلا وسمِ النوع يمرّ علمٌ غير صالح في المقارنة كأنه
    `true`، وهو ما يرفضه التحقّق عند الإنشاء — فلا يُقبل صداه في التعديل.
    """
    return value if isinstance(value, bool) else (type(value).__name__, value)


def _scope_id_list(value):
    """قائمة معرّفات ترتيبُها لا يعني شيئاً ⇒ مجموعةٌ مرتّبة؛ وغيرُها تُعاد خاماً."""
    if isinstance(value, list) and all(
            isinstance(item, int) and not isinstance(item, bool) for item in value):
        return sorted(set(value))
    return value


def stocktake_scope_signature(value):
    """الشكل المعياريّ لنطاق الجرد — دالةٌ صرفة، بلا استعلامٍ واحد على القاعدة.

    **لماذا:** المقارنة في تعديل الجرد (`StocktakeSerializer.update`) تقع بين ما
    يرسله العميل وما خُزِّن وقت الإنشاء، والصدى المكافئ ليس تعديلاً: ترتيبُ
    تصنيفاتٍ مختلف، أو مفتاحُ افتراضٍ غائب، أو `products: []` في صدى عميلٍ قديم —
    ومقارنةُ القاموس الخام كانت ترفضها 400 وهي ليست اختلافاً. **وشكلٌ واحد
    للطرفين** يُكمّل المفاتيح الخمسة افتراضاتها قبل المقارنة
    (`all/uncategorized/include_inactive = False`، و`categories/products = []`)
    لأن المفتاح الجديد (منتجات) سيأتي `[]` في صدى العملاء القدامى، فيُقرأ صدىً لا
    اختلافاً. والمفاتيح المجهولة **تبقى** في الشكل المعياري: إسقاطُها كان سيجعل
    نطاقاً بمفتاحٍ زائد مطابقاً لنطاقٍ بلا المفتاح فيمرّ ما يجب أن يُرفض.
    """
    if not isinstance(value, dict):
        return value
    signature = dict(value)
    for key in ('all', 'uncategorized', 'include_inactive'):
        signature[key] = _scope_flag(value.get(key, False))
    for key in ('categories', 'products'):
        signature[key] = _scope_id_list(value.get(key, []))
    return signature


def _normalize_stocktake_scope(scope, tenant):
    """يتحقّق من نطاق الجرد ويُعيده بشكله المعياري (المفاتيح الأربعة، و`products`
    إن بقي غير فارغ).

    الدلالة **صريحة لا ضمنية** (قرار ٣ في خطة الجرد): التصنيف المختار يعني منتجاته
    المباشرة وحدها، لا أحفاده. توسيعُ الأحفاد هنا كان سيجعل «جزئي» غير قابلٍ للتعبير.

    `products` منتجاتٌ صريحة **اتحاداً** مع التصنيفات و«بلا تصنيف»، وتُسقَط منها —
    لا تُرفض — ما يغطّيه اختيارٌ آخر أصلاً: منتجٌ تصنيفه مؤشَّر، أو بلا تصنيفٍ مع
    `uncategorized`. الإسقاط هنا هو ما يُبقي المعنى واحداً وقت البناء: `all` يبتلع
    كلّ منتجٍ صريح، فالمفتاح لا يُخزَّن إلا إن بقي له معنى.
    """
    from .models import ProductCategory

    if not isinstance(scope, dict):
        raise _scope_error('نطاق الجرد غير صالح')
    unknown = sorted(set(scope) - STOCKTAKE_SCOPE_KEYS)
    if unknown:
        raise _scope_error(f'مفتاح غير معروف في نطاق الجرد: {unknown[0]}')
    for key in ('all', 'uncategorized', 'include_inactive'):
        # `bool` وحدها: `1` و`"true"` ليست علَماً، وقبولُهما يفتح نطاقاً بلا قصد.
        if key in scope and not isinstance(scope[key], bool):
            raise _scope_error(f'قيمة «{key}» في نطاق الجرد يجب أن تكون صحيحاً أو خطأً')

    categories = scope.get('categories', [])
    if not isinstance(categories, list):
        raise _scope_error('قائمة التصنيفات في نطاق الجرد غير صالحة')
    if any(not isinstance(cid, int) or isinstance(cid, bool) for cid in categories):
        raise _scope_error('معرّفات التصنيفات يجب أن تكون أعداداً صحيحة')
    # الحدّ قبل فحص الوجود: قائمة 2001 معرّفاً كلّها غير موجودة تُرفض بالحدّ،
    # لا برسالةٍ تسمّي ألفَي تصنيف.
    if len(categories) > STOCKTAKE_SCOPE_MAX_CATEGORIES:
        raise _scope_error(
            f'الحد الأقصى {STOCKTAKE_SCOPE_MAX_CATEGORIES} تصنيف في الجرد الواحد')
    categories = sorted(set(categories))

    found = set(
        ProductCategory.objects.filter(tenant=tenant, pk__in=categories)
        .values_list('pk', flat=True)
    )
    missing = [cid for cid in categories if cid not in found]
    if missing:
        listed = '، '.join(str(cid) for cid in missing)
        raise _scope_error(f'تصنيفات غير موجودة لهذه الشركة: {listed}')

    products = scope.get('products', [])
    if not isinstance(products, list):
        raise _scope_error('قائمة المنتجات في نطاق الجرد غير صالحة')
    if any(not isinstance(pid, int) or isinstance(pid, bool) for pid in products):
        raise _scope_error('معرّفات المنتجات يجب أن تكون أعداداً صحيحة')
    if len(products) > STOCKTAKE_SCOPE_MAX_PRODUCTS:
        raise _scope_error(
            f'الحد الأقصى {STOCKTAKE_SCOPE_MAX_PRODUCTS} منتج في الجرد الواحد')
    products = sorted(set(products))

    # قراءةٌ واحدة للأعمدة الأربعة التي يحتاجها التحقّق والتطبيع معاً: الوجود
    # (عزل الشركة)، والأهلية (الخدمة والحالة)، والتصنيف (إسقاطُ المكرَّر). ثلاثةُ
    # استعلاماتٍ منفصلة كانت ستقرأ الصفوف نفسها ثلاث مرّات داخل معاملة الكتابة.
    rows = {}
    if products:
        rows = {
            row['pk']: row
            for row in Product.objects.filter(tenant=tenant, pk__in=products)
            .values('pk', 'category_id', 'is_service', 'is_active')
        }
    missing = [pid for pid in products if pid not in rows]
    if missing:
        listed = '، '.join(str(pid) for pid in missing)
        raise _scope_error(f'منتجات غير موجودة لهذه الشركة: {listed}')

    include_inactive = scope.get('include_inactive', False)
    rejected = [
        pid for pid in products
        if rows[pid]['is_service'] or (not rows[pid]['is_active'] and not include_inactive)
    ]
    if rejected:
        listed = '، '.join(str(pid) for pid in rejected)
        raise _scope_error(f'منتجات لا تدخل هذا الجرد (خدمة أو غير فعّال): {listed}')

    normalized = {
        'all': scope.get('all', False),
        'categories': categories,
        'uncategorized': scope.get('uncategorized', False),
        'include_inactive': include_inactive,
    }
    # المفتاح يُخزَّن فقط إن بقي غير فارغ بعد الإسقاط — و`products: []` ضجيجٌ في
    # كل نطاقٍ يدويّ، والصدى يقرأ الغياب كما يقرأ الفراغ (stocktake_scope_signature).
    if not normalized['all']:
        covered = set(categories)
        products = [
            pid for pid in products
            if not (rows[pid]['category_id'] in covered
                    or (rows[pid]['category_id'] is None and normalized['uncategorized']))
        ]
    else:
        products = []
    if products:
        normalized['products'] = products

    if (not normalized['all'] and not categories and not normalized['uncategorized']
            and not products):
        raise _scope_error('اختر تصنيفاً واحداً على الأقل')
    return normalized


def _stocktake_scope_products(tenant, include_inactive):
    """المنتجات المؤهّلة لأيّ جرد: شركةٌ واحدة، بلا خدمات، ونشطة إلا بعلمٍ صريح.

    مصدرٌ واحد يقرأه **توليد البنود** و**عدّادات النطاق** معاً: نسخةٌ ثانية من
    الشرطين كانت ستجعل الشاشة تعدّ منتجاً لا يدخل الجرد (أو العكس) بلا أن يحمرّ
    شيء حتى يختلف الرقمان أمام المستخدم.
    """
    products = Product.objects.filter(tenant=tenant, is_service=False)
    if not include_inactive:
        products = products.filter(is_active=True)
    return products


def stocktake_scope_counts(*, tenant, include_inactive):
    """عدّادات المنتجات المباشرة لكل تصنيف + بلا تصنيف + الإجمالي.

    استعلامٌ واحد مجمَّع (لا استعلام لكل عقدة): الشجرة في الإنتاج آلاف العُقد،
    والعدّاد يُفتح مع كل «جرد جديد».
    """
    from django.db.models import Count

    rows = (
        _stocktake_scope_products(tenant, include_inactive)
        .values('category_id')
        .annotate(total=Count('id'))
    )
    categories = {}
    uncategorized = 0
    total = 0
    for row in rows:
        count = row['total']
        total += count
        category_id = row['category_id']
        if category_id is None:
            uncategorized = count
        else:
            categories[str(category_id)] = count
    return {'categories': categories, 'uncategorized': uncategorized, 'all': total}


def create_stocktake_from_scope(*, tenant, user, stocktake_date, warehouse, notes, scope):
    """K1: يولّد جرداً من نطاق تصنيفات — بندٌ لكل منتج مطابق، بلا كتالوجٍ في العميل.

    البنود تُنشأ `counted_quantity=None` (لم تُعدّ بعد)، والترقيم يبقى في
    `post_stocktake` كما هو — الجرد مسودّةٌ حتى يرحّله المدير.
    """
    from django.db.models import Q

    from .models import Stocktake, StocktakeLine

    # التحقّق وقراءة المعرّفات داخل المعاملة نفسها التي تكتب: قائمة المنتجات
    # المقروءة قبلها كانت تُقرأ على لقطةٍ تسبق الإنشاء، وبينهما يمكن أن يتغيّر
    # الكتالوج — فتولد البنود من مجموعةٍ ليست ما تحقّق منه النطاق.
    with transaction.atomic():
        normalized = _normalize_stocktake_scope(scope, tenant)
        products = _stocktake_scope_products(tenant, normalized['include_inactive'])
        if not normalized['all']:
            # اتحادٌ واحد: تصنيفاتٌ مؤشَّرة ∪ منتجاتٌ صريحة ∪ «بلا تصنيف» — فوق
            # قاعدة الأهلية نفسها، فلا يُولَّد منتجٌ لم يعدّه العدّاد ولا العكس.
            condition = Q(category_id__in=normalized['categories'])
            if normalized.get('products'):
                condition |= Q(pk__in=normalized['products'])
            if normalized['uncategorized']:
                condition |= Q(category__isnull=True)
            products = products.filter(condition)
        product_ids = list(products.order_by('pk').values_list('pk', flat=True))
        if not product_ids:
            raise _scope_error('لا منتجات في هذا الاختيار')

        stocktake = Stocktake.objects.create(
            tenant=tenant, stocktake_date=stocktake_date, warehouse=warehouse,
            notes=notes or '', scope=normalized,
            created_by=user if getattr(user, 'pk', None) else None,
        )
        StocktakeLine.objects.bulk_create(
            [StocktakeLine(stocktake=stocktake, product_id=pid, counted_quantity=None)
             for pid in product_ids],
            batch_size=500,
        )
    # بلا PII: معرّفات وعدد فقط.
    logger.info(
        "Stocktake #%s created from scope (tenant=%s, lines=%d, products=%d)",
        stocktake.id, tenant.pk, len(product_ids), len(normalized.get('products', [])))
    return stocktake


def stocktake_count_scope_category_ids(categories):
    """نطاق رابط العدّ ← مجموعة معرّفات تصنيفٍ مباشرة، أو `None` = الجرد كلّه.

    دلالةٌ واحدة يستعملها العرض والإدارة والكتابة العامة (K3)، فلا تنحرف
    «الأسطر التي يراها الموظف» عن «الأسطر التي يكتبها». لا أحفاد ضمنياً —
    نفس دلالة نطاق الجرد في K1 (قرار ٣ في الخطة).

    وقيمةٌ معطوبة (ليست قائمة) تُقرأ **نطاقاً فارغاً** لا `None`: الخطأ في
    الاتجاه الآمن (لا سطر) لا في اتجاه «كل الأسطر».
    """
    if categories is None:
        return None
    if not isinstance(categories, (list, tuple)):
        return set()
    return {int(category_id) for category_id in categories}


def stocktake_line_in_count_scope(line, category_ids) -> bool:
    """هل يدخل هذا السطر نطاق الرابط؟ التصنيف **المباشر** للمنتج وحده."""
    if category_ids is None:
        return True
    return line.product.category_id in category_ids


def _next_stocktake_number(tenant_id):
    """رقم الجرد التالي من دفتر `TenantBook` (قفلٌ وذرّية) بدل MAX+1.

    CONTINUITY: شركةٌ جردت قبل وجود دفتر الجرد عندها أرقام JRD-nnnn بلا دفتر —
    فيُزرع الدفتر مرّةً واحدة من **أعلى** رقمٍ قائم، وإلّا عاد التسلسل إلى
    JRD-0001 وكرّر رقماً مستعملاً.
    """
    from .models import Stocktake
    from tenants.models import Tenant, TenantBook
    from accounting.services import next_document_number

    book_key = dict(
        tenant_id=tenant_id, branch_id=None,
        document_type='stocktake', book_number=0,
    )
    if not TenantBook.objects.filter(**book_key).exists():
        # قفل صفّ الشركة يُسلسِل الزرع: `branch=NULL` يُبطل قيد الفرادة على MySQL،
        # فترحيلان متزامنان كانا يُنشئان دفترين فينكسر الترقيم بعدهما للأبد.
        Tenant.objects.select_for_update().get(pk=tenant_id)
        # إعادة الفحص بعد القفل قراءةٌ حالّة (select_for_update) لا لقطةً قديمة
        # تحت REPEATABLE READ، فترى الدفتر الذي زرعه الترحيل الذي سبقنا.
        if TenantBook.objects.select_for_update().filter(**book_key).first() is None:
            highest = 0
            numbers = (
                Stocktake.objects.filter(tenant_id=tenant_id)
                .exclude(stocktake_number='')
                .values_list('stocktake_number', flat=True)
            )
            for number in numbers:
                suffix = _doc_number_suffix(number)
                if suffix is not None:
                    highest = max(highest, suffix)
            TenantBook.objects.create(
                **book_key,
                name='stocktake [0]', last_used_number=highest, is_active=True,
            )
    return f"JRD-{next_document_number(tenant_id, 'stocktake'):04d}"


def post_warehouse_transfer(transfer, user=None):
    """T-I1: يرحّل تحويلاً بين مستودعين — استلام الوجهة بكلفة صرف المصدر. لا قيد محاسبي."""
    from .models import WarehouseTransfer
    if transfer.is_posted:
        raise ValidationError("التحويل مُرحَّل مسبقاً.")
    if transfer.source_warehouse_id == transfer.dest_warehouse_id:
        raise ValidationError("مستودع المصدر والوجهة متطابقان.")
    lines = list(transfer.lines.select_related('product').all())
    if not lines:
        raise ValidationError("أضف بنداً واحداً على الأقل.")

    with transaction.atomic():
        if not transfer.transfer_number:
            transfer.transfer_number = _next_doc_number(
                transfer.tenant_id, WarehouseTransfer, 'transfer_number', 'TRF')
        for ln in lines:
            prod = ln.product
            out_movement = record_stock_movement(
                product=prod, movement_type='OUT', quantity=ln.quantity,
                reference_type='WAREHOUSE_TRANSFER', reference_id=transfer.id,
                movement_date=transfer.transfer_date, tenant=transfer.tenant,
                warehouse=transfer.source_warehouse,
                notes=f"تحويل إلى {transfer.dest_warehouse.name}",
            )
            record_stock_movement(
                product=prod, movement_type='IN', quantity=ln.quantity,
                unit_cost=out_movement.unit_cost,
                reference_type='WAREHOUSE_TRANSFER', reference_id=transfer.id,
                movement_date=transfer.transfer_date, tenant=transfer.tenant,
                warehouse=transfer.dest_warehouse,
                notes=f"تحويل من {transfer.source_warehouse.name}",
            )
        transfer.is_posted = True
        transfer.save(update_fields=['is_posted', 'transfer_number'])
    logger.info("Warehouse transfer #%s posted (%d lines)", transfer.id, len(lines))
    return transfer


def unpost_warehouse_transfer(transfer, user=None):
    """يعكس التحويل: استلام المصدر بكلفة صرف الوجهة، بلا قيد محاسبي."""
    if not transfer.is_posted:
        raise ValidationError("التحويل ليس مُرحَّلاً.")
    lines = list(transfer.lines.select_related('product').all())
    with transaction.atomic():
        for ln in lines:
            prod = ln.product
            out_movement = record_stock_movement(
                product=prod, movement_type='OUT', quantity=ln.quantity,
                reference_type='WAREHOUSE_TRANSFER', reference_id=transfer.id,
                movement_date=transfer.transfer_date, tenant=transfer.tenant,
                warehouse=transfer.dest_warehouse, notes="عكس تحويل",
            )
            record_stock_movement(
                product=prod, movement_type='IN', quantity=ln.quantity,
                unit_cost=out_movement.unit_cost,
                reference_type='WAREHOUSE_TRANSFER', reference_id=transfer.id,
                movement_date=transfer.transfer_date, tenant=transfer.tenant,
                warehouse=transfer.source_warehouse, notes="عكس تحويل",
            )
        transfer.is_posted = False
        transfer.save(update_fields=['is_posted'])
    return transfer


def _lock_stocktake_products(tenant_id, product_ids):
    """قفل صفوف منتجات الجرد دفعةً واحدة بترتيب `pk` لا بترتيب البنود، فلا
    يتصادم ترحيلان بترتيبَي بنودٍ مختلفين — نفس مبدأ `record_stock_movement`.

    منفصلةٌ عن حلقة التسوية لتُقاس وحدها: أيّ منتجاتٍ تُقفل قرارٌ مستقلٌّ عن
    كيف تُسوّى (K1: بنودُ النطاق غير المعدودة لا تُقفل).
    """
    return {
        p.pk: p for p in Product.objects.select_for_update().filter(
            tenant_id=tenant_id, pk__in=product_ids).order_by('pk')
    }


def post_stocktake(stocktake, user=None, uncounted_as_zero=False):
    """T-I2: يرحّل جرداً — يسوّي رصيد كل منتج ليطابق الكمية المعدودة عبر حركات
    ADJUST_IN/ADJUST_OUT، ويُنشئ قيد فرق الجرد (المخزون مقابل تكلفة البضاعة المباعة).
      فائض (عُدّ > النظام): مدين المخزون / دائن ت.ب.م.
      عجز  (عُدّ < النظام): مدين ت.ب.م / دائن المخزون.

    K1: الأسطر غير المعدودة (`counted_quantity is None`) **تُستثنى** افتراضاً — لا
    حركة ولا قيد، مع لقطة رصيدٍ للتدقيق — أو تُعتبر صفراً بـ`uncounted_as_zero`
    (قرار المالك ق٢). وإن كانت كل الأسطر غير معدودة بلا العلم نرفض قبل أي كتابة.
    """
    from .models import Stocktake, StocktakeLine
    from accounting.services import post_journal
    if stocktake.is_posted:
        raise ValidationError("الجرد مُرحَّل مسبقاً.")

    # تجميع أطراف القيد حسب الحساب (مخزون/ت.ب.م) عبر كل البنود.
    debit_by_acct = {}   # account_id -> Decimal
    credit_by_acct = {}
    acct_obj = {}

    def _add(d, acct, amt):
        d[acct.id] = d.get(acct.id, Decimal('0')) + amt
        acct_obj[acct.id] = acct

    with transaction.atomic():
        # الحارس هو الصفّ المقفول لا الكائن الممرَّر: نسخةٌ قديمة (`is_posted=False`)
        # تمرّ من الفحص أعلاه، والحركة دلتا بينما القيد idempotent — فينحرف
        # المخزون عن الدفاتر. القفل وإعادة الفحص يمنعان الترحيل المزدوج.
        locked = (
            Stocktake.objects.select_for_update()
            .filter(pk=stocktake.pk, tenant_id=stocktake.tenant_id)
            .first()
        )
        if locked is None:
            raise ValidationError("الجرد غير موجود.")
        if locked.is_posted:
            raise ValidationError("الجرد مُرحَّل مسبقاً.")

        lines = list(locked.lines.select_related('product').all())
        if not lines:
            raise ValidationError("أضف بنداً واحداً على الأقل.")
        # بندان لمنتجٍ واحد (صفوفٌ قديمة): الرصيد يُقرأ مرة واحدة فيحسب الثاني فرقه
        # على رصيدٍ قديم ويُسوَّى المخزون مرتين — نرفض قبل أي أثر.
        seen_products = set()
        for ln in lines:
            if ln.product_id in seen_products:
                raise ValidationError(
                    f"المنتج «{product_display_name(ln.product)}» مكرَّر في بنود الجرد — "
                    "ادمج كمياته في بند واحد قبل الترحيل.")
            seen_products.add(ln.product_id)

        # لا شيء عُدّ إطلاقاً وبلا «اعتبرها صفراً»: رفضٌ قبل الترقيم وأي حركة/قيد.
        uncounted = [ln for ln in lines if ln.counted_quantity is None]
        if len(uncounted) == len(lines) and not uncounted_as_zero:
            raise ValidationError(
                "لم يُعدّ أيّ بند — أدخل الكميات أو اختر «اعتبرها صفراً»")

        # من عدّ الأسطر التي تُعتبر صفراً — نفس دالّة عرض المستخدم في التقارير.
        counter_name = ''
        counted_at = timezone.now()
        if uncounted_as_zero and uncounted:
            from core.user_roles import user_display_name
            counter_name = user_display_name(user)

        # ترتيب الأقفال: الجرد ← الشركة/الدفتر ← المنتجات؛ الرقم قبل المنتجات لأن الترقيم قد يقفل صفّ
        # الشركة (زرع الدفتر: `Tenant.select_for_update`) أو يُدخل الدفتر (قفل FK مشترك عليه)، فقفلُ منتجٍ قبله يُغلق الحلقة مع بيعٍ ينتظره (1213).
        if not locked.stocktake_number:
            locked.stocktake_number = _next_stocktake_number(locked.tenant_id)

        # رصيد النظام يُقرأ من صفوف المنتجات المقفولة في هذه المعاملة نفسها — لا من
        # `ln.product` الذي جُلب قبل القفل فرآه ترحيلٌ متزامنٌ آخر برصيدٍ قديم.
        # ويُقفل من الأسطر ما سيُرحَّل وحده (معدوداً، أو غير معدودٍ بـ«اعتبرها صفراً»):
        # بندُ نطاقٍ كبيرٍ غير معدود لا حركة له ولا تسوية، فلا يُقفل ولا يُثقل الأقفال.
        posting_ids = {
            ln.product_id for ln in lines
            if ln.counted_quantity is not None or uncounted_as_zero
        }
        products = _lock_stocktake_products(locked.tenant_id, posting_ids)
        # المستثناة: لقطةُ رصيدٍ للتدقيق من قراءةٍ مقيَّدة بالشركة **بلا قفل**
        # (لا تُسوّى)، وتُكتب كلقطةٍ واحدة مجمّعة بدل UPDATE لكل سطر.
        excluded = [] if uncounted_as_zero else uncounted
        balances = {}
        if excluded:
            balances = dict(
                Product.objects.filter(
                    tenant_id=locked.tenant_id,
                    pk__in=[ln.product_id for ln in excluded],
                ).values_list('pk', 'quantity_on_hand')
            )
        # الحارس يغطّي منتجات كل الأسطر — المقفولة والمستثناة معاً.
        if seen_products - (set(products) | set(balances)):
            raise ValidationError("بند جردٍ يشير إلى منتجٍ لا يتبع الشركة.")
        for ln in excluded:
            ln.system_quantity = balances[ln.product_id]
            ln.variance = Decimal('0')
        if excluded:
            StocktakeLine.objects.bulk_update(excluded, ['system_quantity', 'variance'])

        for ln in lines:
            if ln.counted_quantity is None and not uncounted_as_zero:
                continue   # مستثنى: لقطته كُتبت أعلاه، ولا حركة ولا أثر في القيد.
            prod = products[ln.product_id]
            system_qty = Decimal(str(prod.quantity_on_hand))
            counted = ln.counted_quantity
            if counted is None:
                # «اعتبرها صفراً»: عُدّت فعلاً بصفرٍ الآن، ويُختم مَن اعتبرها.
                counted = Decimal('0')
                ln.set_count(counted, counter_name, counted_at)
            counted = Decimal(str(counted))
            variance = (counted - system_qty).quantize(Decimal('0.0001'))
            ln.system_quantity = system_qty
            ln.variance = variance
            ln.save(update_fields=[
                'counted_quantity', 'counted_by_name', 'counted_at',
                'system_quantity', 'variance'])
            if variance == 0:
                continue
            avg = Decimal(str(prod.avg_cost or 0))
            inv_acct = _resolve_line_account(prod, 'inventory', tenant_id=locked.tenant_id)
            cogs_acct = _resolve_line_account(prod, 'cogs', tenant_id=locked.tenant_id)
            if variance > 0:
                # فائض: زيادة مخزون — `avg_cost` إن كان موجباً، وإلا كلفة آخر طبقة، وإلا صفر.
                surplus_unit_cost = (
                    avg if avg > 0
                    else _last_layer_unit_cost(tenant_id=locked.tenant_id, product_id=prod.pk)
                )
                mv = record_stock_movement(
                    product=prod, movement_type='ADJUST_IN', quantity=variance,
                    unit_cost=surplus_unit_cost,
                    reference_type='STOCKTAKE', reference_id=locked.id,
                    movement_date=locked.stocktake_date, tenant=locked.tenant,
                    warehouse=locked.warehouse, notes="فائض جرد",
                )
                value = Decimal(str(mv.total_cost or 0)).quantize(Decimal('0.01'))
                if value > 0:
                    _add(debit_by_acct, inv_acct, value)
                    _add(credit_by_acct, cogs_acct, value)
            else:
                # عجز: نقص مخزون — قيمة القيد من تكلفة الحركة المستهلكة من طبقات FIFO.
                mv = record_stock_movement(
                    product=prod, movement_type='ADJUST_OUT', quantity=abs(variance),
                    reference_type='STOCKTAKE', reference_id=locked.id,
                    movement_date=locked.stocktake_date, tenant=locked.tenant,
                    warehouse=locked.warehouse, notes="عجز جرد",
                )
                value = Decimal(str(mv.total_cost or 0)).quantize(Decimal('0.01'))
                if value > 0:
                    _add(debit_by_acct, cogs_acct, value)
                    _add(credit_by_acct, inv_acct, value)

        # بناء أطراف القيد (صافي مدين/دائن لكل حساب) وترحيله إن وُجد فرق قيمي.
        lines_data = []
        net = {}
        for aid, amt in debit_by_acct.items():
            net[aid] = net.get(aid, Decimal('0')) + amt
        for aid, amt in credit_by_acct.items():
            net[aid] = net.get(aid, Decimal('0')) - amt
        for aid, amt in net.items():
            if amt == 0:
                continue
            if amt > 0:
                lines_data.append({'account': aid, 'debit': amt, 'credit': Decimal('0'), 'description': 'فرق جرد'})
            else:
                lines_data.append({'account': aid, 'debit': Decimal('0'), 'credit': -amt, 'description': 'فرق جرد'})

        journal = None
        if lines_data:
            journal = post_journal(
                tenant_id=locked.tenant_id,
                transaction_date=locked.stocktake_date,
                reference_type='STOCKTAKE',
                reference_id=locked.id,
                description=f"فرق جرد {locked.stocktake_number}",
                lines_data=lines_data,
                user=user,
            )
        locked.is_posted = True
        locked.journal = journal
        locked.save(update_fields=['is_posted', 'journal', 'stocktake_number', 'updated_at'])

        # K3: الترحيل يُبطل كل روابط العدّ في المعاملة نفسها — الرابط حيٌّ ما
        # دام الجرد مسودّة، وترحيلُه آخر لحظةٍ يجوز أن يكتب فيها موظف. الإبطال
        # هنا لا في العرض، فأي مسار ترحيلٍ آخر (أمر إداري، اختبار) يحميه أيضاً.
        from docshare.services import revoke_share
        from .models import StocktakeCountLink

        for count_link in (
            StocktakeCountLink.objects.filter(stocktake=locked).select_related('share')
        ):
            revoke_share(count_link.share, user=user)

    # المستدعي (و`StocktakeViewSet.post_doc`) يقرأ الكائن الممرَّر بعد الترحيل.
    stocktake.is_posted = locked.is_posted
    stocktake.stocktake_number = locked.stocktake_number
    stocktake.journal = locked.journal
    stocktake.updated_at = locked.updated_at
    logger.info("Stocktake #%s posted (journal=%s)", locked.id, journal.id if journal else None)
    return stocktake


# ──────────────────────────────────────────────────────────────────────────
# T2: أثر تعطيل المنتج — ما يحذّر منه المستخدم قبل التأكيد.
# التعطيل بوجود رصيد **مسموح** (قرار المالك)، لكنه لا يمسّ المستندات غير المرحَّلة
# التي ما زالت تحمل المنتج: تبقى كما هي وتُرحَّل لاحقاً (حارس الترحيل تذكرة T3).
# قراءةٌ بلا أي أثر — لا حركة مخزون ولا قيد.
# ──────────────────────────────────────────────────────────────────────────
DEACTIVATION_IMPACT_MAX_ROWS = 20


def draft_documents_holding(tenant, *, product_id=None, partner_id=None,
                            max_rows=DEACTIVATION_IMPACT_MAX_ROWS):
    """(العدد الكلي، أحدث `max_rows` مستنداً) من المستندات **غير المرحَّلة** التي تحمل
    المنتج في سطرٍ (`product_id`) أو تخصّ الطرف (`partner_id`) — مصدرٌ واحد لنافذتي أثر
    إيقاف المنتج (`product_deactivation_impact`) والطرف (`partners/views.py`).

    «غير مرحَّل» = ما قد يُرحَّل/يُؤكَّد/يُحوَّل لاحقاً فيرفضه حارس «غير نشط»
    (`core/active_guard.py`): فواتير بيع مسودة وشراء غير مرحَّلة (إلا المؤرشفة)، عروض
    أسعار وطلبيات مفتوحة، عروض الموردين وطلباتها المفتوحة، تحويلات المستودعات وجردها
    غير المرحَّل (للمنتج وحده — لا طرف لها). التسمية من معجم الشركة حيث له مفتاح.
    كل استعلامٍ مقيَّد بالشركة. الأحدث أولاً (التاريخ ثم المعرّف).
    """
    from logistics.models import (
        PurchaseInvoice, PurchaseOrder, PurchaseRFQ, SupplierQuotation,
    )
    from core.terminology import term
    from sales.models import SalesInvoice, SalesOrder, SalesQuotation
    from .models import Stocktake, WarehouseTransfer

    # (النوع، التسمية، الاستعلام، حقل الرقم، حقل التاريخ، علاقة السطور، حقل الطرف)
    specs = [
        ('sales_invoice', term(tenant, 'doc.sales_invoice'),
         SalesInvoice.objects.filter(status=SalesInvoice.STATUS_DRAFT),
         'invoice_number', 'invoice_date', 'lines', 'customer_id'),
        ('sales_quotation', term(tenant, 'doc.quotation'),
         SalesQuotation.objects.filter(status__in=[
             SalesQuotation.STATUS_DRAFT, SalesQuotation.STATUS_SENT,
             SalesQuotation.STATUS_ACCEPTED]),
         'quotation_number', 'quotation_date', 'lines', 'customer_id'),
        ('sales_order', 'طلبية زبون',
         SalesOrder.objects.filter(status__in=[
             SalesOrder.STATUS_DRAFT, SalesOrder.STATUS_CONFIRMED]),
         'order_number', 'order_date', 'lines', 'customer_id'),
        ('purchase_invoice', term(tenant, 'doc.purchase_invoice'),
         PurchaseInvoice.objects.filter(is_posted=False).exclude(status='archived'),
         'invoice_number', 'invoice_date', 'items', 'partner_id'),
        ('purchase_order', 'أمر شراء',
         PurchaseOrder.objects.filter(status__in=[
             PurchaseOrder.STATUS_DRAFT, PurchaseOrder.STATUS_CONFIRMED]),
         'order_number', 'order_date', 'lines', 'supplier_id'),
        ('supplier_quotation', 'عرض سعر مورّد',
         SupplierQuotation.objects.filter(status__in=[
             SupplierQuotation.STATUS_DRAFT, SupplierQuotation.STATUS_SENT,
             SupplierQuotation.STATUS_PENDING_INFO,
             SupplierQuotation.STATUS_UNDER_DISCUSSION,
             SupplierQuotation.STATUS_ACCEPTED]),
         'quotation_number', 'quotation_date', 'lines', 'supplier_id'),
        ('purchase_rfq', term(tenant, 'doc.purchase_rfq'),
         PurchaseRFQ.objects.filter(status__in=[
             PurchaseRFQ.STATUS_DRAFT, PurchaseRFQ.STATUS_SENT]),
         'rfq_number', 'rfq_date', 'lines', None),
        ('warehouse_transfer', 'تحويل مستودعات',
         WarehouseTransfer.objects.filter(is_posted=False),
         'transfer_number', 'transfer_date', 'lines', None),
        ('stocktake', 'جرد',
         Stocktake.objects.filter(is_posted=False),
         'stocktake_number', 'stocktake_date', 'lines', None),
    ]

    total = 0
    rows = []
    for kind, label, qs, number_field, date_field, lines_rel, partner_field in specs:
        if product_id is not None:
            qs = qs.filter(**{f'{lines_rel}__product_id': product_id})
        if partner_id is not None:
            if partner_field is None:
                continue
            qs = qs.filter(**{partner_field: partner_id})
        qs = qs.filter(tenant_id=tenant.TenantID).distinct()
        total += qs.count()
        newest = qs.order_by(f'-{date_field}', '-id').values('id', number_field, date_field)
        for doc in newest[:max_rows]:
            when = doc[date_field]
            rows.append({
                'kind': kind,
                'kind_label': label,
                'id': doc['id'],
                'number': doc[number_field] or str(doc['id']),
                'date': when.isoformat() if when else None,
            })
    rows.sort(key=lambda r: (r['date'] or '', r['id']), reverse=True)
    return total, rows[:max_rows]


def product_deactivation_impact(product, *, max_rows=DEACTIVATION_IMPACT_MAX_ROWS):
    """الرصيد الحالي + المستندات غير المرحَّلة التي تحمل المنتج في سطر
    (`draft_documents_holding`). قراءةٌ بلا أي أثر — لا حركة مخزون ولا قيد."""
    total, rows = draft_documents_holding(
        product.tenant, product_id=product.id, max_rows=max_rows)
    return {
        'quantity_on_hand': str(product.quantity_on_hand),
        'draft_documents_count': total,
        'draft_documents': rows,
    }
