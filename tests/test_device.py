"""Editing Kobo eReader.conf on a plugged-in Kobo."""
import pytest

from kobosync import device

URL = "http://192.168.1.20:8767/kobo/tok"


@pytest.fixture
def kobo(tmp_path):
    (tmp_path / ".kobo" / "Kobo").mkdir(parents=True)
    return tmp_path


def conf(kobo):
    return kobo / ".kobo" / "Kobo" / "Kobo eReader.conf"


def test_replaces_the_existing_line_and_keeps_a_backup(kobo):
    original = ("[ApplicationPreferences]\nFoo=1\n\n[OneStoreServices]\n"
                "api_endpoint=https://storeapi.kobo.com\nimage_host=x\n\n[Other]\nBar=2\n")
    conf(kobo).write_text(original)
    assert device.set_endpoint(str(kobo), URL) == URL
    text = conf(kobo).read_text()
    assert text == original.replace("https://storeapi.kobo.com", URL)
    backup = conf(kobo).with_name("Kobo eReader.conf.kobosync-backup")
    assert backup.read_text() == original
    device.set_endpoint(str(kobo), device.STORE_ENDPOINT)
    assert conf(kobo).read_text() == original
    assert backup.read_text() == original        # the first backup is kept


def test_adds_the_line_or_the_section(kobo):
    conf(kobo).write_text("[OneStoreServices]\nimage_host=x\n[Other]\napi_endpoint=leave-me\n")
    device.set_endpoint(str(kobo), URL)
    assert conf(kobo).read_text() == \
        f"[OneStoreServices]\napi_endpoint={URL}\nimage_host=x\n[Other]\napi_endpoint=leave-me\n"
    conf(kobo).write_text("[A]\nx=1\n")
    device.set_endpoint(str(kobo), URL)
    assert conf(kobo).read_text() == f"[A]\nx=1\n\n[OneStoreServices]\napi_endpoint={URL}\n"
    assert device.current_endpoint(str(kobo)) == URL


def test_keeps_windows_line_endings(kobo):
    conf(kobo).write_bytes(b"[OneStoreServices]\r\napi_endpoint=https://storeapi.kobo.com\r\n")
    device.set_endpoint(str(kobo), URL)
    assert conf(kobo).read_bytes() == f"[OneStoreServices]\r\napi_endpoint={URL}\r\n".encode()
    assert device.current_endpoint(str(kobo)) == URL


def test_find(kobo, monkeypatch):
    monkeypatch.setattr(device, "MOUNTS", (str(kobo),))
    assert device.find() is None
    conf(kobo).write_text("")
    assert device.find() == str(kobo)
