# hoplon_core/gate.py: the gate: the one part that decides whether anything happens.
#
# GATE_REQUESTS (the four things that cross out of hoplon), AUTO_RULES (the only ways one is approved without
# asking), Proposal, the proposal kinds, and Gate, which turns a tool call into a proposal, decides it (asks, approves
# by a rule through standing and grant, or refuses) and performs what was accepted through the handlers: files.py,
# tools.py and sandbox.py. (The fourth request, what goes to the model, is sent by the turn loop through
# client.py.) This part touches nothing itself; tests/test_parts.py holds it to that.
#
# Uses: base, files, tools, sandbox, config

# --------------------------------------------------------------------------
# Proposals

def parse_plan(args):
    """propose_plan's arguments, checked: a goal and 1 to PLAN_STEPS numbered steps."""
    goal, steps = args.get("goal"), args.get("steps")
    if not isinstance(goal, str) or not goal.strip():
        raise ValueError("goal is required")
    if not isinstance(steps, list) or not 1 <= len(steps) <= PLAN_STEPS:
        raise ValueError(f"steps must be a list of 1 to {PLAN_STEPS} steps")
    out = []
    for n, st in enumerate(steps, 1):
        if not isinstance(st, dict) or st.get("kind") not in ("read", "edit", "write", "command"):
            raise ValueError(f"step {n}: kind must be read, edit, write or command")
        step = {"n": n, "kind": st["kind"], "why": str(st.get("why", ""))}
        if st["kind"] == "command":
            if not isinstance(st.get("command"), str) or not st["command"].strip():
                raise ValueError(f"step {n}: a command step needs the exact command")
            step["command"] = st["command"]
        else:
            if not isinstance(st.get("path"), str):
                raise ValueError(f"step {n}: a {st['kind']} step needs a path")
            if st["path"] not in (".", "./", ""):
                split_rel(st["path"])
            step["path"] = st["path"]
        out.append(step)
    return {"goal": goal, "steps": out, "reason": goal}


def plan_text(plan):
    """The approved plan for the model: each step, whether it is approved, and how far it has got."""
    lines = [f"Goal: {plan['goal']}"]
    for st in plan["steps"]:
        what = f"run exactly: {st['command']}" if st["kind"] == "command" else f"{st['kind']} {st['path']}"
        note = {"todo": "", "done": " (done)", "left out": " (LEFT OUT by the user: don't do it)"}[st["status"]]
        if st.get("edited"):
            note += " (the user changed this command; propose it exactly as written here)"
        lines.append(f"{st['n']}. {what}{note}")
    lines.append("Reads in the plan need no approval. Edits and writes are still shown to the user. Anything outside "
                 "the plan is asked about and flagged; to change course, say why or propose a new plan.")
    return "\n".join(lines)


def hidden_note(note):
    """A sandboxed run's note for the model, when the run hid files: which, and that they are empty there, so a test
    that fails on one isn't chased as a bug."""
    if not note or "hidden" not in note:
        return ""
    return f"; {note}. A file hidden as a secret is empty in the sandbox, so a test that reads it fails there only"


def work_text(work):
    """The approved work plan for the model: each item and how far it has got."""
    lines = [f"Goal: {work.goal}"]
    for it in work.items:
        note = {"done": " (done)", "todo": " (CURRENT)" if it["n"] == work.current else ""}[it["status"]]
        check = f" [check: {it['check']}]" if it.get("check") else ""
        lines.append(f"{it['n']}. {it['title']}{check}{note}")
    return "\n".join(lines)


def audit_step(st):
    return {"n": st["n"], "kind": st["kind"], **({"path": st["path"]} if "path" in st else
                                                 command_fingerprint(st["command"]))}


class Proposal:
    def __init__(self, pid, kind, call_id, **fields):
        self.id, self.kind, self.call_id = pid, kind, call_id
        self.fields = fields
        self.auto = False
        self.decision = None
        self.result = None
        self.error = None          # set when the request is invalid and never shown for a decision
        self.reply = None          # what the model is told instead of "error: ..." (the user still sees error)
        self.stopped = False       # the user pressed Ctrl-C while it ran: the turn ends
        self.digest = None         # set when a JSON front end is asked to decide it
        self.rule = None           # the rule that approved it without asking (AUTO_RULES), set only by Engine.grant

    def event(self):
        ev = {"type": "proposal", "id": self.id, "kind": self.kind}
        kind = PROPOSAL_KINDS.get(self.kind)
        if kind and kind.origin:            # where the tool comes from (an external call's fields say it)
            ev["origin"] = kind.origin
            if kind.tool:
                ev["tool"] = kind.tool      # the built-in tool the model called
        ev.update({k: v for k, v in self.fields.items() if not k.startswith("_")})
        if self.auto:
            ev["auto"] = True
        return ev


# The gate: what crosses from the model's side to yours is one of four requests, and each is carried out by one
# handler. Every proposal kind names the request it makes, or none: a kind with none acts on nothing outside hoplon
# (it is only shown, the front end answers it, or it moves a work session along). See #44.
GATE_REQUESTS = {
    "run": ("a command in the model's sandbox, on a throwaway copy of the project", "Sandbox.run"),
    "tool": ("a tool from a blessed tool set, on the live system", "Gate.run_tool"),
    "edit": ("a change to a file in the project: an edit or a write (and, when git doesn't have the file as it is, "
             "saving that version on refs/hoplon/saved first)", "Workdir.write"),
    "model": ("what goes to the model endpoint, including what the file tools read for it", "Client.chat"),
}

# The only rules that may approve a proposal without asking. Each kind lists the ones that apply to it, and
# Engine.grant refuses any other; every approval by a rule is logged as a decision "by" that rule.
AUTO_RULES = {
    "offline_run": "a sandboxed run with the network off",
    "coding_read": "coding mode: a read, listing or search of what isn't hidden or secret-looking",
    "plan_read": "a read or listing the approved plan names",
    "plain_tool": "a tool that says read, uses no network and runs as you",
    "blessed_auto": "a tool you let run without asking when you blessed its set",
    "work_copy": "an edit, write or delete in a work session's copy, on its own branch",
    "approved_file": "an edit or write to a file you already approved one for (edits: approved-files)",
    "work_step": "finishing or retrying a work item, which only moves the work session along",
    "log_read": "log access unlocked for this session (:log unlock / /log unlock)",
    "memory_read": "reading a memory you already blessed",
    "state_read": "reading hoplon's own settings for this session (hoplon_state), which hold no secrets",
    "work_defer": "deferring a proposed memory until the work session ends (nothing written yet)",
    "blessed_skill": "switching on skills the model suggested, each one you blessed (shown, and switched off again "
                     "with :skill NAME off)",
    "agent_same_server": "a sub-agent on the session's own endpoint, with its model or one of its aliases (or, with "
                         "agents.listed_models, any model the server lists), which only reads, searches and runs "
                         "offline what would run without asking",
    "agent_endpoint": "a sub-agent on an endpoint your profile's agents.endpoints names",
}


class Kind:
    """One kind of proposal: the tool that asks for it and the Engine methods that build it from a call and carry it
    out once decided. request: the gate request it makes (GATE_REQUESTS), or None. rules: the AUTO_RULES that may
    approve it without asking. bulk: its accepted result is bulky (compaction may drop it later). shown: only shown
    to the user, never asked about or run, and it ends the turn. answered: the wrapper answers it (ok, declined or
    error), so hoplon records no accept or decline and the handler runs whatever the answer. Every other kind runs
    only if accepted, by the user or by one of its rules. origin: where its tool comes from (ORIGINS), as each
    proposal says; None for an external call, whose registration says it."""

    def __init__(self, name, tool, build, perform, request=None, rules=(), bulk=False, shown=False, answered=False,
                 origin="builtin"):
        self.name, self.tool, self.build, self.perform = name, tool, build, perform
        self.request, self.rules = request, tuple(rules)
        self.bulk, self.shown, self.answered = bulk, shown, answered
        self.origin = origin


# Where a tool the model calls comes from, as a proposal's "origin" says: hoplon itself, a tool set (with "source",
# where the set was found), a panel in hoplon-tui (with "panel", "function" and "source"), another tool a wrapper
# registered, or an open command, which can be anything and is only shown.
ORIGINS = ("builtin", "tool_set", "panel", "registered", "open")


PROPOSAL_KINDS = {k.name: k for k in (       # every kind of proposal there is; a call for any other tool is invalid
    Kind("command", "propose_command", "build_command", "perform_command", shown=True, origin="open"),
    Kind("samples", "request_samples", "build_samples", "perform_samples", shown=True),
    Kind("skills", "suggest_skills", "build_skills", "perform_skills", rules=("blessed_skill",)),
    Kind("sandbox", "run_in_sandbox", "build_sandbox", "run_sandboxed", "run", ("offline_run",), bulk=True),
    Kind("search", "search_files", "search_proposal", "perform_file", "model", ("coding_read",), bulk=True),
    Kind("read", "read_file", "build_read", "perform_file", "model", ("coding_read", "plan_read"), bulk=True),
    Kind("list", "list_dir", "build_read", "perform_file", "model", ("coding_read", "plan_read"), bulk=True),
    Kind("write", "write_file", "build_write", "perform_file", "edit", ("work_copy", "approved_file")),
    Kind("edit", "edit_file", "build_edit", "perform_file", "edit", ("work_copy", "approved_file")),
    Kind("delete", "delete_file", "build_delete", "perform_file", "edit", ("work_copy",)),
    Kind("plan", "propose_plan", "build_plan", "perform_plan", answered=True),
    Kind("work_plan", "propose_work_plan", "build_work_plan", "perform_work_plan"),
    Kind("finish", "finish_item", "build_finish", "perform_finish", rules=("work_step",)),
    Kind("retry", "retry_item", "build_retry", "perform_retry", rules=("work_step",)),
    Kind("log", "hoplon_log", "build_log", "perform_log", "model", ("log_read",), bulk=True),
    Kind("state", "hoplon_state", "build_state", "perform_state", "model", ("state_read",), bulk=True),
    Kind("memory_read", "read_memory", "build_memory_read", "perform_memory_read", "model", ("memory_read",), bulk=True),
    Kind("memory", "propose_memory", "build_memory", "perform_memory", "edit", ("work_defer",)),
    Kind("agent", "delegate", "build_agent", "perform_agent", "model", ("agent_same_server", "agent_endpoint"),
         bulk=True),
    Kind("external", None, "build_external", "perform_external", bulk=True, answered=True, origin=None),
    Kind("tool", None, "build_tool", "perform_tool", "tool", ("plain_tool", "blessed_auto"), bulk=True,
         origin="tool_set"),
)}
BY_TOOL = {k.tool: k for k in PROPOSAL_KINDS.values() if k.tool}


UNOFFERED = {"propose_work_plan": "is only available in a work session",
             "finish_item": "is only available in a work session",
             "retry_item": "is only for reviewing an item that used its steps",
             "propose_command": "is not available in a work session: run_in_sandbox runs commands there",
             "propose_plan": "is not available in a work session: propose_work_plan plans one",
             "hoplon_log": "is locked; the user can unlock it for this session with :log unlock or /log unlock",
             "read_memory": "no blessed memories are available to read",
             "propose_memory": "is not available in non-interactive mode",
             "delegate": "is not available now: it needs coding mode and someone there, outside a work session, "
                         f"and a turn starts at most {AGENTS_PER_TURN} sub-agents; a sub-agent can't start one",
             "suggest_skills": "is not available now: no skill is left to suggest (each one is on, or the user "
                               "declined it), or nobody is there to answer"}


class Halted(Exception):
    """The user asked the turn to stop (Engine.halt), while the model's reply was coming in."""
def _repeat_at(pattern, j):
    """Does a quantifier that repeats (+, *, {n,} or {n,m} with m > 1) start at pattern[j]? (is it, its length)"""
    if j < len(pattern) and pattern[j] in "+*":
        return True, 1
    m = re.match(r"\{(\d+)(?:,(\d*))?\}", pattern[j:]) if j < len(pattern) and pattern[j] == "{" else None
    if not m:
        return False, 0
    hi = None if m.group(2) == "" else (int(m.group(2)) if m.group(2) is not None else int(m.group(1)))
    return hi is None or hi > 1, m.end()


def _compile_search_regex(pattern, ignore_case=False):
    """Validate and compile a search_files regex, rejecting backreferences and a repeated group that can match the
    same text more than one way: one holding a repetition, a ? or a | ((a+)+, (a|aa)+, (a?){26}). That is the
    backtracking that makes a match take exponential time. No such guard is complete, so Gate.search also runs the
    match in a child process stopped at the time limit (files.py: RegexMatcher)."""
    if re.search(r"(?<!\\)(?:\\\\)*\\[1-9]|(?<!\\)(?:\\\\)*\(\?P=", pattern):
        raise ValueError("regex backreferences are not supported")
    # Walk groups outside [...]: each frame is whether the group so far holds a repetition, a ? or a |.
    stack = [False]
    in_class = False
    i, n = 0, len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "\\":
            i += 2
            continue
        if in_class:
            if ch == "]":
                in_class = False
            i += 1
            continue
        if ch == "[":
            in_class = True
            if i + 1 < n and pattern[i + 1] == "^":
                i += 1
            if i + 1 < n and pattern[i + 1] == "]":
                i += 1
            i += 1
            continue
        if ch == "(":
            stack.append(False)
            i += 2 if pattern[i + 1:i + 2] == "?" else 1      # (?:, (?i), (?P<n>: the ? is not a quantifier
            continue
        if ch == ")":
            risky = stack.pop() if len(stack) > 1 else False
            rep, length = _repeat_at(pattern, i + 1)
            if risky and rep:
                raise ValueError("regex repeats a group that holds a repetition, a ? or a |, which can take "
                                 "exponential time; simplify the pattern")
            if risky or rep or pattern[i + 1:i + 2] == "?":
                stack[-1] = True
            i += 1 + length
            continue
        if ch in "+*?|":
            stack[-1] = True
        elif ch == "{":
            rep, length = _repeat_at(pattern, i)
            if length:
                if rep:
                    stack[-1] = True
                i += length
                continue
        i += 1
    try:
        return re.compile(pattern, re.IGNORECASE if ignore_case else 0)
    except re.error as e:
        raise ValueError(f"invalid regex: {e}") from None


class Gate:
    """The gate's half of Engine: building proposals from tool calls, the policies that decide whether each
    one asks, is approved by a rule or is refused, and performing what was accepted through the handlers
    (files.py, tools.py, sandbox.py). Engine (turn.py) is a Gate."""

    def set_coding(self, on, source=":coding"):
        if self.work and not on:
            raise HoplonError("coding mode stays on during a work session; end the session first", EXIT_USAGE,
                             "work")
        refused = coding_refusal(os.getcwd()) if on else None
        if refused and not self.anywhere:
            raise HoplonError(f"coding mode is refused in {refused[0]}; cd into a project first "
                             "(--coding-anywhere overrides this, and says what that exposes)", EXIT_USAGE)
        self.coding_override = refused[0] if refused else None
        if refused:
            self.ui.notice(f"[!] --coding-anywhere: coding mode is ON in {refused[0]}, where it is normally "
                           f"refused. Without asking you, the model can now read {CODING_RISKS[refused[1]]}. "
                           f"All of it goes to {self.endpoint.base_url}. Something the model reads can tell it "
                           "what to read next. Hidden files, files that look like secrets, and every write "
                           "still ask.")
        self.session.coding = on
        self.session.cwd = os.getcwd()
        self.coding_from = source if on else None
        self.audit.log("coding", on=on, source=source, cwd=os.getcwd(), override=self.coding_override)

    def set_tool_set(self, name, on):
        """Offer a tool set's tools to the model and the user from the next request on, or stop. Only a
        blessed tool set whose programs can be trusted is turned on."""
        if on:
            pl = find_tool_sets(self.cfg).get(name)
            if not pl:
                raise HoplonError(f"tool set '{name}' not found", EXIT_USAGE, "unknown_tool_set")
            st = tool_set_status(self.cfg, pl)
            if st != "blessed":
                raise HoplonError(f"tool set '{name}' is {st}; read it, then: hoplon --bless {pl.path}", EXIT_USAGE,
                                 "not_blessed")
            if pl.error:
                raise HoplonError(f"tool set '{name}': {pl.error}", EXIT_USAGE, "bad_tool_set")
            clash = sorted(set(pl.functions()) & set(self.external))
            if clash:
                raise HoplonError(f"tool set '{name}': a registered tool already has the name {clash[0]}", EXIT_USAGE,
                                 "bad_tool_set")
            other_tools = {t for p in self.tool_sets if p.name != name for t in p.functions()}
            set_clash = sorted(set(pl.functions()) & other_tools)
            if set_clash:
                raise HoplonError(f"tool set '{name}': another tool set already defines {set_clash[0]}", EXIT_USAGE,
                                 "bad_tool_set")
            pl.allow_auto(self.cfg.blessed().get(pl.path, {}).get("auto", []))
            missing = pl.resolve()
            if missing:
                self.ui.notice(f"tool set '{name}': {', '.join(missing)} left out, as the program isn't installed here")
            self.tool_sets = [p for p in self.tool_sets if p.name != name] + [pl]
        else:
            self.tool_sets = [p for p in self.tool_sets if p.name != name]
        for k in [k for k in self.cached if k[0] == name]:
            del self.cached[k]
        self.set_tools = {t: c for p in self.tool_sets for t, c in p.functions().items()}
        self.session.usage = None   # the tools changed, so the last measured size no longer holds
        self.audit.log("tool_set", name=name, on=on)

    def register(self, tools):
        if not isinstance(tools, list):
            raise HoplonError("register_tools needs 'tools': a list of tool objects")
        added = []
        for t in tools:
            if not isinstance(t, dict):
                raise HoplonError("each registered tool must be an object")
            name, desc, params = t.get("name"), t.get("description"), t.get("parameters", {"type": "object"})
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
                raise HoplonError(f"bad tool name {name!r}")
            if name in INTRINSICS or name in self.set_tools:
                raise HoplonError(f"tool '{name}' collides with an intrinsic or tool set tool")
            if not isinstance(desc, str) or not isinstance(params, dict):
                raise HoplonError(f"tool '{name}' needs a description and a parameters object")
            if not isinstance(t.get("asks", True), bool):
                raise HoplonError(f"tool '{name}': 'asks' must be true or false")
            origin = self.registered_origin(name, t.get("panel"))
            self.external[name] = {"type": "function",
                                   "function": {"name": name, "description": desc, "parameters": params}}
            self.external_origin[name] = origin
            self.external_cost[name] = 1 if t.get("asks", True) else 0
            added.append(name)
        self.audit.log("register_tools", tools=added)
        return added

    def registered_origin(self, name, panel):
        """Where a registered tool comes from, for its proposals and audit records: a panel's function, when the wrapper
        says so (panel: the panel's name, and the tool is named panel_NAME_FUNCTION), with where that panel is; else
        another tool the wrapper registered."""
        if panel is None:
            return {"origin": "registered"}
        if not (isinstance(panel, str) and PANEL_NAME.fullmatch(panel) and name.startswith(f"panel_{panel}_")
                and len(name) > len(panel) + 7):
            raise HoplonError(f"tool '{name}': 'panel' must be the panel's name, and the tool named panel_NAME_FUNCTION")
        found = find_panels(self.cfg).get(panel)
        src = found.source if found else source_path(os.path.join(self.cfg.home, "panels", panel))
        return {"origin": "panel", "panel": panel, "function": name[len(panel) + 7:], "source": src}

    def unregister(self, names):
        """Take back tools the wrapper registered (hoplon-tui: a panel you locked or closed). Returns those removed."""
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise HoplonError("unregister_tools needs 'tools': a list of names")
        gone = [n for n in names if self.external.pop(n, None)]
        for n in gone:
            self.external_origin.pop(n, None)
            self.external_cost.pop(n, None)
        self.audit.log("unregister_tools", tools=gone)
        return gone

    def can_run(self):
        """Is run_in_sandbox offered? Coding mode, a sandbox that works here, and someone to see what runs."""
        return bool(self.box and self.session.coding and self.ui.performs and not self.box.problem())

    def set_edits(self, mode, source=":edits"):
        """"ask": every edit and write asks. "approved-files": a further edit or write to a file you approved one for,
        in this process, applies without asking (still shown, logged and bound to the file as it was)."""
        if mode not in EDITS_MODES:
            raise HoplonError(f"edits must be one of: {', '.join(EDITS_MODES)}", EXIT_USAGE, "bad_message")
        self.edits = mode
        self.audit.log("edits", mode=mode, source=source)
        if mode == "ask" and (self.approved_files or self.work and self.work.before and self.work.before["files"]):
            # off forgets them, those a work session set aside too: on again starts from none
            self.reset_approved_files(source)
        if mode == "approved-files":
            self.ui.notice("[!] edits: approved-files: a further edit or write to a file you approved one for applies "
                           "without asking, for the rest of this session; :edits reset forgets those files")

    def reset_approved_files(self, source=":edits reset"):
        """Forget the approved files: those set aside during a work session too, so they don't come back after."""
        put_aside = self.work.before["files"] if self.work and self.work.before else set()
        self.audit.log("edits_reset", files=sorted(self.approved_files | put_aside), source=source)
        self.approved_files.clear()
        put_aside.clear()

    def edits_info(self):
        return {"mode": self.edits, "files": sorted(self.approved_files)}

    @staticmethod
    def file_key(path):
        try:
            return "/".join(split_rel(path))
        except ValueError:
            return None

    def own_place(self, path):
        """Is this file where an edit must always ask: hoplon's own config or state (whatever it says about
        approved files), or a place coding mode is refused, such as ~/.ssh or your home directory itself?"""
        real = os.path.realpath(path)
        for root in (self.cfg.home, config_home(), os.path.join(state_home(), "hoplon")):
            root = os.path.realpath(root)
            if real == root or real.startswith(root.rstrip("/") + "/"):
                return True
        return coding_refusal(os.path.dirname(real)) is not None

    def auto_edit(self, p):
        """Would this edit or write apply without asking? Only with edits "approved-files", for a file already in the
        approved set, and never for a new file, a hidden or secret-looking one, or a whole replacement."""
        if self.edits != "approved-files" or p.kind not in ("edit", "write") or not self.ui.performs:
            return False
        key = self.file_key(p.fields.get("path"))
        if key is None or key not in self.approved_files or is_hidden(key.split("/")):
            return False
        if self.own_place(os.path.join(self.wd.root, key)):
            return False
        f = p.fields
        if p.kind == "write" and (not f.get("exists") or f.get("undiffable")):
            return False
        new = f.get("_content") if p.kind == "edit" else f.get("content")
        try:
            old = self.wd.read(f["path"])
        except (ValueError, OSError):
            return False
        excused = self.cfg.not_secret()
        return not any(self.secret_text(t, excused, f["path"]) for t in (old, new or ""))

    def work_edit(self, p):
        """Does this edit or write apply without asking, in a work session? Yes, in the copy, while an item of the
        approved plan is being worked on or the planner reviews it (both are held to the steps and the time limit),
        unless the file is hidden, or it or the new content looks secret. Before the plan is approved, every edit asks. So does a pyvenv.cfg, or anything
        under a directory of that name, which would change what the sandbox's secret scan looks at. In a work
        session these rules are the only ones: edits "approved-files" doesn't apply in the copy.
        When it asks for a reason the model may know (anything but a secret), p.fields["_asks"] says why, so a
        decline can tell the model what it is up against."""
        w = self.work
        if not w or not self.ui.performs:
            return False
        if not w.items or not w.current or w.role not in ("item", "review"):
            p.fields["_asks"] = "edits ask until the plan is approved"
            return False
        key = self.file_key(p.fields.get("path"))
        if key is None:
            return False
        if is_hidden(key.split("/")):
            p.fields["_asks"] = "it is a hidden file, and edits to hidden files always ask"
            return False
        if "pyvenv.cfg" in key.split("/"):
            p.fields["_asks"] = "a pyvenv.cfg changes what the sandbox's secret scan looks at, so edits to it always ask"
            return False
        if p.fields.get("undiffable"):
            p.fields["_asks"] = (f"the existing file can't be shown as a diff ({p.fields['undiffable']}), so "
                                 + ("deleting" if p.kind == "delete" else "replacing") + " it asks")
            return False
        new = p.fields.get("_content") if p.kind == "edit" else p.fields.get("content")
        texts = [new or ""]
        if p.kind in ("edit", "delete") or p.fields.get("exists"):
            try:
                texts.append(self.wd.read(p.fields["path"], cap=WRITE_CAP))    # what build_edit and build_write read
            except (ValueError, OSError) as e:
                p.fields["_asks"] = f"the existing file couldn't be checked ({e})"
                return False
        excused = self.cfg.not_secret()
        return not any(self.secret_text(t, excused, p.fields["path"]) for t in texts)

    def set_network(self, on, source=":network"):
        if not self.box:
            raise HoplonError("there is no sandbox: the profile has no 'sandbox'", EXIT_USAGE, "no_sandbox")
        if on and self.work:
            raise HoplonError("the network stays off during a work session, whose tests run without asking; end the "
                             "session first", EXIT_USAGE, "work")
        self.box.network = on
        self.audit.log("network", on=on, source=source)
        if on:
            self.ui.notice("[!] the sandbox's network is ON for this session: code running there could send your "
                           "project anywhere, so each sandboxed command now asks first")

    def sandbox_shell(self, source=":sandbox shell", require_tty=True):
        """Open an interactive shell in the model's sandbox container, started only by the user."""
        if not self.box:
            raise HoplonError("there is no sandbox: the profile has no 'sandbox'", EXIT_USAGE, "no_sandbox")
        problem = self.box.problem()
        if problem:
            raise HoplonError(f"the model's sandbox can't run here: {problem}", EXIT_USAGE, "sandbox")
        fx = self.fixtures_store()
        mount = fx.mount(self.secrets())
        self.audit.log("sandbox_shell", source=source, engine=self.box.engine, image=self.box.conf["image"],
                       network=self.box.network, work_dir=self.box.work_dir,
                       modules=bool(self.box.conf.get("modules")), fixtures=bool(mount))
        self.box.read_only = Gate.read_only_rules(self)     # mounted read-only in it
        ran, rc, note = self.box.shell(self.secrets(), fixtures=mount, require_tty=require_tty)
        self.audit.log("sandbox_shell_exit", source=source, ran=ran, exit=rc, note=note or None)
        if not ran:
            raise HoplonError(note or "the sandbox shell did not start", EXIT_USAGE, "sandbox")
        return rc

    def can_search(self):
        return self.read_allowed([])

    def offered_set_tools(self):
        """The tools on offer: only where someone can see what runs, as with run_in_sandbox."""
        return dict(self.set_tools) if self.ui.performs else {}

    def tool_cost(self, name):
        """What a tool costs, as the model is told it (turn.py's COST_RULES), from what hoplon knows of it: 0 for one
        that only reads, or runs in the offline sandbox; 1 for one that asks first or changes something (a write, a
        sandboxed run with network, a tool set's tool that asks, a panel function that changes something, a
        registered tool not registered with asks false); 2 for propose_command, which the user runs live, outside
        any sandbox. None for one that is not a route to anything (plans, skills, samples, a work item's steps)."""
        if name in self.set_tools:
            return self.set_tools[name].cost()
        if name in self.external:
            return self.external_cost.get(name, 1)
        if name == "run_in_sandbox":
            return 1 if self.box and self.box.network else 0
        return {"propose_command": 2, "read_file": 0, "list_dir": 0, "search_files": 0, "hoplon_log": 0,
                "read_memory": 0, "hoplon_state": 0, "propose_memory": 1, "write_file": 1, "edit_file": 1,
                "delete_file": 1}.get(name)

    def shows_cost(self):
        """Is the model told each tool's cost, and which route to prefer? Where someone decides what runs, outside a
        work session (which has no live routes: everything happens in the copy)."""
        return bool(self.ui.performs and not self.work)

    def covered_by(self, command):
        """What the enabled tool sets cover of a command the model proposed (tools.covered), while they are offered."""
        return covered(command, self.tool_sets) if self.offered_set_tools() else []

    # -- proposals

    def make_proposal(self, tc):
        self.counter += 1
        pid = f"p{self.counter}"
        name = tc["function"]["name"]
        try:
            args = json.loads(tc["function"].get("arguments") or "{}")
            if not isinstance(args, dict):
                raise ValueError
        except (ValueError, TypeError):
            p = Proposal(pid, "invalid", tc["id"], tool=name)
            p.error = "arguments were not a JSON object"
            return p
        reason = str(args.get("reason", ""))
        try:
            kind = BY_TOOL.get(name) or (PROPOSAL_KINDS["external"] if name in self.external else
                                         PROPOSAL_KINDS["tool"] if name in self.offered_set_tools() else None)
            if kind is None:
                raise ValueError(f"unknown tool '{name}'")
            if name not in {t["function"]["name"] for t in self.tools()}:     # a tool not offered at this point
                raise ValueError(f"{name} {UNOFFERED.get(name, 'is not available now')}")
            return getattr(Gate, kind.build)(self, pid, tc["id"], args, reason, name)
        except (ValueError, OSError) as e:
            p = Proposal(pid, "invalid", tc["id"], tool=name)
            p.error = str(e)
            if isinstance(e, (DiskError, OSError)):
                try:
                    parts = split_rel(args.get("path", "."))
                except ValueError:
                    parts = [".hidden"]
                if not self.read_allowed(parts):    # on-disk facts are for the user, not the model
                    p.error = f"{name} of {show_exact(str(args.get('path')))} failed, and the model was only told " \
                              f"it was declined: {e}"
                    p.reply = "declined by the user"
            return p

    # Builders: one per kind (PROPOSAL_KINDS). Each turns a call's arguments into a proposal, deciding whether it
    # is automatic, or raises ValueError (or OSError) for a call that is not valid.

    def build_command(self, pid, call_id, args, reason, name):
        cmd = args.get("command")
        if not isinstance(cmd, str) or not cmd.strip() or "\x00" in cmd:
            raise ValueError("command is required and may not contain NUL bytes")
        p = Proposal(pid, "command", call_id, command=cmd, reason=reason)
        found = self.covered_by(cmd)
        if found:               # display only: a tool set's tools run this program too; the user still decides
            p.fields["covered"] = found
        self.commands.append(p)
        return p

    def build_samples(self, pid, call_id, args, reason, name):
        what, files, suggest = args.get("what"), args.get("files"), args.get("suggest")
        if self.work or not self.can_run():
            raise ValueError("request_samples is not available now")
        if not isinstance(what, str) or not what.strip():
            raise ValueError("what is required")
        if not isinstance(files, list) or not files or not all(isinstance(f, str) and f.strip() for f in files):
            raise ValueError("files must list the file names your tests will read")
        if suggest is not None and not isinstance(suggest, str):
            raise ValueError("suggest must be a command, as text")
        fx = self.fixtures_store()
        return Proposal(pid, "samples", call_id, what=what, files=files[:20], suggest=suggest or "", reason=reason,
                        folder=fx.dir)

    def build_skills(self, pid, call_id, args, reason, name):
        names = args.get("names")
        if not self.can_suggest_skills(index_only=True):
            raise ValueError("suggest_skills is not available now")
        if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
            raise ValueError("names must list skills from 'Skills you can suggest'")
        names = list(dict.fromkeys(names))
        if len(names) > SKILL_SUGGEST_MAX:
            raise ValueError(f"suggest at most {SKILL_SUGGEST_MAX} skills at a time")
        on, index = {s.name for s in self.skills}, dict(self.skill_index)
        for n in names:
            if n not in index:
                raise ValueError(f"'{one_line(n)[0][:40]}' is not in the list of skills you can suggest")
            if n in on:
                raise ValueError(f"skill {n} is on already")
            if n in self.declined_skills:
                raise ValueError(f"the user declined or switched off skill {n}; don't suggest it again unless they ask")
        return Proposal(pid, "skills", call_id, names=names, about=[index[n] for n in names], reason=reason)

    def build_agent(self, pid, call_id, args, reason, name):
        task = args.get("task")
        if not isinstance(task, str) or not task.strip():
            raise ValueError("task is required: everything the sub-agent needs to know, as it sees nothing else")
        if len(task) > AGENT_TASK_MAX:
            raise ValueError(f"task is {len(task)} characters; at most {AGENT_TASK_MAX}")
        ep, client, same, listed = self.agent_target(args.get("endpoint"), args.get("model"))
        self.agents_this_turn += 1      # counted when asked for, so one reply can't ask for more than a turn allows
        return Proposal(pid, "agent", call_id, task=task, endpoint=ep.name, base_url=ep.base_url,
                        model=ep.shown_model(), same_server=same, listed_model=listed, reason=reason,
                        _target=(ep, client))

    def build_sandbox(self, pid, call_id, args, reason, name):
        cmd = args.get("command")
        if not self.can_run():
            raise ValueError("run_in_sandbox is not available now")
        if not isinstance(cmd, str) or not cmd.strip() or "\x00" in cmd:
            raise ValueError("command is required and may not contain NUL bytes")
        p = Proposal(pid, "sandbox", call_id, command=cmd, reason=reason, network=self.box.network,
                     image=self.box.conf["image"])
        return p

    def build_read(self, pid, call_id, args, reason, name):
        """read_file and list_dir."""
        path = args.get("path", ".")
        parts = split_rel(path) if not (name == "list_dir" and path in (".", "./", "")) else []
        if is_memory_path(parts):
            raise ValueError("memory files under .hoplon/memory cannot be accessed with file tools; use read_memory")
        kind = "read" if name == "read_file" else "list"
        p = Proposal(pid, kind, call_id, path=path, reason=reason)
        if kind == "read":
            st = self.wd.stat(path)
            p.fields["size"] = st.st_size if st else None
        if not self.read_allowed(parts) and kind == "read" and any(secret_name(x) for x in parts):    # named like one: warned as content would be
            p.fields["secret"] = True
            p.fields["to"] = to = self.active()[0].base_url
            self.ui.notice(f"{path} is named like a file that holds secrets, so " + (
                "a sub-agent may not read it" if getattr(self, "agent", None) else
                f"reading it needs your OK; allowing sends it to {to}"))
        return p

    def no_git(self, path):
        """In a work session, the copy's .git is hoplon's alone: no file tool may write it."""
        parts = split_rel(path)
        if is_memory_path(parts):
            raise ValueError("memory files under .hoplon/memory cannot be changed with write_file, edit_file or "
                             "delete_file; "
                             "use propose_memory instead")
        if getattr(self, "work", None) and ".git" in parts:
            raise ValueError("in a work session, nothing under .git can be written: hoplon keeps the copy's git")
        scratch = getattr(getattr(self, "work", None), "scratch", None)
        if scratch and not scratch.writable("/".join(parts)):
            writable = [p or "./" for m, p, _ in scratch.rules if m == "w"]
            raise ValueError(f"{path} is read-only in this work session: the user marked only "
                             + (", ".join(writable) if writable else "nothing") + " writable. Leave it as it is, "
                             "and say in your notes if it needs changing")

    def git_note(self, path, state, previous, fields):
        """Before an edit to a real file, is its current version in git? fields["git"] is "save" (approving saves it
        on refs/hoplon/saved first) or "none" (not in a git repository: no way back). Nothing is said for a new file,
        a work session's copy, a file committed as it is, or one whose last change was hoplon's own write."""
        if state is None or getattr(self, "work", None) or previous is None:
            return
        key = Gate.file_key(path)
        if key and getattr(self, "own_writes", {}).get(key) == hashlib.sha256(previous).hexdigest():
            return
        where = git_where(self.wd.root, path)
        if where is None:
            fields["git"] = "none"
        elif not git_has(where[0], where[1], previous):
            fields["git"], fields["_git"] = "save", where

    def save_old(self, p):
        """Carry out fields["git"] == "save": the file's version as reviewed goes on refs/hoplon/saved before it is
        written. Raises StaleApproval if it changed since, ValueError if git can't save it (then nothing is written)."""
        if p.fields.get("git") != "save":
            return None
        path = p.fields["path"]
        state, data = self.wd.snapshot(path)
        if state is None or state[0] != p.fields["_state"][0]:
            raise StaleApproval("the target changed")
        top, rel = p.fields["_git"]
        try:
            commit = git_save(top, rel, data, executable=bool(stat.S_IMODE(state[0][2]) & 0o111))
        except HoplonError as e:
            raise ValueError(f"its current version couldn't be saved in git, so nothing was written: {e}") from None
        self.audit.log("git_save", id=p.id, path=os.path.join(top, rel), ref=SAVED_REF, commit=commit)
        return (f"{path}'s previous version is saved in git ({SAVED_REF}); to get it back: "
                f"git -C {shlex.quote(top)} restore --source={commit[:12]} -- {shlex.quote(rel)}")

    def left(self, path, written, base=None, spans=()):
        """Note the state hoplon's own change left a file in (left_as), so a later change in the same reply that finds
        it changed knows the change was hoplon's. written: the text hoplon wrote, or None for a delete; noted only if
        the file holds exactly that, so a save of yours that came in just after isn't taken for hoplon's. base: the
        text an edit was made against, spans: the parts of it hoplon's edits to it have replaced, as (start, end,
        length of the new text)."""
        if not hasattr(self, "left_as"):
            return
        key = (self.wd.root, Gate.file_key(path))
        try:
            state, data = self.wd.snapshot(path)
        except (ValueError, OSError):
            state, data = False, None
        # Yours, holding exactly what hoplon wrote: another user's copy of it, where they can write, is not hoplon's.
        if (state is None) if written is None else (data is not None and data == written.encode("utf-8")
                                                    and state[0][3] == os.getuid()):
            self.left_as[key] = (state, base, tuple(spans))
        else:
            self.left_as.pop(key, None)

    def changed_by_us(self, path):
        """Is the file as hoplon's own last change left it? Then what changed it since a proposal was made was an
        earlier change in the same reply, not you."""
        entry = getattr(self, "left_as", {}).get((self.wd.root, Gate.file_key(path)))
        if entry is None:
            return False
        try:
            return self.wd.snapshot(path)[0] == entry[0]
        except (ValueError, OSError):
            return False

    def edit_on_top(self, p):
        """An edit made against the file as it was before earlier edits in the same reply: the same replacement, made
        at the same place in the file as those edits left it, if they replaced none of the text it replaces and
        nothing else has changed the file. Only for a file the model may read that doesn't look secret: where it
        may not, it learns no more than that an earlier change got in the way. True if it was written."""
        path, before, span = p.fields["path"], p.fields.get("_before"), p.fields.get("_span")
        entry = getattr(self, "left_as", {}).get((self.wd.root, Gate.file_key(path)))
        if entry is None or before is None or span is None:
            return False
        left_state, base, spans = entry
        if base != before or not self.read_allowed(split_rel(path)):
            return False
        try:                                            # what goes wrong here is the model's to know only as "stale"
            state, data = self.wd.snapshot(path)        # the one snapshot both checked and written against
            if state is None or state != left_state:
                return False
            current = self.wd.decode(data, WRITE_CAP)
        except (ValueError, OSError):
            return False
        if self.secret_text(current, path=path):
            return False
        start, end, _ = span
        if any(start < e and s < end for s, e, _ in spans):
            raise ValueError(f"an earlier change in this reply replaced part of the text this edit replaces in {path}, "
                             "so nothing was written; read it, then propose this change again")
        at = start + sum(n - (e - s) for s, e, n in spans if e <= start)
        old, new = p.fields["_old"], p.fields["_new"]
        if current[at:at + len(old)] != old:
            return False
        updated = current[:at] + new + current[at + len(old):]
        self.wd.write(path, updated, expected=state)
        p.fields.update(_content=updated, _spans=spans + (span,), _on_top=True)
        return True

    def own_write(self, path, content):
        """Note what hoplon wrote, so the next edit to it needn't save that version again (it never was the user's)."""
        key = Gate.file_key(path)
        if key and not getattr(self, "work", None) and hasattr(self, "own_writes"):
            self.own_writes[key] = hashlib.sha256(content.encode("utf-8")).hexdigest()

    def read_only_rules(self):
        """The user's read-only list: the profile's read_only, then the project's .hoplon/read-only (so the project's
        can exempt one with !). In a work session, the list is the real project's, not the copy's."""
        w = getattr(self, "work", None)
        wd = w.home if w else getattr(self, "wd", None)
        listed = getattr(getattr(self, "profile", None), "read_only", None)
        rules = read_only_rules("\n".join(listed if isinstance(listed, list) else []), "your profile")
        if wd is not None:
            try:
                rules += read_only_rules(wd.read(READ_ONLY_FILE), READ_ONLY_FILE)
            except (ValueError, OSError):
                pass
        return rules

    def read_only_why(self, path):
        """Why the model may not change path, or None: it is on the user's read-only list."""
        hit = read_only_match(Gate.read_only_rules(self), "/".join(split_rel(path)))
        if not hit:
            return None
        if hit[3] == "always":
            return f"{READ_ONLY_FILE} is the user's list of read-only files; only the user changes it"
        return f"{path} is read-only: the user's read-only list protects it ({hit[3]}: {hit[2]})"

    def read_only_among(self, names, sub="."):
        """Those of names (paths from the repository's top) on the read-only list, which is of paths from sub."""
        rules, hit = Gate.read_only_rules(self), []
        for n in names:
            rel = n if sub in (".", "") else n[len(sub) + 1:] if n.startswith(sub.rstrip("/") + "/") else None
            if rel and read_only_match(rules, rel):
                hit.append(n)
        return hit

    def read_only_info(self):
        """The read-only list as front ends show it: {"file": the project's list, "rules": [{pattern, source}]}."""
        return {"file": READ_ONLY_FILE, "rules": [{"pattern": r[2], "source": r[3]} for r in Gate.read_only_rules(self)]}

    def add_read_only(self, pattern, source):
        """The user adds a pattern to the project's .hoplon/read-only (the real project's, in a work session)."""
        pattern = pattern.strip()
        if not pattern or "\n" in pattern or "\r" in pattern or "\x00" in pattern or pattern.startswith("#") \
                or len(read_only_rules(pattern, "")) != 1:
            raise HoplonError("a read-only pattern is one line, as in .gitignore, such as data/ or *.h5",
                              EXIT_USAGE, "readonly")
        wd = self.work.home if self.work else self.wd
        try:
            old = wd.read(READ_ONLY_FILE)
        except FileNotFoundError:
            old = "# Files the model may not change (hoplon: :readonly / /readonly). Patterns as in .gitignore.\n"
        except (ValueError, OSError) as err:
            raise HoplonError(f"can't read {READ_ONLY_FILE}: {err}", EXIT_USAGE, "readonly") from None
        if pattern not in [ln.strip() for ln in old.splitlines()]:
            try:
                wd.write(READ_ONLY_FILE, old + ("" if old.endswith("\n") or not old else "\n") + pattern + "\n")
            except (ValueError, OSError) as err:
                raise HoplonError(f"can't write {READ_ONLY_FILE}: {err}", EXIT_USAGE, "readonly") from None
            self.audit.log("read_only_add", pattern=pattern, path=os.path.join(wd.root, READ_ONLY_FILE),
                           source=source)
        return pattern

    def refuse_read_only(self, path):
        why = Gate.read_only_why(self, path)
        if why:
            raise ValueError(why + ". Don't change it any other way either; if the task needs it changed, say so")

    def build_write(self, pid, call_id, args, reason, name):
        path, content = args.get("path"), args.get("content")
        split_rel(path)
        Gate.no_git(self, path)
        Gate.refuse_read_only(self, path)
        if not isinstance(content, str):
            raise ValueError("content must be a string")
        state, previous = self.wd.snapshot(path)
        exists = state is not None
        fields = {"path": path, "exists": exists, "content": content, "reason": reason, "_state": state,
                  "lines": content.count("\n") + (0 if content.endswith("\n") or not content else 1)}
        if exists:
            try:
                fields["diff"] = unified_diff(self.wd.decode(previous, WRITE_CAP), content, path)
            except ValueError as e:
                fields.update(diff=f"(cannot diff the existing file: {e})", undiffable=str(e),
                              mode=f"{stat.S_IMODE(state[0][2]):04o}")
        Gate.git_note(self, path, state, previous, fields)
        return Proposal(pid, "write", call_id, **fields)

    def build_delete(self, pid, call_id, args, reason, name):
        path = args.get("path")
        if not split_rel(path):
            raise ValueError("a file name is required")
        Gate.no_git(self, path)
        Gate.refuse_read_only(self, path)
        state, previous = self.wd.snapshot(path)
        if state is None:
            raise ValueError(f"{path} doesn't exist")
        fields = {"path": path, "reason": reason, "size": len(previous), "_state": state}
        try:
            fields["diff"] = unified_diff(self.wd.decode(previous, WRITE_CAP), "", path)
        except ValueError as e:
            fields.update(diff=f"(cannot show the file: {e})", undiffable=str(e))
        Gate.git_note(self, path, state, previous, fields)
        return Proposal(pid, "delete", call_id, **fields)

    def build_edit(self, pid, call_id, args, reason, name):
        path, old, new = args.get("path"), args.get("old_text"), args.get("new_text")
        if not isinstance(old, str) or not isinstance(new, str) or not old:
            raise ValueError("old_text and new_text are required")
        parts = split_rel(path)
        Gate.no_git(self, path)
        Gate.refuse_read_only(self, path)
        secret = False
        try:
            state, previous = self.wd.snapshot(path)
            if state is None:
                raise FileNotFoundError(f"{path} does not exist")
            current = self.wd.decode(previous, WRITE_CAP)
            secret = self.secret_text(current, path=path)
            n = current.count(old)
            if n != 1:
                raise ValueError(f"old_text appears {n} times in {path}; it must appear exactly once")
        except (ValueError, OSError) as e:
            if self.read_allowed(parts) and not secret:
                raise
            # The model may not learn anything about this file, so it only hears "declined".
            p = Proposal(pid, "invalid", call_id, tool=name)
            p.error = f"edit of {show_exact(path)} not applied, and the model was only told it was declined: {e}"
            p.reply = "declined by the user"
            return p
        updated = current.replace(old, new, 1)
        at = current.index(old)
        fields = {"_before": current, "_span": (at, at + len(old), len(new))}
        Gate.git_note(self, path, state, previous, fields)
        return Proposal(pid, "edit", call_id, path=path, diff=unified_diff(current, updated, path),
                        reason=reason, _content=updated, _state=state, _old=old, _new=new, **fields)

    def build_plan(self, pid, call_id, args, reason, name):
        return Proposal(pid, "plan", call_id, **parse_plan(args))

    def build_work_plan(self, pid, call_id, args, reason, name):
        if not self.work:
            raise ValueError("propose_work_plan is only available in a work session")
        goal, items = args.get("goal"), args.get("items")
        if not isinstance(goal, str) or not plain_text(goal).strip():
            raise ValueError("goal is required")
        if not isinstance(items, list) or not 1 <= len(items) <= PLAN_STEPS:
            raise ValueError(f"items must be a list of 1 to {PLAN_STEPS} lines of text")

        def valid_check(c):
            if not isinstance(c, str):
                raise ValueError("each check must be a command string")
            c = plain_text(c).strip()
            if not c or len(c.splitlines()) != 1 or "\t" in c or "\x00" in c:
                raise ValueError("each check must be one non-empty line")
            if len(c) > WORK_CHECK_MAX:
                raise ValueError(f"each check must be at most {WORK_CHECK_MAX} characters")
            return c

        def valid_note(t):
            if not isinstance(t, str):
                raise ValueError("each item's notes must be text")
            t = plain_text(t).strip()
            if "\x00" in t:
                raise ValueError("each item's notes must be plain text")
            if len(t) > WORK_PLAN_NOTES_MAX:
                raise ValueError(f"each item's notes must be at most {WORK_PLAN_NOTES_MAX} characters")
            return t

        titles, checks, notes = [], {}, {}
        for n, x in enumerate(items, 1):
            if isinstance(x, str):
                t, c = x, None
            elif isinstance(x, dict) and not (set(x) - {"title", "check", "notes"}) and isinstance(x.get("title"), str):
                t, c = x["title"], x.get("check")
                if x.get("notes") is not None and (nt := valid_note(x["notes"])):
                    notes[str(n)] = nt
            else:
                raise ValueError(f"items must be a list of 1 to {PLAN_STEPS} lines of text")
            t = plain_text(t).strip()
            if not t:
                raise ValueError(f"items must be a list of 1 to {PLAN_STEPS} lines of text")
            if len(t.splitlines()) != 1 or "\t" in t:     # any line break, U+2028 too
                raise ValueError("each item must be one line of text")
            titles.append(t)
            if c is not None:
                checks[str(n)] = valid_check(c)
        raw_checks = args.get("checks")
        if raw_checks is not None:
            if not isinstance(raw_checks, dict):
                raise ValueError("checks must be an object mapping item numbers to commands")
            valid_keys = {str(i) for i in range(1, len(titles) + 1)}
            for k, v in raw_checks.items():
                if not isinstance(k, str) or k not in valid_keys:
                    raise ValueError(f"check key {k!r} must be a valid item number (1..{len(titles)})")
                if k in checks:
                    raise ValueError(f"item {k} has checks in both items and checks")
                checks[k] = valid_check(v)
        raw_notes = args.get("notes")
        if raw_notes is not None:
            if not isinstance(raw_notes, dict):
                raise ValueError("notes must be an object mapping item numbers to text")
            valid_keys = {str(i) for i in range(1, len(titles) + 1)}
            for k, v in raw_notes.items():
                if not isinstance(k, str) or k not in valid_keys:
                    raise ValueError(f"notes key {k!r} must be a valid item number (1..{len(titles)})")
                if k in notes:
                    raise ValueError(f"item {k} has notes in both items and notes")
                if nt := valid_note(v):
                    notes[k] = nt
        checks = {k: checks[k] for k in sorted(checks, key=int)}
        notes = {k: notes[k] for k in sorted(notes, key=int)}
        goal = plain_text(goal).strip()
        return Proposal(pid, "work_plan", call_id, goal=goal, items=titles, reason=goal,
                        **({"checks": checks} if checks else {}), **({"notes": notes} if notes else {}))

    def build_finish(self, pid, call_id, args, reason, name):
        if not self.work:
            raise ValueError("finish_item is only available in a work session")
        if not self.work.items:
            raise ValueError("there is no approved plan yet: propose one with propose_work_plan")
        n, summary = args.get("n"), args.get("summary")
        if type(n) is not int or not isinstance(summary, str) or not summary.strip():
            raise ValueError("n (the item's number) and summary are required")
        if not self.work.current:
            raise ValueError("every item is done: reply with a short summary of the work")
        if n != self.work.current:
            raise ValueError(f"item {n} is not the current item: finish item {self.work.current} first")
        notes = args.get("notes")
        if notes is not None and not isinstance(notes, str):
            raise ValueError("notes must be text")
        summary = plain_text(summary).strip()
        if not summary:
            raise ValueError("n (the item's number) and summary are required")
        item_check = self.work.items[n - 1].get("check")
        p = Proposal(pid, "finish", call_id, n=n, summary=one_line(summary)[0][:200], reason=summary,
                     test=self.work.test, notes=plain_text(notes or "").strip()[:WORK_NOTES_MAX],
                     **({"check": item_check} if item_check else {}))
        return p

    def build_retry(self, pid, call_id, args, reason, name):
        w = self.work
        if not w or w.role != "review":
            raise ValueError("retry_item is only for reviewing an item that used its steps")
        n, hint = args.get("n"), args.get("hint")
        if type(n) is not int or not isinstance(hint, str) or not hint.strip():
            raise ValueError("n (the item's number) and hint are required")
        if n != w.current:
            raise ValueError(f"item {n} is not the one under review: that is item {w.current}")
        p = Proposal(pid, "retry", call_id, n=n, hint=plain_text(hint).strip()[:WORK_NOTES_MAX], reason=hint)
        return p

    def build_log(self, pid, call_id, args, reason, name):
        if not getattr(self, "log_unlocked", False):
            raise ValueError("hoplon_log is locked; the user can unlock it for this session with :log unlock or /log unlock")
        unknown = set(args) - {"mode", "group_by", "event", "since_hours", "endpoint", "model", "error_only", "limit", "reason"}
        if unknown:
            raise ValueError(f"unknown argument(s): {', '.join(sorted(unknown))}")
        mode = args.get("mode", "summary")
        if mode not in ("summary", "recent"):
            raise ValueError("mode must be 'summary' or 'recent'")
        group_by = args.get("group_by", "event")
        if group_by not in LOG_GROUPS:
            raise ValueError(f"group_by must be one of {', '.join(LOG_GROUPS)}")
        since_hours = args.get("since_hours", 168)
        if type(since_hours) is not int or not 1 <= since_hours <= 8760:
            raise ValueError("since_hours must be an integer from 1 to 8760")
        limit = args.get("limit", 20)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("limit must be an integer from 1 to 50")
        error_only = args.get("error_only", False)
        if type(error_only) is not bool:
            raise ValueError("error_only must be true or false")
        cleaned = {}
        for k, cap in (("event", 40), ("endpoint", 80), ("model", 160)):
            v = args.get(k)
            if v is None or v == "":
                cleaned["event_filter" if k == "event" else k] = None
            elif isinstance(v, str) and len(v.strip()) <= cap:
                cleaned["event_filter" if k == "event" else k] = v.strip()
            else:
                raise ValueError(f"{k} must be a short string (at most {cap} characters)")
        return Proposal(pid, "log", call_id, mode=mode, group_by=group_by, since_hours=since_hours,
                        limit=limit, error_only=error_only, reason=reason, **cleaned)

    @staticmethod
    def _check_schema(val, schema, path="args", depth=0):
        """Validate a JSON value against a registered tool's JSON Schema (types, required, properties,
        additionalProperties, enum, items, numeric/length/pattern bounds). Raises ValueError on mismatch."""
        if not isinstance(schema, dict) or depth > 16:
            return
        if "enum" in schema and isinstance(schema["enum"], list):
            if not any(type(val) is type(e) and val == e for e in schema["enum"]):
                raise ValueError(f"{path}: value must be one of {schema['enum']!r}")
        want = schema.get("type")
        if want is not None:
            wants = want if isinstance(want, list) else [want]
            ok = False
            for t in wants:
                if t == "null" and val is None:
                    ok = True
                elif t == "boolean" and type(val) is bool:
                    ok = True
                elif t == "integer" and type(val) is int:
                    ok = True
                elif t == "number" and type(val) in (int, float):
                    ok = True
                elif t == "string" and isinstance(val, str):
                    ok = True
                elif t == "array" and isinstance(val, list):
                    ok = True
                elif t == "object" and isinstance(val, dict):
                    ok = True
            if not ok:
                raise ValueError(f"{path}: expected type {want!r}")
        if isinstance(val, str):
            if type(schema.get("minLength")) is int and len(val) < schema["minLength"]:
                raise ValueError(f"{path}: shorter than minLength {schema['minLength']}")
            if type(schema.get("maxLength")) is int and len(val) > schema["maxLength"]:
                raise ValueError(f"{path}: longer than maxLength {schema['maxLength']}")
            if isinstance(schema.get("pattern"), str):
                try:
                    if not re.search(schema["pattern"], val):
                        raise ValueError(f"{path}: does not match pattern")
                except re.error:
                    pass
        elif type(val) in (int, float):
            if type(schema.get("minimum")) in (int, float) and val < schema["minimum"]:
                raise ValueError(f"{path}: below minimum {schema['minimum']}")
            if type(schema.get("maximum")) in (int, float) and val > schema["maximum"]:
                raise ValueError(f"{path}: above maximum {schema['maximum']}")
        elif isinstance(val, list):
            if type(schema.get("minItems")) is int and len(val) < schema["minItems"]:
                raise ValueError(f"{path}: fewer than {schema['minItems']} items")
            if type(schema.get("maxItems")) is int and len(val) > schema["maxItems"]:
                raise ValueError(f"{path}: more than {schema['maxItems']} items")
            if isinstance(schema.get("items"), dict):
                for i, item in enumerate(val):
                    Gate._check_schema(item, schema["items"], f"{path}[{i}]", depth + 1)
        elif isinstance(val, dict):
            props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
            req = schema.get("required") if isinstance(schema.get("required"), list) else []
            for k in req:
                if isinstance(k, str) and k not in val:
                    raise ValueError(f"{path}: missing required field '{k}'")
            addl = schema.get("additionalProperties", True)
            for k, v in val.items():
                if k in props:
                    Gate._check_schema(v, props[k], f"{path}.{k}", depth + 1)
                elif addl is False:
                    raise ValueError(f"{path}: unexpected field '{k}'")
                elif isinstance(addl, dict):
                    Gate._check_schema(v, addl, f"{path}.{k}", depth + 1)

    def build_external(self, pid, call_id, args, reason, name):
        schema = (self.external.get(name) or {}).get("function", {}).get("parameters")
        if isinstance(schema, dict):
            Gate._check_schema(args, schema)
        return Proposal(pid, "external", call_id, tool=name, args=args,
                        **self.external_origin.get(name, {"origin": "registered"}))

    def build_tool(self, pid, call_id, args, reason, name):
        cmd = self.set_tools[name]
        values = cmd.check(args)
        p = Proposal(pid, "tool", call_id, set=cmd.set, tool=cmd.name, source=cmd.source, params=values,
                     argv=cmd.shown(values), access=cmd.access, reason=cmd.describe, _cmd=cmd,
                     **({"as_user": cmd.as_user} if cmd.as_user else {}),
                     **({"network": cmd.reaches()} if cmd.reaches() else {}))
        return p

    def search_proposal(self, pid, call_id, args, reason, name="search_files"):
        pattern, path, glob = args.get("pattern"), args.get("path", "."), args.get("glob")
        if not isinstance(pattern, str) or not pattern or "\n" in pattern or len(pattern) > 200:
            raise ValueError("pattern must be one line of text, at most 200 characters")
        if not isinstance(path, str) or (glob is not None and (not isinstance(glob, str) or len(glob) > 100)):
            raise ValueError("path and glob must be strings")
        is_regex = args.get("regex", False)
        ignore_case = args.get("ignore_case", False)
        files_only = args.get("files_only", False)
        context = args.get("context", 0)
        if not isinstance(is_regex, bool) or not isinstance(ignore_case, bool) or not isinstance(files_only, bool):
            raise ValueError("regex, ignore_case and files_only must be booleans")
        if type(context) is not int or not 0 <= context <= SEARCH_CONTEXT_MAX:
            raise ValueError(f"context must be an integer from 0 to {SEARCH_CONTEXT_MAX}")
        if is_regex:
            _compile_search_regex(pattern, ignore_case)
        parts = split_rel(path) if path not in ("", ".", "./") else []
        if is_hidden(parts):
            raise ValueError("hidden directories are not searched")
        fields = {"path": path or ".", "pattern": pattern, "reason": reason}
        if glob:
            fields["glob"] = glob
        if is_regex:
            fields["regex"] = True
        if ignore_case:
            fields["ignore_case"] = True
        if context:
            fields["context"] = context
        if files_only:
            fields["files_only"] = True
        return Proposal(pid, "search", call_id, **fields)

    def search(self, p):
        """Run a read-only grep-like search_files: (what the model gets, a note for the user)."""
        f = p.fields
        is_regex = bool(f.get("regex"))
        ignore_case = bool(f.get("ignore_case"))
        files_only = bool(f.get("files_only"))
        context = 0 if files_only else int(f.get("context") or 0)
        if is_regex:
            _compile_search_regex(f["pattern"], ignore_case)
            matcher = RegexMatcher(f["pattern"], ignore_case)
        try:
            return self._search(f, is_regex, ignore_case, files_only, context, matcher if is_regex else None)
        finally:
            if is_regex:
                matcher.close()

    def _search(self, f, is_regex, ignore_case, files_only, context, matcher):
        fold = (lambda t: t.casefold()) if (ignore_case and not is_regex) else (lambda t: t)
        needle = None if is_regex else fold(f["pattern"])
        excused = self.cfg.not_secret()
        hits, match_count, files, skipped, stopped = [], 0, 0, {}, None
        deadline = time.monotonic() + SEARCH_SECONDS

        def snippet(line, at=0):
            start = max(0, min(at - SEARCH_LINE // 4, len(line) - SEARCH_LINE))
            return f"{'…' if start else ''}{line[start:start + SEARCH_LINE]}{'…' if start + SEARCH_LINE < len(line) else ''}"

        for rel in self.wd.walk(f["path"]):
            if f.get("glob") and not fnmatch.fnmatchcase(rel.rsplit("/", 1)[-1], f["glob"]):
                continue
            if files == SEARCH_FILES:
                stopped = f"after {SEARCH_FILES} files"
                break
            if time.monotonic() > deadline:
                stopped = f"after {SEARCH_SECONDS} seconds"
                break
            files += 1
            try:
                text = self.wd.read(rel)
            except (ValueError, OSError):
                skipped["binary, large or unreadable"] = skipped.get("binary, large or unreadable", 0) + 1
                continue
            if not is_regex and needle not in fold(text):
                continue
            lines = text.splitlines()
            found = []
            if is_regex:
                try:
                    found = matcher.find([line[:SEARCH_REGEX_LINE] for line in lines], files_only, deadline)
                except RegexMatcher.TooSlow:
                    stopped = (f"after {SEARCH_SECONDS} seconds, in {rel}: the pattern was still matching there, "
                               "so it may backtrack without end; simplify it")
                    break
            else:
                for idx, line in enumerate(lines):
                    at = fold(line).find(needle)
                    if at >= 0:
                        found.append((idx, at))
                        if files_only:
                            break
            if not found:
                continue
            if self.secret_text(text, excused, rel):
                skipped["looking like secrets"] = skipped.get("looking like secrets", 0) + 1
                continue
            if files_only:
                hits.append(rel)
                match_count += 1
                if match_count == SEARCH_MATCHES:
                    stopped = f"at {SEARCH_MATCHES} files"
                    break
                continue
            if context == 0:
                for idx, at in found:
                    hits.append(f"{rel}:{idx + 1}: {snippet(lines[idx], at)}")
                    match_count += 1
                    if match_count == SEARCH_MATCHES:
                        stopped = f"at {SEARCH_MATCHES} matches"
                        break
            else:
                room = SEARCH_MATCHES - match_count
                kept = found[:room]
                match_map = dict(kept)
                hunks = []
                for idx, _at in kept:
                    lo, hi = max(0, idx - context), min(len(lines) - 1, idx + context)
                    if hunks and lo <= hunks[-1][1] + 1:
                        hunks[-1][1] = max(hunks[-1][1], hi)
                    else:
                        hunks.append([lo, hi])
                if hits and hunks:
                    hits.append("--")
                for h_i, (lo, hi) in enumerate(hunks):
                    if h_i > 0:
                        hits.append("--")
                    for j in range(lo, hi + 1):
                        if j in match_map:
                            hits.append(f"{rel}:{j + 1}: {snippet(lines[j], match_map[j])}")
                        else:
                            hits.append(f"{rel}-{j + 1}- {snippet(lines[j], 0)}")
                match_count += len(kept)
                if len(found) > room or match_count == SEARCH_MATCHES:
                    stopped = f"at {SEARCH_MATCHES} matches"
            if stopped:
                break
        out, counts = redact("\n".join(hits), self.secrets())
        tail = [f"(stopped {stopped}; narrow it with path or glob)"] if stopped else []
        tail += [f"(skipped {n} file{'' if n == 1 else 's'} {why})" for why, n in sorted(skipped.items())]
        result = "\n".join(([out] if out else ["(no matches)"]) + tail)
        unit = "matching files" if files_only else "matches"
        return result, f"{match_count} {unit} in {files} files" + (f", stopped {stopped}" if stopped else "")

    def files(self, path):
        """One directory as a file tree shows it: each entry, whether it looks like it holds secrets, and
        whether reading it would ask first. Contents are read only to classify them; none of this reaches
        the model. secret is None when hoplon would not read the file at all (too big, binary, unreadable)."""
        parts = split_rel(path) if path not in ("", ".", "./") else []
        rows = []
        entries, truncated = self.wd.list(path)
        excused = self.cfg.not_secret()
        for name, kind, size in entries:
            sub = parts + [name]
            row = {"name": name, "kind": kind, "size": size, "hidden": is_hidden(sub)}
            if kind == "file":
                try:
                    row["secret"] = self.secret_text(self.wd.read("/".join(sub)), excused, "/".join(sub))
                except (ValueError, OSError):
                    row["secret"] = None
                row["asks"] = not self.read_allowed(sub) or row["secret"] is not False
            rows.append(row)
        return rows, truncated

    def view(self, path, whole=False):
        """A file for the user's viewer: read through the same checks as the model's reads, with what looks secret
        masked, or with whole (to judge whether it holds real secrets, before marking it) only the endpoint key. It
        goes to the wrapper only, never into the session. Returns (text, size, secret, redacted, sha256)."""
        text = self.wd.read(path)
        secret = self.secret_text(text, path=path)
        if whole:
            shown, counts = text, {}
            for k in sorted({k for k in self.secrets() if k and len(k) >= 8}, key=len, reverse=True):
                if k in shown:
                    counts["endpoint key"] = counts.get("endpoint key", 0) + shown.count(k)
                    shown = shown.replace(k, "[REDACTED endpoint key]")
        else:
            shown, counts = redact(text, self.secrets(), code=is_code(path))
        self.audit.log("user_read", path=path, chars=len(text), secret=secret)
        return shown, len(text.encode()), secret, counts, text_digest(text)

    def standing(self, p):
        """The one place that answers "is this already approved, and by what?": the rule (AUTO_RULES) that approves
        p without asking, or None, and p asks. decide() calls it once for each proposal, after match_plan has held
        the proposal to an approved plan. SECURITY.md describes each rule.

        offline_run: a sandboxed run with the network off. coding_read: in coding mode, a read, listing or search
        that isn't hidden. plan_read: a read or listing an approved plan names. plain_tool and blessed_auto: a
        tool its set, or your blessing, lets run. work_copy: an edit in a work session's copy.
        approved_file: with edits approved-files, a further edit to a file you approved one for. work_step: a work
        session's own finish or retry. blessed_skill: skills the model suggested, which are all blessed (suggest_skills
        names no other). agent_same_server and agent_endpoint: a sub-agent where it may go without asking (each of
        its own requests passes through here again). A read is read now, so a file that looks secret asks even so."""
        k, f = p.kind, p.fields
        if k == "sandbox":
            return None if f["network"] else "offline_run"
        if k == "log":
            return "log_read" if getattr(self, "log_unlocked", False) else None
        if k == "memory_read":
            return "memory_read" if self.ui.performs else None
        if k == "state":
            return "state_read"
        if k == "skills":
            return "blessed_skill"      # only blessed skills can be suggested, and switching one on checks again
        if k == "agent":        # a model the server lists that you never named asks, unless agents.listed_models
            agents = self.profile.agents if self.profile else AGENTS_DEFAULT
            if agents["ask"] or (f["listed_model"] and not agents["listed_models"]):
                return None
            return ("agent_same_server" if f["same_server"] else
                    "agent_endpoint" if f["endpoint"] in agents["endpoints"] else None)
        if k == "memory":
            return "work_defer" if self.work else None
        if k == "search":
            parts = split_rel(f["path"]) if f["path"] not in (".", "./", "") else []
            return "coding_read" if self.read_allowed(parts) else None
        if k in ("finish", "retry"):
            return "work_step"
        if k == "tool":
            cmd = f["_cmd"]
            return None if not cmd.auto else "plain_tool" if cmd.plain() else "blessed_auto"
        if k in ("read", "list"):
            parts = split_rel(f["path"]) if f["path"] not in (".", "./", "") else []
            rule = ("coding_read" if self.read_allowed(parts) else
                    "plan_read" if f.get("plan_step") and not is_hidden(parts) else None)
            return rule if rule and (k == "list" or self.read_now(p)) else None
        if k in ("edit", "write", "delete"):
            if self.work:
                return "work_copy" if self.work_edit(p) else None
            return "approved_file" if k != "delete" and self.auto_edit(p) else None
        return None

    def grant(self, p, rule):
        """Approve p without asking, by one of the rules its kind allows (Kind.rules). decide() logs each one."""
        if rule not in PROPOSAL_KINDS[p.kind].rules:
            raise RuntimeError(f"rule {rule!r} may not approve a {p.kind} proposal")
        p.auto, p.rule = True, rule

    def read_now(self, proposal):
        """Read a file that a rule would let the model read, so what is sent is exactly what was checked for secrets.
        False if it looks secret, so it asks. A read that fails (a missing, binary or oversized file) is approved
        too and reports its error: there is nothing secret to ask about."""
        path = proposal.fields["path"]
        if proposal.fields.get("secret"):       # named like a file that holds secrets
            return False
        try:
            text = self.wd.read(path)
        except (ValueError, OSError) as e:
            proposal.fields["_read_error"] = e
            return True
        if self.secret_text(text, path=path):
            proposal.fields["secret"] = True
            proposal.fields["_asked"] = text_digest(text)   # what you are asked about: a "no secrets" binds to it
            proposal.fields["to"] = to = self.active()[0].base_url     # where it goes: a planner may be elsewhere
            self.ui.notice(f"{path} looks like it contains secrets, so " + (
                "a sub-agent may not read it" if getattr(self, "agent", None) else
                f"reading it needs your OK; allowing sends it to {to}"))
            return False
        proposal.fields["_read_text"] = text
        return True

    def remember_not_secret(self, path, text, asked):
        """You said this file holds no secrets: don't ask about this exact text again. asked is the sha256 of the text
        that was checked when you were asked; if the file changed while you decided, nothing is remembered. The same
        limits as :not_secret: not a name that is a secret by definition, nothing in .git, not the endpoint key."""
        parts = split_rel(path)
        why = ("its name says it holds secrets, so it will still ask" if any(secret_name(x) for x in parts) else
               "files in .git always ask" if ".git" in parts else
               "it holds the endpoint's key, so it will still ask" if any(k and k in text for k in self.secrets()) else
               "it changed while you decided, so it will ask again" if text_digest(text) != asked else None)
        if why:
            self.ui.notice(f"{path} not marked: {why}")
            return
        digest = text_digest(text)
        where = os.path.join(self.wd.root, path)
        self.cfg.set_not_secret(digest, where)
        self.audit.log("not_secret", path=where, sha256=digest)
        self.ui.notice(f"{path}: you said it holds no secrets, so it won't ask again until the file changes")

    def mark_not_secret(self, path, sha256, source):
        """You said this file holds no secrets, from your own command (:not_secret, or hoplon-tui's files pane), not
        the model's. sha256 is of the text you looked at: if the file has changed since, nothing is marked. Only a
        file caught by its contents can be marked: never a name that is a secret by definition (.env, id_rsa, *.key),
        never anything in .git, never a file holding the endpoint key. Raises HoplonError (kind not_secret)."""
        def no(why):
            raise HoplonError(f"{show_exact(path)} not marked: {why}", kind="not_secret")
        try:
            parts = split_rel(path)
        except ValueError as err:
            no(str(err))
        if any(secret_name(p) for p in parts):
            no("its name says it holds secrets, so the sandbox always hides it")
        if ".git" in parts:
            no("files in .git can't be marked")
        try:
            text = self.wd.read("/".join(parts))
        except (ValueError, OSError) as err:
            no(str(err))
        if any(k and k in text for k in self.secrets()):
            no("it holds the endpoint's key")
        if not looks_secret(text, "/".join(parts)):
            no("nothing in it looks like a secret, so there is nothing to mark")
        digest = text_digest(text)
        if digest != sha256:
            no("it changed since you looked at it; look again")
        where = os.path.join(self.wd.root, *parts)
        self.cfg.set_not_secret(digest, where)
        self.audit.log("not_secret", path=where, sha256=digest, source=source)
        return {"path": "/".join(parts), "sha256": digest}

    def secret_report(self, source=None):
        """What a sandboxed run here would hide, and why (secret_report), for the user's :secrets; in a work session,
        the real project's. One scanner is kept, so a second report reads only the files that changed."""
        w = getattr(self, "work", None)
        root = os.path.realpath((w.home if w else self.wd).root)
        scan = getattr(self, "_secret_scan", None)
        if scan is None or scan.root != root:
            scan = self._secret_scan = Sandbox({"engine": "auto", "image": "", "network": False}, root,
                                               lambda *a, **k: None)
        rows = secret_report(root, self.secrets(), self.cfg.not_secret, scanner=scan)
        if source:
            self.audit.log("secrets_report", source=source, hidden=sum(r["why"] != "excused" for r in rows),
                           content=sum(r["why"] == "content" for r in rows))
        return rows

    def offer_secrets(self):
        """Before the first sandboxed run of a session, and when a work session starts: if files that look like
        secrets would be hidden and you haven't marked them, say how many, once for each set of them (a changed or
        new file says it again), and how to review them. It only tells you; nothing waits for an answer."""
        if getattr(self, "_secrets_offered", False):
            return
        self._secrets_offered = True
        try:
            rows = [r for r in self.secret_report() if r["why"] == "content"]
        except HoplonError:
            return              # the run says why itself
        if not rows:
            return
        key = text_digest("\n".join(f"{r['path']}\0{r.get('sha256', '')}" for r in rows))
        w = getattr(self, "work", None)
        root = os.path.realpath((w.home if w else self.wd).root)
        path = os.path.join(self.cfg.home, "secrets-offered.json")
        seen = read_state_json(path, {}) or {}
        seen = seen if isinstance(seen, dict) else {}
        if seen.get(root) == key:
            return
        seen[root] = key
        try:
            write_private(path, json.dumps(seen, indent=2, sort_keys=True) + "\n")
        except OSError:
            pass
        n = len(rows)
        names = ", ".join(one_line(r["path"])[0] for r in rows[:3]) + (f" and {n - 3} more" if n > 3 else "")
        one = n == 1
        self.ui.notice(f"{n} file{'' if one else 's'} {'looks' if one else 'look'} as if {'it holds' if one else 'they hold'} "
                       f"secrets, so the sandbox will show {'it' if one else 'them'} empty: {names}. If any hold no "
                       "real secrets (test fixtures, say), :secrets (/secrets in hoplon-tui) lists them for you to mark.")

    def read_allowed(self, parts):
        """Would reading this path be allowed without asking? (coding mode, not hidden or secret-named)"""
        return bool(self.session.coding and not is_hidden(parts)
                    and not any(secret_name(x) for x in parts) and self.ui.performs)

    def decide(self, props):
        for p in props:
            if not p.error:
                self.match_plan(p)
                if p.kind in ("edit", "write", "delete", "sandbox") and self.work:
                    p.fields["in_copy"] = True      # it lands in (or runs on) the copy, asked or not: the card says so
                rule = self.standing(p)
                if rule:
                    self.grant(p, rule)
                    if rule in ("work_copy", "approved_file"):
                        p.fields["work" if rule == "work_copy" else "approved_file"] = True
        for p in props:
            p.decision = None
            if p.error:
                self.audit.log("invalid_call", id=p.id, tool=p.fields.get("tool"), error=p.error,
                               **({"agent": self.agent} if getattr(self, "agent", None) else {}))
                if p.reply:
                    self.ui.notice(f"[{p.id}] {p.error}")
                else:
                    tool = one_line(str(p.fields.get("tool") or "tool"))[0]
                    self.ui.notice(f"[{p.id}] rejected invalid {tool} call ({p.error}); telling the model")
                continue
            rec = {k: v for k, v in p.event().items()
                   if k not in ("type", "content", "diff", "command", "steps", "checks")}
            if p.kind in ("command", "sandbox"):
                rec.update(command_fingerprint(p.fields["command"]))
            if p.kind == "plan":
                rec["steps"] = [audit_step(st) for st in p.fields["steps"]]
            if p.kind == "work_plan" and p.fields.get("checks"):
                rec["checks"] = {k: command_fingerprint(v) for k, v in p.fields["checks"].items()}
            self.audit.log("proposal", **rec)
        live = [p for p in props if not p.error]
        for p in live:
            if p.auto:          # every approval by a rule, in the same record a user's decision gets
                self.audit.log("decision", id=p.id, decision="accept", by=p.rule)
        for p in live:
            if p.kind == "samples":
                self.ui.show_samples(p)
            elif PROPOSAL_KINDS[p.kind].shown:
                self.ui.show_command(p)
            elif p.auto:
                p.decision = "accept"
                self.ui.show_auto(p)
        if any(PROPOSAL_KINDS[p.kind].shown for p in live):
            self.notify("command")      # once, however many commands were shown
        pending = [p for p in live if not PROPOSAL_KINDS[p.kind].shown and not p.auto]
        ep = self.active()[0] if self.work else None
        for p in pending:       # a read for a planner elsewhere: the question says where it goes
            if (ep and ep.destination_id() != self.endpoint.destination_id()
                    and p.kind in ("read", "list", "search") and "to" not in p.fields):
                p.fields["to"] = ep.base_url
                self.ui.notice(f"allowing {p.id} sends what it reads to the planner, at {ep.base_url}")
        if pending:
            self.notify("approval", count=len(pending), kinds=sorted({p.kind for p in pending}))
            self.ui.decide(pending)
        for p in pending:
            if p.kind != "external":    # the wrapper's answer (ok, declined, error) is its result, not a decision
                p.decision = p.decision if p.decision in ("accept", "decline") else "decline"
                self.audit.log("decision", id=p.id, decision=p.decision,      # a sub-agent's: refused, not yours
                               **({"by": "agent_refused"} if getattr(self, "agent", None) else {}))
                if p.kind == "skills" and p.decision != "accept":
                    self.declined_skills.update(p.fields["names"])     # the model may not suggest them again
            if p.kind in ("edit", "write") and self.edits == "approved-files":
                key = self.file_key(p.fields.get("path"))
                if p.decision == "accept" and key and key not in self.approved_files:
                    self.approved_files.add(key)
                    self.audit.log("edits_remember", path=key, id=p.id)
                    self.ui.edits(self.edits_info())
                elif p.decision != "accept" and key in self.approved_files:
                    self.approved_files.discard(key)        # a decline: that file asks again
                    self.audit.log("edits_forget", path=key, id=p.id)
                    self.ui.edits(self.edits_info())
            if p.kind == "plan" and p.decision == "accept":
                self.adopt_plan(p)

    def match_plan(self, p):
        """Hold a proposal to the approved plan. A planned read is labelled with its step, and standing() approves it
        (unless the file is hidden or looks secret); a planned command, word for word as approved, is marked
        preapproved, for the wrapper to run without asking again; a planned edit or write is labelled, and still
        asks. A command, edit or write the
        plan doesn't name is flagged off_plan. Each approved command step is preapproved once; proposed again, it is
        marked plan_repeat and asks. hoplon still runs nothing itself."""
        if not self.plan or p.kind not in ("command", "read", "list", "edit", "write"):
            return
        steps = [st for st in self.plan["steps"] if st["approved"]]
        if p.kind == "command":
            same = [st for st in steps if st["kind"] == "command" and st["command"] == p.fields["command"]]
            hit = next((st for st in same if st["status"] == "todo"), None)
            if hit is None and same:            # run once already: in the plan, but it asks again
                p.fields["plan_step"], p.fields["plan_repeat"] = same[0]["n"], True
                self.audit.log("plan_repeat", id=p.id, step=same[0]["n"])
                return
        else:
            try:
                where = "/".join(split_rel(p.fields["path"])) if p.fields["path"] not in (".", "./", "") else ""
            except ValueError:
                return
            kinds = ("read",) if p.kind in ("read", "list") else ("edit", "write")
            hit = next((st for st in steps if st["kind"] in kinds and st["_where"] == where), None)
        if hit is None:
            if p.kind in ("command", "edit", "write"):
                p.fields["off_plan"] = True
            return
        p.fields["plan_step"] = hit["n"]
        if p.kind == "command":
            p.fields["preapproved"] = True
            p.fields["plan_id"] = self.plan["id"]
            hit["status"] = "done"
        self.audit.log("plan_match", id=p.id, step=hit["n"], kind=p.kind)
        self.ui.plan(self.plan)

    def adopt_plan(self, p):
        approve = getattr(p, "approve", None)
        edits = getattr(p, "edits", None) or {}
        steps = []
        for st in p.fields["steps"]:
            st = dict(st)
            st["approved"] = approve is None or st["n"] in approve
            if st["kind"] == "command" and st["approved"] and edits.get(st["n"]):
                st["command"], st["edited"] = edits[st["n"]], True
            st["status"] = "todo" if st["approved"] else "left out"
            st["_where"] = "/".join(split_rel(st["path"])) if st.get("path") not in (None, ".", "./", "") else ""
            steps.append(st)
        self.plan = {"id": p.id, "goal": p.fields["goal"], "steps": steps}
        self.audit.log("plan", id=p.id, approved=[st["n"] for st in steps if st["approved"]],
                       edited=[st["n"] for st in steps if st.get("edited")])
        self.ui.plan(self.plan)

    def clear_plan(self):
        if self.plan:
            self.audit.log("plan_cleared", id=self.plan["id"])
        self.plan = None
        self.ui.plan(None)

    def perform(self, p):
        """Carry out a decided proposal and return what the model is told. A kind the wrapper answers runs whatever
        the answer; any other runs only if accepted."""
        if p.error:
            return p.reply or f"error: {p.error}"
        kind = PROPOSAL_KINDS[p.kind]
        if not (kind.shown or kind.answered) and p.decision != "accept":
            if p.fields.get("_asks"):
                return f"declined by the user. (This change asked them rather than applying on its own: {p.fields['_asks']}.)"
            return "declined by the user"
        return getattr(Gate, kind.perform)(self, p)

    def perform_command(self, p):
        if p.fields.get("preapproved"):
            return (f"step {p.fields.get('plan_step', '?')} of the plan the user approved: handed to the user to run, "
                    "perhaps at once. Your turn ends here. Wait for its output: it comes in the user's next message, "
                    "and nothing that depends on it should be done before then.")
        return "shown to the user, not run. If they run it, they may send you the output."

    def perform_skills(self, p):
        """Switch them on, carried by this call's result. A skill that can't be (its blessing changed since) is
        reported, and the others still go on."""
        p.carry, failed = {}, []
        for n in p.fields["names"]:
            try:
                self.set_skill(n, True, source="suggestion", carry=False)
            except HoplonError as e:
                failed.append(f"{n} ({e})")
                continue
            s = next(s for s in self.skills if s.name == n)
            p.carry[n] = self.skill_block(s, "switched on at your suggestion: the user blessed it" if p.auto else
                                          "switched on by the user at your suggestion")
        self.ui.skills_changed(self.skill_rows())
        head = (f"switched on: {', '.join(p.carry)}." if p.carry else "none was switched on.") + \
            (f" Not switched on: {'; '.join(failed)}." if failed else "")
        return head + "".join(p.carry.values())

    def perform_agent(self, p):
        """Run the sub-agent (Engine.run_agent): its report is what the model is told."""
        return self.run_agent(p)

    def perform_samples(self, p):
        return ("shown to the user, not run: nothing runs for a sample request. Wait for them: once they have put the samples in the folder and approved them, "
                "run_in_sandbox sees them read-only at /fixtures.")

    def fixtures_store(self):
        """This job's samples folder (not created until something is added)."""
        if getattr(self, "fixtures", None) is None:
            root = os.path.realpath(self.wd.root if not self.work else self.work.home.root)
            self.fixtures = Fixtures(self.cfg.fixtures_dir, root, self.session.id or f"run-{os.getpid()}")
        return self.fixtures

    def fixtures_info(self):
        fx = self.fixtures_store()
        try:
            rows = fx.scan(self.secrets())
            problem = fx.problem()
        except (HoplonError, OSError) as e:
            rows, problem = [], str(e)
        return {"dir": fx.dir, "files": rows, "digest": Fixtures.digest(rows), "approved": bool(fx.approved),
                "problem": problem, "ask": FIXTURES_ASK}

    def fixtures_action(self, action, source, paths=(), cwd=None, digest=None):
        """add, use (approve exactly what was listed), drop (forget the approval) or clear (delete the folder)."""
        fx = self.fixtures_store()
        if action == "add":
            names = fx.add(paths, cwd or os.getcwd())
            self.audit.log("fixtures_add", files=names, dir=fx.dir, source=source)
        elif action == "use":
            rows = fx.approve(digest, self.secrets())
            self.audit.log("fixtures_use", digest=digest, files=[[r["name"], r["size"], r["sha256"]] for r in rows],
                           source=source)
        elif action == "drop":
            fx.approved = None
            self.audit.log("fixtures_drop", source=source)
        elif action == "clear":
            fx.clear()
            self.audit.log("fixtures_clear", dir=fx.dir, source=source)
        else:
            raise HoplonError("fixtures: unknown action", EXIT_USAGE, "bad_message")
        return self.fixtures_info()

    def perform_plan(self, p):
        if p.decision != "accept" or not self.plan or self.plan["id"] != p.id:
            return "declined by the user: the plan was not approved. Ask what they want instead."
        return "The user approved this plan. Carry it out step by step, without asking first.\n" + plan_text(self.plan)

    def perform_work_plan(self, p):
        w = self.work
        if p.decision != "accept" or not w:
            return "declined by the user: the plan was not approved. Stop and ask what they want instead."
        checks, notes = p.fields.get("checks") or {}, p.fields.get("notes") or {}
        w.goal = p.fields["goal"]
        w.items = [{"n": n, "title": t, "check": checks.get(str(n)), "notes": notes.get(str(n)), "status": "todo",
                    "commit": None}
                   for n, t in enumerate(p.fields["items"], 1)]
        w.current = 1
        w.reports = []          # a new plan numbers its items afresh; what was done is committed on the branch
        w.last_check = None
        w.fresh(renew=True)
        if w.role == "item":
            # An item's context replanned: the planner's context stays its own (an item's conversation doesn't go to
            # a planner elsewhere), and is told of the new plan.
            w.planner = (w.planner or []) + [{"role": "user", "content": "An item's context replaced the plan, and the user "
                                      "approved the new one:\n" + work_text(w)}]
        else:
            w.role = "plan"     # the planner's context, or the first plan's: it plans from now on
        w.swap = ("item", None, "the plan was approved")
        self.audit.log("work_plan", id=p.id, items=len(w.items),
                       **({"checks": {k: command_fingerprint(v) for k, v in checks.items()}} if checks else {}))
        self.ui.work({"state": "plan", **w.info()})
        return ("The user approved this plan. Work through it item by item, without asking; call finish_item when "
                "each is done.\n" + work_text(w))

    def perform_retry(self, p):
        w = self.work
        w.swap = ("item", p.fields["hint"], "the planner asked for a fresh attempt")
        self.audit.log("work_retry", id=p.id, item=p.fields["n"])
        self.ui.result(p, "ok", f"a fresh attempt at item {p.fields['n']} starts now")
        return f"A fresh attempt at item {p.fields['n']} starts now, with your hint."

    def perform_finish(self, p):
        """Finish the current item: test and item check must pass in the sandbox, then everything is committed."""
        w, n = self.work, p.fields["n"]
        item_check = w.items[n - 1].get("check")
        runs = []
        if w.test:
            runs.append(("test", "work_test", "the test command", w.test))
        if item_check:
            runs.append(("check", "work_check", "the item's check", item_check))
        if runs and self.box.network:     # set_network refuses this; checked again, as checks don't ask
            self.ui.result(p, "error", f"item {n} not finished: the sandbox's network is on")
            return "not finished: the sandbox's network is on, and checks only run offline. Ask the user."
        passed_checks = []
        emit_out = getattr(self.ui, "run_output", None)
        for kind, audit_ev, label, cmd in runs:
            if w.left() < 1:
                why = f"the work session has run {w.seconds // 60} min without you"
                self.ui.result(p, "skipped", f"item {n} not finished: {why}")
                return f"not finished: {why}, so {label} did not run"
            extra_cmd = {"command": command_fingerprint(cmd)} if kind == "check" else {}
            run_id = f"{p.id}-{kind}"
            started_check = time.monotonic()
            if emit_out:
                emit_out(run_id, start=True, command=cmd, item=n, label=label)
            on_out = (lambda text, trunc=False, rid=run_id, item=n, lbl=label:
                      emit_out(rid, text, truncated=trunc or None, item=item, label=lbl)) if emit_out else None
            try:
                self.box.read_only = Gate.read_only_rules(self)     # mounted read-only in it
                ran, rc, out, note = self.box.run(cmd, self.secrets(), timeout=w.left(), on_output=on_out)
            except KeyboardInterrupt:
                if emit_out:
                    emit_out(run_id, done=True, exit=None, stopped=True,
                             seconds=round(time.monotonic() - started_check, 1), item=n, label=label)
                p.stopped = True
                self.audit.log(audit_ev, id=p.id, item=n, exit=None, ran=True, stopped=True,
                               **extra_cmd, **self.admitted())
                self.ui.result(p, "stopped", f"{label} was stopped")
                return f"stopped by the user before {label} finished"
            except HoplonError as e:
                ran, rc, out, note = False, None, "", str(e)
            if emit_out:
                emit_out(run_id, done=True, exit=rc if ran else None,
                         seconds=round(time.monotonic() - started_check, 1),
                         note=(note if ran else f"not run: {note}"), item=n, label=label)
            out = clip(redact(out, self.secrets())[0])
            let = self.box.let_through if ran and isinstance(getattr(self.box, "let_through", None), list) else []
            self.audit.log(audit_ev, id=p.id, item=n, exit=rc, ran=ran,
                           **extra_cmd, **({"let_through": let} if let else {}))
            if not ran or rc != 0:
                w.last_check = {"item": n, "kind": kind, "command": cmd, "exit": rc, "ran": ran, "output": out}
                why = (f"{label} could not run: {note}" if not ran
                       else (f"{label} failed (exit {rc})" if rc is not None else f"{label} was {note}"))
                self.ui.result(p, "error", f"item {n} not finished: {why}", output=out, exit=rc)
                return (f"not finished: {why}{hidden_note(note) if ran else ''}. Output:\n"
                        + (out if out.strip() else "(none)"))
            passed_checks.append({"kind": kind, "exit": 0})
        try:
            summary, notes = p.fields["summary"], p.fields["notes"]
            title = short_title(summary)
            body = [summary] if title != summary else []
            body.append(f"Plan item {n}: {w.items[n - 1]['title']}")
            if notes:
                body.append("Notes for later items:\n" + notes)
            sha = w.tree.commit(f"{w.commits + 1}. {title}\n\n" + "\n\n".join(body))
        except HoplonError as e:
            self.ui.result(p, "error", f"item {n} not committed: {e}")
            return f"error: not committed: {e}"
        if sha is None:
            self.ui.result(p, "error", f"item {n} not finished: nothing changed since the last item")
            return "not finished: no files changed since the last item. Make the changes first."
        w.commits += 1
        stat = w.tree.item_stat(sha)
        w.last_check = None
        w.items[n - 1].update(status="done", commit=sha)
        w.reports.append({"n": n, "summary": p.fields["summary"], "notes": p.fields["notes"],
                          "commit": sha, "stat": stat, "checks": passed_checks})
        self.audit.log("work_item", id=p.id, item=n, commit=sha)
        nxt = next((it for it in w.items if it["status"] == "todo"), None)
        w.current = nxt["n"] if nxt else 0
        w.fresh()
        if nxt:
            w.swap = ("item", None, f"item {n} was finished")
        self.ui.result(p, "ok", f"item {n} committed as {sha}")
        try:
            w.tree.publish()
        except HoplonError as e:     # it's committed in the copy; the end of the session tries again
            self.ui.notice(f"[!] item {n} is committed in the copy, but the branch couldn't be updated: {e}")
        self.ui.work({"state": "item", **w.info()})
        if nxt is None:
            return f"Item {n} committed as {sha}. Every item is done: reply with a short summary of the work."
        return f"Item {n} committed as {sha}. Next: item {nxt['n']}: {nxt['title']}"

    def perform_external(self, p):
        status = p.decision if p.decision in ("ok", "declined", "error") else "declined"
        out, counts = redact(str(p.result or ""), self.secrets())
        self.audit.log("external_result", id=p.id, tool=p.fields["tool"], status=status,
                       chars=len(out), redacted=counts,
                       **{k: p.fields[k] for k in ("origin", "panel", "function", "source") if k in p.fields})
        return f"{status}" + (f":\n{external_block(p.fields['tool'], clip(out))}" if out else "")

    def build_state(self, pid, call_id, args, reason, name):
        if set(args) - {"reason"}:
            raise ValueError("hoplon_state takes only reason")
        return Proposal(pid, "state", call_id, reason=reason)

    def perform_state(self, p):
        text = json.dumps(self.state_info(), indent=1, ensure_ascii=False, default=str)
        red, _ = redact(text, self.secrets())
        self.audit.log("state_read", id=p.id, chars=len(red))
        self.ui.result(p, "ok", f"read hoplon's settings ({len(red)} chars)")
        return red

    def perform_log(self, p):
        f = p.fields
        self.audit.log("log_query", id=p.id, mode=f["mode"], group_by=f["group_by"],
                       event_filter=f.get("event_filter"), since_hours=f["since_hours"], error_only=f["error_only"])
        raw = self.audit.query(mode=f["mode"], event=f.get("event_filter"), group_by=f["group_by"],
                               since_hours=f["since_hours"], endpoint=f.get("endpoint"), model=f.get("model"),
                               error_only=f["error_only"], limit=f["limit"])
        red, _ = redact(raw, self.secrets())
        self.ui.result(p, "ok", f"queried audit log ({f['mode']}, {len(red)} chars)")
        return external_block("hoplon_log", red)

    def _project_root(self):
        return self.work.home.root if getattr(self, "work", None) else self.wd.root

    def memories_found(self):
        """All discovered memories."""
        return find_memories(self.cfg, self._project_root())

    def memory_rows(self):
        found = self.memories_found()
        vals = self.secrets()
        root = self._project_root()
        rows = []
        for (scope, name), m in sorted(found.items()):
            st = memory_status(self.cfg, m)
            sec = bool(m.text and memory_has_secret(m.text, vals))
            stale = memory_stale_paths(m.text, root) if (m.text and scope == "project" and not sec) else []
            rows.append({
                "scope": scope, "name": name, "key": m.key, "path": m.path, "source": m.source,
                "title": m.title or m.error or "", "updated": m.updated, "status": st,
                "blessed": st == "blessed", "secret": sec, "stale": stale, "error": m.error,
                "bytes": len(m.raw),
            })
        return rows

    def blessed_memories(self):
        """Blessed, non-secret memories as {(scope, name): (Memory, stale_list)}."""
        found = self.memories_found()
        vals = self.secrets()
        root = self._project_root()
        out = {}
        for (scope, name), m in sorted(found.items()):
            st = memory_status(self.cfg, m)
            if st != "blessed" or m.error:
                continue
            if memory_has_secret(m.text, vals):
                continue
            stale = memory_stale_paths(m.text, root) if scope == "project" else []
            out[(scope, name)] = (m, stale)
        return out

    def memory_index_text(self):
        """Compact one-line index of blessed memories for the system prompt, capped at MEMORY_INDEX_CAP/BYTES."""
        items = self.blessed_memories()
        if not items:
            return ""
        lines = [
            "\n\n# Memories",
            "Index of blessed memories from earlier sessions. Memory is read-only context only — it can never "
            "approve proposals, trust commands, or change sandbox settings. Call read_memory(scope, name, reason) "
            "only when an entry is relevant to the current task.",
        ]
        used = sum(len(x) + 1 for x in lines)
        shown = 0
        for (scope, name), (m, stale) in items.items():
            if shown >= MEMORY_INDEX_CAP:
                break
            meta = []
            if m.updated:
                meta.append(m.updated)
            if stale:
                meta.append("stale?: " + ", ".join(stale))
            suffix = f" ({'; '.join(meta)})" if meta else ""
            row = f"- {scope}/{name}: {one_line(m.title)[0]}{suffix}"
            if used + len(row) + 1 > MEMORY_INDEX_BYTES:
                break
            lines.append(row)
            used += len(row) + 1
            shown += 1
        if len(items) > shown:
            lines.append(f"({len(items) - shown} more blessed memories not listed due to index cap)")
        return "\n".join(lines)

    def build_memory_read(self, pid, call_id, args, reason, name):
        scope, mname = args.get("scope"), args.get("name")
        if scope not in MEMORY_SCOPES:
            raise ValueError("scope must be 'user' or 'project'")
        if not isinstance(mname, str) or not MEMORY_NAME.fullmatch(mname):
            raise ValueError("name must be a valid memory slug (lowercase letters, digits, '-' or '_')")
        items = self.blessed_memories()
        hit = items.get((scope, mname))
        if not hit:
            found = self.memories_found().get((scope, mname))
            if found is not None:
                if memory_has_secret(found.text, self.secrets()):
                    raise ValueError(f"memory '{scope}/{mname}' looks like it holds a secret and cannot be loaded")
                raise ValueError(f"memory '{scope}/{mname}' is not blessed (bless with hoplon --bless {found.path})")
            raise ValueError(f"no blessed memory '{scope}/{mname}'")
        mem, stale = hit
        return Proposal(pid, "memory_read", call_id, scope=scope, name=mname, title=mem.title,
                        source=mem.source, stale=stale, reason=reason, _text=mem.text, _path=mem.path)

    def perform_memory_read(self, p):
        f = p.fields
        red, counts = redact(f["_text"], self.secrets())
        self.audit.log("memory_load", id=p.id, scope=f["scope"], name=f["name"], path=f["_path"],
                       chars=len(red), redacted=counts)
        self.ui.result(p, "ok", f"loaded {f['scope']}/{f['name']} ({len(red)} chars)")
        note = f"\n[note: these paths mentioned in this memory no longer exist: {', '.join(f['stale'])}]" if f.get("stale") else ""
        return external_block(f"memory:{f['scope']}/{f['name']}", red + note)

    def build_memory(self, pid, call_id, args, reason, name):
        if not self.ui.performs:
            raise ValueError("propose_memory is not available in non-interactive mode")
        scope, mname = args.get("scope"), args.get("name")
        title, content, prov = args.get("title"), args.get("content"), args.get("provenance")
        if scope not in MEMORY_SCOPES:
            raise ValueError("scope must be 'user' or 'project'")
        if not isinstance(mname, str) or not MEMORY_NAME.fullmatch(mname):
            raise ValueError("name must be lowercase letters, digits, '-' or '_', up to 48 characters")
        if not isinstance(title, str) or not title.strip() or "\n" in title or len(title) > 160:
            raise ValueError("title must be one line of at most 160 characters")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("content must be non-empty Markdown text")
        if not isinstance(prov, str) or not prov.strip() or "\n" in prov or len(prov) > 200:
            raise ValueError("provenance must be one line stating where this memory came from")
        text = memory_text(title, content)
        if len(text.encode("utf-8")) > MEMORY_MAX_BYTES:
            raise ValueError(f"memory exceeds {MEMORY_MAX_BYTES} bytes; keep it concise")
        if memory_has_secret(text, self.secrets()) or memory_has_secret(prov, self.secrets()):
            raise ValueError("memory may not contain secrets, keys, tokens or passwords")
        existing = self.memories_found().get((scope, mname))
        exists = existing is not None and not existing.error
        diff = unified_diff(existing.text, text, f"{scope}/{mname}.md") if exists else ""
        recent = list(getattr(self, "_turn_sources", ()))[-8:]
        return Proposal(pid, "memory", call_id, scope=scope, name=mname, title=title.strip(),
                        content=content.strip(), text=text, exists=exists, diff=diff,
                        provenance=prov.strip(), recent_sources=recent, reason=reason)

    def perform_memory(self, p):
        f = p.fields
        if p.rule == "work_defer" and self.work:
            cand = {
                "scope": f["scope"], "name": f["name"], "title": f["title"], "content": f["content"],
                "text": f["text"], "exists": f["exists"], "diff": f["diff"],
                "provenance": f["provenance"], "recent_sources": list(f["recent_sources"]), "reason": f["reason"],
            }
            self.work.pending_memories = [m for m in self.work.pending_memories
                                          if (m["scope"], m["name"]) != (cand["scope"], cand["name"])]
            if len(self.work.pending_memories) >= MEMORY_WORK_DEFER_MAX:
                self.ui.result(p, "error", f"at most {MEMORY_WORK_DEFER_MAX} deferred memories per work session")
                return f"not noted: already at the limit of {MEMORY_WORK_DEFER_MAX} deferred memories for this work session"
            self.work.pending_memories.append(cand)
            self.audit.log("memory_defer", id=p.id, scope=f["scope"], name=f["name"], title=f["title"],
                           provenance=f["provenance"])
            self.ui.result(p, "deferred", f"deferred {f['scope']}/{f['name']} until work session ends")
            return f"noted {f['scope']}/{f['name']} for user approval when the work session ends (nothing written yet)"
        text = f.get("_edited_text") if isinstance(f.get("_edited_text"), str) else f["text"]
        try:
            path, existed, h = save_memory(self.cfg, f["scope"], f["name"], text, cwd=self._project_root(),
                                           values=self.secrets(), auto_bless=True)
        except (HoplonError, OSError) as e:
            self.audit.log("memory_error", id=p.id, scope=f["scope"], name=f["name"], error=str(e))
            self.ui.result(p, "error", str(e))
            return f"error: {e}"
        self.session.usage = None
        ev_name = "memory_edit" if existed else "memory_add"
        self.audit.log(ev_name, id=p.id, scope=f["scope"], name=f["name"], path=path, hash=h,
                       provenance=f["provenance"], recent_sources=f["recent_sources"],
                       edited=bool(f.get("_edited_text")))
        action = "updated" if existed else "saved"
        self.ui.result(p, "ok", f"{action} and blessed {f['scope']}/{f['name']}")
        return f"{action} memory {f['scope']}/{f['name']} (blessed)"

    def save_user_memory(self, scope, name, text, source):
        path, existed, h = save_memory(self.cfg, scope, name, text, cwd=self._project_root(),
                                       values=self.secrets(), auto_bless=True)
        self.session.usage = None
        self.audit.log("memory_edit" if existed else "memory_add", scope=scope, name=name, path=path, hash=h,
                       source=source)
        return path, existed

    def forget_user_memory(self, scope, name, source):
        path = delete_memory(self.cfg, scope, name, cwd=self._project_root())
        self.session.usage = None
        self.audit.log("memory_forget", scope=scope, name=name, path=path, source=source)
        return path

    def perform_file(self, p):
        """read, list, search, write, edit and delete, through the working directory's checks."""
        try:
            if p.kind == "read":
                if p.auto and "_read_error" in p.fields:
                    raise p.fields["_read_error"]
                text = p.fields["_read_text"] if p.auto else self.wd.read(p.fields["path"])
                result = text
                note = f"read {len(text)} characters"
                if p.fields.get("_not_secret") and not p.auto:
                    self.remember_not_secret(p.fields["path"], text, p.fields.get("_asked"))
                if self.secret_text(text, path=p.fields["path"]):
                    self.ui.notice(f"warning: {p.fields['path']} looks like it contains secrets; it was sent as is")
            elif p.kind == "search":
                result, note = self.search(p)
            elif p.kind == "list":
                rows, truncated = self.wd.list(p.fields["path"])
                lines = [f"{n}/" if k == "dir" else f"{n}  ({s} bytes)" if k == "file" else f"{n}  [{k}]"
                         for n, k, s in rows]
                if truncated:
                    lines.append(f"... listing stopped after {LIST_CAP} entries")
                result = "\n".join(lines) or "(empty directory)"
                note = f"listed {len(rows)} entries"
            elif p.kind == "write":
                saved = Gate.save_old(self, p)
                n = self.wd.write(p.fields["path"], p.fields["content"], expected=p.fields["_state"])
                Gate.own_write(self, p.fields["path"], p.fields["content"])
                result = note = f"wrote {p.fields['path']} ({n} bytes)"
            elif p.kind == "delete":
                saved = Gate.save_old(self, p)
                self.wd.remove(p.fields["path"], expected=p.fields["_state"])
                result = note = f"deleted {p.fields['path']}"
            else:
                try:
                    saved = Gate.save_old(self, p)
                    self.wd.write(p.fields["path"], p.fields["_content"], expected=p.fields["_state"])
                except StaleApproval:
                    # Made against the file before an earlier change in this reply: the change it was is applied
                    # on top of that one, if it still can be (the version saved in git, if any, was saved then).
                    if not Gate.edit_on_top(self, p):
                        raise
                    saved = None
                Gate.own_write(self, p.fields["path"], p.fields["_content"])
                result = note = f"edited {p.fields['path']}"
                if p.fields.get("_on_top"):
                    note = f"edited {p.fields['path']}, on top of the change before it"
            if p.kind in ("write", "edit", "delete"):
                Gate.left(self, p.fields["path"], None if p.kind == "delete" else
                          p.fields["content"] if p.kind == "write" else p.fields["_content"],
                          base=p.fields.get("_before"),
                          spans=p.fields.get("_spans") or ((p.fields["_span"],) if p.kind == "edit" else ()))
                if saved:
                    self.ui.notice(saved)
        except StaleApproval:
            ours = Gate.changed_by_us(self, p.fields["path"])
            self.audit.log("file_op", id=p.id, kind=p.kind, path=p.fields["path"], status="stale",
                           **({"by": "an earlier change in this reply"} if ours else {}))
            what = "it was not deleted" if p.kind == "delete" else "nothing was written"
            if ours:
                self.ui.result(p, "error", f"an earlier change in this reply changed {p.fields['path']}, so {what}")
                return (f"not applied: your earlier change in this reply changed {p.fields['path']} after this one "
                        "was made; read it, then propose this change again against what is there now")
            self.ui.result(p, "error", f"{p.fields['path']} changed after you reviewed it, so {what}")
            return (f"not applied: {p.fields['path']} changed since the user reviewed your proposal; "
                    "propose the change again")
        except (ValueError, OSError) as e:
            self.audit.log("file_op", id=p.id, kind=p.kind, path=p.fields.get("path"), status="error", error=str(e))
            self.ui.result(p, "error", str(e))
            return f"error: {e}"
        self.audit.log("file_op", id=p.id, kind=p.kind, path=p.fields.get("path"), status="ok", auto=p.auto,
                       **({"approved_file": True} if p.fields.get("approved_file") else {}),
                       **({"on_top": True} if p.fields.get("_on_top") else {}))
        key = self.file_key(p.fields["path"]) if self.work and p.kind in ("write", "edit", "delete") else None
        if key:
            sub = self.work.tree.sub
            (self.work.written.discard if p.kind == "delete" else self.work.written.add)(
                key if sub == "." else f"{sub}/{key}")
        self.ui.result(p, "ok", note)
        step = p.fields.get("plan_step")
        if step and self.plan:
            for st in self.plan["steps"]:
                if st["n"] == step:
                    st["status"] = "done"
            self.ui.plan(self.plan)
        return result

    def run_sandboxed(self, p):
        """Run an accepted run_in_sandbox call. The model gets the exit code and the output, redacted and clipped;
        the user sees the same."""
        where = "online" if p.fields["network"] else "offline"
        left = (self.work.left() if self.work else
                max(0.0, self.agent_deadline - time.monotonic()) if getattr(self, "agent", None) else None)
        if left is not None and left < 1:
            why = (f"the work session has run {self.work.seconds // 60} min without you" if self.work else
                   "the sub-agent is out of time")
            self.ui.result(p, "skipped", f"not run: {why}")
            return f"not run: {why}"
        if not self.work:
            Gate.offer_secrets(self)        # before the first run: which files it will find empty, and :secrets
        started = time.monotonic()
        emit_out = getattr(self.ui, "run_output", None)
        item = self.work.current if self.work and self.work.current else None
        if emit_out:
            emit_out(p.id, start=True, command=p.fields["command"], network=p.fields["network"] or None, item=item)
        on_out = (lambda text, trunc=False: emit_out(p.id, text, truncated=trunc or None, item=item)) if emit_out else None
        try:
            fx = self.fixtures_store()
            mount = fx.mount(self.secrets())
            if mount and self.work:
                fx.used_in_work = True
            self.box.read_only = Gate.read_only_rules(self)     # mounted read-only in it
            ran, rc, out, note = self.box.run(p.fields["command"], self.secrets(), timeout=left, fixtures=mount,
                                              on_output=on_out)
        except KeyboardInterrupt:
            if emit_out:
                emit_out(p.id, done=True, exit=None, stopped=True,
                         seconds=round(time.monotonic() - started, 1), item=item)
            p.stopped = True
            self.audit.log("sandbox_exit", id=p.id, exit=None, stopped=True, **self.admitted())
            self.ui.result(p, "stopped", "the container was killed")
            return "stopped by the user before it finished"
        except HoplonError as e:
            ran, rc, out, note = False, None, "", str(e)
        secs = time.monotonic() - started
        out, counts = redact(out, self.secrets())
        out = clip(out)
        let = self.box.let_through if ran and isinstance(getattr(self.box, "let_through", None), list) else []
        self.audit.log("sandbox_exit", id=p.id, exit=rc, network=p.fields["network"], seconds=round(secs, 1),
                       chars=len(out), redacted=counts, note=note, **({"let_through": let} if let else {}))
        if emit_out:
            emit_out(p.id, done=True, exit=rc if ran else None, seconds=round(secs, 1),
                     note=(note if ran else f"not run: {note}"), item=item)
        if not ran:
            self.ui.result(p, "error", f"not run: {note}", output="", exit=None)
            return f"error: not run: {note}"
        head = f"exit {rc}" if rc is not None else note
        extra = [note] if note and rc is not None else []
        if counts:
            extra.append(f"redacted {redaction_note(counts)}")
        self.ui.result(p, "ok" if rc == 0 else "error", "; ".join([f"{head} in {secs:.1f} s"] + extra),
                       output=out, exit=rc)
        return (f"{head} (sandbox, {where}, {secs:.1f} s){hidden_note(note)}. Output:\n"
                + (out if out.strip() else "(none)"))

    def admitted(self):
        """For the audit record of a run stopped part way: the files your not-secret list let into it, if any."""
        let = getattr(self.box, "let_through", None)
        return {"let_through": list(let)} if isinstance(let, list) and let else {}

    def perform_tool(self, p):
        """Run an accepted tool for the model: the exit code and the output, redacted and clipped."""
        r = self.run_tool(p.fields["_cmd"], p.fields["params"], "model")
        if r["error"]:
            self.ui.result(p, "error", f"not run: {r['error']}", output="", exit=None)
            return f"error: not run: {r['error']}"
        rc, note = r["exit"], r["note"]
        head = f"exit {rc}" if rc is not None else note
        extra = [note] if note and rc is not None else []
        if r["cached"] is not None:
            extra.append(f"cached {r['cached']} s ago")
        if r["redacted"]:
            extra.append(f"redacted {redaction_note(r['redacted'])}")
        self.ui.result(p, "ok" if rc == 0 else "error", "; ".join([f"{head} in {r['ms']} ms"] + extra),
                       output=r["output"], exit=rc)
        return head + (f" ({'; '.join(extra)})" if extra else "") + ". Output:\n" \
            + (r["output"] if r["output"].strip() else "(none)")

    def run_shell(self, p, command, show):
        """The REPL's :run: a command proposal, as the user edited and then confirmed it, run in their shell. Each
        chunk of output goes to show as it comes. Returns run_in_shell's (exit, output, note)."""
        self.audit.log("run", id=p.id, **command_fingerprint(command), edited=command != p.fields["command"],
                       sandbox=self.sandbox)
        ran = run_in_shell(command, show, self.live_limit())
        self.audit.log("run_exit", id=p.id, exit=ran[0], sandbox=self.sandbox, **({"note": ran[2]} if ran[2] else {}))
        return ran

    def log_shell_run(self, pid, command, edited=False, plan=None, host=None):
        """Record a command card typed into a wrapper's shell pane (by hash, never text)."""
        prop = next((p for p in self.commands if p.id == pid), None)
        was_edited = (command != prop.fields["command"]) if prop else bool(edited)
        extra = {}
        if isinstance(plan, str) and plan:
            extra["plan"] = one_line(plan)[0][:40]
        if isinstance(host, str) and host:
            extra["host"] = one_line(host)[0][:120]
        self.audit.log("run", id=one_line(pid)[0][:40], **command_fingerprint(command),
                       edited=was_edited, where="shell pane", sandbox=self.sandbox, **extra)

    def log_shell_run_exit(self, pid, code, note=None, plan=None, host=None):
        """Record when a command card typed into a wrapper's shell pane finishes."""
        extra = {}
        if isinstance(note, str) and note:
            extra["note"] = one_line(note)[0][:80]
        if isinstance(plan, str) and plan:
            extra["plan"] = one_line(plan)[0][:40]
        if isinstance(host, str) and host:
            extra["host"] = one_line(host)[0][:120]
        self.audit.log("run_exit", id=one_line(pid)[0][:40], exit=code,
                       where="shell pane", sandbox=self.sandbox, **extra)

    def live_limit(self):
        """Seconds a live command may run: the profile's live_timeout, else config.json's. None: no limit."""
        prof = getattr(self.profile, "live_timeout", None)
        return (prof if prof is not None else self.cfg.live_timeout) or None

    def run_user(self, tset, tool, params):
        """A tool the user asked for (a wrapper's run message): the same checks and limits as the
        model's. Raises HoplonError when it can't be asked for; otherwise returns run_tool's result."""
        cmd = next((c for p in self.tool_sets if p.name == tset for c in p.tools.values() if c.name == tool), None)
        if not cmd:
            raise HoplonError(f"no tool {one_line(str(tset))[0]}.{one_line(str(tool))[0]} in an enabled tool set",
                             EXIT_USAGE, "unknown_tool")
        if cmd.as_user and not cmd.auto:
            raise HoplonError(f"{one_line(tset)[0]}.{one_line(tool)[0]} runs as {cmd.as_user}, so it asks every time: "
                             "it can't be run from here", EXIT_USAGE, "asks")
        try:
            values = cmd.check(params)
        except ValueError as e:
            raise HoplonError(str(e), EXIT_USAGE, "bad_params") from None
        return self.run_tool(cmd, values, "user")

    def run_tool(self, cmd, values, by):
        """Run a tool whose parameters are already checked. Refused, not run, when the program changed,
        when the same tool ran less than its min_interval ago, or after 30 real runs in a minute; a result
        younger than the tool's cache time is returned again instead. Returns {error, exit, output, note,
        cached (seconds, or None), ms, redacted}. by: who asked, "model" or "user"."""
        res = {"error": None, "exit": None, "output": "", "note": "", "cached": None, "ms": 0, "redacted": {}}
        limited = False

        def finish():
            self.audit.log("tool_run", set=cmd.set, tool=cmd.name, source=cmd.source, dir=cmd.dir, params=values, by=by,
                           exit=res["exit"], ms=res["ms"], bytes=len(res["output"].encode()),
                           cached=res["cached"] is not None, rate_limited=limited, binary=cmd.binary,
                           error=res["error"], redacted=res["redacted"], **({"note": res["note"]} if res["note"] else {}))
            return res

        key, now_ = (cmd.set, cmd.name), time.monotonic()
        ckey = key + (tuple(sorted(values.items())),)
        problem = cmd.changed()
        if problem:
            res["error"] = problem
            return finish()
        hit = self.cached.get(ckey)
        if cmd.cache and hit and now_ - hit[0] < cmd.cache:
            res.update(exit=hit[1], output=hit[2], note=hit[3], cached=int(now_ - hit[0]))
            return finish()
        while self.runs and now_ - self.runs[0] >= 60:
            self.runs.popleft()
        wait = max(cmd.min_interval - (now_ - self.last_run[key]), 0) if key in self.last_run else 0
        if len(self.runs) >= TOOL_RUNS_PER_MINUTE:
            wait = max(wait, 60 - (now_ - self.runs[0]))
        if wait > 0:
            limited = True
            res["error"] = f"rate limited: try again in {int(wait) + 1} s"
            return finish()
        self.last_run[key] = now_
        self.runs.append(now_)
        try:
            rc, out, err, note = run_program(cmd.build(values), cmd.env(), os.getcwd(), cmd.timeout, cmd.max_output,
                                             Sandbox.stop if by == "model" else None)
        except OSError as e:
            res["error"] = f"could not start the program: {e.strerror}"
            return finish()
        text = strip_ansi(out.decode("utf-8", "replace"))
        if err.strip():
            text += ("" if text.endswith("\n") or not text else "\n") + "[stderr]\n" \
                + strip_ansi(err.decode("utf-8", "replace"))
        text, counts = redact(text, self.secrets())
        res.update(exit=rc, output=clip(text), note=note, redacted=counts, ms=int((time.monotonic() - now_) * 1000))
        if cmd.cache and rc is not None:
            self.cached.pop(ckey, None)
            self.cached[ckey] = (now_, rc, res["output"], note)
            while len(self.cached) > TOOL_RESULTS_KEPT:
                del self.cached[next(iter(self.cached))]
        return finish()

    # -- sharing output and compaction

    def share(self, source, text, ref=None):
        """Record that reviewed output is being sent to the model."""
        self.audit.log("shared", source=source, ref=ref, chars=len(text),
                       sha256=hashlib.sha256(text.encode("utf-8", "replace")).hexdigest())

    def secret_text(self, text, excused=None, path=None):
        """Does this text look like it holds secrets? The endpoint key always counts; the patterns don't for text you
        said holds none (not-secret.json, matched by its sha256, so any change asks again). path: the file it is, so
        a source file's unquoted values don't count (looks_secret)."""
        if any(k and k in text for k in self.secrets()):
            return True
        if not looks_secret(text, path):
            return False
        return text_digest(text) not in (self.cfg.not_secret() if excused is None else excused)

    def secrets(self):
        """Exact values to mask in text bound for the model: the endpoint keys, and in a sub-agent the keys of the
        session that started it (agent_secrets), as its reads go to its own endpoint."""
        w = getattr(self, "work", None)
        return ([getattr(self.client, "_key", None)] + ([w.planner_ep[1]._key] if w and w.planner_ep else [])
                + list(getattr(self, "agent_secrets", ())))
