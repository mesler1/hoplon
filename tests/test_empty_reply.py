"""Regression tests for silent empty replies, truncated streams, invalid tool calls, and TUI feedback.

Run: python3 -m unittest tests.test_empty_reply
"""

import http.server
import io
import json
import os
import sys
import threading
import time
import types
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, "tui"))

from fakeapi import FakeAPI, call, reply  # noqa: E402
from test_hoplon import G, Proc, Tmp, bless_path, make_home  # noqa: E402
import conversation as C  # noqa: E402
import ipc  # noqa: E402
import prompt as P  # noqa: E402


def text_of(block, w=120):
    return "\n".join("".join(t for t, _ in line) for line in block.lines(w))


class RawServer:
    """Minimal loopback HTTP server that serves a sequence of custom raw responses."""

    def __init__(self, handler_fn):
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(n)
                handler_fn(self, body)

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/v1"
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.srv.shutdown()
        self.srv.server_close()


class TestClientStreamGuards(unittest.TestCase):
    def _client(self, url, stream=True):
        ep = G.Endpoint({"name": "t", "base_url": url, "model": "m", "params": {"stream": stream}}, "t.json")
        return G.Client(ep)

    def _sse_stream(self, lines):
        me = types.SimpleNamespace(_got=lambda line: None, _clean=G.Client._clean)
        return me, G.Client._stream(me, io.BytesIO(lines), lambda t: None)

    def test_truncated_stream_without_done_or_finish_reason_raises(self):
        raw = b'data: {"choices": [{"delta": {"content": "half"}}]}\n\n'
        me = types.SimpleNamespace(_got=lambda line: None, _clean=G.Client._clean)
        with self.assertRaises(G.HoplonError) as cm:
            G.Client._stream(me, io.BytesIO(raw), lambda t: None)
        self.assertEqual((cm.exception.code, cm.exception.kind), (G.EXIT_API, "api"))
        self.assertIn("before the reply finished", str(cm.exception))

    def test_stream_with_finish_reason_without_done_succeeds(self):
        raw = b'data: {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}\n\n'
        me, (msg, _) = self._sse_stream(raw)
        self.assertEqual(msg["content"], "ok")
        self.assertEqual(me.finish_reason, "stop")

    def test_malformed_tool_call_fields_dont_crash(self):
        """An index that isn't a number, an id that isn't a string, and arguments sent as an object: no TypeError.
        Object arguments are kept as JSON text; anything else that isn't an object becomes an invalid proposal."""
        raw = (b'data: {"choices":[{"delta":{"tool_calls":[{"index":[],"id":{"x":1},"function":{"name":"read_file",'
               b'"arguments":"{\\"path\\": \\"a\\"}"}}]}}]}\n\n'
               b'data: {"choices":[{"delta":{"tool_calls":[{"index":"2","function":{"arguments":""}}]},'
               b'"finish_reason":"tool_calls"}]}\n\n')
        _, (msg, _) = self._sse_stream(raw)
        self.assertEqual([(t["id"], t["function"]) for t in msg["tool_calls"]],
                         [("call_0", {"name": "read_file", "arguments": '{"path": "a"}'})])
        msg = G.Client._clean(None, [{"id": "a", "function": {"name": "read_file", "arguments": {"path": "a"}}},
                                     {"id": "b", "function": {"name": "read_file", "arguments": [1]}}])
        self.assertEqual([t["function"]["arguments"] for t in msg["tool_calls"]], ['{"path": "a"}', "[1]"])

    def test_arguments_streamed_as_an_object_stay_with_the_call(self):
        raw = (b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"a","function":{"name":"read_file",'
               b'"arguments":{"path":"\\u00e9.txt"}}}]},"finish_reason":"tool_calls"}]}\n\n')
        _, (msg, _) = self._sse_stream(raw)
        self.assertEqual(msg["tool_calls"][0]["function"]["arguments"], '{"path": "\u00e9.txt"}')

    def test_an_empty_object_before_arguments_sent_as_text_adds_nothing(self):
        raw = (b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"a","function":{"name":"read_file",'
               b'"arguments":{}}}]}}]}\n\n'
               b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"{\\"path\\": \\"a\\"}"}}]},'
               b'"finish_reason":"tool_calls"}]}\n\n')
        _, (msg, _) = self._sse_stream(raw)
        self.assertEqual(msg["tool_calls"][0]["function"]["arguments"], '{"path": "a"}')

    def test_empty_stream_body_raises(self):
        me = types.SimpleNamespace(_got=lambda line: None, _clean=G.Client._clean)
        with self.assertRaises(G.HoplonError) as cm:
            G.Client._stream(me, io.BytesIO(b""), lambda t: None)
        self.assertIn("without sending a reply", str(cm.exception))

    def test_non_sse_json_error_in_stream_raises(self):
        raw = b'{"error": {"message": "context exceeded"}}\n'
        me = types.SimpleNamespace(_got=lambda line: None, _clean=G.Client._clean)
        with self.assertRaises(G.HoplonError) as cm:
            G.Client._stream(me, io.BytesIO(raw), lambda t: None)
        self.assertIn("context exceeded", str(cm.exception))

    def test_stream_request_receiving_json_content_type_parses_or_errors(self):
        replies = [
            (200, "application/json", json.dumps({
                "choices": [{"message": {"role": "assistant", "content": "plain json"}, "finish_reason": "stop"}],
                "usage": {"completion_tokens": 2},
            }).encode()),
            (200, "application/json", json.dumps({"error": "rate limited"}).encode()),
        ]

        def handle(req, _body):
            code, ctype, data = replies.pop(0)
            req.send_response(code)
            req.send_header("Content-Type", ctype)
            req.send_header("Content-Length", str(len(data)))
            req.end_headers()
            req.wfile.write(data)

        with RawServer(handle) as srv:
            cl = self._client(srv.url, stream=True)
            msg, _ = cl.chat([{"role": "user", "content": "hi"}], None, lambda t: None)
            self.assertEqual(msg["content"], "plain json")
            self.assertEqual(cl.finish_reason, "stop")
            with self.assertRaises(G.HoplonError) as cm:
                cl.chat([{"role": "user", "content": "hi"}], None, lambda t: None)
            self.assertIn("rate limited", str(cm.exception))


class TestEmptyReplyAndInvalidToolFeedback(Tmp):
    def _run_raw_turn(self, sse_chunks):
        def handle(req, _body):
            req.send_response(200)
            req.send_header("Content-Type", "text/event-stream")
            req.end_headers()
            for chunk in sse_chunks:
                req.wfile.write(chunk)
            req.wfile.flush()

        with RawServer(handle) as srv:
            home, epath = make_home(self.tmp, srv.url)
            bless_path(home, epath)
            wd = self.path("wd")
            os.makedirs(wd, exist_ok=True)
            sess_name = "empty-test"
            g = Proc(home, wd, ["-e", "test", "-S", sess_name])
            g.until("hello")
            g.send({"type": "user", "text": "make a plan"})
            done = g.until("done", "error")
            events = list(g.events)
            g.close()
            sess_path = os.path.join(home, "sessions", f"{sess_name}.json")
            with open(sess_path) as f:
                sess = json.load(f)
            return done, events, sess

    def test_arguments_that_arent_text_make_an_invalid_proposal(self):
        """A reply that skipped Client._clean, as a resumed session's might: arguments that aren't text are refused as
        a proposal, not a TypeError that ends hoplon."""
        home, _ = make_home(self.tmp, "http://127.0.0.1:1/v1")
        cfg = G.Config(home)
        ep = G.Endpoint({"name": "t", "base_url": "http://127.0.0.1:1/v1", "model": "m"}, "t.json")
        eng = G.Engine(cfg, ep, G.Session(cfg), G.PlainUI(), client=object())
        for args in ({"path": "a"}, [1], 3):
            p = eng.make_proposal({"id": "c1", "function": {"name": "read_file", "arguments": args}})
            self.assertEqual((p.kind, p.error), ("invalid", "arguments were not a JSON object"))

    def test_thinking_only_length_limit_emits_notice_and_does_not_save_null_assistant(self):
        chunks = [
            b'data: {"choices": [{"index": 0, "delta": {"reasoning_content": "let me think..."}}]}\n\n',
            b'data: {"choices": [{"index": 0, "delta": {}, "finish_reason": "length"}]}\n\n',
            b'data: {"choices": [], "usage": {"prompt_tokens": 500, "completion_tokens": 100, "total_tokens": 600}}\n\n',
            b'data: [DONE]\n\n',
        ]
        done, events, sess = self._run_raw_turn(chunks)
        self.assertEqual(done["type"], "done")
        self.assertEqual(done["reason"], "empty")
        notices = [e["message"] for e in events if e["type"] == "notice"]
        self.assertTrue(any("empty reply" in m and "thinking" in m and "length" in m for m in notices), notices)
        # Bare content=None assistant message must not pollute session history
        self.assertEqual([m["role"] for m in sess["messages"]], ["user"])

    def test_empty_reply_content_filter_emits_notice(self):
        chunks = [
            b'data: {"choices": [{"index": 0, "delta": {}, "finish_reason": "content_filter"}]}\n\n',
            b'data: [DONE]\n\n',
        ]
        done, events, sess = self._run_raw_turn(chunks)
        self.assertEqual(done["reason"], "empty")
        notices = [e["message"] for e in events if e["type"] == "notice"]
        self.assertTrue(any("content_filter" in m for m in notices), notices)
        self.assertEqual([m["role"] for m in sess["messages"]], ["user"])

    def test_non_empty_truncated_reply_warns_length(self):
        chunks = [
            b'data: {"choices": [{"index": 0, "delta": {"content": "partial answer"}, "finish_reason": "length"}]}\n\n',
            b'data: [DONE]\n\n',
        ]
        done, events, sess = self._run_raw_turn(chunks)
        self.assertEqual(done["reason"], "reply")
        notices = [e["message"] for e in events if e["type"] == "notice"]
        self.assertTrue(any("finish_reason: length" in m for m in notices), notices)
        self.assertEqual(sess["messages"][-1], {"role": "assistant", "content": "partial answer"})

    def test_invalid_propose_plan_notifies_user_while_model_retries(self):
        turns = [
            call("propose_plan", goal="fix", steps=[{"kind": "delete", "path": "a.txt", "why": "bad kind"}]),
            reply("sorry, let me explain instead"),
        ]
        with FakeAPI(turns) as api:
            home, epath = make_home(self.tmp, api.url)
            bless_path(home, epath)
            wd = self.path("wd")
            os.makedirs(wd, exist_ok=True)
            g = Proc(home, wd, ["-e", "test"])
            g.until("hello")
            g.send({"type": "user", "text": "create a plan"})
            done = g.until("done")
            notices = [e["message"] for e in g.events if e["type"] == "notice"]
            g.close()
        self.assertEqual(done["reason"], "reply")
        self.assertTrue(any("rejected invalid propose_plan call" in m for m in notices), notices)


class TestTuiEmptyReplyAndBusyGuards(unittest.TestCase):
    def test_done_reply_without_output_shows_warning_note(self):
        m = C.Model()
        m.handle({"type": "hello", "endpoint": {}})
        m.submit("hello?")
        m.handle({"type": "done", "reason": "reply", "context": {"used": 10, "limit": 100}})
        self.assertFalse(m.busy)
        self.assertIn("returned no reply", text_of(m.blocks[-1]))

    def test_done_empty_after_notice_does_not_duplicate_warning(self):
        m = C.Model()
        m.handle({"type": "hello", "endpoint": {}})
        m.submit("hello?")
        m.handle({"type": "notice", "message": "the model returned an empty reply: finish_reason: length"})
        m.handle({"type": "done", "reason": "empty", "context": {"used": 10, "limit": 100}})
        notes = [text_of(b) for b in m.blocks if isinstance(b, C.Note)]
        self.assertEqual(len(notes), 1)
        self.assertIn("finish_reason: length", notes[0])

    def test_turn_error_with_exchanges_always_clears_busy_and_pending(self):
        m = C.Model()
        m.handle({"type": "hello", "endpoint": {}})
        m.submit("first")
        m.submit("second")
        self.assertEqual(len(m.queued), 1)
        m.handle({"type": "proposal", "id": "p1", "kind": "read", "path": "a.txt", "digest": "d1"})
        self.assertEqual(len(m.pending), 1)
        # Turn-ending error from run_json carries "exchanges" even if None
        m.handle({"type": "error", "code": "api", "message": "boom", "exchanges": None})
        self.assertEqual(m.pending, [])
        # Queued second message was immediately dispatched
        self.assertEqual(m.outbox[-1], {"type": "user", "text": "second"})
        self.assertTrue(m.busy)

    def test_waiting_timer_shown_while_busy_before_first_token(self):
        m = C.Model()
        m.submit("hi")
        m.busy_since = time.monotonic() - 12
        app = C.App.__new__(C.App)
        app.m = m
        app.ed = C.Editor()
        app.shell = None
        app.ask_obj = None
        app.ask_serial = 0
        app.plan_review = None
        _, _, hints = app.bottom(100)
        self.assertIn("waiting for the model · 12s", hints)
        pv = app.prompt_view()
        self.assertEqual(pv["doing"], "waiting for the model · 12s")

    def test_oversized_prompt_message_warns_without_sending(self):
        sent = []
        p = P.Prompt.__new__(P.Prompt)
        p.ed = C.Editor()
        p.ed.text = "x" * (ipc.MAX_LINE + 10)
        p.ed.pos = len(p.ed.text)
        p.view = {"mode": "input"}
        p.paste = None
        p.ctrl_c = 0.0
        p.asked_at = 0.0
        p.flash = ""
        p.flash_until = 0.0
        p.link = types.SimpleNamespace(send=lambda m: sent.append(m) or True)
        p.key("\n")
        self.assertEqual(sent, [])
        self.assertEqual(len(p.ed.text), ipc.MAX_LINE + 10)
        self.assertIn("too large", p.flash)


if __name__ == "__main__":
    unittest.main()
