"""/sandbox: where hoplon runs, where your commands run, and the model's sandbox, in full.
/sandbox shell opens a user-started interactive shell in the same container as run_in_sandbox, in a tmux popup.
"""

import os
import shlex
import subprocess
import sys

from running import start_dir

from . import Feature


def sandbox_shell_argv(core, spec):
    """The command the popup runs: hoplon --sandbox-shell matching the session's profile, network, modules and work copy."""
    argv = [core.HOPLON] if os.environ.get("HOPLON_BIN") else [sys.executable, core.HOPLON]
    argv.append("--sandbox-shell")
    if spec.get("profile"):
        argv += ["-p", spec["profile"]]
    if spec.get("endpoint"):
        argv += ["-e", spec["endpoint"]]
    if spec.get("modules"):
        argv.append("--modules")
    if spec.get("same_path"):
        argv.append("--same-path")
    if spec.get("network") is not None:
        argv += ["--sandbox-network", "on" if spec["network"] else "off"]
    if spec.get("root"):
        argv += ["--sandbox-root", spec["root"]]
    if spec.get("fixtures"):
        argv += ["--sandbox-fixtures", spec["fixtures"]]
    argv += [f"--sandbox-read-only={p}" for p in spec.get("read_only") or ()]     # this session's marks
    return argv


def popup_command(core, spec):
    """One shell command for tmux display-popup: preserves XDG_CONFIG_HOME/HOME and runs hoplon --sandbox-shell."""
    env = [f"{k}={os.environ[k]}" for k in ("XDG_CONFIG_HOME", "HOME") if os.environ.get(k)]
    return shlex.join((["env", *env] if env else []) + sandbox_shell_argv(core, spec))


class SandboxInfo(Feature):
    name = "sandbox"
    commands = {"/sandbox": "[shell]: where hoplon and your commands run, and the model's sandbox; "
                            "/sandbox shell opens a shell in it"}
    actions = ("sandbox_shell",)

    def command(self, m, cmd, arg):
        c = self.core
        clean, note = c.clean, m.note
        h = m.hello
        if h is None:
            note("hoplon hasn't said hello yet", c.W)
            return
        arg = arg.strip()
        if arg == "shell":
            self._start_shell(m)
            return
        if arg:
            note("usage: /sandbox or /sandbox shell", c.R)
            return
        sb = h.get("sandbox")
        if sb:
            name = clean(sb.get("name", "?") if isinstance(sb, dict) else sb)
            note(f"hoplon: in the {name} sandbox (it says so in its hello: an indicator, not a guarantee)", c.D)
            if isinstance(h.get("unsupported"), str):
                note("  NOT SUPPORTED: " + clean(h["unsupported"]), c.R)
        else:
            note("hoplon: not sandboxed: it runs directly on this machine, as you")
            note("  sandbox/run hoplon runs it in a podman sandbox, which is not a supported way to run it "
                 "(the model's sandboxed runs fail there); sandbox/run shell opens a shell in that one")
        note("your commands: " + (f"run {clean(m.shell_where)} when you approve them" if m.shell_where
                                  else "shown for you to run in your own shell"))
        if h.get("proc_hidden") is False:
            note("  other users on this host can see the command lines of "
                 "what runs there (/proc has no hidepid): keep secrets out of commands", c.W)
        r = m.runner
        if not r:
            note("the model's sandbox: none (the profile has no 'sandbox')", c.Q)
        elif r.get("problem"):
            note(f"the model's sandbox can't run here: {clean(r['problem'])}", c.R)
        else:
            parts = [clean(r.get("engine") or "podman"), (f"image {clean(r['image'])}" if r.get("image") else "this host's OS (/usr and /etc, read-only)"),
                     "network ON (each run asks)" if r.get("network") else "offline"]
            for key, label in (("timeout", "s time limit"), ("memory", " memory"), ("pids", " processes")):
                if r.get(key) is not None:
                    parts.append(f"{clean(r[key])}{label}")
            note("the model's sandbox: " + ", ".join(parts), c.W if r.get("network") else c.D)
            note("  it runs on a throwaway copy of the project, with secret-looking files hidden, and can write "
                 "nothing else of yours (only the copy and its own /tmp)"
                 + ("" if m.coding else "; it is used in coding mode (/coding on)"))
            if r.get("same_path") and r.get("work_dir"):
                note(f"  working directory: {clean(r['work_dir'])} (same path as the project)")
            if r.get("modules"):
                mounts = r.get("module_mounts") or []
                vars_ = r.get("module_vars") or []
                note("  module trees (ro): " + (", ".join(clean(x) for x in mounts) if mounts else "none detected"))
                if vars_:
                    note("  module variables:  " + ", ".join(clean(x) for x in vars_))
                for p, why in r.get("module_skipped") or []:
                    note(f"  module skipped:    {clean(p)} ({clean(why)})", c.W)
            note("  /network on|off switches its network for this session; /view sandbox (or Alt+v) watches runs "
                 "live; /sandbox shell opens a shell in it")
        card = m.running_card()
        if card:
            note(f"RUNNING {clean(card.id)} for {card.elapsed()}s: "
                 + ("Ctrl-C or /stop stops it" if card.stoppable else
                    "this hoplon can't stop it; it ends at its time limit"), c.W)

    def _start_shell(self, m):
        c = self.core
        r = m.runner
        if not r:
            m.note("no sandbox: the profile has no 'sandbox'", c.R)
            return
        if r.get("problem"):
            m.note(f"the model's sandbox can't run here: {c.clean(r['problem'])}", c.R)
            return
        h = m.hello or {}
        work_feat = next((f for f in m.features if f.name == "work"), None)
        fx_feat = next((f for f in m.features if f.name == "fixtures"), None)
        work_root = (work_feat.info or {}).get("path") if work_feat else None
        # what you marked read-only for this session, as hoplon last said it: the shell mounts it read-only too
        perm_feat = next((f for f in m.features if f.name == "permissions"), None)
        places = (perm_feat.info or {}).get("files") if perm_feat else None
        folder = places[0] if isinstance(places, list) and places and isinstance(places[0], dict) else {}
        marked = [x["pattern"] for x in folder.get("read_only") or [] if isinstance(x, dict)
                  and x.get("source") == "this session" and isinstance(x.get("pattern"), str)]
        fx_info = (fx_feat.info or {}) if fx_feat else {}
        fx_dir = fx_info.get("dir") if fx_info.get("approved") else None
        spec = {
            "profile": (h.get("profile") or {}).get("name"),
            "endpoint": (h.get("endpoint") or {}).get("name"),
            "network": bool(r.get("network")),
            "modules": bool(r.get("modules")),
            "same_path": bool(r.get("same_path")),
            "cwd": h.get("cwd") or os.getcwd(),
            "root": work_root if isinstance(work_root, str) and work_root else None,
            "fixtures": fx_dir if isinstance(fx_dir, str) and fx_dir else None,
            "read_only": marked,
        }
        m.actions.append(("sandbox_shell", spec))

    def action(self, app, action):
        c, spec = self.core, action[1]
        if not app.prompt:
            app.m.note("/sandbox shell needs hoplon-tui (it opens a tmux popup); run hoplon --sandbox-shell at a terminal",
                       c.W)
            return None
        cmd = popup_command(c, spec).replace("#", "##")         # a popup's command is a tmux format
        cwd = spec.get("cwd") or os.getcwd()
        code = subprocess.call(["tmux", "display-popup", "-E", "-w", "90%", "-h", "85%", "-d", start_dir(cwd),
                                "-T", " sandbox shell ", cmd])
        app.m.note("sandbox shell closed" if code == 0 else f"sandbox shell exited with code {code}",
                   c.Q if code == 0 else c.W)
        return code


FEATURE = SandboxInfo
