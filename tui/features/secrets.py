"""/secrets: the files a sandboxed run here would show empty because they look like secrets, and why, from hoplon's own
scan (the sandbox's). It lists them in the conversation and opens the file tree on just those files, where Enter shows
one, s marks one as holding no secrets after showing it whole, and s on a folder shows every flagged file in it, then
asks once (the Files feature reads them; the core asks; hoplon refuses a file that changed since you saw it).

Only hoplon's report says which files are flagged: the files pane sends a folder's path and nothing more."""

from . import Feature

MAX_FILES = 500             # entries kept from a report (the sandbox hides at most SANDBOX_MASKS)
SHOWN = 8                   # files listed per group in the conversation, before "and N more"

GROUPS = (
    ("content", "look as if they hold secrets", "in the file tree, Enter shows one, s marks one that holds none, "
                                                "s on a folder shows all of its, then asks once"),
    ("endpoint_key", "hold the endpoint's key", "always hidden"),
    ("git", "are git folders: their history holds every file ever committed", "always hidden, so git finds no "
                                                                            "repository in a sandboxed run"),
    ("name", "are secrets by their name (.env, id_rsa, *.key, .ssh/ …)", "always hidden"),
    ("unlisted", "are folders hoplon can't list, so can't check", "always hidden; chmod u+r one to have it checked"),
    ("excused", "you marked as holding none, so the sandbox shows them", "remove an entry from not-secret.json to be "
                                                                         "asked again"),
)


def row_of(raw):
    """One entry of hoplon's report, checked, or None."""
    if not isinstance(raw, dict) or not isinstance(raw.get("path"), str) or not raw["path"]:
        return None
    if raw.get("why") not in {g[0] for g in GROUPS}:
        return None
    lines = raw.get("lines") if isinstance(raw.get("lines"), list) else []
    counts = raw.get("counts") if isinstance(raw.get("counts"), dict) else {}
    return {"path": raw["path"], "why": raw["why"], "dir": raw.get("dir") is True,
            "lines": [n for n in lines if type(n) is int and n > 0][:200],
            "counts": {str(k): n for k, n in counts.items() if type(n) is int}}


class Secrets(Feature):
    name = "secrets"
    commands = {"/secrets": "the files a sandboxed run would show empty because they look like secrets, and why; "
                            "review them in the file tree and mark the ones that hold none"}
    to_hoplon = ("/secrets",)
    needs = "secrets"
    cant = "list the files it hides from the sandbox"
    events = ("secrets",)
    actions = ("secrets_review",)

    def __init__(self):
        self.rows = []              # the last report: what the files pane's review mode shows, and s on a folder marks
        self.asked = False

    def command(self, m, cmd, arg):
        if arg:
            m.note("usage: /secrets", self.core.R)
            return
        m.send({"type": "secrets"})
        self.asked = True

    def flagged(self, under=None):
        """The files of the last report you can mark, all of them or those in folder under."""
        rows = [r for r in self.rows if r["why"] == "content"]
        if under is None or under == ".":
            return rows
        return [r for r in rows if r["path"].startswith(under + "/")]

    def event(self, m, ev):
        raw = ev.get("files") if isinstance(ev.get("files"), list) else []
        self.rows = [r for r in (row_of(x) for x in raw[:MAX_FILES]) if r]
        if not self.asked:
            return
        self.asked = False
        c = self.core
        hidden = [r for r in self.rows if r["why"] != "excused"]
        if not self.rows:
            m.note("nothing here looks like a secret: a sandboxed run sees every file", c.D)
            return
        m.note(f"a sandboxed run here shows {len(hidden)} file{'s' if len(hidden) != 1 else ''} empty"
               if hidden else "a sandboxed run here hides nothing")
        for why, head, hint in GROUPS:
            group = [r for r in self.rows if r["why"] == why]
            if not group:
                continue
            m.note(f"  {len(group)} {head}: {hint}", c.W if why == "content" else c.Q)
            for r in group[:SHOWN]:
                facts = ", ".join(f"{n} {c.clean(k)}" for k, n in r["counts"].items())
                where = (" · line " if len(r["lines"]) == 1 else " · lines ") + ", ".join(map(str, r["lines"][:6])) \
                    + (" …" if len(r["lines"]) > 6 else "") if r["lines"] else ""
                m.note(f"      {c.clean(r['path'])}{'/' if r['dir'] else ''}" + (f"  ({facts})" if facts else "")
                       + where, c.Q)
            if len(group) > SHOWN:
                m.note(f"      … and {len(group) - SHOWN} more", c.Q)
        if self.flagged():
            m.panes.append(("files", {"type": "flagged", "paths": [r["path"] for r in self.flagged()]}))
            m.actions.append(("secrets_review",))

    def action(self, app, action):
        if app.files:
            app.toggle_pane(app.files, "files", app.FILES_JOIN, "file tree", want=True)


FEATURE = Secrets
