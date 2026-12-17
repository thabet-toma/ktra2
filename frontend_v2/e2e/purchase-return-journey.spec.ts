/**
 * PRET-M6g3 — رحلة e2e للحالتين 1 و4 من مصفوفة §4
 * (`docs/decisions/purchase_returns_split.md`).
 *
 * الـstub ذو حالة في الذاكرة لكل اختبار: الفاتورة الأصلية (100 × 4، ضريبة 16%،
 * إجمالي 464، مرحّلة ومدفوعة 464)، والمرتجع المنشأ، والإعدادات، والـGRR التلقائي.
 * أشكال الردود كما تستعملها specs القائمة (مرآة الخادم في
 * `logistics/serializers/invoices.py` و`logistics/services.py`)؛ وأي طلب كتابة
 * غير متوقّع ⇒ 405 وأي GET API غير متوقّع ⇒ 404.
 */
import { expect, test, type Page } from '@playwright/test';

test.use({ serviceWorkers: 'block' });

const SHOTS = 'e2e/purchase-return-split-shots';

const ORIGINAL_ID = 88;
const ORIGINAL_NUMBER = 'PINV-0088';
const RETURN_ID = 97;
const RETURN_NUMBER = 'PRET-0097';
const PARTNER_ID = 4;
const PARTNER_NAME = 'مورد الاختبار';
const PRODUCT_ID = 71;
const PRODUCT_NAME = 'منتج الاختبار';
const ITEM_ID = 501;
const UNIT_PRICE = 100;
const QTY = 4;
const TAX_RATE = 16;
const PAYABLE = 464;

const ALL_PERMS = [
  'purchase.invoice.view',
  'purchase.invoice.create',
  'purchase.invoice.edit',
  'purchase.invoice.post',
];

type Setting = 'ask' | 'always' | 'never';

interface JourneyOptions {
  /** المستلم من البند في الأصلية: 2 (الحالة 1) أو 4 (الحالة 4). */
  received: number;
  setting?: Setting;
}

interface JourneyReturn {
  id: number;
  number: string;
  date: string;
  quantity: number;
  total: number;
  isPosted: boolean;
  journalId: number | null;
  shipGoodsOnPost: boolean;
}

interface JourneyState {
  received: number;
  returned: number;
  setting: Setting;
  returns: JourneyReturn[];
  grrs: Array<Record<string, unknown>>;
  creates: Array<Record<string, any>>;
  accounting: Array<{ id: number; body: Record<string, unknown> }>;
  settingsGets: number;
  returnableGets: number;
}

const returnTotal = (quantity: number): number =>
  quantity * UNIT_PRICE * (1 + TAX_RATE / 100);

const receiptStatusOf = (state: JourneyState): string =>
  state.received + state.returned >= QTY
    ? 'received'
    : state.received > 0
      ? 'partially_received'
      : 'not_received';

const receiptDisplayOf = (state: JourneyState): string => {
  const status = receiptStatusOf(state);
  if (status === 'received') return 'مستلمة';
  if (status === 'partially_received') return 'مستلمة جزئياً';
  return 'غير مستلمة';
};

/** ملخّص الأصلية كما يبنيه `purchase_invoice_payment_summary` بعد ترحيل المرتجع. */
const originalDto = (state: JourneyState) => {
  const posted = state.returns.filter((r) => r.isPosted);
  const returnsTotal = posted.reduce((sum, r) => sum + r.total, 0);
  const remaining = Math.max(QTY - state.returned - state.received, 0);
  return {
    id: ORIGINAL_ID,
    invoice_number: ORIGINAL_NUMBER,
    invoice_name: 'فاتورة الشراء الأصلية',
    invoice_date: '2026-12-01',
    partner: PARTNER_ID,
    partner_name: PARTNER_NAME,
    currency: 1,
    currency_code: 'ILS',
    exchange_rate: 1,
    subtotal: 400,
    discount_amount: 0,
    tax_rate: TAX_RATE,
    tax_amount: 64,
    tax_type: 'percentage',
    grand_total: PAYABLE,
    invoice_type: 'local',
    status: 'completed',
    status_display: 'مكتملة',
    payment_type: 'credit',
    is_posted: true,
    is_return: false,
    is_local: true,
    is_archive_locked: false,
    journal_id_display: 900,
    receipt_status: receiptStatusOf(state),
    receipt_status_display: receiptDisplayOf(state),
    receipt_progress: {
      ordered: QTY.toFixed(4),
      received: state.received.toFixed(4),
      remaining: remaining.toFixed(4),
      lines_total: 1,
      lines_remaining: remaining > 0 ? 1 : 0,
    },
    amount_paid: '464.00',
    remaining_balance: '0.00',
    payment_status: 'paid',
    payment_status_display: 'مدفوعة بالكامل',
    fees_total: '0',
    payable_total: PAYABLE.toFixed(2),
    supplier_payable_total: PAYABLE.toFixed(2),
    returns_total: returnsTotal.toFixed(2),
    net_payable: (PAYABLE - returnsTotal).toFixed(2),
    returns_allocated: '0.00',
    due_from_supplier: returnsTotal.toFixed(2),
    refunded_total: '0.00',
    return_settlement: null,
    cash_paid: '464.00',
    applied_credit: '0.00',
    pending_payment_total: '0.00',
    items: [{
      id: ITEM_ID,
      product: PRODUCT_ID,
      product_name: PRODUCT_NAME,
      name: PRODUCT_NAME,
      quantity: QTY.toFixed(4),
      received_quantity: state.received.toFixed(4),
      remaining_quantity: remaining.toFixed(4),
      unit_price: `${UNIT_PRICE.toFixed(4)}`,
      total_price: '400.00',
      return_of_item: null,
      serials: [],
    }],
    fees: [],
    payment_details: [],
    cheques: [],
    quote_images: [],
    quote_pdfs: [],
    supplier_balance_current: '0.00',
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
  };
};

/** صفّ قائمة بعقد `PurchaseInvoiceListSerializer` (منتقي المحرّر والقائمة). */
const originalListRow = (state: JourneyState) => ({
  id: ORIGINAL_ID,
  invoice_number: ORIGINAL_NUMBER,
  invoice_name: 'فاتورة الشراء الأصلية',
  invoice_date: '2026-12-01',
  invoice_type: 'local',
  partner: PARTNER_ID,
  partner_name: PARTNER_NAME,
  currency: 1,
  currency_code: 'ILS',
  exchange_rate: 1,
  subtotal: 400,
  discount_amount: 0,
  tax_rate: TAX_RATE,
  tax_amount: 64,
  grand_total: PAYABLE,
  status: 'completed',
  status_display: 'مكتملة',
  is_posted: true,
  is_return: false,
  return_mode: 'legacy_combined',
  ship_goods_on_post: true,
  receipt_status: receiptStatusOf(state),
  receipt_status_display: receiptDisplayOf(state),
  fees_total: '0',
  payable_total: PAYABLE.toFixed(2),
  amount_paid: '464.00',
  remaining_balance: '0.00',
  payment_status: 'paid',
  payment_status_display: 'مدفوعة بالكامل',
  items_count: 1,
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-01T00:00:00Z',
});

/** مرتجع الفاتورة بعقد `PurchaseInvoiceSerializer` (مسودّة ثم مرحّل). */
const returnDto = (ret: JourneyReturn) => {
  const net = ret.quantity * UNIT_PRICE;
  const tax = (net * TAX_RATE) / 100;
  return {
    id: ret.id,
    invoice_number: ret.number,
    invoice_name: 'مرتجع فاتورة',
    invoice_date: ret.date,
    partner: PARTNER_ID,
    partner_name: PARTNER_NAME,
    currency: 1,
    currency_code: 'ILS',
    exchange_rate: 1,
    subtotal: net,
    discount_amount: 0,
    // الخادم لا يضع tax_rate في رأس مرتجع الفاتورة (_create_invoice_mode_return يحسب الضريبة لكل بند)، فيبقى 0 وtax_amount مجموع البنود.
    tax_rate: 0,
    tax_amount: tax,
    tax_type: 'percentage',
    grand_total: ret.total,
    invoice_type: 'local',
    status: ret.isPosted ? 'completed' : 'draft',
    status_display: ret.isPosted ? 'مكتملة' : 'مسودة',
    payment_type: 'credit',
    is_posted: ret.isPosted,
    is_return: true,
    is_local: true,
    return_mode: 'invoice',
    original_invoice: ORIGINAL_ID,
    original_invoice_number: ORIGINAL_NUMBER,
    ship_goods_on_post: ret.shipGoodsOnPost,
    receipt_status: 'not_received',
    receipt_status_display: 'غير مستلمة',
    amount_paid: '0.00',
    remaining_balance: ret.total.toFixed(2),
    payment_status: 'unpaid',
    payment_status_display: ret.isPosted ? 'غير مسوّى' : 'غير مدفوعة',
    fees_total: '0',
    payable_total: ret.total.toFixed(2),
    supplier_payable_total: ret.total.toFixed(2),
    returns_total: '0.00',
    net_payable: ret.total.toFixed(2),
    returns_allocated: '0.00',
    due_from_supplier: '0.00',
    refunded_total: '0.00',
    return_settlement: ret.isPosted
      ? {
          total: ret.total.toFixed(2),
          allocated: '0.00',
          refunded: '0.00',
          open_balance: ret.total.toFixed(2),
          status: 'unsettled',
        }
      : null,
    cash_paid: '0.00',
    applied_credit: '0.00',
    pending_payment_total: '0.00',
    journal: ret.isPosted ? ret.journalId : null,
    journal_id_display: ret.isPosted ? ret.journalId : null,
    items: [{
      id: 971,
      product: PRODUCT_ID,
      product_name: PRODUCT_NAME,
      name: PRODUCT_NAME,
      quantity: ret.quantity.toFixed(4),
      received_quantity: '0.0000',
      remaining_quantity: ret.quantity.toFixed(4),
      unit_price: UNIT_PRICE.toFixed(4),
      total_price: net.toFixed(2),
      return_of_item: ITEM_ID,
      serials: [],
    }],
    fees: [],
    payment_details: [],
    cheques: [],
    quote_images: [],
    quote_pdfs: [],
    supplier_balance_current: '0.00',
    created_at: `${ret.date}T00:00:00Z`,
    updated_at: `${ret.date}T00:00:00Z`,
  };
};

/** بنود `returnable-lines/` من كميات الأصلية: Q/R/C/U وreturnable. */
const returnableLinesDto = (state: JourneyState) => {
  const u = Math.max(QTY - state.returned - state.received, 0);
  const returnable = Math.max(QTY - state.returned, 0);
  return {
    original_invoice: ORIGINAL_ID,
    invoice_number: ORIGINAL_NUMBER,
    partner: PARTNER_ID,
    partner_name: PARTNER_NAME,
    lines: [{
      return_of_item: ITEM_ID,
      product: PRODUCT_ID,
      name: PRODUCT_NAME,
      Q: QTY.toFixed(4),
      R: state.received.toFixed(4),
      C: state.returned.toFixed(4),
      U: u.toFixed(4),
      returnable: returnable.toFixed(4),
      locked_unit_price: UNIT_PRICE.toFixed(4),
      invoiced_qty: QTY.toFixed(4),
      returned_qty: state.returned.toFixed(4),
      remaining_qty: returnable.toFixed(4),
      unit_price: UNIT_PRICE.toFixed(4),
      return_mode: 'invoice',
    }],
  };
};

/** لوحة التسوية: المرتجع غير مسوّى والأصلية مسدَّدة فلا أهداف مفتوحة. */
const allocationPayload = (ret: JourneyReturn) => ({
  open_balance: ret.total.toFixed(2),
  allocations: [],
  targets: [],
  settlement: {
    total: ret.total.toFixed(2),
    allocated: '0.00',
    refunded: '0.00',
    open_balance: ret.total.toFixed(2),
    status: 'unsettled',
  },
});

/** فائض المورد من `partners/{id}/surplus/`: صفوف المرتجعات المرحّلة المفتوحة. */
const surplusRows = (state: JourneyState) =>
  state.returns.filter((r) => r.isPosted).map((ret) => ({
    source: 'purchase_return',
    id: ret.id,
    label: `مرتجع فاتورة ${ret.number}`,
    date: ret.date,
    amount: ret.total.toFixed(2),
    unallocated: ret.total.toFixed(2),
    currency: 1,
    currency_code: 'ILS',
    exchange_rate: '1',
  }));

const createGrr = (ret: JourneyReturn, excess: number) => {
  const id = 301;
  return {
    id,
    return_number: 'GRR-0001',
    return_date: ret.date,
    status: 'posted',
    invoice: ORIGINAL_ID,
    invoice_number: ORIGINAL_NUMBER,
    receipt: 40,
    receipt_number: 'GRN-0040',
    partner: PARTNER_ID,
    partner_name: PARTNER_NAME,
    journal: 902,
    auto_created_by: ret.id,
    notes: `مرتجع إرسالية تلقائي — ${ret.number}`,
    lines_count: 1,
    total_quantity: excess.toFixed(4),
    created_at: `${ret.date}T00:00:00Z`,
    updated_at: `${ret.date}T00:00:00Z`,
    lines: [{
      id: 911,
      receipt_line: 401,
      item: ITEM_ID,
      item_name: PRODUCT_NAME,
      product: PRODUCT_ID,
      product_name: PRODUCT_NAME,
      warehouse: 5,
      warehouse_name: 'الرئيسي',
      quantity: excess.toFixed(4),
      clearing_unit_cost: null,
      serials: [],
      movement: null,
    }],
  };
};

/** يركّب stub الشبكة على سياق المتصفح كي يشمل التبويب المنبثق للمحرّر أيضاً. */
async function installJourney(
  page: Page,
  options: JourneyOptions,
): Promise<JourneyState> {
  const state: JourneyState = {
    received: options.received,
    returned: 0,
    setting: options.setting ?? 'ask',
    returns: [],
    grrs: [],
    creates: [],
    accounting: [],
    settingsGets: 0,
    returnableGets: 0,
  };

  await page.context().addInitScript(() => {
    localStorage.setItem('token', 'pret-m6g3-token');
    localStorage.setItem('userId', 'pret-m6g3-user');
    localStorage.setItem('tenantId', '1');
    localStorage.setItem('ktra_ui_mode::1', 'advanced');
  });

  await page.context().route('**/*', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const isApi = url.port === '8000' || url.pathname.startsWith('/api/');
    if (!isApi) return route.continue();
    const method = request.method();
    const path = url.pathname;
    const json = (body: unknown, status = 200) => route.fulfill({
      status,
      contentType: 'application/json',
      body: JSON.stringify(body),
    });

    if (path.endsWith('/health/')) {
      return route.fulfill({ status: 200, contentType: 'text/plain', body: 'OK' });
    }
    if (method === 'GET' && path.endsWith('/hr/users/pret-m6g3-user/')) {
      return json({
        id: 'pret-m6g3-user',
        name: 'مختبِر رحلة المرتجع',
        role: 'manager',
        email: 'pret-m6g3@example.test',
        employmentStatus: 'active',
        isApproved: true,
        isEmailVerified: true,
      });
    }
    if (method === 'GET' && path.endsWith('/tenants/companies/my-companies/')) {
      return json([{
        id: 1,
        tenant: {
          TenantID: 1,
          CompanyName: 'شركة رحلة المرتجع',
          SubscriptionPlan: 'basic',
          Status: 'active',
          CreatedAt: '2026-01-01T00:00:00Z',
          import_enabled: false,
        },
        role: 'manager',
        is_default: true,
        created_at: '2026-01-01T00:00:00Z',
        can_access_import: false,
      }]);
    }
    if (method === 'GET' && path.endsWith('/permissions/me/')) {
      return json({
        role: 'manager',
        is_manager: true,
        modules: {},
        ui_mode: 'advanced',
        permissions: ALL_PERMS,
      });
    }
    if (method === 'GET' && path.endsWith('/tenants/settings/current/')) {
      return json({});
    }
    if (method === 'GET' && (
      path.endsWith('/tenants/branches/')
      || path.endsWith('/mapper/notifications/')
      || path.endsWith('/platform-staff/me/')
      || path.endsWith('/logistics/clearance-item-types/')
      || path.endsWith('/logistics/purchase-rfqs/')
      || path.endsWith('/support-access/')
      || path.endsWith('/logistics/import-journey/')
      || path.endsWith('/customer-notes/')
    )) {
      return json([]);
    }
    if (method === 'GET' && path.endsWith('/logistics/purchase-settings/current/')) {
      state.settingsGets += 1;
      return json({
        purchase_default_price_strategy: 'last',
        default_cash_account: 5,
        use_purchase_orders: false,
        receive_on_post: true,
        return_goods_on_post: state.setting,
        receipt_doc_label: 'إرسالية شراء',
        standalone_receipt_label: 'سند استلام',
        allow_standalone_receipt: true,
        allow_edit_receipt: true,
        serial_entry_mode: 'off',
      });
    }
    if (method === 'GET' && path.endsWith('/sales/settings/current/')) {
      return json({ default_cash_account: 5, auto_post_payments: true });
    }
    if (method === 'GET' && path.endsWith('/accounting/accounts/')) {
      return json([{
        id: 5,
        code: '1010',
        name: 'الصندوق',
        account_type: 'Asset',
        is_active: true,
      }]);
    }
    if (method === 'GET' && path.endsWith('/accounting/currencies/')) {
      return json([
        { CurrencyID: 1, Code: 'ILS', Name: 'شيكل', IsBaseCurrency: true },
        { CurrencyID: 2, Code: 'USD', Name: 'دولار', IsBaseCurrency: false },
      ]);
    }
    if (method === 'GET' && path.endsWith('/accounting/cash-box-accounts/')) {
      return json([]);
    }
    if (method === 'GET' && path.endsWith('/accounting/cash-box-accounts/my-default/')) {
      return json({ cash_box: null, cash_box_name: null });
    }
    if (method === 'GET' && path.endsWith('/sales/reports/aging/')) {
      return json([]);
    }
    if (method === 'GET' && path.endsWith('/lookup/products/')) {
      return json([]);
    }
    if (method === 'GET' && path.endsWith('/inventory/products/')) {
      return json([]);
    }
    if (method === 'GET' && path.endsWith('/logistics/supplier-payments/')) {
      return json([]);
    }
    if (method === 'GET' && path.endsWith(`/partners/${PARTNER_ID}/payment-defaults/`)) {
      return json({ selected_bank_account: null });
    }
    if (method === 'GET' && path.endsWith(`/partners/${PARTNER_ID}/balance/`)) {
      return json({ partner: PARTNER_ID, is_creditor: true, open_balance: '0.00' });
    }
    if (method === 'GET' && path.endsWith(`/partners/${PARTNER_ID}/surplus/`)) {
      return json({ rows: surplusRows(state) });
    }

    if (method === 'POST' && path.endsWith('/logistics/purchase-invoices/returns/')) {
      const body = JSON.parse(request.postData() || '{}') as Record<string, any>;
      state.creates.push(body);
      const quantity = Number(body?.lines?.[0]?.quantity ?? 0);
      const date = String(body?.return_date || '2026-12-17');
      const resolvedShip = state.setting !== 'never';
      const ret: JourneyReturn = {
        id: RETURN_ID,
        number: RETURN_NUMBER,
        date,
        quantity,
        total: returnTotal(quantity),
        isPosted: false,
        journalId: null,
        shipGoodsOnPost: resolvedShip,
      };
      state.returns.push(ret);
      return json(returnDto(ret), 201);
    }

    const postMatch = /\/logistics\/purchase-invoices\/(\d+)\/post-to-accounting\/$/.exec(path);
    if (method === 'POST' && postMatch) {
      const id = Number(postMatch[1]);
      const body = JSON.parse(request.postData() || '{}') as Record<string, unknown>;
      state.accounting.push({ id, body });
      const ret = state.returns.find((r) => r.id === id);
      if (!ret) {
        return json({ error: 'الفاتورة غير موجودة.' }, 404);
      }
      if (ret.isPosted) {
        return json({ error: 'الفاتورة مرحّلة مسبقاً' }, 400);
      }
      const requestedShip = typeof body.ship_goods_on_post === 'boolean'
        ? body.ship_goods_on_post
        : null;
      const resolvedShip = state.setting === 'always'
        ? true
        : state.setting === 'never'
          ? false
          : requestedShip ?? ret.shipGoodsOnPost;
      const u = Math.max(QTY - state.returned - state.received, 0);
      const excess = Math.max(ret.quantity - u, 0);
      if (excess > 0 && !resolvedShip) {
        return json(
          { error: `${excess} مستلمة: أنشئ مرتجع إرسالية أولاً أو اختر الإخراج عند الترحيل` },
          400,
        );
      }
      ret.shipGoodsOnPost = resolvedShip;
      if (excess > 0) {
        state.grrs.push(createGrr(ret, excess));
        state.received = Math.max(0, state.received - excess);
      }
      state.returned = Math.min(QTY, state.returned + ret.quantity);
      ret.isPosted = true;
      ret.journalId = 901;
      return json({
        journal_id: ret.journalId,
        message: 'تم ترحيل مرتجع الفاتورة وتخفيض ذمم المورد.',
      });
    }

    if (method === 'GET' && path.endsWith(`/logistics/purchase-invoices/${ORIGINAL_ID}/returnable-lines/`)) {
      state.returnableGets += 1;
      return json(returnableLinesDto(state));
    }
    const allocationMatch = /\/logistics\/purchase-invoices\/(\d+)\/return-allocation-targets\/$/.exec(path);
    if (method === 'GET' && allocationMatch) {
      const ret = state.returns.find((r) => r.id === Number(allocationMatch[1]));
      if (!ret || !ret.isPosted) {
        return json({ detail: 'غير موجود.' }, 404);
      }
      return json(allocationPayload(ret));
    }
    if (method === 'GET' && /\/logistics\/purchase-invoices\/\d+\/stock-movements\/$/.test(path)) {
      return json({ results: [], count: 0, total_cost: '0.00', is_posted: true });
    }
    if (method === 'GET' && /\/logistics\/purchase-invoices\/\d+\/supplier-ledger\/$/.test(path)) {
      return json({ results: [], count: 0, closing_balance: '0.00', anchor: null });
    }
    if (method === 'GET' && /\/logistics\/purchase-invoices\/\d+\/attachments\/$/.test(path)) {
      return json([]);
    }
    const detailMatch = /\/logistics\/purchase-invoices\/(\d+)\/$/.exec(path);
    if (method === 'GET' && detailMatch) {
      const id = Number(detailMatch[1]);
      if (id === ORIGINAL_ID) return json(originalDto(state));
      const ret = state.returns.find((r) => r.id === id);
      if (ret) return json(returnDto(ret));
      return json({ detail: 'غير موجود.' }, 404);
    }
    if (method === 'GET' && path.endsWith('/logistics/purchase-invoices/')) {
      return json({ count: 1, results: [originalListRow(state)] });
    }
    if (method === 'GET' && path.endsWith('/logistics/goods-returns/')) {
      return json(state.grrs.map(({ lines: _lines, ...rest }) => rest));
    }
    const grrMatch = /\/logistics\/goods-returns\/(\d+)\/$/.exec(path);
    if (method === 'GET' && grrMatch) {
      const grr = state.grrs.find((g) => g.id === Number(grrMatch[1]));
      return grr ? json(grr) : json({ detail: 'غير موجود.' }, 404);
    }

    if (method !== 'GET') {
      return json({ detail: 'Method not allowed' }, 405);
    }
    return json({ detail: 'Not found.' }, 404);
  });

  return state;
}

/** محدِّدات `purchase-invoice-return-summary.spec.ts` نفسها لمجاميع `.ktra-doc-view`. */
const sections = (page: Page) => {
  const doc = page.locator('.ktra-doc-view');
  const metrics = doc.getByText('إجمالي المستحق', { exact: true }).locator('xpath=../..');
  const totals = doc.getByText('المستحق للمورد', { exact: true }).locator('xpath=../..');
  const metricValue = (label: string) => metrics
    .getByText(label, { exact: true })
    .locator('xpath=following-sibling::span[1]');
  const totalValue = (label: string) => totals
    .getByText(label, { exact: true })
    .locator('xpath=following-sibling::span[1]');
  return { metrics, totals, metricValue, totalValue };
};

const expectOriginalSummaryAfterReturn = async (page: Page) => {
  const { metrics, totals, metricValue, totalValue } = sections(page);
  await expect(metricValue('إجمالي المستحق')).toHaveText('464 ILS');
  await expect(metricValue('المرتجعات')).toHaveText('232 ILS');
  await expect(metricValue('المدفوع المرحّل')).toHaveText('464 ILS');
  await expect(metricValue('مستحق من المورد')).toHaveText('232 ILS');
  await expect(metrics.getByText('المتبقي للدفع', { exact: true })).toHaveCount(0);

  await expect(totalValue('المرتجعات')).toHaveText('232');
  await expect(totalValue('الصافي')).toHaveText('232');
  await expect(totalValue('المدفوع المرحّل')).toHaveText('464');
  await expect(totalValue('مستحق من المورد')).toHaveText('232');
  await expect(totals.getByText('المتبقي للدفع', { exact: true })).toHaveCount(0);
};

/** يفتح الأصلية ويضغط «مرتجع فاتورة» في تبويب المحرّر بالرابط العميق. */
const openReturnEditorFromOriginal = async (page: Page) => {
  await page.goto(`/purchase-invoices/${ORIGINAL_ID}`);
  await expect(page.getByText(ORIGINAL_NUMBER).first()).toBeVisible({ timeout: 20000 });
  const returnButton = page.getByRole('button', { name: 'مرتجع فاتورة' });
  await expect(returnButton).toBeVisible();
  const [editor] = await Promise.all([
    page.context().waitForEvent('page'),
    returnButton.click(),
  ]);
  await editor.waitForURL(
    (url) => url.pathname === '/purchase-returns',
    { timeout: 15000 },
  );
  expect(new URL(editor.url()).searchParams.get('invoice')).toBe(String(ORIGINAL_ID));
  await expect(
    editor.getByRole('heading', { name: 'اختيار بنود الإرجاع' }),
  ).toBeVisible({ timeout: 20000 });
  return editor;
};

const pickerRowOf = (page: Page) => {
  const pickerTable = page.locator('table').filter({
    has: page.getByRole('columnheader', { name: 'مفوتر', exact: true }),
  });
  return pickerTable.locator('tbody tr').filter({ hasText: PRODUCT_NAME });
};

const assertCreateBody = (state: JourneyState) => {
  expect(state.creates).toHaveLength(1);
  const body = state.creates[0];
  expect(body.original_invoice).toBe(ORIGINAL_ID);
  expect(body.supplier).toBe(PARTNER_ID);
  expect(body.lines).toHaveLength(1);
  expect(body.lines[0].return_of_item).toBe(ITEM_ID);
  expect(body.lines[0].product).toBe(PRODUCT_ID);
  expect(body.lines[0].quantity).toBe('2');
  expect(body.lines[0].unit_price).toBe('100');
  expect(body).not.toHaveProperty('ship_goods_on_post');
};

test('الحالة 1 — استُلم 2 من 4: مرتجع 2 غير مستلم بلا سؤال إخراج ولا ship_goods_on_post', async ({ page }) => {
  const state = await installJourney(page, { received: 2, setting: 'ask' });
  const editor = await openReturnEditorFromOriginal(page);

  const pickerRow = pickerRowOf(editor);
  const cells = pickerRow.locator('td');
  await expect(cells.nth(2)).toHaveText('4');
  await expect(cells.nth(3)).toHaveText('2');
  await expect(cells.nth(4)).toHaveText('0');
  await expect(cells.nth(5)).toHaveText('2');
  await expect(cells.nth(6)).toHaveText('4');
  await pickerRow.locator('input[type="number"]').fill('2');
  await editor.getByRole('button', { name: 'إضافة البنود المختارة' }).click();

  const preview = editor.getByTestId('return-split-preview');
  await expect(preview).toBeVisible();
  await expect(preview).toContainText('منها 2 غير مستلم: تسوية فقط');
  await expect(preview).toContainText('منها 0 مستلم: يحتاج إخراجاً من المخزن');
  await expect(preview).not.toContainText('الكمية المستلمة تُخرَج من المخزن عند الترحيل');
  await editor.screenshot({ path: `${SHOTS}/m6g3-case1-1-split.png`, fullPage: true });

  await editor.getByRole('button', { name: /حفظ المرتجع كمسودة/ }).click();
  await expect.poll(() => state.creates.length).toBe(1);
  assertCreateBody(state);
  await expect(
    editor.getByText(`✓ تم حفظ مرتجع الشراء رقم ${RETURN_NUMBER} كمسودة.`),
  ).toBeVisible();
  await editor.close();

  await page.goto(`/purchase-invoices/${RETURN_ID}`);
  await expect(page.getByText(RETURN_NUMBER).first()).toBeVisible({ timeout: 20000 });
  await page.waitForLoadState('networkidle');
  const before = state.returnableGets;
  await page.getByRole('button', { name: /^ترحيل/ }).first().click();

  await expect.poll(() => state.accounting.length).toBe(1);
  await expect.poll(() => state.returnableGets).toBeGreaterThan(before);
  expect(state.returns[0].isPosted).toBe(true);
  expect(state.grrs).toHaveLength(0);
  // الخادم يحفظ ship_goods_on_post=true افتراضياً فيبقى العلم صحيحاً حتى بلا إخراج فعلي.
  expect(state.returns[0].shipGoodsOnPost).toBe(true);
  const post = state.accounting[0];
  expect(post.id).toBe(RETURN_ID);
  expect(post.body).toEqual({});
  await expect(page.getByRole('alertdialog')).toHaveCount(0);
  await expect(page.getByTestId('return-settlement-panel')).toBeVisible({ timeout: 15000 });
  await expect(page.getByTestId('purchase-return-banner-ship')).toHaveText(
    'عند ترحيله خرجت الكمية المستلمة الزائدة، إن وُجدت، تلقائياً بمرتجع إرسالية.',
    { timeout: 15000 },
  );

  await page.goto(`/purchase-invoices/${ORIGINAL_ID}`);
  await expect(page.getByText(ORIGINAL_NUMBER).first()).toBeVisible({ timeout: 20000 });
  await expectOriginalSummaryAfterReturn(page);
  await page.screenshot({ path: `${SHOTS}/m6g3-case1-2-original.png`, fullPage: true });
});

test('الحالة 4 — استُلم 4 من 4: إخراج 2 بسؤال «إخراج 2» وship_goods_on_post=true والـGRR التلقائي', async ({ page }) => {
  const state = await installJourney(page, { received: 4, setting: 'ask' });
  const editor = await openReturnEditorFromOriginal(page);

  const pickerRow = pickerRowOf(editor);
  const cells = pickerRow.locator('td');
  await expect(cells.nth(2)).toHaveText('4');
  await expect(cells.nth(3)).toHaveText('4');
  await expect(cells.nth(4)).toHaveText('0');
  await expect(cells.nth(5)).toHaveText('0');
  await expect(cells.nth(6)).toHaveText('4');
  await pickerRow.locator('input[type="number"]').fill('2');
  await editor.getByRole('button', { name: 'إضافة البنود المختارة' }).click();

  const preview = editor.getByTestId('return-split-preview');
  await expect(preview).toBeVisible();
  await expect(preview).toContainText('منها 0 غير مستلم: تسوية فقط');
  await expect(preview).toContainText('منها 2 مستلم: يحتاج إخراجاً من المخزن');
  await expect(preview).toContainText('الكمية المستلمة تُخرَج من المخزن عند الترحيل');

  await editor.getByRole('button', { name: /حفظ المرتجع كمسودة/ }).click();
  await expect.poll(() => state.creates.length).toBe(1);
  assertCreateBody(state);
  await expect(
    editor.getByText(`✓ تم حفظ مرتجع الشراء رقم ${RETURN_NUMBER} كمسودة.`),
  ).toBeVisible();
  await editor.close();

  await page.goto(`/purchase-invoices/${RETURN_ID}`);
  await expect(page.getByText(RETURN_NUMBER).first()).toBeVisible({ timeout: 20000 });
  await page.waitForLoadState('networkidle');
  await page.getByRole('button', { name: /^ترحيل/ }).first().click();

  await expect(page.getByText('إخراج 2 من المخزن الآن؟')).toBeVisible({ timeout: 15000 });
  await page.screenshot({ path: `${SHOTS}/m6g3-case4-1-ship-prompt.png`, fullPage: true });
  await page.getByRole('alertdialog').getByRole('button', { name: 'ترحيل', exact: true }).click();

  await expect.poll(() => state.accounting.length).toBe(1);
  const post = state.accounting[0];
  expect(post.id).toBe(RETURN_ID);
  expect(post.body).toEqual({ ship_goods_on_post: true });
  expect(state.returns[0].isPosted).toBe(true);
  expect(state.returns[0].shipGoodsOnPost).toBe(true);
  expect(state.grrs).toHaveLength(1);
  expect(state.grrs[0].auto_created_by).toBe(RETURN_ID);
  expect(state.grrs[0].status).toBe('posted');
  expect(state.received).toBe(2);

  await expect(
    page.getByTestId('purchase-return-banner-ship'),
  ).toHaveText('عند ترحيله خرجت الكمية المستلمة الزائدة، إن وُجدت، تلقائياً بمرتجع إرسالية.', {
    timeout: 15000,
  });
  await expect(page.getByTestId('return-settlement-panel')).toBeVisible();
  await page.screenshot({ path: `${SHOTS}/m6g3-case4-2-posted.png`, fullPage: true });

  await page.goto(`/purchase-invoices/${ORIGINAL_ID}`);
  await expect(page.getByText(ORIGINAL_NUMBER).first()).toBeVisible({ timeout: 20000 });
  await expectOriginalSummaryAfterReturn(page);
  await page.screenshot({ path: `${SHOTS}/m6g3-case4-3-original.png`, fullPage: true });

  await page.goto('/goods-returns');
  await expect(page.getByRole('button', { name: 'GRR-0001' })).toBeVisible({ timeout: 20000 });
  const grrRow = page.locator('tbody tr', { hasText: 'GRR-0001' });
  await expect(grrRow.getByText('آلي', { exact: true })).toBeVisible();
  await page.screenshot({ path: `${SHOTS}/m6g3-case4-4-grr-list.png`, fullPage: true });
});
