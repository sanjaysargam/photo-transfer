"""Minimal Google Photos Library API client: upload bytes, then create media items.

Only the `photoslibrary.appendonly` scope is used, which lets the tool add items to the
destination account but never read, change or delete anything already there.
"""

from __future__ import annotations

import random
import time
from typing import BinaryIO, Callable

import requests

API = "https://photoslibrary.googleapis.com/v1"
BATCH_LIMIT = 50  # mediaItems:batchCreate accepts at most 50 items


class ApiError(Exception):
    def __init__(self, status: int, text: str):
        super().__init__(f"HTTP {status}: {text[:500]}")
        self.status = status
        self.text = text


class QuotaExceeded(ApiError):
    """The daily request quota of the Google Cloud project is used up. Resume tomorrow."""


def _is_daily_quota(resp: requests.Response) -> bool:
    text = resp.text.lower()
    return "per day" in text or "perday" in text or "daily" in text


class PhotosClient:
    def __init__(
        self,
        session_factory: Callable[[], requests.Session],
        *,
        chunk_size: int = 16 * 1024 * 1024,
        raw_limit: int = 32 * 1024 * 1024,
        max_retries: int = 6,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._session_factory = session_factory
        self.chunk_size = chunk_size
        self.raw_limit = raw_limit
        self.max_retries = max_retries
        self._sleep = sleep

    def _request(self, method: str, url: str, **kw) -> requests.Response:
        session = self._session_factory()
        last: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                resp = session.request(method, url, timeout=(30, 600), **kw)
            except (requests.ConnectionError, requests.Timeout) as exc:
                last = exc
            else:
                if resp.status_code == 429:
                    if _is_daily_quota(resp):
                        raise QuotaExceeded(resp.status_code, resp.text)
                    last = ApiError(resp.status_code, resp.text)
                elif resp.status_code >= 500:
                    last = ApiError(resp.status_code, resp.text)
                elif resp.status_code >= 400:
                    raise ApiError(resp.status_code, resp.text)
                else:
                    return resp
            self._sleep(min(64.0, 2.0**attempt) + random.random())
        if isinstance(last, ApiError):
            raise last
        raise ApiError(0, f"network error: {last}")

    def upload(self, fileobj: BinaryIO, size: int, mime: str) -> str:
        """Upload a file's bytes and return an upload token (valid for one day).

        Small files go in one request (the daily quota counts requests, so this roughly doubles
        how many photos fit in a day). Large files use the resumable protocol, streamed in chunks.
        """
        if size <= self.raw_limit:
            return self._token(
                self._request(
                    "POST",
                    f"{API}/uploads",
                    data=fileobj.read(),
                    headers={
                        "Content-Type": "application/octet-stream",
                        "X-Goog-Upload-Content-Type": mime,
                        "X-Goog-Upload-Protocol": "raw",
                    },
                )
            )
        start = self._request(
            "POST",
            f"{API}/uploads",
            headers={
                "Content-Length": "0",
                "X-Goog-Upload-Command": "start",
                "X-Goog-Upload-Content-Type": mime,
                "X-Goog-Upload-Protocol": "resumable",
                "X-Goog-Upload-Raw-Size": str(size),
            },
        )
        url = start.headers["X-Goog-Upload-URL"]
        granularity = int(start.headers.get("X-Goog-Upload-Chunk-Granularity", 262144))
        chunk = max(granularity, self.chunk_size // granularity * granularity)

        offset = 0
        while True:
            data = fileobj.read(chunk)
            last = offset + len(data) >= size or len(data) < chunk
            resp = self._request(
                "POST",
                url,
                data=data,
                headers={
                    "X-Goog-Upload-Command": "upload, finalize" if last else "upload",
                    "X-Goog-Upload-Offset": str(offset),
                },
            )
            offset += len(data)
            if last:
                return self._token(resp)

    @staticmethod
    def _token(resp: requests.Response) -> str:
        token = resp.text.strip()
        if not token:
            raise ApiError(resp.status_code, "upload finished without an upload token")
        return token

    def batch_create(self, items: list[tuple[str, str]]) -> dict[str, tuple[str | None, str]]:
        """Turn uploaded bytes into library items. `items` is [(upload_token, file_name)].
        Returns {upload_token: (media_item_id or None, status message)}."""
        assert 0 < len(items) <= BATCH_LIMIT
        body = {
            "newMediaItems": [
                {"simpleMediaItem": {"uploadToken": token, "fileName": name}} for token, name in items
            ]
        }
        resp = self._request("POST", f"{API}/mediaItems:batchCreate", json=body)
        out: dict[str, tuple[str | None, str]] = {}
        for r in resp.json().get("newMediaItemResults", []):
            media = r.get("mediaItem") or {}
            status = r.get("status") or {}
            out[r.get("uploadToken", "")] = (media.get("id"), status.get("message", ""))
        return out
