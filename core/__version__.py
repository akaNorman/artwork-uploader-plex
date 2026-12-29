"""
Version information for Artwork Curator.

This module provides version metadata for the application.
Import version information from here rather than hardcoding it elsewhere.
"""

__version__ = "1.7.7"
__version_info__ = (1, 7, 7, "patch")
__author__ = "nakedroboticcore"
__license__ = "MIT"
__url__ = "https://github.com/nakedroboticcore/artwork-curator"
__description__ = "A tool to curate your Plex server's movie and TV artwork with sets and collections from Mediux and ThePosterDB."


def get_version_string() -> str:
    """
    Get formatted version string for display.

    Returns:
        Formatted version string (e.g., "Artwork Curator v2.0.0-beta")
    """
    return f"Artwork Curator v{__version__}"


def get_version_tuple() -> tuple:
    """
    Get version as a tuple for comparison.

    Returns:
        Version tuple (major, minor, patch, pre-release)
    """
    return __version_info__
