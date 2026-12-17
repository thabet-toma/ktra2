/**
 * PRET-M6f — لوحة تسوية مرتجع الفاتورة (`return_mode='invoice'` المرحّل).
 *
 * تقرأ `return-allocation-targets/` وتعرض أرقام التسوية وحالتها، والتخصيصات
 * القائمة مع «فكّ»، وفواتير المورد المفتوحة للتخصيص مع «خصّص»، وزرّ «استرداد»
 * الذي يفتح سند القبض القائم (`NewPaymentModal`) مختاراً هذا المرتجع مصدراً.
 * الأفعال تُستبدل بحالة الردّ كاملاً؛ وفشل الفعل يعرض نصّ الخادم حرفياً في toast
 * ولا يغيّر الحالة (نمط شاشة الفاتورة).
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { Loader2, RefreshCw } from "lucide-react";
import { apiGetObject, apiPostObject } from "@/services/restApi";
import { usePermissions } from "@/contexts/PermissionsContext";
import { useConfirm } from "@/contexts/ConfirmContext";
import { useToast } from "@/contexts/ToastContext";
import { humanizeThrown } from "@/utils/drfError";
import { formatMoney } from "@/utils/formatNumber";
import { formatDateLocalized } from "@/utils/formatDate";
import {
  allocationAmountError,
  cents,
  defaultAllocationAmount,
  settlementStatusLabel,
  settlementStatusTone,
  type SettlementStatus,
  type SettlementStatusTone,
} from "@/utils/purchaseReturnSettlement";
import { NewPaymentModal } from "@/components/sales/SalesCustomerPaymentsPage";

export interface ReturnAllocationRow {
  allocation_id: number;
  invoice_id: number;
  invoice_number: string;
  amount: string;
  is_original: boolean;
}

export interface ReturnAllocationTarget {
  id: number;
  invoice_number: string;
  invoice_date: string | null;
  remaining: string;
}

export interface ReturnSettlementAmounts {
  total: string;
  allocated: string;
  refunded: string;
  open_balance: string;
  status: SettlementStatus;
}

export interface ReturnAllocationPayload {
  open_balance: string;
  allocations: ReturnAllocationRow[];
  targets: ReturnAllocationTarget[];
  settlement: ReturnSettlementAmounts | null;
}

const TONE_CLASS: Record<SettlementStatusTone, string> = {
  success:
    "border-emerald-200 bg-emerald-50 text-emerald-800 dark:border-emerald-900 dark:bg-emerald-950/40 dark:text-emerald-300",
  warning:
    "border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-300",
  danger:
    "border-red-200 bg-red-50 text-red-800 dark:border-red-900 dark:bg-red-950/40 dark:text-red-300",
};

interface PurchaseReturnSettlementPanelProps {
  returnId: number;
  returnNumber?: string;
  partnerId: number;
  partnerName?: string;
  onChanged?: () => void;
}

export const PurchaseReturnSettlementPanel: React.FC<
  PurchaseReturnSettlementPanelProps
> = ({ returnId, returnNumber, partnerId, partnerName, onChanged }) => {
  const { can } = usePermissions();
  const confirm = useConfirm();
  const toast = useToast();
  const canAllocate = can("purchase.payment.create");
  const canRefund = can("sales.payment.create");

  const [payload, setPayload] = useState<ReturnAllocationPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [amounts, setAmounts] = useState<Record<number, string>>({});
  const [busy, setBusy] = useState(false);
  const [refundOpen, setRefundOpen] = useState(false);
  const actionRef = useRef(false);
  const requestSeq = useRef(0);

  const applyPayload = useCallback((next: ReturnAllocationPayload) => {
    setPayload(next);
    const open = next.settlement?.open_balance ?? next.open_balance ?? "0.00";
    const nextAmounts: Record<number, string> = {};
    for (const target of next.targets || []) {
      nextAmounts[target.id] = defaultAllocationAmount(open, target.remaining);
    }
    setAmounts(nextAmounts);
  }, []);

  const load = useCallback(async () => {
    const seq = ++requestSeq.current;
    setLoading(true);
    setLoadError(null);
    try {
      const data = await apiGetObject<ReturnAllocationPayload>(
        `logistics/purchase-invoices/${returnId}/return-allocation-targets/`,
      );
      if (seq !== requestSeq.current) return;
      applyPayload(data);
    } catch (e) {
      if (seq !== requestSeq.current) return;
      setLoadError(humanizeThrown(e, "تعذّر تحميل تسوية المرتجع"));
    } finally {
      if (seq === requestSeq.current) setLoading(false);
    }
  }, [returnId, applyPayload]);

  useEffect(() => {
    void load();
    return () => {
      requestSeq.current += 1;
    };
  }, [load]);

  const settlement = payload?.settlement ?? null;
  const allocations = payload?.allocations ?? [];
  const targets = payload?.targets ?? [];
  const openBalance = settlement?.open_balance ?? payload?.open_balance ?? "0.00";
  const openCents = cents(openBalance);

  const handleAllocate = async (targetId: number) => {
    if (actionRef.current || !payload || !settlement) return;
    const target = targets.find((t) => t.id === targetId);
    if (!target) return;
    const amount = (amounts[targetId] ?? defaultAllocationAmount(openBalance, target.remaining)).trim();
    if (allocationAmountError(amount, openBalance, target.remaining) !== null) return;
    actionRef.current = true;
    setBusy(true);
    try {
      const next = await apiPostObject<ReturnAllocationPayload>(
        `logistics/purchase-invoices/${returnId}/allocate-return/`,
        { invoice_id: target.id, amount },
      );
      applyPayload(next);
      onChanged?.();
    } catch (e) {
      toast(humanizeThrown(e, "تعذّر تخصيص المرتجع"), "error");
    } finally {
      actionRef.current = false;
      setBusy(false);
    }
  };

  const handleDeallocate = async (allocationId: number) => {
    if (actionRef.current) return;
    actionRef.current = true;
    try {
      const confirmed = await confirm({
        title: "فكّ التخصيص",
        message: "سيعود المبلغ إلى الرصيد المفتوح للمرتجع.",
        confirmText: "فكّ التخصيص",
        danger: false,
      });
      if (!confirmed) return;
      setBusy(true);
      const next = await apiPostObject<ReturnAllocationPayload>(
        `logistics/purchase-invoices/${returnId}/deallocate-return/`,
        { allocation_id: allocationId },
      );
      applyPayload(next);
      onChanged?.();
    } catch (e) {
      toast(humanizeThrown(e, "تعذّر فكّ التخصيص"), "error");
    } finally {
      actionRef.current = false;
      setBusy(false);
    }
  };

  if (loading && !payload) {
    return (
      <section
        dir="rtl"
        role="status"
        className="mb-3 flex items-center gap-2 rounded-md border border-[var(--ktra-border)] bg-[var(--ktra-surface)] p-3 text-xs text-[var(--ktra-ink-soft)]"
      >
        <Loader2 className="h-3.5 w-3.5 animate-spin" />
        <span>جارٍ تحميل التسوية…</span>
      </section>
    );
  }

  if (loadError) {
    return (
      <section
        dir="rtl"
        data-testid="return-settlement-panel"
        className="mb-3 rounded-md border border-[var(--ktra-border)] bg-[var(--ktra-surface)] p-3"
      >
        <div role="alert" className="text-xs text-[var(--ktra-danger,#b91c1c)]">
          {loadError}
        </div>
        <button
          type="button"
          className="ktra-toolbtn mt-2 text-[11px]"
          onClick={() => void load()}
        >
          <RefreshCw /> إعادة المحاولة
        </button>
      </section>
    );
  }

  if (!payload || settlement === null) return null;

  return (
    <>
      <section
        dir="rtl"
        data-testid="return-settlement-panel"
        className="mb-3 rounded-md border border-[var(--ktra-border)] bg-[var(--ktra-surface)] p-3"
      >
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-bold text-[var(--ktra-ink)]">تسوية المرتجع</h3>
            <span
              data-testid="return-settlement-status"
              className={`inline-flex items-center rounded border px-1.5 py-0.5 text-[10px] font-bold ${TONE_CLASS[settlementStatusTone(settlement.status)]}`}
            >
              {settlementStatusLabel(settlement.status)}
            </span>
            {returnNumber && (
              <span className="text-[11px] text-[var(--ktra-ink-soft)]">{returnNumber}</span>
            )}
          </div>
          {canRefund && openCents > 0 && partnerId > 0 && (
            <button
              type="button"
              className="ktra-toolbtn text-[11px]"
              disabled={busy || loading}
              onClick={() => setRefundOpen(true)}
            >
              استرداد
            </button>
          )}
        </div>

        <div className="mb-3 grid grid-cols-2 gap-2 text-xs sm:grid-cols-4">
          <div className="rounded border border-[var(--ktra-border)] p-2">
            <div className="text-[10px] text-[var(--ktra-ink-soft)]">قيمة المرتجع</div>
            <div className="ktra-num font-semibold">{formatMoney(settlement.total)}</div>
          </div>
          <div className="rounded border border-[var(--ktra-border)] p-2">
            <div className="text-[10px] text-[var(--ktra-ink-soft)]">المخصَّص</div>
            <div className="ktra-num font-semibold">{formatMoney(settlement.allocated)}</div>
          </div>
          <div className="rounded border border-[var(--ktra-border)] p-2">
            <div className="text-[10px] text-[var(--ktra-ink-soft)]">المسترَدّ</div>
            <div className="ktra-num font-semibold">{formatMoney(settlement.refunded)}</div>
          </div>
          <div className="rounded border border-[var(--ktra-border)] p-2">
            <div className="text-[10px] text-[var(--ktra-ink-soft)]">الرصيد المفتوح</div>
            <div data-testid="return-settlement-open" className="ktra-num font-semibold">
              {formatMoney(settlement.open_balance)}
            </div>
          </div>
        </div>

        <div className="mb-3">
          <h4 className="mb-1 text-xs font-semibold text-[var(--ktra-ink)]">التخصيصات</h4>
          {allocations.length === 0 ? (
            <div className="text-[11px] text-[var(--ktra-ink-soft)]">لا تخصيصات بعد.</div>
          ) : (
            <div className="overflow-x-auto rounded border border-[var(--ktra-border)]">
              <table className="w-full text-xs">
                <thead className="bg-[var(--ktra-surface-2)]">
                  <tr>
                    <th className="p-1 text-right">رقم الفاتورة</th>
                    <th className="p-1 text-right">المبلغ</th>
                    <th className="p-1 text-right">النوع</th>
                    {canAllocate && <th className="p-1 text-right" />}
                  </tr>
                </thead>
                <tbody>
                  {allocations.map((alloc) => (
                    <tr key={alloc.allocation_id} className="border-t border-[var(--ktra-border)]">
                      <td className="p-1">{alloc.invoice_number}</td>
                      <td className="ktra-num p-1">{formatMoney(alloc.amount)}</td>
                      <td className="p-1">
                        {alloc.is_original && (
                          <span className="inline-flex items-center rounded bg-[var(--ktra-surface-2)] px-1.5 py-0.5 text-[10px] font-semibold text-[var(--ktra-ink-soft)]">
                            الأصلية
                          </span>
                        )}
                      </td>
                      {canAllocate && (
                        <td className="p-1 text-left">
                          <button
                            type="button"
                            className="ktra-toolbtn text-[11px]"
                            disabled={busy || loading}
                            onClick={() => void handleDeallocate(alloc.allocation_id)}
                          >
                            فكّ
                          </button>
                        </td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        {openCents > 0 && canAllocate && (
          <div>
            {targets.length === 0 ? (
              <div className="rounded border border-dashed border-[var(--ktra-border)] p-2 text-center text-[11px] text-[var(--ktra-ink-soft)]">
                لا فواتير مفتوحة لهذا المورد بنفس العملة.
              </div>
            ) : (
              <>
                <h4 className="mb-1 text-xs font-semibold text-[var(--ktra-ink)]">
                  التخصيص على فاتورة أخرى
                </h4>
                <div className="overflow-x-auto rounded border border-[var(--ktra-border)]">
                  <table className="w-full text-xs">
                    <thead className="bg-[var(--ktra-surface-2)]">
                      <tr>
                        <th className="p-1 text-right">رقم الفاتورة</th>
                        <th className="p-1 text-right">التاريخ</th>
                        <th className="p-1 text-right">المتبقّي</th>
                        <th className="p-1 text-right">المبلغ</th>
                        <th className="p-1 text-right" />
                      </tr>
                    </thead>
                    <tbody>
                      {targets.map((target) => {
                        const value =
                          amounts[target.id] ??
                          defaultAllocationAmount(openBalance, target.remaining);
                        const error = allocationAmountError(value, openBalance, target.remaining);
                        return (
                          <tr key={target.id} className="border-t border-[var(--ktra-border)]">
                            <td className="p-1">{target.invoice_number}</td>
                            <td className="p-1">
                              {target.invoice_date ? formatDateLocalized(target.invoice_date) : "—"}
                            </td>
                            <td className="ktra-num p-1">{formatMoney(target.remaining)}</td>
                            <td className="p-1">
                              <input
                                type="number"
                                min="0"
                                step="0.01"
                                aria-label={`مبلغ التخصيص على ${target.invoice_number}`}
                                data-testid={`return-allocation-amount-${target.id}`}
                                className="ktra-input ktra-num w-28"
                                value={value}
                                onChange={(e) =>
                                  setAmounts((prev) => ({ ...prev, [target.id]: e.target.value }))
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
                            </td>
                            <td className="p-1 text-left">
                              <button
                                type="button"
                                className="ktra-toolbtn text-[11px]"
                                disabled={busy || loading || error !== null}
                                onClick={() => void handleAllocate(target.id)}
                              >
                                خصّص
                              </button>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </>
            )}
          </div>
        )}
      </section>

      {refundOpen && canRefund && partnerId > 0 && (
        <NewPaymentModal
          initialPartner={{ id: partnerId, name: partnerName || `#${partnerId}` }}
          lockPartner
          refundMode="receipt"
          refundFocus={{ source: "purchase_return", id: returnId }}
          onClose={() => setRefundOpen(false)}
          onSaved={() => {
            setRefundOpen(false);
            void load();
            onChanged?.();
          }}
        />
      )}
    </>
  );
};
