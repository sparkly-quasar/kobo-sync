"""The web app: settings, uploads, the library list, the Kobo page, updates."""
import os
import time

from fastapi.testclient import TestClient

from kobosync import app as webapp
from kobosync import config, device, library
from tests.conftest import make_epub

client = TestClient(webapp.app)


def test_settings_refuse_every_interface_and_bad_folders(cfg):
    r = client.post("/api/config", json={"host": "0.0.0.0"})
    assert r.status_code == 400 and "never 0.0.0.0" in r.json()["detail"]
    r = client.post("/api/config", json={"library": "/no/such/folder"})
    assert r.status_code == 400
    r = client.post("/api/config", json={"kobo_port": cfg["port"]})
    assert r.status_code == 400 and "different ports" in r.json()["detail"]
    r = client.post("/api/config", json={"kobo_token": "changed", "scan_seconds": 60})
    assert r.status_code == 200 and not r.json()["restart"]
    assert config.load()["kobo_token"] == "secret-token" and config.load()["scan_seconds"] == 60
    assert client.post("/api/config", json={"kobo_port": 9999}).json()["restart"]


def test_unconfigured(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "config.json")
    assert client.get("/api/config").json()["configured"] is False
    assert client.get("/api/books").status_code == 400
    assert client.put("/api/upload/a.epub", content=b"x").status_code == 400


def test_cross_site_requests_are_refused(cfg):
    r = client.post("/api/scan", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_upload_lands_in_the_folder_and_shows_up(cfg, tmp_path):
    src = make_epub(tmp_path / "src.epub", title="Uploaded")
    data = open(src, "rb").read()
    r = client.put("/api/upload/My%20Book.epub", content=data)
    assert r.status_code == 200 and r.json()["name"] == "My Book.epub"
    client.post("/api/scan")
    r = client.put("/api/upload/Again.epub", content=data)          # the very same file
    assert r.json() == {"name": "My Book.epub", "already": True, "kobo": False}
    assert not os.path.exists(os.path.join(cfg["library"], "Again.epub"))
    other = open(make_epub(tmp_path / "other.epub", body="other"), "rb").read()
    assert client.put("/api/upload/My%20Book.epub", content=other).json()["name"] == "My Book (2).epub"
    assert client.put("/api/upload/notes.txt", content=b"x").status_code == 400
    assert client.put("/api/upload/..%2F..%2Fescape.epub", content=data).status_code in (400, 404)
    assert library.safe_name("../../escape.epub") == "escape.epub"
    assert not (tmp_path / "escape.epub").exists() and not (tmp_path.parent / "escape.epub").exists()
    assert sorted(os.listdir(cfg["library"])) == ["My Book (2).epub", "My Book.epub"]
    s = client.post("/api/scan").json()["summary"]
    assert s["added"] == 1
    books = client.get("/api/books").json()["books"]
    assert {b["title"] for b in books} == {"Uploaded", "A Book"}
    uid = books[0]["uuid"]
    r = client.get(f"/api/books/{uid}/cover")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"


def test_on_kobo_toggle_and_remove(cfg):
    make_epub(os.path.join(cfg["library"], "a.epub"))
    library.scan(cfg)
    uid = library.books(cfg)[0]["uuid"]
    assert client.post(f"/api/books/{uid}/kobo", json={"on": False}).json()["on_kobo"] is False
    assert client.post(f"/api/books/{uid}/kobo", json={"on": True}).json()["on_kobo"] is True
    assert client.post("/api/books/nope/kobo", json={"on": True}).status_code == 404
    r = client.post(f"/api/books/{uid}/remove")
    assert r.status_code == 200 and os.path.isfile(r.json()["set_aside"])
    assert client.get("/api/books").json()["books"] == []
    assert client.post(f"/api/books/{uid}/remove").status_code == 400


def test_kobo_page_info(cfg, monkeypatch):
    monkeypatch.setattr(webapp, "lan_addresses", lambda c: ["192.168.1.20"])
    monkeypatch.setattr(device, "MOUNTS", ())
    d = client.get("/api/kobo").json()
    assert d["endpoint"] == "http://192.168.1.20:8767/kobo/secret-token"
    assert d["browser"] == "http://192.168.1.20:8767/books/secret-token"
    assert d["usb"]["mount"] is None
    assert client.post("/api/kobo/usb", json={"use": True}).status_code == 400


def test_lan_addresses_skip_loopback_and_tailscale(cfg, monkeypatch):
    import socket
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (0, 0, 0, "", ("127.0.0.1", 0)), (0, 0, 0, "", ("100.101.102.103", 0)),
        (0, 0, 0, "", ("10.0.0.5", 0)), (0, 0, 0, "", ("8.8.8.8", 0))])
    addrs = webapp.lan_addresses({**cfg, "kobo_host": "0.0.0.0"})
    assert "10.0.0.5" in addrs
    assert not {"127.0.0.1", "100.101.102.103", "8.8.8.8"} & set(addrs)


def test_usb_setup_writes_the_endpoint(cfg, tmp_path, monkeypatch):
    mount = tmp_path / "KOBOeReader"
    (mount / ".kobo" / "Kobo").mkdir(parents=True)
    conf = mount / ".kobo" / "Kobo" / "Kobo eReader.conf"
    conf.write_text("[OneStoreServices]\napi_endpoint=https://storeapi.kobo.com\n")
    monkeypatch.setattr(device, "MOUNTS", (str(mount),))
    monkeypatch.setattr(webapp, "lan_addresses", lambda c: ["192.168.1.20"])
    assert client.get("/api/kobo").json()["usb"]["endpoint"] == "https://storeapi.kobo.com"
    r = client.post("/api/kobo/usb", json={"use": True})
    assert r.json()["endpoint"] == "http://192.168.1.20:8767/kobo/secret-token"
    r = client.post("/api/kobo/usb", json={"use": False})
    assert r.json()["endpoint"] == "https://storeapi.kobo.com"


def test_status_is_busy_during_uploads(cfg, monkeypatch):
    assert client.get("/api/status").json()["busy"] is False
    monkeypatch.setitem(webapp.uploads, "running", 1)
    assert client.get("/api/status").json()["busy"] is True


# ------------------------------------------------------------- update button
def fake_updater(tmp_path, monkeypatch, body):
    script = tmp_path / "update.sh"
    script.write_text("#!/bin/sh\n" + body)
    monkeypatch.setattr(webapp, "UPDATE_SCRIPT", script)
    monkeypatch.setattr(webapp, "UPDATE_LOG", tmp_path / "update.log")
    monkeypatch.setitem(webapp._update, "proc", None)
    monkeypatch.setattr(webapp, "status", lambda: {"busy": False, "version": "x"})


def finish():
    for _ in range(100):
        d = client.get("/api/update").json()
        if not d["running"]:
            return d
        time.sleep(0.05)
    raise AssertionError("update.sh never finished")


def test_update_button_runs_update_sh_and_reports_only_this_run(tmp_path, monkeypatch, cfg):
    fake_updater(tmp_path, monkeypatch, 'echo "2026-12-08 10:00:00 already up to date ($1)"\n')
    (tmp_path / "update.log").write_text("an older run\n")
    assert client.post("/api/update").status_code == 200
    d = finish()
    assert d["log"] == "2026-12-08 10:00:00 already up to date (--manual)"
    assert d["code"] == 0
    assert "an older run" in (tmp_path / "update.log").read_text()


def test_update_button_refused_while_busy(tmp_path, monkeypatch, cfg):
    fake_updater(tmp_path, monkeypatch, "exit 0\n")
    monkeypatch.setattr(webapp, "status", lambda: {"busy": True, "version": "x"})
    assert client.post("/api/update").status_code == 409
    assert webapp._update["proc"] is None
