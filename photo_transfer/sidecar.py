"""Match Takeout media files with their .json metadata ("sidecar") files.

Takeout's naming is messy:
  IMG_1234.jpg                     -> IMG_1234.jpg.json
                                   -> IMG_1234.jpg.supplemental-metadata.json   (newer exports)
                                   -> IMG_1234.jpg.supplemental-metad.json      (truncated)
  IMG_1234(1).jpg                  -> IMG_1234.jpg(1).json  (counter moves to the end)
  IMG_1234-edited.jpg              -> uses the original's IMG_1234.jpg.json
  a_very_long_file_name...jpg      -> name cut to fit ~46 characters, then .json
  IMG_1234.jpg                     -> IMG_1234.json (some older exports drop the extension)
"""

from __future__ import annotations

import json
import os
import re

# Suffix Google adds to edited copies. Localised exports use other words; add them here.
EDITED_SUFFIXES = ("-edited", "-bearbeitet", "-modifié", "-editado", "-modificato", "-bewerkt")

_SUPPLEMENTAL = "supplemental-metadata"
_COUNTER = re.compile(r"^(.*)\((\d+)\)$")
# Names shorter than the full name by at least this much are treated as truncated.
_MIN_TRUNCATED_LEN = 30


def _split_counter(s: str) -> tuple[str, str | None]:
    m = _COUNTER.match(s)
    return (m.group(1), m.group(2)) if m else (s, None)


def is_edited(filename: str) -> bool:
    stem = os.path.splitext(filename)[0]
    stem = _split_counter(stem)[0]
    return stem.lower().endswith(EDITED_SUFFIXES)


def media_key(filename: str) -> tuple[str, str | None]:
    """'IMG_1(2)-edited.jpg' -> ('IMG_1.jpg', '2')"""
    stem, ext = os.path.splitext(filename)
    stem, counter = _split_counter(stem)
    for suf in EDITED_SUFFIXES:
        if stem.lower().endswith(suf):
            stem = stem[: -len(suf)]
            break
    if counter is None:
        stem, counter = _split_counter(stem)
    return stem + ext, counter


def json_key(json_name: str) -> tuple[str, str | None]:
    """'IMG_1.jpg.supplemental-metad(2).json' -> ('IMG_1.jpg', '2')"""
    base = json_name[:-5] if json_name.lower().endswith(".json") else json_name
    base, counter = _split_counter(base)
    dot = base.rfind(".")
    if dot > 0:
        tail = base[dot + 1 :]
        if tail and _SUPPLEMENTAL.startswith(tail.lower()) and len(tail) >= 2:
            base = base[:dot]
    if counter is None:
        base, counter = _split_counter(base)
    return base, counter


def find_sidecar(filename: str, json_names: list[str]) -> str | None:
    """Return the name of the sidecar for `filename` among `json_names` (same folder), or None."""
    mk, mn = media_key(filename)
    best: tuple[int, str] | None = None
    for j in json_names:
        k, n = json_key(j)
        if n != mn or not k:
            continue
        if k == mk:
            return j
        if not mk.startswith(k):
            continue
        rest = mk[len(k) :]
        # Either the extension was dropped, or the name was truncated.
        if rest.startswith(".") or len(k) >= _MIN_TRUNCATED_LEN:
            if best is None or len(k) > best[0]:
                best = (len(k), j)
    return best[1] if best else None


def taken_time(sidecar_bytes: bytes) -> int | None:
    """Unix time the photo was taken, from a Takeout sidecar, or None."""
    try:
        data = json.loads(sidecar_bytes)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    for key in ("photoTakenTime", "creationTime"):
        ts = data.get(key)
        if isinstance(ts, dict):
            try:
                value = int(ts.get("timestamp"))
            except (TypeError, ValueError):
                continue
            if value > 0:
                return value
    return None
