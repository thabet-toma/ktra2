"""الثوابت المشتركة ودالّة تنسيق الكمية `_fmt_qty`."""

from decimal import Decimal


# T-PCTX: أنواع حركات المخزون التي يسبّبها **مستند فاتورة الشراء نفسه**.
# سند الاستلام المستقلّ (GR/IR) يحمل `GOODS_RECEIPT` بمعرّف السند لا الفاتورة،
# فلا يدخل هنا — تبويب الفاتورة يقول ما فعلته هي.
PURCHASE_STOCK_REFERENCE_TYPES = ("PURCHASE_INVOICE", "PURCHASE_RETURN")

GR_IR_ACCOUNT_CODE = "2110"
GR_IR_ACCOUNT_NAME = "بضاعة مُستلَمة لم تُفوتَر (GR/IR Clearing)"

PRICE_VARIANCE_ACCOUNT_CODE = "5105"
PRICE_VARIANCE_ACCOUNT_NAME = "فروقات أسعار الشراء"

DEC = Decimal("0.01")
# دقّة الكميات = دقّة العمود نفسه (`decimal_places=4`). التقريب صريحٌ هنا كي لا
# يخرج «الباقي» مرّةً «1550.0000» ومرّةً «0» فيختلف شكل الرقم بين حالتين.
QTY = Decimal("0.0001")


def _fmt_qty(value: Decimal) -> str:
    q = Decimal(str(value or 0)).quantize(QTY)
    if q == q.to_integral_value():
        return str(int(q))
    return format(q, 'f').rstrip('0').rstrip('.')
