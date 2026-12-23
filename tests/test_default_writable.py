"""The built-in start list of a work session in a temporary tree is the whole folder writable (`w  ./`; issue 9, part 5),
because only the copy changes and nothing reaches your folder until you merge. Everything else holds: you review the
list, secret-looking files, .git, hidden names, memory files and a pyvenv.cfg keep their own rules, every read-only list
still wins, hoplon's suggestions to leave big folders out stay, and a profile's "writable": [] gives the old list
(`r  ./`) byte for byte. Your own folder, git here and a writing sub-agent's list are unchanged. Tests use temporary
directories, never the real ~/.config/hoplon.

Run: python3 -m unittest tests.test_default_writable
"""

import os
import shutil
import sys
import tempfile
import types
import unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from fakeapi import FakeAPI, call, reply  # noqa: E402
import test_permissions_save as TPS  # noqa: E402
import test_work_allow as TWA  # noqa: E402
import test_work_setup  # noqa: E402
from test_hoplon import G  # noqa: E402

P = "p.json"
SECRET = test_work_setup.SECRET
NOTHING = {"writable": []}


def lines(text):
    return [ln.split("#")[0].split() for ln in text.splitlines()]


class FolderBase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="hoplon-dw-")
        self.addCleanup(shutil.rmtree, self.root, True)
        for rel, text in {"src/a.py": "print(1)\n", "README": "hi\n", ".env": SECRET, "data/in.csv": "x\n",
                          ".venv/pyvenv.cfg": "", ".venv/lib/x.py": "", "node_modules/m/i.js": "",
                          "keys/notes.txt": SECRET, ".github/ci.yml": "on: push\n", "tool/pyvenv.cfg": "home = /x\n",
                          ".hoplon/memory/m.md": "memo\n", "docs/d.md": "d\n"}.items():
            os.makedirs(os.path.dirname(os.path.join(self.root, rel)), exist_ok=True)
            with open(os.path.join(self.root, rel), "w") as f:
                f.write(text)
        os.makedirs(os.path.join(self.root, ".git"))
        with open(os.path.join(self.root, ".git", "config"), "w") as f:
            f.write("x\n")

    def folder(self, kept=(), work=None):
        return G.Folder(self.root, test_work_setup.Box(), writable=kept,
                        profile=G.parse_work(work, P) if work is not None else None)

    def rules(self, f, mode="scratch"):
        return f.parse(f.text(mode), mode)


class TestTheStartList(FolderBase):
    def test_the_default_list_starts_with_w_dot_slash_and_keeps_every_other_line(self):
        default, old = self.folder().text("scratch"), self.folder(work=NOTHING).text("scratch")
        self.assertEqual(default.splitlines()[0], "w  ./")
        self.assertEqual(old.splitlines()[0], "r  ./")
        self.assertEqual(default.splitlines()[1:], old.splitlines()[1:])            # the "-" and "!" lines, as before
        text = default
        for row in ("-  .venv/", "-  node_modules/"):
            self.assertIn(row, text)
        for row in ("!  .env", "!  keys/notes.txt", "!  .git/", "!  .hoplon/memory/"):
            self.assertIn(row, text)

    def test_writable_empty_gives_the_old_list_byte_for_byte(self):
        self.assertEqual(self.folder(work=NOTHING).text("scratch"), "\n".join([
            "r  ./",
            "-  .venv/  # a virtual environment",
            "-  node_modules/  # dependencies or packages",
            "-  tool/  # a virtual environment",
            "!  .env  # looks secret",
            "!  .git/  # a git folder",
            "!  .hoplon/memory/  # looks secret",
            "!  keys/notes.txt  # looks secret"]) + "\n")

    def test_a_profile_writable_or_a_kept_writable_path_replaces_the_default(self):
        for f in (self.folder(work={"writable": ["src/"]}), self.folder(kept=[("src", True)])):
            self.assertEqual(f.text("scratch").splitlines()[0], "r  ./", f.text("scratch"))
            self.assertEqual([f.mark(x, self.rules(f)) for x in ("src/a.py", "README")], ["w", "r"])
        f = self.folder(work={"writable": ["./"]})
        self.assertEqual(f.text("scratch").splitlines()[0], "w  ./  # your profile")
        f = self.folder(work={"leave_out": ["docs/"], "data": ["data/"], "test": "true"})   # nothing about writable
        self.assertEqual(f.text("scratch").splitlines()[0], "w  ./")
        self.assertIn("-  docs/  # your profile", f.text("scratch"))

    def test_the_read_only_rules_of_the_list_still_win_over_the_default(self):
        f = self.folder()
        rules = f.parse(f.text("scratch") + "r  docs/\nr  README\n", "scratch")
        self.assertEqual([f.mark(x, rules) for x in ("docs/d.md", "README", "src/a.py")], ["r", "r", "w"])

    def test_secret_git_memory_and_big_folders_are_not_writable_under_the_default(self):
        f = self.folder()
        rules = self.rules(f)
        for rel in (".env", "keys/notes.txt", ".git/config", ".hoplon/memory/m.md"):
            self.assertEqual(f.mark(rel, rules), "!", rel)
        self.assertEqual([f.mark(x, rules) for x in (".venv/lib/x.py", "node_modules/m/i.js")], ["-", "-"])
        files, _ = f.chosen(rules)
        for rel in (".env", "keys/notes.txt", ".git/config", ".hoplon/memory/m.md", ".venv/lib/x.py"):
            self.assertNotIn(rel, files)                              # not in the snapshot at all
        # the list can't be edited to make any of them writable
        for rel in (".env", "keys/notes.txt", ".git/config", ".hoplon/memory/m.md"):
            with self.assertRaises(G.HoplonError, msg=rel):
                f.parse(f.text("scratch") + f"w  {rel}\n", "scratch")

    def test_hidden_names_memory_files_and_a_pyvenv_cfg_are_never_made_writable_by_any_rule_of_ours(self):
        for rel in (".github/ci.yml", ".hoplon/memory/m.md", "tool/pyvenv.cfg", ".git/config", ".env", "x/id_rsa"):
            self.assertTrue(G.writable_blocked(rel), rel)             # the gate offers none of them as writable
        for rel in ("src/a.py", "README", "docs/d.md"):
            self.assertIsNone(G.writable_blocked(rel), rel)

    def test_git_here_is_unchanged(self):
        self.assertTrue(self.folder().text("init").startswith("+  ./\n"))
        self.assertEqual(self.folder().text("init"), self.folder(work=NOTHING).text("init"))
        self.assertEqual(self.folder(work={"writable": ["src/"]}).text("init"), self.folder().text("init"))

    def test_a_writing_sub_agents_list_is_unchanged_nothing_writable_unless_the_plan_says_so(self):
        w = G.WriteList([])
        self.assertFalse(w.writable("src/a.py"))
        self.assertEqual(w.writable_paths(), [])
        w = G.WriteList([("w", "src", True)])
        self.assertEqual([w.writable("src/a.py"), w.writable("README")], [True, False])

    def test_the_start_list_is_still_one_you_review(self):
        f = self.folder()
        o = f.offer("scratch")
        self.assertEqual(o["writable"], [""])
        self.assertEqual(o["list"], f.text("scratch"))
        edited = f.text("scratch").replace("w  ./", "r  ./") + "w src/\n"      # you can still take it back
        self.assertEqual(f.offer("scratch", edited)["writable"], ["src"])


class TestTheScreen(TPS.Base):
    def work(self, started):
        scratch = types.SimpleNamespace(writable_paths=lambda: ["./"])
        self.probe.work = types.SimpleNamespace(scratch=scratch, listed=None, home=self.probe.wd,
                                                tree=types.SimpleNamespace(branch="b"), setup={"writable": started})

    def source(self):
        info = G.Gate.permissions_info(self.probe)
        return {x["path"]: x["source"] for x in info["files"][1]["writable_from"]}

    def test_w_dot_slash_says_hoplons_default_unless_something_else_put_it_there(self):
        self.work([""])
        self.assertEqual(self.source(), {"./": "hoplon's default"})
        self.probe.profile.work = G.parse_work({"writable": ["./"]}, P)
        self.assertEqual(self.source(), {"./": "your profile"})
        self.probe.profile.work = G.parse_work(NOTHING, P)                      # nothing by default: you made it w
        self.assertEqual(self.source(), {"./": "the list the session started with"})
        self.probe.profile.work = G.parse_work({"leave_out": ["data/"]}, P)    # no writable key: the default again
        self.assertEqual(self.source(), {"./": "hoplon's default"})
        self.probe.project_marks.append(("src", True, "w"))                    # you kept a path: no default
        self.assertEqual(self.source(), {"./": "the list the session started with"})

    def test_the_screen_and_the_first_question_describe_the_new_default(self):
        info = G.Gate.permissions_info(self.probe)
        self.assertEqual(info["files"][0]["writable_from"], [{"path": "./", "source": "hoplon's default"}])
        self.assertIn("the whole folder is writable", G.Gate.FIRST_ASK_DEFAULTS[1])
        self.assertNotIn("nothing is writable", G.Gate.FIRST_ASK_DEFAULTS[1])


class TestASession(TWA.AllowBase):
    """A session that starts from the default list: the model writes without asking, and the rules that held before
    still hold, to the merge."""

    FILES = {"a.txt": "hi\n", "src/b.txt": "old\n", "locked.txt": "keep\n", ".hoplon/read-only": "locked.txt\n",
             ".hidden": "h\n", ".env": SECRET, "other.txt": "other\n"}

    def run_session(self, turns, steps, between=None):
        root = self.project(self.FILES)
        with FakeAPI(turns) as api:
            g = self.start(api, {})                        # a profile with no writable: hoplon's default
            g.until("hello")
            g.send({"type": "work", "task": "t"})
            err = g.until("error")
            sc = err["setup"]["scratch"]
            self.assertEqual(sc["list"].splitlines()[0], "w  ./")
            self.assertEqual(sc["writable"], [""])
            g.send({"type": "work", "task": "t", "setup": {"mode": "scratch", "list": sc["list"]}})
            self.assertEqual(g.until("work")["state"], "started")
            self.approve(g)
            steps(g)
            ended = self.finish(g)
            if between:
                between(root)
            g.send({"type": "merge", "diff": True})
            diff = g.until("merge")["diff"]
            g.send({"type": "merge"})
            merged = g.until("merge")
            g.close()
        return root, api, ended, diff, merged

    def test_edits_apply_without_asking_and_what_has_its_own_rules_is_refused_or_asks(self):
        turns = [call("propose_work_plan", goal="g", items=["one"]),
                 call("edit_file", path="a.txt", old_text="hi", new_text="ok", reason="r"),          # applies
                 call("write_file", path="new/made.txt", content="made\n", reason="r"),              # applies
                 call("write_file", path="locked.txt", content="no\n", reason="r"),                  # the read-only list
                 call("write_file", path=".git/config", content="x\n", reason="r"),                  # .git
                 call("write_file", path=".hoplon/memory/m.md", content="x\n", reason="r"),          # memory
                 call("write_file", path=".hidden", content="x\n", reason="r"),                      # hidden: asks
                 call("finish_item", n=1, summary="s"), reply("Done.")]
        seen = []

        def steps(g):
            while True:
                ev = g.until("proposal")
                if ev["kind"] == "finish":
                    break
                if not ev.get("auto"):
                    seen.append((ev["kind"], ev.get("path")))
                    self.answer(g, ev, "decline")

        root, api, ended, diff, merged = self.run_session(turns, steps)
        self.assertEqual(seen, [("write", ".hidden")])                      # the only card: its own rule, as before
        told = self.tool_replies(api)
        self.assertTrue(any("locked.txt" in t and "read-only" in t.lower() for t in told), told)
        self.assertTrue(any("nothing under .git can be written" in t for t in told), told)
        self.assertTrue(any("memory files" in t for t in told), told)
        self.assertEqual(sorted(rel for _, rel in merged["copied"]), ["a.txt", "new/made.txt"])
        with open(os.path.join(root, "a.txt")) as f:
            self.assertEqual(f.read(), "ok\n")                              # merged, and only by the merge
        for rel, text in (("locked.txt", "keep\n"), (".hidden", "h\n")):
            with open(os.path.join(root, rel)) as f:
                self.assertEqual(f.read(), text, rel)
        self.assertFalse(os.path.exists(os.path.join(root, ".git")))

    def test_nothing_reaches_the_folder_before_the_merge(self):
        turns = [call("propose_work_plan", goal="g", items=["one"]),
                 call("edit_file", path="a.txt", old_text="hi", new_text="ok", reason="r"),
                 call("finish_item", n=1, summary="s"), reply("Done.")]
        seen = []

        def steps(g):
            while g.until("proposal")["kind"] != "finish":
                pass

        def before_merge(root):
            with open(os.path.join(root, "a.txt")) as f:
                seen.append(f.read())

        self.run_session(turns, steps, before_merge)
        self.assertEqual(seen, ["hi\n"])

    def test_a_file_that_went_on_a_read_only_list_after_the_work_is_not_copied_and_the_tree_is_kept(self):
        turns = [call("propose_work_plan", goal="g", items=["one"]),
                 call("edit_file", path="a.txt", old_text="hi", new_text="ok", reason="r"),
                 call("edit_file", path="src/b.txt", old_text="old", new_text="new", reason="r"),
                 call("finish_item", n=1, summary="s"), reply("Done.")]

        def steps(g):
            while g.until("proposal")["kind"] != "finish":
                pass

        def protect(root):
            with open(os.path.join(root, ".hoplon", "read-only"), "a") as f:
                f.write("src/b.txt\n")

        root, _, _, diff, merged = self.run_session(turns, steps, protect)
        self.assertIn("on your read-only list: not copied", diff)
        self.assertEqual([rel for _, rel in merged["copied"]], ["a.txt"])
        self.assertEqual(merged["skipped"], [["src/b.txt", "on your read-only list: not copied"]])
        with open(os.path.join(root, "src", "b.txt")) as f:
            self.assertEqual(f.read(), "old\n")
        self.assertTrue(os.path.isdir(merged["kept"]))

    def test_a_path_you_marked_read_only_on_the_list_asks_and_no_leaves_it_unwritten_and_uncopied(self):
        turns = [call("propose_work_plan", goal="g", items=["one"]),
                 call("write_file", path="other.txt", content="mine\n", reason="r"),
                 call("edit_file", path="a.txt", old_text="hi", new_text="ok", reason="r"),
                 call("finish_item", n=1, summary="s"), reply("Done.")]
        seen = []

        def steps(g):
            while True:
                ev = g.until("proposal")
                if ev["kind"] == "finish":
                    break
                if not ev.get("auto"):
                    seen.append((ev["kind"], ev.get("path")))
                    self.answer(g, ev, "decline")

        root = self.project(self.FILES)
        with FakeAPI(turns) as api:
            g = self.start(api, {})
            g.until("hello")
            g.send({"type": "work", "task": "t"})
            sc = g.until("error")["setup"]["scratch"]
            g.send({"type": "work", "task": "t", "setup": {"mode": "scratch", "list": sc["list"] + "r  other.txt\n"}})
            self.assertEqual(g.until("work")["state"], "started")
            self.approve(g)
            steps(g)
            self.finish(g)
            g.send({"type": "merge"})
            merged = g.until("merge")
            g.close()
        self.assertEqual(seen, [("allow", "other.txt")])    # the list says r: only you can allow it
        self.assertEqual([rel for _, rel in merged["copied"]], ["a.txt"])
        with open(os.path.join(root, "other.txt")) as f:
            self.assertEqual(f.read(), "other\n")


if __name__ == "__main__":
    unittest.main()
