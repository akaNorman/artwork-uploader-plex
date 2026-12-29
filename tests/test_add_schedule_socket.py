"""The add_schedule socket event refuses a malformed schedule before it reaches config.json.

A stored schedule is rebuilt on every start, so one the scheduler cannot take has to be turned
away at the socket, not written and found later.
"""

import copy
import queue
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import schedule

import core.globals as app_globals
from artwork_curator import catch_up_missed_schedules, record_schedule_run, setup_scheduler_on_first_load
from core.exceptions import ConfigLoadError, ConfigSaveError
from models.instance import Instance
from services.bulk_file_service import BulkFileService
from services.run_history import RunHistory
from services.scheduler_service import SchedulerService

pytestmark = pytest.mark.unit

SCRIPT = Path(__file__).resolve().parent.parent / "static" / "web_interface.js"


@pytest.fixture
def schedule_socket(web_harness, monkeypatch):
    scheduler = SchedulerService()
    monkeypatch.setattr(app_globals, "scheduler_service", scheduler)

    config = web_harness.config
    config.schedules = []
    config.saves = []
    config.save = lambda: config.saves.append(copy.deepcopy(config.schedules))

    client = web_harness.socket_client()
    yield client, config, scheduler
    scheduler.stop()
    scheduler.clear_all_schedules()


def replies_to(client, event):
    return [message["args"][0] for message in client.get_received() if message["name"] == event]


MALFORMED = [
    pytest.param({"time": "<img src=x>", "last_run_status": "never_run"}, id="markup-time-new"),
    pytest.param({"time": "<img src=x>", "last_run_status": "success",
                  "last_run": "2099-03-04T02:00:00"}, id="markup-time-edited"),
    pytest.param({"time": "25:00", "last_run_status": "never_run"}, id="hour-out-of-range"),
    pytest.param({"time": "02:00:00", "last_run_status": "never_run"}, id="time-with-seconds"),
    pytest.param({"interval_value": "abc", "interval_unit": "hours", "last_run_status": "never_run"},
                 id="string-interval"),
    pytest.param({"interval_value": "abc", "interval_unit": "hours", "run_now": True},
                 id="string-interval-run-now"),
    pytest.param({"interval_value": -2, "interval_unit": "days", "last_run_status": "never_run"},
                 id="negative-interval"),
    pytest.param({"time": "02:00", "last_run": "<img src=x>", "last_run_status": "success"},
                 id="markup-last-run"),
    pytest.param({"time": "02:75", "last_run_status": "success", "last_run": "2099-03-04T02:00:00"},
                 id="minute-out-of-range"),
    pytest.param({"time": 5, "last_run_status": "success"}, id="time-not-text"),
    pytest.param({"time": "02:00", "last_run": 5, "last_run_status": "success"}, id="last-run-not-text"),
    pytest.param({"interval_value": True, "interval_unit": "hours", "run_now": True}, id="boolean-interval"),
    pytest.param({"interval_value": 0, "interval_unit": "hours", "last_run": "2099-03-04T02:00:00",
                  "last_run_status": "success"}, id="zero-interval"),
    pytest.param({"interval_value": 3, "interval_unit": "minutes", "run_now": True}, id="unit-not-hours-or-days"),
    pytest.param({"interval_value": 5_000_000, "interval_unit": "days", "run_now": True},
                 id="interval-past-the-calendar"),
    pytest.param({"interval_value": 6, "interval_unit": "hours", "last_run": "9999-12-31T22:00:00",
                  "next_run": "2099-03-04T08:00:00", "last_run_status": "success"}, id="last-run-at-the-calendar-end"),
    pytest.param({"time": "02:00", "last_run": "2099-03-04T02:00:00+00:00", "last_run_status": "success"},
                 id="last-run-with-time-zone"),
]


@pytest.mark.parametrize("timing", MALFORMED)
def test_a_malformed_schedule_is_refused_and_not_saved(schedule_socket, timing):
    client, config, scheduler = schedule_socket

    client.emit("add_schedule", {"instance_id": "abc", "file": "zephyr_nightly.txt", **timing})

    replies = replies_to(client, "add_schedule")
    assert replies and replies[0]["added"] is False
    assert config.saves == []
    assert config.schedules == []
    assert scheduler.get_jobs_for_file("zephyr_nightly.txt") == []


def test_editing_a_schedule_with_a_malformed_time_keeps_the_stored_one(schedule_socket):
    client, config, scheduler = schedule_socket
    client.emit("add_schedule", {"instance_id": "abc", "file": "zephyr_nightly.txt",
                                 "time": "03:15", "last_run_status": "never_run"})
    stored = copy.deepcopy(config.schedules)
    schedule_id = stored[0]["id"]
    client.get_received()

    client.emit("add_schedule", {"instance_id": "abc", "id": schedule_id, "file": "zephyr_nightly.txt",
                                 "time": "<img src=x>", "last_run_status": "never_run"})

    assert replies_to(client, "add_schedule")[0]["added"] is False
    assert config.schedules == stored
    assert scheduler.get_jobs_for_file("zephyr_nightly.txt") == [schedule_id]


@pytest.mark.parametrize("timing", [
    pytest.param({"time": "23:59", "last_run_status": "never_run"}, id="daily"),
    pytest.param({"time": "00:00", "last_run_status": "never_run"}, id="midnight"),
    pytest.param({"interval_value": 1, "interval_unit": "hours", "last_run_status": "never_run"},
                 id="one-hour"),
    pytest.param({"interval_value": 6, "interval_unit": "hours", "last_run_status": "never_run"},
                 id="interval"),
    pytest.param({"interval_value": 2, "interval_unit": "days", "run_now": True}, id="interval-run-now"),
])
def test_a_well_formed_schedule_is_saved_and_scheduled(schedule_socket, timing):
    client, config, scheduler = schedule_socket

    client.emit("add_schedule", {"instance_id": "abc", "file": "zephyr_nightly.txt", **timing})

    replies = replies_to(client, "add_schedule")
    assert replies and replies[0]["added"] is True
    assert len(config.saves) == 1
    assert [entry["file"] for entry in config.schedules] == ["zephyr_nightly.txt"]
    assert scheduler.get_jobs_for_file("zephyr_nightly.txt") == [config.schedules[0]["id"]]


def test_editing_an_interval_schedule_with_run_now_off_answers_with_the_next_run(schedule_socket):
    client, config, scheduler = schedule_socket
    client.emit("add_schedule", {"instance_id": "abc", "file": "zephyr_nightly.txt", "interval_value": 2,
                                 "interval_unit": "days", "last_run": "2099-03-04T02:00:00",
                                 "last_run_status": "success"})
    schedule_id = config.schedules[0]["id"]
    client.get_received()

    before = datetime.now()
    client.emit("add_schedule", {"instance_id": "abc", "id": schedule_id, "file": "zephyr_nightly.txt",
                                 "last_run": "2099-03-04T02:00:00", "last_run_status": "success",
                                 "interval_value": 6, "interval_unit": "hours", "run_now": False})
    after = datetime.now()

    replies = replies_to(client, "add_schedule")
    assert len(replies) == 1
    assert replies[0]["added"] is True
    assert replies[0]["id"] == schedule_id
    next_run = datetime.fromisoformat(replies[0]["next_run"])
    assert before + timedelta(hours=6) <= next_run <= after + timedelta(hours=6)
    assert replies[0]["next_run"] == next_run.isoformat()
    assert scheduler.scheduled_jobs[schedule_id].next_run == next_run


@pytest.fixture
def set_clock(monkeypatch):
    """Stop the clock the schedules are worked out against, at the moment the test names."""
    def stop_at(moment):
        class StoppedClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return moment

        monkeypatch.setattr(schedule.datetime, "datetime", StoppedClock)
        monkeypatch.setattr("models.bulk_schedule.datetime", StoppedClock)
        monkeypatch.setattr("services.scheduler_service.datetime", StoppedClock)
        monkeypatch.setattr("artwork_curator.datetime", StoppedClock)
        monkeypatch.setattr("web_routes.datetime", StoppedClock)

    return stop_at


def restart_at(moment, config, scheduler, set_clock):
    """Start the app again at the moment named, on what the last save left in config.json."""
    scheduler.stop()
    scheduler.clear_all_schedules()
    config.schedules = copy.deepcopy(config.saves[-1])
    set_clock(moment)
    setup_scheduler_on_first_load(Instance(mode="cli"))


def test_an_interval_edit_with_run_now_off_keeps_its_next_run_across_a_restart(schedule_socket, set_clock):
    client, config, scheduler = schedule_socket
    set_clock(datetime(2099, 3, 4, 9, 0))

    client.emit("add_schedule", {"instance_id": "abc", "id": "zephyr-weekly", "file": "zephyr_nightly.txt",
                                 "last_run": "2099-03-04T02:00:00", "last_run_status": "success",
                                 "interval_value": 7, "interval_unit": "days", "run_now": False})

    shown = replies_to(client, "add_schedule")[0]["next_run"]
    assert shown == "2099-03-11T09:00:00"
    saved = config.saves[-1]
    assert [entry["next_run"] for entry in saved] == [shown]

    scheduler.clear_all_schedules()
    config.schedules = copy.deepcopy(saved)
    set_clock(datetime(2099, 3, 7, 9, 0))
    setup_scheduler_on_first_load(Instance(mode="cli"))

    assert scheduler.scheduled_jobs["zephyr-weekly"].next_run == datetime(2099, 3, 11, 9, 0)


@pytest.mark.parametrize("run_now, restarts, next_run", [
    pytest.param(False, [datetime(2099, 3, 7, 9, 0), datetime(2099, 3, 10, 9, 0)],
                 datetime(2099, 3, 11, 9, 0), id="full-interval"),
    pytest.param(True, [datetime(2099, 3, 4, 9, 1), datetime(2099, 3, 4, 9, 1, 30)],
                 datetime(2099, 3, 4, 9, 2), id="run-now"),
])
def test_an_interval_schedule_that_has_never_run_keeps_its_next_run_across_two_restarts(
        schedule_socket, set_clock, run_now, restarts, next_run):
    client, config, scheduler = schedule_socket
    set_clock(datetime(2099, 3, 4, 9, 0))
    client.emit("add_schedule", {"instance_id": "abc", "id": "zephyr-weekly", "file": "zephyr_nightly.txt",
                                 "last_run_status": "never_run", "interval_value": 7, "interval_unit": "days",
                                 "run_now": run_now})

    for moment in restarts:
        restart_at(moment, config, scheduler, set_clock)

        assert scheduler.scheduled_jobs["zephyr-weekly"].next_run == next_run

    assert len(config.saves) == 1


@pytest.mark.parametrize("last_run, next_run", [
    pytest.param({"last_run_status": "never_run"}, "2099-03-14T09:00:00", id="never-run"),
    pytest.param({"last_run": "2099-03-04T02:00:00", "last_run_status": "success"}, "2099-03-11T02:00:00",
                 id="has-run"),
])
def test_a_next_run_worked_out_at_start_up_is_saved_and_kept_by_the_next_restart(
        schedule_socket, set_clock, last_run, next_run):
    _, config, scheduler = schedule_socket
    config.saves.append([{"id": "zephyr-weekly", "file": "zephyr_nightly.txt", "interval_value": 7,
                          "interval_unit": "days", "next_run": None, **last_run}])

    for moment in (datetime(2099, 3, 7, 9, 0), datetime(2099, 3, 10, 9, 0)):
        restart_at(moment, config, scheduler, set_clock)

        assert scheduler.scheduled_jobs["zephyr-weekly"].next_run == datetime.fromisoformat(next_run)
        assert [entry["next_run"] for entry in config.saves[-1]] == [next_run]

    assert len(config.saves) == 2


def test_a_run_now_that_fell_due_while_the_app_was_down_runs_at_start_up(schedule_socket, set_clock, monkeypatch):
    client, config, scheduler = schedule_socket
    started = queue.Queue()
    monkeypatch.setattr("artwork_curator.add_file_to_schedule_thread",
                        lambda instance, filename, schedule_id: started.put((filename, schedule_id)))
    set_clock(datetime(2099, 3, 4, 9, 0))
    client.emit("add_schedule", {"instance_id": "abc", "id": "zephyr-weekly", "file": "zephyr_nightly.txt",
                                 "last_run_status": "never_run", "interval_value": 7, "interval_unit": "days",
                                 "run_now": True})

    restart_at(datetime(2099, 3, 4, 9, 5), config, scheduler, set_clock)

    assert started.get(timeout=5) == ("zephyr_nightly.txt", "zephyr-weekly")


@pytest.mark.parametrize("unusable", ["soon", "2099-03-11T09:00:00+00:00"], ids=["not-a-time", "time-zone"])
def test_a_stored_next_run_the_scheduler_cannot_use_is_worked_out_again(schedule_socket, set_clock, unusable):
    _, config, scheduler = schedule_socket
    config.saves.append([{"id": "zephyr-weekly", "file": "zephyr_nightly.txt", "interval_value": 7,
                          "interval_unit": "days", "next_run": unusable, "last_run_status": "never_run"}])

    restart_at(datetime(2099, 3, 7, 9, 0), config, scheduler, set_clock)

    assert scheduler.scheduled_jobs["zephyr-weekly"].next_run == datetime(2099, 3, 14, 9, 0)
    assert [entry["next_run"] for entry in config.saves[-1]] == ["2099-03-14T09:00:00"]


def test_a_next_run_worked_out_at_start_up_is_saved_before_the_scheduler_starts(schedule_socket, set_clock):
    _, config, scheduler = schedule_socket
    config.saves.append([{"id": "zephyr-weekly", "file": "zephyr_nightly.txt", "interval_value": 7,
                          "interval_unit": "days", "next_run": None, "last_run_status": "never_run"}])
    running_at_save = []
    config.save = lambda: running_at_save.append(scheduler.is_running)

    restart_at(datetime(2099, 3, 7, 9, 0), config, scheduler, set_clock)

    assert running_at_save == [False]
    assert scheduler.is_running


def test_a_daily_schedule_with_no_stored_next_run_saves_nothing_at_start_up(schedule_socket, set_clock):
    _, config, scheduler = schedule_socket
    config.saves.append([{"id": "zephyr-daily", "file": "zephyr_nightly.txt", "time": "03:15",
                          "last_run_status": "never_run"}])

    restart_at(datetime(2099, 3, 7, 9, 0), config, scheduler, set_clock)

    assert scheduler.scheduled_jobs["zephyr-daily"].next_run == datetime(2099, 3, 8, 3, 15)
    assert len(config.saves) == 1


def test_a_next_run_that_cannot_be_saved_at_start_up_leaves_the_schedule_running(
        schedule_socket, set_clock, monkeypatch):
    _, config, scheduler = schedule_socket
    config.saves.append([{"id": "zephyr-weekly", "file": "zephyr_nightly.txt", "interval_value": 7,
                          "interval_unit": "days", "next_run": None, "last_run_status": "never_run"}])
    logged = []
    monkeypatch.setattr("artwork_curator.update_log", lambda instance, message: logged.append(message))

    def refuse_to_save():
        raise ConfigSaveError("Error saving configuration to 'config.json': disk full")

    config.save = refuse_to_save
    restart_at(datetime(2099, 3, 7, 9, 0), config, scheduler, set_clock)

    assert scheduler.scheduled_jobs["zephyr-weekly"].next_run == datetime(2099, 3, 14, 9, 0)
    assert scheduler.is_running
    assert any("disk full" in message for message in logged)


def test_a_schedule_that_cannot_be_saved_is_not_left_running(schedule_socket):
    client, config, scheduler = schedule_socket

    def refuse_to_save():
        raise OSError("disk full")

    config.save = refuse_to_save

    with pytest.raises(OSError, match="disk full"):
        client.emit("add_schedule", {"instance_id": "abc", "file": "zephyr_nightly.txt", "interval_value": 6,
                                     "interval_unit": "hours", "last_run_status": "never_run"})

    assert replies_to(client, "add_schedule") == []
    assert scheduler.get_jobs_for_file("zephyr_nightly.txt") == []


@pytest.fixture
def stored_schedule(schedule_socket, set_clock, monkeypatch):
    """Start the app at 01:00 on a schedule that is stored and next due at 02:00 on 5 March 2099.

    The scheduler thread stays off, so a test starts what is due with schedule.run_pending. The
    list holds the bulk file and the schedule ID of each run that starts.
    """
    _, config, scheduler = schedule_socket
    monkeypatch.setattr(scheduler, "start", lambda: None)
    started = []
    monkeypatch.setattr("artwork_curator.add_file_to_schedule_thread",
                        lambda instance, filename, schedule_id: started.append((filename, schedule_id)))

    def start_app(timing):
        config.saves.append([{"id": "zephyr-stored", "file": "zephyr_nightly.txt", **timing,
                              "last_run": "2099-03-04T02:00:00", "next_run": "2099-03-05T02:00:00",
                              "last_run_status": "success"}])
        restart_at(datetime(2099, 3, 5, 1, 0), config, scheduler, set_clock)
        return started

    return start_app


def refuse_to_save():
    raise ConfigSaveError("Error saving configuration to 'config.json': disk full")


def listed_schedules(client):
    client.emit("get_schedules", {"instance_id": "abc"})
    return replies_to(client, "get_schedules")[0]["schedules"]


STORED_TIMINGS = [
    pytest.param({"time": "02:00"}, id="daily"),
    pytest.param({"interval_value": 24, "interval_unit": "hours"}, id="interval"),
]


@pytest.mark.parametrize("timing", STORED_TIMINGS)
def test_an_edit_that_cannot_be_saved_leaves_the_old_schedule_running(schedule_socket, stored_schedule, set_clock,
                                                                      timing):
    client, config, _ = schedule_socket
    started = stored_schedule(timing)
    before = listed_schedules(client)
    config.save = refuse_to_save

    with pytest.raises(ConfigSaveError, match="disk full"):
        client.emit("add_schedule", {"instance_id": "abc", "id": "zephyr-stored", "file": "zephyr_nightly.txt",
                                     "time": "04:45", "last_run_status": "success"})

    assert replies_to(client, "add_schedule") == []
    assert listed_schedules(client) == before
    set_clock(datetime(2099, 3, 5, 2, 0))
    schedule.run_pending()
    assert started == [("zephyr_nightly.txt", "zephyr-stored")]
    # A job left over from the edit would be due first, at 04:45
    assert schedule.next_run() == datetime(2099, 3, 6, 2, 0)


def test_a_run_that_falls_due_while_a_failing_edit_saves_still_starts(schedule_socket, stored_schedule, set_clock):
    client, config, _ = schedule_socket
    started = stored_schedule({"time": "02:00"})
    set_clock(datetime(2099, 3, 5, 1, 59, 59))

    def refuse_to_save_after_the_run_fell_due():
        set_clock(datetime(2099, 3, 5, 2, 0, 1))
        refuse_to_save()

    config.save = refuse_to_save_after_the_run_fell_due
    with pytest.raises(ConfigSaveError, match="disk full"):
        client.emit("add_schedule", {"instance_id": "abc", "id": "zephyr-stored", "file": "zephyr_nightly.txt",
                                     "time": "04:45", "last_run_status": "success"})
    schedule.run_pending()

    assert started == [("zephyr_nightly.txt", "zephyr-stored")]


@pytest.mark.parametrize("refused", [
    pytest.param({"id": "zephyr-stored", "file": "zephyr_nightly.txt", "time": "04:45"}, id="edit"),
    pytest.param({"file": "quokka_weekly.txt", "interval_value": 7, "interval_unit": "days"}, id="new"),
])
def test_a_schedule_that_could_not_be_saved_is_not_written_by_the_next_run(schedule_socket, stored_schedule,
                                                                           monkeypatch, refused):
    client, config, _ = schedule_socket
    stored_schedule({"time": "02:00"})

    with monkeypatch.context() as full_disk:
        full_disk.setattr(config, "save", refuse_to_save)
        with pytest.raises(ConfigSaveError, match="disk full"):
            client.emit("add_schedule", {"instance_id": "abc", "last_run_status": "never_run", **refused})
    record_schedule_run("zephyr-stored")

    assert config.saves[-1] == [{"id": "zephyr-stored", "file": "zephyr_nightly.txt", "time": "02:00",
                                 "last_run": "2099-03-05T01:00:00", "next_run": "2099-03-05T02:00:00",
                                 "last_run_status": "success"}]


def test_a_delete_that_cannot_be_saved_leaves_the_schedule_running(schedule_socket, stored_schedule, set_clock,
                                                                   monkeypatch):
    client, config, _ = schedule_socket
    started = stored_schedule({"time": "02:00"})
    before = listed_schedules(client)

    with monkeypatch.context() as full_disk:
        full_disk.setattr(config, "save", refuse_to_save)
        with pytest.raises(ConfigSaveError, match="disk full"):
            client.emit("delete_schedule", {"instance_id": "abc", "id": "zephyr-stored"})

    assert replies_to(client, "delete_schedule") == []
    assert listed_schedules(client) == before
    set_clock(datetime(2099, 3, 5, 2, 0))
    schedule.run_pending()
    assert started == [("zephyr_nightly.txt", "zephyr-stored")]
    record_schedule_run("zephyr-stored")
    assert [(entry["id"], entry["time"]) for entry in config.saves[-1]] == [("zephyr-stored", "02:00")]


def test_a_deleted_schedule_leaves_the_scheduler_and_the_config(schedule_socket, stored_schedule, set_clock):
    client, config, _ = schedule_socket
    started = stored_schedule({"time": "02:00"})

    client.emit("delete_schedule", {"instance_id": "abc", "id": "zephyr-stored"})

    assert [(reply["id"], reply["deleted"]) for reply in replies_to(client, "delete_schedule")] == [
        ("zephyr-stored", True)]
    assert config.saves[-1] == []
    assert listed_schedules(client) == []
    set_clock(datetime(2099, 3, 5, 2, 0))
    schedule.run_pending()
    assert started == []


def test_deleting_a_schedule_the_scheduler_does_not_hold_says_so_and_saves_nothing(schedule_socket, stored_schedule):
    client, config, _ = schedule_socket
    stored_schedule({"time": "02:00"})
    saves_before = len(config.saves)

    client.emit("delete_schedule", {"instance_id": "abc", "id": "quokka-unknown"})

    assert [(reply["id"], reply["deleted"]) for reply in replies_to(client, "delete_schedule")] == [
        ("quokka-unknown", False)]
    assert len(config.saves) == saves_before


def test_a_delete_keeps_a_schedule_only_the_config_file_holds(schedule_socket, stored_schedule):
    client, config, _ = schedule_socket
    stored_schedule({"time": "02:00"})
    on_disk = [*config.schedules, {"id": "quokka-weekly", "file": "quokka_weekly.txt", "time": "04:45"}]

    def reread_the_file():
        config.schedules = copy.deepcopy(on_disk)

    config.load = reread_the_file

    client.emit("delete_schedule", {"instance_id": "abc", "id": "zephyr-stored"})

    assert [entry["id"] for entry in config.saves[-1]] == ["quokka-weekly"]


@pytest.fixture
def stored_bulk_file(monkeypatch, tmp_path):
    """Put the bulk file the stored schedule runs on disk."""
    service = BulkFileService(str(tmp_path))
    monkeypatch.setattr(app_globals, "bulk_file_service", service)
    service.write_file("# zephyr", "zephyr_nightly.txt")


def test_a_bulk_file_delete_that_cannot_be_saved_keeps_the_schedule_config_json_holds(
        schedule_socket, stored_schedule, stored_bulk_file, monkeypatch):
    client, config, _ = schedule_socket
    stored_schedule({"time": "02:00"})
    before = listed_schedules(client)

    with monkeypatch.context() as full_disk:
        full_disk.setattr(config, "save", refuse_to_save)
        with pytest.raises(ConfigSaveError, match="disk full"):
            client.emit("delete_bulk_file", {"instance_id": "abc", "filename": "zephyr_nightly.txt"})

    assert listed_schedules(client) == before
    assert [entry["id"] for entry in config.schedules] == ["zephyr-stored"]
    client.emit("delete_schedule", {"instance_id": "abc", "id": "zephyr-stored"})
    assert config.saves[-1] == []


def test_a_bulk_file_delete_takes_only_its_own_schedules(schedule_socket, stored_schedule, stored_bulk_file):
    client, config, _ = schedule_socket
    stored_schedule({"time": "02:00"})
    client.emit("add_schedule", {"instance_id": "abc", "id": "quokka-weekly", "file": "quokka_weekly.txt",
                                 "time": "04:45", "last_run_status": "never_run"})

    client.emit("delete_bulk_file", {"instance_id": "abc", "filename": "zephyr_nightly.txt"})

    assert [entry["id"] for entry in listed_schedules(client)] == ["quokka-weekly"]
    assert [entry["id"] for entry in config.saves[-1]] == ["quokka-weekly"]


def test_deleting_a_bulk_file_with_no_schedule_saves_nothing(schedule_socket, stored_bulk_file):
    client, config, _ = schedule_socket

    client.emit("delete_bulk_file", {"instance_id": "abc", "filename": "zephyr_nightly.txt"})

    assert [reply["deleted"] for reply in replies_to(client, "delete_bulk_file")] == [True]
    assert config.saves == []


def test_an_edit_that_cannot_read_the_config_file_says_so_and_keeps_the_old_job(schedule_socket):
    client, config, scheduler = schedule_socket
    client.emit("add_schedule", {"instance_id": "abc", "id": "zephyr-daily", "file": "zephyr_nightly.txt",
                                 "time": "02:00", "last_run_status": "never_run"})
    client.get_received()

    def refuse_to_load():
        raise ConfigLoadError("config.json is not valid JSON")

    config.load = refuse_to_load

    with pytest.raises(ConfigLoadError, match="not valid JSON"):
        client.emit("add_schedule", {"instance_id": "abc", "id": "zephyr-daily", "file": "zephyr_nightly.txt",
                                     "time": "03:15", "last_run_status": "never_run"})

    logged = [entry["message"] for entry in replies_to(client, "log_update")]
    assert any("Failed to add scheduled task 'zephyr_nightly.txt'" in message for message in logged)
    assert scheduler.schedule_meta["zephyr-daily"]["time"] == "02:00"


def test_a_daily_edit_saves_the_next_run_it_answers_with(schedule_socket):
    client, config, _ = schedule_socket

    client.emit("add_schedule", {"instance_id": "abc", "id": "zephyr-daily", "file": "zephyr_nightly.txt",
                                 "time": "03:15", "last_run": "2099-03-04T02:00:00", "last_run_status": "success"})

    shown = replies_to(client, "add_schedule")[0]["next_run"]
    assert datetime.fromisoformat(shown).strftime("%H:%M") == "03:15"
    assert [entry["next_run"] for entry in config.saves[-1]] == [shown]


def test_a_save_keeps_a_schedule_only_the_config_file_holds(schedule_socket):
    client, config, _ = schedule_socket
    on_disk = {"id": "quokka-weekly", "file": "quokka_weekly.txt", "time": "04:45", "last_run_status": "never_run"}

    def reread_the_file():
        config.schedules = [dict(on_disk)]

    config.load = reread_the_file

    client.emit("add_schedule", {"instance_id": "abc", "id": "zephyr-daily", "file": "zephyr_nightly.txt",
                                 "time": "03:15", "last_run_status": "never_run"})

    assert [entry["id"] for entry in config.saves[-1]] == ["quokka-weekly", "zephyr-daily"]


def page_entry_from(reply):
    """The entry the page's add_schedule reply handler puts in its schedule list for this reply.

    There is no JavaScript test runner here, so this reads the entry's fields out of the shipped
    script. It takes only fields copied straight from the reply, and fails on any other.
    """
    entry = re.search(r'socket\.once\("add_schedule", \(data\) => \{.*?schedules\.push\(\{(.*?)\}\);',
                      SCRIPT.read_text(encoding="utf-8"), re.DOTALL)
    assert entry is not None
    fields = [field.strip() for field in entry.group(1).split(",") if field.strip()]
    copied = [re.fullmatch(r"(\w+): data\.(\w+)", field) for field in fields]
    assert all(copied), fields
    return {match[1]: reply[match[2]] for match in copied}


@pytest.mark.parametrize("first_edit, second_edit", [
    pytest.param({"interval_value": 6, "interval_unit": "hours"},
                 {"interval_value": 8, "interval_unit": "hours"}, id="interval"),
    pytest.param({"time": "02:00"}, {"time": "03:15"}, id="daily"),
])
def test_a_second_edit_from_the_page_keeps_the_stored_last_run(schedule_socket, first_edit, second_edit):
    client, config, _ = schedule_socket
    client.emit("add_schedule", {"instance_id": "abc", "id": "sched-1", "file": "zephyr_nightly.txt",
                                 "last_run": "2099-03-04T02:00:00", "last_run_status": "success", **first_edit})
    entry = page_entry_from(replies_to(client, "add_schedule")[0])

    # editSchedule takes these three fields from the entry, and an undefined one is left out.
    kept = {key: entry[key] for key in ("id", "last_run", "last_run_status") if key in entry}
    client.emit("add_schedule", {"instance_id": "abc", "file": "zephyr_nightly.txt", **kept, **second_edit})

    assert len(config.schedules) == 1
    stored = config.schedules[0]
    assert {key: stored[key] for key in second_edit} == second_edit
    assert stored.get("last_run") == "2099-03-04T02:00:00"
    assert stored["last_run_status"] == "success"


@pytest.mark.parametrize("added", [
    pytest.param({"last_run_status": "never_run", "run_now": True}, id="new-with-run-now"),
    pytest.param({"id": "sched-1", "last_run": "2099-03-03T02:00:00", "last_run_status": "success"},
                 id="has-run-before"),
])
def test_an_edit_from_a_page_that_missed_a_run_keeps_that_run(schedule_socket, set_clock, monkeypatch, tmp_path,
                                                              added):
    client, config, scheduler = schedule_socket
    # The test records the run itself, and a live scheduler thread would start a second one at 08:02
    monkeypatch.setattr(scheduler, "start", lambda: None)
    set_clock(datetime(2099, 3, 4, 8, 0))
    client.emit("add_schedule", {"instance_id": "abc", "file": "zephyr_nightly.txt",
                                 "interval_value": 6, "interval_unit": "hours", **added})
    page_entry = page_entry_from(replies_to(client, "add_schedule")[0])

    set_clock(datetime(2099, 3, 4, 8, 2))
    record_schedule_run(page_entry["id"])
    RunHistory(path=str(tmp_path / "run_history.json")).add_run(
        run_type="bulk", label="zephyr_nightly.txt", started_at="2099-03-04T08:02:00+00:00",
        ended_at="2099-03-04T08:05:00+00:00", trigger="scheduled", outcome="partial", job_id=page_entry["id"])
    client.get_received()

    set_clock(datetime(2099, 3, 4, 9, 0))
    client.emit("add_schedule", {"instance_id": "abc", "file": "zephyr_nightly.txt",
                                 "id": page_entry["id"], "last_run": page_entry["last_run"],
                                 "last_run_status": page_entry["last_run_status"],
                                 "interval_value": 8, "interval_unit": "hours", "run_now": False})
    reply = replies_to(client, "add_schedule")[0]
    client.emit("get_schedules", {"instance_id": "abc"})
    listed = replies_to(client, "get_schedules")[0]["schedules"]

    expected = {"id": page_entry["id"], "interval_value": 8, "last_run": "2099-03-04T08:02:00",
                "last_run_status": "partial", "next_run": "2099-03-04T17:00:00"}
    held = {"config.json": config.saves[-1], "scheduler": listed, "reply": [reply]}
    assert {place: [{key: entry.get(key) for key in expected} for entry in entries]
            for place, entries in held.items()} == {place: [expected] for place in held}


def test_an_edit_keeps_the_last_run_only_the_config_file_holds(schedule_socket):
    client, config, _ = schedule_socket
    client.emit("add_schedule", {"instance_id": "abc", "id": "zephyr-daily", "file": "zephyr_nightly.txt",
                                 "time": "02:00", "last_run": "2099-03-03T02:00:00", "last_run_status": "success"})
    client.get_received()
    on_disk = {**config.schedules[0], "last_run": "2099-03-04T02:00:00", "last_run_status": "partial"}

    def reread_the_file():
        config.schedules = [dict(on_disk)]

    config.load = reread_the_file

    client.emit("add_schedule", {"instance_id": "abc", "id": "zephyr-daily", "file": "zephyr_nightly.txt",
                                 "time": "03:15", "last_run": "2099-03-03T02:00:00", "last_run_status": "success"})

    for entry in (config.saves[-1][0], replies_to(client, "add_schedule")[0]):
        assert (entry["time"], entry["last_run"], entry["last_run_status"]) == (
            "03:15", "2099-03-04T02:00:00", "partial")


def test_an_edit_of_a_stored_schedule_with_no_status_answers_never_run(schedule_socket):
    client, config, _ = schedule_socket
    config.schedules = [{"id": "zephyr-daily", "file": "zephyr_nightly.txt", "time": "02:00"}]

    client.emit("add_schedule", {"instance_id": "abc", "id": "zephyr-daily", "file": "zephyr_nightly.txt",
                                 "time": "03:15", "last_run": "", "last_run_status": "never_run"})

    assert replies_to(client, "add_schedule")[0]["last_run_status"] == "never_run"
    assert config.saves[-1][0]["last_run_status"] == "never_run"


def test_an_edit_keeps_the_last_run_of_its_own_schedule_when_the_file_has_two(schedule_socket):
    client, config, _ = schedule_socket
    early = {"id": "zephyr-early", "file": "zephyr_nightly.txt", "time": "02:00",
             "last_run": "2099-03-04T02:00:00", "last_run_status": "success"}
    late = {"id": "zephyr-late", "file": "zephyr_nightly.txt", "time": "14:00",
            "last_run": "2099-03-03T14:00:00", "last_run_status": "partial"}
    config.schedules = [dict(early), dict(late)]

    client.emit("add_schedule", {"instance_id": "abc", "id": "zephyr-late", "file": "zephyr_nightly.txt",
                                 "time": "15:30", "last_run": "", "last_run_status": "never_run"})

    kept = [(entry["id"], entry["last_run"], entry["last_run_status"]) for entry in config.saves[-1]]
    assert kept == [("zephyr-early", "2099-03-04T02:00:00", "success"),
                    ("zephyr-late", "2099-03-03T14:00:00", "partial")]


def test_an_edit_during_the_first_run_counts_the_next_run_from_its_start(schedule_socket, set_clock):
    client, config, _ = schedule_socket
    # record_schedule_run stamps last_run at the start, and the status changes only when the run ends
    config.schedules = [{"id": "zephyr-hourly", "file": "zephyr_nightly.txt", "interval_value": 6,
                         "interval_unit": "hours", "last_run": "2099-03-04T08:02:00", "last_run_status": "never_run"}]
    set_clock(datetime(2099, 3, 4, 8, 30))

    client.emit("add_schedule", {"instance_id": "abc", "id": "zephyr-hourly", "file": "zephyr_nightly.txt",
                                 "interval_value": 8, "interval_unit": "hours", "run_now": False,
                                 "last_run": None, "last_run_status": "never_run"})

    for entry in (config.saves[-1][0], replies_to(client, "add_schedule")[0]):
        assert (entry["last_run"], entry["next_run"]) == ("2099-03-04T08:02:00", "2099-03-04T16:02:00")


@pytest.fixture
def caught_up_runs(schedule_socket, set_clock, monkeypatch, tmp_path):
    """Start the app at 08:00 with the 02:00 run of zephyr_nightly.txt missed, and wait for its catch-up run.

    Only the scrape is replaced. It starts a minute after the catch-up does, and records the run as
    the real one does. The queue holds the schedule ID of each later run.
    """
    _, config, scheduler = schedule_socket
    config.catch_up_window_minutes = 24 * 60
    config.saves.append([
        {"id": "zephyr-early", "file": "zephyr_nightly.txt", "time": "02:00", "last_run": "2099-03-03T02:00:00",
         "next_run": "2099-03-04T02:00:00", "last_run_status": "success"},
        {"id": "zephyr-late", "file": "zephyr_nightly.txt", "time": "23:00", "last_run": "2099-03-03T23:00:00",
         "next_run": "2099-03-04T23:00:00", "last_run_status": "success"},
    ])
    bulk_file = tmp_path / "zephyr_nightly.txt"
    bulk_file.write_text("https://theposterdb.com/set/1", encoding="utf-8")
    runs = queue.Queue()

    def scrape(instance, content, filename, schedule_id):
        set_clock(datetime(2099, 3, 4, 8, 1))
        record_schedule_run(schedule_id)
        runs.put(schedule_id)

    monkeypatch.setattr("artwork_curator.run_bulk_import_scrape_in_thread", scrape)
    monkeypatch.setattr("artwork_curator.find_bulk_file", lambda filename: str(bulk_file))
    monkeypatch.setattr("artwork_curator.log_to_file", lambda filename: None)
    monkeypatch.setattr("artwork_curator.send_notification", lambda *args, **kwargs: None)

    restart_at(datetime(2099, 3, 4, 8, 0), config, scheduler, set_clock)
    catch_up_missed_schedules(Instance(mode="cli"))
    assert runs.get(timeout=5) == "zephyr-early"
    return runs


def test_the_schedule_box_shows_the_start_of_a_catch_up_run_as_the_last_run(schedule_socket, caught_up_runs):
    client, _, _ = schedule_socket

    client.emit("get_schedules", {"instance_id": "abc"})

    listed = replies_to(client, "get_schedules")[0]["schedules"]
    assert {entry["id"]: entry["last_run"] for entry in listed} == {
        "zephyr-early": "2099-03-04T08:01:00", "zephyr-late": "2099-03-03T23:00:00"}


def test_an_edit_after_a_catch_up_run_does_not_make_the_file_run_again(schedule_socket, set_clock, caught_up_runs):
    client, config, scheduler = schedule_socket
    client.emit("get_schedules", {"instance_id": "abc"})
    shown = next(entry for entry in replies_to(client, "get_schedules")[0]["schedules"]
                 if entry["id"] == "zephyr-early")

    client.emit("add_schedule", {"instance_id": "abc", "id": "zephyr-early", "file": "zephyr_nightly.txt",
                                 "time": "03:15", "last_run": shown["last_run"],
                                 "last_run_status": shown["last_run_status"], "run_now": False})
    restart_at(datetime(2099, 3, 4, 9, 0), config, scheduler, set_clock)
    catch_up_missed_schedules(Instance(mode="cli"))

    assert [entry["last_run"] for entry in config.schedules] == ["2099-03-04T08:01:00", "2099-03-03T23:00:00"]
    with pytest.raises(queue.Empty):
        caught_up_runs.get(timeout=1)


def test_a_next_run_with_a_time_zone_does_not_reach_the_scheduler(schedule_socket, set_clock):
    """The scheduler compares it with a clock that has no time zone, and its thread dies on the error."""
    client, config, _ = schedule_socket
    set_clock(datetime(2099, 3, 5, 1, 0))

    client.emit("add_schedule", {"instance_id": "abc", "file": "quokka_weekly.txt", "interval_value": 7,
                                 "interval_unit": "days", "last_run_status": "success",
                                 "next_run": "2099-03-06T00:00:00+00:00"})
    schedule.run_pending()

    assert config.saves[-1][-1]["next_run"] == "2099-03-12T01:00:00"
