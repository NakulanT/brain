"""brainresearch: the research graph inside the Obsidian vault.

A research note is an ordinary note whose `type` is one of: line, assumption, fact, source, risk,
decision, question, experiment. A version note that has a `line:` is also an experiment: the
version note is the experiment's one home. Research notes live in `🗂️ Projects/<P>/research/`
(or `⚙️ System/Brain/Research/notes/` when there is no project). `⚙️ System/Brain/Research/` holds the hub, the dashboard,
the maps, the weekly reviews and the To review list.

Typed links are list properties, written once, on the note that depends on the other:
  line (part of) · based_on · against (contradicts / threatens) · evidence (where it came from)
  · tests · stopped_by
Text fields: summary, why_stopped (required for a stop), stop_if (experiments), decided; reviewed=YYYY-MM-DD
records that a decision or assumption was checked and still holds (brain compact stops flagging it).

Rules: research notes hold the claim, its status and its links; numbers stay in the version /
topic / decisions notes they came from. Nothing is ever deleted: a status changes and a dated
line is added to the note's ## History.

Commands (`brain research …`):
  new TYPE "TITLE" [--project SLUG] [--line L]... [--status S] [--summary T] [--why T]
                   [--stop-if T] [--set k=v]...
  set NOTE k=v ... [--why T] [--by NOTE] [--session ID8]
  suggest TYPE "TITLE" --project SLUG [--line L] [--why T] [--session ID8]
  suggest change NOTE STATUS [--why T] [--project SLUG] [--session ID8]
  list [--type T] [--status S] [--line L|none] [--project SLUG]
  impact NOTE [--what-if]
  map [--relayout]
  review [--week YYYY-Www] [--refresh]
  lint
When run by the auto-logger (BRAIN_AUTOLOG set) only `suggest`, `list`, `map` and a few safe
`set` changes are allowed; everything else must be suggested for the user to accept.
"""
import argparse
import datetime as dt
import hashlib
import json
import math
import os
import re
import sys
from collections import defaultdict

HOME = os.path.expanduser("~")
STATE = os.environ.get("BRAIN_HOME", os.path.join(HOME, ".brain"))
SEEN_PATH = os.path.join(STATE, "research-seen.json")
LAYOUT_PATH = os.path.join(STATE, "research-layout.json")  # where the map last placed each card
HUB_DIR = "⚙️ System/Brain/Research"
HUB_NOTE = f"{HUB_DIR}/🔬 Research.md"
TO_REVIEW = f"{HUB_DIR}/📥 To review.md"
TO_REVIEW_ARCHIVE = f"{HUB_DIR}/📥 To review — Archive.md"
REVIEWS = f"{HUB_DIR}/Reviews"
MAPS = f"{HUB_DIR}/Maps"
OVERVIEW = f"{HUB_DIR}/Map.canvas"
WHAT_IF = f"{MAPS}/What if.canvas"
LOOSE = f"{HUB_DIR}/notes"
SKIP_DIRS = {".git", ".obsidian", ".trash", "attachments", "Attachments", "Templates"}

TYPES = ("line", "assumption", "fact", "source", "risk", "decision", "question", "experiment")
LINK_PROPS = ("line", "based_on", "against", "evidence", "tests", "stopped_by")
TEXT_PROPS = ("summary", "why_stopped", "stop_if", "decided")
STATUSES = {
    "line": ["active", "paused", "dropped", "done"],
    "assumption": ["untested", "wrong"],          # "confirmed" turns it into a fact
    "fact": ["confirmed", "wrong"],
    "source": ["reliable", "unreliable"],
    "risk": ["open", "happened", "closed"],
    "decision": ["active", "reversed"],
    "question": ["open", "answered", "dropped"],
    "experiment": ["planned", "running", "done", "stopped"],
    "version": ["planned", "running", "done", "current", "superseded", "rejected", "abandoned"],
}
NEEDS_WHY = {"paused", "dropped", "wrong", "reversed", "stopped", "rejected", "abandoned", "unreliable"}
ROOTS = {"wrong", "reversed", "unreliable"}     # proven wrong: everything resting on it is at risk
EDGE_LABEL = {"line": "part of", "based_on": "based on", "against": "against", "evidence": "from",
              "tests": "tests", "stopped_by": "stopped by"}
BUCKET_COLOR = {"alive": "4", "waiting": "3", "paused": "2", "stopped": "1", "done": "5", "risk": "6", "none": None}
EMOJI = {"alive": "🟢", "waiting": "🟡", "paused": "🟠", "stopped": "🔴", "done": "🔵", "risk": "🟣", "none": "⚪"}
LAYER = {"line": 0, "idea": 1, "experiment": 1, "decision": 2, "risk": 2, "assumption": 3, "question": 3,
         "fact": 4, "source": 5, "evidence": 5}
LAYER_NAME = ["Lines", "Ideas and experiments", "Decisions and risks", "Assumptions and questions",
              "Facts", "Sources and evidence"]
AUTO_SET_OK = {("question", "answered"), ("experiment", "running"), ("experiment", "done")}
BAD_CHARS = re.compile(r'[\\/:*?"<>|#^\[\]]')
WIKILINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
FM_KEY = re.compile(r"^([A-Za-z_][\w-]*):\s*(.*)$")
HIST_LINE = re.compile(r"^- (\d{4}-\d{2}-\d{2}) · (.*)$")


class ResearchError(Exception):
    pass


def today():
    return dt.date.today().isoformat()


# ------------------------------------------------------------------ frontmatter
def split_fm(text):
    """(frontmatter lines, body) or (None, text) when the note has no frontmatter."""
    if not text.startswith("---\n"):
        return None, text
    end = text.find("\n---", 3)
    if end < 0:
        return None, text
    nl = text.find("\n", end + 4)
    return text[4:end].split("\n") if end > 3 else [], ("" if nl < 0 else text[nl + 1:])


def parse_scalar(v):
    v = v.strip()
    if not v:
        return ""
    if v[0] == '"':
        try:
            return json.loads(v)
        except ValueError:
            return v.strip('"')
    if v[0] == "'":
        return v[1:-1].replace("''", "'") if len(v) > 1 and v.endswith("'") else v.strip("'")
    return re.sub(r"\s+#.*$", "", v)


def split_inline(v):
    inner, items, cur, q = v.strip()[1:-1], [], "", None
    for ch in inner:
        if q:
            cur += ch
            if ch == q:
                q = None
        elif ch in "\"'":
            q = ch
            cur += ch
        elif ch == ",":
            items.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip():
        items.append(cur)
    return [parse_scalar(x) for x in items if x.strip()]


def parse_fm(lines):
    """Ordered {key: str | list} plus {key: [first line, end line)} spans."""
    data, spans, key = {}, {}, None
    for i, line in enumerate(lines):
        m = FM_KEY.match(line)
        if m and not line[:1].isspace():
            key, val = m.group(1), m.group(2).strip()
            spans[key] = [i, i + 1]
            if val.startswith("[") and val.endswith("]"):
                data[key] = split_inline(val)
            elif val == "":
                data[key] = []
            else:
                data[key] = parse_scalar(val)
            continue
        if key and re.match(r"^\s*-(\s|$)", line) and isinstance(data.get(key), list):
            data[key].append(parse_scalar(re.sub(r"^\s*-\s*", "", line)))
            spans[key][1] = i + 1
        elif key and line[:1].isspace() and line.strip():
            spans[key][1] = i + 1
    return data, spans


def sval(v):
    if isinstance(v, list):
        return ", ".join(str(x) for x in v if str(x).strip())
    return "" if v is None else str(v).strip()


def as_list(v):
    if v is None or v == "":
        return []
    return [x for x in v if str(x).strip()] if isinstance(v, list) else [v]


def link_names(v):
    out = []
    for item in as_list(v):
        found = [m.group(1).strip().split("/")[-1] for m in WIKILINK.finditer(str(item))]
        if not found and str(item).strip() and "[[" not in str(item):
            found = [str(item).strip()]
        for f in found:
            f = f[:-3] if f.endswith(".md") else f
            if f and f not in out:
                out.append(f)
    return out


def yaml_scalar(v):
    v = str(v)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v) or (
            re.fullmatch(r"[A-Za-z][\w-]*", v) and v.lower() not in {"yes", "no", "true", "false", "null", "on", "off", "y", "n"}):
        return v
    return json.dumps(v, ensure_ascii=False)


def render_key(key, value):
    if isinstance(value, list):
        if not value:
            return [f"{key}: []"]
        return [f"{key}:"] + [f"  - {json.dumps(str(x), ensure_ascii=False)}" for x in value]
    return [f"{key}: {yaml_scalar(value)}" if value != "" else f'{key}: ""']


def fm_set(text, updates):
    """Set frontmatter keys in place, keeping every other line as it was."""
    lines, body = split_fm(text)
    if lines is None:
        lines, body = [], text
    _, spans = parse_fm(lines)
    tail = []
    for key, value in updates.items():
        if key in spans:
            s, e = spans[key]
            new = render_key(key, value)
            lines[s:e] = new
            delta = len(new) - (e - s)
            for k, sp in spans.items():
                if sp[0] > s:
                    sp[0] += delta
                    sp[1] += delta
            spans[key] = [s, s + len(new)]
        else:
            tail += render_key(key, value)
    if tail:
        cut = next((spans[k][0] for k in ("tags", "aliases") if k in spans), len(lines))
        lines[cut:cut] = tail
    return "---\n" + "\n".join(lines) + "\n---\n" + body


def add_to_section(text, heading, line):
    """Append a line at the end of `## heading` (created before ## Related if missing)."""
    rows = text.split("\n")
    start = next((i for i, r in enumerate(rows) if r.strip() == f"## {heading}"), None)
    if start is None:
        rel = next((i for i, r in enumerate(rows) if r.strip() == "## Related"), None)
        block = [f"## {heading}", line, ""]
        if rel is None:
            while rows and rows[-1] == "":
                rows.pop()
            rows += ["", *block]
        else:
            rows[rel:rel] = block
        return "\n".join(rows).rstrip("\n") + "\n"
    end = next((i for i in range(start + 1, len(rows)) if rows[i].startswith("## ")), len(rows))
    ins = end
    while ins > start + 1 and rows[ins - 1].strip() == "":
        ins -= 1
    rows.insert(ins, line)
    return "\n".join(rows).rstrip("\n") + "\n"


def parse_history(body):
    out, on = [], False
    for r in body.split("\n"):
        if r.startswith("## "):
            on = r.strip() == "## History"
            continue
        m = HIST_LINE.match(r.strip()) if on else None
        if m:
            out.append((m.group(1), m.group(2)))
    return out


# ------------------------------------------------------------------ vault scan
def read(vault, rel):
    with open(os.path.join(vault, rel), errors="ignore") as f:
        return f.read()


def write_atomic(vault, rel, text):
    path = os.path.join(vault, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmpdir = os.path.join(STATE, "tmp")
    os.makedirs(tmpdir, exist_ok=True)
    tmp = os.path.join(tmpdir, hashlib.sha1(rel.encode()).hexdigest()[:16] + ".part")
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def write_if_changed(vault, rel, text):
    path = os.path.join(vault, rel)
    if os.path.exists(path):
        with open(path, errors="ignore") as f:
            if f.read() == text:
                return False
    write_atomic(vault, rel, text)
    return True


def scan(vault):
    """Research notes by name, every note name (lower-case) -> path, project hubs by slug."""
    notes, names, hubs = {}, {}, {}
    for root, dirs, files in os.walk(vault):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith(("🔒", ".")))
        for fname in sorted(files):
            if not fname.endswith(".md"):
                continue
            rel = os.path.relpath(os.path.join(root, fname), vault)
            name = fname[:-3]
            names.setdefault(name.lower(), rel)
            try:
                text = read(vault, rel)
            except OSError:
                continue
            lines, body = split_fm(text)
            if lines is None:
                continue
            fm, _ = parse_fm(lines)
            for a in as_list(fm.get("aliases")):
                names.setdefault(str(a).lower(), rel)
            t = sval(fm.get("type"))
            if t == "project" and sval(fm.get("project")):
                hubs[sval(fm.get("project"))] = {"name": name, "rel": rel, "short": sval(fm.get("short")) or name,
                                                 "tags": [x for x in as_list(fm.get("tags")) if x != "project"]}
            n = make_note(name, rel, fm, body)
            if t not in TYPES and not (t == "version" and n["links"]["line"]):
                continue
            notes[name] = n
    for n in notes.values():
        n["is_idea"] = n["kind"] == "line" and any(p in notes and notes[p]["kind"] == "line" for p in n["links"]["line"])
    return notes, names, hubs


def make_note(name, rel, fm, body):
    t = sval(fm.get("type"))
    return {
        "name": name, "path": rel, "type": t, "kind": "experiment" if t == "version" else t,
        "status": sval(fm.get("status")), "project": sval(fm.get("project")),
        "summary": sval(fm.get("summary")), "why": sval(fm.get("why_stopped")),
        "stop_if": sval(fm.get("stop_if")), "decided": sval(fm.get("decided")),
        "created": sval(fm.get("created")) or sval(fm.get("date")),
        "links": {p: link_names(fm.get(p)) for p in LINK_PROPS},
        "history": parse_history(body) if t in TYPES else [],
    }


def load_note(vault, rel):
    lines, body = split_fm(read(vault, rel))
    fm, _ = parse_fm(lines or [])
    return make_note(os.path.splitext(os.path.basename(rel))[0], rel, fm, body)


def resolve(notes, key):
    k = key.strip()
    k = k[2:-2] if k.startswith("[[") and k.endswith("]]") else k
    k = k[:-3] if k.endswith(".md") else k
    k = k.split("/")[-1]
    if k in notes:
        return notes[k]
    low = {n.lower(): n for n in notes}
    if k.lower() in low:
        return notes[low[k.lower()]]
    norm = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())
    hits = [n for n in notes if norm(n) == norm(k)] or [n for n in notes if norm(k) and norm(k) in norm(n)]
    if len(hits) == 1:
        return notes[hits[0]]
    if hits:
        raise ResearchError(f"'{key}' matches several notes: " + "; ".join(sorted(hits)[:8]))
    return None


def kind_label(n):
    return "idea" if n.get("is_idea") else n["kind"]


def bucket(n, risk=None):
    s, k = n["status"], n["kind"]
    if risk and n["name"] in risk:
        return "risk"
    if s in ("active", "running"):
        return "done" if k == "decision" else "alive"
    if s in ("planned", "untested", "open"):
        return "waiting"
    if s == "paused":
        return "paused"
    if s in NEEDS_WHY or s == "happened":
        return "stopped"
    if s in ("done", "confirmed", "answered", "closed", "current", "superseded"):
        return "done"
    return "none"


# ------------------------------------------------------------------ graph
def root_line(notes, name):
    seen = set()
    while name in notes and name not in seen:
        seen.add(name)
        parents = [p for p in notes[name]["links"]["line"] if p in notes and notes[p]["kind"] == "line"]
        if not parents:
            return name if notes[name]["kind"] == "line" else None
        name = parents[0]
    return None


def line_of(notes, n):
    for l in n["links"]["line"]:
        r = root_line(notes, l)
        if r:
            return r
    return root_line(notes, n["name"]) if n["kind"] == "line" else None


def top_lines(notes):
    return sorted(n for n, v in notes.items() if v["kind"] == "line" and not v.get("is_idea"))


def members(notes, top):
    return {n for n, v in notes.items() if line_of(notes, v) == top}


def deps(n):
    return n["links"]["based_on"] + n["links"]["evidence"]


def reverse_deps(notes):
    rev = defaultdict(list)
    for n in notes.values():
        for d in deps(n):
            if n["name"] not in rev[d]:
                rev[d].append(n["name"])
    return rev


def downstream(notes, start):
    rev, out, seen, queue = reverse_deps(notes), [], {start}, [(start, 0)]
    while queue:
        cur, depth = queue.pop(0)
        for m in sorted(rev.get(cur, [])):
            if m not in seen:
                seen.add(m)
                out.append((m, depth + 1, cur))
                queue.append((m, depth + 1))
    return out


def at_risk(notes, extra_roots=()):
    risk = defaultdict(set)
    roots = [n for n, v in notes.items() if v["status"] in ROOTS] + list(extra_roots)
    for r in roots:
        for m, _, _ in downstream(notes, r):
            if m in notes and notes[m]["status"] not in NEEDS_WHY and m not in roots:
                risk[m].add(r)
    return risk


# ------------------------------------------------------------------ seen state (history + deletions)
def load_seen():
    try:
        with open(SEEN_PATH) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_seen(seen):
    os.makedirs(STATE, exist_ok=True)
    tmp = SEEN_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(seen, f, ensure_ascii=False, indent=1)
    os.replace(tmp, SEEN_PATH)


def sync(vault, notes):
    """Record status changes made by hand (in Obsidian) in the note's History, and notice
    research notes that disappeared. Returns the missing ones."""
    seen, by_path = load_seen(), {}
    for n in notes.values():
        by_path[n["path"]] = n
    for rel, n in by_path.items():
        prev = seen.get(rel) or next((v for v in seen.values() if v.get("name") == n["name"]), None)
        if prev and prev.get("status") != n["status"] and n["type"] in TYPES:
            change = f"status {prev.get('status') or '—'} → {n['status'] or '—'}"
            if not any(d == today() and change in t for d, t in n["history"]):
                line = f"- {today()} · {change}" + (f": {n['why']}" if n["status"] in NEEDS_WHY and n["why"] else "") \
                       + " (changed in Obsidian)"
                try:
                    write_atomic(vault, rel, add_to_section(read(vault, rel), "History", line))
                except OSError:
                    pass
        seen[rel] = {"name": n["name"], "type": n["type"], "status": n["status"], "seen": today()}
    for rel in [r for r in seen if r not in by_path]:
        v = seen[rel]
        moved = next((n for n in notes.values() if n["name"] == v.get("name")), None)
        if moved:
            del seen[rel]
        elif not os.path.exists(os.path.join(vault, rel)) or v.get("missing_since"):
            v.setdefault("missing_since", today())
        else:
            del seen[rel]  # still there, just no longer a research note (type changed by hand)
    save_seen(seen)
    missing = []
    for rel, v in seen.items():
        if v.get("missing_since"):
            if os.path.exists(os.path.join(vault, rel)):
                v.pop("missing_since", None)
                continue
            trash = os.path.join(vault, ".trash", os.path.basename(rel))
            missing.append({"name": v["name"], "path": rel, "since": v["missing_since"],
                            "in_trash": os.path.exists(trash)})
    save_seen(seen)
    return missing


def seen_update(rel, name, t, status):
    seen = load_seen()
    seen[rel] = {"name": name, "type": t, "status": status, "seen": today()}
    save_seen(seen)


# ------------------------------------------------------------------ note bodies
RELIES_BASE = """```base
filters:
  and:
    - file.ext == "md"
views:
  - type: table
    name: Relies on this
    filters:
      or:
        - list(based_on).contains(this)
        - list(evidence).contains(this)
    order:
      - file.name
      - note.type
      - note.status
  - type: table
    name: Everything linking here
    filters:
      and:
        - file.links.contains(this)
    order:
      - file.name
      - note.type
      - note.status
```"""

LINE_BASE = """```base
filters:
  and:
    - file.ext == "md"
    - list(line).contains(this)
views:
  - type: table
    name: In this line
    groupBy:
      property: note.type
      direction: ASC
    order:
      - file.name
      - note.status
      - note.why_stopped
      - note.stop_if
```"""

SECTIONS = {
    "line": [("Goal", "- "), ("In this line", LINE_BASE)],
    "assumption": [("Why we believe it", "- "), ("How it gets tested", "- "), ("Relies on this", RELIES_BASE)],
    "fact": [("Evidence", "- The numbers live in the notes linked under `evidence`."), ("Relies on this", RELIES_BASE)],
    "source": [("What it is", "- "), ("Relies on this", RELIES_BASE)],
    "risk": [("What could happen", "- "), ("Early warning", "- ")],
    "decision": [("Why", "- The reason and the alternatives live in the Decisions log linked under `evidence`."),
                 ("Relies on this", RELIES_BASE)],
    "question": [("Why it matters", "- "), ("Answer", "- Not answered yet.")],
    "experiment": [("Question", "- "), ("Result", "- ")],
}


def build_note(t, title, status, project, hub, lines, summary, sets, why, stop_if, intro=None, sections=None):
    fm = {"type": t, "status": status, "project": project or "", "line": [f"[[{l}]]" for l in lines],
          "summary": summary or ""}
    for p in LINK_PROPS[1:]:
        fm[p] = [f"[[{x}]]" for x in sets.get(p, [])]
    fm["why_stopped"] = why or ""
    if t == "experiment" or stop_if:
        fm["stop_if"] = stop_if or ""
    if sets.get("decided") or t == "decision":
        fm["decided"] = sets.get("decided", "") or ""
    fm["created"] = today()
    fm["updated"] = today()
    fm["tags"] = ["research"] + (hub["tags"] if hub else [])
    fm["aliases"] = []
    out = ["---"]
    for k, v in fm.items():
        if k == "tags":
            out.append("tags: [" + ", ".join(v) + "]")
        else:
            out += render_key(k, v)
    out += ["---", "", f"# {title}", ""]
    if intro or summary:
        out += [intro or summary, ""]
    for head, content in (sections if sections is not None else SECTIONS[t]):
        out += [f"## {head}", content, ""]
    created = f"- {today()} · created ({status})"
    if why and status in NEEDS_WHY:
        created += f": {why}"
    out += ["## History", created, "", "## Related"]
    rel = []
    if hub:
        rel.append(f"[[{hub['name']}]]")
    rel += [f"[[{l}]]" for l in lines]
    rel.append("[[🔬 Research]]")
    out += ["- " + " · ".join(rel), ""]
    import braincompact  # new notes start slim: no empty fields, placeholder sections or table blocks
    return braincompact.slim_research("\n".join(out))


def clean_title(t):
    t = BAD_CHARS.sub(" ", t).replace("%%", "%")
    return re.sub(r"\s+", " ", t).strip().rstrip(". ")


def parse_sets(pairs):
    out = {}
    for p in pairs or []:
        if "=" not in p:
            raise ResearchError(f"expected key=value, got '{p}'")
        k, v = p.split("=", 1)
        k = k.strip().replace("-", "_")
        if k in LINK_PROPS:
            out.setdefault(k, [])
            out[k] += [clean_link(x) for x in v.split(";") if x.strip()]
        elif k in TEXT_PROPS or k in ("status", "type"):
            out[k] = v.strip()
        elif k == "reviewed":  # "checked, still holds": `brain compact` stops flagging it as out of date
            v = today() if v.strip() == "today" else v.strip()
            try:
                dt.date.fromisoformat(v)
            except ValueError:
                raise ResearchError("reviewed needs a date: reviewed=YYYY-MM-DD") from None
            out[k] = v
        else:
            raise ResearchError(f"unknown field '{k}' (links: {', '.join(LINK_PROPS)}; "
                                f"text: {', '.join(TEXT_PROPS)}; status; reviewed=YYYY-MM-DD)")
    return out


def clean_link(x):
    x = x.strip()
    if x.startswith("[[") and x.endswith("]]"):
        x = x[2:-2]
    return x.split("|")[0].strip()


# ------------------------------------------------------------------ commands: write
def auto_mode():
    return bool(os.environ.get("BRAIN_AUTOLOG"))


def cmd_new(vault, a):
    if auto_mode():
        raise ResearchError("auto-logging can't create research notes; use `brain research suggest` instead")
    t = a.type.lower()
    if t not in TYPES:
        raise ResearchError(f"type must be one of: {', '.join(TYPES)}")
    title = clean_title(a.title)
    if not title:
        raise ResearchError("empty title")
    notes, names, hubs = scan(vault)
    if title.lower() in names:
        raise ResearchError(f"a note named '{title}' already exists: {names[title.lower()]}")
    hub = None
    if a.project:
        if a.project not in hubs:
            raise ResearchError(f"no project hub with slug '{a.project}' (known: {', '.join(sorted(hubs))})")
        hub = hubs[a.project]
    folder = (os.path.dirname(hub["rel"]) + "/research") if hub else LOOSE
    sets = parse_sets(a.set)
    status = (a.status or sets.pop("status", "") or STATUSES[t][0]).lower()
    if status not in STATUSES[t]:
        raise ResearchError(f"status for a {t} must be one of: {', '.join(STATUSES[t])}")
    why = a.why or sets.get("why_stopped", "")
    stop_if = a.stop_if or sets.get("stop_if", "")
    if status in NEEDS_WHY and not why:
        raise ResearchError(f"'{status}' needs a reason: add --why \"…\"")
    if t == "experiment" and status == "running" and not stop_if:
        raise ResearchError("an experiment needs a stop rule before it runs: add --stop-if \"…\"")
    lines = [clean_link(l) for l in (a.line or [])] + sets.pop("line", [])
    warn = [f"'{x}' doesn't exist yet" for p in LINK_PROPS for x in (lines if p == "line" else sets.get(p, []))
            if x.lower() not in names]
    sets.setdefault("decided", "")
    text = build_note(t, title, status, a.project, hub, lines, a.summary or sets.get("summary", ""), sets, why, stop_if)
    rel = f"{folder}/{title}.md"
    write_atomic(vault, rel, text)
    seen_update(rel, title, t, status)
    print(rel)
    for w in warn:
        print(f"  note: link target {w}")
    if t == "experiment" and not stop_if:
        print("  reminder: set a stop rule before it runs (stop_if)")
    return rel


def cmd_set(vault, a):
    notes, names, _ = scan(vault)
    n = resolve(notes, a.note)
    if not n:  # a version note becomes an experiment once it gets a line
        key = clean_link(a.note).removesuffix(".md").lower()
        if key in names:
            cand = load_note(vault, names[key])
            if cand["type"] == "version":
                n = cand
    if not n:
        raise ResearchError(f"no research note or version note matches '{a.note}'")
    sets = parse_sets(a.pairs)
    why = a.why or sets.pop("why_stopped", None)
    t, old = n["type"], n["status"]
    updates, hist = {}, []
    new_status = sets.pop("status", None)
    new_type = sets.pop("type", None)
    if new_type:
        raise ResearchError("change the type by changing status (an assumption that is confirmed becomes a fact)")
    if auto_mode():
        allowed = new_status and (n["kind"], new_status) in AUTO_SET_OK and not sets and not a.by
        if not allowed:
            raise ResearchError("auto-logging may only mark a question answered or an experiment running/done; "
                                "suggest anything else with `brain research suggest change`")
    if new_status and new_status.lower() == old:
        new_status = None  # already there: nothing to record
        if why and why == n["why"]:
            why = None
    if new_status:
        new_status = new_status.lower()
        if t == "assumption" and new_status == "confirmed":
            updates["type"], updates["status"] = "fact", "confirmed"
            hist.append("assumption confirmed: now a fact" + (f": {why}" if why else ""))
        elif t == "fact" and new_status == "untested":
            raise ResearchError("a fact can't go back to untested; mark it wrong with a reason instead")
        else:
            if new_status not in STATUSES[t]:
                raise ResearchError(f"status for a {t} must be one of: {', '.join(STATUSES[t])}"
                                    + (" (or 'confirmed', which makes it a fact)" if t == "assumption" else ""))
            if new_status in NEEDS_WHY and not (why or n["why"]):
                raise ResearchError(f"'{new_status}' needs a reason: add --why \"…\"")
            if t == "experiment" and new_status == "running" and not (sets.get("stop_if") or n["stop_if"]):
                raise ResearchError("set a stop rule first: stop_if=\"…\"")
            updates["status"] = new_status
            hist.append(f"status {old or '—'} → {new_status}" + (f": {why}" if why else ""))
    target = updates.get("status", old)
    if why and target in NEEDS_WHY:
        updates["why_stopped"] = why
    elif target not in NEEDS_WHY and n["why"] and "status" in updates:
        updates["why_stopped"] = ""  # no longer stopped; the old reason stays in History
    if a.by:
        sets.setdefault("stopped_by", []).append(clean_link(a.by))
    text = read(vault, n["path"])
    lines, _ = split_fm(text)
    fm, _ = parse_fm(lines or [])
    for k, v in sets.items():
        if k in LINK_PROPS:
            cur = [f"[[{x}]]" for x in link_names(fm.get(k))]
            add = [f"[[{x}]]" for x in v if f"[[{x}]]" not in cur]
            if add:
                updates[k] = cur + add
                hist.append(f"{EDGE_LABEL[k]} " + ", ".join(add))
            for x in v:
                if x.lower() not in names:
                    print(f"  note: link target '{x}' doesn't exist yet")
        else:
            updates[k] = v
            if k == "stop_if":
                hist.append("stop rule set: " + v)
            elif k == "reviewed":
                hist.append(f"reviewed {v}: still {target}")
    if not updates:
        print("Nothing to change.")
        return
    if a.session and any(a.session in h and (not hist or hist[0].split(":")[0] in h) for _, h in n["history"]):
        print("Already recorded for this session; nothing changed.")
        return
    if "updated" in fm or t in TYPES:
        updates["updated"] = today()
    text = fm_set(text, updates)
    if t in TYPES and hist:
        suffix = f" (session {a.session})" if a.session else ""
        text = add_to_section(text, "History", f"- {today()} · " + "; ".join(hist) + suffix)
    write_atomic(vault, n["path"], text)
    seen_update(n["path"], n["name"], updates.get("type", t), updates.get("status", old))
    print(f"{n['path']}: " + ("; ".join(hist) if hist else "updated"))
    if updates.get("status") in ROOTS:
        notes2, _, _ = scan(vault)
        chain = downstream(notes2, n["name"])
        if chain:
            print(f"  {len(chain)} item(s) rely on it — see `brain research impact \"{n['name']}\"`")


def norm_key(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def to_review_text(vault):
    p = os.path.join(vault, TO_REVIEW)
    if os.path.exists(p):
        return read(vault, TO_REVIEW)
    return ("---\ntype: research-inbox\nsummary: \"Research items suggested by auto-logging, waiting for a yes or no.\"\n"
            f"created: {today()}\ntags: [research]\naliases: []\n---\n\n# 📥 To review\n\n"
            "Suggestions from auto-logging. Accept them with `/research triage` in Claude Code, or create the note "
            "yourself and tick the line. Ticked lines stay; nothing is deleted. Open lines are ticked as expired "
            "after 14 days, and ticked lines move to `📥 To review — Archive` after 30 days.\n\n"
            "## Suggestions\n\n## Related\n- [[🔬 Research]]\n")


SUGG = re.compile(r"^- \[( |x)\] (\d{4}-\d{2}-\d{2}) · (\w+) · (.+?)(?: — (.*))?$")


def tidy_to_review(vault, text):
    """Expire open lines older than 14 days; move ticked lines older than 30 days to the archive."""
    rows, keep, moved = text.split("\n"), [], []
    now = dt.date.today()
    for r in rows:
        m = SUGG.match(r)
        if m:
            age = (now - dt.date.fromisoformat(m.group(2))).days
            if m.group(1) == " " and age > 14:
                r = r.replace("- [ ]", "- [x]", 1) + f" (expired {today()})"
            if r.startswith("- [x]") and age > 30:
                moved.append(r)
                continue
        keep.append(r)
    if moved:
        arch = os.path.join(vault, TO_REVIEW_ARCHIVE)
        atext = read(vault, TO_REVIEW_ARCHIVE) if os.path.exists(arch) else (
            "---\ntype: research-inbox\nsummary: \"Handled research suggestions, kept word for word.\"\n"
            f"created: {today()}\ntags: [research]\naliases: []\n---\n\n# 📥 To review — Archive\n\n"
            "## Suggestions\n\n## Related\n- [[📥 To review]]\n")
        for r in moved:
            atext = add_to_section(atext, "Suggestions", r)
        write_atomic(vault, TO_REVIEW_ARCHIVE, atext)
    return "\n".join(keep)


def cmd_suggest(vault, a):
    notes, names, hubs = scan(vault)
    text = tidy_to_review(vault, to_review_text(vault))
    existing = [SUGG.match(r) for r in text.split("\n")]
    existing = [m for m in existing if m]
    if a.type == "change":
        n = resolve(notes, a.title)
        if not n:
            raise ResearchError(f"no research note matches '{a.title}'")
        status = (a.status or "").lower()
        if not status:
            raise ResearchError("say which status: brain research suggest change NOTE STATUS")
        title = f"[[{n['name']}]] → {status}"
        key = norm_key("change" + n["name"] + status)
        project = n["project"]
    else:
        t = a.type.lower()
        if t not in TYPES:
            raise ResearchError(f"type must be one of: {', '.join(TYPES)} (or 'change')")
        title = clean_title(a.title)
        key = norm_key(t + title)
        project = a.project or ""
        if norm_key(title) in {norm_key(n) for n in notes}:
            print("Already a research note; not suggested.")
            return
    for m in existing:
        if norm_key(m.group(3) + re.sub(r"\[\[|\]\]", "", m.group(4))) == key:
            print("Already suggested; not added again.")
            return
    if project and a.type != "change":  # status changes are never capped
        tag = f"project {project}"
        if sum(1 for m in existing if m.group(2) == today() and tag in (m.group(5) or "")) >= 3:
            print(f"Daily cap reached (3 suggestions for {project} today); not added.")
            return
    meta = [f"project {project}" if project else "no project"]
    if a.line:
        meta.append(f"line [[{clean_link(a.line)}]]")
    if a.session:
        meta.append(f"session {a.session}")
    why = (a.why or "").replace("\n", " ").strip()
    line = f"- [ ] {today()} · {'change' if a.type == 'change' else a.type.lower()} · {title} — " \
           + (why + " " if why else "") + "(" + "; ".join(meta) + ")"
    text = add_to_section(text, "Suggestions", line)
    write_atomic(vault, TO_REVIEW, text)
    print("Suggested: " + line[6:])


# ------------------------------------------------------------------ commands: read
def cmd_list(vault, a):
    notes, _, _ = scan(vault)
    rows = []
    for n in sorted(notes.values(), key=lambda v: (v["project"], line_of(notes, v) or "~", v["kind"], v["name"])):
        if a.type and kind_label(n) != a.type and n["kind"] != a.type:
            continue
        if a.status and n["status"] != a.status:
            continue
        if a.project and n["project"] != a.project:
            continue
        ln = line_of(notes, n)
        if a.line and not ((a.line == "none" and not ln) or (ln and a.line.lower() in ln.lower())):
            continue
        rows.append(f"{EMOJI[bucket(n)]} [{kind_label(n)}] {n['name']} · {n['status'] or '—'}"
                    + (f" · line: {ln}" if ln and ln != n["name"] else "") + (f" · {n['project']}" if n["project"] else ""))
    print("\n".join(rows) if rows else "No research notes match.")


def cmd_impact(vault, a):
    notes, _, _ = scan(vault)
    n = resolve(notes, a.note)
    if not n:
        raise ResearchError(f"no research note matches '{a.note}'")
    chain = downstream(notes, n["name"])
    word = "were wrong" if a.what_if else ("is wrong" if n["status"] in ROOTS else "turns out wrong")
    print(f"If \"{n['name']}\" {word}:")
    if not chain:
        print("  nothing relies on it.")
    for m, depth, via in chain:
        v = notes.get(m)
        desc = f"{kind_label(v)} · {v['status']}" if v else "note"
        print("  " + "   " * (depth - 1) + f"🟣 {m}  ({desc})  ← rests on \"{via}\"")
    if chain:
        print(f"{len(chain)} item(s) rely on it, directly or further down the chain.")
    if a.what_if:
        top = line_of(notes, n)
        if top:
            risk = at_risk(notes, extra_roots=[n["name"]])
            canvas = line_canvas(vault, notes, top, risk, keep=False, what_if=n["name"])
            write_if_changed(vault, WHAT_IF, canvas)
            print(f"What-if map: {WHAT_IF} (nothing was changed in your notes)")
        else:
            print("(what-if: nothing was changed)")


# ------------------------------------------------------------------ maps
W, GAP_X, GAP_Y = 300, 70, 170


def text_height(text, width=W):
    per = max(10, int((width - 30) / 7.6))
    rows = 0
    for line in text.split("\n"):
        plain = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", line).replace("**", "")
        rows += max(1, math.ceil(len(plain) / per))
    return rows * 25 + 34


def clip(s, n):
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[: n - 1].rsplit(" ", 1)[0] + "…"


def card_text(n, risk, what_if=None):
    b = "stopped" if what_if == n["name"] else bucket(n, risk)
    status = "wrong (what-if)" if what_if == n["name"] else (n["status"] or "—")
    out = [f"**[[{n['name']}]]**", f"{EMOJI[b]} {kind_label(n)} · {status}"]
    if n["name"] in risk:
        out.append("🟣 at risk: rests on " + ", ".join(f"[[{r}]]" for r in sorted(risk[n["name"]])))
    if n["status"] in NEEDS_WHY:
        out.append("why: " + (clip(n["why"], 150) or "⚠ no reason given"))
    if n["kind"] == "experiment":
        out.append("stop if: " + (clip(n["stop_if"], 150) or "⚠ not set"))
    elif n["summary"]:
        out.append(clip(n["summary"], 130))
    return "\n".join(out)


def node_id(name):
    return "n" + hashlib.sha1(name.encode()).hexdigest()[:14]


def old_positions(vault, rel):
    try:
        data = json.loads(read(vault, rel))
    except (OSError, ValueError):
        return {}
    pos = {}
    for nd in data.get("nodes", []):
        m = WIKILINK.search(nd.get("text", "") or "")
        if m and nd.get("type") == "text":
            pos[m.group(1).strip()] = (nd.get("x", 0), nd.get("y", 0))
    return pos


def place(name, computed, old, last):
    """Keep a card where the user dragged it; otherwise use the fresh layout."""
    if name in old and name in last and tuple(old[name]) != tuple(last[name]):
        return old[name]
    return computed


def load_layout():
    try:
        with open(LAYOUT_PATH) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_layout(layout):
    os.makedirs(STATE, exist_ok=True)
    with open(LAYOUT_PATH + ".tmp", "w") as f:
        json.dump(layout, f, ensure_ascii=False)
    os.replace(LAYOUT_PATH + ".tmp", LAYOUT_PATH)


def sides(a, b):
    ax, ay, aw, ah = a["x"], a["y"], a["width"], a["height"]
    bx, by, bw, bh = b["x"], b["y"], b["width"], b["height"]
    if ay >= by + bh:
        return "top", "bottom"
    if ay + ah <= by:
        return "bottom", "top"
    return ("right", "left") if ax < bx else ("left", "right")


def line_canvas(vault, notes, top, risk, keep=True, what_if=None, rel=None, layout=None):
    mem = members(notes, top)
    # pull in research notes linked to or from the line's members, and evidence notes they cite
    for n in list(notes.values()):
        if n["name"] in mem:
            continue
        if any(t in mem for p in LINK_PROPS[1:] for t in n["links"][p]):
            mem.add(n["name"])
    evidence = set()
    for m in list(mem):
        for p in LINK_PROPS[1:]:
            for t in notes[m]["links"][p]:
                if t in notes:
                    mem.add(t)
                else:
                    evidence.add(t)

    def layer(name):
        if name in evidence and name not in notes:
            return 5
        n = notes[name]
        if n["kind"] == "line":
            return 0 if name == top else 1
        return LAYER.get(n["kind"], 4)

    allnames = sorted(mem | evidence)
    layers = defaultdict(list)
    order_key = {"alive": 0, "waiting": 1, "paused": 2, "risk": 1, "stopped": 3, "done": 4, "none": 5}
    for name in allnames:
        layers[layer(name)].append(name)
    for L in layers:
        layers[L].sort(key=lambda x: (order_key[bucket(notes[x], risk)] if x in notes else 6, x))
    nbrs = defaultdict(set)
    for m in mem:
        for p in LINK_PROPS:
            for t in notes[m]["links"][p]:
                if t in mem or t in evidence:
                    nbrs[m].add(t)
                    nbrs[t].add(m)

    def xs(L):
        row = layers[L]
        return {x: (i - (len(row) - 1) / 2) * (W + GAP_X) for i, x in enumerate(row)}

    for _ in range(4):
        for rng, cmp in ((range(1, 6), lambda a, b: a < b), (range(4, -1, -1), lambda a, b: a > b)):
            for L in rng:
                if L not in layers:
                    continue
                placed = {}
                for M in layers:
                    if cmp(M, L):
                        placed.update(xs(M))
                cur = xs(L)
                layers[L].sort(key=lambda x: (sum(placed[y] for y in nbrs[x] if y in placed) /
                                              max(1, sum(1 for y in nbrs[x] if y in placed)))
                               if any(y in placed for y in nbrs[x]) else cur[x])
    texts = {}
    for name in allnames:
        texts[name] = card_text(notes[name], risk, what_if) if name in notes else f"**[[{name}]]**\n⚪ evidence"
    old = old_positions(vault, rel) if (keep and rel) else {}
    last = dict(layout or {})
    if layout is not None:
        layout.clear()
    nodes, y = [], 0
    for L in sorted(layers):
        row = layers[L]
        h = max(text_height(texts[x]) for x in row)
        for x_name, x in xs(L).items():
            nx, ny = place(x_name, (int(x), int(y)), old, last)
            if layout is not None:
                layout[x_name] = [int(x), int(y)]
            nd = {"id": node_id(x_name), "type": "text", "text": texts[x_name], "x": nx, "y": ny,
                  "width": W, "height": text_height(texts[x_name])}
            b = ("stopped" if what_if == x_name else bucket(notes[x_name], risk)) if x_name in notes else "none"
            if BUCKET_COLOR[b]:
                nd["color"] = BUCKET_COLOR[b]
            nodes.append(nd)
        y += h + GAP_Y
    minx = min(n["x"] for n in nodes) if nodes else 0
    legend = ("**Legend**\n🟢 alive · 🟡 waiting · 🟠 paused\n🔴 stopped / wrong · 🔵 done / confirmed\n"
              "🟣 at risk (rests on something wrong) · ⚪ evidence\n"
              f"Top → bottom: {' → '.join(LAYER_NAME)}\n"
              + (f"What-if: \"{what_if}\" treated as wrong. Nothing was changed."
                 if what_if else "Generated by `brain research map`; cards you drag keep their place."))
    nodes.append({"id": "legend", "type": "text", "text": legend, "x": int(minx - W - 160), "y": 0,
                  "width": W + 40, "height": text_height(legend, W + 40)})
    byid = {nd["id"]: nd for nd in nodes}
    edges = []
    for m in sorted(mem):
        n = notes[m]
        for p in LINK_PROPS:
            if p == "line" and not (n["kind"] in ("experiment",) or n.get("is_idea")):
                continue
            for t in n["links"][p]:
                if t not in mem and t not in evidence:
                    continue
                a, b = byid[node_id(m)], byid[node_id(t)]
                fs, ts = sides(a, b)
                e = {"id": "e" + hashlib.sha1(f"{m}|{p}|{t}".encode()).hexdigest()[:14], "fromNode": a["id"],
                     "fromSide": fs, "toNode": b["id"], "toSide": ts, "toEnd": "arrow", "label": EDGE_LABEL[p]}
                if p in ("against", "stopped_by"):
                    e["color"] = "1"
                elif p in ("based_on", "evidence") and m in risk and (t in risk or t == what_if or
                                                                      (t in notes and notes[t]["status"] in ROOTS)):
                    e["color"] = "6"
                edges.append(e)
    return json.dumps({"nodes": nodes, "edges": edges}, ensure_ascii=False, indent="\t") + "\n"


def plural(n, word):
    if n == 1:
        return f"1 {word}"
    if word in ("stopped", "planned", "running", "at risk"):
        return f"{n} {word}"
    return f"{n} {word}s"


def line_counts(notes, top, risk):
    mem = members(notes, top)
    c = defaultdict(int)
    for m in mem:
        n = notes[m]
        if m == top:
            continue
        if n["status"] in NEEDS_WHY:
            c["stopped"] += 1
        if n["kind"] == "experiment" and n["status"] in ("planned", "running"):
            c[n["status"]] += 1
        if n["kind"] == "question" and n["status"] == "open":
            c["open question"] += 1
        if n["kind"] == "assumption" and n["status"] == "untested":
            c["untested assumption"] += 1
        if n["kind"] == "risk" and n["status"] == "open":
            c["open risk"] += 1
        if m in risk:
            c["at risk"] += 1
    return c


def overview_canvas(vault, notes, risk, keep=True, layout=None, hubs=None):
    tops = top_lines(notes)
    old = old_positions(vault, OVERVIEW) if keep else {}
    last = dict(layout or {})
    if layout is not None:
        layout.clear()
    nodes, CW = [], 380
    for i, t in enumerate(tops):
        n, c = notes[t], line_counts(notes, t, risk)
        parts = [plural(c[k], k) for k in ("running", "planned", "stopped", "open question", "untested assumption",
                                            "open risk", "at risk") if c[k]]
        proj = hubs[n["project"]]["name"] if hubs and n["project"] in hubs else n["project"]
        text = [f"**[[{t}]]**", f"{EMOJI[bucket(n)]} line · {n['status'] or '—'}" + (f" · [[{proj}]]" if proj else "")]
        if n["status"] in NEEDS_WHY:
            text.append("why: " + (clip(n["why"], 150) or "⚠ no reason given"))
        text.append(" · ".join(parts) if parts else "nothing open")
        text.append(f"[[{MAPS}/{t}.canvas|Open the line map →]]")
        body = "\n".join(text)
        computed = ((i % 3) * (CW + 60), (i // 3) * 300)
        x, y = place(t, computed, old, last)
        if layout is not None:
            layout[t] = list(computed)
        nd = {"id": node_id(t), "type": "text", "text": body, "x": x, "y": y, "width": CW, "height": text_height(body, CW)}
        if BUCKET_COLOR[bucket(n)]:
            nd["color"] = BUCKET_COLOR[bucket(n)]
        nodes.append(nd)
    loose = [v for v in notes.values() if v["kind"] != "line" and not line_of(notes, v)]
    legend = ("**All research lines**\nOne card per line, coloured by its status. Open a line map for the "
              "details.\n🟢 active · 🟠 paused · 🔴 dropped · 🔵 done\n"
              f"Dashboard: [[🔬 Research]] · {len(notes)} research notes"
              + (f"\n⚠ {len(loose)} note(s) not in any line: `brain research list --line none`" if loose else ""))
    nodes.append({"id": "legend", "type": "text", "text": legend, "x": -CW - 120, "y": 0, "width": CW,
                  "height": text_height(legend, CW)})
    return json.dumps({"nodes": nodes, "edges": []}, ensure_ascii=False, indent="\t") + "\n"


def rebuild_maps(vault, relayout=False, quiet=True):
    notes, _, _ = scan(vault)
    missing = sync(vault, notes)
    notes, _, hubs = scan(vault)
    risk = at_risk(notes)
    written, layout = [], load_layout()
    if write_if_changed(vault, OVERVIEW, overview_canvas(vault, notes, risk, keep=not relayout,
                                                         layout=layout.setdefault(OVERVIEW, {}), hubs=hubs)):
        written.append(OVERVIEW)
    for t in top_lines(notes):
        rel = f"{MAPS}/{t}.canvas"
        if write_if_changed(vault, rel, line_canvas(vault, notes, t, risk, keep=not relayout, rel=rel,
                                                    layout=layout.setdefault(rel, {}))):
            written.append(rel)
    save_layout(layout)
    if not quiet:
        print(f"Maps: {len(top_lines(notes))} line map(s) + overview; {len(written)} updated.")
        for w in written:
            print("  " + w)
        if missing:
            print(f"⚠ {len(missing)} research note(s) missing — run `brain research lint`")
    return written


# ------------------------------------------------------------------ lint
def lint_issues(vault, notes=None, missing=None):
    if notes is None:
        notes, _, _ = scan(vault)
    if missing is None:
        missing = sync(vault, notes)
    names_all = scan(vault)[1]
    risk = at_risk(notes)
    issues, now = [], dt.date.today()

    def add(sev, cat, note, msg):
        issues.append((sev, cat, note, msg))

    for m in missing:
        add("high", "research note missing", m["name"],
            f"was at {m['path']}, missing since {m['since']}" + (" (it is in .trash/ — restore it)" if m["in_trash"] else ""))
    for n in notes.values():
        st, k = n["status"], n["kind"]
        allowed = STATUSES.get(n["type"], [])
        if st and allowed and st not in allowed:
            add("medium", "research status", n["name"], f"unknown status '{st}' for a {n['type']} ({', '.join(allowed)})")
        if not st:
            add("medium", "research status", n["name"], "no status")
        if st in NEEDS_WHY and not n["why"] and n["type"] in TYPES:
            add("medium", "stopped without a reason", n["name"], f"'{st}' but why_stopped is empty")
        elif st in NEEDS_WHY and not n["links"]["stopped_by"] and n["type"] in TYPES:
            add("low", "stop cause not linked", n["name"], f"'{st}' with a reason but no stopped_by link")
        if k == "experiment" and st in ("planned", "running") and not n["stop_if"]:
            add("medium", "no stop rule", n["name"], f"experiment is {st} but has no stop_if")
        if n["type"] in TYPES and not line_of(notes, n) and k != "line":
            add("low", "not in a line", n["name"], "has no line: property")
        if k == "question" and st == "open" and n["created"][:10]:
            try:
                age = (now - dt.date.fromisoformat(n["created"][:10])).days
                if age > 14:
                    add("low", "old open question", n["name"], f"open for {age} days")
            except ValueError:
                pass
        if n["name"] in risk:
            add("medium", "at risk", n["name"], "rests on " + ", ".join(sorted(risk[n["name"]])) + ", which is wrong")
        for p in LINK_PROPS:
            for t in n["links"][p]:
                if t.lower() not in names_all:
                    add("high", "broken research link", n["name"], f"{p} → [[{t}]], which doesn't exist")
    return issues


def cmd_lint(vault, a):
    issues = lint_issues(vault)
    if not issues:
        print("research lint: no issues")
        return
    order = {"high": 0, "medium": 1, "low": 2}
    for sev, cat, note, msg in sorted(issues, key=lambda x: (order[x[0]], x[1], x[2])):
        print(f"[{sev}] {cat}: {note} — {msg}")


# ------------------------------------------------------------------ weekly review
def week_bounds(spec=None):
    if spec:
        m = re.fullmatch(r"(\d{4})-W(\d{1,2})", spec)
        if not m:
            raise ResearchError("week must look like 2026-W48")
        y, w = int(m.group(1)), int(m.group(2))
    else:
        y, w, _ = dt.date.today().isocalendar()
    mon = dt.date.fromisocalendar(y, w, 1)
    return f"{y}-W{w:02d}", mon, mon + dt.timedelta(days=6)


def needs_you(vault, notes, risk, missing, limit=7):
    items = []
    for name in sorted(risk):
        items.append(f"🟣 [[{name}]] rests on " + ", ".join(f"[[{r}]]" for r in sorted(risk[name]))
                     + ", which is wrong: keep it, change it or stop it")
    for m in missing:
        items.append(f"⚠ Research note \"{m['name']}\" is missing" + (" (it is in .trash/)" if m["in_trash"] else ""))
    for n in sorted(notes.values(), key=lambda v: v["name"]):
        if n["status"] in NEEDS_WHY and not n["why"] and n["type"] in TYPES:
            items.append(f"🔴 [[{n['name']}]] is {n['status']} but has no reason")
    for n in sorted(notes.values(), key=lambda v: v["name"]):
        if n["kind"] == "experiment" and n["status"] in ("planned", "running") and not n["stop_if"]:
            items.append(f"🧪 [[{n['name']}]] is {n['status']} with no stop rule")
    try:
        open_sugg = sum(1 for r in read(vault, TO_REVIEW).split("\n") if r.startswith("- [ ]"))
    except OSError:
        open_sugg = 0
    if open_sugg:
        items.append(f"📥 {open_sugg} suggestion(s) waiting in [[📥 To review]] (`/research triage`)")
    now = dt.date.today()
    rev = reverse_deps(notes)
    for n in sorted(notes.values(), key=lambda v: v["name"]):
        if n["kind"] == "question" and n["status"] == "open":
            try:
                age = (now - dt.date.fromisoformat(n["created"][:10])).days
            except ValueError:
                age = 0
            if age > 14:
                items.append(f"❓ [[{n['name']}]] has been open {age} days")
        if n["kind"] == "assumption" and n["status"] == "untested":
            users = [u for u in rev.get(n["name"], []) if u in notes and notes[u]["status"] not in NEEDS_WHY]
            if users:
                items.append(f"🟡 [[{n['name']}]] is untested and {len(users)} item(s) rely on it: "
                             + ", ".join(f"[[{u}]]" for u in users[:3]))
    more = len(items) - limit
    return items[:limit] + ([f"…and {more} more: `brain research lint`"] if more > 0 else [])


def lines_table(notes, risk, mon, sun, hubs=None):
    rows = ["| Line | Project | Status | This week | Stopped: why |", "|---|---|---|---|---|"]
    within = lambda d: mon.isoformat() <= d[:10] <= sun.isoformat()
    for t in top_lines(notes):
        mem = members(notes, t)
        changes, new = [], 0
        for m in sorted(mem):
            n = notes[m]
            if n["created"] and within(n["created"]):
                new += 1
            for d, h in n["history"]:
                if within(d) and not h.startswith("created"):
                    changes.append(f"[[{m}]]: {clip(h, 70)}")
        week = ([f"{new} new note(s)"] if new else []) + changes[:3] + ([f"+{len(changes) - 3} more"] if len(changes) > 3 else [])
        n = notes[t]
        stopped = clip(n["why"], 120) if n["status"] in NEEDS_WHY else "—"
        proj = f"[[{hubs[n['project']]['name']}]]" if hubs and n["project"] in hubs else (n["project"] or "—")
        rows.append(f"| [[{t}]] | {proj} | {EMOJI[bucket(n)]} {n['status']} | "
                    f"{'<br>'.join(week) or '—'} | {stopped} |")
        for m in sorted(x for x in mem if notes[x].get("is_idea") or (notes[x]["kind"] == "experiment")):
            v = notes[m]
            why = clip(v["why"], 120) if v["status"] in NEEDS_WHY else "—"
            rows.append(f"| ↳ [[{m}]] ({kind_label(v)}) | | {EMOJI[bucket(v, risk)]} {v['status']} | | {why} |")
    return rows


def cmd_review(vault, a):
    week, mon, sun = week_bounds(a.week)
    rel = f"{REVIEWS}/{week}.md"
    path = os.path.join(vault, rel)
    exists = os.path.exists(path)
    cur_week = week_bounds()[0]
    if exists and not a.refresh:
        print(f"{rel} already exists (use --refresh to update its generated section; your writing is kept)")
        return rel
    if exists and week != cur_week and not a.force:
        raise ResearchError(f"{rel} is a past week's review and is frozen (add --force to regenerate)")
    rebuild_maps(vault)
    notes, _, hubs = scan(vault)
    missing = sync(vault, notes)
    risk = at_risk(notes)
    tops = top_lines(notes)
    cnt = defaultdict(int)
    for t in tops:
        cnt[notes[t]["status"]] += 1
    exps = [n for n in notes.values() if n["kind"] == "experiment"]
    gen = ["<!-- research:generated:start -->", "## Lines", *lines_table(notes, risk, mon, sun, hubs), "",
           "## Needs you"]
    ny = needs_you(vault, notes, risk, missing)
    gen += [f"{i}. {x}" for i, x in enumerate(ny, 1)] or ["- Nothing needs you this week."]
    gen += ["", f"Totals: {len(tops)} line(s) ({', '.join(f'{v} {k}' for k, v in sorted(cnt.items()))}) · "
                f"{sum(1 for e in exps if e['status'] in ('planned', 'running'))} experiment(s) planned or running · "
                f"{sum(1 for n in notes.values() if n['kind'] == 'question' and n['status'] == 'open')} open question(s) · "
                f"{sum(1 for n in notes.values() if n['kind'] == 'assumption' and n['status'] == 'untested')} untested "
                f"assumption(s). Map: [[{OVERVIEW}|all lines]]. Generated {today()} by `brain research review`.",
            "<!-- research:generated:end -->"]
    if exists:
        text = read(vault, rel)
        s, e = text.find("<!-- research:generated:start -->"), text.find("<!-- research:generated:end -->")
        if s < 0 or e < 0:
            raise ResearchError(f"{rel} has no generated section to refresh")
        text = text[:s] + "\n".join(gen) + text[e + len("<!-- research:generated:end -->"):]
    else:
        span = f"{mon.day} {mon.strftime('%b')} – {sun.day} {sun.strftime('%b %Y')}"
        text = "\n".join([
            "---", "type: research-review", f"week: {week}", f"created: {today()}",
            f'summary: "Research review for {week} ({span})."', "tags: [research]", "aliases: []", "---", "",
            f"# Research review — {week} ({span})", "",
            "## Summary for my lead",
            "- (to write: up to 5 plain bullets — what moved, what stopped and why, what comes next)", "",
            *gen, "", "## Related", "- [[🔬 Research]]", ""])
    write_atomic(vault, rel, text)
    print(rel)
    return rel


# ------------------------------------------------------------------ catalogue helper (used by brainkb)
def catalogue_line(vault, project, notes=None):
    """One short line for the session-start catalogue, or ''."""
    if notes is None:
        notes, _, _ = scan(vault)
    tops = [t for t in top_lines(notes) if notes[t]["project"] == project]
    if not tops:
        return ""
    risk = at_risk(notes)
    bits = []
    for t in tops[:4]:
        c = line_counts(notes, t, risk)
        extra = ", ".join(plural(c[k], k) for k in ("open question", "untested assumption", "at risk") if c[k])
        bits.append(f"{t} ({notes[t]['status']}" + (f"; {extra}" if extra else "") + ")")
    s = "- Research lines: " + "; ".join(bits) + (f"; +{len(tops) - 4} more" if len(tops) > 4 else "") \
        + " — `brain research list --project " + project + "`"
    return s[:300]


def review_due(vault):
    week, _, _ = week_bounds()
    d = dt.date.today()
    if d.isoweekday() >= 5 and not os.path.exists(os.path.join(vault, f"{REVIEWS}/{week}.md")):
        if any(True for _ in top_lines(scan(vault)[0])):
            return f"- Weekly research review for {week} isn't written yet: run `/research review`."
    if d.isoweekday() == 1:
        last = week_bounds(f"{(d - dt.timedelta(days=7)).isocalendar()[0]}-W{(d - dt.timedelta(days=7)).isocalendar()[1]:02d}")[0]
        if not os.path.exists(os.path.join(vault, f"{REVIEWS}/{last}.md")) and top_lines(scan(vault)[0]):
            return f"- Last week's research review ({last}) wasn't written: run `/research review --week {last}`."
    return ""


# ------------------------------------------------------------------ entry
def main(vault, argv):
    p = argparse.ArgumentParser(prog="brain research", description="The research graph in the vault.")
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("new")
    s.add_argument("type")
    s.add_argument("title")
    s.add_argument("--project")
    s.add_argument("--line", action="append")
    s.add_argument("--status")
    s.add_argument("--summary")
    s.add_argument("--why")
    s.add_argument("--stop-if", dest="stop_if")
    s.add_argument("--set", action="append")
    s = sub.add_parser("set")
    s.add_argument("note")
    s.add_argument("pairs", nargs="*")
    s.add_argument("--why")
    s.add_argument("--by")
    s.add_argument("--session")
    s = sub.add_parser("suggest")
    s.add_argument("type")
    s.add_argument("title")
    s.add_argument("status", nargs="?")
    s.add_argument("--project")
    s.add_argument("--line")
    s.add_argument("--why")
    s.add_argument("--session")
    s = sub.add_parser("list")
    s.add_argument("--type")
    s.add_argument("--status")
    s.add_argument("--line")
    s.add_argument("--project")
    s = sub.add_parser("impact")
    s.add_argument("note")
    s.add_argument("--what-if", dest="what_if", action="store_true")
    s = sub.add_parser("map")
    s.add_argument("--relayout", action="store_true")
    s = sub.add_parser("review")
    s.add_argument("--week")
    s.add_argument("--refresh", action="store_true")
    s.add_argument("--force", action="store_true")
    sub.add_parser("lint")
    a = p.parse_args(argv)
    if not a.cmd:
        print(__doc__)
        return 0
    if auto_mode() and a.cmd in ("new", "review", "impact"):
        print(f"brain research {a.cmd}: not available to auto-logging; use `brain research suggest`.", file=sys.stderr)
        return 2
    try:
        if a.cmd == "new":
            cmd_new(vault, a)
            rebuild_maps(vault)
        elif a.cmd == "set":
            cmd_set(vault, a)
            rebuild_maps(vault)
        elif a.cmd == "suggest":
            cmd_suggest(vault, a)
        elif a.cmd == "list":
            cmd_list(vault, a)
        elif a.cmd == "impact":
            cmd_impact(vault, a)
        elif a.cmd == "map":
            rebuild_maps(vault, relayout=a.relayout, quiet=False)
        elif a.cmd == "review":
            cmd_review(vault, a)
        elif a.cmd == "lint":
            cmd_lint(vault, a)
    except ResearchError as e:
        print(f"brain research {a.cmd}: {e}", file=sys.stderr)
        return 1
    return 0
