"""Fixtures: a made-up key (new in every run), and a stand-in key API that accepts it."""

from __future__ import annotations

import secrets
from collections.abc import Iterator

import pytest
from stand_in_key_api import StandIn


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
