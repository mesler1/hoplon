# Sandbox

hoplon sandboxes the model's own builds and tests (below). It doesn't support being run inside a sandbox itself:
see [Running hoplon itself in a container](#running-hoplon-itself-in-a-container-not-supported).

## Sandboxed runs

In coding mode the model can only propose commands, so you run every build and test yourself. A
profile can instead give it a sandbox, where it runs them itself and fixes what fails:

```json
{
  "name": "coder-py",
  "endpoint": "work-llm",
  "coding": true,
  "sandbox": {}
}
```

With no `image`, as here, runs use **this host's OS**: the container's root is an empty tree with your
`/usr` and `/etc` mounted read-only (and `/bin`, `/lib` and the like as your system has them), so the
model's builds and tests use the compilers, interpreters and libraries already installed here. There is
nothing to pull or build. Anything your user can read under `/usr` and `/etc` can be read in the run;
nothing else of the host is there: not your home directory, `/opt`, `/var`, `/srv` or `/mnt`.

To run in a container image instead, name it: `"sandbox": {"image": "localhost/myproject-dev:latest"}`
for podman, or a local `.sif` file or sandbox directory such as `"sandbox": {"engine": "apptainer", "image": "/opt/images/dev.sif"}`
for Apptainer. Use that when the project needs tools or a system the host doesn't have.

(Step by step, with hoplon-tui: [Sandboxed coding](hoplon-tui.md#sandboxed-coding).) The model then has a
`run_in_sandbox` tool. Each command runs in a rootless podman or Apptainer container:

- **On a throwaway copy of the project.** On podman the working directory is mounted at `/work` as an
  overlay; on Apptainer hoplon makes a private throwaway copy (up to 512 MB, never following symlinks
  and leaving secret-looking paths empty before bind-mounting over them) and mounts that at `/work`.
  Secret-looking paths are empty in the sandbox on podman too; a run's result names them, for you and
  the model, so a test that fails on one is understood rather than chased.
  The command can write anything, and every change is discarded when it ends. The only
  way the real project changes is an edit or write you approve. So a test run can't plant a git
  hook, a `Makefile` or a `conftest.py` that later runs on your machine.
- **Your read-only files stay read-only.** What your read-only list covers (the project's
  `.hoplon/read-only` and the profile's `read_only`) is mounted read-only over the copy, so a test that
  overwrites a reference output fails instead of passing on a changed file. A secret-looking file in a
  read-only folder is still hidden. A name with `:` or `,` can't be mounted, so the run is refused.
- **Nothing else of yours is writable.** A command can write its throwaway copy and its own `/tmp`,
  and nothing else of the host: not `..`, not the folder above the project by its real path, not a
  folder beside it, not the samples folder (`/fixtures`) or a module tree (both read-only), and in
  a work session not the copy's git directory or your repository (neither is in the sandbox). With
  `same_path`, the folders above the project exist only as empty, read-only mount points. The tests
  in `TestRealIsolation` try each of these in a real container (`TestRealApptainerIsolation`
  where Apptainer is installed).
- **Without your secrets.** Files that look like secrets are hidden: `.env*`, `.netrc`, `.npmrc`,
  `.pypirc`, `.git-credentials`, private keys and keystores, directories such as `.aws` and `.ssh`,
  every `.git` directory (its history holds every file ever committed, the hidden ones too, so git in a
  sandboxed run finds no repository), and any file whose contents look like a secret (including
  an endpoint key of 8 characters or more; only a file's first 256 KiB are looked at). Before the command runs, hoplon checks inside the container that each
  of them really is empty, and refuses to run it if one isn't. Virtual environments (directories
  with a `pyvenv.cfg`) and `node_modules` aren't scanned. A folder hoplon can't list (one you can enter but
  not read, such as `chmod 111`) is hidden whole, since what is in it can't be checked. Your home directory, `/tmp` and `/run`
  are not in the sandbox at all; its `HOME` is its own `/tmp`. `:secrets` (`/secrets` in hoplon-tui,
  `hoplon --secrets` from the shell) lists what this scan hides, and why, so you can mark test
  fixtures that hold no real secrets before a run; the first sandboxed run of a session says how many
  there are, once for each set of them.
- **Offline.** `--network=none` (with `--http-proxy=false` on podman, or `--net --network=none` and
  stripped proxy variables on Apptainer). Nothing can be downloaded, so the host (or the
  image) must already have the project's tools and dependencies, or the project a virtual environment.
- **Limited.** A time limit (`timeout`, default 300 s), a private `/tmp` (1 GB tmpfs on podman; a
  per-run `--workdir` on Apptainer), a read-only root, no capabilities and `no-new-privileges`
  (`--containall --cleanenv --no-home --no-mount bind-paths,cwd --no-privs` on Apptainer). It also
  gets memory (`memory`, default `"4g"`) and process (`pids`, default 1024) limits where the host
  delegates cgroups to you. Where it doesn't, such as a login without a systemd user session or an
  HPC node without user cgroup delegation, hoplon says so once and runs without them.

An offline run needs no approval: you see the command, then its exit code and output, and so does
the model. Ctrl-C stops it and ends the turn. Every run is in the audit log, by fingerprint.

**What the model is told.** Whenever someone can see what runs, the system prompt has a "Where
things are" section, built from how this session is set up: what its file tools see, whether
`run_in_sandbox` is there and what it can't see (the network, your home, secret-looking files, any of
this host but `/usr` and `/etc`, or none of it with an image; so Slurm and other cluster commands can't work there),
that commands it proposes and tools from tool sets run on the live system, and that it sees that
system only through what you share. So when a task depends on something live, such as logs, a
server or a cluster's tools, the model plans stand-ins first: a small sample you save into the
project, invented data, a fake server the test starts on `127.0.0.1`, or a stub command. In a
work session it is told the live system is out of reach for the whole session. This guides the
model; it enforces nothing, and the limits above hold whatever it is told.

**Seeing it in hoplon-tui.** The info panel's WHERE section has a line for each thing that runs or
changes, marked ⊡ (green) where it is isolated and ▲ where it is live:

- `model's runs`: the model's own builds and tests. `⊡ sandboxed · offline` (or `ONLINE`) with its
  image (or `this host's OS`), `⊡ RUNNING p3 · 12s` during a run, `can't run: …`, or `none` when the profile has no sandbox
  and the model's commands are only proposed.
- `your commands`: the commands you approve, which run in your shell. Usually `▲ this host, no sandbox`.
- `hoplon itself`: `▲ this host`, the usual way to run it, or its path when it is sandboxed:
  `📦🌐hoplon` under `sandbox/run` (see Run-location paths below).
- `project files`: `▲ yours, edits ask`; `▲ yours, some edits don't ask` once you have let edits to
  some files apply without asking; or `⊡ copy hoplon/work-3` during a work session, which changes a
  copy on its own branch.

The shell pane's title says the same about your shell: `▲ LIVE: your shell on HOST`, or
`⊡ your shell, inside the podman sandbox`.
A card names where approving it acts: `⊡→▲ your files` for an edit, write or delete (`⊡ the copy` in a work
session) and `▲ runs live` for a tool from a tool set; the arrow marks a crossing from what the model sees
to your side. A command or a sandboxed run shows its run-location path below hoplon: `cmd` for a
command for your shell, `📦run` for the model's sandboxed run, `📦🌐run` for one with network, and
`📦work/📦run` for one on a work session's copy. A run waiting for you to approve its network also
says `NETWORK ON`. Opening a card (`v`) shows the whole path, hoplon's first: `📦🌐hoplon/📦run`. The
REPL puts the same tags before each proposal, with the whole path.

**Run-location paths.** Each step of a path is a place something runs, inside the one before it.
📦 marks a sandboxed step, and 🌐 right after it marks one with network; a step without 📦 is live,
and no 🌐 means no network. A terminal without UTF-8 shows `(s)` and `(s+net)` instead. The path
travels in the `HOPLON_WHERE` variable: `sandbox/run hoplon` adds `📦🌐hoplon` to it (hoplon needs the
network to reach the model), `sandbox/run shell` adds `📦shell` (`📦🌐shell` with `--net`), a hoplon
started anywhere else adds `hoplon`, and each of the model's runs gets hoplon's path with its own step
added, so a hoplon inside one knows where it is. It is an indicator, like the rest of this section:
anything can set the variable. When hoplon only detects a container (`/run/.containerenv`) without
the variable, it takes it to have network.

tmux's status line shows hoplon's path (`📦🌐hoplon`) when hoplon itself is sandboxed, `⊡ model's runs sandboxed` when
only the model's runs are, `▲ no sandbox` otherwise, and `⏵ sandbox p3 12s` during a run. A running card counts its seconds,
and the conversation column's `sandbox` tab (`/view sandbox`, `Alt+v`, or click the tab bar) shows masked output live
(with a `⏵` badge on the tab while a run is going) and keeps earlier runs in its scrollback. Ctrl-C on an
empty input, or `/stop`, stops the run: hoplon-tui sends hoplon the `stop` message (an older hoplon
without it gets a SIGINT). `/sandbox` prints all of it, with the image or host OS, network and limits.

**The network switch.** `:network on` (or the JSON `network` message) gives the sandbox the
network for this session; `:network off` takes it away, and a new session starts as the profile
says (`"network": true` starts it on, which blessing flags). While it is on, **every sandboxed
command asks first**, because code that can read the project and reach the network could send the
project anywhere.

**Real samples (`/fixtures`).** Sometimes a stand-in won't do: a parser should see real log lines.
The model can't fetch them; it asks with `request_samples`, which shows a `▲→⊡ samples requested`
card (what it needs, the file names its tests will read, and a command you could use to make them)
and ends its turn. It never runs anything for this. You make the files on your side, scrub
anything private, and then:

- `/fixtures add FILE…` (`:fixtures add` in the REPL) copies them, regular files only, into a
  private folder (mode 0700, files 0600) **outside the project**:
  `~/.local/state/hoplon/fixtures/PROJECT-HASH/JOB/`, where JOB is the session. The root can be
  changed with `fixtures_dir` in config.json; a root inside the project, or one that is or holds
  your home directory, is refused.
- `/fixtures use` runs the secret checks (secret-looking names, contents hoplon would redact,
  links and other non-regular files) and, if nothing is flagged, asks you to approve exactly the
  files listed, by a digest of their names, sizes and contents. Flagged files can't be approved:
  scrub or replace them.
- Once approved, each sandboxed run mounts the folder read-only at `/fixtures`, and the model is
  told they are there and to commit only invented data. Before each run hoplon checks the files
  still match what you approved; if anything changed, the approval is dropped and the run doesn't
  happen until you approve again.
- `/fixtures` lists the folder; `/fixtures drop` withdraws the approval; `/fixtures clear` deletes
  the folder. The approval lasts while hoplon runs. The folder stays until you clear it, or until
  a work session that used it ends.

Test output from those runs goes to the model, so an approved sample may reach the model endpoint:
that is what the approval question says. The info panel's WHERE section has a `samples` line.

**Not in your home directory.** The sandbox never runs where coding mode is refused (your home
directory, a directory above it, `~/.ssh` and other credential directories, hoplon's config
directory), even with `--coding-anywhere`: the copy would hold everything there, and offline runs
don't ask. `run_in_sandbox` is then not offered, and the banner says why. Start hoplon in the
project's own directory.

An image is used as it is (never pulled: `--pull=never` on podman, and remote schemes like `docker://`
or `oras://` are refused on Apptainer); pull or build it yourself. Both podman and Apptainer are
supported (`"engine": "podman"`, `"apptainer"`, or `"auto"`). With `"auto"`, hoplon uses Apptainer
for local `.sif` or path images and otherwise prefers podman, falling back to Apptainer if podman is
not installed.

**Matching your environment (`modules` and `same_path`, opt-in).** On a cluster or workstation where
builds need toolchains loaded with `module load` (Lmod, Environment Modules, EasyBuild), a profile's
`"sandbox"` can opt in to two settings (both `false` by default, or switched on for one session with
`-m` / `--modules` and `--same-path` on `hoplon` or `hoplon-tui`):

- `"modules": true` (`-m` / `--modules`): detects loaded module package trees from `PATH`,
  `LD_LIBRARY_PATH`, `LIBRARY_PATH`, `CPATH`, `C_INCLUDE_PATH`, `CPLUS_INCLUDE_PATH`,
  `PKG_CONFIG_PATH`, `CMAKE_PREFIX_PATH`, `MANPATH`, and `HOPLON_MODULE_ROOTS` (colon-separated whole
  trees such as `/apps`). Each directory is checked (never `$HOME`, `/proc`, `/sys`, `/dev`, `/run`,
  world-writable directories, or sandbox-owned mountpoints), mounted read-only at its own path, and
  only search-path entries inside `/usr`, `/etc`, or those mounted trees (plus root variables such as
  `EBROOT*`, `MKLROOT`, `CUDA_HOME`) are passed into the container. With a container image, module
  trees are mounted only if the user opted in and work when the image's OS matches the host's.
- `"same_path": true` (`--same-path`): mounts the project (or in a work session, the private copy) at
  the project's own host path instead of `/work` so compiler errors, stack traces, and generated paths
  match outside the sandbox.

What was mounted and which variables were passed appear on the info panel (`WHERE`) and in `:sandbox`
/ `/sandbox`. Offline isolation, secret masking, throwaway copies, and limits stay unchanged.

**Opening a shell in the model's sandbox (`:sandbox shell` / `/sandbox shell`).** To inspect what
the model's builds and tests see, you can start an interactive shell in the exact same container as
`run_in_sandbox`:

- In the REPL: `:sandbox shell`
- In `hoplon-tui`: `/sandbox shell` (opens in a tmux popup, using the session's current network
  setting, module trees, `same_path`, active work-session copy, and approved samples)
- From a terminal: `hoplon --sandbox-shell [-p PROFILE] [-m] [--same-path]`

Only the user can start it — the model has no tool for it. It runs the same throwaway copy, secret
masking (`_SHELL_GUARD` verifies every hidden path is empty before starting the shell), read-only
root, and offline/network setting as `run_in_sandbox`, mounts your [read-only files](endpoints-and-profiles.md)
read-only (the profile's list, `.hoplon/read-only` and what you kept for the project; `/sandbox shell` adds this
session's marks), and records `sandbox_shell` /
`sandbox_shell_exit` in the audit log. Changes made inside it are discarded when you exit.

## Command lines on a shared host

On a machine you share, such as an HPC login node, every user can usually read every process's command
line (`ps`, `/proc/PID/cmdline`); only its environment and open files are yours alone. So hoplon keeps
commands off command lines:

- `:run` hands your shell the command in a private file that is already deleted (`$SHELL /dev/fd/N`),
  not as `$SHELL -c COMMAND`.
- A sandboxed run passes the command to podman in its environment (`--env=HOPLON_CMD` with no value
  takes podman's own; Apptainer gets `APPTAINERENV_HOPLON_CMD`), and the shell in the container reads
  it from a file in the container's own `/tmp` (`/bin/sh /tmp/.hoplon-command-PID`), not `sh -c`.
  A rootless container's processes are ordinary processes on the host, so that matters too.
- A work session's commit messages go to git on its input (`git commit -F -`).
- hoplon-tui pastes a command into the shell pane through a tmux buffer it fills from its input.

What a command starts still shows its own arguments: in `grep pattern file | sort`, anyone can see
`grep pattern file`, whoever started it. Nothing short of the host hiding processes can change that, so
keep secrets out of commands: put them in a file or a variable instead. Tool sets run their programs with
their arguments, too. If `/proc` is mounted with `hidepid`, other users can't see your processes at all;
when it isn't, `/sandbox` (`:sandbox`) says so.

## Running hoplon itself in a container (not supported)

**This is not a supported way to run hoplon.** From inside `sandbox/run hoplon` hoplon can't start the model's
sandboxed runs (rootless podman can't start in that strict container), so every sandboxed run fails and a work
session can't check anything. hoplon says so at start (the banner, `hello`, hoplon-tui) and `Sandbox.problem()`
reports it, so the model's sandbox shows as unavailable up front. The protection that matters is around the model's
runs ([Sandboxed runs](#sandboxed-runs)): run hoplon on the host.

It is kept for those who want hoplon's own process contained anyway, and for running the tests. `sandbox/run` runs
hoplon or its tests in a rootless podman container made from this machine's own OS. There is no image to build or
pull: the container's root is an empty tree with your `/usr` and `/etc` mounted read-only, so it uses
the Python and editor you already have. Your home directory is not in it. The container is read-only
and has no capabilities. Only `/work` is writable. It uses its own hoplon config, never your real
`~/.config/hoplon`.

```bash
sandbox/run tests          # offline suite, --network=none
sandbox/run selfcheck      # the live test's harness against a fake endpoint, --network=none
sandbox/run live ~/.config/hoplon/endpoints/work-llm.json   # live test; needs the endpoint's key variable
sandbox/run hoplon -e NAME  # interactive, with ./sandbox-work mounted at /work (unsupported: see above)
sandbox/run shell [--net]  # a bash in the same sandbox: no network unless --net, no key variable
```

`sandbox/run` documents a small contract at its top: what is mounted where, which variables pass
in, and `HOPLON_SANDBOX=<name>`. Your own sandbox can replace podman by following it. hoplon shows
where commands run: the REPL banner, the `:run` confirmation and result line, the `hello` event, and
the audit log all say **inside the <name> sandbox** or **OUTSIDE any sandbox**. That is an
indicator, not a guarantee. It comes from `HOPLON_SANDBOX` or podman's or docker's marker file.
`HOPLON_SANDBOX=none` says hoplon is not in one, whatever the marker files say: for a container where
podman does work, and for the test suite's fake runner under `sandbox/run tests`.

Inside `sandbox/run hoplon` the REPL marks itself so you can tell: the prompt is `(sandbox) > `, the
banner's second line is in bold (`IN THE PODMAN SANDBOX: /work = <host path>, no host home`), and
`:sandbox` says where hoplon and your commands run, the working directory, the config directory and
whether the network looks available. The banner's next line, `[!] hoplon is running inside a podman container, which is
not a supported way to run it`, is the notice described above; it is the same wherever hoplon finds it is in a container
(`HOPLON_SANDBOX`, `/run/.containerenv` or `/.dockerenv`), and `hello` carries it as `unsupported`. Outside a sandbox the prompt is the plain `> ` and the banner says
**OUTSIDE any sandbox**. `sandbox/run shell` opens a bash in the same sandbox, with the prompt
`[sandbox:podman /work] DIR$` in reverse video and a banner saying what is mounted. It has no network
unless you pass `--net`, and the key variable is never passed in.

`sandbox/run hoplon` keeps its own config in `~/.local/share/hoplon-sandbox/config`; put and bless
endpoints there, and set `HOPLON_KEY_ENV` to the key variable to pass in.

| Variable | Meaning |
| --- | --- |
| `HOPLON_SANDBOX_WORK` | Host directory mounted at `/work` (default `./sandbox-work`). |
| `HOPLON_SANDBOX_PYTHON` | The Python to run inside (default `python3`). It must be under `/usr` or a directory you add. |
| `HOPLON_SANDBOX_RO` | More host directories to mount read-only at the same path, colon-separated, for a Python or editor outside `/usr`. Refused: your home directory itself (a folder in it is fine); credential folders such as `~/.ssh` and hoplon's own config and state folders, with anything in or containing one; and anything under `/tmp`, `/var/tmp`, `/run` or `$XDG_RUNTIME_DIR`. |
| `HOPLON_SANDBOX_HOOKS` | Directory of sandbox hooks (default `~/.local/share/hoplon-sandbox/hooks`). See [Hooks](hooks.md). |

Anything your user can read under `/usr` and `/etc` can be read inside the sandbox, and
`sandbox/run hoplon` has network access, since hoplon has to reach the endpoint. `sandbox/run shell`
does not, unless you pass `--net`.

## Leftovers

Isolation leaves things behind: samples folders, work session copies kept after a problem, the
`hoplon/work-N` branches in your repositories, a sandbox container or temp file left by a crash,
hoplon-tui's private folders and tmux servers. `hoplon --leftovers` (`:leftovers` in the REPL,
`/leftovers` in hoplon-tui) lists everything of these that is still there, with its size and age,
whether it is in use, why it is likely stale, and the exact command that removes it. A running hoplon-tui's tmux
server is listed with its conversation, its folder and the command that attaches to it
([If the connection drops](hoplon-tui.md#if-the-connection-drops)):

| What | Where | Likely stale when |
| --- | --- | --- |
| samples folder | `fixtures_dir` (`~/.local/state/hoplon/fixtures`) | the hoplon that made it has exited |
| work session copy (or a writing sub-agent's) | `~/.local/state/hoplon/work` | its session has ended |
| temporary tree | `~/.local/state/hoplon/scratch` | its session has ended (never marked safe: it holds work that wasn't copied back) |
| `hoplon/work-N` branch | each repository a work session ran in, and the current one | it is merged into your current branch |
| sandbox container | `podman ps -a`, named `hoplon-PID-…` | the hoplon that started it has exited |
| temp file or folder (yours) | `$TMPDIR`, `hoplon-*` | it is over an hour old and none of your processes holds it |
| hoplon-tui folder, tmux server | `$XDG_RUNTIME_DIR/hoplon-tui.*` (else `$TMPDIR`, else `/tmp`; one made on another host is never called stale), `/tmp/tmux-UID/hoplon-tui-*` (tmux's own folder: `$TMUX_TMPDIR`, else `/tmp`) | nothing answers on its socket |

Each copy and temporary tree records which agent made it (`main`, or a writing sub-agent's id), whether it
was a work session or a writing sub-agent, and the session; `:leftovers` names the sub-agent. A copy is also
not marked safe while its files hold changes that were never committed (a hoplon killed mid-run leaves such
changes), or files git ignores (`git status` doesn't show them, and hoplon never commits them, so saving
does not keep them: the notice counts them and the copy stays until you have looked), not only while it holds
commits its branch lacks.

Some temp files can hold what you saw or typed: editor buffers you reviewed a command or plan
in, memories being edited, hoplon-tui's raw and plain-text pager folders, and `:sh` captures. One that a
process of yours still holds (it names it, works in it or has it open) is listed as in use and never removed;
where hoplon can't look (no `/proc`), none is marked safe. Many alike (old tmux sockets, say) are listed as one entry with one
command.

`hoplon --clean-stale` (`:leftovers clean`, `/leftovers clean`) removes the stale ones it can
remove safely, after showing them and asking, and logs each in the audit log. It never removes
anything in use, a branch that isn't merged (that is your work to review, then merge or
delete), or a work copy holding commits its branch doesn't have; those are marked `!` with what
to do instead, such as the `git fetch` that keeps the commits. Everything is looked at again just
before it is removed, so what changed since the listing is left alone.

**After a crash.** When hoplon starts for you to talk to (the REPL, or hoplon-tui; not with a prompt on the
command line), it looks for work session copies and temporary trees whose hoplon is gone, and says so in one
notice: how many, which project and branch, which agent made each, and whether each holds commits its branch
lacks or changes that were never committed. A copy whose hoplon is still running is never mentioned. Then it
offers: `s` saves the work of all (or the numbers after it) to a new branch of the project, `r` removes the
ones that are safe, anything else leaves them. In hoplon-tui the notice names `/leftovers save` and
`/leftovers clean`. Saving fetches the copy's last commit into `hoplon/work-N-kept` (`-kept-2` and so on: no
existing branch is replaced), after committing, in the copy, whatever was changed and never committed (as
hoplon, saying so in the message). A writing sub-agent's copy records the list it was held to: only what that
list marks `w` is committed, as while it ran; any other changed file is left out, listed in the answer and the
audit record, and stays in the copy as it was until you remove it (so such a copy is not marked safe). If the
list can't be read, hoplon commits nothing for it and says so, with the `git fetch` that keeps its commits. Saving removes nothing; once all its work is on a branch the copy is safe to remove,
and removing asks first. A temporary tree is never saved or copied back by hoplon: the notice says where it is
and how to look. The `-kept` branches are yours (look with `git log`, merge, or delete with `git branch -D`); `:leftovers` does not list them. The audit log records each save (`leftover_saved`) and removal (`leftover_removed`).
