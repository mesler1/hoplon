#!/usr/bin/env python3
"""The sessions hoplon-tui is running here: what each records, and `hoplon-tui --list`.

The launcher records a session's name and folder as options on its own tmux server, which live exactly as long as it
does, and in its private folder the socket's name; the conversation pane keeps the profile, endpoint and state on
the server up to date. The finding is hoplon's (hoplon_core/leftovers.py, tui_running), as `hoplon --leftovers`
uses it.

Usage: running.py list | record SOCKET STATE_DIR SESSION FOLDER     (SESSION empty: nothing is saved)
Standard library only; Python 3.10 or newer.
"""

import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
STATES = {"starting": "starting", "idle": "idle", "busy": "busy", "waiting": "waiting for an answer",
          "exited": "exited"}


def encode(value):
    """A value as a tmux option keeps it: percent-encoded, so no '#' for tmux to expand, no ';' to end a command
    and no line break."""
    return urllib.parse.quote(os.fsencode(value), safe="/._-")


def start_dir(path):
    """path as a tmux start directory (-c, -d) that stands for itself: tmux expands one as a format, and takes a
    trailing ';' for the end of a command. Every run of '#' is doubled but one before '[', a style, which tmux
    leaves as it is."""
    path = re.sub(r"#+(?![#\[])", lambda m: m[0] * 2, path)
    return path[:-1] + "\\;" if path.endswith(";") else path


def set_options(values):
    """The tmux command that sets @hoplon_NAME on the server, for each NAME: value."""
    cmd = []
    for name, value in values.items():
        cmd += ([";"] if cmd else []) + ["set", "-s", f"@hoplon_{name}", encode(value)]
    return cmd


def record(sock, state_dir, session, folder):
    facts = {"session": session, "saved": "1" if session else "0", "folder": folder, "state_dir": state_dir}
    tmux = ["tmux", "-u", "-L", sock]
    path = subprocess.run([*tmux, "display-message", "-p", "#{socket_path}"], capture_output=True, check=True,
                          timeout=10).stdout.removesuffix(b"\n")
    subprocess.run([*tmux, *set_options({"record": "1", **facts})], check=True, timeout=10)
    fd = os.open(os.path.join(state_dir, "session"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        json.dump({**facts, "socket": sock, "socket_path": os.fsdecode(path)}, f)


def hoplon():
    """hoplon's bundle from this checkout, for its finding and escaping."""
    sys.dont_write_bytecode = True      # listing changes nothing
    loader = importlib.machinery.SourceFileLoader("hoplon_mod", os.path.join(os.path.dirname(HERE), "hoplon"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("hoplon_mod", loader))
    loader.exec_module(mod)
    return mod


def lines(G, items, tmux_dir):
    """What --list prints: for each session a line about it, then the command that attaches to it."""
    if not items:
        return ["No hoplon-tui session is running on this host."]
    out = []
    for it in sorted(items, key=lambda i: i.get("age", 0)):
        attach = G.tui_attach(it["socket"], tmux_dir)
        if it["hung"]:
            out.append(f"a tmux server that does not answer, at {G.tui_shown(it['socket'])}: nothing more is known")
        else:
            attached = "attached" if it["attached"] else "detached"
            age = G.human_age(it["age"]) + " old"
            folder = G.tui_shown(it["folder"])
            if it["recorded"]:
                name = G.tui_shown(it["session"], 80) if it["saved"] else "(not saved)"
                state = STATES.get(it["state"]) or G.tui_shown(it["state"], 40) or "state not recorded"
                out.append("  ".join([name, folder, f"profile {G.tui_shown(it['profile'], 80) or '(none)'}",
                                      f"endpoint {G.tui_shown(it['endpoint'], 80) or '(not known yet)'}",
                                      age, attached, state]))
            else:
                out.append("  ".join([folder, age, attached, "started by an older hoplon-tui: the conversation's "
                                      "name, profile, endpoint and state are not recorded"]))
        out.append(f"    {attach}" if attach else "    (its socket's path can't be typed here)")
    return out


def main(argv):
    if argv[:1] == ["record"] and len(argv) == 5:
        record(*argv[1:])
        return 0
    if argv != ["list"]:
        print("usage: running.py list | record SOCKET STATE_DIR SESSION FOLDER", file=sys.stderr)
        return 2
    G = hoplon()
    tmux_dir = G.tui_tmux_dir()
    sys.stdout.reconfigure(errors="backslashreplace")
    print("\n".join(lines(G, G.tui_running(G.tui_dirs(), tmux_dir), tmux_dir)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
