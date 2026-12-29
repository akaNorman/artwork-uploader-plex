import re
from utils.notifications import debug_me
from core.enums import MediaType, FileType


def parse_show(media_title):
    title = media_title.split(" (")[0]
    year = None
    season = "Cover"

    try:
        year = int(media_title.split(" (")[1].split(")")[0])
    except (IndexError, ValueError):
        pass

    if " - " in media_title:
        split_season = media_title.split(" - ")[-1]
        if split_season == "Specials":
            season = 0
        elif "Season" in split_season:
            season = int(split_season.split(" ")[1])

    return title, season, year



# Rewrote to use a regex because it was not working for one movie with actual brackets in the title
# Birdman (or The Unexpected Virtue of Ignorance) (2014)

def parse_movie(movie_title):

    try:
        match = re.match(r'^(.*?)(?:\s*\((\d{4})\))?$', movie_title.strip())
        if match:
            title = match.group(1).strip()
            year = int(match.group(2)) if match.group(2) else None
            return title, year
    except (AttributeError, ValueError, TypeError) as e:
        debug_me(f"Couldn't match {movie_title}", "parse_movie")
        return None, None


def parse_title(title: str):
    # Strip any trailing spaces before the extension
    title = re.sub(r"\s+\.", ".", title).strip()

    # Helper to split "Title (YYYY)" in ("Title", YYYY, has_year)
    def split_title_year(title_to_split: str) -> tuple[str, int | None, bool]:
        match = re.match(r"^(?P<title>.+)\s+\((?P<year>\d{4})\)$", title_to_split.strip())
        if match:
            return match.group("title").strip(), int(match.group("year")), True
        return title_to_split.strip(), None, False

    # Match episode title cards by the SXX EYY pattern
    episode_match = re.match(r"^(?P<title_with_year>.+?)\s+-\s+S(?P<season>\d+)\s*E(?P<episode>\d+)$", title, re.IGNORECASE)
    if episode_match:
        title_with_year = episode_match.group("title_with_year")
        title_only, year, _ = split_title_year(title_with_year)
        artwork = {
            "media": MediaType.TV_SHOW.value,
            "title": title_only,
            "year": year,
            "season": int(episode_match.group("season")),
            "episode": int(episode_match.group("episode")),
            "file_type": FileType.TITLE_CARD.value,
            "author": None,
        }
        debug_me(f"Matched '{title}' as TV Show Title Card for '{title_with_year}' S{artwork['season']}E{artwork['episode']}")
        return artwork

    # Match season backdrops by the Season XX - Backdrop pattern
    season_bg_match = re.match(r"^(?P<title_with_year>.+?)\s+-\s+Season\s+(?P<season>\d+)\s+-\s+Backdrop$", title, re.IGNORECASE)
    if season_bg_match:
        title_with_year = season_bg_match.group("title_with_year")
        title_only, year, _ = split_title_year(title_with_year)
        artwork = {
            "media": MediaType.TV_SHOW.value,
            "title": title_only,
            "year": year,
            "season": int(season_bg_match.group("season")),
            "episode": "Backdrop",
            "file_type": FileType.BACKGROUND.value,
            "author": None,
        }
        debug_me(f"Matched '{title}' as TV Show Season Backdrop for '{title_with_year}' Season {artwork['season']}")
        return artwork

    # If not a backdrop, everything matching the Season XX will be a season cover
    season_match = re.match(r"^(?P<title_with_year>.+?)\s+-\s+Season\s+(?P<season>\d+)$", title, re.IGNORECASE)
    if season_match:
        title_with_year = season_match.group("title_with_year")
        title_only, year, _ = split_title_year(title_with_year)
        artwork = {
            "media": MediaType.TV_SHOW.value,
            "title": title_only,
            "year": year,
            "season": int(season_match.group("season")),
            "episode": "Cover",
            "file_type": FileType.SEASON_COVER.value,
            "author": None,
        }
        debug_me(f"Matched '{title}' as TV Show Season Cover for '{title_with_year}' Season {artwork['season']}")
        return artwork

    # TPDb names S00 as Specials
    specials_match = re.match(r"^(?P<title_with_year>.+?)\s+-\s+Specials$", title, re.IGNORECASE)
    if specials_match:
        title_with_year = specials_match.group("title_with_year")
        title_only, year, _ = split_title_year(title_with_year)
        artwork = {
            "media": MediaType.TV_SHOW.value,
            "title": title_only,
            "year": year,
            "season": 0,
            "episode": "Cover",
            "file_type": FileType.SEASON_COVER.value,
            "author": None,
        }
        debug_me(f"Matched '{title}' as TV Show Specials Cover for '{title_with_year}'")
        return artwork

    # Match by Mediux file suffix for non-poster assets
    suffix_match = re.match(r"^(?P<title_with_year>.+?)\s+-\s+(?P<suffix>Backdrop|Logo|Square Art|Thumb)$", title, re.IGNORECASE)
    if suffix_match:
        title_with_year = suffix_match.group("title_with_year")
        suffix = suffix_match.group("suffix")
        title_only, year, has_year = split_title_year(title_with_year)

        suffix_map = {
            "backdrop": (FileType.BACKGROUND.value, "Backdrop"),
            "logo": (FileType.CLEAR_LOGO.value, "ClearLogo"),
            "square art": (FileType.SQUARE_ART.value, "SquareArt"),
            "thumb": ("thumb", "Thumb"),  # Skip/handle Thumb if you don't use it separately
        }
        file_type, season_label = suffix_map[suffix.lower()]
        media = "Unknown" if has_year else MediaType.COLLECTION.value

        artwork = {
            "media": media,
            "title": title_only,
            "year": year,
            "season": season_label,
            "episode": None,
            "file_type": file_type,
            "author": None,
        }
        debug_me(f"Matched '{title}' as Movie or TV Show {file_type} for '{title_with_year}'")
        return artwork

    # If we get to this point, it's either a movie or TV show poster (if it has a year)
    movie_or_show_match = re.match(r"^(?P<title>.+)\s+\((?P<year>\d{4})\)$", title, re.IGNORECASE)
    if movie_or_show_match:
        title_only = movie_or_show_match.group("title").strip()
        year = int(movie_or_show_match.group("year"))
        artwork = {
            "media": "Unknown",
            "title": title_only,
            "year": year,
            "season": None,
            "episode": None,
            "file_type": FileType.POSTER.value,
            "author": None,
        }
        debug_me(f"Matched '{title}' as Movie or TV Show poster for '{title_only} ({year})'")
        return artwork

    # If it doesn't have a year, it's a collection poster
    collection_match = re.match(r"^(?!.*\(\d{4}\))(?P<title>.+)$", title, re.IGNORECASE)
    if collection_match:
        title_only = collection_match.group("title").strip()
        artwork = {
            "media": MediaType.COLLECTION.value,
            "title": title_only,
            "year": None,
            "season": None,
            "episode": None,
            "file_type": FileType.COLLECTION_POSTER.value,
            "author": None,
        }
        debug_me(f"Matched '{title}' as Collection poster for '{title_only}'")
        return artwork

    return {"media": "unable_to_parse", "message": "The title format is unrecognized."}




