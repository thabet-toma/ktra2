"""أرصدة الشركاء: الرصيد المرحّل والربط بالقيود وتعبئة مبلغ العملة على الأسطر."""
import logging

from django.db import transaction
from ..models import JournalLine
from decimal import Decimal

logger = logging.getLogger(__name__)


def set_lines_amount_currency(tenant_id: int, updates: dict) -> int:
    """تعبئة `amount_currency`/`currency_code` لأسطرٍ مرحّلة قائمة: `{line_id: (amount, code)}`.

    لأمر التعبئة (`backfill_foreign_party_currency`) وحده — عمودٌ وصفيّ لا يمسّ
    المدين/الدائن ولا أساسهما ولا رصيداً بالشيكل، ولا سطراً معبّأً قبلاً، ولا سطراً
    من شركةٍ أخرى. ذرّي: كلّه أو لا شيء. يُعيد عدد الأسطر المكتوبة.
    """
    written = 0
    with transaction.atomic():
        for line_id, (amount, code) in updates.items():
            written += JournalLine.objects.filter(
                tenant_id=tenant_id, pk=line_id, amount_currency__isnull=True,
            ).update(amount_currency=amount, currency_code=code)
    logger.info("set_lines_amount_currency tenant=%s requested=%s written=%s",
                tenant_id, len(updates), written)
    return written


def partner_posted_balance(tenant_id: int, partner_id: int) -> tuple[Decimal, Decimal]:
    """مجموع مدين/دائن أسطر القيود المرحَّلة لهذا الشريك (بالعملة الأساسية).

    يُرجع (debit, credit). تفسير الرصيد متروك للمستدعي حسب نوع الشريك:
    عميل (ذمم مدينة) ⇒ الرصيد = debit − credit؛ مورد (ذمم دائنة) ⇒ credit − debit.
    """
    from django.db.models import Sum
    agg = JournalLine.objects.filter(
        tenant_id=tenant_id,
        partner_id=partner_id,
        journal__is_posted=True,
    ).aggregate(d=Sum("base_debit"), c=Sum("base_credit"))
    debit = Decimal(str(agg["d"] or 0))
    credit = Decimal(str(agg["c"] or 0))
    return debit, credit


def partner_posted_journal_effect(
    tenant_id: int,
    partner_id: int,
    journal_ids,
    *,
    supplier: bool,
) -> Decimal:
    """صافي أثر مجموعة قيود مرحّلة على رصيد شريك بالعملة الأساسية."""
    from django.db.models import Sum

    ids = [journal_id for journal_id in journal_ids if journal_id]
    if not ids:
        return Decimal("0.00")
    agg = JournalLine.objects.filter(
        tenant_id=tenant_id,
        partner_id=partner_id,
        journal_id__in=ids,
        journal__is_posted=True,
    ).aggregate(d=Sum("base_debit"), c=Sum("base_credit"))
    debit = Decimal(str(agg["d"] or 0))
    credit = Decimal(str(agg["c"] or 0))
    return (credit - debit if supplier else debit - credit).quantize(Decimal("0.01"))


def attach_partner_posted_balance(rows, partner_id_field: str, *, supplier: bool, attr: str):
    """يضع رصيد الطرف المرحّل على صفوف **صفحة محمَّلة** باستعلام تجميعي واحد.

    البديل `annotate_partner_posted_balance` أدنى يولّد DEPENDENT SUBQUERY فيه
    GROUP BY، فتبني MySQL جدولاً مؤقتاً **لكل صف**: قياس على بيانات حقيقية
    (927 فاتورة، 11 ألف سطر قيد) أعطى 15–20 ثانية للقائمة و~1 ثانية لصفحة
    الخمسين — بينما هذا الشكل 27 ملّي ثانية للخمسين و129 للكل. الفهرسة لا
    تُصلحه: الجدول المؤقت لكل صف يبقى مهما فُهرِس (تُحقّق بـEXPLAIN).

    يُستعمل بعد الترقيم فقط: عدد الأطراف محدودٌ بحجم الصفحة، فالاستعلام واحد
    مهما كثرت الصفوف. الصفحة الفارغة لا تستعلم إطلاقاً.
    """
    from django.db.models import DecimalField, F, Sum

    rows = list(rows)
    tenant_ids = {getattr(row, "tenant_id", None) for row in rows} - {None}
    partner_ids = {getattr(row, partner_id_field, None) for row in rows} - {None}
    if not partner_ids or not tenant_ids:
        for row in rows:
            setattr(row, attr, Decimal("0.00"))
        return rows

    money = DecimalField(max_digits=18, decimal_places=2)
    balance_expression = (
        F("base_credit") - F("base_debit")
        if supplier
        else F("base_debit") - F("base_credit")
    )
    grouped = (
        JournalLine.objects
        .filter(
            tenant_id__in=tenant_ids,
            partner_id__in=partner_ids,
            journal__is_posted=True,
        )
        .values("tenant_id", "partner_id")
        .annotate(total=Sum(balance_expression, output_field=money))
    )
    totals = {
        (row["tenant_id"], row["partner_id"]): Decimal(str(row["total"] or 0))
        for row in grouped
    }
    for row in rows:
        key = (getattr(row, "tenant_id", None), getattr(row, partner_id_field, None))
        setattr(row, attr, totals.get(key, Decimal("0.00")))
    return rows


def annotate_partner_posted_balance(queryset, partner_id_field: str, *, supplier: bool, alias: str):
    """يضيف رصيد الشريك المرحّل إلى queryset واحد بلا استعلام لكل صف.

    ⚠ للصف الواحد (المستند المفتوح) أو للفلترة/الترتيب فقط — لا للقوائم:
    الاستعلام الفرعي المرتبط يُعاد تنفيذه لكل صف. للقوائم استعمل
    `attach_partner_posted_balance` أعلاه.
    """
    from django.db.models import DecimalField, F, OuterRef, Subquery, Sum, Value
    from django.db.models.functions import Coalesce

    money = DecimalField(max_digits=18, decimal_places=2)
    balance_expression = (
        F("base_credit") - F("base_debit")
        if supplier
        else F("base_debit") - F("base_credit")
    )
    balance = (
        JournalLine.objects
        .filter(
            tenant_id=OuterRef("tenant_id"),
            partner_id=OuterRef(partner_id_field),
            journal__is_posted=True,
        )
        .values("partner_id")
        .annotate(total=Sum(balance_expression, output_field=money))
        .values("total")[:1]
    )
    return queryset.annotate(**{
        alias: Coalesce(
            Subquery(balance, output_field=money),
            Value(Decimal("0.00"), output_field=money),
            output_field=money,
        ),
    })
