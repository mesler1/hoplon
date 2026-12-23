"""Helpers for your own hoplon-tui panels (docs/panels.md). A panel is a program that draws itself in a tmux pane of its
own, beside the conversation; this module does the parts every panel needs, so a panel is mostly what it shows.

    import panelkit as pk

    class Todo(pk.Panel):
        def lines(self, w):                       # what to draw: strings, or lists of (text, style) segments
            return ["Todo", *self.items]

        def key(self, k):                         # a key you pressed in the pane
            ...

    p = Todo("todo")
    p.offer("list", "The todo list, one item per line", lambda args: "\\n".join(p.items))
    p.offer("add", "Add an item", add, {"type": "object", "properties": {"text": {"type": "string"}}},
            changes=True)
    pk.run(p)

What the panel shows and does is yours: you always have full access to it in its pane. The model reaches nothing of it
unless you unlock the panel (/panel NAME unlock), and then only what you offer: the text you set with context(), and the
functions you offered. A function offered with changes=True asks you on its card each time the model calls it. hoplon
masks secrets in what the model gets back, but not in what you draw: escaping is the panel's job, and lines() output is
cleaned and cut to the pane's width here (clean, fit and width are here for your own use too).

Standard library only; Python 3.10 or newer. hoplon-tui starts the panel with its own directory on PYTHONPATH.
"""

import curses
import json
import locale
import os
import queue
import subprocess
import sys

from conversation import A, D, Q, R, W, clean, fit, width   # noqa: F401  (re-exported for panels)
from ipc import Client

QUIET, ACCENT, WAITING, GOOD, RISK = Q, A, W, D, R
MAX_FUNCTIONS = 16
MAX_TEXT = 65536           # characters of context, or of one answer to the model


class Panel:
    """Subclass it: lines() is what you see, key() what a key does. call() answers the model's calls of offered
    functions; the default runs the handler offer() was given."""

    def __init__(self, name=None):
        self.name = name or os.environ.get("HOPLON_TUI_PANEL", "")
        self.functions = {}        # name -> (declaration, handler)
        self.msg = ""              # the bottom line, until the next key; the hint when empty
        self.hint = "q leaves"
        self.link = None
        self.done = False
        self.offered = None        # the last context(), sent again when the panel connects
        self.unlocked = False
        self.height = 24           # the rows lines() has before it scrolls: a List fits rows(self.height - header)

    # -- what you see

    def lines(self, w):
        """The rows to draw, top first: each a string or a list of (text, style) segments. w is the pane's width.
        More rows than self.height scroll (the wheel, PgUp, PgDn, Home, End); a List that fits rows(self.height - n)
        keeps its chosen row in view itself, and then takes PgUp and PgDn."""
        return []

    def key(self, k):
        """A key (a str, or one of curses' KEY_ numbers). Return False to leave the panel."""
        return k not in ("q", "Q")

    def click(self, row):
        """A click on a row of lines() (counted from the first, however far it is scrolled)."""

    def copy_text(self, row, rendered_row=None):
        """Text to copy when the user right-clicks row (default: the rendered row's plain text, stripped).
        A panel may override this to return a specific field such as a node name or job id."""
        if rendered_row is None:
            return ""
        raw = rendered_row if isinstance(rendered_row, str) else "".join(str(t) for t, _ in rendered_row)
        return clean(raw).strip()

    def copy(self, text):
        """Copy text to tmux's buffer and the clipboard (OSC 52 where allowed), and show a note."""
        text = str(text or "")
        if not text:
            return False
        if os.environ.get("TMUX"):
            try:
                # On stdin: any user on this host can list a program's arguments.
                subprocess.run(["tmux", "load-buffer", "-w", "-b", "hoplon-copy", "-"], input=text,
                               capture_output=True, encoding="utf-8", errors="surrogateescape", timeout=5)
            except (OSError, subprocess.SubprocessError):
                pass
        n = text.rstrip("\n").count("\n") + 1
        preview = clean(text.splitlines()[0])[:48]
        self.msg = f"copied ({n} line{'s' if n != 1 else ''}): {preview}"
        return True

    def update(self, msg):
        """A message from hoplon-tui other than a call (for example "refused")."""

    def tick(self):
        """About five times a second: watch a file, refresh a count."""

    # -- what you offer the model, once you unlock the panel

    def offer(self, name, description, handler, parameters=None, changes=False):
        """handler(args) -> the answer, a string. changes: it changes something, so the model's call asks you first."""
        self.functions[name] = ({"name": name, "description": description,
                                 "parameters": parameters or {"type": "object", "properties": {}},
                                 "changes": bool(changes)}, handler)
        if self.link:
            self.declare()

    def context(self, text):
        """What the model may read while the panel is unlocked (the panel_NAME_context tool). Replaces the last."""
        self.offered = str(text)[:MAX_TEXT]
        if self.link:
            self.link.send({"type": "context", "text": self.offered})

    def call(self, function, args):
        decl = self.functions.get(function)
        if decl is None:
            raise LookupError(f"no function {function}")
        return decl[1](args)

    def insert(self, text):
        """Put text in the conversation's input box, where you see it before anything is sent."""
        return self.link.send({"type": "insert", "text": str(text)[:MAX_TEXT]})

    def attach(self, label, text):
        """Offer text for your next message; it opens in your editor first."""
        return self.link.send({"type": "attach", "label": str(label)[:80], "text": str(text)[:MAX_TEXT]})

    # -- the socket

    def connect(self, state=None):
        self.link = Client(state or os.environ.get("HOPLON_TUI_STATE", ""), f"panel:{self.name}")
        self.declare()
        if self.offered is not None:
            self.link.send({"type": "context", "text": self.offered})

    def declare(self):
        self.link.send({"type": "functions", "functions": [d for d, _ in list(self.functions.values())[:MAX_FUNCTIONS]]})

    def handle(self, msg):
        """One message from hoplon-tui. A call gets its answer; an error in the handler is the answer."""
        if msg.get("type") == "lock":
            self.unlocked = bool(msg.get("unlocked"))
            self.update(msg)
            return
        if msg.get("type") != "call":
            self.update(msg)
            return
        args = msg.get("args") if isinstance(msg.get("args"), dict) else {}
        try:
            out, ok = self.call(msg.get("function"), args), True
        except Exception as e:                 # the model gets the error, the panel keeps running
            out, ok = f"{type(e).__name__}: {e}", False
        self.link.send({"type": "result", "id": msg.get("id"), "ok": ok,
                        "output": (out if isinstance(out, str) else json.dumps(out, default=str))[:MAX_TEXT]})

    def pump(self):
        while True:
            try:
                msg = self.link.inbox.get_nowait()
            except queue.Empty:
                return
            if msg is None:
                self.msg, self.done = "the conversation has ended", True
                return
            if isinstance(msg, dict):
                self.handle(msg)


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
        """Up, Down, PgUp, PgDn, Home, End; True if it took the key."""
        n = len(self.items)
        step = {curses.KEY_UP: -1, curses.KEY_DOWN: 1, "k": -1, "j": 1, curses.KEY_PPAGE: -h, curses.KEY_NPAGE: h,
                curses.KEY_HOME: -n, curses.KEY_END: n}.get(k)
        if step is None or not n:
            return False
        self.sel = max(0, min(n - 1, self.sel + step))
        return True

    def rows(self, h):
        """[(index, item, chosen)] for h rows, scrolled so the chosen one shows."""
        h = max(h, 1)
        self.top = min(max(self.top, self.sel - h + 1), self.sel)
        return [(i, self.items[i], i == self.sel) for i in range(self.top, min(self.top + h, len(self.items)))]


WHEEL_UP = getattr(curses, "BUTTON4_PRESSED", 0)
WHEEL_DOWN = getattr(curses, "BUTTON5_PRESSED", 0)
WHEEL_STEP = 3
SCROLL_KEYS = (curses.KEY_PPAGE, curses.KEY_NPAGE, curses.KEY_HOME, curses.KEY_END)


class Scroll:
    """Which rows of a view taller than its pane show. The wheel, PgUp, PgDn, Home and End move it; show(row) brings
    one row into view (the chosen one, after the arrow keys). Rows above and below are counted in hint()."""

    def __init__(self):
        self.top, self.n, self.h = 0, 0, 1

    def window(self, rows, h):
        """The rows that fit in h lines, from top."""
        self.n, self.h = len(rows), max(h, 1)
        self.clamp()
        return rows[self.top:self.top + self.h]

    def clamp(self):
        self.top = max(0, min(self.top, self.n - self.h))

    def over(self):
        return self.n > self.h

    def show(self, row):
        if row is not None:
            self.top = min(max(self.top, row - self.h + 1), row)
            self.clamp()

    def move(self, by):
        self.top += by
        self.clamp()

    def key(self, k):
        """PgUp, PgDn, Home, End, while the view is taller than the pane; True if it took the key."""
        step = {curses.KEY_PPAGE: -(self.h - 1) or -1, curses.KEY_NPAGE: (self.h - 1) or 1,
                curses.KEY_HOME: -self.n, curses.KEY_END: self.n}.get(k)
        if step is None or not self.over():
            return False
        self.move(step)
        return True

    def wheel(self, b):
        """A mouse event's buttons: True if it was the wheel (and the view scrolled, if it can)."""
        if b & WHEEL_UP:
            self.move(-WHEEL_STEP)
        elif WHEEL_DOWN and b & WHEEL_DOWN:
            self.move(WHEEL_STEP)
        else:
            return False
        return True

    def hint(self):
        """"↑ 3 ↓ 12 · wheel, PgUp/PgDn" when rows are out of view, else ""."""
        if not self.over():
            return ""
        below = self.n - self.top - self.h
        return " ".join(x for x in (f"↑ {self.top}" if self.top else "", f"↓ {below}" if below else "") if x) + \
            " · wheel, PgUp/PgDn"


class Screen:
    """curses for a panel: hoplon-tui's colours, the mouse, and a one-line question at the bottom."""

    def __init__(self, scr, panel):
        self.scr, self.p = scr, panel
        curses.curs_set(0)
        curses.use_default_colors()
        self.styles = {"": 0}
        if curses.has_colors():
            quiet = 8 if curses.COLORS >= 16 else curses.COLOR_WHITE
            for i, (style, fg) in enumerate([(Q, quiet), (A, curses.COLOR_BLUE), (W, curses.COLOR_YELLOW),
                                             (D, curses.COLOR_GREEN), (R, curses.COLOR_RED)], 1):
                curses.init_pair(i, fg, -1)
                self.styles[style] = curses.color_pair(i)
        self.styles["chosen"] = curses.A_REVERSE
        curses.mousemask(getattr(curses, "BUTTON1_PRESSED", 0) | getattr(curses, "BUTTON1_CLICKED", 0)
                         | getattr(curses, "BUTTON3_PRESSED", 0) | getattr(curses, "BUTTON3_RELEASED", 0)
                         | getattr(curses, "BUTTON3_CLICKED", 0) | WHEEL_UP | WHEEL_DOWN)
        scr.keypad(True)
        scr.timeout(200)
        self.scroll = Scroll()
        self._last_lines = []
        panel.ask = self.ask

    def ask(self, prompt, length=200):
        """A line you type at the bottom; Enter ends it. Cleaned of control characters."""
        h, w = self.scr.getmaxyx()
        curses.echo()
        curses.curs_set(1)
        prompt = clean(str(prompt)).replace("\n", " ")
        try:
            self.scr.addstr(h - 1, 0, " " * (w - 1))
            self.scr.addstr(h - 1, 0, fit(prompt, w - 2))
            text = self.scr.getstr(h - 1, min(width(prompt), w - 2), length).decode("utf-8", "replace")
        except curses.error:
            text = ""
        finally:
            curses.noecho()
            curses.curs_set(0)
        return clean(text.strip())

    def draw(self):
        h, w = self.scr.getmaxyx()
        self.scr.erase()
        self.p.height = h - 1
        self._last_lines = list(self.p.lines(w - 1))
        for y, row in enumerate(self.scroll.window(self._last_lines, h - 1)):
            x = 0
            for text, style in ([(row, "")] if isinstance(row, str) else row):
                text = clean(str(text)).replace("\n", " ")
                if x >= w - 1:
                    break
                try:
                    self.scr.addstr(y, x, fit(text, w - 1 - x), self.styles.get(style, 0))
                except curses.error:
                    pass
                x += width(text)
        badge, bstyle = ("🔓 UNLOCKED", W) if self.p.unlocked else ("🔒 locked", Q)
        hint = self.p.msg or " · ".join(x for x in (self.scroll.hint(), self.p.hint) if x)
        rest = clean(" · " + hint).replace("\n", " ") if hint else ""
        x = 0
        for text, style in ((badge, bstyle), (rest, Q)):
            if not text or x >= w - 1:
                break
            try:
                self.scr.addstr(h - 1, x, fit(text, w - 1 - x), self.styles.get(style, 0))
            except curses.error:
                pass
            x += width(text)
        self.scr.refresh()

    def loop(self):
        while True:
            self.p.pump()
            self.p.tick()
            self.draw()
            try:
                k = self.scr.get_wch()
            except (curses.error, KeyboardInterrupt):
                continue
            if k == curses.KEY_MOUSE:
                try:
                    _, _, y, _, b = curses.getmouse()
                except curses.error:
                    continue
                if not self.scroll.wheel(b):
                    row = self.scroll.top + y
                    rclick = getattr(curses, "BUTTON3_RELEASED", 0) | getattr(curses, "BUTTON3_CLICKED", 0)
                    lclick = getattr(curses, "BUTTON1_PRESSED", 0) | getattr(curses, "BUTTON1_CLICKED", 0)
                    if b & rclick:
                        raw_row = self._last_lines[row] if 0 <= row < len(self._last_lines) else None
                        text = self.p.copy_text(row, raw_row)
                        if text:
                            self.p.copy(text)
                    elif b & lclick:
                        self.p.click(row)
            elif k != curses.KEY_RESIZE:
                self.p.msg = ""
                if k in SCROLL_KEYS and self.scroll.key(k):
                    continue
                if self.p.key(k) is False:
                    return


def run(panel):
    """Connect to hoplon-tui and run the panel until a key returns False. Returns the exit code."""
    if not os.environ.get("HOPLON_TUI_STATE"):
        print("a panel is started by hoplon-tui: /panel NAME", file=sys.stderr)
        return 2
    try:
        panel.connect()
    except OSError as e:
        print(f"can't reach the conversation pane: {e}", file=sys.stderr)
        return 1
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")
    curses.wrapper(lambda scr: Screen(scr, panel).loop())
    return 0
