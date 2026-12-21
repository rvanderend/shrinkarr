"""Shrink anyway: which files qualify, and how the quality value is searched.

Run with: python -m unittest discover tests
"""
import unittest

from app import media


def facts(codec="hevc", w=3840, h=2160, fps=23.976, mbps=24.0, minutes=120, size_gb=None):
    dur = minutes * 60
    vbr = mbps * 1e6
    size = int(size_gb * 1e9) if size_gb else int((vbr + 1e6) * dur / 8)
    return {"codec": codec, "efficient": codec in media.EFFICIENT, "width": w, "height": h, "fps": fps,
            "bucket": media.bucket(w, h), "duration": dur, "vbr": vbr, "size": size,
            "kind": "movie", "fileId": 1}


class Candidate(unittest.TestCase):
    def test_rich_sources_qualify(self):
        self.assertTrue(media.force_candidate(facts(mbps=60)))                          # 4K remux
        self.assertTrue(media.force_candidate(facts(h=2024, mbps=24)))                  # 4K WEB-DL, ~0.13 bpp
        self.assertTrue(media.force_candidate(facts(w=1920, h=802, mbps=16)))           # 1080p downscale of a UHD disc

    def test_lean_files_do_not(self):
        self.assertFalse(media.force_candidate(facts(w=1920, h=800, mbps=3)))           # ordinary x265 encode
        self.assertFalse(media.force_candidate(facts(w=1920, h=1080, mbps=4.8)))        # what Shrinkarr writes with High
        self.assertFalse(media.force_candidate(facts(mbps=3)))                          # 4K output of Shrinkarr
        self.assertFalse(media.force_candidate(facts(codec="h264", mbps=60)))           # goes the normal way
        self.assertFalse(media.force_candidate(facts(mbps=60, minutes=3)))              # too short to measure

    def test_mark(self):
        self.assertTrue(media.reencoded_by_us({"format": {"tags": {"SHRINKARR": "hevc_qsv q19 + eac3"}}}))
        self.assertTrue(media.reencoded_by_us({"format": {"tags": {"shrinkarr": "hevc_qsv q17 vmaf 95.4"}}}))
        self.assertFalse(media.reencoded_by_us({"format": {"tags": {"SHRINKARR": "video copy + eac3"}}}))
        self.assertFalse(media.reencoded_by_us({"format": {"tags": {"title": "x"}}}))


class Search(unittest.TestCase):
    """Walks next_q the way pick_quality does, with a made-up VMAF per quality value."""

    def run_search(self, vmaf_of, target=95.0, start=19, lo=13, hi=24):
        tried = {}
        q = media.next_q(tried, target, start, lo, hi)
        while q is not None:
            tried[q] = vmaf_of(q)
            q = media.next_q(tried, target, start, lo, hi)
        return media.best_q(tried, target), tried

    def test_goes_coarser_while_target_holds(self):
        best, tried = self.run_search(lambda q: 100 - (q - 13) * 0.9)  # 4K WEB-DL like: q19 94.6
        self.assertEqual(best, 17)
        self.assertEqual(sorted(tried), [17, 19])
        best, tried = self.run_search(lambda q: 99 - (q - 19) * 0.6)  # easy: every value up to max holds
        self.assertEqual(best, 23)
        self.assertEqual(sorted(tried), [19, 21, 23])

    def test_goes_finer_until_target(self):
        best, tried = self.run_search(lambda q: 97.7 - (q - 15) * 0.7)  # remux like: q15 97.7, q19 94.9
        self.assertEqual(best, 17)
        best, tried = self.run_search(lambda q: 92 + (19 - q) * 0.4)    # grainy dark HDR: never reaches 95
        self.assertIsNone(best)
        self.assertEqual(min(tried), 13)

    def test_force_range(self):
        self.assertEqual(media.force_range("qsv"), (19, 13, 24))


class Memory(unittest.TestCase):
    def test_threads_fit_in_memory(self):
        real = media.mem_available
        try:
            media.mem_available = lambda: 1_950_000_000  # what a 2 GB container reports: 4K gets one thread
            self.assertEqual(media.vmaf_threads(3840, 2160), 1)
            media.mem_available = lambda: 1 << 30      # too little: still try with one
            self.assertEqual(media.vmaf_threads(3840, 2160), 1)
            media.mem_available = lambda: 16 << 30     # plenty: limited by the CPUs (max 8)
            self.assertGreaterEqual(media.vmaf_threads(1920, 1080), 1)
            self.assertLessEqual(media.vmaf_threads(1920, 1080), 8)
        finally:
            media.mem_available = real


class Scale(unittest.TestCase):
    def test_1080p_model_scales_larger_pictures(self):
        self.assertEqual(media.vmaf_scale(3840, 2160), ",scale=1920:-2:flags=bicubic")
        self.assertEqual(media.vmaf_scale(3840, 1606), ",scale=1920:-2:flags=bicubic")
        self.assertEqual(media.vmaf_scale(1920, 1080), "")
        self.assertEqual(media.vmaf_scale(1920, 802), "")
        real = media.config.VMAF_MODEL
        try:
            media.config.VMAF_MODEL = "vmaf_4k_v0.6.1"
            self.assertEqual(media.vmaf_scale(3840, 2160), "")
        finally:
            media.config.VMAF_MODEL = real


class Outcome(unittest.TestCase):
    def test_no_target_only_counts_for_force(self):
        f = facts()
        outcomes = {("movie", 1): {"size": f["size"], "result": "no_target", "preset": "force", "size_after": None}}
        self.assertEqual(media.outcome(f, "force", outcomes, {"min_savings": 15}), {"result": "no_target"})
        self.assertIsNone(media.outcome(f, "balanced", outcomes, {"min_savings": 15}))
        self.assertIsNone(media.outcome({**f, "size": f["size"] + 1}, "force", outcomes, {"min_savings": 15}))

    def test_force_estimate(self):
        f = facts(mbps=24, size_gb=24.7)
        e = media.force_estimate(f, None, {"ratio": 0.15, "fps": 40})
        self.assertLess(e["size"], f["size"] * 0.35)
        self.assertTrue(e["sampled"])


if __name__ == "__main__":
    unittest.main()
