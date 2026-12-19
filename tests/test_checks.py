"""Checks after edits: syntax checks, configured checks, only new problems reported."""
import shutil
import unittest
from pathlib import Path

from support import TektoCase, tekto


class SyntaxChecks(unittest.TestCase):
    def test_broken_files(self):
        for text, name in [("x = (", "a.py"), ("{bad", "a.json"), ("if then fi", "a.sh")]:
            self.assertTrue(tekto.syntax_error(text, Path(name)), name)

    def test_good_and_unknown_files(self):
        for text, name in [("ok = 1\n", "a.py"), ('{"a": 1}', "a.json"), ("echo hi\n", "a.sh"), ("((", "a.txt")]:
            self.assertIsNone(tekto.syntax_error(text, Path(name)), name)

    def test_toml(self):
        import sys
        if sys.version_info < (3, 11):
            self.skipTest("tomllib needs Python 3.11")
        self.assertTrue(tekto.syntax_error("a = = 1", Path("a.toml")))
        self.assertIsNone(tekto.syntax_error("a = 1", Path("a.toml")))

    @unittest.skipUnless(shutil.which("node"), "no node")
    def test_javascript(self):
        import subprocess
        if subprocess.run(["node", "-e", ""], capture_output=True).returncode:
            self.skipTest("node is installed but does not run")
        self.assertTrue(tekto.syntax_error("let x = ;", Path("a.js")))
        self.assertIsNone(tekto.syntax_error("let x = 1;", Path("a.js")))

    def test_problem_key_ignores_line_numbers(self):
        self.assertEqual(tekto.problem_key("a.py:12:3: E1 bad"), tekto.problem_key("a.py:14:3: E1 bad"))
        self.assertNotEqual(tekto.problem_key("a.py:12: E1 bad"), tekto.problem_key("a.py:12: E2 worse"))


class ConfiguredChecks(TektoCase):
    def test_load_and_match(self):
        self.settings({"checks": [{"files": "*.py", "run": "ruff check {file}"},
                                  {"files": ["src/*.ts", "*.tsx"], "run": "npx tsc", "timeout": 120},
                                  {"run": ""}]})
        checks = tekto.load_checks(self.proj)
        self.assertEqual([c["run"] for c in checks], ["ruff check {file}", "npx tsc"])
        self.assertEqual(checks[1]["timeout"], 120)
        self.assertTrue(tekto.check_matches(checks[0], "deep/dir/x.py"))
        self.assertTrue(tekto.check_matches(checks[1], "src/a.ts"))
        self.assertFalse(tekto.check_matches(checks[1], "lib/a.ts"))

    def test_only_new_problems_reach_the_model(self):
        self.settings({"checks": [{"files": "*.py", "run": "! grep -n TODO {file}"}]})
        self.write("app.py", "def f(x):\n    # TODO old\n    return x\n")
        a = self.agent(mode="yolo")
        self.model.script[:] = [
            {"calls": [("read_file", {"path": "app.py"})]},
            # adds a new TODO and breaks the syntax
            {"calls": [("edit_file", {"path": "app.py", "old_string": "    return x\n",
                                      "new_string": "    # TODO new\n    return (x\n"})]},
            # fixes both
            {"calls": [("edit_file", {"path": "app.py", "old_string": "    # TODO new\n    return (x\n",
                                      "new_string": "    return x + 1\n"})]},
            {"content": "done"}]
        a.turn("make f add one")
        broken, fixed = self.model.last(2)["content"], self.model.last(3)["content"]
        self.assertIn("no longer parses", broken)
        self.assertIn("TODO new", broken)
        self.assertNotIn("TODO old", broken)            # was there before the turn
        self.assertNotIn("found new problems", fixed)

    def test_checks_off(self):
        self.write("a.py", "ok = 1\n")
        a = self.agent(mode="yolo", check=False)
        self.model.script[:] = [{"calls": [("read_file", {"path": "a.py"})]},
                                {"calls": [("edit_file", {"path": "a.py", "old_string": "ok = 1", "new_string": "ok = ("})]},
                                {"content": "done"}]
        a.turn("break it")
        self.assertNotIn("no longer parses", self.model.last(2)["content"])
