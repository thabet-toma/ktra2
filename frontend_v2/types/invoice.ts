import { DealStatus, DealStatusHistoryEntry, DealActivity } from './deal';
import type { ImportPaymentBreakdown } from "../utils/importPayment";
import type { PurchaseLineWarrantyValue } from "../utils/warranty";

/** سطر ضمن «بند الضرائب والرسوم» على فاتورة الشيكل */
export interface TaxesAndFeesLine {
    id: string;
    label: string;
    /** مبلغ بالشيكل، أو قيمة النسبة إن كان entryType = percentage */
    amount: number;
    /** قيمة ثابتة (₪) أو نسبة من أساس الضريبة (مجموع البضاعة − خصم ± شحن الفاتورة إن وُجد) */
    entryType?: "amount" | "percentage";
    /**
     * عند entryType = percentage: أساس النسبة.
     * goods (افتراضي): من أساس البضاعة الخاضع لض.ق.م.
     * after_main_vat: من (الأساس + مبلغ ض.ق.م الفاتورة) — مثل رسوم كترا بعد الضريبة.
     */
    percentageBasis?: "goods" | "after_main_vat";
}

export interface PurchaseInvoiceFeeLine {
    id?: string;
    description: string;
    amount: number;
    calculationType?: "amount" | "percentage";
    calculationValue?: number;
    percentageBasis?: "goods" | "after_main_vat";
    expenseAccountId: number | null;
    expenseAccountCode?: string;
    expenseAccountName?: string;
    capitalizeToInventory: boolean;
    /** «ضمن أساس الضريبة»: مبلغه يُضاف لأساس ضريبة الفاتورة (`vatBaseFeesIls`). */
    isTaxable: boolean;
    /** الطرف الدائن: جهة أو حساب — فارغان = المورد. يُدائَن لجهته لا للمورد. */
    creditPartnerId?: number | null;
    creditPartnerName?: string;
    creditAccountId?: number | null;
    creditAccountCode?: string;
    creditAccountName?: string;
}

export interface LocalPayments {
    customsClearanceFees?: number;
    customsDuties?: number;
    portFees?: number;
    /** قديم: شحن محلي؛ يُفضَّل تسجيل الشحن من شاشة التخليص الجمركي */
    internalShippingFees?: number;
    palestinianTaxCustoms?: number;
    /** قديم: مبلغ واحد؛ يُستبدل بـ taxesAndFeesLines عند التحرير من الواجهة */
    extraTaxesFees?: number;
    /** بنود متعددة «بند الضرائب والرسوم» (ILS) — تُجمع وتُوزَّع مع ض.ق.م على الأسطر */
    taxesAndFeesLines?: TaxesAndFeesLine[];
    lumpSumAmount?: number;
    includedInPrice?: boolean;
    calculationMethod?: 'detailed' | 'lump_sum';
}

export interface InvoiceInstallment {
    id: string;
    installmentNumber: number;
    amount: number;
    status: 'unpaid' | 'paid';
    notes?: string;
    dueDate?: string;
    bankSlipUrl?: string;
    paymentDate?: string;
}

export interface InvoiceItem {
    /** مفتاح الصفّ في الشاشة — uuid للبند الجديد، لا يصلح معرّفاً للخادم. */
    id: string;
    /** معرّف البند على الخادم إن كان محفوظاً — به يُطابَق البند عند التعديل
     *  فتبقى كميته المستلَمة وسطر إرساليته. غيابه = بندٌ جديد. */
    serverId?: number;
    itemId: string;
    name: string;
    categoryId: string;
    categoryName: string;
    specifications: string;
    imageUrls: string[];
    hsCodePrimary?: string;
    quantity: number;
    /** T-RECVIS: ما وصل فعلاً للمخزن من هذا البند (من الخادم، لا يُحرَّر). */
    receivedQuantity?: number;
    /** T-RECVIS: الباقي = الكمية − المستلَم، محسوباً على الخادم لا هنا. */
    remainingQuantity?: number;
    unitPrice: number;
    totalPrice: number;
    modelNumber?: string;
    factoryImageUrl?: string;
    notes?: string;
    /** تكلفة الوحدة النهائية بالشيقل (بضاعة + حصة شحن/تخليص موزّعة) */
    landedUnitPriceIls?: number;
    /** إجمالي السطر بالشيقل شامل التوزيع */
    landedLineTotalIls?: number;
    /** T-SERIAL: أرقام وحدات هذا البند — تُجسَّد في المخزن عند الاستلام. */
    serials?: string[];
    /** #235: كفالة المصنع على السطر — غيابها = السياسة (لا صفّ على الخادم). */
    manufacturerWarranty?: PurchaseLineWarrantyValue;
    /** T4: المنتج موقوف كما وصل البند من الخادم. يسقط حين يُستبدل المنتج (البند يُبنى من جديد). */
    productIsActive?: boolean;
}

/** مصدر استيراد الفاتورة من تخليص + شحنة (نفس منطق ربط الصفقات بالشحنة) */
export interface InvoiceImportLogistics {
    shipmentId: string;
    shipmentNumber?: string;
    shipmentName?: string | null;
    /** «SH-0017 — شحنة رقع» من الخادم — لا يُركَّب في الواجهة. */
    shipmentLabel?: string | null;
    clearanceId: number;
    clearanceDeclaration?: string | null;
    brokerName?: string | null;
}

export interface DealInvoiceInfo {
    dealId?: string;
    dealNumber?: string;
    originalStatus?: DealStatus;
    shippingMethod?: string;
    shippingCost?: number;
    shippingIncluded?: boolean;
    deliveryDays?: number;
    productionDays?: number;
    alibabaOrderLink?: string;
    internalNotes?: string;
    dealDate?: string;
    firstPaymentDate?: string;
    startedProductionAt?: string;
    completedAt?: string;
    statusHistory?: DealStatusHistoryEntry[];
    activityLog?: DealActivity[];
    createdBy: string;
    updatedBy?: string;
    createdAt?: string;
    updatedAt?: string;
    supplierSnapshot?: {
        tradeName: string;
        alias?: string;
        phone?: string;
        email?: string;
        address?: string;
        salesRepName?: string;
        salesRepPhone?: string;
    };
    warrantyDuration?: number;
    certificates?: string;
    paymentMethod?: string;
    shipmentNotes?: string;
    totalWeight?: number;
    totalVolume?: number;
    quoteImages?: string[];
    quotePdfs?: {
        name: string;
        url: string;
        size: number;
        type: string;
    }[];
}

export interface Invoice {
    id: string;
    serialNumber: string;
    invoiceNumber: string;
    invoiceName?: string;
    supplierId: string;
    /** T4: المورّد موقوف كما وصلت الفاتورة من الخادم (`partner_is_active`). */
    supplierIsActive?: boolean;
    factoryName?: string;
    factoryEmail?: string;
    factoryPhone?: string;
    factoryWebsite?: string;
    factoryAddress?: string;
    salesRepName?: string;
    salesRepWechat?: string;
    salesRepPhone?: string;
    notes?: string;
    totalWeight?: number;
    totalVolume?: number;
    shippingCost?: number;
    shippingIncluded?: boolean;
    localPayments?: LocalPayments;
    supplierInvoiceNumber?: string;
    alibabaOrderLink?: string;
    invoiceLink?: string;
    items: InvoiceItem[];
    status: 'incomplete' | 'completed' | 'deposit_paid' | 'archived' | 'historical' | 'partially_paid' | 'fully_paid';
    subtotal?: number;
    discountAmount?: number;
    taxRate?: number;
    taxAmount?: number;
    taxType?: 'percentage' | 'amount';
    grandTotal?: number;
    /** يُعبأ عند الاستيراد من تخليص جمركي — يربط الفاتورة بالشحنة والتخليص */
    importLogistics?: InvoiceImportLogistics;
    conversionMetadata?: {
        dealEffectiveRate: number;
        shipmentEffectiveRate: number;
        internalShippingUsd: number;
        globalShippingUsd: number;
        extraCostsUsd: number;
        totalUsd: number;
        remainingBalanceRate: number;
        dealPaidIls?: number;
        dealUnpaidUsd?: number;
        dealTotalIls?: number;
        shipmentPaidIls?: number;
        shipmentUnpaidUsd?: number;
        shipmentTotalIls?: number;
        /** 0–1: حصة صفقة من مجموع totalAmount لصفقات الشحنة — تخليص ونقل من التخليص */
        dealShareByDealsValue?: number;
        /** 0–1: حصة الصفقة من حجم/وزن صفقات الشحنة — شحن دولي فقط */
        dealShareByVolume?: number;
        /** مجموع totalAmount (USD) لصفقات الشحنة عند التوزيع */
        shipmentDealsTotalUsd?: number;
        /** totalAmount لهذه الصفقة كما دخل في حساب النسبة */
        dealThisTotalUsdForShare?: number;
        dealShareOfShipment?: number;
        dealShipmentAllocatedIls?: number;
        /** @deprecated استخدم dealShareByDealsValue — يُعبأ بنفس النسبة للتوافق */
        dealShareOfClearanceVolume?: number;
        dealClearanceAllocatedIls?: number;
        clearancePaymentsTotalIls?: number;
        /** حوض التخليص بالشيقل الذي ضُرب في النسبة (قد يساوي دفعات أو بنود حسب المصدر) */
        clearancePoolIls?: number;
        /** من الخادم: cost_lines | payments */
        clearanceCostBasis?: string;
        /** مجموع بنود التخليص بالشيقل (للمقارنة عند اختلافها عن الدفعات) */
        costLinesTotalIls?: number;
        /** حصة الصفقة من شحن على التخليص خارج حصة الجمارك: «شحن محلي» و/أو «دفعة الشحن (الناقل)» في cost_lines */
        dealLocalShippingFromClearanceIls?: number;
        /** مجموع أسطر الشحن المحلي في التخليص قبل ضرب نسبة الصفقة */
        clearanceLocalShippingLinesTotalIls?: number;
        dealLocalTransportIls?: number;
        localTransportTotalIls?: number;
        localTransportSource?: string;
        localTransportAllocationBasis?: string;
        allocationMethod?: string;
        /** من الخادم: شحن دولي بالحجم ووزن التخليص بالقيمة — غيابه = فاتورة قبل فصل النسب */
        dualShareAllocations?: boolean;
        /** مجموع عمولات/تكاليف تحويل الدفعات المنفّذة بالشيكل (من transfer_cost × usd_to_ils) */
        dealTransferCommissionsIls?: number;
        /** جزء من دفعات الصفقة فقط */
        dealTransferCommissionsFromDealPaymentsIls?: number;
        /** مجموع عمولات دفعات شحن الشحنة (قبل التوزيع على الصفقات) */
        shipmentTransferCommissionsTotalIls?: number;
        /** حصة هذه الصفقة من عمولات دفعات الشحنة (× نسبة الحجم/الوزن مثل الشحن الدولي) */
        dealTransferCommissionsFromShipmentShareIls?: number;
    };
    currency?: 'USD' | 'ILS';
    /** رمز عملة الفاتورة الحقيقي من الخادم (`currency_code`) — قد تكون غير USD/ILS. */
    currencyCode?: string;
    /** سعر صرف الفاتورة لعملة غير الشيكل (نص كما يكتبه المستخدم أو يعيده الخادم). */
    exchangeRate?: number | string;
    imageUrls?: string[];
    quoteImages?: string[];
    quotePdfs?: {
        name: string;
        url: string;
        size: number;
        type: string;
    }[];
    isHistorical?: boolean;
    dealId?: string;
    dealNumber?: string;
    /** اسم الصفقة المحوَّلة إلى هذه الفاتورة (للعرض في القائمة) */
    dealTitle?: string;
    installments?: InvoiceInstallment[];
    installmentPlanEnabled?: boolean;
    dealInfo?: DealInvoiceInfo;
    supplierSnapshot?: {
        tradeName?: string;
        alias?: string;
        address?: string;
        salesRepName?: string;
        salesRepPhone?: string;
    };
    invoiceDate?: string;
    createdAt: string;
    updatedAt: string;
    createdBy: string;
    supplierLogoUrl?: string;
    /** معرف قيد استلام المخزون في SQL بعد الترحيل التلقائي */
    glPurchaseReceiptJournalId?: number;
    /** FK شحنة SQL */
    shipment?: string;
    /** «SH-0017 — شحنة رقع» من الخادم (`shipment_label`). */
    shipmentLabel?: string;
    /** FK تخليص SQL */
    clearanceId?: string;
    /** فاتورة شراء SQL مرحّلة إلى المحاسبة — لا يُعاد حساب التكلفة الأرضية تلقائياً */
    isPosted?: boolean;
    /** صفقة أرشيف: الترحيل ممنوع والفاتورة للاطلاع فقط؛ السبب للتلميح. */
    isArchiveLocked?: boolean;
    archiveLockReason?: string;
    /** مرجع شراء (إرجاع بضاعة للمورد) بدل فاتورة شراء عادية. */
    isReturn?: boolean;
    /** PRET-M6c: وضع المرتجع — `invoice` ماليّ، `legacy_combined` قديم مجمّع. */
    returnMode?: 'invoice' | 'legacy_combined';
    /** PRET-M6c: إخراج الكمية المستلمة تلقائياً عند ترحيل المرتجع. */
    shipGoodsOnPost?: boolean;
    /** رقم الفاتورة الأصلية المرتبطة بالمرجع (W7a). */
    originalInvoiceId?: string;
    originalInvoiceNumber?: string;
    /** T-PLINEAGE: المستند الذي وُلدت منه الفاتورة (عرض سعر أو طلبية شراء). */
    sourceDocument?: {
        kind: 'order' | 'quotation';
        id: number;
        number: string;
        originKind?: 'quotation' | null;
        originId?: number | null;
        originNumber?: string | null;
    };
    /** ضرائب ورسوم إضافية مهيكلة تُرحّل فوق إجمالي الفاتورة الأساسي. */
    fees?: PurchaseInvoiceFeeLine[];
    feesTotal?: number;
    payableTotal?: number;
    /** أساس دفع المورد (`supplier_payable_total`) — `purchaseSupplierPayBase`. */
    supplierPayableTotal?: number;
    amountPaid?: number;
    remainingBalance?: number;
    /** PRET-M6f2: ملخّص المرتجعات من الخادم (على الأصلية؛ صفر على المرتجع). */
    returnsTotal?: number;
    netPayable?: number;
    returnsAllocated?: number;
    dueFromSupplier?: number;
    refundedTotal?: number;
    /** T-INTENT: دفعة مرفقة بمسودة لم تُرحَّل بعد — تُعرَض ولا تدخل «المدفوع». */
    pendingPaymentTotal?: number;
    /** نقدية (تُدفع فوراً من صندوق/بنك) أو آجلة على ذمم المورّد. */
    paymentType?: 'cash' | 'credit';
    cashOrBankAccountId?: number | null;
    /** نيّة الدفع النقدي المحفوظة على المسودة وحسابها. */
    attachedCashAmount?: number;
    attachedCashAccountId?: number | null;
    /** شيكات الفاتورة كما يعيدها الخادم (المسودة منها نيّة دفع). */
    cheques?: Array<{
        id: number;
        cheque_number: string;
        bank_name?: string | null;
        amount: string;
        status: string;
        due_date?: string | null;
    }>;
    paymentStatus?: 'paid' | 'partially_paid' | 'unpaid';
    paymentStatusDisplay?: string;
    /** 3ب: تسوية الفاتورة الدولية — المورد والشحن والتخليص والمحلي. */
    importPayment?: ImportPaymentBreakdown;
    /** T-DUE: التأخّر بُعدٌ فوق حالة الدفع — لا قيمةٌ رابعة فيها. */
    isOverdue?: boolean;
    daysOverdue?: number;
    dueDate?: string | null;
    paymentTermsDays?: number | null;
    /** حالة استلام البضاعة للمخزن — مستقلة عن الحالة المالية. */
    receiptStatus?: 'not_received' | 'partially_received' | 'received';
    receiptStatusDisplay?: string;
    /** T-RECVIS: «استُلم X من Y — باقي Z» — من الخادم على قراءة الفاتورة الكاملة. */
    receiptProgress?: {
        ordered: number;
        received: number;
        remaining: number;
        linesTotal: number;
        linesRemaining: number;
    };
    partnerBalance?: number;
    partnerBalanceBeforeInvoice?: number;
    partnerBalanceAfterInvoice?: number;
    paymentDetails?: Array<{
        source: 'supplier_payment' | 'purchase_invoice_payment';
        id: number;
        paymentDate: string;
        amount: number;
        currencyCode: string;
        exchangeRate: number;
        cashOrBankAccountName?: string;
        isPosted: boolean;
        journalId?: number;
        notes?: string;
    }>;
    invoiceType?: 'local' | 'international';
}
