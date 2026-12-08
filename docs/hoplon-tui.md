# hoplon-tui

hoplon-tui runs hoplon in tmux panes beside your own shell: the conversation, an info panel, and the shell (Ctrl-` shows or hides it). `/help` lists its commands.

![The conversation on the left, with a read and an edit the model asked for, the info panel on the right, and the prompt pane below](images/tui-done.png)

## Sessions

Every conversation is kept in a saved session, so it can be picked up again. `-S NAME` starts or
resumes the one you name; without it, hoplon-tui makes up a new name such as `tui-k7f3qa`. When you
quit, it prints the command that resumes it:

```
Resume this conversation: hoplon-tui -S tui-k7f3qa
```

It prints that only once something was said, so there is a session to resume. `hoplon --list-sessions`
lists them all.

With `--remote` it works the same way, and the session is kept here, on your machine, not on the host: hoplon
there gets the saved conversation when it starts and sends every save back, and hoplon-tui writes it here. The
resume command it prints includes `--remote`. A remote session is marked with the host and user it ran as, and is
only ever sent back to that host as that user: hoplon-tui refuses to resume a local session on a host, or one host's
session on another, and plain `hoplon -S` refuses to resume a remote one here, so a conversation never reaches a
machine it didn't come from. `hoplon --list-sessions` shows where each remote one ran.

`--no-save` keeps nothing of the conversation on disk: no session is written, and nothing is printed
to resume. `{"save_sessions": false}` in `~/.config/hoplon/tui.json` makes that the default; `-S NAME`
still saves to the session you name.

## While hoplon is replying

You can keep typing while hoplon works. A message waits, marked `queued`, and goes when the reply ends.
Commands that only look answer at once, even mid-reply: `/skills`, `/tools`, `/panels`, `/edits`,
`/memory` and `/memory show`, `/leftovers`, `/fixtures`, `/model` (the list), `/log`, `/network`,
`/compact auto`, `/raw` and `/system`, and everything hoplon-tui answers itself (`/help`, `/files`,
`/copy`, `/view`, `/audit` and the rest). Commands that change something, such as `/model NAME`,
`/coding on`, `/network off`, `/clear`, `/compact`, `/skill`, `/tools NAME on`, `/attach`, `/merge` or
`/work TASK`, never change the session halfway through a reply: they wait in line with the messages typed
meanwhile, marked `queued: runs when the current reply ends`, and run in the order you typed them. A
message starts a turn, so whatever was typed after it waits for that turn to end too. Ctrl-C (or `/stop`)
stops the reply; `/work end` ends a work session's turn and then the session.

## Sandboxed coding

`--coding` alone lets the model read and edit the project, but every build or test is only proposed: you
run it. To let the model run them itself, in a container, give it a profile with a sandbox:

You need rootless podman. No image: by default the runs use this host's own OS, with `/usr` and `/etc`
read-only, so the tools you have installed are the ones the tests use.

1. **A profile with a sandbox**, in `~/.config/hoplon/profiles/coder-box.json`:

   ```json
   {
     "name": "coder-box",
     "endpoint": "work-llm",
     "coding": true,
     "sandbox": {}
   }
   ```

   `"image"` runs in a container image instead, for tools the host doesn't have; the runs are offline and
   never pull, so pull or build it first. `timeout`, `memory`, `pids` and `network` are optional; see
   [Sandboxed runs](sandbox.md#sandboxed-runs).
2. **Bless it:** `hoplon --bless ~/.config/hoplon/profiles/coder-box.json`. It shows the coding grant and
   what the sandbox runs on.
3. **Start it in the project's directory**, not your home directory (the sandbox is refused there):

   ```bash
   cd ~/src/myproject
   hoplon-tui -p coder-box
   ```

The info panel's WHERE section then says `model's runs ⊡ sandboxed · offline` with `this host's OS` (or the image), and tmux's
status line says `⊡ model's runs sandboxed`. If it says `can't run:` instead, the rest of the line says
why (no podman, or a directory where coding mode is refused); a missing image is reported on the first run.
`/sandbox` shows what it runs on, the network and the limits.

The model's runs then happen on a throwaway copy of the project, offline and without files that look
like secrets, and don't ask: you see each command, its exit code and output. Edits to your files still
ask. `/network on` gives the sandbox the network for this session, and then every run asks. `/stop` (or
Ctrl-C on an empty input) stops a run. Commands the model proposes for your shell still run there, live,
and ask as always. When you run one, the shell pane prints a line above its output: a yellow
`── sandbox podman run p3 ──` when every part of the command starts a container (`podman`, `docker`, `nerdctl`,
`apptainer` or `singularity` with `run`, `exec` and the like, or `sandbox/run`), or when the shell pane is itself in a
sandbox, and a red `── live this machine p3 ──` otherwise. It goes by the command line alone: a script that starts
a container itself, such as `make test`, gets the red line. Yellow means a container was started, not that it is
locked down: check the command's own options for that. The line is not part of the output shared with the model,
and a hoplon-ssh session on another host gets none.

A container started any other way, by a command you typed or a script such as `make test`, shows in tmux's status
line instead: while `podman`, `docker`, `nerdctl`, `apptainer` or `singularity` is among the shell pane's foreground
processes, it says `⏵ podman in your shell · Ctrl-C there`. Ctrl-C in the shell pane stops it; `/stop` stops
the model's own sandboxed runs and a command run from a card, not one you typed. This too is only for a shell pane on this host. `/work` goes one step further: a work session changes a copy on its own branch, and you
review one diff at the end.



In hoplon-tui's shell pane, connect with `hoplon-ssh` instead of `ssh`:

```
hoplon-ssh -p 2222 me@login1.cluster      # ssh options as usual; no remote command
```

It is your own ssh (config, keys, agent) starting bash on that host with hoplon-tui's prompt hook,
so hoplon-tui follows each command there as it does here: `/run` sends a proposed command to that
host (the question says so, in red), `/share N` and the info panel show which host a command ran
on, and nothing is installed there. The session has a key of its own that never appears on a
command line or on screen; see SECURITY.md, section 7. Plain `ssh` still works, but hoplon-tui
can't follow it, and `/run` refuses while it runs.

## Remote mode

```
hoplon-tui --remote me@devbox --dir /srv/project                    # hoplon runs on devbox, in that directory
hoplon-tui --remote me@devbox --dir /srv/project --as svc           # ... as another user, through sudo -n
hoplon-tui --remote me@devbox -e work -p coder -- -J me@bastion     # a bastion; more ssh options after --
```

The screen, your endpoint's API key and your blessed configuration stay on your machine. hoplon runs on the
host, in PATH, as you or as `--as USER` (which needs `sudo -n -u USER` to work without a password there; the
launcher checks). The shell pane is a followed session on the same host, as the same user, in the same directory,
and says `disconnected from HOST` and offers to reconnect if it drops. Prefer ProxyJump (`-J`, or `ProxyJump` in
`~/.ssh/config`) to agent forwarding for a bastion: the connection never offers your agent to the host, and hoplon-tui
passes `-a` to ssh so a config file can't either.

What happens, before tmux starts (so a password or second factor is asked for in your own terminal):

1. `hoplon --remote-config` resolves `-e` and `-p` exactly as a normal start would (default endpoint and profile,
   blessing checks, a changed file is refused) and prints the endpoint and profile *without* `key_env`, `key_file`,
   `proxy`, `headers` or `ca_bundle`. The skills and tool sets in use (the profile's, or `default_skills` and
   `default_tools`, plus `-k`) go with their files, if they are blessed here; one that isn't is left out, with a
   message. On the host they are checked against the hashes blessed here, the tool sets' programs are looked for there
   (a command whose program is missing there is left out, as locally), and nothing blessed only on the host can be
   used. So the Slurm tool set's tools run on the cluster.
2. An ssh master connection (`ssh -M -S STATE/cm -fN`, then the host's checks: Python 3.10 or newer as the target user,
   `sudo -n` for `--as`, the directory) whose control socket lives in hoplon-tui's private 0700 state directory.
3. `tui/keyproxy.py` starts here on a Unix socket, with a random token on its stdin.
4. `ssh -O forward -R 127.0.0.1:0:STATE/kp.sock` opens a loopback port on the host that leads to that proxy.
5. The conversation pane runs hoplon there over the same connection: a short Python program reads hoplon's own source
   from stdin (it is too big for a command line), runs it, and hoplon then reads a config line (the endpoint, whose
   `base_url` is that loopback port, the profile and the token) and the usual protocol. Nothing is installed or
   left on the host, and it is always the same hoplon version as yours. What is sent is `hoplon --bundle`; the
   program hashes it as it arrives, and the conversation ends unless hoplon there names that same sha256.

The proxy accepts only `GET /v1/models` and `POST /v1/chat/completions` with the token, adds the key and the
endpoint's headers, and sends the request on through the endpoint's own TLS and proxy settings. On exit the proxy,
the forward and the ssh connection are closed; detaching tmux keeps the launcher running to hold them, so Ctrl-C there
ends the session.

You can see where it runs: the banner says `hoplon runs ON host AS user in dir` and the info panel's WHERE section
says `ON host AS user in dir` (both red as root), the header names the host, and the banner gives the audit log's path on the host (`hello`'s `audit`). The sessions,
audit log and `~/.config/hoplon` that hoplon uses are those of the user it runs as on the host; its endpoint is not
blessed there, because the blessing happened here. Test it against a SLES container with `tests/remote_sshd.sh test`, or against a real host of yours with
`HOPLON_TEST_REMOTE_HOST=me@devbox python3 -m unittest tests.test_remote.TestRealHost` (a turn, then a sandboxed run and a
stopped one if the host has rootless podman and `HOPLON_TEST_REMOTE_IMAGE`, default `docker.io/library/alpine:3`, pulled; it works in a
`mktemp -d` directory there and removes it).

Limits: the host's login shell must be POSIX-like, its sshd must allow remote TCP forwarding (`AllowTcpForwarding yes`
or `AllowTcpForwarding remote`, and not `DisableForwarding yes`; the launcher names `AllowTcpForwarding` if the reverse
forward is refused), and `python3`, `python3.13` ... `python3.10` is searched in that order for 3.10 or newer (SLES:
`zypper install python311`). With `--as USER`, narrow sudoers rules work without `NOPASSWD: ALL`: the launcher checks
`sudo -n -H -u USER -- python3*` directly (no `true`, `sh` or `test` needed) and uses that Python to check `--dir`;
allowing `python3*` and `bash` runs both hoplon and the shell pane as `USER` (if sudoers allows only `python3*`, hoplon
still runs as `USER` and the launcher prints a note that the shell pane needs `bash`). Password and second-factor (MFA)
prompts happen once at the ssh master before tmux starts; subsequent commands reuse the master socket with
`ControlMaster=no` and `BatchMode=yes`.
Another user of that host can reach the forwarded port, which is why the token matters (SECURITY.md).

## Files that look like secrets

In coding mode, reading a file that looks like it holds secrets asks first. If it doesn't (code
like `token = token.strip()` can look like a password), answer `a` (send it, stop asking) instead of `y` (send it once): hoplon
remembers that exact text in `~/.config/hoplon/not-secret.json` and won't ask about it again, skip
it in searches or hide it from sandboxed runs, until the file changes. A file holding the endpoint's
key always asks. Remove an entry from that file, or the file, to be asked again.

You don't have to wait for the model to read a file. In the files pane, a file hoplon thinks holds
secrets is marked ⚠; `s` on it shows it in the pager as it is (only the endpoint's key masked), then
asks whether it holds no real secrets. Say
`y` and hoplon marks the text you saw, refusing if the file changed in between. That is the way to let
a project's test fixtures, full of fake keys, into the sandbox. A name that is a secret by definition
(`.env`, `id_rsa`, `*.key`) can't be marked. A sandboxed run's card says how many files your list let
through.

`/secrets` finds them all at once, before anything runs: it lists, from the sandbox's own scan, every
file a sandboxed run would show empty and why (looks like it holds secrets, holds the endpoint's key,
is a secret by its name, or you marked it), with the numbers of the lines that look secret, and opens
the files pane on just the files you can mark and the folders they are in (`!` shows all files again,
and back). There `s` on a file works as above, and `s` on a folder shows every flagged file in it in
the pager, the lines that look secret first and then each file whole, and asks once for all of them.
Before the first sandboxed run of a session, and when a work session starts, hoplon says how many such
files there are, once for each set of them.

## Conversation tabs: live sandbox view and audit timeline

The conversation column uses the same tab bar as the right column:
`chat` (the conversation), `audit` (the audit log timeline), and `sandbox` (when the profile has a working sandbox).

- **Switch tabs** with `/view` (next tab), `/view chat`, `/view sandbox`, `/view audit` (or `/audit`), `Alt+v`, or a
  click on the conversation column's top border.
- **Live sandbox tab:** each `run_in_sandbox` run — and each work-session item check or profile test — appears as it
  runs with its command, work item number (when in a work session), masked output as it arrives, and exit code. Earlier
  runs stay in scrollback; scroll with `↑`/`↓`, `PgUp`/`PgDn`, `g`/`G`, or the mouse wheel (scrolling up pauses
  auto-follow until you return to the bottom). It connects on a receive-only IPC role, so nothing typed there reaches
  the container, hoplon, or the model, and shows a `⏵` badge in the tab strip while a run is going.
- **Audit timeline tab (`/audit`):** shows hoplon's audit log grouped by day and hour with entry counts and kind
  breakdowns (works in remote mode too via hoplon's `audit` message). Click or press `Enter` on an hour to expand its
  one-line entries, click or press `Enter` on an entry to expand formatted details in place (paired with this session's
  proposal cards for readable commands and output), or double-click / press `v` for a full-screen modal popup. Press `s`
  (or click the top header) to switch between this session and all sessions, `r` to refresh, and `m` to load older pages.

## The right column

The info panel sits on the right, and `/panel` shows or hides that column. A tool set's pane (`/tools NAME pane`)
opens there too, as a tab: with two or more, the column's top border shows them, the one on screen in bronze. `/tab`
goes to the next tab, `/tab NAME` to that one, and a click on the border opens a menu of them. A tab that isn't on
screen keeps running, with its scrollback. `/tools NAME pane` on the tab that is on screen takes it out of the
column (it keeps running; the same command brings it back).

Your own panels open there too: `/panel NAME` opens one as a tab, or goes to it, and `/panel NAME close` ends it.
`/panels` lists them, and `/panel install DIR` copies one into place and blesses it. Each opens locked, so the model
sees nothing of it until `/panel NAME unlock`. See [panels](panels.md).

## Blessing

`/bless PATH` blesses an endpoint, profile, skill, tool set, panel or the notify hook without leaving hoplon-tui. It
opens a tmux popup running `hoplon --bless PATH`, the same program and the same review as at a terminal: hoplon-tui
blesses nothing itself, and the answer is what you type in the popup, which neither the model nor any other pane can
reach. When the popup closes, the listings (`/panels`, `/tools`, the info panel's skills) are fresh.

## Profiles

Skills, tool sets, the model and coding mode that you switch during a session are unsaved changes to the
running profile: the header shows `coder*`, the info panel lists them above the skills, and `/profile` says what
they are. `/profile save` keeps them (blessed at once: they are your own choices), `/profile save NAME` saves a new
profile from this session, and `/profile edit` opens the profile in your editor, then the bless popup. Quitting with
unsaved changes asks: `s` save, then quit; `d` discard and quit; `c` stay. See
[Saving a profile](endpoints-and-profiles.md#saving-a-profile-from-a-session).

## File tree

`/files` shows or hides a file tree of the working directory on the left (`hoplon-tui --files` starts
with it shown, as does a profile whose `layout` says `"files": "shown"`; see
[endpoints-and-profiles.md](endpoints-and-profiles.md)). Move with the arrow keys; Right or Enter opens a directory and Left closes it; `.`
shows or hides hidden files and `r` refreshes. On a file, Enter views it in the pager, `a` attaches it
to your next message, `i` puts its path in the input box and, on a file marked `⚠`, `s` marks it as
holding no secrets once you've seen it ([above](#files-that-look-like-secrets)); after `/secrets`, `s` on
a folder does the same for every flagged file in it, and `!` switches between those files and all. A `⚠` marks a file hoplon thinks holds
secrets, `⚿` one the model would have to ask about first, and `↪` a symlink, which is not followed.

Browsing sends nothing to the model. Listings and files come through hoplon, which applies its usual
checks and masks secrets it recognises. `a` opens the file in your editor first, like shell context:
what you save goes with your next message, and nothing does if you save an empty file.

**Viewing.** A file, a whole proposal (`v`) and the raw view open in hoplon-tui's own pager, in a popup: Esc or `q`
closes it, the arrows, PgUp/PgDn and the wheel scroll, `/` searches and `n`/`N` move between matches. To use
another, set `HOPLON_TUI_PAGER` (for example `HOPLON_TUI_PAGER=less`).

## Time limit

A step of a plan you let run on its own has a time limit in the shell pane: `live_timeout`, in config.json or
the profile (default 300 seconds, `0` for none; [Configuration](configuration.md)). A command you run from a card
yourself has none: you are watching it, and `/stop` or Ctrl-C stops it. While a card's command runs, its card shows
the clock and the limit: `running 12s · stopped at 300s (/limit off lifts it) · /stop stops it`, or `no time
limit`. `/limit off` lifts the limit for that command, and `/limit 900` sets or moves it (seconds from its start).

At the limit, or on `/stop` (or Ctrl-C on an empty input), hoplon-tui stops it in steps, 3 seconds apart: Ctrl-C to
the shell pane, then TERM, then KILL to the job your shell is waiting on. Never to the shell itself, and only
while that command is still the one running. A full-screen program you ran from a card and gave a `/limit` (an editor,
`less`, `top`) is left running at the limit, with a note saying so; `/stop` still stops it. When it ends, the card says
`exit 130 · stopped at its time limit`, and the output it got so far goes to the model (a plan step's on its own,
otherwise when you share it) with a line saying it was stopped at its time limit.

A command run from a card is typed as `__hoplon_run 'COMMAND'`: it runs in your shell as usual (a `cd` still
holds), with `PAGER`, `GIT_PAGER`, `MANPAGER`, `SYSTEMD_PAGER` and `PSQL_PAGER` set to `cat` for that command
only, so `git log` or `systemctl status` prints its output instead of waiting in a pager for a `q`. It keeps its
input, so a password prompt still works. A step of a plan you let run on its own is typed as
`__hoplon_batch 'COMMAND'`, which also gives it no input, so a prompt ends it instead of waiting for someone who
isn't there. The info panel and what you share show the command itself, without the wrapper; your shell's own
history (the up arrow) keeps the line as it was typed. A command you type in the shell pane yourself, or one a card
leaves at the prompt for you to edit, is run as you typed it.

On another host (`hoplon-ssh`, or remote mode's shell pane), hoplon-tui can only send Ctrl-C: its processes
aren't here. If the command goes on, a note says so and you stop it in the shell pane yourself. Commands you type
in the shell pane yourself have no time limit.

## Sending output from the shell pane

`hoplon-share` sends output from the shell pane to the conversation, to go with your next message.
Pipe into it, or give it a command to run so the exit code goes too:

```bash
make test 2>&1 | hoplon-share --note "the flaky one"
hoplon-share --note "before the fix" make test
```

You still see the output as it runs. Nothing starts a turn: each share waits, with its note, so you
can collect several and then ask about them all ("what do these have in common?"). `/shared` lists
what is waiting, `/shared drop N` takes one back and `/shared clear` takes them all back; the info
panel shows how many are waiting. `-r` opens the output in your editor before it is sent. Long output
is cut to its start and end, and hoplon masks the secrets it recognises, as for `/share`. Not yet in
remote mode, where the shell pane is on the other host.

## Images

`/attach PATH` attaches a PNG or JPEG image to your next message, for an endpoint whose model takes images: one
whose file has `"vision": true`. The REPL's `:attach PATH` does the same for an image. hoplon reads the file, so in
remote mode `PATH` is on the remote host.

- An image goes exactly as the file is, and what goes is your decision: hoplon can't mask what is in it. Look at a
  screenshot before you attach it: a key, a password or a private message in it goes to the endpoint. So does its
  metadata, such as where a photo was taken: save a copy without it if that matters. hoplon reads only the
  header, for the size in pixels; it never decodes or changes the picture.
- The bytes decide what a file is, not its name. Other formats (GIF, WebP, SVG and the rest) are refused; so is a
  file over 5 MiB, one that says it is over 16384 pixels on a side, more than 4 images for one message, and more
  than 20 MiB of images in one conversation. hoplon can't shrink an image: save a smaller copy.
- The model can't read an image itself: `read_file` still refuses anything binary. Only you attach one.
- The image stays with its message. A named session saves a copy in its private session file, so a resumed
  conversation still has it; compaction drops it with the rest of an old turn's bulk, and never sends it to be
  summarised.
- An endpoint that isn't marked as taking images refuses the attach. If you switch to one later in the
  conversation, the model gets a line saying an image was left out, never the image.
- The audit log's `image` record has the path, the format, the size in pixels and bytes, and the sha256 of what
  was sent; never the image. `/system` and the trace show
  `[N bytes of image, not shown]` in its place.
- The context gauge counts an image by its size in pixels, as OpenAI counts a detailed image (85 tokens, and 170
  for each 512-pixel tile after scaling). Other servers count differently, so it is an estimate.

## Features

hoplon-tui's `/model`, `/copy`, `/decline`, `/raw`, `/system`, `/files`, `/sandbox`, `/edits`, `/readonly`, `/tools`, `/work` (and `/merge`), `/panels`, `/bless` and `/profile`, and the `hoplon-ssh` handshake, are
features, each in its own module under `tui/features/`. To switch some off, list them in
`~/.config/hoplon/tui.json` (`$XDG_CONFIG_HOME/hoplon/tui.json`):

```json
{"disable": ["copy", "model"]}
```

or set `HOPLON_TUI_DISABLE=copy,model` for one run. Names are `model`, `copy`, `decline`, `raw`,
`ssh`, `files`, `sandbox`, `edits`, `tools` (without it, no tool set's pane can connect), `work`, `fixtures`, `leftovers`, `alerts` (without it, no bell), `shared` (without it, hoplon-share sends nothing), `images` (`/attach`), `panels` (`/panel NAME`, `/panels`; without it, no panel can connect), `bless` (`/bless`) and `profile` (`/profile`; without it, quitting doesn't ask about unsaved changes). A disabled feature has no command, help line or menu item, and hoplon-tui's socket
refuses its requests. Without `ssh`, a hoplon-ssh session isn't followed. No file means
everything is on; a file that can't be read is ignored, with a note in the conversation.

When something waits for your decision, hoplon-tui rings the terminal bell once and the header
shows `⏸ waiting for you` until you answer, so you notice from another window. Most terminals
turn the bell into an alert or a highlighted window. `/alerts off` silences the bell for this run
(`/alerts on` brings it back); `{"alerts": false}` in `~/.config/hoplon/tui.json` keeps it off from
the start, and `HOPLON_TUI_ALERTS=off` or `on` overrides that for one run. The header shows
`⏸ waiting for you` either way. (hoplon's notify hook doesn't run under hoplon-tui.)

The header, a bronze band along the top, shows the endpoint and model (click the model, `▾`, to pick another, as
`/model` does), the profile and session, what hoplon is doing (`● ready`, `● working`, `⏸ waiting
for you`), coding mode or chat, a work session's item, and a context gauge that turns from green to black at 70%
and red at 90%. On its right are the sandbox and the host, and tmux's keys when the terminal is
wide enough. The info panel's CONTEXT section also says where the gauge's limit comes from (your `context_limit`,
the model's size from the server's list, or a guess, which says how to set it); `/context` says it too. See
[The context limit](endpoints-and-profiles.md#the-context-limit).

![The model menu: the endpoint's aliases first, each with the model it sends to, then the server's models](images/tui-models.png)

While hoplon replies, the prompt pane's bottom line (and the info panel) says what is arriving:
`thinking · ~3,200 tokens`, `writing game/index.html · 18 KB` as a tool call streams in, or
`replying · ~400 tokens`. When the turn ends, a quiet line under it gives what the model generated
and how fast: `+1,240 tokens · 38 tok/s · 33 s`, summed over the turn's requests and counting thinking
and tool calls. A `~` means hoplon counted streamed pieces, about a token each, because the server
reported no usage.

The colours are "bronze on iron": bronze for hoplon's badge, the focused pane and key hints; brass
for what waits on you and for anything live, outside the sandbox; patina for the sandbox and for
what ran fine; ember for errors and risks. They need a 256-colour terminal and fall back to the
basic 16 otherwise. Your terminal's own background is kept. `NO_COLOR` turns colour off, leaving
bold and dim.
