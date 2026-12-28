# hoplon_core/config.py: configuration: profiles, endpoints, skills, blessing and the notify hook.
#
# Config and Profile, finding and loading named items, blessing (a hash of exactly what was approved), and Notifier,
# which runs the user's own notify hook.
#
# Uses: base, files, client, tools, sandbox

# --------------------------------------------------------------------------
# Config, blessing, skills, endpoints and profiles

# Every setting hoplon reads from config.json, with its default. Keys starting with "_" are comments.
STARTER_CONFIG = {
    "_help": "default_profile: profile (persona) used when -p is not given. "
             "default_endpoint: endpoint used when neither -e nor the profile names one. "
             "default_skills: skills used when the profile doesn't list its own (-k adds more). "
             "default_tools: tool sets used when the profile doesn't list its own "
             "(--tools adds more). "
             "endpoint_dirs, profile_dirs, skill_dirs, tool_dirs: extra directories to search, after the ones here. "
             "fixtures_dir: where /fixtures keeps real samples for the model's test runs (default: "
             "~/.local/state/hoplon/fixtures); outside any project. "
             "max_steps: model steps in a row that run without you deciding anything before the turn pauses "
             "(default 50; a step where you approve or decline something starts the count again). "
             "alerts: false keeps the notify hook quiet (:alerts on|off switches it for a session). "
             "live_timeout: seconds a command may run live, outside the sandbox, before it is stopped (default 300; "
             "0: no limit; a profile's live_timeout overrides it). "
             "auto_compact: percentage of the context limit (20-95) that compacts automatically (default 80; "
             "0 or null: off; a profile's auto_compact overrides it). "
             "min_interval: default minimum seconds between consecutive requests to remote (non-loopback) endpoints "
             "(default 1.0; 0: off; an endpoint's own min_interval overrides it). "
             "Endpoints, profiles, skills and tool sets must be blessed: hoplon --bless PATH",
    "default_profile": None,
    "default_endpoint": None,
    "default_skills": [],
    "default_tools": [],
    "endpoint_dirs": [],
    "profile_dirs": [],
    "skill_dirs": [],
    "tool_dirs": [],
    "fixtures_dir": None,
    "max_steps": STEP_LIMIT,
    "alerts": True,
    "live_timeout": LIVE_TIMEOUT,
    "auto_compact": DEFAULT_AUTO_COMPACT,
    "min_interval": DEFAULT_MIN_INTERVAL,
}
RENAMED_SETTINGS = {"default_commands": "default_tools", "command_dirs": "tool_dirs"}   # only said, never read


def parse_auto_compact(value, where, code=EXIT_PROFILE):
    """Automatic compaction threshold as a percentage (20-95), or None for off (0, false or null)."""
    if value is None or value is False or (type(value) is int and value == 0):
        return None
    if type(value) is int and AUTO_COMPACT_RANGE[0] <= value <= AUTO_COMPACT_RANGE[1]:
        return value
    raise HoplonError(f"{where}: 'auto_compact' must be a percentage from {AUTO_COMPACT_RANGE[0]} to "
                      f"{AUTO_COMPACT_RANGE[1]}, or 0/null to turn it off", code)


class Config:
    def __init__(self, home=None):
        self.home = state_directory(home or config_home())
        data = read_state_json(os.path.join(self.home, "config.json"), {}) or {}
        if not isinstance(data, dict):
            raise HoplonError("config.json must be a JSON object")
        unknown = sorted(k for k in data if k not in STARTER_CONFIG and not k.startswith("_"))
        if unknown:
            eprint(f"hoplon: warning: config.json: unknown setting(s) ignored: {', '.join(unknown)} "
                   f"(known: {', '.join(k for k in STARTER_CONFIG if not k.startswith('_'))})")
        for old, new in RENAMED_SETTINGS.items():
            if old in data:
                eprint(f"hoplon: warning: config.json: {old} is now {new}; rename it")
        for k in ("default_profile", "default_endpoint"):
            v = data.get(k)
            if v is not None and not (isinstance(v, str) and NAME_RE.fullmatch(v)):
                raise HoplonError(f"config.json: {k} must be a name or null")
        for k in ("default_skills", "default_tools", "endpoint_dirs", "profile_dirs", "skill_dirs", "tool_dirs"):
            v = data.get(k, [])
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise HoplonError(f"config.json: {k} must be a list of strings")
        fx = data.get("fixtures_dir")
        if fx is not None and not (isinstance(fx, str) and fx.strip()):
            raise HoplonError("config.json: fixtures_dir must be a directory or null")
        self.fixtures_dir = os.path.abspath(os.path.expanduser(fx)) if fx else fixtures_home()
        if not isinstance(data.get("alerts", True), bool):
            raise HoplonError("config.json: alerts must be true or false")
        self.alerts = data.get("alerts", True)
        steps = data.get("max_steps", STEP_LIMIT)
        if type(steps) is not int or not 1 <= steps <= 1000:
            raise HoplonError("config.json: max_steps must be a whole number from 1 to 1000")
        self.max_steps = steps
        self.live_timeout = live_timeout(data.get("live_timeout", LIVE_TIMEOUT), "config.json", EXIT_ERROR)
        self.auto_compact = parse_auto_compact(data.get("auto_compact", DEFAULT_AUTO_COMPACT),
                                               "config.json", EXIT_ERROR)
        self.min_interval = parse_min_interval(data.get("min_interval", DEFAULT_MIN_INTERVAL),
                                               "config.json", EXIT_ERROR)
        self.default_profile = data.get("default_profile")
        self.default_endpoint = data.get("default_endpoint")
        self.default_skills = list(data.get("default_skills", []))
        self.default_tools = list(data.get("default_tools", []))

        def dirs(name):
            return [os.path.join(self.home, name)] + [os.path.expanduser(p) for p in data.get(name[:-1] + "_dirs", [])]
        self.endpoint_dirs, self.profile_dirs, self.skill_dirs = dirs("endpoints"), dirs("profiles"), dirs("skills")
        self.tool_dirs = dirs("tools")
        if os.path.isdir(os.path.join(self.home, "commands")):
            eprint(f"hoplon: warning: {os.path.join(self.home, 'commands')} is not read: tool sets live in "
                   f"{self.tool_dirs[0]} now; rename it")
        self.blessed_path = os.path.join(self.home, "blessed.json")
        self.not_secret_path = os.path.join(self.home, "not-secret.json")
        self.memory_dir = os.path.join(self.home, "memory")
        self.sessions = os.path.join(self.home, "sessions")
        state_directory(self.sessions)
        if os.path.islink(self.sessions):
            raise HoplonError(f"unsafe hoplon state directory {self.sessions}: symlinks are refused")
        self.audit = Audit(os.path.join(self.home, "audit.log"))

    def ensure(self):
        """First run: create the config tree (0700) and a starter config.json. Existing
        directories and files are left as they are; a failure is a warning, not an error."""
        fresh = not os.path.exists(self.home)
        try:
            ensure_dir(self.home)                             # ~/.config too, whatever the umask
            state_directory(self.home)
            for d in (self.endpoint_dirs[0], self.profile_dirs[0], self.skill_dirs[0], self.tool_dirs[0],
                      self.memory_dir, self.sessions):
                if not os.path.isdir(d):
                    os.mkdir(d, 0o700)
            conf = os.path.join(self.home, "config.json")
            if not os.path.exists(conf):
                write_private(conf, json.dumps(STARTER_CONFIG, indent=2) + "\n")
        except OSError as e:
            eprint(f"hoplon: warning: cannot create {self.home}: {e}")
            return
        if fresh:
            eprint(f"hoplon: created {self.home} (config.json, endpoints/, profiles/, skills/, tools/, memory/, sessions/)")

    def blessed(self):
        b = read_state_json(self.blessed_path, {}) or {}
        return b if isinstance(b, dict) else {}

    def set_blessed(self, path, entry):
        b = self.blessed()
        b[path] = entry
        write_private(self.blessed_path, json.dumps(b, indent=2, sort_keys=True) + "\n")

    def remove_blessed(self, path):
        b = self.blessed()
        if path in b:
            del b[path]
            write_private(self.blessed_path, json.dumps(b, indent=2, sort_keys=True) + "\n")

    def not_secret(self):
        """Contents you said hold no secrets though they look as if they do: sha256 of the text -> where you saw it.
        Only that exact text is excused; the endpoint key always counts."""
        n = read_state_json(self.not_secret_path, {}) or {}
        return n if isinstance(n, dict) else {}

    def set_not_secret(self, digest, path):
        n = self.not_secret()
        n[digest] = {"path": path, "when": now()}
        write_private(self.not_secret_path, json.dumps(n, indent=2, sort_keys=True) + "\n")


class Skill:
    """A skill, read once. Its hash and every byte used later come from this one snapshot;
    nothing reopens the files, so editing them afterwards changes nothing until the next load."""

    def __init__(self, name, path):
        self.name, self.path = name, path
        try:
            self.files = snapshot_skill(path)
            self.hash = hash_snapshot(self.files)
        except (HoplonError, OSError):
            self.files, self.hash = {}, None

    def text(self):
        return self.files.get("SKILL.md", b"").decode("utf-8", "replace")

    def description(self):
        for line in self.text().splitlines():
            if line.strip():
                return line.strip().lstrip("#").strip()
        return ""


def find_skills(cfg):
    """Every skill, by name. The first directory that has a name wins: ~/.config/hoplon/skills, then config.json's
    skill_dirs, then hoplon's own skills/, then .hoplon/skills in the project. A skill of the same name found later
    is not used; the one in use lists where it is (hidden)."""
    seen = {}
    for d in search_dirs(cfg.skill_dirs, "skills"):
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for n in names:
            p = os.path.join(d, n)
            if not os.path.isfile(os.path.join(p, "SKILL.md")):
                continue
            if n not in seen:
                s = Skill(n, os.path.abspath(p))
                s.source = source_path(p)
                s.hidden = []
                seen[n] = s
            elif os.path.realpath(p) != os.path.realpath(seen[n].path) and source_path(p) not in seen[n].hidden:
                seen[n].hidden.append(source_path(p))
    return seen


def skill_status(cfg, skill):
    return bless_status(cfg, "skill", skill.path, skill.hash)


def shown_name(name):
    """A skill's name as listings show it: as it is when it is a usable name, else escaped and cut short."""
    if SKILL_NAME.fullmatch(name):
        return name
    text = one_line(name)[0]
    return text[:48] + ("…" if len(text) > 48 else "")


def shown_description(skill):
    """A skill's description as listings show it: one line, escaped, at most SKILL_DESC_MAX characters."""
    text = one_line(skill.description())[0]
    return text[:SKILL_DESC_MAX] + ("…" if len(text) > SKILL_DESC_MAX else "")


def skill_rows(cfg, active=None):
    """Every skill found, for listings. active: names in use, marked when given. A skill whose name isn't usable
    is listed as "bad name", escaped; it can't be blessed or switched on. Every name and description here is escaped
    and capped, so a listing can't be faked or broken by what a skill's files say."""
    rows = []
    for n, s in sorted(find_skills(cfg).items()):
        bad = not SKILL_NAME.fullmatch(n)
        row = {"name": shown_name(n), "path": s.path,
               "source": getattr(s, "source", source_path(s.path)),
               "hidden": list(getattr(s, "hidden", ())),
               "description": shown_description(s),
               "status": "bad name" if bad else skill_status(cfg, s)}
        if active is not None:
            row["active"] = n in active
        rows.append(row)
    return rows


def skill_lines(rows, mark=False):
    """A skill listing for people: one line per skill, then its full path, which is what --bless takes.
    An unblessed or changed skill gets the whole command. mark: start each line with * if it is in use."""
    out = []
    for r in rows:
        lead = ("* " if r.get("active") else "  ") if mark else ""
        out.append(f"{lead}{one_line(r['name'])[0]:20} {r['status']:10} {one_line(r['description'])[0]}")
        path = one_line(shlex.quote(r["path"]))[0]
        hidden = [one_line(h)[0] for h in r.get("hidden") or ()]
        hid_note = f"; {', '.join(hidden)} hidden" if hidden else ""
        if r["status"] == "bad name":
            out.append(f"{' ' * len(lead)}    {path}: rename the directory to use it ({SKILL_NAME_RULE})")
            continue
        out.append(f"{' ' * len(lead)}    " + (f"{path}{hid_note}" if r["status"] == "blessed" else
                                               f"to bless: hoplon --bless {path}{hid_note}"))
    return out


def load_skills(cfg, names, notice):
    """Return the usable skills among names; skip and report the rest."""
    found, out = find_skills(cfg), []
    for n in names:
        s = found.get(n) if SKILL_NAME.fullmatch(n) else None
        if not s:
            notice(f"skill '{shown_name(n)}' not found; skipped")
            continue
        st = skill_status(cfg, s)
        if st != "blessed":
            notice(f"skill '{n}' is {st}; skipped (read it, then: hoplon --bless {s.path})")
            continue
        out.append(s)
    return out


class Profile:
    """A persona: which endpoint, what to tell the model, which skills, sampling params, coding mode, and the
    sandbox the model may run commands in."""

    def __init__(self, data, path):
        self.path, self.data = path, data
        if not isinstance(data, dict):
            raise HoplonError(f"{path}: a profile must be a JSON object", EXIT_PROFILE)
        unknown = set(data) - PROFILE_KEYS
        if unknown:
            hint = (" (this looks like an endpoint; endpoints go under endpoints/)" if "base_url" in data else
                    " ('commands' is now 'tools')" if "commands" in unknown else "")
            raise HoplonError(f"{path}: unknown profile fields: {', '.join(sorted(unknown))}{hint}", EXIT_PROFILE)
        if not isinstance(data.get("name"), str) or not NAME_RE.fullmatch(data["name"]):
            raise HoplonError(f"{path}: 'name' is required (letters, digits, '.', '_', '-')", EXIT_PROFILE)
        self.name = data["name"]
        self.description = data.get("description", "")
        self.endpoint = data.get("endpoint")
        self.model = data.get("model")            # an alias of the endpoint, or the server's model name
        if self.model is not None and not (isinstance(self.model, str) and MODEL_ID.fullmatch(self.model)):
            raise HoplonError(f"{path}: 'model' must be a model name or one of the endpoint's aliases", EXIT_PROFILE)
        self.persona = data.get("persona", "")
        self.skills = data.get("skills")          # None: the profile leaves skills to default_skills
        self.tool_sets = data.get("tools")          # likewise for default_tools
        self.params = data.get("params", {})
        self.coding = data.get("coding", False)
        if self.endpoint is not None and not (isinstance(self.endpoint, str) and NAME_RE.fullmatch(self.endpoint)):
            raise HoplonError(f"{path}: 'endpoint' must be an endpoint name", EXIT_PROFILE)
        if not isinstance(self.description, str) or not isinstance(self.persona, str):
            raise HoplonError(f"{path}: 'description' and 'persona' must be text", EXIT_PROFILE)
        if self.skills is not None and not (isinstance(self.skills, list) and all(isinstance(x, str) for x in self.skills)):
            raise HoplonError(f"{path}: 'skills' must be a list of skill names", EXIT_PROFILE)
        if self.tool_sets is not None and not (isinstance(self.tool_sets, list)
                                             and all(isinstance(x, str) for x in self.tool_sets)):
            raise HoplonError(f"{path}: 'tools' must be a list of tool set names", EXIT_PROFILE)
        if not isinstance(self.params, dict):
            raise HoplonError(f"{path}: 'params' must be an object", EXIT_PROFILE)
        for k in ("model", "messages", "tools"):
            if k in self.params:
                raise HoplonError(f"{path}: params may not set '{k}'", EXIT_PROFILE)
        if type(self.params.get("stream", True)) is not bool:
            raise HoplonError(f"{path}: params' 'stream' must be true or false", EXIT_PROFILE)
        if not isinstance(self.coding, bool):
            raise HoplonError(f"{path}: 'coding' must be true or false", EXIT_PROFILE)
        self.edits = data.get("edits", "ask")
        if self.edits not in EDITS_MODES:
            raise HoplonError(f"{path}: 'edits' must be \"ask\" or \"approved-files\"", EXIT_PROFILE)
        self.read_only = data.get("read_only", [])
        if not isinstance(self.read_only, list) or not all(
                isinstance(x, str) and x.strip() and "\n" not in x and "\x00" not in x for x in self.read_only):
            raise HoplonError(f"{path}: 'read_only' must be a list of patterns, like .gitignore lines", EXIT_PROFILE)
        self.sandbox = parse_sandbox(data["sandbox"], path) if "sandbox" in data else None
        self.live_timeout = live_timeout(data["live_timeout"], path) if "live_timeout" in data else None
        self.auto_compact_set = "auto_compact" in data
        self.auto_compact = parse_auto_compact(data["auto_compact"], path) if self.auto_compact_set else None
        self.work = parse_work(data["work"], path) if "work" in data else None
        self.agents = parse_agents(data["agents"], path) if "agents" in data else AGENTS_DEFAULT
        if self.work and not self.sandbox:
            raise HoplonError(f"{path}: 'work' needs a 'sandbox': a work session tests in it", EXIT_PROFILE)
        self.layout = data.get("layout", {})       # for hoplon-tui: which of its panes start shown, and which panels
        if not isinstance(self.layout, dict) or not (set(self.layout) <= set(LAYOUT_PANES) | {"panels"}):
            raise HoplonError(f"{path}: 'layout' keys must be in {', '.join(LAYOUT_PANES)}, or 'panels'",
                              EXIT_PROFILE)
        for pane in LAYOUT_PANES:
            if pane in self.layout and self.layout[pane] not in ("shown", "hidden"):
                raise HoplonError(f"{path}: 'layout.{pane}' must be \"shown\" or \"hidden\"", EXIT_PROFILE)
        if "panels" in self.layout:
            panels = self.layout["panels"]
            if (not isinstance(panels, list) or len(panels) > LAYOUT_PANELS_MAX
                    or not all(isinstance(x, str) and PANEL_NAME.fullmatch(x) and x != "install" for x in panels)
                    or len(set(panels)) != len(panels)):
                raise HoplonError(
                    f"{path}: 'layout.panels' must be a list of up to {LAYOUT_PANELS_MAX} unique lowercase panel "
                    f"names (not 'install')", EXIT_PROFILE)

    @classmethod
    def load(cls, path):
        return cls.parse(read_bytes_or_missing(path, "profile"), path)

    @classmethod
    def parse(cls, raw, path):
        p = cls(parse_json_bytes(raw, path), os.path.abspath(path))
        p.hash = hash_bytes(raw)             # of the bytes it was made from: saving refuses a file changed since
        return p

    def summary(self):
        """The review screen. One-line fields are escaped; the persona carries its own warning.
        Returns (text, flagged), where flagged covers the one-line fields."""
        flags = []

        def one(v):
            d, f = one_line(str(v))
            flags.append(f)
            return d

        lines = [f"  profile:  {one(self.name)}"]
        if self.description:
            lines.append(f"  about:    {one(self.description)}")
        lines.append(f"  endpoint: {one(self.endpoint) if self.endpoint else '(none; -e or default_endpoint decides)'}")
        if self.model:
            lines.append(f"  model:    {one(self.model)} (a model or alias of the endpoint, instead of its own model)")
        if self.skills is None:
            lines.append("  skills:   (not set; default_skills apply)")
        else:
            lines.append(f"  skills:   {', '.join(one(k) for k in self.skills) or 'none'}")
        if self.tool_sets:
            lines.append(f"  tools:    {', '.join(one(k) for k in self.tool_sets)} (tool sets; each must be "
                         "blessed on its own)")
        if self.layout.get("panels"):
            lines.append(f"  panels:   {', '.join(one(k) for k in self.layout['panels'])} "
                         "(open locked at start in hoplon-tui; each panel must be blessed on its own)")
        if self.params:
            lines.append(f"  params:   {json.dumps(self.params, sort_keys=True)}")
        if self.coding:
            lines.append("  [!] grants coding mode: the model reads and lists files in your working directory "
                         "without asking (writes still ask)")
        if self.edits == "approved-files":
            lines.append("  [!] edits: approved-files: after you approve an edit or write to a file, further edits to "
                         "it apply without asking, for the rest of the session")
        if self.sandbox:
            b = self.sandbox
            eng = b["engine"] if b["engine"] != "auto" else "podman/apptainer"
            lines.append(f"  sandbox:  {eng}, {'image ' + one(b['image']) if b['image'] else HOST_OS}, {b['timeout']} s limit: in coding mode the model "
                         "runs commands on a throwaway copy of the project, without asking")
            if b["network"]:
                lines.append("  [!] the sandbox starts with the network ON: code the model writes could send your "
                             "project anywhere, so each run asks first")
            if b.get("modules"):
                lines.append("  [!] sandbox mounts your loaded module trees read-only and passes their search paths")
            if b.get("same_path"):
                lines.append("  sandbox:  mounts the project at its own host path instead of /work")
        if self.live_timeout is not None:
            lines.append(f"  live:     {f'{self.live_timeout} s' if self.live_timeout else 'NO'} time limit for commands "
                         "that run outside the sandbox (live_timeout)")
        if self.work:
            w = self.work
            test = f"test command {one(w['test'])}" if w["test"] else "no test command"
            lines.append(f"  work:     {w['steps_per_item']} steps per plan item, {w['time_limit'] // 60} min unattended, "
                         f"{test}")
            pl = w["planner"]
            if pl and pl["endpoint"]:
                lines.append(f"            plans with endpoint {one(pl['endpoint'])}"
                             + (f", model {one(pl['model'])}" if pl["model"] else "") + ", which also sees the project")
            elif pl:
                lines.append(f"            plans with model {one(pl['model'])}, on the same endpoint")
        if self.work and (self.work["writable"] is not None or self.work["leave_out"] or self.work["data"]):
            w = self.work
            if w["writable"] == []:
                lines.append("  work:     nothing writable by default in a temporary tree (hoplon's own default is the whole "
                             "folder); you review the list before it starts")
            elif w["writable"]:
                lines.append(f"  work:     fills the start list of a work session with writable {', '.join(one(x) for x in w['writable'])} "
                             "(a path the project lacks, or that looks secret, is skipped; you review the list before it starts)")
            if w["leave_out"]:
                lines.append(f"  work:     fills it with left out {', '.join(one(x) for x in w['leave_out'])}")
            if w["data"]:
                lines.append(f"  work:     data {', '.join(one(x) for x in w['data'])}: does nothing in this release (kept for a later one)")
        if self.agents["ask"]:
            lines.append("  agents:   every sub-agent the model starts asks you first")
        if self.agents["endpoints"]:
            lines.append(f"  [!] agents: a sub-agent may use endpoint {', '.join(one(k) for k in self.agents['endpoints'])} "
                         "without asking: what it reads of the project goes there")
        if self.agents["listed_models"]:
            lines.append("  [!] agents: a sub-agent may use any model the server lists without asking, not only the "
                         "endpoint's model and aliases")
        lim = agent_limits(self.agents)
        if not lim["write"]:
            lines.append("  agents:   delegate_write is off: no writing sub-agent is offered or started")
        else:
            if self.agents["write_minutes"] is not None:
                lines.append(f"  agents:   a writing sub-agent stops after {lim['write_seconds'] // 60} min "
                             f"(at most {WRITER_SECONDS // 60})")
            if self.agents["write_tokens"] is not None:
                lines.append(f"  agents:   a writing sub-agent stops at {lim['write_tokens']:,} tokens "
                             f"(at most {WRITER_TOKENS:,})")
        if self.agents["per_turn"] is not None:
            lines.append(f"  agents:   a turn starts at most {lim['per_turn']} read-only sub-agents "
                         f"(at most {AGENTS_PER_TURN})")
        if lim["per_session"] is not None:
            lines.append(f"  agents:   a session starts at most {lim['per_session']} sub-agents of either kind")
        if self.persona:
            lines.append("  persona (sent to the model with every request):")
            lines += ["    | " + ln for ln in show_exact(self.persona).splitlines()]
        else:
            lines.append("  persona:  (none)")
        return "\n".join(lines), any(flags)


def parse_agents(data, path):
    """A profile's "agents" object: ask (every sub-agent asks you first, even on the session's own server),
    endpoints (other blessed endpoints a sub-agent may use without asking) and listed_models (on the session's
    server, any model it lists may be used without asking, not only the endpoint's model and aliases); and the
    limits, which can only be set lower than today's: write (false turns delegate_write off), write_minutes and
    write_tokens (a writing sub-agent's time and tokens), per_turn (read-only sub-agents a turn) and per_session
    (sub-agents of either kind in a session). A key left out keeps today's limit."""
    if not isinstance(data, dict) or set(data) - set(AGENTS_DEFAULT):
        raise HoplonError(f"{path}: 'agents' must be an object with {', '.join(repr(k) for k in AGENTS_DEFAULT)} or "
                          "some of them", EXIT_PROFILE)
    ask, endpoints, listed = data.get("ask", False), data.get("endpoints", []), data.get("listed_models", False)
    if not isinstance(ask, bool) or not isinstance(listed, bool):
        raise HoplonError(f"{path}: agents 'ask' and 'listed_models' must be true or false", EXIT_PROFILE)
    if not isinstance(endpoints, list) or not all(isinstance(e, str) and NAME_RE.fullmatch(e) for e in endpoints):
        raise HoplonError(f"{path}: agents 'endpoints' must be a list of endpoint names", EXIT_PROFILE)
    write = data.get("write", True)
    if not isinstance(write, bool):
        raise HoplonError(f"{path}: agents 'write' must be true or false", EXIT_PROFILE)
    ranges = {"write_minutes": (1, WRITER_SECONDS // 60, "minutes"),
              "write_tokens": (WRITER_TOKENS_MIN, WRITER_TOKENS, "tokens"),
              "per_turn": (0, AGENTS_PER_TURN, "sub-agents"),
              "per_session": (1, AGENTS_PER_SESSION_MAX, "sub-agents")}
    nums = {}
    for key, (low, high, unit) in ranges.items():
        v = data.get(key)
        if key in data and (isinstance(v, bool) or not isinstance(v, int) or not low <= v <= high):
            raise HoplonError(f"{path}: agents '{key}' must be a whole number of {unit} from {low:,} to {high:,} "
                              "(a profile can only lower these limits)", EXIT_PROFILE)
        nums[key] = v
    return {"ask": ask, "endpoints": list(dict.fromkeys(endpoints)), "listed_models": listed, "write": write, **nums}


KINDS = {"endpoint": Endpoint, "profile": Profile}


def kind_dirs(cfg, kind):
    return cfg.endpoint_dirs if kind == "endpoint" else cfg.profile_dirs


def _locate(cfg, kind, name):
    for d in kind_dirs(cfg, kind):
        p = os.path.join(d, name + ".json")
        if os.path.exists(p):
            return os.path.abspath(p)
    for path, entry in sorted(cfg.blessed().items()):
        if entry.get("kind") == kind and entry.get("name") == name and os.path.exists(path):
            return path
    bundled = bundled_dir(kind + "s")
    if bundled:
        p = os.path.join(bundled, name + ".json")
        if os.path.exists(p):
            return os.path.abspath(p)
    return None


def find_named(cfg, kind, name):
    """Find an endpoint or profile by name: in its directories first, then wherever one was blessed."""
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise HoplonError(f"bad {kind} name '{name}'", EXIT_PROFILE)
    path = _locate(cfg, kind, name)
    if path:
        return path
    other = "profile" if kind == "endpoint" else "endpoint"
    hint = ""
    if _locate(cfg, other, name):
        flag = "-p" if other == "profile" else "-e"
        hint = f"\n  There is {'an' if other == 'endpoint' else 'a'} {other} by that name: use {flag} {name} " \
               f"(or default_{other} in config.json)."
    raise HoplonError(f"no {kind} named '{name}'. Nothing was sent.{hint}", EXIT_PROFILE)


def load_named(cfg, kind, path):
    """Read an endpoint or profile file once; return the parsed object and its status.
    The hash and the parse both come from the same bytes."""
    raw = read_bytes_or_missing(path, kind)
    return KINDS[kind].parse(raw, path), bless_status(cfg, kind, path, hash_bytes(raw))


def select_named(cfg, kind, name):
    """Load and check a blessed endpoint or profile."""
    path = find_named(cfg, kind, name)
    obj, st = load_named(cfg, kind, path)
    if st == "unblessed":
        raise HoplonError(f"{kind} '{name}' ({path}) is not blessed. Nothing was sent.\n"
                         f"  Review it, then: hoplon --bless {path}", EXIT_PROFILE)
    if st != "blessed":
        raise HoplonError(f"{kind} '{name}' ({path}) changed since it was blessed. Nothing was sent.\n"
                         f"  Review it again, then: hoplon --bless {path}", EXIT_PROFILE)
    return obj


def select_endpoint(cfg, name):
    if not name:
        raise HoplonError("no endpoint is configured. Nothing was sent.\n"
                         "  Add one to ~/.config/hoplon/endpoints/ and bless it, then use -e NAME, a profile that "
                         "names it, or default_endpoint in config.json.", EXIT_PROFILE)
    return select_named(cfg, "endpoint", name)


def list_named(cfg, kind):
    found = {}
    for d in kind_dirs(cfg, kind):
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for n in names:
            if n.endswith(".json") and n[:-5] not in found:
                found[n[:-5]] = os.path.abspath(os.path.join(d, n))
    for path, entry in sorted(cfg.blessed().items()):
        if entry.get("kind") == kind and entry.get("name") not in found and os.path.exists(path):
            found[entry.get("name")] = path
    bundled = bundled_dir(kind + "s")
    if bundled:
        try:
            names = sorted(os.listdir(bundled))
        except OSError:
            names = []
        for n in names:
            if n.endswith(".json") and n[:-5] not in found:
                found[n[:-5]] = os.path.abspath(os.path.join(bundled, n))
    rows = []
    for name, path in sorted(found.items()):
        try:
            obj, st = load_named(cfg, kind, path)
            if kind == "endpoint":
                desc = f"{obj.model} at {obj.base_url}"
            else:
                desc = (f"[{obj.endpoint}] " if obj.endpoint else "") + obj.description + \
                       (" (grants coding mode)" if obj.coding else "")
        except HoplonError as e:
            desc, st = str(e), "invalid"
        rows.append({"name": name, "path": path, "status": st, "description": desc})
    return rows


def text_or_none(data):
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def project_lines(cfg, kind, path):
    """What the blessing screen adds for a tool set, panel or skill (kind) that comes from a project: that it does,
    and, when another copy of its name wins over it, that this one won't be used under that name. It comes from a
    project if its real path is under a .hoplon folder, whichever folder hoplon runs in, unless you named the
    directory it is in as yours. Nothing for any other."""
    real = os.path.realpath(path)
    where = os.path.dirname(real)
    what, folder, find, own = {
        "tool_set": ("tool set", "tools", find_tool_sets, cfg.tool_dirs),
        "panel": ("panel", "panels", find_panels, [os.path.join(cfg.home, "panels")]),
        "skill": ("skill", "skills", find_skills, cfg.skill_dirs)}[kind]
    if ".hoplon" not in where.split("/") or where in [os.path.realpath(d) for d in own]:
        return []
    lines = [f"  [!] this {what} comes from the project: it is under the project's .hoplon folder"]
    # Only one in a folder that is searched is a copy a rename would bring into use.
    if where.endswith(f"/.hoplon/{folder}"):
        name = os.path.basename(path)
        first = find(cfg).get(name)
        here = [os.path.realpath(d) for d in project_hoplon_dirs(folder)]
        # Run from outside this project, a copy in the project hoplon runs in has nothing to do with this one.
        if first and os.path.realpath(first.path) != real and (
                where in here or os.path.dirname(os.path.realpath(first.path)) not in here):
            also = {"tool_set": ' (and "name" in its tools.json)', "panel": ' (and "name" in its panel.json, if it '
                    'has one)', "skill": ""}[kind]
            lines.append(f"  [!] {first.source} has this name and wins over it: this copy won't be used under the "
                         f"name {one_line(name)[0]}. Renaming its folder{also} makes it available.")
    return lines


def bless(cfg, path, ask, view=None):
    """Show what is being blessed and record its hash if the user confirms. view(text): for a directory, offers its
    files in full first (the pager), from the same read that is hashed, so what you can read is what you bless."""
    path = os.path.abspath(os.path.expanduser(path))
    if is_hook_path(cfg, path):
        return bless_hook(cfg, ask)
    if is_memory_file_path(cfg, path):
        return bless_memory(cfg, path, ask)
    if os.path.isdir(path):
        files = snapshot_skill(path)
        tset = ToolSet(os.path.basename(path), path, files=files) if "tools.json" in files else None
        panel = Panel(os.path.basename(path), path, files=files) if "panel.json" in files and not tset else None
        if tset and tset.error:
            raise HoplonError(f"{path}: {tset.error}")
        if panel and panel.error:
            raise HoplonError(f"{path}: {panel.error}")
        if not tset and not panel and "SKILL.md" not in files:
            raise HoplonError(f"{path}: a skill needs a SKILL.md, a tool set a tools.json, and a panel a "
                              "panel.json")
        if not tset and not panel and not SKILL_NAME.fullmatch(os.path.basename(path)):
            raise HoplonError(f"{one_line(path)[0]}: a skill's name (its directory's) must be {SKILL_NAME_RULE}; "
                             "rename it, then bless it", EXIT_USAGE, "bad_name")
        h = hash_snapshot(files)
        what = "Tool set" if tset else "Panel" if panel else "Skill"
        print(f"{what} {one_line(os.path.basename(path))[0]} at {one_line(path)[0]}")
        for f in sorted(files):
            print(f"  {one_line(f)[0]} ({len(files[f])} bytes)")
        print(f"  hash: {h}")
        for f in sorted(files):
            try:
                text = files[f].decode("utf-8")
            except UnicodeDecodeError:
                print(f"  {one_line(f)[0]}: binary (not UTF-8); it cannot be shown or checked for hidden characters")
                continue
            found = hidden_found(text)
            if found:
                print(f"  [!] {one_line(f)[0]} has hidden or control characters: {found}")
        if any(one_line(x)[1] for x in [path, *files]):
            print("  [!] the name or a file name above had characters that were escaped; read carefully")
        if tset:
            print(tset.summary())
        if panel:
            print(f"  hoplon-tui runs {one_line(panel.program)[0]} as you, outside the sandbox, when you open the "
                  "panel. The model reaches it only while you unlock it.")
        for line in project_lines(cfg, "tool_set" if tset else "panel" if panel else "skill", path):
            print(line)
        entry = {"kind": "tool_set" if tset else "panel" if panel else "skill", "name": os.path.basename(path),
                 "hash": h}
        name = one_line(os.path.basename(path))[0]
        if view and ask(f"Review its {len(files)} file{'s' if len(files) != 1 else ''} in the pager first?"):
            view("\n".join(f"==== {f} ({len(files[f])} bytes) ====\n" + (text_or_none(files[f]) or
                                                                         "(binary, not UTF-8: not shown)")
                           for f in sorted(files)))
        question = (f"Bless the tool set {name}? The model and you can then run its tools as shown." if tset
                    else f"Bless the panel {name}? hoplon-tui can then run {one_line(panel.program)[0]} as you."
                    if panel else f"Bless the skill {name}?")
    else:
        raw = read_regular(path)
        h = hash_bytes(raw)
        data = parse_json_bytes(raw, path)
        if isinstance(data, dict) and "base_url" in data:
            ep = Endpoint(data, path)
            text, flagged = ep.summary()
            print(f"Endpoint at {one_line(path)[0]}\n{text}\n  hash:     {h}")
            print("Everything you send to this endpoint (prompts, files, the key) goes to the URL above.")
            if flagged:
                print("  [!] some fields above had control or hidden characters that were escaped; "
                      "this file may be trying to mislead you")
            entry = {"kind": "endpoint", "name": ep.name, "hash": h}
            question = "Send your prompts, files and key to this endpoint?"
        else:
            prof = Profile(data, path)
            text, flagged = prof.summary()
            print(f"Profile at {one_line(path)[0]}\n{text}\n  hash:     {h}")
            if flagged:
                print("  [!] some fields above had control or hidden characters that were escaped; "
                      "this file may be trying to mislead you")
            print("The persona is sent to the model as instructions. The endpoint and skills it names "
                  "must be blessed on their own.")
            entry = {"kind": "profile", "name": prof.name, "hash": h}
            question = "Have you read the persona above, and do you want to use this profile" + \
                       (", including the coding mode it grants?" if prof.coding else "?")
    if not ask(question):
        print("Not blessed.")
        return False
    if os.path.isdir(path) and tset and tset.askers():
        print("Tools that write, tools that use the network, and tools that run as another user ask you every "
              "time. You can let some of them run without asking; every run is still logged as tool_run.")
        entry["auto"] = [c.name for c in tset.askers()
                         if ask(f"Let the model run {one_line(c.name)[0]} ({one_line(c.shown())[0]})"
                                + (f" AS {one_line(c.as_user)[0].upper()}" if c.as_user else "")
                                + (f", CONNECTING TO {c.reaches()}," if c.reaches() else "") + " without asking you?")]
    entry["blessed_at"] = now()
    cfg.set_blessed(path, entry)
    cfg.audit.log("bless", path=path, kind=entry["kind"], hash=h, **({"auto": entry["auto"]} if "auto" in entry else {}))
    print("Blessed.")
    return True


# --------------------------------------------------------------------------
# The notify hook: a program of yours, run when hoplon waits for you (see HOOKS.md)

def hook_path(cfg):
    return os.path.abspath(os.path.join(cfg.home, "hooks", "notify"))


def is_hook_path(cfg, path):
    """Is this the config home's hooks/notify? Judged by where it is, not by what it holds."""
    want = hook_path(cfg)
    return (os.path.basename(path) == "notify"
            and os.path.realpath(os.path.dirname(path)) == os.path.realpath(os.path.dirname(want)))


def hook_mode_problem(path):
    """Why this file may not be a hook (not a regular file, not yours, writable by others), or None."""
    try:
        st = os.lstat(path)
    except OSError as e:
        return e.strerror
    if not stat.S_ISREG(st.st_mode):
        return "is not a regular file (a symlink is not allowed)"
    if st.st_uid != os.getuid():
        return "is not owned by you"
    if st.st_mode & 0o022:
        return "is writable by group or others"
    return None


def hook_problem(cfg, path):
    """Why the notify hook must not run right now, or None. The bytes are read once and hashed."""
    why = hook_mode_problem(path)
    if why:
        return why
    try:
        if not os.lstat(path).st_mode & 0o100:
            return "is not executable (chmod u+x)"
        h = hash_file(path)
    except (HoplonError, OSError):
        return "cannot be read"
    entry = cfg.blessed().get(path)
    if not entry or entry.get("kind") != "hook":
        return "is not blessed"
    return None if h == entry.get("hash") else "changed since it was blessed"


def bless_hook(cfg, ask):
    """Show the notify hook, whole, and record its hash if the user confirms."""
    path = hook_path(cfg)
    why = hook_mode_problem(path)
    if why:
        raise HoplonError(f"{path}: a hook {why}; it cannot be blessed")
    raw = read_regular(path)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise HoplonError(f"{path}: a hook must be a UTF-8 text file, so that it can be shown; it cannot be blessed")
    h = hash_bytes(raw)
    print(f"Hook at {one_line(path)[0]}\n  a hook: a program hoplon will run as you when it is waiting for you\n"
          f"  size:     {len(raw)} bytes\n  hash:     {h}\n{margin(text)}")
    found = hidden_found(text)
    if found:
        print(f"  [!] the hook has hidden or control characters: {found}")
    if not os.lstat(path).st_mode & 0o100:
        print("  note: it is not executable, so it will not run until you: chmod u+x " + shlex.quote(path))
    if not ask("Have you read the whole hook above, and do you want hoplon to run it as you?"):
        print("Not blessed.")
        return False
    cfg.set_blessed(path, {"kind": "hook", "name": "notify", "hash": h, "blessed_at": now()})
    cfg.audit.log("bless", path=path, kind="hook", hash=h)
    print("Blessed.")
    return True


class Notifier:
    """Runs the notify hook. It only observes: hoplon never waits for it and never reads its answer."""

    def __init__(self, engine):
        self.e, self.path, self.dead = engine, hook_path(engine.cfg), False

    @classmethod
    def start(cls, engine):
        """The notifier for this run, or None. A hook that is present but not usable is reported once."""
        path = hook_path(engine.cfg)
        if not os.path.lexists(path):
            return None
        why = hook_problem(engine.cfg, path)
        if why:
            engine.ui.notice(f"the notify hook {short_path(path)} {why}, so it will not run. "
                             f"Review it, then: hoplon --bless {shlex.quote(path)}")
            return None
        return cls(engine)

    def fire(self, event, **fields):
        if self.dead:
            return
        why = hook_problem(self.e.cfg, self.path)
        if why:
            self.dead = True
            self.e.ui.notice(f"the notify hook {why}; it is not run for the rest of this session")
            return
        e = self.e
        line = json.dumps({"event": event, **fields, "session": e.session.id, "cwd": os.getcwd(),
                           "endpoint": e.endpoint.name, "sandbox": e.sandbox, "version": VERSION},
                          ensure_ascii=True)
        w = getattr(e, "work", None)
        planner_key = w.planner_ep[0].key_env if w and getattr(w, "planner_ep", None) else None
        drop = {k for k in (e.endpoint.key_env, planner_key) if k}
        env = {k: v for k, v in os.environ.items() if k not in drop}
        try:
            proc = subprocess.Popen([self.path], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, env=env, cwd=e.cfg.home if os.path.isdir(e.cfg.home)
                                    else "/", start_new_session=True, close_fds=True)
        except OSError as err:
            self.dead = True
            e.ui.notice(f"the notify hook could not be started ({err.strerror}); it is ignored")
            return
        try:        # a short line into an empty pipe does not block; done here so a quick exit still delivers it
            proc.stdin.write(line.encode() + b"\n")
            proc.stdin.close()
        except OSError:
            pass
        threading.Thread(target=self._reap, args=(proc,), daemon=True).start()
        e.audit.log("hook", hook="notify", when=event, **fields)

    @staticmethod
    def _reap(proc):
        """Wait for the hook; past the time limit kill its whole process group. Nothing here may raise."""
        try:
            try:
                proc.wait(HOOK_TIMEOUT)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
        except Exception:
            pass


# --------------------------------------------------------------------------
# Memory across sessions: one Markdown file per memory in ~/.config/hoplon/memory/ (user) and .hoplon/memory/ (project).
# Every memory is blessed by hash before it can appear in the system prompt index or be read by read_memory, never holds
# secrets, and is off-limits to direct file tools and sandboxes.

_MEM_PATH_RE = re.compile(r"`([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+)`")


def memory_text(title, content):
    """Format a memory file: a # Title first line followed by the body."""
    t = one_line(title.strip().lstrip("#").strip())[0]
    body = content.strip()
    return f"# {t}\n\n{body}\n" if body else f"# {t}\n"


def memory_parse_title(text):
    for line in text.splitlines():
        if line.strip():
            return one_line(line.strip().lstrip("#").strip())[0][:SKILL_DESC_MAX]
    return ""


def memory_has_secret(text, values=()):
    """True if text looks like a secret or contains an endpoint key of KEY_MATCH_MIN characters or more (never
    excused by not-secret.json)."""
    return bool(looks_secret(text) or holds_value(text, values))


def memory_stale_paths(text, root):
    """Relative file paths named in backticks inside text that no longer exist under root (at most 3)."""
    if not root or not os.path.isdir(root):
        return []
    stale, seen = [], set()
    for m in _MEM_PATH_RE.finditer(text):
        rel = m.group(1)
        if rel in seen or ".." in rel.split("/") or rel.startswith(("http/", "https/", "user/", "project/")):
            continue
        seen.add(rel)
        if not os.path.exists(os.path.join(root, rel)):
            stale.append(rel)
            if len(stale) == 3:
                break
    return stale


def _read_memory_bytes(scope, path):
    """Read a memory file once, refusing symlinks, oversized files, and (for user scope) files writable by others."""
    if scope == "user":
        fd = open_state_file(path, os.O_RDONLY)
        try:
            st = os.fstat(fd)
            if st.st_mode & 0o077:
                raise HoplonError(f"unsafe user memory file {path}: permissions must be 0600 "
                                  f"(chmod 600 {shlex.quote(path)})", EXIT_USAGE, "memory")
            with os.fdopen(fd, "rb") as f:
                raw = f.read(MEMORY_MAX_BYTES + 1)
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        if len(raw) > MEMORY_MAX_BYTES:
            raise HoplonError(f"{path}: memory exceeds {MEMORY_MAX_BYTES} bytes", EXIT_USAGE, "memory")
        return raw, st.st_mtime
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise HoplonError(f"{path}: memory must be a regular file (symlinks are refused)", EXIT_USAGE, "memory")
    raw = read_regular(path, cap=MEMORY_MAX_BYTES)
    return raw, st.st_mtime


class Memory:
    """One memory file read once; hash and text come from the same snapshot."""

    def __init__(self, scope, name, path):
        self.scope, self.name, self.path = scope, name, os.path.abspath(path)
        self.key = f"{scope}/{name}"
        self.source = source_path(self.path)
        self.raw, self.hash, self.text, self.title, self.updated, self.error = b"", None, "", "", "", None
        try:
            raw, mtime = _read_memory_bytes(scope, self.path)
            self.raw = raw
            self.hash = hash_bytes(raw)
            self.text = raw.decode("utf-8", "replace")
            self.title = memory_parse_title(self.text)
            if mtime:
                self.updated = datetime.datetime.fromtimestamp(mtime, datetime.timezone.utc).strftime("%Y-%m-%d")
        except (HoplonError, OSError) as e:
            self.error = str(e)


def project_memory_dir(cwd=None, create=False):
    """The project's .hoplon/memory directory (git root if in a repo, else cwd), refusing symlinks."""
    cur = os.path.abspath(cwd or os.getcwd())
    root = cur
    d = cur
    while True:
        if os.path.exists(os.path.join(d, ".git")):
            root = d
            break
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    dot = os.path.join(root, ".hoplon")
    mem = os.path.join(dot, "memory")
    for p in (dot, mem):
        if os.path.islink(p):
            raise HoplonError(f"refusing symlinked memory directory: {p}", EXIT_USAGE, "memory")
    if create:
        ensure_dir(dot, 0o700)
        ensure_dir(mem, 0o700)
    return mem


def find_memories(cfg, cwd=None):
    """All memory files in ~/.config/hoplon/memory/ (user) and project .hoplon/memory/ (project),
    keyed by (scope, name)."""
    seen = {}
    sources = [("user", cfg.memory_dir)]
    for d in project_hoplon_dirs("memory", cwd):
        sources.append(("project", d))
    for scope, d in sources:
        if os.path.islink(d):
            continue
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for fname in names:
            if not fname.endswith(".md"):
                continue
            name = fname[:-3]
            if (scope, name) in seen:
                continue
            p = os.path.join(d, fname)
            seen[(scope, name)] = Memory(scope, name, p)
    return seen


def memory_status(cfg, mem):
    if not MEMORY_NAME.fullmatch(mem.name):
        return "bad name"
    if mem.error or mem.hash is None:
        return "invalid"
    return bless_status(cfg, "memory", mem.path, mem.hash)


def memory_rows(cfg, cwd=None, values=(), found=None):
    """Every memory found, sorted by (scope, name), with status, secret flag, and staleness hints."""
    items = find_memories(cfg, cwd) if found is None else found
    root = os.path.abspath(cwd or os.getcwd())
    rows = []
    for (scope, name), m in sorted(items.items()):
        st = memory_status(cfg, m) if found is None else ("invalid" if m.error else "blessed")
        sec = bool(m.text and memory_has_secret(m.text, values))
        stale = memory_stale_paths(m.text, root) if (m.text and scope == "project" and not sec) else []
        rows.append({
            "scope": scope, "name": name, "key": m.key, "path": m.path, "source": m.source,
            "title": m.title or m.error or "", "updated": m.updated, "status": st,
            "blessed": st == "blessed", "secret": sec, "stale": stale, "error": m.error,
            "bytes": len(m.raw),
        })
    return rows


def memory_lines(rows):
    out = []
    for r in rows:
        stale = f"  [stale?: {', '.join(r['stale'])}]" if r.get("stale") else ""
        sec = "  [secret: not loaded]" if r.get("secret") else ""
        out.append(f"  {r['key']:26} {r['status']:10} {one_line(r['title'])[0]}{stale}{sec}")
        if not r["blessed"] and r["status"] not in ("bad name", "invalid"):
            out.append(f"    to bless: hoplon --bless {one_line(shlex.quote(r['path']))[0]}")
        else:
            out.append(f"    from {one_line(r['source'])[0]}" + (f" · updated {r['updated']}" if r.get("updated") else ""))
    return out or ["no memories yet (the model can propose one with propose_memory; you approve it on a card)"]


def memory_target_path(cfg, scope, name, cwd=None, create=False):
    if scope not in MEMORY_SCOPES:
        raise HoplonError(f"memory scope must be 'user' or 'project', not {scope!r}", EXIT_USAGE, "memory")
    if not isinstance(name, str) or not MEMORY_NAME.fullmatch(name):
        raise HoplonError("memory name must be lowercase letters, digits, '-' or '_', up to 48 characters",
                          EXIT_USAGE, "memory")
    if scope == "user":
        base = cfg.memory_dir
        if os.path.islink(base):
            raise HoplonError(f"refusing symlinked memory directory: {base}", EXIT_USAGE, "memory")
        if create:
            ensure_dir(base, 0o700)
        state_directory(base)
    else:
        base = project_memory_dir(cwd, create=create)
    path = os.path.abspath(os.path.join(base, name + ".md"))
    if os.path.islink(path):
        raise HoplonError(f"refusing symlinked memory file: {path}", EXIT_USAGE, "memory")
    return path


def save_memory(cfg, scope, name, text, cwd=None, values=(), auto_bless=True):
    """Write a memory file (mode 0600, atomic, no secrets) and optionally bless its hash."""
    raw = text.encode("utf-8")
    if not text.strip():
        raise HoplonError("memory text may not be empty", EXIT_USAGE, "memory")
    if len(raw) > MEMORY_MAX_BYTES:
        raise HoplonError(f"memory exceeds {MEMORY_MAX_BYTES} bytes", EXIT_USAGE, "memory")
    if memory_has_secret(text, values):
        raise HoplonError("memory may not contain secrets, keys, tokens or passwords", EXIT_USAGE, "memory")
    path = memory_target_path(cfg, scope, name, cwd=cwd, create=True)
    existed = os.path.exists(path)
    write_private(path, text)
    h = hash_bytes(raw)
    if auto_bless:
        cfg.set_blessed(path, {"kind": "memory", "scope": scope, "name": name, "hash": h})
    return path, existed, h


def delete_memory(cfg, scope, name, cwd=None):
    """Delete a memory file and remove its blessing entry; returns the removed path."""
    path = memory_target_path(cfg, scope, name, cwd=cwd, create=False)
    if not os.path.exists(path):
        raise HoplonError(f"no memory '{scope}/{name}' found", EXIT_USAGE, "memory")
    os.unlink(path)
    cfg.remove_blessed(path)
    return path


def is_memory_file_path(cfg, path):
    """True when path is a .md file directly inside ~/.config/hoplon/memory/ or a project .hoplon/memory/."""
    if not path.endswith(".md") or os.path.isdir(path):
        return False
    parent = os.path.realpath(os.path.dirname(path))
    if os.path.exists(cfg.memory_dir) and parent == os.path.realpath(cfg.memory_dir):
        return True
    for d in project_hoplon_dirs("memory"):
        if parent == os.path.realpath(d):
            return True
    parts = os.path.normpath(path).split(os.sep)
    return len(parts) >= 3 and parts[-3] == ".hoplon" and parts[-2] == "memory"


def bless_memory(cfg, path, ask):
    """Bless a user or project memory file after showing its full text and checking for secrets/hidden chars."""
    parent = os.path.realpath(os.path.dirname(path))
    scope = "user" if (os.path.exists(cfg.memory_dir) and parent == os.path.realpath(cfg.memory_dir)) else "project"
    name = os.path.basename(path)[:-3]
    if not MEMORY_NAME.fullmatch(name):
        raise HoplonError(f"{one_line(path)[0]}: memory filename must be lowercase letters, digits, '-' or '_' (up to 48 chars)",
                          EXIT_USAGE, "bad_name")
    raw, _ = _read_memory_bytes(scope, path)
    text = raw.decode("utf-8", "replace")
    if memory_has_secret(text):
        raise HoplonError(f"{one_line(path)[0]}: looks like it holds a secret; remove the secret before blessing",
                          EXIT_USAGE, "memory")
    h = hash_bytes(raw)
    print(f"Memory {scope}/{name} at {one_line(path)[0]} ({len(raw)} bytes)")
    print(f"  hash: {h}")
    found = hidden_found(text)
    if found:
        print(f"  [!] has hidden or control characters: {found}")
    print("\n" + "\n".join("  | " + show_exact(ln) for ln in text.splitlines()) + "\n")
    print("This memory's title will appear in the system prompt index and the model may read it via read_memory.")
    if not ask(f"Bless memory {scope}/{name}?"):
        print("Not blessed.")
        return False
    cfg.set_blessed(os.path.abspath(path), {"kind": "memory", "scope": scope, "name": name, "hash": h})
    cfg.audit.log("bless", kind="memory", scope=scope, name=name, path=os.path.abspath(path), hash=h)
    print(f"Blessed memory {scope}/{name}.")
    return True


def parse_memory_ref(ref):
    """Parse 'user/name' or 'project/name' into (scope, name), or None."""
    if not isinstance(ref, str) or "/" not in ref:
        return None
    scope, name = ref.split("/", 1)
    if scope in MEMORY_SCOPES and MEMORY_NAME.fullmatch(name):
        return scope, name
    return None


def new_endpoint(cfg, ask=input, out=print, client=None):
    """hoplon --new-endpoint: ask for an endpoint's name, address, key variable, model, context size and aliases,
    check it as an endpoint, and write it to the config's endpoints/ with private permissions. It never blesses:
    the user reads what it wrote and blesses it. client(endpoint) gives the server's model list (for tests).
    Returns the path written, or None."""
    def question(text, check, default=None):
        while True:
            try:
                ans = ask(f"{text}{f' [{default}]' if default else ''}: ").strip()
            except EOFError:
                raise HoplonError("stopped: nothing was written", EXIT_USAGE) from None
            ans = ans or (default or "")
            why = check(ans)
            if why is None:
                return ans
            out(f"  {why}")

    def yes(text):
        try:
            return ask(f"{text} [y/N] ").strip().lower() in ("y", "yes")
        except EOFError:        # Ctrl-D stops at every question, this one too
            raise HoplonError("stopped: nothing was written", EXIT_USAGE) from None

    folder = cfg.endpoint_dirs[0]
    out("A new endpoint: where hoplon sends your prompts. Nothing is written until the end, and it is never blessed "
        "for you. Ctrl-D stops.")
    name = question("Name (used with -e NAME)", lambda v: "letters, digits, '.', '_' and '-'" if not NAME_RE.fullmatch(v)
                    else f"{folder}/{v}.json already exists" if os.path.lexists(os.path.join(folder, v + ".json"))
                    else None)

    def url_ok(v):
        try:
            u = urllib.parse.urlsplit(v)
            bad = u.scheme not in ("https", "http") or not u.hostname or u.username or u.password or u.port == 0
        except ValueError:      # an unmatched '[' or a port that isn't a number
            bad = True
        return "an http(s) address without credentials, usually ending in /v1" if bad else None
    data = {"name": name, "base_url": question("The server's address (the OpenAI-compatible base URL)", url_ok)}
    host = urllib.parse.urlsplit(data["base_url"]).hostname
    if data["base_url"].startswith("http:") and not _is_loopback(host):
        if not yes(f"  [!] plain HTTP to {host}: prompts, files and the key would travel unencrypted. Allow it?"):
            raise HoplonError("stopped: use an https address; nothing was written", EXIT_USAGE)
        data["allow_http"] = True

    def env_ok(v):
        if not v:
            return None
        if not ENV_NAME_RE.fullmatch(v) or len(v) > 64:
            return "the variable's name (letters, digits, underscore), never the key itself"
        return None
    key_env = question("The environment variable that holds the API key (its name, not the key; empty: no key)",
                       env_ok)
    sends = "a request"
    if key_env:
        data["key_env"] = key_env
        if os.environ.get(key_env):
            sends = f"a request with your key (${key_env})"
        else:
            out(f"  ${key_env} is not set in this shell, so the server's model list can't be read with it")
    listed = []
    # Nothing is sent before blessing unless you say so here: the address is the one you just typed.
    if yes(f"List the models {data['base_url']} has? That sends {sends} there now, before you bless the endpoint"):
        probe = Endpoint({**data, "model": "auto"}, os.path.join(folder, name + ".json"))
        try:
            listed = (client or Client)(probe).model_list()
        except HoplonError as e:
            out(f"  could not list the server's models: {one_line(str(e))[0]}")
    for i, (mid, n) in enumerate(listed[:30], 1):
        out(f"  {i:2}. {mid}" + (f"  ({n} tokens)" if n else ""))
    if len(listed) > 30:
        out(f"  ... and {len(listed) - 30} more, by name")

    def pick(v, empty_ok=False):
        if not v:
            return None if empty_ok else "a model"
        if v.isdigit() and listed:      # with no list, a number is a model name like any other
            return None if 1 <= int(v) <= min(len(listed), 30) else "a number from the list"
        return None if MODEL_ID.fullmatch(v) else "a model name, as the server lists it"

    def chosen(v):
        return listed[int(v) - 1][0] if v.isdigit() and listed else v
    data["model"] = chosen(question("Model (a number from the list, or its name)" if listed else "Model name", pick))
    found = dict(listed).get(data["model"])
    # Left unset by default: hoplon then follows the server's model list, and says when it is only guessing.
    unset = (f"hoplon uses the server's figure, {found} tokens" if found else
             f"hoplon assumes {DEFAULT_CONTEXT_LIMIT} tokens, a guess, until the server says")
    limit = question(f"Context size in tokens (Enter leaves it unset: {unset}; a number sets it, for a server that "
                     "accepts less than its model can)",
                     lambda v: None if not v or v.isdigit() and 1000 <= int(v) <= 10_000_000
                     else "a whole number of tokens, or Enter")
    if limit:
        data["context_limit"] = int(limit)
    if yes("Give its models short names (aliases such as low, medium, high), for profiles and :model?"):
        aliases = {}
        for alias in ("low", "medium", "high"):
            v = question(f"  Model for '{alias}' (number or name; empty: none)", lambda v: pick(v, True))
            if v:
                aliases[alias] = chosen(v)
        if aliases:
            data["aliases"] = aliases
    path = os.path.join(folder, name + ".json")
    Endpoint(data, path)             # checked as hoplon will check it
    text = json.dumps(data, indent=2) + "\n"
    os.makedirs(folder, mode=0o700, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        raise HoplonError(f"{path} appeared meanwhile; nothing was written", EXIT_USAGE) from None
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    out(f"Wrote {path}:\n{text}")
    out(f"Read it, then bless it (only you can): hoplon --bless {path}")
    out(f"Then try it: hoplon -e {name} \"hello\"")
    return path


# --------------------------------------------------------------------------
# Saving a profile from a session (/profile save)

PROFILE_CHOICES = ("model", "skills", "tools", "coding")   # what a session changes, and saving keeps


def session_choices(e):
    """What the session has chosen that a profile records."""
    return {"model": e.endpoint.alias_of() or e.endpoint.model, "skills": list(e.session.skills),
            "tools": [c.name for c in e.tool_sets], "coding": bool(e.session.coding)}


def choice_changes(base, chosen):
    """What changed from base to chosen, in a few words each: "+slurm", "-bash", "+tools db", "model big"."""
    out = []
    for k, tag in (("skills", ""), ("tools", "tools ")):
        out += [f"+{tag}{n}" for n in chosen[k] if n not in base[k]] + \
            [f"-{tag}{n}" for n in base[k] if n not in chosen[k]]
    if chosen["model"] != base["model"]:
        out.append(f"model {chosen['model']}")
    if chosen["coding"] != base["coding"]:
        out.append(f"coding {'on' if chosen['coding'] else 'off'}")
    return out


def profile_state(e):
    """The running profile and what the session changed since it started (or was last saved)."""
    p, chosen = e.profile, session_choices(e)
    home = os.path.join(e.cfg.home, "profiles")
    return {"name": p.name if p else None, "path": p.path if p else None,
            "own": bool(p) and os.path.dirname(p.path) == os.path.abspath(home),
            "changes": choice_changes(e.saved_choices or chosen, chosen)}


def save_profile(e, name=None):
    """Write the session's choices into ~/.config/hoplon/profiles/NAME.json (the running profile's name by default),
    starting from the running profile, or from nothing but the endpoint. Only the name and your own choices differ
    from what you blessed before, so it is blessed at once. The session goes on as that profile. Returns its path."""
    p, cfg = e.profile, e.cfg
    name = name or (p.name if p else None)
    if not name:
        raise HoplonError("no profile is running: /profile save NAME makes one from this session", EXIT_USAGE,
                          "profile")
    if not NAME_RE.fullmatch(name):
        raise HoplonError("a profile's name is letters, digits, '.', '_' and '-'", EXIT_USAGE, "profile")
    path = os.path.join(os.path.abspath(cfg.home), "profiles", f"{name}.json")
    if os.path.lexists(path):
        if not p or path != p.path:
            raise HoplonError(f"a profile named {name} is already in {path}; choose another name", EXIT_USAGE,
                              "profile")
        if hash_bytes(read_bytes_or_missing(path, "profile")) != p.hash:
            raise HoplonError(f"{path} changed since this session loaded it; nothing was saved. Bless it, then "
                              "/profile reload (or save under another name)", EXIT_USAGE, "profile")
    chosen, was = session_choices(e), e.saved_choices or {}
    data = dict(p.data if p else {"endpoint": e.endpoint.name}, name=name)
    for k in PROFILE_CHOICES:
        if not (p and k not in p.data and chosen[k] == was.get(k)):   # left out, and unchanged: still left out
            data[k] = chosen[k]
    raw = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    saved = Profile.parse(raw.encode(), path)                        # checked before anything is written
    write_private(path, raw)
    cfg.set_blessed(path, {"kind": "profile", "name": name, "hash": saved.hash, "blessed_at": now()})
    cfg.audit.log("bless", path=path, kind="profile", hash=saved.hash, source="profile save")
    e.profile, e.saved_choices = saved, chosen
    e.session.profile = name
    e.session.save()
    return path


def reload_profile(e):
    """After you edit and bless the running profile: its persona from the next request on. Returns the other fields
    that changed, which take effect in a new session."""
    if not e.profile:
        raise HoplonError("no profile is running", EXIT_USAGE, "profile")
    obj, st = load_named(e.cfg, "profile", e.profile.path)
    if st != "blessed":
        raise HoplonError(f"profile {e.profile.name} is {st}: bless it first (/bless {e.profile.path})", EXIT_USAGE,
                          "profile")
    later = sorted(k for k in PROFILE_KEYS - {"persona", "description"} if obj.data.get(k) != e.profile.data.get(k))
    e.profile = obj
    e.session.usage = None          # the system prompt changed
    return later


# --------------------------------------------------------------------------
# What you chose for a project: permission marks you keep, outside the project

PROJECT_CHOICES_DIR = "projects"


def project_choices_file(cfg, root):
    """Where the choices for the project at root are kept: hoplon's own config directory, one small file per project,
    named from the project's real path. Nothing under the project (what the model's file tools reach, what the
    sandbox mounts, a work copy) is this file."""
    key = hashlib.sha256(os.path.realpath(root).encode("utf-8", "surrogateescape")).hexdigest()[:24]
    return os.path.join(cfg.home, PROJECT_CHOICES_DIR, key + ".json")


def parse_project_choices(data):
    """The choices a saved file holds, checked: {"asked": text or None, "marks": [(path, is_dir, mark)]}. An entry
    that isn't a path inside the project marked w or r is dropped, not trusted."""
    marks = []
    items = data.get("marks") if isinstance(data, dict) else None
    for it in items if isinstance(items, list) else []:
        if not (isinstance(it, dict) and it.get("mark") in ("w", "r") and isinstance(it.get("path"), str)):
            continue
        try:
            rel = "/".join(split_rel(it["path"]))
        except ValueError:
            continue
        if rel and not any(m[0] == rel for m in marks):
            marks.append((rel, it.get("folder") is True, it["mark"]))
    asked = data.get("asked") if isinstance(data, dict) else None
    return {"asked": asked if isinstance(asked, str) else None, "marks": marks}


def load_project_choices(cfg, root):
    """(choices, saved): what you kept for this project, and whether a file for it exists. A file that can't be read
    is an error, so the caller says so instead of asking again over it."""
    path = project_choices_file(cfg, root)
    data = read_state_json(path, None)
    return parse_project_choices(data), data is not None


def save_project_choices(cfg, root, choices):
    """Write the project's choices (as parse_project_choices returns them) privately, replacing the file."""
    path = project_choices_file(cfg, root)
    state_directory(cfg.home)
    ensure_dir(os.path.dirname(path))
    write_private(path, json.dumps(
        {"project": os.path.realpath(root), "asked": choices.get("asked"),
         "marks": [{"path": p, "folder": d, "mark": m} for p, d, m in choices["marks"]]}, indent=2) + "\n")
    return path
