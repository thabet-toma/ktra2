/**
 * PRET-M6c — مدخل مرتجع الفاتورة من الفاتورة نفسها.
 *
 * يقيس ما لا يراه `tsc` (لا فحص لخصائص JSX هنا): زرّ «مرتجع فاتورة» في شريط
 * أدوات الفاتورة المرحّلة، والرابط العميق `?invoice=NN` في محرّر المرتجع (بما
 * فيه فاتورةٌ خارج أوّل 200)، وحارس `canView`، وشارة القائمة بوضعيها، ونصّ
 * الشريط في وضع العرض للمرتجع المرحّل.
 *
 * الـstub يطابق العقد الحقيقي: `return_mode`/`ship_goods_on_post` في التفاصيل
 * والقائمة (`logistics/serializers/invoices.py`)، وبنود `returnable-lines/`.
 */
import { expect, test, type Page } from '@playwright/test';

test.use({ serviceWorkers: 'block' });

const SHOTS = 'e2e/purchase-return-split-shots';

type Calls = { detail: number; returnable: number };

const INVOICE = (overrides: Record<string, unknown> = {}) => ({
  id: 88, invoice_number: 'PINV-0088', invoice_name: 'فاتورة المدخل',
  invoice_date: '2026-07-01',
  partner: 4, partner_name: 'مورد الاختبار',
  currency: 1, currency_code: 'ILS', exchange_rate: 1,
  subtotal: 500, discount_amount: 0, tax_rate: 0, tax_amount: 0,
  grand_total: 500, invoice_type: 'local', status: 'completed',
  payment_type: 'credit',
  is_posted: true, is_return: false, is_local: true,
  // الخادم يرسلهما دائماً (افتراضيات `PurchaseInvoice`) حتى لغير المرتجع.
  return_mode: 'legacy_combined', ship_goods_on_post: true,
  receipt_status: 'not_received', receipt_status_display: 'غير مستلمة',
  amount_paid: 0, remaining_balance: 500,
  payment_status: 'unpaid', payment_status_display: 'غير مدفوعة',
  fees_total: '0', payable_total: '500',
  items: [], fees: [], payment_details: [],
  supplier_balance_current: '500',
  created_at: '2026-07-01T00:00:00Z', updated_at: '2026-07-01T00:00:00Z',
  ...overrides,
});

/** بنود المنتقي بعقد `returnable-lines/` (نصوص Decimal). */
const RETURN_LINES = {
  original_invoice: 88,
  invoice_number: 'PINV-0088',
  partner: 4,
  partner_name: 'مورد الاختبار',
  lines: [{
    return_of_item: 501,
    product: null,
    name: 'منتج الاختبار',
    Q: '4.0000', R: '2.0000', C: '0.0000', U: '2.0000', returnable: '4.0000',
    locked_unit_price: '10.0000', invoiced_qty: '4.0000',
    returned_qty: '0.0000', remaining_qty: '4.0000',
    unit_price: '10.0000', return_mode: 'invoice',
  }],
};

/** صفّ قائمة بعقد `PurchaseInvoiceListSerializer`. */
const listRow = (overrides: Record<string, unknown> = {}) => ({
  id: 1, invoice_number: 'PRET-0001', invoice_date: '2026-12-01',
  invoice_type: 'local', partner: 4, partner_name: 'مورد الاختبار',
  exchange_rate: 1, subtotal: 100, discount_amount: 0, tax_rate: 0,
  tax_amount: 0, grand_total: 100, status: 'completed', status_display: 'مكتملة',
  is_posted: true, is_return: true, return_mode: 'invoice',
  ship_goods_on_post: false, items_count: 1,
  created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-01T00:00:00Z',
  ...overrides,
});

const mockApp = async (
  page: Page,
  options: {
    permissions?: string[];
    invoice?: Record<string, unknown>;
    list?: unknown;
    calls?: Calls;
  } = {},
): Promise<Calls> => {
  const calls = options.calls ?? { detail: 0, returnable: 0 };
  const permissions = options.permissions ?? [
    'purchase.invoice.view', 'purchase.invoice.create',
    'purchase.invoice.edit', 'purchase.invoice.post',
  ];
  await page.addInitScript(() => {
    localStorage.setItem('token', 'pret-m6c-token');
    localStorage.setItem('userId', 'pret-m6c-user');
    localStorage.setItem('tenantId', '1');
    localStorage.setItem('ktra_ui_mode::1', 'advanced');
  });
  await page.route('**/*', async (route) => {
    const url = new URL(route.request().url());
    const isApi = url.port === '8000' || url.pathname.startsWith('/api/');
    if (!isApi) return route.continue();
    const json = (body: unknown) => route.fulfill({
      contentType: 'application/json', body: JSON.stringify(body),
    });
    if (url.pathname.endsWith('/hr/users/pret-m6c-user/')) {
      return json({
        id: 'pret-m6c-user', name: 'مختبِر مدخل المرتجع', role: 'manager',
        email: 'pret-m6c@example.test', employmentStatus: 'active',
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
        permissions,
      });
    }
    if (url.pathname.endsWith('/health/')) {
      return route.fulfill({ status: 200, contentType: 'text/plain', body: 'OK' });
    }
    if (url.pathname.endsWith('/purchase-invoices/88/returnable-lines/')) {
      calls.returnable += 1;
      return json(RETURN_LINES);
    }
    if (url.pathname.endsWith('/purchase-invoices/88/')) {
      calls.detail += 1;
      return json(options.invoice ?? INVOICE());
    }
    if (url.pathname.endsWith('/purchase-invoices/next-number/')) {
      return json({ invoice_number: 'PINV-0089' });
    }
    if (url.pathname.endsWith('/logistics/purchase-invoices/')) {
      return json(options.list ?? { count: 1, results: [INVOICE()] });
    }
    return json([]);
  });
  return calls;
};

test('فاتورة مرحّلة: زرّ «مرتجع فاتورة» يفتح التبويب على /purchase-returns?invoice=88', async ({ page }) => {
  await mockApp(page);
  await page.goto('/purchase-invoices/88');
  await expect(page.getByText('PINV-0088').first()).toBeVisible({ timeout: 20000 });

  // الفاتورة المرحّلة تُفتح للعرض، والزرّان في الشريط نفسه.
  await expect(page.getByRole('button', { name: 'إرسالية جديدة' })).toBeVisible();
  const returnButton = page.getByRole('button', { name: 'مرتجع فاتورة' });
  await expect(returnButton).toBeVisible();
  await page.screenshot({ path: `${SHOTS}/01-invoice-toolbar-return-entry.png`, fullPage: true });

  const [popup] = await Promise.all([
    page.context().waitForEvent('page'),
    returnButton.click(),
  ]);
  await popup.waitForURL(
    (url) => url.pathname === '/purchase-returns',
    { timeout: 15000 },
  );
  const target = new URL(popup.url());
  expect(target.pathname).toBe('/purchase-returns');
  expect(target.searchParams.get('invoice')).toBe('88');
  await popup.close();
});

test('رابط عميق لفاتورة خارج أوّل 200: تُجلب تفاصيلها ثم بنودها ويُضبط المورّد', async ({ page }) => {
  const calls = await mockApp(page, {
    // القائمة الوهمية لا تحوي 88 — المسار الوحيد لإيجادها هو `get(88)`.
    list: {
      count: 1,
      results: [INVOICE({ id: 10, invoice_number: 'PINV-0010' })],
    },
  });

  await page.goto('/purchase-returns?invoice=88');
  await expect(page.getByRole('heading', { name: 'اختيار بنود الإرجاع' })).toBeVisible({ timeout: 20000 });

  expect(calls.detail).toBe(1);
  expect(calls.returnable).toBe(1);
  await expect(page.getByText('منتج الاختبار')).toBeVisible();
  await expect(page.getByLabel('المورد (موروث من الفاتورة)')).toHaveValue('مورد الاختبار');
  await page.screenshot({ path: `${SHOTS}/02-deep-link-picker.png`, fullPage: true });
});

test('«تحديث» بعد رابط عميق لفاتورة خارج القائمة يُبقي الاختيار والمورّد', async ({ page }) => {
  await mockApp(page, {
    // القائمة الوهمية لا تحوي 88 — الفاتورة تدخل المنسدلة بـ`get(88)` وحده.
    list: {
      count: 1,
      results: [INVOICE({ id: 10, invoice_number: 'PINV-0010' })],
    },
  });

  await page.goto('/purchase-returns?invoice=88');
  await expect(page.getByRole('heading', { name: 'اختيار بنود الإرجاع' })).toBeVisible({ timeout: 20000 });
  // أغلق المنتقي (طبقةٌ تحجب شريط الأدوات) ثم تأكّد أن الخيار والمورّد حاضران قبل التحديث.
  await page.getByRole('button', { name: 'إلغاء' }).click();
  const select = page.getByLabel(/فاتورة الشراء الأصلية/);
  await expect(select).toHaveValue('88');
  await expect(page.getByLabel('المورد (موروث من الفاتورة)')).toHaveValue('مورد الاختبار');

  const listResponse = page.waitForResponse((res) => {
    const url = new URL(res.url());
    return url.pathname.endsWith('/logistics/purchase-invoices/');
  });
  // زرّ شريط أدوات المحرّر (للشريط الجانبي زرّ «تحديث» آخر لا صلة له).
  await page.getByLabel('مرتجع الشراء (Purchase Return)').getByRole('button', { name: 'تحديث' }).click();
  await listResponse;
  // انتهى `load()` فعلاً (المؤشّر الدوّار يُطفأ في `finally`) قبل أي تأكيد.
  await expect(page.locator('svg.animate-spin')).toHaveCount(0);

  await expect(select).toHaveValue('88');
  await expect(select.locator('option[value="88"]')).toHaveCount(1);
  await expect(page.getByLabel('المورد (موروث من الفاتورة)')).toHaveValue('مورد الاختبار');
  await page.screenshot({ path: `${SHOTS}/08-refresh-keeps-deep-link-option.png`, fullPage: true });
});

/** يزرع صفّ مسودّةٍ يتيمة (مستندٌ جديد في تبويبٍ آخر) في IndexedDB كما يكتبه `useDocumentDraft`. */
const seedOrphanDraft = async (page: Page, payload: Record<string, unknown>) => {
  await page.evaluate(async (data) => {
    const db = await new Promise<IDBDatabase>((resolve, reject) => {
      const request = indexedDB.open('ktra_offline');
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction('document_drafts', 'readwrite');
      tx.objectStore('document_drafts').put({
        key: '1:purchase_return:tab:other-tab',
        tenant_id: 1,
        doc_type: 'purchase_return',
        doc_id: null,
        tab_id: 'other-tab',
        data: JSON.stringify(data),
        doc_updated_at: null,
        updated_at: new Date().toISOString(),
      });
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
    db.close();
  }, payload);
};

test('رابط عميق ثم «فتح» مسودّةٍ يتيمة: محتواها يُطبَّق على الشاشة', async ({ page }) => {
  await mockApp(page);
  // زيارةٌ أولى بلا رابط عميق تُنشئ قاعدة IndexedDB، ثم تُزرع اليتيمة.
  await page.goto('/purchase-returns');
  await expect(page.getByTestId('return-reason')).toBeVisible({ timeout: 20000 });
  await seedOrphanDraft(page, {
    originalInvoiceId: '',
    returnDate: '2026-12-05',
    supplierId: '',
    supplierName: '',
    reason: 'سبب من مسودّة يتيمة',
    lines: [{
      _idx: 0, product_id: '', product_name: '', quantity: '1', unit_price: '', total: '0',
    }],
  });

  await page.goto('/purchase-returns?invoice=88');
  await expect(page.getByRole('heading', { name: 'اختيار بنود الإرجاع' })).toBeVisible({ timeout: 20000 });
  await page.getByRole('button', { name: 'إلغاء' }).click();
  // الرابط العميق يحجب الاستعادة التلقائية: السبب فارغ.
  await expect(page.getByTestId('return-reason')).toHaveValue('');

  await page.getByTestId('orphan-draft-open').click();
  await expect(page.getByTestId('return-reason')).toHaveValue('سبب من مسودّة يتيمة');
  await page.screenshot({ path: `${SHOTS}/09-orphan-opened-after-deep-link.png`, fullPage: true });
});

test('رابط عميق لمرتجع: رسالة خطأ بلا منتقٍ وبلا نداء بنود', async ({ page }) => {
  const calls = await mockApp(page, {
    invoice: INVOICE({
      invoice_number: 'PRET-0088',
      is_return: true,
      return_mode: 'legacy_combined',
      original_invoice: 77,
      original_invoice_number: 'PINV-0077',
    }),
    list: { count: 0, results: [] },
  });

  await page.goto('/purchase-returns?invoice=88');
  await expect(page.getByText(/لا يمكن إنشاء مرتجع فاتورة لهذه الفاتورة/)).toBeVisible({ timeout: 20000 });
  await expect(page.getByRole('heading', { name: 'اختيار بنود الإرجاع' })).toHaveCount(0);
  await expect(page.getByLabel(/فاتورة الشراء الأصلية/)).toHaveValue('');
  expect(calls.returnable).toBe(0);
  await page.screenshot({ path: `${SHOTS}/03-deep-link-non-returnable-error.png`, fullPage: true });
});

test('قائمة الفواتير تميّز «مرتجع فاتورة» من «مرتجع قديم»', async ({ page }) => {
  await mockApp(page, {
    list: {
      count: 2,
      results: [
        listRow(),
        listRow({ id: 2, invoice_number: 'PRET-0002', return_mode: 'legacy_combined' }),
      ],
    },
  });

  await page.goto('/purchase-invoices');
  await expect(page.getByText('PRET-0001').first()).toBeVisible({ timeout: 20000 });
  await expect(page.getByText('مرتجع فاتورة', { exact: true })).toBeVisible();
  await expect(page.getByText('مرتجع قديم', { exact: true })).toBeVisible();
  await page.screenshot({ path: `${SHOTS}/04-list-return-labels.png`, fullPage: true });
});

test('مرتجع فاتورة مرحّل (وضع العرض): الشريط المالي يظهر ونصّ إخراج البضاعة القديم يغيب', async ({ page }) => {
  await mockApp(page, {
    invoice: INVOICE({
      invoice_number: 'PRET-0088',
      is_return: true,
      return_mode: 'invoice',
      ship_goods_on_post: true,
      original_invoice: 77,
      original_invoice_number: 'PINV-0077',
    }),
  });

  await page.goto('/purchase-invoices/88');
  await expect(page.getByText('PRET-0088').first()).toBeVisible({ timeout: 20000 });

  const banner = page.getByTestId('purchase-return-banner');
  await expect(banner).toBeVisible();
  await expect(banner).toContainText('مستند ماليّ يخفّض ذمّة المورد');
  await expect(banner).toContainText('لا يحرّك المخزون');
  // العلم تخويلٌ لا إخراجٌ فعلي: النصّ يقول «إن وُجدت» لا «إن كان…».
  const shipNote = page.getByTestId('purchase-return-banner-ship');
  await expect(shipNote).toHaveText('عند ترحيله خرجت الكمية المستلمة الزائدة، إن وُجدت، تلقائياً بمرتجع إرسالية.');
  await expect(shipNote).not.toContainText('إن كان');
  await expect(banner).toContainText('الفاتورة الأصلية #PINV-0077');
  // النصّ القديم وصف المسار المجمّع — لا يظهر على مرتجع الفاتورة.
  await expect(page.getByText('هذا مستند إرجاع بضاعة للمورد')).toHaveCount(0);
  await page.screenshot({ path: `${SHOTS}/05-posted-return-banner.png`, fullPage: true });
});

test('مرتجع فاتورة مرحّل بلا إخراج: النصّ يعلن أن الخروج يبقى لمرتجع إرسالية منفصل', async ({ page }) => {
  await mockApp(page, {
    invoice: INVOICE({
      invoice_number: 'PRET-0089',
      is_return: true,
      return_mode: 'invoice',
      ship_goods_on_post: false,
      original_invoice: 77,
      original_invoice_number: 'PINV-0077',
    }),
  });

  await page.goto('/purchase-invoices/88');
  await expect(page.getByText('PRET-0089').first()).toBeVisible({ timeout: 20000 });

  await expect(page.getByTestId('purchase-return-banner')).toContainText('لا يحرّك المخزون');
  const shipNote = page.getByTestId('purchase-return-banner-ship');
  await expect(shipNote).toHaveText('لم يُخرج بضاعةً عند ترحيله؛ الكمية المستلمة تخرج بمرتجع إرسالية منفصل.');
  await expect(shipNote).not.toContainText('إن كان');
  await page.screenshot({ path: `${SHOTS}/07-posted-return-no-ship-banner.png`, fullPage: true });
});

test('بلا purchase.invoice.view: شاشة المرتجع تحجب بدل أن تُصيّرها', async ({ page }) => {
  await mockApp(page, { permissions: ['sales.invoice.view'] });

  await page.goto('/purchase-returns');
  await expect(page.getByTestId('no-permission-page')).toBeVisible({ timeout: 20000 });
  await expect(page.getByText('لا تملك صلاحية عرض هذه الشاشة')).toBeVisible();
  await page.screenshot({ path: `${SHOTS}/06-no-permission.png`, fullPage: true });
});
