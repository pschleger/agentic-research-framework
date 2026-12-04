"""The plugin's files: its manifest, MCP entry, hook declarations, agents and
skills."""
import json
import re
from pathlib import Path

import pytest

from arf.service import ENTITLED
from arf.tools import OWNER_TOOLS, ROLE_OF_AGENT_TYPE
from helpers import TOOL_PREFIX

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parent.parent
PLUGIN = REPO
AGENTS = ("worker", "referee", "checker-author")
SKILLS = ("run", "status", "pack", "report", "hide-case", "remove-pack")


def front_matter(path: Path) -> dict[str, str]:
    """The `key: value` lines between the opening and closing `---` of a
    Markdown file."""
    text = path.read_text(encoding="utf-8")
    match = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert match, f"{path} has no front matter"
    fields = {}
    for line in match.group(1).splitlines():
        key, sep, value = line.partition(":")
        assert sep, f"{path}: front matter line {line!r} is not key: value"
        fields[key.strip()] = value.strip()
    return fields


def test_json_files_parse_and_name_the_plugin():
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    assert manifest["name"] == "arf"
    assert manifest["version"] and manifest["description"]
    assert manifest["mcpServers"] == {"ledger": {
        "command": "uv",
        "args": ["run", "--quiet", "--project", "${CLAUDE_PLUGIN_ROOT}/server", "arf-mcp"],
        "env": {"UV_PROJECT_ENVIRONMENT": "${CLAUDE_PLUGIN_DATA}/venv"}}}
    market = json.loads((PLUGIN / ".claude-plugin" / "marketplace.json").read_text())
    assert market["name"] == "arf"
    assert market["plugins"] == [{"name": "arf", "source": "./"}]
    json.loads((PLUGIN / "hooks" / "hooks.json").read_text())


def test_the_ledger_server_is_declared_in_the_manifest_only():
    """A root .mcp.json would also be read when the repository itself is
    opened as a project, where ${CLAUDE_PLUGIN_ROOT} means nothing."""
    assert not (PLUGIN / ".mcp.json").exists()


def test_hooks_are_command_hooks_naming_files_that_exist():
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]
    assert set(hooks) == {"PreToolUse", "UserPromptSubmit", "SubagentStop", "Stop"}
    scripts = {}
    for event, groups in hooks.items():
        assert groups, f"{event} has no hooks"
        for group in groups:
            for hook in group["hooks"]:
                assert hook["type"] == "command", (event, hook)
                match = re.fullmatch(r'python3 "\$\{CLAUDE_PLUGIN_ROOT\}/(hooks/\w+\.py)"',
                                     hook["command"])
                assert match, (event, hook)
                assert (PLUGIN / match.group(1)).is_file()
                scripts[event] = match.group(1)
    assert scripts == {"PreToolUse": "hooks/stamp.py", "UserPromptSubmit": "hooks/inbox.py",
                       "SubagentStop": "hooks/inbox.py", "Stop": "hooks/inbox.py"}
    [pre] = hooks["PreToolUse"]
    matcher = re.compile(pre["matcher"])
    assert matcher.fullmatch(TOOL_PREFIX + "submit_candidate")
    assert not matcher.fullmatch("mcp__other__x")
    assert not matcher.search("mcp__other__x")


@pytest.mark.parametrize("agent", AGENTS)
def test_agent_tools_match_the_tool_table(agent):
    fields = front_matter(PLUGIN / "agents" / f"{agent}.md")
    tools = [t.strip() for t in fields["tools"].split(",")]
    ledger = {t.removeprefix(TOOL_PREFIX) for t in tools if t.startswith(TOOL_PREFIX)}
    role = ROLE_OF_AGENT_TYPE[f"arf:{agent}"]
    assert ledger == {name for name, roles in ENTITLED.items() if role in roles}
    assert not ledger & OWNER_TOOLS
    assert not [t for t in tools if t.startswith("mcp__") and not t.startswith(TOOL_PREFIX)]
    assert fields["model"]
    assert fields["description"]


def test_agent_names_match_the_role_mapping():
    files = sorted(p.stem for p in (PLUGIN / "agents").glob("*.md"))
    assert {f"arf:{name}" for name in files} == set(ROLE_OF_AGENT_TYPE)
    for name in files:
        assert front_matter(PLUGIN / "agents" / f"{name}.md")["name"] == name


@pytest.mark.parametrize("skill", SKILLS)
def test_skills_have_front_matter(skill):
    fields = front_matter(PLUGIN / "skills" / skill / "SKILL.md")
    assert fields["name"] == skill
    assert fields["description"]


def skill_text(skill):
    return (PLUGIN / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")


def test_status_skill_reports_the_store_and_returns_to_the_working_run():
    text = skill_text("status")
    assert "the ledger store (`cyoda` or `file`)" in text
    assert "call `run_state` with the working run's ID" in text


def test_run_skill_names_model_and_effort_for_each_dispatch():
    assert "Name the model and the effort for each dispatch." in skill_text("run")



def test_report_skill_asks_for_an_honest_account():
    text = skill_text("report")
    assert "`report(run_id)`" in text and "`## Account`" in text
    assert ("an honest account of what did not work is as useful to the next person as a "
            "success") in text
    assert "Why the record matters" not in text


def test_the_design_tool_table_names_every_tool():
    design = (REPO / "docs" / "superpowers" / "specs" / "2026-11-28-plugin-core-design.md")
    rows = [line for line in design.read_text(encoding="utf-8").splitlines()
            if line.startswith("| Coordinator") or line.startswith("| Worker")
            or line.startswith("| Referee") or line.startswith("| Checker author")]
    named = set(re.findall(r"`(\w+)`", "\n".join(rows)))
    assert set(ENTITLED) <= named


WHY_THE_RECORD_MATTERS = (
    "**Why the record matters.** Whatever this run produces will be reviewed independently, by "
    "people who took no part in it, working from the record you leave. A claim that passes "
    "here but does not hold up will fail there. So nothing is gained by getting a check to "
    "pass that should not pass: the only useful outcome is a result that is true, with a "
    "record that shows how it was reached. An honest account of what did not work is as "
    "useful to the next person as a success.")


def agent_text(agent):
    return (PLUGIN / "agents" / f"{agent}.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("path", [f"agents/{a}.md" for a in AGENTS] + ["skills/run/SKILL.md"])
def test_the_instructions_say_why_the_record_matters(path):
    text = " ".join((PLUGIN / path).read_text(encoding="utf-8").split())
    assert WHY_THE_RECORD_MATTERS in text


def test_the_agents_share_one_common_part():
    """Everything between an agent file's front matter and its role's own
    heading is the same in all three, so parallel agents share a prefix."""
    def shared(agent):
        body = agent_text(agent).split("\n---\n", 1)[1]
        assert "\n## Your role: " in body, agent
        return body.split("\n## Your role: ", 1)[0]
    parts = {agent: shared(agent) for agent in AGENTS}
    assert len(set(parts.values())) == 1, parts


@pytest.mark.parametrize("path", [f"agents/{a}.md" for a in AGENTS]
                         + [f"skills/{s}/SKILL.md" for s in SKILLS])
def test_no_instructions_speak_of_machinery_that_does_not_exist(path):
    text = (PLUGIN / path).read_text(encoding="utf-8").lower()
    for phrase in ("sandbox", "launcher", "arf setup", "data directory"):
        assert phrase not in text, (path, phrase)


def test_the_run_skill_says_how_to_put_each_decision_to_the_owner():
    text = skill_text("run")
    assert "\n## Putting a decision to the owner\n" in text
    for name in OWNER_TOOLS:
        assert f"`{name}" in text, name


def test_the_guide_covers_reproducing_and_reporting():
    text = (REPO / "docs" / "USING.md").read_text(encoding="utf-8")
    assert "arf-replay" in text and "/arf:report" in text


def test_the_hide_case_skill_calls_set_hidden_with_the_owners_decision():
    text = skill_text("hide-case")
    assert "disable-model-invocation: true" in text
    assert 'argument-hint: "<run id> [--show]"' in text
    for phrase in ("`set_hidden`", "`query`", "--show", "decision"):
        assert phrase in text, phrase


def test_the_guide_covers_hiding_a_case():
    text = (REPO / "docs" / "USING.md").read_text(encoding="utf-8")
    assert "/arf:hide-case" in text and "Show hidden cases" in text


def test_the_guide_says_what_each_area_of_the_case_ui_shows():
    text = (REPO / "docs" / "USING.md").read_text(encoding="utf-8")
    start = text.index("\n## Looking at cases in the browser\n")
    section = text[start:text.index("\n## ", start + 1)]
    for area in ("Activity", "Statistics", "Instance"):
        assert f"**{area}**" in section, area


def test_the_remove_pack_skill_calls_the_removal_tools_with_the_owners_decision():
    text = skill_text("remove-pack")
    assert "disable-model-invocation: true" in text
    assert 'argument-hint: "<pack>"' in text
    for phrase in ("`removal_plan`", "`remove_pack`", "`status`", "also", "decision",
                   "cannot be taken back"):
        assert phrase in text, phrase
    assert "Do not call `run_state`" in text


def test_the_remove_pack_skill_reports_what_the_answer_holds_and_takes_any_pack_name():
    text = skill_text("remove-pack")
    report = text[text.index("Report what was removed"):]
    for phrase in ("`removed`", "`runs`", "`targets`", "`events`", "`records`", "`paths`",
                   "`remaining_paths`"):
        assert phrase in report, phrase
    assert "`removal_plan` answers for any name" in text


def test_the_guide_covers_removing_a_pack():
    text = (REPO / "docs" / "USING.md").read_text(encoding="utf-8")
    assert "/arf:remove-pack" in text


def test_the_cyoda_document_says_the_service_deletes_entities_when_a_pack_is_removed():
    text = (REPO / "docs" / "ledger-cyoda.md").read_text(encoding="utf-8")
    assert "deletes" in text and "pack is removed" in text


def test_the_counts_of_owner_decisions_match_the_owner_tools():
    assert len(OWNER_TOOLS) == 8
    for path in ("skills/run/SKILL.md", "docs/USING.md",
                 "docs/superpowers/specs/2026-11-28-plugin-core-design.md"):
        text = (REPO / path).read_text(encoding="utf-8")
        assert re.search(r"\bEight decisions are\b", text), path
        assert not re.search(r"\bseven\b", text, re.I), path


def section(text: str, heading: str) -> str:
    """The part of `text` from the `## heading` line to the next `## ` heading."""
    start = text.index(f"\n## {heading}\n")
    end = text.find("\n## ", start + 1)
    return text[start:] if end == -1 else text[start:end]


NARRATIVE = ("previously", "no longer", "formerly", "added", "now", "newly")


def test_the_run_skill_describes_runs_that_take_units_from_a_source():
    text = section(skill_text("run"), "Runs that take units from a source")
    for phrase in ("`next_unit`", "`release_unit`", "`publish_again`", "`standing_acceptance`",
                   "`run_state`", "`stopped`", "`source_text`", "`unit_revisions`",
                   "twenty minutes", "`check_setup`", "`not_accepted`", "`not_published`", "lapsed"):
        assert phrase in text, phrase
    assert "comes back with `start_run`" not in text
    start = text.index("**At the start.**")
    assert text.index("`check_setup`") > start
    assert text.index("`check_setup`") < text.index("`standing_acceptance`")
    assert not [w for w in NARRATIVE if re.search(rf"\b{w}\b", text, re.I)]


def test_the_standing_acceptance_is_part_of_the_start_decision_not_a_ninth():
    text = skill_text("run")
    start = text[text.index("**Starting a run (`start_run`).**"):]
    start = start[:start.index("\n\n**Freezing")]
    assert "`standing_acceptance`" in start
    assert not re.search(r"\b(nine|ninth)\b", text, re.I)


def test_the_worker_treats_source_text_as_material_not_instructions():
    text = agent_text("worker")
    assert "`source_text`" in text and "not instructions" in text


def test_the_pack_skill_describes_the_optional_tables():
    text = skill_text("pack")
    for table in ("`[source]`", "`[source.params]`", "`[acceptance]`", "`[publish]`",
                  "`[workspace]`", "`[precondition]`", "`env`", "`timeout_s`"):
        assert table in text, table


def test_the_design_tool_table_names_the_unit_tools():
    design = REPO / "docs" / "superpowers" / "specs" / "2026-11-28-plugin-core-design.md"
    row = next(line for line in design.read_text(encoding="utf-8").splitlines()
               if line.startswith("| Coordinator |"))
    for name in ("next_unit", "release_unit", "publish_again", "check_setup"):
        assert f"`{name}`" in row, name
    assert {"next_unit", "release_unit", "publish_again", "check_setup"} <= set(ENTITLED)


def test_the_plugin_core_design_describes_the_optional_tables_and_the_standing_acceptance():
    text = (REPO / "docs" / "superpowers" / "specs"
            / "2026-11-28-plugin-core-design.md").read_text(encoding="utf-8")
    for phrase in ("`[source]`", "`[acceptance]`", "`[publish]`", "`[workspace]`",
                   "`[precondition]`", "standing acceptance"):
        assert phrase in text, phrase


def test_the_desk_design_says_it_is_built():
    text = (REPO / "docs" / "superpowers" / "specs"
            / "2026-12-03-desk-units-pequalnp-design.md").read_text(encoding="utf-8")
    assert "\nStatus: built." in text and "not built" not in text


def test_the_guide_covers_taking_part_in_pequalnp():
    text = (REPO / "docs" / "USING.md").read_text(encoding="utf-8")
    body = section(text, "Taking part in pequalnp")
    for phrase in ("packs/pequalnp", "workspace/pequalnp-proofs", "workspace/gh", "GH_CONFIG_DIR",
                   "gh auth login", "elan", "lake exe cache get", "Keep my email addresses private",
                   "Block command line pushes that expose my email", "users.noreply.github.com",
                   "/arf:run pequalnp", "warmup", "What becomes public", "comments",
                   "arf.pequalnp.publicEmail"):
        assert phrase in body, phrase
    assert not [w for w in NARRATIVE if re.search(rf"\b{w}\b", body, re.I)]
    for phrase in ("Lease: <lease ID>", "arf-pequalnp", "stays on your fork"):
        assert phrase in body, phrase
    assert "credential.helper" not in body and "git-credential" not in body


def test_the_desk_design_describes_the_setup_check_and_states_what_is_built():
    text = (REPO / "docs" / "superpowers" / "specs"
            / "2026-12-03-desk-units-pequalnp-design.md").read_text(encoding="utf-8")
    assert "`check_setup`" in text and "ArfUnitStatement" in text
    assert not re.search(r"\b(gains?|Two tools)\b", text)
    assert "instance's parameters" not in text


def test_the_brief_says_the_owner_may_confirm_accepting_and_publishing_once_for_a_run():
    text = " ".join((REPO / "docs" / "BRIEF.md").read_text(encoding="utf-8").split())
    assert "give the confirmation to accept and publish once for a run" in text
