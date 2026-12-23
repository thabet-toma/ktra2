/**
 * PRET-M6f — منطق لوحة تسوية مرتجع الفاتورة (نقيّ بلا React يُختبر بـNode).
 *
 * حالة التسوية والمبالغ نصوص عشرية من الخادم
 * (`logistics/domain/return_allocations.py` و`logistics/services/purchase_payments_summary.py`
 * (`purchase_return_settlement`))، والمقارنة هنا بالأغورات فلا يتسرّب كسر float.
 */

import { formatMoney } from "./formatNumber.ts";
import type { SurplusRow } from "./partySurplus.ts";

export type SettlementStatus = "settled" | "partially_settled" | "unsettled";

export type SettlementStatusTone = "success" | "warning" | "danger";

/** تسمية حالة تسوية المرتجع كما في `PURCHASE_RETURN_SETTLEMENT_DISPLAY`. */
export function settlementStatusLabel(status: SettlementStatus | string): string {
  if (status === "settled") return "مسوّى";
  if (status === "partially_settled") return "مسوّى جزئياً";
  if (status === "unsettled") return "غير مسوّى";
  return status;
}

/** لون شارة الحالة: أخضر/كهرماني/أحمر. */
export function settlementStatusTone(status: SettlementStatus | string): SettlementStatusTone {
  if (status === "settled") return "success";
  if (status === "partially_settled") return "warning";
  return "danger";
}

export const cents = (value: string | number | null | undefined): number => {
  const n = Number(value);
  return Number.isFinite(n) ? Math.round(n * 100) : 0;
};

/** المبلغ الافتراضي لتخصيص هدف: min(الرصيد المفتوح، متبقّي الفاتورة) نصّاً بخانتين. */
export function defaultAllocationAmount(
  openBalance: string | number,
  targetRemaining: string | number,
): string {
  const minCents = Math.min(cents(openBalance), cents(targetRemaining));
  if (minCents <= 0) return "0.00";
  return (minCents / 100).toFixed(2);
}

/** رصيد مرتجعات الفاتورة المفتوح بعملة الفاتورة — بترتيب الخادم (الأقدم أولاً). */
export function openReturnCredits(
  rows: SurplusRow[],
  currencyCode: string | null | undefined,
): { rows: SurplusRow[]; total: number } {
  const invoiceCurrency = currencyCode || "ILS";
  const kept = rows.filter(
    (row) =>
      row.source === "purchase_return"
      && cents(row.unallocated) > 0
      && (row.currency_code || "ILS") === invoiceCurrency,
  );
  const total = kept.reduce((sum, row) => sum + cents(row.unallocated), 0) / 100;
  return { rows: kept, total };
}

/**
 * يوزّع متبقّي الفاتورة على المرتجعات بترتيبها — لكلٍّ `min(رصيده، الباقي)`
 * نصّاً بخانتين، ويتوقّف عند نفاد الباقي؛ ما لا يأخذ شيئاً يُحذف من الناتج.
 */
export function fillReturnAllocations(
  rows: SurplusRow[],
  invoiceRemaining: number,
): Record<number, string> {
  let left = cents(invoiceRemaining);
  const out: Record<number, string> = {};
  for (const row of rows) {
    if (left <= 0) break;
    const take = Math.min(cents(row.unallocated), left);
    if (take > 0) {
      out[row.id] = (take / 100).toFixed(2);
      left -= take;
    }
  }
  return out;
}

/** سبب رفض مبلغ التخصيص قبل الإرسال، أو `null` إن كان صالحاً. */
export function allocationAmountError(
  amount: string | number | null | undefined,
  openBalance: string | number,
  targetRemaining: string | number,
): string | null {
  const raw = typeof amount === "string" ? amount.trim() : amount;
  if (raw === "" || raw === null || raw === undefined) return "أدخل مبلغاً موجباً.";
  const parsed = typeof raw === "number" ? raw : Number(raw);
  const amountCents = cents(parsed);
  if (!Number.isFinite(parsed) || amountCents <= 0) return "أدخل مبلغاً موجباً.";

  if (amountCents > cents(openBalance)) {
    return `المبلغ يتجاوز الرصيد المفتوح للمرتجع (${formatMoney(openBalance)}).`;
  }
  if (amountCents > cents(targetRemaining)) {
    return `المبلغ يتجاوز متبقّي الفاتورة (${formatMoney(targetRemaining)}).`;
  }
  return null;
}
