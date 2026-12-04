import pytest

from arf.ui.source import UiProject
from make_demo import make_demo


@pytest.fixture
def demo(tmp_path):
    """A project on the file store with an ended run, a run under review and a
    run with one attempt awaiting acceptance: its root and the three run IDs."""
    root = tmp_path / "demo"
    return root, make_demo(root)


@pytest.fixture(scope="module")
def unit_demo(tmp_path_factory):
    """The demo with the desk pack's two sourced runs (`units`, one unit in
    each state, and `stopped`), read as the UI reads it: the project and the
    run IDs. The tests only read it."""
    root = tmp_path_factory.mktemp("units") / "demo"
    runs = make_demo(root, units=True)
    project = UiProject(root)
    try:
        yield project, runs
    finally:
        project.close()
