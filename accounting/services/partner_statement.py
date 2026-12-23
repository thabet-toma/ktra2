"""كشف حساب الشريك: الأرصدة والروابط وأزواج العكس."""
import logging
import re

from django.core.exceptions import ValidationError
from django.db.models import Q
from ..models import (
    JournalHeader,
    JournalLine,
)
from decimal import Decimal
from tenants.models import Currency

from .currency import get_exchange_rate

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────
#  task18 DEF-C1: رصيد الشريك من دفتر الأستاذ الفرعي (subledger)
# ─────────────────────────────────────────────────────────

def _link_label_for_targets(targets: list) -> str:
    """«3 مستحقات: SH-0019، SH-0014، SH-0015» — وسم صفّ سندٍ موزَّع على أكثر من مستند."""
    kinds = {t["key"].split(":", 1)[0] for t in targets}
    if kinds <= {"PURCHASE_INVOICE", "SALES_INVOICE"}:
        noun = "فواتير"
    elif kinds.isdisjoint({"PURCHASE_INVOICE", "SALES_INVOICE"}):
        noun = "مستحقات"
    else:
        noun = "مستندات"
    shorts = [t["short"] for t in targets if t.get("short")]
    return f"{len(targets)} {noun}" + (f": {'، '.join(shorts)}" if shorts else "")


def _attach_statement_document_links(rows: list, *, is_supplier: bool, tenant_id: int | None = None) -> None:
    """يربط حركات كشف الحساب بمستند المرساة — استعلامات بالدفعة لا لكل صف.

    المرساة: الفاتورة، أو مستحقٌّ لوجستي للمخلّص/الوكيل/الناقل (التخليص، الإرسالية،
    استحقاق الشحن — `logistics.domain.party_accruals.journal_reference_accrual_links`).
    ينضمّ لمجموعتها: سند القبض/الصرف الموزَّع عليها وحدها، ودفعات المستحق المباشرة
    (وقيود فصلها وعكسها)، ودفعة الصفقة إلى فاتورتها الدولية؛ ومرتجع الشراء
    (`PURCHASE_RETURN`) إلى فاتورته الأصلية (والحرّ على نفسه) وسند استرداده.

    سندٌ موزَّع على أكثر من مستند يبقى صفّاً واحداً بلا مرساة (`link_key=None`) — الرصيد
    الجاري لا يتكرّر — ويحمل `link_label` «3 مستحقات: SH-0019، …» و`link_targets`
    (مفتاح كل مستند ووسمه والمبلغ الموزَّع عليه بالأساس) لتعرض الواجهة داخل كل مجموعة
    سطراً معلوماتياً «من سند صرف #N: X» بلا مدين/دائن. يعدّل `rows` في مكانها.
    """
    invoice_type = "PURCHASE_INVOICE" if is_supplier else "SALES_INVOICE"
    payment_type = "SUPPLIER_PAYMENT" if is_supplier else "CUSTOMER_PAYMENT"
    invoice_ids = {
        r["reference_id"] for r in rows
        if r["reference_type"] == invoice_type and r["reference_id"]
    }
    payment_ids = {
        r["reference_id"] for r in rows
        if r["reference_type"] == payment_type and r["reference_id"]
    }

    #: السند ← [(الفاتورة، المبلغ الموزَّع بالأساس أو None)]
    by_payment: dict[int, list[tuple[int, Decimal | None]]] = {}
    if payment_ids:
        if is_supplier:
            from sales.models import SupplierPayment, SupplierPaymentAllocation
            allocations = SupplierPaymentAllocation.objects.filter(
                payment_id__in=payment_ids,
            ).order_by("id").values_list("payment_id", "invoice_id", "amount", "payment__exchange_rate")
        else:
            from sales.models import PaymentAllocation
            allocations = PaymentAllocation.objects.filter(
                payment_id__in=payment_ids,
            ).order_by("id").values_list("payment_id", "invoice_id", "amount", "payment__exchange_rate")
        for pay_id, inv_id, amount, rate in allocations:
            # الكشف بالعملة الأساسية، والتوزيع بعملة السند.
            base = (Decimal(str(amount or 0)) * Decimal(str(rate or 1))).quantize(Decimal("0.01"))
            by_payment.setdefault(pay_id, []).append((inv_id, base))
        if is_supplier:
            # سندات الصرف القديمة مربوطة بالحقل المفرد لا بجدول التوزيعات.
            legacy = SupplierPayment.objects.filter(
                id__in=[p for p in payment_ids if p not in by_payment],
                purchase_invoice__isnull=False,
            ).values_list("id", "purchase_invoice_id")
            for pay_id, inv_id in legacy:
                by_payment.setdefault(pay_id, []).append((inv_id, None))
        invoice_ids.update(inv_id for links in by_payment.values() for inv_id, _ in links)

    # الإشعار المدين/الدائن: رقمه، ومرساته ما وُزِّع عليه (كالسند) — وإلا فاتورتُه المربوطة
    # (بيعٍ للعميل، شراءٍ للدائن): الإشعار المعاكس لا يُوزَّع ويرسو على ربطه.
    note_rows: dict[int, tuple[str, int | None]] = {}
    by_note: dict[int, list[tuple[int, Decimal]]] = {}
    note_ids = {
        r["reference_id"] for r in rows
        if r["reference_type"] == "CREDIT_DEBIT_NOTE" and r["reference_id"]
    }
    if note_ids and tenant_id is not None:
        from sales.models import CreditDebitNote, CreditDebitNoteAllocation
        invoice_field = "related_purchase_invoice_id" if is_supplier else "related_invoice_id"
        for note_id, number, inv_id in CreditDebitNote.objects.filter(
            tenant_id=tenant_id, id__in=note_ids,
        ).values_list("id", "note_number", invoice_field):
            note_rows[note_id] = (number, inv_id)
            if inv_id:
                invoice_ids.add(inv_id)
        target_field = "purchase_invoice_id" if is_supplier else "sales_invoice_id"
        for note_id, inv_id, base in CreditDebitNoteAllocation.objects.filter(
            tenant_id=tenant_id, note_id__in=note_ids, **{f"{target_field}__isnull": False},
        ).order_by("id").values_list("note_id", target_field, "amount_base"):
            by_note.setdefault(note_id, []).append((inv_id, Decimal(str(base))))
            invoice_ids.add(inv_id)

    # المخلّص/الوكيل/الناقل: مستحقّاتهم ودفعاتها وسنداتها الموزَّعة، ودفعات الصفقة.
    logistics = {"anchors": {}, "vouchers": {}, "notes": {}, "deal_invoices": {}, "details": {}, "origins": {}}
    #: سند قبض الاسترداد من الدائن ← [(وسم المصدر، المبلغ)] — ما أطفأه من فائضه.
    refunds: dict[int, list[tuple[str, Decimal]]] = {}
    refund_allocs_raw: dict[int, list[tuple[int | None, Decimal]]] = {}
    purchase_return_ids: set[int] = set()
    if is_supplier and tenant_id is not None:
        from logistics.domain.party_accruals import journal_reference_accrual_links
        logistics = journal_reference_accrual_links(
            tenant_id, [(r["reference_type"], r["reference_id"]) for r in rows])
        invoice_ids.update(i for links in logistics["deal_invoices"].values() for i in links)
        purchase_return_ids = {
            r["reference_id"] for r in rows
            if r["reference_type"] == "PURCHASE_RETURN" and r["reference_id"]
        }
        receipt_ids = {
            r["reference_id"] for r in rows
            if r["reference_type"] == "CUSTOMER_PAYMENT" and r["reference_id"]
        }
        if receipt_ids:
            from sales.models import PartyRefundAllocation
            for alloc in PartyRefundAllocation.objects.filter(
                refund_id__in=receipt_ids, refund__tenant_id=tenant_id,
            ).select_related("source_note", "source_purchase_return").order_by("id"):
                source = (
                    f"إشعار {alloc.source_note.note_number}" if alloc.source_note_id
                    else f"سند صرف #{alloc.source_supplier_payment_id}" if alloc.source_supplier_payment_id
                    else f"مرتجع فاتورة {alloc.source_purchase_return.invoice_number}" if alloc.source_purchase_return_id
                    else f"سند قبض #{alloc.source_customer_payment_id}"
                )
                refunds.setdefault(alloc.refund_id, []).append((source, Decimal(str(alloc.amount))))
                refund_allocs_raw.setdefault(alloc.refund_id, []).append(
                    (alloc.source_purchase_return_id, Decimal(str(alloc.amount_base)))
                )
                if alloc.source_purchase_return_id:
                    purchase_return_ids.add(alloc.source_purchase_return_id)

    purchase_returns: dict[int, tuple[str, str, int | None]] = {}
    if is_supplier and tenant_id is not None and purchase_return_ids:
        from logistics.models import PurchaseInvoice
        for ret_id, number, return_mode, orig_id in PurchaseInvoice.objects.filter(
            tenant_id=tenant_id, id__in=purchase_return_ids, is_return=True,
        ).values_list("id", "invoice_number", "return_mode", "original_invoice_id"):
            purchase_returns[ret_id] = (number, return_mode, orig_id)
            if orig_id:
                invoice_ids.add(orig_id)

    # ISSUE #167 (قصة ١٢): مرتجعُ البيع ينضمّ إلى مجموعة **فاتورته الأصليّة**، لا
    # يصنع مجموعةً ثانية. وإلّا قرأ صاحبُ الحساب ثلاثةَ مستنداتٍ متفرّقة —
    # الفاتورةُ هنا والمرتجعُ هناك وسندُ الردّ ثالثاً — وهي في الحقيقة حكايةٌ
    # واحدة. وسندُ الردّ يتبع المرتجعَ بتوزيعه فينضمّ معه تلقائياً.
    # استعلامٌ واحدٌ بالدفعة: رصيدُ الطرف في القوائم سبق أن كلّف هذا المستودع
    # جدولاً مؤقّتاً لكل صفّ.
    return_to_original: dict[int, int] = {}
    if invoice_ids and not is_supplier:
        from sales.models import SalesInvoice
        return_to_original = dict(
            SalesInvoice.objects
            .filter(id__in=invoice_ids,
                    invoice_kind=SalesInvoice.INVOICE_KIND_SALE_RETURN,
                    original_invoice__isnull=False)
            .values_list("id", "original_invoice_id")
        )
        invoice_ids.update(return_to_original.values())

    numbers: dict[int, str] = {}
    #: نوعُ المستند الحقيقيُّ لكلّ معرّف — `sale` أو `sale_return` لسطور البيع.
    #: للمورّد يُقرأ نوعُ المرتجع من `purchase_returns` (`purchase_return` أو
    #: `purchase_return_legacy`) لأنه يردّ بقيد `PURCHASE_RETURN` ويرسو على أصله أو نفسه.
    kinds: dict[int, str] = {}
    if invoice_ids:
        if is_supplier:
            from logistics.models import PurchaseInvoice
            source = PurchaseInvoice.objects.filter(id__in=invoice_ids)
            numbers = dict(source.values_list("id", "invoice_number"))
        else:
            from sales.models import SalesInvoice
            source = SalesInvoice.objects.filter(id__in=invoice_ids)
            # عمودٌ ثالثٌ في الاستعلام نفسِه لا استعلامٌ ثانٍ.
            for inv_id, number, kind in source.values_list("id", "invoice_number", "invoice_kind"):
                numbers[inv_id] = number
                kinds[inv_id] = kind

    def invoice_anchor(inv_id: int) -> dict:
        anchor_id = return_to_original.get(inv_id, inv_id)
        number = numbers.get(anchor_id) or f"#{anchor_id}"
        return {"key": f"{invoice_type}:{anchor_id}", "label": number, "short": number}

    def return_anchor(ret_id: int) -> dict:
        number, _mode, orig_id = purchase_returns[ret_id]
        if orig_id:
            return invoice_anchor(orig_id)
        label = number or f"#{ret_id}"
        return {"key": f"PURCHASE_RETURN:{ret_id}", "label": label, "short": label}

    def link_to(row: dict, targets: list) -> None:
        row["link_count"] = len(targets)
        if len(targets) == 1:
            row["link_key"] = targets[0]["key"]
            row["link_label"] = targets[0]["label"]
            row["open_target"] = targets[0].get("open")
        elif targets:
            row["link_label"] = _link_label_for_targets(targets)
            # السطر الفرعي يحتاج مبلغاً؛ التوزيع القديم بلا مبلغ لا يُعرض فيه.
            row["link_targets"] = [
                {"key": t["key"], "label": t["label"], "amount": str(t["amount"]), "open": t.get("open")}
                for t in targets if t.get("amount") is not None
            ]

    for row in rows:
        ref_id = row["reference_id"]
        row["document_number"] = None
        row["link_key"] = None
        row["link_label"] = None
        row["link_count"] = 0
        row["link_targets"] = []
        # ‏#214-ب: تُرسَل دائماً — حقلٌ يظهر أحياناً يجعل الواجهةَ تخمّن غيابَه.
        row["reference_kind"] = None
        # تفاصيل الحركة للدائن: على أيّ مستحقٍّ هي ورقم مطالبته، وتاريخ الدفعة، وما يُفتح.
        row["details"] = []
        row["paid_on"] = None
        row["open_target"] = None
        # سند «الزيادة»: الدفعة التي فُصل منها ومستحقّها — مستقلاً عن نصّ الملاحظة.
        row["split_origin"] = None
        if not ref_id:
            continue
        ref = (row["reference_type"], ref_id)
        facts = logistics["details"].get(ref)
        if facts:
            row["document_number"] = facts["number"]
            row["details"] = facts["lines"]
            row["paid_on"] = facts["paid_on"]
        if ref_id in refunds and row["reference_type"] == "CUSTOMER_PAYMENT":
            row["details"] = [
                {"text": f"استرداد من {source}", "amount": str(amount)} for source, amount in refunds[ref_id]]
        if row["reference_type"] == invoice_type:
            row["document_number"] = numbers.get(ref_id) or f"#{ref_id}"
            row["reference_kind"] = kinds.get(ref_id)
            # المرتجعُ يرسو على أصله؛ وغيرُه على نفسه كما كان.
            link_to(row, [invoice_anchor(ref_id)])
        elif is_supplier and row["reference_type"] == "PURCHASE_RETURN" and ref_id in purchase_returns:
            number, return_mode, _orig_id = purchase_returns[ref_id]
            row["document_number"] = number or f"#{ref_id}"
            row["reference_kind"] = {
                "invoice": "purchase_return",
                "legacy_combined": "purchase_return_legacy",
            }.get(return_mode)
            link_to(row, [return_anchor(ref_id)])
        elif row["reference_type"] == payment_type:
            row["split_origin"] = logistics["origins"].get(ref_id)
            targets = [
                {**invoice_anchor(inv_id), "amount": amount}
                for inv_id, amount in by_payment.get(ref_id, [])
            ] + logistics["vouchers"].get(ref_id, [])
            link_to(row, targets)
        elif is_supplier and row["reference_type"] == "CUSTOMER_PAYMENT" and ref_id in refund_allocs_raw:
            allocs = refund_allocs_raw[ref_id]
            if all(ret_id and ret_id in purchase_returns for ret_id, _amt in allocs):
                merged: dict[str, dict] = {}
                for ret_id, amt_base in allocs:
                    anchor = return_anchor(ret_id)
                    key = anchor["key"]
                    if key in merged:
                        merged[key]["amount"] += amt_base
                    else:
                        merged[key] = {**anchor, "amount": amt_base}
                link_to(row, list(merged.values()))
        elif row["reference_type"] == "CREDIT_DEBIT_NOTE" and ref_id in note_rows:
            number, inv_id = note_rows[ref_id]
            row["document_number"] = number
            targets = [
                {**invoice_anchor(target_id), "amount": amount}
                for target_id, amount in by_note.get(ref_id, [])
            ] + logistics["notes"].get(ref_id, [])
            if targets:
                link_to(row, targets)
            elif inv_id:
                link_to(row, [invoice_anchor(inv_id)])
            elif ref in logistics["anchors"]:
                link_to(row, [logistics["anchors"][ref]])
        elif ref in logistics["anchors"]:
            link_to(row, [logistics["anchors"][ref]])
        elif row["reference_type"] in ("LOGISTICS_PAYMENT", "LOGISTICS_PAYMENT_UNPOST"):
            link_to(row, [invoice_anchor(i) for i in logistics["deal_invoices"].get(ref_id, [])])


def _attach_statement_shipment_labels(tenant_id: int, rows: list) -> None:
    """`shipment_label` لكل حركة من مستندها المرجعي الحيّ («SH-0017 — شحنة رقع») —
    وصف القيد نصُّ لحظة الترحيل، والقديم يحمل رقم الشحنة وحده. None لغير اللوجستي."""
    from logistics.domain.party_accruals import journal_reference_shipment_labels

    labels = journal_reference_shipment_labels(
        tenant_id, [(row["reference_type"], row["reference_id"]) for row in rows])
    for row in rows:
        row["shipment_label"] = labels.get((row["reference_type"], row["reference_id"]))


def _attach_statement_accrual_breakdowns(tenant_id: int, rows: list) -> None:
    """`accrual_breakdown` لحركة قيد استحقاقٍ لوجستي أو تعديله: بنوده، وللتعديل قبل/بعد/الفرق
    — من لقطات «سجل الاستحقاق» نفسها (`logistics.domain.accrual_snapshots`). None لغيرها."""
    from logistics.domain.accrual_snapshots import breakdowns_for_journals

    breakdowns = breakdowns_for_journals(tenant_id, [row["journal_id"] for row in rows])
    for row in rows:
        row["accrual_breakdown"] = breakdowns.get(row["journal_id"])


# «عكس قيد #283» · «عكس القيد #283» · «عكس #283» — كل صيغ `reverse_journal`
# ومستدعيه (الوصف الافتراضي وبادئة السطر، ودفعات الصفقة والتخليص وفصل الدفعة
# الزائدة). ووسمُ الأصل الملغى «عكس مرحّل #N» لا يطابق عمداً: الأصل الملغى لا
# يظهر في الكشف أصلاً.
_REVERSAL_OF_RE = re.compile(r"عكس\s+(?:(?:ال)?قيد\s+)?#\s*(\d+)")
_REVERSAL_TYPE_SUFFIXES = ("_UNPOST", "_REVERSAL")


def statement_reversal_pairs(tenant_id: int, lines) -> dict[int, tuple[int, int]]:
    """أزواج «قيد + قيد عكسه» بين أسطر كشف طرفٍ: `{journal_id: (الأصل، العكس)}` للطرفين.

    `lines`: `(journal_id, reference_type, reference_id, base_debit, base_credit)`
    لأسطر الطرف المرحّلة. العكس يُعرف بثلاث علامات، أيّها وُجد:
    `JOURNAL_REVERSAL` ومرجعه رقم الأصل (العكس اليدوي)؛ أو «عكس قيد #N» في وصف
    رأس القيد أو أحد أسطره؛ أو نوعٌ ينتهي بـ`_UNPOST`/`_REVERSAL` بلا رقمٍ في نصّه
    فيُطابَق بأحدث قيدٍ قبله من النوع الأصلي على المرجع نفسه.

    **الزوج صافيه على الطرف صفرٌ بالضبط وإلا فليس زوجاً** — عكسٌ جزئيٌّ حركةٌ
    حقيقية تغيّر الرصيد، وطيّها يُخفي مالاً. ولا حذف ولا دمج: الدالّة تُسمّي
    الأزواج وحدها، والمستدعي يقرّر العرض.
    """
    net: dict[int, Decimal] = {}
    refs: dict[int, tuple[str | None, int | None]] = {}
    for jid, ref_type, ref_id, d, c in lines:
        net[jid] = net.get(jid, Decimal("0")) + Decimal(str(d or 0)) - Decimal(str(c or 0))
        refs[jid] = (ref_type, ref_id)
    if len(net) < 2:
        return {}

    marker = Q(description__contains="عكس")
    for suffix in _REVERSAL_TYPE_SUFFIXES:
        marker |= Q(reference_type__endswith=suffix)
    headers = {
        jid: (ref_type, ref_id, desc or "")
        for jid, ref_type, ref_id, desc in JournalHeader.objects.filter(
            tenant_id=tenant_id, id__in=list(net),
        ).filter(marker | Q(reference_type="JOURNAL_REVERSAL")).values_list(
            "id", "reference_type", "reference_id", "description")
    }
    line_texts: dict[int, list[str]] = {}
    for jid, desc in JournalLine.objects.filter(
        tenant_id=tenant_id, journal_id__in=list(net), description__contains="عكس",
    ).values_list("journal_id", "description"):
        line_texts.setdefault(jid, []).append(desc or "")

    def original_of(jid: int) -> int | None:
        ref_type, ref_id, desc = headers.get(jid, (refs[jid][0], refs[jid][1], ""))
        if ref_type == "JOURNAL_REVERSAL" and ref_id:
            return ref_id
        for text in [desc, *line_texts.get(jid, [])]:
            match = _REVERSAL_OF_RE.search(text)
            if match:
                return int(match.group(1))
        for suffix in _REVERSAL_TYPE_SUFFIXES:
            if ref_type and ref_type.endswith(suffix) and ref_id:
                base_type = ref_type[: -len(suffix)]
                earlier = [
                    other for other, (t, r) in refs.items()
                    if other < jid and t == base_type and r == ref_id
                ]
                return max(earlier) if earlier else None
        return None

    pairs: dict[int, tuple[int, int]] = {}
    for rev_id in sorted(set(headers) | set(line_texts)):
        orig_id = original_of(rev_id)
        if (
            orig_id is None or orig_id == rev_id or orig_id not in net
            or rev_id in pairs or orig_id in pairs
            or (net[orig_id] + net[rev_id]).quantize(Decimal("0.01")) != 0
        ):
            continue
        pairs[orig_id] = pairs[rev_id] = (orig_id, rev_id)
    return pairs


def _statement_fx(
    tenant_id: int, code: str, currency_balance: Decimal, book_balance: Decimal,
    last_entry_rate: Decimal | None,
) -> dict:
    """سطر فرق الصرف الختامي لكشفٍ بعملةٍ أجنبية: رصيد الدفاتر بالشيكل مقابل
    الرصيد الأجنبي × آخر سعر، والفرق (فرق صرفٍ لم يُقيَّد).

    آخر سعر = جدول أسعار الصرف لليوم (`get_exchange_rate`)، وإلا سعرُ آخر قيدٍ للطرف
    بهذه العملة — ويُعلَن مصدره. بلا سعرٍ إطلاقاً: الرصيدان بلا فرقٍ مخترَع.
    """
    rate, source = None, None
    base = Currency.objects.filter(IsBaseCurrency=True).first()
    foreign = Currency.objects.filter(Code__iexact=code).first()
    if base and foreign and base.pk != foreign.pk:
        try:
            rate, source = get_exchange_rate(tenant_id, foreign.pk, base.pk), "exchange_rate"
        except ValidationError:
            rate = None
    if rate is None and last_entry_rate:
        rate, source = last_entry_rate, "last_entry"
    out = {
        "currency": code,
        "book_balance": str(book_balance),
        "currency_balance": str(currency_balance),
        "rate": None, "rate_source": None, "revalued_balance": None, "difference": None,
    }
    if rate is not None:
        rate = Decimal(str(rate))
        revalued = (currency_balance * rate).quantize(Decimal("0.01"))
        out.update(
            rate=str(rate), rate_source=source, revalued_balance=str(revalued),
            difference=str((book_balance - revalued).quantize(Decimal("0.01"))),
        )
    return out


def partner_account_statement(
    *, tenant_id: int, partner_id: int, is_supplier: bool,
    limit: int = 50, offset: int = 0, ordering: str = "newest",
    only_payments: bool = False,
    anchor_reference_type: str | None = None,
    anchor_reference_id: int | None = None,
    currency: str | None = None,
) -> dict:
    """FEAT-4: كشف حساب الشريك من أسطر القيود المرحَّلة — مع رصيد جارٍ لكل سطر.

    الرصيد الجاري يُحسب خادمياً بالترتيب الزمني ويُطابق `partner_posted_balance`
    (لا مصدر حقيقة موازٍ — A4). للعميل: مدين−دائن؛ للمورد: دائن−مدين. مُرقَّم.

    THA-128: كل سطر يحمل `balance_before` (الرصيد قبل أثره) إلى جانب
    `running_balance` (بعده) — ليسا حساباً ثانياً بل لقطتان من الحلقة نفسها، فما
    يعرضه «تبويب المال» يطابق كشف الحساب بالبناء لا بالمصادفة.

    THA-132: `anchor_reference_type`/`anchor_reference_id` يُرسيان الصفحة على
    مستندٍ بعينه بدل «أحدث N» — فيرى المستندُ حركةَ حسابه حول نفسه ولو كان
    قديماً تلته مئة حركة. المرساة **لا تغيّر الحساب**: الرصيد الجاري يُحسب على
    الحلقة الزمنية كاملةً كما هو، وهي تحكم النافذة المعروضة وحدها. وبلا
    تمريرهما السلوك حرفياً كما كان (المستهلكون القائمون لا يتأثرون).

    `only_payments` يحصر **المعروض** بحركات التسوية دون الفاتورة نفسها (وللطرف الدائن
    دون مستحقّات التخليص/الشحن/النقل — فواتيرُ المخلّص والوكيل والناقل). استثناءُ
    الفاتورة لا قائمةُ أنواعٍ مسموحة: القائمة المسموحة تُسقط بصمت كل نوعٍ جديد
    يمسّ المال (ارتداد شيك · تظهير · إشعار دائن)، وإخفاء حركةٍ ماليّة من شاشة
    المال أسوأ من إظهار حركةٍ زائدة. والحساب لا يتأثر بالترشيح إطلاقاً: الرصيد
    الجاري و`closing_balance` يُحسبان على الحساب كلّه.

    «القيد المعكوس وعكسه» (`statement_reversal_pairs`): كل سطرٍ يحمل
    `reversal_pair_id` (رقم قيد الأصل، أو None) و`reversal_pair`، ومعهما
    `balance_before_folded`/`running_balance_folded` — الرصيد نفسه محسوباً بلا
    الأزواج، ليطويها العرض دون رصيدٍ جارٍ يمرّ بقيمة مضلّلة بين القيد وعكسه.
    الأسطر كلّها تُرسَل كما هي، والختامي واحدٌ في الحالتين لأن صافي الزوج صفر.

    `currency='USD'`: الكشف بالدولار — المدين/الدائن والأرصدة من `amount_currency`
    للأسطر بهذه العملة. سطرٌ بلا مبلغٍ بها يُعرض بـ`currency_missing` ومبلغِه
    بالشيكل (`base_debit`/`base_credit`) **ولا يدخل الرصيد**، وعددُه وأثرُه بالشيكل
    في `missing_count`/`missing_base_balance`؛ و`fx` سطر فرق الصرف الختامي
    (`_statement_fx`). الزوج المعكوس يُطوى بالدولار إن كان صافيه به صفراً أيضاً.
    `currencies` (في الحالتين): العملات الأجنبية على أسطر الطرف — الواجهة تختار بها.
    """
    base = (
        JournalLine.objects.filter(
            tenant_id=tenant_id, partner_id=partner_id, journal__is_posted=True,
        )
        .order_by("journal__transaction_date", "journal_id", "id")
    )
    # خفيف: عمودان عشريان ونوع المستند فقط لحساب الرصيد الجاري بالترتيب
    # (بحدود أسطر الشريك). النوع لازمٌ للترشيح، ويأتي في الاستعلام نفسه.
    ordered = list(base.values_list(
        "id", "base_debit", "base_credit",
        "journal__reference_type", "journal__reference_id", "journal_id",
        "amount_currency", "currency_code"))
    pairs = statement_reversal_pairs(
        tenant_id, [(jid, rt, rid, d, c) for _lid, d, c, rt, rid, jid, _ac, _cc in ordered])
    currency = (currency or "").strip().upper()[:3] or None
    if currency and Currency.objects.filter(IsBaseCurrency=True, Code__iexact=currency).exists():
        currency = None  # عملة الأساس = الكشف بالشيكل نفسه
    if currency:
        # بالدولار يُطوى الزوج إن كان صافيه بالدولار صفراً كذلك وطرفاه كلاهما به.
        usd_net: dict[int, Decimal] = {}
        without_currency: set[int] = set()
        for _lid, _d, _c, _rt, _rid, jid, ac, code in ordered:
            if code == currency and ac is not None:
                usd_net[jid] = usd_net.get(jid, Decimal("0")) + Decimal(str(ac))
            else:
                without_currency.add(jid)
        pairs = {
            jid: pair for jid, pair in pairs.items()
            if not ({pair[0], pair[1]} & without_currency)
            and usd_net.get(pair[0], Decimal("0")) + usd_net.get(pair[1], Decimal("0")) == 0
        }
    running = Decimal("0")
    folded = Decimal("0")
    book = Decimal("0")
    missing_base = Decimal("0")
    missing_ids: set[int] = set()
    last_entry_rate = None
    running_by_id: dict[int, Decimal] = {}
    before_by_id: dict[int, Decimal] = {}
    folded_by_id: dict[int, tuple[Decimal, Decimal]] = {}
    for lid, d, c, _ref_type, _ref_id, jid, ac, code in ordered:
        d = Decimal(str(d or 0))
        c = Decimal(str(c or 0))
        effect = base_effect = (c - d) if is_supplier else (d - c)
        book += base_effect
        if currency:
            if code == currency and ac is not None:
                ac = Decimal(str(ac))
                # `amount_currency` = مدين − دائن، فأثره على المورد سالبُه.
                effect = -ac if is_supplier else ac
                if ac:
                    last_entry_rate = (abs(d - c) / abs(ac)).quantize(Decimal("0.000001"))
            else:
                # لا مبلغ بالعملة: يُعرض ولا يدخل الرصيد — ولا يُخمَّن له سعر.
                effect = Decimal("0")
                missing_ids.add(lid)
                missing_base += base_effect
        # اللقطة قبل الأثر ثم بعده — من الحلقة ذاتها، بلا مرور ثانٍ.
        before_by_id[lid] = running
        running += effect
        running_by_id[lid] = running
        folded_before = folded
        if jid not in pairs:
            folded += effect
        folded_by_id[lid] = (folded_before, folded)
    closing = running

    # الترشيح بعد الحساب: يحكم ما يُعرض لا كيف يُحسب.
    if only_payments:
        hidden = {"PURCHASE_INVOICE" if is_supplier else "SALES_INVOICE"}
        if is_supplier:
            # مستحقّ المخلّص/الوكيل/الناقل «فاتورته» — ليس حركة مال. وقيد تكلفة الشحن
            # القديم (`LOGISTICS_SHIPMENT`) استحقاقُ الوكيل قبل `SHIPMENT_FREIGHT_ACCRUAL`.
            from logistics.domain.party_accruals import ACCRUAL_ADJUST_TYPE, ACCRUAL_ANCHOR_TYPE
            hidden |= (set(ACCRUAL_ANCHOR_TYPE.values()) | set(ACCRUAL_ADJUST_TYPE.values())
                       | {"LOGISTICS_SHIPMENT"})
        visible = [row for row in ordered if row[3] not in hidden]
    else:
        visible = ordered
    total = len(visible)

    normalized_ordering = "oldest" if ordering == "oldest" else "newest"
    display_order = visible if normalized_ordering == "oldest" else list(reversed(visible))

    # THA-132: المرساة — أسطر المستند المطلوب بترتيبها الزمني (قد تكون أكثر من
    # سطر على حساب الطرف نفسه). تُحسب من `ordered` لا من `display_order` كي
    # يبقى «قبل» أوّلَها زمنياً و«بعد» آخرَها مهما كان اتجاه العرض.
    anchor_ids: list[int] = []
    if anchor_reference_type and anchor_reference_id:
        anchor_ids = [
            row[0] for row in ordered
            if row[3] == anchor_reference_type and row[4] == anchor_reference_id
        ]

    if anchor_ids:
        # النافذة تتمركز على المرساة بدل أن تبدأ من الطرف: مستندٌ قديم تلته
        # مئة حركة كان يقع خارج الصفحة الأولى دائماً.
        anchor_set = set(anchor_ids)
        positions = [i for i, row in enumerate(display_order) if row[0] in anchor_set]
        if positions:
            span = positions[-1] - positions[0] + 1
            pad = max((limit - span) // 2, 0)
            offset = max(positions[0] - pad, 0)

    page_ids = [row[0] for row in display_order[offset:offset + limit]]
    page = (
        JournalLine.objects.filter(id__in=page_ids)
        .select_related("journal")
    )
    by_id = {jl.id: jl for jl in page}
    rows = []
    anchor_set = set(anchor_ids)
    for lid in page_ids:
        jl = by_id.get(lid)
        if jl is None:
            continue
        j = jl.journal
        debit, credit = str(jl.base_debit), str(jl.base_credit)
        if currency:
            ac = jl.amount_currency if lid not in missing_ids else None
            debit = "" if ac is None else str(ac if ac > 0 else Decimal("0.00"))
            credit = "" if ac is None else str(-ac if ac < 0 else Decimal("0.00"))
        row = {
            "id": jl.id,
            "journal_id": j.id,
            "date": j.transaction_date.isoformat() if j.transaction_date else None,
            "reference_type": j.reference_type,
            "reference_id": j.reference_id,
            "description": jl.description or j.description or "",
            "debit": debit,
            "credit": credit,
            "balance_before": str(before_by_id[lid]),
            "running_balance": str(running_by_id[lid]),
            "balance_before_folded": str(folded_by_id[lid][0]),
            "running_balance_folded": str(folded_by_id[lid][1]),
            "reversal_pair_id": None,
            "reversal_pair": None,
        }
        pair = pairs.get(j.id)
        if pair:
            row["reversal_pair_id"] = pair[0]
            row["reversal_pair"] = {
                "original_journal_id": pair[0],
                "reversal_journal_id": pair[1],
                "role": "original" if j.id == pair[0] else "reversal",
            }
        if currency:
            row["base_debit"] = str(jl.base_debit)
            row["base_credit"] = str(jl.base_credit)
            row["currency_missing"] = lid in missing_ids
        if anchor_reference_type:
            row["is_anchor"] = lid in anchor_set
        rows.append(row)
    _attach_statement_document_links(rows, is_supplier=is_supplier, tenant_id=tenant_id)
    _attach_statement_shipment_labels(tenant_id, rows)
    _attach_statement_accrual_breakdowns(tenant_id, rows)
    out = {
        "results": rows,
        "count": total,
        "limit": limit,
        "offset": offset,
        "ordering": normalized_ordering,
        "closing_balance": str(closing),
        # إشارة الرصيد أعلاه تتبع جهة الطرف — العلم يُمكّن العرض من «المدين سالب» بلا اشتقاق.
        "is_creditor": is_supplier,
        "currency": currency,
        "currencies": sorted({code for *_rest, code in ordered if code}),
    }
    if currency:
        out["missing_count"] = len(missing_ids)
        out["missing_base_balance"] = str(missing_base)
        out["fx"] = _statement_fx(tenant_id, currency, closing, book, last_entry_rate)
        logger.info(
            "partner statement currency=%s tenant=%s partner=%s lines=%s missing=%s",
            currency, tenant_id, partner_id, len(ordered), len(missing_ids),
        )
    if anchor_reference_type:
        # «ماذا فعل هذا المستند بالحساب؟» — من لقطتَي الحلقة نفسها لا بحسابٍ
        # ثانٍ: الرصيد قبل أوّل أسطره، وبعد آخرها، والفرق هو أثره الفعلي على
        # الذمم (كامل القيد، لا «المتبقّي» منه).
        out["anchor"] = (
            {
                "line_ids": anchor_ids,
                "balance_before": str(before_by_id[anchor_ids[0]]),
                "balance_after": str(running_by_id[anchor_ids[-1]]),
                "effect": str(
                    running_by_id[anchor_ids[-1]] - before_by_id[anchor_ids[0]]
                ),
            }
            if anchor_ids
            else None
        )
    return out
