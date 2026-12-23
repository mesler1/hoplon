"""Tests for the Slurm panel (panels/slurm/): manifest, binary lookup, parsers, UI, TTL caching,
strict parameter validation, and all 8 offered model functions. No real Slurm or tmux required."""

import curses
import importlib.util
import json
import os
import queue
import stat
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
PANEL_DIR = os.path.join(REPO, "panels", "slurm")
sys.path.insert(0, os.path.join(REPO, "tui"))

import panelkit as pk  # noqa: E402

_SPEC = importlib.util.spec_from_file_location("slurm_panel", os.path.join(PANEL_DIR, "slurm.py"))
slurm = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(slurm)

DOWN_NODES = "c003|down*|Not responding|root|2026-11-30T01:00:00\nc002|drained|bad DIMM|root|2026-11-30T00:30:00\n"
NODES = """c001|batch*|idle|0/32/0/32|192000|none
c002|batch*|drained|0/0/32/32|192000|bad DIMM
c002|debug|drained|0/0/32/32|192000|bad DIMM
c003|batch*|down*|0/0/32/32|192000|Not responding
c004|batch*|mixed|16/16/0/32|192000|none
"""
PARTS = "batch*|up|2-00:00:00|4|1/1/2/4|16/48/64/128\ndebug|down|1:00:00|1|0/0/1/1|0/0/32/32\n"
QUEUE = """101|batch|train|alice|RUNNING|1:00:00|2|c004
102|batch|eval|alice|PENDING|0:00|1|(Resources)
103|batch|other|bob|RUNNING|5:00|1|c004
"""
SACCT = "100|prep|batch|COMPLETED|0:0|00:12:00|2026-11-29T10:00:00|2026-11-29T10:12:00|c001\n"
JOB_DETAIL = "JobId=101 JobName=train UserId=alice(1000) JobState=RUNNING Reason=None\n"
NODE_DETAIL = "NodeName=c003 State=DOWN* Reason=Not responding\n"


class FakeLink:
    def __init__(self):
        self.sent = []
        self.inbox = queue.Queue()

    def send(self, msg):
        self.sent.append(msg)
        return True


class FakeClock:
    def __init__(self, now=100.0):
        self.now = now

    def __call__(self):
        return self.now


class FakeRunner:
    def __init__(self, responses=None, fail=None):
        self.calls = []
        self.responses = dict(responses or {})
        self.fail = dict(fail or {})

    def __call__(self, argv):
        self.calls.append(list(argv))
        cmd = argv[0]
        if cmd in self.fail:
            return None, self.fail[cmd]
        if cmd == "sinfo":
            if "-R" in argv:
                return self.responses.get("down_nodes", DOWN_NODES), None
            if "-N" in argv:
                return self.responses.get("nodes", NODES), None
            if "-s" in argv:
                return self.responses.get("partitions", PARTS), None
        if cmd == "squeue":
            return self.responses.get("queue", QUEUE), None
        if cmd == "scontrol":
            if len(argv) >= 3 and argv[1] == "show" and argv[2] == "job":
                return self.responses.get("job", JOB_DETAIL), None
            if len(argv) >= 3 and argv[1] == "show" and argv[2] == "node":
                return self.responses.get("node", NODE_DETAIL), None
        if cmd == "sacct":
            return self.responses.get("jobs_history", SACCT), None
        if cmd == "scancel":
            return self.responses.get("cancel_job", ""), None
        return None, f"unexpected command: {argv}"


def plain(lines):
    return "\n".join("".join(t for t, _ in ln) for ln in lines)


def make_panel(runner=None, clock=None, user="alice"):
    p = slurm.Slurm(user=user, runner=runner or FakeRunner(), clock=clock or FakeClock())
    p.link = FakeLink()
    return p


class TestManifest(unittest.TestCase):
    def test_panel_json_and_program_are_valid(self):
        manifest_path = os.path.join(PANEL_DIR, "panel.json")
        self.assertTrue(os.path.isfile(manifest_path))
        with open(manifest_path, encoding="utf-8") as f:
            data = json.load(f)
        self.assertIsInstance(data, dict)
        self.assertEqual(data["name"], "slurm")
        self.assertEqual(data["program"], "slurm.py")
        self.assertTrue(isinstance(data.get("description"), str) and data["description"].strip())
        self.assertTrue(set(data.keys()) <= {"name", "description", "program"})

        prog_path = os.path.join(PANEL_DIR, data["program"])
        self.assertTrue(os.path.isfile(prog_path))
        self.assertTrue(os.access(prog_path, os.X_OK))


class TestSubprocessHelpers(unittest.TestCase):
    def test_find_bin_prefers_env_then_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = os.path.join(tmp, "sinfo")
            with open(exe, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\necho 'c001|batch*|idle|0/1/0/1|1000|none'\n")
            os.chmod(exe, stat.S_IRWXU)
            old = os.environ.get("HOPLON_SLURM_BIN")
            os.environ["HOPLON_SLURM_BIN"] = tmp
            try:
                self.assertEqual(slurm.find_bin("sinfo"), exe)
                out, err = slurm.run_cmd(["sinfo", "-N"])
                self.assertIsNone(err)
                self.assertIn("c001", out)
            finally:
                if old is None:
                    os.environ.pop("HOPLON_SLURM_BIN", None)
                else:
                    os.environ["HOPLON_SLURM_BIN"] = old

    def test_run_cmd_missing_and_nonzero_exit(self):
        out, err = slurm.run_cmd(["definitely_missing_slurm_bin_xyz"])
        self.assertIsNone(out)
        self.assertEqual(err, "definitely_missing_slurm_bin_xyz not found")

        with tempfile.TemporaryDirectory() as tmp:
            exe = os.path.join(tmp, "scancel")
            with open(exe, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\necho 'permission denied' >&2\nexit 1\n")
            os.chmod(exe, stat.S_IRWXU)
            old = os.environ.get("HOPLON_SLURM_BIN")
            os.environ["HOPLON_SLURM_BIN"] = tmp
            try:
                out, err = slurm.run_cmd(["scancel", "101"])
                self.assertIsNone(out)
                self.assertEqual(err, "exit 1: permission denied")
            finally:
                if old is None:
                    os.environ.pop("HOPLON_SLURM_BIN", None)
                else:
                    os.environ["HOPLON_SLURM_BIN"] = old

    def test_run_cmd_timeout_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = os.path.join(tmp, "squeue")
            with open(exe, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\nsleep 2\n")
            os.chmod(exe, stat.S_IRWXU)
            old = os.environ.get("HOPLON_SLURM_BIN")
            os.environ["HOPLON_SLURM_BIN"] = tmp
            try:
                out, err = slurm.run_cmd(["squeue"], timeout=0.05)
                self.assertIsNone(out)
                self.assertIn("timed out", err)
            finally:
                if old is None:
                    os.environ.pop("HOPLON_SLURM_BIN", None)
                else:
                    os.environ["HOPLON_SLURM_BIN"] = old


class TestParsing(unittest.TestCase):
    def test_parse_nodes_dedupes_partitions_and_sorts_bad_first(self):
        nodes = slurm.parse_nodes(NODES)
        self.assertEqual([n["name"] for n in nodes], ["c003", "c002", "c001", "c004"])
        c002 = next(n for n in nodes if n["name"] == "c002")
        self.assertEqual(c002["partitions"], ["batch*", "debug"])
        self.assertEqual(c002["reason"], "bad DIMM")
        self.assertEqual(next(n for n in nodes if n["name"] == "c001")["reason"], "")

    def test_parse_partitions(self):
        parts = slurm.parse_partitions(PARTS)
        self.assertEqual(len(parts), 2)
        self.assertEqual(parts[0], {"name": "batch*", "avail": "up", "limit": "2-00:00:00", "nodes": "1/1/2/4"})
        self.assertEqual(parts[1]["avail"], "down")

    def test_parse_queue_counts_and_user_jobs(self):
        counts, mine = slurm.parse_queue(QUEUE, "alice")
        self.assertEqual(counts, {"RUNNING": 2, "PENDING": 1})
        self.assertEqual([j["id"] for j in mine], ["101", "102"])

    def test_malformed_lines_are_skipped(self):
        self.assertEqual(slurm.parse_nodes("garbage\n\nx|y\n"), [])
        self.assertEqual(slurm.parse_partitions("bad\n"), [])
        self.assertEqual(slurm.parse_queue("bad\n", "alice"), ({}, []))


class TestUI(unittest.TestCase):
    def test_overview_rendering_and_styles(self):
        p = make_panel()
        p.refresh()
        lines = p.lines(80)
        text = plain(lines)
        self.assertIn("NODES (4)", text)
        self.assertIn("down* 1 · drained 1 · idle 1 · mixed 1", text)
        self.assertIn("bad DIMM", text)
        self.assertNotIn("c001", text)
        self.assertIn("PARTITIONS", text)
        self.assertIn("QUEUE", text)
        self.assertIn("pending 1 · running 2", text)
        self.assertIn("MY JOBS (alice)", text)
        self.assertNotIn("bob", text)

        styles = {t.strip(): s for ln in lines for t, s in ln if t.strip()}
        self.assertEqual(styles["drained"], pk.RISK)
        self.assertEqual(styles["down*"], pk.RISK)
        self.assertEqual(styles["PENDING"], pk.WAITING)
        self.assertEqual(styles["RUNNING"], pk.GOOD)

        # context() has concise plain-text summary
        self.assertIsNotNone(p.offered)
        self.assertIn("NODES (4)", p.offered)
        self.assertIn("bad DIMM", p.offered)
        self.assertIn("MY JOBS (alice)", p.offered)

    def test_filter_and_escape(self):
        p = make_panel()
        p.refresh()
        p.ask = lambda prompt: "c001" if prompt == "filter: " else ""
        p.key("/")
        self.assertIn("c001", plain(p.lines(80)))
        p.key("\x1b")
        self.assertNotIn("c001", plain(p.lines(80)))

    def test_navigation_detail_click_insert_attach_and_quit(self):
        runner = FakeRunner()
        p = make_panel(runner=runner)
        p.refresh()
        p.lines(80)

        # Down selects first selectable row (c003)
        self.assertTrue(p.key(curses.KEY_DOWN))
        self.assertEqual(p.selected(), ("node", "c003"))

        # Insert puts selected id in input box
        p.key("i")
        self.assertEqual(p.link.sent[-1], {"type": "insert", "text": "c003"})

        # Enter opens node detail
        p.key("\n")
        self.assertEqual(runner.calls[-1], ["scontrol", "show", "node", "c003"])
        self.assertIn("NodeName=c003", plain(p.lines(80)))

        # Attach while in detail attaches detail text
        p.key("a")
        self.assertEqual(p.link.sent[-1], {"type": "attach", "label": "Slurm node c003", "text": NODE_DETAIL})

        # Esc returns to overview, then 'a' attaches overview
        p.key("\x1b")
        self.assertIn("NODES (4)", plain(p.lines(80)))
        p.key("a")
        self.assertEqual(p.link.sent[-1]["type"], "attach")
        self.assertEqual(p.link.sent[-1]["label"], "Slurm overview")
        self.assertIn("MY JOBS (alice)", p.link.sent[-1]["text"])

        # Move down with 'j' / up with 'k' and open job detail via click
        p.lines(80)
        p.key("j")
        self.assertEqual(p.selected(), ("node", "c002"))
        p.key("k")
        self.assertEqual(p.selected(), ("node", "c003"))

        lines = p.lines(80)
        job_row = next(i for i, ln in enumerate(lines) if "102" in "".join(t for t, _ in ln))
        p.click(0)                  # header row: ignored
        self.assertIsNone(p._detail)
        p.click(job_row)
        self.assertEqual(runner.calls[-1], ["scontrol", "show", "job", "102"])
        self.assertIn("JobId=101", plain(p.lines(80)))

        # q / Q closes panel
        self.assertFalse(p.key("q"))
        self.assertFalse(p.key("Q"))

    def test_tick_initial_refresh_and_30s_interval_without_error_spam(self):
        clock = FakeClock(10.0)
        runner = FakeRunner(fail={"sinfo": "sinfo not found", "squeue": "squeue not found"})
        p = make_panel(runner=runner, clock=clock)

        p.tick()
        self.assertEqual(len(runner.calls), 3)
        self.assertIn("nodes: sinfo not found", plain(p.lines(80)))

        # Simulated 0.2s ticks before 30s should not re-run commands
        for dt in (0.2, 5.0, 29.9):
            clock.now = 10.0 + dt
            p.tick()
        self.assertEqual(len(runner.calls), 3)

        # At +30s, tick auto-refreshes
        clock.now = 40.0
        p.tick()
        self.assertEqual(len(runner.calls), 6)


class TestOfferedFunctions(unittest.TestCase):
    def call(self, p, fn, args=None, cid="c1"):
        p.handle({"type": "call", "id": cid, "function": fn, "args": args or {}})
        return p.link.sent[-1]

    def test_changes_flags(self):
        p = make_panel()
        self.assertEqual(len(p.functions), 8)
        for fn in ("down_nodes", "nodes", "partitions", "queue", "job", "node", "jobs_history"):
            self.assertFalse(p.functions[fn][0]["changes"], fn)
        self.assertTrue(p.functions["cancel_job"][0]["changes"])

    def test_all_8_functions_exact_argv_and_responses(self):
        runner = FakeRunner()
        p = make_panel(runner=runner, user="alice")

        res = self.call(p, "down_nodes")
        self.assertTrue(res["ok"])
        self.assertEqual(runner.calls[-1], ["sinfo", "-R", "-h", "-o", "%N|%T|%E|%u|%H"])

        res = self.call(p, "nodes")
        self.assertTrue(res["ok"])
        self.assertEqual(runner.calls[-1], ["sinfo", "-N", "-h", "-o", "%N|%P|%T|%C|%m|%E"])

        res = self.call(p, "partitions")
        self.assertTrue(res["ok"])
        self.assertEqual(runner.calls[-1], ["sinfo", "-s", "-h", "-o", "%P|%a|%l|%D|%F|%C"])

        res = self.call(p, "queue")
        self.assertTrue(res["ok"])
        self.assertEqual(runner.calls[-1], ["squeue", "-h", "-o", "%i|%P|%j|%u|%T|%M|%D|%R"])

        res = self.call(p, "queue", {"user": "alice", "partition": "batch"})
        self.assertTrue(res["ok"])
        self.assertEqual(
            runner.calls[-1],
            ["squeue", "-h", "-u", "alice", "-p", "batch", "-o", "%i|%P|%j|%u|%T|%M|%D|%R"],
        )

        res = self.call(p, "job", {"id": "101_2"})
        self.assertTrue(res["ok"])
        self.assertEqual(runner.calls[-1], ["scontrol", "show", "job", "101_2"])

        res = self.call(p, "node", {"name": "c003"})
        self.assertTrue(res["ok"])
        self.assertEqual(runner.calls[-1], ["scontrol", "show", "node", "c003"])

        res = self.call(p, "jobs_history")
        self.assertTrue(res["ok"])
        self.assertEqual(runner.calls[-1], [
            "sacct", "-u", "alice", "-X", "-S", "now-1day", "-P",
            "--format=JobID,JobName,Partition,State,ExitCode,Elapsed,Start,End,NodeList",
        ])

        res = self.call(p, "jobs_history", {"user": "bob"})
        self.assertTrue(res["ok"])
        self.assertEqual(runner.calls[-1][2], "bob")

        runner.calls.clear()
        res = self.call(p, "cancel_job", {"id": "101"})
        self.assertTrue(res["ok"])
        self.assertIn("cancelled job 101", res["output"])
        # scancel ran, sinfo stayed cached, and invalidated squeue re-ran on refresh
        self.assertEqual(runner.calls[0], ["scancel", "101"])
        self.assertEqual(runner.calls[1:], [["squeue", "-h", "-o", "%i|%P|%j|%u|%T|%M|%D|%R"]])

    def test_ttl_caching_and_refresh_clear(self):
        clock = FakeClock(100.0)
        runner = FakeRunner()
        p = make_panel(runner=runner, clock=clock)

        # sinfo cached 30s
        self.call(p, "nodes")
        self.call(p, "nodes")
        self.assertEqual(len(runner.calls), 1)
        clock.now = 129.0
        self.call(p, "nodes")
        self.assertEqual(len(runner.calls), 1)
        clock.now = 130.0
        self.call(p, "nodes")
        self.assertEqual(len(runner.calls), 2)

        # sacct cached 30s
        runner.calls.clear()
        self.call(p, "jobs_history")
        self.call(p, "jobs_history")
        self.assertEqual(len(runner.calls), 1)
        clock.now = 160.0
        self.call(p, "jobs_history")
        self.assertEqual(len(runner.calls), 2)

        # squeue cached 15s
        runner.calls.clear()
        self.call(p, "queue")
        self.call(p, "queue")
        self.assertEqual(len(runner.calls), 1)
        clock.now = 175.0
        self.call(p, "queue")
        self.assertEqual(len(runner.calls), 2)

        # scontrol and scancel are NOT cached (0s)
        runner.calls.clear()
        self.call(p, "job", {"id": "101"})
        self.call(p, "job", {"id": "101"})
        self.call(p, "node", {"name": "c003"})
        self.call(p, "node", {"name": "c003"})
        self.assertEqual(len(runner.calls), 4)

        # Pressing 'r' clears cache and refreshes
        runner.calls.clear()
        self.call(p, "down_nodes")
        self.assertEqual(len(runner.calls), 1)
        p.key("r")
        self.call(p, "down_nodes")
        # 3 from refresh() + 1 from down_nodes after cache clear
        self.assertEqual(len(runner.calls), 5)

        # cancel_job invalidates squeue cache
        runner.calls.clear()
        self.call(p, "queue", {"user": "alice"})
        self.assertEqual(len(runner.calls), 1)
        self.call(p, "cancel_job", {"id": "101"})
        runner.calls.clear()
        self.call(p, "queue", {"user": "alice"})
        self.assertEqual(len(runner.calls), 1)

    def test_strict_regex_rejection_never_calls_runner(self):
        runner = FakeRunner()
        p = make_panel(runner=runner)

        bad_calls = [
            ("job", {"id": "; rm -rf /"}),
            ("job", {"id": "--all"}),
            ("job", {"id": "101\n"}),
            ("job", {"id": ""}),
            ("cancel_job", {"id": "; rm -rf /"}),
            ("cancel_job", {"id": "--all"}),
            ("node", {"name": "../n"}),
            ("node", {"name": "-n"}),
            ("queue", {"user": "root;id"}),
            ("queue", {"partition": "-p"}),
            ("jobs_history", {"user": "root;id"}),
            ("jobs_history", {"user": "../bob"}),
        ]
        for fn, args in bad_calls:
            res = self.call(p, fn, args)
            self.assertFalse(res["ok"], f"{fn} {args}")
            self.assertIn("ValueError:", res["output"], f"{fn} {args}")
        self.assertEqual(runner.calls, [])

    def test_command_failure_returns_ok_false(self):
        runner = FakeRunner(fail={"scontrol": "slurmctld unreachable"})
        p = make_panel(runner=runner)
        res = self.call(p, "job", {"id": "101"})
        self.assertFalse(res["ok"])
        self.assertEqual(res["output"], "RuntimeError: slurmctld unreachable")


if __name__ == "__main__":
    unittest.main()
