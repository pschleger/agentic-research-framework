"""Pack manifests: loading, validation and checker command lines."""
import pathlib
import shutil

import pytest

from arf.pack import PackError, load_pack

HERE = pathlib.Path(__file__).resolve().parent
TOY = HERE / "fixtures" / "toy-pack"
REPO = HERE.parents[1]


def edited_toy(tmp_path, edit):
    root = tmp_path / "pack"
    shutil.copytree(TOY, root)
    manifest = root / "pack.toml"
    manifest.write_text(edit(manifest.read_text(encoding="utf-8")), encoding="utf-8")
    return root


def test_toy_pack_loads():
    pack = load_pack(TOY)
    assert pack.name == "toy-pack"
    assert pack.target_version == 1
    assert [i.id for i in pack.instances("smoke")] == ["i1", "i3"]
    assert [i.id for i in pack.instances("argv")] == ["i2"]
    assert pack.required_reviews == 0


def test_tier_may_override_required_reviews():
    pack = load_pack(TOY)
    assert pack.required_reviews_for("smoke") == 0
    assert pack.required_reviews_for("review") == 2


def test_check_argv_fills_placeholders(tmp_path):
    pack = load_pack(TOY)
    path = tmp_path / "candidate"
    argv = pack.check_argv("i1", path)
    assert argv[:2] == ["python3", str(TOY / "checker.py")]
    assert argv[-6:] == ["--beat", "10", "--floor", "3", "--candidate", str(path)]


def test_param_with_metacharacters_is_one_argument(tmp_path):
    argv = load_pack(TOY).check_argv("i2", tmp_path / "c")
    assert argv[argv.index("--beat") + 1] == "5 ; rm"
    assert len(argv) == 8


def test_heldout_table_names_its_path(tmp_path):
    with pytest.raises(PackError) as raised:
        load_pack(edited_toy(tmp_path / "a", lambda t: t + '\n[heldout]\ndescription = "x"\n'))
    assert raised.value.problems == ["[heldout] is missing path"]
    pack = load_pack(edited_toy(tmp_path / "b", lambda t: t + '\n[heldout]\npath = "../held"\n'))
    assert pack.heldout == "../held"
    assert load_pack(TOY).heldout is None


def test_unmapped_exit_code_is_error():
    pack = load_pack(TOY)
    assert pack.verdict_for(0) == "accepted"
    assert pack.verdict_for(9) == "error"


def test_selftest_argv_stops_at_the_checker():
    assert load_pack(TOY).selftest_argv() == ["python3", str(TOY / "checker.py")]


def test_all_problems_reported(tmp_path):
    def edit(text):
        start, end = text.index("[target]"), text.index("[checker]")
        return (text[:start] + text[end:]).replace('1 = "unmet"', '1 = "nearly"')
    with pytest.raises(PackError) as exc:
        load_pack(edited_toy(tmp_path, edit))
    assert len(exc.value.problems) == 2, exc.value.problems


def test_unknown_placeholder_is_a_problem(tmp_path):
    root = edited_toy(tmp_path, lambda t: t.replace('"{floor}"', '"{ceiling}"'))
    with pytest.raises(PackError) as exc:
        load_pack(root)
    assert any("ceiling" in p for p in exc.value.problems)


@pytest.mark.parametrize("authors", ["", "authors = []\n", 'authors = "a"\n'],
                         ids=["missing", "empty", "not a list"])
def test_shipped_checker_hash_needs_authors(tmp_path, authors):
    root = edited_toy(tmp_path, lambda t: t.replace('sha256 = ""',
                                                    f'sha256 = "{"0" * 64}"\n{authors}'))
    with pytest.raises(PackError) as exc:
        load_pack(root)
    assert any("authors" in p for p in exc.value.problems), exc.value.problems


def test_shipped_checker_authors_are_read(tmp_path):
    root = edited_toy(tmp_path, lambda t: t.replace(
        'sha256 = ""', f'sha256 = "{"0" * 64}"\nauthors = ["a", "b"]'))
    assert load_pack(root).checker_authors == ["a", "b"]
    assert load_pack(TOY).checker_authors == []


def test_content_hash_changes_with_the_spec(tmp_path):
    root = edited_toy(tmp_path, lambda t: t)
    before = load_pack(root).content_hash()
    (root / "SPEC.md").write_text("changed", encoding="utf-8")
    assert load_pack(root).content_hash() != before


def test_covering_designs_conforms():
    pack = load_pack(REPO / "packs" / "covering-designs")
    assert [i.id for i in pack.instances("smoke")] == ["c-5-3-2", "c-7-3-2"]
    assert pack.verdict_for(1) == "unmet"
    for inst in pack.instances("smoke"):
        assert inst.starting is not None and inst.starting.is_file()


def test_event_totals_does_not_conform_yet():
    with pytest.raises(PackError):
        load_pack(REPO / "packs" / "event-totals")
