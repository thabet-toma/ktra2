/**
 * PRET-M6b — محرّر مرتجع الفاتورة: خمسة أعمدة ومعاينة التقسيم.
 *
 * لا قاعدة بيانات محلية، فالـAPI مموَّه هنا بعقد `returnable-lines/` الحقيقي
 * (نصوص Decimal): Q مفوتر · R مستلم · C مرتجع سابقاً · U = max(0, Q − C − R)
 * غير مستلم مفتوح · returnable = Q − C.
 *
 * `tsc` لا يفحص خصائص JSX في هذا المستودع، فالمكوّن قد يكون سليماً والشاشة
 * ميّتة. هذه الرحلة تفتح الشاشة الحيّة، تفتح المنتقي، تعدّل الكميات، تتحقّق من
 * المعاينة، ثم تمنع الحفظ عند التجاوز وتتحقّق من جسم POST الفعلي.
 */
import { expect, test, type Page } from '@playwright/test';

test.use({ serviceWorkers: 'block' });

const SHOTS = 'e2e/purchase-return-split-shots';

const INVOICE = {
  id: 10,
  invoice_number: 'PI-100',
  partner: 7,
  partner_name: 'مورد الاختبار',
  invoice_date: '2026-12-01',
  is_posted: true,
  is_return: false,
  invoice_type: 'local',
};

/** سطرا الأصل: A غير مستلم جزئياً (U=2)، وB مستلم كاملاً (U=0). */
const RETURN_LINES = {
  original_invoice: 10,
  invoice_number: 'PI-100',
  partner: 7,
  partner_name: 'مورد الاختبار',
  lines: [
    {
      return_of_item: 501,
      product: null,
      name: 'منتج أ',
      Q: '4.0000',
      R: '2.0000',
      C: '0.0000',
      U: '2.0000',
      returnable: '4.0000',
      locked_unit_price: '10.0000',
      invoiced_qty: '4.0000',
      returned_qty: '0.0000',
      remaining_qty: '4.0000',
      unit_price: '10.0000',
      return_mode: 'invoice',
    },
    {
      return_of_item: 502,
      product: null,
      name: 'منتج ب',
      Q: '5.0000',
      R: '5.0000',
      C: '1.0000',
      U: '0.0000',
      returnable: '4.0000',
      locked_unit_price: '20.0000',
      invoiced_qty: '5.0000',
      returned_qty: '1.0000',
      remaining_qty: '4.0000',
      unit_price: '20.0000',
      return_mode: 'invoice',
    },
  ],
};

/** PRET-M6b2: أصلٌ دوليّ لنصّ الشريط — وضع السطر يقرّر أيّ النصّين يظهر. */
const INVOICE_INTERNATIONAL = {
  ...INVOICE,
  invoice_number: 'PI-INT-100',
  invoice_type: 'international',
};

const internationalLines = (returnMode: 'invoice' | 'legacy_combined') => ({
  ...RETURN_LINES,
  invoice_number: 'PI-INT-100',
  lines: [
    {
      ...RETURN_LINES.lines[0],
      return_of_item: 701,
      name: 'منتج دولي',
      return_mode: returnMode,
    },
  ],
});

type PostedReturnBody = {
  original_invoice: number | null;
  supplier: number;
  lines: Array<{ return_of_item?: number; product?: number; quantity: string; unit_price?: string }>;
  ship_goods_on_post?: unknown;
};

const mockCommonRoutes = async (
  page: Page,
  userId: string,
  postedBodies: PostedReturnBody[],
  options: { invoice?: typeof INVOICE; lines?: typeof RETURN_LINES } = {},
) => {
  const invoice = options.invoice ?? INVOICE;
  const returnLines = options.lines ?? RETURN_LINES;
  await page.addInitScript((id) => {
    localStorage.setItem('token', 'return-split-token');
    localStorage.setItem('userId', id);
    localStorage.setItem('tenantId', '1');
  }, userId);

  await page.route('**/*', async (route) => {
    const url = new URL(route.request().url());
    const isApi = url.port === '8000' || url.pathname.startsWith('/api/');
    if (!isApi) return route.continue();
    const json = (body: unknown) => route.fulfill({
      contentType: 'application/json', body: JSON.stringify(body),
    });

    if (url.pathname.endsWith(`/hr/users/${userId}/`)) {
      return json({
        id: userId, name: 'مختبِر التقسيم', role: 'manager',
        email: 'split-test@example.test', employmentStatus: 'active',
        isApproved: true, isEmailVerified: true,
      });
    }
    if (url.pathname.endsWith('/tenants/companies/my-companies/')) {
      return json([{
        id: 1,
        tenant: {
          TenantID: 1, CompanyName: 'شركة الاختبار', SubscriptionPlan: 'basic',
          Status: 'active', CreatedAt: '2026-01-01T00:00:00Z', import_enabled: false,
        },
        role: 'manager', is_default: true, created_at: '2026-01-01T00:00:00Z',
        can_access_import: false,
      }]);
    }
    if (url.pathname.endsWith('/permissions/me/')) {
      return json({
        role: 'manager', is_manager: true, modules: {}, ui_mode: 'advanced',
        permissions: ['sales.invoice.view', 'sales.invoice.create', 'purchase.invoice.view', 'purchase.invoice.create'],
      });
    }
    if (url.pathname.endsWith('/health/')) {
      return route.fulfill({ status: 200, contentType: 'text/plain', body: 'OK' });
    }
    if (url.pathname.endsWith(`/logistics/purchase-invoices/${invoice.id}/returnable-lines/`)) {
      return json(returnLines);
    }
    if (url.pathname.endsWith('/logistics/purchase-invoices/')) return json([invoice]);
    if (url.pathname.endsWith('/sales/invoices/lookup/')) return json([]);
    if (url.pathname.includes('/inventory/products/') || url.pathname.includes('/lookup/products/')) {
      return json([]);
    }
    return json([]);
  });

  // مسار الحفظ: يُلتقط الجسم، ويُردّ 201 كائن فاتورة كما يفعل الخادم.
  await page.route('**/logistics/purchase-invoices/returns/', async (route) => {
    postedBodies.push(route.request().postDataJSON() as PostedReturnBody);
    await route.fulfill({
      status: 201,
      contentType: 'application/json',
      body: JSON.stringify({ id: 77, invoice_number: 'PRET-900', is_return: true, is_posted: false }),
    });
  });
};

test('المنتقي بخمسة أعمدة، والمعاينة تقسم، والتجاوز يمنع الحفظ، ثم POST واحد صحيح', async ({ page }) => {
  const postedBodies: PostedReturnBody[] = [];
  await mockCommonRoutes(page, 'return-split-user', postedBodies);

  await page.goto('/purchase-returns');
  await expect(page.locator('.ktra-title-chip')).toHaveText('مرتجع الشراء (Purchase Return)');

  // 1) اختيار الفاتورة الأصلية يفتح المنتقي — الأعمدة الثمانية والأرقام الخمسة ظاهرة.
  await page.getByLabel(/فاتورة الشراء الأصلية/).selectOption({ value: '10' });
  await expect(page.getByRole('heading', { name: 'اختيار بنود الإرجاع' })).toBeVisible();

  const pickerTable = page.locator('table').filter({
    has: page.getByRole('columnheader', { name: 'مفوتر', exact: true }),
  });
  await expect(pickerTable.locator('thead th')).toHaveCount(8);
  for (const header of ['المنتج', 'مفوتر', 'مستلم', 'مرتجع سابقاً', 'غير مستلم مفتوح', 'قابل للإرجاع', 'كمية الإرجاع']) {
    await expect(pickerTable.getByRole('columnheader', { name: header, exact: true })).toBeVisible();
  }

  const pickerRows = pickerTable.locator('tbody tr');
  await expect(pickerRows).toHaveCount(2);
  const cellsA = pickerRows.filter({ hasText: 'منتج أ' }).locator('td');
  const cellsB = pickerRows.filter({ hasText: 'منتج ب' }).locator('td');
  // A: 4 مفوتر · 2 مستلم · 0 مرتجع سابقاً · 2 غير مستلم مفتوح · 4 قابل للإرجاع.
  await expect(cellsA.nth(2)).toHaveText('4');
  await expect(cellsA.nth(3)).toHaveText('2');
  await expect(cellsA.nth(4)).toHaveText('0');
  await expect(cellsA.nth(5)).toHaveText('2');
  await expect(cellsA.nth(6)).toHaveText('4');
  // B: 5 · 5 · 1 · 0 · 4.
  await expect(cellsB.nth(2)).toHaveText('5');
  await expect(cellsB.nth(3)).toHaveText('5');
  await expect(cellsB.nth(4)).toHaveText('1');
  await expect(cellsB.nth(5)).toHaveText('0');
  await expect(cellsB.nth(6)).toHaveText('4');

  await page.screenshot({ path: `${SHOTS}/01-picker-five-columns.png`, fullPage: true });

  // 2) إضافة السطرين ثم تعديل الكميات في الشبكة: A=3 (2/1) وB=2 (0/2) ⇒ 2/3.
  await page.getByRole('button', { name: 'إضافة البنود المختارة' }).click();
  const qtyA = page.locator('#ktra-grid-input-0-quantity');
  const qtyB = page.locator('#ktra-grid-input-1-quantity');
  await expect(qtyA).toHaveValue('4');
  await qtyA.fill('3');
  await qtyB.fill('2');

  const preview = page.getByTestId('return-split-preview');
  await expect(preview).toBeVisible();
  await expect(preview).toContainText('منها 2 غير مستلم: تسوية فقط');
  await expect(preview).toContainText('منها 3 مستلم: يحتاج إخراجاً من المخزن');
  await expect(preview).toContainText('الكمية المستلمة تُخرَج من المخزن عند الترحيل');
  await page.screenshot({ path: `${SHOTS}/02-split-preview.png`, fullPage: true });

  // 3) A=5 يتجاوز القابل للإرجاع (4): الخلية معلّمة والحفظ مرفوض بلا أي POST.
  const inputColor = (locator: typeof qtyA) => locator.evaluate((el) => getComputedStyle(el).color);
  const dangerColor = await page.evaluate(() => {
    const probe = document.createElement('span');
    probe.style.color = 'var(--ktra-danger)';
    document.body.appendChild(probe);
    const resolved = getComputedStyle(probe).color;
    probe.remove();
    return resolved;
  });
  const healthyColor = await inputColor(qtyB);
  expect(healthyColor).not.toBe(dangerColor);
  await qtyA.fill('5');
  await expect(qtyA).toHaveAttribute('aria-invalid', 'true');
  // التلوين مرئيٌّ فعلاً: قاعدة `.ktra-doc input` خارج الطبقات تغلب أدوات Tailwind العاديّة،
  // فلا يظهر الأحمر إلا بمُعدِّل important — اللون المحسوب يساوي `--ktra-danger`.
  expect(await inputColor(qtyA)).toBe(dangerColor);
  expect(await inputColor(qtyB)).toBe(healthyColor);
  const saveButton = page.getByRole('button', { name: /حفظ المرتجع كمسودة/ });
  await saveButton.click();
  await expect(page.getByText('البند «منتج أ»: الكمية (5) تتجاوز القابل للإرجاع (4).')).toBeVisible();
  expect(postedBodies).toHaveLength(0);
  await page.screenshot({ path: `${SHOTS}/03-exceeds-blocked.png`, fullPage: true });

  // 4) تصحيح A=3 والحفظ: POST واحد بجسمٍ صحيح وبلا ship_goods_on_post.
  await qtyA.fill('3');
  await expect(qtyA).not.toHaveAttribute('aria-invalid', 'true');
  expect(await inputColor(qtyA)).toBe(healthyColor);
  await saveButton.click();
  await expect.poll(() => postedBodies.length).toBe(1);

  const body = postedBodies[0];
  expect(body.original_invoice).toBe(10);
  expect(body.supplier).toBe(7);
  expect(body.lines).toHaveLength(2);
  expect(body.lines.map((line) => line.return_of_item)).toEqual([501, 502]);
  expect(body.lines.map((line) => line.quantity)).toEqual(['3', '2']);
  expect(body).not.toHaveProperty('ship_goods_on_post');

  await expect(page.getByText(
    '✓ تم حفظ مرتجع الشراء رقم PRET-900 كمسودة. افتحه من «فواتير الشراء» واضغط «ترحيل» لتخفيض ذمم المورد.',
  )).toBeVisible();
  // كل السطور invoice: لا لاحقة المسار القديم في رسالة النجاح.
  await expect(page.getByText(/ترحيله يُخرج الكمية من المخزن/)).toHaveCount(0);
  // النصّ القديم («لإخراج الكمية») وصف سلوكاً استُبدل — لا يعود.
  await expect(page.getByText(/لإخراج الكمية/)).toHaveCount(0);
});

test('بند legacy: تلميح المنتقي والمعاينة ورسالة النجاح تعلن خروج الكمية من المخزن', async ({ page }) => {
  const postedBodies: PostedReturnBody[] = [];
  const lines = {
    ...RETURN_LINES,
    lines: [
      {
        ...RETURN_LINES.lines[0],
        return_of_item: 601,
        name: 'منتج قديم',
        return_mode: 'legacy_combined',
      },
    ],
  };
  await mockCommonRoutes(page, 'return-legacy-user', postedBodies, { lines });

  await page.goto('/purchase-returns');
  await page.getByLabel(/فاتورة الشراء الأصلية/).selectOption({ value: '10' });

  const pickerTable = page.locator('table').filter({
    has: page.getByRole('columnheader', { name: 'مفوتر', exact: true }),
  });
  const row = pickerTable.locator('tbody tr').filter({ hasText: 'منتج قديم' });
  await expect(row).toContainText('المسار القديم: تخرج الكمية كلها من المخزن عند الترحيل');
  await page.screenshot({ path: `${SHOTS}/04-legacy-picker-hint.png`, fullPage: true });

  await page.getByRole('button', { name: 'إضافة البنود المختارة' }).click();
  await page.locator('#ktra-grid-input-0-quantity').fill('2');

  const preview = page.getByTestId('return-split-preview');
  await expect(preview).toBeVisible();
  await expect(preview).toContainText('منها 2 بالمسار القديم: تخرج كلها من المخزن عند الترحيل');
  await expect(preview).not.toContainText('غير مستلم');
  await page.screenshot({ path: `${SHOTS}/05-legacy-preview.png`, fullPage: true });

  await page.getByRole('button', { name: /حفظ المرتجع كمسودة/ }).click();
  await expect.poll(() => postedBodies.length).toBe(1);
  expect(postedBodies[0].lines.map((line) => line.quantity)).toEqual(['2']);
  await expect(page.getByText(/يُخرج الكمية من المخزن/)).toBeVisible();
});

test('الشريط الدولي: أصل legacy يبقى على نصّ عكس المخزون بالمحمَّل', async ({ page }) => {
  const postedBodies: PostedReturnBody[] = [];
  await mockCommonRoutes(page, 'return-intl-legacy', postedBodies, {
    invoice: INVOICE_INTERNATIONAL,
    lines: internationalLines('legacy_combined'),
  });

  await page.goto('/purchase-returns');
  await page.getByLabel(/فاتورة الشراء الأصلية/).selectOption({ value: '10' });
  // قبل اختيار البنود لا سطور — لا نصّ.
  await expect(page.getByTestId('international-return-note')).toHaveCount(0);

  await page.getByRole('button', { name: 'إضافة البنود المختارة' }).click();
  const note = page.getByTestId('international-return-note');
  await expect(note).toBeVisible();
  await expect(note).toContainText('سعر البند محمَّل');
  await expect(note).toContainText('المخزون بالمحمَّل');
  await expect(note).not.toContainText('لا يحرّك المخزون');
  await page.screenshot({ path: `${SHOTS}/06-international-legacy-note.png`, fullPage: true });
});

test('الشريط الدولي: أصل مؤهَّل يعرض النصّ المالي الجديد لا نصّ المحمَّل', async ({ page }) => {
  const postedBodies: PostedReturnBody[] = [];
  await mockCommonRoutes(page, 'return-intl-invoice', postedBodies, {
    invoice: INVOICE_INTERNATIONAL,
    lines: internationalLines('invoice'),
  });

  await page.goto('/purchase-returns');
  await page.getByLabel(/فاتورة الشراء الأصلية/).selectOption({ value: '10' });
  await expect(page.getByTestId('international-return-note')).toHaveCount(0);

  await page.getByRole('button', { name: 'إضافة البنود المختارة' }).click();
  const note = page.getByTestId('international-return-note');
  await expect(note).toBeVisible();
  await expect(note).toContainText('ماليٌّ بالكامل');
  await expect(note).toContainText('لا يحرّك المخزون');
  await expect(note).toContainText('فروقات أسعار الشراء');
  await expect(note).not.toContainText('سعر البند محمَّل');
  await page.screenshot({ path: `${SHOTS}/07-international-invoice-note.png`, fullPage: true });
});
