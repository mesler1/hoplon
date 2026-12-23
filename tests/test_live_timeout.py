"""Tests for the time limit on commands that run live, outside the sandbox (live_timeout): run_program's stopping
and reading, the REPL's :run, and the setting in config.json and profiles. hoplon-tui's side is in test_tui.py."""

import json
import os
import shutil
import signal
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakeapi import FakeAPI  # noqa: E402
from test_hoplon import G, Proc, Tmp, bless_path, make_home, write_json  # noqa: E402

SH = ["/bin/sh", "-c"]


def run(script, timeout=1, **kw):
    """run_program on a shell script; returns (exit, stdout, stderr, note, seconds)."""
    started = time.monotonic()
    rc, out, err, note = G.run_program(SH + [script], dict(os.environ), None, timeout, 100000, **kw)
    return rc, out.decode(), err.decode(), note, time.monotonic() - started


class TestRunProgram(unittest.TestCase):
    """Every way a live command could hang: each ends near its limit, and says why."""

    def test_a_sleep_past_the_limit_is_stopped_and_its_output_so_far_kept(self):
        rc, out, _, note, took = run("echo started; sleep 30")
        self.assertEqual((rc, out, note), (None, "started\n", "timed out after 1 s"))
        self.assertLess(took, 5)

    def test_a_program_that_ignores_term_is_killed(self):
        with mock.patch.object(G, "LIVE_GRACE", 0.5):
            rc, out, _, note, took = run("trap '' TERM; echo stubborn; sleep 30; echo never")
        self.assertEqual((rc, out, note), (None, "stubborn\n", "timed out after 1 s"))
        self.assertLess(took, 5)

    def test_a_child_that_keeps_the_output_open_does_not_hold_it_up(self):
        if not os.path.exists("/usr/bin/setsid") and not os.path.exists("/bin/setsid"):
            self.skipTest("needs setsid")
        with mock.patch.object(G, "LIVE_GRACE", 0.5):
            # The child writes its own pid ($$ of the sh that becomes the sleep) to a file, and the shell
            # waits for it before it says done: the real holder of the output, even when setsid forks (then
            # $! would be setsid's own pid, long gone) and however slowly a loaded machine starts it.
            tmp = tempfile.mkdtemp(prefix="hoplon-live-test-")
            self.addCleanup(shutil.rmtree, tmp, True)
            pidfile = os.path.join(tmp, "pid")
            rc, out, _, note, took = run(
                f"setsid sh -c 'echo $$ > {pidfile}.tmp; mv {pidfile}.tmp {pidfile}; exec sleep 30' & "
                f"for i in $(seq 200); do [ -s {pidfile} ] && break; sleep 0.05; done; echo done", timeout=20)
        with open(pidfile) as f:
            pid = int(f.read())

        def reap():
            try:
                os.kill(pid, signal.SIGKILL)                      # it left our group: ours to clean up here
            except ProcessLookupError:
                pass                                              # already gone is fine
        self.addCleanup(reap)
        self.assertEqual((rc, out, note), (0, "done\n", ""))
        self.assertLess(took, 5)

    def test_a_command_waiting_for_input_gets_none(self):
        rc, out, _, note, took = run("read -r x; echo got=$x; [ -t 0 ] || echo no-terminal", timeout=10)
        self.assertEqual((rc, out, note), (0, "got=\nno-terminal\n", ""))
        self.assertLess(took, 5)

    def test_the_stop_event_stops_it(self):
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        rc, _, _, note, took = run("sleep 30", timeout=None, stop=stop)
        self.assertEqual((rc, note), (None, "stopped before it finished"))
        self.assertLess(took, 5)

    def test_ctrl_c_stops_a_shown_run_and_no_limit_means_none(self):
        def show(chunk):
            raise KeyboardInterrupt
        rc, out, _, note, took = run("echo a; sleep 30", timeout=None, show=show)
        self.assertEqual((rc, out, note), (None, "a\n", "stopped before it finished"))
        self.assertLess(took, 5)
        self.assertEqual(run("sleep 0.2; exit 4", timeout=None)[:4], (4, "", "", ""))

    def test_leftovers_in_its_group_are_ended_with_it(self):
        rc, out, _, _, took = run("sleep 30 & echo $!", timeout=10)
        pid = int(out)
        time.sleep(0.2)
        self.assertEqual(rc, 0)
        self.assertLess(took, 5)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)


class TestRunInShell(unittest.TestCase):
    """The REPL's :run: no input, PAGER=cat, and the time limit."""

    def test_limit_note_and_output_so_far(self):
        with mock.patch.dict(os.environ, {"SHELL": "/bin/sh"}):
            rc, out, note = G.run_in_shell("echo started; sleep 30", lambda c: None, 1)
        self.assertEqual((rc, out, note), (None, "started\n", "timed out after 1 s"))

    def test_pagers_are_cat_and_there_is_no_input(self):
        with mock.patch.dict(os.environ, {"SHELL": "/bin/sh", "PAGER": "less"}):
            rc, out, note = G.run_in_shell('echo "$PAGER $GIT_PAGER"; cat; echo end', lambda c: None, 5)
        self.assertEqual((rc, out, note), (0, "cat cat\nend\n", ""))

    def test_the_command_is_not_on_the_shells_command_line(self):
        """Every user on the host can read a process's command line; the shell reads the command from a file."""
        for shell in ("/bin/sh", "/bin/bash"):
            if not os.path.exists(shell):
                continue
            with mock.patch.dict(os.environ, {"SHELL": shell}):
                rc, out, note = G.run_in_shell('x=SECRET-42; cd /; tr "\\0" " " < /proc/$$/cmdline; echo; pwd\n'
                                               'echo "two lines, $x"; exit 5', lambda c: None, 5)
            self.assertEqual(rc, 5, out)
            cmdline, cwd, last = out.splitlines()
            self.assertNotIn("SECRET", cmdline)
            self.assertRegex(cmdline, r"^\S+ /dev/fd/[0-9]+ $")
            self.assertEqual((cwd, last), ("/", "two lines, SECRET-42"))



class TestRunShell(Tmp):
    """The engine's side of :run: the limit from the settings, and the audit log."""

    def test_the_run_and_its_timeout_are_audited(self):
        eng = types.SimpleNamespace(audit=G.Audit(os.path.join(self.tmp, "audit.log")), sandbox=None,
                                    profile=types.SimpleNamespace(live_timeout=1),
                                    cfg=types.SimpleNamespace(live_timeout=300))
        eng.live_limit = lambda: G.Engine.live_limit(eng)
        p = types.SimpleNamespace(id="p1", fields={"command": "sleep 30"})
        with mock.patch.dict(os.environ, {"SHELL": "/bin/sh"}):
            self.assertEqual(G.Engine.run_shell(eng, p, "sleep 30", lambda c: None), (None, "", "timed out after 1 s"))
        with open(os.path.join(self.tmp, "audit.log")) as f:
            recs = [json.loads(x) for x in f]
        self.assertEqual([r["event"] for r in recs], ["run", "run_exit"])
        self.assertEqual((recs[1]["exit"], recs[1]["note"]), (None, "timed out after 1 s"))

    def test_the_profile_overrides_config_json_and_0_is_no_limit(self):
        eng = types.SimpleNamespace()
        for prof, cfg, want in ((None, 300, 300), (None, 0, None), (0, 300, None), (20, 0, 20), ("none", 45, 45)):
            eng.profile = None if prof == "none" else types.SimpleNamespace(live_timeout=prof)
            eng.cfg = types.SimpleNamespace(live_timeout=cfg)
            self.assertEqual(G.Engine.live_limit(eng), want, (prof, cfg))


class TestSetting(Tmp):
    """live_timeout in config.json and in a profile: whole seconds, 0 for none, anything else refused."""

    BAD = (-1, 86401, 1.5, "300", True, None, [5])

    def config(self, **data):
        home, _ = make_home(self.tmp, "http://127.0.0.1:1/v1") if not hasattr(self, "home") else (self.home, None)
        self.home = home
        G.write_private(os.path.join(home, "config.json"), json.dumps(data))
        return G.Config(home)

    def test_config_default_values_and_bad_ones(self):
        self.assertEqual(self.config().live_timeout, G.LIVE_TIMEOUT)
        self.assertEqual(G.LIVE_TIMEOUT, 300)
        self.assertEqual(G.STARTER_CONFIG["live_timeout"], 300)
        self.assertIn("live_timeout", G.STARTER_CONFIG["_help"])
        for good in (0, 1, 86400):
            self.assertEqual(self.config(live_timeout=good).live_timeout, good)
        for bad in self.BAD:
            with self.subTest(bad=bad), self.assertRaises(G.HoplonError) as cm:
                self.config(live_timeout=bad)
            self.assertIn("live_timeout must be whole seconds from 1 to 86400, or 0 for no limit", str(cm.exception))

    def test_profile_values_bad_ones_and_its_summary(self):
        self.assertIn("live_timeout", G.PROFILE_KEYS)
        self.assertIsNone(G.Profile({"name": "p"}, "p.json").live_timeout)
        p = G.Profile({"name": "p", "live_timeout": 30}, "p.json")
        self.assertEqual(p.live_timeout, 30)
        self.assertIn("live:     30 s time limit for commands that run outside the sandbox", p.summary()[0])
        self.assertIn("live:     NO time limit", G.Profile({"name": "p", "live_timeout": 0}, "p.json").summary()[0])
        self.assertNotIn("live:", G.Profile({"name": "p"}, "p.json").summary()[0])
        for bad in self.BAD:
            with self.subTest(bad=bad), self.assertRaises(G.HoplonError) as cm:
                G.Profile({"name": "p", "live_timeout": bad}, "p.json")
            self.assertEqual(cm.exception.code, G.EXIT_PROFILE)

    def test_adding_it_to_a_blessed_profile_needs_a_new_blessing(self):
        home, _ = make_home(self.tmp, "http://127.0.0.1:1/v1")
        path = os.path.join(home, "profiles", "p.json")
        os.makedirs(os.path.dirname(path))
        write_json(path, {"name": "p", "endpoint": "test"})
        bless_path(home, path)
        cfg = G.Config(home)
        self.assertEqual(G.bless_status(cfg, "profile", os.path.abspath(path), G.hash_file(path)), "blessed")
        write_json(path, {"name": "p", "endpoint": "test", "live_timeout": 0})
        self.assertNotEqual(G.bless_status(cfg, "profile", os.path.abspath(path), G.hash_file(path)), "blessed")

    def test_hello_says_the_limit_in_use(self):
        with FakeAPI([]) as api:
            home, ep = make_home(self.tmp, api.url)
            bless_path(home, ep)
            G.write_private(os.path.join(home, "config.json"), json.dumps({"live_timeout": 7}))
            proc = Proc(home, self.tmp, ["-e", "test"])
            try:
                self.assertEqual(proc.until("hello")["live_timeout"], 7)
            finally:
                proc.close()
            G.write_private(os.path.join(home, "config.json"), json.dumps({"live_timeout": 0}))
            proc = Proc(home, self.tmp, ["-e", "test"])
            try:
                self.assertIsNone(proc.until("hello")["live_timeout"])
            finally:
                proc.close()


if __name__ == "__main__":
    unittest.main()
