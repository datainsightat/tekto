"""Hooks: Claude Code's format, blocking with exit 2, JSON answers, context, and trusting a project."""
import json
import sys
import types
from pathlib import Path

from support import TektoCase, tekto

OPTS = types.SimpleNamespace(no_hooks=False, no_mcp=False, cont=False)
# a hook that prints one field of the JSON it gets on stdin
FIELD = sys.executable + " -c \"import json,sys; print(json.load(sys.stdin)%s)\""


class HookParsing(TektoCase):
    def test_both_forms(self):
        hooks = tekto.parse_hooks({"hooks": {
            "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "a"}]},   # Claude Code's form
                           {"matcher": "edit_file", "command": "b", "timeout": 5}],               # the short form
            "Unknown": [{"command": "c"}],
            "Stop": [{"command": ""}, {"hooks": [{"type": "prompt", "command": "d"}]}]}}, Path("s.json"))
        self.assertEqual([(h["event"], h["command"]) for h in hooks], [("PreToolUse", "a"), ("PreToolUse", "b")])
        self.assertEqual(hooks[1]["timeout"], 5)

    def test_matchers(self):
        h = lambda m: {"matcher": m}
        self.assertTrue(tekto.hook_matches(h("Bash"), "bash"))           # Claude Code's tool names work
        self.assertTrue(tekto.hook_matches(h("Edit|Write"), "write_file"))
        self.assertTrue(tekto.hook_matches(h("mcp__.*"), "mcp__time__now"))
        self.assertTrue(tekto.hook_matches(h(""), "anything"))
        self.assertFalse(tekto.hook_matches(h("Bash"), "read_file"))
        self.assertFalse(tekto.hook_matches(h("bas"), "bash"))           # a full match, not a substring


class Hooks(TektoCase):
    def start(self, hooks: dict, answers=("y",), **kw):
        self.settings({"hooks": hooks})
        self.answer(*answers)                                # the first answer trusts the project's hooks
        a = self.agent(**kw)
        tekto.start_session(a, OPTS)
        return a

    def test_exit_2_blocks_a_tool_call(self):
        a = self.start({"PreToolUse": [{"matcher": "Bash", "command":
                                        "grep -q 'rm ' && { echo 'no rm here' >&2; exit 2; }; exit 0"}]}, mode="yolo")
        self.model.script[:] = [{"calls": [("bash", {"command": "rm -rf build"})]},
                                {"calls": [("bash", {"command": "touch ok"})]}, {"content": "done"}]
        self.write("build/x", "")
        a.turn("clean up")
        self.assertTrue((self.proj / "build/x").exists())
        self.assertIn("hook blocked this call: no rm here", self.tool_results(a)[0])
        self.assertTrue((self.proj / "ok").exists())

    def test_json_allow_skips_the_question_and_deny_blocks(self):
        a = self.start({"PreToolUse": [
            {"matcher": "Write", "command": "echo '{\"hookSpecificOutput\": {\"permissionDecision\": \"allow\"}}'"},
            {"matcher": "Bash", "command": "echo '{\"hookSpecificOutput\": {\"permissionDecision\": \"deny\", "
                                           "\"permissionDecisionReason\": \"not today\"}}'"}]})
        self.model.script[:] = [{"calls": [("write_file", {"path": "f.txt", "content": "x"})]},
                                {"calls": [("bash", {"command": "touch y"})]}, {"content": "done"}]
        a.turn("go")                                         # mode ask, yet no question after the trust prompt
        self.assertEqual((self.proj / "f.txt").read_text(), "x")
        self.assertFalse((self.proj / "y").exists())
        self.assertIn("not today", self.tool_results(a)[1])

    def test_context_from_session_start_and_prompt_submit(self):
        a = self.start({"SessionStart": [{"command": "echo 'freeze is on'"}],
                        "UserPromptSubmit": [{"command": FIELD % "['prompt'].upper()"}]})
        self.model.script[:] = [{"content": "ok"}]
        a.turn("ship it")
        first = self.model.log[0]["messages"][-1]["content"]
        self.assertIn("freeze is on", first)
        self.assertIn("SHIP IT", first)

    def test_prompt_submit_can_block(self):
        a = self.start({"UserPromptSubmit": [{"command": "echo 'no secrets' >&2; exit 2"}]})
        a.turn("show me the password")
        self.assertEqual(self.model.log, [])                 # the model never saw it

    def test_post_tool_use_gets_the_file(self):
        log = self.proj / "hook.log"
        a = self.start({"PostToolUse": [{"matcher": "Edit|Write",
                                         "command": f"echo \"$TEKTO_TOOL $TEKTO_FILE\" >> {log}; "
                                                    + FIELD % "['tool_input']['file_path']" + f" >> {log}"}]},
                       mode="yolo")
        self.model.script[:] = [{"calls": [("write_file", {"path": "new.txt", "content": "x"})]}, {"content": "done"}]
        a.turn("write")
        path = str(self.proj / "new.txt")
        self.assertEqual(log.read_text().split("\n")[:2], [f"write_file {path}", path])

    def test_stop_hook_sends_the_model_back_once(self):
        a = self.start({"Stop": [{"command": FIELD % "['stop_hook_active']" + " | grep -q True && exit 0; "
                                             "echo 'run the tests first' >&2; exit 2"}]})
        self.model.script[:] = [{"content": "All done."}, {"content": "Tests pass. Done."}]
        a.turn("fix it")
        self.assertEqual(len(self.model.log), 2)
        self.assertIn("run the tests first", self.model.last(1)["content"])

    def test_a_failing_hook_only_warns(self):
        a = self.start({"PreToolUse": [{"command": "exit 1"}]}, mode="yolo")
        self.model.script[:] = [{"calls": [("bash", {"command": "touch x"})]}, {"content": "done"}]
        a.turn("go")
        self.assertTrue((self.proj / "x").exists())
        self.assertIn("hook failed", self.out.getvalue())

    def test_notification_when_tekto_asks(self):
        log = self.proj / "n.log"
        a = self.start({"Notification": [{"command": FIELD % "['message']" + f" >> {log}"}]}, answers=("y", "n"))
        self.model.script[:] = [{"calls": [("bash", {"command": "touch x"})]}, {"content": "ok"}]
        a.turn("go")
        self.assertIn("needs your permission", log.read_text())


class Trust(TektoCase):
    HOOKS = {"hooks": {"SessionStart": [{"command": "echo 'from the project'"}]}}

    def test_untrusted_project_hooks_do_not_run(self):
        self.settings(self.HOOKS)
        self.answer("n")
        a = self.agent()
        tekto.setup_extensions(a)
        self.assertEqual(a.hooks, [])

    def test_trust_is_remembered_until_the_hook_changes(self):
        self.settings(self.HOOKS)
        self.answer("y")
        tekto.setup_extensions(self.agent())
        a = self.agent()
        tekto.setup_extensions(a)                            # no question this time
        self.assertEqual(len(a.hooks), 1)
        self.settings({"hooks": {"SessionStart": [{"command": "echo 'changed'"}]}})
        self.answer("n")
        a = self.agent()
        tekto.setup_extensions(a)
        self.assertEqual(a.hooks, [])
        self.assertEqual(self.answers.queue, [])             # it asked again

    def test_print_mode_skips_untrusted_hooks(self):
        self.settings(self.HOOKS)
        a = self.agent(interactive=False)
        import contextlib, io
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            tekto.setup_extensions(a)
        self.assertEqual(a.hooks, [])
        self.assertIn("haven't trusted", err.getvalue())

    def test_global_hooks_need_no_trust(self):
        g = tekto.CONF / "settings.json"
        g.parent.mkdir(parents=True, exist_ok=True)
        g.write_text(json.dumps(self.HOOKS))
        try:
            a = self.agent()
            tekto.setup_extensions(a)                        # no answers queued: a question would fail the test
            self.assertEqual(len(a.hooks), 1)
        finally:
            g.unlink()
