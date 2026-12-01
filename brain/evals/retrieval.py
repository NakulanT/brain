#!/usr/bin/env python3
"""Retrieval eval for brain's search: does the right note come back in the top 3?

Run: python3 ~/.claude/skills/brain/evals/retrieval.py [--mode keyword|hybrid|both] [--verbose]

The cases name real notes, so they live outside the repo, in ~/.brain/evals/retrieval.json: a JSON list of
[question, [accepted note keys]]. A key ending in '*' is a prefix, e.g. 'My Project — *' accepts any of that
project's topic notes. `keyword` is BM25 only (brainkb.search); `hybrid` is keywords + meaning (brainvec.search
with the config's embed_model). Exits 1 if any mode misses a top 3.
"""
import argparse
import fnmatch
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin"))
import brainkb  # noqa: E402
import brainvec  # noqa: E402

CASES_PATH = os.path.join(brainkb.STATE, "evals", "retrieval.json")
EXAMPLE = """[
  ["merge two videos without re-encoding", ["ffmpeg — Merge Videos"]],
  ["why did we drop the v2 model", ["My Project v2", "My Project — *"]]
]"""


def ok(key, accept):
    return any(fnmatch.fnmatch(key, a) for a in accept)


def load_cases(path, example):
    if not os.path.exists(path):
        print(f"No eval cases yet. Create {path} with a JSON list of [question, [accepted note keys]], e.g.\n"
              f"{example}\nCases name your own notes, so they stay out of the repo.")
        sys.exit(0)
    with open(path, encoding="utf-8") as f:
        return [(q, list(acc)) for q, acc in json.load(f)]


def setup():
    """(idx, embed model, whether meaning search is really on)."""
    with open(os.path.join(brainkb.STATE, "config.json")) as f:
        cfg = json.load(f)
    model = cfg.get("embed_model", brainvec.DEFAULT_MODEL)
    idx = brainkb.build_index(cfg["vault"])
    store = brainvec.load()
    ready = brainvec.available(model) and store.get("model") == model and bool(store.get("notes"))
    return idx, model, ready


def modes(arg, ready, model):
    out = ["keyword", "hybrid"] if arg == "both" else [arg]
    if "hybrid" in out and not ready:
        print(f"Note: meaning search is off ({model} not available or not embedded; run `brain index`), "
              "so hybrid equals keyword.")
    return out


def run(idx, cases, mode, model, verbose):
    keys = {e["key"] for e in idx["notes"].values()}
    hit1 = hit3 = n = 0
    t0 = time.time()
    for q, accept in cases:
        if not any(fnmatch.filter(keys, a) for a in accept):
            print(f"SKIP (expected note not in vault): {q}")
            continue
        n += 1
        hits = brainkb.search(idx, q, limit=3) if mode == "keyword" else \
            brainvec.search(idx, q, limit=3, model=model, mode="hybrid")
        res = [h["key"] for h in hits]
        r1, r3 = bool(res) and ok(res[0], accept), any(ok(k, accept) for k in res)
        hit1 += r1
        hit3 += r3
        if verbose or not r3:
            print(f"[{mode}] {'ok ' if r3 else 'MISS'} {q!r}\n     got: {res}\n     want: {accept}")
    return hit1, hit3, n, (time.time() - t0) / max(n, 1)


def pct(a, n):
    return f"{a}/{n} ({100 * a // max(n, 1)}%)"


def main():
    ap = argparse.ArgumentParser(description="brain retrieval eval (top-1 / top-3)")
    ap.add_argument("--mode", choices=["keyword", "hybrid", "both"], default="both")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()
    cases = load_cases(CASES_PATH, EXAMPLE)
    idx, model, ready = setup()
    passed = True
    rows = []
    for mode in modes(a.mode, ready, model):
        h1, h3, n, per_q = run(idx, cases, mode, model, a.verbose)
        rows.append(f"Retrieval [{mode:7}]: top-1 {pct(h1, n)} · top-3 {pct(h3, n)} · {per_q * 1000:.0f} ms/query")
        passed &= h3 == n
    print("\n" + "\n".join(rows))
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
