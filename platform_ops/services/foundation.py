"""الأساس المشترك: logger و_UNSET وDEFAULT_SERVICE_PLAN والاستثناءات وis_platform_employee وbuild_user_identity_snapshot."""
import logging

from ..models import (
    PlatformEmployee,
)

logger = logging.getLogger(__name__)

_UNSET = object()
DEFAULT_SERVICE_PLAN = "standard"



class PlatformOpsError(Exception):
    """خطأ عام في خدمات عمليات المنصة."""

    def __init__(self, code: str, detail: str, status_code: int = 400):
        self.code = code
        self.detail = detail
        self.status_code = status_code
        super().__init__(detail)


class IntegrationKeyError(PlatformOpsError):
    """خطأ في عمليات مفاتيح قنوات الاستقبال."""

    pass


class IntegrationKeyConflict(IntegrationKeyError):
    """تعارض في مفتاح قناة الاستقبال (موجود مسبقاً أو غير متوافق)."""

    def __init__(self, code: str, detail: str, status_code: int = 409):
        super().__init__(code, detail, status_code=status_code)


class WorkOrderError(PlatformOpsError):
    """خطأ في عمليات أو أوامر العمل."""

    pass


class WorkOrderTransitionError(WorkOrderError):
    """خطأ في انتقال حالة أمر العمل غير المسموح به."""

    pass


class EngagementError(PlatformOpsError):
    """خطأ في شروط الإسناد أو التحقق من دورة حياة الارتباط."""

    pass


class EngagementConflict(EngagementError):
    """تعارض في حالة الارتباط أو تكرار ارتباط نشط لنفس الموظف والشركة."""

    def __init__(self, code: str, detail: str, status_code: int = 409):
        super().__init__(code, detail, status_code=status_code)


class DailyRatingError(PlatformOpsError):
    """خطأ في التقييم اليومي."""

    pass


class DailyRatingConflict(DailyRatingError):
    """تعارض في التقييم اليومي (مثل محاولة تعديل ثانية)."""

    def __init__(self, code: str, detail: str, status_code: int = 400):
        super().__init__(code, detail, status_code=status_code)


class BillingError(PlatformOpsError):
    """خطأ عام في عمليات فوترة اشتراكات المنصة (المرحلة 8A)."""

    pass


class BillingConfigurationError(BillingError):
    """خطأ في إعدادات الفوترة (عميل الفوترة أو الأصناف الخدمية أو العملة)."""

    pass


class SubscriptionManagementError(PlatformOpsError):
    """خطأ في تفعيل أو إعداد اشتراك خدمة المنصة."""


class SubscriptionManagementConflict(SubscriptionManagementError):
    """تعارض في انتقال أو إنشاء اشتراك خدمة."""

    def __init__(self, code: str, detail: str):
        super().__init__(code, detail, status_code=409)


class PerformanceEvaluationPolicyError(PlatformOpsError):
    """خطأ في إدارة نسخ سياسة تقييم الأداء (210-D)."""


class PerformanceEvaluationPolicyConflict(PerformanceEvaluationPolicyError):
    def __init__(self, code: str, detail: str):
        super().__init__(code, detail, status_code=409)


class EmployeeCompensationPolicyError(PlatformOpsError):
    """خطأ في إدارة نسخ سياسة تعويض الموظف (210-D)."""


class EmployeeCompensationPolicyConflict(EmployeeCompensationPolicyError):
    def __init__(self, code: str, detail: str):
        super().__init__(code, detail, status_code=409)


class WalletError(PlatformOpsError):
    """خطأ في محفظة الموظف أو عمولة الاكتساب (210-D)."""


class WalletConflict(WalletError):
    def __init__(self, code: str, detail: str):
        super().__init__(code, detail, status_code=409)


class MonthCloseBlockedError(PlatformOpsError):
    """إغلاق الشهر محجوبٌ بتسليماتٍ لا تزال بانتظار المراجعة (§٥، §٧)."""

    def __init__(self, code: str, detail: str, blockers: list[int] | None = None):
        super().__init__(code, detail, status_code=409)
        self.blockers = blockers or []


class PlatformTaskError(PlatformOpsError):
    """خطأ في مهامّ موظّفي المنصّة أو إسناداتها أو تسليماتها (212-E)."""

    pass


class BillingPeriodError(BillingError):
    """خطأ في دورة الفوترة (طلب دورة غير مطابقة لدورة الاشتراك أو اشتراك غير نشط)."""

    pass


class RatingTokenNotFound(PlatformOpsError):
    """الرمز غير موجود أو غير صالح => 404 (طابق سابقة docshare)."""

    def __init__(self, detail: str = "الرابط غير صالح أو غير موجود."):
        super().__init__("token_not_found", detail, status_code=404)


class RatingTokenGone(PlatformOpsError):
    """الرمز انتهت صلاحيته أو أُبطل => 410 (طابق سابقة docshare)."""

    def __init__(self, detail: str = "انتهت صلاحية هذا الرابط."):
        super().__init__("token_expired", detail, status_code=410)


class JobGone(Exception):
    """انتهت فترة التقديم على الوظيفة أو أُغلقت (410)."""


class InvitationGone(Exception):
    """رابط الدعوة مستهلك أو منتهي الصلاحية (410)."""


class TrackingSessionExpired(Exception):
    """جلسةُ متابعة المتقدّم انتهت أو عُبث بتوقيعها (401) — #215."""


class ApplicantReplyClosed(Exception):
    """الطلبُ أُغلق فلم يعد يقبل ردّاً (403) — #215."""



def is_platform_employee(user, active_only: bool = True) -> bool:
    """هل المستخدم موظف عمليات منصة؟

    الهوية صريحة بوجود صف في PlatformEmployee ولا تُستنتج من كونه سوبر أدمن
    أو له دور مدير في أي شركة.
    """
    if not user or not getattr(user, "is_authenticated", False):
        return False
    qs = PlatformEmployee.objects.filter(user=user)
    if active_only:
        qs = qs.filter(status=PlatformEmployee.Status.ACTIVE)
    return qs.exists()


def build_user_identity_snapshot(user) -> dict:
    """إنشاء لقطة هوية ثابتة ومستقرة للمستخدم.

    تبقى هذه اللقطة مقروءة ومفيدة في سجلات التدقيق حتى لو حُذفت العضوية أو المستخدم لاحقاً.
    """
    if not user:
        return {}
    full_name = ""
    if hasattr(user, "get_full_name"):
        try:
            full_name = user.get_full_name()
        except Exception:
            full_name = ""
    if not full_name:
        first = getattr(user, "first_name", "")
        last = getattr(user, "last_name", "")
        full_name = f"{first} {last}".strip()

    return {
        "user_id": user.pk,
        "username": getattr(user, "username", ""),
        "email": getattr(user, "email", ""),
        "full_name": full_name or getattr(user, "username", ""),
    }
