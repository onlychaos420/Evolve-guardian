"""Evolve review reason (Grok's idea 66): a new optional parameter on an existing function that no real code passes
by name is a branch nothing can reach (38bea30's `labels=None`). Passing it along between two functions that both
gained it doesn't count; a real caller passing it, or a **kwargs call, does."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from evolve_guard import dead_param_reason

OLD = ("def check(prompt, answer):\n    return inner(prompt)\n\n\n"
       "def inner(prompt):\n    return prompt\n")
NEW = ("def check(prompt, answer, labels=None):\n    return inner(prompt, labels=labels)\n\n\n"
       "def inner(prompt, labels=None):\n    if labels:\n        return labels\n    return prompt\n")


class DeadParam(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="deadparam_"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self._w("core/trap.py", NEW)
        self._w("core/app.py", "from core.trap import check\ncheck('p', 'a')\n")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)

    def _w(self, f, text):
        (self.root / f).parent.mkdir(parents=True, exist_ok=True)
        (self.root / f).write_text(text, encoding="utf-8")

    def _why(self):
        return dead_param_reason(self.root, ["core/trap.py"], {"core/trap.py": OLD}.get)

    def test_a_parameter_only_passed_along_is_dead(self):
        why = self._why()
        self.assertTrue(why.startswith("dead parameter: no real caller passes"), why)
        self.assertIn("check(labels=)", why)

    def test_a_real_caller_passing_it_is_fine(self):
        self._w("core/app.py", "from core.trap import check\ncheck('p', 'a', labels=['x'])\n")
        self.assertEqual(self._why(), "")

    def test_a_kwargs_call_counts_as_passing_it(self):
        self._w("core/app.py", "from core.trap import check\nopts = {}\ncheck('p', 'a', **opts)\n")
        self.assertEqual(self._why(), "")

    def test_no_new_parameters_is_quiet(self):
        self._w("core/trap.py", OLD.replace("return prompt", "return prompt.strip()"))
        self.assertEqual(self._why(), "")

    def test_a_new_init_parameter_is_searched_by_class_name(self):
        # 130733e: TTSConversionError(message, cause=None); no raise passes cause= (found by Grok)
        old = "class TTSError(Exception):\n    def __init__(self, message):\n        super().__init__(message)\n"
        new = ("class TTSError(Exception):\n    def __init__(self, message, cause=None):\n"
               "        super().__init__(message)\n        self.cause = cause\n")
        self._w("core/tts.py", new)
        self._w("core/speak.py", "from core.tts import TTSError\nraise TTSError('x')\n")
        why = dead_param_reason(self.root, ["core/tts.py"], {"core/tts.py": old}.get)
        self.assertIn("TTSError(cause=)", why)
        self._w("core/speak.py", "from core.tts import TTSError\nraise TTSError('x', cause=OSError())\n")
        self.assertEqual(dead_param_reason(self.root, ["core/tts.py"], {"core/tts.py": old}.get), "")


if __name__ == "__main__":
    unittest.main()
