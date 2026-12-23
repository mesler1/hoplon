"""Tests for the shipped account, clock and lustre tool sets (tools/account/, tools/clock/, tools/lustre/).

Run: python3 -m unittest tests.test_account_lustre_clock
"""

import os
import re
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from fakeapi import FakeAPI, call, reply  # noqa: E402
from test_hoplon import G, Proc, Tmp, bless_path, make_home  # noqa: E402


def tool_set(name):
    return G.ToolSet(name, os.path.join(REPO, "tools", name))


class TestManifests(unittest.TestCase):
    def test_each_set_loads_with_its_guide(self):
        for name, tools, word in (
                ("account", {"id", "groups", "home_space", "home_inodes", "space", "quota"}, "quota"),
                ("clock", {"now", "utc"}, "date"),
                ("lustre", {"mounts", "df", "df_all", "inodes", "my_quota"},
                 "OST")):
            ts = tool_set(name)
            self.assertIsNone(ts.error, name)
            self.assertEqual(set(ts.tools), tools, name)
            self.assertIn(word, ts.guide, name)

    def test_all_are_read_only_and_all_but_quota_run_without_asking(self):
        for name in ("account", "clock", "lustre"):
            for tname, t in tool_set(name).tools.items():
                self.assertEqual(t.access, "read", (name, tname))
                self.assertIsNone(t.as_user, (name, tname))
                asks = (name, tname) == ("account", "quota")      # it may ask an NFS server (rpc.rquotad)
                self.assertEqual(t.network == "none", not asks, (name, tname))
                self.assertEqual(t.auto, not asks, (name, tname))
                self.assertEqual(t.cost(), 1 if asks else 0, (name, tname))

    def test_the_clock_can_be_asked_again_at_once_and_never_answers_from_a_cache(self):
        for t in tool_set("clock").tools.values():
            self.assertEqual((t.min_interval, t.cache), (0, 0))


class TestParameters(unittest.TestCase):
    def test_home_space_takes_only_the_home_and_what_is_under_it(self):
        t = tool_set("account").tools["home_space"]
        home = os.path.realpath(os.path.expanduser("~"))
        self.assertEqual(t.build(t.check({"dir": "~"}))[-2:], ["--", home])
        for bad in ("/etc", "~/.ssh", "-h", "~/../.."):
            with self.assertRaises(ValueError, msg=bad):
                t.check({"dir": bad})

    def test_nothing_takes_a_user_or_group_name(self):
        for name in ("account", "clock", "lustre"):
            for tname, t in tool_set(name).tools.items():
                kinds = {p.kind for p in t.params.values()}
                self.assertLessEqual(kinds, {"path"}, (name, tname))
        t = tool_set("lustre").tools["my_quota"]
        self.assertEqual(t.build(t.check({"path": "/"}))[1:], ["quota", "-h", "/"])


class TestRealRuns(Tmp):
    def test_account_and_clock_tools_run_without_asking_and_show_what_the_host_says(self):
        turns = [call("clock__now"), call("clock__utc"), call("account__id"), call("account__groups"),
                 call("account__home_space", dir="~"), reply("done")]
        with FakeAPI(turns) as api:
            home, epath = make_home(self.tmp, api.url)
            bless_path(home, epath)
            cfg = G.Config(home)
            for name in ("account", "clock", "lustre"):
                tdir = os.path.join(REPO, "tools", name)
                cfg.set_blessed(tdir, {"kind": "tool_set", "name": name, "hash": tool_set(name).hash})
            wd = self.path("wd")
            os.makedirs(wd, exist_ok=True)
            g = Proc(home, wd, ["-e", "test", "--tools", "account", "--tools", "clock", "--tools", "lustre"])
            g.until("hello")
            g.send({"type": "user", "text": "who and when am I"})
            done = g.until("done")
            events = list(g.events)
            g.close()
        self.assertEqual(done["reason"], "reply")
        props = [e for e in events if e["type"] == "proposal" and e["kind"] == "tool"]
        self.assertEqual(len(props), 5)
        self.assertTrue(all(p.get("auto") is True for p in props), props)
        out = [e.get("output", "").strip() for e in events if e["type"] == "result"]
        self.assertRegex(out[0], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d \S+ \(UTC[+-]\d\d:\d\d\) \w+day, ISO week \d\d, "
                                 r"day \d{3}$")
        self.assertRegex(out[1], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ \w+day, epoch \d+$")
        self.assertTrue(out[2].startswith(f"uid={os.getuid()}("), out[2])
        self.assertIn(re.split(r"\s+", out[3])[0], out[2])
        self.assertIn("Avail", out[4])


if __name__ == "__main__":
    unittest.main()
