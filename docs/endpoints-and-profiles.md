# Endpoints and profiles

An **endpoint** says where prompts go: URL, model, key source, context size. It is the
security-relevant file, because it decides where your prompts, files and key are sent.
`hoplon --new-endpoint` asks for these, lists the server's models if you let it (that request goes
to the address you typed, with your key, before anything is blessed, so it asks first), writes the file
with private permissions and tells you to bless it; it never blesses it for you.

A **profile** is a persona. It can name an endpoint and add standing instructions for the
model, default skills, sampling settings and coding mode:

```json
{
  "name": "coder",
  "description": "Careful senior engineer: small diffs, tests first",
  "endpoint": "work-llm",
  "persona": "You are a careful senior software engineer pairing with the user. ...",
  "skills": ["bash"],
  "coding": true
}
```

- `"model"` in a profile picks the model: one of the endpoint's aliases (below) or a name the server
  lists. A model the endpoint doesn't have refuses the session; there is no fallback.
- `-p NAME` picks a profile and `-e NAME` picks an endpoint. `-e` overrides the profile's endpoint, and
  `hoplon -e NAME` works with no profile at all. A profile without an endpoint (like the bundled
  `coder`) uses `-e` or `default_endpoint`.
- The persona text is sent after hoplon's own rules and can't change them: the model still only proposes.
- `skills` replaces `default_skills` from `config.json`. Leave it out to keep the defaults; `[]` means
  none. `-k` always adds more.
- A profile's `params` override the endpoint's. Put the model maker's recommended sampling settings in
  the endpoint, and only change them in a profile for a reason.
- `"coding": true` turns coding mode on, as `--coding` does. A project directory under your home is
  fine. It is refused in `~` itself, `/`, hoplon's config and state directories (and any directory holding them, such as `~/.local`) and credential directories such as
  `~/.ssh`, where hoplon prints a notice and leaves it off. Only you can override that, with
  `--coding-anywhere` on the command line. The REPL banner and the JSON `hello` event say where coding
  mode came from.
- `"edits": "approved-files"` (default `"ask"`): once you approve an edit or write to a file, further
  edits and writes to that same file apply without asking, for the rest of the session (a delete still
  asks). They are
  still shown with their diff, logged, and bound to the file as it was. New files, hidden files (a
  name starting with `.`, or one the sandbox hides as a secret, such as `id_rsa` or `*.key`),
  anything that looks like a secret, and a whole replacement of a file that can't be diffed always
  ask; declining an edit to a file takes it out of the set. `:edits` (or `/edits` in hoplon-tui)
  shows the files, `:edits reset` forgets them, and `:edits ask|approved-files` switches for this
  session. The set is never saved, so a resumed session starts empty. Blessing flags the field.
- `"read_only"`: files the model may not change in any project, as `.gitignore` lines, such as
  `["*.h5", "data/raw/"]`. They add to the project's own list, `.hoplon/read-only` (same patterns).
  A `!` line in the project's file exempts only that file's own patterns: it never lifts a file this
  list covers, so a cloned project can't turn your list off. The model's edits and
  writes to a listed file are refused without asking (it is told why), sandboxed runs see them
  read-only, and a work session that changed one isn't merged. The list file itself is always
  read-only to the model. `:readonly` (or `/readonly` in hoplon-tui) shows the patterns and where
  each comes from; `:readonly add PATTERN` adds one to the project's list.
- `"agents"`: how [sub-agents](#sub-agents) may start, as
  `{"ask": false, "endpoints": ["big"], "listed_models": false}`. `"endpoints"` names other blessed
  endpoints a sub-agent may use without asking (it still asks for any other); `"listed_models": true`
  lets it use any model the session's server lists without asking, not only the endpoint's model and
  aliases; `"ask": true` makes every sub-agent ask first. Leave it out and a sub-agent with the
  endpoint's model or an alias starts at once, and anything else asks. Blessing flags `endpoints` and
  `listed_models`, because what a sub-agent reads goes there. The same object sets the
  [limits](#sub-agents) of sub-agents, which can only be lowered: `"write": false` turns `delegate_write`
  off; `"write_minutes"` (1 to 30, default 30) and `"write_tokens"` (1,000 to 200,000, default 200,000) are
  a writing sub-agent's time and token limits; `"per_turn"` (0 to 4, default 4) is how many read-only
  sub-agents a turn starts; `"per_session"` (1 to 100, default none) is how many of either kind a session
  starts in all. A value outside its range or of the wrong type is an error that names the profile. They
  are part of the profile, so changing one means blessing the profile again, and `hoplon --profiles` shows
  the ones that differ from the defaults.
- `"layout"`: which of hoplon-tui's panes start shown, as `{"files": "shown", "panel": "hidden",
  "shell": "shown"}` (any of the three, each `"shown"` or `"hidden"`). Panes it leaves out start as
  they always do. `--files` and `--no-panel` on the command line win over it; `/files`, `/panel` and
  Ctrl-` still show and hide them afterwards. It can also include `"panels": ["todo", ...]` to
  open blessed [panels](panels.md) (locked) at start, unless `--no-panel` or `"panel": "hidden"` is
  set. The REPL ignores it.
- `"live_timeout"`: seconds a command may run live, outside the sandbox (`:run`, and a plan step hoplon-tui
  runs on its own in the shell pane), before it is stopped. It overrides config.json's `live_timeout` (default 300) for
  this profile: whole seconds, 1 to 86400, or `0` for no limit. The blessing screen shows it (`NO time limit` for
  `0`), and adding or changing it means blessing the profile again.
- `"auto_compact"`: the percentage of the context limit (`20` to `95`) at which hoplon compacts automatically,
  for this profile; `0`, `false` or `null` turns it off. It overrides config.json's `auto_compact` (default 80;
  see [Configuration](configuration.md)).
- `"work"`: how [work sessions](work-sessions.md) run under this profile: the `test` command, `steps_per_item`,
  `time_limit` and the `planner` model; and `writable`, `leave_out` and `data` paths that fill the start list of a
  work session in a temporary tree ([what the profile fills in](work-sessions.md#what-the-profile-fills-in); `data`
  has no effect yet).
- Endpoints, profiles and skills are each blessed with `hoplon --bless PATH`. A profile can only use an
  endpoint and skills that are blessed on their own. If any file changes, hoplon refuses it until you
  bless it again.

## Saving a profile from a session

What you switch during a session (skills, tool sets, the model, coding mode) counts as unsaved changes to the
running profile. `:profile` (`/profile` in hoplon-tui) lists them; hoplon-tui also marks the profile `coder*` in the
header and lists the changes in the info panel. Quitting with unsaved changes asks: save, discard, or stay.

- `:profile save` writes them into `~/.config/hoplon/profiles/NAME.json` and blesses it. Everything else in the
  profile stays as you blessed it before, and each skill, tool set and endpoint is blessed on its own, so
  there is nothing new to review. A field the profile left out (to use `default_skills`, say) stays out unless you
  changed it.
- `:profile save NAME` saves them as a new profile, starting from the running one (or, with none, from the endpoint
  alone and no persona). The session then goes on as that profile.
- It always writes to your own `~/.config/hoplon/profiles/`, never to a profile found in another of `profile_dirs`:
  your copy, found first, takes the name for you. It refuses to replace another profile of that name, or a file
  that changed since the session loaded it.
- `/profile edit` (hoplon-tui) opens your own copy in your editor, then `hoplon --bless` on it in a popup; once you
  bless it, the persona is used from your next message. `:profile reload` does that last step after you edited and
  blessed it yourself. Other fields you edited (the sandbox, say) take effect in a new session.

## Endpoint fields

| Field | Required | What it takes |
| --- | --- | --- |
| `name` | yes | a non-empty string |
| `base_url` | yes | an `https` URL, or `http` to this machine, with no spaces or control characters; plain HTTP elsewhere needs `allow_http` |
| `model` | yes | a model name the server lists, or one of `aliases` |
| `key_env` or `key_file` | no (not both) | a variable name, or a path to a file only you can read. hoplon looks for and masks the key by its value only if it has 8 characters or more, and warns about a shorter one |
| `context_limit` | no, the model's size from the server's list, else 64000 | a whole number of tokens, from 1 to 10,000,000; see below |
| `timeout` | no, 120 | seconds to wait for a reply to start, and then for each next part of it: a number from 1 to 3600. When it runs out, the error says so and names this file, so you can raise it (a slow or busy server, or a long conversation for a local model to read first) |
| `min_interval` | no, `config.json`'s `min_interval` (default 1.0 s) for remote endpoints, 0 for loopback | minimum seconds between consecutive requests to this endpoint: a number from 0 to 300 (`0` disables pacing) |
| `allow_http` | no, false | `true` or `false` |
| `ca_bundle`, `proxy` | no | a non-empty string; `proxy` an http(s) URL |
| `headers` | no | an object of strings, with no credentials in it |
| `params` | no | an object of request settings (sampling and the like), never `model`, `messages` or `tools` |
| `aliases` | no | see below |
| `vision` | no, false | `true` or `false`: its model takes images you attach (see [Images](hoplon-tui.md#images)) |
| `description` | no | a string |

A value of the wrong type or out of range is refused with the file and the field named; nothing is converted
(`"false"` is not false, and `true` is not a number).

## The context limit

hoplon warns at 80% of the limit, refuses to send at 100%, and a work session clears old context at 40%. Where the
limit comes from, first match:

1. `context_limit` in the endpoint: a server may accept less than its model can. With it set, hoplon doesn't ask
   the server at start. After `:model` or an alias switches models it is a ceiling: if the server lists a smaller
   size for the new model, that size holds, so a setting made for a large model can't overrun a small one.
2. The model's size in the server's model list (`GET /models`: vLLM's `max_model_len`, or `context_length`), asked
   once, shortly (5 seconds), when the limit is first needed (the info panel at start in hoplon-tui, otherwise the first
   message), and again for a model you switch to. If the server is slow, offline or lists no size, hoplon goes on
   without it and never fails over it. The size is not a setting: it is not written to the endpoint file and not
   part of what you bless.
3. 64000 tokens, a guess that sits under the 128k most current models take.

`hoplon --new-endpoint` leaves `context_limit` out unless you type a number (Enter leaves it unset, and says which figure
that means), so a new endpoint follows the server's list. hoplon-tui's info panel and `:context` say which of the three it was; for the guess they say so and how to set it.
Set `context_limit` when the guess is too small for your model, or too large for your server.

## Model aliases

An endpoint can give its models names of your own:

```json
{"name": "cloud", "base_url": "…", "model": "medium",
 "aliases": {"low": "flash-model", "medium": "mid-model", "high": "pro-model"}}
```

Anywhere a model is named, an alias works: the endpoint's own `model`, a profile's `model`, a work
session's `planner` (`{"model": "high"}`) and `:model high` (or `/model high` in hoplon-tui, whose
drop-down lists the aliases first). An alias is looked up first; otherwise the name is the server's
own, and must be one it lists. An alias needn't be listed by the server: it is in the endpoint file, so
blessing shows which model each name sends your work to, and a changed alias needs blessing again.

The names are yours (a letter, then letters, digits, `_` and `-`; not `auto`). Using the same names on
every endpoint, such as `low`, `medium` and `high`, lets one profile work with any of them. A name an
endpoint doesn't define refuses the session, with what to add to that endpoint. hoplon shows both
names, as `high (pro-model)`, with a long server name cut to its last part; the audit log records the
server's name.

| Use | Command |
| --- | --- |
| Attach files | `hoplon -p NAME -f app.log -f app.conf "why is it crashing?"` |
| Skills | `hoplon -p NAME -k slurm` (skills must be blessed) |
| Tool sets | `hoplon -p NAME --tools slurm` (tool sets must be blessed; [Tool sets](tools.md)) |
| Sessions | `hoplon -p NAME -S nightly "summarize" > out.txt` |
| Coding mode | `hoplon -e NAME --coding` (reads stop asking, except files that look like secrets; writes still ask; the model can also search the files) |
| Coding mode where it is refused | `hoplon -e NAME --coding-anywhere` (prints what that exposes) |
| Builds and tests the model runs itself | a profile with `"coding": true` and a `"sandbox"` ([Sandboxed runs](sandbox.md#sandboxed-runs)) |
| Start over, keeping the session | `:clear` in the REPL, `/clear` in hoplon-tui (the model forgets the conversation; the saved session keeps it) |
| See exactly what was sent | `:raw [N\|all]` and `:system` in the REPL, `/raw` and `/system` in hoplon-tui (in `$PAGER`, default `less`; your API key is never shown) |
| Wrappers | `hoplon -p NAME --json` (JSON Lines over stdio) |
| Lists | `hoplon --list-endpoints`, `--list-profiles`, `--list-skills`, `--list-tools`, `--list-sessions` (each with `--json`) |
| What is left over | `hoplon --leftovers` (with `--json`), `:leftovers` in the REPL, `/leftovers` in hoplon-tui: see [Leftovers](sandbox.md#leftovers); `hoplon --clean-stale` removes the stale ones after asking |

Exit codes: 0 ok, 1 error, 2 usage, 3 endpoint or profile (none, unblessed, changed, key missing),
4 endpoint request failed, 5 context full, 130 interrupted.

## Sub-agents

In coding mode the model can hand a task to a sub-agent: another conversation, with a model of its
choosing, that only reads, lists and searches the project (and runs offline in the sandbox, when the
profile has one), and then reports back. (One that writes is a separate tool, `delegate_write`, below.) It is for research that would fill the main conversation, such
as "find every place that parses the config, and say how each handles a missing key", or for a task a
bigger or cheaper model suits. You can ask for one in plain words ("ask a sub-agent on high to check…").

- **Which model.** The model's `delegate` tool lists the endpoint's [aliases](#model-aliases) and the
  other blessed endpoints. The session's endpoint, with its model or an alias, starts at once. Any other
  model its server lists asks first, as you never named it (on a router it can be another company's),
  unless the profile's `agents.listed_models` is true. Another endpoint asks first, even on the same host,
  on a card that names the server its reads will go to, unless the profile's `agents.endpoints` names it.
- **What it can do.** Only what coding mode does without asking: read, list and search, and offline
  sandboxed runs. Anything that would ask you, such as a file that looks like a secret, is refused, and
  the sub-agent is told to say in its report what it needed. A file holding the session's endpoint key
  (of 8 characters or more) counts as a secret here too. This one can't write, delete, run anything live, suggest skills or
  start sub-agents of its own; to change files the model uses `delegate_write` (below).
- **Limits.** 12 steps, 10 minutes and 200,000 tokens (estimated when the server reports none); near a
  limit it is asked for its report, a request that would take it past its tokens isn't sent, and a
  reply or run still going at 10 minutes is cut off. Ctrl-C in one of its runs stops it, and the runs
  after it in the same reply don't start. Its
  report is masked like everything else and cut at 12 KiB, and the main model is told it is the
  sub-agent's own text, to check before relying on it. A turn starts at most four (the profile's `agents.per_turn` can lower that, to none), and a
  session at most `agents.per_session`, when it sets one: a start past either is refused with the limit and
  its number, is logged (a `decision` with `by: "agent_refused"`, the `cap` and its `limit`), and never asks
  you. A proposal waiting for your answer counts until you decline it; a decline is not a start. A stop (Ctrl-C, or
  `/stop` in hoplon-tui) stops the sub-agent and the turn.
- **What you see.** The REPL prints a line when one starts and when it reports, and each read it makes
  as `(sub-agent pN)`. hoplon-tui shows a card with the task, the model and its steps and tokens as it
  works, and its reads below it; a long task is cut on the card until you view it whole. The audit log
  has `agent_start` and `agent_end`; every request, proposal and invalid call it made has `agent` set to
  its id, and what it was refused is a `decision` with `by: "agent_refused"`.
- **Every agent at a glance.** `:agents` in the REPL (and the `agents` message in the JSON protocol) lists the
  main agent and each sub-agent of the session: its task in a few words, model and endpoint, state
  (working, waiting for you, done, stopped or failed), seconds, steps and tokens, and, while it works,
  what it is doing now: reading a file, listing, searching, editing, running a command, or waiting for its
  model. That line is hoplon's own view, from the request it sent and the proposal it built, never the
  agent's account of itself. A finished one stays listed for the session with how it ended (reported, reported
  at its limit, stopped, failed and why); one that is stopped or failed is never shown as working. In
  hoplon-tui the info panel has the same as an AGENTS section, once a sub-agent has started: a tree with the main agent on top and the
  sub-agents under it; an agent waiting for your answer (a `delegate` that asks, and the main agent with it) is
  marked `▲ WAITING FOR YOU` in red. If a turn or hoplon ends before an agent's own end arrives, the panel
  shows it as stopped.
- **A sub-agent that writes.** The model's `delegate_write` (coding mode, with a sandbox) proposes one
  that works in its own copy, on its own `hoplon/work-N` branch, and never in your checkout. The proposal
  is the plan: its task, the list of what it may write (`w`, `r`, `-` as in [work sessions](work-sessions.md)),
  the checks, the limits and the model. It always asks you, and it is refused first when a work session is
  running, the checkout has uncommitted changes to tracked files or the sandbox's network is on, or when one already ran this
  turn. Its limits are the profile's steps per item, 30 minutes and 200,000 tokens, which the profile's
  `agents.write_minutes` and `agents.write_tokens` can lower; the plan card shows the ones that apply, and
  `agents.write: false` turns it off (it isn't offered, and a call is refused, not asked). What it did stays on its branch until you `:merge` it. See
  [A writing sub-agent](work-sessions.md#a-writing-sub-agent).

## Searching files

`search_files` is hoplon's built-in read-only grep tool, offered alongside `read_file` and `list_dir`: it
asks for your approval outside coding mode and runs automatically in coding mode. It searches one file or a
directory for a literal string (default) or a regular expression (`regex: true`; backreferences are refused, and so
is a repeated group that holds a repetition, a `?` or a `|`, such as `(a+)+` or `(a|aa)+`, which can take
exponential time; the match itself runs in a separate process that is stopped at the time limit), optionally filtered by a filename `glob` such as `*.py`,
case-insensitive (`ignore_case: true`), with context lines (`context: 0..5`, like `grep -C`), or file paths
only (`files_only: true`, like `grep -l`). It looks only where an automatic read would: hidden files and
directories and symlinks are skipped, and so are binary files, files over the read limit and files that look
like they hold secrets (it is told how many). It stops after 2000 files, 200 matches or 5 seconds, and each
line is cut to 200 characters around the match.
