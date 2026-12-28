"""Files marked as broken: the new copy comes first, the broken file is only replaced by the import.

Run with: python -m unittest discover tests
"""
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())

from fastapi import HTTPException  # noqa: E402

from app import arr, auto, broken, config, db, main  # noqa: E402

CUTOFF = "Existing file meets cutoff: SDTV"


def rel(title, weight=0, why=(CUTOFF,), langs=("English",), eps=(1,), **f):
    return {"title": title, "guid": title, "indexerId": 1, "releaseWeight": weight, "rejections": list(why),
            "languages": [{"id": 1, "name": x} for x in langs], "mappedEpisodeNumbers": list(eps), **f}


class Choose(unittest.TestCase):
    def pick(self, *rs, tried=(), langs=("english",), eps=frozenset({1})):
        r = broken.choose(list(rs), {broken._norm(t) for t in tried}, set(langs), eps)
        return r and r["title"]

    def test_only_the_old_file_may_be_in_the_way(self):
        self.assertEqual(self.pick(rel("a", 0, [CUTOFF, "Bluray-480p is not wanted in profile"]), rel("b", 2), rel("c", 1)), "c")
        self.assertIsNone(self.pick(rel("a", why=["7.4 GB is larger than maximum allowed 6.8 GB"])))

    def test_not_the_same_release_again(self):
        self.assertEqual(self.pick(rel("Show.S01E01-GRP  extracted"), rel("b", 1), tried=["Show S01E01-GRP"]), "b")

    def test_the_same_release_once_more_when_there_is_no_other(self):
        low = "Custom Formats  have score 0 below Movie's profile minimum 100"
        rs = [rel("Film VC1", why=[CUTOFF, low]), rel("Other", why=[low])]
        self.assertEqual(broken.same_again(rs, {"filmvc1"}, set())["title"], "Film VC1")
        self.assertIsNone(broken.same_again(rs, {"filmvc1"}, {"filmvc1"}))

    def test_no_complete_disc(self):
        disc = rel("a", 0, quality={"quality": {"name": "BR-DISK", "resolution": 1080, "modifier": "brdisk"}})
        self.assertEqual(self.pick(disc, rel("b", 1)), "b")
        self.assertIsNone(self.pick(disc))

    def test_no_4k_for_a_smaller_file(self):
        big, hd = rel("a", 0, quality={"quality": {"resolution": 2160}}), rel("b", 1, quality={"quality": {"resolution": 1080}})
        self.assertEqual(self.pick(big, hd), "b")
        self.assertEqual(self.pick(big), "a")
        self.assertEqual(broken.choose([big, hd], set(), set(), {1}, 2160)["title"], "a")

    def test_language_and_episodes(self):
        self.assertIsNone(self.pick(rel("a", langs=["German"])))
        self.assertIsNone(self.pick(rel("a"), langs=["english", "dutch"]))
        self.assertEqual(self.pick(rel("a", langs=["Unknown"])), "a")
        self.assertEqual(self.pick(rel("a", 0, langs=["German", "English"]), rel("b", 1)), "b")
        self.assertIsNone(self.pick(rel("a", eps=[1, 2])))
        self.assertIsNone(self.pick(rel("a", fullSeason=True)))


class Flow(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.path = self.dir / "Film x264-OLD.mkv"
        self.path.write_bytes(b"x")
        self.calls, self.history, self.queue, self.manual, self.reports = [], [], [], [], []
        self.releases = [rel("Film-NEW", 1), rel("Film.x264-OLD", 0), rel("Film-NEXT", 2)]
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

        async def api(app, method, path, **kw):
            if method != "GET":
                self.calls.append((method, path))
            if path == "/history/movie":
                return self.history
            if (method, path) == ("GET", "/release"):
                return self.releases
            if (method, path) == ("POST", "/release"):
                title = kw["json"]["guid"]
                self.history.append({"eventType": "grabbed", "downloadId": title, "sourceTitle": title, "date": now})
            if path == "/queue":
                return {"records": self.queue}
            if path == "/manualimport":
                return self.manual
            if path == "/command":
                self.entry = kw["json"]["files"][0]
                return {"id": 1, "status": "completed"}

        async def find_file(*a):
            return 7

        async def resolve_file(*a):
            return {"path": str(self.path), "languages": [{"id": 1, "name": "English"}]}

        async def refresh(*a):
            return True

        async def send(subject, body):
            self.reports.append(body.splitlines()[-1])

        for p in (mock.patch.object(config, "DATA_DIR", self.dir / "data"), mock.patch.object(db, "_conn", None),
                  mock.patch.object(db, "_settings_cache", None), mock.patch.object(arr, "api", api),
                  mock.patch.object(arr, "find_file", find_file), mock.patch.object(arr, "resolve_file", resolve_file),
                  mock.patch.object(arr, "configured", lambda a: True), mock.patch.object(auto, "send", send),
                  mock.patch.object(arr.LIB, "refresh_item", refresh)):
            p.start()
            self.addCleanup(p.stop)
        db.set_settings({"notify_enabled": True})

    async def mark(self):
        return await broken.mark("movie", 1, str(self.path), "Film", "")

    def now(self):
        return db.one("SELECT * FROM broken")

    async def test_the_broken_file_stays_until_the_new_one_is_imported(self):
        b = await self.mark()
        self.assertEqual((b["state"], b["release"]), ("download", "Film-NEW"))
        self.queue = [{"downloadId": "Film-NEW", "status": "downloading", "trackedDownloadState": "downloading"}]
        await broken.tick()
        self.assertEqual(self.now()["state"], "download")
        self.assertTrue(self.path.exists())
        self.assertEqual(self.calls, [("POST", "/release")])  # nothing was deleted
        self.history.append({"eventType": "downloadFolderImported", "downloadId": "Film-NEW"})
        await broken.tick()
        self.assertEqual(self.now()["state"], "replaced")
        self.assertEqual(len(self.reports), 1)

    async def test_not_an_upgrade_is_imported_anyway_but_nothing_else(self):
        await self.mark()
        self.queue = [{"downloadId": "Film-NEW", "status": "completed", "trackedDownloadState": "importPending",
                       "statusMessages": [{"messages": ["Sample"]}]}]
        self.manual = [{"path": "/dl/a.mkv", "movie": {"id": 1}, "quality": {}, "rejections": [{"reason": "Sample"}]}]
        await broken.tick()
        await broken.tick()
        self.assertEqual(self.calls, [("POST", "/release")])
        self.assertEqual(len(self.reports), 1)  # said once
        self.manual[0]["rejections"] = [{"reason": "Not an upgrade for existing movie file"}]
        await broken.tick()
        self.assertEqual(self.calls[-1], ("POST", "/command"))
        self.assertEqual((self.entry["movieId"], self.entry["downloadId"]), (1, "Film-NEW"))

    async def test_a_failed_download_gives_the_next_release_and_then_stops(self):
        await self.mark()
        self.history.append({"eventType": "downloadFailed", "downloadId": "Film-NEW"})
        await broken.tick()
        self.assertEqual(self.now()["release"], "Film-NEXT")
        self.history.append({"eventType": "downloadFailed", "downloadId": "Film-NEXT"})
        await broken.tick()
        self.assertEqual(self.now()["release"], "Film.x264-OLD")  # the one it came from, as a last resort
        self.history.append({"eventType": "downloadFailed", "downloadId": "Film.x264-OLD"})
        await broken.tick()
        b = self.now()
        self.assertEqual(b["state"], "none")
        self.assertGreater(b["next"], b["updated"] + 3600)
        self.assertTrue(self.path.exists())



class FromTheHistory(unittest.IsolatedAsyncioTestCase):
    async def test_not_a_newer_version_under_the_same_name(self):
        path = Path(tempfile.mkdtemp()) / "Film.mkv"
        path.write_bytes(b"x")
        i = db.add_job(kind="movie", arr_id=1, file_id=10, title="Film", subtitle="", path=str(path), preset="balanced")
        db.update_job(i, status="done")
        for tags, marked in (({}, 0), ({"SHRINKARR": "hevc_qsv q21"}, 1)):
            with mock.patch.object(main.media, "probe", mock.AsyncMock(return_value={"format": {"tags": tags}})), \
                    mock.patch.object(main, "_mark", mock.AsyncMock()) as mark:
                if marked:
                    await main.job_broken(i)
                else:
                    with self.assertRaises(HTTPException) as e:
                        await main.job_broken(i)
                    self.assertEqual(e.exception.status_code, 409)
                self.assertEqual(mark.await_count, marked)


if __name__ == "__main__":
    unittest.main()
