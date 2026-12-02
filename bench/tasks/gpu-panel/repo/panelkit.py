"""A stand-in for hoplon-tui's panelkit, with the same API (PANELS.md), so a panel can be written and tried here.

hoplon-tui puts the real panelkit on a panel's PYTHONPATH and runs the panel in a pane of its own. This one has no
hoplon-tui to connect to: run(panel) prints the rows lines() draws, cut to $COLUMNS cells (36 if unset), and returns 0.
So `python3 gpu/gpu.py` (with PYTHONPATH=.) shows what the pane would. Don't change this file.
"""

import curses
import os
import sys
import unicodedata

QUIET, ACCENT, WAITING, GOOD, RISK = "quiet", "accent", "waiting", "good", "risk"
MAX_FUNCTIONS = 16
MAX_TEXT = 65536


def clean(text):
    """Text as it is drawn: tabs become spaces, control characters visible escapes."""
    out = []
    for ch in str(text):
        o = ord(ch)
        if ch == "\n":
            out.append(ch)
        elif ch == "\t":
            out.append("    ")
        elif o < 0x20 or 0x7F <= o < 0xA0 or unicodedata.category(ch) in ("Cf", "Cs", "Co", "Cn", "Zl", "Zp"):
            out.append(f"\\x{o:02x}" if o < 0x100 else f"\\u{o:04x}")
        else:
            out.append(ch)
    return "".join(out)


def cells(ch):
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def width(s):
    """How many terminal cells s takes."""
    return sum(cells(c) for c in s)


def fit(s, w):
    """s cut to w cells, with … when something was dropped."""
    if width(s) <= w:
        return s
    out, n = [], 0
    for c in s:
        if n + cells(c) > max(w - 1, 1) and out:
            break
        out.append(c)
        n += cells(c)
    return "".join(out) + "…"


class Panel:
    """Subclass it: lines() is what you see, key() what a key does, tick() about five times a second."""

    def __init__(self, name=None):
        self.name = name or os.environ.get("HOPLON_TUI_PANEL", "")
        self.functions = {}        # name -> (declaration, handler)
        self.msg = ""              # the bottom line, until the next key
        self.hint = "q leaves"
        self.link = None
        self.done = False
        self.offered = None        # the last context()
        self.unlocked = False
        self.height = 24           # the rows lines() has before it scrolls

    def lines(self, w):
        """The rows to draw, top first: each a string or a list of (text, style) segments. w is the pane's width."""
        return []

    def key(self, k):
        """A key (a str, or one of curses' KEY_ numbers). Return False to leave the panel."""
        return k not in ("q", "Q")

    def click(self, row):
        """A click on a row of lines()."""

    def copy_text(self, row, rendered_row=None):
        """Text to copy on right-click (default: the rendered row's plain text, stripped)."""
        if rendered_row is None:
            return ""
        raw = rendered_row if isinstance(rendered_row, str) else "".join(str(t) for t, _ in rendered_row)
        return clean(raw).strip()

    def copy(self, text):
        """Copy text to tmux's buffer and the clipboard (here: sets msg)."""
        text = str(text or "")
        if not text:
            return False
        self.msg = f"copied: {clean(text.splitlines()[0])[:48]}"
        return True

    def update(self, msg):
        """A message from hoplon-tui other than a call."""

    def tick(self):
        """About five times a second: watch a file, refresh a count."""

    def offer(self, name, description, handler, parameters=None, changes=False):
        """handler(args) -> the answer, a string. changes: it changes something, so the model's call asks you first."""
        self.functions[name] = ({"name": name, "description": description,
                                 "parameters": parameters or {"type": "object", "properties": {}},
                                 "changes": bool(changes)}, handler)

    def context(self, text):
        """What the model may read while the panel is unlocked. Replaces the last."""
        self.offered = str(text)[:MAX_TEXT]

    def call(self, function, args):
        decl = self.functions.get(function)
        if decl is None:
            raise LookupError(f"no function {function}")
        return decl[1](args)

    def ask(self, prompt, length=200):
        """A line you type at the bottom of the pane; returns it ("" here, with no one to type)."""
        return ""

    def insert(self, text):
        """Put text in the conversation's input box (here: printed)."""
        print(f"[insert] {text}")

    def attach(self, label, text):
        """Offer text for your next message (here: printed)."""
        print(f"[attach {label}] {text}")


class List:
    """A list you move through with the arrow keys, kept in view: rows(h) gives the visible items and which is chosen."""

    def __init__(self, items=()):
        self.items, self.sel, self.top = list(items), 0, 0

    def set(self, items):
        self.items = list(items)
        self.sel = min(self.sel, max(len(self.items) - 1, 0))

    def chosen(self):
        return self.items[self.sel] if self.items else None

    def key(self, k, h=10):
        n = len(self.items)
        step = {curses.KEY_UP: -1, curses.KEY_DOWN: 1, "k": -1, "j": 1, curses.KEY_PPAGE: -h, curses.KEY_NPAGE: h,
                curses.KEY_HOME: -n, curses.KEY_END: n}.get(k)
        if step is None or not n:
            return False
        self.sel = max(0, min(n - 1, self.sel + step))
        return True

    def rows(self, h):
        h = max(h, 1)
        self.top = min(max(self.top, self.sel - h + 1), self.sel)
        return [(i, self.items[i], i == self.sel) for i in range(self.top, min(self.top + h, len(self.items)))]


def text_of(row):
    return clean(row) if isinstance(row, str) else "".join(clean(t) for t, _ in row)


def run(panel):
    """Here: print what the pane would show, cut to $COLUMNS cells, and what the panel offers the model."""
    w = int(os.environ.get("COLUMNS") or 36)
    panel.tick()
    for row in panel.lines(w):
        print(fit(text_of(row), w))
    for decl, _ in panel.functions.values():
        print(f"[offers {decl['name']}{' (asks you)' if decl['changes'] else ''}] {decl['description']}",
              file=sys.stderr)
    if panel.offered is not None:
        print(f"[context] {panel.offered}", file=sys.stderr)
    return 0
