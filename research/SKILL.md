---
name: research
description: Track research in the user's Obsidian vault as a connected graph of research lines, ideas, experiments (version notes), assumptions, facts, sources, risks, decisions and open questions, with typed links and statuses, using the `brain research` CLI. Use when the user runs /research, says "add an assumption / fact / risk / question / source", "I'm assuming…", "this assumption was wrong", "drop / pause / kill this idea or line", "what relies on X", "what if X is wrong", "set a stop rule", "triage the research suggestions", "weekly research review", "progress report", "research map", or asks what is alive, dead or stopped and why.
---

# research

The research graph lives in the Obsidian vault (the `vault` setting in `~/.brain/config.json`, default `~/Documents/Obsidian Vault`):
- Research notes are in `🗂️ Projects/<Project>/research/`, or `⚙️ System/Brain/Research/notes/` when there is no project.
- `⚙️ System/Brain/Research/` holds the hub (`🔬 Research.md`), the dashboard (`Research.base`), the maps (`Map.canvas`, `Maps/<line>.canvas`), the weekly reviews (`Reviews/`) and `📥 To review.md`.
- Notes are slim: a new note has no empty fields, placeholder sections or table blocks. `brain compact` (and the tidy after every logging run) slims older notes the same way without dropping any data (status, links, reasons, History).

**Always go through the CLI.** It validates statuses, keeps names unique, appends History and rebuilds the maps:
```
B=~/.claude/skills/brain/bin/brain
$B research new TYPE "TITLE" --project SLUG --line "LINE" [--status S] [--summary T] [--why T] [--stop-if T] [--set k=v]...
$B research set "NOTE" k=v ... [--why "…"] [--by "CAUSE NOTE"]
$B research list [--project SLUG] [--type T] [--status S] [--line L|none]
$B research impact "NOTE" [--what-if]
$B research map [--relayout]
$B research review [--week YYYY-Www] [--refresh]
$B research lint
```
Never hand-edit research frontmatter with Write or Edit. The body text (Why we believe it, Goal, Answer…) may be edited with Edit; a slim note only has the sections that have content, so add the heading when there is something to write.

## Vocabulary

| User's word | type | statuses (first = default) |
|---|---|---|
| Fact | fact | confirmed / wrong |
| Assumption | assumption | untested / wrong; `status=confirmed` turns it into a fact (same note) |
| Source | source | reliable / unreliable |
| Risk | risk | open / happened / closed |
| Decision | decision | active / reversed |
| Not clarified | question | open / answered / dropped |
| Research line; idea (a line inside a line) | line | active / paused / dropped / done |
| Experiment | the project's **version note** with `line:` + `stop_if:`; `experiment` notes only for projects without versions | planned / running / done / stopped |

Links are written once, on the note that depends on the other. Pass several values with `;`.
- `line`: part of (an idea's parent line)
- `based_on`: rests on
- `against`: contradicts or threatens
- `evidence`: where it came from (a source note, or the version / topic / Decisions note holding the numbers)
- `tests`: question or experiment → assumption
- `stopped_by`: what caused a stop

Text fields: `summary`, `why_stopped` (required for paused, dropped, wrong, reversed, stopped, unreliable), `stop_if`, `decided`.

## Rules
- **One home per fact.** A research note holds the claim (its title), status and links. Numbers stay in the version, topic or Decisions note, linked under `evidence`. Don't put numbers in titles or summaries.
- **Research decisions.** A decision note only links its row in `<Short> — Decisions` (as `evidence`). The Why and Instead of stay in that table, and logday writes the row.
- **Question notes.** When a question note matches a hub open item, the hub item links to the note rather than restating it.
- **Names.** Short claims with no project prefix. Never use `\ / : * ? " < > | # ^ [ ]`; they break links or Obsidian Sync on other platforms. The CLI cleans names and refuses duplicates.
- **Nothing is deleted.** Stop things with a status and a reason. If the user asks to delete a research note, explain that it stays with a status, and offer `dropped` with their reason.
- **Before an experiment starts it needs `stop_if`** in the user's words. If they haven't said it, ask: "What result would make you stop?" Never invent one; a draft must be labelled as a draft for them to confirm.
- **Find the right links before creating.** Run `$B research list --project <slug>` and kb_search, reuse existing notes, and create the line first if it's missing.
- **Expiring facts.** The session-start Upkeep section and `brain compact` flag decisions and assumptions still active or untested although a version they name has finished. Ask the user what each one is now (reversed, confirmed, wrong or still true) and change it with `set`; never change it on your own.

## Commands

**`/research add <free text>`**
1. Split the text into items. One sentence can give several (e.g. an assumption plus the decision resting on it).
2. Pick the type, a claim-style title, the project (from cwd or the hub) and the line.
3. Find the links.
4. Create each note with `new`, dependencies first.
5. Answer with one line per note: `type · title · links`. Don't make the user confirm simple adds.

**`/research drop|pause|done <item> because <reason>`**
- Run `set "<item>" status=<s> --why "<reason>"`, plus `--by "<cause>"` when the cause is a note. Create the cause note first if it's a new fact.

**`/research wrong <assumption|fact> [because …]`**
1. Set it to wrong with the reason.
2. Run `impact`.
3. List every dependent, and ask what to do with each: keep, change it, or stop it with a reason. Never change dependents on your own.

**`/research confirm <assumption>`**
- Run `set status=confirmed --why "<evidence>"`, adding `evidence=<note>` when there is one.

**`/research impact <item>`**
- Run `impact`, plus `--what-if` for a hypothetical. That writes `⚙️ System/Brain/Research/Maps/What if.canvas` and changes no notes.

**`/research triage`**
1. Read `⚙️ System/Brain/Research/📥 To review.md`.
2. For each open line, ask: accept, edit or reject. Batch the questions.
3. Accept means create the note or apply the change, then tick the line `- [x] … (accepted YYYY-MM-DD)`.
4. Reject means tick it with `(rejected YYYY-MM-DD: reason)`.
5. Never delete lines.

**`/research review [week]`**
1. Run `$B research review` (add `--refresh` to update this week's).
2. Read the generated Lines and Needs-you sections and the week's daily notes.
3. Replace the placeholder under `## Summary for my lead` with up to 5 plain bullets: what moved, what stopped and why, what's next. No vault links or internal jargon; numbers only as the notes state them.
4. Show the user the summary and the Needs-you list.
5. Past weeks are frozen. Write a new week, never rewrite an old one.

**`/research map`**
- Run `map`, then point to `⚙️ System/Brain/Research/Map.canvas` and the line maps. Cards the user dragged keep their place; `--relayout` resets them.

**`/research` with no argument**
- Show `list` for the current project and the Needs-you items from `lint`.

## Map colours
🟢 alive · 🟡 waiting · 🟠 paused · 🔴 stopped or wrong · 🔵 done or confirmed · 🟣 at risk (rests on something proven wrong) · ⚪ evidence.
