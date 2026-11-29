"""The server's registered pack copies."""
import pathlib
import shutil

import pytest

from arf.pack import PackError, tree_hash
from arf.registry import DirectoryPacks, PackChanged, PackRegistry

TOY = pathlib.Path(__file__).resolve().parent / "fixtures" / "toy-pack"


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "project" / "packs" / "toy-pack"
    shutil.copytree(TOY, root)
    return root


@pytest.fixture
def registry(tmp_path):
    return PackRegistry(tmp_path / "data")


def files(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def test_register_copies_the_tree(registry, source):
    pack = registry.register(source)
    digest = tree_hash(source)
    copy = registry.at("toy-pack", digest)
    assert copy.root != source and pack.root == copy.root
    assert files(copy.root) == files(source)
    assert all((copy.root / f).read_bytes() == (source / f).read_bytes() for f in files(source))
    assert copy.tree_hash() == digest
    assert registry.current("toy-pack").root == copy.root
    assert registry.source("toy-pack") == source
    assert registry.names() == ["toy-pack"]


def test_changed_pack_needs_acceptance(registry, source):
    old = registry.register(source).tree_hash()
    (source / "SPEC.md").write_text("A different specification.\n")
    with pytest.raises(PackChanged) as raised:
        registry.register(source)
    assert raised.value.changes == ["modified: SPEC.md"]
    assert registry.current("toy-pack").tree_hash() == old

    new = registry.register(source, accept_changes=True)
    assert new.tree_hash() != old
    assert registry.current("toy-pack").tree_hash() == new.tree_hash()
    assert registry.at("toy-pack", old).spec_path.read_text() != "A different specification.\n"


def test_changes_name_added_and_removed_files(registry, source):
    registry.register(source)
    (source / "reproduce.py").unlink()
    (source / "fixtures" / "T06").mkdir()
    (source / "fixtures" / "T06" / "case.toml").write_text("args = []\n")
    with pytest.raises(PackChanged) as raised:
        registry.register(source)
    assert raised.value.changes == ["added: fixtures/T06/case.toml", "removed: reproduce.py"]


def test_invalid_pack_is_not_registered(registry, source, tmp_path):
    registry.register(source)
    broken = tmp_path / "broken"
    shutil.copytree(TOY, broken)
    manifest = broken / "pack.toml"
    manifest.write_text(manifest.read_text().replace('name = "toy-pack"', 'name = "other"')
                        .replace('spec = "SPEC.md"', 'spec = "MISSING.md"'))
    with pytest.raises(PackError):
        registry.register(broken)
    assert registry.names() == ["toy-pack"]


def test_unknown_names_raise_key_error(registry, source):
    registry.register(source)
    for call in (lambda: registry.current("other"), lambda: registry.source("other"),
                 lambda: registry.at("other", tree_hash(source)),
                 lambda: registry.at("toy-pack", "0" * 64),
                 lambda: registry.current("../toy-pack")):
        with pytest.raises(KeyError):
            call()


def test_tree_hash_covers_every_file(source):
    before = tree_hash(source)
    (source / "fixtures" / "T01" / "candidate.txt").write_text("8\n")
    assert tree_hash(source) != before


def test_directory_packs_read_from_disk(source):
    packs = DirectoryPacks(source.parent)
    assert packs.names() == ["toy-pack"]
    assert packs.current("toy-pack").root == packs.source("toy-pack") == source
    (source / "SPEC.md").write_text("edited")
    assert packs.at("toy-pack", "0" * 64).spec_path.read_text() == "edited"
    with pytest.raises(KeyError):
        packs.current("other")


@pytest.fixture
def secrets(tmp_path):
    """Files of the data directory that a pack must never take in."""
    cyoda = tmp_path / "data" / "cyoda"
    heldout = tmp_path / "data" / "heldout"
    cyoda.mkdir(parents=True)
    heldout.mkdir()
    (cyoda / "client.json").write_text('{"client_secret": "s3cret"}')
    (heldout / "answers.txt").write_text("held out: s3cret")
    return cyoda / "client.json", heldout


def holds_secret(root):
    return [p for p in root.rglob("*") if p.is_file() and b"s3cret" in p.read_bytes()]


def test_pack_with_symbolic_links_is_refused(registry, source, secrets, tmp_path):
    client, heldout = secrets
    (source / "fixtures" / "notes.txt").symlink_to(client)
    (source / "extra").symlink_to(heldout)
    with pytest.raises(PackError) as raised:
        registry.register(source)
    assert raised.value.problems == [
        "extra is a symbolic link; a pack holds only files and directories",
        "fixtures/notes.txt is a symbolic link; a pack holds only files and directories"]
    assert registry.names() == []
    assert holds_secret(tmp_path / "data" / "packs") == []


def test_link_added_to_a_registered_pack_is_refused(registry, source, secrets, tmp_path):
    client, _ = secrets
    old = registry.register(source).tree_hash()
    (source / "SPEC.md").unlink()
    (source / "SPEC.md").symlink_to(client)
    for accept in (False, True):
        with pytest.raises(PackError, match="SPEC.md is a symbolic link"):
            registry.register(source, accept_changes=accept)
    assert registry.current("toy-pack").tree_hash() == old
    assert holds_secret(tmp_path / "data" / "packs") == []


def test_pack_directory_that_is_a_link_is_refused(registry, source, tmp_path):
    link = tmp_path / "project" / "packs" / "linked"
    link.symlink_to(source)
    with pytest.raises(PackError, match="is a symbolic link"):
        registry.register(link)
    assert registry.names() == []


def test_tree_hash_refuses_a_link(source, secrets):
    (source / "fixtures" / "T01" / "link").symlink_to(secrets[0])
    with pytest.raises(PackError, match="fixtures/T01/link is a symbolic link"):
        tree_hash(source)
