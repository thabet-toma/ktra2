import logging
from decimal import Decimal

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, DecimalField, Sum, Value
from django.db.models.functions import Coalesce
from django.utils.dateparse import parse_date
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from core.access import require_perm, requires_perm
from core.activity import log_activity
from core.mixins import BaseTenantViewSet
from core.tenant_utils import get_branch, get_tenant
from logistics.domain.goods_returns import (
    _lock_grr_context,
    _receipt_ids_for,
    create_goods_return,
    post_goods_return,
    void_goods_return,
)
from logistics.models import GoodsReceipt, GoodsReturn, PurchaseInvoice
from logistics.serializers.goods_returns import (
    GoodsReturnListSerializer,
    GoodsReturnSerializer,
)
from .invoices import parse_strict_bool

logger = logging.getLogger("logistics.views")


def _extract_error_message(exc) -> str:
    if hasattr(exc, 'messages') and exc.messages:
        return '؛ '.join(str(m) for m in exc.messages)
    if hasattr(exc, 'message'):
        return str(exc.message)
    if hasattr(exc, 'detail'):
        return str(exc.detail)
    return str(exc)


class GoodsReturnViewSet(BaseTenantViewSet):
    """مرتجعات إرساليات الشراء (GRR) — إنشاء، ترحيل، وإلغاء."""

    serializer_class = GoodsReturnSerializer
    http_method_names = ['get', 'post', 'delete', 'head', 'options']

    def get_queryset(self):
        tenant = get_tenant(self.request)
        if not tenant:
            return GoodsReturn.objects.none()
        qs = (
            GoodsReturn.objects.filter(tenant=tenant)
            .select_related('invoice', 'receipt', 'partner', 'journal', 'auto_created_by')
            .annotate(
                _lines_count=Count('lines'),
                _total_quantity=Coalesce(
                    Sum('lines__quantity'),
                    Value(Decimal('0')),
                    output_field=DecimalField(max_digits=18, decimal_places=4),
                ),
            )
        )
        if self.action != 'list':
            qs = qs.prefetch_related('lines__item', 'lines__product', 'lines__warehouse')
        params = self.request.query_params
        try:
            invoice_id = int(params['invoice']) if params.get('invoice') else None
            receipt_id = int(params['receipt']) if params.get('receipt') else None
        except (TypeError, ValueError):
            return GoodsReturn.objects.none()
        if invoice_id is not None:
            qs = qs.filter(invoice_id=invoice_id)
        if receipt_id is not None:
            qs = qs.filter(receipt_id=receipt_id)
        st = params.get('status')
        if st:
            qs = qs.filter(status=st)
        return qs.order_by('-return_date', '-id')

    def get_serializer_class(self):
        if self.action == 'list':
            return GoodsReturnListSerializer
        return GoodsReturnSerializer

    def create(self, request, *args, **kwargs):
        require_perm(request, 'purchase.goods_return.create')
        should_post, post_error = parse_strict_bool(request.data.get('post'), 'post')
        if post_error:
            return Response({'error': post_error}, status=status.HTTP_400_BAD_REQUEST)
        if should_post:
            require_perm(request, 'purchase.goods_return.post')

        tenant = get_tenant(request)
        if not tenant:
            return Response({'error': 'لا يوجد شركة (tenant).'}, status=status.HTTP_400_BAD_REQUEST)

        invoice = None
        invoice_id = request.data.get('invoice')
        if invoice_id:
            invoice = PurchaseInvoice.objects.filter(pk=invoice_id, tenant=tenant).first()
            if invoice is None:
                return Response({'error': 'فاتورة الشراء غير موجودة لهذه الشركة.'}, status=status.HTTP_400_BAD_REQUEST)

        receipt = None
        receipt_id = request.data.get('receipt')
        if receipt_id:
            receipt = GoodsReceipt.objects.filter(pk=receipt_id, tenant=tenant).first()
            if receipt is None:
                return Response({'error': 'إرسالية الاستلام غير موجودة لهذه الشركة.'}, status=status.HTTP_400_BAD_REQUEST)

        raw_date = request.data.get('return_date')
        return_date = None
        if raw_date:
            return_date = parse_date(str(raw_date))
            if return_date is None:
                return Response({'error': 'صيغة تاريخ المرتجع غير صالحة.'}, status=status.HTTP_400_BAD_REQUEST)

        lines = request.data.get('lines')
        if not isinstance(lines, list) or not lines:
            return Response({'error': 'حدّد بنداً واحداً على الأقل لمرتجع الإرسالية.'}, status=status.HTTP_400_BAD_REQUEST)

        branch = get_branch(request, tenant)
        notes = str(request.data.get('notes') or '')[:500]

        try:
            with transaction.atomic():
                gr = create_goods_return(
                    tenant,
                    invoice=invoice,
                    receipt=receipt,
                    return_date=return_date,
                    branch=branch,
                    notes=notes,
                    lines=lines,
                    user=request.user,
                )
                if should_post:
                    gr = post_goods_return(gr, user=request.user)
        except (DjangoValidationError, ValidationError) as ve:
            return Response({'error': _extract_error_message(ve)}, status=status.HTTP_400_BAD_REQUEST)
        except IntegrityError:
            logger.warning('goods return create integrity conflict', exc_info=True)
            return Response(
                {'error': 'تعذّر حفظ المستند، أعد المحاولة.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception:
            logger.exception('goods return create failed')
            return Response(
                {'error': 'حدث خطأ غير متوقع أثناء حفظ مرتجع الإرسالية.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        log_activity(
            action='post' if should_post else 'create',
            entity_type='goods_return',
            entity_id=gr.id,
            entity_label=gr.return_number,
            description='إنشاء وترحيل مرتجع إرسالية' if should_post else 'إنشاء مسودة مرتجع إرسالية',
            partner_ids=[gr.partner_id] if gr.partner_id else [],
            request=request,
        )
        gr.refresh_from_db()
        return Response(GoodsReturnSerializer(gr).data, status=status.HTTP_201_CREATED)

    def destroy(self, request, *args, **kwargs):
        require_perm(request, 'purchase.goods_return.create')
        gr = self.get_object()
        if gr.status != GoodsReturn.STATUS_DRAFT:
            return Response(
                {'error': 'لا يمكن حذف مرتجع إرسالية مرحّل أو ملغى.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        number, partner_id, gr_id = gr.return_number, gr.partner_id, gr.id
        with transaction.atomic():
            # الفحص أعلاه على نسخةٍ غير مقفلة: ترحيلٌ متزامن بينها وبين الحذف كان
            # يمحو مرتجعاً مرحّلاً بقيده وحركاته. يُعاد الفحص على الصف المقفل بالترتيب
            # الثابت (الفاتورة ← بنودها ← المرتجع ← الإرساليات).
            _, _, locked, _ = _lock_grr_context(
                tenant_id=gr.tenant_id, invoice_id=gr.invoice_id,
                goods_return_id=gr.id, receipt_ids=_receipt_ids_for(gr),
            )
            if locked is None or locked.status != GoodsReturn.STATUS_DRAFT:
                logger.warning(
                    'goods return destroy refused: %s no longer draft (%s)',
                    number, getattr(locked, 'status', None),
                )
                return Response(
                    {'error': 'لا يمكن حذف مرتجع إرسالية مرحّل أو ملغى.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            locked.delete()
        log_activity(
            action='delete',
            entity_type='goods_return',
            entity_id=gr_id,
            entity_label=number,
            description='حذف مسودة مرتجع إرسالية',
            partner_ids=[partner_id] if partner_id else [],
            request=request,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['post'], url_path='post')
    @requires_perm('purchase.goods_return.post')
    def post_return(self, request, pk=None):
        gr = self.get_object()
        try:
            gr = post_goods_return(gr, user=request.user)
        except (DjangoValidationError, ValidationError) as ve:
            return Response({'error': _extract_error_message(ve)}, status=status.HTTP_400_BAD_REQUEST)

        log_activity(
            action='post',
            entity_type='goods_return',
            entity_id=gr.id,
            entity_label=gr.return_number,
            description='ترحيل مرتجع إرسالية',
            partner_ids=[gr.partner_id] if gr.partner_id else [],
            request=request,
        )
        return Response(GoodsReturnSerializer(gr).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'], url_path='void')
    @requires_perm('purchase.goods_return.void')
    def void_return(self, request, pk=None):
        gr = self.get_object()
        try:
            gr = void_goods_return(gr, user=request.user)
        except (DjangoValidationError, ValidationError) as ve:
            return Response({'error': _extract_error_message(ve)}, status=status.HTTP_400_BAD_REQUEST)

        log_activity(
            action='unpost',
            entity_type='goods_return',
            entity_id=gr.id,
            entity_label=gr.return_number,
            description='إلغاء مرتجع إرسالية',
            partner_ids=[gr.partner_id] if gr.partner_id else [],
            request=request,
        )
        return Response(GoodsReturnSerializer(gr).data, status=status.HTTP_200_OK)
