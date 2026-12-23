_tax_period_guards = []
_serial_requirement_providers = []
_purchase_line_extensions = {}
_purchase_line_cost_providers = []
_import_journey_enrichers = []


def register_tax_period_guard(guard) -> None:
    """سجّل حارساً مرة واحدة، بما يلائم إعادة تحميل Django في التطوير."""
    if not callable(guard):
        raise TypeError("tax period guard must be callable")
    if guard not in _tax_period_guards:
        _tax_period_guards.append(guard)


def run_tax_period_guards(tenant_id, transaction_date) -> None:
    """شغّل الحرّاس المسجّلة؛ السجل الفارغ no-op حقيقي."""
    for guard in tuple(_tax_period_guards):
        guard(tenant_id, transaction_date)


def register_serial_requirement(provider) -> None:
    """سجّل مزوّداً — نمط `provider(tenant_id, product_ids) -> {product_id: سبب}` (#233).

    على نمط `register_tax_period_guard` حرفياً: تسجيلٌ مرّةً واحدة، بما يلائم
    إعادة تحميل جانغو في التطوير. يسجّله `after_sales` عند الإقلاع
    (`AppConfig.ready`)؛ لا استيراد لـ`after_sales` من `inventory`/`sales`/
    `logistics` — الربط من هنا وحده.
    """
    if not callable(provider):
        raise TypeError("serial requirement provider must be callable")
    if provider not in _serial_requirement_providers:
        _serial_requirement_providers.append(provider)


def serial_requirements(tenant_id, product_ids) -> dict:
    """يجمع كل المزوّدين المسجَّلين لمنتجات مستندٍ واحد — نداءٌ واحد للدفعة لا لكل بند.

    السجل الفارغ (لا مزوّد، أو لا معرّفات) يعيد قاموساً فارغاً بلا استعلام —
    نفس روح `run_tax_period_guards` الفارغة.
    """
    ids = [pid for pid in dict.fromkeys(product_ids) if pid]
    if not ids or not _serial_requirement_providers:
        return {}
    result: dict = {}
    for provider in tuple(_serial_requirement_providers):
        result.update(provider(tenant_id, ids) or {})
    return result


def register_purchase_line_extension(key, read, write) -> None:
    """سجّل امتداداً لسطر فاتورة الشراء — قراءةٌ وكتابةٌ تحت مفتاح `key` (#235).

    - `read(tenant_id, items) -> {item_id: payload}`: نداءٌ واحد لكل فاتورة لا لكل بند.
    - `write(tenant_id, item, payload, user)`: يُنادى داخل معاملة حفظ الفاتورة؛
      رفعُه لخطأ تحقّق يُسقط الحفظ كلَّه.

    على نمط `register_serial_requirement`: يسجّله `after_sales` عند الإقلاع، ولا
    يعرف `logistics` اسمَ الامتداد ولا مضمونه — الحمولة تصل تحت
    `extensions[key]` وتعود منها.
    """
    if not callable(read) or not callable(write):
        raise TypeError("purchase line extension read/write must be callable")
    _purchase_line_extensions[key] = (read, write)


def purchase_line_extension_reads(tenant_id, items) -> dict:
    """يجمع قراءات كل الامتدادات لبنود فاتورةٍ واحدة: `{item_id: {key: payload}}`.

    السجل الفارغ أو لا بنود ⇒ قاموسٌ فارغ بلا استعلام.
    """
    items = list(items)
    if not items or not _purchase_line_extensions:
        return {}
    result: dict = {}
    for key, (read, _write) in tuple(_purchase_line_extensions.items()):
        for item_id, payload in (read(tenant_id, items) or {}).items():
            result.setdefault(item_id, {})[key] = payload
    return result


def write_purchase_line_extensions(tenant_id, item, extensions, user) -> None:
    """يمرّر حمولة كل امتدادٍ مسجَّل وردت في `extensions` إلى كاتبه.

    مفتاحٌ غائب عن الحمولة لا يُنادى كاتبُه — فلا يُمسّ صفٌّ قائم بحفظٍ لا يذكره،
    ومفتاحٌ غير مسجَّل يُهمل.
    """
    if not extensions or not _purchase_line_extensions:
        return
    for key, (_read, write) in tuple(_purchase_line_extensions.items()):
        if key in extensions:
            write(tenant_id, item, extensions[key], user)


def register_purchase_line_cost_provider(provider) -> None:
    """سجّل مزوّد تكلفة بنود فاتورة الشراء — `provider(invoice) -> {item_id: تكلفة} | None`.

    على نمط `register_serial_requirement`: يسجّله `logistics` عند الإقلاع
    (`AppConfig.ready`) بـ`posted_goods_line_costs`، فيسأل `inventory` عن تكلفة بنود
    الفاتورة الدولية المرحّلة دون أن يستورد `logistics` (عقد import-linter 3).
    """
    if not callable(provider):
        raise TypeError("purchase line cost provider must be callable")
    if provider not in _purchase_line_cost_providers:
        _purchase_line_cost_providers.append(provider)


def purchase_line_costs(invoice):
    """أول جوابٍ غير None من المزوّدين المسجَّلين — أو None (لا مزوّد، أو لا يخصّه)."""
    for provider in tuple(_purchase_line_cost_providers):
        costs = provider(invoice)
        if costs is not None:
            return costs
    return None


def register_import_journey_enricher(enricher) -> None:
    """سجّل مُثري ملخّص رحلة الاستيراد — يسجّله `import_file` عند الإقلاع (`AppConfig.ready`)."""
    if not callable(enricher):
        raise TypeError("import journey enricher must be callable")
    if enricher not in _import_journey_enrichers:
        _import_journey_enrichers.append(enricher)


def run_import_journey_enrichers(summary, tenant) -> None:
    """شغّل المُثريات المسجَّلة على `summary` عند كل قراءة للملخّص؛ بلا مسجَّلين يبقى `summary` كما هو."""
    for enricher in tuple(_import_journey_enrichers):
        enricher(summary, tenant)


_mirror_role_providers = []
_notification_writers = []
_imei_validators = []
_scan_device_providers = []
_scan_warranty_providers = []
_scan_service_order_providers = []
_new_company_seeders = []


def register_mirror_role_provider(provider) -> None:
    """سجّل مزوّد دور المرآة — `provider(user) -> دورٌ نصّي مقصوص | None`.

    يسجّله `bridge` عند الإقلاع (`BridgeConfig.ready`)، فيقرأ `core.user_roles`
    الدور بلا استيراد `bridge`. بلا مسجَّلٍ يبقى دور التطبيق `employee`.
    """
    if not callable(provider):
        raise TypeError("mirror role provider must be callable")
    if provider not in _mirror_role_providers:
        _mirror_role_providers.append(provider)


def mirror_role_for(user):
    """أول دورٍ غير `None` من مزوّدي المرآة المسجَّلين؛ بلا مسجَّلٍ يعيد `None`."""
    for provider in tuple(_mirror_role_providers):
        role = provider(user)
        if role is not None:
            return role
    return None


def register_notification_writer(writer) -> None:
    """سجّل كاتب الإشعارات — `writer(*, tenant_id, collection, data)`.

    يسجّله `bridge` عند الإقلاع (`BridgeConfig.ready`)، فتكتب `hr.notify` عبره
    بلا استيراد `bridge`. بلا مسجَّلٍ يرفع `write_notification` `RuntimeError`.
    """
    if not callable(writer):
        raise TypeError("notification writer must be callable")
    if writer not in _notification_writers:
        _notification_writers.append(writer)


def write_notification(*, tenant_id, collection, data) -> None:
    """اكتب إشعاراً عبر أول كاتبٍ مسجَّلٍ وحده؛ بلا مسجَّلٍ يرفع `RuntimeError` (لا إسقاط صامت)."""
    if not _notification_writers:
        raise RuntimeError("No notification writer is registered")
    _notification_writers[0](
        tenant_id=tenant_id, collection=collection, data=data,
    )


def register_imei_validator(validator) -> None:
    """سجّل مدقّق IMEI — `validator(value) -> bool`.

    يسجّله `device_registry` عند الإقلاع (`DeviceRegistryConfig.ready`).
    بلا مسجَّلٍ يعيد `imei_is_valid` القيمة `False`.
    """
    if not callable(validator):
        raise TypeError("IMEI validator must be callable")
    if validator not in _imei_validators:
        _imei_validators.append(validator)


def imei_is_valid(value) -> bool:
    """يدقّق IMEI عبر أول مدقّقٍ مسجَّلٍ وحده؛ بلا مسجَّلٍ يعيد `False`."""
    for validator in tuple(_imei_validators):
        return bool(validator(value))
    return False


def register_scan_device_provider(provider) -> None:
    """سجّل مزوّد بحث الأجهزة — `provider(tenant_id, term, limit) -> list[dict]`.

    يسجّله `device_registry` عند الإقلاع (`DeviceRegistryConfig.ready`).
    بلا مسجَّلٍ يعيد `scan_devices` القائمة الفارغة `[]`.
    """
    if not callable(provider):
        raise TypeError("scan device provider must be callable")
    if provider not in _scan_device_providers:
        _scan_device_providers.append(provider)


def scan_devices(tenant_id, term, limit) -> list:
    """أجهزة الشركة المطابقة عبر أول مزوّدٍ مسجَّلٍ وحده؛ بلا مسجَّلٍ يعيد `[]`."""
    for provider in tuple(_scan_device_providers):
        return provider(tenant_id, term, limit)
    return []


def register_scan_warranty_provider(provider) -> None:
    """سجّل مزوّد تغطية الكفالة — `provider(tenant_id, term) -> dict | None`.

    يسجّله `after_sales` عند الإقلاع (`AfterSalesConfig.ready`)، ويناديه
    `core.scan` (`_warranty_for`) بعد فحص `scope["warranty"]` وصلاحية الوحدة.
    بلا مسجَّلٍ يعيد `scan_warranty` القيمة `None` (كغياب الصلاحية).
    """
    if not callable(provider):
        raise TypeError("scan warranty provider must be callable")
    if provider not in _scan_warranty_providers:
        _scan_warranty_providers.append(provider)


def scan_warranty(tenant_id, term):
    """تغطية الكفالة عبر أول مزوّدٍ مسجَّلٍ وحده؛ بلا مسجَّلٍ يعيد `None`."""
    for provider in tuple(_scan_warranty_providers):
        return provider(tenant_id, term)
    return None


def register_scan_service_order_provider(provider) -> None:
    """سجّل مزوّد سجلّ الصيانات — `provider(tenant_id, term, limit) -> list[dict]`.

    يسجّله `after_sales` عند الإقلاع (`AfterSalesConfig.ready`)، ويناديه
    `core.scan` (`_service_orders_for`) بعد فحص `scope["orders"]` وصلاحية الوحدة.
    بلا مسجَّلٍ يعيد `scan_service_orders` القائمة الفارغة `[]` (كغياب الصلاحية).
    """
    if not callable(provider):
        raise TypeError("scan service order provider must be callable")
    if provider not in _scan_service_order_providers:
        _scan_service_order_providers.append(provider)


def scan_service_orders(tenant_id, term, limit) -> list:
    """أوامر الصيانة عبر أول مزوّدٍ مسجَّلٍ وحده؛ بلا مسجَّلٍ يعيد `[]`."""
    for provider in tuple(_scan_service_order_providers):
        return provider(tenant_id, term, limit)
    return []


def register_new_company_seeder(seeder) -> None:
    """سجّل باذر الشركة الجديدة — `seeder(*, tenant, services, account_map)`.

    يسجّله `inventory` عند الإقلاع (`InventoryConfig.ready`)، ويناديه
    `run_new_company_seeders` داخل معاملة إنشاء الشركة. بلا مسجَّلٍ يرفع
    `RuntimeError` فتتراجع المعاملة كلها (لا تخطٍّ صامت).
    """
    if not callable(seeder):
        raise TypeError("new company seeder must be callable")
    if seeder not in _new_company_seeders:
        _new_company_seeders.append(seeder)


def run_new_company_seeders(*, tenant, services, account_map) -> None:
    """شغّل باذري الشركة الجديدة؛ بلا باذرٍ مسجَّل يرفع `RuntimeError`."""
    if not _new_company_seeders:
        raise RuntimeError("No new-company seeder is registered")
    for seeder in tuple(_new_company_seeders):
        seeder(tenant=tenant, services=services, account_map=account_map)


SALE_POSTED = "sale_posted"
SALE_RETURN_POSTED = "sale_return_posted"
SALE_CANCELLED = "sale_cancelled"
SALE_UNPOSTED = "sale_unposted"
SALE_RETURN_UNPOSTED = "sale_return_unposted"

_SALE_EVENTS = frozenset({
    SALE_POSTED,
    SALE_RETURN_POSTED,
    SALE_CANCELLED,
    SALE_UNPOSTED,
    SALE_RETURN_UNPOSTED,
})
_sale_event_handlers = {}


def register_sale_event_handler(event, handler) -> None:
    """سجّل معالج حدث فاتورة بيع — `handler(invoice) -> None`.

    الأحداث الخمسة وحدها تُقبل؛ حدثٌ خارجها يرفع `ValueError`. يسجّلها
    `after_sales` عند الإقلاع (`AfterSalesConfig.ready`)، ويناديها `sales` في
    موضع النداء نفسه عبر `run_sale_event`. بلا مسجَّلٍ يكون التشغيل no-op.
    """
    if event not in _SALE_EVENTS:
        raise ValueError(f"unknown sale event: {event!r}")
    if not callable(handler):
        raise TypeError("sale event handler must be callable")
    handlers = _sale_event_handlers.setdefault(event, [])
    if handler not in handlers:
        handlers.append(handler)


def run_sale_event(event, invoice) -> None:
    """شغّل معالجات حدث فاتورة البيع على `invoice` داخل معاملة النداء نفسها.

    حدثٌ خارج الخمسة يرفع `ValueError`. بلا معالجٍ مسجَّلٍ لا يفعل شيئاً،
    واستثناء المعالج ينتشر كما هو فلا يُبتلع فشلٌ يُبقي الترحيل نصف منفَّذ.
    """
    if event not in _SALE_EVENTS:
        raise ValueError(f"unknown sale event: {event!r}")
    for handler in tuple(_sale_event_handlers.get(event, ())):
        handler(invoice)
