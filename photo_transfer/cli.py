"""Command line: scan -> login -> upload -> status."""

from __future__ import annotations

import argparse
import os
import sys

from rich.console import Console
from rich.progress import (
    BarColumn,
    DownloadColumn,
    MofNCompleteColumn,
    Progress,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)
from rich.table import Table

from photo_transfer import __version__, auth
from photo_transfer import scan as scan_mod
from photo_transfer import upload as upload_mod
from photo_transfer.api import PhotosClient
from photo_transfer.state import FAILED, PENDING, SKIPPED, UPLOADED, Store

console = Console()


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return str(n)


def _paths(args) -> tuple[str, str]:
    os.makedirs(args.state_dir, mode=0o700, exist_ok=True)
    return os.path.join(args.state_dir, "state.db"), os.path.join(args.state_dir, "token.json")


def _print_counts(store: Store) -> None:
    counts = store.counts()
    table = Table(show_header=True, header_style="bold")
    table.add_column("Status")
    table.add_column("Items", justify="right")
    table.add_column("Size", justify="right")
    labels = {
        UPLOADED: "Uploaded",
        PENDING: "Waiting to upload",
        FAILED: "Failed (run retry-failed)",
        SKIPPED: "Skipped (too big / empty)",
    }
    for status in (UPLOADED, PENDING, FAILED, SKIPPED):
        n, size = counts[status]
        table.add_row(labels[status], f"{n:,}", human(size))
    console.print(table)


# --- commands -------------------------------------------------------------------


def cmd_scan(args) -> int:
    db, _ = _paths(args)
    store = Store(db)
    with Progress(
        TextColumn("[bold]Scanning"),
        BarColumn(),
        MofNCompleteColumn(),
        TimeRemainingColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("scan", total=None)
        try:
            result = scan_mod.scan(
                args.paths,
                store,
                skip_edited=args.skip_edited,
                exclude=args.exclude,
                on_total=lambda n, _size: progress.update(task, total=n),
                on_file=lambda _e: progress.advance(task),
            )
        except (FileNotFoundError, ValueError) as exc:
            console.print(f"[red]{exc}")
            return 2

    console.print(
        f"\nFound [bold]{result.media_found:,}[/] photo and video files"
        f" ({result.duplicates:,} duplicate copies ignored, {result.excluded:,} excluded,"
        f" {result.already_scanned:,} already scanned before)."
    )
    console.print(f"New unique items: [bold]{result.new_items:,}[/], {result.with_date:,} with a date from Takeout.")
    if result.other_files:
        other = ", ".join(f"{ext} ×{n}" for ext, n in sorted(result.other_files.items(), key=lambda kv: -kv[1])[:10])
        console.print(f"[dim]Not photos/videos, ignored: {other}")
    console.print()
    _print_counts(store)
    if result.media_found == 0:
        console.print("[yellow]No photos or videos found. Point scan at the Takeout .zip files or the folder holding them.")
    return 0


def cmd_login(args) -> int:
    _, token = _paths(args)
    if not os.path.exists(args.client_secret):
        console.print(f"[red]{args.client_secret} not found. See README: 'Create a Google Cloud OAuth client'.")
        return 2
    _, email = auth.login(args.client_secret, token, open_browser=not args.no_browser)
    console.print(f"Signed in. Photos will be uploaded to [bold green]{email}[/].")
    return 0


def cmd_whoami(args) -> int:
    _, token = _paths(args)
    try:
        _, email = auth.load(token)
    except auth.NotLoggedIn as exc:
        console.print(f"[red]{exc}")
        return 1
    console.print(f"Destination account: [bold]{email}[/]")
    return 0


def cmd_upload(args) -> int:
    db, token = _paths(args)
    store = Store(db)
    try:
        creds, email = auth.load(token)
    except auth.NotLoggedIn as exc:
        console.print(f"[red]{exc}")
        return 1

    pending = store.pending(args.limit)
    if not pending:
        console.print("Nothing to upload.")
        _print_counts(store)
        return 0
    total = sum(i.size for i in pending)
    console.print(f"Uploading [bold]{len(pending):,}[/] items ({human(total)}) to [bold green]{email}[/].")
    if not args.yes:
        answer = console.input("Continue? [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            return 1

    client = PhotosClient(auth.session_factory(creds))
    with Progress(
        TextColumn("[bold]Uploading"),
        BarColumn(),
        DownloadColumn(),
        TransferSpeedColumn(),
        TimeRemainingColumn(),
        TextColumn("{task.fields[ok]} ok, {task.fields[bad]} failed"),
        console=console,
    ) as progress:
        task = progress.add_task("upload", total=total, ok=0, bad=0)
        counter = {"ok": 0, "bad": 0}

        def on_done(item, ok):
            counter["ok" if ok else "bad"] += 1
            progress.update(task, advance=item.size, ok=counter["ok"], bad=counter["bad"])

        result = upload_mod.run(
            store,
            client,
            workers=args.workers,
            fix_dates=not args.no_fix_dates,
            limit=args.limit,
            on_done=on_done,
        )

    console.print(f"\nUploaded {result.uploaded:,} items ({human(result.bytes_uploaded)}), {result.failed:,} failed.")
    if result.stopped_for_quota:
        console.print(
            "[yellow]Google's daily API quota for your Cloud project is used up. "
            "Run the same upload command again tomorrow; it continues where it stopped."
        )
    if result.interrupted:
        console.print("[yellow]Stopped. Run upload again to continue.")
    if result.failed:
        console.print("See failures with: photo-transfer status --failed")
    _print_counts(store)
    return 0 if not result.failed else 3


def cmd_status(args) -> int:
    db, _ = _paths(args)
    store = Store(db)
    console.print(f"Media files scanned (duplicates included): {store.seen_count():,}")
    _print_counts(store)
    for flag, status in ((args.failed, FAILED), (args.skipped, SKIPPED)):
        if flag:
            for name, loc, err in store.problems(status, limit=200):
                console.print(f"[bold]{name}[/] [dim]{loc}[/]\n  {err}")
    return 0


def cmd_retry(args) -> int:
    db, _ = _paths(args)
    n = Store(db).retry_failed()
    console.print(f"{n:,} failed items will be tried again on the next upload.")
    return 0


# --- parser ---------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="photo-transfer",
        description="Copy every photo and video from a Google Takeout export into another Google Photos account.",
    )
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument(
        "--state-dir",
        default="transfer-state",
        help="folder for progress and sign-in data (default: ./transfer-state)",
    )
    # Also accept --state-dir after the command name.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--state-dir", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("scan", parents=[common], help="1. find photos/videos in Takeout zips or folders (nothing is uploaded)")
    s.add_argument("paths", nargs="+", help="Takeout .zip files, or folders containing them / extracted Takeout")
    s.add_argument("--skip-edited", action="store_true", help="don't upload '-edited' copies, only originals")
    s.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="skip files whose path matches, e.g. --exclude '*/Archive/*' (repeatable)",
    )
    s.set_defaults(func=cmd_scan)

    s = sub.add_parser("login", parents=[common], help="2. sign in to the DESTINATION Google account")
    s.add_argument("--client-secret", default="client_secret.json", help="OAuth client file from Google Cloud")
    s.add_argument("--no-browser", action="store_true", help="print the sign-in link instead of opening a browser")
    s.set_defaults(func=cmd_login)

    s = sub.add_parser("whoami", parents=[common], help="show which account photos will be uploaded to")
    s.set_defaults(func=cmd_whoami)

    s = sub.add_parser("upload", parents=[common], help="3. upload everything not uploaded yet (safe to stop and re-run)")
    s.add_argument("--workers", type=int, default=4, help="parallel uploads (default 4)")
    s.add_argument("--limit", type=int, help="upload at most this many items this run (try 20 first)")
    s.add_argument("--no-fix-dates", action="store_true", help="don't add Takeout dates to JPEGs missing EXIF dates")
    s.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation")
    s.set_defaults(func=cmd_upload)

    s = sub.add_parser("status", parents=[common], help="show progress")
    s.add_argument("--failed", action="store_true", help="list failed items and why")
    s.add_argument("--skipped", action="store_true", help="list skipped items and why")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("retry-failed", parents=[common], help="mark failed items to be uploaded again")
    s.set_defaults(func=cmd_retry)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        console.print("\n[yellow]Stopped. Progress is saved; run the same command again to continue.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
