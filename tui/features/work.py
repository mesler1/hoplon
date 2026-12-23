"""/work: a work session. The model plans, you approve the plan, then it codes and tests each item on a branch of its
own, in a copy of the repository, and commits it. Shown as notes in the conversation and a WORK section in the info
panel; the branch is yours to review and merge when it ends."""

import time

from . import Feature


def allow_arg(arg):
    """The PATH of `allow PATH`, or None: exactly one word after allow, so a task that begins with it is a task."""
    words = arg.split()
    return words[1] if len(words) == 2 and words[0] == "allow" else None


ABORT_WORDS = ("abort", "stop", "cancel")      # alone after /work, they end the session like "end"


def items_of(ev):
    """The plan's items from an event, keeping only well-formed ones: hoplon sends a list of objects."""
    items = ev.get("items")
    return [it for it in items if isinstance(it, dict)] if isinstance(items, list) else []


def number(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def took(secs):
    """A duration as the WORK section shows it: 42s, 4m12s, 1h05m."""
    secs = max(int(secs), 0)
    if secs < 60:
        return f"{secs}s"
    if secs < 3600:
        return f"{secs // 60}m{secs % 60:02d}s"
    return f"{secs // 3600}h{secs // 60 % 60:02d}m"


def size_text(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def word(v):
    """A field hoplon sends as a short string (a role, a status): anything else counts as none."""
    return v if isinstance(v, str) else None


class Work(Feature):
    name = "work"
    commands = {"/work": "TASK: the model plans, then codes, tests and commits each item on a branch of its own "
                         "· /work shows it · /work end (or abort, stop, cancel) stops it, even mid-reply "
                         "· /work allow PATH makes a file or folder/ writable (a temporary tree)",
                "/merge": "a finished work session's branch into yours, once git finds no conflict · /merge diff "
                          "first · /merge BRANCH when several wait"}
    needs = "work"
    cant = "run work sessions"
    events = ("work", "merge", "work_setup", "agent", "done")
    actions = ("work_diff", "work_setup_edit")

    def __init__(self):
        self.info = None           # the session's last state from hoplon, while one is on
        self.last = None           # how the last one ended, for /work after it
        self.starting = False      # /work TASK was sent and hoplon hasn't said started, or refused, yet
        self.ending = False        # /work end was sent and hoplon hasn't answered yet
        self.since = None          # time.monotonic() when the session started
        self.item_since = None     # ... and when the current item did
        self.took = {}             # item number -> seconds it took, once it moved on
        self.waiting = []          # the ended sessions' branches, while hoplon can merge them, newest last: branch, commands
        self.setup = None          # a folder that isn't a git repository, being set up: task, mode, offers

    def command(self, m, cmd, arg):
        core = self.core
        if cmd == "/merge":
            words = arg.split()
            diff = bool(words) and words[0] == "diff"
            names = words[1:] if diff else words
            if len(names) > 1:
                m.note("usage: /merge [BRANCH], or /merge diff [BRANCH] to look first", core.R)
            elif "merge" not in ((m.hello or {}).get("features") or []):
                m.note("this hoplon can't merge a work session's branch: merge it yourself", core.R)
            elif not names and len(self.waiting) > 1:
                self.which(m, diff)
            elif m.busy:
                m.wait_for_reply(f"/merge {arg}".strip())
            else:
                m.send({"type": "merge", **({"diff": True} if diff else {}), **({"branch": names[0]} if names else {})})
            return
        path = allow_arg(arg)
        if path is not None:
            self.allow(m, path)
            return
        if arg.lower() in ABORT_WORDS:      # never a task: they end the session, or say none is on
            arg = "end"
        if not arg:
            self.show(m)
        elif arg == "end" and self.info is None and not self.starting:
            m.note("no work session is on", core.Q)
        elif arg == "end" and m.exited is None and (not m.busy or m.can_halt()):
            if m.busy:
                m.note("ending the work session: hoplon stops its turn first, then commits what is there", core.W)
            self.ending = True
            m.send({"type": "work_end"})
        elif m.busy and m.exited is None and self.info is None:
            m.wait_for_reply(f"/work {arg}")
        elif m.busy or m.exited is not None:
            m.note("/work has to wait until hoplon finishes this reply (Ctrl-C stops a long one)", core.W)
        elif self.info is not None:
            m.note("a work session is on: send a message to go on with it, or /work end", core.W)
        else:
            m.turn += 1
            m.add(core.UserMsg(f"/work {arg}"))
            m.busy = True
            self.starting = True
            m.send({"type": "work", "task": arg})

    def asked(self):
        """The newest branch to end that you haven't answered the merge question for, or None."""
        return next((w for w in reversed(self.waiting) if not w.get("kept")), None)

    def which(self, m, diff):
        """/merge with several branches waiting and none named: list them and say how to choose; never guess."""
        m.note(f"{len(self.waiting)} branches are waiting to merge, oldest first:", self.core.W)
        for w in self.waiting:
            m.note(f"  {self.core.one_row(w['branch'])}")
        m.note(f"/merge{' diff' if diff else ''} BRANCH picks one", self.core.Q)

    def allow(self, m, path):
        """/work allow PATH: you make a file, or a folder (PATH/), writable for the rest of the session."""
        core = self.core
        if "work_allow" not in ((m.hello or {}).get("features") or []):
            m.note("this hoplon can't allow a path during a work session", core.R)
        elif self.info is None:
            m.note("no work session is on", core.Q)
        elif not self.info.get("writable") and self.info.get("writable") != []:
            m.note("this work session isn't in a temporary tree: there is no list of writable paths", core.Q)
        elif m.busy and m.exited is None:
            m.wait_for_reply(f"/work allow {path}")
        else:
            m.send({"type": "work_allow", "path": path})

    def show(self, m):
        core, w = self.core, self.info
        if w is None:
            m.note("no work session is on · /work TASK starts one" if self.last is None else
                   f"the last work session ended: {self.last}", core.Q)
            self.show_waiting(m)
            return
        m.note(f"work session on branch {core.one_row(w.get('branch', '?'))} · {self.status(w)}", core.A)
        for it in items_of(w):
            m.note(self.item_line(it, w.get("current")))
            chk = it.get("check")
            if isinstance(chk, str) and chk.strip():
                m.note(f"      check: {core.one_row(chk)}", core.Q)
        if isinstance(w.get("writable"), list):
            m.note("writable: " + ", ".join(core.one_row(str(x)) for x in w["writable"][:30]) +
                   " · /work allow PATH adds one", core.Q)
        m.note("/work end stops it; what's committed stays on the branch", core.Q)
        self.show_waiting(m)

    def show_waiting(self, m):
        if self.waiting:
            m.note(f"waiting to merge ({len(self.waiting)}): "
                   + ", ".join(self.core.one_row(w["branch"]) for w in self.waiting) + " · /merge BRANCH", self.core.Q)

    def status(self, w):
        items = items_of(w)
        done = sum(1 for it in items if it.get("status") == "done")
        cur, role = number(w.get("current")), word(w.get("role"))
        if not items:
            return "planning"
        doing = {"review": f"planner reviews item {cur}", "plan": "planning"}.get(role, f"on item {cur}")
        return f"{done} of {len(items)} done" + (f" · {doing}" if cur else "")

    def item_line(self, it, current):
        row = self.core.one_row
        mark = {"done": "✓", "left out": "✗"}.get(word(it.get("status")), "▸" if it.get("n") == current else "·")
        commit = f"  {row(it['commit'])[:7]}" if it.get("commit") else ""
        n = number(it.get("n"))
        spent = self.took.get(n) if word(it.get("status")) == "done" else None
        return f"{mark} {n if n is not None else '?':>2}. {row(it.get('title', ''))}{commit}" + \
            (f" · {took(spent)}" if spent is not None else "")

    def clock(self, w):
        """How long the current item and the whole session have run: "item 3 4m12s · all 18m05s"."""
        if self.since is None:
            return ""
        now, cur = time.monotonic(), number(w.get("current"))
        part = f"item {cur} {took(now - self.item_since)} · " if cur and self.item_since is not None else ""
        return f"{part}all {took(now - self.since)}"

    def merged(self, m, ev):
        """hoplon's answer to merge: the diff to look at, or the branch merged."""
        core = self.core
        keep = ev.get("waiting")        # hoplon's own list of what is waiting, after this answer
        if isinstance(keep, list) and all(isinstance(x, str) for x in keep):
            self.waiting = [w for w in self.waiting if w["branch"] in {core.clean(x) for x in keep}]
        if "diff" in ev:
            outside = [core.one_row(str(x)) for x in ev["outside"]] if isinstance(ev.get("outside"), list) else []
            if outside:     # the diff itself starts with this too; said here as well so it isn't only in the pager
                m.note(f"[!] NOT MERGEABLE: {core.one_row(str(ev.get('branch', '?')))} changes {len(outside)} "
                       f"path{'s' if len(outside) != 1 else ''} its plan didn't let the sub-agent write: "
                       + ", ".join(outside[:10]) + (" …" if len(outside) > 10 else "") + " · /merge refuses it", core.R)
            m.actions.append(("work_diff", str(ev["diff"])))
            return
        self.waiting = [w for w in self.waiting if w["branch"] != core.clean(str(ev.get("branch", "")))]
        if isinstance(ev.get("copied"), list):
            self.copied(m, ev)
        else:
            m.note(f"merged {core.one_row(str(ev.get('branch', '?')))} into {core.one_row(str(ev.get('merged', '?')))}"
                   f" as {core.one_row(str(ev.get('commit', '?')))[:12]}, and deleted the branch", core.D)
        mf = m.feature("memory")
        if mf and mf.pending_work and not m.ask:
            mf.ask_next_deferred(m)

    def copied(self, m, ev):
        """hoplon's answer to merge for a temporary tree: what it copied into your folder, and what it left."""
        core, row = self.core, self.core.one_row
        done, skipped = ev.get("copied") or [], ev.get("skipped") if isinstance(ev.get("skipped"), list) else []
        sign = {"A": "+", "M": "~", "D": "-"}
        m.note(f"copied {len(done)} file{'s' if len(done) != 1 else ''} into {row(str(ev.get('folder', '?')))}", core.D)
        for it in done:
            if isinstance(it, list) and len(it) == 2:
                self.line(m, f"  {sign.get(it[0], '?')} {row(str(it[1]))}", "w")
        if skipped:
            m.note(f"not copied ({len(skipped)}):", core.W)
            for it in skipped:
                if isinstance(it, list) and len(it) == 2:
                    self.line(m, f"  {row(str(it[0]))}: {row(str(it[1]))}", "-")
            m.note(f"the temporary tree stays at {row(str(ev.get('kept', '?')))}", core.Q)

    def line(self, m, text, mark):
        """A line of a setup tree or copy-back list, coloured by its mark: writable green, left out grey,
        always left out red; the mark is also written first, so it reads without colour."""
        core = self.core
        role = {"w": core.D, "-": core.Q, "!": core.R, "more": core.Q}.get(mark, "")
        m.add(core.Note(text, role, "  "))

    def show_setup(self, m):
        """The list as a tree, for the mode being looked at."""
        core, st = self.core, self.setup
        o = (st["offers"] or {}).get(st["mode"]) or {}
        name = "temporary tree" if st["mode"] == "scratch" else "git here"
        m.note(f"{name} for {core.one_row(str(o.get('folder', '?')))}", core.A)
        m.note("  w writable · r read-only · – left out · ! always left out (looks secret, or a .git folder)"
               if st["mode"] == "scratch" else
               "  + in the repository · – left out (.gitignore) · ! always left out (looks secret, or .git)", core.Q)
        self.tree(m, o, st["mode"])
        if self.bare(st):
            m.note("nothing is writable yet: w makes the whole folder writable, e edits the list, r goes ahead "
                   "read-only", core.W)

    def bare(self, st):
        """A temporary tree whose list marks nothing w: a session would run unable to change anything."""
        o = (st["offers"] or {}).get(st["mode"]) or {}
        return st["mode"] == "scratch" and not o.get("writable")

    def tree(self, m, o, mode):
        row = self.core.one_row
        label = ({"w": "w", "r": "r", "-": "–", "!": "!", "mixed": "·", "more": " "} if mode == "scratch" else
                 {"w": "+", "r": "+", "-": "–", "!": "!", "mixed": "·", "more": " "})
        for r in o.get("rows") if isinstance(o.get("rows"), list) else []:
            if not isinstance(r, dict) or r.get("mark") not in label:
                continue
            bits = []
            if isinstance(r.get("files"), int):
                bits.append(f"{r['files']} file{'s' if r['files'] != 1 else ''}")
            if isinstance(r.get("size"), int) and r["size"]:
                bits.append(size_text(r["size"]))
            if r["mark"] == "mixed" and isinstance(r.get("marks"), dict):
                bits.append(", ".join(f"{n} {label.get(k, '?')}" for k, n in sorted(r["marks"].items())))
            elif r.get("why"):
                bits.append(row(str(r["why"])))
            depth = r.get("depth") if isinstance(r.get("depth"), int) else 0
            text = f"  {label[r['mark']]} {'  ' * depth}{row(str(r.get('path', '')))}" + \
                (f"  ({'; '.join(bits)})" if bits else "")
            self.line(m, text, r["mark"])
        c = o.get("counts") if isinstance(o.get("counts"), dict) else {}

        def n(k):
            v = c.get(k)
            return v[0] if isinstance(v, list) and v and isinstance(v[0], int) else 0
        m.note(f"  {n('w')} writable · {n('r')} read-only · {n('-')} left out · {n('!')} always left out"
               if mode == "scratch" else
               f"  {n('w') + n('r')} in the repository · {n('-')} left out · {n('!')} always left out", self.core.Q)

    def ask_setup(self, m):
        st = self.setup
        if st and not m.ask:
            bare = self.bare(st)
            m.ask = {"kind": "work_setup", "mode": st["mode"], "bare": bare,
                     "question": "Nothing in the temporary tree is writable: the work could read it and change "
                                 "nothing. How should it start?" if bare else "Start the work session with a temporary tree? Your folder isn't touched; you are "
                                 "asked before work is copied back." if st["mode"] == "scratch" else
                                 "Start the work session after git init here, committing what the list keeps?"}

    def ask_merge(self, m):
        w = self.asked()
        if w and not m.ask:
            if w.get("folder"):
                n = w.get("copies", 0)
                m.ask = {"kind": "work_merge", "verb": "copy them back",
                         "question": f"Copy {n} file{'s' if n != 1 else ''} back into {w['folder']}?"}
            else:
                m.ask = {"kind": "work_merge", "question": f"Merge {w['branch']} into your branch?"}

    def answer_setup(self, m, k):
        """A key for the work_setup question: s start, g or t look at the other way, e edit the list, c cancel."""
        st = self.setup
        if not st:
            m.ask = None
            return
        bare = self.bare(st)
        if k == "s" and bare:
            m.note("nothing is writable yet: choose w (the whole folder), e (edit the list) or r (read-only)",
                   self.core.W)
        elif k == "w" and bare:
            m.ask = None
            o = st["offers"][st["mode"]]
            m.send({"type": "work_setup", "mode": st["mode"], "list": o.get("list", ""), "all_writable": True})
        elif k == "s" or (k == "r" and bare):
            m.ask, self.setup = None, None
            o = st["offers"][st["mode"]]
            m.busy, self.starting = True, True
            m.send({"type": "work", "task": st["task"], "setup": {"mode": st["mode"], "list": o.get("list", "")}})
        elif k in ("g", "t") and (k == "g") == (st["mode"] == "scratch"):
            m.ask = None
            st["mode"] = "init" if k == "g" else "scratch"
            self.show_setup(m)
            self.ask_setup(m)
        elif k == "e":
            m.ask = None
            o = st["offers"][st["mode"]]
            m.actions.append(("work_setup_edit", st["mode"], str(o.get("list", "")), str(o.get("folder", ""))))
        elif k in ("c", "n", "\x1b"):
            m.ask, self.setup = None, None
            m.note("no work session", self.core.Q)

    def answer(self, m, k):
        """A key for the work_merge question: m merge, d look first (then asked again), k or n keep it."""
        if m.ask and m.ask.get("kind") == "work_setup":
            self.answer_setup(m, k)
            return
        core, w = self.core, self.asked()
        if k not in ("m", "d", "k", "n", "\x1b") or not w:
            return
        m.ask = None
        if k == "m":
            m.send({"type": "merge", "branch": w["branch"]})
        elif k == "d":
            m.send({"type": "merge", "diff": True, "branch": w["branch"]})
        else:
            w["kept"] = True        # not asked again, but /merge still lists it
            m.note(f"kept {w['branch']}: /merge merges it later, or yourself:", core.Q)
            for c in w["commands"]:
                m.note(f"    {core.one_row(c)}")
            mf = m.feature("memory")
            if mf and mf.pending_work and not m.ask:
                mf.ask_next_deferred(m)

    def action(self, app, action):
        if action[0] == "work_setup_edit":
            _, mode, text, folder = action
            edited = app.edit(text, f"work session: {'temporary tree' if mode == 'scratch' else 'git here'} for "
                              f"{folder}", "the list: a mark, then a path; a longer path wins", "leave it as it was")
            if edited and edited.strip() and self.setup:
                app.m.send({"type": "work_setup", "mode": mode, "list": edited + "\n"})
            else:
                self.ask_setup(app.m)
            return
        app.view_text(f"{self.core.clean(action[1])}\n")
        self.ask_merge(app.m)

    def agent(self, m, ev):
        """A writing sub-agent's last event: the branch it left (hoplon's event for its end carries it only when the end
        kept one) joins the list of branches waiting to merge, with every other. Nothing is asked here: a sub-agent's
        end comes in the middle of a turn. The question is put once, by offer, when the turn is over and you aren't
        typing; until then (and after you keep it) the branch waits until you /merge it."""
        branch = ev.get("branch")
        if (ev.get("kind") != "agent_write" or ev.get("state") not in ("waiting", "done", "limit", "stopped", "error")
                or not isinstance(branch, str) or not branch.strip()
                or "merge" not in ((m.hello or {}).get("features") or [])):
            return
        branch = self.core.clean(branch)
        old = next((x for x in self.waiting if x["branch"] == branch), None)
        copies = ev.get("copies")
        new = {"branch": branch, "commands": [f"git merge {branch}"], "kept": True,
               "by": self.core.one_row(str(ev.get("id", "?"))),
               "offer": old.get("offer", True) if old else True}
        if type(copies) is int and copies > 0:      # a writer in a folder that isn't a git repository
            new.update(folder="your folder", copies=copies)
        self.waiting = [x for x in self.waiting if x["branch"] != branch] + [new]

    def offer(self, m):
        """Ask the merge question for the newest writing sub-agent's branch not yet asked about, once: only when
        nothing else is asked or waiting for you, hoplon isn't replying, and you aren't typing a message (the
        question takes the keys the box would). Called when a turn ends and when the box empties."""
        if m.ask or m.pending or m.busy or m.typing or m.exited is not None:
            return
        w = next((x for x in reversed(self.waiting) if x.get("offer")), None)
        if w:
            w["offer"], w["kept"] = False, False
            self.ask_merge(m)

    def event(self, m, ev):
        core = self.core
        if ev.get("type") == "agent":
            self.agent(m, ev)
            return
        if ev.get("type") == "done":
            self.offer(m)
            return
        if ev.get("type") == "merge":
            self.merged(m, ev)
            return
        if ev.get("type") == "work_setup":       # the list you edited, as hoplon reads it
            if self.setup and ev.get("mode") in ("scratch", "init"):
                self.setup["offers"][ev["mode"]] = ev
                self.setup["mode"] = ev["mode"]
                self.show_setup(m)
                self.ask_setup(m)
            return
        clean, state = core.clean, ev.get("state")
        self.starting = False
        now = time.monotonic()
        if state == "ended":
            self.ended(m, ev)
            self.since = self.item_since = None
            pm = ev.get("pending_memories")
            if isinstance(pm, list) and pm:
                mf = m.feature("memory")
                if mf:
                    mf.queue_work_memories(m, pm)
            return
        if state == "started":
            self.since, self.item_since, self.took = now, None, {}
        was = number((self.info or {}).get("current"))
        self.info = {**(self.info or {}), **{k: v for k, v in ev.items() if k not in ("type", "state")}}
        if state == "context":
            self.info["role"] = ev.get("role")
            self.info["current"] = ev.get("item")
        cur = number(self.info.get("current"))
        if cur != was:                         # an item began: the last one's time is what it took
            if was is not None and self.item_since is not None:
                self.took[was] = now - self.item_since
            self.item_since = now if cur is not None else None
        if state == "started":
            mins = (number(ev.get("time_limit")) or 0) // 60
            test = f"tests with {clean(str(ev['test']))}" if ev.get("test") else "no test command"
            su = ev.get("setup") if isinstance(ev.get("setup"), dict) else None
            if su and su.get("mode") == "scratch":
                m.note(f"work session on branch {clean(str(ev.get('branch', '?')))}, in a temporary tree: a snapshot "
                       f"of {core.one_row(str(su.get('folder', '?')))}. Your folder is not touched until you copy "
                       "work back.", core.A)
            else:
                m.note(f"work session on branch {clean(str(ev.get('branch', '?')))}, a copy of your last commit "
                       f"({clean(str(ev.get('base', '')))[:7]}). Your own files are not touched.", core.A)
            if su and su.get("mode") in ("scratch", "init"):
                self.tree(m, su, su["mode"])
            m.note(f"  {ev.get('steps_per_item', '?')} model steps per item · {mins} min without you · {test}",
                   core.Q)
            pl = ev.get("planner")
            if isinstance(pl, dict):
                m.note(f"  plans with {clean(str(pl.get('model', '?')))} on {clean(str(pl.get('endpoint', '?')))}",
                       core.Q)
        elif state == "allowed":
            m.note(f"{core.one_row(str(ev.get('allowed', '?')))} is writable now: you allowed it", core.D)
        elif state == "plan":
            m.note(f"plan approved: {len(items_of(ev))} items", core.D)
        elif state == "item":
            row = core.one_row
            done = [it for it in items_of(ev) if it.get("status") == "done"]
            if done:
                last = max(done, key=lambda it: number(it.get("n")) or 0)
                commit = f" as {row(last['commit'])[:7]}" if last.get("commit") else ""
                spent = self.took.get(number(last.get("n")))
                spent = f" after {took(spent)}" if spent is not None else ""
                m.note(f"item {number(last.get('n')) or '?'} committed{commit}{spent}: {row(last.get('title', ''))}",
                       core.D)
            items = items_of(ev)
            nxt = number(ev.get("current"))
            if nxt and 0 < nxt <= len(items):
                m.note(f"next, item {nxt} of {len(items)}: {row(items[nxt - 1].get('title', ''))}", core.Q)
        elif state == "context":
            who = (f"item {ev.get('item')}" if ev.get("role") == "item"
                   else f"the planner, to review item {ev.get('item')}")
            m.note(f"a fresh context for {who} ({clean(str(ev.get('why', '')))})", core.Q)

    def ended(self, m, ev):
        core, clean = self.core, self.core.clean
        why = word(ev.get("why"))
        head = {"done": "work session done", "ended": "work session ended"}.get(
            why, f"work session ended ({core.one_row(str(ev.get('why')))})")
        if self.since is not None:
            head += f" after {took(time.monotonic() - self.since)}"
        self.info, self.ending = None, False
        for p in ev.get("problems") if isinstance(ev.get("problems"), list) else []:
            m.note(f"  {clean(str(p))}", core.R)
        path = core.one_row(str(ev["path"])) if ev.get("path") else None
        if not ev.get("branch"):
            if path:        # the copy was kept and no branch has all of its work: it is the place to look
                self.last = f"{head}; the work is in the copy at {path}"
                m.note(f"{head}: the work is not on a branch; it is in the copy at {path}", core.W)
            else:
                self.last = f"{head}; nothing was changed"
                m.note(f"{head}: nothing was changed, so no branch was made", core.Q)
            return
        if path:
            m.note(f"  nothing was deleted: the copy is still at {path}", core.W)
        branch = clean(str(ev["branch"]))
        self.last = f"{head}, on branch {branch}"
        m.note(f"{head}: the work is on branch {branch}", core.D if why == "done" else core.W)
        if ev.get("unfinished"):
            m.note(f"  changes not yet finished were committed as {clean(str(ev['unfinished']))[:7]}", core.W)
        for line in ev.get("commits") if isinstance(ev.get("commits"), list) else []:
            m.note(f"  {core.one_row(line)}")
        for line in clean(str(ev.get("stat") or "")).rstrip("\n").split("\n")[-1:]:
            if line.strip():
                m.note(f"  {line.strip()}", core.Q)
        sc = ev.get("scratch") if isinstance(ev.get("scratch"), dict) else None
        copies = 0
        if sc:
            plan = [p for p in sc.get("plan") or [] if isinstance(p, dict)]
            copies = sum(1 for p in plan if p.get("what") in ("copy", "delete"))
            m.note(f"  copying back into {core.one_row(str(sc.get('folder', '?')))} would do this:", core.A)
            sign = {"A": "+", "M": "~", "D": "-"}
            for p in plan:
                what = str(p.get("what", ""))
                self.line(m, f"  {sign.get(p.get('status'), '?')} {core.one_row(str(p.get('path', '')))}: "
                             f"{core.one_row(what)}", "w" if what in ("copy", "delete") else "-")
        if isinstance(ev.get("commands"), list) and ev["commands"]:
            if "merge" in ((m.hello or {}).get("features") or []) and (not sc or copies):
                self.waiting = [x for x in self.waiting if x["branch"] != branch] + [
                    {"branch": branch, "commands": [str(c) for c in ev["commands"]],
                     **({"folder": core.one_row(str(sc.get("folder", "?"))), "copies": copies} if sc else {})}]
                self.ask_merge(m)
                if m.ask and m.ask.get("kind") == "work_merge":
                    return
            m.note("  review and merge it yourself" + (f" (or /merge {branch}):" if self.waiting else ":"), core.Q)
            for c in ev["commands"]:
                m.note(f"    {core.one_row(c)}")

    def error(self, m, ev):
        if ev.get("code") == "merge" and self.waiting:      # refused: nothing changed, and the branch is still there
            text = self.core.clean(str(ev.get("message", ""))).replace(":merge ", "/merge ")
            m.note(text + ("" if " is not merged: it changes " in text else ". /merge tries again"), self.core.R)
            return True
        if ev.get("code") == "not_running" and self.ending:     # the answer to /work end: no session is on
            self.info, self.ending = None, False
            m.note("no work session is on", self.core.Q)
            return True
        if ev.get("code") == "work_setup" and isinstance(ev.get("setup"), dict):
            self.starting = False
            if m.busy and not m.pending:
                m.busy = False
            offers = {k: v for k, v in ev["setup"].items() if k in ("scratch", "init") and isinstance(v, dict)}
            if not offers:
                return False
            self.setup = {"task": str(ev.get("task", "")), "mode": "scratch" if "scratch" in offers else "init",
                          "offers": offers}
            m.note(f"{self.core.clean(ev.get('message', ''))}", self.core.W)
            self.show_setup(m)
            self.ask_setup(m)
            return True
        if ev.get("code") == "bad_setup" and self.setup:
            m.note(f"{self.core.clean(ev.get('message', ''))}: the list is as it was", self.core.R)
            self.ask_setup(m)
            return True
        if ev.get("code") == "work_allow":
            m.note(f"{self.core.clean(ev.get('message', ''))}", self.core.R)
            return True
        if ev.get("code") == "work_refused":
            self.starting = False
            m.note(f"no work session: {self.core.clean(ev.get('message', ''))}", self.core.R)
            if m.busy and not m.pending:
                m.busy = False
                m.next_queued()
            return True
        return False

    def exited(self, m):
        """hoplon is gone without ending the session: say where its work is."""
        w, self.info, self.starting, self.ending = self.info, None, False, False
        if w is None:
            return
        row = self.core.one_row
        self.last = f"hoplon exited during it; the work is in the copy at {row(str(w.get('path', '?')))}"
        m.note(f"hoplon exited during the work session: what reached the branch {row(str(w.get('branch', '?')))} "
               f"is there, and the copy is at {row(str(w.get('path', '?')))}", self.core.W)

    def snapshot(self, m, view):
        if self.waiting:      # every branch waiting, a work session's and a sub-agent's, beside the agents
            view["merges"] = [{"branch": self.core.one_row(w["branch"]), "by": w.get("by")} for w in self.waiting]
        w = self.info
        if w is None:
            return
        view["work"] = {"branch": self.core.one_row(w.get("branch", "")), "status": self.status(w),
                        "clock": self.clock(w),
                        "items": [self.item_line(it, w.get("current")) for it in items_of(w)]}

    def help(self, m):
        m.note("A work session runs in a copy of your repository; each item is tested and committed there, and the "
               "branch is yours to review and merge. The model's edits there don't ask; the plan does.")


FEATURE = Work
