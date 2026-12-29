"""Local media asset mode saves artwork in the folder a path mapping names, and nowhere else.

Each test runs the real UploadProcessor and KometaSaver over real folders, then looks at which
folder the artwork landed in."""

from types import SimpleNamespace

import pytest

from core import globals
from core.enums import FileType, ScraperSource
from models.callbacks import ProcessingCallbacks
from models.options import Options
from processors.upload_processor import UploadProcessor

pytestmark = pytest.mark.unit

FILM = "Sample Film (2999)"
SHOW = "Sample Show (2999)"


class _Plex:
    """A Plex library holding one item."""

    def __init__(self, item):
        self.item = item

    def find_in_library(self, media_type, item_key, media_info=None):
        return [self.item], ["Sample Library"]


class _Episode:
    def __init__(self, season, number, plex_file):
        self.seasonNumber = season
        self.index = number
        self.media = [SimpleNamespace(parts=[SimpleNamespace(file=plex_file)])]

    def refresh(self):
        """Plex rescans the item. Nothing here to rescan."""


class _Season:
    def __init__(self, number, episodes):
        self.index = number
        self.episodes = lambda: episodes

    def refresh(self):
        """Plex rescans the item. Nothing here to rescan."""


class _Harness:
    def __init__(self, tmp_path, monkeypatch):
        self.root = tmp_path / "app"
        self.source = tmp_path / "source.jpg"
        self.source.write_bytes(b"artwork")
        self.log = []
        self._monkeypatch = monkeypatch

    def folder(self, path):
        (self.root / path).mkdir(parents=True, exist_ok=True)
        return str(self.root / path)

    def saved(self):
        return sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*") if path.is_file())

    def processor(self, item, mappings):
        processor = UploadProcessor(
            _Plex(item), ProcessingCallbacks(on_log_update=lambda message, *args: self.log.append(message)))
        processor.config.plex_local_assets = True
        processor.config.save_to_kometa = False
        processor.config.path_mappings = [
            {"plex_path": plex_path, "app_path": app_path} for plex_path, app_path in mappings]
        self._monkeypatch.setattr(globals, "config", processor.config)
        processor.set_options(Options())
        return processor

    def save_movie_poster(self, plex_file, mappings):
        item = SimpleNamespace(title="Sample Film", locations=[plex_file], refresh=lambda: None)
        self.processor(item, mappings).process_movie_artwork(
            ("Sample Film", 2999, 1, "Sample Artist", ScraperSource.UPLOAD.value),
            [{"id": ScraperSource.UPLOAD.value, "path": str(self.source),
              "file_type": FileType.MOVIE_POSTER.value}])

    def save_show_artwork(self, plex_folder, mappings, **artwork):
        season = _Season(1, [_Episode(1, 1, f"{plex_folder}/Season 01/episode.mkv")])
        item = SimpleNamespace(title="Sample Show", locations=[plex_folder], refresh=lambda: None,
                               seasons=lambda: [season], episodes=season.episodes)
        self.processor(item, mappings).process_tv_artwork(
            ("Sample Show", 2999, 1, "Sample Artist", ScraperSource.UPLOAD.value),
            [{"id": ScraperSource.UPLOAD.value, "path": str(self.source), **artwork}])


@pytest.fixture
def harness(tmp_path, monkeypatch):
    return _Harness(tmp_path, monkeypatch)


def test_a_movie_poster_ignores_a_mapping_whose_folder_name_only_starts_the_same(harness):
    films, films_4k = harness.folder("a"), harness.folder("b")
    harness.folder(f"a-4k/{FILM}")
    harness.folder(f"b/{FILM}")

    harness.save_movie_poster(f"/films-4k/{FILM}/film.mkv",
                              [("/films", films), ("/films-4k", films_4k)])

    assert harness.saved() == [f"b/{FILM}/poster.jpg"]


def test_a_movie_poster_is_not_saved_beside_the_mapped_folder(harness):
    films = harness.folder("a")
    harness.folder(f"a-4k/{FILM}")

    harness.save_movie_poster(f"/films-4k/{FILM}/film.mkv", [("/films", films)])

    assert harness.saved() == []


@pytest.mark.parametrize("deepest_first", [False, True])
def test_a_movie_poster_uses_the_deepest_mapping_that_holds_the_film(harness, deepest_first):
    media = harness.folder("a")
    films = harness.folder("b")
    harness.folder(f"a/films/{FILM}")
    harness.folder(f"b/{FILM}")

    mappings = [("/media", media), ("/media/films", films)]
    harness.save_movie_poster(f"/media/films/{FILM}/film.mkv",
                              mappings[::-1] if deepest_first else mappings)

    assert harness.saved() == [f"b/{FILM}/poster.jpg"]


@pytest.mark.parametrize("plex_path", ["/films/", "/films//", "\\films\\"])
def test_a_trailing_slash_on_the_plex_path_is_ignored(harness, plex_path):
    films = harness.folder("a")
    harness.folder(f"a/{FILM}")

    harness.save_movie_poster(f"/films/{FILM}/film.mkv", [(plex_path, films)])

    assert harness.saved() == [f"a/{FILM}/poster.jpg"]


def test_a_mapping_with_no_plex_path_changes_nothing(harness):
    other = harness.folder("other")
    plex_folder = harness.folder(f"a/{FILM}")
    harness.folder(f"other{plex_folder}")

    harness.save_movie_poster(f"{plex_folder}/film.mkv", [("", other)])

    assert harness.saved() == [f"a/{FILM}/poster.jpg"]


def test_a_mapping_of_the_root_folder_holds_every_film(harness):
    media = harness.folder("a")
    harness.folder(f"a/films/{FILM}")

    harness.save_movie_poster(f"/films/{FILM}/film.mkv", [("/", media)])

    assert harness.saved() == [f"a/films/{FILM}/poster.jpg"]


SHOW_ARTWORK = [
    pytest.param({"season": "Cover", "episode": None, "file_type": FileType.SHOW_COVER.value},
                 "poster.jpg", id="show cover"),
    pytest.param({"season": 1, "episode": "Cover", "file_type": FileType.SEASON_COVER.value},
                 "Season 01/Season01.jpg", id="season cover"),
    pytest.param({"season": 1, "episode": 1, "file_type": FileType.TITLE_CARD.value},
                 "Season 01/episode.jpg", id="title card"),
]


@pytest.mark.parametrize("artwork, saved_as", SHOW_ARTWORK)
def test_show_artwork_ignores_a_mapping_whose_folder_name_only_starts_the_same(harness, artwork, saved_as):
    shows, shows_4k = harness.folder("a"), harness.folder("b")
    harness.folder(f"a-4k/{SHOW}/Season 01")
    harness.folder(f"b/{SHOW}/Season 01")

    harness.save_show_artwork(f"/shows-4k/{SHOW}",
                              [("/shows", shows), ("/shows-4k", shows_4k)], **artwork)

    assert harness.saved() == [f"b/{SHOW}/{saved_as}"]


def test_a_mapping_is_ignored_when_its_folder_sits_deeper_in_the_plex_path(harness):
    films = harness.folder("a")
    plex_folder = harness.folder(f"other/films/{FILM}")

    harness.save_movie_poster(f"{plex_folder}/film.mkv", [("/films", films)])

    assert harness.saved() == [f"other/films/{FILM}/poster.jpg"]


def test_only_the_start_of_the_plex_path_is_mapped(harness):
    films = harness.folder("a")
    harness.folder(f"a/films/{FILM}")

    harness.save_movie_poster(f"/films/films/{FILM}/film.mkv", [("/films", films)])

    assert harness.saved() == [f"a/films/{FILM}/poster.jpg"]


def test_a_mapped_movie_folder_is_not_mapped_again(harness):
    films, other = harness.folder("a"), harness.folder("b")
    harness.folder(f"a/{FILM}")
    harness.folder(f"b/{FILM}")

    harness.save_movie_poster(f"/films/{FILM}/film.mkv", [("/films", films), (films, other)])

    assert harness.saved() == [f"a/{FILM}/poster.jpg"]


@pytest.mark.parametrize("artwork, saved_as", SHOW_ARTWORK)
def test_a_mapped_show_folder_is_not_mapped_again(harness, artwork, saved_as):
    shows, other = harness.folder("a"), harness.folder("b")
    harness.folder(f"a/{SHOW}/Season 01")
    harness.folder(f"b/{SHOW}/Season 01")

    harness.save_show_artwork(f"/shows/{SHOW}", [("/shows", shows), (shows, other)], **artwork)

    assert harness.saved() == [f"a/{SHOW}/{saved_as}"]


def test_a_film_saved_directly_in_the_mapped_folder_is_mapped(harness):
    films = harness.folder("a")

    harness.save_movie_poster("/films/film.mkv", [("/films", films)])

    assert harness.saved() == ["a/poster.jpg"]


@pytest.mark.parametrize("plex_folder, plex_path", [
    ("D:\\Videos", "D:\\Videos"),
    ("D:\\Videos", "D:\\Videos\\"),
    ("\\\\nas\\films", "\\\\nas\\films"),
    ("\\\\nas\\films", "\\\\nas\\films\\"),
])
def test_a_windows_plex_path_is_mapped(harness, plex_folder, plex_path):
    films = harness.folder("a")
    harness.folder(f"a/{FILM}")

    harness.save_movie_poster(f"{plex_folder}\\{FILM}\\film.mkv", [(plex_path, films)])

    assert harness.saved() == [f"a/{FILM}/poster.jpg"]


def test_an_app_path_with_backslashes_is_mapped(harness):
    films = harness.folder("a")
    harness.folder(f"a/{FILM}")

    harness.save_movie_poster(f"/films/{FILM}/film.mkv", [("/films", films.replace("/", "\\"))])

    assert harness.saved() == [f"a/{FILM}/poster.jpg"]


def test_a_missing_folder_with_no_mapping_is_logged_once(harness):
    harness.save_movie_poster(f"/films/{FILM}/film.mkv", [])

    assert len(harness.log) == 1
    assert harness.log[0].endswith(f"Error saving asset: /films/{FILM} does not exist")


def test_a_missing_folder_is_logged_with_the_folder_plex_gave(harness):
    films = harness.folder("a")

    harness.save_movie_poster(f"/films/{FILM}/film.mkv", [("/films", films)])

    assert harness.saved() == []
    assert len(harness.log) == 1
    assert f"{films}/{FILM} (/films/{FILM}) does not exist" in harness.log[0]


@pytest.mark.parametrize("artwork, plex_folder", [
    pytest.param(SHOW_ARTWORK[0].values[0], f"/shows/{SHOW}", id="show cover"),
    pytest.param(SHOW_ARTWORK[1].values[0], f"/shows/{SHOW}/Season 01", id="season cover"),
    pytest.param(SHOW_ARTWORK[2].values[0], f"/shows/{SHOW}/Season 01", id="title card"),
])
def test_a_missing_show_folder_is_logged_with_the_folder_plex_gave(harness, artwork, plex_folder):
    harness.save_show_artwork(f"/shows/{SHOW}", [("/shows", "/missing")], **artwork)

    mapped_folder = plex_folder.replace("/shows", "/missing")
    assert len(harness.log) == 1
    assert harness.log[0].endswith(f"Error saving asset: {mapped_folder} ({plex_folder}) does not exist")


def test_a_missing_show_folder_with_no_mapping_is_logged_once(harness):
    harness.save_show_artwork(f"/shows/{SHOW}", [], **SHOW_ARTWORK[0].values[0])

    assert len(harness.log) == 1
    assert harness.log[0].endswith(f"Error saving asset: /shows/{SHOW} does not exist")


def test_a_trailing_slash_on_the_app_path_is_not_doubled(harness):
    films = harness.folder("a")
    harness.folder(f"a/{FILM}")

    harness.save_movie_poster(f"/films/{FILM}/film.mkv", [("/films", f"{films}/")])

    assert len(harness.log) == 1
    assert f"'{films}/{FILM}/poster.jpg'" in harness.log[0]


@pytest.mark.parametrize("app_path, expected", [("/", "/"), ("C:\\", "C:/")])
def test_a_root_app_path_stays_a_root_for_a_film_directly_in_the_mapped_folder(harness, app_path, expected):
    processor = harness.processor(None, [("/films", app_path)])

    assert processor._apply_path_mapping("/films") == expected
