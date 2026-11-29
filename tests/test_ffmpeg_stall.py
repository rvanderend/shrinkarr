"""Run with: python -m unittest discover tests

A small Python script stands in for ffmpeg: it writes -progress blocks to stdout like ffmpeg does.
"""
import asyncio
import sys
import time
import unittest
from unittest import mock

from app import media

PROGRESS = "print('frame={f}\\nout_time_us={t}\\ntotal_size={s}\\nprogress=continue', flush=True)"


def fake(body: str) -> list[str]:
    return [sys.executable, "-c", "import time\n" + body]


def run(cmd, timeout):
    with mock.patch.object(media, "tr", lambda key, **kw: f"{key} {kw}"):
        return asyncio.run(media.run_ffmpeg(cmd, stall_timeout=timeout))


class Stall(unittest.TestCase):
    def test_hangs_before_first_frame(self):
        # what h264_qsv did: one block with nothing done, then nothing, and the process never exits
        cmd = fake(PROGRESS.format(f=0, t=0, s="N/A") + "\ntime.sleep(60)")
        start = time.monotonic()
        with self.assertRaises(media.FFmpegError) as cm:
            run(cmd, 1)
        self.assertLess(time.monotonic() - start, 10)
        self.assertIn("ffmpeg_stalled", str(cm.exception))

    def test_hangs_halfway(self):
        body = "\n".join(PROGRESS.format(f=i * 10, t=i * 100000, s=i * 1000) + "\ntime.sleep(0.2)"
                         for i in range(1, 6))
        # blocks keep coming, but nothing moves any more
        body += "\nwhile True:\n    " + PROGRESS.format(f=50, t=500000, s=5000) + "\n    time.sleep(0.2)"
        with self.assertRaises(media.FFmpegError):
            run(fake(body), 1)

    def test_slow_but_moving_is_left_alone(self):
        body = "\n".join(PROGRESS.format(f=i, t=i, s=i) + "\ntime.sleep(0.4)" for i in range(1, 8))
        res = run(fake(body), 1)
        self.assertEqual(res["frame"], "7")

    def test_off(self):
        res = run(fake("time.sleep(1.5)\n" + PROGRESS.format(f=1, t=1, s=1)), 0)
        self.assertEqual(res["frame"], "1")


if __name__ == "__main__":
    unittest.main()
