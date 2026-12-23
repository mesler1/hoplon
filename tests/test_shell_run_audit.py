"""Tests for issue #121: audit logging of command cards run in hoplon-tui's shell pane.

Run: python3 -m unittest tests.test_shell_run_audit
"""

import hashlib
import json
import os
import sys
import types
import unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, "tui"))

from fakeapi import FakeAPI, call, reply  # noqa: E402
from test_hoplon import G, Proc, Tmp, bless_path, make_home  # noqa: E402
import conversation as C  # noqa: E402


class FakeShell:
    pane = "%1"

    def __init__(self, remote_host=None):
        self.typed = []
        self.remote_prompt = (lambda: (remote_host, "/srv")) if remote_host else (lambda: None)

    def show(self, focus=False):
        pass

    def mark(self, text):
        pass

    def type(self, cmd, enter=True, expected=None):
        self.typed.append(cmd)


class FakeRec:
    def __init__(self, remote_host=None):
        self.done = 0
        self.serial = 0
        self._finished = []
        self._remote_host = remote_host

    def remote_host(self):
        return self._remote_host

    def finished(self):
        return list(self._finished)

    def finish_cmd(self, rc=0, text="ok\n", host=None, relayed=False):
        self.done += 1
        self.serial += 1
        self._finished.append(types.SimpleNamespace(
            n=self.serial, rc=rc, host=host, relayed=relayed, screen=False,
            text=lambda: text,
        ))


class TestShellRunAudit(Tmp):
    def _audit_records(self, home):
        with open(os.path.join(home, "audit.log")) as f:
            return [json.loads(ln) for ln in f if ln.strip()]

    def test_card_run_and_plan_step_leave_run_exit_pairs(self):
        secret_cmd = "echo super_secret_arg_98765"
        edited_cmd = "echo edited_secret_arg_54321"
        plan_cmd = "make check-secret-target"
        turns = [
            call("propose_command", command=secret_cmd, reason="first check"),
            call("propose_command", command=plan_cmd, reason="plan step"),
            reply("done"),
        ]
        with FakeAPI(turns) as api:
            home, epath = make_home(self.tmp, api.url)
            bless_path(home, epath)
            wd = self.path("wd")
            os.makedirs(wd, exist_ok=True)
            g = Proc(home, wd, ["-e", "test"])
            hello = g.until("hello")
            self.assertIn("shell_run", hello["features"])

            # 1. Hand-run command card (edited)
            g.send({"type": "user", "text": "check"})
            p1 = g.until("proposal")
            g.until("done")
            g.send({"type": "shell_run", "id": p1["id"], "command": edited_cmd, "edited": True})
            g.send({"type": "shell_run_exit", "id": p1["id"], "exit": 0})

            # 2. Plan step run on a remote host, stopped at its time limit
            g.send({"type": "user", "text": "next"})
            p2 = g.until("proposal")
            g.until("done")
            g.send({"type": "shell_run", "id": p2["id"], "command": plan_cmd, "edited": False,
                    "plan": "p0", "host": "login1.cluster"})
            g.send({"type": "shell_run_exit", "id": p2["id"], "exit": 124,
                    "note": "limit", "plan": "p0", "host": "login1.cluster"})
            g.close()

        raw_log = open(os.path.join(home, "audit.log")).read()
        self.assertNotIn(secret_cmd, raw_log)
        self.assertNotIn(edited_cmd, raw_log)
        self.assertNotIn(plan_cmd, raw_log)

        recs = self._audit_records(home)
        runs = [r for r in recs if r["event"] == "run"]
        exits = [r for r in recs if r["event"] == "run_exit"]
        self.assertEqual(len(runs), 2)
        self.assertEqual(len(exits), 2)

        self.assertEqual(runs[0]["id"], p1["id"])
        self.assertEqual(runs[0]["where"], "shell pane")
        self.assertTrue(runs[0]["edited"])
        self.assertEqual(runs[0]["command_sha256"], hashlib.sha256(edited_cmd.encode()).hexdigest())
        self.assertEqual(runs[0]["command_len"], len(edited_cmd))
        self.assertNotIn("plan", runs[0])
        self.assertEqual((exits[0]["id"], exits[0]["where"], exits[0]["exit"]), (p1["id"], "shell pane", 0))
        self.assertNotIn("note", exits[0])

        self.assertEqual(runs[1]["id"], p2["id"])
        self.assertEqual(runs[1]["where"], "shell pane")
        self.assertFalse(runs[1]["edited"])
        self.assertEqual(runs[1]["plan"], "p0")
        self.assertEqual(runs[1]["host"], "login1.cluster")
        self.assertEqual(runs[1]["command_sha256"], hashlib.sha256(plan_cmd.encode()).hexdigest())
        self.assertEqual((exits[1]["id"], exits[1]["where"], exits[1]["exit"], exits[1]["note"],
                          exits[1]["plan"], exits[1]["host"]),
                         (p2["id"], "shell pane", 124, "limit", "p0", "login1.cluster"))

    def test_shell_run_messages_accepted_while_proposals_are_pending(self):
        turns = [
            call("read_file", path="a.txt", reason="read"),
            reply("ok"),
        ]
        with FakeAPI(turns) as api:
            home, epath = make_home(self.tmp, api.url)
            bless_path(home, epath)
            wd = self.path("wd")
            os.makedirs(wd, exist_ok=True)
            with open(os.path.join(wd, "a.txt"), "w") as f:
                f.write("hello\n")
            g = Proc(home, wd, ["-e", "test"])
            g.until("hello")
            g.send({"type": "user", "text": "read it"})
            prop = g.until("proposal")
            # Send shell_run & shell_run_exit while read_file proposal is waiting for a decision
            g.send({"type": "shell_run", "id": "p9", "command": "ls -la"})
            g.send({"type": "shell_run_exit", "id": "p9", "exit": 0})
            g.send({"type": "decision", "id": prop["id"], "digest": prop["digest"], "decision": "accept"})
            g.until("done")
            errors = [e for e in g.events if e["type"] == "error"]
            g.close()

        self.assertEqual(errors, [])
        recs = self._audit_records(home)
        self.assertEqual([r["event"] for r in recs if r["event"] in ("run", "run_exit")], ["run", "run_exit"])


class TestTuiShellRunMessages(unittest.TestCase):
    def _make_app(self, features=("shell_run",), remote_host=None):
        m = C.Model()
        m.handle({"type": "hello", "endpoint": {}, "features": list(features)})
        m.outbox.clear()
        app = C.App.__new__(C.App)
        app.m = m
        app.shell = FakeShell(remote_host=remote_host)
        app.rec = FakeRec(remote_host=remote_host)
        app.running = None
        return app, m

    def test_tui_sends_shell_run_and_exit_for_manual_and_plan_cards_only(self):
        app, m = self._make_app()
        # A user-typed command in the shell pane with no active card emits nothing
        app.rec.finish_cmd(rc=0, text="manual\n")
        app.poll_run()
        self.assertEqual(m.outbox, [])

        # Hand-run command card (edited)
        card = C.Card({"id": "p1", "kind": "command", "command": "echo orig"})
        app.start_run(card, "echo edited", context=(100, "/work"))
        self.assertEqual(m.outbox[-1], {"type": "shell_run", "id": "p1", "command": "echo edited", "edited": True})
        app.rec.finish_cmd(rc=2, text="err\n")
        app.running["why"] = "stop"
        app.poll_run()
        self.assertEqual(m.outbox[-1], {"type": "shell_run_exit", "id": "p1", "exit": 2, "note": "stop"})

        # Automatic plan step
        m.outbox.clear()
        pcard = C.Card({"id": "p2", "kind": "command", "command": "make test"})
        app.start_run(pcard, "make test", context=(100, "/work"), plan="p0")
        self.assertEqual(m.outbox[-1], {"type": "shell_run", "id": "p2", "command": "make test",
                                        "edited": False, "plan": "p0"})
        app.rec.finish_cmd(rc=0, text="ok\n")
        app.poll_run()
        exit_msgs = [o for o in m.outbox if o.get("type") == "shell_run_exit"]
        self.assertEqual(exit_msgs, [{"type": "shell_run_exit", "id": "p2", "exit": 0, "plan": "p0"}])

    def test_tui_includes_host_for_remote_shell_and_skips_for_older_hoplon(self):
        app, m = self._make_app(remote_host="node7")
        card = C.Card({"id": "p3", "kind": "command", "command": "uptime"})
        app.start_run(card, "uptime", context=(100, "node7:/srv"))
        self.assertEqual(m.outbox[-1]["host"], "node7")
        app.rec.finish_cmd(rc=0, text="up\n", host="node7")
        app.poll_run()
        self.assertEqual(m.outbox[-1], {"type": "shell_run_exit", "id": "p3", "exit": 0, "host": "node7"})

        old_app, old_m = self._make_app(features=())
        old_app.start_run(card, "uptime", context=(100, "/work"))
        old_app.rec.finish_cmd(rc=0)
        old_app.poll_run()
        self.assertEqual([o for o in old_m.outbox if o.get("type") in ("shell_run", "shell_run_exit")], [])


if __name__ == "__main__":
    unittest.main()
