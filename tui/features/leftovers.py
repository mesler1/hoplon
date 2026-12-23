"""/leftovers: what hoplon made for sandboxes and jobs that is still there (samples folders, work session copies,
hoplon/work-N branches, sandbox containers, temp files, hoplon-tui's own folders and tmux servers), which are likely
stale and why, and the exact command that removes each. /leftovers clean has the core ask before hoplon removes the
stale ones it can remove safely (a feature can't build or answer an approval). /leftovers save puts the work in the
copies a hoplon that is gone left on new branches (it only adds branches). At start, hoplon says in one event if
there are such copies (crash_leftovers); this shows them as a notice, not a card, and points at the two commands."""

from . import Feature


def size(n):
    if not isinstance(n, (int, float)):
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def age(s):
    if not isinstance(s, (int, float)):
        return ""
    for span, unit in ((86400, "d"), (3600, "h"), (60, "min")):
        if s >= span:
            return f"{s // span:.0f} {unit} old"
    return f"{s:.0f} s old"


class Leftovers(Feature):
    name = "leftovers"
    commands = {"/leftovers": "[save|clean]: what hoplon made for sandboxes and jobs that is still there, what is "
                              "likely stale, and how to remove it; save puts the work in copies a hoplon left behind "
                              "on new branches; clean removes the safe stale ones after asking"}
    to_hoplon = ("/leftovers",)
    needs = "leftovers"
    cant = "list its leftovers"
    events = ("leftovers", "crash_leftovers")

    def __init__(self):
        self.then = None            # "show", "ask" (the user typed /leftovers clean) or "save" (/leftovers save)

    def looks(self, cmd, arg):
        return not arg

    def command(self, m, cmd, arg):
        if arg not in ("", "clean", "save"):
            m.note("usage: /leftovers, /leftovers save or /leftovers clean", self.core.R)
            return
        m.send({"type": "leftovers"})
        self.then = {"clean": "ask", "save": "save"}.get(arg, "show")

    def found(self, m, ev):
        """hoplon's start-up notice: copies a hoplon that is gone left, whose, and what each holds."""
        c = self.core
        self.unsafe(m, ev)
        items = [i for i in ev.get("items") or [] if isinstance(i, dict)]
        if not items:
            return
        n = len(items)
        m.note(f"▲ {n} cop{'y' if n == 1 else 'ies'} left by a hoplon that is no longer running (ended or killed):", c.W)
        for i in items[:10]:
            m.note(f"  {c.clean(str(i.get('what', '?')))}: {c.clean(str(i.get('holds', '')))}", c.W)
            m.note(f"      {c.clean(str(i.get('path', '')))}", c.Q)
        if n > 10:
            m.note(f"  … {n - 10} more (/leftovers lists them)", c.Q)
        m.note("/leftovers save puts their work on new branches (NAME-kept); /leftovers clean then removes the safe ones, "
               "after asking; nothing is removed unless you say so", c.Q)

    def unsafe(self, m, ev):
        """A state folder hoplon won't look in (it isn't safe), and why: one line each, the rest still listed."""
        for x in ev.get("unsafe_homes") or []:
            if isinstance(x, dict):
                m.note(f"▲ hoplon skipped {self.core.clean(str(x.get('path', '')))}, so copies there are not listed: "
                       f"{self.core.clean(str(x.get('why', '')))}", self.core.W)

    def event(self, m, ev):
        if ev.get("type") == "crash_leftovers":
            self.found(m, ev)
            return
        then, self.then = self.then, None
        if not then:
            return
        c = self.core
        self.unsafe(m, ev)
        for key, label in (("removed", "removed"),):
            if isinstance(ev.get(key), list) and ev[key]:
                m.note(f"{label} {len(ev[key])}", c.D)
        for x in ev.get("saved") or []:
            if isinstance(x, dict):
                m.note("saved " + (f"on branch {c.clean(str(x.get('branch')))}" if x.get("branch") else "(already on a branch)")
                       + f": {c.clean(str(x.get('path', '')))}", c.D)
                if isinstance(x.get("left_out"), list) and x["left_out"]:
                    m.note("  left out, outside its list (still in the copy until you remove it): "
                           + ", ".join(c.clean(str(q)) for q in x["left_out"][:10]), c.W)
        for x in ev.get("skipped") or []:
            if isinstance(x, dict) and then == "show":
                m.note(f"not done: {c.clean(str(x.get('why', '')))}", c.Q)
        for f in ev.get("failed") or []:
            if isinstance(f, dict):
                m.note(f"failed: {c.clean(str(f.get('id')))}: {c.clean(str(f.get('error')))}", c.R)
        items = [i for i in ev.get("items") or [] if isinstance(i, dict)]
        if then == "save":      # the listing came back: save the work in every stale copy that holds some
            ids = [i["id"] for i in items if i.get("stale") and i.get("saveable") and isinstance(i.get("id"), str)]
            if ids:
                m.send({"type": "leftovers", "action": "save", "ids": ids})
                self.then = "show"
            else:
                m.note("no copy holds work a branch lacks", c.Q)
            return
        self.show(m, items)
        safe = [i for i in items if i.get("safe") and isinstance(i.get("id"), str)]
        if then == "ask":
            if safe:
                m.ask_approval("leftovers_clean", {"ids": [i["id"] for i in safe]})
            else:
                m.note("nothing to remove safely", c.Q)

    def show(self, m, items):
        c = self.core
        if not items:
            m.note("nothing left over: no samples folders, work copies, hoplon/work-N branches, sandbox containers, "
                   "temp files or hoplon-tui folders", c.D)
            return
        stale = [i for i in items if i.get("stale")]
        m.note(f"left over: {len(items)} ({len(stale)} likely stale)")
        groups = {}
        for it in items:
            key = (it.get("kind"), it.get("what"), it.get("stale")) if it.get("stale") and it.get("safe") else id(it)
            groups.setdefault(key, []).append(it)
        for group in groups.values():
            it = group[0]
            head = c.clean(str(it.get("what", "?")))
            facts = ", ".join(x for x in (size(it.get("bytes")), age(it.get("age"))) if x)
            mark = "✗" if it.get("stale") else "·"
            m.note(f"  {mark} {f'{len(group)} × ' if len(group) > 1 else ''}{head}"
                   + (f"  [{facts}]" if facts and len(group) == 1 else ""), c.W if it.get("stale") else "")
            for g in group[:5]:
                m.note(f"      {c.clean(str(g.get('path', '')))}", c.Q)
            if len(group) > 5:
                m.note(f"      … {len(group) - 5} more", c.Q)
            if it.get("stale"):
                m.note(f"      likely stale: {c.clean(str(it['stale']))}", c.Q)
            if it.get("note"):
                m.note(f"      ! {c.clean(str(it['note']))}", c.R)
            if it.get("stale") and it.get("remove") and len(group) == 1:
                m.note(f"      remove: {c.clean(str(it['remove']))}")
        saveable = sum(1 for i in stale if i.get("saveable"))
        if saveable:
            m.note(f"/leftovers save puts the work of {saveable} cop{'y' if saveable == 1 else 'ies'} on new branches "
                   "(NAME-kept); then it can be removed safely")
        safe = sum(1 for i in stale if i.get("safe"))
        if safe:
            m.note(f"/leftovers clean removes the {safe} stale one{'s' if safe != 1 else ''} it can remove safely, "
                   "after asking" + (f"; {len(stale) - safe} need a look first (marked !)" if len(stale) > safe else ""))


FEATURE = Leftovers
