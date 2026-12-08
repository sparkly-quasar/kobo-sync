"""Watching the folder: adds, moves, deletes, changes, and KEPUB conversion."""
import json
import os
import shutil
import stat

from kobosync import library
from tests.conftest import make_epub

UID = "1b4e28ba-2fa1-11d2-883f-0016d3cca427"


def rows(cfg):
    with library.opened(cfg) as con:
        return {r["uuid"]: dict(r) for r in con.execute("SELECT * FROM books")}


def test_adds_books_from_subfolders(cfg, books_dir):
    make_epub(os.path.join(books_dir, "Dune.epub"), title="Dune", uid=UID)
    make_epub(os.path.join(books_dir, "sub", "Other.epub"), title="Other")
    open(os.path.join(books_dir, "notes.txt"), "w").write("x")
    open(os.path.join(books_dir, ".hidden.epub"), "w").write("x")
    open(os.path.join(books_dir, "partial-upload.epub"), "w").write("x")
    assert library.scan(cfg) == {"added": 2, "changed": 0, "moved": 0, "removed": 0}
    r = rows(cfg)
    assert r[UID]["title"] == "Dune" and r[UID]["path"] == "Dune.epub"
    assert {b["path"] for b in library.books(cfg)} == {"Dune.epub", os.path.join("sub", "Other.epub")}
    assert library.scan(cfg) == {"added": 0, "changed": 0, "moved": 0, "removed": 0}


def test_rename_keeps_uuid_and_does_not_count_as_a_change(cfg, books_dir):
    make_epub(os.path.join(books_dir, "a.epub"))
    library.scan(cfg)
    (uid, before), = rows(cfg).items()
    os.makedirs(os.path.join(books_dir, "moved"))
    os.rename(os.path.join(books_dir, "a.epub"), os.path.join(books_dir, "moved", "b.epub"))
    assert library.scan(cfg)["moved"] == 1
    after = rows(cfg)[uid]
    assert after["path"] == os.path.join("moved", "b.epub")
    assert after["rev"] == before["rev"]


def test_deleted_then_back_gets_the_same_uuid(cfg, books_dir):
    cfg["send_new"] = True
    path = make_epub(os.path.join(books_dir, "a.epub"))
    library.scan(cfg)
    (uid, _), = rows(cfg).items()
    shutil.move(path, os.path.join(str(cfg["work_dir"]), "away.epub"))
    assert library.scan(cfg)["removed"] == 1
    assert rows(cfg)[uid]["removed"] == 1 and rows(cfg)[uid]["path"] is None
    assert library.books(cfg) == []
    shutil.move(os.path.join(str(cfg["work_dir"]), "away.epub"), path)
    assert library.scan(cfg)["added"] == 1
    r = rows(cfg)
    assert list(r) == [uid] and r[uid]["removed"] == 0
    assert r[uid]["first_rev"] == r[uid]["rev"]        # offered to the Kobo again, as new


def test_new_edition_with_the_same_book_uuid_reuses_it(cfg, books_dir):
    path = make_epub(os.path.join(books_dir, "a.epub"), uid=UID, body="first")
    library.scan(cfg)
    os.remove(path)
    library.scan(cfg)
    make_epub(os.path.join(books_dir, "a (fixed).epub"), uid=UID, body="second")
    library.scan(cfg)
    assert list(rows(cfg)) == [UID]


def test_two_copies_get_two_uuids(cfg, books_dir):
    make_epub(os.path.join(books_dir, "a.epub"), uid=UID)
    make_epub(os.path.join(books_dir, "b.epub"), uid=UID, body="different")
    library.scan(cfg)
    assert len(rows(cfg)) == 2 and UID in rows(cfg)


def test_edited_file_is_reread(cfg, books_dir):
    path = make_epub(os.path.join(books_dir, "a.epub"), title="Old")
    library.scan(cfg)
    (uid, before), = rows(cfg).items()
    make_epub(path, title="New")
    os.utime(path, (1, 1))
    assert library.scan(cfg)["changed"] == 1
    after = rows(cfg)[uid]
    assert after["title"] == "New" and after["rev"] > before["rev"]
    os.utime(path, (2, 2))         # touched only: no change
    assert library.scan(cfg)["changed"] == 0


def test_broken_epub_is_listed_with_its_error(cfg, books_dir):
    open(os.path.join(books_dir, "Some Author - Broken.epub"), "wb").write(b"nope")
    library.scan(cfg)
    (b,) = library.books(cfg)
    assert b["error"].startswith("Not a readable EPUB")
    assert b["title"] == "Broken" and b["authors"] == ["Some Author"]
    assert not b["syncable"]


def test_pdf_and_kepub_formats(cfg, books_dir):
    open(os.path.join(books_dir, "manual.pdf"), "wb").write(b"%PDF-1.4")
    make_epub(os.path.join(books_dir, "k.kepub.epub"), title="K")
    library.scan(cfg)
    by = {b["fmt"]: b for b in library.books(cfg)}
    assert by["pdf"]["title"] == "manual" and not by["pdf"]["syncable"]
    assert by["kepub"]["title"] == "K" and by["kepub"]["syncable"]


def fake_kepubify(tmp_path, monkeypatch, fail=False):
    script = tmp_path / "kepubify"
    script.write_text("#!/bin/sh\n" + ('echo "boom" >&2; exit 1\n' if fail else
                      'cp "$3" "$2"\n'))       # kepubify --output OUT IN
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(library.kepub, "kepubify", lambda: str(script))


def test_kepub_conversion_holds_the_book_back_until_done(cfg, books_dir, tmp_path, monkeypatch):
    cfg["send_new"] = True
    fake_kepubify(tmp_path, monkeypatch)
    make_epub(os.path.join(books_dir, "a.epub"))
    make_epub(os.path.join(books_dir, "fixed.epub"), fixed=True, body="fl")
    library.scan(cfg)
    by = {r["path"]: r for r in rows(cfg).values()}
    assert by["a.epub"]["ready"] == 0 and by["a.epub"]["first_rev"] is None
    assert by["fixed.epub"]["ready"] == 1        # fixed layout stays EPUB
    assert library.convert_pending(cfg) == 1
    r = {r["path"]: r for r in rows(cfg).values()}["a.epub"]
    assert r["ready"] == 1 and os.path.isfile(r["kepub_path"])
    assert r["first_rev"] == r["rev"]
    assert library.file_for(cfg, r, "kepub") == r["kepub_path"]


def test_failed_conversion_falls_back_to_epub(cfg, books_dir, tmp_path, monkeypatch):
    fake_kepubify(tmp_path, monkeypatch, fail=True)
    make_epub(os.path.join(books_dir, "a.epub"))
    library.scan(cfg)
    library.convert_pending(cfg)
    (r,) = rows(cfg).values()
    assert r["ready"] == 1 and r["kepub_path"] is None and "boom" in r["kepub_error"]


def test_set_aside_moves_the_file_out(cfg, books_dir):
    make_epub(os.path.join(books_dir, "a.epub"))
    library.scan(cfg)
    (uid, _), = rows(cfg).items()
    dest = library.set_aside(cfg, uid)
    assert os.path.isfile(dest) and "set-aside" in dest
    assert not os.path.exists(os.path.join(books_dir, "a.epub"))
    assert rows(cfg)[uid]["removed"] == 1
    assert library.scan(cfg)["removed"] == 0


def test_unique_path_keeps_double_extension(tmp_path):
    p = tmp_path / "x.kepub.epub"
    p.write_text("")
    assert library.unique_path(str(p)).endswith("x (2).kepub.epub")


def test_renaming_a_pdf_renames_the_book(cfg, books_dir):
    old = os.path.join(books_dir, "The_Way_of_Tarot(z-lib.org).pdf")
    with open(old, "wb") as fh:
        fh.write(b"%PDF-1.4 tarot")
    library.scan(cfg)
    (uid, before), = rows(cfg).items()
    assert before["title"] == "The_Way_of_Tarot(z-lib.org)"
    os.rename(old, os.path.join(books_dir, "Alejandro Jodorowsky - The Way of Tarot.pdf"))
    assert library.scan(cfg)["moved"] == 1
    after = rows(cfg)[uid]                       # same book: same UUID
    assert after["title"] == "The Way of Tarot"
    assert json.loads(after["authors"]) == ["Alejandro Jodorowsky"]
    assert after["rev"] > before["rev"]          # the Kobo hears about the new name
