"""
Tests that a run resolves the Plex libraries again when it does not hold every one configured.

Libraries are resolved at start-up and on a settings save. A Plex that times out at that moment
leaves some or all of them missing, and a title in a missing library looks exactly like a title
that is not on Plex, so the run reports success having done nothing. These cover the recovery
that stops a restart being the only way out.
"""

import copy
import os
import re
import threading
from types import SimpleNamespace

import pytest
import requests
from plexapi.exceptions import BadRequest, NotFound

import artwork_curator
import services.webhook_service as webhook_service_module
import web_routes
from core import globals
from core.enums import MediaType, RunOutcome, RunType
from core.exceptions import LibraryNotFound, PlexConnectorException, ShowNotFound
from models.callbacks import ProcessingCallbacks
from models.instance import Instance
from plex.plex_connector import PlexConnector
from services.run_history import RunHistory
from services.webhook_service import WebhookService, parse_event

SERVER = "http://plex.example:32400"


class _FakeConfig:
    plex_connect_timeout = 10

    def __init__(self, tv_library=None, movie_library=None, base_url=SERVER, token="token"):
        self.base_url = base_url
        self.token = token
        self.tv_library = tv_library if tv_library is not None else []
        self.movie_library = movie_library if movie_library is not None else []


class _FakeLibrary:
    """A Plex library holding one item, found by its TMDb ID."""

    def __init__(self, title, tmdb_id):
        self.title = title
        self.item = SimpleNamespace(title=f"Item {tmdb_id}", year=2091, guid=f"tmdb://{tmdb_id}")

    def getGuid(self, guid):
        if guid != self.item.guid:
            raise NotFound(guid)
        return self.item

    def search(self, guid=None):
        return [self.item] if guid == self.item.guid else []


class _FakePlex:
    """A Plex server. `time_outs` counts the times each library still times out, `unreachable`
    times out the connection as well, and `pause_at` names a library that waits for `released`."""

    def __init__(self, **tmdb_ids):
        self.library = self
        self.libraries = {title: _FakeLibrary(title, tmdb_id) for title, tmdb_id in tmdb_ids.items()}
        self.time_outs = {}
        self.unreachable = False
        self.asked_for = []
        self.connections = []
        self.pause_at = None
        self.paused = threading.Event()
        self.released = threading.Event()

    def connect(self, base_url, token, **_kwargs):
        self.connections.append((base_url, token))
        if self.unreachable:
            raise requests.exceptions.ConnectTimeout("timed out")
        return self

    def section(self, title):
        self.asked_for.append(title)
        if title == self.pause_at:
            self.paused.set()
            assert self.released.wait(10), "the test never released the library"
        if self.unreachable or self.time_outs.get(title, 0) > 0:
            self.time_outs[title] = self.time_outs.get(title, 0) - 1
            raise requests.exceptions.ReadTimeout("timed out")
        if title not in self.libraries:
            raise NotFound(title)
        return self.libraries[title]


SHOW, SECOND_SHOW, FILM = 9000001, 9000002, 9000003


@pytest.fixture
def plex(monkeypatch):
    server = _FakePlex(Shows=SHOW, Documentaries=SECOND_SHOW, Movies=FILM)
    monkeypatch.setattr("plex.plex_connector.PlexServer", server.connect)
    return server


@pytest.fixture
def connector(plex):
    return PlexConnector(SERVER, "token")


def _start_up(connector, config):
    """Resolve the libraries as the app does when it starts, which carries on past this error only."""
    for resolve, names in ((connector.set_tv_libraries, config.tv_library),
                           (connector.set_movie_libraries, config.movie_library)):
        try:
            resolve(names)
        except PlexConnectorException:
            pass


def _finds(connector, media_type, tmdb_id):
    return connector.find_in_library(media_type, ("Any", 2091, tmdb_id, "inventedartist", "theposterdb"))[0] is not None


@pytest.mark.unit
def test_a_tv_library_that_timed_out_at_start_up_is_resolved_by_the_next_run(connector, plex):
    config = _FakeConfig(["Shows"], ["Movies"])
    plex.time_outs = {"Shows": 1}
    _start_up(connector, config)

    assert connector.ensure_libraries(config) is True

    assert _finds(connector, MediaType.TV_SHOW, SHOW)
    assert _finds(connector, MediaType.MOVIE, FILM)


@pytest.mark.unit
@pytest.mark.parametrize("error", [requests.exceptions.ReadTimeout("timed out"), BadRequest("(503) busy")],
                         ids=["timeout", "bad-reply"])
@pytest.mark.parametrize("resolve", ["set_tv_libraries", "set_movie_libraries"])
def test_a_library_plex_cannot_return_raises_the_error_start_up_carries_on_past(connector, plex, monkeypatch,
                                                                                resolve, error):
    def fail(_title):
        raise error

    monkeypatch.setattr(plex, "section", fail)

    with pytest.raises(PlexConnectorException, match="Shows") as raised:
        getattr(connector, resolve)(["Shows"])
    assert raised.value.__cause__ is error


@pytest.mark.unit
def test_a_second_tv_library_that_timed_out_is_resolved_by_the_next_run(connector, plex):
    config = _FakeConfig(["Shows", "Documentaries"], ["Movies"])
    plex.time_outs = {"Documentaries": 1}
    _start_up(connector, config)
    assert _finds(connector, MediaType.TV_SHOW, SHOW)

    connector.ensure_libraries(config)

    assert _finds(connector, MediaType.TV_SHOW, SECOND_SHOW)


@pytest.mark.unit
def test_two_runs_that_start_together_both_find_a_film_and_a_show(connector, plex):
    config = _FakeConfig(["Shows"], ["Movies"])
    plex.pause_at = "Movies"
    found = {}

    def run(name):
        connector.ensure_libraries(config)
        found[name] = (_finds(connector, MediaType.TV_SHOW, SHOW), _finds(connector, MediaType.MOVIE, FILM))

    first = threading.Thread(target=run, args=("first",), daemon=True)
    second = threading.Thread(target=run, args=("second",), daemon=True)
    first.start()
    assert plex.paused.wait(10)
    second.start()
    # The first run is held at the movie library, so a second that does not wait ends here
    second.join(0.5)
    plex.released.set()
    first.join(10)
    second.join(10)

    assert found == {"first": (True, True), "second": (True, True)}
    assert plex.asked_for == ["Shows", "Movies"]


@pytest.mark.unit
@pytest.mark.parametrize("call", [
    lambda connector, config: connector.holds_configured_libraries(config),
    lambda connector, config: connector.reconnect(config),
    lambda connector, config: connector.set_tv_libraries(config.tv_library),
    lambda connector, config: connector.set_movie_libraries(config.movie_library),
], ids=["check", "save", "start-up-tv", "start-up-movies"])
def test_nothing_else_touches_the_libraries_while_a_run_is_resolving_them(connector, plex, call):
    config = _FakeConfig(["Shows"], ["Movies"])
    plex.pause_at = "Movies"
    run = threading.Thread(target=connector.ensure_libraries, args=(config,), daemon=True)
    other = threading.Thread(target=call, args=(connector, config), daemon=True)
    run.start()
    assert plex.paused.wait(10)
    other.start()
    other.join(0.3)
    during = (other.is_alive(), len(plex.connections), list(plex.asked_for))
    plex.released.set()
    run.join(10)
    other.join(10)

    assert during == (True, 1, ["Shows", "Movies"])
    assert not other.is_alive()


@pytest.mark.unit
@pytest.mark.parametrize("setting, media_type", [("tv_library", MediaType.TV_SHOW), ("movie_library", MediaType.MOVIE)])
def test_a_save_that_sorts_the_setting_does_not_cost_a_run_a_library(connector, plex, setting, media_type):
    config = _FakeConfig()
    setattr(config, setting, ["Shows", "Documentaries"])
    plex.pause_at = "Shows"
    run = threading.Thread(target=connector.ensure_libraries, args=(config,), daemon=True)
    run.start()
    assert plex.paused.wait(10)
    getattr(config, setting).sort()
    plex.released.set()
    run.join(10)

    assert _finds(connector, media_type, SECOND_SHOW)


@pytest.mark.unit
@pytest.mark.parametrize("outage", ["connection", "library"])
def test_a_library_added_by_a_save_that_failed_is_resolved_by_the_next_run(connector, plex, outage):
    _start_up(connector, _FakeConfig(["Shows"], ["Movies"]))
    saved = _FakeConfig(["Shows", "Documentaries"], ["Movies"])
    if outage == "connection":
        plex.unreachable = True
    else:
        plex.time_outs = {"Documentaries": 1}
    with pytest.raises(PlexConnectorException):
        connector.reconnect(saved)
    plex.unreachable = False

    connector.ensure_libraries(saved)

    assert _finds(connector, MediaType.TV_SHOW, SECOND_SHOW)


@pytest.mark.unit
def test_a_server_change_that_failed_is_tried_again_by_the_next_run(connector, plex, monkeypatch):
    _start_up(connector, _FakeConfig(["Shows"], ["Movies"]))
    new_server = _FakePlex(Shows=9000011, Movies=9000012)
    new_server.unreachable = True
    monkeypatch.setattr("plex.plex_connector.PlexServer", new_server.connect)
    saved = _FakeConfig(["Shows"], ["Movies"], base_url="http://new-plex.example:32400")
    with pytest.raises(PlexConnectorException):
        connector.reconnect(saved)
    new_server.unreachable = False

    connector.ensure_libraries(saved)

    assert _finds(connector, MediaType.TV_SHOW, 9000011)
    assert not _finds(connector, MediaType.TV_SHOW, SHOW)


@pytest.mark.unit
@pytest.mark.parametrize("changed", [{"base_url": "http://new-plex.example:32400"}, {"token": "wombat"}],
                         ids=["address", "token"])
def test_a_run_connects_again_when_the_configured_server_is_not_the_one_held(connector, plex, changed):
    _start_up(connector, _FakeConfig(["Shows"], ["Movies"]))
    config = _FakeConfig(["Shows"], ["Movies"], **changed)

    connector.ensure_libraries(config)

    assert plex.connections[1:] == [(config.base_url, config.token)]


@pytest.mark.unit
@pytest.mark.parametrize("resolve, title", [("set_tv_libraries", "Shows"), ("set_movie_libraries", "Movies")])
def test_libraries_that_time_out_after_they_were_held_count_as_still_to_be_resolved(connector, plex, resolve, title):
    config = _FakeConfig(["Shows"], ["Movies"])
    _start_up(connector, config)
    plex.time_outs = {title: 1}

    with pytest.raises(PlexConnectorException):
        getattr(connector, resolve)([title])

    assert not connector.holds_configured_libraries(config)


@pytest.mark.unit
def test_a_run_still_finds_items_in_the_held_libraries_while_plex_stays_unreachable(connector, plex):
    _start_up(connector, _FakeConfig(["Shows"], ["Movies"]))
    saved = _FakeConfig(["Shows", "Documentaries"], ["Movies"])
    plex.unreachable = True
    with pytest.raises(PlexConnectorException):
        connector.reconnect(saved)

    for _run in range(2):
        assert connector.ensure_libraries(saved) is True
        assert _finds(connector, MediaType.TV_SHOW, SHOW)
        assert _finds(connector, MediaType.MOVIE, FILM)


@pytest.mark.unit
@pytest.mark.parametrize("changed", [{"base_url": "http://new-plex.example:32400"}, {"token": "wombat"}],
                         ids=["address", "token"])
@pytest.mark.parametrize("outage", ["connection", "library"])
def test_a_server_change_that_failed_leaves_no_library_of_the_old_server_in_use(connector, plex, monkeypatch, outage,
                                                                                changed):
    _start_up(connector, _FakeConfig(["Shows"], ["Movies"]))
    new_server = _FakePlex(Shows=9000011, Movies=9000012)
    if outage == "connection":
        new_server.unreachable = True
    else:
        new_server.time_outs = {"Shows": 9, "Movies": 9}
    monkeypatch.setattr("plex.plex_connector.PlexServer", new_server.connect)
    saved = _FakeConfig(["Shows"], ["Movies"], **changed)
    with pytest.raises(PlexConnectorException):
        connector.reconnect(saved)

    assert connector.ensure_libraries(saved) is False
    assert connector.tv_libraries == [] and connector.movie_libraries == []


@pytest.mark.unit
@pytest.mark.parametrize("held, saved", [(["Shows"], ["Missing", "Documentaries"]), ([], ["Missing", "Documentaries"])],
                         ids=["save", "start-up"])
def test_a_wrong_name_does_not_cost_a_run_the_libraries_listed_after_it(connector, plex, held, saved):
    _start_up(connector, _FakeConfig(held, ["Movies"]))
    config = _FakeConfig(saved, ["Movies"])

    assert connector.ensure_libraries(config) is True

    assert _finds(connector, MediaType.TV_SHOW, SECOND_SHOW)
    assert not _finds(connector, MediaType.TV_SHOW, SHOW), "the save took this library out of the settings"


@pytest.mark.unit
def test_a_plex_that_stops_answering_is_not_asked_for_the_rest_of_the_list(connector, plex):
    """Each question costs a full timeout."""
    plex.time_outs = {"Shows": 1, "Documentaries": 1}

    with pytest.raises(PlexConnectorException):
        connector.set_tv_libraries(["Shows", "Documentaries"])

    assert plex.asked_for == ["Shows"]


@pytest.mark.unit
def test_runs_that_waited_for_a_failed_attempt_do_not_each_repeat_it(connector, plex):
    config = _FakeConfig(["Shows"], ["Movies"])
    plex.time_outs = {"Shows": 9, "Movies": 9}
    plex.pause_at = "Shows"
    answers = []
    first = threading.Thread(target=lambda: answers.append(connector.ensure_libraries(config)))
    first.start()
    assert plex.paused.wait(10)
    waiting = [threading.Thread(target=lambda: answers.append(connector.ensure_libraries(config))) for _ in range(3)]
    for run in waiting:
        run.start()
    # Each one reads the attempt count before it waits, so give them time to get there
    for run in waiting:
        run.join(0.2)
    plex.released.set()
    for run in [first, *waiting]:
        run.join(10)

    assert answers == [False] * 4
    assert len(plex.connections) == 1


@pytest.mark.unit
@pytest.mark.parametrize("empty", [[], "", None])
@pytest.mark.parametrize("blank, title", [("tv_library", "Movies"), ("movie_library", "Shows")])
def test_an_empty_setting_asks_plex_for_nothing_once_the_other_library_is_held(connector, plex, blank, title, empty):
    config = _FakeConfig(["Shows"], ["Movies"])
    setattr(config, blank, empty)
    plex.time_outs = {title: 1}
    _start_up(connector, config)
    assert connector.ensure_libraries(config) is True
    assert connector.holds_configured_libraries(config)
    plex.asked_for.clear()

    assert connector.ensure_libraries(config) is True
    assert plex.asked_for == []


@pytest.mark.unit
def test_a_configuration_that_names_no_library_never_connects_to_plex(connector, plex):
    assert connector.ensure_libraries(_FakeConfig()) is False
    assert plex.connections == []


@pytest.mark.unit
def test_a_library_named_as_plain_text_is_not_resolved_again(connector, plex):
    config = _FakeConfig("Shows", "Movies")
    _start_up(connector, config)
    plex.asked_for.clear()

    assert connector.ensure_libraries(config) is True
    assert plex.asked_for == []


@pytest.mark.unit
def test_libraries_already_held_are_not_resolved_again(connector, plex):
    """The happy path runs on every single run, so it has to cost nothing."""
    config = _FakeConfig(["Shows"], ["Movies"])
    _start_up(connector, config)
    plex.asked_for.clear()

    assert connector.ensure_libraries(config) is True
    assert plex.asked_for == []


@pytest.mark.unit
def test_empty_libraries_are_resolved_again(connector, monkeypatch):
    monkeypatch.setattr(connector, "set_tv_libraries", lambda names: connector.tv_libraries.extend(names))
    monkeypatch.setattr(connector, "set_movie_libraries", lambda names: connector.movie_libraries.extend(names))

    assert connector.ensure_libraries(_FakeConfig(["TV Shows"], ["Movies"])) is True
    assert connector.tv_libraries == ["TV Shows"]
    assert connector.movie_libraries == ["Movies"]


@pytest.mark.unit
def test_a_plex_that_is_still_down_reports_no_libraries(connector, monkeypatch):
    def _down(_names):
        raise PlexConnectorException("Unable to connect to Plex server")

    monkeypatch.setattr(connector, "set_tv_libraries", _down)
    monkeypatch.setattr(connector, "set_movie_libraries", _down)

    assert connector.ensure_libraries(_FakeConfig(["TV Shows"], ["Movies"])) is False


@pytest.mark.unit
def test_a_movies_only_configuration_has_libraries(connector, monkeypatch):
    """An empty tv_library is a valid setup, not a failure, so it must not fail the run."""
    monkeypatch.setattr(connector, "set_tv_libraries", lambda names: connector.tv_libraries.extend(names))
    monkeypatch.setattr(connector, "set_movie_libraries", lambda names: connector.movie_libraries.extend(names))

    assert connector.ensure_libraries(_FakeConfig([], ["Movies"])) is True


@pytest.mark.unit
def test_movies_are_still_resolved_when_the_tv_library_is_missing(connector, monkeypatch):
    """set_tv_libraries raises on a renamed library. That must not cost us the movies."""
    def _missing(_names):
        raise LibraryNotFound('TV library named "TV Shows" not found.')

    monkeypatch.setattr(connector, "set_tv_libraries", _missing)
    monkeypatch.setattr(connector, "set_movie_libraries", lambda names: connector.movie_libraries.extend(names))

    assert connector.ensure_libraries(_FakeConfig(["TV Shows"], ["Movies"])) is True
    assert connector.movie_libraries == ["Movies"]


@pytest.mark.unit
def test_the_loaded_config_is_used_when_none_is_passed(connector, monkeypatch):
    monkeypatch.setattr(globals, "config", _FakeConfig(["TV Shows"], []))
    monkeypatch.setattr(connector, "set_tv_libraries", lambda names: connector.tv_libraries.extend(names))
    monkeypatch.setattr(connector, "set_movie_libraries", lambda names: connector.movie_libraries.extend(names))

    assert connector.ensure_libraries() is True
    assert connector.tv_libraries == ["TV Shows"]


@pytest.mark.unit
def test_no_config_at_all_reports_no_libraries(connector, monkeypatch):
    monkeypatch.setattr(globals, "config", None)

    assert connector.ensure_libraries() is False


SONARR_IMPORT = {"eventType": "Download", "series": {"title": "Lantern Bay", "year": 2091, "tmdbId": SHOW},
                 "episodes": [{"seasonNumber": 1, "episodeNumber": 2}]}


@pytest.fixture
def webhook_run(connector, monkeypatch, tmp_path):
    """Runs one Sonarr import against the connector, and returns the outcome its history records.
    The uploader is a stand-in that only looks the show up."""
    looked_up = []

    class _LooksUpTheShow:
        def __init__(self, plex, _callbacks):
            self.plex = plex

        def set_options(self, _options):
            pass

        def process_tv_artwork(self, item_key, _artwork_list):
            looked_up.append(_finds(self.plex, MediaType.TV_SHOW, item_key[2]))
            if not looked_up[-1]:
                raise ShowNotFound("Show not available on Plex")

    history = RunHistory(str(tmp_path / "run_history.json"))
    config = _FakeConfig(["Shows"], ["Movies"])
    config.save_to_kometa = config.kometa_auto_run = False
    config.kometa_base = str(tmp_path)
    monkeypatch.setattr(globals, "config", config)
    monkeypatch.setattr(globals, "plex", connector)
    monkeypatch.setattr(globals, "docker", False)
    monkeypatch.setattr("processors.upload_processor.UploadProcessor", _LooksUpTheShow)
    monkeypatch.setattr(webhook_service_module, "RunHistory", lambda: history)
    monkeypatch.setattr(webhook_service_module, "WEBHOOK_RETRY_DELAYS", [])
    monkeypatch.setattr("utils.notifications.DEFAULT_LOG_PATH", str(tmp_path / "logs"))

    def run(artwork=None):
        event = parse_event(SONARR_IMPORT)
        WebhookService()._attempt(event, WebhookService._dedupe_key(event), "2091-01-01T00:00:00+00:00",
                                  ProcessingCallbacks(), artwork=artwork)
        return history.get_runs()[0]["outcome"]

    return SimpleNamespace(run=run, config=config, looked_up=looked_up)


SHOW_ARTWORK = {("Lantern Bay", 2091, SHOW, "inventedartist", "theposterdb"): [{"id": 1, "file_type": "show_cover"}]}


@pytest.mark.unit
def test_a_webhook_run_resolves_a_missing_tv_library_before_it_looks_up_the_show(connector, plex, webhook_run):
    plex.time_outs = {"Shows": 1}
    _start_up(connector, webhook_run.config)

    assert webhook_run.run(SHOW_ARTWORK) == RunOutcome.SUCCESS.value
    assert webhook_run.looked_up == [True]


@pytest.mark.unit
def test_a_webhook_run_resolves_a_missing_tv_library_before_it_checks_for_staged_artwork(
        connector, plex, webhook_run, monkeypatch, tmp_path):
    webhook_run.config.save_to_kometa = webhook_run.config.kometa_auto_run = True
    queued = []
    monkeypatch.setattr(globals, "kometa_runner", SimpleNamespace(
        set_instance=lambda _instance: None, enqueue=lambda assets, _trigger: queued.append(assets)))
    show = plex.libraries["Shows"].item
    show.locations = ["/media/Shows/Lantern Bay (2091)"]
    show.episode = lambda season, episode: SimpleNamespace(ratingKey=77, labels=[])
    staged = tmp_path / "Shows" / "Lantern Bay (2091)"
    staged.mkdir(parents=True)
    (staged / "S01E02.jpg").write_bytes(b"a title card")
    plex.time_outs = {"Shows": 1}
    _start_up(connector, webhook_run.config)

    assert webhook_run.run() == RunOutcome.SUCCESS.value
    assert [list(assets["Shows"]) for assets in queued] == [[77]]


@pytest.mark.unit
@pytest.mark.parametrize("outage", [{"unreachable": True}, {"time_outs": {"Shows": 9, "Movies": 9}}],
                         ids=["connection", "libraries"])
def test_a_webhook_run_with_no_library_held_stops_while_plex_times_out(plex, webhook_run, outage):
    vars(plex).update(outage)

    assert webhook_run.run(SHOW_ARTWORK) == RunOutcome.FAILED.value
    assert webhook_run.looked_up == []


@pytest.fixture
def post_webhook(web_harness, connector, monkeypatch):
    """Posts one Sonarr import, and returns the reply's status and the number of events queued."""
    for name, value in {**vars(_FakeConfig(["Shows"], ["Movies"])), "enable_webhooks": True, "webhook_token": "wombat",
                        "save_to_kometa": False, "kometa_auto_run": False, "plex_connect_timeout": 10,
                        "webhook_tpdb_users": ["inventedartist"]}.items():
        setattr(web_harness.config, name, value)
    events = []
    monkeypatch.setattr(globals, "webhook_service", SimpleNamespace(enqueue=events.append))
    monkeypatch.setattr(globals, "plex", connector)

    def post():
        reply = web_harness.http_client().post("/webhook/sonarr", json=SONARR_IMPORT,
                                               headers={"X-Webhook-Token": "wombat"})
        return reply.status_code, len(events)

    return post


@pytest.mark.unit
@pytest.mark.parametrize("unreachable, answer", [(False, (200, 1)), (True, (503, 0))])
def test_a_webhook_that_arrives_with_no_library_held_is_refused_only_while_plex_is_unreachable(
        post_webhook, plex, unreachable, answer):
    plex.unreachable = unreachable

    assert post_webhook() == answer


@pytest.mark.unit
def test_a_webhook_that_arrives_with_a_library_held_is_accepted_without_waiting_for_plex(post_webhook, connector, plex):
    plex.time_outs = {"Shows": 1}
    _start_up(connector, _FakeConfig(["Shows"], ["Movies"]))
    plex.connections.clear()

    assert post_webhook() == (200, 1)
    assert plex.connections == []


@pytest.fixture
def save_settings(web_harness, connector, monkeypatch):
    """Saves settings over the socket, and returns the messages the page was sent."""
    config = web_harness.config
    for name, value in {**vars(_FakeConfig(["Shows"], ["Movies"])), "plex_connect_timeout": 10}.items():
        setattr(config, name, value)
    monkeypatch.setattr(type(config), "save", lambda self: None, raising=False)
    monkeypatch.setattr(web_routes, "Config", lambda: copy.deepcopy(config))
    monkeypatch.setattr(globals, "plex", connector)
    _start_up(connector, config)
    client = web_harness.socket_client()

    def save(**settings):
        client.emit("save_config", {"instance_id": "abc", "config": {"auth_password": "", **settings}})
        return [message["args"][0].get("message") for message in client.get_received()
                if message["name"] == "status_update"]

    return save


UNCHANGED = ["No configuration change detected"]


@pytest.mark.unit
def test_a_run_finds_an_item_in_a_library_whose_save_timed_out(save_settings, connector, plex):
    plex.unreachable = True
    assert "timed out" in save_settings(tv_library=["Shows", "Documentaries"])[0]
    plex.unreachable = False

    connector.ensure_libraries()

    assert _finds(connector, MediaType.TV_SHOW, SECOND_SHOW)


@pytest.mark.unit
def test_saving_the_same_settings_again_after_a_failed_save_reconnects(save_settings, connector, plex):
    plex.unreachable = True
    save_settings(tv_library=["Shows", "Documentaries"])
    assert "timed out" in save_settings(tv_library=["Shows", "Documentaries"])[0]
    plex.unreachable = False

    assert save_settings(tv_library=["Shows", "Documentaries"]) == []

    assert _finds(connector, MediaType.TV_SHOW, SECOND_SHOW)
    plex.asked_for.clear()
    assert save_settings(tv_library=["Shows", "Documentaries"]) == UNCHANGED
    assert plex.asked_for == []


@pytest.mark.unit
def test_a_save_that_failed_is_tried_again_when_it_changed_no_library(save_settings, plex):
    plex.unreachable = True
    save_settings(plex_connect_timeout=20)

    assert "timed out" in save_settings(plex_connect_timeout=20)[0]


@pytest.mark.unit
@pytest.mark.parametrize("again", [["Shows", "Documentaries"], ["Documentaries", "Shows"]])
def test_saving_the_same_settings_again_after_a_save_that_worked_does_not_reconnect(save_settings, plex, again):
    assert save_settings(tv_library=["Shows", "Documentaries"]) == []
    plex.asked_for.clear()

    assert save_settings(tv_library=again) == UNCHANGED
    assert plex.asked_for == []


@pytest.mark.unit
def test_an_unchanged_save_does_not_reconnect_when_config_json_lists_the_libraries_out_of_order(
        web_harness, save_settings, connector, plex):
    web_harness.config.tv_library = ["Shows", "Documentaries"]
    _start_up(connector, web_harness.config)
    plex.asked_for.clear()

    assert save_settings(tv_library=["Shows", "Documentaries"]) == UNCHANGED
    assert plex.asked_for == []


@pytest.fixture
def upload(connector, monkeypatch, tmp_path):
    """Uploads one ZIP whose artwork is for a show, and returns whether each lookup found it,
    with the messages the page was sent."""
    config = _FakeConfig(["Shows"], ["Movies"])
    found, messages = [], []
    monkeypatch.setattr(globals, "config", config)
    monkeypatch.setattr(globals, "plex", connector)
    monkeypatch.setattr(globals, "scrapes_running", 1)
    monkeypatch.setattr(globals, "scrape_type", "upload")
    monkeypatch.setattr(globals, "main_bar", {})
    monkeypatch.setattr(globals, "cancel_scrape", False)
    for name in ("update_log", "notify_web"):
        monkeypatch.setattr(web_routes, name, lambda *_args, **_kwargs: None)
    monkeypatch.setattr(web_routes, "update_status", lambda _instance, message, **_kwargs: messages.append(message))
    monkeypatch.setattr(artwork_curator, "process_uploaded_artwork", lambda *_args, **_kwargs: None)

    def looks_up_a_show(*_args, **_kwargs):
        found.append(_finds(connector, MediaType.TV_SHOW, SHOW))
        return {}, 0, "", "", ""

    history = RunHistory(str(tmp_path / "run_history.json"))
    monkeypatch.setattr(web_routes, "RunHistory", lambda: history)
    monkeypatch.setattr(web_routes, "extract_and_list_zip", looks_up_a_show)
    archive = tmp_path / "chunked-upload"
    archive.write_bytes(b"a zip file")

    def send():
        web_routes.save_uploaded_file(Instance(broadcast=True), "set.zip", [], [], "", None,
                                      {"set.zip": {"temp_path": os.fspath(archive)}}, re.compile(".*"))
        return found, messages

    return SimpleNamespace(send=send, config=config, history=history)


@pytest.mark.unit
def test_an_upload_resolves_a_missing_tv_library_before_it_looks_titles_up(connector, plex, upload):
    plex.time_outs = {"Shows": 1}
    _start_up(connector, upload.config)

    assert upload.send() == ([True], ["Finished processing uploaded file"])


@pytest.mark.unit
@pytest.mark.parametrize("outage", [{"unreachable": True}, {"time_outs": {"Shows": 9, "Movies": 9}}],
                         ids=["connection", "libraries"])
def test_an_upload_with_no_library_held_is_rejected_while_plex_times_out(plex, upload, outage):
    vars(plex).update(outage)

    assert upload.send() == ([], ["Upload rejected, no Plex library could be resolved"])
    assert globals.scrapes_running == 0
    assert [(run["run_type"], run["outcome"]) for run in upload.history.get_runs()] == [
        (RunType.UPLOAD.value, RunOutcome.FAILED.value)]
