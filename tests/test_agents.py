"""Sub-agents (delegate): a task handed to another model, which only reads, searches and runs offline, and reports.

Each test drives hoplon --json against scripted endpoints: the main conversation's requests and the sub-agent's go to
the same server unless the test says otherwise, in the order the script lists them.

Run: python3 -m unittest tests.test_agents
"""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from fakeapi import FakeAPI, call, calls, reply, slow  # noqa: E402
from test_hoplon import G, Proc, Tmp, bless_path, make_home  # noqa: E402


def tools_of(request):
    return sorted(t["function"]["name"] for t in request["body"].get("tools") or [])


class AgentCase(Tmp):
    def start(self, api, *args, profile=None, **endpoint):
        home, path = make_home(self.tmp, api.url, **endpoint)
        bless_path(home, path)
        self.home, self.wd = home, self.path("wd")
        os.makedirs(self.wd, exist_ok=True)
        with open(os.path.join(self.wd, "a.txt"), "w") as f:
            f.write("the answer is 42\n")
        with open(os.path.join(self.wd, ".env"), "w") as f:
            f.write("TOKEN=abcdefghijklmnop1234\n")
        args = list(args)
        if profile is not None:
            os.makedirs(os.path.join(home, "profiles"), exist_ok=True)
            ppath = os.path.join(home, "profiles", "p.json")
            with open(ppath, "w") as f:
                json.dump({"name": "p", "endpoint": "test", **profile}, f)
            bless_path(home, ppath)
            args += ["-p", "p"]
        else:
            args += ["-e", "test"]
        return Proc(home, self.wd, args)

    def other_endpoint(self, api, name="other", **extra):
        path = os.path.join(self.home, "endpoints", f"{name}.json")
        with open(path, "w") as f:
            json.dump({"name": name, "base_url": api.url, "model": "other-model", "context_limit": 100000, **extra}, f)
        bless_path(self.home, path)

    def audit(self):
        with open(os.path.join(self.home, "audit.log")) as f:
            return [json.loads(x) for x in f]

    def tool_results(self, request):
        return [m["content"] for m in request["body"]["messages"] if m["role"] == "tool"]


class TestDelegate(AgentCase):

    def test_a_sub_agent_reads_and_reports_on_the_same_server_without_asking(self):
        turns = [call("delegate", task="What does a.txt say?", reason="research"),
                 call("read_file", path="a.txt", reason="look"),        # the sub-agent's
                 reply("a.txt says the answer is 42."),                  # its report
                 reply("It says 42.")]
        with FakeAPI(turns) as api:
            g = self.start(api, "--coding")
            g.until("hello")
            g.send({"type": "user", "text": "what does a.txt say? ask a sub-agent"})
            p = g.until("proposal")
            self.assertEqual((p["kind"], p.get("auto"), p["endpoint"], p["same_server"]), ("agent", True, "test", True))
            self.assertNotIn("digest", p)                                 # nothing to answer
            child = g.until("proposal")
            self.assertEqual((child["kind"], child.get("agent"), child.get("auto")), ("read", p["id"], True))
            done = g.until("done")
            self.assertEqual(done["reason"], "reply")
            g.close()
            agent = [e for e in g.events if e["type"] == "agent"]
            self.assertEqual([e["state"] for e in agent][-1], "done")
            self.assertEqual(agent[-1]["step"], 2)
            sub = api.requests[1]["body"]
            self.assertTrue(sub["messages"][0]["content"].startswith("You are a sub-agent of hoplon"))
            self.assertEqual(sub["messages"][1], {"role": "user", "content": "What does a.txt say?"})
            self.assertEqual(tools_of(api.requests[1]), ["list_dir", "read_file", "search_files"])
            self.assertIn("the answer is 42", self.tool_results(api.requests[2])[0])      # it read the file
            report = self.tool_results(api.requests[3])[0]
            self.assertTrue(report.startswith(f"[report from sub-agent {p['id']}: fake-model on endpoint test, 2 steps"))
            self.assertIn("a.txt says the answer is 42.", report)
            self.assertIn("check what matters before you rely on it", report)
            self.assertIn("delegate", tools_of(api.requests[0]))
        log = self.audit()
        events = [(r["event"], r.get("id"), r.get("decision"), r.get("by"), r.get("agent")) for r in log]
        self.assertIn(("decision", p["id"], "accept", "agent_same_server", None), events)
        self.assertIn("agent_start", [e[0] for e in events])
        end = next(r for r in log if r["event"] == "agent_end")
        self.assertEqual((end["id"], end["ended"], end["steps"]), (p["id"], "done", 2))
        read = next(r for r in log if r["event"] == "proposal" and r.get("kind") == "read")
        self.assertEqual(read["agent"], p["id"])
        self.assertIn(p["id"], [r.get("agent") for r in log if r["event"] == "request"])

    def test_it_can_only_read_and_what_would_ask_is_refused(self):
        turns = [call("delegate", task="look around", reason="r"),
                 call("write_file", path="b.txt", content="x", reason="w"),
                 call("read_file", path=".env", reason="hidden"),
                 call("delegate", task="deeper", reason="r"),
                 reply("I could not write or read .env."),
                 reply("ok")]
        with FakeAPI(turns) as api:
            g = self.start(api, "--coding")
            g.send({"type": "user", "text": "go"})
            g.until("done")
            g.close()
            results = self.tool_results(api.requests[4])
            self.assertIn("write_file is not available now", results[0])
            self.assertEqual(results[1], G.AGENT_REFUSED)
            self.assertIn("delegate is not available now", results[2])
            self.assertFalse(os.path.exists(os.path.join(self.wd, "b.txt")))
            self.assertNotIn("abcdefghijklmnop1234", json.dumps(api.requests[4]["body"]))
        asked = [e for e in g.events if e["type"] == "proposal" and "digest" in e]
        self.assertEqual(asked, [])                      # nothing was put to the wrapper

    def test_at_its_step_limit_it_is_asked_for_its_report(self):
        turns = ([call("delegate", task="list a lot", reason="r")]
                 + [call("list_dir", path=".", reason="again")] * (G.AGENT_STEPS - 1)
                 + [reply("partial findings"), reply("ok")])
        with FakeAPI(turns) as api:
            g = self.start(api, "--coding")
            g.send({"type": "user", "text": "go"})
            g.until("done")
            g.close()
            last = api.requests[G.AGENT_STEPS]["body"]
            self.assertNotIn("tools", last)
            self.assertEqual(last["messages"][-1]["content"], G.AGENT_LATE)
            report = self.tool_results(api.requests[G.AGENT_STEPS + 1])[0]
            self.assertIn(f"{G.AGENT_STEPS} steps", report)
            self.assertIn("stopped at its limit", report)
            self.assertIn("partial findings", report)

    def test_the_report_is_masked_and_cut(self):
        long = "DB_PASSWORD=hunter2hunter2\n" + "x" * (G.AGENT_REPORT_CAP + 500)
        with FakeAPI([call("delegate", task="t", reason="r"), reply(long), reply("ok")]) as api:
            g = self.start(api, "--coding")
            g.send({"type": "user", "text": "go"})
            g.until("done")
            g.close()
            report = self.tool_results(api.requests[2])[0]
            self.assertNotIn("hunter2hunter2", report)
            self.assertIn(f"[... cut at {G.AGENT_REPORT_CAP} characters]", report)
            self.assertLess(len(report), G.AGENT_REPORT_CAP + 1000)

    def test_a_turn_starts_at_most_so_many(self):
        n = G.AGENTS_PER_TURN
        turns = ([calls(*[("delegate", {"task": f"t{i}", "reason": "r"}) for i in range(n + 1)])]
                 + [reply(f"report {i}") for i in range(n)] + [reply("ok")])
        with FakeAPI(turns) as api:
            g = self.start(api, "--coding")
            g.send({"type": "user", "text": "go"})
            g.until("done")
            g.close()
            results = self.tool_results(api.requests[n + 1])
            self.assertEqual(len(results), n + 1)
            self.assertTrue(all(r.startswith("[report from sub-agent") for r in results[:n]))
            self.assertIn("delegate is not available now", results[n])

    def test_a_stop_stops_the_sub_agent_and_the_turn(self):
        turns = [call("delegate", task="t", reason="r"), slow(reply("a long report"), 5), reply("never sent")]
        with FakeAPI(turns) as api:
            g = self.start(api, "--coding")
            g.send({"type": "user", "text": "go"})
            g.until("agent")
            g.send({"type": "stop"})
            done = g.until("done")
            g.close()
            self.assertEqual(done["reason"], "stopped")
            self.assertEqual([e["state"] for e in g.events if e["type"] == "agent"][-1], "stopped")
            self.assertEqual(len(api.requests), 2)       # the main conversation wasn't sent on
        self.assertEqual(next(r for r in self.audit() if r["event"] == "agent_end")["ended"], "stopped")

    def test_not_offered_outside_coding_mode(self):
        with FakeAPI([reply("hi")]) as api:
            g = self.start(api)
            g.send({"type": "user", "text": "hi"})
            g.until("done")
            g.close()
            self.assertNotIn("delegate", tools_of(api.requests[0]))


class TestChoosingTheModel(AgentCase):

    def test_an_alias_on_the_same_server_needs_no_consent(self):
        turns = [call("delegate", task="t", model="high", reason="hard"), reply("done by big"), reply("ok")]
        with FakeAPI(turns) as api:
            g = self.start(api, "--coding", aliases={"high": "big-model", "low": "small-model"})
            g.send({"type": "user", "text": "go"})
            p = g.until("proposal")
            g.until("done")
            g.close()
            self.assertEqual((p.get("auto"), p["model"]), (True, "high (big-model)"))
            self.assertEqual(api.requests[1]["body"]["model"], "big-model")
            self.assertEqual(api.requests[2]["body"]["model"], "fake-model")      # the session's own, after
            about = next(t for t in api.requests[0]["body"]["tools"] if t["function"]["name"] == "delegate")
            self.assertIn("high (big-model), low (small-model)", about["function"]["description"])

    def test_a_model_the_server_doesnt_list_is_refused(self):
        turns = [call("delegate", task="t", model="nope", reason="r"), reply("ok")]
        with FakeAPI(turns) as api:
            g = self.start(api, "--coding")
            g.send({"type": "user", "text": "go"})
            g.until("done")
            g.close()
            self.assertIn("the server lists no model 'nope'", self.tool_results(api.requests[-1])[0])

    def test_another_endpoint_asks_first(self):
        with FakeAPI([call("delegate", task="t", endpoint="other", reason="r"), reply("ok")]) as api, \
                FakeAPI([reply("from the other server")]) as api2:
            g = self.start(api, "--coding")
            self.other_endpoint(api2)
            g.send({"type": "user", "text": "go"})
            p = g.until("proposal")
            self.assertEqual((p["kind"], p.get("auto"), p["endpoint"], p["base_url"], p["same_server"]),
                             ("agent", None, "other", api2.url, False))
            about = next(t for t in api.requests[0]["body"]["tools"] if t["function"]["name"] == "delegate")
            self.assertIn("other (other-model; asks the user first)", about["function"]["description"])
            self.assertEqual(len(api2.requests), 0)                      # nothing went there before you agreed
            g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": "accept"})
            g.until("done")
            g.close()
            self.assertEqual(api2.requests[0]["body"]["model"], "other-model")
            self.assertIn("from the other server", self.tool_results(api.requests[1])[0])

    def test_declined_it_never_starts(self):
        with FakeAPI([call("delegate", task="t", endpoint="other", reason="r"), reply("ok")]) as api, \
                FakeAPI([reply("never")]) as api2:
            g = self.start(api, "--coding")
            self.other_endpoint(api2)
            g.send({"type": "user", "text": "go"})
            p = g.until("proposal")
            g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": "decline"})
            g.until("done")
            g.close()
            self.assertEqual(api2.requests, [])
            self.assertEqual(self.tool_results(api.requests[1])[0], "declined by the user")

    def test_the_profile_can_allow_another_endpoint(self):
        with FakeAPI([call("delegate", task="t", endpoint="other", reason="r"), reply("ok")]) as api, \
                FakeAPI([reply("allowed")]) as api2:
            g = self.start(api, "--coding", profile={"agents": {"endpoints": ["other"]}})
            self.other_endpoint(api2)
            g.send({"type": "user", "text": "go"})
            p = g.until("proposal")
            g.until("done")
            g.close()
            self.assertTrue(p.get("auto"))
            self.assertIn("allowed", self.tool_results(api.requests[1])[0])
        self.assertIn(("decision", "agent_endpoint"),
                      [(r["event"], r.get("by")) for r in self.audit() if r.get("id") == p["id"]])

    def test_the_profile_can_make_every_one_ask(self):
        with FakeAPI([call("delegate", task="t", reason="r"), reply("ok")]) as api:
            g = self.start(api, "--coding", profile={"agents": {"ask": True}})
            g.send({"type": "user", "text": "go"})
            p = g.until("proposal")
            self.assertIn("digest", p)
            g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": "decline"})
            g.until("done")
            g.close()

    def test_an_endpoint_not_blessed_cant_be_named(self):
        with FakeAPI([call("delegate", task="t", endpoint="ghost", reason="r"), reply("ok")]) as api:
            g = self.start(api, "--coding")
            g.send({"type": "user", "text": "go"})
            g.until("done")
            g.close()
            self.assertIn("'ghost' is not one of the endpoints in the list", self.tool_results(api.requests[1])[0])


class TestProfileField(unittest.TestCase):
    def test_agents_is_checked(self):
        ok = G.Profile({"name": "p", "agents": {"ask": True, "endpoints": ["big", "big"]}}, "p.json")
        self.assertEqual(ok.agents, {"ask": True, "endpoints": ["big"]})
        self.assertEqual(G.Profile({"name": "p"}, "p.json").agents, {"ask": False, "endpoints": []})
        for bad in ({"ask": "yes"}, {"endpoints": "big"}, {"endpoints": ["a b"]}, {"other": 1}, []):
            with self.subTest(bad=bad), self.assertRaises(G.HoplonError):
                G.Profile({"name": "p", "agents": bad}, "p.json")
        text, _ = G.Profile({"name": "p", "agents": {"endpoints": ["big"]}}, "p.json").summary()
        self.assertIn("a sub-agent may use endpoint big without asking", text)


if __name__ == "__main__":
    unittest.main()
