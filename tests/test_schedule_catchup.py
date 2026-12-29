"""
Tests for the scheduled-run catch-up wiring in artwork_curator.py.

services/test_scheduler_service.py covers the pure missed-run calculation and the
overlap-guard primitives in isolation. This file covers how artwork_curator.py wires
those primitives together: recording a run, skipping a run that would collide with one
already in flight, and choosing whether a missed run is caught up or just logged.
"""

from datetime import datetime as real_datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, call, patch
import json
import runpy
import sys
import threading
import uuid
import schedule

import pytest
import requests

import core.globals as globals
from artwork_curator import (
    add_file_to_schedule_thread,
    catch_up_missed_schedule,
    catch_up_missed_schedules,
    record_schedule_run,
    setup_scheduler_on_first_load,
)
from models.bulk_schedule import BulkSchedule
from models.instance import Instance
from services.scheduler_service import SchedulerService
from services.update_service import UpdateService
from services.utility_service import UtilityService

REPO_ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.unit


class FakeConfig:
    """Stands in for core.config.Config: only the attributes this wiring touches."""

    def __init__(self, schedules=None, catch_up_window_minutes=0):
        self.schedules = schedules if schedules is not None else []
        self.catch_up_window_minutes = catch_up_window_minutes
        self.save = MagicMock()


@pytest.fixture
def scheduler():
    previous_config = globals.config
    previous_scheduler = globals.scheduler_service
    globals.scheduler_service = SchedulerService()
    yield globals.scheduler_service
    globals.config = previous_config
    globals.scheduler_service = previous_scheduler


def test_record_schedule_run_stamps_last_run_and_saves(scheduler):
    schedule_id = str(uuid.uuid4())
    config = FakeConfig(schedules=[{"id": schedule_id, "file": "bulk_import.txt", "time": "02:00"}])
    globals.config = config

    record_schedule_run(schedule_id=schedule_id)

    assert "last_run" in config.schedules[0]
    assert config.schedules[0]["last_run"]  # non-empty ISO timestamp
    config.save.assert_called_once()


def test_record_schedule_run_moves_next_run_when_the_scheduler_has_no_job(scheduler):
    # An empty SchedulerService has no job for this ID, so the stamp has to work
    # the next run out from the schedule itself.
    schedule_id = str(uuid.uuid4())
    config = FakeConfig(schedules=[{
        "id": schedule_id,
        "file": "bulk_import.txt",
        "interval_value": 2,
        "interval_unit": "hours",
        "next_run": "2099-01-01T02:00:00",
    }])
    globals.config = config

    with patch("artwork_curator.datetime") as mock_now, \
         patch("models.bulk_schedule.datetime") as mock_schedule_now:
        for mock_datetime in (mock_now, mock_schedule_now):
            mock_datetime.now.return_value = real_datetime(2099, 3, 14, 10, 0)
            mock_datetime.fromisoformat = real_datetime.fromisoformat
        record_schedule_run(schedule_id=schedule_id)

    assert config.schedules[0] == {
        "id": schedule_id,
        "file": "bulk_import.txt",
        "interval_value": 2,
        "interval_unit": "hours",
        "last_run": "2099-03-14T10:00:00",
        "next_run": "2099-03-14T12:00:00",
    }
    config.save.assert_called_once()


def test_record_schedule_run_is_a_no_op_for_an_unknown_id(scheduler):
    schedule_id = str(uuid.uuid4())
    config = FakeConfig(schedules=[{"id": schedule_id, "file": "bulk_import.txt", "time": "02:00"}])
    globals.config = config

    some_other_id = str(uuid.uuid4())
    record_schedule_run(schedule_id=some_other_id)

    assert "last_run" not in config.schedules[0]
    config.save.assert_called_once()


def test_add_file_to_schedule_thread_starts_the_run_and_marks_it_running(scheduler):
    schedule_id = str(uuid.uuid4())
    globals.config = FakeConfig(schedules=[{"id": schedule_id, "file": "bulk_import.txt", "time": "02:00"}])
    instance = Instance(mode="cli")

    with patch("artwork_curator.threading.Thread") as mock_thread:
        add_file_to_schedule_thread(instance, "bulk_import.txt", schedule_id)

    mock_thread.assert_called_once()
    assert scheduler.try_start("bulk_import.txt") is False  # still marked running
    scheduler.finish("bulk_import.txt")


def test_add_file_to_schedule_thread_skips_when_a_run_is_already_in_progress(scheduler):
    schedule_id = str(uuid.uuid4())
    globals.config = FakeConfig(schedules=[{"id": schedule_id, "file": "bulk_import.txt", "time": "02:00"}])
    instance = Instance(mode="cli")
    scheduler.try_start("bulk_import.txt")  # simulate a run already in flight

    with patch("artwork_curator.threading.Thread") as mock_thread:
        add_file_to_schedule_thread(instance, "bulk_import.txt", schedule_id)

    mock_thread.assert_not_called()
    assert globals.config.schedules[0].get("last_run") is None  # no run was recorded


def test_add_file_to_schedule_thread_is_a_no_op_without_an_instance(scheduler):
    schedule_id = str(uuid.uuid4())
    globals.config = FakeConfig(schedules=[{"id": schedule_id, "file": "bulk_import.txt", "time": "02:00"}])

    with patch("artwork_curator.threading.Thread") as mock_thread:
        add_file_to_schedule_thread(None, "bulk_import.txt", schedule_id)

    mock_thread.assert_not_called()


def test_catch_up_missed_schedule_triggers_a_run_inside_the_window(scheduler):
    schedule_id = str(uuid.uuid4())
    globals.config = FakeConfig(catch_up_window_minutes=1440)
    instance = Instance(mode="cli")
    last_run_yesterday = "2026-08-08T02:00:00"

    sched = BulkSchedule(
        id=schedule_id,
        file="bulk_import.txt",
        time="02:00",
        last_run=last_run_yesterday
    )

    with patch("services.scheduler_service.datetime") as mock_datetime, \
         patch("artwork_curator.add_file_to_schedule_thread") as mock_add:
        mock_datetime.now.return_value = real_datetime(2026, 8, 9, 3, 0)
        mock_datetime.fromisoformat = real_datetime.fromisoformat
        catch_up_missed_schedule(instance, sched)

    mock_add.assert_called_once_with(instance, "bulk_import.txt", schedule_id)


def test_catch_up_missed_schedule_only_logs_when_outside_the_window(scheduler):
    schedule_id = str(uuid.uuid4())
    globals.config = FakeConfig(catch_up_window_minutes=30)
    instance = Instance(mode="cli")
    last_run_yesterday = "2026-08-08T02:00:00"

    sched = BulkSchedule(
        id=schedule_id,
        file="bulk_import.txt",
        time="02:00",
        last_run=last_run_yesterday
    )

    with patch("services.scheduler_service.datetime") as mock_datetime, \
         patch("artwork_curator.add_file_to_schedule_thread") as mock_add, \
         patch("artwork_curator.update_log") as mock_log:
        mock_datetime.now.return_value = real_datetime(2026, 8, 9, 7, 30)
        mock_datetime.fromisoformat = real_datetime.fromisoformat
        catch_up_missed_schedule(instance, sched)

    mock_add.assert_not_called()
    assert mock_log.call_count == 1
    logged_message = mock_log.call_args[0][1]
    assert "missed" in logged_message.lower()
    assert "02:00" in logged_message


def test_catch_up_missed_schedule_does_nothing_for_a_never_run_schedule(scheduler):
    schedule_id = str(uuid.uuid4())
    globals.config = FakeConfig(catch_up_window_minutes=1440)
    instance = Instance(mode="cli")

    sched = BulkSchedule(
        id=schedule_id,
        file="bulk_import.txt",
        time="02:00",
        last_run=None
    )

    with patch("artwork_curator.add_file_to_schedule_thread") as mock_add, \
         patch("artwork_curator.update_log") as mock_log:
        catch_up_missed_schedule(instance, sched)

    mock_add.assert_not_called()
    mock_log.assert_not_called()


def test_catch_up_missed_interval_schedule_triggers_a_run_inside_the_window(scheduler):
    schedule_id = str(uuid.uuid4())
    globals.config = FakeConfig(catch_up_window_minutes=120)  # 2-hour window
    instance = Instance(mode="cli")
    last_run_6h_ago = "2026-08-09T02:00:00"

    sched = BulkSchedule(
        id=schedule_id,
        file="bulk_import.txt",
        interval_value=6,
        interval_unit="hours",
        last_run=last_run_6h_ago
    )

    with patch("services.scheduler_service.datetime") as mock_datetime, \
         patch("artwork_curator.add_file_to_schedule_thread") as mock_add:
        # Current time is 08:30 (missed by 30 mins, well within 120-min window)
        mock_datetime.now.return_value = real_datetime(2026, 8, 9, 8, 30)
        mock_datetime.fromisoformat = real_datetime.fromisoformat
        catch_up_missed_schedule(instance, sched)

    mock_add.assert_called_once_with(instance, "bulk_import.txt", schedule_id)


def test_catch_up_missed_interval_schedule_only_logs_when_outside_the_window(scheduler):
    schedule_id = str(uuid.uuid4())
    globals.config = FakeConfig(catch_up_window_minutes=30)  # 30-min window
    instance = Instance(mode="cli")
    last_run = "2026-08-09T02:00:00"

    sched = BulkSchedule(
        id=schedule_id,
        file="bulk_import.txt",
        interval_value=6,
        interval_unit="hours",
        last_run=last_run
    )

    with patch("services.scheduler_service.datetime") as mock_datetime, \
         patch("artwork_curator.add_file_to_schedule_thread") as mock_add, \
         patch("artwork_curator.update_log") as mock_log:
        # Current time is 09:30 (missed by 1.5 hours, outside 30-min window)
        mock_datetime.now.return_value = real_datetime(2026, 8, 9, 9, 30)
        mock_datetime.fromisoformat = real_datetime.fromisoformat
        catch_up_missed_schedule(instance, sched)

    mock_add.assert_not_called()
    assert mock_log.call_count == 1
    logged_message = mock_log.call_args[0][1]
    assert "missed" in logged_message.lower()


def test_catch_up_missed_interval_schedule_does_nothing_for_never_run_schedule(scheduler):
    schedule_id = str(uuid.uuid4())
    globals.config = FakeConfig(catch_up_window_minutes=120)
    instance = Instance(mode="cli")

    sched = BulkSchedule(
        id=schedule_id,
        file="bulk_import.txt",
        interval_value=6,
        interval_unit="hours",
        last_run=None
    )

    with patch("artwork_curator.add_file_to_schedule_thread") as mock_add, \
         patch("artwork_curator.update_log") as mock_log:
        catch_up_missed_schedule(instance, sched)

    mock_add.assert_not_called()
    mock_log.assert_not_called()


def test_setup_scheduler_aligns_next_run_on_startup(scheduler):
    """Verifies that starting up aligns job.next_run to the computed next run target 
    for never run before tasks instead of naively resetting to now + interval.
    Tasks that were previously run should have a computed next_run attribute and it should
    be respected.
    """
    schedule_interval_id = str(uuid.uuid4())
    schedule_daily_id = str(uuid.uuid4())
    schedule_never_run_interval_id = str(uuid.uuid4())
    schedule_never_run_daily_id = str(uuid.uuid4())

    globals.config = FakeConfig(schedules=[
        {
            "id": schedule_interval_id,
            "file": "interval_task.txt",
            "interval_value": 6,
            "interval_unit": "hours",
            "last_run": "2026-08-09T02:00:00",
            "next_run": "2026-08-09T08:00:00",
            "last_run_status": "success"
        },
        {
            "id": schedule_daily_id,
            "file": "daily_task.txt",
            "time": "02:00",
            "last_run": "2026-08-09T02:00:00",
            "next_run": "2026-08-10T02:00:00",
            "last_run_status": "stopped"
        },
        {
            "id": schedule_never_run_interval_id,
            "file": "never_run_interval_task.txt",
            "interval_value": 2,
            "interval_unit": "hours",
            "last_run_status": "never_run"
        },
        {
            "id": schedule_never_run_daily_id,
            "file": "never_run_daily_task.txt",
            "time": "05:30",
            "last_run_status": "never_run"
        }
    ])
    instance = Instance(mode="cli")

    fake_now = real_datetime(2026, 8, 9, 5, 0)

    class MockDateTime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return fake_now

    with patch.object(schedule.datetime, "datetime", MockDateTime), \
         patch("artwork_curator.datetime", MockDateTime), \
         patch("services.scheduler_service.datetime", MockDateTime), \
         patch("models.bulk_schedule.datetime", MockDateTime), \
         patch("artwork_curator.update_log"), \
         patch("artwork_curator.debug_me"):

        try:
            setup_scheduler_on_first_load(instance)

            # 1. Interval task: last_run 02:00 + 6h -> expected 08:00 on 2026-08-09
            interval_job = scheduler.scheduled_jobs[schedule_interval_id]
            assert interval_job.next_run == real_datetime(2026, 8, 9, 8, 0, 0)

            # 2. Daily task: time 02:00 (already passed at 05:00) -> expected 02:00 on 2026-08-10
            daily_job = scheduler.scheduled_jobs[schedule_daily_id]
            assert daily_job.next_run == real_datetime(2026, 8, 10, 2, 0, 0)

            # 3. Never run before interval task: time should be now (05:00) plus interval (2h) -> expected 07:00 on 2026-08-09
            never_run_interval_job = scheduler.scheduled_jobs[schedule_never_run_interval_id]
            assert never_run_interval_job.next_run == real_datetime(2026, 8, 9, 7, 0, 0)

            # 4. Never run before daily task: expected 05:30 on 2026-08-09
            never_run_daily_job = scheduler.scheduled_jobs[schedule_never_run_daily_id]
            assert never_run_daily_job.next_run == real_datetime(2026, 8, 9, 5, 30, 0)

        finally:
            scheduler.stop()
            scheduler.clear_all_schedules()

def test_setup_scheduler_skips_an_invalid_persisted_schedule(scheduler):
    """One malformed entry in config.json must not stop the app starting or
    block the valid schedules from registering."""
    globals.config = FakeConfig(schedules=[
        {"id": "bad", "file": "a.txt"},
        {"id": "good", "file": "b.txt", "time": "02:00"},
    ])
    instance = Instance(mode="cli")

    try:
        with patch("artwork_curator.update_log"), patch("artwork_curator.debug_me"):
            setup_scheduler_on_first_load(instance)

        assert scheduler.get_jobs_for_file("b.txt") == ["good"]
        assert scheduler.get_jobs_for_file("a.txt") == []
    finally:
        scheduler.stop()
        scheduler.clear_all_schedules()

@pytest.mark.parametrize("bad_entry", [
    pytest.param({"time": "<img src=x>", "last_run_status": "never_run"}, id="bad-time-never-run"),
    pytest.param({"time": "<img src=x>", "last_run_status": "success",
                  "last_run": "2099-03-04T02:00:00"}, id="bad-time-has-run"),
    pytest.param({"interval_value": "abc", "interval_unit": "hours", "last_run_status": "success",
                  "last_run": "2099-03-04T02:00:00"}, id="string-interval"),
    pytest.param({"time": 5, "last_run_status": "never_run"}, id="time-not-text"),
    pytest.param({"interval_value": 5_000_000, "interval_unit": "days", "last_run_status": "never_run"},
                 id="interval-past-the-calendar"),
    pytest.param({"interval_value": -2, "interval_unit": "hours", "last_run_status": "never_run",
                  "last_run": "2099-03-04T02:00:00"}, id="negative-interval"),
    pytest.param({"time": "02:00", "last_run": "9999-12-31T12:00:00", "last_run_status": "never_run"},
                 id="daily-last-run-at-the-calendar-end"),
])
def test_setup_scheduler_skips_a_stored_schedule_the_scheduler_rejects(scheduler, bad_entry):
    """A stored schedule with a malformed time or interval is skipped at startup,
    and the valid schedule after it still registers."""
    globals.config = FakeConfig(schedules=[
        {"id": "bad", "file": "a.txt", **bad_entry},
        {"id": "good", "file": "b.txt", "time": "02:00"},
    ])
    instance = Instance(mode="cli")

    try:
        with patch("artwork_curator.update_log") as mock_log, patch("artwork_curator.debug_me"):
            setup_scheduler_on_first_load(instance)

        assert scheduler.get_jobs_for_file("b.txt") == ["good"]
        assert scheduler.get_jobs_for_file("a.txt") == []
        assert any("a.txt" in str(call) for call in mock_log.call_args_list)
    finally:
        scheduler.stop()
        scheduler.clear_all_schedules()


@pytest.mark.parametrize("bad_entry", [
    pytest.param({"time": "02:00", "last_run": "2099-03-04T02:00:00+00:00"}, id="last-run-with-time-zone"),
    pytest.param({"interval_value": 6, "interval_unit": "hours", "last_run": "9999-12-31T22:00:00"},
                 id="last-run-at-the-calendar-end"),
])
def test_catch_up_skips_a_stored_schedule_the_scheduler_cannot_take(scheduler, bad_entry):
    """A stored schedule whose last run the catch-up sums cannot use is skipped, and the
    missed schedule after it is still caught up."""
    two_days_ago = (real_datetime.now() - timedelta(days=2)).isoformat()
    globals.config = FakeConfig(catch_up_window_minutes=3 * 24 * 60, schedules=[
        {"id": "bad", "file": "a.txt", "last_run_status": "success", **bad_entry},
        {"id": "good", "file": "b.txt", "time": "02:00", "last_run": two_days_ago, "last_run_status": "success"},
    ])
    instance = Instance(mode="cli")

    with patch("artwork_curator.add_file_to_schedule_thread") as mock_run, \
         patch("artwork_curator.update_log"), patch("artwork_curator.debug_me"):
        catch_up_missed_schedules(instance)

    assert mock_run.call_args_list == [call(instance, "b.txt", "good")]


@pytest.fixture
def start_the_web_app(tmp_path, monkeypatch):
    """Start the real script in web mode on a config of its own while Plex times out. Any run it
    starts is finished by the time this returns."""
    # The script fills core.globals as it starts, so each value goes back afterwards
    for name, value in list(vars(globals).items()):
        if not name.startswith("__"):
            monkeypatch.setattr(globals, name, value)
    monkeypatch.delenv("WERKZEUG_RUN_MAIN", raising=False)
    monkeypatch.setattr(UtilityService, "get_exe_dir", staticmethod(lambda: str(tmp_path)))
    monkeypatch.setattr(UpdateService, "start_periodic_check", lambda self, on_update_available: True)
    monkeypatch.setattr("core.constants.SCHEDULER_CHECK_INTERVAL", 0.01)
    monkeypatch.setattr("plex.plex_connector.PlexServer", MagicMock(side_effect=requests.exceptions.ConnectTimeout("timed out")))
    monkeypatch.chdir(tmp_path)
    threads_before = set(threading.enumerate())

    def wait_for_the_runs(*args, **kwargs):
        globals.scheduler_service.stop()
        # Daemon threads too: a run the scheduler starts inherits that from the scheduler's own thread
        for thread in set(threading.enumerate()) - threads_before:
            thread.join(timeout=30)
            assert not thread.is_alive(), f"{thread.name} did not finish"

    monkeypatch.setattr("web_routes.start_web_server", wait_for_the_runs)

    def start(schedule_entry, *arguments):
        (tmp_path / "config").mkdir()
        (tmp_path / "config" / "config.json").write_text(json.dumps({
            "base_url": "http://plex.example:32400", "token": "invented",
            "tv_library": ["TV Shows"], "movie_library": ["Movies"],
            "catch_up_window_minutes": 1440, "schedules": [schedule_entry],
        }), encoding="utf-8")
        (tmp_path / "bulk_imports").mkdir()
        (tmp_path / "bulk_imports" / schedule_entry["file"]).write_text("https://theposterdb.com/set/1\n", encoding="utf-8")
        monkeypatch.setattr(sys, "argv", ["artwork_curator.py", *arguments])
        runpy.run_path(str(REPO_ROOT / "artwork_curator.py"), run_name="__main__")

    yield start
    schedule.clear()


def a_schedule_missed_an_hour_ago():
    # The script reads the real clock, so the times are relative to it
    due = real_datetime.now() - timedelta(hours=1)
    return {
        "id": "nightly-schedule", "file": "nightly.txt", "time": due.strftime("%H:%M"),
        "last_run": (due - timedelta(days=1)).isoformat(), "next_run": due.isoformat(), "last_run_status": "success",
    }


def test_a_missed_schedule_is_caught_up_when_plex_times_out_at_startup(start_the_web_app, tmp_path, capsys):
    missed = a_schedule_missed_an_hour_ago()

    start_the_web_app(missed)

    printed = capsys.readouterr().out
    assert "Could not connect to Plex TV libraries" in printed
    assert "Catching up missed scheduled run for 'nightly.txt'" in printed
    runs = json.loads((tmp_path / "config" / "run_history.json").read_text(encoding="utf-8"))
    assert [(run["label"], run["trigger"], run["outcome"]) for run in runs] == [("nightly.txt", "scheduled", "failed")]
    stored = json.loads((tmp_path / "config" / "config.json").read_text(encoding="utf-8"))["schedules"][0]
    assert (stored["last_run"], stored["next_run"]) == (missed["last_run"], missed["next_run"])


def test_the_debug_reloader_parent_catches_nothing_up(start_the_web_app, tmp_path, capsys):
    """In debug mode the reloader starts the script a second time, and only that child may run schedules."""
    start_the_web_app(a_schedule_missed_an_hour_ago(), "--debug")

    assert "Catching up missed scheduled run" not in capsys.readouterr().out
    assert not (tmp_path / "config" / "run_history.json").exists()


def test_the_debug_reloader_child_catches_a_missed_schedule_up(start_the_web_app, monkeypatch, capsys):
    monkeypatch.setenv("WERKZEUG_RUN_MAIN", "true")

    start_the_web_app(a_schedule_missed_an_hour_ago(), "--debug")

    assert "Catching up missed scheduled run for 'nightly.txt'" in capsys.readouterr().out


def test_an_overdue_interval_schedule_starts_once_when_plex_times_out_at_startup(start_the_web_app, tmp_path, capsys):
    """The scheduler starts it on its own, so the catch-up must not start it as well."""
    due = real_datetime.now() - timedelta(hours=1)

    start_the_web_app({
        "id": "weekly-schedule", "file": "weekly.txt", "interval_value": 7, "interval_unit": "days",
        "last_run": (due - timedelta(days=7)).isoformat(), "next_run": due.isoformat(), "last_run_status": "success",
    })

    runs = json.loads((tmp_path / "config" / "run_history.json").read_text(encoding="utf-8"))
    assert [(run["label"], run["outcome"]) for run in runs] == [("weekly.txt", "failed")]
    assert "Catching up missed scheduled run" not in capsys.readouterr().out


def test_a_daily_schedule_whose_first_run_found_no_library_is_caught_up(scheduler):
    globals.config = FakeConfig(catch_up_window_minutes=1440)
    first_run = {"id": "nightly-schedule", "file": "nightly.txt", "time": "02:00", "last_run": None,
                 "last_run_status": "failed"}

    with patch("services.scheduler_service.datetime") as mock_now:
        mock_now.now.return_value = real_datetime(2099, 3, 14, 3, 0)
        mock_now.fromisoformat = real_datetime.fromisoformat
        missed = scheduler.get_missed_run(BulkSchedule(**first_run, next_run="2099-03-14T02:00:00"), 1440)
        not_due_yet = scheduler.get_missed_run(BulkSchedule(**first_run, next_run="2099-03-15T02:00:00"), 1440)

    assert missed == (real_datetime(2099, 3, 14, 2, 0), True)
    assert not_due_yet == (None, False)


def test_a_job_put_back_is_complete_before_the_scheduler_can_run_it(scheduler, monkeypatch):
    started = []
    scheduler.add_schedule(BulkSchedule(id="nightly-schedule", file="nightly.txt", time="02:00"), started.append)
    job = scheduler.scheduled_jobs["nightly-schedule"]
    meta = scheduler.schedule_meta["nightly-schedule"]
    scheduler.remove_schedule("nightly-schedule")

    class RunsAJobAsItArrives(list):
        def append(self, added):
            super().append(added)
            added.job_func()

    monkeypatch.setattr(schedule, "jobs", RunsAJobAsItArrives())
    scheduler.put_back_schedule("nightly-schedule", job, meta)

    assert started == ["nightly.txt"]
