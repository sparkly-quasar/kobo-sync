"""Pointing a Kobo plugged into this machine by USB at us (and back again).

The Kobo reads its store address from `api_endpoint` under [OneStoreServices]
in .kobo/Kobo/Kobo eReader.conf. Changing it is the one-time setup. The
first time, the file is copied to "Kobo eReader.conf.kobosync-backup" next
to it.
"""
import glob
import os
import re
import shutil

STORE_ENDPOINT = "https://storeapi.kobo.com"
CONF = os.path.join(".kobo", "Kobo", "Kobo eReader.conf")
MOUNTS = ("/Volumes/KOBOeReader", "/media/*/KOBOeReader", "/run/media/*/KOBOeReader",
          "/mnt/KOBOeReader")


def find():
    """The mount point of a plugged-in Kobo, or None."""
    for pattern in MOUNTS:
        for path in sorted(glob.glob(pattern)):
            if os.path.isfile(os.path.join(path, CONF)):
                return path
    return None


def _read(path):
    with open(path, "rb") as fh:
        return fh.read().decode("utf-8", "surrogateescape")


def current_endpoint(mount):
    m = re.search(r"^\[OneStoreServices\][^\[]*?^api_endpoint=([^\r\n]*)",
                  _read(os.path.join(mount, CONF)), flags=re.M)
    return m.group(1).strip() if m else None


def set_endpoint(mount, url):
    """Write api_endpoint=url, adding the section or the line if missing."""
    path = os.path.join(mount, CONF)
    backup = path + ".kobosync-backup"
    if not os.path.exists(backup):
        shutil.copy2(path, backup)
    text = _read(path)
    nl = "\r\n" if "\r\n" in text else "\n"
    section = re.search(r"^\[OneStoreServices\][^\n]*\n(.*?)(?=^\[|\Z)", text, flags=re.M | re.S)
    if not section:
        text = text.rstrip("\r\n") + f"{nl}{nl}[OneStoreServices]{nl}api_endpoint={url}{nl}"
    else:
        body = section.group(1)
        if re.search(r"^api_endpoint=.*$", body, flags=re.M):
            body = re.sub(r"^api_endpoint=[^\r\n]*", lambda _: f"api_endpoint={url}", body,
                          count=1, flags=re.M)
        else:
            body = f"api_endpoint={url}{nl}" + body
        text = text[:section.start(1)] + body + text[section.end(1):]
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(text.encode("utf-8", "surrogateescape"))
    os.replace(tmp, path)
    return current_endpoint(mount)
