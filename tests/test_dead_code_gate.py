"""Item 19: SOFTWARE auto-merge needs every new public helper to have a non-test caller."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from evolve_guard import dead_code_reason, dead_new_helpers, new_public_names

BASE_MATH = "def mean(xs):\n    return sum(xs) / len(xs)\n"


class DeadCodeGateTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="deadcode_"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.base = {"core/mathx.py": BASE_MATH, "core/fast.py": "def backend():\n    return 'py'\n",
                     "core/app.py": "from core.mathx import mean\n\nprint(mean([1, 2]))\n"}
        for p, text in self.base.items():
            self._write(p, text)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)

    def _write(self, path, text):
        f = self.root / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")

    def _gate(self, changed):
        return dead_code_reason(self.root, changed, self.base.get)

    def test_dead_helpers_are_blocked_and_named(self):
        self._write("core/mathx.py", BASE_MATH + "\ndef softmax(xs):\n    return xs\n\n\ndef logsumexp(xs):\n    return 0\n")
        self._write("tests/test_mathx.py", "from core.mathx import logsumexp, softmax\nsoftmax([1]); logsumexp([1])\n")
        why = self._gate(["core/mathx.py", "tests/test_mathx.py"])
        self.assertTrue(why.startswith("dead code: new helper(s) with no non-test caller: "), why)
        self.assertIn("softmax", why)
        self.assertIn("logsumexp", why)

    def test_helper_with_existing_non_test_caller_passes(self):
        self._write("core/mathx.py", BASE_MATH + "\ndef softmax(xs):\n    return xs\n")
        self._write("core/app.py", self.base["core/app.py"] + "from core.mathx import softmax\nsoftmax([1])\n")
        self.assertEqual(self._gate(["core/mathx.py", "core/app.py"]), "")

    def test_caller_anywhere_in_repo_counts_even_untouched_new_file(self):
        self._write("core/mathx.py", BASE_MATH + "\ndef softmax(xs):\n    return xs\n")
        self._write("core/other.py", "from core.mathx import softmax\n")   # untracked new file still counts
        self.assertEqual(dead_new_helpers(self.root, ["core/mathx.py"], self.base.get), [])

    def test_private_helper_needs_a_caller_too(self):
        # changed 2026-11-28 (a993dd4: an uncalled _sanitize_labels got through while _names were exempt)
        self._write("core/mathx.py", BASE_MATH + "\ndef _clip(x):\n    return x\n")
        self.assertIn("_clip", self._gate(["core/mathx.py"]))
        self._write("core/mathx.py", BASE_MATH.replace("return sum(xs)", "return _clip(sum(xs))")
                    + "\ndef _clip(x):\n    return x\n")
        self.assertEqual(self._gate(["core/mathx.py"]), "")


    def test_new_public_method_on_existing_class(self):
        old = "class Pool:\n    def get(self):\n        return 1\n"
        new = old + "    def recycle(self):\n        return 2\n    def _drop(self):\n        pass\n"
        self.assertEqual(new_public_names(old, new), ["_drop", "recycle"])
        self._write("core/pool.py", new)
        self.base["core/pool.py"] = old
        self.assertIn("recycle", self._gate(["core/pool.py"]))


if __name__ == "__main__":
    unittest.main()
