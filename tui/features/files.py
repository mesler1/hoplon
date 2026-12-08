"""/files: the working directory as a tree beside the conversation (tui/files.py), and what it can ask for: a listing,
a file in the pager, a file attached to your next message, its path in the input box, or a file marked ⚠ shown to you
and, if you say so, marked as holding no secrets (the core asks; hoplon refuses it if the file changed since).

The files pane never reads the disk. Listings and files come from hoplon, which applies its own checks (inside the
directory, nothing that holds credentials without a warning), and nothing reaches the model but an attachment you have
reviewed in your editor."""

from . import Feature

MAX_PATH = 4096
MAX_BATCH = 100            # files one s on a folder shows, then asks about


def valid_path(p):
    """A path as the files pane asks for it: "." or components joined by "/", relative, with no "..", no NUL."""
    return (isinstance(p, str) and 0 < len(p) <= MAX_PATH and "\0" not in p
            and (p == "." or (not p.startswith("/") and all(c not in ("", ".", "..") for c in p.split("/")))))


class Files(Feature):
    name = "files"
    commands = {"/files": "show or hide the file tree on the left"}
    needs = "files"
    cant = "list files"
    events = ("files", "file", "not_secret")
    requests = {"list": ("files",), "view": ("files",), "attach": ("files",), "insert": ("files",),
                "not_secret": ("files",)}
    actions = ("files", "file", "insert")

    def __init__(self):
        self.listing = []          # paths hoplon was asked to list, oldest first: its answers come in that order
        self.reading = []          # (path, "view" or "attach") of the files hoplon was asked to read
        self.batch = None          # s on a folder: {"folder", "want": {path: line numbers}, "got": [file events]}

    def command(self, m, cmd, arg):
        m.actions.append(("files",))

    def request(self, m, role, msg):
        kind, path = msg.get("type"), msg.get("path")
        if not valid_path(path):
            return
        features = (m.hello or {}).get("features") or []
        if m.hello is None:
            features = ["files", "read"]         # the pane starts with hoplon; its hello is on the way, and in order
        if kind == "insert":
            m.panes.append(("prompt", {"type": "insert", "text": path}))
            m.actions.append(("insert",))             # and go there, to type around it
        elif kind == "list":
            if "files" in features:
                self.listing.append(path)
                m.send({"type": "files", "path": path})
            else:
                m.panes.append(("files", {"type": "unavailable", "reason": "this hoplon can't list files"}))
        elif kind == "not_secret" and "not_secret" not in features:
            m.note("this hoplon can't mark files as holding no secrets", self.core.R)
        elif kind == "not_secret" and self.folder_rows(m, path) is not None:
            self.read_folder(m, path)
        elif "read" in features:
            self.reading.append((path, kind))
            # To mark it, you judge the real text: only the endpoint key is masked (it goes to this pane only).
            m.send({"type": "read", "path": path, **({"whole": True} if kind == "not_secret" else {})})
        else:
            m.note(f"this hoplon can't read files, so it can't {kind} {self.core.clean(path)}", self.core.R)

    def folder_rows(self, m, path):
        """s on a folder: the files /secrets' last report found in it that can be marked, or None if it isn't one."""
        sec = m.feature("secrets")
        rows = sec.flagged(path) if sec else []
        return rows or None

    def read_folder(self, m, path):
        """Read each flagged file in the folder whole, to show them all before asking once."""
        if self.batch:
            m.note("still reading the files of " + self.core.clean(self.batch["folder"]), self.core.Q)
            return
        rows = self.folder_rows(m, path)[:MAX_BATCH]
        self.batch = {"folder": path, "want": {r["path"]: r["lines"] for r in rows}, "got": []}
        for r in rows:
            self.reading.append((r["path"], "not_secret_batch"))
            m.send({"type": "read", "path": r["path"], "whole": True})

    def batch_got(self, m, path, ev):
        """A file of a folder's batch arrived (ev None: hoplon couldn't read it); when all have, show and ask."""
        b = self.batch
        if not b or path not in b["want"]:
            return
        if ev is not None:
            b["got"].append(ev)
        b["want"][path] = None
        if any(v is not None for v in b["want"].values()):
            return
        self.batch = None
        m.actions.append(("file", "not_secret_batch", {"folder": b["folder"], "files": b["got"]}))

    def event(self, m, ev):
        path = ev.get("path")
        if ev.get("type") == "not_secret":
            marked = []
            for x in ev.get("marked") if isinstance(ev.get("marked"), list) else []:
                if isinstance(x, dict) and isinstance(x.get("path"), str):
                    marked.append(x["path"])
                    m.note(f"{self.core.clean(x['path'])}: marked as holding no secrets, until it changes")
            if marked:                               # the tree lists their folders again, so their ⚠ goes
                sec = m.feature("secrets")
                if sec:
                    sec.rows = [r for r in sec.rows if r["path"] not in marked or r["why"] != "content"]
                m.panes.append(("files", {"type": "unflag", "paths": marked}))
        elif ev.get("type") == "files":
            if path in self.listing:             # an answer to something we asked for, and only that
                self.listing.remove(path)
                m.panes.append(("files", {"type": "listing", "path": path, "entries": ev.get("entries"),
                                          "truncated": ev.get("truncated") is True}))
        else:
            purpose = next((p for f, p in self.reading if f == path), None)
            if purpose == "not_secret_batch":
                self.reading.remove((path, purpose))
                self.batch_got(m, path, ev)
            elif purpose:
                self.reading.remove((path, purpose))
                m.actions.append(("file", purpose, ev))

    def error(self, m, ev):
        """hoplon refused a listing or a read of ours. True if so, and nothing else is: other errors are the core's."""
        if ev.get("code") != "bad_path":
            return False
        path, message = ev.get("path"), str(ev.get("message", ""))
        if path is not None:
            purpose = next((p for f, p in self.reading if f == path), None)
            if purpose:
                self.reading.remove((path, purpose))
                doing = "show" if purpose == "not_secret_batch" else purpose
                m.note(f"cannot {doing} {self.core.clean(path)}: {self.core.clean(message)}", self.core.R)
                if purpose == "not_secret_batch":
                    self.batch_got(m, path, None)
                return True
            return False
        for p in self.listing:                   # a listing error names the path only in its message
            if message.startswith(f"cannot list {p}: "):
                self.listing.remove(p)
                m.panes.append(("files", {"type": "listing", "path": p, "error": message[len(f"cannot list {p}: "):]}))
                return True
        return False

    def action(self, app, action):
        if action[0] == "files":
            app.toggle_pane(app.files, "files", app.FILES_JOIN, "file tree")
        elif action[0] == "insert":
            if app.prompt and app.shell:
                app.shell.tmux("select-pane", "-t", app.prompt)
        elif action[1] == "view":
            self.view(app, action[2])
        elif action[1] == "not_secret_batch":
            self.ask_batch(app, action[2])
        elif action[1] == "not_secret":
            ev = action[2]
            if not ev.get("secret") or not isinstance(ev.get("sha256"), str):
                app.m.note(f"{self.core.clean(str(ev.get('path')))}: hoplon doesn't take it for a secret now")
                return
            if not self.view(app, ev, whole=True):      # you see it first, then the core asks
                app.m.note(f"{self.core.clean(str(ev.get('path')))}: not marked, as it couldn't be shown",
                           self.core.R)
                return
            app.m.ask_approval("not_secret", ev)
        else:
            self.attach(app, action[2])

    def ask_batch(self, app, batch):
        """Every flagged file of a folder in the pager, the lines that look secret first, each file whole after them;
        then one question for all of them. Only files hoplon still takes for secrets are asked about."""
        c = self.core
        files = [ev for ev in batch["files"] if ev.get("secret") and isinstance(ev.get("sha256"), str)
                 and isinstance(ev.get("path"), str)]
        if not files:
            app.m.note(f"{c.clean(batch['folder'])}: nothing in it looks like a secret now")
            return
        sec = app.m.feature("secrets")
        lines_of = {r["path"]: r["lines"] for r in (sec.rows if sec else [])}
        head = [f"{len(files)} file{'s' if len(files) != 1 else ''} in {batch['folder']}/ that hoplon thinks hold "
                "secrets, shown as they are (only the endpoint key would be masked), so you can judge whether any "
                "are real. First the lines that look secret, then each file whole.", ""]
        body = []
        for ev in files:
            text = str(ev.get("text", ""))
            rows = text.split("\n")
            head.append(f"{ev['path']}")
            for n in lines_of.get(ev["path"], [])[:20]:
                if n <= len(rows):
                    head.append(f"  {n:>5} | {rows[n - 1].strip()}")
            body += ["", "=" * 60, f"{ev['path']} · {ev.get('size')} bytes", "=" * 60, text]
        if not app.view_text("\n".join(c.clean(ln) for ln in "\n".join(head + body).split("\n"))):
            app.m.note(f"{c.clean(batch['folder'])}: nothing marked, as the files couldn't be shown", c.R)
            return
        app.m.ask_approval("not_secret", {"folder": batch["folder"],
                                          "marks": [{"path": ev["path"], "sha256": ev["sha256"]} for ev in files]})

    def view(self, app, ev, whole=False):
        """The file in the pager: cleaned, so nothing in it reaches the terminal raw."""
        head = [f"{ev.get('path')} · {ev.get('size')} bytes"]
        if whole:
            head.append("hoplon thinks this file holds secrets. It is shown as it is (only the endpoint key would be "
                        "masked), so you can judge whether they are real")
        elif ev.get("secret"):
            head.append("hoplon thinks this file holds secrets; masked: " + self.masked(ev))
        text = "\n".join(head) + "\n\n" + str(ev.get("text", ""))
        return app.view_text("\n".join(self.core.clean(ln) for ln in text.split("\n")))

    def masked(self, ev):
        counts = ev.get("redacted") if isinstance(ev.get("redacted"), dict) else {}
        return ", ".join(f"{n} {self.core.clean(k)}" for k, n in counts.items()) or "nothing it recognised"

    def attach(self, app, ev):
        """The file in your editor first, like shell context: what you save goes with your next message."""
        path = self.core.one_row(str(ev.get("path")))
        warn = ("# hoplon thinks this file holds secrets (masked: " + self.masked(ev) + "). Check it before saving.\n"
                if ev.get("secret") else "")
        body = self.core.editor_text(ev.get("text", ""))
        text = (warn + "# EVERYTHING below is sent to the model as saved. Remove anything you don't want it to see.\n"
                f"File {path}:\n```\n{body}\n```\n")
        kept = app.edit(text, f"file {path}", "sent to the model exactly as saved; nothing is added", "send nothing",
                        top_only=True)
        if kept is None or not kept.strip():
            app.m.note("nothing sent")
        else:
            app.m.attach(f"file {path}", kept)


FEATURE = Files
