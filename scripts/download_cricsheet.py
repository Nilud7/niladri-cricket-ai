"""Download Cricsheet ball-by-ball JSON archives into ``data/raw/``.

Run from the repository root::

    python -m scripts.download_cricsheet              # IPL (default)
    python -m scripts.download_cricsheet --competition bbl
    python -m scripts.download_cricsheet --force      # re-download and re-extract

A competition code maps to ``https://cricsheet.org/downloads/<code>_json.zip``
(the naming used on https://cricsheet.org/matches/). Files already present are
skipped, so the command is safe to repeat.

Cricsheet data is published under the Open Data Commons Attribution License.
Credit Cricsheet wherever results built on it are shown.

Only the standard library is used. The archive is treated as untrusted input:
members are extracted one by one after checking that each path stays inside
the target directory and that the total size is sane.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
import urllib.error
import urllib.request
import zipfile
from collections.abc import Sequence
from pathlib import Path

from app.config import REPO_ROOT

BASE_URL = "https://cricsheet.org/downloads"
RAW_DIR = REPO_ROOT / "data" / "raw"
USER_AGENT = "cricket-ai-portfolio/1.0 (+https://cricsheet.org data, used with attribution)"
MAX_DOWNLOAD_BYTES = 500 * 1024 * 1024
MAX_EXTRACTED_BYTES = 4 * 1024 * 1024 * 1024
ALLOWED_SUFFIXES = {".json", ".txt"}
_CODE = re.compile(r"^[a-z0-9_]{2,20}$")


class DownloadError(RuntimeError):
    """The archive could not be fetched or was not safe to extract."""


def archive_url(competition: str) -> str:
    """Build the download URL for a Cricsheet competition code."""
    if not _CODE.match(competition):
        raise DownloadError(f"invalid competition code {competition!r}")
    return f"{BASE_URL}/{competition}_json.zip"


def download(url: str, destination: Path, *, timeout_s: float = 60.0) -> int:
    """Stream ``url`` to ``destination`` atomically. Returns bytes written."""
    if not url.startswith("https://"):
        raise DownloadError("only https downloads are allowed")
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_suffix(destination.suffix + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310
    written = 0
    try:
        with (
            urllib.request.urlopen(request, timeout=timeout_s) as response,  # noqa: S310
            partial.open("wb") as handle,
        ):
            while chunk := response.read(1024 * 256):
                written += len(chunk)
                if written > MAX_DOWNLOAD_BYTES:
                    raise DownloadError("download exceeded the size limit")
                handle.write(chunk)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        partial.unlink(missing_ok=True)
        raise DownloadError(f"could not download {url}: {exc}") from exc
    except DownloadError:
        partial.unlink(missing_ok=True)
        raise
    # Rename only after a complete download so a half-written zip is never used.
    partial.replace(destination)
    return written


def safe_extract(archive: Path, target: Path) -> int:
    """Extract match files from ``archive`` into ``target``. Returns the count.

    Guards against "zip slip" (members whose path escapes the target folder)
    and against decompression bombs.
    """
    target.mkdir(parents=True, exist_ok=True)
    root = target.resolve()
    extracted = 0
    try:
        with zipfile.ZipFile(archive) as bundle:
            members = [m for m in bundle.infolist() if not m.is_dir()]
            if sum(m.file_size for m in members) > MAX_EXTRACTED_BYTES:
                raise DownloadError("archive is larger than expected when extracted")
            for member in members:
                name = Path(member.filename)
                if name.suffix.lower() not in ALLOWED_SUFFIXES:
                    continue
                # Flatten to the file name; Cricsheet archives have no folders.
                destination = (root / name.name).resolve()
                if root not in destination.parents:
                    raise DownloadError(f"unsafe path in archive: {member.filename!r}")
                with bundle.open(member) as source, destination.open("wb") as handle:
                    shutil.copyfileobj(source, handle)
                extracted += 1
    except zipfile.BadZipFile as exc:
        raise DownloadError(f"{archive.name} is not a valid zip file") from exc
    return extracted


def fetch_competition(competition: str, *, raw_dir: Path = RAW_DIR, force: bool = False) -> Path:
    """Download and extract one competition. Returns the folder of JSON files."""
    url = archive_url(competition)
    archive = raw_dir / f"{competition}_json.zip"
    target = raw_dir / f"{competition}_json"

    if archive.exists() and not force:
        print(f"Archive already present, skipping download: {archive}")
    else:
        print(f"Downloading {url}")
        size = download(url, archive)
        print(f"  saved {size / 1_048_576:.1f} MB to {archive}")

    if target.exists() and any(target.glob("*.json")) and not force:
        print(f"Already extracted, skipping: {target}")
    else:
        count = safe_extract(archive, target)
        print(f"  extracted {count} files to {target}")
    return target


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument(
        "--competition",
        default="ipl",
        help="Cricsheet code such as ipl, bbl, psl or t20s (default: ipl)",
    )
    parser.add_argument("--force", action="store_true", help="download and extract again")
    args = parser.parse_args(argv)
    try:
        fetch_competition(args.competition, force=args.force)
    except DownloadError as exc:
        print(f"ERROR: {exc}")
        print("You can also download the zip in a browser from https://cricsheet.org/matches/")
        print(f"and unzip it into data/raw/{args.competition}_json/")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
