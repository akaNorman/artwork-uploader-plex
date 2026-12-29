"""Unit tests for MediUX and TPDb filename parsing in parse_title."""

import pytest

from core.enums import FileType, MediaType
from processors.media_metadata import parse_title


@pytest.mark.unit
def test_movie_or_show_poster_with_year():
    result = parse_title("Inception (2010)")

    assert result == {
        "media": "Unknown",
        "title": "Inception",
        "year": 2010,
        "season": None,
        "episode": None,
        "file_type": FileType.POSTER.value,
        "author": None,
    }


@pytest.mark.unit
@pytest.mark.parametrize(
    "stem, expected_title, expected_year",
    [
        ("Birdman (or The Unexpected Virtue of Ignorance) (2014)", "Birdman (or The Unexpected Virtue of Ignorance)", 2014),
        ("2001 A Space Odyssey (1968)", "2001 A Space Odyssey", 1968),
        ("Dune (2021)   ", "Dune", 2021),
    ],
)
def test_poster_handles_special_titles_and_trailing_space(stem, expected_title, expected_year):
    result = parse_title(stem)

    assert result["media"] == "Unknown"
    assert result["title"] == expected_title
    assert result["year"] == expected_year
    assert result["file_type"] == FileType.POSTER.value


@pytest.mark.unit
@pytest.mark.parametrize(
    "stem, expected_season, expected_episode",
    [
        ("Breaking Bad (2008) - S01E05", 1, 5),
        ("Breaking Bad (2008) - S02 E13", 2, 13),
        ("Breaking Bad (2008) - s00e01", 0, 1),
    ],
)
def test_episode_title_card(stem, expected_season, expected_episode):
    result = parse_title(stem)

    assert result["media"] == MediaType.TV_SHOW.value
    assert result["title"] == "Breaking Bad"
    assert result["year"] == 2008
    assert result["season"] == expected_season
    assert result["episode"] == expected_episode
    assert result["file_type"] == FileType.TITLE_CARD.value


@pytest.mark.unit
@pytest.mark.parametrize(
    "stem, expected_season",
    [
        ("Severance (2022) - Season 01", 1),
        ("Severance (2022) - Season 2", 2),
        ("Severance (2022) - Season 00", 0),
    ],
)
def test_season_cover(stem, expected_season):
    result = parse_title(stem)

    assert result["media"] == MediaType.TV_SHOW.value
    assert result["title"] == "Severance"
    assert result["year"] == 2022
    assert result["season"] == expected_season
    assert result["episode"] == "Cover"
    assert result["file_type"] == FileType.SEASON_COVER.value


@pytest.mark.unit
@pytest.mark.parametrize(
    "stem, expected_season",
    [
        ("Severance (2022) - Season 01 - Backdrop", 1),
        ("Severance (2022) - Season 00 - Backdrop", 0),
    ],
)
def test_season_backdrop_including_specials(stem, expected_season):
    result = parse_title(stem)

    assert result["media"] == MediaType.TV_SHOW.value
    assert result["title"] == "Severance"
    assert result["year"] == 2022
    assert result["season"] == expected_season
    assert result["episode"] == "Backdrop"
    assert result["file_type"] == FileType.BACKGROUND.value


@pytest.mark.unit
def test_tpdb_specials_cover():
    result = parse_title("Doctor Who (2005) - Specials")

    assert result["media"] == MediaType.TV_SHOW.value
    assert result["title"] == "Doctor Who"
    assert result["year"] == 2005
    assert result["season"] == 0
    assert result["episode"] == "Cover"
    assert result["file_type"] == FileType.SEASON_COVER.value


@pytest.mark.unit
@pytest.mark.parametrize(
    "suffix, expected_file_type, expected_season",
    [
        ("Backdrop", FileType.BACKGROUND.value, "Backdrop"),
        ("Logo", FileType.CLEAR_LOGO.value, "ClearLogo"),
        ("Square Art", FileType.SQUARE_ART.value, "SquareArt"),
        ("Thumb", "thumb", "Thumb"),
    ],
)
def test_mediux_suffixes_with_year(suffix, expected_file_type, expected_season):
    result = parse_title(f"Alien (1979) - {suffix}")

    assert result["media"] == "Unknown"
    assert result["title"] == "Alien"
    assert result["year"] == 1979
    assert result["season"] == expected_season
    assert result["episode"] is None
    assert result["file_type"] == expected_file_type


@pytest.mark.unit
@pytest.mark.parametrize(
    "suffix, expected_file_type, expected_season",
    [
        ("Backdrop", FileType.BACKGROUND.value, "Backdrop"),
        ("Logo", FileType.CLEAR_LOGO.value, "ClearLogo"),
        ("Square Art", FileType.SQUARE_ART.value, "SquareArt"),
    ],
)
def test_mediux_suffixes_without_year_are_collections(suffix, expected_file_type, expected_season):
    result = parse_title(f"Star Wars Collection - {suffix}")

    assert result["media"] == MediaType.COLLECTION.value
    assert result["title"] == "Star Wars Collection"
    assert result["year"] is None
    assert result["season"] == expected_season
    assert result["episode"] is None
    assert result["file_type"] == expected_file_type


@pytest.mark.unit
def test_collection_poster_without_year():
    result = parse_title("Star Wars Collection")

    assert result == {
        "media": MediaType.COLLECTION.value,
        "title": "Star Wars Collection",
        "year": None,
        "season": None,
        "episode": None,
        "file_type": FileType.COLLECTION_POSTER.value,
        "author": None,
    }


@pytest.mark.unit
def test_unrecognized_format_with_non_trailing_year():
    result = parse_title("Some Movie (2024) (Director's Cut)")

    assert result["media"] == "unable_to_parse"
