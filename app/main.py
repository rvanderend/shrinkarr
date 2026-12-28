"""Shrinkarr: shrink movies and series from Sonarr/Radarr by re-encoding them to HEVC on the GPU."""
import asyncio
import json
import logging
import os
import re
import secrets
import shutil
import time
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import arr, auth, auto, broken, config, db, encoders, gpu, media, recheck, rename
from .i18n import tr
from .worker import WORKER, forecast, in_window, storage_ok, writable

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("shrinkarr")
STATIC = Path(__file__).parent / "static"


async def _refresh_loop():
    # After a failed load (Sonarr/Radarr still starting after a reboot) try again soon, not in 15 minutes.
    while True:
        await arr.LIB.refresh()
        await asyncio.sleep(30 if arr.LIB.error else 15 * 60)


@asynccontextmanager
async def lifespan(_app):
    db.conn()
    auto.hook_token()
    tasks = [asyncio.create_task(_refresh_loop()), asyncio.create_task(WORKER.run()),
             asyncio.create_task(auto.loop()), asyncio.create_task(broken.loop()), asyncio.create_task(encoders.detect())]
    recheck.resume()
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="Shrinkarr", version=config.VERSION, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

PUBLIC_API = ("/api/auth/", "/api/hook/", "/api/health")


@app.middleware("http")
async def require_login(request: Request, call_next):
    # The path the router uses. request.url is built from the Host header, which the client chooses.
    path = request.scope["path"]
    if not path.startswith("/api/"):
        return await call_next(request)
    key = request.headers.get("x-api-key") or request.query_params.get("apikey")
    if request.method not in ("GET", "HEAD", "OPTIONS") and not path.startswith("/api/hook/") \
            and not _own_request(request, key):
        return JSONResponse({"detail": "cross-site"}, status_code=403)
    if not path.startswith(PUBLIC_API) and auth.enabled():
        if not auth.check_cookie(request.cookies.get(auth.COOKIE)):
            if not auth.check_api_key(key):
                return JSONResponse({"detail": "login"}, status_code=401)
            if (request.method, path) in LOGIN_ONLY:
                return JSONResponse({"detail": "login only"}, status_code=403)
    return await call_next(request)


# What the API key can't do when the login is on: change the login, or replace the key itself.
LOGIN_ONLY = {("PUT", "/api/auth"), ("POST", "/api/apikey")}


def _own_request(request: Request, key: str | None) -> bool:
    """False for a request that another website can make the browser send. Such a request can't have a JSON
    content type or an own header without a CORS preflight, which Shrinkarr never answers. Comparing Origin
    with Host would go wrong behind a reverse proxy that changes Host."""
    site = request.headers.get("sec-fetch-site")
    if site and site not in ("same-origin", "none"):
        return False
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    return ctype == "application/json" or "x-api-key" in request.headers or auth.check_api_key(key)


@app.middleware("http")
async def no_stale_assets(request: Request, call_next):
    # ES modules import each other without a version in the URL: always revalidate them.
    resp = await call_next(request)
    path = request.scope["path"]
    if path.startswith("/static/") and path.endswith((".js", ".css", ".html")):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/health", include_in_schema=False)
async def health():
    return {"ok": True, "version": config.VERSION}


def _unmask(value: str, key: str, url: str, url_key: str) -> str:
    """A masked secret from the web UI means: use the stored one, but only for the server it belongs to.
    Empty when it has to be filled in again."""
    if "•" not in value:
        return value.strip()
    s = db.get_settings()
    return s[key] if db.host_of(url) == db.host_of(s[url_key]) else ""


# --- login --------------------------------------------------------------------

class LoginReq(BaseModel):
    user: str
    password: str


@app.get("/api/auth/status")
async def auth_status(request: Request):
    user = auth.check_cookie(request.cookies.get(auth.COOKIE))
    return {"enabled": auth.enabled(), "loggedIn": bool(user) or not auth.enabled(), "user": user}


# At most this many logins at a time, so sending many at once doesn't get around the delay after a wrong one.
_login_slots = asyncio.Semaphore(3)


@app.post("/api/auth/login")
async def auth_login(req: LoginReq, request: Request):
    s = db.get_settings()
    stored = db.get_state("auth_hash") or ""
    async with _login_slots:
        good = await asyncio.to_thread(auth.check_password, req.password, stored)  # scrypt takes a while
        if not (req.user.strip() == s["auth_user"] and good):
            await asyncio.sleep(1.5)
            raise HTTPException(401, "wrong")
    resp = JSONResponse({"ok": True})
    resp.set_cookie(auth.COOKIE, auth.make_cookie(s["auth_user"]), max_age=auth.MAX_AGE, httponly=True,
                    samesite="lax", secure=request.url.scheme == "https")
    return resp


@app.post("/api/auth/logout")
async def auth_logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE)
    return resp


class AuthSetReq(BaseModel):
    enabled: bool
    user: str = ""
    password: str = ""


@app.put("/api/auth")
async def auth_set(req: AuthSetReq, request: Request):
    # Only reachable when logged in (or when the login is off): see require_login.
    if req.enabled:
        if not req.user.strip():
            raise HTTPException(400, "user")
        if req.password:
            if len(req.password) < 8:
                raise HTTPException(400, "short")
            auth.set_credentials(req.user, req.password)
        elif not db.get_state("auth_hash"):
            raise HTTPException(400, "password")
        else:
            db.set_settings({"auth_user": req.user.strip()})
    db.set_settings({"auth_enabled": req.enabled})
    resp = JSONResponse({"ok": True, "enabled": auth.enabled()})
    if auth.enabled():
        resp.set_cookie(auth.COOKIE, auth.make_cookie(db.get_settings()["auth_user"]), max_age=auth.MAX_AGE,
                        httponly=True, samesite="lax", secure=request.url.scheme == "https")
    return resp


# --- library --------------------------------------------------------------------

def _preset(p: str | None) -> str:
    return p if p in config.PRESETS else db.get_settings()["preset"]


def _active_jobs() -> dict[tuple, dict]:
    return {(j["kind"], j["file_id"]): j for j in
            db.q("SELECT id, kind, file_id, status, progress, stage FROM jobs WHERE status IN ('queued','running')")}


def _saved_by_item() -> dict[tuple, int]:
    out: Counter = Counter()
    for r in db.q("SELECT kind, arr_id, SUM(size_before - size_after) AS s FROM jobs "
                  "WHERE status='done' GROUP BY kind, arr_id"):
        out[("movie" if r["kind"] == "movie" else "series", r["arr_id"])] = r["s"] or 0
    return out


def _file_view(f: dict, preset: str, model: media.Model, sample, active, outcomes) -> dict:
    e = media.estimate(f, f["size"], preset, model, sample)
    # Tried before: damaged, or too little gain. Then there is nothing to save, whatever the estimate says.
    tried = media.outcome(f, preset, outcomes) if e["convertible"] else None
    if tried:
        e = {"size": f["size"], "seconds": 0, "convertible": False}
    job = active.get((f["kind"], f["fileId"]))
    return {**f, "estSize": e["size"], "estSeconds": e["seconds"], "convertible": e["convertible"], "job": job,
            "outcome": tried,
            "toEac3": e["convertible"] and media.audio_work(f), "dropLangs": _drop_langs(f) if e["convertible"] else []}


def _force_key(f: dict) -> str:
    return f"{f['kind']}:{f['fileId']}:force"


def _force_view(f: dict, model: media.Model, ours: set, outcomes) -> dict | None:
    """Shrink anyway for a file whose video is already efficient: whether it qualifies, and what the
    quality measurement found. None for files that are converted the normal way."""
    if not f["efficient"]:
        return None
    if (f["kind"], f["fileId"]) in ours:
        return {"candidate": False, "reason": "ours"}
    if not media.force_candidate(f):
        return {"candidate": False, "reason": "low"}
    m = db.get_sample(_force_key(f))
    out = {"candidate": True, "outcome": media.outcome(f, "force", outcomes), "measured": False}
    if m and m["q"] is not None:
        e = media.force_estimate(f, model, m)
        pct = (1 - e["size"] / f["size"]) * 100
        if pct < db.get_settings()["min_savings"]:
            # Measured, but too little gain (a measurement from before 1.0.10 kept those, or the minimum went up).
            out["outcome"] = out["outcome"] or {"result": "no_gain", "pct": round(pct)}
        else:
            out.update(measured=True, q=m["q"], vmaf=m["vmaf"], estSize=e["size"], estSeconds=e["seconds"])
    return out


def _drop_langs(f: dict) -> list[str]:
    """Languages Sonarr/Radarr report for a file that the language rules would leave out (by code only)."""
    keep = media.audio_rules(db.get_settings())["keep"]
    langs = [media.norm_lang(x) for x in (f.get("audio") or "").split("/") if x.strip()]
    if not keep or not any(x in keep for x in langs):
        return []
    return sorted({x for x in langs if x not in keep and x not in media.UNKNOWN_LANGS})


def _force_summary(item: dict, files: list[dict], model: media.Model, ours: set, outcomes) -> dict | None:
    """Shrink anyway for the library: a movie whose file qualifies, with the measured or rough new size,
    so it can be found without opening every movie. None for series and for files with a job."""
    if item["kind"] != "movie":
        return None
    key = f"movie:{item['id']}"
    for f in files:
        fv = None if f["job"] else _force_view(f, model, ours, outcomes)
        if fv and fv["candidate"]:
            o = fv["outcome"]
            est = fv["estSize"] if fv["measured"] else media.force_estimate(f, model, None)["size"]
            return {"estSize": est, "measured": fv["measured"], "measuring": key in FORCE_MEASURING,
                    "waiting": key in FORCE_WAITING, "error": key in FORCE_ERRORS, "vmaf": fv.get("vmaf"),
                    "failed": o["result"] if o else None}
    return None


def _summary(item: dict, preset: str, model: media.Model, active, saved, outcomes, ours: set) -> dict:
    sample = db.get_sample(f"{item['kind']}:{item['id']}:{preset}")
    files = [_file_view(f, preset, model, sample, active, outcomes) for f in item["files"]]
    size = sum(f["size"] for f in files)
    conv = [f for f in files if f["convertible"]]
    codecs: Counter = Counter()
    res: Counter = Counter()
    for f in files:
        codecs[f["codecLabel"]] += f["size"]
        res[f["bucket"]] += f["size"]
    return {
        "key": f"{item['kind']}:{item['id']}", "kind": item["kind"], "id": item["id"],
        "title": item["title"], "sortTitle": item["sortTitle"], "year": item["year"],
        "root": item["root"], "rootLabel": item["rootLabel"],
        "poster": item["images"].get("poster"), "fileCount": len(files),
        "size": size,
        "estSize": sum(f["estSize"] for f in files),
        "estSeconds": sum(f["estSeconds"] for f in conv),
        "convertible": len(conv),
        "codec": codecs.most_common(1)[0][0] if codecs else "",
        "codecs": dict(codecs),
        "resolution": res.most_common(1)[0][0] if res else "",
        "queued": sum(1 for f in files if f["job"]),
        "running": any(f["job"] and f["job"]["status"] == "running" for f in files),
        "saved": saved.get((item["kind"], item["id"]), 0),
        "dts": sum(1 for f in files if f.get("dts")),
        "noGain": sum(1 for f in files if f["outcome"] and f["outcome"]["result"] == "no_gain"),
        "damaged": sum(1 for f in files if f["outcome"] and f["outcome"]["result"] == "damaged"),
        "sampled": bool(sample),
        "force": _force_summary(item, files, model, ours, outcomes),
        "_files": files,
    }


async def _model() -> media.Model:
    return media.Model((await encoders.resolve())["encoder"])


async def _library_items(preset: str) -> tuple[list[dict], media.Model]:
    if not arr.LIB.refreshed:
        await arr.LIB.refresh()
    model, active, saved, outcomes = await _model(), _active_jobs(), _saved_by_item(), db.outcomes()
    ours = db.reencoded()
    items = []
    for it in [*arr.LIB.movies.values(), *arr.LIB.series.values()]:
        s = _summary(it, preset, model, active, saved, outcomes, ours)
        s.pop("_files")
        items.append(s)
    return items, model


@app.get("/api/library")
async def library(preset: str | None = None):
    preset = _preset(preset)
    items, model = await _library_items(preset)
    roots = [{**r, "writable": writable(arr.to_local(r["path"]))} for app_ in arr.APPS for r in arr.LIB.roots.get(app_, [])]
    return {"items": items, "preset": preset, "refreshed": arr.LIB.refreshed, "error": arr.LIB.error,
            "learned": model.count, "roots": roots,
            "configured": any(arr.configured(a) for a in arr.APPS)}


@app.get("/api/item/{kind}/{item_id}")
async def item_detail(kind: str, item_id: int, preset: str | None = None):
    preset = _preset(preset)
    it = arr.LIB.item(kind, item_id)
    if not it:
        raise HTTPException(404, "not found")
    model, outcomes, ours = await _model(), db.outcomes(), db.reencoded()
    s = _summary(it, preset, model, _active_jobs(), _saved_by_item(), outcomes, ours)
    s["files"], marks = s.pop("_files"), broken.marks()
    for f in s["files"]:
        f["force"] = _force_view(f, model, ours, outcomes)
        f["broken"] = marks.get((f["kind"], f["fileId"]))
    s["vmaf"] = bool(await media.vmaf_ffmpeg())
    s["forceVmaf"] = db.get_settings()["force_vmaf"]
    key = f"{s['kind']}:{item_id}"
    s["forceWaiting"] = key in FORCE_WAITING
    s["forceMeasuring"] = key in FORCE_MEASURING or s["forceWaiting"]
    s["forceError"] = FORCE_ERRORS.get(key)
    s.update(overview=it.get("overview"), genres=it.get("genres"), network=it.get("network", ""),
             fanart=it["images"].get("fanart"), preset=preset)
    s["history"] = db.q("SELECT id, subtitle, status, message, size_before, size_after, finished FROM jobs "
                        "WHERE kind=? AND arr_id=? AND status IN ('done','failed','skipped') AND NOT hidden "
                        "ORDER BY finished DESC LIMIT 50",
                        ("movie" if kind == "movie" else "episode", item_id))
    return s


@app.post("/api/library/refresh")
async def library_refresh():
    await arr.LIB.refresh()
    return {"ok": not arr.LIB.error, "error": arr.LIB.error}


class EstimateReq(BaseModel):
    kind: str
    id: int
    preset: str | None = None
    force: bool = False   # measure the quality value for Shrink anyway instead


@app.post("/api/estimate")
async def precise_estimate(req: EstimateReq):
    """Test encode of a few fragments for an accurate estimate."""
    preset = _preset(req.preset)
    it = arr.LIB.item(req.kind, req.id)
    if not it:
        raise HTTPException(404, "not found")
    if req.force:
        return await _force_measure(req, preset, it)
    files = [f for f in it["files"] if not f["efficient"] and f["duration"] > 60]
    if not files:
        raise HTTPException(400, "nothing")
    files = sorted(files, key=lambda f: -f["size"])[:2]
    if WORKER.busy:
        raise HTTPException(409, "busy")
    enc = await encoders.resolve()
    results = []
    try:
        for f in files:
            results.append(await media.sample(f["path"], preset, enc, segments=3 if len(files) == 1 else 2))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, str(e)) from e
    ratio = sum(r["ratio"] for r in results) / len(results)
    fps = sum(r["fps"] for r in results) / len(results)
    db.set_sample(f"{req.kind}:{req.id}:{preset}", ratio, fps)
    for r in results:
        db.add_observation(preset, r["bucket"], r["codec"], r["ratio"],
                           r["fps"] if r["hw"] or enc["encoder"] == "cpu" else None, "sample", enc["encoder"])
    return await item_detail(req.kind, req.id, preset)


# Shrink anyway measurements that are running ("kind:id" -> started), and the last error per item. A 4K
# measurement takes minutes, longer than a phone or a proxy keeps a request open, so it runs on its own and
# the detail panel asks how it is going.
FORCE_MEASURING: dict[str, float] = {}
FORCE_ERRORS: dict[str, str] = {}
FORCE_WAITING: list[str] = []   # picked together in the library, measured one by one (not kept over a restart)
_force_tasks: set = set()
_force_batch_task: asyncio.Task | None = None


async def _force_file(it: dict) -> dict:
    """The (largest) file of an item that Shrink anyway can measure; an HTTPException says why there is none."""
    ours = db.reencoded()
    files = [f for f in it["files"] if media.force_candidate(f) and (f["kind"], f["fileId"]) not in ours]
    if not files:
        raise HTTPException(400, tr("force_none"))
    if not await media.vmaf_ffmpeg():
        raise HTTPException(400, tr("force_no_vmaf"))
    f = max(files, key=lambda x: x["size"])
    p = await media.probe(f["path"])
    if media.reencoded_by_us(p):
        raise HTTPException(400, tr("force_ours"))
    dv = media.video_info(p)["dv"]
    if dv and dv["compat"] == 0:
        raise HTTPException(400, tr("dv_no_base", profile=dv["profile"]))
    return f


async def _force_measure(req: EstimateReq, preset: str, it: dict):
    """Shrink anyway: starts the search for the quality value that reaches the VMAF target on a few fragments
    of the (largest) qualifying file, so the expected size is known before the job is queued. Returns the
    detail right away, with forceMeasuring; the result lands in the detail when it is done."""
    key = f"{req.kind}:{req.id}"
    if key in FORCE_MEASURING or key in FORCE_WAITING:
        return await item_detail(req.kind, req.id, preset)
    if WORKER.busy:
        raise HTTPException(409, "busy")
    f = await _force_file(it)
    FORCE_MEASURING[key] = time.time()
    FORCE_ERRORS.pop(key, None)
    task = asyncio.create_task(_force_run(key, f))
    _force_tasks.add(task)
    task.add_done_callback(_force_tasks.discard)
    return await item_detail(req.kind, req.id, preset)


async def _force_run(key: str, f: dict):
    try:
        enc = await encoders.resolve()
        s = db.get_settings()
        target = float(s["force_vmaf"])
        async with media.SAMPLE_LOCK:
            pick = await media.pick_quality(f["path"], enc, target, config.WORK_DIR / "sample" / "force-")
        job_like = {"kind": f["kind"], "file_id": f["fileId"], "size_before": f["size"], "preset": "force"}
        db.delete_sample(_force_key(f))
        if pick["q"] is None:
            db.set_outcome(job_like, "no_target")
            return
        # Reaching the target is not enough: grain can make the new version as large as the original, or larger.
        est = media.force_estimate(f, await _model(), pick)["size"]
        if (1 - est / f["size"]) * 100 < s["min_savings"]:
            db.set_outcome(job_like, "no_gain", est)
            return
        # A new measurement (for example after lowering the target) replaces what an earlier attempt found.
        db.clear_outcome(f["kind"], f["fileId"], "force")
        db.set_sample(_force_key(f), pick["ratio"], pick["fps"], pick["q"], pick["vmaf"])
    except Exception as e:  # noqa: BLE001
        log.exception("Shrink anyway measurement failed")
        FORCE_ERRORS[key] = str(e) or e.__class__.__name__
    finally:
        FORCE_MEASURING.pop(key, None)


class MeasureReq(BaseModel):
    ids: list[int]   # movies


@app.post("/api/measure")
async def measure_batch(req: MeasureReq):
    """Shrink anyway: measures several movies, one after the other. Only measures, nothing is queued to convert."""
    global _force_batch_task
    if not await media.vmaf_ffmpeg():
        raise HTTPException(400, tr("force_no_vmaf"))
    added = 0
    for i in dict.fromkeys(req.ids):
        key = f"movie:{i}"
        if key in FORCE_MEASURING or key in FORCE_WAITING or not arr.LIB.item("movie", i):
            continue
        FORCE_ERRORS.pop(key, None)
        FORCE_WAITING.append(key)
        added += 1
    if FORCE_WAITING and (_force_batch_task is None or _force_batch_task.done()):
        _force_batch_task = asyncio.create_task(_force_batch())
    return {"added": added}


@app.delete("/api/measure")
async def measure_stop():
    """Drops the movies that are still waiting; the measurement that is running finishes."""
    n = len(FORCE_WAITING)
    FORCE_WAITING.clear()
    return {"removed": n}


async def _force_batch():
    while FORCE_WAITING:
        if WORKER.busy:  # a conversion goes first: together they can run out of memory, and slow each other down
            await asyncio.sleep(5)
            continue
        key = FORCE_WAITING.pop(0)
        FORCE_MEASURING[key] = time.time()
        try:
            it = arr.LIB.item("movie", int(key.split(":")[1]))
            active = _active_jobs()
            if not it or any((f["kind"], f["fileId"]) in active for f in it["files"]):
                continue  # gone, or queued to convert in the meantime
            await _force_run(key, await _force_file(it))
        except HTTPException as e:
            FORCE_ERRORS[key] = str(e.detail)
        except Exception as e:  # noqa: BLE001
            log.exception("Shrink anyway measurement failed")
            FORCE_ERRORS[key] = str(e) or e.__class__.__name__
        finally:
            FORCE_MEASURING.pop(key, None)


@app.get("/api/cover/{app_name}/{item_id}/{kind}")
async def cover(app_name: str, item_id: int, kind: str):
    if app_name not in arr.APPS or kind not in ("poster", "fanart"):
        raise HTTPException(404)
    path = await arr.cover(app_name, item_id, kind)
    if not path:
        raise HTTPException(404)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})


# --- queue ------------------------------------------------------------------------

class EnqueueItem(BaseModel):
    kind: str          # movie | series
    id: int
    fileIds: list[int] | None = None


class EnqueueReq(BaseModel):
    items: list[EnqueueItem]
    preset: str | None = None
    force: bool = False   # Shrink anyway: re-encode efficient video with a high bitrate to the VMAF target


@app.post("/api/jobs")
async def enqueue(req: EnqueueReq):
    preset = _preset(req.preset)
    model, outcomes = await _model(), db.outcomes()
    ours = db.reencoded() if req.force else set()
    if req.force and not await media.vmaf_ffmpeg():
        raise HTTPException(400, tr("force_no_vmaf"))
    added = read_only = 0
    for ref in req.items:
        it = arr.LIB.item(ref.kind, ref.id)
        if not it:
            continue
        sample = db.get_sample(f"{ref.kind}:{ref.id}:{preset}")
        for f in it["files"]:
            if ref.fileIds is not None and f["fileId"] not in ref.fileIds:
                continue
            if db.active_job_for(f["kind"], f["fileId"]):
                continue
            if req.force:
                if not media.force_candidate(f) or (f["kind"], f["fileId"]) in ours:
                    continue
            elif not media.needs_work(f):
                continue
            # A whole title skips files that were tried before; picked files (the detail view) go anyway.
            if ref.fileIds is None and media.outcome(f, "force" if req.force else preset, outcomes):
                continue
            if not writable(Path(f["path"]).parent):
                read_only += 1
                continue
            if req.force:
                m = db.get_sample(_force_key(f))
                e = media.force_estimate(f, model, m if m and m["q"] is not None else None)
            else:
                e = media.estimate(f, f["size"], preset, model, sample)
            title = f"{it['title']} ({it['year']})" if it["kind"] == "movie" and it.get("year") else it["title"]
            db.add_job(kind=f["kind"], arr_id=it["id"], file_id=f["fileId"], title=title,
                       subtitle=f["label"] if f["kind"] == "episode" else f["quality"], path=f["path"],
                       preset=preset, size_before=f["size"], est_size=e["size"], est_seconds=e["seconds"],
                       force=int(req.force))
            added += 1
    WORKER.wake.set()
    return {"added": added, "readOnly": read_only}


JOB_COLS = ("id, kind, arr_id, file_id, title, subtitle, path, preset, status, stage, progress, fps, speed, eta, "
            "cur_size, size_before, size_after, est_size, est_seconds, message, position, created, started, finished, "
            "source, not_before, kept_path, kept_until, force")


@app.get("/api/jobs")
async def jobs():
    queue = db.q(f"SELECT {JOB_COLS} FROM jobs WHERE status IN ('running','queued') "
                 "ORDER BY status='running' DESC, position")
    # Failed jobs first: they need attention (retry, redownload or remove).
    recent = db.q(f"SELECT {JOB_COLS} FROM jobs WHERE status NOT IN ('running','queued') AND NOT hidden "
                  "ORDER BY status='failed' DESC, finished DESC LIMIT 200")
    tot = db.one("SELECT COUNT(*) AS n, COALESCE(SUM(size_before - size_after), 0) AS saved, "
                 "COALESCE(SUM(size_before), 0) AS before FROM jobs WHERE status='done'")
    failed = db.one("SELECT COUNT(*) AS n FROM jobs WHERE status='failed'")["n"]
    s = db.get_settings()
    return {"state": WORKER.state, "queue": queue, "recent": recent, "totals": {**tot, "failed": failed},
            "paused": s["paused"], "window": f"{s['window_start']}–{s['window_end']}",
            "bypass": bool(db.get_state("window_bypass")) and s["window_enabled"] and not in_window(s),
            "autoWindow": f"{s['auto_window_start']}–{s['auto_window_end']}", "forceVmaf": s["force_vmaf"],
            "measuring": list(FORCE_MEASURING), "measureWaiting": len(FORCE_WAITING)}


@app.get("/api/calendar")
async def calendar(start: float, end: float):
    """The history between two moments, and what is still to come: when the queue gets to a file (an estimate)
    and when a kept original is deleted. The browser sorts it into days, in its own time zone."""
    if not 0 < end - start <= 100 * 86400:
        raise HTTPException(400, "range")
    s = db.get_settings()
    history = db.q(f"SELECT {JOB_COLS} FROM jobs WHERE status NOT IN ('running','queued') AND NOT hidden "
                   "AND finished >= ? AND finished < ? ORDER BY finished DESC", (start, end))
    kept = db.q(f"SELECT {JOB_COLS} FROM jobs WHERE kept_path IS NOT NULL AND kept_until >= ? AND kept_until < ? "
                "ORDER BY kept_until", (max(start, time.time()), end))
    queue = db.q(f"SELECT {JOB_COLS} FROM jobs WHERE status IN ('running','queued') "
                 "ORDER BY status='running' DESC, position") if end > time.time() else []
    planned = await asyncio.to_thread(forecast, queue, s, end, bool(db.get_state("window_bypass")))
    return {"history": history, "kept": kept, "planned": [j for j in planned if j["starts"] >= start],
            "paused": s["paused"]}


@app.post("/api/queue/start-now")
async def queue_start_now():
    """Ignore the time window this once: the queue runs until it is empty."""
    db.set_state("window_bypass", True)
    WORKER.wake.set()
    return {"ok": True}


@app.get("/api/jobs/{job_id}")
async def job_detail(job_id: int):
    j = db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not j:
        raise HTTPException(404)
    return j


@app.delete("/api/jobs/{job_id}")
async def job_cancel(job_id: int):
    j = db.one("SELECT status, stage, kept_path, swap FROM jobs WHERE id=?", (job_id,))
    if not j:
        raise HTTPException(404)
    if j["status"] == "running":
        WORKER.cancel(job_id)
    elif j["status"] == "queued" and j["stage"] == "update":
        raise HTTPException(409, "already replaced")  # cut off by a restart; the worker finishes it
    elif j["status"] == "queued":
        db.update_job(job_id, status="cancelled", stage="cancelled", finished=time.time())
    elif j["status"] == "done" or j["kept_path"] or j["swap"]:
        # The totals, the kept original and "encoded by Shrinkarr itself" depend on it: only off the list.
        db.update_job(job_id, hidden=1)
    else:
        db.exec("DELETE FROM jobs WHERE id=?", (job_id,))
    return {"ok": True}


@app.post("/api/jobs/{job_id}/retry")
async def job_retry(job_id: int):
    j = db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not j or j["status"] in ("queued", "running"):
        raise HTTPException(400)
    if db.active_job_for(j["kind"], j["file_id"]):
        raise HTTPException(409, "queued")
    pos = (db.one("SELECT MAX(position) AS p FROM jobs")["p"] or 0) + 1
    db.update_job(job_id, status="queued", stage="update" if j["swap"] else "", progress=0, message="", log="", position=pos,
                  finished=None, started=None, size_after=None, source="manual", not_before=None)
    WORKER.wake.set()
    return {"ok": True}


async def _moved_to(j: dict) -> Path | None:
    """The file that Sonarr/Radarr have now for a job whose new version is not at its path any more: it got
    another name there. An error when it is another version, or when they can't tell."""
    app_name, kind = ("radarr", "movie") if j["kind"] == "movie" else ("sonarr", "series")
    if not arr.configured(app_name):
        return None
    if not await arr.LIB.refresh_item(kind, j["arr_id"]):
        raise HTTPException(503, tr("undo_unknown", app=app_name.capitalize()))
    files = [f for f in (arr.LIB.item(kind, j["arr_id"]) or {}).get("files", [])
             if kind == "movie" or f["fileId"] == j["file_id"] or f["label"] == j["subtitle"]]
    here = [Path(f["path"]) for f in files if os.path.exists(f["path"])]
    if not here:
        return None
    if len(here) > 1 or here[0].stat().st_size != j["size_after"]:
        raise HTTPException(409, tr("undo_newer", path=j["kept_path"]))
    return here[0]


@app.post("/api/jobs/{job_id}/undo")
async def job_undo(job_id: int):
    """Puts the kept original back and removes the converted file."""
    from .i18n import tr
    j = db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not j or j["status"] != "done" or not j["kept_path"] or not j["orig_path"]:
        raise HTTPException(400, "cannot undo")
    kept, orig, new = Path(j["kept_path"]), Path(j["orig_path"]), Path(j["path"])
    if kept.exists() and not new.exists():
        new = await _moved_to(j) or new
    if not kept.exists():
        if not storage_ok(str(kept)):
            raise HTTPException(503, tr("kept_offline"))
        db.update_job(job_id, kept_path=None)
        raise HTTPException(410, tr("kept_gone"))
    # Sonarr/Radarr may have put a better version in its place since.
    if (new.exists() and j["size_after"] and new.stat().st_size != j["size_after"]) or (orig != new and orig.exists()):
        raise HTTPException(409, tr("undo_newer", path=kept))
    app_name = "radarr" if j["kind"] == "movie" else "sonarr"
    state = None
    if orig != new and arr.configured(app_name):
        state = await arr.file_state(j["kind"], j["arr_id"], j["file_id"])
    if orig == new:
        os.replace(kept, orig)
    else:
        os.rename(kept, orig)
        new.unlink(missing_ok=True)
    d = kept.parent  # remove the folders that are now empty, up to .shrinkarr-originals
    while d.name and d != d.parent and not any(d.iterdir()):
        d.rmdir()
        if d.name == ".shrinkarr-originals":
            break
        d = d.parent
    for old_p, new_p in reversed(json.loads(j.get("renamed") or "[]")):  # subtitles etc. renamed along
        if os.path.exists(new_p) and not os.path.exists(old_p):
            try:
                os.rename(new_p, old_p)
            except OSError as e:
                log.warning("Could not rename %s back: %s", new_p, e)
    db.update_job(job_id, status="reverted", stage="reverted", message=tr("reverted"), kept_path=None, path=str(orig))
    try:
        if state:  # the same order as after a conversion, so Radarr doesn't unmonitor the movie
            if new_id := await arr.repoint(j["kind"], j["arr_id"], state, str(orig)):
                db.update_job(job_id, file_id=new_id)
        cmd = await arr.rescan(j["kind"], j["arr_id"])
        if state:
            await arr.wait_command(app_name, cmd)
            await arr.restore_monitored(j["kind"], state)
        await arr.plex_refresh(str(orig))
    except Exception:  # noqa: BLE001
        log.warning("Rescan after undo failed for job %s", job_id)

    async def later():
        await asyncio.sleep(20)
        await arr.LIB.refresh_item("movie" if j["kind"] == "movie" else "series", j["arr_id"])
    asyncio.create_task(later())
    return {"ok": True}


@app.post("/api/jobs/{job_id}/redownload")
async def job_redownload(job_id: int):
    """Blocklists the release of a damaged original, deletes it in Sonarr/Radarr and searches again."""
    from .i18n import tr
    j = db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not j or j["status"] != "failed" or j["stage"] != "damaged":
        raise HTTPException(400, "not a damaged file")
    app_name = "radarr" if j["kind"] == "movie" else "sonarr"
    if not arr.configured(app_name):
        raise HTTPException(400, f"{app_name} not configured")
    try:
        blocklisted = await arr.redownload(j["kind"], j["arr_id"], j["file_id"])
    except httpx.HTTPStatusError as e:
        raise HTTPException(502, f"{app_name}: {e.response.status_code} {e.response.text[:200]}") from e
    except httpx.HTTPError as e:
        raise HTTPException(502, f"{app_name}: {e}") from e
    db.update_job(job_id, status="redownload", stage="redownload",
                  message=tr("redownload_blocklisted" if blocklisted else "redownload",
                             app="Radarr" if j["kind"] == "movie" else "Sonarr"))
    asyncio.create_task(arr.LIB.refresh_item("movie" if j["kind"] == "movie" else "series", j["arr_id"]))
    return {"ok": True, "blocklisted": blocklisted}


class RenameIds(BaseModel):
    ids: list[int]


@app.get("/api/rename")
async def rename_get():
    """Files converted earlier whose name would get the new codec words (after a scan)."""
    st = rename.STATE
    return {**{k: st[k] for k in ("busy", "stage", "done", "total", "errors")},
            "items": [{"id": i["id"], "title": i["title"], "subtitle": i["subtitle"],
                       "old": Path(i["path"]).name, "new": Path(i["new_path"]).name} for i in st["items"]]}


@app.post("/api/rename/scan")
async def rename_scan():
    if rename.STATE["busy"]:
        raise HTTPException(409, "busy")
    rename.STATE["busy"] = True
    asyncio.create_task(rename.scan())
    return {"ok": True}


@app.post("/api/rename/apply")
async def rename_apply(body: RenameIds):
    if rename.STATE["busy"]:
        raise HTTPException(409, "busy")
    rename.STATE["busy"] = True
    asyncio.create_task(rename.apply(body.ids))
    return {"ok": True}


class BrokenReq(BaseModel):
    kind: str             # movie | series
    id: int
    fileIds: list[int]


async def _mark(j: dict | None, f: dict, title: str) -> None:
    """Marks a file as broken and has a new copy downloaded, or puts its original back when that was kept."""
    if db.active_job_for(f["kind"], f["fileId"]):
        raise HTTPException(409, tr("broken_busy"))
    try:
        if j:
            state, _ = await recheck.repair(j, json.loads(j["check_result"] or "{}"), wait=False)
            db.update_job(j["id"], checked=time.time(),
                          check_result=json.dumps({**json.loads(j["check_result"] or "{}"), "state": state}))
        else:
            await broken.mark(f["kind"], f["arrId"], f["path"], title, f["label"] if f["kind"] == "episode" else f["quality"], wait=False)
    except (RuntimeError, httpx.HTTPError) as e:
        raise HTTPException(409, str(e) or type(e).__name__) from e


@app.get("/api/broken")
async def broken_list():
    """The files marked as broken, and how far the new copy is."""
    return {"items": db.q("SELECT * FROM broken ORDER BY state='replaced', updated DESC LIMIT 200")}


@app.post("/api/broken")
async def broken_mark(req: BrokenReq):
    """Marks files as broken. They stay until a new copy is in."""
    it = arr.LIB.item(req.kind, req.id)
    files = [f for f in (it or {}).get("files", []) if f["fileId"] in req.fileIds]
    if not files:
        raise HTTPException(404, "not found")
    title = f"{it['title']} ({it['year']})" if it["kind"] == "movie" and it.get("year") else it["title"]
    for f in files:
        j = db.one("SELECT * FROM jobs WHERE kind=? AND arr_id=? AND path=? AND status='done' ORDER BY id DESC LIMIT 1",
                   (f["kind"], req.id, f["path"]))
        await _mark(j, {**f, "arrId": req.id}, title)
    return {"ok": True}


@app.post("/api/jobs/{job_id}/broken")
async def job_broken(job_id: int):
    """Marks the converted file of a job as broken."""
    j = db.one("SELECT * FROM jobs WHERE id=? AND status='done'", (job_id,))
    if not j:
        raise HTTPException(404)
    # Sonarr/Radarr can have put another version under the same name since: that one is not what this is about.
    if not j["kept_path"] and os.path.exists(j["path"]):
        try:
            ours = media.mark_of(await media.probe(j["path"]))
        except RuntimeError:
            ours = True  # can't be read: broken indeed
        if not ours:
            raise HTTPException(409, tr("broken_other"))
    await _mark(j, {"kind": j["kind"], "fileId": j["file_id"]}, j["title"])
    return {"ok": True}


def _broken(broken_id: int) -> dict:
    b = db.one("SELECT * FROM broken WHERE id=?", (broken_id,))
    if not b:
        raise HTTPException(404)
    return b


@app.post("/api/broken/{broken_id}/search")
async def broken_search(broken_id: int):
    b = _broken(broken_id)
    if b["state"] not in ("marked", "none"):
        raise HTTPException(409, tr("broken_busy"))
    if len(json.loads(b["tried"] or "[]")) >= broken.MAX_TRIES:
        db.exec("UPDATE broken SET tried=? WHERE id=?", (json.dumps(json.loads(b["tried"])[1:]), broken_id))
        b = _broken(broken_id)
    broken.search_soon(b)
    return {"ok": True}


@app.delete("/api/broken/{broken_id}")
async def broken_unmark(broken_id: int):
    """Not broken after all, or off the list. A download that is running has to be stopped in Sonarr/Radarr."""
    b = _broken(broken_id)
    if b["state"] in ("search", "download"):
        raise HTTPException(409, tr("broken_running", app="Radarr" if b["kind"] == "movie" else "Sonarr"))
    broken.unmark(b)
    if b["job_id"] and b["state"] != "replaced":
        j = db.one("SELECT check_result FROM jobs WHERE id=?", (b["job_id"],))
        if j and j["check_result"]:
            db.update_job(b["job_id"], check_result=json.dumps({**json.loads(j["check_result"]), "state": "ok"}))
    return {"ok": True}


class RecheckReq(BaseModel):
    repair: bool = True   # repair a damaged file right away, before the next one is checked


@app.get("/api/recheck")
async def recheck_get():
    """The check of files converted before the frames were counted: how far it is and what it found."""
    return recheck.overview()


@app.post("/api/recheck")
async def recheck_start(req: RecheckReq):
    recheck.start(req.repair)
    return recheck.overview()


@app.delete("/api/recheck")
async def recheck_stop():
    recheck.stop()
    return recheck.overview()


def _found(job_id: int, *states: str) -> tuple[dict, dict]:
    j = db.one("SELECT * FROM jobs WHERE id=? AND status='done' AND check_result IS NOT NULL", (job_id,))
    res = json.loads(j["check_result"]) if j else {}
    if res.get("state") not in states:
        raise HTTPException(400, "nothing to repair")
    return j, res


@app.post("/api/recheck/{job_id}/repair")
async def recheck_repair(job_id: int):
    j, res = _found(job_id, "damaged", "doubt")
    res = await recheck.fix(j, res, wait=False)
    if res.get("error"):
        raise HTTPException(409, res["error"])
    return {"ok": True}


@app.post("/api/recheck/{job_id}/ok")
async def recheck_ok(job_id: int):
    """Looked at it: nothing wrong with the file."""
    _, res = _found(job_id, "damaged", "doubt", "unreadable")
    db.update_job(job_id, check_result=json.dumps({**res, "state": "ok"}))
    return {"ok": True}


@app.get("/api/kept")
async def kept_list():
    """The kept originals: what is in the 'trash' and when it gets deleted."""
    items = _kept_items()
    return {"items": items, "bytes": sum(i["size"] for i in items)}


def _kept_items() -> list[dict]:
    rows = db.q("SELECT id, title, subtitle, kept_path, kept_until, size_before FROM jobs "
                "WHERE kept_path IS NOT NULL ORDER BY kept_until")
    items = []
    for r in rows:
        try:
            size = os.path.getsize(r["kept_path"])
        except OSError:
            continue  # already gone; the hourly clean-up clears the row
        items.append({"id": r["id"], "title": r["title"], "subtitle": r["subtitle"], "size": size, "until": r["kept_until"]})
    return items


@app.post("/api/kept/purge")
async def kept_purge():
    """Deletes every kept original now; those conversions can no longer be undone."""
    return {"removed": await asyncio.to_thread(auto.clean_kept, True)}


@app.delete("/api/kept/{job_id}")
async def kept_delete(job_id: int):
    """Deletes one kept original now; that conversion can no longer be undone."""
    from .i18n import tr
    if not db.one("SELECT id FROM jobs WHERE id=? AND kept_path IS NOT NULL", (job_id,)):
        raise HTTPException(404)
    if not await asyncio.to_thread(auto.clean_kept, False, job_id):
        raise HTTPException(409, tr("kept_failed"))
    return {"ok": True}


@app.post("/api/jobs/{job_id}/top")
async def job_top(job_id: int):
    """Next in line; an automatic job becomes manual, or its window and delay would still hold it back."""
    pos = (db.one("SELECT MIN(position) AS p FROM jobs WHERE status='queued'")["p"] or 1) - 1
    db.update_job(job_id, position=pos, source="manual", not_before=None)
    return {"ok": True}


@app.post("/api/jobs/clear")
async def jobs_clear():
    db.exec("DELETE FROM jobs WHERE status IN ('cancelled','skipped','failed') AND kept_path IS NULL AND swap IS NULL")
    return {"ok": True}


# --- settings ------------------------------------------------------------------------

def _masked(s: dict) -> dict:
    s = dict(s)
    for k in config.SECRET_SETTINGS:
        if s.get(k):
            s[k] = "••••" + s[k][-4:]
    return s


CONNECTION_KEYS = {"sonarr_url", "sonarr_api_key", "radarr_url", "radarr_api_key", "path_mappings"}


@app.get("/api/settings")
async def settings_get():
    return {"settings": _masked(db.get_settings()), "presets": list(config.PRESETS),
            "encoders": list(config.ENCODERS), "version": config.VERSION}


@app.put("/api/settings")
async def settings_put(values: dict):
    try:
        values = config.clean_settings(values)
    except ValueError as e:
        raise HTTPException(400, f"Invalid value for {e}") from e
    before = db.get_settings()
    s = db.set_settings(values)
    if any(before[k] != s[k] for k in CONNECTION_KEYS):
        asyncio.create_task(arr.LIB.refresh())
    if before["plex_url"] != s["plex_url"]:
        arr._plex_sections.clear()
    WORKER.wake.set()
    return {"settings": _masked(s)}


_health: dict = {"t": 0}


async def _check_health():
    if time.time() - _health["t"] > 60:
        _health.update(await arr.health(), t=time.time())


@app.get("/api/status")
async def status():
    await _check_health()

    def disk(p):
        try:
            u = shutil.disk_usage(p)
            return {"path": str(p), "total": u.total, "free": u.free}
        except OSError:
            return None
    maps = db.get_settings()["path_mappings"]
    media_disk = disk(maps[0]["local"]) if maps and maps[0].get("local") else None
    enc = await encoders.resolve()
    return {
        **{k: _health.get(k) for k in ("sonarr", "radarr", "plex")},
        "encoder": enc,
        "worker": WORKER.state,
        "library": {"refreshed": arr.LIB.refreshed, "error": arr.LIB.error,
                    "movies": len(arr.LIB.movies), "series": len(arr.LIB.series)},
        "disk": {"media": media_disk, "work": disk(config.WORK_DIR)},
        "learned": len(db.observations(enc["encoder"])),
        "hooks": {"sonarr": db.get_state("hook_sonarr"), "radarr": db.get_state("hook_radarr")},
    }


OFFICE_STAGES = {"measure": "Measuring", "analyze": "Analysing", "cc": "Reading the captions of", "encode": "Converting",
                 "encode_sw": "Converting", "verify": "Checking", "replace": "Replacing", "update": "Updating",
                 "wait_plex": "Waiting for Plex to see"}


def _office_title(j: dict) -> str:
    """"Dune (2021)" for a movie (its subtitle is the quality), "Severance S02E01" for an episode."""
    sub = (j["subtitle"] or "").strip()
    return f"{j['title']} {sub}" if re.match(r"S\d+E\d+", sub) else j["title"]


def _office_event(j: dict) -> dict:
    title, before, after = _office_title(j), j["size_before"] or 0, j["size_after"] or 0
    size = lambda n: f"{n / 1024 ** 3:.1f} GB" if n >= 1024 ** 3 else f"{n / 1024 ** 2:.0f} MB"
    why = f" ({j['message']})" if j["message"] else ""
    kind, level, text = {
        "running": ("info", "info", f"started converting {title}"),
        "done": ("shrink", "success", f"shrank {title}" + (f": {size(before)} → {size(after)} (−{round((1 - after / before) * 100)}%)" if before and after else "")),
        "failed": ("error", "error", f"could not convert {title}{why}"),
        "skipped": ("info", "info", f"left {title} as it was{why}"),
    }[j["status"]]
    return {"id": f"{j['id']}-{j['status']}-{int(j['t'] or 0)}", "kind": kind, "level": level, "text": text}


@app.get("/api/office")
async def office():
    """What Shrinkarr is doing, for its worker in the office of Media Server Dashboard Extended
    (the format is in its docs/flexcrew.md). Always in English, like the office."""
    await _check_health()
    run = db.one("SELECT title, subtitle, stage, progress FROM jobs WHERE status='running'")
    midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    count = lambda where, *a: db.one(f"SELECT COUNT(*) AS n FROM jobs WHERE {where}", a)["n"]
    problems = [f"Can't reach {n.title()}" for n in ("sonarr", "radarr") if _health.get(n) is False]
    if arr.LIB.error:
        problems.append(f"Library not loaded: {arr.LIB.error}")
    if db.get_settings()["paused"]:
        problems.append("Conversions are paused")
    if failed := count("status='failed'"):
        problems.append(f"{failed} failed conversion(s)")
    stage = (run["stage"] or "analyze") if run else ""
    return {
        "office": 1, "version": config.VERSION,
        "task": f"{OFFICE_STAGES.get(stage, 'Converting')} {_office_title(run)}" if run else None,
        "stage": stage, "pct": round((run["progress"] or 0) * 100) if stage.startswith("encode") else None,
        "today": count("status='done' AND finished >= ?", midnight), "problems": problems,
        "events": [_office_event(j) for j in db.q(
            "SELECT id, title, subtitle, status, message, size_before, size_after, COALESCE(finished, started) AS t FROM jobs "
            "WHERE status IN ('running', 'done', 'failed', 'skipped') ORDER BY t DESC LIMIT 20")],
    }


@app.get("/api/stats")
async def stats(preset: str | None = None):
    """Everything a dashboard (Home Assistant) shows, in one small call: the Library card,
    the queue, the kept originals and the GPU."""
    preset = _preset(preset)
    items, _ = await _library_items(preset)
    size = sum(i["size"] for i in items)
    est = sum(i["estSize"] for i in items)
    conv = [i for i in items if i["convertible"]]
    movies = sum(1 for i in items if i["kind"] == "movie")
    done = db.one("SELECT COUNT(*) AS n, COALESCE(SUM(size_before - size_after), 0) AS saved FROM jobs WHERE status='done'")
    counts = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status")}
    queued = db.one("SELECT COALESCE(SUM(est_seconds), 0) AS secs, COALESCE(SUM(size_before - est_size), 0) AS save "
                    "FROM jobs WHERE status='queued'")
    run = db.one("SELECT id, title, subtitle, stage, progress, fps, speed, eta, size_before, est_size, cur_size, started "
                 "FROM jobs WHERE status='running'")
    kept = _kept_items()
    enc = await encoders.resolve()
    proc = WORKER.proc.get("proc")
    pid = proc.pid if proc and proc.returncode is None else None
    live = await gpu.live(enc, pid)
    s = db.get_settings()
    return {
        "version": config.VERSION,
        "library": {
            "size": size, "estSize": est, "toSave": max(0, size - est), "saved": done["saved"],
            "pct": max(0, round((1 - est / size) * 100)) if size else 0,
            "encodeSeconds": sum(i["estSeconds"] for i in conv), "titlesTodo": len(conv),
            "movies": movies, "series": len(items) - movies, "preset": preset, "refreshed": arr.LIB.refreshed,
        },
        "queue": {
            "state": WORKER.state, "paused": s["paused"], "queued": counts.get("queued", 0),
            "queuedSeconds": queued["secs"], "queuedSave": max(0, queued["save"]),
            "done": done["n"], "failed": counts.get("failed", 0), "current": run,
        },
        "kept": {
            "count": len(kept), "bytes": sum(i["size"] for i in kept), "days": s["keep_days"],
            "nextDelete": kept[0]["until"] if kept else None,
            "items": [[i["until"], i["size"]] for i in kept],  # [delete at, bytes]: what is freed when
        },
        "gpu": {
            "name": (await gpu.static_info(enc))["name"], "encoder": enc["encoder"], "encoding": pid is not None,
            "busy": live["busy"], "engines": live["engines"], "freq": live["freq"], "temp": live["temp"],
            "throttle": live["throttle"], "cpu": live["cpu"],
        },
    }


@app.get("/api/apikey")
async def apikey_get():
    return {"key": auth.api_key()}


@app.post("/api/apikey")
async def apikey_new():
    """A new key; the old one stops working right away."""
    return {"key": auth.new_api_key()}


# --- setup wizard and tests ----------------------------------------------------------------

@app.get("/api/setup")
async def setup_info():
    s = db.get_settings()
    return {"setupDone": s["setup_done"], "version": config.VERSION, "lanUrl": auto.hook_base()}


@app.post("/api/setup/complete")
async def setup_complete():
    db.set_settings({"setup_done": True})
    asyncio.create_task(arr.LIB.refresh())
    WORKER.wake.set()
    return {"ok": True}


class ArrTestReq(BaseModel):
    app: str
    url: str
    api_key: str


@app.post("/api/test/arr")
async def test_arr(req: ArrTestReq):
    if req.app not in arr.APPS:
        raise HTTPException(400)
    key = _unmask(req.api_key, f"{req.app}_api_key", req.url, f"{req.app}_url")
    if not key:
        return {"ok": False, "error": tr("key_again")}
    return await arr.test_arr(req.app, req.url, key)


class PlexTestReq(BaseModel):
    url: str
    token: str


@app.post("/api/test/plex")
async def test_plex(req: PlexTestReq):
    token = _unmask(req.token, "plex_token", req.url, "plex_url")
    if not token:
        return {"ok": False, "error": tr("key_again")}
    return await arr.test_plex(req.url, token)


def _suggest_plex(root: str, local: str, library_paths: list[str]) -> dict | None:
    """Suggests a Plex path from a library that ends in the same folder name: /data/tv + /mnt/media/tv -> /data -> /mnt/media."""
    for p in library_paths:
        a, l_, x = Path(root), Path(local), Path(p)
        if x.name != l_.name:
            continue
        while a.name == l_.name == x.name and a.name and min(len(a.parts), len(l_.parts), len(x.parts)) > 2:
            a, l_, x = a.parent, l_.parent, x.parent
        if l_ != x:
            return {"arr": str(a), "local": str(l_), "plex": str(x)}
    return None


def _suggest_local(arr_root: str) -> str | None:
    """Looks for a folder with the same name under the usual mount points (max. 3 levels deep)."""
    name = Path(arr_root).name
    for base in ("/data", "/media", "/mnt"):
        b = Path(base)
        if not b.is_dir():
            continue
        for depth in range(0, 3):
            for d in b.glob("/".join(["*"] * depth + [name])) if depth else [b / name]:
                if d.is_dir():
                    return str(d)
    return None


class PathsReq(BaseModel):
    mappings: list[dict]


@app.post("/api/test/paths")
async def test_paths(req: PathsReq):
    """Checks every root folder of Sonarr/Radarr against the mappings (in Shrinkarr and in Plex), and suggests missing ones."""
    pairs = [(m.get("arr", "").rstrip("/"), m.get("local", "").rstrip("/")) for m in req.mappings
             if m.get("arr") and m.get("local")]
    plex_pairs = [(m["local"].rstrip("/"), (m.get("plex") or m["local"]).rstrip("/")) for m in req.mappings
                  if m.get("arr") and m.get("local")]
    s = db.get_settings()
    libraries = None  # paths of the Plex libraries; None = Plex not set up or not reachable
    if arr.plex_configured(s):
        try:
            libraries = [p for d in await arr.plex_sections() for p in d["paths"]]
        except Exception:  # noqa: BLE001
            pass
    roots = []
    for app_ in arr.APPS:
        if not arr.configured(app_, s):
            continue
        try:
            roots += [(app_, r["path"].rstrip("/")) for r in await arr.api(app_, "GET", "/rootfolder")]
        except Exception:  # noqa: BLE001
            pass
    out = []
    for app_, root in roots:
        local = arr._swap(root, pairs) or root
        exists = os.path.isdir(local)
        row = {"app": app_, "arr": root, "local": local, "exists": exists,
               "writable": exists and os.access(local, os.W_OK), "suggestion": None}
        if not exists:
            found = _suggest_local(root)
            if found:
                # Map the shortest differing prefix: /media/films + /data/video/films -> /media -> /data/video
                a, l_ = Path(root), Path(found)
                while a.name == l_.name and a.name and len(a.parts) > 1 and len(l_.parts) > 1:
                    a, l_ = a.parent, l_.parent
                row["suggestion"] = {"arr": str(a), "local": str(l_)}
        row["plex"] = None
        if libraries is not None and exists:
            in_plex = arr._swap(local, plex_pairs) or local
            ok = arr.in_plex(in_plex, libraries)
            row["plex"] = {"path": in_plex, "ok": ok, "suggestion": None if ok else _suggest_plex(root, local, libraries)}
        out.append(row)
    return {"roots": out}


@app.get("/api/encoders")
async def encoders_list(force: bool = False):
    found = await encoders.detect(force)
    return {"detected": found, "active": await encoders.resolve(), "devices": encoders.render_devices()}


@app.get("/api/gpu")
async def gpu_info():
    enc = await encoders.resolve()
    proc = WORKER.proc.get("proc")
    pid = proc.pid if proc and proc.returncode is None else None
    model = media.Model(enc["encoder"])
    work = db.one("SELECT COUNT(*) AS n, COALESCE(SUM(finished - started), 0) AS secs FROM jobs WHERE status='done'")
    return {"encoder": enc, "static": await gpu.static_info(enc), "live": await gpu.live(enc, pid),
            "encoding": pid is not None,
            "fps": {b: round(model.enc_fps(b)) for b in ("sd", "720p", "1080p", "2160p")},
            "measured": sorted(model.fps), "jobs": work}


@app.post("/api/notify/test")
async def notify_test():
    from .i18n import tr
    res = auto.summary(time.time() - 86400) or (tr("n_test_subject"), tr("n_test_body"))
    try:
        await auto.send(*res)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, str(e)) from e
    return {"ok": True, "subject": res[0]}


# --- webhooks from Sonarr/Radarr ------------------------------------------------------------

@app.get("/api/hooks")
async def hooks_info():
    return {"base": auto.hook_base(), "sonarr": auto.hook_url("sonarr"), "radarr": auto.hook_url("radarr"),
            "last": {"sonarr": db.get_state("hook_sonarr"), "radarr": db.get_state("hook_radarr")}}


@app.post("/api/hooks/install")
async def hooks_install():
    return await auto.install_webhooks()


@app.post("/api/hook/{app_name}")
async def hook(app_name: str, request: Request, token: str = ""):
    if app_name not in arr.APPS or not secrets.compare_digest(token.encode(), auto.hook_token().encode()):
        raise HTTPException(403)
    payload = await request.json()
    asyncio.create_task(auto.handle_webhook(app_name, payload))
    return {"ok": True}


# --- version ---------------------------------------------------------------------------------

_latest: dict = {"t": 0, "v": None}


@app.get("/api/version")
async def version():
    if time.time() - _latest["t"] > 6 * 3600:
        _latest["t"] = time.time()
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.get(f"https://api.github.com/repos/{config.REPO}/releases/latest",
                                headers={"Accept": "application/vnd.github+json"})
            _latest["v"] = r.json().get("tag_name", "").lstrip("v") if r.status_code == 200 else None
        except httpx.HTTPError:
            _latest["v"] = None
    latest = _latest["v"]

    def parts(v):
        return tuple(int(x) for x in v.split(".") if x.isdigit())
    newer = bool(latest) and parts(latest) > parts(config.VERSION)
    return {"version": config.VERSION, "latest": latest, "update": newer,
            "url": f"https://github.com/{config.REPO}"}


@app.get("/manifest.webmanifest", include_in_schema=False)
async def manifest():
    return Response(
        '{"name":"Shrinkarr","short_name":"Shrinkarr","start_url":"/","display":"standalone",'
        '"background_color":"#0f1115","theme_color":"#0f1115",'
        '"icons":[{"src":"/static/icon.svg","sizes":"any","type":"image/svg+xml"}]}',
        media_type="application/manifest+json")
