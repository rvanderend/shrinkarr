"""Shrink anyway: measuring several movies, one after the other.

Run with: python -m unittest discover tests
"""
import asyncio
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())

from app import arr, main, media  # noqa: E402


def movie(i):
    return {"kind": "movie", "id": i, "title": f"Movie {i}", "files": [{"kind": "movie", "fileId": i, "path": f"/m/{i}.mkv"}]}


class Batch(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.order, self.at_once, self.running = [], 0, 0
        self.active = {}

        async def vmaf():
            return "ffmpeg"

        async def file(it):
            if it["id"] == 2:
                raise main.HTTPException(400, "no base layer")
            return it["files"][0]

        async def run(key, f):
            self.running += 1
            self.at_once = max(self.at_once, self.running)
            await asyncio.sleep(0.01)
            self.order.append(f["fileId"])
            self.running -= 1

        for p in (mock.patch.object(arr.LIB, "movies", {i: movie(i) for i in range(1, 6)}),
                  mock.patch.object(media, "vmaf_ffmpeg", vmaf), mock.patch.object(main, "_force_file", file),
                  mock.patch.object(main, "_force_run", run),
                  mock.patch.object(main, "_active_jobs", lambda: self.active),
                  mock.patch.object(main.WORKER, "current", None)):
            p.start()
            self.addCleanup(p.stop)
        main.FORCE_WAITING.clear()
        main.FORCE_MEASURING.clear()
        main.FORCE_ERRORS.clear()

    async def test_one_by_one_and_an_error_does_not_stop_the_rest(self):
        r = await main.measure_batch(main.MeasureReq(ids=[3, 2, 1, 3, 99]))
        self.assertEqual(r["added"], 3)  # once each, unknown movies left out
        await main._force_batch_task
        self.assertEqual(self.order, [3, 1])
        self.assertEqual(self.at_once, 1)
        self.assertEqual(main.FORCE_ERRORS, {"movie:2": "no base layer"})
        self.assertFalse(main.FORCE_MEASURING or main.FORCE_WAITING)

    async def test_adding_while_it_runs_uses_the_same_batch(self):
        await main.measure_batch(main.MeasureReq(ids=[1, 3]))
        task = main._force_batch_task
        await asyncio.sleep(0.005)
        r = await main.measure_batch(main.MeasureReq(ids=[1, 3, 4]))
        self.assertEqual(r["added"], 1)
        self.assertIs(main._force_batch_task, task)
        await task
        self.assertEqual(self.order, [1, 3, 4])

    async def test_stop_finishes_the_running_one(self):
        await main.measure_batch(main.MeasureReq(ids=[1, 3, 4]))
        await asyncio.sleep(0.005)
        self.assertEqual((await main.measure_stop())["removed"], 2)
        await main._force_batch_task
        self.assertEqual(self.order, [1])

    async def test_skips_a_movie_that_was_queued_to_convert(self):
        self.active = {("movie", 1): {}}
        await main.measure_batch(main.MeasureReq(ids=[1, 3]))
        await main._force_batch_task
        self.assertEqual(self.order, [3])

    async def test_waits_for_a_conversion(self):
        real = asyncio.sleep
        with mock.patch.object(main.asyncio, "sleep", lambda s: real(0.001)):
            main.WORKER.current = 7
            await main.measure_batch(main.MeasureReq(ids=[1]))
            await real(0.01)
            self.assertEqual((self.order, main.FORCE_WAITING), ([], ["movie:1"]))
            main.WORKER.current = None
            await main._force_batch_task
        self.assertEqual(self.order, [1])


if __name__ == "__main__":
    unittest.main()
