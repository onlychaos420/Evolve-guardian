"""chaos_evolve pretest: stub code is refused before it runs (2026-11-27, 67dde4f: an HTTPPool.acquire that said "in
a real implementation ... we simulate the logic" and returned a fake dict). Only added lines in non-test .py files
count; NotImplementedError stays allowed in abstract methods and Protocol/ABC classes."""
import unittest
from pathlib import Path

import evolve_guard as R

E = R.Edit
BASE = {"core/a.py": "def f():\n    return 1\n"}


class PlaceholderRule(unittest.TestCase):
    def test_placeholder_wording_is_refused(self):
        for text in ["# In a real implementation this would manage a pool", "# we simulate the logic here",
                     "# TODO: implement retries", "# placeholder until the API exists", "# for now we just return"]:
            probs = R.placeholder_problems(BASE, [E("patch", "core/a.py", "    return 1", f"    {text}\n    return 1")])
            self.assertEqual(len(probs), 1, text)
            self.assertIn("core/a.py:2: placeholder wording", probs[0])

    def test_stub_raise_is_refused_but_abstract_is_fine(self):
        probs = R.placeholder_problems(BASE, [E("patch", "core/a.py", "    return 1", "    raise NotImplementedError")])
        self.assertEqual(probs, ["core/a.py:2: f raises NotImplementedError (a stub); write the real behaviour"])
        ok = ("from abc import ABC, abstractmethod\nfrom typing import Protocol\n\n\nclass B(ABC):\n"
              "    @abstractmethod\n    def g(self):\n        raise NotImplementedError\n\n\nclass P(Protocol):\n"
              "    def h(self):\n        raise NotImplementedError()\n")
        self.assertEqual(R.placeholder_problems(BASE, [E("write", "core/b.py", content=ok)]), [])

    def test_tests_old_wording_and_plain_words_are_fine(self):
        self.assertEqual(R.placeholder_problems(BASE, [E("write", "tests/test_evo_x.py",
                                                         content="# placeholder\n")]), [])
        self.assertEqual(R.placeholder_problems({"core/c.py": "X = 1  # placeholder\n"},
                                                [E("patch", "core/c.py", "X = 1", "X = 2")]), [])
        self.assertEqual(R.placeholder_problems({"core/c.py": "X = 1\n"},
                                                [E("patch", "core/c.py", "X = 1", "X = 1  # placeholders list")]), [])
        self.assertEqual(R.placeholder_problems({"core/c.py": "X = 1\n"},
                                                [E("patch", "core/c.py", "X = 1", "X = 2  # simulate a slow disk")]), [])
        for code in ['placeholder = cfg.get("studio_token", "")', 'if token != placeholder:',
                     'msg = "a non-placeholder token"']:   # real code named placeholder (Grok's nit, 18:05)
            self.assertEqual(R.placeholder_problems({"core/c.py": "X = 1\n"},
                                                    [E("patch", "core/c.py", "X = 1", code)]), [], code)



if __name__ == "__main__":
    unittest.main()
