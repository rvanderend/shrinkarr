"""SQLite: jobs, settings and measurements for the estimates."""
import json
import re
import sqlite3
import threading
import time
from urllib.parse import urlsplit

from . import config

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,            -- movie | episode
    arr_id INTEGER NOT NULL,       -- movieId of seriesId
    file_id INTEGER NOT NULL,      -- movieFileId of episodeFileId
    title TEXT NOT NULL,
    subtitle TEXT DEFAULT '',
    path TEXT NOT NULL,
    preset TEXT NOT NULL,
    status TEXT NOT NULL,          -- queued | running | done | failed | skipped | cancelled
    stage TEXT DEFAULT '',
    progress REAL DEFAULT 0,
    fps REAL DEFAULT 0,
    speed REAL DEFAULT 0,
    eta REAL,
    cur_size INTEGER DEFAULT 0,
    size_before INTEGER DEFAULT 0,
    size_after INTEGER,
    est_size INTEGER,
    est_seconds REAL,
    message TEXT DEFAULT '',
    log TEXT DEFAULT '',
    position REAL NOT NULL,
    created REAL NOT NULL,
    started REAL,
    finished REAL
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    preset TEXT NOT NULL, bucket TEXT NOT NULL, codec TEXT NOT NULL,
    ratio REAL, fps REAL, source TEXT NOT NULL, created REAL NOT NULL,
    encoder TEXT NOT NULL DEFAULT 'qsv'
);
-- What an attempt found out about a file, so it doesn't count as "to do" again: kept apart from the
-- jobs, which can be cleared from the history.
CREATE TABLE IF NOT EXISTS outcomes (
    kind TEXT NOT NULL,            -- movie | episode
    file_id INTEGER NOT NULL,      -- movieFileId of episodeFileId
    size INTEGER NOT NULL,         -- the size then: another size is another file
    preset TEXT NOT NULL,
    result TEXT NOT NULL,          -- no_gain | damaged | no_target (forced: VMAF not reachable)
    size_after INTEGER,            -- size of the new version (no_gain)
    created REAL NOT NULL,
    PRIMARY KEY (kind, file_id)
);
-- Files marked as broken, and the new copy on its way; see broken.
CREATE TABLE IF NOT EXISTS broken (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL, arr_id INTEGER NOT NULL, file_id INTEGER NOT NULL,
    path TEXT NOT NULL, title TEXT NOT NULL, subtitle TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',  -- what is wrong with it
    job_id INTEGER,                 -- the conversion that made it, if any
    state TEXT NOT NULL,            -- marked | search | download | none | replaced
    message TEXT NOT NULL DEFAULT '',
    tried TEXT, release TEXT, download_id TEXT, next REAL,
    created REAL NOT NULL, updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS samples (
    key TEXT PRIMARY KEY,          -- kind:id:preset (preset "force": a quality measurement)
    ratio REAL NOT NULL, fps REAL NOT NULL, created REAL NOT NULL,
    q INTEGER, vmaf REAL           -- force: the quality value picked and the VMAF it reached
);
"""


# Jobs that were running when the service stopped go back into the queue. With stage 'update' the file was
# (perhaps) already replaced: the worker finishes those first.
REQUEUE = ("UPDATE jobs SET status='queued', progress=0, "
           "stage=CASE WHEN stage='update' OR swap IS NOT NULL THEN 'update' ELSE '' END WHERE status='running'")


def requeue_running():
    if one("SELECT 1 FROM jobs WHERE status='running'"):
        exec(REQUEUE)


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(config.DATA_DIR / "shrinkarr.db", check_same_thread=False, isolation_level=None)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.executescript(SCHEMA)
        cols = {r[1] for r in _conn.execute("PRAGMA table_info(jobs)")}
        if "source" not in cols:
            _conn.execute("ALTER TABLE jobs ADD COLUMN source TEXT NOT NULL DEFAULT 'manual'")
        if "not_before" not in cols:
            _conn.execute("ALTER TABLE jobs ADD COLUMN not_before REAL")
        # force: re-encode video that is already efficient, to a VMAF target. video: 1 if the video was
        # re-encoded, 0 if only the audio was converted (NULL for jobs from before this column).
        # swap: what replacing the file is about to do (JSON), from the copy until it is done; see worker._recover.
        # hidden: removed from the history list, but still needed for the totals and the kept original.
        # checked, check_result: when the picture of the converted file was checked for holes, and what that
        # found (JSON); see recheck.
        for col in ("kept_path TEXT", "kept_until REAL", "orig_path TEXT", "renamed TEXT",
                    "checked REAL", "check_result TEXT",
                    "swap TEXT", "force INTEGER NOT NULL DEFAULT 0", "video INTEGER", "hidden INTEGER NOT NULL DEFAULT 0"):
            if col.split()[0] not in cols:
                _conn.execute(f"ALTER TABLE jobs ADD COLUMN {col}")
        scols = {r[1] for r in _conn.execute("PRAGMA table_info(samples)")}
        for col in ("q INTEGER", "vmaf REAL"):
            if col.split()[0] not in scols:
                _conn.execute(f"ALTER TABLE samples ADD COLUMN {col}")
        if "encoder" not in {r[1] for r in _conn.execute("PRAGMA table_info(observations)")}:
            _conn.execute("ALTER TABLE observations ADD COLUMN encoder TEXT NOT NULL DEFAULT 'qsv'")
        _migrate(_conn)
        _backfill_outcomes(_conn)
        _conn.execute(REQUEUE)
    return _conn


def _migrate(c: sqlite3.Connection):
    """Take over settings of installs configured through config.env, once."""
    have = {r[0]: json.loads(r[1]) for r in c.execute("SELECT key, value FROM settings")}
    if "_migrated_env" in have:
        return
    legacy = config.legacy_env()
    for k, v in legacy.items():
        if k not in have:
            c.execute("INSERT INTO settings(key, value) VALUES(?, ?)", (k, json.dumps(v)))
    if have.get("notify_method") == "mailrise":  # old name for sending through an SMTP relay
        c.execute("UPDATE settings SET value=? WHERE key='notify_method'", (json.dumps("email"),))
        if "notify_enabled" not in have:  # was on by default
            c.execute("INSERT INTO settings(key, value) VALUES('notify_enabled', 'true')")
    if (legacy.get("sonarr_url") or legacy.get("radarr_url")) and "setup_done" not in have:
        c.execute("INSERT INTO settings(key, value) VALUES('setup_done', 'true')")
    c.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('_migrated_env', 'true')")


def _backfill_outcomes(c: sqlite3.Connection):
    """Outcomes of jobs from before this table, once: read from their messages (in either language)."""
    if c.execute("SELECT 1 FROM settings WHERE key='_outcomes_backfilled'").fetchone():
        return
    for j in c.execute("SELECT kind, file_id, size_before, preset, status, stage, message, finished FROM jobs "
                       "WHERE status IN ('skipped','failed') ORDER BY id").fetchall():
        msg, size_after = j["message"] or "", None
        if j["status"] == "failed":
            if j["stage"] != "damaged":
                continue
            result = "damaged"
        elif m := re.match(r"(?:Too little gain|Te weinig winst) \((-?\d+)%", msg):
            result, size_after = "no_gain", int(j["size_before"] * (1 - int(m[1]) / 100))
        elif m := re.match(r"(?:The new version was|Nieuwe versie werd) (\d+)% (?:larger|groter)", msg):
            result, size_after = "no_gain", int(j["size_before"] * (1 + int(m[1]) / 100))
        else:
            continue
        c.execute("INSERT OR REPLACE INTO outcomes(kind, file_id, size, preset, result, size_after, created) "
                  "VALUES(?,?,?,?,?,?,?)", (j["kind"], j["file_id"], j["size_before"], j["preset"], result,
                                            size_after, j["finished"] or time.time()))
    c.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('_outcomes_backfilled', 'true')")


def q(sql: str, args=()) -> list[dict]:
    with _lock:
        return [dict(r) for r in conn().execute(sql, args).fetchall()]


def one(sql: str, args=()) -> dict | None:
    rows = q(sql, args)
    return rows[0] if rows else None


def exec(sql: str, args=()) -> int:
    with _lock:
        cur = conn().execute(sql, args)
        return cur.lastrowid


# --- settings --------------------------------------------------------------

_settings_cache: dict | None = None


def get_settings() -> dict:
    global _settings_cache
    if _settings_cache is None:
        s = dict(config.DEFAULT_SETTINGS)
        for r in q("SELECT key, value FROM settings WHERE key NOT LIKE '\\_%' ESCAPE '\\'"):
            if r["key"] in s:
                s[r["key"]] = json.loads(r["value"])
        _settings_cache = s
    return dict(_settings_cache)


def host_of(url: str) -> str:
    """The host name in a URL or a plain host (smtp_host)."""
    url = (url or "").strip()
    try:
        return (urlsplit(url if "://" in url else f"//{url}").hostname or "").lower()
    except ValueError:
        return ""


def set_settings(values: dict) -> dict:
    global _settings_cache
    # A stored key or password belongs to one server: with another host it has to be filled in again,
    # or whoever can change the address could have it sent to a server of their own.
    old = get_settings()
    for host_key, secret in config.SECRET_HOSTS.items():
        if host_key in values and old[secret] and old[host_key] and host_of(values[host_key]) != host_of(old[host_key]):
            new = values.get(secret)
            if not new or "•" in new:
                values = {**values, secret: ""}
    for k, v in values.items():
        if k not in config.DEFAULT_SETTINGS:
            continue
        if k in config.SECRET_SETTINGS and isinstance(v, str):
            if "•" in v:
                continue  # masked value from the web UI: leave unchanged
            v = v.strip()
        if isinstance(v, str) and k.endswith("_url"):
            v = v.strip().rstrip("/")
        exec("INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)", (k, json.dumps(v)))
    _settings_cache = None
    return get_settings()


# --- internal state (not shown in the settings) -----------------------------

def get_state(key: str, default=None):
    r = one("SELECT value FROM settings WHERE key=?", ("_" + key,))
    return json.loads(r["value"]) if r else default


def set_state(key: str, value):
    exec("INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)", ("_" + key, json.dumps(value)))


# --- jobs ------------------------------------------------------------------

def update_job(job_id: int, **fields):
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    exec(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))


def add_job(**f) -> int:
    pos = (one("SELECT MAX(position) AS p FROM jobs")["p"] or 0) + 1
    f.update(status="queued", position=pos, created=time.time())
    cols = ", ".join(f)
    return exec(f"INSERT INTO jobs({cols}) VALUES({', '.join('?' * len(f))})", tuple(f.values()))


def active_job_for(kind: str, file_id: int) -> dict | None:
    return one("SELECT * FROM jobs WHERE kind=? AND file_id=? AND status IN ('queued','running')", (kind, file_id))


def set_outcome(job: dict, result: str, size_after: int | None = None):
    exec("INSERT OR REPLACE INTO outcomes(kind, file_id, size, preset, result, size_after, created) "
         "VALUES(?,?,?,?,?,?,?)",
         (job["kind"], job["file_id"], job["size_before"], job["preset"], result, size_after, time.time()))


def clear_outcome(kind: str, file_id: int, preset: str):
    exec("DELETE FROM outcomes WHERE kind=? AND file_id=? AND preset=?", (kind, file_id, preset))


def reencoded() -> set[tuple]:
    """(kind, file_id) of files whose video Shrinkarr re-encoded itself. A job from before the video column
    counts as re-encoded: better to leave a file alone once too often than to encode it a second time."""
    return {(r["kind"], r["file_id"]) for r in
            q("SELECT kind, file_id FROM jobs WHERE status='done' AND COALESCE(video, 1)=1")}


def outcomes() -> dict[tuple, dict]:
    return {(r["kind"], r["file_id"]): r for r in q("SELECT * FROM outcomes")}


# --- measurements for the estimates ----------------------------------------

def add_observation(preset, bucket, codec, ratio, fps, source, encoder):
    if ratio is not None and not 0.05 < ratio < 1.2:
        ratio = None  # unreliable measurement
    exec("INSERT INTO observations(preset, bucket, codec, ratio, fps, source, created, encoder) "
         "VALUES(?,?,?,?,?,?,?,?)", (preset, bucket, codec, ratio, fps, source, time.time(), encoder))


def observations(encoder: str | None = None) -> list[dict]:
    if encoder:
        return q("SELECT * FROM observations WHERE encoder=? ORDER BY id DESC LIMIT 500", (encoder,))
    return q("SELECT * FROM observations ORDER BY id DESC LIMIT 500")


def get_sample(key: str) -> dict | None:
    return one("SELECT * FROM samples WHERE key=?", (key,))


def delete_sample(key: str):
    exec("DELETE FROM samples WHERE key=?", (key,))


def set_sample(key: str, ratio: float, fps: float, q: int | None = None, vmaf: float | None = None):
    exec("INSERT OR REPLACE INTO samples(key, ratio, fps, created, q, vmaf) VALUES(?,?,?,?,?,?)",
         (key, ratio, fps, time.time(), q, vmaf))
