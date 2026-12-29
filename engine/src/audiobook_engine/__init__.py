"""Audiobook Studio engine.

Privacy: the engine sends no telemetry of its own, and the libraries it uses are told not to either. The only
network use is an explicit download (models, reference voices, the installer); see PRIVACY.md.
"""

import os

# What this engine can do, as one number the app compares with the minimum it needs (AppModel.requiredEngineAPI).
# Raise it whenever the app starts using a new command or option, so an older engine is spotted and updated.
#   1: before this number existed (engines that do not report it)
#   2: voice clean-up (voices add --isolate/--enhance, models voice-isolation/voice-enhancer) and voices replace
#   3: the larger reference-voice library (36 French narrators, ~30 for most languages) and partial downloads
#      (`source_bytes`): an older engine would keep showing the old, short voice list
#   4: ZONOS3-Mini (default narrator), VoxCPM2 (studio cloning) and the Qwen3-ASR quality check
#   5: faster narration, sentence fixes, pronunciations and models kept in the app's own folder
#   6: no made-up words after short titles: an older engine would keep adding them
API_VERSION = 6

# Hugging Face's download library sends anonymous usage information unless told otherwise; DO_NOT_TRACK is the
# cross-tool convention. setdefault: a person who set these on purpose keeps their choice.
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("DO_NOT_TRACK", "1")

# Models live in the app's own folder, not in the shared Hugging Face cache: disk clean-up tools empty that cache
# because "it can be downloaded again", which silently removed every voice. Set before huggingface_hub is imported
# (it reads the variable once). Someone who chose a cache location on purpose keeps it.
if not any(os.environ.get(k) for k in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "HF_HOME")):
    from .paths import models_path

    os.environ["HF_HUB_CACHE"] = str(models_path())


def hello() -> str:
    return "Hello from audiobook-engine!"
