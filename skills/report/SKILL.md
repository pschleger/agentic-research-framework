---
name: report
description: Write the report of a research run, REPORT.md in the run's folder, from its export, and add the coordinator's account of how the work went.
argument-hint: "[run id]"
disable-model-invocation: true
---

# Reporting on a run

The report is a compact, complete digest of a run's record, written for agents: you in a later session, or a reviewer's agent, possibly long after the run. The ledger writes it from the run's export, giving every fact once with the IDs and hashes that find it in the export. You add the one section it cannot write: your account of what happened and what was learned. A person who wants something explained asks you, and you work from the report.

1. Choose the run: the run ID given as an argument, else the run this session is attached to, else the last run that `status` shows. If there is none, tell the owner that the project has no run to report on, and stop.
2. Call `report(run_id)`. It exports the run into `runs/<run id>/export/`, replacing an earlier export, and writes `runs/<run id>/REPORT.md` from that export. It works on an ended run too.
3. Read the generated report in full.
4. Write a section headed `## Account` into REPORT.md, directly after `## Run` and before `## Decisions`. It follows the report's rule: precise and complete, in compact form (short headed parts, lists, key-value lines), each fact once, citing records by their IDs (attempts, checks, decisions) instead of restating what the sections below hold, and no narrative padding. Give what happened and what was learned: which routes were tried and why, what turned out to matter, where the run changed course, what the record cannot show (such as work outside the ledger, with where it is kept), and what to try next. Report what did not work as plainly as what did: an honest account of what did not work is as useful to the next person as a success. Mark interpretation as such ("reading:"), apart from what you report. Change nothing else in the file: the ledger owns every other section, and calling `report` again regenerates them and keeps your account where it is.
5. Tell the owner where the report is, and summarise it in three to five plain sentences meant for a person: what the run set out to do, what was verified, what did not work, and how to check the results again with `arf-replay`. Say that they can ask you to explain any part of it.
