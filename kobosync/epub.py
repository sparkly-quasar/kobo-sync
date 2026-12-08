"""Reading an EPUB's metadata and cover straight from the zip."""
import posixpath
import re
import uuid
import zipfile
from html import unescape
from xml.etree import ElementTree as ET

NS = {
    "c": "urn:oasis:names:tc:opendocument:xmlns:container",
    "opf": "http://www.idpf.org/2007/opf",
    "dc": "http://purl.org/dc/elements/1.1/",
}
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
               ".gif": "image/gif", ".webp": "image/webp"}


class NotAnEpub(Exception):
    pass


def _opf_path(z):
    try:
        root = ET.fromstring(z.read("META-INF/container.xml"))
    except (KeyError, ET.ParseError) as e:
        raise NotAnEpub(f"no readable META-INF/container.xml ({e})")
    rf = root.find(".//c:rootfile", NS)
    if rf is None or not rf.get("full-path"):
        raise NotAnEpub("container.xml names no package file")
    return rf.get("full-path")


def _text(el):
    return " ".join("".join(el.itertext()).split()) if el is not None else ""


def plain(html):
    """Descriptions are often HTML; the web app shows them as text."""
    text = re.sub(r"<(br|/p|/div)[^>]*>", "\n", html or "", flags=re.I)
    text = unescape(re.sub(r"<[^>]+>", "", text))
    return "\n".join(line.strip() for line in text.splitlines() if line.strip())


def _uuid_from(identifier):
    value = identifier.strip()
    for prefix in ("urn:uuid:", "uuid:"):
        if value.lower().startswith(prefix):
            value = value[len(prefix):]
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def read(path):
    """Metadata from the package file. Raises NotAnEpub on a broken file."""
    try:
        with zipfile.ZipFile(path) as z:
            opf_name = _opf_path(z)
            try:
                pkg = ET.fromstring(z.read(opf_name))
            except (KeyError, ET.ParseError) as e:
                raise NotAnEpub(f"cannot read {opf_name} ({e})")
            meta = pkg.find("opf:metadata", NS)
            if meta is None:
                raise NotAnEpub("package file has no metadata")
            cover = _cover_name(z, pkg, opf_name)
    except (zipfile.BadZipFile, OSError) as e:
        raise NotAnEpub(str(e))

    def dc(tag):
        return [_text(e) for e in meta.findall(f"dc:{tag}", NS) if _text(e)]

    metas = {m.get("name"): m.get("content") for m in meta.findall("opf:meta", NS) if m.get("name")}
    props = {m.get("property"): _text(m) for m in meta.findall("opf:meta", NS) if m.get("property")}

    # The first identifier that is a UUID, preferring the package's own one.
    uid = None
    uid_id = pkg.get("unique-identifier")
    idents = meta.findall("dc:identifier", NS)
    for ident in [i for i in idents if uid_id and i.get("id") == uid_id] + idents:
        uid = _uuid_from(ident.text or "")
        if uid:
            break

    series = metas.get("calibre:series") or ""
    index = metas.get("calibre:series_index")
    if not series:     # EPUB 3 collections
        for m in meta.findall("opf:meta", NS):
            if m.get("property") == "belongs-to-collection":
                series = _text(m)
                ref = m.get("id")
                for g in meta.findall("opf:meta", NS):
                    if g.get("refines") == f"#{ref}" and g.get("property") == "group-position":
                        index = _text(g)
                break
    try:
        index = float(index) if index not in (None, "") else None
    except ValueError:
        index = None

    title = (dc("title") or [""])[0]
    return {
        "title": title,
        "authors": dc("creator"),
        "description": (dc("description") or [""])[0],
        "publisher": (dc("publisher") or [""])[0],
        "language": (dc("language") or ["en"])[0].split("-")[0].lower()[:3] or "en",
        "pubdate": (dc("date") or [""])[0],
        "series": series,
        "series_index": index if series else None,
        "uuid": uid,
        "has_cover": bool(cover),
        "fixed_layout": props.get("rendition:layout") == "pre-paginated",
    }


def _cover_name(z, pkg, opf_name):
    """The zip entry of the cover image, found the ways EPUB 2 and 3 say it."""
    base = posixpath.dirname(opf_name)
    manifest = {i.get("id"): i for i in pkg.findall("opf:manifest/opf:item", NS)}
    names = set(z.namelist())

    def entry(item):
        if item is None or not item.get("href"):
            return None
        name = posixpath.normpath(posixpath.join(base, item.get("href")))
        mt = item.get("media-type") or ""
        if name in names and (mt.startswith("image/") or
                              posixpath.splitext(name)[1].lower() in IMAGE_TYPES):
            return name
        return None

    for item in manifest.values():                      # EPUB 3
        if "cover-image" in (item.get("properties") or "").split():
            if entry(item):
                return entry(item)
    for m in pkg.findall("opf:metadata/opf:meta", NS):  # EPUB 2
        if m.get("name") == "cover":
            found = entry(manifest.get(m.get("content")))
            if found:
                return found
    for ref in pkg.findall("opf:guide/opf:reference", NS):
        if ref.get("type") in ("cover", "other.ms-coverimage-standard"):
            href = posixpath.normpath(posixpath.join(base, ref.get("href", "").split("#")[0]))
            if posixpath.splitext(href)[1].lower() in IMAGE_TYPES and href in names:
                return href
    for item in manifest.values():
        if "cover" in (item.get("id") or "").lower() + (item.get("href") or "").lower():
            if entry(item):
                return entry(item)
    return None


def cover(path):
    """(bytes, mime type) of the cover, or None."""
    try:
        with zipfile.ZipFile(path) as z:
            pkg = ET.fromstring(z.read(_opf_path(z)))
            name = _cover_name(z, pkg, _opf_path(z))
            if not name:
                return None
            return z.read(name), IMAGE_TYPES.get(posixpath.splitext(name)[1].lower(), "image/jpeg")
    except (zipfile.BadZipFile, OSError, KeyError, ET.ParseError, NotAnEpub):
        return None
