"""Resolve TrackWorm's local settings, cached data and project library."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys

DATABASE = ".trackworm-projects.sqlite3"
LEGACY_DATABASE = ".trackworkbench-projects.sqlite3"


def configured(name, legacy_name, default=None):
    return os.environ.get(f"TRACKWORM_{name}", os.environ.get(legacy_name, default))


def _has_data(path):
    if not path.is_dir():
        return False
    for item in path.iterdir():
        if item.name.casefold() in {"desktop.ini", ".ds_store"}:
            continue
        if item.is_file() or (item.is_dir() and next(item.iterdir(), None) is not None):
            return True
    return False


def _directory(current, previous):
    # An empty folder made by an installer should never mask a populated legacy library.
    if _has_data(current) or not _has_data(previous):
        return current
    return previous


def studio_data():
    custom = configured("STUDIO_DATA", "TRACKWORKBENCH_STUDIO_DATA")
    if custom:
        return Path(custom)
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share")
    existing = _directory(local / "TrackWorm", local / "TrackWorkbench")
    if sys.platform == "darwin" and not os.environ.get("LOCALAPPDATA"):
        return _directory(Path.home() / "Library/Application Support/TrackWorm", existing)
    return existing


def projects_directory(documents):
    custom = configured("OUTPUT", "TRACKWORKBENCH_OUTPUT")
    if custom:
        return Path(custom)
    current = documents / "TrackWorm/Projects"
    previous = documents / "TrackWorkbench/Projects"
    if not previous.is_dir() or _has_projects(current) or not _has_projects(previous):
        return current
    return previous


def _has_projects(directory):
    if not directory.is_dir():
        return False
    for name in (DATABASE, LEGACY_DATABASE):
        database = directory / name
        if not database.is_file():
            continue
        try:
            with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                if db.execute("SELECT 1 FROM projects LIMIT 1").fetchone():
                    return True
        except sqlite3.Error:
            # Keep an occupied or unreadable catalog visible, so the normal opener can report the error.
            return True
    # Early releases discovered completed project folders before creating a catalog.
    return next(directory.glob("[0-9a-f]*/*.twproj"), None) is not None


def default_cache():
    if os.environ.get("LOCALAPPDATA") or configured("STUDIO_DATA", "TRACKWORKBENCH_STUDIO_DATA"):
        return studio_data() / "cache"
    parent = Path.home() / ".cache"
    existing = _directory(parent / "trackworm", parent / "trackworkbench")
    if sys.platform == "darwin":
        return _directory(studio_data() / "cache", existing)
    return existing
