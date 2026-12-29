"""An upload's fileName must not decide where its bytes are written.

The browser sends the name of the file it is uploading with every chunk, and save_uploaded_file
used to join that name onto its temporary folder to hold the archive while it was unpacked. A name
with ../ in it walked out of the folder and an absolute one replaced it, so any socket client could
write the upload's bytes anywhere the process could, config.json and the Python modules included.
Bytes that were not a ZIP then raised before anything removed them, and left the upload counted as
running.

These tests replay what a client sends: one upload_artwork_chunk, then upload_complete, through the
real handlers.
"""

import base64
import io
import os
import re
import tempfile
import zipfile

import pytest

import artwork_curator
import core.globals as app_globals
import web_routes
from plex.plex_connector import PlexConnector


class _StubSocket:
    """Records handlers registered via @socket.on(event) instead of a real Socket.IO server."""

    def __init__(self):
        self.handlers = {}

    def on(self, event):
        def register(func):
            self.handlers[event] = func
            return func
        return register


class _NullRunHistory:
    def add_run(self, **kwargs):
        return None


@pytest.fixture
def upload(tmp_path, monkeypatch):
    """Sends a whole upload through the two socket handlers and returns what the client was told.

    Every temporary file and folder the upload makes goes under tmp_path/"tmp", so a test can see
    exactly what was left behind and where.
    """
    temp_root = tmp_path / "tmp"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))

    socket = _StubSocket()
    monkeypatch.setattr(app_globals, "web_socket", socket)
    monkeypatch.setattr(app_globals, "plex", PlexConnector())
    monkeypatch.setattr(PlexConnector, "ensure_libraries", lambda self: True)
    web_routes.setup_socket_handlers(config=None, filename_pattern=re.compile(r".*"))

    messages = []

    def record_status(instance, message, color="primary", **kwargs):
        messages.append(("status", message, color))

    def record_log(instance, update_text, broadcast=False):
        messages.append(("log", update_text, None))

    def record_web(instance, event, data_to_include=None, silent=False):
        messages.append((event, data_to_include, None))

    monkeypatch.setattr(web_routes, "update_status", record_status)
    monkeypatch.setattr(web_routes, "update_log", record_log)
    monkeypatch.setattr(web_routes, "notify_web", record_web)
    monkeypatch.setattr(web_routes, "log_to_file", lambda label: None)
    monkeypatch.setattr(web_routes, "resume_log_file", lambda path: None)
    monkeypatch.setattr(web_routes, "RunHistory", lambda: _NullRunHistory())
    monkeypatch.setattr(app_globals, "cancel_scrape", False)
    monkeypatch.setattr(app_globals, "scrapes_running", 0)
    monkeypatch.setattr(app_globals, "upload_run_metadata", {})
    monkeypatch.setattr(app_globals, "main_bar", {})

    processed = []
    monkeypatch.setattr(
        artwork_curator,
        "process_uploaded_artwork",
        lambda instance, **kwargs: processed.append(kwargs["zip_title"]),
    )

    def send(file_name, payload, chunk_index=0):
        ack = socket.handlers["upload_artwork_chunk"]({
            "instance_id": "abc",
            "fileName": file_name,
            "chunkData": base64.b64encode(payload).decode(),
            "chunkIndex": chunk_index,
            "totalChunks": 1,
            "totalSize": 1.0,
            "startTime": 1_700_000_000_000,
            "currentTime": 1_700_000_001_000,
        })
        assert ack == "ok"
        socket.handlers["upload_complete"]({
            "instance_id": "abc",
            "fileName": file_name,
            "options": [],
            "filters": [],
            "plex_title": "",
            "plex_year": "",
        })

    send.temp_root = temp_root
    send.messages = messages
    send.processed = processed
    return send


def _left_behind(folder):
    return [os.path.join(root, name) for root, dirs, files in os.walk(folder) for name in files + dirs]


def _was_reported_as_an_error(messages):
    return any(kind == "status" and color == "danger" for kind, _, color in messages)


@pytest.mark.unit
def test_a_relative_name_cannot_write_outside_the_upload_folder(upload):
    upload("../escaped.txt", b"not a zip")

    assert _left_behind(upload.temp_root) == []
    assert app_globals.scrapes_running == 0
    assert _was_reported_as_an_error(upload.messages)
    assert upload.processed == []


@pytest.mark.unit
def test_an_absolute_name_cannot_write_where_it_points(upload, tmp_path):
    target = tmp_path / "config"
    target.mkdir()

    upload(str(target / "config.json"), b'{"auth_enabled": false}')

    assert _left_behind(target) == []
    assert _left_behind(upload.temp_root) == []
    assert app_globals.scrapes_running == 0
    assert _was_reported_as_an_error(upload.messages)
    assert upload.processed == []


@pytest.mark.unit
@pytest.mark.parametrize("file_name", ["", ".", ".."])
def test_a_name_with_no_file_in_it_is_rejected(upload, file_name):
    upload(file_name, b"not a zip")

    assert _left_behind(upload.temp_root) == []
    assert app_globals.scrapes_running == 0
    assert _was_reported_as_an_error(upload.messages)
    assert upload.processed == []


@pytest.mark.unit
def test_a_name_with_a_null_byte_is_rejected(upload):
    # No browser sends this, but a hand written socket client can, and the path functions raise
    # on it rather than answering.
    upload("a\x00b.zip", b"not a zip")

    assert _left_behind(upload.temp_root) == []
    assert app_globals.scrapes_running == 0
    assert _was_reported_as_an_error(upload.messages)
    assert upload.processed == []


@pytest.mark.unit
def test_a_plain_name_that_is_not_a_zip_is_reported_and_stops_the_upload(upload):
    upload("set.zip", b"not a zip")

    assert _left_behind(upload.temp_root) == []
    assert app_globals.scrapes_running == 0
    assert _was_reported_as_an_error(upload.messages)
    assert upload.processed == []


@pytest.mark.unit
def test_a_missing_name_is_rejected(upload):
    # Only the first chunk reads the name as text, so a client that starts at chunk 1 and never
    # sends a name reaches save_uploaded_file with None.
    upload(None, b"not a zip", chunk_index=1)

    assert _left_behind(upload.temp_root) == []
    assert app_globals.scrapes_running == 0
    assert _was_reported_as_an_error(upload.messages)
    assert upload.processed == []


@pytest.mark.unit
def test_a_rejected_name_leaves_another_running_upload_counted(upload, monkeypatch):
    monkeypatch.setattr(app_globals, "scrapes_running", 1)

    upload("../escaped.txt", b"not a zip")

    assert app_globals.scrapes_running == 1
    assert ("scrape_state", {"running": False, "type": "upload"}, None) not in upload.messages
    assert _was_reported_as_an_error(upload.messages)


@pytest.mark.unit
def test_a_plain_name_is_unpacked_and_processed(upload):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w"):
        pass

    upload("My Show (2024) [someone].zip", archive.getvalue())

    assert upload.processed == ["My Show (2024)"]
    assert _left_behind(upload.temp_root) == []
    assert app_globals.scrapes_running == 0
    assert not _was_reported_as_an_error(upload.messages)


@pytest.mark.unit
def test_a_legacy_zip_with_source_txt_is_rejected_and_stops_the_upload(upload):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zip_file:
        zip_file.writestr("source.txt", b"Title: \xff\xfe\n")

    upload("set.zip", archive.getvalue())

    assert _left_behind(upload.temp_root) == []
    assert app_globals.scrapes_running == 0
    assert any(
        kind == "log" and "Legacy Mediux ZIP files are no longer supported" in msg
        for kind, msg, _ in upload.messages
    )
    assert upload.processed == []


@pytest.mark.unit
def test_a_name_too_long_for_the_filesystem_is_reported_and_stops_the_upload(upload):
    # A bare name passes the name check, but the move then fails because no filesystem takes a
    # name this long. The failure has to reach the client and take the upload off the count.
    upload("a" * 300 + ".zip", b"not a zip")

    assert _left_behind(upload.temp_root) == []
    assert app_globals.scrapes_running == 0
    assert _was_reported_as_an_error(upload.messages)
    assert upload.processed == []

