/**
 * PRET-M6f2 — ملخّص مرتجعات فاتورة الشراء الأصلية (نقيّ بلا React يُختبر بـNode).
 *
 * الأرقام تصل من الخادم (`logistics/services/purchase_payments_summary.py` (`purchase_invoice_payment_summary`)):
 * `returns_total` مجموع المرتجعات المرحّلة، و`returns_allocated` ما خُصّص منها على
 * هذه الفاتورة (داخلٌ في `amount_paid`)، و`due_from_supplier` رصيد المرتجعات المفتوح،
 * و`refunded_total` ما استُرد من المورد. `cents` يحكم `paid` والمقارنات
 * (`dueFromSupplier` · `refunded` · `showRemaining`) لا كل القيم فلا يتسرّب كسر float.
 */

import { cents } from "./purchaseReturnSettlement.ts";

export interface PurchaseInvoiceReturnSummaryInput {
  isReturn: boolean;
  returnsTotal: number;
  netPayable: number;
  amountPaid: number;
  returnsAllocated: number;
  remainingBalance: number;
  dueFromSupplier: number;
  refundedTotal: number;
}

export interface PurchaseInvoiceReturnSummary {
  returns: number;
  net: number;
  paid: number;
  dueFromSupplier: number;
  refunded: number;
  showRemaining: boolean;
}

/** الملخّص للعرض، أو `null` حين لا مرتجعات أو على مستند مرتجع. */
export function purchaseInvoiceReturnSummary(
  input: PurchaseInvoiceReturnSummaryInput,
): PurchaseInvoiceReturnSummary | null {
  if (input.isReturn) return null;
  if (cents(input.returnsTotal) <= 0) return null;

  const remainingCents = cents(input.remainingBalance);
  const dueCents = cents(input.dueFromSupplier);
  const refundedCents = cents(input.refundedTotal);
  const paidCents = Math.max(
    cents(input.amountPaid) - cents(input.returnsAllocated),
    0,
  );
  return {
    returns: input.returnsTotal,
    net: input.netPayable,
    paid: paidCents / 100,
    dueFromSupplier: dueCents > 0 ? input.dueFromSupplier : 0,
    refunded: refundedCents > 0 ? input.refundedTotal : 0,
    showRemaining: remainingCents > 0 || dueCents === 0,
  };
}
