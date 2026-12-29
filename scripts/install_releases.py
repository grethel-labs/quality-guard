"""Download the release binaries of tools.lock, check them and put them in a folder.

Used while the tools image is built; needs only the standard library. A tool with
``signed_by`` also has to carry a signature of that release workflow, checked with the
pinned cosign (``build_only``: used here and not part of the image).
"""

import hashlib
import io
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request
from pathlib import Path
from typing import Any

ISSUER = "https://token.actions.githubusercontent.com"


def opener() -> urllib.request.OpenerDirector:
    """Opens https and nothing else, so a redirect cannot lead to a file or plain http."""
    only = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.HTTPSHandler,
        urllib.request.HTTPRedirectHandler,
        urllib.request.HTTPErrorProcessor,
        urllib.request.HTTPDefaultErrorHandler,
        urllib.request.UnknownHandler,
    ):
        only.add_handler(handler())
    return only


def download(url: str) -> bytes:
    with opener().open(url, timeout=300) as response:
        data: bytes = response.read()
    return data


def checked(url: str, data: bytes, sha256: str) -> bytes:
    found = hashlib.sha256(data).hexdigest()
    if found != sha256:
        raise SystemExit(f"{url}: checksum is {found}, expected {sha256}")
    return data


def fetch(url: str, sha256: str) -> bytes:
    return checked(url, download(url), sha256)


def verify(cosign: Path, data: bytes, url: str, workflow: str, work: Path) -> None:
    """The download must be signed by the release workflow that built it."""
    blob, bundle = work / "download", work / "bundle"
    blob.write_bytes(data)
    bundle.write_bytes(download(f"{url}.sigstore.json"))
    command = [str(cosign), "verify-blob", str(blob), "--bundle", str(bundle)]
    command += ["--certificate-identity", workflow, "--certificate-oidc-issuer", ISSUER]
    if subprocess.run(command, check=False).returncode != 0:
        raise SystemExit(f"{url}: its signature is not from {workflow}")


def install(tool: dict[str, Any], data: bytes, binary: Path) -> None:
    if "member" in tool:
        data = extract(data, tool["member"])
    binary.write_bytes(data)
    binary.chmod(0o755)


def extract(data: bytes, member: str) -> bytes:
    """The one file named ``member``; nothing else of the archive is written anywhere."""
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for entry in archive.getmembers():
            if entry.isfile() and entry.name.removeprefix("./") == member:
                stream = archive.extractfile(entry)
                assert stream is not None
                return stream.read()
    raise SystemExit(f"no file '{member}' in the archive")


def main(lock: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    tools = tomllib.loads(lock.read_text())["tools"]
    releases = {name: tool for name, tool in tools.items() if tool["source"] == "release"}
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        # The build tools come first: the others are checked with them.
        for name, tool in sorted(releases.items(), key=lambda item: not item[1].get("build_only")):
            data = fetch(tool["url"], tool["sha256"])
            if "signed_by" in tool:
                verify(work / "cosign", data, tool["url"], tool["signed_by"], work)
            install(tool, data, (work if tool.get("build_only") else target) / name)
            print(f"{name} {tool['version']}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
