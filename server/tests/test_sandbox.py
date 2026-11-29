"""The execution sandbox: what a program the server runs may not do.

Tests marked with `needs_sandbox` run only where `sandbox-exec` or `bwrap`
can start a sandbox, and are skipped elsewhere.
"""
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from arf import sandbox
from arf.ledger import FileLedger
from arf.pack import PackError, load_pack
from arf.registry import PackRegistry
from arf.service import LedgerService

from helpers import CA1, CA2, COORD, EXEC_PATH, OWNER, TOY, frozen_run, submitted

needs_sandbox = pytest.mark.skipif(sandbox.kind() == "none",
                                   reason="no execution sandbox can start here")
needs_bubblewrap = pytest.mark.skipif(sandbox.kind() != "bubblewrap",
                                      reason="bubblewrap cannot start a sandbox here")

TOY_PACK = Path(__file__).resolve().parent / "fixtures" / TOY


def run_wrapped(workdir, readable, hidden, source, **options):
    """Run a Python program in the sandbox, with the tests' interpreter among
    the programs it may run; return the completed process."""
    argv = sandbox.wrap([sys.executable, "-c", source], workdir, readable, hidden,
                        exec_path=EXEC_PATH, **options)
    return subprocess.run(argv, cwd=workdir, capture_output=True, stdin=subprocess.DEVNULL,
                          timeout=60)


def service_in(data, packs_root, **kwargs):
    """A service whose ledger and pack copies live in `data`, hidden from
    every program it runs, as the server builds it."""
    registry = PackRegistry(data)
    registry.register(packs_root / TOY)
    return LedgerService(FileLedger(data / "ledger"), registry, hidden=[data],
                         exec_path=EXEC_PATH, **kwargs)


def freeze_source(svc, target_id, source):
    """Freeze `source` as the target's checker, under the pack's command."""
    command = svc.pack(TOY).command
    sha = svc.ledger.put_artifact(source.encode())
    for author in (CA1, CA2):
        draft = svc.ledger.create("CheckerDraft", {"target_id": target_id, "sha256": sha,
                                                   "command": command}, author)
    return svc.ledger.freeze_checker(target_id, draft, OWNER)


def with_heldout(packs_root):
    """Give the project's toy pack a [heldout] table and pass `{heldout}` to its checker."""
    manifest = packs_root / TOY / "pack.toml"
    manifest.write_text(manifest.read_text().replace(
        'command = ["python3", "{checker}", ',
        'command = ["python3", "{checker}", "--heldout", "{heldout}", ')
        + '\n[heldout]\ndescription = "A number known only to the checker."\n')


READ_HELDOUT = """import json, pathlib, sys
args = sys.argv[1:]
secret = pathlib.Path(args[args.index("--heldout") + 1], "secret").read_text()
print(json.dumps({"verdict": "better", "score": int(secret)}))
"""


# ---- detection and wrapping ------------------------------------------------

def test_kind_is_one_of_the_three():
    assert sandbox.kind() in ("seatbelt", "bubblewrap", "none")


def test_arf_sandbox_none_forces_none(monkeypatch):
    monkeypatch.setattr(sandbox, "_detect", lambda: "seatbelt")
    assert sandbox.kind() == "seatbelt"
    monkeypatch.setenv("ARF_SANDBOX", "none")
    assert sandbox.kind() == "none"


def test_nothing_is_looked_up_on_path(monkeypatch, tmp_path):
    """`sandbox-exec`, `bwrap` and the probe's command are named by absolute
    path in system directories, whatever PATH holds."""
    for name in ("sandbox-exec", "bwrap", "true"):
        planted = tmp_path / name
        planted.write_text("#!/bin/sh\nexit 0\n")
        planted.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert sandbox._executable("seatbelt") == "/usr/bin/sandbox-exec"
    assert os.path.dirname(sandbox._executable("bubblewrap")) in ("/usr/bin", "/bin")
    tried = []
    monkeypatch.setattr(sandbox, "_started", lambda argv: tried.append(argv) or False)
    assert sandbox._detect.__wrapped__() == "none"
    assert len(tried) == 2
    for argv in tried:
        program, command = argv[0], argv[-1]
        assert os.path.dirname(program) in ("/usr/bin", "/bin")
        assert os.path.dirname(command) in ("/usr/bin", "/bin")
    for mechanism in ("seatbelt", "bubblewrap"):
        monkeypatch.setattr(sandbox, "kind", lambda: mechanism)
        assert os.path.dirname(sandbox.wrap(["x"], tmp_path, [], [])[0]) in ("/usr/bin", "/bin")


def test_wrap_is_identity_without_a_mechanism(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox, "kind", lambda: "none")
    argv = ["python3", "checker.py", "--candidate", "candidate"]
    assert sandbox.wrap(argv, tmp_path, [tmp_path / "r"], [tmp_path / "h"]) == argv


def test_seatbelt_wrap_passes_the_profile_and_ends_the_options(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox, "kind", lambda: "seatbelt")
    argv = ["--not-an-option", "x"]
    wrapped = sandbox.wrap(argv, tmp_path, [], [])
    assert wrapped[0].endswith("sandbox-exec") and wrapped[1] == "-p"
    assert wrapped[2] == sandbox.seatbelt_profile(tmp_path, [], [])
    assert wrapped[3:] == ["--", *argv]


def test_seatbelt_profile_rules_in_order(tmp_path):
    work, hidden = tmp_path / "work", tmp_path / "data"
    given = hidden / "packs" / "toy"
    for d in (work, given):
        d.mkdir(parents=True)
    lines = sandbox.seatbelt_profile(work, [given], [hidden]).splitlines()
    # A sandboxed program can signal only itself: not Cyoda, and not the server.
    assert lines[:5] == ["(version 1)", "(allow default)", "(deny network*)",
                         "(deny signal (target others))", "(deny file-write*)"]
    write = lines.index(f'(allow file-write* (subpath "{work}"))')
    deny = lines.index(f'(deny file-read* (subpath "{hidden}"))')
    allow = lines.index(f'(allow file-read* (subpath "{given}"))')
    assert 4 < write < deny < allow
    # The directories on the way to a given path may be looked up, not listed.
    meta = lines.index(f'(allow file-read-metadata (literal "{hidden / "packs"}"))')
    assert deny < meta
    assert f'(allow file-read-metadata (literal "{hidden}"))' in lines
    # The working directory stays readable even when it lies under a hidden path.
    assert lines.index(f'(allow file-read* (subpath "{work}"))') > deny


def stand_in_home(tmp_path):
    """A home directory holding a private file, a toolchain installed under
    it whose `bin` is a link, as a version manager's is, and a second one."""
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id").write_text("private key")
    (home / ".tools" / "versions" / "3.12" / "bin").mkdir(parents=True)
    (home / ".tools" / "versions" / "3.12" / "lib").mkdir()
    (home / ".tools" / "versions" / "3.12" / "lib" / "module").write_text("library")
    (home / ".tools" / "current").symlink_to(home / ".tools" / "versions" / "3.12")
    (home / "venv" / "bin").mkdir(parents=True)
    return home


def test_seatbelt_profile_denies_the_home_directory_except_what_a_run_needs(tmp_path):
    home = stand_in_home(tmp_path)
    work, data = tmp_path / "work", home / ".local" / "share" / "arf"
    given = data / "packs" / "toy"
    for d in (work, given):
        d.mkdir(parents=True)
    exec_path = [str(home / ".tools" / "current" / "bin"), str(home / "venv" / "bin"),
                 "/usr/bin"]
    lines = sandbox.seatbelt_profile(work, [given], [data], exec_path, home).splitlines()

    def at(line):
        return lines.index(line)

    deny_home = at(f'(deny file-read* (subpath "{home}"))')
    deny_data = at(f'(deny file-read* (subpath "{data}"))')
    # A toolchain on exec_path is readable whole: the directory as named, the
    # one it really is, and the installation each `bin` belongs to.
    toolchain = home / ".tools" / "versions" / "3.12"
    for readable in (home / ".tools" / "current" / "bin", toolchain / "bin", toolchain,
                     home / "venv" / "bin", home / "venv"):
        assert at(f'(allow file-read* (subpath "{readable}"))') > deny_home
    # The given paths stay readable though they lie under both denials.
    assert at(f'(allow file-read* (subpath "{given}"))') > max(deny_home, deny_data)
    # The directories on the way to a readable path may be looked up, not listed.
    for lookup in (home, home / ".tools", home / ".tools" / "versions", home / ".local",
                   data, data / "packs"):
        assert at(f'(allow file-read-metadata (literal "{lookup}"))') > deny_home
    # Nothing else under the home directory is readable, and a directory of
    # exec_path outside it needs no rule.
    allowed = [line for line in lines if line.startswith("(allow file-read* ")]
    assert not any(".ssh" in line for line in lines)
    assert not any('"/usr/bin"' in line for line in allowed)
    assert len(allowed) == 7  # the five above, the given path and the working directory


def test_seatbelt_profile_without_a_home_directory_denies_only_the_hidden_paths(tmp_path):
    lines = sandbox.seatbelt_profile(tmp_path, [], [tmp_path / "data"], [], Path("/"))
    assert [line for line in lines.splitlines() if line.startswith("(deny file-read*")] == [
        f'(deny file-read* (subpath "{(tmp_path / "data").resolve()}"))']


def test_only_the_working_directory_is_writable(monkeypatch, tmp_path):
    """The pack copy, the checker and held-out data are given to a run to
    read: nothing but the working directory takes a write."""
    work, data = tmp_path / "work", tmp_path / "data"
    pack, checker = data / "packs" / "toy" / "abc", data / "ledger" / "artifacts" / "checker"
    for d in (work, pack, checker.parent):
        d.mkdir(parents=True)
    checker.write_text("x")
    profile = sandbox.seatbelt_profile(work, [pack, checker], [data]).splitlines()
    assert "(deny file-write*)" in profile
    assert [line for line in profile if line.startswith("(allow file-write*")] == [
        f'(allow file-write* (subpath "{work}"))',
        '(allow file-write* (literal "/dev/null") (subpath "/dev/fd"))']
    options = sandbox.bubblewrap_options(work, [pack, checker], [data])
    writable = [options[i + 1] for i, option in enumerate(options) if option == "--bind"]
    assert writable == [str(work)]
    for given in (pack, checker):
        assert options[options.index(str(given)) - 1] == "--ro-bind-try"


def test_bubblewrap_hides_the_home_directory_except_what_a_run_needs(tmp_path):
    home = stand_in_home(tmp_path)
    work, data = tmp_path / "work", home / ".local" / "share" / "arf"
    given = data / "packs" / "toy"
    for d in (work, given):
        d.mkdir(parents=True)
    exec_path = [str(home / ".tools" / "current" / "bin"), "/usr/bin"]
    opts = sandbox.bubblewrap_options(work, [given], [data], exec_path, home)

    def at(*option):
        n = len(option)
        return next(i for i in range(len(opts)) if tuple(opts[i:i + n]) == option)

    hide_home = at("--tmpfs", str(home))
    toolchain = home / ".tools" / "versions" / "3.12"
    for readable in (toolchain / "bin", toolchain, given):
        assert at("--ro-bind-try", str(readable), str(readable)) > hide_home
    assert at("--ro-bind", "/", "/") < hide_home < at("--bind", str(work), str(work))
    assert not any(".ssh" in option for option in opts) and "/usr/bin" not in opts


def test_bubblewrap_recreates_the_link_a_toolchain_is_reached_through(tmp_path):
    """`exec_path` names `<home>/.tools/current/bin`, and `current` is a link.
    Over the empty home directory the real installation is bound back at its
    real place and the link is made again, so the program finds the toolchain
    by the path it was given, `bin` and what lies beside it alike. Nothing is
    bound at a path through the link, which would put a directory where the
    link belongs."""
    home = stand_in_home(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    link, toolchain = home / ".tools" / "current", home / ".tools" / "versions" / "3.12"
    opts = sandbox.bubblewrap_options(work, [], [], [str(link / "bin")], home)

    def at(*option):
        n = len(option)
        return next(i for i in range(len(opts)) if tuple(opts[i:i + n]) == option)

    made = at("--symlink", os.readlink(link), str(link))
    assert at("--tmpfs", str(home)) < made
    assert at("--ro-bind-try", str(toolchain), str(toolchain)) > at("--tmpfs", str(home))
    bound = [opts[i + 2] for i, option in enumerate(opts) if option == "--ro-bind-try"]
    assert not [path for path in bound if path == str(link) or path.startswith(f"{link}/")]


def test_bubblewrap_recreates_a_chain_of_links(tmp_path):
    home = stand_in_home(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    (home / "shortcut").symlink_to(".tools/current")  # a relative link to a link
    opts = sandbox.bubblewrap_options(work, [], [], [str(home / "shortcut" / "bin")], home)
    links = {opts[i + 2]: opts[i + 1] for i, option in enumerate(opts) if option == "--symlink"}
    assert links == {str(home / "shortcut"): ".tools/current",
                     str(home / ".tools" / "current"): os.readlink(home / ".tools" / "current")}


def covering_toolchain(tmp_path):
    """A home directory whose `.local/bin` is on exec_path, as uv and the
    cyoda installer leave it, and the data directory in `.local/share/arf`:
    the toolchain's installation, `.local`, contains the data directory."""
    home = tmp_path / "home"
    data = home / ".local" / "share" / "arf"
    given = data / "packs" / "toy"
    given.mkdir(parents=True)
    (given / "pack.toml").write_text("given")
    (data / "signing.pem").write_text("secret key")
    (home / ".local" / "bin").mkdir()
    (home / ".local" / "lib").mkdir()
    (home / ".local" / "lib" / "module").write_text("library")
    work = tmp_path / "work"
    work.mkdir()
    return home, data, given, work, [str(home / ".local" / "bin")]


def test_seatbelt_hidden_denial_follows_a_toolchain_allowance_that_contains_it(tmp_path):
    home, data, given, work, exec_path = covering_toolchain(tmp_path)
    lines = sandbox.seatbelt_profile(work, [given], [data], exec_path, home).splitlines()
    toolchain = lines.index(f'(allow file-read* (subpath "{home / ".local"}"))')
    deny = lines.index(f'(deny file-read* (subpath "{data}"))')
    allow = lines.index(f'(allow file-read* (subpath "{given}"))')
    assert lines.index(f'(deny file-read* (subpath "{home}"))') < toolchain < deny < allow
    # After the denial only the given paths and the working directory are
    # allowed again, with the lookups on the way to them: no toolchain rule.
    assert [line for line in lines[deny + 1:] if line.startswith("(allow file-read* ")] == [
        f'(allow file-read* (subpath "{given}"))', f'(allow file-read* (subpath "{work}"))']
    for lookup in (data, data / "packs"):
        assert lines.index(f'(allow file-read-metadata (literal "{lookup}"))') > deny
    assert lines.index(f'(allow file-read* (subpath "{work}"))') > deny


def test_bubblewrap_hides_the_data_directory_after_a_toolchain_bind_that_contains_it(tmp_path):
    home, data, given, work, exec_path = covering_toolchain(tmp_path)
    opts = sandbox.bubblewrap_options(work, [given], [data], exec_path, home)

    def at(*option):
        n = len(option)
        return next(i for i in range(len(opts)) if tuple(opts[i:i + n]) == option)

    local = home / ".local"
    assert (at("--tmpfs", str(home)) < at("--ro-bind-try", str(local), str(local))
            < at("--tmpfs", str(data)) < at("--ro-bind-try", str(given), str(given))
            < at("--bind", str(work), str(work)))
    assert opts.count(str(local)) == 2  # bound once, before the data directory is hidden


def test_wrap_passes_exec_path_and_home_to_the_mechanism(monkeypatch, tmp_path):
    home = stand_in_home(tmp_path)
    exec_path = [str(home / "venv" / "bin")]
    monkeypatch.setattr(sandbox, "kind", lambda: "seatbelt")
    wrapped = sandbox.wrap(["x"], tmp_path, [], [], exec_path=exec_path, home=home)
    assert wrapped[2] == sandbox.seatbelt_profile(tmp_path, [], [], exec_path, home)
    monkeypatch.setattr(sandbox, "kind", lambda: "bubblewrap")
    wrapped = sandbox.wrap(["x"], tmp_path, [], [], exec_path=exec_path, home=home)
    assert wrapped[1:-2] == sandbox.bubblewrap_options(tmp_path, [], [], exec_path, home)


def test_run_environment_names_the_configured_directories_and_the_working_directory(tmp_path):
    assert sandbox.environment(["/opt/tools/bin", "/usr/bin"], tmp_path) == {
        "PATH": "/opt/tools/bin:/usr/bin", "TMPDIR": str(tmp_path)}


def test_seatbelt_profile_quotes_paths(tmp_path):
    odd = tmp_path / 'a "quoted" \\ name'
    odd.mkdir()
    profile = sandbox.seatbelt_profile(odd, [], [odd])
    escaped = str(odd).replace("\\", "\\\\").replace('"', '\\"')
    assert f'(allow file-write* (subpath "{escaped}"))' in profile
    assert f'(deny file-read* (subpath "{escaped}"))' in profile
    assert f'"{odd}"' not in profile


def test_seatbelt_profile_uses_resolved_paths(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    profile = sandbox.seatbelt_profile(link, [link / "given"], [link])
    assert str(link) not in profile
    assert f'(subpath "{real}")' in profile and f'(subpath "{real / "given"}")' in profile


def test_bubblewrap_arguments(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox, "kind", lambda: "bubblewrap")
    work, hidden, outside = tmp_path / "work", tmp_path / "data", tmp_path / "elsewhere"
    given = hidden / "ledger" / "checker"
    for d in (work, hidden / "ledger", outside):
        d.mkdir(parents=True)
    given.write_text("x")
    absent = tmp_path / "absent"
    argv = ["--not-an-option", "x"]
    wrapped = sandbox.wrap(argv, work, [given, outside], [hidden, absent])
    assert wrapped[0].endswith("bwrap")
    assert wrapped[-3:] == ["--", *argv]
    opts = wrapped[1:-3]

    def at(*option):
        n = len(option)
        return next(i for i in range(len(opts)) if tuple(opts[i:i + n]) == option)

    root, tmpfs = at("--ro-bind", "/", "/"), at("--tmpfs", str(hidden))
    rebind = at("--ro-bind-try", str(given), str(given))
    work_rw = at("--bind", str(work), str(work))
    assert root < tmpfs < rebind < work_rw
    assert at("--chdir", str(work)) > work_rw
    # A fresh /proc in new namespaces (network and process IDs among them), so
    # no host process, and no path through its /proc entry, can be reached.
    assert "--unshare-all" in opts and at("--proc", "/proc") > root
    # Nothing to hide where a hidden path does not exist; nothing to re-bind
    # for a readable path outside every hidden one.
    assert str(absent) not in opts and str(outside) not in opts


def test_bubblewrap_probe_uses_the_same_namespaces(monkeypatch):
    tried = []
    monkeypatch.setattr(sandbox, "_started", lambda argv: tried.append(argv) or False)
    assert sandbox._detect.__wrapped__() == "none"
    (probe,) = [argv for argv in tried if argv[0].endswith("bwrap")]
    assert "--unshare-all" in probe and "--proc" in probe


# ---- what a sandboxed program cannot do ------------------------------------

@needs_sandbox
def test_network_is_denied(tmp_path):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        # The program first does something allowed, so its failure is the
        # connection's and not the program's failing to start.
        proc = run_wrapped(tmp_path, [], [], "import socket\n"
                           "open('ran', 'w').write('in the sandbox')\n"
                           "print('ran', flush=True)\n"
                           f"socket.create_connection(('127.0.0.1', {port}), timeout=5)\n")
        assert proc.stdout == b"ran\n" and (tmp_path / "ran").read_text() == "in the sandbox"
        assert proc.returncode != 0
        listener.setblocking(False)
        with pytest.raises(BlockingIOError):
            listener.accept()


@needs_sandbox
def test_home_directory_is_unreadable_and_the_program_still_runs(tmp_path):
    home = stand_in_home(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    source = f"""import sys
print("ran", flush=True)
try:
    print(open({str(home / '.ssh' / 'id')!r}).read())
except OSError as exc:
    print("denied", type(exc).__name__, flush=True)
"""
    proc = run_wrapped(work, [], [], source, home=home)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith(b"ran\ndenied ") and b"private key" not in proc.stdout
    outside = run_wrapped(work, [], [], source, home=tmp_path / "another-home")
    assert outside.stdout == b"ran\nprivate key\n"


@needs_sandbox
def test_toolchain_under_the_home_directory_is_readable_when_on_exec_path(tmp_path):
    home = stand_in_home(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    library = home / ".tools" / "current" / "lib" / "module"
    source = f"print(open({str(library)!r}).read())"
    argv = sandbox.wrap([sys.executable, "-c", source], work, [], [], home=home,
                        exec_path=[str(home / ".tools" / "current" / "bin"), *EXEC_PATH])
    proc = subprocess.run(argv, cwd=work, capture_output=True, stdin=subprocess.DEVNULL,
                          timeout=60)
    assert (proc.returncode, proc.stdout) == (0, b"library\n"), proc.stderr
    assert run_wrapped(work, [], [], source, home=home).returncode != 0


@needs_sandbox
def test_hidden_file_is_unreadable_though_a_toolchain_allowance_covers_it(tmp_path):
    home, data, given, work, exec_path = covering_toolchain(tmp_path)
    source = f"""
for path in ({str(home / '.local' / 'lib' / 'module')!r}, {str(given / 'pack.toml')!r},
             {str(data / 'signing.pem')!r}):
    try:
        print(open(path).read(), flush=True)
    except OSError as exc:
        print("denied", type(exc).__name__, flush=True)
"""
    argv = sandbox.wrap([sys.executable, "-c", source], work, [given], [data], home=home,
                        exec_path=[*exec_path, *EXEC_PATH])
    proc = subprocess.run(argv, cwd=work, capture_output=True, stdin=subprocess.DEVNULL,
                          timeout=60)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.decode().splitlines()
    assert lines[:2] == ["library", "given"]  # the toolchain and the given path are readable
    assert lines[2].startswith("denied ") and b"secret key" not in proc.stdout


@needs_sandbox
def test_temporary_files_go_to_the_working_directory(tmp_path):
    source = "import tempfile\nprint(tempfile.gettempdir())\ntempfile.mkstemp()\n"
    argv = sandbox.wrap([sys.executable, "-c", source], tmp_path, [], [], exec_path=EXEC_PATH)
    proc = subprocess.run(argv, cwd=tmp_path, capture_output=True, stdin=subprocess.DEVNULL,
                          env=sandbox.environment(EXEC_PATH, tmp_path), timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert Path(proc.stdout.decode().strip()).resolve() == tmp_path.resolve()


@needs_sandbox
def test_writes_outside_the_workdir_are_denied(tmp_path):
    work, sibling = tmp_path / "work", tmp_path / "sibling"
    work.mkdir()
    sibling.mkdir()
    outside = run_wrapped(work, [], [], f"open({str(sibling / 'f')!r}, 'w').write('x')")
    assert outside.returncode != 0 and not (sibling / "f").exists()
    inside = run_wrapped(work, [], [], f"open({str(work / 'f')!r}, 'w').write('x')")
    assert inside.returncode == 0 and (work / "f").read_text() == "x"


@needs_sandbox
def test_hidden_directory_is_unreadable_but_given_files_are_readable(tmp_path):
    work, hidden = tmp_path / "work", tmp_path / "hidden"
    work.mkdir()
    hidden.mkdir()
    (hidden / "secret").write_text("secret")
    (hidden / "given").write_text("given")
    secret = run_wrapped(work, [hidden / "given"], [hidden],
                         f"print(open({str(hidden / 'secret')!r}).read())")
    assert secret.returncode != 0 and b"secret" not in secret.stdout
    given = run_wrapped(work, [hidden / "given"], [hidden],
                        f"print(open({str(hidden / 'given')!r}).read())")
    assert given.returncode == 0 and given.stdout.strip() == b"given"


@needs_bubblewrap
def test_hidden_directory_is_unreadable_through_proc(tmp_path):
    work, hidden = tmp_path / "work", tmp_path / "hidden"
    work.mkdir()
    hidden.mkdir()
    (hidden / "secret").write_text("secret")
    # Every process the program can name, and this test's own process, which
    # runs outside the sandbox and sees the hidden directory.
    source = f"""import os, pathlib
pids = {{{os.getpid()}}} | {{int(p) for p in os.listdir("/proc") if p.isdigit()}}
for pid in pids:
    try:
        print(pathlib.Path(f"/proc/{{pid}}/root{hidden / 'secret'}").read_text())
    except OSError:
        pass
"""
    proc = run_wrapped(work, [], [hidden], source)
    assert proc.returncode == 0, proc.stderr
    assert b"secret" not in proc.stdout


@needs_sandbox
def test_checker_cannot_read_the_ledger(tmp_path, packs_root):
    data = tmp_path / "data"
    svc = service_in(data, packs_root)
    run = svc.start_run(OWNER, TOY, "smoke", "autonomous")
    events = data / "ledger" / "events.jsonl"
    assert events.is_file()
    # The checker first reads the candidate it was given, so its failure is
    # the ledger's being out of reach and not the checker's failing to run.
    freeze_source(svc, run["target_id"],
                  "import sys\n"
                  "given = open(sys.argv[sys.argv.index('--candidate') + 1]).read()\n"
                  "print('read the candidate:', given, file=sys.stderr, flush=True)\n"
                  f"open({str(events)!r}).read()\n"
                  "print('{\"verdict\": \"better\", \"score\": 1}')\n")
    out = svc.request_check(COORD, submitted(svc, run, b"7"))
    assert out["verdict"] == "error"
    output = svc.open_output(COORD, out["output_sha256"])
    assert b"read the candidate: 7" in output and b"events.jsonl" in output
    assert svc.ledger.get("CheckRun", out["checkrun_id"])["sandbox"] == sandbox.kind()


@needs_sandbox
def test_heldout_is_readable_only_by_the_checker(tmp_path, packs_root):
    with_heldout(packs_root)
    data = tmp_path / "data"
    svc = service_in(data, packs_root, heldout_root=data / "heldout")
    secret = data / "heldout" / TOY / "secret"
    secret.parent.mkdir(parents=True)
    secret.write_text("5")
    run = svc.start_run(OWNER, TOY, "smoke", "autonomous")

    # A draft that fails every fixture if it can read the held-out data.
    probe = ("import pathlib, sys\n"
             f"try:\n    pathlib.Path({str(secret)!r}).read_text()\n"
             "except OSError:\n    pass\nelse:\n    sys.exit(9)\n"
             + svc.pack(TOY).checker_path.read_text())
    drafted = svc.submit_checker(CA1, run["target_id"], probe.encode(), svc.pack(TOY).command)
    assert drafted["self_test"] == {"passed": 5, "failed": []}

    freeze_source(svc, run["target_id"], READ_HELDOUT)
    out = svc.request_check(COORD, submitted(svc, run, b"7"))
    assert (out["verdict"], out["score"]) == ("accepted", 5)


# ---- without a sandbox ------------------------------------------------------

def test_unsandboxed_check_still_runs_and_says_so(monkeypatch, svc):
    monkeypatch.setattr(sandbox, "kind", lambda: "none")
    run = frozen_run(svc)
    out = svc.request_check(COORD, submitted(svc, run, b"7"))
    assert out["verdict"] == "accepted"
    assert svc.ledger.get("CheckRun", out["checkrun_id"])["sandbox"] == "none"


def test_heldout_placeholder_needs_a_heldout_table(tmp_path):
    root = tmp_path / TOY
    shutil.copytree(TOY_PACK, root)
    manifest = root / "pack.toml"
    manifest.write_text(manifest.read_text().replace(
        'command = ["python3", "{checker}", ', 'command = ["python3", "{checker}", '
        '"--heldout", "{heldout}", '))
    with pytest.raises(PackError) as raised:
        load_pack(root)
    assert raised.value.problems == ["[checker] command placeholder {heldout} needs a "
                                     "[heldout] table"]
    manifest.write_text(manifest.read_text() + '\n[heldout]\ndescription = "Kept back."\n')
    pack = load_pack(root)
    assert pack.has_heldout
    argv = pack.check_argv("i1", Path("candidate"), heldout=Path("/held/out"))
    assert argv[2:4] == ["--heldout", "/held/out"]


def test_heldout_is_filled_with_the_packs_directory(monkeypatch, tmp_path, packs_root):
    monkeypatch.setattr(sandbox, "kind", lambda: "none")
    with_heldout(packs_root)
    data = tmp_path / "data"
    svc = service_in(data, packs_root, heldout_root=data / "heldout")
    (data / "heldout" / TOY).mkdir(parents=True)
    (data / "heldout" / TOY / "secret").write_text("4")
    run = svc.start_run(OWNER, TOY, "smoke", "autonomous")
    freeze_source(svc, run["target_id"], READ_HELDOUT)
    out = svc.request_check(COORD, submitted(svc, run, b"7"))
    assert (out["verdict"], out["score"]) == ("accepted", 4)
    command = svc.ledger.get("CheckRun", out["checkrun_id"])["command"]
    assert command[2:4] == ["--heldout", str(data / "heldout" / TOY)]
