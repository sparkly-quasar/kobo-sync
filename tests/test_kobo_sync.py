"""The Kobo's side: a fake Kobo walking through the sync protocol."""
import json
import os

import pytest
from fastapi.testclient import TestClient

from kobosync import config, kobo_api, library
from tests.conftest import make_epub

UID = "1b4e28ba-2fa1-11d2-883f-0016d3cca427"
P = "/kobo/secret-token"


class Kobo:
    """Keeps its sync token between syncs, like the device does."""

    def __init__(self):
        self.client = TestClient(kobo_api.app, base_url="http://192.168.1.20:8767")
        self.token = None

    def sync(self):
        """One full sync: follows x-kobo-sync: continue. Returns every item."""
        items = []
        for _ in range(50):
            r = self.client.get(P + "/v1/library/sync",
                                headers={"X-Kobo-SyncToken": self.token} if self.token else {})
            assert r.status_code == 200, r.text
            self.token = r.headers["x-kobo-synctoken"]
            items += r.json()
            if r.headers.get("x-kobo-sync") != "continue":
                return items
        raise AssertionError("sync never finished")


def kinds(items):
    out = []
    for item in items:
        (kind, body), = item.items()
        if kind == "ChangedReadingState":
            out.append((kind, body["ReadingState"]["EntitlementId"], None))
        else:
            out.append((kind, body["BookEntitlement"]["Id"], body["BookEntitlement"]["IsRemoved"]))
    return out


@pytest.fixture
def kobo(cfg):
    """These tests are about the protocol, so every new book is sent;
    choosing books is tested in test_choosing.py."""
    cfg["send_new"] = True
    config.save(cfg)
    return Kobo()


def add(cfg, name, **kw):
    path = make_epub(os.path.join(cfg["library"], name), **kw)
    library.scan(cfg)
    library.convert_pending(cfg)
    return path


def test_wrong_token_is_not_found(cfg, kobo):
    assert kobo.client.get("/kobo/nope/v1/library/sync").status_code == 404
    assert kobo.client.get("/kobo/nope/v1/initialization").status_code == 404
    assert kobo.client.get("/books/nope").status_code == 404
    assert kobo.client.get("/api/config").status_code == 404     # the web app is not on this port


def test_first_sync_sends_every_book_with_metadata(cfg, kobo):
    add(cfg, "dune.epub", title="Dune", authors=("Frank Herbert",), uid=UID, series="Dune", index="1")
    items = kobo.sync()
    assert kinds(items) == [("NewEntitlement", UID, False)]
    e = items[0]["NewEntitlement"]
    m = e["BookMetadata"]
    assert m["Title"] == "Dune" and m["Contributors"] == ["Frank Herbert"]
    assert m["Language"] == "en" and m["PublicationDate"] == "2021-05-04T00:00:00Z"
    assert m["Series"]["Name"] == "Dune" and m["Series"]["NumberFloat"] == 1.0
    assert [d["Format"] for d in m["DownloadUrls"]] == ["EPUB3", "EPUB"]
    url = m["DownloadUrls"][0]["Url"]
    assert url == f"http://192.168.1.20:8767{P}/download/{UID}/epub"
    assert e["ReadingState"]["StatusInfo"]["Status"] == "ReadyToRead"
    r = kobo.client.get(url.replace("http://192.168.1.20:8767", ""))
    assert r.status_code == 200 and r.content[:2] == b"PK"
    assert kobo.client.get(f"{P}/{UID}/300/450/false/image.jpg").headers["content-type"] == "image/jpeg"
    assert kobo.client.get(f"{P}/{UID}/300/450/80/true/image.jpg").status_code == 200


def test_later_syncs_send_only_changes(cfg, kobo):
    add(cfg, "a.epub", uid=UID)
    kobo.sync()
    assert kobo.sync() == []
    add(cfg, "b.epub", title="B")
    (item,) = kinds(kobo.sync())
    assert item[0] == "NewEntitlement" and item[1] != UID
    path = os.path.join(cfg["library"], "a.epub")
    make_epub(path, title="A, revised", uid=UID)
    os.utime(path, (1, 1))
    library.scan(cfg)
    assert kinds(kobo.sync()) == [("ChangedEntitlement", UID, False)]


def test_deleted_file_is_removed_from_the_kobo(cfg, kobo):
    path = add(cfg, "a.epub", uid=UID)
    kobo.sync()
    os.remove(path)
    library.scan(cfg)
    assert kinds(kobo.sync()) == [("ChangedEntitlement", UID, True)]
    assert kobo.sync() == []


def test_book_added_and_deleted_between_syncs_is_never_mentioned(cfg, kobo):
    kobo.sync()
    path = add(cfg, "a.epub", uid=UID)
    os.remove(path)
    library.scan(cfg)
    assert kobo.sync() == []


def test_take_off_and_put_back_from_the_web_app(cfg, kobo):
    add(cfg, "a.epub", uid=UID)
    kobo.sync()
    library.set_on_kobo(cfg, UID, False)
    assert kinds(kobo.sync()) == [("ChangedEntitlement", UID, True)]
    library.set_on_kobo(cfg, UID, True)
    assert kinds(kobo.sync()) == [("NewEntitlement", UID, False)]


def test_removed_on_the_kobo_stays_off(cfg, kobo):
    add(cfg, "a.epub", uid=UID)
    kobo.sync()
    assert kobo.client.delete(f"{P}/v1/library/{UID}").status_code == 204
    assert library.get(cfg, UID)["on_kobo"] == 0
    assert kobo.sync() == []
    library.set_on_kobo(cfg, UID, True)
    assert kinds(kobo.sync()) == [("NewEntitlement", UID, False)]


def test_big_library_comes_in_batches(cfg, kobo, monkeypatch):
    monkeypatch.setattr(kobo_api, "SYNC_LIMIT", 2)
    for i in range(5):
        make_epub(os.path.join(cfg["library"], f"{i}.epub"), title=f"Book {i}", body=str(i))
    library.scan(cfg)
    r = kobo.client.get(P + "/v1/library/sync")
    assert r.headers["x-kobo-sync"] == "continue" and len(r.json()) == 2
    kobo.token = None
    items = kobo.sync()
    assert len(items) == 5 and len({i["NewEntitlement"]["BookEntitlement"]["Id"] for i in items}) == 5


def test_reading_state_round_trip(cfg, kobo):
    add(cfg, "a.epub", uid=UID)
    kobo.sync()
    state = {"ReadingStates": [{
        "EntitlementId": UID,
        "CurrentBookmark": {"ProgressPercent": 42, "ContentSourceProgressPercent": 10,
                            "Location": {"Value": "kobo.1.1", "Type": "KoboSpan", "Source": "ch1.xhtml"}},
        "Statistics": {"SpentReadingMinutes": 12, "RemainingTimeMinutes": 30},
        "StatusInfo": {"Status": "Reading"}}]}
    r = kobo.client.put(f"{P}/v1/library/{UID}/state", json=state)
    assert r.status_code == 200
    res = r.json()["UpdateResults"][0]
    assert res["CurrentBookmarkResult"]["Result"] == "Success"
    got = kobo.client.get(f"{P}/v1/library/{UID}/state").json()[0]
    assert got["CurrentBookmark"]["ProgressPercent"] == 42
    assert got["StatusInfo"]["Status"] == "Reading"
    b = library.books(cfg)[0]
    assert b["status"] == "Reading" and b["progress"] == 42
    # a second Kobo (or this one after a reset) hears about it
    assert kinds(kobo.sync()) == [("ChangedReadingState", UID, None)]
    assert kobo.client.put(f"{P}/v1/library/{UID}/state", json={"nope": 1}).status_code == 400


def test_metadata_endpoint(cfg, kobo):
    add(cfg, "a.epub", title="Meta", uid=UID)
    (m,) = kobo.client.get(f"{P}/v1/library/{UID}/metadata").json()
    assert m["Title"] == "Meta" and m["EntitlementId"] == UID


def test_kepub_is_offered_as_kepub(cfg, kobo, tmp_path, monkeypatch):
    from tests.test_library import fake_kepubify
    fake_kepubify(tmp_path, monkeypatch)
    add(cfg, "a.epub", uid=UID)
    (item,) = kobo.sync()
    (d,) = item["NewEntitlement"]["BookMetadata"]["DownloadUrls"]
    assert d["Format"] == "KEPUB" and d["Url"].endswith(f"/download/{UID}/kepub")
    r = kobo.client.get(f"{P}/download/{UID}/kepub")
    assert r.status_code == 200 and ".kepub.epub" in r.headers["content-disposition"]


def test_fixed_layout_is_epub3fl(cfg, kobo):
    add(cfg, "a.epub", uid=UID, fixed=True)
    (item,) = kobo.sync()
    assert [d["Format"] for d in item["NewEntitlement"]["BookMetadata"]["DownloadUrls"]] == ["EPUB3FL"]


def test_store_token_and_a_new_database_start_a_full_sync(cfg, kobo):
    add(cfg, "a.epub", uid=UID)
    kobo.token = "storeblob.storeblob2"
    assert len(kobo.sync()) == 1
    os.remove(library.db_file(cfg))          # a fresh database
    library.scan(cfg)
    assert len(kobo.sync()) == 1             # the old token is not trusted
    kobo.token = "garbage!!"
    assert len(kobo.sync()) == 1


def test_initialization_points_the_kobo_here(cfg, kobo):
    r = kobo.client.get(P + "/v1/initialization")
    assert r.headers["x-kobo-apitoken"] == "e30="
    res = r.json()["Resources"]
    base = "http://192.168.1.20:8767" + P
    assert res["library_sync"] == base + "/v1/library/sync"
    assert res["image_url_template"] == base + "/{ImageId}/{Width}/{Height}/false/image.jpg"
    assert res["image_url_quality_template"].startswith(base)
    assert res["device_auth"].startswith("https://storeapi.kobo.com")


def test_store_off_answers_everything_else_locally(cfg, kobo):
    r = kobo.client.post(P + "/v1/auth/device", json={"UserKey": "abc"})
    assert r.json()["UserKey"] == "abc" and r.json()["TokenType"] == "Bearer"
    assert kobo.client.get(P + "/v1/user/profile").json() == {}
    assert kobo.client.post(P + "/v1/analytics/event", json={}).json() == {}
    assert kobo.client.get(P).json() == {}
    assert kobo.client.get(f"{P}/some-store-book/100/100/false/image.jpg").status_code == 404


def test_browser_page(cfg, kobo):
    add(cfg, "a.epub", title="Browser &lt;Book&gt;", uid=UID)  # escaped in the OPF
    open(os.path.join(cfg["library"], "m.pdf"), "wb").write(b"%PDF-1.4")
    library.scan(cfg)
    page = kobo.client.get("/books/secret-token").text
    link = f"/books/secret-token/get/{UID}/Browser%20_Book_%20-%20Ann%20Author.epub"
    assert "Browser &lt;Book&gt;" in page and link in page
    assert "PDF" in page
    r = kobo.client.get(link)
    assert r.status_code == 200 and r.content[:2] == b"PK"
    assert 'filename="Browser _Book_ - Ann Author.epub"' in r.headers["content-disposition"]


def test_activity_is_recorded_without_the_token(cfg, kobo):
    kobo.sync()
    assert kobo_api.activity[0]["path"] == "/kobo/…/v1/library/sync"
    assert kobo_api.busy()
    assert "secret-token" not in json.dumps(list(kobo_api.activity))
