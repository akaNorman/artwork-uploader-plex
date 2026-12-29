"""Validate and normalize plex_year before extracting uploaded ZIP archives."""

import os

import pytest

import artwork_curator
import core.globals as app_globals
import web_routes
from models.instance import Instance
from plex.plex_connector import PlexConnector


@pytest.fixture
def upload_spy(tmp_path, monkeypatch):
    """Runs save_uploaded_file and records the plex_year passed downstream."""
    seen = {"extract_year": "unset", "process_year": "unset", "rejected": [], "unpacked": False}

    monkeypatch.setattr(web_routes, "update_log", lambda *args, **kwargs: None)
    monkeypatch.setattr(web_routes, "update_status", lambda *args, **kwargs: None)
    monkeypatch.setattr(web_routes, "notify_web", lambda *args, **kwargs: None)
    monkeypatch.setattr(app_globals, "cancel_scrape", False)
    monkeypatch.setattr(app_globals, "scrapes_running", 1)
    monkeypatch.setattr(app_globals, "plex", PlexConnector())
    monkeypatch.setattr(PlexConnector, "ensure_libraries", lambda self: True)

    orig_reject = web_routes.reject_upload

    def recording_reject(instance, file_name, reason):
        seen["rejected"].append(reason)
        return orig_reject(instance, file_name, reason)

    def extract(instance, zip_path, extract_dir, *args, **kwargs):
        seen["unpacked"] = True
        seen["extract_year"] = kwargs.get("plex_year")
        return {}, 0, "", "", ""

    def process(*args, **kwargs):
        seen["process_year"] = kwargs.get("plex_year")

    monkeypatch.setattr(web_routes, "reject_upload", recording_reject)
    monkeypatch.setattr(web_routes, "extract_and_list_zip", extract)
    monkeypatch.setattr(artwork_curator, "process_uploaded_artwork", process)

    def run(plex_year):
        source = tmp_path / "chunked-upload"
        source.write_bytes(b"a zip file")
        web_routes.save_uploaded_file(
            Instance(broadcast=True),
            "set.zip",
            [],
            [],
            "",
            plex_year,
            {"set.zip": {"temp_path": str(source)}},
            web_routes.re.compile(r".*"),
        )
        return seen

    return run


@pytest.mark.unit
@pytest.mark.parametrize(
    "raw_year, expected",
    [
        ("2024", 2024),
        (" 2024 ", 2024),
        (2024, 2024),
        ("", None),
        ("   ", None),
        (None, None),
    ],
)
def test_valid_plex_year_is_normalized_to_int_or_none(upload_spy, raw_year, expected):
    seen = upload_spy(raw_year)

    assert seen["rejected"] == []
    assert seen["unpacked"] is True
    assert seen["extract_year"] == expected
    assert type(seen["extract_year"]) is type(expected)
    assert seen["process_year"] == expected
    assert type(seen["process_year"]) is type(expected)


@pytest.mark.unit
@pytest.mark.parametrize("bad_year", ["abc", "202a", "2024.5", "0", "-1999", True])
def test_invalid_plex_year_falls_back_to_none(upload_spy, bad_year):
    seen = upload_spy(bad_year)

    assert seen["rejected"] == []
    assert seen["unpacked"] is True
    assert seen["extract_year"] is None
    assert seen["process_year"] is None
