"""Unit test for the load_run_history Socket.IO handler (web_routes.py)."""

import re
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

import core.globals as globals
import web_routes
from services.run_history import RunHistory
from core.enums import RunType, RunTrigger, RunOutcome

OUTCOME_SUCCESS = RunOutcome.SUCCESS.value
RUN_TYPE_BULK = RunType.BULK.value
RUN_TYPE_WEBHOOK = RunType.WEBHOOK.value
TRIGGER_MANUAL = RunTrigger.MANUAL.value
TRIGGER_RADARR = RunTrigger.RADARR.value


def _iso():
    return datetime.now(timezone.utc).isoformat()


class _StubSocket:
    """Records handlers registered via @socket.on(event) instead of a real Socket.IO server."""

    def __init__(self):
        self.handlers = {}

    def on(self, event):
        def register(func):
            self.handlers[event] = func
            return func
        return register


@pytest.fixture
def stub_socket(monkeypatch):
    socket = _StubSocket()
    monkeypatch.setattr(globals, "web_socket", socket)
    web_routes.setup_socket_handlers(config=None, filename_pattern=re.compile(r".*"))
    return socket


@pytest.mark.unit
def test_load_run_history_emits_recent_runs(tmp_path, stub_socket, monkeypatch):
    history = RunHistory(str(tmp_path / "run_history.json"))
    history.add_run(RUN_TYPE_BULK, "bulk_import.txt", _iso(), _iso(), TRIGGER_MANUAL, OUTCOME_SUCCESS)
    monkeypatch.setattr(web_routes, "RunHistory", lambda: history)

    emitted = {}

    def fake_notify_web(instance, event, data_to_include=None, silent=False):
        emitted["event"] = event
        emitted["data"] = data_to_include

    with patch("web_routes.notify_web", side_effect=fake_notify_web):
        stub_socket.handlers["load_run_history"]({"instance_id": "abc"})

    assert emitted["event"] == "load_run_history"
    assert len(emitted["data"]["runs"]) == 1
    assert emitted["data"]["runs"][0]["label"] == "bulk_import.txt"
    assert emitted["data"]["run_type"] == "all"


@pytest.mark.unit
def test_load_run_history_narrows_to_the_requested_run_type(tmp_path, stub_socket, monkeypatch):
    history = RunHistory(str(tmp_path / "run_history.json"))
    history.add_run(RUN_TYPE_BULK, "bulk_import.txt", _iso(), _iso(), TRIGGER_MANUAL, OUTCOME_SUCCESS)
    history.add_run(RUN_TYPE_WEBHOOK, "The Matrix (1999)", _iso(), _iso(), TRIGGER_RADARR, OUTCOME_SUCCESS)
    monkeypatch.setattr(web_routes, "RunHistory", lambda: history)

    emitted = {}

    def fake_notify_web(instance, event, data_to_include=None, silent=False):
        emitted["data"] = data_to_include

    with patch("web_routes.notify_web", side_effect=fake_notify_web):
        stub_socket.handlers["load_run_history"]({"instance_id": "abc", "run_type": RUN_TYPE_WEBHOOK})

    assert [run["label"] for run in emitted["data"]["runs"]] == ["The Matrix (1999)"]
    assert emitted["data"]["run_type"] == RUN_TYPE_WEBHOOK


@pytest.mark.unit
def test_an_unknown_run_type_falls_back_to_every_run(tmp_path, stub_socket, monkeypatch):
    """The filter comes off the wire, so a value that isn't a run type must not silently
    return nothing - it shows everything, the way the unfiltered table does."""
    history = RunHistory(str(tmp_path / "run_history.json"))
    history.add_run(RUN_TYPE_BULK, "bulk_import.txt", _iso(), _iso(), TRIGGER_MANUAL, OUTCOME_SUCCESS)
    monkeypatch.setattr(web_routes, "RunHistory", lambda: history)

    emitted = {}

    def fake_notify_web(instance, event, data_to_include=None, silent=False):
        emitted["data"] = data_to_include

    with patch("web_routes.notify_web", side_effect=fake_notify_web):
        stub_socket.handlers["load_run_history"]({"instance_id": "abc", "run_type": "nonsense"})

    assert len(emitted["data"]["runs"]) == 1
    assert emitted["data"]["run_type"] == "all"


@pytest.mark.unit
def test_load_run_history_with_no_runs_emits_an_empty_list(tmp_path, stub_socket, monkeypatch):
    history = RunHistory(str(tmp_path / "run_history.json"))
    monkeypatch.setattr(web_routes, "RunHistory", lambda: history)

    emitted = {}

    def fake_notify_web(instance, event, data_to_include=None, silent=False):
        emitted["data"] = data_to_include

    with patch("web_routes.notify_web", side_effect=fake_notify_web):
        stub_socket.handlers["load_run_history"]({"instance_id": "abc"})

    assert emitted["data"]["runs"] == []


def _emitted_runs(history, stub_socket, monkeypatch):
    monkeypatch.setattr(web_routes, "RunHistory", lambda: history)
    emitted = {}

    def fake_notify_web(instance, event, data_to_include=None, silent=False):
        emitted["data"] = data_to_include

    with patch("web_routes.notify_web", side_effect=fake_notify_web):
        stub_socket.handlers["load_run_history"]({"instance_id": "abc"})

    return emitted["data"]["runs"]


MARKUP = "<img src=x onerror=alert(1)>"

# One label for each kind of label cell, each carrying markup, and what the cell should show.
MARKUP_LABELS = [
    ("https://mediux.pro/sets/" + MARKUP, "url", "https://mediux.io/sets/" + MARKUP),
    ("https://" + MARKUP, "url_error", "https://" + MARKUP),
    ("kometa_" + MARKUP, "kometa", "Kometa <Img Src=X Onerror=Alert(1)>"),
    (MARKUP + ".txt", "bulk_import", MARKUP + ".txt"),
    (MARKUP, "text", MARKUP),
]


@pytest.mark.unit
@pytest.mark.parametrize("label, kind, text", MARKUP_LABELS)
def test_load_run_history_sends_each_kind_of_label_as_data_not_markup(tmp_path, stub_socket, monkeypatch,
                                                                       label, kind, text):
    """A run label is a bulk file name or a scrape URL, so it can hold markup or an
    apostrophe. The handler sends it as values for the page to write as text, and builds
    no markup around it for the page to write as HTML."""
    history = RunHistory(str(tmp_path / "run_history.json"))
    history.add_run(RUN_TYPE_BULK, label, _iso(), _iso(), TRIGGER_MANUAL, OUTCOME_SUCCESS)

    [run] = _emitted_runs(history, stub_socket, monkeypatch)

    assert "html_label" not in run
    assert run["label"] == label
    assert run["label_kind"] == kind
    assert run["label_text"] == text
    for value in run.values():
        assert "onclick" not in str(value)


@pytest.mark.unit
def test_an_apostrophe_in_a_label_reaches_the_page_unchanged(tmp_path, stub_socket, monkeypatch):
    """The label went into an inline onclick argument, where an apostrophe ended the string."""
    label = "https://mediux.io/sets/1'); alert(1); ('"
    history = RunHistory(str(tmp_path / "run_history.json"))
    history.add_run(RUN_TYPE_BULK, label, _iso(), _iso(), TRIGGER_MANUAL, OUTCOME_SUCCESS)

    [run] = _emitted_runs(history, stub_socket, monkeypatch)

    assert run["label_text"] == label
    assert run["url_id"] == "1'); alert(1); ('"


@pytest.mark.unit
def test_a_url_label_gains_the_parts_its_cell_shows(tmp_path, stub_socket, monkeypatch):
    """The page shows a scrape URL as its source, a type icon and the set id, so the
    handler sends those as plain strings next to the raw label."""
    history = RunHistory(str(tmp_path / "run_history.json"))
    for label in ("https://mediux.pro/sets/12345", "https://example.com/things/9",
                  "https://mediux.pro", "bulk_import.txt", "kometa_run", ""):
        history.add_run(RUN_TYPE_BULK, label, _iso(), _iso(), TRIGGER_MANUAL, OUTCOME_SUCCESS)

    runs = {run["label"]: run for run in _emitted_runs(history, stub_socket, monkeypatch)}

    mediux = runs["https://mediux.pro/sets/12345"]
    assert mediux["label_kind"] == "url"
    assert mediux["label_text"] == "https://mediux.io/sets/12345"
    assert mediux["url_source"] == "MediUX"
    assert mediux["url_type_icon"] == "brush"
    assert mediux["url_type_label"] == "Set"
    assert mediux["url_id"] == "12345"

    unknown = runs["https://example.com/things/9"]
    assert unknown["url_source"] == "Unknown"
    assert unknown["url_type_icon"] == "question-circle"
    assert unknown["url_type_label"] == "Unknown URL type"
    assert unknown["url_id"] == "9"

    assert runs["https://mediux.pro"]["label_kind"] == "url_error"
    assert runs["bulk_import.txt"]["label_kind"] == "bulk_import"
    assert runs["kometa_run"]["label_kind"] == "kometa"
    assert runs["kometa_run"]["label_text"] == "Kometa Run"
    assert "label_kind" not in runs[""]

    # Only a URL the handler could read gains the parsed parts.
    for label in ("https://mediux.pro", "bulk_import.txt", "kometa_run", ""):
        assert not any(key.startswith("url_") for key in runs[label])
