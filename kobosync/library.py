"""The library: every book under the watched folder, kept in a small SQLite file.

Each book has a UUID that the Kobo knows it by. It survives renames and moves
inside the folder (matched by content), and a book deleted and added back
gets its old UUID, so reading progress is not lost.

Changes are numbered from one counter (`rev`). The Kobo's sync token carries
the last number it has seen, so each sync sends only what changed since.
"""
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid as uuidlib
from contextlib import contextmanager

from . import config, epub, kepub

log = logging.getLogger("kobosync")
SYNCABLE = ("epub", "kepub")          # what the Kobo's sync can download
_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS books (
    uuid TEXT PRIMARY KEY,
    path TEXT,                  -- relative to the library; NULL once the file is gone
    fmt TEXT NOT NULL,          -- epub, kepub or pdf
    size INTEGER, mtime REAL, sha1 TEXT,
    title TEXT, authors TEXT, description TEXT, publisher TEXT, language TEXT,
    pubdate TEXT, series TEXT, series_index REAL,
    has_cover INTEGER DEFAULT 0, fixed_layout INTEGER DEFAULT 0,
    error TEXT,                 -- the file could not be read as a book
    added TEXT, modified TEXT,
    rev INTEGER NOT NULL,       -- last change
    first_rev INTEGER,          -- when it was last offered to the Kobo as new (NULL: never)
    ready INTEGER DEFAULT 1,    -- 0 while a KEPUB copy is being made
    kepub_path TEXT, kepub_size INTEGER, kepub_error TEXT,
    on_kobo INTEGER DEFAULT 0,  -- 1: chosen for the Kobo; 0: not, or removed on the device
    removed INTEGER DEFAULT 0,  -- the file left the library folder
    state TEXT, state_rev INTEGER DEFAULT 0,   -- reading state reported by the Kobo
    status TEXT, progress REAL
);
CREATE INDEX IF NOT EXISTS books_rev ON books(rev);
-- uploads marked "send to the Kobo", until the scan finds them
CREATE TABLE IF NOT EXISTS wanted (path TEXT PRIMARY KEY);
CREATE INDEX IF NOT EXISTS books_sha1 ON books(sha1);
"""


def fmt_of(name):
    low = name.lower()
    if low.endswith(".kepub.epub") or low.endswith(".kepub"):
        return "kepub"
    return {".epub": "epub", ".pdf": "pdf"}.get(os.path.splitext(low)[1])


def kobo_time(ts=None):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def library_dir(cfg):
    return config.expand(cfg["library"])


def db_file(cfg):
    return os.path.join(config.work_dir(cfg), "library.sqlite3")


@contextmanager
def opened(cfg):
    """One transaction on the library database. Calls are serialised."""
    with _lock:
        con = sqlite3.connect(db_file(cfg), timeout=30)
        con.row_factory = sqlite3.Row
        try:
            con.executescript(SCHEMA)
            if not con.execute("SELECT 1 FROM meta WHERE key='epoch'").fetchone():
                # A new database must not trust a Kobo token from an old one.
                con.execute("INSERT INTO meta VALUES ('epoch', ?), ('rev', '0')",
                            (uuidlib.uuid4().hex[:8],))
            with con:
                yield con
        finally:
            con.close()


def bump(con):
    rev = int(con.execute("SELECT value FROM meta WHERE key='rev'").fetchone()[0]) + 1
    con.execute("UPDATE meta SET value=? WHERE key='rev'", (str(rev),))
    return rev


def current_rev(con):
    return int(con.execute("SELECT value FROM meta WHERE key='rev'").fetchone()[0])


def epoch(con):
    return con.execute("SELECT value FROM meta WHERE key='epoch'").fetchone()[0]


def sha1(path):
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------- scan
def _walk(root):
    """{relative path: (size, mtime)} of every book file under root."""
    found = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for name in filenames:
            if name.startswith(".") or name.startswith("partial-") or not fmt_of(name):
                continue
            full = os.path.join(dirpath, name)
            try:
                st = os.stat(full)
            except OSError:
                continue
            found[os.path.relpath(full, root)] = (st.st_size, st.st_mtime)
    return found


def _read(full, fmt):
    """Metadata for one file; a broken EPUB is recorded, not skipped."""
    stem = os.path.basename(full)
    stem = re.sub(r"(\.kepub)?\.(epub|pdf|kepub)$", "", stem, flags=re.I)
    info = {"title": stem, "authors": [], "description": "", "publisher": "", "language": "en",
            "pubdate": "", "series": "", "series_index": None, "uuid": None,
            "has_cover": False, "fixed_layout": False, "error": None}
    if fmt in SYNCABLE:
        try:
            info.update({k: v for k, v in epub.read(full).items() if v or k == "has_cover"})
        except epub.NotAnEpub as e:
            info["error"] = f"Not a readable EPUB: {e}"
    if not info["authors"]:
        m = re.match(r"(.+?) - (.+)", stem)      # "Author - Title.epub"
        if m and info["title"] == stem:
            info["authors"], info["title"] = [m.group(1)], m.group(2)
    return info


def _needs_kepub(cfg, fmt, info):
    return (fmt == "epub" and cfg.get("kepub") and not info["error"]
            and not info["fixed_layout"] and kepub.kepubify() is not None)


def _fields(cfg, rel, fmt, size, mtime, digest, info):
    return {"path": rel, "fmt": fmt, "size": size, "mtime": mtime, "sha1": digest,
            "title": info["title"], "authors": json.dumps(info["authors"]),
            "description": info["description"], "publisher": info["publisher"],
            "language": info["language"], "pubdate": info["pubdate"], "series": info["series"],
            "series_index": info["series_index"], "has_cover": int(info["has_cover"]),
            "fixed_layout": int(info["fixed_layout"]), "error": info["error"],
            "modified": kobo_time(), "ready": 0 if _needs_kepub(cfg, fmt, info) else 1,
            "kepub_path": None, "kepub_size": None, "kepub_error": None, "removed": 0}


def _update(con, uuid, fields):
    cols = ", ".join(f"{k}=?" for k in fields)
    con.execute(f"UPDATE books SET {cols} WHERE uuid=?", (*fields.values(), uuid))


def _chosen(cfg, con, rel):
    """Does a book just found in the folder go to the Kobo? Only when it was
    uploaded with "send to the Kobo", or every new book is sent."""
    wanted = con.execute("SELECT 1 FROM wanted WHERE path=?", (rel,)).fetchone()
    con.execute("DELETE FROM wanted WHERE path=?", (rel,))
    return bool(wanted or cfg.get("send_new"))


def want(cfg, rel):
    """Send the book that is about to appear at rel (an upload) to the Kobo."""
    with opened(cfg) as con:
        con.execute("INSERT OR IGNORE INTO wanted VALUES (?)", (rel,))


_scanning = threading.Lock()


def scan(cfg):
    """Bring the database in line with the folder. Returns a summary.
    One scan at a time: the watcher and the Scan button can overlap."""
    with _scanning:
        return _scan(cfg)


def _scan(cfg):
    """Bring the database in line with the folder. Returns a summary."""
    root = library_dir(cfg)
    if not os.path.isdir(root):
        raise FileNotFoundError(f"The library folder {root} is not there.")
    files = _walk(root)
    with opened(cfg) as con:
        known = {r["path"]: dict(r) for r in
                 con.execute("SELECT uuid, path, size, mtime, sha1, title, authors FROM books "
                                  "WHERE path IS NOT NULL")}
    new = [p for p in files if p not in known]
    changed = [p for p in files if p in known and (known[p]["size"], known[p]["mtime"]) != files[p]]
    gone = {p: known[p] for p in known if p not in files}

    # The slow part (hashing, unzipping) happens outside the database lock.
    looked_at = {}
    for rel in new + changed:
        full = os.path.join(root, rel)
        try:
            digest = sha1(full)
        except OSError:
            continue        # vanished or unreadable mid-scan; next scan sees it
        unchanged = rel in known and known[rel]["sha1"] == digest
        looked_at[rel] = (digest, None if unchanged else _read(full, fmt_of(rel)))

    summary = {"added": 0, "changed": 0, "moved": 0, "removed": 0}
    with opened(cfg) as con:
        gone_by_sha = {}
        for row in gone.values():
            gone_by_sha.setdefault(row["sha1"], []).append(row)
        for rel in changed:
            if rel not in looked_at:
                continue
            digest, info = looked_at[rel]
            size, mtime = files[rel]
            if info is None:          # touched, not changed
                _update(con, known[rel]["uuid"], {"size": size, "mtime": mtime})
                continue
            fields = _fields(cfg, rel, fmt_of(rel), size, mtime, digest, info)
            _update(con, known[rel]["uuid"], {**fields, "rev": bump(con)})
            summary["changed"] += 1
        for rel in new:
            if rel not in looked_at:
                continue
            digest, info = looked_at[rel]
            size, mtime = files[rel]
            if gone_by_sha.get(digest):           # moved or renamed in the folder
                row = gone_by_sha[digest].pop()
                del gone[row["path"]]
                moved = {"path": rel, "size": size, "mtime": mtime}
                # A name like "Author - Title.pdf" is where a PDF's title comes
                # from, so renaming the file is how its title gets fixed.
                names = {"title": info["title"], "authors": json.dumps(info["authors"])}
                if names != {"title": row["title"], "authors": row["authors"]}:
                    moved.update(names, rev=bump(con), modified=kobo_time())
                _update(con, row["uuid"], moved)
                summary["moved"] += 1
                continue
            fields = _fields(cfg, rel, fmt_of(rel), size, mtime, digest, info)
            # Deleted earlier and back again (same file, or a new copy of the same
            # book): keep its UUID so the Kobo's reading position still applies.
            back = con.execute("SELECT uuid FROM books WHERE path IS NULL AND sha1=? LIMIT 1",
                               (digest,)).fetchone()
            if not back and info["uuid"]:
                back = con.execute("SELECT uuid FROM books WHERE path IS NULL AND uuid=?",
                                   (info["uuid"],)).fetchone()
            chosen = _chosen(cfg, con, rel)
            if back:
                rev = bump(con)
                fields.update(rev=rev, on_kobo=int(chosen))
                if chosen:
                    fields["first_rev"] = rev if fields["ready"] else None
                _update(con, back["uuid"], fields)
                summary["added"] += 1
                continue
            uid = info["uuid"]
            if not uid or con.execute("SELECT 1 FROM books WHERE uuid=?", (uid,)).fetchone():
                uid = str(uuidlib.uuid4())     # no UUID in the book, or a second copy
            rev = bump(con)
            fields.update(uuid=uid, rev=rev, added=kobo_time(), on_kobo=int(chosen),
                          first_rev=rev if fields["ready"] and chosen else None)
            con.execute(f"INSERT INTO books ({', '.join(fields)}) VALUES "
                        f"({', '.join('?' * len(fields))})", tuple(fields.values()))
            summary["added"] += 1
        for row in gone.values():
            _update(con, row["uuid"], {"path": None, "removed": 1, "rev": bump(con),
                                       "modified": kobo_time()})
            summary["removed"] += 1
    return summary


def convert_pending(cfg, limit=None):
    """Make KEPUB copies of books waiting for one. A book reaches the Kobo only
    after this, so it is offered once, in its final format. Every EPUB is
    converted, chosen or not, so choosing one later sends it at once."""
    with opened(cfg) as con:
        rows = [dict(r) for r in con.execute(
            "SELECT uuid, path, fmt, error, fixed_layout FROM books "
            "WHERE ready=0 AND path IS NOT NULL ORDER BY rev")]
    done = 0
    for row in rows[:limit]:
        fields = {"ready": 1}
        info = {"error": row["error"], "fixed_layout": row["fixed_layout"]}
        if _needs_kepub(cfg, row["fmt"], info):
            dest = os.path.join(config.work_dir(cfg, "kepub"), row["uuid"] + ".kepub.epub")
            try:
                kepub.convert(os.path.join(library_dir(cfg), row["path"]), dest)
                fields.update(kepub_path=dest, kepub_size=os.path.getsize(dest), kepub_error=None)
            except (RuntimeError, OSError) as e:
                log.warning("KEPUB conversion failed for %s: %s", row["path"], e)
                fields.update(kepub_path=None, kepub_error=str(e))   # sent as EPUB instead
        with opened(cfg) as con:
            still = con.execute("SELECT path, first_rev, on_kobo FROM books WHERE uuid=?",
                                (row["uuid"],)).fetchone()
            if not still or still["path"] != row["path"]:
                continue            # moved or deleted meanwhile; the next scan deals with it
            rev = bump(con)
            first = still["first_rev"] or (rev if still["on_kobo"] else None)
            _update(con, row["uuid"], {**fields, "rev": rev, "first_rev": first})
        done += 1
    return done


# -------------------------------------------------------------------- lookups
def kobo_state(r, synced):
    """Where a book stands with the Kobo, given the last change it synced:
    on (it has it), sending (next sync), removing (next sync), off."""
    offered = r["first_rev"] is not None and r["first_rev"] <= synced
    if r["on_kobo"]:
        return "on" if offered and r["ready"] else "sending"
    return "removing" if offered and r["rev"] > synced and not r["removed"] else "off"


def synced_rev(con):
    row = con.execute("SELECT value FROM meta WHERE key='synced_rev'").fetchone()
    return int(row[0]) if row else 0


def view(row, synced=0):
    """A book as the web app shows it."""
    r = dict(row)
    return {"uuid": r["uuid"], "title": r["title"], "authors": json.loads(r["authors"] or "[]"),
            "series": r["series"], "series_index": r["series_index"], "fmt": r["fmt"],
            "path": r["path"], "size": r["size"], "added": r["added"],
            "description": epub.plain(r["description"])[:2000],
            "has_cover": bool(r["has_cover"]), "error": r["error"],
            "ready": bool(r["ready"]), "kepub": bool(r["kepub_path"]),
            "kepub_error": r["kepub_error"], "on_kobo": bool(r["on_kobo"]),
            "kobo": kobo_state(r, synced) if r["fmt"] in SYNCABLE and not r["error"] else "off",
            "syncable": r["fmt"] in SYNCABLE and not r["error"],
            "status": r["status"], "progress": r["progress"]}


def books(cfg):
    with opened(cfg) as con:
        synced = synced_rev(con)
        return [view(r, synced) for r in con.execute(
            "SELECT * FROM books WHERE path IS NOT NULL ORDER BY added DESC, title")]


def book(cfg, uid):
    with opened(cfg) as con:
        row = con.execute("SELECT * FROM books WHERE uuid=?", (uid,)).fetchone()
        return view(row, synced_rev(con)) if row else None


def get(cfg, uid):
    with opened(cfg) as con:
        row = con.execute("SELECT * FROM books WHERE uuid=?", (uid,)).fetchone()
    return dict(row) if row else None


def find_copy(cfg, digest):
    """(uuid, path) of a book in the library with exactly this content, or None."""
    with opened(cfg) as con:
        row = con.execute("SELECT uuid, path FROM books WHERE sha1=? AND path IS NOT NULL",
                          (digest,)).fetchone()
    return (row["uuid"], row["path"]) if row else None


def file_for(cfg, row, fmt):
    """The file to send for a book in a format, or None."""
    if not row or not row["path"]:
        return None
    if fmt == "kepub" and row["kepub_path"] and os.path.isfile(row["kepub_path"]):
        return row["kepub_path"]
    if fmt == row["fmt"] or (fmt == "epub" and row["fmt"] == "kepub"):
        full = os.path.join(library_dir(cfg), row["path"])
        return full if os.path.isfile(full) else None
    return None


def set_on_kobo(cfg, uid, on, from_device=False):
    """Choose a book for the Kobo (it goes at the next sync), or take it off
    (it leaves at the next sync). Returns False for an unknown book.

    When the Kobo itself removed it, nothing needs telling, so the change is
    not numbered; otherwise the next sync carries it."""
    return set_many(cfg, [uid], on, from_device) == 1


def set_many(cfg, uids, on, from_device=False):
    """set_on_kobo for several books; returns how many there were."""
    found = 0
    with opened(cfg) as con:
        for uid in uids:
            row = con.execute("SELECT on_kobo, ready, path FROM books WHERE uuid=?",
                              (uid,)).fetchone()
            if not row or not row["path"]:
                continue
            found += 1
            if bool(row["on_kobo"]) == bool(on):
                continue
            if from_device:
                con.execute("UPDATE books SET on_kobo=? WHERE uuid=?", (int(on), uid))
                continue
            rev = bump(con)
            fields = {"on_kobo": int(on), "rev": rev}
            if on:      # offered afresh, as a new book (once any KEPUB copy is made)
                fields["first_rev"] = rev if row["ready"] else None
            _update(con, uid, fields)
    return found


def set_aside(cfg, uid):
    """Take a book out of the library: the file goes to the set-aside folder
    in the work dir, never straight to deletion. The Kobo removes it at its
    next sync."""
    row = get(cfg, uid)
    if not row or not row["path"]:
        raise ValueError("That book is no longer in the library.")
    src = os.path.join(library_dir(cfg), row["path"])
    dest = unique_path(os.path.join(config.work_dir(cfg, "set-aside"), os.path.basename(src)))
    shutil.move(src, dest)
    with opened(cfg) as con:
        _update(con, uid, {"path": None, "removed": 1, "rev": bump(con), "modified": kobo_time()})
    return dest


def save_state(cfg, uid, state):
    """Store the reading state the Kobo sent, merged over what we had."""
    with opened(cfg) as con:
        row = con.execute("SELECT state FROM books WHERE uuid=?", (uid,)).fetchone()
        if not row:
            return None
        merged = json.loads(row["state"] or "{}")
        for key in ("CurrentBookmark", "Statistics", "StatusInfo"):
            if state.get(key):
                merged[key] = {**merged.get(key, {}), **state[key], "LastModified": kobo_time()}
        merged["LastModified"] = merged["PriorityTimestamp"] = kobo_time()
        status = (merged.get("StatusInfo") or {}).get("Status")
        progress = (merged.get("CurrentBookmark") or {}).get("ProgressPercent")
        if status == "Finished":
            progress = 100
        con.execute("UPDATE books SET state=?, state_rev=?, status=?, progress=? WHERE uuid=?",
                    (json.dumps(merged), bump(con), status, progress, uid))
    return merged


# ------------------------------------------------------------------- uploads
def safe_name(name):
    name = os.path.basename(name.replace("\\", "/")).strip()
    name = re.sub(r"[\x00-\x1f/:]", "_", name)
    if not name or name.startswith("."):
        raise ValueError("That file name can't be used.")
    return name


def unique_path(path):
    if not os.path.exists(path):
        return path
    base, ext = path, ""
    for suffix in (".kepub.epub", ".epub", ".pdf", ".kepub"):
        if path.lower().endswith(suffix):
            base, ext = path[:-len(suffix)], path[-len(suffix):]
            break
    else:
        base, ext = os.path.splitext(path)
    n = 2
    while os.path.exists(f"{base} ({n}){ext}"):
        n += 1
    return f"{base} ({n}){ext}"


# ------------------------------------------------------------------ watching
class Watcher:
    """Scans the folder every scan_seconds, or at once when woken."""

    def __init__(self):
        self.wake = threading.Event()
        self.state = {"last_scan": None, "last_change": None, "error": None, "scanning": False}
        self.thread = None

    def start(self):
        if not self.thread:
            self.thread = threading.Thread(target=self._run, name="watcher", daemon=True)
            self.thread.start()

    def poke(self):
        self.wake.set()

    def run_once(self):
        cfg = config.load()
        if not config.is_configured(cfg):
            return None
        self.state["scanning"] = True
        try:
            summary = scan(cfg)
            if any(summary.values()):
                log.info("library: %s", summary)
                self.state["last_change"] = time.time()
            # convert a few at a time so new files are noticed between conversions
            while convert_pending(cfg, limit=5):
                pass
            self.state["error"] = None
            return summary
        except Exception as e:     # keep watching; the page shows the error
            log.exception("scan failed")
            self.state["error"] = str(e)
        finally:
            self.state["scanning"] = False
            self.state["last_scan"] = time.time()

    def _run(self):
        while True:
            self.run_once()
            try:
                wait = max(5, int(config.load().get("scan_seconds") or 30))
            except (TypeError, ValueError):
                wait = 30
            self.wake.wait(wait)
            self.wake.clear()


watcher = Watcher()
