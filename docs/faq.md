# FAQ

Short answers, each with a link to where it is explained in full.

- [Getting started](#getting-started)
- [Endpoints and models](#endpoints-and-models)
- [Approvals](#approvals)
- [Work sessions](#work-sessions)
- [The sandbox](#the-sandbox)
- [Sub-agents](#sub-agents)
- [Memory](#memory)

## Getting started

### What do I need to install?

Python 3.10 or newer, and nothing else: hoplon uses only the standard library, so there is nothing to
`pip install`. If your `python3` is older, hoplon runs itself with a newer `python3.1x` from your
`PATH`. hoplon-tui adds tmux 3.2 or newer. For the model's sandbox you also need rootless podman or
Apptainer. See the [README](../README.md).

### Where do I put my API key?

In an environment variable, or a file only you can read. The endpoint file names one or the other
(`key_env` or `key_file`), never the key itself. `hoplon --new-endpoint` asks for the variable's name.
See [Endpoint fields](endpoints-and-profiles.md#endpoint-fields).

### How do I set a default profile?

Set `default_profile` (and `default_endpoint`, if you like) in `~/.config/hoplon/config.json`:

```json
{"default_profile": "coder", "default_endpoint": "work-llm"}
```

It is used whenever you don't give `-p`. See [Configuration](configuration.md).

### Where should I start hoplon?

In your project's own directory. That is the folder the model works in. Coding mode and the sandbox
are refused in your home directory, a directory above it, hoplon's own config and state directories (and directories
holding them, such as `~/.config`), and credential directories such as `~/.ssh`.

### How do I get a release, and which version am I running?

Releases are git tags named `hoplon-vX.Y.Z`. In your clone:

```bash
git fetch --tags
git checkout hoplon-v4.2.1
```

Check the tag's signature too, with the allowed keys in `.github/allowed_signers` (read from a
trusted copy, such as the one on `main`):

```bash
git -c gpg.format=ssh -c gpg.ssh.allowedSignersFile=<that file> verify-tag hoplon-v4.2.1
```

A release you downloaded from GitHub was checked by the release workflow, but `git verify-tag` is
the check you can make yourself.

`hoplon --version` says what is running: `4.2.1` on the release itself, `4.2.1+abc1234` on a later
commit, and `4.2.1+abc1234.dirty` when you have changes that aren't committed. So a version never
claims a release it isn't.

## Endpoints and models

### My model runs on another machine. How do I reach it?

hoplon runs on your machine. Reach the model's server through an ssh tunnel, and point an endpoint at
your end of it:

```bash
ssh -N -L 8000:127.0.0.1:8000 gpuhost
```

The endpoint's `base_url` is then `http://127.0.0.1:8000/v1`. To run the model's proposed commands on
another host, connect with `hoplon-ssh` in hoplon-tui's shell pane. See
[A model on another machine](hoplon-tui.md#a-model-on-another-machine).

### It says "no reply from … within 120 s". What do I do?

The server sent nothing back within the endpoint's `timeout`, which is 120 seconds unless you set it.
The server may be busy, or still working through a long conversation, which a local model can take
a while to read. To wait longer, raise `"timeout"` in the endpoint file (up to 3600 seconds), then
bless it again with `hoplon --bless` and the file's path. The error names the file.

### Can one profile use more than one model?

Yes, in three ways:

- **Model aliases.** An endpoint can name models `low`, `medium` and `high`, for you to switch
  between. See [Model aliases](endpoints-and-profiles.md#model-aliases).
- **A planner.** A work session can plan on a stronger model, and work through the items on the
  profile's own. See the next section.
- **Sub-agents.** The model can hand a task to another model. See [Sub-agents](#sub-agents).

## Approvals

### Why does it keep asking before it changes a file?

By default every edit, write and delete asks (`"edits": "ask"`). With `"edits": "approved-files"`, once
you approve a change to a file, later edits to that file apply without asking, for the rest of the
session. New files, hidden files and anything that looks like a secret always ask. `:edits` (`/edits`
in hoplon-tui) shows the files and switches the mode for the session. For changes that don't ask at
all, use a [work session](#work-sessions). See
[Endpoints and profiles](endpoints-and-profiles.md).

### It says the audit log can't be written, and everything asks

hoplon records every approval it makes on its own before acting on it. While it can't write
`audit.log` (a full disk, wrong permissions, something else where the file goes), it makes none: reads in
coding mode, offline sandboxed runs, a work session's edits and the rest ask you instead, and where
nobody can answer they are refused. Fix what the message names. The next record that is written ends
it; you don't have to restart. See [SECURITY.md](../SECURITY.md).

### Which files count as secrets, and can I see them before a run?

Files such as `.env*`, `.netrc`, private keys and keystores, directories such as `.aws` and `.ssh`, every
`.git` directory, and any file whose contents look like a secret, your endpoint's key included if it has 8 characters or more. They
are hidden from the sandbox, and reading or editing one asks. `:secrets` (`/secrets` in hoplon-tui, or
`hoplon --secrets` from the shell) lists what is hidden and why, so you can mark test fixtures that
hold no real secret before a run. See [Sandboxed runs](sandbox.md#sandboxed-runs).

## Work sessions

### How is my code safe when I use `/work`?

The model never works in your project. It works in a copy, and all that comes back is a branch,
which you review and merge yourself.

- **It works in a copy.** hoplon makes a new git repository under `~/.local/state/hoplon/work/`
  holding your last commit and nothing else. Your history, other branches and tags aren't in it, so a
  secret you once committed and then removed isn't either. Untracked files, such as a `.env` you never
  committed, aren't copied. hoplon won't start while tracked files have uncommitted changes, so the
  copy is exactly what you last committed.
- **Your files and your branch are never written.** Each item the model finishes is committed in the
  copy and fetched into a new branch, `hoplon/work-N`. That fetch is the only write hoplon makes to
  your repository, and it only ever adds to that branch.
- **You decide what is merged.** The model can't merge. At the end you see the commits and the diff
  stat, then merge (`m`), look at the diff first (`d`), or keep the branch (`k`) and `/merge` it
  later. git checks first: a merge that would conflict, or overwrite a change of yours that isn't
  committed, is refused and leaves everything as it was. A branch that changed a file on your
  read-only list isn't merged.
- **Nothing runs live on your machine.** In a work session the model can run commands only in the
  sandbox, with the network off for the whole session, on a throwaway overlay of the copy: a test
  can't leave anything behind or reach the internet.
- **git can't be turned against you.** hoplon runs every git command itself, with hooks, fsmonitor
  and signing off. The copy's git directory is out of reach of the file tools and the sandbox, and
  your repository's own config (its filters, hooks and includes) never applies to the copy. So
  nothing the model or a test writes can make git run a program on your machine.
- **Some files still ask.** Once you approve the plan, edits in the copy apply without asking, except
  to hidden and secret-looking files and `pyvenv.cfg`. Before you approve it, every edit asks. In a
  folder that isn't a git repository, a path the list doesn't mark writable asks too (see below).
- **Nothing is lost if something goes wrong.** If git fails, or a file the model wrote isn't in its
  commits (git ignores it, say), the copy is kept and hoplon says where it is.

What it doesn't cover:

- **Whether the work is right.** Passing tests mean only that the tests passed: the branch is for
  you to review.
- **Where your code goes.** The model reads your files to work on them, so they go to its endpoint,
  and to the planner's if that is another one. A work session keeps your files safe, not private
  from the model's server.
- **Your global git config.** Your global and system git config still apply in the copy, so a
  filter driver set there still runs.

More: [Work sessions](work-sessions.md), and the work-session section of
[SECURITY.md](../SECURITY.md).

### Why is a work session asking me to write a file?

Either the plan isn't approved yet (until it is, every edit asks), or the file is one that always
asks: a hidden file (a name starting with `.`), one that looks like it holds a secret, or a
`pyvenv.cfg`. Everything else in an approved plan applies without asking.

In a temporary tree (a folder that isn't a git repository) there is one more reason: the file isn't
on the list of writable paths. The list starts with the whole folder writable, so this happens when
you narrowed it, or the profile or the project did. hoplon then asks you, on a card: `y` allows that
file, `f` its folder, `n` leaves it read-only. `/work allow PATH` (`:work allow PATH` in the REPL) does
the same without waiting for the model. Only you can widen the list, never the model, and files that
keep their own rules (hidden, secret-looking, `.git`, memory files, `pyvenv.cfg`, the read-only list)
are never offered. See [Allowing a file during the
session](work-sessions.md#allowing-a-file-during-the-session).

### Do I need a git repository?

It helps, but no. In a git repository, commit first: hoplon needs your tracked files committed. In a
folder that isn't in one, hoplon offers two ways to start, and shows what each would hold before
anything is made:

- **A temporary tree:** a private snapshot of the files you choose. The whole folder is writable in it
  by default, since only the copy changes; you review the list first, and can narrow it, or set the
  profile's `work.writable` to `[]` to start from nothing writable. Copy its work back with `/merge`.
- **Git here:** `git init` in the folder and one commit, after which it is an ordinary repository.

See [Outside a git repository](work-sessions.md#outside-a-git-repository).

### Can a stronger model make the plan?

Yes. Set `planner` in the profile's `work`: `{"model": "big-model"}` for another model on the same
endpoint, or `{"endpoint": "other", "model": "big-model"}` for another blessed endpoint. The planner
makes the plan and reviews an item that gets stuck. The items run on the profile's own model. See
[Work sessions](work-sessions.md).

### How does a long session keep from running out of context?

Each plan item starts in a fresh context, with the task, the plan and what earlier items handed on,
not their conversations. Within an item, old file contents and command output are dropped once the
context is 40% full, and an item that still fills it carries on in a fresh one, with notes the model
writes first.

## The sandbox

### What do I need for the sandbox?

Rootless podman or Apptainer. With no `image` in the profile's `"sandbox"`, runs use this host's own
OS, so there is nothing to pull or build. With `"engine": "auto"`, the default, hoplon uses Apptainer
for a local `.sif` file or directory image, and otherwise prefers podman, falling back to Apptainer if
podman isn't installed. So where rootless podman isn't available, Apptainer works. See
[Sandbox](sandbox.md).

### How is the network turned off?

By the container: runs start with `--network=none`, plus `--http-proxy=false` on podman, and with the
proxy variables stripped on Apptainer. hoplon itself still reaches your endpoint: it runs on the
host, not in the sandbox. A run with network asks first, and says `NETWORK ON`.

### Can the sandbox see my home directory?

No. Your home directory, `/tmp` and `/run` aren't in the sandbox at all, and its `HOME` is its own
`/tmp`. With no image it sees your `/usr` and `/etc`, read-only, and a throwaway copy of the project.
Secret-looking files in the project are empty there.

### How can I tell what ran in the sandbox and what ran live?

Every command shows where it ran. 📦 marks a sandboxed step and 🌐 one with network: `📦run` is the
model's offline run, `📦🌐run` one with network, `📦work/📦run` one on a work session's copy, and `cmd`
is a command for your own shell. The shell pane's title says the same: `▲ LIVE: your shell on HOST`.
See [Sandbox](sandbox.md).

### Should I run hoplon itself in a container?

No, that isn't supported: inside one, hoplon can't start the model's sandboxed runs. The protection
that matters is around the model's runs, so run hoplon on the host. See
[Running hoplon itself in a container](sandbox.md#running-hoplon-itself-in-a-container-not-supported).

### Do panels and tool sets run in the sandbox?

No. Both run as you, outside the sandbox, which is why each must be blessed first. A tool set's tools
are fixed programs with the inputs you allowed. A `read` tool that uses no network runs without
asking, and a `write` tool asks every time unless you let it run without asking when you bless the
set. See [Tool sets](tools.md) and [Panels](panels.md).

## Sub-agents

### Can I use a sub-agent just to get a fresh context?

Yes. A sub-agent on the session's own endpoint and model starts without asking, with a context of its
own, so its research doesn't fill up yours. Ask for one in plain words, such as "ask a sub-agent to
find every place that parses the config". See [Sub-agents](endpoints-and-profiles.md#sub-agents).

### Does a sub-agent get its own copy of the project, like a work session?

A reading one doesn't need one: it can only read, list and search the project, and run things
offline in the sandbox. It can't write, delete, or run anything live, so it reports back and the main
model makes any change.

A sub-agent that writes is a separate thing: the model proposes it with `delegate_write` (coding mode
with a sandbox), and it always asks you first, on a card that is its plan: the task, the paths it may
write, the checks, the limits and the model. It works in its own copy, on its own `hoplon/work-N`
branch, and never in your checkout. What it did waits on that branch until you `/merge` it. See
[A writing sub-agent](work-sessions.md#a-writing-sub-agent).

## Memory

### Does hoplon remember anything between sessions?

Only what you approve. A memory is a short Markdown file: yours in `~/.config/hoplon/memory/`, or a
project's in `.hoplon/memory/`, which you can commit and share. The model proposes one and you accept,
edit or decline it. A memory someone else committed is used only after you bless it. The model sees a
one-line index of memories and reads one when it needs it. See [Memory](memory.md).
