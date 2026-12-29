import sys
import urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import install_releases


@pytest.mark.parametrize("url", ["file:///etc/hostname", "http://example.invalid/x"])
def test_nothing_but_https_can_be_opened_even_after_a_redirect(url: str) -> None:
    with pytest.raises(urllib.error.URLError):
        install_releases.opener().open(url, timeout=5)


VERIFIER = b'#!/bin/sh\necho "$@" >> "$(dirname "$0")/asked"\ntest "$(cat "$2")" = good\n'
WORKFLOW = "https://github.com/o/signed/.github/workflows/release.yaml@refs/tags/v1.0.0"


def lock_with_signature(folder: Path) -> Path:
    lock = folder / "tools.lock"
    lock.write_text(
        f"""
[tools.signed]
version = "1.0.0"
source = "release"
url = "https://github.com/o/signed/releases/download/v1.0.0/signed"
sha256 = "-"
signed_by = "{WORKFLOW}"

[tools.cosign]
version = "3.0.0"
source = "release"
url = "https://github.com/o/cosign/releases/download/v3.0.0/cosign"
sha256 = "-"
build_only = true
"""
    )
    return lock


def serve(monkeypatch: pytest.MonkeyPatch, signed: bytes) -> list[str]:
    asked: list[str] = []

    def download(url: str) -> bytes:
        asked.append(url)
        return VERIFIER if url.endswith("/cosign") else signed

    monkeypatch.setattr(install_releases, "download", download)
    monkeypatch.setattr(install_releases, "checked", lambda url, data, sha256: data)
    return asked


def test_a_signed_download_is_verified_and_the_verifier_is_not_kept(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked = serve(monkeypatch, b"good")

    install_releases.main(lock_with_signature(tmp_path), tmp_path / "bin")

    assert [path.name for path in (tmp_path / "bin").iterdir()] == ["signed"]
    assert "https://github.com/o/signed/releases/download/v1.0.0/signed.sigstore.json" in asked


def test_a_download_with_a_wrong_signature_is_not_installed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    serve(monkeypatch, b"bad")

    with pytest.raises(SystemExit, match="signature"):
        install_releases.main(lock_with_signature(tmp_path), tmp_path / "bin")

    assert list((tmp_path / "bin").iterdir()) == []


def test_a_download_with_the_wrong_checksum_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(install_releases, "download", lambda url: b"other")

    with pytest.raises(SystemExit, match="checksum"):
        install_releases.fetch("https://example.invalid/x", "0" * 64)
