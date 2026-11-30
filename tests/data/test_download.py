"""Safety tests for the Cricsheet downloader. No network is used."""

from __future__ import annotations

import zipfile

import pytest

from scripts.download_cricsheet import DownloadError, archive_url, download, safe_extract


def make_zip(path, members: dict[str, bytes]):
    with zipfile.ZipFile(path, "w") as bundle:
        for name, data in members.items():
            bundle.writestr(name, data)
    return path


def test_archive_url_accepts_only_simple_codes():
    assert archive_url("ipl") == "https://cricsheet.org/downloads/ipl_json.zip"
    for bad in ["../etc", "ipl?x=1", "IPL", "a", "ipl/../../x"]:
        with pytest.raises(DownloadError):
            archive_url(bad)


def test_only_https_is_allowed(tmp_path):
    with pytest.raises(DownloadError):
        download("http://cricsheet.org/downloads/ipl_json.zip", tmp_path / "x.zip")
    with pytest.raises(DownloadError):
        download("file:///etc/passwd", tmp_path / "x.zip")


def test_extracts_json_and_ignores_other_files(tmp_path):
    archive = make_zip(
        tmp_path / "a.zip", {"1.json": b"{}", "README.txt": b"hi", "evil.exe": b"MZ"}
    )
    count = safe_extract(archive, tmp_path / "out")
    assert count == 2
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["1.json", "README.txt"]


def test_zip_slip_paths_are_flattened_into_the_target(tmp_path):
    # A member that tries to climb out of the folder ends up inside it,
    # because only the bare file name is used.
    archive = make_zip(tmp_path / "a.zip", {"../../escape.json": b"{}"})
    target = tmp_path / "deep" / "out"
    safe_extract(archive, target)
    assert (target / "escape.json").exists()
    assert not (tmp_path / "escape.json").exists()


def test_not_a_zip_is_a_clean_error(tmp_path):
    fake = tmp_path / "fake.zip"
    fake.write_bytes(b"this is not a zip")
    with pytest.raises(DownloadError):
        safe_extract(fake, tmp_path / "out")


def test_decompression_bomb_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr("scripts.download_cricsheet.MAX_EXTRACTED_BYTES", 10)
    archive = make_zip(tmp_path / "a.zip", {"1.json": b"x" * 100})
    with pytest.raises(DownloadError):
        safe_extract(archive, tmp_path / "out")
