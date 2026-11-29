"""The service's registered pack copies."""
import pathlib
import shutil

import pytest

from arf.pack import PackError, tree_hash
from arf.registry import DirectoryPacks, PackRegistry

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


def test_changed_pack_is_a_new_copy(registry, source):
    old = registry.register(source).tree_hash()
    (source / "SPEC.md").write_text("A different specification.\n")
    new = registry.register(source)
    assert new.tree_hash() != old
    assert registry.current("toy-pack").tree_hash() == new.tree_hash()
    assert registry.at("toy-pack", old).spec_path.read_text() != "A different specification.\n"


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


def test_a_named_pipe_in_a_pack_is_refused_without_waiting(registry, source):
    import os
    os.mkfifo(source / "fixtures" / "pipe")
    with pytest.raises(PackError, match="cannot be copied"):
        registry.register(source)
    assert registry.names() == []


def test_copy_keeps_which_files_are_executable(registry, source):
    (source / "checker.py").chmod(0o755)
    (source / "SPEC.md").chmod(0o644)
    copy = registry.register(source).root
    assert (copy / "checker.py").stat().st_mode & 0o777 == 0o755
    assert (copy / "SPEC.md").stat().st_mode & 0o777 == 0o644


def test_sources_name_the_directory_packs_are_read_from(tmp_path, source):
    registry = PackRegistry(tmp_path / "data", sources=source.parent)
    assert registry.source("toy-pack") == source  # before it is registered
    assert registry.source("not-yet-there") == source.parent / "not-yet-there"
    with pytest.raises(KeyError):
        registry.source("../toy-pack")
    registry.register(source)
    assert registry.current("toy-pack").root != source
