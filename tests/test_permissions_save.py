"""Keeping what you chose on the permissions screen (issue 9, part 3b): a choice can be kept for this project, in hoplon's
own config directory (outside the project, so nothing the model's tools, the sandbox or a work copy can reach), is
loaded again at startup into the rules the gate reads, and is audited; the screen says where each rule comes from and
removes a kept choice; and the first time in a project hoplon asks once, with its defaults, only with you at the
keyboard. Tests use temporary directories, never the real ~/.config/hoplon.

Run: python3 -m unittest tests.test_permissions_save
"""

import contextlib
import glob
import io
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, "tui"))
from fakeapi import FakeAPI, call, reply  # noqa: E402
import test_agents  # noqa: E402
import test_permissions as TP  # noqa: E402
import test_work_setup  # noqa: E402
from test_hoplon import G  # noqa: E402
from test_tui import text_of  # noqa: E402
from test_work_allow import AllowBase, FILES  # noqa: E402

C = TP.C


class Ui:
    def __init__(self):
        self.notices = []

    def notice(self, text):
        self.notices.append(text)


class Kept(TP.Probe):
    """TP.Probe with what keeping needs: a config home outside the project, a ui, and the loaded choices."""

    def __init__(self, root, home, **kw):
        super().__init__(root, **kw)
        self.cfg, self.ui = types.SimpleNamespace(home=home), Ui()
        self.first_asked = False
        self.project_load()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hoplon-keep-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root, self.home = os.path.join(self.tmp, "project"), os.path.join(self.tmp, "config", "hoplon")
        for rel in ("a.py", "src/b.py", "src/c.py", "frozen/x.c", ".env", "id_rsa", ".hoplon/read-only", "data/d.csv"):
            os.makedirs(os.path.dirname(os.path.join(self.root, rel)), exist_ok=True)
            open(os.path.join(self.root, rel), "w").write("x\n")
        open(os.path.join(self.root, ".hoplon", "read-only"), "w").write("frozen/\n")
        self.probe = self.fresh()

    def fresh(self, **kw):
        """A new run in the same project: what a restart is."""
        return Kept(self.root, self.home, **kw)

    def files(self):
        return glob.glob(os.path.join(self.home, "projects", "*.json"))

    def kept(self):
        (path,) = self.files()
        with open(path) as f:
            return json.load(f)


class TestKeepAndRestart(Base):
    def test_a_kept_read_only_mark_comes_back_after_a_restart_as_the_same_rule(self):
        got = self.probe.set_mark("src", "r", folder=True, source="wrapper", keep="project")
        self.assertEqual((got["mark"], got["keep"], got["changed"]), ("r", "project", True))
        self.assertEqual(self.probe.session_marks, [])                 # not a session mark: it is the project's
        second = self.fresh()                                          # restart
        rules = G.Gate.read_only_rules(second)
        self.assertIn(("src/", "this project"), [(r[2], r[3]) for r in rules])
        with self.assertRaises(ValueError) as cm:
            G.Gate.refuse_read_only(second, "src/b.py")                # the file tools
        self.assertIn("this project", str(cm.exception))
        self.assertEqual(second.path_mark(["src", "b.py"], rules), "r")  # the mounts, the pane and :merge read the same
        self.assertEqual(second.path_mark(["a.py"], rules), "w")
        info = G.Gate.permissions_info(second)
        self.assertIn({"pattern": "src/", "source": "this project"}, info["files"][0]["read_only"])
        self.assertEqual(info["project"]["saved"], [{"path": "src/", "mark": "r", "source": "this project"}])

    def test_a_kept_writable_mark_comes_back_for_the_list_a_work_session_starts_from(self):
        self.probe.set_mark("docs/new", "w", folder=True, source="wrapper", keep="project")    # a folder not made yet
        self.probe.set_mark("src/b.py", "w", source="wrapper", keep="project")
        second = self.fresh()
        self.assertEqual(second.project_writable(), [("docs/new", True), ("src/b.py", False)])
        self.assertNotIn("this project", [r[3] for r in G.Gate.read_only_rules(second)])   # w holds nothing back

    def test_one_choice_for_a_path_and_the_last_one_wins(self):
        self.probe.set_mark("src/b.py", "w", source="wrapper", keep="project")
        self.probe.set_mark("src/b.py", "r", source="wrapper", keep="project")
        self.assertEqual(self.kept()["marks"], [{"path": "src/b.py", "folder": False, "mark": "r"}])
        with self.assertRaises(G.HoplonError) as cm:                  # and it can't be made writable under that rule
            self.probe.set_mark("src/b.py", "w", source="wrapper", keep="project")
        self.assertIn("this project", str(cm.exception))
        self.assertEqual(self.kept()["marks"], [{"path": "src/b.py", "folder": False, "mark": "r"}])

    def test_keeping_what_you_marked_for_this_session_turns_the_session_mark_into_the_projects(self):
        self.probe.set_mark("src", "r", folder=True, source="wrapper")
        self.assertEqual(self.probe.session_marks, [("src", True)])
        self.probe.set_mark("src", "r", folder=True, source="wrapper", keep="project")
        self.assertEqual(self.probe.session_marks, [])
        self.assertEqual([(r[2], r[3]) for r in G.Gate.read_only_rules(self.probe) if r[3] != ".hoplon/read-only"],
                         [("src/", "this project")])

    def test_nothing_is_kept_when_the_change_is_refused(self):
        for path, mark in ((".env", "w"), ("id_rsa", "w"), (".git/config", "w"), ("frozen/x.c", "w"),
                           (".env", "r"), ("nothing.py", "r"), ("../a.py", "w")):
            with self.subTest(path=path, mark=mark):
                with self.assertRaises(G.HoplonError):
                    self.probe.set_mark(path, mark, source="wrapper", keep="project")
        self.assertEqual((self.files(), self.probe.project_marks, self.probe.audit.rows), ([], [], []))

    def test_a_bad_scope_is_refused(self):
        with self.assertRaises(G.HoplonError):
            self.probe.set_mark("a.py", "r", keep="forever")

    def test_the_file_is_private_and_holds_the_marks_and_where_it_is_for(self):
        self.probe.set_mark("src", "r", folder=True, source="wrapper", keep="project")
        (path,) = self.files()
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(os.path.dirname(path)).st_mode & 0o077, 0)
        self.assertEqual(self.kept()["project"], os.path.realpath(self.root))
        self.assertEqual(os.path.dirname(os.path.dirname(path)), self.home)

    def test_another_project_has_its_own_file(self):
        self.probe.set_mark("src", "r", folder=True, source="wrapper", keep="project")
        other = os.path.join(self.tmp, "other")
        os.makedirs(os.path.join(other, "src"))
        elsewhere = Kept(other, self.home)
        self.assertEqual([r for r in G.Gate.read_only_rules(elsewhere) if r[3] == "this project"], [])
        self.assertNotEqual(G.project_choices_file(elsewhere.cfg, other), G.project_choices_file(self.probe.cfg, self.root))
        link = os.path.join(self.tmp, "link")
        os.symlink(self.root, link)           # the key is the real path: a link to the project is the same project
        self.assertEqual(G.project_choices_file(self.probe.cfg, link), G.project_choices_file(self.probe.cfg, self.root))


class TestRefusedAtLoad(Base):
    def write(self, marks, asked="2026-12-20T10:00:00"):
        path = G.project_choices_file(self.probe.cfg, self.root)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump({"project": self.root, "asked": asked, "marks": marks}, f)

    def test_a_kept_w_never_beats_hidden_secret_git_memory_or_a_read_only_list(self):
        names = [".env", "id_rsa", ".git/config", ".hoplon/memory/m.md", "frozen/x.c", ".hoplon/read-only", "sub/pyvenv.cfg",
                 "src/b.py", "a.py"]
        self.write([{"path": n, "folder": False, "mark": "w"} for n in names] + [{"path": "src", "folder": True, "mark": "r"}])
        second = self.fresh()
        self.assertEqual(second.project_writable(), [("a.py", False)])
        refused = {m[0]: m[3] for m in second.project_ignored}
        self.assertEqual(sorted(refused), sorted(set(names) - {"a.py"}))
        self.assertIn("this project", refused["src/b.py"])             # under what you kept read-only
        self.assertIn("frozen/", refused["frozen/x.c"])
        self.assertEqual(len(second.ui.notices), len(refused))
        self.assertTrue(all("ignored" in n for n in second.ui.notices))
        shown = {x["path"]: x for x in G.Gate.permissions_info(second)["project"]["saved"]}
        self.assertIn("ignored", shown[".env"])
        self.assertEqual(shown["a.py"]["mark"], "w")
        self.assertNotIn("ignored", shown["a.py"])

    def test_what_is_refused_stays_in_the_file_until_you_remove_it(self):
        self.write([{"path": ".env", "folder": False, "mark": "w"}, {"path": "a.py", "folder": False, "mark": "w"}])
        second = self.fresh()
        second.set_mark("src", "r", folder=True, keep="project")        # another save must not lose the refused one
        self.assertEqual(sorted(m["path"] for m in self.kept()["marks"]), [".env", "a.py", "src"])
        got = second.remove_saved(".env", source="wrapper")
        self.assertEqual((got["path"], got["mark"]), (".env", "w"))
        self.assertEqual(sorted(m["path"] for m in self.kept()["marks"]), ["a.py", "src"])
        self.assertEqual(second.project_ignored, [])

    def test_a_file_that_is_not_what_hoplon_wrote_is_not_trusted(self):
        for text in ('{"marks": "x"}', '{"marks": [1, null, {"path": 3, "mark": "w"}, {"path": "../x", "mark": "w"}, '
                     '{"path": "/etc", "mark": "r"}, {"path": "ok", "mark": "x"}, {"path": "", "mark": "w"}]}', "{}"):
            path = G.project_choices_file(self.probe.cfg, self.root)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(text)
            with self.subTest(text=text):
                second = self.fresh()
                self.assertEqual((second.project_marks, second.project_ignored), ([], []))

    def test_a_file_that_cant_be_read_applies_nothing_and_asks_nothing_over_it(self):
        path = G.project_choices_file(self.probe.cfg, self.root)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("{not json")
        second = self.fresh()
        self.assertEqual(second.project_marks, [])
        self.assertTrue(second.project_saved)
        self.assertFalse(second.first_ask_due())
        self.assertTrue(any("can't be read" in n for n in second.ui.notices), second.ui.notices)


class TestRemove(Base):
    def test_remove_forgets_a_kept_choice_at_once_and_for_the_next_run(self):
        self.probe.set_mark("src", "r", folder=True, source="wrapper", keep="project")
        self.probe.set_mark("a.py", "w", source="wrapper", keep="project")
        got = self.probe.remove_saved("src", source="wrapper", id="p1")
        self.assertEqual((got["path"], got["mark"], got["changed"]), ("src", "r", True))
        self.assertEqual(G.Gate.read_only_why(self.probe, "src/b.py"), None)
        self.assertEqual([m["path"] for m in self.kept()["marks"]], ["a.py"])
        self.assertEqual(self.fresh().project_marks, [("a.py", False, "w")])
        rows = [r for r in self.probe.audit.rows if r["event"] == "permission_remove"]
        self.assertEqual([(r["path"], r["mark"], r["scope"], r["by"], r["source"], r["id"]) for r in rows],
                         [("src", "r", "project", "user", "wrapper", "p1")])

    def test_what_isnt_kept_cant_be_removed_and_a_session_mark_is_not_a_kept_one(self):
        self.probe.set_mark("a.py", "r", source="wrapper")                        # this session only
        for path in ("a.py", "nothing", "../x", ""):
            with self.subTest(path=path):
                with self.assertRaises(G.HoplonError):
                    self.probe.remove_saved(path)
        self.assertEqual([r["event"] for r in self.probe.audit.rows], ["permission_mark"])

    def test_the_project_read_only_file_is_not_a_kept_choice_and_stays(self):
        with self.assertRaises(G.HoplonError):
            self.probe.remove_saved("frozen")
        self.assertIn("frozen/", [r[2] for r in G.Gate.read_only_rules(self.probe)])


class TestTheScreenSaysWhereEachRuleComesFrom(Base):
    def test_read_only_rules_name_their_source(self):
        self.probe.profile.read_only = ["*.log"]
        self.probe.set_mark("src", "r", folder=True, keep="project")
        self.probe.set_mark("a.py", "r")
        info = G.Gate.permissions_info(self.probe)
        got = {r["pattern"]: r["source"] for r in info["files"][0]["read_only"]}
        self.assertEqual(got, {"*.log": "your profile", "frozen/": ".hoplon/read-only", "src/": "this project",
                               "a.py": "this session"})
        self.assertEqual(info["files"][0]["writable_from"], [{"path": "./", "source": "hoplon's default"}])

    def test_writable_paths_in_a_work_copy_say_default_project_or_session(self):
        scratch = types.SimpleNamespace(writable_paths=lambda: ["src/", "a.py", "docs/"])
        self.probe.work = types.SimpleNamespace(scratch=scratch, listed=None, home=self.probe.wd,
                                                tree=types.SimpleNamespace(branch="b"),
                                                setup={"writable": ["src", "a.py"]})
        self.probe.project_marks.append(("src", True, "w"))
        info = G.Gate.permissions_info(self.probe)
        self.assertEqual({x["path"]: x["source"] for x in info["files"][1]["writable_from"]},
                         {"src/": "this project", "a.py": "the list the session started with", "docs/": "this session"})


class TestTheFirstTimeQuestion(Base):
    def setUp(self):
        super().setUp()
        os.remove(os.path.join(self.root, ".hoplon", "read-only"))
        self.probe = self.fresh()

    def test_it_is_due_only_with_nothing_kept_and_no_read_only_list(self):
        self.assertTrue(self.probe.first_ask_due())
        self.probe.first_asked = True
        self.assertFalse(self.probe.first_ask_due())
        self.assertFalse(self.fresh(read_only=["*.log"]).first_ask_due())                  # your profile's list
        open(os.path.join(self.root, ".hoplon", "read-only"), "w").write("frozen/\n")
        self.assertFalse(self.fresh().first_ask_due())                                      # the project's list
        os.remove(os.path.join(self.root, ".hoplon", "read-only"))
        child = self.fresh()
        child.agent = "p1"
        self.assertFalse(child.first_ask_due())                                             # never a sub-agent
        busy = self.fresh()
        busy.work = types.SimpleNamespace(scratch=None, listed=None, home=busy.wd)
        self.assertFalse(busy.first_ask_due())
        self.assertFalse(G.Gate.first_ask_due(types.SimpleNamespace(agent=None)))           # nowhere to keep it

    def test_one_key_keeps_todays_defaults_and_the_gate_behaves_exactly_as_before(self):
        def state(p):
            return (G.Gate.permissions_info(p)["files"], [r[2:] for r in G.Gate.read_only_rules(p)],
                    p.project_writable(), [p.path_mark(G.split_rel(x), G.Gate.read_only_rules(p))
                                           for x in ("a.py", "src/b.py", "new.py", "data/d.csv")])
        before = state(self.probe)
        res = self.probe.first_ask_answer([], source="wrapper")
        self.assertEqual((res["kept"], res["refused"]), ([], []))
        self.assertEqual(state(self.probe), before)
        self.assertEqual(self.kept()["marks"], [])
        second = self.fresh()                                                               # next run: no question, same gate
        self.assertFalse(second.first_ask_due())
        self.assertEqual(state(second), before)
        rows = [r for r in self.probe.audit.rows if r["event"] == "permission_save"]
        self.assertEqual([(r["mark"], r["scope"], r["by"], r["source"]) for r in rows],
                         [("defaults", "project", "user", "wrapper")])

    def test_it_is_asked_once(self):
        self.probe.first_ask_answer([], source="wrapper")
        with self.assertRaises(G.HoplonError):
            self.probe.first_ask_answer(["a.py"], source="wrapper")
        self.assertEqual(self.kept()["marks"], [])

    def test_paths_you_give_are_kept_writable_each_checked_as_set_mark_checks_it(self):
        res = self.probe.first_ask_answer(["src/", "a.py", ".env", "id_rsa"], source="wrapper")
        self.assertEqual(res["kept"], ["src/", "a.py"])
        self.assertEqual(sorted(r["path"] for r in res["refused"]), [".env", "id_rsa"])
        self.assertEqual(self.fresh().project_writable(), [("src", True), ("a.py", False)])
        rows = [r for r in self.probe.audit.rows if r["event"] == "permission_save"]
        self.assertEqual([(r["path"], r["mark"], r["scope"], r["by"]) for r in rows],
                         [("src", "w", "project", "user"), ("a.py", "w", "project", "user")])

    def test_when_every_path_is_refused_the_answer_is_still_kept_so_it_is_not_asked_again(self):
        res = self.probe.first_ask_answer([".env"], source="wrapper")
        self.assertEqual((res["kept"], len(res["refused"])), ([], 1))
        self.assertFalse(self.fresh().first_ask_due())

    def test_a_sub_agent_cant_answer_it(self):
        child = self.fresh()
        child.agent = "p1"
        with self.assertRaises(G.HoplonError):
            child.first_ask_answer([], source="x")
        self.assertEqual(self.files(), [])


class TestTheReplAsksOnce(Base):
    def setUp(self):
        super().setUp()
        os.remove(os.path.join(self.root, ".hoplon", "read-only"))
        self.probe = self.fresh()

    def ask(self, answer):
        out = io.StringIO()
        with mock.patch("builtins.input", side_effect=answer if isinstance(answer, BaseException) else [answer]) as inp, \
                contextlib.redirect_stdout(out):
            G.Repl.ask_first_time(types.SimpleNamespace(e=self.probe))
        return out.getvalue(), inp.call_count

    def test_enter_keeps_the_defaults_and_it_is_not_asked_again(self):
        out, asked = self.ask("")
        self.assertEqual(asked, 1)
        self.assertIn("your folder", out)
        self.assertIn("the whole folder is writable (hoplon's default)", out)
        self.assertEqual(self.kept()["marks"], [])
        self.assertEqual(self.ask("")[1], 0)                      # kept: no second question in this run or the next
        self.assertEqual(self.fresh().first_ask_due(), False)

    def test_paths_are_kept_and_a_refused_one_is_said(self):
        out, _ = self.ask("src/ .env 'a.py'")
        self.assertEqual([m["path"] for m in self.kept()["marks"]], ["src", "a.py"])
        self.assertIn("kept for this project: src/, a.py", out)
        self.assertIn(".env", out)

    def test_n_and_end_of_input_keep_nothing(self):
        for answer in ("n", EOFError()):
            with self.subTest(answer=answer):
                probe = self.probe = self.fresh()
                self.ask(answer)
                self.assertEqual(self.files(), [])
        self.assertTrue(self.fresh().first_ask_due())             # asked again next time

    def test_a_run_with_a_prompt_has_no_repl_so_it_never_asks(self):
        with mock.patch("builtins.input", side_effect=AssertionError("asked")):
            G.Repl.ask_first_time(types.SimpleNamespace(e=types.SimpleNamespace(first_ask_due=lambda: False)))
        main = open(os.path.join(REPO, "hoplon_core", "front.py")).read()
        self.assertEqual(main.count("ask_first_time"), 2)          # defined, and called only from Repl.run


class TestNothingTheModelOrTheSandboxUsesReachesTheFile(Base):
    def test_the_file_is_outside_the_project_so_the_file_tools_cant_name_it(self):
        self.probe.set_mark("src", "r", folder=True, keep="project")
        (path,) = self.files()
        self.assertFalse(os.path.realpath(path).startswith(os.path.realpath(self.root) + os.sep))
        for rel in (path, os.path.relpath(path, self.root), "~/x"):
            with self.subTest(rel=rel):
                with self.assertRaises(ValueError):                  # absolute, '..' and ~ are refused before any disk
                    G.split_rel(rel)
        os.symlink(path, os.path.join(self.root, "peek.json"))        # a link in the project to it
        os.symlink(os.path.dirname(path), os.path.join(self.root, "peekdir"))
        for rel in ("peek.json", "peekdir/" + os.path.basename(path)):
            with self.subTest(link=rel):
                with self.assertRaises((ValueError, OSError)):
                    self.probe.wd.read(rel)
                with self.assertRaises((ValueError, OSError)):
                    self.probe.wd.write(rel, "{}")
        with open(path) as f:
            self.assertIn('"src"', f.read())                          # untouched

    def test_no_tool_the_model_can_call_and_no_handler_names_the_save_or_the_remove(self):
        self.assertFalse([n for n in G.BY_TOOL if "keep" in n or "save" in n or "project" in n or "permission" in n])
        src = ""
        for part in ("tools", "files", "sandbox", "turn"):
            with open(os.path.join(REPO, "hoplon_core", part + ".py")) as f:
                src += f.read()
        for name in ("project_put", "remove_saved", "first_ask_answer", "save_project_choices", "project_write",
                     "project_choices_file", "load_project_choices"):
            self.assertNotIn(name, src)

    def test_a_work_copy_of_the_project_has_nothing_of_it(self):
        self.probe.set_mark("src", "r", folder=True, keep="project")
        (path,) = self.files()
        folder = G.Folder(self.root, test_work_setup.Box())
        scratch = G.Scratch.create(folder, folder.parse("r ./\nw a.py\n", "scratch"))
        self.addCleanup(scratch.remove)
        seen = [os.path.join(b, n) for b, _, names in os.walk(scratch.home) for n in names]
        self.assertTrue(seen)
        self.assertFalse([p for p in seen if os.path.basename(path) in p or "/projects/" in p])
        for p in seen:
            if "/.git/" not in p:
                with open(p, errors="replace") as f:
                    self.assertNotIn('"marks"', f.read(), p)

    def test_a_kept_path_in_the_start_list_is_a_w_line_only_for_what_is_there_and_allowed(self):
        self.probe.set_mark("src", "w", folder=True, keep="project")
        self.probe.set_mark("a.py", "w", keep="project")
        folder = G.Folder(self.root, test_work_setup.Box(), writable=self.probe.project_writable() + [("gone.py", False)])
        text = folder.text("scratch")
        self.assertIn("w  src/", text)
        self.assertIn("w  a.py", text)
        self.assertNotIn("gone.py", text)
        self.assertEqual(folder.text("init").count("w  "), 0)                 # git here has no w
        self.assertIn(("w", "src", True), folder.parse(text, "scratch"))
        self.assertEqual(text.splitlines()[0], "r  ./")                       # something kept: it replaces hoplon's default
        plain = G.Folder(self.root, test_work_setup.Box()).text("scratch")    # nothing kept: hoplon's default, w ./ alone
        self.assertEqual((plain.splitlines()[0], plain.count("w  ")), ("w  ./", 1))


class FromHoplon(AllowBase):
    """Each start makes a new config home, so what was kept (and logged) is carried over by hand: a restart."""

    def setUp(self):
        super().setUp()
        self.kept_files, self.logged = {}, []

    def keys(self):
        return glob.glob(os.path.join(self.home, "projects", "*.json"))

    def audit_all(self):
        return self.logged + (self.audit() if os.path.exists(os.path.join(self.home, "audit.log")) else [])

    def session(self, turns, steps, files=FILES):
        root = self.project(files)
        if hasattr(self, "home") and os.path.isdir(self.home):
            self.logged = self.audit_all()
            self.kept_files = {os.path.basename(k): open(k).read() for k in self.keys()}
        with FakeAPI(turns) as api:
            g = self.start(api)
            for name, text in self.kept_files.items():
                os.makedirs(os.path.join(self.home, "projects"), exist_ok=True)
                with open(os.path.join(self.home, "projects", name), "w") as f:
                    f.write(text)
            first = g.until("hello")
            steps(g, first)
            g.close()
        return root, api


class TestKeepFromHoplon(FromHoplon):
    """hoplon --json, in a temporary HOME: keep, restart, the sandbox."""

    def test_keep_restart_and_the_rules_are_back(self):
        def first(g, hello):
            g.send({"type": "permissions", "mark": "r", "path": "a.txt", "scope": "project"})
            ev = g.until("permissions")
            self.assertEqual((ev["result"]["keep"], ev["result"]["mark"]), ("project", "r"))
            self.assertIn({"pattern": "a.txt", "source": "this project"}, ev["files"][0]["read_only"])
            self.assertEqual(ev["project"]["saved"], [{"path": "a.txt", "mark": "r", "source": "this project"}])
        root, _ = self.session([], first)
        self.assertEqual(len(self.keys()), 1)
        self.assertFalse(os.path.exists(os.path.join(root, ".hoplon", "projects")))

        def second(g, hello):
            self.assertIn({"pattern": "a.txt", "source": "this project"}, hello["read_only"]["rules"])
            g.send({"type": "user", "text": "edit it"})
            g.until("done")
        turns = [call("edit_file", path="a.txt", old_text="hi", new_text="no", reason="r"), reply("ok")]
        _, api = self.session(turns, second)
        self.assertTrue(any("read-only" in t and "this project" in t for t in self.tool_replies(api)), self.tool_replies(api))
        with open(os.path.join(root, "a.txt")) as f:
            self.assertEqual(f.read(), "hi\n")
        rows = [r for r in self.audit_all() if r["event"] == "permission_save"]
        self.assertEqual([(r["path"], r["mark"], r["scope"], r["by"], r["source"]) for r in rows],
                         [("a.txt", "r", "project", "user", "wrapper")])

        def third(g, hello):
            g.send({"type": "permissions", "remove": "a.txt"})
            ev = g.until("permissions")
            self.assertEqual(ev["project"]["saved"], [])
            self.assertNotIn("a.txt", [r["pattern"] for r in ev["files"][0]["read_only"]])
        self.session([], third)
        self.assertEqual([(r["path"], r["scope"], r["by"]) for r in self.audit_all() if r["event"] == "permission_remove"],
                         [("a.txt", "project", "user")])

        def fourth(g, hello):
            self.assertNotIn("a.txt", [r["pattern"] for r in hello["read_only"]["rules"]])
        self.session([], fourth)

    def test_a_kept_w_is_on_the_list_a_work_session_starts_from(self):
        def first(g, hello):
            g.send({"type": "permissions", "mark": "w", "path": "docs/", "scope": "project"})
            self.assertEqual(g.until("permissions")["result"]["keep"], "project")
        self.session([], first)

        def second(g, hello):
            g.send({"type": "work", "task": "t"})
            err = g.until("error")
            self.assertEqual(err["code"], "work_setup")
            lines = err["setup"]["scratch"]["list"].splitlines()
            self.assertIn("r  ./", lines)
            self.assertTrue(any(ln.startswith("w  docs/") for ln in lines), lines)
            self.assertEqual(err["setup"]["scratch"]["writable"], ["docs"])
        self.session([], second)

    def test_what_is_refused_at_load_is_not_writable_in_the_start_list(self):
        def first(g, hello):
            g.send({"type": "permissions", "mark": "w", "path": "src/", "scope": "project"})
            g.until("permissions")
        self.session([], first)
        (key,) = self.keys()
        data = json.load(open(key))
        data["marks"] += [{"path": ".secret-notes", "folder": False, "mark": "w"},
                          {"path": "locked.txt", "folder": False, "mark": "w"}]
        json.dump(data, open(key, "w"))

        def second(g, hello):
            g.send({"type": "work", "task": "t"})
            sc = g.until("error")["setup"]["scratch"]
            self.assertEqual(sc["writable"], ["src"])
            g.send({"type": "permissions"})
            shown = {x["path"]: x for x in g.until("permissions")["project"]["saved"]}
            self.assertIn("ignored", shown[".secret-notes"])
            self.assertIn("ignored", shown["locked.txt"])
            self.assertNotIn("ignored", shown["src/"])
            self.assertEqual(len([e for e in g.events if e["type"] == "notice" and "ignored" in e.get("message", "")]), 2)
        self.session([], second)

    def test_the_sandbox_is_never_given_the_file_or_its_directory(self):
        def first(g, hello):
            g.send({"type": "permissions", "mark": "r", "path": "a.txt", "scope": "project"})
            g.until("permissions")
        self.session([], first)
        turns = [call("run_in_sandbox", command="ls -a", reason="look"), reply("ok")]

        def second(g, hello):
            g.send({"type": "user", "text": "look"})
            g.until("done")
        self.session(turns, second)
        calls = self.podman_calls()
        self.assertTrue(calls)
        (key,) = self.keys()
        for args in calls:
            for a in args:
                for part in (os.path.basename(key), os.path.dirname(key), os.path.dirname(os.path.dirname(key))):
                    self.assertNotIn(part, a)

    def test_a_bad_request_is_refused(self):
        def steps(g, hello):
            for msg in ({"mark": "r", "path": "a.txt", "scope": "forever"}, {"scope": "project"},
                        {"remove": ""}, {"remove": 4}, {"remove": "a.txt", "mark": "w"}, {"first": "yes"},
                        {"first": [3]}, {"first": [""]}, {"first": [], "mark": "w", "path": "a.txt"}):
                g.send({"type": "permissions", **msg})
                self.assertEqual(g.until("error")["code"], "bad_message", msg)
            g.send({"type": "permissions", "remove": "a.txt"})
            self.assertEqual(g.until("error")["code"], "permissions")           # nothing is kept for it
            g.send({"type": "permissions", "first": []})                         # and nothing is waiting to be asked
            self.assertEqual(g.until("error")["code"], "permissions")
        self.session([], steps)
        self.assertEqual(self.keys(), [])


class TestFirstTimeFromHoplon(FromHoplon):
    PLAIN = {"a.txt": "hi\n", "src/s.txt": "old\n"}

    def test_it_is_asked_once_one_answer_keeps_todays_defaults_and_it_is_not_asked_again(self):
        def steps(g, hello):
            self.assertIn("permissions_save", hello["features"])
            ev = g.until("permissions_first")
            self.assertEqual(len(ev["defaults"]), 2)
            g.send({"type": "permissions", "first": []})
            got = g.until("permissions")
            self.assertEqual(got["result"]["kept"], [])
            self.assertEqual(got["files"][0]["writable"], ["./"])
            self.assertFalse(got["project"]["first_time"])
        self.session([], steps, self.PLAIN)
        self.assertEqual(len(self.keys()), 1)
        self.assertEqual(json.load(open(self.keys()[0]))["marks"], [])

        def again(g, hello):
            g.send({"type": "permissions"})
            g.until("permissions")
            self.assertNotIn("permissions_first", [e["type"] for e in g.events])
        self.session([], again, self.PLAIN)
        self.assertEqual([(r["mark"], r["scope"], r["by"]) for r in self.audit_all() if r["event"] == "permission_save"],
                         [("defaults", "project", "user")])

    def test_paths_it_is_answered_with_are_kept_and_a_refused_one_is_said(self):
        def steps(g, hello):
            g.until("permissions_first")
            g.send({"type": "permissions", "first": ["src/", ".env"]})
            got = g.until("permissions")
            self.assertEqual((got["result"]["kept"], [r["path"] for r in got["result"]["refused"]]), (["src/"], [".env"]))
        self.session([], steps, dict(self.PLAIN, **{".env": "x\n"}))
        self.assertEqual([m["path"] for m in json.load(open(self.keys()[0]))["marks"]], ["src"])

    def test_it_is_not_asked_when_the_project_has_a_read_only_list(self):
        def steps(g, hello):
            g.send({"type": "permissions"})
            g.until("permissions")
            self.assertNotIn("permissions_first", [e["type"] for e in g.events])
        self.session([], steps, dict(self.PLAIN, **{".hoplon/read-only": "a.txt\n"}))
        self.assertEqual(self.keys(), [])

    def test_it_is_not_asked_in_a_run_with_a_prompt(self):
        self.project(self.PLAIN)
        with FakeAPI([reply("ok")]) as api:
            g = self.start(api)
            g.close()       # reads what it prints: unread, a full pipe would keep it from ending
        self.assertEqual(self.keys(), [])

    def test_unanswered_it_changes_nothing(self):
        def steps(g, hello):
            g.until("permissions_first")
            g.send({"type": "permissions"})
            self.assertTrue(g.until("permissions")["project"]["first_time"])
        self.session([], steps, self.PLAIN)
        self.assertEqual(self.keys(), [])


class TestSubAgentsCantKeepOrRemove(test_agents.AgentCase):
    pair = test_agents.TestIsolation.pair

    def test_a_sub_agents_engine_refuses_every_form_and_shares_what_is_kept_read_only(self):
        with FakeAPI([]) as api:
            parent, child = self.pair(api)
            self.assertIs(child.project_marks, parent.project_marks)
            for kw in ({"keep": "project"}, {}):
                with self.assertRaises(G.HoplonError) as cm:
                    child.set_mark("a.py", "r", source="wrapper", **kw)
                self.assertIn("a sub-agent can't change permissions", str(cm.exception))
            for fn, args in ((child.remove_saved, ("a.py",)), (child.first_ask_answer, ([],))):
                with self.assertRaises(G.HoplonError) as cm:
                    fn(*args)
                self.assertIn("a sub-agent can't change permissions", str(cm.exception))
            self.assertFalse(child.first_ask_due())
            parent.project_marks.append(("a.py", False, "r"))
            self.assertIn(("a.py", "this project"), [(r[2], r[3]) for r in child.read_only_rules()])


class TestTheTuiAsksYou(unittest.TestCase):
    def model(self, features=("files", "permissions", "permissions_save")):
        m = C.Model()
        m.handle({"type": "hello", "version": "1", "endpoint": {"name": "e", "model": "m"}, "features": list(features)})
        m.outbox.clear()
        return m

    def answer(self, m, key):
        C.App.answer(types.SimpleNamespace(m=m), key)

    def test_project_w_and_r_and_remove_ask_first_and_only_y_sends(self):
        m = self.model()
        m.command("/permissions project r src/")
        self.assertEqual((m.ask["kind"], m.ask["scope"], m.ask["path"]), ("permission", "project", "src"))
        self.assertIn("for this project", m.ask["question"])
        self.assertEqual(m.outbox, [])
        self.answer(m, "y")
        self.assertEqual(m.outbox, [{"type": "permissions", "mark": "r", "path": "src", "folder": True, "scope": "project"}])
        m.outbox.clear()
        m.command("/permissions remove src")
        self.assertEqual(m.ask["kind"], "permission_remove")
        self.answer(m, "n")
        self.assertEqual((m.outbox, m.ask), ([], None))
        m.command("/permissions remove src")
        self.answer(m, "y")
        self.assertEqual(m.outbox, [{"type": "permissions", "remove": "src"}])
        m.outbox.clear()
        m.command("/permissions w docs/")                  # for this session: no scope in what is sent
        self.answer(m, "y")
        self.assertEqual(m.outbox, [{"type": "permissions", "mark": "w", "path": "docs", "folder": True}])

    def test_a_hoplon_that_cant_keep_says_so(self):
        m = self.model(("files", "permissions"))
        m.command("/permissions project r src")
        self.assertIsNone(m.ask)
        self.assertIn("can't change permissions for a project", " ".join(text_of(b) for b in m.blocks[-3:]))

    def test_the_first_time_question_is_a_card_and_n_sends_nothing(self):
        m = self.model()
        m.handle({"type": "permissions_first", "defaults": ["your folder: ./ is writable", "a work copy: nothing"]})
        self.assertEqual(m.ask["kind"], "permission_first")
        self.assertIn("your folder", m.ask["question"])
        self.answer(m, "n")
        self.assertEqual((m.outbox, m.ask), ([], None))
        m.handle({"type": "permissions_first", "defaults": []})
        self.answer(m, "y")
        self.assertEqual(m.outbox, [{"type": "permissions", "first": []}])
        m2 = self.model(("files", "permissions"))                 # a hoplon that can't keep the answer isn't asked
        m2.handle({"type": "permissions_first", "defaults": []})
        self.assertIsNone(m2.ask)

    def test_the_screen_shows_sources_and_what_is_kept(self):
        m = self.model()
        m.command("/permissions")
        m.handle({"type": "permissions", "files": [{"place": "folder", "label": "your folder", "writable": ["./"],
                                                     "asks": True, "read_only": [{"pattern": "src/", "source": "this project"}],
                                                     "writable_from": [{"path": "./", "source": "hoplon's default"}],
                                                     "hidden": ["x"], "data": []}],
                  "commands": {}, "edits": {"mode": "ask"}, "own": "commands you run yourself are not held",
                  "project": {"saved": [{"path": "src/", "mark": "r", "source": "this project"},
                                        {"path": ".env", "mark": "w", "source": "this project", "ignored": "secret"}]}})
        out = " ".join(" ".join(text_of(b) for b in m.blocks[-14:]).split())
        self.assertIn("./ (hoplon's default)", out)
        self.assertIn("src/ (this project)", out)
        self.assertIn("kept for this project (outside it): read-only src/; writable .env (ignored: secret)", out)


if __name__ == "__main__":
    unittest.main()
