"""chaos_evolve pretest: a new test that counts lru_cache hits (cache_info()) without cache_clear() first is
refused before it runs; it passes alone and fails in the full suite (two such flakes merged on 2026-11-27)."""
import unittest
from pathlib import Path

import evolve_guard as R

BAD = '''import unittest
from mod import f


class T(unittest.TestCase):
    def test_hits(self):
        f(1)
        f(1)
        self.assertEqual(f.cache_info().hits, 1)
'''

GOOD = BAD.replace("        f(1)\n        f(1)", "        f.cache_clear()\n        f(1)\n        f(1)")
SETUP = BAD.replace("class T(unittest.TestCase):\n", "class T(unittest.TestCase):\n    def setUp(self):\n"
                    "        f.cache_clear()\n\n")
LATE = BAD.replace("        self.assertEqual", "        info = f.cache_info()\n        f.cache_clear()\n"
                   "        self.assertEqual")


class CacheFlakeRule(unittest.TestCase):
    def test_counting_without_clear_is_refused(self):
        probs = R.cache_count_problems("tests/test_evo_x.py", BAD)
        self.assertEqual(len(probs), 1)
        self.assertIn("test_hits reads cache_info() without calling cache_clear() first", probs[0])
        self.assertTrue(R.cache_count_problems("tests/test_evo_x.py", LATE), "clearing after reading doesn't help")

    def test_clear_first_or_in_setup_is_fine(self):
        self.assertEqual(R.cache_count_problems("tests/test_evo_x.py", GOOD), [])
        self.assertEqual(R.cache_count_problems("tests/test_evo_x.py", SETUP), [])
        self.assertEqual(R.cache_count_problems("tests/test_evo_x.py", "def broken(:\n"), [])
        self.assertEqual(R.cache_count_problems("tests/test_evo_x.py", "import unittest\n"), [])




if __name__ == "__main__":
    unittest.main()
