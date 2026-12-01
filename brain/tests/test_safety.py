"""Phase 1 tests: logger permissions, failure warning, prompt-driven periodic logging, read-skip stats.

Run: python3 -m unittest discover -s ~/.claude/skills/brain/tests
"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

TMP = tempfile.mkdtemp(prefix="brain-test-")
os.environ["BRAIN_HOME"] = TMP  # must be set before brainmain / brainrun are imported
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin"))
import brainmain  # noqa: E402
import brainrun  # noqa: E402

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


class LoggerPermissions(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(brainmain.DEFAULTS, vault=TMP)
        self.cmd = brainmain.logger_cmd({"cwd": "/x/proj", "sid": "abcdef123"}, self.cfg)
        i = self.cmd.index("--allowedTools")
        j = self.cmd.index("--settings")
        self.allowed = self.cmd[i + 1:j]
        self.deny = json.loads(self.cmd[j + 1])["permissions"]["deny"]

    def test_no_shell_readers(self):
        for tool in self.allowed:
            if tool.startswith("Bash("):
                self.assertIn(" research ", tool, f"logger may only run `brain research`, got {tool}")

    def test_file_tools_present(self):
        for tool in ("Read", "Glob", "Grep", "Write", "Edit"):
            self.assertIn(tool, self.allowed)

    def test_private_denied(self):
        for tool in ("Read", "Edit", "Write"):
            self.assertIn(f"{tool}(./🔒 Private/**)", self.deny)
            self.assertIn(f"{tool}(./**/🔒*/**)", self.deny)  # nested private folders too

    def test_config_files_not_writable(self):
        for path in ("./.claude/**", "./CLAUDE.md", "./.mcp.json", "./.git/**"):
            self.assertIn(f"Write({path})", self.deny)
            self.assertIn(f"Edit({path})", self.deny)

    def test_isolated_from_user_settings(self):
        i = self.cmd.index("--setting-sources")
        self.assertEqual(self.cmd[i + 1], "")
        self.assertIn("--strict-mcp-config", self.cmd)
        for reader in ("cat", "grep", "find", "head", "python3"):
            self.assertIn(f"Bash({reader}:*)", self.deny)

    def test_research_and_system_not_writable(self):
        self.assertIn("Write(./🗂️ Projects/*/research/**)", self.deny)
        self.assertIn("Edit(./⚙️ System/**)", self.deny)
        self.assertIn("Write(./🏠 Home.md)", self.deny)


class FailureNotice(unittest.TestCase):
    def write(self, ledger, runs):
        brainmain.write_json(brainmain.LEDGER_PATH, ledger)
        with open(brainmain.RUNS_PATH, "w") as f:
            for r in runs:
                f.write(json.dumps(r) + "\n")

    def test_single_failure_is_silent(self):
        self.write({"s1": {"status": "failed", "attempts": 1}},
                   [{"session": "s1", "status": "failed", "result": "Not logged in · Please run /login"}])
        self.assertEqual(brainmain.failure_notice(dict(brainmain.DEFAULTS)), "")

    def test_repeated_login_failure_warns(self):
        transcript = os.path.join(TMP, "s1aaaaaaaa.jsonl")
        with open(transcript, "w") as f:
            f.write("{}\n")
        self.write({"s1aaaaaaaa": {"status": "failed", "attempts": 3, "path": transcript}},
                   [{"session": "s1aaaaaaaa", "status": "failed", "result": "Not logged in · Please run /login"}])
        msg = brainmain.failure_notice(dict(brainmain.DEFAULTS))
        self.assertIn("Not logged in", msg)
        self.assertIn("/login", msg)
        self.assertIn("stopped retrying", msg)
        self.assertIn("s1aaaaaa", msg)

    def test_deleted_transcript_is_silent(self):
        self.write({"s2": {"status": "failed", "attempts": 3, "path": os.path.join(TMP, "gone.jsonl")}},
                   [{"session": "s2", "status": "failed", "result": "Not logged in"}])
        self.assertEqual(brainmain.failure_notice(dict(brainmain.DEFAULTS)), "")

    def test_recovered_session_is_silent(self):
        self.write({"s1": {"status": "logged", "attempts": 0}},
                   [{"session": "s1", "status": "failed", "result": "Not logged in"}])
        self.assertEqual(brainmain.failure_notice(dict(brainmain.DEFAULTS)), "")


class PromptHook(unittest.TestCase):
    def run_hook(self):
        with mock.patch.object(sys, "stdin", __import__("io").StringIO("{}")), \
             mock.patch.object(brainmain, "spawn_runner") as spawn:
            brainmain.cmd_hook(["prompt"])
        return spawn

    def test_spawns_when_due_then_waits(self):
        stamp = os.path.join(brainmain.STATE, "last_periodic")
        if os.path.exists(stamp):
            os.remove(stamp)
        brainmain.write_json(brainmain.CFG_PATH, dict(brainmain.DEFAULTS, vault=TMP))
        self.assertTrue(self.run_hook().called)        # no stamp yet: due
        self.assertFalse(self.run_hook().called)       # stamp just written: not due for 120 min
        old = time.time() - 121 * 60
        os.utime(stamp, (old, old))
        self.assertTrue(self.run_hook().called)

    def test_tool_hooks_no_longer_spawn(self):
        with mock.patch.object(sys, "stdin", __import__("io").StringIO(json.dumps({"tool_name": "Read"}))), \
             mock.patch.object(brainmain, "spawn_runner") as spawn:
            brainmain.cmd_hook(["post-tool"])
        self.assertFalse(spawn.called)


class HooksConfig(unittest.TestCase):
    def test_matchers(self):
        with open(os.path.join(ROOT, "hooks", "hooks.json")) as f:
            hooks = json.load(f)["hooks"]
        self.assertEqual({g["matcher"] for g in hooks["PreToolUse"]}, {"Read"})
        self.assertEqual({g["matcher"] for g in hooks["PostToolUse"]}, {"Read"})
        self.assertIn("hook prompt", hooks["UserPromptSubmit"][0]["hooks"][0]["command"])

    def test_defaults(self):
        self.assertEqual(brainmain.DEFAULTS["active_log_minutes"], 120)
        self.assertFalse(brainmain.DEFAULTS["run_cache"])


class ReadSkipStats(unittest.TestCase):
    def test_skip_is_counted(self):
        path = os.path.join(TMP, "f.txt")
        with open(path, "w") as f:
            f.write("x" * 400)
        ev = {"session_id": "sess", "tool_name": "Read", "tool_input": {"file_path": path}}
        cfg = dict(brainmain.DEFAULTS)
        before = brainrun.stats()["read_skips"]
        brainrun.read_post(ev, cfg)
        out = brainrun.read_pre(ev, cfg)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        s = brainrun.stats()
        self.assertEqual(s["read_skips"], before + 1)
        self.assertGreaterEqual(s["read_tokens_saved"], 100)


if __name__ == "__main__":
    unittest.main()
