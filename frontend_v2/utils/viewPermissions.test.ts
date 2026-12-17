import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  TEMPLATE_HIDDEN_VIEWS,
  VIEW_PERMISSIONS,
  goodsReturnActions,
  templateHidesView,
} from './viewPermissions.ts';

/* ── ISSUE #51 — القناع الحيّ: قالب الشركة يخفي شاشات كاملة ─────────────── */

test('كل مفتاح في TEMPLATE_HIDDEN_VIEWS.accounting_office موجود في خريطة الشاشات — لا مفاتيح ميتة', () => {
  for (const view of TEMPLATE_HIDDEN_VIEWS.accounting_office) {
    assert.ok(
      Object.prototype.hasOwnProperty.call(VIEW_PERMISSIONS, view),
      `مفتاح ميت: ${view} غير موجود في VIEW_PERMISSIONS`,
    );
  }
});

test('لا مفاتيح مكررة داخل قائمة القالب الواحد', () => {
  const views = TEMPLATE_HIDDEN_VIEWS.accounting_office;
  assert.equal(new Set(views).size, views.length);
});

test('accounting_office يخفي شاشات المخزون والاستيراد والمتجر وما بعد البيع والأجهزة الحساسة', () => {
  for (const view of [
    'stock-levels', 'items-management', 'warehouses', 'stocktake',
    'deals-management', 'shipments-management', 'import-flow',
    'store-settings', 'after-sales', 'service-orders', 'sensitive-devices',
  ]) {
    assert.equal(templateHidesView(view, 'accounting_office'), true, view);
  }
});

test('accounting_office يخفي شاشات البضاعة الساكنة داخل مجموعة المبيعات', () => {
  // هذه الثلاث تعيش تحت «المبيعات» لا تحت «المخزون»، فبقيت ظاهرةً لمكتبٍ بلا
  // مخزون رغم أن القناع أخفى مجموعة المخزون كاملةً.
  for (const view of ['sales-delivery-notes', 'invoice-profits', 'reserved-stock']) {
    assert.equal(templateHidesView(view, 'accounting_office'), true, view);
  }
});

test('accounting_office يخفي شاشات المشتريات — تتّكئ على حسابات أسقطتها البذرة', () => {
  for (const view of [
    'purchase-invoices', 'purchase-receipts', 'purchase-return', 'purchase-settings',
  ]) {
    assert.equal(templateHidesView(view, 'accounting_office'), true, view);
  }
});

test('accounting_office لا يخفي ما تبقيه التذكرة — المبيعات والشركاء والمحاسبة والتقارير وسند الصرف', () => {
  for (const view of [
    'sales-invoices', 'sales-customers', 'accounting-coa', 'accounting-journals',
    'accounting-cheques', 'sales-customer-payments', 'reports',
    // سند الصرف يبقى ولو كان مساره الخلفي تحت `/api/logistics/`.
    'supplier-payments',
    // issue #56 — سند المصروف مستندٌ محاسبيٌّ عام، يخدم مكتب المحاسبة أيضاً.
    'accounting-expense-vouchers',
  ]) {
    assert.equal(templateHidesView(view, 'accounting_office'), false, view);
  }
});

/* ── #291 — القالبُ الحيّ الوحيد للمكاتب؛ والقالبان القديمان خارج السِجلّ ── */

test('accounting_firm و client_book لم يعودا قالبين مخفيّين — حُذفا مع الطبقة القديمة', () => {
  assert.equal(Object.prototype.hasOwnProperty.call(TEMPLATE_HIDDEN_VIEWS, 'accounting_firm'), false);
  assert.equal(Object.prototype.hasOwnProperty.call(TEMPLATE_HIDDEN_VIEWS, 'client_book'), false);
  assert.equal(templateHidesView('stock-levels', 'accounting_firm'), false);
  assert.equal(templateHidesView('stock-levels', 'client_book'), false);
});

test('general: صفر تغيير — لا شاشة مخفية مهما كانت', () => {
  for (const view of TEMPLATE_HIDDEN_VIEWS.accounting_office) {
    assert.equal(templateHidesView(view, 'general'), false, view);
  }
});

test('غياب القالب (undefined أو null) يعامَل كـgeneral — بلا إخفاء', () => {
  assert.equal(templateHidesView('stock-levels', undefined), false);
  assert.equal(templateHidesView('stock-levels', null), false);
});

test('قالب مجهول لا يطابق أي إدخال فيسقط بلا إخفاء (فشل مفتوح آمن هنا: القالب نفسه غير معروف)', () => {
  assert.equal(templateHidesView('stock-levels', 'not-a-real-template'), false);
});

/* ── ISSUE #62 — قناتان لا تتّفقان: رابط الشاشة محكوم بالصلاحية، والشاشة نفسها
   كانت محكومة بالدور (`currentUser!.role !== "manager"` في `App.tsx`). كل شاشة
   في هذه القائمة صار حارسها `canView` — أي هذا المفتاح نفسه — فلا يعود دور
   المحاسب وعداً ميتاً. القائمة مأخوذة حرفياً من موقع الحارس القديم قبل الإصلاح. */
test('ISSUE #62: كل شاشة كانت محكومة بالدور صار لها مفتاح في VIEW_PERMISSIONS', () => {
  const formerlyRoleGatedScreens = [
    // شؤون الموظفين والإدارة
    'users', 'activity-log', 'team-time-report', 'employee-notes', 'points-management',
    // المحاسبة
    'accounting-coa', 'accounting-journals', 'accounting-journal-entry',
    'accounting-cheques', 'accounting-banks', 'accounting-bank-reconciliation',
    'accounting-general-ledger', 'accounting-trial-balance', 'accounting-vat-report',
    'accounting-landed-cost', 'accounting-fiscal-periods', 'accounting-exchange-rates',
    'accounting-balance-sheet', 'accounting-income-statement', 'accounting-vat-statements',
    'accounting-year-end-close', 'accounting-opening-balances', 'accounting-expense-vouchers',
  ];
  for (const view of formerlyRoleGatedScreens) {
    assert.ok(
      Object.prototype.hasOwnProperty.call(VIEW_PERMISSIONS, view),
      `مفتاح مفقود: ${view} كانت محكومة بالدور ويجب أن تملك مفتاحاً الآن`,
    );
  }
});

/* ── PRET-M6e2 — أفعال مرتجع الإرسالية: الظهور من الحالة + الصلاحية ── */

test('PRET-M6e2: goodsReturnActions — الترحيل للمسودة وحدها وبصلاحية post', () => {
  const withPost = (key: string) => key === 'purchase.goods_return.post';
  assert.equal(
    goodsReturnActions({ status: 'draft', autoCreatedBy: null }, withPost).canPost,
    true,
  );
  assert.equal(
    goodsReturnActions({ status: 'draft', autoCreatedBy: null }, () => false).canPost,
    false,
  );
  const posted = goodsReturnActions({ status: 'posted', autoCreatedBy: null }, () => true);
  assert.equal(posted.canPost, false);
  assert.equal(posted.canDelete, false);
});

test('PRET-M6e2: goodsReturnActions — حذف المسودة وحدها وبصلاحية create', () => {
  const withCreate = (key: string) => key === 'purchase.goods_return.create';
  assert.equal(
    goodsReturnActions({ status: 'draft', autoCreatedBy: null }, withCreate).canDelete,
    true,
  );
  assert.equal(
    goodsReturnActions({ status: 'draft', autoCreatedBy: null }, () => false).canDelete,
    false,
  );
});

test('PRET-M6e2: goodsReturnActions — الإلغاء للمرحّل اليدوي وبصلاحية void', () => {
  const withVoid = (key: string) => key === 'purchase.goods_return.void';
  assert.equal(
    goodsReturnActions({ status: 'posted', autoCreatedBy: null }, withVoid).canVoid,
    true,
  );
  assert.equal(
    goodsReturnActions({ status: 'posted', autoCreatedBy: 55 }, () => true).canVoid,
    false,
  );
  assert.equal(
    goodsReturnActions({ status: 'draft', autoCreatedBy: null }, () => true).canVoid,
    false,
  );
  const voided = goodsReturnActions({ status: 'void', autoCreatedBy: null }, () => true);
  assert.equal(voided.canPost, false);
  assert.equal(voided.canDelete, false);
  assert.equal(voided.canVoid, false);
});

test('PRET-M6e2: goodsReturnActions — المشاركة لكل حالة غير ملغاة وبصلاحية share', () => {
  const withShare = (key: string) => key === 'purchase.document.share';
  assert.equal(
    goodsReturnActions({ status: 'posted', autoCreatedBy: null }, withShare).canShare,
    true,
  );
  assert.equal(
    goodsReturnActions({ status: 'draft', autoCreatedBy: null }, withShare).canShare,
    true,
  );
  assert.equal(
    goodsReturnActions({ status: 'void', autoCreatedBy: null }, () => true).canShare,
    false,
  );
  assert.equal(
    goodsReturnActions({ status: 'posted', autoCreatedBy: null }, () => false).canShare,
    false,
  );
});

test('PRET-M6e2: goodsReturnActions — مستند مرحّل بصلاحية الإنشاء وحدها بلا أي فعل ولا مشاركة', () => {
  const withCreateOnly = (key: string) => key === 'purchase.goods_return.create';
  const actions = goodsReturnActions(
    { status: 'posted', autoCreatedBy: null },
    withCreateOnly,
  );
  assert.equal(actions.canPost, false);
  assert.equal(actions.canDelete, false);
  assert.equal(actions.canVoid, false);
  assert.equal(actions.canShare, false);
});

test('PRET-M6e2: مفتاح goods-returns بصلاحية رؤية الإرساليات ويُخفى بقالب مكتب المحاسبة', () => {
  assert.equal(VIEW_PERMISSIONS['goods-returns'], 'purchase.invoice.view');
  assert.equal(templateHidesView('goods-returns', 'accounting_office'), true);
  assert.equal(templateHidesView('goods-returns', 'general'), false);
});

/* شاشات SQL الداخلية (`sql-products` وأخواتها) بقيت على حارس الدور عمداً —
   رابطها في `Sidebar.tsx` نفسه محكوم بالدور مباشرةً (`roles: [...]`) لا
   بـ`VIEW_PERMISSIONS`، فلا قناتين مختلفتين هناك أصلاً. إضافة مفتاح هنا بلا
   تحريك ذلك الرابط كانت ستفتح بابين متعارضين. */
test('ISSUE #62: شاشات SQL خارج القائمة — رابطها في Sidebar محكوم بالدور مباشرةً لا بالصلاحية', () => {
  for (const view of ['sql-products', 'sql-partners', 'sql-deals', 'sql-shipments']) {
    assert.equal(
      Object.prototype.hasOwnProperty.call(VIEW_PERMISSIONS, view),
      false,
      `${view} ليست جزءاً من إصلاح #62 — لا تُضِف لها مفتاحاً بلا نقل حارس الرابط في Sidebar.tsx`,
    );
  }
});
