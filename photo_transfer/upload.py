"""Upload pending items: bytes in parallel, then create media items in batches of 50."""

from __future__ import annotations

import io
import mimetypes
import threading
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import Callable

from photo_transfer import exif
from photo_transfer.api import BATCH_LIMIT, ApiError, PhotosClient, QuotaExceeded
from photo_transfer.sources import open_location
from photo_transfer.state import Item, Store

mimetypes.add_type("image/heic", ".heic")
mimetypes.add_type("image/heif", ".heif")
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("image/avif", ".avif")
mimetypes.add_type("video/mp2t", ".mts")
mimetypes.add_type("video/mp2t", ".m2ts")


def mime_for(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def _is_jpeg(name: str) -> bool:
    return name.lower().endswith((".jpg", ".jpeg", ".jpe"))


def upload_bytes(client: PhotosClient, item: Item, fix_dates: bool) -> str:
    if fix_dates and item.taken_time and _is_jpeg(item.file_name):
        with open_location(item.location) as f:
            data = exif.add_date(f.read(), item.taken_time)
        return client.upload(io.BytesIO(data), len(data), mime_for(item.file_name))
    with open_location(item.location) as f:
        return client.upload(f, item.size, mime_for(item.file_name))


@dataclass
class UploadResult:
    uploaded: int = 0
    failed: int = 0
    bytes_uploaded: int = 0
    stopped_for_quota: bool = False
    interrupted: bool = False


def run(
    store: Store,
    client: PhotosClient,
    *,
    workers: int = 4,
    fix_dates: bool = True,
    limit: int | None = None,
    on_done: Callable[[Item, bool], None] | None = None,
    stop: threading.Event | None = None,
) -> UploadResult:
    result = UploadResult()
    stop = stop or threading.Event()
    items = iter(store.pending(limit))
    batch: list[tuple[Item, str]] = []

    def finish(item: Item, ok: bool, *, media_id: str = "", error: str = "") -> None:
        if ok:
            store.mark_uploaded(item.sha256, media_id)
            result.uploaded += 1
            result.bytes_uploaded += item.size
        else:
            store.mark_failed(item.sha256, error)
            result.failed += 1
        if on_done:
            on_done(item, ok)

    def flush() -> None:
        if not batch:
            return
        pending = list(batch)
        batch.clear()
        try:
            created = client.batch_create([(token, it.file_name) for it, token in pending])
        except QuotaExceeded:
            # The bytes are lost, but the items stay "pending" and are uploaded on the next run.
            result.stopped_for_quota = True
            stop.set()
            return
        except ApiError as exc:
            for it, _ in pending:
                finish(it, False, error=f"creating item: {exc}")
            return
        for it, token in pending:
            media_id, message = created.get(token, (None, "missing from server response"))
            if media_id:
                finish(it, True, media_id=media_id)
            else:
                finish(it, False, error=f"creating item: {message}")

    window = max(1, workers) * 2
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        running: dict[Future, Item] = {}
        try:
            while True:
                while not stop.is_set() and len(running) < window:
                    item = next(items, None)
                    if item is None:
                        break
                    running[pool.submit(upload_bytes, client, item, fix_dates)] = item
                if not running:
                    break
                done, _ = wait(running, return_when=FIRST_COMPLETED)
                for fut in done:
                    item = running.pop(fut)
                    try:
                        token = fut.result()
                    except QuotaExceeded:
                        result.stopped_for_quota = True
                        stop.set()
                        continue
                    except Exception as exc:  # noqa: BLE001 - record and move on
                        finish(item, False, error=f"uploading: {exc}")
                        continue
                    batch.append((item, token))
                    if len(batch) >= BATCH_LIMIT:
                        flush()
        except KeyboardInterrupt:
            result.interrupted = True
            stop.set()
            for fut in running:
                fut.cancel()
            # Let uploads already in flight finish so their bytes are not wasted.
            for fut, item in list(running.items()):
                if fut.cancelled():
                    continue
                try:
                    batch.append((item, fut.result()))
                except Exception:  # noqa: BLE001 - item stays pending
                    pass
        finally:
            while batch and not result.stopped_for_quota:
                head, rest = batch[:BATCH_LIMIT], batch[BATCH_LIMIT:]
                batch[:] = head
                flush()
                batch[:] = rest
    return result
