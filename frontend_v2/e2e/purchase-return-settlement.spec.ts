/**
 * PRET-M6f — لوحة تسوية مرتجع الفاتورة (`return_mode='invoice'` المرحّل).
 *
 * الـstub يطابق الخادم شكلاً: `logistics/purchase-invoices/{id}/` بثلاثة أفعال
 * (`return-allocation-targets` GET · `allocate-return` POST · `deallocate-return`
 * POST) بنفس حمولة `_return_allocation_payload`، والرفض 400 `{"error"}` ونقص
 * الصلاحية 403 `{"detail"}`. مرتجع 95: قيمة 100، مخصَّص 60 على الأصلية PI-88،
 * مفتوح 40، هدف PI-91 متبقّيه 250.
 */
import { expect, test, type Page } from '@playwright/test';

test.use({ serviceWorkers: 'block' });

const SHOTS = 'e2e/purchase-return-split-shots';

const ALL_PERMS = [
  'purchase.invoice.view',
  'purchase.invoice.create',
  'purchase.invoice.edit',
  'purchase.invoice.post',
  'purchase.payment.create',
  'sales.payment.create',
];

type AllocationRow = {
  allocation_id: number;
  invoice_id: number;
  invoice_number: string;
  amount: string;
  is_original: boolean;
};

type TargetRow = {
  id: number;
  invoice_number: string;
  invoice_date: string | null;
  remaining: string;
};

type SettlementPayload = {
  open_balance: string;
  allocations: AllocationRow[];
  targets: TargetRow[];
  settlement: {
    total: string;
    allocated: string;
    refunded: string;
    open_balance: string;
    status: 'settled' | 'partially_settled' | 'unsettled';
  } | null;
};

const initialPayload = (): SettlementPayload => ({
  open_balance: '40.00',
  allocations: [
    {
      allocation_id: 7,
      invoice_id: 88,
      invoice_number: 'PI-88',
      amount: '60.00',
      is_original: true,
    },
  ],
  targets: [
    {
      id: 91,
      invoice_number: 'PI-91',
      invoice_date: '2026-11-02',
      remaining: '250.00',
    },
  ],
  settlement: {
    total: '100.00',
    allocated: '60.00',
    refunded: '0.00',
    open_balance: '40.00',
    status: 'partially_settled',
  },
});

const recompute = (payload: SettlementPayload, refundedExtra = 0): void => {
  const s = payload.settlement!;
  const allocated = payload.allocations.reduce((sum, a) => sum + Number(a.amount), 0);
  const refunded = Number(s.refunded) + refundedExtra;
  const total = Number(s.total);
  const open = Math.max(0, Math.round((total - allocated - refunded) * 100) / 100);
  const status = open === 0
    ? 'settled'
    : allocated + refunded === 0
      ? 'unsettled'
      : 'partially_settled';
  payload.settlement = {
    total: total.toFixed(2),
    allocated: allocated.toFixed(2),
    refunded: refunded.toFixed(2),
    open_balance: open.toFixed(2),
    status,
  };
  payload.open_balance = open.toFixed(2);
};

const parseInvoiceId = (value: unknown): number | null => {
  if (
    typeof value === 'boolean'
    || (typeof value === 'number' && !Number.isInteger(value))
    || value === null
    || value === undefined
  ) {
    return null;
  }
  if (typeof value === 'number') return value;
  if (typeof value !== 'string') return null;
  const text = value.trim();
  if (!/^[+-]?\d+$/.test(text)) return null;
  const parsed = Number(text);
  return Number.isSafeInteger(parsed) ? parsed : null;
};

const parsePositiveAmount = (value: unknown): number | string => {
  const invalid = 'مبلغ التخصيص يجب أن يكون رقماً صالحاً.';
  if (typeof value === 'boolean' || value === null || value === undefined) return invalid;
  if (typeof value !== 'string' && typeof value !== 'number') return invalid;
  const text = typeof value === 'string' ? value.trim() : String(value);
  if (text === '') return invalid;
  if (typeof value === 'string' && !/^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$/.test(text)) {
    return invalid;
  }
  const parsed = Number(text);
  if (!Number.isFinite(parsed)) return invalid;
  const amountCents = Math.round(parsed * 100);
  if (amountCents <= 0) return 'مبلغ التخصيص يجب أن يكون أكبر من صفر.';
  return amountCents / 100;
};

const SURPLUS_ROWS = [
  {
    source: 'supplier_payment',
    id: 1,
    label: 'سند صرف #1',
    date: '2026-10-01',
    amount: '30.00',
    unallocated: '30.00',
    currency: 1,
    currency_code: 'ILS',
    exchange_rate: '1',
  },
  {
    source: 'purchase_return',
    id: 95,
    label: 'مرتجع فاتورة PRET-0095',
    date: '2026-12-11',
    amount: '100.00',
    unallocated: '40.00',
    currency: 1,
    currency_code: 'ILS',
    exchange_rate: '1',
  },
];

interface OpenOptions {
  permissions?: string[];
  role?: string;
  isPosted?: boolean;
  returnMode?: 'invoice' | 'legacy_combined';
  allocateError?: string | null;
  allocateDelayMs?: number;
}

interface Requests {
  targets: number;
  invoiceGets: number;
  allocate: Array<Record<string, unknown>>;
  deallocate: Array<Record<string, unknown>>;
  payments: Array<Record<string, unknown>>;
}

const RETURN_INVOICE = (opts: OpenOptions) => ({
  id: 95,
  invoice_number: 'PRET-0095',
  invoice_name: 'مرتجع فاتورة',
  invoice_date: '2026-12-11',
  partner: 4,
  partner_name: 'مورد الاختبار',
  currency: 1,
  currency_code: 'ILS',
  exchange_rate: 1,
  subtotal: 100,
  discount_amount: 0,
  tax_rate: 0,
  tax_amount: 0,
  grand_total: 100,
  invoice_type: 'local',
  status: 'completed',
  payment_type: 'credit',
  is_posted: opts.isPosted ?? true,
  is_return: true,
  return_mode: opts.returnMode ?? 'invoice',
  original_invoice: 88,
  original_invoice_number: 'PI-88',
  ship_goods_on_post: true,
  receipt_status: 'not_received',
  receipt_status_display: 'غير مستلمة',
  amount_paid: 60,
  remaining_balance: 40,
  payment_status: 'partially_paid',
  payment_status_display: 'مدفوعة جزئياً',
  fees_total: '0',
  payable_total: '100',
  supplier_balance_current: '40',
  items: [
    {
      id: 951,
      product: 71,
      product_name: 'منتج الاختبار',
      name: 'منتج الاختبار',
      quantity: '1.0000',
      received_quantity: '0.0000',
      remaining_quantity: '1.0000',
      unit_price: '100.0000',
      total_price: '100.00',
      return_of_item: 501,
      serials: [],
    },
  ],
  fees: [],
  payment_details: [],
  created_at: '2026-12-11T00:00:00Z',
  updated_at: '2026-12-11T00:00:00Z',
});

async function openInvoice(page: Page, opts: OpenOptions = {}) {
  const role = opts.role ?? 'manager';
  const permissions = opts.permissions ?? ALL_PERMS;
  const requests: Requests = { targets: 0, invoiceGets: 0, allocate: [], deallocate: [], payments: [] };
  const payload = initialPayload();

  await page.addInitScript(() => {
    localStorage.setItem('token', 'pret-m6f-token');
    localStorage.setItem('userId', 'pret-m6f-user');
    localStorage.setItem('tenantId', '1');
    localStorage.setItem('ktra_ui_mode::1', 'advanced');
  });

  await page.route('**/*', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const isApi = url.port === '8000' || url.pathname.startsWith('/api/');
    if (!isApi) return route.continue();
    const method = request.method();
    const json = (body: unknown, status = 200) => route.fulfill({
      status, contentType: 'application/json', body: JSON.stringify(body),
    });
    const path = url.pathname;

    if (path.endsWith('/hr/users/pret-m6f-user/')) {
      return json({
        id: 'pret-m6f-user', name: 'مختبِر تسوية المرتجع', role,
        email: 'pret-m6f@example.test', employmentStatus: 'active',
        isApproved: true, isEmailVerified: true,
      });
    }
    if (path.endsWith('/tenants/companies/my-companies/')) {
      return json([{
        id: 1,
        tenant: {
          TenantID: 1, CompanyName: 'شركة الاختبار', SubscriptionPlan: 'basic',
          Status: 'active', CreatedAt: '2026-01-01T00:00:00Z', import_enabled: false,
        },
        role, is_default: true, created_at: '2026-01-01T00:00:00Z',
        can_access_import: false,
      }]);
    }
    if (path.endsWith('/permissions/me/')) {
      return json({
        role, is_manager: role === 'manager', modules: {}, ui_mode: 'advanced',
        permissions,
      });
    }
    if (path.endsWith('/health/')) {
      return route.fulfill({ status: 200, contentType: 'text/plain', body: 'OK' });
    }
    if (path.endsWith('/logistics/purchase-settings/current/')) {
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
    if (path.endsWith('/sales/settings/current/')) {
      return json({ default_cash_account: 5, auto_post_payments: true });
    }
    if (path.endsWith('/accounting/accounts/')) {
      return json([{ id: 5, code: '1010', name: 'الصندوق', account_type: 'Asset', is_active: true }]);
    }
    if (path.endsWith('/accounting/currencies/')) {
      return json([{ CurrencyID: 1, Code: 'ILS', Name: 'شيكل', IsBaseCurrency: true }]);
    }
    if (path.endsWith('/sales/reports/aging/')) return json([]);
    if (path.endsWith('/partners/4/payment-defaults/')) {
      return json({ selected_bank_account: null });
    }
    if (path.endsWith('/partners/4/balance/')) {
      return json({ partner: 4, is_creditor: true, open_balance: '40.00' });
    }
    if (path.endsWith('/partners/4/surplus/')) {
      return json({ rows: SURPLUS_ROWS });
    }
    if (path.endsWith('/sales/payments/') && method === 'POST') {
      if (!permissions.includes('sales.payment.create')) {
        return json({ detail: `صلاحية «إنشاء سند قبض» غير ممنوحة لدورك (${role}).` }, 403);
      }
      const body = JSON.parse(request.postData() || '{}');
      requests.payments.push(body);
      const sources = Array.isArray(body.refund_sources) ? body.refund_sources : [];
      const returnSource = sources.find(
        (s: { source?: string; id?: number }) => s.source === 'purchase_return' && s.id === 95,
      );
      if (returnSource && body.auto_post !== false && payload.settlement) {
        recompute(payload, Number(returnSource.amount || 0));
      }
      return json({ id: 501, auto_post_error: null });
    }
    if (path.endsWith('/logistics/purchase-invoices/95/return-allocation-targets/') && method === 'GET') {
      requests.targets += 1;
      return json(payload);
    }
    if (path.endsWith('/logistics/purchase-invoices/95/allocate-return/') && method === 'POST') {
      if (!permissions.includes('purchase.payment.create')) {
        return json({ detail: `صلاحية «إنشاء دفعات المشتريات» غير ممنوحة لدورك (${role}).` }, 403);
      }
      const body = JSON.parse(request.postData() || '{}');
      requests.allocate.push(body);
      if (opts.allocateDelayMs) {
        await new Promise((resolve) => setTimeout(resolve, opts.allocateDelayMs));
      }
      if (opts.allocateError) return json({ error: opts.allocateError }, 400);
      const invoiceId = parseInvoiceId(body.invoice_id);
      if (invoiceId === null) {
        return json({ error: 'معرّف فاتورة الشراء غير صالح.' }, 400);
      }
      const amount = parsePositiveAmount(body.amount);
      if (typeof amount === 'string') {
        return json({ error: amount }, 400);
      }
      const target = payload.targets.find((t) => t.id === invoiceId);
      if (!target) {
        return json({ error: `فاتورة الشراء #${invoiceId} غير موجودة في هذه الشركة.` }, 400);
      }
      const openCents = Math.round(Number(payload.settlement!.open_balance) * 100);
      if (Math.round(amount * 100) > openCents) {
        return json({
          error: `مبلغ التخصيص (${amount.toFixed(2)}) يتجاوز الرصيد المفتوح للمرتجع (${payload.settlement!.open_balance}).`,
        }, 400);
      }
      if (Math.round(amount * 100) > Math.round(Number(target.remaining) * 100)) {
        return json({
          error: `مبلغ التخصيص (${amount.toFixed(2)}) يتجاوز المتبقّي على فاتورة الشراء #${target.invoice_number} (${target.remaining}).`,
        }, 400);
      }
      const existing = payload.allocations.find((a) => a.invoice_id === target.id);
      if (existing) {
        existing.amount = (Number(existing.amount) + amount).toFixed(2);
      } else {
        payload.allocations.push({
          allocation_id: 8,
          invoice_id: target.id,
          invoice_number: target.invoice_number,
          amount: amount.toFixed(2),
          is_original: false,
        });
      }
      target.remaining = (Number(target.remaining) - amount).toFixed(2);
      recompute(payload);
      return json(payload);
    }
    if (path.endsWith('/logistics/purchase-invoices/95/deallocate-return/') && method === 'POST') {
      if (!permissions.includes('purchase.payment.create')) {
        return json({ detail: `صلاحية «إنشاء دفعات المشتريات» غير ممنوحة لدورك (${role}).` }, 403);
      }
      const body = JSON.parse(request.postData() || '{}');
      requests.deallocate.push(body);
      const allocationId = body.allocation_id;
      if (!Number.isInteger(allocationId)) {
        return json({ error: 'معرّف التخصيص غير صالح.' }, 400);
      }
      const index = payload.allocations.findIndex((a) => a.allocation_id === allocationId);
      if (index < 0) return json({ error: 'التخصيص غير موجود على هذا المرتجع.' }, 400);
      const [removed] = payload.allocations.splice(index, 1);
      const target = payload.targets.find((t) => t.id === removed.invoice_id);
      if (target) {
        target.remaining = (Number(target.remaining) + Number(removed.amount)).toFixed(2);
      }
      recompute(payload);
      return json(payload);
    }
    if (path.endsWith('/logistics/purchase-invoices/95/') && method === 'GET') {
      requests.invoiceGets += 1;
      return json(RETURN_INVOICE(opts));
    }
    if (path.endsWith('/logistics/purchase-invoices/')) {
      return json({ count: 1, results: [] });
    }
    return json([]);
  });

  await page.goto('/purchase-invoices/95');
  await expect(page.getByText('PRET-0095').first()).toBeVisible({ timeout: 20000 });
  return { requests, payload };
}

test('1) لوحة التسوية: الأرقام والحالة وحقل الهدف، ثم «خصّص» يرسل الجسم حرفياً ويحدّث إلى مسوّى', async ({ page }) => {
  const { requests } = await openInvoice(page);
  const panel = page.getByTestId('return-settlement-panel');
  await expect(panel).toBeVisible();

  await expect(page.getByTestId('return-settlement-status')).toHaveText('مسوّى جزئياً');
  await expect(page.getByTestId('return-settlement-open')).toHaveText('40');
  await expect(page.getByTestId('return-allocation-amount-91')).toHaveValue('40.00');
  await expect(panel).toContainText('PI-88');
  await expect(panel).toContainText('الأصلية');
  await expect(panel).toContainText('02/11/2026');

  await page.screenshot({ path: `${SHOTS}/m6f-1-before-allocation.png`, fullPage: true });

  const invoiceGetsBefore = requests.invoiceGets;
  await panel.getByRole('button', { name: 'خصّص' }).click();
  await expect.poll(() => requests.allocate.length).toBe(1);
  expect(requests.allocate[0]).toEqual({ invoice_id: 91, amount: '40.00' });

  await expect.poll(() => requests.invoiceGets).toBeGreaterThan(invoiceGetsBefore);
  await expect(page.getByTestId('return-settlement-status')).toHaveText('مسوّى');
  await expect(page.getByTestId('return-settlement-open')).toHaveText('0');
  await expect(panel.getByRole('button', { name: 'خصّص' })).toHaveCount(0);
  await expect(panel.getByRole('button', { name: 'استرداد' })).toHaveCount(0);
  await expect(panel.getByText('التخصيص على فاتورة أخرى')).toHaveCount(0);

  await page.screenshot({ path: `${SHOTS}/m6f-2-after-allocation.png`, fullPage: true });
});

test('2) مبلغ 41: رسالة تجاوز الرصيد المفتوح والزر معطَّل', async ({ page }) => {
  await openInvoice(page);
  const panel = page.getByTestId('return-settlement-panel');
  await expect(panel).toBeVisible();

  await page.getByTestId('return-allocation-amount-91').fill('41');
  await expect(
    panel.getByText('المبلغ يتجاوز الرصيد المفتوح للمرتجع (40).', { exact: true }),
  ).toBeVisible();
  await expect(panel.getByRole('button', { name: 'خصّص' })).toBeDisabled();
});

test('3) «فكّ»: إلغاء التأكيد لا يرسل، وتأكيده يرسل allocation_id حرفياً', async ({ page }) => {
  const { requests } = await openInvoice(page);
  const panel = page.getByTestId('return-settlement-panel');
  await expect(panel).toBeVisible();

  await panel.getByRole('button', { name: 'فكّ' }).click();
  const dialog = page.getByRole('alertdialog');
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText('سيعود المبلغ إلى الرصيد المفتوح للمرتجع.');
  await dialog.getByRole('button', { name: 'إلغاء' }).click();
  await expect(page.getByRole('alertdialog')).toHaveCount(0);
  await page.waitForTimeout(200);
  expect(requests.deallocate.length).toBe(0);

  await panel.getByRole('button', { name: 'فكّ' }).click();
  await expect(page.getByRole('alertdialog')).toBeVisible();
  const invoiceGetsBefore = requests.invoiceGets;
  await page
    .getByRole('alertdialog')
    .getByRole('button', { name: 'فكّ التخصيص' })
    .click();

  await expect.poll(() => requests.deallocate.length).toBe(1);
  expect(requests.deallocate[0]).toEqual({ allocation_id: 7 });
  await expect.poll(() => requests.invoiceGets).toBeGreaterThan(invoiceGetsBefore);
  await expect(panel.getByText('لا تخصيصات بعد.')).toBeVisible();
});

test('4) 400 من allocate: نصّ error حرفياً يظهر والحالة لا تتغيّر', async ({ page }) => {
  const message = 'مبلغ التخصيص (40.00) يتجاوز الرصيد المفتوح للمرتجع (30.00).';
  const { requests } = await openInvoice(page, { allocateError: message });
  const panel = page.getByTestId('return-settlement-panel');
  await expect(panel).toBeVisible();

  await panel.getByRole('button', { name: 'خصّص' }).click();
  await expect.poll(() => requests.allocate.length).toBe(1);
  await expect(page.getByText(message, { exact: true })).toBeVisible();

  await expect(page.getByTestId('return-settlement-status')).toHaveText('مسوّى جزئياً');
  await expect(page.getByTestId('return-settlement-open')).toHaveText('40');
  await expect(page.getByTestId('return-allocation-amount-91')).toHaveValue('40.00');
  await expect(panel).toContainText('PI-88');
});

test('5) «استرداد»: سند القبض بالمورد المقفَل واختيار المرتجع وحده، والحفظ يرسل refund_sources ثم يعيد تحميل اللوحة', async ({ page }) => {
  const { requests } = await openInvoice(page);
  const panel = page.getByTestId('return-settlement-panel');
  await expect(panel).toBeVisible();

  await panel.getByRole('button', { name: 'استرداد' }).click();
  await expect(page.getByRole('heading', { name: 'سند قبض (استرداد)' })).toBeVisible();

  const partnerField = page.getByLabel('الطرف *');
  await expect(partnerField).toHaveValue('مورد الاختبار');
  await expect(partnerField).toHaveAttribute('readonly', '');

  const surplus = page.getByTestId('refund-surplus-panel');
  await expect(surplus).toBeVisible();
  const returnRow = surplus.locator('tr', { hasText: 'مرتجع فاتورة PRET-0095' });
  const oldRow = surplus.locator('tr', { hasText: 'سند صرف #1' });
  await expect(returnRow.locator('input')).toHaveValue('40.00');
  await expect(oldRow.locator('input')).toHaveValue('');
  await expect(page.locator('[data-ktra-field="remaining-amount"]')).toHaveValue('40.00');

  await page.screenshot({ path: `${SHOTS}/m6f-3-refund-modal.png` });

  const targetsBefore = requests.targets;
  const invoiceGetsBefore = requests.invoiceGets;
  const modal = page
    .getByRole('heading', { name: 'سند قبض (استرداد)' })
    .locator('xpath=ancestor::div[contains(@class,"max-w-[780px]")]');
  const saveBtn = modal.getByRole('button', { name: 'حفظ وترحيل' });
  await expect(saveBtn).toBeEnabled();
  await saveBtn.click();

  await expect.poll(() => requests.payments.length).toBe(1);
  const body = requests.payments[0];
  expect(body.refund_sources).toEqual([
    { source: 'purchase_return', id: 95, amount: '40.00' },
  ]);
  expect(body.kind).toBe('receipt');
  expect(body.partner).toBe(4);

  await expect(page.getByRole('heading', { name: 'سند قبض (استرداد)' })).toHaveCount(0);
  await expect.poll(() => requests.targets).toBeGreaterThan(targetsBefore);
  await expect.poll(() => requests.invoiceGets).toBeGreaterThan(invoiceGetsBefore);
  await expect(page.getByTestId('return-settlement-status')).toHaveText('مسوّى');
  await expect(page.getByTestId('return-settlement-open')).toHaveText('0');
});

test('6) دور بلا purchase.payment.create ولا sales.payment.create: الأرقام ظاهرة بلا «خصّص» ولا «فكّ» ولا «استرداد»', async ({ page }) => {
  await openInvoice(page, { role: 'staff', permissions: ['purchase.invoice.view'] });
  const panel = page.getByTestId('return-settlement-panel');
  await expect(panel).toBeVisible();

  await expect(page.getByTestId('return-settlement-status')).toHaveText('مسوّى جزئياً');
  await expect(page.getByTestId('return-settlement-open')).toHaveText('40');
  await expect(panel).toContainText('PI-88');
  await expect(panel.getByRole('button', { name: 'خصّص' })).toHaveCount(0);
  await expect(panel.getByRole('button', { name: 'فكّ' })).toHaveCount(0);
  await expect(panel.getByRole('button', { name: 'استرداد' })).toHaveCount(0);
});

test('7أ) فاتورة مرتجع غير مرحّلة: لا لوحة ولا طلب return-allocation-targets', async ({ page }) => {
  const { requests } = await openInvoice(page, { isPosted: false });
  await page.waitForLoadState('networkidle');
  await expect(page.getByTestId('return-settlement-panel')).toHaveCount(0);
  expect(requests.targets).toBe(0);
});

test('7ب) مرتجع legacy_combined مرحّل: لا لوحة ولا طلب return-allocation-targets', async ({ page }) => {
  const { requests } = await openInvoice(page, { returnMode: 'legacy_combined' });
  await page.waitForLoadState('networkidle');
  await expect(page.getByTestId('return-settlement-panel')).toHaveCount(0);
  expect(requests.targets).toBe(0);
});

test('8) حارس الضغط المزدوج على «خصّص»: ضغطتان متزامنتان ⇒ طلب POST واحد', async ({ page }) => {
  const { requests } = await openInvoice(page, { allocateDelayMs: 250 });
  const panel = page.getByTestId('return-settlement-panel');
  await expect(panel).toBeVisible();
  const allocateBtn = panel.getByRole('button', { name: 'خصّص' });
  await expect(allocateBtn).toBeEnabled();

  await allocateBtn.evaluate((el) => {
    (el as HTMLButtonElement).click();
    (el as HTMLButtonElement).click();
  });
  await expect(allocateBtn).toBeDisabled();
  await expect.poll(() => requests.allocate.length).toBe(1);
  await expect(page.getByTestId('return-settlement-status')).toHaveText('مسوّى');
  await page.waitForTimeout(100);
  expect(requests.allocate.length).toBe(1);
});
