/**
 * PRET-M6e1 — منطق مسوّدة «مرتجع إرسالية» الخالص (بلا React/شبكة).
 *
 * يبني سطور النافذة من بنود الإرسالية والمستودعات النشطة (البند الذي
 * `returnable_quantity > 0` وحده يظهر، كميته الافتراضية القابل للإرجاع،
 * ومستودعه مستودع السطر إن كان نشطاً وإلا الافتراضي وإلا الأول)،
 * ثم يتحقّق محلياً قبل الإرسال، ثم يبني جسم POST logistics/goods-returns/.
 * أشكال محلية مقصودة — لا استيراد من `services/`.
 */
import { toQty } from "./purchaseReturnSplit.ts";
import { formatQuantity } from "./formatNumber.ts";

export interface GoodsReturnReceiptLineInput {
  id: number;
  product_name?: string | null;
  item_name?: string | null;
  quantity?: unknown;
  returned_quantity?: unknown;
  returnable_quantity?: unknown;
  warehouse?: number | null;
}

export interface GoodsReturnWarehouseOption {
  id: number;
  name?: string;
  is_default?: boolean;
}

export interface GoodsReturnDraftRow {
  receipt_line: number;
  product_name: string;
  /** كمية سطر الإرسالية (المستلَم في هذا المستند). */
  received: number;
  /** المرتجع إرسالياً المرحّل سابقاً. */
  returned: number;
  /** المتاح للإرجاع — سقف الكمية وافتراضها. */
  returnable: number;
  /** الكمية كنصّ إدخال المستخدم — تُحوَّل إلى رقم في التحقّق والإرسال فقط. */
  quantity: string;
  selected: boolean;
  warehouse_id: number | null;
}

export interface GoodsReturnPayloadInput {
  receipt: number;
  returnDate: string;
  notes?: string;
  post: boolean;
  rows: GoodsReturnDraftRow[];
}

export interface GoodsReturnPayload {
  receipt: number;
  return_date: string;
  notes?: string;
  post: boolean;
  lines: Array<{
    receipt_line: number;
    quantity: string;
    warehouse: number;
  }>;
}

function pickWarehouse(
  lineWarehouse: number | null | undefined,
  warehouses: GoodsReturnWarehouseOption[],
): number | null {
  if (
    typeof lineWarehouse === "number"
    && warehouses.some((w) => w.id === lineWarehouse)
  ) {
    return lineWarehouse;
  }
  const fallback =
    warehouses.find((w) => w.is_default)?.id ?? warehouses[0]?.id ?? null;
  return fallback;
}

/** سطر لكل بند `returnable > 0` فقط — البنود غير القابلة للإرجاع لا تظهر. */
export function buildGoodsReturnRows(
  lines: GoodsReturnReceiptLineInput[],
  warehouses: GoodsReturnWarehouseOption[],
): GoodsReturnDraftRow[] {
  const rows: GoodsReturnDraftRow[] = [];
  for (const line of lines) {
    const returnable = Math.max(0, toQty(line.returnable_quantity));
    if (returnable <= 0) continue;
    rows.push({
      receipt_line: line.id,
      product_name: line.product_name || line.item_name || "",
      received: toQty(line.quantity),
      returned: toQty(line.returned_quantity),
      returnable,
      quantity: String(returnable),
      selected: true,
      warehouse_id: pickWarehouse(line.warehouse, warehouses),
    });
  }
  return rows;
}

/**
 * رسالة خطأ عربية قصيرة لأول سطر مختار غير صالح، أو null إن كان كل شيء صالحاً.
 * التاريخ مطلوب، والسطر غير المختار لا يُفحص؛ والمختار يلزمه كمية > 0 لا تتجاوز
 * القابل للإرجاع ومستودع.
 */
export function validateGoodsReturnRows(
  rows: GoodsReturnDraftRow[],
  returnDate: string,
): string | null {
  if (!returnDate || !returnDate.trim()) return "التاريخ مطلوب.";
  const selected = rows.filter((r) => r.selected);
  if (!selected.length) return "اختر بنداً واحداً على الأقل للإرجاع.";
  for (const row of selected) {
    const quantity = toQty(row.quantity);
    if (quantity <= 0) {
      return `الكمية يجب أن تكون أكبر من صفر للبند «${row.product_name}».`;
    }
    if (quantity > toQty(row.returnable)) {
      return `الكمية تتجاوز القابل للإرجاع للبند «${row.product_name}» (${formatQuantity(row.returnable)}).`;
    }
    if (!row.warehouse_id) {
      return `حدّد المستودع للبند «${row.product_name}».`;
    }
  }
  return null;
}

/** جسم الإنشاء: بلا `invoice` (الخادم يستنتجه) وبلا `serials`، والكمية نصّ بأربع منازل. */
export function buildGoodsReturnPayload(
  input: GoodsReturnPayloadInput,
): GoodsReturnPayload {
  const lines = input.rows
    .filter((r) => r.selected && toQty(r.quantity) > 0 && r.warehouse_id)
    .map((r) => ({
      receipt_line: r.receipt_line,
      quantity: String(toQty(r.quantity)),
      warehouse: r.warehouse_id as number,
    }));
  const notes = (input.notes ?? "").trim();
  return {
    receipt: input.receipt,
    return_date: input.returnDate,
    ...(notes ? { notes } : {}),
    post: input.post,
    lines,
  };
}
