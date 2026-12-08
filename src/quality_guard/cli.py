"""The ``quality-guard`` command."""

from __future__ import annotations

import argparse

from quality_guard import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="quality-guard",
        description="Check repositories against one house standard.",
    )
    parser.add_argument("--version", action="store_true", help="print the version and exit")
    arguments = parser.parse_args(argv)
    if arguments.version:
        print(f"quality-guard {__version__}")
        return 0
    parser.print_help()
    return 2
