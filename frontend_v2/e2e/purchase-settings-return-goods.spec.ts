import { test, expect, type Page, type Route } from '@playwright/test';
import { managerPermissionsBody } from './manager-permissions';

/**
 * PRET-M6g1 — إعداد «إخراج البضاعة عند ترحيل مرتجع الفاتورة» في شاشة
 * إعدادات الشراء: ثلاث حالات (ask/always/never) تُقرأ وتُحفظ عبر
 * `logistics/purchase-settings/current/`، والغائب من الردّ يُطبَّع إلى ask.
 */

const USER_ID = 'purchase-settings-return-goods-e2e-user';
const SECTION_ID = 'return-goods-on-post';
const RETURN_GOODS_VALUES = ['ask', 'always', 'never'] as const;

const BASE_SETTINGS = {
  purchase_default_price_strategy: 'LAST_PURCHASE',
  default_cash_account: null,
  use_purchase_orders: false,
  receive_on_post: true,
  receipt_doc_label: 'إرسالية شراء',
  standalone_receipt_label: 'سند استلام',
  allow_standalone_receipt: true,
  allow_edit_receipt: true,
  serial_entry_mode: 'off',
  default_lead_time_days: 14,
  review_period_days: 30,
  forecast_alpha: '0.25',
  forecast_beta: '0.15',
  forecast_history_weeks: 26,
  forecast_trend_cap_ratio: '0.33',
  forecast_safety_factor: '1.28',
};

type ApiStub = {
  patches: Array<Record<string, unknown>>;
  settings: Record<string, unknown>;
  gets: number;
};

async function install(page: Page, initialSettings: Record<string, unknown>): Promise<ApiStub> {
  const stub: ApiStub = {
    patches: [],
    settings: { ...BASE_SETTINGS, ...initialSettings },
    gets: 0,
  };

  await page.addInitScript((userId) => {
    localStorage.setItem('token', 'purchase-settings-return-goods-e2e-token');
    localStorage.setItem('userId', userId);
    localStorage.setItem('tenantId', '1');
  }, USER_ID);

  await page.route('**/*', async (route: Route) => {
    const request = route.request();
    const url = new URL(request.url());
    const isApi = url.port === '8000' || url.pathname.startsWith('/api/');
    if (!isApi) return route.continue();

    const method = request.method();
    const path = url.pathname;
    const json = (body: unknown, status = 200) =>
      route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });

    if (method === 'GET' && path.endsWith(`/hr/users/${USER_ID}/`)) {
      return json({
        id: USER_ID,
        name: 'Purchase Settings Return Goods Tester',
        role: 'manager',
        email: 'purchase-settings-return-goods@example.test',
        employmentStatus: 'active',
        isApproved: true,
        isEmailVerified: true,
      });
    }
    if (method === 'GET' && path.endsWith('/tenants/companies/my-companies/')) {
      return json([{
        id: 1, role: 'manager', is_default: true, created_at: '2026-01-01T00:00:00Z',
        can_access_import: false,
        tenant: {
          TenantID: 1, CompanyName: 'شركة إعدادات الشراء', SubscriptionPlan: 'Enterprise',
          Status: 'Active', CreatedAt: '2026-01-01T00:00:00Z', import_enabled: false,
          template: 'general', managed_by: null,
        },
      }]);
    }
    if (method === 'GET' && path.endsWith('/permissions/me/')) {
      return json(managerPermissionsBody());
    }
    if (method === 'HEAD' && path.endsWith('/health/')) {
      return route.fulfill({ status: 200, body: '' });
    }
    // نقاط إقلاع القشرة/الشاشة التي يطلبها التطبيق فعلاً — تُردّ فارغة بشكلها.
    if (method === 'GET' && (
      path.endsWith('/accounting/accounts/')
      || path.endsWith('/logistics/clearance-item-types/')
      || path.endsWith('/tenants/settings/current/')
      || path.endsWith('/tenants/branches/')
      || path.endsWith('/mapper/notifications/')
      || path.endsWith('/platform-staff/me/')
      || path.endsWith('/logistics/purchase-rfqs/')
      || path.endsWith('/support-access/')
      || path.endsWith('/logistics/import-journey/')
      || path.endsWith('/customer-notes/')
    )) {
      return json(
        path.endsWith('/tenants/settings/current/') ? {} : [],
      );
    }

    if (path.endsWith('/logistics/purchase-settings/current/')) {
      if (method === 'GET') {
        stub.gets += 1;
        return json(stub.settings);
      }
      if (method === 'PATCH') {
        const body = JSON.parse(request.postData() || '{}') as Record<string, unknown>;
        stub.patches.push(body);
        if (
          Object.prototype.hasOwnProperty.call(body, 'return_goods_on_post')
          && !RETURN_GOODS_VALUES.includes(
            body.return_goods_on_post as (typeof RETURN_GOODS_VALUES)[number],
          )
        ) {
          return json({
            return_goods_on_post: [
              `"${String(body.return_goods_on_post)}" is not a valid choice.`,
            ],
          }, 400);
        }
        stub.settings = { ...stub.settings, ...body };
        return json(stub.settings);
      }
      return json({ detail: 'Method not allowed.' }, 405);
    }

    if (method === 'GET') return json({ detail: 'Not found.' }, 404);
    return json({ detail: 'Method not allowed.' }, 405);
  });

  return stub;
}

const section = (page: Page) => page.locator(`[data-settings-section="${SECTION_ID}"]`);

const radio = (page: Page, name: string) => section(page).getByRole('radio', { name });

async function openSection(page: Page) {
  await page.goto('/purchase-settings');
  const card = page.getByTestId(`settings-card-${SECTION_ID}`);
  await expect(card).toBeVisible({ timeout: 30_000 });
  await card.click();
  await expect(section(page)).toBeVisible();
}

test('الإعداد المحفوظ never ⇒ «لا تُخرج أبداً» مختار والآخران غير مختارين', async ({ page }) => {
  await install(page, { return_goods_on_post: 'never' });
  await openSection(page);

  await expect(radio(page, 'لا تُخرج أبداً')).toBeChecked();
  await expect(radio(page, 'اسأل عند الترحيل (الافتراضي)')).not.toBeChecked();
  await expect(radio(page, 'أخرِج دائماً')).not.toBeChecked();
});

test('غياب الإعداد من الرد ⇒ «اسأل عند الترحيل (الافتراضي)» مختار', async ({ page }) => {
  const stub = await install(page, {});
  await openSection(page);

  await expect(radio(page, 'اسأل عند الترحيل (الافتراضي)')).toBeChecked();
  expect(stub.gets).toBeGreaterThanOrEqual(1);
  await expect(page.locator('.ktra-banner--err')).toHaveCount(0);
});

test('اختيار «أخرِج دائماً» ثم حفظ ⇒ PATCH يحمل always وتظهر رسالة النجاح', async ({ page }) => {
  const stub = await install(page, { return_goods_on_post: 'ask' });
  await openSection(page);

  await radio(page, 'أخرِج دائماً').check();
  await page.getByRole('button', { name: 'حفظ', exact: true }).click();

  await expect.poll(() => stub.patches.length).toBeGreaterThan(0);
  expect(stub.patches[stub.patches.length - 1].return_goods_on_post).toBe('always');
  await expect(page.getByText('حُفظت إعدادات الشراء بنجاح.')).toBeVisible();
});
