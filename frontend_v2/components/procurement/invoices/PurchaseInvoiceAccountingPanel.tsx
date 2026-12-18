/**
 * لوحة محاسبة فاتورة الشراء — فصلاً عن نموذج الفاتورة الرئيسي.
 *
 * الغرض: ضمان ترحيل صحيح للمحاسبة مع:
 *  - مربع «مدفوعة» (مؤشَّر = نقدي) + حساب الصندوق عند التأشير
 *  - إدارة الرسوم الإضافية (شحن/تخليص/جمركي/…) مع اختيار حساب لكل رسم
 *  - معاينة القيد المحاسبي قبل الترحيل
 *  - زر ترحيل يستدعي post-to-accounting الآمن (مع تحقق توازن)
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Plus,
  Trash2,
  Loader2,
  CheckCircle2,
  AlertTriangle,
  Calculator,
  Send,
  RefreshCw,
  PackageCheck,
  Undo2,
} from "lucide-react";
import { purchaseInvoiceApi } from "@/services/purchaseInvoiceApi";
import { accountingApi } from "@/services/accountingApi";
import { formatMoney, formatQuantity } from "@/utils/formatNumber";
import type {
  PurchaseInvoiceDto,
  PurchaseInvoiceFeeDto,
  PurchaseInvoiceItemDto,
  ReceiptStatus,
} from "@/types/purchaseInvoice";
import { ReceiveGoodsModal } from "./ReceiveGoodsModal";
import { askReceiveOnPost, receiveOnPostApplies } from "./receiveOnPostPrompt";
import { resolveReturnShipOnPost } from "./returnOnPostPrompt";
import {
  returnOnPostInvoiceFromDto,
  settingsReturnGoodsOnPost,
  type ReturnGoodsOnPostSetting,
} from "@/utils/purchaseReturnSplit";
import { useConfirm } from "@/contexts/ConfirmContext";
import { AccountTreeField } from "@/components/accounting/AccountTreePicker";
import type { AccountPurpose } from "@/utils/accountTree";
import { UnpostBlockerLinks } from "./UnpostBlockerLinks";
import { extractUnpostBlockers, type UnpostBlockerLink } from "@/utils/unpostBlockers";

/** رسوم الشراء تُحمَّل على مصروف أو تُرسمل على أصل — غرضٌ واحد بوجهين.
 *  ثابتٌ خارج المكوّن كي لا تُعاد الشجرة بناءً مع كل رسم. */
const FEE_PURPOSE: readonly AccountPurpose[] = ["expense", "asset"];

const RECEIPT_BADGE: Record<ReceiptStatus, { label: string; cls: string }> = {
  not_received: { label: "غير مستلمة", cls: "ktra-text-state" },
  partially_received: { label: "مستلمة جزئياً", cls: "ktra-text-ink" },
  received: { label: "مستلمة", cls: "ktra-text-soft" },
};

interface AccountDto {
  id: number;
  code?: string;
  name?: string;
  parent?: number | null;
  account_type?: string;
  is_active?: boolean;
}

interface Props {
  invoiceId: number;
  onPosted?: (journalId: number) => void;
  readOnly?: boolean;
}

type PaymentType = "credit" | "cash";

export const PurchaseInvoiceAccountingPanel: React.FC<Props> = ({
  invoiceId,
  onPosted,
  readOnly,
}) => {
  const confirmDialog = useConfirm();
  const [loading, setLoading] = useState(true);
  const [invoice, setInvoice] = useState<PurchaseInvoiceDto | null>(null);
  const [accounts, setAccounts] = useState<AccountDto[]>([]);
  const [fees, setFees] = useState<PurchaseInvoiceFeeDto[]>([]);
  const [items, setItems] = useState<PurchaseInvoiceItemDto[]>([]);
  // الدولية: الضريبة وكل رسم تكلفة بضاعة (`services.import_invoice_capitalizes_all`) — لا خانة.
  const capitalizeAll = invoice?.invoice_type === "international" && !invoice?.is_return;
  const [paymentType, setPaymentType] = useState<PaymentType>("credit");
  const [cashAccountId, setCashAccountId] = useState<number | null>(null);
  const [saving, setSaving] = useState(false);
  const [posting, setPosting] = useState(false);
  // PRET-M6d-FOLLOWUP: حارس متزامن يمنع الترحيل المزدوج قبل أول await.
  const postInFlightRef = useRef(false);
  const [error, setError] = useState<string | null>(null);
  const [unpostBlockers, setUnpostBlockers] = useState<
    { message: string; links: UnpostBlockerLink[] } | null
  >(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [showReceive, setShowReceive] = useState(false);
  /* T-RECVOPT: الإعداد العام افتراضُ مربّع «استلام مع الترحيل» لا حاكمه.
     يبقى `true` حال تعذّر القراءة — وهو افتراضي الخادم نفسه. */
  const [receiveOnPostDefault, setReceiveOnPostDefault] = useState(true);
  /* PRET-M6d: وعد إعداد إخراج بضاعة المرتجع. اللوحة تجلب الإعدادات بنفسها أصلاً،
     فقراءته من النداء نفسه أبسط من تمرير prop من الأب وتبقيها مستقلة عند فتحها.
     يحلّ إلى القيمة الخام (`undefined` إن غاب الحقل)، و`null` عند الفشل؛ لا يرفض
     أبداً، والترحيل ينتظره فلا يُرحِّل بلا سؤال قبل وصول الإعدادات. */
  const returnGoodsOnPostRef =
    useRef<Promise<ReturnGoodsOnPostSetting | null | undefined> | null>(null);
  useEffect(() => {
    let cancelled = false;
    const settingsRequest = purchaseInvoiceApi.getSettings();
    returnGoodsOnPostRef.current = settingsReturnGoodsOnPost(settingsRequest);
    settingsRequest
      .then((s) => { if (!cancelled) setReceiveOnPostDefault(s.receive_on_post !== false); })
      .catch(() => { /* بلا إعدادات: يبقى الافتراضي — الشاشة كما كانت */ });
    return () => { cancelled = true; };
  }, []);

  const reload = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [inv, accs] = await Promise.all([
        purchaseInvoiceApi.get(invoiceId),
        accountingApi.getAccounts() as Promise<AccountDto[]>,
      ]);
      setInvoice(inv);
      setAccounts(Array.isArray(accs) ? accs : []);
      setFees(Array.isArray(inv.fees) ? [...inv.fees] : []);
      setItems(Array.isArray(inv.items) ? [...inv.items] : []);
      setPaymentType((inv.payment_type as PaymentType) || "credit");
      setCashAccountId(inv.cash_or_bank_account ?? null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "تعذر التحميل");
    } finally {
      setLoading(false);
    }
  }, [invoiceId]);

  useEffect(() => {
    void reload();
  }, [reload]);

  // ─── Filters لاختيار الحسابات المناسبة ─────────────────────────────────
  const expenseAccountOptions = useMemo(
    () =>
      accounts
        .filter(
          (a) =>
            a.is_active !== false &&
            (a.account_type === "Expense" || a.account_type === "Asset") &&
            a.code // نطلب كود حساب
        )
        .sort((a, b) => (a.code || "").localeCompare(b.code || "")),
    [accounts]
  );
  // ─── تفاعل المستخدم مع الرسوم ──────────────────────────────────────────
  const addFee = () => {
    const firstExp =
      expenseAccountOptions.find((a) => (a.code || "").startsWith("53")) ||
      expenseAccountOptions[0];
    setFees((f) => [
      ...f,
      {
        description: "",
        amount: 0,
        calculation_type: "amount",
        calculation_value: 0,
        percentage_basis: "goods",
        expense_account: firstExp?.id || 0,
        capitalize_to_inventory: capitalizeAll,
        is_taxable: false,
      },
    ]);
  };
  const removeFee = (idx: number) => {
    setFees((f) => f.filter((_, i) => i !== idx));
  };
  const updateFee = (idx: number, patch: Partial<PurchaseInvoiceFeeDto>) => {
    setFees((f) => f.map((x, i) => (i === idx ? { ...x, ...patch } : x)));
  };

  const updateItemAccount = (idx: number, accountId: number | null) => {
    setItems((items) => items.map((x, i) => (i === idx ? { ...x, expense_account: accountId } : x)));
  };

  // ─── حفظ الرسوم + نوع الدفع ────────────────────────────────────────────
  const saveAccountingFields = async () => {
    if (!invoice) return;
    setSaving(true);
    setError(null);
    setSuccess(null);
    try {
      const payload: Partial<PurchaseInvoiceDto> = {
        payment_type: paymentType,
        cash_or_bank_account: paymentType === "cash" ? cashAccountId : null,
        fees: fees.map((f) => ({
          ...(f.id ? { id: f.id } : {}),
          description: f.description || "رسم",
          amount: Number(f.amount) || 0,
          calculation_type: f.calculation_type || "amount",
          calculation_value: Number(f.calculation_value ?? f.amount) || 0,
          percentage_basis: f.percentage_basis || "goods",
          expense_account: f.expense_account,
          capitalize_to_inventory: !!f.capitalize_to_inventory,
          is_taxable: !!f.is_taxable,
          // الحفظ يعيد بناء الرسوم: الطرف الدائن يُرسَل كما جاء وإلا عاد الرسم للمورد.
          credit_partner: f.credit_partner ?? null,
          credit_account: f.credit_account ?? null,
        })),
        items: items,
      };
      const updated = await purchaseInvoiceApi.update(invoiceId, payload);
      setInvoice(updated);
      setFees(Array.isArray(updated.fees) ? [...updated.fees] : []);
      setItems(Array.isArray(updated.items) ? [...updated.items] : []);
      setSuccess("تم حفظ الإعدادات المحاسبية.");
    } catch (e) {
      setError(e instanceof Error ? e.message : "تعذر الحفظ");
    } finally {
      setSaving(false);
    }
  };

  // ─── ترحيل ──────────────────────────────────────────────────────────────
  const post = async () => {
    if (!invoice) return;
    if (postInFlightRef.current) return;
    postInFlightRef.current = true;
    setPosting(true);
    try {
      const opts: { receiveOnPost?: boolean; shipGoodsOnPost?: boolean } = {};
      // T-RECVOPT: نفس سؤال شريط أدوات المحرّر ونفس شرطه — مصدرٌ واحد.
      if (receiveOnPostApplies({
        isReturn: Boolean(invoice.is_return),
        receiptStatus: invoice.receipt_status,
        autoReceiveSetting: receiveOnPostDefault,
      })) {
        const answer = await askReceiveOnPost(
          confirmDialog, receiveOnPostDefault,
        );
        if (answer === null) return;
        opts.receiveOnPost = answer;
      }
      // PRET-M6d: مرتجع الفاتورة — نفس دالّة القرار التي يستعملها شريط المحرّر.
      if (invoice.is_return) {
        const decision = await resolveReturnShipOnPost({
          confirm: confirmDialog,
          invoice: returnOnPostInvoiceFromDto(invoice),
          setting: await returnGoodsOnPostRef.current,
        });
        if (decision.cancelled) return;
        opts.shipGoodsOnPost = decision.shipGoodsOnPost;
      }
      setError(null);
      setSuccess(null);
      // حفظ تلقائي قبل الترحيل لضمان تزامن البيانات
      await saveAccountingFields();
      const result = await purchaseInvoiceApi.postToAccounting(
        invoiceId, opts,
      );
      setSuccess(
        `✅ تم الترحيل بنجاح — رقم القيد: ${result.journal_id}`
      );
      onPosted?.(result.journal_id);
      await reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : "تعذر الترحيل");
    } finally {
      postInFlightRef.current = false;
      setPosting(false);
    }
  };

  // ─── التراجع عن الترحيل (حذف القيود) ─────────────────────────────────────
  const unpost = async () => {
    if (!invoice) return;
    if (!(await confirmDialog({
      title: "تراجع عن الترحيل",
      message:
        "هذا المستند مرحَّل. سيؤدي التراجع عن الترحيل إلى حذف كل قيود اليومية " +
        "وحركات الاستلام الخاصة بهذه الفاتورة وإرجاعها مسودة. متابعة؟",
      confirmText: "تراجع عن الترحيل",
    }))) return;
    setPosting(true);
    setError(null);
    setSuccess(null);
    setUnpostBlockers(null);
    try {
      await purchaseInvoiceApi.unpost(invoiceId);
      setSuccess("تم التراجع عن الترحيل وحذف القيود. الفاتورة الآن مسودة.");
      await reload();
    } catch (e) {
      const message = e instanceof Error ? e.message : "تعذر التراجع عن الترحيل";
      setError(message);
      const links = extractUnpostBlockers(e);
      setUnpostBlockers(links.length ? { message, links } : null);
    } finally {
      setPosting(false);
    }
  };

  // ─── معاينة القيد المحاسبي ─────────────────────────────────────────────
  const preview = useMemo(() => {
    if (!invoice) return null;
    const grand = Number(invoice.grand_total) || 0;
    const tax = Number(invoice.tax_amount) || 0;
    const feeTotal = fees.reduce((s, f) => s + (Number(f.amount) || 0), 0);
    const capitalizedFees = fees
      .filter((f) => capitalizeAll || f.capitalize_to_inventory)
      .reduce((s, f) => s + (Number(f.amount) || 0), 0);
    const nonCapFees = feeTotal - capitalizedFees;
    const capitalizedTax = capitalizeAll ? tax : 0;
    const merchandiseNet = grand - tax - nonCapFees + capitalizedTax;
    const inventoryDebit = merchandiseNet + capitalizedFees;

    const lines: {
      account: string;
      debit: number;
      credit: number;
      note?: string;
    }[] = [];

    // Default item behavior is still going to single inventory account unless mapped
    const totalDiscount = Number(invoice.discount_amount) || 0;
    let sumMapped = 0;

    items.filter(it => it.expense_account).forEach(it => {
        const acc = accounts.find(a => a.id === it.expense_account);
        const label = acc ? `${acc.code || "?"} — ${acc.name || ""}` : `حساب #${it.expense_account}`;
        let lineAmount = Number(it.total_price) || 0;
        sumMapped += lineAmount;
        lines.push({
            account: label,
            debit: lineAmount,
            credit: 0,
            note: it.name,
        });
    });

    const remainingInventoryDebit = merchandiseNet + capitalizedFees - sumMapped;

    if (remainingInventoryDebit > 0) {
      lines.push({
        account: "مخزون / مشتريات (1104)",
        debit: remainingInventoryDebit,
        credit: 0,
        note:
          capitalizedTax > 0
            ? `البضاعة + الضريبة (${formatMoney(capitalizedTax)}) + الرسوم (${formatMoney(capitalizedFees)})`
            : capitalizedFees > 0
            ? `صافي البضاعة + رسوم مرسملة (${formatMoney(capitalizedFees)})`
            : "صافي البضاعة غير المخصصة",
      });
    }
    if (tax > 0 && !capitalizeAll) {
      lines.push({
        account: "ضريبة مدخلات (1105)",
        debit: tax,
        credit: 0,
      });
    }
    fees
      .filter((f) => !capitalizeAll && !f.capitalize_to_inventory && (Number(f.amount) || 0) > 0)
      .forEach((f) => {
        const acc = accounts.find((a) => a.id === f.expense_account);
        const label = acc
          ? `${acc.code || "?"} — ${acc.name || ""}`
          : `حساب #${f.expense_account}`;
        lines.push({
          account: label,
          debit: Number(f.amount) || 0,
          credit: 0,
          note: f.description,
        });
      });

    // الدولية: دائن ضريبتها حسابُها لا المورد — المورد الأجنبي لا يقبضها (قرار المالك).
    if (capitalizedTax > 0) {
      lines.push({ account: "ضريبة الاستيراد المستحقة", debit: 0, credit: capitalizedTax });
    }
    const creditTotal = grand + feeTotal - capitalizedTax;
    const supplierLabel = `ذمم مورد (${invoice.partner_name || "—"})`;
    
    // إثبات الفاتورة على حساب المورد (Feature 2: لا تسوية نقدية في قيد الفاتورة —
    // الدفع للمورد يُسجَّل كوصل دفع مستقل بعد الترحيل).
    lines.push({ account: supplierLabel, debit: 0, credit: creditTotal, note: "إثبات الفاتورة" });

    const totalDebit = lines.reduce((s, l) => s + l.debit, 0);
    const totalCredit = lines.reduce((s, l) => s + l.credit, 0);
    const isBalanced = Math.abs(totalDebit - totalCredit) < 0.015;

    return { lines, totalDebit, totalCredit, isBalanced };
  }, [invoice, fees, paymentType, cashAccountId, accounts]);

  if (loading) {
    return (
      <div className="flex items-center gap-2 justify-center py-12 ktra-text-soft">
        <Loader2 className="w-5 h-5 animate-spin" />
        <span>جارٍ تحميل البيانات المحاسبية…</span>
      </div>
    );
  }
  if (!invoice) return null;

  const isPosted = !!invoice.is_posted;
  const disableEdit = isPosted || !!readOnly;

  return (
    <div
      dir="rtl"
      data-testid="purchase-invoice-accounting-panel"
      className="mt-6 rounded-2xl border-2 border-[var(--color-border)] dark:border-[var(--color-border)] ktra-bg-field dark:ktra-bg-panel shadow-sm overflow-hidden"
    >
      {/* Header */}
      <div className="flex items-center justify-between px-6 py-4 border-b border-[var(--color-border)] dark:border-[var(--color-border)]/60 bg-gradient-to-l from-[var(--color-primary)] to-white dark:from-[var(--color-primary)]/30 dark:ktra-bg-panel">
        <div className="flex items-center gap-3">
          <div className="p-2 bg-[var(--color-primary)] text-white rounded-xl">
            <Calculator className="w-5 h-5" />
          </div>
          <div>
            <h3 className="text-lg font-bold ktra-text-ink dark:text-white">
              المحاسبة والترحيل
            </h3>
            <p className="text-xs ktra-text-soft dark:ktra-text-soft">
              الرسوم + نوع الدفع + معاينة القيد
            </p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2 justify-end">
          {/* task16 C10: الإجمالي + المتبقي + حالة الدفع */}
          <span className="px-3 py-1.5 rounded-full text-sm font-medium border ktra-border-soft ktra-bg-panel ktra-text-ink" title="إجمالي الفاتورة">
            الإجمالي: {Number(invoice.grand_total || 0).toLocaleString()} {invoice.currency_code || ""}
          </span>
          <span className="px-3 py-1.5 rounded-full text-sm font-medium border ktra-border-soft ktra-bg-panel ktra-text-ink" title="المبلغ المدفوع المرحّل">
            المدفوع: {Number(invoice.amount_paid || 0).toLocaleString()} {invoice.currency_code || ""}
          </span>
          <span className="px-3 py-1.5 rounded-full text-sm font-medium border ktra-border-soft ktra-bg-panel ktra-text-ink" title="المبلغ المتبقي على الفاتورة (مالياً)">
            المتبقي للدفع: {Number(invoice.remaining_balance ?? invoice.grand_total ?? 0).toLocaleString()} {invoice.currency_code || ""}
          </span>
          {invoice.payment_status && (
            <span
              className={`px-3 py-1.5 rounded-full text-sm font-medium border ktra-border-soft ${
                invoice.payment_status === "paid"
                  ? "bg-green-100 text-green-800 dark:bg-green-900/30 dark:text-green-300"
                  : invoice.payment_status === "partially_paid"
                    ? "bg-amber-100 text-amber-800 dark:bg-amber-900/30 dark:text-amber-300"
                    : "ktra-bg-panel ktra-text-state"
              }`}
              title="حالة الدفع"
            >
              {invoice.payment_status_display ||
                (invoice.payment_status === "paid"
                  ? "مدفوعة"
                  : invoice.payment_status === "partially_paid"
                    ? "مدفوعة جزئياً"
                    : "غير مدفوعة")}
            </span>
          )}
          {invoice.receipt_status && (
            <span
              className={`px-3 py-1.5 rounded-full text-sm font-medium border ktra-border-soft ktra-bg-panel ${
                RECEIPT_BADGE[invoice.receipt_status]?.cls || ""
              }`}
              title="حالة استلام البضاعة للمخزن"
            >
              {invoice.receipt_status_display ||
                RECEIPT_BADGE[invoice.receipt_status]?.label}
            </span>
          )}
          {/* T-RECVIS: الشارة تقول «مستلمة جزئياً» ولا تقول كم — والرقم بجانبها
              من الخادم (`receipt_progress`) لا من طرحٍ في الشاشة. */}
          {invoice.receipt_progress
            && Number(invoice.receipt_progress.ordered) > 0
            && invoice.receipt_status !== "not_received" && (
            <span
              className="px-3 py-1.5 rounded-full text-sm font-medium border ktra-border-soft ktra-bg-panel ktra-text-ink"
              title="ما وصل المخزن من هذه الفاتورة، وما بقي على المورّد"
            >
              استُلم {formatQuantity(invoice.receipt_progress.received)} من{" "}
              {formatQuantity(invoice.receipt_progress.ordered)} — باقي{" "}
              <b className={Number(invoice.receipt_progress.remaining) > 0
                ? "text-[var(--ktra-warn)]" : ""}>
                {formatQuantity(invoice.receipt_progress.remaining)}
              </b>
            </span>
          )}
          {/* الدولية تُستلَم بعد ترحيلها وحده — تكلفتها المستوردة تثبت بالترحيل. */}
          {(invoice.is_local || invoice.is_posted) && !invoice.is_return
            && invoice.receipt_status !== "received" && !readOnly && (
            <button
              onClick={() => setShowReceive(true)}
              className="flex items-center gap-1.5 px-3 py-1.5 bg-[var(--color-primary)] hover:bg-[var(--color-primary-hover)] text-white rounded-full text-sm font-medium"
              title="استلام البضاعة وعكسها على المستودع"
            >
              <PackageCheck className="w-4 h-4" />
              استلام البضاعة
            </button>
          )}
          <button
            onClick={reload}
            className="p-2 ktra-text-soft dark:ktra-text-soft hover:ktra-bg-panel dark:hover:ktra-bg-panel rounded-lg"
            title="تحديث"
          >
            <RefreshCw className="w-4 h-4" />
          </button>
          {isPosted ? (
            <span className="flex items-center gap-1.5 px-3 py-1.5 ktra-bg-panel dark:ktra-bg-panel/40 ktra-text-ink dark:ktra-text-soft rounded-full text-sm font-medium border ktra-border-soft dark:ktra-border-soft">
              <CheckCircle2 className="w-4 h-4" />
              مرحّلة (قيد #{invoice.journal_id_display})
            </span>
          ) : (
            <span className="flex items-center gap-1.5 px-3 py-1.5 ktra-bg-panel dark:ktra-bg-panel/40 ktra-text-ink dark:ktra-text-soft rounded-full text-sm font-medium border ktra-border-soft dark:ktra-border-soft">
              <AlertTriangle className="w-4 h-4" />
              غير مرحّلة
            </span>
          )}
        </div>
      </div>

      <div className="p-6 space-y-6">
        {error && (
          <div className="p-3 rounded-lg ktra-bg-panel dark:ktra-bg-panel/30 ktra-text-state dark:ktra-text-soft text-sm border ktra-border-soft dark:ktra-border-soft">
            {error}
            {unpostBlockers?.message === error && (
              <UnpostBlockerLinks links={unpostBlockers.links} />
            )}
          </div>
        )}
        {success && (
          <div className="p-3 rounded-lg ktra-bg-panel dark:ktra-bg-panel/30 ktra-text-ink dark:ktra-text-soft text-sm border ktra-border-soft dark:ktra-border-soft">
            {success}
          </div>
        )}

        {/* نوع الدفع */}
        <div className="grid sm:grid-cols-2 gap-4">
          <div>
            <label className="block text-sm font-medium ktra-text-ink dark:ktra-text-soft mb-1.5">
              حالة الدفع
            </label>
            {/* T-INTENT: المفتاح انتقل إلى رأس المحرّر (مرآة فاتورة البيع)، فلا
                يبقى للقيمة الواحدة مدخلان يفترقان. الحالة هنا تبقى لأن حفظ هذا
                التبويب يعيد إرسالها كما جاءت من الخادم. */}
            <div className="flex h-11 items-center gap-2 ktra-text-ink dark:text-white">
              <span
                className={`inline-flex rounded px-2 py-0.5 text-xs font-semibold ${
                  paymentType === "cash"
                    ? "bg-emerald-100 text-emerald-700"
                    : "bg-slate-100 text-slate-700"
                }`}
              >
                {paymentType === "cash" ? "نقدية" : "آجلة"}
              </span>
            </div>
            <p className="text-xs ktra-text-soft dark:ktra-text-soft mt-1">
              {paymentType === "credit"
                ? "الدائن = حساب ذمم المورد المربوط. غيّرها من مفتاح «نقدي» في رأس الفاتورة."
                : "الدائن = الصندوق/البنك المختار أدناه. غيّرها من مفتاح «نقدي» في رأس الفاتورة."}
            </p>
          </div>
          {paymentType === "cash" && (
            <div>
              <label className="block text-sm font-medium ktra-text-ink dark:ktra-text-soft mb-1.5">
                حساب الصندوق / البنك *
              </label>
              <AccountTreeField
                accounts={accounts}
                value={cashAccountId}
                onChange={(id) => setCashAccountId(id)}
                purpose="cash"
                disabled={disableEdit}
                title="اختيار الصندوق / البنك"
                className="w-full h-11 px-3 border ktra-border-soft dark:ktra-border-soft rounded-lg ktra-bg-field dark:ktra-bg-panel ktra-text-ink dark:text-white disabled:opacity-60"
              />
            </div>
          )}
        </div>

        {/* جدول المنتجات - توجيه حسابات الأسطر */}
        <div>
          <div className="flex items-center justify-between mb-2">
            <h4 className="text-sm font-semibold ktra-text-ink dark:ktra-text-soft">
              توجيه حسابات بنود الفاتورة
            </h4>
          </div>
          <div className="overflow-x-auto rounded-lg border ktra-border-soft dark:ktra-border-soft">
            <table className="w-full text-sm">
              <thead className="ktra-bg-panel dark:ktra-bg-panel ktra-text-soft dark:ktra-text-soft text-xs">
                <tr>
                  <th className="px-3 py-2 text-right font-medium">المنتج</th>
                  <th className="px-3 py-2 text-right font-medium">المبلغ</th>
                  <th className="px-3 py-2 text-right font-medium">حساب المصروف (تجاوز)</th>
                </tr>
              </thead>
              <tbody>
                {items.length === 0 && (
                  <tr>
                    <td colSpan={3} className="px-3 py-6 text-center ktra-text-soft">
                      لا توجد منتجات
                    </td>
                  </tr>
                )}
                {items.map((item, idx) => (
                  <tr key={item.id ?? `it-${idx}`} className="border-t ktra-border-soft dark:ktra-border-soft">
                    <td className="px-3 py-2">{item.name}</td>
                    <td className="px-3 py-2">{formatMoney(item.total_price)}</td>
                    <td className="px-3 py-2">
                      <AccountTreeField
                        accounts={accounts}
                        value={item.expense_account ?? ""}
                        onChange={(id) => updateItemAccount(idx, id)}
                        purpose={FEE_PURPOSE}
                        disabled={disableEdit}
                        placeholder="— حساب المخزون الافتراضي —"
                        title="اختيار حساب البند"
                        className="w-full h-9 px-2 border ktra-border-soft dark:ktra-border-soft rounded ktra-bg-field dark:ktra-bg-panel text-xs"
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        {/* جدول الرسوم */}
        <div>
          <div className="flex items-center justify-between mb-2">
            <h4 className="text-sm font-semibold ktra-text-ink dark:ktra-text-soft">
              الرسوم الإضافية (شحن، تخليص، جمارك، …)
            </h4>
            {!disableEdit && (
              <button
                onClick={addFee}
                className="flex items-center gap-1.5 px-3 py-1.5 text-sm bg-[var(--color-primary)] hover:bg-[var(--color-primary-hover)] text-white rounded-lg"
              >
                <Plus className="w-4 h-4" />
                إضافة رسم
              </button>
            )}
          </div>
          <div className="overflow-x-auto rounded-lg border ktra-border-soft dark:ktra-border-soft">
            <table className="w-full text-sm">
              <thead className="ktra-bg-panel dark:ktra-bg-panel ktra-text-soft dark:ktra-text-soft text-xs">
                <tr>
                  <th className="px-3 py-2 text-right font-medium">الوصف</th>
                  <th className="px-3 py-2 text-right font-medium">الحساب المحاسبي</th>
                  <th className="px-3 py-2 text-right font-medium">المبلغ</th>
                  {!capitalizeAll && <th className="px-3 py-2 text-center font-medium">رسملة على المخزون</th>}
                  <th className="px-3 py-2"></th>
                </tr>
              </thead>
              <tbody>
                {fees.length === 0 && (
                  <tr>
                    <td
                      colSpan={capitalizeAll ? 4 : 5}
                      className="px-3 py-6 text-center ktra-text-soft"
                    >
                      لا توجد رسوم — اضغط "إضافة رسم" لإضافة رسم شحن/تخليص/…
                    </td>
                  </tr>
                )}
                {fees.map((fee, idx) => (
                  <tr
                    key={fee.id ?? `new-${idx}`}
                    className="border-t ktra-border-soft dark:ktra-border-soft"
                  >
                    <td className="px-3 py-2">
                      <input
                        type="text"
                        value={fee.description}
                        onChange={(e) =>
                          updateFee(idx, { description: e.target.value })
                        }
                        disabled={disableEdit}
                        placeholder="مثلاً: رسوم تخليص"
                        className="w-full h-9 px-2 border ktra-border-soft dark:ktra-border-soft rounded ktra-bg-field dark:ktra-bg-panel"
                      />
                    </td>
                    <td className="px-3 py-2">
                      <AccountTreeField
                        accounts={accounts}
                        value={fee.expense_account ?? ""}
                        onChange={(id) => updateFee(idx, { expense_account: id ?? 0 })}
                        purpose={FEE_PURPOSE}
                        disabled={disableEdit}
                        title="اختيار حساب الرسم"
                        className="w-full h-9 px-2 border ktra-border-soft dark:ktra-border-soft rounded ktra-bg-field dark:ktra-bg-panel text-xs"
                      />
                    </td>
                    <td className="px-3 py-2 w-32">
                      <input
                        type="number"
                        step="0.01"
                        min={0}
                        value={fee.calculation_type === "percentage" ? fee.amount : (fee.calculation_value ?? fee.amount)}
                        onChange={(e) =>
                          updateFee(idx, {
                            amount: Number(e.target.value) || 0,
                            calculation_value: Number(e.target.value) || 0,
                          })
                        }
                        disabled={disableEdit || fee.calculation_type === "percentage"}
                        className="w-full h-9 px-2 border ktra-border-soft dark:ktra-border-soft rounded ktra-bg-field dark:ktra-bg-panel text-right"
                      />
                    </td>
                    {!capitalizeAll && <td className="px-3 py-2 text-center">
                      <input
                        type="checkbox"
                        checked={!!fee.capitalize_to_inventory}
                        onChange={(e) =>
                          updateFee(idx, {
                            capitalize_to_inventory: e.target.checked,
                          })
                        }
                        disabled={disableEdit}
                        title="رسملة على المخزون بدل تسجيله كمصروف"
                      />
                    </td>}
                    <td className="px-3 py-2 w-10">
                      {!disableEdit && (
                        <button
                          onClick={() => removeFee(idx)}
                          className="p-1.5 ktra-text-state hover:ktra-bg-panel dark:hover:ktra-bg-panel/30 rounded"
                          title="حذف"
                        >
                          <Trash2 className="w-4 h-4" />
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        {/* معاينة القيد — لا تُعرض للمرتجع: اتجاهها اتجاه شراء معاكس، والقيد
            الفعلي يُحسب عند الترحيل ويُرى في دفتر اليومية. */}
        {invoice.is_return ? (
          <div className="rounded-lg border ktra-border-soft dark:ktra-border-soft ktra-bg-panel dark:ktra-bg-panel/50 p-4 text-sm ktra-text-soft">
            قيد المرتجع يُحسب عند الترحيل ويظهر في دفتر اليومية.
          </div>
        ) : preview && (
          <div className="rounded-lg border ktra-border-soft dark:ktra-border-soft ktra-bg-panel dark:ktra-bg-panel/50 overflow-hidden">
            <div className="flex items-center justify-between px-4 py-2 ktra-bg-panel dark:ktra-bg-panel text-xs font-semibold ktra-text-ink dark:ktra-text-soft">
              <span>معاينة القيد المحاسبي</span>
              <span
                className={
                  preview.isBalanced
                    ? "ktra-text-soft dark:ktra-text-soft"
                    : "ktra-text-state dark:ktra-text-soft"
                }
              >
                {preview.isBalanced ? "✓ متوازن" : "✗ غير متوازن"}
              </span>
            </div>
            <table className="w-full text-sm">
              <thead className="ktra-text-soft dark:ktra-text-soft text-xs">
                <tr className="border-b ktra-border-soft dark:ktra-border-soft">
                  <th className="px-4 py-2 text-right font-medium">الحساب</th>
                  <th className="px-4 py-2 text-right font-medium w-32">مدين</th>
                  <th className="px-4 py-2 text-right font-medium w-32">دائن</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--color-border)]">
                {preview.lines.map((l, i) => (
                  <tr key={i}>
                    <td className="px-4 py-2 ktra-text-ink dark:ktra-text-soft">
                      {l.account}
                      {l.note && (
                        <span className="text-xs ktra-text-soft block">
                          {l.note}
                        </span>
                      )}
                    </td>
                    <td className="px-4 py-2 text-right font-mono">
                      {l.debit > 0 ? formatMoney(l.debit) : "—"}
                    </td>
                    <td className="px-4 py-2 text-right font-mono">
                      {l.credit > 0 ? formatMoney(l.credit) : "—"}
                    </td>
                  </tr>
                ))}
                <tr className="ktra-bg-panel dark:ktra-bg-panel font-bold">
                  <td className="px-4 py-2 text-right">المجموع</td>
                  <td className="px-4 py-2 text-right font-mono">
                    {formatMoney(preview.totalDebit)}
                  </td>
                  <td className="px-4 py-2 text-right font-mono">
                    {formatMoney(preview.totalCredit)}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        )}

        {/* أزرار الإجراءات */}
        {!isPosted && !readOnly && (
          <div className="flex items-center justify-end gap-3 pt-2 border-t ktra-border-soft dark:ktra-border-soft">
            <button
              onClick={saveAccountingFields}
              disabled={saving}
              className="px-4 py-2 ktra-text-ink dark:ktra-text-soft ktra-bg-panel dark:ktra-bg-panel hover:ktra-bg-grid-head dark:hover:ktra-bg-panel rounded-lg disabled:opacity-50"
            >
              {saving ? "جارٍ الحفظ…" : "حفظ الإعدادات"}
            </button>
            <button
              onClick={post}
              disabled={posting || (!invoice.is_return && !preview?.isBalanced)}
              className="flex items-center gap-2 px-5 py-2 ktra-bg-panel hover:ktra-bg-panel disabled:ktra-bg-panel disabled:cursor-not-allowed text-white rounded-lg font-medium"
              title={
                !invoice.is_return && !preview?.isBalanced
                  ? "القيد غير متوازن — لا يمكن الترحيل"
                  : "ترحيل القيد إلى دفتر اليومية"
              }
            >
              {posting ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <Send className="w-4 h-4" />
              )}
              ترحيل للمحاسبة
            </button>
          </div>
        )}

        {/* مستند مرحَّل: تحذير + تراجع عن الترحيل */}
        {isPosted && !readOnly && (
          <div className="flex items-center justify-between gap-3 pt-2 border-t ktra-border-soft dark:ktra-border-soft">
            <p className="text-sm ktra-text-soft">
              هذا المستند مرحَّل. يجب التراجع عن الترحيل قبل تعديله أو حذفه.
            </p>
            <button
              onClick={unpost}
              disabled={posting}
              className="flex items-center gap-2 px-5 py-2 rounded-lg font-medium border ktra-border-soft ktra-text-ink hover:ktra-bg-grid-head disabled:opacity-50 disabled:cursor-not-allowed"
              title="حذف قيود الفاتورة وإرجاعها مسودة"
            >
              {posting ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <Undo2 className="w-4 h-4" />
              )}
              تراجع عن الترحيل
            </button>
          </div>
        )}

        /* T-INTENT: مسارا الدفع القديمان هنا («وصل دفع للمورد» و«تسديد من
           الرصيد») حُذفا. صار الدفع كلّه من لوحة الدفع الواحدة داخل المحرّر —
           نقد وشيكات ورصيد المورّد في نداء واحد — تماماً كما تخلّى جانبُ البيع
           عنهما. ثلاثة مداخل لعمل واحد تعني ثلاث قواعد تفترق. */
      </div>

      {showReceive && (
        <ReceiveGoodsModal
          invoiceId={invoice.id as number}
          invoiceNumber={invoice.invoice_number}
          onClose={() => setShowReceive(false)}
          onReceived={async () => {
            setShowReceive(false);
            setSuccess("✅ تم استلام البضاعة وعكسها على المستودع.");
            await reload();
          }}
        />
      )}
    </div>
  );
};

export default PurchaseInvoiceAccountingPanel;
