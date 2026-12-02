import pytest

from make_demo import make_demo


@pytest.fixture
def demo(tmp_path):
    """A project on the file store with an ended run, a run under review and a
    run with one attempt awaiting acceptance: its root and the three run IDs."""
    root = tmp_path / "demo"
    return root, make_demo(root)
