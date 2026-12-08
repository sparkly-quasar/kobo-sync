"""Choosing which books go to the Kobo: nothing goes unless chosen."""
import os

from fastapi.testclient import TestClient

from kobosync import app as webapp
from kobosync import config, library
from tests.conftest import make_epub
from tests.test_kobo_sync import Kobo, kinds
from tests.test_library import fake_kepubify

client = TestClient(webapp.app)


def add(cfg, name, **kw):
    make_epub(os.path.join(cfg["library"], name), **kw)
    library.scan(cfg)
    library.convert_pending(cfg)
    return {b["path"]: b for b in library.books(cfg)}[name]["uuid"]


def state(cfg, uid):
    return library.book(cfg, uid)["kobo"]


def test_books_in_the_folder_wait_to_be_chosen(cfg):
    a = add(cfg, "a.epub", body="a")
    b = add(cfg, "b.epub", body="b")
    kobo = Kobo()
    assert kobo.sync() == []
    assert state(cfg, a) == "off"
    r = client.post("/api/kobo/books", json={"uuids": [a, b, "nope"], "on": True})
    assert r.json() == {"changed": 2}
    assert state(cfg, a) == state(cfg, b) == "sending"
    assert sorted(k[1] for k in kinds(kobo.sync())) == sorted([a, b])
    assert state(cfg, a) == "on"


def test_taking_books_off(cfg):
    a = add(cfg, "a.epub")
    kobo = Kobo()
    client.post(f"/api/books/{a}/kobo", json={"on": True})
    kobo.sync()
    d = client.post("/api/kobo/books", json={"uuids": [a], "on": False}).json()
    assert d == {"changed": 1}
    assert state(cfg, a) == "removing"
    assert kinds(kobo.sync()) == [("ChangedEntitlement", a, True)]
    assert state(cfg, a) == "off"


def test_unchosen_book_changes_are_never_sent(cfg):
    path = os.path.join(cfg["library"], "a.epub")
    a = add(cfg, "a.epub", title="Old")
    kobo = Kobo()
    kobo.sync()
    make_epub(path, title="New")
    os.utime(path, (1, 1))
    library.scan(cfg)
    assert kobo.sync() == []
    os.remove(path)
    library.scan(cfg)
    assert kobo.sync() == []
    assert library.get(cfg, a)["on_kobo"] == 0


def test_send_new_setting_sends_everything_added(cfg):
    cfg["send_new"] = True
    a = add(cfg, "a.epub")
    assert state(cfg, a) == "sending"
    assert kinds(Kobo().sync()) == [("NewEntitlement", a, False)]


def test_upload_with_send_to_kobo(cfg, tmp_path):
    data = open(make_epub(tmp_path / "x.epub", title="Up"), "rb").read()
    r = client.put("/api/upload/Up.epub?kobo=true", content=data)
    assert r.json() == {"name": "Up.epub", "already": False, "kobo": True}
    other = open(make_epub(tmp_path / "y.epub", title="Not sent", body="y"), "rb").read()
    client.put("/api/upload/Other.epub", content=other)
    library.scan(cfg)
    by = {b["title"]: b for b in library.books(cfg)}
    assert by["Up"]["on_kobo"] and not by["Not sent"]["on_kobo"]
    assert kinds(Kobo().sync()) == [("NewEntitlement", by["Up"]["uuid"], False)]
    # the same file again, with send ticked: the copy already there is chosen
    r = client.put("/api/upload/Again.epub?kobo=1", content=other)
    assert r.json() == {"name": "Other.epub", "already": True, "kobo": True}
    assert library.book(cfg, by["Not sent"]["uuid"])["kobo"] == "sending"


def test_chosen_while_converting_goes_once_converted(cfg, tmp_path, monkeypatch):
    fake_kepubify(tmp_path, monkeypatch)
    make_epub(os.path.join(cfg["library"], "a.epub"))
    library.scan(cfg)
    (b,) = library.books(cfg)
    client.post("/api/kobo/books", json={"uuids": [b["uuid"]], "on": True})
    kobo = Kobo()
    assert kobo.sync() == [] and state(cfg, b["uuid"]) == "sending"
    library.convert_pending(cfg)
    (item,) = kobo.sync()
    assert item["NewEntitlement"]["BookMetadata"]["DownloadUrls"][0]["Format"] == "KEPUB"


def test_removed_on_the_device_shows_as_off(cfg):
    a = add(cfg, "a.epub")
    library.set_on_kobo(cfg, a, True)
    kobo = Kobo()
    kobo.sync()
    kobo.client.delete(f"/kobo/secret-token/v1/library/{a}")
    assert state(cfg, a) == "off"


def test_settings_save_send_new(cfg):
    assert client.post("/api/config", json={"send_new": True}).status_code == 200
    assert config.load()["send_new"] is True
