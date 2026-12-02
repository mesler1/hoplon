#!/usr/bin/env python3
"""hoplon-tui sandbox tab: a live, watch-only view of the model's sandboxed runs.

The conversation pane pushes masked run_output events over hoplon-tui's private socket (see ipc.py) to the
"sandbox" role, which is receive-only: nothing typed here goes to the container, hoplon or the model.
Earlier runs of the session stay in the scrollback; scrolling up pauses auto-follow until you return to
the bottom (G or End). Standard library only; Python 3.10 or newer.
"""

import curses
import locale
import os
import queue
import sys

import palette
from conversation import (A, D, Q, R, SANDBOX_MAX_RUNS as MAX_RUNS, W, apply_run_output as apply_event,
                          clean, command_text, fit, width as text_width, wrap)
from ipc import Client
from panelkit import SCROLL_KEYS, WHEEL_DOWN, WHEEL_UP, Scroll

STATE = os.environ.get("HOPLON_TUI_STATE", "")


def render_runs(runs, width):
    """Format all runs into lines of [(text, role), ...] wrapped to width."""
    w = max(width, 20)
    lines = []
    if not runs:
        lines.append([("No sandboxed runs yet.", Q)])
        lines.append([])
        for ln in wrap("When the model runs a command in the sandbox (or a work session runs a check or test), "
                       "its masked output appears here live.", w):
            lines.append([(ln, Q)])
        return lines

    for idx, r in enumerate(runs):
        if idx:
            lines.append([])
        parts = [clean(r.get("id", "?"))]
        if r.get("item") is not None:
            parts.append(f"item {clean(str(r['item']))}")
        if r.get("label"):
            parts.append(clean(r["label"]))
        if r.get("network"):
            parts.append("ONLINE")
        if r.get("running"):
            status, role = "running", W
        elif r.get("stopped"):
            status, role = "stopped", W
        elif r.get("exit") == 0:
            secs = f" · {r['seconds']:.1f}s" if isinstance(r.get("seconds"), (int, float)) else ""
            status, role = f"exit 0{secs}", D
        elif r.get("exit") is not None:
            secs = f" · {r['seconds']:.1f}s" if isinstance(r.get("seconds"), (int, float)) else ""
            status, role = f"exit {r['exit']}{secs}", R
        else:
            status, role = clean(r.get("note") or "ended"), W if "killed" in str(r.get("note") or "") else R
        head = f"── {' · '.join(parts)} · {status} "
        fill = "─" * max(0, w - text_width(head))
        lines.append([(fit(head + fill, w), role)])

        cmd = r.get("command") or ""
        if cmd:
            shown = command_text(cmd)
            for i, raw in enumerate(shown.splitlines() or [""]):
                prefix = "$ " if i == 0 else "  "
                for j, seg in enumerate(wrap(raw, max(w - 2, 10))):
                    lines.append([(prefix if j == 0 else "  ", A), (seg, "")])

        text = r.get("text") or ""
        if text:
            for raw in text.splitlines():
                for seg in wrap(clean(raw), w):
                    lines.append([(seg, "")])
        elif r.get("running"):
            lines.append([("(waiting for output…)", Q)])

        if r.get("truncated"):
            lines.append([("[... output truncated ...]", Q)])

        if not r.get("running") and r.get("note"):
            note_text = clean(r["note"])
            if note_text and note_text != status:
                for seg in wrap(note_text, w):
                    lines.append([(seg, Q)])
    return lines


class SandboxPane:
    def __init__(self, scr, client):
        self.scr, self.client = scr, client
        curses.curs_set(0)
        self.roles = palette.roles(curses)
        self.roles[A] |= curses.A_BOLD
        curses.mousemask(WHEEL_UP | WHEEL_DOWN)
        curses.mouseinterval(0)
        scr.keypad(True)
        scr.timeout(100)
        self.runs = []
        self.scroll = Scroll()
        self.follow = True
        self.gone = False

    def drain(self):
        changed = False
        while True:
            try:
                msg = self.client.inbox.get_nowait()
            except queue.Empty:
                break
            if msg is None:
                self.gone = True
                return True
            t = msg.get("type")
            if t == "sync" and isinstance(msg.get("runs"), list):
                self.runs = [dict(r) for r in msg["runs"][-MAX_RUNS:]]
                changed = True
            elif t == "run" and isinstance(msg.get("ev"), dict):
                apply_event(self.runs, msg["ev"])
                changed = True
        return changed

    def active_run(self):
        for r in reversed(self.runs):
            if r.get("running"):
                return r
        return None

    def draw(self):
        h, w = self.scr.getmaxyx()
        self.scr.erase()
        if h < 2 or w < 10:
            self.scr.refresh()
            return
        body = h - 1
        lines = render_runs(self.runs, max(w - 2, 10))
        max_top = max(0, len(lines) - body)
        if self.follow:
            self.scroll.top = max_top
        else:
            self.scroll.top = max(0, min(self.scroll.top, max_top))
            if self.scroll.top >= max_top:
                self.follow = True
        for row, segs in enumerate(lines[self.scroll.top:self.scroll.top + body]):
            x = 1
            for text, role in segs:
                if x >= w - 1:
                    break
                piece = fit(text, w - 1 - x)
                try:
                    self.scr.addstr(row, x, piece, self.roles.get(role, 0))
                except curses.error:
                    pass
                x += text_width(piece)
        active = self.active_run()
        if active:
            left = f"⏵ running {clean(active['id'])}"
            lrole = W
        else:
            left = "watching only"
            lrole = Q
        hint = " · paused (G to follow)" if not self.follow else " · ↑↓/PgUp/wheel scroll · g/G · Alt+v chat"
        try:
            self.scr.addstr(h - 1, 1, fit(left, w - 2), self.roles.get(lrole, 0))
            lw = text_width(left)
            rem = w - 2 - lw
            if rem > 2:
                self.scr.addstr(h - 1, 1 + lw, fit(hint, rem), self.roles.get(Q, 0))
        except curses.error:
            pass
        self.scr.refresh()

    def handle_key(self, k):
        h, w = self.scr.getmaxyx()
        body = max(1, h - 1)
        lines = render_runs(self.runs, max(w - 2, 10))
        max_top = max(0, len(lines) - body)
        if k == curses.KEY_MOUSE:
            try:
                _, _, _, _, b = curses.getmouse()
            except curses.error:
                return
            if b & WHEEL_UP:
                self.scroll.top = max(0, self.scroll.top - 3)
                self.follow = self.scroll.top >= max_top
            elif b & WHEEL_DOWN:
                self.scroll.top = min(max_top, self.scroll.top + 3)
                self.follow = self.scroll.top >= max_top
            return
        if k in ("g", curses.KEY_HOME):
            self.scroll.top = 0
            self.follow = max_top == 0
        elif k in ("G", curses.KEY_END):
            self.scroll.top = max_top
            self.follow = True
        elif k in (curses.KEY_UP, "k"):
            self.scroll.top = max(0, self.scroll.top - 1)
            self.follow = self.scroll.top >= max_top
        elif k in (curses.KEY_DOWN, "j"):
            self.scroll.top = min(max_top, self.scroll.top + 1)
            self.follow = self.scroll.top >= max_top
        elif k == curses.KEY_PPAGE:
            self.scroll.top = max(0, self.scroll.top - max(1, body - 2))
            self.follow = self.scroll.top >= max_top
        elif k == curses.KEY_NPAGE:
            self.scroll.top = min(max_top, self.scroll.top + max(1, body - 2))
            self.follow = self.scroll.top >= max_top

    def run(self):
        while not self.gone:
            self.drain()
            self.draw()
            try:
                k = self.scr.get_wch()
            except curses.error:
                continue
            except KeyboardInterrupt:
                continue
            if k == curses.KEY_RESIZE:
                continue
            self.handle_key(k)


def main():
    if not STATE:
        return 1
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")
    client = Client(STATE, "sandbox", wait=10.0)
    try:
        curses.wrapper(lambda scr: SandboxPane(scr, client).run())
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
