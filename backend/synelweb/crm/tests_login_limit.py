from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase


class LoginLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        get_user_model().objects.create_superuser("fonok", password="jo-jelszo-123")

    def admin(self, password, ip="1.1.1.1", **more):
        data = {"username": "fonok", "password": password, "next": "/admin/"}
        return self.client.post("/admin/login/", data, secure=True, HTTP_FLY_CLIENT_IP=ip, **more)

    def test_the_admin_still_lets_the_right_password_in(self):
        page = self.client.get("/admin/", secure=True)
        self.assertRedirects(page, "/admin/login/?next=/admin/", fetch_redirect_response=False)
        response = self.admin("jo-jelszo-123")
        self.assertRedirects(response, "/admin/", fetch_redirect_response=False)
        self.assertEqual(self.client.get("/admin/", secure=True).status_code, 200)

    def test_guessing_stops_at_the_admin_and_at_the_crm_too(self):
        for i in range(10):
            # A made-up address must not start the count again.
            self.assertEqual(self.admin("rossz", HTTP_X_FORWARDED_FOR=f"9.9.9.{i}").status_code, 200)
        refused = self.admin("jo-jelszo-123")
        self.assertEqual(refused.status_code, 429)
        self.assertGreater(int(refused["Retry-After"]), 0)
        crm = self.client.post(
            "/crm-api/auth/login/",
            {"username": "fonok", "password": "jo-jelszo-123"},
            content_type="application/json",
            secure=True,
            HTTP_FLY_CLIENT_IP="1.1.1.1",
        )
        self.assertEqual(crm.status_code, 429)
        self.assertEqual(self.client.get("/admin/login/", secure=True).status_code, 200)
        self.assertEqual(self.admin("jo-jelszo-123", ip="2.2.2.2").status_code, 302)

    def test_the_api_is_not_described_in_public(self):
        for path in ("/swagger/", "/redoc/"):
            self.assertEqual(self.client.get(path, secure=True).status_code, 404)
