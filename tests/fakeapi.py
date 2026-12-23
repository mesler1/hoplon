"""A scripted OpenAI-compatible endpoint on loopback, for offline tests."""

import http.server
import json
import threading
import time


def reply(text):
    return {"content": text}


def call(name, **args):
    return {"tool_calls": [(name, args)]}


def calls(*pairs):
    return {"tool_calls": list(pairs)}


def fail(status=400, message="refused"):
    """A request the server answers with this error status, instead of a reply."""
    return {"status": status, "message": message}


def slow(turn, seconds, heartbeats=False):
    """turn, streamed with a pause of seconds after its first piece: time for a stop to come mid-reply. heartbeats:
    an SSE comment every 0.1 s through the pause, as servers send to keep a connection open."""
    return dict(turn, pause=seconds, heartbeats=heartbeats)


class FakeAPI:
    """Serves the scripted turns in order. Each turn is reply(...) or call(...)."""

    def __init__(self, turns, stream=True, usage=None, status=200, redirect=None, error_message="nope", models=None,
                 models_status=200):
        self.turns = list(turns)
        self.models = models if models is not None else [{"id": "fake-model"}]
        self.models_status = models_status
        self.requests = []
        self.stream = stream
        self.usage = usage
        self.status = status
        self.redirect = redirect
        self.error_message = error_message
        api = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                api.requests.append({"path": self.path, "headers": dict(self.headers)})
                self._json(api.models_status, {"object": "list", "data": api.models})

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(n))
                api.requests.append({"path": self.path, "headers": dict(self.headers), "body": body})
                if api.redirect:
                    self.send_response(307)
                    self.send_header("Location", api.redirect)
                    self.end_headers()
                    return
                if api.status != 200:
                    self._json(api.status, {"error": {"message": api.error_message}})
                    return
                turn = api.turns.pop(0) if api.turns else reply("(script exhausted)")
                if turn.get("status"):          # this one request fails (fail())
                    self._json(turn["status"], {"error": {"message": turn.get("message", "refused")}})
                    return
                if body.get("stream"):
                    self._sse(turn)
                else:
                    self._json(200, {"choices": [{"message": api._message(turn)}], "usage": api.usage})

            def _json(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _sse(self, turn):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()

                sent = [0]

                def send(obj):
                    self.wfile.write(b"data: " + json.dumps(obj).encode() + b"\n\n")
                    sent[0] += 1
                    if sent[0] == 1 and turn.get("pause"):
                        self.wfile.flush()
                        end = time.monotonic() + turn["pause"]
                        while turn.get("heartbeats") and time.monotonic() < end:
                            try:
                                self.wfile.write(b": keep-alive\n\n")
                                self.wfile.flush()
                            except OSError:
                                return
                            time.sleep(0.1)
                        time.sleep(max(0.0, end - time.monotonic()))

                text = turn.get("content") or ""
                for i in range(0, len(text), 7):
                    send({"choices": [{"index": 0, "delta": {"content": text[i:i + 7]}}]})
                for idx, (name, args) in enumerate(turn.get("tool_calls", [])):
                    raw = json.dumps(args)
                    send({"choices": [{"index": 0, "delta": {"tool_calls": [
                        {"index": idx, "id": f"call_{idx}", "type": "function",
                         "function": {"name": name, "arguments": raw[: len(raw) // 2]}}]}}]})
                    send({"choices": [{"index": 0, "delta": {"tool_calls": [
                        {"index": idx, "function": {"arguments": raw[len(raw) // 2:]}}]}}]})
                if api.usage:
                    send({"choices": [], "usage": api.usage})
                self.wfile.write(b"data: [DONE]\n\n")

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @staticmethod
    def _message(turn):
        msg = {"role": "assistant", "content": turn.get("content")}
        if turn.get("tool_calls"):
            msg["tool_calls"] = [{"id": f"call_{i}", "type": "function",
                                  "function": {"name": n, "arguments": json.dumps(a)}}
                                 for i, (n, a) in enumerate(turn["tool_calls"])]
        return msg

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.server.server_close()
