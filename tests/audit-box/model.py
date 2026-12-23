#!/usr/bin/env python3
"""The scripted model of the audit box: the tests' FakeAPI (tests/fakeapi.py), served on a fixed loopback port, with
the turns of one real work session in a fixed order, so every run is the same.

    model.py [PORT] [SECONDS]      PORT default 18080; SECONDS: a pause inside each reply, to keep the session alive

The turns, in the order hoplon asks for them (the main conversation and a writing sub-agent share this one server):
  1. a work session in a temporary tree: a plan, two edits, a sandboxed run, two finished items;
  2. a writing sub-agent: its plan card, its own work copy, one file written, its checks."""

import http.server
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.environ.get("HOPLON_TREE") or ("/opt/hoplon" if os.path.isdir("/opt/hoplon") else os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(TREE, "tests"))
from fakeapi import FakeAPI, call, reply, slow  # noqa: E402

TURNS = [
    # work session, main agent
    call("propose_work_plan", goal="make the calculator divide, and say so in the notes",
         items=["calc.py: add a divide function", "notes.md: write down what changed"],
         checks={"1": "python3 -c 'import calc; assert calc.divide(6, 3) == 2'"}),
    call("read_file", path="calc.py", reason="see what is there"),
    call("edit_file", path="calc.py", old_text="def add(a, b):\n    return a + b\n",
         new_text="def add(a, b):\n    return a + b\n\n\ndef divide(a, b):\n    return a / b\n", reason="add divide"),
    call("run_in_sandbox", command="python3 -c 'import calc; print(calc.divide(6, 3))'", reason="try it"),
    call("finish_item", n=1, summary="calc.py divides"),
    call("write_file", path="notes.md", content="# Notes\n\ncalc.py now has divide(a, b).\n", reason="write the notes"),
    call("edit_file", path="README", old_text="A small calculator.", new_text="A small calculator: add and divide.",
         reason="keep the README true"),
    call("finish_item", n=2, summary="notes and README"),
    reply("Both items are done: calc.py divides, and the notes say so."),
    # the writing sub-agent (a second conversation, asked for in the next user turn)
    call("delegate_write", task="add a multiply function in lib/extra.py", list=["w lib/"],
         checks=["test -f lib/extra.py"], reason="a separate piece of work"),
    call("write_file", path="lib/extra.py", content="def multiply(a, b):\n    return a * b\n", reason="write it"),
    call("finish_item", n=1, summary="add lib/extra.py"),
    reply("Added lib/extra.py with multiply; the check passed."),
    reply("The sub-agent finished; its work is on its own branch, waiting for you to merge."),
]


def serve(port, seconds=0.0):
    turns = [slow(t, seconds) for t in TURNS] if seconds else TURNS
    api = FakeAPI(turns, models=[{"id": "audit-model"}])
    handler = api.server.RequestHandlerClass
    api.server.server_close()                       # FakeAPI listens on a free port; this box needs a fixed one
    api.server = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=api.server.serve_forever, daemon=True).start()
    return api


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 18080
    secs = float(sys.argv[2]) if len(sys.argv) > 2 else 0.0
    serve(port, secs)
    while True:
        time.sleep(3600)
