"""The check of earlier conversions: finding missing picture, and repairing one file at a time.

Run with: python -m unittest discover tests
"""
import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())

from app import arr, auto, broken, db, media, mkvindex, recheck  # noqa: E402

FPS = 25


def times(*ranges):
    return [i / FPS for a, b in ranges for i in range(int(a * FPS), int(b * FPS))]


class Judge(unittest.TestCase):
    def state(self, t, audio):
        return recheck.judge(t, audio, FPS)["state"]

    def test_states(self):
        self.assertEqual(self.state(times((0, 600)), 600), "ok")
        self.assertEqual(self.state(times((0, 600)), 601.5), "ok")
        self.assertEqual(self.state(times((0, 300)), 600), "damaged")            # stops halfway
        self.assertEqual(self.state(times((0, 100), (130, 600)), 600), "damaged")  # a hole
        self.assertEqual(self.state(times((20, 600)), 600), "damaged")           # starts late
        self.assertEqual(self.state(times((0, 100), (103, 600)), 600), "doubt")
        self.assertEqual(self.state(times((0, 100), (110, 600)), 600), "doubt")
        self.assertEqual(self.state(times((0, 580)), 600), "ok")                 # sound goes on for 20 s
        self.assertEqual(self.state(times((0, 530)), 600), "doubt")              # for 70 s
        self.assertEqual(self.state([], 600), "damaged")

    def test_says_how_much_and_where(self):
        r = recheck.judge(times((0, 100), (130, 600)), 600, FPS)
        self.assertAlmostEqual(r["missing"], 30, delta=0.2)
        self.assertAlmostEqual(r["first"], 100, delta=0.2)

    def test_regular_keyframes(self):
        k = [i * 10.0 for i in range(60)]
        self.assertTrue(mkvindex.regular(k, 599))
        self.assertFalse(mkvindex.regular(k, 700))
        self.assertFalse(mkvindex.regular(k[:20] + [x + 3 for x in k[20:]], 602))
        self.assertFalse(mkvindex.regular([x + (i % 3) * 3 for i, x in enumerate(k)], 599))  # scene changes


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class RealFile(unittest.IsolatedAsyncioTestCase):
    def make(self, vf):
        path = Path(tempfile.mkdtemp()) / "a.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=64x64:r=25:d=120", "-f", "lavfi", "-i",
                        "sine=d=120", "-vf", vf, "-fps_mode", "vfr", "-c:v", "mpeg4", "-g", "250", "-sc_threshold",
                        "1000000000", "-c:a", "aac", "-metadata", "SHRINKARR=qsv q21", str(path)], check=True)
        return str(path)

    async def test_healthy_needs_only_the_index(self):
        with mock.patch.object(recheck.config, "FFPROBE", "ffprobe"), \
                mock.patch.object(recheck, "packet_times", side_effect=AssertionError):
            self.assertEqual((await recheck.inspect(self.make("null")))["state"], "ok")

    async def test_missing_picture(self):
        with mock.patch.object(recheck.config, "FFPROBE", "ffprobe"):
            hole = await recheck.inspect(self.make("select='not(between(t,40,59.9))'"))
            end = await recheck.inspect(self.make("select='lt(t,30)'"))
        self.assertEqual((hole["state"], round(hole["missing"])), ("damaged", 20))
        self.assertEqual((end["state"], round(end["missing"])), ("damaged", 90))


class LongerTrack(unittest.IsolatedAsyncioTestCase):
    """A dub that is in the file twice, or with a lot of silence behind it."""
    async def look(self, picture, *sound):
        p = {"format": {"tags": {"SHRINKARR": "hevc_qsv q21"}}, "streams": [
            {"index": 0, "codec_type": "video", "avg_frame_rate": "25/1", "width": 64, "height": 64},
            *({"index": n, "codec_type": "audio", "tags": {"DURATION": f"00:{s // 60:02d}:{s % 60:02d}.0"}} for n, s in enumerate(sound, 1))]}
        with mock.patch.object(media, "probe", mock.AsyncMock(return_value=p)), \
                mock.patch.object(mkvindex, "keyframes", side_effect=mkvindex.NoIndex), \
                mock.patch.object(recheck, "packet_times", mock.AsyncMock(return_value=times((0, picture)))):
            return (await recheck.inspect("a.mkv"))["state"]

    async def test_one_track_that_ends_with_the_picture_is_enough(self):
        self.assertEqual(await self.look(600, 1200, 600), "ok")
        self.assertEqual(await self.look(600, 1200), "damaged")
        self.assertEqual(await self.look(300, 600, 600), "damaged")
        self.assertEqual(await self.look(300, 600, 100), "damaged")  # a short extra track says nothing


class Run(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        # A database of its own, whatever DATA_DIR says: this test empties the jobs.
        for p in (mock.patch.object(recheck.config, "DATA_DIR", self.dir / "data"), mock.patch.object(db, "_conn", None),
                  mock.patch.object(db, "_settings_cache", None)):
            p.start()
            self.addCleanup(p.stop)
        self.log = []
        self.found = {}

        async def inspect(path):
            self.log.append(("check", Path(path).stem))
            return dict(self.found.get(Path(path).stem, {"state": "ok"}))

        async def find_file(kind, arr_id, path):
            return 1000 + arr_id

        async def search(b):
            self.log.append(("search", b["file_id"]))
            broken._set(b, state="download", message="x")

        async def send(subject, body):
            self.log.append(("report", subject.split()[-1]))

        async def nothing(*a):
            return None

        for p in (mock.patch.object(recheck, "inspect", inspect), mock.patch.object(arr, "find_file", find_file),
                  mock.patch.object(broken, "search", search), mock.patch.object(auto, "send", send),
                  mock.patch.object(arr, "plex_playing", nothing), mock.patch.object(arr, "configured", lambda a: True),
                  mock.patch.object(arr.LIB, "refresh_item", nothing)):
            p.start()
            self.addCleanup(p.stop)
        db.set_settings({"notify_enabled": True})

    def job(self, name, **f):
        path = self.dir / f"{name}.mkv"
        path.write_bytes(b"x")
        i = db.add_job(kind="movie", arr_id=len(self.found) + 1, file_id=5, title=name, path=str(path), preset="balanced")
        db.update_job(i, status="done", finished=time.time(), **f)
        return i

    def result(self, i):
        return json.loads(db.one("SELECT check_result FROM jobs WHERE id=?", (i,))["check_result"])

    async def go(self, repair=True):
        recheck.start(repair)
        await asyncio.wait_for(recheck._task, 10)

    BAD = {"state": "damaged", "missing": 60.0, "duration": 600.0, "holes": 1, "first": 5.0}

    async def test_each_file_is_finished_before_the_next(self):
        self.found = {"b": self.BAD}
        c, b, a = self.job("c"), self.job("b"), self.job("a")
        await self.go()
        self.assertEqual(self.log, [("check", "a"), ("check", "b"), ("search", 1002), ("report", "b"), ("check", "c")])
        self.assertEqual(db.one("SELECT status FROM jobs WHERE id=?", (b,))["status"], "done")  # still there
        self.assertTrue((self.dir / "b.mkv").exists())
        self.assertEqual([self.result(i)["state"] for i in (a, b, c)], ["ok", "broken", "ok"])
        self.log.clear()
        await self.go()  # everything was checked
        self.assertEqual(self.log, [])

    async def test_doubt_and_report_only_change_nothing(self):
        self.found = {"a": self.BAD}
        a = self.job("a")
        await self.go(repair=False)
        self.found = {"b": {**self.BAD, "state": "doubt"}}
        b = self.job("b")
        await self.go()
        self.assertNotIn("search", [x[0] for x in self.log])
        self.assertEqual([self.result(i)["state"] for i in (a, b)], ["broken", "doubt"])
        self.assertEqual([b["state"] for b in db.q("SELECT state FROM broken")], ["marked"])

    async def test_a_failed_repair_is_reported_and_the_rest_goes_on(self):
        self.found = {"b": self.BAD}
        self.job("a"), self.job("b")

        async def gone(*a):
            return None
        with mock.patch.object(arr, "find_file", gone):
            await self.go()
        self.assertEqual([x for x in self.log if x[0] != "check"], [("report", "b")])
        self.assertEqual(len(self.log), 3)

    async def test_audio_only_and_new_conversions_are_left_out(self):
        self.job("a", video=0), self.job("b", video=1, checked=1.0)
        await self.go()
        self.assertEqual(self.log, [])

    async def test_kept_original_of_a_damaged_file_stays(self):
        kept = self.dir / "kept.mkv"
        for res, stays in ({"state": "damaged"}, True), ({"state": "ok"}, False):
            kept.write_bytes(b"x")
            self.job("a", kept_path=str(kept), kept_until=1.0, checked=1.0, check_result=json.dumps(res))
            auto.clean_kept()
            self.assertEqual(kept.exists(), stays)
            db.exec("DELETE FROM jobs")


if __name__ == "__main__":
    unittest.main()
