"""Commands while hoplon is busy: those that only look are answered at once, even mid-reply; those that change
something wait (hoplon-tui queues them with the messages typed meanwhile, in order).
Run: python3 -m unittest discover -s tests"""

import os
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tui"))
import conversation as C  # noqa: E402
from fakeapi import FakeAPI, call, reply, slow  # noqa: E402
from test_approvals import Approvals  # noqa: E402


class TestCoreAnswersLooksWhileBusy(Approvals):
    def start(self, api, *args):
        g = super().start(api, *args)
        self.hello = g.until("hello")
        return g

    def after(self, g, kind):
        """The event types seen up to and including the first of kind."""
        seen = []
        while True:
            ev = g.until(kind, "skills", "edits", "log", "system", "error", "done")
            seen.append(ev["type"])
            if ev["type"] == kind:
                return seen, ev

    def test_hello_says_so(self):
        with FakeAPI([reply("ok")]) as api:
            g = self.start(api)
            g.close()
        self.assertIn("busy_reads", self.hello["features"])

    def test_a_look_is_answered_mid_reply_and_a_change_waits_for_the_end(self):
        with FakeAPI([slow(reply("slow answer"), 4)]) as api:
            g = self.start(api)
            g.send({"type": "user", "text": "go"})
            g.until("text")                                 # the reply has begun, and pauses
            g.send({"type": "skills"})
            g.send({"type": "log", "unlocked": True})       # changes something: after the reply
            g.send({"type": "edits"})
            g.send({"type": "system"})
            seen, _ = self.after(g, "done")
            self.assertEqual(seen[:3], ["skills", "edits", "system"])
            self.assertEqual(seen[3:], ["done"])
            self.assertTrue(g.until("log")["unlocked"])
            g.close()

    def test_while_a_proposal_waits_a_look_is_answered_and_a_change_still_refused(self):
        with FakeAPI([call("read_file", path="a.txt", reason="r"), reply("ok")]) as api:
            g = self.start(api)
            self.put("a.txt", "x\n")
            g.send({"type": "user", "text": "go"})
            p = g.until("proposal")
            g.send({"type": "memory"})
            self.assertIn("memories", g.until("memory"))
            g.send({"type": "log", "unlocked": True})
            self.assertEqual(g.until("error")["code"], "busy")
            g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": "accept"})
            g.until("done")
            g.close()


class TestTuiQueuesChanges(unittest.TestCase):
    def model(self, features=("busy_reads",)):
        m = C.Model()
        m.handle({"type": "hello", "version": "1", "endpoint": {"name": "e", "model": "m", "base_url": "u"},
                  "sandbox": None, "features": list(features) + ["work", "merge", "models", "memory", "leftovers",
                                                                  "fixtures", "edits", "log", "skills"]})
        m.submit("one")
        m.outbox.clear()
        return m

    def queued_lines(self, m):
        return [b.line for b in m.blocks if isinstance(b, C.QueuedCommand)]

    def test_a_look_goes_now_and_changes_wait_in_order_with_messages(self):
        m = self.model()
        m.submit("/skills")
        m.submit("/model big")
        m.submit("two")
        m.submit("/log unlock")
        self.assertEqual(m.outbox, [{"type": "skills"}])
        self.assertEqual(self.queued_lines(m), ["/model big", "/log unlock"])
        m.outbox.clear()
        m.handle({"type": "done", "reason": "reply", "context": {}})
        self.assertEqual(m.outbox, [{"type": "model", "model": "big"}, {"type": "user", "text": "two"}])
        self.assertEqual(self.queued_lines(m), ["/log unlock"])       # behind the message: after its turn
        m.outbox.clear()
        m.handle({"type": "done", "reason": "reply", "context": {}})
        self.assertEqual(m.outbox, [{"type": "log", "unlocked": True}])
        self.assertEqual(self.queued_lines(m), [])
        self.assertFalse(m.busy)

    def test_a_queued_command_shows_that_it_waits(self):
        m = self.model()
        m.submit("/network off")
        shown = "\n".join("".join(t for t, _ in ln) for ln in m.blocks[-1].lines(80))
        self.assertIn("/network off", shown)
        self.assertIn("queued: runs when the current reply ends", shown)

    def test_looks_wait_too_for_a_hoplon_that_cant_answer_them_mid_reply(self):
        m = self.model(features=())
        m.submit("/skills")
        m.submit("/raw")
        self.assertEqual(m.outbox, [])
        self.assertEqual(self.queued_lines(m), ["/skills"])

    def test_feature_looks_go_now(self):
        m = self.model()
        for line in ("/memory", "/memory show user/x", "/leftovers", "/fixtures", "/model"):
            m.submit(line)
        self.assertEqual([x["type"] for x in m.outbox], ["memory", "memory", "leftovers", "fixtures", "models"])
        m.submit("/memory forget user/x")
        m.submit("/leftovers clean")
        self.assertEqual(self.queued_lines(m), ["/memory forget user/x", "/leftovers clean"])

    def test_a_work_session_typed_mid_reply_starts_when_it_ends(self):
        m = self.model()
        m.submit("/work tidy up")
        m.submit("after")
        self.assertEqual(m.outbox, [])
        m.handle({"type": "done", "reason": "reply", "context": {}})
        self.assertEqual(m.outbox, [{"type": "work", "task": "tidy up"}])     # the message waits for the session
        self.assertTrue(m.busy)

    def test_nothing_queued_runs_once_hoplon_has_exited(self):
        m = self.model()
        m.submit("/clear")
        m.submit("/clear")
        self.assertEqual(len(self.queued_lines(m)), 2)
        m.exited = 1
        m.submit("/clear")
        self.assertEqual(len(self.queued_lines(m)), 2)


if __name__ == "__main__":
    unittest.main()
