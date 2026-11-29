"""The plugin the launcher loads: its manifest, MCP entry, hook declarations,
agents and skills, and that the installed package carries them."""
import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from arf.reports import OWNER_TOOLS, ROLE_OF_AGENT_TYPE, TOOL_PREFIX
from arf.service import ENTITLED

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parent.parent
PLUGIN = REPO / "server" / "arf" / "plugin"
HOOK_URL = "http://127.0.0.1:47615/hook"
AGENTS = ("worker", "referee", "checker-author")
SKILLS = ("run", "status", "pack", "conformance")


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
    servers = json.loads((PLUGIN / ".mcp.json").read_text())["mcpServers"]
    assert servers == {"ledger": {"type": "http", "url": "http://127.0.0.1:47615/mcp"}}
    json.loads((PLUGIN / "hooks" / "hooks.json").read_text())


def test_hooks_are_http_reports_only():
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]
    assert set(hooks) == {"PreToolUse", "UserPromptSubmit", "SubagentStop", "Stop"}
    for event, groups in hooks.items():
        assert groups, f"{event} has no hooks"
        for group in groups:
            for hook in group["hooks"]:
                assert hook == {"type": "http", "url": HOOK_URL}, (event, hook)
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


def test_plugin_files_ship_in_the_wheel(tmp_path):
    subprocess.run([shutil.which("uv") or "uv", "build", "--project", str(REPO / "server"), "--wheel",
                    "--out-dir", str(tmp_path)], check=True, capture_output=True)
    [wheel] = tmp_path.glob("*.whl")
    names = set(zipfile.ZipFile(wheel).namelist())
    for path in ("arf/plugin/.claude-plugin/plugin.json", "arf/plugin/.mcp.json",
                 "arf/plugin/hooks/hooks.json"):
        assert path in names
    for agent in AGENTS:
        assert f"arf/plugin/agents/{agent}.md" in names
    for skill in SKILLS:
        assert f"arf/plugin/skills/{skill}/SKILL.md" in names


def test_repository_root_is_not_a_plugin():
    assert not (REPO / ".claude-plugin").exists()
    assert not (REPO / ".mcp.json").exists()
    assert not (REPO / "hooks" / "hooks.json").exists()


def test_using_names_the_residual_risks():
    headings = {line.lstrip("#").strip()
                for line in (REPO / "docs" / "USING.md").read_text(encoding="utf-8").splitlines()
                if line.startswith("#")}
    assert {"Without a session sandbox", "What an agent can still do"} <= headings


def skill_text(skill):
    return (PLUGIN / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")


def test_conformance_headless_commands_put_the_prompt_before_the_options():
    """`--allowedTools` takes every following word as a tool name, so a prompt
    after it would never be read as the prompt."""
    commands = [line for line in skill_text("conformance").splitlines()
                if line.startswith("arf -- -p")]
    assert len(commands) == 2
    for command in commands:
        assert command.startswith('arf -- -p "Call the tool ')
        assert command.rstrip().endswith(("bypassPermissions",
                                          "--allowedTools mcp__plugin_arf_ledger__accept_result"))


def test_status_skill_reports_the_store_and_sandbox_and_returns_to_the_working_run():
    text = skill_text("status")
    assert "the ledger store (`cyoda` or `file`)" in text and "execution sandbox" in text
    assert "call `run_state` with the working run's ID" in text


def test_run_skill_names_model_and_effort_for_each_dispatch():
    assert "Name the model and the effort for each dispatch." in skill_text("run")


def test_ci_fails_when_the_linux_sandbox_is_not_bubblewrap():
    workflow = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    step = workflow[workflow.index("Bubblewrap sandbox is available"):
                    workflow.index("Seatbelt sandbox is available")]
    assert "continue-on-error" not in workflow
    assert '!= "bubblewrap"' in step and "exit 1" in step
