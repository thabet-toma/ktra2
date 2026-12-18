/**
 * PRET-FREE-RETURN-UI — الوضع الحرّ في محرّر مرتجع الشراء.
 *
 * لا قاعدة بيانات محلية؛ الـAPI مموَّه بعقد الخادم الحقيقي:
 * - `partners/lookup/?limit=500&partner_type=Supplier&supplier_scope=local`
 * - `lookup/products/` بحقلَي `is_serialized` و`is_service`
 * - `inventory/warehouses/?active_only=true`
 * - `inventory/products/<id>/serials/?status=in_stock` بشكل `ProductSerialRow`
 * - `POST logistics/purchase-invoices/returns/` (201 بالحقول التي يقرؤها المحرّر:
 *   `id` و`invoice_number` و`is_return` و`is_posted`)
 */
import { expect, test, type Page } from '@playwright/test';

test.use({ serviceWorkers: 'block' });

const INVOICE = {
  id: 10,
  invoice_number: 'PI-100',
  partner: 7,
  partner_name: 'مورد محلي',
  invoice_date: '2026-12-01',
  is_posted: true,
  is_return: false,
  invoice_type: 'local',
};

const PRODUCTS = [
  {
    id: 21,
    sku: 'SER-1',
    name_ar: 'منتج متتبّع',
    display_name: 'منتج متتبّع',
    is_service: false,
    is_serialized: true,
    unit_price: '0',
  },
  {
    id: 22,
    sku: 'PLAIN-1',
    name_ar: 'منتج عادي',
    display_name: 'منتج عادي',
    is_service: false,
    is_serialized: false,
    unit_price: '0',
  },
  {
    id: 23,
    sku: 'SRV-1',
    name_ar: 'خدمة تركيب',
    display_name: 'خدمة تركيب',
    is_service: true,
    is_serialized: false,
    unit_price: '0',
  },
];

const SUPPLIERS = [
  {
    id: 7,
    name: 'مورد محلي',
    legal_name: 'مورد محلي ذ.م.م',
    partner_type: 'Supplier',
    supplier_scope: 'local',
  },
];

const WAREHOUSES = [
  { id: 5, name: 'المستودع الرئيسي', is_default: true, is_active: true },
];

const serialRow = (id: number, serial: string) => ({
  id,
  serial,
  status: 'in_stock',
  status_display: 'في المخزن',
  product: 21,
  product_name: 'منتج متتبّع',
  product_sku: 'SER-1',
  purchase_invoice: null,
  purchase_invoice_number: null,
  supplier_name: null,
  sales_invoice: null,
  sales_invoice_number: null,
  customer_name: null,
  created_at: null,
});

const SERIALS = [serialRow(1, 'SN-001'), serialRow(2, 'SN-002')];

const mockApp = async (
  page: Page,
  postedBodies: Array<Record<string, unknown>>,
  options: { partnersStatus?: number } = {},
) => {
  await page.addInitScript(() => {
    localStorage.setItem('token', 'free-return-token');
    localStorage.setItem('userId', 'free-return-user');
    localStorage.setItem('tenantId', '1');
    sessionStorage.setItem('ktra:draftSessionTabId', 'free-return-tab');
  });

  await page.route('**/*', async (route) => {
    const url = new URL(route.request().url());
    const isApi = url.port === '8000' || url.pathname.startsWith('/api/');
    if (!isApi) return route.continue();
    const method = route.request().method();
    const json = (body: unknown, status = 200) => route.fulfill({
      status,
      contentType: 'application/json',
      body: JSON.stringify(body),
    });

    if (url.pathname.endsWith('/hr/users/free-return-user/')) {
      return json({
        id: 'free-return-user',
        name: 'مختبِر المرتجع الحرّ',
        role: 'manager',
        email: 'free-return@example.test',
        employmentStatus: 'active',
        isApproved: true,
        isEmailVerified: true,
      });
    }
    if (url.pathname.endsWith('/tenants/companies/my-companies/')) {
      return json([{
        id: 1,
        tenant: {
          TenantID: 1,
          CompanyName: 'شركة الاختبار',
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
    if (url.pathname.endsWith('/permissions/me/')) {
      return json({
        role: 'manager',
        is_manager: true,
        modules: {},
        ui_mode: 'advanced',
        permissions: [
          'purchase.invoice.view',
          'purchase.invoice.create',
          'purchase.invoice.edit',
        ],
      });
    }
    if (url.pathname.endsWith('/health/')) {
      return route.fulfill({ status: 200, contentType: 'text/plain', body: 'OK' });
    }
    if (url.pathname.endsWith('/tenants/settings/current/')) {
      return json({});
    }
    if (url.pathname.endsWith('/tenants/branches/')
      || url.pathname.endsWith('/mapper/notifications/')
      || url.pathname.endsWith('/mapper/categories/')
      || url.pathname.endsWith('/mapper/tasks/')
      || url.pathname.endsWith('/platform-staff/me/')
      || url.pathname.endsWith('/logistics/purchase-rfqs/')
      || url.pathname.endsWith('/logistics/shipments/')
      || url.pathname.endsWith('/support-access/')
      || url.pathname.endsWith('/logistics/import-journey/')
      || url.pathname.endsWith('/customer-notes/')
      || url.pathname.endsWith('/customer-notes/reminders-due/')
      || url.pathname.endsWith('/sales/reports/dormant-customers/')
      || url.pathname.endsWith('/tenants/companies/1/members/')) {
      return json([]);
    }
    if (url.pathname.includes('/mapper/activityStatus/')) {
      if (method === 'GET') {
        return json({
          id: 'free-return-user',
          lastCheckIn: new Date().toISOString(),
          isCurrentlyActive: true,
          checkInButtonEnabled: true,
        });
      }
      if (method === 'PUT') return json({ ok: true });
    }
    if (method === 'POST' && url.pathname.endsWith('/client-logs/')) {
      return json({ ok: true }, 201);
    }
    if (url.pathname.endsWith('/partners/lookup/')) {
      if (options.partnersStatus && options.partnersStatus >= 400) {
        return json({ detail: 'تعذّر تحميل الموردين.' }, options.partnersStatus);
      }
      return json(SUPPLIERS);
    }
    if (url.pathname.endsWith('/inventory/warehouses/')) {
      return json(WAREHOUSES);
    }
    if (url.pathname.includes('/inventory/products/21/serials/')) {
      if (url.searchParams.get('status') !== 'in_stock') {
        return json({ detail: 'status=in_stock مطلوب.' }, 400);
      }
      return json(SERIALS);
    }
    if (url.pathname.includes('/lookup/products/')) {
      return json(PRODUCTS);
    }
    if (url.pathname.endsWith('/logistics/purchase-invoices/10/returnable-lines/')) {
      return json({
        original_invoice: 10,
        invoice_number: 'PI-100',
        partner: 7,
        partner_name: 'مورد محلي',
        lines: [],
      });
    }
    if (url.pathname.endsWith('/logistics/purchase-invoices/')) {
      return json([INVOICE]);
    }
    if (method !== 'GET') {
      return json({ detail: 'Method not allowed' }, 405);
    }
    return json({ detail: 'Not found.' }, 404);
  });

  await page.route('**/logistics/purchase-invoices/returns/', async (route) => {
    postedBodies.push(route.request().postDataJSON() as Record<string, unknown>);
    await route.fulfill({
      status: 201,
      contentType: 'application/json',
      body: JSON.stringify({
        id: 77,
        invoice_number: 'PRET-900',
        is_return: true,
        is_posted: false,
      }),
    });
  });
};

const productSelectOfFirstRow = (page: Page) =>
  page.locator('table.ktra-grid tbody tr').first().locator('select').first();

/** يزرع مسودّةً غير حرّة بمفتاح `useDocumentDraft` الحقيقي (IndexedDB) كما يكتبها الخطّاف. */
const seedNonFreeDraft = async (page: Page, payload: Record<string, unknown>) => {
  await page.evaluate(async (data) => {
    const db = await new Promise<IDBDatabase>((resolve, reject) => {
      const request = indexedDB.open('ktra_offline');
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction('document_drafts', 'readwrite');
      tx.objectStore('document_drafts').put({
        key: '1:purchase_return:tab:free-return-tab',
        tenant_id: 1,
        doc_type: 'purchase_return',
        doc_id: null,
        tab_id: 'free-return-tab',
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

const openFreeEditor = async (page: Page) => {
  await page.goto('/purchase-returns?mode=free');
  await expect(page.getByTestId('free-mode-toggle')).toBeChecked();
  await expect(
    page.getByTestId('free-supplier-select').locator('option[value="7"]'),
  ).toHaveCount(1);
  await expect(
    productSelectOfFirstRow(page).locator('option[value="21"]'),
  ).toHaveCount(1);
};

test('فتح ?mode=free: الخانة مفعّلة، الفاتورة الأصلية غائبة، والملاحظة ظاهرة', async ({ page }) => {
  const postedBodies: Array<Record<string, unknown>> = [];
  await mockApp(page, postedBodies);

  await page.goto('/purchase-returns?mode=free');
  const toggle = page.getByTestId('free-mode-toggle');
  await expect(toggle).toBeChecked();
  await expect(page.getByLabel(/فاتورة الشراء الأصلية/)).toHaveCount(0);
  await expect(page.getByTestId('free-return-note')).toBeVisible();
  await expect(page.getByTestId('free-return-note')).toContainText('مرتجع حرّ بالعملة المحلية');
  await expect(page.getByTestId('free-supplier-select')).toBeVisible();
  await expect(page.getByTestId('free-vat-percent')).toHaveValue('0');
  await expect(page.getByText('مرتجع حرّ جديد')).toBeVisible();
});

test('منتقي المنتج في الوضع الحرّ يستبعد منتجات الخدمة', async ({ page }) => {
  const postedBodies: Array<Record<string, unknown>> = [];
  await mockApp(page, postedBodies);

  await openFreeEditor(page);
  const select = productSelectOfFirstRow(page);
  await expect(select.locator('option[value="21"]')).toHaveCount(1);
  await expect(select.locator('option[value="22"]')).toHaveCount(1);
  await expect(select.locator('option[value="23"]')).toHaveCount(0);
  const labels = await select.locator('option').allTextContents();
  expect(labels.join(' ')).not.toContain('خدمة تركيب');
});

test('الحفظ الحرّ يرسل العقد الحرفي بالأرقام التسلسلية ويُبقي الوضع الحرّ مفعّلاً', async ({ page }) => {
  const postedBodies: Array<Record<string, unknown>> = [];
  await mockApp(page, postedBodies);

  await openFreeEditor(page);
  await page.getByTestId('free-supplier-select').selectOption('7');
  await productSelectOfFirstRow(page).selectOption('21');
  await page.locator('#ktra-grid-input-0-quantity').fill('2');
  await page.locator('#ktra-grid-input-0-unit_price').fill('90');
  await page.getByTestId('free-vat-percent').fill('16');

  await page.getByRole('button', { name: 'الأرقام (0/2)' }).click();
  await expect(page.getByText('اختيار الوحدات المرتجعة للمورد')).toBeVisible();
  await expect(page.getByText('اختيار الوحدات المباعة')).toHaveCount(0);
  await expect(page.getByRole('checkbox', { name: 'SN-001' })).toBeVisible();
  await page.getByRole('checkbox', { name: 'SN-001' }).check();
  await page.getByRole('checkbox', { name: 'SN-002' }).check();
  await page.getByRole('button', { name: 'حفظ الأرقام' }).click();
  await expect(page.getByRole('button', { name: 'الأرقام (2/2)' })).toBeVisible();

  await page.getByRole('button', { name: /حفظ المرتجع كمسودة/ }).click();
  await expect.poll(() => postedBodies.length).toBe(1);
  expect(postedBodies[0]).toEqual({
    original_invoice: null,
    supplier: 7,
    return_date: expect.any(String),
    reason: '',
    lines: [{
      product: 21,
      quantity: '2',
      unit_price: '90',
      vat_percent: '16',
      warehouse: 5,
      serials: ['SN-001', 'SN-002'],
    }],
  });
  await expect(page.getByText(/تم حفظ مرتجع الشراء/)).toBeVisible();
  await expect(page.getByTestId('free-mode-toggle')).toBeChecked();
});

test('الحفظ بلا أرقام لسطر متتبَّع يظهر رسالة التحقق ولا يرسل POST', async ({ page }) => {
  const postedBodies: Array<Record<string, unknown>> = [];
  await mockApp(page, postedBodies);

  await openFreeEditor(page);
  await page.getByTestId('free-supplier-select').selectOption('7');
  await productSelectOfFirstRow(page).selectOption('21');
  await page.locator('#ktra-grid-input-0-quantity').fill('2');
  await page.locator('#ktra-grid-input-0-unit_price').fill('90');
  await page.getByRole('button', { name: /حفظ المرتجع كمسودة/ }).click();

  await expect(
    page.getByText(
      'البند «منتج متتبّع» يتتبّع الأرقام التسلسلية — حدّد الأرقام التسلسلية المرتجعة.',
    ),
  ).toBeVisible();
  expect(postedBodies).toHaveLength(0);
});

test('الحفظ بلا مورد يظهر «اختر المورد.» ولا يرسل POST', async ({ page }) => {
  const postedBodies: Array<Record<string, unknown>> = [];
  await mockApp(page, postedBodies);

  await openFreeEditor(page);
  await page.getByRole('button', { name: /حفظ المرتجع كمسودة/ }).click();

  await expect(page.getByText('اختر المورد.')).toBeVisible();
  expect(postedBodies).toHaveLength(0);
});

test('فتح ?invoice=<id>&mode=free يبقي الوضع غير حرّ (الأولوية للفاتورة)', async ({ page }) => {
  const postedBodies: Array<Record<string, unknown>> = [];
  await mockApp(page, postedBodies);

  await page.goto('/purchase-returns?invoice=10&mode=free');
  await expect(page.getByTestId('free-mode-toggle')).toBeVisible();
  await expect(page.getByTestId('free-mode-toggle')).not.toBeChecked();
  await expect(page.getByLabel(/فاتورة الشراء الأصلية/)).toBeVisible();
  await expect(page.getByTestId('free-supplier-select')).toHaveCount(0);
});

test('فتح ?mode=free لا تغلبه مسودّة محفوظة غير حرّة ولا تطفئ الوضع الحرّ', async ({ page }) => {
  const postedBodies: Array<Record<string, unknown>> = [];
  await mockApp(page, postedBodies);

  // زيارة أولى بلا مسودّة تُنشئ قاعدة IndexedDB، ثم تُزرع المسودّة بمفتاح الخطّاف الحقيقي.
  await page.goto('/purchase-returns');
  await expect(page.getByTestId('return-reason')).toBeVisible({ timeout: 20000 });
  await seedNonFreeDraft(page, {
    originalInvoiceId: '',
    returnDate: '2026-12-05',
    supplierId: '',
    supplierName: '',
    reason: 'مسودّة غير حرّة محفوظة',
    lines: [{
      _idx: 0, product_id: '', product_name: '', quantity: '1', unit_price: '', total: '0',
    }],
    freeMode: false,
    vatPercent: '0',
  });

  await page.goto('/purchase-returns?mode=free');
  await expect(
    page.getByTestId('free-supplier-select').locator('option[value="7"]'),
  ).toHaveCount(1);
  await page.waitForTimeout(300);
  await expect(page.getByTestId('free-mode-toggle')).toBeChecked();
  await expect(page.getByTestId('return-reason')).toHaveValue('');
  await expect(page.getByTestId('draft-restored-banner')).toHaveCount(0);
});

test('تبديل الوضع ببنود مملوءة يسأل بحوار التطبيق: «إلغاء» يُبقي، و«متابعة» يمسح', async ({ page }) => {
  const postedBodies: Array<Record<string, unknown>> = [];
  await mockApp(page, postedBodies);

  await openFreeEditor(page);
  await productSelectOfFirstRow(page).selectOption('22');
  const toggle = page.getByTestId('free-mode-toggle');
  const dialog = page.getByRole('alertdialog');

  await toggle.click();
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText('تبديل الوضع يمسح البنود. متابعة؟');
  await expect(dialog.getByRole('button', { name: 'متابعة' })).toBeVisible();
  await dialog.getByRole('button', { name: 'إلغاء' }).click();
  await expect(dialog).toHaveCount(0);
  await expect(toggle).toBeChecked();
  await expect(productSelectOfFirstRow(page)).toHaveValue('22');

  await toggle.click();
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: 'متابعة' }).click();
  await expect(dialog).toHaveCount(0);
  await expect(toggle).not.toBeChecked();
  await expect(page.getByTestId('free-supplier-select')).toHaveCount(0);
  await expect(page.locator('table.ktra-grid tbody tr')).toHaveCount(1);
  await expect(productSelectOfFirstRow(page)).toHaveValue('');
});

test('فشل تحميل الموردين في الوضع الحرّ يُظهر رسالة إعادة المحاولة', async ({ page }) => {
  const postedBodies: Array<Record<string, unknown>> = [];
  await mockApp(page, postedBodies, { partnersStatus: 500 });

  await page.goto('/purchase-returns?mode=free');
  await expect(
    page.getByText(
      'تعذّر تحميل قائمة الموردين أو المستودعات. اضغط «تحديث» لإعادة المحاولة.',
    ),
  ).toBeVisible();
});
