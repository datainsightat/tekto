"""Plan mode (no changes until the plan is approved) and subagents (the task tool)."""
from support import TektoCase, tekto


class PlanMode(TektoCase):
    def test_edits_are_refused_until_the_plan_is_approved(self):
        self.write("app.py", "x = 1\n")
        a = self.agent(mode="yolo", plan=True, check=False)
        self.model.script[:] = [
            {"calls": [("read_file", {"path": "app.py"})]},
            {"calls": [("edit_file", {"path": "app.py", "old_string": "x = 1", "new_string": "x = 2"})]},
            {"calls": [("present_plan", {"plan": "1. set x to 2"})]},
            {"calls": [("edit_file", {"path": "app.py", "old_string": "x = 1", "new_string": "x = 2"})]},
            {"content": "done"}]
        self.answer("y")                                    # approve the plan
        a.turn("set x to 2")
        self.assertIn(tekto.PLAN_NOTE.strip()[:30], self.model.log[0]["messages"][-1]["content"])
        self.assertIn("plan mode is on", self.model.last(2)["content"])
        self.assertFalse(a.plan)
        self.assertEqual((self.proj / "app.py").read_text(), "x = 2\n")

    def test_feedback_keeps_plan_mode_on(self):
        a = self.agent(mode="yolo", plan=True)
        self.model.script[:] = [{"calls": [("present_plan", {"plan": "1. rewrite everything"})]}, {"content": "ok"}]
        self.answer("smaller steps please")
        a.turn("plan it")
        self.assertTrue(a.plan)
        self.assertIn("smaller steps please", self.model.last(1)["content"])

    def test_commands_ask_even_in_yolo(self):
        a = self.agent(mode="yolo", plan=True)
        self.model.script[:] = [{"calls": [("bash", {"command": "touch x"})]},
                                {"calls": [("bash", {"command": "ls"})]}, {"content": "ok"}]
        self.answer("n")                                    # only touch asks; ls is read-only
        a.turn("look around")
        self.assertFalse((self.proj / "x").exists())
        self.assertEqual(len(self.answers.asked), 1)

    def test_tool_list_stays_the_same(self):
        """Plan mode must not change the tools sent: that would throw away the server's prompt cache."""
        for plan in (True, False):
            self.model.script[:] = [{"content": "hi"}]
            self.agent(plan=plan).turn("hello")
        self.assertEqual(self.model.log[0]["tools"], self.model.log[1]["tools"])


class Subagents(TektoCase):
    def test_subagent_reads_and_reports(self):
        self.write("app.py", "def parse(x):\n    return x\n")
        a = self.agent(mode="yolo")
        self.model.script[:] = [
            {"calls": [("task", {"description": "find parse", "prompt": "Where is parse defined?"})]},
            {"calls": [("grep", {"pattern": "def parse", "mode": "content"})]},     # the subagent
            {"calls": [("edit_file", {"path": "app.py", "old_string": "x", "new_string": "y"})]},  # not its tool
            {"content": "parse is defined at app.py:1."},                          # its report
            {"content": "Found it."}]
        a.turn("where is parse?")
        sub = self.model.log[1]
        self.assertTrue(sub["messages"][0]["content"].startswith("You are a research helper"))
        self.assertNotIn("edit_file", self.model.tools(1))
        self.assertNotIn("write_file", self.model.tools(1))
        self.assertNotIn("task", self.model.tools(1))
        self.assertIn("no tool named edit_file", self.model.last(3)["content"])
        self.assertIn("app.py:1", self.model.last(4)["content"])             # the report reaches the parent
        self.assertEqual((self.proj / "app.py").read_text(), "def parse(x):\n    return x\n")
        # the parent's conversation gets the report, not the subagent's steps
        self.assertEqual(len(self.tool_results(a)), 1)
