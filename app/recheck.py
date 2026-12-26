"""Checking files that were converted before the frames were counted, and repairing the damaged ones.

Until 1.0.11 only the duration was compared after a conversion. ffmpeg goes on after decoding errors, so with
the sound complete a file could be replaced by one with part of its picture missing. The original is usually
gone, but the new file shows it by itself: an ffmpeg that skips frames leaves holes in the times of the video
packets, or a picture that ends long before the sound. The index of the file already tells for nearly all of
them that there is no such hole (see mkvindex); only the others are read completely.

One file at a time, from start to finish: read it, repair it when it is damaged, report it, then the next.
What was found is stored with the job, so a restart goes on where it was. A conversion goes first.
"""
import asyncio
import json
import logging
import os
import time

import httpx
from fastapi import HTTPException

from . import arr, auto, config, db, media, mkvindex
from .i18n import tr
from .worker import WORKER, storage_ok

log = logging.getLogger("shrinkarr.recheck")

HOLE = 0.5            # seconds between two frames before it counts as a hole
SURE = 15.0           # seconds of holes from which a file is repaired without asking
CURRENT: dict = {}    # the job that is being checked, for the web UI
_proc: dict = {}
_task: asyncio.Task | None = None

# Converted video that was not checked yet. Audio-only jobs copy the picture, so there is nothing to check.
TODO = "status='done' AND checked IS NULL AND COALESCE(video, 1)=1"


# --- finding holes ---------------------------------------------------------------------

def _seconds(v) -> float:
    """A DURATION tag ("01:02:03.450000000") in seconds; 0 when there is none."""
    try:
        h, m, s = str(v).split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)
    except ValueError:
        return 0.0


def judge(times: list[float], audio_end: float, fps: float) -> dict:
    """What the times of the video packets say: ok, damaged, or doubt (shown, but never repaired by itself)."""
    times = sorted(times)
    step = 1 / fps if fps else 0.04
    end = times[-1] + step if times else 0.0
    holes = [(a, b - a - step) for a, b in zip([-step, *times], times) if b - a > max(HOLE, step * 4)]
    dur = max(end, audio_end)
    inside = sum(n for _, n in holes)
    # The sound of a healthy source can go on for minutes after the picture (padding, a longer dub).
    tail = max(0.0, audio_end - end)
    if tail <= max(60.0, dur * 0.02):
        tail = 0.0
    else:
        holes.append((end, tail))
    missing = inside + tail
    if not times or inside >= SURE or tail > dur * 0.15:
        state = "damaged"
    elif tail or inside > max(2.0, dur * 0.002):  # the same slack as media.frame_slack
        state = "doubt"  # the source can have been like that
    else:
        state = "ok"
    return {"state": state, "missing": round(missing, 1), "duration": round(dur, 1), "holes": len(holes),
            "first": round(max(0.0, holes[0][0]), 1) if holes else None}


async def packet_times(path: str, index: int) -> list[float]:
    """The time of every packet of a stream. Reads the whole file, but decodes nothing."""
    proc = await asyncio.create_subprocess_exec(
        config.FFPROBE, "-v", "error", "-select_streams", str(index), "-show_entries", "packet=pts_time",
        "-of", "csv=p=0", path, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    _proc["proc"] = proc
    times = []
    try:
        async for line in proc.stdout:
            try:
                times.append(float(line.split(b",")[0]))
            except ValueError:
                pass  # N/A
        if await proc.wait() != 0:
            raise RuntimeError("ffprobe failed")
    finally:
        _proc.clear()
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    return times


async def inspect(path: str) -> dict:
    p = await media.probe(path)
    if not media.mark_of(p):
        return {"state": "gone"}  # another version since
    if not media.reencoded_by_us(p):
        return {"state": "ok"}  # only the sound was converted; the picture is the original one
    vi = media.video_info(p)
    # Exactly DURATION: a tag like DURATION-eng was copied from the source and can be that of another cut.
    ends = [_seconds((a.get("tags") or {}).get("DURATION")) for a in media.streams(p, "audio")]
    # The longest track; without the tags the duration of the file, which subtitles can stretch.
    audio_end = max(ends, default=0) or (media.duration_of(p) if media.streams(p, "audio") else 0)
    try:
        times = await asyncio.to_thread(mkvindex.keyframes, path)
        if mkvindex.regular(times, audio_end):  # nearly every healthy file: done in a tenth of a second
            return {"state": "ok"}
    except mkvindex.NoIndex:
        pass
    return judge(await packet_times(path, vi["stream"]["index"]), audio_end, vi["fps"])


async def _where(j: dict) -> str | None:
    """Where the file of a job is now. None when Sonarr/Radarr have no such file any more."""
    if os.path.exists(j["path"]):
        return j["path"]
    if not storage_ok(j["path"]):
        raise ConnectionError(tr("kept_offline"))
    if not arr.configured("radarr" if j["kind"] == "movie" else "sonarr"):
        return None
    info = await arr.resolve_file(j["kind"], j["file_id"])
    path = arr.to_local(info["path"]) if info else None
    return path if path and os.path.exists(path) else None


# --- repairing -------------------------------------------------------------------------

async def repair(j: dict, res: dict) -> str:
    """Puts the kept original back and converts it again, or has Sonarr/Radarr search for a new copy.
    Returns what was done; raises when it could not be done, and then the file is still there."""
    from . import main
    path = await _where(j)
    if not path:
        raise RuntimeError(tr("gone"))
    playing = await arr.plex_playing()
    if playing and path in playing:
        raise RuntimeError(tr("recheck_watched"))
    if j["kept_path"] and os.path.exists(j["kept_path"]):
        try:
            await main.job_undo(j["id"])
        except HTTPException as e:
            raise RuntimeError(str(e.detail)) from e
        now = db.one("SELECT * FROM jobs WHERE id=?", (j["id"],))
        # Again with the frames counted: a fault of the graphics card goes away, a damaged original is reported.
        if not db.active_job_for(now["kind"], now["file_id"]):
            db.add_job(**{k: now[k] for k in ("kind", "arr_id", "file_id", "title", "subtitle", "path", "preset",
                                              "size_before", "est_size", "est_seconds", "force")})
            WORKER.wake.set()
        what = tr("recheck_restored")
    else:
        app = "radarr" if j["kind"] == "movie" else "sonarr"
        if not arr.configured(app):
            raise RuntimeError(f"{app} not configured")
        # By path, never by the stored id: that can belong to another file by now, and this deletes it.
        file_id = await arr.find_file(j["kind"], j["arr_id"], path)
        if not file_id:
            raise RuntimeError(tr("gone"))
        blocklisted = await arr.redownload(j["kind"], j["arr_id"], file_id)
        what = tr("redownload_blocklisted" if blocklisted else "redownload", app=app.capitalize())
        db.update_job(j["id"], status="redownload", stage="redownload", finished=time.time())
        asyncio.create_task(arr.LIB.refresh_item("movie" if j["kind"] == "movie" else "series", j["arr_id"]))
    db.update_job(j["id"], message=describe(res) + ". " + what)
    return what


def _clock(s: float) -> str:
    return f"{int(s // 3600)}:{int(s % 3600 // 60):02d}:{int(s % 60):02d}"


def describe(res: dict) -> str:
    return tr("recheck_missing", missing=_clock(res["missing"]), duration=_clock(res["duration"]),
              first=_clock(res["first"] or 0))


async def _report(j: dict, res: dict):
    if not db.get_settings()["notify_enabled"]:
        return
    name = f"{j['title']} – {j['subtitle']}" if j["subtitle"] else j["title"]
    done = res.get("action") or (tr("recheck_not_repaired", err=res["error"]) if res.get("error") else tr("recheck_look"))
    try:
        await auto.send(tr("recheck_subject", title=j["title"]), f"{name}\n{describe(res)}.\n{done}")
    except Exception:  # noqa: BLE001
        log.exception("Reporting %s failed", name)


async def fix(j: dict, res: dict) -> dict:
    """Repairs one file and stores how that went."""
    res = {k: v for k, v in res.items() if k not in ("action", "error")}
    try:
        res["action"] = await repair(j, res)
        res["state"] = "repaired"
        log.info("Repaired %s: %s", j["path"], res["action"])
    except (RuntimeError, OSError, httpx.HTTPError) as e:
        res["error"] = str(e) or type(e).__name__
        log.warning("Could not repair %s: %s", j["path"], res["error"])
    db.update_job(j["id"], check_result=json.dumps(res))
    return res


async def handle(j: dict, repair_it: bool):
    """One file from start to finish: check, repair, report."""
    path = await _where(j)
    try:
        res = await inspect(path) if path else {"state": "gone"}
    except RuntimeError as e:  # ffprobe can't read it
        if not on():
            return  # stopped halfway: not checked
        res = {"state": "unreadable", "error": str(e)}
    # Stored before repairing: after a restart in between it is on the list, and not deleted a second time.
    db.update_job(j["id"], checked=time.time(), check_result=json.dumps(res))
    if res["state"] == "damaged" and repair_it:
        res = await fix(j, res)
    if res["state"] in ("damaged", "doubt", "repaired"):
        log.warning("%s: %s", path, describe(res))
        await _report(j, res)


# --- the run -----------------------------------------------------------------------------

def on() -> bool:
    return bool(db.get_state("recheck_on"))


def start(repair_them: bool):
    global _task
    db.set_state("recheck_repair", repair_them)
    db.set_state("recheck_on", True)
    if _task is None or _task.done():
        _task = asyncio.create_task(run())


def stop():
    """The file that is being read is left for the next time; a repair that is running finishes."""
    db.set_state("recheck_on", False)
    if (proc := _proc.get("proc")) and proc.returncode is None:
        proc.kill()


def resume():
    """After a restart."""
    if on():
        start(bool(db.get_state("recheck_repair")))


async def run():
    while on():
        # Kept originals first (the one that goes soonest on top): those can be put back.
        j = db.one(f"SELECT * FROM jobs WHERE {TODO} ORDER BY kept_path IS NULL, kept_until, finished DESC LIMIT 1")
        if not j:
            db.set_state("recheck_on", False)
            log.info("All converted files were checked")
            break
        if WORKER.busy:
            await asyncio.sleep(5)
            continue
        CURRENT.update(id=j["id"], title=j["title"], subtitle=j["subtitle"])
        try:
            await handle(j, bool(db.get_state("recheck_repair")))
        except (ConnectionError, httpx.HTTPError) as e:  # storage or Sonarr/Radarr away: wait for it
            log.warning("The check waits: %s", e or type(e).__name__)
            await asyncio.sleep(60)
        except Exception as e:  # noqa: BLE001
            log.exception("Checking %s failed", j["path"])
            db.update_job(j["id"], checked=time.time(), check_result=json.dumps({"state": "unreadable", "error": str(e)}))
        finally:
            CURRENT.clear()


def _back(j: dict) -> bool:
    """Whether Sonarr/Radarr have a file again for something that was deleted and searched for."""
    it = arr.LIB.item("movie" if j["kind"] == "movie" else "series", j["arr_id"]) or {}
    return any(j["kind"] == "movie" or f["label"] == j["subtitle"] for f in it.get("files", []))


def overview() -> dict:
    items, counts = [], {}
    for j in db.q("SELECT id, kind, arr_id, title, subtitle, status, checked, check_result FROM jobs "
                  "WHERE check_result IS NOT NULL ORDER BY checked DESC"):
        res = json.loads(j["check_result"])
        counts[res["state"]] = counts.get(res["state"], 0) + 1
        if res["state"] in ("ok", "gone"):
            continue
        items.append({"id": j["id"], "title": j["title"], "subtitle": j["subtitle"], "checked": j["checked"], **res,
                      "text": describe(res) if "missing" in res else "",
                      "back": _back(j) if j["status"] == "redownload" else None})
    return {"running": on(), "repair": bool(db.get_state("recheck_repair", True)), "current": dict(CURRENT) or None,
            "waiting": on() and WORKER.busy and not CURRENT,
            "todo": db.one(f"SELECT COUNT(*) AS n FROM jobs WHERE {TODO}")["n"],
            "done": sum(counts.values()), "counts": counts, "items": items}
