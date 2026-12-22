"""N0-T4 — Serializers for TenantSettings + TenantBook (Group Constants F11)."""
from rest_framework import serializers

from core.plans import subscription_expiry

from .models import Branch, BookHandoverRequest, Tenant, TenantBook, TenantSettings, UserCompanyMembership


class BranchSerializer(serializers.ModelSerializer):
    """task11 M4 — فرع تحت شركة أم."""

    class Meta:
        model = Branch
        fields = ["id", "name", "code", "is_main", "is_active", "created_at"]
        read_only_fields = ["id", "is_main", "created_at"]


class TenantSettingsSerializer(serializers.ModelSerializer):
    """ثوابت المجموعة — F11 page."""

    class Meta:
        model = TenantSettings
        fields = [
            "id",
            # بيانات الشركة
            "company_name_primary",
            "company_name_sub",
            "address",
            "po_box",
            "phone",
            "fax",
            "email",
            "logo_url",
            # أرقام رسمية
            "licensed_dealer_no",
            "income_tax_file_no",
            # ضرائب وافتراضيات
            "default_vat_rate",
            "default_source_discount_rate",
            "currency",
            # فترة مالية
            "fiscal_period_label",
            "fiscal_period_start",
            "fiscal_period_end",
            # دورة ملخص لوحة الأعمال
            "dashboard_month_start_day",
            # حسابات افتراضية
            "default_freight_credit_account",
            # خيارات
            "mixture_auto_fill_enabled",
            "barcode_action",
            # تفضيل المظهر (per-company)
            "font_scale",
            "font_family",
            # الجلسة (per-company)
            "idle_timeout_minutes",
            # الموارد البشرية (per-company)
            "hr_absence_requires_shift",
            # سندا المصروف/الإيراد: نصّ حرّ أم ربطٌ بحساب
            "voucher_account_entry_mode",
        ]


class TenantBookSerializer(serializers.ModelSerializer):
    """دفتر أرقام لكل نوع مستند."""

    document_type_label = serializers.CharField(
        source="get_document_type_display", read_only=True
    )

    class Meta:
        model = TenantBook
        fields = [
            "id",
            "document_type",
            "document_type_label",
            "book_number",
            "name",
            "last_used_number",
            "is_active",
        ]
        read_only_fields = ["id", "document_type_label"]


class TenantSerializer(serializers.ModelSerializer):
    # T-TRIAL: «كم بقي» و«هل انتهى» محسوبان في الخادم — الشريط داخل التطبيق
    # يعرض ما يقرّره الحارس نفسه (`core.plans.subscription_expiry`)، فلا يقع
    # يومُ فرقٍ بين ما يراه المستخدم وما يمنعه الخادم.
    subscription_days_left = serializers.SerializerMethodField()
    subscription_expired = serializers.SerializerMethodField()

    class Meta:
        model = Tenant
        fields = ["TenantID", "CompanyName", "SubscriptionPlan", "Status", "CreatedAt", "import_enabled", "is_example", "store_slug", "subscription_ends_at", "subscription_days_left", "subscription_expired", "template", "managed_by"]
        # ST-1: `store_slug` معروض للقراءة فقط عمداً. كتابته تمرّ من
        # `TenantViewSet.set_store_slug` وحدها لأنها تحمل تحقّق الشكل والكلمات
        # المحجوزة؛ لو كان قابلاً للكتابة هنا لصار PATCH عادي على الشركة باباً
        # خلفياً يضع أي قيمة (`api`, `ADMIN`, نصّاً فارغاً) بلا أي فحص.
        # الخطة والحالة وتاريخ الانتهاء قرار إداري للمنصة — كتابتها من لوحة السوبر
        # أدمن وحدها (`platform_company_detail`)؛ لو قُبلت هنا لَمدّد كلُّ مديرٍ
        # تجربتَه أو رقّى خطته بنفسه.
        # ISSUE #50/#64: `template` للقراءة فقط أيضاً — يُضبَط عند الإنشاء عبر
        # حقل `template` الصريح في جسد الإنشاء، وتبديله لاحقاً عبر
        # `TenantViewSet.set_template` وحدها (تحمل بذرةً وتحقّقاً لا يصحّان في
        # هذا المسلسل العام — نفس تعليل `store_slug` أعلاه).
        # ISSUE #52: `managed_by` للقراءة فقط — يُضبَط مرة واحدة عند الإنشاء
        # عبر `TenantViewSet.managed_books` (POST) لا هذا المسلسل.
        read_only_fields = ["SubscriptionPlan", "Status", "import_enabled", "is_example", "store_slug", "subscription_ends_at", "template", "managed_by"]

    def get_subscription_days_left(self, obj):
        return subscription_expiry(obj)["days_left"]

    def get_subscription_expired(self, obj):
        return subscription_expiry(obj)["expired"]


class BookHandoverRequestSerializer(serializers.ModelSerializer):
    """ISSUE #54 — طلب تسليم دفتر. كل الحقول للقراءة: الإنشاء والقبول من
    خدمات `tenants.services` وحدها (`create_handover_request`/`accept_handover_request`)."""

    book_name = serializers.CharField(source="book.CompanyName", read_only=True)
    office_name = serializers.CharField(source="office.CompanyName", read_only=True)
    invited_username = serializers.CharField(source="invited_user.username", read_only=True)

    class Meta:
        model = BookHandoverRequest
        fields = [
            "id", "book", "book_name", "office", "office_name",
            "invited_username", "status", "expires_at", "accepted_at", "created_at",
        ]
        read_only_fields = fields


class UserCompanyMembershipSerializer(serializers.ModelSerializer):
    tenant = TenantSerializer(read_only=True)

    class Meta:
        model = UserCompanyMembership
        fields = ["id", "tenant", "role", "is_default", "created_at", "can_access_import",
                  "ui_mode"]

