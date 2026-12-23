"""P-H-1/3: Business-logic services for logistics app.

Mirrors sales/services.py patterns for attached payment vouchers (M2-T3)
and AP account resolution.

حزمة خدمات اللوجستيات: common (الثوابت المشتركة و`_fmt_qty`)، documents (تحويلات العروض والطلبيات والفواتير وتأكيد الطلبية والطلب العام وعروض المورّدين)، rfq_sharing (رابط الطلب العام ومدة الصلاحية وإلغاء المشاركة الحيّة ورفض الردّ المجهول)، import_charges (رسوم فواتير الاستيراد والضريبة وربط حساباتها وسطر دائنها في القيد)، purchase_payments_summary (ملخّص دفع فاتورة الشراء واستحقاق المورد والاستعلامات المجمّعة وحارس الدفعات عند إلغاء الترحيل)، purchase_settings (إعدادات الشراء وحساب الذمم)، supplier_payments (شيكات سند الصرف وربط السندات بنيّة الدفع وتسويتها ودفع فاتورة الشراء واقتراح توزيعها بالأقدم)، warehouses (المستودع الافتراضي وخيار الإخراج وحسابا المخزون والضريبة)، goods_clearing (GR/IR والتكلفة والتوزيع)، receipt_status (حالة الاستلام والمزامنة)، goods_receipts (سندات الاستلام والإرساليات)، returnable_quantities (بنود فاتورة الشراء القابلة للإرجاع وكمياتها ومرتجعات قديمة لم تُسنَد لبنودها)، return_guards (حرّاس الإرجاع وأساس العكس)، purchase_returns (إنشاء المرتجعات)، purchase_return_posting (ترحيل المرتجعات وإلغاء ترحيلها)، price_board (لوحة أسعار الاستيراد). الاعتماد باتجاهٍ واحد بلا دوائر: common في القاعدة، ثم الإعدادات والمستودعات والحسابات والاستيراد والمرتجعات؛ rfq_sharing وprice_board لا تستوردان وحدةً شقيقة."""

from .common import (
    PURCHASE_STOCK_REFERENCE_TYPES,
    GR_IR_ACCOUNT_CODE,
    GR_IR_ACCOUNT_NAME,
    PRICE_VARIANCE_ACCOUNT_CODE,
    PRICE_VARIANCE_ACCOUNT_NAME,
    DEC,
    QTY,
    _fmt_qty,
)

from .documents import (
    logger,
    materialize_quotation_draft_parties,
    convert_local_quotation_to_order,
    _next_purchase_invoice_number,
    _draft_purchase_invoice_from_document,
    confirm_purchase_order,
    submit_rfq_supplier_quote,
    record_public_quote_request,
    approve_public_quote_request,
    convert_purchase_order_to_invoice,
    convert_local_quotation_to_invoice,
)

from .rfq_sharing import (
    reject_public_quote_request,
    public_rfq_share_expiry_days,
    revoke_live_public_rfq_share,
)

from .import_charges import (
    purchase_journal_settlement_debit,
    _is_import_supplier_doc,
    import_deal_payments_ap_debit,
    import_invoice_ap_credit,
    purchase_invoice_fees_total,
    purchase_invoice_vat_base_fees_total,
    fee_credit_party_error,
    import_fee_credit_account,
    import_invoice_capitalizes_all,
    purchase_fee_capitalized,
    capitalize_import_fees,
    resolve_purchase_vat_input_account,
    import_invoice_capitalized_tax,
    import_invoice_tax_payable,
    import_invoice_posted_off_cost,
    bind_import_fee_credit_accounts,
    purchase_invoice_fee_credit_line,
)

from .purchase_payments_summary import (
    purchase_invoice_note_totals,
    purchase_invoice_returns_allocated,
    _purchase_invoice_direct_cash_paid,
    purchase_invoice_cash_paid,
    purchase_invoice_applied_credit,
    purchase_invoice_recorded_paid,
    purchase_invoice_payment_summary,
    PURCHASE_RETURN_SETTLEMENT_DISPLAY,
    purchase_return_settlement,
    unapplied_purchase_return_credits,
    _original_invoice_return_totals,
    purchase_invoice_due_from_supplier,
    purchase_invoice_supplier_payable,
    _auto_purchase_settlement_note,
    is_auto_cash_purchase_settlement,
    UnpostBlockedError,
    _add_blocker_link,
    guard_purchase_invoice_payments_before_unpost,
    release_auto_cash_purchase_settlement,
    _import_ap_credit_subquery,
    annotate_purchase_supplier_share,
    annotate_purchase_invoice_payment_summary,
    purchase_invoice_pending_payment_total,
)

from .purchase_settings import (
    get_or_create_purchase_settings,
    _resolve_ap_account,
)

from .supplier_payments import (
    create_supplier_payment_cheques,
    _validate_supplier_cheque_payloads,
    attach_purchase_payment_voucher,
    _attached_purchase_settlement_note,
    settle_attached_purchase_intent,
    suggest_supplier_fifo_allocations,
    pay_purchase_invoice,
)

from .warehouses import (
    _find_default_warehouse,
    _resolve_default_warehouse,
    resolve_ship_goods_on_post,
    _resolve_inventory_account,
    _resolve_vat_input_account,
)

from .goods_clearing import (
    _resolve_gr_ir_account,
    _resolve_price_variance_account_id,
    goods_clearing_unit_costs,
    posted_goods_line_costs,
    open_goods_clearing,
)

from .receipt_status import (
    purchase_item_receipt_quantities,
    purchase_invoice_receipt_summary,
    refresh_purchase_receipt_status,
    legacy_shipment_deal_notes_q,
    import_shipment_legacy_stock_by_product,
    import_receipt_quantities_from_shipment_stock,
    sync_import_receipt_from_shipment_stock,
)

from .goods_receipts import (
    next_goods_receipt_number,
    next_goods_return_number,
    create_goods_receipt_document,
    receive_purchase_invoice,
    create_standalone_goods_receipt,
    detach_void_goods_returns,
    detach_void_goods_returns_from_invoice,
    _goods_return_blocking_step,
    void_goods_receipt,
)

from .returnable_quantities import (
    _unbackfilled_legacy_returned_by_item,
    _is_pre_gr_ir_item,
    returnable_lines_for_invoice,
)

from .return_guards import (
    _is_international_return,
    _international_invoice_mode_eligible,
    _international_return_split,
    _lock_invoice_return_context,
    _assert_invoice_return_original_and_supplier,
    _assert_invoice_return_basis_valid,
    _invoice_effective_exchange_rate,
    _assert_invoice_return_local_base_currency,
    _assert_no_capitalized_goods_charges,
    _assert_international_supplier_shares_valid,
    _posted_return_numbers_on_original,
    _assert_no_invoice_return_on_international_original,
    _previous_supplier_reversal_by_item,
    _compute_cumulative_item_supplier_reversal,
    _compute_cumulative_item_reversal,
    _assert_invoice_return_availability,
    _resolve_invoice_return_lines,
)

from .purchase_returns import (
    _next_purchase_return_number,
    _normalize_pre_gr_ir_legacy_lines,
    _create_invoice_mode_return,
    _create_free_invoice_mode_return,
    create_purchase_return,
)

from .purchase_return_posting import (
    _parse_exchange_rate,
    _free_return_missing_warehouse_msg,
    _resolve_free_return_line_warehouse,
    _post_free_invoice_mode_return,
    _auto_allocate_invoice_return,
    _post_invoice_mode_return,
    unpost_purchase_return,
    post_purchase_return,
)

from .price_board import (
    PRICE_BOARD_BASE_QUANT,
    price_board_base_currency,
    price_board_base_value,
    resolve_price_board_rate,
    touch_price_board,
    _lock_price_board_top_seq,
    add_price_board_supplier,
    add_price_board_items,
)
