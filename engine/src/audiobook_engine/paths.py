"""Where the engine keeps jobs, caches and measurements."""

from __future__ import annotations

import os
from pathlib import Path


def _home_path() -> Path:
    base = os.environ.get("AUDIOBOOK_STUDIO_HOME")
    # Absolute: job folders are handed to ffmpeg and to detached children, which must not
    # depend on the current directory.
    return Path(base).expanduser().absolute() if base else Path.home() / "Library" / "Application Support" / "AudiobookStudio"


def home() -> Path:
    p = _home_path()
    p.mkdir(parents=True, exist_ok=True)
    return p


def models_path() -> Path:
    """Where downloaded models go (not created here: this runs when the package is imported)."""
    return _home_path() / "models"


def jobs_dir() -> Path:
    p = home() / "jobs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def perf_file() -> Path:
    return home() / "perf.json"
