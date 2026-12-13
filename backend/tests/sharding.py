"""CI test sharding plugin, loaded from tests/conftest.py (pytest_plugins)."""
import os

import pytest


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    """ECALT_SHARD="i/n" keeps shard i (1-based) of n; unset runs everything.

    Runs last, so after -m filtering. Tests are dealt round-robin in collection
    order (deterministic), which balances shards even though one file holds two
    thirds of the schools_db tests. Safe because the DB fixtures are per test
    (truncate after each) or per session (schema build), never per module."""
    spec = os.environ.get("ECALT_SHARD")
    if not spec:
        return
    index, total = (int(x) for x in spec.split("/"))
    if not 1 <= index <= total:
        raise pytest.UsageError(f"ECALT_SHARD={spec!r}: need 1 <= i <= n")
    keep = [item for pos, item in enumerate(items) if pos % total == index - 1]
    drop = [item for pos, item in enumerate(items) if pos % total != index - 1]
    if drop:
        config.hook.pytest_deselected(items=drop)
        items[:] = keep
