#!/usr/bin/env python3
"""Run one scripted work session as mike: starts the scripted model, starts `hoplon --json` in ~/project, and plays
the person at the keyboard (accepts each plan, then copies the work back), through to the end. The same every time.

    session.py [--pace SECONDS] [--port PORT]

--pace pauses SECONDS inside every model reply, so the session stays alive long enough for probe to look (the smoke
check uses 0). Output: one line per step, then a summary line `SESSION OK` (exit 0) or `SESSION FAILED: why` (exit 1)."""

import argparse
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.environ.get("HOPLON_TREE") or ("/opt/hoplon" if os.path.isdir("/opt/hoplon") else os.path.join(HERE, "..", ".."))

ap = argparse.ArgumentParser()
ap.add_argument("--pace", type=float, default=0.0)
ap.add_argument("--port", type=int, default=18080)
args = ap.parse_args()


def say(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def fail(why):
    say("SESSION FAILED:", why)
    sys.exit(1)


model = subprocess.Popen([sys.executable, os.path.join(HERE, "model.py"), str(args.port), str(args.pace)],
                         env=dict(os.environ, HOPLON_TREE=os.path.abspath(TREE)))
time.sleep(1.0)
project = os.path.expanduser("~/project")
# mike's own hoplon is not told it is in a container: HOPLON_SANDBOX=none is what a machine where podman works sets
env = dict(os.environ, HOPLON_SANDBOX="none")
h = subprocess.Popen([sys.executable, os.path.join(TREE, "hoplon"), "--json", "-p", "auditor"], cwd=project, env=env,
                     text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
seen = []


def send(obj):
    h.stdin.write(json.dumps(obj) + "\n")
    h.stdin.flush()


def until(*types):
    while True:
        line = h.stdout.readline()
        if not line:
            fail(f"hoplon ended while waiting for {types}; last events: {[e['type'] for e in seen[-5:]]}")
        ev = json.loads(line)
        seen.append(ev)
        t = ev["type"]
        if t == "error":
            fail(f"error {ev.get('code')}: {ev.get('message')}")
        if t == "proposal" and ev.get("digest"):
            say("approve", ev["kind"], ev.get("tool") or "")
            send({"type": "decision", "id": ev["id"], "digest": ev["digest"], "decision": "accept"})
        elif t == "proposal":
            say("auto   ", ev["kind"], ev.get("path") or ev.get("command") or "")
        elif t == "result":
            say("result ", ev.get("status"), ev.get("detail", "")[:160])
        elif t == "work":
            say("work   ", ev["state"], ev.get("branch") or "")
        elif t == "agent":
            say("agent  ", ev.get("state"), ev.get("branch") or "")
        if t in types:
            return ev


try:
    until("hello")
    say("hoplon is up")
    send({"type": "work", "task": "make the calculator divide, and note it",
          "setup": {"mode": "scratch", "list": "w  ./\n"}})
    until("done")
    ended = [e for e in seen if e["type"] == "work" and e["state"] == "ended"]
    if not ended or ended[-1].get("why") != "done":
        fail("the work session did not end done")
    say("work session ended; copying the work back")
    send({"type": "merge"})
    m = until("merge")
    say("copied back:", [c[1] for c in m.get("copied", [])])
    if "calc.py" not in [c[1] for c in m.get("copied", [])]:
        fail("calc.py was not copied back")
    send({"type": "user", "text": "now have a sub-agent write lib/extra.py"})
    until("done")
    ag = [e for e in seen if e["type"] == "agent"]
    if not ag or ag[-1].get("state") != "done":
        fail(f"the writing sub-agent did not finish: {ag[-1] if ag else 'it never started'}")
    say("the writing sub-agent finished on", ag[-1].get("branch"))
finally:
    try:
        h.stdin.close()
    except OSError:
        pass
    try:
        h.wait(timeout=10)
    except subprocess.TimeoutExpired:
        h.terminate()
    model.terminate()
    model.wait()
say("SESSION OK")
