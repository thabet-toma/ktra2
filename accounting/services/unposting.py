"""إلغاء ترحيل المستندات: حرّاس الفترة والحذف والعكس الذرّي."""
import logging

from django.core.exceptions import ValidationError
from django.db import transaction
from ..models import (
    JournalHeader,
    JournalLine,
    VoidedJournal,
)
from core.hooks import run_tax_period_guards

from .numbering import _get_tenant_obj
from .fiscal_periods import validate_fiscal_period
from .journal import create_audit_log
from .vat_periods import assert_no_final_vat_statement

logger = logging.getLogger(__name__)


def assert_dates_open_for_unpost(tenant_id, dates, document_label=""):
    """حارسا الفترة والإقرار الضريبيّ النهائيّ على كلّ تاريخٍ سيُحذف منه شيء — **قبل**
    أن يُمسّ صفّ. مصدرٌ واحدٌ لـ`unpost_document` ولإلغاء الإرساليّات
    (`logistics.services.void_goods_receipt` · `sales.services.delivery.void_delivery_note`)
    اللذين يحذفان قيدَهما وحركاتهما مباشرةً فكانا يتجاوزان القفل."""
    for txn_date in sorted(d for d in dates if d):
        assert_period_open_for_unpost(tenant_id, txn_date, document_label)
        assert_no_final_vat_statement(tenant_id, txn_date, document_label)


def assert_period_open_for_unpost(tenant_id, transaction_date, document_label=""):
    """A2/THA-184 — إلغاء الترحيل تعديلٌ على الفترة، فيمرّ بحرّاسها نفسهم.

    `post_journal` وحده كان يستدعي `validate_fiscal_period` +
    `run_tax_period_guards`؛ أما `unpost_document` فكان يحذف قيود مستند مؤرَّخ
    داخل شهر مُقفَل ويعيد حركات مخزونه بلا أي حارس — قفلٌ يمنع الإضافة ويسمح
    بالحذف ليس قفلاً. الاستثناء الوحيد مسارٌ مُعلَن: إعادة فتح الفترة بسبب
    مسجَّل (`FiscalPeriodViewSet.reopen_period`) ثم التراجع.
    """
    prefix = f"تعذّر التراجع عن ترحيل {document_label or 'هذا المستند'}: "
    try:
        validate_fiscal_period(tenant_id, transaction_date)
        run_tax_period_guards(tenant_id, transaction_date)
    except ValidationError as exc:
        detail = "؛ ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        raise ValidationError(
            f"{prefix}{detail} أعد فتح الفترة بسبب مسجَّل إن كان التعديل ضرورياً."
        ) from exc


def unpost_document(
    *,
    tenant_id: int,
    reference_id: int,
    journal_reference_types,
    stock_reference_types=(),
    user=None,
    document_label: str = "",
    recycle: bool = False,
) -> dict:
    """المسار المركزي للتراجع عن ترحيل مستند (إلغاء الترحيل / cascade delete).

    يحذف **كل** قيود اليومية التي ولّدها المستند (full cascade — أسطر القيد
    تُحذف تلقائياً عبر on_delete=CASCADE) ويعيد حركات المخزون التابعة له، في
    معاملة واحدة ذرّية (all-or-nothing) فلا تبقى حالة محاسبية ناقصة.

    النطاق محصور بدقة بقيود هذا المستند وحده:
    (tenant, reference_id, reference_type ∈ journal_reference_types) — فلا
    تُمَسّ أي قيود يتيمة أو غير مرتبطة. بخلاف مسارات «القيد العكسي» القديمة،
    هذا حذف فعلي يُرجِع المستند لحالة مسودة قابلة للتعديل/الحذف.

    recycle=True يحجز رقم القيد الأساسي (المطابق لأول نوع في
    journal_reference_types) في سلّة المحذوفات (VoidedJournal) قبل الحذف، ليُعاد
    استخدامه نصّاً عند إعادة الترحيل. القيود الفرعية (تكلفة المبيعات/الاستلام)
    تُحذف دون حجز لأنها تُولَّد من جديد عند إعادة الترحيل.

    المستندات التي تمرّ من هنا (8): فاتورة بيع · مرجع بيع · فاتورة شراء · مرجع
    شراء · سند قبض · سند صرف · **سند مصروف** (issue #56) · **أمر صيانة** (صرف
    قطع الكفالة — `after_sales.service_orders.unpost_covered_parts`).

    Returns: dict فيه عدد القيود وحركات المخزون المحذوفة.
    """
    from inventory.services import find_stock_dependents, reverse_stock_movements

    journal_reference_types = list(journal_reference_types)
    primary_ref_type = journal_reference_types[0] if journal_reference_types else None
    with transaction.atomic():
        # حارس الاعتمادية: امنع التراجع إن بُنيت عليه مستندات لاحقة (بيع/صرف
        # استهلكت مخزونه وتكلفته)، فحذفه يُيتّم قيود تكلفة المبيعات المبنية عليه.
        # رسالة بقائمة المستندات المتأثّرة كي يتراجع عنها المستخدم أولاً.
        if stock_reference_types:
            dependents = find_stock_dependents(
                tenant_id=tenant_id,
                reference_id=reference_id,
                reference_types=stock_reference_types,
            )
            if dependents:
                listing = "؛ ".join(
                    f"{d['label']} (المنتجات: {'، '.join(d['products'])})"
                    for d in dependents
                )
                logger.warning(
                    "unpost_document blocked: %s ref=%s has %d dependent document(s)",
                    document_label or journal_reference_types, reference_id, len(dependents),
                )
                raise ValidationError(
                    f"تعذّر التراجع عن ترحيل {document_label or 'هذا المستند'}: "
                    f"توجد مستندات لاحقة بُنيت عليه (استهلكت مخزونه/تكلفته). "
                    f"تراجع عن ترحيلها أولاً ثم أعد المحاولة — المتأثّرة: {listing}"
                )
        headers = list(
            JournalHeader.objects.select_for_update().filter(
                tenant_id=tenant_id,
                reference_id=reference_id,
                reference_type__in=journal_reference_types,
            )
        )
        header_ids = [h.id for h in headers]
        lines_deleted = JournalLine.objects.filter(journal_id__in=header_ids).count() if header_ids else 0

        # THA-184: حارس الفترة — تواريخ المستند هي تواريخ ما سيُحذَف فعلاً
        # (القيود، ثم حركات المخزون إن لم يكن للمستند قيد). كلها تُفحص قبل أن
        # يُمَسّ أي صف، فالرفض يُجهض المعاملة كاملة.
        affected_dates = {h.transaction_date for h in headers if h.transaction_date}
        if not affected_dates and stock_reference_types:
            from inventory.models import StockMovement

            affected_dates = set(
                StockMovement.objects.filter(
                    tenant_id=tenant_id,
                    reference_id=reference_id,
                    reference_type__in=list(stock_reference_types),
                ).values_list("movement_date", flat=True)
            )
        assert_dates_open_for_unpost(tenant_id, affected_dates, document_label)

        # Feature 2: حجز رقم القيد الأساسي في سلّة المحذوفات قبل الحذف.
        if recycle and primary_ref_type:
            primary = next((h for h in headers if h.reference_type == primary_ref_type), None)
            if primary is not None:
                VoidedJournal.objects.update_or_create(
                    tenant_id=tenant_id,
                    reference_type=primary_ref_type,
                    reference_id=reference_id,
                    defaults={
                        "original_journal_id": primary.id,
                        "transaction_date": primary.transaction_date,
                        "description": primary.description,
                        "voided_by": user if (user and user.is_authenticated) else None,
                    },
                )

        # حذف الترويسة يُسقِط الأسطر تلقائياً (CASCADE)؛ نمرّ على كلٍّ على حدة
        # لأن JournalHeader.save() يحرس التعديل لا الحذف — والحذف مسموح هنا.
        for h in headers:
            h.delete()

        stock_deleted = 0
        if stock_reference_types:
            stock_deleted = reverse_stock_movements(
                tenant_id=tenant_id,
                reference_id=reference_id,
                reference_types=stock_reference_types,
            )

    logger.info(
        "unpost_document: %s ref=%s deleted journals=%d lines=%d stock_movements=%d",
        document_label or journal_reference_types, reference_id,
        len(header_ids), lines_deleted, stock_deleted,
    )
    create_audit_log(
        tenant=_get_tenant_obj(tenant_id),
        user=user,
        action='DELETE',
        model_name='JournalHeader',
        object_id=reference_id,
        change_details=(
            f"Unpost {document_label or ''}: deleted {len(header_ids)} journal(s) "
            f"({journal_reference_types}) + {stock_deleted} stock movement(s)"
        )[:1000],
    )
    return {
        "journals_deleted": len(header_ids),
        "lines_deleted": lines_deleted,
        "stock_movements_deleted": stock_deleted,
    }
