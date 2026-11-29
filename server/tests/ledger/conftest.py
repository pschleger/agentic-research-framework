import pytest

from helpers import CyodaStores, FileStores, needs_cyoda


@pytest.fixture(params=["file", pytest.param("cyoda", marks=needs_cyoda)])
def ledgers(request, tmp_path):
    """Where the test's ledgers are kept: files, or (C) cyoda-go tenants."""
    if request.param == "file":
        return FileStores(tmp_path)
    return CyodaStores(request.getfixturevalue("new_tenant"), tmp_path)
