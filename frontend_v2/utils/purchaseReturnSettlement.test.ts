import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  allocationAmountError,
  defaultAllocationAmount,
  settlementStatusLabel,
  settlementStatusTone,
} from './purchaseReturnSettlement.ts';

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
