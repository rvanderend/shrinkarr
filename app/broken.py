"""Files that are marked as broken, and getting a new copy without giving up the old one first.

Deleting the file and then searching can leave nothing at all. So the search and the download come first and
the broken file stays where it is, until Sonarr/Radarr import the new one over it. Their own automatic search
does nothing while there is a file that meets the cutoff; the interactive search gives the same releases with
the reasons against them, and here a release may be picked when the only objection is the file that is there.

A row goes through these states: marked (nothing is searched yet) -> search -> download -> replaced.
none: no suitable release; the search is repeated every day.
"""
import asyncio
import json
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from . import arr, auto, db, media
from .i18n import tr

log = logging.getLogger("shrinkarr.broken")

MAX_TRIES = 5
AGAIN = 86400        # seconds until the next search when nothing was found
LOST = 6 * 3600      # a download that Sonarr/Radarr don't list any more after this long was removed there
# Objections that are only about the file that is being replaced.
ONLY_OLD = re.compile(r"^(existing file|not an upgrade|not a (quality|custom format) upgrade|"
                      r"(movie|episode|series) is not monitored)", re.I)
LANGUAGES = {"eng": "english", "dut": "dutch", "ger": "german", "fre": "french", "spa": "spanish", "ita": "italian",
             "por": "portuguese", "swe": "swedish", "dan": "danish", "nor": "norwegian", "fin": "finnish",
             "pol": "polish", "cze": "czech", "hun": "hungarian", "tur": "turkish", "heb": "hebrew", "ara": "arabic",
             "rus": "russian", "jpn": "japanese", "kor": "korean", "chi": "chinese", "hin": "hindi", "gre": "greek"}
_lock = asyncio.Lock()   # one search at a time
_tasks: set = set()


def _app(b: dict) -> str:
    return "radarr" if b["kind"] == "movie" else "sonarr"


def active(kind: str, file_id: int) -> dict | None:
    return db.one("SELECT * FROM broken WHERE kind=? AND file_id=? AND state!='replaced'", (kind, file_id))


def marks() -> dict[tuple, str]:
    return {(b["kind"], b["file_id"]): b["state"] for b in
            db.q("SELECT kind, file_id, state FROM broken WHERE state!='replaced'")}


def _set(b: dict, **f):
    b.update(f, updated=time.time())
    f["updated"] = b["updated"]
    db.exec(f"UPDATE broken SET {', '.join(k + '=?' for k in f)} WHERE id=?", (*f.values(), b["id"]))


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\bextracted\b", "", (name or "").lower()))


# --- choosing a release ------------------------------------------------------------------

def _reasons(x: dict) -> list[str]:
    return [r if isinstance(r, str) else str(r.get("reason") or r) for r in x.get("rejections") or []]


def wanted_languages(file: dict) -> set[str]:
    """The languages a new copy has to have: those of the sound of this file, as far as they are kept."""
    codes = {media.norm_lang(c) for c in re.split(r"[/,\s]+", (file.get("mediaInfo") or {}).get("audioLanguages") or "") if c}
    keep = set(media.audio_rules(db.get_settings())["keep"])
    names = {LANGUAGES[c] for c in (codes & keep or codes) if c in LANGUAGES}
    return names or {x["name"].lower() for x in file.get("languages") or [] if x.get("id", 0) > 0}


def choose(releases: list[dict], not_these: set[str], languages: set[str], episodes: set[int] | None,
           resolution: int = 0) -> dict | None:
    """The release Sonarr/Radarr would like best, if the broken file weren't there. One with a higher resolution
    than the file had (and than 1080p) only when there is nothing else: a profile that allows any quality would
    give 20 GB of 4K for an episode in 720p. And rather one without other languages: a dubbed release often has
    the dubbing as its default track."""
    good = []
    for r in releases:
        if not all(ONLY_OLD.match(x) for x in _reasons(r)) or _norm(r["title"]) in not_these or _whole_disc(r):
            continue
        if episodes is not None:  # exactly the episodes of this file: nothing else gets replaced along
            if r.get("fullSeason") or set(r.get("mappedEpisodeNumbers") or r.get("episodeNumbers") or []) != episodes:
                continue
        have = {x["name"].lower() for x in r.get("languages") or []}
        if languages and have and not have & {"unknown", "original"} and not languages <= have:
            continue
        extra = len(have - languages - {"unknown", "original"}) if languages else 0
        good.append((_resolution(r) > max(resolution, 1080), extra, r.get("releaseWeight") or 0, len(good), r))
    return min(good)[-1] if good else None


def same_again(releases: list[dict], names: set[str], tried: set[str]) -> dict | None:
    """The release the broken file came from, once more. The conversion may have done the damage, and then the
    release itself is fine. A score that got too low since doesn't count against what was good enough before."""
    return next((r for r in sorted(releases, key=lambda r: r.get("releaseWeight") or 0)
                 if _norm(r["title"]) in names - tried and not r.get("fullSeason")
                 and all(ONLY_OLD.match(x) or x.startswith("Custom Formats") for x in _reasons(r))), None)


def _whole_disc(r: dict) -> bool:
    """A complete Blu-ray (a folder or an image) or a raw recording: allowed by a profile that takes any quality,
    but no file that can take the place of this one."""
    q = (r.get("quality") or {}).get("quality") or {}
    return q.get("modifier") in ("brdisk", "rawhd") or q.get("name") in ("BR-DISK", "Raw-HD")


def _resolution(x: dict) -> int:
    return ((x.get("quality") or {}).get("quality") or {}).get("resolution") or 0


# --- marking --------------------------------------------------------------------------------

async def mark(kind: str, arr_id: int, path: str, title: str, subtitle: str, *, note: str = "",
               job_id: int | None = None, search_now: bool = True, wait: bool = True) -> dict:
    """Marks a file as broken, and searches for a new copy (which can take a minute; without `wait` in the
    background). The file itself is not touched."""
    app = "radarr" if kind == "movie" else "sonarr"
    if not arr.configured(app):
        raise RuntimeError(f"{app} not configured")
    # By path: the id a job remembers can belong to another file by now.
    file_id = await arr.find_file(kind, arr_id, path)
    if not file_id:
        raise RuntimeError(tr("gone"))
    b = active(kind, file_id)
    if not b:
        i = db.exec("INSERT INTO broken(kind, arr_id, file_id, path, title, subtitle, note, job_id, state, created, updated) "
                    "VALUES(?,?,?,?,?,?,?,?,'marked',?,?)",
                    (kind, arr_id, file_id, path, title, subtitle or "", note, job_id, time.time(), time.time()))
        b = db.one("SELECT * FROM broken WHERE id=?", (i,))
    if search_now and b["state"] in ("marked", "none"):
        if wait:
            await search(b)
        else:
            search_soon(b)
    return b


def search_soon(b: dict):
    _set(b, state="search", message="")

    async def run():
        await search(b)
        await report(b)
    task = asyncio.create_task(run())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def unmark(b: dict):
    db.exec("DELETE FROM broken WHERE id=?", (b["id"],))


# --- searching and following the download --------------------------------------------------

async def _history(b: dict) -> list[dict]:
    if b["kind"] == "movie":
        return await arr.api("radarr", "GET", "/history/movie", params={"movieId": b["arr_id"]}) or []
    return await arr.api("sonarr", "GET", "/history/series", params={"seriesId": b["arr_id"]}) or []


async def search(b: dict):
    """Searches for a new copy and lets Sonarr/Radarr download the best one."""
    async with _lock:
        app = _app(b)
        _set(b, state="search", message="")
        try:
            file = await arr.resolve_file(b["kind"], b["file_id"])
            if not file or arr.to_local(file["path"]) != b["path"]:
                _set(b, state="replaced", message=tr("broken_gone"))
                return
            tried = json.loads(b["tried"] or "[]")
            if len(tried) >= MAX_TRIES:
                _set(b, state="none", next=None, message=tr("broken_tries", n=len(tried)))
                return
            hist = await _history(b)
            if b["kind"] == "movie":
                params, episodes, ids = {"movieId": b["arr_id"]}, None, None
            else:
                eps = await arr.api(app, "GET", "/episode", params={"episodeFileId": b["file_id"]})
                if not eps:
                    raise RuntimeError(tr("gone"))
                params, episodes, ids = {"episodeId": eps[0]["id"]}, {e["episodeNumber"] for e in eps}, {e["id"] for e in eps}
            # The release the broken file came from, under any of the names it had: only when there is no other.
            names = {file.get("sceneName"), Path(b["path"]).stem, *tried}
            if b["job_id"] and (j := db.one("SELECT orig_path FROM jobs WHERE id=?", (b["job_id"],))) and j["orig_path"]:
                names.add(Path(j["orig_path"]).stem)
            came = [e for e in hist if e.get("eventType") == "downloadFolderImported"
                    and str((e.get("data") or {}).get("fileId")) == str(b["file_id"])]
            names |= {e.get("sourceTitle") for e in came}
            releases = await arr.api(app, "GET", "/release", params=params, timeout=300) or []
            languages = wanted_languages(file)
            names, before = {_norm(n) for n in names if n}, {_norm(n) for n in tried}
            r = choose(releases, names, languages, episodes, _resolution(file)) or same_again(releases, names, before)
            if not r:
                _set(b, state="none", next=time.time() + AGAIN,
                     message=tr("broken_none", n=len(releases), langs=", ".join(sorted(languages)) or "?"))
                return
            start = datetime.now(timezone.utc).timestamp() - 120
            # Remembered before the grab, so a restart in between doesn't pick it a second time.
            _set(b, tried=json.dumps([*tried, r["title"]]), release=r["title"], download_id=None, next=None)
            await arr.api(app, "POST", "/release", json={"guid": r["guid"], "indexerId": r["indexerId"]}, timeout=120)
            for _ in range(10):
                grab = next((e for e in await _history(b) if e.get("eventType") == "grabbed" and e.get("downloadId")
                             and e.get("sourceTitle") == r["title"] and _when(e) >= start
                             and (ids is None or e.get("episodeId") in ids)), None)
                if grab:
                    break
                await asyncio.sleep(2)
            else:
                raise RuntimeError(tr("broken_no_grab", app=app.capitalize()))
            _set(b, state="download", download_id=grab["downloadId"], message=tr("broken_download", release=r["title"]))
            log.info("Broken: %s; downloading %s", b["path"], r["title"])
        except (RuntimeError, httpx.HTTPError) as e:
            log.warning("Searching for a new copy of %s failed: %s", b["path"], e or type(e).__name__)
            _set(b, state="none", next=time.time() + 3600, message=str(e) or type(e).__name__)


def _when(e: dict) -> float:
    return datetime.fromisoformat(e["date"].replace("Z", "+00:00")).timestamp()


async def follow(b: dict):
    """Looks how the download of a new copy is going."""
    app = _app(b)
    events = [e for e in await _history(b) if e.get("downloadId") == b["download_id"]]
    if any(e["eventType"] == "downloadFolderImported" for e in events):
        await _done(b)
        return
    if any(e["eventType"] in ("downloadFailed", "downloadIgnored") for e in events):
        log.info("The download of %s failed; looking for another one", b["release"])
        await search(b)
        if b["state"] == "none":
            await report(b)
        return
    page = await arr.api(app, "GET", "/queue", params={"pageSize": 1000}) or {}
    rec = next((r for r in page.get("records", []) if r.get("downloadId") == b["download_id"]), None)
    if not rec:
        if time.time() - b["updated"] > LOST:
            await search(b)
        return
    if rec.get("trackedDownloadState") in ("importPending", "importBlocked") and rec.get("status") == "completed":
        await _import(b, rec)


async def _import(b: dict, rec: dict):
    """Sonarr/Radarr won't import a copy that is no upgrade by itself. When that is the only objection, tell them to."""
    app = _app(b)
    items = await arr.api(app, "GET", "/manualimport", timeout=120,
                          params={"downloadId": b["download_id"], "filterExistingFiles": "false"}) or []
    ids = None
    if b["kind"] != "movie":
        ids = {e["id"] for e in await arr.api(app, "GET", "/episode", params={"episodeFileId": b["file_id"]})}

    def ours(i):
        if b["kind"] == "movie":
            return (i.get("movie") or {}).get("id") == b["arr_id"]
        return bool(ids) and {e["id"] for e in i.get("episodes") or []} == ids
    fit = [i for i in items if ours(i) and all(ONLY_OLD.match(r) for r in _reasons(i))]
    if len(fit) != 1:
        why = [m for s in rec.get("statusMessages") or [] for m in s.get("messages") or []]
        msg = tr("broken_blocked", app=app.capitalize(), why="; ".join(why)[:300] or "?")
        if b["message"] != msg:
            _set(b, message=msg)
            await report(b)
        return
    i = fit[0]
    entry = {"path": i["path"], "folderName": i.get("folderName") or "", "quality": i["quality"],
             "languages": i.get("languages") or [], "releaseGroup": i.get("releaseGroup") or "",
             "indexerFlags": i.get("indexerFlags") or 0, "downloadId": b["download_id"]}
    entry.update({"movieId": b["arr_id"]} if b["kind"] == "movie" else {"seriesId": b["arr_id"], "episodeIds": sorted(ids)})
    cmd = await arr.api(app, "POST", "/command", json={"name": "ManualImport", "importMode": "auto", "files": [entry]})
    log.info("Importing %s over the broken file: %s", i["path"], await arr.wait_command(app, cmd, 1800))


async def _done(b: dict):
    _set(b, state="replaced", message=tr("broken_replaced", release=b["release"]))
    log.info("Replaced the broken %s by %s", b["path"], b["release"])
    if b["job_id"]:
        # The converted file is gone, so it no longer counts as saved; the new copy may be converted again.
        db.update_job(b["job_id"], status="redownload", stage="redownload", finished=time.time(),
                      message=(b["note"] + ". " if b["note"] else "") + b["message"])
    await arr.LIB.refresh_item("movie" if b["kind"] == "movie" else "series", b["arr_id"])
    await report(b)


async def report(b: dict):
    if not db.get_settings()["notify_enabled"]:
        return
    name = f"{b['title']} – {b['subtitle']}" if b["subtitle"] else b["title"]
    try:
        await auto.send(tr("broken_subject", title=b["title"]),
                        "\n".join(x for x in (name, b["note"], b["message"]) if x))
    except Exception:  # noqa: BLE001
        log.exception("Reporting %s failed", name)


async def tick():
    for b in db.q("SELECT * FROM broken WHERE state IN ('search', 'download') OR (state='none' AND next < ?)", (time.time(),)):
        try:
            if b["state"] == "download":
                await follow(b)
            elif not _lock.locked() and not _tasks:  # 'search' here: cut off by a restart
                await search(b)
                if b["state"] == "download":
                    await report(b)
        except Exception as e:  # noqa: BLE001
            log.warning("Following the new copy of %s failed: %s", b["path"], e or type(e).__name__)


async def loop():
    while True:
        await asyncio.sleep(60)
        try:
            await tick()
        except Exception:  # noqa: BLE001
            log.exception("Error in the loop for broken files")
