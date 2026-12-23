"""The context limit: an endpoint's context_limit (a ceiling once you switch models); else the model's size from the
server's model list; else a guess. Where it came from is shown by :context, in the JSON, and on hoplon-tui's info panel."""

import io
import json
import os
import socket
import sys
import threading
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakeapi import FakeAPI, reply  # noqa: E402
from test_hoplon import G, Proc, Tmp, bless_path, make_home  # noqa: E402
from test_tui import C, REPO, load  # noqa: E402

MODELS = [{"id": "fake-model", "max_model_len": 40000}, {"id": "small-model", "max_model_len": 8000},
          {"id": "silent-model"}]


class Base(Tmp):
    def home(self, api, explicit=None, **extra):
        """A blessed endpoint; context_limit is in the file only when explicit is given."""
        self.n = getattr(self, "n", 0) + 1
        root = os.path.join(self.tmp, f"h{self.n}")
        os.makedirs(root)
        home, path = make_home(root, api.url, **extra)
        data = json.load(open(path))
        data.pop("context_limit")
        if explicit:
            data["context_limit"] = explicit
        json.dump(data, open(path, "w"))
        bless_path(home, path)
        return home, path

    def listings(self, api):
        return [r for r in api.requests if "body" not in r]


class TestLimitFromTheModelList(Base):
    def test_the_models_size_is_used_at_start_and_shown_as_from_the_list(self):
        with FakeAPI([reply("hi")], models=MODELS) as api:
            home, path = self.home(api)
            before = open(path).read()
            g = Proc(home, self.tmp, ["-e", "test"])
            hello = g.until("hello")
            self.assertEqual({k: hello["context"][k] for k in ("limit", "source")}, {"limit": 40000,
                                                                                     "source": "model list"})
            g.send({"type": "user", "text": "hi"})
            ev = g.until("context")
            done = g.until("done")
            g.close()
        self.assertEqual((ev["limit"], ev["source"]), (40000, "model list"))
        self.assertEqual((done["context"]["limit"], done["context"]["source"]), (40000, "model list"))
        self.assertEqual(len(self.listings(api)), 1)           # asked once, for hello, not again for the budget check
        self.assertEqual(open(path).read(), before)            # what the server said is not written to the endpoint

    def test_an_explicit_setting_wins_and_the_server_isnt_asked(self):
        with FakeAPI([reply("hi")], models=MODELS) as api:
            home, _ = self.home(api, explicit=100000)
            g = Proc(home, self.tmp, ["-e", "test"])
            hello = g.until("hello")
            g.send({"type": "user", "text": "hi"})
            done = g.until("done")
            g.close()
        self.assertEqual((hello["context"]["limit"], hello["context"]["source"]), (100000, "setting"))
        self.assertEqual(done["context"]["source"], "setting")
        self.assertEqual(self.listings(api), [])

    def test_no_size_from_the_server_is_a_flagged_guess(self):
        with FakeAPI([reply("hi")], models=[{"id": "fake-model"}]) as api:
            home, _ = self.home(api)
            g = Proc(home, self.tmp, ["-e", "test"])
            hello = g.until("hello")
            g.close()
        self.assertEqual((hello["context"]["limit"], hello["context"]["source"]), (G.DEFAULT_CONTEXT_LIMIT, "default"))
        self.assertGreater(G.DEFAULT_CONTEXT_LIMIT, 32000)

    def test_a_failing_or_unreachable_server_leaves_the_default_and_nothing_breaks(self):
        with FakeAPI([reply("still works")], models_status=500) as api:
            home, _ = self.home(api)
            g = Proc(home, self.tmp, ["-e", "test"])
            hello = g.until("hello")
            g.send({"type": "user", "text": "hi"})
            done = g.until("done")
            g.close()
        self.assertEqual((hello["context"]["source"], done["reason"]), ("default", "reply"))
        self.assertEqual(len(self.listings(api)), 1)           # not asked again and again
        with FakeAPI([reply("x")]) as api:
            home, path = self.home(api)
            url = api.url
        data = json.load(open(path))                           # the server is gone now: nothing listens
        self.assertEqual(url, data["base_url"])
        g = Proc(home, self.tmp, ["-e", "test"])
        hello = g.until("hello")
        g.close()
        self.assertEqual((hello["context"]["limit"], hello["context"]["source"]), (G.DEFAULT_CONTEXT_LIMIT, "default"))

    def test_a_server_that_never_answers_only_costs_the_short_timeout(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(5)                                            # accepts connections, never replies
        self.addCleanup(s.close)
        port = s.getsockname()[1]
        ep = G.Endpoint({"name": "e", "base_url": f"http://127.0.0.1:{port}/v1", "model": "fake-model"}, "e.json")
        eng = G.Engine(G.Config(os.path.join(self.tmp, "h")), ep, G.Session(G.Config(os.path.join(self.tmp, "h"))),
                       G.PlainUI())
        with mock.patch.object(G, "LIMIT_LOOKUP_TIMEOUT", 0.3):
            self.assertEqual(eng.limit(), G.DEFAULT_CONTEXT_LIMIT)
        self.assertEqual(ep.limit_source, "default")
        self.assertFalse(ep.limit_pending)

    def test_model_auto_asks_the_list_once_and_uses_its_size(self):
        with FakeAPI([], models=[{"id": "coder-model", "max_model_len": 50000}]) as api:
            home, _ = self.home(api, model="auto")
            g = Proc(home, self.tmp, ["-e", "test"])
            hello = g.until("hello")
            g.close()
        self.assertEqual((hello["endpoint"]["model"], hello["context"]["limit"], hello["context"]["source"]),
                         ("coder-model", 50000, "model list"))
        self.assertEqual(len(self.listings(api)), 1)

    def test_an_alias_as_the_endpoints_model_is_looked_up_by_its_real_name(self):
        with FakeAPI([], models=MODELS) as api:
            home, _ = self.home(api, model="low", aliases={"low": "small-model"})
            g = Proc(home, self.tmp, ["-e", "test"])
            hello = g.until("hello")
            g.close()
        self.assertEqual((hello["context"]["limit"], hello["context"]["source"]), (8000, "model list"))


class TestSwitchingModels(Base):
    def switch(self, g, name):
        g.send({"type": "model", "model": name})
        return g.until("model")["context"]

    def test_a_switch_takes_the_new_models_size_or_the_guess_never_the_last_ones(self):
        with FakeAPI([], models=MODELS) as api:
            home, _ = self.home(api)
            g = Proc(home, self.tmp, ["-e", "test"])
            g.until("hello")
            got = [self.switch(g, "small-model"), self.switch(g, "silent-model"), self.switch(g, "fake-model")]
            g.close()
        self.assertEqual([(c["limit"], c["source"]) for c in got],
                         [(8000, "model list"), (G.DEFAULT_CONTEXT_LIMIT, "default"), (40000, "model list")])

    def test_after_a_switch_a_setting_is_a_ceiling_and_a_smaller_listed_size_holds(self):
        with FakeAPI([], models=MODELS) as api:
            home, _ = self.home(api, explicit=30000, aliases={"low": "small-model", "big": "fake-model"})
            g = Proc(home, self.tmp, ["-e", "test"])
            self.assertEqual(g.until("hello")["context"]["limit"], 30000)      # at start the setting, unasked
            got = [self.switch(g, n) for n in ("small-model", "silent-model", "fake-model", "low", "big")]
            g.close()
        self.assertEqual([(c["limit"], c["source"]) for c in got],
                         [(8000, "model list"), (30000, "setting"), (30000, "setting"), (8000, "model list"),
                          (30000, "setting")])

    def test_an_alias_without_a_setting_gets_the_aliased_models_listed_size(self):
        with FakeAPI([reply("ok")], models=MODELS) as api:
            home, _ = self.home(api, aliases={"low": "small-model"})
            g = Proc(home, self.tmp, ["-e", "test"])
            g.until("hello")
            c = self.switch(g, "low")                         # an alias needn't be listed: the list is asked for it
            g.close()
        self.assertEqual((c["limit"], c["source"]), (8000, "model list"))


class TestShownInTheRepl(Base):
    def context_text(self, api, explicit=None):
        home, path = self.home(api, explicit=explicit)
        cfg = G.Config(home)
        ep = G.Endpoint(json.load(open(path)), path)
        eng = G.Engine(cfg, ep, G.Session(cfg), G.PlainUI())
        repl, out = G.Repl(eng), io.StringIO()
        with mock.patch.object(sys, "stdout", out):
            repl.command(":context")
        return out.getvalue()

    def test_context_says_where_the_limit_came_from(self):
        with FakeAPI([], models=MODELS) as api:
            self.assertIn("/40000 tokens", self.context_text(api))
            self.assertIn("from the server's model list", self.context_text(api))
            self.assertIn("/100000 tokens", self.context_text(api, 100000))
            self.assertIn("the endpoint's context_limit", self.context_text(api, 100000))
        with FakeAPI([], models=[{"id": "fake-model"}]) as api:
            text = self.context_text(api)
        self.assertIn("a guess (64000 tokens)", text)
        self.assertIn("set context_limit in the endpoint", text)


class TestShownInTheTui(unittest.TestCase):
    def view(self, m):
        panel = load("panel", os.path.join(REPO, "tui", "panel.py"))
        lines, _ = panel.view(m.snapshot(), 50, None)
        return "\n".join("".join(t for t, _ in ln) for ln in lines)

    def model(self, source, limit=64000):
        m = C.Model()
        m.handle({"type": "hello", "version": "1", "endpoint": {"name": "e", "model": "m", "base_url": "u"},
                  "sandbox": None, "context": {"used": 10, "limit": limit, "source": source}})
        m.handle({"type": "context", "used": 1000, "limit": limit, "source": source})
        return m

    def test_the_info_panel_says_where_the_limit_came_from(self):
        self.assertIn("limit: your context_limit", self.view(self.model("setting")))
        self.assertIn("limit: the model's size", self.view(self.model("model list")))
        text = self.view(self.model("default"))
        self.assertIn("limit: a guess", text)
        self.assertIn("set context_limit", text)

    def test_an_older_hoplon_without_the_field_shows_nothing_and_a_bad_one_is_ignored(self):
        m = C.Model()
        m.handle({"type": "hello", "version": "1", "endpoint": {"name": "e", "model": "m", "base_url": "u"},
                  "sandbox": None})
        m.handle({"type": "context", "used": 1000, "limit": 64000})
        self.assertNotIn("limit:", self.view(m))
        m.handle({"type": "context", "used": 1000, "limit": 64000, "source": "\x1b[2Jevil"})
        self.assertNotIn("limit:", self.view(m))
        self.assertIsNone(m.limit_source)

    def test_the_slash_command_says_it_too(self):
        m = self.model("default")
        m.submit("/context")
        text = "\n".join(str(b) for b in m.blocks) + json.dumps([b.__dict__ for b in m.blocks], default=str)
        self.assertIn("a guess", text)
        m.handle({"type": "model", "endpoint": {"name": "e", "model": "n"},
                  "context": {"used": 5, "limit": 8000, "source": "model list"}})
        self.assertEqual((m.context, m.limit_source), ((5, 8000), "model list"))


if __name__ == "__main__":
    unittest.main()
