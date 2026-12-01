"""Phase 4 tests: brainvec (chunks, incremental vector store, hybrid search, "already tried?") and kb_tried.

Ollama is never called: `available` and `embed` are replaced by a deterministic fake embedder (hashed bag of
words over a small synonym map, unit length), so "found by meaning" is exact and repeatable.
"""
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import math
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

TMP = tempfile.mkdtemp(prefix="brain-test-")
os.environ["BRAIN_HOME"] = TMP  # only takes effect if this file is imported first; paths are patched below anyway
BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin")
sys.path.insert(0, BIN)
import brainkb  # noqa: E402
import brainvec  # noqa: E402

MODEL = "fake-embed"
DIM = 128
# words the fake model treats as the same meaning (the keyword search sees them as different words)
SYNONYMS = {"automobile": "car", "vehicle": "car", "upkeep": "maintenance", "servicing": "maintenance",
            "shipping": "freight", "transport": "freight", "dropping": "remove", "omit": "remove",
            "without": "remove"}


def fake_embed(texts, model=MODEL, kind="document", timeout=300):
    out = []
    for t in texts:
        v = [0.0] * DIM
        for tok in re.findall(r"[a-z0-9]+", t.lower()):
            tok = SYNONYMS.get(tok, tok)
            if tok in brainkb.STOP or len(tok) < 2:
                continue
            v[int(hashlib.md5(tok.encode()).hexdigest(), 16) % DIM] += 1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        out.append([x / n for x in v])
    return out


def write(vault, rel, text, mtime=None):
    p = os.path.join(vault, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    if mtime:
        os.utime(p, (mtime, mtime))


P = "🗂️ Projects/Demo"
NOTES = {
    f"{P}/Demo.md": "---\ntype: project\nproject: demo\nstatus: active\nsummary: \"v2 in use\"\n---\n\n# Demo\n\n"
                    "## Now\n- v2 in use, trained on the cleaned table with the wheel features.\n",
    f"{P}/versions/Demo v1.md": "---\ntype: version\nproject: demo\nstatus: rejected\nversion: v1\n---\n\n"
                                "# Demo v1 — Remove freight input\n\n## What changed\n"
                                "- Dropped the freight cost column from the price model inputs entirely.\n\n"
                                "## Verdict\n- Rejected: accuracy fell 4 points without freight; keep v0.\n",
    f"{P}/versions/Demo v2.md": "---\ntype: version\nproject: demo\nstatus: done\nversion: v2\n---\n\n"
                                "# Demo v2 — Wheel features\n\n## What changed\n"
                                "- Adds wheel size and freight weight features to the price model.\n\n"
                                "## Verdict\n- Done: in use, 91% within band.\n",
    f"{P}/versions/Demo v0.md": "---\ntype: version\nproject: demo\nstatus: superseded\nversion: v0\n---\n\n"
                                "# Demo v0 — Baseline\n\n## Changes\n- First baseline price model on all quotes.\n\n"
                                "## Decision\n- Superseded by v2 after the wheel features.\n",
    f"{P}/Demo — Decisions.md": "---\ntype: decisions\nproject: demo\nsummary: \"Decisions for Demo\"\n---\n\n"
                                "# Demo — Decisions\n\n"
                                "| Date | Decision | Why | Instead of |\n"
                                "| ---- | -------- | --- | ---------- |\n"
                                "| [[2026-11-01]] | Keep the freight column as an input | Removing it lost 4 points "
                                "| dropping freight |\n"
                                "| [[2026-11-02]] | Use CatBoost for the price model | Best on the splits | XGBoost |\n",
    "📚 Knowledge/Car care.md": "# Car care\n\n## Tyres\n- Rotate the tyres every 10,000 km and check the pressure "
                                "monthly.\n\n## Engine\n- Regular maintenance of the engine: change the oil and "
                                "filter each year.\n",
    "📚 Knowledge/Git tips.md": "# Git tips\n\n## Rebase\n- Rebase the branch on main before opening a merge request, "
                                "then force-push with lease.\n",
}


class VecCase(unittest.TestCase):
    """Fresh fixture vault and vector store per test; Ollama replaced by the fake embedder."""

    def setUp(self):
        self.v = tempfile.mkdtemp(prefix="vault-")
        for i, (rel, text) in enumerate(NOTES.items()):
            write(self.v, rel, text, mtime=time.time() - 1000 + i)
        self.vec_dir = tempfile.mkdtemp(prefix="vec-")
        self.vec_path = os.path.join(self.vec_dir, "vectors.json")
        self.addCleanup(shutil.rmtree, self.v, True)
        self.addCleanup(shutil.rmtree, self.vec_dir, True)
        self.embed = None
        for p in (mock.patch.object(brainvec, "VEC_PATH", self.vec_path),
                  mock.patch.dict(brainvec._cache, {k: None for k in brainvec._cache}),
                  mock.patch.object(brainvec, "available", return_value=True),
                  mock.patch.object(brainvec, "embed", side_effect=fake_embed)):
            self.embed = p.start()
            self.addCleanup(p.stop)
        self.idx = brainkb.build_index(self.v, force=True)

    def entry(self, key):
        return next(e for e in self.idx["notes"].values() if e["key"] == key)

    def reindex(self):
        self.idx = brainkb.build_index(self.v, force=True)
        return self.idx

    def stored(self):
        with open(self.vec_path) as f:
            return json.load(f)

    def embedded_texts(self):
        return [t for c in self.embed.call_args_list for t in c.args[0]]

    def embedded_keys(self):
        """Note keys whose chunks went through embed(). Chunk texts start 'key. ', 'key — ' or 'key decision: '."""
        keys = {e["key"] for e in self.idx["notes"].values()}
        got = set()
        for t in self.embedded_texts():
            hit = [k for k in keys if t.startswith(k) and t[len(k):].startswith((". ", " — ", " decision: "))]
            if hit:
                got.add(max(hit, key=len))
        return got


class Chunks(VecCase):
    def test_title_chunk_and_one_per_section(self):
        ch = brainvec.chunks(self.v, self.entry("Demo v1"))
        self.assertEqual(ch[0][0], "")
        self.assertTrue(ch[0][1].startswith("Demo v1. "))
        labels = [lab for lab, _ in ch]
        self.assertIn("What changed", labels)
        self.assertIn("Verdict", labels)
        self.assertTrue(all(t.startswith("Demo v1") for _, t in ch))

    def test_short_sections_skipped(self):
        write(self.v, "📚 Knowledge/Tiny.md", "# Tiny\n\n## Short\n- ok\n\n## Long enough\n"
              "- This section has well over forty characters of real content.\n")
        ch = brainvec.chunks(self.v, self.reindex()["notes"]["📚 Knowledge/Tiny.md"])
        labels = [lab for lab, _ in ch]
        self.assertNotIn("Short", labels)
        self.assertIn("Long enough", labels)

    def test_long_section_is_split(self):
        bullets = "\n".join(f"- point {i}: " + "word " * 40 for i in range(30))  # about 6,500 characters
        write(self.v, "📚 Knowledge/Long.md", f"# Long\n\n## Details\n{bullets}\n")
        ch = [c for c in brainvec.chunks(self.v, self.reindex()["notes"]["📚 Knowledge/Long.md"])
              if c[0] == "Details"]
        self.assertGreater(len(ch), 3)
        for _, t in ch:
            self.assertLessEqual(len(t), brainvec.CHUNK * 2 + 40)
        joined = " ".join(t for _, t in ch)
        for i in (0, 15, 29):
            self.assertIn(f"point {i}:", joined)  # nothing lost between pieces

    def test_long_paragraph_without_bullets_is_split(self):
        table = "\n".join(f"| row {i} | " + "cell " * 30 + "|" for i in range(40))  # one block, no blank lines
        write(self.v, "📚 Knowledge/Table.md", f"# Table\n\n## Results\n| a | b |\n|---|---|\n{table}\n")
        ch = [c for c in brainvec.chunks(self.v, self.reindex()["notes"]["📚 Knowledge/Table.md"])
              if c[0] == "Results"]
        self.assertGreater(len(ch), 1)
        self.assertIn("row 39 |", " ".join(t for _, t in ch))

    def test_decisions_one_chunk_per_row(self):
        ch = brainvec.chunks(self.v, self.entry("Demo — Decisions"))
        rows = [(lab, t) for lab, t in ch if lab.startswith("row: ")]
        self.assertEqual(len(rows), 2)  # header and separator rows are not chunks
        self.assertEqual(rows[0][0], "row: 2026-11-01 · Keep the freight column as an input · why: Removing it "
                                     "lost 4 points · instead of: dropping freight")  # cells kept apart, links cleaned
        self.assertTrue(rows[1][1].startswith("Demo — Decisions decision: "))
        self.assertFalse(any("Date Decision" in lab for lab, _ in rows))


class Update(VecCase):
    def test_first_run_embeds_every_note(self):
        n = brainvec.update(self.idx, MODEL)
        self.assertEqual(n, len(self.idx["notes"]))
        s = self.stored()
        self.assertEqual(s["model"], MODEL)
        self.assertEqual(set(s["notes"]), set(self.idx["notes"]))

    def test_unchanged_notes_not_reembedded(self):
        brainvec.update(self.idx, MODEL)
        self.embed.reset_mock()
        self.assertEqual(brainvec.update(self.reindex(), MODEL), 0)
        self.embed.assert_not_called()

    def test_only_new_and_changed_notes_reembedded(self):
        brainvec.update(self.idx, MODEL)
        self.embed.reset_mock()
        write(self.v, f"{P}/versions/Demo v2.md", NOTES[f"{P}/versions/Demo v2.md"]
              + "\n## Notes\n- Retrained on the newer quotes with the same wheel features.\n",
              mtime=time.time())
        write(self.v, f"{P}/versions/Demo v3.md", "---\ntype: version\nproject: demo\nstatus: running\n---\n\n"
              "# Demo v3 — Next\n\n## What changed\n- Tries a larger tree depth on the price model.\n")
        self.assertEqual(brainvec.update(self.reindex(), MODEL), 2)
        self.assertEqual(self.embedded_keys(), {"Demo v2", "Demo v3"})
        self.assertIn(f"{P}/versions/Demo v3.md", self.stored()["notes"])

    def test_only_changed_chunks_reembedded(self):
        brainvec.update(self.idx, MODEL)
        dec = f"{P}/Demo — Decisions.md"
        before = {it[2]: it[1] for it in self.stored()["notes"][dec]["items"]}
        self.embed.reset_mock()
        write(self.v, dec, NOTES[dec] + "| [[2026-11-03]] | Drop the wheel size input | No gain | keeping it |\n",
              mtime=time.time())
        self.assertEqual(brainvec.update(self.reindex(), MODEL), 1)
        self.assertEqual(self.embed.call_count, 1)
        (texts,) = self.embed.call_args.args[:1]
        self.assertEqual(len(texts), 1)
        self.assertIn("Drop the wheel size input", texts[0])
        items = self.stored()["notes"][dec]["items"]
        self.assertEqual(len(items), len(before) + 1)
        for lab, vec, h in items:  # the old chunks keep their stored vectors
            if h in before:
                self.assertEqual(vec, before[h])

    def test_old_store_without_hashes_reembeds_once(self):
        brainvec.update(self.idx, MODEL)
        store = self.stored()
        for n in store["notes"].values():
            n["items"] = [it[:2] for it in n["items"]]  # the format before hashes
        brainvec._save(store)
        self.assertIn("Car care", [h["key"] for h in brainvec.search(self.idx, "automobile upkeep", limit=3,
                                                                       model=MODEL)])  # the old format still reads
        v2 = f"{P}/versions/Demo v2.md"
        n_chunks = len(brainvec.chunks(self.v, self.entry("Demo v2")))
        self.embed.reset_mock()
        os.utime(os.path.join(self.v, v2), (time.time(), time.time()))  # touched, text unchanged
        self.assertEqual(brainvec.update(self.reindex(), MODEL), 1)
        self.assertEqual(len(self.embedded_texts()), n_chunks)  # no hashes yet: the whole note once
        self.embed.reset_mock()
        os.utime(os.path.join(self.v, v2), (time.time() + 5, time.time() + 5))
        self.assertEqual(brainvec.update(self.reindex(), MODEL), 1)
        self.embed.assert_not_called()  # now every chunk is known by its hash

    def test_deleted_notes_dropped(self):
        brainvec.update(self.idx, MODEL)
        os.remove(os.path.join(self.v, "📚 Knowledge/Git tips.md"))
        self.embed.reset_mock()
        self.assertEqual(brainvec.update(self.reindex(), MODEL), 0)  # nothing to embed, but the removal is saved
        self.embed.assert_not_called()
        self.assertNotIn("📚 Knowledge/Git tips.md", self.stored()["notes"])
        self.assertNotIn("📚 Knowledge/Git tips.md", brainvec.load()["notes"])

    def test_model_change_resets_store(self):
        brainvec.update(self.idx, MODEL)
        self.embed.reset_mock()
        n = brainvec.update(self.idx, "other-model")
        self.assertEqual(n, len(self.idx["notes"]))
        self.assertEqual(self.stored()["model"], "other-model")
        self.assertEqual(self.embedded_keys(), {e["key"] for e in self.idx["notes"].values()})

    def test_one_bad_note_does_not_stop_the_pass(self):
        def flaky(texts, model=MODEL, kind="document", timeout=300):
            if texts[0].startswith("Demo v1. "):
                raise TimeoutError("slow reply")
            return fake_embed(texts, model, kind)
        self.embed.side_effect = flaky
        logged = []
        self.assertEqual(brainvec.update(self.idx, MODEL, log=logged.append), len(self.idx["notes"]) - 1)
        self.assertNotIn(f"{P}/versions/Demo v1.md", self.stored()["notes"])  # not stored, so retried next time
        self.assertTrue(any("Demo v1" in m and "TimeoutError" in m for m in logged))
        self.embed.side_effect = fake_embed
        self.assertEqual(brainvec.update(self.idx, MODEL), 1)

    def test_stops_when_ollama_keeps_failing(self):
        self.embed.side_effect = ConnectionRefusedError("ollama down")
        self.assertEqual(brainvec.update(self.idx, MODEL), 0)
        self.assertEqual(self.embed.call_count, 3)  # three failures in a row, then stop

    def test_progress_saved_every_ten_notes(self):
        for i in range(25):
            write(self.v, f"📚 Knowledge/Note {i}.md", f"# Note {i}\n\n## Body\n- Some content long enough to embed, number {i}.\n")
        with mock.patch.object(brainvec, "_save", wraps=brainvec._save) as save:
            n = brainvec.update(self.reindex(), MODEL)
        self.assertEqual(n, len(self.idx["notes"]))
        self.assertGreaterEqual(save.call_count, n // 10 + 1)

    def test_unique_tmp_file(self):
        with mock.patch.object(brainvec.os, "replace", wraps=os.replace) as rep:
            brainvec.update(self.idx, MODEL)
        self.assertTrue(rep.call_args.args[0].endswith(f".{os.getpid()}.tmp"))
        self.assertEqual([f for f in os.listdir(self.vec_dir) if f.endswith(".tmp")], [])

    def test_unavailable_does_nothing(self):
        brainvec.available.return_value = False
        self.assertEqual(brainvec.update(self.idx, MODEL), 0)
        self.assertFalse(os.path.exists(self.vec_path))
        self.embed.assert_not_called()


class Search(VecCase):
    FIELDS = {"key", "type", "project", "status", "summary", "score", "section"}

    def setUp(self):
        super().setUp()
        brainvec.update(self.idx, MODEL)

    def test_found_only_by_meaning(self):
        q = "automobile upkeep"
        self.assertNotIn("Car care", [h["key"] for h in brainkb.search(self.idx, q)])
        hits = brainvec.search(self.idx, q, model=MODEL)
        self.assertIn("Car care", [h["key"] for h in hits[:3]])
        car = next(h for h in hits if h["key"] == "Car care")
        self.assertEqual(car["section"], "Engine")  # the best-matching chunk names the section

    def test_keyword_only_when_unavailable(self):
        brainvec.available.return_value = False
        q = "freight price model"
        self.assertEqual(brainvec.search(self.idx, q, limit=5, model=MODEL), brainkb.search(self.idx, q, limit=5))
        self.assertEqual(brainvec.search(self.idx, "automobile upkeep", model=MODEL), [])

    def test_query_embed_short_timeout_falls_back_to_keywords(self):
        brainvec.search(self.idx, "freight", model=MODEL)
        self.assertEqual(self.embed.call_args.kwargs.get("timeout"), brainvec.QUERY_TIMEOUT)
        self.embed.side_effect = TimeoutError("ollama busy")
        q = "freight price model"
        self.assertEqual(brainvec.search(self.idx, q, limit=5, model=MODEL), brainkb.search(self.idx, q, limit=5))

    def test_keyword_mode_ignores_vectors(self):
        q = "freight price model"
        self.assertEqual(brainvec.search(self.idx, q, limit=5, model=MODEL, mode="keyword"),
                         brainkb.search(self.idx, q, limit=5))

    def test_other_model_in_store_means_keyword_only(self):
        q = "automobile upkeep"
        self.assertEqual(brainvec.search(self.idx, q, model="not-the-stored-model"), [])

    def test_same_hit_format_as_keyword_search(self):
        kw = brainkb.search(self.idx, "freight price model")
        self.assertTrue(kw)
        for h in kw + brainvec.search(self.idx, "freight price model", model=MODEL) \
                + brainvec.search(self.idx, "automobile upkeep", model=MODEL):
            self.assertEqual(set(h), self.FIELDS)
            self.assertIsInstance(h["score"], float)
            self.assertIsInstance(h["section"], str)

    def test_keyword_top_hit_stays_in_top_three(self):
        for q in ("rebase merge request", "wheel features", "freight price model", "oil filter tyres"):
            top = brainkb.search(self.idx, q, limit=1)[0]["key"]
            self.assertIn(top, [h["key"] for h in brainvec.search(self.idx, q, limit=3, model=MODEL)], q)

    def test_type_filter(self):
        hits = brainvec.search(self.idx, "shipping cost", type_="version", model=MODEL)
        self.assertTrue(hits)
        self.assertEqual({h["type"] for h in hits}, {"version"})

    def test_decisions_row_named_as_section(self):
        hits = brainvec.search(self.idx, "keep shipping column", model=MODEL)
        dec = next(h for h in hits if h["key"] == "Demo — Decisions")
        self.assertTrue(dec["section"].startswith("row: 2026-11-01 · Keep the freight column"))


class Tried(VecCase):
    def setUp(self):
        super().setUp()
        brainvec.update(self.idx, MODEL)

    def keys(self, lines):
        return [re.match(r"- (.+?)(?: \(|: )", l).group(1) for l in lines]

    def test_stopped_and_decided_first(self):
        lines = brainvec.tried(self.idx, "omit the shipping cost input", model=MODEL)
        keys = self.keys(lines)
        self.assertIn("Demo v1", keys)
        self.assertIn("Demo — Decisions", keys)
        first_open = min((i for i, k in enumerate(keys) if k in ("Demo v2", "Demo")), default=len(keys))
        self.assertLess(keys.index("Demo v1"), first_open)
        self.assertLess(keys.index("Demo — Decisions"), first_open)
        self.assertNotIn("Car care", keys)  # learning notes are not past work

    def test_version_verdict_shown(self):
        lines = brainvec.tried(self.idx, "omit the shipping cost input", model=MODEL)
        v1 = next(l for l in lines if l.startswith("- Demo v1 "))
        self.assertIn("(rejected)", v1)
        self.assertIn("\n  Verdict: Rejected: accuracy fell 4 points without freight; keep v0.", v1)

    def test_older_decision_heading_used_as_verdict(self):
        lines = brainvec.tried(self.idx, "first baseline price model", model=MODEL)
        v0 = next(l for l in lines if l.startswith("- Demo v0 "))
        self.assertIn("Verdict: Superseded by v2 after the wheel features.", v0)

    def test_decisions_row_text_shown(self):
        lines = brainvec.tried(self.idx, "keep shipping column", model=MODEL)
        self.assertIn("- Demo — Decisions: 2026-11-01 · Keep the freight column as an input · why: Removing it lost "
                      "4 points · instead of: dropping freight", lines)

    def test_stopped_first_only_among_relevant_hits(self):
        # Demo v0 (superseded) mentions the wheel features too, but less closely than Demo v2; with one line
        # shown, a weaker stopped note must not jump ahead of the best match
        self.assertEqual(self.keys(brainvec.tried(self.idx, "wheel size features", model=MODEL, limit=1)), ["Demo v2"])

    def test_closest_by_meaning_always_listed(self):
        write(self.v, f"{P}/topics/Demo — Fleet.md", "---\ntype: topic\nproject: demo\n---\n\n# Demo — Fleet\n\n"
              "## What we know\n- Car maintenance went to a cheaper garage last spring and it failed twice.\n")
        brainvec.update(self.reindex(), MODEL)
        idea = "price model automobile upkeep"  # keywords hit the versions; only meaning finds the fleet note
        self.assertNotIn("Demo — Fleet", [h["key"] for h in brainvec.search(self.idx, idea, limit=2, model=MODEL)])
        keys = self.keys(brainvec.tried(self.idx, idea, model=MODEL, limit=2))
        self.assertEqual(len(keys), 2)
        self.assertIn("Demo — Fleet", keys)

    def test_keyword_only_still_answers(self):
        brainvec.available.return_value = False
        keys = self.keys(brainvec.tried(self.idx, "freight input removed", model=MODEL))
        self.assertIn("Demo v1", keys)


class OllamaHost(unittest.TestCase):
    def test_host_forms(self):
        for host, url in ((None, "http://localhost:11434"), ("", "http://localhost:11434"),
                          ("localhost:11434", "http://localhost:11434"), ("0.0.0.0:11434", "http://localhost:11434"),
                          ("0.0.0.0", "http://localhost:11434"), ("gpu-box", "http://gpu-box:11434"),
                          ("http://gpu-box:8080/", "http://gpu-box:8080"), ("https://ollama.example", "https://ollama.example")):
            self.assertEqual(brainvec._ollama_url(host), url, host)


class McpTried(VecCase):
    @classmethod
    def setUpClass(cls):
        loader = importlib.machinery.SourceFileLoader("brain_mcp_test", os.path.join(BIN, "brain-mcp"))
        cls.mcp = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(cls.mcp)

    def setUp(self):
        super().setUp()
        brainvec.update(self.idx, MODEL)
        cfg = os.path.join(self.vec_dir, "config.json")
        with open(cfg, "w") as f:
            json.dump({"vault": self.v, "search_mode": "hybrid", "embed_model": MODEL}, f)
        p = mock.patch.object(self.mcp, "CFG_PATH", cfg)
        p.start()
        self.addCleanup(p.stop)

    def rpc(self, *msgs):
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO("".join(json.dumps(m) + "\n" for m in msgs))), \
                mock.patch.object(sys, "stdout", out):
            self.mcp.main()
        return [json.loads(l) for l in out.getvalue().splitlines()]

    def test_listed(self):
        (r,) = self.rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertIn("kb_tried", [t["name"] for t in r["result"]["tools"]])

    def test_kb_tried_call(self):
        (r,) = self.rpc({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                         "params": {"name": "kb_tried", "arguments": {"idea": "omit the shipping cost input",
                                                                      "project": "demo"}}})
        self.assertEqual(r["id"], 7)
        self.assertFalse(r["result"]["isError"])
        text = r["result"]["content"][0]["text"]
        self.assertTrue(text.startswith("Closest past work"))
        self.assertIn("- Demo v1 (rejected)", text)
        self.assertIn("Verdict: Rejected", text)
        self.assertTrue(any(c.kwargs.get("kind") == "query" or "query" in c.args for c in self.embed.call_args_list))

    def test_kb_tried_nothing_found(self):
        brainvec.available.return_value = False
        self.assertEqual(self.mcp.call("kb_tried", {"idea": "zzqx"}),
                         "Nothing like this in past versions, decisions or research.")

    def test_kb_search_uses_meaning(self):
        text = self.mcp.call("kb_search", {"query": "automobile upkeep"})
        self.assertIn("Car care", text)


if __name__ == "__main__":
    unittest.main()
