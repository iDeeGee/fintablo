from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from .models import Permission, Role, RolePermission, UserRole

User = get_user_model()


class AuthFlowTests(TestCase):
    def setUp(self):
        user = User.objects.create_user(username="login_user", password="testpass12345")
        role, _ = Role.objects.get_or_create(code="ANALYST", defaults={"name": "Аналитик"})
        perm, _ = Permission.objects.get_or_create(code="dashboard.view", defaults={"name": "Табло"})
        RolePermission.objects.get_or_create(role=role, permission=perm)
        UserRole.objects.create(user=user, role=role)
        self.user = user

    def test_login_me_logout(self):
        client = APIClient()
        response = client.post("/api/auth/login/", {"username": "login_user", "password": "testpass12345"}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(response.json()["totp_required"])
        me = client.get("/api/auth/me/")
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()["username"], "login_user")
        self.assertIn("ANALYST", me.json()["role_codes"])
        logout_response = client.post("/api/auth/logout/")
        self.assertEqual(logout_response.status_code, 200)
        self.assertEqual(client.get("/api/auth/me/").status_code, 403)

    def test_csrf_cookie_flow_for_spa(self):
        # Как реальный браузер: сначала GET csrf, затем POST с заголовком X-CSRFToken.
        client = APIClient(enforce_csrf_checks=True)
        csrf_response = client.get("/api/auth/csrf/")
        self.assertEqual(csrf_response.status_code, 200)
        token = csrf_response.cookies["csrftoken"].value
        denied = client.post("/api/auth/logout/", {}, format="json")
        self.assertEqual(denied.status_code, 403)
        login_response = client.post(
            "/api/auth/login/", {"username": "login_user", "password": "testpass12345"},
            format="json", HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(login_response.status_code, 200, login_response.content)
        # После login Django ротирует CSRF-токен: браузер прочитает новую cookie,
        # тест берёт актуальное значение из cookies клиента.
        fresh_token = client.cookies["csrftoken"].value
        logout_response = client.post("/api/auth/logout/", {}, format="json", HTTP_X_CSRFTOKEN=fresh_token)
        self.assertEqual(logout_response.status_code, 200, logout_response.content)
