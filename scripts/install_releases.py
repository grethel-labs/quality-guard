"""Download the release binaries of tools.lock, check them and put them in a folder.

Used while the tools image is built; needs only the standard library.
"""

import hashlib
import io
import sys
import tarfile
import tomllib
import urllib.request
from pathlib import Path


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


def fetch(url: str, sha256: str) -> bytes:
    with opener().open(url, timeout=300) as response:
        data: bytes = response.read()
    found = hashlib.sha256(data).hexdigest()
    if found != sha256:
        raise SystemExit(f"{url}: checksum is {found}, expected {sha256}")
    return data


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
    for name, tool in tomllib.loads(lock.read_text())["tools"].items():
        if tool["source"] != "release":
            continue
        data = fetch(tool["url"], tool["sha256"])
        if "member" in tool:
            data = extract(data, tool["member"])
        binary = target / name
        binary.write_bytes(data)
        binary.chmod(0o755)
        print(f"{name} {tool['version']}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
