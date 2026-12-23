"""hoplon_state: the model reads this session's settings, to answer the user's questions about their setup, without
asking and without any key in it. Run: python3 -m unittest discover -s tests"""

import json
import os
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_hoplon as T  # noqa: E402
from fakeapi import FakeAPI, call, reply  # noqa: E402

KEY = "sk-test-0123456789abcdefghijklmnop"


class TestHoplonState(T.Tmp):
    def run_once(self, args=(), env=None):
        with FakeAPI([call("hoplon_state", reason="the user asked which model this is"), reply("ok")]) as api:
            home, path = T.make_home(self.tmp, api.url, key_env="HOPLON_TEST_KEY")
            T.bless_path(home, path)
            wd = self.path("wd")
            os.makedirs(wd, exist_ok=True)
            g = T.Proc(home, wd, ["-e", "test"] + list(args), env=dict(env or {}, HOPLON_TEST_KEY=KEY))
            hello = g.until("hello")
            g.send({"type": "edits", "mode": "approved-files"})
            g.until("edits")
            g.send({"type": "user", "text": "which model are you, and is coding mode on?"})
            prop = g.until("proposal")
            g.until("done")
            g.close()
            offered = [t["function"]["name"] for t in api.requests[0]["body"]["tools"]]
            result = [m["content"] for m in api.requests[-1]["body"]["messages"] if m["role"] == "tool"][0]
        return hello, prop, offered, result, home

    def test_it_runs_without_asking_and_says_what_the_session_is_set_to(self):
        hello, prop, offered, result, home = self.run_once()
        self.assertIn("hoplon_state", offered)
        self.assertIn("hoplon_state", hello["tools"])
        self.assertEqual((prop["kind"], prop.get("auto")), ("state", True))
        state = json.loads(result)
        self.assertEqual(state["endpoint"]["model"], "fake-model")
        self.assertEqual(state["context"]["limit"], 100000)
        self.assertEqual(state["edits"], {"mode": "approved-files", "files": []})
        self.assertEqual(state["read_only"], {"file": ".hoplon/read-only", "rules": []})
        self.assertFalse(state["coding"]["on"])
        self.assertIsNone(state["work_session"])
        self.assertEqual(state["work_waiting_to_merge"], [])
        self.assertEqual(state["hoplon"], hello["version"])
        self.assertNotIn(KEY, result)
        self.assertNotIn("key_env", result)
        with open(os.path.join(home, "audit.log")) as f:
            events = [json.loads(x) for x in f]
        self.assertIn({"decision": "accept", "by": "state_read"},
                      [{k: e.get(k) for k in ("decision", "by")} for e in events if e["event"] == "decision"])
        self.assertIn("state_read", [e["event"] for e in events])

    def test_it_takes_nothing_but_a_reason(self):
        eng = type("E", (), {})()
        with self.assertRaisesRegex(ValueError, "takes only reason"):
            T.G.Gate.build_state(eng, "p1", "c1", {"reason": "r", "what": "keys"}, "r", "hoplon_state")


if __name__ == "__main__":
    unittest.main()
