"""The login, requests from other websites, stored keys and the values of settings.

Run with: python -m unittest discover tests
"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from app import arr, auth, config, db, main

KEY = "sonarr-secret-key"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        for p in (mock.patch.object(config, "DATA_DIR", d / "data"), mock.patch.object(config, "WORK_DIR", d / "work"),
                  mock.patch.object(db, "_conn", None), mock.patch.object(db, "_settings_cache", None),
                  mock.patch.object(arr.LIB, "refresh", mock.AsyncMock())):
            p.start()
            self.addCleanup(p.stop)
        self.c = TestClient(main.app)  # without "with": the background loops don't start

    def login_on(self):
        auth.set_credentials("robin", "correct horse")
        db.set_settings({"auth_enabled": True})


class Login(Base):
    def test_host_header_does_not_open_the_api(self):
        self.login_on()
        for host in ("shrinkarr", "x/?", "x/api/health?", "x/static/?", "x#"):
            r = self.c.get("/api/settings", headers={"Host": host})
            self.assertEqual(r.status_code, 401, host)

    def test_api_key_works_but_cannot_change_the_login(self):
        self.login_on()
        h = {"X-Api-Key": auth.api_key()}
        self.assertEqual(self.c.get("/api/apikey", headers=h).status_code, 200)
        self.assertEqual(self.c.post("/api/queue/start-now", headers=h).status_code, 200)  # as Home Assistant does
        self.assertEqual(self.c.put("/api/settings", headers=h, json={"paused": True}).status_code, 200)
        self.assertEqual(self.c.put("/api/auth", headers=h, json={"enabled": False}).status_code, 403)
        self.assertEqual(self.c.post("/api/apikey", headers=h).status_code, 403)
        self.c.put("/api/settings", headers=h, json={"auth_enabled": False})
        self.assertTrue(auth.enabled())

    def test_login_with_password(self):
        self.login_on()
        r = self.c.post("/api/auth/login", json={"user": "robin", "password": "correct horse"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.c.get("/api/settings").status_code, 200)
        self.assertEqual(self.c.put("/api/auth", json={"enabled": False}).status_code, 200)

    def test_wrong_keys(self):
        self.login_on()
        self.assertFalse(auth.check_api_key("é"))
        self.assertEqual(self.c.post("/api/hook/sonarr?token=%C3%A9", json={}).status_code, 403)


class OtherWebsites(Base):
    def test_requests_a_website_can_send_are_refused(self):
        self.assertEqual(self.c.post("/api/kept/purge").status_code, 403)
        self.assertEqual(self.c.post("/api/kept/purge", headers={"Content-Type": "text/plain"}, content="{}").status_code, 403)
        self.assertEqual(self.c.post("/api/kept/purge", json={}, headers={"Sec-Fetch-Site": "cross-site"}).status_code, 403)

    def test_own_requests(self):
        self.assertEqual(self.c.post("/api/kept/purge", json={}).status_code, 200)
        self.assertEqual(self.c.post("/api/kept/purge", json={}, headers={
            "Sec-Fetch-Site": "same-origin", "Origin": "https://shrinkarr.example.com"}).status_code, 200)
        self.assertEqual(self.c.post(f"/api/kept/purge?apikey={auth.api_key()}").status_code, 200)

    def test_webhook_needs_only_its_token(self):
        with mock.patch.object(main.auto, "handle_webhook", mock.AsyncMock()):
            r = self.c.post(f"/api/hook/sonarr?token={main.auto.hook_token()}", content="{}")
        self.assertEqual(r.status_code, 200)


class StoredKeys(Base):
    def setUp(self):
        super().setUp()
        db.set_settings({"sonarr_url": "http://10.0.0.2:8989", "sonarr_api_key": KEY})

    def test_stored_key_only_goes_to_its_own_server(self):
        with mock.patch.object(arr, "test_arr", mock.AsyncMock(return_value={"ok": True})) as t:
            for key in ("••••-key", ""):
                r = self.c.post("/api/test/arr", json={"app": "sonarr", "url": "http://evil:1", "api_key": key})
                self.assertFalse(r.json()["ok"])
            t.assert_not_called()
            self.c.post("/api/test/arr", json={"app": "sonarr", "url": "http://10.0.0.2:8989/", "api_key": "••••-key"})
            self.assertEqual(t.call_args.args[2], KEY)

    def test_other_host_drops_the_key(self):
        db.set_settings({"sonarr_url": "https://10.0.0.2:9898"})
        self.assertEqual(db.get_settings()["sonarr_api_key"], KEY)
        r = self.c.put("/api/settings", json={"sonarr_url": "http://evil", "sonarr_api_key": "••••-key"})
        self.assertEqual(r.json()["settings"]["sonarr_api_key"], "")

    def test_other_host_with_a_new_key(self):
        s = db.set_settings({"sonarr_url": "http://new", "sonarr_api_key": "new-key"})
        self.assertEqual(s["sonarr_api_key"], "new-key")


class Values(Base):
    def test_wrong_values_are_refused(self):
        for k, v in (("keep_days", "<img src=x onerror=alert(1)>"), ("min_savings", None), ("min_savings", True),
                     ("preset", "<b>"), ("window_start", "25:00"), ("paused", "yes"), ("path_mappings", ["x"]),
                     ("force_vmaf", "nan"), ("auto_exclude_roots", "/media"), ("sonarr_url", 5)):
            self.assertEqual(self.c.put("/api/settings", json={k: v}).status_code, 400, (k, v))

    def test_defaults_are_valid(self):
        checked = config.clean_settings(config.DEFAULT_SETTINGS)
        self.assertEqual(checked, {k: v for k, v in config.DEFAULT_SETTINGS.items() if k not in config._NOT_HERE})


if __name__ == "__main__":
    unittest.main()
