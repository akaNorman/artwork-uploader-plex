"""Unit tests for extract_and_list_zip in web_routes."""

import re
import zipfile

import pytest

import core.globals as app_globals
import web_routes
from core.constants import VALID_FILENAME_PATTERN
from core.enums import FileType, MediaType, ScraperSource
from models.instance import Instance


class _StubPlex:
    def __init__(self, resolver):
        self._resolver = resolver
        self.calls = []

    def movie_or_show(self, title, year=None, kind=None):
        self.calls.append((title, year, kind))
        return self._resolver(title, year, kind)


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Sets up a temp extract dir and stubs UI/global hooks for extract_and_list_zip."""
    logs = []
    extract_dir = tmp_path / "extracted"
    extract_dir.mkdir()
    pattern = re.compile(VALID_FILENAME_PATTERN, re.IGNORECASE)

    monkeypatch.setattr(web_routes, "update_log", lambda _inst, msg: logs.append(msg))
    monkeypatch.setattr(web_routes, "notify_web", lambda *args, **kwargs: None)
    monkeypatch.setattr(app_globals, "cancel_scrape", False)
    monkeypatch.setattr(app_globals, "main_bar", {})

    def run(zip_name, files, resolver=None, filters=None, plex_title="", plex_year=None):
        zip_path = tmp_path / zip_name
        with zipfile.ZipFile(zip_path, "w") as zf:
            for name, content in files.items():
                zf.writestr(name, content)

        default_resolver = lambda title, year, kind: (
            MediaType.TV_SHOW.value if kind == MediaType.TV_SHOW.value else MediaType.MOVIE.value,
            100,
            title,
            year,
        )
        plex = _StubPlex(resolver or default_resolver)
        monkeypatch.setattr(app_globals, "plex", plex)

        result = web_routes.extract_and_list_zip(
            Instance(broadcast=True),
            zip_path=str(zip_path),
            extract_dir=str(extract_dir),
            filename_pattern=pattern,
            filters=filters or [],
            plex_title=plex_title,
            plex_year=plex_year,
        )
        return result, plex, logs

    return run


@pytest.mark.unit
@pytest.mark.parametrize(
    "zip_name, expected_source, expected_title, expected_author",
    [
        ("Alien set by Alice - 12345.zip", ScraperSource.THEPOSTERDB.value, "Alien", "Alice"),
        ("Severance [Bob].zip", ScraperSource.MEDIUX.value, "Severance", "Bob"),
        ("Star Wars Boxset [Bob].zip", ScraperSource.MEDIUX.value, "Star Wars", "Bob"),
        ("Dune · Set #42 [Carol].zip", ScraperSource.MEDIUX.value, "Dune", "Carol"),
        ("Dune • Set #99 [Carol].zip", ScraperSource.MEDIUX.value, "Dune", "Carol"),
        ("Dune Set [Carol].zip", ScraperSource.MEDIUX.value, "Dune", "Carol"),
        ("custom_archive.zip", None, "", ""),
    ],
)
def test_detects_source_title_and_author_from_zip_name(env, zip_name, expected_source, expected_title, expected_author):
    (_, _, zip_title, zip_author, zip_source), _, _ = env(zip_name, {})

    assert zip_source == expected_source
    assert zip_title == expected_title
    assert zip_author == expected_author


@pytest.mark.unit
def test_rejects_legacy_mediux_zip_with_source_txt(env):
    (final_artwork, skipped, _, _, _), plex, logs = env(
        "Show [Bob].zip",
        {
            "source.txt": b"Title: Show\n",
            "Show (2024).jpg": b"img",
        },
    )

    assert final_artwork is None
    assert skipped == 0
    assert plex.calls == []
    assert any("Legacy Mediux ZIP files are no longer supported" in msg for msg in logs)


@pytest.mark.unit
def test_collection_does_not_hijack_same_named_movie(env):
    def resolver(title, year, kind):
        if title == "Star Wars" and year == 1977:
            return MediaType.MOVIE.value, 11, "Star Wars", 1977
        return "unavailable", None, None, None

    (final_artwork, _, _, author, source), plex, _ = env(
        "Star Wars Boxset [Bob].zip",
        {
            "Star Wars.jpg": b"collection-img",
            "Star Wars (1977).jpg": b"movie-img",
        },
        resolver=resolver,
    )

    col_key = ("Star Wars", author, source)
    movie_key = ("Star Wars", 1977, 11, author, source)
    assert col_key in final_artwork[MediaType.COLLECTION.value]
    assert movie_key in final_artwork[MediaType.MOVIE.value]
    assert final_artwork[MediaType.COLLECTION.value][col_key][0]["file_type"] == FileType.COLLECTION_POSTER.value
    assert final_artwork[MediaType.MOVIE.value][movie_key][0]["file_type"] == FileType.MOVIE_POSTER.value
    assert plex.calls == [("Star Wars", 1977, None)]


@pytest.mark.unit
def test_colliding_item_keys_merge_instead_of_overwriting(env):
    def resolver(title, year, kind):
        # Both (2023) and (2024) resolve to the same canonical Plex movie
        if title == "Dune":
            return MediaType.MOVIE.value, 438631, "Dune", 2023
        return "unavailable", None, None, None

    (final_artwork, skipped, _, author, source), plex, _ = env(
        "Dune [Alice].zip",
        {
            "Dune (2023).jpg": b"poster-bytes",
            "Dune (2024) - Backdrop.jpg": b"backdrop-bytes",
        },
        resolver=resolver,
    )

    movie_key = ("Dune", 2023, 438631, author, source)
    assets = final_artwork[MediaType.MOVIE.value][movie_key]
    assert skipped == 0
    assert len(plex.calls) == 2
    assert {a["file_type"] for a in assets} == {FileType.MOVIE_POSTER.value, FileType.BACKGROUND.value}


@pytest.mark.unit
def test_tv_show_markers_send_tv_show_kind_hint(env):
    def resolver(title, year, kind):
        if title == "Run" and kind == MediaType.TV_SHOW.value:
            return MediaType.TV_SHOW.value, 999, "Run", 2020
        return "unavailable", None, None, None

    (final_artwork, _, _, author, source), plex, _ = env(
        "Run [Alice].zip",
        {
            "Run (2020).jpg": b"show-poster",
            "Run (2020) - Season 01.jpg": b"s1-cover",
            "Run (2020) - Season 00 - Backdrop.jpg": b"specials-bg",
            "Run (2020) - S01E01.jpg": b"ep1-card",
        },
        resolver=resolver,
    )

    show_key = ("Run", 2020, 999, author, source)
    assert plex.calls == [("Run", 2020, MediaType.TV_SHOW.value)]
    assets = final_artwork[MediaType.TV_SHOW.value][show_key]
    assert [a["file_type"] for a in assets] == [
        FileType.SHOW_COVER.value,
        FileType.SEASON_COVER.value,
        FileType.BACKGROUND.value,
        FileType.TITLE_CARD.value,
    ]
    assert assets[0]["season"] == "Cover"
    assert assets[1]["season"] == 1 and assets[1]["episode"] == "Cover"
    assert assets[2]["season"] == 0 and assets[2]["episode"] == "Backdrop"
    assert assets[3]["season"] == 1 and assets[3]["episode"] == 1


@pytest.mark.unit
def test_filters_and_unsupported_thumb_are_excluded(env):
    def resolver(title, year, kind):
        return MediaType.MOVIE.value, 550, "Fight Club", 1999

    (final_artwork, skipped, _, author, source), _, logs = env(
        "Fight Club [Alice].zip",
        {
            "Fight Club (1999).jpg": b"poster",
            "Fight Club (1999) - Backdrop.jpg": b"bg",
            "Fight Club (1999) - Thumb.jpg": b"thumb",
            ".hidden.jpg": b"hidden",
            "notes.txt": b"ignore me",
            "subfolder/": b"",
        },
        resolver=resolver,
        filters=[FileType.MOVIE_POSTER.value],
    )

    movie_key = ("Fight Club", 1999, 550, author, source)
    assets = final_artwork[MediaType.MOVIE.value][movie_key]
    assert [a["file_type"] for a in assets] == [FileType.MOVIE_POSTER.value]
    assert skipped == 1  # Backdrop filtered out; Thumb skipped as unsupported
    assert any("unsupported asset type 'thumb'" in msg for msg in logs)


@pytest.mark.unit
def test_plex_overrides_and_error_handling(env):
    def resolver(title, year, kind):
        if title == "Override Show" and year == 2025:
            return "Error", None, None, None
        return "unavailable", None, None, None

    (final_artwork, skipped, _, _, _), plex, logs = env(
        "Orig [Alice].zip",
        {"Orig (2024).jpg": b"poster"},
        resolver=resolver,
        plex_title="Override Show",
        plex_year=2025,
    )

    assert plex.calls == [("Override Show", 2025, None)]
    assert skipped == 0
    assert final_artwork[MediaType.MOVIE.value] == {}
    assert final_artwork[MediaType.TV_SHOW.value] == {}
    assert any("Error searching Plex" in msg for msg in logs)
