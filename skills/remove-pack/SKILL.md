---
name: remove-pack
description: Remove a finished pack from the project with everything it holds: its cases, their record, artifacts and files. It cannot be taken back.
argument-hint: "<pack>"
disable-model-invocation: true
---

# Remove a pack

Remove a finished pack from the project, on the owner's decision: its cases, the events and records they hold, the artifact files only this pack names, the pack's directory under `packs/`, the service's copy of it and its cases' directories under `runs/`. The owner may also name working directories outside `runs/` to delete. The removal cannot be taken back.

1. If no pack name was given, call the ledger tool `status`, list the packs with what it says of each, and ask the owner which one. `status` lists the packs whose directory is under `packs/`; a pack whose directory is gone and whose cases are still in the record is not among them, and the owner may name it: `removal_plan` answers for any name. If the ledger tools are missing, the plugin is not enabled in this project; tell the owner, and stop.
2. Call `removal_plan` with `pack`. Do not call `run_state`: it attaches the session to a run. If `known` is false, or `refusals` is not empty, tell the owner each reason in `refusals` (or that no such pack is in the project), and stop without asking for a decision. A run of the pack that is still open is ended first, with `/arf:run`.
3. Show the owner the whole plan: each case in `runs` with its ID, tier, state and when it ended (and whether it is hidden); the number of `events`; the number of `records`, by kind; the number of `artifacts` files that go and the number in `kept_artifacts` that stay because a remaining record names them; and every entry of `paths` with its kind and size in bytes.
4. Name each entry of `candidates` by its path, as working directories that may belong to the pack, and ask which of them to delete as well. A path the owner does not name stays.
5. Say what the removal does that cannot be undone, in plain words. It cannot be taken back. Reports and exports written earlier still replay on their own and no longer match the project's record. An earlier export of another pack's run still holds this pack's events, because an export holds the whole log. When the record is kept in Cyoda, the database keeps the history of the deleted entities and does not shrink; a removal frees the space of the files, not of the database. A session attached to one of the pack's runs is attached to no run afterwards.
6. Ask the owner to confirm by typing the pack's name, as the run skill puts a decision: what is being decided, what follows from each answer, and your recommendation if you have one. If the owner declines, or types another name, make no call. Then call `remove_pack` with `pack`, `also` and `decision`. `also` lists the paths of the candidates the owner confirmed, exactly as `candidates` gives them, and is an empty list for none. `decision.question` is the question as you put it, `decision.answer` is the owner's reply exactly as given, and `decision.shown` is what you showed them.
7. If the call is refused, its message says why; tell the owner, and stop. If the message says the removal stopped part way, nothing is lost: the next ledger call completes it. Call `status`, then `removal_plan` with `pack`; when it says no such pack is in the project, the removal is done, and you tell the owner so. Until an interrupted removal is completed, another removal is refused.

Report what was removed. From the answer's `removed`: the cases (`runs`), the `targets`, the number of `events` and the number of `records` by kind. The files: the entries of `paths` in the plan you showed and the candidates the owner confirmed, apart from those in `remaining_paths`, and the number of `artifacts` files the plan gave. If `remaining_paths` is not empty, list those paths: they could not be deleted, and the owner must delete them by hand.
