/**
 * PRET-FREE-RETURN-UI — منطق المرتجع الحرّ (بلا فاتورة أصلية) الخالص.
 *
 * يعكس عقد `logistics/services/purchase_returns.py` (`_create_free_invoice_mode_return`) حرفياً:
 * الحساب والتقريب للعرض، والتحقّق المحلي برسائل عربية مكافئة لتحقّق الخادم، وبناء عناصر
 * `lines` للحمولة. لا React ولا DOM — يُختبر بـ`node --test`.
 */
import { formatQuantity } from "./formatNumber.ts";

export interface FreeReturnLine {
  product_id: string | number;
  product_name?: string;
  quantity: string | number;
  unit_price: string | number;
  /** المستودع المختار للسطر — يفارق عند التركيب الافتراضي. */
  warehouse?: number | string | null;
  /** الأرقام التسلسلية المختارة — تُرسَل للسطر المتتبَّع وحده. */
  serials?: string[];
  is_serialized?: boolean;
}

export interface FreeReturnSummary {
  subtotal: number;
  vat: number;
  total: number;
}

export interface FreeReturnPayloadLine {
  product: number;
  quantity: string;
  unit_price: string;
  vat_percent: string;
  warehouse?: number;
  serials?: string[];
}

const round2 = (value: number): number => {
  const rounded = Math.round((value + Number.EPSILON) * 100) / 100;
  return rounded === 0 ? 0 : rounded;
};

const hasProduct = (line: FreeReturnLine): boolean =>
  line.product_id !== null
  && line.product_id !== undefined
  && String(line.product_id).trim() !== "";

const lineLabel = (line: FreeReturnLine): string => {
  const name = String(line.product_name || "").trim();
  if (name) return name;
  return hasProduct(line) ? `#${String(line.product_id).trim()}` : "بدون منتج";
};

const toFinite = (value: string | number | undefined | null, fallback = 0): number => {
  const raw = String(value ?? "").trim();
  if (!raw) return fallback;
  const n = Number(raw);
  return Number.isFinite(n) ? n : fallback;
};

/** صفّ فارغ تماماً (صفّ الإضافة التلقائي) — يُتجاهل في الحساب والبناء والتحقّق. */
const isBlankLine = (line: FreeReturnLine): boolean => {
  if (hasProduct(line)) return false;
  const quantity = String(line.quantity ?? "").trim();
  return String(line.unit_price ?? "").trim() === ""
    && (line.serials?.length ?? 0) === 0
    && (quantity === "" || quantity === "1");
};

/**
 * ملخّص العرض تحت الشبكة: صافي كل سطر مقرَّباً للقرش ثم ضريبته — يطابق تقريب
 * `_create_free_invoice_mode_return` (ROUND_HALF_UP لكل سطر ثم الجمع).
 */
export function summarizeFreeReturn(
  lines: FreeReturnLine[],
  vatPercent: string | number,
): FreeReturnSummary {
  const pct = toFinite(vatPercent);
  let subtotal = 0;
  let vat = 0;
  for (const line of lines) {
    if (!hasProduct(line)) continue;
    const qty = toFinite(line.quantity);
    const price = toFinite(line.unit_price);
    const lineNet = round2(qty * price);
    const lineVat = pct > 0 ? round2((lineNet * pct) / 100) : 0;
    subtotal += lineNet;
    vat += lineVat;
  }
  const net = round2(subtotal);
  const tax = round2(vat);
  return { subtotal: net, vat: tax, total: round2(net + tax) };
}

/**
 * أول رسالة خطأ محلية قبل الإرسال — برسائل عربية مكافئة لتحقّق الخادم،
 * و`null` إن صلحت الأسطر. الأسطر الفارغة (بلا منتج) تُتجاهل.
 */
export function validateFreeReturnLines(
  lines: FreeReturnLine[],
  opts: { hasWarehouses: boolean },
): string | null {
  let active = 0;
  for (const line of lines) {
    if (isBlankLine(line)) continue;
    if (!hasProduct(line)) {
      return "حدّد المنتج لكل سطر في المرتجع الحرّ.";
    }
    active += 1;
    const label = lineLabel(line);
    const qtyText = String(line.quantity ?? "").trim();
    const qty = Number(qtyText);
    if (qtyText === "" || !Number.isFinite(qty) || qty <= 0) {
      return `البند «${label}»: الكمية يجب أن تكون أكبر من صفر.`;
    }
    const priceText = String(line.unit_price ?? "").trim();
    const price = priceText === "" ? 0 : Number(priceText);
    if (!Number.isFinite(price)) {
      return "كمية أو سعر غير صالح في أحد البنود.";
    }
    if (price < 0) {
      return "سعر الوحدة لا يمكن أن يكون سالباً.";
    }
    const wh = line.warehouse;
    if (opts.hasWarehouses && (wh === null || wh === undefined || String(wh).trim() === "")) {
      return `البند «${label}»: اختر المستودع.`;
    }
    if (line.is_serialized === true) {
      const serials = (line.serials ?? [])
        .map((s) => String(s).trim())
        .filter(Boolean);
      if (serials.length === 0) {
        return `البند «${label}» يتتبّع الأرقام التسلسلية — حدّد الأرقام التسلسلية المرتجعة.`;
      }
      if (!Number.isInteger(qty)) {
        return `المنتج «${label}» يتتبّع أرقاماً تسلسلية — الكمية (${formatQuantity(qtyText, "0")}) يجب أن تكون عدداً صحيحاً.`;
      }
      if (serials.length !== qty) {
        return `البند «${label}»: عدد الأرقام التسلسلية (${formatQuantity(serials.length, "0")}) لا يطابق الكمية (${formatQuantity(qty, "0")}).`;
      }
    }
  }
  if (active === 0) return "أضِف بنداً واحداً على الأقل بكمية موجبة.";
  return null;
}

/**
 * عناصر `lines` في جسم `POST purchase-invoices/returns/` للوضع الحرّ:
 * الأسطر الفارغة تُتجاهل، و`serials` تُرسَل للمتتبَّع وحده، والنصوص كما في
 * الحمولة القائمة.
 */
export function buildFreeReturnLines(
  lines: FreeReturnLine[],
  vatPercent: string | number,
): FreeReturnPayloadLine[] {
  const vat = String(vatPercent ?? "").trim() || "0";
  const result: FreeReturnPayloadLine[] = [];
  for (const line of lines) {
    if (!hasProduct(line)) continue;
    const item: FreeReturnPayloadLine = {
      product: Number(String(line.product_id).trim()),
      quantity: String(line.quantity ?? "").trim(),
      unit_price: String(line.unit_price ?? "").trim() || "0",
      vat_percent: vat,
    };
    const whText = String(line.warehouse ?? "").trim();
    if (whText !== "") {
      const wh = Number(whText);
      if (Number.isFinite(wh) && wh > 0) item.warehouse = wh;
    }
    if (line.is_serialized === true) {
      item.serials = (line.serials ?? []).map((s) => String(s));
    }
    result.push(item);
  }
  return result;
}
