"""With the store on: our books are merged with the Kobo store's."""
import json
import os

import pytest

from kobosync import config, kobo_api, library, store
from tests.conftest import make_epub
from tests.test_kobo_sync import P, UID, Kobo, kinds


class FakeStore:
    def __init__(self):
        self.calls = []
        self.down = False
        self.sync_pages = [[{"NewEntitlement": {"BookEntitlement": {"Id": "store-1", "IsRemoved": False},
                                                "BookMetadata": {}}}]]

    def __call__(self, method, path, headers, body=b"", query="", extra=None, timeout=15):
        sent = {k.lower(): v for k, v in headers.items() if k.lower() not in store.HOP}
        for k, v in (extra or {}).items():
            sent.pop(k.lower(), None)
            if v is not None:
                sent[k.lower()] = v
        self.calls.append((method, path, sent, body))
        if self.down:
            raise store.StoreError("offline")
        if path == "v1/library/sync":
            page = self.sync_pages.pop(0) if self.sync_pages else []
            hdrs = [("x-kobo-synctoken", f"store.{len(self.calls)}")]
            if self.sync_pages:
                hdrs.append(("x-kobo-sync", "continue"))
            return store.Reply(200, hdrs, json.dumps(page).encode())
        if path == "v1/initialization":
            return store.Reply(200, [], json.dumps({"Resources": {
                "library_sync": "https://storeapi.kobo.com/v1/library/sync",
                "image_url_template": "x", "store_home": "https://www.kobo.com"}}).encode())
        if path == "v1/auth/device":
            return store.Reply(200, [("Content-Type", "application/json")], b'{"AccessToken":"real"}')
        return store.Reply(201, [("Content-Type", "application/json"), ("Connection", "close")], b'{"ok":1}')


@pytest.fixture
def fake(cfg, monkeypatch):
    cfg.update(kobo_store=True, send_new=True)
    config.save(cfg)
    f = FakeStore()
    monkeypatch.setattr(store, "request", f)
    return f


def test_sync_merges_store_books_and_keeps_the_store_token(cfg, fake):
    make_epub(os.path.join(cfg["library"], "a.epub"), uid=UID)
    library.scan(cfg)
    kobo = Kobo()
    kobo.token = "devicestore.token"
    assert [k[1] for k in kinds(kobo.sync())] == [UID, "store-1"]
    first_store_call = fake.calls[0][2]
    assert first_store_call["x-kobo-synctoken"] == "devicestore.token"
    assert kobo.sync() == []
    assert fake.calls[-1][2]["x-kobo-synctoken"] == "store.1"


def test_store_continue_is_passed_on(cfg, fake):
    fake.sync_pages = [[{"NewEntitlement": {"BookEntitlement": {"Id": "s1", "IsRemoved": False}}}],
                       [{"NewEntitlement": {"BookEntitlement": {"Id": "s2", "IsRemoved": False}}}]]
    kobo = Kobo()
    assert [k[1] for k in kinds(kobo.sync())] == ["s1", "s2"]


def test_our_continue_holds_the_store_back(cfg, fake, monkeypatch):
    monkeypatch.setattr(kobo_api, "SYNC_LIMIT", 1)
    for i in range(2):
        make_epub(os.path.join(cfg["library"], f"{i}.epub"), body=str(i))
    library.scan(cfg)
    kobo = Kobo()
    r = kobo.client.get(P + "/v1/library/sync")
    assert r.headers["x-kobo-sync"] == "continue" and not fake.calls


def test_store_down_still_syncs_our_books(cfg, fake):
    fake.down = True
    make_epub(os.path.join(cfg["library"], "a.epub"), uid=UID)
    library.scan(cfg)
    assert kinds(Kobo().sync()) == [("NewEntitlement", UID, False)]


def test_initialization_uses_store_resources_and_caches_them(cfg, fake):
    kobo = Kobo()
    res = kobo.client.get(P + "/v1/initialization").json()["Resources"]
    assert res["store_home"] == "https://www.kobo.com"
    assert res["library_sync"] == "http://192.168.1.20:8767" + P + "/v1/library/sync"
    fake.down = True
    res = kobo.client.get(P + "/v1/initialization").json()["Resources"]
    assert res["store_home"] == "https://www.kobo.com"       # from the cache


def test_gets_redirect_and_posts_are_proxied(cfg, fake):
    kobo = Kobo()
    r = kobo.client.get(P + "/v1/user/profile?x=1", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "https://storeapi.kobo.com/v1/user/profile?x=1"
    r = kobo.client.post(P + "/v1/analytics/event", content=b'{"e":1}',
                         headers={"Authorization": "Bearer dev"})
    assert r.status_code == 201 and r.json() == {"ok": 1}
    method, path, headers, body = fake.calls[-1]
    assert (method, path, body) == ("POST", "v1/analytics/event", b'{"e":1}')
    assert headers["authorization"] == "Bearer dev" and "host" not in headers
    assert r.headers.get("connection") != "close"


def test_auth_goes_to_the_store(cfg, fake):
    r = Kobo().client.post(P + "/v1/auth/device", json={"UserKey": "u"})
    assert r.json() == {"AccessToken": "real"}
    fake.down = True
    assert Kobo().client.post(P + "/v1/auth/device", json={"UserKey": "u"}).json()["UserKey"] == "u"


def test_store_books_are_not_ours(cfg, fake):
    kobo = Kobo()
    r = kobo.client.delete(P + "/v1/library/store-book")
    assert fake.calls[-1][:2] == ("DELETE", "v1/library/store-book") and r.status_code == 201
    r = kobo.client.get(P + "/store-book/100/150/false/image.jpg", follow_redirects=False)
    assert r.headers["location"] == "https://cdn.kobo.com/book-images/store-book/100/150/false/image.jpg"
