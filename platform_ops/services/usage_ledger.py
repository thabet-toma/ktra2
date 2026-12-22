"""دفتر الاستخدام (210-C): ربط المستندات وتوليد الأحداث وعكسها وترحيلها للحصة."""
from decimal import Decimal, ROUND_HALF_UP

from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from ..models import (
    PlatformActivityLog,
    PlatformEmployee,
    ServiceDocumentType,
    ServiceSubscription,
    ServiceUnitCatalogEntry,
    ServiceUsageEvent,
    WorkOrder,
    WorkOrderDeliverable,
    WorkOrderDocumentLink,
    LineCountSource,
)
from .foundation import PlatformOpsError
from .eligibility import is_service_subscription_eligible
from .activity import (
    log_platform_activity,
    notify_quota_exceeded,
)
from .work_orders import (
    review_work_order_deliverable,
    WorkOrderDocumentLinkError,
)
from .service_units import (
    signed_usage_units,
    get_active_service_unit_catalog,
)

class UsageLedgerError(PlatformOpsError):
    """خطأ في توليد أو عكس حدث استخدام دفتر الوحدات."""


def _observe_document_line_count(*, tenant_id: int, document_type: str, document_id: int) -> int | None:
    """يرصد عددَ بنود المستند من مصدره الرسميّ، ويتحقّق أنّه يخصّ الشركة نفسَها.

    يعيد `None` حين يكون النوعُ غيرَ قابلٍ للرصد من هنا — أي أنّ app صاحبَ المستند
    خارجَ القائمة البيضاء لحارس العزل (`accounting` و`logistics` و`import_file`)؛
    فالعددُ يبقى تصريحاً موسوماً `declared` بدل أن نمدّ يدَنا إلى جداول غيرنا أو
    نلتفّ على الحارس بـ`apps.get_model`. وما دام `sales` في القائمة، فلا عذرَ
    لتصديق رقمٍ مكتوبٍ عن فاتورةِ بيعٍ نستطيع عدَّها.

    ويرفع خطأً إن كان المستندُ غيرَ موجودٍ أو لشركةٍ أخرى: لا FK هنا فلا نزاهةَ
    مرجعيّةً تحرسه، ورقمُ مستندٍ من شركةٍ أخرى يُفوتِر هذه الشركةَ بعمل تلك.
    """
    if document_type != ServiceDocumentType.SALES_INVOICE:
        return None
    from sales.models import SalesInvoice

    invoice = SalesInvoice.objects.filter(pk=document_id).only("id", "tenant_id").first()
    if invoice is None:
        raise WorkOrderDocumentLinkError("document_not_found", "المستند غير موجود.")
    if invoice.tenant_id != tenant_id:
        raise WorkOrderDocumentLinkError(
            "document_tenant_mismatch", "المستند يخصّ شركةً أخرى؛ لا يُربط بأمر عملِ هذه الشركة.",
        )
    return invoice.lines.count()


def _ledger_chargeable_total(subscription: ServiceSubscription, *, exclude_event_id: int | None = None) -> Decimal:
    """صافي وحدات الدفتر المحتسَبة على العميل **لدورة الاشتراك الجارية** (استخدامٌ ناقص عكس).

    **الحصرُ بالدورة ليس تفصيلاً:** `consumed_quota` يُصفَّر كلَّ دورةٍ عند التدوير
    (`bill_subscription_for_period`)، فمجموعٌ لكلّ الزمن يجعل الكسورَ تتراكم عبر
    الدورات فتُبتلع أحداثٌ جديدة — مجموعٌ تاريخيٌّ 10.50 وحدثٌ بنصف وحدة يُنتج
    `تقريب(11.00) − تقريب(10.50) = 0` فلا يستهلك الحدثُ شيئاً أبداً. والحصرُ نفسُه
    يمنع أن يخصم عكسُ حدثٍ من دورةٍ **فُوترت سلفاً** من عدّاد الدورة الجارية
    (§٢٧٠: لا إعادة حسابٍ رجعيّة) — حدثُ العكس يحمل دورةَ أصله لا الدورةَ الجارية.
    """
    qs = ServiceUsageEvent.objects.filter(
        subscription_id=subscription.pk,
        chargeable_to_customer=True,
        period_start=subscription.period_start,
        period_end=subscription.period_end,
    )
    if exclude_event_id is not None:
        qs = qs.exclude(pk=exclude_event_id)
    total = Decimal("0.00")
    for row in qs.values("event_type").annotate(units_sum=Sum("units")):
        total += signed_usage_units(row["event_type"], row["units_sum"])
    return total


@transaction.atomic
def link_work_order_document(
    *,
    work_order: WorkOrder,
    document_type: str,
    document_id,
    line_count: int = 1,
    complexity: str = "",
    linked_by=None,
    recount_reason: str = "",
) -> WorkOrderDocumentLink:
    """ربطُ مستندٍ مُدخَل بأمر عمل تمهيداً لتسليمه (القصة ٣٦).

    **لا يغيّر قواعد المستند نفسه ولا يلتفّ على مساره المحاسبي أو المخزوني
    الرسمي** — مرجعٌ للاحتساب فقط، بلا FK لتنوّع نماذج المستندات الممكنة.
    """
    if document_type not in ServiceDocumentType.values:
        raise WorkOrderDocumentLinkError("invalid_document_type", f"نوع مستند غير صالح: {document_type}")
    try:
        doc_id = int(document_id)
    except (TypeError, ValueError):
        raise WorkOrderDocumentLinkError("invalid_document_id", "معرّف المستند غير صالح.")
    if doc_id <= 0:
        raise WorkOrderDocumentLinkError("invalid_document_id", "معرّف المستند غير صالح.")
    try:
        count = int(line_count)
    except (TypeError, ValueError):
        raise WorkOrderDocumentLinkError("invalid_line_count", "عدد البنود غير صالح.")
    if count <= 0:
        raise WorkOrderDocumentLinkError("invalid_line_count", "عدد البنود يجب أن يكون أكبر من صفر.")
    if complexity and complexity not in ServiceUnitCatalogEntry.Complexity.values:
        raise WorkOrderDocumentLinkError("invalid_complexity", f"قيمة تعقيد غير صالحة: {complexity}")

    wo = WorkOrder.objects.select_related("tenant").get(pk=getattr(work_order, "pk", work_order))

    # **لقطةٌ تُرصد لا تُصدَّق**: العددُ المُصرَّح به يحدّد إنجازَ الموظّف نفسِه وفاتورةَ
    # العميل معاً، فما أمكن رصدُه من المستند يغلب ما كُتب في الطلب.
    observed = _observe_document_line_count(
        tenant_id=wo.tenant_id, document_type=document_type, document_id=doc_id,
    )
    if observed is None:
        line_count_source = LineCountSource.DECLARED
    else:
        line_count_source = LineCountSource.OBSERVED
        count = observed

    # **إعادةُ الاحتساب طلبٌ جديدٌ يعتمده المدير** (المواصفة §٤): منعُ الاحتساب
    # المضاعف كان يقوم على اصطلاحِ «أعِد استخدام الرابط» وحدَه، فرابطٌ ثانٍ على
    # المستند نفسِه يُفوتِره مرّةً أخرى ويمنح الموظّفَ إنجازاً ثانياً بلا أيّ حارس.
    recount_reason = str(recount_reason or "").strip()
    # **المصدرُ لا الطلب**: §١٦٧ تقول «المصدر الواحد لا يُحتسب مرتين حتى مع إعادة
    # الطلب» — فالحصرُ بأمر العمل كان يترك البابَ مفتوحاً على مصراعيه: نفسُ الفاتورة
    # تُربط بأمر عملٍ **ثانٍ** فتُفوتَر مرّةً أخرى ويُمنح الموظّفُ إنجازاً ثانياً بلا
    # سببٍ ولا اعتمادِ مدير. والعزلُ بالشركة لا بالمنصّة: فاتورةُ شركةٍ لا تُقاس بأرقام غيرها.
    # وحدثٌ **عُكس** لم يبقَ محتسَباً، فالمستندُ يُربط من جديدٍ بلا سببٍ مكتوب.
    already_charged = ServiceUsageEvent.objects.filter(
        tenant_id=wo.tenant_id,
        source_type=document_type,
        source_id=doc_id,
        event_type=ServiceUsageEvent.EventType.USAGE,
        reversals__isnull=True,
    ).exists()
    if already_charged and not recount_reason:
        raise WorkOrderDocumentLinkError(
            "document_already_charged",
            "هذا المستند احتُسب سلفاً لأمر العمل؛ إعادةُ احتسابه طلبٌ جديدٌ يعتمده مديرُ العمليات بسببٍ مكتوب.",
            status_code=409,
        )

    link = WorkOrderDocumentLink.objects.create(
        tenant=wo.tenant,
        work_order=wo,
        document_type=document_type,
        document_id=doc_id,
        line_count=count,
        line_count_source=line_count_source,
        recount_reason=recount_reason[:500],
        complexity=complexity,
        linked_by=linked_by if getattr(linked_by, "pk", None) else None,
    )

    if linked_by:
        emp = getattr(linked_by, "platform_employee", None)
        if not emp:
            emp = PlatformEmployee.objects.filter(user=linked_by).first()
        if emp:
            log_platform_activity(
                employee=emp,
                tenant=wo.tenant,
                action=PlatformActivityLog.Action.DOCUMENT_LINKED,
                entity_type="work_order_document_link",
                entity_id=link.pk,
                description=f"ربط مستند ({link.get_document_type_display()} #{doc_id}) بأمر العمل '{wo.title}'",
                details={"work_order_id": wo.pk, "document_type": document_type, "document_id": doc_id},
            )

    return link


def _classify_usage_flags(work_order: WorkOrder) -> tuple[bool, bool]:
    """علما الاحتساب (القصة ١٦): هل يستهلك حصة العميل؟ هل يمنح إنجاز الموظف؟

    مستندٌ وصل عبر قناةٍ (source=channel، أي أنشأه العميل بنفسه) يستهلك حصةَ
    العميل دوماً — الاستهلاكُ عن معالجة عمله لا عن هويّة كاتبه — لكنه **لا يمنح
    الموظفَ إنجازاً** إلا إذا كان أمر العمل مراجعةً (kind=review) بوزنٍ مستقل.
    """
    customer_originated = work_order.source == WorkOrder.Source.CHANNEL
    chargeable_to_customer = True
    creditable_to_employee = (not customer_originated) or work_order.kind == WorkOrder.Kind.REVIEW
    return chargeable_to_customer, creditable_to_employee


def _apply_usage_event_to_quota(subscription: ServiceSubscription, *, event: ServiceUsageEvent):
    """يحدّث `consumed_quota` من **مجموع الدفتر** لا بتقريب كلّ حدثٍ على حدة.

    تقريبُ كلّ حدثٍ وحدَه إلى عددٍ صحيح كان يبتلع الكسورَ بلا أثر: كتالوجٌ وزنُه
    `0.05` للسطر على فاتورةِ ثلاثةِ بنودٍ يُنتج `0.15` وحدة ⇒ تُقرَّب إلى صفر،
    فيُنجَز العملُ ولا يُستهلَك شيءٌ من الحصّة مهما تكرّر. فيُحسب الفرقُ بين تقريب
    المجموع قبل الحدث وبعده: تتراكم الكسورُ وتظهر عند عبورها الوحدةَ الكاملة.

    والعكسُ يُطرح تلقائياً لأنّه حدثُ `reversal` داخل المجموع نفسِه — لا حسابَ
    منفصلاً له فلا يختلّ التماثل. والقفلُ محرَزٌ سلفاً في المعاملة نفسِها.
    """
    if not event.chargeable_to_customer:
        return
    locked_sub = ServiceSubscription.objects.select_for_update().get(pk=subscription.pk)
    before = _ledger_chargeable_total(locked_sub, exclude_event_id=event.pk)
    after = _ledger_chargeable_total(locked_sub)
    delta = int(after.to_integral_value(rounding=ROUND_HALF_UP)) - int(
        before.to_integral_value(rounding=ROUND_HALF_UP)
    )
    if delta == 0:
        return
    # `<=` لا `<`: لحظةَ العبور قد يكون المستهلَكُ **مساوياً** للحدّ قبل الزيادة
    # (٢ من ٢)، فشرطُ `<` يُفوّت العبورَ نفسَه فلا يُطلَق الإشعارُ أبداً.
    was_within_quota = (
        locked_sub.included_quota > 0
        and locked_sub.consumed_quota <= locked_sub.included_quota
    )
    locked_sub.consumed_quota = max(0, locked_sub.consumed_quota + delta)
    locked_sub.save(update_fields=["consumed_quota", "updated_at"])

    # **هنا يُولَد إشعارُ «تجاوزُ باقة»** — المُنتِجُ الوحيدُ له، وقد انتقل من
    # `receive_channel_work_order` حين صار الدفترُ وحدَه يستهلك (D-4). يُطلَق مرّةً
    # عند عبور الحدّ لا في كلّ اعتمادٍ بعده؛ والعكسُ (`delta` سالب) لا يعبر صعوداً.
    if was_within_quota and locked_sub.consumed_quota > locked_sub.included_quota:
        notify_quota_exceeded(subscription=locked_sub)


@transaction.atomic
def generate_usage_events_for_deliverable(
    *, deliverable: WorkOrderDeliverable, reviewed_by, correlation_id: str = "",
) -> list[ServiceUsageEvent]:
    """يولّد أحداث دفتر الاستخدام من روابط مستندات مُسلَّمٍ **مُعتمَد** (القصص ١٦-١٩، ٥٦، ٥٨).

    لا وحدات قبل اعتماد السوبر أدمن: هذه الدالّة تُستدعى فقط بعد اعتماد المُسلَّم
    (انظر `approve_work_order_deliverable_with_usage`). مفتاحُ idempotency مبنيٌّ
    على معرّف رابط المستند نفسِه لا على المُسلَّم أو الطلب: رابطٌ واحدٌ ينتج حدثاً
    واحداً مهما تكرّرت المراجعة أو انقطعت الشبكة — وهو ما يمنع الاحتساب المضاعف
    عند إعادة العمل بسبب خطأ الموظف (الرابطُ نفسُه يُعاد استخدامه لا يُعاد إنشاؤه).

    ترتيب القفل: ServiceSubscription — لا تُقفَل روابطُ المستندات ولا الكتالوج هنا.
    """
    wo = deliverable.work_order
    subscription = ServiceSubscription.objects.select_for_update().filter(tenant_id=wo.tenant_id).first()
    if subscription is None or not is_service_subscription_eligible(subscription):
        raise UsageLedgerError(
            "subscription_not_active", "خدمة المتابعة والإدخال غير نشطة لهذه الشركة.", status_code=403,
        )

    links = list(deliverable.document_links.all())
    if not links:
        return []

    catalog = get_active_service_unit_catalog()
    if catalog is None:
        raise UsageLedgerError(
            "service_unit_catalog_required",
            "لا يوجد كتالوج وحدات خدمة نشط؛ لا يبدأ احتساب الوحدات بلا كتالوج صالح.",
        )
    entries_by_type = {entry.document_type: entry for entry in catalog.entries.all()}

    chargeable_to_customer, creditable_to_employee = _classify_usage_flags(wo)
    now = timezone.now()
    created_events: list[ServiceUsageEvent] = []

    for link in links:
        entry = entries_by_type.get(link.document_type)
        if entry is None:
            raise UsageLedgerError(
                "catalog_entry_missing_for_document_type",
                f"لا بند في الكتالوج النشط لنوع المستند: {link.document_type}",
            )
        idempotency_key = f"platform_ops:usage:doclink:{link.pk}"
        existing = ServiceUsageEvent.objects.filter(idempotency_key=idempotency_key).first()
        if existing is not None:
            created_events.append(existing)
            continue

        units = entry.units_for(link.line_count, link.complexity)
        try:
            with transaction.atomic():
                event = ServiceUsageEvent.objects.create(
                    tenant=wo.tenant,
                    subscription=subscription,
                    work_order=wo,
                    deliverable=deliverable,
                    document_link=link,
                    event_type=ServiceUsageEvent.EventType.USAGE,
                    source_type=link.document_type,
                    source_id=link.document_id,
                    line_count_snapshot=link.line_count,
                    # مصدرُ العدد يُثبَّت على الحدث كما يُثبَّت العددُ نفسُه: مَن يراجع
                    # اعتراضاً على الوحدات لاحقاً يحتاج أن يعرف هل رُصد أم صُرِّح به.
                    line_count_source=link.line_count_source,
                    catalog_version=catalog.version,
                    units=units,
                    chargeable_to_customer=chargeable_to_customer,
                    creditable_to_employee=creditable_to_employee,
                    employee=wo.assignee,
                    approved_by=reviewed_by if getattr(reviewed_by, "pk", None) else None,
                    approved_at=now,
                    period_start=subscription.period_start,
                    period_end=subscription.period_end,
                    idempotency_key=idempotency_key,
                    correlation_id=str(correlation_id or "")[:64],
                )
        except IntegrityError:
            # تسابقٌ نادر على نفس مفتاح idempotency: الفائزُ الآخر أنشأ الصفّ، فنقرؤه بدل تكراره.
            created_events.append(ServiceUsageEvent.objects.get(idempotency_key=idempotency_key))
            continue

        _apply_usage_event_to_quota(subscription, event=event)
        created_events.append(event)

    return created_events


@transaction.atomic
def approve_work_order_deliverable_with_usage(
    *, deliverable: WorkOrderDeliverable, reviewed_by, correlation_id: str = "",
) -> tuple[WorkOrderDeliverable, list[ServiceUsageEvent]]:
    """يعتمد مُسلَّماً ويولّد أحداث دفتر استخدامه في معاملة ذرّية واحدة.

    ترتيب القفل: ServiceSubscription -> WorkOrderDeliverable. الاشتراكُ يُقفَل
    هنا **أولاً** كي لا يخالف تركيبُ `review_work_order_deliverable` (يقفل
    WorkOrderDeliverable وحده) مع `generate_usage_events_for_deliverable` (يقفل
    ServiceSubscription وحده) الترتيبَ المعلَن — كلُّ دالّةٍ على حدةٍ تقفل نموذجاً
    واحداً فسلامتُها الذاتيةُ لا تكفي عند التركيب.
    """
    deliv_pk = getattr(deliverable, "pk", deliverable)
    preliminary = WorkOrderDeliverable.objects.select_related("work_order").get(pk=deliv_pk)
    ServiceSubscription.objects.select_for_update().filter(tenant_id=preliminary.work_order.tenant_id).first()

    updated = review_work_order_deliverable(
        deliverable=preliminary,
        review_status=WorkOrderDeliverable.ReviewStatus.APPROVED,
        reviewed_by=reviewed_by,
    )
    events = generate_usage_events_for_deliverable(
        deliverable=updated, reviewed_by=reviewed_by, correlation_id=correlation_id,
    )
    return updated, events


@transaction.atomic
def reverse_usage_event(
    *, usage_event: ServiceUsageEvent, reason: str, actor=None, correlation_id: str = "",
) -> ServiceUsageEvent:
    """يعكس حدث استخدامٍ سابقاً — لا حذف ولا أرقام سالبة مجهولة (القصص ١٩، ٥٨).

    ترتيب القفل: ServiceSubscription -> ServiceUsageEvent.
    """
    reason = str(reason or "").strip()
    if not reason:
        raise UsageLedgerError("reversal_reason_required", "سبب العكس مطلوب.")

    ue_pk = getattr(usage_event, "pk", usage_event)
    preliminary = ServiceUsageEvent.objects.get(pk=ue_pk)
    subscription = ServiceSubscription.objects.select_for_update().get(pk=preliminary.subscription_id)
    locked = ServiceUsageEvent.objects.select_for_update().get(pk=ue_pk)

    if locked.event_type != ServiceUsageEvent.EventType.USAGE:
        raise UsageLedgerError("not_reversible", "لا يمكن عكس حدثٍ ليس من نوع استخدام.")
    if ServiceUsageEvent.objects.filter(reversed_event_id=locked.pk).exists():
        raise UsageLedgerError("already_reversed", "هذا الحدث معكوسٌ بالفعل.")

    idempotency_key = f"platform_ops:usage:reversal:{locked.pk}"
    reversal = ServiceUsageEvent.objects.create(
        tenant=locked.tenant,
        subscription=subscription,
        work_order_id=locked.work_order_id,
        deliverable_id=locked.deliverable_id,
        document_link_id=locked.document_link_id,
        event_type=ServiceUsageEvent.EventType.REVERSAL,
        source_type=locked.source_type,
        source_id=locked.source_id,
        line_count_snapshot=locked.line_count_snapshot,
        # مصدرُ العدد ينتقل مع العكس: دفترٌ يعكس حدثاً مرصوداً ويسجّله «مُصرَّحاً به»
        # يكذب على من يراجع اعتراضاً على الوحدات.
        line_count_source=locked.line_count_source,
        catalog_version=locked.catalog_version,
        units=locked.units,
        chargeable_to_customer=locked.chargeable_to_customer,
        creditable_to_employee=locked.creditable_to_employee,
        employee=locked.employee,
        approved_by=actor if getattr(actor, "pk", None) else None,
        approved_at=timezone.now(),
        period_start=locked.period_start,
        period_end=locked.period_end,
        idempotency_key=idempotency_key,
        reversed_event=locked,
        reason=reason[:500],
        correlation_id=str(correlation_id or "")[:64],
    )
    _apply_usage_event_to_quota(subscription, event=reversal)
    return reversal
