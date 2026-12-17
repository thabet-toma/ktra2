/**
 * PRET-M6e2-GRR-LIST — قائمة مرتجعات الإرسالية وعرض المرتجع بأفعاله.
 *
 * الـstub يطابق الخادم شكلاً: القائمة مصفوفة خام ترتّب `-return_date, -id`
 * وتحترم `status`، والكميات نصوص عشرية بأربع منازل، وPOST post/void يردّان
 * 200 بالمستند كاملاً بالحالة الجديدة، وDELETE يردّ 204 بلا جسم، والرفض 400
 * `{"error"}` ونقص الصلاحية 403 `{"detail"}`. البيانات أربعة مستندات: مسودّة،
 * ومرحّل يدوي، ومرحّل آلي، وملغى.
 *
 * `StrictMode` في التطوير يكرّر جلب التهيئة أحياناً، فلا تُثبَّت أعداد طلبات
 * القراءة الأولية؛ تُقاس طلبات الأفعال (post/void/delete) وحدها.
 */
import { expect, test, type Page } from '@playwright/test';

test.use({ serviceWorkers: 'block' });

const SHOTS = 'e2e/purchase-return-split-shots';

const LIST_PERMS = ['purchase.invoice.view'];
const MANAGER_PERMS = [
  'purchase.invoice.view',
  'purchase.goods_return.create',
  'purchase.goods_return.post',
  'purchase.goods_return.void',
  'purchase.document.share',
];
const ACCOUNTANT_PERMS = [
  'purchase.invoice.view',
  'purchase.goods_return.post',
  'purchase.goods_return.void',
];
const STAFF_PERMS = [
  'purchase.invoice.view',
  'purchase.goods_return.create',
];

function line(
  id: number,
  productName: string,
  quantity: string,
  extra: Record<string, unknown> = {},
) {
  return {
    id,
    receipt_line: id + 300,
    item: id + 20,
    item_name: productName,
    product: id + 40,
    product_name: productName,
    warehouse: 5,
    warehouse_name: 'الرئيسي',
    quantity,
    clearing_unit_cost: null,
    serials: [],
    movement: null,
    ...extra,
  };
}

function buildDocs() {
  return [
    {
      id: 10,
      return_number: 'GRR-0010',
      return_date: '2026-12-15',
      status: 'draft',
      invoice: 33,
      invoice_number: 'INV-0033',
      receipt: 40,
      receipt_number: 'GRN-0040',
      partner: 4,
      partner_name: 'مورّد الإطارات',
      journal: null,
      auto_created_by: null,
      notes: 'ملاحظة المسودة',
      lines_count: 1,
      total_quantity: '3.0000',
      created_at: '2026-12-15T08:00:00Z',
      updated_at: '2026-12-15T08:00:00Z',
      lines: [line(101, 'إطار', '3.0000')],
    },
    {
      id: 9,
      return_number: 'GRR-0009',
      return_date: '2026-12-14',
      status: 'posted',
      invoice: 32,
      invoice_number: 'INV-0032',
      receipt: 39,
      receipt_number: 'GRN-0039',
      partner: 5,
      partner_name: 'مورّد الفلاتر',
      journal: 909,
      auto_created_by: null,
      notes: '',
      lines_count: 1,
      total_quantity: '2.5000',
      created_at: '2026-12-14T08:00:00Z',
      updated_at: '2026-12-14T08:00:00Z',
      lines: [
        line(201, 'فلتر زيت', '2.5000', {
          warehouse: 6,
          warehouse_name: 'الفرع',
        }),
      ],
    },
    {
      id: 8,
      return_number: 'GRR-0008',
      return_date: '2026-12-13',
      status: 'posted',
      invoice: 31,
      invoice_number: 'INV-0031',
      receipt: 38,
      receipt_number: 'GRN-0038',
      partner: 6,
      partner_name: 'مورّد الطنابير',
      journal: 908,
      auto_created_by: 77,
      notes: '',
      lines_count: 1,
      total_quantity: '2.0000',
      created_at: '2026-12-13T08:00:00Z',
      updated_at: '2026-12-13T08:00:00Z',
      lines: [
        line(301, 'طنبور', '2.0000', { serials: ['SN-1', 'SN-2'] }),
      ],
    },
    {
      id: 7,
      return_number: 'GRR-0007',
      return_date: '2026-12-12',
      status: 'void',
      invoice: null,
      invoice_number: null,
      receipt: 37,
      receipt_number: 'GRN-0037',
      partner: 7,
      partner_name: 'مورّد آخر',
      journal: null,
      auto_created_by: null,
      notes: '',
      lines_count: 1,
      total_quantity: '1.0000',
      created_at: '2026-12-12T08:00:00Z',
      updated_at: '2026-12-12T08:00:00Z',
      lines: [line(401, 'قطعة', '1.0000')],
    },
  ];
}

type ReturnDoc = ReturnType<typeof buildDocs>[number];

interface StubOptions {
  route?: string;
  role?: string;
  permissions?: string[];
  postDelayMs?: number;
  postError?: { status: number; body: Record<string, unknown> };
  voidError?: { status: number; body: Record<string, unknown> };
}

interface Requests {
  list: string[];
  post: string[];
  void: string[];
  del: string[];
}

async function openApp(page: Page, opts: StubOptions = {}) {
  const role = opts.role ?? 'manager';
  const permissions = opts.permissions ?? MANAGER_PERMS;
  const docs: ReturnDoc[] = buildDocs();
  const requests: Requests = { list: [], post: [], void: [], del: [] };

  await page.addInitScript(() => {
    localStorage.setItem('token', 'grr-list-token');
    localStorage.setItem('userId', 'grr-list-user');
    localStorage.setItem('tenantId', '1');
  });

  await page.route('**/*', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const isApi = url.port === '8000' || url.pathname.startsWith('/api/');
    if (!isApi) return route.continue();
    const method = request.method();
    const json = (body: unknown, status = 200) =>
      route.fulfill({
        status,
        contentType: 'application/json',
        body: JSON.stringify(body),
      });
    const path = url.pathname;

    if (path.endsWith('/hr/users/grr-list-user/')) {
      return json({
        id: 'grr-list-user',
        name: 'مختبِر المرتجعات',
        role,
        email: 'grr-list@example.test',
        employmentStatus: 'active',
        isApproved: true,
        isEmailVerified: true,
      });
    }
    if (path.endsWith('/tenants/companies/my-companies/')) {
      return json([
        {
          id: 1,
          tenant: {
            TenantID: 1,
            CompanyName: 'شركة الإطارات',
            SubscriptionPlan: 'basic',
            Status: 'active',
            CreatedAt: '2026-01-01T00:00:00Z',
            import_enabled: false,
          },
          role,
          is_default: true,
          created_at: '2026-01-01T00:00:00Z',
          can_access_import: false,
        },
      ]);
    }
    if (path.endsWith('/permissions/me/')) {
      return json({
        role,
        is_manager: role === 'manager',
        modules: {},
        ui_mode: 'advanced',
        permissions,
      });
    }
    if (path.endsWith('/logistics/goods-returns/') && method === 'GET') {
      requests.list.push(`${path}${url.search}`);
      const status = url.searchParams.get('status');
      const rows = docs
        .filter((d) => !status || d.status === status)
        .slice()
        .sort((a, b) => {
          if (a.return_date !== b.return_date) {
            return a.return_date < b.return_date ? 1 : -1;
          }
          return b.id - a.id;
        })
        .map(({ lines: _lines, ...rest }) => rest);
      return json(rows);
    }
    const postMatch = path.match(/\/logistics\/goods-returns\/(\d+)\/post\/$/);
    if (postMatch && method === 'POST') {
      requests.post.push(path);
      if (opts.postDelayMs) {
        await new Promise((resolve) => setTimeout(resolve, opts.postDelayMs));
      }
      if (!permissions.includes('purchase.goods_return.post')) {
        return json({
          detail: `صلاحية «ترحيل مرتجع إرسالية» غير ممنوحة لدورك (${role}).`,
        }, 403);
      }
      const doc = docs.find((d) => d.id === Number(postMatch[1]));
      if (!doc) return json({ detail: 'غير موجود.' }, 404);
      if (opts.postError) return json(opts.postError.body, opts.postError.status);
      if (doc.status !== 'draft') {
        return json({ error: 'لا يمكن ترحيل مرتجع إرسالية غير مسودة.' }, 400);
      }
      doc.status = 'posted';
      doc.journal = 910;
      return json(doc);
    }
    const voidMatch = path.match(/\/logistics\/goods-returns\/(\d+)\/void\/$/);
    if (voidMatch && method === 'POST') {
      requests.void.push(path);
      if (!permissions.includes('purchase.goods_return.void')) {
        return json({
          detail: `صلاحية «إلغاء مرتجع إرسالية» غير ممنوحة لدورك (${role}).`,
        }, 403);
      }
      const doc = docs.find((d) => d.id === Number(voidMatch[1]));
      if (!doc) return json({ detail: 'غير موجود.' }, 404);
      if (opts.voidError) return json(opts.voidError.body, opts.voidError.status);
      if (doc.status !== 'posted') {
        return json({ error: 'لا يمكن إلغاء مرتجع إرسالية غير مرحّل.' }, 400);
      }
      if (doc.auto_created_by != null) {
        return json({ error: 'هذا مرتجع آلي، يُلغى من مستنده الأصلي.' }, 400);
      }
      doc.status = 'void';
      doc.journal = null;
      return json(doc);
    }
    const detailMatch = path.match(/\/logistics\/goods-returns\/(\d+)\/$/);
    if (detailMatch && method === 'DELETE') {
      requests.del.push(path);
      if (!permissions.includes('purchase.goods_return.create')) {
        return json({
          detail: `صلاحية «إنشاء مرتجع إرسالية» غير ممنوحة لدورك (${role}).`,
        }, 403);
      }
      const idx = docs.findIndex((d) => d.id === Number(detailMatch[1]));
      if (idx < 0) return json({ detail: 'غير موجود.' }, 404);
      if (docs[idx].status !== 'draft') {
        return json(
          { error: 'لا يمكن حذف مرتجع إرسالية مرحّل أو ملغى.' },
          400,
        );
      }
      docs.splice(idx, 1);
      return route.fulfill({ status: 204, body: '' });
    }
    if (detailMatch && method === 'GET') {
      const doc = docs.find((d) => d.id === Number(detailMatch[1]));
      if (!doc) return json({ detail: 'غير موجود.' }, 404);
      return json(doc);
    }
    if (path.endsWith('/logistics/purchase-settings/current/')) {
      return json({
        receipt_doc_label: 'إرسالية شراء',
        standalone_receipt_label: 'سند استلام',
        allow_standalone_receipt: true,
        allow_edit_receipt: true,
        receive_on_post: false,
      });
    }
    return json([]);
  });

  await page.goto(opts.route ?? '/goods-returns');
  return { docs, requests };
}

async function waitForList(page: Page) {
  await expect(
    page.getByRole('button', { name: 'GRR-0010' }),
  ).toBeVisible({ timeout: 20000 });
}

test('القائمة تعرض الأربعة بالرقم والإرسالية والمورد والكمية المنسّقة وعلامة «آلي» على GRR-0008 وحده', async ({ page }) => {
  await openApp(page);
  await waitForList(page);

  await expect(page.locator('tbody tr')).toHaveCount(4);
  for (const num of ['GRR-0010', 'GRR-0009', 'GRR-0008', 'GRR-0007']) {
    await expect(page.getByRole('button', { name: num })).toBeVisible();
  }
  await expect(page.locator('tbody')).not.toContainText('.0000');

  const row10 = page.locator('tbody tr', { hasText: 'GRR-0010' });
  await expect(row10.locator('td').nth(3)).toHaveText('GRN-0040');
  await expect(row10.locator('td').nth(4)).toHaveText('INV-0033');
  await expect(row10.locator('td').nth(5)).toHaveText('مورّد الإطارات');
  await expect(row10.locator('td').nth(7)).toHaveText('3');

  const row9 = page.locator('tbody tr', { hasText: 'GRR-0009' });
  await expect(row9.locator('td').nth(3)).toHaveText('GRN-0039');
  await expect(row9.locator('td').nth(5)).toHaveText('مورّد الفلاتر');
  await expect(row9.locator('td').nth(7)).toHaveText('2.5');

  const row8 = page.locator('tbody tr', { hasText: 'GRR-0008' });
  await expect(row8.locator('td').nth(3)).toHaveText('GRN-0038');
  await expect(row8.locator('td').nth(5)).toHaveText('مورّد الطنابير');
  await expect(row8.locator('td').nth(7)).toHaveText('2');
  await expect(row8.getByText('آلي', { exact: true })).toBeVisible();

  const row7 = page.locator('tbody tr', { hasText: 'GRR-0007' });
  await expect(row7.locator('td').nth(4)).toHaveText('—');
  await expect(row7.locator('td').nth(7)).toHaveText('1');

  for (const num of ['GRR-0010', 'GRR-0009', 'GRR-0007']) {
    await expect(
      page.locator('tbody tr', { hasText: num }).getByText('آلي', { exact: true }),
    ).toHaveCount(0);
  }

  await page.screenshot({ path: `${SHOTS}/01-list.png`, fullPage: true });
});

test('فلتر «مسودة» يرسل status=draft ويعرض GRR-0010 وحده', async ({ page }) => {
  const { requests } = await openApp(page);
  await waitForList(page);

  const statusSelect = page.getByLabel('الحالة');
  await expect(statusSelect.locator('option')).toHaveText([
    'الكل',
    'مسودة',
    'مرحّل',
    'ملغى',
  ]);

  const before = requests.list.length;
  await statusSelect.selectOption({ label: 'مسودة' });
  await expect.poll(() => requests.list.length).toBeGreaterThan(before);
  const last = requests.list[requests.list.length - 1];
  expect(new URL(`http://x${last}`).searchParams.get('status')).toBe('draft');

  await expect(page.locator('tbody tr')).toHaveCount(1);
  await expect(page.getByRole('button', { name: 'GRR-0010' })).toBeVisible();
});

test('البحث برقم الإرسالية يصفّي محلياً بلا طلب جديد', async ({ page }) => {
  const { requests } = await openApp(page);
  await waitForList(page);
  await expect(page.locator('tbody tr')).toHaveCount(4);

  const before = requests.list.length;
  await page.locator('input[data-ktra-field="search"]').fill('GRN-0040');
  await expect(page.locator('tbody tr')).toHaveCount(1);
  await expect(page.getByRole('button', { name: 'GRR-0010' })).toBeVisible();
  await page.waitForTimeout(200);
  expect(requests.list.length).toBe(before);
});

test('رابط الشريط الجانبي «مرتجعات الإرسالية» ظاهر وينقل إلى /goods-returns', async ({ page }) => {
  await openApp(page, { route: '/purchase-receipts' });

  const link = page.getByRole('button', { name: 'مرتجعات الإرسالية' });
  await expect(link).toBeVisible({ timeout: 20000 });
  await link.click();
  await expect(page).toHaveURL(/\/goods-returns$/);
  await waitForList(page);
});

test('زرّ «مرتجع من إرسالية» يغيب عمّن لا يملك صلاحية الإنشاء', async ({ page }) => {
  await openApp(page, { permissions: LIST_PERMS });
  await waitForList(page);
  await expect(
    page.getByRole('button', {
      name: 'مرتجع من إرسالية',
      includeHidden: true,
    }),
  ).toHaveCount(0);
});

test('زرّ «مرتجع من إرسالية» بصلاحية الإنشاء ينقل إلى شاشة الإرساليات', async ({ page }) => {
  await openApp(page);
  await waitForList(page);
  const newBtn = page.getByRole('button', { name: 'مرتجع من إرسالية' });
  await expect(newBtn).toBeVisible();
  await newBtn.click();
  await expect(page).toHaveURL(/\/purchase-receipts$/);
});

test('عرض المسودة: ترحيل وحذف بلا إلغاء، والترحيل يرسل POST واحداً ويحدّث العرض', async ({ page }) => {
  const { requests } = await openApp(page, { route: '/goods-returns/10' });

  const postBtn = page.getByRole('button', { name: 'ترحيل' });
  await expect(postBtn).toBeVisible({ timeout: 20000 });
  await expect(page.getByRole('button', { name: 'حذف المسودة' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'مشاركة' })).toBeVisible();
  await expect(
    page.getByRole('button', { name: 'إلغاء المرتجع' }),
  ).toHaveCount(0);

  await expect(page.getByText('GRR-0010', { exact: true })).toBeVisible();
  await expect(page.getByText('GRN-0040')).toBeVisible();
  await expect(page.getByText('INV-0033')).toBeVisible();
  await expect(page.getByText('مورّد الإطارات')).toBeVisible();
  await expect(page.getByText('ملاحظة المسودة')).toBeVisible();
  await expect(
    page.locator('tbody').getByText('الرئيسي', { exact: true }),
  ).toBeVisible();
  await expect(page.locator('tbody td', { hasText: /^3$/ })).toHaveCount(1);
  await expect(page.locator('tbody td', { hasText: /^—$/ })).toHaveCount(1);
  await expect(page.locator('[data-testid="goods-return-status"]')).toHaveText('مسودة');

  await page.screenshot({
    path: `${SHOTS}/02-draft-view.png`,
    fullPage: true,
  });

  await postBtn.click();
  await expect.poll(() => requests.post.length).toBe(1);
  expect(requests.post[0]).toContain('/logistics/goods-returns/10/post/');
  await expect(page.getByText('تم ترحيل مرتجع الإرسالية GRR-0010')).toBeVisible();
  await expect(page.locator('[data-testid="goods-return-status"]')).toHaveText('مرحّل');
  await expect(postBtn).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'حذف المسودة' })).toHaveCount(0);
});

test('حذف المسودة: تأكيد ثم DELETE واحد ثم العودة إلى /goods-returns', async ({ page }) => {
  const { requests } = await openApp(page, { route: '/goods-returns/10' });

  const delBtn = page.getByRole('button', { name: 'حذف المسودة' });
  await expect(delBtn).toBeVisible({ timeout: 20000 });
  await delBtn.click();

  const dialog = page.getByRole('alertdialog');
  await expect(dialog).toBeVisible();
  await expect(delBtn).toBeEnabled();
  await dialog.getByRole('button', { name: 'حذف' }).click();

  await expect.poll(() => requests.del.length).toBe(1);
  expect(requests.del[0]).toContain('/logistics/goods-returns/10/');
  await expect(page.getByText('حُذف مرتجع الإرسالية GRR-0010')).toBeVisible();
  await expect(page).toHaveURL(/\/goods-returns$/);
  await expect(page.getByRole('button', { name: 'GRR-0009' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'GRR-0010' })).toHaveCount(0);
});

test('المرحّل اليدوي بدور accountant: إلغاء المرتجع يؤكّد ويرسل void واحداً ويصير «ملغى»', async ({ page }) => {
  const { requests } = await openApp(page, {
    route: '/goods-returns/9',
    role: 'accountant',
    permissions: ACCOUNTANT_PERMS,
  });

  const voidBtn = page.getByRole('button', { name: 'إلغاء المرتجع' });
  await expect(voidBtn).toBeVisible({ timeout: 20000 });
  await expect(page.getByRole('button', { name: 'ترحيل' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'حذف المسودة' })).toHaveCount(0);
  await expect(page.locator('[data-testid="goods-return-status"]')).toHaveText('مرحّل');

  await voidBtn.click();
  const dialog = page.getByRole('alertdialog');
  await expect(dialog).toBeVisible();
  await expect(
    page.locator('button.ktra-toolbtn--danger', { hasText: 'إلغاء المرتجع' }),
  ).toBeEnabled();
  await expect(dialog).toContainText('المخزن');
  await dialog.getByRole('button', { name: 'إلغاء المرتجع' }).click();

  await expect.poll(() => requests.void.length).toBe(1);
  expect(requests.void[0]).toContain('/logistics/goods-returns/9/void/');
  await expect(page.getByText('أُلغي مرتجع الإرسالية GRR-0009')).toBeVisible();
  await expect(page.locator('[data-testid="goods-return-status"]')).toHaveText('ملغى');
  await expect(voidBtn).toHaveCount(0);
});

test('المرحّل الآلي: الإلغاء غائب وعلامة «آلي — يُدار من مستنده الأصلي» ظاهرة والأرقام مفصولة، والرجوع للقائمة', async ({ page }) => {
  await openApp(page, {
    route: '/goods-returns/8',
    role: 'accountant',
    permissions: ACCOUNTANT_PERMS,
  });

  await expect(
    page.getByText('آلي — يُدار من مستنده الأصلي'),
  ).toBeVisible({ timeout: 20000 });
  await expect(page.getByRole('button', { name: 'إلغاء المرتجع' })).toHaveCount(0);
  await expect(page.getByText('SN-1، SN-2')).toBeVisible();
  await expect(page.getByText('طنبور', { exact: true })).toBeVisible();
  await expect(page.locator('[data-testid="goods-return-status"]')).toHaveText('مرحّل');

  await page.screenshot({
    path: `${SHOTS}/03-auto-posted-view.png`,
    fullPage: true,
  });

  await page.getByRole('button', { name: 'رجوع', exact: true }).click();
  await expect(page).toHaveURL(/\/goods-returns$/);
  await waitForList(page);
});

test('دور staff (إنشاء فقط) على مرتجع مرحّل: لا ترحيل ولا حذف ولا إلغاء ولا مشاركة', async ({ page }) => {
  await openApp(page, {
    route: '/goods-returns/9',
    role: 'staff',
    permissions: STAFF_PERMS,
  });

  await expect(page.getByText('GRR-0009', { exact: true })).toBeVisible({
    timeout: 20000,
  });
  await expect(page.getByRole('button', { name: 'ترحيل' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'حذف المسودة' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'إلغاء المرتجع' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'مشاركة' })).toHaveCount(0);
});

test('رفض void بـ400: نصّ error يُعرض حرفياً في toast', async ({ page }) => {
  const message = 'ألغِ مرتجع الفاتورة أولاً.';
  const { requests } = await openApp(page, {
    route: '/goods-returns/9',
    role: 'accountant',
    permissions: ACCOUNTANT_PERMS,
    voidError: { status: 400, body: { error: message } },
  });

  await expect(page.getByRole('button', { name: 'إلغاء المرتجع' })).toBeVisible({
    timeout: 20000,
  });
  await page.getByRole('button', { name: 'إلغاء المرتجع' }).click();
  await page
    .getByRole('alertdialog')
    .getByRole('button', { name: 'إلغاء المرتجع' })
    .click();

  await expect.poll(() => requests.void.length).toBe(1);
  await expect(page.getByText(message, { exact: true })).toBeVisible();
  await expect(page.locator('[data-testid="goods-return-status"]')).toHaveText('مرحّل');
});

test('رفض void بـ403: نصّ detail يُعرض حرفياً في toast', async ({ page }) => {
  const detail =
    'صلاحية «إلغاء مرتجع إرسالية» غير ممنوحة لدورك (accountant).';
  const { requests } = await openApp(page, {
    route: '/goods-returns/9',
    role: 'accountant',
    permissions: ACCOUNTANT_PERMS,
    voidError: { status: 403, body: { detail } },
  });

  await expect(page.getByRole('button', { name: 'إلغاء المرتجع' })).toBeVisible({
    timeout: 20000,
  });
  await page.getByRole('button', { name: 'إلغاء المرتجع' }).click();
  await page
    .getByRole('alertdialog')
    .getByRole('button', { name: 'إلغاء المرتجع' })
    .click();

  await expect.poll(() => requests.void.length).toBe(1);
  await expect(page.getByText(detail, { exact: true })).toBeVisible();
});

test('نقرتان سريعتان على «ترحيل»: طلب POST واحد والأزرار معطّلة أثناء العمل', async ({ page }) => {
  const { requests } = await openApp(page, {
    route: '/goods-returns/10',
    postDelayMs: 250,
  });

  const postBtn = page.getByRole('button', { name: 'ترحيل' });
  await expect(postBtn).toBeVisible({ timeout: 20000 });
  await postBtn.evaluate((el: HTMLElement) => {
    el.click();
    el.click();
  });

  await expect(postBtn).toBeDisabled();
  await expect(page.getByRole('button', { name: 'حذف المسودة' })).toBeDisabled();
  await expect.poll(() => requests.post.length).toBe(1);
  await expect(page.getByText('تم ترحيل مرتجع الإرسالية GRR-0010')).toBeVisible();
  await page.waitForTimeout(250);
  expect(requests.post.length).toBe(1);
});

test('زرّ المشاركة يظهر لمن يملك purchase.document.share ويفتح النافذة', async ({ page }) => {
  await openApp(page, { route: '/goods-returns/10' });

  const shareBtn = page.getByRole('button', { name: 'مشاركة' });
  await expect(shareBtn).toBeVisible({ timeout: 20000 });
  await shareBtn.click();
  await expect(page.getByRole('dialog', { name: 'مشاركة المستند' })).toBeVisible();
  await expect(page.getByText('مشاركة مرتجع إرسالية GRR-0010')).toBeVisible();
  await page
    .getByRole('dialog', { name: 'مشاركة المستند' })
    .getByRole('button', { name: 'إغلاق' })
    .click();
  await expect(page.getByRole('dialog', { name: 'مشاركة المستند' })).toHaveCount(0);
});

test('زرّ المشاركة يغيب عمّن لا يملك purchase.document.share', async ({ page }) => {
  await openApp(page, {
    route: '/goods-returns/9',
    role: 'accountant',
    permissions: ACCOUNTANT_PERMS,
  });

  await expect(page.getByText('GRR-0009', { exact: true })).toBeVisible({
    timeout: 20000,
  });
  await expect(page.getByRole('button', { name: 'مشاركة' })).toHaveCount(0);
});
