"""PostgreSQL is the only persistence implementation exercised by this repository."""

import sys
from pathlib import Path

import pytest

# Keep the shared fixture importable when an independent package selects its own pytest root.
sys.path.insert(
    0, str(Path(__file__).parent / "packages" / "monitoring-audit" / "tests" / "support")
)
from postgres_test_support import isolated_postgres_tests, postgres_test_url  # noqa: E402


@pytest.fixture(autouse=True)
def _postgres_test_databases():
    with isolated_postgres_tests():
        yield


@pytest.fixture
def postgres_url():
    return postgres_test_url()


@pytest.fixture
def postgres_engine(postgres_url):
    from sqlalchemy import create_engine

    engine = create_engine(postgres_url)
    try:
        yield engine
    finally:
        engine.dispose()
