#!/usr/bin/env python3
"""hoplon-tui conversation pane: a coding-agent front end for `hoplon --json`.

One scrolling conversation with the model's reply streaming in, an input box at the bottom,
slash commands, and approval prompts that take the input box's place while hoplon waits.
hoplon decides what needs approval and enforces every rule; this program shows proposals and
returns the user's answers, nothing more.

Usage: conversation.py [hoplon options such as -p PROFILE -e ENDPOINT -S SESSION]
Standard library only; Python 3.10 or newer.
"""

import argparse
import curses
import hashlib
import json
import locale
import os
import queue
import re
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import palette  # noqa: E402
import running  # noqa: E402
from dock import NAME, Dock  # noqa: E402
from features import disabled_names, load as load_features, shown_model, tui_setting  # noqa: E402
from ipc import Hub  # noqa: E402
from recorder import Recorder, ago, fifo_path, label, trim  # noqa: E402

HOPLON = os.environ.get("HOPLON_BIN") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                                    "hoplon")
HOST_OS = "this host's OS"     # what a sandbox with no image runs on
CARD_BODY_LINES = 12
WRITER_CARD_LINES = 24         # a writing sub-agent's card is the plan you approve: room for its whole list and checks
OUTPUT_LINES = 8               # last lines of a sandboxed run's output shown in its card
INPUT_MAX_LINES = 8
CMD_LINES = 4                  # lines of a command shown in a run question; a longer one is viewed in full first
MENU_KEYS = 9                  # Alt+1 .. Alt+9 open the menus of the newest command proposals, Alt+1 the newest

COMMANDS = {
    "/help": "show this help",
    "/coding": "on|off: let the model read and list files here without asking",
    "/network": "[on|off]: the sandbox's network, for this session (on: each sandboxed run asks)",
    "/skills": "list skills; * marks the ones in use",
    "/skill": "NAME on|off: use a blessed skill from the next message on, or stop",
    "/run": "[ID]: review and run a proposed command in the shell pane (the latest by default)",
    "/share": "[N|mark|all]: send shell output, reviewed first or as it is: the last command, command N, from the "
              "mark, or all",
    "/history": "list the commands run in the shell pane, numbered for /share N (also in the info panel)",
    "/mark": "shell context starts at the shell's current prompt (or right-click a line in the shell)",
    "/shell": "show the shell and move there (Ctrl-` hides it again)",
    "/panel": "show or hide the right column (the info panel, tool set panes and your panels, as tabs); "
              "/panel NAME opens one of your panels",
    "/tab": "[NAME]: the next tab in the right column, or the one named",
    "/view": "[NAME]: the next tab in the conversation column (chat, sandbox, audit, …), or the one named (also Alt+v)",
    "/audit": "open the audit log timeline tab in the conversation column",
    "/plan": "[clear]: show the approved plan, or drop it so everything asks again",
    "/stop": "stop the sandboxed run going on now, the command a card started in the shell pane, or hoplon's turn "
             "(Ctrl-C on an empty input does the same)",
    "/limit": "[off|SECONDS]: the time limit of the card's command in the shell pane (a plan step's is live_timeout)",
    "/compact": "shrink the conversation when the context is getting full",
    "/log": "[unlock|lock]: let the model query audit metadata (requests, 429s, errors) for this session",
    "/context": "show how full the context is",
    "/clear": "start over: the model forgets this conversation, and the screen clears (the saved session keeps it)",
    "/quit": "leave (also Ctrl-D on an empty input)",
}
# The commands of the features are in tui/features. Of the core's own, these wait while hoplon is replying:
TO_HOPLON = ("/coding", "/skills", "/skill", "/compact", "/network", "/clear", "/log")
# Of those, the forms that only look: hoplon answers them even while it is replying (hello feature busy_reads).
# The rest wait in line with the messages typed meanwhile, and run when the reply ends.
LOOKS = {"/skills": lambda a: True, "/network": lambda a: not a, "/log": lambda a: not a,
         "/compact": lambda a: a == "auto", "/coding": lambda a: not a}

# --------------------------------------------------------------------------
# Text: what is safe to draw, and how wide it is

_BIDI = set(range(0x202A, 0x202F)) | set(range(0x2066, 0x206A)) | {0x200E, 0x200F, 0x061C}
_INVISIBLE = {0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF, 0x00AD}
_HIDDEN_CATS = {"Cc", "Cf", "Co", "Cs", "Cn", "Zl", "Zp"}
_HIDDEN_EXTRA = (_BIDI | _INVISIBLE | set(range(0xE0000, 0xE0080)) | set(range(0xFE00, 0xFE0F)) |
                 set(range(0xE0100, 0xE01F0)) | {0x034F, 0x115F, 0x1160, 0x3164, 0xFFA0, 0x180E})


def _hidden(ch):
    """True if this character is control, bidi, or invisible (other than \\n and \\t)."""
    o = ord(ch)
    return (unicodedata.category(ch) in _HIDDEN_CATS or o in _HIDDEN_EXTRA or 0xFDD0 <= o <= 0xFDEF
            or o & 0xFFFE == 0xFFFE) and ch not in "\n\t"


def _escape(ch):
    o = ord(ch)
    return f"\\x{o:02x}" if o < 0x100 else f"\\u{o:04x}" if o < 0x10000 else f"\\U{o:08x}"


def clean(text):
    """Text from the model or a file, as it is drawn: tabs become spaces, and control, bidi and
    invisible characters become visible escapes, so nothing can move the cursor or hide."""
    out = []
    for ch in str(text):
        if ch == "\t":
            out.append("    ")
        elif _hidden(ch):
            out.append(_escape(ch))
        else:
            out.append(ch)
    return "".join(out)


def editor_text(text):
    """Text for an $EDITOR buffer: preserves \\n and \\t while escaping control, bidi and invisible characters."""
    return "".join(_escape(ch) if _hidden(ch) else ch for ch in str(text))


def one_row(text):
    """clean(text) for a place that is one row on screen: a line break shows as ⏎ instead of starting a new row."""
    return clean(text).replace("\n", "⏎")


def command_text(command):
    """A command as it is shown for review: exactly as it runs, backslashes and all, with tabs as ⇥. Characters
    that would show as escapes are never sent to the shell (see unsafe_chars), so an escape on screen can't stand
    for something else."""
    return clean(command.replace("\t", "⇥"))


def non_ascii_chars(text, limit=6):
    """Distinct non-ASCII non-hidden characters in text as 'U+XXXX NAME', up to limit."""
    out, seen = [], set()
    for ch in str(text):
        if ord(ch) > 127 and not _hidden(ch) and ch not in seen:
            seen.add(ch)
            out.append(f"U+{ord(ch):04X} {unicodedata.name(ch, 'UNKNOWN')}")
            if len(out) >= limit:
                break
    return out


def tool_label(ev):
    """The tool a proposal calls and where it comes from, short: slurm › queue (tool set), gpu › stats (panel),
    read_file (built-in), command (open). hoplon says where in "origin"; without one, the kind."""
    row = lambda k: one_row(str(ev.get(k, "?")))     # noqa: E731
    o = ev.get("origin")
    return (f"{row('set')} › {row('tool')} (tool set)" if o == "tool_set" else
            f"{row('panel')} › {row('function')} (panel)" if o == "panel" else
            "command (open)" if o == "open" else
            f"{row('tool')} (registered)" if o == "registered" else
            f"{row('tool')} (built-in)" if o == "builtin" else row("kind"))


COVERED_SHOWN = 3       # a tool set's tools named beside a command that runs the same program; the rest are counted


def covered_lines(ev):
    """What a command's card says for each program a tool set that is on has tools for (hoplon's "covered"): the
    slurm tool set has squeue: slurm › queue, slurm › queue_user. Display only: you still decide."""
    out = []
    for c in ev.get("covered") if isinstance(ev.get("covered"), list) else []:
        if not isinstance(c, dict):
            continue
        name = one_row(str(c.get("set", "?")))
        tools = [one_row(str(t)) for t in c.get("tools")] if isinstance(c.get("tools"), list) else []
        out.append(f"the {name} tool set has {one_row(str(c.get('program', '?')))}: "
                   + ", ".join(f"{name} › {t}" for t in tools[:COVERED_SHOWN])
                   + (f" (and {len(tools) - COVERED_SHOWN} more)" if len(tools) > COVERED_SHOWN else ""))
    return out


def tool_flag(t):
    """A tool set's tool in a listing (one of its tools_sets row's "tools"): read-only or not, as whom, whether it
    uses the network, and whether it asks you first."""
    net, read = t.get("network"), t.get("access") == "read"
    plain = read and net in (None, "none") and not t.get("as")
    return ("read-only" if read else "changes something") \
        + (f", as {one_row(str(t['as']))}" if t.get("as") else "") \
        + ("" if net in (None, "none") else ", uses the network") \
        + (", asks" if not t.get("auto") else "" if plain else ", runs without asking")


def card_non_ascii(ev):
    """Non-ASCII look-alike character warnings for command, sandbox, tool and plan proposals."""
    k = ev.get("kind")
    if k == "command":
        if isinstance(ev.get("non_ascii"), list) and ev["non_ascii"]:
            return [clean(str(x)) for x in ev["non_ascii"][:6]]
        return non_ascii_chars(ev.get("command", ""))
    if k == "sandbox":
        return non_ascii_chars(ev.get("command", ""))
    if k == "tool":
        return non_ascii_chars(ev.get("argv", ""))
    if k == "plan":
        cmds = [str(st.get("command", "")) for st in (ev.get("steps") or [])
                if isinstance(st, dict) and st.get("kind") == "command"]
        return non_ascii_chars("".join(cmds))
    return []


# Programs that start a container, and the subcommands that do it (podman ps doesn't).
CONTAINER_RUNS = {name: {"run", "exec", "start", "attach", "compose"} for name in ("podman", "docker", "nerdctl")}
CONTAINER_RUNS.update({name: {"run", "exec", "shell", "instance"} for name in ("apptainer", "singularity")})
_PREFIXES = {"sudo", "exec", "time", "command", "nohup", "nice"}       # what comes before the program it runs
def foreground_container(shell_pid, proc="/proc"):
    """The container tool (one of CONTAINER_RUNS) among the shell's foreground processes, or None: what the
    shell pane is running now, such as a script or make that started podman. Only a fixed name comes back."""
    def stat(pid):
        with open(f"{proc}/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()             # after "(comm)": state ppid pgrp session tty tpgid
    try:
        fields = stat(shell_pid)
        pgrp, tpgid = int(fields[2]), int(fields[5])
    except (OSError, ValueError, IndexError):
        return None
    if tpgid <= 0 or tpgid == pgrp:                               # the shell itself is in front: at its prompt
        return None
    try:
        pids = [d for d in os.listdir(proc) if d.isdigit()]
    except OSError:
        return None
    for pid in pids:
        try:
            if int(stat(pid)[2]) != tpgid:
                continue
            with open(f"{proc}/{pid}/comm") as f:
                name = f.read().strip()
        except (OSError, ValueError, IndexError):
            continue
        if name in CONTAINER_RUNS:
            return name
    return None


def foreground_job(shell_pid, proc="/proc"):
    """The process group the shell is waiting on, or None: the job in front of its terminal, in its session, and
    never the shell's own group (the shell itself, at its prompt or running a builtin)."""
    try:
        with open(f"{proc}/{shell_pid}/stat") as f:
            fields = f.read().rsplit(")", 1)[1].split()          # after "(comm)": state ppid pgrp session tty tpgid
        pgrp, session, tpgid = int(fields[2]), int(fields[3]), int(fields[5])
        if tpgid <= 1 or tpgid == pgrp:
            return None
        with open(f"{proc}/{tpgid}/stat") as f:                   # the group's leader, in the shell's session
            leader = f.read().rsplit(")", 1)[1].split()
        return tpgid if int(leader[2]) == tpgid and int(leader[3]) == session else None
    except (OSError, ValueError, IndexError):
        return None


LIVE_TIMEOUT = 300             # a card's command's time limit when hoplon doesn't say (an older hoplon)
LIVE_GRACE = 3                 # seconds between the steps that stop it: Ctrl-C, TERM, KILL
MARK_ID = re.compile(r"[A-Za-z0-9_-]{1,16}")


def run_mark(command, shell_where=None):
    """Where a command you run from a card goes: ("sandbox", what) if the shell pane is in a sandbox, or if every
    part of the command starts a container (or is a cd); otherwise ("live", "this machine"). From the command line
    only: a script that starts podman itself is "live", which is the safe way to be wrong."""
    if (shell_where or "").startswith("inside"):
        return "sandbox", "the shell pane is in a sandbox"
    # A newline ends a command as ; does (shlex would take it for a space); a backslash before it joins the lines.
    command = command.replace("\\\n", " ").replace("\n", " ; ")
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        return "live", "this machine"
    segments, cur = [], []
    for t in tokens + [";"]:
        if t and all(c in ";&|()\n" for c in t):
            if cur:
                segments.append(cur)
            cur = []
        else:
            cur.append(t)
    tools = []
    for seg in segments:
        while seg and (re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", seg[0]) or seg[0] in _PREFIXES):
            seg = seg[1:]
        if not seg or seg[0] == "cd":
            continue
        name, rest = os.path.basename(seg[0]), [w for w in seg[1:] if not w.startswith("-")]
        if name in CONTAINER_RUNS and rest and rest[0] in CONTAINER_RUNS[name]:
            tools.append(f"{name} {rest[0]}")
        elif seg[0].endswith("sandbox/run"):
            tools.append("sandbox/run" + (f" {rest[0]}" if rest and re.fullmatch(r"[a-z]{1,12}", rest[0]) else ""))
        else:
            return "live", "this machine"
    if not tools:
        return "live", "this machine"
    return "sandbox", ", ".join(dict.fromkeys(tools))


def unsafe_chars(command):
    """Control, bidi and invisible characters: clean() shows them as escapes, so the command shown would not be
    the command typed. Such a command is never sent to the shell pane."""
    return [ch for ch in command if _hidden(ch)]


def cells(ch):
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def width(s):
    return sum(cells(c) for c in s)


def cells_of(ch):
    """The cells one text character takes as clean() shows it."""
    return width(clean(ch))


def cut(s, w):
    """The longest start of s that fits in w cells (at least one character, so wrapping always moves)."""
    out, n = [], 0
    for c in s:
        if n + cells(c) > w and out:
            break
        out.append(c)
        n += cells(c)
    return "".join(out)


def size_text(n):
    """Bytes as people read them: 812 B, 18 KB, 2.4 MB."""
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n // 1024} KB"
    return f"{n / (1024 * 1024):.1f} MB"


def progress_text(ev):
    """hoplon's progress event as a few words: what the reply streaming now is doing. The model chose the path,
    so it is cleaned and cut short."""
    phase = ev.get("phase")
    n = ev.get("tokens") if type(ev.get("tokens")) is int else 0
    if phase == "thinking":
        return f"thinking · ~{n:,} tokens"
    if phase == "tool":
        size = ev.get("bytes") if type(ev.get("bytes")) is int else 0
        path = ev.get("path") if isinstance(ev.get("path"), str) else ""
        tool = ev.get("tool") if isinstance(ev.get("tool"), str) else ""
        what = one_row(path)[-60:] if path else (f"a {one_row(tool)[:40]} call" if tool else "a tool call")
        return f"writing {what} · {size_text(size)}"
    if phase == "text":
        return f"replying · ~{n:,} tokens"
    return None


def gen_text(tokens, seconds, estimated):
    """A turn's generation, after it: tokens the model wrote (thinking and tool calls too) and its rate."""
    out = f"+{'~' if estimated else ''}{tokens:,} tokens"
    if seconds >= 0.5:
        out += f" · {tokens / seconds:.0f} tok/s · {seconds:.0f} s"
    return out


def fit(s, w):
    """s cut to w cells, with … when something was dropped."""
    if width(s) <= w:
        return s
    return cut(s, max(w - 1, 1)) + "…"


def wrap(text, w):
    """Word-wrap to w cells; words longer than a line are broken."""
    w = max(w, 1)
    lines = []
    for para in text.split("\n"):
        line, lw = "", 0
        for word in re.split(r"(\s+)", para):
            if not word:
                continue
            ww = width(word)
            if lw + ww <= w:
                line, lw = line + word, lw + ww
                continue
            if word.isspace():
                lines.append(line)
                line, lw = "", 0
                continue
            if line:
                lines.append(line.rstrip())
            while width(word) > w:
                part = cut(word, w)
                lines.append(part)
                word = word[len(part):]
            line, lw = word, width(word)
        lines.append(line)
    return lines


def inline(text, base=""):
    """Styled segments for one line of Markdown: **bold** and `code`; everything else as base."""
    segs = []
    for part in re.split(r"(\*\*[^*\n]+\*\*|`[^`\n]+`)", text):
        if len(part) > 4 and part.startswith("**") and part.endswith("**"):
            segs.append((part[2:-2], "bold"))
        elif len(part) > 2 and part.startswith("`") and part.endswith("`"):
            segs.append((part[1:-1], "code"))
        elif part:
            segs.append((part, base))
    return segs


def wrap_segs(segs, w):
    """Word-wrap styled segments to w cells, keeping each word's style."""
    w = max(w, 1)
    lines, lw = [[]], 0
    for text, role in segs:
        for word in re.split(r"(\s+)", text):
            if not word:
                continue
            ww = width(word)
            if lw + ww <= w:
                lines[-1].append((word, role))
                lw += ww
                continue
            if word.isspace():
                lines.append([])
                lw = 0
                continue
            if lw:
                lines.append([])
            while width(word) > w:
                part = cut(word, w)
                lines[-1].append((part, role))
                lines.append([])
                word = word[len(part):]
            lines[-1].append((word, role))
            lw = width(word)
    return lines


def markdown_tagged(text, w):
    """The model's Markdown as styled lines, plus per-line piece tags and extracted copyable pieces (fenced code
    blocks and '>' quoted blocks, verbatim without margins or wrapping). Returns (lines, tags, pieces)."""
    out, tags, pieces = [], [], []
    fenced = False
    code_buf, code_idx = [], None
    quote_buf, quote_idx = [], None

    def flush_quote():
        nonlocal quote_buf, quote_idx
        if quote_idx is not None:
            pieces[quote_idx] = ("quote", "\n".join(quote_buf))
            quote_buf, quote_idx = [], None

    for raw in text.split("\n"):
        if raw.lstrip().startswith("```"):
            flush_quote()
            if not fenced:
                fenced = True
                code_idx = len(pieces)
                pieces.append(("code", ""))
                code_buf = []
            else:
                pieces[code_idx] = ("code", "\n".join(code_buf))
                fenced = False
                code_buf, code_idx = [], None
            continue
        if fenced:
            code_buf.append(raw)
            wrapped = [[("│ ", "quiet"), (part, "code")] for part in (wrap(raw, w - 2) if raw else [""])]
            out += wrapped
            tags += [("code", code_idx)] * len(wrapped)
            continue
        qm = re.match(r"^>\s?(.*)", raw)
        if qm:
            if quote_idx is None:
                quote_idx = len(pieces)
                pieces.append(("quote", ""))
                quote_buf = []
            body = qm.group(1)
            quote_buf.append(body)
            wrapped = [[("│ ", "quiet")] + ln for ln in wrap_segs(inline(body), max(w - 2, 1))]
            out += wrapped
            tags += [("quote", quote_idx)] * len(wrapped)
            continue
        flush_quote()
        head = re.match(r"#{1,6}\s+(.*)", raw)
        bullet = re.match(r"(\s*)[-*+]\s+(.*)", raw)
        if head:
            wrapped = wrap_segs([(head.group(1), "bold")], w)
        elif bullet:
            pad = bullet.group(1) + "• "
            wrapped = [[(pad if i == 0 else " " * width(pad), "quiet" if i == 0 else "")] + ln
                       for i, ln in enumerate(wrap_segs(inline(bullet.group(2)), w - width(pad)))]
        else:
            wrapped = wrap_segs(inline(raw), w)
        out += wrapped
        tags += [None] * len(wrapped)
    if fenced and code_idx is not None:
        pieces[code_idx] = ("code", "\n".join(code_buf))
    flush_quote()
    return out, tags, pieces


def markdown(text, w):
    """The model's Markdown as styled lines: headings, bullets, **bold**, `code`, quotes and fenced code blocks."""
    return markdown_tagged(text, w)[0]


# --------------------------------------------------------------------------
# The conversation, as blocks that each draw themselves

Q, A, W, D, R = "quiet", "accent", "waiting", "done", "risk"


class Block:
    turn = 0                       # the turn it belongs to (0: before the first message)

    def __init__(self):
        self.version = 0

    def changed(self):
        self.version += 1

    def lines(self, w):
        """A list of lines; each line is a list of (text, role) segments."""
        raise NotImplementedError


def para(text, role, w, first="", rest="", first_role=None):
    """Wrap text under a prefix: first on the first line, rest (same width) after."""
    out = []
    for i, ln in enumerate(wrap(text, w - width(first))):
        out.append([(first, first_role or role), (ln, role)] if i == 0 else [(rest, role), (ln, role)])
    return out


class Gap(Block):
    def lines(self, w):
        return [[]]


class Note(Block):
    def __init__(self, text, role=Q, prefix="  "):
        super().__init__()
        self.text, self.role, self.prefix = text, role, prefix

    def lines(self, w):
        return para(clean(self.text), self.role, w, self.prefix, " " * width(self.prefix))


class UserMsg(Block):
    def __init__(self, text, queued=False, attachments=()):
        super().__init__()
        self.text, self.queued, self.attachments = text, queued, tuple(attachments)
        self.qid = None            # while queued: what the prompt pane names it by, to edit it
        self.mark = ""             # "editing": being edited in the prompt box; "withdrawn": taken back, never sent

    def lines(self, w):
        out = [[]] + para(clean(self.text), "", w, "› ", "  ", first_role=A)
        for attachment in self.attachments:
            label = clean(attachment["label"])
            lines = attachment["text"].count("\n") + 1
            out.append([("  ", Q), (fit(f"[attached: {label}, {lines} lines]", w - 2), Q)])
        if self.queued and self.mark == "editing":
            out.append([("  queued, being edited: Enter replaces it, Esc leaves it as it was", Q)])
        elif self.queued:
            out.append([("  queued: sends when the current reply ends", Q)])
        elif self.mark == "withdrawn":
            out.append([("  withdrawn: this one will not be sent", Q)])
        return out


class QueuedCommand(Block):
    """A command typed while hoplon is replying that changes something: it runs, in its place in the line with the
    messages typed meanwhile, when the reply ends."""
    def __init__(self, line):
        super().__init__()
        self.line = line

    def lines(self, w):
        return [[], [("› ", A), (fit(clean(self.line), w - 2), A)],
                [("  queued: runs when the current reply ends", Q)]]


class Reply(Block):
    def __init__(self):
        super().__init__()
        self.text = ""

    def add(self, chunk):
        self.text += chunk
        self.changed()

    def pieces(self):
        """Copyable pieces in this reply: [(kind, raw_text), ...] for fenced code blocks and '>' quotes."""
        return markdown_tagged(clean(self.text).strip("\n"), 80)[2]

    def lines_tagged(self, w):
        body, tags, _ = markdown_tagged(clean(self.text).strip("\n"), w - 2)
        return ([[]] + [[("● " if i == 0 else "  ", D)] + ln for i, ln in enumerate(body)],
                [None] + tags)

    def lines(self, w):
        return self.lines_tagged(w)[0]


BOXED, NET = "\U0001F4E6", "\U0001F310"   # 📦 a sandboxed step; 🌐 right after it: that step has network


def mark(path):
    """A run-location path as this terminal can draw it: (s) and (s+net) for 📦 and 📦🌐 without UTF-8."""
    if locale.getpreferredencoding(False).lower().replace("-", "") == "utf8":
        return path
    return path.replace(BOXED + NET, "(s+net)").replace(BOXED, "(s)")


def run_step(network, work=False):
    """A model's sandbox run, below hoplon: 📦run, 📦🌐run with network, 📦work/📦run on a work session's copy."""
    return (BOXED + "work/" if work else "") + BOXED + (NET if network else "") + "run"


def hoplon_path(h):
    """hoplon's own path from its hello (📦🌐hoplon under sandbox/run), reduced to the characters a path has, as it
    goes into tmux formats too. An older hoplon doesn't send it."""
    got = re.sub(r"[^\w.+()/\U0001F4E6\U0001F310-]", "", str(h.get("where") or ""), flags=re.ASCII)[:200].strip("/")
    return got or (BOXED + NET + "hoplon" if h.get("sandbox") else "hoplon")


LIMIT_SOURCES = ("setting", "model list", "default")


def limit_text(source):
    """Where the context limit came from, as hoplon says it (a person's words, so no server text goes in)."""
    return {"setting": "limit: the endpoint's context_limit",
            "model list": "limit: the model's size, from the server's model list",
            "default": "limit: a guess (the server gave no size): set context_limit in the endpoint"}[source]


class Banner(Block):
    def __init__(self, hello, shell_where=None):
        super().__init__()
        self.h, self.shell_where = hello, shell_where

    def lines(self, w):
        h, ep = self.h, self.h.get("endpoint") or {}
        rows = [(f"{ep.get('name', '?')}: {ep.get('model', '?')} at {ep.get('base_url', '?')}", "")]
        prof = h.get("profile")
        if prof:
            rows.append((f"profile {prof.get('name')}" + (f": {prof['description']}" if prof.get("description") else ""), ""))
        if h.get("session"):
            rows.append((f"session {h['session']}" + (" (resumed)" if h.get("resumed") else ""), ""))
        if h.get("coding"):
            rows.append((f"coding mode is on ({h.get('coding_from') or 'session'}): the model reads files here "
                         "without asking, except hidden and secret-looking ones", W))
            if h.get("coding_override"):
                rows.append((f"this is {h['coding_override']}; --coding-anywhere allowed it", R))
        unsupported = h.get("unsupported")
        if isinstance(unsupported, str) and unsupported:     # hoplon itself in a container: said here once, at hello
            rows.append((f"NOT SUPPORTED: {unsupported}.", R))
        run = h.get("runner")
        if run and h.get("coding") and not run.get("problem"):
            rows.append((f"The model runs builds and tests itself in a {run.get('engine') or 'podman'} sandbox ({run.get('image') or HOST_OS}), on a "
                         "throwaway copy of the project, " + ("WITH the network: each run asks first." if
                                                             run.get("network") else "offline."), W))
        elif run and run.get("problem") and run["problem"] != unsupported:    # not twice
            rows.append((f"The profile's sandbox can't run here: {run['problem']}.", R))
        if self.shell_where:
            rows.append((f"Commands you approve run {self.shell_where}.", W))
        else:
            rows.append(("Commands are shown for you to run in your own shell.", W))
        if h.get("skills"):
            rows.append((f"skills: {', '.join(h['skills'])}", ""))
        rows.append(("Type a message and press Enter. /help lists commands.", Q))
        # One row down and four columns in, so the shield sits under the chat tab's name.
        out = [[]] + [[("    ", "")] + row for row in palette.logo(f"hoplon {clean(str(h.get('version', '?')))}")] + [[]]
        for text, role in rows:
            out += para(clean(text), role, w, "  ", "  ")
        return out


def step_text(st):
    """One plan step, escaped: what it does to which file, or the exact command."""
    if st.get("kind") == "command":
        return "run " + command_text(st.get("command", "")).replace("\n", "\\n")
    return f"{st.get('kind', '?')} {clean(st.get('path', ''))}"


def plan_line(st):
    """A step as a line in the plan editor, with hidden and control characters shown as escapes."""
    if st.get("kind") == "command":
        cmd = st.get("command", "")
        if "\n" in cmd:
            return f"{st.get('n')} run (a {cmd.count(chr(10)) + 1}-line command: keep or delete this line; it can't be changed here)"
        return f"{st.get('n')} run {one_row(cmd)}"
    return f"{st.get('n')} {st.get('kind')} {one_row(st.get('path', ''))}"


def parse_plan_edit(text, steps):
    """What the user kept of a plan in their editor: (step numbers kept, {number: changed command}, problem)."""
    keep, edits, seen = set(), {}, set()
    for ln in text.split("\n"):
        if not ln.strip():
            continue
        m = re.fullmatch(r"([0-9]{1,3}) (read|edit|write|run) (.+)", ln)
        st = steps.get(int(m.group(1))) if m else None
        if st and st["n"] in seen:
            return set(), {}, f"step {st['n']} appears more than once"
        if st and ln == plan_line(st):
            seen.add(st["n"])
            keep.add(st["n"])
            continue
        if not st or (m.group(2) == "run") != (st.get("kind") == "command") or \
                (m.group(2) != "run" and m.group(2) != st.get("kind")):
            return set(), {}, f"this line isn't a step of the plan: {clean(ln)[:60]}"
        if st.get("kind") == "command":
            if "\n" in st.get("command", ""):
                return set(), {}, f"step {st['n']} is a multi-line command; keep its line as it was, or delete it"
            edits[st["n"]] = m.group(3)
        elif m.group(3) != st.get("path"):
            return set(), {}, f"step {st['n']}'s path was changed; leave the step out instead"
        seen.add(st["n"])
        keep.add(st["n"])
    return keep, edits, None


MARK = {R: "✗", W: "⚠", D: "✓"}      # notes: the symbol before one in that role (a plain note has none)
def seconds_text(n):
    return f"{n // 60} minutes" if isinstance(n, int) and n >= 60 and n % 60 == 0 else \
        f"{n} s" if isinstance(n, int) else "?"


def agent_end_lines(ev):
    """How a writing sub-agent's run ended, as card lines from its last "agent" event: what it asked for when it needed
    you, the branch it left (the only thing :merge takes), or that it left none, and where its copy was kept when
    ending it failed. A branch is never named unless hoplon's event for the end carries one."""
    state = ev.get("state")
    if ev.get("kind") != "agent_write" or state not in ("waiting", "done", "limit", "stopped", "error"):
        return []
    out, row = [], one_row
    asked = [row(str(a)) for a in ev["asked"]] if isinstance(ev.get("asked"), list) else []
    if state == "waiting" or asked:
        out.append(("▲ it ended: it needed you. It asked for:", R))
        out += [("    " + a, R) for a in asked] or [("    (hoplon didn't say what)", R)]
        out.append(("a sub-agent never asks you, so nothing was done", Q))
    if state == "stopped" and ev.get("why"):
        out.append((f"stopped: {row(str(ev['why']))}", W))
    if state == "error" or (ev.get("error") and state != "waiting"):
        out.append((f"failed: {row(str(ev.get('error') or ev.get('why') or 'no reason given'))}", R))
    branch = ev.get("branch")
    if isinstance(branch, str) and branch:
        b = row(branch)
        out.append((f"its work is on branch {b}", D))
        n, c = ev.get("commits"), ev.get("copies")
        if type(c) is int and c >= 0:
            out.append((f"  {c} file{'s' if c != 1 else ''} would be copied back into your folder on /merge", Q))
        elif type(n) is int and n >= 0:
            out.append((f"  {n} commit{'s' if n != 1 else ''}", Q))
        out.append((f"  /merge {b} merges it; /merge diff {b} looks first", Q))
    elif not ev.get("copy"):
        out.append(("it left no branch: nothing it did was kept", Q))
    if ev.get("copy"):
        out.append((f"▲ ending its work session failed: its copy was kept at {row(str(ev['copy']))} "
                    "(/leftovers lists it)", R))
    return out


def writer_plan_lines(ev, waiting):
    """(text, role) lines of a writing sub-agent's plan, the card you approve, from hoplon's fields: where what it reads
    goes, where it writes, the list (what it may write first, then what is only named read-only or left out), the checks,
    its limits and its task last, so that a long task is what gets cut. None when the fields aren't usable (then the card
    shows hoplon's own text of the plan instead)."""
    lst, checks, task = ev.get("list"), ev.get("checks"), ev.get("task")
    if not (isinstance(lst, list) and all(isinstance(x, str) for x in lst) and isinstance(checks, list)
            and all(isinstance(x, str) for x in checks) and isinstance(task, str)):
        return None
    marks = {"w": [], "r": [], "-": [], "?": []}
    for line in lst:
        mark, _, path = line.strip().partition(" ")
        marks[mark if mark in ("w", "r", "-") else "?"].append(one_row(path.strip() if mark in ("w", "r", "-") else line))
    out = []
    if waiting:
        out.append((f"▲ what it reads goes to {one_row(str(ev.get('base_url', '?')))}", R if not ev.get("same_server") else W))
        if ev.get("listed_model"):
            out.append(("▲ a model the server lists, not one you named", R))
    out.append((f"runs on {one_row(str(ev.get('model', '?')))} at endpoint {one_row(str(ev.get('endpoint', '?')))}", Q))
    out += [("writes in a private copy, on its own branch" if ev.get("where") == "git" else
             "writes in a temporary tree: your folder isn't a git repository" if ev.get("where") == "folder" else
             "writes in a private copy", A),
            ("nothing reaches your files until you /merge it", Q)]
    out.append((f"may write ({len(marks['w'])}):", A))
    out += [("  " + p, A) for p in marks["w"]]
    out.append(("everything else is read-only" + (" except what is left out" if marks["-"] else ""), Q))
    if marks["r"]:
        out.append(("  named read-only: " + ", ".join(marks["r"]), Q))
    if marks["-"]:
        out.append(("  left out of its copy: " + ", ".join(marks["-"]), Q))
    out += [("  ? " + p, W) for p in marks["?"]]
    test = ev.get("test")
    kept = ([f"the profile's test: {one_row(test)}"] if isinstance(test, str) and test else []) \
        + [one_row(c) for c in checks]
    out.append(("checks (offline; it can't change or skip them):", Q))
    out += [("  " + c, "") for c in kept] or [("  none", W)]
    n, secs, tok = ev.get("steps"), ev.get("seconds"), ev.get("max_tokens")
    out.append((f"limits: {n if isinstance(n, int) else '?'} steps · {seconds_text(secs)} · "
                f"{f'{tok:,}' if isinstance(tok, int) else '?'} tokens · offline", Q))
    out.append(("task:", Q))
    out += [("  " + ln, "") for ln in clean(task).split("\n")]
    return out


RUNS = ("sandbox", "finish")     # kinds of card that run something in the sandbox: a clock, and /stop stops them
STATE_MARK = {"waiting": "◆", "shown": "▸", "running": "…", "accepted": "✓", "done": "✓", "ran": "✓",
              "declined": "⊘", "cancelled": "⊘", "error": "✗", "auto": "↳", "stopped": "■"}
# A proposal id, as it may go into a tmux format (the status line): hoplon's are p1, p2 ...
PROPOSAL_ID = re.compile(r"[a-z]{1,4}[0-9]{1,6}")


class Card(Block):
    """A proposal. Its state changes as it is decided and performed."""
    STATE_ROLE = {"waiting": W, "accepted": D, "done": D, "declined": Q, "error": R, "shown": A, "auto": Q,
                  "running": A, "ran": D, "cancelled": Q, "stopped": W}

    def __init__(self, ev):
        super().__init__()
        self.ev, self.state, self.detail = ev, "waiting", ""
        self.output = None         # a sandboxed run's output, as the model got it
        self.key = None            # N when Alt+N opens this command's menu
        self.cut = False           # its last drawing left something out: more lines, or a line too wide
        self.seen = False          # you viewed it in full; until then, y on a cut card views it instead of accepting
        self.started = None        # time.monotonic() when a sandboxed run started
        self.stoppable = True      # /stop can stop it (only a hoplon that takes the stop message or a SIGINT)
        self.shown_secs = None     # the elapsed seconds last drawn
        self.limit = None          # a command in the shell pane: the seconds it may run (None: no limit)
        self.agent_progress = ""   # a sub-agent's card: its steps and tokens so far ("agent" events)
        self.agent_end = []        # a writing sub-agent's card, once its run ended: (text, role) lines saying how

    def start(self, stoppable=True):
        self.state, self.started, self.stoppable = "running", time.monotonic(), stoppable
        self.changed()

    def elapsed(self):
        return int(time.monotonic() - self.started) if self.started is not None else 0

    @property
    def id(self):
        return self.ev.get("id", "?")

    def title(self):
        """One row: the tool and where it comes from (tool_label), then what it is called on. Every field in it is
        shown with line breaks as ⏎."""
        ev, k = self.ev, self.ev.get("kind")
        row = lambda v: one_row(str(v))     # noqa: E731
        count = lambda v: len(v) if isinstance(v, list) else "?"     # noqa: E731
        path = row(ev.get("path", ""))
        pat = row(ev.get("pattern", ""))
        s_pat = f"/{pat}/{'i' if ev.get('ignore_case') else ''}" if ev.get("regex") else f"{pat!r}"
        s_opts = ([row(ev["glob"])] if ev.get("glob") else []) \
            + (["-i"] if ev.get("ignore_case") and not ev.get("regex") else []) \
            + ([f"-C {ev['context']}"] if ev.get("context") else []) \
            + (["-l"] if ev.get("files_only") else [])
        what = {"read": path, "list": path or ".", "edit": path, "delete": path,
                "search": f"{s_pat} in {path or '.'}" + (f" ({', '.join(s_opts)})" if s_opts else ""),
                "write": f"{'overwrite' if ev.get('exists') else 'create'} {path}",
                "allow": f"{row(ev.get('tool', '?'))} of {path}",
                "skills": "switch on " + ", ".join(row(n) for n in (ev.get("names") or [])[:5]
                                                   if isinstance(ev.get("names"), list)),
                "tool": "read-only" if ev.get("access") == "read" else "",
                "agent": f"{row(ev.get('model', '?'))} on {row(ev.get('endpoint', '?'))}",
                "agent_write": f"WRITES · {row(ev.get('model', '?'))} on {row(ev.get('endpoint', '?'))}",
                "plan": f"{count(ev.get('steps'))} steps",
                "work_plan": f"{count(ev.get('items'))} items",
                "finish": f"item {row(ev.get('n', '?'))}: {row(ev.get('summary', ''))}",
                "retry": f"item {row(ev.get('n', '?'))}",
                "log": f"{row(ev.get('mode', 'summary'))}"
                       + (f" ({row(ev['event_filter'])})" if ev.get("event_filter") else ""),
                "memory_read": f"{row(ev.get('scope', '?'))}/{row(ev.get('name', '?'))}",
                "memory": f"{'update' if ev.get('exists') else 'save'} {row(ev.get('scope', '?'))}/{row(ev.get('name', '?'))}"}.get(k if isinstance(k, str) else None, "")
        if k == "sandbox" and ev.get("network") and self.state == "waiting":
            return f"NETWORK ON · {tool_label(ev)}"       # first, so a narrow card can't cut it off
        return tool_label(ev) + (f" · {what}" if what else "")

    def body(self, full=False):
        """(text, role) lines inside the card. A sandboxed run's output is cut to its last lines unless full."""
        ev, k, out = self.ev, self.ev.get("kind"), []
        if ev.get("preapproved"):
            out.append((f"step {ev.get('plan_step')} of the plan you approved", D))
        elif ev.get("plan_repeat"):
            out.append((f"step {ev.get('plan_step')} of the plan, already run once: it asks again", Q))
        elif ev.get("plan_step"):
            out.append((f"step {ev.get('plan_step')} of the plan", Q))
        elif ev.get("off_plan"):
            out.append(("NOT in the plan you approved", W))
        if ev.get("asked_by") == "user":
            out.append(("a pane asked for this, not the model", A))
        plan_lines = writer_plan_lines(ev, self.state == "waiting") if k == "agent_write" else None
        if ev.get("reason") and plan_lines is None:
            out += [(ln, A if k == "plan" else Q) for ln in clean(str(ev["reason"])).split("\n")]
        if plan_lines is not None:
            out += plan_lines
            if self.agent_progress:
                out.append((self.agent_progress, A if self.state == "running" else Q))
            out += self.agent_end
        if ev.get("secret"):
            out.append(("this file looks like it contains secrets", R))
        if ev.get("flagged"):
            out.append(("hidden or control characters are shown as \\x.. or \\u.... escapes", R))
        if k == "skills":
            names = ev.get("names") if isinstance(ev.get("names"), list) else []
            about = ev.get("about") if isinstance(ev.get("about"), list) else []
            for i, n in enumerate(names[:5]):
                d = about[i] if i < len(about) and isinstance(about[i], str) else ""
                out.append((f"{one_row(str(n))[:48]}" + (f": {one_row(d)[:160]}" if d else ""), ""))
            out += [("Yes: the model gets their text from now on.", Q), ("Only you switch skills on or off.", Q)]
        if k == "allow":
            wr = ev.get("writable") if isinstance(ev.get("writable"), list) else []
            out += [(f"{one_row(str(ev.get('path', '')))} is read-only in this work session.", W),
                    ("writable now: " + (", ".join(one_row(str(x)) for x in wr[:12]) or "nothing"), Q),
                    ("Allowing makes it writable for the rest of the session, and :merge copies it back. The call goes "
                     "ahead at once if the rules approve it without asking; otherwise the model makes it again.", Q)]
        if k == "samples":
            out += [(ln, "") for ln in clean(str(ev.get("what", ""))).split("\n")]
            files = ev.get("files") if isinstance(ev.get("files"), list) else []
            out.append(("files its tests will read in /fixtures: " + ", ".join(one_row(str(f)) for f in files[:20]), D))
            if ev.get("suggest"):
                out.append(("you could make them with:  " + one_row(str(ev["suggest"])), ""))
            out += [("Make them in your shell, scrubbing anything private,", A),
                    ("then /fixtures add FILE… and /fixtures use.", A),
                    ("The model never runs anything for this.", Q)]
        if k in ("command", "sandbox"):
            for i, ln in enumerate(command_text(ev.get("command", "")).split("\n")):
                out.append((("$ " if i == 0 else "  ") + ln, ""))
        if k == "command":                          # a tool set that is on runs this program too: display only
            out += [(ln, A) for ln in covered_lines(ev)]
        if k in ("tool", "external") and ev.get("source"):        # where the tool set or panel was found
            out.append((f"from {one_row(str(ev['source']))}", Q))
        if k == "tool":                             # a tool set's tool: what runs, as hoplon shows it
            out.append(("$ " + command_text(str(ev.get("argv", ""))).replace("\n", " "), ""))
            if ev.get("as_user"):                       # sudo, doas or run0: it runs with that user's rights
                out.append((f"▲ runs AS {one_row(str(ev['as_user'])).upper()}, with its rights", R))
            if ev.get("network"):                       # where its set says it connects: data leaves this machine
                out.append((f"▲ connects to {one_row(str(ev['network']))}", R))
        if k == "agent":          # where it goes first, so a long task can't push it out of view
            if self.state == "waiting":
                out.append((f"▲ what it reads goes to {one_row(str(ev.get('base_url', '?')))}", R))
                if ev.get("listed_model"):
                    out.append(("▲ a model the server lists, not one you named", R))
            out += [(ln, "") for ln in clean(str(ev.get("task", ""))).split("\n")]     # whole: cut cards say so
            out.append(("it reads, searches and runs offline only; what would ask you is refused", Q))
            if self.agent_progress:
                out.append((self.agent_progress, A if self.state == "running" else Q))
        if k == "command" and self.state == "running" and self.started is not None:
            self.shown_secs = self.elapsed()
            out.append((f"running {self.shown_secs}s · " + (f"stopped at {self.limit}s (/limit off lifts it)"
                        if self.limit else "no time limit") + " · /stop stops it", A))
        if k in RUNS and self.state == "running":
            self.shown_secs = self.elapsed()
            out.append((f"running {self.shown_secs}s · " + ("Ctrl-C (or /stop) stops it" if self.stoppable else
                        "this hoplon can't stop it; it ends at its time limit"), A))
        if k in ("edit", "write", "delete") and ev.get("git") == "save":
            out.append(("not in git as it is: approving saves it first (refs/hoplon/saved)", A))
        elif k in ("edit", "write", "delete") and ev.get("git") == "none":
            out.append(("▲ NOT IN GIT: no copy is kept. If this is wrong: NO WAY BACK", R))
        if k in ("sandbox", "tool", "finish") and self.output is not None:
            lines = clean(self.output).rstrip("\n").split("\n") if self.output.strip() else ["(no output)"]
            if not full and len(lines) > OUTPUT_LINES:
                out.append((f"… {len(lines) - OUTPUT_LINES} earlier lines of output (v views it all)", Q))
                lines = lines[-OUTPUT_LINES:]
            out += [("│ " + ln, Q) for ln in lines]
        elif k == "write" and ev.get("undiffable"):
            out.append(("The existing file will be replaced entirely: " + clean(ev["undiffable"]), W))
            mode = ev.get("mode")
            if mode:
                executable = " (executable)" if int(mode, 8) & 0o111 else ""
                out.append((f"The replacement keeps mode {mode}{executable}.", W))
            out.extend(("+" + ln, D) for ln in clean(ev.get("content", "")).split("\n"))
        elif k == "delete" and (ev.get("undiffable") or not ev.get("diff")):
            out.append((f"deletes {one_row(str(ev.get('size', '?')))} bytes"
                        + (f": it can't be shown ({clean(ev['undiffable'])})" if ev.get("undiffable") else
                           " (an empty file)"), W))
        elif k in ("edit", "write", "delete") and ev.get("diff"):
            diff = clean(ev["diff"]).rstrip("\n").split("\n")
            if len(diff) >= 2 and diff[0].startswith("--- a/") and diff[1].startswith("+++ b/"):
                diff = diff[2:]
            for ln in diff:
                out.append((ln, D if ln.startswith("+") else R if ln.startswith("-") else Q if ln.startswith("@") else ""))
        elif k == "write":
            out += [("+" + ln, D) for ln in clean(ev.get("content", "")).rstrip("\n").split("\n")]
        elif k == "read" and ev.get("size") is not None:
            out.append((f"{ev['size']} bytes", Q))
        elif k == "external":
            out.append((clean(json.dumps(ev.get("args", {}), ensure_ascii=False)), ""))
        elif k == "work_plan":
            if ev.get("goal") != ev.get("reason"):              # hoplon sends the goal as the reason too
                out.append((clean(str(ev.get("goal", ""))), A))
            items = ev.get("items") if isinstance(ev.get("items"), list) else []
            checks = ev.get("checks") if isinstance(ev.get("checks"), dict) else {}
            notes = ev.get("notes") if isinstance(ev.get("notes"), dict) else {}
            for n, it in enumerate(items, 1):
                out.append((f"{n:>2}. {one_row(it)}", ""))
                chk = checks.get(str(n))
                if isinstance(chk, str) and chk.strip():
                    out.append((f"    check: {one_row(chk)}", Q))
                note = notes.get(str(n))
                if isinstance(note, str) and note.strip():
                    rows = clean(note.strip()).split("\n")
                    if full:
                        out += [("    notes:", Q)] + [("      " + ln, Q) for ln in rows]
                    else:       # folded: a plan with notes for every item would not fit; v shows them
                        out.append((f"    notes: {len(rows)} line{'s' * (len(rows) != 1)} (v shows them)", Q))
        elif k == "finish":
            if isinstance(ev.get("check"), str) and ev["check"].strip():
                out.append((f"check: {one_row(ev['check'])}", Q))
            if ev.get("notes"):
                out += [("notes for later items:", Q)] + [("  " + ln, Q) for ln in clean(str(ev["notes"])).split("\n")]
        elif k == "retry" and ev.get("hint"):
            out += [("  " + ln, Q) for ln in clean(str(ev["hint"])).split("\n")]
        elif k == "plan":
            for st in ev.get("steps") or []:
                out.append((f"{st.get('n', '?'):>2}. {step_text(st)}", ""))
                out.append((f"    {clean(st.get('why', ''))}", Q))
        elif k == "memory":
            key = f"{one_row(str(ev.get('scope', '?')))}/{one_row(str(ev.get('name', '?')))}"
            out.append((f"memory {key} (blessed on accept)", A))
            if ev.get("provenance"):
                out.append((f"model says from: {one_row(str(ev['provenance']))}", Q))
            recent = ", ".join(one_row(str(s)) for s in ev.get("recent_sources") or ()) or "none recorded"
            out.append((f"turn sources:    {recent}", Q))
            if ev.get("exists") and ev.get("diff"):
                diff = clean(ev["diff"]).rstrip("\n").split("\n")
                if len(diff) >= 2 and diff[0].startswith("--- a/") and diff[1].startswith("+++ b/"):
                    diff = diff[2:]
                for ln in diff:
                    out.append((ln, D if ln.startswith("+") else R if ln.startswith("-") else Q if ln.startswith("@") else ""))
            else:
                out += [("+" + ln, D) for ln in clean(str(ev.get("text", ""))).rstrip("\n").split("\n")]
        elif k == "memory_read":
            if ev.get("source"):
                out.append((f"from {one_row(str(ev['source']))}", Q))
            if ev.get("stale"):
                out.append((f"stale?: {', '.join(one_row(str(s)) for s in ev['stale'])}", W))
        if k in ("command", "sandbox", "tool", "plan") and (found := card_non_ascii(ev)):
            out.append((f"non-ASCII characters: {', '.join(found)}", W))
        return out

    def full_text(self):
        return "\n".join(t for t, _ in self.body(full=True))

    def copy_pieces(self):
        """Copyable pieces on this card as [(piece_key, label, key_shortcut, raw_text), ...]."""
        ev, k, out = self.ev, self.ev.get("kind"), []
        if k in ("command", "sandbox") and isinstance(ev.get("command"), str) and ev["command"]:
            out.append(("command", "Copy command", "m", ev["command"]))
        elif k == "tool" and isinstance(ev.get("argv"), str) and ev["argv"]:
            out.append(("command", "Copy command", "m", ev["argv"]))
        if self.output is not None and self.output.strip():
            out.append(("output", "Copy output", "o", self.output))
        if isinstance(ev.get("path"), str) and ev["path"]:
            out.append(("path", "Copy path", "f", ev["path"]))
        if isinstance(ev.get("diff"), str) and ev["diff"]:
            out.append(("diff", "Copy diff", "d", ev["diff"]))
        elif k == "write" and isinstance(ev.get("content"), str) and ev["content"]:
            out.append(("content", "Copy content", "d", ev["content"]))
        return out

    def place(self, base=None):
        """Where approving this acts: ▲ live, ⊡ isolated, an arrow where it crosses from the model to your side. A run
        is a path below hoplon (📦 a sandboxed step, 🌐 one with network): cmd, 📦run; base puts hoplon's path first."""
        k = self.ev.get("kind")
        if k in ("edit", "write", "delete"):
            return "⊡ the copy" if self.ev.get("work") or self.ev.get("in_copy") else "⊡→▲ your files"
        if k in ("command", "sandbox"):
            run = "cmd" if k == "command" else run_step(self.ev.get("network"), self.ev.get("in_copy"))
            return mark(f"{base}/{run}" if base else run)
        if k == "external":
            return "▲ panel" if self.ev.get("origin") == "panel" else "▲ runs live"
        return {"tool": "▲ runs live", "samples": "▲→⊡ from your side", "memory": "⊡→▲ memory"}.get(k if isinstance(k, str) else None, "")

    def lines(self, w):
        if self.state == "auto":
            k = self.ev.get("kind")
            if k == "memory_read":
                why = "memory: read-only"
            elif k == "state":
                why = "hoplon's settings: read-only"
            elif k == "memory":
                why = "work session: deferred until session ends"
            elif k == "skills":
                why = "blessed, so without asking; /skills switches one off"
            elif self.ev.get("work") or k in ("finish", "retry"):
                why = "work session"
            elif self.ev.get("agent"):
                why = f"sub-agent {one_row(str(self.ev['agent']))}"
            else:
                why = "coding mode: no approval needed"
            return [[("  ↳ ", Q), (fit(f"{self.title()}  ({why})", w - 4), Q)]]
        role = self.STATE_ROLE.get(self.state, Q)
        inner = max(w - 4, 8)
        place = self.place()
        title, key = self.title(), f" · Alt+{self.key}" if self.key else ""
        head = f"─ {self.id} · {f'{place} · ' if place else ''}{title}{key} "
        tail = f" {STATE_MARK.get(self.state, '·')} {self.state} ─"
        max_head = w - 2 - width(tail) - 1
        title_rows = []
        if width(head) > max_head:      # a long title goes whole on its own lines, so nothing of it is left out
            head = f"─ {self.id}{f' · {place}' if place else ''}{key} "
            title_rows = [(t, "bold") for t in wrap(title, inner)]
        head_cut = width(head) > max_head
        head = fit(head, max_head)
        fill = max(w - 2 - width(head) - width(tail), 1)
        out = [[], [("╭" + head + "─" * fill + tail + "╮", role)]]
        body = self.body()
        most = WRITER_CARD_LINES if self.ev.get("kind") == "agent_write" else CARD_BODY_LINES
        shown = body if len(body) <= most + 1 else body[:most]
        rows = title_rows + [(fit(t, inner), r) for t, r in shown]
        self.cut = head_cut or len(shown) < len(body) or any(width(t) > inner for t, _ in shown)
        if len(shown) < len(body):
            rows.append((f"… {len(body) - len(shown)} more lines (v views it all)", Q))
        if self.ev.get("kind") == "command" and self.state == "shown":
            how = f"click it, press Alt+{self.key}," if self.key else "click it,"
            rows.append((f"{how} or /run {self.id}, to send it to your shell; hoplon never runs it", A))
        if self.detail:
            rows.append((fit(one_row(self.detail), inner), R if self.state == "error" else Q))
        for t, r in rows:
            out.append([("│ ", role), (t, r), (" " * (inner - width(t)) + " │", role)])
        out.append([("╰" + "─" * (w - 2) + "╯", role)])
        return out


# --------------------------------------------------------------------------
# State: hoplon's events in, the user's messages out. No curses here, so it can be tested.

SANDBOX_MAX_RUNS = 200
SANDBOX_MAX_CHARS = 160 * 1024


def apply_run_output(runs, ev):
    """Apply one run_output event to the list of live sandbox run records (in place). Returns the run or None."""
    rid = ev.get("id")
    if not isinstance(rid, str) or not rid:
        return None
    run = None
    for r in reversed(runs):
        if r["id"] == rid:
            run = r
            break
    if run is None or (ev.get("start") and not run["running"]):
        run = {
            "id": rid,
            "command": "",
            "item": ev.get("item"),
            "label": ev.get("label"),
            "network": bool(ev.get("network")),
            "text": "",
            "truncated": False,
            "running": True,
            "exit": None,
            "stopped": False,
            "seconds": None,
            "note": "",
        }
        runs.append(run)
        if len(runs) > SANDBOX_MAX_RUNS:
            del runs[:len(runs) - SANDBOX_MAX_RUNS]
    if isinstance(ev.get("command"), str):
        run["command"] = ev["command"]
    if ev.get("item") is not None:
        run["item"] = ev["item"]
    if isinstance(ev.get("label"), str):
        run["label"] = ev["label"]
    if ev.get("network"):
        run["network"] = True
    chunk = ev.get("text")
    if isinstance(chunk, str) and chunk:
        room = SANDBOX_MAX_CHARS - len(run["text"])
        if room > 0:
            run["text"] += chunk[:room]
            if len(chunk) > room:
                run["truncated"] = True
        else:
            run["truncated"] = True
    if ev.get("truncated"):
        run["truncated"] = True
    if ev.get("done"):
        run["running"] = False
        run["exit"] = ev.get("exit")
        run["stopped"] = bool(ev.get("stopped"))
        if isinstance(ev.get("seconds"), (int, float)):
            run["seconds"] = ev["seconds"]
        if isinstance(ev.get("note"), str):
            run["note"] = ev["note"]
    return run


class Model:
    def __init__(self, features=None):
        self.features = load_features(core=CORE) if features is None else features   # see tui/features
        self.blocks = []
        self.cards = {}
        self.pending = []          # cards waiting for a decision, oldest first
        self.agents = {}           # sub-agent id -> its last "agent" event, and when it came ("at"); the whole session
        self.reply = None          # the reply being streamed
        self.busy = False          # a turn is running
        self.busy_since = None     # monotonic timestamp when the current turn started
        self.turn_saw = False      # whether hoplon emitted any reply, proposal or notice during this turn
        self.run_card = None       # the card of a run message that asks (a pane's), until its "ran"
        self.run_busy = False      # busy only because of such a card, not a turn
        self.queued = []           # messages typed while busy
        self.queue_serial = 0      # the next UserMsg.qid
        self.outbox = []           # messages for hoplon
        self.next_attachments = [] # reviewed shell context for the next prompt the user submits
        self.hello = None
        self.coding = False
        self.runner = None         # the profile's sandbox, from hello and network events
        self.sandbox_runs = []     # live run records for the sandbox tab (kept even while the tab is hidden)
        self.sandbox_running = False
        self.audit_scope = "session"
        self.context = None        # (used, limit)
        self.limit_source = None   # where the limit came from: setting, model list or default (a guess); None: not said
        self.doing = None          # what the reply streaming now is doing ("thinking · ~3,200 tokens"), or None
        self.gen = None            # this turn's generated [tokens, seconds, estimated], summed over its requests
        self.exited = None         # hoplon's exit code once it has gone
        self.quit = False
        self.profile_state = None     # hoplon's last profile event: name, path, own, changes (tui/features/profile.py)
        self.quit_after_save = False  # "s" to the quit question: quit once the save is done
        self.shell = False         # a shell pane is there (inside hoplon-tui)
        self.shell_where = None
        self.shell_container = None  # the container tool the shell pane is running now (foreground_container)
        self.shell_run = None      # the card whose command is running in the shell pane
        self.skills = None         # hoplon's skill list, once asked for
        self.show_skills = False   # print the next skill list in the conversation (the user typed /skills)
        self.ask = None            # a question of ours in place of the input box: run or share
        self.typing = False        # the prompt box holds text of yours: no question takes its keys meanwhile
        self.actions = []          # things for the screen to do: ("share", "last"), ("focus_shell",)
        self.panes = []            # messages for the other panes: (role, message)
        self.recent = []           # the shell pane's latest commands, for the info panel
        self.turn = 0              # turns sent to hoplon so far
        self.exchanges = {}        # turn: [first, last] exchange with the endpoint, for /raw
        self.plan = None           # the approved plan, as hoplon last reported it
        self.plan_cmds = {}        # (plan id, step number) -> approved command, consumed before execution
        self.plan_context = None   # execution pane and directory reviewed for automatic runs
        self.plan_auto = False     # run those commands as they come, without asking again

    def add(self, block):
        if "turn" not in vars(block):
            block.turn = self.turn
        self.blocks.append(block)
        return block

    def audit_cards(self):
        """Compact, masked/escaped card lookup for pairing audit entries with this session's proposals."""
        out = {}
        for cid, card in list(self.cards.items())[-400:]:
            ev = card.ev
            info = {"kind": ev.get("kind")}
            for k in ("command", "path", "tool", "set", "reason", "network"):
                if ev.get(k) is not None:
                    info[k] = ev[k]
            if isinstance(ev.get("diff"), str) and ev["diff"]:
                info["diff"] = ev["diff"][:16384]
            if isinstance(card.output, str) and card.output:
                info["output"] = card.output[:16384]
            out[cid] = info
        return out

    def note(self, text, role=Q):
        self.add(Note(text, role, MARK[role] + " " if role in MARK else "  "))

    def number_commands(self):
        """Alt+1 for the newest command proposal, Alt+2 for the one before, up to MENU_KEYS."""
        cmds = [c for c in self.cards.values() if c.ev.get("kind") == "command"]
        live = [c for c in cmds if c.state != "declined"]          # a declined one keeps /run, not a key
        keys = {id(c): i + 1 for i, c in enumerate(reversed(live)) if i < MENU_KEYS}
        for c in cmds:
            key = keys.get(id(c))
            if c.key != key:
                c.key = key
                c.changed()

    def keyed(self, n):
        return next((c for c in self.cards.values() if c.ev.get("kind") == "command" and c.key == n), None)

    def send(self, msg):
        self.outbox.append(msg)

    def ask_approval(self, kind, ev):
        """An approval question for a feature's request. Only the core builds and answers these. fixtures_use offers
        exactly the digest hoplon listed; hoplon refuses it if the files changed since, and checks again before runs."""
        if kind == "fixtures_use" and isinstance(ev, dict) and isinstance(ev.get("digest"), str):
            self.ask = {"kind": kind, "digest": ev["digest"],
                        "question": clean(str(ev.get("ask") or "Use these samples for this job?"))}
        elif kind == "fixtures_clear":
            self.ask = {"kind": kind, "question": "Delete the samples folder and everything in it?"}
        elif kind == "not_secret" and isinstance(ev, dict) and isinstance(ev.get("path"), str) \
                and isinstance(ev.get("sha256"), str):
            self.ask = {"kind": kind, "marks": [{"path": ev["path"], "sha256": ev["sha256"]}], "what": ev["path"],
                        "question": f"Does {clean(ev['path'])} hold no real secrets? Then the sandbox stops hiding it "
                                    "and reads of it stop asking, until it changes."}
        elif kind == "not_secret" and isinstance(ev, dict) and isinstance(ev.get("marks"), list) and ev["marks"] \
                and all(isinstance(x, dict) and isinstance(x.get("path"), str) and isinstance(x.get("sha256"), str)
                        for x in ev["marks"]):
            n, folder = len(ev["marks"]), clean(str(ev.get("folder") or "."))
            self.ask = {"kind": kind, "marks": [{"path": x["path"], "sha256": x["sha256"]} for x in ev["marks"]],
                        "what": f"the {n} file{'s' if n != 1 else ''} in {folder}/",
                        "question": f"Do all {n} file{'s' if n != 1 else ''} you saw in {folder}/ hold no real secrets? "
                                    "Then the sandbox stops hiding them and reads of them stop asking, until each "
                                    "changes. (n marks none of them; s on one file marks just that one.)"}
        elif kind == "permission" and isinstance(ev, dict) and ev.get("mark") in ("w", "r") \
                and isinstance(ev.get("path"), str) and ev["path"]:
            what = "read-only" if ev["mark"] == "r" else "writable"
            shown = clean(ev["path"]) + ("/" if ev.get("folder") and not ev["path"].endswith("/") else "")
            project = ev.get("scope") == "project"
            self.ask = {"kind": kind, "mark": ev["mark"], "path": ev["path"], "folder": ev.get("folder") is True,
                        "scope": "project" if project else "session", "what": shown,
                        "question": f"Make {shown} {what}, "
                                    + ("for this project, kept outside it for every later run?" if project
                                       else "for this session?")
                                    + " (Only you can: a tool or sub-agent can't ask this, and it is logged.)"}
        elif kind == "permission_remove" and isinstance(ev, dict) and isinstance(ev.get("path"), str) and ev["path"]:
            self.ask = {"kind": kind, "path": ev["path"], "what": clean(ev["path"]),
                        "question": f"Stop keeping the choice for {clean(ev['path'])} in this project? (Only you can, "
                                    "and it is logged.)"}
        elif kind == "permission_first":
            self.ask = {"kind": kind, "what": "this project's defaults",
                        "question": "First time in this project. Keep hoplon's defaults, and not ask again? "
                                    + " ".join(clean(str(x)) + "." for x in (ev or {}).get("defaults") or [])}
        elif kind == "leftovers_clean" and isinstance(ev, dict) and isinstance(ev.get("ids"), list) and ev["ids"]:
            n = len(ev["ids"])
            self.ask = {"kind": kind, "ids": [i for i in ev["ids"] if isinstance(i, str)],
                        "question": f"Remove the {n} stale leftover{'s' if n != 1 else ''} marked ✗ "
                                    "(not those marked !)?"}
        elif kind == "memory_forget" and isinstance(ev, dict) and ev.get("scope") in ("user", "project") \
                and isinstance(ev.get("name"), str) and ev["name"]:
            self.ask = {"kind": kind, "scope": ev["scope"], "name": ev["name"],
                        "question": f"Forget memory {clean(ev['scope'])}/{clean(ev['name'])}?"}

    def feature(self, name):
        return next((f for f in self.features if f.name == name), None)

    def commands(self):
        """Every command there is, for /help and completion: the core's first, then each feature's."""
        return command_list(self.features)

    def takes(self, role, kind):
        """Does some feature take this kind of request from this role?"""
        return any(role in f.requests.get(kind, ()) for f in self.features)

    def run_started(self, card):
        """A command was typed into the shell pane to run, so features that held it back let go of it."""
        for f in self.features:
            f.run_started(self, card)

    # -- from hoplon

    def handle(self, ev):
        t = ev.get("type")
        if t not in ("text", "progress", "generated", "run_output"):    # these come mid-reply and add no block
            self.reply = None
        if t in ("text", "proposal", "notice", "plan", "work"):
            self.turn_saw = True
        if t == "hello":
            self.hello, self.coding, self.runner = ev, bool(ev.get("coding")), ev.get("runner")
            self.take_context(ev.get("context"))
            self.add(Banner(ev, self.shell_where))
            if "skills" in (ev.get("features") or []):
                self.send({"type": "skills"})          # for the info panel; not printed
        elif t == "text":
            if self.reply is None:
                self.reply = self.add(Reply())
            self.reply.add(ev.get("text", ""))
        elif t == "proposal":
            card = self.add(Card(ev))
            self.cards[card.id] = card
            if ev.get("auto") and (ev.get("kind") == "sandbox" or
                                   (ev.get("kind") == "finish" and (ev.get("test") or ev.get("check")))):
                card.start(self.can_stop())
            elif ev.get("auto") and ev.get("kind") in ("tool", "agent"):
                card.state = "running"
            elif ev.get("auto") and ev.get("approved_file"):
                card.state = "accepted"                 # shown in full: an edit that didn't ask
                card.detail = "applied without asking: you approved an edit to this file earlier (/edits)"
            elif ev.get("auto"):
                card.state = "auto"
            elif ev.get("kind") == "command":
                card.state = "shown"
                self.number_commands()
                if ev.get("preapproved") and self.command_authorized(card) and self.shell:
                    self.actions.append(("plan_cmd", card))
            elif ev.get("kind") == "samples":
                card.state = "shown"                    # nothing to approve: you make them, then /fixtures
            elif (ev.get("kind") == "external" and not ev.get("must_ask")   # hoplon says to ask you: no feature answers
                  and any(f.external(self, card, None) for f in self.features)):
                pass                                    # a feature answers it (a read-only call of a panel's)
            elif ev.get("kind") == "invalid":
                card.state = "error"
                card.detail = f"the model asked for a tool that does not exist: {ev.get('tool', '?')}"
            else:
                self.pending.append(card)
                if ev.get("asked_by") == "user":
                    self.asking_run(card)
        elif t == "agent":
            if isinstance(ev.get("id"), str):
                self.agents[ev["id"]] = dict(ev, at=time.monotonic())
            card = self.cards.get(ev.get("id"))
            if card:
                num = lambda k: ev[k] if isinstance(ev.get(k), int) else 0      # noqa: E731
                done = {"done": "reported", "limit": "reported at its limit", "stopped": "stopped",
                        "error": "failed"}.get(ev.get("state"))
                done = done or ("ended, needs you" if ev.get("state") == "waiting" else None)
                card.agent_progress = (f"step {num('step')}/{num('max_steps')} · {num('tokens'):,} tokens"
                                       if not done else
                                       f"{done}: {num('step')} steps, {num('tokens'):,} tokens, {num('seconds')} s")
                card.agent_end = agent_end_lines(ev)
                card.changed()
            for f in self.features:
                if "agent" in f.events:
                    f.event(self, ev)
        elif t == "result":
            card = self.cards.get(ev.get("id"))
            if card:
                card.state = {"ok": "done", "stopped": "stopped", "skipped": "stopped",
                              "deferred": "auto"}.get(ev.get("status"), "error")
                card.detail = ev.get("detail") or ""
                if isinstance(ev.get("output"), str):
                    card.output = ev["output"]
                card.changed()
        elif t == "plan":
            was, self.plan = self.plan, ev.get("plan")
            if self.plan is None:
                self.plan_cmds, self.plan_auto, self.plan_context = {}, False, None
                if was:
                    self.note("plan dropped: everything asks again", W)
            elif not was or was.get("id") != self.plan.get("id"):
                n = sum(1 for st in self.plan.get("steps") or [] if st.get("approved"))
                self.note(f"plan {self.plan.get('id')} approved: {n} step{'s' if n != 1 else ''}"
                          + ("; planned commands run on their own" if self.plan_auto else
                             "; each planned command asks once") + " · /plan shows it", D)
        elif t == "progress":
            self.doing = progress_text(ev)
        elif t == "run_output":
            if apply_run_output(self.sandbox_runs, ev) is not None:
                self.sandbox_running = any(r.get("running") for r in self.sandbox_runs)
                self.panes.append(("sandbox", {"type": "run", "ev": ev}))
                self.actions.append(("sandbox_tab", self.sandbox_running))
        elif t == "audit":
            if ev.get("scope") in ("session", "all"):
                self.audit_scope = ev["scope"]
            self.panes.append(("audit", dict(ev, cards=self.audit_cards())))
        elif t == "generated":
            n, secs = ev.get("tokens"), ev.get("seconds")
            if type(n) is int and n >= 0 and isinstance(secs, (int, float)) and secs >= 0:
                g = self.gen or [0, 0.0, False]
                self.gen = [g[0] + n, g[1] + secs, g[2] or bool(ev.get("estimated"))]
        elif t == "done":
            if ev.get("exchanges"):
                self.exchanges[self.turn] = ev["exchanges"]
            was_busy, saw = self.busy, self.turn_saw
            self.busy = False
            self.busy_since = None
            self.turn_saw = False
            self.doing = None
            self.agents_over("stopped before it reported: the turn ended")
            if self.gen and self.gen[0]:
                self.note(gen_text(*self.gen))
            self.gen = None
            self.retire("the turn ended before you answered")
            self.context = ((ev.get("context") or {}).get("used"), (ev.get("context") or {}).get("limit"))
            self.take_context(ev.get("context"))
            if ev.get("reason") == "step_limit":
                self.note("hoplon paused: many steps in a row ran without you deciding anything (max_steps); "
                          "send a message to continue", W)
            elif ev.get("reason") == "work_limit":
                self.note("the work session paused at a limit: send a message to go on, or /work end", W)
            elif was_busy and ev.get("reason") == "reply" and not saw:
                self.note("the model returned no reply (/raw shows what the endpoint sent)", W)
            self.next_queued()
            for f in self.features:
                if "done" in f.events:
                    f.event(self, ev)
        elif t == "context":
            self.context = (ev.get("used"), ev.get("limit"))
            self.take_context(ev)
        elif t == "error" and any(f.error(self, ev) for f in self.features):
            pass                           # a feature's own request failed, and it has said so
        elif t == "error" and ev.get("code") == "not_running":
            self.note("nothing is running in the sandbox now")     # it ended as the stop was sent
        elif t == "error":
            if ev.get("exchanges"):
                self.exchanges[self.turn] = ev["exchanges"]
            self.note(f"error: {ev.get('message', '')}", R)
            turn_ended = "exchanges" in ev or (
                not self.pending and ev.get("code") not in ("busy", "unknown_id", "bad_message",
                                                            "unknown_type", "not_running", "image"))
            if self.busy and turn_ended:
                self.busy = False          # a failed turn ends without a done event
                self.busy_since = None
                self.turn_saw = False
                self.doing = self.gen = None
                self.agents_over("stopped before it reported: the turn ended with an error")
                if self.pending:
                    self.retire("the turn ended with an error")
                self.next_queued()
        elif t == "notice":
            self.note(clean(ev.get("message", "")), W)
        elif t == "coding":
            self.coding = bool(ev.get("on"))
            self.note(f"coding mode is {'on' if self.coding else 'off'}", W if self.coding else Q)
        elif t == "log":
            unlocked = bool(ev.get("unlocked"))
            if unlocked:
                self.note("hoplon_log is unlocked for this session (metadata only; /log lock locks it again)", W)
            else:
                self.note("hoplon_log is locked (/log unlock lets the model query audit metadata for this session)", Q)
        elif t == "network":
            self.runner = ev.get("runner")
            self.note(self.network_text(), W if (self.runner or {}).get("network") else Q)
        elif t == "skills":
            rows = ev.get("skills") or []
            self.skills = rows
            if not self.show_skills:
                return
            self.show_skills = False
            if not rows:
                self.note("no skills found (hoplon --list-skills shows where they are looked for)")
            for r in rows:
                src = clean(str(r.get("source", "")))
                hidden = [clean(str(h)) for h in r.get("hidden") or ()]
                where = f"  ({src}{f'; {chr(44).join(hidden)} hidden' if hidden else ''})" if src else ""
                self.note(f"{'*' if r.get('active') else ' '} {clean(r.get('name', '')):20} {r.get('status', ''):10} "
                          f"{clean(r.get('description', ''))}{where}", "" if r.get("active") else Q)
            if any(r.get("status") != "blessed" for r in rows):
                self.note("hoplon --list-skills shows the command that blesses each one")
        elif t == "compacted":
            ctx = ev.get("context") or {}
            if isinstance(ctx.get("used"), int) and isinstance(ctx.get("limit"), int):
                self.context = (ctx["used"], ctx["limit"])
            self.take_context(ctx)
            if ev.get("setting_only"):
                pct = ev.get("auto_compact")
                src = clean(str(ev.get("auto_compact_from") or "config"))
                lim = ctx.get("limit")
                if pct:
                    self.note(f"auto-compact: {pct}% of {lim} tokens ({src})", D)
                else:
                    self.note(f"auto-compact: off ({src})", Q)
            else:
                pruned, summary, note = ev.get("pruned") or 0, ev.get("summary"), ev.get("note")
                if not pruned and not summary and note:
                    self.note(f"compact: {clean(str(note))} ({ev.get('after')} tokens)", Q)
                else:
                    parts = ([f"pruned {pruned}"] if pruned else []) + (["summarized"] if summary else [])
                    tag = f" ({', '.join(parts)})" if parts else ""
                    verb = "auto-compacted" if ev.get("auto") else "compacted"
                    self.note(f"{verb}{tag}: {ev.get('before')} → {ev.get('after')} tokens", D)
        elif t == "cleared":
            self.blocks, self.cards, self.reply = [], {}, None
            ctx = ev.get("context") or {}
            if isinstance(ctx.get("used"), int) and isinstance(ctx.get("limit"), int):
                self.context = (ctx["used"], ctx["limit"])
            self.take_context(ctx)
            self.note(f"context cleared: the model starts over ({ev.get('dropped', 0)} messages dropped)", D)
        elif t == "attached":
            masked = ev.get("redacted") or {}
            if masked:
                self.note("hoplon masked " + ", ".join(f"{n} {clean(k)}" for k, n in masked.items())
                          + " in what you shared", W)
        else:
            for f in self.features:
                if t in f.events:
                    f.event(self, ev)
            if t == "ran":
                self.run_answered(ev)

    def asking_run(self, card):
        """A run message asks you (no turn is going on, so no "done" follows): until its "ran", hoplon is busy, so
        what you type waits in line and Ctrl-C and /stop decline it."""
        self.run_card = card
        if not self.busy:
            self.busy, self.busy_since, self.run_busy = True, time.monotonic(), True
            self.doing = "running the tool you allowed"

    def run_answered(self, ev):
        """A "ran": the card of the run that asked says how it went, and what waited goes on."""
        card, self.run_card = self.run_card, None
        if card:
            if card in self.pending:
                self.pending.remove(card)
                card.state, card.detail = "stopped", "declined before you answered"
            elif card.state == "accepted":
                card.state = "error" if ev.get("error") else "done"
                card.detail = (clean(str(ev["error"])) if ev.get("error") else
                               f"exit {clean(str(ev.get('exit')))}; the output went to the pane that asked")
            card.changed()
        if self.run_busy:
            self.busy, self.busy_since, self.run_busy, self.doing = False, None, False, None
            self.next_queued()

    def take_context(self, ctx):
        """Remember where the limit came from, from a context dict (hello, done, cleared, model) or a context event.
        An older hoplon doesn't say, and then nothing is shown."""
        src = ctx.get("source") if isinstance(ctx, dict) else None
        if src in LIMIT_SOURCES:
            self.limit_source = src

    def agents_over(self, why):
        """A turn or hoplon has ended, so no sub-agent is still working: one whose own end event never came is shown
        as stopped, never as running."""
        for r in self.agents.values():
            if r.get("state") == "running":     # a "waiting" one has ended already: it needs you, and says what for
                r.update(state="stopped", doing=None, why=why)
                if r.get("kind") == "agent_write":
                    # hoplon never said how its session ended: the branch it was working on isn't known to be kept
                    r.pop("branch", None)
                    r["unseen"] = True
                    r["why"] = why

    def agent_rows(self):
        """The agents tree for the info panel: the main agent, then each sub-agent in the order it started, from
        hoplon's own "agent" events (what it is doing now is hoplon's view of it, never its own words). A delegate
        waiting for your answer is listed too, as waiting for you."""
        now, h = time.monotonic(), self.hello or {}
        ep = h.get("endpoint") or {}
        cards = [c for c in self.pending if c.ev.get("kind") in ("agent", "agent_write")]
        asking = bool(self.pending)
        run = self.running_card()
        working = [r for r in self.agents.values() if r.get("state") == "running" and isinstance(r.get("id"), str)]
        doing = (f"running {clean(run.id)}" if run else self.doing if isinstance(self.doing, str) else
                 f"waiting for sub-agent {one_row(working[-1]['id'])}" if working and self.busy else
                 "waiting for the model" if self.busy else None)
        main = {"id": "main", "parent": None, "task": "", "model": ep.get("model"), "endpoint": ep.get("name"),
                "state": "waiting" if asking else "running" if self.busy else "idle",
                "doing": "waiting for your answer" if asking else doing}
        rows = [main]
        for r in self.agents.values():
            row = {k: r.get(k) for k in ("id", "parent", "task", "model", "endpoint", "state", "step", "max_steps",
                                         "tokens", "doing", "error", "why", "kind", "branch", "asked", "copy", "unseen")}
            secs = r.get("seconds") if isinstance(r.get("seconds"), int) else 0
            row["secs"] = secs + (int(now - r["at"]) if r.get("state") == "running" else 0)
            rows.append(row)
        for c in cards:
            if c.id not in self.agents:
                rows.append({"id": c.id, "parent": "main", "task": one_row(str(c.ev.get("task", "")))[:80],
                             "kind": c.ev.get("kind"),
                             "model": c.ev.get("model"), "endpoint": c.ev.get("endpoint"), "state": "waiting",
                             "doing": "waiting for your answer", "secs": 0})
        return rows

    def running_card(self):
        """The sandboxed run going on now, if any."""
        return next((c for c in reversed(list(self.cards.values()))
                     if c.ev.get("kind") in RUNS and c.state == "running"), None)

    def can_stop(self):
        features = (self.hello or {}).get("features") or []
        return "stop" in features or "interrupt" in features

    def can_halt(self):
        """hoplon stops a whole turn on the stop message, not only a sandboxed run."""
        return "halt" in ((self.hello or {}).get("features") or [])

    def can_log_shell_run(self):
        """hoplon records command cards run in the shell pane in its audit log."""
        return "shell_run" in ((self.hello or {}).get("features") or [])

    def stop(self):
        """/stop and Ctrl-C: ask hoplon to stop the sandboxed run: the stop message, which works over ssh too, or
        from an older hoplon here, a SIGINT to the hoplon child. A hoplon that can halt stops the whole turn."""
        card = self.running_card()
        if not card and self.shell_run:
            self.note(f"stopping {clean(self.shell_run.id)} in the shell pane: Ctrl-C, then TERM and KILL if it "
                      "goes on…", W)
            self.actions.append(("stop_shell",))
        elif not card and self.busy and self.can_halt() and self.exited is None:
            self.note("stopping hoplon's turn: its reply ends at the next words, and what is waiting is declined…", W)
            self.send({"type": "stop"})
        elif not card and any(r.get("state") == "running" for r in self.agents.values()):
            self.note("a sub-agent is working; this hoplon can't stop a turn. It ends at its limits, and what it did stays "
                      "on its branch.", R)
        elif not card:
            self.note("nothing is running in the sandbox. A command in the shell pane stops with Ctrl-C there "
                      "(/shell shows it).")
        elif "stop" in ((self.hello or {}).get("features") or []):
            self.note(f"stopping the sandboxed run {clean(card.id)}…", W)
            self.send({"type": "stop"})
        elif "interrupt" not in ((self.hello or {}).get("features") or []):
            self.note("this hoplon can't stop a sandboxed run; it ends at its time limit", R)
        else:
            self.note(f"stopping the sandboxed run {clean(card.id)}…", W)
            self.actions.append(("interrupt",))

    def tmux_status(self):
        """The sandbox part of tmux's status-right (the header's right side; "waiting for you" is on its left, in
        tmux_header). A tmux format, so only fixed words, a checked proposal id and a number go in."""
        if self.hello is None:
            return ""
        return self.sandbox_status()

    def tmux_header(self):
        """The header's information, after hoplon's badge: the endpoint and model, profile, session, what hoplon is
        doing, a work session and the context gauge. A tmux format, so names are cut to the characters they may
        hold (no "#")."""
        if self.hello is None:
            return ""
        T = palette.band

        def safe(v, n=32):
            return re.sub(r"[^A-Za-z0-9._:@/+=-]", "", str(v or ""))[:n]
        ep, prof = self.hello.get("endpoint") or {}, self.hello.get("profile") or {}
        dim = T("dim")
        # The model is a range of its own: a click on it opens the /model drop-down (hoplon-tui binds it).
        model = safe(ep.get('model'), 200)
        alias = safe(ep.get("alias"))
        shown = (f"{alias} ({safe(shown_model(model, alias)[len(alias) + 2:-1])})" if alias
                 else safe(model, 40)) or "?"
        parts = [f"{dim}{safe(ep.get('name')) or '?'}·#[fg=default]#[range=user|model]{T(bold=True)}"
                 f"{shown} ▾#[nobold]#[norange]"]
        name = (self.profile_state or {}).get("name") or prof.get("name")
        if name:
            parts.append(f"{T('bronze')}{safe(name)}{'*' if self.unsaved() else ''}#[fg=default]")
        if self.hello.get("session"):
            parts.append(f"{dim}{safe(self.hello['session'])}#[fg=default]")
        if self.exited is not None:
            parts.append(f"{T('ember', bold=True)}■ exited#[default]")
        elif self.pending:
            parts.append(f"{T('brass', 'iron', bold=True)} ⏸ waiting for you #[default]")
        elif self.busy:
            parts.append(f"{T('brass', bold=True)}● working#[default]")
        else:
            parts.append(f"{T('patina')}● ready#[default]")
        parts.append(f"{T('patina', bold=True)}◆ coding#[default]" if self.coding else f"{dim}chat#[default]")
        work = self.feature("work")
        info = getattr(work, "info", None) if work else None
        if isinstance(info, dict):
            n, cur = len(info.get("items") or []), info.get("current")
            at = f" {cur}/{n}" if isinstance(cur, int) and n else ""
            parts.append(f"{T('patina', bold=True)}⚒ work{at}#[default]")
        used, limit = self.context if self.context else (None, None)
        if isinstance(used, int) and isinstance(limit, int) and limit > 0:
            pct = min(100, 100 * used // limit)
            tone = "patina" if pct < 70 else "brass" if pct < 90 else "ember"
            full = min(8, round(pct * 8 / 100))
            parts.append(f"{T(tone)}{'━' * full}{dim}{'─' * (8 - full)} {T(tone)}{pct}%#[fg=default]")
        else:
            parts.append(f"{dim}──────── ctx#[fg=default]")
        return " " + f" {dim}│#[fg=default] ".join(parts) + " "

    def session_facts(self):
        """What `hoplon-tui --list` shows of this conversation that can change: its profile, endpoint and state."""
        h = self.hello or {}
        if self.exited is not None:
            state = "exited"
        elif self.pending or self.ask:
            state = "waiting"
        elif self.busy:
            state = "busy"
        else:
            state = "starting" if self.hello is None else "idle"
        prof = (self.profile_state or {}).get("name") or (h.get("profile") or {}).get("name")
        return {"profile": str(prof or ""), "endpoint": str((h.get("endpoint") or {}).get("name") or ""),
                "state": state}

    def shell_title(self):
        """The shell pane's title: whether what you type there is live. A tmux format, so the host is reduced to
        the characters a host name has."""
        hints = " · Ctrl-` hides it · right-click: shell context"
        where = self.shell_where or ""
        if where.startswith("inside"):
            return f"{palette.tmux('patina', bold=True)}⊡ your shell, {tmux_text(where)}#[default]{hints}"
        if not where.startswith("OUTSIDE"):
            return f"your shell, isolation unverified{hints}"
        host = re.sub(r"[^A-Za-z0-9._@-]", "", socket.gethostname()) or "?"
        return f"{palette.tmux('brass', bold=True)}▲ LIVE: your shell on {host}#[default]{hints}"

    def sandbox_status(self):
        box = ""
        if self.shell_container in CONTAINER_RUNS:                 # a fixed name: safe in a tmux format
            box = (f" {palette.band('brass', bold=True)}⏵ {self.shell_container} in your shell · Ctrl-C there"
                   f"#[default] │")
        return box + self.model_sandbox_status()

    def model_sandbox_status(self):
        card = self.running_card()
        if card and PROPOSAL_ID.fullmatch(card.id):
            return f" {palette.band('patina', bold=True)}⏵ sandbox {card.id} {card.elapsed()}s#[default] │"
        if card:
            return f" {palette.band('patina', bold=True)}⏵ sandbox {card.elapsed()}s#[default] │"
        if BOXED in (where := hoplon_path(self.hello)):            # hoplon's own place: 📦🌐hoplon
            return f" {palette.band('patina')}{mark(where)}#[default] │"
        if self.runner and not self.runner.get("problem"):
            return f" {palette.band('patina')}⊡ model's runs sandboxed#[default] │"
        return f" {palette.band('ember', bold=True)}▲ no sandbox#[default] │"

    def network_text(self):
        r = self.runner
        if not r:
            return "no sandbox: the profile has no 'sandbox'"
        if r.get("problem"):
            return f"the profile's sandbox can't run here: {clean(r['problem'])}"
        return (f"sandbox network is {'ON: each sandboxed run asks first' if r.get('network') else 'off'}"
                + ("" if self.coding else " (the sandbox is used in coding mode)") + " · /network on|off")

    def retire(self, why):
        """The turn is over (it was stopped, or hoplon has gone): nothing still waits for an answer, and nothing
        still runs, so no card asks or keeps its clock going, and Ctrl-C quits again."""
        for card in self.pending:
            card.state, card.detail = "stopped", why
            card.changed()
        self.pending = []
        for card in self.cards.values():
            if card.ev.get("kind") in RUNS and card.state == "running":
                card.state, card.detail = "stopped", card.detail or "stopped"
                card.changed()
        stopped_any = False
        for r in self.sandbox_runs:
            if r.get("running"):
                r["running"], r["stopped"] = False, True
                stopped_any = True
        if stopped_any or self.sandbox_running:
            self.sandbox_running = False
            self.panes.append(("sandbox", {"type": "sync", "runs": list(self.sandbox_runs)}))
            self.actions.append(("sandbox_tab", False))

    def exit(self, code, err=""):
        self.exited, self.busy, self.busy_since, self.turn_saw = code, False, None, False
        self.agents_over("stopped before it reported: hoplon exited")
        for card in self.cards.values():
            if card.ev.get("kind") in RUNS and card.state == "running":
                card.state, card.detail = "error", "hoplon exited before it finished"
                card.changed()
        self.retire("hoplon exited")
        for f in self.features:
            f.exited(self)
        for ln in err.strip().splitlines()[-5:]:
            self.note(clean(ln), R)
        self.note(f"hoplon exited (code {code}). /quit or Ctrl-D to leave.", R)

    # -- from the user

    def submit(self, text):
        if not text.strip():
            return
        if text.startswith("/") and not text.startswith("//"):
            self.command(text.strip())
            return
        if text.startswith("//"):
            text = text[1:]
        attachments, self.next_attachments = self.next_attachments, []
        self.say(text, attachments=attachments)

    def say(self, text, attachments=()):
        if self.exited is not None:
            self.note("hoplon is not running", R)
        elif self.busy:
            msg = self.add(UserMsg(text, queued=True, attachments=attachments))
            self.queue_serial += 1
            msg.qid = self.queue_serial
            self.queued.append(msg)
        else:
            self.turn += 1
            self.send_turn(self.add(UserMsg(text, attachments=attachments)))

    def last_queued_message(self):
        """The newest message still waiting for the reply to end (a queued command isn't one), or None."""
        for item in reversed(self.queued):
            if isinstance(item, UserMsg):
                return item
        return None

    def editing_queued(self, qid):
        """The prompt box holds the queued message qid for editing (or, with None, no longer does): its card says so."""
        for item in self.queued:
            if isinstance(item, UserMsg) and item.mark == "editing" and item.qid != qid:
                item.mark = ""
                item.changed()
        msg = self.last_queued_message()
        if qid is not None and msg is not None and msg.qid == qid and msg.mark != "editing":
            msg.mark = "editing"
            msg.changed()

    def edit_queued(self, qid, text):
        """What you sent after recalling the queued message qid: its text becomes text, or, text being empty, it is
        withdrawn. False when it is no longer the last one queued (it was sent meanwhile): the caller then treats
        text as a new message, so nothing typed is lost."""
        msg = self.last_queued_message()
        if msg is None or msg.qid != qid:
            return False
        msg.mark = ""
        if text.startswith("/") and not text.startswith("//") or not text.strip():
            self.queued.remove(msg)               # emptied, or turned into a command: the message is taken back
            msg.queued, msg.mark = False, "withdrawn"
            msg.changed()
            return bool(not text.strip())
        msg.text = text[1:] if text.startswith("//") else text
        msg.changed()
        return True

    def can_look(self):
        """hoplon answers commands that only look even while it is replying."""
        return "busy_reads" in ((self.hello or {}).get("features") or [])

    def looks_now(self, cmd, arg, feature=None):
        """cmd ARG only looks, and hoplon can answer it during this reply."""
        looks = feature.looks(cmd, arg) if feature is not None else LOOKS.get(cmd, lambda a: False)(arg)
        return looks and self.can_look()

    def wait_for_reply(self, line):
        """A command that changes something, typed during a reply: it waits its turn behind what is queued."""
        if self.exited is not None:
            self.note("hoplon is not running", R)
        else:
            self.queued.append(self.add(QueuedCommand(line)))

    def share(self, label, text, message):
        """Send reviewed output: as an attachment, so hoplon masks secrets in it, then a message about it."""
        self.say(message, attachments=[{"type": "attach", "label": label, "text": text}])

    def next_queued(self):
        """What was typed during the reply, in order: commands run until a message starts the next turn."""
        while self.queued and not self.busy and self.exited is None:
            msg = self.queued.pop(0)
            if isinstance(msg, QueuedCommand):
                self.blocks.remove(msg)
                self.note(f"{clean(msg.line)} (typed during the reply):")
                self.command(msg.line)
                continue
            self.turn += 1
            msg.queued, msg.turn = False, self.turn
            msg.changed()
            self.blocks.remove(msg)
            self.add(msg)
            self.send_turn(msg)

    def send_turn(self, msg):
        self.busy, self.busy_since, self.turn_saw = True, time.monotonic(), False
        for attachment in msg.attachments:
            self.send({k: v for k, v in attachment.items() if k != "decline"})
        self.send({"type": "user", "text": msg.text})

    def command(self, line):
        cmd, _, arg = line.partition(" ")
        arg = arg.strip()
        feature = next((f for f in self.features if cmd in f.commands), None)
        to_hoplon = cmd in TO_HOPLON or (feature is not None and cmd in feature.to_hoplon)
        if to_hoplon and self.exited is not None:
            self.note("hoplon is not running", R)
        elif to_hoplon and self.busy and not self.looks_now(cmd, arg, feature):
            self.wait_for_reply(line)
        elif cmd == "/help":
            for c, d in self.commands().items():
                self.note(f"{c:9} {d}")
            self.note("Enter sends · Alt+Enter or \\ then Enter adds a line · ↑↓ move by row, then through earlier messages · "
                      "PgUp/PgDn scroll · End with nothing typed (or Shift-End), or a click on the "
                      "\"more lines below\" line, goes back to the bottom and follows again · // starts a message with /")
            self.note("In the shell pane, hoplon-ssh [ssh options] HOST connects so commands on that host can be "
                      "followed and /run can send them there (plain ssh can't be)")
            self.note("Alt+1 … Alt+9 open the menu of a command proposal, Alt+1 the newest (as its card says); "
                      "↑↓ and Enter, or the letter shown, choose")
            for f in self.features:
                f.help(self)
        elif cmd == "/coding":
            if arg in ("on", "off"):
                self.send({"type": "coding", "on": arg == "on"})
            else:
                self.note(f"coding mode is {'on' if self.coding else 'off'} (/coding on|off)")
        elif cmd == "/network":
            if arg in ("on", "off"):
                self.send({"type": "network", "on": arg == "on"})
            elif arg:
                self.note("usage: /network, /network on or /network off", R)
            else:
                self.note(self.network_text())
        elif cmd == "/skills":
            self.show_skills = True
            self.send({"type": "skills"})
        elif cmd == "/skill":
            name, _, state = arg.rpartition(" ")
            if not name or state not in ("on", "off"):
                self.note("usage: /skill NAME on|off", R)
            else:
                self.note(f"skill {clean(name)}: {state} from your next message", Q)
                self.send({"type": "skill", "name": name, "on": state == "on"})
        elif feature and feature.needs and feature.needs not in ((self.hello or {}).get("features") or []):
            self.note(f"this hoplon can't {feature.cant}", R)
        elif feature:
            feature.command(self, cmd, arg)
        elif cmd == "/compact":
            if not arg:
                self.send({"type": "compact"})
            elif arg == "auto":
                self.send({"type": "compact", "auto": "show"})
            elif arg.startswith("auto "):
                val = arg[5:].strip().rstrip("%")
                if val in ("off", "0"):
                    self.send({"type": "compact", "auto": False})
                elif val.isdecimal() and 20 <= int(val) <= 95:
                    self.send({"type": "compact", "auto": int(val)})
                else:
                    self.note("usage: /compact, /compact auto, /compact auto N (20-95) or /compact auto off", R)
            else:
                self.note("usage: /compact, /compact auto, /compact auto N (20-95) or /compact auto off", R)
        elif cmd == "/log":
            if not arg:
                self.send({"type": "log"})
            elif arg in ("unlock", "lock"):
                self.send({"type": "log", "unlocked": arg == "unlock"})
            else:
                self.note("usage: /log, /log unlock or /log lock", R)
        elif cmd in ("/run", "/share", "/shell", "/mark", "/history") and not self.shell:
            self.note(f"{cmd} needs the shell pane: start hoplon with hoplon-tui", R)
        elif cmd == "/run":
            cards = [c for c in self.cards.values() if c.ev.get("kind") == "command"]
            card = self.cards.get(arg) if arg else (cards[-1] if cards else None)
            if not card or card.ev.get("kind") != "command":
                self.note("no command proposal to run" + (f" with id {arg}" if arg else ""), R)
            else:
                self.ask = {"kind": "run", "card": card, "command": card.ev.get("command", ""), "edited": False}
        elif cmd == "/share":
            if re.fullmatch(r"#?[0-9]{1,9}", arg):
                self.actions.append(("share_cmd", int(arg.lstrip("#"))))
            elif arg not in ("", "mark", "all"):
                self.note("usage: /share, /share N, /share mark or /share all", R)
            else:
                self.actions.append(("share", arg or "last"))
        elif cmd == "/history":
            self.actions.append(("commands",))
        elif cmd == "/mark":
            self.actions.append(("mark",))
        elif cmd == "/shell":
            self.actions.append(("focus_shell",))
        elif cmd == "/panel" and arg.strip() and self.feature("panels"):
            self.feature("panels").command(self, cmd, arg)
        elif cmd == "/panel" and arg.strip():
            self.note("this hoplon-tui has its panels feature switched off", W)
        elif cmd == "/panel":
            self.actions.append(("panel",))
        elif cmd == "/tab":
            self.actions.append(("tab", arg.strip()))
        elif cmd == "/view":
            self.actions.append(("view", arg.strip()))
        elif cmd == "/audit":
            self.actions.append(("audit_tab",))
        elif cmd == "/stop":
            self.stop()
        elif cmd == "/limit":
            arg = arg.strip()
            if not self.shell_run:
                self.note("no command from a card is running in the shell pane. A plan step's time limit is "
                          "live_timeout, in config.json or the profile (0: none); one you run has none.")
            elif arg == "off" or (arg.isdigit() and 0 < int(arg) <= 86400):
                self.actions.append(("limit", None if arg == "off" else int(arg)))
            elif arg:
                self.note("usage: /limit off, or /limit SECONDS (from the command's start, up to 86400)", R)
            else:
                lim = self.shell_run.limit
                self.note(f"{clean(self.shell_run.id)}: " + (f"stopped at {lim}s" if lim else "no time limit"))
        elif cmd == "/plan":
            if arg == "clear" and self.busy:
                self.wait_for_reply("/plan clear")
            elif arg == "clear":
                self.plan_cmds, self.plan_auto, self.plan_context = {}, False, None
                self.send({"type": "plan", "clear": True})
            elif arg:
                self.note("usage: /plan or /plan clear", R)
            elif not self.plan:
                self.note("no plan approved")
            else:
                self.note(f"plan {self.plan.get('id')}: {clean(self.plan.get('goal', ''))}", A)
                for st in self.plan.get("steps") or []:
                    mark = {"done": "✓", "todo": "·", "left out": "✗"}.get(st.get("status"), "?")
                    self.note(f"  {mark} {st.get('n', '?'):>2}. {step_text(st)}"
                              + (" (you changed it)" if st.get("edited") else "")
                              + (" (left out)" if st.get("status") == "left out" else ""),
                              D if st.get("status") == "done" else Q if st.get("status") == "left out" else "")
        elif cmd == "/context":
            used, limit = self.context or (None, None)
            self.note(f"context: {used}/{limit} tokens" if used is not None else "context: not measured yet")
            if self.limit_source:
                self.note(limit_text(self.limit_source), Q if self.limit_source != "default" else W)
        elif cmd == "/clear":
            if "clear" in ((self.hello or {}).get("features") or []):
                self.send({"type": "clear"})
            else:
                self.blocks = []
                self.note("this hoplon can't clear its context; only the screen was cleared", W)
        elif cmd in ("/quit", "/exit"):
            self.leave()
        else:
            self.note(f"unknown command {cmd} (/help lists them)", R)

    def unsaved(self):
        """The running profile's unsaved changes, or [] (none, or no profile)."""
        st = self.profile_state or {}
        return [clean(str(x)) for x in st.get("changes") or []] if st.get("name") else []

    def leave(self):
        """Quit, unless the running profile has unsaved changes and hoplon is still there to save them: then ask."""
        if self.unsaved() and self.exited is None and not self.ask:
            self.ask = {"kind": "profile_quit", "question": f"The profile {clean(self.profile_state['name'])} has "
                        f"unsaved changes ({' '.join(self.unsaved())})."}
        elif not self.ask or self.ask.get("kind") != "profile_quit":
            self.quit = True

    def snapshot(self):
        """What the info panel shows. Proposal titles and details are escaped here and again where drawn."""
        h = self.hello or {}
        ep, sb, prof = h.get("endpoint") or {}, h.get("sandbox"), h.get("profile") or {}
        run = self.running_card()
        view = {
            "session": {"endpoint": ep.get("name"), "model": ep.get("model"), "profile": (self.profile_state or {}).get("name") or prof.get("name"),
                        "session": h.get("session"), "sandbox": sb.get("name") if sb else None,
                        "shell_where": self.shell_where,
                        "hoplon_path": mark(hoplon_path(h)), "hoplon_boxed": BOXED in hoplon_path(h)},
            "coding": self.coding, "busy": self.busy, "doing": self.doing if self.busy else None,
            "unsaved": self.unsaved(),
            "context": list(self.context or (None, None)), "limit_source": self.limit_source,
            "runner": self.runner and {"network": bool(self.runner.get("network")), "problem": self.runner.get("problem"),
                                       "image": self.runner.get("image")},
            "running": run and {"id": clean(run.id), "secs": run.elapsed(), "stoppable": run.stoppable},
            "skills": self.skills,
            "proposals": [{"id": c.id, "title": c.title(), "state": c.state, "detail": clean(c.detail)}
                          for c in self.cards.values() if c.state != "auto"],
            "commands": self.recent,
            "agents": self.agent_rows(),
            "plan": self.plan and {"goal": clean(self.plan.get("goal", "")), "auto": self.plan_auto,
                                   "steps": [{"n": st.get("n"), "text": step_text(st), "status": st.get("status")}
                                             for st in self.plan.get("steps") or []]},
        }
        for f in self.features:
            f.snapshot(self, view)
        return view

    def request(self, msg, role=None):
        """A request from the info panel or a menu, checked and turned into the command a user would type. role is
        the pane it came from: the Hub has already refused kinds that role may not send."""
        t = msg.get("type") if isinstance(msg, dict) else None
        if t == "coding" and isinstance(msg.get("on"), bool):
            self.command(f"/coding {'on' if msg['on'] else 'off'}")
        elif t == "skill" and isinstance(msg.get("name"), str) and isinstance(msg.get("on"), bool) \
                and msg["name"].strip() and "\n" not in msg["name"]:
            self.command(f"/skill {msg['name']} {'on' if msg['on'] else 'off'}")
        elif t == "skills" and (not self.busy or self.can_look()) and self.exited is None:
            self.send({"type": "skills"})
        elif t == "share" and msg.get("what") in ("mark", "all", "last") and self.shell:
            self.actions.append(("share", msg["what"]))
        elif t == "command" and type(msg.get("n")) is int and self.shell:
            self.actions.append(("share_cmd", msg["n"]))
        elif t == "mark" and isinstance(msg.get("on"), bool) and self.shell:
            self.actions.append(("mark_line",) if msg["on"] else ("unmark",))
        elif t == "tabs" and msg.get("hide") and self.shell:
            self.actions.append(("panel",))
        elif t == "tab" and msg.get("column") == "conv" and type(msg.get("n")) is int and self.shell:
            self.actions.append(("view", msg["n"]))
        elif (t == "tab" and msg.get("column") == "conv" and isinstance(msg.get("name"), str)
              and (msg["name"] == "" or NAME.fullmatch(msg["name"])) and self.shell):
            self.actions.append(("view", msg["name"]))
        elif t == "tab" and type(msg.get("n")) is int and self.shell:
            self.actions.append(("tab", msg["n"]))
        elif t == "tab" and isinstance(msg.get("name"), str) and NAME.fullmatch(msg["name"]) and self.shell:
            self.actions.append(("tab", msg["name"]))
        elif t == "audit_fetch" and role == "audit":
            scope = msg.get("scope", self.audit_scope)
            if scope not in ("session", "all"):
                scope = self.audit_scope
            self.audit_scope = scope
            before = msg.get("before")
            if before is not None and (not isinstance(before, str) or len(before) > 64):
                before = None
            if "audit_log" in (self.hello or {}).get("features", []):
                req = {"type": "audit", "scope": scope}
                if before:
                    req["before"] = before
                self.outbox.append(req)
        else:
            for f in self.features:
                if t in f.requests and (role is None or role in f.requests[t]):
                    f.request(self, role, msg)

    def attach(self, label, text):
        """Shell context the user reviewed: it goes with their next message, so they can ask about it."""
        self.next_attachments.append({"type": "attach", "label": label, "text": text})
        self.note(f"attached {label}; it goes with your next message", D)

    def command_authorized(self, card):
        ev = card.ev
        key = ev.get("plan_id"), ev.get("plan_step")
        return key in self.plan_cmds and self.plan_cmds[key] == ev.get("command")

    def decide_plan(self, approve=None, edits=None, auto=False, context=None):
        """Approve the plan showing: every step, or those in approve, with commands changed as in edits
        ({number: command}). Planned commands then ask once each, or with auto run as they come."""
        card = self.pending.pop(0)
        steps = {st.get("n"): st for st in card.ev.get("steps") or []}
        keep = set(steps) if approve is None else set(approve)
        edits = edits or {}
        self.plan_cmds = {(card.id, n): edits.get(n, st.get("command")) for n, st in steps.items()
                          if n in keep and st.get("kind") == "command"}
        self.plan_auto, self.plan_context = auto, context
        card.state = "accepted"
        card.detail = ("all steps" if approve is None else f"steps {', '.join(map(str, sorted(keep)))}") + \
            (f"; you changed step {', '.join(map(str, sorted(edits)))}" if edits else "") + \
            ("; commands run on their own" if auto else "")
        card.changed()
        msg = answer(card, "decision", decision="accept")
        if approve is not None:
            msg["approve"] = sorted(keep)
        if edits:
            msg["edits"] = {str(n): c for n, c in edits.items()}
        self.send(msg)

    def decide(self, accept, not_secret=False, edited_text=None, scope=None):
        """not_secret: you allowed a secret-looking read and said it holds none, so hoplon won't ask about it again
        until the file changes. An accept of a card whose drawing left something out, which you haven't viewed in
        full, is refused (False): approving what you couldn't see isn't a review."""
        if not self.pending:
            return False
        if accept and self.pending[0].cut and not self.pending[0].seen:
            return False
        card = self.pending.pop(0)
        if card.ev.get("kind") == "external":            # hoplon takes a result for these, not a decision
            if accept and any(f.external(self, card, True) for f in self.features):
                return True
            card.state = "declined" if not accept else "error"
            card.detail = "" if not accept else "nothing in hoplon-tui carries out this tool"
            card.changed()
            self.send(answer(card, "result", status="declined" if not accept else "error", output=card.detail))
            return True
        if accept and (card.ev.get("kind") == "sandbox" or
                       card.ev.get("kind") == "finish" and (card.ev.get("test") or card.ev.get("check"))):
            card.start(self.can_stop())            # hoplon runs it as soon as it has the answer
        else:
            card.state = "accepted" if accept else "declined"
        card.changed()
        extra = {}
        if accept and not_secret and card.ev.get("secret"):
            extra["not_secret"] = True
        if accept and isinstance(edited_text, str) and card.ev.get("kind") == "memory":
            extra["edited_text"] = edited_text
        if accept and card.ev.get("kind") == "allow":
            extra["scope"] = scope or "file"
        self.send(answer(card, "decision", decision="accept" if accept else "decline", **extra))
        return True


def answer(card, kind, **fields):
    """A decision or result for hoplon, echoing the digest of the proposal the card shows (hoplon refuses an answer
    whose digest is missing or different)."""
    msg = {"type": kind, "id": card.id, **fields}
    if card.ev.get("digest"):
        msg["digest"] = card.ev["digest"]
    return msg


def edit_key(ed, k):
    """The editing keys both input boxes share. True if k was one of them."""
    keys = {"\x7f": ed.backspace, "\b": ed.backspace, curses.KEY_BACKSPACE: ed.backspace, curses.KEY_DC: ed.delete,
            curses.KEY_LEFT: ed.left, "\x02": ed.left, curses.KEY_RIGHT: ed.right, "\x06": ed.right,
            curses.KEY_HOME: ed.home, "\x01": ed.home, curses.KEY_END: ed.end, "\x05": ed.end,
            curses.KEY_UP: ed.up, curses.KEY_DOWN: ed.down, "\x15": ed.kill_back, "\x0b": ed.kill_forward,
            "\x17": ed.kill_word}
    if k in keys:
        keys[k]()
    elif isinstance(k, str) and (k >= " " or k == "\n"):
        ed.insert(k)
    else:
        return False
    return True


def command_list(features):
    """The core's commands, then each feature's, with their help."""
    out = dict(COMMANDS)
    for f in features:
        out.update(f.commands)
    return out


def configured_features():
    """The features that are on, as the config file and HOPLON_TUI_DISABLE say, and a warning if the file was no good."""
    disabled, warning = disabled_names()
    return load_features(disabled, CORE), warning


def feature_requests(features):
    """{role: kinds} of the requests the features take, for the Hub: what is not here, it refuses."""
    out = {}
    for f in features:
        for kind, roles in f.requests.items():
            for role in roles:
                out.setdefault(role, set()).add(kind)
    return out


def complete(text, commands=None):
    """Tab on a partial /command: the completion, or text unchanged when there is none or several. commands are
    those there are (the core's, and those of the features that are on) unless given."""
    if not text.startswith("/") or " " in text:
        return text
    if commands is None:
        commands = command_list(configured_features()[0])
    hits = [c for c in commands if c.startswith(text)]
    if len(hits) == 1:
        return hits[0] + " "
    return os.path.commonprefix(hits) if hits else text


# --------------------------------------------------------------------------
# The input box: a small multi-line editor with history

class Editor:
    def __init__(self):
        self.text, self.pos = "", 0
        self.history, self.hist_i, self.draft = [], None, ""
        self.w = None             # the width it was last drawn at, for ↑↓ by row; None before the first draw

    def insert(self, s):
        self.text = self.text[:self.pos] + s + self.text[self.pos:]
        self.pos += len(s)

    def backspace(self):
        if self.pos:
            self.text = self.text[:self.pos - 1] + self.text[self.pos:]
            self.pos -= 1

    def delete(self):
        self.text = self.text[:self.pos] + self.text[self.pos + 1:]

    def line_bounds(self):
        start = self.text.rfind("\n", 0, self.pos) + 1
        end = self.text.find("\n", self.pos)
        return start, len(self.text) if end < 0 else end

    def home(self):
        self.pos = self.line_bounds()[0]

    def end(self):
        self.pos = self.line_bounds()[1]

    def left(self):
        self.pos = max(self.pos - 1, 0)

    def right(self):
        self.pos = min(self.pos + 1, len(self.text))

    def kill_back(self):          # Ctrl-U: to the start of the line
        start = self.line_bounds()[0]
        self.text, self.pos = self.text[:start] + self.text[self.pos:], start

    def kill_forward(self):       # Ctrl-K: to the end of the line
        end = self.line_bounds()[1]
        self.text = self.text[:self.pos] + self.text[end:]

    def kill_word(self):          # Ctrl-W: the word before the cursor
        m = re.search(r"\S*\s*$", self.text[:self.pos])
        start = m.start() if m else self.pos
        self.text, self.pos = self.text[:start] + self.text[self.pos:], start

    def up(self):
        """Up a row as drawn (a wrapped line has several), or to the previous message when already on the first."""
        nav, k = self.nav()
        if k:
            self.pos = self.at_col(nav[k - 1], self.col(nav[k]))
        elif self.history and self.hist_i != 0:
            if self.hist_i is None:
                self.draft, self.hist_i = self.text, len(self.history)
            self.hist_i -= 1
            self.text = self.history[self.hist_i]
            self.pos = len(self.text)

    def down(self):
        nav, k = self.nav()
        if k < len(nav) - 1:
            self.pos = self.at_col(nav[k + 1], self.col(nav[k]))
        elif self.hist_i is not None:
            self.hist_i += 1
            if self.hist_i >= len(self.history):
                self.text, self.hist_i = self.draft, None
            else:
                self.text = self.history[self.hist_i]
            self.pos = len(self.text)

    def nav(self):
        """The rows the cursor can be on (a row that is only the tail of a long escape has no place in the text),
        and which of them has it. Before the first draw the width is unknown, and then a line is one row."""
        rows = [r for r in self.layout(self.w or 1 << 30) if r[0] < r[1] or r[2]]
        return rows, self.cursor_row(rows)

    def cursor_row(self, rows):
        """Which of rows has the cursor."""
        for i, (s, e, last, _, _) in enumerate(rows):
            if s <= self.pos < e or (self.pos == e and last):
                return i
        return len(rows) - 1

    def col(self, row):
        """The cursor's column within a row, in cells."""
        return row[4] + width(clean(self.text[row[0]:self.pos]))

    def at_col(self, row, col):
        """The position in row whose column is the one nearest col without passing it."""
        s, e, last, _, lead = row
        pos, n = s, lead
        for i in range(s, e - (0 if last else 1)):
            n += cells_of(self.text[i])
            if n > col:
                break
            pos = i + 1
        return pos

    def layout(self, w):
        """How the text is drawn in w cells: for each row (start, end, last row of its line, shown text, lead),
        where start..end index the text, the cursor may be at end only on the last row of a line, and lead is the
        cells at the row's start that are the rest of an escape begun on the row above. view() and the arrow keys
        both use this, so they cannot disagree about where a row breaks. Linear in the text: clean() works one
        character at a time, so the shown offset of each character is a running sum."""
        out, offset, cw = [], 0, max(w - 3, 1)
        for line in self.text.split("\n"):
            shown = clean(line)
            cum = [0]                              # cum[i]: where character i starts in what is shown
            for ch in line:
                cum.append(cum[-1] + len(clean(ch)))
            a = i = 0
            while True:
                b, n = a, 0                        # as cut() does, but without copying the rest each time
                while b < len(shown) and (b == a or n + cells(shown[b]) <= cw):
                    n += cells(shown[b])
                    b += 1
                part, last = shown[a:b], b >= len(shown)
                while cum[i] < a:                  # the first character starting at or after a
                    i += 1
                s = i
                while cum[i] < b:                  # and at or after b
                    i += 1
                out.append((offset + s, offset + (len(line) if last else i), last, part, cum[s] - a))
                if last:
                    break
                a = b
            offset += len(line) + 1
        return out

    def take(self):
        text = self.text
        if text.strip() and (not self.history or self.history[-1] != text):
            self.history.append(text)
        self.text, self.pos, self.hist_i, self.draft = "", 0, None, ""
        return text

    def view(self, w):
        """Wrapped input lines and the cursor's (row, column), with the › prompt. Remembers w for the arrow keys."""
        self.w = w
        rows = self.layout(w)
        nav = [r for r in rows if r[0] < r[1] or r[2]]
        cur = nav[self.cursor_row(nav)]
        shown = [("› " if k == 0 else "  ") + r[3] for k, r in enumerate(rows)]
        return shown, (next(k for k, r in enumerate(rows) if r is cur), 2 + self.col(cur))


# --------------------------------------------------------------------------
# Your editor, for reviewing a command or output before it goes anywhere

EDITOR_HEADER = """# {title}
# Lines starting with '#' are removed. What is left is {what}.
# Save an empty file to {cancel}.
"""
# For text that may hold '#' lines of its own (output, a file): only the comment lines on top are ours.
EDITOR_HEADER_TOP = EDITOR_HEADER.replace("# Lines starting with '#' are removed.", "# The '#' lines up here are removed.")


def pager_argv(path):
    """How to show a text file hoplon-tui wrote: its own pager (tui/pager.py: Esc or q closes it), or the program in
    HOPLON_TUI_PAGER (for example less) if you set one."""
    mine = os.environ.get("HOPLON_TUI_PAGER", "").strip()
    if mine:
        return shlex.split(mine) + [path]
    return [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "pager.py"), path]


def editor_argv(path):
    """The user's editor, with swap, backup and history files off for vim, as hoplon does: the text may hold secrets."""
    argv = shlex.split(os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi")
    base = os.path.basename(argv[0])
    if base in ("vim", "nvim", "gvim"):
        argv += ["-n", "-i", "NONE", "--cmd", "set nobackup nowritebackup noundofile"]
    elif base == "vi":
        argv += ["-n"]
    return argv + [path]


def strip_comments(text, top_only=False):
    """Text without its '#' lines: all of them, or with top_only just the ones it starts with (the header)."""
    lines = text.split("\n")
    if top_only:
        while lines and lines[0].startswith("#"):
            lines.pop(0)
        return "\n".join(lines).strip("\n")
    return "\n".join(ln for ln in lines if not ln.startswith("#")).strip("\n")


def remote_where(host):
    host = re.sub(r"[^A-Za-z0-9._@:-]", "", str(host or "")) or "?"
    return f"ON ANOTHER HOST, {host}, over ssh, OUTSIDE any sandbox"


def review_buffer(command, rc, where, output, note=""):
    """What /run and /share open for review: the same layout as hoplon's own :run. note: how it was stopped."""
    return ("# EVERYTHING below is sent to the model as saved, the command included.\n"
            "# Remove anything you don't want it to see, such as a secret in the command.\n"
            f"I ran this command {where} (exit {rc}{'; ' + note if note else ''}):\n```\n{editor_text(command)}\n```\n"
            f"Output:\n```\n{editor_text(output)}\n```\n")


class Core:
    """The helpers of this module, for the features (tui/features): they can't import it, as it may be the program
    itself. Names are looked up when used, so they see the module as it is."""

    def __getattr__(self, name):
        try:
            return globals()[name]
        except KeyError:
            raise AttributeError(name) from None


CORE = Core()


# --------------------------------------------------------------------------
# The shell pane, through tmux

class Busy(Exception):
    pass


def tmux_text(text):
    """Plain text placed inside a tmux format (menu title, pane title): single-line, cleaned, and '#' doubled
    so tmux never expands #(...), #{...} or #[...]."""
    return clean(str(text)).replace("\n", " ").replace("#", "##")


def menu_text_ok(name, key):
    """A menu item's name and key come from fixed text in a feature, but they are tmux formats too: no '#', which
    starts one, and nothing unprintable."""
    return (isinstance(name, str) and isinstance(key, str) and "#" not in name and name.isprintable()
            and len(name) <= 80 and len(key) <= 1 and key.isprintable())


def menu_item(*args):
    """The tmux command for a menu item: it runs request.py, which sends the choice over the socket. A menu
    command is a tmux format, so it is quoted for tmux, and carries only fixed words and checked ids."""
    cmd = shlex.join([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "request.py"), *args])
    return 'run-shell -b "' + cmd.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("#", "##") + '"'


def tmux_menu_mouse(version_text):
    """Whether this tmux supports `display-menu -M` (mouse clicks in menus opened outside a mouse binding: 3.5+)."""
    m = re.search(r"(\d+)\.(\d+)", str(version_text or ""))
    return bool(m and (int(m.group(1)), int(m.group(2))) >= (3, 5))


class Shell:
    """The shell pane hoplon-tui opened beside the conversation. What each command printed comes from the
    recorder (tui/recorder.py); this reads the screen and its history only for shell context, by logical line:
    a line wrapped onto several rows counts once, so resizing the pane doesn't move a mark."""

    def __init__(self, pane):
        self.pane = pane
        self.primary_prompt = None
        self.remote_prompt = None      # (host, directory) while a hoplon-ssh shell is at its prompt, from the recorder
        self._menu_mouse = None
        self.active_conv_pane = None   # the conversation-column pane on screen (updated by conv_dock)

    def menu_mouse(self):
        if self._menu_mouse is None:
            try:
                self._menu_mouse = tmux_menu_mouse(self.tmux("display", "-p", "#{version}"))
            except (OSError, subprocess.SubprocessError, ValueError, TypeError):
                self._menu_mouse = False
        return self._menu_mouse

    @classmethod
    def from_env(cls):
        pane = os.environ.get("HOPLON_TUI_SHELL")
        return cls(pane) if pane and os.environ.get("TMUX") else None

    def tmux(self, *args, data=None, check=False):
        """Run a tmux command. Any user on this host can list its arguments, so text from the conversation, the shell
        or a file goes in as data (its stdin), never as an argument."""
        r = subprocess.run(["tmux", *args], input=data, capture_output=True, encoding="utf-8",
                           errors="surrogateescape", timeout=5, check=check)
        return r.stdout

    def send_text(self, pane, text):
        """Send text to a pane as if typed (a newline is Enter), through a buffer that is gone afterwards. Without
        paste-buffer's -p, so the program there gets no bracketed-paste codes around it."""
        try:
            self.tmux("load-buffer", "-b", "hoplon-type", "-", ";",
                      "paste-buffer", "-d", "-b", "hoplon-type", "-t", pane, data=text, check=True)
        except BaseException:
            try:
                self.tmux("delete-buffer", "-b", "hoplon-type")
            except (OSError, subprocess.SubprocessError):
                pass
            raise

    def opt(self, name):
        return self.tmux("show", "-gv", name).strip()

    def context(self):
        """The live pane process and working directory used for dispatch."""
        raw = self.tmux("display", "-p", "-t", self.pane,
                        "#{pane_pid} #{pane_current_command} #{pane_in_mode} #{bracket_paste_flag} #{pane_current_path}",
                        check=True)
        fields = raw.removesuffix("\n").split(" ", 4)
        if len(fields) != 5 or not fields[0].isdigit():
            raise Busy("the shell pane's execution context is unavailable")
        pid, command, mode, paste, cwd = fields
        if not cwd:
            raise Busy("the shell pane's working directory is unavailable")
        return (pid, cwd), (command, mode, paste)

    def execution_where(self, pid=None):
        """Describe the shell pane itself, independently of the hoplon child."""
        if pid is None:
            try:
                (pid, _), _ = self.context()
            except (Busy, OSError, subprocess.SubprocessError):
                return "with unverified isolation"
        root = f"/proc/{pid}/root"
        if os.path.exists(f"{root}/run/.containerenv"):
            return "inside the podman sandbox"
        if os.path.exists(f"{root}/.dockerenv"):
            return "inside the docker sandbox"
        return "OUTSIDE any sandbox, directly on this host"

    def ready(self):
        context, (command, mode, paste) = self.context()
        if mode == "1":
            raise Busy("it is in copy mode; press q there")
        remote = self.remote_prompt() if self.remote_prompt else None
        if remote:
            # A hoplon-ssh session's shell, at its prompt: its markers carry the key only it was given (recorder.py),
            # so that is the proof, whatever runs ssh here (ssh itself, or a wrapper).
            if paste == "0":
                raise Busy("the shell on the other host has bracketed input turned off")
            return context[0], f"{remote[0]}:{remote[1]}"
        if command == "ssh":
            raise Busy("ssh is running, and hoplon-tui can't follow it; to send commands to another host, connect "
                       "with hoplon-ssh [ssh options] HOST instead")
        if command != "bash":
            raise Busy(f"{command or 'something'} is running")
        # tmux before 3.4 can't report bracketed paste (an empty format). Our shellrc turns it on, and the recorder's
        # prompt marker proves that shellrc is what is at the prompt; a 0 from a newer tmux means it was turned off.
        if paste == "0" or self.primary_prompt is None or not self.primary_prompt():
            raise Busy("Bash is not at its primary prompt with bracketed input enabled")
        return context

    def type(self, command, enter=True, expected=None):
        """Type only into a Bash pane accepting bracketed input."""
        if unsafe_chars(command):
            raise Busy("the command contains control or invisible characters (shown as escapes); "
                       "copy it and check it yourself")
        context = self.ready()
        if expected is not None and context != expected:
            raise Busy("the shell or working directory changed since review")
        self.tmux("load-buffer", "-b", "hoplon-run", "-", data=command, check=True)
        if self.ready() != context:
            raise Busy("the shell changed before paste")
        self.tmux("send-keys", "-t", self.pane, "C-e", "C-u", check=True)
        self.tmux("paste-buffer", "-p", "-d", "-b", "hoplon-run", "-t", self.pane, check=True)
        if enter:
            if self.ready() != context:
                raise Busy("the shell changed before Enter")
            self.tmux("send-keys", "-t", self.pane, "Enter", check=True)

    def mark(self, text):
        """The line the shell pane prints before the next command's output (shellrc's __hoplon_mark), or None to
        take it back. Only letters, digits, spaces and . / _ , - get there; shellrc checks that again."""
        if text is None:
            self.tmux("set", "-pu", "-t", self.pane, "@hoplon_mark")
        else:
            self.tmux("set", "-p", "-t", self.pane, "@hoplon_mark", re.sub(r"[^A-Za-z0-9 ./_,-]", "", text)[:80],
                      check=True)

    def lines(self, upto=None):
        """The pane's history and screen as logical lines, to the cursor's line, or to row upto counted from the
        oldest line of history."""
        if upto is None:
            end = self.tmux("display", "-p", "-t", self.pane, "#{cursor_y}").strip() or "0"
        else:
            hs = int(self.tmux("display", "-p", "-t", self.pane, "#{history_size}").strip() or 0)
            end = str(upto - hs)
        out = self.tmux("capture-pane", "-p", "-J", "-t", self.pane, "-S", "-", "-E", end)
        return [ln.rstrip() for ln in out.removesuffix("\n").split("\n")]

    def show(self, focus=False):
        """Bring the shell pane into view above the conversation (it runs hidden), and go there if asked."""
        toggle = os.environ.get("HOPLON_TUI_TOGGLE")
        if toggle:
            subprocess.run([toggle, "show"] + (["--focus"] if focus else []), capture_output=True, timeout=5)
        elif focus:
            self.tmux("select-pane", "-t", self.pane)

    def focus(self):
        self.show(focus=True)

    def copy(self, text):
        """To tmux's buffer and, through the terminal (OSC 52), the system clipboard where the terminal allows it."""
        self.tmux("load-buffer", "-w", "-b", "hoplon-copy", "-", data=text)

    def popup_menu(self, *args):
        """tmux's display-menu in this pane, without waiting for it to close. Titles, names and commands are tmux
        formats: callers pass only fixed words and checked numbers and ids. On tmux 3.5+, -M lets the menu take
        mouse clicks even when opened from a process rather than a mouse binding."""
        self.menus = [p for p in getattr(self, "menus", []) if p.poll() is None]
        flags = ["-M"] if self.menu_mouse() else []
        target = self.active_conv_pane or os.environ.get("TMUX_PANE", "")
        self.menus.append(subprocess.Popen(["tmux", "display-menu", *flags, "-t", target,
                                            *args],
                                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL))

    @staticmethod
    def _menu_xy(at="M", pos=None):
        """tmux display-menu -x/-y arguments: a pane-relative (x, y) click when known, else 'C' or 'M'."""
        if (isinstance(pos, tuple) and len(pos) == 2
                and type(pos[0]) is int and type(pos[1]) is int and pos[0] >= 0 and pos[1] >= 0):
            return ("-x", f"#{{e|+:#{{popup_pane_left}},{pos[0]}}}",
                    "-y", f"#{{e|+:#{{popup_pane_top}},{pos[1]}}}")
        return ("-x", at, "-y", at)

    def menu(self, pid, where, at="M", extra=(), pos=None):
        """tmux's own menu at the mouse, for a command card. Menu titles, names and commands are tmux formats, so
        none of them carries text from the model: only the proposal id, checked here, and fixed words. extra is
        what features add: (name, key, action_word) each."""
        if not re.fullmatch(r"p[0-9]{1,9}", pid):
            return

        def pick(what):
            return menu_item("menu", what, pid)
        items = []
        for name, key, what in extra:
            if menu_text_ok(name, key) and re.fullmatch(r"[a-z]{1,12}", what):
                items += [name, key, pick(what)]
        self.popup_menu(*self._menu_xy(at, pos), "-T", f" {pid}: runs {tmux_text(where)} ",
                        "Run it in the shell pane", "r", pick("run"),
                        "Edit it, then run", "e", pick("edit"),
                        "Put it at the shell prompt (you press Enter)", "p", pick("prompt"),
                        "Copy it", "c", pick("copy"),
                        *items,
                        "", "Cancel", "q", "")

    def turn_menu(self, turn, extra, pos=None):
        """Right-click in the conversation: tmux's menu for what the features offer on a turn (extra: a list of
        (name, key, request_args...) from each of them). Only fixed words and numbers."""
        groups = []
        for group in extra:
            items = []
            for name, key, *args in group:
                if menu_text_ok(name, key) and args and all(re.fullmatch(r"[a-z]{1,12}|[0-9]{1,9}|p[0-9]{1,9}", a)
                                                            for a in args):
                    items += [name, key, menu_item(*args)]
            if items:
                groups.append(items)
        items = [x for i, g in enumerate(groups) for x in (g if i == 0 else ["", *g])]
        self.popup_menu(*self._menu_xy("M", pos), "-T", f" turn {turn} " if turn else " raw view ",
                        *items, *([""] if items else []), "Cancel", "q", "")

    def title(self, text):
        self.tmux("set", "-p", "-t", os.environ.get("TMUX_PANE", ""), "@hoplon_title", tmux_text(text))


# --------------------------------------------------------------------------
# hoplon as a child process

class Child:
    def __init__(self, args):
        """hoplon --json ARGS, a child process here."""
        cmd = ([HOPLON] if os.environ.get("HOPLON_BIN") else [sys.executable, HOPLON]) + ["--json"]
        self.p = subprocess.Popen(cmd + args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", bufsize=1)
        self.events = queue.Queue()
        self.err = []
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()

    def _read(self):
        for line in self.p.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                ev = {"type": "error", "message": f"not JSON from hoplon: {line.strip()[:200]}"}
            self.events.put(ev)
        self.events.put({"type": "_exit", "code": self.p.wait(), "err": "\n".join(self.err)})

    def _read_err(self):
        for line in self.p.stderr:
            self.err.append(line.rstrip("\n"))

    def send(self, msg):
        try:
            self.p.stdin.write(json.dumps(msg) + "\n")
            self.p.stdin.flush()
        except (BrokenPipeError, ValueError):
            pass

    def interrupt(self):
        """Ctrl-C for hoplon: a SIGINT, which stops a sandboxed run (hoplon ignores it otherwise)."""
        if self.p.poll() is not None:
            return False
        try:
            os.kill(self.p.pid, signal.SIGINT)
        except OSError:
            return False
        return True

    def close(self):
        try:
            self.p.stdin.close()
            self.p.wait(5)
        except (OSError, subprocess.TimeoutExpired):
            try:            # still busy: SIGTERM lets hoplon end a work session, committing it, before it exits
                self.p.terminate()
                self.p.wait(30)
            except (OSError, subprocess.TimeoutExpired):
                self.p.kill()


# --------------------------------------------------------------------------
# The screen

SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


class App:
    def __init__(self, scr, child, shell=None, chosen=()):
        self.scr, self.child, self.shell = scr, child, shell
        self.chosen = set(chosen)  # panes the command line showed or hid (--files, --no-panel): the profile's layout
                                   # leaves those as they are
        on, warning = configured_features()
        self.m, self.ed = Model(on), Editor()
        if warning:
            self.m.note(warning, W)
        self.m.shell = shell is not None
        self.m.shell_where = shell.execution_where() if shell else None
        self.plan_review = None
        self.running = None        # a /run command in the shell pane: card, command, commands done before it
        self.rows = []             # the block drawn on each screen row of the conversation
        self.state_dir = os.environ.get("HOPLON_TUI_STATE") if shell else None
        self.panel = os.environ.get("HOPLON_TUI_PANEL") if shell else None
        self.files = os.environ.get("HOPLON_TUI_FILES") if shell else None
        self.prompt = os.environ.get("HOPLON_TUI_PROMPT") if shell else None   # input happens in that pane
        me = os.environ.get("TMUX_PANE", "")
        anchor = self.prompt or me
        self.dock = Dock(shell.tmux, anchor, group="panel") if shell else None   # the right column's tabs
        if self.dock:
            self.dock.changed = self.tab_menu
        if self.dock and self.panel:
            self.dock.add("info", self.panel, self.PANEL_WIDTH, select=False)
        self.conv_dock = (Dock(shell.tmux, anchor, group="conv", on_select=self._on_conv_tab)
                          if shell and me else None)   # the conversation column's tabs
        if self.conv_dock:
            self.conv_dock.changed = self.tab_menu
            self.conv_dock.add("chat", me, None, select=False)
        # the other panes connect here; a feature that is off has no requests, so the Hub refuses them
        self.hub = Hub(self.state_dir, feature_requests(on)) if self.state_dir else None
        if self.hub:
            self.hub.tool_sets = any(f.name == "tools" for f in on)
            self.hub.panels = any(f.name == "panels" for f in on)
        fifo = fifo_path(self.state_dir) if self.state_dir else None
        self.rec = Recorder(fifo if fifo and os.path.exists(fifo) else None)   # each shell command and its output
        if shell:
            shell.primary_prompt = self.rec.at_primary_prompt
            shell.remote_prompt = self.rec.remote_prompt
        self.ctx_line = None       # where shell context starts, in logical lines (see Shell.lines)
        self.sent = {}             # the last view sent to each role
        self.ask_obj, self.ask_serial = None, 0
        self.mouse = 0
        for name in ("BUTTON1_RELEASED", "BUTTON1_CLICKED", "BUTTON3_RELEASED", "BUTTON3_CLICKED", "BUTTON4_PRESSED",
                     "BUTTON5_PRESSED"):
            self.mouse |= getattr(curses, name, 0)
        curses.mousemask(self.mouse)
        curses.mouseinterval(0)
        self.scroll = 0            # lines up from the bottom; 0 follows new output
        self.rule_row = None       # where the "more lines below" rule is drawn while scrolled up
        self.cache = {}
        self.last_total = 0
        self.ctrl_c = 0.0
        self.status = None         # the sandbox part of tmux's status line, as last set
        self.container_at = 0.0    # when the shell pane's foreground was last looked at for a container
        self.header = None         # the header's information (tmux_header), as last set
        self.facts = None          # what --list shows that changes (session_facts), as last set on the server
        self.shell_title = None    # the shell pane's title, as last set
        self.paste = None          # text of a bracketed paste in progress
        curses.curs_set(1)
        self.roles = palette.roles(curses)
        self.roles["bold"] = curses.A_BOLD
        self.roles["code"] = self.roles[A]
        curses.raw()               # Ctrl-C, Ctrl-S and friends arrive as keys instead of signals
        scr.keypad(True)
        scr.timeout(50)

    # -- drawing

    def transcript(self, w):
        """Every line of the conversation, and the block each line belongs to."""
        out, owners, tags = [], [], []
        for b in self.m.blocks:
            key = (id(b), b.version, w)
            if key not in self.cache:
                if hasattr(b, "lines_tagged"):
                    blines, btags = b.lines_tagged(w)
                else:
                    blines = b.lines(w)
                    btags = [None] * len(blines)
                self.cache[key] = (blines, btags)
            blines, btags = self.cache[key]
            out += blines
            owners += [b] * len(blines)
            tags += btags
        if len(self.cache) > 4 * len(self.m.blocks) + 64:
            self.cache = {}
        self._last_tags = tags
        return out, owners

    def put(self, y, x, segs, w):
        for text, role in segs:
            if x >= w:
                return
            try:
                self.scr.addstr(y, x, fit(text, w - x) if width(text) > w - x else text, self.roles.get(role, 0))
            except curses.error:
                pass
            x += width(text)

    def bottom(self, w):
        """The input box or the approval prompt, then the hint line: (lines, cursor or None, hints)."""
        ask = self.m.ask
        if ask and not self.m.pending:
            if ask["kind"] == "run":
                c = ask["card"]
                where = self.where()
                here = ask.get("context") or ask.get("peek")
                cwd = clean(here[1]) if here else "the shell pane's (it is busy)"
                verb = "Paste" if ask.get("paste_only") else "Run"
                lines = [[(f"{verb} {c.id}{' (edited)' if ask['edited'] else ''} in the shell pane? ", A),
                          (f"It runs {where}, in your shell, as you.", R if "OUTSIDE" in where else "")],
                         [(f"in {cwd}", Q)]]
                shown = command_text(ask["command"]).split("\n")
                lines += [[("    $ " if i == 0 else "      ", Q), (fit(ln, w - 6), "")]
                          for i, ln in enumerate(shown[:CMD_LINES])]
                if found := non_ascii_chars(ask.get("command", "")):
                    lines.append([(f"  non-ASCII characters: {', '.join(found)}", W)])
                if ask.get("context") or self.fits(ask["command"]):
                    lines.append([("  y", A), (f" {verb.lower()}   ", ""), ("v", A), (" view in full   ", ""),
                                  ("e", A), (" edit   ", ""), ("n", A), (" cancel", "")])
                    return lines, None, f"y {verb.lower()} · v view in full · e edit · n or Esc cancel"
                lines.append([("  It doesn't all fit here: ", W), ("y", A), (" or ", ""), ("v", A),
                              (" view it in full first   ", ""), ("e", A), (" edit   ", ""), ("n", A), (" cancel", "")])
                return lines, None, "y or v view the whole command first · e edit · n or Esc cancel"
            if ask["kind"] == "work_merge":
                verb = ask.get("verb", "merge it")
                return ([[(ask["question"], W)], [("  m", A), (f" {verb}   ", ""), ("d", A),
                                                   (" look at the diff first   ", ""), ("k", A),
                                                   (" keep the branch", "")]], None,
                        f"m {verb} · d diff · k or Esc keep it")
            if ask["kind"] == "work_setup":
                other = ("g", " git here instead   ") if ask.get("mode") == "scratch" else \
                    ("t", " temporary tree instead   ")
                if ask.get("bare"):         # nothing is writable: starting needs a choice
                    return ([[(ask["question"], W)], [("  w", A), (" make the whole folder writable   ", ""),
                                                       ("e", A), (" edit the list   ", ""), ("r", A),
                                                       (" go ahead read-only   ", ""), (other[0], A), (other[1], ""),
                                                       ("c", A), (" cancel", "")]], None,
                            f"w whole folder writable · e edit the list · r read-only · {other[0]} "
                            f"{other[1].strip()} · c or Esc cancel")
                return ([[(ask["question"], W)], [("  s", A), (" start   ", ""), (other[0], A), (other[1], ""),
                                                   ("e", A), (" edit the list   ", ""), ("c", A), (" cancel", "")]],
                        None, f"s start · {other[0]} {other[1].strip()} · e edit the list · c or Esc cancel")
            if ask["kind"] == "profile_quit":
                return ([[(ask["question"], W)], [("  s", A), (" save them, then quit   ", ""), ("d", A),
                                                   (" discard them and quit   ", ""), ("c", A), (" stay", "")]], None,
                        "s save, then quit · d discard and quit · c or Esc stay")
            if ask["kind"] in ("fixtures_use", "fixtures_clear", "leftovers_clean", "not_secret", "memory_forget",
                               "permission", "permission_remove", "permission_first"):
                yes = {"fixtures_use": "use them", "fixtures_clear": "delete it", "permission": "make it so",
                       "permission_remove": "forget it", "permission_first": "keep the defaults",
                       "not_secret": "they hold none" if len(ask.get("marks") or ()) > 1 else "it holds none",
                       "memory_forget": "forget it"}.get(ask["kind"], "remove them")
                return ([[(ask["question"], A)], [("  y", A), (f" {yes}   ", ""), ("n", A), (" no", "")]], None,
                        f"y {yes} · n or Esc no")
            if ask["kind"] == "memory_defer":
                return ([[(ask["question"], W)], [("  y", A), (" save & bless   ", ""), ("e", A), (" edit first   ", ""),
                                                   ("n", A), (" decline", "")]], None,
                        "y save & bless · e edit · n or Esc decline")
            lines = [[(ask["question"], A)],
                     [("  y", A), (" review it in your editor, then send   ", ""), ("s", A), (" send it as it is   ", ""),
                      ("n", A), (" keep it to yourself", "")]]
            return lines, None, "y review, then send · s send as it is · n or Esc don't share"
        if self.m.pending and self.m.pending[0].ev.get("kind") == "plan":
            c = self.m.pending[0]
            n = len(c.ev.get("steps") or [])
            cmds = sum(1 for st in c.ev.get("steps") or [] if st.get("kind") == "command")
            lines = [[(f"Approve plan {c.id} ({n} steps, {cmds} command{'s' if cmds != 1 else ''})? ", W),
                      ("Planned reads won't ask again; edits still will.", Q)],
                     [("  y", A), (" approve: each planned command asks once   ", ""),
                      ("a", A), (" review plan for automatic commands", "")],
                     [("  e", A), (" choose steps or change commands first   ", ""), ("n", A), (" no   ", ""),
                      ("v", A), (" view it all", "")]]
            if self.plan_review and self.plan_review[0] == c.id:
                lines[1][-1] = (" again to approve automatic runs", "")
                lines.append([("  Each one's output then goes to the model on its own.", Q)])
            if c.cut and not c.seen:
                lines[1][0:2] = [("  It doesn't all fit: ", W), ("y", A), (" views it in full first   ", "")]
            if cmds and "OUTSIDE" in self.where():
                lines.append([(f"  Commands run {self.where()}, in your shell, as you.", R)])
            if found := card_non_ascii(c.ev):
                lines.append([(f"  non-ASCII characters: {', '.join(found)}", W)])
            return lines, None, "y approve · a review automatic runs · e edit · n or Esc no · v view"
        if self.m.pending:
            c = self.m.pending[0]
            more = f"  ({len(self.m.pending)} waiting)" if len(self.m.pending) > 1 else ""
            lines = [[(f"Allow {c.id}: {c.title()}?", W), (more, Q)]]
            if c.ev.get("kind") == "tool":
                lines.append([("  $ ", A), (fit(command_text(str(c.ev.get("argv", ""))).replace("\n", " "), w - 6), "")])
            if c.ev.get("kind") == "sandbox":
                lines.append([("  $ ", A), (fit(command_text(c.ev.get("command", "")).replace("\n", "⏎"), w - 6), "")])
                if c.ev.get("network"):
                    lines.append([("  The network is on: on a throwaway copy, but it could send what it reads anywhere.", R)])
            if c.ev.get("kind") == "work_plan":
                lines.append([("  Once approved, each item is coded, tested and committed on the session's branch "
                               "without asking.", Q)])
            if c.ev.get("kind") == "agent_write":
                lines.append([("  It writes only what the plan lists, in a copy, and its checks must pass; what it does "
                               "reaches your files only when you /merge it.", Q)])
            if c.ev.get("kind") in ("sandbox", "tool") and (found := card_non_ascii(c.ev)):
                lines.append([(f"  non-ASCII characters: {', '.join(found)}", W)])
            if c.cut and not c.seen:
                lines.append([("  It doesn't all fit here: ", W), ("y", A), (" or ", ""), ("v", A),
                              (" views it in full first   ", ""), ("n", A), (" no", "")])
                return lines, None, "y or v view it in full first · n or Esc decline"
            if c.ev.get("secret"):
                ep = (self.m.hello or {}).get("endpoint") or {}
                to = c.ev.get("to") if isinstance(c.ev.get("to"), str) else ep.get("base_url", "the endpoint")
                lines.append([(f"It looks like it holds secrets; allowing sends it to {clean(str(to))}", R)])
                lines.append([("  y", A), (" send it once   ", ""), ("a", A), (" send it, stop asking   ", ""),
                              ("n", A), (" don't send it   ", ""), ("v", A), (" view it all", "")])
                return lines, None, "y send it once · a send it, and stop asking until it changes · n or Esc don't send it · v view"
            elif isinstance(c.ev.get("to"), str):
                lines.append([(f"  Allowing sends it to the planner, at {one_row(c.ev['to'])}", W)])
            if c.ev.get("kind") == "allow":
                fo = c.ev.get("folder")
                lines.append([("  y", A), (" allow this file   ", "")]
                             + ([("f", A), (f" allow its folder {one_row(str(fo))}   ", "")] if fo else [])
                             + [("n", A), (" no", "")])
                return lines, None, "y allow this file · " + ("f allow its folder · " if fo else "") + "n or Esc no"
            if c.ev.get("kind") == "memory":
                lines.append([("  y", A), (" save & bless   ", ""), ("e", A), (" edit first   ", ""),
                              ("n", A), (" no   ", ""), ("v", A), (" view it all", "")])
                return lines, None, "y save & bless · e edit · n or Esc decline · v view in full"
            lines.append([("  y", A), (" yes   ", ""), ("n", A), (" no   ", ""), ("v", A), (" view it all", "")])
            return lines, None, "y allow · n or Esc decline · v view in full"
        rows, cur = self.ed.view(w)
        if len(rows) > INPUT_MAX_LINES:
            top = min(max(cur[0] - INPUT_MAX_LINES + 1, 0), len(rows) - INPUT_MAX_LINES)
            rows, cur = rows[top:top + INPUT_MAX_LINES], (cur[0] - top, cur[1])
        lines = [[(r[:2], A), (r[2:], "")] for r in rows]
        if self.m.exited is not None:
            hints = "hoplon has exited · /quit or Ctrl-D to leave"
        elif self.m.busy:
            doing = self.m.doing or (f"waiting for the model · {int(time.monotonic() - self.m.busy_since)}s"
                                     if self.m.busy_since is not None else "working")
            hints = f"{SPIN[int(time.time() * 10) % len(SPIN)]} {doing} · type ahead, Enter queues it"
        else:
            hints = "Enter send · Alt+Enter new line · ↑ earlier · /help" + (" · /run · /share" if self.shell else "")
        return lines, cur, hints

    def draw(self):
        h, w = self.scr.getmaxyx()
        self.scr.erase()
        lines, cur, hints = self.bottom(w)
        if self.prompt:
            lines, cur, hints = [], None, ""
        status = []
        if self.m.coding:
            status.append("coding on")
        if self.m.context and self.m.context[0] is not None and self.m.context[1]:
            used, limit = self.m.context
            status.append(f"ctx {used / 1000:.1f}k/{limit / 1000:.0f}k ({100 * used // limit}%)")
        area = max(h - len(lines) - 2, 1) if not self.prompt else max(h - (1 if self.scroll else 0), 1)
        body, owners = self.transcript(w)
        if self.scroll and len(body) > self.last_total:
            self.scroll += len(body) - self.last_total       # stay put while scrolled up
        self.last_total = len(body)
        self.scroll = max(0, min(self.scroll, len(body) - area))
        end = len(body) - self.scroll
        start = max(end - area, 0)
        self.rows = owners[start:end]
        self.row_tags = getattr(self, "_last_tags", [None] * len(owners))[start:end]
        for i, segs in enumerate(body[start:end]):
            self.put(i, 0, segs, w)
        rule = "─" * w
        self.rule_row = area if self.scroll else None      # a click here follows again (click)
        if self.scroll:
            rule = fit(f"── ↓ {self.scroll} more lines below · End or a click here: back to the bottom ", w) + "─" * w
        if not self.prompt or self.scroll:
            self.put(area, 0, [(rule[:w], Q)], w)
        if self.prompt:
            self.scr.refresh()
            curses.curs_set(0)
            return
        for i, segs in enumerate(lines):
            self.put(area + 1 + i, 0, segs, w)
        right = " · ".join(status)
        self.put(h - 1, 0, [(fit(hints, max(w - width(right) - 2, 1)), Q)], w)
        if right and width(right) < w - 4:
            self.put(h - 1, w - width(right) - 1, [(right, Q)], w)
        if cur is not None:
            curses.curs_set(1)
            try:
                self.scr.move(area + 1 + cur[0], min(cur[1], w - 1))
            except curses.error:
                pass
        else:
            curses.curs_set(0)
        self.scr.refresh()

    # -- input

    def key(self, k):
        m, ed = self.m, self.ed
        if self.paste is not None:
            self.paste += k if isinstance(k, str) else ""
            if self.paste.endswith("\x1b[201~"):
                ed.insert(self.paste[:-6].replace("\r\n", "\n").replace("\r", "\n"))
                self.paste = None
            return
        if k == "\x1b":
            seq = self.read_escape()
            if seq in ("\r", "\n"):
                ed.insert("\n")
            elif seq == "[200~":
                self.paste = ""
            elif m.pending and seq == "":
                m.decide(False)
            elif m.ask and seq == "":
                self.answer("n")
            return
        if k == curses.KEY_MOUSE:
            self.click()
            return
        if self.prompt and isinstance(k, str) and k.isprintable() and not (m.pending or m.ask):
            self.shell.tmux("select-pane", "-t", self.prompt)    # typing belongs in the prompt pane
            try:
                self.shell.send_text(self.prompt, k)
            except subprocess.CalledProcessError:
                pass                                             # the prompt pane is gone
            return
        if m.ask and not m.pending:
            if isinstance(k, str):
                self.answer(k.lower())
            return
        if m.pending and k == "\x03" and m.busy and m.can_halt():
            m.stop()                                   # the turn stops; what waits for you is declined
            return
        if m.pending and m.pending[0].ev.get("kind") == "plan":
            if k in ("y", "Y"):
                if self.ready(m.pending[0]):
                    m.decide_plan()
            elif k in ("a", "A"):
                self.review_auto_plan(m.pending[0])
            elif k in ("e", "E"):
                self.edit_plan()
            elif k in ("n", "N"):
                m.decide(False)
            elif k in ("v", "V"):
                self.view(m.pending[0])
            else:
                self.scroll_key(k)
            return
        if m.pending:
            if k in ("y", "Y"):
                if self.ready(m.pending[0]):
                    m.decide(True)
            elif k in ("f", "F") and m.pending[0].ev.get("kind") == "allow" and m.pending[0].ev.get("folder"):
                if self.ready(m.pending[0]):
                    m.decide(True, scope="folder")
            elif k in ("e", "E") and m.pending[0].ev.get("kind") == "memory":
                self.edit_memory_card()
            elif k in ("a", "A") and m.pending[0].ev.get("secret"):
                if self.ready(m.pending[0]):
                    m.decide(True, not_secret=True)
            elif k in ("n", "N"):
                m.decide(False)
            elif k in ("v", "V"):
                self.view(m.pending[0])
            else:
                self.scroll_key(k)
            return
        if k in ("\n", "\r", curses.KEY_ENTER):
            if ed.text.endswith("\\") and ed.pos == len(ed.text):
                ed.backspace()
                ed.insert("\n")
            else:
                m.submit(ed.take())
                self.scroll = 0
        elif k == "\x04":
            if not ed.text:
                m.leave()
            else:
                ed.delete()
        elif k == "\x03":
            now = time.time()
            if ed.text:
                ed.take()
            elif m.running_card() or m.shell_run:
                m.stop()
                now = 0.0                              # stopping a run doesn't count towards quitting
            elif m.busy and m.can_halt() and now - self.ctrl_c >= 2:
                m.stop()                               # stopping the turn: a second Ctrl-C soon after still quits
            elif now - self.ctrl_c < 2:
                m.leave()
            else:
                m.note("Ctrl-C again (or Ctrl-D) to quit" + (". hoplon's reply can't be interrupted yet." if m.busy else ""))
            self.ctrl_c = now
        elif k == "\t":
            ed.text = complete(ed.text, self.m.commands())
            ed.pos = len(ed.text)
        elif k == "\x0c":
            self.scr.clear()
        elif self.scroll_key(k, ed.text):
            pass
        else:
            edit_key(ed, k)

    def read_escape(self):
        """The rest of an escape sequence, read without waiting: '' for a lone Esc."""
        self.scr.timeout(0)
        seq = ""
        try:
            while len(seq) < 8:
                try:
                    c = self.scr.get_wch()
                except curses.error:
                    break
                seq += c if isinstance(c, str) else ""
                if seq in ("\r", "\n") or (len(seq) > 1 and seq[-1].isalpha() or seq.endswith("~")):
                    break
        finally:
            self.scr.timeout(50)
        return seq

    def prompt_view(self):
        """What the prompt pane shows: the input box, or our question or hoplon's approval, with hints."""
        lines, cur, hints = self.bottom(200)
        status = []
        if self.m.coding:
            status.append("coding on")
        if self.m.context and self.m.context[0] is not None and self.m.context[1]:
            used, limit = self.m.context
            status.append(f"context {100 * used // limit}%")
        mode = "input" if cur is not None else ("approval" if self.m.pending else "ask")
        if self.m.ask is not self.ask_obj:
            self.ask_obj, self.ask_serial = self.m.ask, self.ask_serial + 1
        if mode != "input":
            lines = [[(t, "question" if i == 0 and r in (A, W) else ("key" if t.strip() in ("y", "n", "v", "e", "a") else r))
                      for t, r in segs] for i, segs in enumerate(lines)]
        doing = None
        if self.m.busy:
            doing = self.m.doing or (f"waiting for the model · {int(time.monotonic() - self.m.busy_since)}s"
                                     if self.m.busy_since is not None else None)
        return {"mode": mode, "lines": lines if mode != "input" else [], "hints": "" if mode == "input" else hints,
                "busy": self.m.busy, "doing": doing,
                "running": self.m.running_card() is not None or self.m.shell_run is not None,
                "halt": self.m.busy and self.m.can_halt() and self.m.exited is None,
                "status": " · ".join(status), "exited": self.m.exited is not None,
                "q": self.question(), "queued": self.queued_view()}

    def queued_view(self):
        """The newest queued message, as the prompt pane can tell it from its own history: its id, and a digest of its
        text (never the text itself, which can be long). None when nothing is waiting."""
        msg = self.m.last_queued_message()
        if msg is None:
            return None
        return {"id": msg.qid, "sum": hashlib.sha256(msg.text.encode("utf-8", "replace")).hexdigest()[:16]}

    def question(self):
        """An id for the question showing in the prompt pane. An answer must name it, so an answer meant for a
        question that has since gone (or not yet come) is ignored, however late or early it arrives."""
        if self.m.pending:
            pid = self.m.pending[0].id
            reviewed = self.plan_review and self.plan_review[0] == pid
            return f"approve:{pid}:reviewed" if reviewed else f"approve:{pid}"
        if self.m.ask:
            return f"ask:{self.ask_serial}"
        return None

    def publish(self):
        """Send the prompt pane and the info panel what changed, as soon as it changed."""
        if not self.hub:
            return
        views = {"panel": self.m.snapshot()}
        if self.prompt:
            views["prompt"] = self.prompt_view()
        for role, view in views.items():
            text = json.dumps(view, ensure_ascii=False, sort_keys=True)
            if text != self.sent.get(role):
                self.sent[role] = text
                self.hub.send(role, {"type": "view", "view": view})

    def from_prompt(self, msg):
        """What the prompt pane sends: typed messages, answers, scrolling, quitting."""
        t = msg.get("type") if isinstance(msg, dict) else None
        if t == "input" and isinstance(msg.get("text"), str):
            qid = msg.get("edit")
            if not (type(qid) is int and self.m.edit_queued(qid, msg["text"])):
                self.m.submit(msg["text"])
            self.scroll = 0
        elif t == "edit" and (msg.get("id") is None or type(msg.get("id")) is int):
            self.m.editing_queued(msg.get("id"))
        elif t == "key" and isinstance(msg.get("key"), str) and len(msg["key"]) <= 3:
            if msg.get("q") != self.question() or self.question() is None:
                return True                                # an answer to a question that isn't showing
            k = msg["key"]
            self.sent.pop("prompt", None)
            if k == "esc":
                if self.m.pending:
                    self.m.decide(False)
                elif self.m.ask:
                    self.answer("n")
            elif self.m.pending or self.m.ask:
                self.key(k)
        elif t == "draft" and isinstance(msg.get("typing"), bool):
            self.m.typing = msg["typing"]
            if not self.m.typing:       # the box emptied (sent, or cleared): a question that waited for it can come now
                for f in self.m.features:
                    if "done" in f.events:
                        f.event(self.m, {"type": "done"})
        elif t == "scroll" and msg.get("bottom") is True:
            self.follow()
        elif t == "scroll":
            self.page(curses.KEY_PPAGE if msg.get("up") else curses.KEY_NPAGE)
        elif t == "quit":
            self.m.leave()
        elif t == "stop":
            self.m.stop()
        else:
            return False
        return True

    PANEL_WIDTH, FILES_JOIN = 42, ["-b", "-l", "34"]

    def toggle_panel(self):
        if not self.dock or not self.dock.tabs:
            self.m.note("there is no right column in this session", R)
            return
        self.dock.toggle()

    def switch_tab(self, which):
        """/tab (the next tab), /tab NAME, or the tab menu's position."""
        if not self.dock or not self.dock.tabs:
            self.m.note("there is no right column in this session", R)
            return
        self.dock.prune()
        names = self.dock.names()
        if which == "":
            self.dock.next()
        elif type(which) is int:
            if 0 <= which < len(names):
                self.dock.select(names[which])
        elif which in names:
            self.dock.select(which)
        else:
            self.m.note(f"no tab {clean(which)[:40]}: the tabs are {', '.join(names)}", R)

    def _on_conv_tab(self, name, pane):
        if self.shell:
            self.shell.active_conv_pane = pane
            self.shell.tmux("set", "-g", "@hoplon_conv_pane", pane)
        if name == "audit":
            self.request_audit_refresh()

    def request_audit_refresh(self):
        if "audit_log" in (self.m.hello or {}).get("features", []):
            self.m.outbox.append({"type": "audit", "scope": self.m.audit_scope})

    def ensure_audit_tab(self):
        """Open the audit timeline tab in the conversation column (parked until selected)."""
        if not self.conv_dock or not self.shell or not self.state_dir:
            return
        self.conv_dock.prune()
        if self.conv_dock.tab("audit"):
            return
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "audit_pane.py")
        cmd = f"{shlex.quote(sys.executable)} {shlex.quote(script)}"
        pid = self.shell.tmux("new-window", "-d", "-n", "tab audit",
                              "-e", f"HOPLON_TUI_STATE={self.state_dir}",
                              "-P", "-F", "#{pane_id}", cmd).strip()
        if pid.startswith("%"):
            self.shell.tmux("set", "-p", "-t", pid, "@hoplon_title",
                            "audit · timeline · s scope · r refresh · Alt+v chat")
            self.conv_dock.add("audit", pid, None, select=False)

    def ensure_sandbox_tab(self):
        """Open the watch-only live sandbox tab in the conversation column (parked until selected)."""
        if not self.conv_dock or not self.shell or not self.state_dir:
            return
        self.conv_dock.prune()
        if self.conv_dock.tab("sandbox"):
            return
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sandbox_pane.py")
        cmd = f"{shlex.quote(sys.executable)} {shlex.quote(script)}"
        pid = self.shell.tmux("new-window", "-d", "-n", "tab sandbox",
                              "-e", f"HOPLON_TUI_STATE={self.state_dir}",
                              "-P", "-F", "#{pane_id}", cmd).strip()
        if pid.startswith("%"):
            self.shell.tmux("set", "-p", "-t", pid, "@hoplon_title",
                            "sandbox · watching only · Alt+v chat")
            self.conv_dock.add("sandbox", pid, None, select=False)

    def switch_view(self, which):
        """/view (the next conversation tab), /view NAME, Alt+v, or a click in the conversation tab menu."""
        if not self.conv_dock or not self.conv_dock.tabs:
            self.m.note("there are no conversation tabs in this session", R)
            return
        self.conv_dock.prune()
        names = self.conv_dock.names()
        if which == "":
            if len(names) < 2:
                self.m.note("only one conversation view (chat); the sandbox tab opens when a profile has a sandbox", Q)
                return
            self.conv_dock.next()
        elif type(which) is int:
            if 0 <= which < len(names):
                self.conv_dock.select(names[which])
        elif which in names:
            self.conv_dock.select(which)
        else:
            self.m.note(f"no view {clean(which)[:40]}: the views are {', '.join(names)}", R)

    @staticmethod
    def _build_tab_menu(dock, cmd_word, x_pos, title, hide=False):
        q = lambda s: '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$") + '"'   # a tmux word
        items = []
        for i, name in enumerate(dock.names()):          # names are checked: [a-z][a-z0-9-]*; marks have no '#'
            items += [("• " if name == dock.active else "  ") + dock.label(name),
                      str(i + 1) if i < 9 else "", menu_item(cmd_word, name)]   # by name: the menu is bound ahead
        if hide:
            items += ["", "Hide the column", "h", menu_item("tabs", "hide")]
        items += ["", "Cancel", "q", ""]
        return " ".join(["display-menu", "-x", x_pos, "-y", "S", "-T", q(title), *map(q, items)])

    def tab_menu(self):
        """Bind a click on a tabbed pane's border to tmux's menu of that column's tabs, as they are now (either dock
        calls this whenever its tabs change). The binding opens the menu itself so tmux gives it the mouse (#111)."""
        if not self.shell:
            return
        dock = getattr(self, "dock", None)
        conv = getattr(self, "conv_dock", None)
        has_right = bool(dock and len(dock.tabs) > 1)
        has_conv = bool(conv and len(conv.tabs) > 1)
        if not has_right and not has_conv:
            if dock and dock.tabs:
                right = self._build_tab_menu(dock, "tab", "R", " tabs · ↑↓ Enter ", hide=True)
                self.shell.tmux("bind", "-n", "MouseUp1Border", "if", "-F", "#{@hoplon_tabs}", right)
            return
        q = lambda s: '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$") + '"'
        if has_conv and has_right:
            conv_m = self._build_tab_menu(conv, "view", "M", " views · ↑↓ Enter ", hide=False)
            right_m = self._build_tab_menu(dock, "tab", "R", " tabs · ↑↓ Enter ", hide=True)
            body = f"if -F '#{{==:#{{pane_id}},#{{@hoplon_conv_pane}}}}' {q(conv_m)} {q(right_m)}"
        elif has_conv:
            body = self._build_tab_menu(conv, "view", "M", " views · ↑↓ Enter ", hide=False)
        else:
            body = self._build_tab_menu(dock, "tab", "R", " tabs · ↑↓ Enter ", hide=True)
        self.shell.tmux("bind", "-n", "MouseUp1Border", "if", "-F", "#{@hoplon_tabs}", body)

    def toggle_pane(self, pane, name, join, what, want=None):
        """Show a side pane beside this one, or break it out to a window of its own again; want: True to show
        it, False to hide it, None to switch."""
        if not pane:
            self.m.note(f"there is no {what} in this session", R)
            return
        me = self.prompt or os.environ.get("TMUX_PANE", "")
        here = self.shell.tmux("display", "-p", "-t", me, "#{window_id}").strip()
        there = self.shell.tmux("display", "-p", "-t", pane, "#{window_id}").strip()
        shown = here == there
        if shown and want is not True:
            self.shell.tmux("break-pane", "-d", "-s", pane, "-n", name)
        elif not shown and want is not False:
            self.shell.tmux("join-pane", "-d", "-h", "-f", *join, "-s", pane, "-t", me)

    def lay_out(self, layout):
        """The profile's layout: which of the file tree, the info panel and the shell start shown. Checked
        again here, as hoplon checks it; a pane the command line chose stays as chosen, and the info panel
        stays hidden on a screen under 100 columns, as the launcher leaves it."""
        if not isinstance(layout, dict) or not self.shell:
            return
        want = {k: v == "shown" for k, v in layout.items() if k not in self.chosen and v in ("shown", "hidden")}
        if "files" in want and self.files:
            self.toggle_pane(self.files, "files", self.FILES_JOIN, "file tree", want["files"])
        wide = self.shell.tmux("display", "-p", "#{window_width}").strip()
        if "panel" in want and self.dock and self.dock.tab("info"):
            if not want["panel"]:
                self.dock.hide()
            elif wide.isdigit() and int(wide) >= 100:
                self.dock.select("info")
        if "shell" in want:
            toggle = os.environ.get("HOPLON_TUI_TOGGLE")
            if toggle:
                subprocess.run([toggle, "show" if want["shell"] else "hide"], capture_output=True, timeout=5)
        if (isinstance(layout.get("panels"), list) and self.dock
                and "panel" not in self.chosen and want.get("panel") is not False):
            pf = self.m.feature("panels")
            if pf:
                pf.open_at_start(self.m, layout["panels"])

    def click(self):
        """The wheel scrolls; a click on a command card opens its menu; a right-click anywhere opens the raw view's.
        A menu opens when the button is released: tmux closes a menu that a program opened at the next mouse event
        other than a press, so one opened on the press would close again on the release."""
        try:
            _, x, y, _, b = curses.getmouse()
        except curses.error:
            return
        if b & getattr(curses, "BUTTON4_PRESSED", 0):
            self.scroll += 3
        elif b & getattr(curses, "BUTTON5_PRESSED", 0x200000):
            self.scroll = max(self.scroll - 3, 0)
        elif not b & (curses.BUTTON1_RELEASED | curses.BUTTON1_CLICKED | curses.BUTTON3_RELEASED | curses.BUTTON3_CLICKED):
            return                                  # a press, or a move: only the release opens the menu
        elif b & (curses.BUTTON1_RELEASED | curses.BUTTON1_CLICKED) and self.scroll and \
                y == getattr(self, "rule_row", None):
            self.follow()                           # the "more lines below" rule
        elif b & (curses.BUTTON3_RELEASED | curses.BUTTON3_CLICKED) and self.shell:
            block = self.rows[y] if 0 <= y < len(self.rows) else None
            tag = self.row_tags[y] if 0 <= y < len(getattr(self, "row_tags", ())) else None
            turn = getattr(block, "turn", 0)
            block_items = [f.block_menu(self.m, block, tag) for f in self.m.features]
            here = [f.turn_menu(self.m, turn) for f in self.m.features]
            # the menu is about the turn if a feature has something to offer for it in particular
            specific = any(block_items) or any(len(h) > len(f.turn_menu(self.m, 0)) for f, h in zip(self.m.features, here))
            self.shell.turn_menu(turn if specific else 0, [g for g in block_items if g] + here, pos=(x, y))
        elif 0 <= y < len(self.rows) and not self.m.pending and not self.m.ask:
            card = self.rows[y]
            if isinstance(card, Card) and card.ev.get("kind") == "command":
                if not self.shell:
                    self.m.note(f"{card.id}: start hoplon with hoplon-tui to send commands to a shell pane", R)
                    return
                self.shell.menu(card.id, self.where(), extra=self.card_items(card), pos=(x, y))

    def open_menu(self, n):
        """Alt+N, through tmux: the menu of the command proposal its card shows Alt+N on, in the middle of the
        screen, to be used with the keys."""
        if type(n) is not int or not 1 <= n <= MENU_KEYS or self.m.pending or self.m.ask:
            return
        card = self.m.keyed(n)
        if not card:
            self.m.note(f"no command proposal has Alt+{n}", Q)
        elif not self.shell:
            self.m.note(f"{card.id}: start hoplon with hoplon-tui to send commands to a shell pane", R)
        else:
            self.shell.menu(card.id, self.where(), at="C", extra=self.card_items(card))

    def card_items(self, card):
        """What the features add to a command card's menu."""
        return [item for f in self.m.features for item in f.card_menu(self.m, card)]

    def menu_action(self, what, pid):
        """A choice from a command card's menu, sent by request.py."""
        card = self.m.cards.get(pid)
        if not card or card.ev.get("kind") != "command":
            return
        command = card.ev.get("command", "")
        if what == "run":
            self.m.ask = {"kind": "run", "card": card, "command": command, "edited": False}
        elif what == "edit":
            self.m.ask = {"kind": "run", "card": card, "command": command, "edited": False}
            self.answer("e")
        elif what == "prompt":
            self.m.ask = {"kind": "run", "card": card, "command": command, "edited": False, "paste_only": True}
        elif what == "copy":
            self.shell.copy(command)
            self.m.note(f"{card.id} copied (tmux buffer, and your clipboard if the terminal allows it)")
        else:
            for f in self.m.features:
                if what in f.card_actions:
                    f.card_action(self, what, card)

    def where(self):
        """Where a command typed into the shell pane now runs: here, or on the host of a hoplon-ssh session."""
        host = self.rec.remote_host() if self.shell else None
        return remote_where(host) if host else self.m.shell_where or "OUTSIDE any sandbox, directly on this host"

    def ran_where(self, c):
        """Where a command the recorder saw ran."""
        return remote_where(c.host) if c.host else self.m.shell_where or "OUTSIDE any sandbox, directly on this host"

    def fits(self, command):
        """Is all of the command visible in the question? Then reading it there is the review."""
        rows = command_text(command).split("\n")
        if len(rows) > CMD_LINES:
            return False
        w = self.scr.getmaxyx()[1]
        if self.prompt:
            try:
                w = int(self.shell.tmux("display", "-p", "-t", self.prompt, "#{pane_width}").strip() or w)
            except (ValueError, OSError, subprocess.SubprocessError):
                pass
        return all(width(r) <= w - 6 for r in rows)

    def peek(self, ask):
        """The shell's directory, to show with a run question; None while the shell is busy."""
        try:
            return self.shell.ready()
        except (Busy, OSError, subprocess.SubprocessError):
            return None

    def review_context(self):
        try:
            context = self.shell.ready()
            self.m.shell_where = self.shell.execution_where(context[0])
            return context
        except (Busy, OSError, subprocess.SubprocessError) as e:
            self.m.note(f"the shell pane is busy ({e}), so nothing was typed there. /shell shows it; when it is back "
                        f"at its prompt, try again.", R)
            return None

    def review_run(self, ask):
        context = self.review_context()
        if context and self.view_text(f"{ask['card'].id}: runs {self.where()}\n"
                                      f"Directory: {clean(context[1])}\n\n"
                                      f"{command_text(ask['command'])}\n"):
            self.m.ask = {**ask, "context": context}

    def review_auto_plan(self, card):
        if not self.shell or not any(st["kind"] == "command" for st in card.ev.get("steps", [])):
            self.m.note("this plan has no commands that can run in a shell pane", R)
            return
        context = self.review_context()
        if not context:
            self.plan_review = None
            return
        if self.plan_review == (card.id, context):
            self.plan_review = None
            self.m.decide_plan(auto=True, context=context)
            return
        if self.view_text(f"{card.id}: automatic commands run {self.where()}\n"
                          f"Directory: {clean(context[1])}\n"
                          "Each one's output goes to the model on its own when it finishes, without asking "
                          "(hoplon still masks the secrets it recognises).\n\n"
                          f"{card.full_text()}\n"):
            self.plan_review = (card.id, context)
        else:
            self.plan_review = None

    def answer(self, k):
        """A key while one of our questions (run, share) is showing."""
        ask, m = self.m.ask, self.m
        if ask["kind"] == "run":
            card = ask["card"]
            if k == "y" and not ask.get("context") and self.fits(ask["command"]):
                context = self.review_context()             # all of it is on screen: that was the review
                if context:
                    m.ask = None
                    if ask.get("paste_only"):
                        self.paste_run(card, ask["command"], context)
                    else:
                        self.start_run(card, ask["command"], context=context)
            elif k == "v" or (k == "y" and not ask.get("context")):
                self.review_run(ask)
            elif k == "y":
                m.ask = None
                if ask.get("paste_only"):
                    self.paste_run(card, ask["command"], ask["context"])
                else:
                    self.start_run(card, ask["command"], context=ask["context"])
            elif k == "e":
                reason = " ".join(clean(card.ev.get("reason", "")).split())
                edited = self.edit(ask["command"], f"Proposed command [{card.id}]: {reason}",
                                   "the command that will run, as you", "cancel")
                if edited is None or not edited.strip():
                    m.ask = None
                    m.note(f"{card.id}: cancelled")
                else:
                    m.ask = {**ask, "command": edited, "edited": edited != card.ev.get("command"), "context": None}
            elif k in ("n", "\x1b"):
                m.ask = None
                m.note(f"{card.id}: not run")
        elif ask["kind"] in ("work_merge", "work_setup"):
            w = m.feature("work")
            if w:
                w.answer(m, k)
            else:
                m.ask = None
        elif ask["kind"] == "profile_quit":
            if k in ("s", "d", "c", "n", "\x1b"):
                m.ask = None
            if k == "s":
                m.quit_after_save = True
                m.send({"type": "profile", "save": True})
            elif k == "d":
                m.quit = True
        elif ask["kind"] == "not_secret":
            m.ask = None
            if k == "y":
                m.send({"type": "not_secret", "marks": ask["marks"]})
            else:
                m.note(f"{clean(ask['what'])}: not marked")
        elif ask["kind"] == "permission":
            m.ask = None
            pf = m.feature("permissions")
            if k == "y" and pf:
                pf.answered(m, ask)
            else:
                m.note(f"{clean(ask['what'])}: not changed")
        elif ask["kind"] in ("permission_remove", "permission_first"):
            m.ask = None
            pf = m.feature("permissions")
            if k == "y" and pf:
                pf.answered(m, ask)
            elif ask["kind"] == "permission_first":
                m.note("not kept: hoplon asks again next time · /permissions project w PATH keeps a path writable "
                       "for this project", Q)
            else:
                m.note(f"{clean(ask['what'])}: kept")
        elif ask["kind"] == "memory_forget":
            m.ask = None
            if k == "y":
                m.send({"type": "memory", "action": "forget", "scope": ask["scope"], "name": ask["name"]})
            else:
                m.note(f"memory {clean(ask['scope'])}/{clean(ask['name'])}: kept")
        elif ask["kind"] == "memory_defer":
            mf = m.feature("memory")
            if mf:
                mf.answer_deferred(self, ask, k)
            else:
                m.ask = None
        elif ask["kind"] == "leftovers_clean":
            m.ask = None
            if k == "y":
                m.send({"type": "leftovers", "action": "clean", "ids": ask["ids"]})
                lo = m.feature("leftovers")
                if lo:
                    lo.then = "show"
            else:
                m.note("leftovers: nothing removed")
        elif ask["kind"] in ("fixtures_use", "fixtures_clear"):
            m.ask = None
            fx = next((f for f in m.features if f.name == "fixtures"), None)
            if k != "y":
                m.note("samples: not approved" if ask["kind"] == "fixtures_use" else "samples folder: kept")
            elif ask["kind"] == "fixtures_use":
                m.send({"type": "fixtures", "action": "use", "digest": ask["digest"]})
            else:
                m.send({"type": "fixtures", "action": "clear"})
            if fx and k == "y":
                fx.then = "show"
        else:
            m.ask = None
            if k in ("y", "s"):                             # y: review it in your editor first; s: send it as it is
                if ask.get("context"):
                    text = ("# EVERYTHING below is sent to the model as saved. Remove anything you don't want it to "
                            f"see.\nMy shell session{ask['from']}:\n```\n{ask['output']}\n```\n")
                else:
                    text = review_buffer(ask["command"], ask["rc"], ask.get("where") or self.where(), ask["output"],
                                         ask.get("note", ""))
                if k == "s":                                # the same text, without the editor's # lines on top
                    kept = text.split("\n", 1 if ask.get("context") else 2)[-1].strip("\n")
                    m.note(f"{ask['label']}: sent without review (hoplon still masks the secrets it recognises)", Q)
                else:
                    kept = self.edit(text, ask["label"], "sent to the model exactly as saved; nothing is added",
                                     "send nothing", top_only=True)
                if kept is None or not kept.strip():
                    m.note("nothing sent")
                elif ask.get("context"):
                    m.attach(ask["label"], kept)
                else:
                    how = f"exit {ask['rc']}" + (f"; {ask['note']}" if ask.get("note") else "")
                    m.share(f"output of {ask['what']} ({how})", kept, f"Here is the output of {ask['what']}.")

    def paste_run(self, card, command, context):
        try:
            self.shell.type(command, enter=False, expected=context)
            self.shell.focus()
        except (Busy, OSError, subprocess.SubprocessError) as e:
            self.m.note(f"{card.id}: could not use the shell pane ({e})", R)
            return
        self.m.note(f"{card.id} is at the shell prompt; press Enter there to run it, then /share")

    def start_run(self, card, command, context, plan=None):
        done, serial = self.rec.done, self.rec.serial
        kind, what = run_mark(command, self.m.shell_where)
        cid = card.id if MARK_ID.fullmatch(str(card.id)) else ""
        remote = bool(self.shell.remote_prompt and self.shell.remote_prompt())
        try:
            if not remote:                               # a shell on another host can't see it
                self.shell.show()                        # first, so the line is drawn as wide as the pane you see
                self.shell.mark(f"{kind} {what} {cid}".rstrip())     # yellow sandbox, or red live, above its output
            # Its output is shared, so shellrc's __hoplon_run makes every pager cat (git log would otherwise wait for
            # a q), in this shell (so a cd still holds). A plan step's goes to the model on its own, and nobody is
            # there to answer a prompt either: __hoplon_batch also gives it no input.
            wrap = "__hoplon_batch" if plan else "__hoplon_run"
            self.shell.type(f"{wrap} {shlex.quote(command)}", expected=context)
        except Busy as e:
            self.shell_unmark()
            self.m.note(f"{card.id} not run: the shell pane is busy ({e}). /shell shows it; when it is back at its "
                        f"prompt, /run {card.id} again.", R)
            return
        except (OSError, subprocess.SubprocessError) as e:
            self.shell_unmark()
            self.m.note(f"{card.id} not run: tmux failed ({e})", R)
            return
        self.shell.show()                                # so the command can be watched as it runs
        self.m.run_started(card)
        card.state, card.detail = "running", "typed into the shell pane"
        # The time limit is for a plan step nobody is watching. One you ran is yours to stop (/stop, Ctrl-C), or to
        # give a limit with /limit SECONDS.
        limit = (self.m.hello or {}).get("live_timeout", LIVE_TIMEOUT) if plan else None
        card.started, card.limit = time.monotonic(), limit if type(limit) is int and limit > 0 else None
        self.m.shell_run = card
        self.m.number_commands()
        card.changed()
        run_host = self.rec.remote_host() if remote else None
        self.running = {"card": card, "command": command, "done": done, "plan": plan, "serial": serial,
                        "remote": remote, "pid": context[0] if isinstance(context, tuple) else None,
                        "host": run_host, "why": "", "step": None, "at": 0.0}
        if getattr(self.m, "can_log_shell_run", lambda: False)():
            ev = {"type": "shell_run", "id": card.id, "command": command,
                  "edited": command != card.ev.get("command", "")}
            if plan:
                ev["plan"] = str(plan)
            if run_host:
                ev["host"] = str(run_host)
            self.m.send(ev)

    def shell_unmark(self):
        try:
            self.shell.mark(None)
        except (OSError, subprocess.SubprocessError):
            pass

    def poll_run(self):
        """Has the command from /run finished? Then offer to share its output."""
        r = self.running
        if not r or self.rec.done <= r["done"]:
            if r and "why" in r:
                self.limit_run(r)
            return
        self.running = None
        if getattr(self.m, "shell_run", None) is r["card"]:
            self.m.shell_run = None
        new = self.rec.done - r["done"]
        done = self.rec.finished()
        c, card = done[-new] if new <= len(done) else done[0], r["card"]   # the first to finish since it started
        why = r.get("why", "")
        note = (f"stopped at its time limit of {card.limit} s, so this is its output so far" if why == "limit" else
                "stopped by the user, so this is its output so far" if why == "stop" else "")
        how = f"exit {c.rc}" + (f"; {note}" if note else "")
        card.state, card.detail = "ran", f"exit {c.rc}" + {"limit": " · stopped at its time limit",
                                                            "stop": " · stopped"}.get(why, "")
        card.changed()
        if getattr(self.m, "can_log_shell_run", lambda: False)():
            ev = {"type": "shell_run_exit", "id": card.id, "exit": c.rc}
            if why:
                ev["note"] = why
            if r.get("plan"):
                ev["plan"] = str(r["plan"])
            host = c.host or r.get("host")
            if host:
                ev["host"] = str(host)
            self.m.send(ev)
        # A step of a plan you let run on its own: its output follows it. Not when something else finished too (which
        # one is the step's isn't certain), nor output from another host, even relayed through a local hoplon-ssh.
        if r.get("plan") and new == 1 and not c.host and not c.relayed:
            text = review_buffer(r["command"], c.rc, self.ran_where(c), self.output_of(c), note)
            kept = text.split("\n", 2)[-1].strip("\n")              # as s sends it, without the editor's # lines
            self.m.note(f"{card.id} finished ({how}): its output went to the model on its own, as plan "
                        f"{clean(r['plan'])} allows (hoplon still masks the secrets it recognises)", Q)
            self.m.share(f"output of {card.id} ({how})", kept, f"Here is the output of {card.id}.")
            return
        self.m.ask = {"kind": "share", "label": f"{card.id} finished ({how})", "what": card.id,
                      "question": f"{card.id} finished ({how}). Share the output with the model?",
                      "command": r["command"], "rc": c.rc, "output": self.output_of(c), "where": self.ran_where(c),
                      "note": note}

    def limit_run(self, r):
        """A card's command still running in the shell pane: past its time limit, or after /stop, stop it in steps
        LIVE_GRACE s apart: Ctrl-C to the pane, then (on this host) TERM and KILL to the job the shell waits on, never
        to the shell. A full-screen program you started by hand is left to you at the limit, and a note says so."""
        card, now = r["card"], time.monotonic()
        if not r["why"]:
            if not card.limit or card.started is None or now - card.started < card.limit:
                return
            if not r.get("plan") and self.rec.full_screen():
                if not r.get("held"):
                    r["held"] = True
                    self.m.note(f"{card.id} is past its time limit ({card.limit}s), but it is a full-screen program, "
                                "so it is left running: /stop stops it, /limit off lifts the limit.", W)
                return
            r["why"] = "limit"
        if r["step"] is not None and now - r["at"] < LIVE_GRACE:
            return
        cur = self.rec.running()
        if cur is None or cur.n <= r["serial"] or self.rec.done != r["done"] or r["step"] == "gone":
            return                                     # not ours (yet, or any more): nothing is sent
        r["at"], r["step"] = now, {None: "int", "int": "term", "term": "kill", "kill": "gone"}[r["step"]]
        step, why = r["step"], f"its time limit ({card.limit}s)" if r["why"] == "limit" else "/stop"
        if step == "int":
            self.m.note(f"{card.id}: stopping it at {why}: Ctrl-C to the shell pane", W)
            self.shell.tmux("send-keys", "-t", self.shell.pane, "C-c")
        elif r["remote"] or self.rec.remote_host():
            if step == "term":                         # fail closed: said, not pretended
                self.m.note(f"{card.id} is still running after Ctrl-C. It runs on another host, where hoplon-tui can "
                            "only send Ctrl-C: stop it in the shell pane yourself (/shell).", R)
        elif step in ("term", "kill"):
            try:
                (pid, _), _ = self.shell.context()
            except (Busy, OSError, subprocess.SubprocessError):
                pid = None
            job = foreground_job(pid) if pid and pid == r["pid"] else None
            try:
                if job:
                    os.killpg(job, signal.SIGTERM if step == "term" else signal.SIGKILL)
                    self.m.note(f"{card.id}: still running after {'Ctrl-C' if step == 'term' else 'TERM'}; sent "
                                f"{'TERM' if step == 'term' else 'KILL'}", W)
            except OSError:
                pass
        else:
            self.m.note(f"{card.id} could not be stopped: the shell itself runs it, or the pane changed. Stop it in "
                        "the shell pane yourself (/shell).", R)

    def stop_shell(self, limit=False, value=None):
        """/stop, or /limit off|SECONDS, for the card's command running in the shell pane."""
        r = self.running
        if not r:
            return
        if not limit:
            r["why"] = r["why"] or "stop"
            self.limit_run(r)
            return
        r["card"].limit, r["held"] = value, False
        r["card"].changed()
        self.m.note(f"{r['card'].id}: " + (f"stopped at {value}s from its start" if value else "no time limit"))

    def output_of(self, c):
        out = trim(c.text())
        if c.screen:
            out += "\n[it ran a full-screen program; what that drew is not included]"
        return out

    def share_command(self, c, what):
        """/share, /share N, or a click in the info panel: one command from the shell pane and its output."""
        if c is None:
            self.m.note("nothing has run in the shell pane yet" if what == "last" else
                        f"no command {what} in the shell pane (/history lists them)", R)
            return
        cmd = c.cmd if c.in_history else "(not shown: I kept it out of my shell history)"
        name = fit(one_row(label(c)), 40)
        n = c.lines()
        label_ = f"Command {c.n} in the shell pane: {name} (exit {c.rc}, {n} line{'s' if n != 1 else ''})"
        self.m.ask = {"kind": "share", "label": label_, "what": f"command {c.n}", "command": cmd, "rc": c.rc,
                      "output": self.output_of(c), "question": f"{label_}. Share the output with the model?",
                      "where": self.ran_where(c)}

    def list_commands(self):
        cmds = self.rec.finished()
        if not cmds:
            self.m.note("nothing has run in the shell pane yet")
            return
        for c in cmds[-20:]:
            n = c.lines()
            self.m.note(f"{c.n:>3} {'✓' if c.rc == 0 else '✗'} {fit(clean(label(c)), 32):32} exit {c.rc} · "
                        f"{n} line{'s' if n != 1 else ''} · {ago(c.ended)}", "" if c.rc == 0 else W)
        self.m.note("/share N reviews one, then sends it; so does a click on it in the info panel")

    def shell_container(self):
        """The container tool running in front in the shell pane on this host, or None (none on another host:
        its processes aren't here)."""
        if self.shell.remote_prompt and self.shell.remote_prompt():
            return None
        try:
            (pid, _), _ = self.shell.context()
        except (Busy, OSError, subprocess.SubprocessError):
            return None
        return foreground_container(pid)

    def recent(self):
        """The info panel's COMMANDS: the latest first, with what a click shares."""
        rows = [{"n": c.n, "cmd": clean(label(c)), "rc": c.rc, "lines": c.lines(), "ago": ago(c.ended),
                 "screen": c.screen} for c in reversed(self.rec.finished()[-10:])]
        cur = self.rec.running()
        if cur:
            rows.insert(0, {"n": cur.n, "cmd": "", "rc": None, "lines": None, "ago": "", "running": True})
        return rows

    def share_context(self, what):
        """Shell history for the model to refer to: everything, or from the line the user marked."""
        if what == "mark" and self.ctx_line is None:
            self.m.note("no mark yet: right-click a line in the shell pane and choose \"Mark start of "
                        "context here\", or /mark", R)
            return
        try:
            lines = self.shell.lines()
        except (OSError, subprocess.SubprocessError) as e:
            self.m.note(f"tmux failed ({e})", R)
            return
        end = max(len(lines) - self.rec.ps1_lines, 0)        # the current prompt isn't context
        out = "\n".join(lines[(self.ctx_line if what == "mark" else 0):end]).strip("\n")
        if not out.strip():
            self.m.note("the shell pane has nothing " + ("after the mark" if what == "mark" else "to share") + " yet", R)
            return
        n = out.count("\n") + 1
        label_ = f"{n} lines of shell history" + (" from the mark" if what == "mark" else "")
        self.m.ask = {"kind": "share", "context": True, "label": label_, "output": out,
                      "from": " from the line I marked" if what == "mark" else "",
                      "question": f"Share {label_} with the model? It goes with your next message."}

    def mark_here(self):
        """/mark: shell context starts at the shell's current prompt."""
        try:
            self.ctx_line = max(len(self.shell.lines()) - self.rec.ps1_lines, 0)
        except (OSError, subprocess.SubprocessError) as e:
            self.m.note(f"tmux failed ({e})", R)
            return
        self.m.note("shell context starts at the shell's current prompt; /share mark sends it from there")

    def mark_line(self):
        """The right-click menu marked a line: turn its row number into a logical line now, before a resize could
        move it."""
        try:
            raw = self.shell.opt("@hoplon_ctx_mark")
            if not raw.isdigit():
                return
            self.ctx_line = len(self.shell.lines(upto=int(raw))) - 1
            self.shell.tmux("display-message", "-t", self.shell.pane, "hoplon: shell context starts at this line")
        except (OSError, subprocess.SubprocessError) as e:
            self.m.note(f"tmux failed ({e})", R)

    def edit(self, text, title, what, cancel, top_only=False):
        """Open text in the user's editor; what they save, without # lines (with top_only, only those on top, so
        a shared file or output keeps its own). None if the editor failed."""
        fd, path = tempfile.mkstemp(prefix="hoplon-tui-", suffix=".txt")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                header = EDITOR_HEADER_TOP if top_only else EDITOR_HEADER
                f.write(header.format(title=" ".join(title.split()), what=what, cancel=cancel) + text)
            curses.endwin()
            sys.stdout.write("\x1b[?2004l")
            sys.stdout.flush()
            try:
                rc = self.run_here(editor_argv(path))
            except OSError as e:
                self.m.note(f"could not start your editor: {e}", R)
                return None
            if rc != 0:
                self.m.note(f"your editor exited with code {rc}; nothing was used", R)
                return None
            with open(path, encoding="utf-8", errors="replace") as f:
                return strip_comments(f.read(), top_only)
        finally:
            os.unlink(path)
            sys.stdout.write("\x1b[?2004h")
            sys.stdout.flush()
            self.scr.refresh()

    def edit_markdown(self, text, title):
        """Open Markdown memory text in the user's editor; preserves '#' headings, strips '<!--' lines."""
        fd, path = tempfile.mkstemp(prefix="hoplon-mem-", suffix=".md")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                header = f"<!-- {one_row(title)}. Save an empty file to cancel. Lines starting with '<!--' are ignored. -->\n"
                f.write(header + text)
            curses.endwin()
            sys.stdout.write("\x1b[?2004l")
            sys.stdout.flush()
            try:
                rc = self.run_here(editor_argv(path))
            except OSError as e:
                self.m.note(f"could not start your editor: {e}", R)
                return None
            if rc != 0:
                self.m.note(f"your editor exited with code {rc}; nothing was used", R)
                return None
            with open(path, encoding="utf-8", errors="replace") as f:
                kept = [ln for ln in f.read().splitlines() if not ln.lstrip().startswith("<!--")]
            out = "\n".join(kept).strip()
            return out + "\n" if out else ""
        finally:
            os.unlink(path)
            sys.stdout.write("\x1b[?2004h")
            sys.stdout.flush()
            self.scr.refresh()

    def edit_memory_card(self):
        """Edit a pending propose_memory card's text in $EDITOR, then accept with edited_text."""
        card = self.m.pending[0]
        scope, name = card.ev.get("scope", "?"), card.ev.get("name", "?")
        edited = self.edit_markdown(str(card.ev.get("text", "")), f"Memory {scope}/{name}")
        if edited is None:
            return
        if not edited.strip():
            self.m.decide(False)
            self.m.note(f"{card.id}: empty memory text; proposal declined")
            return
        card.seen = True
        self.m.decide(True, edited_text=edited)

    def edit_plan(self):
        """The plan in the user's editor: delete a step's line to leave it out, change a command to approve that
        instead. Paths can't be changed here (the model chose them; leave the step out instead)."""
        card = self.m.pending[0]
        steps = {st.get("n"): st for st in card.ev.get("steps") or []}
        text = "\n".join(f"# {st.get('n')}. {one_row(st.get('why', ''))}\n{plan_line(st)}" for st in steps.values())
        edited = self.edit(text, f"Plan {card.id}: {one_row(card.ev.get('goal', ''))}",
                           "the steps you approve. Delete a line to leave that step out; change a command after "
                           "'run' to approve your version instead. Paths can't be changed", "decline the plan")
        if edited is None:
            return                                          # the editor failed: the question stays
        keep, edits, bad = parse_plan_edit(edited, steps)
        if bad:
            self.m.note(f"{card.id}: {bad}; nothing decided yet", R)
        elif not keep:
            self.m.decide(False)
            self.m.note(f"{card.id}: every step was left out, so the plan was declined")
        else:                                               # after editing, each planned command asks once
            self.m.decide_plan(approve=None if keep == set(steps) else sorted(keep), edits=edits)

    def plan_cmd(self, card):
        """hoplon marked a command as one the user approved in the plan, and our own record agrees."""
        if self.m.ask or self.m.pending or self.running or not self.m.command_authorized(card):
            return                                          # it stays a card: click it or /run it
        if self.m.plan_auto and self.m.plan_context:
            ev = card.ev
            self.m.plan_cmds.pop((ev.get("plan_id"), ev.get("plan_step")))
            self.start_run(card, ev["command"], context=self.m.plan_context, plan=ev.get("plan_id") or "?")
        else:
            self.m.ask = {"kind": "run", "card": card, "command": card.ev.get("command", ""), "edited": False}

    def run_here(self, argv, full=False):
        """Run an editor or pager where the user can use it: in a tmux popup when typing happens in the prompt
        pane, else in this pane. Returns its exit code."""
        if not self.prompt:
            return subprocess.call(argv)
        cmd = shlex.join(argv).replace("#", "##")        # a popup's command is a tmux format
        size = ["-w", "100%", "-h", "100%"] if full else ["-w", "90%", "-h", "85%"]
        return subprocess.call(["tmux", "display-popup", "-E", *size, cmd])

    def follow(self):
        """Back to the bottom of the conversation, following new output again."""
        self.scroll = 0

    def scroll_key(self, k, typing=""):
        """PgUp and PgDn page; Shift-End, and End with nothing typed, go back to the bottom and follow. True if k
        was one of those."""
        if k in (curses.KEY_PPAGE, curses.KEY_NPAGE):
            self.page(k)
        elif k == curses.KEY_SEND or (k == curses.KEY_END and not typing):
            self.follow()
        else:
            return False
        return True

    def page(self, k):
        h, _ = self.scr.getmaxyx()
        step = max(h - 6, 1)
        self.scroll = self.scroll + step if k == curses.KEY_PPAGE else max(self.scroll - step, 0)

    def view(self, card):
        """Show a proposal in full in a pager: cleaned text, so nothing in it reaches the terminal raw."""
        place = card.place(hoplon_path(self.m.hello or {}))       # the whole path, once it leaves the card
        ok = self.view_text(f"{card.id}: {f'{place} · ' if place else ''}{card.title()}\n\n{card.full_text()}\n")
        if ok:
            card.seen = True
        return ok

    def ready(self, card):
        """May y accept this card now? Not while its drawing leaves something out that you haven't viewed: then y
        views it in full instead, and the next y accepts."""
        if card.cut and not card.seen:
            self.view(card)
            return False
        return True

    def view_text(self, text):
        fd, path = tempfile.mkstemp(prefix="hoplon-preview-", suffix=".txt", dir=self.state_dir)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        curses.endwin()
        try:
            return self.run_here(pager_argv(path)) == 0
        except OSError as e:
            self.m.note(f"could not open the full preview: {e}", R)
            return False
        finally:
            os.unlink(path)
            self.scr.refresh()

    # -- loop

    def run(self):
        sys.stdout.write("\x1b[?2004h")        # bracketed paste: a pasted newline doesn't send
        sys.stdout.flush()
        try:
            while not self.m.quit:
                self.pump()
                self.draw()
                try:
                    k = self.scr.get_wch()
                except curses.error:
                    continue
                if k == curses.KEY_RESIZE:
                    self.cache = {}
                    continue
                self.key(k)
                self.pump()
        finally:
            sys.stdout.write("\x1b[?2004l")
            sys.stdout.flush()
            if self.hub:
                self.hub.close()

    def bell(self):
        """Ring the terminal bell (the alerts feature decides when)."""
        try:
            curses.beep()
        except curses.error:
            pass

    def pump(self):
        self.poll_run()
        for f in self.m.features:
            f.poll(self)
        while self.hub:
            try:
                role, msg = self.hub.inbox.get_nowait()
            except queue.Empty:
                break
            if role == "hello":
                self.sent.pop(msg, None)                  # a pane (re)connected: send it everything
                if msg == "sandbox":
                    self.hub.send("sandbox", {"type": "sync", "runs": list(self.m.sandbox_runs)})
                elif msg == "audit":
                    self.request_audit_refresh()
            elif role == "prompt":
                self.from_prompt(msg)
            elif role in ("panel", "files", "pipe", "audit"):   # the Hub let through only what the role may send
                self.m.request(msg, role)
            elif role.startswith("tools:") and self.m.feature("tools"):
                self.m.feature("tools").request(self.m, role, msg)
            elif role.startswith("panel:") and self.m.feature("panels"):
                self.m.feature("panels").request(self.m, role, msg)
            elif role == "menu" and (msg.get("type") in ("share", "mark", "tabs", "tab") or self.m.takes(role, msg.get("type"))):
                self.m.request(msg, role)
            elif role == "menu" and msg.get("type") == "menu" and msg.get("action") == "open":
                self.open_menu(msg.get("key"))
            elif role == "menu" and msg.get("type") == "menu" and isinstance(msg.get("id"), str):
                if msg.get("action") in ("run", "edit", "prompt", "copy") or any(
                        msg.get("action") in f.card_actions for f in self.m.features):
                    self.menu_action(msg["action"], msg["id"])
        for action in self.m.actions:
            if action == ("share", "last"):
                self.share_command(self.rec.last(), "last")
            elif action[0] == "share_cmd":
                self.share_command(self.rec.get(action[1]), action[1])
            elif action[0] == "commands":
                self.list_commands()
            elif action[0] == "plan_cmd":
                self.plan_cmd(action[1])
            elif action[0] == "mark_line":
                self.mark_line()
            elif action[0] == "unmark":
                self.ctx_line = None
            elif action[0] == "share":
                self.share_context(action[1])
            elif action[0] == "mark":
                self.mark_here()
            elif action[0] == "focus_shell":
                self.shell.focus()
            elif action[0] == "panel":
                self.toggle_panel()
            elif action[0] == "tab":
                self.switch_tab(action[1])
            elif action[0] == "view":
                self.switch_view(action[1])
            elif action[0] == "audit_tab":
                if self.conv_dock:
                    self.ensure_audit_tab()
                    if self.conv_dock.tab("audit"):
                        self.conv_dock.select("audit")
                else:
                    self.m.note("there are no conversation tabs in this session", R)
            elif action[0] == "sandbox_tab":
                if self.conv_dock:
                    if action[1] or self.m.sandbox_runs:
                        self.ensure_sandbox_tab()
                    if self.conv_dock.tab("sandbox"):
                        self.conv_dock.mark("sandbox", "⏵" if action[1] else "")
            elif action[0] == "stop_shell":
                self.stop_shell()
            elif action[0] == "limit":
                self.stop_shell(limit=True, value=action[1])
            elif action[0] == "interrupt":
                if not self.child.interrupt():
                    self.m.note("hoplon couldn't be sent Ctrl-C", R)
            else:
                for f in self.m.features:
                    if action[0] in f.actions:
                        f.action(self, action)
        self.m.actions = []
        while True:
            try:
                ev = self.child.events.get_nowait()
            except queue.Empty:
                break
            if ev.get("type") == "_exit":
                self.m.exit(ev["code"], ev.get("err", ""))
            else:
                self.m.handle(ev)
                if ev.get("type") == "hello" and self.shell:
                    epn = (ev.get("endpoint") or {})
                    self.shell.title(f"hoplon · {epn.get('name', '?')}: {epn.get('model', '?')}")
                    self.lay_out((ev.get("profile") or {}).get("layout"))
                    if ev.get("runner") and not (ev["runner"] or {}).get("problem"):
                        self.ensure_sandbox_tab()
                    if "audit_log" in (ev.get("features") or []):
                        self.ensure_audit_tab()
        for msg in self.m.outbox:
            self.child.send(msg)
        self.m.outbox = []
        for role, msg in self.m.panes:
            if self.hub:
                self.hub.send(role, msg)
        self.m.panes = []
        if self.shell:
            self.m.recent = self.recent()
            ask = self.m.ask
            if ask and ask.get("kind") == "run" and "peek" not in ask:
                ask["peek"] = self.peek(ask)
        for card in (self.m.running_card(), self.m.shell_run):
            if card and card.shown_secs != card.elapsed():
                card.changed()                         # its elapsed time, once a second
        if self.shell and time.monotonic() - self.container_at >= 1:
            self.container_at = time.monotonic()
            self.m.shell_container = self.shell_container()
        if self.shell:
            status = self.m.tmux_status()
            if status != self.status:
                self.status = status
                self.shell.tmux("set", "-g", "@hoplon_sandbox", status)
            header = self.m.tmux_header()
            if header != self.header:
                self.header = header
                self.shell.tmux("set", "-g", "@hoplon_header", header)
            facts = self.m.session_facts()
            if facts != self.facts:
                self.facts = facts
                self.shell.tmux(*running.set_options(facts))
            title = self.m.shell_title()
            if title != self.shell_title:
                self.shell_title = title
                self.shell.tmux("set", "-p", "-t", self.shell.pane, "@hoplon_title", title)
        self.publish()


def arg_parser():
    """hoplon-tui's options, for parse_args and the generated reference (docs/gen.py)."""
    ap = argparse.ArgumentParser(
        prog="hoplon-tui", description="hoplon as a coding agent in tmux: the conversation, your shell below it and "
        "an info panel beside it. The model only proposes; you approve, and you run commands in your own shell.")
    ap.add_argument("-p", "--profile", help="profile (persona) name")
    ap.add_argument("-e", "--endpoint", help="endpoint name (overrides the profile's)")
    ap.add_argument("-S", "--session", help="the session to keep the conversation in, created or resumed "
                                            "(default: a new one with a made-up name, shown when you quit)")
    ap.add_argument("--no-save", action="store_true",
                    help="keep nothing of this conversation on disk: no session, nothing to resume "
                         "(\"save_sessions\": false in tui.json makes this the default)")
    ap.add_argument("-k", "--skill", action="append", default=[], help="use a blessed skill (repeatable)")
    ap.add_argument("--allow-session-endpoint-change", action="store_true",
                    help="allow sending saved context to a changed or unrecorded destination")
    ap.add_argument("--coding", action="store_true", help="let the model read and list files here without asking")
    ap.add_argument("--coding-anywhere", action="store_true",
                    help="--coding, also where it is normally refused; hoplon says what that exposes")
    ap.add_argument("-m", "--modules", action="store_true",
                    help="mount loaded environment module trees read-only in sandboxed runs and pass their search paths")
    ap.add_argument("--same-path", action="store_true",
                    help="mount the project at its own host path inside sandboxed runs instead of /work")
    ap.add_argument("--no-panel", action="store_true", help="start without the info panel (/panel shows it)")
    ap.add_argument("--files", action="store_true", help="start with the file tree shown (/files shows or hides it)")
    ap.add_argument("--list", action="store_true",
                    help="list the hoplon-tui sessions running on this host and how to attach to each; starts and "
                         "changes nothing (takes no other option)")
    ap.add_argument("--check", action="store_true", help=argparse.SUPPRESS)
    return ap


def parse_args(argv):
    ap = arg_parser()
    args = ap.parse_args(argv)
    if args.list:
        plain = vars(ap.parse_args([]))
        if any(v != plain[k] for k, v in vars(args).items() if k not in ("list", "check")):
            ap.error("--list only lists what is running: it takes no option that starts a conversation")
    if args.no_save and args.session:
        ap.error("--no-save and -S can't go together: -S keeps the conversation in that session")
    if args.session is not None and not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", args.session):
        ap.error("-S needs a session name: letters, digits, '.', '_' and '-', at most 80")
    return args


def hoplon_args(a):
    """The options hoplon itself gets; everything else is the TUI's."""
    out = []
    for flag, value in (("-p", a.profile), ("-e", a.endpoint), ("-S", a.session)):
        if value:
            out += [flag, value]
    for k in a.skill:
        out += ["-k", k]
    if a.allow_session_endpoint_change:
        out.append("--allow-session-endpoint-change")
    if a.coding_anywhere:
        out.append("--coding-anywhere")
    elif a.coding:
        out.append("--coding")
    if a.modules:
        out.append("--modules")
    if a.same_path:
        out.append("--same-path")
    return out


def sessions_dir(environ=None):
    """Where hoplon keeps saved sessions (its sessions/NAME.json)."""
    envs = os.environ if environ is None else environ
    base = envs.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "hoplon", "sessions")


def fresh_session(where, pick=None):
    """A session name nobody has used here yet: tui- and six letters or digits."""
    import secrets
    pick = pick or (lambda: "".join(secrets.choice("abcdefghijkmnpqrstuvwxyz23456789") for _ in range(6)))
    while True:
        name = "tui-" + pick()
        if not os.path.exists(os.path.join(where, name + ".json")):
            return name


def main(argv):
    args = parse_args(argv)
    if args.list:
        if args.check:                        # the launcher lists, before anything starts
            print("list=1")
            return 0
        return running.main(["list"])
    if args.check:
        save = not args.no_save and (args.session or tui_setting("save_sessions", True, bool))
        if save:                  # the conversation is kept in a session, so it can be resumed
            where = sessions_dir()
            if not args.session:
                args.session = fresh_session(where)
                print(f"new_session={args.session}")
            print(f"session={args.session}")
            print(f"session_file={os.path.join(where, args.session + '.json')}")
        return 0
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")
    child = Child(hoplon_args(args))
    try:
        chosen = ["files"] * args.files + ["panel"] * args.no_panel
        curses.wrapper(lambda scr: App(scr, child, Shell.from_env(), chosen).run())
    finally:
        child.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
