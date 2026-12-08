"""Reading metadata and covers out of EPUB files."""
import zipfile

import pytest

from kobosync import epub, images
from tests.conftest import make_epub

UID = "1b4e28ba-2fa1-11d2-883f-0016d3cca427"


def test_reads_calibre_style_metadata(tmp_path):
    path = make_epub(tmp_path / "b.epub", title="Dune", authors=("Frank Herbert", "Someone Else"),
                     uid=UID, series="Dune Chronicles", index="1.0")
    m = epub.read(path)
    assert m["title"] == "Dune"
    assert m["authors"] == ["Frank Herbert", "Someone Else"]
    assert m["uuid"] == UID
    assert m["series"] == "Dune Chronicles" and m["series_index"] == 1.0
    assert m["language"] == "eng"
    assert m["publisher"] == "Pub House"
    assert m["has_cover"] is True
    assert m["fixed_layout"] is False
    assert epub.plain(m["description"]) == "About it."


def test_no_uuid_no_cover(tmp_path):
    m = epub.read(make_epub(tmp_path / "b.epub", cover=False))
    assert m["uuid"] is None
    assert m["has_cover"] is False
    assert epub.cover(str(tmp_path / "b.epub")) is None


def test_fixed_layout(tmp_path):
    assert epub.read(make_epub(tmp_path / "b.epub", fixed=True))["fixed_layout"] is True


def test_cover_is_resized_to_jpeg(tmp_path):
    path = make_epub(tmp_path / "b.epub")
    data, mime = images.cover_jpeg(path, 30, 30)
    assert mime == "image/jpeg" and data[:2] == b"\xff\xd8"
    from PIL import Image
    import io
    img = Image.open(io.BytesIO(data))
    assert img.height <= 30 and img.width <= 30


@pytest.mark.parametrize("content", [b"not a zip", None])
def test_broken_files_raise(tmp_path, content):
    path = tmp_path / "bad.epub"
    if content is None:
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("mimetype", "application/epub+zip")
    else:
        path.write_bytes(content)
    with pytest.raises(epub.NotAnEpub):
        epub.read(str(path))
