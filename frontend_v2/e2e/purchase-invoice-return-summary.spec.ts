/**
 * PRET-M6f2 — ملخّص المرتجعات على فاتورة الشراء الأصلية (واجهة فقط).
 *
 * الـstub يردّ حقول العقد نصوصاً كما يرسلها الخادم (`logistics/serializers/invoices.py`):
 * `returns_total`، `net_payable`، `returns_allocated`، `due_from_supplier`،
 * `refunded_total`، `cash_paid`، `applied_credit`، `payable_total`، `amount_paid`،
 * `remaining_balance`. وأي طلب كتابة غير متوقّع يردّ 405.
 */
import { expect, test, type Page } from '@playwright/test';

test.use({ serviceWorkers: 'block' });

const INVOICE = (overrides: Record<string, unknown> = {}) => ({
  id: 96, invoice_number: 'PINV-0096', invoice_name: 'فاتورة ملخّص المرتجع',
  invoice_date: '2026-07-01',
  partner: 4, partner_name: 'مورّد الملخّص',
  currency: 1, currency_code: 'ILS', exchange_rate: 1,
  subtotal: 464, discount_amount: 0, tax_rate: 0, tax_amount: 0,
  grand_total: 464, invoice_type: 'local', status: 'completed',
  payment_type: 'credit',
  is_posted: true, is_return: false, is_local: true,
  journal_id_display: 902,
  receipt_status: 'not_received', receipt_status_display: 'غير مستلمة',
  amount_paid: '464.00', remaining_balance: '0.00',
  payment_status: 'paid', payment_status_display: 'مدفوعة بالكامل',
  fees_total: '0', payable_total: '464.00',
  returns_total: '232.00', net_payable: '232.00',
  returns_allocated: '0.00', due_from_supplier: '232.00',
  refunded_total: '0.00',
  return_settlement: null,
  cash_paid: '464.00', applied_credit: '0.00',
  items: [], fees: [], payment_details: [],
  supplier_balance_current: '0.00',
  created_at: '2026-07-01T00:00:00Z', updated_at: '2026-07-01T00:00:00Z',
  ...overrides,
});

const openInvoice = async (page: Page, invoice: Record<string, unknown>) => {
  await page.addInitScript(() => {
    localStorage.setItem('token', 'pret-m6f2-token');
    localStorage.setItem('userId', 'pret-m6f2-user');
    localStorage.setItem('tenantId', '1');
    localStorage.setItem('ktra_ui_mode::1', 'advanced');
  });
  await page.route('**/*', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const isApi = url.port === '8000' || url.pathname.startsWith('/api/');
    if (!isApi) return route.continue();
    const json = (body: unknown, status = 200) => route.fulfill({
      status,
      contentType: 'application/json',
      body: JSON.stringify(body),
    });
    if (request.method() !== 'GET') {
      return json({ detail: 'Method not allowed' }, 405);
    }
    if (url.pathname.endsWith('/hr/users/pret-m6f2-user/')) {
      return json({
        id: 'pret-m6f2-user', name: 'مختبِر ملخّص المرتجع', role: 'manager',
        email: 'pret-m6f2@example.test', employmentStatus: 'active',
        isApproved: true, isEmailVerified: true,
      });
    }
    if (url.pathname.endsWith('/tenants/companies/my-companies/')) {
      return json([{
        id: 1,
        tenant: {
          TenantID: 1, CompanyName: 'شركة الملخّص', SubscriptionPlan: 'basic',
          Status: 'active', CreatedAt: '2026-01-01T00:00:00Z', import_enabled: false,
        },
        role: 'manager', is_default: true, created_at: '2026-01-01T00:00:00Z',
        can_access_import: false,
      }]);
    }
    if (url.pathname.endsWith('/permissions/me/')) {
      return json({
        role: 'manager', is_manager: true, modules: {}, ui_mode: 'advanced',
        permissions: [
          'purchase.invoice.view', 'purchase.invoice.create',
          'purchase.invoice.edit', 'purchase.invoice.post',
          'purchase.payment.create',
        ],
      });
    }
    if (/\/logistics\/purchase-invoices\/96\/$/.test(url.pathname)) {
      return json(invoice);
    }
    return json([]);
  });
  await page.goto('/purchase-invoices/96');
  await expect(page.getByText('PINV-0096').first()).toBeVisible({ timeout: 20000 });
};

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

test('الحالة 1 — مدفوعة 464 ومرتجع 232 مفتوح: المرتجعات والصافي ومستحق من المورد', async ({ page }) => {
  await openInvoice(page, INVOICE());
  const { metrics, totals, metricValue, totalValue } = sections(page);

  // الترويسة: بعد «إجمالي المستحق» تأتي «المرتجعات»، والمدفوع 464، وبدل المتبقي «مستحق من المورد».
  await expect(metricValue('إجمالي المستحق')).toHaveText('464 ILS');
  await expect(metrics.getByText('المرتجعات', { exact: true })).toBeVisible();
  await expect(metricValue('المرتجعات')).toHaveText('232 ILS');
  await expect(metricValue('المدفوع المرحّل')).toHaveText('464 ILS');
  await expect(metrics.getByText('مستحق من المورد', { exact: true })).toBeVisible();
  await expect(metricValue('مستحق من المورد')).toHaveText('232 ILS');
  await expect(metrics.getByText('المتبقي للدفع', { exact: true })).toHaveCount(0);

  // قائمة المجاميع: الإجمالي بلا emphasis، ثم المرتجعات والصافي، ثم المدفوع ومستحق من المورد.
  await expect(totalValue('المستحق للمورد')).toHaveText('464');
  await expect(totals.getByText('المستحق للمورد', { exact: true }).locator('xpath=..'))
    .not.toHaveClass(/border-t-2/);
  await expect(totals.getByText('المرتجعات', { exact: true })).toBeVisible();
  await expect(totalValue('المرتجعات')).toHaveText('232');
  await expect(totalValue('الصافي')).toHaveText('232');
  await expect(totals.getByText('الصافي', { exact: true }).locator('xpath=..'))
    .toHaveClass(/border-t-2/);
  await expect(totalValue('المدفوع المرحّل')).toHaveText('464');
  await expect(totalValue('مستحق من المورد')).toHaveText('232');
  await expect(totals.getByText('المتبقي للدفع', { exact: true })).toHaveCount(0);
  await expect(totals.getByText('المُسترد من المورد', { exact: true })).toHaveCount(0);
});

test('الحالة 2 — غير مدفوعة ومخصّص لها المرتجع كله: المدفوع 0 والمتبقي 232', async ({ page }) => {
  await openInvoice(page, INVOICE({
    amount_paid: '232.00',
    remaining_balance: '232.00',
    returns_total: '232.00',
    net_payable: '232.00',
    returns_allocated: '232.00',
    due_from_supplier: '0.00',
    payment_status: 'partially_paid',
    payment_status_display: 'مدفوعة جزئياً',
  }));
  const { metrics, totals, metricValue, totalValue } = sections(page);

  await expect(metricValue('المرتجعات')).toHaveText('232 ILS');
  await expect(metricValue('المدفوع المرحّل')).toHaveText('0 ILS');
  await expect(metricValue('المتبقي للدفع')).toHaveText('232 ILS');
  await expect(metrics.getByText('مستحق من المورد', { exact: true })).toHaveCount(0);

  await expect(totalValue('المرتجعات')).toHaveText('232');
  await expect(totalValue('الصافي')).toHaveText('232');
  await expect(totalValue('المدفوع المرحّل')).toHaveText('0');
  await expect(totalValue('المتبقي للدفع')).toHaveText('232');
  await expect(totals.getByText('مستحق من المورد', { exact: true })).toHaveCount(0);
});

test('بلا مرتجعات: لا المرتجعات ولا الصافي ولا مستحق من المورد', async ({ page }) => {
  await openInvoice(page, INVOICE({
    amount_paid: '0.00',
    remaining_balance: '464.00',
    returns_total: '0.00',
    net_payable: '464.00',
    returns_allocated: '0.00',
    due_from_supplier: '0.00',
    payment_status: 'unpaid',
    payment_status_display: 'غير مدفوعة',
  }));
  const { metrics, totals, metricValue, totalValue } = sections(page);

  await expect(metricValue('إجمالي المستحق')).toHaveText('464 ILS');
  await expect(metricValue('المدفوع المرحّل')).toHaveText('0 ILS');
  await expect(metricValue('المتبقي للدفع')).toHaveText('464 ILS');
  await expect(metrics.getByText('المرتجعات', { exact: true })).toHaveCount(0);
  await expect(metrics.getByText('مستحق من المورد', { exact: true })).toHaveCount(0);

  await expect(totalValue('المستحق للمورد')).toHaveText('464');
  await expect(totalValue('المدفوع المرحّل')).toHaveText('0');
  await expect(totalValue('المتبقي للدفع')).toHaveText('464');
  await expect(totals.getByText('المرتجعات', { exact: true })).toHaveCount(0);
  await expect(totals.getByText('الصافي', { exact: true })).toHaveCount(0);
  await expect(totals.getByText('مستحق من المورد', { exact: true })).toHaveCount(0);
});

test('غير مدفوعة ومرتجع غير مخصّص: المتبقي للدفع 464 ومستحق من المورد 232 معاً', async ({ page }) => {
  await openInvoice(page, INVOICE({
    amount_paid: '0.00',
    remaining_balance: '464.00',
    returns_total: '232.00',
    net_payable: '232.00',
    returns_allocated: '0.00',
    due_from_supplier: '232.00',
    payment_status: 'unpaid',
    payment_status_display: 'غير مدفوعة',
  }));
  const { metrics, totals, metricValue, totalValue } = sections(page);

  // الترويسة: المتبقي للدفع أولاً ثم مستحق من المورد مباشرةً، والمدفوع المرحّل 0.
  await expect(metricValue('المدفوع المرحّل')).toHaveText('0 ILS');
  await expect(metricValue('المتبقي للدفع')).toHaveText('464 ILS');
  await expect(metricValue('مستحق من المورد')).toHaveText('232 ILS');
  await expect(
    metrics.getByText('المتبقي للدفع', { exact: true }).locator('xpath=../following-sibling::div[1]')
      .getByText('مستحق من المورد', { exact: true }),
  ).toBeVisible();

  // قائمة المجاميع: المتبقي للدفع ثم مستحق من المورد مباشرةً.
  await expect(totalValue('المدفوع المرحّل')).toHaveText('0');
  await expect(totalValue('المتبقي للدفع')).toHaveText('464');
  await expect(totalValue('مستحق من المورد')).toHaveText('232');
  await expect(
    totals.getByText('المتبقي للدفع', { exact: true }).locator('xpath=../following-sibling::div[1]')
      .getByText('مستحق من المورد', { exact: true }),
  ).toBeVisible();
});

test('المُسترد من المورد: يظهر في المجاميع بين المرتجعات والصافي', async ({ page }) => {
  await openInvoice(page, INVOICE({
    refunded_total: '232.00',
    due_from_supplier: '0.00',
  }));
  const { metrics, totals, metricValue, totalValue } = sections(page);

  await expect(totalValue('المرتجعات')).toHaveText('232');
  await expect(totalValue('المُسترد من المورد')).toHaveText('232');
  await expect(totalValue('الصافي')).toHaveText('232');
  await expect(
    totals.getByText('المرتجعات', { exact: true }).locator('xpath=../following-sibling::div[1]')
      .getByText('المُسترد من المورد', { exact: true }),
  ).toBeVisible();
  await expect(
    totals.getByText('المُسترد من المورد', { exact: true }).locator('xpath=../following-sibling::div[1]')
      .getByText('الصافي', { exact: true }),
  ).toBeVisible();
  await expect(totals.getByText('مستحق من المورد', { exact: true })).toHaveCount(0);
  await expect(totalValue('المتبقي للدفع')).toHaveText('0');
  await expect(metrics.getByText('مستحق من المورد', { exact: true })).toHaveCount(0);
  await expect(metricValue('المتبقي للدفع')).toHaveText('0 ILS');
});
