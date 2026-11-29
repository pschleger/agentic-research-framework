# Using the framework

This guide is for someone who wants to run research with the framework. It covers installing it, starting a session, writing a problem pack, a first run, and what the framework can and cannot protect.

In short: you start Claude Code through a launcher called `arf`. Your session becomes the coordinator of a research run. It hands work to subagents and records every attempt in a ledger. The ledger is kept by a server that runs on your machine, outside the session, where agents in a sandboxed session cannot change it. A result counts only when the server's own check passes it and you approve it.

## What you need

- macOS or Linux.
- Python 3.11 or later, and [uv](https://docs.astral.sh/uv/).
- [cyoda-go](https://github.com/cyoda/cyoda-go) 0.9.1, the local database the ledger is kept in, as `cyoda` on your `PATH`. See [Installing cyoda](#installing-cyoda).
- Claude Code, signed in with a Claude subscription.
- A checkout of this repository.
- Recommended: a sandbox for Claude Code that you can configure, such as [Agent Safehouse](https://agent-safehouse.dev/) on macOS. See [What a session sandbox adds](#what-a-session-sandbox-adds).

## Installing cyoda

The release's install script, pinned to 0.9.1 and with its signature check required:

```
curl -fsSL https://github.com/cyoda/cyoda-go/releases/download/v0.9.1/install.sh | CYODA_VERSION=v0.9.1 CYODA_COSIGN_VERIFY=required sh
```

It needs [cosign](https://docs.sigstore.dev/cosign/system_config/installation/) on your `PATH` to check the signatures, and installs `cyoda` to `~/.local/bin`, which must be on your `PATH` when you run setup. `cyoda --version` shows the version installed; setup warns when it is not 0.9.1, the version the framework is tested with.

## Install

From the repository root, outside any sandbox:

```
bin/arf-setup
```

This installs the framework with `uv tool install` and then runs `arf setup`, which:

1. finds `cyoda` on your `PATH`, or stops and prints the command that installs it;
2. asks for your session command, the command you normally use to start Claude: plain `claude`, or a sandbox wrapper around it with your usual flags;
3. creates the data directory, `~/.local/share/arf`, readable only by you;
4. writes the configuration file, `config.toml`, in the data directory, with the path of the `cyoda` binary it found;
5. provisions a local Cyoda instance in the data directory: a signing key, a client for the ledger server with its secret, and the ledger's models and workflows. It starts the instance to do so and stops it again;
6. records `exec_path`, the directories on which the server finds the programs a checker's command names, such as `python3`: `/usr/bin`, `/bin`, `/usr/sbin` and `/sbin`;
7. records `session_executable`, where the executable of Claude Code lies: the directory of the file that `claude` on your `PATH` really is. The server accepts as a session only a process that runs an executable from there. If no `claude` is on your `PATH`, or the one there is a script that runs under another program, setup stops and asks for the location;
8. prints the data directory, the `cyoda` binary, the location of the installed code, the plugin's location, the `exec_path` directories and the session executable's location.

Running setup again is safe: it keeps what is provisioned. While the ledger server runs, setup leaves its Cyoda instance alone. If the server runs on the file store, setup stops and asks you to run `arf stop` first.

To give the session command without being asked, put it last:

```
bin/arf-setup --session-command my-sandbox claude --model opus
```

If a pack's checker needs a program that is not in the system directories, such as a newer Python or a solver, name its directory with `--exec-path`, once for each directory. The server looks in those directories first, then in the system ones:

```
bin/arf-setup --exec-path /opt/homebrew/bin --session-command my-sandbox claude
```

The server never uses the `PATH` of the shell you start `arf` in to find a checker's programs, so a virtualenv that happens to be active, or a project directory on your `PATH`, cannot supply the interpreter a check runs.

If Claude Code on your machine runs under another program, for example an npm install that runs under `node`, name the executable the Claude process really runs, or a directory that holds it, with `--session-executable`, once for each:

```
bin/arf-setup --session-executable /opt/homebrew/bin/node --session-command claude
```

If the installer says that its directory is not on your `PATH`, run `uv tool update-shell` and open a new terminal.

The installed copy is the code that runs, not your checkout. A checkout is writable from inside a session that works on it, so running it would let an agent change the server. Run `bin/arf-setup` again to install a new version; it builds the install from the checkout as it is. A ledger server that is running keeps running the code it was started from, and setup says so: run `arf stop`, then `bin/arf-setup` once more so that it also brings the Cyoda instance's workflows up to date, and the next `arf` starts the server from the new install.

Settings worth knowing:

- `ARF_DATA_DIR` in the environment moves the data directory.
- `port` in `config.toml` changes the server's port, `47615` by default. The server listens on `127.0.0.1` only.
- `store` in `config.toml` says where the ledger is kept: `cyoda`, the default, or `file`, a plain event log that needs no Cyoda. `arf setup --store file` (or `--store cyoda`) sets it. A new store starts empty: runs recorded in the other store stay there.
- `cyoda_http_port`, `cyoda_grpc_port` and `cyoda_admin_port` in `config.toml` are the Cyoda instance's ports, `47616`, `47617` and `47618` by default, all on `127.0.0.1`.
- `exec_path` in `config.toml` lists the directories on which checkers and reproduce commands find their programs. `arf setup --exec-path DIR` sets it; setup run without the option keeps it.
- `session_executable` in `config.toml` lists where the session's executable lies: files, or directories that hold it. `arf setup --session-executable PATH` sets it; setup run without the option keeps it. A session whose Claude process runs an executable from elsewhere is refused by the server, so run `arf setup --session-executable PATH` after moving Claude Code.
- `cyoda_path` in `config.toml` is the `cyoda` binary the server runs. Setup records it, and the server never looks `cyoda` up on `PATH`. After moving or upgrading `cyoda`, run `arf setup` again.

## Where the data lives

Everything is in the data directory:

| Path | What it holds |
| --- | --- |
| `config.toml` | The settings above |
| `cyoda/` | The Cyoda instance: its SQLite database, the key that signs its tokens, the ledger server's client secret, its log (`cyoda.log`) and the record of its running process |
| `ledger/artifacts/` | The bytes of every artifact, such as candidates, checkers and check output, whichever the store |
| `ledger/events.jsonl` | The event log, with the file store |
| `packs/`, `heldout/` | The server's copies of packs, and held-out data |
| `exports/` | Event logs written by `arf export` |
| `server.log` | The server's log |
| `server.err` | What the server wrote to standard error, such as an error before its log is open |

## The plugin loads only through `arf`

The framework's Claude Code plugin is loaded only into sessions started with `arf`. Do not enable it in Claude Code's settings or install it from a marketplace. A session that has it loaded reports every prompt to the ledger server, so it belongs only in research sessions. A session you start the usual way, with `claude`, has no `arf` skills, agents or tools, and is untouched.

## Starting a session

In your project directory, outside any sandbox:

```
arf
```

The launcher:

1. starts the ledger server if it is not already running, and waits until it answers. The server reads the whole ledger first, so with a long history this takes a while; after a few seconds the launcher says that it is waiting. On the Cyoda store the server starts Cyoda as its own child process, and stops it when it stops;
2. registers each pack in the project's `packs/` directory with the server;
3. runs your session command with the plugin loaded;
4. tells the server which process it started, so that the server accepts calls from that session and from nothing else: the Claude process in the tree the launcher started, known by its executable, and no other process in that tree, such as a hook, an MCP server or a shell command that Claude starts.

If a pack's files differ from the copy the server registered earlier, the launcher lists the changes and asks before registering the new version.

One kind of change is refused outright once a checker is frozen for the pack's target version: a change to what that checker decides. That is the `[checker]` table's command, exit-code map, score field or path, the `[target]` table, the `[score]` table, and the parameters of an existing instance. The frozen checker would otherwise go on being used while its exit codes came to mean something else. To make such a change, raise `version` in the `[target]` table; the new version gets a checker of its own. Fixtures, the specification, new instances and new tiers can change without it.

If a pack ships a frozen checker, which is a checker file whose hash and authors its `pack.toml` records, the launcher asks before freezing it:

```
Freeze the checker shipped with pack my-problem (sha256 3f2a9c81d0b7, authors agent-a, agent-b)? [y/N]
```

Answer `y` only for a pack you trust: a frozen checker decides what counts as verified. The server runs the pack's fixtures against the checker first and refuses one that fails any. Without a yes, and whenever there is no terminal to ask on, nothing is frozen, and the first run on the pack has its checker written by two agents as usual.

Anything after `--` goes to your session command, for example `arf -- --model opus`.

Inside the session, `/arf:status` shows the session, the server's execution sandbox, the ledger store and the registered packs. When you exit the session, the launcher unregisters it. The server keeps running for the next session.

Other launcher commands, all run outside the session:

| Command | What it does |
| --- | --- |
| `arf status` | Shows the server, its execution sandbox, the ledger store (with Cyoda's process ID and how many of its records are behind the event log), whether the ledger has halted, its packs and its registered sessions |
| `arf stop` | Stops the server, and Cyoda with it |
| `arf reopen` | Opens the ledger again from its store, once no ledger call is running; see [When the ledger halts](#when-the-ledger-halts) |
| `arf pack add PATH` | Registers a pack without starting a session. `--accept-changes` replaces a registered copy whose files differ, and `--adopt-checker` freezes the checker the pack ships, each without being asked |
| `arf heldout import PACK PATH` | Copies a pack's held-out data into the data directory |
| `arf export RUN` | Writes a run's full event log to the data directory, whichever the store |

### When the ledger halts

On the Cyoda store, each ledger operation is stored as an event in Cyoda. If the server cannot tell whether an event was stored, for example because Cyoda stopped answering, or finds that Cyoda holds an event it did not write, it stops taking writes rather than guess. It does the same when its Cyoda process is no longer running: whatever answers on Cyoda's port then is another program, and the server sends it nothing, neither a token nor the client secret. Every ledger call that would write then fails with a message that names the cause, and reads go on working. `arf status` shows that the ledger has halted and why.

Once the cause is dealt with, run `arf reopen`. The server reads the ledger again from Cyoda, starting Cyoda again if it has stopped, and takes writes again. Nothing needs restarting.

## Writing a pack

A problem pack describes one research problem: the question, its instances, how a candidate is checked and how results score. In a session started with `arf`, run:

```
/arf:pack my-problem
```

The skill works through the pack with you and writes it to `packs/my-problem/`. It ends by running the validator, which you can also run yourself:

```
arf-pack-validate packs/my-problem
```

The checker is not written at this stage. It comes from the first run on the pack: two agents write a checker each from the specification alone, the server compares them, and you choose one to freeze.

The server registers the new pack the next time you run `arf` in the project, or straight away with `arf pack add packs/my-problem`. A pack holds files and directories only: the server refuses a pack that contains a symbolic link, or whose directory is one, and never copies a link's target.

If the pack has held-out data, keep it outside the project and import it with `arf heldout import my-problem PATH`.

## A first run on the toy pack

The repository includes a toy pack. Its claim is a text file holding one integer, which must be at or above a floor and below a number to beat. It is small enough to see the whole process in a few minutes.

1. Make a project and copy the toy pack into it:

   ```
   mkdir -p ~/arf-try/packs
   cp -R <repository>/server/tests/fixtures/toy-pack ~/arf-try/packs/
   cd ~/arf-try
   arf
   ```

2. In the session, start a run:

   ```
   /arf:run toy-pack --tier smoke
   ```

3. The coordinator asks how involved you want to be (see [Collaboration modes](#collaboration-modes)) and whether to set a budget. It then calls `start_run`, and Claude Code asks you to approve it.
4. The toy pack has no frozen checker yet, so two checker-author agents each write one. The coordinator shows you how they did on the pack's test cases and where they disagree. You approve `freeze_checker` for the one you choose.
5. Workers try routes to the target, and the coordinator asks the server to check each candidate. A candidate that passes becomes verified.
6. The coordinator asks you to approve `accept_result` for a verified result.

The toy pack also holds a reference `checker.py`, which the framework's own tests use. The agents can read it, so a run on the toy pack shows how the process works, not how independent its checkers are.

Run `/arf:status` at any time to see the run. After the run, `arf export <run id>` writes its event log.

## Approving owner actions

Five actions are yours alone: starting a run, freezing a checker, accepting a result, approving a branch result for reporting, and changing the collaboration mode. Claude Code asks you to approve each of these calls, in every permission mode, and each approval covers one call. Read what the prompt shows before you approve. In a session with no person present, such as `claude -p`, these calls are denied.

## Collaboration modes

At the start of each run you choose how often the coordinator stops for you:

| Mode | The coordinator stops |
| --- | --- |
| Hands-on | Often: it shows what it learned, proposes what to try next, and decides with you |
| Checkpoint | At moments it judges worth a conversation, such as a change of direction or a result ready to accept |
| Autonomous | Only for the actions that need your approval |

The mode never changes what counts as verified. You can change it during the run; the change is logged. Your messages to the coordinator are logged with the run too.

## Branch targets

During a run the coordinator can open a branch target: a narrower or weaker claim, a generalization or a related question found on the way. Attempts can be opened and recorded on it at once. Its results count only once it has a frozen checker of its own and you have approved the branch for reporting.

A branch checker is written by two checker-author agents and frozen by you, like the scoring target's. The server tests every checker draft on the pack's fixtures, a branch target's drafts too, and only a draft that passes them can be frozen. So a branch checker can be frozen only when it also passes the pack's fixtures. A branch whose statement those fixtures do not fit can be opened and have attempts recorded, but no checker can be frozen for it, and its attempts stop at candidate.

## What a session sandbox adds

The session, and everything an agent in it runs, shares one set of file permissions. Whatever the session can read or write, an agent's shell command can too. The server runs outside the session for that reason, and keeps everything the acceptance rules depend on in its data directory: the ledger, the frozen checkers, its copies of the packs, and held-out data.

If your session command starts Claude in a sandbox that denies access to the data directory, the operating system keeps agents away from all of it. Configure your sandbox so that it:

- grants no access to the data directory;
- grants read access, but not write access, to the installed code, which includes the `cyoda` binary;
- grants no write access to the `exec_path` directories. The server runs a checker's interpreter from them, so a program an agent could put there would decide verdicts;
- grants no write access to the session executable's location. The server takes a process that runs an executable from there for the session, so a program an agent could put there could act as the session.

`arf setup` prints all of these paths.

Cyoda listens on `127.0.0.1` and refuses any request without a token. Only the ledger server holds the client secret that obtains one, in the data directory, so agents in a sandboxed session cannot reach the ledger's data in Cyoda. Setup does not configure your sandbox for you.

### Without a session sandbox

Without one, agents can read and write the data directory and the installed code, and none of the acceptance rules holds against an agent that tries to break them. An agent can:

- **Read held-out data.** Nothing else keeps it from agents.
- **Stop the server and rewrite the ledger.** The control socket in the data directory accepts a request to stop the server. The ledger's hash chain uses no key, so an agent can rewrite the ledger's events together with every hash, including the frozen checkers' hashes and the records of checks, and the server loads the rewritten ledger when it next starts. On the Cyoda store, the client secret in the data directory lets an agent write to Cyoda directly.
- **Make ledger calls as you.** The control socket also registers sessions. An agent can register a process of its own as a session, and that process can make any ledger call, the owner's included, such as freezing a checker or accepting a result, without your approval.
- **Change the installed code,** so the server or launcher you run next could be altered.
- **Reach the session process itself.** Everything here assumes an agent cannot inject code into the session's process, and only a sandbox stops that.

Running without a session sandbox is fine for trying the framework out. Do not rely on its results.

## What an agent can still do

These risks remain even with a session sandbox:

- **Disable the reports.** An agent can change the plugin's hook configuration. The server then receives no reports, refuses every ledger call, and the session is locked out. The agent gains nothing.
- **Alter another caller's tool arguments.** Hook and settings files in the project and in Claude's own configuration are writable from inside the session. An agent could add a hook that changes the arguments of another agent's ledger call. It cannot change who the caller is, and an owner action still shows you what it is about to do, so read the approval prompt.
- **Read other agents' files.** All agents share the session's file permissions, so the framework does not wall them off from each other's files. The ledger enforces what matters: a scoring target's checker is frozen before any candidate for it exists, so its authors have nothing to look at; a checker author never authored an attempt; and a referee's verdict is never shown to another referee.
- **See candidates while writing a branch checker.** A branch target is a narrower or related question the coordinator opens during a run. Candidates may already sit in workers' directories when its checker is written, and the checker authors are blind to them by instruction only. Nothing stops an author that ignores the instruction. Weigh branch results with that in mind.
- **Mislead other agents.** An agent can change a pack's files in the project. Other agents may then read the wrong specification, but the server checks from its own registered copy, so no verdict changes.
- **Change usage records.** Token usage is read from transcripts the session can write. Usage is information for you; nothing in the acceptance rules depends on it.

The server runs checkers and other agent-written programs in an execution sandbox: `sandbox-exec` on macOS, and `bubblewrap` on Linux when it is installed. It denies them the network, signals to any process outside the sandbox (so a checker cannot stop the server or Cyoda), and writes outside their temporary directory, which is also where their temporary files go.

What a checker can read: its temporary directory; the files the run is given, which are the candidate, the checker, the server's copy of the pack and, when the pack declares it, held-out data; the system; and software installed outside your home directory. It cannot read the rest of the data directory, and it cannot read your home directory, so your keys, your projects and other agents' work are out of its reach. The one exception under your home directory is a toolchain that an `exec_path` directory names: the directory itself and, when it is a `bin` directory, the installation it belongs to, such as a Python that pyenv or uv installed. A checker that needs a toolchain under your home directory runs only once `arf setup --exec-path` names its `bin` directory; for a virtualenv, name both its `bin` directory and that of the Python it was made from. The data directory stays out of reach whatever a toolchain covers, and setup refuses a directory whose installation contains the data directory. With the default data directory, `~/.local/share/arf`, that rules out `~/.local/bin`, whose installation is `~/.local`: name the `bin` directory of the tool itself, such as `~/.local/share/uv/python/<version>/bin`, or move the data directory with `ARF_DATA_DIR`.

Where neither is available, programs run in a clean directory with a minimal environment and a timeout only. Each check records which form ran it, and `/arf:status` and `arf status` show it. The execution sandbox is aimed at programs written by agents; it is not a guarantee against a determined hostile program.
