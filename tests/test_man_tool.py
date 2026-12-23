"""Tests for the optional manpage tool set (tools/man/).

Run: python3 -m unittest tests.test_man_tool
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

MAN_DIR = os.path.join(REPO, "tools", "man")


def _system_man_trusted():
    try:
        G.trusted_binary("man", ["/usr/local/bin", "/usr/bin", "/bin"])
        return True
    except (G.HoplonError, OSError):
        return False


class TestManToolSetManifest(unittest.TestCase):
    def setUp(self):
        self.ts = G.ToolSet("man", MAN_DIR)

    def test_manifest_and_guide_are_valid(self):
        self.assertIsNone(self.ts.error)
        self.assertIsNotNone(self.ts.hash)
        self.assertIn("man -k", self.ts.guide)
        self.assertEqual(set(self.ts.tools), {"search", "search_section", "whatis", "page", "section_page"})

    def test_all_tools_are_read_only_offline_auto_and_cost_zero(self):
        for name, tool in self.ts.tools.items():
            self.assertEqual(tool.access, "read", name)
            self.assertEqual(tool.network, "none", name)
            self.assertIsNone(tool.as_user, name)
            self.assertTrue(tool.auto, name)
            self.assertEqual(tool.cost(), 0, name)
            self.assertEqual(tool.program(), "man", name)

    def test_parameter_validation_blocks_flags_paths_and_injection(self):
        page_tool = self.ts.tools["page"]
        sec_tool = self.ts.tools["section_page"]
        search_tool = self.ts.tools["search"]
        search_sec_tool = self.ts.tools["search_section"]
        whatis_tool = self.ts.tools["whatis"]

        for ok in ("ls", "git-commit", "systemd.service", "Test2::Tools::Refcount", "g++", "systemd@.service"):
            self.assertEqual(page_tool.build(page_tool.check({"page": ok}))[1:], ["-P", "cat", "--", ok])
            self.assertEqual(whatis_tool.build(whatis_tool.check({"page": ok}))[1:], ["-f", "--", ok])

        for bad in ("", "-P", "--pager=sh", "/etc/passwd", "./secret", "../foo", ".env", "ls;id", "ls\nid", "foo/bar"):
            with self.assertRaises(ValueError, msg=bad):
                page_tool.check({"page": bad})
            with self.assertRaises(ValueError, msg=bad):
                whatis_tool.check({"page": bad})

        for ok_sec in ("1", "2", "3", "3ssl", "3perl", "5", "7", "8", "n", "l"):
            argv = sec_tool.build(sec_tool.check({"section": ok_sec, "page": "ls"}))
            self.assertEqual(argv[1:], ["-P", "cat", "--", ok_sec, "ls"])
            sargv = search_sec_tool.build(search_sec_tool.check({"section": ok_sec, "keyword": "copy"}))
            self.assertEqual(sargv[1:], ["-k", "-s", ok_sec, "--", "copy"])

        for bad_sec in ("", "0", "-1", "1/2", "1;id", "1 2", "all"):
            with self.assertRaises(ValueError, msg=bad_sec):
                sec_tool.check({"section": bad_sec, "page": "ls"})

        for ok_kw in ("ls", "list directory", "git-commit", "c++", "systemd.service"):
            self.assertEqual(search_tool.build(search_tool.check({"keyword": ok_kw}))[1:], ["-k", "--", ok_kw])

        for bad_kw in ("", "-k", "--regex", "foo;id", "foo|bar", "$(id)", "a\nb", ".*"):
            with self.assertRaises(ValueError, msg=bad_kw):
                search_tool.check({"keyword": bad_kw})


class TestManToolSetEndToEnd(Tmp):
    def _run_e2e(self, tool_dir, turns):
        with FakeAPI(turns) as api:
            home, epath = make_home(self.tmp, api.url)
            bless_path(home, epath)
            cfg_path = os.path.join(home, "config.json")
            with open(cfg_path, "w") as f:
                json.dump({"tool_dirs": [os.path.dirname(tool_dir)]}, f)
            ts = G.ToolSet("man", tool_dir)
            self.assertIsNone(ts.error)
            G.Config(home).set_blessed(os.path.abspath(tool_dir),
                                       {"kind": "tool_set", "name": "man", "hash": ts.hash})
            wd = self.path("wd")
            os.makedirs(wd, exist_ok=True)
            g = Proc(home, wd, ["-e", "test", "--tools", "man"])
            g.until("hello")
            g.send({"type": "user", "text": "Look up ls in the manpages"})
            done = g.until("done")
            events = list(g.events)
            g.close()
        return done, events, api.requests

    def test_man_tools_run_automatically_with_exact_argv(self):
        # Copy tools/man/ with search pointed at a local stub so this runs even inside userns sandboxes.
        bin_dir = self.path("bin")
        os.makedirs(bin_dir, mode=0o755)
        stub = os.path.join(bin_dir, "man")
        with open(stub, "w") as f:
            f.write("#!/bin/sh\nprintf 'ARGV:%s\\n' \"$*\"\n")
        os.chmod(stub, 0o755)

        tparent = self.path("tsets")
        tdir = os.path.join(tparent, "man")
        shutil.copytree(MAN_DIR, tdir)
        manifest = os.path.join(tdir, "tools.json")
        with open(manifest) as f:
            data = json.load(f)
        data["search"] = [bin_dir]
        with open(manifest, "w") as f:
            json.dump(data, f)

        turns = [
            call("man__search", keyword="list directory"),
            call("man__section_page", section="1", page="ls"),
            call("man__page", page="ls"),
            reply("Checked the ls(1) manpage."),
        ]
        done, events, requests = self._run_e2e(tdir, turns)
        self.assertEqual(done["reason"], "reply")
        proposals = [e for e in events if e["type"] == "proposal" and e["kind"] == "tool"]
        self.assertEqual([p["tool"] for p in proposals], ["search", "section_page", "page"])
        self.assertTrue(all(p.get("auto") is True for p in proposals), proposals)
        results = [e for e in events if e["type"] == "result"]
        self.assertEqual([r.get("output", "").strip() for r in results], [
            "ARGV:-k -- list directory",
            "ARGV:-P cat -- 1 ls",
            "ARGV:-P cat -- ls",
        ])
        # Verify tool outputs reached the model
        last_msgs = requests[-1]["body"]["messages"]
        tool_msgs = [m["content"] for m in last_msgs if m.get("role") == "tool"]
        self.assertTrue(any("ARGV:-P cat -- 1 ls" in c for c in tool_msgs), tool_msgs)

    @unittest.skipUnless(_system_man_trusted(), "system man binary is not owned by root/self in this environment")
    def test_real_system_man_runs_automatically(self):
        turns = [
            call("man__search", keyword="list directory"),
            call("man__section_page", section="1", page="ls"),
            reply("Checked the real ls(1) manpage."),
        ]
        done, events, requests = self._run_e2e(MAN_DIR, turns)
        self.assertEqual(done["reason"], "reply")
        proposals = [e for e in events if e["type"] == "proposal" and e["kind"] == "tool"]
        self.assertEqual([p["tool"] for p in proposals], ["search", "section_page"])
        self.assertTrue(all(p.get("auto") is True for p in proposals), proposals)
        results = [e for e in events if e["type"] == "result"]
        self.assertEqual(len(results), 2)
        self.assertIn("ls", results[1].get("output", "").lower())


if __name__ == "__main__":
    unittest.main()
