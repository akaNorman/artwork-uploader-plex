"""
Covers the run history record process_bulk_import_from_ui writes for each outcome it
can reach: a clean run, a run with per-URL errors, a run that never starts because Plex
isn't configured, and a run that dies on an unexpected exception. test_stop_scrape.py
already covers the cancelled ("stopped") branch; this file covers the rest so every
outcome value RunHistory can be given is actually exercised somewhere.
"""

import json
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

import core.globals as globals
from artwork_curator import process_bulk_import_from_ui, run_bulk_import_scrape_in_thread
from core.config import Config
from models.bulk_schedule import BulkSchedule
from models.instance import Instance
from services.run_history import RunHistory
from services.scheduler_service import SchedulerService
from core.enums import RunOutcome
OUTCOME_SUCCESS = RunOutcome.SUCCESS.value
OUTCOME_PARTIAL = RunOutcome.PARTIAL.value
OUTCOME_FAILED = RunOutcome.FAILED.value
OUTCOME_SKIPPED = RunOutcome.SKIPPED.value


@pytest.fixture
def history(tmp_path, monkeypatch):
    real_history = RunHistory(str(tmp_path / "run_history.json"))
    monkeypatch.setattr("artwork_curator.RunHistory", lambda: real_history)
    return real_history


@pytest.fixture(autouse=True)
def reset_globals():
    try:
        yield
    finally:
        globals.cancel_scrape = False
        globals.scrapes_running = 0
        globals.plex = None
        globals.config = None


@pytest.mark.unit
def test_successful_run_is_recorded_with_its_counters(history):
    globals.plex = MagicMock(tv_libraries=MagicMock(), movie_libraries=MagicMock())
    globals.config = MagicMock(apprise_urls=[])

    def fake_scrape(instance, url, options, bulk=None, tally=None):
        tally.assets(1)
        tally.success(1)
        tally.cached(1)

    with (
        patch("artwork_curator.scrape_and_upload", side_effect=fake_scrape),
        patch("artwork_curator.notify_web"),
        patch("artwork_curator.update_log"),
        patch("artwork_curator.update_status"),
        patch("artwork_curator.debug_me"),
    ):
        process_bulk_import_from_ui(Instance(mode="cli"), [MagicMock()], "ok.txt")

    runs = history.get_runs()
    assert len(runs) == 1
    assert runs[0]["outcome"] == OUTCOME_SUCCESS
    assert runs[0]["assets_processed"] == 1
    assert runs[0]["success_count"] == 1
    assert runs[0]["cached_count"] == 1
    assert runs[0]["error_count"] == 0


@pytest.mark.unit
def test_run_with_scraper_errors_is_recorded_as_partial(history):
    from core.exceptions import ScraperException

    globals.plex = MagicMock(tv_libraries=MagicMock(), movie_libraries=MagicMock())
    globals.config = MagicMock(apprise_urls=[])

    with (
        patch("artwork_curator.scrape_and_upload", side_effect=ScraperException("bad url")),
        patch("artwork_curator.notify_web"),
        patch("artwork_curator.update_log"),
        patch("artwork_curator.update_status"),
        patch("artwork_curator.debug_me"),
    ):
        process_bulk_import_from_ui(Instance(mode="cli"), [MagicMock()], "errors.txt")

    runs = history.get_runs()
    assert len(runs) == 1
    assert runs[0]["outcome"] == OUTCOME_PARTIAL
    assert runs[0]["error_count"] == 1


@pytest.mark.unit
def test_plex_not_configured_is_recorded_as_failed_without_scraping(history):
    globals.plex = MagicMock(tv_libraries=[], movie_libraries=[])
    globals.plex.ensure_libraries.return_value = False
    globals.config = MagicMock(apprise_urls=[])

    with (
        patch("artwork_curator.scrape_and_upload") as mock_scrape,
        patch("artwork_curator.update_status"),
    ):
        process_bulk_import_from_ui(Instance(mode="cli"), [MagicMock()], "unconfigured.txt")

    mock_scrape.assert_not_called()
    runs = history.get_runs()
    assert len(runs) == 1
    assert runs[0]["outcome"] == OUTCOME_FAILED
    assert runs[0]["assets_processed"] == 0


@pytest.mark.unit
def test_a_run_proceeds_once_the_libraries_come_back(history):
    """Plex was down at start-up and is up now, so the run resolves the libraries itself
    rather than needing the container restarted."""
    plex = MagicMock(tv_libraries=[], movie_libraries=[])

    def _resolve():
        plex.tv_libraries = ["TV Shows"]
        return True

    plex.ensure_libraries.side_effect = _resolve
    globals.plex = plex
    globals.config = MagicMock(apprise_urls=[])

    with (
        patch("artwork_curator.scrape_and_upload") as mock_scrape,
        patch("artwork_curator.notify_web"),
        patch("artwork_curator.update_log"),
        patch("artwork_curator.update_status"),
        patch("artwork_curator.debug_me"),
    ):
        process_bulk_import_from_ui(Instance(mode="cli"), [MagicMock()], "recovered.txt")

    plex.ensure_libraries.assert_called_once()
    mock_scrape.assert_called_once()
    assert history.get_runs()[0]["outcome"] != OUTCOME_FAILED


@pytest.mark.unit
def test_unexpected_exception_mid_run_is_recorded_as_failed(history):
    globals.plex = MagicMock(tv_libraries=MagicMock(), movie_libraries=MagicMock())
    globals.config = MagicMock(apprise_urls=[])

    with (
        patch("artwork_curator.scrape_and_upload"),
        patch("artwork_curator.notify_web"),
        patch("artwork_curator.update_log"),
        patch("artwork_curator.update_status"),
        patch("artwork_curator.debug_me"),
        patch("artwork_curator.elapsed_time", side_effect=RuntimeError("boom")),
    ):
        process_bulk_import_from_ui(Instance(mode="cli"), [MagicMock()], "crash.txt")

    runs = history.get_runs()
    assert len(runs) == 1
    assert runs[0]["outcome"] == OUTCOME_FAILED


@pytest.mark.unit
def test_no_valid_urls_in_the_file_is_recorded_as_skipped(history):
    with patch("artwork_curator.update_status"):
        run_bulk_import_scrape_in_thread(Instance(mode="cli"), "# just a comment\n", "no_urls.txt")

    runs = history.get_runs()
    assert len(runs) == 1
    assert runs[0]["outcome"] == OUTCOME_SKIPPED
    assert runs[0]["label"] == "no_urls.txt"


@pytest.mark.unit
def test_no_filename_falls_back_to_the_default_bulk_file_name(history):
    """A None filename must not land in the history (and the UI table) as the string 'null'."""
    with patch("artwork_curator.update_status"):
        run_bulk_import_scrape_in_thread(Instance(mode="cli"), "# just a comment\n", None)

    runs = history.get_runs()
    assert len(runs) == 1
    assert runs[0]["label"] == "bulk_import.txt"


# Both of these describe a bulk import from the Bulk Import tab, which used to work out its
# own outcome and pass its own error count to the history. It counted a line that could not be
# scraped, but not an upload that exhausted its retries, and it had no skipped branch at all.

@pytest.mark.unit
def test_an_upload_that_exhausted_its_retries_is_counted_as_an_error(history):
    globals.plex = MagicMock(tv_libraries=MagicMock(), movie_libraries=MagicMock())
    globals.config = MagicMock(apprise_urls=[])

    def fake_scrape(instance, url, options, bulk=None, tally=None):
        tally.assets(1)
        tally.failed(1)

    with (
        patch("artwork_curator.scrape_and_upload", side_effect=fake_scrape),
        patch("artwork_curator.notify_web"),
        patch("artwork_curator.update_log"),
        patch("artwork_curator.update_status"),
        patch("artwork_curator.debug_me"),
    ):
        process_bulk_import_from_ui(Instance(mode="cli"), [MagicMock()], "retries.txt")

    runs = history.get_runs()
    assert len(runs) == 1
    assert runs[0]["outcome"] == OUTCOME_PARTIAL
    assert runs[0]["error_count"] == 1


@pytest.mark.unit
def test_a_run_that_processes_nothing_is_recorded_as_skipped(history):
    globals.plex = MagicMock(tv_libraries=MagicMock(), movie_libraries=MagicMock())
    globals.config = MagicMock(apprise_urls=[])

    with (
        patch("artwork_curator.scrape_and_upload"),
        patch("artwork_curator.notify_web"),
        patch("artwork_curator.update_log"),
        patch("artwork_curator.update_status"),
        patch("artwork_curator.debug_me"),
    ):
        process_bulk_import_from_ui(Instance(mode="cli"), [MagicMock()], "nothing.txt")

    runs = history.get_runs()
    assert len(runs) == 1
    assert runs[0]["outcome"] == OUTCOME_SKIPPED
    assert runs[0]["assets_processed"] == 0


SCHEDULE_ID = "nightly-schedule"
LAST_RUN = "2099-03-04T02:00:00"
NEXT_RUN = "2099-03-05T02:00:00"


@pytest.fixture
def missed_schedule(tmp_path, monkeypatch):
    """A daily 02:00 schedule stored in a real config.json, on a clock that reads 03:00 the next
    day and moves on a second at each look. Returns a function that reads the entry off disk."""
    class Clock(datetime):
        time_now = datetime(2099, 3, 5, 3, 0)

        @classmethod
        def now(cls, tz=None):
            Clock.time_now += timedelta(seconds=1)
            return Clock.time_now.replace(tzinfo=tz)

    for module in ("artwork_curator", "models.bulk_schedule", "services.scheduler_service"):
        monkeypatch.setattr(f"{module}.datetime", Clock)

    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({"schedules": [{
        "id": SCHEDULE_ID, "file": "nightly.txt", "time": "02:00",
        "last_run": LAST_RUN, "next_run": NEXT_RUN, "last_run_status": "success",
    }]}), encoding="utf-8")
    globals.config = Config(str(config_path))
    globals.config.load()
    monkeypatch.setattr(globals, "scheduler_service", SchedulerService())

    return lambda: json.loads(config_path.read_text(encoding="utf-8"))["schedules"][0]


def run_the_schedule(scrape=None):
    with (
        patch("artwork_curator.scrape_and_upload", side_effect=scrape),
        patch("artwork_curator.notify_web"),
        patch("artwork_curator.update_log"),
        patch("artwork_curator.update_status"),
        patch("artwork_curator.send_notification"),
        patch("artwork_curator.debug_me"),
    ):
        process_bulk_import_from_ui(Instance(mode="cli"), [MagicMock()], "nightly.txt", schedule_id=SCHEDULE_ID)


@pytest.mark.unit
def test_a_scheduled_run_with_no_plex_libraries_stays_missed(history, missed_schedule):
    """The run never started, so the next restart has to see it as missed and catch it up."""
    globals.plex = MagicMock(tv_libraries=[], movie_libraries=[])
    globals.plex.ensure_libraries.return_value = False

    run_the_schedule()

    stored = missed_schedule()
    assert (stored["last_run"], stored["next_run"]) == (LAST_RUN, NEXT_RUN)
    assert [run["outcome"] for run in history.get_runs()] == [OUTCOME_FAILED]
    due, within_window = SchedulerService.get_missed_run(BulkSchedule(**stored), window=1440)
    assert (due, within_window) == (datetime(2099, 3, 5, 2, 0), True)


@pytest.mark.unit
def test_a_scheduled_run_with_plex_libraries_is_stamped_once_before_it_scrapes(history, missed_schedule, monkeypatch):
    """A run that dies part way has still run, so the stamp cannot wait for the end."""
    globals.plex = MagicMock(tv_libraries=["TV Shows"], movie_libraries=["Movies"])
    globals.plex.ensure_libraries.return_value = True
    saved_last_runs = []
    save = Config.save

    def recording_save(config):
        save(config)
        saved_last_runs.append(missed_schedule()["last_run"])

    monkeypatch.setattr(Config, "save", recording_save)
    seen_by_the_scrape = []

    run_the_schedule(scrape=lambda **kwargs: seen_by_the_scrape.append(missed_schedule()["last_run"]))

    stored = missed_schedule()
    assert stored["last_run"].startswith("2099-03-05T03:00:")
    assert set(saved_last_runs) == {stored["last_run"]}
    assert seen_by_the_scrape == [stored["last_run"]]
    assert SchedulerService.get_missed_run(BulkSchedule(**stored), window=1440) == (None, False)


@pytest.mark.unit
def test_a_scheduled_run_refused_by_the_lock_is_not_stamped(history, missed_schedule):
    globals.plex = MagicMock(tv_libraries=["TV Shows"], movie_libraries=["Movies"])
    globals.plex.ensure_libraries.return_value = True

    with globals.bulk_import_lock:
        run_the_schedule()

    stored = missed_schedule()
    assert (stored["last_run"], stored["next_run"]) == (LAST_RUN, NEXT_RUN)
    assert history.get_runs() == []
