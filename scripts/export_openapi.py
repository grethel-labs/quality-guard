"""Write the OpenAPI description to docs/openapi.json.

Run after changing the HTTP interface: ``uv run python scripts/export_openapi.py``.
A test compares the file with what the application serves.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from quality_guard.server.app import create_app

TARGET = Path(__file__).parent.parent / "docs" / "openapi.json"


def describe() -> dict[str, Any]:
    """The description of the interface, from a controller with an empty data directory."""
    with tempfile.TemporaryDirectory() as directory:
        app = create_app(Path(directory) / "data")
        try:
            return app.openapi()
        finally:
            app.state.controller.close()


def main() -> None:
    TARGET.write_text(json.dumps(describe(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {TARGET}")


if __name__ == "__main__":
    main()
