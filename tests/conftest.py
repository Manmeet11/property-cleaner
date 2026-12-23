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
