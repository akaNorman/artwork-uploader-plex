import pytest
from unittest.mock import MagicMock, patch

from core.constants import MEDIUX_IMG_BASE_URL, MEDIUX_IMG_JPEG_URL, PLEX_MAX_API_UPLOAD_SIZE
from scrapers.mediux_scraper import MediuxScraper


@pytest.fixture
def make_scraper():
    def _factory(
        original_quality: bool = True,
        quality_fallback: bool = True,
        plex_local_assets: bool = False,
    ):
        with patch("scrapers.mediux_scraper.Config") as mock_config_cls:
            mock_config = mock_config_cls.return_value
            mock_config.mediux_original_quality = original_quality
            mock_config.mediux_quality_fallback = quality_fallback
            mock_config.plex_local_assets = plex_local_assets
            scraper = MediuxScraper("https://mediux.io/sets/12345", callbacks=MagicMock())
            return scraper
    return _factory


@pytest.mark.parametrize(
    "original_quality, quality_fallback, plex_local_assets, file_size, force_original, expected_base, expected_ext",
    [
        # Original quality enabled, under/at 10 MB limit -> original
        (True, True, False, 5 * 1024 * 1024, False, MEDIUX_IMG_BASE_URL, "png"),
        (True, True, False, PLEX_MAX_API_UPLOAD_SIZE, False, MEDIUX_IMG_BASE_URL, "png"),
        # Original quality enabled, over 10 MB limit, fallback enabled, not local -> JPEG
        (True, True, False, PLEX_MAX_API_UPLOAD_SIZE + 1, False, MEDIUX_IMG_JPEG_URL, "jpg"),
        # Original quality enabled, over 10 MB limit, fallback enabled, local assets enabled -> original
        (True, True, True, PLEX_MAX_API_UPLOAD_SIZE + 1, False, MEDIUX_IMG_BASE_URL, "png"),
        # Original quality enabled, over 10 MB limit, fallback disabled -> original
        (True, False, False, PLEX_MAX_API_UPLOAD_SIZE + 1, False, MEDIUX_IMG_BASE_URL, "png"),
        # Original quality disabled -> always JPEG regardless of size, fallback, or local assets
        (False, True, False, 1 * 1024 * 1024, False, MEDIUX_IMG_JPEG_URL, "jpg"),
        (False, True, True, PLEX_MAX_API_UPLOAD_SIZE + 1, False, MEDIUX_IMG_JPEG_URL, "jpg"),
        (False, False, False, PLEX_MAX_API_UPLOAD_SIZE + 1, False, MEDIUX_IMG_JPEG_URL, "jpg"),
        # force_original=True (clear logo) overrides quality, fallback, and local_assets settings
        (False, True, False, PLEX_MAX_API_UPLOAD_SIZE + 1, True, MEDIUX_IMG_BASE_URL, "png"),
        (True, True, False, PLEX_MAX_API_UPLOAD_SIZE + 1, True, MEDIUX_IMG_BASE_URL, "png"),
        # Missing / None fileSize should safely return original without raising TypeError
        (True, True, False, None, False, MEDIUX_IMG_BASE_URL, "png"),
    ],
)
def test_build_asset_url_quality_decisions(
    make_scraper,
    original_quality,
    quality_fallback,
    plex_local_assets,
    file_size,
    force_original,
    expected_base,
    expected_ext,
):
    scraper = make_scraper(
        original_quality=original_quality,
        quality_fallback=quality_fallback,
        plex_local_assets=plex_local_assets,
    )
    asset = {
        "id": "abc-123",
        "extension": "png",
    }
    if file_size is not None:
        asset["fileSize"] = file_size

    url = scraper._build_asset_url(asset, force_original=force_original)

    assert url == f"{expected_base}/abc-123.{expected_ext}"