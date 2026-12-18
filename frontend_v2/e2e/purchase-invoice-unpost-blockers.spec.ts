/**
 * PRET-UNPOST-BLOCKER-LINKS — رفض إلغاء ترحيل فاتورة الشراء يعرض نصّ الخادم
 * وروابط المستندات المانعة المهيكلة (`blockers`).
 *
 * الـstub يطابق عقد الخادم الحقيقي: `POST logistics/purchase-invoices/:id/unpost/`
 * يردّ 400 بـ`{error, blockers}`، وبقية الـGET تردّ أشكالاً مطابقة أو فارغة.
 * حالتان منفصلتان كالترتيب الحقيقي للحرّاس: مرتجع إرسالية وحده، أو سند صرف وحده.
 */
import { expect, test, type Page } from '@playwright/test';

test.use({ serviceWorkers: 'block' });

const INVOICE_ID = 88;
const INVOICE_NUMBER = 'PINV-0088';

// صيغة `PurchaseInvoiceViewSet.unpost` عند وجود مرتجعات إرسالية نشطة.
const GOODS_RETURN_ERROR =
  `تعذّر التراجع عن ترحيل الفاتورة ${INVOICE_NUMBER}: توجد مرتجعات إرسالية مرتبطة بها ` +
  '(GRR-0005) — ألغِ المرحّل منها واحذف المسودات أولاً.';

// صيغة `guard_purchase_invoice_payments_before_unpost` عند وجود سند صرف مرحّل.
const SUPPLIER_PAYMENT_ERROR =
  `تعذّر إلغاء ترحيل فاتورة الشراء ${INVOICE_NUMBER}: توجد سندات صرف مرحّلة عليها ` +
  '(سند #12 (500.00)). ألغِ ترحيل هذه السندات (أو احذفها) أولاً ثم أعد المحاولة.';

interface UnpostResponse {
  error: string;
  blockers: Array<{ type: string; id: number; label: string }>;
}

const INVOICE = {
  id: INVOICE_ID,
  invoice_number: INVOICE_NUMBER,
  invoice_name: 'فاتورة موانع إلغاء الترحيل',
  invoice_date: '2026-07-01',
  partner: 4,
  partner_name: 'مورّد الموانع',
  currency: 1,
  currency_code: 'ILS',
  exchange_rate: 1,
  subtotal: 500,
  discount_amount: 0,
  tax_rate: 0,
  tax_amount: 0,
  grand_total: 500,
  invoice_type: 'local',
  status: 'completed',
  payment_type: 'credit',
  is_posted: true,
  is_return: false,
  is_local: true,
  return_mode: 'legacy_combined',
  ship_goods_on_post: true,
  receipt_status: 'not_received',
  receipt_status_display: 'غير مستلمة',
  amount_paid: 0,
  remaining_balance: 500,
  payment_status: 'unpaid',
  payment_status_display: 'غير مدفوعة',
  fees_total: '0',
  payable_total: '500',
  items: [],
  fees: [],
  payment_details: [],
  supplier_balance_current: '500',
  created_at: '2026-07-01T00:00:00Z',
  updated_at: '2026-07-01T00:00:00Z',
};

type Calls = { unpost: number };

const openInvoice = async (page: Page, unpostResponse: UnpostResponse): Promise<Calls> => {
  const calls: Calls = { unpost: 0 };
  await page.addInitScript((userId) => {
    localStorage.setItem('token', 'pret-ubl-token');
    localStorage.setItem('userId', userId);
    localStorage.setItem('tenantId', '1');
    localStorage.setItem('ktra_ui_mode::1', 'advanced');
  }, 'pret-ubl-user');
  // على مستوى السياق كي تغطّي التبويب الجديد الذي يفتحه الرابط.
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

    if (method === 'GET' && path.endsWith('/hr/users/pret-ubl-user/')) {
      return json({
        id: 'pret-ubl-user',
        name: 'مختبِر موانع إلغاء الترحيل',
        role: 'manager',
        email: 'pret-ubl@example.test',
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
          CompanyName: 'شركة موانع إلغاء الترحيل',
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
        permissions: [
          'purchase.invoice.view',
          'purchase.invoice.create',
          'purchase.invoice.edit',
          'purchase.invoice.post',
          'purchase.invoice.unpost',
          'purchase.payment.create',
        ],
      });
    }
    if (method === 'POST' && path.endsWith(`/logistics/purchase-invoices/${INVOICE_ID}/unpost/`)) {
      calls.unpost += 1;
      return json(unpostResponse, 400);
    }
    if (method === 'GET' && path.endsWith(`/partners/4/surplus/`)) {
      return json({ rows: [] });
    }
    if (method === 'GET' && path.endsWith(`/purchase-invoices/${INVOICE_ID}/`)) {
      return json(INVOICE);
    }
    if (method === 'GET' && path.endsWith('/purchase-invoices/next-number/')) {
      return json({ invoice_number: 'PINV-0089' });
    }
    if (method === 'GET' && path.endsWith('/logistics/purchase-invoices/')) {
      return json({ count: 1, results: [INVOICE] });
    }
    if (method === 'GET') return json([]);
    return json({ detail: 'Method not allowed' }, 405);
  });
  await page.goto(`/purchase-invoices/${INVOICE_ID}`);
  await expect(page.getByText(INVOICE_NUMBER).first()).toBeVisible({ timeout: 20000 });
  return calls;
};

const rejectUnpost = async (page: Page, calls: Calls): Promise<void> => {
  await page.getByRole('button', { name: 'تراجع عن الترحيل' }).first().click();
  const dialog = page.getByRole('alertdialog');
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: 'متابعة' }).click();
  await expect.poll(() => calls.unpost).toBe(1);
};

test('رفض إلغاء الترحيل بمرتجع إرسالية يعرض نصّه ويفتح رابط GRR في تبويب جديد', async ({ page }) => {
  const calls = await openInvoice(page, {
    error: GOODS_RETURN_ERROR,
    blockers: [{ type: 'GOODS_RETURN', id: 5, label: 'GRR-0005' }],
  });
  await rejectUnpost(page, calls);

  const banner = page.locator('.ktra-banner--err');
  await expect(banner).toContainText(GOODS_RETURN_ERROR);
  const block = banner.getByTestId('unpost-blocker-links');
  await expect(block).toBeVisible();
  await expect(block).toContainText('المستندات المانعة:');

  const links = block.getByRole('link');
  await expect(links).toHaveCount(1);
  await expect(links.nth(0)).toHaveText('GRR-0005');
  await expect(links.nth(0)).toHaveAttribute('href', '/goods-returns/5');

  const [popup] = await Promise.all([
    page.context().waitForEvent('page'),
    links.nth(0).click(),
  ]);
  await popup.waitForURL((url) => url.pathname === '/goods-returns/5', { timeout: 15000 });
  const target = new URL(popup.url());
  expect(target.pathname).toBe('/goods-returns/5');
  expect(new URL(page.url()).pathname).toBe(`/purchase-invoices/${INVOICE_ID}`);
  await popup.close();
});

test('رفض إلغاء الترحيل بسند مورد يعرض نصّه ويفتح رابط السند في تبويب جديد', async ({ page }) => {
  const calls = await openInvoice(page, {
    error: SUPPLIER_PAYMENT_ERROR,
    blockers: [{ type: 'SUPPLIER_PAYMENT', id: 12, label: 'سند #12' }],
  });
  await rejectUnpost(page, calls);

  const banner = page.locator('.ktra-banner--err');
  await expect(banner).toContainText(SUPPLIER_PAYMENT_ERROR);
  const block = banner.getByTestId('unpost-blocker-links');
  await expect(block).toBeVisible();

  const links = block.getByRole('link');
  await expect(links).toHaveCount(1);
  await expect(links.nth(0)).toHaveText('سند #12');
  await expect(links.nth(0)).toHaveAttribute('href', '/supplier-payments?payment_id=12');

  const [popup] = await Promise.all([
    page.context().waitForEvent('page'),
    links.nth(0).click(),
  ]);
  await popup.waitForURL(
    (url) => url.pathname === '/supplier-payments' && url.searchParams.get('payment_id') === '12',
    { timeout: 15000 },
  );
  const target = new URL(popup.url());
  expect(target.pathname).toBe('/supplier-payments');
  expect(target.searchParams.get('payment_id')).toBe('12');
  await expect(page).toHaveURL(`/purchase-invoices/${INVOICE_ID}`);
  await popup.close();
});
