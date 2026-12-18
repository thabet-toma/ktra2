/**
 * N4-T8 — PurchaseReturnEditor (N-F3، جديد) «مرجع الشراء»
 * Ref: task5.md:741-742 + الفواتير.txt:1-8
 *
 * مرآة N4-T7 لكن لـ Purchase (شراء بدل بيع):
 *   - invoice_kind='purchase_return' + original_invoice (purchase) FK
 *   - مرتجع فاتورة مالي (`return_mode='invoice'`) بلا حركة مخزون: الجزء غير
 *     المستلم (حتى U) تسويةٌ فقط، والجزء المستلم يُخرَج بمرتجع إرسالية أو عند
 *     الترحيل وفق إعداد «الإخراج عند ترحيل مرتجع الفاتورة». والدولي غير المؤهَّل
 *     يبقى على المسار القديم (`legacy_combined`).
 *
 * يَعتمد على N8-T11 backend.
 */
import React, { useEffect, useState, useCallback, useMemo, useRef } from "react";
import { useLocation } from "react-router-dom";
import { useConfirm } from "../../contexts/ConfirmContext";
import { apiGetList } from "../../services/restApi";
import { listPickerProducts, inventoryApi } from "../../services/inventoryApi";
import { purchaseInvoiceApi, type PurchaseReturnCreatePayload } from "../../services/purchaseInvoiceApi";
import { formatMoney, formatQuantity } from "../../utils/formatNumber";
import { formatTimeValue } from "../../utils/formatDate";
import { resolveTenantId } from "../../utils/tenantContext";
import { splitReturnQuantity, summarizeReturnSplit, type ReturnMode } from "../../utils/purchaseReturnSplit";
import {
  summarizeFreeReturn,
  validateFreeReturnLines,
  buildFreeReturnLines,
  type FreeReturnLine,
} from "../../utils/freePurchaseReturn";
import {
  KitDocumentShell,
  KitGrid,
  useKitKeymap,
  type KitGridColumn,
  type KitToolbarAction,
  type KitTab,
} from "../kit";
import { Plus, Save, X, RefreshCw, AlertTriangle, Trash2 } from "lucide-react";
import { useDocumentDraft } from "../../hooks/useDocumentDraft";
import { DocumentDraftBanners } from "../shared/DocumentDraftBanners";
import { HeldProductOption } from "../shared/HeldRecordOptions";
import { SerialEntryModal } from "../shared/SerialEntryModal";
import { useMissingProducts } from "../../hooks/useMissingDocumentRecords";

type Product = {
  id: number;
  name?: string;
  name_ar?: string;
  name_en?: string;
  sku?: string;
  display_name?: string;
  unit_price?: string;
  /** T4: موقوف — يصل من جلب منتجات سطور المرجع القائم لا من المنتقي (نشطٌ فقط). */
  is_active?: boolean;
  /** PRET-FREE-RETURN-UI: عقد المنتقي يحمل الرَّمزين — الخدمة لا تُقبل حرّاً والمتتبَّع يطلب أرقاماً. */
  is_service?: boolean;
  is_serialized?: boolean;
};

const tracksSerials = (p?: Product): boolean =>
  Boolean(p && p.is_serialized && !p.is_service);

/** اسم المنتج للعرض — المنتجات تُعاد بحقول name_ar/display_name/sku لا name. */
const productLabel = (p?: Product): string =>
  (p &&
    (p.display_name || p.name_ar || p.name_en || p.name || p.sku)) ||
  (p ? `#${p.id}` : "");
type PurchaseInvoice = {
  id: number;
  invoice_number: string;
  partner?: number;
  partner_name?: string;
  invoice_date?: string;
  is_posted?: boolean;
  is_return?: boolean;
  invoice_type?: string;
};

interface ReturnLine {
  _idx: number;
  return_of_item?: number;
  product_id: string;
  product_name: string;
  quantity: string;
  unit_price: string;
  total: string;
  /** PRET-M6b: U غير المستلم المفتوح وreturnable من الفاتورة الأصلية — يغذّيان معاينة التقسيم. */
  U?: string;
  returnable?: string;
  /** PRET-M6b2: اختياري — السطر الحرّ والمسودّة المحلية القديمة بلا وضعٍ من الخادم. */
  return_mode?: ReturnMode;
  /** PRET-FREE-RETURN-UI: الوضع الحرّ — المستودع والأرقام التسلسلية للسطر. */
  warehouse?: number | "";
  serials?: string[];
  is_serialized?: boolean;
}

const emptyReturnLine = (idx: number, warehouse?: number | ""): ReturnLine => ({
  _idx: idx,
  product_id: "",
  product_name: "",
  quantity: "1",
  unit_price: "",
  total: "0",
  ...(warehouse !== undefined && warehouse !== "" ? { warehouse } : {}),
});

interface SupplierOption {
  id: number;
  name?: string;
  legal_name?: string;
}

const supplierLabel = (s: SupplierOption): string =>
  s.name || s.legal_name || `#${s.id}`;

interface WarehouseOption {
  id: number;
  name: string;
  is_default?: boolean;
  is_active?: boolean;
}

// PRET-M6b: صف في منتقي بنود المرجع — Q مفوتر · R مستلم · C مرتجع سابقاً ·
// U غير مستلم مفتوح · returnable قابل للإرجاع + كمية الإرجاع المختارة.
interface PickerRow {
  return_of_item: number;
  product: number | null;
  name: string;
  unit_price: string;
  Q: string;
  R: string;
  C: string;
  U: string;
  returnable: string;
  return_mode: ReturnMode;
  selected: boolean;
  return_qty: string;
}

interface Props {
  onBack?: () => void;
}

/** ISSUE #121: حمولة المسودّة المحلية — خفيفة تكفي وحدها لإعادة بناء الشاشة
 *  (issue #118)، لا صلة بحمولة الحفظ الخادمية التي يبنيها `submit`. */
interface PurchaseReturnDraftPayload {
  originalInvoiceId: number | "";
  returnDate: string;
  supplierId: number | "";
  supplierName: string;
  reason: string;
  lines: ReturnLine[];
  /** PRET-FREE-RETURN-UI: الغائبان في مسودّات ما قبل الوضع الحرّ ⇒ غير حرّ وضريبة «0». */
  freeMode?: boolean;
  vatPercent?: string;
}

export const PurchaseReturnEditor: React.FC<Props> = ({ onBack }) => {
  const today = new Date().toISOString().slice(0, 10);
  const location = useLocation();
  const confirm = useConfirm();
  /** PRET-FREE-RETURN-UI: `?mode=free` يفعّل الوضع الحرّ، و`?invoice=` له الأولوية عليه. */
  const urlFreeModeRequested = useMemo(() => {
    const params = new URLSearchParams(location.search);
    return !params.get("invoice") && params.get("mode") === "free";
  }, [location.search]);
  const [freeMode, setFreeMode] = useState<boolean>(urlFreeModeRequested);
  const [vatPercent, setVatPercent] = useState("0");
  const [suppliers, setSuppliers] = useState<SupplierOption[]>([]);
  const [warehouses, setWarehouses] = useState<WarehouseOption[]>([]);
  const [serialLineIdx, setSerialLineIdx] = useState<number | null>(null);
  const [originalInvoices, setOriginalInvoices] = useState<PurchaseInvoice[]>([]);
  /** PRET-M6c: نسخةٌ حيّة من القائمة لـeffect الرابط العميق، كي لا تكون القائمة
   *  في deps — تغيّرها (ردّ StrictMode الثاني مثلاً) كان يُلغي الطلب الجاري. */
  const originalInvoicesRef = useRef<PurchaseInvoice[]>([]);
  useEffect(() => { originalInvoicesRef.current = originalInvoices; }, [originalInvoices]);
  /** PRET-M6c (تصليح 2): فاتورة الرابط العميق المجلوبة بـ`get` (خارج أول 200) — `load()`
   *  يستبدل القائمة كلها عند «تحديث» أو في سباق StrictMode، فيُبقيها هذا الـref في الصدارة. */
  const deepLinkOptionRef = useRef<PurchaseInvoice | null>(null);
  const [products, setProducts] = useState<Product[]>([]);
  const [loading, setLoading] = useState(false);
  const [listLoaded, setListLoaded] = useState(false);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  const [originalInvoiceId, setOriginalInvoiceId] = useState<number | "">("");
  // الدولية: المؤهَّلة (2110 + حصص مورّد) مرتجع فاتورة مالي بلا حركة مخزون، وغير المؤهَّلة
  // تُعكس بنسبة قيدها بالمسار القديم (`_international_return_split`) — الشريط يوضّح أيّهما.
  const isInternationalOriginal = useMemo(
    () => originalInvoices.find((i) => i.id === originalInvoiceId)?.invoice_type === "international",
    [originalInvoices, originalInvoiceId],
  );
  const [returnDate, setReturnDate] = useState(today);
  const [supplierId, setSupplierId] = useState<number | "">("");
  const [supplierName, setSupplierName] = useState<string>("");
  const [reason, setReason] = useState("");
  const [lines, setLines] = useState<ReturnLine[]>([emptyReturnLine(0)]);

  // T4: بنود مرجعٍ منتجها أُوقف بعد الفاتورة الأصلية (مرتجعٌ مشروع) تغيب عن المنتقي
  // (نشطٌ فقط) فيظهر خيار السطر فارغاً؛ يُجلب فرداً ويُعرض خياراً للسطر ذاته وحده.
  const heldProducts = useMissingProducts<Product>(lines.map((l) => l.product_id), products);
  const visibleProducts = useMemo(
    () => (freeMode ? products.filter((p) => p.is_service !== true) : products),
    [freeMode, products],
  );

  // W6: منتقي بنود المرجع.
  const [pickerOpen, setPickerOpen] = useState(false);
  const [pickerRows, setPickerRows] = useState<PickerRow[]>([]);
  const [pickerLoading, setPickerLoading] = useState(false);

  // ISSUE #121: علامة «لُمِس» — تُرفَع مزامنةً داخل كل معالج تعديل مستخدم (لا
  // مشتقّة داخل useEffect؛ راجع تعليق الخطّاف نفسه: حالةٌ مشتقّة تفوّت بالضبط
  // حالة «عُدِّل مرّةً ثم غادر» التي صُمِّمت الميزة لأجلها).
  const [touched, setTouched] = useState(false);
  const markTouched = () => setTouched(true);

  const load = useCallback(async () => {
    setLoading(true);
    setErr(null);
    const tenantId = resolveTenantId();
    try {
      const [invs, prods] = await Promise.allSettled([
        // P0-5: أحدث 200 فاتورة (القائمة مُرقَّمة إلزامياً) — منتقي الأصل.
        apiGetList<PurchaseInvoice>("logistics/purchase-invoices/", { tenantId, query: { page: 1, page_size: 200, is_posted: "true" } }),
        listPickerProducts<Product>(tenantId),
      ]);
      if (invs.status === "fulfilled") {
        // مرحّلة فقط، وليست هي نفسها مرجعاً — صالحة كـ«فاتورة أصلية».
        const fetched = invs.value.filter((i) => i.is_posted && !i.is_return);
        // خيار الرابط العميق المحقون يتصدّر القائمة المجلوبة إن لم تحوِه — لا يُمسح بالتحديث.
        const injected = deepLinkOptionRef.current;
        setOriginalInvoices(
          injected && !fetched.some((i) => i.id === injected.id) ? [injected, ...fetched] : fetched,
        );
      }
      if (prods.status === "fulfilled") setProducts(prods.value);
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : "فشل التحميل");
    } finally {
      setLoading(false);
      setListLoaded(true);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  /** PRET-FREE-RETURN-UI: قائمتا الموردين المحليين والمستودعات النشطة — تُجلبان في الوضع الحرّ وحده. */
  const loadFreeOptions = useCallback(async () => {
    const tenantId = resolveTenantId();
    const [supRes, whRes] = await Promise.allSettled([
      apiGetList<SupplierOption>(
        "partners/lookup/?limit=500&partner_type=Supplier&supplier_scope=local",
        { tenantId },
      ),
      inventoryApi.getWarehouses({ active_only: "true" }) as Promise<WarehouseOption[]>,
    ]);
    if (supRes.status === "fulfilled") setSuppliers(supRes.value);
    if (whRes.status === "fulfilled") setWarehouses(whRes.value);
    if (supRes.status === "rejected" || whRes.status === "rejected") {
      setErr("تعذّر تحميل قائمة الموردين أو المستودعات. اضغط «تحديث» لإعادة المحاولة.");
    }
  }, []);

  useEffect(() => {
    if (freeMode) void loadFreeOptions();
  }, [freeMode, loadFreeOptions]);

  const defaultWarehouseId = useMemo<number | "">(
    () => warehouses.find((w) => w.is_default)?.id ?? warehouses[0]?.id ?? "",
    [warehouses],
  );

  // السطور التي أُنشئت قبل وصول المستودعات تأخذ الافتراضي عند توفّره.
  useEffect(() => {
    if (!freeMode || defaultWarehouseId === "") return;
    setLines((prev) => {
      let changed = false;
      const next = prev.map((l) => {
        if (l.warehouse != null && l.warehouse !== "") return l;
        changed = true;
        return { ...l, warehouse: defaultWarehouseId };
      });
      return changed ? next : prev;
    });
  }, [freeMode, defaultWarehouseId]);

  const productForLine = (line: ReturnLine): Product | undefined =>
    line.product_id ? products.find((p) => String(p.id) === String(line.product_id)) : undefined;

  const lineIsSerialized = (line: ReturnLine): boolean => {
    const p = productForLine(line);
    if (p) return tracksSerials(p);
    return Boolean(line.is_serialized);
  };

  // W7b: المورد موروث من الفاتورة الأصلية (يجب أن يصيب نفس حساب ذمم المورد عند العكس)
  // — يُضبط تلقائياً ويُعرض للقراءة فقط، لا يُحرّره المستخدم.
  // PRET-FREE-RETURN-UI: في الوضع الحرّ يُختار المورد من القائمة فلا يمسحه الأثر.
  useEffect(() => {
    if (freeMode) return;
    if (originalInvoiceId !== "") {
      const inv = originalInvoices.find((i) => i.id === originalInvoiceId);
      if (inv?.partner) setSupplierId(inv.partner);
      setSupplierName(inv?.partner_name || (inv?.partner ? `#${inv.partner}` : ""));
    } else {
      setSupplierId("");
      setSupplierName("");
    }
  }, [originalInvoiceId, originalInvoices, freeMode]);

  // W6: فتح منتقي البنود — يجلب Q مفوتر · R مستلم · C مرتجع سابقاً · U غير مستلم مفتوح
  // · returnable قابل للإرجاع من الخادم.
  const openPicker = useCallback(async (invId: number) => {
    setPickerLoading(true);
    setErr(null);
    setMsg(null);
    try {
      const data = await purchaseInvoiceApi.getReturnableLines(invId);
      const rows: PickerRow[] = (data.lines || []).map((l) => ({
        return_of_item: l.return_of_item,
        product: l.product ?? null,
        name: l.name,
        unit_price: l.unit_price,
        Q: l.Q,
        R: l.R,
        C: l.C,
        U: l.U,
        returnable: l.returnable,
        return_mode: l.return_mode,
        // البنود التي لم يبقَ منها شيء تبدأ غير مختارة ومعطّلة.
        selected: Number(l.returnable) > 0,
        return_qty: formatQuantity(l.returnable, "0"),
      }));
      setPickerRows(rows);
      setPickerOpen(true);
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : "تعذّر جلب بنود الفاتورة الأصلية.");
    } finally {
      setPickerLoading(false);
    }
  }, []);

  // فور اختيار الفاتورة الأصلية: افتح المنتقي (بدل نسخ كل الأسطر تلقائياً).
  useEffect(() => {
    if (originalInvoiceId !== "") void openPicker(Number(originalInvoiceId));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [originalInvoiceId]);

  /* PRET-M6c: رابط عميق من زرّ «مرتجع فاتورة» في الفاتورة —
     `/purchase-returns?invoice=NN`. يُقرأ مرّة واحدة بعد وصول قائمة الأصول
     (نمط `GoodsReceiptsPage.tsx`)، ولا يُعاد فتح المنتقي عند كل render أو عند
     تغيّر القائمة لاحقاً. فاتورة خارج أوّل 200 تُجلب بتفاصيلها وتُضاف خياراً
     (فيرثها منتقي البنود ومورّدها بالمسار القائم)، وغير المرحّلة والمرتجع
     و404 تبقى بلا منتقٍ مع رسالةٍ تشرح المخرج. */
  const deepLinkInvoiceId = useMemo(() => {
    const id = Number(new URLSearchParams(location.search).get("invoice") || 0);
    return Number.isFinite(id) && id > 0 ? id : 0;
  }, [location.search]);
  const deepLinkAppliedRef = useRef(false);
  /* ISSUE #121 بنمط `GoodsReceiptsPage.tsx` (`cameFromDeepLinkRef`): فتحٌ
     بـ`?invoice=` أو بـ`?mode=free` نيّةٌ صريحة، فلا تُغلَب بمسودّةٍ محفوظة. */
  const cameFromDeepLinkRef = useRef(deepLinkInvoiceId > 0 || urlFreeModeRequested);
  useEffect(() => {
    if (!deepLinkInvoiceId || !listLoaded || deepLinkAppliedRef.current) return;
    deepLinkAppliedRef.current = true;
    const known = originalInvoicesRef.current.find((i) => i.id === deepLinkInvoiceId);
    if (known) {
      setOriginalInvoiceId(known.id);
      return;
    }
    let alive = true;
    void (async () => {
      try {
        const dto = await purchaseInvoiceApi.get(deepLinkInvoiceId);
        if (!alive) return;
        if (!dto.id || !dto.is_posted || dto.is_return) {
          setErr(
            "لا يمكن إنشاء مرتجع فاتورة لهذه الفاتورة: يجب أن تكون فاتورة شراء مرحّلة وليست مرتجعاً. اختر فاتورة أصلية من القائمة.",
          );
          return;
        }
        const option: PurchaseInvoice = {
          id: Number(dto.id),
          invoice_number: dto.invoice_number || `#${dto.id}`,
          partner: dto.partner,
          partner_name: dto.partner_name,
          invoice_date: dto.invoice_date || undefined,
          is_posted: Boolean(dto.is_posted),
          is_return: Boolean(dto.is_return),
          invoice_type: dto.invoice_type,
        };
        deepLinkOptionRef.current = option;
        // مُحدِّث دالّي: لا لقطة قديمة، والفاتورة المجلوبة تتصدّر بلا تكرار.
        setOriginalInvoices((prev) => [option, ...prev.filter((i) => i.id !== option.id)]);
        setOriginalInvoiceId(option.id);
      } catch {
        if (!alive) return;
        setErr(
          "تعذّر فتح الفاتورة المطلوبة — قد تكون محذوفة أو لا تملك صلاحية عرضها. اختر فاتورة أصلية من القائمة.",
        );
      }
    })();
    // الإلغاء لفكّ المكوّن وحده: القائمة خارج deps عمداً (تُقرأ عبر ref).
    return () => { alive = false; };
  }, [deepLinkInvoiceId, listLoaded]);

  const setPickerField = (i: number, patch: Partial<PickerRow>) => {
    setPickerRows((prev) => prev.map((r, idx) => (idx === i ? { ...r, ...patch } : r)));
  };

  // تأكيد المنتقي: البنود المختارة فقط تدخل المرجع، بكميات مقيّدة بالقابل للإرجاع.
  const confirmPicker = () => {
    const chosen = pickerRows.filter(
      (r) => r.selected && Number(r.return_qty) > 0 && Number(r.returnable) > 0,
    );
    if (chosen.length === 0) {
      setErr("اختر بنداً واحداً على الأقل بكمية إرجاع موجبة.");
      return;
    }
    const clamped = chosen.map((r, idx) => {
      const q = Math.min(Number(r.return_qty) || 0, Number(r.returnable) || 0);
      return {
        _idx: idx,
        return_of_item: r.return_of_item,
        product_id: r.product != null ? String(r.product) : "",
        product_name: r.name,
        quantity: formatQuantity(String(q), "0"),
        unit_price: formatQuantity(r.unit_price, "0"),
        total: (q * (Number(r.unit_price) || 0)).toFixed(2),
        U: r.U,
        returnable: r.returnable,
        return_mode: r.return_mode,
      } as ReturnLine;
    });
    setLines(clamped);
    setPickerOpen(false);
    markTouched();
    setMsg("تم اختيار البنود — راجع الكميات ثم احفظ المرتجع.");
  };

  const updateLine = (i: number, patch: Partial<ReturnLine>) => {
    markTouched();
    setLines((prev) => {
      const next = [...prev];
      const row = { ...next[i], ...patch };
      const q = Number(row.quantity) || 0;
      const p = Number(row.unit_price) || 0;
      row.total = (q * p).toFixed(2);
      next[i] = row;
      if (i === next.length - 1 && (row.return_of_item != null || row.product_id || row.quantity)) {
        next.push(emptyReturnLine(next.length, freeMode ? defaultWarehouseId : undefined));
      }
      return next;
    });
  };

  const removeLine = (i: number) => {
    markTouched();
    setLines((prev) => {
      const next = prev.filter((_, idx) => idx !== i).map((l, idx) => ({ ...l, _idx: idx }));
      return next.length ? next : [emptyReturnLine(0, freeMode ? defaultWarehouseId : undefined)];
    });
  };

  const totalAmount = lines.reduce((s, l) => s + (Number(l.total) || 0), 0);

  /** PRET-FREE-RETURN-UI: ملخّص قبل الضريبة/الضريبة/الإجمالي أسفل الشبكة في الوضع الحرّ. */
  const freeSummary = useMemo(
    () => summarizeFreeReturn(lines, vatPercent),
    [lines, vatPercent],
  );

  /** PRET-M6b: تقسيم سطر مرتجع الفاتورة — null للسطر الحرّ أو مسودّة قديمة بلا returnable. */
  const splitForLine = (l: ReturnLine) =>
    l.return_of_item != null && l.returnable != null
      ? splitReturnQuantity({
          quantity: l.quantity,
          U: l.U,
          returnable: l.returnable,
          returnMode: l.return_mode,
        })
      : null;

  // معاينة التقسيم لسطور الفاتورة الأصلية وحدها (السطر الحرّ لا يدخل التقسيم).
  const returnSplitSummary = useMemo(
    () =>
      summarizeReturnSplit(
        lines
          .filter((l) => l.return_of_item != null && l.returnable != null)
          .map((l) => ({
            quantity: l.quantity,
            U: l.U,
            returnable: l.returnable,
            returnMode: l.return_mode,
          })),
      ),
    [lines],
  );

  // PRET-M6b2: سطورٌ مختارة فعلاً ووضعها من الخادم — الشريط الدولي يتبعها لا نوع الأصل وحده.
  const pickedLines = lines.filter((l) => l.return_of_item != null);
  const hasLegacyPickedLines = pickedLines.some((l) => l.return_mode === "legacy_combined");
  const hasInvoicePickedLines = pickedLines.some((l) => l.return_mode === "invoice");
  const legacyOutTotal = returnSplitSummary.legacyOut ?? 0;

  /* ISSUE #121: مسودّة محلية (IndexedDB، issue #118) — هذه الشاشة تُنشئ
   * مرجعاً جديداً دائماً (لا تحرير مرجعٍ قائم)، فـ`docId`/`isPosted`/
   * `docUpdatedAt` ثوابت. الحمولة كائنٌ خفيف يكفي وحده لإعادة بناء الشاشة؛
   * لا صلة بحمولة الحفظ الخادمية التي يبنيها `submit`. */
  const draftPayload = useMemo<PurchaseReturnDraftPayload>(
    () => ({ originalInvoiceId, returnDate, supplierId, supplierName, reason, lines, freeMode, vatPercent }),
    [originalInvoiceId, returnDate, supplierId, supplierName, reason, lines, freeMode, vatPercent],
  );

  /** يطبّق حمولة مسودّةٍ على الشاشة بلا حارس — لقرارٍ صريح من المستخدم (فتح يتيم،
   *  «استعرض مسودتي») عبر `DocumentDraftBanners`، حتى بعد رابطٍ عميق. */
  const applyDraft = useCallback((restored: PurchaseReturnDraftPayload) => {
    // مسودّة قديمة بلا الحقلين تُستعاد كما كانت: غير حرّة وضريبة «0».
    setFreeMode(Boolean(restored.freeMode));
    setVatPercent(typeof restored.vatPercent === "string" ? restored.vatPercent : "0");
    setOriginalInvoiceId(restored.originalInvoiceId);
    setReturnDate(restored.returnDate);
    setSupplierId(restored.supplierId);
    setSupplierName(restored.supplierName);
    setReason(restored.reason);
    setLines(Array.isArray(restored.lines) ? restored.lines : [emptyReturnLine(0)]);
    setSerialLineIdx(null);
    // استعادةٌ من مسودّة تعني اختلافاً عن الشاشة الفارغة — تُسجَّل «ملموسة»
    // فوراً كي يبقى الحارس وسياسة الحفظ متّسقين مع ما يراه المستخدم فعلاً.
    setTouched(true);
  }, []);

  /** الاستعادة التلقائية للخطّاف وحدها: رابطٌ عميقٌ صريحٌ لفاتورةٍ بعينها يسبق أيّ
   *  مسودّةٍ محفوظة — وإلا ناقضتها. لا تحجب فتح اليتيم يدوياً (`applyDraft`). */
  const onRestoreDraft = useCallback((restored: PurchaseReturnDraftPayload) => {
    if (cameFromDeepLinkRef.current) return;
    applyDraft(restored);
  }, [applyDraft]);

  const draftApi = useDocumentDraft<PurchaseReturnDraftPayload>({
    docType: "purchase_return",
    docId: null,
    payload: draftPayload,
    isTouched: touched,
    onRestore: onRestoreDraft,
    isPosted: false,
    docUpdatedAt: null,
  });
  const { draftSavedAt, draftSaveFailed, discardDraft } = draftApi;
  /* ISSUE #118 بنمط `GoodsReceiptsPage.tsx`: لا شريط «استعادة» لمسودّةٍ لم
     تُطبَّق تلقائياً لأن رابطاً عميقاً سبقها؛ يُخفى `restoredBanner` وحده، وحفظُ
     المسودة الفاشل واليتامى يبقيان — وفتح اليتيم يدوياً يمرّ عبر `applyDraft`. */
  const draftApiForBanner = cameFromDeepLinkRef.current
    ? { ...draftApi, restoredBanner: null }
    : draftApi;

  /* ISSUE #120: الحارسُ مقلوب — يعترض المغادرةَ فقط إن فشل الحفظُ المحلّيّ فعلاً. */
  useEffect(() => {
    const handleBeforeUnload = (e: BeforeUnloadEvent) => {
      if (draftSaveFailed) {
        e.preventDefault();
        e.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => window.removeEventListener("beforeunload", handleBeforeUnload);
  }, [draftSaveFailed]);

  /** «تراجع» على شريط الاستعادة: يعيد الشاشة إلى حالتها الفارغة ويمسح المسودّة. */
  const handleUndoDraft = useCallback(() => {
    setFreeMode(urlFreeModeRequested);
    setVatPercent("0");
    setOriginalInvoiceId("");
    setReturnDate(today);
    setSupplierId("");
    setSupplierName("");
    setReason("");
    setLines([emptyReturnLine(0, urlFreeModeRequested ? defaultWarehouseId : undefined)]);
    setSerialLineIdx(null);
    setTouched(false);
    void discardDraft();
  }, [discardDraft, urlFreeModeRequested, defaultWarehouseId, today]);

  /** PRET-FREE-RETURN-UI: تبديل الوضع يمسح البنود والفاتورة الأصلية والمورد — بتأكيدٍ إن كانت مسودة سطور. */
  const handleToggleFreeMode = async (next: boolean) => {
    if (next === freeMode) return;
    if (lines.some((l) => Boolean(l.product_id) || l.return_of_item != null)) {
      if (!(await confirm({ title: "تبديل الوضع", message: "تبديل الوضع يمسح البنود. متابعة؟", confirmText: "متابعة" }))) return;
    }
    setFreeMode(next);
    setOriginalInvoiceId("");
    setSupplierId("");
    setSupplierName("");
    setVatPercent("0");
    setLines([emptyReturnLine(0, next ? defaultWarehouseId : undefined)]);
    setPickerOpen(false);
    setPickerRows([]);
    setSerialLineIdx(null);
    setErr(null);
    setMsg(null);
    markTouched();
  };

  const submit = async () => {
    if (!supplierId) {
      setErr("اختر المورد.");
      return;
    }
    let payload: PurchaseReturnCreatePayload;
    let hasLegacySent = false;

    if (freeMode) {
      const vatText = vatPercent.trim() === "" ? "0" : vatPercent.trim();
      const vatValue = Number(vatText);
      if (!Number.isFinite(vatValue) || vatValue < 0 || vatValue > 100) {
        setErr("نسبة الضريبة يجب أن تكون بين 0 و 100.");
        return;
      }
      const freeInput: FreeReturnLine[] = lines.map((l) => ({
        product_id: l.product_id,
        product_name: l.product_name,
        quantity: l.quantity,
        unit_price: l.unit_price,
        warehouse: l.warehouse,
        serials: l.serials,
        is_serialized: lineIsSerialized(l),
      }));
      const validationError = validateFreeReturnLines(freeInput, {
        hasWarehouses: warehouses.length > 0,
      });
      if (validationError) {
        setErr(validationError);
        return;
      }
      payload = {
        original_invoice: null,
        supplier: Number(supplierId),
        return_date: returnDate,
        reason: reason || "",
        lines: buildFreeReturnLines(freeInput, vatText),
      };
    } else {
      // PRET-M6b: سطرٌ من الفاتورة الأصلية بكمية ≤ 0 لا يُرسل صامتاً — يُرفض بنصٍّ يسمّيه.
      const invalidReturn = lines.find((l) => splitForLine(l)?.invalid);
      if (invalidReturn) {
        setErr(
          `البند «${invalidReturn.product_name || `#${invalidReturn.return_of_item}`}»: ` +
          "الكمية يجب أن تكون أكبر من صفر."
        );
        return;
      }
      // PRET-M6b: تجاوز القابل للإرجاع يمنع الحفظ — بالأرقام لا بفحص خادميٍّ متأخر.
      const exceeding = lines.find((l) => splitForLine(l)?.exceeds);
      if (exceeding) {
        const split = splitForLine(exceeding)!;
        setErr(
          `البند «${exceeding.product_name || `#${exceeding.return_of_item}`}»: ` +
          `الكمية (${formatQuantity(split.quantity)}) تتجاوز القابل للإرجاع ` +
          `(${formatQuantity(exceeding.returnable)}).`
        );
        return;
      }
      const sendable = lines.filter(
        (l) => (l.return_of_item != null || Boolean(l.product_id)) && Number(l.quantity) > 0,
      );
      const payloadLines = sendable.map((l) => {
        const line: PurchaseReturnCreatePayload["lines"][number] = {
          quantity: l.quantity,
          unit_price: l.unit_price || "0",
        };
        if (l.return_of_item != null) {
          line.return_of_item = l.return_of_item;
        }
        if (l.product_id) {
          const pid = Number(l.product_id);
          if (Number.isFinite(pid) && pid > 0) {
            line.product = pid;
          }
        }
        return line;
      });
      if (payloadLines.length === 0) {
        setErr("أضِف بنداً واحداً على الأقل بكمية موجبة.");
        return;
      }
      // PRET-M6b2: أي سطرٍ مُرسَل بالمسار القديم يخرج كامل كمية المرتجع من المخزن عند الترحيل.
      hasLegacySent = sendable.some((l) => l.return_mode === "legacy_combined");
      // سطور `invoice` ماليةٌ بلا حركة مخزون: غير المستلم تسويةٌ، والمستلم يُخرَج بمرتجع
      // إرسالية أو عند الترحيل وفق الإعداد؛ وسطور `legacy_combined` تُخرج كامل كميتها من
      // المخزن عند الترحيل. الحفظ هنا مسودّة؛ القيد العكسي يُرحّل عند الترحيل.
      payload = {
        original_invoice: originalInvoiceId || null,
        supplier: Number(supplierId),
        return_date: returnDate,
        reason: reason || "",
        lines: payloadLines,
      };
    }

    setSaving(true);
    setErr(null);
    setMsg(null);
    try {
      const ret = await purchaseInvoiceApi.createReturn(payload);
      const num = ret?.invoice_number ? ` رقم ${ret.invoice_number}` : "";
      setMsg(
        `✓ تم حفظ مرتجع الشراء${num} كمسودة. افتحه من «فواتير الشراء» واضغط «ترحيل» لتخفيض ذمم المورد.` +
        (hasLegacySent ? " ترحيله يُخرج الكمية من المخزن." : "")
      );
      if (freeMode) {
        setLines([emptyReturnLine(0, defaultWarehouseId)]);
        setSupplierId("");
        setSupplierName("");
        setVatPercent("0");
        setOriginalInvoiceId("");
        setReason("");
      } else {
        setLines([emptyReturnLine(0)]);
        setOriginalInvoiceId("");
        setReason("");
      }
      setTouched(false);
      // ISSUE #118 §٥: حفظٌ صريحٌ ناجح ⇒ انتهت وظيفة المسودّة المحلية.
      void discardDraft();
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : "فشل حفظ/ترحيل مرتجع الشراء.");
    } finally {
      setSaving(false);
    }
  };

  useKitKeymap({
    Escape: onBack || (() => undefined),
    F12: () => void submit(),
    F5: () => { void load(); if (freeMode) void loadFreeOptions(); },
  });

  const gridColumns: KitGridColumn<ReturnLine>[] = [
    { key: "seq", header: "#", width: "40px", align: "center", readOnly: true },
    { key: "product", header: "المنتج", width: "30%" },
    { key: "quantity", header: "الكمية", width: "100px", align: "center", type: "number" },
    { key: "unit_price", header: "سعر الوحدة", width: "120px", align: "center", type: "number" },
    { key: "total", header: "الإجمالي", width: "120px", align: "center", readOnly: true },
    ...(freeMode
      ? [
          { key: "warehouse", header: "المستودع", width: "160px", align: "center" as const },
          { key: "serials", header: "الأرقام التسلسلية", width: "150px", align: "center" as const, readOnly: true },
        ]
      : []),
    { key: "del", header: "", width: "40px", align: "center" },
  ];
  const gridColumn = (key: string) => gridColumns.find((c) => c.key === key)!;

  const getCell = (row: ReturnLine, key: string): string | number => {
    switch (key) {
      case "seq": return row._idx + 1;
      case "unit_price": return row.unit_price;
      case "total": return formatMoney(row.total);
      default: return "";
    }
  };

  gridColumn("product").render = (row) => (
    row.return_of_item != null && !row.product_id ? (
      <span className="px-2 text-xs font-medium text-[var(--color-text)]">
        {row.product_name || `#${row.return_of_item}`}
      </span>
    ) : (
      <select
        className="ktra-input"
        value={row.product_id}
        onChange={(e) => {
          const p = products.find((x) => String(x.id) === e.target.value);
          if (freeMode) {
            updateLine(row._idx, {
              return_of_item: undefined,
              product_id: e.target.value,
              product_name: productLabel(p),
              unit_price: formatQuantity(row.unit_price || p?.unit_price || "0", "0"),
              is_serialized: tracksSerials(p),
              serials: [],
            });
            return;
          }
          updateLine(row._idx, {
            return_of_item: undefined,
            product_id: e.target.value,
            product_name: productLabel(p),
            unit_price: formatQuantity(row.unit_price || p?.unit_price || "0", "0"),
          });
        }}
      >
        <option value="">— اختر —</option>
        {visibleProducts.map((p) => (
          <option key={p.id} value={p.id}>{productLabel(p)}</option>
        ))}
        <HeldProductOption
          value={row.product_id} products={visibleProducts} extras={heldProducts}
          label={productLabel} fallbackName={row.product_name}
        />
      </select>
    )
  );

  // PRET-M6b: خلية الكمية تتلوّن حين تتجاوز القابل للإرجاع أو تكون غير صالحة — قبل الحفظ لا بعده.
  // مُعدِّل `!` لازم: قاعدة `.ktra-doc input` خارج الطبقات تغلب أدوات Tailwind العاديّة.
  gridColumn("quantity").render = (row, rowIndex) => {
    const split = splitForLine(row);
    const hasError = Boolean(split?.exceeds || split?.invalid);
    return (
      <input
        id={`ktra-grid-input-${rowIndex}-quantity`}
        data-ktra-key="1"
        inputMode="decimal"
        value={row.quantity}
        aria-invalid={hasError || undefined}
        title={
          split?.exceeds
            ? `تتجاوز القابل للإرجاع (${formatQuantity(row.returnable)})`
            : split?.invalid
              ? "الكمية يجب أن تكون أكبر من صفر"
              : undefined
        }
        className={hasError ? "text-[var(--ktra-danger)]! bg-[var(--ktra-danger-bg)]!" : undefined}
        onChange={(e) => updateLine(rowIndex, { quantity: e.target.value })}
      />
    );
  };

  if (freeMode) {
    gridColumn("warehouse").render = (row) => (
      <select
        className="ktra-input"
        value={row.warehouse ?? ""}
        onChange={(e) => updateLine(row._idx, {
          warehouse: e.target.value ? Number(e.target.value) : "",
        })}
      >
        <option value="">— اختر —</option>
        {warehouses.map((w) => (
          <option key={w.id} value={w.id}>{w.name}</option>
        ))}
      </select>
    );
    gridColumn("serials").render = (row) => {
      if (!lineIsSerialized(row)) return <span>—</span>;
      const selectedLabel = formatQuantity(row.serials?.length ?? 0, "0");
      const qtyLabel = formatQuantity(row.quantity, "0");
      return (
        <button
          type="button"
          className="ktra-btn"
          onClick={() => setSerialLineIdx(row._idx)}
        >
          {`الأرقام (${selectedLabel}/${qtyLabel})`}
        </button>
      );
    };
  }

  gridColumn("del").render = (row) =>
    lines.length > 1 ? (
      <button type="button" className="ktra-iconbtn ktra-iconbtn--danger" onClick={() => removeLine(row._idx)}>
        <Trash2 className="w-3 h-3" />
      </button>
    ) : null;

  const gridOnChange = (rowIndex: number, key: string, value: string) => {
    if (key === "unit_price") updateLine(rowIndex, { unit_price: value });
  };

  const actions: KitToolbarAction[] = [
    {
      key: "save",
      label: saving ? "..." : "حفظ المرتجع كمسودة (F12)",
      icon: <Save />,
      onClick: () => void submit(),
      disabled: saving,
    },
    ...(freeMode
      ? []
      : [{
          key: "pick",
          label: "اختيار البنود من الأصلية",
          icon: <Plus />,
          onClick: () => {
            if (originalInvoiceId === "") { setErr("اختر الفاتورة الأصلية أولاً"); return; }
            void openPicker(Number(originalInvoiceId));
          },
          separatorBefore: true,
        } as KitToolbarAction]),
    {
      key: "refresh",
      label: "تحديث",
      icon: <RefreshCw className={loading ? "animate-spin" : ""} />,
      onClick: () => {
        void load();
        if (freeMode) void loadFreeOptions();
      },
      separatorBefore: true,
    },
    ...(onBack ? [{ key: "back", label: "خروج", icon: <X />, onClick: onBack, danger: true } as KitToolbarAction] : []),
  ];

  const tabs: KitTab[] = [
    {
      key: "main",
      label: "بيانات المرتجع",
      content: (
        <div style={{ padding: "8px" }}>
          {err && <div className="ktra-banner ktra-banner--err" style={{ marginBottom: "8px" }}><AlertTriangle className="w-3 h-3 inline" /> {err}</div>}
          {msg && <div className="ktra-banner" style={{ marginBottom: "8px", color: "var(--ktra-ok, #2d7d46)" }}>{msg}</div>}
          {freeMode && (
            <div className="ktra-banner mb-2" data-testid="free-return-note">
              مرتجع حرّ بالعملة المحلية: يُحفظ مرتجع فاتورة مسودة، وعند الترحيل تُخرَج كامل الكمية تلقائياً
              بمرتجع إرسالية من المستودع المحدّد. فرق سعر الإرجاع عن التكلفة يُقيَّد على حساب الفروقات.
              إلغاء الترحيل ممنوع ما دام عليه استرداد أو تخصيص.
            </div>
          )}
          {!freeMode && isInternationalOriginal && hasLegacyPickedLines && (
            <div className="ktra-banner mb-2" data-testid="international-return-note">
              مرتجع فاتورة دولية: سعر البند محمَّل (بضاعة + شحن + تخليص + نقل) ويُقرأ من الفاتورة.
              يُعكس قيدها بنسبة ما يُرجَع — ذمّة المورد بحصّته وحدها، وحصص الشحن والتخليص والنقل
              تعود مصروفاً، والمخزون بالمحمَّل. إجمالي المرتجع بعد الحفظ = ما يُردّ على المورد.
            </div>
          )}
          {!freeMode && isInternationalOriginal && hasInvoicePickedLines && !hasLegacyPickedLines && (
            <div className="ktra-banner mb-2" data-testid="international-return-note">
              <div>
                مرتجع فاتورة دولية مؤهَّلة: ماليٌّ بالكامل — لا يحرّك المخزون.
              </div>
              <div className="mt-1">
                يُدان المورد بحصّته وحدها، ويُعكس وسيط الاستلام (2110) بالكلفة المحمَّلة لا المخزون؛ ويذهب فرق حصص الشحن والتخليص والنقل إلى «فروقات أسعار الشراء» ولا تُعكس مستحقّاتها. والكمية المستلمة تُخرَج بمرتجع إرسالية أو تلقائياً عند الترحيل وفق إعداد «الإخراج عند ترحيل مرتجع الفاتورة».
              </div>
            </div>
          )}

          <KitGrid<ReturnLine>
            columns={gridColumns}
            rows={lines}
            getCell={getCell}
            getRowKey={(r) => r._idx}
            onChange={gridOnChange}
            onAddRow={() => {
              setLines((prev) => [...prev, emptyReturnLine(prev.length, freeMode ? defaultWarehouseId : undefined)]);
              markTouched();
            }}
            emptyHint="ابدأ إدخال البنود المرتجعة للمورد"
          />

          {!freeMode && (returnSplitSummary.notReceived > 0 ||
            returnSplitSummary.received > 0 ||
            legacyOutTotal > 0) && (
            <div
              className="mt-2 rounded border border-[var(--color-border)] px-3 py-2 text-xs text-[var(--color-text)]"
              data-testid="return-split-preview"
            >
              {(returnSplitSummary.notReceived > 0 || returnSplitSummary.received > 0) && (
                <div>
                  منها <b className="ktra-num">{formatQuantity(returnSplitSummary.notReceived)}</b> غير مستلم: تسوية فقط
                  {" · "}
                  منها <b className="ktra-num">{formatQuantity(returnSplitSummary.received)}</b> مستلم: يحتاج إخراجاً من المخزن
                </div>
              )}
              {legacyOutTotal > 0 && (
                <>
                  <div>
                    منها <b className="ktra-num">{formatQuantity(legacyOutTotal)}</b> بالمسار القديم: تخرج كلها من المخزن عند الترحيل
                  </div>
                  <div className="mt-1 text-[var(--color-text-muted)]">
                    هذه البنود لم تمرّ بوسيط الاستلام (2110) أو فاتورتها دولية غير مؤهَّلة، فيُرجعها النظام بالمسار القديم.
                  </div>
                </>
              )}
              {returnSplitSummary.received > 0 && (
                <div className="mt-1 text-[var(--color-text-muted)]">
                  الكمية المستلمة تُخرَج من المخزن عند الترحيل وفق إعداد «الإخراج عند ترحيل مرتجع الفاتورة»،
                  أو أنشئ مرتجع إرسالية أولاً.
                </div>
              )}
            </div>
          )}

          {freeMode ? (
            <div
              className="mt-2 rounded border border-[var(--color-border)] px-3 py-2 text-xs text-[var(--color-text)]"
              data-testid="free-return-summary"
            >
              <div className="flex items-center justify-between">
                <span>قبل الضريبة</span>
                <span className="ktra-num">{formatMoney(freeSummary.subtotal)}</span>
              </div>
              <div className="flex items-center justify-between">
                <span>الضريبة</span>
                <span className="ktra-num">{formatMoney(freeSummary.vat)}</span>
              </div>
              <div className="mt-1 flex items-center justify-between font-bold">
                <span>الإجمالي</span>
                <span className="ktra-num">{formatMoney(freeSummary.total)}</span>
              </div>
            </div>
          ) : (
            <div className="ktra-total-row ktra-total-row--grand" style={{ marginTop: "8px", padding: "8px 12px" }}>
              <span>إجمالي المرجوع للمورد</span>
              <span className="ktra-num font-bold">{formatMoney(totalAmount)}</span>
            </div>
          )}

          <div style={{ marginTop: "12px" }}>
            <label className="ktra-field">
              <span className="ktra-field-label">سبب الإرجاع للمورد</span>
              <textarea className="ktra-input" rows={3} value={reason} onChange={(e) => { setReason(e.target.value); markTouched(); }} placeholder="عيب جودة / كميات زائدة / ..." data-testid="return-reason" />
            </label>
          </div>
        </div>
      ),
    },
  ];

  return (
    <div style={{ minHeight: "calc(100vh - 5rem)" }}>
      <KitDocumentShell
        title="مرتجع الشراء (Purchase Return)"
        state={freeMode ? "مرتجع حرّ جديد" : originalInvoiceId ? `للفاتورة #${originalInvoiceId}` : "مرتجع جديد"}
        actions={actions}
        header={
          <>
            <label className="ktra-field">
              <span className="ktra-field-label">تاريخ المرجوع</span>
              <input type="date" className="ktra-input" value={returnDate} onChange={(e) => { setReturnDate(e.target.value); markTouched(); }} />
            </label>
            <label className="ktra-field">
              <span className="ktra-field-label">نوع المرتجع</span>
              <span className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  data-testid="free-mode-toggle"
                  checked={freeMode}
                  disabled={saving}
                  onChange={(e) => handleToggleFreeMode(e.target.checked)}
                />
                بلا فاتورة أصلية (مرتجع حرّ)
              </span>
            </label>
            {freeMode ? (
              <>
                <label className="ktra-field min-w-[200px]">
                  <span className="ktra-field-label">المورد *</span>
                  <select
                    className="ktra-input"
                    data-testid="free-supplier-select"
                    value={supplierId}
                    onChange={(e) => {
                      const id = e.target.value ? Number(e.target.value) : "";
                      setSupplierId(id);
                      const s = suppliers.find((x) => String(x.id) === String(id));
                      setSupplierName(s ? supplierLabel(s) : "");
                      markTouched();
                    }}
                  >
                    <option value="">— اختر المورد —</option>
                    {suppliers.map((s) => (
                      <option key={s.id} value={s.id}>
                        {supplierLabel(s)}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="ktra-field min-w-[140px]">
                  <span className="ktra-field-label">نسبة الضريبة %</span>
                  <input
                    type="number"
                    className="ktra-input"
                    data-testid="free-vat-percent"
                    min={0}
                    max={100}
                    step="0.01"
                    value={vatPercent}
                    onChange={(e) => { setVatPercent(e.target.value); markTouched(); }}
                  />
                </label>
              </>
            ) : (
              <>
                <label className="ktra-field" style={{ minWidth: "200px" }}>
                  <span className="ktra-field-label">فاتورة الشراء الأصلية *</span>
                  <select
                    className="ktra-input"
                    value={originalInvoiceId}
                    onChange={(e) => { setOriginalInvoiceId(e.target.value ? Number(e.target.value) : ""); markTouched(); }}
                  >
                    <option value="">— اختر —</option>
                    {originalInvoices.map((i) => (
                      <option key={i.id} value={i.id}>
                        {i.invoice_number} ({i.partner_name || `#${i.partner ?? "?"}`})
                      </option>
                    ))}
                  </select>
                </label>
                <label className="ktra-field" style={{ minWidth: "180px" }}>
                  <span className="ktra-field-label">المورد (موروث من الفاتورة)</span>
                  <input
                    className="ktra-input"
                    value={supplierName || "— اختر الفاتورة الأصلية —"}
                    readOnly
                    title="المورد يُورَّث من الفاتورة الأصلية ولا يُعدَّل — قيد العكس يجب أن يصيب نفس حساب ذمم المورد."
                  />
                </label>
              </>
            )}
          </>
        }
        tabs={tabs}
        status={
          <>
            <span className="ktra-status-item">عدد البنود <b>{lines.filter((l) => l.return_of_item != null || Boolean(l.product_id)).length}</b></span>
            <span className="ktra-status-item">الإجمالي <b className="ktra-num">{formatMoney(freeMode ? freeSummary.total : totalAmount)}</b></span>
            {/* issue #109 §٦: مؤشّر دائم كي لا يضغط المستخدم «حفظ» احتياطاً كل دقيقة — لا يوجد حفظٌ خادميّ فوريّ في هذه الشاشة أصلاً. */}
            {draftSavedAt && (
              <span className="ktra-status-item" data-testid="draft-saved-indicator">
                مسودة محلية <b>حُفظ {formatTimeValue(draftSavedAt)}</b>
              </span>
            )}
          </>
        }
      >
        <DocumentDraftBanners draft={draftApiForBanner} onApplyDraft={applyDraft} onUndo={handleUndoDraft} isTouched={touched} />
      </KitDocumentShell>

      {/* W6 + PRET-M6b: منتقي بنود المرجع — Q/R/C/U وreturnable وسقف كمية الإرجاع. */}
      {pickerOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
          onClick={() => setPickerOpen(false)}
        >
          <div
            dir="rtl"
            className="bg-[var(--color-surface)] rounded-xl shadow-2xl w-full max-w-4xl max-h-[85vh] overflow-hidden flex flex-col border border-[var(--color-border)]"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between px-4 py-3 border-b border-[var(--color-border)]">
              <h3 className="text-sm font-bold text-[var(--color-text)]">اختيار بنود الإرجاع</h3>
              <button type="button" className="ktra-iconbtn" onClick={() => setPickerOpen(false)} title="إغلاق">
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="px-4 py-2 text-xs text-[var(--color-text-muted)]">
              اختر البنود التي تريد إرجاعها وحدّد الكمية — لا يمكن تجاوز «القابل للإرجاع».
            </div>
            <div className="flex-1 overflow-y-auto px-2">
              {pickerLoading ? (
                <div className="p-6 text-center text-sm text-[var(--color-text-muted)]">جارٍ التحميل…</div>
              ) : pickerRows.length === 0 ? (
                <div className="p-6 text-center text-sm text-[var(--color-text-muted)]">لا توجد بنود قابلة للإرجاع.</div>
              ) : (
                <table className="w-full text-right text-xs">
                  <thead className="text-[var(--color-text-muted)]">
                    <tr className="border-b border-[var(--color-border)]">
                      <th className="p-2 w-8"></th>
                      <th className="p-2">المنتج</th>
                      <th className="p-2 text-center">مفوتر</th>
                      <th className="p-2 text-center">مستلم</th>
                      <th className="p-2 text-center">مرتجع سابقاً</th>
                      <th className="p-2 text-center">غير مستلم مفتوح</th>
                      <th className="p-2 text-center">قابل للإرجاع</th>
                      <th className="p-2 text-center w-24">كمية الإرجاع</th>
                    </tr>
                  </thead>
                  <tbody>
                    {pickerRows.map((r, i) => {
                      const returnable = Number(r.returnable) || 0;
                      const exhausted = returnable <= 0;
                      const split = splitReturnQuantity({
                        quantity: r.return_qty,
                        U: r.U,
                        returnable: r.returnable,
                        returnMode: r.return_mode,
                      });
                      return (
                        <tr key={r.return_of_item} className={`border-b border-[var(--color-border)] ${exhausted ? "opacity-50" : ""}`}>
                          <td className="p-2 text-center">
                            <input
                              type="checkbox"
                              checked={r.selected}
                              disabled={exhausted}
                              onChange={(e) => setPickerField(i, { selected: e.target.checked })}
                            />
                          </td>
                          <td className="p-2 font-medium text-[var(--color-text)]">{r.name}</td>
                          <td className="p-2 text-center">{formatQuantity(r.Q)}</td>
                          <td className="p-2 text-center">{formatQuantity(r.R)}</td>
                          <td className="p-2 text-center">{formatQuantity(r.C)}</td>
                          <td className="p-2 text-center">{formatQuantity(r.U)}</td>
                          <td className="p-2 text-center font-bold">{formatQuantity(r.returnable)}</td>
                          <td className="p-2 text-center">
                            <input
                              type="number"
                              className="ktra-input"
                              style={{ width: "80px", textAlign: "center" }}
                              min={0}
                              max={returnable}
                              value={r.return_qty}
                              disabled={exhausted || !r.selected}
                              onChange={(e) => {
                                const v = Math.max(0, Math.min(Number(e.target.value) || 0, returnable));
                                setPickerField(i, { return_qty: String(v) });
                              }}
                            />
                            {r.selected && split.quantity > 0 && (
                              r.return_mode === "legacy_combined" ? (
                                <div className="mt-0.5 text-[10px] leading-tight text-[var(--color-text-muted)]">
                                  المسار القديم: تخرج الكمية كلها من المخزن عند الترحيل
                                </div>
                              ) : (
                                <div className="mt-0.5 text-[10px] leading-tight text-[var(--color-text-muted)]">
                                  منها {formatQuantity(split.notReceived)} غير مستلم · {formatQuantity(split.received)} مستلم
                                </div>
                              )
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </div>
            <div className="flex justify-end gap-2 px-4 py-3 border-t border-[var(--color-border)]">
              <button type="button" className="ktra-btn" onClick={() => setPickerOpen(false)}>إلغاء</button>
              <button type="button" className="ktra-btn ktra-btn-primary" onClick={confirmPicker}>
                إضافة البنود المختارة
              </button>
            </div>
          </div>
        </div>
      )}

      {freeMode && serialLineIdx != null && (() => {
        const idx = lines.findIndex((l) => l._idx === serialLineIdx);
        const line = idx >= 0 ? lines[idx] : null;
        if (!line || !line.product_id) return null;
        const productId = Number(line.product_id);
        if (!Number.isFinite(productId) || productId <= 0) return null;
        return (
          <SerialEntryModal
            mode="pick"
            productId={productId}
            productName={line.product_name || productLabel(productForLine(line))}
            quantity={Number(line.quantity) || 0}
            value={line.serials ?? []}
            required
            title="اختيار الوحدات المرتجعة للمورد"
            onClose={() => setSerialLineIdx(null)}
            onSave={(serials) => {
              updateLine(idx, { serials });
              setSerialLineIdx(null);
            }}
          />
        );
      })()}
    </div>
  );
};
