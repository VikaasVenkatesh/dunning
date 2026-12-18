from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic_ai import models

from dunning import db, seed
from dunning.config import Policy, load_policy

# No test may call a real model API.
models.ALLOW_MODEL_REQUESTS = False


@pytest.fixture
def policy() -> Policy:
    return load_policy()


@pytest.fixture
def conn(tmp_path: Path, policy: Policy) -> Iterator[sqlite3.Connection]:
    c = db.connect(tmp_path / "test.db")
    seed.seed(c, policy.today)
    yield c
    c.close()
