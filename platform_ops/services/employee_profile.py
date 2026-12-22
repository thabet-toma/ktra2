"""ملفّ الموظف (212): أهدافه الشهرية وبطاقة تعريفه."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.db import transaction

from ..models import (
    PlatformActivityLog,
    PlatformEmployee,
)
from .foundation import PlatformOpsError
from .activity import log_platform_activity

def set_employee_targets(
    *, employee, capacity_target=None, monthly_units_target=None, actor=None,
) -> PlatformEmployee:
    """ضبطُ مستهدفَي الموظّف — الحقلان الوحيدان اللذان لم يكن لهما بابٌ في النظام.

    كلاهما كان يُملأ من الـshell وحدَه: `PlatformEmployeeViewSet` للقراءة فقط، ولا
    `admin.py` في التطبيق، ولا حقلَ تحريرٍ في أيّ شاشة — فمقامُ درجةِ الموظّف وطاقةُ
    إسناده صفرٌ لكلّ موظّفٍ حقيقيّ إلى الأبد.

    **ولا يُمرَّران معاً بلا تمييز**: `capacity_target` يُقاس بالشركات الموزونة وبعدد
    الأوامر، و`monthly_units_target` بوحدات المستندات — فكلٌّ يُضبط وحدَه ويُسجَّل
    وحدَه، ومن يمرّر `None` لا يمسّ حقلَه.

    وتغييرُ أيٍّ منهما يغيّر درجةً ومحفظةً وشريطَ تدخّل، فلا يمرّ بلا أثر: `قبلُ وبعدُ`
    في `PlatformActivityLog`.
    """
    updates: dict[str, Decimal] = {}
    for field_name, raw in (
        ("capacity_target", capacity_target),
        ("monthly_units_target", monthly_units_target),
    ):
        if raw is None:
            continue
        try:
            value = Decimal(str(raw))
        except (InvalidOperation, TypeError, ValueError):
            raise PlatformOpsError("invalid_target", f"قيمةُ «{field_name}» ليست رقماً.")
        if value < Decimal("0.00"):
            raise PlatformOpsError("invalid_target", "المستهدَفُ لا يكون سالباً.")
        updates[field_name] = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    if not updates:
        raise PlatformOpsError("no_target_provided", "لم يُمرَّر أيُّ مستهدَفٍ لضبطه.")

    with transaction.atomic():
        locked = PlatformEmployee.objects.select_for_update().get(pk=getattr(employee, "pk", employee))
        before = {name: getattr(locked, name) for name in updates}
        for name, value in updates.items():
            setattr(locked, name, value)
        locked.save(update_fields=[*updates, "updated_at"])

        # داخلَ المعاملة: سجلٌّ يفشل بعد حفظٍ مُعتمَدٍ يترك مقاماً تغيّر بلا
        # «قبلُ وبعدُ»، فتصير كلُّ درجةٍ حُسبت قبله غيرَ قابلةٍ للمراجعة.
        log_platform_activity(
            employee=locked,
            action=PlatformActivityLog.Action.OTHER,
            description="ضبطُ مستهدفات الموظّف",
            entity_type="employee_targets",
            entity_id=locked.pk,
            details={
                "operation": "set_employee_targets",
                "actor_user_id": getattr(actor, "pk", None),
                "before": {name: str(value) for name, value in before.items()},
                "after": {name: str(value) for name, value in updates.items()},
            },
        )
    return locked


def set_employee_profile_card(
    *, employee, photo_url=None, phone=None, job_title=None, is_manager: bool, actor=None,
) -> PlatformEmployee:
    """ضبطُ حقول بطاقة الموظّف الشخصيّة الثلاثة (211-Q).

    `job_title` لمدير العمليات وحده — عنوانُ العرض تعيينُ صاحب العمل ويظهر على
    لوحة الفريق، خلافاً لـ`specialty` المفتاحيّ. أمّا `photo_url` و`phone` فبياناتُ
    الموظّف هو، يضبطهما بنفسه أو مديرُه. ومن يمرّر `None` لا يمسّ حقلَه.
    """
    if job_title is not None and not is_manager:
        raise PlatformOpsError(
            "job_title_is_manager_only", "المسمّى الوظيفي لمدير العمليات وحده.", status_code=403,
        )

    updates: dict[str, str] = {}
    for field_name, raw in (
        ("photo_url", photo_url),
        ("phone", phone),
        ("job_title", job_title),
    ):
        if raw is None:
            continue
        updates[field_name] = str(raw).strip()

    if not updates:
        raise PlatformOpsError("no_field_provided", "لم يُمرَّر أيُّ حقلٍ لضبطه.")

    # **القيدُ المُعلَن في النموذج لا يُنفَّذ من تلقائه**: `save()` لا يستدعي
    # المدقّقات، فيبقى `max_length` و`URLField` توثيقاً لا حارساً. وSQLite في
    # الاختبارات يبتلع الطويلَ صامتاً بينما MySQL يردّ 1406 في وجه المستخدم —
    # فالعيبُ يمرّ أخضرَ هنا ويقع هناك. نُشغّل مدقّقَ الحقل نفسِه فيُردّ 400
    # برسالةٍ عربيّةٍ بدل خمسمئةٍ صامتة.
    from django.core.exceptions import ValidationError as DjangoValidationError

    for name, value in updates.items():
        field = PlatformEmployee._meta.get_field(name)
        try:
            field.clean(value, None)
        except DjangoValidationError as exc:
            raise PlatformOpsError(
                "invalid_profile_field",
                f"قيمةٌ غير صالحة للحقل «{field.verbose_name}»: " + "، ".join(exc.messages),
            ) from exc

    with transaction.atomic():
        locked = PlatformEmployee.objects.select_for_update().get(pk=getattr(employee, "pk", employee))
        before = {name: getattr(locked, name) for name in updates}
        for name, value in updates.items():
            setattr(locked, name, value)
        locked.save(update_fields=[*updates, "updated_at"])

        log_platform_activity(
            employee=locked,
            action=PlatformActivityLog.Action.OTHER,
            description="ضبطُ بطاقة الموظّف الشخصيّة",
            entity_type="employee_profile_card",
            entity_id=locked.pk,
            details={
                "operation": "set_employee_profile_card",
                "actor_user_id": getattr(actor, "pk", None),
                "before": before,
                "after": updates,
            },
        )
    return locked
