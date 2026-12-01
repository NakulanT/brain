"""Lock ownership, undo of a log together with its automatic tidy, and Home.md protection."""
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest

TMP = tempfile.mkdtemp(prefix="brain-test-")
os.environ["BRAIN_HOME"] = TMP
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin"))
import brainkb  # noqa: E402
import brainmain  # noqa: E402


class LockOwnership(unittest.TestCase):
    def tearDown(self):
        import shutil
        shutil.rmtree(brainmain.LOCK_PATH, ignore_errors=True)

    def test_live_owner_keeps_lock_even_when_old(self):
        with brainmain.Lock(1) as first:
            self.assertTrue(first.held)
            old = os.path.getmtime(brainmain.LOCK_PATH) - 3
            os.utime(brainmain.LOCK_PATH, (old, old))   # older than stale_after, but our pid is alive
            with brainmain.Lock(1) as second:
                self.assertFalse(second.held)
        self.assertFalse(os.path.exists(brainmain.LOCK_PATH))

    def test_dead_owner_is_taken_over(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        os.makedirs(brainmain.LOCK_PATH)
        with open(os.path.join(brainmain.LOCK_PATH, "pid"), "w") as f:
            f.write(str(p.pid))
        with brainmain.Lock(1000) as lock:
            self.assertTrue(lock.held)

    def test_exit_does_not_remove_someone_elses_lock(self):
        lock = brainmain.Lock(1000).__enter__()
        self.assertTrue(lock.held)
        with open(os.path.join(brainmain.LOCK_PATH, "pid"), "w") as f:
            f.write("1")   # another process took it over meanwhile
        lock.__exit__(None, None, None)
        self.assertTrue(os.path.exists(brainmain.LOCK_PATH))


class UndoChain(unittest.TestCase):
    def test_undo_log_also_undoes_auto_tidy(self):
        v = tempfile.mkdtemp(prefix="vault-")
        rel = "hub.md"
        path = os.path.join(v, rel)

        def put(text):
            with open(path, "w") as f:
                f.write(text)

        def snap(name):
            p = os.path.join(TMP, name + ".tar.gz")
            with tarfile.open(p, "w:gz") as t:
                t.add(path, arcname=rel)
            return p

        put("original\n")
        s1 = snap("s1")
        put("after log\n")
        h1 = brainmain.manifest(v)[rel]
        s2 = snap("s2")
        put("after tidy\n")
        h2 = brainmain.manifest(v)[rel]
        runs = [{"run_id": "r1", "session": "x", "status": "logged", "changed": [rel], "created": [],
                 "post": {rel: h1}, "snapshot": s1},
                {"run_id": "r2-compact", "session": "compact", "status": "compact", "auto": True,
                 "changed": [rel], "created": [], "post": {rel: h2}, "snapshot": s2}]
        with open(brainmain.RUNS_PATH, "w") as f:
            for r in runs:
                f.write(json.dumps(r) + "\n")
        brainmain.write_json(brainmain.CFG_PATH, dict(brainmain.DEFAULTS, vault=v))
        old = os.environ.get("BRAIN_VAULT")
        os.environ["BRAIN_VAULT"] = v
        try:
            brainmain.cmd_undo([])
        finally:
            if old is None:
                os.environ.pop("BRAIN_VAULT", None)
            else:
                os.environ["BRAIN_VAULT"] = old
        with open(path) as f:
            self.assertEqual(f.read(), "original\n")
        self.assertTrue(all(r.get("undone") for r in brainmain.runs()))


class HomeProtection(unittest.TestCase):
    def test_user_home_never_overwritten(self):
        v = tempfile.mkdtemp(prefix="vault-")
        with open(os.path.join(v, "🏠 Home.md"), "w") as f:
            f.write("# My own home page\n")
        idx = brainkb.build_index(v, force=True)
        self.assertFalse(brainkb.write_home(idx))
        with open(os.path.join(v, "🏠 Home.md")) as f:
            self.assertEqual(f.read(), "# My own home page\n")

    def test_missing_home_is_created(self):
        v = tempfile.mkdtemp(prefix="vault-")
        idx = brainkb.build_index(v, force=True)
        self.assertTrue(brainkb.write_home(idx))


if __name__ == "__main__":
    unittest.main()
