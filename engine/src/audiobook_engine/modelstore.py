"""Install, inspect and remove local model files (a Hugging Face cache in the app's own folder).

Versions before 0.5 used the shared cache in ~/.cache/huggingface. A complete model found there is carried over
the first time it is looked for (`adopt`): an APFS clone, which takes no extra space.

Downloads happen only here, never during a conversion: conversions run with
HF_HUB_OFFLINE=1 so a missing file is an explicit error, not a silent download.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .tts import specs


@dataclass
class Asset:
    repo: str
    patterns: list[str] | None   # None = whole repository
    purpose: str


QA_ID = "whisper"  # speech-to-text model used for quality checks and transcribing reference clips
ASR_ID = "qwen3-asr"  # multilingual speech check; Whisper stays for English and French (calibrated there)
ISOLATION_ID = "voice-isolation"  # removes background noise and music from a reference clip ("Add My Voice")
ENHANCER_ID = "voice-enhancer"    # restores speech clarity of a reference clip

# Clean-up models for reference clips: display name, Hugging Face repo, files, approximate download, licence.
CLEANUP = {
    ISOLATION_ID: ("DeepFilterNet3 (voice isolation)", "mlx-community/DeepFilterNet-mlx", ["v3/*"], 0.0087, "MIT"),
    ENHANCER_ID: ("MossFormer2-SE 48 kHz (voice enhancer)", "starkdmi/MossFormer2-SE-fp16", None, 0.1107, "Apache-2.0"),
}


def all_ids() -> list[str]:
    return [*specs(), QA_ID, ASR_ID, *CLEANUP]


def assets(engine_id: str) -> list[Asset]:
    if engine_id == QA_ID:
        from .qa.verify import WHISPER

        return [Asset(WHISPER, None, "speech-to-text for quality checks")]
    if engine_id == ASR_ID:
        from .qa.verify import QWEN3_ASR

        return [Asset(QWEN3_ASR, None, "multilingual speech-to-text for quality checks")]
    if engine_id in CLEANUP:
        _, repo, patterns, _, _ = CLEANUP[engine_id]
        purpose = ("removes background noise and music from your own voice recordings" if engine_id == ISOLATION_ID
                   else "restores clear speech in your own voice recordings")
        return [Asset(repo, patterns, purpose)]
    spec = specs()[engine_id]
    if engine_id == "kokoro":
        return [Asset(spec.checkpoint, ["*.json", "*.safetensors", "voices/*.safetensors"], "model + 54 voices")]
    if engine_id == "qwen3":
        from .tts.qwen3 import BASE, CUSTOM

        return [Asset(CUSTOM, None, "preset voices (CustomVoice)"), Asset(BASE, None, "voice cloning (Base)")]
    return [Asset(spec.checkpoint, None, "model")]


def cache_dir() -> Path:
    from huggingface_hub import constants

    return Path(constants.HF_HUB_CACHE)


def shared_cache_dir() -> Path | None:
    """The cache earlier versions used, or None when it is the one in use. A custom home (tests, a second
    installation) is on its own: it neither copies from nor deletes in the person's shared cache."""
    from huggingface_hub import constants

    if os.environ.get("AUDIOBOOK_STUDIO_HOME"):
        return None
    shared = Path(constants.default_cache_path)
    return None if shared == cache_dir() else shared


def _find(asset: Asset, root: Path) -> Path | None:
    from huggingface_hub import snapshot_download

    try:
        d = Path(snapshot_download(asset.repo, allow_patterns=asset.patterns, local_files_only=True, cache_dir=root))
    except Exception:
        return None
    # A clean-up tool can empty the blob store and leave the links: a dangling link is a missing model.
    return None if any(f.is_symlink() and not f.exists() for f in d.rglob("*")) else d


def adopt(asset: Asset) -> bool:
    """Carry a complete model over from the shared cache. False when there is nothing usable to carry over."""
    shared, own = shared_cache_dir(), cache_dir()
    name = "models--" + asset.repo.replace("/", "--")
    if shared is None or not (shared / name / "snapshots").is_dir() or _find(asset, shared) is None:
        return False
    own.mkdir(parents=True, exist_ok=True)
    src, tmp = shared / name, own / f".adopting-{os.getpid()}-{name}"
    try:
        tmp.mkdir()
        # -c clones (no space used), -L turns links into files so the copy does not depend on the shared cache.
        # Another disk cannot clone: only copy when it fits.
        if src.stat().st_dev != own.stat().st_dev and shutil.disk_usage(own).free < _size(src) + 1e9:
            return False
        parts = [str(src / p) for p in ("refs", "snapshots") if (src / p).exists()]
        if subprocess.run(["/bin/cp", "-cRL", *parts, str(tmp)], capture_output=True).returncode != 0:
            return False
        if (own / name).exists():
            shutil.rmtree(own / name)  # what is there is incomplete (the caller looked first)
        os.replace(tmp, own / name)
        return True
    except OSError:
        return False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def adopt_all() -> None:
    """Before a conversion: the libraries only look in cache_dir()."""
    for engine_id in all_ids():
        for a in assets(engine_id):
            _local_dir(a)


def _local_dir(asset: Asset) -> Path | None:
    found = _find(asset, cache_dir())
    if found is None and adopt(asset):
        found = _find(asset, cache_dir())
    return found


def _size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def status(engine_id: str) -> dict:
    if engine_id == QA_ID:
        a = assets(QA_ID)[0]
        d = _local_dir(a)
        return {"engine": QA_ID, "name": "Whisper large-v3-turbo (quality checks)", "installed": d is not None,
                "download_gb": 1.6, "license": "MIT", "noncommercial": False,
                "parts": [{"repo": a.repo, "purpose": a.purpose, "installed": d is not None,
                           "bytes": _size(d) if d else 0, "path": str(d) if d else None}]}
    if engine_id == ASR_ID:
        a = assets(ASR_ID)[0]
        d = _local_dir(a)
        return {"engine": ASR_ID, "name": "Qwen3-ASR 0.6B (quality checks)", "installed": d is not None,
                "download_gb": 1.0, "license": "Apache-2.0", "noncommercial": False,
                "parts": [{"repo": a.repo, "purpose": a.purpose, "installed": d is not None,
                           "bytes": _size(d) if d else 0, "path": str(d) if d else None}]}
    if engine_id in CLEANUP:
        name, _, _, gb, lic = CLEANUP[engine_id]
        a = assets(engine_id)[0]
        d = _local_dir(a)
        return {"engine": engine_id, "name": name, "installed": d is not None, "download_gb": gb, "license": lic,
                "noncommercial": False,
                "parts": [{"repo": a.repo, "purpose": a.purpose, "installed": d is not None,
                           "bytes": _size(d) if d else 0, "path": str(d) if d else None}]}
    spec = specs()[engine_id]
    parts = []
    for a in assets(engine_id):
        d = _local_dir(a)
        parts.append({"repo": a.repo, "purpose": a.purpose, "installed": d is not None,
                      "bytes": _size(d) if d else 0, "path": str(d) if d else None})
    installed = all(p["installed"] for p in parts)
    if installed and engine_id == "kokoro":
        voices_dir = Path(parts[0]["path"]) / "voices"
        missing = [v.id for v in spec.voices if not (voices_dir / f"{v.id}.safetensors").exists()]
        if missing:
            installed = False
            parts[0]["missing_voices"] = missing
    return {"engine": engine_id, "name": spec.name, "installed": installed, "download_gb": spec.download_gb,
            "license": spec.license, "noncommercial": spec.noncommercial, "parts": parts}


def download(engine_id: str, progress=None) -> dict:
    from huggingface_hub import snapshot_download

    for a in assets(engine_id):
        if progress:
            progress({"event": "download_start", "repo": a.repo, "purpose": a.purpose})
        snapshot_download(a.repo, allow_patterns=a.patterns)
        if progress:
            progress({"event": "download_done", "repo": a.repo})
    return status(engine_id)


def removal_plans(engine_id: str) -> list:
    """One plan per cache that holds the model: a copy left in the shared cache would only be carried over again.

    huggingface_hub >= 2 keeps file contents in a shared blob store; deleting a repo folder alone frees
    nothing. Its own delete strategy also sweeps the shared blobs, so always go through it."""
    from huggingface_hub import CacheNotFound, scan_cache_dir

    repos = {a.repo for a in assets(engine_id)}
    plans = []
    for root in (cache_dir(), shared_cache_dir()):
        if root is None:
            continue
        try:
            cache = scan_cache_dir(root)
        except CacheNotFound:
            continue  # no such cache: nothing is installed there, nothing to remove
        hashes = [rev.commit_hash for repo in cache.repos if repo.repo_id in repos for rev in repo.revisions]
        if hashes:
            plans.append(cache.delete_revisions(*hashes))
    return plans


def remove(engine_id: str, dry_run: bool = False) -> dict:
    plans = removal_plans(engine_id)
    if not plans:
        return {"engine": engine_id, "freed_bytes": 0, "removed": False}
    # Copies share their space on disk (clones), so the largest one is what is really freed.
    expected = max(p.expected_freed_size for p in plans)
    if not dry_run:
        for p in plans:
            p.execute()
    return {"engine": engine_id, "freed_bytes": expected, "removed": not dry_run, "installed": status(engine_id)["installed"]}
