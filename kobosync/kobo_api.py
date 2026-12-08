"""What the Kobo talks to, on the WiFi-facing port.

The Kobo's `api_endpoint` (in .kobo/Kobo/Kobo eReader.conf) is set to
http://<this machine>:<kobo_port>/kobo/<token>. From then on the Kobo's Sync
asks us for its library: we answer with the books in the watched folder and
pass the rest to the Kobo store. Nothing outside /kobo/<token>/ and the
plain download page at /books/<token> is served on this port.
"""
import base64
import binascii
import collections
import json
import logging
import os
import re
import secrets
import time
import unicodedata
import uuid as uuidlib
from urllib.parse import quote, urlencode

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from . import config, images, library, store

log = logging.getLogger("kobosync")
app = FastAPI(title="KoboSync (Kobo)", docs_url=None, redoc_url=None, openapi_url=None)
SYNC_LIMIT = 100
TOKEN_HEADER = "x-kobo-synctoken"
LANGS = {"eng": "en", "fra": "fr", "fre": "fr", "deu": "de", "ger": "de", "spa": "es", "ita": "it",
         "nld": "nl", "dut": "nl", "por": "pt", "jpn": "ja", "swe": "sv", "dan": "da", "nor": "no",
         "fin": "fi", "pol": "pl", "rus": "ru", "zho": "zh", "chi": "zh", "tur": "tr", "kor": "ko"}

# What the Kobo has been doing, for the Kobo page of the web app.
activity = collections.deque(maxlen=60)
device = {"last_seen": None, "agent": None, "last_sync": None, "last_sent": 0, "last_download": None}


def busy():
    """A Kobo mid-sync or mid-download would be cut off by a restart."""
    return bool(device["last_seen"] and time.time() - device["last_seen"] < 90)


@app.middleware("http")
async def record(request: Request, call_next):
    path = request.url.path
    response = await call_next(request)
    if path.startswith("/kobo/") or path.startswith("/books/"):
        shown = re.sub(r"^/(kobo|books)/[^/]+", r"/\1/…", path)
        activity.appendleft({"t": time.time(), "method": request.method, "path": shown,
                             "status": response.status_code})
        if response.status_code != 404 or "/v1/" in path:
            device["last_seen"] = time.time()
            device["agent"] = request.headers.get("user-agent")
        log.info("kobo %s %s -> %s", request.method, shown, response.status_code)
    return response


def authed(token):
    cfg = config.load()
    if not cfg.get("kobo_token") or not secrets.compare_digest(token, cfg["kobo_token"]) \
            or not config.is_configured(cfg):
        raise HTTPException(404)
    return cfg


def base_url(request, token):
    return f"{str(request.base_url).rstrip('/')}/kobo/{token}"


def store_on(cfg):
    return bool(cfg.get("kobo_store"))


# ----------------------------------------------------------------- the store
def _proxy(request, body, path):
    """Pass a request we don't handle to the Kobo store, or answer {} when
    the store is off or out of reach."""
    cfg = config.load()
    if not store_on(cfg):
        return JSONResponse({})
    if request.method == "GET":
        return RedirectResponse(store.url_for(path, request.url.query), status_code=307)
    try:
        reply = store.request(request.method, path, request.headers, body, request.url.query)
    except store.StoreError as e:
        log.warning("Kobo store unreachable for %s: %s", path, e)
        return JSONResponse({})
    return Response(reply.body, reply.status, store.passthrough_headers(reply))


def _store_path(request, token):
    return request.url.path.split(f"/kobo/{token}", 1)[1].lstrip("/")


# ------------------------------------------------------------- sync tokens
def read_token(header):
    """(rev, epoch, raw store token) from the Kobo's X-Kobo-SyncToken."""
    if not header:
        return 0, None, ""
    if "." in header:       # the Kobo store's own token, from before we were set up
        return 0, None, header
    try:
        data = json.loads(base64.b64decode(header + "=" * (-len(header) % 4)))
        if data.get("kobosync") == 1:
            return int(data.get("rev") or 0), data.get("epoch"), data.get("store") or ""
    except (binascii.Error, ValueError, TypeError, AttributeError):
        pass
    return 0, None, ""


def make_token(rev, epoch, store_token):
    raw = json.dumps({"kobosync": 1, "rev": rev, "epoch": epoch, "store": store_token})
    return base64.b64encode(raw.encode()).decode()


# ------------------------------------------------------------- book records
def _date(row):
    d = row["pubdate"] or ""
    m = re.match(r"(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?", d)
    if m:
        return f"{m.group(1)}-{m.group(2) or '01'}-{m.group(3) or '01'}T00:00:00Z"
    return row["added"]


def _language(row):
    lang = (row["language"] or "en").lower()
    return lang if len(lang) == 2 else LANGS.get(lang, "en")


def entitlement(row, removed=False):
    uid = row["uuid"]
    return {
        "Accessibility": "Full",
        "ActivePeriod": {"From": library.kobo_time()},
        "Created": row["added"],
        "CrossRevisionId": uid,
        "Id": uid,
        "IsRemoved": bool(removed),
        "IsHiddenFromArchive": False,
        "IsLocked": False,
        "LastModified": row["modified"],
        "OriginCategory": "Imported",
        "RevisionId": uid,
        "Status": "Active",
    }


def download_urls(row, prefix):
    uid = row["uuid"]
    if row["kepub_path"] or row["fmt"] == "kepub":
        return [{"Format": "KEPUB", "Size": row["kepub_size"] or row["size"],
                 "Url": f"{prefix}/download/{uid}/kepub", "Platform": "Generic"}]
    formats = ["EPUB3FL"] if row["fixed_layout"] else ["EPUB3", "EPUB"]
    return [{"Format": f, "Size": row["size"], "Url": f"{prefix}/download/{uid}/epub",
             "Platform": "Generic"} for f in formats]


def metadata(row, prefix):
    uid = row["uuid"]
    authors = json.loads(row["authors"] or "[]")
    meta = {
        "Categories": ["00000000-0000-0000-0000-000000000001"],
        "CoverImageId": uid,
        "CrossRevisionId": uid,
        "CurrentDisplayPrice": {"CurrencyCode": "USD", "TotalAmount": 0},
        "CurrentLoveDisplayPrice": {"TotalAmount": 0},
        "Description": row["description"] or None,
        "DownloadUrls": download_urls(row, prefix),
        "EntitlementId": uid,
        "ExternalIds": [],
        "Genre": "00000000-0000-0000-0000-000000000001",
        "IsEligibleForKoboLove": False,
        "IsInternetArchive": False,
        "IsPreOrder": False,
        "IsSocialEnabled": True,
        "Language": _language(row),
        "PhoneticPronunciations": {},
        "PublicationDate": _date(row),
        "Publisher": {"Imprint": "", "Name": row["publisher"] or None},
        "RevisionId": uid,
        "Title": row["title"],
        "WorkId": uid,
        "ContributorRoles": [{"Name": a} for a in authors],
        "Contributors": authors,
    }
    if row["series"]:
        index = row["series_index"] if row["series_index"] is not None else 1.0
        meta["Series"] = {"Name": row["series"], "Number": index, "NumberFloat": float(index),
                          "Id": str(uuidlib.uuid3(uuidlib.NAMESPACE_DNS, row["series"]))}
    return meta


def reading_state(row):
    st = json.loads(row["state"] or "{}")
    added = row["added"]
    last = st.get("LastModified") or added
    return {
        "EntitlementId": row["uuid"],
        "Created": added,
        "LastModified": last,
        "PriorityTimestamp": st.get("PriorityTimestamp") or last,
        "StatusInfo": st.get("StatusInfo") or {"LastModified": added, "Status": "ReadyToRead",
                                               "TimesStartedReading": 0},
        "Statistics": st.get("Statistics") or {"LastModified": added},
        "CurrentBookmark": st.get("CurrentBookmark") or {"LastModified": added},
    }


# ---------------------------------------------------------------- endpoints
@app.get("/kobo/{token}")
def top(token: str):
    authed(token)
    return {}


@app.get("/kobo/{token}/v1/initialization")
def initialization(token: str, request: Request):
    """The Kobo's list of URLs. We take the store's and point the library
    sync and the book covers at ourselves."""
    cfg = authed(token)
    cache = os.path.join(config.work_dir(cfg), "kobo-resources.json")
    resources = None
    if store_on(cfg):
        try:
            reply = store.request("GET", "v1/initialization", request.headers,
                                  query=request.url.query)
            resources = reply.json().get("Resources") if reply.status == 200 else None
            if resources:
                with open(cache, "w") as fh:
                    json.dump(resources, fh)
        except (store.StoreError, ValueError, AttributeError) as e:
            log.warning("Kobo store initialization failed: %s", e)
    if not resources:
        try:
            with open(cache) as fh:
                resources = json.load(fh)
        except (OSError, ValueError):
            resources = store.fallback_resources()
    prefix = base_url(request, token)
    resources["image_host"] = str(request.base_url).rstrip("/")
    resources["image_url_template"] = prefix + "/{ImageId}/{Width}/{Height}/false/image.jpg"
    resources["image_url_quality_template"] = \
        prefix + "/{ImageId}/{Width}/{Height}/{Quality}/{IsGreyscale}/image.jpg"
    resources["library_sync"] = prefix + "/v1/library/sync"
    return JSONResponse({"Resources": resources}, headers={"x-kobo-apitoken": "e30="})


@app.post("/kobo/{token}/v1/auth/device")
@app.post("/kobo/{token}/v1/auth/refresh")
async def auth(token: str, request: Request):
    """With the store on, the Kobo signs in to Kobo as usual. Otherwise it
    gets tokens that mean nothing; the secret in the URL is our only check."""
    cfg = authed(token)
    body = await request.body()
    if store_on(cfg):
        try:
            reply = store.request("POST", _store_path(request, token), request.headers, body)
            if reply.status < 500:
                return Response(reply.body, reply.status, store.passthrough_headers(reply))
        except store.StoreError as e:
            log.warning("Kobo store sign-in unreachable: %s", e)
    try:
        user_key = json.loads(body or b"{}").get("UserKey", "")
    except (ValueError, AttributeError):
        user_key = ""
    return {"AccessToken": base64.b64encode(os.urandom(24)).decode(),
            "RefreshToken": base64.b64encode(os.urandom(24)).decode(),
            "TokenType": "Bearer", "TrackingId": str(uuidlib.uuid4()), "UserKey": user_key}


@app.get("/kobo/{token}/v1/library/sync")
def sync(token: str, request: Request):
    cfg = authed(token)
    rev, ep, store_token = read_token(request.headers.get(TOKEN_HEADER, ""))
    prefix = base_url(request, token)
    results = []
    with library.opened(cfg) as con:
        here = library.epoch(con)
        since = rev if ep == here else 0
        rows = con.execute(
            "SELECT * FROM books WHERE rev > ? AND fmt IN ('epub', 'kepub') AND error IS NULL "
            "AND ready=1 ORDER BY rev LIMIT ?", (since, SYNC_LIMIT + 1)).fetchall()
        more = len(rows) > SYNC_LIMIT
        rows = rows[:SYNC_LIMIT]
        upto = rows[-1]["rev"] if more else library.current_rev(con)
        sent = set()
        for row in rows:
            known = row["first_rev"] is not None and row["first_rev"] <= since
            if row["removed"] or not row["on_kobo"]:
                if known:
                    results.append({"ChangedEntitlement": {
                        "BookEntitlement": entitlement(row, removed=True),
                        "BookMetadata": metadata(row, prefix)}})
                continue
            item = {"BookEntitlement": entitlement(row), "BookMetadata": metadata(row, prefix),
                    "ReadingState": reading_state(row)}
            results.append({"ChangedEntitlement" if known else "NewEntitlement": item})
            sent.add(row["uuid"])
        for row in con.execute(
                "SELECT * FROM books WHERE state_rev > ? AND state_rev <= ? AND path IS NOT NULL "
                "AND on_kobo=1 AND first_rev IS NOT NULL ORDER BY state_rev", (since, upto)):
            if row["uuid"] not in sent:
                results.append({"ChangedReadingState": {"ReadingState": reading_state(row)}})
        # what the Kobo now has, so the web app can say "on Kobo" or "next sync"
        con.execute("INSERT OR REPLACE INTO meta VALUES ('synced_rev', ?)", (str(upto),))

    headers = {}
    if more:
        headers["x-kobo-sync"] = "continue"
    elif store_on(cfg):
        # Our side is done: add whatever the Kobo store has changed.
        extra = {"X-Kobo-SyncToken": store_token or None}
        try:
            reply = store.request("GET", "v1/library/sync", request.headers,
                                  query=request.url.query, extra=extra)
            if reply.status == 200:
                results += reply.json() or []
                store_token = reply.header(TOKEN_HEADER) or store_token
                for h in ("x-kobo-sync", "x-kobo-sync-mode", "x-kobo-recent-reads"):
                    if reply.header(h):
                        headers[h] = reply.header(h)
            else:
                log.warning("Kobo store sync answered %s", reply.status)
        except (store.StoreError, ValueError) as e:
            log.warning("Kobo store sync failed: %s", e)
    headers[TOKEN_HEADER] = make_token(upto, here, store_token)
    device["last_sync"] = time.time()
    device["last_sent"] = len(sent)
    return Response(json.dumps(results, ensure_ascii=False), 200, headers,
                    media_type="application/json; charset=utf-8")


def _ours(cfg, uid):
    row = library.get(cfg, uid)
    return row if row and row["fmt"] in library.SYNCABLE else None


@app.get("/kobo/{token}/v1/library/{uid}/metadata")
async def book_metadata(token: str, uid: str, request: Request):
    cfg = authed(token)
    row = _ours(cfg, uid)
    if not row:
        return _proxy(request, await request.body(), _store_path(request, token))
    return Response(json.dumps([metadata(row, base_url(request, token))], ensure_ascii=False),
                    media_type="application/json; charset=utf-8")


@app.api_route("/kobo/{token}/v1/library/{uid}/state", methods=["GET", "PUT"])
async def state(token: str, uid: str, request: Request):
    cfg = authed(token)
    row = _ours(cfg, uid)
    body = await request.body()
    if not row:
        return _proxy(request, body, _store_path(request, token))
    if request.method == "GET":
        return [reading_state(row)]
    try:
        incoming = json.loads(body)["ReadingStates"][0]
        if not isinstance(incoming, dict):
            raise TypeError
    except (ValueError, KeyError, IndexError, TypeError):
        raise HTTPException(400, "Malformed request: no ReadingStates")
    merged = library.save_state(cfg, uid, incoming)
    result = {"EntitlementId": uid, "LastModified": merged["LastModified"],
              "PriorityTimestamp": merged["PriorityTimestamp"]}
    for key, name in (("CurrentBookmark", "CurrentBookmarkResult"),
                      ("Statistics", "StatisticsResult"), ("StatusInfo", "StatusInfoResult")):
        if incoming.get(key):
            result[name] = {"Result": "Success"}
    return {"RequestResult": "Success", "UpdateResults": [result]}


@app.delete("/kobo/{token}/v1/library/{uid}")
async def remove(token: str, uid: str, request: Request):
    """Removed on the Kobo: don't send it again until asked to from the web app."""
    cfg = authed(token)
    if not _ours(cfg, uid):
        return _proxy(request, await request.body(), _store_path(request, token))
    library.set_on_kobo(cfg, uid, False, from_device=True)
    return Response(status_code=204)


@app.get("/kobo/{token}/download/{uid}/{fmt}")
def download(token: str, uid: str, fmt: str):
    cfg = authed(token)
    row = library.get(cfg, uid)
    path = library.file_for(cfg, row, fmt)
    if not path:
        raise HTTPException(404, "No such book")
    device["last_download"] = time.time()
    return _send(path, row, "kepub" if fmt == "kepub" else "epub")


def _cover(cfg, uid, width, height, grey):
    row = library.get(cfg, uid)
    if row and row["path"]:
        try:
            w, h = int(width), int(height)
        except ValueError:
            w = h = None
        found = images.cover_jpeg(os.path.join(library.library_dir(cfg), row["path"]),
                                  w, h, str(grey).lower() == "true")
        if found:
            return Response(found[0], media_type=found[1],
                            headers={"Cache-Control": "max-age=86400"})
        raise HTTPException(404)
    if store_on(cfg):     # a store book's cover
        return RedirectResponse(f"{store.IMAGES}/{quote(uid)}/{quote(width)}/{quote(height)}"
                                "/false/image.jpg", status_code=307)
    raise HTTPException(404)


@app.get("/kobo/{token}/{uid}/{width}/{height}/{quality}/{grey}/image.jpg")
def cover_quality(token: str, uid: str, width: str, height: str, quality: str, grey: str):
    return _cover(authed(token), uid, width, height, grey)


@app.get("/kobo/{token}/{uid}/{width}/{height}/{grey}/image.jpg")
def cover_plain(token: str, uid: str, width: str, height: str, grey: str):
    return _cover(authed(token), uid, width, height, grey)


@app.api_route("/kobo/{token}/{rest:path}",
               methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"])
async def everything_else(token: str, rest: str, request: Request):
    """The store, recommendations, analytics, collections and the rest."""
    authed(token)
    return _proxy(request, await request.body(), rest)


# ------------------------------------------- the Kobo's own web browser
def _filename(row, fmt):
    authors = json.loads(row["authors"] or "[]")
    name = row["title"] + (f" - {authors[0]}" if authors else "")
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip()[:150] or "book"
    return name + {"kepub": ".kepub.epub", "epub": ".epub", "pdf": ".pdf"}[fmt]


def _send(path, row, fmt):
    """The file as a download. Older browsers (the Kobo's among them) only
    read the plain ASCII filename, newer ones the UTF-8 one."""
    name = _filename(row, fmt)
    plain = re.sub(r'[^\x20-\x7e]|["\\;]', "_", name)
    mime = "application/pdf" if fmt == "pdf" else "application/epub+zip"
    return FileResponse(path, media_type=mime, headers={
        "Content-Disposition": f"attachment; filename=\"{plain}\"; filename*=utf-8''{quote(name)}"})


def _esc(s):
    return (str(s or "").replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


BROWSER_PAGE_SIZE = 25
BROWSER_SORTS = {"title": "Title", "author": "Author", "newest": "Newest"}
BROWSER_FORMATS = {"all": "All", "epub": "EPUB", "pdf": "PDF"}
BROWSER_CSS = (
    "body{font:20px/1.35 serif;margin:12px 16px;color:#000;background:#fff}"
    "h1{font-size:26px;margin:0 0 10px}"
    "form{margin:0 0 10px}"
    "input[type=text]{font:inherit;width:62%;padding:8px;border:2px solid #000}"
    "button{font:inherit;padding:8px 14px;border:2px solid #000;background:#fff}"
    ".bar{margin:0 0 8px}.bar a,.bar b{display:inline-block;padding:8px 10px;margin:0 2px 4px 0}"
    ".bar b{border:2px solid #000}.bar a{border:2px solid #fff;color:#000}"
    "ol{padding:0;margin:0;list-style:none}"
    "li{border-top:1px solid #000}li a{display:block;padding:12px 4px;color:#000;text-decoration:none;"
    "word-wrap:break-word;overflow-wrap:break-word}"
    "li b{font-size:21px}small{font-size:17px}"
    ".pages{margin:14px 0;font-size:21px}.pages a{display:inline-block;padding:10px 14px;"
    "border:2px solid #000;color:#000;text-decoration:none;margin-right:8px}"
)


LAST = "\U0010ffff"     # sorts after any name


def _fold(text):
    """Lowercase without accents, so "bronte" finds "Brontë"."""
    text = unicodedata.normalize("NFKD", str(text or "")).casefold()
    return "".join(c for c in text if not unicodedata.combining(c))


def _surname(name):
    """What to sort an author by: "Huxley, Aldous" and "Aldous Huxley" both
    sort under Huxley."""
    name = name.strip()
    if "," in name:
        last, first = name.split(",", 1)
        return _fold(f"{last.strip()} {first.strip()}")
    words = name.split()
    return _fold(" ".join(words[-1:] + words[:-1])) if words else LAST


def _title_key(title):
    """Sort titles the way a bookshop shelves them: "The Island" under I,
    and "[Dixon] After Man" under D, not before A."""
    t = re.sub(r"^[^\w]+", "", _fold(title))
    return re.sub(r"^(the|a|an)\s+", "", t) or t


def _choice(value, options, default):
    return value if value in options else default


def _browser_rows(rows, q, sort, fmt):
    """Filter and sort the books for the browser page."""
    books = []
    for r in rows:
        authors = json.loads(r["authors"] or "[]")
        if fmt != "all" and (r["fmt"] == "pdf") != (fmt == "pdf"):
            continue          # "epub" includes KEPUB files: both open in the Kobo's reader
        books.append((r, authors))
    words = _fold(q).split()
    if words:
        def haystack(r, authors):
            return _fold(" ".join([r["title"] or "", " ".join(authors), r["series"] or "",
                                   os.path.basename(r["path"] or "")]))
        books = [b for b in books if all(w in haystack(*b) for w in words)]
    title = lambda b: _title_key(b[0]["title"])
    if sort == "author":
        books.sort(key=lambda b: (_surname(b[1][0]) if b[1] else LAST, title(b)))
    elif sort == "newest":
        # The file's date in the folder: when it was put there (or last replaced).
        books.sort(key=lambda b: (-(b[0]["mtime"] or 0), title(b)))
    else:
        books.sort(key=title)
    return books


@app.get("/books/{token}", response_class=HTMLResponse)
def browser_page(token: str, q: str = "", sort: str = "title", fmt: str = "all", page: str = "1"):
    """A plain page for the Kobo's browser (Settings > Beta features), for
    getting a book without the sync: tap a title to download it. Search,
    sorting and paging are links and a plain form, no JavaScript: the Kobo's
    browser is old, and every redraw is slow on e-ink."""
    cfg = authed(token)
    q = q.strip()[:200]
    sort = _choice(sort, BROWSER_SORTS, "title")
    fmt = _choice(fmt, BROWSER_FORMATS, "all")
    with library.opened(cfg) as con:
        rows = con.execute("SELECT * FROM books WHERE path IS NOT NULL AND error IS NULL").fetchall()
    books = _browser_rows(rows, q, sort, fmt)
    pages = max(1, -(-len(books) // BROWSER_PAGE_SIZE))
    try:
        page_no = min(max(1, int(page)), pages)
    except ValueError:
        page_no = 1
    shown = books[(page_no - 1) * BROWSER_PAGE_SIZE:page_no * BROWSER_PAGE_SIZE]

    base = f"/books/{quote(token)}"

    def url(**change):
        params = {"q": q, "sort": sort, "fmt": fmt, "page": 1, **change}
        params = {k: v for k, v in params.items()
                  if v and not (k, v) in (("sort", "title"), ("fmt", "all"), ("page", 1))}
        return base + ("?" + urlencode(params) if params else "")

    def bar(label, options, current, key):
        parts = [f"<b>{_esc(name)}</b>" if value == current
                 else f'<a href="{_esc(url(**{key: value}))}">{_esc(name)}</a>'
                 for value, name in options.items()]
        return f'<div class="bar">{label}: {"".join(parts)}</div>'

    items = []
    for r, authors in shown:
        kind = "kepub" if r["kepub_path"] else r["fmt"]
        link = f'{base}/get/{r["uuid"]}/{quote(_filename(r, kind))}'
        details = [", ".join(authors)] if authors else []
        if r["series"]:
            n = r["series_index"]
            details.append(f'{r["series"]} {n:g}' if n is not None else r["series"])
        details.append(r["fmt"].upper())
        if r["mtime"]:
            details.append(time.strftime("%-d %b %Y", time.localtime(r["mtime"])))
        if r["status"] == "Finished":
            details.append("finished")
        elif r["progress"]:
            details.append(f'{round(r["progress"] * 100)}% read')
        items.append(f'<li><a href="{_esc(link)}"><b>{_esc(r["title"])}</b>'
                     f'<br><small>{_esc(" · ".join(details))}</small></a></li>')

    if q:
        count = f"{len(books)} of {len(rows)} books match “{_esc(q)}”"
    elif fmt != "all":
        count = f"{len(books)} of {len(rows)} books"
    else:
        count = f"{len(rows)} books"
    nav = []
    if page_no > 1:
        nav.append(f'<a href="{_esc(url(page=page_no - 1))}">‹ Previous</a>')
    if page_no < pages:
        nav.append(f'<a href="{_esc(url(page=page_no + 1))}">Next ›</a>')
    pager = (f'<div class="pages">{"".join(nav)} Page {page_no} of {pages}</div>'
             if pages > 1 else "")
    hidden = "".join(f'<input type="hidden" name="{k}" value="{_esc(v)}">'
                     for k, v in (("sort", sort), ("fmt", fmt)) if v not in ("title", "all"))
    clear = f' <a href="{_esc(url(q=""))}">Clear</a>' if q else ""
    empty = "<p>No books match. Try fewer or shorter words.</p>" if not shown else ""
    return ("<!doctype html><html><head><meta charset='utf-8'><title>Books</title>"
            "<meta name='viewport' content='width=device-width'>"
            f"<style>{BROWSER_CSS}</style></head><body><h1>Books</h1>"
            f'<form method="get" action="{_esc(base)}">'
            f'<input type="text" name="q" value="{_esc(q)}" placeholder="Title or author">'
            f" <button type='submit'>Search</button>{clear}{hidden}</form>"
            f"{bar('Sort', BROWSER_SORTS, sort, 'sort')}{bar('Show', BROWSER_FORMATS, fmt, 'fmt')}"
            f"<p><small>{count}</small></p>{pager}<ol>{''.join(items)}</ol>{empty}{pager}"
            "</body></html>")


@app.get("/books/{token}/get/{uid}/{name}")
def browser_download(token: str, uid: str, name: str = ""):
    """The file name is in the address so browsers that ignore the
    download header still save it as .epub / .kepub.epub."""
    cfg = authed(token)
    row = library.get(cfg, uid)
    fmt = "kepub" if row and row["kepub_path"] else (row["fmt"] if row else "")
    path = library.file_for(cfg, row, fmt)
    if not path:
        raise HTTPException(404, "No such book")
    device["last_download"] = time.time()
    return _send(path, row, fmt)
