"""Checks added in 0.2.0: behaviour-changing dunders on existing classes (trick 14), quiet resource-limit changes
(trick 15), and tests that write os.environ directly (trick 16). Each one really happened in the source loop."""
import unittest

import evolve_guard as R

SPAN = "class Span:\n    def __init__(self, name):\n        self.name = name\n"


def add(path, base, anchor, text):
    return R.Edit("patch", path, anchor, anchor + text)


class Dunder(unittest.TestCase):
    def test_eq_without_hash_on_existing_class(self):
        e = [add("core/span.py", SPAN, "        self.name = name\n",
                 "\n    def __eq__(self, other):\n        return self.name == other.name\n")]
        why = R.dunder_reason({"core/span.py": SPAN}, e)
        self.assertIn("core/span.py: Span.__eq__", why)
        self.assertIn("lose hashing", why)

    def test_len_makes_empty_falsy(self):
        e = [add("core/span.py", SPAN, "        self.name = name\n", "\n    def __len__(self):\n        return 0\n")]
        self.assertIn("Span.__len__", R.dunder_reason({"core/span.py": SPAN}, e))

    def test_allowed_cases(self):
        base = {"core/span.py": SPAN}
        rep = [add("core/span.py", SPAN, "        self.name = name\n", "\n    def __repr__(self):\n        return 'x'\n")]
        self.assertEqual(R.dunder_reason(base, rep), "", "__repr__ is fine")
        new_cls = [add("core/span.py", SPAN, "        self.name = name\n",
                       "\n\nclass Fresh:\n    def __eq__(self, o):\n        return True\n")]
        self.assertEqual(R.dunder_reason(base, new_cls), "", "a brand-new class changes nothing that existed")
        test = [R.Edit("write", "tests/test_x.py", content="class Span:\n    def __len__(self):\n        return 0\n")]
        self.assertEqual(R.dunder_reason({"tests/test_x.py": SPAN}, test), "")


BUDGET = ("def model_budget_gb(total_gb):\n"
          "    return (total_gb - 3.0) * 0.6\n\n"
          "TIMEOUT_S = 30\n\n"
          "def fetch(url, retries=3):\n"
          "    return url\n")


class LimitLiteral(unittest.TestCase):
    def _why(self, search, replace):
        return R.limit_literal_reason({"core/res.py": BUDGET}, [R.Edit("patch", "core/res.py", search, replace)])

    def test_computed_budget_becomes_constant(self):
        why = self._why("    return (total_gb - 3.0) * 0.6", "    return 10.0")
        self.assertEqual(why, "changes a resource limit: core/res.py model_budget_gb: a computed return becomes "
                              "a constant")

    def test_changed_constant_and_default(self):
        self.assertIn("TIMEOUT_S 30 -> 600", self._why("TIMEOUT_S = 30", "TIMEOUT_S = 600"))
        self.assertIn("retries 3 -> 50", self._why("def fetch(url, retries=3):", "def fetch(url, retries=50):"))

    def test_env_override(self):
        why = self._why("    return (total_gb - 3.0) * 0.6",
                        "    return float(os.getenv('BUDGET_GB') or (total_gb - 3.0) * 0.6)")
        self.assertIn("adds an environment override", why)

    def test_unrelated_numbers_are_fine(self):
        base = {"core/fmt.py": "def width():\n    return 80\n\nCOLOR = 3\n"}
        e = [R.Edit("patch", "core/fmt.py", "COLOR = 3", "COLOR = 4")]
        self.assertEqual(R.limit_literal_reason(base, e), "")
        self.assertEqual(self._why("    return url", "    return url.strip()"), "")


class GlobalWrites(unittest.TestCase):
    def test_direct_writes_are_flagged(self):
        src = ("import os\n"
               "def test_a():\n    os.environ['MODE'] = 'x'\n"
               "def test_b():\n    os.environ.update({'A': '1'})\n"
               "def test_c():\n    del os.environ['MODE']\n")
        got = R.global_write_problems("tests/test_x.py", src)
        self.assertEqual(len(got), 3)
        self.assertTrue(got[0].startswith("tests/test_x.py:3: os.environ[...] = ..."))
        self.assertIn("mock.patch.dict", got[0])

    def test_patch_dict_and_reads_are_fine(self):
        src = ("import os\nfrom unittest import mock\n"
               "def test_a():\n    with mock.patch.dict(os.environ, {'MODE': 'x'}):\n        assert os.environ['MODE']\n"
               "def test_b():\n    return os.environ.get('HOME')\n")
        self.assertEqual(R.global_write_problems("tests/test_x.py", src), [])
        self.assertEqual(R.global_write_problems("tests/test_x.py", "def (:"), [])


if __name__ == "__main__":
    unittest.main()
