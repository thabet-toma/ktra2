/**
 * T-PERM (المرحلة 2، البند 1): خريطة **واحدة** «شاشة ← صلاحية».
 *
 * يستهلكها موضعان لا ثالث لهما: الشريط الجانبي (إخفاء الروابط) وموجّه `App.tsx`
 * (منع الدخول المباشر بالرابط). لولا التوحيد لظهر رابطٌ يقود إلى لوحة التحكم —
 * قائمة تَعِد بما لا تُنجزه.
 *
 * الشاشة غير المذكورة هنا مفتوحة للجميع (صالة الصور، من نحن، مهامي…).
 * مفاتيح الصلاحيات مطابقة لكتالوج `core/access.py`.
 */
export const VIEW_PERMISSIONS: Record<string, string> = {
  // المبيعات
  "sales-invoices": "sales.invoice.view",
  "sales-quotations": "sales.quotation.manage",
  "sales-orders": "sales.quotation.manage",
  "credit-debit-notes": "accounting.journal.view",
  "sales-return": "sales.invoice.view",
  "sales-delivery-notes": "sales.invoice.view",
  "invoice-profits": "inventory.cost.view",
  "reserved-stock": "sales.quotation.manage",
  "sales-settings": "sales.settings.manage",
  "sales-classic": "sales.invoice.view",
  // العملاء
  "sales-customers": "sales.customer.view",
  "sales-customer-payments": "sales.payment.create",
  "partner-profile": "sales.customer.view",
  // المشتريات
  "purchase-invoices": "purchase.invoice.view",
  "price-offers": "purchase.invoice.view",
  "purchase-return": "purchase.invoice.view",
  "purchase-receipts": "purchase.invoice.view",
  "goods-returns": "purchase.invoice.view",
  "supplier-payments": "purchase.payment.create",
  "purchase-settings": "purchase.settings.manage",
  "supplier-management": "purchase.supplier.view",
  // الاستيراد (يبقى مشروطاً أيضاً بتفعيل الوحدة للشركة)
  "import-offers": "import.deal.manage",
  "international-invoices": "import.deal.manage",
  "deals-management": "import.deal.manage",
  "old-invoices": "import.deal.manage",
  "import-flow": "import.deal.manage",
  // THA-114: شرح مستندات ملف الاستيراد — مشروط أيضاً بترخيص الوحدة أدناه.
  "import-file-guide": "importfile.file.view",
  "shipments-management": "import.shipment.manage",
  "shipment-management": "import.shipment.manage",
  shipments: "import.shipment.manage",
  "local-shipping": "import.shipment.manage",
  "customs-clearance": "import.shipment.manage",
  clearance: "import.shipment.manage",
  // المخزون
  "stock-levels": "inventory.item.view",
  "items-management": "inventory.item.view",
  "items-categories": "inventory.item.manage",
  "stock-movements": "inventory.item.view",
  "product-profile": "inventory.item.view",
  "product-group": "inventory.item.view",
  "product-cost": "inventory.cost.view",
  warehouses: "inventory.item.manage",
  "warehouse-transfer": "inventory.doc.post",
  stocktake: "inventory.doc.post",
  // المالية والمحاسبة
  "cash-boxes": "finance.cashbox.manage",
  "accounting-coa": "accounting.account.manage",
  "accounting-journals": "accounting.journal.view",
  "accounting-journal-entry": "accounting.journal.create",
  "accounting-cheques": "accounting.journal.view",
  "accounting-banks": "accounting.account.manage",
  "accounting-bank-reconciliation": "accounting.journal.view",
  "accounting-general-ledger": "accounting.journal.view",
  "accounting-exchange-rates": "accounting.journal.view",
  "property-rental": "accounting.journal.view",
  "accounting-trial-balance": "accounting.report.view",
  "accounting-vat-report": "accounting.report.view",
  "accounting-vat-statements": "accounting.report.view",
  "accounting-landed-cost": "accounting.report.view",
  "accounting-balance-sheet": "accounting.report.view",
  "accounting-income-statement": "accounting.report.view",
  // T-REPORTS: فهرس التقارير مفتوح — الخادم يصفّي كل تقرير بصلاحيته الخاصة
  // (`/api/reports/`)، فحصْره بصلاحية محاسبية واحدة كان يحجب تقارير المبيعات
  // والمخزون عن أصحابها. «تقارير الفريق» القديمة تبقى إدارية.
  "team-time-report": "hr.employees.manage",
  "accounting-fiscal-periods": "accounting.period.manage",
  "accounting-year-end-close": "accounting.period.manage",
  // الأرصدة الافتتاحية: إدخالٌ يُنتج قيداً — الترحيل وإلغاؤه محروسان خادمياً
  // بصلاحيتَيهما، وهذا مفتاح رؤية الشاشة لا إذن الترحيل.
  "accounting-opening-balances": "accounting.journal.create",
  // issue #56 — سند مصروف: مستندٌ عامٌّ لكل شركة بلا مورّدٍ إلزامي.
  "accounting-expense-vouchers": "finance.expense.create",
  "accounting-revenue-vouchers": "finance.revenue.create",
  // issue #85 — الترميز الدفعي: صفوفه سندا إيراد ومصروف معاً، والخادم يفحص
  // صلاحية كلٍّ منهما لكل صفٍّ على حدة (`VoucherBatchSaveView`) — هذا مفتاح
  // رؤية الشاشة وحده لا إذن كل سطرٍ فيها.
  "document-coding": "finance.expense.create",
  // شؤون الموظفين والإدارة
  users: "hr.employees.manage",
  "employee-notes": "hr.employees.manage",
  attendance: "hr.attendance.view",
  payroll: "hr.payroll.view",
  "points-management": "hr.points.manage",
  "task-management": "hr.tasks.manage",
  "activity-log": "admin.activity.view",
  permissions: "admin.permissions.manage",
  // ST-3: «متجري» — فتح المتجر العام واختيار رابطه وتحديد ما يُنشر فيه.
  "store-settings": "store.manage",
  // THA-166 م٣: شجرة فئات المتجر — نفس مفتاح إدارة المتجر، شاشةٌ مستقلّة.
  "store-categories": "store.manage",
  "company-accountant-engagements": "admin.members.manage",
  // THA-45: وحدة الأجهزة الحساسة — مشروطة أيضاً بترخيص الوحدة أدناه.
  "sensitive-devices": "devices.registry.view",
  // THA-24: بطاقات الكفالة — وحدة «خدمة ما بعد البيع» المرخّصة.
  "after-sales": "aftersales.warranty.view",
  // THA-24 م4: أوامر الصيانة — نفس الوحدة، ومفتاح صلاحيتها مستقل: من يرى
  // الكفالات لا يرى بالضرورة ملفات الصيانة (مفاتيح الخادم السبعة منفصلة).
  "service-orders": "aftersales.order.view",
  // T-HR: الهيكل التنظيمي — وحدة «الموارد البشرية» المرخّصة. القراءة لمن يرى
  // شاشة الحضور، والتحرير خلف `hr.org.manage` داخل الشاشة نفسها.
  "hr-org": "hr.attendance.view",
  "hr-attendance": "hr.attendance.view",
  // شاشة الموظف بنفسه — أوسع مفاتيح الوحدة لأن كل من يعمل يبصم.
  "hr-check-in": "ess.self",
  // الطلبات: يراها كل موظف (طلباته هو) — الفلترة خادمية.
  "hr-requests": "ess.self",
  "hr-contracts": "hr.contracts.view",
  // متابعة الموظفين (employee_ops) — مهامّي ونقاطي للجميع، والمدير يدير الكل.
  "employee-ops-daily": "employee_ops.self",
  "employee-ops-tasks": "employee_ops.self",
  "employee-ops-people": "employee_ops.manage",
  "employee-ops-points": "employee_ops.self",
  // التوظيفُ إدارةٌ خالصة: وظائفُ الشركة وبياناتُ أشخاصٍ خارجها.
  "employee-ops-hiring": "employee_ops.manage",
  // «الرئيسية» تختار بين اللوحة التجارية والشخصية — لا تُدرَج هنا كي لا تُحجب
  // الشاشة كلياً؛ الاختيار يتم بدور manager الفعلي في App.tsx.
};

/**
 * T-EXTACCT: شاشات الوحدات المرخّصة لكل شركة. الشاشة هنا لا تُعرض ولا تُوجَّه
 * إليها ما لم تكن وحدتها مرخّصة — والحارس يسبق `import()` فلا يُنزَّل chunkها
 * أصلاً للشركة غير المرخّصة.
 *
 * ملاحظة مقصودة: شاشات المحاسب نفسه ليست هنا — فهي في قشرة المكتب المستقلة،
 * ويبلغها المحاسب بلا أي عضوية في شركة تجارية.
 */
export const VIEW_MODULES: Record<string, string> = {
  // شاشة واحدة فقط داخل النظام التجاري: «واجهة المحاسب القانوني». بقية شاشات
  // المحاسب تعيش في قشرة المكتب المستقلة ولا تخصّ الشركة التجارية أصلاً.
  "company-accountant-engagements": "accountant_portal",
  // THA-45: سجل الأجهزة الحساسة. الخادم يرد 404 لا 403 على شركةٍ غير مرخّصة،
  // وهذا المدخل يمنع حتى تنزيل chunk الشاشة عندها.
  "sensitive-devices": "sensitive_devices",
  // THA-24: خدمة ما بعد البيع — نفس العقد: 404 خادمياً، وبلا العَلَم لا يُطلب chunk.
  "after-sales": "after_sales",
  "service-orders": "after_sales",
  // THA-114: ملف الاستيراد — نفس العقد: 404 خادمياً (`import_file/views.py`)،
  // وبلا العَلَم لا يُطلب chunk الشاشة. لوحة الملف داخل الصفقة محروسة بالعَلَم
  // نفسه في `DealForm.tsx` — تبويب لا يُبنى أصلاً بلا ترخيص.
  "import-file-guide": "import_file",
  // T-HR: الموارد البشرية — نفس العقد: 404 خادمياً (`hr/suite.py`)، وبلا العَلَم
  // لا يُطلب chunk الشاشة أصلاً.
  "hr-org": "hr_suite",
  "hr-attendance": "hr_suite",
  "hr-check-in": "hr_suite",
  "hr-requests": "hr_suite",
  "hr-contracts": "hr_suite",
  // متابعة الموظفين: المهام والنقاط والتوظيف — وحدة مرخّصة (employee_ops).
  // وبلا ترخيص لا يُطلب chunk الشاشة أصلاً (نفس عقد after_sales وsensitive_devices).
  "employee-ops-daily": "employee_ops",
  "employee-ops-tasks": "employee_ops",
  "employee-ops-people": "employee_ops",
  "employee-ops-points": "employee_ops",
  "employee-ops-hiring": "employee_ops",
  // ISSUE #271 — مكتب المحاسبة: نفس عقد employee_ops (404 خادمياً من
  // `require_module`)، وبلا ترخيص لا يُطلب chunk الشاشة.
  // #289: لوحةُ صاحب المكتب — ترخيصُ الوحدة وحده؛ **الدورُ** (مالك) يحرسها في
  // الخادم والموجّه، فلا مفتاحَ صلاحيةٍ لها كي لا يظهر رابطٌ يعده الخادمُ بـ403.
  "office-dashboard": "accounting_office",
  "office-today": "accounting_office",
  "office-ready-to-send": "accounting_office",
  "office-fee-drafts": "accounting_office",
  "office-clients": "accounting_office",
  "office-calendar": "accounting_office",
  "office-settings": "accounting_office",
};

/**
 * ISSUE #51 — القناع الحيّ: شاشات يخفيها قالب الشركة كاملاً (طرحي — بلا زرّ
 * «أظهر المتقدّم»). سِجلٌّ **مستقل** عن `core/modules.py` (`MODULES`): ذاك
 * إضافي (وحدة تُشترى فتظهر)، وهذا طرحي (شاشة جوهرية تختفي). لا تكتب
 * `template === 'accounting_office'` في أي شاشة — أضِف مفتاحاً هنا فقط.
 *
 * موضعا الاستهلاك الوحيدان: `App.tsx` (الدخول المباشر بالرابط) و`Sidebar.tsx`
 * (الروابط). الخادم هو الحارس الفعلي (`core.permissions.TemplateSurfacePermission`
 * يردّ 404 على مسارات API الموازية) — هذا تجميلٌ يمنع نداءً سيُرفض أصلاً.
 */
// #291: مفتاحا `accounting_firm` و`client_book` حُذفا من الواجهة مع طبقة المكتب
// القديمة — ويبقيان في `tenants/company_templates.py` و`core/shell_manifest.py`
// لهذه الموجة (تذكرةٌ منفصلة تحذفهما بعد تحويل آخر مكتب). أيّ قالبٍ بلا مخزون
// فعلي لا يحتاج شاشات حركة البضاعة هذه.
const GOODS_MOVEMENT_HIDDEN_VIEWS = [
  // المخزون والمستودعات والجرد وحركاته
  'stock-levels', 'items-management', 'items-categories', 'stock-movements',
  'product-profile', 'product-group', 'product-cost', 'warehouses',
  'warehouse-transfer', 'stocktake',
  // الاستيراد واللوجستيات
  'import-offers', 'international-invoices', 'deals-management', 'old-invoices',
  'import-flow', 'import-file-guide', 'shipments-management', 'shipment-management',
  'shipments', 'local-shipping', 'customs-clearance', 'clearance',
  // المشتريات — تعيش في app اللوجستيات وتتّكئ على حسابات المخزون وتكلفة
  // البضاعة التي تُسقطها بذرة المكتب. **`supplier-payments` مستثنى عمداً**:
  // سند الصرف يبقى (التذكرة تُبقيه صراحةً) ولو كان مساره تحت اللوجستيات.
  'purchase-invoices', 'price-offers', 'purchase-return', 'purchase-receipts',
  'goods-returns',
  'purchase-settings',
  // شاشات بضاعةٍ تعيش داخل مجموعة **المبيعات** فبقيت ظاهرةً لمكتبٍ بلا مخزون:
  // الإرسالية تسلّم بضاعة، وأرباح الفواتير تُشتقّ من تكلفة البضاعة المباعة،
  // وتقرير المحجوزات حجزُ مخزون. فاتورة الأتعاب لا تمرّ بأيٍّ منها.
  'sales-delivery-notes', 'invoice-profits', 'reserved-stock',
  // المتجر
  'store-settings', 'store-categories',
  // ما بعد البيع
  'after-sales', 'service-orders',
  // الأجهزة الحساسة
  'sensitive-devices',
] as const;

export const TEMPLATE_HIDDEN_VIEWS: Record<string, readonly string[]> = {
  // ISSUE #271 — موديول مكتب المحاسبة: مرآةُ
  // `tenants/company_templates.py` (`_GOODS_MOVEMENT_HIDDEN_PATHS`).
  accounting_office: GOODS_MOVEMENT_HIDDEN_VIEWS,
};

/** أيخفي قالب هذه الشركة هذه الشاشة؟ غياب القالب أو مفتاحه = general (بلا إخفاء). */
export const templateHidesView = (
  view: string,
  templateKey?: string | null,
): boolean => (TEMPLATE_HIDDEN_VIEWS[templateKey ?? ''] ?? []).includes(view);

/** صلاحية الشاشة إن وُجدت، وإلا undefined (شاشة مفتوحة). */
export const permForView = (view: string): string | undefined =>
  VIEW_PERMISSIONS[view];

/** وحدة الشاشة إن كانت شاشة وحدة مرخّصة. */
export const moduleForView = (view: string): string | undefined =>
  VIEW_MODULES[view];

/**
 * يفشل **مغلقاً**: ما لم تصل أعلام الوحدات بقيمة `true` صريحة تُعدّ الوحدة
 * مطفأة. عكس `can()` — فهذه ترخيص لا تجميل.
 */
export const moduleAllowsView = (
  view: string,
  modules?: Record<string, boolean> | null,
): boolean => {
  const key = VIEW_MODULES[view];
  return !key || modules?.[key] === true;
};

/** أين يظهر بند «الأجهزة الحساسة» في الشريط الجانبي. */
export type DevicesNavPlacement = "hidden" | "standalone" | "after-sales";

/**
 * THA-24: بندٌ واحد للأجهزة الحساسة لا اثنان.
 *
 * المالك يعدّ سجل الأجهزة الحساسة إجراءً ضمن نظام ما بعد البيع، فحين تُرخَّص
 * الوحدتان معاً ينتقل البند تحت قسم «خدمة ما بعد البيع»؛ وحين تُرخَّص وحدة
 * الأجهزة وحدها يبقى حيث هو اليوم — عقد THA-45 يقول إنها تُطفأ وتُشغَّل
 * باستقلال، فلا يختفي بندها لغياب وحدةٍ أخرى.
 *
 * القرار هنا لا داخل JSX: `tsc` لا يفحص خصائص JSX في هذا المستودع، فقاعدةٌ
 * مدفونة في الشرط لا يحرسها شيء.
 */
export const devicesNavPlacement = (
  modules?: Record<string, boolean> | null,
): DevicesNavPlacement => {
  if (!moduleAllowsView("sensitive-devices", modules)) return "hidden";
  return moduleAllowsView("after-sales", modules) ? "after-sales" : "standalone";
};

export type InvoicePermissionScope = "sales" | "purchase";

/**
 * سياسة واحدة لأزرار الفاتورة المركّبة:
 * - الجديدة تُحفَظ بصلاحية الإنشاء.
 * - القائمة تُحفَظ بصلاحية التعديل.
 * - «حفظ وترحيل» يحتاج صلاحية الحفظ المناسبة + الترحيل.
 */
export const invoiceActionPermissions = (
  scope: InvoicePermissionScope,
  isNew: boolean,
  can: (key: string) => boolean,
): { canSave: boolean; canPost: boolean; canSaveAndPost: boolean } => {
  const canSave = can(`${scope}.invoice.${isNew ? "create" : "edit"}`);
  const canPost = can(`${scope}.invoice.post`);
  return { canSave, canPost, canSaveAndPost: canSave && canPost };
};

/**
 * PRET-M6c: زرّ «مرتجع فاتورة» على الفاتورة نفسها.
 *
 * يظهر لفاتورةٍ محفوظةٍ **مرحّلة** ليست هي نفسها مرتجعاً، ولمن يملك
 * `purchase.invoice.create` — وهي صلاحية `create_return` في الخادم
 * (`logistics/views/invoices.py`، `@requires_perm('purchase.invoice.create')`).
 * الدولية مشمولة: الفاتورة المؤهَّلة مرتجعُ فاتورةٍ ماليّ، وغير المؤهَّلة يقرّر
 * الخادم مسارها القديم عند الإنشاء.
 */
export const canCreateInvoiceReturn = (
  doc: { id?: string | number | null; isPosted?: boolean; isReturn?: boolean },
  can: (key: string) => boolean,
): boolean => {
  const id = Number(doc.id);
  return Number.isFinite(id) && id > 0
    && Boolean(doc.isPosted)
    && !doc.isReturn
    && can("purchase.invoice.create");
};

/**
 * PRET-M6e2 — أفعال مرتجع الإرسالية المرئية في رأس العرض.
 *
 * الشرط كله هنا (الحالة + صلاحية الفعل) فلا تُكرَّر في الشاشة:
 * - الترحيل والحذف للمسودة وحدها (post / create).
 * - الإلغاء للمرحّل اليدوي وحده (void) — الآلي يُلغى من مستنده الأصلي.
 * - المشاركة لكل حالة غير ملغاة (purchase.document.share).
 */
export const goodsReturnActions = (
  doc: { status?: string | null; autoCreatedBy?: unknown },
  can: (key: string) => boolean,
): { canPost: boolean; canDelete: boolean; canVoid: boolean; canShare: boolean } => {
  const status = doc.status ?? "";
  const isAuto = doc.autoCreatedBy != null;
  return {
    canPost: status === "draft" && can("purchase.goods_return.post"),
    canDelete: status === "draft" && can("purchase.goods_return.create"),
    canVoid:
      status === "posted" && !isAuto && can("purchase.goods_return.void"),
    canShare: status !== "void" && can("purchase.document.share"),
  };
};

/**
 * T-PERMBOX: تحويل نقرة **خانة اختيار** واحدة إلى تجاوز فردي للعضو.
 *
 * الخانة تعرض الحالة الفعلية (مؤشَّرة = ممنوحة)، والمخزون ثلاثيّ: منح، منع، أو
 * لا شيء (يتبع الدور). فإن ساوى المطلوبُ ما يعطيه الدور أصلاً نُرجع `null`
 * فيُحذف التجاوز — فلا نُخزّن صفّاً يساوي الافتراضي (نفس قاعدة تبويب الأدوار).
 */
export const memberOverrideForCheckbox = (
  roleAllowed: boolean,
  nextChecked: boolean,
): boolean | null => (nextChecked === roleAllowed ? null : nextChecked);
