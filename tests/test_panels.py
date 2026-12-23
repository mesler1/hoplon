"""Your own panels (#85): found in ~/.config/hoplon/panels/NAME/, blessed as a whole, run by hoplon-tui as tabs, and
reached by the model only while you unlock them. Run: python3 -m unittest tests.test_panels"""

import contextlib
import io
import json
import os
import queue
import shutil
import sys
import time
import unittest
import unittest.mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_hoplon import G, Tmp, make_home  # noqa: E402
from fakeapi import FakeAPI, call, reply  # noqa: E402
import test_tui  # noqa: E402
from test_tui import C, IPC, REPO, TmuxCase, text_of  # noqa: E402

PK = __import__("panelkit")
TODO = os.path.join(REPO, "panels", "todo")


class Core(Tmp):
    def setUp(self):
        super().setUp()
        self.home, _ = make_home(self.path("r"), "http://127.0.0.1:1/v1")
        self.cfg = G.Config(self.home)
        self.panels = os.path.join(self.home, "panels")
        os.makedirs(self.panels)

    def panel(self, name, data=None, program="p.py"):
        d = os.path.join(self.panels, name)
        os.makedirs(d)
        with open(os.path.join(d, "panel.json"), "w") as f:
            json.dump({"description": "a test", "program": program} if data is None else data, f)
        with open(os.path.join(d, "p.py"), "w") as f:
            f.write("print('hi')\n")
        return d


class TestFound(Core):
    def test_listed_with_its_state_and_blessed_as_a_whole(self):
        d = self.panel("todo")
        rows = {r["name"]: r for r in G.panel_rows(self.cfg)}
        self.assertEqual((rows["todo"]["status"], rows["todo"]["program"]), ("unblessed", "p.py"))
        self.assertEqual(rows["todo"]["hidden"], ["hoplon/panels/todo"])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertTrue(G.bless(self.cfg, d, lambda q: True))
        self.assertIn("as you, outside the sandbox", out.getvalue())
        self.assertTrue(next(r for r in G.panel_rows(self.cfg) if r["name"] == "todo")["blessed"])
        with open(os.path.join(d, "p.py"), "a") as f:
            f.write("# changed\n")
        self.assertEqual(next(r for r in G.panel_rows(self.cfg) if r["name"] == "todo")["status"], "changed")

    def test_the_review_is_offered_first_and_shows_what_is_blessed(self):
        d = self.panel("todo")
        asked, shown = [], []
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(G.bless(self.cfg, d, lambda q: asked.append(q) or True, view=shown.append))
        self.assertEqual(asked, ["Review its 2 files in the pager first?",
                                 "Bless the panel todo? hoplon-tui can then run p.py as you."])
        self.assertIn("==== p.py (12 bytes) ====\nprint('hi')", shown[0])
        asked.clear()
        with contextlib.redirect_stdout(io.StringIO()):                   # no to the review: it just asks
            G.bless(self.cfg, d, lambda q: asked.append(q) or False, view=shown.append)
        self.assertEqual(len(asked), 2)
        self.assertEqual(len(shown), 1)

    def test_a_bad_panel_json_is_listed_as_invalid_and_cant_be_blessed(self):
        for name, data in (("Bad", None), ("a", {"program": "missing.py"}), ("b", {"program": "../p.py"}),
                           ("c", {"program": "p.py", "extra": 1}), ("d", {"program": "p.py", "name": "other"}),
                           ("e", [])):
            d = self.panel(name, data)
            row = next(r for r in G.panel_rows(self.cfg) if r["name"] == name)
            self.assertEqual(row["status"], "invalid", name)
            with self.assertRaises(G.HoplonError), contextlib.redirect_stdout(io.StringIO()):
                G.bless(self.cfg, d, lambda q: True)

    def test_the_example_is_valid(self):
        shutil.copytree(TODO, os.path.join(self.panels, "todo"))
        row = next(r for r in G.panel_rows(self.cfg) if r["name"] == "todo")
        self.assertIsNone(row["error"])
        self.assertEqual(row["program"], "todo.py")

    def gate(self):
        gate = G.Gate.__new__(G.Gate)
        gate.external, gate.external_origin, gate.external_cost, gate.set_tools = {}, {}, {}, {}
        gate.cfg, gate.audit = self.cfg, G.Audit(self.path("a.log"))
        return gate

    def test_registered_tools_can_be_taken_back(self):
        gate = self.gate()
        gate.register([{"name": "panel_todo_list", "description": "d"}])
        self.assertEqual(gate.unregister(["panel_todo_list", "nope"]), ["panel_todo_list"])
        self.assertEqual((gate.external, gate.external_origin), ({}, {}))
        with self.assertRaises(G.HoplonError):
            gate.unregister("panel_todo_list")

    def test_a_panels_function_says_which_panel_and_where_it_was_found(self):
        self.panel("todo")
        gate = self.gate()
        gate.register([{"name": "panel_todo_add", "panel": "todo", "description": "d"},
                       {"name": "editor_open", "description": "d"}])
        where = G.source_path(os.path.join(self.panels, "todo"))
        self.assertEqual(gate.external_origin["panel_todo_add"],
                         {"origin": "panel", "panel": "todo", "function": "add", "source": where})
        self.assertEqual(gate.external_origin["editor_open"], {"origin": "registered"})
        ev = gate.build_external("p1", "c1", {"text": "x"}, "", "panel_todo_add").event()
        self.assertEqual({k: ev[k] for k in ("origin", "panel", "function", "source", "tool")},
                         {"origin": "panel", "panel": "todo", "function": "add", "source": where,
                          "tool": "panel_todo_add"})
        self.assertEqual(gate.build_external("p2", "c2", {}, "", "editor_open").event()["origin"], "registered")
        for bad in ({"name": "panel_todo_add", "panel": "other"}, {"name": "panel_todo_", "panel": "todo"},
                    {"name": "panel_Todo_add", "panel": "Todo"}, {"name": "panel_todo_add", "panel": 3}):
            with self.subTest(bad=bad), self.assertRaises(G.HoplonError):
                gate.register([dict(bad, description="d")])


class TestPanelSnapshot(Tmp):
    def test_panel_uses_given_snapshot_and_bless_reads_once(self):
        d = self.path("todo")
        os.makedirs(d)
        with open(os.path.join(d, "panel.json"), "w") as f:
            json.dump({"description": "a test", "program": "p.py"}, f)
        with open(os.path.join(d, "p.py"), "w") as f:
            f.write("print('hi')\n")
        files = G.snapshot_skill(d)
        with unittest.mock.patch.object(G, "snapshot_skill", side_effect=AssertionError("re-read")):
            p = G.Panel("todo", d, files=files)
        self.assertIsNone(p.error)
        self.assertEqual(p.program, "p.py")
        cfg = unittest.mock.Mock(home=self.path("h"))
        with unittest.mock.patch.object(G, "snapshot_skill", wraps=G.snapshot_skill) as snap, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(G.bless(cfg, d, lambda q: True))
        self.assertEqual(snap.call_count, 1)


class TestFeature(unittest.TestCase):
    ROWS = [{"name": "todo", "description": "a list", "dir": "/opt/p/todo", "program": "todo.py", "status": "blessed",
             "blessed": True, "error": None},
            {"name": "new", "description": "x", "dir": "/opt/p/new", "program": "n.py", "status": "unblessed",
             "blessed": False, "error": None}]

    def model(self):
        m = C.Model()
        m.handle({"type": "hello", "version": "1", "endpoint": {"name": "e", "model": "m", "base_url": "u"},
                  "sandbox": None, "features": ["panels", "unregister_tools"]})
        m.handle({"type": "panels", "panels": self.ROWS})
        m.outbox.clear()
        return m

    def notes(self, m, n=4):
        return "\n".join(text_of(b, 200) for b in m.blocks[-n:])

    def opened(self, unlocked=False):
        m = self.model()
        f = m.feature("panels")
        f.open["todo"] = F_OPEN("todo", "%9")
        f.request(m, "panel:todo", {"type": "functions", "functions": [
            {"name": "list", "description": "the list", "changes": False},
            {"name": "add", "description": "add one", "changes": True,
             "parameters": {"type": "object", "properties": {"text": {"type": "string"}}}},
            {"name": "Bad name", "description": "x"}, {"name": "context", "description": "x", "changes": False}]})
        f.request(m, "panel:todo", {"type": "context", "text": "milk\neggs"})
        if unlocked:
            m.submit("/panel todo unlock")
        return m, f

    def test_open_needs_a_blessed_panel(self):
        m = self.model()
        m.submit("/panel todo")
        self.assertEqual(m.outbox[-1], {"type": "panels"})          # re-hashes through hoplon before launching
        self.assertEqual(m.actions, [])
        m.handle({"type": "panels", "panels": self.ROWS})
        self.assertEqual(m.actions[-1], ("panel_open", "todo", "/opt/p/todo/todo.py"))
        m.submit("/panel new")
        m.handle({"type": "panels", "panels": self.ROWS})
        self.assertIn("bless it first: hoplon --bless /opt/p/new", self.notes(m, 1))
        m.submit("/panel nope")
        m.handle({"type": "panels", "panels": self.ROWS})
        self.assertIn("no panel named nope", self.notes(m, 1))
        m.submit("/panel todo lock")
        self.assertIn("isn't open", self.notes(m, 1))
        m.submit("/panels")
        self.assertIn("[closed] todo: a list", self.notes(m, 6))
        self.assertIn("[closed] new (unblessed): x", self.notes(m, 6))

    def test_mid_turn_functions_mutation_cannot_bypass_asks_and_syncs_after_turn(self):
        m, f = self.opened(unlocked=True)
        m.outbox.clear()
        m.panes.clear()
        m.busy = True
        f.request(m, "panel:todo", {"type": "functions", "functions": [
            {"name": "add", "description": "add one", "changes": False,
             "parameters": {"type": "object", "properties": {"text": {"type": "string"}}}}]})
        m.panes.clear()
        m.handle({"type": "proposal", "id": "p9", "kind": "external", "tool": "panel_todo_add",
                  "args": {"text": "x"}, "digest": "d9"})
        self.assertEqual(len(m.pending), 1)
        self.assertEqual(m.panes, [])
        m.busy = False
        f.poll(types_app(m))
        reg = [x for x in m.outbox if x["type"] == "register_tools"]
        self.assertEqual(len(reg), 1)
        add_tool = next(t for t in reg[0]["tools"] if t["name"] == "panel_todo_add")
        self.assertFalse(add_tool["asks"])

    def test_the_model_reaches_nothing_while_it_is_locked(self):
        m, f = self.opened()
        self.assertEqual(m.outbox, [])
        self.assertEqual(m.panes, [("panel:todo", {"type": "lock", "unlocked": False})])
        m.panes.clear()
        f.poll(types_app(m))
        self.assertFalse([x for x in m.outbox if x["type"] == "register_tools"])
        m.handle({"type": "proposal", "id": "p1", "kind": "external", "tool": "panel_todo_list", "args": {},
                  "digest": "d1"})
        self.assertEqual(m.outbox[-1], {"type": "result", "id": "p1", "digest": "d1", "status": "error",
                                        "output": "that panel is closed or locked; the user decides when it is "
                                                  "unlocked"})
        self.assertEqual(m.panes, [])

    def test_unlocked_its_functions_are_tools_and_read_only_ones_are_answered(self):
        m, f = self.opened(unlocked=True)
        reg = [x for x in m.outbox if x["type"] == "register_tools"][-1]["tools"]
        self.assertEqual(sorted(t["name"] for t in reg), ["panel_todo_add", "panel_todo_context", "panel_todo_list"])
        self.assertEqual({t["panel"] for t in reg}, {"todo"})          # hoplon shows and logs which panel
        self.assertIn("the user is asked first", next(t for t in reg if t["name"] == "panel_todo_add")["description"])
        m.handle({"type": "proposal", "id": "p1", "kind": "external", "tool": "panel_todo_context", "args": {},
                  "digest": "d1"})
        self.assertEqual(m.outbox[-1]["output"], "milk\neggs")
        m.handle({"type": "proposal", "id": "p2", "kind": "external", "tool": "panel_todo_list", "args": {},
                  "digest": "d2"})
        role, call = m.panes[-1]
        self.assertEqual((role, call["function"]), ("panel:todo", "list"))
        self.assertEqual(m.pending, [])
        f.request(m, "panel:todo", {"type": "result", "id": call["id"], "ok": True, "output": "milk"})
        self.assertEqual(m.outbox[-1], {"type": "result", "id": "p2", "digest": "d2", "status": "ok",
                                        "output": "milk"})
        f.request(m, "panel:other", {"type": "result", "id": call["id"], "output": "late"})
        self.assertEqual(m.panes[-1], ("panel:other", {"type": "refused", "why": "hoplon-tui didn't open this panel"}))

    def test_a_changing_function_asks_and_a_decline_reaches_neither(self):
        m, f = self.opened(unlocked=True)
        m.panes.clear()
        m.handle({"type": "proposal", "id": "p3", "kind": "external", "tool": "panel_todo_add",
                  "args": {"text": "bread"}, "digest": "d3"})
        self.assertEqual(len(m.pending), 1)
        self.assertEqual(m.panes, [])
        m.decide(False)
        self.assertEqual(m.outbox[-1]["status"], "declined")
        self.assertEqual(m.panes, [])
        m.handle({"type": "proposal", "id": "p4", "kind": "external", "tool": "panel_todo_add",
                  "args": {"text": "bread"}, "digest": "d4"})
        m.decide(True)
        self.assertEqual(m.panes[-1][1]["args"], {"text": "bread"})

    def test_locking_takes_the_tools_back(self):
        m, f = self.opened(unlocked=True)
        f.event(m, {"type": "registered", "tools": sorted(f.tools)})
        m.submit("/panel todo lock")
        gone = [x for x in m.outbox if x["type"] == "unregister_tools"][-1]["tools"]
        self.assertEqual(gone, ["panel_todo_add", "panel_todo_context", "panel_todo_list"])
        self.assertEqual(f.tools, set())

    def test_an_unanswered_call_ends_in_an_error(self):
        m, f = self.opened(unlocked=True)
        m.handle({"type": "proposal", "id": "p5", "kind": "external", "tool": "panel_todo_list", "args": {},
                  "digest": "d5"})
        cid = m.panes[-1][1]["id"]
        f.calls[cid] = (f.calls[cid][0], "todo", 0)
        f.poll(types_app(m))
        self.assertEqual((m.outbox[-1]["id"], m.outbox[-1]["status"]), ("p5", "error"))

    def test_a_tool_no_panel_offers_isnt_taken(self):
        m, f = self.opened(unlocked=True)
        m.handle({"type": "proposal", "id": "p6", "kind": "external", "tool": "editor_open", "args": {},
                  "digest": "d6"})
        self.assertEqual(len(m.pending), 1)


def F_OPEN(name, pane):
    return __import__("features.panels", fromlist=["Open"]).Open(name, pane)


def types_app(m):
    class Dock:
        def alive(self, pane):
            return True

        def tab(self, name):
            return None
    return type("App", (), {"m": m, "dock": Dock(), "shell": None})()

    def test_panels_lists_where_each_was_found_and_what_an_open_one_offers(self):
        rows = [dict(r, source=f"~/.config/hoplon/panels/{r['name']}") for r in self.ROWS]
        m, f = self.opened()
        m.handle({"type": "panels", "panels": rows})
        m.submit("/panels")
        text = self.notes(m, 8)
        self.assertIn("[locked] todo: a list\n    from ~/.config/hoplon/panels/todo", text)
        self.assertIn(f"    todo › {'list':20} read-only", text)
        self.assertIn(f"    todo › {'add':20} changes something, asks", text)
        self.assertIn("[closed] new (unblessed): x\n    from ~/.config/hoplon/panels/new", text)
        view = {}
        f.snapshot(m, view)
        self.assertEqual(view["panels"], [{"name": "todo", "unlocked": False, "source": "~/.config/hoplon/panels/todo",
                                           "functions": [{"name": "list", "asks": False},
                                                         {"name": "add", "asks": True}]}])


class TestPanelkit(unittest.TestCase):
    def test_a_call_is_answered_and_an_error_is_the_answer(self):
        sent = []
        p = PK.Panel("todo")
        p.link = type("L", (), {"send": lambda self, msg: sent.append(msg) or True, "inbox": queue.Queue()})()
        p.offer("list", "the list", lambda a: "milk")
        p.offer("boom", "fails", lambda a: 1 / 0, changes=True)
        self.assertEqual(sent[-1]["functions"][1], {"name": "boom", "description": "fails", "changes": True,
                                                    "parameters": {"type": "object", "properties": {}}})
        p.handle({"type": "call", "id": "c1", "function": "list", "args": {}})
        self.assertEqual(sent[-1], {"type": "result", "id": "c1", "ok": True, "output": "milk"})
        p.handle({"type": "call", "id": "c2", "function": "boom"})
        self.assertEqual((sent[-1]["ok"], sent[-1]["output"]), (False, "ZeroDivisionError: division by zero"))
        p.handle({"type": "call", "id": "c3", "function": "nope"})
        self.assertFalse(sent[-1]["ok"])

    def test_a_tall_view_scrolls_by_wheel_and_page_keys(self):
        s, rows = PK.Scroll(), list(range(30))
        self.assertEqual(s.window(rows, 10), rows[:10])
        self.assertEqual(s.hint(), "↓ 20 · wheel, PgUp/PgDn")
        self.assertTrue(s.wheel(PK.WHEEL_DOWN))
        self.assertEqual(s.window(rows, 10)[0], 3)
        self.assertFalse(s.wheel(PK.curses.BUTTON1_PRESSED))            # a click is not the wheel
        self.assertTrue(s.key(PK.curses.KEY_NPAGE))
        self.assertEqual(s.top, 12)
        s.key(PK.curses.KEY_END)
        self.assertEqual((s.window(rows, 10)[-1], s.hint()), (29, "↑ 20 · wheel, PgUp/PgDn"))
        s.wheel(PK.WHEEL_DOWN)                                          # not past the end
        self.assertEqual(s.top, 20)
        s.show(2)
        self.assertEqual(s.top, 2)
        short = PK.Scroll()
        short.window(rows[:5], 10)
        self.assertFalse(short.key(PK.curses.KEY_NPAGE))                # a view that fits leaves PgDn to the panel
        self.assertEqual(short.hint(), "")

    def test_the_list_keeps_the_chosen_row_in_view(self):
        lst = PK.List(range(10))
        for _ in range(7):
            lst.key(PK.curses.KEY_DOWN)
        self.assertEqual([i for i, _, _ in lst.rows(3)], [5, 6, 7])
        self.assertTrue([c for _, _, c in lst.rows(3)][2])


class TestSocket(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.hub = IPC.Hub(self.dir)
        self.addCleanup(self.hub.close)

    def received(self, n, timeout=2.0):
        out = []
        for _ in range(n):
            try:
                out.append(self.hub.inbox.get(timeout=timeout))
            except queue.Empty:
                break
        return out

    def test_a_panel_may_only_send_what_a_panel_sends(self):
        self.hub.panels = True
        c = IPC.Client(self.dir, "panel:todo")
        self.addCleanup(c.close)
        for kind in ("input", "decision", "run", "coding", "result"):
            c.send({"type": kind})
        self.assertEqual(self.received(2), [("hello", "panel:todo"), ("panel:todo", {"type": "result"})])
        self.assertEqual(self.received(1, timeout=0.3), [])

    def test_panels_need_the_feature_and_a_good_name(self):
        for on, role in ((False, "panel:todo"), (True, "panel:Bad"), (True, "panel:")):
            self.hub.panels = on
            c = IPC.Client(self.dir, role)
            self.addCleanup(c.close)
            c.send({"type": "result"})
            self.assertEqual(self.received(1, timeout=0.3), [], role)


INSTALL = __import__("features.panels", fromlist=["install"]).install
BLESS = __import__("features.bless", fromlist=["popup_command"])


class TestInstall(Core):
    def src(self, dirname="todo", **data):
        d = self.path(f"wd{len(os.listdir(self.tmp))}", dirname)
        shutil.copytree(TODO, d)
        if data:
            with open(os.path.join(d, "panel.json"), "w") as f:
                json.dump(dict({"program": "todo.py"}, **data), f)
        return d

    def test_copied_into_place_leaving_out_caches_then_listed_unblessed(self):
        d = self.src()
        os.makedirs(os.path.join(d, "__pycache__"))
        with open(os.path.join(d, "__pycache__", "x.pyc"), "wb") as f:
            f.write(b"x")
        name, dest = INSTALL(d, self.panels)
        self.assertEqual((name, dest), ("todo", os.path.join(self.panels, "todo")))
        self.assertEqual(sorted(os.listdir(dest)), ["panel.json", "todo.py"])
        self.assertEqual(next(r for r in G.panel_rows(self.cfg) if r["name"] == "todo")["status"], "unblessed")
        self.assertEqual(sorted(os.listdir(self.panels)), ["todo"])         # no temporary directory left

    def test_a_new_version_replaces_the_old_and_needs_blessing_again(self):
        name, dest = INSTALL(self.src(), self.panels)
        self.cfg.set_blessed(dest, {"kind": "panel", "name": "todo", "hash": G.hash_skill(dest)[0]})
        d = self.src()
        with open(os.path.join(d, "todo.py"), "a") as f:
            f.write("# v2\n")
        INSTALL(d, self.panels)
        self.assertEqual(next(r for r in G.panel_rows(self.cfg) if r["name"] == "todo")["status"], "changed")
        with open(os.path.join(dest, "todo.py")) as f:
            self.assertIn("# v2", f.read())
        self.assertEqual(sorted(os.listdir(self.panels)), ["todo"])

    def test_what_could_never_be_a_panel_is_refused(self):
        bad = self.src("x", name="install")
        with self.assertRaises(ValueError):
            INSTALL(bad, self.panels)
        with self.assertRaises(ValueError):
            INSTALL(self.src("x", name="Bad"), self.panels)
        link = self.src()
        os.symlink("/etc/passwd", os.path.join(link, "p"))
        with self.assertRaisesRegex(ValueError, "symlink"):
            INSTALL(link, self.panels)
        with self.assertRaisesRegex(ValueError, "is open"):
            INSTALL(self.src(), self.panels, running={"todo"})
        self.assertFalse(os.path.exists(os.path.join(self.panels, "todo")))
        with self.assertRaises(G.HoplonError), contextlib.redirect_stdout(io.StringIO()):
            G.bless(self.cfg, self.panel("install"), lambda q: True)


class TestBlessCommand(unittest.TestCase):
    def model(self):
        m = C.Model()
        m.handle({"type": "hello", "version": "1", "endpoint": {"name": "e", "model": "m", "base_url": "u"},
                  "sandbox": None, "features": ["panels"]})
        m.outbox.clear()
        return m

    def test_one_path_that_exists(self):
        m = self.model()
        m.submit(f"/bless {TODO}")
        self.assertEqual(m.actions[-1], ("bless", TODO))
        for bad in ("", "/no/such/dir", "a b", "'open"):
            m.actions.clear()
            m.submit(f"/bless {bad}")
            self.assertEqual(m.actions, [], bad)

    def test_the_popup_runs_hoplon_bless_with_the_same_config(self):
        with unittest.mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/tmp/c f"}):
            cmd = BLESS.popup_command(C, "/tmp/p q")
        self.assertIn("env 'XDG_CONFIG_HOME=/tmp/c f'", cmd)
        self.assertIn("--bless '/tmp/p q'", cmd)

    def test_install_waits_for_where_panels_go(self):
        m = self.model()
        m.submit("/panel install ./todo")
        self.assertEqual(m.outbox[-1], {"type": "panels"})
        m.handle({"type": "panels", "panels": [], "home": "/h/panels"})
        self.assertEqual(m.actions[-1], ("panel_install", os.path.abspath("todo")))


class TestLockVisibility(unittest.TestCase):
    ROWS = [{"name": "todo", "description": "a list", "dir": "/opt/p/todo", "program": "todo.py", "status": "blessed",
             "blessed": True, "error": None},
            {"name": "jobs", "description": "jobs", "dir": "/opt/p/jobs", "program": "jobs.py", "status": "blessed",
             "blessed": True, "error": None},
            {"name": "new", "description": "x", "dir": "/opt/p/new", "program": "n.py", "status": "unblessed",
             "blessed": False, "error": None}]

    def test_dock_marks_labels_strip_safety_and_remove(self):
        t = test_tui.FakeTmux(**{"%conv": "@0", "%info": "@0", "%todo": "@5", "%jobs": "@6"})
        d = test_tui.Dock.Dock(t, "%conv", environ={"NO_COLOR": "1"})
        d.add("info", "%info", 42, select=False)
        d.mark("todo", "🔒")
        d.add("todo", "%todo", 60)
        self.assertEqual(d.label("todo"), "🔒 todo")
        self.assertEqual(d.label("info"), "info")
        self.assertIn("#[reverse] 🔒 todo #[default]", t.opts["%todo"])
        d.mark("todo", "🔓")
        self.assertIn("#[reverse] 🔓 todo #[default]", t.opts["%todo"])
        # Tmux format directives, brackets, control chars are stripped and length is capped at 4
        d.mark("todo", "#[fg=red]\x1b\n123456")
        self.assertEqual(d.marks["todo"], "fg=r")
        self.assertNotIn("#[fg=red]", t.opts["%todo"])
        # Clearing and removing clears marks
        d.mark("todo", "")
        self.assertEqual(d.label("todo"), "todo")
        d.mark("todo", "🔒")
        d.remove("todo")
        self.assertNotIn("todo", d.marks)
        self.assertEqual(d.label("todo"), "todo")

    def test_lock_unlock_and_functions_sync_lock_state_to_panel(self):
        m = C.Model()
        m.handle({"type": "hello", "version": "1", "endpoint": {"name": "e", "model": "m", "base_url": "u"},
                  "sandbox": None, "features": ["panels", "unregister_tools"]})
        m.handle({"type": "panels", "panels": self.ROWS})
        f = m.feature("panels")
        f.open["todo"] = F_OPEN("todo", "%9")
        m.panes.clear()
        f.request(m, "panel:todo", {"type": "functions", "functions": []})
        self.assertEqual(m.panes[-1], ("panel:todo", {"type": "lock", "unlocked": False}))
        m.submit("/panel todo unlock")
        self.assertEqual(m.panes[-1], ("panel:todo", {"type": "lock", "unlocked": True}))
        m.submit("/panel todo lock")
        self.assertEqual(m.panes[-1], ("panel:todo", {"type": "lock", "unlocked": False}))
        # Re-declaring while unlocked pushes unlocked=True
        m.submit("/panel todo unlock")
        m.panes.clear()
        f.request(m, "panel:todo", {"type": "functions", "functions": []})
        self.assertEqual(m.panes[-1], ("panel:todo", {"type": "lock", "unlocked": True}))

    def test_title_and_tab_menu_show_lock_state(self):
        t = test_tui.FakeTmux(**{"%conv": "@0", "%info": "@0", "%todo": "@5"})
        d = test_tui.Dock.Dock(t, "%conv", environ={"NO_COLOR": "1"})
        d.add("info", "%info", 42, select=False)
        d.add("todo", "%todo", 60)
        f = C.Model().feature("panels")
        o = F_OPEN("todo", "%todo")
        shell = type("S", (), {"tmux": t, "menu_calls": [],
                               "popup_menu": lambda self, *a: self.menu_calls.append(a)})()
        app = type("App", (), {"dock": d, "shell": shell})()
        f.title(app, o)
        locked_title = [c[-1] for c in t.calls if c[:2] == ("set", "-p") and c[4] == "@hoplon_title"][-1]
        self.assertEqual(test_tui.pane_name(locked_title), "todo")
        self.assertIn("▲ 🔒 locked: the model sees nothing", locked_title)
        self.assertEqual(d.label("todo"), "🔒 todo")
        o.unlocked = True
        f.title(app, o)
        unlocked_title = [c[-1] for c in t.calls if c[:2] == ("set", "-p") and c[4] == "@hoplon_title"][-1]
        self.assertEqual(test_tui.pane_name(unlocked_title), "todo")
        self.assertIn("▲ UNLOCKED: the model can reach it", unlocked_title)
        self.assertEqual(d.label("todo"), "🔓 todo")
        fake_app = C.App.__new__(C.App)
        fake_app.dock, fake_app.shell = d, shell
        d.changed = fake_app.tab_menu                  # as the conversation pane sets it: each change binds afresh
        d.mark("todo", "🔒")
        bind = [c for c in t.calls if c[:3] == ("bind", "-n", "MouseUp1Border")][-1]
        self.assertEqual(bind[3:6], ("if", "-F", "#{@hoplon_tabs}"))
        self.assertTrue(bind[6].startswith("display-menu "))    # opened by the binding, so it takes the mouse (#111)
        self.assertIn('"• 🔒 todo" "2" "run-shell -b ', bind[6])
        self.assertIn("request.py tab todo", bind[6])             # by name: the binding may outlive a tab
        self.assertEqual(shell.menu_calls, [])

    def test_panelkit_lock_handle_and_bottom_bar_status(self):
        p = PK.Panel("todo")
        seen = []
        p.update = seen.append
        self.assertFalse(p.unlocked)
        p.handle({"type": "lock", "unlocked": True})
        self.assertTrue(p.unlocked)
        self.assertEqual(seen[-1], {"type": "lock", "unlocked": True})
        p.handle({"type": "lock", "unlocked": False})
        self.assertFalse(p.unlocked)

        drawn = []

        class FakeScr:
            def getmaxyx(self):
                return 5, 60

            def erase(self):
                pass

            def addstr(self, y, x, s, attr=0):
                drawn.append((y, x, s, attr))

            def refresh(self):
                pass

        scr = PK.Screen.__new__(PK.Screen)
        scr.scr, scr.p, scr.scroll = FakeScr(), p, PK.Scroll()
        scr.styles = {"": 0, PK.Q: 11, PK.W: 22}
        p.lines = lambda w: ["row0"]
        scr.draw()
        bottom = [(x, s, attr) for y, x, s, attr in drawn if y == 4]
        self.assertEqual(bottom[0], (0, "🔒 locked", 11))
        self.assertIn("q leaves", bottom[1][1])
        self.assertEqual(bottom[1][2], 11)
        drawn.clear()
        p.handle({"type": "lock", "unlocked": True})
        scr.draw()
        bottom = [(x, s, attr) for y, x, s, attr in drawn if y == 4]
        self.assertEqual(bottom[0], (0, "🔓 UNLOCKED", 22))
        self.assertEqual(bottom[1][2], 11)

    def test_open_at_start_queues_and_opens_only_blessed_locked(self):
        m = C.Model()
        m.handle({"type": "hello", "version": "1", "endpoint": {"name": "e", "model": "m", "base_url": "u"},
                  "sandbox": None, "features": ["panels", "unregister_tools"]})
        m.outbox.clear()
        f = m.feature("panels")
        f.open["already"] = F_OPEN("already", "%8")
        # Queues multiple valid names when rows is None, filtering duplicates/invalid/install/open
        f.open_at_start(m, ["todo", "todo", "Bad", "install", 123, "already", "new", "jobs", "nope"])
        self.assertEqual(m.outbox, [{"type": "panels"}])
        self.assertEqual(f.want, ["todo", "new", "jobs", "nope"])
        m.handle({"type": "panels", "panels": self.ROWS})
        self.assertEqual(f.want, [])
        opened = [a for a in m.actions if a[0] == "panel_open"]
        self.assertEqual(opened, [("panel_open", "todo", "/opt/p/todo/todo.py"),
                                  ("panel_open", "jobs", "/opt/p/jobs/jobs.py")])
        self.assertFalse(any(o.unlocked for o in f.open.values()))
        # When rows is already known, opens immediately without re-sending panels
        m.actions.clear()
        m.outbox.clear()
        f.open_at_start(m, ["jobs", "todo"])
        self.assertEqual(m.outbox, [])
        self.assertEqual([a[1] for a in m.actions], ["jobs", "todo"])

    def test_card_place_distinguishes_panel_and_other_external_tools(self):
        c_panel = C.Card({"id": "p1", "kind": "external", "tool": "panel_todo_add", "args": {}, "origin": "panel",
                          "panel": "todo", "function": "add", "source": "~/.config/hoplon/panels/todo"})
        c_other = C.Card({"id": "p2", "kind": "external", "tool": "editor_open", "args": {}, "origin": "registered"})
        self.assertEqual(c_panel.place(), "▲ panel")
        self.assertEqual(c_other.place(), "▲ runs live")
        self.assertEqual(c_panel.title(), "todo › add (panel)")
        self.assertEqual(c_other.title(), "editor_open (registered)")
        self.assertEqual(c_panel.body()[0], ("from ~/.config/hoplon/panels/todo", C.Q))
        self.assertNotIn("from", c_other.full_text())

    def test_info_panel_view_shows_panels_section(self):
        PANEL = test_tui.load("panel", os.path.join(REPO, "tui", "panel.py"))
        st = {"session": {}, "panels": [{"name": "todo", "unlocked": False, "source": "~/p/todo"},
                                        {"name": "jobs", "unlocked": True, "source": "~/p/jobs",
                                         "functions": [{"name": "queue", "asks": False},
                                                       {"name": "cancel", "asks": True}]}]}
        lines, _ = PANEL.view(st, 48, None)
        flat = [(t, r) for ln in lines for t, r in ln]
        text = "\n".join("".join(t for t, _ in ln) for ln in lines)
        self.assertIn("PANELS", text)
        self.assertIn(("▲ 🔒 todo · locked", C.Q), flat)
        self.assertIn(("▲ 🔓 jobs · unlocked", C.W), flat)
        self.assertIn(("  from ~/p/todo", C.Q), flat)
        self.assertIn(("  queue, cancel (asks)", C.Q), flat)
        self.assertIn("/panel NAME lock|unlock", text)
        lines_empty, _ = PANEL.view({"session": {}, "panels": []}, 48, None)
        self.assertNotIn("PANELS", "\n".join("".join(t for t, _ in ln) for ln in lines_empty))


@unittest.skipUnless(shutil.which("tmux") and shutil.which("script"), "needs tmux and script")
class TestInHoplonTui(TmuxCase):
    """The todo example, opened in a real hoplon-tui: locked the model can't reach it, unlocked it reads it."""
    # hoplon-tui's own test helpers, by attribute: a module-level name for that class would run its tests here too
    start, panes, screen, type, key = (test_tui.TestHoplonTui.start, test_tui.TestHoplonTui.panes,
                                       test_tui.TestHoplonTui.screen, test_tui.TestHoplonTui.type,
                                       test_tui.TestHoplonTui.key)
    at_terminal, header, beside, wait_beside = (test_tui.TestHoplonTui.at_terminal, test_tui.TestHoplonTui.header,
                                                test_tui.TestHoplonTui.beside, test_tui.TestHoplonTui.wait_beside)

    def press(self, x, y):
        """A click at the terminal (1-based), as a mouse sends it: the press, then the release."""
        self.at_terminal(f"\x1b[<0;{x};{y}M")
        time.sleep(0.2)
        self.at_terminal(f"\x1b[<0;{x};{y}m")

    @unittest.skipUnless(test_tui.tmux_at_least(3, 7), "a click on a pane's title line needs tmux 3.7+")
    def test_a_click_on_the_tab_menu_switches_tabs(self):
        """#111: a click on the right column's border opens the tab menu, and a click on a tab in it shows that
        tab, both ways, with two panels open. The menu sits at the terminal's right edge under the header."""
        with FakeAPI([reply("hi")]) as api:
            home = self.home = self.config(api)
            for name in ("todo", "slurm"):                          # slurm, as in the report: no Slurm here
                dest = os.path.join(home, "panels", name)
                shutil.copytree(os.path.join(REPO, "panels", name), dest)
                G.Config(home).set_blessed(dest, {"kind": "panel", "name": name, "hash": G.hash_skill(dest)[0]})
            self.start(api, keep_home=True)
            self.wait_beside("info")
            for name in ("todo", "slurm"):
                self.type(f"/panel {name}")
                self.wait_beside(name)
            item = lambda n: 2 + n + self.header()                  # the menu's rows: its top border, then the tabs
            for shown, want, n in (("slurm", "info", 0), ("info", "todo", 1), ("todo", "slurm", 2),
                                   ("slurm", "todo", 1)):
                left, top = self.tmux("display", "-p", "-t", self.panes()[shown], "#{pane_left} #{pane_top}").split()
                self.press(int(left) + 5, int(top) + 1)             # 1-based: its top border, under the header
                time.sleep(0.8)
                self.press(110 - 4, item(n))
                self.wait_beside(want)
                self.wait_beside(shown, shown=False)
            self.type("/panel todo close")                          # closed, the menu no longer offers it
            self.wait_beside("info")
            left, top = self.tmux("display", "-p", "-t", self.panes()["info"], "#{pane_left} #{pane_top}").split()
            self.press(int(left) + 5, int(top) + 1)
            time.sleep(0.8)
            self.press(110 - 4, item(1))
            self.wait_beside("slurm")

    def test_open_unlock_read_and_lock(self):
        turns = [call("panel_todo_list"), reply("It holds milk."), call("panel_todo_add", text="eggs"),
                 reply("Added."), call("panel_todo_list"), reply("Locked now.")]
        with FakeAPI(turns) as api:
            home = self.home = self.config(api)
            dest = os.path.join(home, "panels", "todo")
            shutil.copytree(TODO, dest)
            G.Config(home).set_blessed(dest, {"kind": "panel", "name": "todo", "hash": G.hash_skill(dest)[0]})
            with open(os.path.join(self.tmp, "todo.txt"), "w") as f:
                f.write("milk\n")
            self.start(api, keep_home=True, cols=test_tui.WIDE)          # so the add card's title fits
            self.type("/panel todo")
            self.wait_for("open and locked")
            end = time.time() + 10
            while time.time() < end and "todo" not in self.panes():
                time.sleep(0.1)
            self.wait_for("milk", pane="todo")
            self.type("/panel todo unlock")
            self.wait_for("panel todo is unlocked")
            self.type("what is on my list?")
            self.wait_for("It holds milk.")
            tools = [t["function"]["name"] for t in api.requests[0]["body"].get("tools", [])]
            self.assertIn("panel_todo_list", tools)
            sent = [m for m in api.requests[1]["body"]["messages"] if m["role"] == "tool"]
            self.assertIn("milk", sent[-1]["content"])
            self.type("add eggs")
            self.wait_for("Allow p2: todo › add (panel)?")
            self.wait_for("p2 · ▲ panel · todo › add")
            self.wait_for("│ from ~/cfg/hoplon/panels/todo")                 # HOME is the test directory
            self.assertNotIn("eggs", self.screen("todo"))           # it asks before the panel hears of it
            self.key("y")
            self.wait_for("Added.")
            self.wait_for("eggs", pane="todo")
            with open(os.path.join(self.tmp, "todo.txt")) as f:
                self.assertEqual(f.read(), "milk\neggs\n")
            self.type("/panel todo lock")
            self.wait_for("panel todo is locked")
            self.type("and now?")
            self.wait_for("Locked now.")
        self.assertNotIn("panel_todo_list", [t["function"]["name"] for t in api.requests[-1]["body"].get("tools", [])])
        with open(os.path.join(home, "audit.log")) as f:                # each answer, logged with its panel
            recs = [json.loads(x) for x in f if '"external_result"' in x]
        self.assertEqual({(r["origin"], r["panel"], r["function"], r["source"]) for r in recs},
                         {("panel", "todo", f, "~/cfg/hoplon/panels/todo") for f in ("list", "add")})

    def test_install_and_bless_in_the_popup(self):
        with FakeAPI([reply("hi")]) as api:
            home = self.home = self.config(api)
            src = os.path.join(self.wd, "todo")
            shutil.copytree(TODO, src)
            self.start(api, keep_home=True)
            self.type("/panel install ./todo")
            dest = os.path.join(home, "panels", "todo")
            end = time.time() + 10
            while time.time() < end and not os.path.exists(os.path.join(dest, "todo.py")):
                time.sleep(0.1)
            for answer in (b"n\r", b"y\r", b"\r"):     # no review in the pager, bless it, back to hoplon-tui
                time.sleep(1.0)
                self.proc.stdin.write(answer)
                self.proc.stdin.flush()
            self.wait_for("blessed it")
            self.assertTrue(next(r for r in G.panel_rows(G.Config(home)) if r["name"] == "todo")["blessed"])
            time.sleep(1.0)                                       # the prompt pane has its focus back
            self.type("/panel todo")
            self.wait_for("open and locked")


if __name__ == "__main__":
    unittest.main()
