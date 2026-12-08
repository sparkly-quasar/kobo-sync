"""KoboSync's web app: a JSON API and one static page, on the private port."""
import ipaddress
import os
import socket
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from . import config, device, images, kepub, kobo_api, library

app = FastAPI(title="KoboSync", docs_url=None, redoc_url=None, openapi_url=None)
STATIC = Path(__file__).parent / "static"
ROOT = Path(__file__).parent.parent
UPDATE_SCRIPT = ROOT / "update.sh"
UPDATE_LOG = ROOT / "update.log"
# launchd starts KoboSync with a bare PATH; git's credential helpers live in Homebrew's.
UPDATE_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
UPLOADABLE = ("epub", "kepub", "pdf")
uploads = {"running": 0}


@app.middleware("http")
async def same_origin_only(request: Request, call_next):
    """Refuse requests another website makes from a browser on the tailnet."""
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc != request.headers.get("host"):
        return JSONResponse({"detail": "cross-site request refused"}, status_code=403)
    return await call_next(request)


def cfg_or_400():
    cfg = config.load()
    if not config.is_configured(cfg):
        raise HTTPException(400, "Choose your book folder in Settings first.")
    return cfg


def _version():
    """The commit this copy is running, for the Settings page and the updater's log."""
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=Path(__file__).parent,
                              capture_output=True, text=True, timeout=5).stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


VERSION = _version()


@app.get("/api/status")
def status():
    """Busy means a restart now would cut something off: an upload, or a
    Kobo in the middle of syncing or downloading."""
    return {"busy": bool(uploads["running"]) or kobo_api.busy(), "version": VERSION}


# ------------------------------------------------------------------- updates
_update = {"proc": None, "offset": 0}


def _update_state():
    proc = _update["proc"]
    text = ""
    try:
        with open(UPDATE_LOG, "rb") as fh:
            fh.seek(_update["offset"])
            text = fh.read().decode("utf-8", "replace")
    except OSError:
        pass
    return {"running": bool(proc and proc.poll() is None), "log": text.strip(),
            "code": proc.poll() if proc else None, "version": VERSION}


@app.post("/api/update")
def start_update():
    """Run update.sh now instead of waiting for the hourly check. It runs in
    its own session so it survives KoboSync being restarted underneath it."""
    if _update["proc"] and _update["proc"].poll() is None:
        return _update_state()
    if status()["busy"]:
        raise HTTPException(409, "KoboSync is busy (an upload, or the Kobo is syncing). Try again in a minute.")
    if not UPDATE_SCRIPT.exists():
        raise HTTPException(400, "update.sh is missing from the KoboSync folder.")
    try:
        _update["offset"] = UPDATE_LOG.stat().st_size
    except OSError:
        _update["offset"] = 0
    env = {**os.environ, "PATH": UPDATE_PATH + ":" + os.environ.get("PATH", "")}
    with open(UPDATE_LOG, "ab") as log:
        _update["proc"] = subprocess.Popen(
            ["/bin/sh", str(UPDATE_SCRIPT), "--manual"], cwd=ROOT, env=env,
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    return _update_state()


@app.get("/api/update")
def update_progress():
    return _update_state()


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


# ------------------------------------------------------------------ settings
@app.get("/api/config")
def get_config():
    cfg = config.load()
    return {"config": cfg, "configured": config.is_configured(cfg),
            "file": str(config.CONFIG_PATH), "kepubify": kepub.kepubify(), "version": VERSION}


@app.post("/api/config")
def set_config(data: dict = Body(...)):
    data.pop("kobo_token", None)          # never changed from the page
    old = config.load()
    merged = {**old, **data}
    errors = config.validate(merged)
    if errors:
        raise HTTPException(400, "; ".join(errors))
    saved = config.save(merged)
    library.watcher.poke()
    keys = ("host", "port", "kobo_host", "kobo_port")
    return {"config": saved, "configured": config.is_configured(saved),
            "restart": any(old[k] != saved[k] for k in keys)}


def browse_roots():
    roots = [os.path.expanduser("~")]
    if os.path.isdir("/Volumes"):
        roots.append("/Volumes")
    return [os.path.realpath(r) for r in roots]


@app.get("/api/browse")
def browse(path: str = ""):
    """List the folders inside `path`, for the folder picker in Settings."""
    roots = browse_roots()
    real = os.path.realpath(config.expand(path)) if path else roots[0]
    if not any(real == r or real.startswith(r + os.sep) for r in roots):
        real = roots[0]
    while not os.path.isdir(real) and real not in roots:
        real = os.path.dirname(real)
    try:
        dirs = sorted((d.name for d in os.scandir(real)
                       if d.is_dir() and not d.name.startswith(".")), key=str.lower)
    except OSError as e:
        raise HTTPException(400, f"Cannot read {real}: {e.strerror}")
    parent = os.path.dirname(real)
    return {"path": real, "dirs": dirs, "roots": roots,
            "parent": parent if real not in roots else None}


# ------------------------------------------------------------------- library
@app.get("/api/books")
def books():
    cfg = cfg_or_400()
    return {"books": library.books(cfg), "folder": library.library_dir(cfg),
            "watcher": library.watcher.state}


@app.get("/api/books/{uid}/cover")
def cover(uid: str):
    cfg = cfg_or_400()
    row = library.get(cfg, uid)
    if not row or not row["path"]:
        raise HTTPException(404)
    found = images.cover_jpeg(os.path.join(library.library_dir(cfg), row["path"]), 240, 360)
    if not found:
        raise HTTPException(404)
    return Response(found[0], media_type=found[1], headers={"Cache-Control": "max-age=3600"})


@app.post("/api/books/{uid}/kobo")
def put_on_kobo(uid: str, data: dict = Body(...)):
    cfg = cfg_or_400()
    if not library.set_on_kobo(cfg, uid, bool(data.get("on"))):
        raise HTTPException(404, "No such book.")
    return library.book(cfg, uid)


@app.post("/api/kobo/books")
def choose_for_kobo(data: dict = Body(...)):
    """Send several books to the Kobo ({"uuids": [...], "on": true}) or take them off."""
    uids = data.get("uuids") or []
    if not isinstance(uids, list):
        raise HTTPException(400, "uuids must be a list")
    return {"changed": library.set_many(cfg_or_400(), [str(u) for u in uids], bool(data.get("on")))}


@app.post("/api/books/{uid}/remove")
def remove_book(uid: str):
    try:
        dest = library.set_aside(cfg_or_400(), uid)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e))
    return {"set_aside": dest}


@app.post("/api/scan")
def scan_now():
    cfg_or_400()
    return {"summary": library.watcher.run_once(), "watcher": library.watcher.state}


@app.put("/api/upload/{name}")
async def upload(name: str, request: Request, kobo: bool = False):
    """Stream an uploaded book into the library folder, then scan. With
    ?kobo=1 it goes to the Kobo at the next sync."""
    cfg = cfg_or_400()
    try:
        name = library.safe_name(name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if library.fmt_of(name) not in UPLOADABLE:
        raise HTTPException(400, "Only EPUB, KEPUB and PDF files can be uploaded.")
    target = library.unique_path(os.path.join(library.library_dir(cfg), name))
    # "partial-" keeps the watcher off the file until it is complete
    part = os.path.join(os.path.dirname(target), "partial-" + os.path.basename(target))
    uploads["running"] += 1
    try:
        with open(part, "wb") as out:
            async for chunk in request.stream():
                out.write(chunk)
        same = library.find_copy(cfg, library.sha1(part))
        if same:
            os.remove(part)
            if kobo:
                library.set_on_kobo(cfg, same[0], True)
            return {"name": os.path.basename(same[1]), "already": True, "kobo": kobo}
        if kobo:
            library.want(cfg, os.path.relpath(target, library.library_dir(cfg)))
        os.replace(part, target)
    except BaseException:
        if os.path.exists(part):
            os.remove(part)
        raise
    finally:
        uploads["running"] -= 1
    library.watcher.poke()
    return {"name": os.path.basename(target), "already": False, "kobo": kobo}


# ---------------------------------------------------------------------- kobo
def lan_addresses(cfg):
    """Addresses of this machine a Kobo on the WiFi could reach."""
    found = []
    if cfg.get("kobo_host") not in config.PUBLIC_HOSTS:
        found.append(cfg["kobo_host"])
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))          # picks the outgoing interface; sends nothing
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    good = []
    for ip in found:
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        tailscale = addr in ipaddress.ip_network("100.64.0.0/10")
        if addr.is_private and not addr.is_loopback and not tailscale and ip not in good:
            good.append(ip)
    return good


@app.get("/api/kobo")
def kobo_info():
    cfg = config.ensure_token()
    addrs = lan_addresses(cfg)
    host = addrs[0] if addrs else "THIS-COMPUTERS-IP"
    base = f"http://{host}:{cfg['kobo_port']}"
    usb = device.find()
    return {
        "addresses": addrs,
        "endpoint": f"{base}/kobo/{cfg['kobo_token']}",
        "browser": f"{base}/books/{cfg['kobo_token']}",
        "store": cfg["kobo_store"],
        "kepub": cfg["kepub"], "kepubify": kepub.kepubify(),
        "device": kobo_api.device, "now": time.time(),
        "activity": list(kobo_api.activity)[:30],
        "usb": {"mount": usb, "endpoint": device.current_endpoint(usb) if usb else None},
    }


@app.post("/api/kobo/usb")
def usb_setup(data: dict = Body(...)):
    """Point a USB-connected Kobo at us ({"use": true}) or back at Kobo ({"use": false})."""
    mount = device.find()
    if not mount:
        raise HTTPException(400, "No Kobo is plugged in. Connect it by USB and tap Connect on its screen.")
    url = kobo_info()["endpoint"] if data.get("use") else device.STORE_ENDPOINT
    if "THIS-COMPUTERS-IP" in url:
        raise HTTPException(400, "Could not work out this computer's WiFi address.")
    try:
        return {"endpoint": device.set_endpoint(mount, url), "mount": mount}
    except OSError as e:
        raise HTTPException(400, f"Could not write to the Kobo: {e}")
