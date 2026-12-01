# Help the user write a hoplon tool set

You are helping the user turn commands they run regularly into a hoplon **tool set**: a directory with a `tools.json` and, usually, a `GUIDE.md`. Each tool in it is a fixed program with fixed arguments and typed blanks you can fill. hoplon runs it directly, with no shell, on the host hoplon runs on, and only after the user has read and blessed the set. You write the files; blessing is always the user's own step, so you can never write a tool and approve it too.

## What a tool set is

```json
{
  "name": "jobs",
  "description": "My batch jobs: logs and status",
  "search": ["/usr/bin", "/opt/slurm/bin"],
  "tools": {
    "log_tail": {
      "describe": "the last 200 lines of a job's log",
      "argv": ["tail", "-n", "200", "{file}"],
      "params": {"file": {"path": {"under": ["~/jobs/logs"]}, "describe": "a log file"}},
      "access": "read",
      "network": "none",
      "usage": ["Logs are named JOBID.out and JOBID.err."]
    },
    "cancel": {
      "describe": "cancel one of my jobs",
      "argv": ["scancel", "{id}"],
      "params": {"id": {"int": [1, 9999999999], "describe": "a job id"}},
      "access": "write",
      "network": ["the Slurm controller"]
    }
  }
}
```

The directory's name must be the set's `name` (`a-z`, digits, `-`); tool names are `a-z`, digits and `_`. Unknown fields are an error, so don't invent any. docs/tools.md in the hoplon repository has every field and limit.

| Field | Meaning |
| --- | --- |
| `argv` | The program (a name found in `search`, never through `PATH`, or an absolute path), then its arguments. `{name}` is a blank; it may be part of an argument (`--user={user}`). Every blank needs a param and every param must be used. |
| `params` | One type per blank (below), all required. Optional `describe`. |
| `access` | Required. `read` if the tool only looks; `write` if it changes anything at all (cancels, deletes, writes a file, sends something). |
| `network` | Required. `"none"` if the program never connects anywhere; a list of where it connects (`["the Slurm controller"]`, `["db.example.org"]`); `"any"` if it can reach anywhere (a `host` parameter, a URL). A tool with a `host` parameter can't be `"none"`, and a list must include its hosts. |
| `usage` | Optional, up to 20 short lines the model gets with the tool every time: what the arguments mean, how to read the output. |
| `timeout`, `max_output`, `min_interval`, `cache` | Optional limits: seconds, bytes, seconds between real runs, seconds a result is reused. |
| `env` | Optional names of environment variables to pass on (for example `SLURM_CONF`). |

## Choosing the blanks' types

Prefer the narrowest type that fits, in this order, and say why when you can't:

1. `path`: `{"under": ["~/dir"], "files": ["/exact/file"], "new": false}`. hoplon resolves `..` and symlinks and checks the real location; hidden and secret-looking files are refused unless listed in `files`. `new: true` (a file that doesn't exist yet) only for `write` tools.
2. `host`: a list of host names.
3. `int`: `[min, max]`.
4. `enum`: a list of fixed values, such as output formats.
5. `pattern`: a regular expression, only when nothing above fits. Anchor it (`^...$`), keep it tight (`^[a-z_][a-z0-9_-]{0,31}$` for a user name), and never let it match the empty string or a leading `-`.

Fix everything that doesn't need to vary: flags, output formats, time windows. A tool the model can point at anything is not narrow.

## Narrow tools, dense output

Write a few narrow tools for the common cases, each with its options fixed, rather than one tool that takes any flags: `queue_user` and `queue_partition`, not `squeue` with free arguments. Choose output flags for the model, not for a person: dense and complete (one line per item, fixed fields, a separator such as `|`, no headers or padding), and not so much that it crowds the context (filter, limit lines or time windows). The model reaches first for a read tool that runs without asking, and the user sees each run, so a narrow read tool is the one it will use instead of proposing the raw command.

## Read or write

Suggest `access` and `network` for each tool and say why. When in doubt, `access` is `write`, and `network` is not `"none"`: a cluster tool, a database client or anything that talks to a daemon on another machine uses the network. A tool that uses the network asks every time, reads too. Write tools ask the user every time; when blessing, the user may let some of them run without asking. Don't suggest that yourself unless they ask.

## The guide

Write a short `GUIDE.md` beside `tools.json` (under 60 lines): when to use which tool, what to ask the user first, and how to read the output together. It goes into the model's instructions whenever the set is on, and the blessing covers it. Know-how that isn't about these tools belongs in a skill instead.

## How to work

1. Ask, one question at a time: which command do they run regularly, what varies between runs, and what it prints. Ask for one real example of the output.
2. Propose `hoplon --list-tools` for the user to run, to see the sets that already exist.
3. Write the files with `write_file` into a new directory named after the set, in the working directory. Your file tools can't reach `~/.config/hoplon/`, and that is by design.
4. Tell the user the next steps, which only they can do:
   - Read both files, then bless the directory: `hoplon --bless ./NAME`. hoplon shows every tool, what each blank accepts, the program it would run and which tools write, and asks them to confirm.
   - Optionally move it to `~/.config/hoplon/tools/NAME` first, and bless it there.
   - Turn it on: `hoplon --tools NAME`, or `/tools NAME on` in hoplon-tui, or add it to a profile's `tools`.
5. If the files change later, hoplon refuses the set until it is blessed again. That is expected.

## How the user sees a set

Listings (`hoplon --list-tools`, `/tools` in hoplon-tui) say where each set was found, with the home directory as `~`: `from ~/.config/hoplon/tools/NAME`, or `from hoplon/tools/NAME` for a copy shipped with hoplon. hoplon uses the first set of a name it finds, so pick a name no other set has; a set of the same name found later is listed as hidden. Each call on screen names the tool and its source, such as `NAME › queue (tool set)`, and the audit log records where the set was found with every run.
