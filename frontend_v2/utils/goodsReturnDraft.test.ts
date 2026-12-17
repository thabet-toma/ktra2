import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  buildGoodsReturnPayload,
  buildGoodsReturnRows,
  validateGoodsReturnRows,
} from './goodsReturnDraft.ts';

// PRET-M6e1: منطق مسوّدة «مرتجع إرسالية» الخالص — بناء الأسطر من الإرسالية
// والمستودعات، التحقّق المحلي، وبناء جسم POST logistics/goods-returns/.

const LINE_1 = {
  id: 401,
  product_name: 'إطار',
  item_name: null,
  quantity: '4.0000',
  returned_quantity: '1.0000',
  returnable_quantity: '3.0000',
  warehouse: 5,
};
const LINE_2 = {
  id: 402,
  product_name: 'طنبور',
  item_name: null,
  quantity: '2.0000',
  returned_quantity: '2.0000',
  returnable_quantity: '0.0000',
  warehouse: 6,
};

const WAREHOUSES = [
  { id: 5, name: 'الرئيسي', is_default: true },
  { id: 6, name: 'الفرع', is_default: false },
];

test('سطر واحد فقط للبند الذي returnable > 0، وكميته الافتراضية = القابل للإرجاع', () => {
  const rows = buildGoodsReturnRows([LINE_1, LINE_2], WAREHOUSES);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].receipt_line, 401);
  assert.equal(rows[0].product_name, 'إطار');
  assert.equal(rows[0].received, 4);
  assert.equal(rows[0].returned, 1);
  assert.equal(rows[0].returnable, 3);
  assert.equal(rows[0].quantity, '3', 'الكمية الافتراضية نظيفة بلا أصفار زائدة');
  assert.equal(rows[0].selected, true);
});

test('المستودع الافتراضي للسطر: النشط إن وُجد، وإلا is_default، وإلا الأول، وإلا null', () => {
  const active = buildGoodsReturnRows([LINE_1], [
    { id: 7, name: 'آخر', is_default: true },
    { id: 5, name: 'الرئيسي' },
  ]);
  assert.equal(active[0].warehouse_id, 5, 'مستودع السطر نشط ⇒ يُختار');

  const inactive = buildGoodsReturnRows(
    [{ ...LINE_1, warehouse: 99 }],
    [
      { id: 7, name: 'الافتراضي', is_default: true },
      { id: 5, name: 'الرئيسي' },
    ],
  );
  assert.equal(inactive[0].warehouse_id, 7, 'مستودع السطر غير نشط ⇒ is_default');

  const noDefault = buildGoodsReturnRows(
    [{ ...LINE_1, warehouse: 99 }],
    [
      { id: 7, name: 'الأول', is_default: false },
      { id: 5, name: 'الثاني' },
    ],
  );
  assert.equal(noDefault[0].warehouse_id, 7, 'لا default ⇒ الأول');

  const none = buildGoodsReturnRows([LINE_1], []);
  assert.equal(none[0].warehouse_id, null, 'لا مستودعات ⇒ null');
});

test('التحقّق: التاريخ مطلوب، لا سطر مختار، كمية فارغة/غير رقمية/صفر، تجاوز returnable، سطر بلا مستودع — وكمية 0.5 صالحة', () => {
  const [base] = buildGoodsReturnRows([LINE_1], WAREHOUSES);
  const DATE = '2026-12-16';

  assert.equal(
    validateGoodsReturnRows([base], ''),
    'التاريخ مطلوب.',
    'التاريخ الفارغ ⇒ خطأ',
  );
  assert.equal(
    validateGoodsReturnRows([{ ...base, selected: false }], DATE),
    'اختر بنداً واحداً على الأقل للإرجاع.',
    'لا سطر مختار ⇒ خطأ',
  );
  for (const bad of ['', 'abc', '0']) {
    assert.equal(
      validateGoodsReturnRows([{ ...base, quantity: bad }], DATE),
      'الكمية يجب أن تكون أكبر من صفر للبند «إطار».',
      `كمية «${bad}» ⇒ خطأ`,
    );
  }
  assert.equal(
    validateGoodsReturnRows([{ ...base, quantity: '4' }], DATE),
    'الكمية تتجاوز القابل للإرجاع للبند «إطار» (3).',
    'كمية > returnable ⇒ خطأ',
  );
  assert.equal(
    validateGoodsReturnRows([{ ...base, warehouse_id: null }], DATE),
    'حدّد المستودع للبند «إطار».',
    'سطر بلا مستودع ⇒ خطأ',
  );
  assert.equal(
    validateGoodsReturnRows([{ ...base, quantity: '0.5' }], DATE),
    null,
    'كمية عشرية 0.5 ⇒ صالح',
  );
});

test('الجسم: quantity نصّ، بلا serials ولا invoice، وpost كما مُرِّر، وغير المختار مستبعد', () => {
  const rows = buildGoodsReturnRows([LINE_1, LINE_2], WAREHOUSES);
  const body = buildGoodsReturnPayload({
    receipt: 40,
    returnDate: '2026-12-16',
    notes: '',
    post: true,
    rows: [
      { ...rows[0], quantity: '2.5' },
      {
        receipt_line: 402,
        product_name: 'طنبور',
        received: 2,
        returned: 2,
        returnable: 2,
        quantity: '1',
        selected: false,
        warehouse_id: 6,
      },
    ],
  });

  assert.equal(body.receipt, 40);
  assert.equal(body.return_date, '2026-12-16');
  assert.equal(body.post, true);
  assert.equal(body.lines.length, 1, 'السطر غير المختار مستبعد');
  assert.deepEqual(body.lines[0], {
    receipt_line: 401,
    quantity: '2.5',
    warehouse: 5,
  });
  assert.equal(typeof body.lines[0].quantity, 'string', 'الكمية نصّ');
  assert.equal('invoice' in body, false, 'لا invoice');
  assert.equal('serials' in body.lines[0], false, 'لا serials');
  assert.equal('notes' in body, false, 'notes الفارغة غائبة');

  const draft = buildGoodsReturnPayload({
    receipt: 40,
    returnDate: '2026-12-16',
    notes: '  ملاحظة  ',
    post: false,
    rows: [{ ...rows[0], quantity: '1.23456' }],
  });
  assert.equal(draft.post, false);
  assert.equal(draft.notes, 'ملاحظة');
  assert.equal(draft.lines[0].quantity, '1.2346', 'تقريب أربع منازل');
});
