/**
 * PRET-M6e2 — قائمة مرتجعات الإرسالية وعرض المرتجع بأفعاله.
 *
 * القائمة مصفوفة خام من `logistics/goods-returns/` مع فلتر الحالة الخادميّ
 * وبحث محلي، والنقر المزدوج أو الرقم يفتح العرض `/goods-returns/<id>`.
 * العرض يجلب المستند ويعرض رأساً وجدول أسطر، وأفعاله (ترحيل/حذف مسودة/إلغاء/
 * مشاركة) تظهر من `utils/viewPermissions.ts` (`goodsReturnActions`) وحده.
 * رابط المشاركة يستعمل `ShareDocumentModal` مباشرةً كي يمرّر تحذير المسودّة.
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import {
  ArrowRight,
  Loader2,
  PackageCheck,
  Share2,
  Trash2,
  Undo2,
} from "lucide-react";
import {
  goodsReturnsApi,
  type GoodsReturnDto,
  type GoodsReturnListDto,
  type GoodsReturnStatus,
} from "../../../services/goodsReturnsApi";
import {
  CommercialDocumentsList,
  type CommercialListColumn,
  type CommercialListOption,
} from "../../shared/CommercialDocumentsList";
import { ShareDocumentModal } from "../../shared/ShareDocumentModal";
import { usePermissions } from "../../../contexts/PermissionsContext";
import { useToast } from "../../../contexts/ToastContext";
import { useConfirm } from "../../../contexts/ConfirmContext";
import { formatNumber, formatQuantity } from "../../../utils/formatNumber";
import { formatDateLocalized } from "../../../utils/formatDate";
import { goodsReturnActions } from "../../../utils/viewPermissions";
import { humanizeThrown } from "../../../utils/drfError";

const STATUS_LABEL: Record<GoodsReturnStatus, string> = {
  draft: "مسودة",
  posted: "مرحّل",
  void: "ملغى",
};

const STATUS_OPTIONS: CommercialListOption[] = [
  { value: "", label: "الكل" },
  { value: "draft", label: "مسودة" },
  { value: "posted", label: "مرحّل" },
  { value: "void", label: "ملغى" },
];

const statusBadgeClass = (status: GoodsReturnStatus): string => {
  const base =
    "inline-flex items-center rounded px-1.5 py-0.5 text-[10px] font-bold";
  if (status === "posted") {
    return `${base} border border-emerald-200 bg-emerald-50 text-emerald-800 dark:border-emerald-900 dark:bg-emerald-950/40 dark:text-emerald-300`;
  }
  if (status === "void") {
    return `${base} border border-slate-200 bg-slate-100 text-slate-600 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-300`;
  }
  return `${base} border border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-300`;
};

export const GoodsReturnsPage: React.FC = () => {
  const navigate = useNavigate();
  const location = useLocation();
  const toast = useToast();
  const confirm = useConfirm();
  const { can } = usePermissions();

  const viewId = useMemo(() => {
    const match = location.pathname.match(/^\/goods-returns\/(\d+)\/?$/);
    return match ? Number(match[1]) : null;
  }, [location.pathname]);

  // ── القائمة ──
  const [rows, setRows] = useState<GoodsReturnListDto[]>([]);
  const [loading, setLoading] = useState(false);
  const [listError, setListError] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState<"" | GoodsReturnStatus>("");
  const [search, setSearch] = useState("");

  const loadList = useCallback(async () => {
    setLoading(true);
    setListError(null);
    try {
      const data = await goodsReturnsApi.list(
        statusFilter ? { status: statusFilter } : undefined,
      );
      setRows(data || []);
    } catch (e) {
      setListError(
        humanizeThrown(e, "فشل تحميل مرتجعات الإرسالية"),
      );
    } finally {
      setLoading(false);
    }
  }, [statusFilter]);

  useEffect(() => {
    if (viewId == null) void loadList();
  }, [loadList, viewId]);

  const filteredRows = useMemo(() => {
    const term = search.trim().toLowerCase();
    if (!term) return rows;
    return rows.filter((r) =>
      [r.return_number, r.receipt_number, r.invoice_number, r.partner_name].some(
        (value) => (value || "").toLowerCase().includes(term),
      ),
    );
  }, [rows, search]);

  // ── العرض ──
  const [doc, setDoc] = useState<GoodsReturnDto | null>(null);
  const [viewLoading, setViewLoading] = useState(false);
  const [viewError, setViewError] = useState<string | null>(null);
  const [busyKind, setBusyKind] = useState<"post" | "delete" | "void" | null>(
    null,
  );
  const busyRef = useRef(false);
  const [shareOpen, setShareOpen] = useState(false);

  useEffect(() => {
    if (viewId == null) {
      setDoc(null);
      setViewError(null);
      setViewLoading(false);
      setShareOpen(false);
      return;
    }
    let cancelled = false;
    setDoc(null);
    setViewError(null);
    setViewLoading(true);
    setShareOpen(false);
    void (async () => {
      try {
        const data = await goodsReturnsApi.get(viewId);
        if (!cancelled) setDoc(data);
      } catch (e) {
        if (!cancelled) {
          setViewError(humanizeThrown(e, "تعذّر تحميل مرتجع الإرسالية"));
        }
      } finally {
        if (!cancelled) setViewLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [viewId]);

  const busy = busyKind !== null;

  const handlePost = async () => {
    if (!doc || busyRef.current) return;
    busyRef.current = true;
    setBusyKind("post");
    try {
      const updated = await goodsReturnsApi.post(doc.id);
      setDoc(updated);
      toast(`تم ترحيل مرتجع الإرسالية ${updated.return_number}`, "success");
    } catch (e) {
      toast(humanizeThrown(e, "تعذّر ترحيل مرتجع الإرسالية"), "error");
    } finally {
      busyRef.current = false;
      setBusyKind(null);
    }
  };

  const handleDelete = async () => {
    if (!doc || busyRef.current) return;
    busyRef.current = true;
    try {
      const ok = await confirm({
        title: "حذف مسودة مرتجع الإرسالية",
        message: `سيُحذف مرتجع الإرسالية ${doc.return_number} نهائياً. متابعة؟`,
      });
      if (!ok) return;
      setBusyKind("delete");
      await goodsReturnsApi.deleteDraft(doc.id);
      toast(`حُذف مرتجع الإرسالية ${doc.return_number}`, "success");
      navigate("/goods-returns");
    } catch (e) {
      toast(humanizeThrown(e, "تعذّر حذف مرتجع الإرسالية"), "error");
    } finally {
      busyRef.current = false;
      setBusyKind(null);
    }
  };

  const handleVoid = async () => {
    if (!doc || busyRef.current) return;
    busyRef.current = true;
    try {
      const ok = await confirm({
        title: "إلغاء مرتجع الإرسالية",
        message: `سيُلغى مرتجع الإرسالية ${doc.return_number} وتعود كمياته إلى المخزن وتُعكس حركاته وقيده. متابعة؟`,
        confirmText: "إلغاء المرتجع",
        danger: true,
      });
      if (!ok) return;
      setBusyKind("void");
      const updated = await goodsReturnsApi.voidReturn(doc.id);
      setDoc(updated);
      toast(`أُلغي مرتجع الإرسالية ${updated.return_number}`, "success");
    } catch (e) {
      toast(humanizeThrown(e, "تعذّر إلغاء مرتجع الإرسالية"), "error");
    } finally {
      busyRef.current = false;
      setBusyKind(null);
    }
  };

  if (viewId != null) {
    if (viewError) {
      return (
        <div dir="rtl" className="p-3">
          <div className="ktra-banner ktra-banner--err mb-3" role="alert">
            {viewError}
          </div>
          <button
            type="button"
            className="ktra-toolbtn"
            onClick={() => navigate("/goods-returns")}
          >
            <ArrowRight className="h-4 w-4" /> رجوع
          </button>
        </div>
      );
    }
    if (viewLoading || !doc) {
      return (
        <div dir="rtl" className="p-3">
          <div className="flex items-center justify-center gap-2 py-10 text-[var(--ktra-ink-soft)]">
            <Loader2 className="h-5 w-5 animate-spin" />
            <span>جارٍ التحميل…</span>
          </div>
        </div>
      );
    }

    const actions = goodsReturnActions(
      { status: doc.status, autoCreatedBy: doc.auto_created_by },
      can,
    );
    const lines = doc.lines || [];

    return (
      <div dir="rtl" className="p-3">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <h2 className="font-bold text-[var(--ktra-ink)]">
              مرتجع إرسالية <span>{doc.return_number}</span>
            </h2>
            <span
              data-testid="goods-return-status"
              className={statusBadgeClass(doc.status)}
            >
              {STATUS_LABEL[doc.status] ?? doc.status}
            </span>
          </div>
          <div className="flex flex-wrap gap-2">
            {actions.canPost && (
              <button
                type="button"
                className="ktra-toolbtn"
                onClick={() => void handlePost()}
                disabled={busy}
              >
                {busyKind === "post" ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <PackageCheck className="h-4 w-4" />
                )}{" "}
                ترحيل
              </button>
            )}
            {actions.canDelete && (
              <button
                type="button"
                className="ktra-toolbtn ktra-toolbtn--danger"
                onClick={() => void handleDelete()}
                disabled={busy}
              >
                {busyKind === "delete" ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Trash2 className="h-4 w-4" />
                )}{" "}
                حذف المسودة
              </button>
            )}
            {actions.canVoid && (
              <button
                type="button"
                className="ktra-toolbtn ktra-toolbtn--danger"
                onClick={() => void handleVoid()}
                disabled={busy}
              >
                {busyKind === "void" ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Undo2 className="h-4 w-4" />
                )}{" "}
                إلغاء المرتجع
              </button>
            )}
            {actions.canShare && (
              <button
                type="button"
                className="ktra-toolbtn"
                onClick={() => setShareOpen(true)}
                disabled={busy}
              >
                <Share2 className="h-4 w-4" /> مشاركة
              </button>
            )}
            <button
              type="button"
              className="ktra-toolbtn"
              onClick={() => navigate("/goods-returns")}
              disabled={busy}
            >
              <ArrowRight className="h-4 w-4" /> رجوع
            </button>
          </div>
        </div>

        <div className="mb-3 flex flex-wrap gap-4 text-sm text-[var(--ktra-ink-soft)]">
          <span>التاريخ: {formatDateLocalized(doc.return_date) || "—"}</span>
          <span>الإرسالية: {doc.receipt_number || "—"}</span>
          <span>الفاتورة: {doc.invoice_number || "—"}</span>
          <span>المورد: {doc.partner_name || "—"}</span>
          {doc.auto_created_by != null && (
            <span className="font-semibold text-amber-700 dark:text-amber-400">
              آلي — يُدار من مستنده الأصلي
            </span>
          )}
          {doc.notes && <span>ملاحظات: {doc.notes}</span>}
        </div>

        <table className="ktra-grid">
          <thead>
            <tr>
              <th>المنتج</th>
              <th>المستودع</th>
              <th>الكمية</th>
              <th>الأرقام التسلسلية</th>
            </tr>
          </thead>
          <tbody>
            {lines.map((l) => (
              <tr key={l.id}>
                <td>{l.product_name || l.item_name || "—"}</td>
                <td>{l.warehouse_name || "—"}</td>
                <td className="ktra-num">{formatQuantity(l.quantity)}</td>
                <td>
                  {(l.serials || []).length
                    ? (l.serials || []).join("، ")
                    : "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>

        {actions.canShare && shareOpen && (
          <ShareDocumentModal
            open
            onClose={() => setShareOpen(false)}
            docType="goods_return"
            docId={doc.id}
            docLabel={`مرتجع إرسالية ${doc.return_number}`}
            partyName={doc.partner_name || undefined}
            warnDraftWillBeSent={doc.status === "draft"}
          />
        )}
      </div>
    );
  }

  const canCreate = can("purchase.goods_return.create");
  const columns: CommercialListColumn<GoodsReturnListDto>[] = [
    {
      key: "return_number",
      header: "رقم المستند",
      width: "130px",
      render: (r) => (
        <div className="flex items-center gap-1">
          <button
            type="button"
            className="font-mono text-xs text-[var(--ktra-accent)] hover:underline"
            onClick={(e) => {
              e.stopPropagation();
              navigate(`/goods-returns/${r.id}`);
            }}
          >
            {r.return_number}
          </button>
          {r.auto_created_by != null && (
            <span className="rounded bg-slate-100 px-1 py-0.5 text-[10px] font-bold text-slate-600 dark:bg-slate-800 dark:text-slate-300">
              آلي
            </span>
          )}
        </div>
      ),
    },
    {
      key: "return_date",
      header: "التاريخ",
      width: "110px",
      align: "center",
      render: (r) => (
        <span className="text-xs">
          {formatDateLocalized(r.return_date) || "—"}
        </span>
      ),
    },
    {
      key: "status",
      header: "الحالة",
      width: "90px",
      align: "center",
      render: (r) => (
        <span className={statusBadgeClass(r.status)}>
          {STATUS_LABEL[r.status] ?? r.status}
        </span>
      ),
    },
    {
      key: "receipt_number",
      header: "الإرسالية",
      width: "120px",
      render: (r) => (
        <span className="font-mono text-xs">{r.receipt_number || "—"}</span>
      ),
    },
    {
      key: "invoice_number",
      header: "الفاتورة",
      width: "120px",
      render: (r) => (
        <span className="font-mono text-xs">{r.invoice_number || "—"}</span>
      ),
    },
    { key: "partner_name", header: "المورد" },
    {
      key: "lines_count",
      header: "عدد البنود",
      width: "80px",
      align: "center",
      numeric: true,
      render: (r) => (
        <span className="ktra-num font-mono text-xs">
          {formatNumber(r.lines_count, { maxDecimals: 0 })}
        </span>
      ),
    },
    {
      key: "total_quantity",
      header: "الكمية",
      width: "90px",
      align: "left",
      numeric: true,
      render: (r) => (
        <span className="ktra-num font-mono text-xs">
          {formatQuantity(r.total_quantity)}
        </span>
      ),
    },
  ];

  return (
    <CommercialDocumentsList<GoodsReturnListDto>
      title="مرتجعات الإرسالية"
      rows={filteredRows}
      columns={columns}
      getRowKey={(r) => r.id}
      loading={loading}
      error={listError}
      emptyHint="لا توجد مرتجعات إرسالية — يُنشأ المرتجع من شاشة الإرسالية."
      countLabel={`العدد ${filteredRows.length}`}
      searchValue={search}
      searchPlaceholder="بحث برقم المستند / الإرسالية / الفاتورة / المورد…"
      onSearchChange={setSearch}
      statusValue={statusFilter}
      statusOptions={STATUS_OPTIONS}
      onStatusChange={(value) =>
        setStatusFilter(value as "" | GoodsReturnStatus)
      }
      onNew={canCreate ? () => navigate("/purchase-receipts") : undefined}
      onReload={() => void loadList()}
      newLabel="مرتجع من إرسالية"
      onRowDoubleClick={(r) => navigate(`/goods-returns/${r.id}`)}
    />
  );
};

export default GoodsReturnsPage;
