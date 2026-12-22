"""سياسات اشتراك الخدمة: النسخ والتحقق والمعاينة والتفعيل والبحث عن عملاء الفوترة."""
import datetime
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.db.models import Max, Q
from django.utils import timezone

from tenants.models import Tenant

from ..models import (
    MAX_SERVICE_TRIAL_DAYS,
    ServiceSubscriptionPolicyEvent,
    ServiceSubscriptionPolicy,
    ServiceSubscription,
)
from .foundation import (
    logger,
    _UNSET,
    BillingConfigurationError,
    SubscriptionManagementError,
    SubscriptionManagementConflict,
)

def _validate_subscription_decimal(value, field_name: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise SubscriptionManagementError(field_name, f"قيمة {field_name} غير صالحة.")
    if not result.is_finite() or result < Decimal("0.00"):
        raise SubscriptionManagementError(field_name, f"قيمة {field_name} يجب أن تكون صفراً أو أكبر.")
    return result.quantize(Decimal("0.01"))


def _validate_included_quota(value) -> int:
    # `bool` فرعٌ من `int` في بايثون — `True` ليست حصّة.
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise SubscriptionManagementError(
            "included_quota",
            "الحصة المشمولة يجب أن تكون عدداً صحيحاً غير سالب.",
        )
    return value


def _normalize_plan(plan) -> str:
    return str(plan or "").strip()[:50]


def get_active_subscription_policy(at: datetime.datetime | None = None, plan: str = ""):
    """يعيد نسخة السياسة السارية لخطة في لحظة محددة، دون تخمين افتراضي.

    النسخة الخاصة بالخطة تغلب العامة (`plan` فارغ)، والسريان من نافذة
    `effective_from`/`effective_to` — فالنسخة المجدولة لتاريخ لاحق لا تسري قبله.
    """
    moment = at or timezone.now()
    in_effect = (
        ServiceSubscriptionPolicy.objects
        .filter(status=ServiceSubscriptionPolicy.Status.ACTIVE, effective_from__lte=moment)
        .filter(Q(effective_to__isnull=True) | Q(effective_to__gt=moment))
    )
    plan = _normalize_plan(plan)
    if plan:
        specific = in_effect.filter(plan=plan).order_by("-version").first()
        if specific is not None:
            return specific
    return in_effect.filter(plan="").order_by("-version").first()


def _resolve_billing_product(value, field_name: str):
    """يقبل صنفاً أو معرّفه أو لا شيء؛ المعرّف غير الموجود خطأ نطاق 400 لا 500."""
    from inventory.models import Product

    if value is None or value == "":
        return None
    if isinstance(value, Product):
        return value
    product = Product.objects.filter(pk=value).first()
    if product is None:
        raise SubscriptionManagementError(f"{field_name}_not_found", "صنف الفوترة المحدد غير موجود.")
    return product


def _validate_policy_billing_products(
    *, billing_tenant_id, fixed_fee_product, overage_product, overage_unit_price, require_complete: bool,
):
    """صنفا الفوترة خدميان ويتبعان شركة فوترة المنصة نفسها — القاعدة التي يفرضها `billing_preflight` لاحقاً.

    `require_complete` لحظة التفعيل: صنف الرسم إلزامي، وصنف التجاوز إلزامي متى كان سعر التجاوز أكبر من صفر،
    كي لا تُنشأ اشتراكات لا يمكن فوترتها.
    """
    for field_name, product in (("fixed_fee_product", fixed_fee_product), ("overage_product", overage_product)):
        if product is None:
            continue
        if product.tenant_id != billing_tenant_id:
            raise SubscriptionManagementError(
                f"{field_name}_cross_tenant", "صنف الفوترة يجب أن يتبع شركة فوترة المنصة المحددة في السياسة.",
            )
        if not getattr(product, "is_service", False):
            raise SubscriptionManagementError(f"{field_name}_not_service", "صنف الفوترة يجب أن يكون صنفاً خدمياً.")
    if require_complete and fixed_fee_product is None:
        raise SubscriptionManagementError("fixed_fee_product_required", "حدّد صنف الرسم الشهري قبل تفعيل السياسة.")
    if require_complete and overage_unit_price > Decimal("0.00") and overage_product is None:
        raise SubscriptionManagementError(
            "overage_product_required", "حدّد صنف العمليات الزائدة لسياسة سعر تجاوزها أكبر من صفر.",
        )


def search_policy_billing_products(*, policy, query: str = "", limit: int = 20):
    """أصناف خدمية في شركة فوترة السياسة وحدها — لا معامل شركة من الطالب."""
    from inventory.models import Product

    billing_tenant_id = ServiceSubscriptionPolicy.objects.filter(
        pk=getattr(policy, "pk", policy),
    ).values_list("billing_tenant_id", flat=True).first()
    if billing_tenant_id is None:
        return Product.objects.none()
    qs = Product.objects.filter(tenant_id=billing_tenant_id, is_service=True)
    query = str(query or "").strip()
    if query:
        qs = qs.filter(Q(sku__icontains=query) | Q(name_ar__icontains=query))
    return qs.order_by("sku")[:limit]


def _resolve_billing_tenant(billing_tenant):
    if billing_tenant is None:
        raise SubscriptionManagementError(
            "billing_tenant_required",
            "شركة فوترة المنصة مطلوبة قبل تفعيل سياسة الاشتراك.",
        )
    if isinstance(billing_tenant, Tenant):
        return billing_tenant
    try:
        return Tenant.objects.get(pk=billing_tenant)
    except (Tenant.DoesNotExist, ValueError, TypeError):
        raise SubscriptionManagementError(
            "billing_tenant_not_found",
            "شركة فوترة المنصة غير موجودة.",
        )


def _validate_subscription_policy_values(
    *, monthly_fee, included_quota, trial_days, billing_tenant, overage_unit_price=Decimal("0.00"),
):
    billing_tenant = _resolve_billing_tenant(billing_tenant)
    monthly_fee = _validate_subscription_decimal(monthly_fee, "monthly_fee")
    overage_unit_price = _validate_subscription_decimal(overage_unit_price, "overage_unit_price")
    included_quota = _validate_included_quota(included_quota)
    try:
        trial_days = int(trial_days)
    except (TypeError, ValueError):
        raise SubscriptionManagementError("trial_days", "مدة التجربة يجب أن تكون عدداً صحيحاً.")
    if not 0 <= trial_days <= MAX_SERVICE_TRIAL_DAYS:
        raise SubscriptionManagementError(
            "trial_days",
            f"مدة التجربة يجب أن تكون بين 0 و{MAX_SERVICE_TRIAL_DAYS} يوماً.",
        )
    return monthly_fee, included_quota, trial_days, billing_tenant, overage_unit_price


def _policy_event_details(policy):
    return {
        "plan": policy.plan,
        "fixed_fee_product_id": policy.fixed_fee_product_id,
        "overage_product_id": policy.overage_product_id,
        "billing_tenant_id": policy.billing_tenant_id,
        "monthly_fee": str(policy.monthly_fee),
        "included_quota": policy.included_quota,
        "trial_days": policy.trial_days,
        "overage_unit_price": str(policy.overage_unit_price),
    }


def _log_subscription_policy_event(policy, *, action, actor=None, correlation_id="", details=None):
    """حدثُ تدقيقٍ للسياسة داخل معاملة الكتابة نفسها — لا مسار تعديل أو حذف له."""
    return ServiceSubscriptionPolicyEvent.objects.create(
        policy=policy,
        action=action,
        actor=actor if getattr(actor, "pk", None) else None,
        correlation_id=str(correlation_id or "")[:64],
        details=details or {},
    )


def create_subscription_policy_draft(
    *,
    actor=None,
    billing_tenant,
    monthly_fee=_UNSET,
    included_quota=_UNSET,
    trial_days=_UNSET,
    overage_unit_price=_UNSET,
    plan: str = "",
    fixed_fee_product=None,
    overage_product=None,
    correlation_id: str = "",
    cloned_from=None,
):
    """ينشئ نسخة مسودة مؤرخة من افتراضيات الاشتراك.

    الحقول الغائبة تأخذ افتراضيات النموذج — الواجهة لا تحمل أرقام الـpilot.
    `cloned_from` يجعل حدث التدقيق `cloned` بمصدره بدل `created`.

    لا `select_for_update` لحساب رقم النسخة: قفلُ مدى فارغ على MySQL يأخذ
    gap lock فتتشابك معاملتان تُدرجان معاً (1213، لا IntegrityError). القيدُ
    الفريد على `version` هو الحارس: المعاملة الثانية تنتظر ثم تُرفض بتكرار
    المفتاح ← 409 «أعد المحاولة».
    """
    if monthly_fee is _UNSET:
        monthly_fee = ServiceSubscriptionPolicy._meta.get_field("monthly_fee").default
    if included_quota is _UNSET:
        included_quota = ServiceSubscriptionPolicy._meta.get_field("included_quota").default
    if trial_days is _UNSET:
        trial_days = ServiceSubscriptionPolicy._meta.get_field("trial_days").default
    if overage_unit_price is _UNSET:
        overage_unit_price = ServiceSubscriptionPolicy._meta.get_field("overage_unit_price").default
    monthly_fee, included_quota, trial_days, billing_tenant, overage_unit_price = (
        _validate_subscription_policy_values(
            monthly_fee=monthly_fee,
            included_quota=included_quota,
            trial_days=trial_days,
            billing_tenant=billing_tenant,
            overage_unit_price=overage_unit_price,
        )
    )
    fixed_fee_product = _resolve_billing_product(fixed_fee_product, "fixed_fee_product")
    overage_product = _resolve_billing_product(overage_product, "overage_product")
    _validate_policy_billing_products(
        billing_tenant_id=billing_tenant.pk,
        fixed_fee_product=fixed_fee_product,
        overage_product=overage_product,
        overage_unit_price=overage_unit_price,
        require_complete=False,
    )
    with transaction.atomic():
        last_version = ServiceSubscriptionPolicy.objects.aggregate(Max("version"))["version__max"] or 0
        try:
            # نقطةُ حفظٍ حول الإدراج كي لا تبقى المعاملةُ الخارجية معطوبةً بعد IntegrityError.
            with transaction.atomic():
                policy = ServiceSubscriptionPolicy.objects.create(
                    version=last_version + 1,
                    status=ServiceSubscriptionPolicy.Status.DRAFT,
                    plan=_normalize_plan(plan),
                    billing_tenant=billing_tenant,
                    fixed_fee_product=fixed_fee_product,
                    overage_product=overage_product,
                    monthly_fee=monthly_fee,
                    included_quota=included_quota,
                    trial_days=trial_days,
                    overage_unit_price=overage_unit_price,
                    created_by=actor if getattr(actor, "pk", None) else None,
                )
        except IntegrityError:
            raise SubscriptionManagementConflict(
                "subscription_policy_version_conflict",
                "تعذر إنشاء نسخة سياسة جديدة؛ أعد المحاولة.",
            )
        details = {"after": _policy_event_details(policy)}
        if cloned_from is not None:
            details["source_policy_id"] = cloned_from.pk
        _log_subscription_policy_event(
            policy,
            action=(
                ServiceSubscriptionPolicyEvent.Action.CLONED
                if cloned_from is not None
                else ServiceSubscriptionPolicyEvent.Action.CREATED
            ),
            actor=actor,
            correlation_id=correlation_id,
            details=details,
        )
    logger.info(
        "platform.subscription_policy_draft_created policy=%s version=%s actor=%s",
        policy.pk,
        policy.version,
        getattr(actor, "pk", None),
    )
    return policy


def clone_subscription_policy_to_draft(*, policy, actor=None, correlation_id: str = ""):
    """ينسخ نسخة نشطة أو منتهية إلى مسودة جديدة قابلة للتعديل — النسخ الأخرى لا تُعدَّل أبداً."""
    source = ServiceSubscriptionPolicy.objects.get(pk=getattr(policy, "pk", policy))
    return create_subscription_policy_draft(
        actor=actor,
        billing_tenant=source.billing_tenant_id,
        monthly_fee=source.monthly_fee,
        included_quota=source.included_quota,
        trial_days=source.trial_days,
        overage_unit_price=source.overage_unit_price,
        plan=source.plan,
        fixed_fee_product=source.fixed_fee_product_id,
        overage_product=source.overage_product_id,
        correlation_id=correlation_id,
        cloned_from=source,
    )


@transaction.atomic
def update_subscription_policy_draft(*, policy, actor=None, correlation_id: str = "", **changes):
    """يعدّل المسودة فقط؛ النسخ النشطة والمنتهية غير قابلة للتغيير."""
    allowed = {
        "billing_tenant", "monthly_fee", "included_quota", "trial_days", "overage_unit_price",
        "plan", "fixed_fee_product", "overage_product",
    }
    if set(changes) - allowed:
        raise SubscriptionManagementError("unsupported_field", "يوجد حقل سياسة غير مسموح بتعديله.")
    locked = ServiceSubscriptionPolicy.objects.select_for_update().get(pk=getattr(policy, "pk", policy))
    if locked.status != ServiceSubscriptionPolicy.Status.DRAFT:
        raise SubscriptionManagementConflict("subscription_policy_immutable", "لا يمكن تعديل سياسة مفعلة أو منتهية.")
    monthly_fee, included_quota, trial_days, billing_tenant, overage_unit_price = (
        _validate_subscription_policy_values(
            monthly_fee=changes.get("monthly_fee", locked.monthly_fee),
            included_quota=changes.get("included_quota", locked.included_quota),
            trial_days=changes.get("trial_days", locked.trial_days),
            billing_tenant=changes.get("billing_tenant", locked.billing_tenant),
            overage_unit_price=changes.get("overage_unit_price", locked.overage_unit_price),
        )
    )
    fixed_fee_product = _resolve_billing_product(
        changes.get("fixed_fee_product", locked.fixed_fee_product_id), "fixed_fee_product",
    )
    overage_product = _resolve_billing_product(
        changes.get("overage_product", locked.overage_product_id), "overage_product",
    )
    _validate_policy_billing_products(
        billing_tenant_id=billing_tenant.pk,
        fixed_fee_product=fixed_fee_product,
        overage_product=overage_product,
        overage_unit_price=overage_unit_price,
        require_complete=False,
    )
    before = _policy_event_details(locked)
    locked.monthly_fee = monthly_fee
    locked.included_quota = included_quota
    locked.trial_days = trial_days
    locked.billing_tenant = billing_tenant
    locked.overage_unit_price = overage_unit_price
    locked.plan = _normalize_plan(changes.get("plan", locked.plan))
    locked.fixed_fee_product = fixed_fee_product
    locked.overage_product = overage_product
    locked.save(update_fields=[
        "monthly_fee", "included_quota", "trial_days", "billing_tenant", "overage_unit_price",
        "plan", "fixed_fee_product", "overage_product", "updated_at",
    ])
    _log_subscription_policy_event(
        locked, action=ServiceSubscriptionPolicyEvent.Action.UPDATED, actor=actor,
        correlation_id=correlation_id,
        details={"before": before, "after": _policy_event_details(locked)},
    )
    logger.info(
        "platform.subscription_policy_draft_updated policy=%s version=%s fields=%s actor=%s",
        locked.pk,
        locked.version,
        ",".join(sorted(changes)),
        getattr(actor, "pk", None),
    )
    return locked


def preview_subscription_policy(*, policy) -> dict:
    """يعيد أثر المسودة: النسخة النشطة الحالية، فروق الحقول، وتصريحاً بعدم مس القائم.

    لا يغيّر حالة السياسة ولا أي اشتراك — قراءة صرفة.
    """
    draft = ServiceSubscriptionPolicy.objects.select_related("billing_tenant").get(
        pk=getattr(policy, "pk", policy)
    )
    # تُقارن المسودة بالنسخة السارية لنطاقها (الخاصة بخطتها وإلا العامة).
    active = get_active_subscription_policy(plan=draft.plan)
    compared_fields = (
        "plan", "billing_tenant_id", "monthly_fee", "included_quota", "trial_days", "overage_unit_price",
        "fixed_fee_product_id", "overage_product_id",
    )
    diff = {}
    for field in compared_fields:
        draft_value = getattr(draft, field)
        active_value = getattr(active, field) if active else None
        if draft_value != active_value:
            money = field in {"monthly_fee", "overage_unit_price"}
            diff[field] = {
                "active": str(active_value) if money and active_value is not None else active_value,
                "draft": str(draft_value) if money and draft_value is not None else draft_value,
            }
    return {
        "draft": draft,
        "active": active,
        "diff": diff,
        "note": "معاينة فقط: لا يتغيّر أي اشتراك قائم؛ الأثر يسري على التفعيلات الجديدة من تاريخ سريان النسخة.",
    }


@transaction.atomic
def activate_subscription_policy(
    *, policy, actor=None, change_reason: str = "", correlation_id: str = "", effective_from=None,
):
    """يفعّل مسودة بسبب إلزامي وتاريخ سريان (الآن افتراضياً، أو لاحقاً فتصير «مجدولة»).

    منع التداخل لكل نطاق (`plan`) تحت قفل صريح على كل صفوف السياسة — لا بقيد
    شرطي تتجاهله MySQL: نسخة النطاق السارية أو المجدولة تُغلق نافذتها عند تاريخ
    سريان الجديدة، وتُرفض الجديدة إن سبق تاريخُها نسخةً مجدولة لنفس النطاق.
    النسخ التي انقضت نافذتها تُعلَّم `retired` هنا، و`effective_state` يعكس
    الحقيقة بين تفعيلين. التفعيل يلزمه صنفا الفوترة الصالحان.
    """
    change_reason = str(change_reason or "").strip()
    if not change_reason:
        raise SubscriptionManagementError("change_reason_required", "سبب التفعيل مطلوب.")
    locked_policies = list(ServiceSubscriptionPolicy.objects.select_for_update().order_by("pk"))
    locked = next((row for row in locked_policies if row.pk == getattr(policy, "pk", policy)), None)
    if locked is None:
        raise SubscriptionManagementError("subscription_policy_not_found", "سياسة الاشتراك غير موجودة.")
    if locked.status != ServiceSubscriptionPolicy.Status.DRAFT:
        raise SubscriptionManagementConflict("subscription_policy_not_draft", "لا يمكن تفعيل هذه السياسة مرة أخرى.")

    now = timezone.now()
    starts_at = effective_from or now
    if timezone.is_naive(starts_at):
        starts_at = timezone.make_aware(starts_at)
    # هامش دقيقة لفرق الساعة بين المتصفح والخادم؛ ما قبله ماضٍ مرفوض.
    if starts_at < now - datetime.timedelta(minutes=1):
        raise SubscriptionManagementError("effective_from_in_past", "تاريخ السريان لا يكون في الماضي.")
    starts_at = max(starts_at, now)

    _validate_policy_billing_products(
        billing_tenant_id=locked.billing_tenant_id,
        fixed_fee_product=locked.fixed_fee_product,
        overage_product=locked.overage_product,
        overage_unit_price=locked.overage_unit_price,
        require_complete=True,
    )

    same_scope = [
        row for row in locked_policies
        if row.pk != locked.pk and row.status == ServiceSubscriptionPolicy.Status.ACTIVE and row.plan == locked.plan
    ]
    later = [row for row in same_scope if row.effective_from and row.effective_from >= starts_at]
    if later:
        raise SubscriptionManagementConflict(
            "subscription_policy_overlap",
            f"النسخة v{later[0].version} لنفس النطاق تسري من تاريخ لاحق أو مساوٍ؛ اختر تاريخ سريان بعده.",
        )
    superseded = []
    for previous in same_scope:
        if previous.effective_to is None or previous.effective_to > starts_at:
            previous.effective_to = starts_at
            previous.save(update_fields=["effective_to", "updated_at"])
            superseded.append(previous.pk)

    locked.status = ServiceSubscriptionPolicy.Status.ACTIVE
    locked.effective_from = starts_at
    locked.effective_to = None
    locked.activated_at = now
    locked.activated_by = actor if getattr(actor, "pk", None) else None
    locked.activation_reason = change_reason
    locked.save(update_fields=[
        "status", "effective_from", "effective_to",
        "activated_at", "activated_by", "activation_reason", "updated_at",
    ])
    _log_subscription_policy_event(
        locked, action=ServiceSubscriptionPolicyEvent.Action.ACTIVATED, actor=actor,
        correlation_id=correlation_id,
        details={
            "reason": change_reason,
            "effective_from": starts_at.isoformat(),
            "superseded_policy_ids": superseded,
            "after": _policy_event_details(locked),
        },
    )

    for row in locked_policies:
        if (
            row.pk != locked.pk
            and row.status == ServiceSubscriptionPolicy.Status.ACTIVE
            and row.effective_to is not None
            and row.effective_to <= now
        ):
            row.status = ServiceSubscriptionPolicy.Status.RETIRED
            row.save(update_fields=["status", "updated_at"])
            _log_subscription_policy_event(
                row, action=ServiceSubscriptionPolicyEvent.Action.RETIRED, actor=actor,
                correlation_id=correlation_id,
                details={"reason": change_reason, "effective_to": row.effective_to.isoformat()},
            )
    logger.info(
        "platform.subscription_policy_activated policy=%s version=%s plan=%s effective_from=%s actor=%s",
        locked.pk,
        locked.version,
        locked.plan,
        starts_at.isoformat(),
        getattr(actor, "pk", None),
    )
    return locked


def validate_billing_customer_for_subscription(*, customer, tenant_id: int | None, billing_tenant_id: int | None):
    """يحصر عميل الفوترة في شركة المنصة الملتقطة للسياسة."""
    if customer is None:
        return None
    if billing_tenant_id is None:
        raise BillingConfigurationError(
            "platform_billing_tenant_unconfigured",
            "لم تُضبط شركة فوترة المنصة في سياسة الاشتراك الفعالة.",
            status_code=400,
        )
    if getattr(customer, "tenant_id", None) == tenant_id:
        raise BillingConfigurationError(
            "billing_customer_same_tenant",
            "عميل الفوترة يجب أن يتبع شركة المنصة المفوترة المنفصلة عن الشركة المشتركة.",
            status_code=400,
        )
    if getattr(customer, "tenant_id", None) != billing_tenant_id:
        raise BillingConfigurationError(
            "billing_customer_wrong_platform_tenant",
            "عميل الفوترة لا يتبع شركة فوترة المنصة المحددة في سياسة الاشتراك.",
            status_code=400,
        )
    return customer


def search_platform_billing_customers(*, query: str = "", subscription=None, plan: str = "", limit: int = 20):
    """يبحث عن عملاء الفوترة داخل شركة الفوترة التي سيتحقّق منها الحفظ نفسه.

    لا معامل شركة من الطالب — الشركة مشتقة خادمياً: `billing_tenant` الملتقط على
    الاشتراك إن مُرِّر (تعديل عميله أو تحويل تجربته)، وإلا — أو لصفٍّ قديم بلا لقطة —
    شركة فوترة **نسخة السياسة السارية لنفس نطاق الخطة**. و`plan` هنا ليس زينة: الحفظ
    يتحقّق بسياسة الخطة المطلوبة، فبحثٌ بلا خطة كان يعرض عملاء شركةٍ أخرى ثم يرفضهم
    الحفظُ بـ`billing_customer_wrong_platform_tenant`. وخطةُ الاشتراك المُمرَّر تُستعمل
    حين لا لقطة عليه. بلا شركة فوترة معروفة تعود قائمة فارغة بدل تخمين شركة.
    """
    from partners.models import Partner

    billing_tenant_id = None
    plan = str(plan or "")
    if subscription is not None:
        subscription_id = getattr(subscription, "pk", subscription)
        snapshot = ServiceSubscription.objects.filter(pk=subscription_id).values("billing_tenant_id", "plan").first()
        if snapshot:
            billing_tenant_id = snapshot["billing_tenant_id"]
            plan = plan or snapshot["plan"] or ""
    if billing_tenant_id is None:
        active_policy = get_active_subscription_policy(plan=plan)
        billing_tenant_id = active_policy.billing_tenant_id if active_policy else None
    if billing_tenant_id is None:
        return Partner.objects.none()
    qs = Partner.objects.filter(tenant_id=billing_tenant_id, partner_type="Customer")
    query = str(query or "").strip()
    if query:
        qs = qs.filter(Q(name__icontains=query) | Q(phone__icontains=query) | Q(email__icontains=query))
    return qs.order_by("name")[:limit]
