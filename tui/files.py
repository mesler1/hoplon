#!/usr/bin/env python3
"""hoplon-tui files pane: the working directory as a tree, beside the conversation.

This pane never reads the disk itself. It connects to the conversation pane's private socket (see ipc.py)
in the "files" role and asks for one directory's entries at a time ("list"). The role may only ask the
conversation pane to show a file in the pager ("view"), attach a file to your next message once you have
reviewed it in your editor ("attach"), or put a path in the input box ("insert"), or ask it to ask you whether a path is made writable or read-only
("permission": the conversation asks, you answer): it can never approve anything or reach hoplon directly. Everything it receives is treated as untrusted: entries are validated,
names are cleaned before they are drawn, and at most MAX_ENTRIES are kept per directory.
Standard library only; Python 3.10 or newer.
"""

import curses
import locale
import os
import queue
import sys

import palette
from conversation import A, D, Q, R, W, clean, fit, width
from ipc import Client

STATE = os.environ.get("HOPLON_TUI_STATE", "")
MAX_ENTRIES = 2000
KINDS = ("file", "dir", "symlink", "other")
HINT = "↑↓ move · →← open/close · Enter view · a attach · i insert path · s not secret · w/R make writable/read-only · . hidden · r refresh"
FLAGGED_HINT = "only what looks secret (/secrets) · Enter view · s not secret (a folder: all ⚠ in it) · ! all files"
MAX_FLAGGED = 500
PLACES = ("folder", "work_copy", "agent_copy")
# What hoplon says the gate would do to a path now: w writable, r read-only, ! hidden or secret-looking, ? a work copy
# would ask about any change, as it can't check the file (d, data, is for later).
MARKS = {"w": D, "r": W, "!": Q, "?": W}
LEGEND = "w writable · r read-only · ! hidden or secret-looking · ? can't be checked, so a change asks · ~ changed here (shown only; it can't be changed from here)"


def human(n):
    """A size in a few cells: 512, 4.0K, 12K, 1.2M."""
    if n < 1024:
        return str(n)
    n = float(n)
    for unit in "KMGT":
        n /= 1024
        if n < 1024 or unit == "T":
            return f"{n:.1f}{unit}" if n < 10 else f"{n:.0f}{unit}"


def valid_path(p):
    """A relative path as the pane sends it: "." or components joined with "/", never absolute or containing "..". """
    return isinstance(p, str) and (p == "." or (bool(p) and not p.startswith("/")
                                                 and all(c not in ("", ".", "..") for c in p.split("/"))))


def entry_of(raw):
    """One received entry made safe, or None if it is malformed."""
    if not isinstance(raw, dict):
        return None
    name = raw.get("name")
    if not isinstance(name, str) or name in ("", ".", "..") or "/" in name or "\0" in name:
        return None
    kind = raw.get("kind") if raw.get("kind") in KINDS else "other"
    size = raw.get("size")
    return {"name": name, "kind": kind, "size": size if type(size) is int and size >= 0 else None,
            "hidden": raw.get("hidden") is True or name.startswith("."),
            "secret": raw.get("secret") if raw.get("secret") in (True, False) else None,
            "asks": raw.get("asks") is True,
            "mark": raw.get("mark") if raw.get("mark") in MARKS else None, "changed": raw.get("changed") is True}


def label(text):
    """A name or message as one drawable line (clean() lets newlines through, and a file name may hold one)."""
    return clean(text).replace("\n", "\\n")


def sort_key(e):
    return (e["kind"] != "dir", e["name"].lower(), e["name"])


def join(parent, name):
    return name if parent == "." else f"{parent}/{name}"


def parent_of(path):
    return "." if "/" not in path else path.rsplit("/", 1)[0]


class Tree:
    """What the pane knows, without curses: listings by path, which directories are open, what is selected.

    key() and click() return the messages to send to the conversation pane (a list, often empty); anything
    for the hint line is left in note."""

    def __init__(self):
        self.listings = {}       # path -> {"entries": [...], "truncated": bool}
        self.errors = {}         # path -> message
        self.pending = {".": 1}  # path -> answers still owed: each ask gets one, so a quick second refresh isn't lost
        self.expanded = set()
        self.show_hidden = True
        self.sel = None          # path of the selected entry
        self.unavailable = None
        self.ended = False
        self.page = 10
        self.note = ""
        self.flagged = set()     # files /secrets found that look like secrets and can be marked
        self.flag_dirs = set()   # the folders they are in, at every level
        self.only_flagged = False
        self.marked = False      # whether any entry came with a mark: then every row has the two columns for them
        self.place = None        # whose files these are, as the conversation pane says: {"key", "kind", "label", "path", "note"}

    def start(self):
        return [{"type": "list", "path": "."}]

    def receive(self, msg):
        """Take one message from the inbox (None means the conversation has ended). Returns the messages to send back
        (listings to ask for), if any."""
        if msg is None:
            self.ended = True
            return
        if not isinstance(msg, dict):
            return
        if msg.get("type") in ("flagged", "unflag"):
            paths = msg.get("paths") if isinstance(msg.get("paths"), list) else []
            paths = [p for p in paths[:MAX_FLAGGED] if valid_path(p) and p != "."]
            return self.flag(paths) if msg["type"] == "flagged" else self.unflag(paths)
        if msg.get("type") == "place":
            return self.move_to(msg)
        if msg.get("type") == "refresh":      # the conversation pane changed what the marks say: list what is open again
            return self.refresh()
        if msg.get("type") == "unavailable":
            reason = msg.get("reason")
            self.unavailable = reason if isinstance(reason, str) else "files are not available"
        elif msg.get("type") == "listing":
            path = msg.get("path")
            if not valid_path(path) or path not in self.pending:
                return
            if self.place and msg.get("place") is not None and msg["place"] != self.place["key"]:
                return           # a listing of another place than the header names: never shown under it
            self.pending[path] -= 1
            if not self.pending[path]:
                del self.pending[path]
            self.unavailable = None
            if msg.get("busy") is True:       # hoplon was waiting on you: what is shown stays, and r asks again
                self.note = "not refreshed: a question is waiting for your answer · r to refresh after it"
                if path not in self.listings:
                    self.errors[path] = "waiting for your answer to a question: r to list this again"
                return
            if isinstance(msg.get("error"), str):
                self.errors[path] = msg["error"]
                self.listings.pop(path, None)
                return
            entries = msg.get("entries")
            if not isinstance(entries, list):
                return
            seen = {}
            for raw in entries[:MAX_ENTRIES]:
                e = entry_of(raw)
                if e and e["name"] not in seen:
                    seen[e["name"]] = e
            self.errors.pop(path, None)
            self.marked = self.marked or any(e["mark"] or e["changed"] for e in seen.values())
            self.listings[path] = {"entries": sorted(seen.values(), key=sort_key),
                                   "truncated": msg.get("truncated") is True or len(entries) > MAX_ENTRIES}

    def move_to(self, msg):
        """The conversation pane says whose files these are. The same place only updates the header; another one, or
        the first one when something was listed before it was known, drops everything listed (and what is still owed:
        those answers are refused above) and lists the top again. Returns the messages to send."""
        key, label = msg.get("key"), msg.get("label")
        if not isinstance(key, str) or not key or len(key) > 1000 or not isinstance(label, str):
            return []
        path, note = msg.get("path"), msg.get("note")
        new = {"key": key, "label": label, "kind": msg.get("kind") if msg.get("kind") in PLACES else "folder",
               "path": path if isinstance(path, str) else None, "note": note if isinstance(note, str) else None}
        old, self.place = self.place, new
        if old and old["key"] == key or old is None and not self.listings and not self.errors:
            return []
        self.listings.clear()
        self.errors.clear()
        self.pending = {}
        self.expanded.clear()
        self.flagged, self.flag_dirs, self.only_flagged = set(), set(), False
        self.sel = None
        return [self.ask(".")]

    def header(self, w):
        """The rows that say whose files these are: the place, where it is, and why it isn't the one you picked."""
        p = self.place
        if p is None:
            return []
        role = A if p["kind"] == "folder" else W
        rows = [[(fit(label(p["label"]), max(w, 1)), role)]]
        if p["path"]:
            rows.append([(fit(label(p["path"]), max(w, 1)), Q)])
        if p["note"]:
            rows.append([(fit(label(p["note"]), max(w, 1)), R)])
        if self.marked:
            rows.append([(fit(LEGEND, max(w, 1)), Q)])
        return rows

    def flag(self, paths):
        """/secrets: show only these files and the folders they are in, opened, until ! shows everything again."""
        self.flagged = set(paths)
        self.flag_dirs = {"/".join(p.split("/")[:i]) for p in paths for i in range(1, p.count("/") + 1)}
        self.only_flagged = bool(paths)
        if not paths:
            self.note = "nothing here looks like a secret"
            return []
        self.expanded |= self.flag_dirs
        first = sorted(paths)[0]
        self.sel = first.split("/")[0] if "/" in first else first
        return [self.ask(d) for d in sorted(self.flag_dirs | {"."}, key=lambda d: (d.count("/"), d))
                if d not in self.pending]               # listed again: what was listed before may be out of date

    def unflag(self, paths):
        """Files you marked as holding no secrets: out of /secrets' view, and their folders listed again so their ⚠
        goes (the tree takes only the listings it asked for)."""
        self.flagged -= set(paths)
        self.flag_dirs = {"/".join(p.split("/")[:i]) for p in self.flagged for i in range(1, p.count("/") + 1)}
        if not self.flagged and self.only_flagged:
            self.only_flagged = False
            self.note = "all marked; all files shown"
        return [self.ask(d) for d in sorted({parent_of(p) for p in paths})
                if d in self.listings and d not in self.pending]

    def shown(self, path, e):
        """In /secrets' view, only the flagged files and their folders."""
        return not self.only_flagged or (path in self.flag_dirs if e["kind"] == "dir" else path in self.flagged)

    def refresh(self):
        """The messages that list the top and every folder that is open again (what r sends)."""
        return [self.ask(p) for p in ["."] + sorted(self.expanded) if p == "." or p in self.listings]

    def ask(self, path):
        self.pending[path] = self.pending.get(path, 0) + 1
        self.errors.pop(path, None)
        return {"type": "list", "path": path}

    # -- what is on screen

    def walk(self, parent=".", depth=0):
        """The visible rows as dicts: entry, loading, error or more."""
        out = []
        lst = self.listings.get(parent)
        if lst is None:
            if parent in self.errors:
                out.append({"t": "error", "depth": depth, "text": self.errors[parent]})
            else:
                out.append({"t": "loading", "depth": depth})
            return out
        for e in lst["entries"]:
            path = join(parent, e["name"])
            if e["hidden"] and not self.show_hidden and not (self.only_flagged and self.shown(path, e)):
                continue
            if not self.shown(path, e):
                continue
            out.append({"t": "entry", "depth": depth, "e": e, "path": path})
            if e["kind"] == "dir" and path in self.expanded:
                out += self.walk(path, depth + 1)
        if lst["truncated"]:
            out.append({"t": "more", "depth": depth})
        return out

    def entries(self):
        return [r for r in self.walk() if r["t"] == "entry"]

    def rows(self, w):
        """(segments, ref) per row; segments are (text, role). ref is None for rows that can't be selected,
        else {"path", "kind", "name"}."""
        out = []
        for r in self.walk():
            pad = "  " * r["depth"]
            if r["t"] == "loading":
                out.append(([(pad + "  …", Q)], None))
            elif r["t"] == "error":
                out.append(([(pad + "  ", ""), (fit(label(r["text"]), max(w - len(pad) - 2, 1)), R)], None))
            elif r["t"] == "more":
                out.append(([(pad + "  … more not listed", Q)], None))
            else:
                e = r["e"]
                out.append((self.entry_row(r, w), {"path": r["path"], "kind": e["kind"], "name": e["name"]}))
        return out

    def entry_row(self, r, w):
        e, pad = r["e"], "  " * r["depth"]
        kind = e["kind"]
        name_role = Q if e["hidden"] or kind in ("symlink", "other") else ""
        size = human(e["size"]) if kind == "file" and e["size"] is not None and w >= 28 else ""
        limit = w - (6 if size else 0)
        if kind == "dir":
            mark, tail = [("▾ " if r["path"] in self.expanded else "▸ ", Q if e["hidden"] else A)], "/"
        elif kind == "symlink":
            mark, tail = [("↪ ", Q)], " (not followed)"
        elif e["secret"]:
            mark, tail = [("⚠ ", R)], ""
        elif e["asks"]:
            mark, tail = [("⚿ ", W)], ""
        else:
            mark, tail = [("  ", "")], ""
        room = max(limit - width(pad) - 2 - width(tail) - (3 if self.marked else 0), 1)
        lead = ([(e["mark"] or " ", MARKS.get(e["mark"], "")), ("~" if e["changed"] else " ", A), (" ", "")]
                if self.marked else [])
        segs = lead + [(pad, "")] + mark + [(fit(label(e["name"]), room), name_role)]
        if tail:
            segs.append((tail, Q))
        if size:
            used = sum(width(t) for t, _ in segs)
            segs.append((" " * max(w - used - len(size), 1) + size, Q))
        return segs

    # -- selection and keys

    def current(self):
        """The selected entry row, or None. A selection that is no longer visible falls back to the first row."""
        rows = self.entries()
        for r in rows:
            if r["path"] == self.sel:
                return r
        self.sel = rows[0]["path"] if rows else None
        return rows[0] if rows else None

    def move(self, to):
        rows = self.entries()
        cur = self.current()
        if cur is None:
            return
        i = [r["path"] for r in rows].index(cur["path"])
        self.sel = rows[min(max(to(i), 0), len(rows) - 1)]["path"]

    def expand(self, row):
        if row["e"]["kind"] != "dir" or row["path"] in self.expanded:
            return []
        self.expanded.add(row["path"])
        if row["path"] in self.listings or row["path"] in self.pending:
            return []
        return [self.ask(row["path"])]

    def collapse(self, row):
        if row["e"]["kind"] == "dir" and row["path"] in self.expanded:
            self.expanded.discard(row["path"])
            return True
        return False

    def file_action(self, row, kind):
        """view or attach: only for plain files; a symlink or other entry is never sent."""
        k = row["e"]["kind"]
        if k == "file":
            return [{"type": kind, "path": row["path"]}]
        self.note = ("symlinks are not followed" if k == "symlink"
                     else f"only plain files can be {'viewed' if kind == 'view' else 'attached'}")
        return []

    def key(self, k):
        self.note = ""
        cur = self.current()
        if k in (curses.KEY_UP, "k"):
            self.move(lambda i: i - 1)
        elif k in (curses.KEY_DOWN, "j"):
            self.move(lambda i: i + 1)
        elif k == curses.KEY_PPAGE:
            self.move(lambda i: i - self.page)
        elif k == curses.KEY_NPAGE:
            self.move(lambda i: i + self.page)
        elif k == curses.KEY_HOME:
            self.move(lambda i: 0)
        elif k == curses.KEY_END:
            self.move(lambda i: 1 << 30)
        elif k == ".":
            self.show_hidden = not self.show_hidden
        elif k == "!":
            if self.flagged:
                self.only_flagged = not self.only_flagged
            else:
                self.note = "/secrets in the conversation finds the files that look like secrets"
        elif k == "r":
            return self.refresh()
        elif cur is None:
            return []
        elif k in (curses.KEY_RIGHT, "l"):
            return self.expand(cur)
        elif k in ("\n", "\r", curses.KEY_ENTER):
            if cur["e"]["kind"] != "dir":
                return self.file_action(cur, "view")
            if cur["path"] in self.expanded:
                self.collapse(cur)
                return []
            return self.expand(cur)
        elif k in (curses.KEY_LEFT, "h"):
            if not self.collapse(cur) and "/" in cur["path"]:
                self.sel = parent_of(cur["path"])
        elif k == "a":
            return self.file_action(cur, "attach")
        elif k == "i":
            return [{"type": "insert", "path": cur["path"]}]
        elif k in ("w", "R"):       # the conversation asks you; this pane changes nothing
            return [{"type": "permission", "path": cur["path"], "mark": "w" if k == "w" else "r",
                     "folder": cur["e"]["kind"] == "dir"}]
        elif k == "s":
            if cur["e"]["kind"] == "file" and cur["e"]["secret"]:
                return [{"type": "not_secret", "path": cur["path"]}]
            if cur["e"]["kind"] == "dir" and cur["path"] in self.flag_dirs:
                return [{"type": "not_secret", "path": cur["path"]}]     # the conversation knows which, from /secrets
            self.note = ("only a file marked ⚠, or a folder /secrets found them in, can be marked as holding no secrets")
        return []

    def click(self, index, w=80):
        """A click on row index: select it; clicking the selected row again opens a directory or views a file."""
        rows = self.rows(w)
        self.note = ""
        if not 0 <= index < len(rows) or rows[index][1] is None:
            return []
        ref = rows[index][1]
        if ref["path"] != self.sel:
            self.sel = ref["path"]
            return []
        return self.key("\n")


class Pane:
    def __init__(self, scr, link):
        self.scr, self.link = scr, link
        self.tree, self.msg, self.top, self.seen, self.nhead = Tree(), "", 0, None, 0
        curses.curs_set(0)
        self.roles = palette.roles(curses)
        self.roles[A] |= curses.A_BOLD
        self.wheel_up = getattr(curses, "BUTTON4_PRESSED", 0)
        self.wheel_down = getattr(curses, "BUTTON5_PRESSED", 0)
        # The release too, though a click acts on the press: without it in the mask, ncurses holds the press back
        # until the next input arrives, and the pane stops redrawing until then.
        curses.mousemask(getattr(curses, "BUTTON1_PRESSED", 0) | getattr(curses, "BUTTON1_RELEASED", 0)
                         | self.wheel_up | self.wheel_down)
        curses.mouseinterval(0)
        scr.keypad(True)
        scr.timeout(100)
        self.send(self.tree.start())

    def send(self, msgs):
        for m in msgs:
            if not self.link.send(m):
                self.msg = "the conversation isn't listening"
                return
        self.msg = ""

    def refresh_state(self):
        while True:
            try:
                msg = self.link.inbox.get_nowait()
            except queue.Empty:
                return
            out = self.tree.receive(msg)
            if out:
                self.send(out)

    def draw(self):
        h, w = self.scr.getmaxyx()
        self.scr.erase()
        head = self.tree.header(w - 1)
        self.nhead = len(head)
        self.tree.page = max(h - 3 - self.nhead, 1)
        rows = [] if self.tree.unavailable else self.tree.rows(w - 1)
        self.tree.current()
        sel = next((i for i, (_, ref) in enumerate(rows) if ref and ref["path"] == self.tree.sel), 0)
        room = max(h - 2 - self.nhead, 1)
        if sel != self.seen:  # keep the selection in view, but let the wheel scroll away from it
            self.top, self.seen = min(max(self.top, sel - room + 1), sel), sel
        self.top = min(self.top, max(len(rows) - room, 0))
        self.put(0, [("FILES", A)] + ([(" · what looks secret", W)] if self.tree.only_flagged else []), w)
        for y, segs in enumerate(head, 1):
            self.put(y, segs, w)
        if self.tree.unavailable:
            self.put(1 + self.nhead, [(fit(label(self.tree.unavailable), w - 1), Q)], w)
        for y, (segs, ref) in enumerate(rows[self.top:self.top + room], 1 + self.nhead):
            self.put(y, segs, w, curses.A_REVERSE if ref and ref["path"] == self.tree.sel else 0)
        hint = self.msg or self.tree.note or ("the conversation has ended" if self.tree.ended else
                                              FLAGGED_HINT if self.tree.only_flagged else HINT)
        self.put(h - 1, [(fit(hint, w - 1), Q)], w)
        self.scr.refresh()

    def put(self, y, segs, w, attr=0):
        x = 0
        if attr:
            try:
                self.scr.addstr(y, 0, " " * max(w - 1, 0), attr)
            except curses.error:
                pass
        for text, role in segs:
            try:
                self.scr.addstr(y, x, fit(text, max(w - 1 - x, 1)), self.roles.get(role, 0) | attr)
            except curses.error:
                pass
            x += width(text)

    def key(self, k):
        if k == curses.KEY_MOUSE:
            try:
                _, _, y, _, bstate = curses.getmouse()
            except curses.error:
                return
            if self.wheel_up and bstate & self.wheel_up:
                self.top = max(self.top - 3, 0)
            elif self.wheel_down and bstate & self.wheel_down:
                self.top += 3
            elif bstate & curses.BUTTON1_PRESSED:                                # not the release: a click is one
                self.send(self.tree.click(y - 1 - self.nhead + self.top, self.scr.getmaxyx()[1] - 1))
            return
        self.send(self.tree.key(k))

    def run(self):
        while True:
            self.refresh_state()
            self.draw()
            try:
                k = self.scr.get_wch()
            except curses.error:
                continue
            except KeyboardInterrupt:
                continue
            if k != curses.KEY_RESIZE:
                self.key(k)


def main():
    if not STATE:
        print("files.py is started by hoplon-tui", file=sys.stderr)
        return 2
    try:
        link = Client(STATE, "files")
    except OSError as e:
        print(f"files.py: can't reach the conversation pane: {e}", file=sys.stderr)
        return 1
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")
    curses.wrapper(lambda scr: Pane(scr, link).run())
    return 0


if __name__ == "__main__":
    sys.exit(main())
