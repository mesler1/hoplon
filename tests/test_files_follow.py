"""The files pane says whose files it shows, and follows switches (issue 9, part 1).

hoplon (--json) says where the main agent's files are each time that changes, and announces a writing sub-agent's copy;
the files request can list that copy. The conversation pane keeps one place at a time and tells the files pane, which
heads its tree with it and drops a listing of another place. The tests here drive hoplon --json against the fake
endpoint, the conversation pane's Model, and the pane's tree (no curses); the pane and the info panel for real are in
tests/test_tui.py.

Run: python3 -m unittest tests.test_files_follow
"""

import importlib.machinery
import importlib.util
import os
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, "tui"))
from fakeapi import FakeAPI, call, reply, slow  # noqa: E402
from test_sandbox_runner import FakePodman  # noqa: E402
import test_agents  # noqa: E402
import test_work  # noqa: E402


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(mod)
    return mod


C = load("conversation_for_files_follow", os.path.join(REPO, "tui", "conversation.py"))
P = load("files_pane_for_files_follow", os.path.join(REPO, "tui", "files.py"))
PANEL = load("panel_for_files_follow", os.path.join(REPO, "tui", "panel.py"))


def places(events):
    return [(e["kind"], e["agent"], e.get("gone", False)) for e in events if e["type"] == "place"]


class TestHoplonSaysWhere(FakePodman):
    """hoplon --json: the place event, in order with the work events, and the files request that names a place."""

    def setUp(self):
        super().setUp()
        self.env.update(XDG_STATE_HOME=self.path("state"), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    repo, start, audit, approve = (test_work.WorkTest.repo, test_work.WorkTest.start, test_work.WorkTest.audit,
                                   test_work.WorkTest.approve)

    def test_the_place_follows_a_work_session_from_start_to_end(self):
        turns = [call("propose_work_plan", goal="g", items=["one"]), reply("waiting")]
        root = self.repo()
        with FakeAPI(turns) as api:
            g = self.start(api)
            hello = g.until("hello")
            self.assertIn("place", hello["features"])
            first = g.until("place")                    # where the files are to start with, right after hello
            self.assertEqual((first["kind"], first["agent"], first["label"]), ("folder", "main", "your folder"))
            self.assertEqual(os.path.realpath(first["path"]), os.path.realpath(self.path("wd")))
            g.send({"type": "work", "task": "t"})
            started = g.until("work")
            there = g.until("place")                    # straight after the work event that says it started
            self.assertEqual(started["state"], "started")
            self.assertEqual((there["kind"], there["agent"], there["label"]),
                             ("work_copy", "main", "work copy (hoplon/work-1)"))
            self.assertEqual(os.path.realpath(there["path"]), os.path.realpath(started["path"]))
            self.approve(g)
            g.until("done")
            g.send({"type": "files", "path": "."})
            listed = g.until("files")                   # a listing says which place it was read from
            self.assertEqual(listed["place"], {k: there[k] for k in ("kind", "agent", "path")})
            self.assertIn("a.txt", [e["name"] for e in listed["entries"]])
            g.send({"type": "work_end"})
            ended = g.until("work")
            while ended["state"] != "ended":
                ended = g.until("work")
            back = g.until("place")                     # and the user's folder again, after the end
            self.assertEqual((back["kind"], back["label"]), ("folder", "your folder"))
            g.send({"type": "files", "path": "."})
            self.assertEqual(g.until("files")["place"], {k: first[k] for k in ("kind", "agent", "path")})
            g.close()
        order = [e["type"] + ":" + str(e.get("state") or e.get("kind")) for e in g.events
                 if e["type"] in ("place", "work")]
        self.assertEqual(order[:3], ["place:folder", "work:started", "place:work_copy"])
        self.assertEqual(order[-2:], ["work:ended", "place:folder"])
        self.assertEqual(os.listdir(self.path("state", "hoplon", "work")), [])
        del root

    def test_a_files_request_names_only_a_sub_agent_that_has_a_copy(self):
        root = self.repo()
        with FakeAPI([reply("hi")]) as api:
            g = self.start(api)
            g.until("hello")
            for agent in ("p9", "main", 4):
                g.send({"type": "files", "path": ".", "agent": agent})
                err = g.until("error")
                self.assertIn(err["code"], ("no_copy", "bad_message"), err)
            g.send({"type": "files", "path": ".", "agent": "p9"})
            err = g.until("error")
            self.assertEqual((err["code"], err["agent"], err["path"]), ("no_copy", "p9", "."))
            self.assertEqual(err["message"], "cannot list .: sub-agent p9 has no copy now")
            g.close()
        del root


class TestWriterCopy(test_agents.WriterCase):

    def test_a_writing_sub_agents_copy_is_announced_listed_while_it_exists_and_gone_after(self):
        turns = [self.ask(), call("write_file", path="src/new.py", content="x = 1\n", reason="w"),
                 slow(call("finish_item", n=1, summary="add new.py"), 3),
                 reply("Added src/new.py."), reply("done")]
        root = self.repo(test_agents.FILES)
        with FakeAPI(turns) as api:
            g = self.start(api)
            g.until("hello")
            g.send({"type": "user", "text": "go"})
            p = self.card(g)
            self.accept(g, p)
            copy = g.until("place")
            while copy["kind"] != "agent_copy":
                copy = g.until("place")
            self.assertEqual((copy["agent"], copy["label"]), (p["id"], f"sub-agent {p['id']}'s copy"))
            self.assertNotIn("gone", copy)
            self.assertTrue(os.path.isdir(copy["path"]))
            self.assertNotEqual(os.path.realpath(copy["path"]), os.path.realpath(root))
            # while the sub-agent works (hoplon is busy), its copy can be listed: through the gate's own listing
            g.send({"type": "files", "path": "src", "agent": p["id"]})
            listed = g.until("files", "error")
            self.assertEqual(listed["type"], "files", listed)
            self.assertEqual(listed["place"], {k: copy[k] for k in ("kind", "agent", "path")})
            self.assertIn("old.py", [e["name"] for e in listed["entries"]])
            g.send({"type": "files", "path": ".", "agent": p["id"]})
            names = {e["name"]: e for e in g.until("files")["entries"]}
            self.assertEqual(names[".hoplon"]["hidden"], True)         # the same marks as for your own folder
            gone = g.until("place")
            while not gone.get("gone"):
                gone = g.until("place")
            self.assertEqual((gone["kind"], gone["agent"], gone["path"]), ("agent_copy", p["id"], None))
            g.until("done")
            g.send({"type": "files", "path": ".", "agent": p["id"]})    # its copy is gone: refused, said so
            err = g.until("error")
            self.assertEqual((err["code"], err["agent"]), ("no_copy", p["id"]))
            g.send({"type": "files", "path": "."})                      # and the main place still lists
            self.assertEqual(g.until("files")["place"]["kind"], "folder")
            g.close()
        kinds = places(g.events)
        self.assertEqual(kinds[0], ("folder", "main", False))
        self.assertEqual(kinds[1:], [("agent_copy", p["id"], False), ("agent_copy", p["id"], True)])
        self.assertEqual(self.worktrees(), [])
        # the sub-agent's copy never moved the main agent's place: no work_copy of the main agent was announced
        self.assertNotIn("work_copy", [k[0] for k in kinds])


class TestPaneAndConversation(unittest.TestCase):
    """The conversation pane's files feature and the pane's tree, without hoplon or curses."""

    def model(self):
        m = C.Model()
        m.handle({"type": "hello", "version": "1", "endpoint": {"name": "e", "model": "m", "base_url": "u"},
                  "sandbox": None, "features": ["files", "read", "place"]})
        return m

    def panes(self, m):
        out, m.panes = m.panes, []
        return out

    FOLDER = {"type": "place", "kind": "folder", "agent": "main", "path": "/p", "label": "your folder"}
    WORK = {"type": "place", "kind": "work_copy", "agent": "main", "path": "/c/1", "label": "work copy (hoplon/work-1)"}
    COPY = {"type": "place", "kind": "agent_copy", "agent": "p2", "path": "/c/2", "label": "sub-agent p2's copy"}

    @staticmethod
    def stamp(ev):
        return {k: ev[k] for k in ("kind", "agent", "path")}

    def files_ev(self, place, path="."):
        return {"type": "files", "path": path, "entries": [{"name": "x", "kind": "file"}], "truncated": False,
                "place": self.stamp(place)}

    def test_a_place_event_tells_the_pane_and_a_session_start_and_end_move_it(self):
        m = self.model()
        m.handle(self.FOLDER)
        msg = self.panes(m)[0]
        self.assertEqual(msg[0], "files")
        self.assertEqual((msg[1]["type"], msg[1]["label"], msg[1]["path"], msg[1]["note"]),
                         ("place", "your folder", "/p", None))
        m.handle(self.WORK)
        self.assertEqual(self.panes(m)[0][1]["label"], "work copy (hoplon/work-1)")
        m.handle(self.FOLDER)
        self.assertEqual(self.panes(m)[0][1]["label"], "your folder")
        m.handle(self.FOLDER)                                        # nothing moved: nothing is sent
        self.assertEqual(self.panes(m), [])

    def test_a_sub_agents_copy_is_announced_but_does_not_move_the_pane(self):
        m = self.model()
        m.handle(self.FOLDER)
        self.panes(m)
        m.handle(self.COPY)
        self.assertEqual(self.panes(m), [])

    def test_a_listing_of_another_place_is_dropped(self):
        m = self.model()
        m.handle(self.FOLDER)
        m.request({"type": "list", "path": "."}, "files")
        self.panes(m)
        m.handle(self.WORK)                                          # the session starts while the answer is on its way
        self.panes(m)
        m.handle(self.files_ev(self.FOLDER))                         # the answer for the old place arrives
        self.assertEqual(self.panes(m), [])
        m.request({"type": "list", "path": "."}, "files")            # the pane asks again, for the new one
        self.panes(m)
        m.handle(self.files_ev(self.FOLDER))                         # a late one of the old place, still
        self.assertEqual(self.panes(m), [])
        m.handle(self.files_ev(self.WORK))
        (role, msg), = self.panes(m)
        self.assertEqual((role, msg["type"], msg["path"], msg["place"]), ("files", "listing", ".", m.feature("files").shown["key"]))

    def test_the_pane_drops_a_listing_that_does_not_match_its_header_and_reloads_on_a_new_place(self):
        t = P.Tree()
        t.receive({"type": "place", "key": "a", "label": "your folder", "path": "/p", "kind": "folder"})
        self.assertEqual(t.header(40)[0][0][0], "your folder")
        t.receive({"type": "listing", "path": ".", "place": "a", "entries": [{"name": "one", "kind": "file"}]})
        self.assertEqual([r[0] for r in t.entries()] if False else [r["path"] for r in t.entries()], ["one"])
        out = t.receive({"type": "place", "key": "b", "label": "work copy (hoplon/work-1)", "path": "/c", "kind": "work_copy"})
        self.assertEqual(out, [{"type": "list", "path": "."}])       # it reloads itself
        self.assertEqual(t.entries(), [])                            # and shows nothing of the old place
        t.receive({"type": "listing", "path": ".", "place": "a", "entries": [{"name": "old", "kind": "file"}]})
        self.assertEqual(t.entries(), [])                            # an older place's listing is not shown
        t.receive({"type": "listing", "path": ".", "place": "b", "entries": [{"name": "new", "kind": "file"}]})
        self.assertEqual([r["path"] for r in t.entries()], ["new"])
        self.assertEqual(t.header(40)[0][0][0], "work copy (hoplon/work-1)")
        self.assertEqual(t.header(40)[1][0][0], "/c")

    def test_the_same_place_again_only_changes_the_header_and_r_reloads_the_current_place(self):
        t = P.Tree()
        place = {"type": "place", "key": "a", "label": "your folder", "path": "/p", "kind": "folder"}
        t.receive(place)
        t.receive({"type": "listing", "path": ".", "place": "a", "entries": [{"name": "one", "kind": "file"}]})
        self.assertEqual(t.receive(dict(place, note="sub-agent p2's copy is gone")), [])
        self.assertEqual([r["path"] for r in t.entries()], ["one"])
        self.assertIn("is gone", "".join(s for s, _ in t.header(60)[-1]))
        self.assertEqual(t.key("r"), [{"type": "list", "path": "."}])

    def test_picking_an_agent_shows_its_copy_and_picking_main_goes_back(self):
        m = self.model()
        m.handle(self.FOLDER)
        m.handle(self.COPY)
        self.panes(m)
        m.request({"type": "show_files", "agent": "p2"}, "panel")
        (role, msg), = self.panes(m)
        self.assertEqual((msg["label"], msg["path"], msg["agent"]), ("sub-agent p2's copy", "/c/2", "p2"))
        m.request({"type": "list", "path": "src"}, "files")
        self.assertEqual(m.outbox[-1], {"type": "files", "path": "src", "agent": "p2"})
        m.handle(self.files_ev(self.FOLDER, "src"))                  # the main place's answer is not under its header
        self.assertEqual([p for p in self.panes(m) if p[1]["type"] == "listing"], [])
        m.handle(self.files_ev(self.COPY, "src"))
        self.assertEqual([p[1]["type"] for p in self.panes(m)], ["listing"])
        m.request({"type": "show_files", "agent": "main"}, "panel")
        self.assertEqual(self.panes(m)[0][1]["label"], "your folder")
        m.request({"type": "list", "path": "."}, "files")
        self.assertEqual(m.outbox[-1], {"type": "files", "path": "."})        # no agent: the main place

    def test_a_picked_agent_whose_copy_is_gone_falls_back_and_says_so(self):
        m = self.model()
        m.handle(self.FOLDER)
        m.handle(self.COPY)
        m.request({"type": "show_files", "agent": "p2"}, "panel")
        self.panes(m)
        m.handle(dict(self.COPY, path=None, gone=True))              # the agent ended and its copy was removed
        (role, msg), = self.panes(m)
        self.assertEqual((msg["label"], msg["note"]),
                         ("your folder", "sub-agent p2's copy is gone: showing the main agent's files"))
        m.request({"type": "show_files", "agent": "p2"}, "panel")    # picking it again changes nothing: it still says so
        self.assertEqual(self.panes(m), [])
        self.assertEqual(m.feature("files").shown["note"], "sub-agent p2's copy is gone: showing the main agent's files")
        m.request({"type": "show_files", "agent": "main"}, "panel")  # and main clears it
        self.assertIsNone(self.panes(m)[0][1]["note"])

    def test_hoplon_refusing_a_copy_that_went_between_the_ask_and_the_answer_falls_back_too(self):
        m = self.model()
        m.handle(self.FOLDER)
        m.handle(self.COPY)
        m.request({"type": "show_files", "agent": "p2"}, "panel")
        self.panes(m)
        m.request({"type": "list", "path": "."}, "files")
        self.panes(m)
        m.handle({"type": "error", "code": "no_copy", "message": "cannot list .: sub-agent p2 has no copy now",
                  "path": ".", "agent": "p2"})
        (role, msg), = self.panes(m)
        self.assertEqual((msg["label"], bool(msg["note"])), ("your folder", True))

    def test_a_sub_agent_without_a_copy_is_not_picked_and_nothing_moves(self):
        m = self.model()
        m.handle(self.FOLDER)
        self.panes(m)
        for bad in ("p7", 4, None, "x" * 500):
            m.request({"type": "show_files", "agent": bad}, "panel")
        self.assertEqual(self.panes(m), [])

    def test_a_sub_agents_copy_can_be_listed_not_opened(self):
        m = self.model()
        m.handle(self.FOLDER)
        m.handle(self.COPY)
        m.request({"type": "show_files", "agent": "p2"}, "panel")
        before = len(m.outbox)
        for kind in ("view", "attach", "not_secret"):
            m.request({"type": kind, "path": "a.txt"}, "files")
        self.assertEqual(len(m.outbox), before)                      # nothing asks hoplon to read the main place's file

    def test_hello_without_place_leaves_the_pane_as_it_was(self):
        m = C.Model()
        m.handle({"type": "hello", "version": "1", "endpoint": {"name": "e", "model": "m", "base_url": "u"},
                  "sandbox": None, "features": ["files", "read"]})
        m.request({"type": "list", "path": "."}, "files")
        self.assertEqual(m.outbox, [{"type": "files", "path": "."}])
        m.handle({"type": "files", "path": ".", "entries": [], "truncated": False})
        self.assertEqual(self.panes(m)[0][1]["type"], "listing")

    def test_a_malformed_place_event_is_ignored(self):
        m = self.model()
        for bad in ({"type": "place"}, {"type": "place", "kind": "elsewhere", "agent": "main", "path": "/p"},
                    {"type": "place", "kind": "folder", "agent": 3, "path": "/p"},
                    {"type": "place", "kind": "folder", "agent": "main", "path": ""}):
            m.handle(bad)
        self.assertEqual(self.panes(m), [])

    def test_the_agents_view_picks_an_agent_by_a_click_on_any_of_its_lines(self):
        rows = [{"id": "main", "parent": None, "state": "idle", "endpoint": "e", "model": "m"},
                {"id": "p2", "parent": "main", "state": "running", "kind": "agent_write", "task": "t",
                 "endpoint": "e", "model": "m", "step": 1, "max_steps": 5, "tokens": 10}]
        owners = []
        lines = PANEL.agent_lines(rows, 40, owners)
        self.assertEqual(len(lines), len(owners))
        self.assertEqual(owners[0], "main")
        self.assertEqual(owners[-1], None)
        self.assertIn("p2", owners)
        view, acts = PANEL.view({"agents": rows}, 40, 0)
        picked = [a for a in acts if isinstance(a, tuple) and a[0] == "agent"]
        self.assertEqual({a[1] for a in picked}, {"main", "p2"})
        self.assertEqual(len(view), len(acts))


if __name__ == "__main__":
    unittest.main()
