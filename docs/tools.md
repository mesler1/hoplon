# Tool sets

A tool set is a directory with a `tools.json` (and, for hoplon-tui, optionally a pane program). It defines
**tools**: narrow, shell-free programs with named inputs, such as `squeue -h -u {user}`. They are never
code loaded into hoplon: hoplon runs each one as a separate program, with exactly the inputs you allowed. You
bless the whole directory once, like a skill (`hoplon --bless tools/slurm` shows every tool, what each
input may be, which program it would run, with the read tools and the write tools listed apart), and hoplon
refuses it again if any file in it changes. Then `--tools slurm`, `default_tools`, a profile's `tools`, or a `tool_set`
message from a wrapper turns it on.

Everything the model can call is a tool: the built-in ones (`read_file`, `run_in_sandbox`), a tool set's tools,
and an unlocked panel's functions ([panels](panels.md)). Skills are not tools: they are written guidance.

The model calls each tool of an enabled set as `slurm__queue_user` (set, two underscores, tool). Every tool says what it does:
`"access": "read"` (it only looks) runs without asking if it also uses no network (below), like an automatic read in coding mode: you see what ran
and its output, and the audit log records it. `read` is what the set says, not something hoplon can check: it
controls which program runs with which arguments, not what that program does. Bless a set only when you know
its read tools really only look (`squeue` does; a script you haven't read might not). `"access": "write"` (it changes something) asks every time, like a
write, unless you let it run without asking: after you accept a set, blessing asks you about each write
tool (and each one that uses the network or runs as another user), and the answer is kept with the blessing (`auto`), so a changed set asks again. Every run is logged as
`tool_run` either way, with `set`, `tool`, `source` (where the set was found, as listings show it), `dir` (its full
path) and `by` (`model` or `user`). You (a hoplon-tui pane, through the `run` message)
can run the same tools with the same checks and limits, and one that would ask the model asks you the same way, on a
card, before it runs. You decided once, at blessing time, exactly these
programs with exactly these inputs.

## Where a set comes from

hoplon looks for tool sets in `~/.config/hoplon/tools/`, then in each directory of config.json's `tool_dirs`,
then in hoplon's own shipped `tools/` directory, and finally in `.hoplon/tools/` in the current project (the
working directory, then its git repository root). The first set of a name it finds is the one used; a set of the
same name further along is hidden by it, so a project's copy never takes the place of yours or a shipped one.
Skills (hoplon's `skills/`, then `.hoplon/skills/`) and panels (hoplon's `panels/`, then `.hoplon/panels/`) follow
the same order. Profiles aren't looked for in a project; hoplon's `profiles/` is searched after yours. Project and
shipped copies require blessing with `hoplon --bless` before they can be used. When you bless one of a project's,
the screen says it comes from the project, and, if its name is taken by one that wins, that renaming its folder
(and the name in its `tools.json` or `panel.json`) makes it available.
Listings say where each set was found, short, with your home as `~`: `from ~/.config/hoplon/tools/slurm`, or
`from hoplon/tools/slurm` for the copy shipped with hoplon. A hidden copy is named on that line too: `; ~/more/slurm
has a set of this name too, hidden`. To use the other copy, rename one of them.

Every call on screen names the tool and where it comes from: `slurm › queue (tool set)` for a tool set's tool,
`todo › add (panel)` for a panel's function, `read_file (built-in)` for hoplon's own, and `command (open)` for a
command the model only proposes. In hoplon-tui that is the card's title and the `↳` line of one that ran without
asking; a tool set's or panel's card has a `from SOURCE` line below it. The REPL shows the same.

Every tool also says where it connects over the network: `"network": "none"`, a list of destinations
(`["the Slurm controller, slurmctld"]`, `["db.example.org:5432"]`), or `"any"`. There is no default. A read
tool that uses the network asks every time, as a write does, because what it sends leaves this machine
directly, not through the endpoint you blessed; blessing lists it under NETWORK with its destinations, and
you can let it run without asking there. Like `read`, the declaration is the set's word: hoplon shows it and
asks, but doesn't stop the program connecting elsewhere. A tool with a `host` parameter can't say `"none"`,
and a list must include every host the parameter allows.

```json
{"name": "slurm", "description": "Slurm cluster status", "search": ["/usr/bin", "/opt/slurm/bin"], "env": ["SLURM_CONF"],
 "tools": {"queue_user": {"describe": "jobs of one user", "argv": ["squeue", "-h", "-u", "{user}"],
   "params": {"user": {"pattern": "^[a-z_][a-z0-9_-]{0,31}$"}}, "access": "read", "network": ["the Slurm controller, slurmctld"], "min_interval": 5, "cache": 15},
  "job_log": {"describe": "the end of a job's log", "argv": ["tail", "-n", "200", "{file}"], "access": "read",
   "network": "none", "params": {"file": {"path": {"under": ["~/jobs"]}}}}}}
```

- `name` is the directory's name (`a-z`, digits, `-`); tools are `a-z`, digits, `_`. Unknown fields anywhere
  refuse the set. `pane` (optional) names a file in the directory for hoplon-tui; hoplon only reports it.
- `argv`: a program name without `/` (found only in `search`, default `/usr/local/bin`, `/usr/bin`, `/bin`;
  your `PATH` is never used) or an absolute path, then arguments. `{param}` may be a whole argument or part of
  one (`--user={user}`); every placeholder needs a declared param and every param must be used. `{{` and `}}`
  are literal braces. A value never splits into several arguments and is never seen by a shell.
- `params` (all required), each one of these types, and optionally `describe`. Prefer the first ones:
  - `path`: `{"under": [directories], "files": [exact files], "new": false}`, absolute paths or ones starting
    with `~/`, at least one of `under` and `files`. hoplon resolves `..` and symlinks first (a relative value is
    taken from hoplon's working directory), checks the real location, and passes that resolved absolute path to
    the program. Inside `under`, hidden and secret-looking names (`.ssh`, `id_rsa`, `*.key` and the like) are
    refused, as with the file tools, unless `files` lists them. The path must exist, unless `new` is true (only
    for `write` tools, and only inside `under`, in a directory that exists).
  - `host`: a list of host names; the value must be one of them.
  - `int`: `[min, max]`, a whole number from 0 up.
  - `enum`: a list of values.
  - `pattern`: a regular expression the whole value must match, as the last resort. Backreferences and repeated groups
    that hold a repetition, `?` or `|` are not accepted, and a value not matched within 2 seconds is refused; one that matches the empty
    string, or a value starting with `-`, is refused.

  A value that doesn't fit is refused, never cleaned. At most 256 characters, one line, and never starting with
  `-`, whatever the type. One gap is left with paths: the program opens the file after hoplon checks it, so a
  symlink swapped in between can still get past the check. Only the sandbox closes that completely.
- Per tool: `access` (required: `read` or `write`), `network` (required: `"none"`, a list of at most 16
  destinations of at most 100 characters each, or `"any"`), `timeout` (seconds, 15, at most 120: at the limit the
  program's process group gets TERM, then KILL 2 seconds later, and the result says `timed out after N s`; this is
  the tool's own limit, and config.json's `live_timeout` doesn't apply), `max_output` (bytes,
  65536, at most 1 MiB; more is dropped and the program is killed), `min_interval` (seconds, 2: a call of the
  same tool sooner than this after its last real run is refused with "rate limited"), `cache` (seconds, 0:
  the same tool with the same values returns its last result, marked cached). hoplon also allows 30 real
  runs a minute across all tool sets. A tool runs with no input, so one that waits for it ends instead, and
  a process it leaves behind holding its output can't keep the run going: output is read for at most 2 seconds
  after the program ends. hoplon-tui's `/stop` stops the model's run of one; a run you start yourself ends at its
  `timeout`.
- `usage` (optional): a short section the model gets with the tool every time, as a list of lines (or
  one string): what each argument means, the gotchas, what the output looks like. At most 20 lines and 1200
  characters, with no control or hidden characters. It is in `tools.json`, so the blessing covers it, and the
  blessing screen shows it. Broader know-how (reading job states, choosing between tools) belongs in a
  skill, so it isn't sent with every request.
- `env`: names of environment variables passed on. The program otherwise gets only `PATH` (the `search`
  directories), `LANG=C.UTF-8`, `HOME`, `USER` and `LOGNAME`. `PATH` and `LD_*` can't be listed.
- The program must be a regular executable file, and neither it nor its directory may be writable by group or
  others or owned by another user than you or root. Nor may any directory above it, up to `/`, except that a
  sticky one such as `/tmp` may be writable, since nobody else can rename what is yours in it. hoplon records which file it found at start and refuses to
  run it if it changed ("restart hoplon"). Before each run it also checks the set's own files (a script the
  `argv` names, say) against what was blessed: if one changed since the set was turned on, the tool doesn't run
  until you bless the set again and turn it back on.

### Tools that run as root

A tool can run as root (or another user) through `sudo`, `doas` or `run0`. This is how the model checks or
restarts a service on a remote host without a root shell: you allow exactly that command, and nothing else.

```json
  "restart": {"describe": "restart one web service", "access": "write", "network": "none",
              "argv": ["sudo", "-n", "/usr/bin/systemctl", "restart", "{unit}"],
              "params": {"unit": {"enum": ["nginx", "php-fpm"]}}}
```

- It asks every time, even with `"access": "read"`, and the blessing screen lists it apart, under AS ANOTHER
  USER. When you bless the set you can let it run without asking, as with a write tool.
- Every approval says it runs AS ROOT (or as the user `-u` names), in the REPL and on hoplon-tui's card. A
  hoplon-tui pane never runs it.
- It must never ask for a password, since tools run with no terminal: `sudo` and `doas` need `-n`,
  `run0` needs `--no-ask-password`. Besides that, only `-u USER` (or `--user`) and sudo's `-H` are accepted, so
  nothing can start a shell (`-s`, `-i`), edit files (`-e`) or keep your environment (`-E`). The user may be a
  placeholder. `pkexec`, `su` and `sudoedit` are refused.
- The program it runs comes next, as an absolute path to the file itself (not a link), so it matches a rule
  exactly. hoplon checks both `sudo` and that program like any other, and refuses a run if either changed since
  it started; your rule decides what `sudo` will run.
- The host needs a rule that allows exactly that command without a password, for example in
  `/etc/sudoers.d/hoplon` (edit it with `visudo -f`):

  ```
  alice ALL=(root) NOPASSWD: /usr/bin/systemctl restart nginx, /usr/bin/systemctl restart php-fpm
  ```

  Write one line per command and value, without wildcards: a `*` in a sudoers rule matches spaces too, so it
  allows far more than it looks like it does.

A set may also have a `GUIDE.md` (at most 6000 characters of plain text): when to use which tool, what to
ask the user first, how to read the output. Whenever the set is on, it goes into the model's instructions, under
"# Tool set: NAME", so the tools never arrive without it, and the blessing screen shows it in full. Keep
know-how that isn't about these tools in a skill. A skill can never turn tools on: a skill is only text,
and a profile (or you) chooses what is on. The `hoplon-tools` skill helps you write a set and its guide; it
writes the files and stops, and blessing them stays your step.

A tool's output is redacted for your endpoint key and common secret patterns, cut like
sandbox output, and escaped wherever it is shown. Shipped examples include `tools/slurm/` (`sinfo`, `squeue`,
`scontrol show`, `sacct`), `tools/man/` (`man -k`, `man -f`, `man [section] page`), `tools/git/` (`status`,
`branches`, `log`, `diff`, `show`), `tools/systemd/` (`systemctl`, `journalctl`), `tools/account/` (`id`, `df` for your home,
`quota`, for your own account only), `tools/lustre/` (`findmnt`, `lfs df`, `lfs quota` for you) and `tools/clock/` (`date`), all read-only; you can
write your own. Over JSON, see the
`tool_sets`, `tool_set` and `run` messages in the [JSON protocol](json-protocol.md).

## Which route the model takes

Whenever someone can approve what runs (not in a work session), each tool the model is offered ends its
description with a cost, worked out from what hoplon already knows of it, not from a field the set fills in:

| Cost | Tools |
| --- | --- |
| 0 | `read_file`, `list_dir`, `search_files`; an offline `run_in_sandbox`; a tool set's `read` tool that runs without asking (as you, no network, or one you let run when blessing); a panel's `context`, and a function that doesn't change anything |
| 1 | `write_file`, `edit_file`, `delete_file`; `run_in_sandbox` with the network on; any other tool set's tool (a write, or one that uses the network or runs as another user and asks); a panel's function that changes something; any other tool a wrapper registers |
| 2 | `propose_command`: an open command, which you run live, outside any sandbox |

A description then ends, for example, `... read-only; connects to the Slurm controller, slurmctld; the user
is asked first) [cost 1]`. The system prompt says what the numbers mean in a few lines, and that the model
should use the cheapest route that can do the job: first a tool set's read-only tools, then a panel's context,
then its functions (naming only those that are on), and `propose_command` only for what no tool covers, saying
so. If the cost-0 route isn't getting anywhere after a few tries, it should stop and ask you, saying what it
tried. With a set on, it is also told which programs each set's tools run (`slurm: sinfo, squeue, scontrol,
sacct`, from each tool's fixed `argv`; a tool run through `sudo` counts as the program it runs).

So you can tell when the model chose a command over a tool you have, a command card whose program an enabled
set covers says so, under the command, in hoplon-tui and the REPL:

```
$ squeue -u alice
the slurm tool set has squeue: slurm › queue, slurm › queue_user, slurm › queue_partition
```

hoplon finds the programs a command runs by a best guess at the shell (the first word of each part of a
pipeline or list, past `sudo`, `env`, `watch`, `timeout` and the like). It is only a note: the command runs
exactly as before when you run it, and a set that is off adds none.

## Writing a tool set

A few narrow tools beat one wide one. Write a tool for each common case, with its options fixed in `argv`
(`queue_user` and `queue_partition`, not `squeue` with free arguments), so each one is easy to bless, and a
read tool that runs without asking is the route the model takes first. Choose the output for the model, not
for a person: dense and complete (one line per item, fixed fields with a separator such as `|`, no headers,
colour or padding), and not so much that it crowds the context (filter, limit lines or a time window, and set
`max_output`). `tools/slurm/` is written this way. The `hoplon-tools` skill follows the same rules.

## Tool sets in hoplon-tui

`/tools` lists the tool sets hoplon found, each with where it was found, any copy it hides, and each of its tools:
`read-only` or `changes something`, as whom, whether it uses the network, and whether it asks. `/tools NAME on|off`
switches one, and `/help` and the info panel list the enabled ones' tools, with their source (the info panel marks
the tools that ask with `(asks)`). `hoplon --list-tools` and the REPL's `:tool_sets` show the same. A set's `pane` is a program in its directory (blessed with the rest of it)
that hoplon-tui starts with `/tools NAME pane`, in a tmux pane of its own, as a tab in the right column beside
the info panel (see "The right column" in [hoplon-tui.md](hoplon-tui.md)); the same command takes it out of the
column and brings it back. A `.py` pane runs with hoplon-tui's Python, with `tui/` on `PYTHONPATH` so it can use
`ipc.Client`; any other is run as a program. (The commands you ran in the shell pane are listed by `/history`.)

A pane never runs inside the conversation pane, and it never reaches hoplon. It connects to hoplon-tui's private
socket in the role `tools:NAME`, and may only send `run` (one of its own set's **read-only** tools, by
`tool` and `params`, with its own `id`; hoplon runs it with the usual checks, cache and rate limits, and the
`ran` answer comes back to that pane alone. One that uses the network asks, unless you let it run without asking
when blessing: its card shows in the conversation pane, and it runs only if you accept), `insert` (text for the input box) and `attach` (`text` and a
`label`, which open in your editor first, like shell context). A set that is off gets `{"type": "refused"}`.

**The Slurm console** (`tools/slurm/slurm.py`, `/tools slurm pane`) shows nodes by state (down and drained
ones in red, with their reasons; the healthy ones only as counts), partitions, how many jobs are in each state,
and your own jobs. ↑↓ choose a node or job, Enter or a click shows its details (`scontrol show`), `i` puts its
name in the input box, `a` attaches what is shown (after you review it), `/` filters (and shows the healthy nodes
that match), `r` refreshes (hoplon's cache and `min_interval` still apply) and Esc goes back. Its reads use the network, so
each asks on a card in the conversation pane (three when it opens), unless you let those tools run without asking
when blessing the set.
