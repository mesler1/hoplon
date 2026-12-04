"""/readonly: the files the model may not change: the project's .hoplon/read-only and the profile's read_only,
as .gitignore patterns. hoplon refuses the model's edits and writes to them, mounts them read-only in sandboxed runs,
and won't merge a work session that changed one; this shows the list and adds to the project's."""

from . import Feature


class ReadOnly(Feature):
    name = "readonly"
    commands = {"/readonly": "[add PATTERN]: files the model may not change (patterns as in .gitignore); add puts "
                             "one in the project's .hoplon/read-only"}
    to_hoplon = ("/readonly",)
    needs = "readonly"
    cant = "keep files read-only"
    events = ("readonly",)

    def __init__(self):
        self.info = None           # {"file", "rules": [{"pattern", "source"}]}, as hoplon last said
        self.show = False          # print the next readonly event (the user typed /readonly)

    def current(self, m):
        info = self.info if self.info is not None else (m.hello or {}).get("read_only")
        return info if isinstance(info, dict) else {"file": ".hoplon/read-only", "rules": []}

    def looks(self, cmd, arg):
        return not arg              # the list is shown from what hoplon last said: no message, any time

    def command(self, m, cmd, arg):
        words = arg.split(None, 1)
        if not words:
            self.note(m)
            return
        if words[0] != "add" or len(words) != 2:
            m.note("usage: /readonly or /readonly add PATTERN", self.core.R)
            return
        m.send({"type": "readonly", "add": words[1].strip()})
        self.show = True

    def note(self, m, added=None):
        c, info = self.core, self.current(m)
        if added:
            m.note(f"added {c.clean(added)} to {c.clean(info.get('file') or '.hoplon/read-only')}", c.D)
        rules = [r for r in info.get("rules") or [] if isinstance(r, dict)]
        if not rules:
            m.note("read-only: nothing yet besides .hoplon/read-only itself · /readonly add PATTERN (as in "
                   ".gitignore, such as data/ or *.h5); your profile's read_only adds more")
            return
        m.note("read-only: the model can't edit or write these, sandboxed runs see them read-only, and a work "
               "session that changed one isn't merged:", c.W)
        for r in rules:
            m.note(f"  {c.clean(str(r.get('pattern', '')))}  ({c.clean(str(r.get('source', '')))})")

    def event(self, m, ev):
        self.info = {"file": ev.get("file"), "rules": ev.get("rules") if isinstance(ev.get("rules"), list) else []}
        if self.show:
            self.show = False
            self.note(m, ev.get("added"))

    def snapshot(self, m, view):
        view["read_only"] = [self.core.clean(str(r.get("pattern", ""))) for r in self.current(m).get("rules") or []
                             if isinstance(r, dict)]


FEATURE = ReadOnly
