import io
import json
import zipfile

import piexif
import pytest
from PIL import Image

from photo_transfer import exif, scan, sidecar, upload
from photo_transfer.api import ApiError, PhotosClient, QuotaExceeded
from photo_transfer.state import FAILED, PENDING, SKIPPED, UPLOADED, Store

# --- sidecar matching ---------------------------------------------------------------


@pytest.mark.parametrize(
    "media, jsons, expected",
    [
        ("IMG_1.jpg", ["IMG_1.jpg.json"], "IMG_1.jpg.json"),
        ("IMG_1.jpg", ["IMG_1.jpg.supplemental-metadata.json"], "IMG_1.jpg.supplemental-metadata.json"),
        ("IMG_1.jpg", ["IMG_1.jpg.supplemental-metad.json"], "IMG_1.jpg.supplemental-metad.json"),
        ("IMG_1(1).jpg", ["IMG_1.jpg.json", "IMG_1.jpg(1).json"], "IMG_1.jpg(1).json"),
        (
            "IMG_1(1).jpg",
            ["IMG_1.jpg.supplemental-metadata.json", "IMG_1.jpg.supplemental-metadata(1).json"],
            "IMG_1.jpg.supplemental-metadata(1).json",
        ),
        ("IMG_1-edited.jpg", ["IMG_1.jpg.json"], "IMG_1.jpg.json"),
        ("IMG_1.jpg", ["IMG_1.json"], "IMG_1.json"),
        ("IMG_12.jpg", ["IMG_1.json"], None),
        ("IMG_1.jpg", ["IMG_1.jpg(1).json"], None),
        (
            "Screenshot_20190101-123456_Some_Long_App_Name.jpg",
            ["Screenshot_20190101-123456_Some_Long_App_N.json"],
            "Screenshot_20190101-123456_Some_Long_App_N.json",
        ),
    ],
)
def test_find_sidecar(media, jsons, expected):
    assert sidecar.find_sidecar(media, jsons + ["metadata.json"]) == expected


def test_taken_time():
    assert sidecar.taken_time(b'{"photoTakenTime": {"timestamp": "1546300800"}}') == 1546300800
    assert sidecar.taken_time(b'{"creationTime": {"timestamp": "5"}}') == 5
    assert sidecar.taken_time(b"not json") is None
    assert sidecar.taken_time(b"[]") is None


# --- fixtures -----------------------------------------------------------------------


def jpeg_bytes(color=(255, 0, 0), with_exif_date=False) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (8, 8), color)
    if with_exif_date:
        exif_bytes = piexif.dump({"Exif": {piexif.ExifIFD.DateTimeOriginal: b"2010:05:05 10:00:00"}})
        img.save(buf, "JPEG", exif=exif_bytes)
    else:
        img.save(buf, "JPEG")
    return buf.getvalue()


def meta(ts: int) -> bytes:
    return json.dumps({"title": "x", "photoTakenTime": {"timestamp": str(ts)}}).encode()


@pytest.fixture
def takeout(tmp_path):
    """Two zip parts, as Takeout makes them: a sidecar in a different part from its photo,
    the same photo again in an album folder, a video, and junk files."""
    red, blue = jpeg_bytes((255, 0, 0)), jpeg_bytes((0, 0, 255), with_exif_date=True)
    y = "Takeout/Google Photos/Photos from 2019/"
    album = "Takeout/Google Photos/Holiday/"
    with zipfile.ZipFile(tmp_path / "takeout-001.zip", "w") as z:
        z.writestr(y + "red.jpg", red)
        z.writestr(y + "blue.jpg", blue)
        z.writestr(y + "blue.jpg.json", meta(1262304000))
        z.writestr(y + "clip.mp4", b"\x00\x00\x00\x18ftypmp42" + b"v" * 5000)
        z.writestr(y + "empty.png", b"")
        z.writestr("Takeout/archive_browser.html", b"<html>")
    with zipfile.ZipFile(tmp_path / "takeout-002.zip", "w") as z:
        z.writestr(y + "red.jpg.supplemental-metadata.json", meta(1546300800))
        z.writestr(album + "red.jpg", red)  # duplicate copy inside an album folder
        z.writestr(album + "metadata.json", b'{"title": "Holiday"}')
    return tmp_path, red, blue


# --- scanning -----------------------------------------------------------------------


def test_scan_dedupes_and_reads_dates(takeout):
    root, red, _ = takeout
    store = Store(str(root / "s.db"))
    r = scan.scan([str(root)], store)
    assert r.media_found == 5
    assert r.duplicates == 1
    assert r.new_items == 4
    counts = store.counts()
    assert counts[PENDING][0] == 3  # red, blue, clip
    assert counts[SKIPPED][0] == 1  # empty.png
    items = {i.file_name: i for i in store.pending()}
    assert items["red.jpg"].taken_time == 1546300800  # sidecar was in the other zip part
    assert items["blue.jpg"].taken_time == 1262304000
    assert items["clip.mp4"].taken_time is None
    assert ".html" in r.other_files

    again = scan.scan([str(root)], store)  # re-scan is cheap and adds nothing
    assert again.already_scanned == 5 and again.new_items == 0


def test_scan_exclude_and_skip_edited(tmp_path):
    (tmp_path / "Archive").mkdir()
    (tmp_path / "a.jpg").write_bytes(jpeg_bytes((1, 2, 3)))
    (tmp_path / "a-edited.jpg").write_bytes(jpeg_bytes((4, 5, 6)))
    (tmp_path / "Archive" / "b.jpg").write_bytes(jpeg_bytes((7, 8, 9)))
    store = Store(str(tmp_path / "s.db"))
    r = scan.scan([str(tmp_path)], store, skip_edited=True, exclude=["*/Archive/*"])
    assert r.new_items == 1 and r.excluded == 2


def test_tgz_rejected(tmp_path):
    (tmp_path / "takeout.tgz").write_bytes(b"x")
    with pytest.raises(ValueError):
        scan.scan([str(tmp_path / "takeout.tgz")], Store(str(tmp_path / "s.db")))


# --- EXIF date fix ------------------------------------------------------------------


def test_add_date_only_when_missing():
    plain = jpeg_bytes()
    fixed = exif.add_date(plain, 1546300800)
    tags = piexif.load(fixed)["Exif"]
    assert tags[piexif.ExifIFD.DateTimeOriginal] == b"2019:01:01 00:00:00"
    Image.open(io.BytesIO(fixed)).verify()  # still a valid JPEG

    dated = jpeg_bytes(with_exif_date=True)
    assert exif.add_date(dated, 1546300800) == dated
    assert exif.add_date(b"not a jpeg", 1546300800) == b"not a jpeg"


# --- fake Google Photos API ---------------------------------------------------------


class FakeResponse:
    def __init__(self, status=200, text="", headers=None, json_body=None):
        self.status_code, self.headers, self._json = status, headers or {}, json_body
        self.text = text if json_body is None else json.dumps(json_body)

    def json(self):
        return self._json


class FakeGoogle:
    """Implements just enough of the resumable upload + batchCreate protocol."""

    def __init__(self, granularity=4, fail_names=(), quota_after=None, flaky=0):
        self.granularity = granularity
        self.sessions = {}
        self.tokens = {}  # token -> bytes
        self.library = []  # (file_name, bytes)
        self.fail_names = set(fail_names)
        self.quota_after = quota_after
        self.flaky = flaky
        self.requests = 0

    def request(self, method, url, data=None, headers=None, json=None, timeout=None):
        self.requests += 1
        headers = headers or {}
        if self.flaky:
            self.flaky -= 1
            return FakeResponse(503, "backend error")
        if self.quota_after is not None and self.requests > self.quota_after:
            return FakeResponse(429, "Quota exceeded for quota metric 'All requests' per day")
        if url.endswith("/uploads") and headers["X-Goog-Upload-Protocol"] == "raw":
            token = f"tok{len(self.tokens)}"
            self.tokens[token] = data
            return FakeResponse(text=token)
        if url.endswith("/uploads"):
            assert headers["X-Goog-Upload-Command"] == "start"
            sid = f"https://upload/{len(self.sessions)}"
            self.sessions[sid] = {"size": int(headers["X-Goog-Upload-Raw-Size"]), "data": b""}
            return FakeResponse(
                headers={"X-Goog-Upload-URL": sid, "X-Goog-Upload-Chunk-Granularity": str(self.granularity)}
            )
        if url in self.sessions:
            s = self.sessions[url]
            assert int(headers["X-Goog-Upload-Offset"]) == len(s["data"])
            s["data"] += data
            if "finalize" in headers["X-Goog-Upload-Command"]:
                assert len(s["data"]) == s["size"]
                token = f"tok{len(self.tokens)}"
                self.tokens[token] = s["data"]
                return FakeResponse(text=token)
            return FakeResponse()
        if url.endswith("mediaItems:batchCreate"):
            items = json["newMediaItems"]
            assert len(items) <= 50
            results = []
            for it in items:
                tok, name = it["simpleMediaItem"]["uploadToken"], it["simpleMediaItem"]["fileName"]
                if name in self.fail_names:
                    results.append({"uploadToken": tok, "status": {"code": 3, "message": "Failed: bad file"}})
                else:
                    self.library.append((name, self.tokens[tok]))
                    results.append(
                        {"uploadToken": tok, "status": {"message": "Success"}, "mediaItem": {"id": f"m{len(self.library)}"}}
                    )
            return FakeResponse(json_body={"newMediaItemResults": results})
        raise AssertionError(url)


def client_for(fake, raw_limit=0):
    """By default force the chunked protocol, with tiny chunks, to exercise it."""
    return PhotosClient(lambda: fake, chunk_size=10, raw_limit=raw_limit, sleep=lambda s: None)


def test_resumable_upload_in_chunks():
    fake = FakeGoogle(granularity=4)
    data = bytes(range(37))
    token = client_for(fake).upload(io.BytesIO(data), len(data), "image/jpeg")
    assert fake.tokens[token] == data


def test_small_files_use_one_request():
    fake = FakeGoogle()
    token = client_for(fake, raw_limit=100).upload(io.BytesIO(b"abc"), 3, "image/png")
    assert fake.tokens[token] == b"abc" and fake.requests == 1


def test_retries_server_errors():
    fake = FakeGoogle(flaky=2)
    token = client_for(fake).upload(io.BytesIO(b"abc"), 3, "image/png")
    assert fake.tokens[token] == b"abc"


def test_client_errors_not_retried():
    class Bad:
        calls = 0

        def request(self, *a, **k):
            Bad.calls += 1
            return FakeResponse(400, "bad request")

    with pytest.raises(ApiError):
        PhotosClient(lambda: Bad(), sleep=lambda s: None).batch_create([("t", "n")])
    assert Bad.calls == 1


def test_daily_quota_raises():
    fake = FakeGoogle(quota_after=0)
    with pytest.raises(QuotaExceeded):
        client_for(fake).upload(io.BytesIO(b"abc"), 3, "image/png")


# --- end to end ---------------------------------------------------------------------


def test_upload_everything_once(takeout):
    root, red, blue = takeout
    store = Store(str(root / "s.db"))
    scan.scan([str(root)], store)
    fake = FakeGoogle()
    r = upload.run(store, client_for(fake), workers=3)
    assert r.uploaded == 3 and r.failed == 0
    names = sorted(n for n, _ in fake.library)
    assert names == ["blue.jpg", "clip.mp4", "red.jpg"]
    lib = dict(fake.library)
    # red.jpg had no EXIF date: the Takeout date was added. blue.jpg had one: left alone.
    assert piexif.load(lib["red.jpg"])["Exif"][piexif.ExifIFD.DateTimeOriginal] == b"2019:01:01 00:00:00"
    assert lib["blue.jpg"] == blue
    assert store.counts()[UPLOADED][0] == 3

    again = upload.run(store, client_for(fake))  # resume: nothing left
    assert again.uploaded == 0 and len(fake.library) == 3


def test_no_fix_dates_uploads_original_bytes(takeout):
    root, red, _ = takeout
    store = Store(str(root / "s.db"))
    scan.scan([str(root)], store)
    fake = FakeGoogle()
    upload.run(store, client_for(fake), fix_dates=False)
    assert dict(fake.library)["red.jpg"] == red


def test_failed_items_recorded_and_retried(takeout):
    root, *_ = takeout
    store = Store(str(root / "s.db"))
    scan.scan([str(root)], store)
    fake = FakeGoogle(fail_names={"clip.mp4"})
    r = upload.run(store, client_for(fake))
    assert r.uploaded == 2 and r.failed == 1
    assert "bad file" in store.problems(FAILED)[0][2]

    assert store.retry_failed() == 1
    fake.fail_names.clear()
    assert upload.run(store, client_for(fake)).uploaded == 1
    assert store.counts()[UPLOADED][0] == 3


def test_quota_stops_and_leaves_items_pending(tmp_path):
    for i in range(120):
        (tmp_path / f"p{i:03}.jpg").write_bytes(jpeg_bytes((i, i, i)))
    store = Store(str(tmp_path / "s.db"))
    assert scan.scan([str(tmp_path)], store).new_items == 120
    fake = FakeGoogle(quota_after=80)  # each small item = 1 request, +1 per batch of 50
    r = upload.run(store, client_for(fake, raw_limit=10**9), workers=1)
    assert r.stopped_for_quota
    counts = store.counts()
    assert counts[UPLOADED][0] == len(fake.library) > 0
    assert counts[PENDING][0] == 120 - len(fake.library)
    assert counts[FAILED][0] == 0

    fake.quota_after = None  # "next day"
    upload.run(store, client_for(fake))
    assert store.counts()[UPLOADED][0] == 120
    assert len({n for n, _ in fake.library}) == 120


def test_cli_scan_upload_status(takeout, monkeypatch, capsys):
    from photo_transfer import cli

    root, *_ = takeout
    state = str(root / "state")
    fake = FakeGoogle()
    monkeypatch.setattr(cli.auth, "load", lambda token: (object(), "dest@example.com"))
    monkeypatch.setattr(cli.auth, "session_factory", lambda creds: (lambda: fake))
    assert cli.main(["scan", str(root), "--state-dir", state]) == 0
    assert cli.main(["--state-dir", state, "upload", "--yes"]) == 0
    assert len(fake.library) == 3
    assert cli.main(["status", "--state-dir", state]) == 0
    assert "dest@example.com" in capsys.readouterr().out
