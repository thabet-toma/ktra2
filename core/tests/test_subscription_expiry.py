"""T-TRIAL — الخطة التجريبية وتاريخ انتهاء الاشتراك.

ثلاث حقائق تُحرَس هنا:

1. الخطة التجريبية تعطي حدود Pro — لا حدود الأساسية (الخطة المجهولة كانت
   تُعامَل كالأساسية بصمت، فلولا هذا الاختبار لَمرّت «تجريبية» بحدّ 200 فاتورة).
2. التاريخ **شامل**: يوم الانتهاء يومُ عملٍ كامل، والقراءة-فقط تبدأ في اليوم
   التالي له. حدٌّ واحد يفصل بين «يعمل» و«ممنوع»، فيُختبر من طرفيه.
3. انتهاء الاشتراك يمنع **الكتابة وحدها**: القراءة والطباعة والتصدير تبقى،
   والسوبر أدمن لا يُمنع (وإلا لَما استطاع تجديد الاشتراك الذي انتهى).
"""
from datetime import timedelta

from django.contrib.auth.models import User
from django.test import RequestFactory
from django.utils import timezone
from rest_framework.test import APITestCase

from accountant_portal.models import AccountantEngagement, AccountantProfile
from accountant_portal.services import (
    accept_company_invitation, create_company_invitation, suspend_engagement,
)
from core.models import ActivityLog, TenantModule
from core.modules import invalidate_module_cache
from core.permissions import TenantRolePermission
from core.plans import (
    PLAN_DEFAULTS, TRIAL_PERIOD_DAYS, limit_value, subscription_expiry,
    trial_end_date,
)
from tenants.models import Tenant, UserCompanyMembership


class TrialPlanLimitsTest(APITestCase):
    """الخطة التجريبية خطةٌ معروفة بحدود Pro، لا مجهولةٌ تسقط على الأساسية."""

    def test_trial_is_a_known_plan_with_pro_limits(self):
        self.assertEqual(PLAN_DEFAULTS["Trial"], PLAN_DEFAULTS["Pro"])
        tenant = Tenant.objects.create(
            CompanyName="شركة مجرِّبة", SubscriptionPlan="Trial", Status="Trial")
        self.assertEqual(limit_value(tenant, "sales.invoices"),
                         PLAN_DEFAULTS["Pro"]["sales.invoices"])
        self.assertNotEqual(limit_value(tenant, "sales.invoices"),
                            PLAN_DEFAULTS["Basic"]["sales.invoices"])

    def test_trial_end_date_is_the_configured_period_ahead(self):
        self.assertEqual(
            trial_end_date(), timezone.localdate() + timedelta(days=TRIAL_PERIOD_DAYS))


class NewCompanyStartsOnTrialTest(APITestCase):
    """الشركة الجديدة تبدأ تجريبية بمدّتها — لا `Enterprise` بلا حدود ولا انتهاء.

    كانت `create_company` تُنشئ كل شركة `Enterprise/Active`، فلا تبدأ التجربة
    لأحد إلا بتدخّل يدوي من السوبر أدمن — أي أن وجود الخطة التجريبية نفسه كان
    بلا أثر على مسار التسجيل.
    """

    def test_a_company_created_from_the_app_is_a_running_trial(self):
        from tenants.services import create_company

        creator = User.objects.create_user(username="fresh-owner", password="x")
        tenant = create_company("شركة جديدة", creator)

        self.assertEqual(tenant.SubscriptionPlan, "Trial")
        self.assertEqual(tenant.subscription_ends_at, trial_end_date())
        state = subscription_expiry(tenant)
        self.assertFalse(state["expired"])
        self.assertEqual(state["days_left"], TRIAL_PERIOD_DAYS)
        # وحدودها حدود Pro لا الأساسية — التجربة تُظهر المنتج بكامل قوّته.
        self.assertEqual(limit_value(tenant, "sales.invoices"),
                         PLAN_DEFAULTS["Pro"]["sales.invoices"])


class SubscriptionExpiryBoundaryTest(APITestCase):
    """طرفا الحدّ: يوم الانتهاء يعمل، وتاليه لا."""

    def _tenant(self, ends_at):
        return Tenant.objects.create(
            CompanyName="شركة", SubscriptionPlan="Trial", Status="Trial",
            subscription_ends_at=ends_at,
        )

    def test_no_date_means_no_expiry(self):
        state = subscription_expiry(self._tenant(None))
        self.assertEqual(
            (state["expired"], state["days_left"], state["expiring_soon"]),
            (False, None, False),
        )

    def test_last_day_is_still_a_working_day(self):
        state = subscription_expiry(self._tenant(timezone.localdate()))
        self.assertFalse(state["expired"])
        self.assertEqual(state["days_left"], 0)
        self.assertTrue(state["expiring_soon"])

    def test_day_after_the_end_date_is_expired(self):
        state = subscription_expiry(
            self._tenant(timezone.localdate() - timedelta(days=1)))
        self.assertTrue(state["expired"])
        self.assertEqual(state["days_left"], -1)

    def test_warning_window_is_the_last_seven_days_only(self):
        self.assertTrue(subscription_expiry(
            self._tenant(timezone.localdate() + timedelta(days=7)))["expiring_soon"])
        self.assertFalse(subscription_expiry(
            self._tenant(timezone.localdate() + timedelta(days=8)))["expiring_soon"])

    def test_tenant_id_alone_resolves_the_same_state(self):
        tenant = self._tenant(timezone.localdate() - timedelta(days=3))
        self.assertTrue(subscription_expiry(tenant.pk)["expired"])


class ExpiredSubscriptionWriteGuardTest(APITestCase):
    """انتهاء الاشتراك = قراءة فقط، بحارسٍ واحد يمرّ عليه كل طلب DRF."""

    @classmethod
    def setUpTestData(cls):
        cls.member = User.objects.create_user(username="trial-member", password="x")
        cls.root = User.objects.create_superuser(
            username="trial-root", email="trial-root@example.com", password="x")
        cls.expired = Tenant.objects.create(
            CompanyName="شركة انتهت تجربتها", SubscriptionPlan="Trial",
            Status="Trial", subscription_ends_at=timezone.localdate() - timedelta(days=1),
        )
        cls.running = Tenant.objects.create(
            CompanyName="شركة تجربتها سارية", SubscriptionPlan="Trial",
            Status="Trial", subscription_ends_at=timezone.localdate(),
        )
        for tenant in (cls.expired, cls.running):
            UserCompanyMembership.objects.create(
                user=cls.member, tenant=tenant, role="manager")

    def _allows(self, user, tenant, method="post"):
        request = getattr(RequestFactory(), method)(
            "/api/partners/", HTTP_X_TENANT_ID=str(tenant.pk))
        request.user = user
        return TenantRolePermission().has_permission(request, None)

    def test_write_is_blocked_after_the_end_date(self):
        self.assertFalse(self._allows(self.member, self.expired))

    def test_read_still_passes_after_the_end_date(self):
        self.assertTrue(self._allows(self.member, self.expired, method="get"))

    def test_last_day_still_allows_writing(self):
        self.assertTrue(self._allows(self.member, self.running))

    def test_super_admin_is_not_locked_out_of_an_expired_company(self):
        self.assertTrue(self._allows(self.root, self.expired))

    def test_api_write_returns_403_with_the_renewal_message(self):
        self.client.force_authenticate(user=self.member)
        response = self.client.post(
            "/api/partners/", {"name": "عميل", "partner_type": "Customer"},
            format="json", HTTP_X_TENANT_ID=str(self.expired.pk),
        )
        self.assertEqual(response.status_code, 403, response.content)
        self.assertIn("انتهى اشتراك الشركة", str(response.json()))

    def test_api_write_passes_in_a_company_whose_subscription_runs(self):
        self.client.force_authenticate(user=self.member)
        response = self.client.post(
            "/api/partners/", {"name": "عميل", "partner_type": "Customer"},
            format="json", HTTP_X_TENANT_ID=str(self.running.pk),
        )
        self.assertEqual(response.status_code, 201, response.content)


class ManagedBookSubscriptionExpiryTest(APITestCase):
    """الدفتر المُدار ينتهي بتاريخ مكتبه، ورسالة المنع تقول تاريخ المكتب لا تاريخ الدفتر."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="managed-book-member", password="x")
        cls.office = Tenant.objects.create(
            CompanyName="مكتب منتهي", SubscriptionPlan="Basic", Status="Active",
            subscription_ends_at=timezone.localdate() - timedelta(days=1),
        )
        cls.book_without_date = Tenant.objects.create(
            CompanyName="دفتر بلا تاريخ", SubscriptionPlan="Trial", Status="Trial",
            subscription_ends_at=None, managed_by=cls.office,
        )
        cls.book_with_future_date = Tenant.objects.create(
            CompanyName="دفتر بتاريخ مستقبلي", SubscriptionPlan="Trial", Status="Trial",
            subscription_ends_at=timezone.localdate() + timedelta(days=30),
            managed_by=cls.office,
        )
        for book in (cls.book_without_date, cls.book_with_future_date):
            UserCompanyMembership.objects.create(user=cls.user, tenant=book, role="manager")

    def _post_partner(self, book):
        self.client.force_authenticate(user=self.user)
        return self.client.post(
            "/api/partners/", {"name": "عميل", "partner_type": "Customer"},
            format="json", HTTP_X_TENANT_ID=str(book.pk),
        )

    def test_book_without_date_uses_the_office_end_date_in_the_403_message(self):
        response = self._post_partner(self.book_without_date)
        self.assertEqual(response.status_code, 403, response.content)
        body = response.content.decode("utf-8")
        self.assertIn(
            f"انتهى اشتراك الشركة بتاريخ {self.office.subscription_ends_at:%Y-%m-%d}",
            body,
        )

    def test_book_with_future_date_still_reports_the_office_end_date(self):
        response = self._post_partner(self.book_with_future_date)
        self.assertEqual(response.status_code, 403, response.content)
        body = response.content.decode("utf-8")
        self.assertIn(
            f"انتهى اشتراك الشركة بتاريخ {self.office.subscription_ends_at:%Y-%m-%d}",
            body,
        )
        self.assertNotIn(
            f"{self.book_with_future_date.subscription_ends_at:%Y-%m-%d}", body,
        )

    def test_blocked_write_log_records_the_office_end_date_not_none(self):
        with self.assertLogs("core.permissions", level="INFO") as captured:
            response = self._post_partner(self.book_without_date)
        self.assertEqual(response.status_code, 403, response.content)
        output = "\n".join(captured.output)
        self.assertIn(
            f"ends_at={self.office.subscription_ends_at:%Y-%m-%d}", output)
        self.assertNotIn("ends_at=None", output)


class CompanyTargetExpiryGuardTest(APITestCase):
    """الشركة المنتهية تُستهدف من `companies/{pk}/` بترويسة شركةٍ عاملة أخرى."""

    @classmethod
    def setUpTestData(cls):
        cls.manager = User.objects.create_user(
            username="expiry-target-manager", password="x")
        cls.member_user = User.objects.create_user(
            username="expiry-target-member", password="x")
        cls.newcomer = User.objects.create_user(
            username="expiry-target-newcomer", password="x")
        cls.active = Tenant.objects.create(
            CompanyName="شركة الترويسة العاملة", SubscriptionPlan="Pro", Status="Active")
        cls.expired = Tenant.objects.create(
            CompanyName="شركة الهدف المنتهية", SubscriptionPlan="Pro", Status="Active",
            subscription_ends_at=timezone.localdate() - timedelta(days=1))
        UserCompanyMembership.objects.create(
            user=cls.manager, tenant=cls.active, role="manager")
        UserCompanyMembership.objects.create(
            user=cls.manager, tenant=cls.expired, role="manager")
        cls.target_membership = UserCompanyMembership.objects.create(
            user=cls.member_user, tenant=cls.expired, role="staff")

    def _headers(self):
        return {"HTTP_X_TENANT_ID": str(self.active.pk)}

    def _company_url(self, suffix=""):
        return f"/api/tenants/companies/{self.expired.pk}/{suffix}"

    def test_expired_company_patch_is_blocked_with_the_expiry_message(self):
        self.client.force_authenticate(self.manager)
        response = self.client.patch(
            self._company_url(), {"CompanyName": "اسم لن يُكتب"},
            format="json", **self._headers())
        self.assertEqual(response.status_code, 403, response.content)
        self.assertIn("انتهى اشتراك الشركة", response.content.decode("utf-8"))
        self.expired.refresh_from_db()
        self.assertEqual(self.expired.CompanyName, "شركة الهدف المنتهية")

    def test_expired_company_member_add_is_blocked_and_writes_nothing(self):
        self.client.force_authenticate(self.manager)
        before = UserCompanyMembership.objects.filter(tenant=self.expired).count()
        response = self.client.post(
            self._company_url("members/"),
            {"username_or_email": self.newcomer.username, "role": "staff"},
            format="json", **self._headers())
        self.assertEqual(response.status_code, 403, response.content)
        self.assertIn("انتهى اشتراك الشركة", response.content.decode("utf-8"))
        self.assertEqual(
            UserCompanyMembership.objects.filter(tenant=self.expired).count(), before)
        self.assertFalse(UserCompanyMembership.objects.filter(
            user=self.newcomer, tenant=self.expired).exists())

    def test_expired_company_change_role_is_blocked_and_writes_nothing(self):
        self.client.force_authenticate(self.manager)
        response = self.client.post(
            self._company_url("members/change-role/"),
            {"membership_id": self.target_membership.pk, "role": "accountant"},
            format="json", **self._headers())
        self.assertEqual(response.status_code, 403, response.content)
        self.assertIn("انتهى اشتراك الشركة", response.content.decode("utf-8"))
        self.target_membership.refresh_from_db()
        self.assertEqual(self.target_membership.role, "staff")

    def test_expired_company_store_slug_is_blocked_and_writes_nothing(self):
        self.client.force_authenticate(self.manager)
        response = self.client.post(
            self._company_url("set-store-slug/"), {"store_slug": "expired-target-shop"},
            format="json", **self._headers())
        self.assertEqual(response.status_code, 403, response.content)
        self.assertIn("انتهى اشتراك الشركة", response.content.decode("utf-8"))
        self.expired.refresh_from_db()
        self.assertIsNone(self.expired.store_slug)

    def test_expired_company_reads_still_pass(self):
        self.client.force_authenticate(self.manager)
        detail = self.client.get(self._company_url(), **self._headers())
        members = self.client.get(self._company_url("members/"), **self._headers())
        self.assertEqual(detail.status_code, 200, detail.content)
        self.assertEqual(members.status_code, 200, members.content)

    def test_expired_company_patch_is_blocked_without_a_tenant_header(self):
        self.client.force_authenticate(self.manager)
        response = self.client.patch(
            self._company_url(), {"CompanyName": "اسم لن يُكتب"}, format="json")
        self.assertEqual(response.status_code, 403, response.content)
        self.assertIn("انتهى اشتراك الشركة", response.content.decode("utf-8"))
        self.expired.refresh_from_db()
        self.assertEqual(self.expired.CompanyName, "شركة الهدف المنتهية")


class AccountantPortalExpiryTest(APITestCase):
    """البوابة تستبدل `permission_classes` فلا يمرّ بها الحارس العام — تُفحص وحدها.

    بلا هذا الاختبار يبقى للكتابة بابٌ خلفي: كل مسار في `/api/accountant/` داخل
    شركةٍ ينبني على `TenantScopedView` الذي يعلن `[IsAuthenticated]` وحدها.
    """

    def setUp(self):
        self.manager = User.objects.create_user("trial-portal-manager")
        self.accountant = User.objects.create_user(
            "trial-portal-accountant", email="trial-portal@example.com")
        self.tenant = Tenant.objects.create(
            CompanyName="شركة بوابة منتهية", SubscriptionPlan="Trial", Status="Trial",
            subscription_ends_at=timezone.localdate() - timedelta(days=1),
        )
        TenantModule.objects.create(
            tenant=self.tenant, module_key="accountant_portal", enabled=True)
        invalidate_module_cache(self.tenant.pk)
        UserCompanyMembership.objects.create(
            user=self.manager, tenant=self.tenant, role="manager")
        AccountantProfile.objects.create(
            user=self.accountant, professional_type="accountant",
            tax_registration_number="TAX-TRIAL-1", business_address="رام الله",
            email_verified_at=timezone.now(),
        )
        _engagement, token = create_company_invitation(
            tenant=self.tenant, manager=self.manager, accountant=self.accountant,
            scope=["review.query.create"],
        )
        self.engagement = accept_company_invitation(
            accountant=self.accountant, token=token)
        self.headers = {"HTTP_X_TENANT_ID": str(self.tenant.pk)}

    def _second_accountant(self, username, tax_number):
        user = User.objects.create_user(username, email=f"{username}@example.com")
        AccountantProfile.objects.create(
            user=user, professional_type="accountant",
            tax_registration_number=tax_number, business_address="رام الله",
            email_verified_at=timezone.now(),
        )
        return user

    def _snapshot(self, engagement):
        engagement.refresh_from_db()
        membership = UserCompanyMembership.objects.filter(
            user=engagement.accountant, tenant=self.tenant,
        ).first()
        permissions = (
            list(membership.permission_overrides.order_by("permission_key")
                 .values_list("permission_key", "allowed"))
            if membership is not None else None
        )
        return (
            engagement.status,
            engagement.approved_by_id,
            engagement.approved_at,
            engagement.suspended_at,
            engagement.revoked_at,
            engagement.revoked_by_id,
            engagement.approved_scope_snapshot,
            membership.role if membership is not None else None,
            permissions,
        )

    def _assert_blocked(self, response, engagement, before):
        self.assertEqual(response.status_code, 403, response.content)
        self.assertIn("انتهى اشتراك الشركة", response.content.decode("utf-8"))
        self.assertEqual(self._snapshot(engagement), before)

    def test_portal_write_is_blocked_after_the_end_date(self):
        self.client.force_authenticate(self.accountant)
        response = self.client.post(
            "/api/accountant/review/queries/",
            {"title": "استفسار", "body": "نص", "severity": "info",
             "entity_type": "sales_invoice", "entity_id": 1},
            format="json", **self.headers,
        )
        self.assertEqual(response.status_code, 403, response.content)
        self.assertIn("انتهى اشتراك الشركة", str(response.content, "utf-8"))

    def test_portal_read_still_works_after_the_end_date(self):
        self.client.force_authenticate(self.accountant)
        response = self.client.get("/api/accountant/review/queries/", **self.headers)
        self.assertEqual(response.status_code, 200, response.content)

    def test_company_invite_is_blocked_after_the_end_date(self):
        invitee = self._second_accountant("trial-portal-invitee", "TAX-TRIAL-INV")
        before_count = AccountantEngagement.objects.filter(tenant=self.tenant).count()
        before = self._snapshot(self.engagement)
        self.client.force_authenticate(self.manager)
        response = self.client.post(
            "/api/accountant/company/engagements/invite/",
            {"email": invitee.email, "scope": ["sales.invoice.view"]},
            format="json", **self.headers,
        )
        self.assertEqual(response.status_code, 403, response.content)
        self.assertIn("انتهى اشتراك الشركة", response.content.decode("utf-8"))
        self.assertEqual(
            AccountantEngagement.objects.filter(tenant=self.tenant).count(),
            before_count,
        )
        self.assertFalse(AccountantEngagement.objects.filter(
            accountant=invitee, tenant=self.tenant).exists())
        self.assertEqual(self._snapshot(self.engagement), before)

    def test_company_scope_change_is_blocked_after_the_end_date(self):
        self.manager.set_password("Expiry-Pass-77")
        self.manager.save(update_fields=["password"])
        before = self._snapshot(self.engagement)
        self.client.force_authenticate(self.manager)
        response = self.client.patch(
            f"/api/accountant/company/engagements/{self.engagement.pk}/scope/",
            {"scope": ["sales.invoice.view"], "reauth_password": "Expiry-Pass-77"},
            format="json", **self.headers,
        )
        self._assert_blocked(response, self.engagement, before)

    def test_company_suspend_is_blocked_after_the_end_date(self):
        before = self._snapshot(self.engagement)
        self.client.force_authenticate(self.manager)
        response = self.client.post(
            f"/api/accountant/company/engagements/{self.engagement.pk}/suspend/",
            {"reason": "مراجعة"}, format="json", **self.headers,
        )
        self._assert_blocked(response, self.engagement, before)

    def test_company_revoke_is_blocked_after_the_end_date(self):
        before = self._snapshot(self.engagement)
        self.client.force_authenticate(self.manager)
        response = self.client.post(
            f"/api/accountant/company/engagements/{self.engagement.pk}/revoke/",
            {"reason": "إنهاء"}, format="json", **self.headers,
        )
        self._assert_blocked(response, self.engagement, before)

    def test_company_approve_is_blocked_after_the_end_date(self):
        pending_accountant = self._second_accountant(
            "trial-portal-pending-a", "TAX-TRIAL-PA")
        pending = AccountantEngagement.objects.create(
            accountant=pending_accountant, tenant=self.tenant,
            initiated_by="accountant", requested_by=pending_accountant,
        )
        before = self._snapshot(pending)
        self.client.force_authenticate(self.manager)
        response = self.client.post(
            f"/api/accountant/company/engagements/{pending.pk}/approve/",
            {"scope": ["sales.invoice.view"]}, format="json", **self.headers,
        )
        self._assert_blocked(response, pending, before)

    def test_company_decline_is_blocked_after_the_end_date(self):
        pending_accountant = self._second_accountant(
            "trial-portal-pending-d", "TAX-TRIAL-PD")
        pending = AccountantEngagement.objects.create(
            accountant=pending_accountant, tenant=self.tenant,
            initiated_by="accountant", requested_by=pending_accountant,
        )
        before = self._snapshot(pending)
        self.client.force_authenticate(self.manager)
        response = self.client.post(
            f"/api/accountant/company/engagements/{pending.pk}/decline/",
            {"reason": "غير مناسب"}, format="json", **self.headers,
        )
        self._assert_blocked(response, pending, before)

    def test_company_resume_is_blocked_after_the_end_date(self):
        suspend_engagement(
            engagement=self.engagement, actor=self.manager, reason="تعليق")
        before = self._snapshot(self.engagement)
        self.client.force_authenticate(self.manager)
        response = self.client.post(
            f"/api/accountant/company/engagements/{self.engagement.pk}/resume/",
            format="json", **self.headers,
        )
        self._assert_blocked(response, self.engagement, before)

    def test_company_engagement_reads_still_work_after_the_end_date(self):
        self.client.force_authenticate(self.manager)
        listed = self.client.get(
            "/api/accountant/company/engagements/", **self.headers)
        catalog = self.client.get(
            "/api/accountant/company/engagements/scope-catalog/", **self.headers)
        self.assertEqual(listed.status_code, 200, listed.content)
        self.assertEqual(catalog.status_code, 200, catalog.content)

    def test_accountant_can_still_resign_from_an_expired_company(self):
        self.client.force_authenticate(self.accountant)
        response = self.client.post(
            f"/api/accountant/engagements/{self.engagement.pk}/resign/",
            {"reason": "إنهاء التعاقد"}, format="json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.engagement.refresh_from_db()
        self.assertEqual(self.engagement.status, "revoked")


class PlatformSubscriptionDateTest(APITestCase):
    """ضبط التاريخ من لوحة المنصة — بمن فيهم من نسي أن يكتبه."""

    @classmethod
    def setUpTestData(cls):
        cls.root = User.objects.create_superuser(
            username="plan-root", email="plan-root@example.com", password="x")
        cls.tenant = Tenant.objects.create(
            CompanyName="شركة اللوحة", SubscriptionPlan="Basic", Status="Active")

    def setUp(self):
        self.client.force_authenticate(user=self.root)
        self.url = f"/api/platform/companies/{self.tenant.pk}/"

    def test_switching_to_trial_without_a_date_fills_the_default_period(self):
        response = self.client.patch(self.url, {"plan": "Trial"}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.tenant.refresh_from_db()
        self.assertEqual(self.tenant.subscription_ends_at, trial_end_date())
        self.assertEqual(response.json()["subscription_days_left"], TRIAL_PERIOD_DAYS)

    def test_an_explicit_date_is_kept_as_sent(self):
        wanted = timezone.localdate() + timedelta(days=45)
        response = self.client.patch(
            self.url, {"plan": "Trial", "subscription_ends_at": wanted.isoformat()},
            format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.tenant.refresh_from_db()
        self.assertEqual(self.tenant.subscription_ends_at, wanted)

    def test_clearing_the_date_makes_the_subscription_permanent(self):
        self.tenant.subscription_ends_at = timezone.localdate()
        self.tenant.save(update_fields=["subscription_ends_at"])
        response = self.client.patch(
            self.url, {"subscription_ends_at": None}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.tenant.refresh_from_db()
        self.assertIsNone(self.tenant.subscription_ends_at)
        self.assertIsNone(response.json()["subscription_days_left"])

    def test_a_malformed_date_is_refused(self):
        response = self.client.patch(
            self.url, {"subscription_ends_at": "٢٠٢٦/٠٩/٠١"}, format="json")
        self.assertEqual(response.status_code, 400, response.content)
        self.tenant.refresh_from_db()
        self.assertIsNone(self.tenant.subscription_ends_at)

    def test_the_change_is_written_to_the_company_activity_log(self):
        wanted = timezone.localdate() + timedelta(days=30)
        self.client.patch(
            self.url, {"subscription_ends_at": wanted.isoformat()}, format="json")
        event = (
            ActivityLog.objects
            .filter(tenant=self.tenant, entity_type="tenant")
            .order_by("-id").first()
        )
        self.assertIsNotNone(event)
        self.assertEqual(event.metadata["event_code"], "SUBSCRIPTION_END_CHANGED")
        self.assertEqual(event.metadata["new"], wanted.isoformat())
