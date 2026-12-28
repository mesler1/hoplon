"""While the audit log can't be written, hoplon approves nothing on its own: it asks, or refuses where nobody can
answer, and once a record can be written again everything is as before.

The log is made unwritable by putting a folder where its file goes (which holds for root too), or by writing to
/dev/full, where opening works and writing fails as on a full disk.

Run: python3 -m unittest discover -s tests -p 'test_audit_out.py'
"""

import io
import json
import os
import shutil
import subprocess
import sys
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakeapi import FakeAPI, call, calls, reply  # noqa: E402
from test_coding_guard import Guard, Ui  # noqa: E402
from test_hoplon import G, SCRIPT, Proc, Tmp, bless_path, make_home  # noqa: E402
from test_invariants import proposal  # noqa: E402
from test_sandbox_runner import FakePodman  # noqa: E402
import test_agents  # noqa: E402
import test_panels  # noqa: E402
import test_work  # noqa: E402
import test_work_allow  # noqa: E402

SECRET_FREE = "the answer is 42\n"
OUT = "the audit log can't be written"
BACK = "the audit log can be written again"


def break_log(home):
    """A folder where the log goes: no record can be written, whoever runs the tests."""
    path = os.path.join(home, "audit.log")
    if os.path.isfile(path):
        os.replace(path, path + ".kept")
    os.makedirs(path, exist_ok=True)


def mend_log(home):
    os.rmdir(os.path.join(home, "audit.log"))


def full_disk():
    """The log opens, and every write to it fails for want of space."""
    return mock.patch.object(G.Audit, "_open", lambda self: os.open("/dev/full", os.O_WRONLY))


def said(notices, what):
    return [n for n in notices if what in n]


class Answers(Ui):
    """A terminal that records what it is asked and answers each the same way."""

    def __init__(self, answer="decline"):
        super().__init__()
        self.answer, self.asked, self.shown = answer, [], []

    def decide(self, pending):
        for p in pending:
            self.asked.append(p)
            p.decision = self.answer

    def show_auto(self, p):
        self.shown.append(p)


class InProcess(Guard):
    def setUp(self):
        super().setUp()
        self.proj = self.mkdir(self.home, "proj")
        with open(os.path.join(self.proj, "a.txt"), "w") as f:
            f.write(SECRET_FREE)

    def eng(self, answer="decline", coding="--coding"):
        ui = Answers(answer)
        eng, _ = self.engine(self.proj, coding=coding, ui=ui)
        return eng, ui

    def every_rule(self):
        return [(k, rule) for k in G.PROPOSAL_KINDS.values() for rule in k.rules]


class TestEveryRule(InProcess):
    def test_each_rule_of_each_kind_asks_while_the_log_cannot_be_written(self):
        for answer in ("accept", "decline"):
            for kind, rule in self.every_rule():
                with self.subTest(kind=kind.name, rule=rule, answer=answer):
                    eng, ui = self.eng(answer)
                    break_log(self.gh)
                    p = proposal(kind.name)
                    with mock.patch.object(eng, "standing", lambda _: rule):
                        eng.decide([p])
                    mend_log(self.gh)
                    self.assertEqual(ui.asked, [p])
                    self.assertEqual((p.auto, p.rule, p.decision), (False, None, answer))
                    self.assertEqual(ui.shown, [])
                    for name in ("auto", "work", "approved_file"):     # nothing the rule would have put on the card
                        self.assertNotIn(name, p.event())

    def test_a_write_that_fails_where_the_open_works_asks_too(self):
        if not os.path.exists("/dev/full"):
            self.skipTest("no /dev/full")
        eng, ui = self.eng()
        with full_disk():
            for n, (kind, rule) in enumerate(self.every_rule(), 1):
                p = proposal(kind.name, n)
                with mock.patch.object(eng, "standing", lambda _: rule):
                    eng.decide([p])
                with self.subTest(kind=kind.name, rule=rule):
                    self.assertEqual((p.auto, p in ui.asked), (False, True))
        self.assertEqual(len(said(ui.notices, OUT)), 1)

    def test_a_rule_stands_only_if_both_records_were_written(self):
        eng, ui = self.eng()
        real = eng.audit.log
        for lost in ("proposal", "decision"):
            with self.subTest(lost=lost):
                written = []
                eng.audit.log = lambda event, **f: event != lost and (written.append((event, f)) or real(event, **f))
                p = proposal("state")
                eng.decide([p])
                self.assertEqual((p.auto, p.decision), (False, "decline"))
                self.assertNotIn("state_read", [f.get("by") for _, f in written])   # no accept by a rule is claimed

    def test_records_written_again_restore_the_rules_and_each_message_comes_once_per_outage(self):
        eng, ui = self.eng()
        for outage in (1, 2):
            break_log(self.gh)
            for n in range(3):
                p = proposal("state", n)
                eng.decide([p])
                self.assertFalse(p.auto)
            self.assertEqual(len(said(ui.notices, OUT)), outage)
            self.assertEqual(len(said(ui.notices, BACK)), outage - 1)
            mend_log(self.gh)
            for n in range(3):
                p = proposal("state", n)
                eng.decide([p])
                self.assertEqual((p.auto, p.rule, p.decision), (True, "state_read", "accept"))
            self.assertEqual(len(said(ui.notices, BACK)), outage)
        self.assertEqual(len(ui.asked), 6)

    def test_a_log_turned_off_changes_nothing(self):
        eng, ui = self.eng()
        eng.audit.path = None
        self.assertTrue(eng.audit.log("x"))
        p = proposal("state")
        eng.decide([p])
        self.assertEqual((p.auto, p.decision, ui.asked), (True, "accept", []))
        self.assertEqual(said(ui.notices, "audit"), [])

    def test_the_card_at_the_terminal_shows_what_the_proposal_is(self):
        eng, _ = self.eng()
        out = io.StringIO()
        eng.ui = G.TtyUI(out=out)
        cards = {"sandbox": "network off", "finish": "Finish item 2: did it", "retry": "Try item 2 again: smaller",
                 "log": "query hoplon's audit log (summary)", "state": "read this session's settings",
                 "memory_read": "Read memory user/m"}
        for kind, wanted in cards.items():
            with self.subTest(kind=kind):
                p = proposal(kind)
                p.fields.update(network=False, n=2, summary="did it", hint="smaller", mode="summary")
                p.unlogged = True
                out.seek(0), out.truncate()
                with mock.patch("sys.stdin", io.StringIO("n\n")), mock.patch("sys.stdout", io.StringIO()):
                    eng.ui.decide([p])
                self.assertIn(wanted, out.getvalue())
                self.assertNotIn("network ON", out.getvalue())

    def test_the_call_behind_an_allow_card_is_not_asked_about_a_second_time(self):
        eng, ui = self.eng()
        eng.audit.out = True
        p = proposal("allow")
        p.fields["_call"] = ("write_file", {"path": "a.txt", "content": "x\n"})
        with mock.patch.object(G.Gate, "standing", lambda *_: "work_copy"):
            self.assertIsNone(G.Gate.go_ahead(eng, p))
        self.assertEqual(ui.asked, [])


class Served(Tmp):
    def home_for(self, api, max_steps=None):
        home, path = make_home(self.tmp, api.url)
        bless_path(home, path)
        if max_steps:
            with open(os.path.join(home, "config.json"), "w") as f:
                json.dump({"max_steps": max_steps}, f)
        self.gh, self.wd = home, self.path("wd")
        os.makedirs(self.wd, exist_ok=True)
        with open(os.path.join(self.wd, "a.txt"), "w") as f:
            f.write(SECRET_FREE)
        return home

    def tool_results(self, request):
        return [m["content"] for m in request["body"]["messages"] if m["role"] == "tool"]

    def notices(self, g):
        return [e["message"] for e in g.events if e["type"] == "notice"]


class TestOneShot(Served):
    def one_shot(self, api, **kw):
        home = self.home_for(api, **kw)
        break_log(home)
        return subprocess.run([sys.executable, SCRIPT, "-e", "test", "go"], cwd=self.wd, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=60,
                              env=dict(os.environ, XDG_CONFIG_HOME=os.path.dirname(home)))

    def test_with_nobody_to_answer_it_is_refused_and_said_once(self):
        with FakeAPI([call("hoplon_state", reason="r"), call("hoplon_state", reason="r"), reply("the reply")]) as api:
            ran = self.one_shot(api)
            results = self.tool_results(api.requests[-1])
        self.assertEqual(len(results), 2)
        for r in results:
            self.assertIn(OUT, r)
            self.assertNotIn(self.gh, r)        # neither the path nor the system's words go to the model
            self.assertNotIn("Errno", r)
        self.assertEqual(ran.stdout, "the reply\n")
        self.assertEqual(ran.stderr.count("so hoplon asks each time"), 1)
        self.assertIn(f"declined: no terminal, and {OUT}", ran.stderr)

    def test_a_model_that_keeps_asking_still_meets_the_step_limit(self):
        with FakeAPI([call("hoplon_state", reason="r")] * 6) as api:
            ran = self.one_shot(api, max_steps=3)
            self.assertEqual(len(api.requests), 3)
        self.assertIn("3 steps in a row", ran.stderr)


class TestJson(Served):
    def start(self, api, *args):
        home = self.home_for(api)
        g = Proc(home, self.wd, ["-e", "test"] + list(args))
        g.until("hello")
        return g

    def ask_to_read(self, decision):
        with FakeAPI([call("read_file", path="a.txt", reason="r"), reply("ok")]) as api:
            g = self.start(api, "--coding")
            break_log(self.gh)
            g.send({"type": "user", "text": "go"})
            p = g.until("proposal")
            self.assertEqual((p["kind"], p.get("auto"), p["size"]), ("read", None, len(SECRET_FREE)))
            g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": decision})
            g.until("done")
            g.close()
        self.assertEqual(len(said(self.notices(g), OUT)), 1)
        return api.requests

    def test_a_declined_read_sends_none_of_the_file(self):
        requests = self.ask_to_read("decline")
        self.assertNotIn("answer is 42", json.dumps([r["body"] for r in requests]))
        self.assertEqual(self.tool_results(requests[-1]), ["declined by the user"])

    def test_an_accepted_read_is_read(self):
        self.assertIn("answer is 42", self.tool_results(self.ask_to_read("accept")[-1])[0])

    def test_a_planned_command_is_not_marked_to_run_without_asking(self):
        plan = call("propose_plan", goal="g", steps=[{"kind": "command", "command": "true", "why": "w"}])
        with FakeAPI([plan, call("propose_command", command="true", reason="r"), reply("ok")]) as api:
            g = self.start(api)
            g.send({"type": "user", "text": "go"})
            p = g.until("proposal")
            g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": "accept"})
            while True:     # the plan is on: now the log goes
                if g.until("plan")["plan"]:
                    break
            break_log(self.gh)
            command = g.until("proposal")
            g.until("done")
            g.close()
        self.assertEqual((command["kind"], command["plan_step"]), ("command", 1))
        self.assertNotIn("preapproved", command)
        self.assertNotIn("plan_id", command)

    def test_a_registered_tool_is_told_to_ask(self):
        tool = {"name": "lookup", "description": "d", "asks": False, "parameters": {"type": "object"}}
        for broken in (True, False):
            with self.subTest(broken=broken):
                shutil.rmtree(self.path("home"), ignore_errors=True)
                with FakeAPI([call("lookup"), reply("ok")]) as api:
                    g = self.start(api)
                    g.send({"type": "register_tools", "tools": [tool]})
                    g.until("registered")
                    if broken:
                        break_log(self.gh)
                    g.send({"type": "user", "text": "go"})
                    p = g.until("proposal")
                    g.send({"type": "result", "id": p["id"], "digest": p["digest"], "status": "ok", "output": "o"})
                    g.until("done")
                    g.close()
                self.assertEqual(p.get("must_ask"), True if broken else None)

    def test_a_reading_sub_agent_is_refused_and_told_why_with_one_message_in_all(self):
        turns = [call("delegate", task="read a.txt", reason="r"), call("read_file", path="a.txt", reason="r"),
                 reply("could not"), reply("ok")]
        with FakeAPI(turns) as api:
            g = self.start(api, "--coding")
            break_log(self.gh)
            g.send({"type": "user", "text": "go"})
            p = g.until("proposal")
            self.assertEqual((p["kind"], p.get("auto")), ("agent", None))      # the sub-agent itself asks too
            g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": "accept"})
            g.until("done")
            g.close()
        told = self.tool_results(api.requests[2])[0]
        self.assertEqual(told, G.AGENT_REFUSED + G.AGENT_UNLOGGED)
        self.assertNotIn("answer is 42", json.dumps([r["body"] for r in api.requests]))
        self.assertEqual(len(said(self.notices(g), "so hoplon asks each time")), 1)


class TestWritingSubAgent(test_agents.WriterCase):
    def test_its_edit_is_refused_and_the_run_says_why(self):
        turns = [self.ask(), call("write_file", path="src/new.py", content="x = 1\n", reason="w"), reply("done")]
        events, _, root, _ = self.run_one(turns, setup=lambda root: break_log(self.home))
        last = [e for e in events if e["type"] == "agent"][-1]
        self.assertEqual(last["state"], "waiting")
        self.assertEqual(last["asked"], [f"to write src/new.py ({OUT})"])
        branches = test_work.git(root, "branch", "--list", "hoplon/*")
        if branches:
            self.assertNotIn("new.py", test_work.git(root, "ls-tree", "-r", "--name-only", "hoplon/work-1"))


class TestWorkSession(FakePodman):
    repo, start, audit, approve = (test_work.WorkTest.repo, test_work.WorkTest.start, test_work.WorkTest.audit,
                                   test_work.WorkTest.approve)

    def setUp(self):
        super().setUp()
        self.env.update(XDG_STATE_HOME=self.path("state"), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def test_an_edit_and_finishing_an_item_ask_until_the_log_is_back(self):
        turns = [call("propose_work_plan", goal="fix a", items=["change hi", "add b"]),
                 call("edit_file", path="a.txt", old_text="hi", new_text="fixed", reason="r"),
                 call("finish_item", n=1, summary="fixed"),
                 call("write_file", path="b.txt", content="new\n", reason="r"),
                 call("finish_item", n=2, summary="b"), reply("Done.")]
        root = self.repo()
        with FakeAPI(turns) as api:
            g = self.start(api)
            g.until("hello")
            g.send({"type": "work", "task": "fix a"})
            g.until("work")
            plan = g.until("proposal")
            break_log(self.home)
            g.send({"type": "decision", "id": plan["id"], "digest": plan["digest"], "decision": "accept"})
            for kind in ("edit", "finish"):
                p = g.until("proposal")
                self.assertEqual((p["kind"], p.get("auto"), p.get("work")), (kind, None, None))
                if kind == "finish":
                    mend_log(self.home)         # your yes is the next record written
                g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": "accept"})
            edit = g.until("proposal")
            self.assertEqual((edit["kind"], edit.get("auto"), edit.get("work")), ("write", True, True))
            g.until("done")
            g.close()
        self.assertEqual(test_work.git(root, "show", "hoplon/work-1:a.txt"), "fixed\n")


class TestAllowCard(test_work_allow.AllowBase):
    def test_allowing_with_the_log_out_leaves_the_call_to_the_model(self):
        turns = [call("propose_work_plan", goal="g", items=["one"]),
                 call("edit_file", path="a.txt", old_text="hi", new_text="yes", reason="r"), reply("Done.")]
        self.project(test_work_allow.FILES)
        with FakeAPI(turns) as api:
            g = self.start(api)
            g.until("hello")
            self.begin(g)
            p = self.card(g)
            break_log(self.home)
            self.answer(g, p, "accept")
            while True:
                e = g.until("proposal", "done")
                if e["type"] == "done":
                    break
                self.assertNotIn("digest", e, "a second question")
            g.close()
        self.assertIn("Make your edit_file again", self.tool_replies(api)[-1])


class TestInHoplonTui(unittest.TestCase):
    def model(self):
        return test_panels.TestFeature.opened(test_panels.TestFeature(), unlocked=True)

    def test_a_panels_reading_function_asks_when_hoplon_says_to(self):
        for function in ("list", "context"):
            for accept in (True, False):
                with self.subTest(function=function, accept=accept):
                    m, _ = self.model()
                    m.outbox.clear(), m.panes.clear()
                    m.handle({"type": "proposal", "id": "p1", "kind": "external", "tool": f"panel_todo_{function}",
                              "args": {}, "must_ask": True, "digest": "d"})
                    self.assertEqual(([c.id for c in m.pending], m.outbox, m.panes), (["p1"], [], []))
                    m.pending[0].seen = True
                    m.decide(accept)
                    if not accept:
                        self.assertEqual([x["status"] for x in m.outbox], ["declined"])
                    elif function == "context":
                        self.assertEqual([x["status"] for x in m.outbox], ["ok"])
                    else:
                        self.assertEqual(m.panes[-1][1]["function"], "list")

    def test_an_accepted_finish_shows_its_clock(self):
        m, _ = self.model()
        m.handle({"type": "proposal", "id": "p1", "kind": "finish", "n": 1, "summary": "s", "test": "true",
                  "digest": "d"})
        card = m.pending[0]
        card.seen = True
        m.decide(True)
        self.assertEqual(card.state, "running")


if __name__ == "__main__":
    unittest.main()
