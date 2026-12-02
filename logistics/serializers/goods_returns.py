from decimal import Decimal

from rest_framework import serializers

from logistics.models import GoodsReturn, GoodsReturnLine


class GoodsReturnLineSerializer(serializers.ModelSerializer):
    """سطر مرتجع إرسالية شراء."""

    product_name = serializers.SerializerMethodField(read_only=True)
    item_name = serializers.CharField(source='item.name', read_only=True, default=None)
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True, default=None)

    class Meta:
        model = GoodsReturnLine
        fields = [
            'id', 'receipt_line', 'item', 'item_name',
            'product', 'product_name', 'warehouse', 'warehouse_name',
            'quantity', 'clearing_unit_cost', 'serials', 'movement',
        ]
        read_only_fields = fields

    def get_product_name(self, obj):
        if not obj.product_id:
            return None
        from inventory.services import product_display_name
        return product_display_name(obj.product)


class GoodsReturnListSerializer(serializers.ModelSerializer):
    """ملخّص مرتجع إرسالية للقائمة."""

    invoice_number = serializers.CharField(
        source='invoice.invoice_number', read_only=True, default=None,
    )
    receipt_number = serializers.CharField(
        source='receipt.receipt_number', read_only=True, default=None,
    )
    partner_name = serializers.CharField(
        source='partner.name', read_only=True, default='',
    )
    lines_count = serializers.SerializerMethodField()
    total_quantity = serializers.SerializerMethodField()

    class Meta:
        model = GoodsReturn
        fields = [
            'id', 'return_number', 'return_date', 'status',
            'invoice', 'invoice_number', 'receipt', 'receipt_number',
            'partner', 'partner_name', 'journal', 'auto_created_by',
            'notes', 'lines_count', 'total_quantity',
            'created_at', 'updated_at',
        ]
        read_only_fields = fields

    def get_lines_count(self, obj):
        annotated = getattr(obj, '_lines_count', None)
        if annotated is not None:
            return annotated
        return obj.lines.count()

    def get_total_quantity(self, obj):
        annotated = getattr(obj, '_total_quantity', None)
        if annotated is not None:
            return str(annotated)
        return str(sum((line.quantity for line in obj.lines.all()), Decimal('0')))


class GoodsReturnSerializer(GoodsReturnListSerializer):
    lines = GoodsReturnLineSerializer(many=True, read_only=True)

    class Meta(GoodsReturnListSerializer.Meta):
        fields = GoodsReturnListSerializer.Meta.fields + ['lines']
        read_only_fields = fields
