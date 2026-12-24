"""Kept originals, undo, a restart halfway and storage that is offline.

Run with: python -m unittest discover tests
"""
import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from app import arr, auto, config, db, main, worker


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.root = self.d / "media" / "movies"
        (self.root / "Film").mkdir(parents=True)
        for p in (mock.patch.object(config, "DATA_DIR", self.d / "data"),
                  mock.patch.object(config, "WORK_DIR", self.d / "work"),
                  mock.patch.object(db, "_conn", None), mock.patch.object(db, "_settings_cache", None),
                  mock.patch.object(arr.LIB, "roots", {"sonarr": [], "radarr": [{"path": str(self.root)}]})):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: db._conn and db._conn.close())
        db.set_settings({"setup_done": True})

    def job(self, name="Film/a.mkv", **fields):
        jid = db.add_job(kind="movie", arr_id=1, file_id=1, title="Film", path=str(self.root / name),
                         preset="balanced", size_before=100)
        if fields:
            db.update_job(jid, **fields)
        return jid

    def converted(self, **fields):
        """A finished job with a new version of 3 bytes and the original kept."""
        kept = self.root / worker.KEEP_DIR / "Film" / "a.mkv"
        kept.parent.mkdir(parents=True)
        kept.write_text("original")
        new = self.root / "Film" / "a.mkv"
        new.write_text("new")
        jid = self.job(**{"status": "done", "stage": "done", "size_after": 3, "kept_path": str(kept),
                          "orig_path": str(new), "kept_until": time.time() + 1000, **fields})
        return jid, kept, new

    def row(self, jid):
        return db.one("SELECT * FROM jobs WHERE id=?", (jid,))

    def offline(self):
        os.rename(self.d / "media", self.d / "away")
        (self.d / "media").mkdir()  # the empty mount point

    def online(self):
        (self.d / "media").rmdir()
        os.rename(self.d / "away", self.d / "media")


class Storage(Base):
    def test_storage_ok(self):
        f = str(self.root / "Gone" / "a.mkv")
        self.assertTrue(worker.storage_ok(f))  # the movie folder is gone, the storage is there
        self.offline()
        self.assertFalse(worker.storage_ok(f))
        with mock.patch.object(arr.LIB, "roots", {"sonarr": [], "radarr": []}):  # Radarr offline as well
            self.assertFalse(worker.storage_ok(f))
            self.online()
            self.assertTrue(worker.storage_ok(f))

    def test_queue_waits_and_goes_on(self):
        ids = [self.job(f"Film/{n}.mkv") for n in "ab"]
        self.offline()

        async def go():
            w, done = worker.Worker(), []

            async def process(job):
                done.append(job["id"])
                db.update_job(job["id"], status="done")
            w.process = process
            task = asyncio.create_task(w.run())

            async def until(state):
                while w.state != state:
                    await asyncio.sleep(0.01)
            await asyncio.wait_for(until("waiting_storage"), 5)
            self.assertEqual([self.row(i)["status"] for i in ids], ["queued", "queued"])
            self.online()
            w.wake.set()
            await asyncio.wait_for(until("idle"), 5)
            task.cancel()
            return done
        self.assertEqual(asyncio.run(go()), ids)


class Kept(Base):
    def test_removing_from_the_history(self):
        jid, kept, _ = self.converted()
        asyncio.run(main.job_cancel(jid))
        jobs = asyncio.run(main.jobs())
        self.assertEqual(jobs["recent"], [])
        self.assertEqual(jobs["totals"]["saved"], 97)
        self.assertEqual([i["id"] for i in main._kept_items()], [jid])
        self.assertEqual(db.reencoded(), {("movie", 1)})
        self.assertEqual(auto.clean_kept(True), 1)
        self.assertFalse(kept.exists())
        self.assertFalse((self.root / worker.KEEP_DIR).exists())

    def test_failed_job_is_really_removed(self):
        jid = self.job(status="failed")
        asyncio.run(main.job_cancel(jid))
        self.assertIsNone(self.row(jid))

    def test_clean_up_while_offline(self):
        jid, kept, _ = self.converted(kept_until=1)
        self.offline()
        self.assertEqual(auto.clean_kept(), 0)
        with self.assertRaises(HTTPException) as e:
            asyncio.run(main.job_undo(jid))
        self.assertEqual(e.exception.status_code, 503)
        self.assertEqual(self.row(jid)["kept_path"], str(kept))
        self.online()
        self.assertEqual(auto.clean_kept(), 1)
        self.assertFalse(kept.exists())

    def test_clean_up_that_fails(self):
        jid, kept, _ = self.converted(kept_until=1)
        with mock.patch.object(Path, "unlink", side_effect=PermissionError("no")):
            self.assertEqual(auto.clean_kept(), 0)
        self.assertEqual(self.row(jid)["kept_path"], str(kept))

    def test_original_really_gone(self):
        jid, kept, _ = self.converted(kept_until=1)
        kept.unlink()
        auto.clean_kept()
        self.assertIsNone(self.row(jid)["kept_path"])


class Undo(Base):
    def undo(self, jid):
        with mock.patch.object(arr, "rescan", mock.AsyncMock()), mock.patch.object(arr, "plex_refresh", mock.AsyncMock()):
            return asyncio.run(main.job_undo(jid))

    def test_undo(self):
        jid, kept, new = self.converted()
        self.undo(jid)
        self.assertEqual(new.read_text(), "original")
        self.assertEqual(self.row(jid)["status"], "reverted")

    def test_newer_version_with_the_same_name(self):
        jid, kept, new = self.converted()
        new.write_text("a better version")
        with self.assertRaises(HTTPException) as e:
            self.undo(jid)
        self.assertEqual(e.exception.status_code, 409)
        self.assertEqual((new.read_text(), kept.read_text()), ("a better version", "original"))

    def test_newer_version_with_the_name_of_the_original(self):
        orig = self.root / "Film" / "a x264.mkv"
        jid, kept, new = self.converted(orig_path=str(orig))
        orig.write_text("a better version")
        with self.assertRaises(HTTPException):
            self.undo(jid)
        self.assertEqual((orig.read_text(), kept.read_text()), ("a better version", "original"))


class Restart(Base):
    def test_job_cut_off_after_the_replacement(self):
        jid, kept, new = self.converted(status="running", stage="update", message="97% smaller")
        other = self.job("Film/b.mkv", status="running", stage="encode")
        db._conn.close()
        db._conn = None  # the service starts again
        self.assertEqual((self.row(jid)["status"], self.row(jid)["stage"]), ("queued", "update"))
        self.assertEqual((self.row(other)["status"], self.row(other)["stage"]), ("queued", ""))
        db.set_settings({"paused": True})  # the replacement was done already, so finishing doesn't wait

        async def go():
            w = worker.Worker()
            w._refresh_later = mock.AsyncMock()
            task = asyncio.create_task(w.run())
            while self.row(jid)["status"] != "done":
                await asyncio.sleep(0.01)
            task.cancel()
        update = mock.AsyncMock(return_value=(None, []))
        with mock.patch.object(worker, "update_arr", update):
            asyncio.run(asyncio.wait_for(go(), 5))
        update.assert_awaited_once()
        r = self.row(jid)
        self.assertEqual((r["message"], r["size_after"], r["kept_path"]), ("97% smaller", 3, str(kept)))
        self.assertEqual(self.row(other)["status"], "queued")


if __name__ == "__main__":
    unittest.main()
