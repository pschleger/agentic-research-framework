import shutil

import pytest

from arf.ui.source import UiProject
from make_demo import make_demo


@pytest.fixture(scope="module")
def demo_kept(tmp_path_factory):
    """The demo `demo` copies, made once for the module and shared read-only:
    its root and the three run IDs."""
    root = tmp_path_factory.mktemp("demo") / "demo"
    return root, make_demo(root)


@pytest.fixture
def demo(tmp_path, demo_kept):
    """A project on the file store with an ended run, a run under review and a
    run with one attempt awaiting acceptance: its root and the three run IDs.
    The project is the test's own copy, which it may change."""
    kept, runs = demo_kept
    root = tmp_path / "demo"
    shutil.copytree(kept, root, symlinks=True)
    return root, runs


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
