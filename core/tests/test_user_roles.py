"""دور المستخدم من مرآة المستندات — سلوك `django_user_app_role`.

المرآة مصدرٌ أخير بعد superuser وعضوية الشركة، وغيابها يبقي `employee`.
"""
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import DatabaseError, connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from bridge.models import FirestoreMirrorDoc
from core.user_roles import django_user_app_role
from tenants.models import Tenant, UserCompanyMembership


class MirrorRoleTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="role-user", password="x")
        # مستخدمٌ فعّال ثانٍ: وإلا صار «المستخدم الفعّال الوحيد» مديراً وأخفى النتيجة.
        User.objects.create_user(username="other-active", password="x")

    def _mirror_doc(self, data, user=None):
        return FirestoreMirrorDoc.objects.create(
            path=f"users/{(user or self.user).pk}", data=data,
        )

    def test_mirror_role_is_trimmed_and_lowercased(self):
        self._mirror_doc({"role": "  MANAGER  "})

        with patch("core.tenant_utils.get_tenant", return_value=None):
            self.assertEqual(django_user_app_role(self.user), "manager")

    def test_without_a_document_the_role_stays_employee(self):
        with patch("core.tenant_utils.get_tenant", return_value=None):
            self.assertEqual(django_user_app_role(self.user), "employee")

    def test_a_document_without_a_role_keeps_employee(self):
        self._mirror_doc({"name": "بلا دور"})

        with patch("core.tenant_utils.get_tenant", return_value=None):
            self.assertEqual(django_user_app_role(self.user), "employee")

    def test_a_document_whose_data_is_not_a_dict_keeps_employee(self):
        self._mirror_doc(["not", "a", "dict"])

        with patch("core.tenant_utils.get_tenant", return_value=None):
            self.assertEqual(django_user_app_role(self.user), "employee")

    def test_company_membership_beats_the_mirror(self):
        tenant = Tenant.objects.create(CompanyName="شركة الدور")
        UserCompanyMembership.objects.create(
            user=self.user, tenant=tenant, role="staff",
        )
        self._mirror_doc({"role": "manager"})

        with patch("core.tenant_utils.get_tenant", return_value=tenant):
            self.assertEqual(django_user_app_role(self.user), "staff")

    def test_superuser_beats_membership_and_mirror(self):
        tenant = Tenant.objects.create(CompanyName="شركة السوبر")
        UserCompanyMembership.objects.create(
            user=self.user, tenant=tenant, role="staff",
        )
        self._mirror_doc({"role": "employee"})
        self.user.is_superuser = True
        self.user.save(update_fields=["is_superuser"])

        with patch("core.tenant_utils.get_tenant", return_value=tenant):
            self.assertEqual(django_user_app_role(self.user), "manager")

    def test_mirror_lookup_adds_no_query(self):
        self._mirror_doc({"role": "staff"})

        with patch("core.tenant_utils.get_tenant", return_value=None):
            with CaptureQueriesContext(connection) as captured:
                self.assertEqual(django_user_app_role(self.user), "staff")

        # وثيقة المرآة + عدّ المستخدمين الفعّالين: لا استعلام ثالث.
        self.assertEqual(len(captured), 2)

    def test_database_errors_from_the_mirror_propagate(self):
        with patch(
            "bridge.models.FirestoreMirrorDoc.objects.filter",
            side_effect=DatabaseError("mirror database is down"),
        ), patch("core.tenant_utils.get_tenant", return_value=None):
            with self.assertRaisesMessage(DatabaseError, "mirror database is down"):
                django_user_app_role(self.user)
