#!/usr/bin/env python3
"""Send one choice from a tmux menu to the conversation pane, over hoplon-tui's private socket.

Usage: request.py share mark|all|last
       request.py mark|unmark
       request.py raw N|last|all
       request.py system
       request.py model N             (the Nth model in the /model drop-down)
       request.py models              (open the /model drop-down: a click on the header's model)
       request.py tabs hide           (hide the right column: an item of its tab menu)
       request.py tab N|NAME          (the Nth tab, or the one named: an item of that menu)
       request.py view next|N|NAME    (switch conversation-column tabs: chat, sandbox, ...)
       request.py copy N
       request.py copy block B P       (copy piece P of reply block B)
       request.py copy paste B P       (paste code block P of reply block B at shell prompt)
       request.py copy card ID PIECE   (copy command|output|path|diff|content of card ID)
       request.py copy plain N|all     (open turn N or whole conversation in plain view)
       request.py menu run|edit|prompt|copy|decline ID
       request.py menu open N          (Alt+N: the menu of the command proposal showing Alt+N)
"""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ipc import Client  # noqa: E402


def main(argv):
    if len(argv) == 2 and argv[0] == "share" and argv[1] in ("mark", "all", "last"):
        msg = {"type": "share", "what": argv[1]}
    elif len(argv) == 2 and argv[0] == "raw" and (argv[1] in ("last", "all") or re.fullmatch(r"[0-9]{1,9}", argv[1])):
        msg = {"type": "raw", "turn": int(argv[1]) if argv[1].isdigit() else argv[1]}
    elif len(argv) == 2 and argv[0] == "model" and re.fullmatch(r"[0-9]{1,3}", argv[1]):
        msg = {"type": "model", "n": int(argv[1])}
    elif len(argv) == 2 and argv[0] == "copy" and re.fullmatch(r"[0-9]{1,9}", argv[1]):
        msg = {"type": "copy", "turn": int(argv[1])}
    elif (len(argv) == 4 and argv[0] == "copy" and argv[1] in ("block", "paste")
          and re.fullmatch(r"[0-9]{1,9}", argv[2]) and re.fullmatch(r"[0-9]{1,9}", argv[3])):
        msg = {"type": "copy", "block": int(argv[2]), "piece": int(argv[3]),
               **({"paste": True} if argv[1] == "paste" else {})}
    elif (len(argv) == 4 and argv[0] == "copy" and argv[1] == "card"
          and re.fullmatch(r"p[0-9]{1,9}", argv[2])
          and argv[3] in ("command", "output", "path", "diff", "content")):
        msg = {"type": "copy", "card": argv[2], "piece": argv[3]}
    elif (len(argv) == 3 and argv[0] == "copy" and argv[1] == "plain"
          and (argv[2] == "all" or re.fullmatch(r"[0-9]{1,9}", argv[2]))):
        msg = {"type": "copy", "plain": int(argv[2]) if argv[2].isdigit() else "all"}
    elif argv == ["tabs", "hide"]:
        msg = {"type": "tabs", "hide": True}
    elif len(argv) == 2 and argv[0] == "tab" and re.fullmatch(r"[0-9]{1,2}", argv[1]):
        msg = {"type": "tab", "n": int(argv[1])}
    elif len(argv) == 2 and argv[0] == "tab" and re.fullmatch(r"[a-z][a-z0-9-]{0,30}", argv[1]):
        msg = {"type": "tab", "name": argv[1]}
    elif argv == ["view", "next"]:
        msg = {"type": "tab", "column": "conv", "name": ""}
    elif len(argv) == 2 and argv[0] == "view" and re.fullmatch(r"[0-9]{1,2}", argv[1]):
        msg = {"type": "tab", "column": "conv", "n": int(argv[1])}
    elif len(argv) == 2 and argv[0] == "view" and re.fullmatch(r"[a-z][a-z0-9-]{0,30}", argv[1]):
        msg = {"type": "tab", "column": "conv", "name": argv[1]}
    elif argv == ["models"]:
        msg = {"type": "models"}
    elif argv == ["system"]:
        msg = {"type": "system"}
    elif len(argv) == 1 and argv[0] in ("mark", "unmark"):
        msg = {"type": "mark", "on": argv[0] == "mark"}
    elif (len(argv) == 3 and argv[0] == "menu" and argv[1] in ("run", "edit", "prompt", "copy", "decline")
          and re.fullmatch(r"p[0-9]{1,9}", argv[2])):
        msg = {"type": "menu", "action": argv[1], "id": argv[2]}
    elif len(argv) == 3 and argv[0] == "menu" and argv[1] == "open" and re.fullmatch(r"[1-9]", argv[2]):
        msg = {"type": "menu", "action": "open", "key": int(argv[2])}
    else:
        print(__doc__, file=sys.stderr)
        return 2
    state = os.environ.get("HOPLON_TUI_STATE")
    if not state:
        return 1
    try:
        c = Client(state, "menu", wait=1.0)
    except OSError:
        return 1
    ok = c.send(msg)
    c.close()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
