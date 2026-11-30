---
name: report
description: Write the report of a research run, REPORT.md in the run's folder, from its export, and add the coordinator's account of how the work went.
argument-hint: "[run id]"
disable-model-invocation: true
---

# Reporting on a run

The report explains a run to someone who took no part in it, possibly long after it: what was asked, what the owner decided, what was tried, what holds, what did not work, and how to check it all again. The ledger writes it from the run's export. You add the one section it cannot write: your account of how the work went and what was learned.

1. Choose the run: the run ID given as an argument, else the run this session is attached to, else the last run that `status` shows. If there is none, tell the owner that the project has no run to report on, and stop.
2. Call `report(run_id)`. It exports the run into `runs/<run id>/export/`, replacing an earlier export, and writes `runs/<run id>/REPORT.md` from that export. It works on an ended run too.
3. Read the generated report in full.
4. Write a section headed `## Account` into REPORT.md, directly after the question section and before `## The owner's decisions`. In your own words, say how the work went and what was learned: which routes looked promising and why, what turned out to matter, where the run changed course, and what you would try next. Report what did not work as plainly as what did. Where you interpret, say that it is your reading; where you report, cite the record by its IDs (attempts, checks, decisions), so a reader can check each statement against the sections below. Change nothing else in the file: the ledger owns every other section, and calling `report` again regenerates them and keeps your account where it is.
5. Tell the owner where the report is, and summarise it in three to five plain sentences: what the run set out to do, what was verified, what did not work, and how to check the results again with `arf-replay`.

> **Why the record matters.** Whatever this run produces will be reviewed independently, by people who took no part in it, working from the record you leave. A claim that passes here but does not hold up will fail there. So nothing is gained by getting a check to pass that should not pass: the only useful outcome is a result that is true, with a record that shows how it was reached. An honest account of what did not work is as useful to the next person as a success.
