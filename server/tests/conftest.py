import pathlib
import shutil

import pytest

from arf.ledger import FileLedger
from arf.registry import PackRegistry
from arf.service import LedgerService

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures"


@pytest.fixture
def packs_root(tmp_path):
    """The project's packs: a private copy of the fixture packs, which tests
    edit as an agent could. It is the source the registry copied them from."""
    root = tmp_path / "project" / "packs"
    shutil.copytree(FIXTURES, root)
    return root


@pytest.fixture
def registry(tmp_path, packs_root):
    """The server's registry, with every pack in `packs_root` registered (other
    fixture directories, such as transcripts, are not packs)."""
    packs = PackRegistry(tmp_path / "data")
    for source in sorted(packs_root.iterdir()):
        if (source / "pack.toml").is_file():
            packs.register(source)
    return packs


@pytest.fixture
def svc(tmp_path, registry):
    return LedgerService(FileLedger(tmp_path / "ledger"), registry)
