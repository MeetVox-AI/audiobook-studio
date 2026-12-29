"""The plan of a job, kept in its folder: enough to resume the job or mend one sentence later.

A job used to be described only by its command line. Running that again needs the same book file at the same
place and the same reference clip; if either changed, the job became a different one and started over. The plan
holds the text exactly as it is narrated, the book's details and cover, and a copy of the reference clip.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import asdict
from pathlib import Path

from .audio.stitch import Pacing
from .models import Book, Cover
from .textproc.normalize import Rules
from .textproc.segment import Chunk
from .tts import VoiceChoice

PLAN = "plan.json"
VERSION = 1


class PlanMissing(RuntimeError):
    def __init__(self):
        super().__init__("This audiobook was made by an earlier version, which did not keep its text. "
                         "Convert the book again (finished narration is reused) to correct sentences.")


def _write(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def read(job_dir: Path) -> dict | None:
    try:
        data = json.loads((job_dir / PLAN).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("version") == VERSION else None


def save(job_dir: Path, prep, book_path: Path) -> None:
    """Write the plan of `prep` (pipeline.Prepared). Corrections made to the same job earlier are kept."""
    before = read(job_dir)
    edits = before.get("edits", {}) if before and before.get("job_id") == prep.job_id else {}
    for p in prep.plans:
        for c in p.chunks:
            text = edits.get(f"{p.index}-{c.index}")
            if text:
                c.text = text
    voice = prep.opts.voice
    clip = None
    if voice.ref_audio:
        source = Path(voice.ref_audio)
        clip = job_dir / "voice" / source.name  # the name is the voice's label
        if source.absolute() != clip.absolute():
            clip.parent.mkdir(exist_ok=True)
            shutil.copyfile(source, clip)
    cover = None
    if prep.book.cover:
        cover = {"media_type": prep.book.cover.media_type, "source": prep.book.cover.source, "file": "cover.source"}
        (job_dir / cover["file"]).write_bytes(prep.book.cover.data)
    o = prep.opts
    _write(job_dir / PLAN, json.dumps({
        "version": VERSION, "job_id": prep.job_id, "book_path": str(Path(book_path).absolute()), "lang": prep.lang,
        "sections": prep.sections, "edits": edits,
        "book": {"format": prep.book.format, "title": prep.book.title, "author": prep.book.author,
                 "language": prep.book.language, "language_source": prep.book.language_source,
                 "warnings": prep.book.warnings,
                 "metadata": json.loads(json.dumps(prep.book.metadata, default=str)), "cover": cover},
        "options": {"engine": o.engine, "speed": o.speed, "bitrate_k": o.bitrate_k, "intro": o.intro,
                    "keep_work": o.keep_work, "verify": o.verify, "pacing": o.pacing.to_json(),
                    "out_dir": str(Path(o.out_dir).expanduser().absolute() if o.out_dir
                                   else Path(book_path).absolute().parent),
                    "rules": [list(r) for r in o.rules.replacements] if o.rules else None,
                    "voice": {"preset": voice.preset, "ref_audio": str(clip.relative_to(job_dir)) if clip else None,
                              "ref_text": voice.ref_text}},
        "plans": [{"index": p.index, "title": p.title, "chunks": [asdict(c) for c in p.chunks]} for p in prep.plans],
    }, ensure_ascii=False))


def load(job_dir: Path):
    """(pipeline.Prepared, book path) of the job. Raises PlanMissing for jobs made before plans were kept."""
    from .pipeline import ConvertOptions, Prepared, SectionPlan

    d = read(job_dir)
    if d is None:
        raise PlanMissing()
    b, o, v = d["book"], d["options"], d["options"]["voice"]
    cover = None
    if b["cover"]:
        try:
            cover = Cover((job_dir / b["cover"]["file"]).read_bytes(), b["cover"]["media_type"], b["cover"]["source"])
        except OSError:
            pass  # the audiobook is made without it
    book = Book(d["book_path"], b["format"], b["title"], b["author"], b["language"], b["language_source"], [],
                cover, b["warnings"], b["metadata"])
    voice = VoiceChoice(v["preset"], str(job_dir / v["ref_audio"]) if v["ref_audio"] else None, v["ref_text"])
    out_dir = Path(o["out_dir"])
    opts = ConvertOptions(engine=o["engine"], voice=voice, lang=d["lang"], speed=o["speed"], sections=d["sections"],
                          out_dir=out_dir, bitrate_k=o["bitrate_k"], pacing=Pacing(**o["pacing"]), intro=o["intro"],
                          rules=Rules([tuple(r) for r in o["rules"]]) if o["rules"] else None,
                          keep_work=o["keep_work"], verify=o["verify"])
    plans = [SectionPlan(p["index"], p["title"], [Chunk(**c) for c in p["chunks"]]) for p in d["plans"]]
    return Prepared(book, d["lang"], d["sections"], plans, d["job_id"], opts), Path(d["book_path"])


def edit(job_dir: Path, section: int, chunk: int, text: str) -> None:
    """Change the text of one passage."""
    d = read(job_dir)
    if d is None:
        raise PlanMissing()
    for p in d["plans"]:
        for c in p["chunks"]:
            if p["index"] == section and c["index"] == chunk:
                if c["text"] != text:
                    c["text"] = text
                    d["edits"][f"{section}-{chunk}"] = text
                    _write(job_dir / PLAN, json.dumps(d, ensure_ascii=False))
                return
    raise KeyError(f"{section}-{chunk}")


def find(prep, section: int, chunk: int) -> Chunk | None:
    return next((c for p in prep.plans if p.index == section for c in p.chunks if c.index == chunk), None)


__all__ = ["PlanMissing", "edit", "find", "load", "read", "save"]
