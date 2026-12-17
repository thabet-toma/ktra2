/**
 * PRET-M6e1 — نافذة «مرتجع إرسالية» من شاشة عرض الإرسالية.
 *
 * تأخذ الإرسالية المعروضة ولا تجلبها ثانية، وتجلب المستودعات النشطة وحدها.
 * سطر لكل بند `returnable_quantity > 0` فقط، بكمية افتراضية = القابل للإرجاع
 * ومستودع افتراضي = مستودع السطر إن كان نشطاً وإلا `is_default` وإلا الأول.
 * «حفظ وترحيل» يظهر بصلاحية `purchase.goods_return.post`، و«حفظ كمسودة» دائماً.
 * خطأ الخادم يُعرض حرفياً في شريط الخطأ والنافذة تبقى مفتوحة بقيمها.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { Loader2, PackageCheck, Save, Undo2, X } from "lucide-react";
import { inventoryApi } from "../../../services/inventoryApi";
import type { GoodsReceiptDto } from "../../../services/goodsReceiptsApi";
import { goodsReturnsApi } from "../../../services/goodsReturnsApi";
import { humanizeThrown } from "../../../utils/drfError";
import { todayIso } from "../../../utils/formatDate";
import { formatQuantity } from "../../../utils/formatNumber";
import {
  buildGoodsReturnPayload,
  buildGoodsReturnRows,
  validateGoodsReturnRows,
  type GoodsReturnDraftRow,
} from "../../../utils/goodsReturnDraft";
import { usePermissions } from "../../../contexts/PermissionsContext";
import { useToast } from "../../../contexts/ToastContext";
import { useDialogFocusTrap } from "../../../hooks/useDialogFocusTrap";
import { KitDateInput } from "../../kit";

interface WarehouseDto {
  id: number;
  name: string;
  is_default?: boolean;
  is_active?: boolean;
}

interface Props {
  /** الإرسالية المعروضة كما هي — لا جلب ثانٍ لها. */
  receipt: GoodsReceiptDto;
  onClose: () => void;
  /** بعد نجاح الإنشاء: يُغلق الأب النافذة ويعيد تحميل الإرسالية المعروضة. */
  onSaved: () => void;
}

export const GoodsReturnModal: React.FC<Props> = ({
  receipt,
  onClose,
  onSaved,
}) => {
  const toast = useToast();
  const { can } = usePermissions();
  const canPost = can("purchase.goods_return.post");

  const [warehouses, setWarehouses] = useState<WarehouseDto[]>([]);
  const [rows, setRows] = useState<GoodsReturnDraftRow[]>([]);
  const [date, setDate] = useState(() => todayIso());
  const [notes, setNotes] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState<"post" | "draft" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const savingRef = useRef(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    setLoadError(null);
    try {
      const whs = ((await inventoryApi.getWarehouses({
        active_only: "true",
      })) || []) as WarehouseDto[];
      setWarehouses(whs);
      setRows(buildGoodsReturnRows(receipt.lines || [], whs));
    } catch (e) {
      setWarehouses([]);
      setRows([]);
      setLoadError(humanizeThrown(e, "تعذّر تحميل المستودعات"));
    } finally {
      setLoading(false);
    }
  }, [receipt.lines]);

  useEffect(() => {
    void load();
  }, [load]);

  const updateRow = (idx: number, patch: Partial<GoodsReturnDraftRow>) =>
    setRows((rs) => rs.map((r, i) => (i === idx ? { ...r, ...patch } : r)));

  const noWarehouses = !loading && !loadError && warehouses.length === 0;
  const busy = saving !== null;
  const { ref: dialogRef, onKeyDown } = useDialogFocusTrap<HTMLDivElement>({
    onEscape: onClose,
    busy,
  });

  const submit = async (post: boolean) => {
    if (savingRef.current) return;
    const validationError = validateGoodsReturnRows(rows, date);
    if (validationError) {
      setError(validationError);
      return;
    }
    savingRef.current = true;
    setSaving(post ? "post" : "draft");
    setError(null);
    try {
      const payload = buildGoodsReturnPayload({
        receipt: receipt.id,
        returnDate: date,
        notes,
        post,
        rows,
      });
      const saved = await goodsReturnsApi.create(payload);
      toast(
        post
          ? `تم ترحيل مرتجع الإرسالية ${saved.return_number}`
          : `حُفظ مرتجع الإرسالية ${saved.return_number} كمسودة`,
        "success",
      );
      onSaved();
    } catch (e) {
      setError(humanizeThrown(e, "تعذّر حفظ مرتجع الإرسالية"));
    } finally {
      savingRef.current = false;
      setSaving(null);
    }
  };

  return (
    <div
      ref={dialogRef}
      dir="rtl"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-3 sm:p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="goods-return-modal-title"
      tabIndex={-1}
      onKeyDown={onKeyDown}
    >
      <div className="w-full max-w-3xl max-h-[90vh] overflow-y-auto rounded-2xl ktra-bg-field dark:ktra-bg-panel shadow-xl border ktra-border-soft">
        <div className="flex items-center justify-between px-4 sm:px-6 py-4 border-b ktra-border-soft sticky top-0 ktra-bg-field dark:ktra-bg-panel">
          <div className="flex items-center gap-2.5">
            <div className="p-2 bg-[var(--color-primary)] text-white rounded-xl">
              <Undo2 className="w-5 h-5" />
            </div>
            <div>
              <h3
                id="goods-return-modal-title"
                className="text-base sm:text-lg font-bold ktra-text-ink dark:text-white"
              >
                مرتجع إرسالية
              </h3>
              <p className="text-xs ktra-text-soft">
                إرسالية {receipt.receipt_number}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={busy}
            className="p-2 ktra-text-soft hover:ktra-bg-panel rounded-lg disabled:opacity-50"
            aria-label="إغلاق"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        <div className="p-4 sm:p-6 space-y-4">
          {error && (
            <div className="p-3 rounded-lg ktra-bg-panel ktra-text-state text-sm border ktra-border-soft">
              {error}
            </div>
          )}
          {loadError && (
            <div className="p-3 rounded-lg ktra-bg-panel ktra-text-state text-sm border ktra-border-soft flex items-center justify-between gap-3">
              <span>{loadError}</span>
              <button
                type="button"
                onClick={() => void load()}
                disabled={loading}
                className="px-3 py-1.5 border ktra-border-soft rounded-lg ktra-text-ink dark:ktra-text-soft text-xs font-medium disabled:opacity-50"
              >
                إعادة المحاولة
              </button>
            </div>
          )}
          {noWarehouses && (
            <div className="p-3 rounded-lg ktra-bg-panel ktra-text-ink text-sm border ktra-border-soft">
              لا توجد مستودعات نشطة. أنشئ مستودعاً من صفحة إدارة المستودعات أولاً.
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <label className="block text-xs ktra-text-soft">
              <span className="block mb-1">التاريخ</span>
              <KitDateInput
                value={date}
                onChange={setDate}
                disabled={busy}
              />
            </label>
            <label className="block text-xs ktra-text-soft">
              <span className="block mb-1">ملاحظات</span>
              <input
                type="text"
                value={notes}
                maxLength={500}
                disabled={busy}
                onChange={(e) => setNotes(e.target.value)}
                placeholder="ملاحظة اختيارية…"
                className="w-full h-9 px-2 border ktra-border-soft rounded ktra-bg-field dark:ktra-bg-panel text-sm disabled:opacity-50"
              />
            </label>
          </div>

          {loading ? (
            <div className="flex items-center gap-2 justify-center py-10 ktra-text-soft">
              <Loader2 className="w-5 h-5 animate-spin" />
              <span>جارٍ التحميل…</span>
            </div>
          ) : loadError ? null : rows.length === 0 ? (
            <div className="py-10 text-center ktra-text-soft text-sm">
              لا توجد بنود في هذه الإرسالية قابلة للإرجاع.
            </div>
          ) : (
            <div className="overflow-x-auto rounded-lg border ktra-border-soft">
              <table className="w-full text-sm min-w-[640px]">
                <thead className="ktra-bg-panel ktra-text-soft text-xs">
                  <tr>
                    <th className="px-2 py-2 text-center font-medium w-10">
                      <span className="sr-only">تحديد</span>
                    </th>
                    <th className="px-3 py-2 text-right font-medium">المنتج</th>
                    <th className="px-2 py-2 text-center font-medium">المستلَم</th>
                    <th className="px-2 py-2 text-center font-medium">المرتجع سابقاً</th>
                    <th className="px-2 py-2 text-center font-medium">القابل للإرجاع</th>
                    <th className="px-2 py-2 text-center font-medium w-24">الكمية</th>
                    <th className="px-3 py-2 text-right font-medium">المستودع</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r, idx) => (
                    <tr key={r.receipt_line} className="border-t ktra-border-soft">
                      <td className="px-2 py-2 text-center">
                        <input
                          type="checkbox"
                          checked={r.selected}
                          disabled={busy}
                          onChange={(e) =>
                            updateRow(idx, { selected: e.target.checked })
                          }
                          aria-label={`إرجاع ${r.product_name}`}
                        />
                      </td>
                      <td className="px-3 py-2 ktra-text-ink dark:ktra-text-soft">
                        {r.product_name}
                      </td>
                      <td className="px-2 py-2 text-center font-mono">
                        {formatQuantity(r.received)}
                      </td>
                      <td className="px-2 py-2 text-center font-mono">
                        {formatQuantity(r.returned)}
                      </td>
                      <td className="px-2 py-2 text-center font-mono">
                        {formatQuantity(r.returnable)}
                      </td>
                      <td className="px-2 py-2">
                        <input
                          type="number"
                          min={0}
                          max={r.returnable}
                          step="0.0001"
                          value={r.quantity}
                          disabled={!r.selected || busy}
                          onChange={(e) =>
                            updateRow(idx, { quantity: e.target.value })
                          }
                          className="w-20 h-9 px-2 border ktra-border-soft rounded ktra-bg-field dark:ktra-bg-panel text-right disabled:opacity-50"
                        />
                      </td>
                      <td className="px-3 py-2">
                        <select
                          value={r.warehouse_id ?? ""}
                          disabled={!r.selected || busy}
                          onChange={(e) =>
                            updateRow(idx, {
                              warehouse_id: e.target.value
                                ? Number(e.target.value)
                                : null,
                            })
                          }
                          className="w-full h-9 px-2 border ktra-border-soft rounded ktra-bg-field dark:ktra-bg-panel disabled:opacity-50"
                        >
                          {warehouses.map((w) => (
                            <option key={w.id} value={w.id}>
                              {w.name}
                            </option>
                          ))}
                        </select>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          <div className="flex items-center justify-end gap-3 pt-2 border-t ktra-border-soft">
            <button
              type="button"
              onClick={onClose}
              disabled={busy}
              className="px-4 py-2 ktra-text-ink dark:ktra-text-soft ktra-bg-panel rounded-lg"
            >
              إلغاء
            </button>
            <button
              type="button"
              onClick={() => void submit(false)}
              disabled={loading || busy || noWarehouses || !!loadError}
              className="flex items-center gap-2 px-4 py-2 border ktra-border-soft ktra-text-ink dark:ktra-text-soft rounded-lg font-medium disabled:opacity-50 disabled:cursor-not-allowed"
            >
              {saving === "draft" ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <Save className="w-4 h-4" />
              )}
              حفظ كمسودة
            </button>
            {canPost && (
              <button
                type="button"
                onClick={() => void submit(true)}
                disabled={loading || busy || noWarehouses || !!loadError}
                className="flex items-center gap-2 px-5 py-2 bg-[var(--color-primary)] hover:bg-[var(--color-primary-hover)] disabled:opacity-50 disabled:cursor-not-allowed text-white rounded-lg font-medium"
              >
                {saving === "post" ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <PackageCheck className="w-4 h-4" />
                )}
                حفظ وترحيل
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};

export default GoodsReturnModal;
