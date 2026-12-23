# photo-transfer

Copy **every photo and video** from one Google Photos account into another.

It reads a **Google Takeout** export of the source account and uploads each photo and video to the
destination account at original quality. It skips duplicate copies, keeps the correct dates, and can
be stopped and resumed at any time.

Albums, captions, favorites, shared albums and face groups are **not** copied, only the photos and
videos themselves.

## Why Takeout?

Since March 2025, Google no longer lets apps read a user's whole Photos library through the API.
Takeout is the only complete way to get everything out of the source account. Uploading to the
destination account is still allowed, so this tool does the uploading.

## How it works

```
Source account ──Google Takeout──▶ .zip files on your computer ──photo-transfer──▶ Destination account
```

1. **scan**: reads the Takeout zips directly, without extracting them. It finds every photo and
   video, removes duplicates (Takeout puts the same photo in both the year folder and each album
   folder), and reads each photo's date from its `.json` file, even when that file ended up in a
   different zip part.
2. **login**: you sign in to the **destination** account. The tool asks only for permission to
   *add* photos (`photoslibrary.appendonly`). It cannot see, change or delete anything already in
   that account.
3. **upload**: uploads 4 files at a time, streaming large videos in chunks, and records every item
   in a local database (`transfer-state/state.db`). If it's stopped by Ctrl+C, a crash, or Google's
   daily limit, run the same command again and it continues where it left off. Nothing is uploaded
   twice.

**Dates:** Google Photos dates each photo by the EXIF date inside the file. Some photos
(screenshots, WhatsApp or downloaded images) have no EXIF date, and Takeout keeps their real date
only in the `.json` file. For JPEGs like these, the tool writes that date into the copy it uploads.
Your Takeout files are never modified. Turn this off with `--no-fix-dates`.

## Setup (one time, about 10 minutes)

### 1. Export the source account

1. Sign in to the **source** account at <https://takeout.google.com>.
2. Click **Deselect all**, then tick only **Google Photos**.
3. Click **Next step**, choose **File type: .zip** and **File size: 50 GB** (larger parts mean
   fewer files to download).
4. Create the export and wait for Google's email. This can take hours or days. Then download
   every part into one folder, for example `~/takeout/`.

You need free disk space roughly equal to the size of the library. The zips don't need to be
extracted.

### 2. Create a Google Cloud OAuth client

The tool needs its own Google Cloud project to call the Photos API. This is free.

1. Go to <https://console.cloud.google.com/>, create a project (any name).
2. Go to **APIs & Services → Library**, search for **Photos Library API**, and click **Enable**.
3. Go to **APIs & Services → OAuth consent screen** (Google Auth Platform):
   - User type **External**, app name anything, your email as the contact.
   - Under **Audience → Test users**, add the **destination** account's email address.
     The app can stay in "Testing" mode. Google's verification isn't needed for personal use.
4. Go to **APIs & Services → Credentials → Create credentials → OAuth client ID**:
   - Application type: **Desktop app**.
   - Download the JSON file and save it as `client_secret.json` in the folder you run the tool from.

### 3. Install

Requires Python 3.10+.

```bash
git clone <this repo> && cd photo-transfer
```

```bash
python3 -m venv .venv && source .venv/bin/activate
```

```bash
pip install .
```

## Usage

```bash
photo-transfer scan ~/takeout/
```

This uploads nothing. It shows how many unique photos and videos were found and their total size.

```bash
photo-transfer login --client-secret client_secret.json
```

A browser window opens. Sign in to the **destination** account. Google will warn that the app is
unverified: click **Continue**. That's expected, because it's your own app. The tool then prints
which account it will upload to.

```bash
photo-transfer upload --limit 20
```

Try a small batch first, then check the destination account in Google Photos. If it looks right:

```bash
photo-transfer upload
```

Other commands:

```bash
photo-transfer status            # progress
```

```bash
photo-transfer status --failed   # what failed and why
```

```bash
photo-transfer retry-failed      # queue failed items again, then run upload
```

```bash
photo-transfer whoami            # which account is the destination
```

### Options

| Option | What it does |
|---|---|
| `scan --skip-edited` | Don't upload Google's `-edited` copies, only the originals |
| `scan --exclude '*/Archive/*'` | Skip files whose path matches (repeatable) |
| `upload --workers 8` | More parallel uploads (default 4) |
| `upload --limit N` | Upload at most N items in this run |
| `upload --no-fix-dates` | Upload files exactly as they are in Takeout |
| `upload --yes` | Don't ask for confirmation |
| `--state-dir DIR` | Where progress and sign-in data are kept (default `./transfer-state`) |

## Limits to know about

- **Daily quota:** Google allows about **10,000 API requests per day** per Cloud project, which is
  roughly 9,000 photos a day. When the quota runs out the tool stops cleanly. Run `upload` again
  the next day. A 50,000-item library takes about 6 days.
- **Storage:** everything is uploaded at original quality and counts against the destination
  account's storage.
- **File size:** Google rejects photos over 200 MB and videos over 20 GB. These are marked as
  skipped (`status --skipped`).
- **Sign-in expiry:** while the Cloud app is in "Testing" mode, Google expires the sign-in after
  7 days. If upload says the sign-in expired, run `login` again. Progress is not lost.
- **Duplicates:** duplicates inside the export are removed. If the destination already has some of
  the same photos, Google Photos usually recognises identical files and doesn't show them twice.
- **Not copied:** albums, descriptions, favorites, archive or trash status, locked folder,
  shared albums, comments, people/face groups.
- **Takeout format:** use `.zip`. For a `.tgz` export, extract it first and point `scan` at the
  folder.

## Privacy

Everything runs on your computer. Photos go straight from your disk to Google. `transfer-state/`
holds your sign-in token, so keep it private (it's in `.gitignore`). Delete that folder when
you're done, and remove the app's access at <https://myaccount.google.com/permissions>.

## Development

```bash
pip install -e '.[dev]'
```

```bash
pytest
```

The tests run against a fake Takeout export and a fake Google Photos API, so no account is needed.
