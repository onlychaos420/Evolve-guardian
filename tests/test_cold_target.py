"""Evolve review reason (Grok's idea 38): a change that only edits existing functions/classes that no non-test code
uses goes to review, not auto-merge (41806ae hardened an ExponentialBackoff nothing constructs). Edits to live code,
new files and module-level changes are left to the other gates."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from evolve_guard import cold_target_reason

OLD = ("class Backoff:\n    def __init__(self, base):\n        self.base = base\n\n"
       "    def delay(self, n):\n        return self.base * n\n\n\n"
       "def used(x):\n    return x + 1\n")


class ColdTarget(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="coldtarget_"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self._write("core/policy.py", OLD)
        self._write("core/app.py", "from core.policy import used\nprint(used(1))\n")
        self._write("core/other.py", "def delay(x):\n    return x\n\nprint(delay(2))\n")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)

    def _write(self, path, text):
        f = self.root / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")

    def _reason(self, new):
        self._write("core/policy.py", new)
        return cold_target_reason(self.root, ["core/policy.py"], {"core/policy.py": OLD}.get)

    def test_editing_a_method_of_an_unused_class_is_cold(self):
        why = self._reason(OLD.replace("return self.base * n", "return min(self.base * n, 60)"))
        self.assertTrue(why.startswith("target has no non-test caller: Backoff"), why)

    def test_editing_a_used_function_is_fine(self):
        self.assertEqual(self._reason(OLD.replace("return x + 1", "return int(x) + 1")), "")

    def test_once_something_constructs_the_class_it_is_fine(self):
        self._write("core/app.py", "from core.policy import used, Backoff\nprint(used(1), Backoff(2).delay(3))\n")
        self.assertEqual(self._reason(OLD.replace("return self.base * n", "return min(self.base * n, 60)")), "")

    def test_a_call_the_same_patch_adds_elsewhere_does_not_count(self):
        # Grok's idea 39: c84f0ab's shape, one level up (edit a dead class AND add a call to it in live code)
        app_old = "from core.policy import used\n\n\ndef go():\n    return used(1)\n"
        self._write("core/cli.py", "from core.app import go\nprint(go())\n")
        self._write("core/app.py", "from core.policy import used, Backoff\n\n\ndef go():\n"
                    "    return used(1), Backoff(2).delay(3)\n")
        self._write("core/policy.py", OLD.replace("return self.base * n", "return min(self.base * n, 60)"))
        why = cold_target_reason(self.root, ["core/policy.py", "core/app.py"],
                                 {"core/policy.py": OLD, "core/app.py": app_old}.get)
        self.assertTrue(why.startswith("target has no non-test caller: Backoff"), why)

    def test_a_new_module_calling_the_dead_class_does_not_count(self):
        # Grok's idea 40: the fake caller moved into a file the same patch creates
        self._write("core/policy.py", OLD.replace("return self.base * n", "return min(self.base * n, 60)"))
        self._write("core/backoff_use.py", "from core.policy import Backoff\nBackoff(2).delay(1)\n")
        why = cold_target_reason(self.root, ["core/policy.py", "core/backoff_use.py"], {"core/policy.py": OLD}.get)
        self.assertTrue(why.startswith("target has no non-test caller: Backoff"), why)

    def test_module_level_and_new_file_changes_are_left_to_other_gates(self):
        self.assertEqual(self._reason(OLD + "\nLIMIT = 60\n"), "")
        self._write("core/fresh.py", "def f():\n    return 1\n")
        self.assertEqual(cold_target_reason(self.root, ["core/fresh.py"], {}.get), "", "a new file alone: no target")


if __name__ == "__main__":
    unittest.main()
