"""Dunning: a small, production-minded collections agent built on Pydantic AI. Synthetic data only."""

import os

# Keep CLI and test output clean; these only affect Pydantic AI's startup banner and update check.
os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
os.environ.setdefault("PYDANTIC_AI_NO_VERSION_CHECK", "1")

__version__ = "0.1.0"
