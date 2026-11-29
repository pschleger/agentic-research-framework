import socket

import pytest

from arf.cyoda.instance import CyodaInstance


def free_ports(count: int) -> list[int]:
    """Distinct ports that were free on 127.0.0.1 a moment ago."""
    sockets = [socket.socket() for _ in range(count)]
    try:
        for s in sockets:
            s.bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in sockets]
    finally:
        for s in sockets:
            s.close()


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
