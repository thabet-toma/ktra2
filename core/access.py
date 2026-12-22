"""T-PERM — محرّك الصلاحيات: مصدر حقيقة واحد للمن-يقدر-يفعل-ماذا.

قبل هذه الطبقة كان الإنفاذ مبعثراً: «مستعرض قراءة فقط» (core.permissions) +
فحوص `user_is_admin` متفرّقة + صلاحية الاستيراد (core.import_access) + شروط
`role === 'manager'` في الواجهة. لا مكان واحد يجيب: «مَن يتراجع عن الترحيل؟»

النموذج (كما في الأنظمة الاحترافية):
    كتالوج صلاحيات مُسمّاة  →  مصفوفة افتراضية لكل دور  →  تجاوزات لكل شركة

- `PERMISSIONS`: الكتالوج (مفتاح + تسمية عربية + مجموعة) — تغذّي شاشة الصلاحيات.
- `ROLE_DEFAULTS`: ما يملكه كل دور افتراضياً («*» = كل شيء، للمدير).
- `tenants.RolePermission`: تجاوز لكل (شركة، دور، مفتاح) — منح أو منع صريح،
  يُحرّره مدير الشركة من الشاشة. المدير لا يُجرَّد من صلاحياته بتجاوز (لئلا
  يقفل نفسه خارج نظامه).

الإنفاذ على **الخادم** عبر `require_perm` / `@requires_perm`؛ أعلام الواجهة
(`/api/permissions/me`) للعرض فقط — إخفاء زر لا يحمي endpoint.
"""
from __future__ import annotations

import logging
from functools import wraps

from rest_framework.exceptions import PermissionDenied

logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────────────────────
# الكتالوج — كل صلاحية تُذكر مرة واحدة هنا، والواجهة تقرأها كما هي.
# ──────────────────────────────────────────────────────────────────────────
GROUP_SALES = "المبيعات"
GROUP_PURCHASE = "المشتريات"
GROUP_INVENTORY = "المخزون"
GROUP_ACCOUNTING = "المحاسبة"
GROUP_IMPORT = "الاستيراد"
GROUP_HR = "شؤون الموظفين"
GROUP_ADMIN = "الإدارة والإعدادات"
GROUP_TAX = "الضريبة والمراجعة"
GROUP_DEVICES = "الأجهزة الحساسة"
GROUP_AFTERSALES = "خدمة ما بعد البيع"
GROUP_EMPLOYEE_OPS = "متابعة الموظفين"
GROUP_OFFICE = "مكتب المحاسبة"

# ── مفاتيح مكتب المحاسبة (#272) ─────────────────────────────────────────────
#
# تُذكر مرّةً واحدةً هنا وتُقرأ في الكتالوج ومصفوفة الأدوار وفي
# `accounting_office/services/foundation.py` (مصدر الرؤية والمبالغ) — فلا مفتاحَ حرفيٌّ
# ثانٍ يفترق عن هذا عند أوّل تعديل.
#: يضيف ويعدّل الزبائن وبطاقاتهم وجهاتهم وتخصيصاتهم.
OFFICE_CLIENTS_WRITE_KEY = "office.clients.write"
#: «يرى زبائن غيره» — تجاوزُ عضوٍ عليه يفتح كلَّ زبائن المكتب له.
OFFICE_CLIENTS_ALL_KEY = "office.clients.all"
#: «يرى المبالغ» — بدونها كلُّ مبلغٍ في الردّ `null`، وكتابتُه 403.
OFFICE_AMOUNTS_VIEW_KEY = "office.amounts.view"
#: إسنادُ الزبون وتحويله لموظّفٍ آخر.
OFFICE_CLIENTS_ASSIGN_KEY = "office.clients.assign"
#: إعداداتُ المكتب (كتابةً).
OFFICE_SETTINGS_MANAGE_KEY = "office.settings.manage"

OFFICE_PERMISSION_KEYS = frozenset({
    OFFICE_CLIENTS_WRITE_KEY,
    OFFICE_CLIENTS_ALL_KEY,
    OFFICE_AMOUNTS_VIEW_KEY,
    OFFICE_CLIENTS_ASSIGN_KEY,
    OFFICE_SETTINGS_MANAGE_KEY,
})

PERMISSIONS: list[dict] = [
    # المبيعات
    {"key": "sales.invoice.view", "label": "عرض فواتير البيع", "group": GROUP_SALES},
    {"key": "sales.invoice.create", "label": "إنشاء فاتورة بيع", "group": GROUP_SALES},
    {"key": "sales.invoice.edit", "label": "تعديل فاتورة بيع", "group": GROUP_SALES},
    {"key": "sales.invoice.delete", "label": "حذف فاتورة بيع", "group": GROUP_SALES},
    {"key": "sales.invoice.post", "label": "ترحيل فاتورة بيع", "group": GROUP_SALES},
    {"key": "sales.invoice.unpost", "label": "التراجع عن ترحيل فاتورة بيع", "group": GROUP_SALES},
    {"key": "sales.payment.create", "label": "إنشاء سند قبض", "group": GROUP_SALES},
    {"key": "sales.payment.post", "label": "ترحيل سند قبض", "group": GROUP_SALES},
    {"key": "sales.payment.unpost", "label": "التراجع عن ترحيل سند قبض", "group": GROUP_SALES},
    {"key": "sales.quotation.manage", "label": "عروض الأسعار والطلبيات", "group": GROUP_SALES},
    {"key": "sales.customer.view", "label": "عرض العملاء", "group": GROUP_SALES},
    {"key": "sales.customer.manage", "label": "إدارة العملاء", "group": GROUP_SALES},
    {"key": "sales.settings.manage", "label": "إعدادات المبيعات", "group": GROUP_SALES},
    {"key": "sales.document.share", "label": "مشاركة المستندات برابط عام", "group": GROUP_SALES},
    # المشتريات
    {"key": "purchase.invoice.view", "label": "عرض فواتير الشراء", "group": GROUP_PURCHASE},
    {"key": "purchase.invoice.create", "label": "إنشاء فاتورة شراء", "group": GROUP_PURCHASE},
    {"key": "purchase.invoice.edit", "label": "تعديل فاتورة شراء", "group": GROUP_PURCHASE},
    {"key": "purchase.invoice.delete", "label": "حذف فاتورة شراء", "group": GROUP_PURCHASE},
    {"key": "purchase.invoice.post", "label": "ترحيل فاتورة شراء", "group": GROUP_PURCHASE},
    {"key": "purchase.invoice.unpost", "label": "التراجع عن ترحيل فاتورة شراء", "group": GROUP_PURCHASE},
    {"key": "purchase.goods_return.create", "label": "إنشاء مرتجع إرسالية", "group": GROUP_PURCHASE},
    {"key": "purchase.goods_return.post", "label": "ترحيل مرتجع إرسالية", "group": GROUP_PURCHASE},
    {"key": "purchase.goods_return.void", "label": "إلغاء مرتجع إرسالية", "group": GROUP_PURCHASE},
    {"key": "purchase.payment.create", "label": "إنشاء سند صرف", "group": GROUP_PURCHASE},
    {"key": "purchase.payment.post", "label": "ترحيل سند صرف", "group": GROUP_PURCHASE},
    {"key": "purchase.payment.unpost", "label": "التراجع عن ترحيل سند صرف", "group": GROUP_PURCHASE},
    {"key": "purchase.supplier.view", "label": "عرض الموردين", "group": GROUP_PURCHASE},
    {"key": "purchase.supplier.manage", "label": "إدارة الموردين", "group": GROUP_PURCHASE},
    {"key": "purchase.settings.manage", "label": "إعدادات المشتريات", "group": GROUP_PURCHASE},
    # مرآة `sales.document.share` على جانب الشراء. مفتاحان لا واحد لأن الجمهور
    # مختلف: من يشارك فاتورة بيعٍ يرسلها إلى زبون، ومن يشارك أمرَ شراءٍ أو صفقةً
    # يرسلها إلى مورّد — وموظف المبيعات لا شأن له بالثانية ولا العكس.
    {"key": "purchase.document.share", "label": "مشاركة مستندات الشراء برابط عام", "group": GROUP_PURCHASE},
    # المخزون
    {"key": "inventory.item.view", "label": "عرض المنتجات والمخزون", "group": GROUP_INVENTORY},
    {"key": "inventory.item.manage", "label": "إدارة المنتجات والفئات", "group": GROUP_INVENTORY},
    {"key": "inventory.cost.view", "label": "عرض التكاليف وهوامش الربح", "group": GROUP_INVENTORY},
    {"key": "inventory.doc.post", "label": "ترحيل مستندات المخزون (تحويل/جرد/تسوية)", "group": GROUP_INVENTORY},
    {"key": "inventory.doc.unpost", "label": "التراجع عن ترحيل مستندات المخزون", "group": GROUP_INVENTORY},
    # المحاسبة
    {"key": "accounting.journal.view", "label": "عرض القيود والتقارير المحاسبية", "group": GROUP_ACCOUNTING},
    {"key": "accounting.journal.create", "label": "إنشاء قيد يدوي", "group": GROUP_ACCOUNTING},
    {"key": "accounting.journal.post", "label": "ترحيل قيد", "group": GROUP_ACCOUNTING},
    {"key": "accounting.journal.unpost", "label": "التراجع عن ترحيل قيد", "group": GROUP_ACCOUNTING},
    {"key": "accounting.account.manage", "label": "إدارة شجرة الحسابات", "group": GROUP_ACCOUNTING},
    {"key": "accounting.period.manage", "label": "الفترات المالية والإغلاق السنوي", "group": GROUP_ACCOUNTING},
    {"key": "accounting.report.view", "label": "التقارير المالية", "group": GROUP_ACCOUNTING},
    {"key": "finance.cashbox.manage", "label": "صناديق الكاش (تمويل/تحويل/إيداع)", "group": GROUP_ACCOUNTING},
    # T-CASHBOX M6: العمليات اليومية على الخزينة تنفصل عن إدارتها — نمط دفترة
    # الذي يمنح الإيداع والسحب لكل موظف على حدة. `manage` يبقى للإنشاء
    # والتعديل وتعيين الافتراضي.
    {"key": "finance.cashbox.deposit", "label": "إيداع نقد في صندوق", "group": GROUP_ACCOUNTING},
    {"key": "finance.cashbox.withdraw", "label": "سحب نقد من صندوق", "group": GROUP_ACCOUNTING},
    {"key": "finance.cashbox.transfer", "label": "تحويل بين الخزائن", "group": GROUP_ACCOUNTING},
    {"key": "finance.cashbox.count", "label": "جرد الصندوق وترحيل فرقه", "group": GROUP_ACCOUNTING},
    # issue #56 — سند مصروف: مستند مصاريف عام لكل الشركات، بلا مورّدٍ إلزامي.
    {"key": "finance.expense.create", "label": "تسجيل سند مصروف وترحيله", "group": GROUP_ACCOUNTING},
    {"key": "finance.expense.unpost", "label": "التراجع عن ترحيل سند مصروف", "group": GROUP_ACCOUNTING},
    # issue #80 — سند إيراد: مرآة سند المصروف بعكس الاتجاه، بلا فاتورة بيع.
    {"key": "finance.revenue.create", "label": "تسجيل سند إيراد وترحيله", "group": GROUP_ACCOUNTING},
    {"key": "finance.revenue.unpost", "label": "التراجع عن ترحيل سند إيراد", "group": GROUP_ACCOUNTING},
    # issue #84 — قواعد ترميز (شركة، طرف) ← حساب: تُكتب من الحفظ الدفعي، وتُعدَّل
    # وتُحذف من هنا وحدها.
    {"key": "finance.coding_rule.manage", "label": "تعديل قواعد ترميز الأطراف وحذفها", "group": GROUP_ACCOUNTING},
    # الاستيراد (يبقى مشروطاً بتفعيل الوحدة للشركة — core.import_access)
    {"key": "import.deal.manage", "label": "إدارة صفقات الاستيراد", "group": GROUP_IMPORT},
    {"key": "import.shipment.manage", "label": "إدارة الشحنات والتخليص", "group": GROUP_IMPORT},
    {"key": "import.doc.unpost", "label": "التراجع عن ترحيل مستندات الاستيراد", "group": GROUP_IMPORT},
    # B-3: لا مفتاحَ قراءةٍ للاستيراد قبله — كانت طلبياتُ مورّدي الاستيراد وعروضُهم
    # تُقرأ لكل عضو. النطاقُ المحلّي يبقى على `purchase.invoice.view`.
    {"key": "import.procurement.view", "label": "عرض طلبيات الاستيراد وعروض مورّديه", "group": GROUP_IMPORT},
    # شؤون الموظفين (تقود قائمة «إدارة الموظفين» في الشريط الجانبي)
    {"key": "hr.employees.manage", "label": "قائمة المستخدمين وملاحظات الموظفين", "group": GROUP_HR},
    {"key": "hr.attendance.view", "label": "شاشة الحضور والغياب", "group": GROUP_HR},
    {"key": "hr.points.manage", "label": "إدارة النقاط", "group": GROUP_HR},
    {"key": "hr.tasks.manage", "label": "إدارة المهام (لا مهامي)", "group": GROUP_HR},
    # الرواتب — قراءة، وإدارة (موظفون/ساعات/غيابات/كشوف)، وترحيل وصرف.
    {"key": "hr.payroll.view", "label": "عرض الرواتب وكشوفها", "group": GROUP_HR},
    {"key": "hr.payroll.manage", "label": "إدارة الموظفين والساعات وكشوف الرواتب", "group": GROUP_HR},
    {"key": "hr.payroll.post", "label": "ترحيل كشوف الرواتب وصرفها", "group": GROUP_HR},
    # وحدة الموارد البشرية الموسّعة — لا تظهر إلا للشركات المرخّصة لـ`hr_suite`.
    {"key": "hr.org.manage", "label": "الهيكل التنظيمي — الأقسام والمسميات", "group": GROUP_HR, "module": "hr_suite"},
    {"key": "hr.shifts.manage", "label": "الورديات وجداول المناوبات", "group": GROUP_HR, "module": "hr_suite"},
    {"key": "hr.attendance.manage", "label": "تعديل سجلات الحضور والانصراف", "group": GROUP_HR, "module": "hr_suite"},
    {"key": "hr.leave.manage", "label": "أنواع الإجازات والعطلات الرسمية", "group": GROUP_HR, "module": "hr_suite"},
    {"key": "hr.requests.view", "label": "عرض طلبات الموظفين وسلفهم", "group": GROUP_HR, "module": "hr_suite"},
    {"key": "hr.requests.approve", "label": "الموافقة على طلبات الموظفين", "group": GROUP_HR, "module": "hr_suite"},
    {"key": "hr.contracts.view", "label": "عرض عقود الموظفين", "group": GROUP_HR, "module": "hr_suite"},
    {"key": "hr.contracts.manage", "label": "إنشاء العقود وتفعيلها وإنهاؤها", "group": GROUP_HR, "module": "hr_suite"},
    {"key": "ess.self", "label": "الخدمة الذاتية — تسجيل حضوري وطلباتي", "group": GROUP_HR, "module": "hr_suite"},
    # الإدارة
    {"key": "admin.members.manage", "label": "إدارة أعضاء الشركة وأدوارهم", "group": GROUP_ADMIN},
    {"key": "admin.permissions.manage", "label": "إدارة الصلاحيات", "group": GROUP_ADMIN},
    {"key": "admin.settings.manage", "label": "إعدادات الشركة العامة", "group": GROUP_ADMIN},
    {"key": "admin.activity.view", "label": "سجل نشاط المستخدمين", "group": GROUP_ADMIN},
    # ST-3: المتجر العام — فتحه وإقفاله واختيار رابطه وتحديد ما يُعرض فيه.
    # مفتاح مستقل عن «إعدادات الشركة العامة» عمداً: مَن يضبط العنوان والشعار لا
    # يفتح بذلك واجهةً تعرض أسعار الشركة لكل زائر بلا جلسة. المدير يملكه ضمناً
    # («*») ويمنحه لمن يدير المتجر من شاشة الصلاحيات القائمة.
    {"key": "store.manage", "label": "إدارة المتجر العام", "group": GROUP_ADMIN},
    # مواصفة #166 م٥: شقّ صلاحيّة التسعير عن `store.manage`. `store.manage`
    # يحكم المحتوى (المنتجات والفئات والماركات والصور والمجموعات ومظهرها)،
    # وهذا المفتاح وحده يحكم المال: `price`/`sale_price` على `StoreProduct`،
    # و`discount_percent`/`starts_at`/`ends_at` على `StoreCollection`. قبل
    # الفصل كان رافع الصورة يملك سلطة خصم ٥٠٪ بلا أي حارسٍ يقيسها — الخريطةُ
    # نفسها (كتالوجٌ مستقلّ بسعرٍ حقيقيّ منذ م٢) هي ما خلق تلك السلطة.
    {"key": "store.pricing", "label": "التسعير في المتجر العام (الأسعار والخصومات)", "group": GROUP_ADMIN},
    # بوابة المحاسب القانوني — لا تظهر إلا للشركات المرخّصة للوحدة.
    {"key": "tax.period.view", "label": "عرض فترات المراجعة الضريبية", "group": GROUP_TAX, "module": "accountant_portal"},
    {"key": "tax.period.prepare", "label": "تجهيز الفترة وتشغيل قائمة الجاهزية", "group": GROUP_TAX, "module": "accountant_portal"},
    {"key": "tax.period.approve", "label": "اعتماد الفترة الضريبية", "group": GROUP_TAX, "module": "accountant_portal"},
    {"key": "tax.period.reopen", "label": "إعادة فتح فترة معتمدة", "group": GROUP_TAX, "module": "accountant_portal"},
    {"key": "tax.filing.submit", "label": "تسجيل تقديم الإقرار", "group": GROUP_TAX, "module": "accountant_portal"},
    {"key": "tax.clearance.issue", "label": "إصدار فاتورة مقاصة", "group": GROUP_TAX, "module": "accountant_portal"},
    {"key": "tax.assignment.request", "label": "طلب رقم تخصيص إسرائيلي", "group": GROUP_TAX, "module": "accountant_portal"},
    {"key": "tax.integration.manage", "label": "إدارة تفويض التكامل الضريبي", "group": GROUP_TAX, "module": "accountant_portal"},
    {"key": "review.query.create", "label": "إنشاء طلب توضيح", "group": GROUP_TAX, "module": "accountant_portal"},
    {"key": "review.query.respond", "label": "الرد على طلب توضيح", "group": GROUP_TAX, "module": "accountant_portal"},
    {"key": "finance.export.package", "label": "تصدير حزمة المراجعة", "group": GROUP_TAX, "module": "accountant_portal"},
    # تسجيل وتتبع الأجهزة الحساسة — لا تظهر إلا للشركات المرخّصة للوحدة.
    {"key": "devices.registry.view", "label": "عرض سجل الأجهزة الحساسة", "group": GROUP_DEVICES, "module": "sensitive_devices"},
    {"key": "devices.registry.create", "label": "تسجيل جهاز حسّاس", "group": GROUP_DEVICES, "module": "sensitive_devices"},
    {"key": "devices.registry.edit", "label": "تعديل سجل جهاز حسّاس", "group": GROUP_DEVICES, "module": "sensitive_devices"},
    {"key": "devices.registry.delete", "label": "حذف واسترجاع سجل جهاز حسّاس", "group": GROUP_DEVICES, "module": "sensitive_devices"},
    {"key": "devices.audit.view", "label": "عرض سجل تدقيق الأجهزة", "group": GROUP_DEVICES, "module": "sensitive_devices"},
    # ملف الاستيراد — لا تظهر إلا للشركات المرخّصة للوحدة.
    {"key": "importfile.file.view", "label": "عرض ملف الاستيراد ومستنداته", "group": GROUP_IMPORT, "module": "import_file"},
    {"key": "importfile.file.manage", "label": "إدارة بنود ملف الاستيراد ومرفقاته", "group": GROUP_IMPORT, "module": "import_file"},
    # خدمة ما بعد البيع — لا تظهر إلا للشركات المرخّصة للوحدة.
    {"key": "aftersales.warranty.view", "label": "عرض بطاقات الكفالة", "group": GROUP_AFTERSALES, "module": "after_sales"},
    {"key": "aftersales.warranty.manage", "label": "إنشاء بطاقة كفالة وتمديدها", "group": GROUP_AFTERSALES, "module": "after_sales"},
    {"key": "aftersales.settings.manage", "label": "إدارة سياسات الكفالة وجهات المصنع وإعدادات الوحدة", "group": GROUP_AFTERSALES, "module": "after_sales"},
    {"key": "aftersales.warranty.void", "label": "إلغاء كفالة التاجر ورفضها لهذا العطل وتقصيرها", "group": GROUP_AFTERSALES, "module": "after_sales"},
    {"key": "aftersales.warranty.replace", "label": "استبدال جهاز الزبون بجهاز جديد تحت الكفالة", "group": GROUP_AFTERSALES, "module": "after_sales"},
    {"key": "aftersales.order.view", "label": "عرض أوامر الصيانة", "group": GROUP_AFTERSALES, "module": "after_sales"},
    {"key": "aftersales.order.create", "label": "استقبال جهاز وفتح أمر صيانة", "group": GROUP_AFTERSALES, "module": "after_sales"},
    {"key": "aftersales.order.edit", "label": "تعديل أمر صيانة ونقل حالته", "group": GROUP_AFTERSALES, "module": "after_sales"},
    {"key": "aftersales.order.post", "label": "ترحيل قطع الكفالة وتوليد فاتورة الصيانة", "group": GROUP_AFTERSALES, "module": "after_sales"},
    {"key": "aftersales.order.unpost", "label": "التراجع عن ترحيل قطع الكفالة", "group": GROUP_AFTERSALES, "module": "after_sales"},
    # متابعة الموظفين — لا تظهر إلا للشركات المرخّصة للوحدة.
    {"key": "employee_ops.self", "label": "متابعة الموظفين — مهامّي ونقاطي", "group": GROUP_EMPLOYEE_OPS, "module": "employee_ops"},
    {"key": "employee_ops.manage", "label": "إدارة متابعة الموظفين — الإسناد والمراجعة والتوظيف", "group": GROUP_EMPLOYEE_OPS, "module": "employee_ops"},
    # مكتب المحاسبة — لا تظهر إلا للشركات المرخّصة للوحدة.
    {"key": OFFICE_CLIENTS_WRITE_KEY, "label": "إضافة زبائن المكتب وتعديلهم", "group": GROUP_OFFICE, "module": "accounting_office"},
    {"key": OFFICE_CLIENTS_ALL_KEY, "label": "يرى زبائن غيره", "group": GROUP_OFFICE, "module": "accounting_office"},
    {"key": OFFICE_AMOUNTS_VIEW_KEY, "label": "يرى المبالغ", "group": GROUP_OFFICE, "module": "accounting_office"},
    {"key": OFFICE_CLIENTS_ASSIGN_KEY, "label": "إسناد الزبون وتحويله لموظّفٍ آخر", "group": GROUP_OFFICE, "module": "accounting_office"},
    {"key": OFFICE_SETTINGS_MANAGE_KEY, "label": "إعدادات المكتب", "group": GROUP_OFFICE, "module": "accounting_office"},
]

# القراءة المجرّدة — ما يملكه «المستعرض» ويرثه كل دور أعلى منه.
_VIEW_ONLY = {
    "sales.invoice.view",
    "sales.customer.view",
    "purchase.invoice.view",
    "purchase.supplier.view",
    "inventory.item.view",
}

# قراءة الدفاتر والتقارير المالية ليست قراءةً تشغيلية — المحاسب والمدير فقط
# افتراضياً (تُمنح لغيرهما بنقرة من شاشة الصلاحيات).
_ACCOUNTING_VIEW = {
    "accounting.journal.view",
    "accounting.report.view",
}

# قراءة ما بعد البيع: «موظف فصاعداً» — المستعرض وحده خارجها. تُذكر صراحةً في كل
# دور لأن الأدوار تبني على `_VIEW_ONLY` لا على `_STAFF`، فلا وراثة بينها.
_AFTERSALES_READ = {
    "aftersales.warranty.view",
    "aftersales.order.view",
}

# الخدمة الذاتية: تسجيل حضوري وطلباتي وقسائم راتبي. كل من يعمل في الشركة يملكها
# — بمن فيهم المحاسب والبائع. ليست قراءةً على أحد: المفتاح يفتح بيانات صاحبه
# وحده (الخادم يحلّ الموظف من `request.user`).
_EMPLOYEE_SELF = {"ess.self"}

_SALES_EMPLOYEE = _VIEW_ONLY | _AFTERSALES_READ | _EMPLOYEE_SELF | {
    "hr.attendance.view",
    "sales.invoice.create",
    "sales.invoice.edit",
    "sales.invoice.post",
    "sales.payment.create",
    "sales.payment.post",
    "sales.quotation.manage",
    "sales.customer.manage",
    # إرسال الفاتورة أو العرض للزبون عملُ البائع نفسه — ولا مال فيه: الرابط
    # يعرض ولا يكتب، وأقصى أثره نقلُ عرضٍ من «مسودة» إلى «أُرسل».
    "sales.document.share",
    # الكفالة وأمر الصيانة عملُ واجهة الزبون — البيع يفتحه ويحرّكه، والمال فيه
    # (ترحيل القطع المغطاة والفوترة) للمحاسب وحده.
    "aftersales.warranty.manage",
    "aftersales.order.create",
    "aftersales.order.edit",
    "employee_ops.self",
}

_PROCUREMENT_EMPLOYEE = _VIEW_ONLY | _AFTERSALES_READ | _EMPLOYEE_SELF | {
    "hr.attendance.view",
    "purchase.invoice.create",
    "purchase.invoice.edit",
    "purchase.invoice.post",
    "purchase.goods_return.create",
    "purchase.goods_return.post",
    "purchase.payment.create",
    "purchase.payment.post",
    "purchase.supplier.manage",
    # إرسال أمر الشراء أو الصفقة إلى المصنع عملُ المشتريات نفسه — بنفس حجّة
    # `sales.document.share` عند البائع: الرابط يعرض ولا يكتب.
    "purchase.document.share",
    "inventory.item.manage",
    "inventory.cost.view",
    "inventory.doc.post",
    "import.deal.manage",
    "import.shipment.manage",
    "import.procurement.view",
    # ملف الاستيراد يتبع من يمشي الرحلة: المشتريات وحدها من غير المدير تملك
    # `import.*`، فهي وحدها التي ترفع أوراقها وتغلق بنودها.
    "importfile.file.view",
    "importfile.file.manage",
    "employee_ops.self",
}

_ACCOUNTANT = _VIEW_ONLY | _ACCOUNTING_VIEW | _AFTERSALES_READ | _EMPLOYEE_SELF | {
    "hr.attendance.view",
    "sales.invoice.post",
    "sales.invoice.unpost",
    "sales.payment.create",
    "sales.payment.post",
    "sales.payment.unpost",
    "purchase.invoice.post",
    "purchase.invoice.unpost",
    "purchase.goods_return.post",
    "purchase.goods_return.void",
    "purchase.payment.create",
    "purchase.payment.post",
    "purchase.payment.unpost",
    "inventory.cost.view",
    "inventory.doc.post",
    "inventory.doc.unpost",
    "accounting.journal.create",
    "accounting.journal.post",
    "accounting.journal.unpost",
    "accounting.account.manage",
    "accounting.period.manage",
    "finance.cashbox.manage",
    "finance.cashbox.deposit",
    "finance.cashbox.withdraw",
    "finance.cashbox.transfer",
    "finance.cashbox.count",
    "finance.expense.create",
    "finance.expense.unpost",
    "finance.revenue.create",
    "finance.revenue.unpost",
    "finance.coding_rule.manage",
    "import.doc.unpost",
    # يطابق الفاتورة الدولية بعرض المورّد الذي وُلدت منه الصفقة — قراءةٌ لا إدارة.
    "import.procurement.view",
    # المحاسب يطابق الفاتورة الدولية بالبوليصة والبيان الجمركي — يقرأ الملف
    # ولا يرفع أوراقه.
    "importfile.file.view",
    # الرواتب مصروفٌ يمسّ الدفاتر — المحاسب صاحبها كسائر المستندات المالية.
    "hr.payroll.view",
    "hr.payroll.manage",
    "hr.payroll.post",
    # صرف قطع الكفالة قيدٌ في الدفاتر، وفاتورة الصيانة إيراد — كلاهما للمحاسب.
    "aftersales.warranty.manage",
    "aftersales.order.post",
    "aftersales.order.unpost",
    # العقد مصدر أرقام الراتب والطلب المعتمد يصير خصماً في القسيمة — يقرأهما
    # المحاسب ليعرف من أين جاء الرقم، ولا يعتمد ولا يحرّر.
    "hr.contracts.view",
    "hr.requests.view",
    "employee_ops.self",
    # #272: المحاسب يكتب زبائن المكتب وحدها من مفاتيحه — لا يرى زبائن غيره، ولا
    # المبالغ، ولا يسند زبوناً، ولا يكتب إعدادات المكتب. مفاتيحُ الموديول نفسها
    # تمرّ بـ`permission_keys(tenant)` فلا تصل شركةً بلا ترخيص الوحدة.
    OFFICE_CLIENTS_WRITE_KEY,
}

_LEGAL_ACCOUNTANT = {
    "sales.invoice.view",
    "purchase.invoice.view",
    "sales.customer.view",
    "purchase.supplier.view",
    "accounting.journal.view",
    "accounting.report.view",
    "tax.period.view",
    "tax.period.prepare",
    "review.query.create",
    "finance.export.package",
}

# موظف عام (الدور الافتراضي للعضو الجديد): إدخال بيانات بلا ترحيل ولا حذف.
_STAFF = _VIEW_ONLY | _AFTERSALES_READ | _EMPLOYEE_SELF | {
    "hr.attendance.view",
    "sales.invoice.create",
    "sales.invoice.edit",
    "purchase.invoice.create",
    "purchase.invoice.edit",
    "purchase.goods_return.create",
    # استقبال الجهاز عند الكاونتر عملُ موظف — التعديل والحذف والتدقيق للمدير.
    "devices.registry.view",
    "devices.registry.create",
    # استقبال جهاز للصيانة عملُ كاونتر كذلك — بلا تعديل ولا ترحيل.
    "aftersales.order.create",
    "employee_ops.self",
}

# «موظف خدمة ذاتية» — أضيق دور في النظام: يسجّل حضوره ويقدّم طلباته ويرى قسائم
# راتبه، ولا يرى فاتورةً ولا صنفاً ولا زميلاً. دورُ من يُعطى حساباً ليبصم فقط،
# ولذلك لا يبني على `_VIEW_ONLY`: منحُه قراءةَ المبيعات لأجل زرّ حضورٍ إفراطٌ.
#
# **ومفتاحه `ess` لا `employee`**: القيمة الأخيرة محجوزةٌ في هذا المستودع منذ
# ما قبل الأدوار — هي دور التطبيق القديم القادم من `core.user_roles` ووثائق
# `bridge`، ومعناها هناك «موظف عام». استعمالُها هنا كان يصطدم بها من طرفين:
# `user_tenant_role` يترجم عضوية `employee` إلى `staff` (فيُرقّي كلَّ موظف
# خدمة ذاتية إلى صلاحيات الموظف العام)، وسقوطُها في `ROLE_DEFAULTS` كان يهبط
# بمستخدمٍ قديمٍ بلا عضوية من `staff` إلى `ess.self` وحدها. اسمٌ ثالث يُغلق
# البابين بلا لمس أيٍّ من المسارين القديمين.
_ESS_EMPLOYEE = set(_EMPLOYEE_SELF)

# «موظف ميداني» — دور ضيّق لمتابعة الموظفين: يرى مهامّه ويسجّل نقاطه فقط،
# ولا يرى مبيعات ولا مشتريات ولا فواتير ولا زملاء. دورُ من يُعطى حساباً لمتابعة
# الميدان فقط، ولذلك لا يبني على `_VIEW_ONLY`: منحُه قراءةَ المبيعات لأجل مهمّةٍ إفراطٌ.
#
# **ومفتاحه `field_staff` لا `employee`**: القيمة الأخيرة محجوزة تاريخياً
# وتترجمها `user_tenant_role` إلى `staff` (فترقّي الموظف الميداني إلى موظف عام
# يملك إنشاء الفواتير وتعديلها)، وسقوطها في `ROLE_DEFAULTS` كان سيهبط بمستخدمٍ
# قديمٍ بلا عضوية. اسمٌ مستقل يُغلق البابين ويمنع أي تصعيد للصلاحيات.
#: اسمُ الدور الضيّق كنصّاً واحداً — يُقرأ من هنا في `ROLE_DEFAULTS` و`ROLE_LABELS`
#: و`ROLE_MODULES`، فلا يتكرّر حرفياً في أربعة مواضع تفترق واحدةٌ منها بصمت.
FIELD_STAFF_ROLE = "field_staff"

_FIELD_STAFF = frozenset({"employee_ops.self"})

#: «مدير مكتب» (#272) — الدور الثاني في مكتب المحاسبة بعد المالك: يرى كلَّ
#: زبائن المكتب ومبالغهم، ويكتب ويُسند ويضبط إعداداته، ولا يمسّ أعضاء الشركة
#: وصلاحياتهم (تلك للمالك=`manager` وحده). و`_VIEW_ONLY` قاعدتُه كسائر الأدوار،
#: ومفاتيحُ المكتب كلُّها فوقها. ويختفي من الشاشات مع ترخيص وحدته
#: (`ROLE_MODULES`) — دورُ مكتبٍ بلا مكتبٍ لا معنى له.
_OFFICE_MANAGER = _VIEW_ONLY | set(OFFICE_PERMISSION_KEYS)

# SA-2: دور جلسة دعم كترا — ليس في `ROLE_DEFAULTS` عمداً: لا صلاحيات افتراضية له،
# و`user_permissions` تمنح الجلسة صلاحياتها صراحةً (مدير ناقص `SUPPORT_FORBIDDEN_PERMS`).
SUPPORT_ROLE = "support"

#: دورُ صاحب الشركة/المكتب في الكتالوج — **الاسمُ الواحد** لكل من يقرؤه خارج
#: هذا الملفّ (مكتب المحاسبة يقرأه ليعرف «صاحب المكتب» في تنبيهات التأخير #276).
MANAGER_ROLE = "manager"

#: دورُ «مدير المكتب» (#272) — يُقرأ خارج هذا الملفّ ليعرف من يعتمد مسودّات
#: الأتعاب (#282): صاحبُ المكتب ومديرُ المكتب وحدهما، والصلاحيةُ دورٌ لا مفتاح.
OFFICE_MANAGER_ROLE = "office_manager"

ROLE_DEFAULTS: dict[str, object] = {
    MANAGER_ROLE: "*",
    OFFICE_MANAGER_ROLE: _OFFICE_MANAGER,
    "accountant": _ACCOUNTANT,
    "legal_accountant": _LEGAL_ACCOUNTANT,
    "sales": _SALES_EMPLOYEE,
    "procurement": _PROCUREMENT_EMPLOYEE,
    "staff": _STAFF,
    "ess": _ESS_EMPLOYEE,
    FIELD_STAFF_ROLE: _FIELD_STAFF,
    "viewer": _VIEW_ONLY,
}

# الأدوار المعروضة في شاشة الصلاحيات (المدير أولاً) وتسمياتها العربية.
ROLE_LABELS = (
    (MANAGER_ROLE, "مدير"),
    # #272: دورُ مكتب المحاسبة الثاني — يظهر فقط لشركةٍ مرخّصةٍ لوحدتها.
    (OFFICE_MANAGER_ROLE, "مدير مكتب"),
    ("accountant", "محاسب"),
    ("legal_accountant", "محاسب قانوني خارجي"),
    ("sales", "موظف مبيعات"),
    ("procurement", "موظف مشتريات"),
    ("staff", "موظف"),
    ("ess", "موظف خدمة ذاتية"),
    (FIELD_STAFF_ROLE, "موظف ميداني"),
    ("viewer", "مستعرض"),
)
ROLE_ORDER = tuple(r for r, _ in ROLE_LABELS)
ROLE_MODULES = {
    "legal_accountant": "accountant_portal",
    # دور مكتب المحاسبة بلا معنى بلا وحدته — يختفي معها.
    OFFICE_MANAGER_ROLE: "accounting_office",
    # دور الخدمة الذاتية بلا معنى بلا وحدة الموارد البشرية — يختفي معها.
    "ess": "hr_suite",
    # دور الموظف الميداني بلا معنى بلا وحدة متابعة الموظفين — يختفي معها.
    FIELD_STAFF_ROLE: "employee_ops",
}


def permission_catalog(tenant=None) -> tuple[dict, ...]:
    """الكتالوج المرئي؛ تمرير شركة يزيل مفاتيح الوحدات غير المرخّصة."""
    if tenant is None:
        return tuple(PERMISSIONS)

    from core.modules import module_enabled

    return tuple(
        entry
        for entry in PERMISSIONS
        if not entry.get("module") or module_enabled(tenant, entry["module"])
    )


def permission_keys(tenant=None) -> frozenset:
    """كل مفاتيح الكتالوج المرئية للشركة، أو الكتالوج الكامل دون شركة."""
    return frozenset(p["key"] for p in permission_catalog(tenant))


def visible_role_labels(tenant=None) -> tuple[tuple[str, str], ...]:
    if tenant is None:
        return ROLE_LABELS

    from core.modules import module_enabled

    return tuple(
        (role, label)
        for role, label in ROLE_LABELS
        if role not in ROLE_MODULES or module_enabled(tenant, ROLE_MODULES[role])
    )


def role_default_permissions(role: str, tenant=None) -> frozenset:
    """صلاحيات الدور الافتراضية قبل تجاوزات الشركة."""
    granted = ROLE_DEFAULTS.get(role, _VIEW_ONLY)
    if granted == "*":
        return permission_keys(tenant)
    return frozenset(granted) & permission_keys(tenant)


def office_role_keys() -> frozenset[str]:
    """الأدوارُ التي تنتمي إلى مكتب المحاسبة — **مشتقّةٌ من `ROLE_DEFAULTS`**.

    «له دورُ مكتب» يعني أن الدورَ يمنح مفتاحاً واحداً على الأقلّ من مفاتيح
    المكتب (`OFFICE_PERMISSION_KEYS`)؛ والمديرُ يملكها كلَّها بـ«*». فالاشتقاقُ
    هنا لا قائمةٌ ثانيةٌ في الموديول تفترق عن المصفوفة عند أوّل مفتاحٍ يُضاف.

    ولذلك دورٌ جديدٌ يُمنح `office.*` يدخل الجدولَ تلقائياً، ودورٌ يُجرَّد منها
    يخرج — بلا تعديلٍ في موضعٍ ثانٍ.
    """
    return frozenset(
        role for role, granted in ROLE_DEFAULTS.items()
        if granted == "*" or (
            isinstance(granted, (set, frozenset))
            and bool(granted & OFFICE_PERMISSION_KEYS)
        )
    )


def user_ui_mode(user, tenant) -> str:
    """THA-110: وضع عرض الواجهة لهذا المستخدم في هذه الشركة.

    تفضيل عرض لا صلاحية — يقلّم القائمة والنماذج ولا يحجب مساراً. غياب العضوية
    (سوبر أدمن، أو بلا سياق شركة) يعني «لا وضع محفوظاً» فيسقط على «متقدم»:
    الافتراضي هو التجربة الكاملة، والتبسيط اختيارٌ صريح.
    """
    from tenants.models import UserCompanyMembership

    default_mode = UserCompanyMembership._meta.get_field("ui_mode").default
    if tenant is None or user is None or not getattr(user, "is_authenticated", False):
        return default_mode

    membership = (
        UserCompanyMembership.objects
        .filter(user=user, tenant_id=getattr(tenant, "TenantID", tenant))
        .only("ui_mode")
        .first()
    )
    return membership.ui_mode if membership is not None else default_mode


def user_tenant_role(user, tenant) -> str:
    """دور المستخدم الفعلي داخل الشركة.

    العضوية هي المرجع؛ وإن غابت (تركيبات قديمة قبل نظام الشركات) نسقط على دور
    التطبيق من `core.user_roles` كي لا يفقد مالكٌ منفردٌ صلاحياته فجأة.
    """
    if user is None or not getattr(user, "is_authenticated", False):
        return "viewer"
    if tenant is not None:
        from core.support_access import is_support_session

        # SA-2: فريق كترا داخلٌ بإذن دعم ليس «مدير» الشركة — فحوص «للمدير وحده»
        # (إعادة فتح إقرار الضريبة، ملخّص اللوحة المالي، `is_manager`) ترفضه.
        # صلاحياته الفعلية من `user_permissions` (مدير ناقص المحظورات)، لا من الدور.
        if is_support_session(user, tenant):
            return SUPPORT_ROLE
    if getattr(user, "is_superuser", False):
        return "manager"

    if tenant is not None:
        from tenants.models import UserCompanyMembership

        tenant_id = getattr(tenant, "TenantID", tenant)
        membership = (
            UserCompanyMembership.objects
            .filter(user=user, tenant_id=tenant_id)
            .only("role")
            .first()
        )
        if membership is not None:
            # 'employee' القديم لم يكن ضمن أدوار العضوية — يُعامل موظفاً عامّاً.
            return "staff" if membership.role == "employee" else membership.role

    from core.user_roles import django_user_app_role

    legacy = django_user_app_role(user)
    if legacy in ROLE_DEFAULTS:
        return legacy
    return "manager" if legacy == "manager" else "staff"


def _apply(granted: set, overrides, valid: frozenset) -> None:
    """يطبّق تجاوزات (منح/منع) على مجموعة الصلاحيات، متجاهلاً المفاتيح المجهولة."""
    for o in overrides:
        if o.permission_key not in valid:
            continue
        if o.allowed:
            granted.add(o.permission_key)
        else:
            granted.discard(o.permission_key)


def user_permissions(user, tenant) -> frozenset:
    """الصلاحيات الفعلية = افتراضي الدور ← تجاوز الدور ← تجاوز العضو (الأعلى)."""
    role = user_tenant_role(user, tenant)
    granted = set(role_default_permissions(role, tenant))
    if tenant is not None:
        from core.support_access import is_support_forbidden, is_support_session

        if is_support_session(user, tenant):
            # SA-2: فريق كترا داخلٌ بإذن دعم — صلاحيات مدير ناقص المحظورات الثابتة
            # (الأعضاء، الصلاحيات، الربط الضريبي، حزمة التصدير). النطاق (قراءة/كامل)
            # يُفرض في `enforce_support_access` لا هنا.
            granted = set(role_default_permissions("manager", tenant))
            return frozenset(key for key in granted if not is_support_forbidden(key))
    if role == "manager":
        # المدير مالك الشركة — لا يُقفل خارج نظامه بتجاوز، دوريّاً كان أو فردياً.
        return frozenset(granted)

    if tenant is not None:
        from tenants.models import MemberPermission, RolePermission

        tenant_id = getattr(tenant, "TenantID", tenant)
        valid = permission_keys(tenant)
        _apply(
            granted,
            RolePermission.objects.filter(tenant_id=tenant_id, role=role)
            .only("permission_key", "allowed"),
            valid,
        )
        _apply(
            granted,
            MemberPermission.objects.filter(
                membership__tenant_id=tenant_id, membership__user=user,
            ).only("permission_key", "allowed"),
            valid,
        )
    if role == "legal_accountant":
        from accountant_portal.permissions import is_legal_accountant_forbidden

        granted = {key for key in granted if not is_legal_accountant_forbidden(key)}
    return frozenset(granted)


def user_has_perm(user, tenant, key: str) -> bool:
    return key in user_permissions(user, tenant)


def require_perm(request, key: str, *, tenant=None) -> None:
    """يرفع 403 عربية إن لم يملك صاحب الطلب الصلاحية. يسجّل كل رفض."""
    if tenant is None:
        from core.tenant_utils import get_tenant

        tenant = get_tenant(request)
    user = getattr(request, "user", None)
    if user_has_perm(user, tenant, key):
        return
    role = user_tenant_role(user, tenant)
    logger.info(
        "perm_denied user=%s role=%s tenant=%s key=%s path=%s",
        getattr(user, "pk", None), role, getattr(tenant, "TenantID", tenant),
        key, getattr(request, "path", "?"),
    )
    label = next((p["label"] for p in PERMISSIONS if p["key"] == key), key)
    raise PermissionDenied(f"صلاحية «{label}» غير ممنوحة لدورك ({role}).")


def requires_perm(key: str):
    """مزيّن لإجراءات DRF: يفرض الصلاحية قبل تنفيذ الإجراء."""
    def decorator(func):
        @wraps(func)
        def wrapper(self, request, *args, **kwargs):
            require_perm(request, key)
            return func(self, request, *args, **kwargs)

        return wrapper

    return decorator
