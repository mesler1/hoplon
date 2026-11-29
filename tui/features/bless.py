"""/bless PATH: bless an endpoint, profile, skill, command set, panel or the notify hook without leaving hoplon-tui.

hoplon-tui blesses nothing itself. It opens a tmux popup that runs `hoplon --bless PATH`, the same program you would
run at a terminal: a process of its own with its own terminal, outside the conversation pane and any sandbox. The
review and the question are hoplon's, and so is the answer: you type it in the popup, which neither the model nor any
other pane can reach. When the popup closes, hoplon-tui asks hoplon for fresh listings, so a blessed item shows at once.
"""

import os
import shlex
import subprocess
import sys

from . import Feature

AFTER = 'status=$?; printf "\\nPress Enter to return to hoplon-tui. "; read -r _; exit $status'


def hoplon_argv(core, path):
    """The command the popup runs: hoplon as hoplon-tui runs it, with --bless."""
    base = [core.HOPLON] if os.environ.get("HOPLON_BIN") else [sys.executable, core.HOPLON]
    return base + ["--bless", path]


def popup_command(core, path):
    """One shell command for tmux: the config hoplon-tui's hoplon uses, then hoplon --bless, then a pause to read."""
    env = [f"{k}={os.environ[k]}" for k in ("XDG_CONFIG_HOME", "HOME") if os.environ.get(k)]
    run = shlex.join((["env", *env] if env else []) + hoplon_argv(core, path))
    return f"{run}; {AFTER}"


class Bless(Feature):
    name = "bless"
    commands = {"/bless": "PATH: bless an endpoint, profile, skill, command set, panel or the notify hook, in a popup "
                          "running hoplon --bless"}
    actions = ("bless",)

    def command(self, m, cmd, arg):
        c = self.core
        text = arg.strip()
        if not text:
            m.note("usage: /bless PATH (an endpoint or profile file, or a skill, command set or panel directory)", c.R)
            return
        try:
            words = shlex.split(text)
        except ValueError:
            words = []
        if len(words) != 1:
            m.note("/bless takes one path; quote it if it has spaces", c.R)
            return
        path = os.path.abspath(os.path.expanduser(words[0]))
        if not os.path.exists(path):
            m.note(f"no such file or directory: {c.clean(path)}", c.R)
            return
        m.actions.append(("bless", path))

    def action(self, app, action):
        c, path = self.core, action[1]
        if not app.prompt:
            app.m.note("/bless needs hoplon-tui (it opens a tmux popup); run hoplon --bless PATH at a terminal", c.W)
            return
        cmd = popup_command(c, path).replace("#", "##")          # a popup's command is a tmux format
        code = subprocess.call(["tmux", "display-popup", "-E", "-w", "90%", "-h", "85%", cmd])
        app.m.note(f"hoplon --bless {c.clean(shlex.quote(path))} " +
                   ("blessed it: it is used from now on" if code == 0 else
                    f"ended with code {code}: nothing was blessed"), c.D if code == 0 else c.W)
        feats = (app.m.hello or {}).get("features") or []
        for kind in ("skills", "command_sets", "panels"):          # fresh listings, so the new state shows at once
            if kind in feats:
                app.m.send({"type": kind})
        return code


FEATURE = Bless
