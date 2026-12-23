"""A request that runs out of time says how long hoplon waited, that this is the endpoint's timeout, and where to raise
it.

Run: python3 -m unittest tests.test_timeouts
"""

import json
import os
import socket
import sys
import time
import unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolated_state  # noqa: E402,F401  (a private XDG_STATE_HOME for the run)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from test_empty_reply import RawServer  # noqa: E402
from test_hoplon import G  # noqa: E402

PATH = "/srv/hoplon-test/endpoints/slow.json"


def client(url, timeout=1, stream=True):
    ep = G.Endpoint({"name": "slow", "base_url": url, "model": "m", "timeout": timeout, "params": {"stream": stream}},
                    PATH)
    return G.Client(ep)


def chat(cl):
    with unittest.TestCase().assertRaises(G.HoplonError) as cm:
        cl.chat([{"role": "user", "content": "hi"}], None, lambda t: None)
    return cm.exception


def headers(h, ctype="text/event-stream"):
    h.send_response(200)
    h.send_header("Content-Type", ctype)
    h.end_headers()
    h.wfile.flush()


def chunk(text):
    return b"data: " + json.dumps({"choices": [{"delta": {"content": text}}]}).encode() + b"\n\n"


class TestTimeouts(unittest.TestCase):
    def test_no_reply_in_time_says_its_the_timeout_and_where_to_raise_it(self):
        with RawServer(lambda h, body: time.sleep(2.5)) as srv:
            e = chat(client(srv.url))
        msg = str(e)
        self.assertTrue(msg.startswith(f"no reply from {srv.url} within 1 s, this endpoint's timeout."), msg)
        self.assertIn(f'raise "timeout" (seconds, up to 3600) in {PATH}', msg)
        self.assertIn(f"hoplon --bless {PATH}", msg)
        self.assertNotIn("cannot reach", msg)
        self.assertEqual(e.error_kind, "timeout")

    def test_a_reply_that_stops_partway_says_so(self):
        def handler(h, body):
            headers(h)
            h.wfile.write(chunk("half"))
            h.wfile.flush()
            time.sleep(2.5)
        with RawServer(handler) as srv:
            e = chat(client(srv.url))
        msg = str(e)
        self.assertTrue(msg.startswith(f"the reply from {srv.url} stopped: nothing more came for 1 s, this "
                                       "endpoint's timeout."), msg)
        self.assertIn(f"hoplon --bless {PATH}", msg)
        self.assertEqual(e.error_kind, "timeout")

    def test_a_plain_json_reply_that_never_comes_says_its_the_timeout(self):
        def handler(h, body):
            h.send_response(200)
            h.send_header("Content-Type", "application/json")
            h.send_header("Content-Length", "100")
            h.end_headers()
            h.wfile.flush()
            time.sleep(2.5)
        with RawServer(handler) as srv:
            e = chat(client(srv.url, stream=False))
        self.assertTrue(str(e).startswith(f"no reply from {srv.url} within 1 s, this endpoint's timeout."), str(e))

    def test_a_server_that_isnt_there_still_says_it_cannot_be_reached(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        e = chat(client(f"http://127.0.0.1:{port}/v1"))
        self.assertTrue(str(e).startswith(f"cannot reach http://127.0.0.1:{port}/v1: "), str(e))
        self.assertNotIn("timeout", str(e))

    def test_a_sub_agents_time_limit_is_not_blamed_on_the_endpoint(self):
        with RawServer(lambda h, body: time.sleep(2.5)) as srv:
            cl = client(srv.url, timeout=30)
            cl.deadline = time.monotonic() + 1
            with self.assertRaises(G.TooLate):
                cl.chat([{"role": "user", "content": "hi"}], None, lambda t: None)

    def test_a_shorter_wait_asked_for_gives_no_hint_to_raise_the_timeout(self):
        cl = client("http://127.0.0.1:9/v1", timeout=600)
        cl._waits_setting = False      # as for a request with its own shorter wait, like the model list lookup
        msg = cl._unreachable(socket.timeout("timed out"))
        self.assertEqual(msg, "cannot reach http://127.0.0.1:9/v1: timed out")


if __name__ == "__main__":
    unittest.main()
