"""رابط الطلب العام: مدة الصلاحية وإلغاء المشاركة الحيّة ورفض الردّ المجهول."""

from django.core.exceptions import ValidationError
from django.db import transaction

from django.utils import timezone


@transaction.atomic
def reject_public_quote_request(request_row, *, user=None):
    """يرفض ردّاً مجهولاً — الصفّ يبقى بحالة `rejected`، لا حذف ولا قائمة حظر
    (مواصفة #147). التكرار من نفس المرسِل صفٌّ جديدٌ مستقلّ يُقرَّر بمفرده."""
    from logistics.models import PublicSupplierQuoteRequest

    locked = PublicSupplierQuoteRequest.objects.select_for_update().get(pk=request_row.pk)
    if locked.status != PublicSupplierQuoteRequest.STATUS_PENDING:
        raise ValidationError('هذا الردّ سبق أن قُرِّر بشأنه.')
    locked.status = PublicSupplierQuoteRequest.STATUS_REJECTED
    locked.decided_at = timezone.now()
    locked.decided_by = user if user is not None and getattr(user, 'is_authenticated', False) else None
    locked.save(update_fields=['status', 'decided_at', 'decided_by'])
    return locked


def public_rfq_share_expiry_days(rfq) -> int:
    """أيّامُ صلاحيةِ رابطٍ عامّ جديد على هذه الطلبية — مواصفة #147 (المرحلة 3ب).

    **تتّبع مهلة الردّ لا الشهر الافتراضي**: رابطٌ يكتب لا يُقرأ مرّةً — يبقى
    متداولاً بين غرباء طالما الطلبية مفتوحة، فمدّته الطبيعية هي مدّة الطلبية
    نفسها لا ثلاثين يوماً ثابتة.

    **التقريب لأعلى إلى أقرب مدّةٍ مسموحة** (`docshare.services
    .ALLOWED_EXPIRY_DAYS`) لا القيمة الحرفية بين التاريخين: ذلك الثابت مجموعةٌ
    مغلقة (٧/٣٠/٩٠) يفرضها `create_share` على كل رابطٍ في المنصّة — قيمةٌ
    خارجها تسقط صامتةً إلى الشهر الافتراضي (`days not in ALLOWED_EXPIRY_DAYS`)،
    فرابطٌ مهلته خمسة أيام كان سيُمنح شهراً كاملاً بدل أن يُقرَّب لأقرب مدّةٍ
    فعلية تغطّيه. **تنازلٌ واعٍ**: المهلة المعروضة قد تتجاوز الموعد الفعلي
    ببضعة أيام (تُقرَّب لأعلى)، أو تقصر عنه إن تجاوزت أقصى مدّةٍ مسموحة (٩٠
    يوماً) — الموردون يتفاوتون في الردّ، وتمديد الرابط يدوياً يبقى ممكناً.
    """
    from docshare.services import ALLOWED_EXPIRY_DAYS, DEFAULT_EXPIRY_DAYS

    if not rfq.reply_deadline:
        return DEFAULT_EXPIRY_DAYS
    needed = (rfq.reply_deadline - timezone.localdate()).days
    if needed <= 0:
        return DEFAULT_EXPIRY_DAYS
    for allowed in sorted(ALLOWED_EXPIRY_DAYS):
        if needed <= allowed:
            return allowed
    return max(ALLOWED_EXPIRY_DAYS)


def revoke_live_public_rfq_share(tenant, rfq, *, user=None, request=None):
    """يُبطل الرابط العامّ **الحيّ** لهذه الطلبية إن وُجد — مواصفة #147 (المرحلة
    3ب، البند 6): ترسيةٌ أو إلغاءٌ **يُغلقان الرابط تلقائياً** فوق رفض
    `docshare.documents.purchase_docs._rfq_quote_is_open` نفسِه للإرسال —
    حِزامٌ وحمّالة: الصفّ يقرأ الآن ميّتاً (`is_revoked`) لا مرفوضاً بصمت عند
    كل محاولة إرسال. الصفّ **يبقى** — `revoke_share` لا تحذف أبداً.

    نفس الاستدعاء يخدم الإبطال اليدويّ («أوقف استقبال العروض») — يعيد الصفَّ
    المُبطَل أو `None` إن لم يكن هناك رابطٌ عامٌّ حيٌّ أصلاً، كي يميّز المستدعي
    (الفعل اليدويّ) بين إبطالٍ فعليّ ولا شيء ليُبطَل.
    """
    from docshare.models import DOC_PURCHASE_RFQ
    from docshare import services as docshare_services

    share = docshare_services.active_share(
        tenant, DOC_PURCHASE_RFQ, rfq.pk, is_public=True,
    )
    if share is None:
        return None
    return docshare_services.revoke_share(share, user=user, request=request)
