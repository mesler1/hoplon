"""/permissions: the rules in force (files, commands, edits) and where each comes from, read from hoplon's own state
each time, and a change to a path's mark (w writable, r read-only) for this session or, kept, for this project; a kept
choice can be removed, and the first time in a project hoplon asks once what is writable. Every change is asked here,
at your keyboard, and only then sent; the files pane's w and R keys send this feature the same request and change nothing themselves. A change the
model proposed, or a sub-agent, can't reach this: it is not a tool, and it is not in what they can send."""

from . import Feature
from .files import valid_path


class Permissions(Feature):
    name = "permissions"
    commands = {"/permissions": "[project] [w|r PATH] | remove PATH: the rules in force and where each comes from; w or "
                                "r marks a file (or PATH/ a folder) writable or read-only for this session, or with "
                                "project kept for this project; remove forgets a kept one; each after you approve it"}
    to_hoplon = ("/permissions",)
    needs = "permissions"
    cant = "show or change permissions"
    events = ("permissions", "permissions_first")
    requests = {"permission": ("files",)}
    MARKS = {"w": "writable", "-": "left out", "d": "data"}

    def __init__(self):
        self.info = None           # the last "permissions" event, as hoplon said it
        self.show = False          # print the next one (you typed /permissions, or a change was made)

    def looks(self, cmd, arg):
        return not arg             # the screen only reads: hoplon answers it even while it is replying

    def command(self, m, cmd, arg):
        words = arg.split(None, 1)
        scope = "session"
        if words and words[0] == "project" and len(words) == 2:
            scope, words = "project", words[1].split(None, 1)
        if not words and scope == "session":
            m.send({"type": "permissions"})
            self.show = True
        elif words and words[0] in ("w", "r") and len(words) == 2:
            path = words[1].strip()
            self.ask(m, words[0], path.rstrip("/") or path, path.endswith("/"), scope)
        elif words and words[0] == "remove" and len(words) == 2 and scope == "session":
            self.ask_remove(m, words[1].strip())
        else:
            m.note("usage: /permissions, /permissions [project] w PATH, /permissions [project] r PATH (PATH/ for a "
                   "folder) or /permissions remove PATH", self.core.R)

    def request(self, m, role, msg):
        """From the files pane: the same question, for the entry it is on. The pane's words are untrusted."""
        path, mark = msg.get("path"), msg.get("mark")
        if mark not in ("w", "r") or not valid_path(path) or path == ".":
            return
        files = m.feature("files")
        if files and files.shown and files.shown.get("kind") == "agent_copy":
            m.note("a sub-agent's copy can't be marked from here: permissions are for your folder and the work "
                   "copy", self.core.Q)
            return
        self.ask(m, mark, path, msg.get("folder") is True)

    def can_ask(self, m, project=False):
        c = self.core
        have = (m.hello or {}).get("features") or []
        if "permissions" not in have or (project and "permissions_save" not in have):
            m.note("this hoplon can't change permissions" + (" for a project" if project else ""), c.R)
        elif m.busy and m.exited is None:
            m.note("hoplon is replying: ask again when it is done", c.Q)
        elif m.ask is not None or m.pending:
            m.note("answer the question that is waiting first", c.Q)
        else:
            return True
        return False

    def ask(self, m, mark, path, folder, scope="session"):
        if self.can_ask(m, scope == "project"):
            m.ask_approval("permission", {"mark": mark, "path": path, "folder": folder, "scope": scope})

    def ask_remove(self, m, path):
        if self.can_ask(m, True):
            m.ask_approval("permission_remove", {"path": path})

    def answered(self, m, ask):
        """You said y: now, and only now, hoplon is asked."""
        if ask["kind"] == "permission_first":
            m.send({"type": "permissions", "first": []})
        elif ask["kind"] == "permission_remove":
            m.send({"type": "permissions", "remove": ask["path"]})
        else:
            m.send({"type": "permissions", "mark": ask["mark"], "path": ask["path"], "folder": ask["folder"],
                    **({"scope": "project"} if ask.get("scope") == "project" else {})})
        self.show = True

    def event(self, m, ev):
        if ev.get("type") == "permissions_first":
            # once, at the start, when someone is at the keyboard; a hoplon that can't keep the answer isn't asked
            if "permissions_save" in ((m.hello or {}).get("features") or []) and m.ask is None:
                m.ask_approval("permission_first", ev)
            return
        self.info = ev
        if isinstance(ev.get("result"), dict):      # a change was made: the marks the files pane shows are of the old rules
            m.panes.append(("files", {"type": "refresh"}))
        if not self.show:
            return
        self.show = False
        c = self.core
        res = ev.get("result")
        if isinstance(res, dict) and isinstance(res.get("note"), str):
            m.note(c.one_row(res["note"]), c.D)
        for pl in ev.get("files") if isinstance(ev.get("files"), list) else []:
            if not isinstance(pl, dict):
                continue
            m.note(f"{c.one_row(str(pl.get('label', '?')))}:", c.W)
            src = {str(x.get("path")): str(x.get("source")) for x in pl.get("writable_from") or []
                   if isinstance(x, dict)}
            writable = ", ".join(c.one_row(str(x)) + (f" ({c.one_row(src[str(x)])})" if str(x) in src else "")
                                 for x in pl.get("writable") or [])
            m.note(f"  writable: {writable or 'nothing'}" + (" (each edit asks)" if pl.get("asks")
                                                                else " (applied without asking)"))
            ro = [f"{c.one_row(str(r.get('pattern', '')))} ({c.one_row(str(r.get('source', '')))})"
                  for r in pl.get("read_only") or [] if isinstance(r, dict)]
            m.note("  read-only: " + ("; ".join(ro) or "none yet"))
            m.note("  hidden (always): " + ", ".join(c.one_row(str(x)) for x in pl.get("hidden") or []))
            if isinstance(pl.get("content_secret"), str):
                m.note("  looks secret: " + c.one_row(pl["content_secret"]))
            m.note("  data: does nothing in this release (kept for a later one)")
        cmd = ev.get("commands") if isinstance(ev.get("commands"), dict) else {}
        if cmd.get("sandboxed"):
            m.note("commands: in the sandbox" + ("; the model runs them itself" if cmd.get("runs_itself")
                                                 else "; you run what it proposes")
                   + ("; offline" if cmd.get("offline") else "; network ON, each run asks"))
        else:
            m.note("commands: not sandboxed; the model proposes, you run")
        edits = ev.get("edits") if isinstance(ev.get("edits"), dict) else {}
        m.note("edits: " + ("every edit and write asks" if edits.get("mode") != "approved-files"
                            else "further edits to files you approved apply without asking"))
        prof = [f"{c.one_row(str(x.get('path')))} {self.MARKS.get(x.get('mark'), '?')} ({c.one_row(str(x.get('source')))})"
                + (f", {c.one_row(str(x.get('effect')))}" if x.get("effect") else "")
                for x in ev.get("profile") or [] if isinstance(x, dict)]
        if prof:
            m.note("from your profile, for the start list of a work session (you review it first): " + "; ".join(prof))
        proj = ev.get("project") if isinstance(ev.get("project"), dict) else {}
        kept = [f"{'writable' if x.get('mark') == 'w' else 'read-only'} {c.one_row(str(x.get('path')))}"
                + (f" (ignored: {c.one_row(str(x.get('ignored')))})" if x.get("ignored") else "")
                for x in proj.get("saved") or [] if isinstance(x, dict)]
        m.note("kept for this project (outside it): " + ("; ".join(kept) or "nothing"))
        m.note(c.one_row(str(ev.get("own") or "")) + " · /permissions [project] w PATH or r PATH changes one, "
               "/permissions remove PATH forgets a kept one, after you say y", c.Q)


FEATURE = Permissions
