#!/usr/bin/env python3
"""hoplon-tui info panel: the session, context use, skills and proposals, beside the conversation.

The conversation pane pushes what to show over hoplon-tui's private socket (see ipc.py), and this
pane sends requests back the same way. It connects in the "panel" role, which may only switch
coding mode and skills, ask for the skill list, or ask to share a shell command's output (which you
then review): it can never approve anything or reach hoplon.
Standard library only; Python 3.10 or newer.
"""

import curses
import locale
import os
import queue
import sys

import palette
from conversation import A, D, Q, R, STATE_MARK, W, clean, fit, one_row, width, wrap
from ipc import Client
from features import tui_setting
from panelkit import SCROLL_KEYS, WHEEL_DOWN, WHEEL_UP, Scroll

STATE = os.environ.get("HOPLON_TUI_STATE", "")


def folded_at_start(environ=None):
    """The sections that start folded: "panel_folded" in tui.json, such as ["TOOLS", "PANELS"] (any case)."""
    names = tui_setting("panel_folded", [], list, environ=environ)
    return {n.strip().upper() for n in names if isinstance(n, str) and n.strip()}


def bar(used, limit, w):
    if not limit:
        return [("not measured yet", Q)]
    frac = min(max(used / limit, 0), 1)
    n = max(w - 18, 4)
    full = round(frac * n)
    role = R if frac >= 0.9 else W if frac >= 0.75 else D
    return [("█" * full, role), ("░" * (n - full), Q), (f" {100 * frac:3.0f}% {used / 1000:.1f}k/{limit / 1000:.0f}k", "")]


# An agent's state as the agents tree shows it: its mark, its words, and the role it is drawn in.
AGENT_STATE = {"idle": ("·", "idle", Q), "running": ("●", "working", A), "waiting": ("▲", "WAITING FOR YOU", R),
               "done": ("✓", "done", D), "limit": ("✓", "done, at its limit", W), "stopped": ("■", "stopped", W),
               "error": ("✗", "failed", R)}


def writer_end_lines(r, pad, w):
    """What a writing sub-agent's row says about its branch and copy: while it works, the branch it writes to (not yet
    yours to merge); once it ended, the branch it left (:merge takes it), or that it left none, and where its copy was
    kept when ending it failed. A branch is shown as kept only on an event that says the run ended."""
    branch = one_row(str(r["branch"])) if isinstance(r.get("branch"), str) and r["branch"] else None
    state, out = r.get("state"), []

    def say(text, role):        # whole, on as many rows as it needs: a path cut short would hide where the work is
        out.extend([(pad, ""), (ln, role)] for ln in wrap(text, max(w - width(pad), 8)))
    if state == "running":
        if branch:
            say(f"writing to branch {branch} until it ends", Q)
        return out
    if state not in ("waiting", "done", "limit", "stopped", "error") or (state == "waiting" and r.get("step") is None):
        return out
    if r.get("unseen"):         # hoplon never said how its work session ended: nothing is claimed either way
        say("hoplon didn't say how its work session ended: look for its branch and copy in /leftovers and git", W)
        return out
    if branch:
        say(f"branch {branch} · /merge {branch}", D)
    elif not r.get("copy"):
        say("no branch: nothing it did was kept", Q)
    if r.get("copy"):
        say("▲ copy kept at " + one_row(str(r["copy"])) + " · /leftovers", R)
    return out


def agent_lines(rows, w, owners=None):
    """The agents tree as lines of segments: the main agent, then each sub-agent under it. Each shows its state, time,
    steps and tokens; its task; its model and endpoint; and what it is doing now, or how it ended. Finished
    ones stay. What an agent is doing comes from hoplon's own events, so it is labelled as hoplon's view. owners, a
    list given to be filled, gets for each line the id of the agent whose it is (None for the closing line): a click
    on any of them picks that agent."""
    out = []
    for r in rows:
        mark_from = len(out)
        sub = bool(r.get("parent"))
        mark, word, role = AGENT_STATE.get(r.get("state"), ("?", clean(str(r.get("state"))), Q))
        writer = r.get("kind") == "agent_write"
        asked = [one_row(str(a)) for a in r["asked"]] if isinstance(r.get("asked"), list) else []
        if r.get("state") == "waiting" and r.get("step") is not None:
            word = "ENDED, NEEDS YOU"      # its own event says it ended asking for something: it isn't waiting to go on
        pad = "    " if sub else "  "
        stats = ""
        if sub:
            tok = r.get("tokens") if isinstance(r.get("tokens"), int) else 0
            stats = (f" {r.get('secs', 0)}s · {r.get('step') or 0}/{r.get('max_steps') or '?'} · "
                     f"{tok / 1000:.1f}k tok" if tok >= 1000 else
                     f" {r.get('secs', 0)}s · {r.get('step') or 0}/{r.get('max_steps') or '?'} · {tok} tok")
        head = f"{'└ ' if sub else ''}{mark} {one_row(str(r.get('id', '?')))} · {word}"
        if width(head) + width(stats) <= w:
            out.append([(head, role), (stats, Q)])
        else:       # a narrow panel: the state is never cut short for the numbers; they go on a row of their own
            out.append([(fit(head, w), role)])
            out.append([(pad, ""), (fit(stats.strip(), w - width(pad)), Q)])
        if r.get("task"):
            out.append([(pad, ""), (fit(one_row(str(r["task"])), w - width(pad)), "")])
        if r.get("model") or r.get("endpoint"):
            out.append([(pad, ""), (fit(f"{one_row(str(r.get('model') or '?'))} on "
                                         f"{one_row(str(r.get('endpoint') or '?'))}"
                                         + (" · writes" if writer else ""), w - width(pad)), Q)])
        if r.get("state") == "waiting" and asked:
            out.extend([(pad, ""), (ln, R)] for ln in wrap("it asked for: " + "; ".join(asked), max(w - width(pad), 8)))
        elif r.get("state") in ("running", "waiting", "idle") and r.get("doing"):
            out.append([(pad, ""), (fit("now: " + one_row(str(r["doing"])), w - width(pad)),
                                     R if r["state"] == "waiting" else "")])
        elif r.get("state") in ("done", "limit", "stopped", "error"):
            how = {"done": "reported", "limit": "reported at its limit"}.get(r["state"]) \
                or (one_row(str(r["why"])) if r.get("why") else "stopped") if r["state"] != "error" else \
                "failed" + (f": {one_row(str(r['error']))}" if r.get("error") else "")
            out.extend([(pad, ""), (ln, role)] for ln in wrap("ended: " + how, max(w - width(pad), 8)))
        if writer and sub:
            out += writer_end_lines(r, pad, w)
        if owners is not None:
            owners.extend([str(r.get("id"))] * (len(out) - mark_from))
    out.append([(fit("seen by hoplon, not told by the agent", w), Q)])
    if owners is not None:
        owners.append(None)
    return out


def view(st, w, sel, folded=()):
    """The panel as lines of (text, role) segments, and what a click on each line does: a skill's index to toggle it,
    ("cmd", N) to share a command, ("fold", TITLE) on a section's heading to fold or unfold it. A section named in
    folded shows only its heading, with how many lines it holds."""
    lines, acts = [], []
    section = {"at": None, "title": "", "hidden": 0}     # the heading being filled, and the lines folded under it

    def add(segs, act=None):
        if section["at"] is not None and section["title"] in folded:
            section["hidden"] += 1
            return
        lines.append(segs)
        acts.append(act)

    def close():
        if section["at"] is not None and section["title"] in folded:
            n = section["hidden"]
            lines[section["at"]].append((f" · {n} line{'s' if n != 1 else ''}", Q))

    def head(title):
        close()
        section.update(at=None, hidden=0)
        if lines:
            add([])
        section.update(at=len(lines), title=title)
        lines.append([("▸ " if title in folded else "▾ ", Q), (title, A)])
        acts.append(("fold", title))

    if not st:
        add([("waiting for the conversation…", Q)])
        return lines, acts
    h = st.get("session") or {}        # endpoint, model, profile, session and coding are in the header
    head("WHERE")
    # What is live and what is isolated: each line names one thing and marks it, ⊡ isolated or ▲ live.
    L, V = 14, w - 14
    run, going = st.get("runner"), st.get("running")
    if going:
        add([("model's runs  ", Q), ("⊡ ", D),
             (fit(f"RUNNING {clean(going.get('id', '?'))} · {going.get('secs', 0)}s", V - 2), W)])
        add([(" " * L, ""), (fit("Ctrl-C or /stop stops it" if going.get("stoppable")
                                 else "this hoplon can't stop it", V), Q)])
    elif run and run.get("problem"):
        add([("model's runs  ", Q), (fit(f"can't run: {clean(run['problem'])}", V), R)])
    elif run:
        add([("model's runs  ", Q), ("⊡ sandboxed · ", D),
             (fit("ONLINE" if run.get("network") else "offline", V - 14), W if run.get("network") else D)])
        add([(" " * L, ""), (fit(clean(run.get("image") or "this host's OS"), V), Q)])
        if run.get("same_path") and run.get("work_dir"):
            add([(" " * L, ""), (fit("path: " + clean(run["work_dir"]), V), Q)])
        if run.get("modules"):
            mounts = run.get("module_mounts") or []
            if mounts:
                add([(" " * L, ""), (fit(f"modules (ro): {len(mounts)} {'tree' if len(mounts) == 1 else 'trees'}", V), Q)])
                for mdir in mounts[:3]:
                    add([(" " * L, ""), (fit("  " + clean(mdir), V), Q)])
                if len(mounts) > 3:
                    add([(" " * L, ""), (fit(f"  … +{len(mounts) - 3} more (/sandbox)", V), Q)])
            else:
                add([(" " * L, ""), (fit("modules: none detected", V), Q)])
        add([(" " * L, ""), (fit("each run asks · /network" if run.get("network") else "/network switches", V), Q)])
    else:
        add([("model's runs  ", Q), (fit("none: they're only proposed", V), Q)])
    where = h.get("shell_where")
    if not where:
        add([("your commands ", Q), (fit("you run them yourself", V), Q)])
    elif where.startswith("inside"):
        add([("your commands ", Q), ("⊡ ", D), (fit(clean(where), V - 2), D)])
    else:
        text = "this host, no sandbox" if where == "OUTSIDE any sandbox, directly on this host" else clean(where)
        add([("your commands ", Q), (fit("▲ " + text, V), W)])
    if h.get("hoplon_boxed"):                # its whole path: 📦🌐hoplon, or 📦shell/hoplon
        add([("hoplon itself ", Q), (fit(clean(h.get("hoplon_path") or ""), V), D)])
    else:
        add([("hoplon itself ", Q), (fit("▲ this host", V), "")])      # the usual way to run it: not a fault
    work, edits = st.get("work"), st.get("edits") or {}
    if work:
        add([("project files ", Q), ("⊡ ", D), (fit("copy " + one_row(work.get("branch", "")), V - 2), D)])
    elif edits.get("mode") == "approved-files":
        add([("project files ", Q), (fit("▲ yours, some edits don't ask", V), W)])
    else:
        add([("project files ", Q), (fit("▲ yours, edits ask", V), "")])
    fx = st.get("fixtures")
    if fx and fx.get("files"):
        n = fx["files"]
        add([("samples       ", Q), (fit(f"⊡ {n} file{'s' if n != 1 else ''} at /fixtures" if fx.get("approved")
                                         else f"{n} file{'s' if n != 1 else ''}, not approved · /fixtures use", V),
                                     D if fx.get("approved") else Q)])
    add([(fit("/sandbox shows the details", w), Q)])
    head("CONTEXT")
    ctx = st.get("context") or [None, None]
    add(bar(ctx[0] or 0, ctx[1], w) if ctx[0] is not None else [("not measured yet", Q)])
    src = st.get("limit_source")
    if src in ("setting", "model list", "default"):      # an older hoplon doesn't say; then nothing is shown
        add([(fit({"setting": "limit: your context_limit", "model list": "limit: the model's size, from its server",
                   "default": "limit: a guess · set context_limit"}[src], w), W if src == "default" else Q)])
    if st.get("shared"):
        n = st["shared"]
        add([(fit(f"{n} shared, sent with your next message · /shared", w), D)])
    if st.get("busy"):
        doing = st.get("doing") if isinstance(st.get("doing"), str) else "hoplon is replying"
        add([(fit("… " + one_row(doing), w), W)])
    plan = st.get("plan")
    if plan:
        head("PLAN")
        add([(fit(one_row(plan.get("goal", "")), w), "")])
        for step in (plan.get("steps") or [])[:14]:
            status = step.get("status")
            mark, role = {"done": ("✓", D), "left out": ("✗", Q)}.get(status, ("·", ""))
            add([(f"{mark} ", role), (f"{step.get('n', '?'):>2} ", Q),
                 (fit(one_row(step.get("text", "")), w - 6), Q if status == "left out" else "")])
        add([("commands run on their own" if plan.get("auto") else "each planned command asks once",
              W if plan.get("auto") else Q)])
        add([("/plan clear drops it", Q)])
    work = st.get("work")
    if work:
        head("WORK")
        add([(fit(one_row(work.get("branch", "")), w), A)])
        add([(fit(one_row(work.get("status", "")), w), "")])
        if work.get("clock"):
            add([(fit(one_row(work["clock"]), w), Q)])
        for line in (work.get("items") or [])[:14]:
            add([(fit(one_row(line), w), D if str(line).startswith("✓") else Q)])
        add([("/work end stops it", Q)])
    agents = st.get("agents")
    if agents and any(r.get("parent") for r in agents):      # nothing else is running while the main agent is alone
        head("AGENTS")
        owners = []
        for segs, who in zip(agent_lines(agents, w, owners), owners):
            add(segs, ("agent", who) if who else None)
        add([(fit("click an agent to see its files · the main agent, yours", w), Q)])
    merges = [x for x in st.get("merges") or [] if isinstance(x, dict) and isinstance(x.get("branch"), str)]
    if merges:
        head("WAITING TO MERGE")
        for x in merges[:12]:
            add([(fit(one_row(x["branch"]) + (f" · from {one_row(str(x['by']))}" if x.get("by") else ""), w), W)])
        if len(merges) > 12:
            add([(f"  … {len(merges) - 12} more (/merge lists them)", Q)])
        add([(fit("/merge BRANCH merges one · /merge diff BRANCH looks first", w), Q)])
    edits = st.get("edits") or {}
    if edits.get("mode") == "approved-files":
        head("EDITS")
        add([(fit("applied without asking:", w), W)])
        for f in (edits.get("files") or [])[:10]:
            add([(fit("  " + one_row(f), w), "")])
        if not edits.get("files"):
            add([("  none yet", Q)])
        elif len(edits["files"]) > 10:
            add([(f"  … {len(edits['files']) - 10} more (/edits)", Q)])
        add([(fit("/edits reset forgets them", w), Q)])
    head("SKILLS")
    if st.get("unsaved"):
        add([(fit(f"profile {clean(h.get('profile') or '?')} · unsaved: {' '.join(clean(x) for x in st['unsaved'])}",
                  w), W)])
        add([("/profile save keeps them", Q)])
    skills = st.get("skills")
    if skills is None:
        add([("r loads the list", Q)])
    elif not skills:
        add([("none found", Q)])
    for i, s in enumerate(skills or []):
        mark = ">" if i == sel else " "
        blessed = s.get("status") == "blessed"
        box = "[x]" if s.get("active") else "[ ]"
        add([(mark, A), (box + " ", D if s.get("active") else ("" if blessed else Q)),
             (fit(clean(s.get("name", "")), w - 16), "" if blessed else Q),
             (" " + ("" if blessed else s.get("status", "")), R if s.get("status") == "changed" else Q)], i)
        if i == sel and not blessed:
            add([(fit(f"  bless: hoplon --bless {clean(s.get('path', ''))}", w), Q)], i)
    mem = st.get("memory")
    if isinstance(mem, dict):
        head("MEMORY")
        parts = []
        if mem.get("user"):
            parts.append(f"{mem['user']} user")
        if mem.get("project"):
            parts.append(f"{mem['project']} project")
        if parts:
            add([(fit("blessed: " + " · ".join(parts), w), D)])
        if mem.get("unblessed"):
            add([(fit(f"{mem['unblessed']} unblessed · hoplon --bless", w), W)])
        if mem.get("secret"):
            add([(fit(f"{mem['secret']} held a secret (not loaded)", w), R)])
        if mem.get("stale"):
            add([(fit(f"{mem['stale']} may reference moved files", w), Q)])
        if mem.get("deferred"):
            add([(fit(f"{mem['deferred']} deferred · /memory review", w), W)])
        add([("/memory lists them", Q)])
    sets = st.get("tool_sets") or []
    if sets:
        head("TOOLS")
        for pl in sets[:8]:
            add([(fit(clean(pl.get("name", "?")) + (" · /tools %s pane" % clean(pl.get("name", "?"))
                                                    if pl.get("pane") else ""), w), D)])
            add([(fit("  from " + clean(str(pl.get("source", "?"))), w), Q)])
            if pl.get("hidden"):
                add([(fit("  hides a set of the same name · /tools", w), Q)])
            add([(fit("  " + ", ".join(clean(str(t.get("name", "?"))) + (" (asks)" if t.get("asks") else "")
                                       for t in pl.get("tools") or [] if isinstance(t, dict)), w), Q)])
    panels = st.get("panels") or []
    if panels:
        head("PANELS")
        for p in panels[:8]:
            name = clean(str(p.get("name", "?")))
            un = bool(p.get("unlocked"))
            add([(fit(f"▲ {'🔓' if un else '🔒'} {name} · {'unlocked' if un else 'locked'}", w), W if un else Q)])
            add([(fit("  from " + clean(str(p.get("source", "?"))), w), Q)])
            fns = [f for f in p.get("functions") or [] if isinstance(f, dict)]
            if fns:
                add([(fit("  " + ", ".join(clean(str(f.get("name", "?"))) + (" (asks)" if f.get("asks") else "")
                                           for f in fns), w), Q)])
        add([("/panel NAME lock|unlock", Q)])
    head("COMMANDS")
    cmds = st.get("commands") or []
    if not cmds:
        add([("none run in the shell yet", Q)])
    for c in cmds:
        if c.get("running"):
            add([(f"{c.get('n', '?'):>3} ", Q), ("running…", A)])
            continue
        ok = c.get("rc") == 0
        info = f" {c.get('lines', 0)}L {c.get('ago', '')}"
        cmd = fit(one_row(c.get("cmd", "")), max(w - 6 - width(info), 4))
        add([(f"{c.get('n', '?'):>3} ", Q), ("✓ " if ok else "✗ ", D if ok else R), (cmd, ""),
             (" " * max(w - 6 - width(cmd) - width(info), 0) + info, Q)], ("cmd", c.get("n")))
    if cmds:
        add([("click one to share it", Q)])
    head("PROPOSALS")
    props = st.get("proposals") or []
    if not props:
        add([("none yet", Q)])
    for p in props[-12:]:
        role = {"waiting": W, "error": R, "declined": Q, "done": D, "ran": D, "running": A}.get(p.get("state"), "")
        title = fit(one_row(p.get("title", "")), max(w - 20, 4))
        status = one_row(STATE_MARK.get(p.get("state"), "·") + " " + p.get("state", "")
                         + (f" · {p['detail']}" if p.get("detail") else ""))
        add([(f"{one_row(p.get('id', '?')):4} ", Q), (title, ""), (" ", ""), (fit(status, max(w - 6 - width(title), 1)), role)])
    close()
    return lines, acts


class Panel:
    def __init__(self, scr, link):
        self.scr, self.link = scr, link
        self.st, self.sel, self.msg = None, 0, ""
        curses.curs_set(0)
        self.roles = palette.roles(curses)
        self.roles[A] |= curses.A_BOLD
        # The release too, though a click acts on the press: without it, ncurses holds the press back until the next
        # input arrives.
        curses.mousemask(getattr(curses, "BUTTON1_PRESSED", 0) | getattr(curses, "BUTTON1_RELEASED", 0) | WHEEL_UP |
                         WHEEL_DOWN)
        curses.mouseinterval(0)
        scr.keypad(True)
        scr.timeout(100)
        self.acts = []
        self.scroll = Scroll()
        self.follow = False        # after ↑↓: scroll the chosen skill into view once
        self.folded = folded_at_start()     # sections showing only their heading: a click on it, or z, switches

    def refresh_state(self):
        while True:
            try:
                msg = self.link.inbox.get_nowait()
            except queue.Empty:
                return
            if msg is None:
                self.msg = "the conversation has ended"
            elif msg.get("type") == "view" and isinstance(msg.get("view"), dict):
                self.st = msg["view"]

    def request(self, msg):
        return self.link.send(msg)

    def draw(self):
        h, w = self.scr.getmaxyx()
        self.scr.erase()
        lines, self.acts = view(self.st, w - 1, self.sel, self.folded)
        self.scroll.window(lines, h - 1)
        if self.follow:
            self.scroll.show(self.acts.index(self.sel) if self.sel in self.acts else None)
            self.follow = False
        for y, segs in enumerate(self.scroll.window(lines, h - 1)):
            x = 0
            for text, role in segs:
                try:
                    self.scr.addstr(y, x, fit(text, max(w - 1 - x, 1)), self.roles.get(role, 0))
                except curses.error:
                    pass
                x += width(text)
        hint = self.msg or " · ".join(x for x in (self.scroll.hint(), "c coding · ↑↓ space skill · r refresh · "
                                                                       "click a heading or z: fold") if x)
        try:
            self.scr.addstr(h - 1, 0, fit(hint, w - 1), self.roles[Q])
        except curses.error:
            pass
        self.scr.refresh()

    def skills(self):
        return (self.st or {}).get("skills") or []

    def act(self, what):
        st = self.st or {}
        if isinstance(what, tuple) and what[0] == "fold":
            self.folded ^= {what[1]}
            return
        if what == "coding":
            ok = self.request({"type": "coding", "on": not st.get("coding")})
        elif isinstance(what, tuple) and what[0] == "agent" and isinstance(what[1], str):
            ok = self.request({"type": "show_files", "agent": what[1]})
        elif isinstance(what, tuple) and what[0] == "cmd" and type(what[1]) is int:
            ok = self.request({"type": "command", "n": what[1]})
        elif isinstance(what, int) and what < len(self.skills()):
            s = self.skills()[what]
            if s.get("status") != "blessed" and not s.get("active"):
                self.msg = "bless it first (the command is shown)"
                return
            ok = self.request({"type": "skill", "name": s.get("name", ""), "on": not s.get("active")})
        else:
            return
        self.msg = "" if ok else "the conversation isn't listening"

    def key(self, k):
        n = len(self.skills())
        if k in (curses.KEY_UP, "k"):
            self.sel, self.follow = max(self.sel - 1, 0), True
        elif k in (curses.KEY_DOWN, "j"):
            self.sel, self.follow = min(self.sel + 1, max(n - 1, 0)), True
        elif k in SCROLL_KEYS:
            self.scroll.key(k)
        elif k in (" ", "\n", "\r", curses.KEY_ENTER):
            self.act(self.sel)
        elif k == "c":
            self.act("coding")
        elif k == "z":
            self.fold_all()
        elif k == "r":
            self.msg = "" if self.request({"type": "skills"}) else "the conversation isn't listening"
        elif k == curses.KEY_MOUSE:
            try:
                _, _, y, _, b = curses.getmouse()
            except curses.error:
                return
            if self.scroll.wheel(b) or not b & curses.BUTTON1_PRESSED:          # the release: a click acts once
                return
            y += self.scroll.top
            if 0 <= y < len(self.acts) and self.acts[y] is not None:
                if type(self.acts[y]) is int:
                    self.sel = self.acts[y]
                self.act(self.acts[y])

    def fold_all(self):
        """Fold every section, or, when they all are, unfold them all."""
        titles = {a[1] for a in self.acts if isinstance(a, tuple) and a[0] == "fold"}
        self.folded = set() if titles <= self.folded else self.folded | titles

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
        print("panel.py is started by hoplon-tui", file=sys.stderr)
        return 2
    try:
        link = Client(STATE, "panel")
    except OSError as e:
        print(f"panel.py: can't reach the conversation pane: {e}", file=sys.stderr)
        return 1
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")
    curses.wrapper(lambda scr: Panel(scr, link).run())
    return 0


if __name__ == "__main__":
    sys.exit(main())
