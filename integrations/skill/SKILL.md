---
name: blast-radius
description: Check what a code change will affect before and after editing a Python repository. Use before modifying a function, class or file, and before committing, to find dependents, tests to run, untested callers, co-changing files, recorded decisions and who to contact.
---

# Blast Radius

This repository has a Blast Radius store (`blast-radius.rl` by default, or the path in
`$BLAST_RADIUS_STORE`). It records which functions call which, which tests reach them,
how files have changed together, and who has worked on the code.

## Before editing

Run the impact report for what you are about to change and read it before writing code:

```sh
blast impact <target> --json --limit 10
```

`<target>` can be `pkg.module:Class.method`, `Class.method`, a bare name, `path/to/file.py`
or `path/to/file.py:LINE`. If the reply has an `error` field, pick one of its `candidates`
and run the command again with that id.

Use the report like this:

- `dependents`: callers that may need updating, nearest first. `via` shows the call chain.
- `blind_spots`: affected code that no test reaches. Mention these to the user, and add a
  test when the change alters behaviour they rely on.
- `co_change`: files that usually change together with this one. Entries with
  `"hidden": true` have no import or call between them; check them by hand.
- `tests.command`: the narrowest test command that covers the change.
- `decisions`: recorded reasons why this code is the way it is. Do not undo one without telling
  the user which decision the change goes against.
- `escalation`: who to contact, in order, if the change breaks something.

## Before committing

```sh
blast diff --json
```

This maps the uncommitted diff onto functions and reports the combined blast radius. Run the
`tests.command` it returns, and list `reviewers` in the pull request description when the
change crosses code you did not write.

## After a deliberate choice

When you and the user settle on something a later reader might "fix" by mistake (a workaround,
an odd-looking constant, a compatibility shim), record the reason:

```sh
blast remember <target> -m "<what was decided and why, in a sentence or two>" --author "<the user>"
```

## When the store is stale

If functions you know exist are reported as missing, rebuild the store:

```sh
blast ingest . --store blast-radius.rl
```
