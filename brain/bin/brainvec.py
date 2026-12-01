"""brainvec: search by meaning, on this machine (Phase 4), and the "already tried?" check.

Each note is split into chunks (title + summary, each section in pieces of ~1,200 characters, and each row of a
Decisions table), embedded with a local Ollama model (default `nomic-embed-text`; nothing leaves the machine),
and cached in ~/.brain/vectors.json as float32, each with a hash of its text so an edited note re-embeds only
the chunks that changed. Search fuses the keyword ranking (BM25, brainkb.search) with the
vector ranking by reciprocal rank fusion. If Ollama is off or the model is missing, search is keyword-only,
exactly as before.
"""
import array
import base64
import hashlib
import json
import math
import os
import re
import urllib.request

import brainkb

VEC_PATH = os.path.join(brainkb.STATE, "vectors.json")


def _ollama_url(host):
    """OLLAMA_HOST as a URL. Ollama also accepts it without a scheme (localhost:11434, 0.0.0.0, a bare host)."""
    host = (host or "").strip().rstrip("/")
    if not host:
        return "http://localhost:11434"
    if "://" in host:
        return host
    host = host.replace("0.0.0.0", "localhost", 1)  # a listen address, not one to connect to
    return "http://" + host + ("" if re.search(r":\d+$", host) else ":11434")


OLLAMA = _ollama_url(os.environ.get("OLLAMA_HOST"))
QUERY_TIMEOUT = 10  # seconds for a search-time embed; past that, search falls back to keywords
DEFAULT_MODEL = "nomic-embed-text"
CHUNK = 1200
RRF_K = 60
# Meaning counts half as much as keywords in the fused rank. Embedding similarities are close together (often
# 0.80-0.85 for the top 20), so at equal weight notes that are middling in both lists push out exact keyword hits
# (a version number, a tool name). Tuned on evals/retrieval.py and evals/tried.py.
VEC_WEIGHT = 0.5
_cache = {"key": None, "store": None, "vecs": None}


# ------------------------------------------------------------------ ollama
def _post(path, payload, timeout=300):
    req = urllib.request.Request(OLLAMA + path, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def available(model=DEFAULT_MODEL):
    """True if Ollama is running and has the model."""
    try:
        with urllib.request.urlopen(OLLAMA + "/api/tags", timeout=2) as r:
            names = [m.get("name", "") for m in json.loads(r.read()).get("models", [])]
    except Exception:
        return False
    return any(n == model or n.startswith(model + ":") for n in names)


def embed(texts, model=DEFAULT_MODEL, kind="document", timeout=300):
    """Unit-length vectors for texts. nomic models need a task prefix."""
    prefix = ("search_query: " if kind == "query" else "search_document: ") if "nomic" in model else ""
    out = []
    for i in range(0, len(texts), 32):
        res = _post("/api/embed", {"model": model, "input": [prefix + t[:6000] for t in texts[i:i + 32]]}, timeout)
        out += [_unit(v) for v in res["embeddings"]]
    return out


def _unit(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _pack(v):
    return base64.b64encode(array.array("f", v).tobytes()).decode()


def _unpack(s):
    a = array.array("f")
    a.frombytes(base64.b64decode(s))
    return a


# ------------------------------------------------------------------ chunks + store
ROW_SEP = re.compile(r"^\|[\s:\-|]+\|\s*$")


def chunks(vault, e):
    """[(label, text)] for one note. Labels are section headings, or 'row: …' for a Decisions table row."""
    try:
        with open(os.path.join(vault, e["path"]), encoding="utf-8", errors="ignore") as f:
            text = f.read()
    except OSError:
        return []
    _, body = brainkb.parse_frontmatter(text)
    out = [("", f"{e['key']}. {e['summary']}")]
    for lvl, head, lines in brainkb.sections(body):
        if not lvl or not head:
            continue
        rows = [l for l in lines if l.startswith("|") and not ROW_SEP.match(l)]
        if e["type"] == "decisions" and len(rows) > 1:
            names = [brainkb.clean_md(c).lower() for c in rows[0].strip().strip("|").split("|")]
            for row in rows[1:]:  # first row is the header
                cells = [brainkb.clean_md(c) for c in row.strip().strip("|").split("|")]
                # "date · decision · why: … · instead of: …", so the rejected alternative reads as one
                line = " · ".join(c if i < 2 or i >= len(names) or not names[i] else f"{names[i]}: {c}"
                                  for i, c in enumerate(cells) if c)
                out.append(("row: " + line[:300], f"{e['key']} decision: {line}"))
            continue
        content = "\n".join(lines).strip()
        if len(content) < 40:
            continue
        piece = ""
        parts = []
        for para in re.split(r"\n(?=[-*] |\n)", content):
            # a block longer than a chunk (a big table, a long paragraph) is split by line, not cut off
            for bit in [para] if len(para) <= CHUNK else para.split("\n"):
                if len(piece) + len(bit) > CHUNK and piece:
                    parts.append(piece)
                    piece = ""
                piece += bit + "\n"
        if piece.strip():
            parts.append(piece)
        for p in parts[:12]:
            out.append((head, f"{e['key']} — {head}\n{p[:CHUNK * 2]}"))
    return out


def load():
    try:
        key = (VEC_PATH, os.path.getmtime(VEC_PATH), os.path.getsize(VEC_PATH))
    except OSError:
        return {}
    if _cache["key"] != key:
        try:
            with open(VEC_PATH) as f:
                store = json.load(f)
        except (OSError, json.JSONDecodeError):
            return {}
        _cache.update(key=key, store=store, vecs={p: [(it[0], _unpack(it[1])) for it in n["items"]]
                                                   for p, n in store.get("notes", {}).items()})
    return _cache["store"]


def update(idx, model=DEFAULT_MODEL, log=None):
    """Embed notes that are new or changed since the last update. Returns how many notes were embedded."""
    if not available(model):
        return 0
    try:
        with open(VEC_PATH) as f:
            store = json.load(f)
    except (OSError, json.JSONDecodeError):
        store = {}
    dirty = store.get("model") != model
    if dirty:
        store = {"model": model, "notes": {}}
    notes = store["notes"]
    live = {e["path"]: e for e in idx["notes"].values() if e["type"] != "report"}
    gone = [p for p in notes if p not in live]
    for p in gone:
        del notes[p]
    todo = [e for p, e in live.items() if p not in notes or notes[p]["mtime"] != e["mtime"]
            or notes[p]["size"] != e["size"]]
    done = streak = 0
    for n, e in enumerate(todo, 1):
        try:
            ch = chunks(idx["vault"], e)
            # items are [label, vector, text hash]; older stores have no hash, so their notes re-embed once
            old = {it[2]: it[1] for it in notes.get(e["path"], {}).get("items", []) if len(it) > 2}
            hashes = [_text_hash(t) for _, t in ch]
            new = [t for (_, t), h in zip(ch, hashes) if h not in old]
            fresh = iter([_pack(v) for v in embed(new, model)] if new else [])
        except Exception as ex:  # one bad note (or a slow reply) must not cost the rest of the pass
            streak += 1
            if log:
                log(f"skipped {e['path']}: {ex!r}")
            if streak >= 3:  # three in a row: Ollama itself is failing, so stop and keep what we have
                break
            continue
        streak = 0
        if not ch:
            continue
        notes[e["path"]] = {"mtime": e["mtime"], "size": e["size"],
                            "items": [[lab, old[h] if h in old else next(fresh), h]
                                      for (lab, _), h in zip(ch, hashes)]}
        done += 1
        if log and n % 25 == 0:
            log(f"embedded {n}/{len(todo)} notes")
        if done % 10 == 0:
            _save(store)
    if dirty or gone or done:  # deletions alone must be saved too
        _save(store)
    return done


def _text_hash(text):
    return hashlib.sha1(text.encode("utf-8", "ignore")).hexdigest()[:16]


def _save(store):
    os.makedirs(os.path.dirname(VEC_PATH), exist_ok=True)
    tmp = VEC_PATH + f".{os.getpid()}.tmp"  # parallel writers never share a tmp file
    with open(tmp, "w") as f:
        json.dump(store, f)
    os.replace(tmp, VEC_PATH)
    _cache["key"] = None  # the next load() reads the new file even if its mtime did not move


# ------------------------------------------------------------------ search
def vector_hits(idx, query, model=DEFAULT_MODEL, limit=30, types=None):
    """[(path, score, label)] best chunk per note, by cosine similarity."""
    store = load()
    if not store.get("notes") or store.get("model") != model or not available(model):
        return []
    q = embed([query], model, "query", timeout=QUERY_TIMEOUT)[0]
    by_path = {e["path"]: e for e in idx["notes"].values()}
    best = {}
    for path, items in _cache["vecs"].items():
        e = by_path.get(path)
        if not e or e["type"] == "report" or (types and e["type"] not in types):
            continue
        for label, v in items:
            s = sum(a * b for a, b in zip(q, v))
            if path not in best or s > best[path][0]:
                best[path] = (s, label)
    ranked = sorted(best.items(), key=lambda x: -x[1][0])[:limit]
    return [(p, s, lab) for p, (s, lab) in ranked]


def _hit(e, section=""):
    return {"key": e["key"], "type": e["type"], "project": e["project"], "status": e["status"],
            "summary": e["summary"], "section": section}


def _fuse(idx, query, project, type_, limit, model, mode):
    """(hits in brainkb.search's format, the vector hits behind them). Keyword-only when meaning search is off."""
    kw = brainkb.search(idx, query, project, type_, limit=max(limit * 3, 24))
    if mode != "hybrid":
        return kw[:limit], []
    try:
        vec = vector_hits(idx, query, model, limit=max(limit * 3, 24), types={type_} if type_ else None)
    except Exception:
        vec = []
    if not vec:
        return kw[:limit], []
    by_path = {e["path"]: e for e in idx["notes"].values()}
    fused, hits = {}, {}
    for r, h in enumerate(kw):
        fused[h["key"]] = fused.get(h["key"], 0) + 1 / (RRF_K + r)
        hits[h["key"]] = dict(h)
    for r, (path, s, label) in enumerate(vec):
        e = by_path[path]
        boost = 1.2 if project and e["project"] == project else 1.0
        fused[e["key"]] = fused.get(e["key"], 0) + VEC_WEIGHT * boost / (RRF_K + r)
        h = hits.setdefault(e["key"], _hit(e))
        if label and (label.startswith("row: ") or not h.get("section")):
            h["section"] = label
    out = []
    for k in sorted(fused, key=lambda k: -fused[k])[:limit]:
        hits[k]["score"] = round(fused[k] * 100, 2)
        out.append(hits[k])
    return out, vec


def search(idx, query, project=None, type_=None, limit=8, model=DEFAULT_MODEL, mode="hybrid"):
    """Keyword + meaning search, fused by rank. Same hit format as brainkb.search."""
    return _fuse(idx, query, project, type_, limit, model, mode)[0]


# ------------------------------------------------------------------ already tried?
TRIED_TYPES = {"version", "decisions", "decision", "assumption", "line", "risk", "topic", "fact"}
STOPPED = {"rejected", "superseded", "abandoned", "dropped", "paused", "wrong", "reversed", "stopped"}


def _section_line(vault, e, headings):
    """First line of the first of `headings` the note has (older version notes say 'Decision', newer 'Verdict')."""
    try:
        with open(os.path.join(vault, e["path"]), encoding="utf-8", errors="ignore") as f:
            _, body = brainkb.parse_frontmatter(f.read())
    except OSError:
        return ""
    secs = {}
    for lvl, h, lines in brainkb.sections(body):
        if lvl:
            secs.setdefault(h.lower(), lines)
    for heading in headings:
        for l in secs.get(heading.lower(), []):
            if l.strip().lstrip("-* ").strip():
                return brainkb.clean_md(l.strip().lstrip("-* "))
    return ""


def tried(idx, idea, project=None, model=DEFAULT_MODEL, mode="hybrid", limit=6):
    """Past versions, decisions and research items closest to an idea, with their result and why they stopped."""
    found, vec = _fuse(idx, idea, project, None, limit * 4, model, mode)
    hits = [h for h in found if h["type"] in TRIED_TYPES][:limit]
    by_key = {e["key"]: e for e in idx["notes"].values()}
    by_path = {e["path"]: e for e in idx["notes"].values()}
    # the closest past work by meaning always gets a line: a re-worded idea often shares no words with its note
    best = next(((by_path[p], lab) for p, _, lab in vec if by_path[p]["type"] in TRIED_TYPES), None)
    if best and best[0]["key"] not in {h["key"] for h in hits}:
        hits = hits[:limit - 1] + [_hit(*best)]
    # among those, stopped and decided things first: they are what saves a repeat
    hits.sort(key=lambda h: (0 if h["status"] in STOPPED or h["type"] in ("decisions", "decision")
                             or (h.get("section") or "").startswith("row: ") else 1))
    out = []
    for h in hits:
        e = by_key[h["key"]]
        if h["type"] == "version":
            verdict = _section_line(idx["vault"], e, ("Verdict", "Decision"))
            out.append(f"- {h['key']} ({h['status'] or 'no status'}): {h['summary']}"
                       + (f"\n  Verdict: {verdict}" if verdict else ""))
        elif h["type"] == "decisions":
            row = h.get("section", "")
            out.append(f"- {h['key']}: " + (row[5:] if row.startswith("row: ") else h["summary"]))
        elif h["type"] in brainkb.RESEARCH_TYPES:
            why = e.get("why_stopped") or ""
            out.append(f"- {h['key']} ({h['type']}, {h['status'] or '?'})" + (f": {why}" if why else f": {h['summary']}"))
        else:
            out.append(f"- {h['key']}: {h['summary']}" + (f" (see §{h['section']})" if h.get("section") else ""))
    return out
