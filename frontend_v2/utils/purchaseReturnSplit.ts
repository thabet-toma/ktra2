/**
 * PRET-M6b — تقسيم كمية مرتجع الفاتورة بين «غير مستلم» و«مستلم».
 *
 * نموذج الكميات لكل بند (docs/decisions/purchase_returns_split.md §3.2):
 * Q مفوتر · R مستلم · C مرتجع سابقاً · U = max(0, Q − C − R) غير مستلم مفتوح،
 * وreturnable = Q − C قابل للإرجاع. الكمية x ≤ returnable تنقسم إلى
 * notReceived = min(x, U) «تسوية فقط بلا حركة مخزون» وreceived = x − notReceived
 * «يحتاج إخراجاً من المخزن».
 *
 * PRET-M6b2: البند الذي يعيده الخادم بالمسار القديم (`returnMode='legacy_combined'`)
 * لا يُقسَّم أصلاً — الكمية كلها `legacyOut` وتخرج من المخزن عند الترحيل.
 *
 * دالّة نقيّة تُستهلَك من محرّر مرتجع الفاتورة
 * (`frontend_v2/components/sales/PurchaseReturnEditor.tsx`) وحده؛ لا JSX ولا
 * متصفح كي تُختبر بـ`node --test`.
 */

export type ReturnMode = "invoice" | "legacy_combined";

/**
 * PRET-M6c: تسمية وضع المرتجع كما يراها المستخدم — `invoice` مرتجع فاتورة
 * ماليّ، وأي شيء آخر (ومنه `legacy_combined` والقيمة الغائبة) مرتجع قديم
 * مجمّع. مصدرٌ واحد لشارة النوع في قائمة فواتير الشراء.
 */
export function purchaseReturnLabel(returnMode?: ReturnMode | null): string {
  return returnMode === "invoice" ? "مرتجع فاتورة" : "مرتجع قديم";
}

/** تقريب كل ناتج لأربع منازل — يقتل أخطاء float مثل 0.30000000000000004. */
function round4(value: number): number {
  const rounded = Math.round(value * 1e4) / 1e4;
  return rounded === 0 ? 0 : rounded; // يمنع -0
}

/**
 * نصّ Decimal (أو رقم) ← رقم مقرَّب لأربع منازل. غير المنتهي والفارغ وغير
 * الرقمي ← 0. السالب يبقى سالباً — المتصل يقرّر رفضه.
 */
export function toQty(value: unknown): number {
  if (value === null || value === undefined) return 0;
  if (typeof value === 'string' && value.trim() === '') return 0;
  const n = typeof value === 'number' ? value : Number(value);
  if (!Number.isFinite(n)) return 0;
  return round4(n);
}

export interface ReturnSplitInput {
  quantity: unknown;
  U: unknown;
  returnable: unknown;
  /** تُمرَّر من `returnable-lines`؛ غيابها = الوضع الحالي (invoice). */
  returnMode?: ReturnMode;
}

export interface ReturnSplit {
  quantity: number;
  notReceived: number;
  received: number;
  /** الكمية التي يخرجها المسار القديم من المخزن عند الترحيل — مفقودة حين صفر. */
  legacyOut?: number;
  exceeds: boolean;
  invalid: boolean;
}

/**
 * يقسم كمية الإرجاع: `notReceived = min(x, U)` و`received = x − notReceived`.
 * `invalid` حين x ≤ 0 (والجزءان صفر). `exceeds` حين x > returnable — ويُحسب
 * التقسيم على الكمية كما هي كي يرى المستخدم الزائد قبل رفض الحفظ. U مقصوصة
 * إلى [0, returnable] قبل الحساب. عند `returnMode='legacy_combined'` الكمية
 * كلها `legacyOut` بلا تسوية ولا مستلم.
 */
export function splitReturnQuantity(input: ReturnSplitInput): ReturnSplit {
  const quantity = toQty(input.quantity);
  const returnable = Math.max(0, toQty(input.returnable));
  const u = Math.min(Math.max(0, toQty(input.U)), returnable);

  if (quantity <= 0) {
    return { quantity, notReceived: 0, received: 0, exceeds: false, invalid: true };
  }

  const exceeds = quantity > returnable;
  if (input.returnMode === "legacy_combined") {
    return { quantity, notReceived: 0, received: 0, legacyOut: quantity, exceeds, invalid: false };
  }

  const notReceived = round4(Math.min(quantity, u));
  return {
    quantity,
    notReceived,
    received: round4(quantity - notReceived),
    exceeds,
    invalid: false,
  };
}

export interface ReturnSplitSummary {
  notReceived: number;
  received: number;
  /** مجموع المسار القديم — مفقود حين لا سطر legacy. */
  legacyOut?: number;
  exceedingCount: number;
  invalidCount: number;
}

/** مجموع صفوف المرتجع (بتقريب أربع منازل) مع عدّ المتجاوز وغير الصالح. */
export function summarizeReturnSplit(rows: ReturnSplitInput[]): ReturnSplitSummary {
  let notReceived = 0;
  let received = 0;
  let legacyOut = 0;
  let exceedingCount = 0;
  let invalidCount = 0;
  for (const row of rows) {
    const split = splitReturnQuantity(row);
    notReceived += split.notReceived;
    received += split.received;
    legacyOut += split.legacyOut ?? 0;
    if (split.exceeds) exceedingCount += 1;
    if (split.invalid) invalidCount += 1;
  }
  const summary: ReturnSplitSummary = {
    notReceived: round4(notReceived),
    received: round4(received),
    exceedingCount,
    invalidCount,
  };
  const legacy = round4(legacyOut);
  if (legacy > 0) summary.legacyOut = legacy;
  return summary;
}
