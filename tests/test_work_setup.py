"""Work sessions in a folder that isn't a git repository: the list (writable, read-only, left out, always left out),
a temporary tree that copies writable work back only when asked, and git init here.
Run: python3 -m unittest discover -s tests"""

import os
import subprocess
import sys
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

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
        # a profile with "writable": [] asks for the list hoplon started with before its default: r ./
        self.f0 = G.Folder(self.root, Box(), profile=G.parse_work({"writable": []}, "p.json"))

    def test_the_list_suggests_what_to_leave_out_and_always_leaves_out_secrets(self):
        text = self.f.text("scratch")
        lines = [ln.split("#")[0].split() for ln in text.splitlines()]
        self.assertEqual(lines[0], ["w", "./"])                      # hoplon's default: the copy starts writable
        self.assertEqual(text.splitlines()[0], "w  ./")
        self.assertIn(["-", ".venv/"], lines)
        self.assertNotIn(["-", ".venv/lib/"], lines)                 # inside one already suggested
        self.assertIn(["-", "node_modules/"], lines)
        self.assertIn(["-", "build/"], lines)
        self.assertIn(["-", "data/big.bin"], lines)
        self.assertIn(["!", ".env"], lines)
        self.assertIn(["!", "keys/notes.txt"], lines)
        self.assertTrue(self.f.text("init").startswith("+  ./\n"))
        self.assertIn("link", self.f.links)                          # never followed, never copied

    def test_the_folder_starts_writable_and_the_longest_rule_wins(self):
        rules = self.f.parse(self.f.text("scratch"), "scratch")
        self.assertEqual(self.f.mark("src/a.py", rules), "w")
        self.assertEqual([self.f.mark(p, rules) for p in ("README", "data/big.bin", ".env")], ["w", "-", "!"])

    def test_with_nothing_writable_by_default_only_what_is_marked_is_and_the_longest_rule_wins(self):
        f = self.f0
        self.assertEqual(f.text("scratch").splitlines()[0], "r  ./")
        rules = f.parse(f.text("scratch"), "scratch")
        self.assertEqual(f.mark("src/a.py", rules), "r")
        rules = f.parse(f.text("scratch") + "w src/\n", "scratch")
        self.assertEqual([f.mark(p, rules) for p in ("src/a.py", "README", "data/big.bin", ".env")],
                         ["w", "r", "-", "!"])
        o = f.offer("scratch", f.text("scratch") + "w src/\n")
        self.assertEqual(o["writable"], ["src"])
        self.assertEqual(o["counts"]["w"][0], 1)
        row = {r["path"]: r for r in o["rows"]}
        self.assertEqual((row["src/"]["mark"], row[".env"]["mark"], row["data/"]["mark"]), ("w", "!", "mixed"))

    def test_a_path_that_doesnt_exist_yet_can_be_listed(self):
        self.f = self.f0                                     # "r ./" under it, so a file next to a listed one shows as read-only
        rules = self.f.parse(self.f.text("scratch") + "w new.py\nw lib/\nw src/deeper/new.py\nr docs/\n- out/\n",
                             "scratch")
        self.assertEqual([r for r in rules if r[1] in ("new.py", "lib", "src/deeper/new.py", "docs", "out")],
                         [("w", "new.py", False), ("w", "lib", True), ("w", "src/deeper/new.py", False),
                          ("r", "docs", True), ("-", "out", True)])
        self.assertEqual([self.f.mark(p, rules) for p in ("new.py", "new.py2", "lib/x/y.py", "other.py")],
                         ["w", "r", "w", "r"])
        self.assertEqual(self.f.offer("scratch", "r  ./\nw new.py\nw lib/\n")["writable"], ["new.py", "lib"])

    def test_a_new_path_is_held_to_the_same_rules_as_an_existing_one(self):
        for text, why in (("w .env.local\n", "always left out"), ("w .ssh/config\n", "always left out"), ("w .env/x\n", "always left out"),
                          ("w src/id_rsa\n", "always left out"), ("w certs/server.key\n", "always left out"),
                          ("w sub/.aws/\n", "always left out"), ("w .git/hooks/pre-commit\n", "always left out"),
                          ("w x/.hoplon/memory/m.md\n", "always left out"), ("w link\n", "symlink"),
                          ("w README/inside.txt\n", "in the way"), ("w new/../../x\n", "not inside")):
            with self.assertRaises(G.HoplonError, msg=text) as ctx:
                self.f.parse(self.f.text("scratch") + text, "scratch")
            self.assertIn(why, str(ctx.exception), text)
            self.assertEqual(ctx.exception.kind, "bad_setup")
        with self.assertRaises(G.HoplonError):
            self.f.parse("w new.py\n", "init")                       # still no writable list when git is here
        self.assertEqual(self.f.parse("- .env.local\n", "scratch"), [("-", ".env.local", False)])

    def test_a_list_hoplon_cant_use_is_refused_whole(self):
        for text, why in (("w ../x\n", "not inside"), ("w /etc/x\n", "not inside"), ("w new/../../x\n", "not inside"), ("w .env\n", "always left out"),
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
        self.f = self.f0
        o = self.f.offer("scratch", self.f.text("scratch") + "w src/\n")
        lines = G.setup_lines(o["rows"], o["counts"], "scratch")
        self.assertIn("  w src/  (1 file; 9 B)", lines)
        self.assertIn("  ! .env  (looks secret)", lines)
        self.assertTrue(lines[-1].startswith("  1 writable · "))
        coloured = G.setup_lines(o["rows"], o["counts"], "scratch", color=True)
        self.assertIn("\x1b[32m  w src/  (1 file; 9 B)\x1b[0m", coloured)
        rows = self.f.rows(self.f.parse(self.f.text("scratch"), "scratch"), limit=3)
        self.assertEqual((len(rows), rows[-1]["mark"]), (4, "more"))

    def test_the_tree_shows_a_path_the_list_names_that_isnt_there_yet_as_new_with_its_mark(self):
        self.f = self.f0
        o = self.f.offer("scratch", self.f.text("scratch") + "w new.py\nw lib/\nw src/deep/x.py\n- gone.txt\n")
        lines = G.setup_lines(o["rows"], o["counts"], "scratch")
        self.assertIn("  w new.py  (new)", lines)
        self.assertIn("  w lib/  (0 files; new)", lines)
        self.assertIn("  - gone.txt  (new)".replace("-", "\u2013"), lines)
        self.assertIn("  w   src/deep/  (0 files; new)", lines)      # under src/, which is there; its file is one mark
        self.assertTrue(all(r.get("new") for r in o["rows"] if r["path"] in ("new.py", "lib/", "gone.txt")))
        before = self.f.offer("scratch", self.f.text("scratch") + "w src/\n")
        after = self.f.offer("scratch", self.f.text("scratch") + "w src/\nw new.py\n")
        self.assertEqual(before["counts"], after["counts"])           # nothing new is counted: it isn't there to copy
        self.assertFalse(any(r.get("new") for r in before["rows"]))   # a path that exists is not marked new
        self.assertNotIn("new", [r["path"] for r in before["rows"]])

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
        offers = {m: (self.f0 if m == "scratch" else self.f).offer(m) for m in ("scratch", "init")}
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

    def test_the_repl_makes_you_choose_when_nothing_is_writable(self):
        import contextlib
        import io
        import types
        from unittest import mock
        offers = {m: (self.f0 if m == "scratch" else self.f).offer(m) for m in ("scratch", "init")}
        self.assertEqual(offers["scratch"]["writable"], [])
        repl = types.SimpleNamespace(e=types.SimpleNamespace(box=Box(), secrets=lambda: ()))
        asked = []

        def run(keys, edited=None):
            out = io.StringIO()

            def ask(prompt):
                asked.append(prompt)
                return keys.pop(0)
            with mock.patch("builtins.input", side_effect=ask), contextlib.redirect_stdout(out), \
                    mock.patch.object(G, "edit_text", lambda *a: edited):
                got = G.Repl.work_setup(repl, "not a repository", dict(offers))
            return got, out.getvalue()
        got, out = run(["s", "c"])                      # s is no way to start here: it asks again
        self.assertIsNone(got)
        self.assertIn("choose w, e or r", out)
        self.assertIn("make the [w]hole folder writable", asked[0])
        got, out = run(["w", "s"])                      # the whole folder: the list says w ./, then start
        self.assertEqual(got["mode"], "scratch")
        self.assertEqual(got["list"].splitlines()[0], "w  ./")
        self.assertIn("3 writable · 0 read-only", out)
        self.assertEqual(self.f.parse(got["list"], "scratch")[0], ("w", "", True))
        got, out = run(["r"])                           # read-only: the list as it was
        self.assertEqual(got, {"mode": "scratch", "list": offers["scratch"]["list"]})
        got, out = run(["e", "s"], edited=offers["scratch"]["list"] + "w src/")
        self.assertEqual(got["list"], offers["scratch"]["list"] + "w src/\n")
        asked.clear()
        got, out = run(["g", "s"])                      # git here has no writable marks: s starts
        self.assertEqual(got["mode"], "init")
        self.assertIn("[s]tart: git init here", asked[1])

    def test_make_all_writable_rewrites_the_folder_line_and_keeps_the_rest(self):
        self.assertEqual(G.make_all_writable("r  ./\n-  .venv/  # env\n!  .env\n"),
                         "w  ./\n-  .venv/  # env\n!  .env\n")
        self.assertEqual(G.make_all_writable("-  .venv/\n"), "w  ./\n-  .venv/\n")
        self.assertEqual(G.make_all_writable("r .\nr src/\n"), "w  ./\nr src/\n")

    def test_the_repl_abort_stop_and_cancel_end_a_session_and_are_never_a_task(self):
        import contextlib
        import io
        import types
        from unittest import mock
        for word in ("abort", "stop", "cancel", "ABORT", "Cancel"):
            started, ended = [], []
            eng = types.SimpleNamespace(work=None, start_work=lambda *a, **k: started.append(a),
                                        end_work=lambda why: ended.append(why),
                                        pending_memories_ready=[])
            repl = types.SimpleNamespace(e=eng, review_pending_memories=lambda: None)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                G.Repl.do_work(repl, word)                      # none on: it says so
            self.assertEqual((started, ended), ([], []), word)
            self.assertIn("no work session is on", out.getvalue())
            eng.work = types.SimpleNamespace()                  # one on: it ends it, as :work end does
            with contextlib.redirect_stdout(io.StringIO()):
                G.Repl.do_work(repl, word)
            self.assertEqual((started, ended), ([], ["ended"]), word)
        with contextlib.redirect_stdout(io.StringIO()):         # end with none on says so too, and a task is a task
            G.Repl.do_work(types.SimpleNamespace(e=types.SimpleNamespace(work=None), review_pending_memories=lambda: None), "end")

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
            self.assertEqual((sc["folder"], sc["writable"]), (os.path.realpath(root), [""]))     # hoplon's default: w ./
            self.assertEqual(sc["list"].splitlines()[0], "w  ./")
            self.assertEqual(err["setup"]["init"]["list"].splitlines()[0], "+  ./")             # git here: as before
            self.assertIn("!  .env", sc["list"])
            g.send({"type": "work_setup", "mode": "scratch", "list": "w ../nowhere/\n"})
            self.assertEqual(g.until("error")["code"], "bad_setup")
            g.send({"type": "work_setup", "mode": "scratch", "list": sc["list"] + "w src/\n"})
            preview = g.until("work_setup")
            self.assertEqual(preview["writable"], ["", "src"])
            g.close()
        self.assertFalse(os.path.exists(os.path.join(root, ".git")))
        self.assertFalse(os.path.exists(self.path("state", "hoplon", "scratch")) and
                         os.listdir(self.path("state", "hoplon", "scratch")))
        self.assertEqual(api.requests, [])

    def test_all_writable_makes_the_whole_folder_writable_in_the_list_hoplon_reads(self):
        self.folder()
        with FakeAPI([]) as api:
            g = self.start(api)
            g.until("hello")
            sc = self.setup_offer(g)["setup"]["scratch"]
            g.send({"type": "work_setup", "mode": "scratch", "list": sc["list"], "all_writable": True})
            got = g.until("work_setup")
            g.close()
        self.assertEqual(got["writable"], [""])
        self.assertEqual(got["list"].splitlines()[0], "w  ./")
        self.assertIn("!  .env", got["list"])                    # what is always left out stays so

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
            g = self.start(api, {"writable": []})        # the list starts "r ./": only src/ is writable here
            g.until("hello")
            sc = self.setup_offer(g)["setup"]["scratch"]
            self.assertEqual(sc["list"].splitlines()[0], "r  ./")
            g.send({"type": "work", "task": "fix b", "setup": {"mode": "scratch", "list": sc["list"] + "w src/\n"}})
            started = g.until("work")
            self.assertEqual(started["state"], "started")
            self.assertEqual((started["setup"]["mode"], started["setup"]["writable"]), ("scratch", ["src"]))
            self.approve(g)
            ask = g.until("proposal")                    # a.txt is not on the list: it asks, and the answer is no
            while ask.get("auto"):
                ask = g.until("proposal")
            self.assertEqual((ask["kind"], ask["path"]), ("allow", "a.txt"))
            g.send({"type": "decision", "id": ask["id"], "digest": ask["digest"], "decision": "decline"})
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

    def test_a_file_holding_an_endpoint_key_is_not_copied_back(self):
        key = "Zq8vLr2nTp6wXc4m"          # nothing about it looks secret
        root = self.project({"a.txt": "hi\n"})
        self.env.update(XDG_STATE_HOME=self.path("state"), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                        COPY_TEST_KEY=key)
        turns = [call("propose_work_plan", goal="g", items=["make two files"]),
                 call("write_file", path="leak.txt", content="see " + key + "\n", reason="r"),
                 call("write_file", path="fine.txt", content="fine\n", reason="r"),
                 call("finish_item", n=1, summary="made them"),
                 reply("Done.")]
        with FakeAPI(turns) as api:
            make = test_work.make_home
            with mock.patch.object(test_work, "make_home",
                                   lambda *a, **kw: make(*a, key_env="COPY_TEST_KEY", **kw)):
                g = self.start(api)
            g.until("hello")
            g.send({"type": "work", "task": "t"})
            lists = g.until("error")["setup"]
            g.send({"type": "work", "task": "t", "setup": {"mode": "scratch", "list": lists["scratch"]["list"]}})
            self.approve(g)
            while True:
                ended = g.until("work", "proposal")
                if ended["type"] == "work" and ended["state"] == "ended":
                    break
                if ended["type"] == "proposal" and not ended.get("auto"):     # the write holding the key asks
                    g.send({"type": "decision", "id": ended["id"], "digest": ended["digest"], "decision": "accept"})
            g.until("done")
            g.send({"type": "merge"})
            merged = g.until("merge")
            g.close()
        plan = {p["path"]: p["what"] for p in ended["scratch"]["plan"]}           # as the session ends (turn.py)
        self.assertEqual(plan, {"leak.txt": "the new version holds an endpoint key: not copied", "fine.txt": "copy"})
        self.assertEqual(merged["skipped"], [["leak.txt", plan["leak.txt"]]])     # and at :merge (front.py)
        self.assertFalse(os.path.exists(os.path.join(root, "leak.txt")))
        self.assertTrue(os.path.exists(os.path.join(root, "fine.txt")))

    # -- several ended sessions waiting at once: each temporary tree is a repository of its own

    def one_item(self, path):
        """What the model says in a session that makes one file and finishes."""
        return [call("propose_work_plan", goal="make " + path, items=["make " + path]),
                call("write_file", path=path, content=path + "\n", reason="r"),
                call("finish_item", n=1, summary="made " + path),
                reply("Done.")]

    def session(self, g, path, mode="scratch"):
        """Run that session to its end, in a temporary tree (or git here): its last work event."""
        lists = self.setup_offer(g, "make " + path)["setup"]
        g.send({"type": "work", "task": "make " + path, "setup": {"mode": mode, "list": lists[mode]["list"]}})
        self.assertEqual(g.until("work")["state"], "started")
        self.approve(g)
        ended = g.until("work")
        while ended["state"] != "ended":
            ended = g.until("work")
        g.until("done")
        return ended

    def merge(self, g, branch=None, **more):
        g.send({"type": "merge", **({"branch": branch} if branch else {}), **more})
        return g.until("merge")

    def trees(self):
        return os.listdir(self.path("state", "hoplon", "scratch"))

    def test_two_temporary_trees_both_wait_and_merge_one_by_one_in_either_order(self):
        for order in ((0, 1), (1, 0)):
            with self.subTest(order=order):
                subprocess.run(["rm", "-rf", self.path("wd"), self.path("home"), self.path("state")], check=True)
                root, names = self.folder(), ("one.txt", "two.txt")
                with FakeAPI([t for n in names for t in self.one_item(n)]) as api:
                    g = self.start(api)
                    g.until("hello")
                    branches = [self.session(g, n)["branch"] for n in names]
                    self.assertEqual(branches, ["hoplon/work-1", "hoplon/work-2"])
                    self.assertEqual(len(self.trees()), 2)
                    g.send({"type": "merge"})                       # none named: both are listed, none is guessed
                    refused = g.until("error")
                    self.assertEqual(refused["code"], "merge")
                    self.assertIn("2 branches are waiting to merge: hoplon/work-1, hoplon/work-2", refused["message"])
                    for i in (0, 1):                                # each name is its own session's work
                        diff = self.merge(g, branches[i], diff=True)["diff"]
                        self.assertIn(names[i], diff)
                        self.assertNotIn(names[1 - i], diff)
                    first, last = order
                    got = self.merge(g, branches[first])
                    self.assertEqual((got["copied"], got["waiting"]), ([["A", names[first]]], [branches[last]]))
                    self.assertFalse(os.path.exists(os.path.join(root, names[last])))
                    got = self.merge(g)                             # one is left: no name needed
                    self.assertEqual((got["branch"], got["copied"], got["waiting"]),
                                     (branches[last], [["A", names[last]]], []))
                    g.close()
                for n in names:
                    with open(os.path.join(root, n)) as f:
                        self.assertEqual(f.read(), n + "\n")
                self.assertEqual(self.trees(), [])

    def test_a_second_session_copied_back_leaves_the_first_ones_work_waiting(self):
        root = self.folder()
        with FakeAPI(self.one_item("one.txt") + self.one_item("two.txt")) as api:
            g = self.start(api)
            g.until("hello")
            self.session(g, "one.txt")
            self.assertEqual(self.merge(g, self.session(g, "two.txt")["branch"])["waiting"], ["hoplon/work-1"])
            self.assertEqual(self.merge(g)["copied"], [["A", "one.txt"]])
            g.close()
        self.assertTrue(os.path.exists(os.path.join(root, "one.txt")))

    def test_git_made_here_later_does_not_take_the_name_of_a_temporary_tree_that_waits(self):
        root = self.folder()
        with FakeAPI(self.one_item("one.txt") + self.one_item("two.txt")) as api:
            g = self.start(api)
            g.until("hello")
            self.session(g, "one.txt")
            self.assertEqual(self.session(g, "two.txt", "init")["branch"], "hoplon/work-2")
            got = self.merge(g, "hoplon/work-2")
            self.assertEqual((got["branch"], got["waiting"]), ("hoplon/work-2", ["hoplon/work-1"]))
            self.assertEqual(self.merge(g)["copied"], [["A", "one.txt"]])
            g.close()
        self.assertTrue(os.path.exists(os.path.join(root, "one.txt")))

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

        def plan_then_save(head, protected=None, excused=None, keys=()):
            out = plan(head, protected, excused, keys)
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

    def scratch_with(self, files):
        """A folder holding old.txt and a scratch tree whose last commit added `files` {rel: text}: (scratch, head)."""
        import tempfile
        tmp = tempfile.mkdtemp(prefix="hoplon-test-")
        self.addCleanup(__import__("shutil").rmtree, tmp, True)
        folder, home = os.path.join(tmp, "folder"), os.path.join(tmp, "scratch")
        top = os.path.join(home, "tree")
        os.makedirs(folder)
        os.makedirs(top)
        for d in (folder, top):
            with open(os.path.join(d, "old.txt"), "w") as f:
                f.write("old\n")
        G.run_git(["init", "-q", "--", top], home)
        G.run_git(["add", "-A"], top)
        G.run_git(["commit", "-q", "--no-verify", "-m", "snapshot"], top, env=G.HOPLON_IDENTITY)
        base = G.run_git(["rev-parse", "HEAD"], top)[1].strip()
        for rel, text in files.items():
            with open(os.path.join(top, rel), "w") as f:
                f.write(text)
        G.run_git(["add", "-A"], top)
        G.run_git(["commit", "-q", "--no-verify", "-m", "work"], top, env=G.HOPLON_IDENTITY)
        s = G.Scratch(home, folder, [], base)
        s.writable = lambda rel: True
        return s, G.run_git(["rev-parse", "HEAD"], top)[1].strip()

    KEY = "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7\n-----END PRIVATE KEY-----\n"

    def test_the_plan_scans_as_much_of_a_new_file_as_an_edit_does_and_honours_not_secret_marks(self):
        late = "x" * (G.READ_CAP + 1000) + "\n" + self.KEY       # past what the old scan read, within WRITE_CAP
        s, head = self.scratch_with({"late.txt": late, "key.txt": self.KEY, "fine.txt": "fine\n"})
        plan = {rel: what for _, rel, what in s.plan(head)}
        self.assertEqual(plan, {"late.txt": "the new version looks secret: not copied",
                                "key.txt": "the new version looks secret: not copied", "fine.txt": "copy"})
        marked = {G.text_digest(self.KEY)}
        plan = {rel: what for _, rel, what in s.plan(head, None, lambda: marked)}
        self.assertEqual(plan["key.txt"], "copy")                       # marked as holding no secret: honoured
        self.assertEqual(plan["late.txt"], "the new version looks secret: not copied")   # a mark is of the whole file
        done, skipped = s.copy_back(head, None, lambda: marked)
        self.assertEqual(sorted(rel for _, rel in done), ["fine.txt", "key.txt"])
        self.assertEqual([rel for rel, _ in skipped], ["late.txt"])

    def test_the_temporary_file_is_made_private_takes_the_targets_mode_and_goes_if_the_copy_fails(self):
        s, head = self.scratch_with({"new.sh": "echo\n", "old.txt": "newer\n"})
        os.chmod(os.path.join(s.folder, "old.txt"), 0o640)
        modes, real = [], os.fchmod

        def spy(fd, mode):
            modes.append(os.fstat(fd).st_mode & 0o777)      # what the file is when it is made, before the chmod
            return real(fd, mode)

        with mock.patch.object(G.os, "fchmod", spy):
            done, skipped = s.copy_back(head)
        self.assertEqual((sorted(rel for _, rel in done), skipped), (["new.sh", "old.txt"], []))
        self.assertEqual(modes, [0o600, 0o600])
        self.assertEqual(os.stat(os.path.join(s.folder, "old.txt")).st_mode & 0o777, 0o640)
        # when the write fails, the temporary file is not left behind
        s, head = self.scratch_with({"old.txt": "newer\n"})
        with mock.patch.object(G.os, "replace", side_effect=OSError(28, "No space left on device")):
            done, skipped = s.copy_back(head)
        self.assertEqual((done, [rel for rel, _ in skipped]), ([], ["old.txt"]))
        self.assertEqual(os.listdir(s.folder), ["old.txt"])


    def test_a_new_listed_path_is_writable_and_copied_back_but_its_neighbours_are_not(self):
        import tempfile
        tmp = tempfile.mkdtemp(prefix="hoplon-test-")
        self.addCleanup(__import__("shutil").rmtree, tmp, True)
        folder, home = os.path.join(tmp, "folder"), os.path.join(tmp, "scratch")
        top = os.path.join(home, "tree")
        os.makedirs(folder)
        os.makedirs(top)
        for d in (folder, top):
            with open(os.path.join(d, "keep.txt"), "w") as f:
                f.write("old\n")
        rules = G.Folder(folder, Box()).parse("r ./\nw new.py\nw src/\n", "scratch")
        G.run_git(["init", "-q", "--", top], home)
        G.run_git(["add", "-A"], top)
        G.run_git(["commit", "-q", "--no-verify", "-m", "snapshot"], top, env=G.HOPLON_IDENTITY)
        base = G.run_git(["rev-parse", "HEAD"], top)[1].strip()
        s = G.Scratch(home, folder, rules, base)
        self.assertEqual([s.writable(p) for p in ("new.py", "new.py2", "other.py", "src/a/b.py", "src", "keep.txt")],
                         [True, False, False, True, True, False])
        for rel in ("new.py", "other.py", "src/a/b.py", "src/c.py"):
            os.makedirs(os.path.dirname(os.path.join(top, rel)), exist_ok=True)
            with open(os.path.join(top, rel), "w") as f:
                f.write("made\n")
        G.run_git(["add", "-A"], top)
        G.run_git(["commit", "-q", "--no-verify", "-m", "work"], top, env=G.HOPLON_IDENTITY)
        head = G.run_git(["rev-parse", "HEAD"], top)[1].strip()
        plan = {rel: what for _, rel, what in s.plan(head)}
        self.assertEqual(plan, {"new.py": "copy", "src/a/b.py": "copy", "src/c.py": "copy",
                                "other.py": "read-only: not copied"})
        done, skipped = s.copy_back(head)
        self.assertEqual(sorted(rel for _, rel in done), ["new.py", "src/a/b.py", "src/c.py"])
        self.assertEqual(skipped, [("other.py", "read-only: not copied")])
        self.assertTrue(os.path.exists(os.path.join(folder, "src", "a", "b.py")))
        self.assertFalse(os.path.exists(os.path.join(folder, "other.py")))



if __name__ == "__main__":
    unittest.main()
