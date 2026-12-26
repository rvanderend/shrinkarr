"""The status for the office of Media Server Dashboard Extended.

Run with: python -m unittest discover tests
"""
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from app import arr, auth, config, db, main


class Office(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        for p in (mock.patch.object(config, "DATA_DIR", d / "data"), mock.patch.object(config, "WORK_DIR", d / "work"),
                  mock.patch.object(db, "_conn", None), mock.patch.object(db, "_settings_cache", None),
                  mock.patch.object(arr, "health", mock.AsyncMock(return_value={"sonarr": True, "radarr": True, "plex": None})),
                  mock.patch.dict(main._health, {"t": 0}, clear=True), mock.patch.object(arr.LIB, "error", None)):
            p.start()
            self.addCleanup(p.stop)
        self.c = TestClient(main.app)  # without "with": the background loops don't start

    def job(self, **f):
        base = dict(kind="movie", arr_id=1, file_id=1, title="Dune (2021)", subtitle="Bluray-1080p", path="/m/a.mkv", preset="balanced")
        jid = db.add_job(**base)
        db.update_job(jid, **f)
        return jid

    def ask(self):
        r = self.c.get("/api/office")
        self.assertEqual(r.status_code, 200)
        return r.json()

    def test_nothing_to_do(self):
        o = self.ask()
        self.assertEqual((o["office"], o["task"], o["stage"], o["pct"], o["today"], o["problems"], o["events"]), (1, None, "", None, 0, [], []))

    def test_what_it_is_doing(self):
        now = time.time()
        jid = self.job(status="running", stage="encode", progress=0.436, started=now)
        o = self.ask()
        self.assertEqual((o["task"], o["stage"], o["pct"]), ("Converting Dune (2021)", "encode", 44))
        self.assertEqual(o["events"][0]["text"], "started converting Dune (2021)")
        db.update_job(jid, stage="verify", title="Severance", subtitle="S02E01 · Hello")
        o = self.ask()
        self.assertEqual((o["task"], o["pct"]), ("Checking Severance S02E01 · Hello", None))
        db.update_job(jid, status="done", stage="done", finished=now + 60, size_before=4 * 1024 ** 3, size_after=1024 ** 3)
        o = self.ask()
        self.assertEqual((o["task"], o["today"]), (None, 1))
        self.assertEqual((o["events"][0]["kind"], o["events"][0]["text"]), ("shrink", "shrank Severance S02E01 · Hello: 4.0 GB → 1.0 GB (−75%)"))

    def test_problems_and_failures(self):
        self.job(status="failed", stage="failed", message="disk full", started=1, finished=2)
        self.job(status="done", stage="done", started=1, finished=1)  # long ago
        db.set_settings({"paused": True})
        arr.health.return_value = {"sonarr": False, "radarr": True, "plex": None}
        o = self.ask()
        self.assertEqual(o["problems"], ["Can't reach Sonarr", "Conversions are paused", "1 failed conversion(s)"])
        self.assertEqual([(e["level"], e["text"]) for e in o["events"]], [("error", "could not convert Dune (2021) (disk full)"), ("success", "shrank Dune (2021)")])
        self.assertEqual(o["today"], 0)

    def test_needs_the_key_when_the_login_is_on(self):
        auth.set_credentials("someone", "correct horse")
        db.set_settings({"auth_enabled": True})
        self.assertEqual(self.c.get("/api/office").status_code, 401)
        self.assertEqual(self.c.get("/api/office", headers={"X-Api-Key": auth.api_key()}).status_code, 200)
