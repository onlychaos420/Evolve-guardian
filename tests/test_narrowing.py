"""chaos_evolve evidence (Grok's idea 22, after cf25385): when the new tests "fail on the old code" only because the
old code did NOT raise (assertRaises -> "X not raised"), the change narrows working behaviour; it is not a proven
fix, so it goes to review instead of auto-merge."""
import unittest
from pathlib import Path

import evolve_guard as R

ONE = ("F\n" + "=" * 70 + "\nFAIL: test_x (tests.test_evo_t.T.test_x)\n" + "-" * 70 +
       "\nTraceback (most recent call last):\n  File \"t.py\", line 9, in test_x\n"
       "AssertionError: SystemExit not raised\n\n" + "-" * 70 + "\nRan 1 test in 0.001s\n\nFAILED (failures=1)\n")


class Narrowing(unittest.TestCase):
    def test_only_not_raised_failures_are_a_narrowing(self):
        why = R.narrowing_reason(ONE)
        self.assertIn("narrowing", why)
        self.assertIn("SystemExit not raised", why)
        two = ONE.replace("FAILED (failures=1)", "FAILED (failures=1, errors=1)") + \
            "AssertionError: ValueError not raised\n"
        self.assertIn("narrowing", R.narrowing_reason(two))

    def test_a_real_failure_on_old_code_is_not(self):
        self.assertEqual(R.narrowing_reason(ONE.replace("SystemExit not raised", "1 != 2")), "")
        self.assertEqual(R.narrowing_reason(ONE.replace("failures=1", "failures=2")), "",
                         "one 'not raised' plus another real failure: a real fix")
        self.assertEqual(R.narrowing_reason(ONE.replace("FAILED (failures=1)", "FAILED (errors=1)")
                                            .replace("AssertionError: SystemExit not raised",
                                                     "ImportError: cannot import name 'x'")), "")
        self.assertEqual(R.narrowing_reason("OK\n"), "")
        self.assertEqual(R.narrowing_reason(""), "")



if __name__ == "__main__":
    unittest.main()
