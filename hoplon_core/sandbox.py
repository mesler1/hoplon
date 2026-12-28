# hoplon_core/sandbox.py: the model's sandbox and work sessions (a handler: the run request).
#
# Sandbox runs a command offline in podman (or the host-OS sandbox), on Copy: a throwaway copy of the project.
# Work is a work session's private repository and its branch in yours. Fixtures are the files a sandbox may read.
# Also run_in_shell (the REPL's :run, once the user has confirmed it) and coding_refusal.
#
# Uses: base, files, tools

# --------------------------------------------------------------------------
# Sandbox runner: commands the model runs itself, in a container, on a throwaway copy of the project

SANDBOX_KEYS = {"engine", "image", "network", "timeout", "memory", "pids", "modules", "same_path"}
WORK_KEYS = {"test", "steps_per_item", "time_limit", "planner", "start", "writable", "data", "leave_out"}
WORK_STARTS = ("temporary",)        # what "start" may be: the work sessions hoplon has today (a private snapshot)
WORK_PATHS_MAX = 200                # paths in one of the lists a profile's "work" holds
WORK_STEPS = 20                # model steps one plan item may take in a work session, by default
WORK_STEPS_MAX = 500
WORK_STEPS_WARN = 5            # the model is told how many steps are left once this few (or a quarter) remain
WORK_TIME = 7200               # seconds a work session may run unattended, by default
WORK_TIME_MAX = 86400
WORK_CLEAR_FRACTION = 0.4      # a work session drops old file contents and output once its context is this full
WORK_CLEAR_AGAIN = 0.1         # ... and again only after it has grown by this much more (keeps the prompt cacheable)
WORK_KEEP_OUTPUTS = 4          # tool results kept in full when it does
WORK_NOTES_MAX = 2000          # characters of handoff notes kept per finished item
WORK_CHECK_MAX = 500           # characters of an approved per-item check command
WORK_PLAN_NOTES_MAX = 2000     # characters of the planner's notes for one plan item
COMMIT_TITLE = 64              # characters of a work commit's title, after "N. "
SANDBOX_TIMEOUT = 300          # seconds a sandboxed command may run before it is killed
LIVE_TIMEOUT = 300             # seconds a live command (outside the sandbox) may run: live_timeout, 0 for no limit
LIVE_TIMEOUT_MAX = 86400
SANDBOX_TMP = "1g"             # size of the sandbox's /tmp, which is also its HOME
SANDBOX_MEMORY = "4g"
SANDBOX_PIDS = 1024
SANDBOX_MASKS = 500            # files and directories one run may hide; more refuses the run
MASK_NOTE_NAMES = 10           # hidden paths a run's note names, before "and N more"
SANDBOX_SCAN = 50000           # entries checked for secrets; a larger project refuses the run
APPTAINER_COPY_CAP = 512 * 1024 * 1024   # max bytes copied into Apptainer's throwaway /work directory
RUN_OUTPUT_INTERVAL = 0.1      # seconds between live run_output chunks (at most ~10 events/s)
RUN_OUTPUT_LINE_CAP = 8192     # flush an unusually long single line without a newline at this many bytes
# A virtual environment (a directory with a pyvenv.cfg) is scanned too, except for the parts that hold installed
# packages: a pyvenv.cfg written beside a secret can't hide it from the scan, only what is in these.
VENV_PARTS = {"lib", "lib64", "Lib", "include", "Include", "bin", "Scripts", "share"}
SCAN_SKIP = {"node_modules", "__pycache__", ".tox", ".nox", ".mypy_cache", ".pytest_cache", ".ruff_cache"}
# With no image, a run uses this host's OS: an empty root holding only mount points, with these mounted read-only
# from the host, and the top-level links (/bin -> usr/bin and the like) as the host has them.
HOST_RO = ("/usr", "/etc")
HOST_LINKS = ("/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32")
HOST_OS = "this host's OS (/usr and /etc, read-only)"
REMOTE_IMAGE_SCHEMES = ("docker://", "library://", "oras://", "shub://", "http://", "https://")
# Environment-module detection (#108): search-path variables, package leaf subdirectories (longest first),
# and variables that must never be forwarded from the host into a sandboxed run.
MODULE_PATH_VARS = ("PATH", "LD_LIBRARY_PATH", "LIBRARY_PATH", "CPATH", "C_INCLUDE_PATH",
                    "CPLUS_INCLUDE_PATH", "PKG_CONFIG_PATH", "CMAKE_PREFIX_PATH", "MANPATH")
MODULE_LEAVES = ("lib64/pkgconfig", "lib/pkgconfig", "libdata/pkgconfig", "share/pkgconfig",
                 "share/man", "share/info", "sbin", "bin", "lib64", "lib32", "libexec", "lib", "include", "man")
MODULE_REFUSED_ENV = {"HOME", "XDG_CONFIG_HOME", "HOPLON_SANDBOX", "HOPLON_CMD", "HOPLON_GUARD",
                      "HOPLON_WHERE", "PATH", "PYTHONPATH", "PWD", "OLDPWD", "_", "HOPLON_MODULE_ROOTS"}
SANDBOX_OWN_DIRS = ("/proc", "/sys", "/dev", "/run", "/tmp", "/var/tmp", "/work", "/fixtures", "/usr", "/etc")
SANDBOX_NEVER_UNDER = ("/proc", "/sys", "/dev", "/run")
SAME_PATH_UNDER_FORBIDDEN = ("/proc", "/sys", "/dev", "/run", "/usr", "/etc", "/fixtures") + HOST_LINKS


def _path_inside(path, parent):
    """True when path equals parent or is a subdirectory/file under parent."""
    p = parent.rstrip("/") or "/"
    return path == p or (p == "/" and path.startswith("/")) or path.startswith(p + "/")


def _is_top_level(path):
    """True for '/' or a single top-level directory such as '/opt' or '/tmp'."""
    parts = [x for x in path.split("/") if x]
    return len(parts) <= 1


def _module_package_dir(path):
    """Strip a well-known package leaf (bin, lib64, share/man, ...) from path; refuse '/' or single top-level."""
    for leaf in MODULE_LEAVES:
        if path.endswith("/" + leaf):
            cand = path[:-(len(leaf) + 1)]
            if cand and not _is_top_level(cand):
                return cand
            return path
    return path


def _module_dir_problem(raw, home_real, work_target, allow_top=False):
    """Validate a candidate read-only module tree; returns (realpath, None) or (raw, reason)."""
    if not isinstance(raw, str) or not raw.startswith("/") or any(c in " \t\r\n,:" or ord(c) < 32 for c in raw):
        return raw, "not an absolute path (or contains whitespace, ':' or ',')"
    if not os.path.isdir(raw):
        return raw, "not an existing directory"
    real = os.path.realpath(raw)
    if not real.startswith("/") or any(c in " \t\r\n,:" or ord(c) < 32 for c in real):
        return real, "resolves to a path with whitespace, ':' or ','"
    if real == "/" or (not allow_top and _is_top_level(real)):
        return real, "too broad (top-level directory)"
    if _path_inside(home_real, real) or _path_inside(real, home_real):
        return real, "is, contains, or is inside your home directory"
    own = set(SANDBOX_OWN_DIRS) | ({work_target} if work_target else set())
    for d in own:
        if _path_inside(d, real):
            return real, f"would cover the sandbox's own {d}"
    for d in SANDBOX_NEVER_UNDER:
        if _path_inside(real, d):
            return real, f"is under {d}, which is never mounted from the host"
    if work_target and _path_inside(real, work_target):
        return real, f"is inside the project path {work_target}"
    try:
        st = os.lstat(real)
    except OSError as e:
        return real, f"cannot stat: {e.strerror or e}"
    if not stat.S_ISDIR(st.st_mode):
        return real, "not a directory"
    if st.st_mode & 0o002:
        return real, "writable by other users"
    return real, None


def detect_modules(environ=None, work_target="/work"):
    """Detect loaded environment modules (Lmod, Environment Modules, EasyBuild) and HOPLON_MODULE_ROOTS from environ.
    Returns {"mounts": [ro_dirs], "env": {var: value}, "skipped": [(path, reason)]}. Never mounts $HOME, /proc,
    /sys, /dev, /run, world-writable directories, or paths covering sandbox-owned mountpoints."""
    env_in = os.environ if environ is None else environ
    home_real = os.path.realpath(env_in.get("HOME") or os.path.expanduser("~") or "/nonexistent")
    mounts, seen, skipped = [], set(), []

    def covered(p):
        return any(_path_inside(p, m) for m in mounts)

    def add_mount(cand, allow_top=False, record_skip=True):
        real, why = _module_dir_problem(cand, home_real, work_target, allow_top=allow_top)
        if why:
            if record_skip:
                skipped.append((real, why))
            return False
        if real not in seen and not covered(real):
            seen.add(real)
            mounts.append(real)
        return True

    # 1. Explicit whole trees from HOPLON_MODULE_ROOTS
    for r in (env_in.get("HOPLON_MODULE_ROOTS") or "").split(":"):
        if not r:
            continue
        if not r.startswith("/") or not os.path.isdir(r):
            continue
        add_mount(r, allow_top=True, record_skip=True)

    # 2. Package directories inferred from search-path variables
    for var in MODULE_PATH_VARS:
        val = env_in.get(var)
        if not val:
            continue
        for entry in val.split(":"):
            if not entry.startswith("/") or not os.path.exists(entry):
                continue
            rp = os.path.realpath(entry)
            if _path_inside(rp, "/usr") or _path_inside(rp, "/etc") or _path_inside(rp, home_real):
                continue
            if covered(rp):
                continue
            pkg = _module_package_dir(rp)
            if _is_top_level(pkg):
                continue
            add_mount(pkg, allow_top=False, record_skip=True)

    # 3. Filtered search-path values (only entries covered by /usr, /etc, or mounted module trees)
    def in_sandbox(rp):
        return _path_inside(rp, "/usr") or _path_inside(rp, "/etc") or covered(rp)

    env_out = {}
    for var in MODULE_PATH_VARS:
        val = env_in.get(var)
        if not val:
            continue
        kept, kept_seen = [], set()
        for entry in val.split(":"):
            if not entry.startswith("/") or any(ord(c) < 32 for c in entry) or not os.path.exists(entry):
                continue
            rp = os.path.realpath(entry)
            if not in_sandbox(rp):
                continue
            if entry not in kept_seen:
                kept_seen.add(entry)
                kept.append(entry)
        if var == "PATH":
            for base in ("/usr/local/bin", "/usr/bin", "/bin"):
                if os.path.isdir(base) and base not in kept_seen:
                    kept_seen.add(base)
                    kept.append(base)
        if kept:
            env_out[var] = ":".join(kept)

    # 4. Extra exported variables whose whole value is a single path inside a mounted module tree
    for name in sorted(env_in):
        if (not ENV_NAME_RE.fullmatch(name) or name in MODULE_REFUSED_ENV or name in MODULE_PATH_VARS
                or name.startswith(("LD_", "APPTAINERENV_", "SINGULARITYENV_"))):
            continue
        val = env_in.get(name, "")
        if (not isinstance(val, str) or not val.startswith("/") or ":" in val
                or any(ord(c) < 32 for c in val) or not os.path.exists(val)):
            continue
        rp = os.path.realpath(val)
        if covered(rp):
            env_out[name] = val

    return {"mounts": mounts, "env": env_out, "skipped": skipped}


def host_root(parent, engine="podman", work_dir="/work", extra_dirs=()):
    """Make an empty root for a run on this host's OS in parent; returns (root, the mount flags that populate it)."""
    root = os.path.join(parent, "root")
    for d in ("proc", "sys", "dev", "run", "tmp", "var/tmp", "work", "fixtures") + tuple(p.lstrip("/") for p in HOST_RO):
        os.makedirs(os.path.join(root, d), exist_ok=True)
    flag = "--bind" if engine == "apptainer" else "--volume"
    flags = [f"{flag}={d}:{d}:ro" for d in HOST_RO]
    for d in HOST_LINKS:
        if os.path.islink(d):
            os.symlink(os.readlink(d), root + d)
        elif os.path.isdir(d):
            os.makedirs(root + d, exist_ok=True)
            flags.append(f"{flag}={d}:{d}:ro")
    for d in (work_dir, *extra_dirs):
        if not d or d == "/work" or d in HOST_RO or d in HOST_LINKS:
            continue
        os.makedirs(os.path.join(root, d.lstrip("/")), exist_ok=True)
    return root, flags


def _copy_throwaway(src, dst, skip_files, skip_dirs, cap=None):
    """Make a private throwaway copy of src at dst for Apptainer (which has no overlay bind mount).
    Never follows symlinks; secret files become empty 0-byte files and secret dirs become empty 0500 dirs so
    secret bytes are never copied into the throwaway tree (in addition to bind-mounting /dev/null and empty dirs)."""
    cap = APPTAINER_COPY_CAP if cap is None else cap
    os.makedirs(dst, mode=0o700, exist_ok=True)
    os.chmod(dst, 0o700)
    total = 0
    for top, dirs, files in os.walk(src, followlinks=False):
        rel_top = os.path.relpath(top, src)
        rel_top = "" if rel_top == "." else rel_top
        dst_top = os.path.join(dst, rel_top) if rel_top else dst
        os.makedirs(dst_top, exist_ok=True)
        kept_dirs = []
        for d in sorted(dirs):
            rel = f"{rel_top}/{d}" if rel_top else d
            s_path = os.path.join(top, d)
            d_path = os.path.join(dst_top, d)
            if os.path.islink(s_path):
                os.symlink(os.readlink(s_path), d_path)
                continue
            if rel in skip_dirs:
                os.makedirs(d_path, mode=0o500, exist_ok=True)
                continue
            kept_dirs.append(d)
        dirs[:] = kept_dirs
        for name in sorted(files):
            rel = f"{rel_top}/{name}" if rel_top else name
            s_path = os.path.join(top, name)
            d_path = os.path.join(dst_top, name)
            try:
                st = os.lstat(s_path)
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode):
                os.symlink(os.readlink(s_path), d_path)
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            if rel in skip_files:
                with open(d_path, "wb"):
                    pass
                os.chmod(d_path, 0o400)
                continue
            total += st.st_size
            if total > cap:
                raise HoplonError(f"the project is larger than {cap // (1024 * 1024)} MB, too large for an "
                                  "apptainer throwaway copy", kind="sandbox")
            shutil.copy2(s_path, d_path, follow_symlinks=False)


def _rmtree_force(path):
    """Remove a scratch directory even if a sandboxed command left read-only files or directories inside it."""
    if not os.path.exists(path):
        return
    for top, dirs, _ in os.walk(path):
        for d in dirs:
            p = os.path.join(top, d)
            if not os.path.islink(p):
                try:
                    os.chmod(p, 0o700)
                except OSError:
                    pass
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    shutil.rmtree(path, ignore_errors=True)


def _looks_apptainer_image(image):
    """True for image values that name a local Apptainer .sif file or path rather than an OCI image reference."""
    return bool(image and (image.startswith(("/", "~")) or image.endswith(".sif")))


def _split_guard(out, guard):
    """Check whether _GUARD printed its per-run token; returns (started, command_output, failed_path)."""
    if out.startswith(guard + "\n"):
        return True, out[len(guard) + 1:], None
    marker = "\n" + guard + "\n"
    if marker in out:
        return True, out.split(marker, 1)[1], None
    prefix = guard + " "
    for line in out.splitlines():
        if line.startswith(prefix):
            return False, out, line[len(prefix):].strip()
    return False, out, None


def box_name(conf):
    """What a sandbox's runs use: its image, or this host's OS."""
    return conf["image"] or HOST_OS


_GUARD_EXIT = 97
# Runs first inside the container: every hidden path must really be empty, or the command doesn't run.
# Prints the per-run guard token on its own line right before unsetting it and exec'ing the command, so Sandbox.run
# can distinguish container runtime failures (before the container starts) from anything the command itself prints.
_GUARD = ('for p in "$@"; do if [ -d "$p" ]; then [ -z "$(ls -A "$p")" ] || { echo "$HOPLON_GUARD $p"; exit 97; }; '
          'elif [ -s "$p" ]; then echo "$HOPLON_GUARD $p"; exit 97; fi; done; '
          'printf "%s\\n" "$HOPLON_GUARD"; HOME=/tmp; export HOME; c=$HOPLON_CMD; '
          'unset HOPLON_CMD HOPLON_GUARD; m=$(umask); umask 077; f=/tmp/.hoplon-command-$$; '
          'printf "%s\\n" "$c" > "$f" || exit 96; umask "$m"; unset c m; exec /bin/sh "$f"')
# The command reaches the container in an environment variable, never on podman's command line, and runs from a
# file in the container's own /tmp, never as `sh -c COMMAND`: a process's command line is readable by every user on
# the host (rootless containers' processes are host processes), its environment only by the user who owns it.
# Same hidden-path guard for a user-started interactive shell (:sandbox shell / /sandbox shell / --sandbox-shell).
_SHELL_GUARD = ('for p in "$@"; do if [ -d "$p" ]; then [ -z "$(ls -A "$p")" ] || { echo "hoplon: refused: $p was not hidden" >&2; exit 97; }; '
                'elif [ -s "$p" ]; then echo "hoplon: refused: $p was not hidden" >&2; exit 97; fi; done; '
                'HOME=/tmp; HISTFILE=/tmp/.sh_history; export HOME HISTFILE; '
                'unset HOPLON_CMD HOPLON_GUARD; '
                'if [ -x /bin/bash ]; then PS1="[sandbox] \\w\\$ " exec /bin/bash --noprofile --norc -i; '
                'else PS1="[sandbox] $ " exec /bin/sh -i; fi')


def _safe_term(environ=None):
    """Sanitized TERM for interactive sandbox shells, or None."""
    term = (os.environ if environ is None else environ).get("TERM", "")
    return term if re.fullmatch(r"[A-Za-z0-9_.+-]{1,64}", term) else None


FIXTURES_FILES = 200            # files one samples folder may hold
FIXTURES_BYTES = 64 * 1024 * 1024
FIXTURES_ASK = ("Use these samples for this job? Test output may send their contents to the model endpoint.")


class Fixtures:
    """Real samples for the model's runs: a private folder per project and job, outside the project, so neither git,
    the work session's copy nor the model's file tools reach it. The user fills it; nothing is used until they approve
    exactly what is there, after the secret checks. Approved, it is mounted read-only at /fixtures in each sandboxed
    run, and checked before each one: if anything changed, the approval is gone. The approval lasts this process only;
    the folder lasts until /fixtures clear, or the end of a work session that used it."""

    def __init__(self, root, project, job):
        self.root, self.project = root, os.path.realpath(project)
        base = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(self.project) or "root")[:40]
        self.group = os.path.join(root, f"{base}-{hashlib.sha256(self.project.encode()).hexdigest()[:8]}")
        self.job = re.sub(r"[^A-Za-z0-9._-]", "_", job)[:80]
        self.dir = os.path.join(self.group, self.job)
        self.approved = None          # the digest the user approved, this process only
        self.used_in_work = False

    def _contained(self, require=False):
        g = os.path.realpath(self.group)
        ok = self.job not in ("", ".", "..") and os.path.realpath(self.dir).startswith(g + os.sep)
        if require and not ok:
            raise HoplonError(f"bad samples folder name '{self.job}'", EXIT_USAGE, "fixtures")
        return ok

    def problem(self):
        """Why the root can't hold samples, or None."""
        if not self._contained():
            return f"bad samples folder name '{self.job}'"
        real, home = os.path.realpath(self.root), os.path.realpath(os.path.expanduser("~"))
        if real == home or home.startswith(real + os.sep):
            return f"fixtures_dir {self.root} is or holds your home directory"
        if real == self.project or real.startswith(self.project + os.sep):
            return f"fixtures_dir {self.root} is inside this project, where git and the model's file tools reach it"
        if any(c in self.dir for c in ":,"):
            return "the samples folder's path contains ':' or ',', which the sandbox can't mount"
        return None

    def ensure(self):
        if problem := self.problem():
            raise HoplonError(problem, EXIT_USAGE, "fixtures")
        for d in (self.root, self.group, self.dir):
            ensure_dir(d)
            os.chmod(d, 0o700)
        state_directory(self.dir)
        meta = os.path.join(self.group, self.job + ".json")
        if not os.path.exists(meta):
            write_private(meta, json.dumps({"project": self.project, "job": self.job, "created": now(),
                                            "pid": os.getpid()}) + "\n")
        return self.dir

    def scan(self, values=()):
        """What the folder holds: [{name, size, sha256, flag}], flag saying why a file can't be used, or None."""
        self._contained(True)
        out, total = [], 0
        if not os.path.isdir(self.dir):
            return out
        for top, dirs, files in os.walk(self.dir):
            dirs.sort()
            for d in list(dirs):
                if os.path.islink(os.path.join(top, d)):
                    dirs.remove(d)
                    out.append({"name": os.path.relpath(os.path.join(top, d), self.dir), "size": 0, "sha256": "",
                                "flag": "a symbolic link"})
            for f in sorted(files):
                path = os.path.join(top, f)
                rel = os.path.relpath(path, self.dir)
                row = {"name": rel, "size": 0, "sha256": "", "flag": None}
                out.append(row)
                if len(out) > FIXTURES_FILES:
                    raise HoplonError(f"the samples folder has more than {FIXTURES_FILES} files", EXIT_USAGE, "fixtures")
                if not is_plain_file(path):
                    row["flag"] = "not a regular file"
                    continue
                with open(path, "rb") as fh:
                    data = fh.read(FIXTURES_BYTES + 1)
                total += len(data)
                if total > FIXTURES_BYTES:
                    raise HoplonError(f"the samples come to more than {FIXTURES_BYTES // 2**20} MB", EXIT_USAGE, "fixtures")
                row["size"], row["sha256"] = len(data), hashlib.sha256(data).hexdigest()
                text = data.decode("utf-8", "replace")
                counts = redact(text, values)[1]
                if secret_name(f):
                    row["flag"] = "its name looks like a secret's"
                elif counts:
                    row["flag"] = f"it looks like it holds a secret ({redaction_note(counts)})"
                elif any(c in rel for c in ":,"):
                    row["flag"] = "its name contains ':' or ','"
        return out

    @staticmethod
    def digest(rows):
        return hashlib.sha256(json.dumps([[r["name"], r["size"], r["sha256"]] for r in rows]).encode()).hexdigest()

    def add(self, paths, cwd):
        """Copy files into the folder, each under its own name. Returns the names."""
        self.ensure()
        names = []
        for p in paths:
            src = os.path.join(cwd, os.path.expanduser(p))
            if not is_plain_file(src):
                raise HoplonError(f"{p}: not a regular file (only files can be added; links are refused)", EXIT_USAGE,
                                  "fixtures")
            name = os.path.basename(src)
            dst = os.path.join(self.dir, name)
            if os.path.islink(dst):
                os.unlink(dst)
            shutil.copyfile(src, dst, follow_symlinks=False)
            os.chmod(dst, 0o600)
            names.append(name)
        self.approved = None if names else self.approved
        return names

    def approve(self, digest, values=()):
        rows = self.scan(values)
        if not rows:
            raise HoplonError("the samples folder is empty: add files first", EXIT_USAGE, "fixtures")
        bad = [r for r in rows if r["flag"]]
        if bad:
            raise HoplonError(f"{bad[0]['name']} can't be used: {bad[0]['flag']}. Scrub or replace it, or remove it "
                              "from the folder", EXIT_USAGE, "fixtures")
        if digest != self.digest(rows):
            raise HoplonError("the samples changed since they were listed: look again before approving", EXIT_USAGE,
                              "fixtures")
        self.approved = digest
        return rows

    def mount(self, values=()):
        """The folder to mount for a run, after checking it is what the user approved; None if nothing is approved.
        Raises HoplonError (and forgets the approval) if it changed."""
        self._contained(True)
        if not self.approved:
            return None
        rows = self.scan(values)
        if self.digest(rows) != self.approved or any(r["flag"] for r in rows):
            self.approved = None
            raise HoplonError("the samples changed since you approved them, so the run was not started: approve them "
                              "again with /fixtures use", EXIT_USAGE, "fixtures")
        return self.dir

    def clear(self):
        self._contained(True)
        self.approved = None
        if os.path.isdir(self.dir):
            shutil.rmtree(self.dir)
        meta = os.path.join(self.group, self.job + ".json")
        if os.path.exists(meta):
            os.unlink(meta)
        try:
            os.rmdir(self.group)
        except OSError:
            pass


def parse_sandbox(data, path):
    """A profile's "sandbox" object, checked. Without an image, runs use this host's OS (HOST_RO); with one, the
    project's tools and dependencies have to be in it already, since runs are offline."""
    if not isinstance(data, dict):
        raise HoplonError(f"{path}: 'sandbox' must be an object", EXIT_PROFILE)
    unknown = set(data) - SANDBOX_KEYS
    if unknown:
        raise HoplonError(f"{path}: unknown sandbox fields: {', '.join(sorted(unknown))}", EXIT_PROFILE)
    box = {"engine": data.get("engine", "auto"), "image": data.get("image"), "network": data.get("network", False),
           "timeout": data.get("timeout", SANDBOX_TIMEOUT), "memory": data.get("memory", SANDBOX_MEMORY),
           "pids": data.get("pids", SANDBOX_PIDS),
           "modules": data.get("modules", False), "same_path": data.get("same_path", False)}
    if box["engine"] not in ("auto", "podman", "apptainer"):
        raise HoplonError(f"{path}: sandbox 'engine' must be \"auto\", \"podman\" or \"apptainer\"",
                         EXIT_PROFILE)
    if box["image"] is not None:
        img = box["image"]
        if (not isinstance(img, str)
                or not re.fullmatch(r"[A-Za-z0-9/~][A-Za-z0-9._/:@+-]{0,255}", img)
                or ".." in img.split("/")
                or img.lower().startswith(REMOTE_IMAGE_SCHEMES)
                or (box["engine"] == "podman" and img.startswith(("/", "~")))):
            raise HoplonError(f"{path}: sandbox 'image' must be a local container image name or .sif path, or left "
                             "out to use this host's OS", EXIT_PROFILE)
    for bkey in ("network", "modules", "same_path"):
        if not isinstance(box[bkey], bool):
            raise HoplonError(f"{path}: sandbox '{bkey}' must be true or false", EXIT_PROFILE)
    if type(box["timeout"]) is not int or not 1 <= box["timeout"] <= 3600:
        raise HoplonError(f"{path}: sandbox 'timeout' must be seconds, from 1 to 3600", EXIT_PROFILE)
    if not isinstance(box["memory"], str) or not re.fullmatch(r"[0-9]+[kmg]?", box["memory"]):
        raise HoplonError(f"{path}: sandbox 'memory' must be a size such as \"4g\"", EXIT_PROFILE)
    if type(box["pids"]) is not int or not 16 <= box["pids"] <= 100000:
        raise HoplonError(f"{path}: sandbox 'pids' must be a number of processes, from 16 to 100000", EXIT_PROFILE)
    return box


def live_timeout(v, where, code=EXIT_PROFILE):
    """A live_timeout setting (config.json's or a profile's), checked: whole seconds, 0 for no limit."""
    if type(v) is not int or not 0 <= v <= LIVE_TIMEOUT_MAX:
        raise HoplonError(f"{where}: live_timeout must be whole seconds from 1 to {LIVE_TIMEOUT_MAX}, or 0 for no "
                          "limit", code)
    return v


def is_plain_file(path):
    """A regular file, not a directory, a link or anything else of that name."""
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def proc_hidden(mounts="/proc/mounts"):
    """Are your processes hidden from other users on this host? True when /proc is mounted with hidepid (1 or
    noaccess, 2 or invisible, 4 or ptraceable), False when it isn't: then anyone here can read every command line
    (`ps`, /proc/PID/cmdline), the arguments of whatever a command starts included. None when it can't be told."""
    try:
        with open(mounts, encoding="utf-8", errors="replace") as f:
            rows = [ln.split() for ln in f]
    except OSError:
        return None
    procs = [r for r in rows if len(r) >= 4 and r[1] == "/proc" and r[2] == "proc"]
    if not procs:
        return None
    opts = dict(o.partition("=")[::2] for o in procs[-1][3].split(","))
    return opts.get("hidepid", "0") not in ("0", "off")


PROC_VISIBLE = ("other users on this host can see the command lines of what runs here (/proc has no hidepid): "
                "hoplon passes its own commands privately, but a program a command starts shows its arguments, so "
                "keep secrets out of commands")


def run_in_shell(command, show, limit=None):
    """Run a command in the user's shell, on this machine, as them: the REPL's :run, once the user has confirmed it.
    It runs with no input and no terminal (a pager or a password prompt ends instead of waiting), PAGER=cat, and a
    time limit of limit seconds (None: none). Output goes to show as it comes; up to 8 times OUTPUT_CAP of it is kept.
    ^C stops it. Returns (exit, output with ANSI codes removed, note): exit is None when it was stopped, and note
    says why ("timed out after N s"; "" when it ended by itself)."""
    env = dict(os.environ, PAGER="cat", GIT_PAGER="cat")
    # The shell reads the command from a private file that is already unlinked, not from `-c COMMAND`: every user on
    # this host can read a process's command line, and only you can read the file it has open.
    with tempfile.TemporaryFile() as f:
        f.write(command.encode("utf-8", "surrogateescape"))
        f.flush()
        f.seek(0)
        fd = f.fileno()
        rc, out, _, note = run_program([os.environ.get("SHELL") or "/bin/sh", f"/dev/fd/{fd}"], env, None, limit,
                                       OUTPUT_CAP * 8, show=show, pass_fds=(fd,))
    return rc, strip_ansi(out.decode("utf-8", "replace")), note


def container_notice(sb=None):
    """Said once at start (REPL banner, hello, hoplon-tui) and by Sandbox.problem() when hoplon itself is in a container
    (sandbox_info says so): not a supported way to run it, because the model's sandboxed runs can't start there
    (rootless podman doesn't nest in sandbox/run's strict container). None when it isn't."""
    sb = sandbox_info() if sb is None else sb
    if not sb:
        return None
    return (f"hoplon is running inside a {one_line(sb['name'])[0]} container, which is not a supported way to run it: "
            "the model's sandboxed runs and work sessions won't work here, because podman can't start inside it. "
            "Run hoplon on the host; the model's runs are sandboxed from there")


# Whether a text looks like it holds secrets, by (its sha256, is_code of its path): every scan in this process shares
# it, so a :secrets report, the sandboxed run after it and a work session's copy of the same files check each text once.
# With a file set (set_looks_file: secret-scan.json in hoplon's state directory), it is kept between runs of hoplon too,
# for this version of hoplon only: another version may judge a text differently, so its file is read as empty.
LOOKS_SECRET = {}
LOOKS_SECRET_MAX = 200000
LOOKS_SECRET_KEPT = 50000      # the most recent of them written to the file
LOOKS = {"file": None, "loaded": False, "dirty": False}


def set_looks_file(path):
    """Keep what scans found in path between runs of hoplon (None: in this process only)."""
    LOOKS.update(file=path, loaded=False, dirty=False)


def looks_load():
    """Read the kept results once, if they are this version's. A file that can't be read is as good as none."""
    if LOOKS["loaded"] or not LOOKS["file"]:
        return
    LOOKS["loaded"] = True
    try:
        kept = read_state_json(LOOKS["file"], {}) or {}
    except HoplonError:
        return
    if not isinstance(kept, dict) or kept.get("version") != VERSION or not isinstance(kept.get("looks"), dict):
        return
    for k, v in kept["looks"].items():
        digest, _, code = k.partition(":") if isinstance(k, str) else ("", "", "")
        if isinstance(v, bool) and code in ("0", "1") and re.fullmatch(r"[0-9a-f]{64}", digest):
            LOOKS_SECRET.setdefault((digest, code == "1"), v)


def looks_save():
    """Write the results if a scan added any: the most recent LOOKS_SECRET_KEPT, private to you."""
    if not (LOOKS["dirty"] and LOOKS["file"]):
        return
    LOOKS["dirty"] = False
    recent = list(LOOKS_SECRET.items())[-LOOKS_SECRET_KEPT:]
    try:
        write_private(LOOKS["file"], json.dumps({"version": VERSION, "looks": {f"{d}:{int(c)}": v
                                                                              for (d, c), v in recent}}))
    except OSError:
        pass


class Sandbox:
    """Runs one command in a podman or apptainer container: the project is a throwaway overlay or copy whose changes
    are discarded, files that look like secrets are hidden, there is no network unless switched on, nothing from
    the home directory, a time limit, and memory and process limits where the host allows them."""

    running = False            # a container is running now: --json mode turns SIGINT into Ctrl-C only then
    stop = threading.Event()   # set by a stop message (--json) to stop the run going on now, as Ctrl-C does

    def __init__(self, conf, root, notice, environ=None):
        self.conf, self.root, self.notice = conf, os.path.realpath(root), notice
        self.display_root = self.root       # stays the project's real path even during a work session (same_path)
        self.own_copy = None                # hoplon's own copy of the project, while root is one (problem())
        self.read_only = []                 # the user's read-only rules (read_only_rules), set by the engine
        self.ro_paths = []                  # what masks() found they cover: mounted read-only
        self.podman = shutil.which("podman")
        self.apptainer = shutil.which("apptainer")
        want = conf["engine"]
        if want == "podman":
            self.engine = "podman" if self.podman else None
        elif want == "apptainer":
            self.engine = "apptainer" if self.apptainer else None
        elif _looks_apptainer_image(conf["image"]):
            self.engine = "apptainer" if self.apptainer else None
        else:
            self.engine = "podman" if self.podman else ("apptainer" if self.apptainer else None)
        self.network = conf["network"]      # the switch; starts as the profile says, never saved with a session
        self.limits = True                  # False once the host refused memory and process limits
        self.cache = {}                     # (path, identity) -> (looks secret, digest, holds a value)
        self.excused = dict                 # -> the not-secret digests (Config.not_secret), set by the Engine
        self.let_through = []               # set by masks()
        self.unlisted = []                  # set by masks(): folders it couldn't list, hidden whole
        self.git_dirs = []                  # set by masks(): .git directories, hidden whole
        self.counter = 0
        self.where = "hoplon"               # hoplon's path (where_path); its runs get HOPLON_WHERE one step below
        self.modules = (detect_modules(environ, work_target=self.work_dir)
                        if conf.get("modules") else {"mounts": [], "env": {}, "skipped": []})

    @property
    def work_dir(self):
        """Working directory inside the container: the project's own path with same_path, else /work."""
        return self.display_root if self.conf.get("same_path") else "/work"

    def problem(self):
        """Why the sandbox can't run anything here, or None."""
        in_box = container_notice()     # first: with podman/apptainer missing in there too, this is the reason that helps
        if in_box:
            return in_box
        want = self.conf["engine"]
        if want == "podman" and not self.podman:
            return "podman is not installed"
        if (want == "apptainer" or (want == "auto" and _looks_apptainer_image(self.conf["image"]))) and not self.apptainer:
            return "apptainer is not installed"
        if not self.engine:
            return "neither podman nor apptainer is installed"
        if any(c in self.root for c in ":,"):
            return f"the project's path contains ':' or ',', which {self.engine} can't mount"
        if self.conf.get("same_path"):
            wd = self.display_root
            if any(c in ":," or ord(c) < 32 for c in wd):
                return f"the project's path contains ':' or ',', which {self.engine} can't mount at the same path"
            if wd == "/" or any(_path_inside(d, wd) for d in SANDBOX_OWN_DIRS) or any(
                    _path_inside(wd, d) for d in SAME_PATH_UNDER_FORBIDDEN):
                return f"same_path cannot mount the project at {wd}: it overlaps a system or sandbox directory"
        if self.engine == "apptainer" and self.conf["image"]:
            img = os.path.expanduser(self.conf["image"])
            if any(c in img for c in ":,"):
                return ("the sandbox image path contains ':' or ',', which apptainer can't use "
                        "(use a local .sif file or directory, or leave image out to use this host's OS)")
            if not os.path.exists(img):
                return f"apptainer image {self.conf['image']} does not exist"
        refused = None if self.root == self.own_copy else coding_refusal(self.root)
        if refused:     # even with --coding-anywhere: the copy would hold all of it, and nothing here asks
            return f"this is {refused[0]}; run hoplon in a project directory"
        return None

    def info(self):
        out = {"engine": self.engine or self.conf["engine"], "image": self.conf["image"],
               "uses": box_name(self.conf), "network": self.network,
               "timeout": self.conf["timeout"], "memory": self.conf.get("memory"), "pids": self.conf.get("pids"),
               "work_dir": self.work_dir, "same_path": bool(self.conf.get("same_path")),
               "modules": bool(self.conf.get("modules")),
               "problem": self.problem()}
        if self.conf.get("modules"):
            out["module_mounts"] = list(self.modules["mounts"])
            out["module_vars"] = sorted(self.modules["env"])
            if self.modules["skipped"]:
                out["module_skipped"] = [list(x) for x in self.modules["skipped"]]
        return out

    def masks(self, values=()):
        """Files and directories to hide in the sandbox, relative to the project: secret-looking names, and
        files whose contents look like secrets. Dependency caches and a virtual environment's packages (VENV_PARTS)
        are not scanned; a .git directory is hidden whole, since its history holds every committed file. Raises HoplonError if the project is too big to check.
        Sets let_through: the files that look like secrets but that you marked as holding none (Config.not_secret),
        unlisted: folders that can't be listed, hidden whole, since what is in them can't be checked; and git_dirs:
        the .git directories, hidden whole."""
        files, dirs, seen, venvs = [], [], 0, set()
        self.let_through, self.ro_paths, self.unlisted, self.git_dirs = [], [], [], []
        stack, ro_under = [""], set()       # ro_under: directories already mounted read-only, whole
        while stack:
            rel = stack.pop()
            try:
                with os.scandir(os.path.join(self.root, rel)) as it:
                    entries = sorted(it, key=lambda e: e.name)
            except OSError:
                if not rel:
                    raise HoplonError("the project folder can't be listed, so it can't be checked for secrets before "
                                      "a sandboxed run", kind="sandbox")
                # One that can be entered but not listed (chmod 111) still opens a file by its name, in the sandbox
                # too: hide it whole. One that can't be entered at all is hidden as well; it costs nothing.
                dirs.append(rel)
                self.unlisted.append(rel)
                continue
            for e in entries:
                seen += 1
                if seen > SANDBOX_SCAN:
                    raise HoplonError(f"the project has more than {SANDBOX_SCAN} files, too many to check for "
                                     "secrets before a sandboxed run", kind="sandbox")
                r = f"{rel}/{e.name}" if rel else e.name
                try:
                    if e.is_symlink():
                        continue
                    ro = (self.read_only or r == READ_ONLY_FILE) and rel not in ro_under \
                        and read_only_match(self.read_only, r) is not None
                    if e.is_dir():
                        if secret_name(e.name) or r == ".hoplon/memory" or r.endswith("/.hoplon/memory"):
                            dirs.append(r)
                            continue
                        if ro or rel in ro_under:
                            ro_under.add(r)         # what is inside is covered; secrets in it are still hidden
                            if ro:
                                self.ro_paths.append(r)
                        if e.name == ".git":
                            # Its objects hold every file ever committed, the ones hidden here as secrets too, so
                            # a run would read them back with git show or zlib. Hidden whole, as in a work session.
                            dirs.append(r)
                            self.git_dirs.append(r)
                        elif e.name not in SCAN_SKIP and not (e.name in VENV_PARTS and rel in venvs):
                            stack.append(r)
                            if is_plain_file(os.path.join(e.path, "pyvenv.cfg")):
                                venvs.add(r)
                    elif e.is_file() and (secret_name(e.name) or self.secret_file(e.path, values, r)):
                        files.append(r)
                    elif e.is_file() and ro:
                        self.ro_paths.append(r)
                except OSError:
                    continue
        looks_save()
        return files, dirs

    def mask_problem(self, files, dirs):
        """Why the paths masks() found can't all be hidden or mounted read-only, or None."""
        bad = [p for p in files + dirs if any(c in p for c in ":,")]
        if bad:
            return f"can't hide {show_exact(bad[0])}: its name contains ':' or ','"
        if len(files) + len(dirs) > SANDBOX_MASKS:
            return f"more than {SANDBOX_MASKS} files look like secrets, too many to hide"
        bad = [p for p in self.ro_paths if any(c in p for c in ":,")]
        if bad:
            return f"can't mount {show_exact(bad[0])} read-only: its name contains ':' or ','"
        if len(files) + len(dirs) + len(self.ro_paths) > SANDBOX_MASKS:
            return (f"more than {SANDBOX_MASKS} files to hide or mount read-only; mark folders read-only "
                    "rather than many files in them")
        return None

    def secret_file(self, path, values, rel=None):
        try:
            st = os.stat(path, follow_symlinks=False)
            if not stat.S_ISREG(st.st_mode):
                return False
            key = (path, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, tuple(values))
            if key not in self.cache:
                with open(path, "rb") as f:
                    text = f.read(READ_CAP).decode("utf-8", "replace")
                digest = text_digest(text)
                looks_load()
                looks = LOOKS_SECRET.get((digest, is_code(path)))
                if looks is None:
                    if len(LOOKS_SECRET) >= LOOKS_SECRET_MAX:
                        LOOKS_SECRET.clear()
                    looks = LOOKS_SECRET[(digest, is_code(path))] = looks_secret(text, path)
                    LOOKS["dirty"] = True
                self.cache[key] = (looks, digest, holds_value(text, values))
            looks, digest, holds = self.cache[key]
            if holds or not looks:
                return holds
            if digest in self.excused() and st.st_size <= READ_CAP:  # a mark is of a whole file, which is never larger
                self.let_through.append(rel or path)
                return False
            return True
        except OSError:
            return False

    def _apptainer_env(self, command=None, guard=None, shell=False):
        """Environment for apptainer exec: passes HOPLON_* (and detected module vars) via APPTAINERENV_* (which
        survives --cleanenv without --env's comma-splitting) and strips any host APPTAINERENV_*/SINGULARITYENV_*
        (and proxy vars when offline)."""
        drop_proxy = {"http_proxy", "https_proxy", "ftp_proxy", "all_proxy", "no_proxy"}
        env = {}
        for k, v in os.environ.items():
            if k.startswith(("APPTAINERENV_", "SINGULARITYENV_")):
                continue
            if not self.network and k.lower() in drop_proxy:
                continue
            env[k] = v
        for k, v in self.modules["env"].items():
            env[f"APPTAINERENV_{k}"] = v
        if shell:
            term = _safe_term()
            if term:
                env["APPTAINERENV_TERM"] = term
        else:
            env["APPTAINERENV_HOPLON_CMD"] = command
            env["APPTAINERENV_HOPLON_GUARD"] = guard
        env["APPTAINERENV_HOPLON_WHERE"] = f"{self.where}/{run_step(self.network)}"
        return env

    def apptainer_argv(self, files, dirs, empty, fixtures=None, host=None, workcopy=None, worktmp=None, shell=False):
        """host: (root, mount flags) from host_root(scratch, engine="apptainer"), for a sandbox with no image."""
        wd = self.work_dir
        net = ["--net", "--network=none"] if not self.network else []
        limits = [f"--memory={self.conf['memory']}", f"--pids-limit={self.conf['pids']}"] if self.limits else []
        mounts = [f"--bind={d}:{d}:ro" for d in self.modules["mounts"]]
        mounts += [f"--bind={workcopy or self.root}:{wd}:rw"]
        mounts += [f"--bind={workcopy or self.root}/{p}:{wd}/{p}:ro" for p in self.ro_paths]
        mounts += [f"--bind=/dev/null:{wd}/{f}:ro" for f in files]
        mounts += [f"--bind={empty}:{wd}/{d}:ro" for d in dirs]
        mounts += [f"--bind={fixtures}:/fixtures:ro"] if fixtures else []
        if host:
            mounts, image = host[1] + mounts, host[0]
        else:
            image = os.path.expanduser(self.conf["image"])
        work = [f"--workdir={worktmp}"] if worktmp else []
        entry = ["/bin/sh", "-c", _SHELL_GUARD, "hoplon-shell"] if shell else ["/bin/sh", "-c", _GUARD, "hoplon-guard"]
        return ([self.apptainer, "--silent", "exec", "--containall", "--cleanenv", "--no-home",
                 "--no-mount", "bind-paths,cwd", "--no-privs", f"--pwd={wd}"]
                + work + net + limits + mounts + [image] + entry
                + [f"{wd}/{p}" for p in files + dirs])

    def argv(self, name, command, files, dirs, empty, guard, fixtures=None, host=None, workcopy=None, worktmp=None,
             shell=False):
        """host: (root, mount flags) from host_root, for a sandbox with no image."""
        if self.engine == "apptainer":
            return self.apptainer_argv(files, dirs, empty, fixtures, host, workcopy=workcopy, worktmp=worktmp,
                                       shell=shell)
        wd = self.work_dir
        net = ["--network=none", "--http-proxy=false"] if not self.network else []
        limits = [f"--memory={self.conf['memory']}", f"--pids-limit={self.conf['pids']}"] if self.limits else []
        mod_env = [f"--env={k}={v}" for k, v in self.modules["env"].items()]
        mounts = [f"--volume={d}:{d}:ro" for d in self.modules["mounts"]]
        mounts += [f"--volume={self.root}:{wd}:O"]
        mounts += [f"--volume={self.root}/{p}:{wd}/{p}:ro" for p in self.ro_paths]
        mounts += [f"--volume=/dev/null:{wd}/{f}:ro" for f in files]
        mounts += [f"--volume={empty}:{wd}/{d}:ro" for d in dirs]
        mounts += [f"--volume={fixtures}:/fixtures:ro"] if fixtures else []
        if host:
            mounts, base, pull = host[1] + mounts, ["--rootfs", host[0]], []
        else:
            base, pull = [self.conf["image"]], ["--pull=never"]
        tty = ["-it"] if shell else []
        if shell:
            term = _safe_term()
            env_flags = [f"--env=TERM={term}"] if term else []
            entry = ["/bin/sh", "-c", _SHELL_GUARD, "hoplon-shell"]
        else:
            env_flags = ["--env=HOPLON_CMD", "--env=HOPLON_GUARD"]      # their values: podman's own environment
            entry = ["/bin/sh", "-c", _GUARD, "hoplon-guard"]
        return ([self.podman, "--log-level=error", "run", "--rm"] + tty + [f"--name={name}"] + pull + ["--init",
                 "--userns=keep-id", f"--user={os.getuid()}:{os.getgid()}", "--read-only", f"--tmpfs=/tmp:rw,size={SANDBOX_TMP},mode=1777",
                 "--cap-drop=all", "--security-opt=no-new-privileges", f"--workdir={wd}",
                 "--env=HOME=/tmp", f"--env=HOPLON_WHERE={self.where}/{run_step(self.network)}"]
                + env_flags + mod_env + net + limits + mounts + base + entry
                + [f"{wd}/{p}" for p in files + dirs])

    def shell_argv(self, name, files, dirs, empty, fixtures=None, host=None, workcopy=None, worktmp=None):
        """Interactive container argv: identical to run_in_sandbox, plus TTY and _SHELL_GUARD."""
        return self.argv(name, "", files, dirs, empty, "", fixtures=fixtures, host=host,
                         workcopy=workcopy, worktmp=worktmp, shell=True)

    def shell(self, values=(), fixtures=None, banner=True, require_tty=True):
        """Open an interactive shell in the same container as run_in_sandbox, started only by the user.
        Returns (ran, exit_code_or_None, note)."""
        if require_tty and not (sys.stdin.isatty() and sys.stdout.isatty()):
            return False, None, "sandbox shell needs a terminal"
        problem = self.problem()
        if problem:
            return False, None, problem
        files, dirs = self.masks(values)
        problem = self.mask_problem(files, dirs)
        if problem:
            return False, None, problem
        self.counter += 1
        is_apptainer = self.engine == "apptainer"
        if banner:
            parts = [self.engine, box_name(self.conf), "network ON" if self.network else "offline",
                     f"throwaway copy at {self.work_dir}"]
            if fixtures:
                parts.append("samples at /fixtures (ro)")
            if self.modules["mounts"]:
                parts.append(f"{len(self.modules['mounts'])} module tree(s) ro")
            note = self.mask_note(files + dirs)
            if note:
                parts.append(note)
            eprint(f"hoplon: sandbox shell ({', '.join(parts)}) — changes are discarded; exit to return")
        with held_dir(prefix="hoplon-empty-") as empty, \
                held_dir(prefix="hoplon-root-") as scratch:
            host = (None if self.conf["image"]
                    else host_root(scratch, engine=self.engine, work_dir=self.work_dir,
                                   extra_dirs=self.modules["mounts"]))
            workcopy = os.path.join(scratch, "work") if is_apptainer else None
            os.chmod(empty, 0o500)
            if is_apptainer:
                _copy_throwaway(self.root, workcopy, set(files), set(dirs))
            try:
                name = f"hoplon-shell-{os.getpid()}-{self.counter}-{secrets.token_hex(6)}"
                if is_apptainer:
                    worktmp = os.path.join(scratch, "apttmp-shell")
                    os.makedirs(worktmp, mode=0o700, exist_ok=True)
                    os.chmod(worktmp, 0o700)
                    argv = self.shell_argv(name, files, dirs, empty, fixtures=fixtures, host=host,
                                           workcopy=workcopy, worktmp=worktmp)
                    env = self._apptainer_env(shell=True)
                else:
                    argv = self.shell_argv(name, files, dirs, empty, fixtures=fixtures, host=host)
                    env = None
                rc = subprocess.call(argv, env=env)
            finally:
                if workcopy:
                    _rmtree_force(workcopy)
                if is_apptainer:
                    _rmtree_force(os.path.join(scratch, "apttmp-shell"))
        if rc == _GUARD_EXIT:
            return False, rc, "refused: a secret-looking path was not hidden in the sandbox, so the shell did not start"
        return True, rc, self.mask_note(files + dirs)

    def _cgroup_refused(self, rc, out):
        if self.engine == "apptainer":
            low = out.lower()
            return (isinstance(rc, int) and rc != 0
                    and any(t in out for t in ("FATAL:", "ERROR:", "Error:"))
                    and ("cgroup" in low or "systemd" in low))
        return rc in (125, 126) and out.startswith("Error:") and "cgroup" in out

    def run(self, command, values=(), cap=OUTPUT_CAP * 8, timeout=None, fixtures=None, on_output=None):
        """Run command; returns (ran, exit code or None, output, note). ran is False when the command never
        started; the exit code is None when it was killed at the time limit (the sandbox's, or timeout seconds if
        that is sooner). Ctrl-C stops the container and is raised again. When on_output is given, it is called as
        on_output(masked_text, truncated) with rate-limited, size-capped, redacted output as it arrives."""
        limit = max(1, min(self.conf["timeout"], int(timeout))) if timeout is not None else self.conf["timeout"]
        deadline = time.monotonic() + limit     # one deadline: the scan for secrets and a retry come out of it
        problem = self.problem()
        if problem:
            return False, None, "", problem
        files, dirs = self.masks(values)
        problem = self.mask_problem(files, dirs)
        if problem:
            return False, None, "", problem
        if "\x00" in command:
            return False, None, "", "the command may not contain NUL bytes"
        self.counter += 1
        guard = "hoplon-guard-" + secrets.token_hex(12)
        stream = None
        if on_output is not None:
            def stream(text, truncated=False):
                masked = redact(text, values)[0] if text else ""
                if masked or truncated:
                    on_output(masked, truncated)
        started, failed = False, None
        is_apptainer = self.engine == "apptainer"
        with held_dir(prefix="hoplon-empty-") as empty, \
                held_dir(prefix="hoplon-root-") as scratch:
            host = (None if self.conf["image"]
                    else host_root(scratch, engine=self.engine, work_dir=self.work_dir,
                                   extra_dirs=self.modules["mounts"]))
            workcopy = os.path.join(scratch, "work") if is_apptainer else None
            os.chmod(empty, 0o500)
            if is_apptainer:
                _copy_throwaway(self.root, workcopy, set(files), set(dirs))
            try:
                for attempt in (1, 2):
                    name = f"hoplon-{os.getpid()}-{self.counter}-{secrets.token_hex(6)}"
                    if is_apptainer:
                        worktmp = os.path.join(scratch, f"apttmp-{attempt}")
                        os.makedirs(worktmp, mode=0o700, exist_ok=True)
                        os.chmod(worktmp, 0o700)
                        argv = self.argv(name, command, files, dirs, empty, guard, fixtures, host,
                                         workcopy=workcopy, worktmp=worktmp)
                        env = self._apptainer_env(command, guard)
                    else:
                        argv = self.argv(name, command, files, dirs, empty, guard, fixtures, host)
                        env = dict(os.environ, HOPLON_CMD=command, HOPLON_GUARD=guard)
                    rc, out = self._podman(argv, name, cap + len(guard) + 1, deadline, env=env,
                                           on_output=stream, guard=guard)
                    started, out, failed = _split_guard(out, guard)
                    if started:
                        out = out[:cap]
                    if attempt == 1 and not started and self.limits and self._cgroup_refused(rc, out):
                        self.limits = False
                        self.notice(f"this host doesn't let {self.engine} limit memory or processes (cgroups aren't "
                                    "delegated to you); sandboxed commands are limited only by time and the size of /tmp")
                        continue
                    break
            finally:
                if workcopy:
                    _rmtree_force(workcopy)
                for a in (1, 2):
                    _rmtree_force(os.path.join(scratch, f"apttmp-{a}"))
        if not started and rc == _GUARD_EXIT and failed:
            return False, None, "", (f"refused: {failed} should have been hidden in the sandbox but "
                              "wasn't, so the command did not run")
        if rc == "timeout":
            return True, None, out, f"killed after {limit} s"
        if rc == "late":
            return False, None, "", f"not run: the {limit} s time limit was used up before it could start"
        if not started and is_apptainer and isinstance(rc, int) and rc != 0:
            msg = one_line(out.strip())[0] if out.strip() else f"apptainer exited {rc}"
            return False, None, "", f"the sandbox could not start: {msg}"
        if not started and rc in (125, 126, 127) and out.startswith("Error:"):
            hint = (f" (podman pull {self.conf['image']} first)" if self.conf["image"] and "image not known" in out
                    else "")
            return False, None, "", f"the sandbox could not start: {one_line(out.strip())[0]}{hint}"
        return True, rc, out, self.mask_note(files + dirs)

    def mask_note(self, hidden):
        """What the run hid, and what your not-secret list let through: for the card and the model. hidden: the
        paths hidden, or how many. Named, so a test that fails on a file it finds empty says why to whoever reads
        it: the names are in any listing of the project already; what is in them is not shown."""
        let = len(self.let_through)
        paths = hidden if isinstance(hidden, list) else None
        n = len(paths) if paths is not None else hidden
        what = f"{n} secret-looking path{'s' if n != 1 else ''} hidden"
        if paths:
            names = ", ".join(one_line(x)[0] for x in paths[:MASK_NOTE_NAMES])
            more = f" and {len(paths) - MASK_NOTE_NAMES} more" if len(paths) > MASK_NOTE_NAMES else ""
            what += f" (empty in the sandbox: {names}{more})"
        parts = ([what] if n else []) + ([f"{let} let through by your not-secret list"] if let else [])
        return ", ".join(parts)

    def _podman(self, argv, name, cap, deadline=None, env=None, on_output=None, guard=None):
        chunks, size, proc = [], [0], None
        stream_cap = max(0, cap - (len(guard) + 1 if guard else 0))

        def drain():
            seen_guard = not guard
            pre = b""
            raw_line = b""
            ready = []
            ready_len = 0
            sent = 0
            truncated = False
            last_send = 0.0
            g_start = (guard + "\n").encode() if guard else b""
            g_mid = ("\n" + guard + "\n").encode() if guard else b""

            def flush(force=False):
                nonlocal ready, ready_len, sent, truncated, last_send
                if not on_output or truncated:
                    return
                now_t = time.monotonic()
                if not force and ready_len < RUN_OUTPUT_LINE_CAP and (now_t - last_send) < RUN_OUTPUT_INTERVAL:
                    return
                if not ready:
                    return
                text = strip_ansi("".join(ready))
                ready, ready_len = [], 0
                if not text:
                    return
                if sent + len(text) > stream_cap:
                    room = max(0, stream_cap - sent)
                    text = text[:room]
                    sent = stream_cap
                    truncated = True
                    on_output(text, True)
                else:
                    sent += len(text)
                    on_output(text, False)
                last_send = now_t

            def feed(data):
                nonlocal seen_guard, pre, raw_line, ready_len
                if not on_output or truncated or not data:
                    return
                if not seen_guard:
                    pre += data
                    if pre.startswith(g_start):
                        seen_guard = True
                        data = pre[len(g_start):]
                        pre = b""
                    elif g_mid in pre:
                        seen_guard = True
                        data = pre.split(g_mid, 1)[1]
                        pre = b""
                    else:
                        if len(pre) > cap:
                            pre = pre[-len(g_mid) - 64:]
                        return
                raw_line += data
                while b"\n" in raw_line:
                    line, raw_line = raw_line.split(b"\n", 1)
                    s = line.decode("utf-8", "replace") + "\n"
                    ready.append(s)
                    ready_len += len(s)
                if len(raw_line) >= RUN_OUTPUT_LINE_CAP:
                    s = raw_line.decode("utf-8", "replace")
                    raw_line = b""
                    ready.append(s)
                    ready_len += len(s)
                flush(force=False)

            for chunk in iter(lambda: proc.stdout.read1(65536), b""):
                if size[0] < cap:
                    chunks.append(chunk)
                size[0] += len(chunk)
                feed(chunk)
            if on_output and seen_guard and not truncated:
                if raw_line:
                    s = raw_line.decode("utf-8", "replace")
                    raw_line = b""
                    ready.append(s)
                    ready_len += len(s)
                flush(force=True)

        deadline = deadline or time.monotonic() + self.conf["timeout"]
        if time.monotonic() >= deadline:
            return "late", ""
        try:                                # everything from here on, so a Ctrl-C at any point kills the container
            Sandbox.running = True
            if Sandbox.stop.is_set():       # a stop that came while the run was being set up
                raise KeyboardInterrupt
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    env=env, start_new_session=(self.engine == "apptainer"))
            reader = threading.Thread(target=drain, daemon=True)
            reader.start()
            while True:                     # in slices, so a stop message can end it as Ctrl-C does
                try:
                    rc = proc.wait(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    if Sandbox.stop.is_set():
                        raise KeyboardInterrupt
                    if time.monotonic() >= deadline:
                        self._kill(name, proc)
                        rc = "timeout"
                        break
        except BaseException:              # Ctrl-C, a stop, or hoplon exiting on a signal
            self._kill(name, proc)
            raise
        finally:
            Sandbox.running = False
        reader.join(5)
        proc.stdout.close()
        out = strip_ansi(b"".join(chunks).decode("utf-8", "replace"))
        if size[0] > cap:
            out += f"\n[... {size[0] - cap} more bytes of output not kept ...]"
        return rc, out

    def _kill(self, name, proc):
        """Kill the container (by name for podman; by process group for apptainer). proc is None if Ctrl-C came
        before the process was known. A second Ctrl-C is ignored until it is done: one that interrupted the kill
        would leave the container running."""
        main = threading.current_thread() is threading.main_thread()
        before = signal.signal(signal.SIGINT, signal.SIG_IGN) if main else None
        try:
            if self.engine == "apptainer":
                if proc is not None:
                    for sig, wait in ((signal.SIGTERM, 5), (signal.SIGKILL, 30)):
                        try:
                            os.killpg(proc.pid, sig)
                        except (ProcessLookupError, PermissionError):
                            try:
                                proc.send_signal(sig)
                            except OSError:
                                pass
                        try:
                            proc.wait(timeout=wait)
                            break
                        except subprocess.TimeoutExpired:
                            continue
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass
                return
            subprocess.run([self.podman, "--log-level=error", "kill", name], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30, check=False)
            if proc is not None:
                try:
                    proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        finally:
            if main:
                signal.signal(signal.SIGINT, before)




# --------------------------------------------------------------------------
# Work sessions: a private git repository the model works in

# Every git command hoplon runs for a work session: hooks, fsmonitor and signing off, so nothing in the copy or a
# repository's config can make git run a program; external diff and textconv drivers off for the same reason, and
# no bare repository found by searching. Filter drivers from your global and system config stay on: you set them
# up, for every repository. The copy has no config of its own that could name another. (A repository with Git LFS
# files is refused: the copy can't reach the LFS store.)
GIT_SAFE = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "commit.gpgsign=false",
            "-c", "diff.external=", "-c", "core.pager=cat", "-c", "safe.bareRepository=explicit",
            "-c", "submodule.recurse=false")


def run_git(args, cwd, env=None, ok=(0,), input=None):
    """git on the host: (exit code, output). GIT_* variables from the environment are dropped, so only what hoplon
    sets here decides which repository is used. Raises HoplonError for an exit code not in ok, and for an argument git
    can't be given (a NUL)."""
    full = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    full.update({"GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}, **(env or {}))
    try:
        r = subprocess.run(["git", *GIT_SAFE, *args], cwd=cwd, env=full, input=input or "",
                           capture_output=True, text=True, errors="replace", timeout=120)
    except FileNotFoundError:
        raise HoplonError("git is not installed", EXIT_USAGE, "work_refused") from None
    except subprocess.TimeoutExpired:
        raise HoplonError(f"git {args[0]} took more than 120 s", EXIT_USAGE, "work") from None
    except (ValueError, OSError) as e:
        raise HoplonError(f"git {args[0]} could not run: {e}", EXIT_USAGE, "work") from None
    if r.returncode not in ok:
        raise HoplonError(f"git {args[0]} failed: {one_line((r.stderr or r.stdout).strip())[0]}", EXIT_USAGE, "work")
    return r.returncode, r.stdout


SAVED_REF = "refs/hoplon/saved"
SAVE_IDENTITY = {"GIT_AUTHOR_NAME": "hoplon", "GIT_AUTHOR_EMAIL": "hoplon@localhost",
                 "GIT_COMMITTER_NAME": "hoplon", "GIT_COMMITTER_EMAIL": "hoplon@localhost"}


def git_where(root, path):
    """(repository top, the file's path in it) for a file of the project at root, or None when it isn't in a git
    work tree (or git can't be run)."""
    try:
        rc, out = run_git(["rev-parse", "--is-inside-work-tree", "--show-toplevel"], root, ok=(0, 128))
    except HoplonError:
        return None
    lines = out.split("\n")
    if rc or len(lines) < 2 or lines[0] != "true" or not lines[1]:
        return None
    top = os.path.realpath(lines[1])
    full = os.path.join(os.path.realpath(os.path.join(root, os.path.dirname(path) or ".")), os.path.basename(path))
    rel = os.path.relpath(full, top)
    if rel == ".." or rel.startswith("../") or os.path.isabs(rel):
        return None
    return top, rel


def git_has(top, rel, data):
    """Is this exactly the content of the file in the last commit (HEAD)? False when it isn't committed at all."""
    try:
        rc, out = run_git(["rev-parse", "-q", "--verify", f"HEAD:{rel}"], top, ok=(0, 1, 128))
    except HoplonError:
        return False
    oid = out.strip()
    if rc or len(oid) not in (40, 64):
        return False
    h = hashlib.sha1 if len(oid) == 40 else hashlib.sha256
    return h(b"blob %d\0" % len(data) + data).hexdigest() == oid


@contextlib.contextmanager
def held_dir(prefix):
    """A temporary folder, held open while it is in use, so the leftovers listing can tell (processes_hold)."""
    with tempfile.TemporaryDirectory(prefix=prefix) as d:
        fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
        try:
            yield d
        finally:
            os.close(fd)


def git_save(top, rel, data, executable=False):
    """Save one file's content in the repository at top as a commit on refs/hoplon/saved, and nowhere else: not on
    a branch, in the index or in the working tree, and no hook or signing runs. Each commit holds that one file,
    its parent the previous save. Returns the commit id. Raises HoplonError."""
    with held_dir(prefix="hoplon-save-") as d:
        blob_file = os.path.join(d, "blob")
        with open(blob_file, "wb") as f:
            f.write(data)
        blob = run_git(["hash-object", "-w", "--no-filters", "--", blob_file], top)[1].strip()
        env = dict(SAVE_IDENTITY, GIT_INDEX_FILE=os.path.join(d, "index"))
        mode = "100755" if executable else "100644"
        run_git(["update-index", "--add", "--cacheinfo", f"{mode},{blob},{rel}"], top, env)
        tree = run_git(["write-tree"], top, env)[1].strip()
        rc, out = run_git(["rev-parse", "-q", "--verify", SAVED_REF + "^{commit}"], top, ok=(0, 1, 128))
        parent = out.strip() if rc == 0 else ""
        commit = run_git(["commit-tree", tree, *(["-p", parent] if parent else []),
                          "-m", "hoplon saved a file before an edit"], top, env)[1].strip()
        run_git(["update-ref", "-m", "hoplon: save before an edit", SAVED_REF, commit, parent], top)
    return commit


def git_line(out):
    """A path git printed: its line, without the newline but with any spaces it ends with."""
    return out.rstrip("\n")


def state_home():
    return os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")


def fixtures_home():
    return os.path.join(state_home(), "hoplon", "fixtures")


def maker_fields(agent=None, session=None):
    """What a record says about who made a copy or temporary tree: the agent ("main", or a writing sub-agent's id), the
    kind ("work": a work session, "writer": a writing sub-agent's) and the session of the hoplon that started it.
    Records from before this have none of them: leftovers reads them as the main agent's work session."""
    return {"agent": agent or "main", "kind": "writer" if agent else "work",
            "session": session if isinstance(session, str) else None}


def work_home():
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "hoplon", "work")


class Copy:
    """A work session's copy of the project: a new git repository outside it, holding your last commit and nothing
    else (no history, no other branches), so neither the model nor the sandbox can read what that commit doesn't
    have. hoplon touches your repository twice: it reads that commit into the copy at the start, and fetches each
    commit made in the copy into the branch hoplon/work-N, which only hoplon writes. The model reaches the copy only
    through hoplon's file tools, which never write .git, and the sandbox runs on a throwaway overlay of it.
    The copy's files are in DIR/tree and its git directory in DIR/git, beside them: the sandbox mounts only the
    files, so it can't read the commit's objects, which hold every file the sandbox hides as a secret. The tree has
    no .git while the session runs (hoplon names the git directory in every command), so git in the sandbox finds no
    repository rather than a broken one; a copy kept at the end gets one pointing at DIR/git, for you to look at."""

    def __init__(self, top, home, branch, base, sub):
        self.top, self.home, self.branch, self.base, self.sub = top, home, branch, base, sub
        self.path = os.path.join(home, "tree")      # the copy's files: where the work is, and what you're shown
        self.gitdir = os.path.join(home, "git")
        self.published = base       # what the branch in your repository has (base: it doesn't exist yet)
        self.listed = None          # a writing sub-agent's list (WriteList): only what it marks w may be committed
        self.reverted = []          # the paths put back because the list doesn't mark them w, in order
        self.taken = frozenset()    # branch names waiting for :merge from other repositories: never this copy's
        self.maker = maker_fields()  # who made it (record), for what is left if hoplon is killed

    @property
    def wd(self):
        """The working directory inside the copy: the same place in the project that hoplon was started in."""
        return os.path.join(self.path, self.sub) if self.sub != "." else self.path

    @classmethod
    def create(cls, cwd, agent=None, session=None, waiting=()):
        """A new copy of the repository cwd is in, from its last commit: (Copy, untracked file count). Refuses
        outside a repository, before the first commit, and with uncommitted changes to tracked files. agent: the id of
        the writing sub-agent it is for (None: the main agent's work session); session: the session it belongs to.
        Both go in the record beside the copy. waiting: the entries waiting for :merge. Each temporary tree is a new
        repository, whose own branches say nothing of the others', so a name one of those has waiting isn't used here."""
        try:
            rc, out = run_git(["rev-parse", "--show-toplevel"], cwd, ok=(0, 128))
        except HoplonError as e:
            raise HoplonError(str(e), EXIT_USAGE, "work_refused") from None
        if rc:
            raise HoplonError("a work session needs a git repository: this directory isn't in one", EXIT_USAGE,
                             "work_refused")
        top = os.path.realpath(git_line(out))
        sub = os.path.relpath(os.path.realpath(cwd), top)
        if sub != "." and run_git(["ls-files", "-z", "--", sub], top)[1] == "":
            raise HoplonError("nothing in this directory is committed, so the copy wouldn't have it: cd to a "
                             "directory with committed files, or commit some here first", EXIT_USAGE, "work_refused")
        rc, head = run_git(["rev-parse", "--verify", "-q", "HEAD^{commit}"], top, ok=(0, 1))
        if rc:
            raise HoplonError("the repository has no commits yet: commit something first", EXIT_USAGE, "work_refused")
        head = head.strip()
        # In your own checkout, with your own config: git status there runs what yours does, nothing the model wrote.
        _, status = run_git(["status", "--porcelain", "--untracked-files=all"], top)
        lines = status.splitlines()
        changed = [ln for ln in lines if not ln.startswith("??")]
        if changed:
            raise HoplonError(f"the repository has uncommitted changes ({len(changed)} file"
                             f"{'s' if len(changed) != 1 else ''}): commit or stash them first, so the work starts "
                             "from what you have", EXIT_USAGE, "work_refused")
        lfs = [p for p in run_git(["ls-files", "-z", "--", ":(attr:filter=lfs)"], top)[1].split("\0") if p]
        if lfs:             # the copy can't reach your LFS store: checking these out there fails
            raise HoplonError(f"work sessions don't support Git LFS yet, and {len(lfs)} file"
                             f"{'s' if len(lfs) != 1 else ''} here {'are' if len(lfs) != 1 else 'is'} stored with it "
                             f"({show_exact(lfs[0])}{', …' if len(lfs) > 1 else ''})", EXIT_USAGE, "work_refused")
        if run_git(["show-ref", "--verify", "-q", "refs/heads/hoplon"], top, ok=(0, 1))[0] == 0:
            raise HoplonError("the repository has a branch named hoplon, so no branch hoplon/work-N can be made beside "
                             "it: rename that branch first", EXIT_USAGE, "work_refused")
        fmt = git_line(run_git(["rev-parse", "--show-object-format"], top)[1]) or "sha1"
        name = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(top)) or "project"
        taken = frozenset(r["branch"] for r in waiting if r["top"] != top)
        n = cls.free(top, taken=taken)
        try:
            home = os.path.realpath(tempfile.mkdtemp(prefix=f"{name}-{n}-", dir=state_directory(ensure_dir(work_home()))))  # ours
        except OSError as e:
            raise HoplonError(f"can't make the copy under {work_home()}: {e.strerror or e}", EXIT_USAGE,
                             "work_refused") from None
        try:
            run_git(["init", "-q", f"--object-format={fmt}", f"--separate-git-dir={home}/git", "--", f"{home}/tree"],
                    home)
            os.remove(os.path.join(home, "tree", ".git"))  # it would name a host path the sandbox can't reach
            c = cls(top, home, f"hoplon/work-{n}", head, sub)
            c.maker, c.taken = maker_fields(agent, session), taken
            c.git(["fetch", "-q", "--depth", "1", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
                   "--", top, head])
            c.git(["checkout", "-q", "-b", c.branch, head])
            c.record()
        except BaseException as e:          # a failure, a timeout or Ctrl-C: no half-made copy is left
            shutil.rmtree(home, ignore_errors=True)
            if isinstance(e, HoplonError) and os.path.exists(home):
                raise HoplonError(f"{e} (and the half-made copy at {home} could not be removed)", e.code,
                                 e.kind) from None
            raise
        return c, sum(1 for ln in lines if ln.startswith("??"))

    @staticmethod
    def free(top, n=1, taken=()):
        """The first n from n on for which a branch hoplon/work-n can be made in your repository: none of that name,
        and none below it (hoplon/work-n/x), nor one in taken (full names)."""
        _, out = run_git(["for-each-ref", "--format=%(refname)", "refs/heads/hoplon/"], top)
        here = {r.split("/")[3] for r in out.split("\n") if r.count("/") >= 3}
        while f"work-{n}" in here or f"hoplon/work-{n}" in taken:
            n += 1
        return n

    def on_branch(self):
        """What the branch in your repository points at now, or None if there is no such branch."""
        rc, out = run_git(["rev-parse", "--verify", "-q", f"refs/heads/{self.branch}^{{commit}}"], self.top,
                          ok=(0, 1))
        return out.strip() if rc == 0 else None

    def git(self, args, ok=(0,), env=None, input=None):
        return run_git(args, self.path, dict({"GIT_DIR": self.gitdir, "GIT_WORK_TREE": self.path}, **(env or {})), ok,
                       input=input)

    def commit(self, message):
        """Commit everything in the copy: the short hash, or None if nothing changed. publish puts it on the branch."""
        message = plain_text(message)
        self.restore_unlisted()
        self.git(["add", "-A"])
        return self.commit_staged(message)

    def commit_listed(self, message):
        """Commit what is in the copy for a copy whose hoplon is gone and whose list was recorded (self.listed): what the
        list doesn't mark w is not committed and is left in the copy exactly as it is (restore_unlisted would put it
        back or delete it, which loses it). Returns (the short hash or None, the paths left out, sorted)."""
        left = sorted({path for path, _ in self.unlisted_changes()})
        self.git(["add", "-A"])
        if left:
            self.git(["reset", "-q", "HEAD", "--", *left], env={"GIT_LITERAL_PATHSPECS": "1"})
        return self.commit_staged(plain_text(message)), left

    def commit_staged(self, message):
        if self.git(["diff", "--cached", "--quiet", "--no-ext-diff"], ok=(0, 1))[0] == 0:
            return None
        who = {}
        if self.git(["config", "user.email"], ok=(0, 1))[0]:     # no identity configured: commit as hoplon
            who = {"GIT_AUTHOR_NAME": "hoplon", "GIT_AUTHOR_EMAIL": "hoplon@localhost",
                   "GIT_COMMITTER_NAME": "hoplon", "GIT_COMMITTER_EMAIL": "hoplon@localhost"}
        self.git(["commit", "-q", "--no-verify", "-F", "-"], env=who, input=message)   # not on the command line
        return self.git(["rev-parse", "--short", "HEAD"])[1].strip()

    def unlisted_changes(self):
        """The changed paths (from the copy's HEAD, untracked ones too, ignored ones not) that a writing sub-agent's
        list doesn't mark w: [(path, tracked)], paths as git names them from the copy's top. Read with -z, so no
        name can pass for another."""
        out = self.git(["status", "-z", "--porcelain=v1", "--no-renames", "--untracked-files=all"],
                       env={"GIT_LITERAL_PATHSPECS": "1"})[1]
        found = []
        for entry in out.split("\0"):
            if len(entry) < 4:
                continue
            path, tracked = entry[3:], entry[:2] != "??"
            under = path if self.sub == "." else (path[len(self.sub) + 1:] if path.startswith(self.sub + "/") else None)
            if under is None or not self.listed.writable(under):
                found.append((path, tracked))
        return found

    def restore_unlisted(self):
        """Put back every changed path the list doesn't mark w: a tracked one from HEAD, an untracked one removed. A
        command in the sandbox can change what the gate's file tools would refuse, so this runs before the checks and
        before every commit, and what is committed is exactly what the list allows. Returns the paths put back (also
        added to self.reverted). Nothing to do without a list."""
        if self.listed is None:
            return []
        lit = {"GIT_LITERAL_PATHSPECS": "1"}
        back = []
        for path, tracked in sorted(self.unlisted_changes(), key=lambda t: t[1]):      # untracked ones first
            full = os.path.join(self.path, path)
            if not tracked:
                try:
                    os.unlink(full)
                except FileNotFoundError:
                    pass
                except IsADirectoryError:
                    continue
                parent = os.path.dirname(full)
                while parent != self.path and not os.listdir(parent):       # the folders it made, if now empty
                    os.rmdir(parent)
                    parent = os.path.dirname(parent)
            else:
                if self.git(["cat-file", "-e", f"HEAD:{path}"], ok=(0, 128), env=lit)[0] == 0:
                    self.git(["checkout", "-q", "HEAD", "--", path], env=lit)
                else:                       # added to the index, not in HEAD
                    self.git(["rm", "-q", "-f", "--cached", "--ignore-unmatch", "--", path], env=lit)
                    try:
                        os.unlink(full)
                    except OSError:
                        pass
            back.append(path)
        self.reverted += [p for p in back if p not in self.reverted]
        return back

    def publish(self):
        """Fetch the copy's commits into the branch in your repository. The branch is made by the first one; if a
        branch of that name has turned up since the session started, the next free name is used. Each fetch must
        add to what the branch had, so a branch that was moved or deleted meanwhile is an error, not overwritten;
        so is one found changed when there is nothing new to add, since the copy is then all that has the work.
        Signals wait for it: git killed halfway could leave a lock file in your repository. A branch already at
        the copy's commit counts as published: a fetch that finished just before a signal ended hoplon, say."""
        head = self.head()
        with signals_held():
            now = self.on_branch()
            if now == head:
                self.published = head
                return
            if self.published == self.base:
                if head == self.base:       # nothing made yet: no branch, whatever has that name
                    return
                if now is not None:
                    n = self.free(self.top, int(self.branch.rsplit("-", 1)[1]) + 1, self.taken)
                    self.branch = f"hoplon/work-{n}"
                    self.git(["branch", "-q", "-m", self.branch])
            elif now != self.published:
                raise HoplonError(f"the branch {self.branch} was moved or deleted outside the session: its commits are "
                                 f"still in the copy at {self.path}", EXIT_USAGE, "work")
            run_git(["fetch", "-q", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
                     "--no-auto-maintenance", "--", self.gitdir, f"{head}:refs/heads/{self.branch}"], self.top)
            self.published = head

    def summary(self):
        """(commits as "hash subject" lines, diff stat) since the session started."""
        _, log = self.git(["log", "--reverse", "--format=%h %s", f"{self.base}..HEAD"])
        _, stat = self.git(["diff", "--no-ext-diff", "--no-textconv", "--stat", self.base, "HEAD"])
        return log.splitlines(), stat.rstrip()

    def head(self):
        return self.git(["rev-parse", "HEAD"])[1].strip()

    def item_stat(self, sha):
        """Diff stat for one work commit, or '' if unavailable."""
        try:
            return self.git(["show", "--no-ext-diff", "--no-textconv", "--stat", "--format=", sha])[1].strip()
        except HoplonError:
            return ""

    def pending(self):
        """`git status --short` of the copy's uncommitted changes, untracked files listed one by one."""
        return self.git(["status", "--short", "--untracked-files=all"])[1].strip()

    def working_evidence(self):
        """(status, stat, diff) for uncommitted changes in the copy."""
        status = self.pending()
        stat = self.git(["diff", "--no-ext-diff", "--no-textconv", "--stat"])[1].strip()
        diff = self.git(["diff", "--no-ext-diff", "--no-textconv"])[1].strip()
        return status, stat, diff

    def missing(self, paths):
        """Which of these paths (from the copy's top), files the model wrote that are still there, the last commit
        doesn't have: files git ignores, and files inside a submodule's directory, which the copy only holds as
        a commit id."""
        here = sorted(p for p in paths if os.path.isfile(os.path.join(self.path, p)))
        if not here:
            return []
        _, out = self.git(["ls-tree", "-r", "-z", "--name-only", "HEAD", "--", *(f":(literal){p}" for p in here)])
        have = set(out.split("\0"))
        return [p for p in here if p not in have]

    def keep(self):
        """A copy left for you: give its files a .git, so git works there as in any checkout."""
        try:
            with open(os.path.join(self.path, ".git"), "x") as f:
                f.write("gitdir: ../git\n")
        except OSError:
            pass                    # the model's own .git can't be there (no tool writes one), but don't fail on it

    def record(self):
        """Say whose copy this is, beside it (the model's tools only reach tree/), so leftovers can tell whether its
        session is still running, whether the branch already has its commits, and which agent made it (a
        sub-agent runs inside hoplon, so the pid is the hoplon's, its parent's)."""
        with open(os.path.join(self.home, "hoplon.json"), "x", encoding="utf-8") as f:
            json.dump({"project": self.top, "branch": self.branch, "pid": os.getpid(), "created": now(),
                       **self.maker}, f)
        remember_project(self.top)

    def record_list(self, rules):
        """Add what a writing sub-agent's list marks to the record (rules: [(mark, path, is_dir)], and where in the
        project the work runs), so a copy left behind by a crash can be saved by the same list: what it doesn't mark w
        is never committed. Replaced whole, so a record is never half written. A work session of the user's own has none."""
        path = os.path.join(self.home, "hoplon.json")
        with open(path, encoding="utf-8") as f:
            rec = json.load(f)
        rec.update({"list": [[m, p, bool(d)] for m, p, d in rules], "sub": self.sub})
        tmp = path + ".new"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rec, f)
        os.replace(tmp, path)

    def remove(self):
        try:
            shutil.rmtree(self.home)
        except OSError as e:
            raise HoplonError(f"{self.home}: {e.strerror or e}", EXIT_USAGE, "work") from None


def merge_work(top, branch, head, protected=None):
    """Merge a finished session's branch into the branch checked out in your repository top, then delete it: only
    while it still points at head, the session's last commit, and only when git finds no conflict first (merge-tree
    changes nothing), so a merge that would stop halfway is refused before it starts. Your uncommitted changes stay:
    git refuses a merge that would overwrite one. Returns (the branch merged into, its new commit)."""
    rc, out = run_git(["rev-parse", "--verify", "-q", f"refs/heads/{branch}^{{commit}}"], top, ok=(0, 1))
    if rc or out.strip() != head:
        raise HoplonError(f"the branch {branch} was moved or deleted since the session ended: merge it yourself",
                          EXIT_USAGE, "merge")
    if protected:                           # protected(paths from top): those on the user's read-only list
        changed = [n for n in run_git(["diff", "--name-only", "-z", "--no-renames", f"HEAD...{head}"], top)[1]
                   .split("\0") if n]
        hit = protected(changed)
        if hit:
            more = f" and {len(hit) - 3} more" if len(hit) > 3 else ""
            raise HoplonError(f"the work changed read-only files ({', '.join(show_exact(h) for h in hit[:3])}{more}): "
                              f"nothing was merged; the work is still on {branch}", EXIT_USAGE, "merge")
    rc, into = run_git(["symbolic-ref", "-q", "--short", "HEAD"], top, ok=(0, 1))
    if rc:
        raise HoplonError("your repository has no branch checked out (a detached HEAD): merge it yourself",
                          EXIT_USAGE, "merge")
    rc, out = run_git(["merge-tree", "--write-tree", "--name-only", "HEAD", head], top, ok=(0, 1, 129))
    if rc:
        raise HoplonError(("it would conflict with your branch in " + ", ".join(out.split("\n\n")[0].split("\n")[1:4])
                           if rc == 1 else "this git can't check a merge first (it needs git 2.38)")
                          + f": nothing was changed; the work is still on {branch}", EXIT_USAGE, "merge")
    sign = any(run_git(["config", where, "--type=bool", "--get", "commit.gpgsign"], top, ok=(0, 1))[1].strip()
               == "true" for where in ("--global", "--local"))       # GIT_SAFE turns signing off: put yours back
    try:
        run_git(["merge", "-q", "--no-edit", *(["-S"] if sign else []), head], top)
    except HoplonError as e:
        if run_git(["rev-parse", "-q", "--verify", "MERGE_HEAD"], top, ok=(0, 1))[0] == 0:
            run_git(["merge", "--abort"], top)          # not expected after merge-tree, but never leave one half done
        raise HoplonError(f"{e}: nothing was changed; the work is still on {branch}", EXIT_USAGE, "merge") from None
    run_git(["branch", "-q", "-d", "--", branch], top)
    return into.strip(), run_git(["rev-parse", "--short", "HEAD"], top)[1].strip()


# --------------------------------------------------------------------------
# Work sessions outside git: a folder that isn't in a repository gets one, either here (git init, with a .gitignore
# you review) or as a private snapshot (a temporary tree) that never touches the folder until you copy work back.
#
# Both start from the same list: every file in the folder, marked w (writable: the model may change it, and you are
# asked before it is copied back), r (read-only: in the snapshot, not to be changed) or - (left out: the model never
# sees it). Files that look secret, and .git folders, are always left out (!). A temporary tree starts with the whole folder
# writable (w ./: only the copy changes, and nothing reaches your folder until you merge) unless the profile's work
# "writable" or what you kept for the project says otherwise; git here starts with everything kept (+).
# hoplon suggests leaving out virtual environments, dependency and build folders, files over SETUP_FILE_BIG and
# folders over SETUP_DIR_BIG; you see the list, as a colour-coded tree, before anything is made.

SETUP_FILE_BIG = 50 * 1024 * 1024      # a file this big is suggested to be left out
SETUP_DIR_BIG = 500 * 1024 * 1024      # ... and a folder this big
SETUP_SKIP = SCAN_SKIP | {"build", "dist"}     # folders suggested to be left out, whatever their size
SETUP_SHOW = 60                         # tree rows shown before the rest is summed up
SETUP_DEPTH = 4                         # folders deeper than this that hold several marks are summed up, not opened
SETUP_MARKS = {"w": "writable", "r": "read-only", "-": "left out", "!": "always left out"}


SECRETS_LINES = 50              # line numbers a secrets report gives for one file, at most


def secret_report(root, values, excused, scanner=None):
    """What a sandboxed run in root would hide, and why, for :secrets and hoplon --secrets: the sandbox's own scan
    (Sandbox.masks), so the list is exactly what a run hides. Each entry has path and why: "content" (it looks like
    it holds secrets; you can mark it), "name" (a secret by its name, a directory such as .ssh, or hoplon's memory:
    always hidden), "git" (a .git directory: its history holds every committed file; always hidden), "endpoint_key" (it holds the endpoint's key:
    always hidden), "unlisted" (a folder hoplon can't list, so can't check: always hidden), or "excused" (you marked it as holding none). A "content" or "excused" file also has size,
    sha256, counts (what looks secret, by kind) and lines (the numbers of the lines that look secret). No text
    from a file is in it. Raises HoplonError if the project is too big to check."""
    box = scanner or Sandbox({"engine": "auto", "image": "", "network": False}, root, lambda *a, **k: None)
    box.excused = excused
    files, dirs = box.masks(values)
    out = [{"path": d, "why": "unlisted" if d in box.unlisted else "git" if d in box.git_dirs else "name", "dir": True}
           for d in dirs]
    for rel in files + [p for p in box.let_through if p not in files]:
        name = rel.rsplit("/", 1)[-1]
        if rel in box.let_through:
            why = "excused"
        elif secret_name(name):
            why = "name"
        else:
            why = "content"
        row = {"path": rel, "why": why}
        if why in ("content", "excused"):
            try:
                fd = os.open(os.path.join(box.root, rel), os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0))
                with os.fdopen(fd, "rb") as f:
                    size = os.fstat(f.fileno()).st_size
                    text = f.read(READ_CAP).decode("utf-8", "replace")
            except OSError:
                out.append(row)
                continue
            if holds_value(text, values):
                row["why"] = "endpoint_key"
                out.append(row)
                continue
            found = [i for i, ln in enumerate(text.splitlines(), 1) if looks_secret(ln, rel)]
            row.update(size=size, sha256=text_digest(text), counts=redact(text, code=is_code(rel))[1],
                       lines=found[:SECRETS_LINES], more_lines=max(len(found) - SECRETS_LINES, 0))
        out.append(row)
    order = {"content": 0, "endpoint_key": 1, "git": 2, "name": 3, "unlisted": 4, "excused": 5}
    return sorted(out, key=lambda r: (order[r["why"]], r["path"]))


LEFTOVER_WALK = 50000           # entries counted for a size, at most


def tree_size(path):
    total, n = 0, 0
    try:
        st = os.lstat(path)
    except OSError:
        return 0
    if not stat.S_ISDIR(st.st_mode):
        return st.st_size
    for dirpath, dirs, files in os.walk(path):
        for name in files + dirs:
            n += 1
            if n > LEFTOVER_WALK:
                return total
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


def human_bytes(n):
    if n is None:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def repo_top(cwd):
    """The top of the git repository cwd is in, or None when it isn't in one."""
    rc, out = run_git(["rev-parse", "--show-toplevel"], cwd, ok=(0, 128))
    return None if rc else os.path.realpath(git_line(out))


def scratch_home():
    return os.path.join(state_home(), "hoplon", "scratch")


def mark_of(rel, rules):
    """The mark the list gives a path (relative, "/"-separated; "" is the folder itself): the rule naming the longest
    part of it wins, so `r ./` then `w src/` makes everything read-only but src. With no rule, read-only."""
    best, mark = -1, "r"
    for m, path, is_dir in rules:
        if path == "" or (is_dir and (rel == path or rel.startswith(path + "/"))) or (not is_dir and rel == path):
            if len(path) > best:
                best, mark = len(path), m
    return mark


def list_path(rel, is_dir):
    """A path as the list writes it: relative, a folder ending in /, quoted only if it has to be."""
    text = (rel + "/" if rel else "./") if is_dir else rel
    return shlex.quote(text)


class Folder:
    """A folder that isn't in a git repository, as a work session would take it: its files and their sizes, which
    look secret, and what hoplon suggests leaving out. box: the sandbox, whose secret check this uses."""

    def __init__(self, root, box, values=(), writable=(), profile=None):
        self.root = os.path.realpath(root)
        self.kept_writable = list(writable)     # [(rel, is_dir)] you kept writable for this project: text() lists them
        self.profile = profile or {}            # the profile's "work" (parse_work): its writable and leave_out fill text()
        self.files = {}             # rel -> size, for every regular file looked at
        self.unscanned = {}         # rel of a folder not looked inside (dependencies, a venv's packages) -> its size
        self.secret = set()         # rels (files and folders) that are always left out, with self.why saying why
        self.secret_dirs = set()    # ... the folders among them
        self.dirs = set()           # every folder looked at, rel ("" is the folder itself)
        self.links = []             # symlinks and other non-regular files: never copied, never followed
        self.why = {}               # rel -> why it is always left out, or why it is suggested to be
        self.suggested = []         # [(rel, is_dir)] hoplon suggests leaving out
        self.scan(box, values)

    def scan(self, box, values):
        seen, stack, venvs = 0, [""], set()
        self.dirs.add("")
        while stack:
            rel = stack.pop()
            try:
                with os.scandir(os.path.join(self.root, rel)) as it:
                    entries = sorted(it, key=lambda e: e.name)
            except OSError:
                continue
            for e in entries:
                seen += 1
                if seen > SANDBOX_SCAN:
                    raise HoplonError(f"the folder has more than {SANDBOX_SCAN} files, too many to check for secrets: "
                                      "start the work session in a smaller folder", EXIT_USAGE, "work_refused")
                r = f"{rel}/{e.name}" if rel else e.name
                try:
                    if e.is_symlink() or not (e.is_dir() or e.is_file()):
                        self.links.append(r)
                    elif e.is_dir():
                        if e.name == ".git":
                            self.secret.add(r)
                            self.secret_dirs.add(r)
                            self.why[r] = "a git folder"
                        elif secret_name(e.name) or r == ".hoplon/memory" or r.endswith("/.hoplon/memory"):
                            self.secret.add(r)
                            self.secret_dirs.add(r)
                            self.why[r] = "looks secret"
                        elif e.name in SCAN_SKIP or (e.name in VENV_PARTS and rel in venvs):
                            self.unscanned[r] = tree_size(e.path)
                            self.dirs.add(r)
                        else:
                            self.dirs.add(r)
                            stack.append(r)
                            if is_plain_file(os.path.join(e.path, "pyvenv.cfg")):
                                venvs.add(r)
                                self.suggested.append((r, True))
                                self.why[r] = "a virtual environment"
                            elif e.name in SETUP_SKIP:
                                self.suggested.append((r, True))
                                self.why[r] = "build output"
                    elif secret_name(e.name) or box.secret_file(e.path, values, r):
                        self.secret.add(r)
                        self.why[r] = "looks secret"
                    else:
                        self.files[r] = e.stat(follow_symlinks=False).st_size
                except OSError:
                    continue
        for r in sorted(self.unscanned):
            if not self.covered(r) and (r, True) not in self.suggested:
                self.suggested.append((r, True))
                self.why.setdefault(r, "dependencies or packages")
        sizes = self.dir_sizes()
        for d in sorted(self.dirs - {""}):
            if sizes[d] > SETUP_DIR_BIG and not self.covered(d):
                self.suggested.append((d, True))
                self.why[d] = f"a folder of {human_bytes(sizes[d])}"
        for f, size in sorted(self.files.items()):
            if size > SETUP_FILE_BIG and not self.covered(f):
                self.suggested.append((f, False))
                self.why[f] = f"a file of {human_bytes(size)}"
        self.suggested.sort()

    def covered(self, rel):
        """Is rel inside a folder already suggested to be left out?"""
        return any(is_dir and rel.startswith(p + "/") for p, is_dir in self.suggested)

    def dir_sizes(self):
        sizes = collections.Counter()
        for f, size in list(self.files.items()) + list(self.unscanned.items()):
            parts = f.split("/")
            for i in range(len(parts)):
                sizes["/".join(parts[:i])] += size
        return sizes

    # -- the list

    def hidden_path(self, rel):
        """Is rel always left out, or inside a folder that is?"""
        return any(rel == x or rel.startswith(x + "/") for x in self.secret)

    def listed(self, rel, is_dir):
        """Is a path a list may name here: in the folder (a file, or a folder looked at), and not always left out?"""
        return (rel == "" and is_dir or rel in self.files or rel in self.dirs) and not self.hidden_path(rel)

    def default_writable(self):
        """Does a temporary tree's list start with the whole folder writable, as hoplon's own default? Only when nothing
        asks otherwise: the profile's work has no "writable" (an empty one means nothing is writable by default), and
        nothing is kept writable for this project. You still review the list; the read-only lists still win."""
        return self.profile.get("writable") is None and not self.kept_writable

    def text(self, mode):
        """The list to review and edit: mode "scratch" (w, r, -) or "init" (+ in the repository, - left out).
        A row earlier in the list wins over a later one for the same path (and a longer path over a shorter one), so
        scratch rows go in this order: what you kept for this project, your profile's, then hoplon's defaults. A path
        that isn't here, or always left out, is not listed from the first two."""
        keep = "r" if mode == "scratch" else "+"
        rows, named, head = [], set(), f"{keep}  ./"
        if mode == "scratch":
            if self.default_writable():
                head = "w  ./"                    # hoplon's default: the whole folder, only ever in the copy
            for p, d in self.kept_writable:       # what you kept writable for this project
                if p and self.listed(p, d):
                    rows.append(f"w  {list_path(p, d)}  # you kept it writable for this project")
                    named.add(p)
            for mark, paths in (("w", self.profile.get("writable")), ("-", self.profile.get("leave_out"))):
                for text in paths or ():          # your profile's work.writable and work.leave_out
                    p, d = work_path(text)
                    if not p:                     # the folder itself: the first row, ahead of hoplon's own
                        if mark == "w":
                            head = "w  ./  # your profile"
                    elif p not in named and self.listed(p, d) and not (mark == "w" and writable_blocked(p)):
                        rows.append(f"{mark}  {list_path(p, d)}  # your profile")
                        named.add(p)
        rows.insert(0, head)
        rows += [f"-  {list_path(p, d)}  # {self.why.get(p, '')}" for p, d in self.suggested if p not in named]
        rows += [f"!  {list_path(p, p in self.secret_dirs)}  # {self.why[p]}"
                 for p in sorted(self.secret)]
        return "\n".join(rows) + "\n"

    def parse(self, text, mode):
        """The rules a list gives: [(mark, rel, is_dir)], marks w, r and - (init: + is r). Raises HoplonError for a
        line hoplon can't use, so nothing starts from a list it misread."""
        rules, allowed = [], ({"w", "r", "-"} if mode == "scratch" else {"+", "r", "-"})
        for n, line in enumerate(text.splitlines(), 1):
            try:
                words = shlex.split(line, comments=True)
            except ValueError as e:
                raise HoplonError(f"line {n} of the list: {e}", EXIT_USAGE, "bad_setup") from None
            if not words or words[0] == "!":
                continue                    # an always-left-out line is there to be seen; changing it does nothing
            if len(words) != 2 or words[0] not in allowed:
                raise HoplonError(f"line {n} of the list: expected a mark ({', '.join(sorted(allowed))}) and one path, "
                                  f"got {show_exact(line.strip())}", EXIT_USAGE, "bad_setup")
            mark, path = ("r" if words[0] == "+" else words[0]), words[1]
            is_dir = path.endswith("/") or path in (".", "./")
            rel = "/".join(p for p in path.split("/") if p not in ("", "."))
            if ".." in rel.split("/") or path.startswith("/"):
                raise HoplonError(f"line {n} of the list: {show_exact(path)} is not inside the folder", EXIT_USAGE,
                                  "bad_setup")
            if rel and rel not in self.files and rel not in self.dirs and rel not in self.secret:
                why = self.new_path_problem(rel, mark)    # not there yet: a file, or with a trailing / a folder, to be made
                if why:
                    raise HoplonError(f"line {n} of the list: {show_exact(path)} {why}", EXIT_USAGE, "bad_setup")
            is_dir = is_dir or rel in self.dirs
            if mark != "-" and any(rel == s or rel.startswith(s + "/") for s in self.secret):
                raise HoplonError(f"line {n} of the list: {show_exact(path)} is always left out "
                                  f"({self.why.get(rel) or 'it is inside a folder that is'})", EXIT_USAGE, "bad_setup")
            rules.append((mark, rel, is_dir))
        return rules

    def new_path_problem(self, rel, mark):
        """Why a path that isn't in the folder yet can't be on the list, or None. It is held to the rules an existing
        path is (a `-` line may name one): nothing named like a secret (by name only: there is no content yet), no .git or .hoplon/memory, and
        nothing in the way of making it (a file, symlink or other non-regular entry where a folder must be)."""
        parts = rel.split("/")
        if mark != "-" and (any(secret_name(p) or p == ".git" for p in parts) or "/.hoplon/memory/" in "/" + rel + "/"):
            return "is always left out (it is named like a secret, or is a .git or memory folder)"
        for i in range(1, len(parts) + 1):
            part = "/".join(parts[:i])
            if part in self.files or part in self.links:
                return "can't be made: a file or symlink is in the way" if i < len(parts) else \
                    "is a symlink or other special file in the folder"
        return None

    def mark(self, rel, rules):
        if any(rel == s or rel.startswith(s + "/") for s in self.secret):
            return "!"
        return mark_of(rel, rules)

    def chosen(self, rules):
        """(files kept, as rel -> size, unscanned folders kept): what a snapshot or the repository will hold."""
        files = {f: s for f, s in self.files.items() if self.mark(f, rules) in ("w", "r")}
        dirs = [d for d in self.unscanned if self.mark(d, rules) in ("w", "r")]
        return files, dirs

    def counts(self, rules):
        """{mark: [files, bytes]} over every file (an unscanned folder counts once, as its size)."""
        out = {m: [0, 0] for m in SETUP_MARKS}
        for f, size in list(self.files.items()) + list(self.unscanned.items()):
            c = out[self.mark(f, rules)]
            c[0] += 1
            c[1] += size
        for s in self.secret:
            out["!"][0] += 1
        return out

    def rows(self, rules, limit=SETUP_SHOW):
        """The folder as a tree for the chat: [{"path", "depth", "mark", "files", "size", "why"}]. A folder whose
        files all have one mark is one row; one with several is opened (down to SETUP_DEPTH), and its own row has
        mark "mixed" with the counts per mark in "marks". After limit rows the rest is one "…" row."""
        entries = collections.defaultdict(list)      # folder -> [(name, rel, is_dir)]
        dirs = set(self.dirs)
        new = set()                                  # paths the list names that aren't in the folder yet
        for mark, rel, is_dir in rules:
            if not rel or rel in self.files or rel in dirs or rel in self.unscanned or rel in self.secret:
                continue
            parts = rel.split("/")
            for i in range(1, len(parts) + 1):       # the folders above it that don't exist either
                part = "/".join(parts[:i])
                if part in new or part in dirs or part in self.files:
                    continue
                last = i == len(parts)
                new.add(part)
                entries[part.rpartition("/")[0]].append((parts[i - 1], part, is_dir or not last))
                if is_dir or not last:
                    dirs.add(part)
        for rel in list(self.files) + list(self.unscanned) + sorted(self.secret):
            parent, _, name = rel.rpartition("/")
            is_dir = rel in self.unscanned or rel in self.secret_dirs
            entries[parent].append((name, rel, is_dir))
        for d in self.dirs - {""}:
            parent, _, name = d.rpartition("/")
            if d not in self.unscanned:
                entries[parent].append((name, d, True))
        marks_under = {}

        def tally(d):
            if d in marks_under:
                return marks_under[d]
            t = collections.Counter()
            size = 0
            for _, rel, is_dir in entries.get(d, []):
                if is_dir and rel in dirs and rel not in self.unscanned:
                    sub, s = tally(rel)
                    t.update(sub)
                    size += s
                else:
                    t[self.mark(rel, rules)] += 1
                    size += self.files.get(rel, self.unscanned.get(rel, 0))
            marks_under[d] = (t, size)
            return marks_under[d]

        rows, more = [], [0]

        def walk(d, depth):
            for name, rel, is_dir in sorted(entries.get(d, []), key=lambda x: (not x[2], x[0])):
                opened = is_dir and rel in dirs and rel not in self.unscanned
                if opened:
                    t, size = tally(rel)
                    files = sum(n for m, n in t.items()) - sum(1 for x in new if x.startswith(rel + "/") and x not in dirs)
                    mark = next(iter(t)) if len(t) == 1 else self.mark(rel, rules) if not t else "mixed"
                else:
                    t, size, files = None, self.files.get(rel, self.unscanned.get(rel, 0)), None
                    mark = self.mark(rel, rules)
                if rel in new and is_dir and not t:
                    files = 0
                if len(rows) >= limit:
                    more[0] += files or 1
                    continue
                row = {"path": rel + ("/" if is_dir else ""), "depth": depth, "mark": mark,
                       "files": files if is_dir else None, "size": size, "why": self.why.get(rel, "")}
                if rel in new:
                    row["new"], row["why"] = True, "new"
                if mark == "mixed":
                    row["marks"] = dict(t)
                rows.append(row)
                if mark == "mixed" and depth + 1 < SETUP_DEPTH:
                    walk(rel, depth + 1)

        walk("", 0)
        if more[0]:
            rows.append({"path": "…", "depth": 0, "mark": "more", "files": more[0], "size": None, "why": ""})
        return rows

    def offer(self, mode, text=None):
        """What a front end shows to set a session up: the list, the tree it gives, and the counts."""
        text = self.text(mode) if text is None else text
        rules = self.parse(text, mode)
        return {"mode": mode, "folder": self.root, "list": text, "rows": self.rows(rules),
                "counts": self.counts(rules), "writable": [p for m, p, _ in rules if m == "w"]}


def setup_lines(rows, counts, mode, color=False):
    """The tree for a terminal: one line per row, a mark first so it reads without colour too."""
    paint = {"w": "\x1b[32m", "r": "", "-": "\x1b[90m", "!": "\x1b[31m", "mixed": "", "more": "\x1b[90m"}
    label = {"w": "w", "r": "r", "-": "–", "!": "!", "mixed": "·", "more": " "} if mode == "scratch" else \
        {"w": "+", "r": "+", "-": "–", "!": "!", "mixed": "·", "more": " "}
    out = []
    for row in rows:
        bits = []
        if row.get("files") is not None:
            bits.append(f"{row['files']} file{'s' if row['files'] != 1 else ''}")
        if row.get("size"):
            bits.append(human_bytes(row["size"]))
        if row["mark"] == "mixed":
            bits.append(", ".join(f"{n} {label[m]}" for m, n in sorted(row.get("marks", {}).items())))
        elif row.get("why"):
            bits.append(row["why"])
        text = f"  {label[row['mark']]} {'  ' * row['depth']}{show_exact(row['path'])}"
        text += f"  ({'; '.join(bits)})" if bits else ""
        out.append(f"{paint[row['mark']]}{text}\x1b[0m" if color and paint[row["mark"]] else text)
    c = counts
    if mode == "scratch":
        out.append(f"  {c['w'][0]} writable · {c['r'][0]} read-only · {c['-'][0]} left out ({human_bytes(c['-'][1])})"
                   f" · {c['!'][0]} always left out")
    else:
        out.append(f"  {c['r'][0] + c['w'][0]} in the repository ({human_bytes(c['r'][1] + c['w'][1])}) · "
                   f"{c['-'][0]} left out ({human_bytes(c['-'][1])}) · {c['!'][0]} always left out")
    return out


SETUP_LEGEND = {"scratch": "w writable (asked before it is copied back) · r read-only · – left out · ! always left out "
                           "(looks secret, or a .git folder)",
                "init": "+ in the repository · – left out (.gitignore) · ! always left out (looks secret, or a .git "
                        "folder)"}

HOPLON_IDENTITY = {"GIT_AUTHOR_NAME": "hoplon", "GIT_AUTHOR_EMAIL": "hoplon@localhost",
                   "GIT_COMMITTER_NAME": "hoplon", "GIT_COMMITTER_EMAIL": "hoplon@localhost"}


def gitignore_line(rel, is_dir):
    """A .gitignore pattern for exactly this path, anchored to the folder."""
    esc = re.sub(r"([*?\[\\!#])", r"\\\1", rel)
    esc = re.sub(r" $", r"\\ ", esc)
    return "/" + esc + ("/" if is_dir else "")


def init_here(folder, rules):
    """Make the folder a git repository: a .gitignore for what is left out (and every secret-looking file), then one
    commit of the rest. Returns (who the commit is by, the .gitignore lines added). Refuses, and undoes the
    repository, if git would commit a file that looks secret."""
    root = folder.root
    out = [gitignore_line(rel, is_dir) for m, rel, is_dir in rules if m == "-" and rel]
    out += [gitignore_line(s, s in folder.secret_dirs) for s in sorted(folder.secret)]
    out += [gitignore_line(link, False) for link in folder.links]
    ignore = os.path.join(root, ".gitignore")
    if os.path.islink(ignore):
        raise HoplonError(".gitignore here is a symlink: hoplon won't write through it", EXIT_USAGE, "work_refused")
    had = os.path.exists(ignore)
    block = ("\n" if had else "") + "# Left out of the repository when hoplon set it up for a work session\n" + \
        "\n".join(out) + "\n"
    made_git = False
    try:
        if out:
            with open(ignore, "a", encoding="utf-8") as f:
                f.write(block)
        run_git(["init", "-q", "--", root], root)
        made_git = True
        run_git(["add", "-A"], root)
        _, staged = run_git(["ls-files", "-z", "--cached"], root)
        bad = [p for p in staged.split("\0") if p and any(p == s or p.startswith(s + "/") for s in folder.secret)]
        if bad:
            raise HoplonError(f"git would commit {show_exact(bad[0])}, which looks secret: nothing was committed",
                              EXIT_USAGE, "work_refused")
        if not [p for p in staged.split("\0") if p]:
            raise HoplonError("nothing would be committed: the list leaves everything out", EXIT_USAGE, "work_refused")
        who = {} if run_git(["config", "user.email"], root, ok=(0, 1))[0] == 0 else HOPLON_IDENTITY
        run_git(["commit", "-q", "--no-verify", "-m", "Initial commit, made by hoplon for a work session"], root,
                env=who)
    except BaseException:
        if made_git:
            shutil.rmtree(os.path.join(root, ".git"), ignore_errors=True)
        if out:
            try:
                if had:
                    with open(ignore, "rb+") as f:
                        f.seek(0, os.SEEK_END)
                        f.truncate(f.tell() - len(block.encode("utf-8")))
                else:
                    os.remove(ignore)
            except OSError:
                pass
        raise
    return ("hoplon <hoplon@localhost>" if who else None), out


class Scratch:
    """A temporary tree: a private git repository under scratch_home() holding a snapshot of the folder's chosen
    files, which a work session then copies as it would your own repository. The folder is only ever written by
    copy_back, which you are asked about first, and only for files marked writable."""

    def __init__(self, home, folder_root, rules, base):
        self.home, self.folder, self.rules, self.base = home, folder_root, rules, base
        self.top = os.path.join(home, "tree")
        self.keys = set()       # endpoint keys no copy-back may carry into the folder (plan)

    @classmethod
    def create(cls, folder, rules, agent=None, session=None):
        files, dirs = folder.chosen(rules)
        if not files and not dirs:
            raise HoplonError("nothing would be in the snapshot: the list leaves everything out", EXIT_USAGE,
                              "work_refused")
        name = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(folder.root)) or "folder"
        try:
            home = os.path.realpath(tempfile.mkdtemp(prefix=f"{name}-", dir=state_directory(ensure_dir(scratch_home()))))
        except OSError as e:
            raise HoplonError(f"can't make the temporary tree under {scratch_home()}: {e.strerror or e}", EXIT_USAGE,
                              "work_refused") from None
        top = os.path.join(home, "tree")
        try:
            os.mkdir(top, 0o700)
            for rel in files:
                cls.copy_in(folder.root, top, rel)
            for d in dirs:      # not looked inside for secrets: as in a sandbox run, a venv's packages aren't
                for base_dir, subdirs, names in os.walk(os.path.join(folder.root, d)):
                    subdirs[:] = [s for s in subdirs if not os.path.islink(os.path.join(base_dir, s))]
                    for n in names:
                        src = os.path.join(base_dir, n)
                        if is_plain_file(src):
                            cls.copy_in(folder.root, top, os.path.relpath(src, folder.root))
            run_git(["init", "-q", "--", top], home)
            run_git(["-c", "core.excludesFile=/dev/null", "add", "-A", "--force"], top)
            run_git(["commit", "-q", "--no-verify", "--allow-empty", "-m",
                     f"Snapshot of {plain_text(folder.root)} for a work session"], top, env=HOPLON_IDENTITY)
            base = run_git(["rev-parse", "HEAD"], top)[1].strip()
            s = cls(home, folder.root, rules, base)
            write_private(os.path.join(home, "scratch.json"),
                          json.dumps({"folder": folder.root, "base": base, "pid": os.getpid(), "created": now(),
                                      "rules": [list(r) for r in rules], **maker_fields(agent, session)}))
        except BaseException:
            shutil.rmtree(home, ignore_errors=True)
            raise
        return s

    @staticmethod
    def copy_in(root, top, rel):
        dest = os.path.join(top, rel)
        os.makedirs(os.path.dirname(dest), mode=0o700, exist_ok=True)
        shutil.copyfile(os.path.join(root, rel), dest, follow_symlinks=False)
        if os.stat(os.path.join(root, rel)).st_mode & 0o111:
            os.chmod(dest, 0o755)

    def writable(self, rel):
        return mark_of(rel, self.rules) == "w"

    def allow(self, rel, is_dir):
        """Mark a file, or a folder and what is under it, writable from now on (the user's decision: Gate.allow_path).
        A rule for the same path is replaced, since the first of two rules of one length would win. Copying back
        follows the list as it is when the session ends."""
        self.rules = [r for r in self.rules if (r[1], r[2]) != (rel, is_dir)] + [("w", rel, is_dir)]

    def writable_paths(self):
        """What the list marks w, as the list writes it ("./" for the whole folder)."""
        return [list_path(p, d) for m, p, d in self.rules if m == "w"]

    def changes(self, head):
        """What the work changed: [(status A/M/D, rel, mark)], from the snapshot to head."""
        _, out = run_git(["diff", "--name-status", "-z", "--no-renames", "--no-ext-diff", self.base, head], self.top)
        words = [w for w in out.split("\0") if w]
        return [(words[i][0], words[i + 1], "w" if self.writable(words[i + 1]) else "r")
                for i in range(0, len(words) - 1, 2)]

    def blob(self, commit, rel):
        """A file's bytes at commit, or None if it isn't there."""
        r = subprocess.run(["git", *GIT_SAFE, "cat-file", "blob", f"{commit}:{rel}"], cwd=self.top,
                           env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
        return r.stdout if r.returncode == 0 else None

    def target(self, rel):
        """Where rel is in the folder, if every folder on the way is a real folder inside it (or not there yet)."""
        path = self.folder
        for part in rel.split("/")[:-1]:
            path = os.path.join(path, part)
            if os.path.islink(path) or (os.path.exists(path) and not os.path.isdir(path)):
                return None
        dest = os.path.join(self.folder, rel)
        return None if os.path.islink(dest) else dest

    def plan(self, head, protected=None, excused=None, keys=()):
        """What copy_back would do: [(status, rel, what)], what being "copy", "delete" or why it won't. protected:
        names -> those of them on your read-only list, which are never copied back. excused: () -> the digests of
        the files you marked as holding no secret (Config.not_secret), which are copied back though they look it.
        keys: the endpoint keys: a file holding one is never copied back. They are remembered, as a later call may
        not have them all (a work session's planner's is gone once it ends)."""
        self.keys |= {k.encode("utf-8", "replace") for k in match_values(keys)}
        out = []
        changes = self.changes(head)
        listed = set(protected([rel for _, rel, _ in changes])) if protected else set()
        for status, rel, mark in changes:
            if mark != "w":
                out.append((status, rel, "read-only: not copied"))
                continue
            if rel in listed:
                out.append((status, rel, "on your read-only list: not copied"))
                continue
            dest = self.target(rel)
            if dest is None:
                out.append((status, rel, "a symlink is in the way: not copied"))
                continue
            why = self.changed_since(dest, rel)
            if why:
                out.append((status, rel, why))
                continue
            new = self.blob(head, rel) if status != "D" else None
            text = new[:WRITE_CAP].decode("utf-8", "replace") if new is not None else ""    # as work_edit reads it
            if new is not None and any(k in new for k in self.keys):
                out.append((status, rel, "the new version holds an endpoint key: not copied"))
                continue
            if new is not None and looks_secret(text, rel) and text_digest(text) not in (excused() if excused else ()):
                out.append((status, rel, "the new version looks secret: not copied"))
                continue
            out.append((status, rel, "delete" if status == "D" else "copy"))
        return out

    def changed_since(self, dest, rel):
        """Why the file in your folder isn't as it was at the snapshot (so it is not copied back), or None."""
        try:
            with open(dest, "rb") as f:
                now_bytes = f.read()
        except FileNotFoundError:
            now_bytes = None
        except OSError as e:
            return f"can't read it in your folder ({e.strerror or e}): not copied"
        if now_bytes != self.blob(self.base, rel):
            return "you changed it in your folder since the snapshot: not copied"
        return None

    def copy_back(self, head, protected=None, excused=None, keys=()):
        """Copy each writable file the work changed into the folder (or delete it), unless you changed it there
        since the snapshot or it is on your read-only list (protected and keys, as for plan). Returns plan(head) as done:
        (done [(status, rel)], skipped [(rel, why)])."""
        done, skipped = [], []
        modes = {}
        _, tree = run_git(["ls-tree", "-r", "-z", head], self.top)
        for entry in tree.split("\0"):
            if entry:
                meta, _, rel = entry.partition("\t")
                modes[rel] = meta.split()[0]
        for status, rel, what in self.plan(head, protected, excused, keys):
            if what not in ("copy", "delete"):
                skipped.append((rel, what))
                continue
            dest = self.target(rel)
            why = "a symlink is in the way: not copied" if dest is None else self.changed_since(dest, rel)
            if why:                 # checked again just before: you may have saved it while others were copied
                skipped.append((rel, why))
                continue
            try:
                if what == "delete":
                    os.remove(dest)
                else:
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    tmp = f"{dest}.hoplon-{secrets.token_hex(4)}"
                    keep = os.stat(dest).st_mode if os.path.exists(dest) else None
                    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                    try:
                        with os.fdopen(fd, "wb") as f:
                            f.write(self.blob(head, rel))
                            f.flush()
                            os.fchmod(f.fileno(), stat.S_IMODE(keep) if keep is not None else
                                      (0o755 if modes.get(rel) == "100755" else 0o644) & ~current_umask())
                        os.replace(tmp, dest)
                    except BaseException:
                        try:
                            os.unlink(tmp)
                        except OSError:
                            pass
                        raise
                done.append((status, rel))
            except OSError as e:
                skipped.append((rel, f"could not be written: {e.strerror or e}"))
        return done, skipped

    def remove(self):
        shutil.rmtree(self.home, ignore_errors=True)


def current_umask():
    mask = os.umask(0)
    os.umask(mask)
    return mask


def scratch_plan_text(plan):
    """copy_back's plan for a person: one line per changed file."""
    sign = {"A": "+", "M": "~", "D": "-"}
    return [f"  {sign.get(st, st)} {show_exact(rel)}: {what}" for st, rel, what in plan]


def checkout_changes(cwd):
    """Uncommitted changes to tracked files in the git repository cwd is in, as git status lists them, or None when
    cwd isn't in a repository. Untracked files aren't counted: a copy never holds them. It runs in your own checkout
    with your own config, as Copy.create does."""
    top = repo_top(cwd)
    if top is None:
        return None
    _, status = run_git(["status", "--porcelain", "--untracked-files=all"], top)
    return [ln for ln in status.splitlines() if not ln.startswith("??")]


class WriteList:
    """What a writing sub-agent's plan lets it write in a git copy, in the terms a temporary tree's list uses: marks w
    and r for paths, the longest part of a path winning, and nothing writable unless the plan says so. (A temporary
    tree has Scratch for this; a git copy holds the whole last commit and has no list of its own.) Only the user
    widens it, and nothing does in a sub-agent's session: it can't ask."""

    def __init__(self, rules):
        self.rules = list(rules)

    def writable(self, rel):
        return mark_of(rel, self.rules) == "w"

    def writable_paths(self):
        return [list_path(p, d) for m, p, d in self.rules if m == "w"]


class Work:
    """A work session in progress: the copy, the task, the approved plan items and the limits."""

    def __init__(self, tree, task, steps, seconds, test, home):
        self.tree, self.task, self.steps, self.seconds, self.test = tree, task, steps, seconds, test
        self.home = home            # the Workdir hoplon goes back to when the session ends
        self.scratch = None         # the temporary tree, when the folder isn't a git repository (Scratch)
        self.listed = None          # a writing sub-agent's list in a git copy (WriteList); None: no list, all writable
        self.setup = None           # what was chosen then: Folder.offer, for the front end to show
        self.goal = None
        self.items = None           # the approved plan: [{"n", "title", "check", "notes", "status", "commit"}]
        self.current = 0            # the item being worked on (0: no plan yet)
        self.used = 0
        self.since = time.monotonic()
        # Each item runs in a fresh context; the planner's context waits meanwhile, and gets a stuck item back.
        self.role = "plan"          # whose context is being sent: "plan", "item" or "review" (the planner, again)
        self.planner = None         # the planner's messages while an item's context runs
        self.reports = []           # finished items: [{"n", "summary", "notes", "commit", "stat", "checks"}]
        self.commits = 0            # items committed this session: the next commit's number is one more, so a new
                                    # plan, which numbers its items afresh, doesn't number the branch's commits afresh
        self.last_check = None      # latest failed finish_item test/check: {"item", "kind", "command", "exit", "ran", "output"}
        self.reviewed = set()       # items the planner has already reviewed in this stretch
        self.swap = None            # (role, hint): a context swap due after the current step's tool results
        self.cleared_at = 0         # tokens in use when old output was last dropped
        self.planner_ep = None      # (Endpoint, Client) the planner's contexts go to, if not the session's own
        self.before = None          # what the session put aside, to be put back when it ends: approved files,
                                    # coding mode, the conversation if the planner is elsewhere, queued attachments
        self.written = set()        # paths written or edited in the copy, from its top: checked at the end, so a
                                    # file git ignores isn't lost with the copy
        self.pending_memories = []  # candidate memories proposed during the work session, reviewed when it ends

    def fresh(self, renew=False):
        """A new item or a fresh attempt: a new budget of steps. renew: the user has just spoken (a message, or the
        plan's approval), so the time without them starts again too; finishing an item doesn't renew it."""
        self.used = 0
        self.reviewed = set()
        if renew:
            self.since = time.monotonic()

    def stuck(self):
        """The current item used its steps, and the planner hasn't reviewed it yet in this stretch."""
        return (self.role == "item" and self.current and self.used >= self.steps
                and self.current not in self.reviewed and time.monotonic() - self.since < self.seconds)

    def limit(self):
        """Why the session must pause now, or None."""
        what = f"item {self.current}" if self.current else "the plan"
        if self.used >= self.steps:
            return f"{what} has used its {self.steps} model steps without being finished"
        if time.monotonic() - self.since >= self.seconds:
            return f"the session has run {self.seconds // 60} min without you"
        return None

    def steps_note(self):
        """After a step: how many steps the current stretch has left, for the model, or None. It is told at
        halfway and over the last few, so a planner proposes its plan and an item finishes before they run out."""
        left = self.steps - self.used
        if left <= 0 or not (left <= max(1, min(WORK_STEPS_WARN, self.steps // 4))
                             or self.steps >= 10 and left == self.steps // 2):
            return None
        last = left == 1
        if self.role == "plan":
            what = "making the plan"
            do = ("call propose_work_plan now, with what you know" if last else
                  "propose the plan with propose_work_plan before they run out")
            after = "each item reads the files it needs, so read only enough to plan"
        elif self.role == "review":
            what = f"reviewing item {self.current}"
            do = ("decide now" if last else "decide before they run out") + \
                 ": finish_item, retry_item with a hint, or propose_work_plan"
            after = "otherwise the session pauses for the user"
        else:
            what = f"item {self.current}"
            do = ("if it does what it says and its tests pass, call finish_item now" if last else
                  "if it does what it says and its tests pass, call finish_item")
            after = "an item that runs out goes back to the planner, with your changes so far"
        head = (f"This is the last step for {what}" if last else
                f"{left} of the {self.steps} steps for {what} are left")
        return f"[hoplon: {head}: {do}; {after}.]"

    def done(self):
        return bool(self.items) and all(it["status"] == "done" for it in self.items)

    def left(self):
        """Seconds the session may still run without the user: a sandboxed run is cut off when they are up."""
        return self.seconds - (time.monotonic() - self.since)

    def info(self):
        return {"branch": self.tree.branch, "base": self.tree.base[:12], "path": self.tree.path,
                "steps_per_item": self.steps, "time_limit": self.seconds, "test": self.test,
                "current": self.current, "items": self.items, "role": self.role,
                "setup": getattr(self, "setup", None),
                "writable": self.scratch.writable_paths() if getattr(self, "scratch", None) else None,
                "planner": ({"endpoint": self.planner_ep[0].name, "model": self.planner_ep[0].model}
                            if self.planner_ep else None)}


def short_title(text, n=COMMIT_TITLE):
    """text cut to n characters at a word, for a commit title."""
    if len(text) <= n:
        return text
    cut = text[:n - 1].rsplit(" ", 1)[0] if " " in text[:n - 1] else text[:n - 1]
    return cut.rstrip(" ,;:.-\u2014") + "\u2026"


def format_reports(reports):
    """Format finished-item reports with git and check evidence ahead of the worker's claims."""
    lines = []
    for r in reports:
        checks = r.get("checks") or []
        tag = (" · " + ", ".join(f"{c['kind']} passed" for c in checks)) if checks else ""
        lines.append(f"- Item {r['n']} ({r['commit']}){tag}")
        if r.get("stat"):
            lines.append("  git stat:")
            lines += ["    " + ln for ln in r["stat"].splitlines()]
        lines.append(f"  worker's claim: {r['summary']}")
        if r.get("notes"):
            lines.append("  worker's notes (unverified claims):")
            lines += ["    " + ln for ln in r["notes"].splitlines()]
    return "\n".join(lines)


def item_brief(work, hint=None, pending=None):
    """The first message of an item's fresh context: the task, the item, and what earlier items left for it.
    pending: `git status --short` of changes not yet committed, which earlier attempts at this item left."""
    it = work.items[work.current - 1]
    parts = [f"Work session. The task:\n\n{work.task}",
             f"You are working on item {it['n']} of {len(work.items)}: {it['title']}"]
    if it.get("check"):
        parts.append("Approved check for this item (runs offline in the sandbox on finish_item; only a new approved "
                     f"plan can change it):\n  {it['check']}")
    if it.get("notes"):
        parts.append("The planner's notes for this item, from what it read while planning (the user saw them with "
                     "the plan; the files are the truth if they disagree):\n" + it["notes"])
    parts.append("This is a fresh context: the conversations about earlier items are gone, but their changes are in "
                 "the working directory, committed. Read the files you need before you change them.")
    if work.reports:
        parts.append("Finished so far (git and check evidence first; each item's summary and notes are the worker's "
                     "own claims — read the files to verify):\n" + format_reports(work.reports))
    if hint:
        parts.append("For this attempt:\n" + hint)
    if pending:
        parts.append("Earlier attempts at this item left these changes, not yet committed (git status):\n"
                     + pending + "\nThey go into this item's commit with yours, so your finish_item summary, which "
                     "becomes its title, must describe the whole item, not only what this attempt changed.")
    parts.append(f"When the item is done and tested, call finish_item with n={it['n']}, and leave notes for the "
                 "items after it.")
    return "\n\n".join(parts)


def prune_bulk(msgs, upto):
    """Drop the bodies of bulky messages before index upto: file contents, command output, and whole files or texts
    the model wrote with write_file or edit_file. They are on disk or can be run again. Returns how many."""
    n = 0
    for m in msgs[:upto]:
        if m.get("_pruned"):
            continue
        if m.get("_bulk"):
            if m.get("role") == "tool":
                m["content"] = "[contents dropped to save room; read again if needed]"
            else:
                first = (m.get("content") or "").split("\n\n[", 1)[0]
                m["content"] = first + "\n\n[attached contents dropped to save room; ask for them again if needed]"
                m.pop("_images", None)
            m["_pruned"] = True
            n += 1
        elif m.get("role") == "assistant" and m.get("tool_calls"):
            calls, changed = json.loads(json.dumps(m["tool_calls"])), False     # history shares the old ones
            for tc in calls:
                f = tc.get("function") or {}
                if f.get("name") not in ("write_file", "edit_file"):
                    continue
                try:
                    a = json.loads(f.get("arguments") or "{}")
                except ValueError:
                    continue
                if not isinstance(a, dict):
                    continue
                for k in ("content", "old_text", "new_text"):
                    if isinstance(a.get(k), str) and len(a[k]) > 200:
                        a[k] = "[dropped to save room; the file is on disk]"
                        changed = True
                f["arguments"] = json.dumps(a, ensure_ascii=False)
            if changed:
                m["tool_calls"] = calls
                m["_pruned"] = True
                n += 1
    return n

# Offered only in coding mode, when the profile gives a sandbox that can run here.
def work_limits(steps, seconds, where):
    """A work session's limits, checked: model steps per plan item, and seconds unattended."""
    if steps is not None and (type(steps) is not int or not 1 <= steps <= WORK_STEPS_MAX):
        raise HoplonError(f"{where}: steps per item must be a number from 1 to {WORK_STEPS_MAX}", EXIT_USAGE, "bad_message")
    if seconds is not None and (type(seconds) is not int or not 60 <= seconds <= WORK_TIME_MAX):
        raise HoplonError(f"{where}: the time limit must be seconds, from 60 to {WORK_TIME_MAX}", EXIT_USAGE, "bad_message")
    return steps, seconds


def writable_blocked(path):
    """Why a path can never be made writable in a work session (by you at the keyboard, or by a profile), or None:
    memory files, .git, hidden and secret-looking names, and a pyvenv.cfg are held to their own rules, which no list
    line changes. "" is the folder itself."""
    parts = split_rel(path) if path else []
    if not parts:
        return None
    if is_memory_path(parts):
        return "memory files are changed only with propose_memory"
    if ".git" in parts:
        return "nothing under .git is written in a work session"
    if is_hidden(parts) or any(secret_name(x) for x in parts):
        return "hidden and secret-looking files keep their own rules, which the list doesn't change"
    if "pyvenv.cfg" in parts:
        return "a pyvenv.cfg changes what the sandbox's secret scan looks at"
    return None


def work_path(text):
    """A path a profile's work lists name, as (rel, is_dir): "./" is the folder itself, a trailing / a folder.
    Raises ValueError saying what is wrong: it must be text, relative, inside the folder (no .. part), one line."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("must be a path")
    if len(text) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise ValueError("must be one short line of text")
    if text.startswith(("/", "~")):
        raise ValueError(f"{show_exact(text)} must be inside the project, not an absolute path")
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if ".." in parts:
        raise ValueError(f"{show_exact(text)} must be inside the project, with no .. in it")
    return "/".join(parts), text.endswith("/") or not parts


def work_paths(data, key, path, allow_root, keep_absent=False):
    """One of a profile's work lists, checked: [path, ...], each inside the project, no repeats, as the list writes them.
    keep_absent: a profile without the key gets None, not [] (for a list whose absence means something)."""
    if keep_absent and key not in data:
        return None
    value = data.get(key, [])
    if not isinstance(value, list) or len(value) > WORK_PATHS_MAX:
        raise HoplonError(f"{path}: work '{key}' must be a list of up to {WORK_PATHS_MAX} paths inside the project",
                          EXIT_PROFILE)
    out = []
    for x in value:
        try:
            rel, is_dir = work_path(x)
        except ValueError as e:
            raise HoplonError(f"{path}: work '{key}': {e}", EXIT_PROFILE) from None
        if not rel and not allow_root:
            raise HoplonError(f"{path}: work '{key}' may not name the whole project (./)", EXIT_PROFILE)
        text = rel + "/" if rel and is_dir else rel or "./"
        if text not in out:
            out.append(text)
    return out


def parse_work(data, path):
    """A profile's "work" object, checked: the defaults for work sessions, and the command that must pass before a
    plan item counts as done."""
    if not isinstance(data, dict):
        raise HoplonError(f"{path}: 'work' must be an object", EXIT_PROFILE)
    unknown = set(data) - WORK_KEYS
    if unknown:
        raise HoplonError(f"{path}: unknown work fields: {', '.join(sorted(unknown))}", EXIT_PROFILE)
    test = data.get("test")
    if test is not None and (not isinstance(test, str) or not test.strip() or "\n" in test or "\x00" in test):
        raise HoplonError(f"{path}: work 'test' must be one command line", EXIT_PROFILE)
    try:
        steps, seconds = work_limits(data.get("steps_per_item"), data.get("time_limit"), path)
    except HoplonError as e:
        raise HoplonError(str(e), EXIT_PROFILE) from None
    planner = data.get("planner")
    if planner is not None:
        if not isinstance(planner, dict) or not planner or set(planner) - {"endpoint", "model"}:
            raise HoplonError(f"{path}: work 'planner' must be an object with 'model', 'endpoint' or both", EXIT_PROFILE)
        ep, model = planner.get("endpoint"), planner.get("model")
        if ep is not None and (not isinstance(ep, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", ep)):
            raise HoplonError(f"{path}: work planner 'endpoint' must be an endpoint's name", EXIT_PROFILE)
        if model is not None and (not isinstance(model, str) or not MODEL_ID.fullmatch(model)):
            raise HoplonError(f"{path}: work planner 'model' must be a model's name", EXIT_PROFILE)
        planner = {"endpoint": ep, "model": model}
    start = data.get("start", WORK_STARTS[0])
    if start not in WORK_STARTS:
        raise HoplonError(f"{path}: work 'start' must be {' or '.join(repr(x) for x in WORK_STARTS)}", EXIT_PROFILE)
    return {"test": test, "steps_per_item": steps or WORK_STEPS, "time_limit": seconds or WORK_TIME,
            "planner": planner, "start": start, "writable": work_paths(data, "writable", path, True, True),
            "data": work_paths(data, "data", path, False), "leave_out": work_paths(data, "leave_out", path, False)}


# --------------------------------------------------------------------------
# Where coding mode refuses to run, and the projects hoplon has worked in (for hoplon --leftovers)

CODING_REFUSED_UNDER_HOME = (".ssh", ".gnupg", ".aws", ".kube", ".docker", ".password-store", ".config/gcloud")


CODING_RISKS = {     # what --coding-anywhere exposes, by the kind of place; shown when it is used
    "home": "every file under your home directory that is not hidden (documents, downloads, every project)",
    "above": "every file under here that is not hidden: your whole home directory, and other people's and the "
             "system's files where you can read them",
    "config": "your endpoint files, every saved session and the audit log; a key file here is read like any other",
    "state": "what hoplon keeps about your projects, the copies its work sessions make of them included",
    "credentials": "the credentials kept here; only the ones hoplon recognises as secrets will still ask",
}


def coding_refusal(cwd):
    """Why coding mode is refused in this directory, as (phrase, kind of place), or None. A project directory
    under your home is fine; these are the places that hold much more than one project. Real paths, compared
    by component."""
    def inside(path, root):
        return path == root or path.startswith(root.rstrip("/") + "/")
    here = os.path.realpath(cwd)
    home = os.path.realpath(os.path.expanduser("~"))
    if here == home:
        return "your home directory", "home"
    if inside(home, here):
        return "a directory that contains your home directory", "above"
    for name, own in (("config", config_home()), ("state", os.path.join(state_home(), "hoplon"))):
        own = os.path.realpath(own)
        if inside(here, own):
            return f"hoplon's own {name} directory", name
        if inside(own, here):
            return f"a directory that holds hoplon's {name} directory", name
    for d in CODING_REFUSED_UNDER_HOME:
        if inside(here, os.path.realpath(os.path.join(home, d))):     # ~/.ssh may be a link to elsewhere
            return f"~/{d}, which holds credentials", "credentials"
    return None


def is_own_copy(path):
    """Is path inside one of the copies hoplon makes itself, for a work session or a temporary tree? They are under
    its state directory, where coding mode is refused, and hold only what was copied into them."""
    here = os.path.realpath(path)
    return any(here.startswith(os.path.realpath(d).rstrip("/") + "/") for d in (work_home(), scratch_home()))


def projects_file():
    return os.path.join(state_home(), "hoplon", "projects.json")


def remember_project(top):
    """Note a repository a work session ran in, so leftovers can look for its hoplon/work-N branches later."""
    path = projects_file()
    try:
        with open(path, encoding="utf-8") as f:
            known = json.load(f)
        known = [k for k in known if isinstance(k, str)] if isinstance(known, list) else []
    except (OSError, ValueError):
        known = []
    if top in known:
        return
    try:
        write_private(path, json.dumps(known + [top]))
    except OSError:
        pass                        # only the listing is poorer for it
