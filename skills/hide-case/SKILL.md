---
name: hide-case
description: Hide an ended case from the case UI's views, or show a hidden one again. Nothing is deleted.
argument-hint: "<run id> [--show]"
disable-model-invocation: true
---

# Hide a case

Hide an ended run from the case UI's overview, Activity and Statistics, or show a hidden one again, on the owner's decision. Nothing in the run's record is removed or rewritten; the change and the owner's decision are added to it.

1. If no run ID was given, call the ledger tool `query("Run", ["id", "pack", "tier", "state", "hidden"])`, list the ended runs with their pack, tier and whether each is hidden, and ask the owner which one. If the ledger tools are missing, the plugin is not enabled in this project; tell the owner, and stop.
2. Call `query` for the run: `query("Run", ["pack", "tier", "state", "hidden", "final_score", "covered", "instances"], {"id": "<run id>"})`. Do not call `run_state`: it attaches the session to that run, and the owner's messages and the agents' usage would then be recorded against it. If no run has that ID, or the run is still open, or it is already hidden (with `--show`, not hidden), tell the owner so, and stop without asking for a decision.
3. Tell the owner the run's ID, pack, tier, state, final score and how many of the tier's instances it covers (`covered` of `instances`). Then say what the change does. Hiding takes the case out of the overview, Activity and Statistics of the case UI unless "Show hidden cases" is on; its record, report, export and replay stay as they are, and `--show` brings it back. With `--show`, say that the case returns to those views.
4. Ask the owner to confirm, as the run skill puts a decision: what is being decided, what follows from each answer, and your recommendation if you have one. Then call `set_hidden` with `run_id`, `hidden` and `decision`; `hidden` is true to hide the case and false for `--show`. `decision.question` is the question as you put it, `decision.answer` is the owner's reply exactly as given, and `decision.shown` is what you showed them. If the owner declines, make no call.
5. If the call is refused, its message says why: the run is still open (it must be ended first), it is already hidden, or it is not hidden. Tell the owner, and stop.

Report the run's ID and whether it is now hidden or shown.
