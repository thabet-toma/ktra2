import logging
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models.functions import Coalesce
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError as DRFValidationError
from rest_framework.response import Response

from accounting.services import attach_partner_posted_balance, unpost_document
from core.access import require_perm, requires_perm, user_has_perm
from core.activity import (
    build_activity_changes,
    build_document_snapshot_changes,
    build_line_changes,
    describe_activity_changes,
    log_activity,
    log_view,
    snapshot_document_lines,
    snapshot_fields,
)
from core.concurrency import OptimisticConcurrencyMixin
from core.pagination import EnforcedPageNumberPagination
from core.api_defaults import ApiAuthAndUser, PagePartnerBalanceMixin, POSTED_DOC_WARNING
from core.plans import enforce_limits
from core.posted_text import PostedTextEditMixin
from core.tenant_utils import get_branch, get_tenant
from core.terminology import term as tenant_term
from inventory.models import (
    COGS_METHOD_AVCO,
    COGS_METHOD_FIFO,
    COGS_METHOD_LAST_PURCHASE,
    COGS_METHOD_STANDARD,
)
from .models import (
    CreditDebitNote,
    CustomerPayment,
    DeliveryOrder,
    SalesInvoice,
    SalesInvoiceLine,
    SalesOrder,
    SalesQuotation,
    SalesQuotationLine,
    SalesSettings,
)
from .serializers import (
    CreditDebitNoteSerializer,
    CustomerPaymentSerializer,
    DeliveryOrderListSerializer,
    DeliveryOrderSerializer,
    SalesInvoiceListSerializer,
    SalesInvoiceSerializer,
    SalesOrderSerializer,
    SalesQuotationListSerializer,
    SalesQuotationSerializer,
    SalesSettingsSerializer,
)
from .services import (
    COST_VARIANCE_RESOLVE_FAILED_ERROR,
    allocate_customer_payment,
    deallocate_customer_payment,
    attach_payment_voucher,
    collect_invoice_payment,
    cancel_quotation,
    cancel_sales_order,
    confirm_sales_order,
    convert_order_to_invoice,
    convert_quotation_to_invoice,
    convert_quotation_to_order,
    cost_variance_account_error,
    default_cost_variance_account_error,
    document_delete_allowed,
    duplicate_invoice_for_today,
    last_month_invoice_for_customer,
    log_order_activity,
    current_approval_issue,
    record_customer_approval,
    record_order_deposit,
    restore_customer_approval,
    snapshot_customer_approval,
    credit_preview_for_sale,
    customer_price_list,
    save_customer_quotes,
    deliver_delivery_order,
    deliver_invoice_lines,
    drop_approval_if_changed,
    get_or_create_sales_settings,
    guard_invoice_payments_before_unpost,
    invoice_profits,
    linked_return_credit_summary,
    last_sale_price,
    next_invoice_number,
    cancel_credit_debit_note,
    default_note_counter_account,
    post_credit_debit_note,
    unpost_credit_debit_note,
    post_customer_payment,
    post_sales_invoice,
    recalculate_invoice_amounts,
    release_auto_cash_settlement,
    release_auto_sales_return_refund,
    release_sales_serials,
    remaining_delivery_lines,
    resolve_default_account,
    resolve_default_cost_variance_account,
    revert_returned_sales_serials,
    suggest_fifo_allocations,
    unpost_customer_payment,
)
from django.utils import timezone

logger = logging.getLogger(__name__)

# تفصيل حركة التعديل في سجل النشاط: ما الذي يُقارَن قبل الحفظ وبعده، وبأي اسم
# عربي يُعرض. البنود تُقارَن بالمنتج فيظهر «أضاف/حذف منتجاً» و«غيّر السعر من…إلى».
INVOICE_ACTIVITY_FIELD_LABELS = {
    "customer": "العميل",
    "invoice_date": "تاريخ الفاتورة",
    "due_date": "تاريخ الاستحقاق",
    "invoice_type": "نوع الفاتورة",
    "invoice_discount": "خصم الفاتورة",
    "discount_percent": "نسبة الخصم",
    "exchange_rate": "سعر الصرف",
    "notes": "الملاحظات",
}
INVOICE_ACTIVITY_LINE_LABELS = {
    "quantity": "الكمية",
    "unit_price": "السعر",
    "line_discount": "خصم البند",
}


def _invoice_line_snapshot(invoice):
    """لقطة بنود الفاتورة من القاعدة — لا من ذاكرة prefetch (تكون قديمة بعد الحفظ)."""
    lines = SalesInvoiceLine.objects.filter(invoice=invoice).select_related("product")
    return snapshot_document_lines(
        lines,
        label=lambda line: (
            line.product.name_ar or line.product.name_en or line.product.sku
        ),
        fields=INVOICE_ACTIVITY_LINE_LABELS,
    )


def _customer_approval_action(view, request, *, perm):
    """جسم نقطة `customer-approval/` للأنواع الثلاثة — تنفيذٌ واحد (`customer_approval.py`).

    Body: { "status": "pending|approved|rejected", "by_name": str, "note": str }
    `If-Match` قديم ⇒ 412 قبل أيّ كتابة؛ والاستجابة تحمل `ETag` الجديد (`finalize_response`).
    """
    require_perm(request, perm)
    doc = view.get_object()
    stale = view.precondition_failed(request, doc)
    if stale is not None:
        return stale
    data = request.data if hasattr(request.data, "get") else {}
    try:
        record_customer_approval(
            doc, status=data.get("status"), by_name=data.get("by_name"),
            note=data.get("note"), request=request,
        )
    except ValidationError as e:
        return Response({"error": "؛ ".join(e.messages)}, status=status.HTTP_400_BAD_REQUEST)
    return Response(view.get_serializer(doc).data)


class SalesInvoiceViewSet(
    OptimisticConcurrencyMixin, PostedTextEditMixin, PagePartnerBalanceMixin, viewsets.ModelViewSet,
):
    # المرحّلة: ملاحظتها وحدها تُعدَّل (`core.posted_text`) — وذيل وصف قيدها يتبعها.
    posted_text_entity_type = "sales_invoice"
    posted_text_perm = "sales.invoice.edit"

    def is_posted_document(self, instance) -> bool:
        return instance.status == SalesInvoice.STATUS_POSTED

    def posted_text_label(self, instance) -> str:
        return instance.invoice_number

    def posted_text_partner_ids(self, instance) -> list:
        return [instance.customer_id]

    def sync_posted_text(self, instance, before) -> None:
        from sales.services.flow import sync_sales_invoice_journal_text

        sync_sales_invoice_journal_text(instance, before, user=self.request.user)

    # P0-5: ترقيم إلزامي — SalesInvoicesPage مُرقَّمة أصلاً، والمحرّرات على
    # نقطة lookup المحدودة (مصفوفة خام بسقف 500، لا يمسّها ترقيم القائمة).
    pagination_class = EnforcedPageNumberPagination
    authentication_classes = ApiAuthAndUser["authentication_classes"]
    permission_classes = ApiAuthAndUser["permission_classes"]
    partner_balance_spec = ("customer_id", False, "customer_balance")

    queryset = SalesInvoice.objects.all().select_related(
        "customer", "currency", "journal", "tenant"
    )

    def get_serializer_class(self):
        if self.action in {"list", "lookup"}:
            return SalesInvoiceListSerializer
        return SalesInvoiceSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        tenant = get_tenant(self.request)
        if not tenant:
            return qs.none()
        qs = qs.filter(tenant_id=tenant.TenantID)
        # القائمة تأخذ الرصيد من `PagePartnerBalanceMixin` باستعلام واحد بعد
        # الترقيم؛ الاستعلام الفرعي هنا للصف الواحد (المستند المفتوح) فقط.
        if self.action not in {"list", "lookup"}:
            from accounting.services import annotate_partner_posted_balance
            qs = annotate_partner_posted_balance(
                qs, "customer_id", supplier=False, alias="customer_balance",
            )
        else:
            # T-INTENT: مجموع الشيكات المرفقة يُحقن مرّةً للصفحة كلّها، فتقرأه
            # `invoice_pending_payment_total` بلا استعلامٍ لكل صفّ.
            from accounting.models import Cheque

            # Coalesce لا لتجميل الصفر: بدونه يعود التعليق `None` للفاتورة بلا
            # شيكات فيسقط المُسلسِل إلى الاستعلام الاحتياطي لكل صفّ — أي عكس
            # الغاية تماماً.
            qs = qs.annotate(
                pending_cheques_total=Coalesce(
                    models.Subquery(
                        Cheque.objects.filter(
                            sales_invoice_id=models.OuterRef("pk"), status="Draft",
                            customer_payment__isnull=True,
                        )
                        .values("sales_invoice_id")
                        .annotate(total=models.Sum("amount"))
                        .values("total")[:1],
                        output_field=models.DecimalField(max_digits=18, decimal_places=2),
                    ),
                    models.Value(Decimal("0.00")),
                    output_field=models.DecimalField(max_digits=18, decimal_places=2),
                ),
            )
        # task11 M4: الفرع النشط يرى فواتيره فقط (الرئيسي يشمل القديمة بلا فرع)
        branch = get_branch(self.request, tenant)
        if branch is not None:
            if branch.is_main:
                qs = qs.filter(models.Q(branch=branch) | models.Q(branch__isnull=True))
            else:
                qs = qs.filter(branch=branch)
        status_param = self.request.query_params.get("status")
        if status_param:
            qs = qs.filter(status=status_param)
        cid = self.request.query_params.get("customer")
        if cid:
            qs = qs.filter(customer_id=cid)
        invoice_type = self.request.query_params.get("invoice_type")
        if invoice_type:
            qs = qs.filter(invoice_type=invoice_type)
        payment_status = self.request.query_params.get("payment_status")
        if payment_status == "paid":
            qs = qs.filter(grand_total__gt=0, amount_paid__gte=models.F("grand_total"))
        elif payment_status == "partially_paid":
            qs = qs.filter(
                grand_total__gt=0, amount_paid__gt=0,
                amount_paid__lt=models.F("grand_total"),
            )
        elif payment_status == "unpaid":
            qs = qs.filter(models.Q(grand_total__lte=0) | models.Q(amount_paid__lte=0))
        elif payment_status == "overdue":
            # T-DUE: «متأخرة» بُعدٌ فوق حالة الدفع لا قيمةٌ رابعة فيها — عليها
            # متبقٍّ **و**استحقاقها مضى. نفس قاعدة جانب الشراء.
            from django.utils import timezone
            qs = qs.filter(
                due_date__isnull=False,
                due_date__lt=timezone.localdate(),
                grand_total__gt=0,
                amount_paid__lt=models.F("grand_total"),
            )
        date_from = self.request.query_params.get("date_from")
        if date_from:
            qs = qs.filter(invoice_date__gte=date_from)
        date_to = self.request.query_params.get("date_to")
        if date_to:
            qs = qs.filter(invoice_date__lte=date_to)
        search = self.request.query_params.get("search", "").strip()
        if search:
            qs = qs.filter(
                models.Q(invoice_number__icontains=search)
                | models.Q(customer__name__icontains=search)
                | models.Q(customer__legal_name__icontains=search)
            )
        if self.action not in {"list", "lookup"}:
            qs = qs.prefetch_related(
                "lines__product",
                "payment_allocations__payment__currency",
                "payment_allocations__payment__journal",
            )
        return qs.order_by("-invoice_date", "-id")

    @action(detail=False, methods=["get"], url_path="lookup")
    def lookup(self, request):
        """Bounded raw-array invoice choices for editors without page controls."""
        try:
            limit = int(request.query_params.get("limit", 200))
        except (TypeError, ValueError):
            limit = 200
        limit = min(max(limit, 1), 500)
        rows = list(self.get_queryset()[:limit])
        spec = self.partner_balance_spec
        attach_partner_posted_balance(rows, spec[0], supplier=spec[1], attr=spec[2])
        return Response(self.get_serializer(rows, many=True).data)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        instance = serializer.instance
        headers = self.get_success_headers(serializer.data)
        data = serializer.data
        if getattr(instance, "_cogs_warnings", None):
            data["cogs_warnings"] = instance._cogs_warnings
        if hasattr(instance, "_auto_post_error") and instance._auto_post_error:
            data["auto_post_error"] = instance._auto_post_error
        return Response(data, status=status.HTTP_201_CREATED, headers=headers)

    def perform_create(self, serializer):
        require_perm(self.request, "sales.invoice.create")
        tenant = get_tenant(self.request)
        if tenant is None:
            raise DRFValidationError(
                {
                    "tenant": (
                        "لم يتم تحديد الشركة أو أنها غير موجودة. تأكد من إرسال "
                        "X-Tenant-Id في الهيدر وأن الشركة بهذا المعرّف موجودة في قاعدة البيانات "
                        "(أنشئ/أضف Tenant، أو اضبط tenantId في إعدادات الواجهة)."
                    )
                }
            )
        # T-PLANLIMITS: حدّ الخطة يُفحص قبل الحفظ — الفاتورة المحفوظة ثم المرفوضة
        # تبقى محسوبة ضمن الحدّ.
        enforce_limits(tenant, "sales.invoices", "documents.invoices")
        # ترحيل تلقائي إذا فُعِّل الإعداد وطلب المستخدم ذلك (أو auto_post من الـ body)
        auto_flag = self.request.data.get("auto_post")
        ss = get_or_create_sales_settings(tenant) if tenant else None
        should_auto = False
        if auto_flag is True or str(auto_flag).lower() == "true":
            require_perm(self.request, "sales.invoice.post")
            should_auto = True
        elif (
            auto_flag in (None, "")
            and ss
            and ss.auto_post_invoices
            and user_has_perm(self.request.user, tenant, "sales.invoice.post")
        ):
            should_auto = True
        invoice = serializer.save(
            tenant=tenant,
            branch=get_branch(self.request, tenant),
            created_by=self.request.user if self.request.user.is_authenticated else None,
        )
        if should_auto and invoice and invoice.status == SalesInvoice.STATUS_DRAFT:
            try:
                post_sales_invoice(invoice, user=self.request.user)
            except Exception as e:  # noqa: BLE001
                # Store error on invoice for later inspection
                invoice._auto_post_error = str(e)
        # الإنشاء يُسجَّل بمحتواه كاملاً لا بجملةٍ مجرّدة: كل بندٍ أُضيف بكميته
        # وسعره، وحقول الترويسة المملوءة. بلا هذا يبقى «إنشاء فاتورة» سطراً لا
        # يُساءَل عليه — والمقارنة اللاحقة بالتعديلات تفقد نقطة الأصل.
        changes = build_document_snapshot_changes(
            header=snapshot_fields(invoice, INVOICE_ACTIVITY_FIELD_LABELS),
            lines=_invoice_line_snapshot(invoice),
            labels=INVOICE_ACTIVITY_FIELD_LABELS,
            line_labels=INVOICE_ACTIVITY_LINE_LABELS,
        )
        details = describe_activity_changes(changes)
        log_activity(
            action="create", entity_type="sales_invoice", entity_id=invoice.id,
            entity_label=invoice.invoice_number,
            description=f"إنشاء فاتورة مبيعات — {details}" if details else "إنشاء فاتورة مبيعات",
            metadata={"changes": changes} if changes else None,
            partner_ids=[invoice.customer_id],
            request=self.request,
        )

    def retrieve(self, request, *args, **kwargs):
        response = super().retrieve(request, *args, **kwargs)
        obj = self.get_object()
        log_view(
            entity_type="sales_invoice", entity_id=obj.id,
            entity_label=obj.invoice_number, request=request,
        )
        return response

    def perform_update(self, serializer):
        require_perm(self.request, "sales.invoice.edit")
        instance = serializer.instance
        if instance is not None and instance.status != SalesInvoice.STATUS_DRAFT:
            raise DRFValidationError(
                {"detail": POSTED_DOC_WARNING, "can_unpost": True},
            )
        before_header = snapshot_fields(instance, INVOICE_ACTIVITY_FIELD_LABELS)
        before_lines = _invoice_line_snapshot(instance)
        invoice = serializer.save()
        changes = build_activity_changes(
            before=before_header,
            after=snapshot_fields(invoice, INVOICE_ACTIVITY_FIELD_LABELS),
            labels=INVOICE_ACTIVITY_FIELD_LABELS,
        ) + build_line_changes(
            before=before_lines,
            after=_invoice_line_snapshot(invoice),
            labels=INVOICE_ACTIVITY_LINE_LABELS,
        )
        details = describe_activity_changes(changes)
        logger.info(
            "Sales invoice %s edited by %s with %s change(s).",
            invoice.invoice_number, getattr(self.request.user, "username", "—"), len(changes),
        )
        log_activity(
            action="update", entity_type="sales_invoice", entity_id=invoice.id,
            entity_label=invoice.invoice_number,
            description=f"تعديل فاتورة مبيعات — {details}" if details else "تعديل فاتورة مبيعات",
            metadata={"changes": changes} if changes else None,
            partner_ids=[invoice.customer_id],
            request=self.request,
        )
        # موافقة الزبون (T2): تغيّر البنود/المبالغ بعدها يُسقطها؛ الملاحظة وحدها لا.
        drop_approval_if_changed(invoice, request=self.request)

    def destroy(self, request, *args, **kwargs):
        require_perm(request, "sales.invoice.delete")
        instance = self.get_object()
        if instance.status != SalesInvoice.STATUS_DRAFT:
            return Response(
                {"detail": POSTED_DOC_WARNING, "can_unpost": True},
                status=status.HTTP_400_BAD_REQUEST,
            )
        # T-ARINT: نفس حارس إلغاء الترحيل — حذف فاتورة عليها سند قبض مرحّل
        # (شكل قديم فاسد) يُيتّم قيد السند فيبقى دائن الذمم بلا مقابل.
        try:
            guard_invoice_payments_before_unpost(instance, action_label="حذف")
        except ValidationError as e:
            return Response(
                {"error": "؛ ".join(e.messages)}, status=status.HTTP_400_BAD_REQUEST
            )
        inv_id, inv_no, customer_id = instance.id, instance.invoice_number, instance.customer_id
        # لقطة ما ستحمله الفاتورة إلى العدم — بعد `destroy` لا يبقى ما يُقرأ منه.
        deleted_changes = build_document_snapshot_changes(
            header=snapshot_fields(instance, INVOICE_ACTIVITY_FIELD_LABELS),
            lines=_invoice_line_snapshot(instance),
            labels=INVOICE_ACTIVITY_FIELD_LABELS,
            line_labels=INVOICE_ACTIVITY_LINE_LABELS,
            removed=True,
        )
        # T-INTENT: شيكات النيّة تموت مع مستندها. الرابط `SET_NULL`، فبدون هذا
        # يترك حذفُ المسودة شيكاتٍ مسودةً يتيمة لا يراها أحد ولا يكنسها شيء —
        # وكان الحارس القديم يمنع الحذف كلّه (برسالة إلغاء ترحيلٍ لا معنى لها
        # هنا) لمجرّد وجودها.
        from accounting.models import Cheque

        Cheque.objects.filter(
            sales_invoice=instance, status="Draft", customer_payment__isnull=True,
        ).delete()
        # #222: بطاقات هذه الفاتورة معلَّقة (المسودّة لا تُنشئ بطاقة) — وبحذفها
        # لم يعد لها بيعٌ يعود. تبقى صفوفاً مؤرَّخة لا تُحذف: سجلُّ الجهاز عند
        # الزبون لا يختفي لأن ورقةً حُذفت عندنا.
        from after_sales.services import on_sale_cancelled

        on_sale_cancelled(instance)
        response = super().destroy(request, *args, **kwargs)
        deleted_details = describe_activity_changes(deleted_changes)
        log_activity(
            action="delete", entity_type="sales_invoice", entity_id=inv_id,
            entity_label=inv_no,
            description=(
                f"حذف فاتورة مبيعات — {deleted_details}" if deleted_details
                else "حذف فاتورة مبيعات"
            ),
            metadata={"changes": deleted_changes} if deleted_changes else None,
            request=request, partner_ids=[customer_id],
        )
        return response

    @action(detail=True, methods=["post"], url_path="unpost")
    @requires_perm("sales.invoice.unpost")
    def unpost_invoice(self, request, pk=None):
        """تراجع عن الترحيل: حذف كل قيود الفاتورة وحركات مخزونها وإرجاعها مسودة."""
        invoice = self.get_object()
        if invoice.status != SalesInvoice.STATUS_POSTED:
            return Response(
                {"error": "الفاتورة غير مرحّلة."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            with transaction.atomic():
                # #245: فاتورةٌ استُبدل جهازٌ منها تحت الكفالة لا يُلغى ترحيلها.
                from inventory.serials import assert_no_defective_units

                assert_no_defective_units(invoice)
                # T-ARINT: سند التسوية النقدية التلقائي من إنتاج الترحيل نفسه —
                # يُحرَّر (قيوده + صفوفه) ذرّياً معه، فلا يبقى معلّقاً ولا يتكرّر
                # عند إعادة الترحيل. سندات المستخدم يحرسها الفحص التالي فتُمنع.
                released = release_auto_cash_settlement(invoice, user=request.user)
                # issue #167: تحرير سند ردّ الدفعة التلقائي وإرجاع الشيكات إلى المحفظة
                release_auto_sales_return_refund(invoice, user=request.user)
                guard_invoice_payments_before_unpost(invoice)
                # الوحدات المُرقَّمة تعود للمخزن مع مخزونها؛ ما اختاره المستخدم يبقى
                # على البند فتستهلك إعادة الترحيل الوحدات ذاتها.
                release_sales_serials(invoice)
                # ومرجعُ البيع يعكس ما أعاده: وحداتُه تعود «مُباعة» على بيعها
                # الأصلي، ويُرفض الإلغاء إن تحرّكت إحداها بعده.
                if invoice.invoice_kind == SalesInvoice.INVOICE_KIND_SALE_RETURN:
                    revert_returned_sales_serials(invoice)
                # THA-24 × #222: بطاقة الكفالة **تُعلَّق ولا تُحذف** — هويّتها
                # مرساةُ أوامر الصيانة ورمزِ الشهادة، وإعادة الترحيل تُحييها
                # بنفس الـ`id`. ومرجعُ البيع يعكس ما أنهاه هو. اليدوية لا تُمَسّ.
                from after_sales.services import (
                    on_sale_unposted,
                    on_sales_return_unposted,
                )

                if invoice.invoice_kind == SalesInvoice.INVOICE_KIND_SALE_RETURN:
                    on_sales_return_unposted(invoice)
                else:
                    on_sale_unposted(invoice)
                result = unpost_document(
                    tenant_id=invoice.tenant_id,
                    reference_id=invoice.id,
                    journal_reference_types=["SALES_INVOICE", "SALES_DELIVERY_COGS"],
                    stock_reference_types=["SALE", "STOCK_ISSUE"],
                    user=request.user,
                    document_label=f"{tenant_term(invoice.tenant, 'doc.sales_invoice')} {invoice.invoice_number}",
                    recycle=True,
                )
                invoice.status = SalesInvoice.STATUS_DRAFT
                invoice.journal = None
                # آمن الآن: الحارس أعلاه أثبت ألّا سند قبض مرحّلاً بقي على
                # الفاتورة، فلا يبقى تحصيل حيّ بينما تعود «غير مدفوعة».
                invoice.amount_paid = Decimal("0")
                invoice.delivery_status = SalesInvoice.DELIVERY_NOT
                invoice.save(update_fields=[
                    "status", "journal", "amount_paid", "delivery_status", "updated_at",
                ])
                # حركات المخزون عُكِست أعلاه ⇒ تُصفَّر الكميات المسلَّمة وتُحذف
                # الإرساليات المبنية عليها (تُعاد بالتسليم بعد إعادة الترحيل).
                # THA-18: اللقطة تخصّ مستنداً مرحَّلاً — والفاتورة عادت مسودة،
                # فتعود تتبع اسم المنتج الحي وتتجمّد من جديد عند إعادة الترحيل.
                invoice.lines.update(delivered_quantity=0, name_snapshot="")
                invoice.delivery_orders.all().delete()
                # إعادة الشيكات المرفقة إلى مسودة (عكس ترقيتها عند الترحيل).
                # CHQ-2: عبر خدمة الشيكات — تسجّل الرجوع في سجل الشيك وتغطّي
                # «مستلَم» أيضاً. الشيك المتحرك منعه الحارس أعلاه أصلاً.
                from accounting.models import Cheque
                from accounting.services import record_document_cheque_unposting

                record_document_cheque_unposting(
                    list(Cheque.objects.filter(
                        tenant_id=invoice.tenant_id, sales_invoice=invoice)),
                    user=request.user,
                )
        except ValidationError as e:
            # رسائل الحُرّاس عربية موجّهة للمستخدم — تُعاد نصّاً لا ['...'].
            return Response(
                {"error": "؛ ".join(e.messages)}, status=status.HTTP_400_BAD_REQUEST
            )
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        invoice.refresh_from_db()
        log_activity(
            action="unpost", entity_type="sales_invoice", entity_id=invoice.id,
            entity_label=invoice.invoice_number, description="إلغاء ترحيل فاتورة مبيعات",
            partner_ids=[invoice.customer_id],
            request=request,
        )
        ser = SalesInvoiceSerializer(invoice, context={"request": request})
        return Response({
            **ser.data,
            "unpost_result": {**result, "auto_settlements_released": released},
        })

    @action(detail=True, methods=["post"], url_path="duplicate")
    @requires_perm("sales.invoice.create")
    def duplicate_invoice(self, request, pk=None):
        """نسخ فاتورة كمسودة جديدة (نفس الأسطر والعميل)."""
        src = self.get_object()
        tenant = get_tenant(request)
        if not tenant:
            return Response({"error": "لا يوجد شركة (tenant)."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            with transaction.atomic():
                dup_branch = get_branch(request, tenant) or src.branch
                inv = SalesInvoice.objects.create(
                    tenant=tenant,
                    branch=dup_branch,
                    invoice_number=next_invoice_number(
                        tenant.TenantID, getattr(src, "book_number", 0), branch=dup_branch),
                    customer=src.customer,
                    invoice_date=timezone.localdate(),
                    due_date=src.due_date,
                    invoice_type=src.invoice_type,
                    currency=src.currency,
                    exchange_rate=src.exchange_rate,
                    invoice_discount=src.invoice_discount,
                    discount_percent=getattr(src, "discount_percent", 0) or 0,
                    stock_on_post=src.stock_on_post,
                    notes=src.notes,
                    revenue_account=src.revenue_account,
                    cash_or_bank_account=src.cash_or_bank_account,
                    accounts_receivable_account=src.accounts_receivable_account,
                    prices_include_tax=getattr(src, "prices_include_tax", False),
                    licensed_dealer_no=src.licensed_dealer_no or "",
                    settlement_invoice_no=src.settlement_invoice_no or "",
                    status=SalesInvoice.STATUS_DRAFT,
                )
                for line in src.lines.all():
                    SalesInvoiceLine.objects.create(
                        tenant=tenant,
                        invoice=inv,
                        product=line.product,
                        quantity=line.quantity,
                        unit_price=line.unit_price,
                        line_discount=line.line_discount,
                        tax_rate=line.tax_rate,
                        unit=line.unit or "",
                        warehouse=line.warehouse or "",
                        catalog_no=line.catalog_no or "",
                        expiry_date=line.expiry_date,
                        extra_quantity=line.extra_quantity,
                        line_tax_percent=line.line_tax_percent,
                    )
                lines = list(inv.lines.select_related("tax_rate", "tax_rate__tax_account"))
                recalculate_invoice_amounts(inv, lines)
                SalesInvoiceLine.objects.bulk_update(
                    lines,
                    ["line_total_excl_tax", "line_tax_amount"],
                )
                inv.save(
                    update_fields=[
                        "subtotal_excl_tax",
                        "tax_amount",
                        "grand_total",
                    ]
                )
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        log_activity(
            action="duplicate", entity_type="sales_invoice", entity_id=inv.id,
            entity_label=inv.invoice_number, description=f"نسخ من فاتورة {src.invoice_number}",
            partner_ids=[inv.customer_id],
            request=request,
        )
        ser = SalesInvoiceSerializer(inv, context={"request": request})
        return Response(ser.data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["post"], url_path="repeat-last-month")
    def repeat_last_month(self, request):
        """ISSUE #53 (قرار 22) — «كرّر فاتورة الشهر الماضي» بنقرة واحدة، لا
        مجدولٌ زمني ولا cron. تبحث عن آخر فاتورة بيع لهذا العميل ضمن الشهر
        الميلادي السابق وتنسخها بتاريخ اليوم ورقمٍ جديد من نفس الدفتر — نفس
        مسار `duplicate_invoice` أعلاه لكن المصدر مُكتشَف من العميل لا من pk
        صريح، فتكفي نقرةٌ واحدة من بطاقة العميل بلا اختيار الفاتورة يدوياً.
        """
        require_perm(request, "sales.invoice.create")
        tenant = get_tenant(request)
        if tenant is None:
            return Response(
                {"error": "لم يتم تحديد الشركة (X-Tenant-Id)."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        customer_id = request.data.get("customer_id") or request.data.get("customer")
        if not customer_id:
            return Response({"error": "customer_id مطلوب."}, status=status.HTTP_400_BAD_REQUEST)
        source = last_month_invoice_for_customer(tenant.TenantID, customer_id)
        if source is None:
            return Response(
                {"error": "لا توجد فاتورة للشهر الماضي لهذا العميل."},
                status=status.HTTP_404_NOT_FOUND,
            )
        enforce_limits(tenant, "sales.invoices", "documents.invoices")
        try:
            invoice = duplicate_invoice_for_today(source, user=request.user)
        except ValueError as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        log_activity(
            action="duplicate", entity_type="sales_invoice", entity_id=invoice.id,
            entity_label=invoice.invoice_number,
            description=f"تكرار فاتورة الشهر الماضي — نسخ من {source.invoice_number}",
            partner_ids=[invoice.customer_id],
            request=request,
        )
        ser = SalesInvoiceSerializer(invoice, context={"request": request})
        return Response(ser.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="post")
    @requires_perm("sales.invoice.post")
    def post_invoice(self, request, pk=None):
        invoice = self.get_object()
        refund_choice = (
            request.data.get("refund")
            if isinstance(request.data, dict) and "refund" in request.data
            else None
        )
        # T3: تحذير الموافقة يُقرأ قبل الترحيل (حالة المستند وقتها)؛ المنع يرفعه post_sales_invoice.
        approval_warning = current_approval_issue(invoice)
        try:
            post_sales_invoice(invoice, user=request.user, refund_choice=refund_choice)
        except ValidationError as e:
            # `str(ValidationError)` يطبع تمثيل بايثون (`['…']`) — أول رسالة يراها
            # المستخدم من الحارس يجب أن تكون جملةً، كما في جانب الشراء.
            return Response(
                {"error": e.message if hasattr(e, "message") else "؛ ".join(e.messages)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        invoice.refresh_from_db()
        log_activity(
            action="post", entity_type="sales_invoice", entity_id=invoice.id,
            entity_label=invoice.invoice_number, description="ترحيل فاتورة مبيعات",
            partner_ids=[invoice.customer_id],
            request=request,
        )
        ser = SalesInvoiceSerializer(invoice, context={"request": request})
        data = dict(ser.data)
        refund_summary = getattr(invoice, "_refund_summary", None)
        if refund_summary is not None:
            data["refund_summary"] = refund_summary
        if getattr(invoice, "_cogs_warnings", None):
            data["cogs_warnings"] = invoice._cogs_warnings
        if approval_warning:
            data["customer_approval_warning"] = approval_warning
        return Response(data)

    @action(detail=True, methods=["post"], url_path="collect")
    @requires_perm("sales.payment.create")
    def collect(self, request, pk=None):
        """T2 — تحصيل الفاتورة من داخلها: نقد + شيكات + رصيد العميل، بعملية ذرّية.

        Body:
            {
                "cash": "60.00",
                "cash_account_id": 12,
                "cheques": [
                    {"cheque_number": "12345", "amount": "40",
                     "due_date": "2026-09-01", "bank_name": "..."}
                ],
                "from_on_account": [{"payment_id": 7, "amount": "20"}],
                "post_invoice": true,
                "payment_date": "2026-07-01"
            }

        يُنتج **سند قبض واحداً مرحّلاً** بكل ما دُفع نقداً وشيكاتٍ، ويخصم ما
        اختير من رصيد العميل ربطاً بلا قيد جديد. الفشل في أي خطوة يُرجع كل شيء.
        """
        invoice = self.get_object()
        want_post = bool(request.data.get("post_invoice"))
        if want_post:
            require_perm(request, "sales.invoice.post")
        try:
            payment = collect_invoice_payment(
                invoice,
                cash=request.data.get("cash"),
                cash_account_id=request.data.get("cash_account_id"),
                cheques=request.data.get("cheques") or [],
                from_on_account=request.data.get("from_on_account") or [],
                post_invoice=want_post,
                payment_date=request.data.get("payment_date") or None,
                exchange_rate=request.data.get("exchange_rate"),
                user=request.user,
            )
        except ValidationError as e:
            # رسائل الحُرّاس عربية موجّهة للمستخدم — تُعاد جملةً لا ['...'].
            return Response(
                {"error": e.message if hasattr(e, "message") else "؛ ".join(e.messages)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        invoice.refresh_from_db()
        log_activity(
            action="payment", entity_type="sales_invoice", entity_id=invoice.id,
            entity_label=invoice.invoice_number,
            description="تحصيل من داخل الفاتورة" + (" + ترحيل" if want_post else ""),
            partner_ids=[invoice.customer_id],
            request=request,
        )
        ser = SalesInvoiceSerializer(invoice, context={"request": request})
        data = {**ser.data, "payment_id": payment.pk if payment is not None else None}
        if getattr(invoice, "_cogs_warnings", None):
            data["cogs_warnings"] = invoice._cogs_warnings
        return Response(data)

    @action(detail=True, methods=["post"], url_path="payment-voucher")
    @requires_perm("sales.payment.create")
    def payment_voucher(self, request, pk=None):
        """T-INTENT — يربط نيّة الدفع (نقد + شيكات) بمسودة الفاتورة.

        Body:
            {
                "cash_amount": "100.00",
                "cash_account_id": 12,
                "cheques": [
                    {"cheque_number": "12345", "amount": "50", "bank_name": "...",
                     "due_date": "2026-06-01", "issue_date": "2026-05-20", "notes": ""}
                ]
            }
        بدلالة الاستبدال: كل نداء يحلّ محلّ ما سبقه، و`{cash_amount: 0,
        cheques: []}` يمسح النيّة. لا قيد ولا سند ولا `amount_paid` هنا —
        الترحيل يكنس النيّة في **سند قبض واحد** (`_settle_attached_cheques`).

        P-H-5: مرّر `"post": true` فيُربط ويُرحَّل ذرّياً في
        `transaction.atomic()` واحد عبر منسّق التحصيل (`attach_voucher_and_post`).
        للتحصيل الفوري المفصَّل (رصيد العميل، تاريخ دفع): `invoices/{id}/collect/`.
        """
        invoice = self.get_object()
        want_post = bool(request.data.get("post"))
        if want_post:
            require_perm(request, "sales.invoice.post")
        try:
            if want_post:
                from sales.services import attach_voucher_and_post
                attach_voucher_and_post(
                    invoice,
                    cash_amount=request.data.get("cash_amount", 0),
                    cash_account_id=request.data.get("cash_account_id"),
                    cheques=request.data.get("cheques") or [],
                    user=request.user,
                )
            else:
                attach_payment_voucher(
                    invoice,
                    cash_amount=request.data.get("cash_amount", 0),
                    cash_account_id=request.data.get("cash_account_id"),
                    cheques=request.data.get("cheques") or [],
                    user=request.user,
                )
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        invoice.refresh_from_db()
        log_activity(
            action="payment", entity_type="sales_invoice", entity_id=invoice.id,
            entity_label=invoice.invoice_number,
            description="سند قبض" + (" + ترحيل" if want_post else ""),
            partner_ids=[invoice.customer_id],
            request=request,
        )
        ser = SalesInvoiceSerializer(invoice, context={"request": request})
        data = dict(ser.data)
        if getattr(invoice, "_cogs_warnings", None):
            data["cogs_warnings"] = invoice._cogs_warnings
        return Response(data)

    @action(detail=False, methods=["get"], url_path="credit-preview")
    def credit_preview(self, request):
        """معاينة ائتمان العميل أثناء إدخال المسودة."""
        tenant = get_tenant(request)
        if not tenant:
            return Response({"error": "لا يوجد شركة (tenant)."}, status=status.HTTP_400_BAD_REQUEST)
        cid = request.query_params.get("customer")
        if not cid:
            return Response({"error": "باراميتر customer مطلوب."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            proposed = Decimal(str(request.query_params.get("proposed_total", "0")))
        except Exception:
            proposed = Decimal("0")
        inv_param = request.query_params.get("exclude_invoice")
        excl = int(inv_param) if inv_param and inv_param.isdigit() else None
        try:
            data = credit_preview_for_sale(
                tenant_id=tenant.TenantID,
                partner_id=int(cid),
                proposed_total=proposed,
                exclude_invoice_id=excl,
            )
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(data)

    @action(detail=False, methods=["get"], url_path="last-price")
    def last_price(self, request):
        """task18 DEF-C2: آخر سعر بيع لمنتج (واختيارياً لعميل) من فواتير مرحَّلة."""
        tenant = get_tenant(request)
        if not tenant:
            return Response({"error": "لا يوجد شركة (tenant)."}, status=status.HTTP_400_BAD_REQUEST)
        pid = request.query_params.get("product")
        if not pid or not pid.isdigit():
            return Response({"error": "باراميتر product مطلوب."}, status=status.HTTP_400_BAD_REQUEST)
        cid = request.query_params.get("customer")
        data = last_sale_price(
            tenant_id=tenant.TenantID,
            product_id=int(pid),
            customer_id=int(cid) if cid and cid.isdigit() else None,
        )
        return Response(data)

    @action(detail=False, methods=["get"], url_path="resolve-price")
    def resolve_price(self, request):
        """FEAT-2: السعر المقترح لبند بيع — آخر سعر دفعه هذا العميل لهذا المنتج.

        يفوّض إلى core.pricing (المصدر المشترك مع الشراء): آخر بيع للعميل ثم
        سعر البيع الافتراضي للمنتج ثم فارغ — مع تطبيع العملة وأساس الضريبة.
        """
        from core.pricing import resolve_sales_price

        tenant = get_tenant(request)
        if not tenant:
            return Response({"error": "لا يوجد شركة (tenant)."}, status=status.HTTP_400_BAD_REQUEST)
        pid = request.query_params.get("product")
        if not pid or not pid.isdigit():
            return Response({"error": "باراميتر product مطلوب."}, status=status.HTTP_400_BAD_REQUEST)
        cid = request.query_params.get("customer")
        rate = request.query_params.get("exchange_rate")
        cur = request.query_params.get("currency")
        inc = request.query_params.get("tax_inclusive")
        data = resolve_sales_price(
            tenant_id=tenant.TenantID,
            product_id=int(pid),
            customer_id=int(cid) if cid and cid.isdigit() else None,
            target_currency_id=int(cur) if cur and cur.isdigit() else None,
            target_exchange_rate=Decimal(str(rate)) if rate else Decimal("1"),
            target_tax_inclusive=str(inc).lower() in ("1", "true", "yes"),
        )
        return Response(data)

    @action(detail=False, methods=["get"], url_path="profits")
    def profits(self, request):
        """task18 DEF-C4: تقرير أرباح الفواتير (إيراد/تكلفة/ربح لكل فاتورة + إجماليات)."""
        tenant = get_tenant(request)
        if not tenant:
            return Response({"error": "لا يوجد شركة (tenant)."}, status=status.HTTP_400_BAD_REQUEST)
        cid = request.query_params.get("customer")
        customer_id = int(cid) if cid and cid.isdigit() else None
        data = invoice_profits(
            tenant_id=tenant.TenantID,
            branch=get_branch(request, tenant),
            date_from=request.query_params.get("date_from") or None,
            date_to=request.query_params.get("date_to") or None,
            customer_id=customer_id,
        )
        return Response(data)

    @action(detail=False, methods=["get"], url_path="next-number")
    def next_number(self, request):
        """معاينة رقم الفاتورة التالي بدون استهلاكه."""
        tenant = get_tenant(request)
        if not tenant:
            return Response({"error": "لا يوجد شركة (tenant)."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            book = int(request.query_params.get("book", 0))
        except (TypeError, ValueError):
            book = 0
        from .services import preview_next_invoice_number
        branch = get_branch(request, tenant)
        next_num = preview_next_invoice_number(tenant.TenantID, book, branch=branch)
        return Response({"next_number": next_num})

    @action(detail=True, methods=["post"], url_path="delivery-order")
    @requires_perm("sales.invoice.edit")
    def create_delivery_order(self, request, pk=None):
        """إرسالية «قيد التنفيذ» — لا تحرّك مخزوناً ولا قيداً، فتكفيها صلاحية التعديل.

        الإخراج الفعلي في `DeliveryOrderViewSet.deliver` وصلاحيته صلاحية الترحيل.
        """
        invoice = self.get_object()
        tenant = get_tenant(request)
        do = DeliveryOrder.objects.create(
            tenant_id=tenant.TenantID if tenant else invoice.tenant_id,
            invoice=invoice,
            notes=request.data.get("notes", "")[:500],
        )
        log_activity(
            action="create", entity_type="sales_delivery_note", entity_id=do.id,
            entity_label=do.delivery_number or f"#{do.id}",
            description=f"إنشاء إرسالية بيع قيد التنفيذ للفاتورة {invoice.invoice_number}",
            partner_ids=[invoice.customer_id], request=request,
        )
        return Response(DeliveryOrderSerializer(do).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get"], url_path="delivery-lines")
    def delivery_lines(self, request, pk=None):
        """بنود الفاتورة القابلة للتسليم (المفوتر/المسلَّم/المتبقي) — تغذّي نافذة التسليم."""
        invoice = self.get_object()
        return Response({
            "invoice_number": invoice.invoice_number,
            "delivery_status": invoice.delivery_status,
            "delivery_status_display": invoice.get_delivery_status_display(),
            "stock_on_post": invoice.stock_on_post,
            "lines": [
                {k: (str(v) if isinstance(v, Decimal) else v) for k, v in row.items()}
                for row in remaining_delivery_lines(invoice)
            ],
        })

    @action(detail=True, methods=["get"], url_path="returnable-lines")
    def returnable_lines(self, request, pk=None):
        """T-RETQTY: بنود الفاتورة الأصلية القابلة للإرجاع (المفوتر · المرتجع ·
        المتبقّي) — تغذّي شاشة «مرجع البيع» بنفس الأرقام التي يقيس بها الحارس
        الخادميّ، فلا يرى المستخدم رقماً ويُرفض بآخر. مرآة نقطة الشراء."""
        from sales.services import returnable_lines_for_invoice

        invoice = self.get_object()
        return Response({
            "original_invoice": invoice.pk,
            "invoice_number": invoice.invoice_number,
            "customer": invoice.customer_id,
            "customer_name": invoice.customer.name if invoice.customer_id else None,
            "lines": returnable_lines_for_invoice(
                invoice,
                exclude_invoice_id=(
                    int(request.query_params["exclude_invoice"])
                    if str(request.query_params.get("exclude_invoice") or "").isdigit()
                    else None
                ),
            ),
        })

    @action(detail=True, methods=["get"], url_path="refund-options")
    def refund_options(self, request, pk=None):
        """issue #167 م٤: بيانات حوار اختيار ردّ الدفعة عند ترحيل مرتجع البيع.

        مبنيّة على `calculate_sales_return_refund_caps` وحدها — لا تُعاد حساب
        السقوف هنا؛ نفس القاعدة التي يقيس بها الترحيل نفسه. مرآة `returnable-lines`
        في الشكل والصلاحية.
        """
        from sales.services import calculate_sales_return_refund_caps, recalculate_invoice_amounts

        invoice = self.get_object()
        if invoice.invoice_kind != SalesInvoice.INVOICE_KIND_SALE_RETURN:
            return Response({
                "applicable": False,
                "auto_refund_on_sales_return": False,
                "cash_cap": "0.00",
                "paper_cheques": [],
                "bank_uncollected_total": "0.00",
                "return_total": "0.00",
            })

        ss = get_or_create_sales_settings(invoice.tenant)
        recalculate_invoice_amounts(invoice)  # مسودّة قد لا يُخزَّن إجماليها بعد
        caps = calculate_sales_return_refund_caps(
            invoice.original_invoice, current_return=invoice,
        )
        # ما عند البنك ولا يُردّ الآن = ما لم يُحصَّل ناقصاً ما لا يزال ورقةً في
        # المحفظة (paper_cap) — الفرق هو حصراً الشيكات «برسم التحصيل».
        bank_uncollected_total = (
            caps["uncollected_cheques_total"] - caps["paper_cap"]
        )
        return Response({
            "applicable": invoice.original_invoice_id is not None,
            "auto_refund_on_sales_return": bool(ss.auto_refund_on_sales_return),
            "cash_cap": str(caps["cash_cap"]),
            "paper_cheques": [
                {
                    "id": c.id,
                    "cheque_number": c.cheque_number,
                    "amount": str(Decimal(str(c.amount or 0))),
                    "due_date": c.due_date.isoformat() if c.due_date else None,
                }
                for c in caps["paper_cheques"]
            ],
            "bank_uncollected_total": str(bank_uncollected_total),
            "return_total": str(Decimal(str(invoice.grand_total or 0))),
        })

    @action(detail=True, methods=["get"], url_path="stock-movements")
    def stock_movements(self, request, pk=None):
        """THA-132: أثر هذه الفاتورة على المخزون — تبويب «حركة المخزون».

        `get_object` هو حارس العزل (فاتورة شركة أخرى لا تُبلَغ أصلاً)، والخدمة
        تُنطَّق فوقه بـ`tenant_id`.

        الحمولة تحمل معها **سبب الفراغ** لا الصفوف وحدها: مسودّةٌ لم تُرحَّل،
        أو فاتورة `stock_on_post=False` تنتظر التسليم — حالتان صحيحتان تُقرآن
        كعطل إن عُرض لهما جدولٌ فارغ بلا تفسير.
        """
        from inventory.services import document_stock_movements
        from .services import SALES_STOCK_REFERENCE_TYPES

        invoice = self.get_object()
        data = document_stock_movements(
            tenant_id=invoice.tenant_id,
            reference_types=SALES_STOCK_REFERENCE_TYPES,
            reference_id=invoice.id,
        )
        data["is_posted"] = invoice.status == SalesInvoice.STATUS_POSTED
        data["stock_on_post"] = invoice.stock_on_post
        data["delivery_status"] = invoice.delivery_status
        data["delivery_status_display"] = invoice.get_delivery_status_display()
        return Response(data)

    @action(detail=True, methods=["get"], url_path="customer-ledger")
    def customer_ledger(self, request, pk=None):
        """THA-132: حركة حساب العميل حول هذه الفاتورة — رصيد قبلها وبعدها.

        يستهلك `partner_account_statement` نفسه الذي يغذّي كشف الحساب في بطاقة
        الطرف، مُمرَّراً إليه مرساةَ هذه الفاتورة. المطابقة **بالبناء**: نفس
        الدالة ونفس الحلقة الزمنية — لا حساب ثانٍ يمكن أن ينحرف.

        فاتورة بلا قيد (مسودّة) ⇒ `anchor = None` وحالةٌ معلنة: لم تمسّ الحساب
        بعد. ليست خطأً ولا صفراً.
        """
        from accounting.services import partner_account_statement

        invoice = self.get_object()
        if not invoice.customer_id:
            return Response({
                "results": [], "count": 0, "anchor": None,
                "closing_balance": "0", "customer_name": None,
                "reason": "no_customer",
            })
        try:
            limit = min(int(request.query_params.get("limit", 20)), 200)
        except (TypeError, ValueError):
            limit = 20
        data = partner_account_statement(
            tenant_id=invoice.tenant_id,
            partner_id=invoice.customer_id,
            is_supplier=False,
            limit=limit,
            anchor_reference_type="SALES_INVOICE",
            anchor_reference_id=invoice.id,
        )
        data["customer_name"] = invoice.customer.name if invoice.customer_id else None
        return Response(data)

    # ── THA-132: مرفقات الفاتورة ────────────────────────────────────────────
    # تُحفظ **فوراً** لا مع حفظ الفاتورة: الفاتورة المرحّلة لا تُعدَّل
    # (`POSTED_DOC_WARNING`)، فربطُ المرفق بمسار PATCH كان يعني عملياً أن لا
    # أحد يُرفق إيصالاً بعد الترحيل — وهو أكثر وقت يُحتاج فيه الإرفاق.
    ATTACHMENT_TABLE = "sales_invoices"

    @staticmethod
    def _attachment_row(att):
        return {
            "id": att.id,
            "url": att.file_path,
            "file_type": att.file_type or "Image",
            # الاسم غير مخزَّن في `SystemAttachment` — يُشتقّ من ذيل الرابط.
            "filename": (att.file_path or "").rsplit("/", 1)[-1] or "مرفق",
            "uploaded_at": att.uploaded_at.isoformat() if att.uploaded_at else None,
        }

    @action(detail=True, methods=["get", "post"], url_path="attachments")
    def attachments(self, request, pk=None):
        """مرفقات الفاتورة: قراءةً للجميع، وكتابةً بصلاحية التعديل.

        الرفع نفسه يمرّ من `core/media_views.py` (نقطة الاختناق الوحيدة، قاعدة
        `core.md` #7) فتُقاس بايتاته؛ هذه النقطة تربط الرابط الناتج بالفاتورة.
        """
        from core.models import SystemAttachment

        invoice = self.get_object()
        if request.method == "POST":
            require_perm(request, "sales.invoice.edit")
            url = str(request.data.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                return Response(
                    {"error": "رابط المرفق غير صالح."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            file_type = "PDF" if url.lower().endswith(".pdf") else "Image"
            att, _created = SystemAttachment.objects.get_or_create(
                tenant_id=invoice.tenant_id,
                related_table=self.ATTACHMENT_TABLE,
                related_id=invoice.id,
                file_path=url,
                defaults={"file_type": file_type},
            )
            log_activity(
                action="update", entity_type="sales_invoice", entity_id=invoice.id,
                entity_label=invoice.invoice_number, description="إرفاق ملف بالفاتورة",
                partner_ids=[invoice.customer_id], request=request,
            )
            return Response(
                self._attachment_row(att), status=status.HTTP_201_CREATED,
            )

        rows = SystemAttachment.objects.filter(
            tenant_id=invoice.tenant_id,
            related_table=self.ATTACHMENT_TABLE,
            related_id=invoice.id,
        ).order_by("id")
        return Response([self._attachment_row(a) for a in rows])

    @action(
        detail=True, methods=["delete"],
        url_path=r"attachments/(?P<attachment_id>[0-9]+)",
    )
    def delete_attachment(self, request, pk=None, attachment_id=None):
        """حذف مرفق واحد — مُنطاقٌ بالفاتورة وشركتها معاً.

        الفلترة بالشركة **وبالفاتورة** لا بالمعرّف وحده: معرّفٌ من فاتورة أخرى
        يعود «غير موجود» بدل أن يُحذف.
        """
        from core.models import SystemAttachment

        invoice = self.get_object()
        require_perm(request, "sales.invoice.edit")
        deleted, _ = SystemAttachment.objects.filter(
            id=attachment_id,
            tenant_id=invoice.tenant_id,
            related_table=self.ATTACHMENT_TABLE,
            related_id=invoice.id,
        ).delete()
        if not deleted:
            return Response(
                {"error": "المرفق غير موجود."}, status=status.HTTP_404_NOT_FOUND,
            )
        log_activity(
            action="update", entity_type="sales_invoice", entity_id=invoice.id,
            entity_label=invoice.invoice_number, description="حذف مرفق من الفاتورة",
            partner_ids=[invoice.customer_id], request=request,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["post"], url_path="customer-approval")
    def customer_approval(self, request, pk=None):
        """قرار الزبون على الفاتورة (بانتظار/وافق/اعترض) — صلاحية التعديل؛ مسموح بعد الترحيل."""
        return _customer_approval_action(self, request, perm="sales.invoice.edit")

    @action(detail=True, methods=["post"], url_path="deliver")
    @requires_perm("sales.invoice.post")
    def deliver(self, request, pk=None):
        """تسليم بنود مختارة من الفاتورة (إرسالية) — خصم مخزون + قيد تكلفة للمُسلَّم.

        Body: { "lines": [ { "line_id": int, "quantity": number }, ... ], "notes": str }
        """
        invoice = self.get_object()
        lines = request.data.get("lines")
        if not isinstance(lines, list):
            return Response(
                {"error": "أرسل قائمة البنود المراد تسليمها."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            delivery = deliver_invoice_lines(
                invoice,
                lines=lines,
                user=request.user,
                notes=str(request.data.get("notes", "") or "")[:500],
            )
        except ValidationError as e:
            msg = "؛ ".join(e.messages) if hasattr(e, "messages") else str(e)
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)
        except Exception:
            logger.exception("sales invoice deliver failed pk=%s", invoice.pk)
            return Response(
                {"error": "حدث خطأ غير متوقع أثناء التسليم."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
        cogs_warnings = getattr(invoice, "_cogs_warnings", None)
        invoice.refresh_from_db()
        log_activity(
            action="deliver", entity_type="sales_invoice", entity_id=invoice.id,
            entity_label=invoice.invoice_number, description="تسليم بضاعة فاتورة مبيعات",
            partner_ids=[invoice.customer_id],
            request=request,
        )
        data = {
            "delivery_id": delivery.id,
            "delivery_status": invoice.delivery_status,
            "delivery_status_display": invoice.get_delivery_status_display(),
            "lines_delivered": delivery.lines.count(),
        }
        if cogs_warnings:
            data["cogs_warnings"] = cogs_warnings
        return Response(data)


class DeliveryOrderViewSet(OptimisticConcurrencyMixin, viewsets.ModelViewSet):
    # P0-5: ترقيم إلزامي — DeliveryNotesPage صارت على أحدث 200 مع بحث خادمي،
    # وoutstanding نقطة action مستقلة.
    pagination_class = EnforcedPageNumberPagination
    """إرساليات البيع — مستند تسليم البضاعة المرتبط بفاتورة.

    الإنشاء **هو** فعل التسليم: يمرّ عبر `deliver_invoice_lines` نفسه الذي
    يستدعيه زر «تسليم» داخل قائمة الفواتير، فلا مساران لإخراج البضاعة.
    مرآة `GoodsReceiptViewSet` في الشراء.
    """

    authentication_classes = ApiAuthAndUser["authentication_classes"]
    permission_classes = ApiAuthAndUser["permission_classes"]

    # P1-1 (SCALABILITY_AUDIT §2-2): `partner` و`invoice__lines` كانا خارج الجلب
    # المسبق، والمُسلسِل يقرأ `obj.partner.name` (سند مستقل) و`obj.invoice.lines`
    # (حساب المتبقّي) ⇒ استعلامان لكل صف على قائمة كاملة.
    queryset = DeliveryOrder.objects.all().select_related(
        "invoice", "invoice__customer", "partner", "tenant",
    ).prefetch_related(
        "lines__product", "lines__invoice_line", "lines__warehouse",
        "invoice__lines",
    )
    serializer_class = DeliveryOrderSerializer
    http_method_names = ["get", "post", "put", "patch", "delete", "head", "options"]

    def get_serializer_class(self):
        if self.action == "list":
            return DeliveryOrderListSerializer
        return DeliveryOrderSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        # P1-7 (المرحلة 5): .none() عند غياب الشركة بدل إرساليات كل الشركات.
        tenant = get_tenant(self.request)
        if not tenant:
            return qs.none()
        qs = qs.filter(tenant_id=tenant.TenantID)
        invoice_id = self.request.query_params.get("invoice")
        if invoice_id:
            qs = qs.filter(invoice_id=invoice_id)
        kind = self.request.query_params.get("kind")
        if kind == "linked":
            qs = qs.filter(invoice__isnull=False)
        elif kind == "standalone":
            qs = qs.filter(invoice__isnull=True)
        search = (self.request.query_params.get("search") or "").strip()
        if search:
            qs = qs.filter(
                models.Q(delivery_number__icontains=search)
                | models.Q(customer_ref__icontains=search)
                | models.Q(invoice__invoice_number__icontains=search)
                | models.Q(invoice__customer__name__icontains=search)
                | models.Q(partner__name__icontains=search)
            )
        return qs.order_by("-id")

    def _apply(self, request, *, existing=None):
        """المسار الموحّد للإنشاء والتعديل — التسليم فعل واحد مهما كان مدخله.

        Body: { "invoice": int|null, "partner": int, "customer_ref": str,
                "delivery_date": "YYYY-MM-DD", "notes": str,
                "lines": [ { "line_id"?, "product_id"?, "quantity" } ] }
        بلا `invoice` ⇒ «سند تسليم» مستقل (يتطلب `partner`).
        """
        from partners.models import Partner
        from .services import (
            create_standalone_delivery_note, get_or_create_sales_settings,
            void_delivery_note,
        )

        require_perm(request, "sales.invoice.post")
        tenant = get_tenant(request)
        if not tenant:
            return Response(
                {"error": "لا يوجد شركة (tenant)."}, status=status.HTTP_400_BAD_REQUEST,
            )
        ss = get_or_create_sales_settings(tenant)
        lines = request.data.get("lines")
        if not isinstance(lines, list):
            return Response(
                {"error": "أرسل قائمة البنود المراد تسليمها."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        invoice_id = request.data.get("invoice") or None
        invoice = None
        if invoice_id:
            invoice = SalesInvoice.objects.filter(pk=invoice_id, tenant=tenant).first()
            if not invoice:
                return Response(
                    {"error": "الفاتورة المرتبطة غير موجودة."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        elif not ss.allow_standalone_delivery:
            return Response(
                {"error": "اختر الفاتورة المرتبطة — سند التسليم المستقل معطّل من إعدادات المبيعات."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        partner = None
        if request.data.get("partner"):
            partner = Partner.objects.filter(
                pk=request.data.get("partner"), tenant=tenant,
            ).first()
            if partner is None:
                return Response(
                    {"error": "العميل غير موجود."}, status=status.HTTP_400_BAD_REQUEST,
                )

        notes = str(request.data.get("notes", "") or "")[:500]
        customer_ref = str(request.data.get("customer_ref", "") or "")[:100]
        delivery_date = request.data.get("delivery_date") or None
        # الصفّ القديم يُحذف ويُنشأ بدله صفٌّ جديد: موافقة الزبون تنتقل معه ثم تُقارَن بمحتواه.
        approval = snapshot_customer_approval(existing) if existing is not None else None

        try:
            with transaction.atomic():
                # التعديل = عكس أثر الإرسالية القديمة ثم تطبيق الجديد ذرّياً.
                if existing is not None:
                    void_delivery_note(existing, user=request.user)
                if invoice is not None:
                    delivery = deliver_invoice_lines(
                        invoice, lines=lines, user=request.user, notes=notes,
                        delivery_date=delivery_date,
                    )
                    if customer_ref:
                        delivery.customer_ref = customer_ref
                        delivery.save(update_fields=["customer_ref", "updated_at"])
                else:
                    delivery = create_standalone_delivery_note(
                        tenant, partner=partner, lines=lines,
                        branch=get_branch(request, tenant), user=request.user,
                        delivery_date=delivery_date, notes=notes,
                        customer_ref=customer_ref,
                    )
                if approval is not None:
                    restore_customer_approval(delivery, approval, request=request)
        except ValidationError as e:
            msg = "؛ ".join(e.messages) if hasattr(e, "messages") else str(e)
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)
        except Exception:
            logger.exception("delivery note save failed")
            return Response(
                {"error": "حدث خطأ غير متوقع أثناء حفظ الإرسالية."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
        log_activity(
            action="update" if existing is not None else "create",
            entity_type="sales_delivery_note", entity_id=delivery.id,
            entity_label=delivery.delivery_number,
            description="تعديل إرسالية بيع" if existing is not None else "إنشاء إرسالية بيع",
            partner_ids=[invoice.customer_id] if invoice else (
                [partner.id] if partner else []),
            request=request,
        )
        data = DeliveryOrderSerializer(delivery).data
        if invoice is not None and getattr(invoice, "_cogs_warnings", None):
            data["cogs_warnings"] = invoice._cogs_warnings
        return Response(
            data,
            status=status.HTTP_200_OK if existing is not None else status.HTTP_201_CREATED,
        )

    @action(detail=False, methods=["get"], url_path="outstanding")
    def outstanding(self, request):
        """البواقي غير المسلَّمة عبر كل فواتير البيع المرحّلة — تقرير قابل للطباعة.

        مصدر واحد للشاشة وللطباعة/PDF، فلا يُحتسب الباقي مرتين بطريقتين.
        """
        from inventory.services import product_display_name

        tenant = get_tenant(request)
        if not tenant:
            return Response({"rows": []})
        invoices = (
            SalesInvoice.objects.filter(
                tenant=tenant, status=SalesInvoice.STATUS_POSTED, stock_on_post=False,
            )
            .exclude(delivery_status=SalesInvoice.DELIVERY_FULL)
            .select_related("customer")
            .prefetch_related("lines__product")
        )
        rows = []
        for inv in invoices:
            for line in inv.lines.all():
                if getattr(line.product, "is_service", False):
                    continue
                ordered = Decimal(str(line.quantity or 0))
                delivered = Decimal(str(line.delivered_quantity or 0))
                remaining = ordered - delivered
                if remaining <= 0:
                    continue
                rows.append({
                    "invoice": inv.id,
                    "invoice_number": inv.invoice_number,
                    "invoice_date": inv.invoice_date,
                    "partner_name": inv.customer.name if inv.customer_id else "",
                    "product": line.product_id,
                    "product_name": product_display_name(line.product),
                    "quantity": str(ordered),
                    "delivered_quantity": str(delivered),
                    "remaining_quantity": str(remaining),
                })
        return Response({"count": len(rows), "rows": rows})

    def create(self, request, *args, **kwargs):
        return self._apply(request)

    def update(self, request, *args, **kwargs):
        """تعديل الإرسالية: عكس أثرها القديم وإعادة تطبيق البنود الجديدة."""
        from .services import get_or_create_sales_settings

        delivery = self.get_object()
        # قبل أيّ عكسٍ: `If-Match` قديم ⇒ 412 والإرسالية بأثرها كما هي.
        stale = self.precondition_failed(request, delivery)
        if stale is not None:
            return stale
        if not get_or_create_sales_settings(get_tenant(request)).allow_edit_delivery:
            return Response(
                {"error": "تعديل الإرسالية معطّل من إعدادات المبيعات."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return self._apply(request, existing=delivery)

    def partial_update(self, request, *args, **kwargs):
        return self.update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        """إلغاء الإرسالية = عكس حركاتها وقيدها وكمياتها المسلَّمة."""
        from .services import get_or_create_sales_settings, void_delivery_note

        require_perm(request, "sales.invoice.post")
        delivery = self.get_object()
        if not get_or_create_sales_settings(get_tenant(request)).allow_edit_delivery:
            return Response(
                {"error": "حذف الإرسالية معطّل من إعدادات المبيعات."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        number = delivery.delivery_number or f"#{delivery.id}"
        try:
            result = void_delivery_note(delivery, user=request.user)
        except ValidationError as e:
            msg = "؛ ".join(e.messages) if hasattr(e, "messages") else str(e)
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)
        log_activity(
            action="delete", entity_type="sales_delivery_note", entity_id=0,
            entity_label=number, description="إلغاء إرسالية بيع", request=request,
        )
        return Response({"message": "تم إلغاء الإرسالية وعكس أثرها.", **result})

    @action(detail=True, methods=["post"], url_path="customer-approval")
    def customer_approval(self, request, pk=None):
        """قرار الزبون على الإرسالية — يؤكّد استلامها بعد التسليم، فمسموح على أيّ حالة غير الملغاة."""
        return _customer_approval_action(self, request, perm="sales.invoice.edit")

    @action(detail=True, methods=["post"], url_path="deliver")
    @requires_perm("sales.invoice.post")
    def deliver(self, request, pk=None):
        # يُخرج البضاعة ويقيّد التكلفة ⇒ صلاحية الترحيل نفسها التي يطلبها `_apply`.
        d = self.get_object()
        try:
            deliver_delivery_order(d, user=request.user)
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        log_activity(
            action="deliver", entity_type="sales_delivery_note", entity_id=d.id,
            entity_label=d.delivery_number or f"#{d.id}", description="تسليم إرسالية بيع",
            partner_ids=[d.invoice.customer_id] if d.invoice_id else (
                [d.partner_id] if d.partner_id else []),
            request=request,
        )
        data = DeliveryOrderSerializer(d).data
        if d.invoice_id and getattr(d.invoice, "_cogs_warnings", None):
            data["cogs_warnings"] = d.invoice._cogs_warnings
        return Response(data)


class CustomerPaymentViewSet(OptimisticConcurrencyMixin, PostedTextEditMixin, viewsets.ModelViewSet):
    # المرحَّل: ملاحظته وحدها تُعدَّل — وأوّل وصف قيده يتبعها (`customer_payment_note_text`).
    posted_text_entity_type = "customer_payment"
    posted_text_perm = "sales.payment.create"

    def posted_text_label(self, instance) -> str:
        return getattr(instance, "payment_number", "") or f"#{instance.pk}"

    def sync_posted_text(self, instance, before) -> None:
        from sales.services.flow import sync_customer_payment_journal_text

        sync_customer_payment_journal_text(instance, before, user=self.request.user)

    # P0-5: ترقيم إلزامي — الشاشة الرئيسية على أحدث 200، والاستدعاءات
    # المفلترة بشريك بسقف صريح.
    pagination_class = EnforcedPageNumberPagination
    authentication_classes = ApiAuthAndUser["authentication_classes"]
    permission_classes = ApiAuthAndUser["permission_classes"]

    queryset = CustomerPayment.objects.all().select_related(
        "partner", "currency", "cash_or_bank_account", "journal"
    ).prefetch_related("allocations", "refunds__refund", "refund_sources")
    serializer_class = CustomerPaymentSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        tenant = get_tenant(self.request)
        if not tenant:
            return qs.none()
        qs = qs.filter(tenant_id=tenant.TenantID)
        # بطاقة الشريك تجلب سنداته وحدها (لا كل سندات الشركة).
        partner_id = self.request.query_params.get("partner")
        if partner_id:
            try:
                qs = qs.filter(partner_id=int(partner_id))
            except (TypeError, ValueError):
                pass
        return qs.order_by("-payment_date", "-id")

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        instance = serializer.instance
        headers = self.get_success_headers(serializer.data)
        # T-AUTOPOST: نُعيد الحالة بعد الترحيل التلقائي (is_posted/journal) لا لقطة الإنشاء.
        data = CustomerPaymentSerializer(instance).data
        if getattr(instance, "_auto_post_error", None):
            data["auto_post_error"] = instance._auto_post_error
        return Response(data, status=status.HTTP_201_CREATED, headers=headers)

    def perform_create(self, serializer):
        require_perm(self.request, "sales.payment.create")
        tenant = get_tenant(self.request)
        if not tenant:
            from rest_framework.exceptions import ValidationError as DRFValidationError
            raise DRFValidationError({"tenant": "لا يوجد شركة محددة لهذا الطلب."})
        # P-H-9: shared cross-payment-type validation (amount, date, tenant,
        # partner-presence). The same gate is applied on deal / clearance /
        # shipment-agent payment surfaces so all four refuse the same set
        # of malformed inputs. Wrapped in atomic so the row is rolled back
        # if validate_payment rejects it.
        from django.db import transaction
        from core.payments import (
            PaymentContext, describe_auto_post_failure, should_auto_post_payment,
            validate_payment,
        )
        from rest_framework.exceptions import ValidationError as DRFValidationError
        from sales.services.party_surplus import attach_refund_sources

        # T-AUTOPOST: القرار قبل الحفظ — رفض الراية الصريحة بلا صلاحية لا يترك سنداً.
        auto_post = should_auto_post_payment(
            tenant, self.request, post_perm="sales.payment.post")
        with transaction.atomic():
            payment = serializer.save(tenant=tenant)
            ctx = PaymentContext.from_customer_payment(payment)
            errors = validate_payment(ctx)
            if errors:
                raise DRFValidationError({"payment": errors})
            # سند الاسترداد/الردّ من بطاقة الطرف: ما يُطفئه من الفائض (`party_surplus`).
            try:
                attach_refund_sources(payment, self.request.data.get("refund_sources"), user=self.request.user)
            except ValidationError as exc:
                raise DRFValidationError({"refund_sources": exc.messages[0]})
        log_activity(
            action="payment", entity_type="customer_payment", entity_id=payment.id,
            entity_label=getattr(payment, "payment_number", "") or f"#{payment.id}",
            description="سند قبض عميل", request=self.request,
            partner_ids=[payment.partner_id],
        )
        # T-AUTOPOST: السند يُرحَّل فور الحفظ (لا مسودة) ما لم يُطلب خلاف ذلك —
        # نفس عقد فواتير المبيعات: راية auto_post تسمو على إعداد الشركة.
        if auto_post:
            try:
                post_customer_payment(payment, user=self.request.user)
                # post_customer_payment يُعيد ربط اسمه الداخلي بصفّ مقفول، فلا
                # تنعكس is_posted/journal على الكائن الذي سيُسلسَل — نُحدّثه.
                payment.refresh_from_db()
                log_activity(
                    action="post", entity_type="customer_payment", entity_id=payment.id,
                    entity_label=getattr(payment, "payment_number", "") or f"#{payment.id}",
                    description="ترحيل سند قبض عميل", request=self.request,
                    partner_ids=[payment.partner_id],
                )
            except Exception as e:  # noqa: BLE001
                # الفشل لا يُضيع السند — يبقى مسودة وتُعاد الرسالة مع الاستجابة.
                # CHQ-4: `exception` لا `warning` — بلا traceback لا يُشخَّص عمودٌ
                # مفقود من اللوغ، وهو أشيع أسباب هذا الفشل على خادمٍ لم يُهاجَر.
                logger.exception("Auto-post customer payment %s failed", payment.id)
                payment._auto_post_error = describe_auto_post_failure(
                    e, document_label="سند القبض")

    def perform_update(self, serializer):
        require_perm(self.request, "sales.payment.create")
        payment = serializer.save()
        log_activity(
            action="update", entity_type="customer_payment", entity_id=payment.id,
            entity_label=getattr(payment, "payment_number", "") or f"#{payment.id}",
            description="تعديل سند قبض عميل", request=self.request,
            partner_ids=[payment.partner_id],
        )
        # موافقة الزبون (T2): تغيّر المبلغ/الحساب/الشيكات بعدها يُسقطها؛ الملاحظة وحدها لا.
        drop_approval_if_changed(payment, request=self.request)

    def destroy(self, request, *args, **kwargs):
        require_perm(request, "sales.payment.create")
        payment = self.get_object()
        payment_id, partner_id = payment.id, payment.partner_id
        # T-ARINT: حذف سند مرحّل كان يترك قيوده (دائن ذمم العميل) يتيمة وفواتيره
        # «مدفوعة» بلا تحصيل ⇒ رصيد دائن وهمي. الحذف الآن يتراجع عن الترحيل أولاً.
        if payment.is_posted:
            require_perm(request, "sales.payment.unpost")
            try:
                unpost_customer_payment(payment, user=request.user)
            except ValidationError as e:
                return Response(
                    {"error": "؛ ".join(e.messages)},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        response = super().destroy(request, *args, **kwargs)
        log_activity(
            action="delete", entity_type="customer_payment", entity_id=payment_id,
            entity_label=f"#{payment_id}", description="حذف سند قبض عميل",
            request=request, partner_ids=[partner_id],
        )
        return response

    @action(detail=True, methods=["post"], url_path="unpost")
    @requires_perm("sales.payment.unpost")
    def unpost_payment(self, request, pk=None):
        """التراجع عن ترحيل سند قبض: حذف قيوده وإرجاع ما سدّده من الفواتير.

        المخرج الذي تُحيل إليه رسالة منع إلغاء ترحيل فاتورة عليها سند مرحّل.
        """
        payment = self.get_object()
        try:
            result = unpost_customer_payment(payment, user=request.user)
        except ValidationError as e:
            return Response(
                {"error": "؛ ".join(e.messages)}, status=status.HTTP_400_BAD_REQUEST
            )
        except Exception as e:  # noqa: BLE001
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        payment.refresh_from_db()
        log_activity(
            action="unpost", entity_type="customer_payment", entity_id=payment.id,
            entity_label=getattr(payment, "payment_number", "") or f"#{payment.id}",
            description="التراجع عن ترحيل سند قبض عميل", request=request,
            partner_ids=[payment.partner_id],
        )
        return Response({**CustomerPaymentSerializer(payment).data, "unpost_result": result})

    @action(detail=True, methods=["post"], url_path="post")
    @requires_perm("sales.payment.post")
    def post_payment(self, request, pk=None):
        payment = self.get_object()
        # T3: كما في ترحيل الفاتورة — التحذير قبل الترحيل، والمنع من الخدمة.
        approval_warning = current_approval_issue(payment)
        try:
            post_customer_payment(payment, user=request.user)
        except ValidationError as e:
            # `str(ValidationError)` يطبع `['…']` — الرسالة العربية للحارس تُعاد جملةً.
            return Response(
                {"error": e.message if hasattr(e, "message") else "؛ ".join(e.messages)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        # الخدمة تُعيد ربط اسمها الداخلي بصفّ مقفول — نُحدّث الكائن قبل التسلسل.
        payment.refresh_from_db()
        log_activity(
            action="post", entity_type="customer_payment", entity_id=payment.id,
            entity_label=getattr(payment, "payment_number", "") or f"#{payment.id}",
            description="ترحيل سند قبض عميل", request=request,
            partner_ids=[payment.partner_id],
        )
        data = dict(CustomerPaymentSerializer(payment).data)
        if approval_warning:
            data["customer_approval_warning"] = approval_warning
        return Response(data)

    @action(detail=True, methods=["post"], url_path="customer-approval")
    def customer_approval(self, request, pk=None):
        """قرار الزبون على سند القبض — قبل الترحيل أو بعده؛ صلاحية إنشاء السند."""
        return _customer_approval_action(self, request, perm="sales.payment.create")

    @action(detail=True, methods=["post"], url_path="allocate")
    @requires_perm("sales.payment.create")
    def allocate(self, request, pk=None):
        """T-ONACC: توزيع سند قبض على فواتير — يعمل قبل الترحيل وبعده.

        بعد الترحيل التوزيع ربط فقط (لا قيد جديد): الذمم خُفِّضت وقت الترحيل.
        """
        payment = self.get_object()
        try:
            allocate_customer_payment(
                payment, request.data.get("allocations") or [], user=request.user
            )
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        payment.refresh_from_db()
        log_activity(
            action="update", entity_type="customer_payment", entity_id=payment.id,
            entity_label=getattr(payment, "payment_number", "") or f"#{payment.id}",
            description="توزيع سند قبض على الفواتير", request=request,
            partner_ids=[payment.partner_id],
        )
        return Response(CustomerPaymentSerializer(payment).data)

    @action(detail=True, methods=["post"], url_path="deallocate")
    @requires_perm("sales.payment.create")
    def deallocate(self, request, pk=None):
        """A1-3: فكّ توزيعٍ واحد عن فاتورته — المبلغ يعود «على الحساب» بلا قيد.

        السند من `get_object` (مُنطاق بالشركة) والتوزيع مُنطاق بالسند، فمعرّف
        توزيعٍ من شركة أو سند آخر يعود 404.
        """
        payment = self.get_object()
        try:
            allocation_id = int(request.data.get("allocation"))
        except (TypeError, ValueError):
            allocation_id = None
        allocation = (
            payment.allocations.filter(pk=allocation_id).first() if allocation_id else None
        )
        if allocation is None:
            raise NotFound("التوزيع غير موجود على هذا السند.")
        try:
            deallocate_customer_payment(allocation, user=request.user)
        except ValidationError as e:
            return Response(
                {"error": "؛ ".join(e.messages)}, status=status.HTTP_400_BAD_REQUEST
            )
        payment.refresh_from_db()
        log_activity(
            action="update", entity_type="customer_payment", entity_id=payment.id,
            entity_label=getattr(payment, "payment_number", "") or f"#{payment.id}",
            description="فكّ توزيع سند قبض عن فاتورة", request=request,
            partner_ids=[payment.partner_id],
        )
        return Response(CustomerPaymentSerializer(payment).data)

    @action(detail=False, methods=["post"], url_path="suggest-fifo-allocations")
    def suggest_fifo_allocations(self, request):
        """اقتراح توزيع المبلغ على الفواتير غير المسددة من الأقدم (FIFO)."""
        tenant = get_tenant(request)
        if not tenant:
            return Response({"error": "لا يوجد شركة (tenant)."}, status=status.HTTP_400_BAD_REQUEST)
        pid = request.data.get("partner")
        amt = request.data.get("amount")
        if pid is None or amt is None:
            return Response(
                {"error": "حقلا partner و amount مطلوبان."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            rows = suggest_fifo_allocations(
                tenant_id=tenant.TenantID,
                partner_id=int(pid),
                amount=Decimal(str(amt)),
            )
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(rows)


_COGS_SETTINGS_ACTIVITY_LABELS = {
    "cogs_cost_method": "طريقة تكلفة المبيعات",
    "cost_variance_account": "حساب فروقات تكلفة المبيعات",
}


def _format_settings_account_label(account) -> str:
    if account is None:
        return ""
    if account.code and account.name:
        return f"{account.code} — {account.name}"
    return account.code or account.name or ""


def _sales_settings_cogs_snapshot(ss: SalesSettings) -> dict[str, str]:
    return {
        "cogs_cost_method": ss.get_cogs_cost_method_display(),
        "cost_variance_account": _format_settings_account_label(ss.cost_variance_account),
    }


def _log_sales_settings_cogs_changes(
    request, ss: SalesSettings, before: dict[str, str],
) -> None:
    after = _sales_settings_cogs_snapshot(ss)
    changes = build_activity_changes(
        before=before, after=after, labels=_COGS_SETTINGS_ACTIVITY_LABELS,
    )
    if changes:
        log_activity(
            action="update",
            entity_type="sales_settings",
            entity_id=ss.pk,
            entity_label="إعدادات المبيعات",
            description=describe_activity_changes(changes),
            metadata={"changes": changes},
            request=request,
        )


class SalesSettingsViewSet(viewsets.ViewSet):
    """نقطة واحدة (GET/PUT/PATCH) للحصول على/تحديث إعدادات المبيعات للشركة، ونقطة POST `restore-defaults` لاستعادة الافتراضيات."""

    authentication_classes = ApiAuthAndUser["authentication_classes"]
    permission_classes = ApiAuthAndUser["permission_classes"]

    @action(detail=False, methods=["get", "put", "patch"], url_path="current")
    def current(self, request):
        tenant = get_tenant(request)
        if not tenant:
            return Response({"error": "لا يوجد شركة (tenant)."}, status=status.HTTP_400_BAD_REQUEST)
        ss = get_or_create_sales_settings(tenant)
        if request.method == "GET":
            return Response(SalesSettingsSerializer(ss).data)
        require_perm(request, "sales.settings.manage", tenant=tenant)
        before = _sales_settings_cogs_snapshot(ss)
        ser = SalesSettingsSerializer(
            ss, data=request.data, partial=True, context={"request": request},
        )
        ser.is_valid(raise_exception=True)
        updated_ss = ser.save()
        _log_sales_settings_cogs_changes(request, updated_ss, before)
        return Response(ser.data)

    @action(detail=False, methods=["post"], url_path="restore-defaults")
    def restore_defaults(self, request):
        """T-S3: استعادة خريطة القيد الافتراضية — يُعيد الحسابات الافتراضية لكل نوع
        فاتورة إلى أفضل تطابق من شجرة الحسابات (حسب الكود ثم النوع ثم الاسم).

        يتطلّب صلاحية `sales.settings.manage`، ويعيد فحص حساب فروقات التكلفة أمام
        حساب التكلفة الجديد (`fifo`/`avco` يمسحان غير الصالح؛ `standard`/`last_purchase` يحلّان
        الافتراضي أو يعيدان 400 دون حفظ أيّ تغيير).
        """
        tenant = get_tenant(request)
        if not tenant:
            return Response({"error": "لا يوجد شركة (tenant)."}, status=status.HTTP_400_BAD_REQUEST)
        require_perm(request, "sales.settings.manage", tenant=tenant)

        def resolve(code_prefixes=None, acc_type=None, name_kw=None, *, allow_parent=False):
            return resolve_default_account(
                tenant.TenantID, code_prefixes, acc_type, name_kw,
                allow_parent=allow_parent,
            )

        with transaction.atomic():
            ss = get_or_create_sales_settings(tenant)
            before = _sales_settings_cogs_snapshot(ss)

            # T-DEFACC: 1103 = المدينون التجاريون و1201 = الأراضي و1106 = دفعات
            # الموردين — لم تكن أيٌّ منها صندوقاً ولا ذمم عملاء. الأكواد الصحيحة:
            # النقدية/البنوك/صناديق النقدية للصندوق، والمدينون التجاريون للذمم.
            #
            # وكلُّها **أهدافُ ترحيل** فيُستبعد منها الحسابُ الأب (`allow_parent`
            # افتراضُه هنا `False` عكسَ الدالّة نفسِها): مطابقةُ البادئة تُرجع الأبَ
            # قبل فروعه، فكانت «استعادةُ الافتراضيات» تُثبّت رأسَ الشجرة هدفَ ترحيل.
            # والذمّةُ `1103` وحدَها تُستثنى — أبٌ **مقصود**، أبُ حسابات الزبائن.
            ss.default_cash_account = resolve(["1101", "1102", "1110"], "Asset", "صندوق")
            ss.default_ar_account = resolve(
                ["1103"], "Asset", "مدينون", allow_parent=True,
            )
            ss.default_revenue_account_product = resolve(["4101"], "Revenue", "مبيعات")
            ss.default_revenue_account_service = (
                resolve(["4102"], "Revenue", "خدمات") or ss.default_revenue_account_product
            )
            ss.default_inventory_account = resolve(["1104", "1105"], "Asset", "مخزون")
            ss.default_cogs_account = resolve(["5101"], "Expense", "تكلفة")
            err = cost_variance_account_error(
                ss.cost_variance_account,
                tenant_id=tenant.TenantID,
                default_cogs_account=ss.default_cogs_account,
            )
            if ss.cogs_cost_method in (COGS_METHOD_FIFO, COGS_METHOD_AVCO):
                if err is not None:
                    ss.cost_variance_account = None
            elif ss.cogs_cost_method in (COGS_METHOD_STANDARD, COGS_METHOD_LAST_PURCHASE):
                if ss.cost_variance_account is None or err is not None:
                    default_err = default_cost_variance_account_error(
                        ss.default_cogs_account, tenant_id=tenant.TenantID,
                    )
                    if default_err is not None:
                        raise DRFValidationError({"cost_variance_account": [default_err]})
                    resolved_variance = resolve_default_cost_variance_account(
                        ss, default_cogs_account=ss.default_cogs_account,
                    )
                    if resolved_variance is None:
                        raise DRFValidationError(
                            {"cost_variance_account": [COST_VARIANCE_RESOLVE_FAILED_ERROR]}
                        )
                    ss.cost_variance_account = resolved_variance
            ss.save(update_fields=[
                "default_cash_account", "default_ar_account",
                "default_revenue_account_product", "default_revenue_account_service",
                "default_inventory_account", "default_cogs_account",
                "cost_variance_account", "updated_at",
            ])
        _log_sales_settings_cogs_changes(request, ss, before)
        return Response(SalesSettingsSerializer(ss).data)


class CustomerPriceListViewSet(viewsets.ViewSet):
    """DEF-004: عرض السعر لكل العميل عبر كامل الكتالوج (مبيعات فقط).

    GET  sales/customer-price-list/?customer={id} → كل المنتجات + مصدر السعر.
    PUT  sales/customer-price-list/  {customer, entries:[{product,unit_price}]} → حفظ
    العروض اليدوية. لا أثر محاسبي.
    """

    authentication_classes = ApiAuthAndUser["authentication_classes"]
    permission_classes = ApiAuthAndUser["permission_classes"]

    def list(self, request):
        tenant = get_tenant(request)
        if not tenant:
            return Response({"error": "لا يوجد شركة (tenant)."}, status=status.HTTP_400_BAD_REQUEST)
        cid = request.query_params.get("customer")
        if not cid or not str(cid).isdigit():
            return Response({"error": "باراميتر customer مطلوب."}, status=status.HTTP_400_BAD_REQUEST)
        # T-PICKUNIFY (#147 M4): عرض السعر المفتوح للتحرير يستبعد نفسه من
        # رتبة SalesQuotationLine — وإلا لقرأ رقمه هو كأنه تاريخ سابق.
        exclude_q = request.query_params.get("exclude_quotation")
        exclude_quotation_id = int(exclude_q) if exclude_q and str(exclude_q).isdigit() else None
        rows = customer_price_list(
            tenant_id=tenant.TenantID, customer_id=int(cid),
            exclude_quotation_id=exclude_quotation_id,
        )
        return Response(rows)

    @action(detail=False, methods=["put", "post"], url_path="save")
    @requires_perm("sales.quotation.manage")
    def save(self, request):
        tenant = get_tenant(request)
        if not tenant:
            return Response({"error": "لا يوجد شركة (tenant)."}, status=status.HTTP_400_BAD_REQUEST)
        cid = request.data.get("customer")
        if cid in (None, "") or not str(cid).isdigit():
            return Response({"error": "حقل customer مطلوب."}, status=status.HTTP_400_BAD_REQUEST)
        entries = request.data.get("entries") or []
        saved = save_customer_quotes(
            tenant_id=tenant.TenantID, customer_id=int(cid), entries=entries
        )
        return Response({"saved": saved})


class SalesReportViewSet(viewsets.ViewSet):
    """تقارير مبسّطة."""

    authentication_classes = ApiAuthAndUser["authentication_classes"]
    permission_classes = ApiAuthAndUser["permission_classes"]

    @action(detail=False, methods=["get"], url_path="aging")
    def aging(self, request):
        """أعمار الديون من صافي فواتير البيع الأصلية القابلة للتحصيل."""
        tenant = get_tenant(request)
        if not tenant:
            return Response([])
        # المتبقي الخام الموجب شرط لازم للصافي الموجب، فيبقى مرشح SQL القديم
        # كي لا تُحمّل الفواتير المسددة. ثم يطرح المصدر المشترك أرصدة المراجيع
        # المفتوحة في بايثون؛ ومدى التاريخ اختياري لمن يريد تضييقه أكثر.
        from django.utils.dateparse import parse_date

        qs = SalesInvoice.objects.filter(
            tenant_id=tenant.TenantID,
            status=SalesInvoice.STATUS_POSTED,
            invoice_type=SalesInvoice.INVOICE_CREDIT,
            invoice_kind=SalesInvoice.INVOICE_KIND_SALE,
        ).annotate(
            _gross_remaining=models.F("grand_total") - models.F("amount_paid"),
        ).filter(_gross_remaining__gt=0)

        date_from = parse_date(request.query_params.get("from") or "")
        date_to = parse_date(request.query_params.get("to") or "")
        if date_from:
            qs = qs.filter(invoice_date__gte=date_from)
        if date_to:
            qs = qs.filter(invoice_date__lte=date_to)

        invoices = list(qs.select_related("customer").order_by("invoice_date", "id"))
        summaries = linked_return_credit_summary(invoices)
        rows = []
        for inv in invoices:
            remaining = summaries[inv.pk]["collectible"]
            if remaining <= 0:
                continue
            rows.append(
                {
                    "invoice_id": inv.id,
                    "invoice_number": inv.invoice_number,
                    "customer_id": inv.customer_id,
                    "customer_name": inv.customer.name,
                    "invoice_date": inv.invoice_date,
                    "due_date": inv.due_date,
                    "grand_total": str(inv.grand_total),
                    "amount_paid": str(inv.amount_paid),
                    "remaining": str(remaining),
                    "invoice_kind": inv.invoice_kind,
                }
            )
        return Response(rows)

    @action(detail=False, methods=["get"], url_path="reserved-stock")
    def reserved_stock_report(self, request):
        """T-RESERVEGUARD: «تقرير المحجوزات» — كل بند طلبية مؤكَّدة حجزه ساري.

        نفس مصدر الحارس الذي يمنع بيع الكمية المحجوزة، فلا يختلف ما يُرى عمّا
        يُمنَع. الفلترة الاختيارية: ?product= و?customer= و?from=/?to= (نافذة
        «الحجز حتى»).
        """
        from django.utils.dateparse import parse_date

        from sales.services import reserved_stock_rows

        tenant = get_tenant(request)
        if not tenant:
            return Response([])
        product = request.query_params.get("product")
        customer = request.query_params.get("customer")
        return Response(
            reserved_stock_rows(
                tenant.TenantID,
                product_id=int(product) if product and str(product).isdigit() else None,
                customer_id=int(customer) if customer and str(customer).isdigit() else None,
                date_from=parse_date(request.query_params.get("from") or ""),
                date_to=parse_date(request.query_params.get("to") or ""),
            )
        )

    @action(detail=False, methods=["get"], url_path="dormant-customers")
    def dormant_customers_report(self, request):
        """T-DORMANT: عملاء توقّفوا عن الشراء منذ عتبة الإعدادات — يستهلكها مولّد
        إشعارات الموقع. العتبة من `dormant_customer_days` ويمكن تجاوزها بـ ?days=."""
        from sales.services import dormant_customers

        tenant = get_tenant(request)
        if not tenant:
            return Response([])
        days = request.query_params.get("days")
        return Response(
            dormant_customers(
                tenant_id=tenant.TenantID,
                days=int(days) if days and str(days).isdigit() else None,
            )
        )


class SalesQuotationViewSet(viewsets.ModelViewSet):
    authentication_classes = ApiAuthAndUser["authentication_classes"]
    permission_classes = ApiAuthAndUser["permission_classes"]

    queryset = SalesQuotation.objects.all().select_related(
        "customer", "currency", "tenant",
    )
    serializer_class = SalesQuotationSerializer

    def get_serializer_class(self):
        if self.action == "list":
            return SalesQuotationListSerializer
        return SalesQuotationSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        tenant = get_tenant(self.request)
        if not tenant:
            return qs.none()
        qs = qs.filter(tenant_id=tenant.TenantID)
        status_param = self.request.query_params.get("status")
        if status_param:
            qs = qs.filter(status=status_param)
        customer = self.request.query_params.get("customer")
        if customer:
            qs = qs.filter(customer_id=customer)
        date_from = self.request.query_params.get("date_from")
        if date_from:
            qs = qs.filter(quotation_date__gte=date_from)
        date_to = self.request.query_params.get("date_to")
        if date_to:
            qs = qs.filter(quotation_date__lte=date_to)
        search = self.request.query_params.get("search", "").strip()
        if search:
            qs = qs.filter(
                models.Q(quotation_number__icontains=search)
                | models.Q(customer__name__icontains=search)
                | models.Q(customer__legal_name__icontains=search)
            )
        # قائمة العروض تستخدم serializer خفيفاً ولا تحتاج البنود. التفاصيل فقط
        # تجلب المنتج مع السطر كي يبقى product_name بلا N+1.
        if self.action != "list":
            qs = qs.prefetch_related("lines__product")
        return qs.order_by("-quotation_date", "-id")

    def perform_create(self, serializer):
        require_perm(self.request, "sales.quotation.manage")
        tenant = get_tenant(self.request)
        if not tenant:
            raise DRFValidationError({"tenant": "لا يوجد شركة محددة لهذا الطلب."})
        serializer.save(tenant=tenant, created_by=self.request.user)

    def perform_update(self, serializer):
        require_perm(self.request, "sales.quotation.manage")
        super().perform_update(serializer)

    def destroy(self, request, *args, **kwargs):
        """T-ORDERS: الحذف خلف إعداد الشركة — «إلغاء» هو المسار الافتراضي."""
        require_perm(request, "sales.quotation.manage")
        quotation = self.get_object()
        if not document_delete_allowed(quotation.tenant_id):
            return Response(
                {"detail": "حذف العروض معطَّل لهذه الشركة — استخدم «إلغاء» (لا يحذف المستند)."},
                status=status.HTTP_403_FORBIDDEN,
            )
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=["post"], url_path="convert")
    @requires_perm("sales.quotation.manage")
    def convert(self, request, pk=None):
        """تحويل العرض — `target=invoice` (افتراضي) أو `target=order` (طلبية)."""
        target = (request.data.get("target") or "invoice").strip()
        if target != "order":
            require_perm(request, "sales.invoice.create")
        quotation = self.get_object()
        try:
            if target == "order":
                order = convert_quotation_to_order(quotation, user=request.user)
                log_activity(
                    action="convert", entity_type="sales_quotation", entity_id=quotation.id,
                    entity_label=quotation.quotation_number,
                    description=f"تحويل عرض إلى طلبية {order.order_number}",
                    request=request, partner_ids=[quotation.customer_id],
                )
                return Response({
                    "status": "تم تحويل العرض إلى طلبية.",
                    "target": "order",
                    "order": SalesOrderSerializer(order).data,
                })
            invoice = convert_quotation_to_invoice(quotation, user=request.user)
            log_activity(
                action="convert", entity_type="sales_quotation", entity_id=quotation.id,
                entity_label=quotation.quotation_number,
                description=f"تحويل عرض إلى فاتورة {invoice.invoice_number}",
                request=request, partner_ids=[quotation.customer_id],
            )
            return Response({
                "status": "تم تحويل العرض إلى فاتورة.",
                "target": "invoice",
                "invoice": SalesInvoiceSerializer(invoice).data,
            })
        except (ValueError, ValidationError) as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=["post"], url_path="cancel")
    @requires_perm("sales.quotation.manage")
    def cancel(self, request, pk=None):
        """إلغاء العرض — بديل الحذف، يُبقي المستند وسجلّه."""
        quotation = self.get_object()
        try:
            cancel_quotation(
                quotation, user=request.user, reason=request.data.get("reason") or "")
        except ValidationError as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        quotation.refresh_from_db()
        return Response(SalesQuotationSerializer(quotation).data)


class SalesOrderViewSet(viewsets.ModelViewSet):
    """طلبيات الزبائن (T-ORDERS) — إنشاء مباشر أو من عرض سعر.

    الطلبية تحجز الكمية حتى `reserved_until` (إعداد الشركة)، وتقبل عربوناً
    (سند قبض مرحَّل مربوط بها)، وتُلغى بلا حذف. لا قيد يومية لها.
    """

    authentication_classes = ApiAuthAndUser["authentication_classes"]
    permission_classes = ApiAuthAndUser["permission_classes"]
    # `invoice` ضمن الـselect_related: رقم الفاتورة الناتجة يُعرض في كل صف من
    # قائمة الطلبيات (رابط فتحها)، فبدونه استعلام لكل صف.
    queryset = SalesOrder.objects.all().select_related(
        "customer", "currency", "tenant", "invoice")
    serializer_class = SalesOrderSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        tenant = get_tenant(self.request)
        if not tenant:
            return qs.none()
        qs = qs.filter(tenant_id=tenant.TenantID)
        params = self.request.query_params
        if params.get("status"):
            qs = qs.filter(status=params["status"])
        if params.get("customer"):
            qs = qs.filter(customer_id=params["customer"])
        if params.get("date_from"):
            qs = qs.filter(order_date__gte=params["date_from"])
        if params.get("date_to"):
            qs = qs.filter(order_date__lte=params["date_to"])
        search = params.get("search", "").strip()
        if search:
            qs = qs.filter(
                models.Q(order_number__icontains=search)
                | models.Q(customer__name__icontains=search)
            )
        return qs.prefetch_related("lines__product").order_by("-order_date", "-id")

    def perform_create(self, serializer):
        require_perm(self.request, "sales.quotation.manage")
        tenant = get_tenant(self.request)
        if not tenant:
            raise DRFValidationError({"tenant": "لا يوجد شركة محددة لهذا الطلب."})
        order = serializer.save(tenant=tenant, created_by=self.request.user)
        log_order_activity(order, action="create", description="إنشاء طلبية", user=self.request.user)

    def perform_update(self, serializer):
        require_perm(self.request, "sales.quotation.manage")
        super().perform_update(serializer)

    def destroy(self, request, *args, **kwargs):
        require_perm(request, "sales.quotation.manage")
        order = self.get_object()
        if not document_delete_allowed(order.tenant_id):
            return Response(
                {"detail": "حذف الطلبيات معطَّل لهذه الشركة — استخدم «إلغاء» (لا يحذف المستند)."},
                status=status.HTTP_403_FORBIDDEN,
            )
        if order.status != SalesOrder.STATUS_DRAFT or order.deposits.exists():
            return Response(
                {"detail": "لا يمكن حذف طلبية مؤكدة أو مرتبطة بحركة؛ استخدم «إلغاء»."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        log_order_activity(order, action="delete", description="حذف طلبية", user=request.user)
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=["post"], url_path="confirm")
    @requires_perm("sales.quotation.manage")
    def confirm(self, request, pk=None):
        """تأكيد الطلبية — يبدأ الحجز حتى `reserved_until`."""
        order = self.get_object()
        try:
            order = confirm_sales_order(order, user=request.user)
        except ValidationError as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(SalesOrderSerializer(order).data)

    @action(detail=True, methods=["post"], url_path="cancel")
    @requires_perm("sales.quotation.manage")
    def cancel(self, request, pk=None):
        order = self.get_object()
        try:
            cancel_sales_order(
                order, user=request.user, reason=request.data.get("reason") or "")
        except ValidationError as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        order.refresh_from_db()
        return Response(SalesOrderSerializer(order).data)

    @action(detail=True, methods=["post"], url_path="convert")
    @requires_perm("sales.quotation.manage")
    @requires_perm("sales.invoice.create")
    def convert(self, request, pk=None):
        """تحويل الطلبية إلى فاتورة بيع (مسودة) — ينهي الحجز."""
        order = self.get_object()
        try:
            invoice = convert_order_to_invoice(order, user=request.user)
        except ValidationError as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({
            "status": "تم تحويل الطلبية إلى فاتورة.",
            "invoice": SalesInvoiceSerializer(invoice).data,
        })

    @action(detail=True, methods=["post"], url_path="deposit")
    @requires_perm("sales.quotation.manage")
    @requires_perm("sales.payment.create")
    @requires_perm("sales.payment.post")
    def deposit(self, request, pk=None):
        """تسجيل عربون — سند قبض مرحَّل «على الحساب» مربوط بالطلبية."""
        order = self.get_object()
        try:
            record_order_deposit(
                order,
                amount=request.data.get("amount"),
                cash_account_id=request.data.get("cash_or_bank_account"),
                user=request.user,
                payment_date=request.data.get("payment_date") or None,
                exchange_rate=request.data.get("exchange_rate"),
            )
        except ValidationError as e:
            # خطأ السعر قاموسٌ على حقله — `str(e)` كان يطبع تمثيل بايثون لا جملة.
            return Response({"error": "؛ ".join(e.messages)}, status=status.HTTP_400_BAD_REQUEST)
        order.refresh_from_db()
        return Response(SalesOrderSerializer(order).data)


class CreditDebitNoteViewSet(PostedTextEditMixin, viewsets.ModelViewSet):
    """إشعارات مدينة/دائنة على أيّ طرف — قسم المالية.

    الصلاحيات من دفتر اليومية: العرض `accounting.journal.view`، الإنشاء والتعديل
    والحذف والإلغاء `accounting.journal.create`، الترحيل `.post`، وإلغاؤه `.unpost`.
    المسودة وحدها تُعدَّل أو تُحذف؛ المرحَّل يُلغى ترحيله أولاً — إلا سببه
    (`core.posted_text`)، ووصف سطر الحساب المقابل في قيده يتبعه.
    """
    posted_text_entity_type = "credit_debit_note"
    posted_text_perm = "accounting.journal.create"

    def is_posted_document(self, instance) -> bool:
        return instance.status == CreditDebitNote.STATUS_POSTED

    def posted_text_label(self, instance) -> str:
        return instance.note_number

    def sync_posted_text(self, instance, before) -> None:
        from sales.services.orders import sync_note_journal_text

        sync_note_journal_text(instance, before, user=self.request.user)

    authentication_classes = ApiAuthAndUser["authentication_classes"]
    permission_classes = ApiAuthAndUser["permission_classes"]
    serializer_class = CreditDebitNoteSerializer

    def get_queryset(self):
        # P1-7 (المرحلة 5): .none() عند غياب الشركة بدل إشعارات كل الشركات.
        tenant = get_tenant(self.request)
        if not tenant:
            return CreditDebitNote.objects.none()
        qs = CreditDebitNote.objects.select_related(
            "partner", "related_invoice", "related_purchase_invoice",
            "related_clearance__shipment", "related_local_shipment", "related_shipment",
            "counter_account", "currency", "journal",
        ).prefetch_related("allocations", "accrual_allocations", "refunds__refund").filter(
            tenant=tenant).order_by("-note_date", "-id")
        params = self.request.query_params
        if params.get("partner"):
            qs = qs.filter(partner_id=params["partner"])
        if params.get("note_type") in (CreditDebitNote.TYPE_CREDIT, CreditDebitNote.TYPE_DEBIT):
            qs = qs.filter(note_type=params["note_type"])
        return qs

    def list(self, request, *args, **kwargs):
        require_perm(request, "accounting.journal.view")
        return super().list(request, *args, **kwargs)

    def retrieve(self, request, *args, **kwargs):
        require_perm(request, "accounting.journal.view")
        return super().retrieve(request, *args, **kwargs)

    def perform_create(self, serializer):
        require_perm(self.request, "accounting.journal.create")
        tenant = get_tenant(self.request)
        if not tenant:
            raise DRFValidationError({"tenant": "لا يوجد شركة محددة."})
        serializer.save(tenant=tenant)

    def _require_draft(self, note):
        if note.status != CreditDebitNote.STATUS_DRAFT:
            raise DRFValidationError({"detail": POSTED_DOC_WARNING if note.status == CreditDebitNote.STATUS_POSTED
                                      else "الإشعار ملغي — لا يُعدَّل."})

    def perform_update(self, serializer):
        require_perm(self.request, "accounting.journal.create")
        self._require_draft(serializer.instance)
        serializer.save()

    def perform_destroy(self, instance):
        require_perm(self.request, "accounting.journal.create")
        self._require_draft(instance)
        instance.delete()

    def _note_action(self, request, service):
        note = self.get_object()
        try:
            service(note, user=request.user)
        except ValidationError as e:
            return Response({"error": e.messages[0]}, status=status.HTTP_400_BAD_REQUEST)
        released = getattr(note, "released_allocations", None)
        note = self.get_queryset().get(pk=note.pk)
        data = dict(self.get_serializer(note).data)
        if released:
            # المستندات يعود مبلغها متبقّياً عليها؛ وسند الاسترداد يبقى مرحَّلاً (نقدٌ دخل فعلاً)
            # فيصير «تحت الحساب» للطرف بعد أن لم يعد يُطفئ الإشعار.
            docs = [r for r in released if not r.startswith("سند استرداد")]
            refunds = [r for r in released if r.startswith("سند استرداد")]
            parts = []
            if docs:
                parts.append(f"فُكّ توزيع الإشعار عن: {'، '.join(docs)} — عاد المبلغ متبقّياً عليها.")
            if refunds:
                parts.append(f"وفُكّ عن: {'، '.join(refunds)} — يبقى السند مرحَّلاً «تحت الحساب» للطرف."
                             if docs else
                             f"فُكّ ربط الإشعار بـ: {'، '.join(refunds)} — يبقى السند مرحَّلاً «تحت الحساب» للطرف.")
            data["notice"] = " ".join(parts)
        return Response(data)

    def _allocation_payload(self, note):
        from sales.services.note_allocation import (
            note_allocation_rows, note_open_targets, note_unallocated, suggest_note_fifo,
        )

        return {
            "note": self.get_serializer(self.get_queryset().get(pk=note.pk)).data,
            "unallocated": str(note_unallocated(note)),
            "allocations": note_allocation_rows(note),
            "targets": note_open_targets(note),
            "fifo": suggest_note_fifo(note),
        }

    @action(detail=True, methods=["get"], url_path="allocation-targets")
    @requires_perm("accounting.journal.view")
    def allocation_targets(self, request, pk=None):
        """غير الموزَّع، وتوزيعات الإشعار، ومستندات طرفه المفتوحة، واقتراح FIFO."""
        return Response(self._allocation_payload(self.get_object()))

    @action(detail=True, methods=["post"], url_path="allocate")
    @requires_perm("accounting.journal.post")
    def allocate(self, request, pk=None):
        """توزيع الإشعار المسوّي: ``{"allocations": [{kind, id, amount}]}`` أو ``{"fifo": true}``."""
        from sales.services.note_allocation import allocate_note, suggest_note_fifo

        note = self.get_object()
        rows = suggest_note_fifo(note) if request.data.get("fifo") else request.data.get("allocations")
        try:
            allocate_note(note, rows or [], user=request.user)
        except ValidationError as e:
            return Response({"error": e.messages[0]}, status=status.HTTP_400_BAD_REQUEST)
        return Response(self._allocation_payload(note))

    @action(detail=True, methods=["post"], url_path="deallocate")
    @requires_perm("accounting.journal.post")
    def deallocate(self, request, pk=None):
        """فكّ توزيع: ``{"allocation_kind": "invoice"|"accrual", "allocation_id": N}``."""
        from sales.services.note_allocation import deallocate_note

        note = self.get_object()
        try:
            deallocate_note(
                note, allocation_kind=str(request.data.get("allocation_kind") or ""),
                allocation_id=int(request.data.get("allocation_id") or 0), user=request.user,
            )
        except (ValidationError, ValueError) as e:
            message = e.messages[0] if isinstance(e, ValidationError) else "معرّف توزيع غير صالح."
            return Response({"error": message}, status=status.HTTP_400_BAD_REQUEST)
        return Response(self._allocation_payload(note))

    @action(detail=True, methods=["post"], url_path="post")
    @requires_perm("accounting.journal.post")
    def post_action(self, request, pk=None):
        """ترحيل الإشعار — قيد متوازن idempotent عبر post_journal()."""
        return self._note_action(request, post_credit_debit_note)

    @action(detail=True, methods=["post"], url_path="unpost")
    @requires_perm("accounting.journal.unpost")
    def unpost_action(self, request, pk=None):
        """إلغاء الترحيل بـ`unpost_document` — يعود الإشعار مسودة."""
        return self._note_action(request, unpost_credit_debit_note)

    @action(detail=True, methods=["post"], url_path="cancel")
    @requires_perm("accounting.journal.create")
    def cancel_action(self, request, pk=None):
        return self._note_action(request, cancel_credit_debit_note)

    @action(detail=False, methods=["get"], url_path="default-account")
    @requires_perm("accounting.journal.view")
    def default_account(self, request):
        """الحساب المقابل الافتراضي لطرفٍ ونوع ربطٍ — يملأ المنتقي في النموذج."""
        from logistics.models import LocalShipment, LogisticsClearance, LogisticsShipment, PurchaseInvoice
        from partners.models import Partner

        tenant = get_tenant(request)
        partner = Partner.objects.filter(tenant=tenant, pk=request.query_params.get("partner") or 0).first()
        if partner is None:
            return Response({"error": "الطرف غير موجود."}, status=status.HTTP_404_NOT_FOUND)
        probe = CreditDebitNote(tenant=tenant, partner=partner)
        link_models = {
            "related_invoice": SalesInvoice,
            "related_purchase_invoice": PurchaseInvoice,
            "related_clearance": LogisticsClearance,
            "related_local_shipment": LocalShipment,
            "related_shipment": LogisticsShipment,
        }
        for field, model in link_models.items():
            value = request.query_params.get(field)
            if value:
                doc = model.objects.filter(tenant=tenant, pk=value).first()
                if doc is not None:
                    setattr(probe, field, doc)
        try:
            account = default_note_counter_account(probe)
        except ValidationError as e:
            return Response({"account": None, "error": e.messages[0]})
        return Response({"account": {"id": account.id, "code": account.code, "name": account.name}})
