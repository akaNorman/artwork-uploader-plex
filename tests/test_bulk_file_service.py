"""
Tests for the filename guard on BulkFileService.

The bulk import socket handlers pass the client's filename straight to the
service, and get_bulk_file_path used to join it onto bulk_imports/ as it came.
A name like ../config/config.json walked out of the directory and an absolute
name replaced the whole path, so the socket could read, write, rename and
delete any file the process could reach. Every service method resolves its
path through get_bulk_file_path, so the guard there is what closes all of them.
"""

import os

import pytest

from services.bulk_file_service import BulkFileService


SECRET = '{"plex_token": "do-not-leak"}'


@pytest.fixture
def service(tmp_path):
    (tmp_path / "bulk_imports").mkdir()
    return BulkFileService(str(tmp_path))


@pytest.fixture
def outside_file(tmp_path):
    """A file beside bulk_imports/ that a ../ name reaches on the unguarded code."""
    path = tmp_path / "escape.txt"
    path.write_text(SECRET, encoding="utf-8")
    return path


def bulk_dir(tmp_path):
    return tmp_path / "bulk_imports"


# * The name guard ---

@pytest.mark.unit
def test_a_parent_directory_name_is_rejected(service):
    with pytest.raises(ValueError):
        service.get_bulk_file_path("../escape.txt")


@pytest.mark.unit
def test_an_absolute_name_is_rejected(service, outside_file):
    with pytest.raises(ValueError):
        service.get_bulk_file_path(str(outside_file))


@pytest.mark.unit
def test_a_name_with_a_directory_part_is_rejected(service):
    with pytest.raises(ValueError):
        service.get_bulk_file_path("nested/bulk_import.txt")


@pytest.mark.unit
@pytest.mark.parametrize("name", ["config.json", "bulk_import", "bulk_import.txt.py", ".."])
def test_a_name_without_a_txt_suffix_is_rejected(service, name):
    with pytest.raises(ValueError):
        service.get_bulk_file_path(name)


@pytest.mark.unit
def test_an_empty_name_is_rejected(service):
    with pytest.raises(ValueError):
        service.get_bulk_file_path("")


@pytest.mark.unit
def test_a_symlink_out_of_bulk_imports_is_rejected(service, tmp_path, outside_file):
    """A plain basename can still point outside once resolved, so the resolved
    path is what has to sit inside bulk_imports/."""
    os.symlink(outside_file, bulk_dir(tmp_path) / "link.txt")

    with pytest.raises(ValueError):
        service.get_bulk_file_path("link.txt")


@pytest.mark.unit
def test_a_plain_name_resolves_inside_bulk_imports(service, tmp_path):
    path = service.get_bulk_file_path("bulk_import.txt")

    assert os.path.realpath(path) == os.path.realpath(bulk_dir(tmp_path) / "bulk_import.txt")


@pytest.mark.unit
def test_no_name_falls_back_to_the_default_file(service, tmp_path):
    path = service.get_bulk_file_path()

    assert os.path.realpath(path) == os.path.realpath(bulk_dir(tmp_path) / "bulk_import.txt")


# * Every file operation fails closed ---

@pytest.mark.unit
def test_write_does_not_create_or_overwrite_a_file_outside(service, tmp_path, outside_file):
    with pytest.raises(ValueError):
        service.write_file("import os", "../escape.txt")
    with pytest.raises(ValueError):
        service.write_file("import os", "../planted.txt")

    assert outside_file.read_text(encoding="utf-8") == SECRET
    assert not (tmp_path / "planted.txt").exists()


@pytest.mark.unit
def test_read_does_not_return_a_file_outside(service, outside_file):
    with pytest.raises(ValueError):
        service.read_file("../escape.txt")


@pytest.mark.unit
def test_rename_does_not_move_a_file_from_outside(service, tmp_path, outside_file):
    with pytest.raises(ValueError):
        service.rename_file("../escape.txt", "stolen.txt")

    assert outside_file.read_text(encoding="utf-8") == SECRET
    assert not (bulk_dir(tmp_path) / "stolen.txt").exists()


@pytest.mark.unit
def test_rename_does_not_move_a_file_to_outside(service, tmp_path):
    inside = bulk_dir(tmp_path) / "bulk_import.txt"
    inside.write_text("# list", encoding="utf-8")

    with pytest.raises(ValueError):
        service.rename_file("bulk_import.txt", "../moved.txt")

    assert inside.exists()
    assert not (tmp_path / "moved.txt").exists()


@pytest.mark.unit
def test_delete_does_not_remove_a_file_outside(service, outside_file):
    with pytest.raises(ValueError):
        service.delete_file("../escape.txt")

    assert outside_file.exists()


@pytest.mark.unit
def test_exists_check_does_not_probe_outside(service, outside_file):
    with pytest.raises(ValueError):
        service.file_exists("../escape.txt")


# * Plain names still work ---

@pytest.mark.unit
def test_a_plain_name_saves_loads_renames_and_deletes(service, tmp_path):
    service.write_file("# my list", "bulk_import.txt")
    assert (bulk_dir(tmp_path) / "bulk_import.txt").read_text(encoding="utf-8") == "# my list"

    assert service.file_exists("bulk_import.txt")
    assert service.read_file("bulk_import.txt") == "# my list"

    service.rename_file("bulk_import.txt", "movies.txt")
    assert not (bulk_dir(tmp_path) / "bulk_import.txt").exists()
    assert service.read_file("movies.txt") == "# my list"

    service.delete_file("movies.txt")
    assert not (bulk_dir(tmp_path) / "movies.txt").exists()


@pytest.mark.unit
def test_writing_creates_bulk_imports_on_a_first_run(tmp_path):
    service = BulkFileService(str(tmp_path))

    service.write_file("# first", "bulk_import.txt")

    assert (bulk_dir(tmp_path) / "bulk_import.txt").read_text(encoding="utf-8") == "# first"


# * The socket handlers report a rejected name ---

@pytest.fixture
def bulk_socket(web_harness, service, monkeypatch):
    import core.globals as app_globals
    monkeypatch.setattr(app_globals, "bulk_file_service", service)
    return web_harness.socket_client()


def replies_to(client, event):
    return [message["args"][0] for message in client.get_received() if message["name"] == event]


@pytest.mark.unit
def test_save_handler_reports_a_rejected_name(bulk_socket, tmp_path, outside_file):
    bulk_socket.emit("save_bulk_import", {"instance_id": "abc", "content": "import os", "filename": "../escape.txt"})

    received = bulk_socket.get_received()
    saved = [m["args"][0] for m in received if m["name"] == "save_bulk_import"]
    statuses = [m["args"][0] for m in received if m["name"] == "status_update"]
    assert saved and saved[0]["saved"] is False
    assert statuses and statuses[0]["color"] == "danger"
    assert outside_file.read_text(encoding="utf-8") == SECRET


@pytest.mark.unit
def test_load_handler_reports_a_rejected_name_without_the_contents(bulk_socket, outside_file):
    bulk_socket.emit("load_bulk_import", {"instance_id": "abc", "filename": "../escape.txt"})

    loaded = replies_to(bulk_socket, "load_bulk_import")
    assert loaded and loaded[0]["loaded"] is False
    assert "error" in loaded[0]
    assert "bulk_import_text" not in loaded[0]


@pytest.mark.unit
def test_rename_handler_reports_a_rejected_name(bulk_socket, tmp_path, outside_file):
    bulk_socket.emit("rename_bulk_file", {"instance_id": "abc", "old_filename": "../escape.txt", "new_filename": "stolen.txt"})

    received = bulk_socket.get_received()
    renamed = [m["args"][0] for m in received if m["name"] == "rename_bulk_file"]
    statuses = [m["args"][0] for m in received if m["name"] == "status_update"]
    assert renamed and renamed[0]["renamed"] is False
    assert statuses and statuses[0]["color"] == "danger"
    assert outside_file.exists()
    assert not (bulk_dir(tmp_path) / "stolen.txt").exists()


@pytest.mark.unit
def test_delete_handler_reports_a_rejected_name(bulk_socket, outside_file):
    bulk_socket.emit("delete_bulk_file", {"instance_id": "abc", "filename": "../escape.txt"})

    received = bulk_socket.get_received()
    deleted = [m["args"][0] for m in received if m["name"] == "delete_bulk_file"]
    statuses = [m["args"][0] for m in received if m["name"] == "status_update"]
    assert deleted and deleted[0]["deleted"] is False
    assert statuses and statuses[0]["color"] == "danger"
    assert outside_file.exists()


# * The scheduler route to the same files ---

@pytest.fixture
def schedule_history(tmp_path, monkeypatch):
    from services.run_history import RunHistory
    real_history = RunHistory(str(tmp_path / "run_history.json"))
    monkeypatch.setattr("artwork_curator.RunHistory", lambda: real_history)
    return real_history


@pytest.mark.unit
def test_a_schedule_naming_a_file_outside_does_not_read_it(service, outside_file, schedule_history, monkeypatch):
    """add_schedule stores a client-supplied file name, and the scheduler later reads
    it through find_bulk_file. The socket tests above cover only the four bulk file
    events, so this route needs its own test."""
    from unittest.mock import patch

    import core.globals as app_globals
    from artwork_curator import process_bulk_file_on_schedule
    from core.enums import RunOutcome
    from models.instance import Instance

    monkeypatch.setattr(app_globals, "bulk_file_service", service)

    with (
        patch("artwork_curator.run_bulk_import_scrape_in_thread") as mock_run,
        patch("artwork_curator.log_to_file"),
        patch("artwork_curator.send_notification"),
        patch("artwork_curator.update_log"),
    ):
        process_bulk_file_on_schedule(Instance(mode="cli"), "../escape.txt", "schedule-id")

    mock_run.assert_not_called()
    runs = schedule_history.get_runs()
    assert len(runs) == 1
    assert runs[0]["outcome"] == RunOutcome.FAILED.value
    assert outside_file.read_text(encoding="utf-8") == SECRET
