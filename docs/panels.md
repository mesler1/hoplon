# Panels

A panel is a program of your own that hoplon-tui runs as a tab in the right column, beside the conversation: a todo
list, a view of your jobs, a dashboard of whatever you watch while you work. It draws itself, in a tmux pane of its
own. You always have full use of it there. The model reaches it only while you unlock it, and then only what it offers.

## Where panels live

Each panel is a directory under `~/.config/hoplon/panels/` (`$XDG_CONFIG_HOME/hoplon/panels/`), hoplon's own `panels/`,
or the project's `.hoplon/panels/` (searched in that order, and the first of a name is the one used), named for the panel:
a lowercase letter, then up to 30 lowercase letters, digits or `-`. It holds a `panel.json` and the program:

```json
{
  "name": "todo",
  "description": "A todo list in todo.txt: the model may read it and, asking you each time, add to it",
  "program": "todo.py"
}
```

`name` is optional and must be the directory's name (and not `install`); `program` must be a file in the directory. A `.py` program runs
with the Python that runs hoplon-tui; any other must be executable. The repository has examples in `panels/todo/` and `panels/slurm/`.

A panel runs as you, outside the sandbox, so hoplon-tui opens only a blessed one. Blessing covers the whole directory,
like a skill: any change to any file in it means blessing it again.

In hoplon-tui, `/panel install DIR` does both: it copies the directory into `~/.config/hoplon/panels/NAME/`
(replacing an older copy, and leaving out `__pycache__` and `.git`), then opens `hoplon --bless` on the copy in a popup,
where hoplon offers every file in the pager, then asks whether to bless it. At a terminal:

```sh
cp -r panels/todo ~/.config/hoplon/panels/
hoplon --bless ~/.config/hoplon/panels/todo
```

The model can help you write a panel: switch on the `hoplon-panel` skill (in `skills/`) and describe what you want.
It writes the files in your working directory through the usual proposals; it can't install or bless them, so
`/panel install ./NAME` is always your own step. After any change, install it again: the old blessing no longer covers
it.

## Commands

| Command | What it does |
|---|---|
| `/panels` | Every panel hoplon found: whether it is blessed, and closed, locked or unlocked, and where it is (`from ~/.config/hoplon/panels/todo`). An open one lists its functions, read-only or asking. |
| `/panel NAME` | Opens the panel as a tab, or goes to it if it is open. |
| `/panel NAME close` | Ends the panel. |
| `/panel install DIR` | Copies a panel into place and opens `hoplon --bless` on it in a popup. |
| `/panel NAME unlock` | Lets the model read what the panel offers and call its functions. |
| `/panel NAME lock` | Takes that back. |
| `/panel` | As before: shows or hides the right column. |

A profile's `"layout"` can also list `"panels": ["todo", ...]` to open blessed panels (locked) when hoplon-tui starts
(see [Endpoints and profiles](endpoints-and-profiles.md)).

## The lock

The lock is for the model only. Every panel opens locked, and while it is locked nothing of it reaches the model.
The tab strip, tab menu, info panel and the panel's own border and bottom bar show its lock state (`🔒` locked,
`🔓` unlocked).

Unlocked, what the panel offers becomes tools the model can call:

- `panel_NAME_context` reads the text the panel offers to be read (`context()` below).
- `panel_NAME_FUNCTION` calls one of the functions it offered. A read-only one is answered at once. Any other asks you
  on its card each time, as a write does; a panel that doesn't say which kind a function is counts as changing.

The context and the read-only functions cost 0 in what the model is told, and the others 1, so it reads a panel's
context, then its functions, before proposing a command (see "Which route the model takes" in [tools.md](tools.md)).

Each call's card names the panel and its function, `todo › add (panel)`, with a `from SOURCE` line saying where the
panel is. The info panel shows the same for each open panel, with its functions (`(asks)` on the ones that ask).

Locking or closing the panel takes the tools back. hoplon fences and masks secrets in each answer and caps it before the model
gets it, and logs each answer in the audit log (`external_result`, with `origin`, `panel`, `function` and `source`). hoplon can't check that a "read-only" function
changes nothing: that is the panel's word, and you blessed it. While hoplon's audit log can't be written, the context and
the read-only functions ask on their card too.

## Writing one

`tui/panelkit.py` does what every panel needs: drawing in hoplon-tui's colours, the keys and the mouse, a one-line
question at the bottom, a list you move through, and the socket. hoplon-tui puts it on the panel's `PYTHONPATH`.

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
| `offer(name, description, handler, parameters=None, changes=False)` | Offers a function. `handler(args)` returns the answer as a string; an exception is the answer, as an error. `parameters` is a JSON schema. `changes=True` makes the model's call ask you. |
| `context(text)` | What the model may read while the panel is unlocked. |
| `insert(text)` | Puts text in the input box, where you see it before anything is sent. |
| `attach(label, text)` | Offers text for your next message; it opens in your editor first. |
| `ask(prompt)` | A line you type at the bottom of the panel. |
| `self.unlocked` | `True` while unlocked for the model, `False` when locked (shown on the bottom bar automatically). |
| `List(items)` | A list for the arrow keys: `key(k)`, `chosen()`, `rows(h)`. |
| `QUIET`, `ACCENT`, `WAITING`, `GOOD`, `RISK`, `"chosen"` | Styles. |
| `clean`, `fit`, `width` | Strip control characters; cut to a width in cells; the width of text. |

What a panel draws is cleaned of control characters and cut to the pane's width, but what it shows is its own
business: escaping anything else (such as markup of its own) is the panel's job.

Over hoplon-tui's socket a panel connects as `panel:NAME`. It may only say what it offers (`functions`, `context`),
answer a call (`result`), put text in the input box (`insert`) and offer text for a message (`attach`). It can't
answer a question or approve anything. panelkit sends these for you.
