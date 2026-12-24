from pathlib import Path

import pytest

from propclean.rules import load_rules

DATA = Path(__file__).resolve().parent.parent / "data"


@pytest.fixture(scope="session")
def rules():
    return load_rules()


@pytest.fixture(scope="session")
def data_dir():
    return DATA


# --- database ---------------------------------------------------------------
# Tests use a fresh SQLite file by default. Set TEST_DATABASE_URL to run the
# same tests against Postgres, e.g. a Neon branch made for testing:
#   TEST_DATABASE_URL=postgresql://...  pytest tests/test_store.py
# Every test drops and recreates the tables, so never point it at production.
import os

from propclean import db
from propclean.store import Store


@pytest.fixture
def store(tmp_path):
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'test.db'}"
    engine = db.make_engine(url)
    db.metadata.drop_all(engine)
    db.init_db(engine)
    yield Store(engine)
    engine.dispose()
