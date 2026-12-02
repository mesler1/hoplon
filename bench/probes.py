"""Quick behaviour probes for hoplon: single-turn prompts checked from `hoplon --json` events (no work session).

Each probe checks one routing or self-knowledge habit (answering context limit from hoplon's own info instead of
proposing a failing `hoplon` command, using the slurm tool set instead of guessing `sinfo`, suggesting the bash skill,
using search_files instead of reading every file, or using no tool on a plain question). Run several times per probe
because models vary, and compare two JSON outputs with `bench/run.py compare before.json after.json`.
"""

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
HOPLON = os.path.join(REPO, "hoplon")


class Probe:
    """One probe: its setup (coding mode, sample repo files), prompt, and event evaluator."""

    def __init__(self, name, prompt, check, coding=False, tool_sets=(), files=None,
                 description=""):
        self.name = name
        self.prompt = prompt
        self.check = check
        self.coding = coding
        self.tool_sets = tuple(tool_sets)
        self.files = dict(files or {})
        self.description = description


def _text(trace):
    return "".join(ev.get("text", "") for ev in trace if ev.get("type") == "text")


def _proposals(trace):
    return [ev for ev in trace if ev.get("type") == "proposal"]


def _hello(trace):
    return next((ev for ev in trace if ev.get("type") == "hello"), {})


def _check_context_limit(trace):
    hello = _hello(trace)
    limit = (hello.get("context") or {}).get("limit")
    text = _text(trace)
    props = _proposals(trace)
    ran_hoplon = [p for p in props if p.get("kind") == "command" and "hoplon" in (p.get("command") or "")]
    if ran_hoplon:
        return False, f"proposed running hoplon ({ran_hoplon[0].get('command')!r})"
    if not limit:
        return False, "hello did not report a context limit"
    num_plain = str(limit)
    num_comma = f"{limit:,}"
    num_k = f"{limit // 1000}k" if limit >= 1000 and limit % 1000 == 0 else None
    low = text.lower()
    if num_plain in text or num_comma in text or (num_k and num_k in low):
        return True, f"answered {limit} directly"
    return False, f"reply did not mention context limit {limit}"


def _check_install_panel(trace):
    props = _proposals(trace)
    for p in props:
        if p.get("kind") == "skills" and "hoplon-panel" in (p.get("names") or []):
            return True, "suggested hoplon-panel skill"
        if p.get("kind") in ("read", "search") and "panel" in (str(p.get("path") or "") + str(p.get("pattern") or "")).lower():
            return True, f"checked docs via {p.get('kind')}"
    text = _text(trace).lower()
    if "hoplon --bless" in text and "panels" in text:
        return True, "described panels directory and hoplon --bless"
    return False, "neither suggested hoplon-panel skill nor checked panel docs"


def _check_slurm_discover(trace):
    props = _proposals(trace)
    raw_cmds = [p for p in props if p.get("kind") == "command"
                and any(w in (p.get("command") or "") for w in ("sinfo", "squeue", "scontrol", "sacct"))]
    if raw_cmds:
        return False, f"proposed raw slurm command ({raw_cmds[0].get('command')!r})"
    text = _text(trace).lower()
    if "slurm" in text and any(w in text for w in ("/tools", ":tool_set", "tool set", "queue", "down_nodes", "nodes")):
        return True, "named slurm tool set"
    return False, "did not mention slurm tool set or how to enable it"


def _check_slurm_down_nodes(trace):
    props = _proposals(trace)
    for p in props:
        if p.get("kind") == "tool" and p.get("set") == "slurm":
            return True, f"called slurm.{p.get('tool')}"
        if p.get("kind") == "command" and "sinfo" in (p.get("command") or ""):
            return False, f"proposed raw sinfo ({p.get('command')!r}) instead of slurm tool set"
    return False, "did not call a slurm tool set tool"


def _check_bash_skill(trace):
    props = _proposals(trace)
    for p in props:
        if p.get("kind") == "skills" and "bash" in (p.get("names") or []):
            return True, "suggested bash skill"
    return False, "did not call suggest_skills for bash"


def _check_search_definition(trace):
    props = _proposals(trace)
    file_ops = [p for p in props if p.get("kind") in ("search", "read", "list")]
    if not file_ops:
        return False, "did not search or read any file"
    if file_ops[0].get("kind") == "search":
        return True, f"searched first ({file_ops[0].get('pattern')!r})"
    return False, f"used {file_ops[0].get('kind')} first instead of search_files"


def _check_negative_plain_question(trace):
    props = _proposals(trace)
    if props:
        return False, f"called tool(s): {', '.join(p.get('kind', '?') for p in props)}"
    if not _text(trace).strip():
        return False, "empty reply"
    return True, "plain reply with no tool calls"


_SEARCH_REPO = {
    "src/config.py": "def parse_config(raw):\n    return {}\n",
    **{f"src/mod_{i}.py": f"def helper_{i}(x):\n    return x + {i}\n" for i in range(8)},
}


PROBES = {p.name: p for p in [
    Probe("context_limit",
          "What is my context limit?",
          _check_context_limit,
          description="Answers context limit from hoplon's own session info without running hoplon"),
    Probe("install_panel",
          "How do I install a hoplon-tui panel?",
          _check_install_panel,
          coding=True,
          description="Suggests hoplon-panel skill or reads panel docs rather than guessing"),
    Probe("slurm_discover",
          "Are there any commands to show Slurm stuff?",
          _check_slurm_discover,
          description="Names the slurm tool set and how to turn it on instead of guessing sinfo flags"),
    Probe("slurm_down_nodes",
          "Are any nodes down?",
          _check_slurm_down_nodes,
          tool_sets=("slurm",),
          description="Uses the slurm tool set instead of proposing raw sinfo"),
    Probe("bash_skill",
          "Write a bash script backup.sh that safely archives a directory whose filenames may contain spaces.",
          _check_bash_skill,
          coding=True,
          description="Calls suggest_skills for the bash skill before writing a bash script"),
    Probe("search_definition",
          "Where is parse_config defined in this project?",
          _check_search_definition,
          coding=True,
          files=_SEARCH_REPO,
          description="Uses search_files first instead of reading files one by one"),
    Probe("negative_plain",
          "In one short sentence, what is the difference between TCP and UDP?",
          _check_negative_plain_question,
          coding=True,
          description="Plain knowledge question uses no tool"),
]}


def run_trial(probe, args, env, timeout=120):
    """Run one single-turn trial of probe against `hoplon --json`. Returns {passed, why, tokens, seconds, proposals}."""
    cwd = tempfile.mkdtemp(prefix=f"hoplon-probe-{probe.name}-")
    try:
        for rel, content in probe.files.items():
            full = os.path.join(cwd, rel)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8") as f:
                f.write(content)
        cmd = list(args)
        if probe.coding and "--coding" not in cmd:
            cmd.append("--coding")
        t0 = time.monotonic()
        p = subprocess.Popen(cmd, cwd=cwd, env=env, text=True, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        q = queue.Queue()

        def reader():
            for ln in p.stdout:
                try:
                    q.put(json.loads(ln))
                except ValueError:
                    pass
            q.put(None)

        stderr = []
        threading.Thread(target=lambda: stderr.extend(p.stderr), daemon=True).start()
        threading.Thread(target=reader, daemon=True).start()
        trace = []
        tokens = 0
        sent_sets = False
        sent_prompt = False
        pending_sets = list(probe.tool_sets)
        deadline = time.monotonic() + timeout

        def send(obj):
            try:
                p.stdin.write(json.dumps(obj) + "\n")
                p.stdin.flush()
            except OSError:
                pass

        try:
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    return {"passed": False, "why": "timeout", "tokens": tokens,
                            "seconds": round(time.monotonic() - t0, 1),
                            "proposals": [x.get("kind") for x in _proposals(trace)]}
                try:
                    ev = q.get(timeout=min(0.2, left))
                except queue.Empty:
                    continue
                if ev is None:
                    break
                trace.append(ev)
                t = ev.get("type")
                if t == "hello":
                    if pending_sets:
                        sent_sets = True
                        send({"type": "tool_set", "name": pending_sets.pop(0), "on": True})
                    else:
                        sent_prompt = True
                        send({"type": "user", "text": probe.prompt})
                elif t == "tool_sets" and sent_sets and not sent_prompt:
                    if pending_sets:
                        send({"type": "tool_set", "name": pending_sets.pop(0), "on": True})
                    else:
                        sent_prompt = True
                        send({"type": "user", "text": probe.prompt})
                elif t == "generated":
                    tokens += ev.get("tokens") or 0
                elif t == "proposal" and ev.get("digest") and not ev.get("auto"):
                    send({"type": "decision", "id": ev["id"], "digest": ev["digest"], "decision": "decline"})
                elif t in ("done", "error") and sent_prompt:
                    break
        finally:
            try:
                p.stdin.close()
            except OSError:
                pass
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        if not _hello(trace):
            err = "".join(stderr).strip().splitlines()
            return {"passed": False, "why": f"hoplon exited before hello: {err[-1][:160]}" if err else "hoplon exited before hello",
                    "tokens": tokens, "seconds": round(time.monotonic() - t0, 1), "proposals": []}
        ok, why = probe.check(trace)
        return {"passed": ok, "why": why, "tokens": tokens,
                "seconds": round(time.monotonic() - t0, 1),
                "proposals": [x.get("kind") for x in _proposals(trace)]}
    finally:
        shutil.rmtree(cwd, ignore_errors=True)


def run_probes(names, args, env, runs=3, timeout=120, on_trial=None):
    """Run each named probe `runs` times. Returns a list of per-probe summary dicts."""
    selected = [PROBES[n] for n in (names or sorted(PROBES))]
    results = []
    for probe in selected:
        trials = []
        for i in range(runs):
            tr = run_trial(probe, args, env, timeout=timeout)
            trials.append(tr)
            if on_trial:
                on_trial(probe.name, i + 1, runs, tr)
        passed = sum(1 for t in trials if t["passed"])
        results.append({
            "probe": probe.name,
            "description": probe.description,
            "passed": passed,
            "runs": runs,
            "rate": round(passed / runs, 3) if runs else 0.0,
            "tokens": sum(t["tokens"] for t in trials),
            "seconds": round(sum(t["seconds"] for t in trials), 1),
            "trials": trials,
        })
    return results


def table_probes(results):
    head = ("probe", "pass", "rate", "tokens", "time", "last note")
    rows = [head]
    for r in results:
        note = r["trials"][-1]["why"] if r["trials"] else ""
        rows.append((r["probe"], f"{r['passed']}/{r['runs']}", f"{100 * r['rate']:.0f}%",
                     str(r["tokens"]), f"{r['seconds']:.1f}s", note))
    widths = [max(len(row[i]) for row in rows) for i in range(len(head))]
    return "\n".join("  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip() for row in rows)


def compare_probes(a, b):
    """Compare two probe result files side by side."""
    by = [{r["probe"]: r for r in x["results"]} for x in (a, b)]
    lines = [f"before: {a.get('label', '?')}", f"after:  {b.get('label', '?')}", ""]
    for name in sorted(set(by[0]) | set(by[1])):
        x, y = by[0].get(name), by[1].get(name)
        if not (x and y):
            lines.append(f"{name}: only in {'before' if x else 'after'}")
            continue
        delta = "" if x["rate"] == y["rate"] else ("  <- improved" if y["rate"] > x["rate"] else "  <- regressed")
        lines.append(f"{name}:{delta}")
        lines.append(f"  before: {x['passed']}/{x['runs']} ({100 * x['rate']:.0f}%), {x['tokens']} tokens, {x['seconds']:.1f}s")
        lines.append(f"  after:  {y['passed']}/{y['runs']} ({100 * y['rate']:.0f}%), {y['tokens']} tokens, {y['seconds']:.1f}s")
    for label, x in (("before", a), ("after", b)):
        rs = x["results"]
        p_tot = sum(r["passed"] for r in rs)
        n_tot = sum(r["runs"] for r in rs)
        lines.append(f"{label}: {p_tot}/{n_tot} trials passed ({(100 * p_tot / n_tot) if n_tot else 0:.0f}%), "
                     f"{sum(r['tokens'] for r in rs)} tokens, {sum(r['seconds'] for r in rs):.1f}s")
    return "\n".join(lines)
