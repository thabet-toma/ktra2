import type { ImportPaymentBreakdown } from "../utils/importPayment";

export interface PurchaseInvoiceItemDto {
  id?: number;
  product?: number | null;
  product_name?: string | null;
  /** T4: المنتج أُوقف بعد كتابة البند. غائبٌ = نشط. */
  product_is_active?: boolean;
  name: string;
  quantity: number;
  received_quantity?: number;
  /** T-RECVIS: الباقي على البند (الكمية − المستلَم) — يحسبه الخادم لا الشاشة. */
  remaining_quantity?: string;
  unit_price: number;
  total_price: number;
  notes?: string | null;
  hs_code?: string | null;
  warehouse?: string | null;
  landed_unit_price_ils?: number | null;
  landed_line_total_ils?: number | null;
  expense_account?: number | null;
  expense_account_code?: string | null;
  expense_account_name?: string | null;
  /** T-SERIAL: أرقام وحدات البند (نيّة على البند؛ الوحدات تُنشأ عند الاستلام). */
  serials?: string[] | null;
  /** PRET-M6d: البند الأصلي الذي يرجعه سطر المرتجع (تحسب به الواجهة Y). */
  return_of_item?: number | null;
  /** #235: امتدادات الوحدات المرخَّصة على البند — تُقرأ بمفتاح الامتداد. */
  extensions?: {
    manufacturer_warranty?: {
      manufacturer_warrantor: number | null;
      manufacturer_months: number;
      supplier_months: number | null;
    };
  } | null;
}

export type ReceiptStatus =
  | "not_received"
  | "partially_received"
  | "received";

/**
 * T-RECVIS: ملخّص استلام الفاتورة — «استُلم X من Y — باقي Z».
 *
 * الكميات نصوص (Decimal بدقّة أربع خانات لا يُسلسَل float بأمانة)، والعدّان
 * أعدادٌ صحيحة. تعدّ المنتجات المخزنية وحدها — بند الخدمة لا يدخل مستودعاً.
 */
export interface ReceiptProgressDto {
  ordered: string;
  received: string;
  remaining: string;
  lines_total: number;
  lines_remaining: number;
}

export interface PurchaseInvoiceFeeDto {
  id?: number;
  description: string;
  amount: number;
  calculation_type?: "amount" | "percentage";
  calculation_value?: number;
  percentage_basis?: "goods" | "after_main_vat";
  expense_account: number;
  expense_account_code?: string | null;
  expense_account_name?: string | null;
  expense_account_type?: string | null;
  capitalize_to_inventory?: boolean;
  is_taxable?: boolean;
  credit_partner?: number | null;
  credit_partner_name?: string | null;
  credit_account?: number | null;
  credit_account_code?: string | null;
  credit_account_name?: string | null;
}

export interface PurchaseInvoiceListDto {
  id: number;
  invoice_number: string;
  invoice_name?: string | null;
  invoice_date?: string | null;
  invoice_type?: "local" | "international";
  partner: number;
  partner_name: string;
  deal?: number | null;
  deal_ref?: string | null;
  /** اسم الصفقة المحوَّلة (من قائمة الصفقات) */
  deal_title?: string | null;
  shipment?: number | null;
  shipment_number?: string | null;
  shipment_name?: string | null;
  /** «SH-0017 — شحنة رقع» من الخادم (`shipment.display_label`). */
  shipment_label?: string | null;
  clearance?: number | null;
  currency?: number | null;
  currency_code?: string | null;
  exchange_rate: number;
  subtotal: number;
  discount_amount: number;
  tax_rate: number;
  tax_amount: number;
  grand_total: number;
  fees_total?: string;
  payable_total?: string;
  amount_paid?: string;
  remaining_balance?: string;
  /** T-INTENT: دفعة مرفقة بمسودة لم تُرحَّل بعد — تُعرَض ولا تدخل «المدفوع». */
  pending_payment_total?: string;
  payment_status?: "paid" | "partially_paid" | "unpaid";
  payment_status_display?: string;
  /** 3ب: الفاتورة الدولية — تكاليفها الأربع مقابل دفعاتها الأربع (None لغيرها). */
  import_payment?: ImportPaymentBreakdown | null;
  /** T-DUE: الاستحقاق والتأخّر — التأخّر بُعدٌ فوق حالة الدفع لا قيمةٌ فيها. */
  due_date?: string | null;
  payment_terms_days?: number | null;
  is_overdue?: boolean;
  days_overdue?: number;
  supplier_balance?: string;
  status: string;
  status_display: string;
  receipt_status?: ReceiptStatus;
  receipt_status_display?: string;
  is_posted: boolean;
  is_return?: boolean;
  /** PRET-M6c: وضع المرتجع — `invoice` ماليّ، `legacy_combined` المسار القديم. */
  return_mode?: "invoice" | "legacy_combined";
  /** PRET-M6c: إخراج الكمية المستلمة تلقائياً عند ترحيل مرتجع الفاتورة. */
  ship_goods_on_post?: boolean;
  journal_id_display?: number | null;
  /** صفقة أرشيف: ترحيل الفاتورة ممنوع (قيد LOGISTICS_DEAL حيّ) — للاطلاع فقط. */
  is_archive_locked?: boolean;
  archive_lock_reason?: string | null;
  items_count: number;
  created_at: string;
  updated_at: string;
}

export interface PurchaseInvoiceChequeDto {
  id: number;
  cheque_number: string;
  bank_name?: string | null;
  amount: string;
  status: string;
  direction: string;
  due_date?: string | null;
}

export interface PurchaseInvoiceDto {
  id?: number;
  invoice_number?: string;
  invoice_name?: string | null;
  invoice_date?: string | null;
  partner: number;
  partner_name?: string;
  /** T4: المورّد أُوقف بعد كتابة الفاتورة. غائبٌ = نشط. */
  partner_is_active?: boolean;
  deal?: number | null;
  deal_ref?: string | null;
  /** اسم الصفقة المحوَّلة (من قائمة الصفقات) */
  deal_title?: string | null;
  shipment?: number | null;
  shipment_number?: string | null;
  shipment_name?: string | null;
  shipment_label?: string | null;
  clearance?: number | null;
  /** T-PLINEAGE: المستند الذي وُلدت منه الفاتورة (عرض سعر أو طلبية شراء). */
  source_document?: {
    kind: "order" | "quotation";
    id: number;
    number: string;
    origin_kind?: "quotation" | null;
    origin_id?: number | null;
    origin_number?: string | null;
  } | null;
  currency?: number | null;
  currency_code?: string | null;
  exchange_rate?: number;
  subtotal: number;
  discount_amount?: number;
  tax_rate?: number;
  tax_amount?: number;
  tax_type?: "percentage" | "amount";
  shipping_cost?: number;
  shipping_included?: boolean;
  grand_total: number;
  invoice_type?: "local" | "international";
  fees_total?: string;
  payable_total?: string;
  /** أساس دفع المورد — للمسودة الدولية حصّته التي سيدائنه بها الترحيل. */
  supplier_payable_total?: string;
  local_payments_json?: Record<string, unknown> | null;
  conversion_metadata_json?: Record<string, unknown> | null;
  status: string;
  status_display?: string;
  receipt_status?: ReceiptStatus;
  receipt_status_display?: string;
  /** T-RECVIS: ملخّص الاستلام — على قراءة الفاتورة الكاملة فقط لا على القائمة. */
  receipt_progress?: ReceiptProgressDto;
  is_local?: boolean;
  // task16 C10: حالة الدفع + المبلغ المدفوع + المتبقي (محسوبة في الخادم)
  amount_paid?: string;
  remaining_balance?: string;
  /** PRET-M6f2: ملخّص المرتجعات على الفاتورة الأصلية (نصوص عشرية من الخادم). */
  returns_total?: string;
  net_payable?: string;
  returns_allocated?: string;
  due_from_supplier?: string;
  refunded_total?: string;
  /** T-INTENT: دفعة مرفقة بمسودة لم تُرحَّل بعد — تُعرَض ولا تدخل «المدفوع». */
  pending_payment_total?: string;
  /** شيكات الفاتورة — المسودة منها نيّةُ دفعٍ لم تدخل الدفاتر. */
  cheques?: PurchaseInvoiceChequeDto[];
  /** T-INTENT: نيّة الدفع النقدي المحفوظة على المسودة وحسابها (قراءة فقط). */
  readonly attached_cash_amount?: string;
  readonly attached_cash_account?: number | null;
  payment_status?: "paid" | "partially_paid" | "unpaid";
  payment_status_display?: string;
  /** 3ب: الفاتورة الدولية — تكاليفها الأربع مقابل دفعاتها الأربع (None لغيرها). */
  import_payment?: ImportPaymentBreakdown | null;
  /** T-DUE: الاستحقاق والتأخّر — التأخّر بُعدٌ فوق حالة الدفع لا قيمةٌ فيها. */
  due_date?: string | null;
  payment_terms_days?: number | null;
  is_overdue?: boolean;
  days_overdue?: number;
  supplier_balance_current?: string;
  supplier_balance_before_invoice?: string;
  supplier_balance_after_invoice?: string;
  payment_details?: Array<{
    source: "supplier_payment" | "purchase_invoice_payment";
    id: number;
    payment_date: string;
    amount: string;
    currency_code: string;
    exchange_rate: string;
    cash_or_bank_account_name?: string | null;
    is_posted: boolean;
    journal: number | null;
    notes?: string;
  }>;
  notes?: string | null;
  supplier_invoice_number?: string | null;
  factory_name?: string | null;
  is_posted?: boolean;
  /** صفقة أرشيف: ترحيل الفاتورة ممنوع (قيد LOGISTICS_DEAL حيّ) — للاطلاع فقط. */
  is_archive_locked?: boolean;
  archive_lock_reason?: string | null;
  // W7a: هوية مستند المرجع.
  is_return?: boolean;
  original_invoice?: number | null;
  original_invoice_number?: string | null;
  /** PRET-M6c: وضع المرتجع — يرسله الخادم في التفاصيل أيضاً. */
  return_mode?: "invoice" | "legacy_combined";
  /** PRET-M6c: هل يُخرج الترحيل الكمية المستلمة تلقائياً بمرتجع إرسالية؟ */
  ship_goods_on_post?: boolean;
  journal?: number | null;
  journal_id_display?: number | null;
  firestore_id?: string | null;
  items: PurchaseInvoiceItemDto[];
  fees?: PurchaseInvoiceFeeDto[];
  payment_type?: "credit" | "cash";
  cash_or_bank_account?: number | null;
  cash_or_bank_account_name?: string | null;
  cash_or_bank_account_code?: string | null;
  created_at?: string;
  updated_at?: string;
  created_by?: number | null;
  // W7c: مرفقات الفاتورة/المرجع (صور + PDF) — قراءة من الخادم، تُرسل عند الحفظ.
  quote_images?: string[];
  quote_pdfs?: { name: string; url: string; size: number; type: string }[];
}
