"""The get_log_file socket handler opens only the run logs the run history points at.

The name comes from the socket client, and login can be off, so any other name would let a
client read whatever file the process can.
"""

import errno
import os
from datetime import datetime, timezone

import pytest

import core.globals as globals
from core.enums import RunOutcome, RunTrigger, RunType
from services.run_history import RunHistory

SECRET = "invented-plex-token"
REFUSED = "No run in the run history has this log file"


@pytest.fixture
def app_dir(tmp_path, monkeypatch):
    """A working directory laid out like the app's, since its log and config paths are relative."""
    (tmp_path / "logs").mkdir()
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.json").write_text(SECRET, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _record_run(log_file):
    # Dated from now, because the run history prunes old runs on save.
    now = datetime.now(timezone.utc).isoformat()
    globals.run_log.path = log_file
    RunHistory().add_run(RunType.BULK.value, "invented_bulk.txt", now, now,
                         RunTrigger.MANUAL.value, RunOutcome.SUCCESS.value)


def _get_log_file(web_harness, log_file_name):
    client = web_harness.socket_client()
    client.emit("get_log_file", {"instance_id": "abc", "log_file_name": log_file_name})
    replies = [message["args"][0] for message in client.get_received() if message["name"] == "get_log_file"]
    assert len(replies) == 1, "get_log_file has to answer exactly once"
    return replies[0]


def _assert_refused(reply):
    assert reply["success"] is False
    assert reply["contents"] == ""
    assert reply["error"] == REFUSED


@pytest.mark.unit
def test_a_name_that_walks_out_of_the_log_folder_gets_no_contents(web_harness, app_dir):
    _assert_refused(_get_log_file(web_harness, "../config/config.json"))


@pytest.mark.unit
def test_a_plain_name_no_run_points_at_gets_no_contents(web_harness, app_dir):
    (app_dir / "logs" / "stray.log").write_text(SECRET, encoding="utf-8")
    # The listed name contains the stray one, so a partial match would open the stray file.
    _record_run("not_stray.log")

    _assert_refused(_get_log_file(web_harness, "stray.log"))


@pytest.mark.unit
def test_a_name_from_the_run_history_gets_that_logs_contents(web_harness, app_dir):
    (app_dir / "logs" / "first.log").write_text("the first run", encoding="utf-8")
    (app_dir / "logs" / "second.log").write_text("the second run", encoding="utf-8")
    _record_run("first.log")
    _record_run("second.log")

    reply = _get_log_file(web_harness, "first.log")

    assert reply["success"] is True
    assert reply["contents"] == "the first run"
    assert reply["error"] == ""


@pytest.mark.unit
def test_a_listed_log_that_is_gone_says_why_it_cannot_be_read(web_harness, app_dir):
    _record_run("gone.log")

    reply = _get_log_file(web_harness, "gone.log")

    assert reply["success"] is False
    assert reply["contents"] == ""
    assert reply["error"] == os.strerror(errno.ENOENT)


@pytest.mark.unit
@pytest.mark.parametrize("log_file_name", ["", None, "../"])
def test_a_request_that_names_no_file_is_refused(web_harness, app_dir, log_file_name):
    """A run that wrote no log is recorded with an empty name, which must not match one."""
    _record_run(None)

    _assert_refused(_get_log_file(web_harness, log_file_name))


@pytest.mark.unit
def test_a_path_before_a_listed_name_still_reads_the_log_folder(web_harness, app_dir):
    (app_dir / "logs" / "listed.log").write_text("the listed run", encoding="utf-8")
    (app_dir / "config" / "listed.log").write_text(SECRET, encoding="utf-8")
    _record_run("listed.log")

    reply = _get_log_file(web_harness, "../config/listed.log")

    assert reply["contents"] == "the listed run"
