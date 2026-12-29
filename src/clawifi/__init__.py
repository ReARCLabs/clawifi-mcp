from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

from clawifi.client import AsyncClawifi, Clawifi, ClawifiConfig
from clawifi.errors import (
    ClawifiAPIError,
    ClawifiConfigError,
    ClawifiDryRunIgnoredError,
    ClawifiDryRunUnsupportedError,
    ClawifiError,
    ClawifiIgnoredFieldsWarning,
    ClawifiTransportError,
)

try:
    __version__ = version("clawifi")
except PackageNotFoundError:  # a source tree that was never installed
    __version__ = "0+unknown"

__all__ = [
    "AsyncClawifi",
    "Clawifi",
    "ClawifiAPIError",
    "ClawifiConfig",
    "ClawifiConfigError",
    "ClawifiDryRunIgnoredError",
    "ClawifiDryRunUnsupportedError",
    "ClawifiError",
    "ClawifiIgnoredFieldsWarning",
    "ClawifiTransportError",
    "__version__",
]
