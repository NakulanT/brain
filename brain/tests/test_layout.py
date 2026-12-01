"""Phase 2 tests: the six-folder vault layout (note types, generated Home, daily notes by year)."""
import datetime as dt
import os
import sys
import tempfile
import unittest

TMP = tempfile.mkdtemp(prefix="brain-test-")
os.environ["BRAIN_HOME"] = TMP
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin"))
import brainkb  # noqa: E402
import brainmain  # noqa: E402


def write(vault, rel, text):
    p = os.path.join(vault, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


class Layout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.v = tempfile.mkdtemp(prefix="vault-")
        write(cls.v, "🗂️ Projects/Demo/Demo.md", "---\ntype: project\nproject: demo\nstatus: active\n"
              "summary: \"v2 in use\"\nshort: Demo\n---\n\n# Demo\n\n## Now\n- v2 in use\n")
        write(cls.v, "🗂️ Projects/Demo/archive/Demo — Archive.md", "---\ntype: archive\n---\n\n# Demo — Archive\n")
        write(cls.v, "📚 Knowledge/Git tips.md", "# Git tips\n\nUse rebase.\n")                  # no type: learning
        write(cls.v, "📚 Knowledge/ffmpeg.md", "---\ntype: command\n---\n\n# ffmpeg\n\nconcat.\n")
        write(cls.v, "🗄️ Archive/Old POC.md", "# Old POC\n\nDone in a day.\n")                 # no type: archive
        write(cls.v, "📅 Daily Notes/2026/2026-11/2026-11-30.md", "---\ntype: daily\nactive: 2h\n---\n\n## Summary\n\n"
              "### Demo\n- Trained v2 to 91% accuracy.\n")
        write(cls.v, "📅 Daily Notes/2026/2026-11-29.md", "---\ntype: daily\nactive: 1h\n---\n\n## Summary\n\n"
              "### Demo\n- Older year-only layout.\n")
        write(cls.v, "⚙️ System/Templates/Daily Note.md", "template\n")
        write(cls.v, "🔒 Private/keys.md", "secret\n")
        cls.idx = brainkb.build_index(cls.v, force=True)

    def key(self, k):
        return next(e for e in self.idx["notes"].values() if e["key"] == k)

    def test_types_from_folders(self):
        self.assertEqual(self.key("Git tips")["type"], "learning")
        self.assertEqual(self.key("ffmpeg")["type"], "command")
        self.assertEqual(self.key("Old POC")["type"], "archive")
        self.assertEqual(self.key("2026-11-30")["type"], "daily")

    def test_templates_and_private_not_indexed(self):
        paths = [e["path"] for e in self.idx["notes"].values()]
        self.assertFalse(any(p.startswith(("⚙️ System/Templates", "🔒 Private")) for p in paths))

    def test_project_archive_inherits_project(self):
        self.assertEqual(self.key("Demo — Archive")["project"], "demo")

    def test_home_generated(self):
        text = brainkb.home_text(self.idx)
        self.assertIn("[[Demo]] (active): v2 in use", text)
        self.assertIn("**Learning:** [[Git tips]]", text)
        self.assertIn("**Commands:** [[ffmpeg]]", text)
        self.assertIn("## 🗄️ Archive", text)
        self.assertIn("[[Old POC]]", text)
        self.assertIn("[[2026-11-30]]", text)
        self.assertNotIn("Private/", text)
        self.assertTrue(brainkb.write_home(self.idx))
        self.assertFalse(brainkb.write_home(self.idx))  # unchanged: no rewrite

    def test_archive_excluded_from_quiet(self):
        groups = brainkb.quiet(self.idx, days=0)
        listed = [i["key"] for g in groups for i in g["notes"]] if isinstance(groups, list) else \
                 [i["key"] for g in groups.values() for i in g["notes"]]
        self.assertNotIn("Old POC", listed)

    def test_efforts_reads_month_folder(self):
        active, by = brainmain.daily_efforts(dt.date(2026, 11, 30), self.v)
        self.assertEqual(active, "2h")
        self.assertIn("Demo", by)

    def test_efforts_still_reads_older_year_folder(self):
        active, _ = brainmain.daily_efforts(dt.date(2026, 11, 29), self.v)
        self.assertEqual(active, "1h")


if __name__ == "__main__":
    unittest.main()
