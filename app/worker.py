"""The queue: one job at a time on the GPU.

`stage` is stored as a code (analyze, encode, verify, ...); the web UI translates it.
"""
import asyncio
import errno
import json
import logging
import os
import shutil
import time
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path

from . import arr, config, db, encoders, media, naming
from .i18n import tr

log = logging.getLogger("shrinkarr.worker")

CANCEL_GRACE = 10  # seconds ffmpeg gets to stop after SIGTERM when a job is cancelled


class Skip(Exception):
    """Not an error, but the original stays (for example too little gain)."""

    def __init__(self, msg: str, size_after: int | None = None, result: str = "no_gain"):
        super().__init__(msg)
        self.size_after = size_after  # too little gain: the size of the new version (forced: as measured)
        self.result = result          # no_target: a forced job can't reach the VMAF target


class Damaged(Exception):
    """The source file is damaged: failed, with a button in the history to download it again."""


class Cancelled(Exception):
    pass


def _between(a: str, b: str) -> bool:
    now = datetime.now().strftime("%H:%M")
    return a <= now < b if a <= b else (now >= a or now < b)


def in_window(s: dict) -> bool:
    return not s["window_enabled"] or _between(s["window_start"], s["window_end"])


def eligible(job: dict, s: dict) -> bool:
    """Manual jobs may always start; automatic ones only inside their window and after the delay."""
    if job.get("source") != "auto":
        return True
    return (job.get("not_before") or 0) <= time.time() and _between(s["auto_window_start"], s["auto_window_end"])


def _opens(a: str, b: str, t: float) -> float | None:
    """The first moment from t on that lies in the time window a–b (local time); None if it never opens."""
    if a == b:
        return None
    d = datetime.fromtimestamp(t)
    now = d.strftime("%H:%M")
    if (a <= now < b) if a < b else (now >= a or now < b):
        return t
    start = d.replace(hour=int(a[:2]), minute=int(a[3:]), second=0, microsecond=0)
    return (start if start > d else start + timedelta(days=1)).timestamp()


def _can_start(job: dict, s: dict, t: float, bypass: bool) -> float | None:
    """When this job may start, at t at the earliest: the same rules as eligible() and in_window()."""
    windows = [] if bypass or not s["window_enabled"] else [(s["window_start"], s["window_end"])]
    if job.get("source") == "auto":
        t = max(t, job.get("not_before") or 0)
        windows.append((s["auto_window_start"], s["auto_window_end"]))
    for _ in range(4):  # two windows: go back and forth until both are open
        at = t
        for a, b in windows:
            if (at := _opens(a, b, at)) is None:
                return None
        if at == t:
            return t
        t = at
    return None


def forecast(queue: list[dict], s: dict, until: float, bypass: bool = False) -> list[dict]:
    """The queue with the expected start of each job (starts), up to `until`. An estimate: it only knows the
    estimated durations and the time windows."""
    now = t = time.time()
    out, manual, automatic = [], [], []
    for j in queue:
        if j["status"] == "running":
            out.append({**j, "starts": j["started"] or now})
            t = now + (j["eta"] or (j["est_seconds"] or 0) * (1 - (j["progress"] or 0)))
        else:
            (automatic if j["source"] == "auto" else manual).append(j)
    if s["paused"]:
        return out
    while manual or automatic:
        # Manual jobs all have the same rules, so only the first one counts; the lowest position goes first.
        options = [(at, j["position"], j["id"], j) for j in (*manual[:1], *automatic)
                   if (at := _can_start(j, s, t, bypass)) is not None]
        if not options:
            break
        at, _, _, j = min(options, key=lambda o: o[:3])
        if at >= until:
            break
        (automatic if j["source"] == "auto" else manual).remove(j)
        out.append({**j, "starts": at})
        t = at + (j["est_seconds"] or 0)
    return out


PLEX_WAIT_MAX = 12 * 3600  # waiting longer than this for a viewer: skip after all
KEEP_DIR = ".shrinkarr-originals"


def keep_location(kind: str, src: str) -> Path:
    """Where to keep a replaced original: <root folder>/.shrinkarr-originals/<path below the root>.

    Sonarr, Radarr and Plex skip folders whose name starts with a dot.
    """
    app = "radarr" if kind == "movie" else "sonarr"
    for r in sorted(arr.LIB.roots.get(app, []), key=lambda r: -len(r["path"])):
        base = arr.to_local(r["path"]).rstrip("/")
        if src.startswith(base + "/"):
            return Path(base) / KEEP_DIR / src[len(base) + 1:]
    return Path(src).parent / KEEP_DIR / Path(src).name


def _has_entries(folder: str | Path) -> bool:
    try:
        with os.scandir(folder) as it:
            return any(it)
    except OSError:
        return False


def storage_ok(path: str) -> bool:
    """Is the media storage of this path there? An unmounted share leaves an empty mount point behind, or
    nothing at all: then a file that can't be found is not gone, only out of reach."""
    roots = {arr.to_local(r["path"]).rstrip("/") for rs in arr.LIB.roots.values() for r in rs}
    for base in sorted(roots, key=len, reverse=True):
        if base and path.startswith(base + "/"):
            return _has_entries(base)
    # Root folders not loaded (Sonarr/Radarr offline): look at the closest folder that exists.
    parent = folder = Path(path).parent
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    return folder == parent or _has_entries(folder)


def first_reachable(jobs: list[dict]) -> dict | None:
    """The first job whose storage is there (one look per folder: there can be hundreds of jobs)."""
    seen: dict[Path, bool] = {}
    for j in jobs:
        folder = Path(j["path"]).parent
        if folder not in seen:
            seen[folder] = storage_ok(j["path"])
        if seen[folder]:
            return j
    return None


def writable(folder: str | Path) -> bool:
    """Can Shrinkarr create files here? False on a read-only mount or without permission."""
    return os.access(folder, os.W_OK | os.X_OK)


def _keep(kind: str, src: str, before) -> Path:
    """Moves the original out of the way (a rename on the same file system: no copying).
    `before` is called with the new place just before the rename."""
    def move(dest: Path) -> Path:
        if dest.exists():
            dest = dest.with_name(f"{int(time.time())}.{dest.name}" if len(dest.name.encode()) < 240
                                  else f"{int(time.time())}{dest.suffix}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        before(dest)
        os.rename(src, dest)
        return dest
    try:
        return move(keep_location(kind, src))
    except OSError as e:
        if e.errno not in (errno.EXDEV, errno.EACCES, errno.EPERM, errno.EROFS):
            raise
        # The root folder is on another mount than this file, or not writable: keep it next to the file.
        return move(Path(src).parent / KEEP_DIR / Path(src).name)


def _stamp(path: str | Path) -> list | None:
    """Size and time of a file, to recognise it later; None when it isn't there."""
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    return [st.st_size, st.st_mtime]


def recover(job: dict) -> dict | None:
    """Sorts out a replacement that was cut off halfway, from what the job wrote down beforehand (`swap`).

    Returns the job fields when the new file is in place. Otherwise the original is back where it was, the
    temporary file is gone, and None is returned: the job can start again.
    """
    w = json.loads(job["swap"])
    src, final, tmp, kept = w["src"], w["final"], w["tmp"], w.get("kept")
    if w.get("new") and not os.path.exists(tmp) and _stamp(final) == w["new"]:
        if kept and not os.path.exists(kept):
            kept = None
        if final != src and not kept and _stamp(src) == w["old"]:
            os.unlink(src)
        return {**w["fields"], "kept_path": kept, "kept_until": time.time() + w["keep_days"] * 86400 if kept else None}
    if kept and _stamp(kept) == w["old"]:
        if os.path.exists(src):
            # Sonarr/Radarr put another file in its place. Keep both; the kept one goes when its time is up.
            log.warning("%s is there again; the original stays in %s", src, kept)
            db.update_job(job["id"], kept_path=kept, kept_until=time.time() + w["keep_days"] * 86400, orig_path=src)
        else:
            os.rename(kept, src)
            log.info("Put the original back: %s", src)
    Path(tmp).unlink(missing_ok=True)
    return None


async def update_arr(kind: str, arr_id: int, state: dict | None, final: Path) -> tuple[int | None, list[str]]:
    """After a replace: tell Sonarr/Radarr about the file. With `state` (the file got a new path) the new
    file is imported first and monitoring is checked after the rescan; see arr.repoint.
    Returns the id of the new file record (or None) and notes for the job message."""
    notes, new_id = [], None
    app_name = "Radarr" if kind == "movie" else "Sonarr"
    if state:
        try:
            new_id = await arr.repoint(kind, arr_id, state, str(final))
            if not new_id:
                notes.append(tr("repoint_failed", app=app_name, err=tr("repoint_nofile")))
        except Exception as e:  # noqa: BLE001
            notes.append(tr("repoint_failed", app=app_name, err=e))
    try:
        cmd = await arr.rescan(kind, arr_id)
        if state:
            await arr.wait_command(app_name.lower(), cmd)
            if n := await arr.restore_monitored(kind, state):
                log.warning("%s unmonitored %d item(s) after the new path of %s; monitored again", app_name, n, final)
                notes.append(tr("remonitored", app=app_name, n=n))
    except Exception as e:  # noqa: BLE001
        notes.append(tr("rescan_failed", app=app_name, err=e))
    return new_id, notes


class Worker:
    def __init__(self):
        self.wake = asyncio.Event()
        self.current: int | None = None
        self.next_up = False  # a job is running, or waits for a measurement to finish
        self.proc: dict = {}
        self.cancel_requested = False
        self.state = "idle"  # idle | running | paused | waiting | waiting_auto | waiting_storage | setup

    async def run(self):
        config.WORK_DIR.mkdir(parents=True, exist_ok=True)
        # Leftovers of a conversion that was cut off by a restart
        for f in config.WORK_DIR.glob("job-*"):
            f.unlink(missing_ok=True)
        while True:
            try:
                db.requeue_running()  # nothing runs here: a job whose end could not be stored (disk full)
                s = db.get_settings()
                queued = db.q("SELECT * FROM jobs WHERE status='queued' ORDER BY position")
                # Already replaced when the service stopped: finish those first, whatever the time or the pause.
                replaced = [j for j in queued if j["stage"] == "update"]
                if replaced and (job := await asyncio.to_thread(first_reachable, replaced)):
                    if job := self._still_queued(job):
                        self.state = "running"
                        await self.process(job)
                    continue
                ready = [j for j in queued if j["stage"] != "update" and eligible(j, s)]
                if not s["setup_done"]:
                    self.state = "setup"
                elif s["paused"]:
                    self.state = "paused"
                elif queued and not in_window(s) and not db.get_state("window_bypass"):
                    self.state = "waiting"
                elif ready:
                    if job := await asyncio.to_thread(first_reachable, ready):
                        # A quality measurement finishes first: together they can need more memory than there is,
                        # and Linux then kills one of them. No new measurement starts in the meantime.
                        self.next_up, self.state = True, "running"
                        try:
                            async with media.SAMPLE_LOCK:
                                # That, or disks that spin up, can take a while: cancelled or paused since?
                                if not db.get_settings()["paused"] and (job := self._still_queued(job)):
                                    await self.process(job)
                        finally:
                            self.next_up = False
                        continue
                    if self.state != "waiting_storage":
                        log.warning("The media storage is not available; the queue waits for it")
                    self.state = "waiting_storage"
                elif replaced:
                    self.state = "waiting_storage"
                elif queued:
                    self.state = "waiting_auto"  # only automatic jobs, outside their window
                else:
                    self.state = "idle"
                if self.state in ("idle", "waiting_auto") and db.get_state("window_bypass"):
                    db.set_state("window_bypass", False)  # "start now" lasts until there is nothing left to start
                self.wake.clear()
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=15)
                except asyncio.TimeoutError:
                    pass
            except Exception:  # noqa: BLE001
                log.exception("Error in the worker loop")
                await asyncio.sleep(10)

    @property
    def busy(self) -> bool:
        return self.next_up or self.current is not None

    @staticmethod
    def _still_queued(job: dict) -> dict | None:
        return db.one("SELECT * FROM jobs WHERE id=? AND status='queued'", (job["id"],))

    def cancel(self, job_id: int):
        if self.current == job_id:
            self.cancel_requested = True
            proc = self.proc.get("proc")
            if proc and proc.returncode is None:
                proc.terminate()
                # A decoder stuck in a loop ignores SIGTERM (#20); after a grace period ffmpeg gets SIGKILL.
                asyncio.get_running_loop().call_later(CANCEL_GRACE, self._kill, proc)

    @staticmethod
    def _kill(proc):
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()

    # --- one job --------------------------------------------------------------

    async def process(self, job: dict):
        jid = job["id"]
        self.current, self.cancel_requested, self.proc = jid, False, {}
        out = config.WORK_DIR / f"job-{jid}.mkv"
        cc = config.WORK_DIR / f"job-{jid}.cc.srt"
        if job.get("stage") == "update":
            return await self._resume(job)
        db.update_job(jid, status="running", stage="analyze", started=time.time(), progress=0,
                      message="", log="", finished=None, size_after=None)
        try:
            result = await self._process(job, out, cc)
            db.update_job(jid, status="done", stage="done", progress=1, finished=time.time(), eta=0, **result)
        except Cancelled:
            db.update_job(jid, status="cancelled", stage="cancelled", finished=time.time())
        except Skip as e:
            db.update_job(jid, status="skipped", stage="skipped", message=str(e), finished=time.time())
            if e.size_after or e.result == "no_target":
                # A forced job has its own outcome, apart from the presets.
                db.set_outcome({**job, "preset": "force"} if job.get("force") else job, e.result, e.size_after)
        except Damaged as e:
            db.update_job(jid, status="failed", stage="damaged", message=str(e), finished=time.time())
            db.set_outcome(job, "damaged")
        except media.FFmpegError as e:
            if self.cancel_requested:
                db.update_job(jid, status="cancelled", stage="cancelled", finished=time.time())
            else:
                db.update_job(jid, status="failed", stage="failed", message=str(e), log=e.log,
                              finished=time.time())
        except Exception as e:  # noqa: BLE001
            if self._swapping(jid):  # stopped between the original and the new version: sort that out first
                log.exception("Job %s stopped while replacing its file", jid)
                db.update_job(jid, status="queued", stage="update")
                return
            if self.cancel_requested:  # a VMAF measurement that was stopped
                db.update_job(jid, status="cancelled", stage="cancelled", finished=time.time())
                return
            log.exception("Job %s failed", jid)
            db.update_job(jid, status="failed", stage="failed", message=f"{type(e).__name__}: {e}",
                          finished=time.time())
        finally:
            for f in (out, cc):
                f.unlink(missing_ok=True)
            self.current = None
            self.proc = {}

    @staticmethod
    def _swapping(jid: int) -> bool:
        row = db.one("SELECT swap FROM jobs WHERE id=?", (jid,))
        return bool(row and row["swap"])

    async def _resume(self, job: dict):
        """Finishes a job that was cut off while or after its file was replaced: only Sonarr/Radarr and Plex
        are left. When the replacement had not happened yet, the job goes back into the queue."""
        jid = job["id"]
        if job.get("swap"):
            try:
                fields = await asyncio.to_thread(recover, job)
            except Exception as e:  # noqa: BLE001
                log.exception("Job %s was cut off while replacing its file, and that could not be sorted out", jid)
                db.update_job(jid, status="failed", stage="failed", message=f"{type(e).__name__}: {e}", finished=time.time())
                self.current = None
                return
            if not fields:
                db.update_job(jid, status="queued", stage="", swap=None)
                self.current = None
                return
            db.update_job(jid, stage="update", swap=None, **fields)
            job = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
        final = Path(job["path"])
        log.info("Job %s was cut off after replacing %s; finishing it", jid, final)
        db.update_job(jid, status="running", stage="update")
        result = {}
        try:
            state = None
            if job.get("orig_path") and job["orig_path"] != str(final) \
                    and arr.configured("radarr" if job["kind"] == "movie" else "sonarr"):
                state = await arr.file_state(job["kind"], job["arr_id"], job["file_id"])
            result = await self._update_apps(job, state, final, job["message"])
        except Exception:  # noqa: BLE001
            log.exception("Finishing job %s failed", jid)
        finally:
            self.current = None
        db.update_job(jid, status="done", stage="done", progress=1, finished=time.time(), eta=0, **result)

    async def _update_apps(self, job: dict, state: dict | None, final: Path, msg: str) -> dict:
        """Tells Sonarr/Radarr and Plex about the new file; returns the job fields this changes."""
        extra = {}
        new_id, notes = await update_arr(job["kind"], job["arr_id"], state, final)
        if new_id:
            extra["file_id"] = new_id
        try:
            if arr.plex_configured() and not await arr.plex_refresh(str(final)):
                notes.append(tr("plex_nomatch", path=str(Path(arr.to_plex(str(final))).parent)))
        except Exception as e:  # noqa: BLE001
            notes.append(tr("plex_failed", err=e))
        asyncio.create_task(self._refresh_later(job["kind"], job["arr_id"]))
        return {"message": msg + ("; " + "; ".join(notes) if notes else ""), **extra}

    def _check_cancel(self):
        if self.cancel_requested:
            raise Cancelled()

    async def _process(self, job: dict, out: Path, cc: Path) -> dict:
        jid = job["id"]
        preset = job["preset"] if job["preset"] in config.PRESETS else "balanced"
        enc = await encoders.resolve()
        q = config.PRESETS[preset]["q"][enc["encoder"]]

        # 1. Analyse: current path, codec, streams
        src = job["path"]
        if not os.path.exists(src):
            info = await arr.resolve_file(job["kind"], job["file_id"])
            if not info:
                raise Skip(tr("gone"))
            src = arr.to_local(info["path"])
            if not os.path.exists(src):
                raise Skip(tr("not_on_disk", path=src))
            db.update_job(jid, path=src)
        if db.one("SELECT 1 FROM broken WHERE kind=? AND file_id=? AND state!='replaced'", (job["kind"], job["file_id"])):
            raise Skip(tr("broken_skip"))
        # Check this before hours of GPU time: replacing would fail anyway.
        if not writable(Path(src).parent):
            raise Skip(tr("read_only", folder=Path(src).parent))
        st = os.stat(src)
        # A few seconds of reading instead of a whole conversion that fails the duration check.
        empty, checked = await asyncio.to_thread(media.zero_blocks, src)
        if empty:
            raise Damaged(tr("damaged", empty=empty, checked=checked))
        p = await media.probe(src)
        if not media.streams(p, "video"):
            raise Skip(tr("no_video"))
        if len(media.streams(p, "video")) > 1:
            # Only one is converted, and the first can be a still picture: the film itself would be gone.
            raise Skip(tr("many_videos", n=len(media.streams(p, "video"))))
        vi = media.video_info(p)
        dts = bool(db.get_settings()["dts_to_eac3"])
        rules = media.audio_rules(db.get_settings())
        plan = media.plan_streams(p, dts, rules)
        # Video already efficient: only the audio, if there is DTS to convert. A forced job re-encodes it anyway.
        force = bool(job.get("force")) and vi["codec"] in media.EFFICIENT
        audio_only = vi["codec"] in media.EFFICIENT and not force
        if audio_only and not plan["convert"]:
            raise Skip(tr("already", codec=vi["codec"].upper()))
        if force:
            # Never a second generation of our own encode.
            if media.reencoded_by_us(p):
                raise Skip(tr("force_ours"))
            # Dolby Vision is dropped when re-encoding. Profile 5 has no HDR10/SDR base layer: wrong colours.
            if vi["dv"] and vi["dv"]["compat"] == 0:
                raise Skip(tr("dv_no_base", profile=vi["dv"]["profile"]))
            if not await media.vmaf_ffmpeg():
                raise Skip(tr("force_no_vmaf"))
        if plan["unsupported_subs"]:
            raise Skip(tr("bad_subs", codecs=", ".join(plan["unsupported_subs"])))
        dur = media.duration_of(p)
        src_vbytes = media.video_bytes(p, st.st_size)
        if shutil.disk_usage(config.WORK_DIR).free < st.st_size * 1.1:
            raise RuntimeError(tr("no_space_work", path=config.WORK_DIR))
        db.update_job(jid, size_before=st.st_size)

        # 1b. Forced: measure which quality value reaches the VMAF target, before hours of encoding.
        note = ""
        if force:
            s = db.get_settings()
            target = float(s["force_vmaf"])
            db.update_job(jid, stage="measure", progress=0, eta=None)
            pick = await media.pick_quality(src, enc, target, config.WORK_DIR / f"job-{jid}-",
                                            proc_holder=self.proc, check=self._check_cancel)
            self._check_cancel()
            if pick["q"] is None:
                raise Skip(tr("force_no_target", target=target, q=min(pick["tried"])), result="no_target")
            q = pick["q"]
            est = int(st.st_size - src_vbytes + src_vbytes * pick["ratio"])
            est_pct = (1 - est / st.st_size) * 100
            if est_pct < s["min_savings"]:
                raise Skip(tr("force_little", pct=est_pct, min=s["min_savings"], vmaf=pick["vmaf"]), est)
            note = f"vmaf {pick['vmaf']:.1f}"
            db.update_job(jid, est_size=est)

        last_write = [0.0]

        async def on_progress(pr):
            if self.cancel_requested:  # cancelled just before this ffmpeg started
                self.cancel(jid)
            sec, fps, speed, size, frames = media.parse_progress(pr)
            # ffmpeg's time stops at the last packet of a stream that ends early (a subtitle track with one
            # line), while the frames keep counting.
            if frames / vi["fps"] > sec:
                sec, speed = frames / vi["fps"], fps / vi["fps"]
            now = time.monotonic()
            if now - last_write[0] < 1 and pr.get("progress") != "end":
                return
            last_write[0] = now
            frac = min(sec / dur, 1) if dur else 0
            eta = (dur - sec) / speed if speed > 0 else None
            db.update_job(jid, progress=frac, fps=fps, speed=speed, eta=eta, cur_size=size)

        # 2. Keep closed captions in the video stream as SRT
        self._check_cancel()
        cc_path, cc_empty = None, False
        if not audio_only and await media.has_captions(src, p):  # a copied video stream keeps its captions
            self._check_cancel()
            db.update_job(jid, stage="cc", progress=0)
            try:
                found = await media.extract_cc(src, str(cc), config.WORK_DIR, on_progress, self.proc)
            except media.FFmpegError as e:
                self._check_cancel()
                log.warning("Extracting closed captions from %s failed: %s", src, e)
                raise Skip(tr("cc_failed")) from e
            self._check_cancel()
            cc_path, cc_empty = (str(cc), False) if found else (None, True)

        # 3. Convert, and check that the whole picture came through
        db.update_job(jid, stage="encode", progress=0, cur_size=0, eta=None)
        hw = encoders.can_hw_decode(enc, vi) and not audio_only
        fine = False
        while True:
            self._check_cancel()
            started = time.monotonic()
            try:
                res = await media.run_ffmpeg(media.build_cmd(p, src, str(out), enc, q, hw, cc_srt=cc_path,
                                                             dts=dts, audio_only=audio_only, rules=rules, note=note, fine=fine),
                                             on_progress, self.proc)
                self._check_cancel()
                enc_seconds = time.monotonic() - started
                if audio_only:
                    break
                db.update_job(jid, stage="verify", eta=None)
                frames, dropped = media.parse_progress(res)[4], int(res.get("drop_frames") or 0)
                # Frames ffmpeg left out itself, because the frame rate of the file varies. Nothing is wrong
                # with the file; with finer timing they stay.
                if dropped > media.frame_slack(vi["fps"], frames):
                    if fine:
                        raise RuntimeError(tr("frames", got=frames, want=frames + dropped))
                    log.info("%s has a variable frame rate (%d frames dropped); again with finer timing", src, dropped)
                    fine = True
                    db.update_job(jid, stage="encode", progress=0)
                    continue
                short = await media.missing_frames(src, p, frames + dropped, self.proc)
                self._check_cancel()
                if not short:
                    break
                problem = tr("frames", got=short[0], want=short[1])
                if not hw:
                    if abs(short[0] * 2 - short[1]) <= media.frame_slack(vi["fps"], short[1]):
                        # Exactly half: more likely two packets per frame than damage, so no "delete and search again".
                        raise RuntimeError(problem)
                    raise Damaged(problem)
            except media.FFmpegError as e:
                self._check_cancel()
                if not hw:
                    raise
                problem = e
            log.warning("Hardware decoding failed (%s); trying again with software decoding", problem)
            db.update_job(jid, stage="encode_sw", progress=0)
            hw = False

        # 4. Verify
        db.update_job(jid, stage="verify", eta=None)
        op = await media.probe(str(out))
        new_size = out.stat().st_size
        ov = media.streams(op, "video")
        if not ov or ov[0].get("codec_name") != ("hevc" if not audio_only else vi["codec"]):
            raise RuntimeError(tr("no_hevc") if not audio_only else tr("video_changed"))
        oa = media.streams(op, "audio")
        n_audio, n_subs = len(oa), len(media.streams(op, "subtitle"))
        want_subs = len(plan["subs"]) + (1 if cc_path else 0)
        if n_audio != len(plan["audio"]):
            raise RuntimeError(tr("audio_count", got=n_audio, want=len(plan["audio"])))
        langs, got = [media.track_lang(s) for s in plan["audio"]], [media.track_lang(s) for s in oa]
        if got != langs:
            raise RuntimeError(tr("audio_langs", got=", ".join(x or "?" for x in got), want=", ".join(x or "?" for x in langs)))
        for i in plan["convert"]:
            want_ch = min(int(plan["audio"][i].get("channels") or 2), 6)
            if oa[i].get("codec_name") != "eac3" or int(oa[i].get("channels") or 0) not in (want_ch, 6 if want_ch > 2 else 2):
                raise RuntimeError(tr("audio_not_eac3", n=i + 1))
        if n_subs != want_subs:
            raise RuntimeError(tr("sub_count", got=n_subs, want=want_subs))
        odur = media.duration_of(op)
        if abs(odur - dur) > max(2.0, dur * 0.005):
            # The samples may have missed a small hole: now read the whole original.
            empty, checked = await asyncio.to_thread(media.zero_blocks, src, None)
            if empty:
                raise Damaged(tr("damaged", empty=empty, checked=checked))
            raise RuntimeError(tr("duration", got=odur, want=dur))

        # Learn for the next estimates
        bkt = media.bucket(vi["width"], vi["height"])
        fps = float(res.get("frame") or 0) / enc_seconds if enc_seconds else 0
        new_vbytes = res.get("video_bytes") or (new_size - (st.st_size - src_vbytes))
        ratio = new_vbytes / src_vbytes if src_vbytes else None
        pixels = max(vi["width"] * vi["height"], 1) * vi["fps"]
        src_bpp = src_vbytes * 8 / dur / pixels if dur else 0
        if not audio_only and not force:  # a forced job's quality value is not the preset's
            # Converted audio would skew the ratio: then only the size reported for the video stream counts.
            if plan["convert"] and not res.get("video_bytes"):
                ratio = None
            db.add_observation(preset, bkt, vi["codec"], ratio if src_bpp >= 0.08 else None,
                               fps if hw or enc["encoder"] == "cpu" else None, "job", enc["encoder"])

        s = db.get_settings()
        saved_pct = (1 - new_size / st.st_size) * 100
        # Converting only the audio is about playback, not space: the minimum savings don't apply.
        if not audio_only and saved_pct < s["min_savings"]:
            if saved_pct < 0:
                raise Skip(tr("grew", pct=-saved_pct), new_size)
            raise Skip(tr("too_little", pct=saved_pct, min=s["min_savings"]), new_size)

        # 5. Don't replace while someone is watching this file in Plex
        await self._wait_for_viewers(jid, src)

        # 6. Replace
        self._check_cancel()
        old = [st.st_size, st.st_mtime]
        if _stamp(src) != old:
            raise Skip(tr("changed"))
        folder = Path(src).parent
        stem = Path(src).stem
        if s["rename_codec"]:
            new = [oa[i] for i in plan["convert"]]
            stem = naming.new_stem(stem, video=not audio_only,
                                   dts=bool(new) and not any(a.get("codec_name") == "dts" for a in oa),
                                   channels=max((int(a.get("channels") or 2) for a in new), default=6))
            if stem != Path(src).stem and (folder / (stem + ".mkv")).exists():
                log.warning("%s already exists; keeping the old name", stem + ".mkv")
                stem = Path(src).stem
        final = folder / (stem + ".mkv")
        if final != Path(src) and final.exists():
            raise RuntimeError(tr("exists", name=final.name))
        # A new path: read what Sonarr/Radarr know about the file now, to tell them about the new one later.
        state = None
        if final != Path(src) and arr.configured("radarr" if job["kind"] == "movie" else "sonarr"):
            state = await arr.file_state(job["kind"], job["arr_id"], job["file_id"])
        if shutil.disk_usage(folder).free < new_size + 1e9:
            raise RuntimeError(tr("no_space_nas"))
        tmp = folder / f".{jid}.shrinkarr-tmp"  # short: the name of the film can be as long as a name may be
        keep_days = int(db.get_settings()["keep_days"] or 0)
        kept = None
        msg = tr("smaller", pct=saved_pct) + (tr("plus_vmaf", vmaf=pick["vmaf"], q=q) if force else "") + \
            (tr("plus_cc") if cc_path else tr("cc_empty") if cc_empty else "") + \
            (tr("plus_eac3", n=len(plan["convert"])) if plan["convert"] else "") + \
            (tr("plus_dropped", n=len(plan["dropped"]), list=", ".join(
                media.track_label(s) for s in plan["dropped"])) if plan["dropped"] else "") + \
            (tr("plus_renamed", name=final.name) if final.stem != Path(src).stem else "")
        # Written down before anything changes on the disk, so a restart at any moment can be sorted out.
        swap = {"src": src, "final": str(final), "tmp": str(tmp), "old": old, "keep_days": keep_days,
                "fields": {"path": str(final), "orig_path": src, "size_after": new_size, "message": msg,
                           "video": int(not audio_only),
                           # The frames were counted above: nothing left for the check of earlier conversions.
                           "checked": time.time(), "check_result": None}}

        def note_swap(kept_at: Path | None = None):
            if kept_at:
                swap["kept"] = str(kept_at)
            db.update_job(jid, swap=json.dumps(swap))

        db.update_job(jid, stage="replace", progress=0, swap=json.dumps(swap))
        try:
            await asyncio.to_thread(self._copy, out, tmp, jid, new_size)
            if tmp.stat().st_size != new_size:
                raise RuntimeError(tr("copy_incomplete"))
            os.chmod(tmp, st.st_mode & 0o777)
            swap["new"] = _stamp(tmp)
            note_swap()
            # Copying a big file takes minutes: look again whether someone is watching, and whether Sonarr or
            # Radarr put a better version in its place. From here to the rename nothing else runs in between.
            await self._wait_for_viewers(jid, src)
            self._check_cancel()
            if _stamp(src) != old:
                raise Skip(tr("changed"))
            if final != Path(src) and final.exists():
                raise RuntimeError(tr("exists", name=final.name))
            if keep_days > 0:
                kept = _keep(job["kind"], src, note_swap)
            os.replace(tmp, final)
        except BaseException:
            back = True
            # Clean up without hiding the real error (the folder may have become read-only, for example).
            with suppress(OSError):
                tmp.unlink(missing_ok=True)
            if kept and kept.exists() and not os.path.exists(src):
                try:
                    os.rename(kept, src)  # put the original back
                except OSError:
                    back = False
                    log.error("Could not put the original back: %s is still in %s", src, kept)
            if back:
                with suppress(Exception):
                    db.update_job(jid, swap=None)
            raise
        if final != Path(src) and not kept:
            try:
                Path(src).unlink(missing_ok=True)
            except OSError as e:
                log.warning("Could not remove the original %s: %s", src, e)
        log.info("Replaced: %s (%d -> %d bytes)%s", final, st.st_size, new_size, f"; original kept in {kept}" if kept else "")
        renamed = naming.rename_sidecars(Path(src), final) if final.stem != Path(src).stem else []

        # 7. Update Sonarr/Radarr and Plex
        # Stored before Sonarr/Radarr get to work, which can take minutes: after a restart in between, the kept
        # original would otherwise be forgotten. See _resume.
        db.update_job(jid, stage="update", swap=None, **swap["fields"],
                      renamed=json.dumps(renamed) if renamed else None,
                      kept_path=str(kept) if kept else None,
                      kept_until=time.time() + keep_days * 86400 if kept else None)
        return await self._update_apps(job, state, final, msg)

    async def _wait_for_viewers(self, jid: int, src: str):
        start = time.monotonic()
        waiting = False
        while True:
            playing = await arr.plex_playing()
            if playing is None:
                return  # no Plex configured or not reachable: nothing to check
            if src not in playing:
                if waiting:
                    await asyncio.sleep(30)  # give Plex a moment to let go of the file
                return
            if not waiting:
                waiting = True
                db.update_job(jid, stage="wait_plex", eta=None)
                log.info("%s is being watched; replacing waits", src)
            if time.monotonic() - start > PLEX_WAIT_MAX:
                raise Skip(tr("watched_too_long"))
            for _ in range(6):
                self._check_cancel()
                await asyncio.sleep(10)

    def _copy(self, src: Path, dst: Path, jid: int, total: int):
        done, last = 0, 0.0
        with open(src, "rb") as fi, open(dst, "wb") as fo:
            while chunk := fi.read(16 * 1024 * 1024):
                if self.cancel_requested:
                    raise Cancelled()
                fo.write(chunk)
                done += len(chunk)
                if time.monotonic() - last > 1:
                    last = time.monotonic()
                    db.update_job(jid, progress=done / total)
            fo.flush()
            os.fsync(fo.fileno())

    async def _refresh_later(self, kind: str, arr_id: int):
        # Sonarr/Radarr need a moment for the rescan and the new mediaInfo.
        await asyncio.sleep(20)
        await arr.LIB.refresh_item("movie" if kind == "movie" else "series", arr_id)


WORKER = Worker()
