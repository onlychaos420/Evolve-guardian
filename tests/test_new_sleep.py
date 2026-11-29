"""Evolve review reason (Grok's idea 46): a patch that adds a sleep to non-test code goes to review, since no other
gate measures latency (f07bb9f slept for an uncapped Retry-After on every 429 before skipping the model anyway)."""
import unittest

import evolve_guard as R

BASE = {"core/client.py": "async def call():\n    resp = await post()\n    return resp\n"}


def patch(new_lines):
    return [R.Edit("patch", "core/client.py", "    return resp", new_lines + "\n    return resp")]


class NewSleep(unittest.TestCase):
    def test_added_sleeps_are_flagged(self):
        for line in ["    await asyncio.sleep(wait)", "    time.sleep(2)", "    sleep(1)"]:
            why = R.new_sleep_reason(BASE, patch(line))
            self.assertTrue(why.startswith("adds a sleep: core/client.py:3"), (line, why))

    def test_tests_comments_and_lookalikes_are_not(self):
        self.assertEqual(R.new_sleep_reason(BASE, patch("    # we could asyncio.sleep(1) here")), "")
        self.assertEqual(R.new_sleep_reason(BASE, patch("    self.no_sleep(1)")), "")
        self.assertEqual(R.new_sleep_reason(BASE, patch("    resp.sleep_hint = 1")), "")
        self.assertEqual(R.new_sleep_reason({}, [R.Edit("write", "tests/test_evo_x.py",
                                                        content="import time\ntime.sleep(1)\n")]), "")

    def test_an_existing_sleep_is_not_new(self):
        base = {"core/client.py": "def call():\n    time.sleep(1)\n    return 1\n"}
        e = [R.Edit("patch", "core/client.py", "    return 1", "    return 2")]
        self.assertEqual(R.new_sleep_reason(base, e), "")



class TestOnly(unittest.TestCase):
    """Grok's idea 56: added non-test code that says it's for testing goes to review (fc3f029)."""
    BASE = {"core/u.py": "class U:\n    def a(self):\n        return 1\n"}

    def _why(self, added):
        return R.test_only_reason(self.BASE, [R.Edit("patch", "core/u.py", "        return 1",
                                                     "        return 1\n" + added)])

    def test_admissions_are_flagged(self):
        for c in ['    def reset(self):\n        """Clear counters (for testing)."""', "    # test-only hook",
                  "    # only used by tests", "    # used in tests only",
                  "    # Allow injection of a timestamp (float) for deterministic testing.",
                  "    # Append the timestamp so callers can verify deterministic timing."]:
            self.assertTrue(self._why(c).startswith("test-only code: core/u.py:"), c)

    def test_lookalikes_and_test_files_are_not(self):
        for c in ["    # contest for best model", "    # retest after failure", "    # the latest results"]:
            self.assertEqual(self._why(c), "", c)
        self.assertEqual(R.test_only_reason({}, [R.Edit("write", "tests/test_evo_x.py",
                                                        content="# for testing\n")]), "")


if __name__ == "__main__":
    unittest.main()
