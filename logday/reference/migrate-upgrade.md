# logday: manual modes

Read this only when the user runs `/logday migrate` or `/logday upgrade`. Everything in `SKILL.md` (templates, one-home rule, never-do list) still applies.

## `/logday migrate [note]` — split a legacy single-file note

Only when the user asks. It turns a legacy detail note into a project.
1. Read the legacy note. Multi-day or versioned → migrate; a single-day
   one-off → leave it. If it belongs to an existing hub, migrate it into that
   hub as a topic.
2. Build the notes from the templates above. Each piece of content goes to
   **exactly one** place: version bullets → that version's Notes under their
   date; recurring subjects → topic Details; Open sections → the hub's Open
   items; decisions → the Decisions log. Move bullets **word for word**; the
   only new text is the template lines (Now, What we know, Verdicts, Results
   tables, summaries).
3. Verify: run
   `python3 ~/.claude/skills/brain/bin/verify_migration.py <legacy note> <project folder>`
   and fix any missing lines until it passes.
4. Repoint links: `[[details/<slug>|label]]` → `[[<Project Name>|label]]` in
   daily notes and other notes (`🏠 Home.md` is generated, so skip it). Add the legacy slug to the hub's
   `aliases`.
5. Only after 3 and 4 pass, delete the legacy note. Git history keeps it.

## `/logday upgrade [project]` — convert notes to the current layout

Only when the user asks. It brings older hubs, version and topic notes into
this layout. Do one project at a time.
1. Run `~/.claude/skills/brain/bin/brain pause 120` first, then copy the
   project folder to a scratch location so the verification has a baseline.
2. **Hub:** `## Current state` → `## Now` (≤5 bullets; every dropped fact must
   already be in a version or topic note, or be moved there). `## Topics` →
   `## Notes`. Add the `Built from` column, filled from the version notes'
   own text. Done items older than 14 days → Archive. Remove the `## Log`
   table only after checking that each of its dates has a daily note linking
   the hub; for any that doesn't, add the row's text to the Archive under
   `## Old log`. Rewrite `summary:` and add `metrics:`.
3. **Versions:** `## Changes` → `## What changed`; `## Decision` →
   `## Verdict`; replace the `Previous / Next` line with `Built from`; add
   `parent:` only where the note says what it was built from; add
   `## How to reproduce` from facts already in the note (branch, commit,
   command, paths); map `in-progress` to `running` or `done`.
4. **Topics:** `## Summary` → `## What we know`, with sources; regroup the
   dated `## Notes` into `## Details` by subject, moving each bullet word for
   word with its date appended; superseded claims → `## History`.
5. **Decisions:** build `<Short> — Decisions` from the version Decision
   sections and the project's bullets in old daily-note Decisions sections.
   Copy; don't delete them from the daily notes.
6. Verify each converted note against the baseline with `verify_migration.py`
   (old note → project folder) and fix gaps until nothing is missing.
7. Run `~/.claude/skills/brain/bin/brain pause resume`, then `brain lint
   --no-write`, and report.

Old daily notes are never restructured. Only their frontmatter may be added.
