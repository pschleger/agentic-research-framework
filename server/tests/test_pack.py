"""Pack manifests: loading, validation and checker command lines."""
import pathlib
import shutil

import pytest

from arf.pack import RESERVED_PARAMS, PackError, load_pack
from arf.selftest import run_fixtures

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


def test_check_argv_takes_the_parameters_of_an_instance_the_pack_does_not_list(tmp_path):
    pack = load_pack(DESK)
    argv = pack.check_argv("u-1", tmp_path / "c", params={"n": "8"}, workspace=tmp_path)
    assert argv[argv.index("--n") + 1] == "8"
    with pytest.raises(KeyError):
        pack.check_argv("u-1", tmp_path / "c", workspace=tmp_path)


def test_a_sources_unit_id_is_checked_on_its_own():
    source = load_pack(DESK).source
    assert source.id_problem("u-12") is None
    assert "does not match" in source.id_problem("u-12\n")
    assert "does not match" in source.id_problem(12)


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


def test_pequalnp_conforms():
    pack = load_pack(REPO / "packs" / "pequalnp")
    assert pack.tiers() == ["any", "warmup", "solid", "hard", "open"]
    assert all(pack.sourced(tier) for tier in pack.tiers())
    assert pack.checker_sha256 and len(pack.checker_authors) >= 2
    assert pack.workspace is not None and pack.publish is not None


@pytest.mark.xfail(raises=PackError, strict=True,
                   reason="packs/event-totals is not yet brought to the manifest schema "
                          "(docs/superpowers/specs/2026-11-28-plugin-core-design.md, section 5)")
def test_event_totals_conforms():
    load_pack(REPO / "packs" / "event-totals")


DESK = HERE / "fixtures" / "desk-pack"


def edited_desk(tmp_path, edit):
    root = tmp_path / "pack"
    shutil.copytree(DESK, root)
    manifest = root / "pack.toml"
    manifest.write_text(edit(manifest.read_text(encoding="utf-8")), encoding="utf-8")
    return root


def desk_problems(tmp_path, edit):
    with pytest.raises(PackError) as err:
        load_pack(edited_desk(tmp_path, edit))
    return err.value.problems


def test_a_pack_without_the_new_tables_loads_as_before():
    pack = load_pack(TOY)
    assert pack.source is None
    assert pack.standing_acceptance is False
    assert pack.publish is None
    assert pack.workspace is None
    assert pack.precondition is None
    assert pack.check_timeout == 600
    assert pack.check_env == ()
    assert not pack.sourced("smoke")


def test_a_sourced_tier_names_no_instances():
    pack = load_pack(DESK)
    assert pack.sourced("solid")
    assert pack.instances("solid") == []
    assert pack.source_params("solid") == {"level": "solid"}
    assert pack.source.id.fullmatch("u-12")
    assert set(pack.source.params) == {"n"}
    assert pack.source.reasons == ("too_hard", "other")
    assert (pack.source.beat_interval_s, pack.source.timeout_s) == (300, 120)
    assert pack.standing_acceptance is True
    assert pack.publish.timeout_s == 600
    assert pack.workspace.path == "workspace/desk"
    assert pack.workspace.revision[:3] == ["git", "-C", "{workspace}"]
    assert pack.precondition[-2:] == ["--workspace", "{workspace}"]
    assert (pack.check_timeout, pack.check_env) == (600, ("HOME",))


def test_a_tier_with_both_a_source_and_instances_is_a_problem(tmp_path):
    problems = desk_problems(tmp_path, lambda t: t.replace(
        'source = { level = "solid" }',
        'source = { level = "solid" }\ninstances = [{ id = "x", params = { n = "1" } }]'))
    assert any("[tiers.solid]" in p and "source" in p and "instances" in p for p in problems)


def test_a_sourced_tier_needs_a_source_table(tmp_path):
    problems = desk_problems(tmp_path, lambda t: t.replace("[source]\n", "[sourcex]\n", 1)
                             .replace("[source.params]", "[sourcex.params]"))
    assert any("[tiers.solid]" in p and "[source]" in p for p in problems)


def test_source_commands_may_use_only_their_placeholders(tmp_path):
    problems = desk_problems(tmp_path, lambda t: t.replace(
        '"--unit", "{unit}"]\nrelease', '"--unit", "{unit}", "{reason}"]\nrelease'))
    assert any("[source] beat" in p and "{reason}" in p for p in problems)
    problems = desk_problems(tmp_path / "b", lambda t: t.replace('"--level", "{level}"]',
                                                              '"--level", "{other}"]'))
    assert any("[source] next" in p and "{other}" in p for p in problems)
    problems = desk_problems(tmp_path / "c", lambda t: t.replace(
        '"--candidate", "{candidate}"]\ntimeout_s = 600', '"--candidate", "{reason}"]\ntimeout_s = 600'))
    assert any("[publish] command" in p and "{reason}" in p for p in problems)


def test_a_checker_command_may_use_the_sources_parameters(tmp_path):
    load_pack(DESK)
    problems = desk_problems(tmp_path, lambda t: t.replace('"{n}"', '"{other}"'))
    assert any("[checker] command" in p and "{other}" in p for p in problems)


def test_a_pattern_that_does_not_compile_is_a_problem(tmp_path):
    problems = desk_problems(tmp_path, lambda t: t.replace('"^u-[0-9]+$"', '"u-("'))
    assert any("[source] id" in p for p in problems)
    problems = desk_problems(tmp_path / "b", lambda t: t.replace('"^[0-9]+$"', '"[0-9"'))
    assert any("[source.params] n" in p for p in problems)


@pytest.mark.parametrize("path", ["/abs", "../x", "a/../../x"])
def test_workspace_path_must_be_relative_and_stay_in_the_project(tmp_path, path):
    problems = desk_problems(tmp_path, lambda t: t.replace("workspace/desk", path))
    assert any("[workspace] path" in p for p in problems)


def test_a_workspace_placeholder_needs_a_workspace_table(tmp_path):
    def drop(text):
        head, _, rest = text.partition("[workspace]\n")
        return head + rest.partition("\n\n")[2]
    problems = desk_problems(tmp_path, drop)
    assert any("{workspace}" in p and "[workspace]" in p for p in problems)


def test_publish_needs_a_command(tmp_path):
    problems = desk_problems(tmp_path, lambda t: t.replace("[publish]\ncommand", "[publish]\ncommandx"))
    assert any("[publish] is missing command" in p for p in problems)


@pytest.mark.parametrize("old, new, where", [
    ("beat_interval_s = 300", "beat_interval_s = 0", "[source] beat_interval_s"),
    ("timeout_s = 120", 'timeout_s = "x"', "[source] timeout_s"),
    ("timeout_s = 600\n\n[workspace]", "timeout_s = -1\n\n[workspace]", "[publish] timeout_s"),
    ("timeout_s = 600\nenv", "timeout_s = 1.5\nenv", "[checker] timeout_s"),
    ("timeout_s = 600\nenv", "timeout_s = true\nenv", "[checker] timeout_s"),
    ("beat_interval_s = 300", "beat_interval_s = true", "[source] beat_interval_s"),
])
def test_beat_interval_and_timeouts_are_positive_integers(tmp_path, old, new, where):
    problems = desk_problems(tmp_path, lambda t: t.replace(old, new))
    assert any(where in p for p in problems)


def test_check_env_names_are_plain_variable_names(tmp_path):
    problems = desk_problems(tmp_path, lambda t: t.replace('env = ["HOME"]', 'env = ["A=B"]'))
    assert any("[checker] env" in p for p in problems)


def test_source_and_publish_name_their_own_environment(tmp_path):
    pack = load_pack(DESK)
    assert pack.source.env == () and pack.source_env == () and pack.publish.env == ()
    assert load_pack(TOY).source_env == ()
    root = edited_desk(tmp_path, lambda t: t.replace(
        'reasons = ["too_hard", "other"]', 'reasons = ["too_hard", "other"]\nenv = ["DESK_TOKEN"]')
        .replace("timeout_s = 600\n\n[workspace]", 'timeout_s = 600\nenv = ["GH_TOKEN"]\n\n[workspace]'))
    pack = load_pack(root)
    assert pack.source.env == ("DESK_TOKEN",) and pack.source_env == ("DESK_TOKEN",)
    assert pack.publish.env == ("GH_TOKEN",) and pack.check_env == ("HOME",)


@pytest.mark.parametrize("table, old", [
    ("[source] env", 'reasons = ["too_hard", "other"]'),
    ("[publish] env", "timeout_s = 600\n\n[workspace]"),
])
@pytest.mark.parametrize("env", ['["A=B"]', '"HOME"', "[1]"])
def test_source_and_publish_env_names_are_plain_variable_names(tmp_path, table, old, env):
    tail = "\n\n[workspace]" if "workspace" in old else ""
    head = old[:-len(tail)] if tail else old
    problems = desk_problems(tmp_path, lambda t: t.replace(old, f"{head}\nenv = {env}{tail}"))
    assert any(f"{table} must be a list of plain variable names" in p for p in problems)


def test_fill_command_refuses_a_placeholder_with_no_value():
    pack = load_pack(DESK)
    argv = pack.fill_command(pack.source.beat, workspace="/w", unit="u-1")
    assert argv[1] == f"{DESK}/desk.py" and argv[-1] == "u-1"
    with pytest.raises(ValueError, match="unit"):
        pack.fill_command(pack.source.beat, workspace="/w")


def test_the_workspace_fills_into_a_check_and_a_reproduce_command(tmp_path):
    def uses_workspace(text):
        return (text.replace('"--n", "{n}"', '"--n", "{n}", "--in", "{workspace}"')
                .replace('review]\nrequired = 0\nreproduce = ["python3", "{pack}/reproduce.py"',
                         'review]\nrequired = 0\nreproduce = ["python3", "{pack}/reproduce.py", "{workspace}"'))
    pack = load_pack(edited_desk(tmp_path, uses_workspace))
    assert "{workspace}" in pack.command and "{workspace}" in pack.reproduce
    argv = pack.reproduce_argv(tmp_path / "c", tmp_path / "t", workspace=tmp_path / "w")
    assert str(tmp_path / "w") in argv
    # a pack that does not use it, and a caller that passes none, are unchanged
    toy = load_pack(TOY)
    assert toy.reproduce_argv(tmp_path / "c", tmp_path / "t") == \
        toy.reproduce_argv(tmp_path / "c", tmp_path / "t", workspace=tmp_path / "w")
    assert toy.check_argv("i1", tmp_path / "c") == toy.check_argv("i1", tmp_path / "c",
                                                                  workspace=tmp_path / "w")
    assert str(tmp_path / "w") in pack.fill_command(pack.command, n="1", candidate="c", checker="k",
                                                    workspace=tmp_path / "w")


def test_a_checker_or_reproduce_workspace_needs_a_workspace_table(tmp_path):
    def drop(text):
        head, _, rest = text.partition("[workspace]\n")
        return head + rest.partition("\n\n")[2]
    def both(text):
        return (drop(text).replace('"--n", "{n}"', '"--n", "{n}", "{workspace}"')
                .replace('"{pack}/reproduce.py"', '"{pack}/reproduce.py", "{workspace}"'))
    problems = desk_problems(tmp_path, both)
    assert any("[checker] command" in p and "{workspace}" in p for p in problems)
    assert any("[review] reproduce" in p and "{workspace}" in p for p in problems)


def test_a_source_matches_ids_and_parameters_in_full():
    source = load_pack(DESK).source
    assert source.problems("u-12", {"n": "5"}) == []
    assert source.problems("u-12 x", {"n": "5"})
    assert source.problems("x-u-12", {"n": "5"})
    assert any("id" in p for p in source.problems("u-12\n", {"n": "5"}))
    assert any("n" in p for p in source.problems("u-12", {"n": "5\n"}))
    assert any("n" in p for p in source.problems("u-12", {"n": "5 "}))
    assert any("'n'" in p and "missing" in p for p in source.problems("u-12", {}))
    assert any("'n'" in p for p in source.problems("u-12", {"n": 5}))


def test_an_unanchored_pattern_still_matches_in_full(tmp_path):
    pack = load_pack(edited_desk(tmp_path, lambda t: t.replace('"^u-[0-9]+$"', '"u-[0-9]+"')))
    assert pack.source.problems("u-1", {"n": "1"}) == []
    assert pack.source.problems("u-1x", {"n": "1"})
    assert pack.source.problems("zu-1", {"n": "1"})


@pytest.mark.parametrize("key", ["pack", "workspace", "unit", "reason", "candidate",
                                 "checker", "heldout"])
def test_a_tier_source_key_may_not_be_a_built_in_name(tmp_path, key):
    problems = desk_problems(tmp_path, lambda t: t.replace('source = { level = "solid" }',
                                                           f'source = {{ level = "solid", {key} = "x" }}'))
    assert any("[tiers.solid]" in p and f"'{key}'" in p for p in problems)


@pytest.mark.parametrize("path", [".", "./.", "./"])
def test_workspace_path_may_not_be_the_project_directory(tmp_path, path):
    problems = desk_problems(tmp_path, lambda t: t.replace("workspace/desk", path))
    assert any("[workspace] path" in p for p in problems)


def test_the_desk_pack_passes_its_own_self_test():
    pack = load_pack(DESK)
    results = run_fixtures(pack.fixtures_path, pack.selftest_argv())
    assert len(results) == 4 and all(r.passed for r in results)


@pytest.mark.parametrize("name", sorted(RESERVED_PARAMS))
def test_a_source_param_may_not_be_a_built_in_name(tmp_path, name):
    problems = desk_problems(tmp_path, lambda t: t.replace('n = "^[0-9]+$"',
                                                           f'n = "^[0-9]+$"\n{name} = "^x$"'))
    assert any("[source.params]" in p and f"'{name}'" in p for p in problems)
