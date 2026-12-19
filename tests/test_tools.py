"""The file tools, their guard rails, permissions and /undo."""
from support import TektoCase, tekto


class FileTools(TektoCase):
    def test_edit_needs_a_read_first(self):
        self.write("a.py", "x = 1\n")
        t = self.agent(mode="yolo").tools
        self.assertIn("with read_file before changing it", t.edit_file("a.py", "x = 1", "x = 2"))
        t.read_file("a.py")
        t.edit_file("a.py", "x = 1", "x = 2")
        self.assertEqual((self.proj / "a.py").read_text(), "x = 2\n")

    def test_edit_must_match_exactly_once(self):
        self.write("a.py", "a = 1\na = 1\nb = 2\n")
        t = self.agent(mode="yolo").tools
        t.read_file("a.py")
        self.assertIn("not found", t.edit_file("a.py", "c = 3", "c = 4"))
        self.assertIn("occurs 2 times", t.edit_file("a.py", "a = 1", "a = 9"))
        t.edit_file("a.py", "a = 1", "a = 9", replace_all=True)
        self.assertEqual((self.proj / "a.py").read_text(), "a = 9\na = 9\nb = 2\n")

    def test_changed_on_disk_since_read(self):
        p = self.write("a.py", "x = 1\n")
        t = self.agent(mode="yolo").tools
        t.read_file("a.py")
        p.write_text("x = 5\n")
        import os
        os.utime(p, (p.stat().st_atime, p.stat().st_mtime + 5))
        self.assertIn("changed since you read it", t.edit_file("a.py", "x = 5", "x = 6"))

    def test_overwrite_needs_a_read_but_new_files_dont(self):
        self.write("old.txt", "keep\n")
        t = self.agent(mode="yolo").tools
        self.assertIn("read_file", t.write_file("old.txt", "gone\n"))
        t.write_file("new.txt", "hello\n")
        self.assertEqual((self.proj / "new.txt").read_text(), "hello\n")

    def test_relative_paths_are_in_the_project(self):
        t = self.agent(mode="yolo").tools
        self.assertEqual(t.path("sub/f.txt"), self.proj / "sub/f.txt")


class SafeCommands(TektoCase):
    def test_read_only_commands(self):
        for cmd in ("ls -la", "git status", "git diff HEAD", "grep -rn foo .", "cat a | wc -l"):
            self.assertTrue(tekto.is_safe_command(cmd), cmd)

    def test_commands_that_change_things(self):
        for cmd in ("touch x", "git commit -m x", "echo hi > f", "ls; touch x", "cat $(touch x)", "python3 x.py"):
            self.assertFalse(tekto.is_safe_command(cmd), cmd)


class Permissions(TektoCase):
    def test_denial_with_feedback_goes_to_the_model(self):
        a = self.agent()
        self.model.script[:] = [{"calls": [("write_file", {"path": "f.txt", "content": "x"})]}, {"content": "ok"}]
        self.answer("call it g.txt instead")
        a.turn("make a file")
        self.assertFalse((self.proj / "f.txt").exists())
        self.assertIn("said: call it g.txt instead", self.tool_results(a)[0])

    def test_always_for_a_command_prefix(self):
        a = self.agent()
        self.model.script[:] = [{"calls": [("bash", {"command": "touch one"})]},
                                {"calls": [("bash", {"command": "touch two"})]}, {"content": "ok"}]
        self.answer("a")                     # only one question: the second touch is allowed already
        a.turn("touch two files")
        self.assertTrue((self.proj / "one").exists() and (self.proj / "two").exists())

    def test_print_mode_denies_without_yolo(self):
        a = self.agent(interactive=False)
        self.model.script[:] = [{"calls": [("bash", {"command": "touch x"})]}, {"content": "ok"}]
        a.turn("touch x")
        self.assertFalse((self.proj / "x").exists())
        self.assertIn("print mode", self.tool_results(a)[0])

    def test_unknown_tool_lists_the_real_ones(self):
        a = self.agent()
        self.model.script[:] = [{"calls": [("delete_everything", {})]}, {"content": "ok"}]
        a.turn("go")
        self.assertIn("no tool named delete_everything", self.tool_results(a)[0])
        self.assertIn("read_file", self.tool_results(a)[0])


class Undo(TektoCase):
    def test_undo_reverts_the_last_turn(self):
        self.write("a.txt", "one\n")
        a = self.agent(mode="yolo", check=False)
        self.model.script[:] = [{"calls": [("read_file", {"path": "a.txt"})]},
                                {"calls": [("edit_file", {"path": "a.txt", "old_string": "one", "new_string": "two"})]},
                                {"calls": [("write_file", {"path": "b.txt", "content": "new\n"})]},
                                {"content": "done"}]
        a.turn("change things")
        self.assertEqual((self.proj / "a.txt").read_text(), "two\n")
        a.undo()
        self.assertEqual((self.proj / "a.txt").read_text(), "one\n")
        self.assertFalse((self.proj / "b.txt").exists())
        self.assertTrue(any("undid" in str(m.get("content")) for m in a.messages[-2:]))
