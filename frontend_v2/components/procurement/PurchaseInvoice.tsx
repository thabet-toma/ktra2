import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { useNavigate, useLocation, matchPath } from 'react-router-dom';
import {
  Plus, FileText, Loader2, ScrollText
} from 'lucide-react';
import { Invoice, Item, Supplier, User } from '@/types';
import { itemsService, suppliersService } from '@/services/firestoreService';
import { purchaseInvoiceApi } from '@/services/purchaseInvoiceApi';
import type { PurchaseInvoiceDto, PurchaseInvoiceListDto } from '@/types/purchaseInvoice';
import { mapPurchaseInvoiceDtoToInvoice } from '@/utils/mapPurchaseInvoiceDto';
import { roundSqlMoney2, roundSqlMoney4 } from '@/utils/sqlMoneyRound';
import { InvoiceForm } from './invoices/InvoiceForm';
import { useMissingPartners } from '@/hooks/useMissingDocumentRecords';
import { dealsService } from '@/services/dealsService';
import { InvoiceList, type InvoiceListFilters } from './invoices/InvoiceList';
import { ClearanceImportModal, ShipmentImportContext } from './invoices/ClearanceImportModal';
import { shipmentsService, advanceShipmentRouteAtLeast } from '@/services/shipmentsService';
import { InvoicePrintView } from './invoices/InvoicePrintView';
import { openInNewTab } from '@/utils/openInNewTab';
import { useToast } from '@/contexts/ToastContext';
import { useConfirm } from '@/contexts/ConfirmContext';
import { KitErrorState } from '../kit';

interface PurchaseInvoiceProps {
  currentUser?: User;
  /** نوع الفاتورة المعروضة في القائمة: محلية (افتراضي) أو دولية (الاستيراد). */
  invoiceType?: 'local' | 'international';
  /** مسار القائمة لهذا النوع (محرر الفاتورة يبقى مشتركاً على /purchase-invoices/:id). */
  listPath?: string;
}

const DEFAULT_USER: User = {
  id: 'unknown_user',
  name: 'User',
  role: 'manager',
  email: 'user@example.com',
  employmentStatus: 'active',
  isApproved: true,
  isEmailVerified: true
};

/** Map SQL list DTO → frontend Invoice shape for InvoiceList compatibility */
function sqlListToInvoice(row: PurchaseInvoiceListDto): Invoice {
  return {
    id: String(row.id),
    serialNumber: row.invoice_number.replace('INV-', ''),
    invoiceNumber: row.invoice_number,
    invoiceName: row.invoice_name || '',
    supplierId: String(row.partner),
    items: [],
    status: row.status as Invoice['status'],
    isPosted: Boolean(row.is_posted),
    isArchiveLocked: Boolean(row.is_archive_locked),
    archiveLockReason: row.archive_lock_reason || undefined,
    isReturn: Boolean(row.is_return),
    returnMode: row.return_mode,
    shipGoodsOnPost: row.ship_goods_on_post != null ? Boolean(row.ship_goods_on_post) : undefined,
    subtotal: row.subtotal,
    discountAmount: row.discount_amount,
    taxRate: row.tax_rate,
    taxAmount: row.tax_amount,
    grandTotal: row.grand_total,
    feesTotal: Number(row.fees_total || 0),
    payableTotal: Number(row.payable_total || row.grand_total || 0),
    amountPaid: Number(row.amount_paid || 0),
    remainingBalance: Number(row.remaining_balance || 0),
    pendingPaymentTotal: Number(row.pending_payment_total || 0),
    paymentStatus: row.payment_status || 'unpaid',
    paymentStatusDisplay: row.payment_status_display || 'غير مدفوعة',
    importPayment: row.import_payment || undefined,
    receiptStatus: row.receipt_status || 'not_received',
    receiptStatusDisplay: row.receipt_status_display || undefined,
    partnerBalance: Number(row.supplier_balance || 0),
    currency: row.currency_code === 'USD' ? 'USD' : 'ILS',
    invoiceDate: row.invoice_date || undefined,
    createdAt: row.created_at,
    updatedAt: row.updated_at,
    createdBy: '',
    glPurchaseReceiptJournalId: row.journal_id_display || undefined,
    invoiceType: row.invoice_type,
    dealId: row.deal ? String(row.deal) : undefined,
    dealNumber: row.deal_ref || undefined,
    dealTitle: row.deal_title || undefined,
    supplierSnapshot: { tradeName: row.partner_name },
  };
}

/** Map frontend Invoice → SQL create/update payload */
/** وضع النموذج/القائمة قبل أول رسم لتفادي وميض القائمة عند فتح /purchase-invoices/:id */
function initialPurchaseInvoiceViewMode(): "list" | "form" {
  if (typeof window === "undefined") return "list";
  const path = (window.location.pathname.replace(/\/$/, "") || "/");
  const d = matchPath({ path: "/purchase-invoices/:invoiceId", end: true }, path);
  return (d?.params as Record<string, string>)?.invoiceId ? "form" : "list";
}

function initialInvoiceRouteLoading(): boolean {
  if (typeof window === "undefined") return false;
  const path = (window.location.pathname.replace(/\/$/, "") || "/");
  const d = matchPath({ path: "/purchase-invoices/:invoiceId", end: true }, path);
  const id = (d?.params as Record<string, string>)?.invoiceId;
  return !!id && id !== "new" && Number(id) > 0;
}

function invoiceToSqlPayload(inv: Partial<Invoice>): Partial<PurchaseInvoiceDto> {
  const partnerId = Number(String(inv.supplierId || '').trim());
  return {
    invoice_number: inv.invoiceNumber || undefined,
    invoice_name: inv.invoiceName || null,
    invoice_date: inv.invoiceDate || null,
    partner: Number.isFinite(partnerId) && partnerId > 0 ? partnerId : undefined as any,
    deal: inv.dealId ? Number(inv.dealId) : null,
    shipment: inv.shipment ? Number(inv.shipment) : null,
    clearance: inv.clearanceId ? Number(inv.clearanceId) : null,
    subtotal: roundSqlMoney2(inv.subtotal ?? 0),
    discount_amount: roundSqlMoney2(inv.discountAmount ?? 0),
    tax_rate: roundSqlMoney4(inv.taxRate ?? 0),
    tax_amount: roundSqlMoney2(inv.taxAmount ?? 0),
    tax_type: inv.taxType || 'percentage',
    shipping_cost: roundSqlMoney2(inv.shippingCost ?? 0),
    shipping_included: inv.shippingIncluded || false,
    grand_total: roundSqlMoney2(inv.grandTotal ?? 0),
    local_payments_json: inv.localPayments as any || null,
    conversion_metadata_json: inv.conversionMetadata as any || null,
    status: inv.status || 'draft',
    notes: inv.notes || null,
    supplier_invoice_number: inv.supplierInvoiceNumber || null,
    factory_name: inv.factoryName || null,
    items: (inv.items || []).map(item => ({
      product: item.itemId ? Number(item.itemId) || null : null,
      name: item.name,
      quantity: roundSqlMoney4(item.quantity ?? 0),
      unit_price: roundSqlMoney4(item.unitPrice ?? 0),
      total_price: roundSqlMoney2(item.totalPrice ?? 0),
      notes: item.notes || null,
      hs_code: item.hsCodePrimary || null,
      landed_unit_price_ils:
        item.landedUnitPriceIls != null
          ? roundSqlMoney4(item.landedUnitPriceIls)
          : null,
      landed_line_total_ils:
        item.landedLineTotalIls != null
          ? roundSqlMoney2(item.landedLineTotalIls)
          : null,
    })),
  };
}


export const PurchaseInvoice: React.FC<PurchaseInvoiceProps> = ({
  currentUser: propUser,
  invoiceType = 'local',
  listPath = '/purchase-invoices',
}) => {
  const currentUser = propUser || DEFAULT_USER;
  const isInternational = invoiceType === 'international';
  const navigate = useNavigate();
  const location = useLocation();

  const toast = useToast();
  const confirmDialog = useConfirm();
  const [viewMode, setViewMode] = useState<"list" | "form">(initialPurchaseInvoiceViewMode);
  const [invoices, setInvoices] = useState<Invoice[]>([]);
  const [items, setItems] = useState<Item[]>([]);
  const [suppliers, setSuppliers] = useState<Supplier[]>([]);

  const [isReadOnly, setIsReadOnly] = useState(false);

  const [currentInvoice, setCurrentInvoice] = useState<Partial<Invoice> | null>(null);
  const [loading, setLoading] = useState(() => initialPurchaseInvoiceViewMode() === 'list');
  const [refreshing, setRefreshing] = useState(false);
  const [listError, setListError] = useState<string | null>(null);
  const [listPage, setListPage] = useState(1);
  const [listTotal, setListTotal] = useState(0);
  const [listFilters, setListFilters] = useState<InvoiceListFilters>({
    search: '', status: 'all', paymentStatus: 'all', kind: 'all', dateFrom: '', dateTo: '',
  });
  const listPageSize = 50;
  /** جاري جلب فاتورة من المسار (رقم) */
  const [invoiceRouteLoading, setInvoiceRouteLoading] = useState(initialInvoiceRouteLoading);
  const [showImportModal, setShowImportModal] = useState(false);
  /** فتح مودال الاستيراد مسبق الاختيار — يصل من شاشة الاستيراد: /purchase-invoices?import_shipment=N (T12-A4) */
  const [importShipmentId, setImportShipmentId] = useState<number | null>(null);
  const [importing, setImporting] = useState(false);
  const [showPrintView, setShowPrintView] = useState(false);
  const [printInvoice, setPrintInvoice] = useState<Invoice | null>(null);
  // T4: مورّد فاتورةٍ تُطبع أُوقف بعد كتابتها غاب عن `suppliers` (نشطون) — يُجلب فرداً ليحمل الطباعة عنوانه وهاتفه.
  const heldPrintSupplierRows = useMissingPartners<Record<string, unknown> & { id: number }>(
    [printInvoice?.supplierId], suppliers,
  );
  const invoiceRouteRequestRef = useRef<string | null>(null);

  const loadInvoices = useCallback(async (options?: { feedback?: boolean; blocking?: boolean }) => {
    const blocking = options?.blocking ?? false;
    if (blocking) setLoading(true);
    else setRefreshing(true);
    setListError(null);
    try {
      const result = await purchaseInvoiceApi.listPage({
        invoice_type: invoiceType,
        page: listPage,
        page_size: listPageSize,
        search: listFilters.search.trim() || undefined,
        is_posted: listFilters.status === 'posted' ? 'true' : listFilters.status === 'draft' ? 'false' : undefined,
        payment_status: listFilters.paymentStatus === 'all' ? undefined : listFilters.paymentStatus,
        is_return: listFilters.kind === 'return' ? 'true' : listFilters.kind === 'invoice' ? 'false' : undefined,
        date_from: listFilters.dateFrom || undefined,
        date_to: listFilters.dateTo || undefined,
      });
      const mapped = result.results.map(sqlListToInvoice);
      setInvoices(mapped);
      setListTotal(result.count);
      if (options?.feedback) toast('تم تحديث قائمة فواتير الشراء.', 'success');
    } catch (e) {
      const message = e instanceof Error && e.message.trim()
        ? e.message
        : 'تعذّر تحميل فواتير الشراء. تحقق من الاتصال ثم أعد المحاولة.';
      setListError(message);
      if (options?.feedback) toast(message, 'error');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [invoiceType, listFilters, listPage, toast]);

  /* T-PAYFULL: `?pay=full` من زرّ «مدفوعة» في القائمة — يُقرأ من الرابط ويُمرَّر
     للمحرّر فيعبّئ لوحة الدفع بالمتبقّي كاملاً. الرابط ذاته يفتح في تبويب جديد،
     فلا يُحذف البارامتر: المحرّر يحرسه بـ`ref` مرّةً واحدة. */
  const payFullRequested = useMemo(
    () => new URLSearchParams(location.search).get("pay") === "full",
    [location.search],
  );

  /** مزامنة قائمة/نموذج الفاتورة مع المسار: /purchase-invoices و /purchase-invoices/:id */
  const applyLocationToView = useCallback(async () => {
    const path = location.pathname.replace(/\/$/, "") || "/";
    const listOnly = matchPath({ path: listPath, end: true }, path);
    const detail = matchPath({ path: "/purchase-invoices/:invoiceId", end: true }, path);

    if (listOnly) {
      invoiceRouteRequestRef.current = null;
      setInvoiceRouteLoading(false);
      setViewMode("list");
      setCurrentInvoice(null);
      setIsReadOnly(false);
      return;
    }

    const pathId = (detail?.params as Record<string, string>)?.invoiceId;
    if (pathId) {
      if (pathId === "new") {
        invoiceRouteRequestRef.current = null;
        setInvoiceRouteLoading(false);
        setCurrentInvoice(null);
        setIsReadOnly(false);
        setViewMode("form");
        return;
      }
      const numId = Number(pathId);
      if (!Number.isFinite(numId) || numId <= 0) {
        setInvoiceRouteLoading(false);
        navigate(listPath, { replace: true });
        return;
      }
      const sp = new URLSearchParams(location.search);
      const readOnly = sp.get("mode") === "view";
      if (String(numId) === String(currentInvoice?.id)) {
        setIsReadOnly(readOnly);
        setViewMode("form");
        setInvoiceRouteLoading(false);
        return;
      }
      const requestKey = `${numId}:${readOnly ? 'view' : 'edit'}`;
      if (invoiceRouteRequestRef.current === requestKey) return;
      invoiceRouteRequestRef.current = requestKey;
      setInvoiceRouteLoading(true);
      try {
        const full = await purchaseInvoiceApi.get(numId);
        setCurrentInvoice(mapPurchaseInvoiceDtoToInvoice(full));
        setIsReadOnly(readOnly);
        setViewMode("form");
      } catch (e) {
        invoiceRouteRequestRef.current = null;
        const detail = e instanceof Error && e.message.trim() ? ` ${e.message}` : '';
        toast(`تعذّر تحميل تفاصيل فاتورة الشراء.${detail}`, 'error');
        navigate(listPath, { replace: true });
      } finally {
        setInvoiceRouteLoading(false);
      }
    }
  }, [location.pathname, location.search, navigate, currentInvoice?.id, listPath, toast]);

  useEffect(() => {
    const path = location.pathname.replace(/\/$/, "") || "/";
    if (!matchPath({ path: listPath, end: true }, path)) {
      setLoading(false);
      return;
    }
    const timer = window.setTimeout(() => { void loadInvoices(); }, 250);
    return () => window.clearTimeout(timer);
  }, [listPath, loadInvoices, location.pathname]);

  useEffect(() => {
    const unsubItems = itemsService.subscribeToItems(setItems);
    const unsubSuppliers = suppliersService.subscribeToSuppliers(setSuppliers);
    return () => {
      unsubItems();
      unsubSuppliers();
    };
  }, []);

  useEffect(() => {
    void applyLocationToView();
  }, [applyLocationToView]);

  useEffect(() => {
    const sp = new URLSearchParams(location.search);
    const sid = Number(sp.get("import_shipment"));
    if (Number.isFinite(sid) && sid > 0) {
      setImportShipmentId(sid);
      setShowImportModal(true);
      // إزالة البارامتر حتى لا يُعاد فتح المودال عند كل تنقّل
      sp.delete("import_shipment");
      navigate({ pathname: location.pathname, search: sp.toString() }, { replace: true });
    }
  }, [location.search, location.pathname, navigate]);

  // --- Handlers ---
  const handleCreateNew = () => {
    openInNewTab("/purchase-invoices/new");
  };

  /** قائمة الفواتير لا تتضمن البنود — نجلب التفاصيل من الـ API عند الفتح */
  const handleEdit = (invoice: Invoice) => {
    openInNewTab(`/purchase-invoices/${invoice.id}`);
  };

  const handleView = (invoice: Invoice) => {
    openInNewTab(`/purchase-invoices/${invoice.id}?mode=view`);
  };

  const handlePrint = async (invoice: Invoice) => {
    try {
      const full = await purchaseInvoiceApi.get(Number(invoice.id));
      setPrintInvoice(mapPurchaseInvoiceDtoToInvoice(full));
      setShowPrintView(true);
    } catch (e) {
      // console suppressed
      toast('تعذّر تحميل الفاتورة للطباعة.', 'error');
    }
  };

  const handleDelete = async (id: string) => {
    try {
      await purchaseInvoiceApi.delete(Number(id));
      await loadInvoices();
    } catch (error) {
      // console suppressed
      toast("حدث خطأ أثناء محاولة حذف الفاتورة.", "error");
    }
  };

  // في ملف PurchaseInvoice.tsx

  // داخل ملف PurchaseInvoice.tsx

  // داخل ملف PurchaseInvoice.tsx

  const handleConvertToDeal = async (invoice: Invoice) => {
    const isConfirmed = await confirmDialog({
      title: "تحويل إلى صفقة",
      message: `هل تريد تحويل الفاتورة رقم (${invoice.invoiceNumber}) إلى صفقة شراء؟\n\nسيتم نقل بيانات المنتجات والمورد فقط (لن يتم نقل الصور أو المرفقات).`,
      danger: false,
      confirmText: "تحويل",
    });
    if (!isConfirmed) return;

    try {
      let inv = invoice;
      if (!inv.items?.length) {
        inv = mapPurchaseInvoiceDtoToInvoice(await purchaseInvoiceApi.get(Number(invoice.id)));
      }

      // 🟢 تم حذف منطق تجميع الصور والملفات (collectedImages / collectedPdfs)

      // 1. تجهيز بيانات الصفقة
      const dealData: any = {
        // --- البيانات الأساسية ---
        supplierId: inv.supplierId,
        factoryName: inv.factoryName || (suppliers.find(s => s.id === inv.supplierId)?.tradeName || "مورد غير محدد"),

        // معلومات الفاتورة
        originalOfferNumber: inv.invoiceName || "",
        supplierInvoiceNumber: inv.supplierInvoiceNumber || "",
        internalNotes: inv.notes || "",
        alibabaOrderLink: inv.alibabaOrderLink || inv.dealInfo?.alibabaOrderLink || "",

        // التاريخ
        dealDate: inv.invoiceDate || new Date().toISOString().split('T')[0],

        // إلغاء خطة الدفع
        installments: [],
        installmentPlanEnabled: false,

        // 🟢 تم حذف حقول الصور والمرفقات من هنا (quoteImages, quotePdfs...)

        // المنتجات
        items: inv.items.map(item => ({
          id: crypto.randomUUID(),
          itemId: item.itemId,
          name: item.name,
          categoryId: item.categoryId,
          categoryName: item.categoryName,
          // قص النصوص الطويلة جداً احتياطياً لتجنب تجاوز الحجم
          specifications: (item.specifications || "").substring(0, 500),
          hsCodePrimary: item.hsCodePrimary,

          // 🟢 تقليل بيانات الصور داخل المنتجات: نأخذ فقط أول صورة كرابط نصي، ونتجاهل المصفوفة الكاملة إذا كانت ضخمة
          imageUrls: item.imageUrls && item.imageUrls.length > 0 ? [item.imageUrls[0]] : [],

          quantity: item.quantity,
          unitPrice: item.unitPrice,
          totalPrice: item.totalPrice,
          factoryImageUrl: item.imageUrls?.[0],
          notes: `نُقلت من الفاتورة رقم: ${inv.invoiceNumber}`
        })),

        // المالية
        totalAmount: inv.grandTotal || 0,
        subtotal: inv.subtotal || 0,
        discountAmount: inv.discountAmount || 0,
        taxRate: inv.taxRate || 0,
        taxAmount: inv.taxAmount || 0,
        taxType: inv.taxType || 'percentage',
        shippingCost: inv.shippingCost || 0,
        shippingIncluded: inv.shippingIncluded || false,

        // الشحن
        shippingMethod: inv.dealInfo?.shippingMethod || '',
        totalWeight: inv.totalWeight || 0,
        totalVolume: inv.totalVolume || 0,

        // الحالة
        status: 'initial',
        invoiceId: inv.id,
        hasHistoricalInvoice: true,
      };

      // 2. إنشاء الصفقة
      const dealId = await dealsService.createDeal(dealData);

      // 🟢 تم حذف إضافة النشاط الخاص بنقل الملفات

      toast("تم تحويل الفاتورة إلى صفقة بنجاح!", "success");

    } catch (e: any) {
      // console suppressed
      if (e.message && e.message.includes('exceeds the maximum allowed size')) {
        toast("لا يزال حجم البيانات كبيراً جداً. يبدو أن الفاتورة تحتوي على عدد كبير جداً من المنتجات أو نصوص طويلة جداً.", "error");
      } else {
        toast(`حدث خطأ أثناء عملية التحويل: ${e.message}`, "error");
      }
    }
  };

  const handleImportFromClearance = async (
    ctx: ShipmentImportContext,
    meta?: { createdCount: number }
  ) => {
    setImporting(true);
    try {
      const minRoute =
        ctx.shippingType === "air" ? "arrived_airport" : "arrived_port";
      const nextRoute = advanceShipmentRouteAtLeast(
        ctx.currentRouteStatus,
        minRoute,
        ctx.shippingType
      );
      try {
        await shipmentsService.patchShipmentRoute(
          ctx.shipmentId,
          nextRoute,
          ctx.shippingType
        );
      } catch (e) {
        console.warn("تعذّر تحديث مسار الشحنة في SQL:", e);
      }

      await Promise.all(
        ctx.dealIds.map(async (did) => {
          try {
            const d = await dealsService.getDeal(did);
            if (d.shippingWorkflowStatus === "sw_released") return;
            await dealsService.patchShippingWorkflow(did, "sw_wait_clearance");
          } catch (e) {
            console.warn("تعذّر تحديث مرحلة الشحن للصفقة", did, e);
          }
        })
      );

      await loadInvoices();
      const n = meta?.createdCount ?? 0;
      toast(
        n > 0
          ? `تم استيراد وتحويل ${n} فاتورة بنجاح!`
          : "تم تحديث المسارات بعد الاستيراد.",
        "success"
      );
    } catch (error) {
      // console suppressed
      toast("حدث خطأ أثناء استيراد الفواتير", "error");
    } finally {
      setImporting(false);
    }
  };

  const handleExitForm = () => {
    navigate("/purchase-invoices");
  };

  if (loading || invoiceRouteLoading) {
    return (
      <div className="flex items-center justify-center min-h-[500px]">
        <Loader2 className="w-8 h-8 text-[var(--color-primary)] animate-spin" />
        <span className="mr-3 text-[var(--color-text-muted)]">
          {invoiceRouteLoading ? "جاري تحميل الفاتورة..." : "جاري تحميل الفواتير..."}
        </span>
      </div>
    );
  }

  if (viewMode === 'list' && listError) {
    return (
      <div className="min-h-[500px] bg-[var(--color-surface-2)]">
        <KitErrorState
          message={listError}
          onRetry={() => void loadInvoices({ blocking: true })}
        />
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-[var(--color-surface-2)] pb-10">

      {/* Content */}
      <div className="w-full">
        {viewMode === 'list' ? (
          <>
            {refreshing && (
              <div role="status" aria-live="polite" className="px-3 py-2 text-center text-sm text-[var(--color-text-muted)]">
                جاري تحديث فواتير الشراء…
              </div>
            )}
            <InvoiceList
              invoices={invoices}
              onEdit={handleEdit}
              onView={handleView}
              onPrint={handlePrint}
              onDelete={handleDelete}
              items={items}
              suppliers={suppliers}
              onConvertToDeal={handleConvertToDeal}
              onCreateNew={handleCreateNew}
              onImport={isInternational ? () => setShowImportModal(true) : undefined}
              isInternational={isInternational}
              onRefresh={() => void loadInvoices({ feedback: true })}
              page={listPage}
              pageSize={listPageSize}
              total={listTotal}
              onPageChange={setListPage}
              onFiltersChange={(filters) => { setListFilters(filters); setListPage(1); }}
            />
          </>
        ) : (
          <>
            <InvoiceForm
              invoice={currentInvoice}
              currentUser={currentUser}
              onCancel={handleExitForm}
              readOnly={isReadOnly}
              onSave={({ id }) => {
                void loadInvoices();
                if (location.pathname.endsWith("/new")) {
                  navigate(`/purchase-invoices/${id}`, { replace: true });
                }
              }}
              allDbItems={items}
              autoFillPayFull={payFullRequested}
            />
            {/* M2: لوحة المحاسبة والحركات المالية أصبحت تبويبات داخل المحرر
                (single editor + inline accounting) — توحيداً مع شاشة المبيعات. */}
          </>
        )}
      </div>

      {showImportModal && (
        <ClearanceImportModal
          isOpen={showImportModal}
          onClose={() => { setShowImportModal(false); setImportShipmentId(null); }}
          onImport={handleImportFromClearance}
          currentUser={currentUser}
          initialShipmentId={importShipmentId}
        />
      )}

      {showPrintView && printInvoice && (
        <InvoicePrintView
          invoice={printInvoice}
          currentUser={currentUser}
          supplier={suppliers.find(s => s.id === printInvoice.supplierId)
            ?? heldPrintSupplierRows
              .map(p => suppliersService._mapPartnerToSupplier(p))
              .find(s => s.id === printInvoice.supplierId)}
          onClose={() => {
            setShowPrintView(false);
            setPrintInvoice(null);
          }}
          onEdit={() => {
            setShowPrintView(false);
            handleEdit(printInvoice);
          }}
        />
      )}
    </div>
  );
};
