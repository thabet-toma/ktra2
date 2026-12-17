/**
 * PRET-M6g2 — شريط «للمورد رصيد مرتجعات مفتوح» على فاتورة الشراء (نمط Xero).
 *
 * الـstub يردّ `partners/{id}/surplus/` بشكل `SurplusRow` كامل (مرتجعان مفتوحان
 * بعملة الفاتورة + سند صرف فائض لا يُجمع) ويسقط صفوف `unallocated <= 0` كما
 * الخادم؛ و`allocate-return` يسجّل الجسم ويرفض بـ400 `{"error"}` بنصوص الخادم
 * وترتيبها (المبلغ ≤ 0، فاتورة غير مرحّلة، اختلاف العملة، تجاوز رصيد المرتجع،
 * تجاوز متبقّي الفاتورة) بلا قصّ، وإلا ينقص رصيد المرتجع ومتبقّي الفاتورة
 * ويعيد شكل `ReturnAllocationPayload`. أي كتابة أخرى 405 وأي GET غير متوقّع 404.
 */
import { expect, test, type Page } from '@playwright/test';

test.use({ serviceWorkers: 'block' });

const SHOTS = 'e2e/purchase-return-split-shots';
const USER_ID = 'pret-m6g2-user';
const INVOICE_ID = 96;
const INVOICE_NUMBER = 'PINV-0096';
const PARTNER_ID = 4;

const ALL_PERMS = [
  'purchase.invoice.view',
  'purchase.invoice.create',
  'purchase.invoice.edit',
  'purchase.invoice.post',
  'purchase.payment.create',
];

type SurplusRowStub = {
  source: 'note' | 'supplier_payment' | 'customer_payment' | 'purchase_return';
  id: number;
  label: string;
  date: string | null;
  amount: string;
  unallocated: string;
  currency: number | null;
  currency_code: string | null;
  exchange_rate: string;
};

const defaultSurplusRows = (): SurplusRowStub[] => [
  {
    source: 'supplier_payment',
    id: 900,
    label: 'سند صرف فائض',
    date: '2026-11-20',
    amount: '999.00',
    unallocated: '999.00',
    currency: 1,
    currency_code: 'ILS',
    exchange_rate: '1',
  },
  {
    source: 'purchase_return',
    id: 201,
    label: 'مرتجع الفاتورة الأولى',
    date: '2026-12-01',
    amount: '100.00',
    unallocated: '100.00',
    currency: 1,
    currency_code: 'ILS',
    exchange_rate: '1',
  },
  {
    source: 'purchase_return',
    id: 202,
    label: 'مرتجع الفاتورة الثانية',
    date: '2026-12-05',
    amount: '250.00',
    unallocated: '250.00',
    currency: 1,
    currency_code: 'ILS',
    exchange_rate: '1',
  },
];

const invoiceBody = (isPosted: boolean) => ({
  id: INVOICE_ID,
  invoice_number: INVOICE_NUMBER,
  invoice_name: 'فاتورة شريط رصيد المرتجع',
  invoice_date: '2026-07-01',
  partner: PARTNER_ID,
  partner_name: 'مورّد الشريط',
  currency: 1,
  currency_code: 'ILS',
  exchange_rate: 1,
  subtotal: 464,
  discount_amount: 0,
  tax_rate: 0,
  tax_amount: 0,
  grand_total: 464,
  invoice_type: 'local',
  status: 'completed',
  payment_type: 'credit',
  is_posted: isPosted,
  is_return: false,
  is_local: true,
  journal_id_display: 902,
  receipt_status: 'not_received',
  receipt_status_display: 'غير مستلمة',
  amount_paid: '164.00',
  remaining_balance: '300.00',
  payment_status: 'partially_paid',
  payment_status_display: 'مدفوعة جزئياً',
  fees_total: '0',
  payable_total: '464.00',
  returns_total: '0.00',
  net_payable: '464.00',
  returns_allocated: '0.00',
  due_from_supplier: '0.00',
  refunded_total: '0.00',
  return_settlement: null,
  cash_paid: '164.00',
  applied_credit: '0.00',
  items: [],
  fees: [],
  payment_details: [],
  supplier_balance_current: '0.00',
  created_at: '2026-07-01T00:00:00Z',
  updated_at: '2026-07-01T00:00:00Z',
});

interface OpenOptions {
  isPosted?: boolean;
  rows?: SurplusRowStub[];
  currencyCode?: string;
  exchangeRate?: string | number;
  remainingBalance?: string;
}

interface Requests {
  surplus: number;
  invoiceGets: number;
  allocate: Array<Record<string, unknown>>;
}

async function openInvoice(page: Page, opts: OpenOptions = {}) {
  const isPosted = opts.isPosted ?? true;
  const invoice = {
    ...invoiceBody(isPosted),
    ...(opts.currencyCode !== undefined ? { currency_code: opts.currencyCode } : {}),
    ...(opts.exchangeRate !== undefined ? { exchange_rate: opts.exchangeRate } : {}),
    ...(opts.remainingBalance !== undefined ? { remaining_balance: opts.remainingBalance } : {}),
  };
  const surplusRows = (opts.rows ?? defaultSurplusRows()).map((row) => ({ ...row }));
  const requests: Requests = { surplus: 0, invoiceGets: 0, allocate: [] };
  const allocationsByReturn = new Map<number, Array<{
    allocation_id: number;
    invoice_id: number;
    invoice_number: string;
    amount: string;
    is_original: boolean;
  }>>();
  let allocationSeq = 700;

  await page.addInitScript((userId) => {
    localStorage.setItem('token', 'pret-m6g2-token');
    localStorage.setItem('userId', userId);
    localStorage.setItem('tenantId', '1');
    localStorage.setItem('ktra_ui_mode::1', 'advanced');
  }, USER_ID);

  await page.route('**/*', async (route) => {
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

    if (method === 'GET' && path.endsWith(`/hr/users/${USER_ID}/`)) {
      return json({
        id: USER_ID,
        name: 'مختبِر شريط رصيد المرتجع',
        role: 'manager',
        email: 'pret-m6g2@example.test',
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
          CompanyName: 'شركة شريط المرتجع',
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
    if (path.endsWith('/health/')) {
      return route.fulfill({ status: 200, contentType: 'text/plain', body: 'OK' });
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
      return json({
        purchase_default_price_strategy: 'last',
        default_cash_account: 5,
        receive_on_post: true,
        return_goods_on_post: 'ask',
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
      return json([{ id: 5, code: '1010', name: 'الصندوق', account_type: 'Asset', is_active: true }]);
    }
    if (method === 'GET' && path.endsWith('/accounting/currencies/')) {
      return json([{ CurrencyID: 1, Code: 'ILS', Name: 'شيكل', IsBaseCurrency: true }]);
    }
    if (method === 'GET' && path.endsWith('/sales/reports/aging/')) {
      return json([]);
    }
    if (method === 'GET' && path.endsWith(`/partners/${PARTNER_ID}/payment-defaults/`)) {
      return json({ selected_bank_account: null });
    }
    if (method === 'GET' && path.endsWith(`/partners/${PARTNER_ID}/balance/`)) {
      return json({ partner: PARTNER_ID, is_creditor: true, open_balance: '0.00' });
    }
    if (method === 'GET' && path.endsWith(`/partners/${PARTNER_ID}/surplus/`)) {
      requests.surplus += 1;
      return json({
        rows: surplusRows.filter((r) => Math.round(Number(r.unallocated) * 100) > 0),
      });
    }

    const allocateMatch = /\/logistics\/purchase-invoices\/(\d+)\/allocate-return\/$/.exec(path);
    if (allocateMatch && method === 'POST') {
      const returnId = Number(allocateMatch[1]);
      const body = JSON.parse(request.postData() || '{}') as Record<string, unknown>;
      requests.allocate.push(body);
      const row = surplusRows.find((r) => r.source === 'purchase_return' && r.id === returnId);
      const rawAmount = body.amount;
      const amountIsString = typeof rawAmount === 'string';
      const amountTextRaw = amountIsString ? (rawAmount as string).trim() : String(rawAmount ?? '');
      if (
        typeof rawAmount === 'boolean'
        || rawAmount === null
        || rawAmount === undefined
        || (amountIsString && (
          amountTextRaw === ''
          || !/^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$/.test(amountTextRaw)
        ))
        || !Number.isFinite(Number(amountTextRaw))
      ) {
        return json({ error: 'مبلغ التخصيص يجب أن يكون رقماً صالحاً.' }, 400);
      }
      const amountNumber = Number(amountTextRaw);
      const amountCents = Math.round(amountNumber * 100);
      const amountText = (amountCents / 100).toFixed(2);
      const moneyText = (cents: number) => (cents / 100).toFixed(2);
      if (amountCents <= 0) {
        return json({ error: 'مبلغ التخصيص يجب أن يكون أكبر من صفر.' }, 400);
      }
      if (!row) {
        return json({ error: 'هذه ليست فاتورة مرتجع شراء.' }, 400);
      }
      if (Number(body.invoice_id) !== invoice.id) {
        return json({ error: `فاتورة الشراء #${Number(body.invoice_id)} غير موجودة في هذه الشركة.` }, 400);
      }
      if (!invoice.is_posted) {
        return json({ error: `فاتورة الشراء #${invoice.invoice_number} غير مرحّلة.` }, 400);
      }
      if ((row.currency_code || 'ILS') !== (invoice.currency_code || 'ILS')) {
        return json({
          error: `عملة فاتورة الشراء #${invoice.invoice_number} لا تطابق عملة المرتجع.`,
        }, 400);
      }
      if (Number(invoice.exchange_rate ?? 1) !== 1) {
        return json({ error: 'التخصيص لفاتورةٍ بعملة أجنبية غير مدعوم بعد.' }, 400);
      }
      const returnCents = Math.round(Number(row.unallocated) * 100);
      if (amountCents > returnCents) {
        return json({
          error: `مبلغ التخصيص (${amountText}) يتجاوز الرصيد المفتوح للمرتجع (${moneyText(returnCents)}).`,
        }, 400);
      }
      const remainingCents = Math.round(Number(invoice.remaining_balance) * 100);
      if (amountCents > remainingCents) {
        return json({
          error: `مبلغ التخصيص (${amountText}) يتجاوز المتبقّي على فاتورة الشراء #${invoice.invoice_number} (${moneyText(remainingCents)}).`,
        }, 400);
      }
      const newReturnCents = returnCents - amountCents;
      row.unallocated = moneyText(newReturnCents);
      const newRemainingCents = remainingCents - amountCents;
      invoice.remaining_balance = moneyText(newRemainingCents);
      const allocations = allocationsByReturn.get(returnId) ?? [];
      const existing = allocations.find((a) => a.invoice_id === invoice.id);
      if (existing) {
        existing.amount = ((Math.round(Number(existing.amount) * 100) + amountCents) / 100).toFixed(2);
      } else {
        allocations.push({
          allocation_id: ++allocationSeq,
          invoice_id: invoice.id,
          invoice_number: invoice.invoice_number,
          amount: (amountCents / 100).toFixed(2),
          is_original: false,
        });
      }
      allocationsByReturn.set(returnId, allocations);
      const totalCents = Math.round(Number(row.amount) * 100);
      const allocatedCents = Math.max(0, totalCents - newReturnCents);
      const status = newReturnCents === 0
        ? 'settled'
        : allocatedCents === 0
          ? 'unsettled'
          : 'partially_settled';
      return json({
        open_balance: row.unallocated,
        allocations,
        targets: [{
          id: invoice.id,
          invoice_number: invoice.invoice_number,
          invoice_date: invoice.invoice_date,
          remaining: invoice.remaining_balance,
        }],
        settlement: {
          total: row.amount,
          allocated: (allocatedCents / 100).toFixed(2),
          refunded: '0.00',
          open_balance: row.unallocated,
          status,
        },
      });
    }

    if (method === 'GET' && path.endsWith(`/logistics/purchase-invoices/${INVOICE_ID}/`)) {
      requests.invoiceGets += 1;
      return json(invoice);
    }
    if (method === 'GET' && path.endsWith('/logistics/purchase-invoices/')) {
      return json({ count: 1, results: [] });
    }
    if (method !== 'GET') {
      return json({ detail: 'Method not allowed' }, 405);
    }
    return json({ detail: 'Not found.' }, 404);
  });

  await page.goto(`/purchase-invoices/${INVOICE_ID}`);
  await expect(page.getByText('PINV-0096').first()).toBeVisible({ timeout: 20000 });
  return { requests, invoice };
}

test('a) فاتورة مرحّلة بمتبقّي 300 ومرتجعان 100 و250: الشريط يعرض 350 و(2 مرتجع) والحقول 100.00 و200.00', async ({ page }) => {
  const { requests } = await openInvoice(page);
  const banner = page.getByTestId('purchase-return-credit-banner');
  await expect(banner).toBeVisible();
  await expect(banner).toContainText('للمورد رصيد مرتجعات مفتوح');
  await expect(banner).toContainText('350');
  await expect(banner).toContainText('(2 مرتجع)');
  await expect(banner).not.toContainText('999');
  expect(requests.surplus).toBeGreaterThan(0);

  const toggle = banner.getByTestId('return-credit-allocate-toggle');
  await expect(toggle).toBeVisible();
  await toggle.click();

  const first = banner.getByTestId('return-credit-row-201');
  const second = banner.getByTestId('return-credit-row-202');
  await expect(first.locator('input')).toHaveValue('100.00');
  await expect(second.locator('input')).toHaveValue('200.00');
  await expect(first).toContainText('مرتجع الفاتورة الأولى');
  await expect(first).toContainText('01/12/2026');
  await expect(first).toContainText('100');
  await expect(banner.getByTestId('return-credit-row-900')).toHaveCount(0);

  await page.screenshot({ path: `${SHOTS}/m6g2-credit-banner.png`, fullPage: true });
});

test('b) «خصّص» على الأول ⇒ POST بالجسم الصحيح وtoast النجاح وطلب surplus ثانٍ', async ({ page }) => {
  const { requests } = await openInvoice(page);
  const banner = page.getByTestId('purchase-return-credit-banner');
  await expect(banner).toBeVisible();
  await banner.getByTestId('return-credit-allocate-toggle').click();

  const first = banner.getByTestId('return-credit-row-201');
  await expect(first.locator('input')).toHaveValue('100.00');
  const surplusBefore = requests.surplus;
  const invoiceGetsBefore = requests.invoiceGets;

  await first.getByRole('button', { name: 'خصّص' }).click();

  await expect.poll(() => requests.allocate.length).toBe(1);
  expect(requests.allocate[0]).toEqual({ invoice_id: INVOICE_ID, amount: '100.00' });
  await expect(
    page.getByText('خُصِّص 100 من مرتجع الفاتورة الأولى على هذه الفاتورة.', { exact: true }),
  ).toBeVisible();
  await expect.poll(() => requests.surplus).toBeGreaterThan(surplusBefore);
  await expect.poll(() => requests.invoiceGets).toBeGreaterThan(invoiceGetsBefore);
  await expect(banner.getByTestId('return-credit-row-201')).toHaveCount(0);
  await expect(banner).toContainText('250');
});

test('c) مبلغ 500 في حقل الأول ⇒ تحقّق محلي بلا POST، ثم 50 يرسل مرة واحدة بجسم 50.00', async ({ page }) => {
  const { requests } = await openInvoice(page);
  const banner = page.getByTestId('purchase-return-credit-banner');
  await expect(banner).toBeVisible();
  await banner.getByTestId('return-credit-allocate-toggle').click();

  const first = banner.getByTestId('return-credit-row-201');
  await first.locator('input').fill('500');
  await expect(
    first.getByText('المبلغ يتجاوز الرصيد المفتوح للمرتجع (100).', { exact: true }),
  ).toBeVisible();
  await expect(first.getByRole('button', { name: 'خصّص' })).toBeDisabled();
  await first.getByRole('button', { name: 'خصّص' }).click({ force: true });
  await first.locator('input').fill('50');
  await first.getByRole('button', { name: 'خصّص' }).click();
  await expect.poll(() => requests.allocate.length).toBe(1);
  expect(requests.allocate[0]).toEqual({ invoice_id: INVOICE_ID, amount: '50.00' });
  expect(requests.allocate.length).toBe(1);
});

test('f) رفض الخادم يظهر بنصّه حين يتغيّر متبقّي الفاتورة بعد التحميل ولا تتغيّر الصفوف', async ({ page }) => {
  const { requests, invoice } = await openInvoice(page);
  const banner = page.getByTestId('purchase-return-credit-banner');
  await expect(banner).toBeVisible();
  invoice.remaining_balance = '50.00';

  await banner.getByTestId('return-credit-allocate-toggle').click();
  const first = banner.getByTestId('return-credit-row-201');
  await expect(first.locator('input')).toHaveValue('100.00');
  await first.getByRole('button', { name: 'خصّص' }).click();
  await expect.poll(() => requests.allocate.length).toBe(1);
  expect(requests.allocate[0]).toEqual({ invoice_id: INVOICE_ID, amount: '100.00' });

  const message = `مبلغ التخصيص (100.00) يتجاوز المتبقّي على فاتورة الشراء #${INVOICE_NUMBER} (50.00).`;
  await expect(page.getByText(message, { exact: true })).toBeVisible();
  await expect(banner).toContainText('350');
  await expect(banner.getByTestId('return-credit-row-201')).toHaveCount(1);
  await expect(banner.getByTestId('return-credit-row-202')).toHaveCount(1);
  await expect(banner.getByTestId('return-credit-row-201').locator('input')).toHaveValue('100.00');
  await expect(banner.getByTestId('return-credit-row-202').locator('input')).toHaveValue('200.00');
});

test('g) فاتورة EUR: الشريط بعملة اليورو وحدها وجملة عدم الدعم بلا زرّ', async ({ page }) => {
  await openInvoice(page, {
    currencyCode: 'EUR',
    exchangeRate: '3.90',
    rows: [
      {
        source: 'purchase_return',
        id: 301,
        label: 'مرتجع شيكل',
        date: '2026-12-01',
        amount: '100.00',
        unallocated: '100.00',
        currency: 1,
        currency_code: 'ILS',
        exchange_rate: '1',
      },
      {
        source: 'purchase_return',
        id: 302,
        label: 'مرتجع يورو',
        date: '2026-12-02',
        amount: '50.00',
        unallocated: '50.00',
        currency: 2,
        currency_code: 'EUR',
        exchange_rate: '1',
      },
    ],
  });
  const banner = page.getByTestId('purchase-return-credit-banner');
  await expect(banner).toBeVisible();
  await expect(banner).toContainText('50');
  await expect(banner).toContainText('(1 مرتجع)');
  await expect(banner).not.toContainText('150');
  await expect(banner).not.toContainText('100');
  await expect(banner).toContainText('التخصيص على فاتورةٍ بعملة أجنبية غير مدعوم بعد.');
  await expect(banner.getByTestId('return-credit-allocate-toggle')).toHaveCount(0);
});

test('d) بلا صفوف purchase_return (فقط سند صرف) ⇒ لا شريط', async ({ page }) => {
  const { requests } = await openInvoice(page, {
    rows: defaultSurplusRows().filter((row) => row.source !== 'purchase_return'),
  });
  await page.waitForLoadState('networkidle');
  await expect(page.getByTestId('purchase-return-credit-banner')).toHaveCount(0);
  expect(requests.surplus).toBeGreaterThan(0);
  await page.screenshot({ path: `${SHOTS}/m6g2-no-banner.png`, fullPage: true });
});

test('e) مسودة برصيد مفتوح ⇒ الشريط وجملة «بعد ترحيلها» ولا زرّ', async ({ page }) => {
  await openInvoice(page, { isPosted: false });
  const banner = page.getByTestId('purchase-return-credit-banner');
  await expect(banner).toBeVisible();
  await expect(banner).toContainText('يمكن تخصيصه على هذه الفاتورة بعد ترحيلها.');
  await expect(banner.getByTestId('return-credit-allocate-toggle')).toHaveCount(0);
  await expect(banner.getByRole('button', { name: 'خصّص على هذه الفاتورة' })).toHaveCount(0);
});

test('h) تغيير عملة المسودّة من ILS إلى USD: الشريط يختفي', async ({ page }) => {
  await openInvoice(page, {
    isPosted: false,
    rows: defaultSurplusRows().filter((row) => row.source === 'purchase_return'),
  });
  const banner = page.getByTestId('purchase-return-credit-banner');
  await expect(banner).toBeVisible();
  await expect(banner).toContainText('350');

  await page.getByRole('button', { name: 'تحرير', exact: true }).click();
  const currencySelect = page.getByLabel('العملة');
  await expect(currencySelect).toHaveValue('ILS');
  await currencySelect.selectOption('USD');

  await expect(page.getByTestId('purchase-return-credit-banner')).toHaveCount(0);
});
