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
 * (`frontend_v2/components/sales/PurchaseReturnEditor.tsx`) ومن قرار الترحيل
 * (`frontend_v2/components/procurement/invoices/returnOnPostPrompt.tsx`) ومن
 * شارة النوع في `frontend_v2/components/procurement/invoices/InvoiceList.tsx`؛
 * لا JSX ولا متصفح كي تُختبر بـ`node --test`.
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

/* ─── PRET-M6d: سؤال «إخراج البضاعة المستلمة عند الترحيل» ─────────────────── */

/** `PurchaseSettings.return_goods_on_post` — تعريفٌ واحد للخدمة والشاشة. */
export type ReturnGoodsOnPostSetting = 'ask' | 'always' | 'never';

/** سطر مرتجع الفاتورة كما تصل به الشاشة (المحوّل يسمّيه `returnOfItem`). */
export interface ReturnShipLine {
  returnOfItem?: number | string | null;
  quantity: unknown;
}

/** ما يعيده `returnable-lines/` عن بندٍ أصلي — شكلٌ محلي لا استيراد من `services/`. */
export interface ReturnableLineForShip {
  return_of_item: number | string;
  U: unknown;
  returnable: unknown;
  return_mode?: ReturnMode | null;
}

/**
 * Y: مجموع الجزء المستلم من كميات المرتجع — أي ما يلزمه إخراجٌ من المخزن عند
 * الترحيل (docs/decisions/purchase_returns_split.md §3.2). تُجمع كميات البنود
 * المتكرّرة لنفس `return_of_item` **قبل** التقسيم على U ذلك البند، فبندان
 * (2+1) وU=2 يعطيان Y=1 لا 0. بندٌ بلا `return_of_item`، أو غائبٌ عن
 * `returnable`، أو `return_mode='legacy_combined'` لا يدخل في Y.
 */
export function returnReceivedPortion(
  returnLines: ReturnShipLine[],
  returnable: ReturnableLineForShip[],
): number {
  const byItem = new Map<string, ReturnableLineForShip>();
  for (const row of returnable) {
    byItem.set(String(row.return_of_item), row);
  }

  const totals = new Map<string, { row: ReturnableLineForShip; quantity: number }>();
  for (const line of returnLines) {
    const rawKey = line.returnOfItem;
    if (rawKey === null || rawKey === undefined || String(rawKey).trim() === '') continue;
    const key = String(rawKey);
    const row = byItem.get(key);
    if (!row) continue;
    const current = totals.get(key);
    totals.set(key, {
      row,
      quantity: round4((current?.quantity ?? 0) + toQty(line.quantity)),
    });
  }

  let received = 0;
  for (const { row, quantity } of totals.values()) {
    const split = splitReturnQuantity({
      quantity,
      U: row.U,
      returnable: row.returnable,
      returnMode: row.return_mode ?? undefined,
    });
    received += split.received;
  }
  return round4(received);
}

export interface ReturnShipPromptInput {
  isReturn: boolean;
  returnMode?: ReturnMode | null;
  /** هل للمرتجع فاتورة أصلية؟ (الحرّ يُخرج دائماً بلا سؤال). */
  hasOriginal: boolean;
  isPosted?: boolean;
  /**
   * `PurchaseSettings.return_goods_on_post`: غيابه (undefined) من ردٍّ ناجح =
   * «ask» افتراض الخادم. `null` وحدها تعني «تعذّر جلب الإعداد» فلا سؤال.
   */
  setting?: ReturnGoodsOnPostSetting | null;
  receivedQty: unknown;
}

/**
 * هل يُسأل المستخدم عن إخراج Y؟ الشرط المجموع من التذكرة: مرتجع فاتورة
 * (`invoice`) له أصل، غير مرحّل، والإعداد «ask» (أو غائب)، وY > 0.
 */
export function returnShipPromptNeeded(input: ReturnShipPromptInput): boolean {
  return Boolean(input.isReturn)
    && input.returnMode === 'invoice'
    && Boolean(input.hasOriginal)
    && !input.isPosted
    && (input.setting === 'ask' || input.setting === undefined)
    && toQty(input.receivedQty) > 0;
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
