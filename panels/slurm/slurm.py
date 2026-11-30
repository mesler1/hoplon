#!/usr/bin/env python3
"""Slurm panel for hoplon-tui: nodes, partitions, queue, job/node details, and job cancellation (asks first).

Keys: ↑↓/j/k choose · Enter details · / filter · r refresh · i insert · a attach · Esc back · q close.
Unlocked (/panel slurm unlock), the model receives a cluster summary via context() and may call read-only Slurm
queries or cancel_job (which always asks you first).
"""

import os
import pwd
import re
import shutil
import subprocess
import sys
import time

import panelkit as pk

SEARCH = ("/usr/bin", "/usr/local/bin", "/opt/slurm/bin")
BAD = ("down", "drain", "fail", "not_responding", "unk", "maint", "reboot", "inval")
TTL = {"sinfo": 30, "sacct": 30, "squeue": 15}
REFRESH_INTERVAL = 30

USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
PART_RE = re.compile(r"^[A-Za-z0-9_.][A-Za-z0-9_.-]{0,63}$")
JOB_RE = re.compile(r"^[0-9]{1,10}(_[0-9]{1,6})?$")
NODE_RE = re.compile(r"^[A-Za-z0-9_.][A-Za-z0-9_.-]{0,63}$")

SINFO_DOWN_ARGV = ["sinfo", "-R", "-h", "-o", "%N|%T|%E|%u|%H"]
SINFO_NODES_ARGV = ["sinfo", "-N", "-h", "-o", "%N|%P|%T|%C|%m|%E"]
SINFO_PARTS_ARGV = ["sinfo", "-s", "-h", "-o", "%P|%a|%l|%D|%F|%C"]
SQUEUE_FMT = "%i|%P|%j|%u|%T|%M|%D|%R"
SACCT_FORMAT = "--format=JobID,JobName,Partition,State,ExitCode,Elapsed,Start,End,NodeList"


def find_bin(cmd):
    """Find a Slurm binary in HOPLON_SLURM_BIN, PATH, or SEARCH."""
    custom = os.environ.get("HOPLON_SLURM_BIN")
    if custom:
        found = shutil.which(cmd, path=custom)
        if found:
            return found
    found = shutil.which(cmd)
    if found:
        return found
    return shutil.which(cmd, path=os.pathsep.join(SEARCH))


def run_cmd(argv, timeout=15):
    """Execute argv directly without a shell, returning (stdout, None) or (None, error)."""
    exe = find_bin(argv[0])
    if not exe:
        return None, f"{argv[0]} not found"
    try:
        r = subprocess.run([exe, *argv[1:]], capture_output=True, text=True, timeout=timeout, errors="replace")
    except (subprocess.TimeoutExpired, OSError) as e:
        return None, str(e)
    if r.returncode != 0:
        return None, f"exit {r.returncode}: {(r.stderr or r.stdout).strip()[:200]}"
    return r.stdout, None


def current_user():
    try:
        return pwd.getpwuid(os.geteuid()).pw_name
    except KeyError:
        return os.environ.get("USER") or "unknown"


def validate(value, pattern, label):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(f"invalid {label}: {value!r}")
    return value


def rows(output, n):
    """The '|'-separated lines of a command's output with n fields each; the rest are skipped."""
    out = []
    for line in (output or "").splitlines():
        parts = line.split("|")
        if len(parts) >= n:
            out.append([p.strip() for p in parts[:n - 1]] + ["|".join(parts[n - 1:]).strip()])
    return out


def bad(state):
    return any(b in state.lower() for b in BAD)


def parse_nodes(output):
    """sinfo -N lists a node once per partition: one entry per node, partitions joined."""
    nodes = {}
    for name, part, state, cpus, mem, reason in rows(output, 6):
        n = nodes.setdefault(name, {"name": name, "partitions": [], "state": state, "cpus": cpus, "mem": mem,
                                    "reason": "" if reason == "none" else reason})
        if part not in n["partitions"]:
            n["partitions"].append(part)
    return sorted(nodes.values(), key=lambda n: (not bad(n["state"]), n["state"], n["name"]))


def parse_partitions(output):
    return [{"name": p, "avail": a, "limit": lim, "nodes": f} for p, a, lim, _total, f, _cpus in rows(output, 6)]


def parse_queue(output, user):
    jobs = [{"id": i, "partition": p, "name": n, "user": u, "state": s, "time": t, "nodes": d, "reason": r}
            for i, p, n, u, s, t, d, r in rows(output, 8)]
    counts = {}
    for j in jobs:
        counts[j["state"]] = counts.get(j["state"], 0) + 1
    return counts, [j for j in jobs if j["user"] == user]


def matches(text, flt):
    return not flt or flt.lower() in text.lower()


def _plain(lines):
    return "\n".join("".join(t for t, _ in ln) if isinstance(ln, list) else str(ln) for ln in lines)


class Slurm(pk.Panel):
    """Slurm cluster status panel."""

    def __init__(self, user=None, runner=None, clock=None):
        super().__init__("slurm")
        self.user = user or current_user()
        self.runner = runner or run_cmd
        self.clock = clock or time.monotonic
        self.hint = "↑↓ choose · Enter details · / filter · r refresh · i insert · a attach · Esc back · q close"

        self.nodes = None
        self.partitions = None
        self.queue = None
        self.errors = {}
        self.sel = None
        self.flt = ""
        self._acts = []
        self._width = 80
        self._detail = None
        self._detail_target = None
        self._cache = {}
        self._last_refresh = None

        self._offer_all()

    def _offer_all(self):
        self.offer("down_nodes", "Nodes that are down, drained or failing, with reasons.", self._fn_down_nodes)
        self.offer("nodes", "Every node with partition, state, CPUs, memory and reason.", self._fn_nodes)
        self.offer("partitions", "Partition summary: availability, time limit, node and CPU counts.",
                   self._fn_partitions)
        self.offer(
            "queue",
            "Jobs in the Slurm queue, optionally filtered by user and/or partition.",
            self._fn_queue,
            {
                "type": "object",
                "properties": {
                    "user": {"type": "string", "description": "Optional Slurm user name"},
                    "partition": {"type": "string", "description": "Optional Slurm partition name"},
                },
            },
        )
        self.offer(
            "job",
            "Details of one job from scontrol show job.",
            self._fn_job,
            {
                "type": "object",
                "properties": {"id": {"type": "string", "description": "Job ID or array_task ID"}},
                "required": ["id"],
            },
        )
        self.offer(
            "node",
            "Details of one node from scontrol show node.",
            self._fn_node,
            {
                "type": "object",
                "properties": {"name": {"type": "string", "description": "Node name"}},
                "required": ["name"],
            },
        )
        self.offer(
            "jobs_history",
            "Jobs of one user in the last day from sacct (defaults to current user).",
            self._fn_jobs_history,
            {
                "type": "object",
                "properties": {"user": {"type": "string", "description": "Optional Slurm user name"}},
            },
        )
        self.offer(
            "cancel_job",
            "Cancel a Slurm job via scancel.",
            self._fn_cancel_job,
            {
                "type": "object",
                "properties": {"id": {"type": "string", "description": "Job ID or array_task ID to cancel"}},
                "required": ["id"],
            },
            changes=True,
        )

    def _run(self, argv):
        key = tuple(argv)
        ttl = TTL.get(argv[0], 0)
        now = self.clock()
        if ttl > 0 and key in self._cache:
            ts, cached = self._cache[key]
            if now - ts < ttl:
                return cached, None
        out, err = self.runner(list(argv))
        if err is None and ttl > 0:
            self._cache[key] = (now, out)
        return out, err

    def _call_cmd(self, argv):
        out, err = self._run(argv)
        if err is not None:
            raise RuntimeError(err)
        return out

    # -- offered model functions

    def _fn_down_nodes(self, args):
        return self._call_cmd(list(SINFO_DOWN_ARGV))

    def _fn_nodes(self, args):
        return self._call_cmd(list(SINFO_NODES_ARGV))

    def _fn_partitions(self, args):
        return self._call_cmd(list(SINFO_PARTS_ARGV))

    def _fn_queue(self, args):
        argv = ["squeue", "-h"]
        user = args.get("user")
        if user is not None and user != "":
            argv.extend(["-u", validate(user, USER_RE, "user")])
        part = args.get("partition")
        if part is not None and part != "":
            argv.extend(["-p", validate(part, PART_RE, "partition")])
        argv.extend(["-o", SQUEUE_FMT])
        return self._call_cmd(argv)

    def _fn_job(self, args):
        job_id = validate(args.get("id"), JOB_RE, "job id")
        return self._call_cmd(["scontrol", "show", "job", job_id])

    def _fn_node(self, args):
        name = validate(args.get("name"), NODE_RE, "node name")
        return self._call_cmd(["scontrol", "show", "node", name])

    def _fn_jobs_history(self, args):
        user = args.get("user")
        target = self.user if (user is None or user == "") else user
        target = validate(target, USER_RE, "user")
        return self._call_cmd(["sacct", "-u", target, "-X", "-S", "now-1day", "-P", SACCT_FORMAT])

    def _fn_cancel_job(self, args):
        job_id = validate(args.get("id"), JOB_RE, "job id")
        out = self._call_cmd(["scancel", job_id])
        for k in [k for k in self._cache if k[0] in ("squeue", "sacct")]:
            del self._cache[k]
        self.refresh()
        return out.strip() or f"cancelled job {job_id}"

    # -- data refresh & context

    def refresh(self):
        self._last_refresh = self.clock()
        for key, argv in (("nodes", SINFO_NODES_ARGV), ("partitions", SINFO_PARTS_ARGV),
                          ("queue", ["squeue", "-h", "-o", SQUEUE_FMT])):
            out, err = self._run(argv)
            self.errors[key] = err
            if err is None:
                if key == "nodes":
                    self.nodes = parse_nodes(out)
                elif key == "partitions":
                    self.partitions = parse_partitions(out)
                elif key == "queue":
                    self.queue = parse_queue(out, self.user)
        self._update_context()

    def _update_context(self):
        lines, _ = self._render_overview(200, sel=None, flt="")
        self.context(_plain(lines))

    def tick(self):
        now = self.clock()
        if self._last_refresh is None or now - self._last_refresh >= REFRESH_INTERVAL:
            self.refresh()

    # -- rendering

    def _render_overview(self, w, sel, flt):
        lines, acts = [], []

        def add(segs, act=None):
            lines.append(segs)
            acts.append(act)

        def head(title):
            if lines:
                add([])
            add([(title, pk.ACCENT)])

        for name in ("nodes", "partitions", "queue"):
            if self.errors.get(name):
                add([(pk.fit(f"{name}: {pk.clean(self.errors[name])}", w), pk.RISK)])

        all_nodes = self.nodes or []
        shown_nodes = [n for n in all_nodes if matches(n["name"] + " " + n["state"] + " " + n["reason"], flt)]
        head(f"NODES ({len(all_nodes)})" + (f" matching {pk.clean(flt)}" if flt else ""))
        if self.nodes is None:
            add([("loading…", pk.QUIET)])
        by_state = {}
        for n in all_nodes:
            by_state[n["state"]] = by_state.get(n["state"], 0) + 1
        if by_state:
            add([(pk.fit(" · ".join(f"{k} {v}" for k, v in sorted(by_state.items())), w), pk.QUIET)])
        for n in shown_nodes:
            if not bad(n["state"]) and not flt:
                continue
            mark = ">" if sel == len(lines) else " "
            reason = f"  {n['reason']}" if n["reason"] else ""
            add([(mark, pk.ACCENT), (pk.fit(pk.clean(n["name"]), 16).ljust(16), ""),
                 (pk.fit(pk.clean(n["state"]), 12).ljust(12), pk.RISK if bad(n["state"]) else pk.GOOD),
                 (pk.fit(pk.clean(reason), max(w - 30, 1)), pk.QUIET)], ("node", n["name"]))

        head("PARTITIONS")
        for p in self.partitions or []:
            add([(pk.fit(f" {pk.clean(p['name']):14} {pk.clean(p['avail']):6} {pk.clean(p['limit']):12} "
                         f"nodes a/i/o/t {pk.clean(p['nodes'])}", w), "" if p["avail"] == "up" else pk.RISK)])

        head("QUEUE")
        if self.queue is None:
            add([("loading…", pk.QUIET)])
        else:
            counts, mine = self.queue
            summary = " · ".join(f"{pk.clean(k).lower()} {v}" for k, v in sorted(counts.items())) or "empty"
            add([(pk.fit(" " + summary, w), "")])
            head(f"MY JOBS ({pk.clean(self.user)})")
            shown_jobs = [j for j in mine if matches(" ".join(j.values()), flt)]
            if not shown_jobs:
                add([(" none", pk.QUIET)])
            for j in shown_jobs:
                mark = ">" if sel == len(lines) else " "
                add([(mark, pk.ACCENT), (pk.fit(pk.clean(j["id"]), 12).ljust(12), ""),
                     (pk.fit(pk.clean(j["state"]), 10).ljust(10), pk.WAITING if j["state"] == "PENDING" else pk.GOOD),
                     (pk.fit(f"{pk.clean(j['name'])} {pk.clean(j['time'])} {pk.clean(j['reason'])}",
                             max(w - 23, 1)), pk.QUIET)], ("job", j["id"]))
        return lines, acts

    def lines(self, w):
        self._width = w
        if self._detail is not None:
            title, text = self._detail
            out = [[(pk.fit(pk.clean(title), w), pk.ACCENT)]]
            for ln in text.splitlines():
                out.append([(pk.fit(pk.clean(ln), w), "")])
            self._acts = [None] * len(out)
            return out
        out, self._acts = self._render_overview(w, self.sel, self.flt)
        return out

    # -- interaction

    def selected(self):
        if self.sel is not None and 0 <= self.sel < len(self._acts):
            return self._acts[self.sel]
        return None

    def _move(self, step):
        _, self._acts = self._render_overview(self._width, self.sel, self.flt)
        idx = [i for i, a in enumerate(self._acts) if a]
        if not idx:
            self.sel = None
            return
        if self.sel not in idx:
            self.sel = idx[0] if step > 0 else idx[-1]
        else:
            self.sel = idx[max(0, min(len(idx) - 1, idx.index(self.sel) + step))]

    def _fetch_detail(self, kind, ident):
        try:
            if kind == "node":
                ident = validate(ident, NODE_RE, "node name")
                argv = ["scontrol", "show", "node", ident]
            else:
                ident = validate(ident, JOB_RE, "job id")
                argv = ["scontrol", "show", "job", ident]
        except ValueError as e:
            self.msg = str(e)
            return
        out, err = self._run(argv)
        self._detail_target = (kind, ident)
        self._detail = (f"{kind} {ident}", err if err is not None else out)

    def _open_detail(self):
        act = self.selected()
        if act:
            self._fetch_detail(act[0], act[1])

    def click(self, row):
        if self._detail is None and 0 <= row < len(self._acts) and self._acts[row]:
            self.sel = row
            self._open_detail()

    def key(self, k):
        if k in ("q", "Q"):
            return False
        if k == "\x1b":
            if self._detail is not None:
                self._detail = None
                self._detail_target = None
            elif self.flt:
                self.flt = ""
                self.sel = None
            return True
        if k == "r":
            self._cache.clear()
            self.refresh()
            if self._detail_target is not None:
                self._fetch_detail(*self._detail_target)
            return True
        if k == "/":
            ask = getattr(self, "ask", None)
            if ask is not None:
                self.flt = ask("filter: ")
                self._detail = None
                self._detail_target = None
                self.sel = None
            return True
        if k == "a":
            if self._detail is not None:
                self.attach(f"Slurm {self._detail[0]}", self._detail[1])
            else:
                lines, _ = self._render_overview(200, None, self.flt)
                self.attach("Slurm overview", _plain(lines))
            return True
        if self._detail is not None:
            return True
        if k in (pk.curses.KEY_UP, "k"):
            self._move(-1)
        elif k in (pk.curses.KEY_DOWN, "j"):
            self._move(1)
        elif k in ("\n", "\r", pk.curses.KEY_ENTER):
            self._open_detail()
        elif k == "i":
            act = self.selected()
            if act:
                self.insert(act[1])
        return True


if __name__ == "__main__":
    sys.exit(pk.run(Slurm()))
