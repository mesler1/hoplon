"""/tools: the tool sets hoplon offers, switched on and off, and each one's own pane.

A tool set can declare a "pane": a program in its directory, blessed with the rest of it, that shows something (the
Slurm console shows nodes and jobs). hoplon-tui runs it out of process, in a tmux pane of its own, never inside the
conversation pane, which holds the API key's way in (the key proxy's token, in remote mode) and every answer to hoplon.
The pane connects to the private socket as "tools:NAME" (tui/ipc.py) and may only:

  run     one of its own tool set's read-only tools, through hoplon, with hoplon's checks, cache and rate limits;
          the answer ("ran") comes back to that pane alone
  insert  put text in the input box (where you see it before anything is sent)
  attach  offer text for your next message, which opens in your editor first, like shell context

A tool that isn't read-only is never run from a pane: the model's own calls of it ask you, and so must a pane's.
"""

import os
import re
import shlex
import sys

from . import Feature

MAX_TEXT = 65536           # characters a pane may insert or offer to attach
PANE_WIDTH = 60            # a tool set's pane, as a tab in the right column
PANE_NAME = re.compile(r"[A-Za-z0-9._-]+")


class ToolSets(Feature):
    name = "tools"
    commands = {"/tools": "list tool sets; /tools NAME on|off switches one, /tools NAME pane shows or hides its pane"}
    needs = "tool_sets"
    cant = "use tool sets"
    events = ("tool_sets", "ran")
    actions = ("set_pane", "set_attach")

    def __init__(self):
        self.rows = None           # hoplon's tool sets event, as received
        self.asked = {}            # our run id -> (the pane role that asked, the pane's own id for it)
        self.n = 0
        self.panes = {}            # tool set name -> tmux pane id, once started

    # -- what hoplon said

    def row(self, name):
        return next((r for r in self.rows or [] if isinstance(r, dict) and r.get("name") == name), None)

    def tool_of(self, name, tool):
        row = self.row(name)
        tools = row.get("tools") if row else None
        return next((t for t in tools or [] if isinstance(t, dict) and t.get("name") == tool), None)

    def event(self, m, ev):
        if ev.get("type") == "tool_sets":
            if isinstance(ev.get("tool_sets"), list):
                self.rows = ev["tool_sets"]
            return
        asked = self.asked.pop(ev.get("id"), None) if isinstance(ev.get("id"), str) else None
        if asked:                                          # a ran: only the pane that asked hears the answer
            m.panes.append((asked[0], dict(ev, id=asked[1])))

    # -- /tools

    def command(self, m, cmd, arg):
        c = self.core
        words = arg.split()
        if not words:
            self.list(m)
            return
        name, what = words[0], (words[1] if len(words) > 1 else "")
        row = self.row(name)
        if row is None:
            m.note(f"no tool set named {c.clean(name)} (/tools lists them)", c.R)
        elif what in ("on", "off") and len(words) == 2:
            if m.busy:
                m.note("wait until hoplon has replied, then switch it", c.W)
                return
            m.send({"type": "tool_set", "name": name, "on": what == "on"})
        elif what == "pane" and len(words) == 2:
            self.pane(m, row)
        else:
            m.note("usage: /tools, /tools NAME on|off, /tools NAME pane", c.R)

    def list(self, m):
        c = self.core
        if self.rows is None:
            m.send({"type": "tool_sets"})
            m.note("asking hoplon for its tool sets; /tools again shows them")
            return
        if not self.rows:
            m.note("no tool sets found (see docs/tools.md)")
        for r in self.rows:
            if not isinstance(r, dict):
                continue
            state = "on " if r.get("enabled") else "off"
            status = "" if r.get("blessed") else f" ({c.clean(str(r.get('status', '?')))})"
            pane = " · pane: /tools %s pane" % c.clean(str(r.get("name"))) if r.get("pane") else ""
            m.note(f"[{state}] {c.clean(str(r.get('name', '?')))}{status}: {c.clean(str(r.get('description', '')))}"
                   f"{pane}", c.D if r.get("enabled") else "")
            for line in self.where(r):
                m.note(f"      {line}", c.Q)
            for t in r.get("tools") or []:
                if isinstance(t, dict):
                    m.note(f"      {c.one_row(str(t.get('name', '?'))):20} {c.tool_flag(t)}", c.Q)

    def where(self, r):
        """Where a tool set was found, and any copy of the same name it hides (the first found is the one used)."""
        c = self.core
        hidden = [c.one_row(h) for h in r.get("hidden") or [] if isinstance(h, str)]
        return ([f"from {c.one_row(str(r.get('source', '?')))}"]
                + [f"{h} has a set of this name too, hidden by this one" for h in hidden])

    def pane(self, m, row):
        c, name = self.core, row.get("name")
        pane, d = row.get("pane"), row.get("dir")
        if not row.get("enabled"):
            m.note(f"switch it on first: /tools {c.clean(name)} on", c.W)
        elif not pane:
            m.note(f"tool set {c.clean(name)} has no pane", c.W)
        elif (m.hello or {}).get("remote"):
            m.note("tool set panes don't run in remote mode yet", c.W)
        elif not (isinstance(pane, str) and PANE_NAME.fullmatch(pane) and isinstance(d, str) and os.path.isabs(d)):
            m.note(f"tool set {c.clean(name)}: hoplon gave no usable pane", c.R)
        else:
            m.actions.append(("set_pane", name, os.path.join(d, pane)))

    def help(self, m):
        c = self.core
        on = [r for r in self.rows or [] if isinstance(r, dict) and r.get("enabled")]
        for r in on:
            m.note(f"  tool set {c.one_row(str(r.get('name')))}, {'; '.join(self.where(r))}")
            for cmd in r.get("tools") or []:
                if isinstance(cmd, dict):
                    m.note(f"    {c.one_row(str(r.get('name')))} › {c.one_row(str(cmd.get('name')))} "
                           f"({c.tool_flag(cmd)}) {c.one_row(str(cmd.get('describe', '')))}")

    def snapshot(self, m, view):
        c = self.core
        view["tool_sets"] = [{"name": c.one_row(str(r.get("name", "?"))),
                              "source": c.one_row(str(r.get("source", "?"))),
                              "hidden": [c.one_row(h) for h in r.get("hidden") or [] if isinstance(h, str)],
                              "tools": [{"name": c.one_row(str(t.get("name", "?"))), "flag": c.tool_flag(t),
                                         "asks": not t.get("auto")}
                                        for t in r.get("tools") or [] if isinstance(t, dict)],
                              "pane": bool(r.get("pane"))}
                             for r in self.rows or [] if isinstance(r, dict) and r.get("enabled")]

    # -- from a tool set's pane

    def request(self, m, role, msg):
        c, name = self.core, role.split(":", 1)[1]
        row = self.row(name)
        if not row or not row.get("enabled"):
            m.panes.append((role, {"type": "refused", "why": "this tool set is not on"}))
            return
        kind = msg.get("type")
        if kind == "run":
            tool, params = msg.get("tool"), msg.get("params", {})
            spec = self.tool_of(name, tool) if isinstance(tool, str) else None
            if spec is None or not isinstance(params, dict) or not all(
                    isinstance(k, str) and isinstance(v, str) for k, v in params.items()):
                m.panes.append((role, {"type": "ran", "id": msg.get("id"), "error": "no such tool"}))
                return
            if spec.get("access") != "read" or spec.get("as"):
                m.panes.append((role, {"type": "ran", "id": msg.get("id"),
                                       "error": "only read-only tools that run as you run from a pane"}))
                return
            self.n += 1
            rid = f"cs{self.n}"
            own = msg.get("id") if type(msg.get("id")) in (str, int) else None
            self.asked[rid] = (role, own)
            m.send({"type": "run", "id": rid, "set": name, "tool": tool, "params": params})
        elif kind == "insert" and isinstance(msg.get("text"), str) and 0 < len(msg["text"]) <= MAX_TEXT:
            m.panes.append(("prompt", {"type": "insert", "text": c.clean(msg["text"])}))
        elif kind == "attach" and isinstance(msg.get("text"), str) and 0 < len(msg["text"]) <= MAX_TEXT:
            label = msg.get("label") if isinstance(msg.get("label"), str) else "output"
            m.actions.append(("set_attach", name, c.clean(label)[:80], msg["text"]))

    # -- on screen

    def action(self, app, action):
        if action[0] == "set_attach":
            _, name, label, text = action
            body = self.core.editor_text(text)
            kept = app.edit(f"# From the {name} tool set's pane. EVERYTHING below is sent to the model as saved.\n"
                            f"# Remove anything you don't want it to see.\n{label}:\n```\n{body}\n```\n",
                            f"{name}: {label}", "sent to the model exactly as saved; nothing is added", "send nothing",
                            top_only=True)
            if kept is None or not kept.strip():
                app.m.note("nothing sent")
            else:
                app.m.attach(f"{name}: {label}", kept)
            return
        _, name, path = action
        if not app.shell or not app.state_dir:
            app.m.note("tool set panes need hoplon-tui", self.core.R)
            return
        pid = self.panes.get(name)
        dock = app.dock
        if pid and dock.alive(pid):            # a tab in the right column: on screen, it leaves; otherwise it comes
            if dock.tab(name) and dock.active == name and dock.shown():
                dock.remove(name)               # still running, parked: the same command brings it back
            elif dock.tab(name):
                dock.select(name)
            else:
                dock.add(name, pid, PANE_WIDTH)
            return
        run = (f"{shlex.quote(sys.executable)} {shlex.quote(path)}" if path.endswith(".py") else shlex.quote(path))
        cmd = (f"{run}; rc=$?; if [ $rc -ne 0 ]; then echo; echo \"the {name} pane ended with code $rc. "
               f"Press Enter.\"; read -r _; fi")
        tui = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        pid = app.shell.tmux("new-window", "-d", "-n", f"tab {name}",            # parked, until the dock shows it
                             "-e", f"HOPLON_TUI_STATE={app.state_dir}", "-e", f"HOPLON_TUI_SET={name}",
                             "-e", f"PYTHONPATH={tui}", "-e", "PYTHONDONTWRITEBYTECODE=1",
                             "-c", os.path.dirname(path), "-P", "-F", "#{pane_id}",
                             cmd).strip()
        if not pid:
            app.m.note(f"could not start the {name} pane", self.core.R)
            return
        self.panes[name] = pid
        app.shell.tmux("set", "-p", "-t", pid, "@hoplon_title", f"{name} · /tools {name} pane hides it")
        dock.add(name, pid, PANE_WIDTH)


FEATURE = ToolSets
