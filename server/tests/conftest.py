import pathlib
import shutil

import pytest

from arf.ledger import FileLedger
from arf.service import LedgerService

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures"


@pytest.fixture
def packs_root(tmp_path):
    """A private copy of the fixture packs: freezing a checker writes into a pack."""
    root = tmp_path / "packs"
    shutil.copytree(FIXTURES, root)
    return root


@pytest.fixture
def svc(tmp_path, packs_root):
    return LedgerService(FileLedger(tmp_path / "ledger"), packs_root)
