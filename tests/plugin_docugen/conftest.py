"""Fixtures: a made-up key (new in every run), and a stand-in key API that accepts it."""

from __future__ import annotations

import secrets
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

# the plugin's code is run in place (it is never installed), so its folder goes on the path here
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plugins" / "fibtec-docugen"))

from stand_in_key_api import StandIn  # noqa: E402


@pytest.fixture(scope="session")
def api_key() -> str:
    """A made-up key, built at run time so that no key-shaped literal is in the repository, and
    different in every run so that a copy of it found anywhere is from this run."""
    return "dgk_" + "tst" + secrets.token_hex(3) + "_" + secrets.token_urlsafe(32)


@pytest.fixture
def stand_in(api_key: str) -> Iterator[StandIn]:
    server = StandIn(key=api_key).start()
    try:
        yield server
    finally:
        server.stop()
