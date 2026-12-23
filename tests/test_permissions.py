"""The permissions screen (issue 9, part 3a): the rules in force, read from the gate's own state, and a change to a
path's mark for this session that only you can make, and that is audited. A mark you set takes effect in the file
tools, the sandbox's read-only mounts and :merge, which all read Gate.read_only_rules; in a temporary tree, w goes
through Gate.allow_path, the one way a path is allowed there. No tool, and no sub-agent's engine, can change a mark.

Run: python3 -m unittest tests.test_permissions
"""

import importlib.machinery
import importlib.util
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
import test_file_marks as FM  # noqa: E402
import test_hoplon as T  # noqa: E402
from test_tui import text_of  # noqa: E402
from test_work_allow import AllowBase, FILES  # noqa: E402

G = T.G


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(mod)
    return mod


C = load("conversation_for_permissions", os.path.join(REPO, "tui", "conversation.py"))
P = load("files_pane_for_permissions", os.path.join(REPO, "tui", "files.py"))


class Audit:
    def __init__(self):
        self.rows = []

    def log(self, event, **kw):
        self.rows.append(dict(event=event, **kw))


class Probe(FM.Probe):
    """The gate's own state a mark reads and changes, with nothing else."""

    def __init__(self, root, **kw):
        super().__init__(root, **kw)
        self.session_marks, self.audit, self.agent, self.edits, self.approved_files = [], Audit(), None, "ask", set()
        self.box = None

    def can_run(self):
        return False

    def edits_info(self):
        return {"mode": self.edits, "files": []}

    def stat(self, rel):
        return self.wd.stat(rel)


class TestTheGateKeepsTheMark(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="hoplon-perm-")
        self.addCleanup(shutil.rmtree, self.root, True)
        for rel in ("a.py", "src/b.py", "frozen/x.c", ".env", "id_rsa", ".hoplon/read-only"):
            os.makedirs(os.path.dirname(os.path.join(self.root, rel)), exist_ok=True)
            open(os.path.join(self.root, rel), "w").write("x\n")
        open(os.path.join(self.root, ".hoplon", "read-only"), "w").write("frozen/\n")
        self.probe = Probe(self.root)

    def mark(self, *a, **kw):
        return G.Gate.set_mark(self.probe, *a, **kw)

    def test_a_read_only_mark_is_what_the_file_tools_the_screen_and_the_mounts_all_see(self):
        got = self.mark("src", "r", folder=True, source="wrapper")
        self.assertEqual((got["mark"], got["scope"], got["changed"]), ("r", "folder", True))
        with self.assertRaises(ValueError) as cm:
            G.Gate.refuse_read_only(self.probe, "src/b.py")
        self.assertIn("this session", str(cm.exception))
        rules = G.Gate.read_only_rules(self.probe)              # what the sandbox's mounts and :merge read
        self.assertIn(("src/", "this session"), [(r[2], r[3]) for r in rules])
        self.assertEqual(self.probe.path_mark(["src", "b.py"], rules), "r")
        self.assertEqual(self.probe.path_mark(["a.py"], rules), "w")
        info = G.Gate.permissions_info(self.probe)
        self.assertIn({"pattern": "src/", "source": "this session"}, info["files"][0]["read_only"])

    def test_the_screen_and_the_gates_refusal_say_the_same_for_every_path(self):
        self.mark("a.py", "r")
        paths = ["a.py", "src/b.py", "frozen/x.c", ".env", "id_rsa", ".hoplon/read-only", "new.py"]
        rules = G.Gate.read_only_rules(self.probe)
        for p in paths:
            with self.subTest(path=p):
                self.assertEqual(self.probe.path_mark(G.split_rel(p), rules), FM.gate_says(self.probe, p))
        listed = {r["pattern"] for r in G.Gate.permissions_info(self.probe)["files"][0]["read_only"]}
        self.assertEqual(listed, {"frozen/", "a.py", ".hoplon/read-only"} & listed | {"frozen/", "a.py"})

    def test_w_takes_the_session_mark_off_but_never_the_saved_lists(self):
        self.mark("a.py", "r")
        self.assertTrue(self.mark("a.py", "w")["changed"])
        self.assertEqual(G.Gate.read_only_rules(self.probe)[-1][3] if self.probe.session_marks else "none", "none")
        for rel in ("frozen/x.c", "frozen"):
            with self.assertRaises(G.HoplonError, msg=rel) as cm:
                self.mark(rel, "w")
            self.assertIn("read-only", str(cm.exception))
        self.assertFalse(self.mark("a.py", "w")["changed"])      # already writable: nothing to do, nothing logged
        self.assertEqual([r["event"] for r in self.probe.audit.rows], ["permission_mark", "permission_mark"])

    def test_a_refused_w_leaves_an_earlier_session_mark_alone(self):
        self.probe.session_marks.append((".env", False))
        with self.assertRaises(G.HoplonError):
            self.mark(".env", "w")
        self.assertEqual(self.probe.session_marks, [(".env", False)])

    def test_hidden_and_secret_named_files_cant_be_made_writable_from_here(self):
        for rel in (".env", "id_rsa", ".hoplon/memory/m.md", ".git/config", ".hoplon/read-only"):
            with self.subTest(path=rel):
                with self.assertRaises(G.HoplonError):
                    self.mark(rel, "w")
        self.assertEqual((self.probe.session_marks, self.probe.audit.rows), ([], []))

    def test_a_mark_is_one_of_w_or_r_on_a_real_path_inside_the_folder(self):
        for args in (("a.py", "x"), ("../a.py", "r"), ("/etc/passwd", "r"), ("nothing.py", "r"), ("", "r"), (".", "r")):
            with self.subTest(args=args):
                with self.assertRaises(G.HoplonError):
                    self.mark(*args)
        self.assertEqual((self.probe.session_marks, self.probe.audit.rows), ([], []))

    def test_every_change_is_logged_as_the_users_with_where_it_came_from(self):
        self.mark("a.py", "r", source="wrapper", id="p3")
        self.mark("src", "r", folder=True, source=":permissions")
        rows = self.probe.audit.rows
        self.assertEqual([(r["event"], r["path"], r["mark"], r["scope"], r["by"], r["source"]) for r in rows],
                         [("permission_mark", "a.py", "r", "file", "user", "wrapper"),
                          ("permission_mark", "src", "r", "folder", "user", ":permissions")])
        self.assertEqual(rows[1]["read_only"], ["a.py", "src/"])
        self.assertEqual(rows[0]["id"], "p3")

    def test_a_pattern_in_a_name_marks_only_that_name(self):
        os.makedirs(os.path.join(self.root, "d"))
        for rel in ("a[1].py", "a1.py", "d/a[1].py"):
            open(os.path.join(self.root, rel), "w").write("x\n")
        self.mark("a[1].py", "r")
        rules = G.Gate.read_only_rules(self.probe)
        self.assertEqual([G.read_only_match(rules, p) is not None for p in ("a[1].py", "a1.py", "d/a[1].py")],
                         [True, False, False])

    def test_the_screen_says_commands_you_run_yourself_arent_held_to_these_rules(self):
        info = G.Gate.permissions_info(self.probe)
        self.assertIn("not held to these rules", info["own"])
        self.assertEqual(info["files"][0]["data"], [])           # none yet: data marks aren't given
        self.assertEqual(info["edits"]["mode"], "ask")
        self.assertEqual([p["place"] for p in info["files"]], ["folder"])


class TestNoToolAndNoSubAgentCanChangeAMark(test_agents.AgentCase):
    pair = test_agents.TestIsolation.pair

    def test_a_sub_agents_engine_refuses_and_leaves_the_parents_marks_alone(self):
        with FakeAPI([]) as api:
            parent, child = self.pair(api)
            self.assertIs(child.session_marks, parent.session_marks)        # it keeps to what you marked
            for mark in ("r", "w"):
                with self.assertRaises(G.HoplonError) as cm:
                    child.set_mark("a.py", mark, source="wrapper")
                self.assertIn("a sub-agent can't change permissions", str(cm.exception))
            self.assertEqual(parent.session_marks, [])
            parent.session_marks.append(("a.py", False))                    # a mark of yours reaches it at once
            self.assertEqual(child.read_only_rules()[-1][2:], ("a.py", "this session"))

    def test_nothing_a_model_can_call_reaches_set_mark(self):
        self.assertFalse([n for n in G.BY_TOOL if "mark" in n or "permission" in n])
        src = ""
        for part in ("tools", "files", "sandbox", "turn"):
            with open(os.path.join(REPO, "hoplon_core", part + ".py")) as f:
                src += f.read()
        self.assertNotIn("set_mark", src.replace("def set_mark", ""))
        with self.assertRaises(ValueError):
            G.Engine.build_allow(mock.Mock(), "p1", "c1", {}, "", "allow")


class TestFromHoplon(AllowBase):
    """hoplon --json: the request, in your folder and in a work session."""

    def run_json(self, turns, steps, work=False, writable="w src/\n"):
        root = self.project(FILES)
        with FakeAPI(turns) as api:
            g = self.start(api)
            g.until("hello")
            if work:
                self.begin(g, writable)
            steps(g)
            g.close()
        return root, api

    def test_the_screen_is_the_gates_own_state(self):
        def steps(g):
            g.send({"type": "permissions"})
            ev = g.until("permissions")
            folder = ev["files"][0]
            self.assertEqual((len(ev["files"]), folder["place"], folder["asks"]), (1, "folder", True))
            self.assertIn({"pattern": "locked.txt", "source": ".hoplon/read-only"}, folder["read_only"])
            self.assertEqual(folder["data"], [])
            self.assertTrue(ev["commands"]["sandboxed"] and ev["commands"]["offline"], ev["commands"])
            self.assertEqual(ev["edits"], {"mode": "ask", "files": []})
            self.assertIn("not held to these rules", ev["own"])
            self.assertNotIn("result", ev)
        self.run_json([], steps)

    def test_a_work_session_adds_its_copy_and_its_list(self):
        def steps(g):
            g.send({"type": "permissions"})
            ev = g.until("permissions")
            self.assertEqual([p["place"] for p in ev["files"]], ["folder", "work_copy"])
            work = ev["files"][1]
            self.assertEqual((work["writable"], work["asks"]), (["src/"], False))
            self.assertEqual(work["read_only"], ev["files"][0]["read_only"])
        self.run_json([call("propose_work_plan", goal="g", items=["one"])], steps, work=True)

    def test_r_takes_effect_in_the_file_tools_and_is_audited(self):
        turns = [call("edit_file", path="a.txt", old_text="hi", new_text="no", reason="r"), reply("ok")]

        def steps(g):
            g.send({"type": "permissions", "mark": "r", "path": "a.txt"})
            ev = g.until("permissions")
            self.assertEqual(ev["result"]["mark"], "r")
            self.assertIn({"pattern": "a.txt", "source": "this session"}, ev["files"][0]["read_only"])
            g.send({"type": "user", "text": "edit it"})
            g.until("done")
        root, api = self.run_json(turns, steps)
        self.assertTrue(any("read-only" in t and "this session" in t for t in self.tool_replies(api)),
                        self.tool_replies(api))
        with open(os.path.join(root, "a.txt")) as f:
            self.assertEqual(f.read(), "hi\n")
        rows = [r for r in self.audit() if r["event"] == "permission_mark"]
        self.assertEqual([(r["path"], r["mark"], r["by"], r["source"]) for r in rows],
                         [("a.txt", "r", "user", "wrapper")])

    def test_w_in_a_temporary_tree_is_the_same_allow_a_card_makes(self):
        def steps(g):
            g.send({"type": "permissions", "mark": "w", "path": "docs/"})
            ev = self.allowed(g)
            self.assertEqual((ev["allowed"], ev["writable"]), ("docs/", ["src/", "docs/"]))
            screen = g.until("permissions")
            self.assertEqual(screen["files"][1]["writable"], ["src/", "docs/"])
            self.assertEqual(screen["result"]["mark"], "w")
            g.send({"type": "permissions", "mark": "r", "path": "docs/d2.txt"})       # and one file of it back again
            self.assertIn({"pattern": "docs/d2.txt", "source": "this session"},
                          g.until("permissions")["files"][0]["read_only"])
        self.run_json([call("propose_work_plan", goal="g", items=["one"])], steps, work=True)
        got = [r for r in self.audit() if r["event"] == "work_allow"]
        self.assertEqual([(r["path"], r["scope"], r["by"], r["source"]) for r in got],
                         [("docs", "folder", "user", "wrapper")])
        self.assertEqual([r["path"] for r in self.audit() if r["event"] == "permission_mark"], ["docs/d2.txt"])

    def test_what_has_its_own_rules_is_refused_and_nothing_changes(self):
        def steps(g):
            for path in (".secret-notes", "locked.txt", ".git/config", "../x", "nodir/new.txt"):
                g.send({"type": "permissions", "mark": "w", "path": path})
                err = g.until("error")
                self.assertTrue(err["message"], path)
            g.send({"type": "permissions"})
            ev = g.until("permissions")
            self.assertEqual(ev["files"][1]["writable"], ["src/"])
            self.assertEqual([r["source"] for r in ev["files"][0]["read_only"]], [".hoplon/read-only"])
        self.run_json([call("propose_work_plan", goal="g", items=["one"])], steps, work=True)
        self.assertEqual([r for r in self.audit() if r["event"] in ("permission_mark", "work_allow")], [])

    def test_a_bad_request_is_refused(self):
        def steps(g):
            for msg in ({"mark": "x", "path": "a.txt"}, {"mark": "w"}, {"mark": "r", "path": ""},
                        {"mark": "r", "path": 5}, {"path": "a.txt"}, {"mark": "r", "path": "a.txt", "folder": "yes"}):
                g.send({"type": "permissions", **msg})
                self.assertEqual(g.until("error")["code"], "bad_message", msg)
        self.run_json([], steps)

    def test_no_tool_the_model_names_changes_a_mark(self):
        names = ("permissions", "permission", "set_mark", "mark_path", "propose_permission", "allow")
        turns = [call(n, path="a.txt", mark="w", reason="r") for n in names] + [reply("done")]

        def steps(g):
            g.send({"type": "user", "text": "go"})
            g.until("done")
        root, api = self.run_json(turns, steps)
        told = self.tool_replies(api)
        for n in names:
            self.assertTrue(any(f"unknown tool '{n}'" in t for t in told), (n, told))
        self.assertEqual([r for r in self.audit() if r["event"] in ("permission_mark", "work_allow")], [])


class TestTheFilesPaneKeyAsksYou(unittest.TestCase):
    def model(self, features=("files", "permissions")):
        m = C.Model()
        m.handle({"type": "hello", "version": "1", "endpoint": {"name": "e", "model": "m"},
                  "features": list(features)})
        m.outbox.clear()
        return m

    def tree(self):
        t = P.Tree()
        t.receive({"type": "listing", "path": ".", "entries": [
            {"name": "a.py", "kind": "file", "size": 1, "hidden": False, "mark": "w"},
            {"name": "src", "kind": "dir", "size": None, "hidden": False}]})
        return t

    def test_w_and_R_send_the_request_and_the_pane_changes_nothing(self):
        t = self.tree()
        t.sel = "a.py"
        self.assertEqual(t.key("w"), [{"type": "permission", "path": "a.py", "mark": "w", "folder": False}])
        self.assertEqual(t.key("R"), [{"type": "permission", "path": "a.py", "mark": "r", "folder": False}])
        t.sel = "src"
        self.assertEqual(t.key("R"), [{"type": "permission", "path": "src", "mark": "r", "folder": True}])

    def test_the_conversation_asks_and_only_your_y_sends_it_to_hoplon(self):
        m = self.model()
        m.request({"type": "permission", "path": "a.py", "mark": "r", "folder": False}, "files")
        self.assertEqual((m.ask["kind"], m.ask["mark"], m.ask["path"]), ("permission", "r", "a.py"))
        self.assertEqual(m.outbox, [])                                  # nothing goes to hoplon yet
        C.App.answer(types.SimpleNamespace(m=m), "n")
        self.assertEqual((m.outbox, m.ask), ([], None))
        m.request({"type": "permission", "path": "src", "mark": "w", "folder": True}, "files")
        C.App.answer(types.SimpleNamespace(m=m), "y")
        self.assertEqual(m.outbox, [{"type": "permissions", "mark": "w", "path": "src", "folder": True}])

    def test_only_the_files_pane_may_send_it_and_a_bad_one_asks_nothing(self):
        m = self.model()
        self.assertEqual({r for r in ("files", "panel", "pipe", "menu", "audit") if m.takes(r, "permission")}, {"files"})
        for msg in ({"type": "permission", "path": "../x", "mark": "w"}, {"type": "permission", "path": "a", "mark": "x"},
                    {"type": "permission", "path": ".", "mark": "w"}, {"type": "permission", "mark": "w"}):
            m.request(msg, "files")
            self.assertIsNone(m.ask, msg)
        m.request({"type": "permission", "path": "a.py", "mark": "w"}, "panel")        # not its to ask
        self.assertIsNone(m.ask)

    def test_a_hoplon_that_cant_do_it_says_so_and_a_sub_agents_copy_is_not_marked(self):
        m = self.model(features=["files"])
        m.request({"type": "permission", "path": "a.py", "mark": "w"}, "files")
        self.assertIsNone(m.ask)
        m = self.model()
        m.feature("files").shown = {"kind": "agent_copy", "agent": "a1", "path": "/x", "key": "k", "label": "l"}
        m.request({"type": "permission", "path": "a.py", "mark": "w"}, "files")
        self.assertIsNone(m.ask)

    def test_the_typed_command_asks_the_same_way_and_the_screen_is_shown_from_hoplons_words(self):
        m = self.model()
        m.command("/permissions r data/")
        self.assertEqual((m.ask["kind"], m.ask["path"], m.ask["folder"]), ("permission", "data", True))
        C.App.answer(types.SimpleNamespace(m=m), "y")
        self.assertEqual(m.outbox, [{"type": "permissions", "mark": "r", "path": "data", "folder": True}])
        m.handle({"type": "permissions", "files": [{"place": "folder", "label": "your folder", "writable": ["./"],
                  "asks": True, "read_only": [{"pattern": "data/", "source": "this session"}],
                  "hidden": ["names starting with a dot"], "data": []}],
                  "commands": {"sandboxed": True, "runs_itself": True, "offline": True, "engine": "podman"},
                  "edits": {"mode": "ask", "files": []}, "own": "commands you run yourself (the shell, !) are not held "
                  "to these rules", "result": {"note": "data is read-only for the rest of this session"}})
        text = " ".join(" ".join(text_of(b) for b in m.blocks[-12:]).split())
        self.assertIn("data/ (this session)", text)
        self.assertIn("not held to these rules", text)

    def test_a_change_makes_the_files_pane_list_again_without_pressing_r(self):
        """The marks it shows are of the old rules once a mark is changed (issue 47)."""
        m = self.model()
        m.command("/permissions r data/")
        C.App.answer(types.SimpleNamespace(m=m), "y")
        m.panes.clear()
        m.handle({"type": "permissions", "files": [], "result": {"path": "data", "mark": "r", "changed": True,
                                                                  "note": "data is read-only for the rest of this session"}})
        self.assertEqual(m.panes, [("files", {"type": "refresh"})])
        m.panes.clear()
        m.command("/permissions")                                       # only looking at the rules: nothing to list again
        m.handle({"type": "permissions", "files": []})
        self.assertEqual(m.panes, [])
        t = self.tree()
        t.pending["src"] = 1
        t.receive({"type": "listing", "path": "src", "entries": []})
        t.expanded.add("src")
        self.assertEqual(t.pending, {})
        self.assertEqual(t.receive({"type": "refresh"}), [{"type": "list", "path": "."}, {"type": "list", "path": "src"}])
        self.assertEqual(t.pending, {".": 1, "src": 1})                     # each ask is owed its own answer
        self.assertEqual(t.key("r"), [{"type": "list", "path": "."}, {"type": "list", "path": "src"}])   # as r did


if __name__ == "__main__":
    unittest.main()
