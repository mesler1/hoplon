#!/usr/bin/env python3
"""An example panel: a todo list in ~/todo.txt (or $HOPLON_TODO_DIR/todo.txt), one item per line.

Keys: ↑↓ choose · a add · d done (removes it) · i insert it in the input box · q close.
Unlocked (/panel todo unlock), the model can read the list (list) and add to it (add, which asks you each time).
"""

import os
import sys

import panelkit as pk

FILE = os.path.join(os.environ.get("HOPLON_TODO_DIR") or os.path.expanduser("~"), "todo.txt")


class Todo(pk.Panel):
    def __init__(self):
        super().__init__()
        self.items = pk.List()
        self.hint = "↑↓ choose · a add · d done · i insert · q close"
        self.load()

    def load(self):
        try:
            with open(FILE, encoding="utf-8") as f:
                self.items.set(ln.rstrip("\n") for ln in f if ln.strip())
        except FileNotFoundError:
            self.items.set([])
        self.context("\n".join(self.items.items) or "(the list is empty)")

    def save(self):
        with open(FILE, "w", encoding="utf-8") as f:
            f.writelines(x + "\n" for x in self.items.items)
        self.load()

    def lines(self, w):
        out = [[("Todo", pk.ACCENT), (f"  {len(self.items.items)} in {FILE}", pk.QUIET)], ""]
        for _, item, chosen in self.items.rows(self.height - len(out)):
            out.append([(("› " if chosen else "  ") + item, "chosen" if chosen else "")])
        return out

    def key(self, k):
        if self.items.key(k):
            return True
        if k == "a":
            text = self.ask("add: ")
            if text:
                self.items.items.append(text)
                self.save()
        elif k == "d" and self.items.chosen() is not None:
            del self.items.items[self.items.sel]
            self.save()
        elif k == "i" and self.items.chosen() is not None:
            self.insert(self.items.chosen())
        return k not in ("q", "Q")

    def add(self, args):
        text = " ".join(str(args.get("text", "")).split())
        if not text:
            raise ValueError("add needs 'text'")
        self.items.items.append(text)
        self.save()
        return f"added: {text}"


if __name__ == "__main__":
    p = Todo()
    p.offer("list", "The user's todo list, one item per line.", lambda args: "\n".join(p.items.items) or "(empty)")
    p.offer("add", "Add one item to the user's todo list.", p.add,
            {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}, changes=True)
    sys.exit(pk.run(p))
