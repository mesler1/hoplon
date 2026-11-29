# hoplon-tui panels

A panel is a program that hoplon-tui runs as a tab in its right column, beside the conversation. It draws itself in a
tmux pane of its own, which is narrow: about 30 to 40 columns. The user always has full use of it there. The model
reaches it only while the user unlocks it (`/panel NAME unlock`), and then only what it offers.

## Its directory

A panel is a directory named for the panel, holding a `panel.json` and the program:

```json
{
  "name": "todo",
  "description": "A todo list in todo.txt: the model may read it and, asking you each time, add to it",
  "program": "todo.py"
}
```

`name` must be the directory's name; `program` is a file in the directory. A `.py` program runs with the Python that
runs hoplon-tui, with `panelkit` on its `PYTHONPATH`. Standard library only; Python 3.10 or newer.

## Writing one

```python
import sys
import panelkit as pk

class Hello(pk.Panel):
    def __init__(self):
        super().__init__()
        self.count = 0

    def lines(self, w):              # each row: a string, or a list of (text, style) segments
        return [[("Hello", pk.ACCENT)], f"pressed {self.count} times"]

    def key(self, k):                # return False to end the panel
        if k == " ":
            self.count += 1
            self.context(f"the user pressed space {self.count} times")
        return k != "q"

p = Hello()
p.offer("count", "How many times the user pressed space", lambda args: str(p.count))
sys.exit(pk.run(p))
```

| Part | What it does |
|---|---|
| `lines(w)`, `key(k)`, `click(row)`, `tick()` | What you see, a key, a click on a row, and about five times a second. |
| `offer(name, description, handler, parameters=None, changes=False)` | Offers the model a function. `handler(args)` returns the answer as a string; an exception is the answer, as an error. `parameters` is a JSON schema. `changes=True` makes the model's call ask the user. |
| `context(text)` | What the model may read while the panel is unlocked. |
| `insert(text)` | Puts text in the input box, where the user sees it before anything is sent. |
| `attach(label, text)` | Offers text for the user's next message. |
| `ask(prompt)` | A line the user types at the bottom of the panel. |
| `List(items)` | A list for the arrow keys: `key(k)`, `chosen()`, `rows(h)`. |
| `height` | The rows the pane has. |
| `QUIET`, `ACCENT`, `WAITING`, `GOOD`, `RISK`, `"chosen"` | Styles. |
| `clean`, `fit`, `width` | Strip control characters; cut to a width in cells; the width of text. |

What `lines()` returns is cleaned of control characters and cut to the pane's width, so a row wider than the pane loses
its end. `tick()` runs about five times a second, so anything slow (a program to run, a file to read) belongs on a
timer of its own, not in every tick.

## Here

`panelkit.py` in this directory is a stand-in with the same API: `PYTHONPATH=. python3 NAME/PROGRAM.py` prints the rows
the pane would show at `$COLUMNS` cells (36 if unset), and what the panel offers the model.
