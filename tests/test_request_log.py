"""Request logging, HTTP 429 Retry-After handling, audit rotation, and the session-unlocked hoplon_log tool (#115)."""

import datetime
import email.utils
import fcntl
import http.server
import io
import json
import os
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_coding_guard import Guard, Ui  # noqa: E402
from test_hoplon import G, SCRIPT, Tmp  # noqa: E402

TUI_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tui")
if TUI_DIR not in sys.path:
    sys.path.insert(0, TUI_DIR)
import conversation as C  # noqa: E402


class _MockServer:
    """Tiny local HTTP server serving scripted responses to POST /chat/completions."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.received = []

        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length else b""
                outer.received.append((self.path, json.loads(body.decode("utf-8")) if body else None))
                status, headers, payload = outer.responses.pop(0)
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(payload.encode("utf-8") if isinstance(payload, str) else payload)

            def log_message(self, *args):
                pass

        self.srv = socketserver.TCPServer(("127.0.0.1", 0), Handler)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def _json_reply(text="ok", prompt_tokens=12, completion_tokens=5):
    return (200, {"Content-Type": "application/json"}, json.dumps({
        "choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                  "total_tokens": prompt_tokens + completion_tokens},
    }))


def _sse_reply(chunks=("hel", "lo"), prompt_tokens=15, completion_tokens=4):
    lines = []
    for c in chunks:
        lines.append("data: " + json.dumps({"choices": [{"delta": {"content": c}}]}))
    lines.append("data: " + json.dumps({
        "choices": [{"delta": {}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                  "total_tokens": prompt_tokens + completion_tokens},
    }))
    lines.append("data: [DONE]")
    return (200, {"Content-Type": "text/event-stream"}, "\n\n".join(lines) + "\n\n")


class TestRequestLogging(Guard):
    def setUp(self):
        super().setUp()
        self.proj = self.mkdir(self.home, "proj")
        self.cfg = G.Config(self.home)
        self.cfg.ensure()

    def _make_engine(self, base_url, stream=False, key="sk-super-secret-endpoint-key-99999"):
        ep = G.Endpoint({"name": "local", "base_url": base_url, "model": "demo-model",
                         "context_limit": 8000, "params": {"stream": stream}}, "<test>")
        cl = G.Client(ep)
        cl._key = key
        sleeps = []
        cl._sleep = lambda s: sleeps.append(s)
        sess = G.Session.open(self.cfg, "sess-115")
        ui = Ui()
        os.chdir(self.proj)
        eng = G.Engine(self.cfg, ep, sess, ui, client=cl)
        return eng, cl, ui, sleeps

    def test_request_audit_logs_metadata_only_no_prompts_or_keys(self):
        srv = _MockServer([_sse_reply(("secret reply body",), prompt_tokens=42, completion_tokens=7)])
        try:
            eng, cl, ui, _ = self._make_engine(srv.url, stream=True)
            ended = eng.user_turn("my confidential prompt phrase")
            self.assertEqual(ended, "reply")
        finally:
            srv.close()

        recs = [r for r in self.cfg.audit.records() if r.get("event") == "request"]
        self.assertEqual(len(recs), 1)
        r = recs[0]
        self.assertEqual(r["session"], "sess-115")
        self.assertEqual(r["endpoint"], "local")
        self.assertEqual(r["model"], "demo-model")
        self.assertEqual(r["http"], 200)
        self.assertEqual(r["tokens_in"], 42)
        self.assertEqual(r["tokens_out"], 7)
        self.assertEqual(r["retries"], 0)
        self.assertEqual(r["finish_reason"], "stop")
        self.assertIsInstance(r["ms"], int)
        self.assertIsInstance(r["ttft_ms"], int)
        raw_log = G.read_regular(self.cfg.audit.path).decode("utf-8")
        self.assertNotIn("confidential prompt phrase", raw_log)
        self.assertNotIn("secret reply body", raw_log)
        self.assertNotIn("sk-super-secret-endpoint-key-99999", raw_log)

    def test_compaction_summary_request_is_tagged_summary_true(self):
        srv = _MockServer([_json_reply("Turn 1 reply"), _json_reply("Turn 2 reply"), _json_reply("Summary of turn 1")])
        try:
            eng, _, _, _ = self._make_engine(srv.url, stream=False)
            eng.user_turn("first user message")
            eng.user_turn("second user message")
            rep = eng.compact()
            self.assertEqual(rep["summary"], "Summary of turn 1")
        finally:
            srv.close()

        reqs = [r for r in self.cfg.audit.records() if r.get("event") == "request"]
        self.assertEqual(len(reqs), 3)
        self.assertFalse(reqs[0].get("summary"))
        self.assertFalse(reqs[1].get("summary"))
        self.assertTrue(reqs[2].get("summary"))

    def test_http_429_retries_with_retry_after_and_logs_each_attempt(self):
        srv = _MockServer([
            (429, {"Retry-After": "3", "Content-Type": "application/json"}, '{"error": "rate limit"}'),
            (429, {"Retry-After": "5", "Content-Type": "application/json"}, '{"error": "still limited"}'),
            _json_reply("recovered"),
        ])
        try:
            eng, _, ui, sleeps = self._make_engine(srv.url, stream=False)
            ended = eng.user_turn("hello")
            self.assertEqual(ended, "reply")
        finally:
            srv.close()

        self.assertEqual(sleeps, [3.0, 5.0])
        self.assertEqual(len(srv.received), 3)
        self.assertTrue(any("HTTP 429" in n and "1/3" in n for n in ui.notices))
        self.assertTrue(any("HTTP 429" in n and "2/3" in n for n in ui.notices))
        reqs = [r for r in self.cfg.audit.records() if r.get("event") == "request"]
        self.assertEqual(len(reqs), 3)
        self.assertEqual(reqs[0]["http"], 429)
        self.assertEqual(reqs[0]["error_kind"], "rate_limited")
        self.assertEqual(reqs[0]["retry_after"], 3.0)
        self.assertEqual(reqs[0]["retries"], 1)
        self.assertEqual(reqs[1]["http"], 429)
        self.assertEqual(reqs[1]["retry_after"], 5.0)
        self.assertEqual(reqs[1]["retries"], 2)
        self.assertEqual(reqs[2]["http"], 200)
        self.assertEqual(reqs[2]["retries"], 2)

    def test_http_429_exhaustion_raises_and_logs_rate_limited(self):
        srv = _MockServer([
            (429, {"Retry-After": "1"}, "slow down") for _ in range(G.RETRY_429_MAX + 1)
        ])
        try:
            eng, _, _, sleeps = self._make_engine(srv.url, stream=False)
            with self.assertRaises(G.HoplonError) as ctx:
                eng.user_turn("hello")
            self.assertIn("HTTP 429", str(ctx.exception))
        finally:
            srv.close()

        self.assertEqual(len(sleeps), G.RETRY_429_MAX)
        reqs = [r for r in self.cfg.audit.records() if r.get("event") == "request"]
        self.assertEqual(len(reqs), G.RETRY_429_MAX + 1)
        self.assertEqual(reqs[-1]["http"], 429)
        self.assertEqual(reqs[-1]["error_kind"], "rate_limited")
        self.assertEqual(reqs[-1]["retries"], G.RETRY_429_MAX)

    def test_http_500_is_not_retried_and_classified_as_server_error(self):
        srv = _MockServer([(500, {"Content-Type": "text/plain"}, "boom")])
        try:
            eng, _, _, sleeps = self._make_engine(srv.url, stream=False)
            with self.assertRaises(G.HoplonError):
                eng.user_turn("hello")
        finally:
            srv.close()

        self.assertEqual(sleeps, [])
        reqs = [r for r in self.cfg.audit.records() if r.get("event") == "request"]
        self.assertEqual(len(reqs), 1)
        self.assertEqual(reqs[0]["http"], 500)
        self.assertEqual(reqs[0]["error_kind"], "server_error")
        self.assertEqual(reqs[0]["retries"], 0)

    def test_parse_retry_after_numeric_date_and_cap(self):
        self.assertEqual(G.parse_retry_after("4"), 4.0)
        self.assertEqual(G.parse_retry_after("999"), float(G.RETRY_429_CAP))
        self.assertIsNone(G.parse_retry_after("-5"))
        self.assertIsNone(G.parse_retry_after("not-a-date"))
        future = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=10)
        got = G.parse_retry_after(email.utils.format_datetime(future, usegmt=True))
        self.assertIsNotNone(got)
        self.assertGreaterEqual(got, 5.0)
        self.assertLessEqual(got, 15.0)

    def test_audit_rotation_at_size_cap(self):
        with mock.patch.object(G, "AUDIT_MAX_BYTES", 200):
            for i in range(10):
                self.cfg.audit.log("request", endpoint="local", model="m", http=200, ms=i)
        self.assertTrue(os.path.exists(self.cfg.audit.path + ".1"))
        self.assertTrue(os.path.exists(self.cfg.audit.path))
        recs = self.cfg.audit.records()
        self.assertGreaterEqual(len(recs), 2)
        ms_vals = [r["ms"] for r in recs if r.get("event") == "request"]
        self.assertEqual(ms_vals, sorted(ms_vals))


# One hoplon writing to a shared audit log: load it, say so, wait for the word, then log.
WRITER = """
import importlib.machinery, importlib.util, os, sys, time
script, path, cap, who, count = sys.argv[1:]
loader = importlib.machinery.SourceFileLoader("hoplon_mod", script)
G = importlib.util.module_from_spec(importlib.util.spec_from_loader("hoplon_mod", loader))
loader.exec_module(G)
G.AUDIT_MAX_BYTES, G.AUDIT_LOCK_SECONDS = int(cap), 30
replace = os.replace
os.replace = lambda src, dst: (time.sleep(0.05), replace(src, dst))     # a slow rename: writers overlap
print("ready", flush=True)
sys.stdin.readline()
for n in range(int(count)):
    G.Audit(path).log("request", who=int(who), n=n, pad="x" * 200)
"""


class TestAuditSharedLog(Tmp):
    """Several hoplons may write one audit log."""

    def setUp(self):
        super().setUp()
        self.log = self.path("audit.log")
        self.audit = G.Audit(self.log)

    def events(self, *paths):
        out = []
        for p in paths:
            with open(p, encoding="utf-8") as f:
                out += [json.loads(ln)["event"] for ln in f]
        return out

    def fill(self, count=14):
        """Write count records and return a size cap that the log has just reached."""
        for i in range(count):
            self.audit.log(f"old{i}")
        return os.path.getsize(self.log)

    def test_a_second_writer_cannot_rotate_while_the_first_is_rotating(self):
        cap = self.fill()
        paused, go, replace = threading.Event(), threading.Event(), os.replace

        def slow_replace(src, dst):          # the first writer stops between its size check and its rename
            if threading.current_thread().name == "first":
                paused.set()
                go.wait(10)
            replace(src, dst)

        with mock.patch.object(G, "AUDIT_MAX_BYTES", cap), mock.patch.object(G.os, "replace", slow_replace), \
                mock.patch.object(G, "AUDIT_LOCK_SECONDS", 10, create=True):
            first = threading.Thread(target=self.audit.log, args=("first",), name="first")
            second = threading.Thread(target=G.Audit(self.log).log, args=("second",))
            first.start()
            self.assertTrue(paused.wait(5))
            second.start()
            second.join(0.3)                 # long enough to finish, if nothing made it wait
            go.set()
            first.join(5)
            second.join(5)
        self.assertEqual(self.events(self.log + ".1"), [f"old{i}" for i in range(14)])
        self.assertEqual(sorted(self.events(self.log)), ["first", "second"])

    def test_processes_writing_across_a_rotation_keep_every_record(self):
        writers, count = 4, 100              # about 120 KB in all: one rotation at this cap, never two
        procs = [subprocess.Popen([sys.executable, "-c", WRITER, SCRIPT, self.log, "80000", str(w), str(count)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) for w in range(writers)]
        try:
            for p in procs:
                self.assertEqual(p.stdout.readline(), "ready\n")
            for p in procs:                  # all loaded: start them together
                p.stdin.write("go\n")
                p.stdin.flush()
            for p in procs:
                self.assertEqual(p.wait(30), 0)
        finally:
            for p in procs:
                if p.poll() is None:
                    p.kill()
                    p.wait()
                p.stdin.close()
                p.stdout.close()
        self.assertTrue(os.path.exists(self.log + ".1"))
        got = []
        for path in (self.log + ".1", self.log):
            with open(path, encoding="utf-8") as f:
                got += [(r["who"], r["n"]) for r in map(json.loads, f)]      # a torn line would not parse
        self.assertEqual(sorted(got), [(w, n) for w in range(writers) for n in range(count)])

    def test_a_held_lock_delays_a_record_briefly_and_stops_rotation(self):
        cap = self.fill(3)
        with open(self.log, "rb") as holder, mock.patch.object(G, "AUDIT_MAX_BYTES", cap):
            fcntl.flock(holder, fcntl.LOCK_EX)
            writer = threading.Thread(target=self.audit.log, args=("new",), daemon=True)
            writer.start()
            writer.join(3)
            self.assertFalse(writer.is_alive(), "log() waited on a held lock")
        self.assertEqual(self.events(self.log), ["old0", "old1", "old2", "new"])
        self.assertFalse(os.path.exists(self.log + ".1"))

    def test_without_file_locks_a_full_log_is_still_rotated(self):
        cap = self.fill(3)
        with mock.patch.object(G, "AUDIT_MAX_BYTES", cap), \
                mock.patch.object(fcntl, "flock", side_effect=OSError("no locks here")), \
                mock.patch.object(G.os, "replace", wraps=os.replace) as replace:
            self.audit.log("new")
        replace.assert_called_once_with(self.log, self.log + ".1")
        self.assertEqual(self.events(self.log + ".1"), ["old0", "old1", "old2"])
        self.assertEqual(self.events(self.log), ["new"])

    def test_without_file_locks_a_log_another_writer_replaced_is_left_in_place(self):
        cap = self.fill(3)

        def another_rotates(fd, how):       # between this writer's open and its look at the path
            if not os.path.exists(self.log + ".1"):
                os.rename(self.log, self.log + ".1")
                with open(self.log, "w", encoding="utf-8") as f:
                    f.write(json.dumps({"event": "theirs"}) + "\n")
                os.chmod(self.log, 0o600)
            raise OSError("no locks here")

        with mock.patch.object(G, "AUDIT_MAX_BYTES", cap), \
                mock.patch.object(fcntl, "flock", side_effect=another_rotates), \
                mock.patch.object(G.os, "replace", wraps=os.replace) as replace:
            self.audit.log("new")
        replace.assert_not_called()
        self.assertEqual(self.events(self.log + ".1"), ["old0", "old1", "old2"])
        self.assertEqual(self.events(self.log), ["theirs", "new"])

    def test_a_value_too_deep_to_mask_is_replaced_in_a_page(self):
        def nest(leaf, lists):
            for _ in range(lists):
                leaf = [leaf]
            return leaf

        # the record is level 0 and a field of it level 1, so a leaf inside 11 lists is at level 12
        self.audit.log("x", kept=nest("plain", 11), text=nest("deep", 12), number=nest(7, 12),
                       flag=nest(True, 12), none=nest(None, 12), box=nest({"a": "b"}, 12), far=nest("deep", 20))
        entry = self.audit.page(scope="all")["entries"][0]
        self.assertEqual(entry["kept"], nest("plain", 11))
        for field in ("text", "number", "flag", "none", "box", "far"):
            with self.subTest(field=field):
                self.assertEqual(entry[field], nest("[truncated]", 12))


class TestHoplonLogTool(Guard):
    def setUp(self):
        super().setUp()
        self.proj = self.mkdir(self.home, "proj")
        self.cfg = G.Config(self.home)
        self.cfg.ensure()

    def test_locked_by_default_and_refused_until_unlocked(self):
        eng, _ = self.engine(self.proj, coding="--coding")
        names = {t["function"]["name"] for t in eng.tools()}
        self.assertNotIn("hoplon_log", names)
        p = eng.make_proposal({"id": "c1", "function": {"name": "hoplon_log",
                                                        "arguments": json.dumps({"reason": "check errors"})}})
        self.assertEqual(p.kind, "invalid")
        self.assertIn("locked", p.error)

        # Unlocking is session-only and never saved to the session file
        eng.session = G.Session.open(self.cfg, "sess-lock")
        eng.set_log_access(True, ":log")
        eng.session.save()
        saved = json.loads(G.read_regular(eng.session.path).decode("utf-8"))
        self.assertNotIn("log_unlocked", saved)
        self.assertIn("hoplon_log", {t["function"]["name"] for t in eng.tools()})

    def test_unlocked_session_queries_metadata_without_paths_or_secrets(self):
        eng, ui = self.engine(self.proj, coding="--coding")
        eng.client = mock.Mock(_key="sk-very-secret-key-do-not-leak")
        eng.audit.log("file_op", kind="read", path="/secret/home/path/creds.txt", status="ok")
        eng.audit.log("request", session="s1", endpoint="prod", model="big", http=429,
                      error_kind="rate_limited", retry_after=2.0, retries=1)
        eng.audit.log("request", session="s1", endpoint="prod", model="big", http=200,
                      tokens_in=100, tokens_out=25, ms=420, ttft_ms=80, retries=1,
                      note="sk-very-secret-key-do-not-leak")
        eng.set_log_access(True, ":log")

        p, out = self.run_call(eng, "hoplon_log", mode="summary", group_by="http", event="request", reason="diagnose 429s")
        self.assertTrue(p.auto)
        self.assertEqual(p.rule, "log_read")
        self.assertIn("[external · ", out)
        self.assertIn("hoplon_log", out)
        self.assertIn("rate-limited (429)", out)
        self.assertIn("429: 1", out)
        self.assertIn("200: 1", out)
        self.assertNotIn("/secret/home/path/creds.txt", out)
        self.assertNotIn("sk-very-secret-key-do-not-leak", out)

        p2, out2 = self.run_call(eng, "hoplon_log", mode="recent", limit=10, reason="check recent")
        self.assertTrue(p2.auto)
        self.assertNotIn("/secret/home/path/creds.txt", out2)
        self.assertNotIn("sk-very-secret-key-do-not-leak", out2)
        self.assertIn("[REDACTED endpoint key]", out2)

        log_queries = [r for r in eng.audit.records() if r.get("event") == "log_query"]
        self.assertEqual(len(log_queries), 2)

        # Locking again revokes access immediately
        eng.set_log_access(False, ":log")
        self.assertNotIn("hoplon_log", {t["function"]["name"] for t in eng.tools()})

    def test_json_protocol_log_command_and_feature(self):
        eng, _ = self.engine(self.proj)
        inp = io.StringIO(json.dumps({"type": "log"}) + "\n"
                          + json.dumps({"type": "log", "unlocked": True}) + "\n"
                          + json.dumps({"type": "log", "unlocked": False}) + "\n")
        out = io.StringIO()
        ui = G.JsonUI(inp=inp, out=out)
        eng.ui = ui
        G.run_json(eng, ui, None, ())
        events = [json.loads(ln) for ln in out.getvalue().splitlines() if ln.strip()]
        hello = next(e for e in events if e.get("type") == "hello")
        self.assertIn("log", hello["features"])
        log_evs = [e for e in events if e.get("type") == "log"]
        self.assertEqual([e["unlocked"] for e in log_evs], [False, True, False])

    def test_tui_log_command_and_event(self):
        m = C.Model()
        m.hello = {"version": "3.0.0", "features": ["log"], "endpoint": {"name": "e", "model": "m"}}
        m.command("/log")
        self.assertEqual(m.outbox.pop(), {"type": "log"})
        m.command("/log unlock")
        self.assertEqual(m.outbox.pop(), {"type": "log", "unlocked": True})
        m.command("/log lock")
        self.assertEqual(m.outbox.pop(), {"type": "log", "unlocked": False})
        m.handle({"type": "log", "unlocked": True})
        self.assertIn("unlocked", m.blocks[-1].text)
        card = C.Card({"id": "p1", "kind": "log", "origin": "builtin", "tool": "hoplon_log",
                       "mode": "summary", "event_filter": "request"})
        self.assertIn("hoplon_log", card.title())
        self.assertIn("summary", card.title())


class TestRateLimitPacing(Guard):
    def setUp(self):
        super().setUp()
        self.proj = self.mkdir(self.home, "proj")
        self.cfg = G.Config(self.home)
        self.cfg.ensure()

    def test_defaults_validation_and_overrides(self):
        # Default config has 1.0 s for remote endpoints
        self.assertEqual(self.cfg.min_interval, G.DEFAULT_MIN_INTERVAL)
        self.assertEqual(G.STARTER_CONFIG["min_interval"], G.DEFAULT_MIN_INTERVAL)
        # Remote endpoint defaults to config's min_interval; loopback defaults to 0
        remote = G.Endpoint({"name": "r", "base_url": "https://api.example.com/v1", "model": "m"}, "r.json")
        self.assertTrue(remote.is_remote)
        self.assertEqual(remote.effective_min_interval(), 1.0)
        self.assertEqual(remote.effective_min_interval(2.5), 2.5)
        self.assertEqual(remote.effective_min_interval(0), 0.0)
        for url in ("http://127.0.0.1:8000/v1", "http://localhost:11434/v1", "http://[::1]:8000/v1"):
            local = G.Endpoint({"name": "l", "base_url": url, "model": "m"}, "l.json")
            self.assertFalse(local.is_remote)
            self.assertEqual(local.effective_min_interval(2.5), 0.0)
        # Explicit endpoint setting overrides default in both directions and appears in summary()
        remote_off = G.Endpoint({"name": "r0", "base_url": "https://api.example.com/v1", "model": "m",
                                 "min_interval": 0}, "r0.json")
        self.assertEqual(remote_off.effective_min_interval(5.0), 0.0)
        self.assertIn("pacing:   off (0 s)", remote_off.summary()[0])
        local_on = G.Endpoint({"name": "l2", "base_url": "http://127.0.0.1:8000/v1", "model": "m",
                               "min_interval": 1.5}, "l2.json")
        self.assertEqual(local_on.effective_min_interval(0.0), 1.5)
        self.assertIn("pacing:   1.5 s between requests", local_on.summary()[0])
        # Invalid values refused in both Endpoint and Config
        for bad in (-0.1, 301, True, False, "1", None, float("nan"), float("inf")):
            with self.assertRaises(G.HoplonError, msg=bad):
                G.Endpoint({"name": "b", "base_url": "https://api.example.com/v1", "model": "m",
                            "min_interval": bad}, "b.json")
        bad_home = self.mkdir(self.home, "badcfg")
        with open(os.path.join(bad_home, "config.json"), "w") as f:
            json.dump({"min_interval": -1}, f)
        with self.assertRaises(G.HoplonError):
            G.Config(bad_home)

    def test_client_paces_consecutive_requests_and_logs_paced_ms(self):
        srv = _MockServer([_json_reply("one"), _json_reply("two"), _json_reply("three")])
        now_t = [100.0]
        sleeps = []

        def fake_sleep(secs):
            sleeps.append(secs)
            now_t[0] += secs

        try:
            ep = G.Endpoint({"name": "paced", "base_url": srv.url, "model": "demo-model",
                             "context_limit": 8000, "min_interval": 1.0, "params": {"stream": False}}, "<test>")
            cl = G.Client(ep)
            cl._clock = lambda: now_t[0]
            cl._sleep = fake_sleep
            sess = G.Session.open(self.cfg, "sess-pace")
            ui = Ui()
            os.chdir(self.proj)
            eng = G.Engine(self.cfg, ep, sess, ui, client=cl)

            # First request: no wait
            self.assertEqual(eng.user_turn("first"), "reply")
            self.assertEqual(sleeps, [])
            # Second request 0.25s later: sleeps 0.75s
            now_t[0] += 0.25
            self.assertEqual(eng.user_turn("second"), "reply")
            self.assertEqual(len(sleeps), 1)
            self.assertAlmostEqual(sleeps[0], 0.75, places=5)
            # Third request 1.5s later: no wait
            now_t[0] += 1.5
            self.assertEqual(eng.user_turn("third"), "reply")
            self.assertEqual(len(sleeps), 1)
        finally:
            srv.close()

        recs = [r for r in self.cfg.audit.records() if r.get("event") == "request"]
        self.assertEqual(len(recs), 3)
        self.assertNotIn("paced_ms", recs[0])
        self.assertGreaterEqual(recs[1].get("paced_ms", 0), 700)
        self.assertNotIn("paced_ms", recs[2])

    def test_pacing_wait_honors_halt(self):
        srv = _MockServer([_json_reply("one"), _json_reply("should-not-send")])
        now_t = [10.0]
        try:
            ep = G.Endpoint({"name": "paced", "base_url": srv.url, "model": "demo-model",
                             "context_limit": 8000, "min_interval": 2.0, "params": {"stream": False}}, "<test>")
            cl = G.Client(ep)
            cl._clock = lambda: now_t[0]
            sess = G.Session.open(self.cfg, "sess-halt")
            ui = Ui()
            os.chdir(self.proj)
            eng = G.Engine(self.cfg, ep, sess, ui, client=cl)
            self.assertEqual(eng.user_turn("first"), "reply")
            cl._sleep = lambda s: setattr(eng, "halt", True)
            now_t[0] += 0.1
            self.assertEqual(eng.user_turn("second"), "stopped")
            self.assertEqual(len(srv.received), 1)
        finally:
            srv.close()


class TestAuditTimeline(Guard):
    def setUp(self):
        super().setUp()
        self.proj = self.mkdir(self.home, "proj")
        self.cfg = G.Config(self.home)
        self.cfg.ensure()

    def test_audit_page_scopes_by_pid_session_pages_and_masks(self):
        secret = "sk-secret-key-audit-timeline-99999"
        # Rotated .1 holds an earlier session with PID 42; current log reuses PID 42 for sess-B
        old_rows = [
            {"ts": "2026-12-01T10:00:00Z", "event": "start", "pid": 42, "session": "sess-A", "mode": "json"},
            {"ts": "2026-12-01T10:05:00Z", "event": "auto_edit", "pid": 42, "path": "old.py"},
            {"ts": "2026-12-01T11:00:00Z", "event": "start", "pid": 42, "session": "sess-B", "mode": "json"},
            {"ts": "2026-12-01T11:02:00Z", "event": "file_op", "pid": 42, "op": "read", "path": "a.py"},
        ]
        cur_rows = [
            {"ts": "2026-12-02T14:01:00Z", "event": "sandbox_exit", "pid": 42, "id": "p32",
             "exit": 1, "seconds": 2.0, "note": f"leak {secret}"},
            {"ts": "2026-12-02T14:02:00Z", "event": "request", "pid": 99, "session": "sess-B",
             "model": "gpt-4o", "http": 200, "ms": 450},
        ]
        with open(self.cfg.audit.path + ".1", "w") as f:
            for r in old_rows:
                f.write(json.dumps(r) + "\n")
        with open(self.cfg.audit.path, "w") as f:
            for r in cur_rows:
                f.write(json.dumps(r) + "\n")

        # Session scope for sess-B excludes sess-A even though PID 42 was reused
        p1 = self.cfg.audit.page(session_id="sess-B", scope="session", limit=2, values=(secret,))
        self.assertEqual(p1["total"], 4)
        self.assertTrue(p1["has_more"])
        self.assertEqual([e["event"] for e in p1["entries"]], ["sandbox_exit", "request"])
        self.assertNotIn(secret, json.dumps(p1["entries"]))
        self.assertIn("[REDACTED endpoint key]", p1["entries"][0]["note"])
        # Load older page using before=oldest_ts
        p2 = self.cfg.audit.page(session_id="sess-B", scope="session", limit=2, before=p1["oldest_ts"],
                                 values=(secret,))
        self.assertFalse(p2["has_more"])
        self.assertEqual([e["event"] for e in p2["entries"]], ["start", "file_op"])
        self.assertTrue(all(e["session"] == "sess-B" for e in p2["entries"]))
        # All scope includes sess-A too
        all_p = self.cfg.audit.page(session_id="sess-B", scope="all", limit=20, values=(secret,))
        self.assertEqual(all_p["total"], 6)
        self.assertEqual(all_p["entries"][1]["session"], "sess-A")

    def test_json_audit_message_feature_and_validation(self):
        eng, _ = self.engine(self.proj)
        eng.audit.log("auto_edit", id="p1", path="web/server.py")
        inp = io.StringIO(
            json.dumps({"type": "audit", "scope": "session"}) + "\n"
            + json.dumps({"type": "audit", "scope": "all", "limit": 1}) + "\n"
            + json.dumps({"type": "audit", "scope": "bogus"}) + "\n"
        )
        out = io.StringIO()
        ui = G.JsonUI(inp=inp, out=out)
        eng.ui = ui
        G.run_json(eng, ui, None, ())
        events = [json.loads(ln) for ln in out.getvalue().splitlines() if ln.strip()]
        hello = next(e for e in events if e.get("type") == "hello")
        self.assertIn("audit_log", hello["features"])
        audits = [e for e in events if e.get("type") == "audit"]
        self.assertEqual(len(audits), 2)
        self.assertEqual(audits[0]["scope"], "session")
        self.assertTrue(any(e.get("event") == "auto_edit" for e in audits[0]["entries"]))
        self.assertEqual((audits[1]["scope"], len(audits[1]["entries"])), ("all", 1))
        errs = [e for e in events if e.get("type") == "error"]
        self.assertEqual(errs[0]["code"], "bad_message")

    def test_audit_pane_grouping_formatting_pairing_and_ipc(self):
        import audit_pane as AP
        import ipc as IPC
        entries = [
            {"ts": "2026-12-01T09:10:00Z", "event": "start", "pid": 1, "mode": "json",
             "endpoint": {"name": "e", "model": "m"}, "profile": "coder"},
            {"ts": "2026-12-02T14:02:00Z", "event": "auto_edit", "pid": 1, "id": "p31", "path": "web/server.py"},
            {"ts": "2026-12-02T14:03:00Z", "event": "sandbox_exit", "pid": 1, "id": "p32",
             "exit": 1, "seconds": 2.0, "command": {"sha256": "deadbeef" * 8, "len": 15}},
            {"ts": "2026-12-02T14:04:00Z", "event": "request", "pid": 1, "model": "gpt-4o",
             "http": 429, "error_kind": "rate_limited", "retries": 1},
        ]
        cards = {
            "p32": {"kind": "sandbox", "command": "pytest -q\x1b[2J", "reason": "run tests",
                    "output": "FAIL test_x\nline 2\nline 3\nline 4\nline 5\n"},
        }
        days = AP.group_timeline(entries)
        self.assertEqual(len(days), 2)
        self.assertGreater(days[0][0], days[1][0])             # newest day first
        latest_hkey, _, latest_items = days[0][1][0]
        summ = AP.hour_summary([e for _, e in latest_items])
        self.assertIn("3 entries", summ)
        self.assertIn("1 run", summ)
        self.assertIn("1 edit", summ)
        self.assertIn("1 request", summ)
        # One-line summaries
        l_edit, _ = AP.entry_line(entries[1], cards)
        self.assertIn("p31 edit web/server.py · auto", l_edit)
        l_run, _ = AP.entry_line(entries[2], cards)
        self.assertIn("p32 📦run exit 1 · 2.0 s", l_run)
        l_429, _ = AP.entry_line(entries[3], cards)
        self.assertIn("429 rate_limited", l_429)
        # In-place & full modal formatting with paired card + escaping
        compact = "\n".join(AP.format_entry(entries[2], cards, full=False))
        self.assertIn("pytest -q\\x1b[2J", compact)
        self.assertNotIn("\x1b", compact)
        self.assertIn("double-click or press v", compact)
        modal = "\n".join(AP.format_entry(entries[2], cards, full=True))
        self.assertIn("── output ──", modal)
        self.assertIn("line 5", modal)
        # Unpaired command shows hash + length note instead of raw JSON
        unpaired = "\n".join(AP.format_entry(entries[2], {}, full=False))
        self.assertIn("15 chars", unpaired)
        self.assertIn("deadbeef", unpaired)
        # build_rows expands hour and entry in place + shows load-older row
        rows = AP.build_rows(entries, {latest_hkey}, {latest_items[1][0]}, cards, 80, has_more=True)
        rendered = "\n".join("".join(t for t, _ in segs) for segs, _ in rows)
        self.assertIn("p32 📦run exit 1 · 2.0 s", rendered)
        self.assertIn("pytest -q", rendered)
        self.assertIn("Load older entries", rendered)
        # IPC role "audit" may only send audit_fetch
        self.assertEqual(IPC.ROLES["audit"], {"audit_fetch"})


if __name__ == "__main__":
    unittest.main()
