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
 * دوالّ التقسيم نقيّة تُستهلَك من محرّر مرتجع الفاتورة
 * (`frontend_v2/components/sales/PurchaseReturnEditor.tsx`) ومن قرار الترحيل
 * (`frontend_v2/components/procurement/invoices/returnOnPostPrompt.tsx`) ومن
 * شارة النوع في `frontend_v2/components/procurement/invoices/InvoiceList.tsx`
 * ومن مسارَي الترحيل في `frontend_v2/components/procurement/invoices/InvoiceForm.tsx`
 * و`frontend_v2/components/procurement/invoices/PurchaseInvoiceAccountingPanel.tsx`.
 * والملف يضمّ أيضاً نواة قرار الترحيل `resolveReturnShipOnPost` بحقن الشبكة
 * والسؤال، لا تقسيم الكميات وحده؛ لا JSX ولا متصفح كي تُختبر بـ`node --test`.
 */

import type { PurchaseInvoiceDto } from "../types/purchaseInvoice";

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

/** يطبّع قيمة الإعداد الخام: الثلاث الحرفية تمرّ، وغيرها (الغائب/المجهول) «ask». */
export function normalizeReturnGoodsOnPost(value: unknown): ReturnGoodsOnPostSetting {
  return value === 'ask' || value === 'always' || value === 'never' ? value : 'ask';
}

/**
 * هل يسمح الإعداد بالسؤال عن إخراج البضاعة عند الترحيل؟ `ask` والغائب من ردٍّ
 * ناجح (`undefined` = افتراض الخادم) نعم؛ `always`/`never`/`null` (تعذّر الجلب) لا.
 */
export function returnShipSettingAllowsPrompt(
  setting: ReturnGoodsOnPostSetting | null | undefined,
): boolean {
  return setting === 'ask' || setting === undefined;
}

/** سطر مرتجع الفاتورة الذي يحسب منه قرار الترحيل Y (يُبنى من DTO عبر `returnOnPostInvoiceFromDto`). */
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
 *
 * `null` حين يتجاوز مجموع كمية المرتجع لأيّ `return_of_item` قيمةَ `returnable`
 * لذلك البند: لا معنى للسؤال والخادم سيرفض الترحيل برسالته الحرفية.
 */
export function returnReceivedPortion(
  returnLines: ReturnShipLine[],
  returnable: ReturnableLineForShip[],
): number | null {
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
    if (split.exceeds) return null;
    received += split.received;
  }
  return round4(received);
}

export interface ReturnShipPreconditionsInput {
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
}

/**
 * الشروط الرخيصة للسؤال قبل أي شبكة: مرتجع فاتورة (`invoice`) له أصل، غير
 * مرحّل، والإعداد يسمح بالسؤال (`ask` أو غائب؛ `always`/`never`/`null` لا).
 */
export function returnShipPreconditions(input: ReturnShipPreconditionsInput): boolean {
  return Boolean(input.isReturn)
    && input.returnMode === 'invoice'
    && Boolean(input.hasOriginal)
    && !input.isPosted
    && returnShipSettingAllowsPrompt(input.setting);
}

export interface ReturnShipPromptInput extends ReturnShipPreconditionsInput {
  receivedQty: unknown;
}

/**
 * هل يُسأل المستخدم عن إخراج Y؟ الشرط المجموع من التذكرة: مرتجع فاتورة
 * (`invoice`) له أصل، غير مرحّل، والإعداد «ask» (أو غائب)، وY > 0.
 */
export function returnShipPromptNeeded(input: ReturnShipPromptInput): boolean {
  return returnShipPreconditions(input) && toQty(input.receivedQty) > 0;
}

/** ما يلزم القرار من الفاتورة المحفوظة — يبنيه `returnOnPostInvoiceFromDto` من DTO الخادم وحده. */
export interface ReturnOnPostInvoice {
  isReturn: boolean;
  returnMode?: ReturnMode | null;
  originalInvoiceId?: string | number | null;
  isPosted?: boolean;
  /** قيمة `ship_goods_on_post` المحفوظة على المرتجع — افتراض المربّع. */
  shipGoodsOnPost?: boolean;
  items: ReturnShipLine[];
}

/**
 * وعد إعداد `return_goods_on_post`: يحلّ للقيمة الخام (`undefined` إن غاب
 * الحقل من ردٍّ ناجح)، و`null` عند فشل الجلب؛ لا يرفض أبداً، والترحيل ينتظره.
 */
export function settingsReturnGoodsOnPost(
  request: Promise<{ return_goods_on_post?: ReturnGoodsOnPostSetting }>,
): Promise<ReturnGoodsOnPostSetting | null | undefined> {
  return request.then(
    (s) => s.return_goods_on_post,
    () => null,
  );
}

/** تعيين DTO المرتجع المحفوظ ← مدخل قرار الترحيل، مرّةً واحدة للمسارين. */
export function returnOnPostInvoiceFromDto(dto: PurchaseInvoiceDto): ReturnOnPostInvoice {
  return {
    isReturn: Boolean(dto.is_return),
    returnMode: dto.return_mode,
    originalInvoiceId: dto.original_invoice,
    isPosted: Boolean(dto.is_posted),
    shipGoodsOnPost: dto.ship_goods_on_post,
    items: (dto.items || []).map((item) => ({
      returnOfItem: item.return_of_item,
      quantity: item.quantity,
    })),
  };
}

export interface ReturnShipDecision {
  cancelled: boolean;
  shipGoodsOnPost?: boolean;
}

export type ReturnableLinesFetcher = (
  originalInvoiceId: number,
) => Promise<ReturnableLineForShip[]>;

export type ReturnShipAsker = (
  receivedQty: number,
  defaultValue: boolean,
) => Promise<boolean | null>;

/**
 * قرار مسارَي الترحيل (نواة بلا DOM بحقن الشبكة والسؤال): يجلب `returnable-lines`
 * فقط حين تتحقّق شروط `returnShipPreconditions`، ثم يحسب Y ويسأل.
 *
 * `setting`: قيمة `return_goods_on_post` الخام كما وصلت، بلا تحويل من المستدعي:
 *  - `null` = تعذّر جلب الإعدادات ⇒ لا نافذة ويُرحَّل بلا الحقل.
 *  - `undefined` = ردٌّ ناجح بلا الحقل ⇒ «ask» (افتراض الخادم)، ويملك هذا
 *    الافتراضَ `returnShipSettingAllowsPrompt` (عبر `returnShipPreconditions`).
 *  - غير ذلك: القيمة المحفوظة.
 * المستدعي ينتظر وصول الإعدادات قبل التمرير، فـ«لم تصل بعد» ليست حالةً هنا.
 *
 * فشل جلب `returnable-lines`، أو تجاوز `returnable`، أو غياب Y لا يحجب
 * الترحيل: يُرسَل بلا `ship_goods_on_post` ويبقى الخادم المرجع النهائي.
 * `cancelled` وحدها تعني «لا ترحيل ولا طلب».
 */
export async function resolveReturnShipOnPost(input: {
  invoice: ReturnOnPostInvoice;
  setting: ReturnGoodsOnPostSetting | null | undefined;
  getReturnableLines: ReturnableLinesFetcher;
  ask: ReturnShipAsker;
}): Promise<ReturnShipDecision> {
  const { invoice } = input;
  const base = {
    isReturn: invoice.isReturn,
    returnMode: invoice.returnMode,
    hasOriginal:
      invoice.originalInvoiceId !== null
      && invoice.originalInvoiceId !== undefined
      && String(invoice.originalInvoiceId).trim() !== "",
    isPosted: Boolean(invoice.isPosted),
    setting: input.setting,
  };

  if (!returnShipPreconditions(base)) {
    return { cancelled: false };
  }

  let returnable: ReturnableLineForShip[];
  try {
    returnable = await input.getReturnableLines(Number(invoice.originalInvoiceId));
  } catch (error) {
    console.warn(
      "[purchase-return] تعذّر جلب returnable-lines — يُرحَّل بلا ship_goods_on_post",
      error,
    );
    return { cancelled: false };
  }

  const receivedQty = returnReceivedPortion(invoice.items, returnable);
  if (
    receivedQty === null
    || !returnShipPromptNeeded({ ...base, receivedQty })
  ) {
    return { cancelled: false };
  }

  const answer = await input.ask(receivedQty, invoice.shipGoodsOnPost !== false);
  if (answer === null) return { cancelled: true };
  return { cancelled: false, shipGoodsOnPost: answer };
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
