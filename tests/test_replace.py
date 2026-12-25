"""Replacing the original: cut off at any moment, a newer file halfway, cancelling, odd files.

Run with: python -m unittest discover tests
Needs ffmpeg with libx264 and libx265; without it these tests are skipped.
"""
import asyncio
import multiprocessing
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from app import arr, auto, config, db, encoders, main, media, worker
from tests.test_checks import CPU, FFMPEG
from tests.test_storage import Base


def ff(*args):
    subprocess.run([config.FFMPEG, "-v", "error", "-y", *map(str, args)], check=True)


@unittest.skipUnless(FFMPEG, "needs ffmpeg with libx264 and libx265")
class Real(Base):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.clip = Path(tmp.name) / "clip.mkv"
        ff("-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=3", "-f", "lavfi", "-i", "sine=d=3",
           "-c:v", "libx264", "-preset", "ultrafast", "-qp", "5", "-c:a", "aac", cls.clip)

    def setUp(self):
        super().setUp()
        config.WORK_DIR.mkdir(parents=True, exist_ok=True)
        db.set_settings({"min_savings": 1})
        for p in (mock.patch.object(encoders, "resolve", mock.AsyncMock(return_value=CPU)),
                  mock.patch.object(arr, "plex_playing", mock.AsyncMock(return_value=None)),
                  mock.patch.object(worker, "update_arr", mock.AsyncMock(return_value=(None, []))),
                  mock.patch.object(worker.Worker, "_refresh_later", mock.AsyncMock())):
            p.start()
            self.addCleanup(p.stop)

    def film(self, name="a.mkv"):
        f = self.root / "Film" / name
        if f.suffix == ".mkv":
            shutil.copy(self.clip, f)
        else:
            ff("-i", self.clip, "-c", "copy", f)
        return f

    def add(self, f):
        return self.job(str(f.relative_to(self.root)), size_before=f.stat().st_size)

    def process(self, jid, w=None):
        asyncio.run((w or worker.Worker()).process(self.row(jid)))
        return self.row(jid)

    def files(self):
        return {str(p.relative_to(self.root)): p for p in self.root.rglob("*") if p.is_file()}

    @staticmethod
    def codec(f):
        p = asyncio.run(media.probe(str(f)))
        return media.video_info(p)["codec"]


def _cut_off(test, jid, point):
    """In a child process: runs the job and dies on the spot at `point`, like a power cut."""
    def die(*_a, **_k):
        os._exit(9)
    real_replace, real_viewers, calls = os.replace, worker.Worker._wait_for_viewers, []

    def half_copy(_self, src, dst, *_a):
        Path(dst).write_bytes(Path(src).read_bytes()[:5000])
        die()

    def replace_and_die(a, b):
        real_replace(a, b)
        die()

    async def second_look(self, *a):
        calls.append(1)
        if len(calls) == 2:
            die()
        await real_viewers(self, *a)
    patch = {"copying": (worker.Worker, "_copy", half_copy), "copied": (worker.Worker, "_wait_for_viewers", second_look),
             "original moved": (os, "replace", die), "replaced": (os, "replace", replace_and_die),
             "stored": (worker, "update_arr", die)}[point]
    with mock.patch.object(*patch):
        test.process(jid)
    os._exit(0)


class PowerCut(Real):
    def check(self, point, name, days):
        f = self.film(name)
        original = f.read_bytes()
        db.set_settings({"keep_days": days})
        jid = self.add(f)
        db._conn.close()
        db._conn = None
        child = multiprocessing.get_context("fork").Process(target=_cut_off, args=(self, jid, point))
        child.start()
        child.join(60)
        self.assertEqual(child.exitcode, 9)

        # Whatever the moment: the original or a complete new version is on the disk.
        whole = [p for p in self.files().values() if p.read_bytes() == original]
        if not whole:
            self.assertEqual(self.codec(self.root / "Film/a.mkv"), "hevc")

        async def go():  # the service starts again
            task = asyncio.create_task(worker.Worker().run())
            while self.row(jid)["status"] in ("queued", "running"):
                await asyncio.sleep(0.02)
            task.cancel()
        asyncio.run(asyncio.wait_for(go(), 60))
        r = self.row(jid)
        self.assertEqual((r["status"], r["swap"]), ("done", None), r["message"])
        self.assertTrue(r["message"])
        want = {"Film/a.mkv"} | ({f"{worker.KEEP_DIR}/Film/{name}"} if days else set())
        self.assertEqual(set(self.files()), want)
        self.assertEqual(self.codec(self.root / "Film/a.mkv"), "hevc")
        if days:
            self.assertEqual(len(main._kept_items()), 1)
            with mock.patch.object(arr, "rescan", mock.AsyncMock()), \
                    mock.patch.object(arr, "plex_refresh", mock.AsyncMock()):
                asyncio.run(main.job_undo(jid))
            self.assertEqual(set(self.files()), {f"Film/{name}"})
            self.assertEqual(f.read_bytes(), original)
        else:
            self.assertEqual(main._kept_items(), [])


for _point in ("copying", "copied", "original moved", "replaced", "stored"):
    for _name in ("a.mkv", "a.mp4"):
        for _days in (0, 7):
            def _t(self, a=(_point, _name, _days)):
                self.check(*a)
            setattr(PowerCut, f"test_{_point.replace(' ', '_')}_{_name[-3:]}_keep{_days}", _t)


class Halfway(Real):
    def during_copy(self, jid, action):
        real = worker.Worker._copy

        def copy(w, *a):
            real(w, *a)
            action()
        with mock.patch.object(worker.Worker, "_copy", copy):
            return self.process(jid)

    def test_newer_file_with_the_same_name(self):
        for days in (0, 7):
            f = self.film()
            db.set_settings({"keep_days": days})
            r = self.during_copy(self.add(f), lambda: f.write_bytes(b"a better version"))
            self.assertEqual((r["status"], r["swap"]), ("skipped", None))
            self.assertEqual({k: p.read_bytes() for k, p in self.files().items()}, {"Film/a.mkv": b"a better version"})

    def test_newer_file_with_the_new_name(self):
        f = self.film("a.mp4")
        new = f.with_suffix(".mkv")

        def upgrade():
            f.unlink()
            new.write_bytes(b"a better version")
        r = self.during_copy(self.add(f), upgrade)
        self.assertEqual(r["status"], "skipped")
        self.assertEqual(set(self.files()), {"Film/a.mkv"})
        self.assertEqual(new.read_bytes(), b"a better version")

    def test_replacing_fails(self):
        f = self.film()
        original = f.read_bytes()
        db.set_settings({"keep_days": 7})
        with mock.patch.object(os, "replace", side_effect=PermissionError("no")):
            r = self.process(self.add(f))
        self.assertEqual((r["status"], r["swap"]), ("failed", None))
        self.assertEqual({k: p.read_bytes() for k, p in self.files().items()}, {"Film/a.mkv": original})

    def test_root_folder_not_writable(self):
        f = self.film()
        db.set_settings({"keep_days": 7})
        real = Path.mkdir

        def mkdir(p, *a, **k):
            if self.root / worker.KEEP_DIR in (p, *p.parents):
                raise PermissionError(13, "no")
            return real(p, *a, **k)
        with mock.patch.object(Path, "mkdir", mkdir):
            r = self.process(self.add(f))
        self.assertEqual((r["status"], r["kept_path"]), ("done", str(f.parent / worker.KEEP_DIR / "a.mkv")))

    def test_longest_possible_name(self):
        f = self.film("é" * 125 + ".mkv")
        self.assertEqual(self.process(self.add(f))["status"], "done")
        self.assertEqual(self.codec(f), "hevc")


class Cancel(Real):
    def test_while_looking_at_the_storage(self):
        f = self.film()
        original, jid = f.read_bytes(), self.add(f)

        async def go():
            w, done = worker.Worker(), asyncio.Event()
            real, loop = worker.first_reachable, asyncio.get_running_loop()

            def slow(jobs):
                fut = asyncio.run_coroutine_threadsafe(main.job_cancel(jid), loop)
                fut.result(5)
                loop.call_soon_threadsafe(done.set)
                return real(jobs)
            with mock.patch.object(worker, "first_reachable", slow):
                task = asyncio.create_task(w.run())
                await done.wait()
                while w.state != "idle":
                    await asyncio.sleep(0.01)
                task.cancel()
        asyncio.run(asyncio.wait_for(go(), 10))
        self.assertEqual(self.row(jid)["status"], "cancelled")
        self.assertEqual(f.read_bytes(), original)

    def test_while_analysing(self):
        w, jid = worker.Worker(), self.add(self.film())
        real = media.zero_blocks

        def blocks(*a):
            w.cancel_requested = True
            return real(*a)
        with mock.patch.object(media, "zero_blocks", blocks), mock.patch.object(media, "run_ffmpeg") as run:
            r = self.process(jid, w)
        self.assertEqual(r["status"], "cancelled")
        run.assert_not_called()

    def test_job_whose_end_could_not_be_stored(self):
        jid = self.job(status="running", stage="encode")
        db.requeue_running()
        self.assertEqual((self.row(jid)["status"], self.row(jid)["stage"]), ("queued", ""))


class OddFiles(Real):
    def test_more_than_one_video_track(self):
        f = self.root / "Film" / "a.mkv"
        ff("-f", "lavfi", "-i", "color=s=320x180:d=0.04", "-i", self.clip, "-map", "0:v", "-map", "1:v", "-map", "1:a",
           "-c:v:0", "mjpeg", "-c:v:1", "copy", "-c:a", "copy", f)
        original = f.read_bytes()
        self.assertEqual(self.process(self.add(f))["status"], "skipped")
        self.assertEqual(f.read_bytes(), original)

    def test_variable_frame_rate_keeps_every_frame(self):
        for ext in ("mp4", "mkv"):
            f = self.root / "Film" / f"v.{ext}"
            ff("-f", "lavfi", "-i", "testsrc2=s=160x90:r=24000/1001", "-frames:v", 1000, "-vf",
               "settb=1/90000,setpts='if(lt(N,600),N*3753.75,600*3753.75+(N-600)*3003)'", "-vsync", "passthrough",
               "-enc_time_base", "1/90000", "-c:v", "libx264", "-preset", "ultrafast", "-qp", 5, f)
            r = self.process(self.add(f))
            self.assertEqual(r["status"], "done", r["message"])
            self.assertEqual(asyncio.run(media.count_packets(r["path"], 0)), 1000)
            Path(r["path"]).unlink()


class UndoMoved(Base):
    def setUp(self):
        super().setUp()
        self.jid, self.kept, self.new = self.converted()
        self.other = self.new.with_name("b.mkv")
        db.set_settings({"radarr_url": "http://radarr", "radarr_api_key": "k"})

    def undo(self, ok=True):
        lib = {1: {"files": [{"path": str(self.other), "fileId": 1, "label": "x"}]}}
        with mock.patch.object(arr.LIB, "refresh_item", mock.AsyncMock(return_value=ok)), \
                mock.patch.object(arr.LIB, "movies", lib), mock.patch.object(arr, "rescan", mock.AsyncMock()), \
                mock.patch.object(arr, "file_state", mock.AsyncMock(return_value=None)), \
                mock.patch.object(arr, "plex_refresh", mock.AsyncMock()):
            asyncio.run(main.job_undo(self.jid))

    def test_renamed_by_radarr(self):
        self.new.rename(self.other)
        self.undo()
        self.assertEqual((self.new.read_text(), self.other.exists()), ("original", False))

    def test_upgraded_under_another_name(self):
        self.new.unlink()
        self.other.write_text("a better version")
        with self.assertRaises(HTTPException) as e:
            self.undo()
        self.assertEqual((e.exception.status_code, self.kept.exists(), self.other.exists()), (409, True, True))

    def test_radarr_offline(self):
        self.new.unlink()
        with self.assertRaises(HTTPException) as e:
            self.undo(ok=False)
        self.assertEqual((e.exception.status_code, self.kept.exists()), (503, True))


class History(Base):
    def test_import_is_tried_again_when_radarr_fails(self):
        from datetime import datetime, timedelta, timezone
        since = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()
        db.set_settings({"auto_enabled": True, "radarr_url": "http://radarr", "radarr_api_key": "k"})
        db.set_state("history_radarr", since)
        with mock.patch.object(arr, "imports_since", mock.AsyncMock(return_value=[{"arr_id": 1, "path": "/x"}])):
            with mock.patch.object(arr.LIB, "refresh_item", mock.AsyncMock(return_value=False)):
                asyncio.run(auto.catch_up())
            self.assertEqual(db.get_state("history_radarr"), since)
            with mock.patch.object(arr.LIB, "refresh_item", mock.AsyncMock(return_value=True)):
                asyncio.run(auto.catch_up())
            self.assertNotEqual(db.get_state("history_radarr"), since)


if __name__ == "__main__":
    unittest.main()
