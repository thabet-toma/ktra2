import { test } from 'node:test';
import assert from 'node:assert/strict';
import type { PurchaseInvoiceDto } from '../types/purchaseInvoice.ts';
import {
  normalizeReturnGoodsOnPost,
  purchaseReturnLabel,
  resolveReturnShipOnPost,
  returnOnPostInvoiceFromDto,
  returnReceivedPortion,
  returnShipPreconditions,
  returnShipPromptNeeded,
  returnShipSettingAllowsPrompt,
  settingsReturnGoodsOnPost,
  splitReturnQuantity,
  summarizeReturnSplit,
  toQty,
  type ReturnOnPostInvoice,
  type ReturnShipPreconditionsInput,
  type ReturnShipPromptInput,
} from './purchaseReturnSplit.ts';

// PRET-M6b: نموذج الكميات (Q مفوتر · R مستلم · C مرتجع سابقاً · U = Q − C − R).
// المرتجع x ينقسم: notReceived = min(x, U) تسوية، وreceived = x − notReceived مستلم.

test('purchaseReturnLabel: invoice مرتجع فاتورة، وغيره (ومنه الغائب) مرتجع قديم', () => {
  assert.equal(purchaseReturnLabel('invoice'), 'مرتجع فاتورة');
  assert.equal(purchaseReturnLabel('legacy_combined'), 'مرتجع قديم');
  assert.equal(purchaseReturnLabel(undefined), 'مرتجع قديم');
});

test('toQty: نصوص Decimal وأرقام تُقرَّب لأربع منازل', () => {
  assert.equal(toQty('2.5000'), 2.5);
  assert.equal(toQty('1.23456'), 1.2346);
  assert.equal(toQty(4), 4);
  assert.equal(toQty('-2.5000'), -2.5, 'السالب يبقى سالباً — المتصل يقرّر');
});

test('toQty: غير المنتهي والفارغ وغير الرقمي صفر', () => {
  assert.equal(toQty(''), 0);
  assert.equal(toQty('   '), 0);
  assert.equal(toQty('abc'), 0);
  assert.equal(toQty(Number.NaN), 0);
  assert.equal(toQty(Number.POSITIVE_INFINITY), 0);
  assert.equal(toQty(Number.NEGATIVE_INFINITY), 0);
  assert.equal(toQty(null), 0);
  assert.equal(toQty(undefined), 0);
});

test('مثال المالك: Q=4 R=2 C=0 ⇒ U=2، وx=2 كلها غير مستلمة', () => {
  assert.deepEqual(
    splitReturnQuantity({ quantity: 2, U: 2, returnable: 4 }),
    { quantity: 2, notReceived: 2, received: 0, exceeds: false, invalid: false },
  );
});

test('x > U: الجزء الزائد مستلم', () => {
  // Q=4 R=1 C=0 ⇒ U=3، x=3 ⇒ 3/0.
  assert.deepEqual(
    splitReturnQuantity({ quantity: 3, U: 3, returnable: 4 }),
    { quantity: 3, notReceived: 3, received: 0, exceeds: false, invalid: false },
  );
  // Q=4 R=2 ⇒ U=2، x=3 ⇒ 2/1.
  assert.deepEqual(
    splitReturnQuantity({ quantity: 3, U: 2, returnable: 4 }),
    { quantity: 3, notReceived: 2, received: 1, exceeds: false, invalid: false },
  );
});

test('كل الكمية مستلمة (U=0): لا تسوية', () => {
  assert.deepEqual(
    splitReturnQuantity({ quantity: 2, U: 0, returnable: 4 }),
    { quantity: 2, notReceived: 0, received: 2, exceeds: false, invalid: false },
  );
});

test('x > returnable ⇒ exceeds، والتقسيم على الكمية كما هي', () => {
  assert.deepEqual(
    splitReturnQuantity({ quantity: 5, U: 2, returnable: 4 }),
    { quantity: 5, notReceived: 2, received: 3, exceeds: true, invalid: false },
  );
  // x = returnable بالضبط ⇒ لا exceeds.
  assert.deepEqual(
    splitReturnQuantity({ quantity: 4, U: 2, returnable: 4 }),
    { quantity: 4, notReceived: 2, received: 2, exceeds: false, invalid: false },
  );
});

test('نصوص Decimal وأخطاء float لا تتسرّب', () => {
  assert.deepEqual(
    splitReturnQuantity({ quantity: '2.5000', U: '0.5000', returnable: '4.0000' }),
    { quantity: 2.5, notReceived: 0.5, received: 2, exceeds: false, invalid: false },
  );
  // 0.3 − 0.1 = 0.19999999999999998 في JavaScript — يجب أن تخرج 0.2.
  assert.equal(
    splitReturnQuantity({ quantity: '0.3000', U: '0.1000', returnable: '1.0000' }).received,
    0.2,
  );
});

test('مدخلات غير صالحة ⇒ invalid بجزئين صفر', () => {
  for (const quantity of ['', 'abc', Number.NaN, Number.POSITIVE_INFINITY, null]) {
    assert.deepEqual(
      splitReturnQuantity({ quantity, U: 1, returnable: 4 }),
      { quantity: 0, notReceived: 0, received: 0, exceeds: false, invalid: true },
      String(quantity),
    );
  }
  assert.equal(splitReturnQuantity({ quantity: 0, U: 1, returnable: 4 }).invalid, true);
  assert.equal(splitReturnQuantity({ quantity: -3, U: 1, returnable: 4 }).invalid, true);
});

test('U سالب أو أكبر من returnable يُقصّ إلى [0, returnable]', () => {
  assert.deepEqual(
    splitReturnQuantity({ quantity: 2, U: -5, returnable: 4 }),
    { quantity: 2, notReceived: 0, received: 2, exceeds: false, invalid: false },
  );
  // U=9 مقصوصة إلى 4: x=5 ⇒ 4/1 لا 5/0.
  assert.deepEqual(
    splitReturnQuantity({ quantity: 5, U: 9, returnable: 4 }),
    { quantity: 5, notReceived: 4, received: 1, exceeds: true, invalid: false },
  );
});

test('summarize: يجمع ويعدّ المتجاوز وغير الصالح بدقّة أربع منازل', () => {
  const summary = summarizeReturnSplit([
    { quantity: '0.1000', U: '1.0000', returnable: '1.0000' },
    { quantity: '0.2000', U: '1.0000', returnable: '1.0000' },
  ]);
  assert.deepEqual(summary, {
    notReceived: 0.3,
    received: 0,
    exceedingCount: 0,
    invalidCount: 0,
  });
  // 0.1 + 0.2 = 0.30000000000000004 في JavaScript — يجب أن تخرج 0.3 بالضبط.
  assert.equal(summary.notReceived, 0.3);
});

test('legacy_combined: الكمية كلها بالمسار القديم بلا تسوية ولا مستلم', () => {
  assert.deepEqual(
    splitReturnQuantity({ quantity: 3, U: 2, returnable: 4, returnMode: 'legacy_combined' }),
    { quantity: 3, notReceived: 0, received: 0, legacyOut: 3, exceeds: false, invalid: false },
  );
});

test('legacy_combined: تجاوز returnable يبقى exceeds', () => {
  assert.deepEqual(
    splitReturnQuantity({ quantity: 5, U: 2, returnable: 4, returnMode: 'legacy_combined' }),
    { quantity: 5, notReceived: 0, received: 0, legacyOut: 5, exceeds: true, invalid: false },
  );
});

test('legacy_combined: مدخل غير صالح يبقى invalid بلا كمية قديمة', () => {
  assert.deepEqual(
    splitReturnQuantity({ quantity: 0, U: 2, returnable: 4, returnMode: 'legacy_combined' }),
    { quantity: 0, notReceived: 0, received: 0, exceeds: false, invalid: true },
  );
});

test('summarize: يجمع legacyOut بالدقّة نفسها', () => {
  assert.deepEqual(
    summarizeReturnSplit([
      { quantity: 3, U: 2, returnable: 4, returnMode: 'legacy_combined' },
      { quantity: 2, U: 2, returnable: 4 },
    ]),
    { notReceived: 2, received: 0, legacyOut: 3, exceedingCount: 0, invalidCount: 0 },
  );
});

/* PRET-M6d — Y: الجزء المستلم من كمية المرتجع الذي يلزمه إخراجٌ من المخزن. */

const RETURNABLE = (overrides: Record<string, unknown> = {}) => ({
  return_of_item: 501,
  U: '2.0000',
  returnable: '4.0000',
  return_mode: 'invoice' as const,
  ...overrides,
});

test('returnReceivedPortion: بند U=2 وكميته 3 ⇒ Y=1', () => {
  assert.equal(
    returnReceivedPortion([{ returnOfItem: 501, quantity: 3 }], [RETURNABLE()]),
    1,
  );
});

test('returnReceivedPortion: بندان لنفس البند الأصلي (2+1) وU=2 ⇒ 1 لا 0', () => {
  assert.equal(
    returnReceivedPortion(
      [
        { returnOfItem: 501, quantity: 2 },
        { returnOfItem: '501', quantity: '1.0000' },
      ],
      [RETURNABLE()],
    ),
    1,
  );
});

test('returnReceivedPortion: بند legacy لا يدخل في Y', () => {
  assert.equal(
    returnReceivedPortion(
      [{ returnOfItem: 501, quantity: 3 }],
      [RETURNABLE({ return_mode: 'legacy_combined' })],
    ),
    0,
  );
});

test('returnReceivedPortion: بند بلا return_of_item لا يدخل في Y', () => {
  assert.equal(
    returnReceivedPortion([{ quantity: 3 }], [RETURNABLE()]),
    0,
  );
  assert.equal(
    returnReceivedPortion([{ returnOfItem: null, quantity: 3 }], [RETURNABLE()]),
    0,
  );
});

test('returnReceivedPortion: بند غائب عن returnable لا يدخل في Y', () => {
  assert.equal(
    returnReceivedPortion([{ returnOfItem: 999, quantity: 3 }], [RETURNABLE()]),
    0,
  );
});

test('returnReceivedPortion: كمية تتجاوز returnable ⇒ null (لا سؤال والخادم يرفض)', () => {
  // Q=4 C=0 R=2 (U=2، returnable=4) وبند المرتجع عُدّل إلى 6.
  assert.equal(
    returnReceivedPortion([{ returnOfItem: 501, quantity: 6 }], [RETURNABLE()]),
    null,
  );
  // الجمع قبل الفحص: بندان (3+3) لنفس البند يتجاوزان returnable=4.
  assert.equal(
    returnReceivedPortion(
      [
        { returnOfItem: 501, quantity: 3 },
        { returnOfItem: 501, quantity: 3 },
      ],
      [RETURNABLE()],
    ),
    null,
  );
});

test('returnReceivedPortion: الكميات العشرية بتقريب أربع منازل', () => {
  assert.equal(
    returnReceivedPortion(
      [{ returnOfItem: 501, quantity: '0.5000' }],
      [RETURNABLE({ U: '0.2500', returnable: '1.0000' })],
    ),
    0.25,
  );
});

test('returnShipPromptNeeded: ask وY>0 ⇒ true، وكل شرطٍ يُسقطه وحده ⇒ false', () => {
  const base: ReturnShipPromptInput = {
    isReturn: true,
    returnMode: 'invoice',
    hasOriginal: true,
    isPosted: false,
    setting: 'ask',
    receivedQty: 1,
  };
  assert.equal(returnShipPromptNeeded(base), true);
  assert.equal(returnShipPromptNeeded({ ...base, isReturn: false }), false);
  assert.equal(returnShipPromptNeeded({ ...base, returnMode: 'legacy_combined' }), false);
  assert.equal(returnShipPromptNeeded({ ...base, returnMode: undefined }), false);
  assert.equal(returnShipPromptNeeded({ ...base, hasOriginal: false }), false);
  assert.equal(returnShipPromptNeeded({ ...base, isPosted: true }), false);
  assert.equal(returnShipPromptNeeded({ ...base, setting: 'always' }), false);
  assert.equal(returnShipPromptNeeded({ ...base, setting: 'never' }), false);
  assert.equal(returnShipPromptNeeded({ ...base, receivedQty: 0 }), false);
  assert.equal(returnShipPromptNeeded({ ...base, receivedQty: '0.0000' }), false);
  // الإعداد غائب من ردٍّ ناجح = ask (افتراضي الخادم). null وحدها «تعذّر الجلب» فلا سؤال.
  assert.equal(returnShipPromptNeeded({ ...base, setting: undefined }), true);
  assert.equal(returnShipPromptNeeded({ ...base, setting: null }), false);
});

test('returnShipPreconditions: الشروط الرخيصة وحدها بلا كمية Y', () => {
  const base: ReturnShipPreconditionsInput = {
    isReturn: true,
    returnMode: 'invoice',
    hasOriginal: true,
    isPosted: false,
    setting: 'ask',
  };
  assert.equal(returnShipPreconditions(base), true);
  assert.equal(returnShipPreconditions({ ...base, setting: undefined }), true);
  assert.equal(returnShipPreconditions({ ...base, isReturn: false }), false);
  assert.equal(returnShipPreconditions({ ...base, returnMode: 'legacy_combined' }), false);
  assert.equal(returnShipPreconditions({ ...base, returnMode: undefined }), false);
  assert.equal(returnShipPreconditions({ ...base, hasOriginal: false }), false);
  assert.equal(returnShipPreconditions({ ...base, isPosted: true }), false);
  assert.equal(returnShipPreconditions({ ...base, setting: 'always' }), false);
  assert.equal(returnShipPreconditions({ ...base, setting: 'never' }), false);
  assert.equal(returnShipPreconditions({ ...base, setting: null }), false);
});

test('returnShipSettingAllowsPrompt: ask والغائب يسمحان، وalways/never/null لا', () => {
  assert.equal(returnShipSettingAllowsPrompt('ask'), true);
  assert.equal(returnShipSettingAllowsPrompt(undefined), true);
  assert.equal(returnShipSettingAllowsPrompt('always'), false);
  assert.equal(returnShipSettingAllowsPrompt('never'), false);
  assert.equal(returnShipSettingAllowsPrompt(null), false);
});

test('returnOnPostInvoiceFromDto: يحوّل حقول DTO المرتجع إلى مدخل القرار', () => {
  const dto: PurchaseInvoiceDto = {
    partner: 4,
    subtotal: 30,
    grand_total: 30,
    status: 'completed',
    is_return: true,
    return_mode: 'invoice',
    original_invoice: 88,
    is_posted: false,
    ship_goods_on_post: true,
    items: [
      {
        name: 'منتج الاختبار',
        quantity: 3,
        unit_price: 10,
        total_price: 30,
        return_of_item: 501,
      },
    ],
  };
  assert.deepEqual(returnOnPostInvoiceFromDto(dto), {
    isReturn: true,
    returnMode: 'invoice',
    originalInvoiceId: 88,
    isPosted: false,
    shipGoodsOnPost: true,
    items: [{ returnOfItem: 501, quantity: 3 }],
  });
});

test('returnOnPostInvoiceFromDto: is_return الغائب ⇒ isReturn false', () => {
  const dto: PurchaseInvoiceDto = {
    partner: 4,
    subtotal: 0,
    grand_total: 0,
    status: 'draft',
    items: [],
  };
  assert.equal(returnOnPostInvoiceFromDto(dto).isReturn, false);
});

test('settingsReturnGoodsOnPost: القيمة الخام، والغائب undefined، والفشل null بلا رفض', async () => {
  assert.equal(
    await settingsReturnGoodsOnPost(Promise.resolve({ return_goods_on_post: 'always' as const })),
    'always',
  );
  assert.equal(await settingsReturnGoodsOnPost(Promise.resolve({})), undefined);
  assert.equal(
    await settingsReturnGoodsOnPost(Promise.reject(new Error('500'))),
    null,
  );
});

test('normalizeReturnGoodsOnPost: الثلاث الحرفية تمرّ، وغيرها ask', () => {
  assert.equal(normalizeReturnGoodsOnPost('ask'), 'ask');
  assert.equal(normalizeReturnGoodsOnPost('always'), 'always');
  assert.equal(normalizeReturnGoodsOnPost('never'), 'never');
  assert.equal(normalizeReturnGoodsOnPost(undefined), 'ask');
  assert.equal(normalizeReturnGoodsOnPost(null), 'ask');
  assert.equal(normalizeReturnGoodsOnPost('ALWAYS'), 'ask');
  assert.equal(normalizeReturnGoodsOnPost('maybe'), 'ask');
});

const PROMPT_INVOICE = (overrides: Partial<ReturnOnPostInvoice> = {}): ReturnOnPostInvoice => ({
  isReturn: true,
  returnMode: 'invoice',
  originalInvoiceId: 88,
  isPosted: false,
  shipGoodsOnPost: true,
  items: [{ returnOfItem: 501, quantity: 3 }],
  ...overrides,
});

test('resolveReturnShipOnPost: إلغاء النافذة ⇒ cancelled بلا shipGoodsOnPost', async () => {
  const asked: Array<{ receivedQty: number; defaultValue: boolean }> = [];
  const result = await resolveReturnShipOnPost({
    invoice: PROMPT_INVOICE(),
    setting: 'ask',
    getReturnableLines: async () => [RETURNABLE()],
    ask: async (receivedQty, defaultValue) => {
      asked.push({ receivedQty, defaultValue });
      return null;
    },
  });
  assert.deepEqual(result, { cancelled: true });
  assert.deepEqual(asked, [{ receivedQty: 1, defaultValue: true }]);
});

test('resolveReturnShipOnPost: فشل returnable-lines ⇒ يُرحَّل بلا قيمة ولا سؤال', async () => {
  const originalWarn = console.warn;
  console.warn = () => {};
  try {
    let askCalls = 0;
    const result = await resolveReturnShipOnPost({
      invoice: PROMPT_INVOICE(),
      setting: 'ask',
      getReturnableLines: async () => { throw new Error('500'); },
      ask: async () => { askCalls += 1; return true; },
    });
    assert.deepEqual(result, { cancelled: false });
    assert.equal('shipGoodsOnPost' in result, false);
    assert.equal(askCalls, 0);
  } finally {
    console.warn = originalWarn;
  }
});

test('resolveReturnShipOnPost: Y=0 ⇒ لا سؤال وبلا قيمة', async () => {
  let askCalls = 0;
  const result = await resolveReturnShipOnPost({
    invoice: PROMPT_INVOICE(),
    setting: 'ask',
    getReturnableLines: async () => [RETURNABLE({ U: '3.0000' })],
    ask: async () => { askCalls += 1; return true; },
  });
  assert.deepEqual(result, { cancelled: false });
  assert.equal('shipGoodsOnPost' in result, false);
  assert.equal(askCalls, 0);
});

test('resolveReturnShipOnPost: كمية تتجاوز returnable ⇒ لا سؤال والخادم يرفض', async () => {
  let askCalls = 0;
  const result = await resolveReturnShipOnPost({
    invoice: PROMPT_INVOICE({ items: [{ returnOfItem: 501, quantity: 6 }] }),
    setting: 'ask',
    getReturnableLines: async () => [RETURNABLE()],
    ask: async () => { askCalls += 1; return true; },
  });
  assert.deepEqual(result, { cancelled: false });
  assert.equal('shipGoodsOnPost' in result, false);
  assert.equal(askCalls, 0);
});

test('resolveReturnShipOnPost: افتراض المربّع من ship_goods_on_post المحفوظة، والجواب يعود', async () => {
  const defaults: boolean[] = [];
  const result = await resolveReturnShipOnPost({
    invoice: PROMPT_INVOICE({ shipGoodsOnPost: false }),
    setting: 'ask',
    getReturnableLines: async () => [RETURNABLE()],
    ask: async (_receivedQty, defaultValue) => {
      defaults.push(defaultValue);
      return defaultValue;
    },
  });
  assert.deepEqual(defaults, [false]);
  assert.deepEqual(result, { cancelled: false, shipGoodsOnPost: false });
});

test('resolveReturnShipOnPost: always/never/legacy/null ⇒ بلا جلب returnable-lines وبلا سؤال', async () => {
  for (const scenario of [
    { setting: 'always' as const, invoice: PROMPT_INVOICE() },
    { setting: 'never' as const, invoice: PROMPT_INVOICE() },
    { setting: 'ask' as const, invoice: PROMPT_INVOICE({ returnMode: 'legacy_combined' }) },
    { setting: null, invoice: PROMPT_INVOICE() },
  ]) {
    let fetches = 0;
    let askCalls = 0;
    const result = await resolveReturnShipOnPost({
      invoice: scenario.invoice,
      setting: scenario.setting,
      getReturnableLines: async () => { fetches += 1; return [RETURNABLE()]; },
      ask: async () => { askCalls += 1; return true; },
    });
    assert.deepEqual(result, { cancelled: false });
    assert.equal(fetches, 0);
    assert.equal(askCalls, 0);
  }
});

test('summarize: العدّادات والصفوف المتجاوزة وغير الصالحة', () => {
  assert.deepEqual(
    summarizeReturnSplit([
      { quantity: '5.0000', U: '1.0000', returnable: '2.0000' },
      { quantity: 0, U: 1, returnable: 1 },
      { quantity: 2, U: 0, returnable: 2 },
    ]),
    { notReceived: 1, received: 6, exceedingCount: 1, invalidCount: 1 },
  );
  assert.deepEqual(summarizeReturnSplit([]), {
    notReceived: 0,
    received: 0,
    exceedingCount: 0,
    invalidCount: 0,
  });
});
