import pathlib
import shutil

import pytest

from arf.cyoda.instance import CyodaInstance
from arf.ledger import FileLedger
from arf.registry import PackRegistry
from arf.service import LedgerService
from helpers import TenantPool, free_ports, install_desk

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures"


def pytest_configure(config):
    config.addinivalue_line("markers", "slow: moves enough data to stand out in --durations")


@pytest.fixture(autouse=True)
def no_store_choice(monkeypatch):
    """No test inherits a store choice from the environment it runs in."""
    monkeypatch.delenv("ARF_STORE", raising=False)


@pytest.fixture
def packs_root(tmp_path):
    """The project's packs: a private copy of the fixture packs, which tests
    edit as an agent could. It is the source the registry copied them from. The
    fixture packs that tests of their own contract load directly (`desk-pack`)
    are not among them."""
    root = tmp_path / "project" / "packs"
    shutil.copytree(FIXTURES, root, ignore=shutil.ignore_patterns("desk-pack"))
    return root


@pytest.fixture
def registry(tmp_path, packs_root):
    """The service's registry, with every pack in `packs_root` registered (other
    fixture directories, such as transcripts, are not packs)."""
    packs = PackRegistry(tmp_path / "data", sources=packs_root)
    for source in sorted(packs_root.iterdir()):
        if (source / "pack.toml").is_file():
            packs.register(source)
    return packs


@pytest.fixture
def svc(tmp_path, registry, packs_root):
    return LedgerService(FileLedger(tmp_path / "ledger"), registry, project_dir=packs_root.parent)


@pytest.fixture
def svc_desk(tmp_path, registry, packs_root):
    """Like `svc`, with the desk pack in the project's packs and the workspace
    directory the pack names, `<project>/workspace/desk`."""
    install_desk(packs_root)
    registry.register(packs_root / "desk-pack")
    service = LedgerService(FileLedger(tmp_path / "ledger"), registry,
                            project_dir=packs_root.parent)
    return service


@pytest.fixture(scope="session")
def cyoda(tmp_path_factory):
    """One provisioned cyoda-go instance for the whole test session, in a
    temporary data directory, on free ports. Tests share its tenant."""
    http_port, grpc_port, admin_port = free_ports(3)
    instance = CyodaInstance(tmp_path_factory.mktemp("data"), shutil.which("cyoda"),
                             http_port=http_port, grpc_port=grpc_port, admin_port=admin_port)
    try:
        instance.provision()
        yield instance
    finally:
        instance.stop()


@pytest.fixture(scope="session")
def tenant_pool(cyoda, tmp_path_factory):
    return TenantPool(cyoda, tmp_path_factory.mktemp("tenants"))


@pytest.fixture
def new_tenant(tenant_pool):
    """Lends this test empty tenants of the session's instance: each call
    returns a client of another one. They go back to the pool afterwards."""
    lent = []

    def take():
        lent.append(tenant_pool.take())
        return lent[-1]

    yield take
    tenant_pool.free.extend(lent)
