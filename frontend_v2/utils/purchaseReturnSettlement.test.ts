import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  allocationAmountError,
  defaultAllocationAmount,
  fillReturnAllocations,
  openReturnCredits,
  settlementStatusLabel,
  settlementStatusTone,
} from './purchaseReturnSettlement.ts';
import type { SurplusRow } from './partySurplus.ts';

const surplusRow = (overrides: Partial<SurplusRow> = {}): SurplusRow => ({
  source: 'purchase_return',
  id: 1,
  label: 'مرتجع فاتورة',
  date: '2026-12-01',
  amount: '100.00',
  unallocated: '100.00',
  currency: 1,
  currency_code: 'ILS',
  exchange_rate: '1',
  ...overrides,
});

test('settlementStatusLabel: التسميات الثلاث', () => {
  assert.equal(settlementStatusLabel('settled'), 'مسوّى');
  assert.equal(settlementStatusLabel('partially_settled'), 'مسوّى جزئياً');
  assert.equal(settlementStatusLabel('unsettled'), 'غير مسوّى');
});

test('settlementStatusTone: success / warning / danger', () => {
  assert.equal(settlementStatusTone('settled'), 'success');
  assert.equal(settlementStatusTone('partially_settled'), 'warning');
  assert.equal(settlementStatusTone('unsettled'), 'danger');
});

test('defaultAllocationAmount: الأدنى بالأغورات نصّاً بخانتين، والسالب 0.00', () => {
  assert.equal(defaultAllocationAmount('40.00', '250.00'), '40.00');
  assert.equal(defaultAllocationAmount('250.00', '40.00'), '40.00');
  assert.equal(defaultAllocationAmount('40.00', '40.00'), '40.00');
  assert.equal(defaultAllocationAmount('-0.01', '40.00'), '0.00');
  assert.equal(defaultAllocationAmount('100.10', '100.05'), '100.05');
  assert.equal(defaultAllocationAmount(0, 50), '0.00');
});

test('allocationAmountError: الفارغ وغير الرقم و≤ 0 ⇒ أدخل مبلغاً موجباً.', () => {
  for (const amount of ['', '   ', 'abc', '0', '0.00', '-1', '-0.01', '0.001']) {
    assert.equal(
      allocationAmountError(amount, '40.00', '250.00'),
      'أدخل مبلغاً موجباً.',
      JSON.stringify(amount),
    );
  }
});

test('allocationAmountError: مساوٍ للرصيد المفتوح ⇒ null، وأكبر بأغورة ⇒ الخطأ', () => {
  assert.equal(allocationAmountError('40.00', '40.00', '250.00'), null);
  assert.equal(allocationAmountError(40, '40.00', '250.00'), null);
  assert.equal(
    allocationAmountError('40.01', '40.00', '250.00'),
    'المبلغ يتجاوز الرصيد المفتوح للمرتجع (40).',
  );
});

test('allocationAmountError: المتبقّي أصغر من المفتوح ⇒ خطأ المتبقّي', () => {
  // المفتوح 100 والمتبقّي 50: مبلغ 60 لا يتجاوز المفتوح لكنه يتجاوز المتبقّي.
  assert.equal(
    allocationAmountError('60.00', '100.00', '50.00'),
    'المبلغ يتجاوز متبقّي الفاتورة (50).',
  );
  assert.equal(allocationAmountError('50.00', '100.00', '50.00'), null);
  assert.equal(
    allocationAmountError('50.01', '100.00', '50.00'),
    'المبلغ يتجاوز متبقّي الفاتورة (50).',
  );
});

test('openReturnCredits: يُسقط غير purchase_return ويُبقي مرتجعات الفاتورة بعملة الفاتورة وترتيبها', () => {
  const rows = [
    surplusRow({ source: 'supplier_payment', id: 1, unallocated: '999.00' }),
    surplusRow({ id: 2, unallocated: '100.00' }),
    surplusRow({ id: 3, currency_code: 'USD', unallocated: '20.00' }),
    surplusRow({ id: 4, unallocated: '250.00' }),
  ];
  const result = openReturnCredits(rows, 'ILS');
  assert.deepEqual(result.rows.map((r) => r.id), [2, 4]);
  assert.equal(result.total, 350);
});

test('openReturnCredits: currency_code: null يُعامل كـILS', () => {
  const rows = [surplusRow({ id: 7, currency_code: null, currency: null, unallocated: '40.00' })];
  const result = openReturnCredits(rows, 'ILS');
  assert.deepEqual(result.rows.map((r) => r.id), [7]);
  assert.equal(result.total, 40);
  assert.equal(openReturnCredits(rows, null).total, 40);
  assert.equal(openReturnCredits(rows, undefined).total, 40);
});

test('openReturnCredits: يُسقط unallocated صفري', () => {
  const rows = [
    surplusRow({ id: 1, unallocated: '0.00' }),
    surplusRow({ id: 2, unallocated: '25.00' }),
  ];
  const result = openReturnCredits(rows, 'ILS');
  assert.deepEqual(result.rows.map((r) => r.id), [2]);
  assert.equal(result.total, 25);
});

test('openReturnCredits: المجموع بالأغورات 0.1 + 0.2 = 0.3 بالضبط', () => {
  const result = openReturnCredits(
    [surplusRow({ id: 1, unallocated: '0.10' }), surplusRow({ id: 2, unallocated: '0.20' })],
    'ILS',
  );
  assert.equal(result.total, 0.3);
});

test('fillReturnAllocations: متبقٍّ أكبر من الكل ⇒ يوزّع على الجميع بترتيبهم', () => {
  const rows = [
    surplusRow({ id: 10, unallocated: '100.00' }),
    surplusRow({ id: 20, unallocated: '250.00' }),
  ];
  assert.deepEqual(fillReturnAllocations(rows, 500), { 10: '100.00', 20: '250.00' });
});

test('fillReturnAllocations: متبقٍّ أصغر من الأول ⇒ يأخذه الأول وحده', () => {
  const rows = [
    surplusRow({ id: 10, unallocated: '100.00' }),
    surplusRow({ id: 20, unallocated: '250.00' }),
  ];
  assert.deepEqual(fillReturnAllocations(rows, 40), { 10: '40.00' });
});

test('fillReturnAllocations: يقطع الثاني جزئياً ويتوقّف عند نفاد الباقي', () => {
  const rows = [
    surplusRow({ id: 10, unallocated: '100.00' }),
    surplusRow({ id: 20, unallocated: '250.00' }),
    surplusRow({ id: 30, unallocated: '75.00' }),
  ];
  assert.deepEqual(fillReturnAllocations(rows, 150), { 10: '100.00', 20: '50.00' });
});

test('fillReturnAllocations: متبقٍّ 0 ⇒ {}', () => {
  const rows = [surplusRow({ id: 10, unallocated: '100.00' })];
  assert.deepEqual(fillReturnAllocations(rows, 0), {});
});
