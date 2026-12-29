"""
Tests that the library index does not trust an entry it read before Plex had matched the item.

Plex creates a new item a few seconds before its agent match lands, so an index built inside that
window stores the title with no TMDb ID. The index only rebuilds when the library's count or newest
item changes, and both are already final by then, so the entry would otherwise stay wrong until the
index expires. These cover the lookup reading the item's guids from Plex again when the entry has none.

The rest cover threads sharing the index. A bulk run and a webhook use the same one, so a lookup in
one can land while the other is rebuilding it.
"""

import threading

import pytest
import requests
from plexapi.exceptions import NotFound

from core.config import Config
from core.enums import MediaType, ScraperSource
from core.exceptions import LibraryNotFound, MovieNotFound, PlexConnectorException, ShowNotFound
from models.callbacks import ProcessingCallbacks
from plex.library_index import PlexLibraryIndex
from plex.plex_connector import PlexConnector
from processors.upload_processor import UploadProcessor


class _FakeGuid:
    def __init__(self, guid_id):
        self.id = guid_id


class _FakeItem:
    def __init__(self, rating_key, title, year, guids=()):
        self.ratingKey = rating_key
        self.title = title
        self.year = year
        self.guids = [_FakeGuid(guid) for guid in guids]
        self.slug = None
        self.originalTitle = None
        self.addedAt = None
        self._autoReload = True


class _FakeLibrary:
    def __init__(self, title, items):
        self.title = title
        self.type = "show"
        self.items = items
        self.fetched = []

    def reload(self):
        return self

    @property
    def totalSize(self):
        return len(self.items)

    def search(self, sort=None, limit=None):
        return self.items[:1]

    def all(self):
        return list(self.items)

    def fetchItem(self, rating_key):
        self.fetched.append(rating_key)
        for item in self.items:
            if item.ratingKey == rating_key:
                return item
        raise LookupError(rating_key)


def _index_with(item):
    library = _FakeLibrary("TV Shows", [item])
    return PlexLibraryIndex([], [library]), library


@pytest.mark.unit
def test_an_entry_indexed_before_plex_matched_it_picks_up_the_guid_on_lookup():
    item = _FakeItem(89610, "Slow Horses", 2022)
    index, library = _index_with(item)

    # Plex finishes its agent match after the index was built.
    item.guids = [_FakeGuid("tmdb://95480"), _FakeGuid("tvdb://372264")]

    status, match = index.lookup("Slow Horses", 2022, MediaType.TV_SHOW)

    assert status == "matched"
    assert match["tmdb_id"] == 95480
    assert library.fetched == [89610]


@pytest.mark.unit
def test_a_refreshed_entry_is_not_fetched_again():
    item = _FakeItem(89610, "Slow Horses", 2022)
    index, library = _index_with(item)
    item.guids = [_FakeGuid("tmdb://95480")]

    index.lookup("Slow Horses", 2022, MediaType.TV_SHOW)
    status, match = index.lookup("Slow Horses", 2022, MediaType.TV_SHOW)

    assert status == "matched"
    assert match["tmdb_id"] == 95480
    assert library.fetched == [89610]


@pytest.mark.unit
def test_an_entry_still_without_a_tmdb_id_is_asked_for_again_on_every_lookup():
    item = _FakeItem(89610, "Slow Horses", 2022)
    index, library = _index_with(item)

    index.lookup("Slow Horses", 2022, MediaType.TV_SHOW)
    status, match = index.lookup("Slow Horses", 2022, MediaType.TV_SHOW)

    assert status == "matched"
    assert match["tmdb_id"] is None
    assert library.fetched == [89610, 89610]


@pytest.mark.unit
def test_a_failed_refresh_leaves_the_entry_as_it_was():
    item = _FakeItem(89610, "Slow Horses", 2022)
    index, library = _index_with(item)

    def _down(_rating_key):
        raise ConnectionError("Plex went away")

    library.fetchItem = _down

    status, match = index.lookup("Slow Horses", 2022, MediaType.TV_SHOW)

    assert status == "matched"
    assert match["tmdb_id"] is None


@pytest.mark.unit
def test_an_entry_with_a_tmdb_id_is_never_fetched():
    item = _FakeItem(89610, "Slow Horses", 2022, guids=["tmdb://95480"])
    index, library = _index_with(item)

    status, match = index.lookup("Slow Horses", 2022, MediaType.TV_SHOW)

    assert status == "matched"
    assert match["tmdb_id"] == 95480
    assert library.fetched == []


@pytest.mark.unit
def test_an_entry_indexed_before_plex_set_its_year_is_found_by_year():
    # A show folder named without a year gives Plex no year until its agent match lands.
    item = _FakeItem(90167, "Nocturne", None)
    index, library = _index_with(item)

    item.year = 2026
    item.guids = [_FakeGuid("tmdb://292741"), _FakeGuid("tvdb://430654")]

    status, match = index.lookup("Nocturne", 2026, MediaType.TV_SHOW)

    assert status == "matched"
    assert match["year"] == 2026
    assert match["tmdb_id"] == 292741
    assert library.fetched == [90167]


@pytest.mark.unit
def test_an_entry_still_without_a_year_is_not_matched_by_year():
    item = _FakeItem(90167, "Nocturne", None)
    index, library = _index_with(item)

    status, match = index.lookup("Nocturne", 2026, MediaType.TV_SHOW)

    assert status == "not_found"
    assert match is None
    assert library.fetched == [90167]


class _PausingLibrary(_FakeLibrary):
    """Stops partway through the first walk made after pause_next_walk(), until released."""

    def __init__(self, title, items):
        super().__init__(title, items)
        self.walks = 0
        self.paused = threading.Event()
        self.released = threading.Event()
        self._pause_next = False

    def pause_next_walk(self):
        self._pause_next = True

    def all(self):
        self.walks += 1
        pause, self._pause_next = self._pause_next, False
        for position, item in enumerate(list(self.items)):
            if pause and position == 1:
                self.paused.set()
                assert self.released.wait(10), "the test never released the walk"
            yield item


def _start(target):
    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread


def _finish(*threads):
    for thread in threads:
        thread.join(10)
        assert not thread.is_alive()


@pytest.mark.unit
def test_a_lookup_during_a_rebuild_waits_for_it_and_finds_the_item():
    library = _PausingLibrary("TV Shows", [
        _FakeItem(1, "Lantern Bay", 2091, guids=["tmdb://9000001"]),
        _FakeItem(2, "Copper Hollow", 2092, guids=["tmdb://9000002"]),
    ])
    index = PlexLibraryIndex([], [library])
    results = {}

    def rebuild():
        index._initialize_index([], [library])

    def look_up():
        index._initialize_index([], [library])
        for title, year in (("Copper Hollow", 2092), ("Salt Meridian", 2093)):
            results[title] = index.lookup(title, year, MediaType.TV_SHOW)[0]

    library.items.append(_FakeItem(3, "Salt Meridian", 2093, guids=["tmdb://9000003"]))
    library.pause_next_walk()
    rebuilding = _start(rebuild)
    assert library.paused.wait(10)

    looking_up = _start(look_up)
    looking_up.join(0.5)
    library.released.set()
    _finish(rebuilding, looking_up)

    assert results == {"Copper Hollow": "matched", "Salt Meridian": "matched"}
    # One walk built the index and one rebuilt it. A third means the lookup did not wait.
    assert library.walks == 2


@pytest.mark.unit
def test_a_lookup_already_past_the_wait_reads_the_last_full_index_during_a_rebuild():
    library = _PausingLibrary("TV Shows", [
        _FakeItem(1, "Lantern Bay", 2091, guids=["tmdb://9000001"]),
        _FakeItem(2, "Copper Hollow", 2092, guids=["tmdb://9000002"]),
    ])
    index = PlexLibraryIndex([], [library])

    library.items.append(_FakeItem(3, "Salt Meridian", 2093, guids=["tmdb://9000003"]))
    library.pause_next_walk()
    rebuilding = _start(lambda: index._initialize_index([], [library]))
    assert library.paused.wait(10)

    status, _ = index.lookup("Copper Hollow", 2092, MediaType.TV_SHOW)
    library.released.set()
    _finish(rebuilding)

    assert status == "matched"


@pytest.mark.unit
def test_two_rebuilds_at_once_leave_one_entry_for_each_item():
    library = _PausingLibrary("TV Shows", [
        _FakeItem(1, "Lantern Bay", 2091, guids=["tmdb://9000001"]),
        _FakeItem(2, "Copper Hollow", 2092),
    ])
    index = PlexLibraryIndex([], [library])

    def rebuild():
        index._initialize_index([], [library])

    library.items.append(_FakeItem(3, "Salt Meridian", 2093, guids=["tmdb://9000003"]))
    library.pause_next_walk()
    first = _start(rebuild)
    assert library.paused.wait(10)

    # Another import lands during the first walk, so the second caller has a rebuild of its own to do.
    library.items.append(_FakeItem(4, "Quiet Orchard", 2094, guids=["tmdb://9000004"]))
    second = _start(rebuild)
    second.join(0.5)
    library.released.set()
    _finish(first, second)

    entries = [entry for found in index.index["TV Shows"].values() for entry in found]
    assert sorted(entry["rating_key"] for entry in entries) == [1, 2, 3, 4]
    # Two copies of an entry with no TMDb ID read as not found.
    assert index.lookup("Copper Hollow", 2092, MediaType.TV_SHOW)[0] == "matched"


@pytest.mark.unit
def test_a_rebuild_that_fails_keeps_the_last_full_index_and_is_tried_again():
    library = _FakeLibrary("TV Shows", [
        _FakeItem(1, "Lantern Bay", 2091, guids=["tmdb://9000001"]),
    ])
    index = PlexLibraryIndex([], [library])
    library.items.append(_FakeItem(2, "Copper Hollow", 2092, guids=["tmdb://9000002"]))

    def _drops_partway():
        yield library.items[1]
        raise ConnectionError("Plex went away")

    library.all = _drops_partway
    with pytest.raises(ConnectionError):
        index._initialize_index([], [library])
    assert index.lookup("Lantern Bay", 2091, MediaType.TV_SHOW)[0] == "matched"

    del library.all
    index._initialize_index([], [library])
    assert index.lookup("Copper Hollow", 2092, MediaType.TV_SHOW)[0] == "matched"


@pytest.mark.unit
def test_a_failed_rebuild_of_an_expired_index_is_tried_again():
    item = _FakeItem(1, "Lantern Bay", 2091, guids=["tmdb://9000001"])
    index, library = _index_with(item)
    # A rename leaves the count and the newest item alone, so only the expiry starts a rebuild.
    item.title = "Copper Hollow"
    index.last_refresh["TV Shows"] = 0

    def _down():
        raise ConnectionError("Plex went away")

    library.all = _down
    with pytest.raises(ConnectionError):
        index._initialize_index([], [library])

    del library.all
    index._initialize_index([], [library])
    assert index.lookup("Copper Hollow", 2091, MediaType.TV_SHOW)[0] == "matched"


@pytest.mark.unit
def test_a_library_added_during_a_lookup_does_not_break_the_lookup():
    shows = _FakeLibrary("TV Shows", [_FakeItem(1, "Lantern Bay", 2091, guids=["tmdb://9000001"])])
    added = _FakeLibrary("More TV Shows", [_FakeItem(2, "Copper Hollow", 2092, guids=["tmdb://9000002"])])
    index = PlexLibraryIndex([], [shows])

    class _AddsALibraryWhenRead(dict):
        def get(self, *args):
            index._initialize_index([], [shows, added])
            return super().get(*args)

    index.index["TV Shows"] = _AddsALibraryWhenRead(index.index["TV Shows"])

    status, match = index.lookup("Lantern Bay", 2091, MediaType.TV_SHOW)

    assert status == "matched"
    assert match["tmdb_id"] == 9000001


class _PausingServer:
    """A Plex server whose library.section() stops at the library named in `pause_at`, until released.
    It raises the error in `failures` for a library named there."""

    def __init__(self, libraries):
        self.library = self
        self.libraries = {library.title: library for library in libraries}
        self.pause_at = None
        self.failures = {}
        self.paused = threading.Event()
        self.released = threading.Event()

    def section(self, title):
        if title == self.pause_at:
            self.paused.set()
            assert self.released.wait(10), "the test never released the section"
        if title in self.failures:
            raise self.failures[title](title)
        if title not in self.libraries:
            raise NotFound(title)
        return self.libraries[title]


class _LibraryConfig:
    base_url = "http://plex.example:32400"
    token = "token"

    def __init__(self, kind, titles):
        self.tv_library = titles if kind == MediaType.TV_SHOW else ["Other"]
        self.movie_library = titles if kind == MediaType.MOVIE else ["Other"]


def _resolves(processor, kind, title, year):
    item_key = (title, year, None, "inventedartist", ScraperSource.THEPOSTERDB.value)
    try:
        return processor._resolve_tmdb_id(item_key, "1", title, kind)[1]
    except (MovieNotFound, ShowNotFound):
        return "not on Plex"


@pytest.mark.unit
@pytest.mark.parametrize("pause_at", ["Second", "Third"])
@pytest.mark.parametrize("kind", [MediaType.TV_SHOW, MediaType.MOVIE])
def test_an_item_resolves_while_a_save_is_still_resolving_the_libraries(monkeypatch, kind, pause_at):
    first = _FakeLibrary("First", [_FakeItem(1, "Lantern Bay", 2091, guids=["tmdb://9000001"])])
    second = _FakeLibrary("Second", [_FakeItem(2, "Copper Hollow", 2092, guids=["tmdb://9000002"])])
    third = _FakeLibrary("Third", [_FakeItem(3, "Salt Meridian", 2093, guids=["tmdb://9000003"])])
    for library in (first, second, third):
        library.type = "show" if kind == MediaType.TV_SHOW else "movie"
    # The index ignores a call that holds no library at all, so the other kind always has one.
    other = _FakeLibrary("Other", [_FakeItem(4, "Quiet Orchard", 2094, guids=["tmdb://9000004"])])
    other.type = "movie" if kind == MediaType.TV_SHOW else "show"
    server = _PausingServer([first, second, third, other])
    monkeypatch.setattr("plex.plex_connector.PlexServer", lambda *args, **kwargs: server)

    monkeypatch.setattr(Config, "load", lambda config: setattr(config, "local_library_matching", True))

    connector = PlexConnector()
    connector.reconnect(_LibraryConfig(kind, ["First", "Second"]))
    processor = UploadProcessor(connector, ProcessingCallbacks())

    def resolved():
        return [_resolves(processor, kind, title, year) for title, year in
                (("Lantern Bay", 2091), ("Copper Hollow", 2092), ("Salt Meridian", 2093))]

    before = resolved()
    server.pause_at = pause_at
    saving = _start(lambda: connector.reconnect(_LibraryConfig(kind, ["Second", "Third"])))
    assert server.paused.wait(10)
    during = resolved()
    server.released.set()
    _finish(saving)

    assert before == [9000001, 9000002, "not on Plex"]
    assert during == before
    assert resolved() == ["not on Plex", 9000002, 9000003]


@pytest.mark.unit
@pytest.mark.parametrize("error", [NotFound, requests.exceptions.ReadTimeout])
@pytest.mark.parametrize("kind", [MediaType.TV_SHOW, MediaType.MOVIE])
def test_a_missing_library_does_not_cost_the_libraries_resolved_before_it(monkeypatch, kind, error):
    first = _FakeLibrary("First", [_FakeItem(1, "Lantern Bay", 2091, guids=["tmdb://9000001"])])
    first.type = "show" if kind == MediaType.TV_SHOW else "movie"
    server = _PausingServer([first, _FakeLibrary("Other", [])])
    server.failures = {"Renamed": error}
    monkeypatch.setattr("plex.plex_connector.PlexServer", lambda *args, **kwargs: server)
    monkeypatch.setattr(Config, "load", lambda config: setattr(config, "local_library_matching", True))

    connector = PlexConnector()
    with pytest.raises(LibraryNotFound if error is NotFound else PlexConnectorException):
        connector.reconnect(_LibraryConfig(kind, ["First", "Renamed"]))

    processor = UploadProcessor(connector, ProcessingCallbacks())
    assert _resolves(processor, kind, "Lantern Bay", 2091) == 9000001


@pytest.mark.unit
@pytest.mark.parametrize("failing", ["First", "Second"])
@pytest.mark.parametrize("error", [NotFound, requests.exceptions.ReadTimeout])
@pytest.mark.parametrize("kind", [MediaType.TV_SHOW, MediaType.MOVIE])
def test_a_save_that_fails_partway_keeps_every_library_plex_still_has(monkeypatch, kind, error, failing):
    first = _FakeLibrary("First", [_FakeItem(1, "Lantern Bay", 2091, guids=["tmdb://9000001"])])
    second = _FakeLibrary("Second", [_FakeItem(2, "Copper Hollow", 2092, guids=["tmdb://9000002"])])
    for library in (first, second):
        library.type = "show" if kind == MediaType.TV_SHOW else "movie"
    server = _PausingServer([first, second, _FakeLibrary("Other", [])])
    monkeypatch.setattr("plex.plex_connector.PlexServer", lambda *args, **kwargs: server)
    monkeypatch.setattr(Config, "load", lambda config: setattr(config, "local_library_matching", True))

    config = _LibraryConfig(kind, ["First", "Second"])
    connector = PlexConnector()
    connector.reconnect(config)
    server.failures = {failing: error}
    with pytest.raises(LibraryNotFound if error is NotFound else PlexConnectorException):
        connector.reconnect(config)

    processor = UploadProcessor(connector, ProcessingCallbacks())
    found = {"First": _resolves(processor, kind, "Lantern Bay", 2091),
             "Second": _resolves(processor, kind, "Copper Hollow", 2092)}
    expected = {"First": 9000001, "Second": 9000002}
    if error is NotFound:
        # Plex answered that it is gone, and reading a library that is gone fails every lookup
        expected[failing] = "not on Plex"
    assert found == expected
