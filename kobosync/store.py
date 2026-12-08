"""Talking to the real Kobo store on the device's behalf.

Once the Kobo's api_endpoint points here, every store request comes to us.
Library requests for our own books are answered here; everything else is
passed to storeapi.kobo.com (GETs by redirect, the rest by proxy), so the
store, purchases and the Kobo account keep working.
"""
import json
import urllib.error
import urllib.request

STORE = "https://storeapi.kobo.com"
IMAGES = "https://cdn.kobo.com/book-images"
# Not forwarded either way: they describe one connection, not the request.
HOP = {"host", "connection", "content-length", "transfer-encoding", "content-encoding",
       "accept-encoding", "keep-alive", "proxy-connection", "te", "upgrade"}


class StoreError(Exception):
    pass


class Reply:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.body = status, headers, body

    def json(self):
        return json.loads(self.body or b"null")

    def header(self, name):
        for k, v in self.headers:
            if k.lower() == name.lower():
                return v
        return None


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Hand redirects back to the Kobo rather than following them here."""
    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirects)


def url_for(path, query=""):
    return f"{STORE}/{path.lstrip('/')}" + (f"?{query}" if query else "")


def request(method, path, headers, body=b"", query="", extra=None, timeout=15):
    """Send a request to the store and return its Reply, whatever the status.
    Raises StoreError only when the store can't be reached."""
    out = {k: v for k, v in headers.items() if k.lower() not in HOP}
    for k, v in (extra or {}).items():
        out = {a: b for a, b in out.items() if a.lower() != k.lower()}
        if v is not None:
            out[k] = v
    req = urllib.request.Request(url_for(path, query), data=body or None, headers=out,
                                 method=method)
    try:
        with _opener.open(req, timeout=timeout) as r:
            return Reply(r.status, list(r.headers.items()), r.read())
    except urllib.error.HTTPError as e:
        return Reply(e.code, list(e.headers.items()), e.read())
    except (urllib.error.URLError, OSError) as e:
        raise StoreError(str(e))


def passthrough_headers(reply):
    return {k: v for k, v in reply.headers if k.lower() not in HOP}


def fallback_resources():
    """Used only when the store can't be reached and never has been. The
    important entries are the ones we override anyway; the rest keep the
    Kobo's own features pointed at Kobo."""
    names = {
        "device_auth": "v1/auth/device", "device_refresh": "v1/auth/refresh",
        "library_sync": "v1/library/sync", "library_items": "v1/user/library",
        "library_book": "v1/user/library/books/{LibraryItemId}",
        "library_metadata": "v1/library/{Ids}/metadata",
        "delete_entitlement": "v1/library/{Ids}", "reading_state": "v1/library/{Ids}/state",
        "tags": "v1/library/tags", "user_profile": "v1/user/profile",
        "user_loyalty_benefits": "v1/user/loyalty/benefits",
        "get_tests_request": "v1/analytics/gettests", "post_analytics_event": "v1/analytics/event",
        "configuration_data": "v1/configuration", "assets": "v1/assets",
        "book": "v1/products/books/{ProductId}", "products": "v1/products",
        "deals": "v1/deals", "affiliaterequest": "v1/affiliate",
    }
    res = {k: f"{STORE}/{v}" for k, v in names.items()}
    res.update({
        "image_host": "https://cdn.kobo.com/",
        "image_url_template": IMAGES + "/{ImageId}/{Width}/{Height}/false/image.jpg",
        "image_url_quality_template": IMAGES + "/{ImageId}/{Width}/{Height}/{Quality}/{IsGreyscale}/image.jpg",
        "kobo_sync_enabled": "True",
    })
    return res
