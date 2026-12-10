"""بيئة اختبار مشتركة لـ`docshare`.

القيم المزروعة هنا **أسرارٌ تجارية بأرقام مميّزة** لا أرقام عادية: التكلفة
`1234.56` والملاحظة الداخلية نصٌّ فريد. الغرض أن يقدر اختبار التسريب على
البحث عنها حرفياً في الصفحة المُصيَّرة، فوجودها إخفاقٌ لا لبس فيه.
"""
import datetime
from decimal import Decimal

import pytest
from django.contrib.auth.models import User

from accounting.models import Account
from inventory.models import Product, UnitOfMeasure
from partners.models import Partner
from sales.models import (
    SalesInvoice,
    SalesInvoiceLine,
    SalesQuotation,
    SalesQuotationLine,
)
from tenants.models import Currency
from tenants.services import create_company

#: التكلفة المزروعة — رقمٌ لا يظهر مصادفةً في صفحةٍ سليمة.
SECRET_COST = Decimal("1234.56")
#: ملاحظة البائع لنفسه. `sales.models` (`SalesInvoiceLine`) يفصلها بنيوياً عن
#: `customer_note`، وهذا الاختبار يثبت أن الفصل صمد على السطح العام أيضاً.
SECRET_INTERNAL_NOTE = "ملاحظة-داخلية-لا-تخرج-أبدا"
CUSTOMER_NOTE = "ملاحظة تظهر للزبون"


@pytest.fixture
def base_currency(db):
    return Currency.objects.create(
        Code="ILS", Name="شيكل", Symbol="₪", IsBaseCurrency=True,
    )


@pytest.fixture
def env(db, base_currency):
    """شركة كاملة بفاتورة بيع وعرض سعر — والمنتج يحمل تكلفةً سرّية."""
    owner = User.objects.create_user(username="share-owner", password="x")
    tenant = create_company("شركة المشاركة", owner)
    receivable = Account.objects.create(
        tenant=tenant, code="1101-SH", name="ذمم", account_type="Asset", is_active=True,
    )
    customer = Partner.objects.create(
        tenant=tenant, name="زبون المشاركة", partner_type="Customer",
        linked_account=receivable, phone="0599000000", street_address="شارع الاختبار",
        city="نابلس",
    )
    uom = UnitOfMeasure.objects.create(code="PC-SH", name_ar="قطعة", name_en="Piece")
    product = Product.objects.create(
        tenant=tenant, sku="SH-1", name_ar="منتج المشاركة", name_en="Shared Item",
        uom=uom, quantity_on_hand=Decimal("100"), avg_cost=SECRET_COST,
    )
    return {
        "owner": owner,
        "tenant": tenant,
        "currency": base_currency,
        "customer": customer,
        "product": product,
    }


@pytest.fixture
def invoice(env):
    inv = SalesInvoice.objects.create(
        tenant=env["tenant"], invoice_number="SH-INV-1", customer=env["customer"],
        currency=env["currency"], invoice_date="2026-08-01",
        exchange_rate=Decimal("1"), invoice_type=SalesInvoice.INVOICE_CREDIT,
        subtotal_excl_tax=Decimal("100"), tax_amount=Decimal("16"),
        grand_total=Decimal("116"), notes="شكراً لتعاملكم معنا",
    )
    SalesInvoiceLine.objects.create(
        tenant=env["tenant"], invoice=inv, product=env["product"],
        quantity=Decimal("2"), unit_price=Decimal("50"),
        line_total_excl_tax=Decimal("100"), line_tax_amount=Decimal("16"),
        internal_note=SECRET_INTERNAL_NOTE, customer_note=CUSTOMER_NOTE,
    )
    return inv


#: عيّنة واحدة لكل `doc_type` مسجَّل. `test_public_leakage` يقيس مجموعة مفاتيحها
#: بمجموعة `DOC_TYPES` — فنوعٌ يُسجَّل بلا عيّنة يُسقِط المجموعة **يوم تسجيله**
#: لا يوم يتذكّر أحدٌ أن يكتب له اختباراً.
SAMPLE_FIXTURES = {
    "sales_invoice": "invoice",
    "sales_quotation": "quotation",
    "purchase_invoice": "purchase_invoice",
    "goods_return": "goods_return",
    "purchase_order": "purchase_order",
    "logistics_deal": "deal",
    "supplier_quotation": "supplier_offer",
    "local_purchase_invoice": "local_purchase_invoice",
    "sales_order": "sales_order",
    "delivery_order": "delivery_order",
    "customer_payment": "customer_payment",
    "supplier_payment": "supplier_payment",
    "credit_debit_note": "credit_debit_note",
    "warranty_card": "warranty_card",
    "warranty_certificate": "warranty_certificate_invoice",
    "service_order": "service_order",
    "purchase_rfq": "purchase_rfq",
    "stocktake_count": "stocktake_count",
    "payment_notice": "payment_notice",
    "client_book_report": "client_book_report",
    # #283/ب: مستندا الأتعاب — إشعارُ قبضٍ وكشفُ حسابٍ لفترة.
    "fee_receipt": "fee_receipt",
    "fee_statement": "fee_statement",
    "fee_invoice": "fee_invoice",
    # #290: نوعان موضوعُهما المكتبُ نفسُه (`doc_id` معرّفُه) — عيّنةٌ واحدة تكفيهما.
    "office_data_export": "office_document",
    "office_client_names": "office_document",
}


# ── مستندٌ موضوعُه المكتب (#290) ─────────────────────────────────────────────
class OfficeDocument:
    """عيّنةُ نوعٍ لا صفَّ موديلٍ له: `doc_id` **معرّفُ المكتب** نفسِه.

    السجلُّ يُقاس بـ`document.tenant_id, document.pk` في
    `test_public_leakage.test_every_type_payload_matches_the_whitelist_exactly`،
    والمكتبُ هو موضوعُ الوثيقتين (`office_data_export` و`office_client_names`):
    المُحمِّلُ يرفض `doc_id != tenant_id` فيصير مكتبٌ آخر **404**. فهذا الغلافُ
    يحمل الخاصّيتين نفسيهما فوق مكتبٍ حقيقيّ، بلا صفٍّ ثانٍ ولا عمودٍ جديد.
    """

    def __init__(self, tenant):
        self.tenant_id = tenant.pk
        self.pk = tenant.pk


@pytest.fixture
def office_document(office_tenant):
    return OfficeDocument(office_tenant)


@pytest.fixture
def samples(request):
    """`{doc_type: instance}` — تُبنى كسولاً من `SAMPLE_FIXTURES`."""
    return {
        doc_type: request.getfixturevalue(name)
        for doc_type, name in SAMPLE_FIXTURES.items()
    }


@pytest.fixture
def quotation(env):
    quote = SalesQuotation.objects.create(
        tenant=env["tenant"], quotation_number="SH-QT-1", customer=env["customer"],
        currency=env["currency"], quotation_date="2026-08-01",
        valid_until="2099-12-31", exchange_rate=Decimal("1"),
        subtotal=Decimal("100"), tax_amount=Decimal("16"), grand_total=Decimal("116"),
    )
    SalesQuotationLine.objects.create(
        tenant=env["tenant"], quotation=quote, product=env["product"],
        quantity=Decimal("2"), unit_price=Decimal("50"), line_total=Decimal("116"),
    )
    return quote


# ── جانب الشراء ─────────────────────────────────────────────────────────────
#
# القيم المزروعة هنا **أسرارنا نحن لا أسرار المورّد**: نسبة الرسوم ورابط
# المصدر والمتبقّي وخطة الأقساط ومعدّل توزيع التكلفة المستوردة. المورّد يعرف
# سعره الذي كتبه لنا، ولا يعرف — ولا يجوز أن يعرف — أياً من هذه.
SECRET_FEES_PERCENT = Decimal("33.33")
SECRET_SOURCE_LINK = "https://alibaba.example/سرّ-المصدر-لا-يخرج"
SECRET_REMAINING = Decimal("7777.77")
SECRET_LANDED_RATE = Decimal("0.919191")
#: ISSUE #115 — السعر التقديري رقمٌ داخليّ بحت على `PurchaseRFQLine`، ولا يخرج
#: إلى المورّد أبداً. تقنية الزرع نفسها: رقمٌ فريد يبحث عنه اختبار التسريب
#: حرفياً في الصفحة العامة، فوجوده إخفاقٌ لا لبس فيه.
SECRET_ESTIMATED_PRICE = Decimal("999.99")
#: PRET-M5f: مرتجع الإرسالية يخرج إلى المورّد **كمياتٍ بلا أسعار** — تكلفةُ
#: التسوية وسريالاتُ الوحدات ومستودعُنا الداخليّ أسرارٌ لا تظهر على ورقته.
SECRET_GOODS_RETURN_COST = Decimal("777.4321")
SECRET_GOODS_RETURN_SERIAL = "SECRET-SN-1"
SECRET_GOODS_RETURN_WAREHOUSE = "مستودع-سرّي-لا-يخرج"


@pytest.fixture
def supplier(env):
    from accounting.models import Account

    payable = Account.objects.create(
        tenant=env["tenant"], code="2101-SH", name="ذمم دائنة",
        account_type="Liability", is_active=True,
    )
    return Partner.objects.create(
        tenant=env["tenant"], name="مصنع المشاركة", partner_type="Supplier",
        linked_account=payable, phone="0599111111",
        street_address="شارع المصانع", city="قوانغتشو",
    )


@pytest.fixture
def deal(env, supplier):
    from logistics.models import LogisticsDeal, LogisticsDealItem

    row = LogisticsDeal.objects.create(
        tenant=env["tenant"], ref_number="SH-DEAL-1", partner=supplier,
        order_date="2026-08-01",
        subtotal=Decimal("1000"), tax_amount=Decimal("160"),
        total_amount=Decimal("1160"), notes="ملاحظات الصفقة",
        pi_number="PI-9", incoterms="FOB", shipping_method="Sea",
        factory_name="مصنع قوانغتشو",
        # أسرارٌ لا تخرج — يبحث عنها اختبار التسريب حرفياً في الصفحة.
        fees_percentage=SECRET_FEES_PERCENT,
        alibaba_link=SECRET_SOURCE_LINK,
        remaining_amount=SECRET_REMAINING,
        shipping_cost_estimate=Decimal("444.44"),
    )
    LogisticsDealItem.objects.create(
        deal=row, product=env["product"], quantity=Decimal("10"),
        unit_price=Decimal("100"), catalog_number="CAT-1",
    )
    return row


@pytest.fixture
def purchase_invoice(env, supplier):
    from logistics.models import PurchaseInvoice, PurchaseInvoiceItem

    row = PurchaseInvoice.objects.create(
        tenant=env["tenant"], invoice_number="SH-PINV-1", partner=supplier,
        currency=env["currency"], invoice_date="2026-08-02",
        subtotal=Decimal("1000"), tax_amount=Decimal("160"),
        grand_total=Decimal("1160"), notes="ملاحظات فاتورة الشراء",
        supplier_invoice_number="SUP-77",
        import_deal_remaining_rate=SECRET_LANDED_RATE,
        attached_cash_amount=Decimal("500"),
    )
    PurchaseInvoiceItem.objects.create(
        invoice=row, product=env["product"], name="صنف الشراء",
        quantity=Decimal("10"), unit_price=Decimal("100"),
        total_price=Decimal("1000"), catalog_number="CAT-2",
    )
    return row


@pytest.fixture
def goods_return(env, supplier, purchase_invoice):
    """PRET-M5f: مرتجع إرسالية (GRR) على فاتورة الشراء القائمة.

    يُنشأ بالنماذج مباشرةً كباقي العيّنات — لا عبر خدمة الترحيل: القيدُ
    والمخزون مقيسان في `logistics/tests/`، وهذه العيّنة تكفي لورقة المشاركة.
    """
    from inventory.models import Warehouse
    from logistics.models import (
        GoodsReceipt,
        GoodsReceiptLine,
        GoodsReturn,
        GoodsReturnLine,
    )

    item = purchase_invoice.items.first()
    warehouse = Warehouse.objects.create(
        tenant=env["tenant"], name=SECRET_GOODS_RETURN_WAREHOUSE,
        code="SH-SECRET-WH",
    )
    receipt = GoodsReceipt.objects.create(
        tenant=env["tenant"], receipt_number="SH-GRN-1",
        invoice=purchase_invoice, partner=supplier, receipt_date="2026-08-06",
    )
    GoodsReceiptLine.objects.create(
        tenant=env["tenant"], receipt=receipt, item=item,
        product=env["product"], warehouse=warehouse,
        quantity=Decimal("2"), unit_price=Decimal("100"),
    )
    row = GoodsReturn.objects.create(
        tenant=env["tenant"], return_number="SH-GRR-1",
        return_date="2026-08-14", partner=supplier,
        invoice=purchase_invoice, receipt=receipt,
        notes="ملاحظات مرتجع الإرسالية",
    )
    GoodsReturnLine.objects.create(
        tenant=env["tenant"], goods_return=row, item=item,
        product=env["product"], warehouse=warehouse,
        quantity=Decimal("2"),
        clearing_unit_cost=SECRET_GOODS_RETURN_COST,
        serials=[SECRET_GOODS_RETURN_SERIAL],
    )
    return row


@pytest.fixture
def purchase_order(env, supplier):
    from logistics.models import PurchaseOrder, PurchaseOrderLine

    row = PurchaseOrder.objects.create(
        tenant=env["tenant"], order_number="SH-PO-1", supplier=supplier,
        order_date="2026-08-03", currency=env["currency"],
        subtotal=Decimal("1000"), tax_amount=Decimal("160"),
        grand_total=Decimal("1160"), notes="ملاحظات أمر الشراء",
    )
    PurchaseOrderLine.objects.create(
        tenant=env["tenant"], order=row, product=env["product"],
        quantity=Decimal("10"), unit_price=Decimal("100"),
        line_total=Decimal("1000"),
    )
    return row


@pytest.fixture
def supplier_offer(env, supplier):
    from logistics.models import SupplierQuotation, SupplierQuotationLine

    row = SupplierQuotation.objects.create(
        tenant=env["tenant"], quotation_number="SH-SQ-1", supplier=supplier,
        quotation_date="2026-08-04", valid_until="2099-12-31",
        currency=env["currency"], subtotal=Decimal("1000"),
        tax_amount=Decimal("160"), grand_total=Decimal("1160"),
        notes="ملاحظات عرض المورّد", alibaba_link=SECRET_SOURCE_LINK,
    )
    SupplierQuotationLine.objects.create(
        tenant=env["tenant"], quotation=row, product=env["product"],
        quantity=Decimal("10"), unit_price=Decimal("100"),
        line_total=Decimal("1000"),
    )
    return row


@pytest.fixture
def purchase_rfq(env):
    """طلبية بلا أسعار، مُرسَلة — الحالة الوحيدة القابلة للتسعير من رابط."""
    from logistics.models import PurchaseRFQ, PurchaseRFQLine

    row = PurchaseRFQ.objects.create(
        tenant=env["tenant"], rfq_number="SH-RFQ-1", rfq_date="2026-08-12",
        status=PurchaseRFQ.STATUS_SENT, notes="ملاحظات الطلبية",
    )
    PurchaseRFQLine.objects.create(
        tenant=env["tenant"], rfq=row, product=env["product"], seq=1,
        specs="مواصفات تجريبية", quantity=Decimal("10"),
        unit_of_measure="قطعة",
        # سرّ داخليّ لا يخرج للمورّد إطلاقاً — يبحث عنه اختبار التسريب حرفياً.
        estimated_price=SECRET_ESTIMATED_PRICE,
    )
    return row


@pytest.fixture
def rfq_recipient(env, supplier, purchase_rfq):
    """مستقبِلٌ على الطلبية **بلا** رابطٍ بعد — الاختبارات تصنع الرابط بنفسها
    (`docshare.services.create_share(..., dedupe=False)`) كي تحاكي وقت
    الوصل الفعليّ."""
    from django.utils import timezone

    from logistics.models import PurchaseRFQRecipient

    return PurchaseRFQRecipient.objects.create(
        tenant=env["tenant"], rfq=purchase_rfq, supplier=supplier,
        sent_at=timezone.now(),
    )


@pytest.fixture
def local_purchase_invoice(env, supplier):
    """`SalesInvoice` بنوع شراء — الطرف في `customer` وهو المورّد فعلياً."""
    inv = SalesInvoice.objects.create(
        tenant=env["tenant"], invoice_number="SH-LPI-1", customer=supplier,
        currency=env["currency"], invoice_date="2026-08-05",
        exchange_rate=Decimal("1"), invoice_type=SalesInvoice.INVOICE_CREDIT,
        invoice_kind=SalesInvoice.INVOICE_KIND_PURCHASE,
        subtotal_excl_tax=Decimal("100"), tax_amount=Decimal("16"),
        grand_total=Decimal("116"), notes="فاتورة شراء محلّية",
    )
    SalesInvoiceLine.objects.create(
        tenant=env["tenant"], invoice=inv, product=env["product"],
        quantity=Decimal("2"), unit_price=Decimal("50"),
        line_total_excl_tax=Decimal("100"), line_tax_amount=Decimal("16"),
        internal_note=SECRET_INTERNAL_NOTE, customer_note=CUSTOMER_NOTE,
    )
    return inv


# ── سندات وإشعارات وما بعد البيع ────────────────────────────────────────────

@pytest.fixture
def cash_account(env):
    from accounting.models import Account

    return Account.objects.create(
        tenant=env["tenant"], code="1101-CASH-SH", name="صندوق",
        account_type="Asset", is_active=True,
    )


@pytest.fixture
def sales_order(env):
    from sales.models import SalesOrder, SalesOrderLine

    row = SalesOrder.objects.create(
        tenant=env["tenant"], order_number="SH-SO-1", customer=env["customer"],
        order_date="2026-08-06", currency=env["currency"],
        subtotal=Decimal("100"), tax_amount=Decimal("16"),
        grand_total=Decimal("116"), deposit_amount=Decimal("50"),
        notes="ملاحظات الطلبية",
    )
    SalesOrderLine.objects.create(
        tenant=env["tenant"], order=row, product=env["product"],
        quantity=Decimal("2"), unit_price=Decimal("50"), line_total=Decimal("116"),
    )
    return row


@pytest.fixture
def delivery_order(env, invoice):
    from sales.models import DeliveryOrder, DeliveryOrderLine

    row = DeliveryOrder.objects.create(
        tenant=env["tenant"], delivery_number="SH-DO-1", invoice=invoice,
        partner=env["customer"], delivery_date="2026-08-07",
        customer_ref="REF-9", notes="ملاحظات التسليم",
    )
    DeliveryOrderLine.objects.create(
        tenant=env["tenant"], delivery=row, product=env["product"],
        quantity=Decimal("2"),
    )
    return row


@pytest.fixture
def customer_payment(env, cash_account, invoice):
    from sales.models import CustomerPayment, PaymentAllocation

    row = CustomerPayment.objects.create(
        tenant=env["tenant"], partner=env["customer"], payment_date="2026-08-08",
        amount=Decimal("116"), currency=env["currency"],
        cash_or_bank_account=cash_account, is_posted=True, notes="دفعة نقدية",
    )
    PaymentAllocation.objects.create(
        tenant=env["tenant"], payment=row, invoice=invoice, amount=Decimal("100"),
    )
    return row


@pytest.fixture
def supplier_payment(env, cash_account, supplier, purchase_invoice):
    from sales.models import SupplierPayment, SupplierPaymentAllocation

    row = SupplierPayment.objects.create(
        tenant=env["tenant"], partner=supplier, payment_date="2026-08-09",
        amount=Decimal("1160"), currency=env["currency"],
        cash_or_bank_account=cash_account, is_posted=True, notes="دفعة للمورّد",
    )
    SupplierPaymentAllocation.objects.create(
        tenant=env["tenant"], payment=row, invoice=purchase_invoice,
        amount=Decimal("1000"),
    )
    return row


@pytest.fixture
def credit_debit_note(env, invoice):
    from sales.models import CreditDebitNote

    return CreditDebitNote.objects.create(
        tenant=env["tenant"], note_number="SH-CN-1", note_date="2026-08-10",
        note_type=CreditDebitNote.TYPE_CREDIT, partner=env["customer"],
        related_invoice=invoice, amount=Decimal("25"),
        reason="خصم تسوية على الفاتورة",
    )


@pytest.fixture
def aftersales_tenant(env):
    """`after_sales` وحدة مرخّصة — تُفعَّل صراحةً وإلا ردّ السطح «غير مفعّلة»."""
    from core.models import TenantModule
    from core.modules import invalidate_module_cache

    TenantModule.objects.update_or_create(
        tenant=env["tenant"], module_key="after_sales", defaults={"enabled": True},
    )
    invalidate_module_cache(env["tenant"].pk)
    return env["tenant"]


@pytest.fixture
def warranty_card(env, aftersales_tenant):
    from after_sales.models import WarrantyCard

    return WarrantyCard.objects.create(
        tenant=aftersales_tenant, product=env["product"], partner=env["customer"],
        device_name="جهاز المشاركة", serial="SN-SH-1",
        start_date="2026-08-01", duration_months=12, end_date="2099-08-01",
        supplier=None, notes="ملاحظات الكفالة",
    )


@pytest.fixture
def warranty_certificate_invoice(env, aftersales_tenant, invoice):
    """فاتورةٌ عليها بطاقةٌ غير منتهية — شرطُ أن تُشارَك كشهادة."""
    from after_sales.models import WarrantyCard

    WarrantyCard.objects.create(
        tenant=aftersales_tenant, product=env["product"], partner=env["customer"],
        sales_invoice=invoice, device_name="جهاز الشهادة", serial="SN-SH-CERT-1",
        start_date="2026-08-01", duration_months=12, end_date="2099-08-01",
        supplier=None, notes="ملاحظات الكفالة",
    )
    return invoice


@pytest.fixture
def service_order(env, aftersales_tenant):
    from after_sales.models import ServiceOrder

    return ServiceOrder.objects.create(
        tenant=aftersales_tenant, order_number="SH-SVC-1", order_date="2026-08-11",
        partner=env["customer"], product=env["product"], serial="SN-SH-1",
        device_description="جهاز المشاركة", complaint="لا يعمل",
        accessories="شاحن", notes="ملاحظات الصيانة",
    )


@pytest.fixture
def stocktake_count(env):
    """K3: جردٌ مسودّة بسطرٍ واحد — عيّنة نوع `stocktake_count` في السجلّ.

    الصفحة العامة لهذا النوع `count/` لا القالب العامّ؛ هذه العيّنة تكفي
    لاختبار الباني (رأسٌ بلا بنودٍ ولا أرقام مالية) وقائمة السماح.
    """
    from inventory.models import Stocktake, StocktakeLine

    row = Stocktake.objects.create(
        tenant=env["tenant"], stocktake_date="2026-08-13", notes="جرد عيّنة")
    StocktakeLine.objects.create(stocktake=row, product=env["product"])
    return row


@pytest.fixture
def office_tenant(env):
    """`accounting_office` وحدة مرخّصة — ونوعُ `payment_notice` يعيش فيها (#285)."""
    from core.models import TenantModule
    from core.modules import invalidate_module_cache

    TenantModule.objects.update_or_create(
        tenant=env["tenant"], module_key="accounting_office",
        defaults={"enabled": True},
    )
    invalidate_module_cache(env["tenant"].pk)
    return env["tenant"]


@pytest.fixture
def make_payment_notice_obligation(env, office_tenant):
    """#285: التزامٌ مستحقٌّ بتاريخه الصريح — عيّنةُ النوع ومادّةُ اختبار نطاقه.

    `doc_id` هذا النوع **التزامٌ** لا مستنداً مالياً (انظر
    `documents/accounting_docs.py`): من الالتزام يُشتقّ (الزبون، تاريخُ الاستحقاق)
    فيُبنى الإشعارُ منهما بلا حقلٍ إضافيّ. فالعيّنةُ عميلُ مكتبٍ وخدمةٌ والتزام —
    ولا ساعةَ فيها: التواريخُ مكتوبة.

    **مصنعٌ لا عيّنةٌ واحدة** لأن حارسَ الرؤية في `docshare` يُقاس باثنين: التزامُ
    زبونٍ يراه العضو وآخرُ لزميلٍ لا يراه. ونسخةٌ ثانية من البناء كانت ستُشغِّل
    اختبارَي نطاقٍ مختلفين على التزامين مختلفَي الشكل.
    """
    from accounting_office import services as office_services
    from accounting_office.models import (
        Obligation,
        OfficeClient,
        OfficeCustomRule,
        PeriodTask,
        TaxCard,
    )

    tenant = env["tenant"]

    def _make(*, name="زبون الإشعار", responsible=None, amount=Decimal("1160.00")):
        client = OfficeClient.objects.create(
            tenant=tenant, name=name, responsible=responsible or env["owner"],
        )
        TaxCard.objects.create(
            client=client, annual_sales=0, vat_classification="authorized",
        )
        service = office_services.ensure_default_services(tenant)[0]
        client_service = office_services.add_client_service(
            client=client,
            service=service,
            starts_on=datetime.date(2026, 1, 1),
            responsible_from=datetime.date(2026, 1, 1),
            frequency="monthly",
        )
        #: قيدُ `obligation_one_source`: الالتزامُ سطرُ لائحةٍ أو قاعدةُ مكتبٍ — لا
        #: كلاهما ولا لا شيء. وقاعدةُ المكتب أبسطُ صفٍّ يكفيه (بلا لائحةٍ منزرعة).
        custom_rule = OfficeCustomRule.objects.create(
            tenant=tenant,
            name=f"ض.ق.م شهري — {name}",
            service=service,
            cadence="monthly",
            rule_kind="end_of_period",
        )
        task = PeriodTask.objects.create(
            tenant=tenant,
            client=client,
            client_service=client_service,
            period_start=datetime.date(2026, 1, 1),
            period_end=datetime.date(2026, 1, 31),
            internal_deadline=datetime.date(2026, 2, 10),
        )
        return Obligation.objects.create(
            tenant=tenant,
            client=client,
            client_service=client_service,
            task=task,
            custom_rule=custom_rule,
            origin="office",
            rule_code=custom_rule.code,
            name="דוח תקופתי",
            period_start=datetime.date(2026, 1, 1),
            period_end=datetime.date(2026, 1, 31),
            legal_date=datetime.date(2026, 2, 10),
            official_date=datetime.date(2026, 2, 10),
            actual_deadline=datetime.date(2026, 2, 10),
            internal_deadline=datetime.date(2026, 2, 10),
            amount=amount,
            direction="due",
        )

    return _make


@pytest.fixture
def payment_notice(make_payment_notice_obligation):
    return make_payment_notice_obligation()


@pytest.fixture
def client_book_report(env, office_tenant):
    """#288/ب-١: عيّنةُ `client_book_report` — دفترُ زبونٍ وصفُّ رابطٍ عليه.

    `doc_id` هذا النوع **صفُّ `ClientBookReport`** لا مستنداً مالياً: التقريرُ
    يُحسَب عند كل فتح (`accounting_office.book_reports`). فالعيّنةُ دفترٌ بسيطٌ
    فارغ وصفُّ رابطٍ على فترةٍ مكتوبة — والباني يُنتج حمولةً بمجاميع صفرية، وهو
    كلُّ ما تحتاجه قائمةُ السماح (ولا حركةَ ترحيلٍ واحدة تلزمها).
    """
    from accounting_office.models import (
        BOOK_KIND_SIMPLE,
        ClientBook,
        ClientBookReport,
        OfficeClient,
    )

    client = OfficeClient.objects.create(
        tenant=env["tenant"], name="زبون دفتر المشاركة", responsible=env["owner"],
    )
    book = ClientBook.objects.create(
        client=client, kind=BOOK_KIND_SIMPLE, opened_on=datetime.date(2026, 1, 1),
    )
    return ClientBookReport.objects.create(
        tenant=env["tenant"],
        client_book=book,
        kind="cash",
        period_from=datetime.date(2026, 1, 1),
        period_to=datetime.date(2026, 12, 31),
        created_by=env["owner"],
    )


# ── مستندا الأتعاب (#283/ب) ─────────────────────────────────────────────────
@pytest.fixture
def fee_receipt(env, office_tenant):
    """دفعةُ أتعابٍ واحدة — عيّنةُ `fee_receipt` ومادّةُ سياقه العامّ.

    تُنشأ بالنموذج مباشرةً لا بـ`payments.create_payment`: تلك تُرحّل قيداً
    وتحتاج حساباتٍ وفترةً مالية، وعيّنةُ المستند لا تختبر المحاسبة — تختبر
    الورقة. والرقمُ مكتوبٌ صريحاً كما يكتبه العدّاد المقفول.
    """
    from accounting_office.models import FeePayment, OfficeClient, TaxCard

    client = OfficeClient.objects.create(
        tenant=env["tenant"], name="زبون الإشعار المالي", responsible=env["owner"],
    )
    TaxCard.objects.create(client=client)
    return FeePayment.objects.create(
        tenant=env["tenant"],
        client=client,
        method="cash",
        amount=Decimal("500.00"),
        paid_at=datetime.date(2026, 3, 10),
        receipt_number="2026-00001",
        note="دفعةُ آذار",
    )


@pytest.fixture
def fee_statement(env, office_tenant, fee_receipt):
    """كشفُ حسابٍ لفترةٍ صريحة — عيّنةُ `fee_statement` ومادّةُ ورقته."""
    from accounting_office.models import FeeStatement

    return FeeStatement.objects.create(
        tenant=env["tenant"],
        client=fee_receipt.client,
        period_from=datetime.date(2026, 1, 1),
        period_to=datetime.date(2026, 12, 31),
        created_by=env["owner"],
    )


@pytest.fixture
def fee_invoice(office_tenant):
    """#282/أ٢: فاتورةُ أتعابٍ مرقَّمةٌ لزبون مكتب — عيّنةُ النوع ومادّةُ نطاقه.

    تُبنى من النماذج مباشرةً لا من مسار الاعتماد: هذا الاختبار يقيس **الرابط**
    (الحمولةُ والورقةُ والنطاق)، ومسارُ الاعتماد مقيسٌ حيث ينتمي
    (`accounting_office/tests/test_fee_invoices.py`). والمسودّةُ لقطةٌ معتمدةٌ
    بسطرٍ واحد، والفاتورةُ صادرةٌ رقمها من سلسلتها.
    """
    from accounting_office.fee_invoices import issue_for_draft
    from accounting_office.models import (
        FeeDraft,
        FeeDraftLine,
        OfficeClient,
        TaxCard,
    )

    tenant = office_tenant
    client = OfficeClient.objects.create(
        tenant=tenant, name="زبون الفاتورة", tax_file_number="44556677",
    )
    TaxCard.objects.create(client=client)
    draft = FeeDraft.objects.create(
        tenant=tenant,
        client=client,
        year=2026,
        month=3,
        subtotal=Decimal("1000.00"),
        total=Decimal("1000.00"),
        status=FeeDraft.STATUS_APPROVED,
        approved_at=datetime.datetime(2026, 3, 5, 12, 0, tzinfo=datetime.timezone.utc),
    )
    FeeDraftLine.objects.create(
        tenant=tenant, draft=draft, label="الاشتراك الشهري",
        amount=Decimal("1000.00"), source="subscription",
    )
    return issue_for_draft(draft, day=datetime.date(2026, 3, 5))
