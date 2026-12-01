#!/usr/bin/env python3
"""Check that every content line of a legacy note survives in its migrated notes.

Usage: verify_migration.py <legacy.md> <new note or folder> [<more> ...]
Exits 0 when nothing is missing; otherwise lists the missing lines and exits 1.
Headings, the `Related:` line, frontmatter and blank lines are ignored, since a
migration restructures those on purpose. Bullet markers and whitespace are
normalised before comparing.
"""
import os
import re
import sys


def norm(line):
    line = line.strip()
    line = re.sub(r"^(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?", "", line)
    return re.sub(r"\s+", " ", line).strip()


def content_lines(text):
    out, in_fm, in_code = [], False, False
    for i, raw in enumerate(text.splitlines()):
        s = raw.strip()
        if i == 0 and s == "---":
            in_fm = True
            continue
        if in_fm:
            in_fm = s != "---"
            continue
        if s.startswith("```"):
            in_code = not in_code
            continue
        if not s or (not in_code and s.startswith("#")) or s.startswith("Related:"):
            continue
        out.append(s if in_code else norm(s))
    return [l for l in out if l]


def gather(paths):
    texts = []
    for p in paths:
        if os.path.isdir(p):
            for root, _, files in os.walk(p):
                for f in files:
                    if f.endswith(".md"):
                        texts.append(open(os.path.join(root, f), errors="ignore").read())
        else:
            texts.append(open(p, errors="ignore").read())
    lines = []
    for t in texts:
        for raw in t.splitlines():
            lines.append(norm(raw))
            lines.append(raw.strip())
    return "\n".join(lines)


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    legacy, targets = sys.argv[1], sys.argv[2:]
    want = content_lines(open(legacy, errors="ignore").read())
    have = gather(targets)
    missing = [l for l in want if l not in have]
    print(f"{len(want)} content lines checked, {len(missing)} missing")
    for l in missing:
        print("MISSING:", l)
    sys.exit(1 if missing else 0)


if __name__ == "__main__":
    main()
