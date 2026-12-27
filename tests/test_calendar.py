"""The calendar on the History page: what happened, and when the queue gets to a file.

Run with: python -m unittest discover tests
"""
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from app import config, db, main, worker

DAY = 86400


def at(text):
    return datetime.fromisoformat(text).timestamp()


class Forecast(unittest.TestCase):
    NOW = "2026-12-27 14:00"

    def run_(self, *jobs, until="2027-01-10 00:00", bypass=False, **settings):
        s = {**config.DEFAULT_SETTINGS, "window_enabled": False, "paused": False, "auto_window_start": "01:00", "auto_window_end": "08:00", **settings}
        queue = [{"id": n, "position": n, "status": "queued", "source": "manual", "not_before": None, "est_seconds": 3600,
                  "started": None, "eta": None, "progress": 0, **j} for n, j in enumerate(jobs)]
        with mock.patch.object(worker.time, "time", return_value=at(self.NOW)):
            return [(j["id"], datetime.fromtimestamp(j["starts"]).strftime("%d %H:%M")) for j in worker.forecast(queue, s, at(until), bypass)]

    def test_one_after_the_other(self):
        self.assertEqual(self.run_({"status": "running", "started": at("2026-12-27 13:30"), "eta": 1800}, {}, {}),
                         [(0, "27 13:30"), (1, "27 14:30"), (2, "27 15:30")])

    def test_automatic_jobs_wait_for_their_window_and_delay(self):
        # the manual one goes first although it is behind the others
        self.assertEqual(self.run_({"source": "auto"}, {"source": "auto", "not_before": at("2026-12-28 12:00")}, {}),
                         [(2, "27 14:00"), (0, "28 01:00"), (1, "29 01:00")])

    def test_window_fills_up(self):
        w = dict(window_enabled=True, window_start="23:00", window_end="01:00")
        self.assertEqual(self.run_({}, {}, {}, **w), [(0, "27 23:00"), (1, "28 00:00"), (2, "28 23:00")])
        self.assertEqual(self.run_({}, {}, bypass=True, **w), [(0, "27 14:00"), (1, "27 15:00")])

    def test_both_windows_have_to_be_open(self):
        self.assertEqual(self.run_({"source": "auto"}, window_enabled=True, window_start="06:00", window_end="09:00"), [(0, "28 06:00")])
        self.assertEqual(self.run_({"source": "auto"}, window_enabled=True, window_start="10:00", window_end="12:00"), [])

    def test_paused_and_beyond_the_range(self):
        self.assertEqual(self.run_({}, paused=True), [])
        self.assertEqual(self.run_({}, {}, until="2026-12-27 15:00"), [(0, "27 14:00")])

    def test_a_long_queue_is_quick(self):
        t = time.perf_counter()
        self.run_(*[{} for _ in range(3000)], *[{"source": "auto"} for _ in range(100)], until="2027-04-01 00:00")
        self.assertLess(time.perf_counter() - t, 5)


class Api(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        for p in (mock.patch.object(config, "DATA_DIR", d / "data"), mock.patch.object(config, "WORK_DIR", d / "work"),
                  mock.patch.object(db, "_conn", None), mock.patch.object(db, "_settings_cache", None)):
            p.start()
            self.addCleanup(p.stop)
        self.c = TestClient(main.app)

    def job(self, **f):
        jid = db.add_job(kind="movie", arr_id=1, file_id=1, title="Dune (2021)", subtitle="", path="/m/a.mkv", preset="balanced")
        db.update_job(jid, **f)
        return jid

    def ask(self, start, end):
        r = self.c.get("/api/calendar", params={"start": start, "end": end})
        self.assertEqual(r.status_code, 200)
        return {k: [j["id"] for j in v] for k, v in r.json().items() if k != "paused"}

    def test_what_is_in_it(self):
        now = time.time()
        done = self.job(status="done", finished=now - DAY, kept_path="/m/x", kept_until=now + 2 * DAY)
        failed = self.job(status="failed", finished=now - DAY + 1)
        self.job(status="done", finished=now - 40 * DAY)
        self.job(status="done", finished=now - DAY, hidden=1)          # taken off the list
        self.job(status="done", finished=now - 40 * DAY, kept_path="/m/y", kept_until=now - DAY)  # overdue: storage offline
        queued = self.job(est_seconds=60)
        self.assertEqual(self.ask(now - 7 * DAY, now + 7 * DAY), {"history": [failed, done], "kept": [done], "planned": [queued]})
        self.assertEqual(self.ask(now - 7 * DAY, now - 3 * DAY), {"history": [], "kept": [], "planned": []})

    def test_range(self):
        for start, end in ((5, 5), (0, 101 * DAY)):
            self.assertEqual(self.c.get("/api/calendar", params={"start": start, "end": end}).status_code, 400)
