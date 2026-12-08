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
