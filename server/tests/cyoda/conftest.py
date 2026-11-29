import pytest

from arf.cyoda.instance import CyodaInstance
from helpers import free_ports


@pytest.fixture(scope="session")
def cyoda(tmp_path_factory):
    """One provisioned cyoda-go instance for the whole test session, in a
    temporary data directory, on free ports. Tests share its tenant."""
    http_port, grpc_port, admin_port = free_ports(3)
    instance = CyodaInstance(tmp_path_factory.mktemp("data"), http_port=http_port,
                             grpc_port=grpc_port, admin_port=admin_port)
    try:
        instance.provision()
        yield instance
    finally:
        instance.stop()
