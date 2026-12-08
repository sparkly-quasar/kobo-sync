"""Shared fixtures: a throwaway config and library, and EPUBs built on the spot."""
import io
import os
import zipfile

import pytest

from kobosync import kobo_api, library


def png(w=60, h=90):
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (w, h), (120, 40, 140)).save(out, "PNG")
    return out.getvalue()


def make_epub(path, title="A Book", authors=("Ann Author",), uid=None, series=None, index=None,
              cover=True, description="<p>About <b>it</b>.</p>", fixed=False, body="Hello."):
    """A small but valid EPUB 2 with an optional cover."""
    creators = "".join(f"<dc:creator>{a}</dc:creator>" for a in authors)
    ident = f'<dc:identifier id="bookid">urn:uuid:{uid}</dc:identifier>' if uid else \
        '<dc:identifier id="bookid">isbn:123</dc:identifier>'
    metas = ""
    if series:
        metas += f'<meta name="calibre:series" content="{series}"/>'
        if index is not None:
            metas += f'<meta name="calibre:series_index" content="{index}"/>'
    if cover:
        metas += '<meta name="cover" content="cover-img"/>'
    if fixed:
        metas += '<meta property="rendition:layout">pre-paginated</meta>'
    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="bookid">
 <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
  <dc:title>{title}</dc:title>{creators}{ident}<dc:language>eng</dc:language>
  <dc:publisher>Pub House</dc:publisher><dc:date>2021-05-04</dc:date>
  <dc:description>{description.replace('<', '&lt;').replace('>', '&gt;')}</dc:description>{metas}
 </metadata>
 <manifest>
  <item id="ch1" href="text/ch1.xhtml" media-type="application/xhtml+xml"/>
  {'<item id="cover-img" href="images/cover.png" media-type="image/png"/>' if cover else ''}
 </manifest>
 <spine><itemref idref="ch1"/></spine>
</package>"""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
 <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>""")
        z.writestr("OEBPS/content.opf", opf)
        z.writestr("OEBPS/text/ch1.xhtml",
                   f'<html xmlns="http://www.w3.org/1999/xhtml"><body><p>{body}</p></body></html>')
        if cover:
            z.writestr("OEBPS/images/cover.png", png())
    return str(path)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    from kobosync import config
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(library.kepub, "kepubify", lambda: None)     # no kepubify unless a test adds one
    (tmp_path / "books").mkdir()
    kobo_api.activity.clear()
    for k in kobo_api.device:
        kobo_api.device[k] = 0 if k == "last_sent" else None
    return config.save({**config.DEFAULTS, "library": str(tmp_path / "books"),
                        "work_dir": str(tmp_path / "work"), "kobo_token": "secret-token",
                        "kobo_store": False})


@pytest.fixture
def books_dir(cfg):
    return cfg["library"]
