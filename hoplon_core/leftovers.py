# hoplon_core/leftovers.py: everything sandboxes and work sessions left behind: listed, aged and removed on request.
#
# Copies, branches, containers, fixtures and temp files that hoplon made, with whether each is still in use, and
# the cleanup that removes the stale ones when the user asks (hoplon --leftovers).
#
# Uses: base, sandbox

# --------------------------------------------------------------------------
# Leftovers: everything hoplon makes for sandboxes and jobs, what is likely stale, and how to remove it

LEFTOVER_TEMP_AGE = 3600        # a temp file whose maker can't be known is likely stale after this many seconds
SOCKET_PATH_MAX = 107           # bytes in a socket address's path (Linux)
SYSTEM_TMP = "/tmp"
TUI_RECORD = "session"          # what hoplon-tui writes in its private folder, beside "host" (tui/running.py)
TUI_QUERY_TIMEOUT = 2           # seconds one tmux server has to answer
# What hoplon-tui sets on its own tmux server, each as an option @hoplon_NAME, percent-encoded so that tmux has
# nothing in it to expand or to take for a command separator (tui/running.py, encode)
TUI_OPTIONS = ("record", "session", "saved", "folder", "state_dir", "profile", "endpoint", "state")
CONTAINER_NAME = re.compile(r"hoplon-(\d+)-\d+-[0-9a-f]{12}\Z")
GUARD_NAME = re.compile(r"hoplon-guard-[0-9a-f]{12}\Z")


def hoplon_alive(pid):
    """Whether a hoplon is running as this pid (a reused pid running something else counts as gone)."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return False                # not ours, so not a hoplon of ours
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return b"hoplon" in f.read()
    except OSError:
        return True                 # no /proc: trust the pid


def socket_live(path):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(0.5)
    try:
        s.connect(path)
        return True
    except OSError:
        return False
    finally:
        s.close()


def sh(*words):
    return " ".join(shlex.quote(w) for w in words)


def leftover(kind, what, path, age, stale, remove, *, safe=True, note="", owner="", **more):
    return {"id": f"{kind}:{hashlib.sha256(os.fsencode(path)).hexdigest()[:12]}", "kind": kind, "what": what,
            "path": path, "bytes": tree_size(path) if os.path.exists(path) else None,
            "age": max(0, int(age)) if age is not None else None, "owner": owner, "stale": stale,
            "safe": bool(stale) and safe, "remove": remove, "note": note, **more}


def mtime_age(path):
    try:
        return time.time() - os.lstat(path).st_mtime
    except OSError:
        return None


def created_age(iso, path):
    try:
        return time.time() - datetime.datetime.fromisoformat(iso).timestamp()
    except (TypeError, ValueError):
        return mtime_age(path)


def leftover_fixtures(root):
    out = []
    if not os.path.isdir(root):
        return out
    for group in sorted(os.listdir(root)):
        gpath = os.path.join(root, group)
        if not os.path.isdir(gpath) or os.path.islink(gpath):
            continue
        for job in sorted(os.listdir(gpath)):
            jpath = os.path.join(gpath, job)
            if not os.path.isdir(jpath) or os.path.islink(jpath):
                continue
            meta = os.path.join(gpath, job + ".json")
            try:
                with open(meta, encoding="utf-8") as f:
                    m = json.load(f)
                m = m if isinstance(m, dict) else {}
            except (OSError, ValueError):
                m = {}
            pid = m.get("pid")
            live = hoplon_alive(pid)
            stale = None if live else (f"the hoplon that made it (pid {pid}) has exited" if pid else
                                       "no record of the hoplon that made it")
            out.append(leftover("fixtures", f"samples for {m.get('project') or group}", jpath,
                                created_age(m.get("created"), jpath), stale,
                                sh("rm", "-rf", "--", jpath, meta), owner=f"pid {pid}" if pid else ""))
    return out


def copy_heads(home, rec):
    """The copy's last commit, and whether your repository has it on a branch (the one the copy was made for, or any
    other, such as the -kept branch a save makes), so removing the copy loses no commit."""
    gitdir = os.path.join(home, "git")
    rc, head = run_git(["--git-dir", gitdir, "rev-parse", "--verify", "-q", "HEAD"], home, ok=(0, 1, 128))
    head = head.strip() if rc == 0 else None
    project, branch = rec.get("project"), rec.get("branch")
    if not head or not (isinstance(project, str) and isinstance(branch, str) and os.path.isdir(project)):
        return head, False
    rc, _ = run_git(["merge-base", "--is-ancestor", head, f"refs/heads/{branch}"], project, ok=(0, 1, 128))
    if rc == 0:
        return head, True
    rc, out = run_git(["for-each-ref", "--contains", head, "--format=%(refname)", "refs/heads/"], project,
                      ok=(0, 1, 128, 129))
    return head, rc == 0 and bool(out.strip())


def copy_pending(home):
    """How many paths in the copy's files have changes that were never committed (a work session that ended without
    committing them, such as one killed), or None if that can't be told. No files, no changes."""
    tree = os.path.join(home, "tree")
    if not os.path.isdir(tree):
        return 0
    try:
        rc, out = run_git(["status", "--porcelain", "--untracked-files=all"], tree,
                          {"GIT_DIR": os.path.join(home, "git"), "GIT_WORK_TREE": tree}, ok=(0, 128))
    except HoplonError:
        return None
    return len([ln for ln in out.splitlines() if ln.strip()]) if rc == 0 else None


def copy_ignored(home):
    """How many files in the copy's files git ignores (build output, a .env, anything a .gitignore names): never
    committed, so nothing a branch holds, and `git status` doesn't show them. None if that can't be told. No files, none."""
    tree = os.path.join(home, "tree")
    if not os.path.isdir(tree):
        return 0
    try:
        rc, out = run_git(["ls-files", "--others", "--ignored", "--exclude-standard", "-z"], tree,
                          {"GIT_DIR": os.path.join(home, "git"), "GIT_WORK_TREE": tree}, ok=(0, 128))
    except HoplonError:
        return None
    return len([x for x in out.split("\0") if x]) if rc == 0 else None


def made_by(rec):
    """(the agent that made a copy or tree, what it is) from its record: records from before these were kept say
    "main" and a work session."""
    agent = rec.get("agent") if isinstance(rec.get("agent"), str) and rec.get("agent") else "main"
    writer = rec.get("kind") == "writer" and agent != "main"
    return agent, "writing sub-agent" if writer else "work session"


def recorded_list(rec):
    """(rules, sub) a writing sub-agent's record holds, for the copy to be held to when it is saved; (None, None) for
    a work session of the user's own, which has no list; or False when the record is a writer's and its list is missing
    or can't be read (then nothing is committed for it automatically)."""
    if made_by(rec)[1] != "writing sub-agent":
        return None, None
    lines, sub = rec.get("list"), rec.get("sub")
    if not (isinstance(lines, list) and isinstance(sub, str) and all(
            isinstance(x, list) and len(x) == 3 and x[0] in ("w", "r", "-", "!") and isinstance(x[1], str)
            and isinstance(x[2], bool) for x in lines)):
        return False
    return [tuple(x) for x in lines], sub


def by_whom(agent, role):
    return f", made by writing sub-agent {agent}" if role == "writing sub-agent" else ""


def leftover_copies(base):
    out = []
    if not os.path.isdir(base):
        return out
    for name in sorted(os.listdir(base)):
        home = os.path.join(base, name)
        if not os.path.isdir(home) or os.path.islink(home):
            continue
        try:
            with open(os.path.join(home, "hoplon.json"), encoding="utf-8") as f:
                rec = json.load(f)
            rec = rec if isinstance(rec, dict) else {}
        except (OSError, ValueError):
            rec = {}
        pid, project, branch = rec.get("pid"), rec.get("project"), rec.get("branch")
        agent, role = made_by(rec)
        more = {"made_by": agent, "role": role, "session": rec.get("session") if isinstance(rec.get("session"), str)
                else None, "project": project if isinstance(project, str) else None,
                "branch": branch if isinstance(branch, str) else None}
        if hoplon_alive(pid):
            out.append(leftover("work", f"{role} copy, in use" + by_whom(agent, role), home,
                                created_age(rec.get("created"), home), None, "", owner=f"pid {pid}", **more))
            continue
        try:
            _, saved = copy_heads(home, rec)
        except HoplonError:
            saved = False
        pending = copy_pending(home)
        ignored = copy_ignored(home)
        known = bool(project and branch)
        stale = f"its {role} (pid {pid}) has ended" if pid else f"no record of its {role}"
        notes = []
        if not saved:
            notes.append(
                f"it may hold commits that {branch} in {project} doesn't have: to keep them, run "
                f"{sh('git', '-C', project, 'fetch', os.path.join(home, 'git'), 'HEAD:refs/heads/' + branch + '-kept')}"
                if known else "hoplon can't tell whether it holds work you want: look in it before removing it")
        if pending is None:
            notes.append("hoplon can't tell whether files in it were changed and never committed: look in "
                         f"{os.path.join(home, 'tree')} before removing it")
        elif pending:
            notes.append(f"{pending} path{'s' if pending != 1 else ''} in {os.path.join(home, 'tree')} changed and "
                         "never committed")
            if recorded_list(rec) is False:
                notes.append("the list it was held to can't be read, so hoplon won't save what it left uncommitted: "
                             f"look in {os.path.join(home, 'tree')} and keep what you want yourself")
        if ignored is None:
            notes.append("hoplon can't tell whether files git ignores are in it: look in "
                         f"{os.path.join(home, 'tree')} before removing it")
        elif ignored:
            notes.append(f"{ignored} file{'s' if ignored != 1 else ''} in {os.path.join(home, 'tree')} that git ignores: "
                         "hoplon never commits those, so saving doesn't keep them; look in it and keep what you want "
                         "yourself")
        holds = ("holds commits its branch lacks" if known and not saved else
                 "can't tell whether it holds work" if not known else None)
        if pending:
            holds = (holds + " and " if holds else "holds ") + f"{pending} uncommitted change{'s' if pending != 1 else ''}"
        if ignored:
            holds = (holds + " and " if holds else "holds ") + f"{ignored} file{'s' if ignored != 1 else ''} git ignores"
        if (pending is None or ignored is None) and not holds:
            holds = "can't tell whether it holds uncommitted changes"
        out.append(leftover("work", f"{role} copy of {project or name}" + (f" ({branch})" if branch else "")
                            + by_whom(agent, role), home, created_age(rec.get("created"), home), stale,
                            sh("rm", "-rf", "--", home), safe=saved and pending == 0 and ignored == 0,
                            note="; ".join(notes) if notes else "", owner=f"pid {pid}" if pid else "",
                            holds=holds or "all its work is on a branch in your repository",
                            saveable=bool(known and (not saved or pending) and pending is not None) and bool(pid)
                            and not (pending and recorded_list(rec) is False),
                            **more))
    return out


def leftover_scratch(base):
    """Temporary trees (Scratch): a snapshot of a folder that isn't a git repository, with a work session's branch.
    One left after its session holds work that wasn't copied back, so removing it is never marked safe."""
    out = []
    if not os.path.isdir(base):
        return out
    for name in sorted(os.listdir(base)):
        home = os.path.join(base, name)
        if not os.path.isdir(home) or os.path.islink(home):
            continue
        try:
            with open(os.path.join(home, "scratch.json"), encoding="utf-8") as f:
                rec = json.load(f)
            rec = rec if isinstance(rec, dict) else {}
        except (OSError, ValueError):
            rec = {}
        pid, folder = rec.get("pid"), rec.get("folder")
        agent, role = made_by(rec)
        more = {"made_by": agent, "role": role, "session": rec.get("session") if isinstance(rec.get("session"), str)
                else None, "project": folder if isinstance(folder, str) else None, "branch": None}
        if hoplon_alive(pid):
            out.append(leftover("scratch", f"temporary tree, in use" + by_whom(agent, role), home,
                                created_age(rec.get("created"), home), None, "", owner=f"pid {pid}", **more))
            continue
        tree = os.path.join(home, "tree")
        out.append(leftover("scratch", f"temporary tree of {folder or name}" + by_whom(agent, role), home,
                            created_age(rec.get("created"), home),
                            f"its {role} (pid {pid}) has ended" if pid else f"no record of its {role}",
                            sh("rm", "-rf", "--", home), safe=False,
                            note="it may hold work that wasn't copied back: look with "
                            + sh("git", "-C", tree, "log", "--all", "--stat")
                            + (f" and copy what you want into {folder}" if folder else ""),
                            owner=f"pid {pid}" if pid else "", holds="may hold work that was never copied back",
                            saveable=False, **more))
    return out


def leftover_branches(projects, live_branches):
    out = []
    for top in projects:
        if not os.path.isdir(top):
            continue
        try:
            _, refs = run_git(["for-each-ref", "--format=%(refname:short) %(committerdate:unix) %(objectname)",
                               "refs/heads/hoplon/"], top)
        except HoplonError:
            continue
        for line in refs.splitlines():
            parts = line.split()
            if len(parts) != 3 or not re.fullmatch(r"hoplon/work-\d+", parts[0]):
                continue
            branch, when, obj = parts
            age = time.time() - int(when) if when.isdigit() else None
            if (top, branch) in live_branches:
                out.append(leftover("branch", f"{branch} in {top}, in use", top + "#" + branch, age, None, ""))
                continue
            try:
                merged = run_git(["merge-base", "--is-ancestor", obj, "HEAD"], top, ok=(0, 1, 128))[0] == 0
            except HoplonError:
                merged = False
            item = leftover("branch", f"{branch} in {top}", top + "#" + branch, age,
                            "merged into your current branch" if merged else None,
                            sh("git", "-C", top, "branch", "-d" if merged else "-D", branch),
                            note="" if merged else f"not merged: your work to review (git -C {shlex.quote(top)} "
                                                   f"log {branch}), then merge it or delete it")
            item["bytes"] = None
            out.append(item)
    return out


def leftover_containers():
    if not shutil.which("podman"):
        return []
    try:
        r = subprocess.run(["podman", "ps", "-a", "--format", "json"], capture_output=True, text=True, timeout=15)
        rows = json.loads(r.stdout or "[]") if r.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    out = []
    for c in rows if isinstance(rows, list) else []:
        names = c.get("Names") if isinstance(c, dict) else None
        name = names[0] if isinstance(names, list) and names and isinstance(names[0], str) else None
        if not name:
            continue
        m = CONTAINER_NAME.match(name)
        created = c.get("Created")
        age = time.time() - created if isinstance(created, (int, float)) else None
        if m:
            pid = int(m.group(1))
            stale = None if hoplon_alive(pid) else f"the hoplon that started it (pid {pid}) has exited"
        elif GUARD_NAME.match(name):
            stale = None if age is not None and age < 600 else "a secret-file check that didn't finish"
        else:
            continue
        item = leftover("container", f"sandbox container ({c.get('State', '?')})", "podman:" + name, age, stale,
                        sh("podman", "rm", "-f", name))
        item["bytes"] = None
        out.append(item)
    return out


# What hoplon (and sandbox/run) makes in the system's temporary folder, by the start of its name: (prefix, suffix,
# whether it is a folder, what it is). The first that fits is used, so the plain "hoplon-" is last.
TEMP_KINDS = (
    ("hoplon-empty-", "", True, "an empty folder hidden files are covered with during a run"),
    ("hoplon-root-", "", True, "the root a sandboxed run or shell is given"),
    ("hoplon-save-", "", True, "a file's earlier version on its way into git"),
    ("hoplon-sbx-", "", True, "a scratch root from sandbox/run"),
    ("hoplon-tui-raw-", "", True, "hoplon-tui's folder for raw output in a pager: it may hold what was sent and received"),
    ("hoplon-tui-plain-", "", True, "hoplon-tui's folder for plain text to select: it may hold part of a conversation"),
    ("hoplon-sh-", "", False, "a captured :sh session: it may hold what you typed and saw"),
    ("hoplon-raw-", "", False, "a raw-output file for the pager"),
    ("hoplon-mem-", ".md", False, "a memory being edited"),
    ("hoplon-", ".txt", False, "an editor buffer: it may hold a command, plan or text you reviewed"),
)


def processes_hold():
    """What your running processes refer to: each one's command line, environment, working folder and open files,
    as bytes. A temporary file or folder named in any of it is in use. None where there is no /proc to ask."""
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return None
    held, uid = [], os.getuid()
    for pid in pids:
        base = f"/proc/{pid}"
        try:
            if os.stat(base).st_uid != uid:
                continue
        except OSError:
            continue
        for part in ("cmdline", "environ"):
            try:
                with open(f"{base}/{part}", "rb") as f:
                    held.append(f.read())
            except OSError:
                pass
        links = [f"{base}/cwd"]
        try:
            links += [f"{base}/fd/{n}" for n in os.listdir(f"{base}/fd")]
        except OSError:
            pass
        for link in links:
            try:
                held.append(os.fsencode(os.readlink(link)))
            except OSError:
                pass
    return b"\0".join(held)


def leftover_temp(tmp):
    out = []
    try:
        names = sorted(os.listdir(tmp))
    except OSError:
        return out
    uid, held = os.getuid(), processes_hold()
    for name in names:
        path = os.path.join(tmp, name)
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if st.st_uid != uid:
            continue
        for prefix, suffix, is_dir, what in TEMP_KINDS:
            if not (name.startswith(prefix) and name.endswith(suffix)) or stat.S_ISDIR(st.st_mode) != is_dir:
                continue
            age = time.time() - st.st_mtime
            if held is not None and any(os.fsencode(p) in held for p in (path, os.path.realpath(path))):
                out.append(leftover("temp", what + ", in use", path, age, None, ""))
                break
            stale = f"left over, {age // 3600:.0f} h old" if age >= LEFTOVER_TEMP_AGE else None
            out.append(leftover("temp", what, path, age, stale, sh("rm", "-rf", "--", path),
                                safe=held is not None,        # without /proc, nobody can say it isn't in use
                                note="" if held is not None else "hoplon can't tell whether it is in use here"))
            break
    return out


def nobody_else_can_replace(path):
    """As tui/hoplon-tui's trusted: path, resolved, and every folder above it belong to you or root, and no other user
    can write to one unless it is sticky (like /tmp), so nobody else can rename or replace what is yours in it."""
    p = os.path.realpath(path)
    while True:
        try:
            st = os.stat(p)
        except OSError:
            return False
        if st.st_uid not in (0, os.getuid()):
            return False
        if others_can_write(st) and not (stat.S_ISDIR(st.st_mode) and st.st_mode & stat.S_ISVTX):
            return False
        if os.path.dirname(p) == p:
            return True
        p = os.path.dirname(p)


def tui_dirs(environ=None):
    """Where hoplon-tui makes its private folder, by its rule (tui/hoplon-tui: runtime_base): $XDG_RUNTIME_DIR, else
    $TMPDIR, each only if it is a full path to a folder you can write to and enter, that nobody else can replace what
    is in, short enough for the socket in it; else SYSTEM_TMP. Each is searched, as an earlier run may not have had
    the first; and SYSTEM_TMP too unless $XDG_RUNTIME_DIR will do, as that was where hoplon-tui went before it
    followed $TMPDIR."""
    env = os.environ if environ is None else environ
    out = []
    for d in (env.get("XDG_RUNTIME_DIR") or "", env.get("TMPDIR") or ""):
        if not (os.path.isabs(d) and os.path.isdir(d)):
            continue
        d = os.path.realpath(d)             # the folder itself, as hoplon-tui uses it
        if (os.access(d, os.W_OK | os.X_OK) and d not in out
                and len(os.fsencode(d)) + len("/hoplon-tui.XXXXXX/sock") <= SOCKET_PATH_MAX
                and nobody_else_can_replace(d)):
            out.append(d)
    xdg = env.get("XDG_RUNTIME_DIR") or ""
    xdg = os.path.realpath(xdg) if os.path.isabs(xdg) else None
    if (not out or out[0] != xdg) and SYSTEM_TMP not in out:
        out.append(SYSTEM_TMP)
    return out


def made_on(path):
    """The host a hoplon-tui folder names as where it was made (tui/hoplon-tui writes it), or None."""
    try:
        with open(os.path.join(path, "host"), encoding="utf-8", errors="replace") as f:
            return f.read(256).strip() or None
    except OSError:
        return None


def tui_tmux_dir():
    """Where tmux keeps your servers' sockets."""
    return os.path.join(os.environ.get("TMUX_TMPDIR") or "/tmp", f"tmux-{os.getuid()}")


def own_socket(path):
    try:
        st = os.lstat(path)
    except (OSError, ValueError):
        return False
    return stat.S_ISSOCK(st.st_mode) and st.st_uid == os.getuid()


def tui_record(folder):
    """What a hoplon-tui private folder records about its tmux server, or None."""
    try:
        rec = json.loads(read_regular(os.path.join(folder, TUI_RECORD), 65536))
    except (OSError, ValueError, RecursionError, HoplonError):
        return None
    return rec if isinstance(rec, dict) else None


def tui_sockets(runtimes, tmux_dir):
    """The tmux sockets that may be a hoplon-tui's, each once: {path: whether only a private folder's record names
    it}. They are those named hoplon-tui-PID, and those recorded in a private folder of yours made on this host,
    which covers a HOPLON_TUI_SOCKET of your own."""
    found, seen = {}, set()

    def add(path, recorded):
        if own_socket(path) and os.path.realpath(path) not in seen:
            seen.add(os.path.realpath(path))
            found[path] = recorded

    try:
        names = sorted(os.listdir(tmux_dir))
    except OSError:
        names = []
    for name in names:
        if re.fullmatch(r"hoplon-tui-\d+", name):
            add(os.path.join(tmux_dir, name), False)
    for base in runtimes:
        try:
            names = sorted(os.listdir(base))
        except OSError:
            continue
        for name in names:
            folder = os.path.join(base, name)
            try:
                st = os.lstat(folder)
            except OSError:
                continue
            if not (name.startswith("hoplon-tui.") and stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid()):
                continue
            host, rec = made_on(folder), tui_record(folder)
            if rec is None or (host and host != os.uname().nodename):
                continue
            path, sock = rec.get("socket_path"), rec.get("socket")
            if isinstance(path, str) and os.path.isabs(path) and own_socket(path):
                add(path, True)
            elif isinstance(sock, str) and sock and "/" not in sock and "\0" not in sock:
                add(os.path.join(tmux_dir, sock), True)
    return found


def tui_query(path):
    """Ask the tmux server at path for hoplon-tui's session: what it records, {"hung": True} if it does not answer
    in time, or None if it has none. The command starts no server and changes nothing."""
    # session_path, which an older hoplon-tui's server has too, goes last: it alone may hold the separator
    fmt = ("#{start_time}|#{session_attached}|" + "".join(f"#{{@hoplon_{k}}}|" for k in TUI_OPTIONS)
           + "#{session_path}")
    try:
        r = subprocess.run(["tmux", "-u", "-S", path, "display-message", "-p", "-t", "=hoplon:", fmt],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=TUI_QUERY_TIMEOUT)
    except subprocess.TimeoutExpired:
        return {"hung": True}
    except (OSError, ValueError):
        return None
    parts = r.stdout.decode("utf-8", "surrogateescape").removesuffix("\n").split("|", len(TUI_OPTIONS) + 2)
    if r.returncode != 0 or len(parts) != len(TUI_OPTIONS) + 3 or not (parts[0].isdigit() and parts[1].isdigit()):
        return None
    rec = {k: urllib.parse.unquote(v, errors="surrogateescape") for k, v in zip(TUI_OPTIONS, parts[2:-1])}
    recorded = rec.pop("record") == "1"
    if not recorded:
        rec["folder"] = parts[-1]
    return {**rec, "hung": False, "recorded": recorded, "saved": rec["saved"] != "0",
            "age": max(0.0, time.time() - int(parts[0])), "attached": int(parts[1])}


def tui_running(runtimes, tmux_dir):
    """The hoplon-tui sessions running here: what tui_query says of each, and its socket. A dead socket is none,
    and neither is a server a private folder names that holds no hoplon-tui records."""
    out = []
    for path, from_folder in tui_sockets(runtimes, tmux_dir).items():
        if not socket_live(path):
            continue
        it = tui_query(path)
        if it is None or (from_folder and not it["hung"] and not it["recorded"]):
            continue
        out.append({**it, "socket": path})
    return out


def tui_shown(text, cap=300):
    """A recorded value for the terminal: one line, nothing hidden, cut to cap characters."""
    text = one_line(text)[0]
    return text if len(text) <= cap else text[:cap - 1] + "…"


def tui_attach(path, tmux_dir):
    """The command that attaches to the tmux server at path, or None if its path can't be typed."""
    if not path.isprintable():
        return None
    name = os.path.basename(path)
    if os.path.realpath(os.path.dirname(path)) == os.path.realpath(tmux_dir):
        return sh("tmux", "-L", name, "attach")
    return sh("tmux", "-S", path, "attach")


def leftover_tui_server(path, tmux_dir):
    """What a running hoplon-tui tmux server is called in the list: its conversation and folder when recorded,
    and how to attach."""
    it = tui_query(path)
    what = "hoplon-tui's tmux server, running"
    if it and it.get("recorded"):
        name = tui_shown(it["session"], 80) if it["saved"] else "(not saved)"
        what += f": conversation {name} in {tui_shown(it['folder'])}"
    attach = tui_attach(path, tmux_dir)
    return what + (f"; attach: {attach}" if attach else "")


def leftover_tui(runtimes, tmux_dir):
    out = []
    for base, pattern, what in ((r, "hoplon-tui.", "hoplon-tui's private folder") for r in runtimes):
        try:
            names = sorted(os.listdir(base))
        except OSError:
            continue
        for name in names:
            path = os.path.join(base, name)
            if not name.startswith(pattern) or not os.path.isdir(path) or os.path.islink(path):
                continue
            if os.lstat(path).st_uid != os.getuid():
                continue
            live = socket_live(os.path.join(path, "sock"))
            host = None if live else made_on(path)
            if host and host != os.uname().nodename:      # its socket can only be reached from there
                out.append(leftover("tui", f"{what}, made on {host}: see to it there", path, mtime_age(path), None,
                                    sh("rm", "-rf", "--", path)))
                continue
            out.append(leftover("tui", what + (", in use" if live else ""), path, mtime_age(path),
                                None if live else "no hoplon-tui is listening in it", sh("rm", "-rf", "--", path)))
    try:
        names = sorted(os.listdir(tmux_dir))
    except OSError:
        names = []
    for name in names:
        path = os.path.join(tmux_dir, name)
        if not re.fullmatch(r"hoplon-tui-\d+", name):
            continue
        try:
            if os.lstat(path).st_uid != os.getuid():
                continue
        except OSError:
            continue
        live = socket_live(path)
        what = leftover_tui_server(path, tmux_dir) if live else "hoplon-tui's tmux server"
        out.append(leftover("tui", what, path, mtime_age(path),
                            None if live else "the tmux server is gone; only its socket file is left",
                            sh("rm", "-f", "--", path) if not live else sh("tmux", "-L", name, "kill-server")))
    return out


def owned_home(path):
    """path, if it is a state folder of ours (state_directory), else None: hoplon looks in none it can't trust."""
    try:
        return state_directory(path)
    except HoplonError:
        return None


def skipped_homes():
    """The state folders for work copies and temporary trees that hoplon won't look in, each as {"path", "why"}
    (state_directory's own words), so a listing says what it left out. Never raises."""
    out = []
    for path in (work_home(), scratch_home()):
        try:
            state_directory(path)
        except HoplonError as e:
            out.append({"path": path, "why": str(e)})
    return out


def skipped_lines(skipped):
    return [f"hoplon skipped {show_exact(s['path'])}, so copies there are not listed: {show_exact(s['why'])}"
            for s in skipped]


def leftovers(cfg, extra_projects=()):
    """Everything hoplon made for sandboxes and jobs that is still there: [item], each with what it is, where, its
    size and age, why it is likely stale (or None while in use), and the command that removes it."""
    work, scratch_dir = owned_home(work_home()), owned_home(scratch_home())
    copies = leftover_copies(work) if work else []
    projects, live = [], set()
    try:
        with open(projects_file(), encoding="utf-8") as f:
            known = json.load(f)
        projects = [k for k in known if isinstance(k, str)] if isinstance(known, list) else []
    except (OSError, ValueError):
        pass
    for home in (c["path"] for c in copies):
        try:
            with open(os.path.join(home, "hoplon.json"), encoding="utf-8") as f:
                rec = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and isinstance(rec.get("project"), str):
            if rec["project"] not in projects:
                projects.append(rec["project"])
            if hoplon_alive(rec.get("pid")) and isinstance(rec.get("branch"), str):
                live.add((rec["project"], rec["branch"]))
    projects += [p for p in extra_projects if p and p not in projects]
    tmux_dir = tui_tmux_dir()
    scratch = os.path.realpath(scratch_home())
    scratches = leftover_scratch(scratch_dir) if scratch_dir else []
    projects = [p for p in projects if not os.path.realpath(p).startswith(scratch + os.sep)]   # listed as one, below
    items = (leftover_fixtures(cfg.fixtures_dir) + copies + scratches
             + leftover_branches(projects, live) + leftover_containers()
             + leftover_temp(tempfile.gettempdir()) + leftover_tui(tui_dirs(), tmux_dir))
    seen, out = set(), []
    for it in items:
        if it["id"] not in seen:
            seen.add(it["id"])
            out.append(it)
    return out


def remove_leftover(it):
    """Remove one stale, safe leftover; the error text, or None."""
    kind, path = it["kind"], it["path"]
    try:
        if kind == "branch":
            top, branch = path.rsplit("#", 1)
            run_git(["branch", "-d", "--", branch], top)
        elif kind == "container":
            r = subprocess.run(["podman", "rm", "-f", path.split(":", 1)[1]], capture_output=True, text=True,
                               timeout=30)
            if r.returncode != 0:
                return one_line(r.stderr.strip() or f"podman exited {r.returncode}")[0]
        elif os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
            if kind == "fixtures":
                meta = path + ".json"
                if os.path.exists(meta):
                    os.unlink(meta)
                try:
                    os.rmdir(os.path.dirname(path))
                except OSError:
                    pass
        elif os.path.lexists(path):
            os.unlink(path)
    except (OSError, subprocess.SubprocessError, HoplonError) as e:
        return str(e)
    return None


def clean_leftovers(cfg, ids, audit, source, extra_projects=()):
    """Remove the listed leftovers that are still stale and safe when looked at again now."""
    want = set(ids)
    removed, failed, skipped = [], [], []
    for it in leftovers(cfg, extra_projects):
        if it["id"] not in want:
            continue
        want.discard(it["id"])
        if not it["safe"]:
            skipped.append({"id": it["id"], "why": "in use" if not it["stale"] else "it needs a look first"})
            continue
        err = remove_leftover(it)
        (failed.append({"id": it["id"], "error": err}) if err else removed.append(it["id"]))
        audit.log("leftover_removed" if not err else "leftover_failed", kind=it["kind"], path=it["path"],
                  source=source, **({"error": err} if err else {}))
    skipped += [{"id": i, "why": "already gone"} for i in sorted(want)]
    return {"removed": removed, "failed": failed, "skipped": skipped}


def kept_name(project, branch):
    """A branch name for the work saved from a copy that doesn't clobber anything: BRANCH-kept, else BRANCH-kept-2, and
    so on, the first that has no branch of that name, nor one below it, nor one it would sit below."""
    n = 1
    while True:
        name = f"{branch}-kept" + (f"-{n}" if n > 1 else "")
        if run_git(["check-ref-format", f"refs/heads/{name}"], project, ok=(0, 1))[0]:
            raise HoplonError(f"{branch} is not a branch name git accepts with -kept after it", EXIT_USAGE, "work")
        taken = run_git(["for-each-ref", "--format=%(refname)", f"refs/heads/{name}", f"refs/heads/{name}/"],
                        project)[1].strip()
        under = any(run_git(["show-ref", "--verify", "-q", f"refs/heads/{p}"], project, ok=(0, 1))[0] == 0
                    for p in [name.rsplit("/", i)[0] for i in range(1, name.count("/") + 1)])
        if not taken and not under:
            return name
        n += 1


def save_leftover(it):
    """Save the work in one stale work copy to a new branch in its project: what was changed and never committed is
    committed in the copy first (as hoplon, saying so), then the copy's last commit is fetched into BRANCH-kept (or the
    next free name), which no existing branch is replaced by. A copy whose commits a branch already has gets no new
    branch. Returns {"branch", "new", "committed"}; raises HoplonError. Once it returns, the copy holds nothing a
    branch in the project doesn't, so it is marked safe to remove."""
    if it["kind"] != "work":
        raise HoplonError("only a work session's copy is saved to a branch; a temporary tree is looked at and copied "
                          "back by you", EXIT_USAGE, "work")
    home = it["path"]
    try:
        with open(os.path.join(home, "hoplon.json"), encoding="utf-8") as f:
            rec = json.load(f)
    except (OSError, ValueError):
        raise HoplonError("no record says which project and branch this copy is for", EXIT_USAGE, "work") from None
    project, branch, pid = rec.get("project"), rec.get("branch"), rec.get("pid")
    if not (isinstance(project, str) and isinstance(branch, str) and isinstance(pid, int)):
        raise HoplonError("no record says which project and branch this copy is for", EXIT_USAGE, "work")
    if hoplon_alive(pid):
        raise HoplonError(f"its hoplon (pid {pid}) is running: it is in use", EXIT_USAGE, "work")
    if not os.path.isdir(project) or repo_top(project) != os.path.realpath(project):
        raise HoplonError(f"{project} is not a git repository any more, so there is no branch to put the work on",
                          EXIT_USAGE, "work")
    for part in ("tree", "git"):        # what the commit and the fetch below run in: ours, and not redirected
        try:
            st = os.lstat(os.path.join(home, part))
        except OSError:
            raise HoplonError(f"the copy has no {part} folder to save from", EXIT_USAGE, "work") from None
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            raise HoplonError(f"{os.path.join(home, part)} is not a folder of yours (a symlink, or made by another "
                              "user), so hoplon won't commit or fetch from it", EXIT_USAGE, "work")
    listed = recorded_list(rec)         # (rules, sub); (None, None) with no list; False when it can't be read
    if listed and listed[0] is None:
        listed = None
    copy = Copy(project, home, branch, None, listed[1] if listed else ".")
    committed, left_out = False, []
    pending = copy_pending(home)
    if pending is None:
        raise HoplonError("hoplon can't tell what is in the copy", EXIT_USAGE, "work")
    if pending and listed is False:
        raise HoplonError("the list this writing sub-agent was held to can't be read, so hoplon won't commit what it "
                          f"left uncommitted: look in {os.path.join(home, 'tree')} and keep what you want yourself "
                          "(its commits: " + sh("git", "-C", project, "fetch", os.path.join(home, "git"),
                                                "HEAD:refs/heads/" + branch + "-kept") + ")", EXIT_USAGE, "work")
    if pending:
        who = by_whom(*made_by(rec)).lstrip(", ")
        message = ("Unfinished work, saved after hoplon ended" + (f" ({who})" if who else "")
                   + "\n\nThis was in the copy's files when its hoplon ended, never committed.")
        if listed:          # a writing sub-agent: only what its list marks w, as while it ran
            copy.listed = WriteList(listed[0])
            _, left_out = copy.commit_listed(message)
        else:
            copy.commit(message)
        committed = True
    head = copy.head()
    _, have = copy_heads(home, rec)
    if have:
        return {"branch": None, "new": False, "committed": committed, "head": head, "left_out": left_out}
    name = kept_name(project, branch)
    with signals_held():
        run_git(["fetch", "-q", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
                 "--no-auto-maintenance", "--", os.path.join(home, "git"), f"{head}:refs/heads/{name}"], project)
    return {"branch": name, "new": True, "committed": committed, "head": head, "left_out": left_out}


def save_leftovers(cfg, ids, audit, source, extra_projects=()):
    """Save the work in the listed stale copies, each to a branch of its project (save_leftover), and log each."""
    want = set(ids)
    saved, failed, skipped = [], [], []
    for it in leftovers(cfg, extra_projects):
        if it["id"] not in want:
            continue
        want.discard(it["id"])
        if not it["stale"]:
            skipped.append({"id": it["id"], "why": "in use"})
        elif it["kind"] != "work":
            skipped.append({"id": it["id"], "why": "hoplon never copies a temporary tree's files back on its own: "
                                                   + it["note"]})
        elif it.get("saveable") is False and it["safe"]:
            skipped.append({"id": it["id"], "why": "its work is already on a branch"})
        else:
            try:
                got = save_leftover(it)
            except HoplonError as e:
                failed.append({"id": it["id"], "error": str(e)})
                audit.log("leftover_failed", kind=it["kind"], path=it["path"], source=source, action="save",
                          error=str(e))
                continue
            saved.append(dict(got, id=it["id"], path=it["path"]))
            audit.log("leftover_saved", kind=it["kind"], path=it["path"], source=source, agent=it.get("made_by"),
                      project=it.get("project"), from_branch=it.get("branch"), branch=got["branch"], head=got["head"],
                      committed=got["committed"], left_out=got["left_out"][:50], left_out_count=len(got["left_out"]))
    skipped += [{"id": i, "why": "already gone"} for i in sorted(want)]
    return {"saved": saved, "failed": failed, "skipped": skipped}


def crash_leftovers():
    """The work session copies and temporary trees whose hoplon is gone, as hoplon finds them at start: [item], the
    ones with a record only (one without may be mid-way through being made by another hoplon). Never one in use."""
    work, scratch = owned_home(work_home()), owned_home(scratch_home())
    found = (leftover_copies(work) if work else []) + (leftover_scratch(scratch) if scratch else [])
    return [i for i in found if i["stale"] and i["owner"]]


def crash_lines(items):
    """What hoplon says at start about copies a hoplon that is gone left: how many, whose, made by which agent, and
    whether each holds work its branch lacks. Numbered, so the answer can pick some."""
    n = len(items)
    lines = [f"hoplon found {n} cop{'ies' if n != 1 else 'y'} left by a hoplon that is no longer running "
             "(it ended or was killed):"]
    for i, it in enumerate(items, 1):
        facts = ", ".join(x for x in (human_bytes(it["bytes"]), human_age(it["age"]) and human_age(it["age"]) + " old")
                          if x)
        lines.append(f"  {i}) {show_exact(it['what'])}" + (f"  [{facts}]" if facts else ""))
        lines.append(f"      {show_exact(it['holds'])}; at {show_exact(it['path'])}")
        if it["kind"] == "scratch":
            tree = os.path.join(it["path"], "tree")
            lines.append("      look with " + show_exact(sh("git", "-C", tree, "log", "--all", "--stat"))
                         + "; hoplon never copies its files back on its own")
    return lines


def human_age(s):
    if s is None:
        return ""
    for size, unit in ((86400, "d"), (3600, "h"), (60, "min")):
        if s >= size:
            return f"{s // size:.0f} {unit}"
    return f"{s:.0f} s"


def leftover_item_lines(it, lines):
    facts = ", ".join(x for x in (human_bytes(it["bytes"]), human_age(it["age"]) and human_age(it["age"]) + " old")
                      if x)
    lines.append(f"  {'✗' if it['stale'] else '·'} {show_exact(it['what'])}" + (f"  [{facts}]" if facts else ""))
    lines.append(f"      {show_exact(it['path'])}")
    if it["stale"]:
        lines.append(f"      likely stale: {show_exact(it['stale'])}")
    if it["note"]:
        lines.append(f"      ! {show_exact(it['note'])}")
    if it["remove"] and it["stale"]:
        lines.append(f"      remove: {show_exact(it['remove'])}")


def leftover_lines(items, clean_hint, save_hint=None):
    if not items:
        return ["Nothing left over: no samples folders, work copies, hoplon/work-N branches, sandbox containers, "
                "temp files or hoplon-tui folders."]
    stale = [i for i in items if i["stale"]]
    lines = [f"Left over: {len(items)} ({len(stale)} likely stale)"]
    groups = {}
    for it in items:            # many alike (old tmux sockets, say) are one entry, with one command for all
        key = (it["kind"], it["what"], it["stale"], it["note"]) if it["stale"] and it["safe"] else it["id"]
        groups.setdefault(key, []).append(it)
    for group in groups.values():
        if len(group) > 3:
            it = group[0]
            ages = [g["age"] for g in group if g["age"] is not None]
            span = f"{human_age(min(ages))}–{human_age(max(ages))} old" if ages else ""
            lines.append(f"  ✗ {len(group)} × {show_exact(it['what'])}" + (f"  [{span}]" if span else ""))
            lines += [f"      {show_exact(g['path'])}" for g in group]
            lines.append(f"      likely stale: {show_exact(it['stale'])}")
            words = shlex.split(it["remove"])
            cut = words.index("--") + 1 if "--" in words else len(words) - 1
            tail = [w for g in group for w in shlex.split(g["remove"])[cut:]]
            lines.append(f"      remove: {show_exact(sh(*words[:cut], *tail))}")
            continue
        for it in group:
            leftover_item_lines(it, lines)
    saveable = [i for i in stale if i.get("saveable")]
    if saveable and save_hint:
        n = len(saveable)
        lines.append(f"{save_hint} saves the work of {n} cop{'y' if n == 1 else 'ies'} to new branches (NAME-kept), "
                     f"after asking; then {'it' if n == 1 else 'they'} can be removed safely.")
    safe = [i for i in stale if i["safe"]]
    if safe:
        lines.append(f"{clean_hint} removes the {len(safe)} stale one{'s' if len(safe) != 1 else ''} it can remove "
                     "safely, after asking." + (f" {len(stale) - len(safe)} need a look first (marked !)."
                                                if len(stale) > len(safe) else ""))
    elif stale:
        lines.append("Each stale one needs a look first (marked !): use its remove command when you are sure.")
    return lines


def git_top_here():
    try:
        rc, out = run_git(["rev-parse", "--show-toplevel"], os.getcwd(), ok=(0, 128))
        return os.path.realpath(out.strip()) if rc == 0 and out.strip() else None
    except HoplonError:
        return None


def leftovers_command(cfg, args):
    items = leftovers(cfg, [git_top_here()])
    if args.leftovers and args.json:
        print(json.dumps({"type": "leftovers", "items": items, "unsafe_homes": skipped_homes()}))
        return EXIT_OK
    if args.json:
        raise HoplonError("--clean-stale asks first, so not with --json: wrappers send the leftovers message",
                          EXIT_USAGE)
    print("\n".join(skipped_lines(skipped_homes()) + leftover_lines(items, "hoplon --clean-stale")))
    if not args.clean_stale:
        return EXIT_OK
    safe = [i for i in items if i["safe"]]
    if not safe:
        print("Nothing to remove safely.")
        return EXIT_OK
    if not sys.stdin.isatty():
        raise HoplonError("--clean-stale needs a terminal: it asks before removing anything", EXIT_USAGE)
    if not ask_yes(f"Remove the {len(safe)} stale one{'s' if len(safe) != 1 else ''} marked ✗ (not those marked !)?"):
        print("Nothing removed.")
        return EXIT_OK
    done = clean_leftovers(cfg, [i["id"] for i in safe], cfg.audit, "--clean-stale", [git_top_here()])
    print(f"Removed {len(done['removed'])}." + "".join(f"\n  couldn't remove {f['id']}: {show_exact(f['error'])}"
                                                    for f in done["failed"]))
    return EXIT_OK if not done["failed"] else EXIT_ERROR
