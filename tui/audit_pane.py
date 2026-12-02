#!/usr/bin/env python3
"""hoplon-tui audit log tab: a day/hour timeline of hoplon's audit log.

Fetches masked, paginated entries from hoplon via the conversation pane (so it works in remote mode too)
on the "audit" IPC role, which may only send audit_fetch requests (never approve anything or reach hoplon
directly). Days and hours expand/collapse in place; an entry expands in place on click/Enter and opens in
a large modal popup on double-click or v/o. Standard library only; Python 3.10 or newer.
"""

import collections
import curses
import datetime
import locale
import os
import queue
import shlex
import subprocess
import sys
import tempfile
import threading
import time

import palette
from conversation import A, D, Q, R, W, clean, command_text, fit, pager_argv, width as text_width, wrap
from ipc import Client
from panelkit import WHEEL_DOWN, WHEEL_UP, Scroll

STATE = os.environ.get("HOPLON_TUI_STATE", "")
DOUBLE_CLICK = 0.45


def _local_dt(ts):
    if not isinstance(ts, str) or not ts:
        return None
    try:
        dt = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt
    except ValueError:
        return None


def _day_hour_hm(ts):
    dt = _local_dt(ts)
    if dt is not None:
        return dt.strftime("%Y-%m-%d"), dt.strftime("%H"), dt.strftime("%H:%M")
    if isinstance(ts, str) and len(ts) >= 16 and ts[10] in ("T", " "):
        return ts[:10], ts[11:13], ts[11:16]
    return "unknown", "??", "??:??"


def _entry_key(idx, entry):
    return f"{entry.get('ts', '')}|{entry.get('pid', '')}|{entry.get('event', '')}|{entry.get('id', '')}|{idx}"


def _kind_bucket(entry):
    ev = entry.get("event") or ""
    if ev in ("sandbox_exit", "run", "run_exit", "work_check", "work_test"):
        return "run"
    if ev == "tool_run":
        return "tool"
    if ev == "auto_edit":
        return "edit"
    if ev == "file_op":
        op = entry.get("op") or entry.get("kind") or ""
        return "edit" if op in ("write", "edit") else "read"
    if ev == "request":
        return "req"
    if ev.startswith("work"):
        return "work"
    if ev in ("proposal", "decision"):
        return ev
    if ev == "error":
        return "error"
    return "other"


def hour_summary(entries):
    """Short human breakdown of an hour's entries, e.g. '12 entries · 5 runs, 3 edits, 2 requests'."""
    n = len(entries)
    counts = collections.Counter(_kind_bucket(e) for e in entries)
    labels = [
        ("run", "run", "runs"),
        ("edit", "edit", "edits"),
        ("req", "request", "requests"),
        ("tool", "tool", "tools"),
        ("work", "work", "work"),
        ("read", "read", "reads"),
        ("error", "error", "errors"),
    ]
    parts = []
    for key, sing, plur in labels:
        c = counts.get(key, 0)
        if c:
            parts.append(f"{c} {sing if c == 1 else plur}")
        if len(parts) >= 4:
            break
    base = f"{n} {'entry' if n == 1 else 'entries'}"
    return f"{base} · {', '.join(parts)}" if parts else base


def group_timeline(entries):
    """Group chronological entries into [(day, [(hour_key, hour_label, [(key, entry), ...]), ...]), ...],
    newest day and newest hour first, with entries chronological within each hour."""
    by_day = collections.OrderedDict()
    for idx, e in enumerate(entries):
        day, hh, _ = _day_hour_hm(e.get("ts"))
        hkey = f"{day} {hh}"
        by_day.setdefault(day, collections.OrderedDict()).setdefault(hkey, (f"{hh}:00", []))[1].append((_entry_key(idx, e), e))
    days = []
    for day in sorted(by_day.keys(), reverse=True):
        hours = []
        for hkey in sorted(by_day[day].keys(), reverse=True):
            hlabel, items = by_day[day][hkey]
            hours.append((hkey, hlabel, items))
        days.append((day, hours))
    return days


def _short_cmd(cmd, limit=48):
    if isinstance(cmd, dict):
        n = cmd.get("len")
        return f"({n} chars)" if type(n) is int else "(command)"
    if isinstance(cmd, str) and cmd.strip():
        one = command_text(cmd.strip().splitlines()[0])
        return one if len(one) <= limit else one[:limit - 1] + "…"
    return ""


def entry_line(entry, cards=None):
    """Format one audit entry into (one_line_text, color_role)."""
    cards = cards or {}
    _, _, hm = _day_hour_hm(entry.get("ts"))
    ev = clean(str(entry.get("event") or "?"))
    pid = entry.get("id")
    card = cards.get(pid) if isinstance(pid, str) else None
    prefix = f"{hm} {clean(pid)} " if isinstance(pid, str) and pid else f"{hm} "

    if ev == "sandbox_exit":
        place = "📦🌐run" if entry.get("network") else "📦run"
        secs = f" · {entry['seconds']:.1f} s" if isinstance(entry.get("seconds"), (int, float)) else ""
        if entry.get("stopped"):
            return f"{prefix}{place} stopped{secs}", W
        rc = entry.get("exit")
        if rc == 0:
            return f"{prefix}{place} exit 0{secs}", D
        if rc is None:
            note = clean(str(entry.get("note") or "killed"))
            return f"{prefix}{place} {note}{secs}", W if "killed" in note else R
        return f"{prefix}{place} exit {rc}{secs}", R

    if ev in ("run", "run_exit"):
        where = clean(str(entry.get("where") or "shell"))
        cmd = _short_cmd((card or {}).get("command") or entry.get("command"))
        if ev == "run":
            extra = f" {cmd}" if cmd else ""
            return f"{prefix}cmd{extra} · {where}", ""
        rc = entry.get("exit")
        note = clean(str(entry.get("note") or ""))
        tail = f"exit {rc}" if rc is not None else (note or "ended")
        role = D if rc == 0 else (W if note in ("stop", "limit") else R)
        return f"{prefix}cmd {tail} · {where}", role

    if ev == "auto_edit":
        path = clean(str(entry.get("path") or (card or {}).get("path") or ""))
        return f"{prefix}edit {path} · auto", D

    if ev == "file_op":
        op = clean(str(entry.get("op") or entry.get("kind") or "file"))
        path = clean(str(entry.get("path") or (card or {}).get("path") or ""))
        auto = " · auto" if entry.get("auto") else ""
        return f"{prefix}{op} {path}{auto}".strip(), D if op in ("write", "edit") else ""

    if ev == "proposal":
        kind = clean(str(entry.get("kind") or ""))
        target = clean(str(entry.get("path") or (card or {}).get("path") or ""))
        if not target and card and card.get("command"):
            target = _short_cmd(card["command"])
        elif not target and entry.get("tool"):
            target = clean(str(entry["tool"]))
        tail = f" {target}" if target else ""
        auto = " · auto" if entry.get("auto") else ""
        return f"{prefix}proposal {kind}{tail}{auto}", Q

    if ev == "decision":
        dec = clean(str(entry.get("decision") or ""))
        kind = clean(str(entry.get("kind") or ""))
        role = D if dec == "accept" else W
        return f"{prefix}decision {dec} {kind}".strip(), role

    if ev == "request":
        model = clean(str(entry.get("model") or entry.get("endpoint") or ""))
        http = entry.get("http")
        ek = entry.get("error_kind")
        ms = entry.get("ms")
        t_str = f" · {ms / 1000:.1f}s" if type(ms) is int else ""
        if ek == "rate_limited" or http == 429:
            ret = f" · retry {entry['retries']}" if entry.get("retries") else ""
            return f"{prefix}req {model} · 429 rate_limited{ret}", W
        if ek:
            code = f"{http} " if http is not None else ""
            return f"{prefix}req {model} · {code}{clean(str(ek))}{t_str}", R
        tok = ""
        if type(entry.get("tokens_in")) is int or type(entry.get("tokens_out")) is int:
            tok = f" · {entry.get('tokens_in') or '?'}→{entry.get('tokens_out') or '?'} tok"
        summ = " · summary" if entry.get("summary") else ""
        return f"{prefix}req {model} · {http or 200}{t_str}{tok}{summ}", ""

    if ev == "tool_run":
        name = f"{clean(str(entry.get('set') or ''))} › {clean(str(entry.get('tool') or ''))}".strip(" ›")
        rc = entry.get("exit")
        tail = f" · exit {rc}" if rc is not None else ""
        return f"{prefix}tool {name}{tail}", D if rc == 0 else (R if rc is not None else "")

    if ev == "start":
        mode = clean(str(entry.get("mode") or ""))
        ep = entry.get("endpoint")
        ep_s = clean(f"{ep.get('name', '?')}:{ep.get('model', '?')}") if isinstance(ep, dict) else ""
        prof = f" · {clean(str(entry['profile']))}" if entry.get("profile") else ""
        return f"{prefix}start {mode} · {ep_s}{prof}".strip(" ·"), A

    if ev == "coding":
        state = "on" if entry.get("on") else "off"
        src = f" · {clean(str(entry['source']))}" if entry.get("source") else ""
        return f"{prefix}coding {state}{src}", W if entry.get("on") else Q

    if ev.startswith("work"):
        sub = ev[5:] if ev.startswith("work_") else ev
        bits = []
        if entry.get("item") is not None:
            bits.append(f"item {entry['item']}")
        if entry.get("branch"):
            bits.append(clean(str(entry["branch"])))
        if entry.get("exit") is not None:
            bits.append(f"exit {entry['exit']}")
        if entry.get("why"):
            bits.append(clean(str(entry["why"])))
        tail = (" · " + " · ".join(bits)) if bits else ""
        role = R if entry.get("exit") not in (None, 0) else (D if sub in ("item", "merge") else A)
        return f"{prefix}work {sub}{tail}", role

    if ev == "error":
        msg = clean(str(entry.get("message") or entry.get("code") or ""))
        return f"{prefix}error {msg}", R

    # Generic readable fallback for any other audit event
    extras = []
    for k, v in entry.items():
        if k in ("ts", "event", "pid", "session", "id") or v is None or v == "" or v == {}:
            continue
        if isinstance(v, (str, int, float, bool)):
            extras.append(f"{k}={clean(str(v))[:40]}")
        if len(extras) >= 3:
            break
    tail = (" · " + ", ".join(extras)) if extras else ""
    return f"{prefix}{ev}{tail}", ""


def format_entry(entry, cards=None, full=False):
    """Format an audit entry cleanly for human reading (never raw JSON).
    full=False produces a concise in-place block; full=True produces the complete modal text."""
    cards = cards or {}
    pid = entry.get("id")
    card = cards.get(pid) if isinstance(pid, str) else None
    dt = _local_dt(entry.get("ts"))
    when = dt.strftime("%Y-%m-%d %H:%M:%S %Z").strip() if dt else clean(str(entry.get("ts") or "?"))
    rows = [
        ("event", clean(str(entry.get("event") or "?"))),
        ("time", when),
    ]
    if entry.get("session"):
        rows.append(("session", clean(str(entry["session"]))))
    if entry.get("pid") is not None:
        rows.append(("pid", str(entry["pid"])))
    if isinstance(pid, str) and pid:
        rows.append(("proposal", clean(pid)))

    # Paired proposal fields (readable command/path/tool/reason from this session's card)
    cmd_text = (card or {}).get("command")
    if isinstance(cmd_text, str) and cmd_text:
        rows.append(("command", command_text(cmd_text)))
    elif isinstance(entry.get("command"), dict):
        fp = entry["command"]
        sha = clean(str(fp.get("sha256") or ""))[:16]
        ln = fp.get("len")
        rows.append(("command", f"{ln} chars · sha256 {sha}… (command text is not stored in audit.log)"))

    if card and card.get("path") and "path" not in entry:
        rows.append(("path", clean(str(card["path"]))))
    if card and card.get("reason") and "reason" not in entry:
        rows.append(("reason", clean(str(card["reason"]))))

    skip = {"ts", "event", "pid", "session", "id", "command"}
    for k, v in entry.items():
        if k in skip or v is None or v == "" or v == {} or v == []:
            continue
        if isinstance(v, dict):
            parts = [f"{clean(str(dk))}={clean(str(dv))}" for dk, dv in v.items() if dv is not None]
            val = ", ".join(parts)
        elif isinstance(v, list):
            val = ", ".join(clean(str(x)) for x in v)
        elif isinstance(v, bool):
            val = "yes" if v else "no"
        else:
            val = clean(str(v))
        if val:
            rows.append((clean(str(k)), val))

    out = []
    for k, v in rows:
        if "\n" in v:
            out.append(f"{k}:")
            for ln in v.splitlines():
                out.append(f"  {ln}")
        else:
            out.append(f"{k:<12} {v}")

    if full and card:
        if isinstance(card.get("diff"), str) and card["diff"].strip():
            out += ["", "── diff ──"] + [clean(ln) for ln in card["diff"].splitlines()]
        if isinstance(card.get("output"), str) and card["output"].strip():
            out += ["", "── output ──"] + [clean(ln) for ln in card["output"].splitlines()]
    elif not full and card and isinstance(card.get("output"), str) and card["output"].strip():
        preview = [clean(ln) for ln in card["output"].splitlines()[:4]]
        out.append("output       " + preview[0])
        for ln in preview[1:]:
            out.append("             " + ln)
        if len(card["output"].splitlines()) > 4:
            out.append("             … (double-click or press v to open in full)")
    return out


def build_rows(entries, expanded_hours, expanded_entries, cards, w, has_more=False):
    """Build drawable rows: list of (segments, action_or_None)."""
    w = max(w, 24)
    rows = []
    if not entries:
        rows.append(([("No audit entries for this scope yet.", Q)], None))
        rows.append(([], None))
        rows.append(([("Press s to switch between this session and all sessions, or r to refresh.", Q)], None))
        return rows

    for d_idx, (day, hours) in enumerate(group_timeline(entries)):
        if d_idx:
            rows.append(([], None))
        head = f"── {day} "
        rows.append(([(fit(head + "─" * max(0, w - text_width(head)), w), A)], None))
        for hkey, hlabel, items in hours:
            is_open = hkey in expanded_hours
            tri = "▾" if is_open else "▸"
            summ = hour_summary([e for _, e in items])
            rows.append(([
                (f" {tri} ", A),
                (f"{hlabel}  ", ""),
                (fit(summ, max(w - 11, 10)), Q),
            ], ("hour", hkey)))
            if is_open:
                for ekey, entry in items:
                    line, role = entry_line(entry, cards)
                    e_open = ekey in expanded_entries
                    mark = "▾ " if e_open else "· "
                    rows.append(([("   ", ""), (mark, Q), (fit(line, max(w - 5, 10)), role)],
                                 ("entry", ekey, entry)))
                    if e_open:
                        for dln in format_entry(entry, cards, full=False):
                            for seg in wrap(dln, max(w - 7, 12)):
                                rows.append(([("     │ ", Q), (seg, "")], None))
    if has_more:
        rows.append(([], None))
        rows.append(([("  [ Load older entries… (m) ]", A)], ("more",)))
    return rows


def open_modal(text):
    """Open formatted entry text in a large tmux display-popup running tui/pager.py."""
    if not STATE or not os.environ.get("TMUX"):
        return False
    fd, path = tempfile.mkstemp(prefix="hoplon-audit-", suffix=".txt", dir=STATE)
    os.chmod(path, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text + "\n")
    cmd = shlex.join(pager_argv(path))
    title = " audit entry · ↑↓/PgUp/PgDn scroll · / search · w wrap · q close "
    proc = subprocess.Popen(
        ["tmux", "display-popup", "-w", "90%", "-h", "88%", "-T", title, "-E", cmd],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    def cleanup():
        proc.wait()
        try:
            os.unlink(path)
        except OSError:
            pass

    threading.Thread(target=cleanup, daemon=True).start()
    return True


class AuditPane:
    def __init__(self, scr, client):
        self.scr, self.client = scr, client
        curses.curs_set(0)
        self.roles = palette.roles(curses)
        self.roles[A] |= curses.A_BOLD
        curses.mousemask(getattr(curses, "BUTTON1_PRESSED", 0) | getattr(curses, "BUTTON1_RELEASED", 0)
                         | WHEEL_UP | WHEEL_DOWN)
        curses.mouseinterval(0)
        scr.keypad(True)
        scr.timeout(100)
        self.scope = "session"
        self.session_id = ""
        self.entries = []
        self.cards = {}
        self.total = 0
        self.has_more = False
        self.oldest_ts = None
        self.expanded_hours = set()
        self.expanded_entries = set()
        self.sel = 0
        self.scroll = Scroll()
        self.rows = []
        self.gone = False
        self.loading = True
        self._last_click = (None, 0.0)
        self._initialized_hours = False

    def request_fetch(self, scope=None, before=None):
        if scope is not None:
            self.scope = scope
            self._initialized_hours = False
            self.expanded_hours.clear()
            self.expanded_entries.clear()
            self.sel = 0
            self.scroll.top = 0
        self.loading = True
        msg = {"type": "audit_fetch", "scope": self.scope}
        if before:
            msg["before"] = before
        self.client.send(msg)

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
            if msg.get("type") == "audit":
                self.loading = False
                if isinstance(msg.get("cards"), dict):
                    self.cards = msg["cards"]
                if isinstance(msg.get("session"), str):
                    self.session_id = msg["session"]
                new_entries = msg.get("entries") if isinstance(msg.get("entries"), list) else []
                if msg.get("append") and msg.get("scope") == self.scope:
                    self.entries = new_entries + self.entries
                else:
                    self.scope = msg.get("scope") or self.scope
                    self.entries = new_entries
                self.total = int(msg.get("total", len(self.entries)))
                self.has_more = bool(msg.get("has_more"))
                self.oldest_ts = msg.get("oldest_ts")
                if not self._initialized_hours and self.entries:
                    days = group_timeline(self.entries)
                    if days and days[0][1]:
                        self.expanded_hours.add(days[0][1][0][0])   # expand newest hour by default
                    self._initialized_hours = True
                changed = True
            elif msg.get("type") == "cards" and isinstance(msg.get("cards"), dict):
                self.cards = msg["cards"]
                changed = True
        return changed

    def _selectable(self):
        return [i for i, (_, act) in enumerate(self.rows) if act is not None]

    def _keep_selected_in_view(self, body):
        sels = self._selectable()
        if not sels:
            return
        if self.sel not in sels:
            self.sel = sels[0]
        if self.sel < self.scroll.top:
            self.scroll.top = self.sel
        elif self.sel >= self.scroll.top + body:
            self.scroll.top = self.sel - body + 1

    def draw(self):
        h, w = self.scr.getmaxyx()
        self.scr.erase()
        if h < 4 or w < 20:
            self.scr.refresh()
            return
        # Header row (row 0): scope switch + count
        sess_lbl = "[this session]" if self.scope == "session" else " this session "
        all_lbl = "[all sessions]" if self.scope == "all" else " all sessions "
        cnt = f" · {len(self.entries)}/{self.total}" if self.has_more else f" · {len(self.entries)}"
        status = " · loading…" if self.loading else ""
        x = 1
        for text, role in (("AUDIT ", A), (sess_lbl, A if self.scope == "session" else Q),
                           (" ", ""), (all_lbl, A if self.scope == "all" else Q),
                           (cnt + status, Q)):
            if x >= w - 1:
                break
            piece = fit(text, w - 1 - x)
            try:
                self.scr.addstr(0, x, piece, self.roles.get(role, 0))
            except curses.error:
                pass
            x += text_width(piece)

        body = h - 2
        self.rows = build_rows(self.entries, self.expanded_hours, self.expanded_entries,
                               self.cards, max(w - 2, 20), self.has_more)
        max_top = max(0, len(self.rows) - body)
        self.scroll.top = max(0, min(self.scroll.top, max_top))
        sels = self._selectable()
        if sels and self.sel not in sels:
            self.sel = sels[0]

        for row_i, (segs, act) in enumerate(self.rows[self.scroll.top:self.scroll.top + body]):
            abs_i = self.scroll.top + row_i
            is_sel = act is not None and abs_i == self.sel
            x = 1
            for text, role in segs:
                if x >= w - 1:
                    break
                piece = fit(text, w - 1 - x)
                attr = self.roles.get(role, 0) | (curses.A_REVERSE if is_sel else 0)
                try:
                    self.scr.addstr(row_i + 1, x, piece, attr)
                except curses.error:
                    pass
                x += text_width(piece)

        footer = "Enter/click expand · double-click/v modal · s scope · r refresh · Alt+v chat"
        if self.has_more:
            footer = "m older · " + footer
        try:
            self.scr.addstr(h - 1, 1, fit(footer, w - 2), self.roles.get(Q, 0))
        except curses.error:
            pass
        self.scr.refresh()

    def _activate(self, act, double=False):
        if not act:
            return
        kind = act[0]
        if kind == "hour":
            hkey = act[1]
            if hkey in self.expanded_hours:
                self.expanded_hours.remove(hkey)
            else:
                self.expanded_hours.add(hkey)
        elif kind == "entry":
            ekey, entry = act[1], act[2]
            if double:
                open_modal("\n".join(format_entry(entry, self.cards, full=True)))
            else:
                if ekey in self.expanded_entries:
                    self.expanded_entries.remove(ekey)
                else:
                    self.expanded_entries.add(ekey)
        elif kind == "more" and self.has_more and self.oldest_ts:
            self.request_fetch(before=self.oldest_ts)

    def handle_key(self, k):
        h, _ = self.scr.getmaxyx()
        body = max(1, h - 2)
        max_top = max(0, len(self.rows) - body)
        sels = self._selectable()

        if k == curses.KEY_MOUSE:
            try:
                _, _, y, _, b = curses.getmouse()
            except curses.error:
                return
            if b & WHEEL_UP:
                self.scroll.top = max(0, self.scroll.top - 3)
                return
            if b & WHEEL_DOWN:
                self.scroll.top = min(max_top, self.scroll.top + 3)
                return
            if not (b & curses.BUTTON1_PRESSED):
                return
            if y == 0:
                self.request_fetch(scope="all" if self.scope == "session" else "session")
                return
            abs_i = self.scroll.top + (y - 1)
            if 0 <= abs_i < len(self.rows) and self.rows[abs_i][1] is not None:
                self.sel = abs_i
                act = self.rows[abs_i][1]
                now_t = time.monotonic()
                if act[0] == "entry":
                    prev_key, prev_t = self._last_click
                    is_double = prev_key == act[1] and (now_t - prev_t) <= DOUBLE_CLICK
                    self._last_click = (None, 0.0) if is_double else (act[1], now_t)
                    self._activate(act, double=is_double)
                else:
                    self._last_click = (None, 0.0)
                    self._activate(act)
            return

        if k == "s":
            self.request_fetch(scope="all" if self.scope == "session" else "session")
        elif k == "r":
            self.request_fetch()
        elif k == "m" and self.has_more and self.oldest_ts:
            self.request_fetch(before=self.oldest_ts)
        elif k == "e":
            for _, hours in group_timeline(self.entries):
                for hkey, _, _ in hours:
                    self.expanded_hours.add(hkey)
        elif k == "c":
            self.expanded_hours.clear()
            self.expanded_entries.clear()
        elif k in ("v", "o"):
            if 0 <= self.sel < len(self.rows):
                act = self.rows[self.sel][1]
                if act and act[0] == "entry":
                    open_modal("\n".join(format_entry(act[2], self.cards, full=True)))
        elif k in (" ", "\n", "\r", curses.KEY_ENTER):
            if 0 <= self.sel < len(self.rows):
                self._activate(self.rows[self.sel][1])
        elif k in (curses.KEY_UP, "k") and sels:
            idx = sels.index(self.sel) if self.sel in sels else 0
            self.sel = sels[max(0, idx - 1)]
            self._keep_selected_in_view(body)
        elif k in (curses.KEY_DOWN, "j") and sels:
            idx = sels.index(self.sel) if self.sel in sels else 0
            self.sel = sels[min(len(sels) - 1, idx + 1)]
            self._keep_selected_in_view(body)
        elif k == curses.KEY_PPAGE:
            self.scroll.top = max(0, self.scroll.top - max(1, body - 2))
        elif k == curses.KEY_NPAGE:
            self.scroll.top = min(max_top, self.scroll.top + max(1, body - 2))
        elif k in ("g", curses.KEY_HOME):
            self.scroll.top = 0
            if sels:
                self.sel = sels[0]
        elif k in ("G", curses.KEY_END):
            self.scroll.top = max_top
            if sels:
                self.sel = sels[-1]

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
    client = Client(STATE, "audit", wait=10.0)
    try:
        curses.wrapper(lambda scr: AuditPane(scr, client).run())
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
