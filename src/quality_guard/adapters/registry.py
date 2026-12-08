"""All adapters that a scan uses."""

from __future__ import annotations

from collections.abc import Mapping

from quality_guard.adapters.base import Adapter

ADAPTERS: tuple[Adapter, ...] = ()

# A tool on trial, and the established tool it is compared with.
TRIALS: Mapping[str, str] = {}
