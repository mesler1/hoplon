"""Work sessions in a folder that isn't a git repository: the list (writable, read-only, left out, always left out),
a temporary tree that copies writable work back only when asked, and git init here.
Run: python3 -m unittest discover -s tests"""

import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakeapi import FakeAPI, call, reply  # noqa: E402
from test_hoplon import G  # noqa: E402
import test_work  # noqa: E402
from test_sandbox_runner import FakePodman  # noqa: E402

git = test_work.git

SECRET = "API_KEY=sk-abcdefghijklmnopqrstuv\n"


class Box:
    """Stands in for the sandbox: only its secret check is used to scan a folder."""

    def secret_file(self, path, values, rel=None):
        with open(path, errors="replace") as f:
            return G.looks_secret(f.read(4096))


class TestFolder(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.root = tempfile.mkdtemp(prefix="hoplon-folder-")
        self.addCleanup(subprocess.run, ["rm", "-rf", self.root])
        for rel, text in {"src/a.py": "print(1)\n", "README": "hi\n", ".env": SECRET, "data/in.csv": "x\n",
                          ".venv/pyvenv.cfg": "", ".venv/lib/x.py": "", "node_modules/m/i.js": "",
                          "build/out.o": "o", "keys/notes.txt": SECRET}.items():
            os.makedirs(os.path.dirname(os.path.join(self.root, rel)) or self.root, exist_ok=True)
            with open(os.path.join(self.root, rel), "w") as f:
                f.write(text)
        with open(os.path.join(self.root, "data", "big.bin"), "wb") as f:
            f.truncate(G.SETUP_FILE_BIG + 1)
        os.symlink("/etc/passwd", os.path.join(self.root, "link"))
        self.f = G.Folder(self.root, Box())

    def test_the_list_suggests_what_to_leave_out_and_always_leaves_out_secrets(self):
        text = self.f.text("scratch")
        lines = [ln.split("#")[0].split() for ln in text.splitlines()]
        self.assertEqual(lines[0], ["r", "./"])
        self.assertIn(["-", ".venv/"], lines)
        self.assertNotIn(["-", ".venv/lib/"], lines)                 # inside one already suggested
        self.assertIn(["-", "node_modules/"], lines)
        self.assertIn(["-", "build/"], lines)
        self.assertIn(["-", "data/big.bin"], lines)
        self.assertIn(["!", ".env"], lines)
        self.assertIn(["!", "keys/notes.txt"], lines)
        self.assertTrue(self.f.text("init").startswith("+  ./\n"))
        self.assertIn("link", self.f.links)                          # never followed, never copied

    def test_nothing_is_writable_until_marked_and_the_longest_rule_wins(self):
        rules = self.f.parse(self.f.text("scratch"), "scratch")
        self.assertEqual(self.f.mark("src/a.py", rules), "r")
        rules = self.f.parse(self.f.text("scratch") + "w src/\n", "scratch")
        self.assertEqual([self.f.mark(p, rules) for p in ("src/a.py", "README", "data/big.bin", ".env")],
                         ["w", "r", "-", "!"])
        o = self.f.offer("scratch", self.f.text("scratch") + "w src/\n")
        self.assertEqual(o["writable"], ["src"])
        self.assertEqual(o["counts"]["w"][0], 1)
        row = {r["path"]: r for r in o["rows"]}
        self.assertEqual((row["src/"]["mark"], row[".env"]["mark"], row["data/"]["mark"]), ("w", "!", "mixed"))

    def test_a_list_hoplon_cant_use_is_refused_whole(self):
        for text, why in (("w nowhere/\n", "there is no"), ("w ../x\n", "not inside"), ("w .env\n", "always left out"),
                          ("r keys/notes.txt\n", "always left out"), ("x README\n", "expected a mark"),
                          ("w 'README\n", "line 1")):
            with self.assertRaises(G.HoplonError) as ctx:
                self.f.parse(text, "scratch")
            self.assertIn(why, str(ctx.exception), text)
            self.assertEqual(ctx.exception.kind, "bad_setup")
        with self.assertRaises(G.HoplonError):
            self.f.parse("w src/\n", "init")                          # no writable list when git is here
        self.assertEqual(self.f.parse("! README  # changing a ! line does nothing\n", "scratch"), [])

    def test_the_tree_shows_marks_without_colour_and_sums_up_a_long_list(self):
        o = self.f.offer("scratch", self.f.text("scratch") + "w src/\n")
        lines = G.setup_lines(o["rows"], o["counts"], "scratch")
        self.assertIn("  w src/  (1 file; 9 B)", lines)
        self.assertIn("  ! .env  (looks secret)", lines)
        self.assertTrue(lines[-1].startswith("  1 writable · "))
        coloured = G.setup_lines(o["rows"], o["counts"], "scratch", color=True)
        self.assertIn("\x1b[32m  w src/  (1 file; 9 B)\x1b[0m", coloured)
        rows = self.f.rows(self.f.parse(self.f.text("scratch"), "scratch"), limit=3)
        self.assertEqual((len(rows), rows[-1]["mark"]), (4, "more"))

    def test_git_here_refuses_and_undoes_itself_if_git_would_commit_a_secret(self):
        with open(os.path.join(self.root, ".gitignore"), "w") as f:
            f.write("*.o\n")
        rules = self.f.parse(self.f.text("init"), "init")
        from unittest import mock
        with mock.patch.object(G, "gitignore_line", lambda rel, is_dir: "/no-such-path"):   # the .gitignore misses
            with self.assertRaises(G.HoplonError) as ctx:
                G.init_here(self.f, rules)
        self.assertIn("looks secret: nothing was committed", str(ctx.exception))
        self.assertFalse(os.path.exists(os.path.join(self.root, ".git")))
        with open(os.path.join(self.root, ".gitignore")) as f:
            self.assertEqual(f.read(), "*.o\n")                       # yours, as it was

    def test_the_repl_shows_the_tree_and_starts_or_cancels(self):
        import contextlib
        import io
        import types
        from unittest import mock
        offers = {m: self.f.offer(m) for m in ("scratch", "init")}
        repl = types.SimpleNamespace(e=types.SimpleNamespace(box=Box(), secrets=lambda: ()))
        for keys, want in ((["g", "s"], {"mode": "init", "list": offers["init"]["list"]}), (["c"], None),
                           (["e", "s"], {"mode": "scratch", "list": offers["scratch"]["list"] + "w src/\n"})):
            out = io.StringIO()
            edited = offers["scratch"]["list"] + "w src/"
            with mock.patch("builtins.input", side_effect=keys), contextlib.redirect_stdout(out), \
                    mock.patch.object(G, "edit_text", lambda *a: edited):
                got = G.Repl.work_setup(repl, "not a repository", dict(offers))
            self.assertEqual(got, want, keys)
            self.assertIn("  ! .env  (looks secret)", out.getvalue())
            self.assertIn("nothing is writable yet", out.getvalue())

    def test_gitignore_lines_name_exactly_one_path(self):
        self.assertEqual(G.gitignore_line("a/*b[1]#.txt", False), "/a/\\*b\\[1]\\#.txt")
        self.assertEqual(G.gitignore_line("build", True), "/build/")
        self.assertEqual(G.gitignore_line("!x ", False), "/\\!x\\ ")


class TestWorkOutsideGit(FakePodman):
    # test_work's helpers, by attribute: subclassing WorkTest would run all of its tests here too
    start, audit, approve = test_work.WorkTest.start, test_work.WorkTest.audit, test_work.WorkTest.approve

    def setUp(self):
        super().setUp()
        self.env.update(XDG_STATE_HOME=self.path("state"), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def folder(self):
        return self.project({"a.txt": "hi\n", "src/b.txt": "old\n", ".env": SECRET, "data/in.csv": "x\n"})

    def setup_offer(self, g, task="fix b"):
        g.send({"type": "work", "task": task})
        err = g.until("error")
        self.assertEqual(err["code"], "work_setup")
        return err

    def test_outside_a_repository_it_offers_both_and_makes_nothing(self):
        root = self.folder()
        with FakeAPI([]) as api:
            g = self.start(api)
            g.until("hello")
            err = self.setup_offer(g)
            self.assertEqual(err["task"], "fix b")
            self.assertEqual(set(err["setup"]), {"scratch", "init"})
            sc = err["setup"]["scratch"]
            self.assertEqual((sc["folder"], sc["writable"]), (os.path.realpath(root), []))
            self.assertIn("!  .env", sc["list"])
            g.send({"type": "work_setup", "mode": "scratch", "list": "w nowhere/\n"})
            self.assertEqual(g.until("error")["code"], "bad_setup")
            g.send({"type": "work_setup", "mode": "scratch", "list": sc["list"] + "w src/\n"})
            preview = g.until("work_setup")
            self.assertEqual(preview["writable"], ["src"])
            g.close()
        self.assertFalse(os.path.exists(os.path.join(root, ".git")))
        self.assertFalse(os.path.exists(self.path("state", "hoplon", "scratch")) and
                         os.listdir(self.path("state", "hoplon", "scratch")))
        self.assertEqual(api.requests, [])

    def run_scratch(self, between=None):
        """A session in a temporary tree with src/ writable: it edits src/b.txt, is refused a.txt, and finishes."""
        turns = [call("propose_work_plan", goal="fix b", items=["change b"]),
                 call("edit_file", path="a.txt", old_text="hi", new_text="no", reason="r"),
                 call("edit_file", path="src/b.txt", old_text="old", new_text="new", reason="r"),
                 call("write_file", path="src/c.txt", content="made\n", reason="r"),
                 call("finish_item", n=1, summary="b says new"),
                 reply("Done.")]
        root = self.folder()
        with FakeAPI(turns) as api:
            g = self.start(api)
            g.until("hello")
            sc = self.setup_offer(g)["setup"]["scratch"]
            g.send({"type": "work", "task": "fix b", "setup": {"mode": "scratch", "list": sc["list"] + "w src/\n"}})
            started = g.until("work")
            self.assertEqual(started["state"], "started")
            self.assertEqual((started["setup"]["mode"], started["setup"]["writable"]), ("scratch", ["src"]))
            self.approve(g)
            ended = g.until("work")
            while ended["state"] != "ended":
                ended = g.until("work")
            g.until("done")
            if between:
                between(root)
            g.send({"type": "merge", "diff": True})
            diff = g.until("merge")["diff"]
            g.send({"type": "merge"})
            merged = g.until("merge")
            g.close()
        return root, api, ended, diff, merged

    def test_a_temporary_tree_copies_back_only_writable_work_and_only_when_asked(self):
        def before_merge(root):
            with open(os.path.join(root, "src", "b.txt")) as f:
                self.assertEqual(f.read(), "old\n")                  # nothing is copied until you merge
        root, api, ended, diff, merged = self.run_scratch(before_merge)
        first = api.requests[0]["body"]["messages"][-1]["content"]
        self.assertIn("Writable, so the user can copy your changes back: src", first)
        refused = [m["content"] for r in api.requests for m in r["body"]["messages"] if m["role"] == "tool"]
        self.assertTrue(any("a.txt is read-only in this work session" in c for c in refused), refused)
        self.assertEqual({(p["path"], p["what"]) for p in ended["scratch"]["plan"]},
                         {("src/b.txt", "copy"), ("src/c.txt", "copy")})
        self.assertNotIn("git merge", " ".join(ended["commands"]))
        self.assertIn("Copying back into", diff)
        self.assertEqual(sorted(rel for _, rel in merged["copied"]), ["src/b.txt", "src/c.txt"])
        self.assertEqual((merged["skipped"], merged["kept"]), ([], None))
        with open(os.path.join(root, "src", "b.txt")) as f:
            self.assertEqual(f.read(), "new\n")
        with open(os.path.join(root, "a.txt")) as f:
            self.assertEqual(f.read(), "hi\n")
        self.assertFalse(os.path.exists(os.path.join(root, ".git")))
        self.assertEqual(os.listdir(self.path("state", "hoplon", "scratch")), [])    # the tree is gone
        events = [e["event"] for e in self.audit()]
        self.assertIn("work_scratch", events)
        self.assertIn("work_copy_back", events)

    def test_a_file_you_changed_meanwhile_is_not_overwritten(self):
        def edit_it(root):
            with open(os.path.join(root, "src", "b.txt"), "w") as f:
                f.write("mine\n")
        root, _, _, diff, merged = self.run_scratch(edit_it)
        self.assertIn("you changed it in your folder since the snapshot: not copied", diff)
        self.assertEqual([rel for _, rel in merged["copied"]], ["src/c.txt"])
        self.assertEqual(merged["skipped"], [["src/b.txt", "you changed it in your folder since the snapshot: "
                                                            "not copied"]])
        with open(os.path.join(root, "src", "b.txt")) as f:
            self.assertEqual(f.read(), "mine\n")
        self.assertTrue(os.path.isdir(merged["kept"]))                 # kept, so the work isn't lost

    def test_a_file_on_your_read_only_list_is_not_copied_back(self):
        def protect_it(root):
            os.makedirs(os.path.join(root, ".hoplon"), exist_ok=True)
            with open(os.path.join(root, ".hoplon", "read-only"), "w") as f:
                f.write("src/b.txt\n")
        root, _, _, diff, merged = self.run_scratch(protect_it)
        self.assertIn("on your read-only list: not copied", diff)
        self.assertEqual([rel for _, rel in merged["copied"]], ["src/c.txt"])
        self.assertEqual(merged["skipped"], [["src/b.txt", "on your read-only list: not copied"]])
        with open(os.path.join(root, "src", "b.txt")) as f:
            self.assertEqual(f.read(), "old\n")
        self.assertTrue(os.path.isdir(merged["kept"]))                 # kept, so the work isn't lost

    def test_git_here_ignores_what_is_left_out_and_commits_as_hoplon_without_an_identity(self):
        turns = [call("propose_work_plan", goal="fix b", items=["change b"]),
                 call("edit_file", path="src/b.txt", old_text="old", new_text="new", reason="r"),
                 call("finish_item", n=1, summary="b says new"),
                 reply("Done.")]
        root = self.folder()
        self.env["HOME"] = self.path("nohome")                        # no ~/.gitconfig: no user.email
        os.makedirs(self.env["HOME"])
        with FakeAPI(turns) as api:
            g = self.start(api)
            g.until("hello")
            init = self.setup_offer(g)["setup"]["init"]
            g.send({"type": "work", "task": "fix b",
                    "setup": {"mode": "init", "list": init["list"] + "- data/\n"}})
            started = g.until("work")
            self.assertEqual(started["state"], "started")
            note = g.until("notice")["message"]
            self.assertIn("made", note)
            self.assertIn("Committed as hoplon <hoplon@localhost>", note)
            self.approve(g)
            ended = g.until("work")
            while ended["state"] != "ended":
                ended = g.until("work")
            g.until("done")
            g.close()
        with open(os.path.join(root, ".gitignore")) as f:
            ignore = f.read()
        self.assertIn("/.env\n", ignore)
        self.assertIn("/data/\n", ignore)
        tracked = git(root, "ls-files").split()
        self.assertEqual(sorted(tracked), [".gitignore", "a.txt", "src/b.txt"])
        self.assertEqual(git(root, "log", "-1", "--format=%an <%ae>", "main" if "main" in git(root, "branch")
                             else "HEAD").strip(), "hoplon <hoplon@localhost>")
        self.assertEqual(ended["branch"], "hoplon/work-1")
        self.assertIn("git merge hoplon/work-1", ended["commands"])


class TestScratchCopyBack(unittest.TestCase):
    def test_a_file_saved_while_others_are_copied_back_is_not_overwritten(self):
        """The plan checks every file first; copy_back checks each again just before it writes or deletes it, so a
        save made after the plan, while earlier files were being copied, is kept."""
        import tempfile
        tmp = tempfile.mkdtemp(prefix="hoplon-test-")
        self.addCleanup(__import__("shutil").rmtree, tmp, True)
        folder, home = os.path.join(tmp, "folder"), os.path.join(tmp, "scratch")
        top = os.path.join(home, "tree")
        os.makedirs(folder)
        os.makedirs(top)
        for d in (folder, top):
            for name in ("a.txt", "b.txt"):
                with open(os.path.join(d, name), "w") as f:
                    f.write("old\n")
        G.run_git(["init", "-q", "--", top], home)
        G.run_git(["add", "-A"], top)
        G.run_git(["commit", "-q", "--no-verify", "-m", "snapshot"], top, env=G.HOPLON_IDENTITY)
        base = G.run_git(["rev-parse", "HEAD"], top)[1].strip()
        G.run_git(["rm", "-q", "a.txt", "b.txt"], top)
        G.run_git(["commit", "-q", "--no-verify", "-m", "work"], top, env=G.HOPLON_IDENTITY)
        head = G.run_git(["rev-parse", "HEAD"], top)[1].strip()
        s = G.Scratch(home, folder, [], base)
        s.writable = lambda rel: True
        plan = s.plan

        def plan_then_save(head, protected=None):
            out = plan(head, protected)
            with open(os.path.join(folder, "b.txt"), "w") as f:
                f.write("mine\n")
            return out

        s.plan = plan_then_save
        done, skipped = s.copy_back(head)
        self.assertEqual(done, [("D", "a.txt")])
        self.assertEqual(skipped, [("b.txt", "you changed it in your folder since the snapshot: not copied")])
        self.assertFalse(os.path.exists(os.path.join(folder, "a.txt")))
        with open(os.path.join(folder, "b.txt")) as f:
            self.assertEqual(f.read(), "mine\n")


if __name__ == "__main__":
    unittest.main()
