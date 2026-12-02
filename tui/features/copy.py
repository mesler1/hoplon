"""/copy and /plain: copy turns, code blocks, quotes, or card pieces without margins/wrapping, or open a plain view."""

import curses
import os
import tempfile

from . import Feature


def _line_count(text):
    n = text.rstrip("\n").count("\n") + 1 if text else 0
    return f"{n} line{'s' if n != 1 else ''}"


class Copy(Feature):
    name = "copy"
    commands = {
        "/copy": "[N]: copy your message and the reply to it, for the last turn or turn N (or right-click it)",
        "/plain": "[N|all]: open a turn (or all) as full-width plain text for selecting (w toggles wrapping)",
    }
    requests = {"copy": ("menu",)}
    actions = ("copy", "copy_text", "paste_block", "plain_view")

    def turn_text(self, m, turn):
        """Your message for a turn and the replies that followed it, as text to copy (escaped, as shown), or None."""
        core = self.core
        asked = [b for b in m.blocks if isinstance(b, core.UserMsg) and b.turn == turn and not b.queued]
        if not turn or not asked:
            return None
        said = core.clean(asked[0].text).strip("\n")
        parts = ["\n".join("> " + ln if ln else ">" for ln in said.split("\n"))]
        parts += [core.clean(b.text).strip("\n") for b in m.blocks
                  if isinstance(b, core.Reply) and b.turn == turn and b.text.strip()]
        return "\n\n".join(parts) + "\n"

    def plain_text(self, m, which):
        """Full-width plain text (no margins, no card borders, no wrapping) of turn N or 'all' turns, or None."""
        core = self.core
        turns = sorted({b.turn for b in m.blocks if isinstance(b, core.UserMsg) and not b.queued and b.turn})
        if not turns:
            return None
        if which == "all":
            pick = turns
        elif which in turns:
            pick = [which]
        else:
            return None
        sections = []
        for t in pick:
            parts = []
            for b in m.blocks:
                if b.turn != t:
                    continue
                if isinstance(b, core.UserMsg) and not b.queued:
                    parts.append(f"=== Turn {t} ===\n" + core.clean(b.text).strip("\n"))
                elif isinstance(b, core.Reply) and b.text.strip():
                    parts.append(core.clean(b.text).strip("\n"))
                elif isinstance(b, core.Card):
                    ev = b.ev
                    head = f"[{b.id}: {b.title()}]"
                    body = []
                    for key, _, _, raw in b.copy_pieces():
                        if key in ("command", "diff", "content", "output"):
                            body.append(core.clean(str(raw)).rstrip("\n"))
                    parts.append(head + ("\n" + "\n\n".join(body) if body else ""))
            if parts:
                sections.append("\n\n".join(parts))
        return ("\n\n".join(sections) + "\n") if sections else None

    def command(self, m, cmd, arg):
        if cmd == "/plain":
            if arg and arg != "all" and not arg.isdigit():
                m.note("usage: /plain, /plain N (a turn) or /plain all", self.core.R)
                return
            turns = [b.turn for b in m.blocks if isinstance(b, self.core.UserMsg) and not b.queued]
            which = "all" if arg == "all" else (int(arg) if arg else max(turns, default=0))
            text = self.plain_text(m, which)
            if text is None:
                m.note("nothing to show yet" if not arg or arg == "all" else f"turn {which} isn't on screen", self.core.R)
            else:
                m.actions.append(("plain_view", which, text))
            return
        if arg and not arg.isdigit():
            m.note("usage: /copy or /copy N (a turn)", self.core.R)
            return
        turns = [b.turn for b in m.blocks if isinstance(b, self.core.UserMsg) and not b.queued]
        turn = int(arg) if arg else max(turns, default=0)
        text = self.turn_text(m, turn)
        if text is None:
            m.note("nothing to copy yet" if not arg else f"turn {turn} isn't on screen", self.core.R)
        elif not m.shell:
            m.note("/copy needs tmux: start hoplon with hoplon-tui", self.core.R)
        else:
            m.actions.append(("copy", turn, text))

    def request(self, m, role, msg):
        core = self.core
        if "plain" in msg:
            w = msg["plain"]
            if w == "all" or type(w) is int:
                m.command(f"/plain {w}")
            return
        if type(msg.get("block")) is int and type(msg.get("piece")) is int:
            bi, pi = msg["block"], msg["piece"]
            if 0 <= bi < len(m.blocks) and isinstance(m.blocks[bi], core.Reply):
                pieces = m.blocks[bi].pieces()
                if 0 <= pi < len(pieces):
                    kind, text = pieces[pi]
                    if msg.get("paste"):
                        if m.shell and kind == "code":
                            m.actions.append(("paste_block", text))
                    elif m.shell:
                        label = "code block" if kind == "code" else "quoted block"
                        m.actions.append(("copy_text", label, text))
            return
        if isinstance(msg.get("card"), str) and isinstance(msg.get("piece"), str):
            card = m.cards.get(msg["card"])
            if card and m.shell:
                for key, _, _, text in card.copy_pieces():
                    if key == msg["piece"]:
                        m.actions.append(("copy_text", f"{card.id} {key}", text))
                        return
            return
        if type(msg.get("turn")) is int:
            m.command(f"/copy {msg['turn']}")

    def action(self, app, action):
        kind = action[0]
        if kind == "copy":
            app.shell.copy(action[2])
            n = action[2].count("\n")
            app.m.note(f"turn {action[1]} copied: your message and the reply, {n} lines (tmux buffer, and your "
                       "clipboard if the terminal allows it)")
        elif kind == "copy_text":
            _, label, text = action
            app.shell.copy(text)
            app.m.note(f"{label} copied: {_line_count(text)} (tmux buffer, and your clipboard if the terminal allows it)")
        elif kind == "paste_block":
            text = action[1]
            card = self.core.Card({"id": "code block", "kind": "command", "command": text,
                                   "reason": "code block from reply"})
            app.m.ask = {"kind": "run", "card": card, "command": text, "edited": False, "paste_only": True}
        elif kind == "plain_view":
            _, _, text = action
            where = app.state_dir or tempfile.mkdtemp(prefix="hoplon-tui-plain-")
            fd, path = tempfile.mkstemp(prefix="plain-", suffix=".txt", dir=where)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(text)
                curses.endwin()
                app.run_here(self.core.pager_argv(path), full=True)
            finally:
                os.unlink(path)
                if not app.state_dir:
                    os.rmdir(where)
                app.scr.refresh()

    def block_menu(self, m, block, tag):
        core = self.core
        if isinstance(block, core.Reply) and isinstance(tag, tuple) and len(tag) == 2:
            kind, pi = tag
            try:
                bi = m.blocks.index(block)
            except ValueError:
                return []
            if kind == "code":
                items = [("Copy code block", "b", "copy", "block", str(bi), str(pi))]
                if m.shell:
                    items.append(("Paste code block at shell prompt", "p", "copy", "paste", str(bi), str(pi)))
                return items
            if kind == "quote":
                return [("Copy quoted block", "b", "copy", "block", str(bi), str(pi))]
        if isinstance(block, core.Card):
            items = []
            for key, label, sc, _ in block.copy_pieces():
                items.append((label, sc, "copy", "card", block.id, key))
            return items
        return []

    def turn_menu(self, m, turn):
        out = []
        if self.turn_text(m, turn):
            out.append(("Copy this message and its reply", "c", "copy", str(turn)))
            out.append(("Plain view of this turn", "v", "copy", "plain", str(turn)))
        if self.plain_text(m, "all"):
            out.append(("Plain view of conversation", "V", "copy", "plain", "all"))
        return out


FEATURE = Copy
