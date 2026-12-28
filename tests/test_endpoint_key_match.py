"""An endpoint key is looked for, and masked, by its value from KEY_MATCH_MIN characters; a shorter one is warned about
instead, once for each endpoint. Run: python3 -m unittest discover -s tests"""

import json
import os
import subprocess
import sys
import types
import unittest
import unittest.mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_work as W  # noqa: E402  (the module, so its tests are not run again here)
from fakeapi import FakeAPI, call, reply  # noqa: E402
from test_agents import AgentCase  # noqa: E402
from test_hoplon import G, Tmp, bless_path, make_home  # noqa: E402

SHORT = "qzj7xkv"       # 7 characters: made up, nothing about it looks secret
LONG = "qzj7xkvw"       # 8 characters
NAMED = f'api_key = "{SHORT}"\n'        # a short key beside a secret's name: the patterns find it


def warning(name):
    return (f"[!] endpoint '{name}' has a short key: hoplon does not look for or mask that key by its value, so use a "
            "longer key if you need that")


class TestMatching(Tmp):
    """Each place that looks for a key by its value: not a 7-character one, an 8-character one."""

    def gate(self, key, text=""):
        """Enough of an Engine for the Gate's methods, over one file holding text."""
        said, logged, marked = [], [], []
        e = types.SimpleNamespace(
            secrets=lambda: [None, key],
            cfg=types.SimpleNamespace(not_secret=dict, set_not_secret=lambda *a: marked.append(a)),
            wd=types.SimpleNamespace(root=self.tmp, read=lambda path: text),
            ui=types.SimpleNamespace(notice=said.append),
            audit=types.SimpleNamespace(log=lambda event, **f: logged.append(event)))
        e.secret_text = lambda *a, **k: G.Gate.secret_text(e, *a, **k)
        e.said, e.marked = said, marked
        return e

    def test_the_helper(self):
        self.assertEqual(G.KEY_MATCH_MIN, 8)
        self.assertEqual(G.match_values([None, "", SHORT, LONG, LONG]), [LONG])
        self.assertFalse(G.holds_value(f"see {SHORT}", [None, SHORT]))
        self.assertTrue(G.holds_value(f"see {LONG}", [None, LONG]))

    def test_redact(self):
        self.assertEqual(G.redact(f"see {SHORT}", [SHORT]), (f"see {SHORT}", {}))
        self.assertEqual(G.redact(f"see {LONG}", [LONG]), ("see [REDACTED endpoint key]", {"endpoint key": 1}))
        self.assertEqual(G.redact(NAMED, [SHORT]), ('api_key = "[REDACTED]"\n', {"secret assignment": 1}))

    def test_secret_text(self):
        self.assertFalse(G.Gate.secret_text(self.gate(SHORT), f"see {SHORT}\n"))
        self.assertTrue(G.Gate.secret_text(self.gate(LONG), f"see {LONG}\n"))
        self.assertTrue(G.Gate.secret_text(self.gate(SHORT), NAMED))

    def test_memory(self):
        self.assertFalse(G.memory_has_secret(f"see {SHORT}", [SHORT]))
        self.assertTrue(G.memory_has_secret(f"see {LONG}", [LONG]))
        self.assertTrue(G.memory_has_secret(NAMED, [SHORT]))

    def test_the_whole_view(self):
        def view(key, text):
            return G.Gate.view(self.gate(key, text), "f.txt", whole=True)
        self.assertEqual(view(SHORT, f"see {SHORT}\n")[::2], (f"see {SHORT}\n", False, G.text_digest(f"see {SHORT}\n")))
        shown, _, secret, counts, _ = view(LONG, f"see {LONG}\n")
        self.assertEqual((shown, secret, counts), ("see [REDACTED endpoint key]\n", True, {"endpoint key": 1}))
        self.assertTrue(view(SHORT, NAMED)[2])

    def test_marking_a_file_as_no_secrets(self):
        for key, ok in ((SHORT, True), (LONG, False)):
            text = f'password = "not-a-real-one-{key}"\n'          # looks secret, and holds the key
            e = self.gate(key, text)
            G.Gate.remember_not_secret(e, "f.txt", text, G.text_digest(text))
            self.assertEqual(len(e.marked), int(ok), e.said)
            e = self.gate(key, text)
            if ok:
                G.Gate.mark_not_secret(e, "f.txt", G.text_digest(text), "test")
            else:
                self.assertIn("it holds the endpoint's key", " ".join(self.gate_said(key, text)))
                with self.assertRaisesRegex(G.HoplonError, "it holds the endpoint's key"):
                    G.Gate.mark_not_secret(e, "f.txt", G.text_digest(text), "test")
            self.assertEqual(len(e.marked), int(ok))

    def gate_said(self, key, text):
        e = self.gate(key, text)
        G.Gate.remember_not_secret(e, "f.txt", text, G.text_digest(text))
        return e.said

    def test_the_sandbox_and_the_report(self):
        files = {"short.txt": f"see {SHORT}\n", "long.txt": f"see {LONG}\n", "named.txt": NAMED}
        for rel, text in files.items():
            with open(self.path(rel), "w") as f:
                f.write(text)
        box = G.Sandbox({"engine": "auto", "image": "", "network": False}, self.tmp, print)
        for key, hidden in ((SHORT, False), (LONG, True)):
            self.assertEqual(box.secret_file(self.path("short.txt" if key == SHORT else "long.txt"), [None, key]),
                             hidden, key)
        self.assertEqual({r["path"]: r["why"] for r in G.secret_report(self.tmp, [SHORT], dict)},
                         {"named.txt": "content"})
        self.assertEqual({r["path"]: r["why"] for r in G.secret_report(self.tmp, [LONG], dict)},
                         {"named.txt": "content", "long.txt": "endpoint_key"})

    def test_the_report_on_a_file_that_looks_secret_and_holds_a_key(self):
        with open(self.path("f.txt"), "w") as f:
            f.write(f'password = "not-a-real-one-{SHORT}"\n')
        self.assertEqual([r["why"] for r in G.secret_report(self.tmp, [SHORT], dict)], ["content"])

    def test_the_copy_back(self):
        files = {"short.txt": f"see {SHORT}\n", "long.txt": f"see {LONG}\n", "named.txt": NAMED}
        s = G.Scratch.__new__(G.Scratch)
        s.keys = set()
        s.changes = lambda head: [("A", rel, "w") for rel in files]
        s.target = lambda rel: self.path(rel)
        s.changed_since = lambda dest, rel: None
        s.blob = lambda head, rel: files[rel].encode()
        plan = {rel: what for _, rel, what in s.plan("head", keys=[None, SHORT, LONG])}
        self.assertEqual(plan, {"short.txt": "copy", "long.txt": "the new version holds an endpoint key: not copied",
                                "named.txt": "the new version looks secret: not copied"})


class Warned(AgentCase):
    def notices(self, g):
        return [e["message"] for e in g.events if e["type"] == "notice" and "short key" in e["message"]]

    def nothing_says(self, g, *keys):
        """No event and no audit record holds a key; the warning has no number in it, so no length."""
        said = json.dumps(g.events) + json.dumps(self.audit())
        for key in keys:
            self.assertNotIn(key, said)
        self.assertFalse(any(c.isdigit() for m in self.notices(g) for c in m))
        self.assertNotIn("short key", json.dumps(self.audit()))

    def two_turns(self, key):
        with FakeAPI([reply("one"), reply("two")]) as api:
            env = {"env": {"MAIN_KEY": key}, "key_env": "MAIN_KEY"} if key else {}
            g = self.start(api, **env)
            for text in ("a", "b"):
                g.send({"type": "user", "text": text})
                g.until("done")
            g.close()
        return g

    def test_once_for_a_short_key(self):
        g = self.two_turns(SHORT)
        self.assertEqual(self.notices(g), [warning("test")])
        self.nothing_says(g, SHORT)

    def test_none_for_a_long_key(self):
        self.assertEqual(self.notices(self.two_turns(LONG)), [])

    def test_none_without_a_key(self):
        self.assertEqual(self.notices(self.two_turns(None)), [])

    def test_once_for_each_sub_agent_endpoint(self):
        turns = [call("delegate", task="t", endpoint="other", reason="r"),
                 call("delegate", task="u", endpoint="other", reason="r"), reply("ok")]
        with FakeAPI(turns) as api, FakeAPI([reply("r1"), reply("r2")]) as api2:
            g = self.start(api, "--coding", profile={"agents": {"endpoints": ["other"]}}, env={"OTHER_KEY": SHORT})
            self.other_endpoint(api2, key_env="OTHER_KEY")
            g.send({"type": "user", "text": "go"})
            g.until("done")
            g.close()
            self.assertEqual(len(api2.requests), 2)
        self.assertEqual(self.notices(g), [warning("other")])
        self.nothing_says(g, SHORT)

    def test_a_one_shot_reply_is_left_alone(self):
        with FakeAPI([reply("the reply")]) as api:
            home, path = make_home(self.tmp, api.url, key_env="MAIN_KEY")
            bless_path(home, path)
            env = dict(os.environ, XDG_CONFIG_HOME=os.path.dirname(home), MAIN_KEY=SHORT)
            r = subprocess.run([sys.executable, G.__file__, "-e", "test", "hi"], env=env, cwd=self.tmp, text=True,
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout), (0, "the reply\n"), r.stderr)
        self.assertEqual(r.stderr.count(warning("test")), 1, r.stderr)
        self.assertNotIn(SHORT, r.stderr)


class TestPlannerWarning(W.FakePodman):
    repo, start, audit, approve = W.WorkTest.repo, W.WorkTest.start, W.WorkTest.audit, W.WorkTest.approve

    def setUp(self):
        super().setUp()
        self.env.update(XDG_STATE_HOME=self.path("state"), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                        PLANNER_KEY=SHORT)

    def test_once_for_a_planner_s_endpoint(self):
        plans = [call("propose_work_plan", goal="g", items=["one"]),
                 call("finish_item", n=1, summary="b is there"), reply("done")]
        works = [call("write_file", path="b.txt", content="x\n", reason="r"),
                 call("read_file", path="b.txt", reason="polish")]
        self.repo()
        write = W.write_json

        def keyed(path, data):
            return write(path, {**data, "key_env": "PLANNER_KEY"} if data["name"] == "big" else data)
        with FakeAPI(works) as api, FakeAPI(plans) as big:
            with unittest.mock.patch.object(W, "write_json", keyed):
                g = self.start(api, {"steps_per_item": 2, "planner": {"endpoint": "big"}}, planner_api=big)
            g.send({"type": "work", "task": "t"})
            g.until("work")
            self.approve(g)
            ended = g.until("work")
            while ended["state"] != "ended":
                ended = g.until("work")
            g.close()
            self.assertEqual(len(big.requests), 3)
        self.assertEqual([e["message"] for e in g.events if e["type"] == "notice" and "short key" in e["message"]],
                         [warning("big")])
        self.assertNotIn(SHORT, json.dumps(g.events) + json.dumps(self.audit()))


if __name__ == "__main__":
    unittest.main()
