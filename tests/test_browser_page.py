"""The Kobo browser page: search, sorting, the format filter and paging."""
import os
import re

import pytest
from fastapi.testclient import TestClient

from kobosync import kobo_api, library
from tests.conftest import make_epub

PAGE = "/books/secret-token"


@pytest.fixture
def client(cfg):
    return TestClient(kobo_api.app, base_url="http://192.168.1.20:8767")


def book(cfg, name, title, authors=("Ann Author",), when=None, **kw):
    path = make_epub(os.path.join(cfg["library"], name), title=title, authors=authors,
                     cover=False, **kw)
    if when is not None:
        os.utime(path, (when, when))
    return path


def pdf(cfg, name, when=None):
    path = os.path.join(cfg["library"], name)
    with open(path, "wb") as fh:
        fh.write(b"%PDF-1.4")
    if when is not None:
        os.utime(path, (when, when))


def titles(html):
    return re.findall(r"<li><a [^>]*><b>(.*?)</b>", html)


@pytest.fixture
def shelf(cfg):
    book(cfg, "island.epub", "Island", ("Huxley, Aldous",), when=1_000_000_000)
    book(cfg, "jane.epub", "Jane Eyre", ("Charlotte Brontë",), when=1_700_000_000)
    book(cfg, "dune.epub", "Dune", ("Frank Herbert",), when=1_600_000_000, series="Dune", index=1)
    pdf(cfg, "Zen Mind.pdf", when=1_650_000_000)
    library.scan(cfg)


def test_default_is_every_book_by_title(client, shelf):
    page = client.get(PAGE).text
    assert titles(page) == ["Dune", "Island", "Jane Eyre", "Zen Mind"]
    assert "4 books" in page
    assert "Dune 1" in page                       # series shown
    assert "<script" not in page                  # no JavaScript for the Kobo's browser


def test_search_title_author_and_accents(client, shelf):
    assert titles(client.get(PAGE, params={"q": "eyre"}).text) == ["Jane Eyre"]
    assert titles(client.get(PAGE, params={"q": "huxley"}).text) == ["Island"]
    assert titles(client.get(PAGE, params={"q": "BRONTE"}).text) == ["Jane Eyre"]
    assert titles(client.get(PAGE, params={"q": "herbert dune"}).text) == ["Dune"]  # every word
    assert titles(client.get(PAGE, params={"q": "zen"}).text) == ["Zen Mind"]       # file name
    page = client.get(PAGE, params={"q": "nothing like this"}).text
    assert titles(page) == [] and "No books match" in page and "0 of 4 books" in page


def test_search_text_is_escaped(client, shelf):
    page = client.get(PAGE, params={"q": '"><script>x</script>'}).text
    assert "<script>" not in page and "&lt;script&gt;" in page


def test_sort_by_author_surname(client, shelf):
    # Brontë, Herbert, Huxley ("Huxley, Aldous"); the PDF has no author and goes last.
    assert titles(client.get(PAGE, params={"sort": "author"}).text) == \
        ["Jane Eyre", "Dune", "Island", "Zen Mind"]


def test_sort_newest_first_by_file_date(client, shelf):
    page = client.get(PAGE, params={"sort": "newest"}).text
    assert titles(page) == ["Jane Eyre", "Zen Mind", "Dune", "Island"]
    assert "<b>Newest</b>" in page                # the current choice is shown


def test_format_filter(client, shelf):
    assert titles(client.get(PAGE, params={"fmt": "pdf"}).text) == ["Zen Mind"]
    page = client.get(PAGE, params={"fmt": "epub"}).text
    assert titles(page) == ["Dune", "Island", "Jane Eyre"] and "3 of 4 books" in page


def test_unknown_choices_fall_back(client, shelf):
    page = client.get(PAGE, params={"sort": "nope", "fmt": "mobi", "page": "x"}).text
    assert titles(page) == ["Dune", "Island", "Jane Eyre", "Zen Mind"]


def test_paging_keeps_search_and_sort(client, cfg):
    for n in range(30):
        book(cfg, f"b{n:02}.epub", f"Book {n:02}", when=1_600_000_000 + n)
    library.scan(cfg)
    first = client.get(PAGE, params={"q": "book", "sort": "newest"}).text
    assert len(titles(first)) == kobo_api.BROWSER_PAGE_SIZE
    assert titles(first)[0] == "Book 29" and "Page 1 of 2" in first
    nxt = re.search(r'<a href="([^"]+)">Next', first).group(1).replace("&amp;", "&")
    assert "q=book" in nxt and "sort=newest" in nxt and "page=2" in nxt
    second = client.get(nxt).text
    assert titles(second) == [f"Book {n:02}" for n in range(4, -1, -1)]
    assert "Previous" in second and "Next" not in second
    # A page past the end shows the last page.
    assert titles(client.get(PAGE, params={"q": "book", "page": "99"}).text) == titles(
        client.get(PAGE, params={"q": "book", "page": "2"}).text)


def test_search_form_keeps_sort_and_filter(client, shelf):
    page = client.get(PAGE, params={"sort": "author", "fmt": "epub"}).text
    form = re.search(r"<form.*?</form>", page).group(0)
    assert 'name="sort" value="author"' in form and 'name="fmt" value="epub"' in form
    assert 'action="/books/secret-token"' in form


def test_links_download_the_book(client, shelf):
    page = client.get(PAGE, params={"q": "island"}).text
    link = re.search(r'<li><a href="([^"]+)"', page).group(1)
    r = client.get(link)
    assert r.status_code == 200 and r.content[:2] == b"PK"


def test_wrong_token_is_404(client, shelf):
    assert client.get("/books/nope", params={"q": "x"}).status_code == 404


def test_title_sort_ignores_articles_and_leading_punctuation(client, cfg):
    for name, title in [("a.epub", "The Zoo"), ("b.epub", "[Dixon] After Man"),
                        ("c.epub", "Banana"), ("d.epub", "A Cat")]:
        book(cfg, name, title)
    library.scan(cfg)
    assert titles(client.get(PAGE).text) == ["Banana", "A Cat", "[Dixon] After Man", "The Zoo"]
