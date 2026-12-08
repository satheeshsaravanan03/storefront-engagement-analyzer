"""
marks.py
========
Shop marks that belong to a VIDEO, not to one analysis job.

The browser fingerprints the file it was given (SHA-256 of its size and a few segments, see the frontend's
lib/videoMarks.ts) and asks for the marks saved under that fingerprint. They are stored as one JSON file per
fingerprint, in fractions of the frame (0..1), so they hold at any resolution. A re-encoded or edited copy of a
video has a different fingerprint and simply has no saved marks: the user draws them again.

Only fields the editor owns are kept: name, door, inside, front, interior. Everything is checked with
places.parse_places first, so a broken set of marks can never replace a good one. The file written before is
kept as <fingerprint>.prev.json, so a mistaken save can be undone by hand.
"""

import json
import re
import time
from pathlib import Path
from typing import Optional

import places

FINGERPRINT = re.compile(r"^[0-9a-f]{64}$")
SETTING_KEYS = ("stay_sec", "stop_sec", "front_depth")   # the mall settings worth restoring with the marks


SEGMENT = 1024 * 1024


def fingerprint_file(path) -> str:
    """
    The fingerprint of a video on disk, by the same recipe as the browser's (frontend/lib/videoFingerprint.ts):
    SHA-256 of "size:<bytes>;" plus the whole file when it is at most 3 MiB, else 1 MiB from the start, the
    middle and the end. A job keeps the exact bytes that were uploaded, so this gives the fingerprint the
    browser computed for that file; it never reads more than 3 MiB.
    """
    import hashlib
    path = Path(path)
    size = path.stat().st_size
    h = hashlib.sha256(f"size:{size};".encode())
    with open(path, "rb") as f:
        starts = [(0, size)] if size <= 3 * SEGMENT else [
            (0, SEGMENT), (size // 2 - SEGMENT // 2, SEGMENT), (size - SEGMENT, SEGMENT)]
        for start, n in starts:
            f.seek(start)
            h.update(f.read(n))
    return h.hexdigest()


def valid_fingerprint(fp: object) -> bool:
    return isinstance(fp, str) and FINGERPRINT.match(fp) is not None


def _path(base: Path, fp: str, suffix: str = ".json") -> Path:
    if not valid_fingerprint(fp):
        raise ValueError("The video fingerprint must be 64 hex characters")
    return base / f"{fp}{suffix}"


def clean(raw_places, settings: Optional[dict] = None) -> dict:
    """The marks and settings in the form that is stored. Raises ValueError for marks the analysis would refuse."""
    parsed = places.parse_places(raw_places)
    shops = [{"name": p["name"], "door": p["door"], "inside": p["inside"],
              "front": p["front"], "interior": p["interior"]} for p in parsed]
    keep = {}
    for k in SETTING_KEYS:
        v = (settings or {}).get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf"):
            keep[k] = float(v)
    return {"places": shops, "settings": keep}


def load(base: Path, fp: str) -> Optional[dict]:
    path = _path(base, fp)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None   # a damaged file is treated as "nothing saved"; the next save replaces it


def exists(base: Path, fp: str) -> bool:
    return load(base, fp) is not None


def save(base: Path, fp: str, raw_places, settings: Optional[dict], filename: str, create_only: bool = False) -> dict:
    """
    Store the marks for a video. create_only refuses to touch an existing configuration (FileExistsError).
    Saving marks identical to what is stored changes nothing, so opening and analysing the same video again
    never rewrites its configuration.
    """
    path = _path(base, fp)
    body = clean(raw_places, settings)
    old = load(base, fp)
    if old is not None and create_only:
        raise FileExistsError(fp)
    now = time.time()
    if old is not None and old.get("places") == body["places"] and old.get("settings") == body["settings"]:
        return old
    record = {
        "fingerprint": fp,
        "filename": str(filename or "")[:200],
        "created_at": old.get("created_at", now) if old else now,
        "updated_at": now,
        "version": (old.get("version", 1) + 1) if old else 1,
        **body,
    }
    base.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record, indent=2), encoding="utf-8")
    if old is not None:
        _path(base, fp, ".prev.json").write_text(json.dumps(old, indent=2), encoding="utf-8")
    tmp.replace(path)
    return record
