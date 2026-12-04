"""(UI) The page's static files: no network, text only as text, the fonts with
their licence, every named file present, and no pack's wording."""
import re
from pathlib import Path

import arf.ui

STATIC = Path(arf.ui.__file__).parent / "static"
# The SVG namespace is a name, not an address the page fetches.
SVG_NAMESPACE = "http://www.w3.org/"


def test_the_page_needs_no_network():
    for f in STATIC.rglob("*"):
        if f.suffix in (".html", ".css", ".js"):
            assert not re.search(r"https?://", f.read_text().replace(SVG_NAMESPACE, "")), f


def test_text_never_reaches_the_dom_as_html():
    files = list(STATIC.glob("*.js"))
    assert files
    for f in files:
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write",
                             f.read_text()), f


def test_the_page_has_no_inline_script_style_or_handler():
    """The server's Content-Security-Policy refuses all three."""
    page = (STATIC / "index.html").read_text()
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", page)
    assert not re.search(r"<style|\sstyle=|\son[a-z]+=", page, re.I)
    for f in STATIC.glob("*.js"):
        assert not re.search(r"""setAttribute\(\s*["'](style|on[a-z]+)["']""", f.read_text()), f


def test_the_switch_for_hidden_cases_is_served_to_both_views():
    assert (STATIC / "hidden.js").is_file()
    for name in ("overview.js", "case.js"):
        assert re.search(r"""\bfrom\s+["']\./hidden\.js["']""", (STATIC / name).read_text()), name


def test_the_scripts_set_no_style_or_handler_through_el():
    """`el()` refuses both at run time; this finds them before a page throws."""
    files = list(STATIC.glob("*.js"))
    assert STATIC / "hidden.js" in files
    for f in files:
        assert not re.search(r"""[{,]\s*["']?(style|on[a-z]+)["']?\s*:""", f.read_text()), f


def test_the_fonts_ship_with_their_licence():
    fonts = STATIC / "fonts"
    assert len(list(fonts.glob("*.woff2"))) == 4 and (fonts / "LICENSE.txt").is_file()
    assert all(f.read_bytes()[:4] == b"wOF2" for f in fonts.glob("*.woff2"))
    assert "SIL Open Font License" in (fonts / "LICENSE.txt").read_text()


def _resolve(name: str, base: Path) -> Path:
    """The file `name` stands for: a `/static/` path under STATIC, any other
    path relative to `base`."""
    if name.startswith("/static/"):
        return STATIC / name[len("/static/"):]
    return (base / name).resolve()


def test_every_file_the_page_names_exists():
    named = []
    page = (STATIC / "index.html").read_text()
    named += [(n, STATIC) for n in re.findall(r"""\b(?:src|href)=["']([^"']+)["']""", page)]
    for f in STATIC.glob("*.js"):
        text = f.read_text()
        named += [(n, f.parent) for n in
                  re.findall(r"""(?:\bfrom|\bimport)\s*\(?\s*["']([^"']+)["']""", text)]
    for f in STATIC.glob("*.css"):
        named += [(n, f.parent) for n in re.findall(r"""url\(\s*["']?([^"')]+)["']?\s*\)""",
                                                     f.read_text())]
    assert any(n == "/static/app.js" for n, _ in named)
    assert any(n.endswith(".woff2") for n, _ in named)
    for name, base in named:
        target = _resolve(name, base)
        assert target.is_file() and target.resolve().is_relative_to(STATIC.resolve()), name


def test_the_page_declares_its_icon():
    page = (STATIC / "index.html").read_text()
    assert re.search(r"""<link rel="icon" href="/static/favicon\.svg" type="image/svg\+xml">""", page)


def test_the_activity_page_shares_the_case_pages_events_table():
    for name in ("activity.js", "events-table.js"):
        assert (STATIC / name).is_file(), name
    for name in ("case-record.js", "activity.js"):
        assert re.search(r"""\bfrom\s+["']\./events-table\.js["']""", (STATIC / name).read_text()), name
    assert "This area will hold the event stream" not in (STATIC / "app.js").read_text()


def test_the_statistics_page_shows_tables_not_charts_trends_or_money():
    assert (STATIC / "statistics.js").is_file()
    assert re.search(r"""\bfrom\s+["']\./statistics\.js["']""", (STATIC / "app.js").read_text())
    assert "This area will hold tokens" not in (STATIC / "app.js").read_text()
    text = (STATIC / "statistics.js").read_text()
    for word in ("chart", "trend", "$"):
        assert word not in text.lower(), word


def test_the_instance_page_is_served_in_place_of_the_placeholder():
    assert (STATIC / "instance.js").is_file()
    app = (STATIC / "app.js").read_text()
    assert re.search(r"""\bfrom\s+["']\./instance\.js["']""", app)
    assert "This area will hold" not in app


def test_the_instance_page_says_what_a_packs_row_shows_and_not_what_a_removal_takes():
    """Shared artifacts stay when a pack is removed, and the service's copies
    and the working directories are not in the row: the row is no removal's
    plan, and the page names the skill that shows one."""
    text = (STATIC / "instance.js").read_text()
    assert "would go if it were removed" not in text
    assert "/arf:remove-pack" in text


def test_the_case_page_names_its_six_sections():
    text = (STATIC / "case.js").read_text()
    for name in ("Result", "Evidence", "Path", "Decisions", "Cost", "Record"):
        assert name in text


def test_no_pack_wording_in_the_page():
    for f in [*STATIC.rglob("*.js"), STATIC / "index.html", STATIC / "carbon.css"]:
        assert not re.search(r"blocks|covering", f.read_text(), re.I), f


def test_a_units_state_is_a_tag_with_its_word_and_the_tone_design_md_gives_it():
    text = (STATIC / "dom.js").read_text()
    for state, label, tone in (("held", "Working", "work"), ("published", "Published", "ok"),
                               ("handed_back", "Handed back", "dead"),
                               ("withdrawn", "Withdrawn", "idle"), ("lapsed", "Lapsed", "dead"),
                               ("stopped", "Stopped", "idle")):
        assert re.search(rf"""\b{state}: \["{label}", "{tone}"\]""", text), state


def test_a_publications_reference_is_a_link_only_where_it_shows_where_it_goes():
    """A reference is text from a pack's command: a link only when it parses
    as an https address without credentials whose href is the reference
    itself, opening a new tab that cannot reach back to the page, and named
    in full. The repository runs no JavaScript in its tests, so this checks
    that the rule's parts are present; the browser check exercises them."""
    text = (STATIC / "case-result.js").read_text()
    assert re.search(r"new URL\(", text) and re.search(r"""\.protocol\s*!==\s*["']https:["']""", text)
    assert re.search(r"\.username\b", text) and re.search(r"\.password\b", text)
    assert re.search(r"\.href\s*!==\s*", text) and re.search(r"\.trim\(\)", text)
    assert re.search(r"""target:\s*["']_blank["']""", text)
    assert re.search(r"""rel:\s*["']noopener noreferrer["']""", text)
    assert re.search(r"""["']aria-label["']:\s*`\$\{[a-z]+\} \(opens in a new tab\)`""", text)


def test_a_stopped_run_says_why_where_its_state_is_shown():
    """Stopped is shown whenever the record says so, an empty reason included;
    the line with the reason only when there is one."""
    text = (STATIC / "case.js").read_text()
    assert re.search(r"\bs\.stopped\s*!==\s*null\s*\?\s*tag\(\"stopped\"\)", text)
