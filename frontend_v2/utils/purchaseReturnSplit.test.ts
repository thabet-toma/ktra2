import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  purchaseReturnLabel,
  returnReceivedPortion,
  returnShipPromptNeeded,
  splitReturnQuantity,
  summarizeReturnSplit,
  toQty,
  type ReturnGoodsOnPostSetting,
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
  // المسار الحقيقي: المستدعي يمرّر `return_goods_on_post` الخام بلا تحويل، فردٌّ
  // ناجح بلا الحقل يصل `undefined` — والافتراض «ask» تملكه هذه الدالّة وحدها.
  const settingsWithoutField: { return_goods_on_post?: ReturnGoodsOnPostSetting } = {};
  assert.equal(
    returnShipPromptNeeded({ ...base, setting: settingsWithoutField.return_goods_on_post }),
    true,
  );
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
