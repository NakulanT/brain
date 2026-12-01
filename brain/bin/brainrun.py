"""brainrun: Phase 3. Don't repeat work.

- Run cache: a test/build/lint command that already succeeded on identical code
  (same dir, git HEAD, uncommitted changes and untracked files) within the
  TTL is blocked, and Claude gets the cached output instead. To force a real
  run, prefix the command with BRAIN_FRESH=1.
- Read dedupe: re-reading the same file range in the same session, while the
  file is unchanged and the context hasn't been compacted, is answered with
  "you already have this". An immediate retry goes through, so Claude can never
  get stuck without the content. Subagents are never deduped.

Hook entry points: pre_tool(event, cfg) -> hook JSON dict or None, and
post_tool(event, cfg). Both must be fast and must never raise.
"""
import hashlib
import json
import os
import re
import shlex
import subprocess
import time

HOME = os.path.expanduser("~")
STATE = os.environ.get("BRAIN_HOME", os.path.join(HOME, ".brain"))
CACHE_DIR = os.path.join(STATE, "cache")
OUT_DIR = os.path.join(STATE, "outputs")
PENDING_DIR = os.path.join(CACHE_DIR, "pending")
READS_DIR = os.path.join(STATE, "reads")
HITS_PATH = os.path.join(STATE, "cache-hits.jsonl")
READ_SKIPS_PATH = os.path.join(STATE, "read-skips.jsonl")

CACHEABLE = re.compile(r"""^(?:(?:python3?|py)\s+-m\s+|uv\s+run\s+|poetry\s+run\s+|npx\s+|pnpm\s+(?:exec\s+)?|bunx\s+)?
    (?:pytest|py\.test|tox|nox|jest|vitest|mocha|ruff(?:\s+(?:check|format\s+--check))?|flake8|pylint|mypy|pyright|
       black\s+--check|isort\s+--check(?:-only)?|eslint|prettier\s+--check|tsc|
       go\s+(?:test|build|vet)|cargo\s+(?:test|build|check|clippy)|
       make(?:\s+(?:test|check|lint|build|typecheck))?|
       (?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:test|lint|build|typecheck|check)(?::[\w-]+)?|
       mvn\s+(?:test|verify|package)|\./gradlew\s+(?:test|build|check)|gradle\s+(?:test|build|check)|
       dotnet\s+(?:test|build))(?:\s|$)""", re.X)
NEVER = re.compile(r"\b(deploy|publish|push|release|install|upgrade|login|watch|serve|dev|start|--watch|-w)\b")
PIPE_OK = re.compile(r"^(head|tail|grep|egrep|wc|sort|uniq|cat|less|tee\s+/dev/null)\b")


def _read(p, d=None):
    try:
        with open(p) as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return d


def _write(p, data):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + f".{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, p)


# ---------------------------------------------------------------- run cache
def parse_command(cmd, cwd):
    """Return (workdir, normalized_cmd) if the command is cacheable, else None."""
    if not cmd or "BRAIN_FRESH=1" in cmd or len(cmd) > 500:
        return None
    if re.search(r"[;`]|\$\(|(?<![2&])>(?!&1)|<\(|\|\||&\s*$", cmd):
        return None
    if NEVER.search(cmd):
        return None
    workdir, found = cwd, False
    for i, seg in enumerate(s.strip() for s in cmd.split("&&")):
        parts = [p.strip() for p in seg.split("|")]
        head = re.sub(r"\s*2>&1\s*", " ", parts[0]).strip()
        if head.startswith("cd ") and len(parts) == 1:
            try:
                target = shlex.split(head)[1]
            except (ValueError, IndexError):
                return None
            workdir = os.path.normpath(os.path.join(workdir, os.path.expanduser(target)))
            continue
        if not CACHEABLE.match(head):
            return None
        if not all(PIPE_OK.match(p) for p in parts[1:]):
            return None
        found = True
    return (workdir, re.sub(r"\s+", " ", cmd.strip())) if found else None


def _git(workdir, *args):
    return subprocess.run(["git", "-C", workdir, *args], capture_output=True, timeout=5)


def fingerprint(workdir, cmd):
    """Hash of command + dir + HEAD + every uncommitted/untracked file's stat. None if not a git repo."""
    try:
        head = _git(workdir, "rev-parse", "HEAD")
        if head.returncode != 0:
            return None, None
        status = _git(workdir, "status", "--porcelain=v1", "-z", "--untracked-files=all")
        root = _git(workdir, "rev-parse", "--show-toplevel").stdout.decode().strip()
    except (OSError, subprocess.TimeoutExpired):
        return None, None
    h = hashlib.sha256()
    h.update(cmd.encode())
    h.update(os.path.realpath(workdir).encode())
    h.update(head.stdout)
    entries = [e for e in status.stdout.split(b"\0") if e]
    for e in entries:
        path = e[3:].decode(errors="ignore")
        h.update(e)
        try:
            st = os.stat(os.path.join(root, path))
            h.update(f"{st.st_mtime_ns}:{st.st_size}".encode())
        except OSError:
            h.update(b"gone")
    return h.hexdigest()[:32], {"head": head.stdout.decode().strip()[:10], "dirty": len(entries)}


def _pending_key(event):
    tid = event.get("tool_use_id")
    base = tid or (event.get("session_id", "") + "|" + (event.get("tool_input") or {}).get("command", ""))
    return hashlib.sha1(base.encode()).hexdigest()[:24]


def bash_pre(event, cfg):
    cmd = (event.get("tool_input") or {}).get("command", "")
    parsed = parse_command(cmd, event.get("cwd") or os.getcwd())
    if not parsed:
        return None
    workdir, ncmd = parsed
    fp, info = fingerprint(workdir, ncmd)
    if not fp:
        return None
    hit = _read(os.path.join(CACHE_DIR, fp + ".json"))
    if hit and time.time() - hit["at"] < cfg.get("cache_ttl_hours", 12) * 3600:
        age = int((time.time() - hit["at"]) / 60)
        with open(HITS_PATH, "a") as f:
            f.write(json.dumps({"at": time.time(), "cmd": ncmd, "fp": fp, "saved_s": hit.get("seconds")}) + "\n")
        tail = hit.get("tail", "").strip() or "(no output)"
        reason = (f"brain run-cache: this exact command already succeeded {age} min ago "
                  f"({time.strftime('%H:%M', time.localtime(hit['at']))}) on identical code (git HEAD {info['head']}, "
                  f"{info['dirty']} uncommitted/untracked files, all unchanged since). Not re-running it.\n"
                  f"Cached output (last lines):\n```\n{tail}\n```\nFull output: {hit['out']}\n"
                  "If something outside git changed (data files, env, services) and you need a fresh run, "
                  "run the same command prefixed with BRAIN_FRESH=1.")
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": reason}}
    _write(os.path.join(PENDING_DIR, _pending_key(event) + ".json"),
           {"fp": fp, "cmd": ncmd, "workdir": workdir, "start": time.time()})
    try:  # runs that failed or were cancelled never get a PostToolUse; drop their records after a day
        for f in os.listdir(PENDING_DIR):
            p = os.path.join(PENDING_DIR, f)
            if time.time() - os.path.getmtime(p) > 86400:
                os.remove(p)
    except OSError:
        pass
    return None


def bash_post(event, cfg, redact):
    key = _pending_key(event)
    pend_path = os.path.join(PENDING_DIR, key + ".json")
    pend = _read(pend_path)
    if not pend:
        return
    try:
        os.remove(pend_path)
    except OSError:
        pass
    resp = event.get("tool_response")
    if not isinstance(resp, dict) or resp.get("interrupted"):
        return  # failures come back as an error string: never cache them
    out = redact((resp.get("stdout") or "") + ("\n[stderr]\n" + resp["stderr"] if resp.get("stderr") else ""))
    os.makedirs(OUT_DIR, exist_ok=True)
    out_path = os.path.join(OUT_DIR, pend["fp"] + ".txt")
    with open(out_path, "w") as f:
        f.write(out)
    _write(os.path.join(CACHE_DIR, pend["fp"] + ".json"),
           {"cmd": pend["cmd"], "workdir": pend["workdir"], "at": time.time(),
            "seconds": round(time.time() - pend["start"], 1), "tail": "\n".join(out.splitlines()[-15:])[-1500:],
            "out": out_path, "session": event.get("session_id", "")})


# --------------------------------------------------------------- read dedupe
def _read_key(ti):
    return f"{os.path.realpath(ti.get('file_path', ''))}|{ti.get('offset', '')}|{ti.get('limit', '')}|{ti.get('pages', '')}"


def _file_hash(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()
    except OSError:
        return None


def read_pre(event, cfg):
    if event.get("agent_id") or event.get("agent_type"):
        return None  # subagents have their own context
    sid = event.get("session_id")
    ti = event.get("tool_input") or {}
    if not sid or not ti.get("file_path"):
        return None
    state_path = os.path.join(READS_DIR, sid + ".json")
    state = _read(state_path, {})
    k = _read_key(ti)
    rec = state.get(k)
    if not rec:
        return None
    window = cfg.get("read_dedupe_minutes", 30) * 60
    if time.time() - rec["at"] > window or _file_hash(ti["file_path"]) != rec["sha"]:
        return None
    if rec.get("denied_at") and time.time() - rec["denied_at"] < 300:
        rec.pop("denied_at")  # second ask: let it through
        _write(state_path, state)
        return None
    rec["denied_at"] = time.time()
    _write(state_path, state)
    try:  # count skipped re-reads for `brain status` (bytes / 4 ≈ tokens not re-sent)
        with open(READ_SKIPS_PATH, "a") as f:
            f.write(json.dumps({"at": time.time(), "bytes": os.path.getsize(ti["file_path"])}) + "\n")
    except OSError:
        pass
    reason = (f"brain: you already read {os.path.basename(ti['file_path'])} (same range) at "
              f"{time.strftime('%H:%M', time.localtime(rec['at']))} in this session, and it hasn't changed since. "
              "Use the content from that earlier read. If it's no longer in your context, call Read again "
              "and it will go through.")
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def read_post(event, cfg):
    if event.get("agent_id") or event.get("agent_type"):
        return
    sid = event.get("session_id")
    ti = event.get("tool_input") or {}
    if not sid or not ti.get("file_path"):
        return
    sha = _file_hash(ti["file_path"])
    if not sha:
        return
    state_path = os.path.join(READS_DIR, sid + ".json")
    state = _read(state_path, {})
    state[_read_key(ti)] = {"sha": sha, "at": time.time()}
    _write(state_path, state)


def reset_reads(session_id):
    try:
        os.remove(os.path.join(READS_DIR, session_id + ".json"))
    except OSError:
        pass


# -------------------------------------------------------------- dispatchers
def pre_tool(event, cfg):
    tool = event.get("tool_name")
    if tool == "Bash" and cfg.get("run_cache", False):
        return bash_pre(event, cfg)
    if tool == "Read" and cfg.get("read_dedupe", True):
        return read_pre(event, cfg)
    return None


def post_tool(event, cfg, redact):
    tool = event.get("tool_name")
    if tool == "Bash" and cfg.get("run_cache", False):
        bash_post(event, cfg, redact)
    elif tool == "Read" and cfg.get("read_dedupe", True):
        read_post(event, cfg)


def stats():
    hits = []
    try:
        with open(HITS_PATH) as f:
            hits = [json.loads(l) for l in f if l.strip()]
    except (OSError, json.JSONDecodeError):
        pass
    entries = len([f for f in os.listdir(CACHE_DIR) if f.endswith(".json")]) if os.path.isdir(CACHE_DIR) else 0
    saved = sum(h.get("saved_s") or 0 for h in hits)
    skips = []
    try:
        with open(READ_SKIPS_PATH) as f:
            skips = [json.loads(l) for l in f if l.strip()]
    except (OSError, json.JSONDecodeError):
        pass
    return {"entries": entries, "hits": len(hits), "saved_s": saved, "read_skips": len(skips),
            "read_tokens_saved": sum(s.get("bytes", 0) for s in skips) // 4,
            "read_skips_since": time.strftime("%Y-%m-%d", time.localtime(skips[0]["at"])) if skips else None}


def clear():
    import shutil
    for d in (CACHE_DIR, OUT_DIR):
        shutil.rmtree(d, ignore_errors=True)
