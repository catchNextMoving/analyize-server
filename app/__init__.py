"""Catch Next Moving FastAPI application package."""

import os

_DEFAULT_VERSION = "0.1.0"
__version__ = os.getenv("RELEASE_VERSION", _DEFAULT_VERSION).strip() or _DEFAULT_VERSION
