/**
 * PRET-M6d — «إخراج البضاعة المستلمة عند الترحيل» في مرتجع الفاتورة.
 *
 * الفجوة التي يقيسها: `post-to-accounting` كان يُرسَل بجسم `{}` للمرتجع، فلا
 * يُسأل أحد عن `ship_goods_on_post`، والمستخدم لا يملك أن يقول «لا» ولا يعرف
 * أن البضاعة ستخرج. هنا يُثبَت أن السؤال يقع عند الترحيل من مسارَي المحرّر
 * واللوحة، وأن الجواب يصل الخادم، وأن الإلغاء لا يُرسل طلباً.
 *
 * الـstub يطابق الخادم شكلاً: مرتجع مسودّة (95) `return_mode: "invoice"`
 * بأصل 88، وبندٌ كميته 3 و`return_of_item: 501`، و`returnable-lines/` يعيد
 * U=2 لذلك البند ⇒ Y=1. وردّ الرفض نصّه الحرفي من
 * `logistics/services/return_guards.py` (`_assert_invoice_return_availability`).
 */
import { expect, test, type Page } from '@playwright/test';

test.use({ serviceWorkers: 'block' });

const SHOTS = 'e2e/purchase-return-split-shots';

const REJECTION =
  '1 مستلمة: أنشئ مرتجع إرسالية أولاً أو اختر الإخراج عند الترحيل';

type Calls = { returnable: number; settings: number; invoiceAfterLoad: number };
type Posted = { body: Record<string, unknown> };

interface OpenOptions {
  setting?: 'ask' | 'always' | 'never';
  returnMode?: 'invoice' | 'legacy_combined';
  /**
   * U لذلك البند في `returnable-lines/` (Q=4 وC=0 ثابتان، فـR = 4 − U)؛
   * 3 تعني Y=0 مع كمية 3 لأن U ≥ الكمية.
   */
  u?: string;
  /** `ship_goods_on_post` المحفوظة على المرتجع (افتراض المربّع). */
  shipGoodsOnPost?: boolean;
  rejectWhenShipFalse?: boolean;
  /** `returnable-lines/` يعيد 500. */
  returnableFails?: boolean;
  /** `purchase-settings/current/` يعيد 500. */
  settingsFail?: boolean;
  /**
   * كمية البند في GET الفاتورة أثناء تحميل المحرّر — ما يصل النموذج. كل GET
   * بعد اكتمال التحميل يعيد `'3.0000'` (الحالة المحفوظة عند الترحيل).
   */
  loadedQuantity?: string;
  /** ردّ `purchase-settings/current/` لا يُرسَل حتى يُحَلّ هذا الوعد. */
  settingsGate?: Promise<void>;
  /** ردّ `returnable-lines/` لا يُرسَل حتى يُحَلّ هذا الوعد. */
  returnableGate?: Promise<void>;
}

const RETURN_INVOICE = (opts: OpenOptions = {}, quantity = '3.0000') => ({
  id: 95,
  invoice_number: 'PRET-0095',
  invoice_name: 'مرتجع مسودّة',
  invoice_date: '2026-12-11',
  partner: 4,
  partner_name: 'مورد الاختبار',
  currency: 1,
  currency_code: 'ILS',
  exchange_rate: 1,
  subtotal: 30,
  discount_amount: 0,
  tax_rate: 0,
  tax_amount: 0,
  grand_total: 30,
  invoice_type: 'local',
  status: 'completed',
  payment_type: 'credit',
  is_posted: false,
  is_return: true,
  return_mode: opts.returnMode ?? 'invoice',
  original_invoice: 88,
  original_invoice_number: 'PINV-0088',
  ship_goods_on_post: opts.shipGoodsOnPost ?? true,
  receipt_status: 'not_received',
  receipt_status_display: 'غير مستلمة',
  amount_paid: 0,
  remaining_balance: 30,
  payment_status: 'unpaid',
  payment_status_display: 'غير مدفوعة',
  fees_total: '0',
  payable_total: '30',
  supplier_balance_current: '30',
  items: [{
    id: 951,
    product: 71,
    product_name: 'منتج الاختبار',
    name: 'منتج الاختبار',
    quantity,
    received_quantity: '0.0000',
    remaining_quantity: quantity,
    unit_price: '10.0000',
    total_price: '30.00',
    return_of_item: 501,
    serials: [],
  }],
  fees: [],
  payment_details: [],
  created_at: '2026-12-11T00:00:00Z',
  updated_at: '2026-12-11T00:00:00Z',
});

/** نموذج الكميات: U = max(0, Q − C − R)، وreturnable = Q − C (Q=4 وC=0). */
const RETURN_LINES = (u: string) => ({
  original_invoice: 88,
  invoice_number: 'PINV-0088',
  partner: 4,
  partner_name: 'مورد الاختبار',
  lines: [{
    return_of_item: 501,
    product: 71,
    name: 'منتج الاختبار',
    unit_price: '10.0000',
    invoiced_qty: '4.0000',
    returned_qty: '0.0000',
    remaining_qty: '4.0000',
    Q: '4.0000',
    R: (4 - Number(u)).toFixed(4),
    C: '0.0000',
    U: u,
    returnable: '4.0000',
    locked_unit_price: '10.0000',
    return_mode: 'invoice',
  }],
});

const openReturn = async (
  page: Page,
  opts: OpenOptions = {},
): Promise<{ calls: Calls; posts: Posted[] }> => {
  const calls: Calls = { returnable: 0, settings: 0, invoiceAfterLoad: 0 };
  const posts: Posted[] = [];
  // `loaded` يُرفع بعد اكتمال تحميل المحرّر (أسفل الدالة)، لا بعدّ طلبات GET:
  // وضع التطوير قد يجلب الفاتورة مرّتين عند التحميل (StrictMode)، فعدّاد «أول
  // GET» يخطئ. ما قبل الرفع = ما في النموذج، وما بعده = الحالة المحفوظة.
  let loaded = false;
  await page.addInitScript(() => {
    localStorage.setItem('token', 'pret-m6d-token');
    localStorage.setItem('userId', 'pret-m6d-user');
    localStorage.setItem('tenantId', '1');
    localStorage.setItem('ktra_ui_mode::1', 'advanced');
  });
  await page.route('**/*', async (route) => {
    const url = new URL(route.request().url());
    const isApi = url.port === '8000' || url.pathname.startsWith('/api/');
    if (!isApi) return route.continue();
    const json = (body: unknown, status = 200) => route.fulfill({
      status, contentType: 'application/json', body: JSON.stringify(body),
    });
    if (url.pathname.endsWith('/hr/users/pret-m6d-user/')) {
      return json({
        id: 'pret-m6d-user', name: 'مختبِر إخراج المرتجع', role: 'manager',
        email: 'pret-m6d@example.test', employmentStatus: 'active',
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
        permissions: [
          'purchase.invoice.view', 'purchase.invoice.create',
          'purchase.invoice.edit', 'purchase.invoice.post',
        ],
      });
    }
    if (url.pathname.endsWith('/health/')) {
      return route.fulfill({ status: 200, contentType: 'text/plain', body: 'OK' });
    }
    if (url.pathname.endsWith('/logistics/purchase-settings/current/')) {
      if (opts.settingsGate) await opts.settingsGate;
      if (opts.settingsFail) {
        await json({ error: 'تعذّر' }, 500);
        calls.settings += 1;
        return;
      }
      await json({
        purchase_default_price_strategy: 'last',
        default_cash_account: null,
        receive_on_post: true,
        return_goods_on_post: opts.setting ?? 'ask',
        receipt_doc_label: 'إرسالية شراء',
        standalone_receipt_label: 'سند استلام',
        allow_standalone_receipt: true, allow_edit_receipt: true,
        serial_entry_mode: 'off',
      });
      calls.settings += 1;
      return;
    }
    if (url.pathname.endsWith('/purchase-invoices/88/returnable-lines/')) {
      calls.returnable += 1;
      if (opts.returnableGate) await opts.returnableGate;
      if (opts.returnableFails) return json({ error: 'تعذّر' }, 500);
      return json(RETURN_LINES(opts.u ?? '2.0000'));
    }
    if (url.pathname.endsWith('/purchase-invoices/95/post-to-accounting/')) {
      const body = JSON.parse(route.request().postData() || '{}');
      posts.push({ body });
      if (opts.rejectWhenShipFalse && body.ship_goods_on_post === false) {
        return json({ error: REJECTION }, 400);
      }
      return json({ journal_id: 777, message: 'تم الترحيل بنجاح' });
    }
    if (url.pathname.endsWith('/purchase-invoices/95/')) {
      // جلب الفاتورة المحفوظة قبل الترحيل (لا إعادة التحميل بعده).
      if (loaded && posts.length === 0) calls.invoiceAfterLoad += 1;
      const quantity = !loaded && opts.loadedQuantity ? opts.loadedQuantity : '3.0000';
      return json(RETURN_INVOICE(opts, quantity));
    }
    if (url.pathname.endsWith('/logistics/purchase-invoices/')) {
      return json({ count: 1, results: [] });
    }
    return json([]);
  });
  await page.goto('/purchase-invoices/95');
  await expect(page.getByText('PRET-0095').first()).toBeVisible({ timeout: 20000 });
  // الإعدادات المعلّقة تُبقي الشبكة مشغولة، فلا ننتظر سكونها حينها.
  if (!opts.settingsGate) await page.waitForLoadState('networkidle');
  loaded = true;
  return { calls, posts };
};

const clickToolbarPost = async (page: Page) => {
  await page.getByRole('button', { name: /^ترحيل/ }).first().click();
};

test('ask: النافذة تعرض إخراج 1، والتأكيد يرسل ship_goods_on_post=true', async ({ page }) => {
  const { posts } = await openReturn(page);

  await clickToolbarPost(page);
  await expect(page.getByText('إخراج 1 من المخزن الآن؟')).toBeVisible();
  await page.screenshot({ path: `${SHOTS}/10-return-ship-prompt.png`, fullPage: true });

  await page.getByRole('alertdialog').getByRole('button', { name: 'ترحيل', exact: true }).click();

  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0].body).toEqual({ ship_goods_on_post: true });
});

test('إلغاء checkbox: الجسم false، ورسالة الخادم تظهر حرفياً', async ({ page }) => {
  const { posts } = await openReturn(page, { rejectWhenShipFalse: true });

  await clickToolbarPost(page);
  await expect(page.getByText('إخراج 1 من المخزن الآن؟')).toBeVisible();
  await page.getByRole('alertdialog').getByRole('checkbox').uncheck();
  await page.getByRole('alertdialog').getByRole('button', { name: 'ترحيل', exact: true }).click();

  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0].body).toEqual({ ship_goods_on_post: false });
  await expect(page.getByText(REJECTION)).toBeVisible();
  await page.screenshot({ path: `${SHOTS}/11-return-ship-rejected.png`, fullPage: true });
});

test('إلغاء النافذة: لا طلب post-to-accounting إطلاقاً', async ({ page }) => {
  const { posts } = await openReturn(page);

  await clickToolbarPost(page);
  await expect(page.getByText('إخراج 1 من المخزن الآن؟')).toBeVisible();
  await page.getByRole('alertdialog').getByRole('button', { name: 'إلغاء' }).click();

  await expect(page.getByRole('alertdialog')).toHaveCount(0);
  // لا نكتفي بفحص 0 فور الإغلاق: ترحيلٌ متأخّر بعد الإلغاء كان سيمرّ. ننتظر
  // حتى تستقرّ الشبكة والواجهة (زرّ الترحيل غير مشغول) ثم نفحص.
  await page.waitForLoadState('networkidle');
  await expect(page.getByRole('button', { name: /^ترحيل/ }).first()).toBeEnabled();
  expect(posts.length).toBe(0);
});

test('الإعداد always: لا نافذة، والجسم بلا ship_goods_on_post', async ({ page }) => {
  const { calls, posts } = await openReturn(page, { setting: 'always' });
  // الإعداد وصل فعلاً قبل الضغط — وإلا مرّ الاختبار لأن «لم يصل» لا لأن «always».
  await expect.poll(() => calls.settings).toBeGreaterThan(0);

  await clickToolbarPost(page);

  await expect.poll(() => posts.length).toBe(1);
  await expect(page.getByRole('alertdialog')).toHaveCount(0);
  expect(posts[0].body).toEqual({});
  expect(calls.returnable).toBe(0);
  expect(calls.invoiceAfterLoad).toBe(0);
});

test('الإعداد never: لا نافذة ولا returnable-lines ولا جلب للفاتورة المحفوظة، والجسم {}', async ({ page }) => {
  const { calls, posts } = await openReturn(page, { setting: 'never' });
  await expect.poll(() => calls.settings).toBeGreaterThan(0);

  await clickToolbarPost(page);

  await expect.poll(() => posts.length).toBe(1);
  await expect(page.getByRole('alertdialog')).toHaveCount(0);
  expect(posts[0].body).toEqual({});
  expect(calls.returnable).toBe(0);
  expect(calls.invoiceAfterLoad).toBe(0);
});

test('ship_goods_on_post المحفوظة false: المربّع غير مؤشَّر والتأكيد يرسل false', async ({ page }) => {
  const { posts } = await openReturn(page, { shipGoodsOnPost: false });

  await clickToolbarPost(page);
  await expect(page.getByText('إخراج 1 من المخزن الآن؟')).toBeVisible();
  await expect(page.getByRole('alertdialog').getByRole('checkbox')).not.toBeChecked();

  await page.getByRole('alertdialog').getByRole('button', { name: 'ترحيل', exact: true }).click();

  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0].body).toEqual({ ship_goods_on_post: false });
});

test('حارس الترحيل المزدوج في الشريط: ضغطتان متزامنتان ⇒ returnable واحد ونافذة واحدة وPOST واحد', async ({ page }) => {
  let releaseReturnable: () => void = () => {};
  const returnableGate = new Promise<void>((resolve) => { releaseReturnable = resolve; });
  const { calls, posts } = await openReturn(page, { returnableGate });

  const postButton = page.getByRole('button', { name: /^ترحيل/ }).first();
  await expect(postButton).toBeEnabled();
  // ضغطتان في المهمّة المتزامنة نفسها قبل أي إعادة تصيير: كلتاهما ترى posting=false.
  await postButton.evaluate((el) => {
    (el as HTMLButtonElement).click();
    (el as HTMLButtonElement).click();
  });
  await expect.poll(() => calls.returnable).toBeGreaterThan(0);
  await expect(page.getByRole('button', { name: /^\.\.\.ترحيل/ }).first()).toBeDisabled();

  releaseReturnable();
  await expect(page.getByText('إخراج 1 من المخزن الآن؟')).toBeVisible();
  expect(calls.returnable).toBe(1);
  await expect(page.getByRole('alertdialog')).toHaveCount(1);
  await expect(page.getByRole('button', { name: /^\.\.\.ترحيل/ }).first()).toBeDisabled();
  await page.getByRole('alertdialog').getByRole('button', { name: 'ترحيل', exact: true }).click();

  await expect.poll(() => posts.length).toBe(1);
  // إشارة الاكتمال: «...ترحيل» يعود «ترحيل» في `finally` بعد معالجة ردّ الـPOST
  // وإعادة التحميل، فأي POST ثانٍ كان سيصل قبلها. لا نومَ ثابت.
  await expect(page.getByRole('button', { name: /^ترحيل/ }).first()).toBeEnabled();
  expect(posts.length).toBe(1);
  expect(posts[0].body).toEqual({ ship_goods_on_post: true });
});

test('حارس الترحيل المزدوج في اللوحة: ضغطتان متزامنتان ⇒ returnable واحد ونافذة واحدة وPOST واحد', async ({ page }) => {
  let releaseReturnable: () => void = () => {};
  const returnableGate = new Promise<void>((resolve) => { releaseReturnable = resolve; });
  const { calls, posts } = await openReturn(page, { returnableGate });

  await page.getByRole('button', { name: 'تحرير' }).first().click();
  await page.getByRole('tab', { name: 'المحاسبة والقيد' }).click();
  const panel = page.getByTestId('purchase-invoice-accounting-panel');
  const postButton = panel.getByRole('button', { name: 'ترحيل للمحاسبة' });
  await expect(postButton).toBeEnabled();
  // ضغطتان في المهمّة المتزامنة نفسها قبل أي إعادة تصيير: كلتاهما ترى posting=false.
  await postButton.evaluate((el) => {
    (el as HTMLButtonElement).click();
    (el as HTMLButtonElement).click();
  });
  await expect.poll(() => calls.returnable).toBeGreaterThan(0);
  await expect(postButton).toBeDisabled();

  releaseReturnable();
  await expect(page.getByText('إخراج 1 من المخزن الآن؟')).toBeVisible();
  expect(calls.returnable).toBe(1);
  await expect(page.getByRole('alertdialog')).toHaveCount(1);
  await expect(postButton).toBeDisabled();
  await page.getByRole('alertdialog').getByRole('button', { name: 'ترحيل', exact: true }).click();

  await expect.poll(() => posts.length).toBe(1);
  // إشارة الاكتمال: زرّ اللوحة يعود مفعَّلاً في `finally` بعد معالجة ردّ الـPOST
  // وإعادة التحميل، فأي POST ثانٍ كان سيصل قبلها. لا نومَ ثابت.
  await expect(postButton).toBeEnabled();
  expect(posts.length).toBe(1);
  expect(posts[0].body).toEqual({ ship_goods_on_post: true });
});

test('شريط المحرّر: Y من البنود المحفوظة لا من النموذج (النموذج 2 والمحفوظ 3 ⇒ إخراج 1)', async ({ page }) => {
  // U=2: كمية النموذج 2 ⇒ Y=0 لو حُسبت منه؛ الخادم يرحّل المحفوظ 3 ⇒ Y=1.
  const { posts } = await openReturn(page, { loadedQuantity: '2.0000' });

  await clickToolbarPost(page);
  await expect(page.getByText('إخراج 1 من المخزن الآن؟')).toBeVisible();
  expect(posts.length).toBe(0);
  await page.getByRole('alertdialog').getByRole('button', { name: 'ترحيل', exact: true }).click();

  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0].body).toEqual({ ship_goods_on_post: true });
});

test('ضغط «ترحيل» قبل وصول الإعدادات: لا ترحيل حتى تصل، ثم تظهر النافذة', async ({ page }) => {
  let releaseSettings: () => void = () => {};
  const settingsGate = new Promise<void>((resolve) => { releaseSettings = resolve; });
  const { calls, posts } = await openReturn(page, { settingsGate });

  await clickToolbarPost(page);
  // مهلةٌ كانت تكفي الشيفرة لترحّل لو كانت ستفعل — ثم: لا POST ولا نافذة.
  await page.waitForTimeout(500);
  expect(calls.settings).toBe(0);
  expect(posts.length).toBe(0);
  await expect(page.getByRole('alertdialog')).toHaveCount(0);

  releaseSettings();
  await expect(page.getByText('إخراج 1 من المخزن الآن؟')).toBeVisible();
  expect(posts.length).toBe(0);
  await page.getByRole('alertdialog').getByRole('button', { name: 'ترحيل', exact: true }).click();

  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0].body).toEqual({ ship_goods_on_post: true });
});

test('U=3 (Y=0): لا نافذة، والجسم بلا ship_goods_on_post', async ({ page }) => {
  const { calls, posts } = await openReturn(page, { u: '3.0000' });

  await clickToolbarPost(page);

  await expect.poll(() => posts.length).toBe(1);
  await expect(page.getByRole('alertdialog')).toHaveCount(0);
  expect(posts[0].body).toEqual({});
  // جُلب returnable-lines فعلاً، فمنع النافذةَ Y=0 لا غيابُ الجلب.
  expect(calls.returnable).toBe(1);
});

test('فشل returnable-lines (500): لا نافذة، وطلب واحد بلا ship_goods_on_post', async ({ page }) => {
  const { calls, posts } = await openReturn(page, { returnableFails: true });

  await clickToolbarPost(page);

  await expect.poll(() => posts.length).toBe(1);
  await expect(page.getByRole('alertdialog')).toHaveCount(0);
  await page.waitForLoadState('networkidle');
  expect(posts.length).toBe(1);
  expect(posts[0].body).toEqual({});
  expect(calls.returnable).toBe(1);
});

test('فشل الإعدادات (500): لا نافذة ولا جلب returnable-lines، وطلب واحد بلا ship_goods_on_post', async ({ page }) => {
  const { calls, posts } = await openReturn(page, { settingsFail: true });

  await clickToolbarPost(page);

  await expect.poll(() => posts.length).toBe(1);
  await expect(page.getByRole('alertdialog')).toHaveCount(0);
  await page.waitForLoadState('networkidle');
  expect(posts.length).toBe(1);
  expect(posts[0].body).toEqual({});
  expect(calls.returnable).toBe(0);
  expect(calls.invoiceAfterLoad).toBe(0);
});

test('legacy_combined: لا نافذة ولا نداء returnable-lines', async ({ page }) => {
  const { calls, posts } = await openReturn(page, { returnMode: 'legacy_combined' });

  await clickToolbarPost(page);

  await expect.poll(() => posts.length).toBe(1);
  await expect(page.getByRole('alertdialog')).toHaveCount(0);
  expect(posts[0].body).toEqual({});
  expect(calls.returnable).toBe(0);
});

test('تبويب المحاسبة: رفض «مستلمة» يظهر حرفياً في لافتة اللوحة أيضاً', async ({ page }) => {
  const { posts } = await openReturn(page, { rejectWhenShipFalse: true });

  await page.getByRole('button', { name: 'تحرير' }).first().click();
  await page.getByRole('tab', { name: 'المحاسبة والقيد' }).click();
  await page.getByRole('button', { name: 'ترحيل للمحاسبة' }).click();

  await expect(page.getByText('إخراج 1 من المخزن الآن؟')).toBeVisible();
  await page.getByRole('alertdialog').getByRole('checkbox').uncheck();
  await page.getByRole('alertdialog').getByRole('button', { name: 'ترحيل', exact: true }).click();

  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0].body).toEqual({ ship_goods_on_post: false });
  const panel = page.getByTestId('purchase-invoice-accounting-panel');
  await expect(panel.getByText(REJECTION)).toBeVisible();
});

test('تبويب المحاسبة للمرتجع: المعاينة غائبة والسطر البديل ظاهر، وزرّه يمرّ بالنافذة', async ({ page }) => {
  const { posts } = await openReturn(page);

  // تبويب المحاسبة من تبويبات التحرير (وضع العرض يعرض سياق المستند فقط).
  await page.getByRole('button', { name: 'تحرير' }).first().click();
  await page.getByRole('tab', { name: 'المحاسبة والقيد' }).click();

  await expect(
    page.getByText('قيد المرتجع يُحسب عند الترحيل ويظهر في دفتر اليومية.'),
  ).toBeVisible();
  await expect(page.getByText('معاينة القيد المحاسبي')).toHaveCount(0);
  await page.screenshot({ path: `${SHOTS}/12-return-accounting-tab.png`, fullPage: true });

  await page.getByRole('button', { name: 'ترحيل للمحاسبة' }).click();
  await expect(page.getByText('إخراج 1 من المخزن الآن؟')).toBeVisible();
  await page.getByRole('alertdialog').getByRole('button', { name: 'ترحيل', exact: true }).click();

  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0].body).toEqual({ ship_goods_on_post: true });
});
