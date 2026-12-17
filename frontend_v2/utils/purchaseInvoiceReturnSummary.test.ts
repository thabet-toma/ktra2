import { test } from 'node:test';
import assert from 'node:assert/strict';
import { purchaseInvoiceReturnSummary } from './purchaseInvoiceReturnSummary.ts';

test('الحالة 1: فاتورة مدفوعة كاملة ومرتجع غير مخصّص ⇒ مستحق من المورد', () => {
  assert.deepEqual(
    purchaseInvoiceReturnSummary({
      isReturn: false,
      returnsTotal: 232,
      netPayable: 232,
      amountPaid: 464,
      returnsAllocated: 0,
      remainingBalance: 0,
      dueFromSupplier: 232,
      refundedTotal: 0,
    }),
    {
      returns: 232,
      net: 232,
      paid: 464,
      dueFromSupplier: 232,
      refunded: 0,
      showRemaining: false,
    },
  );
});

test('غير مدفوعة: المرتجع خُصّص كله ⇒ المدفوع 0 والمتبقّي 232', () => {
  assert.deepEqual(
    purchaseInvoiceReturnSummary({
      isReturn: false,
      returnsTotal: 232,
      netPayable: 232,
      amountPaid: 232,
      returnsAllocated: 232,
      remainingBalance: 232,
      dueFromSupplier: 0,
      refundedTotal: 0,
    }),
    {
      returns: 232,
      net: 232,
      paid: 0,
      dueFromSupplier: 0,
      refunded: 0,
      showRemaining: true,
    },
  );
});

test('جزئية: 300 مدفوعة و164 مخصّصة ⇒ المدفوع 300 والمستحق من المورد 68', () => {
  assert.deepEqual(
    purchaseInvoiceReturnSummary({
      isReturn: false,
      returnsTotal: 232,
      netPayable: 232,
      amountPaid: 464,
      returnsAllocated: 164,
      remainingBalance: 0,
      dueFromSupplier: 68,
      refundedTotal: 0,
    }),
    {
      returns: 232,
      net: 232,
      paid: 300,
      dueFromSupplier: 68,
      refunded: 0,
      showRemaining: false,
    },
  );
});

test('بلا مرتجعات ⇒ null', () => {
  assert.equal(
    purchaseInvoiceReturnSummary({
      isReturn: false,
      returnsTotal: 0,
      netPayable: 464,
      amountPaid: 0,
      returnsAllocated: 0,
      remainingBalance: 464,
      dueFromSupplier: 0,
      refundedTotal: 0,
    }),
    null,
  );
});

test('فاتورة مرتجع ⇒ null', () => {
  assert.equal(
    purchaseInvoiceReturnSummary({
      isReturn: true,
      returnsTotal: 232,
      netPayable: 232,
      amountPaid: 232,
      returnsAllocated: 232,
      remainingBalance: 232,
      dueFromSupplier: 232,
      refundedTotal: 232,
    }),
    null,
  );
});

test('التقييد: المخصّص أكبر من المدفوع ⇒ paid === 0', () => {
  const result = purchaseInvoiceReturnSummary({
    isReturn: false,
    returnsTotal: 232,
    netPayable: 232,
    amountPaid: 100,
    returnsAllocated: 150,
    remainingBalance: 132,
    dueFromSupplier: 0,
    refundedTotal: 0,
  });
  assert.equal(result?.paid, 0);
});

test('كسور: 0.3 − 0.1 ⇒ paid === 0.2 بالضبط', () => {
  const result = purchaseInvoiceReturnSummary({
    isReturn: false,
    returnsTotal: 100,
    netPayable: 0,
    amountPaid: 0.3,
    returnsAllocated: 0.1,
    remainingBalance: 0,
    dueFromSupplier: 100,
    refundedTotal: 0,
  });
  assert.equal(result?.paid, 0.2);
});

test('دون الأغورة: dueFromSupplier=0.004 ⇒ 0 وshowRemaining true', () => {
  const result = purchaseInvoiceReturnSummary({
    isReturn: false,
    returnsTotal: 232,
    netPayable: 232,
    amountPaid: 464,
    returnsAllocated: 0,
    remainingBalance: 0,
    dueFromSupplier: 0.004,
    refundedTotal: 0,
  });
  assert.equal(result?.dueFromSupplier, 0);
  assert.equal(result?.showRemaining, true);
});

test('غير مدفوعة ومرتجع غير مخصّص: المتبقي 464 والمستحق من المورد 232 معاً', () => {
  const result = purchaseInvoiceReturnSummary({
    isReturn: false,
    returnsTotal: 232,
    netPayable: 232,
    amountPaid: 0,
    returnsAllocated: 0,
    remainingBalance: 464,
    dueFromSupplier: 232,
    refundedTotal: 0,
  });
  assert.equal(result?.paid, 0);
  assert.equal(result?.dueFromSupplier, 232);
  assert.equal(result?.showRemaining, true);
});

test('الحالة 1: المتبقي 0 والمستحق من المورد 232 ⇒ showRemaining false', () => {
  const result = purchaseInvoiceReturnSummary({
    isReturn: false,
    returnsTotal: 232,
    netPayable: 232,
    amountPaid: 464,
    returnsAllocated: 0,
    remainingBalance: 0,
    dueFromSupplier: 232,
    refundedTotal: 0,
  });
  assert.equal(result?.showRemaining, false);
});

test('المُسترد: refundedTotal=232 ⇒ refunded 232', () => {
  const result = purchaseInvoiceReturnSummary({
    isReturn: false,
    returnsTotal: 232,
    netPayable: 232,
    amountPaid: 464,
    returnsAllocated: 0,
    remainingBalance: 0,
    dueFromSupplier: 0,
    refundedTotal: 232,
  });
  assert.equal(result?.refunded, 232);
  assert.equal(result?.dueFromSupplier, 0);
  assert.equal(result?.showRemaining, true);
});

test('المُسترد دون الأغورة: refundedTotal=0.004 ⇒ refunded 0', () => {
  const result = purchaseInvoiceReturnSummary({
    isReturn: false,
    returnsTotal: 232,
    netPayable: 232,
    amountPaid: 464,
    returnsAllocated: 0,
    remainingBalance: 0,
    dueFromSupplier: 232,
    refundedTotal: 0.004,
  });
  assert.equal(result?.refunded, 0);
});
