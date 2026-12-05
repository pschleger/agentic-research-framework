import pytest

from helpers import CyodaStores, FileStores, needs_cyoda


@pytest.fixture
def ledgers(tmp_path):
    """Where the test's ledgers are kept: files. The guards are the shared
    event-sourced base's, so each rule is pinned once, on this store."""
    return FileStores(tmp_path)


@pytest.fixture(params=["file", pytest.param("cyoda", marks=needs_cyoda)])
def both_stores(request, tmp_path):
    """Where the test's ledgers are kept: files, or (C) cyoda-go tenants. For
    the tests of what each store keeps and gives back when reopened."""
    if request.param == "file":
        return FileStores(tmp_path)
    return CyodaStores(request.getfixturevalue("new_tenant"), tmp_path)
