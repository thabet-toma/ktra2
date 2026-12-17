/**
 * PRET-M6g2 — شريط «للمورد رصيد مرتجعات مفتوح» على فاتورة الشراء (نمط Xero).
 *
 * يجلب `partners/{id}/surplus/` ويعرض رصيد مرتجعات الفاتورة المفتوح بعملة
 * الفاتورة وحدها؛ معلوماتيٌّ على المسودة، وزرّ «خصّص على هذه الفاتورة» على
 * المرحّلة وحدها لأنه يفتح التخصيص اليدوي داخل الشريط. النجاح يُظهر toast
 * ثم يعيد جلب الفائض وينتظر `onChanged`، وفشل الفعل يعرض نصّ الخادم حرفياً
 * في toast بلا تغيير الحالة (نمط لوحة التسوية).
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { Info } from "lucide-react";
import { apiGetObject, apiPostObject } from "@/services/restApi";
import { usePermissions } from "@/contexts/PermissionsContext";
import { useToast } from "@/contexts/ToastContext";
import { humanizeThrown } from "@/utils/drfError";
import { formatMoney, formatNumber } from "@/utils/formatNumber";
import { formatDateLocalized } from "@/utils/formatDate";
import {
  allocationAmountError,
  cents,
  fillReturnAllocations,
  openReturnCredits,
} from "@/utils/purchaseReturnSettlement";
import type { SurplusRow } from "@/utils/partySurplus";

interface PurchaseReturnCreditBannerProps {
  partnerId: number;
  invoiceId: number | null;
  currencyCode: string;
  isPosted: boolean;
  invoiceRemaining: number;
  fxSupported: boolean;
  onChanged: () => void | Promise<void>;
}

export const PurchaseReturnCreditBanner: React.FC<
  PurchaseReturnCreditBannerProps
> = ({
  partnerId,
  invoiceId,
  currencyCode,
  isPosted,
  invoiceRemaining,
  fxSupported,
  onChanged,
}) => {
  const { can } = usePermissions();
  const toast = useToast();
  const canAllocate = can("purchase.payment.create");

  const [rows, setRows] = useState<SurplusRow[]>([]);
  const [amounts, setAmounts] = useState<Record<number, string>>({});
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const actionRef = useRef(false);
  const requestSeq = useRef(0);

  const load = useCallback(async () => {
    if (partnerId <= 0) {
      requestSeq.current += 1;
      setRows([]);
      return;
    }
    const seq = ++requestSeq.current;
    try {
      const data = await apiGetObject<{ rows?: SurplusRow[] }>(
        `partners/${partnerId}/surplus/`,
      );
      if (seq !== requestSeq.current) return;
      setRows(Array.isArray(data?.rows) ? data.rows : []);
    } catch {
      if (seq !== requestSeq.current) return;
      setRows([]);
    }
  }, [partnerId]);

  useEffect(() => {
    setOpen(false);
    setAmounts({});
    void load();
    return () => {
      requestSeq.current += 1;
    };
  }, [load]);

  const credits = openReturnCredits(rows, currencyCode);
  const defaults = fillReturnAllocations(credits.rows, invoiceRemaining);
  const showAllocateButton =
    isPosted && invoiceRemaining > 0 && fxSupported && canAllocate;

  const handleAllocate = async (row: SurplusRow) => {
    if (actionRef.current || busy || invoiceId == null) return;
    const rawAmount = (amounts[row.id] ?? defaults[row.id] ?? "0.00").trim();
    if (allocationAmountError(rawAmount, row.unallocated, invoiceRemaining) !== null) return;
    const amount = (cents(rawAmount) / 100).toFixed(2);
    actionRef.current = true;
    setBusy(true);
    try {
      await apiPostObject(`logistics/purchase-invoices/${row.id}/allocate-return/`, {
        invoice_id: invoiceId,
        amount,
      });
      toast(`خُصِّص ${formatMoney(amount)} من ${row.label} على هذه الفاتورة.`, "success");
      setAmounts({});
      await load();
      try {
        await onChanged();
      } catch {
        /* إعادة التحميل تعرض خطأها */
      }
    } catch (e) {
      toast(humanizeThrown(e, "تعذّر تخصيص المرتجع"), "error");
    } finally {
      actionRef.current = false;
      setBusy(false);
    }
  };

  if (credits.total <= 0) return null;

  return (
    <section
      dir="rtl"
      data-testid="purchase-return-credit-banner"
      className="mb-2 rounded-md border border-[var(--ktra-accent-bd,#7fa8c9)] bg-[var(--ktra-accent-bg,#eaf1fb)] px-3 py-2 text-xs text-[var(--ktra-ink)]"
    >
      <div className="flex flex-wrap items-center gap-2">
        <Info
          className="h-4 w-4 shrink-0 text-[var(--ktra-accent,#2563eb)]"
          aria-hidden="true"
        />
        <span>
          للمورد رصيد مرتجعات مفتوح:{" "}
          <strong className="ktra-num">{formatMoney(credits.total)}</strong>{" "}
          ({formatNumber(credits.rows.length)} مرتجع)
        </span>
        {!isPosted && (
          <span className="text-[var(--ktra-ink-soft)]">
            يمكن تخصيصه على هذه الفاتورة بعد ترحيلها.
          </span>
        )}
        {isPosted && invoiceRemaining <= 0 && (
          <span className="text-[var(--ktra-ink-soft)]">الفاتورة مسدَّدة بالكامل.</span>
        )}
        {isPosted && invoiceRemaining > 0 && !fxSupported && (
          <span className="text-[var(--ktra-ink-soft)]">
            التخصيص على فاتورةٍ بعملة أجنبية غير مدعوم بعد.
          </span>
        )}
        {showAllocateButton && (
          <button
            type="button"
            data-testid="return-credit-allocate-toggle"
            className="ktra-toolbtn text-[11px]"
            disabled={busy}
            onClick={() => setOpen((prev) => !prev)}
          >
            خصّص على هذه الفاتورة
          </button>
        )}
      </div>

      {showAllocateButton && open && (
        <div className="mt-2 space-y-1 border-t border-[var(--ktra-accent-bd,#7fa8c9)] pt-2">
          {credits.rows.map((row) => {
            const value = amounts[row.id] ?? defaults[row.id] ?? "0.00";
            const error = allocationAmountError(value, row.unallocated, invoiceRemaining);
            return (
              <div
                key={row.id}
                data-testid={`return-credit-row-${row.id}`}
                className="flex flex-wrap items-start gap-2"
              >
                <span className="pt-1 font-semibold">{row.label}</span>
                {row.date && (
                  <span className="pt-1 text-[var(--ktra-ink-soft)]">
                    {formatDateLocalized(row.date)}
                  </span>
                )}
                <span className="ktra-num pt-1 text-[var(--ktra-ink-soft)]">
                  {formatMoney(row.unallocated)}
                </span>
                <div>
                  <input
                    type="number"
                    min="0"
                    step="0.01"
                    aria-label={`مبلغ التخصيص من ${row.label}`}
                    data-testid={`return-credit-amount-${row.id}`}
                    className="ktra-input ktra-num w-28"
                    value={value}
                    disabled={busy}
                    onChange={(e) =>
                      setAmounts((prev) => ({ ...prev, [row.id]: e.target.value }))
                    }
                  />
                  {error && (
                    <div
                      role="alert"
                      className="mt-1 text-[10px] text-[var(--ktra-danger,#b91c1c)]"
                    >
                      {error}
                    </div>
                  )}
                </div>
                <button
                  type="button"
                  className="ktra-toolbtn text-[11px]"
                  disabled={busy || error !== null}
                  onClick={() => void handleAllocate(row)}
                >
                  خصّص
                </button>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
};
