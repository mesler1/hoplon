"""Tests for issue #119: automatic conversation compaction at a configurable context percentage.

Run: python3 -m unittest tests.test_auto_compact
"""

import json
import os
import sys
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


def text_of(block, w=120):
    return "\n".join("".join(t for t, _ in ln) for ln in block.lines(w))


class TestAutoCompactConfig(Tmp):
    def test_config_and_profile_parsing(self):
        home = self.path("home")
        os.makedirs(home)
        # Default is 80%
        self.assertEqual(G.Config(home).auto_compact, 80)

        for raw, expected in ((70, 70), (20, 20), (95, 95), (0, None), (None, None), (False, None)):
            with open(os.path.join(home, "config.json"), "w") as f:
                json.dump({"auto_compact": raw}, f)
            self.assertEqual(G.Config(home).auto_compact, expected, raw)

        for bad in (10, 99, -5, True, "80", 75.5):
            with open(os.path.join(home, "config.json"), "w") as f:
                json.dump({"auto_compact": bad}, f)
            with self.assertRaises(G.HoplonError, msg=bad):
                G.Config(home)

        p = G.Profile({"name": "p1", "auto_compact": 65}, "p1.json")
        self.assertTrue(p.auto_compact_set)
        self.assertEqual(p.auto_compact, 65)
        p_off = G.Profile({"name": "p2", "auto_compact": 0}, "p2.json")
        self.assertTrue(p_off.auto_compact_set)
        self.assertIsNone(p_off.auto_compact)


class TestAutoCompactEndToEnd(Tmp):
    def test_auto_compacts_by_pruning_at_default_80_percent_and_keeps_new_message(self):
        turns = [
            call("read_file", path="big.txt", reason="r"),
            reply("one"),
            reply("two"),
            reply("three"),
            reply("after auto-compact"),
        ]
        with FakeAPI(turns) as api:
            home, epath = make_home(self.tmp, api.url, context_limit=8000)   # room for the system prompt and tool definitions
            bless_path(home, epath)
            wd = self.path("wd")
            os.makedirs(wd)
            with open(os.path.join(wd, "big.txt"), "w") as f:
                f.write("word " * 2000)                     # ~2500 tokens
            g = Proc(home, wd, ["-e", "test", "-S", "s1"])
            hello = g.until("hello")
            self.assertIn("auto_compact", hello["features"])
            self.assertEqual(hello["context"]["auto_compact"], 80)

            g.send({"type": "user", "text": "read it"})
            p = g.until("proposal")
            g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": "accept"})
            g.until("done")
            for text in ("t2", "t3"):
                g.send({"type": "user", "text": text})
                g.until("done")

            # Push past 80% (and even past 100% before pruning): auto-compact prunes big.txt and succeeds
            big = "q " * 5000                               # ~2500 tokens
            g.send({"type": "user", "text": big})
            done = g.until("done", "error")
            events = list(g.events)
            g.close()

        self.assertEqual(done["type"], "done")
        compacted = [e for e in events if e["type"] == "compacted"]
        self.assertEqual(len(compacted), 1)
        self.assertTrue(compacted[0]["auto"])
        self.assertGreaterEqual(compacted[0]["pruned"], 1)
        self.assertLess(compacted[0]["after"], compacted[0]["before"])
        # The newly sent user message must still reach the model intact
        last_msgs = api.requests[-1]["body"]["messages"]
        self.assertEqual(last_msgs[-1]["role"], "user")
        self.assertIn("q q q", last_msgs[-1]["content"])
        # Audit log recorded auto=True
        with open(os.path.join(home, "audit.log")) as f:
            recs = [json.loads(ln) for ln in f if ln.strip()]
        c_recs = [r for r in recs if r["event"] == "compact"]
        self.assertTrue(any(r.get("auto") is True for r in c_recs), c_recs)

    def test_auto_compacts_by_summarizing_when_no_bulk_to_prune(self):
        long_reply = "explanation " * 600                   # ~1800 tokens
        turns = [
            reply(long_reply),
            reply("short summary of turn 1"),               # summary call triggered by auto-compact
            reply("final answer"),                          # answer to turn 2
        ]
        with FakeAPI(turns) as api:
            home, epath = make_home(self.tmp, api.url, context_limit=4000)
            with open(os.path.join(home, "config.json"), "w") as f:
                json.dump({"auto_compact": 50}, f)          # threshold = 2000 tokens
            bless_path(home, epath)
            wd = self.path("wd")
            os.makedirs(wd)
            g = Proc(home, wd, ["-e", "test"])
            g.until("hello")
            g.send({"type": "user", "text": "first question"})
            g.until("done")
            g.send({"type": "user", "text": "second question " + ("detail " * 100)})
            done = g.until("done", "error")
            events = list(g.events)
            g.close()

        self.assertEqual(done["type"], "done")
        compacted = [e for e in events if e["type"] == "compacted"]
        self.assertEqual(len(compacted), 1)
        self.assertTrue(compacted[0]["auto"])
        self.assertEqual(compacted[0]["summary"], "short summary of turn 1")
        # Summary was prepended and second question preserved
        final_user = api.requests[-1]["body"]["messages"][-1]["content"]
        self.assertIn("short summary of turn 1", final_user)
        self.assertIn("second question", final_user)

    def test_session_command_changes_and_disables_auto_compact(self):
        with FakeAPI([reply("ok")]) as api:
            home, epath = make_home(self.tmp, api.url, context_limit=10000)
            bless_path(home, epath)
            wd = self.path("wd")
            os.makedirs(wd)
            g = Proc(home, wd, ["-e", "test"])
            g.until("hello")
            g.send({"type": "compact", "auto": "show"})
            c1 = g.until("compacted")
            self.assertTrue(c1["setting_only"])
            self.assertEqual(c1["auto_compact"], 80)

            g.send({"type": "compact", "auto": 65})
            c2 = g.until("compacted")
            self.assertEqual((c2["auto_compact"], c2["auto_compact_from"]), (65, "wrapper"))

            g.send({"type": "compact", "auto": False})
            c3 = g.until("compacted")
            self.assertIsNone(c3["auto_compact"])
            g.close()


class TestTuiAutoCompactCommand(unittest.TestCase):
    def test_tui_compact_auto_commands_and_display(self):
        m = C.Model()
        m.handle({"type": "hello", "endpoint": {}})
        m.outbox.clear()

        m.submit("/compact auto")
        m.submit("/compact auto 70%")
        m.submit("/compact auto off")
        self.assertEqual(m.outbox, [
            {"type": "compact", "auto": "show"},
            {"type": "compact", "auto": 70},
            {"type": "compact", "auto": False},
        ])

        m.submit("/compact auto 5")
        self.assertIn("usage: /compact", text_of(m.blocks[-1]))

        m.handle({"type": "compacted", "setting_only": True, "auto_compact": 70,
                  "auto_compact_from": "session", "context": {"used": 500, "limit": 10000}})
        self.assertIn("auto-compact: 70% of 10000 tokens (session)", text_of(m.blocks[-1]))

        m.handle({"type": "compacted", "auto": True, "pruned": 2, "before": 8200, "after": 3100,
                  "summary": None, "context": {"used": 3100, "limit": 10000}})
        self.assertIn("auto-compacted (pruned 2): 8200 → 3100 tokens", text_of(m.blocks[-1]))
        self.assertEqual(m.context, (3100, 10000))


if __name__ == "__main__":
    unittest.main()
