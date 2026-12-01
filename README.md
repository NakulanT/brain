<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.png">
    <img src="assets/logo.png" alt="brain" width="360">
  </picture>
</h1>

A second brain for [Claude Code](https://docs.anthropic.com/en/docs/claude-code). brain logs every Claude Code
session, with the time you spent, into an Obsidian vault. It then hands that knowledge back to Claude in later
sessions, so you don't re-investigate, re-derive or re-run what you already know.

The repo holds three folders that work together:

| Folder | What it is |
|---|---|
| `brain/` | The Claude Code plugin: hooks, a stdlib-only Python CLI (`brain/bin/brain`), a read-only MCP server and the `brain` skill |
| `logday/` | The skill that writes the notes. The background logger runs it headlessly; you can also run `/logday` yourself |
| `research/` | A skill for tracking research as a graph of lines, assumptions, facts, risks, decisions and open questions, through `brain research …` |

## Features

- **Automatic logging, with time.** Hooks start a background runner when a session ends, when one starts
  (catching up on sessions that never ended cleanly) and before a session compacts (a checkpoint, at most once an
  hour). Sessions you are actively working in are also logged every `active_log_minutes` (default 120), checked
  when you send a prompt, if there are at least 2 new prompts or 8 new tool calls. The runner builds a digest of
  the session and runs a headless `claude -p` with the `logday` skill, which writes the notes.
- **Accurate time.** Active time leaves out gaps longer than 15 minutes. A day's total merges overlapping
  sessions, so parallel sessions are counted once.
- **One home per fact.** `logday` keeps a short daily note, a hub per project, one note per version (with how to
  reproduce it), topic notes organised by subject, a decisions log and reusable learning notes. Re-running it never
  duplicates an entry.
- **Knowledge back in every session.** At session start, a catalogue of the knowledge base (about 1.5K tokens) is
  injected: the current project's hub, open items, versions and topics, plus your other projects and global notes.
- **Read-only MCP tools:** `kb_search`, `kb_get` (whole note or one section), `kb_list`, `kb_related`, and
  `kb_tried` ("has something like this been tried before?").
- **Search by keyword or by meaning.** Keyword search (BM25) works out of the box. With Ollama and
  `nomic-embed-text` installed, search also matches by meaning, still entirely on your machine.
- **No repeated reads.** Re-reading an unchanged file in the same session is answered with "you already have
  this" (an immediate retry goes through). An optional run cache can skip test, build and lint commands that
  already passed on identical code; it is off by default.
- **Upkeep.** `brain lint` checks for broken links, orphans, duplicate names, version mismatches, tag variants,
  stale projects, old open items and possible secrets. `brain quiet` lists what has gone quiet, and `brain compact`
  keeps hubs and notes short without losing a line.
- **Effort summaries.** `brain efforts yesterday` (or `week`, a date or a range) lists the work done per project,
  with active time, from the daily notes.
- **Undo.** The vault is snapshotted before every write, and `brain undo` reverts a run.

## Requirements

- Claude Code, signed in. The background logger runs `claude -p` on your own Claude plan.
- Python 3.10 or newer. Standard library only; nothing to `pip install`.
- macOS, for the optional scheduler (`brain schedule`, which uses launchd). Everything else is plain Python.
- Optional: [Obsidian](https://obsidian.md) to browse the vault. The notes are plain Markdown, so brain works
  without it.
- Optional: [Ollama](https://ollama.com) with `nomic-embed-text`, for search by meaning.

## Install

1. Clone the repo and put the three folders in `~/.claude/skills/`, by symlink or copy. They must end up exactly at
   `~/.claude/skills/brain`, `~/.claude/skills/logday` and `~/.claude/skills/research`, because the skills and the
   logger call brain by that path.

   ```sh
   git clone https://github.com/NakulanT/brain.git ~/src/brain
   mkdir -p ~/.claude/skills
   for d in brain logday research; do ln -s ~/src/brain/$d ~/.claude/skills/$d; done
   # or: cp -R ~/src/brain/{brain,logday,research} ~/.claude/skills/
   ```

2. Point brain at your vault. Without this it uses `~/Documents/Obsidian Vault`. The folder must exist; brain
   fills in the remaining settings the first time it runs.

   ```sh
   mkdir -p ~/.brain
   echo '{"vault": "/path/to/your/vault"}' > ~/.brain/config.json
   ```

3. Mark your existing sessions as already handled, then build the index (this also writes `🏠 Home.md`) and check
   the setup. Without `init`, the first run would log every session from the last 7 days. Use `init --keep
   <id>,<id>` to keep particular sessions for logging.

   ```sh
   ~/.claude/skills/brain/bin/brain init
   ~/.claude/skills/brain/bin/brain index
   ~/.claude/skills/brain/bin/brain doctor
   ```

4. Restart Claude Code so it loads the plugin's hooks, MCP server and skills. Logging starts with your next
   session.

5. Optional: search by meaning.

   ```sh
   ollama pull nomic-embed-text
   ~/.claude/skills/brain/bin/brain index
   ```

6. Optional (macOS): install the launchd jobs. They run a catch-up every 30 minutes, an end-of-day run Mon–Fri at
   19:00 that logs everything up to that moment, and a weekly `lint --deep` on Mondays at 09:30. Remove them with
   `brain schedule uninstall`.

   ```sh
   ~/.claude/skills/brain/bin/brain schedule install
   ```

For a shorter command, add `alias brain=~/.claude/skills/brain/bin/brain` to your shell profile.

## Vault layout

`logday` creates folders and notes as it needs them. `🏠 Home.md` is generated by brain from the folders and
rewritten when it changes.

```
<vault>/
├── 🏠 Home.md                          generated start page; never edit it
├── 📅 Daily Notes/<year>/<year-month>/YYYY-MM-DD.md  what you did that day, and for how long
├── 🗂️ Projects/<Project>/               active projects, one folder each
│   ├── <Project>.md                    hub: what it is, Now, Open items, Versions, Notes
│   ├── <Short> — Decisions.md          what was chosen, why, and what was rejected
│   ├── versions/<Short> <version>.md   one note per version, with how to reproduce it
│   ├── topics/<Short> — <Topic>.md     what is known about a subject, with its evidence
│   ├── research/<claim>.md             research notes, changed only through `brain research`
│   └── archive/<Short> — Archive.md    old done items and retired lines, word for word
├── 📚 Knowledge/                        reusable notes: learning, commands, bugs
├── 🗄️ Archive/                          finished projects and one-off notes
├── ⚙️ System/                           templates, attachments and pages brain generates
│                                       (Brain/🩺 Brain Health.md, Brain/Research/…)
└── 🔒 Private/                          yours alone: never read, indexed, snapshotted or linked
```

## Commands

Run `~/.claude/skills/brain/bin/brain <command>`. Inside Claude Code, the `brain` skill runs these for you
(`/brain status`, "what did I do yesterday", "undo the last log" and so on).

| Command | What it does |
|---|---|
| `status` | Whether auto-logging is on, pending sessions, recent runs, schedule, KB size, search mode, last lint |
| `run [--now]` | Log finished sessions now; `--now` also logs sessions still in progress, up to this moment |
| `skip [--cwd DIR \| --session ID]` | Never log this session (default: the latest session in the current folder) |
| `relog [--cwd DIR \| --session ID]` | Re-log a session from scratch |
| `undo [--run ID] [--force]` | Revert the last logging or compact run from its snapshot. Notes you edited since are left alone unless you pass `--force` |
| `time [--cwd DIR \| --session ID]` | A session's start, end and active time per day, and the day's total |
| `efforts [today\|yesterday\|week\|last-week\|DATE\|DATE..DATE] [--project NAME]` | Work done per project, with active time, from the daily notes; never open items |
| `search <query> [--project SLUG] [--type T]` | Search the knowledge base |
| `get <note> [--section HEADING]` | Print a note, or one section of it |
| `list [--project SLUG] [--type T]` | List notes with one-line summaries |
| `related <note>` | What a note links to, what links to it, and the days that mention it |
| `tried "<idea>" [--project SLUG]` | Closest past versions, decisions and research for an idea |
| `catalogue [--cwd DIR]` | Print the catalogue a session in that folder would get |
| `index [--force]` | Update the index, `🏠 Home.md` and the embeddings (normally automatic) |
| `lint [--deep] [--no-write] [--print]` | Check the knowledge base and write `⚙️ System/Brain/🩺 Brain Health.md`; `--deep` also asks a read-only headless Claude to find contradictions |
| `quiet [--days N] [--project NAME] [--json]` | What hasn't changed for N days (default 14): open items, research, versions, notes. Read-only |
| `compact [--apply] [--tidy-only] [--project SLUG]` | Keep hubs and notes short. A dry run by default; `--apply` writes exactly what the dry run showed |
| `research new\|set\|suggest\|list\|impact\|map\|review\|lint …` | The research graph (see `research/SKILL.md`) |
| `pause [MINUTES]` / `pause resume` | Pause logging (default 60 minutes). It resumes by itself, and missed sessions are caught up |
| `schedule install\|uninstall\|status` | The macOS launchd jobs |
| `doctor` | Check that the logger can reach the `claude` binary, the logday skill, the transcripts and the vault |
| `cache [clear]` | Run-cache and read-dedupe stats, or clear the run cache |
| `init [--keep ID,ID]` | Mark existing sessions as already handled |
| `digest [--cwd DIR \| --session ID]` | Print the digest the logger would receive (for debugging) |
| `hook <event>` | Internal: called by the plugin's hooks |

## Settings

Settings live in `~/.brain/config.json`, and state (ledger, run log, snapshots, index, embeddings, `brain.log`) in
`~/.brain/`. The full list with defaults is `DEFAULTS` in `brain/bin/brainmain.py`. The ones you are most likely to
change:

| Key | Default | Controls |
|---|---|---|
| `vault` | `~/Documents/Obsidian Vault` | The vault (the `BRAIN_VAULT` environment variable overrides it) |
| `enabled` | `true` | Auto-logging on or off. For a break, prefer `brain pause`, which ends on its own |
| `model` | `sonnet` | The model the logger uses |
| `exclude_cwd` | `[]` | Folder prefixes that are never logged |
| `active_log_minutes` | `120` | How often an active session is logged (`0` turns it off) |
| `idle_minutes` / `settle_minutes` | `15` / `30` | A gap that counts as a break; how long a session sits idle before it counts as finished |
| `inject_catalogue` | `true` | The session-start catalogue |
| `search_mode` / `embed_model` | `hybrid` / `nomic-embed-text` | Keywords plus meaning, or `keyword` for BM25 only |
| `read_dedupe` / `run_cache` | `true` / `false` | Skip unchanged re-reads; skip commands that already passed. The run cache also needs `Bash\|Read` as the PreToolUse and PostToolUse matcher in `brain/hooks/hooks.json` |
| `compact_tidy_auto` / `compact_auto` | `true` / `false` | Tidy after every logging run; a weekly AI summarise step |
| `schedule_every_minutes` / `schedule_eod` / `schedule_lint` | `30` / `19:00` / `09:30` | The launchd times; run `brain schedule install` again after changing them |

## Privacy and safety

- **Everything stays on your machine,** with one exception: the logger sends a digest of each session to Claude by
  running `claude -p` on your own Claude plan, the same service the session itself used. `lint --deep` and the
  summarise step of `compact` do the same. Common secret patterns (API keys, tokens, private keys,
  `password=…`) are redacted from the digest first. Search by meaning uses a local Ollama model.
- **`🔒 Private/` is never read.** The logger runs with deny rules for reading, editing or writing anything under
  it, and it gets no general shell access, so it cannot get round those rules with `cat` or `grep`. brain's own indexing,
  snapshots and lint skip the folder too.
- **The logger's reach is narrow.** It gets file tools only, no web access, and only three `brain research`
  subcommands. It cannot write to `⚙️ System/`, `🏠 Home.md`, research notes, canvases or bases.
- **Every write can be undone.** brain snapshots the vault before each logging or compact run (the last 30 are
  kept in `~/.brain/snapshots/`), and `brain undo` reverts a run. It won't overwrite notes you edited afterwards
  unless you pass `--force`, and it never deletes research notes.
- **`brain compact` never deletes.** It moves old lines word for word to the project's Archive note and checks
  every moved line is there before keeping a change. It also refuses AI-written text containing numbers that
  aren't in the text it replaces.
- **Runs are logged.** `~/.brain/brain.log` records each run's outcome, and `~/.brain/runs.jsonl` records the files
  changed, the snapshot and the API-equivalent cost of each run. On a Claude plan, runs use your plan's usage
  limits and nothing is billed.

## Running tests

From the repo root:

```sh
python3 -m unittest discover -s brain/tests
```

The tests use temporary folders for brain's state and the vault; they never touch your real vault.

## License

[MIT](LICENSE)
