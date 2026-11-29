"""Evolve idea refill samples only modules running code reaches (Grok's idea 58): liveness spreads from non-candidate
code (services, desktop, scripts) and __main__ entry points through imports; a module only a dead package re-exports
stays dead."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from evolve_guard import live_modules


class LiveModules(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="livemods_"))
        self.addCleanup(shutil.rmtree, self.root, True)
        files = {
            "services/app.py": "from core import used\nimport chaos_pkg\n",
            "core/used.py": "from core.helper import h\n",
            "core/helper.py": "def h():\n    return 1\n",
            "core/dead.py": "X = 1\n",
            "chaos_pkg/__init__.py": "from .inner import thing\n",
            "chaos_pkg/inner.py": "thing = 1\n",
            "chaos_lonely/__init__.py": "from .gone import y\n",
            "chaos_lonely/gone.py": "y = 2\n",
            "chaos_tool/__main__.py": "from chaos_tool.work import run\n",
            "chaos_tool/work.py": "def run():\n    pass\n",
            "tests/test_dead.py": "import core.dead\n",
        }
        for f, text in files.items():
            (self.root / f).parent.mkdir(parents=True, exist_ok=True)
            (self.root / f).write_text(text, encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)

    def test_liveness_spreads_through_imports_only(self):
        cands = ["core/used.py", "core/helper.py", "core/dead.py", "chaos_pkg/__init__.py", "chaos_pkg/inner.py",
                 "chaos_lonely/__init__.py", "chaos_lonely/gone.py", "chaos_tool/__main__.py", "chaos_tool/work.py"]
        live = live_modules(self.root, cands)
        self.assertEqual(sorted(live), sorted(["core/used.py", "core/helper.py", "chaos_pkg/__init__.py",
                                               "chaos_pkg/inner.py", "chaos_tool/__main__.py", "chaos_tool/work.py"]))
        self.assertNotIn("core/dead.py", live, "a test import doesn't make it live")
        self.assertNotIn("chaos_lonely/gone.py", live, "re-exported only by a package nothing imports")

    def test_no_git_keeps_everything(self):
        self.assertEqual(live_modules(self.root / "nope", ["core/x.py"]), ["core/x.py"])


class ColdFunctions(unittest.TestCase):
    """Grok's addition to idea 59: the refill lists functions nothing real calls, so ideas don't target them."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="coldfn_"))
        self.addCleanup(shutil.rmtree, self.root, True)
        files = {
            "core/tracker.py": ("class Tracker:\n    def record(self):\n        return 1\n\n"
                                "    def reset(self):\n        return 0\n\n\ntracker = Tracker()\n\n\n"
                                "def used():\n    return 1\n\n\ndef unused():\n    return 2\n"),
            "services/app.py": "from core.tracker import tracker, used\ntracker.record()\nused()\n",
            "tests/test_tracker.py": "from core.tracker import unused, tracker\nunused()\ntracker.reset()\n",
        }
        for f, text in files.items():
            (self.root / f).parent.mkdir(parents=True, exist_ok=True)
            (self.root / f).write_text(text, encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)

    def test_only_really_uncalled_ones_are_listed(self):
        from evolve_guard import cold_functions
        got = cold_functions(self.root, ["core/tracker.py"])
        self.assertEqual(got, {"core/tracker.py": ["Tracker.reset", "unused"]},
                         "record is used through the module-level instance; tests don't count")


if __name__ == "__main__":
    unittest.main()
