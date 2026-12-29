"""save_config writes the schedules the settings page sends to config.json.

A stored schedule is rebuilt on every start, so save_config has to turn a malformed one away as the
add_schedule event does, not write it and find it later.
"""

import copy

import pytest

import core.globals as app_globals
import web_routes
from models.bulk_schedule import BulkSchedule
from tests.conftest import StubConfig

pytestmark = pytest.mark.unit


class StubPlex:
    def reconnect(self, config):
        """The real one reconnects to the Plex server named in the saved config."""


@pytest.fixture
def config_socket(web_harness, monkeypatch):
    config = web_harness.config
    config.auth_password_hash = ""
    config.schedules = []
    config.saves = []
    config.save = lambda: config.saves.append(copy.deepcopy(config.schedules))
    monkeypatch.setattr(web_routes, "Config", lambda: StubConfig(**copy.copy(vars(config))))
    monkeypatch.setattr(app_globals, "plex", StubPlex())
    return web_harness.socket_client(), config


@pytest.mark.parametrize("schedule", [
    pytest.param({"time": "<img src=x>", "last_run_status": "never_run"}, id="markup-time"),
    pytest.param({"interval_value": "abc", "interval_unit": "hours", "last_run_status": "never_run"},
                 id="string-interval"),
    pytest.param({"time": "02:00", "last_run": "9999-12-31T22:00:00", "last_run_status": "never_run"},
                 id="last-run-at-the-calendar-end"),
])
def test_save_config_writes_no_malformed_schedule(config_socket, schedule):
    client, config = config_socket

    client.emit("save_config", {"instance_id": "abc", "config": {
        "auth_password": "",
        "schedules": [{"id": "sched-1", "file": "zephyr_nightly.txt", **schedule}],
    }})

    written = [entry for save in config.saves for entry in save] + config.schedules
    assert all(BulkSchedule(**entry).is_well_formed() for entry in written)


def test_save_config_keeps_the_stored_schedules_and_saves_the_settings(config_socket):
    client, config = config_socket
    stored = {"id": "sched-2", "file": "quokka_weekly.txt", "time": "03:15", "last_run_status": "never_run"}
    config.schedules = [stored]

    client.emit("save_config", {"instance_id": "abc", "config": {
        "auth_password": "",
        "webhook_token": "wombat-token",
        "schedules": [],
    }})

    assert config.webhook_token == "wombat-token"
    assert config.saves == [[stored]]
    assert config.schedules == [stored]
