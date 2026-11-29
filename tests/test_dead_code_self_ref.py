"""Dead-code gate (item 19) loophole found by Grok in b8fcf8d: a new helper was "used" by its own docstring, and a
new exception by `raise` inside another new helper of the same patch. Neither counts now; a real caller, even one
in the same file, still does."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from evolve_guard import _code_only, dead_new_helpers

BASE = "class Tree:\n    def size(self):\n        return 1\n"


class SelfReference(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="deadself_"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self._write("core/tree.py", BASE)
        self._write("core/app.py", "from core.tree import Tree\nprint(Tree().size())\n")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)

    def _write(self, path, text):
        f = self.root / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")

    def _dead(self):
        return dead_new_helpers(self.root, ["core/tree.py"], {"core/tree.py": BASE}.get)

    def test_b8fcf8d_shape_is_dead(self):
        self._write("core/tree.py", "class DepthExceeded(Exception):\n    pass\n\n\n" + BASE +
                    "\n    def traverse(self):\n        \"\"\"Iteratively traverse the tree.\"\"\"\n"
                    "        if self.size() > 9:\n            raise DepthExceeded()\n        return []\n")
        self.assertEqual(sorted(self._dead()), ["DepthExceeded", "traverse"])

    def test_comments_strings_and_all_dont_count(self):
        self._write("core/tree.py", BASE + "\n\ndef helper():\n    return 2\n")
        self._write("core/other.py", "# helper is nice\n__all__ = ['helper']\nPROMPT = 'call helper()'\n")
        self.assertEqual(self._dead(), ["helper"])

    def test_a_real_caller_still_counts_even_in_the_same_file(self):
        self._write("core/tree.py", BASE.replace("return 1", "return helper()") + "\n\ndef helper():\n    return 2\n")
        self.assertEqual(self._dead(), [], "an existing method now calls it")
        self._write("core/tree.py", BASE + "\n\ndef helper():\n    return 2\n")
        self._write("core/app.py", "from core.tree import helper\nprint(helper())\n")
        self.assertEqual(self._dead(), [])

    def test_an_import_time_call_is_not_a_caller(self):
        self._write("core/tree.py", BASE + "\n\ndef helper(x):\n    return x\n\n\n"
                    "_ = helper({'model': 'dummy'})  # call once on import\nhelper(1)\n")
        self.assertEqual(self._dead(), ["helper"], "e88eaa5's fake caller")
        old_call = BASE + "\nSIZE = len([1, 2])\n"
        self._write("core/tree.py", old_call + "\n\ndef helper(x):\n    return x\n\n\nVALUE = helper(2)\n")
        self.assertEqual(dead_new_helpers(self.root, ["core/tree.py"], {"core/tree.py": old_call}.get), ["helper"])
        self._write("core/tree.py", BASE.replace("return 1", "return helper(3)") + "\n\ndef helper(x):\n    return x\n")
        self.assertEqual(self._dead(), [], "a call inside an existing function is real")

    def test_a_new_method_with_a_common_name_needs_its_own_class(self):
        # Grok's idea 55 (4dc64d1): a new RequestyClient.send() passed because unrelated `.send(` calls exist
        self._write("core/sock.py", "def go(s):\n    s.send(b'x')\n")
        self._write("core/tree.py", BASE + "\n    def send(self, payload):\n        return payload\n")
        self.assertEqual(self._dead(), ["send"], "an unrelated .send( isn't a caller")
        self._write("core/tree.py", BASE.replace("return 1", "return self.send(1)") +
                    "\n    def send(self, payload):\n        return payload\n")
        self.assertEqual(self._dead(), [], "self.send( in its own class is")
        self._write("core/tree.py", BASE + "\n    def send(self, payload):\n        return payload\n")
        self._write("core/app.py", "from core.tree import Tree\nprint(Tree().send(2))\n")
        self.assertEqual(self._dead(), [], "a file that uses the class and calls .send( is")

    def test_a_new_function_with_a_common_name_needs_its_module(self):
        # c082f76: a new chaos_trace.log() passed because `log` is every file's logger variable (found by Grok)
        self._write("core/other.py", "import logging\nlog = logging.getLogger(__name__)\nlog.info('x')\n")
        self._write("core/tree.py", BASE + "\n\ndef log(message):\n    return message\n")
        self.assertEqual(self._dead(), ["log"], "an unrelated `log` variable isn't a caller")
        self._write("core/other.py", "from core.tree import (\n    Tree,\n    log,\n)\nlog('x')\n")
        self.assertEqual(self._dead(), [], "imported by name (even in a multi-line import) is")
        self._write("core/other.py", "from core import tree\ntree.log('x')\n")
        self.assertEqual(self._dead(), [], "used through its module is")

    def test_code_only_blanks_comments_and_strings(self):
        self.assertNotIn("helper", _code_only("x = 1  # helper\ny = 'helper'\nz = \"\"\"helper\n\"\"\"\n"))
        self.assertIn("helper", _code_only("helper()\n"))
        self.assertIn("broken", _code_only("def broken(:\n  'x\n"), "untokenizable text falls back to raw")


if __name__ == "__main__":
    unittest.main()
