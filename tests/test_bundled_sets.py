"""Tests for bundled optional tool sets (tools/git/, tools/systemd/) and profiles/sandbox-worker.json.

Run: python3 -m unittest tests.test_bundled_sets
"""

import json
import os
import shutil
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from fakeapi import FakeAPI, call, reply  # noqa: E402
from test_hoplon import G, Proc, Tmp, bless_path, make_home  # noqa: E402

GIT_DIR = os.path.join(REPO, "tools", "git")
SYSTEMD_DIR = os.path.join(REPO, "tools", "systemd")
WORKER_PROFILE = os.path.join(REPO, "profiles", "sandbox-worker.json")


class TestGitToolSet(unittest.TestCase):
    def setUp(self):
        self.ts = G.ToolSet("git", GIT_DIR)

    def test_manifest_guide_and_safety_flags(self):
        self.assertIsNone(self.ts.error)
        self.assertIsNotNone(self.ts.hash)
        self.assertIn("read-only", self.ts.guide)
        self.assertEqual(set(self.ts.tools), {"status", "branches", "log", "diff_stat", "diff", "diff_staged", "show"})
        for name, tool in self.ts.tools.items():
            self.assertEqual(tool.access, "read", name)
            self.assertEqual(tool.network, "none", name)
            self.assertIsNone(tool.as_user, name)
            self.assertTrue(tool.auto, name)
            self.assertEqual(tool.cost(), 0, name)
            self.assertEqual(tool.program(), "git", name)
            self.assertIn("--no-optional-locks", tool.argv, name)
            self.assertIn("--no-pager", tool.argv, name)
            self.assertIn("core.fsmonitor=false", tool.argv, name)
            self.assertIn("core.hooksPath=/dev/null", tool.argv, name)

    def test_parameter_validation(self):
        show = self.ts.tools["show"]
        log = self.ts.tools["log"]

        for ok in ("HEAD", "HEAD~1", "main", "origin/main", "v1.2.3", "e697883", "HEAD^2"):
            argv = show.build(show.check({"rev": ok}))
            self.assertEqual(argv[-2:], [ok, "--"])

        for bad in ("", "-p", "--exec=id", "HEAD:.env", ":.env", "HEAD;id", "HEAD\nid", "HEAD .."):
            with self.assertRaises(ValueError, msg=bad):
                show.check({"rev": bad})

        self.assertEqual(log.check({"count": "10"})["count"], "10")
        for bad_count in ("0", "-1", "101", "abc", "10;id"):
            with self.assertRaises(ValueError, msg=bad_count):
                log.check({"count": bad_count})


class TestSystemdToolSet(unittest.TestCase):
    def setUp(self):
        self.ts = G.ToolSet("systemd", SYSTEMD_DIR)

    def test_manifest_and_guide(self):
        self.assertIsNone(self.ts.error)
        self.assertIsNotNone(self.ts.hash)
        self.assertIn("journalctl", self.ts.guide)
        self.assertEqual(set(self.ts.tools),
                         {"failed", "list_units", "status", "timers", "journal_unit", "journal_errors"})
        for name, tool in self.ts.tools.items():
            self.assertEqual(tool.access, "read", name)
            self.assertEqual(tool.network, "none", name)
            self.assertIsNone(tool.as_user, name)
            self.assertTrue(tool.auto, name)
            self.assertEqual(tool.cost(), 0, name)
            self.assertIn("--no-pager", tool.argv, name)

    def test_parameter_validation(self):
        status = self.ts.tools["status"]
        j_unit = self.ts.tools["journal_unit"]
        list_units = self.ts.tools["list_units"]

        for ok in ("nginx.service", "sshd", "user@1000.service", "docker.socket", "systemd-journald.service"):
            self.assertEqual(status.build(status.check({"unit": ok}))[-1], ok)
            self.assertEqual(j_unit.build(j_unit.check({"unit": ok, "lines": "50"}))[-1], ok)

        for bad in ("", "--all", "-f", "/etc/passwd", "../foo", "nginx;id", "nginx\nid", "a b"):
            with self.assertRaises(ValueError, msg=bad):
                status.check({"unit": bad})
            with self.assertRaises(ValueError, msg=bad):
                j_unit.check({"unit": bad, "lines": "50"})

        self.assertEqual(list_units.check({"type": "service", "state": "failed"}),
                         {"type": "service", "state": "failed"})
        with self.assertRaises(ValueError):
            list_units.check({"type": "bogus", "state": "failed"})
        with self.assertRaises(ValueError):
            j_unit.check({"unit": "sshd", "lines": "201"})


class TestBundledProfiles(unittest.TestCase):
    def test_sandbox_worker_profile_is_valid(self):
        with open(WORKER_PROFILE) as f:
            data = json.load(f)
        prof = G.Profile(data, WORKER_PROFILE)
        self.assertEqual(prof.name, "sandbox-worker")
        self.assertTrue(prof.coding)
        self.assertIsNotNone(prof.sandbox)
        self.assertIsNotNone(prof.work)
        self.assertEqual(prof.work["steps_per_item"], 20)
        self.assertEqual(prof.work["time_limit"], 7200)


class TestBundledSetsEndToEnd(Tmp):
    def test_git_and_systemd_sets_auto_run_when_enabled(self):
        bin_dir = self.path("bin")
        os.makedirs(bin_dir, mode=0o755)
        for prog in ("git", "systemctl", "journalctl"):
            stub = os.path.join(bin_dir, prog)
            with open(stub, "w") as f:
                f.write(f"#!/bin/sh\nprintf '{prog}:%s\\n' \"$*\"\n")
            os.chmod(stub, 0o755)

        tparent = self.path("tsets")
        os.makedirs(tparent, exist_ok=True)
        for name, src in (("git", GIT_DIR), ("systemd", SYSTEMD_DIR)):
            dst = os.path.join(tparent, name)
            shutil.copytree(src, dst)
            manifest = os.path.join(dst, "tools.json")
            with open(manifest) as f:
                data = json.load(f)
            data["search"] = [bin_dir]
            with open(manifest, "w") as f:
                json.dump(data, f)

        turns = [
            call("git__status"),
            call("git__log", count="5"),
            call("systemd__failed"),
            call("systemd__journal_unit", unit="sshd.service", lines="20"),
            reply("Checked git and systemd."),
        ]
        with FakeAPI(turns) as api:
            home, epath = make_home(self.tmp, api.url)
            bless_path(home, epath)
            with open(os.path.join(home, "config.json"), "w") as f:
                json.dump({"tool_dirs": [tparent]}, f)
            cfg = G.Config(home)
            for name in ("git", "systemd"):
                tdir = os.path.join(tparent, name)
                ts = G.ToolSet(name, tdir)
                self.assertIsNone(ts.error)
                cfg.set_blessed(os.path.abspath(tdir), {"kind": "tool_set", "name": name, "hash": ts.hash})

            wd = self.path("wd")
            os.makedirs(wd, exist_ok=True)
            g = Proc(home, wd, ["-e", "test", "--tools", "git", "--tools", "systemd"])
            g.until("hello")
            g.send({"type": "user", "text": "check status"})
            done = g.until("done")
            events = list(g.events)
            g.close()

        self.assertEqual(done["reason"], "reply")
        proposals = [e for e in events if e["type"] == "proposal" and e["kind"] == "tool"]
        self.assertEqual([(p["set"], p["tool"]) for p in proposals],
                         [("git", "status"), ("git", "log"), ("systemd", "failed"), ("systemd", "journal_unit")])
        self.assertTrue(all(p.get("auto") is True for p in proposals), proposals)
        results = [e.get("output", "").strip() for e in events if e["type"] == "result"]
        self.assertEqual(len(results), 4)
        self.assertTrue(results[0].startswith("git:--no-optional-locks"))
        self.assertIn("log -n 5 --oneline --decorate", results[1])
        self.assertEqual(results[2], "systemctl:--no-pager --plain --failed")
        self.assertEqual(results[3], "journalctl:--no-pager -n 20 -u sshd.service")


if __name__ == "__main__":
    unittest.main()
