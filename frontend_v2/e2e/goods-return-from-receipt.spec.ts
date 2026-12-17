/**
 * PRET-M6e1 — «مرتجع إرسالية» من شاشة عرض الإرسالية.
 *
 * الزرّ في رأس العرض يظهر لمن يملك `purchase.goods_return.create` ويوجد بندٌ
 * `returnable_quantity > 0`، والنافذة تبني سطورها من بنود الإرسالية والمستودعات
 * النشطة، وترسل POST logistics/goods-returns/ بالجسم المضبوط بلا invoice ولا
 * serials، وتعرض خطأ الخادم حرفياً داخل النافذة.
 *
 * الـstub يطابق الخادم شكلاً: إرسالية 40 ببندين (الأول quantity "4.0000" ·
 * returned_quantity "1.0000" · returnable_quantity "3.0000"، والثاني returnable "0.0000")،
 * ومستودعان نشطان، و201 بمستند `GoodsReturnSerializer` بـ`return_number: "GRR-0007"`،
 * وبعد الترحيل تعود تفاصيل الإرسالية بـ`returned_quantity: "3.0000"` و
 * `returnable_quantity: "1.0000"`.
 *
 * كميات الإرسالية في الـstub نصوصٌ عشرية بأربع منازل كما يردّها
 * `GoodsReceiptLineSerializer` ("4.0000" و"0.0000" …)، فلا يمرّ عرضٌ بلا
 * `formatQuantity`. وPOST الإنشاء يردّ 400 بنصّ الخادم لـ`lines` فارغة أو سطرٍ بلا مستودع.
 */
import { expect, test, type Page } from '@playwright/test';

test.use({ serviceWorkers: 'block' });

const SHOTS = 'e2e/purchase-return-split-shots';

const todayIso = () => {
  const now = new Date();
  return new Date(now.getTime() - now.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 10);
};

const BASE_LINES = [
  {
    id: 401,
    item: 91,
    item_name: 'إطار',
    product: 71,
    product_name: 'إطار',
    ordered_quantity: '4.0000',
    received_total: '4.0000',
    remaining_quantity: '0.0000',
    quantity: '4.0000',
    returned_quantity: '1.0000',
    returnable_quantity: '3.0000',
    unit_price: '100.0000',
    warehouse: 5,
    warehouse_name: 'الرئيسي',
  },
  {
    id: 402,
    item: 92,
    item_name: 'طنبور',
    product: 72,
    product_name: 'طنبور',
    ordered_quantity: '2.0000',
    received_total: '2.0000',
    remaining_quantity: '0.0000',
    quantity: '2.0000',
    returned_quantity: '2.0000',
    returnable_quantity: '0.0000',
    unit_price: '50.0000',
    warehouse: 5,
    warehouse_name: 'الرئيسي',
  },
];

const WAREHOUSES = [
  { id: 5, name: 'الرئيسي', is_default: true, is_active: true },
  { id: 6, name: 'الفرع', is_default: false, is_active: true },
];

const RECEIPT_BASE = {
  id: 40,
  receipt_number: 'GRN-0040',
  receipt_date: '2026-12-15',
  invoice: 33,
  invoice_number: 'INV-0033',
  partner: 4,
  partner_name: 'مورّد الإطارات',
  supplier_ref: '',
  is_standalone: false,
  doc_label: 'إرسالية شراء',
  auto_created: false,
  journal: null,
  notes: '',
  lines_count: 2,
  total_quantity: '7.0000',
  total_remaining: '0.0000',
  created_at: '2026-12-15T00:00:00Z',
  updated_at: '2026-12-15T00:00:00Z',
};

const ALL_PERMS = [
  'purchase.invoice.view',
  'purchase.goods_return.create',
  'purchase.goods_return.post',
];

interface OpenOptions {
  permissions?: string[];
  lines?: typeof BASE_LINES;
  postError?: { status: number; body: Record<string, unknown> };
  postDelayMs?: number;
  failWarehouses?: boolean;
}

async function openReceipt(page: Page, opts: OpenOptions = {}) {
  const permissions = opts.permissions ?? ALL_PERMS;
  const lines = opts.lines ?? BASE_LINES;
  const posts: Record<string, any>[] = [];
  let posted = false;
  let failWarehouses = opts.failWarehouses ?? false;

  await page.addInitScript(() => {
    localStorage.setItem('token', 'grr-token');
    localStorage.setItem('userId', 'grr-user');
    localStorage.setItem('tenantId', '1');
  });

  await page.route('**/*', async (route) => {
    const url = new URL(route.request().url());
    const isApi = url.port === '8000' || url.pathname.startsWith('/api/');
    if (!isApi) return route.continue();
    const json = (body: unknown, status = 200) => route.fulfill({
      status,
      contentType: 'application/json',
      body: JSON.stringify(body),
    });

    if (url.pathname.endsWith('/hr/users/grr-user/')) {
      return json({
        id: 'grr-user', name: 'مختبِر المرتجع', role: 'manager',
        email: 'grr@example.test', employmentStatus: 'active',
        isApproved: true, isEmailVerified: true,
      });
    }
    if (url.pathname.endsWith('/tenants/companies/my-companies/')) {
      return json([{
        id: 1,
        tenant: {
          TenantID: 1, CompanyName: 'شركة الإطارات', SubscriptionPlan: 'basic',
          Status: 'active', CreatedAt: '2026-01-01T00:00:00Z', import_enabled: false,
        },
        role: 'manager', is_default: true, created_at: '2026-01-01T00:00:00Z',
        can_access_import: false,
      }]);
    }
    if (url.pathname.endsWith('/permissions/me/')) {
      return json({
        role: 'manager', is_manager: true, modules: {}, ui_mode: 'advanced',
        permissions,
      });
    }
    if (url.pathname.endsWith('/logistics/purchase-settings/current/')) {
      return json({
        receipt_doc_label: 'إرسالية شراء',
        standalone_receipt_label: 'سند استلام',
        allow_standalone_receipt: true,
        allow_edit_receipt: true,
        receive_on_post: false,
      });
    }
    if (url.pathname.endsWith('/inventory/warehouses/')) {
      if (failWarehouses) {
        return json({ detail: 'تعذّر تحميل المستودعات من الخادم.' }, 500);
      }
      return json(WAREHOUSES);
    }
    if (/\/logistics\/goods-receipts\/40\/$/.test(url.pathname)) {
      const currentLines = posted
        ? lines.map((l) => (l.id === 401
          ? { ...l, returned_quantity: '3.0000', returnable_quantity: '1.0000' }
          : l))
        : lines;
      return json({ ...RECEIPT_BASE, lines: currentLines });
    }
    if (url.pathname.endsWith('/logistics/goods-receipts/')) {
      return json([{ ...RECEIPT_BASE, lines }]);
    }
    if (
      url.pathname.endsWith('/logistics/goods-returns/')
      && route.request().method() === 'POST'
    ) {
      const body = route.request().postDataJSON();
      posts.push(body);
      if (opts.postDelayMs) {
        await new Promise((resolve) => setTimeout(resolve, opts.postDelayMs));
      }
      if (typeof body.post !== 'boolean') {
        return json({ error: 'post يجب أن تكون true أو false.' }, 400);
      }
      if (body.post && !permissions.includes('purchase.goods_return.post')) {
        return json({
          detail: 'صلاحية «ترحيل مرتجع إرسالية» غير ممنوحة لدورك (staff).',
        }, 403);
      }
      if (!Array.isArray(body.lines) || body.lines.length === 0) {
        return json({ error: 'حدّد بنداً واحداً على الأقل لمرتجع الإرسالية.' }, 400);
      }
      const createdLine = body.lines[0];
      const sourceLine = lines.find((l) => l.id === createdLine.receipt_line);
      if (createdLine.warehouse == null && !sourceLine?.warehouse) {
        return json({
          error: `حدّد المستودع للبند «${sourceLine?.product_name ?? ''}».`,
        }, 400);
      }
      if (opts.postError) {
        return json(opts.postError.body, opts.postError.status);
      }
      if (body.post) posted = true;
      return json({
        id: 7,
        return_number: 'GRR-0007',
        return_date: body.return_date,
        status: body.post ? 'posted' : 'draft',
        invoice: 33,
        invoice_number: 'INV-0033',
        receipt: 40,
        receipt_number: 'GRN-0040',
        partner: 4,
        partner_name: 'مورّد الإطارات',
        journal: null,
        auto_created_by: null,
        notes: body.notes || '',
        lines_count: 1,
        total_quantity: createdLine.quantity || '0',
        created_at: '2026-12-16T00:00:00Z',
        updated_at: '2026-12-16T00:00:00Z',
        lines: [{
          id: 70,
          receipt_line: createdLine.receipt_line,
          item: 91,
          item_name: 'إطار',
          product: 71,
          product_name: 'إطار',
          warehouse: createdLine.warehouse ?? sourceLine?.warehouse,
          warehouse_name: createdLine.warehouse === 6 ? 'الفرع' : 'الرئيسي',
          quantity: createdLine.quantity || '0',
          clearing_unit_cost: null,
          serials: [],
          movement: null,
        }],
      }, 201);
    }
    return json([]);
  });

  await page.goto('/purchase-receipts');
  await expect(
    page.getByRole('button', { name: 'GRN-0040' }),
  ).toBeVisible({ timeout: 20000 });
  await page.getByRole('button', { name: 'GRN-0040' }).click();
  await expect(
    page.getByRole('columnheader', { name: 'قابل للإرجاع' }),
  ).toBeVisible({ timeout: 20000 });

  return {
    posts,
    setFailWarehouses: (value: boolean) => { failWarehouses = value; },
  };
}

test('العرض يعرض عمودَي «مرتجع إرسالياً» و«قابل للإرجاع» بالقيم المنسّقة', async ({ page }) => {
  await openReceipt(page);

  await expect(page.getByRole('columnheader', { name: 'مرتجع إرسالياً' })).toBeVisible();
  await expect(page.getByRole('columnheader', { name: 'قابل للإرجاع' })).toBeVisible();

  // الخادم يردّ "1.0000" و"3.0000"؛ المنسَّق «1» و«3» بلا أصفار، والخام ممنوع في الخلية.
  const first = page.locator('tbody tr', { hasText: 'إطار' }).first();
  await expect(first.locator('td').nth(5)).toHaveText('1');
  await expect(first.locator('td').nth(5)).not.toContainText('.0000');
  await expect(first.locator('td').nth(6)).toHaveText('3');
  await expect(first.locator('td').nth(6)).not.toContainText('3.0000');

  const second = page.locator('tbody tr', { hasText: 'طنبور' }).first();
  await expect(second.locator('td').nth(5)).toHaveText('2');
  await expect(second.locator('td').nth(5)).not.toContainText('.0000');
  await expect(second.locator('td').nth(6)).toHaveText('0');
  await expect(second.locator('td').nth(6)).not.toContainText('.0000');
});

test('create+post: الزرّ ظاهر، النافذة تعرض البند القابل وحده بكمية 3، والحفظ والترحيل يرسل الجسم المضبوط ويحدّث العرض', async ({ page }) => {
  const { posts } = await openReceipt(page);

  await expect(page.getByRole('button', { name: 'مرتجع إرسالية' })).toBeVisible();
  await page.screenshot({
    path: `${SHOTS}/01-view-columns-and-button.png`,
    fullPage: true,
  });

  await page.getByRole('button', { name: 'مرتجع إرسالية' }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();

  await expect(dialog.getByText('إطار', { exact: true })).toBeVisible();
  await expect(dialog.getByText('طنبور')).toHaveCount(0);
  const qty = dialog.locator('input[type="number"]');
  await expect(qty).toHaveValue('3');
  await expect(dialog.locator('select')).toHaveValue('5');

  await page.screenshot({
    path: `${SHOTS}/02-return-modal.png`,
    fullPage: true,
  });

  await qty.fill('2');
  await dialog.getByRole('button', { name: 'حفظ وترحيل' }).click();

  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toEqual({
    receipt: 40,
    return_date: todayIso(),
    post: true,
    lines: [{ receipt_line: 401, quantity: '2', warehouse: 5 }],
  });

  await expect(page.getByText('تم ترحيل مرتجع الإرسالية GRR-0007')).toBeVisible();
  await expect(dialog).toHaveCount(0);

  const first = page.locator('tbody tr', { hasText: 'إطار' }).first();
  await expect(first.locator('td').nth(5)).toHaveText('3');
  await expect(first.locator('td').nth(6)).toHaveText('1');
});

test('create وحدها بلا post: «حفظ وترحيل» غائب و«حفظ كمسودة» يرسل post:false', async ({ page }) => {
  const { posts } = await openReceipt(page, {
    permissions: ['purchase.invoice.view', 'purchase.goods_return.create'],
  });

  await page.getByRole('button', { name: 'مرتجع إرسالية' }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();

  await expect(dialog.getByRole('button', { name: 'حفظ وترحيل' })).toHaveCount(0);
  await dialog.getByRole('button', { name: 'حفظ كمسودة' }).click();

  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toEqual({
    receipt: 40,
    return_date: todayIso(),
    post: false,
    lines: [{ receipt_line: 401, quantity: '3', warehouse: 5 }],
  });
  await expect(page.getByText('حُفظ مرتجع الإرسالية GRR-0007 كمسودة')).toBeVisible();
});

test('بلا صلاحية create: الزرّ غائب', async ({ page }) => {
  await openReceipt(page, { permissions: ['purchase.invoice.view'] });

  await expect(page.getByRole('button', { name: 'مرتجع إرسالية' })).toHaveCount(0);
});

test('كل البنود returnable "0": الزرّ غائب', async ({ page }) => {
  const lines = BASE_LINES.map((l) => ({
    ...l,
    returned_quantity: l.quantity,
    returnable_quantity: '0.0000',
  }));
  await openReceipt(page, { lines });

  await expect(page.getByRole('button', { name: 'مرتجع إرسالية' })).toHaveCount(0);
});

test('400 error: النصّ الحرفي ظاهر داخل النافذة والنافذة تبقى مفتوحة بقيمها', async ({ page }) => {
  const serverError =
    'لا يمكن إرجاع 3 من المنتج «إطار» من مستودع «الرئيسي» — الرصيد المتاح في المستودع: 1.';
  const { posts } = await openReceipt(page, {
    postError: { status: 400, body: { error: serverError } },
  });

  await page.getByRole('button', { name: 'مرتجع إرسالية' }).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByRole('button', { name: 'حفظ وترحيل' }).click();

  await expect.poll(() => posts.length).toBe(1);
  await expect(dialog).toBeVisible();
  await expect(dialog.getByText(serverError, { exact: true })).toBeVisible();
  await expect(dialog.locator('input[type="number"]')).toHaveValue('3');

  await page.screenshot({
    path: `${SHOTS}/03-server-error-literal.png`,
    fullPage: true,
  });
});

test('403 detail: النصّ الحرفي ظاهر داخل النافذة', async ({ page }) => {
  const detail = 'صلاحية «ترحيل مرتجع إرسالية» غير ممنوحة لدورك (staff).';
  await openReceipt(page, {
    postError: { status: 403, body: { detail } },
  });

  await page.getByRole('button', { name: 'مرتجع إرسالية' }).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByRole('button', { name: 'حفظ وترحيل' }).click();

  await expect(dialog).toBeVisible();
  await expect(dialog.getByText(detail, { exact: true })).toBeVisible();
});

test('Esc يغلق النافذة', async ({ page }) => {
  await openReceipt(page);

  await page.getByRole('button', { name: 'مرتجع إرسالية' }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
});

test('أثناء الحفظ: زرّ الإغلاق X معطّل كزرّ «إلغاء»، ثم يُفعَّل بعد ردّ الخطأ وتبقى النافذة', async ({ page }) => {
  const { posts } = await openReceipt(page, {
    postDelayMs: 600,
    postError: { status: 400, body: { error: 'رفض الخادم الحفظ.' } },
  });

  await page.getByRole('button', { name: 'مرتجع إرسالية' }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  const closeBtn = dialog.getByRole('button', { name: 'إغلاق' });
  await expect(closeBtn).toBeEnabled();

  await dialog.getByRole('button', { name: 'حفظ وترحيل' }).click();
  await expect.poll(() => posts.length).toBe(1);
  await expect(closeBtn).toBeDisabled();
  await expect(dialog.getByRole('button', { name: 'إلغاء' })).toBeDisabled();

  await expect(dialog.getByText('رفض الخادم الحفظ.', { exact: true })).toBeVisible();
  await expect(closeBtn).toBeEnabled();
  await expect(dialog).toBeVisible();
});

test('فشل جلب المستودعات: شريط الخطأ وزرّ «إعادة المحاولة» وحدهما، ثم الملء بعد الإصلاح', async ({ page }) => {
  const { setFailWarehouses } = await openReceipt(page, { failWarehouses: true });

  await page.getByRole('button', { name: 'مرتجع إرسالية' }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  await expect(
    dialog.getByText('تعذّر تحميل المستودعات من الخادم.', { exact: true }),
  ).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'إعادة المحاولة' })).toBeVisible();
  await expect(dialog.getByText(/لا توجد مستودعات نشطة/)).toHaveCount(0);
  await expect(dialog.getByText(/لا توجد بنود/)).toHaveCount(0);
  await expect(dialog.getByRole('button', { name: 'حفظ كمسودة' })).toBeDisabled();
  await expect(dialog.getByRole('button', { name: 'حفظ وترحيل' })).toBeDisabled();

  setFailWarehouses(false);
  await dialog.getByRole('button', { name: 'إعادة المحاولة' }).click();
  await expect(dialog.getByText('إطار', { exact: true })).toBeVisible();
  await expect(dialog.locator('input[type="number"]')).toHaveValue('3');
});

test('كمية أكبر من القابل للإرجاع: لا طلب POST إطلاقاً ورسالة التحقّق ظاهرة', async ({ page }) => {
  const { posts } = await openReceipt(page);

  await page.getByRole('button', { name: 'مرتجع إرسالية' }).click();
  const dialog = page.getByRole('dialog');
  const qty = dialog.locator('input[type="number"]');
  await qty.fill('5');
  await dialog.getByRole('button', { name: 'حفظ وترحيل' }).click();

  await expect(dialog.getByText(/تتجاوز القابل للإرجاع/)).toBeVisible();
  await expect(dialog).toBeVisible();
  await page.waitForTimeout(200);
  expect(posts.length).toBe(0);
});

test('نقرتان سريعتان على «حفظ وترحيل»: طلب POST واحد', async ({ page }) => {
  const { posts } = await openReceipt(page, { postDelayMs: 150 });

  await page.getByRole('button', { name: 'مرتجع إرسالية' }).click();
  const dialog = page.getByRole('dialog');
  const postBtn = dialog.getByRole('button', { name: 'حفظ وترحيل' });
  await postBtn.evaluate((el: HTMLElement) => {
    el.click();
    el.click();
  });

  await expect.poll(() => posts.length).toBe(1);
  await expect(dialog).toHaveCount(0);
  await page.waitForTimeout(200);
  expect(posts.length).toBe(1);
});
