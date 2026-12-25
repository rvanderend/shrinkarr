"""ffprobe, estimates, and building and running ffmpeg commands."""
import asyncio
import json
import os
import re
import statistics
import time
from contextlib import suppress
from pathlib import Path

from . import config, db, encoders
from .i18n import tr

# Codecs that are already efficient: never re-encode.
EFFICIENT = {"hevc", "av1", "vp9", "vvc"}
MKV_SUBS = {"subrip", "ass", "ssa", "hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "webvtt", "text"}
CONVERT_SUBS = {"mov_text": "srt"}

CODEC_FACTOR = {"h264": 1.0, "mpeg2video": 0.6, "vc1": 0.75, "mpeg4": 0.8}
COPY_SPEED = 90e6  # bytes/s from /work to the media storage


# --- normalising what Sonarr/Radarr report ---------------------------------

def norm_codec(raw: str) -> str:
    r = (raw or "").lower().replace("-", "").replace(".", "")
    if r in ("x265", "h265", "hevc"):
        return "hevc"
    if r in ("x264", "h264", "avc"):
        return "h264"
    if r in ("av1", "vp9", "vvc"):
        return r
    if r in ("mpeg2", "mpeg2video"):
        return "mpeg2video"
    if r in ("vc1", "wmv3", "wmv", "vc-1"):
        return "vc1"
    if r in ("xvid", "divx", "mpeg4", "mpeg4part2"):
        return "mpeg4"
    return r or "unknown"


CODEC_LABEL = {"hevc": "HEVC", "h264": "H.264", "av1": "AV1", "vp9": "VP9", "vvc": "VVC",
               "mpeg2video": "MPEG-2", "vc1": "VC-1", "mpeg4": "MPEG-4"}


def bucket(width: int, height: int) -> str:
    if width >= 3200 or height >= 1800:
        return "2160p"
    if width >= 1700 or height >= 1000:
        return "1080p"
    if width >= 1200 or height >= 700:
        return "720p"
    return "sd"


def parse_runtime(s: str) -> float:
    try:
        parts = [float(p) for p in (s or "").split(":")]
    except ValueError:
        return 0.0
    sec = 0.0
    for p in parts:
        sec = sec * 60 + p
    return sec


def file_facts(mi: dict, size: int) -> dict:
    """Facts about a file from the mediaInfo of Sonarr/Radarr."""
    mi = mi or {}
    w, h = 0, 0
    m = re.match(r"(\d+)x(\d+)", mi.get("resolution") or "")
    if m:
        w, h = int(m.group(1)), int(m.group(2))
    dur = parse_runtime(mi.get("runTime", ""))
    fps = float(mi.get("videoFps") or 0) or 24.0
    codec = norm_codec(mi.get("videoCodec", ""))
    abr = float(mi.get("audioBitrate") or 0)
    acodec = mi.get("audioCodec") or ""
    vbr = float(mi.get("videoBitrate") or 0)
    if dur > 0:
        total_br = size * 8 / dur
        if vbr <= 0 or vbr > total_br:
            # No (reliable) video bitrate: total minus audio (or ~12% for audio and subtitles)
            vbr = total_br - abr * max(1, int(mi.get("audioStreamCount") or 1)) if abr else total_br * 0.88
            vbr = max(vbr, total_br * 0.3)
    hdr = mi.get("videoDynamicRangeType") or mi.get("videoDynamicRange") or ""
    return {
        "codec": codec,
        "codecLabel": CODEC_LABEL.get(codec, codec.upper()),
        "width": w, "height": h,
        "bucket": bucket(w, h) if w else "1080p",
        "duration": dur, "fps": fps,
        "vbr": vbr,
        "bitDepth": int(mi.get("videoBitDepth") or 8),
        "hdr": hdr,
        "audio": mi.get("audioLanguages") or "",
        "audioCodec": acodec,
        "audioChannels": mi.get("audioChannels") or 0,
        "audioBitrate": abr,
        "dts": acodec.upper().startswith("DTS"),
        "subs": mi.get("subtitles") or "",
        "efficient": codec in EFFICIENT,
    }


# --- DTS -> E-AC3 ------------------------------------------------------------------

# Channel layouts ffmpeg's eac3 encoder takes as they are; anything else is downmixed.
EAC3_LAYOUTS = {"mono", "stereo", "2.1", "3.0", "3.0(back)", "3.1", "4.0", "4.1", "quad", "quad(side)",
                "5.0", "5.0(side)", "5.1", "5.1(side)"}


def audio_work(f: dict, s: dict | None = None) -> bool:
    """Whether the audio of a file (as Sonarr/Radarr report it) should be converted."""
    s = s or db.get_settings()
    return bool(s.get("dts_to_eac3") and f.get("dts"))


def needs_work(f: dict, s: dict | None = None) -> bool:
    """Whether a file has anything to do: video to re-encode, or audio to convert."""
    return not f["efficient"] or audio_work(f, s)


def outcome(f: dict, preset: str, outcomes: dict, s: dict | None = None) -> dict | None:
    """Why an earlier attempt on this very file means it isn't worth trying again: damaged, or too little
    gain with this preset (at the current minimum). None if it is."""
    o = outcomes.get((f["kind"], f["fileId"]))
    if not o or o["size"] != f["size"]:
        return None  # never tried, or another file since
    if o["result"] == "damaged":
        return {"result": "damaged"}
    if o["result"] == "no_target":
        return {"result": "no_target"} if preset == "force" else None
    if o["preset"] != preset or not o["size_after"]:
        return None
    pct = (1 - o["size_after"] / f["size"]) * 100
    if pct >= (s or db.get_settings())["min_savings"]:
        return None
    return {"result": "no_gain", "pct": round(pct)}


def eac3_rate(channels: int) -> int:
    ch = min(int(channels or 2), 6)
    return config.EAC3_BITRATE[1] if ch <= 1 else config.EAC3_BITRATE[2] if ch == 2 else config.EAC3_BITRATE[6]


def audio_saving(f: dict) -> float:
    """Rough number of bytes saved by converting the (main) DTS track. Sonarr/Radarr only report that one."""
    label = (f.get("audioCodec") or "").upper()
    src = float(f.get("audioBitrate") or 0)
    if "MA" in label or "X" in label.replace("DTS", ""):
        src = max(src, 3_500_000)  # lossless: Sonarr/Radarr often report only the core, or nothing
    elif src <= 0:
        src = 1_509_000
    try:
        ch = 6 if float(f.get("audioChannels") or 0) > 2 else 2
    except ValueError:
        ch = 6
    return max(src - eac3_rate(ch), 0) * f["duration"] / 8


# --- estimate model ------------------------------------------------------------

class Model:
    """Ratio of new to old video size and the encode speed, learned from earlier conversions."""

    def __init__(self, encoder: str = "qsv"):
        self.encoder = encoder
        self.ratio: dict[tuple, float] = {}
        self.fps: dict[str, float] = {}
        obs = db.observations(encoder)
        groups: dict[tuple, list] = {}
        fpsg: dict[str, list] = {}
        for o in obs:
            if o["ratio"]:
                groups.setdefault((o["preset"], o["bucket"], o["codec"]), []).append(o["ratio"])
                groups.setdefault((o["preset"], o["bucket"], "*"), []).append(o["ratio"])
            if o["fps"]:
                fpsg.setdefault(o["bucket"], []).append(o["fps"])
        self.ratio = {k: statistics.median(v[:30]) for k, v in groups.items()}
        self.fps = {k: statistics.median(v[:30]) for k, v in fpsg.items()}
        self.count = len(obs)

    def base_ratio(self, preset: str, bkt: str, codec: str) -> float:
        for key in ((preset, bkt, codec), (preset, bkt, "*")):
            if key in self.ratio:
                return self.ratio[key]
        return config.PRESETS[preset]["ratio"] * CODEC_FACTOR.get(codec, 0.9)

    def enc_fps(self, bkt: str) -> float:
        return self.fps.get(bkt, encoders.DEFAULT_FPS.get(self.encoder, encoders.DEFAULT_FPS["qsv"])[bkt])


def estimate(f: dict, size: int, preset: str, model: Model, sample: dict | None = None) -> dict:
    """Estimated size and conversion time of one file."""
    audio = audio_work(f)
    if f["duration"] <= 0 or not needs_work(f):
        return {"size": size, "seconds": 0, "convertible": False}
    abytes = audio_saving(f) if audio else 0
    if f["efficient"]:
        # Only the audio: the video is copied. Mostly reading and writing the file.
        new_size = int(max(size - abytes, size * 0.5))
        return {"size": new_size, "seconds": (size + new_size) / COPY_SPEED + f["duration"] / 100,
                "convertible": True, "ratio": 1.0, "sampled": False, "audioOnly": True}
    p = config.PRESETS[preset]
    vbytes = min(f["vbr"] * f["duration"] / 8, size * 0.97)
    if sample:
        ratio, fps = sample["ratio"], sample["fps"]
    else:
        ratio, fps = model.base_ratio(preset, f["bucket"], f["codec"]), model.enc_fps(f["bucket"])
        # A source with few bits per pixel has less to gain.
        pixels = max(f["width"] * f["height"], 1) * f["fps"]
        src_bpp = f["vbr"] / pixels if f["width"] else 0.15
        if src_bpp > 0:
            out_bpp = max(src_bpp * ratio, min(src_bpp * 0.85, p["floor_bpp"]))
            ratio = out_bpp / src_bpp
    new_size = int(max(size - vbytes + vbytes * ratio - abytes, size * 0.05))
    seconds = f["duration"] * f["fps"] / max(fps, 1) + new_size / COPY_SPEED
    return {"size": new_size, "seconds": seconds, "convertible": True, "ratio": ratio, "sampled": bool(sample)}


# --- ffprobe ---------------------------------------------------------------

async def probe(path: str) -> dict:
    proc = await asyncio.create_subprocess_exec(
        config.FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {err.decode(errors='replace').strip()[-300:]}")
    return json.loads(out)


CC_POINTS = [(i + 0.5) / 12 for i in range(12)]


async def has_captions(path: str, p: dict) -> bool:
    """Whether the video stream carries closed captions. Only decoded frames tell: the `closed_captions` field
    of a plain ffprobe is always 0. Looks at a few frames at points spread over the file
    (decoding is what takes the time: about 0.4 s per point at 4K)."""
    dur, v = duration_of(p), streams(p, "video")[0]
    points = ",".join(f"{dur * x:.2f}%+#8" for x in CC_POINTS) if dur else "%+#200"
    proc = await asyncio.create_subprocess_exec(
        config.FFPROBE, "-v", "error", "-threads", "0", "-select_streams", str(v["index"]), "-read_intervals", points,
        "-show_entries", "frame_side_data=side_data_type", "-of", "csv", path,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), 600)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError("ffprobe took too long to look for closed captions") from None
    return b"Closed Captions" in out


async def count_packets(path: str, index: int, proc_holder: dict | None = None) -> int:
    """Exact number of packets of a stream. Reads the whole file, but decodes nothing."""
    proc = await asyncio.create_subprocess_exec(
        config.FFPROBE, "-v", "error", "-select_streams", str(index), "-count_packets",
        "-show_entries", "stream=nb_read_packets", "-of", "json", path,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    if proc_holder is not None:
        proc_holder["proc"] = proc
    out, err = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {err.decode(errors='replace').strip()[-300:]}")
    found = json.loads(out).get("streams") or [{}]
    return int(found[0].get("nb_read_packets") or 0)


def frame_slack(fps: float, want: float) -> float:
    """How many frames may be missing: a cut-off start or a scratch is no reason to refuse a file."""
    return max(2 * fps, want * 0.002)


async def missing_frames(path: str, p: dict, got: int, proc_holder: dict | None = None) -> tuple[int, int] | None:
    """(frames, frames expected) when the new version lacks part of the picture, else None.

    ffmpeg goes on after decoding errors and still exits with 0; with the sound complete the duration is right
    too, while the picture stands still. The expected number comes from the tags or the frame rate; only
    when that doesn't match, the frames of the source are counted.
    """
    vi = video_info(p)
    v = vi["stream"]
    nf = str(tag(v, "NUMBER_OF_FRAMES") or "")
    guess = int(nf) if nf.isdigit() and int(nf) else duration_of(p) * vi["fps"]

    def slack(want: float) -> float:
        return frame_slack(vi["fps"], want)

    if abs(got - guess) <= slack(guess):
        return None
    want = await count_packets(path, v["index"], proc_holder)
    if got >= want - slack(want):
        return None
    if vi["interlaced"] and abs(got - want / 2) <= slack(want / 2):
        return None  # one packet per field, so two for every frame
    return got, want


ZERO_BLOCK = 1 << 20


def zero_blocks(path: str, samples: int | None = 64) -> tuple[int, int]:
    """Counts 1 MB blocks that hold only zero bytes: (empty, checked).

    Compressed video never has a whole MB of zeros; a file that does was never fully written
    (an unfinished download) or is damaged. `samples` blocks are read, spread over the file;
    None reads all of them.
    """
    n = -(-os.path.getsize(path) // ZERO_BLOCK)
    picks = range(n) if samples is None or samples >= n else \
        sorted({i * (n - 1) // (samples - 1) for i in range(samples)})
    empty = checked = 0
    with open(path, "rb") as f:
        for i in picks:
            f.seek(i * ZERO_BLOCK)
            b = f.read(ZERO_BLOCK)
            if b:
                checked += 1
                empty += not b.strip(b"\0")
    return empty, checked


def streams(p: dict, kind: str) -> list[dict]:
    res = [s for s in p.get("streams", []) if s.get("codec_type") == kind]
    if kind == "video":
        res = [s for s in res if not s.get("disposition", {}).get("attached_pic")]
    return res


def duration_of(p: dict) -> float:
    try:
        return float(p["format"]["duration"])
    except (KeyError, ValueError, TypeError):
        return 0.0


def tag(s: dict, name: str):
    tags = s.get("tags") or {}
    for k, v in tags.items():
        if k.upper() == name or k.upper().startswith(name + "-"):
            return v
    return None


def video_bytes(p: dict, size: int) -> float:
    """Size of the video stream in the source: from the mkvmerge tags, else from the bitrate."""
    v = streams(p, "video")[0]
    nb = tag(v, "NUMBER_OF_BYTES")
    if nb and str(nb).isdigit() and 0 < float(nb) < size:
        return float(nb)
    dur = duration_of(p)
    br = v.get("bit_rate") or tag(v, "BPS")
    if br and str(br).isdigit() and dur and 0 < float(br) * dur / 8 < size:
        return float(br) * dur / 8
    other = sum(float(s.get("bit_rate") or tag(s, "BPS") or 0) for s in streams(p, "audio")) * dur / 8
    return max(size - other, size * 0.5) if other else size * 0.88


def video_info(p: dict) -> dict:
    v = streams(p, "video")[0]
    pix = v.get("pix_fmt") or ""
    fr = v.get("avg_frame_rate") or v.get("r_frame_rate") or "24/1"
    try:
        n, d = fr.split("/")
        fps = float(n) / float(d) if float(d) else 24.0
    except ValueError:
        fps = 24.0
    return {
        "stream": v,
        "codec": v.get("codec_name", ""),
        "ten_bit": any(x in pix for x in ("10", "12")),
        "interlaced": v.get("field_order") in ("tt", "bb", "tb", "bt"),
        "width": int(v.get("width") or 0), "height": int(v.get("height") or 0),
        "fps": fps if 1 < fps < 200 else 24.0,
        "closed_captions": bool(v.get("closed_captions")),
        "pix_fmt": pix,
        "dv": dovi(v),
    }


def dovi(v: dict) -> dict | None:
    """Dolby Vision configuration of a video stream, or None."""
    for sd in v.get("side_data_list") or []:
        if "dv_profile" in sd:
            return {"profile": int(sd.get("dv_profile") or 0),
                    "compat": int(sd.get("dv_bl_signal_compatibility_id") or 0)}
    return None


def mark_of(p: dict) -> str | None:
    """The SHRINKARR tag Shrinkarr writes into every file it converted (`hevc_qsv q21 + eac3`, `video copy`)."""
    tags = (p.get("format") or {}).get("tags") or {}
    return next((v for k, v in tags.items() if k.upper() == "SHRINKARR"), None)


def reencoded_by_us(p: dict) -> bool:
    """Whether Shrinkarr itself encoded the video of this file. `video copy` means only the audio changed."""
    mark = mark_of(p)
    return bool(mark) and not mark.startswith("video copy")


# --- ffmpeg commands ------------------------------------------------------------

# --- audio languages ------------------------------------------------------------

# ISO 639-1 and 639-2/T codes -> 639-2/B, the form Matroska uses ("nl"/"nld" -> "dut").
LANG_ALIASES = {
    "en": "eng", "nl": "dut", "nld": "dut", "de": "ger", "deu": "ger", "fr": "fre", "fra": "fre",
    "es": "spa", "it": "ita", "pt": "por", "sv": "swe", "da": "dan", "no": "nor", "nb": "nob", "nn": "nno",
    "fi": "fin", "pl": "pol", "cs": "cze", "ces": "cze", "sk": "slo", "slk": "slo", "hu": "hun",
    "ro": "rum", "ron": "rum", "el": "gre", "ell": "gre", "tr": "tur", "ru": "rus", "uk": "ukr",
    "ja": "jpn", "ko": "kor", "zh": "chi", "zho": "chi", "ar": "ara", "he": "heb", "hi": "hin",
    "th": "tha", "vi": "vie", "id": "ind", "ms": "may", "msa": "may", "is": "ice", "isl": "ice",
    "sq": "alb", "sqi": "alb", "hy": "arm", "hye": "arm", "ka": "geo", "kat": "geo", "mk": "mac",
    "mkd": "mac", "my": "bur", "mya": "bur", "fa": "per", "fas": "per", "eu": "baq", "eus": "baq",
    "cy": "wel", "cym": "wel", "bo": "tib", "bod": "tib", "hr": "hrv", "sr": "srp", "sl": "slv",
    "bg": "bul", "et": "est", "lv": "lav", "lt": "lit", "ca": "cat", "gl": "glg", "ga": "gle",
}
UNKNOWN_LANGS = {"", "und", "unk", "mis", "mul", "zxx", "unknown"}


def track_label(s: dict) -> str:
    """'dut "Flemish"' for messages."""
    lang = norm_lang(tag(s, "LANGUAGE")) or "?"
    title = tag(s, "TITLE")
    return f'{lang} "{title}"' if title else lang


def norm_lang(code) -> str:
    c = str(code or "").strip().lower().split("-")[0].split("_")[0]
    return LANG_ALIASES.get(c, c)


def track_lang(s: dict) -> str:
    """Language of a stream, "" if unknown. An MKV written by ffmpeg has no tag where the source said "und"."""
    lang = norm_lang(tag(s, "LANGUAGE"))
    return "" if lang in UNKNOWN_LANGS else lang


def audio_rules(s: dict) -> dict:
    """The language rules from the settings, normalised. No languages = keep every track."""
    keep = [norm_lang(x) for x in s.get("audio_keep_languages") or [] if norm_lang(x)]
    words = [str(w).strip().lower() for w in s.get("audio_drop_words") or [] if str(w).strip()]
    return {"keep": list(dict.fromkeys(keep)), "drop_words": words}


def select_audio(audio: list[dict], rules: dict | None) -> list[dict]:
    """The audio tracks to keep, in their original order.

    - Tracks in a wanted language are kept, unless a drop word is in their title.
    - A wanted language that would end up without a track keeps its tracks with a drop word after all
      (a Flemish track when there is no Dutch one), and then the tracks without a language (they may well
      be that language).
    - If nothing would be left, every track is kept: a file never loses all its audio.
    """
    if not rules or not rules.get("keep") or not audio:
        return list(audio)
    keep, words = rules["keep"], rules.get("drop_words") or []

    def lang(s):
        return norm_lang(tag(s, "LANGUAGE"))

    def dropped_word(s):
        title = (tag(s, "TITLE") or "").lower()
        return any(re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])", title) for w in words)

    chosen = [s for s in audio if lang(s) in keep and not dropped_word(s)]
    for code in keep:
        if not any(lang(s) == code for s in chosen):
            chosen += [s for s in audio if lang(s) == code]
    if any(not any(lang(s) == code for s in chosen) for code in keep):
        unknown = [s for s in audio if lang(s) in UNKNOWN_LANGS]
        chosen += [s for s in unknown if not dropped_word(s)] or unknown
    if not chosen:
        return list(audio)
    ids = {id(s) for s in chosen}
    return [s for s in audio if id(s) in ids]


def plan_streams(p: dict, dts: bool = False, rules: dict | None = None) -> dict:
    """Which streams to keep. Subtitles MKV doesn't support block the conversion.

    With `dts`, the positions (among the kept audio streams) of DTS tracks to convert to E-AC3 are in
    "convert". With language `rules`, unwanted audio tracks are left out ("dropped").
    """
    subs, unsupported = [], []
    for s in streams(p, "subtitle"):
        c = s.get("codec_name", "")
        if c in MKV_SUBS or c in CONVERT_SUBS:
            subs.append(s)
        else:
            unsupported.append(c or "unknown")
    all_audio = streams(p, "audio")
    audio = select_audio(all_audio, rules)
    kept = {id(s) for s in audio}
    return {
        "audio": audio,
        "dropped": [s for s in all_audio if id(s) not in kept],
        "convert": [i for i, s in enumerate(audio) if dts and s.get("codec_name") == "dts"],
        "subs": subs,
        "attachments": [s for s in p.get("streams", []) if s.get("codec_type") == "attachment"],
        "unsupported_subs": unsupported,
    }


STAT_TAGS = ["BPS", "NUMBER_OF_BYTES", "NUMBER_OF_FRAMES", "DURATION", "_STATISTICS_TAGS",
             "_STATISTICS_WRITING_APP", "_STATISTICS_WRITING_DATE_UTC"]


DTS_RE = re.compile(r"\bDTS(?:[-: ]?(?:HD|MA|HRA|ES|X)\b)*(?:\s*\+\s*DTS[-: ]?X\b)?", re.I)


def eac3_args(i: int, s: dict) -> list[str]:
    """ffmpeg options to turn output audio stream i (a DTS track `s` of the source) into E-AC3."""
    ch = int(s.get("channels") or 2)
    out_ch = ch if s.get("channel_layout") in EAC3_LAYOUTS and ch <= 6 else (6 if ch > 2 else 2)
    args = [f"-c:a:{i}", "eac3", f"-b:a:{i}", str(eac3_rate(out_ch))]
    if out_ch != ch or s.get("channel_layout") not in EAC3_LAYOUTS:
        args += [f"-ac:a:{i}", str(out_ch)]
    title = tag(s, "TITLE")
    if title and DTS_RE.search(title):
        # "7.1 DTS-X English" -> "5.1 E-AC3 English": keep the rest (language, commentary, ...)
        title = DTS_RE.sub("E-AC3", title)
        if out_ch != ch:
            title = re.sub(r"\b[67]\.[01]\b", "5.1" if out_ch == 6 else f"{out_ch}.0", title)
        args += [f"-metadata:s:a:{i}", f"title={title}"]
    for t_ in STAT_TAGS:
        for suffix in ("", "-eng"):
            args += [f"-metadata:s:a:{i}", f"{t_}{suffix}="]
    return args


def disposition(s: dict, default: bool = False) -> str:
    """The flags of a stream (default, forced, comment, ...) as a value for -disposition."""
    flags = [k for k, on in (s.get("disposition") or {}).items() if on]
    if default and "default" not in flags:
        flags.append("default")
    return "+".join(flags) or "0"


def build_cmd(p: dict, src: str, dst: str, enc: dict, quality: int, hw: bool, *, ss: float | None = None,
              t: float | None = None, video_only: bool = False, cc_srt: str | None = None,
              dts: bool = False, audio_only: bool = False, rules: dict | None = None, note: str = "",
              fine: bool = False) -> list[str]:
    """ffmpeg command for a conversion. `fine` times the frames in milliseconds instead of steps of one frame,
    which makes ffmpeg drop frames when the frame rate varies. `dts` also converts DTS tracks to E-AC3; `audio_only` copies the
    video and only converts those. `rules` leaves out audio tracks in unwanted languages. `note` goes into
    the SHRINKARR tag after the quality value (the VMAF of a forced job)."""
    vi = video_info(p)
    plan = plan_streams(p, dts, rules)
    cmd = [config.FFMPEG, "-hide_banner", "-nostdin", "-y", "-nostats", "-progress", "pipe:1"]
    if not audio_only:
        cmd += encoders.init_args(enc)
    if hw and not audio_only:
        cmd += encoders.decode_args(enc, vi)
    if ss is not None:
        cmd += ["-ss", f"{ss:.2f}"]
    if t is not None:
        cmd += ["-t", f"{t:.2f}"]
    cmd += ["-i", src]
    if cc_srt:
        cmd += ["-i", cc_srt]

    cmd += ["-map", f"0:{vi['stream']['index']}"]
    if not video_only:
        for s in plan["audio"]:
            cmd += ["-map", f"0:{s['index']}"]
        for s in plan["subs"]:
            cmd += ["-map", f"0:{s['index']}"]
        if cc_srt:
            cmd += ["-map", "1:0"]
        for s in plan["attachments"]:
            cmd += ["-map", f"0:{s['index']}"]
        cmd += ["-map_metadata", "0", "-map_chapters", "0"]
    cmd += ["-c", "copy"]
    v = vi["stream"]
    if not audio_only:
        cmd += encoders.encode_args(enc, vi, hw, quality)
        if fine:
            cmd += ["-fps_mode", "vfr", "-enc_time_base", "1:1000"]
        for opt, key in (("-color_primaries", "color_primaries"), ("-color_trc", "color_transfer"),
                         ("-colorspace", "color_space")):
            val = v.get(key)
            if val and val not in ("unknown", "reserved"):
                cmd += [opt, val]
    if not video_only:
        for i, s in enumerate(plan["subs"]):
            if s.get("codec_name") in CONVERT_SUBS:
                cmd += [f"-c:s:{i}", CONVERT_SUBS[s["codec_name"]]]
        if cc_srt:
            i = len(plan["subs"])
            lang = tag(v, "LANGUAGE") or "eng"
            cmd += [f"-c:s:{i}", "srt", f"-metadata:s:s:{i}", f"language={lang}",
                    f"-metadata:s:s:{i}", "title=Closed captions", f"-disposition:s:{i}", "0"]
        for i in plan["convert"]:
            cmd += eac3_args(i, plan["audio"][i])
        # Name the flags of every track: when none is the default, ffmpeg makes the first one the default by
        # itself, and players then show subtitles nobody asked for.
        # The default track was left out: make the first kept track the default.
        new_default = any(s.get("disposition", {}).get("default") for s in plan["dropped"]) \
            and not any(s.get("disposition", {}).get("default") for s in plan["audio"])
        for i, s in enumerate(plan["audio"]):
            cmd += [f"-disposition:a:{i}", disposition(s, default=new_default and i == 0)]
        for i, s in enumerate(plan["subs"]):
            cmd += [f"-disposition:s:{i}", disposition(s)]
        if not audio_only:
            # The statistics tags of the old video stream are wrong now: drop them.
            for t_ in STAT_TAGS:
                for suffix in ("", "-eng"):
                    cmd += ["-metadata:s:v:0", f"{t_}{suffix}="]
        mark = "video copy" if audio_only else f"{encoders.codec_name(enc)} q{quality}" + (f" {note}" if note else "")
        cmd += ["-metadata", f"SHRINKARR={mark}" + (" + eac3" if plan["convert"] else "")
                + (f" - {len(plan['dropped'])} audio" if plan["dropped"] else "")]
    cmd += ["-max_muxing_queue_size", "9999", "-f", "matroska", dst]
    return cmd


class FFmpegError(RuntimeError):
    def __init__(self, msg: str, log: str):
        super().__init__(msg)
        self.log = log


def _progress_marks(block: dict) -> tuple[int, int, int]:
    """(frame, out_time_us, total_size) of a -progress block; "N/A" counts as 0."""
    def num(k):
        try:
            return int(block.get(k) or 0)
        except ValueError:
            return 0
    return num("frame"), num("out_time_us"), num("total_size")


async def run_ffmpeg(cmd: list[str], on_progress=None, proc_holder: dict | None = None,
                     stall_timeout: float | None = None) -> dict:
    """Runs ffmpeg; returns the last progress values and the tail of stderr.

    ffmpeg is killed when frames, time and output size all stay the same for `stall_timeout` seconds
    (default config.FFMPEG_STALL_TIMEOUT, 0 = never): a hanging decoder (seen with h264_qsv on some
    files) keeps ffmpeg alive without output, so neither an exit code nor an error ever comes.
    """
    if stall_timeout is None:
        stall_timeout = config.FFMPEG_STALL_TIMEOUT
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE)
    if proc_holder is not None:
        proc_holder["proc"] = proc
    tail: list[str] = []
    marks = (0, 0, 0)
    last_move = time.monotonic()
    stalled = False

    async def watchdog():
        nonlocal stalled
        while proc.returncode is None:
            await asyncio.sleep(min(10.0, stall_timeout / 4))
            if proc.returncode is None and time.monotonic() - last_move > stall_timeout:
                stalled = True
                with suppress(ProcessLookupError):
                    proc.kill()  # SIGKILL: a decoder stuck in a loop doesn't react to SIGTERM
                return

    async def read_err():
        async for line in proc.stderr:
            tail.append(line.decode(errors="replace").rstrip())
            if len(tail) > 80:
                del tail[:20]

    err_task = asyncio.create_task(read_err())
    dog = asyncio.create_task(watchdog()) if stall_timeout > 0 else None
    block: dict = {}
    last: dict = {}
    async for raw in proc.stdout:
        line = raw.decode(errors="replace").strip()
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        block[k] = v
        if k == "progress":
            now_marks = _progress_marks(block)
            if any(n > o for n, o in zip(now_marks, marks)):
                marks, last_move = now_marks, time.monotonic()
            last = dict(block)
            if on_progress:
                await on_progress(last)
            block = {}
    await proc.wait()
    await err_task
    if dog:
        dog.cancel()
    log = "\n".join(tail[-40:])
    if stalled:
        raise FFmpegError(tr("ffmpeg_stalled", minutes=f"{stall_timeout / 60:g}"), log)
    if proc.returncode != 0:
        lines = [ln for ln in tail if ln and not ln.startswith(("libva info", "  "))]
        raise FFmpegError(lines[-1] if lines else f"ffmpeg exited with code {proc.returncode}", log)
    # "video:1234KiB audio:..." from the summary
    m = None
    for ln in reversed(tail):
        m = re.search(r"video:\s*([\d.]+)\s*(KiB|kB)", ln)
        if m:
            break
    last["video_bytes"] = float(m.group(1)) * 1024 if m else None
    last["log"] = log
    return last


def parse_progress(pr: dict) -> tuple[float, float, float, int, int]:
    """(seconds, fps, speed, bytes, frames) from a -progress block."""
    us = pr.get("out_time_us") or pr.get("out_time_ms") or "0"
    try:
        sec = max(int(us), 0) / 1e6
    except ValueError:
        sec = 0.0

    def fl(x):
        try:
            return float(str(x).rstrip("x"))
        except ValueError:
            return 0.0
    try:
        size = int(pr.get("total_size") or 0)
    except ValueError:
        size = 0
    return sec, fl(pr.get("fps")), fl(pr.get("speed")), size, int(fl(pr.get("frame")))


async def extract_cc(src: str, dst: str, workdir: Path, on_progress=None, proc_holder: dict | None = None) -> bool:
    """Extracts closed captions (EIA-608 in the video stream) as SRT. False if there is no text in them;
    raises FFmpegError when it fails."""
    link = workdir / f"cc-src{Path(src).suffix}"
    try:
        link.unlink(missing_ok=True)
        link.symlink_to(src)
        # The picture goes to nowhere, but its frame count shows that ffmpeg is still moving: there can be
        # minutes without a caption.
        cmd = [config.FFMPEG, "-hide_banner", "-nostdin", "-y", "-nostats", "-progress", "pipe:1",
               "-f", "lavfi", "-i", f"movie={link}[out0+subcc]", "-map", "0:s", "-c:s", "srt", dst,
               "-map", "0:v", "-c:v", "copy", "-f", "null", "-"]
        await run_ffmpeg(cmd, on_progress, proc_holder)
        return os.path.exists(dst) and os.path.getsize(dst) > 0
    finally:
        link.unlink(missing_ok=True)


# --- test encode for an accurate estimate --------------------------------------

# One test encode at a time: they share WORK_DIR/sample, which sample() empties afterwards.
SAMPLE_LOCK = asyncio.Lock()


async def sample(path: str, preset: str, enc: dict, segments: int = 3, seg_len: float = 12.0) -> dict:
    """Encodes a few fragments and measures the video size ratio and the speed."""
    async with SAMPLE_LOCK:
        p = await probe(path)
        vi = video_info(p)
        dur = duration_of(p)
        if dur < seg_len * 2:
            raise RuntimeError("The file is too short for a test encode")
        q = config.PRESETS[preset]["q"][enc["encoder"]]
        tmp = config.WORK_DIR / "sample"
        tmp.mkdir(parents=True, exist_ok=True)
        src_total = enc_total = 0.0
        fps_list = []
        points = [dur * (i + 1) / (segments + 1) for i in range(segments)]
        hw = encoders.can_hw_decode(enc, vi)
        for ss in points:
            ref = tmp / "ref.mkv"
            out = tmp / "enc.mkv"
            await _cut(path, vi, ss, seg_len, ref)
            rp = await probe(str(ref))
            start = time.monotonic()
            try:
                res = await run_ffmpeg(build_cmd(rp, str(ref), str(out), enc, q, hw, video_only=True))
            except FFmpegError:
                if not hw:
                    raise
                hw = False
                start = time.monotonic()
                res = await run_ffmpeg(build_cmd(rp, str(ref), str(out), enc, q, False, video_only=True))
            elapsed = time.monotonic() - start
            src_total += ref.stat().st_size
            enc_total += out.stat().st_size
            frames = float(res.get("frame") or 0)
            reported = float(res.get("fps") or 0)  # ffmpeg leaves out the start-up time
            if reported > 0:
                fps_list.append(reported)
            elif frames and elapsed:
                fps_list.append(frames / elapsed)
        for f in tmp.iterdir():
            f.unlink(missing_ok=True)
        ratio = enc_total / src_total if src_total else 1.0
        fps = statistics.median(fps_list) if fps_list else \
            encoders.DEFAULT_FPS[enc["encoder"]][bucket(vi["width"], vi["height"])]
        return {"ratio": ratio, "fps": fps, "bucket": bucket(vi["width"], vi["height"]), "codec": vi["codec"],
                "hw": hw}


# --- Shrink anyway: video that is already efficient, re-encoded to a VMAF target ---------------------

# Video bits per pixel per frame from which a file in an efficient codec is worth a look. Measured on one
# library: HEVC encodes at 1080p mostly 0.06-0.10, 4K WEB-DL 0.12-0.13, 4K remux ~0.30, 1080p downscales
# of UHD discs 0.3-0.5. What Shrinkarr writes itself stays well below (4K ~0.02, 1080p ~0.10 with High).
FORCE_MIN_BPP = {"2160p": 0.10, "1080p": 0.15, "720p": 0.18, "sd": 0.20}
FORCE_MIN_DURATION = 300   # seconds; the measurement needs room for its fragments
FORCE_STEP = 2             # quality steps tried during the measurement
FORCE_ROUGH_RATIO = 0.3    # video ratio for the queue estimate before anything was measured


def bpp(f: dict) -> float:
    pixels = f["width"] * f["height"] * f["fps"]
    return f["vbr"] / pixels if pixels else 0.0


def force_candidate(f: dict) -> bool:
    """Efficient video with a bitrate that leaves room: a remux, an untouched 4K stream, a rich downscale."""
    return (f["efficient"] and f["duration"] >= FORCE_MIN_DURATION and f["width"] > 0
            and bpp(f) >= FORCE_MIN_BPP.get(f["bucket"], 0.15))


def force_estimate(f: dict, model: "Model", sample: dict | None) -> dict:
    """Size and time of a forced job: from the quality measurement, or a rough guess before it."""
    vbytes = min(f["vbr"] * f["duration"] / 8, f["size"] * 0.97)
    ratio = sample["ratio"] if sample else FORCE_ROUGH_RATIO
    fps = (sample or {}).get("fps") or model.enc_fps(f["bucket"])
    new_size = int(max(f["size"] - vbytes + vbytes * ratio, f["size"] * 0.05))
    seconds = f["duration"] * f["fps"] / max(fps, 1) + new_size / COPY_SPEED
    return {"size": new_size, "seconds": seconds, "convertible": True, "ratio": ratio, "sampled": bool(sample)}


def force_range(encoder: str) -> tuple[int, int, int]:
    """(start, finest, coarsest) quality value for the measurement: start at High, at most three steps
    finer, and never coarser than Maximum savings."""
    start = config.PRESETS["high"]["q"][encoder]
    return start, start - 3 * FORCE_STEP, config.PRESETS["max"]["q"][encoder]


def next_q(tried: dict[int, float], target: float, start: int, lo: int, hi: int) -> int | None:
    """The next quality value to measure, or None when the answer is known. `tried` maps q -> the lowest
    VMAF of the fragments. Coarser while the target is reached, finer while it isn't."""
    if not tried:
        return start
    ok = [q for q, v in tried.items() if v >= target]
    bad = [q for q, v in tried.items() if v < target]
    if ok:
        q = max(ok) + FORCE_STEP
        if q > hi or any(b <= q for b in bad):
            return None
        return q
    q = min(bad) - FORCE_STEP
    return q if q >= lo else None


def best_q(tried: dict[int, float], target: float) -> int | None:
    """The coarsest (smallest file) quality value that reached the target."""
    ok = [q for q, v in tried.items() if v >= target]
    return max(ok) if ok else None


_vmaf_bin: dict = {}


async def vmaf_ffmpeg() -> str | None:
    """The ffmpeg used for VMAF: FFMPEG_VMAF, else FFMPEG if it has libvmaf. Checked once per start."""
    if "bin" not in _vmaf_bin:
        _vmaf_bin["bin"] = None
        for b in [x for x in (config.FFMPEG_VMAF, config.FFMPEG) if x]:
            try:
                proc = await asyncio.create_subprocess_exec(b, "-hide_banner", "-filters",
                                                            stdout=asyncio.subprocess.PIPE,
                                                            stderr=asyncio.subprocess.DEVNULL)
                out, _ = await asyncio.wait_for(proc.communicate(), timeout=20)
            except (OSError, asyncio.TimeoutError):
                continue
            if b" libvmaf " in out:
                _vmaf_bin["bin"] = b
                break
    return _vmaf_bin["bin"]


def mem_available() -> int:
    """Bytes of memory available (MemAvailable; inside an LXC container lxcfs reports the container's)."""
    with suppress(OSError, ValueError):
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    return 4 << 30


def vmaf_threads(width: int, height: int, vmaf_px: int | None = None) -> int:
    """libvmaf threads that fit in memory. Measured at 3840x2160 10-bit with one decoder thread per input:
    ~0.8 GB plus ~0.28 GB per libvmaf thread (4 threads peaked at 1.9 GB and were killed in a 2 GB LXC).
    `vmaf_px`: the size libvmaf works at when the pictures are scaled down first."""
    px = max(width * height, 1)
    base, per = px * 100, (vmaf_px or px) * 35
    fit = int((mem_available() * 0.7 - base) // per)
    return max(1, min(fit, os.cpu_count() or 2, 8))


def vmaf_scale(width: int, height: int) -> str:
    """vmaf_v0.6.1 models a 1080p screen; above that, both pictures are scaled to 1920 wide first, as the
    model is meant to be used (and as the presets were calibrated). Measured on 10 s fragments of a 4K remux,
    the model at native 4K came out 3-4 points lower than at 1080p or than vmaf_4k_v0.6.1 at 4K, so no
    quality value reached the target. The 4K model (VMAF_MODEL=vmaf_4k_v0.6.1) runs at native size."""
    if config.VMAF_MODEL.startswith("vmaf_4k") or (width <= 1920 and height <= 1080):
        return ""
    return ",scale=1920:-2:flags=bicubic"


async def vmaf_score(ref: Path, dist: Path, proc_holder: dict | None = None) -> float:
    """Mean VMAF of `dist` against `ref`, frame by frame. A fragment cut with -c copy has timestamps that
    don't match its encode, so both are numbered from 0 (setpts=N/FRAME_RATE/TB) instead of matched on time.
    One decoder thread per input keeps the memory down: at 4K each decoder thread holds frames of ~25 MB."""
    log = dist.with_suffix(".vmaf.json")
    v = streams(await probe(str(ref)), "video")[0]
    w, h = int(v.get("width") or 1920), int(v.get("height") or 1080)
    sc = vmaf_scale(w, h)
    threads = vmaf_threads(w, h, 1920 * h * 1920 // max(w, 1) if sc else None)
    graph = (f"[0:v]setpts=N/FRAME_RATE/TB{sc}[d];[1:v]setpts=N/FRAME_RATE/TB{sc}[r];[d][r]libvmaf="
             f"model=version={config.VMAF_MODEL}:n_threads={threads}:log_fmt=json:log_path={log}")
    cmd = [await vmaf_ffmpeg() or config.FFMPEG, "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
           "-nostats", "-progress", "pipe:1", "-threads", "1", "-i", str(dist), "-threads", "1", "-i", str(ref),
           "-filter_threads", "1", "-lavfi", graph, "-f", "null", "-"]
    try:
        # Through run_ffmpeg, so a measurement that hangs is stopped too and Cancel reaches it.
        await run_ffmpeg(cmd, proc_holder=proc_holder)
        return float(json.loads(log.read_text())["pooled_metrics"]["vmaf"]["mean"])
    finally:
        log.unlink(missing_ok=True)


async def _cut(path: str, vi: dict, ss: float, seg_len: float, dst: Path):
    """A fragment of the video stream, copied without re-encoding."""
    cmd = [config.FFMPEG, "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-ss", f"{ss:.2f}",
           "-t", f"{seg_len}", "-i", path, "-map", f"0:{vi['stream']['index']}", "-c", "copy",
           "-f", "matroska", str(dst)]
    proc = await asyncio.create_subprocess_exec(*cmd, stderr=asyncio.subprocess.PIPE)
    _, err = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(err.decode(errors="replace")[-300:])


async def pick_quality(path: str, enc: dict, target: float, prefix: Path, segments: int = 3,
                       seg_len: float = 10.0, proc_holder: dict | None = None, check=None) -> dict:
    """Finds the coarsest quality value whose encode of a few fragments still reaches `target` VMAF on
    every fragment. Returns {"q", "vmaf", "ratio", "fps", "tried"}; q is None when even the finest value
    tried stays below the target. Files are written as <prefix>*, and removed afterwards."""
    p = await probe(path)
    vi = video_info(p)
    dur = duration_of(p)
    if dur < seg_len * (segments + 1):
        raise RuntimeError("The file is too short for a quality measurement")
    prefix.parent.mkdir(parents=True, exist_ok=True)
    start, lo, hi = force_range(enc["encoder"])
    refs = [Path(f"{prefix}ref{i}.mkv") for i in range(segments)]
    out = Path(f"{prefix}enc.mkv")
    tried: dict[int, float] = {}
    sizes: dict[int, float] = {}
    fps_list: list[float] = []
    try:
        for i, ref in enumerate(refs):
            await _cut(path, vi, dur * (i + 1) / (segments + 1), seg_len, ref)
        src_total = sum(r.stat().st_size for r in refs)
        q = next_q(tried, target, start, lo, hi)
        while q is not None:
            worst, enc_total = 101.0, 0.0
            for ref in refs:
                if check:
                    check()
                rp = await probe(str(ref))
                res = await run_ffmpeg(build_cmd(rp, str(ref), str(out), enc, q, False, video_only=True),
                                       proc_holder=proc_holder)
                if res.get("fps"):
                    with suppress(ValueError):
                        fps_list.append(float(res["fps"]))
                enc_total += out.stat().st_size
                worst = min(worst, await vmaf_score(ref, out, proc_holder))
                if worst < target:
                    break  # this value doesn't make it; the other fragments won't change that
            tried[q] = round(worst, 2)
            if worst >= target:
                sizes[q] = enc_total / src_total if src_total else 1.0
            q = next_q(tried, target, start, lo, hi)
    finally:
        for f in [*refs, out]:
            f.unlink(missing_ok=True)
    best = best_q(tried, target)
    fps = statistics.median(fps_list) if fps_list else 0.0
    return {"q": best, "vmaf": tried.get(best), "ratio": sizes.get(best), "fps": fps, "tried": tried}
