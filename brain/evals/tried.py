#!/usr/bin/env python3
""""Already tried?" eval for `brain tried` / kb_tried: does a re-worded idea find the past work in the top 3?

Run: python3 ~/.claude/skills/brain/evals/tried.py [--mode keyword|hybrid|both] [--verbose]

The cases name real notes, so they live outside the repo, in ~/.brain/evals/tried.json: a JSON list of
[idea, [accepted note keys]]. Phrase each idea the way you would say it before re-trying it, in different words
from the note. A key ending in '*' is a prefix. Two scores per mode:
  ranked  brainvec.search restricted to brainvec.TRIED_TYPES (relevance order)
  shown   the order `brain tried` prints (stopped, rejected and decided first); "any" = in any printed line
Exits 1 if hybrid finds fewer ideas in the top 3 than keyword search does.
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from retrieval import brainkb, brainvec, load_cases, modes, ok, pct, setup  # noqa: E402

CASES_PATH = os.path.join(brainkb.STATE, "evals", "tried.json")
EXAMPLE = """[
  ["learn the discount per customer instead of a flat rate", ["My Project v7"]],
  ["swap the tree model for a neural net", ["My Project v4", "My Project — Decisions"]]
]"""


def ranked(idx, idea, mode, model):
    hits = brainvec.search(idx, idea, None, None, limit=24, model=model, mode=mode)  # what tried() searches
    return [h["key"] for h in hits if h["type"] in brainvec.TRIED_TYPES]


def shown(idx, idea, mode, model, keys):
    out = []
    for line in brainvec.tried(idx, idea, None, model, mode):
        k = next((k for k in keys if line.startswith(f"- {k} (") or line.startswith(f"- {k}:")), None)
        if k:
            out.append(k)
    return out


def run(idx, cases, mode, model, verbose):
    keys = sorted({e["key"] for e in idx["notes"].values()}, key=len, reverse=True)  # longest match first
    score = {"ranked": [0, 0], "shown": [0, 0], "any": 0}
    n = 0
    t0 = time.time()
    for idea, accept in cases:
        if not any(ok(k, accept) for k in keys):
            print(f"SKIP (expected note not in vault): {idea}")
            continue
        n += 1
        lines = shown(idx, idea, mode, model, keys)
        score["any"] += any(ok(k, accept) for k in lines)
        got = {"ranked": ranked(idx, idea, mode, model)[:3], "shown": lines[:3]}
        for view, res in got.items():
            score[view][0] += bool(res) and ok(res[0], accept)
            score[view][1] += any(ok(k, accept) for k in res)
        miss = not all(any(ok(k, accept) for k in res) for res in got.values())
        if verbose or miss:
            print(f"[{mode}] {'MISS' if miss else 'ok '} {idea!r}\n     ranked: {got['ranked']}\n"
                  f"     shown:  {got['shown']}\n     want:   {accept}")
    return score, n, (time.time() - t0) / max(n, 1)


def main():
    ap = argparse.ArgumentParser(description="brain 'already tried?' eval (top-1 / top-3)")
    ap.add_argument("--mode", choices=["keyword", "hybrid", "both"], default="both")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()
    cases = load_cases(CASES_PATH, EXAMPLE)
    idx, model, ready = setup()
    rows, top3 = [], {}
    for mode in modes(a.mode, ready, model):
        score, n, per_q = run(idx, cases, mode, model, a.verbose)
        top3[mode] = score["shown"][1]
        rows.append(f"Tried [{mode:7}]: ranked top-1 {pct(score['ranked'][0], n)} · top-3 {pct(score['ranked'][1], n)}"
                    f" | shown top-1 {pct(score['shown'][0], n)} · top-3 {pct(score['shown'][1], n)}"
                    f" · any {pct(score['any'], n)}"
                    f" · {per_q * 1000:.0f} ms/idea")
    print("\n" + "\n".join(rows))
    sys.exit(1 if "hybrid" in top3 and "keyword" in top3 and top3["hybrid"] < top3["keyword"] else 0)


if __name__ == "__main__":
    main()
