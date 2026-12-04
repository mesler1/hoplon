"""/memory: list, inspect, edit, forget, and review deferred cross-session memories."""

import re

from . import Feature

_SCOPES = ("user", "project")
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")


def parse_ref(text):
    if not isinstance(text, str) or "/" not in text:
        return None
    scope, name = text.split("/", 1)
    if scope in _SCOPES and _NAME_RE.fullmatch(name):
        return scope, name
    return None


class Memory(Feature):
    name = "memory"
    commands = {"/memory": "list memories · /memory show|edit|forget SCOPE/NAME · /memory review"}
    to_hoplon = ("/memory",)
    needs = "memory"
    cant = "manage cross-session memories"
    events = ("memory",)
    actions = ("memory_edit",)

    def __init__(self):
        self.rows = None
        self._show_list = False
        self._edit_after_show = None
        self.pending_work = []

    def _current_rows(self, m):
        if self.rows is not None:
            return self.rows
        h = (m.hello or {}).get("memories")
        return h if isinstance(h, list) else None

    def looks(self, cmd, arg):
        return not arg or arg.split()[0] == "show"

    def command(self, m, cmd, arg):
        core = self.core
        if not arg:
            self._show_list = True
            m.send({"type": "memory"})
            return
        words = arg.split()
        sub = words[0]
        if sub == "review" and len(words) == 1:
            if not self.pending_work:
                m.note("no deferred work-session memories waiting for review", core.Q)
            else:
                self.ask_next_deferred(m)
            return
        if len(words) != 2 or sub not in ("show", "edit", "forget"):
            m.note("usage: /memory, /memory show SCOPE/NAME, /memory edit SCOPE/NAME, /memory forget SCOPE/NAME, or /memory review", core.R)
            return
        ref = parse_ref(words[1])
        if not ref:
            m.note("memory name must be user/NAME or project/NAME (lowercase letters, digits, '-' or '_')", core.R)
            return
        scope, name = ref
        if sub == "show":
            self._edit_after_show = None
            m.send({"type": "memory", "action": "show", "scope": scope, "name": name})
        elif sub == "edit":
            if m.remote() and scope == "user":
                m.note("in remote mode, user-scope memories live on your local machine; edit them locally", core.R)
                return
            rows = self._current_rows(m) or []
            if any(r.get("scope") == scope and r.get("name") == name for r in rows):
                self._edit_after_show = (scope, name)
                m.send({"type": "memory", "action": "show", "scope": scope, "name": name})
            else:
                m.actions.append(("memory_edit", scope, name, f"# {name}\n\n"))
        elif sub == "forget":
            if m.remote() and scope == "user":
                m.note("in remote mode, user-scope memories live on your local machine; forget them locally", core.R)
                return
            m.ask_approval("memory_forget", {"scope": scope, "name": name})

    def event(self, m, ev):
        core = self.core
        rows = ev.get("memories")
        if isinstance(rows, list):
            self.rows = rows
        action = ev.get("action")
        if action == "show":
            scope, name = ev.get("scope", "?"), ev.get("name", "?")
            text = str(ev.get("text", ""))
            if self._edit_after_show == (scope, name):
                self._edit_after_show = None
                m.actions.append(("memory_edit", scope, name, text))
                return
            m.note(f"memory {core.one_row(str(scope))}/{core.one_row(str(name))} ({core.one_row(str(ev.get('status', '?')))}) — "
                   f"{core.one_row(str(ev.get('source', '')))}", core.A)
            if ev.get("secret"):
                m.note("  [!] looks like it holds a secret; not loaded for the model", core.R)
            for ln in text.splitlines():
                m.note("  " + ln)
            return
        if action == "save":
            verb = "updated" if ev.get("existed") else "saved"
            m.note(f"{verb} and blessed memory {core.one_row(str(ev.get('scope', '?')))}/{core.one_row(str(ev.get('name', '?')))}", core.D)
            return
        if action == "forget":
            m.note(f"forgot memory {core.one_row(str(ev.get('scope', '?')))}/{core.one_row(str(ev.get('name', '?')))}", core.W)
            return
        if not self._show_list:
            return
        self._show_list = False
        cur = self.rows or []
        if not cur:
            m.note("no memories yet (the model can propose one with propose_memory; you approve it on a card)", core.Q)
            return
        for r in cur:
            key = core.one_row(str(r.get("key", "?")))
            st = core.one_row(str(r.get("status", "?")))
            title = core.one_row(str(r.get("title", "")))
            stale = f"  [stale?: {', '.join(core.one_row(str(p)) for p in r['stale'])}]" if r.get("stale") else ""
            sec = "  [secret: not loaded]" if r.get("secret") else ""
            role = core.R if r.get("secret") or st == "changed" else ("" if r.get("blessed") else core.Q)
            m.note(f"  {key:26} {st:10} {title}{stale}{sec}", role)
            if not r.get("blessed") and st not in ("bad name", "invalid") and r.get("path"):
                m.note(f"    bless: hoplon --bless {core.one_row(str(r['path']))}", core.Q)

    def error(self, m, ev):
        if ev.get("code") == "memory" and self._edit_after_show is not None:
            self._edit_after_show = None
            m.note(f"memory: {self.core.clean(ev.get('message', ''))}", self.core.R)
            return True
        return False

    def action(self, app, action):
        if action[0] == "memory_edit":
            _, scope, name, text = action
            edited = app.edit_markdown(text, f"Memory {scope}/{name}")
            if edited is None or not edited.strip():
                app.m.note(f"memory {scope}/{name}: cancelled", self.core.Q)
            else:
                app.m.send({"type": "memory", "action": "save", "scope": scope, "name": name, "text": edited})

    def queue_work_memories(self, m, items):
        core = self.core
        valid = [it for it in items if isinstance(it, dict) and it.get("scope") in _SCOPES and isinstance(it.get("name"), str)]
        if not valid:
            return
        self.pending_work.extend(valid)
        n = len(self.pending_work)
        m.note(f"{n} memory proposal{'s' if n != 1 else ''} deferred during the work session"
               + (" (/memory review when ready)" if m.ask else ""), core.W)
        if not m.ask:
            self.ask_next_deferred(m)

    def ask_next_deferred(self, m):
        core = self.core
        if not self.pending_work or m.ask:
            return
        cand = self.pending_work[0]
        key = f"{core.one_row(str(cand.get('scope', '?')))}/{core.one_row(str(cand.get('name', '?')))}"
        verb = "Update" if cand.get("exists") else "Save"
        m.note(f"deferred memory ({len(self.pending_work)} left): {verb} {key} — {core.one_row(str(cand.get('reason', '')))}", core.A)
        m.note(f"  model says from: {core.one_row(str(cand.get('provenance', '')))}", core.Q)
        recent = ", ".join(core.one_row(str(s)) for s in cand.get("recent_sources") or ()) or "none recorded"
        m.note(f"  turn sources:    {recent}", core.Q)
        body = cand.get("diff") if cand.get("exists") and cand.get("diff") else cand.get("text", "")
        for ln in str(body).splitlines()[:20]:
            m.note("  " + ln)
        m.ask = {"kind": "memory_defer", "cand": cand,
                 "question": f"{verb} and bless deferred memory {key}?"}

    def answer_deferred(self, app, ask, k):
        m, core = app.m, self.core
        if k not in ("y", "e", "n", "\x1b"):
            return
        m.ask = None
        cand = ask["cand"]
        if self.pending_work and self.pending_work[0] is cand:
            self.pending_work.pop(0)
        scope, name = cand["scope"], cand["name"]
        if k == "y":
            m.send({"type": "memory", "action": "save", "scope": scope, "name": name, "text": cand["text"]})
        elif k == "e":
            edited = app.edit_markdown(cand["text"], f"Memory {scope}/{name}")
            if edited is not None and edited.strip():
                m.send({"type": "memory", "action": "save", "scope": scope, "name": name, "text": edited})
            else:
                m.note(f"deferred memory {scope}/{name}: declined", core.Q)
        else:
            m.note(f"deferred memory {scope}/{name}: declined", core.Q)
        if self.pending_work:
            self.ask_next_deferred(m)

    def snapshot(self, m, view):
        rows = self._current_rows(m)
        if rows is None and not self.pending_work:
            return
        rows = rows or []
        user_n = sum(1 for r in rows if r.get("scope") == "user" and r.get("blessed") and not r.get("secret"))
        proj_n = sum(1 for r in rows if r.get("scope") == "project" and r.get("blessed") and not r.get("secret"))
        unblessed = sum(1 for r in rows if not r.get("blessed") and r.get("status") not in ("bad name", "invalid"))
        secret = sum(1 for r in rows if r.get("secret"))
        stale = sum(1 for r in rows if r.get("blessed") and r.get("stale"))
        if user_n or proj_n or unblessed or secret or self.pending_work:
            view["memory"] = {"user": user_n, "project": proj_n, "unblessed": unblessed,
                              "secret": secret, "stale": stale, "deferred": len(self.pending_work)}


FEATURE = Memory
