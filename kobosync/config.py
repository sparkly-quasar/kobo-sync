"""The one config file: config.json next to the app (or $KOBOSYNC_CONFIG).

Nothing about the folder layout is assumed. The library folder starts empty
and is chosen from the Settings page in the browser, or by editing the file.
"""
import json
import os
import secrets
from pathlib import Path

CONFIG_PATH = Path(os.environ.get("KOBOSYNC_CONFIG")
                   or Path(__file__).resolve().parent.parent / "config.json")

DEFAULTS = {
    # The web app. Never 0.0.0.0: either 127.0.0.1 with `tailscale serve` in
    # front, or one specific address of this machine.
    "host": "127.0.0.1",
    "port": 8766,
    # What the Kobo talks to. It has to be reachable from your WiFi, so this
    # one may listen everywhere. It serves only the Kobo's own endpoints, and
    # only under the secret token below.
    "kobo_host": "0.0.0.0",
    "kobo_port": 8767,
    "kobo_token": "",           # made on first start; part of every Kobo URL
    "library": "",              # the watched book folder; uploads land here
    "work_dir": "~/.kobosync",  # database, KEPUB copies, files set aside
    # Convert EPUB to KEPUB for the Kobo (needs kepubify). KEPUB gets Kobo's
    # own reader: better page turns, reading stats, and synced progress.
    "kepub": True,
    # Pass everything that isn't your library through to the real Kobo store,
    # so purchases, the store and Kobo account features keep working.
    "kobo_store": True,
    # Books go to the Kobo only when you choose them (or upload them with
    # "send to the Kobo" ticked). True sends every new book in the folder.
    "send_new": False,
    "scan_seconds": 30,
}
REQUIRED = ("library",)
PUBLIC_HOSTS = {"", "0.0.0.0", "::", "[::]", "*"}


def expand(p):
    return os.path.abspath(os.path.expanduser(p)) if p else ""


def load():
    data = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH) as fh:
            data.update(json.load(fh))
    except FileNotFoundError:
        pass
    return data


def ensure_token():
    """Give a fresh install its Kobo token, so the Kobo URL never changes after."""
    data = load()
    if not data.get("kobo_token"):
        data["kobo_token"] = secrets.token_urlsafe(9)
        save(data)
    return data


def validate(data):
    """Return a list of problems; empty means the config can be saved."""
    errors = []
    if str(data.get("host", "")).strip() in PUBLIC_HOSTS:
        errors.append("host must be 127.0.0.1 or one address of this machine, never 0.0.0.0")
    if not str(data.get("kobo_host", "")).strip():
        errors.append("kobo_host cannot be empty (use 0.0.0.0 to listen on your WiFi)")
    try:
        ports = int(data.get("port")), int(data.get("kobo_port"))
        if ports[0] == ports[1]:
            errors.append("the web app and the Kobo need different ports")
        if not all(0 < p < 65536 for p in ports):
            errors.append("ports must be between 1 and 65535")
    except (TypeError, ValueError):
        errors.append("ports must be numbers")
    lib = expand(data.get("library") or "")
    if not lib:
        errors.append("library: choose a folder")
    elif not os.path.isdir(lib):
        errors.append(f"library: {lib} is not a folder")
    try:
        if int(data.get("scan_seconds")) < 5:
            errors.append("scan_seconds must be at least 5")
    except (TypeError, ValueError):
        errors.append("scan_seconds must be a number")
    return errors


def save(data):
    clean = {k: data.get(k, v) for k, v in DEFAULTS.items()}
    for key in ("library", "work_dir"):
        clean[key] = expand(clean[key]) if clean[key] else ""
    for key in ("port", "kobo_port", "scan_seconds"):
        clean[key] = int(clean[key])
    for key in ("kepub", "kobo_store", "send_new"):
        clean[key] = bool(clean[key])
    clean["host"] = str(clean["host"]).strip()
    clean["kobo_host"] = str(clean["kobo_host"]).strip()
    tmp = str(CONFIG_PATH) + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(clean, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, CONFIG_PATH)
    return clean


def is_configured(data):
    return all(data.get(k) and os.path.isdir(expand(data[k])) for k in REQUIRED)


def work_dir(data, *parts):
    """A folder under the work dir, created on demand."""
    p = os.path.join(expand(data.get("work_dir") or DEFAULTS["work_dir"]), *parts)
    os.makedirs(p, exist_ok=True)
    return p
