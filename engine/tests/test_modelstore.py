"""Where models are stored, and carrying them over from the shared Hugging Face cache. No network."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from audiobook_engine import modelstore

REV = "a" * 40


def fake_model(root, repo, files=("config.json", "model.safetensors")):
    d = root / ("models--" + repo.replace("/", "--"))
    (d / "refs").mkdir(parents=True)
    (d / "refs" / "main").write_text(REV)
    (d / "blobs").mkdir()
    snap = d / "snapshots" / REV
    snap.mkdir(parents=True)
    for i, f in enumerate(files):
        (d / "blobs" / f"{i:064x}").write_bytes(b"x" * 1000)
        (snap / f).symlink_to(f"../../blobs/{i:064x}")
    return d


@pytest.fixture
def caches(tmp_path, monkeypatch):
    from huggingface_hub import constants

    own, shared = tmp_path / "own", tmp_path / "shared"
    shared.mkdir()
    monkeypatch.setattr(constants, "HF_HUB_CACHE", str(own))
    monkeypatch.setattr(modelstore, "shared_cache_dir", lambda: shared)
    return own, shared


def repo_of(engine_id):
    return modelstore.assets(engine_id)[0].repo


def test_a_model_in_the_shared_cache_is_carried_over_and_survives_the_cache_being_emptied(caches):
    import shutil

    own, shared = caches
    fake_model(shared, repo_of("fish"))
    assert modelstore.status("fish")["installed"]
    shutil.rmtree(shared)
    st = modelstore.status("fish")
    assert st["installed"] and st["parts"][0]["bytes"] == 2000
    assert st["parts"][0]["path"].startswith(str(own))
    assert not list(own.glob(".adopting-*"))


def test_a_shared_model_whose_files_were_cleaned_away_is_not_installed(caches):
    own, shared = caches
    d = fake_model(shared, repo_of("fish"))
    for b in (d / "blobs").iterdir():
        b.unlink()
    assert not modelstore.status("fish")["installed"]
    assert not (own / d.name).exists()


def test_a_model_cleaned_away_in_the_own_folder_is_reported_missing(caches):
    own, _ = caches
    d = fake_model(own, repo_of("fish"))
    assert modelstore.status("fish")["installed"]
    next((d / "blobs").iterdir()).unlink()
    assert not modelstore.status("fish")["installed"]


def test_a_removed_model_does_not_come_back_from_the_shared_cache(caches):
    own, shared = caches
    fake_model(shared, repo_of("fish"))
    assert modelstore.status("fish")["installed"]
    assert modelstore.remove("fish", dry_run=True)["installed"]
    r = modelstore.remove("fish")
    assert r["removed"] and not r["installed"]
    assert not modelstore.status("fish")["installed"]


@pytest.mark.parametrize("chosen", [None, "/tmp/chosen-cache"])
def test_models_go_to_the_app_folder_unless_a_cache_was_chosen(tmp_path, chosen):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HF_", "HUGGINGFACE"))}
    env["AUDIOBOOK_STUDIO_HOME"] = str(tmp_path)
    if chosen:
        env["HF_HUB_CACHE"] = chosen
    code = "from audiobook_engine import modelstore as m; print(m.cache_dir(), m.shared_cache_dir())"
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True).stdout.split()
    assert out == [chosen or str(tmp_path / "models"), "None"]
