"""What has to survive a conversion: the whole picture, the track flags and the closed captions.

Run with: python -m unittest discover tests
The tests with real clips need ffmpeg with libx264 and libx265; without it they are skipped.
"""
import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from app import arr, config, media

CPU = {"encoder": "cpu", "device": "", "label": "CPU"}


def _has_encoders() -> bool:
    if not shutil.which(config.FFMPEG) or not shutil.which(config.FFPROBE):
        return False
    out = subprocess.run([config.FFMPEG, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    return "libx264" in out and "libx265" in out


FFMPEG = _has_encoders()


def source(field_order="progressive", tags=None, dur="100.0"):
    return {"format": {"duration": dur}, "streams": [
        {"index": 0, "codec_type": "video", "codec_name": "h264", "avg_frame_rate": "25/1",
         "field_order": field_order, "tags": tags or {}}]}


class Frames(unittest.TestCase):
    def check(self, got, packets, **kw):
        count = mock.AsyncMock(return_value=packets)
        with mock.patch.object(media, "count_packets", count):
            return asyncio.run(media.missing_frames("x.mkv", source(**kw), got)), count.await_count

    def test_right_number_needs_no_counting(self):
        self.assertEqual(self.check(2495, None), (None, 0))
        self.assertEqual(self.check(2400, None, tags={"NUMBER_OF_FRAMES-eng": "2400"}), (None, 0))

    def test_missing(self):
        self.assertEqual(self.check(1000, 2500), ((1000, 2500), 1))

    def test_wrong_estimate_is_settled_by_counting(self):
        self.assertEqual(self.check(2000, 2000), (None, 1))                                    # variable frame rate
        self.assertEqual(self.check(2500, 2500, tags={"NUMBER_OF_FRAMES": "9000"}), (None, 1))  # stale tag

    def test_one_packet_per_field(self):
        self.assertEqual(self.check(2000, 4000, field_order="tt"), (None, 1))
        self.assertEqual(self.check(2000, 4000), ((2000, 4000), 1))
        self.assertEqual(self.check(1000, 4000, field_order="tt"), ((1000, 4000), 1))


class Flags(unittest.TestCase):
    def cmd(self, rules=None, *streams):
        p = {"format": {"duration": "10"}, "streams": [
            {"index": 0, "codec_type": "video", "codec_name": "h264"}, *streams]}
        c = media.build_cmd(p, "a", "b", CPU, 23, False, rules=rules)
        return {c[i]: c[i + 1] for i in range(len(c)) if c[i].startswith("-disposition")}

    def test_every_track_keeps_its_own(self):
        got = self.cmd(None,
                       {"index": 1, "codec_type": "audio", "codec_name": "aac", "disposition": {"default": 1}},
                       {"index": 2, "codec_type": "audio", "codec_name": "aac", "disposition": {"comment": 1}},
                       {"index": 3, "codec_type": "subtitle", "codec_name": "subrip", "disposition": {"default": 0}},
                       {"index": 4, "codec_type": "subtitle", "codec_name": "subrip",
                        "disposition": {"default": 1, "forced": 1}})
        self.assertEqual(got, {"-disposition:a:0": "default", "-disposition:a:1": "comment",
                               "-disposition:s:0": "0", "-disposition:s:1": "default+forced"})

    def test_default_audio_left_out(self):
        got = self.cmd({"keep": ["dut"], "drop_words": []},
                       {"index": 1, "codec_type": "audio", "codec_name": "aac", "disposition": {"default": 1},
                        "tags": {"language": "eng"}},
                       {"index": 2, "codec_type": "audio", "codec_name": "aac", "disposition": {"original": 1},
                        "tags": {"language": "dut"}})
        self.assertEqual(got, {"-disposition:a:0": "original+default"})


class PlexPlaying(unittest.TestCase):
    def playing(self, sessions, items):
        def answer(req):
            if req.url.path == "/status/sessions":
                return httpx.Response(200, json={"MediaContainer": {"Metadata": sessions}})
            item = items.get(req.url.path.rsplit("/", 1)[1])
            if isinstance(item, Exception):
                raise item
            return httpx.Response(200, json={"MediaContainer": {"Metadata": [item]}}) if item else httpx.Response(404)
        settings = {**config.DEFAULT_SETTINGS, "plex_url": "http://plex", "plex_token": "x"}

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as c:
                with mock.patch.object(arr, "plex_client", lambda: c), \
                        mock.patch.object(arr.db, "get_settings", lambda: settings):
                    return await arr.plex_playing()
        return asyncio.run(go())

    def test_direct_play_and_transcoding(self):
        direct = {"ratingKey": "1", "Media": [{"Part": [{"file": "/m/a.mkv"}]}]}
        transcode = {"ratingKey": "2", "Media": [{"Part": [{"decision": "transcode"}]}]}
        item = {"Media": [{"Part": [{"file": "/m/b.mkv"}]}, {"Part": [{"file": "/m/b 4K.mkv"}]}]}
        self.assertEqual(self.playing([direct, transcode], {"2": item}), {"/m/a.mkv", "/m/b.mkv", "/m/b 4K.mkv"})

    def test_unknown_item_and_live_tv(self):
        direct = {"ratingKey": "1", "Media": [{"Part": [{"file": "/m/a.mkv"}]}]}
        self.assertEqual(self.playing([{"ratingKey": "9"}, {"ratingKey": "/livetv/x"}, direct], {}), {"/m/a.mkv"})
        self.assertIsNone(self.playing([{"ratingKey": "9"}], {"9": httpx.ConnectError("gone")}))


# --- with real clips ------------------------------------------------------------

def ff(*args):
    subprocess.run([config.FFMPEG, "-hide_banner", "-v", "error", "-y", *map(str, args)], check=True)


def caption_clip(d: Path, dst: Path, text: bool):
    """H.264 with EIA-608 captions in the stream, as broadcasts have them; without text only the padding."""
    def parity(b):
        return b | (0x80 if bin(b).count("1") % 2 == 0 else 0)
    pairs = {}
    if text:
        for start, line in ((25, "HELLO WORLD "), (100, "SECOND LINE ")):
            codes = [(0x14, 0x20)] * 2 + [(0x14, 0x70)] * 2 \
                + [(ord(line[i]), ord(line[i + 1])) for i in range(0, len(line), 2)] + [(0x14, 0x2F)] * 2
            pairs.update({start + i: c for i, c in enumerate(codes)})
        pairs[180] = pairs[181] = (0x14, 0x2C)
    ff("-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=10", "-c:v", "libx264", "-preset", "ultrafast", "-bf", "0",
       "-x264-params", "aud=1:slices=1:threads=1", d / "raw.h264")
    out = bytearray()
    units = [u for u in re.split(b"(?=\x00\x00\x00\x01\x09)", (d / "raw.h264").read_bytes()) if u]
    for n, unit in enumerate(units):
        a, b = pairs.get(n, (0, 0))
        data = b"\xb5\x00\x31GA94" + bytes([3, 0xC1, 0xFF, 0xFC, parity(a), parity(b), 0xFF])
        sei = re.sub(rb"\x00\x00(?=[\x00-\x03])", b"\x00\x00\x03", bytes([6, 4, len(data)]) + data + b"\x80")
        out += unit[:6] + b"\x00\x00\x00\x01" + sei + unit[6:]
    (d / "cc.h264").write_bytes(out)
    ff("-r", "25", "-i", d / "cc.h264", "-c", "copy", dst)


@unittest.skipUnless(FFMPEG, "needs ffmpeg with libx264 and libx265")
class Clips(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)

    def captions(self, path):
        async def go():
            dst = self.d / "out.srt"
            found = await media.has_captions(str(path), await media.probe(str(path)))
            return found, found and await media.extract_cc(str(path), str(dst), self.d), dst
        return asyncio.run(go())

    def test_captions(self):
        caption_clip(self.d, self.d / "text.mkv", True)
        found, text, srt = self.captions(self.d / "text.mkv")
        self.assertTrue(found and text)
        self.assertIn("SECOND LINE", srt.read_text())

    def test_captions_without_text(self):
        caption_clip(self.d, self.d / "empty.mkv", False)
        self.assertEqual(self.captions(self.d / "empty.mkv")[:2], (True, False))

    def test_no_captions(self):
        ff("-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=2", "-c:v", "libx264", self.d / "none.mkv")
        self.assertFalse(self.captions(self.d / "none.mkv")[0])

    def convert(self, src):
        async def go():
            p = await media.probe(str(src))
            res = await media.run_ffmpeg(media.build_cmd(p, str(src), str(self.d / "new.mkv"), CPU, 30, False))
            short = await media.missing_frames(str(src), p, media.parse_progress(res)[4])
            return short, await media.probe(str(self.d / "new.mkv"))
        return asyncio.run(go())

    def test_no_subtitle_becomes_the_default(self):
        (self.d / "a.srt").write_text("1\n00:00:00,100 --> 00:00:01,000\nHi\n")
        ff("-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=2", "-i", self.d / "a.srt", "-i", self.d / "a.srt",
           "-map", 0, "-map", 1, "-map", 2, "-c:v", "libx264", "-disposition:s:0", "0", "-disposition:s:1", "forced",
           self.d / "subs.mkv")
        short, out = self.convert(self.d / "subs.mkv")
        self.assertIsNone(short)
        flags = [(s["disposition"]["default"], s["disposition"]["forced"]) for s in media.streams(out, "subtitle")]
        self.assertEqual(flags, [(0, 0), (0, 1)])

    def test_damaged_picture_with_complete_sound(self):
        ff("-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=20", "-f", "lavfi", "-i", "sine=d=20", "-c:v", "libx264",
           "-preset", "ultrafast", "-b:v", "4M", "-g", "50", "-c:a", "aac", self.d / "good.mkv")
        self.assertIsNone(self.convert(self.d / "good.mkv")[0])
        ff("-i", self.d / "good.mkv", "-c", "copy", "-bsf:v", "noise=amount='if(gt(n,200),3,0)'", self.d / "bad.mkv")
        short, out = self.convert(self.d / "bad.mkv")
        self.assertLess(abs(media.duration_of(out) - 20), 2)  # the duration alone doesn't show it
        self.assertEqual(short[1], 500)
        self.assertLess(short[0], 450)


if __name__ == "__main__":
    unittest.main()
