"""The limits of sub-agents, which a profile's "agents" object can lower and never raise: write, write_minutes,
write_tokens, per_turn and per_session. Each key's bounds, each limit actually stopping a run, the plan card and the
tool descriptions showing the numbers that apply, and a refusal for a limit that names it and never asks.

Run: python3 -m unittest tests.test_agent_caps
"""

import json
import os
import shutil
import sys
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from fakeapi import FakeAPI, call, calls, reply  # noqa: E402
from test_hoplon import G, bless_path, make_home  # noqa: E402
import test_work  # noqa: E402
from test_agents import (AgentCase, FILES, TestWriterLeavesTheParentAlone, WriterCase, git,  # noqa: E402
                         tools_of)


def profile(**agents):
    return G.Profile({"name": "p", "agents": agents}, "p.json")


class TestBounds(unittest.TestCase):
    KEYS = {"write_minutes": (1, 30), "write_tokens": (1000, 200000), "per_turn": (0, 4), "per_session": (1, 100)}

    def test_each_key_takes_its_range_and_nothing_outside_it(self):
        for key, (low, high) in self.KEYS.items():
            for ok in (low, high):
                with self.subTest(key=key, ok=ok):
                    self.assertEqual(profile(**{key: ok}).agents[key], ok)
            for bad in (low - 1, high + 1, "5", 2.5, True, None, [], {}):
                with self.subTest(key=key, bad=bad), self.assertRaises(G.HoplonError) as cm:
                    profile(**{key: bad})
                self.assertIn("p.json", str(cm.exception))      # names the profile
                self.assertIn(f"'{key}'", str(cm.exception))
                self.assertIn("only lower", str(cm.exception))

    def test_write_is_true_or_false_only(self):
        self.assertIs(profile(write=False).agents["write"], False)
        self.assertIs(profile(write=True).agents["write"], True)
        for bad in (0, 1, "no", None, []):
            with self.subTest(bad=bad), self.assertRaises(G.HoplonError) as cm:
                profile(write=bad)
            self.assertIn("p.json", str(cm.exception))
            self.assertIn("'write'", str(cm.exception))

    def test_a_ceiling_is_todays_number_and_a_limit_never_rises_above_it(self):
        self.assertEqual((G.WRITER_SECONDS, G.WRITER_TOKENS, G.AGENTS_PER_TURN), (1800, 200000, 4))
        self.assertEqual(G.agent_limits({"write_minutes": 30, "write_tokens": 200000, "per_turn": 4}),
                         G.agent_limits(G.AGENTS_DEFAULT))
        with mock.patch.object(G, "WRITER_SECONDS", 60), mock.patch.object(G, "WRITER_TOKENS", 5000), \
                mock.patch.object(G, "AGENTS_PER_TURN", 2):      # a hand-built object can't get past a ceiling either
            lim = G.agent_limits({"write_minutes": 30, "write_tokens": 200000, "per_turn": 4})
            self.assertEqual((lim["write_seconds"], lim["write_tokens"], lim["per_turn"]), (60, 5000, 2))

    def test_defaults_are_unchanged_when_the_keys_are_absent(self):
        for agents in ({}, {"ask": True}):
            lim = G.agent_limits(profile(**agents).agents)
            self.assertEqual(lim, {"write": True, "per_session": None, "per_turn": 4, "write_seconds": 1800,
                                   "write_tokens": 200000})
        self.assertEqual(G.agent_limits(G.Profile({"name": "p"}, "p.json").agents), G.agent_limits(G.AGENTS_DEFAULT))

    def test_the_summary_shows_only_the_limits_that_differ(self):
        text, _ = profile().summary()
        self.assertNotIn("agents:", text)
        text, _ = profile(write_minutes=10, write_tokens=50000, per_turn=2, per_session=6).summary()
        for part in ("a writing sub-agent stops after 10 min (at most 30)",
                     "a writing sub-agent stops at 50,000 tokens (at most 200,000)",
                     "a turn starts at most 2 read-only sub-agents (at most 4)",
                     "a session starts at most 6 sub-agents of either kind"):
            self.assertIn(part, text)
        text, _ = profile(write=False).summary()
        self.assertIn("delegate_write is off", text)


class TestChangingTheLimitsMeansBlessingAgain(AgentCase):
    def test_a_profile_with_a_changed_limit_is_not_blessed_until_blessed_again(self):
        home, ep = make_home(self.tmp, "http://127.0.0.1:1/v1")
        bless_path(home, ep)
        path = os.path.join(home, "profiles", "p.json")
        os.makedirs(os.path.dirname(path))

        def write(**agents):
            with open(path, "w") as f:
                json.dump({"name": "p", "endpoint": "test", "agents": agents}, f)

        def status():
            return next(r["status"] for r in G.list_named(G.Config(home), "profile") if r["name"] == "p")
        write(per_session=3)
        bless_path(home, path)
        self.assertEqual(status(), "blessed")
        for change in ({"per_session": 50}, {"per_session": 3, "write": False}, {"per_session": 3, "write_minutes": 5},
                       {"per_session": 3, "write_tokens": 5000}, {"per_session": 3, "per_turn": 1}):
            with self.subTest(change=change):
                write(**change)
                self.assertNotEqual(status(), "blessed")
                write(per_session=3)
                self.assertEqual(status(), "blessed")


class TestCapsOnReaders(AgentCase):
    def run_it(self, turns, agents, session_turns=1):
        with FakeAPI(turns) as api:
            g = self.start(api, "--coding", profile={"agents": agents})
            g.until("hello")
            for _ in range(session_turns):
                g.send({"type": "user", "text": "go"})
                g.until("done")
            g.close()
        return api, g

    def test_per_turn_lowers_how_many_a_turn_starts_and_the_refusal_names_it(self):
        turns = [calls(("delegate", {"task": "t1", "reason": "r"}), ("delegate", {"task": "t2", "reason": "r"})),
                 reply("report 1"), reply("ok")]
        api, g = self.run_it(turns, {"per_turn": 1})
        told = self.tool_results(api.requests[-1])
        self.assertTrue(told[0].startswith("[report from sub-agent"))
        self.assertIn("delegate is not available now: the profile's per_turn limit is reached "
                      "(1 sub-agents started this turn, at most 1 a turn)", told[1])
        self.assertEqual([e for e in g.events if e["type"] == "proposal" and not e.get("auto")], [])      # nobody was asked
        log = self.audit()
        refusal = [r for r in log if r["event"] == "decision" and r.get("by") == "agent_refused"]
        self.assertEqual([(r["tool"], r["cap"], r["limit"], r["decision"]) for r in refusal],
                         [("delegate", "per_turn", 1, "decline")])
        self.assertEqual(len([r for r in log if r["event"] == "agent_start"]), 1)

    def test_per_turn_zero_offers_no_delegate_and_a_call_is_refused(self):
        turns = [call("delegate", task="t", reason="r"), reply("ok")]
        api, g = self.run_it(turns, {"per_turn": 0})
        self.assertNotIn("delegate", tools_of(api.requests[0]))
        self.assertIn("per_turn limit is reached (0 sub-agents started this turn, at most 0 a turn)",
                      self.tool_results(api.requests[1])[0])
        self.assertEqual([r for r in self.audit() if r["event"] == "agent_start"], [])

    def test_a_new_turn_has_its_per_turn_back(self):
        turns = [call("delegate", task="t1", reason="r"), reply("r1"), reply("ok"),
                 call("delegate", task="t2", reason="r"), reply("r2"), reply("ok")]
        api, g = self.run_it(turns, {"per_turn": 1}, session_turns=2)
        self.assertEqual(len([r for r in self.audit() if r["event"] == "agent_start"]), 2)

    def test_per_session_counts_every_start_across_turns_and_refuses_the_next(self):
        turns = [call("delegate", task="t1", reason="r"), reply("r1"), reply("ok"),
                 call("delegate", task="t2", reason="r"), reply("r2"), reply("ok"),
                 call("delegate", task="t3", reason="r"), reply("ok")]
        api, g = self.run_it(turns, {"per_session": 2}, session_turns=3)
        log = self.audit()
        self.assertEqual(len([r for r in log if r["event"] == "agent_start"]), 2)
        self.assertIn("delegate is not available now: the profile's per_session limit is reached "
                      "(2 sub-agents started this session, at most 2 in all)", self.tool_results(api.requests[-1])[-1])
        self.assertEqual([e for e in g.events if e["type"] == "proposal" and not e.get("auto")], [])      # refused, never asked
        self.assertEqual([(r["cap"], r["limit"]) for r in log if r.get("by") == "agent_refused"], [("per_session", 2)])
        offered = tools_of(api.requests[-2])       # the third turn's first request: nothing to start one with
        self.assertNotIn("delegate", offered)
        self.assertNotIn("delegate_write", offered)

    def test_a_decline_is_not_a_start(self):
        # another endpoint asks first: the user declines it, and the one start the session has left is still there
        turns = [call("delegate", task="t1", endpoint="other", reason="r"), reply("fine"),
                 call("delegate", task="t2", reason="r"), reply("r2"), reply("ok"),
                 call("delegate", task="t3", reason="r"), reply("ok")]
        with FakeAPI(turns) as api:
            g = self.start(api, "--coding", profile={"agents": {"per_session": 1}})
            self.other_endpoint(api)
            g.until("hello")
            g.send({"type": "user", "text": "one"})
            p = g.until("proposal")
            self.assertEqual(p["kind"], "agent")
            g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": "decline"})
            g.until("done")
            g.send({"type": "user", "text": "two"})
            g.until("done")
            g.send({"type": "user", "text": "three"})
            g.until("done")
            g.close()
        self.assertEqual(len([r for r in self.audit() if r["event"] == "agent_start"]), 1)
        self.assertIn("per_session limit is reached (1 sub-agents started this session, at most 1 in all)",
                      self.tool_results(api.requests[-1])[-1])

    def test_a_decline_gives_back_its_place_in_the_turn(self):
        turns = [call("delegate", task="t1", endpoint="other", reason="r"),
                 call("delegate", task="t2", reason="r"), reply("r2"), reply("ok")]
        with FakeAPI(turns) as api:
            g = self.start(api, "--coding", profile={"agents": {"per_turn": 1}})
            self.other_endpoint(api)
            g.until("hello")
            g.send({"type": "user", "text": "go"})
            p = g.until("proposal")
            g.send({"type": "decision", "id": p["id"], "digest": p["digest"], "decision": "decline"})
            g.until("done")
            g.close()
        self.assertEqual(len([r for r in self.audit() if r["event"] == "agent_start"]), 1)
        self.assertEqual([r for r in self.audit() if r.get("by") == "agent_refused"], [])

    def test_the_tool_description_states_the_limits_that_apply(self):
        def description(agents):
            shutil.rmtree(self.path("home"), ignore_errors=True)        # a fresh home for each
            with FakeAPI([reply("ok")]) as api:
                g = self.start(api, "--coding", profile={"agents": agents})
                g.until("hello")
                g.send({"type": "user", "text": "hi"})
                g.until("done")
                g.close()
            tools = {t["function"]["name"]: t["function"]["description"] for t in api.requests[0]["body"]["tools"]}
            return tools["delegate"]
        self.assertIn("A turn starts at most 4; each takes at most 12 steps and 10 minutes", description({}))
        text = description({"per_turn": 2, "per_session": 5})
        self.assertIn("A turn starts at most 2;", text)
        self.assertIn("This session may start at most 5 sub-agents of either kind in all.", text)
        self.assertNotIn("most 4", text)


class WriterCaps(WriterCase):
    def start(self, api, work=None, sandbox=None, agents=None, **kw):
        real = test_work.write_json

        def with_agents(path, data):
            if agents is not None and data.get("name") == "coder":
                data = dict(data, agents=agents)
            return real(path, data)
        with mock.patch.object(test_work, "write_json", with_agents):
            return super().start(api, work, sandbox, **kw)


class TestWriterCaps(WriterCaps):
    def test_write_false_does_not_offer_the_tool_and_refuses_a_call_without_asking(self):
        turns = [self.ask(), reply("ok")]
        root = self.repo(FILES)
        with FakeAPI(turns) as api:
            g = self.start(api, agents={"write": False})
            g.until("hello")
            g.send({"type": "user", "text": "go"})
            g.until("done")
            g.close()
        self.assertNotIn("delegate_write", tools_of(api.requests[0]))
        self.assertIn("delegate", tools_of(api.requests[0]))        # the read-only kind is untouched
        self.assertIn("delegate_write is not available now: this profile turned writing sub-agents off",
                      self.tool_replies(api)[0])
        self.assertEqual([e for e in g.events if e["type"] == "proposal"], [])
        log = self.audit()
        self.assertEqual([(r["tool"], r["cap"]) for r in log if r.get("by") == "agent_refused"],
                         [("delegate_write", "write")])
        for name in ("agent_start", "work_start"):
            self.assertNotIn(name, [r["event"] for r in log])
        self.assertEqual((self.worktrees(), git(root, "branch", "--list", "hoplon/*")), ([], ""))

    def offered(self, agents):
        self.repo(FILES)
        with FakeAPI([reply("ok")]) as api:
            g = self.start(api, agents=agents)
            g.until("hello")
            g.send({"type": "user", "text": "hi"})
            g.until("done")
            g.close()
        return "delegate_write" in tools_of(api.requests[0])

    def test_the_default_offers_it(self):
        self.assertTrue(self.offered(None))

    def test_write_true_offers_it(self):
        self.assertTrue(self.offered({"write": True}))

    def test_per_turn_does_not_limit_writers_and_writers_stay_one_a_turn(self):
        self.repo(FILES)
        turns = [calls(("delegate_write", {"task": "t", "list": ["w src/"], "checks": ["true"], "reason": "r"}),
                       ("delegate_write", {"task": "t2", "list": ["w tests/"], "checks": ["true"], "reason": "r"})),
                 reply("ok")]
        with FakeAPI(turns) as api:
            g = self.start(api, agents={"per_turn": 0})
            g.until("hello")
            g.send({"type": "user", "text": "go"})
            p = self.card(g)
            self.accept(g, p, "decline")
            g.until("done")
            g.close()
        self.assertIn("delegate_write", tools_of(api.requests[0]))
        self.assertNotIn("delegate", tools_of(api.requests[0]))
        self.assertIn("one at a time, and one per turn", self.tool_replies(api)[1])

    def test_per_session_counts_a_writer_and_refuses_the_next_without_asking(self):
        turns = [self.ask(), reply("report"), reply("ok"), self.ask(task="again"), reply("ok")]
        self.repo(FILES)
        with FakeAPI(turns) as api:
            g = self.start(api, agents={"per_session": 1})
            g.until("hello")
            g.send({"type": "user", "text": "go"})
            self.accept(g, self.card(g))
            g.until("done")
            g.send({"type": "user", "text": "again"})
            g.until("done")
            g.close()
        self.assertIn("delegate_write is not available now: the profile's per_session limit is reached "
                      "(1 sub-agents started this session, at most 1 in all)", self.tool_replies(api)[-1])
        self.assertEqual(len([e for e in g.events if e["type"] == "proposal" and e["kind"] == "agent_write"]), 1)
        self.assertEqual([(r["tool"], r["cap"], r["limit"]) for r in self.audit() if r.get("by") == "agent_refused"],
                         [("delegate_write", "per_session", 1)])
        self.assertNotIn("delegate_write", tools_of(api.requests[-1]))

    def test_a_declined_plan_gives_its_place_in_the_session_back(self):
        turns = [self.ask(), reply("ok"), self.ask(task="again"), reply("ok")]
        self.repo(FILES)
        with FakeAPI(turns) as api:
            g = self.start(api, agents={"per_session": 1})
            g.until("hello")
            g.send({"type": "user", "text": "go"})
            self.accept(g, self.card(g), "decline")
            g.until("done")
            g.send({"type": "user", "text": "again"})
            self.accept(g, self.card(g), "decline")     # asked again: the decline wasn't a start
            g.until("done")
            g.close()
        self.assertEqual([r for r in self.audit() if r.get("by") == "agent_refused" and "cap" in r], [])

    def test_the_card_and_the_json_show_the_limits_that_apply(self):
        turns = [self.ask(), reply("ok")]
        self.repo(FILES)
        with FakeAPI(turns) as api:
            g = self.start(api, work={"steps_per_item": 9}, agents={"write_minutes": 7, "write_tokens": 12345})
            g.until("hello")
            g.send({"type": "user", "text": "go"})
            p = self.card(g)
            self.accept(g, p, "decline")
            g.until("done")
            g.close()
        self.assertEqual((p["seconds"], p["max_tokens"], p["steps"]), (420, 12345, 9))
        self.assertIn("limits: 9 steps, 7 minutes, 12,345 tokens; offline", p["reason"])
        text = "\n".join(G.write_plan_lines(p))
        self.assertIn("Limits: 9 steps, 7 minutes, 12,345 tokens; its commands run offline.", text)
        tools = {t["function"]["name"]: t["function"]["description"] for t in api.requests[0]["body"]["tools"]}
        self.assertIn("Its limits: 9 steps, 7 minutes and 12,345 tokens;", tools["delegate_write"])
        self.assertNotIn("This session may start", tools["delegate_write"])

    def test_without_the_keys_the_card_shows_todays_limits(self):
        turns = [self.ask(), reply("ok")]
        self.repo(FILES)
        with FakeAPI(turns) as api:
            g = self.start(api)
            g.until("hello")
            g.send({"type": "user", "text": "go"})
            p = self.card(g)
            self.accept(g, p, "decline")
            g.until("done")
            g.close()
        self.assertEqual((p["seconds"], p["max_tokens"]), (1800, 200000))
        self.assertIn("30 minutes, 200,000 tokens; offline", p["reason"])

    def test_a_lowered_token_cap_ends_the_run_with_its_work_on_the_branch(self):
        turns = [self.ask()] + [call("write_file", path="src/%d.py" % i, content="x\n", reason="w") for i in range(2)] \
            + [reply("main model's last word")]
        root = self.repo(FILES)
        with FakeAPI(turns) as api:
            g = self.start(api, agents={"write_tokens": 1500})
            g.until("hello")
            g.send({"type": "user", "text": "go"})
            self.accept(g, self.card(g))
            g.until("done")
            g.close()
        end = [e for e in g.events if e["type"] == "agent"][-1]
        self.assertEqual((end["state"], end["branch"]), ("limit", "hoplon/work-1"))
        self.assertIn("src/0.py", git(root, "ls-tree", "-r", "--name-only", "hoplon/work-1"))
        log = self.audit()
        self.assertEqual(next(r for r in log if r["event"] == "agent_start")["max_tokens"], 1500)
        self.assertEqual(next(r for r in log if r["event"] == "agent_end")["ended"], "limit")


class TestTimeCap(TestWriterLeavesTheParentAlone):
    """A fake clock: it reads real time plus a jump the test adds after each run, so a profile's minute passes in a
    moment."""

    def clock_patches(self):
        jump, real, perform = [0.0], G.time.monotonic, G.Engine.perform

        def clock():
            return real() + jump[0]

        def perform_then_wait(self_, q):
            out = perform(self_, q)
            jump[0] += 50       # 50 s of a 60 s limit: past its 80%, where the sub-agent is asked for its report
            return out
        return [mock.patch.object(G.time, "monotonic", clock), mock.patch.object(G.Engine, "perform", perform_then_wait)]

    def test_a_lowered_time_limit_ends_the_run_with_its_work_on_the_branch(self):
        turns = [call("write_file", path="src/new.py", content="x\n", reason="w"), reply("the report at the limit"),
                 reply("never asked")]
        eng, before, after, report, root = self.run_it(turns, patches=self.clock_patches(),
                                                       agents={"write_minutes": 1})
        row = self.last_row(eng)
        self.assertEqual((row["state"], row.get("branch")), ("limit", "hoplon/work-1"))
        self.assertIn("src/new.py", git(root, "ls-tree", "-r", "--name-only", "hoplon/work-1"))
        self.assertEqual(self.copies(), [])
        self.assertEqual(row["seconds"] >= 50, True)

    def test_without_the_key_the_same_jump_does_not_end_the_run(self):
        turns = [call("write_file", path="src/new.py", content="x\n", reason="w"),
                 call("finish_item", n=1, summary="s"), reply("done")]
        eng, before, after, report, root = self.run_it(turns, patches=self.clock_patches())
        self.assertEqual(self.last_row(eng)["state"], "done")


if __name__ == "__main__":
    unittest.main()
