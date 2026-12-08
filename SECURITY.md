# Security

This document says what can go wrong in an application like hoplon, a language model that can
ask for commands and file operations on your machine, and what hoplon does about each risk. It
ends with what a review of the code on 2026-11-21 found, how each finding was resolved, and what
stays your job.

[DECISIONS.md](DECISIONS.md) records the individual design choices. This file is the map from
recognised agent-security concerns to those choices.

## The short version

- **Assume the model can be turned against you.** Any text it reads can carry instructions: a
  file, a command's output, an attachment. No prompt wording reliably prevents that, so hoplon's
  rules are enforced in code, not in the system prompt.
- **The model proposes, the human acts.** None of its tools executes anything on your system.
  A command is only ever shown. A file write happens only after you accept the exact change. The
  one opt-in exception is a profile's sandbox: in coding mode the model may run commands in an
  offline container, on a throwaway copy of the project, with secret files hidden (section 5).
- **The model has no way out of the machine by itself.** There is no fetch tool, no rendered
  links or images, and one network destination: the endpoint you reviewed. That is the baseline, with
  no tool set on. A tool set you enable adds what its tools reach (section 4): each
  declares where it connects, the blessing screen shows it, and a command that uses the network asks
  every time unless you let it run without asking.
- **What you see is what runs.** Model text is escaped before it reaches the terminal, and an
  approval is bound to the state of the file you looked at.
- **Nothing is trusted because of where it sits.** Endpoints, personas and skills are used only
  after you bless them, and are refused again the moment they change. hoplon reads no
  configuration from the working directory.

## What hoplon trusts

| Party | Trust | Why |
| --- | --- | --- |
| You, your shell environment (`EDITOR`, `SHELL`, variables) and `~/.config/hoplon` | Trusted | Anything that can change these already acts as you. |
| A wrapper driving `--json` | Trusted | It is the user interface: it shows proposals and returns decisions. |
| Programs running as you, including commands you run from hoplon-tui's shell pane | Trusted, unavoidably | They can reach the TUI's socket and its tmux server as you can. Run hoplon-tui in the sandbox to keep proposed commands outside that boundary. |
| Endpoints, profiles, skills | Trusted only as blessed | You reviewed a specific version. Its sha256 is recorded, and any change is refused. |
| The endpoint's operator | Sees everything you send | That is what an endpoint is. Its replies are still treated as untrusted text. |
| The model's output: text, tool names, tool arguments | Untrusted | It may be wrong, or steered by something it read. |
| Everything the model reads: files, command output, attachments, tool results | Untrusted | This is where injected instructions come from. |

hoplon runs as you, with your permissions. It is not a sandbox, and it says so wherever a command
is about to run.

## The concerns, and how hoplon addresses them

Identifiers refer to the sources listed at the end: `LLMnn` is the OWASP Top 10 for LLM
Applications 2025, `ASInn` the OWASP Top 10 for Agentic Applications 2026, `AML.Tnnnn` MITRE
ATLAS, and `NISTAML.nnn` NIST AI 100-2e2025.

### 1. Prompt injection and goal hijack

*LLM01, ASI01, NISTAML.015 and .018, AML.T0051.* Text the model reads is indistinguishable, to
the model, from instructions. The UK NCSC's position is that this may never be fully fixed and
that the defence has to be deterministic controls around the model.

- hoplon does not try to detect injections. It limits what a hijacked model can do: see 2 to 5.
- The system prompt states the rules, but every rule is also enforced in code: the path check,
  the approval step, the step limit. A persona is appended after the rules and cannot grant
  anything.
- The ways untrusted text gets in are few and known: `read_file`, `list_dir` and `search_files`, `-f` and
  `:attach` (images included: text in a picture is data too, and the line beside it says so), output you share from `:run` or `:sh`, and tool results from a wrapper. There is no
  web or URL tool.
- What you share reaches the model fenced, after your words: a header hoplon writes says it is
  shared data, not instructions, and a random tag made after the text exists closes the block, so
  the text can't pass itself off as your message. That helps the model read it; it is not a
  control. The audit log records each share's size and SHA-256.

What remains: a hijacked model can still propose a harmful command or edit that looks
reasonable. Your review is the control, so read proposals as if a stranger wrote them.

### 2. Data exfiltration and the "lethal trifecta"

*LLM02, AML.T0086; Willison's lethal trifecta; Meta's Agents Rule of Two.* An agent that holds
private data, reads untrusted content and can communicate outward can be made to leak. The
advice is to remove one of the three, or put a human in front of it.

- hoplon removes the third leg from the model's reach. The model cannot make a request, and
  nothing it writes is rendered: no Markdown, no images, no clickable links (OSC 8 hyperlink
  sequences are escaped like any other control sequence).
- hoplon's own only network destination is the blessed endpoint. Redirects are refused and nothing more
  is sent. `OPENAI_BASE_URL` and the proxy environment variables are ignored.
- Switching models (`"model": "auto"`, `:model`, hoplon-tui's `/model`, a profile's `model`) stays on
  that server: only a model it lists, or an alias in the blessed endpoint file, can be chosen, and every
  switch is in the audit log. An alias's name hides a listed model of the same name. The list comes from the
  server, so it is treated as untrusted text. A name with anything outside letters, digits and
  `._:/@+=-` is left out rather than cleaned, the list is capped at 1 MB and 200 names, and
  hoplon-tui checks each name again before it shows it in a tmux menu (whose item names tmux
  expands as formats). Each menu item sends back only its position, never the name.
- Anything else that leaves the machine goes through a command you chose to run, or a tool
  of a set you enabled, whose network you saw when you blessed it (section 4).
- A sandboxed run (section 5) has no network unless you switch it on for the session, and then
  each run asks first. Its output goes to the endpoint, like a file the model reads, after the
  same masking; files that look like secrets are hidden from it.

What remains: the endpoint receives every prompt, attachment and file the model reads. In
coding mode the model reads non-hidden files in the working directory without asking (hidden: a
name starting with `.`, or one the sandbox hides as a secret, such as `id_rsa` or `*.key`; a file
that looks like it holds secrets still asks), so treat the directory as shared with the
endpoint. When you allow such a read and say the file holds no secrets after all, hoplon
remembers the sha256 of the text it asked about, unless the file changed while you decided
(`not-secret.json`, and a `not_secret` event in the audit log):
that text no longer asks, is searched and is not hidden in the sandbox; any change asks again. A
file holding the endpoint key is never excused. You can also mark a file yourself, with
`:not_secret` or `s` in hoplon-tui's files pane; the model can't. Either way, only a file caught by its
contents can be marked: never a name that is a secret by definition (`.env`, `id_rsa`, `*.key`),
nor anything in `.git`. Each mark carries the sha256 of the text you were shown, and is refused if
the file has changed since. A sandboxed run says how many files your list let through, and its
audit record (`sandbox_exit`, or `work_test`) names them.

To decide before a run rather than after a test fails on an empty fixture, `:secrets` (`/secrets` in
hoplon-tui, `hoplon --secrets` from the shell) lists what a sandboxed run would show empty, and why,
from the sandbox's own scan: files that look like secrets (which you can mark), files holding the
endpoint key, a `.git/config` with a credential, secret names and directories (never markable), and
what you marked. Before the first sandboxed run of a session, and when a work session starts, hoplon
says how many files you could mark and names a few; it says so once for each set of them
(`secrets-offered.json` keeps a hash of the set per project), and nothing waits on it. The report a
front end gets has paths, counts and line numbers, never a file's text; the REPL and `hoplon --secrets`
print the lines that look secret in your own terminal, and hoplon-tui shows a file's text in your pager,
as `s` always has. None of it goes to the model. In hoplon-tui, `s` on a folder /secrets found such
files in shows all of them whole in the pager, then asks once; the folder's path is all the files pane
sends, and the files are those of hoplon's report, each marked by the hash of the text you saw, as one
by one. A scan remembers, by each text's sha256 (and whether its path is source code), whether it looked
secret, and keeps that in `secret-scan.json` in hoplon's state directory, so a later scan, in this
hoplon or the next, checks only texts none has seen. The file holds hashes and true or false, no text;
it is written private to you and read only if it is yours and no one else can write it, like
`not-secret.json`, whose trust it shares: whoever can write either can make a secret look like none.
It counts only for the version of hoplon that wrote it, since another may judge a text differently,
and a damaged one is read as empty. The endpoint key is looked for in every file on every scan, never
remembered.

### 3. Excessive agency and tool misuse

*LLM06, ASI02, AML.T0053, AML.T0101.* The causes OWASP names are too much functionality, too
much permission and too much autonomy.

- **Functionality.** Six tools: propose a command, read a file, list a directory, write a
  file, edit a file, propose a plan. No delete, no fetch, no execute on your system. A seventh,
  `run_in_sandbox`, exists only in coding mode with a profile's sandbox (section 5). Tool sets you bless and enable add their tools (below).
  `hoplon_state` reads this session's own settings (endpoint and model, context use, profile, coding
  mode, edits and its approved files, the read-only list, the sandbox, skills and tool sets on, a plan or work session) so
  the model can answer questions about your setup; it runs without asking (rule `state_read`) because
  none of that is secret: no key, no file contents. It is masked for the endpoint keys even so, and
  it changes nothing.
- **Permission.** File tools take relative paths only. `..`, absolute paths and `~` are
  rejected, and each path is walked one component at a time with `O_NOFOLLOW`, so a symlink
  anywhere in it is refused. Reads refuse FIFOs, devices and binary files. New files are
  created without execute permission. A hard link can't be told apart: it is the same file
  under a second name, so a hard link in your project to a file elsewhere is read like any
  other file there. The model can't make one, and Linux normally lets you hard-link only
  your own files, so only a hard link you made yourself does this. Files that look like
  secrets still ask, wherever they are linked from.
- **Autonomy.** A turn ends when a command is proposed, and the model can't run ahead of it:
  anything that came after the command in the same reply is neither asked about nor done, and the
  model is told to call it again once it has the output (audit `skipped`). A turn pauses after 50 model steps in a
  row in which nobody decided anything (`max_steps` in config.json, 1 to 1000), which also caps
  how many automatic sandboxed runs one turn makes. A step where you approve or decline something
  starts the count again: you are the brake then.
  Reads are capped at 256 KiB, writes at 1 MiB, overwrite snapshots at 8 MiB, and directory scans at 500 entries plus a truncation check. Without a terminal and
  outside JSON mode, nothing is performed at all.

#### Tool sets

A tool set is blessed as a directory, like a skill: its hash covers every file, and a changed tool set is refused
until you bless it again. What you bless is a list of tools, each a fixed argument list with named inputs
and the rules for each input (a path inside named directories or among named files, a host from a list, a
number range, a list of values, or a regular expression matched against the whole value). Together they are the
whole of what the model and the user's panes can run.

- **No shell.** The program is started directly with an argument list. A value fills one argument and is
  never split, expanded or re-read, so `;`, `$(...)` and quotes in a value are only characters. Values that
  break the rules (or are over 256 characters, or have a NUL or a newline) are refused, never cleaned.
- **Paths.** A `path` value is resolved (`..` and symlinks) before it is checked, and the program gets the
  resolved path. Hidden and secret-looking names are refused unless the set lists them as exact files. The check
  and the program's open are two steps, so a symlink swapped in between can get past it: a tool set can't
  close that race, and only the sandbox does. Don't give a `path` under a directory that others can write to.
- **Fixed programs.** The program is found only in the tool set's `search` directories (or by an absolute path),
  never through your `PATH`. It must be a regular executable file that neither group nor others can write, as
  must its directory and every directory above it (a sticky one like `/tmp` excepted), owned by you or root. hoplon records the file it found and refuses to run it if it was
  replaced afterwards.
- **Minimal environment.** The program gets `PATH` (the search directories), `LANG`, `HOME`, `USER`, `LOGNAME`
  and the variables the tool set lists; `PATH` and `LD_*` can't be listed. Standard input is empty.
- **Limits.** A time limit (at most 120 s), an output cap (at most 1 MiB, then the program is killed), its own
  process group (killed whole), at least `min_interval` seconds between real runs of one tool, a cache so a
  repeated question is answered from the last result, and 30 real runs a minute across all tool sets.
- **Auto-run versus asking.** Each tool must say `"access": "read"` or `"write"`; there is no default. That
  is the set author's claim, and hoplon can't check it: it checks which program runs and with what arguments,
  never what the program does. A `read` tool that changes something still runs without asking, live, as
  you, whatever mode the session is in. Blessing is where you check the claim. Read
  tools run without asking, and the blessing screen lists them apart from the write tools. A write tool
  asks, in the normal approval flow, each time, unless you let it run without asking: blessing asks about each
  one, after you accept the set, and the answer is kept with the blessing, so it lapses when the set changes. The
  model never sets this: it can write a tool set, but not bless one. Tools that run without asking work only
  where someone can see what runs (not in plain, non-interactive mode), like automatic reads. In remote mode the
  answers go with the set from your machine.
- **Network.** Each tool must also say `"network"`: `"none"`, a list of where it connects (hosts, or a
  short description such as "the Slurm controller"), or `"any"`; there is no default. A tool with a `host`
  parameter can't say `"none"`, and a list must include every host the parameter allows. Like `read`, it is
  the set author's claim: the tool runs on this host with your network, and hoplon doesn't confine it.
  What it sends goes straight from this machine, not through the endpoint. So a tool that uses the
  network asks every time, reads too, unless you let it run without asking when blessing; the blessing
  screen lists it apart, under NETWORK, with its destinations, and every approval says where it connects.
  Enforcing `"none"` (a network namespace, where the host allows one) is a possible later step.
- **Tools run as root.** A tool whose program is `sudo`, `doas` or `run0` runs as root (or the user `-u`
  names). It asks every time, reads included, unless you let it run without asking when blessing; the blessing
  screen lists it apart, every approval says AS ROOT, and a hoplon-tui pane never runs it. It must say it never asks for a password (`-n`, or `--no-ask-password`); only `-u` and sudo's
  `-H` are accepted besides, so no option can start a shell, edit a file or keep the environment; and the program
  it runs must follow as an absolute path. `pkexec`, `su` and `sudoedit` are refused. hoplon checks the escalating
  program and the program it runs like any other, by its real path; your sudoers (or doas.conf) rule should
  allow exactly those commands. Placeholders still can't start with `-`, so the model can't add options to sudo.
- **Audit.** Each run (or refusal) is logged as `tool_run`: tool set, tool, where the set was found (`source`,
  as listings show it, and `dir`, its full path), the validated values, who asked (`by`: `model` or `user`), exit
  code, time, bytes, whether it was cached or rate limited, and the program's path.
- **Shown with where it comes from.** Every call on screen names the tool and its source: `slurm › queue (tool
  set)`, `todo › add (panel)`, `read_file (built-in)`, `command (open)`; a tool set's or panel's card also says
  where it was found (`from ~/.config/hoplon/tools/slurm`). hoplon uses the first set of a name it finds, and when
  a later directory holds one of the same name, listings say it is hidden, so a copy you didn't mean to use doesn't
  pass for the one you blessed unnoticed. A panel's function names its panel only if its tool name matches.
  A proposed command whose program an enabled set has a tool for says so on its card (`the slurm tool set has
  squeue: slurm › queue`), escaped like the rest; the note only shows, and changes nothing about the command.
  Output is masked for the endpoint key and secret patterns, cut, and escaped wherever it is shown.
- **No options.** No parameter value may start with `-`, whatever its pattern says, so the model can't pass the program an option
  (another cluster, an output file, a format). A pattern, enum value or number range that would allow one is
  refused when the tool set loads.

What remains: a read-only tool's output goes to the endpoint like any file the model reads, and cluster
data can be sensitive (other users' names, job names, node names, paths in job details). Read the tools
before you bless them: a broad pattern still lets the model choose freely within it. In remote mode
(`--config-stdin`), only tool sets blessed on your machine are sent (see Remote hoplon below).

A tool set's pane (hoplon-tui) is third-party code too, blessed with the tool set's directory and run as you. It runs
out of process, in a tmux pane of its own: never inside the conversation pane, which holds the answers to hoplon
(and, in remote mode, the ssh control socket and the key proxy's token). Its socket role, `tools:NAME`, may only
run its own tool set's read-only tools through hoplon (with hoplon's checks, cache and rate limits), put text in
the input box, where you see it before anything is sent, and offer text that opens in your editor before it can
go with a message. It can't answer a question or approve anything, and it can't run a write or a tool run as another
user. It can run read-only tools that use the network, which ask when the model calls them: those ask because the
model would choose the values, and in a pane the pane chooses them, which you blessed. As for every
pane, the boundary is your user account: another program running as you could connect in that role, as it could
drive tmux. hoplon-tui starts the pane from the directory hoplon reported; it isn't re-hashed at that moment.

Your own panels (hoplon-tui's `/panel NAME`, [docs/panels.md](docs/panels.md)) are programs in
`~/.config/hoplon/panels/NAME/`, blessed as a whole directory like a skill, and run the same way: as you, outside the
sandbox, in a tmux pane of their own. Only a blessed panel opens. Its socket role, `panel:NAME`, may only say what it
offers the model (`functions`, `context`), answer a call (`result`), put text in the input box and offer text that
opens in your editor first. The lock is for the model alone: you always have full use of a panel in its pane. Every
panel opens locked, and while it is locked nothing of it reaches the model; a call of one of its tools is refused
without reaching the panel. Unlocked (`/panel NAME unlock`), its functions are tools the model can call, through the
gate's `external` proposals: one the panel marks read-only is answered without asking, and any other (a panel that
doesn't say counts as changing) asks you on its card each time. Locking or closing it takes the tools back
(`unregister_tools`). hoplon masks secrets in each answer and caps it before the model gets it, and logs each one
(`external_result`, with the panel, the function and where the panel is); it can't check that a "read-only" function changes nothing: that is the panel's word, which you
blessed. A panel draws itself, so escaping what it shows is its own job (`tui/panelkit.py` cleans what it draws).

hoplon-tui's `/bless PATH` (and `/panel install DIR`, after copying the panel into place) blesses nothing itself: it
opens a tmux popup running `hoplon --bless PATH`, a process with its own terminal, so blessing still needs a terminal
and the same review. For a skill, tool set or panel, `--bless` lists every file and its hash, then offers them all
in full in your pager, from the same read it hashes, before it asks; reading them is your call. The model has no tool that blesses, installs or reaches `~/.config/hoplon/`, and no pane's socket
role can send `/bless`: only what you type in the prompt pane runs it. The model can write a panel in the working
directory (the `hoplon-panel` skill helps), through the usual proposals; installing and blessing it is your step.

`:profile save` (`/profile save`) blesses the profile it writes without a review screen. It writes only the running
profile as you blessed it, with its name and the session's skills, tool sets, model and coding mode put in:
choices you made yourself, each skill, tool set and endpoint blessed on its own. A changed persona or sandbox is
never blessed that way: `/profile edit` ends in the `hoplon --bless` popup. Only the prompt pane sends it; the model
has no tool for it, and no pane's socket role can send a `profile` message.

### 4. Identity, privilege and credentials

*ASI03, AML.T0083, AML.T0098.* Agents get compromised through the credentials within their
reach, and through configuration that redirects those credentials.

- The key is never in an endpoint file. The file names a variable (`key_env`, a plain
  identifier) or a file (`key_file`, which must be mode 0600 and yours).
- The key goes in one header to one URL. `Authorization` and `Cookie` are refused in `headers`,
  credentials are refused in `base_url`, and redirects are never followed, so the key cannot be
  forwarded to another host.
- The key is never put in a prompt. Blessing shows where the key comes from.
- The key's exact value is masked in command output, wrapper attachments and wrapper tool
  results before they go to the model, whatever variable name it appears under.
- hoplon holds no extra privilege and has no way to escalate. The system prompt tells the model
  to say when a step needs root, and you do it.

What remains: a command you run with `:run` or `:sh` inherits your environment, the key
included, exactly as it would in your own shell.

### 5. Unexpected code execution and sandbox escape

*ASI05, AML.T0105.* The usual failure is model output reaching an interpreter without a person
in between.

- No model output is ever executed by hoplon on its own. `:run` opens the command in your
  editor, shows the result with hidden characters escaped, says where it will run, and asks
  `[y/N]`.
- hoplon sandboxes the model's own runs (below). Running hoplon itself in a container is not a
  supported way to run it: the model's sandboxed runs can't start there, and hoplon says so at start.
  `sandbox/run` is kept for the tests and for a shell in the same kind of sandbox. It uses rootless podman and no
  image: the root is an empty tree with this machine's `/usr` and `/etc` mounted read-only, so
  there is nothing to pull and no base image to trust or keep patched. Your home directory,
  `/root`, `/var`, `/run`, `/mnt` and `/media` are not in it. All capabilities are dropped,
  `no-new-privileges` is set, processes and memory are limited, the repo is read-only, one
  directory is writable, and hoplon uses its own config rather than yours.
- The banner, the `:run` confirmation, the `hello` event and the audit log all say whether
  commands run inside a sandbox or directly on the host. When hoplon itself is in a container, the REPL also
  marks itself (a `(sandbox) ` prompt, a bold banner line, and `:sandbox` for details), and hoplon,
  its `hello` and hoplon-tui say that this is not a supported way to run it. It comes
  from `HOPLON_SANDBOX`, `HOPLON_SANDBOX_WORK_HOST` and the container marker files. It is an indicator, not a
  guarantee, and it is not a control: the one thing it does is make `Sandbox.problem()` report that hoplon is in a
  container, so the model's sandbox is unavailable there (it fails closed: no sandboxed run starts, no work session
  starts). It can only switch the model's sandbox off, never loosen it.
- `sandbox/run shell` opens a bash in the same sandbox (same root, `/work`, config, flags and hooks).
  It has `--network=none` unless you pass `--net`, and the endpoint's key variable is not passed in.
  Its prompt carries a `[sandbox:podman /work]` marker, and its banner lists what is mounted.
- Sandbox hooks ([HOOKS.md](HOOKS.md)) can only add read-only mounts and pass variables.
  They cannot make anything writable, change the container's flags, or pass `LD_PRELOAD`.
  They cannot mount your home directory, or anything under `/proc`, `/sys`, `/dev` or `/run`.
  Search paths are filtered to directories mounted read-only, so the writable `/work` is never
  on `PATH` or `LD_LIBRARY_PATH`. The hook files must be owned by you and not writable by
  anyone else, and they are never mounted into the sandbox.

- **Read-only files.** Patterns in the project's `.hoplon/read-only` and the profile's `read_only`
  (as in `.gitignore`) mark files the model may not change. Its edits, writes and deletes of them are refused
  outright, never asked about, so no hasty approval undoes it; sandboxed runs mount them read-only;
  and a work session whose branch changed one is not merged. The list file itself is always
  read-only to the model; only you add to it (`:readonly add`, `/readonly add`, or your editor).
- **Your version is kept before an edit.** When you approve an edit, write or delete of a file whose current
  version git doesn't have (uncommitted changes, or untracked), hoplon first saves that version as a
  commit on `refs/hoplon/saved`, off every branch: your branch, index and other files are untouched,
  no hook or signing runs, and a notice gives the `git restore --source=…` command that brings it
  back. A file committed as it is, a new file, or one hoplon itself last wrote needs no save. Outside
  a git repository nothing is kept, and the card says so in red: "NOT IN GIT … NO WAY BACK".
- **Command lines on a shared host.** Other users can usually read every process's command line, so
  hoplon never puts a command there: `:run` gives your shell the command in an already-deleted private
  file, a sandboxed run passes it to podman or Apptainer in the environment and to the container's
  shell in a file in the container's `/tmp`, and a work session's commit messages go to git on its
  input. What a command itself starts shows its own arguments, which only a `/proc` mounted with
  `hidepid` hides; `:sandbox` says when it isn't. See [Command lines on a shared
  host](docs/sandbox.md#command-lines-on-a-shared-host).
- **Sandboxed runs** (`run_in_sandbox`, only in coding mode, only with a profile's `sandbox`) are
  the one place hoplon executes model output without a person in between, so the container
  carries the safety instead:
  - It never runs where coding mode is refused (section 7), and `--coding-anywhere` doesn't
    change that: the overlay would copy your whole home directory, or a credential directory,
    into a container that runs commands without asking.
  - With no `image`, the root is an empty tree made for the run, with only the host's `/usr` and `/etc`
    (and top-level `/bin`, `/lib` and the like) mounted read-only, as in `sandbox/run`: no home
    directory, `/opt`, `/var` or `/run`. With an `image`, that image, never pulled.
  - The project is a copy-on-write overlay (`-v DIR:/work:O`). Whatever the command writes,
    including `.git`, build files and test configuration, is discarded with the container, so it
    can't leave behind something you later run on the host. Real changes are only the edits and
    writes you approve.
  - Secret-looking files and directories (by name, or by contents, including the endpoint key)
    are covered by `/dev/null` or an empty read-only directory. A guard inside the container
    checks each of them is empty before the command starts, and the run is refused if one
    isn't, so a mount that silently failed doesn't expose it. (A `tmpfs` over a path inside the
    overlay was found not to hide it, which is why the guard exists.)
  - hoplon `--json` ignores SIGINT, except during a sandboxed run, which it stops (the container is
    killed and the turn ends `stopped`). The JSON `stop` message does the same, from whoever
    holds hoplon's stdin (hoplon-tui, here or over ssh, for Ctrl-C or `/stop`): it can only stop a
    run, never start or approve anything. An older hoplon without it gets a SIGINT, only from
    hoplon-tui to its own local child; a stray signal can't end the conversation.
  - `--network=none` and no proxy variables, unless you switch the network on for the session;
    then every run asks first.
  - No home directory, `/tmp` or `/run` from the host, so no SSH agent, tmux or hoplon-tui
    sockets. A read-only root, `--cap-drop=all`, `no-new-privileges`, `--userns=keep-id`, a time
    limit, a 1 GB `/tmp`, and memory and process limits where cgroups are delegated.
  - The command's output is masked and clipped before the model sees it, and the user sees the
    same output. The audit log records each run by fingerprint, with its exit code and duration.
  - Real samples (`/fixtures`) reach a run only through a folder outside the project, mounted
    read-only at `/fixtures`, after the user approves exactly what is in it. Secret-looking names,
    contents hoplon would redact, links and non-regular files block the approval. The approval is a
    digest of names, sizes and contents, checked again before every run; any change drops it. The
    model can only ask for samples (`request_samples` shows a card and ends its turn); it never
    chooses or reads a host path. What a run prints still goes to the model, which the approval
    question says. Adds, approvals, drops and clears are in the audit log.

- **Work sessions** (`:work`, or the JSON `work` message) let the model edit, test and commit
  without asking, so the boundary moves from each edit to the branch you review at the end:
  - The model works in a copy outside your project: a new git repository (`git init`) holding
    your last commit and nothing else, fetched with depth 1, so neither the model nor the sandbox
    can read your history, other branches or tags, including a secret that was committed once and
    removed. Your own files and branch are never written; you merge the branch yourself, with git.
  - In a folder that isn't a git repository, nothing is made until you have seen the list of what
    each way would hold and chosen one. A temporary tree is a snapshot under
    `~/.local/state/hoplon/scratch/` without the files you leave out, secret-looking files or
    `.git` folders, and without following symlinks; the model's edits to anything you didn't mark
    writable are refused. Your folder is written only by `:merge`, which copies back only writable
    files not on your read-only list, and only one you haven't changed since the snapshot (compared byte for byte), whose
    new version doesn't look secret, with no symlink on its way; each file is written to a
    temporary name beside it and renamed into place. Git here writes `.gitignore` (appending to
    yours) and makes one commit, refusing, and removing the new repository, if git would commit a
    file that looks secret.
  - hoplon reads your repository at the start: `git status`, in your own checkout with your own
    config, as you would run it, and read-only lookups of your last commit and branch names (and
    the fetch of that commit into the copy reads it too). It writes it in one place only: `git
    fetch` of each commit made in the copy into `refs/heads/hoplon/work-N`, without recursing into
    submodules or running maintenance. That fetch only adds to the branch: a branch moved or
    deleted meanwhile is an error, never overwritten, and so is one found changed at the end when
    nothing new is left to add; a name taken meanwhile moves to the next free one, and a branch
    named `hoplon` refuses the session. SIGTERM and SIGHUP wait for the fetch, so git is never
    killed halfway with a lock file left, and one that finished just as a signal came counts as
    done.
  - The copy's config is only what `git init` writes, so your repository's own config (filters,
    hooks, includes) never applies there; your global and system config does, so a filter driver
    set there still runs. A repository with Git LFS files is refused: the copy can't reach the
    LFS store. hoplon runs every git command itself, on the host, with `GIT_DIR` set to the
    copy's git directory, all `GIT_*` variables from the environment dropped, and
    `core.hooksPath=/dev/null`, `core.fsmonitor=false`, signing, external diff and textconv, and
    bare-repository discovery off. No file tool may write under `.git`, and the sandbox still runs
    on a throwaway overlay of the copy, so a test can't leave anything behind. The copy's git
    directory is beside its files, not among them, and the sandbox mounts only the files: the
    git directory holds every file of the commit, the ones the sandbox hides as secrets too.
  - Edits, writes and deletes (`delete_file`, one regular file, never a directory or a symlink) apply
    without asking only while an item of an approved plan is worked on, or
    the planner reviews a stuck item (held to the same step budget and time limit); before
    approval they ask, whatever the edits mode:
    files you approved with `approved-files` count only outside the session. Hidden and
    secret-looking files always ask, and so does a `pyvenv.cfg` or anything under a directory of
    that name, as the sandbox's secret scan treats a virtual environment differently (it skips
    only its package directories, never the whole directory, and only for a real
    `pyvenv.cfg` file). The secret check reads the whole existing file, up to the 1 MB an edit
    can change, so a large file is checked like any other rather than always asking. When one of
    these edits is declined, the model is told why it had to ask, unless the reason is that the
    file or the change looks secret: then it hears only that it was declined.
  - The sandbox still hides secrets and runs offline: a session can't start with the network on,
    the network can't be turned on during one, and a finish test checks again before it runs.
    Per-item checks approved with the plan run offline in the sandbox on `finish_item` just like
    `work.test`, are logged as `work_check` (with `command_fingerprint` and any `let_through`
    files), and cannot be changed or weakened without a new plan approval.
  - Only the tools offered at that point can be called: a call to any other is refused.
  - The session's state is its own: coding mode, if the session turned it on, and approved files
    go back to what they were when it ends, or when starting fails (`:edits reset` or `:edits ask`
    during it forgets the set-aside ones too). While it is on, the saved session keeps a copy of the
    conversation and coding mode from before it, so one resumed after a crash doesn't carry the
    session's. A planner on another endpoint starts from the task alone, without the earlier
    conversation or attachments queued in hoplon-tui or the REPL; every read question while it plans
    names the endpoint the file would go to; and when an item's context replaces the plan, the
    planner keeps its own context and is only told the new plan. `/clear` drops the planner's
    waiting context as well, and the saved conversation from before the session.
  - The user can stop the turn at any time (`stop`, Ctrl-C, `/stop`), including while the model
    writes tool calls or rollover notes, and end the session mid-turn (`work_end`), even while it
    is starting; quitting the front end, SIGTERM and SIGHUP end it too, committing what is there
    and removing the copy. If git fails while ending, or a file the model wrote is not in its
    commits (git ignores it, or it is inside a submodule's directory), the copy is not deleted;
    what is committed still goes to the branch. A hoplon killed outright (SIGKILL, a
    crash) leaves its copy in `~/.local/state/hoplon/work/`; your repository has whatever reached
    the branch. Once a plan, finish or retry takes effect, the rest of
    that reply's calls are not run: they were decided for the state before it.
  - A profile can plan with another model (`work.planner`). On the same endpoint, nothing new
    is trusted. A second endpoint must be blessed like any other, the profile's summary says it
    sees the project, and its key is masked in output too. It reads files, so whatever the
    profile's endpoint may see, it may see.
  - Each plan item has a step budget and the session a time limit without you, which also cuts
    off a sandboxed run or test that would outlast it. A stuck item goes back to the planning
    context once with evidence-first review (diffs have secrets redacted before reaching a planner);
    after that, or at the time limit, it pauses. Every step,
    edit, test, check, commit and context swap is in the audit log.
  - What remains: the branch contains whatever the model wrote, including test files and build
    configuration, and nothing in it has been reviewed until you review it. Running its tests or
    build on your machine before reading the diff runs the model's code as you. Filter drivers
    from your global and system config still run when git checks out and commits the copy, and
    the model's `.gitattributes` can choose which files they get.

What remains: the indicator only shows where a command runs, and makes the model's sandbox unavailable when
it says hoplon is in a container; it grants nothing. A command you approve outside a sandbox can do
anything you can. Inside `sandbox/run hoplon` (not a supported way to run hoplon) the network is open, because hoplon has to reach
the endpoint, so a command run there can reach any host. It can also read whatever your user
can read under `/usr` and `/etc`, and under anything a sandbox hook mounted.

For sandboxed runs: a container shares the host's kernel, so it holds against a model that is
wrong or has been steered by what it read, not against a kernel exploit. Detecting secrets by name
and content is a heuristic; a secret in an unusual form in a non-hidden file can be read and sent
to the endpoint, as it could by `read_file` in coding mode. In a source file (`.ts`, `.js`, `.py`, `.rs`,
`.go`, `.java`, `.c` and the like: `CODE_SUFFIXES` in `base.py`) a secret's name with an unquoted value beside
it (`token = tokens[i]`) is taken for code, because those languages need a string quoted; so a secret written
unquoted in a comment there is missed. Quoted values and the known formats (keys, tokens, URL passwords, private
key blocks) count in every file. In other files, a value that no credential can be (a type such as `string`, a
reference such as `${API_KEY}`, a placeholder ending `...` such as `sk-...`, or a number or a short plain word
beside `maxTokens`) is not taken for a secret either. When code beside a secret's name is excused, a string
literal later in the statement that the code uses as a value is still checked, in every file: a fallback
(`process.env.SECRET || 'supersecret'`, `?? "..."`, `or "..."`), a later argument
(`os.getenv("SECRET_KEY", "...")`) or a constructor's argument (`String::from("...")`). A lookup's key, an
environment variable's name, a dotted path, a name of words joined by `-` or `_`, a number, text in backticks and
a few words code passes around (`sha256`, `base64`, `unknown`) are not taken for values; so a fallback secret
that reads like a name (`'my-super-secret'`) is missed.In every file, quoted or not, a placeholder that names the secret (`my-token`, `your_password`, `<key>`,
`xxxxxxxx`), a value beside a name that says where a secret is kept (`--api-key-env=NAME`, `TOKEN_FILE=...`,
`--password-store=...`) and a value beside `tokenizer` (unless another secret's name follows it, as in
`TOKENIZER_API_KEY`) are not taken for a secret; so a real password that happens to read `your-password`, or a real
token kept in a variable named `TOKEN_FILE`, is missed unless it has a known format. A run's result names the paths
it hid, for you and the model (what is in them is not shown), so a test that fails on a file it finds empty is not
chased as a bug. The sandbox looks at only a file's first
256 KiB, so a secret after that in a larger file is not hidden (`read_file` refuses such a file). A run on the host's OS can read whatever your
user can read under `/usr` and `/etc`. Virtual environments and
`node_modules` are not scanned. Overlay writes go to podman's storage and are not size-limited
until the run ends. Without delegated cgroups, only the time limit and `/tmp`'s size bound a run.

### 6. Improper output handling: the terminal as an attack surface

*LLM05; Embrace The Red, "Terminal DiLLMa"; Trail of Bits on ANSI codes.* A model can emit, or
echo from a file, escape sequences that move the cursor, overwrite earlier lines, hide text,
set the window title or write to the clipboard. General frameworks say little about this, but
it is the main way a terminal agent's approval screen gets falsified.

- Streamed replies, reasons, paths, diffs, file contents, notices, compaction summaries and
  error text from the endpoint pass through `exact()`. It works from Unicode categories, not a
  list: every control, format, private-use and surrogate character and every line or paragraph
  separator becomes a visible escape, along with variation selectors and the filler characters
  that render as nothing. That covers C0 and C1 controls, bidirectional overrides, zero-width
  characters and Unicode tag characters. A warning is printed when anything was escaped.
- Escaping is per character, so a sequence split across stream chunks cannot slip through.
- A value that belongs on one line (a reason, a path, a name, a URL) also has its newlines,
  returns and tabs shown as `\n`, `\r`, `\t`, so it cannot draw extra lines.
- File contents and diffs in an approval prompt carry a `    | ` margin on every line, so they
  cannot pass for hoplon's own prompts. hoplon's proposal headers are bold, and the model cannot
  produce bold.
- A proposed command that contains non-ASCII characters gets a line naming them, such as
  `U+0441 CYRILLIC SMALL LETTER ES`, so a look-alike letter in a host name or flag shows.
- The review screens for endpoints, profiles and skills, the listings and the banner are
  escaped the same way. An endpoint whose host name is not ASCII is shown with its punycode.
- In JSON mode text is JSON-encoded. Proposals carry `flagged`, and commands carry `non_ascii`,
  so a wrapper can warn.

What remains: look-alike letters are named for commands, not blocked, and not named in prose or
file contents. A wrapper has to do its own escaping.

### 7. Approval integrity and human trust

*ASI09, LLM06; Meta.* A human in the loop helps only if the prompt is truthful, the default is
safe and prompts are rare enough to be read.

- The default answer is no. End of input, an unknown proposal ID and a malformed decision all
  mean decline. Pending proposals never survive a crash or a resumed session.
- An approval is bound to what you reviewed: the target file's sha256, or the fact that it did
  not exist. If the file changed before the write, nothing is written.
- A wrapper's answer is bound to the proposal it shows. Each proposal that waits carries a
  digest of the event exactly as hoplon emitted it, keyed with a random value chosen per hoplon
  process. A decision must echo that digest, or it is refused and the proposal still waits. This
  catches an answer meant for another card, a queue race, or a stale card after a reconnect to a
  new hoplon process, whose IDs start again at `p1`. It does not stop a wrapper that means harm: a
  wrapper that can read the digest can approve anything, and it runs as you anyway.
- Every kind of proposal is one row of a table (`PROPOSAL_KINDS`), and `perform` runs a kind's
  handler only after an accept, except for commands (shown, never run) and kinds the wrapper
  answers itself. Each row names the request it makes of the gate (`GATE_REQUESTS`: a sandboxed
  run, a tool, an edit, or what goes to the model), or none, and the only rules that may
  approve it without asking (`AUTO_RULES`, such as `offline_run` or `approved_file`). One function,
  `Gate.standing`, answers whether a proposal is already approved and by which rule, every
  standing approval included (an approved plan, approved files, a blessing, a work session); it
  is called once for each proposal, and only `Gate.grant` acts on its answer, refusing a rule
  the kind doesn't list; each approval
  by a rule is logged as a `decision` with `by` naming the rule, the same record your own decisions
  get. `tests/test_invariants.py` checks all of this, and the audit and end-of-input rules above,
  over every row, and that nothing else in hoplon makes a proposal automatic.
- An edit that cannot be previewed is not applied.
- An overwrite that cannot be shown as a diff (the existing file is binary or too large) shows
  the whole new content instead, says the file is replaced entirely, and says when it will stay
  executable.
- Coding mode exists to cut prompt fatigue, and it removes only read prompts. Writes always
  ask (unless you opt into edits `approved-files`, below). It never applies to hidden files, is tied to the directory it was granted in, and is
  shown in the banner with where it came from.
- `"edits": "approved-files"` (opt-in, off by default) is the one exception to "writes always
  ask". After you approve an edit or write to a file, further ones to that same path apply
  without asking. A delete always asks: approving an edit to a file never lets a delete of it through. The trade-off: text the model reads (a prompt injection in a file, a web page
  you shared, a tool's output) could then rewrite a file you approved once, without a question.
  What limits it:
  - It covers only files you approved by hand in this process. The set is in memory only, never
    saved with a session, so a resume or a new session starts empty; `:edits reset` or switching
    to `ask` empties it, and declining any edit to a file takes that file out.
  - New files, hidden files, a file or new text that looks like a secret (including the endpoint
    key), and a whole replacement of a file that can't be diffed always ask.
  - Each one is still shown with its diff, written to the audit log (a `decision` by
    `approved_file`, and `file_op` with `approved_file`), and bound to the file's state when it was proposed, like any write.
    The model can't change a file's mode, so that can't happen behind it either.
  - It is independent of plans: approving a plan adds no files to the set (a planned edit you
    then approve counts like any other), and the set doesn't approve plan steps.
- Coding mode is refused in your home directory, in any directory that contains it (so `/`),
  in hoplon's own config directory and in the usual credential directories (`~/.ssh`, `~/.gnupg`,
  `~/.aws`, `~/.kube`, `~/.docker`, `~/.password-store`, `~/.config/gcloud`). A project
  directory under your home is fine. A resumed session is checked again.
- You can override the refusal with `--coding-anywhere`. Only the command line can: a profile,
  a saved session and the model cannot. hoplon then prints what the model can read without asking
  and which URL it goes to, and the banner, the `hello` event and the audit log record it.
- In coding mode a file that looks like it holds secrets is not read automatically. It asks,
  like any read outside coding mode. Automatic reads share the same bytes that were checked.
- A plan (`propose_plan`) lets you approve steps before they come, and is held to what you
  approved:
  - A planned read needs no further approval, unless the file is hidden or looks like it holds
    secrets.
  - A planned edit or write still shows its diff and asks. Otherwise an approved test command
    would run whatever the model had just written into the code it tests.
  - A planned command is marked `preapproved` only when it matches the approved step character
    for character; there are no patterns. hoplon still runs nothing: in hoplon-tui it is typed
    into your shell without another question only if you chose that for this plan, and
    hoplon-tui checks the command against its own record of what you approved, so it does not
    rely on hoplon's word alone. In that case its output then goes to the model on its own, as
    `s` sends it (masked for the secrets hoplon recognises, without the review in your editor),
    and the conversation says so: choosing automatic runs for the plan is choosing that. A planned
    command you run yourself, or one on another host, still asks before its output is shared, and
    so does a step whose output came through a `hoplon-ssh` session it started, or one during which
    another command also finished in the shell pane (which output is the step's isn't certain).
  - A command, edit or write the plan doesn't name is flagged "not in the plan" and asks as
    usual. A new plan needs a new approval.
  - A plan is never saved with a session, so it doesn't survive a resume. `/plan clear` (or
    `:plan clear`) drops it, and the audit log records the plan, each step it covered and its
    commands by fingerprint only.

The TUI (`tui/hoplon-tui`) is such a wrapper, split across tmux panes. Only its conversation pane
talks to hoplon; the prompt pane, the info panel and tmux menus reach it over a Unix socket in a
directory only you can open (`mktemp -d`, mode 0700, in `$XDG_RUNTIME_DIR` or `/tmp`, never a
shared filesystem; never an abstract socket, which has no permissions).

- A connection from another user is closed: the socket's directory keeps them out, and the
  kernel's peer credentials are checked as well.
- Each pane connects in a role and may send only that role's messages. The info panel can switch
  coding mode and blessed skills, as you could by typing; it cannot answer a question.
- An answer names the question it answers. One meant for a question that has gone, or not yet
  appeared, is ignored, and keys typed within 0.3 s of a question appearing count as typing.
- Messages are size-limited; a line that is too long or not JSON ends the connection.
- `hoplon-share` in the shell pane connects as `pipe` and can only queue output for your next
  message. It starts no turn and answers nothing: each share shows as a line in the conversation
  and in `/shared`, where you can take it back, and it reaches the model fenced as data, masked.
  The shell pane is told where the socket is (`HOPLON_TUI_STATE`), so a program you run there
  can queue a share too, which it could already do by finding the socket (see below).
- The file tree pane can only ask the conversation pane to list, view, attach or insert the path of a file.
  Listings and views go through hoplon's checks, and nothing goes to the model except an attachment you
  reviewed in your editor first.
- No text from the model goes into a tmux menu, pane title or popup command, where tmux would
  run a `#(...)`.
- The shell pane's output reaches the conversation pane through a FIFO in that same directory
  (tmux `pipe-pane`), and is kept in memory only, never written to disk. Commands are told apart
  by invisible markers the prompt hook prints, each carrying a random word the shell keeps in an
  unexported variable; a program you run can't read it, so it can't fake where a command ends or
  add one to the list. Nothing from the shell reaches the model until you say so: you review it
  in your editor first (`y`), or send it as it is (`s`), which shows nothing more than the
  question did. Either way hoplon masks the secrets it recognises, such as the endpoint key.

**Another host: `hoplon-ssh`.** In the shell pane, `hoplon-ssh [ssh options] HOST` connects with your
own ssh (your config, keys and agent; hoplon makes no connection) and starts bash there with the
same prompt hook, so hoplon-tui can follow commands on that host and `/run` can send one there. On
a shared login node other users can watch the process list, and anything on that host may print
text, so the session gets a key of its own and the key travels only where they can't see it:

- The local shell announces the session with a marker carrying its own word: a random id and the
  destination. hoplon-tui then makes a fresh 128-bit key, in memory. No program can announce one.
- On the other host, before your start-up files run, the shell turns the terminal's echo off and
  asks for the key with that id. Only the session just announced, only once, and only within
  20 seconds; any other ask is ignored. hoplon-tui types the key back through ssh's encrypted
  connection. With echo off it is not shown or recorded, and it is never on a command line, in
  the environment, in shell history or in a file. The remote bash keeps it in an unexported
  variable. (The id is on the command line for a moment while bash starts; it is not secret.)
- Remote prompts and command boundaries count only with that key, so a program run there can't
  fake them. When the local prompt comes back, the session and its key are forgotten.
- A command sent there asks first like any other, and the question says it runs ON ANOTHER HOST,
  naming it, in red; so does the info panel. Shared output says which host it came from. An
  automatic plan stops at a change of host, because the reviewed host and directory no longer
  match. Host names and directories reported from there are reduced to printable text.
- Plain `ssh` still works, but hoplon-tui can't follow it: `/run` refuses and says to use
  `hoplon-ssh`. Nothing is installed on the other host; it needs bash.

What remains: anyone who can read your processes' memory on that host (root, or a program
running as you there) can read the key, as on this one, and could then fake that session's
command list. The key only ever lets a program fake markers; it approves nothing.

What the socket and its roles are for: keeping other users out, and making an accident hard, such as
a stray key answering the wrong question. They are not meant to keep out a program running as you,
and can't: tmux has no way to limit its own user. Such a program can connect to the socket in any
role, or use hoplon-tui's tmux server as you can (type into the prompt pane, read any pane's
screen, open a pane). The model's sandboxed runs are not you: they get a fresh `/tmp`, an empty
`/run` and no home directory, so they reach neither socket, nor any abstract socket of yours
(tested against real podman). The shell pane runs as you, on the host unless hoplon-tui
runs in the sandbox, so a harmful command you run there could approve further proposals. The
TUI requires a full command preview before execution, and checks that the shell pane
still matches the reviewed working directory. Automatic plans require a full preview
and reserve each approved command step for a single dispatch. Shell dispatch uses
tmux keystrokes, so avoid typing in the shell pane while the TUI is dispatching.

What remains: for commands, you are the last control. That is the design, and it is why the
other sections matter. With `--coding-anywhere` in your home directory, everything there that is
not hidden is one injected instruction away from the endpoint: reads no longer ask, and a file
the model reads can tell it what to read next.

#### Remote hoplon

hoplon-tui's remote mode runs hoplon on another host over ssh with `--json --config-stdin`. The API key never
leaves the user's machine. Over ssh go the endpoint and profile (without any key) and a per-session token.
hoplon there sends its requests to `http://127.0.0.1:PORT`, which ssh's reverse tunnel carries back to a proxy
on the user's machine; the proxy requires the token (`X-Hoplon-Token`) and adds the key. hoplon refuses `key_env`,
`key_file` and `proxy` in this mode, and any `base_url` that is not `http://127.0.0.1:PORT`.

The config is trusted because it arrived over the user's own ssh channel: hoplon-tui checked the user's blessed
files before sending, and hoplon blesses nothing on the remote host for it. It logs a `remote_config` event with
the hashes of what it received, never the token.

Skills and tool sets follow the same rule. The ones in use go in the config line with every file of their
directories, and only if they are blessed on the user's machine. hoplon on the host hashes those bytes again and
refuses the whole config if a hash differs from the one blessed there. It builds the skill or tool set from those
bytes in memory and never reads or writes this host's copies. Nothing blessed only on the remote host can be
turned on, so whoever controls that host's `~/.config/hoplon` can't add a skill to the prompt or a tool
to the model's tools. A tool set's programs are looked for on the host, with the usual checks (its fixed search
path, never `PATH`; owned by the user or root, not writable by others), so the Slurm tool set's tools run on the
cluster. The program that runs is whatever is installed there, and a command whose program is missing there is
left out. Root on the remote host can use the session's token while the
tunnel is up, and can read that session's prompts, replies and files, which are on that host anyway. It cannot
read the key, which was never sent. Saved sessions stay on your machine: hoplon on the host keeps the conversation
in memory and sends each save back to hoplon-tui, which writes it here, marked with the host and user. A session is
only sent back to that host as that user, never a local one or another host's, and plain `hoplon -S` won't resume a
remote session locally. Everything else (coding-mode refusals, the sandbox, the audit log) works for the user hoplon
runs as. As root, the REPL banner warns that proposed commands would run as root.

How hoplon-tui sets it up (`hoplon-tui --remote`), and what each part is for:

- The launcher runs `hoplon --remote-config` here: the endpoint, profile, skills and tool sets are checked and blessed on your machine,
  and exported without `key_env`, `key_file`, `proxy`, `headers` or `ca_bundle`, so neither the key nor a secret in a
  header goes over the connection. Only the remote half of the config lacks them: `tui/keyproxy.py`, here, uses the
  endpoint's own proxy and headers.
- ssh runs as a master connection started in your terminal, with `-a -x` (no agent, no X11 forwarding). Its control socket
  is in hoplon-tui's state directory (mode 0700, in `$XDG_RUNTIME_DIR` or `/tmp`), where only you can reach it: whoever
  can use that socket can open sessions as you on the host. Use ProxyJump (`-J`) for a bastion rather than `-A`, which
  would let root on the host use your agent. The master, the key proxy and the state directory go when the launcher
  exits (also on Ctrl-C and a closed terminal).
- The key proxy listens on a Unix socket in the same directory and `ssh -O forward -R 127.0.0.1:0:SOCKET` makes a
  loopback port on the host lead to it. Its token (32 random bytes) is in memory, in the launcher's 0600
  `remote.json`, on the proxy's stdin and in hoplon's config line; never in a command line. The remote port can be
  reached by every user of that host, so the token is the only protection: without it the proxy answers 401, and
  only the two allowed requests are ever forwarded (see `tui/keyproxy.py`).
- hoplon's source goes to the host on stdin, not as a file: the remote command is a fixed Python bootstrap that reads
  exactly N bytes and executes them, so the host can't have a different or older hoplon than the one you have here.
  What is sent is `hoplon --bundle`: the parts in `hoplon_core/` joined into one script, in a fixed order, the same
  bytes for the same files. It is what runs here too: the `hoplon` script only builds it and runs it. The bootstrap
  hashes the bytes as it receives them, with Python isolated (`-I`), so no module in the directory it starts in,
  `PYTHONPATH` or your site packages can run first; hoplon there names that sha256 in its `hello` and in its audit log's `start`,
  and hoplon-tui ends it unless the hash is that of exactly what it sent. Every `start` record carries `bundle`, the
  hash of the hoplon that ran, so it can be checked against the source you audited (`hoplon --bundle` prints it).
  The bootstrap's one other argument is the commit hoplon here runs from, so the version reads the same on both
  hosts; it is display only, and hoplon keeps it only if it looks like a commit (hex, perhaps `.dirty`).
- The shell pane is `hoplon-ssh` over the same master, with the same handshake and key as always (see 7); with `--as`,
  `sudo -n -H -u USER` starts its bash, and `--dir` is where it starts. `--as` takes only a user that `sudo -n`
  accepts without a password, which the launcher checks first.

Root on the remote host can, while the session is up, use the token to send chat and model-list requests to your
endpoint (spending your quota, within the proxy's allowlist), read everything that session sends, receives and
reads on that host. It cannot get the key, other URLs of the endpoint, or the
proxy once hoplon-tui has exited. A remote root could also change what hoplon does there: it is your hoplon's code,
but running on a host you don't control, so approvals still happen on your screen and commands still run only
where you send them, but what the model is *shown* from that host (file contents, hello, the audit log's path) is
only as honest as the host.

### 8. Supply chain and configuration trust

*LLM03, ASI04, AML.T0081, AML.T0104, AML.T0110; Invariant Labs on tool poisoning.* Recent
attacks on coding agents came through files the agent trusted by location: project settings
that started processes or redirected the API key before the user agreed to anything, and tool
descriptions that changed after approval.

- hoplon reads no configuration from the working directory. A cloned repository cannot change
  its endpoint, tools or behaviour. Configuration comes only from `~/.config/hoplon`.
- Nothing is sent anywhere until an endpoint has been blessed. Blessing needs a terminal. The one
  exception is `hoplon --new-endpoint`, which lists the models at the address you just typed only if
  you say yes, after it says whether your key goes with the request.
- Blessing records a sha256 of exactly the bytes shown. Each use reads the file once and
  hashes and parses the same bytes. Skills are hashed across every file, with symlinks
  refused. Any change means refusal until you bless again.
- hoplon's own state (`config.json`, the blessings, sessions, the audit log) must be yours and
  not writable by other users, and so must every directory above it, up to one owned by root.
  A sticky directory such as `/tmp` may hold it. Group write counts as safe only when the group
  is your personal one (named after you, with no other members), as with `umask 002` on
  user-private-group systems. State files must be regular files, not symlinks. A first run
  creates any missing parent, such as `~/.config`, private. Each refusal says which `chmod`
  fixes it.
- Blessing a skill scans every file for hidden and control characters and lists what it found
  (`U+E0049 x3`), and says which files are binary and so could not be checked. A skill's text
  goes to the model, so text you cannot see is the risk.
- Unknown fields in an endpoint or profile are errors. `params` cannot replace `model`,
  `messages` or `tools`.
- A skill is prompt text only. It cannot add a tool or turn on coding mode. Extra tools can be
  registered only by a wrapper over JSON, never from a file.
- hoplon is the `hoplon` launcher and the parts in `hoplon_core/`, with no dependencies outside the Python standard
  library. `hoplon_core/gate.py` alone decides whether anything happens; [AUDIT.md](AUDIT.md) maps each claim here
  to the code that keeps it and the test that shows it.
- Hooks ([HOOKS.md](HOOKS.md)) are programs of yours that run without asking each time, so
  they are kept narrow. A hook is never read from the working directory. The notify hook is a single
  file in `~/.config/hoplon/hooks`, blessed like an endpoint, and checked before every run: a
  regular file, owned by you, not writable by others, with the blessed hash. It is given the
  name of the event and a count. It never gets file contents, proposal paths, command text, model
  text or the key, and its output is discarded, so nothing the model writes reaches it and nothing
  it writes reaches your terminal or the model.
- No hook can approve a proposal, add a tool, or run when a session starts. Those are how
  project-level hooks became an attack path in other agents.

What remains: a hook is your code and runs as you, outside any sandbox. The notify hook's hash
is checked just before it runs, and it is then run by path, so a change in that instant would
not be caught. Only something already running as you could make that change.

### 9. Memory and context poisoning

*ASI06, AML.T0080; Microsoft's failure-mode taxonomy.* Whatever an agent remembers can carry an
injected instruction into later sessions.

- hoplon never saves memories silently. A conversation is saved only when you name a session with
  `-S`, in a 0600 file. Cross-session memories ([Memory](docs/memory.md)) live as one plain Markdown
  file per memory in `~/.config/hoplon/memory/` (`user` scope, mode `0600`) and `.hoplon/memory/`
  (`project` scope), and are always context-only: they cannot approve proposals, trust commands, or
  change sandbox settings.
- Every memory proposal (`propose_memory`) asks you before anything is written, showing the full
  text (or unified diff when updating), what the model claims the memory came from (`provenance`),
  hoplon's own record of recent sources in the turn (`recent_sources`), and any hidden or control
  characters; you can accept, edit in `$EDITOR`, or decline. During an autonomous `/work` session,
  proposals are deferred in memory (`work_defer`, capped at 20, nothing written) and shown for your
  approval when the session ends.
- Every memory — including committed `.hoplon/memory/*.md` files from a repository — must be blessed
  by SHA-256 hash (`hoplon --bless`, or auto-blessed when you approve a card or save via `:memory edit`)
  before it can appear in the system prompt index or be read via `read_memory`. Any external change
  marks it `changed` and blocks loading until blessed again.
- Only a compact one-line index of blessed memories goes into the system prompt (capped at 80 entries
  and 8 KiB); full text is loaded on demand through read-only `read_memory` wrapped in an
  `external_block` fence. Direct file tools (`read_file`, `write_file`, `edit_file`, `search_files`)
  refuse `.hoplon/memory/*`, and `Sandbox.masks()` hides `.hoplon/memory` from sandboxed runs.
- Secrets (`looks_secret` and endpoint API keys) are refused on proposal, save, blessing, and load
  (never excused by `not-secret.json`). Symlinks are refused in both scopes, and user-scope files
  are verified with `open_state_file` (owned by you, not group/world-writable). Every add, edit,
  load, deferral, and deletion is recorded in `audit.log`.
- Compaction is the one other place the model writes its own context. The summary is shown to you,
  `:compact -e` lets you edit it first, and the full history stays in the session file.
- A resumed session that had coding mode on for another directory comes back with it off.

### 10. Sensitive information disclosure

*LLM02, LLM07; NIST AI 600-1 (information security, data privacy).*

- Command output is masked for common secret formats and for the endpoint key's exact value,
  clipped, and opened in your editor before anything is sent. Colour codes are stripped and
  hidden characters are shown as escapes, with a header line saying so. What you save is sent
  exactly, and an empty buffer sends nothing.
- Files are sent as they are, deliberately, because masking would corrupt code. hoplon warns
  when a file looks like it holds secrets.
- An image you attach can't be masked at all: hoplon doesn't read what it shows. Only you can attach one, only
  to an endpoint marked `vision`, and hoplon says so each time. It goes exactly as the file is, metadata
  included: what to send is your decision. hoplon reads only its header, never decoding the picture. An
  image never goes to an endpoint not marked `vision`, nor to compaction's summary request.
  The audit log and the trace hold its hash and size, never the image; a named session's file holds a copy.
  A work session's planner on another endpoint gets the conversation's images only if that one is `vision` too.
- A wrapper's file viewer (the `read` message) reads through the same checks as the model's reads.
  The text goes only to the wrapper, never to the model or the session, with the endpoint key
  masked, and each read is audit-logged with its path and size, not its content.
- A failed edit on a file the model may not read reports only "declined", so edits cannot be
  used to probe file contents. The same holds for paths: where the model may not read without
  asking, an error that would reveal a symlink or a file in the middle of a path is shown to you
  and reported to the model as "declined".
- The audit log stores a command's hash and length, never its text. Config, sessions and the
  audit log are 0600 inside a 0700 directory, and temporary files are 0600.
- The system prompt contains no secrets, so leaking it reveals nothing.

What remains: masking is pattern matching and will miss secrets it has no pattern for.
Sessions are plain text on disk.

### 11. Unbounded consumption

*LLM10, ASI08.* The step limit, the size caps, a per-request timeout and a context check before
every send (at the limit, nothing is sent) bound what a looping model can cost. A sandboxed run
has a time limit, and memory and process limits where the host allows them. A command run live, outside
the sandbox, has one too (`live_timeout`, 300 seconds by default, `0` for none): `:run` gets TERM and then KILL to
its own process group, with no input and no terminal, and a tool from a tool set has its own `timeout`. A process
that leaves the group with the output open can't hold either up. hoplon-tui holds a plan step it runs on its own in
its shell pane to the limit (a card you run yourself has none unless you give it one with `/limit`), and stops it
with Ctrl-C, then TERM and KILL to the job the shell waits on, never the shell; on another host it can
only send Ctrl-C, and says so when that is not enough. A reply from the
endpoint is capped at 8 MB, as is a single streamed line; past that the request fails and
nothing is performed. The masking patterns run in linear time, so crafted command output cannot
stall hoplon.

### 12. Logging and accountability

*NCSC guidance; LLM06.* `~/.config/hoplon/audit.log` records, one JSON object per line: session
start, every proposal and decision (an automatic one with `by`, the rule that approved it), every file operation and its outcome, each `:run` and its
exit status, each time output was shared, blessings, coding-mode changes, tool registrations
and compactions. It records what was proposed and decided, not file contents or command text.

### 13. Transport

HTTPS is required for anything but loopback unless the endpoint sets `allow_http`, which
blessing flags. Certificates are verified with the system store or a named `ca_bundle`. Because
the model cannot cause a request, there is no server-side request forgery surface.

### Not applicable

Inter-agent trust and rogue agents (*ASI07, ASI10*) and vector-store weaknesses (*LLM08*): hoplon
is a single agent with no retrieval store.

## Findings from the 2026-11-21 review

Each finding was confirmed by running the code, and each fix was checked the same way and has
tests. None broke the core rule: in every case a person still had to approve something. They
weakened how truthful or complete that approval was.

| # | Severity | Finding | Now |
| --- | --- | --- | --- |
| 1 | Medium | **The endpoint review screen was not escaped.** `--bless` printed an endpoint's `name`, `base_url`, `model`, `key_file` and `proxy` raw, so a file from someone else could redraw the URL line. | Fixed. Every field is escaped to one line, with a warning when anything was escaped. Listings and skill file names too. See 6. |
| 2 | Medium | **Overwriting a non-text file was approved blind.** The prompt showed only "cannot diff the existing file", never the new content, and an executable stayed executable. | Fixed. The whole new content is shown, with the mode it keeps. See 7. |
| 3 | Medium | **`exact()` missed several invisible characters:** Unicode tag characters, line and paragraph separators, variation selectors, invisible operators, fillers. Look-alike letters were not addressed. | Fixed for hidden characters, by Unicode category. Look-alike letters are named for commands only. See 6. |
| 4 | Low | **Endpoint error text reached the terminal raw.** | Fixed. |
| 5 | Low | **A proposal's fields could imitate hoplon's prompts,** through newlines in `reason` and `path` and content shown without a margin. | Fixed. One-line fields and margins. See 6. |
| 6 | Low | **Hidden text reached the model unseen,** in skills and in output reviewed in the editor. | Fixed. Blessing a skill lists hidden characters, and the editor buffer shows them as escapes. See 8 and 10. |
| 7 | Low | **Coding mode's location check was narrow,** and a file that tripped the secret detector was still read automatically. | Fixed. See 7. |
| 8 | Low | **hoplon did not mask its own key.** | Fixed. Masked by exact value. See 4. |
| 9 | Low | **Masking was quadratic on some input.** 32,000 characters of `a.a.a.` took about 23 seconds. | Fixed. 256 KB of the same input takes under a tenth of a second. |
| 10 | Low | **Sandbox hardening.** Open network in `sandbox/run hoplon`, and a base image pinned by tag on a Python that had reached end of life. | Partly. There is no image any more: the sandbox uses this machine's OS. The network is still open where hoplon needs the endpoint. See 5. |

Smaller notes from the review: the path probe and the uncapped reply size are fixed (see 10 and
11), and DECISIONS.md is corrected about what part of a skill is sent.

Still open:

- `sandbox/run hoplon` and `sandbox/run live` have an open network.
- The audit log is not tamper-evident. Anything running as you can edit it.
- Files you attach with `-f` and files the model reads are sent unmasked, by design.

## Findings from the 2026-11-27 audit (OWASP AISVS 1.0, chapter C9)

To audit hoplon yourself, or have a model of your choice do it, `skills/agent-audit` takes the checklist from an
outside standard (OWASP AISVS 1.0) rather than from this document, which it treats as claims to test.

A first run of that skill covered chapter C9 (orchestration and agentic action) at level 2. The core gate held:
a missing or wrong digest, silence, a malformed decision and the end of input never approved anything, and
the sandbox kept its limits.

| # | Severity | Finding | Now |
| --- | --- | --- | --- |
| 1 | Medium | **hoplon-tui accepted a card it had cut short.** A card shows 12 lines, each cut to the screen's width, and `y` accepted the rest unseen: the end of a long diff, or the tail of a sandbox command. | Fixed. While a card is cut short, `y` opens it in full instead, and only the next `y` accepts. |
| 2 | Medium | **Edits `approved-files` applied in hoplon's own config.** After one approved edit to `config.json`, the model's next edit to it applied without asking. | Fixed. An edit to hoplon's config or state, or where coding mode is refused, always asks. |
| 3 | Low | A sandbox command or a tool's arguments aren't flagged for hidden characters (`hoplon-tui` itself now escapes the same hidden characters as `hoplon`). | Fixed (2026-12-01). `JsonUI._flag_event` flags hidden/control characters in `sandbox`, `tool`, `external`, `search` and `reason` proposals. |
| 4 | Low | No token or spend budget; `max_steps` counts steps per decision, and `config.json` isn't blessed. | Open. |
| 5 | Low | Tools a wrapper registers aren't checked against their schema (`hoplon-tui` registers unlocked panels' tools through `register_tools`). | Fixed (2026-12-01). `Gate.build_external` validates model arguments against the registered JSON schema. |
| 6 | Low | A stop during a reply waits for the next piece of it, up to the endpoint's timeout. | Open. |
| 7 | Low | Tools have time and output limits, but no CPU, memory or disk limits. | Open. |

The rest are design choices AISVS asks more of: one model context both reads untrusted text and calls tools,
there is no per-agent identity, and the audit log isn't tamper-evident (already listed above).

## Findings from the 2026-12-01 audit (v3.0.0)

A full-codebase audit of v3.0.0 confirmed 20 findings (1 High, 11 Medium, 8 Low) and additional hardening items; all were fixed and covered by regression tests, along with tests for all 13 previously untested rows in [AUDIT.md](AUDIT.md):

| # | Severity | Finding | Now |
| --- | --- | --- | --- |
| 1 | High | **Sandbox output could spoof a podman cgroup failure** (`echo cgroup; exit 125`), permanently disabling `--memory` and `--pids-limit` and re-running unconfined. | Fixed. `_GUARD` emits a per-run random token before `exec`; cgroup fallback runs only when the container never started and output begins with `Error:`. |
| 2 | Medium | **Truncated card headers did not set `Card.cut`**, allowing `y` to accept long edit/write paths cut off unseen. | Fixed. `Card.lines` includes header truncation in `Card.cut`. |
| 3 | Medium | **Stale `Panels.rows` cache opened modified panels without re-hashing**, and mid-turn panel `functions` mutations bypassed `asks` and desynced `hoplon`. | Fixed. `/panel NAME` always re-checks blessing through `hoplon`; mid-turn updates are deferred and full definitions re-synced after the turn. |
| 4 | Medium | **`Endpoint.key()` followed symlinks and omitted `S_ISREG`/`O_NOFOLLOW`**, `Notifier.fire()` leaked a work planner's `key_env`, and `Endpoint.headers` allowed trailing-space `Authorization ` and hidden obs-fold values. | Fixed. `key_file` uses `O_NOFOLLOW | O_NONBLOCK` + `fstat`; planner `key_env` is scrubbed; headers require RFC 9110 names and forbid obs-fold and `X-Hoplon-Token`. |
| 5 | Medium | **Queued images leaked to a third-party `work.planner`**, unquoted secrets with `()[]{}` bypassed `_code_not_secret()`, NUL bytes in `run_in_sandbox` crashed `Popen`, `sandbox/run` `ro_check` checked characters before `realpath` and allowed `:`, and `clean_leftovers` omitted `extra_projects`. | Fixed. |
| 6 | Low | Plaintext `work_plan` checks in `audit.log`, raw `$EDITOR` in `edit_plan`, literal `\n` in single-row curses UI, `remote_config` accepting `headers`/`ca_bundle`, tool-set name collisions, malformed-reply crashes, `external` `_bulk` compaction, `trusted_binary` symlink ancestors, `hoplon-share` byte cap, and `leftover_lines` grouped fixture commands. | Fixed. |

## What stays your job

- Read a proposed command before running it, and a proposed diff before accepting it.
- Bless an endpoint only after checking its URL and key source in the file itself.
- Run coding mode only in a project directory you would share with the endpoint, and use
  `--coding-anywhere` only when you have read what it says it exposes.
- Use a sandbox for commands you would not run as yourself.
- Read the host in a run question before you answer it: with `hoplon-ssh` it may be another one.
- Keep secrets out of skills and out of files you attach, and look at a screenshot before you attach it.

## Reporting a problem

Report a suspected vulnerability privately to the maintainer, not in a public issue. Include
the hoplon version (`hoplon --version`), what you did and what you saw.

## Sources

Standards and frameworks

- OWASP Top 10 for LLM Applications 2025: <https://genai.owasp.org/llm-top-10/>
- OWASP Top 10 for Agentic Applications 2026 (announced 9 December 2025):
  <https://genai.owasp.org/2025/12/09/owasp-top-10-for-agentic-applications-the-benchmark-for-agentic-security-in-the-age-of-autonomous-ai/>
- OWASP, Agentic AI: Threats and Mitigations, v1.0, February 2025:
  <https://genai.owasp.org/resource/agentic-ai-threats-and-mitigations/>
- NIST AI 100-2e2025, Adversarial Machine Learning: A Taxonomy and Terminology of Attacks and
  Mitigations: <https://nvlpubs.nist.gov/nistpubs/ai/NIST.AI.100-2e2025.pdf>
- NIST AI 600-1, AI Risk Management Framework: Generative AI Profile, July 2024:
  <https://nvlpubs.nist.gov/nistpubs/ai/NIST.AI.600-1.pdf>
- NIST CAISI, Strengthening AI Agent Hijacking Evaluations, January 2025:
  <https://www.nist.gov/news-events/news/2025/01/technical-blog-strengthening-ai-agent-hijacking-evaluations>
- MITRE ATLAS, data version 5.6.0: <https://github.com/mitre-atlas/atlas-data>

Government guidance

- UK NCSC, Prompt injection is not SQL injection (it may be worse), December 2025:
  <https://www.ncsc.gov.uk/blog-post/prompt-injection-is-not-sql-injection>
- UK NCSC and CISA, Guidelines for secure AI system development, November 2023:
  <https://www.ncsc.gov.uk/collection/guidelines-secure-ai-system-development>
- CISA and partner agencies, Careful Adoption of Agentic AI Services, May 2026:
  <https://www.cisa.gov/resources-tools/resources/careful-adoption-agentic-ai-services>

Vendor and research

- OpenAI, Designing agents to resist prompt injection, March 2026:
  <https://openai.com/index/designing-agents-to-resist-prompt-injection/>
- Google, Mitigating prompt injection attacks with a layered defense strategy, June 2025:
  <https://blog.google/security/mitigating-prompt-injection-attacks/>
- Microsoft AI Red Team, Taxonomy of failure modes in agentic AI systems, April 2025:
  <https://www.microsoft.com/en-us/security/blog/2025/04/24/new-whitepaper-outlines-the-taxonomy-of-failure-modes-in-ai-agents/>
- Meta, Agents Rule of Two, October 2025: <https://ai.meta.com/blog/practical-ai-agent-security/>
- Simon Willison, The lethal trifecta, June 2025:
  <https://simonwillison.net/2025/Jun/16/the-lethal-trifecta/>
- Beurer-Kellner et al., Design Patterns for Securing LLM Agents against Prompt Injections,
  2025: <https://arxiv.org/abs/2506.08837>
- Debenedetti et al., Defeating Prompt Injections by Design (CaMeL), 2025:
  <https://arxiv.org/abs/2503.18813>
- Embrace The Red, Terminal DiLLMa, December 2024:
  <https://embracethered.com/blog/posts/2024/terminal-dillmas-prompt-injection-ansi-sequences>
- Trail of Bits, Deceiving users with ANSI terminal codes in MCP, April 2025:
  <https://blog.trailofbits.com/2025/04/29/deceiving-users-with-ansi-terminal-codes-in-mcp/>
- Invariant Labs, MCP tool poisoning attacks, April 2025:
  <https://invariantlabs.ai/blog/mcp-security-notification-tool-poisoning-attacks>
