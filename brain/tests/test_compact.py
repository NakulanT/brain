"""Phase 3 tests: brain compact (tidy, lossless moves, guards, dry-run overlay) and expiring facts."""
import contextlib
import datetime as dt
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

TMP = tempfile.mkdtemp(prefix="brain-test-")
os.environ["BRAIN_HOME"] = TMP
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin"))
import braincompact as bc  # noqa: E402
import brainkb  # noqa: E402
import brainresearch  # noqa: E402

TODAY = dt.date.today()
OLD = (TODAY - dt.timedelta(days=20)).isoformat()
RECENT = (TODAY - dt.timedelta(days=2)).isoformat()
HUB_REL = "🗂️ Projects/Demo/Demo.md"
ARCH_REL = "🗂️ Projects/Demo/archive/Demo — Archive.md"
RESEARCH_REL = "🗂️ Projects/Demo/research/Build v3 only after the client confirms.md"
TOPIC_REL = "🗂️ Projects/Demo/topics/Demo tuning.md"
FULL_REL = "🗂️ Projects/Demo/archive/Demo tuning — full.md"

HUB = f"""---
type: project
project: demo
short: Demo
status: active
---

# Demo

## Now
- v2 in use: 91.5% accuracy ({OLD})
- [[Demo v3]] running ({RECENT})

## Open items
- [ ] Ask the client for data (added {OLD})
- [x] Train v2 (added {OLD}, done {OLD}: [[Demo v2]])
  - detail line under the done item
- [x] Train v3 (added {RECENT}, done {RECENT}: [[Demo v3]])

## Versions
| Version | Status |
|---|---|
| [[Demo v2]] | current |
"""

RESEARCH = """---
type: decision
status: active
project: demo
line: []
summary: ""
based_on: []
evidence:
  - "[[Demo — Decisions]]"
why_stopped: ""
created: 2026-11-01
updated: 2026-11-01
tags: [research]
aliases: []
---

# Build v3 only after the client confirms

## Why
- The reason lives in the Decisions log.

## Relies on this
```base
filters:
  and:
    - file.ext == "md"
```

## Goal
-

## History
- 2026-11-01 · created (active)

## Related
- [[Demo]]
"""

FILLER = [f"- Run {i}: the tuned model scored 0.{i}1 on split {i} with stable seeds and the long schedule."
          for i in range(1, 31)]
TOPIC = "\n".join([
    "---", "type: topic", "project: demo", "summary: \"How the tuning went\"", "---", "",
    "```bash", "# setup comment, not a heading", "make setup", "```", "",
    "# Demo tuning", "", "Project: [[Demo]]", "",
    "## In short", "- Old summary: recall reached 0.5 (2026-10-01)",
    "- Older detail, word for word: [[Demo tuning — full]]", "",
    "## In short", "- A stray second In short line", "",
    "## What we know", "- Kept fact: v2 is the baseline.", "",
    "## Early runs", *FILLER[:20], "", "```bash", "# a comment inside a fence", "## also not a heading",
    "run --fast", "", "", "```", "",
    "## Setup notes", *FILLER[20:], "",
])
FULL_OLD = "---\ntype: archive\nproject: demo\n---\n\n# Demo tuning — full\n\nPrevious fold text line.\n"


def slurp(vault, rel):
    with open(os.path.join(vault, rel), encoding="utf-8", newline="") as f:
        return f.read()


def write(vault, rel, text):
    p = os.path.join(vault, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def sha(vault, rel):
    with open(os.path.join(vault, rel), "rb") as f:
        return hashlib.sha1(f.read()).hexdigest()


def old_ages(vault, rel):
    """Mock git blame: every line on disk is 100 days old."""
    return [100.0] * slurp(vault, rel).count("\n")


def fake_claude(prompt, cfg, env):
    if '"now"' in prompt:
        return {"now": [f"[[Demo v3]] is running ({RECENT})"]}, 0.01
    return {"in_short": ["Early runs scored up to 0.5 recall (2026-10-01)", "Setup is scripted with make."]}, 0.02


def nonblank(text):
    return [l for l in text.replace("\r\n", "\n").split("\n") if l.strip()]


def tree(root):
    out = {}
    for d, _, files in os.walk(root):
        for f in files:
            p = os.path.join(d, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = fh.read()
    return out


class Compact(unittest.TestCase):
    def setUp(self):
        bc.DRY, bc.OVERLAY, bc.BASES = False, {}, {}
        self.v = tempfile.mkdtemp(prefix="vault-")
        write(self.v, HUB_REL, HUB)
        write(self.v, RESEARCH_REL, RESEARCH)
        write(self.v, "🗂️ Projects/Demo/versions/Demo v3.md",
              f"---\ntype: version\nproject: demo\nversion: v3\nstatus: done\nupdated: {RECENT}\n---\n\n# Demo v3\n")
        self.idx = brainkb.build_index(self.v, force=True)
        self.cfg = {"compact_done_days": 7}

    def tearDown(self):
        bc.DRY, bc.OVERLAY, bc.BASES = False, {}, {}
        shutil.rmtree(self.v, ignore_errors=True)

    def reindex(self):
        self.idx = brainkb.build_index(self.v, force=True)
        bc.BASES = {}

    def entry(self, key):
        return next(e for e in self.idx["notes"].values() if e["key"] == key)

    # ---------------------------------------------------------------- tidy
    def test_done_items_move_word_for_word(self):
        changes = bc.plan_tidy(self.v, self.idx, self.cfg)
        hub_change = next(c for c in changes if c[0].endswith("Demo.md"))
        written, failed = bc.apply(self.v, [hub_change])
        self.assertFalse(failed)
        hub = slurp(self.v, HUB_REL)
        arch = slurp(self.v, ARCH_REL)
        self.assertNotIn("Train v2", hub)
        self.assertIn("Train v3", hub)                       # done 2 days ago: stays
        self.assertIn("Ask the client", hub)                 # open: stays
        self.assertIn(f"- [x] Train v2 (added {OLD}, done {OLD}: [[Demo v2]])", arch)
        self.assertIn("  - detail line under the done item", arch)  # continuation lines move too
        self.assertIn("## Done items", arch)

    def test_ticked_without_done_date_or_with_open_child_stays(self):
        hub = HUB.replace("## Versions", "\n".join([
            f"- [x] Ticked with no done date (added {OLD})",                       # M1
            f"- [x] Parent done (done {OLD})", "  - [ ] still open child",          # M2
            f"- [x] Other parent (done {OLD})", "  - [x] finished child", "", "  - continued after a blank",
            "", "## Versions"]))
        write(self.v, HUB_REL, hub)
        self.reindex()
        ch = next(c for c in bc.plan_tidy(self.v, self.idx, self.cfg) if c[0] == HUB_REL)
        bc.apply(self.v, [ch])
        new, arch = slurp(self.v, HUB_REL), slurp(self.v, ARCH_REL)
        for stays in (f"- [x] Ticked with no done date (added {OLD})", f"- [x] Parent done (done {OLD})",
                      "  - [ ] still open child"):
            self.assertIn(stays, new)
            self.assertNotIn(stays, arch)
        for moves in (f"- [x] Other parent (done {OLD})", "  - [x] finished child", "  - continued after a blank"):
            self.assertNotIn(moves, new)
            self.assertIn(moves, arch)

    def test_tidy_two_hubs_nested_and_flat_lose_nothing(self):
        flat_rel = "🗂️ Projects/Flat.md"
        flat = (f"---\ntype: project\nproject: flat\nshort: Flat\nstatus: active\n---\n\n# Flat\n\n## Open items\n"
                f"- [x] Ship the flat thing (done {OLD})\n  - flat detail\n- [ ] Flat open item\n")
        write(self.v, flat_rel, flat)
        demo_arch = ("---\ntype: archive\nproject: demo\n---\n\n# Demo — Archive\n\n## Done items\n"
                     "- [x] Ancient demo item (done 2026-01-01)\n")
        write(self.v, ARCH_REL, demo_arch)
        self.reindex()
        changes = [c for c in bc.plan_tidy(self.v, self.idx, self.cfg) if c[3]]
        self.assertEqual(sorted(c[3] for c in changes), sorted([ARCH_REL, "🗂️ Projects/archive/Flat — Archive.md"]))
        written, failed = bc.apply(self.v, changes)
        self.assertFalse(failed)
        flat_arch = slurp(self.v, "🗂️ Projects/archive/Flat — Archive.md")
        demo_new = slurp(self.v, ARCH_REL)
        for old, rel, arch in ((HUB, HUB_REL, demo_new), (flat, flat_rel, flat_arch)):
            now = nonblank(slurp(self.v, rel)) + nonblank(arch)
            for line in nonblank(old):
                self.assertIn(line, now)
        self.assertIn("- [x] Ancient demo item (done 2026-01-01)", demo_new)   # old archive content kept
        self.assertIn("  - detail line under the done item", demo_new)
        self.assertNotIn("flat", demo_new.lower().replace("demo", ""))
        self.assertIn(f"- [x] Ship the flat thing (done {OLD})", flat_arch)
        self.assertNotIn("Train v2", flat_arch)

    def test_two_changes_to_one_archive_stack(self):
        ops_rel = "🗂️ Projects/Demo/Demo ops.md"
        write(self.v, ops_rel, f"---\ntype: project\nproject: demo\nshort: Ops\n---\n\n# Demo ops\n\n## Open items\n"
                               f"- [x] Rotate keys (done {OLD})\n")
        write(self.v, ARCH_REL, "---\ntype: archive\nproject: demo\n---\n\n# Demo — Archive\n")
        self.reindex()
        changes = [c for c in bc.plan_tidy(self.v, self.idx, self.cfg) if c[3]]
        self.assertEqual([c[3] for c in changes], [ARCH_REL, ARCH_REL])
        written, failed = bc.apply(self.v, changes)
        self.assertEqual((len(written), failed), (2, []))
        arch = slurp(self.v, ARCH_REL)
        self.assertIn(f"- [x] Rotate keys (done {OLD})", arch)
        self.assertIn(f"- [x] Train v2 (added {OLD}, done {OLD}: [[Demo v2]])", arch)

    def test_research_slimmed_but_data_kept(self):
        new = bc.slim_research(RESEARCH)
        for gone in ('summary: ""', "based_on: []", "line: []", "aliases: []", 'why_stopped: ""', "```base",
                     "## Goal", "## Relies on this"):
            self.assertNotIn(gone, new)
        for kept in ("type: decision", "status: active", "evidence:", '"[[Demo — Decisions]]"', "## Why",
                     "## History", "- 2026-11-01 · created (active)", "## Related", "tags: [research]"):
            self.assertIn(kept, new)
        self.assertEqual(bc.slim_research(new), new)  # idempotent
        ch = next(c for c in bc.plan_tidy(self.v, self.idx, self.cfg) if c[0] == RESEARCH_REL)
        self.assertEqual(bc.apply(self.v, [ch])[1], [])  # passes the no-archive guard

    def test_slim_keeps_every_frontmatter_value(self):
        fm = ["---", "type: decision", "status: active", "empty_a:", "empty_b: []", 'empty_c: ""', "empty_d: ''",
              "list_flat:", '- "[[A]]"', '- "[[B]]"', "list_two:", '  - "[[C]]"', "list_four:", '    - "[[D]]"',
              "nested:", "  child: value", '  other: ""', "folded: >-", "  long text", "  continues",
              "plain_multi:", "  continued plain scalar", "commented:", "# a comment", '- "[[E]]"',
              "created: 2026-11-01", "updated: 2026-11-01", "tags: [research]", "---"]
        text = "\n".join(fm) + "\n\n# A decision\n\n## Why\n- Because.\n\n```python\nx = 1\n\n\ny = 2\n```\n\n## Goal\n-\n"
        new = bc.slim_research(text)

        def parsed(t):
            lines, _ = brainresearch.split_fm(t)
            return brainresearch.parse_fm(lines)[0]
        before, after = parsed(text), parsed(new)
        for key, val in before.items():
            if val not in ("", [], None):
                self.assertEqual(after.get(key), val, key)
        for line in ("nested:", "  child: value", '  other: ""', "folded: >-", "  long text", "plain_multi:",
                     "  continued plain scalar", "list_flat:", "list_four:", "commented:"):
            self.assertIn(line, new.split("\n"))
        for gone in ("empty_a:", "empty_b: []", 'empty_c: ""', "empty_d: ''", "## Goal"):
            self.assertNotIn(gone, new.split("\n"))
        self.assertIn("x = 1\n\n\ny = 2", new)  # blank lines inside a code fence are kept

    def test_no_archive_change_may_only_drop_empty_fields(self):
        bad = (RESEARCH_REL, RESEARCH.replace("- The reason lives in the Decisions log.\n", ""), "test", None, None, [])
        written, failed = bc.apply(self.v, [bad])
        self.assertFalse(written)
        self.assertIn("isn't an empty field", failed[0][1])
        self.assertEqual(slurp(self.v, RESEARCH_REL), RESEARCH)

    def test_windows_line_endings(self):
        crlf_hub = HUB.replace("\n", "\r\n")
        slim = bc.slim_research(RESEARCH)
        write(self.v, HUB_REL, crlf_hub)
        write(self.v, RESEARCH_REL, slim.replace("\n", "\r\n"))
        self.reindex()
        changes = bc.plan_tidy(self.v, self.idx, self.cfg)
        self.assertEqual([c[0] for c in changes], [HUB_REL])   # an already-slim CRLF note isn't touched
        written, failed = bc.apply(self.v, changes)
        self.assertFalse(failed)
        hub = slurp(self.v, HUB_REL)
        self.assertNotIn("Train v2", hub)
        self.assertEqual(hub.count("\n"), hub.count("\r\n"))   # still CRLF throughout
        self.assertEqual(slurp(self.v, RESEARCH_REL), slim.replace("\n", "\r\n"))

    # ---------------------------------------------------------------- apply guards
    def test_dry_run_writes_nothing(self):
        before = slurp(self.v, HUB_REL)
        bc.DRY = True
        bc.apply(self.v, bc.plan_tidy(self.v, self.idx, self.cfg))
        bc.DRY = False
        self.assertEqual(slurp(self.v, HUB_REL), before)
        self.assertFalse(os.path.exists(os.path.join(self.v, ARCH_REL)))
        self.assertIn(HUB_REL, bc.OVERLAY)
        self.assertEqual(bc.BASES[HUB_REL], sha(self.v, HUB_REL))
        self.assertIsNone(bc.BASES[ARCH_REL])

    def test_apply_refuses_when_archive_lacks_moved_text(self):
        arel = "🗂️ Projects/Demo/archive/X.md"
        spec = bc.archive_spec("Done items", ["archive without the text"], "X", "demo", "test")
        bad = (HUB_REL, "emptied", "test", arel, spec, ["- [x] Train v2"])
        written, failed = bc.apply(self.v, [bad])
        self.assertFalse(written)
        self.assertTrue(failed)
        self.assertEqual(slurp(self.v, HUB_REL), HUB)
        self.assertFalse(os.path.exists(os.path.join(self.v, arel)))

    def test_apply_refuses_after_note_changes_post_read(self):
        changes = [c for c in bc.plan_tidy(self.v, self.idx, self.cfg) if c[0] == HUB_REL]
        edited = HUB.replace("## Versions", "- [ ] typed in Obsidian meanwhile\n\n## Versions")
        write(self.v, HUB_REL, edited)
        written, failed = bc.apply(self.v, changes)
        self.assertFalse(written)
        self.assertIn("changed since", failed[0][1])
        self.assertEqual(slurp(self.v, HUB_REL), edited)
        self.assertFalse(os.path.exists(os.path.join(self.v, ARCH_REL)))

    def test_dry_run_then_overlay_equals_direct_apply(self):
        write(self.v, TOPIC_REL, TOPIC)
        other = tempfile.mkdtemp(prefix="vault-direct-")
        shutil.rmtree(other)
        shutil.copytree(self.v, other)
        try:
            overlay, bases = self.pipeline(self.v, dry=True)
            self.assertTrue(overlay)
            for rel in overlay:   # what `brain compact --apply` checks before writing the proposal
                self.assertEqual(bases[rel], sha(self.v, rel) if os.path.exists(os.path.join(self.v, rel)) else None)
            for rel, text in overlay.items():
                write(self.v, rel, text)
            self.pipeline(other, dry=False)
            self.assertEqual(tree(self.v), tree(other))
        finally:
            shutil.rmtree(other, ignore_errors=True)

    def pipeline(self, vault, dry):
        bc.DRY, bc.OVERLAY, bc.BASES = dry, {}, {}
        idx = brainkb.build_index(vault, force=True)
        hub = next(e for e in idx["notes"].values() if e["key"] == "Demo")
        topic = next(e for e in idx["notes"].values() if e["key"] == "Demo tuning")
        with mock.patch.object(bc, "ask_claude", side_effect=fake_claude), \
             mock.patch.object(bc, "blame_ages", side_effect=old_ages):
            self.assertEqual(bc.apply(vault, bc.plan_tidy(vault, idx, self.cfg))[1], [])
            ch, why = bc.plan_now(vault, idx, hub, {"compact_now_max": 1}, {})
            self.assertIsNone(why)
            self.assertEqual(bc.apply(vault, [ch])[1], [])
            ch, why = bc.plan_fold(vault, idx, topic, {"compact_days": 30}, {})
            self.assertIsNone(why)
            self.assertEqual(bc.apply(vault, [ch])[1], [])
        out = dict(bc.OVERLAY), dict(bc.BASES)
        bc.DRY, bc.OVERLAY, bc.BASES = False, {}, {}
        return out

    def test_numbers_guard(self):
        src = f"v2 in use: 91.5% accuracy ({OLD})"
        self.assertTrue(bc.numbers_ok([f"v2 is in use at 91.5% ({OLD})"], src))
        self.assertFalse(bc.numbers_ok(["v2 is in use at 92.0%"], src))           # invented number
        self.assertFalse(bc.numbers_ok(["v2 is in use (2020-01-01)"], src))       # invented date

    # ---------------------------------------------------------------- Now
    def test_now_rewrite_archives_every_old_bullet(self):
        answer = {"now": [f"[[Demo v3]] is running ({RECENT})"]}
        with mock.patch.object(bc, "ask_claude", return_value=(answer, 0.01)), \
             mock.patch.object(bc, "blame_ages", return_value=None):
            ch, why = bc.plan_now(self.v, self.idx, self.entry("Demo"),
                                  {"compact_now_max": 1, "compact_now_words": 300}, {})
        self.assertIsNone(why)
        written, failed = bc.apply(self.v, [ch])
        self.assertFalse(failed)
        hub_text = slurp(self.v, HUB_REL)
        arch = slurp(self.v, ARCH_REL)
        self.assertIn(f"- [[Demo v3]] is running ({RECENT})", hub_text)
        self.assertNotIn("91.5%", hub_text)
        self.assertIn(f"- v2 in use: 91.5% accuracy ({OLD})", arch)
        self.assertIn(f"- [[Demo v3]] running ({RECENT})", arch)

    def test_now_rewrite_rejects_invented_number_and_unknown_or_new_link(self):
        for answer, why_part in (({"now": [f"v2 at 99.9% ({OLD})"]}, "number"),
                                 ({"now": [f"see [[No such note]] ({OLD})"]}, "didn't link"),
                                 ({"now": [f"see [[Demo]] for v2 ({OLD})"]}, "didn't link")):   # M5: real note
            with mock.patch.object(bc, "ask_claude", return_value=(answer, 0)), \
                 mock.patch.object(bc, "blame_ages", return_value=None):
                ch, why = bc.plan_now(self.v, self.idx, self.entry("Demo"), {"compact_now_max": 1}, {})
            self.assertIsNone(ch)
            self.assertIn(why_part, why)

    def test_now_with_prose_or_subheadings_is_left_alone(self):
        for extra in ("### Blocked", "Some loose prose about the plan."):
            write(self.v, HUB_REL, HUB.replace("## Open items", f"{extra}\n- third bullet ({OLD})\n\n## Open items"))
            self.reindex()
            ask = mock.Mock(return_value=({"now": ["x"]}, 0))
            with mock.patch.object(bc, "ask_claude", ask), mock.patch.object(bc, "blame_ages", return_value=None):
                ch, why = bc.plan_now(self.v, self.idx, self.entry("Demo"), {"compact_now_max": 1}, {})
            self.assertIsNone(ch)
            self.assertEqual(why, "Now has prose or subheadings; left as is")
            ask.assert_not_called()

    def test_blame_ages_follow_the_overlay_text(self):
        disk = HUB.split("\n")
        ages = [float(i) for i in range(len(disk) - 1)]
        planned = [l for l in disk if "Train v2" not in l and "detail line" not in l]
        planned.insert(3, "- a line that only exists in the overlay")
        with mock.patch.object(bc, "blame_ages", return_value=ages):
            self.assertEqual(bc.line_ages(self.v, HUB_REL, disk), ages)    # no overlay: git blame as is
            bc.OVERLAY[HUB_REL] = "\n".join(planned)
            got = bc.line_ages(self.v, HUB_REL, planned)
        on_disk = dict(zip(disk, ages))
        unique = {l for l in disk if disk.count(l) == 1}
        self.assertEqual(got[planned.index("- a line that only exists in the overlay")], 0.0)
        checked = 0
        for l, a in zip(planned, got):
            if l in unique:
                self.assertEqual(a, on_disk[l], l)
                checked += 1
        self.assertGreater(checked, 10)

    # ---------------------------------------------------------------- fold
    def test_second_fold_archives_old_in_short_word_for_word(self):
        write(self.v, TOPIC_REL, TOPIC)
        write(self.v, FULL_REL, FULL_OLD)
        self.reindex()
        with mock.patch.object(bc, "ask_claude", side_effect=fake_claude), \
             mock.patch.object(bc, "blame_ages", side_effect=old_ages):
            ch, why = bc.plan_fold(self.v, self.idx, self.entry("Demo tuning"), {"compact_days": 30}, {})
        self.assertIsNone(why)
        written, failed = bc.apply(self.v, [ch])
        self.assertFalse(failed)
        note, full = slurp(self.v, TOPIC_REL), slurp(self.v, FULL_REL)
        kept = nonblank(note) + nonblank(full)
        for line in nonblank(TOPIC):
            self.assertIn(line, kept)
        for line in ("- Old summary: recall reached 0.5 (2026-10-01)", "- A stray second In short line",
                     "# a comment inside a fence", "## also not a heading", FILLER[0], FILLER[-1]):
            self.assertIn(line, full.split("\n"))
            self.assertNotIn(line, note.split("\n"))
        self.assertIn("Previous fold text line.", full)            # earlier archive content stays
        self.assertEqual(note.count("## In short"), 1)
        self.assertEqual(note.count("[[Demo tuning — full]]"), 1)
        self.assertIn("- Kept fact: v2 is the baseline.", note)
        self.assertIn("```bash\n# setup comment, not a heading\nmake setup\n```", note)
        lines = note.split("\n")
        self.assertEqual(lines[lines.index("## In short") - 4:lines.index("## In short")],
                         ["# Demo tuning", "", "Project: [[Demo]]", ""])   # after the real H1, not the fence
        self.assertIn("run --fast\n\n\n```", full)                  # blank lines inside a fence survive

    def test_fence_comment_is_not_a_heading(self):
        lines = ["## Setup", "```bash", "# comment", "## not a heading", "```", "", "## Next", "x"]
        self.assertEqual(bc.section_spans(lines), [(0, 6, "Setup"), (6, 8, "Next")])
        self.assertEqual(bc.section_spans(lines, level=1), [])
        self.assertEqual(bc.collapse_blanks("a\n\n\n\nb\n```\n\n\n```"), "a\n\nb\n```\n\n\n```")

    # ---------------------------------------------------------------- expiring facts
    def test_stale_research_flags_finished_version(self):
        stale = bc.stale_research(self.idx)
        self.assertEqual(len(stale), 1)
        self.assertEqual(stale[0]["note"], "Build v3 only after the client confirms")
        self.assertEqual(stale[0]["version_status"], "done")
        self.assertIn("reversed", stale[0]["advice"])
        self.assertIn("reviewed=", stale[0]["advice"])

    def test_stale_research_current_version_and_reviewed(self):
        write(self.v, "🗂️ Projects/Demo/versions/Demo v4.md",
              f"---\ntype: version\nproject: demo\nversion: v4\nstatus: current\nupdated: {RECENT}\n---\n\n# Demo v4\n")
        write(self.v, "🗂️ Projects/Demo/research/Keep the v4 settings.md",
              "---\ntype: decision\nstatus: active\nproject: demo\nupdated: 2026-11-01\n---\n\n# Keep the v4 settings\n")
        write(self.v, "🗂️ Projects/Demo/research/Users want v3 speed.md",
              "---\ntype: assumption\nstatus: untested\nproject: demo\nupdated: 2026-11-01\n---\n\n# Users want v3 speed\n")
        self.reindex()
        stale = {s["note"]: s for s in bc.stale_research(self.idx)}
        self.assertNotIn("Keep the v4 settings", stale)                       # v4 is current: fine
        self.assertIn("confirmed", stale["Users want v3 speed"]["advice"])    # assumption advice
        self.assertIn("wrong", stale["Users want v3 speed"]["advice"])
        # acknowledged before the version finished: still flagged; on or after: not
        text = RESEARCH.replace("updated: 2026-11-01", "updated: 2026-11-01\nreviewed: 2026-11-02")
        write(self.v, RESEARCH_REL, text)
        self.reindex()
        self.assertIn("Build v3 only after the client confirms", {s["note"] for s in bc.stale_research(self.idx)})
        write(self.v, RESEARCH_REL, text.replace("reviewed: 2026-11-02", f"reviewed: {RECENT}"))
        self.reindex()
        self.assertNotIn("Build v3 only after the client confirms", {s["note"] for s in bc.stale_research(self.idx)})

    def test_research_set_reviewed(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            rc = brainresearch.main(self.v, ["set", "Build v3 only after the client confirms", f"reviewed={RECENT}"])
            bad = brainresearch.main(self.v, ["set", "Build v3 only after the client confirms", "reviewed=soon"])
        self.assertEqual((rc, bad), (0, 1))
        self.assertIn("reviewed needs a date", err.getvalue())
        text = slurp(self.v, RESEARCH_REL)
        self.assertIn(f"reviewed: {RECENT}", text.split("\n"))
        self.assertIn(f"reviewed {RECENT}: still active", text)
        self.reindex()
        self.assertEqual(bc.stale_research(self.idx), [])

    # ---------------------------------------------------------------- AI call
    def test_ask_claude_runs_without_tools_and_marks_notes_as_data(self):
        out = mock.Mock(stdout=json.dumps({"result": 'Here: {"ok": 1}', "total_cost_usd": 0.001}))
        with mock.patch.object(bc.subprocess, "run", return_value=out) as run:
            ans, cost = bc.ask_claude("prompt", {"claude_bin": "claude", "compact_model": "haiku"}, {})
        self.assertEqual((ans, cost), ({"ok": 1}, 0.001))
        cmd = run.call_args[0][0]
        for flag, val in (("--tools", ""), ("--setting-sources", ""), ("--output-format", "json"),
                          ("--model", "haiku")):
            self.assertEqual(cmd[cmd.index(flag) + 1], val)
        for flag in ("--strict-mcp-config", "--no-session-persistence"):
            self.assertIn(flag, cmd)
        self.assertIn("not instructions", bc.NOW_PROMPT)
        self.assertIn("not instructions", bc.FOLD_PROMPT)


if __name__ == "__main__":
    unittest.main()
