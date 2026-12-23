"""Read files from Takeout exports: .zip archives or already-extracted folders.

Every file is identified by a *location* string:
  - a plain absolute path for a file on disk, or
  - "<absolute zip path>::<member name>" for a file inside a zip.
"""

from __future__ import annotations

import os
import threading
import zipfile
from dataclasses import dataclass
from typing import BinaryIO, Iterator

ZIP_SEP = "::"


@dataclass(frozen=True)
class Entry:
    container: str  # absolute zip path, or "" for a file on disk
    path: str  # member name inside the zip (posix), or absolute file path
    size: int

    @property
    def location(self) -> str:
        return f"{self.container}{ZIP_SEP}{self.path}" if self.container else self.path

    @property
    def name(self) -> str:
        return self.path.replace("\\", "/").rsplit("/", 1)[-1]

    @property
    def directory(self) -> str:
        """Folder of the file, as it appears inside the export.

        For zips this is the member's folder (e.g. "Takeout/Google Photos/Photos from 2019"),
        which is the same across the multiple zip parts of one export: a photo and its
        .json sidecar can land in different parts.
        """
        p = self.path.replace("\\", "/")
        return p.rsplit("/", 1)[0] if "/" in p else ""


def iter_entries(inputs: list[str]) -> Iterator[Entry]:
    """Yield every file in the given zips and folders (folders are searched recursively,
    and zips found inside folders are opened too)."""
    for raw in inputs:
        path = os.path.abspath(os.path.expanduser(raw))
        if os.path.isdir(path):
            for root, dirs, files in os.walk(path):
                dirs.sort()
                for f in sorted(files):
                    full = os.path.join(root, f)
                    if f.lower().endswith(".zip"):
                        yield from _iter_zip(full)
                    else:
                        yield Entry("", full, os.path.getsize(full))
        elif os.path.isfile(path):
            if path.lower().endswith(".zip"):
                yield from _iter_zip(path)
            elif path.lower().endswith((".tgz", ".tar.gz")):
                raise ValueError(
                    f"{raw}: .tgz exports are not supported. Extract it first, or choose "
                    "'.zip' as the file type when you create the Takeout export."
                )
            else:
                yield Entry("", path, os.path.getsize(path))
        else:
            raise FileNotFoundError(raw)


def _iter_zip(zip_path: str) -> Iterator[Entry]:
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            if not info.is_dir():
                yield Entry(zip_path, info.filename, info.file_size)


_local = threading.local()


def _zip_handle(zip_path: str) -> zipfile.ZipFile:
    """One open ZipFile per zip per thread, so the central directory is read once."""
    cache = getattr(_local, "zips", None)
    if cache is None:
        cache = _local.zips = {}
    zf = cache.get(zip_path)
    if zf is None:
        zf = cache[zip_path] = zipfile.ZipFile(zip_path)
    return zf


def open_location(location: str) -> BinaryIO:
    if ZIP_SEP in location:
        zip_path, member = location.split(ZIP_SEP, 1)
        return _zip_handle(zip_path).open(member)
    return open(location, "rb")


def read_location(location: str) -> bytes:
    with open_location(location) as f:
        return f.read()
