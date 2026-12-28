# hoplon-tui

hoplon-tui runs hoplon in tmux panes beside your own shell: the conversation, an info panel, and the shell (Ctrl-` shows or hides it). `/help` lists its commands.

![The conversation on the left, with a read and an edit the model asked for, the info panel on the right, and the prompt pane below](images/tui-done.png)

The conversation follows new output while you are at its bottom. Scroll up (`PgUp`, the mouse wheel) and it stays
where you are, with a line saying how many lines are below. To go back to the bottom and follow again: `End` with
nothing typed, `Shift-End`, a click on that line, `PgDn` or the wheel down to the end, or sending a message.

## Sessions

Every conversation is kept in a saved session, so it can be picked up again. `-S NAME` starts or
resumes the one you name; without it, hoplon-tui makes up a new name such as `tui-k7f3qa`. When you
quit, it prints the command that resumes it:

```
Resume this conversation: hoplon-tui -S tui-k7f3qa
```

It prints that only once something was said, so there is a session to resume. `hoplon --list-sessions`
lists them all.

A session kept by hoplon-tui's former remote mode (`hoplon --list-sessions` marks it `[remote mode, on HOST]`) can't
be resumed: its conversation ran on that host.

`--no-save` keeps nothing of the conversation on disk: no session is written, and nothing is printed
to resume. `{"save_sessions": false}` in `~/.config/hoplon/tui.json` makes that the default; `-S NAME`
still saves to the session you name.

## If the connection drops

hoplon-tui runs in a tmux server of its own, so a lost terminal (a dropped ssh connection, a closed window)
doesn't end it: the conversation keeps going, and a question waits for your answer. On the same host:

```
$ hoplon-tui --list
tui-k7f3qa  /home/you/src/myproject  profile coder · endpoint work-llm  2 h old  detached  waiting for an answer
    tmux -L hoplon-tui-41234 attach
```

One line per session: its name (`(not saved)` with `--no-save`), the folder it was started in, profile and
endpoint, how long it has run, whether a terminal is attached, and `idle`, `busy`, `waiting for an answer` or
`exited` (`starting` for a moment at first). Below it is the command that attaches, which `--list` prints and
never runs. It starts nothing and changes nothing, and lists only what is yours on this host: log in to the same
node of a cluster.

- A server started by an older hoplon-tui is listed with its folder and age, and says the rest isn't recorded.
- A tmux server that doesn't answer within two seconds is listed as such.
- It looks for the sockets `hoplon-tui-PID` in tmux's socket folder (`$TMUX_TMPDIR`, else `/tmp`), and for those
  hoplon-tui's private folders record. With a `HOPLON_TUI_SOCKET` of your own, the private folder is the only
  way to it: once that is gone (at your last logout, `$XDG_RUNTIME_DIR` is removed) it isn't listed, though
  `tmux -L NAME attach` still works. Sessions on the default socket names are still listed in full.
- After your last logout, the panes keep the connections they had, but hoplon-tui's menus and tabs, which need
  the private folder, no longer work in that session.

## While hoplon is replying

You can keep typing while hoplon works. A message waits, marked `queued`, and goes when the reply ends.
Commands that only look answer at once, even mid-reply: `/skills`, `/tools`, `/panels`, `/edits`,
`/memory` and `/memory show`, `/leftovers` (`/leftovers save`, `/leftovers clean`), `/fixtures`, `/model` (the list), `/log`, `/network`,
`/compact auto`, `/raw` and `/system`, and everything hoplon-tui answers itself (`/help`, `/files`,
`/copy`, `/view`, `/audit` and the rest). Commands that change something, such as `/model NAME`,
`/coding on`, `/network off`, `/clear`, `/compact`, `/skill`, `/tools NAME on`, `/attach`, `/merge` or
`/work TASK`, never change the session halfway through a reply: they wait in line with the messages typed
meanwhile, marked `queued: runs when the current reply ends`, and run in the order you typed them. A
message starts a turn, so whatever was typed after it waits for that turn to end too. Ctrl-C (or `/stop`)
stops the reply; `/work end` ends a work session's turn and then the session.

A message still waiting can be changed. Press the up arrow: when the newest entry in the box's history is the
last message still marked `queued`, the box is editing that message and its card says `queued, being edited`.
Enter replaces its text (it keeps its place in the line; nothing new is queued), Esc leaves it as it was and puts
back what the box held before, and an emptied box with Enter withdraws it: the card stays, marked `withdrawn:
this one will not be sent`. Up on a message that has already gone, or on an older one, brings back a copy, as
it always did; Enter then sends a new message. If the queued message goes while you are editing it (the reply
ended), the edit ends and your Enter is a new message, so the text you typed is not lost. If you replace it with
a command (`/...`), the message is withdrawn and the command runs.

## Sandboxed coding

`--coding` alone lets the model read and edit the project, but every build or test is only proposed: you
run it. To let the model run them itself, in a container, give it a profile with a sandbox:

You need rootless podman (or Apptainer: see [Sandbox](sandbox.md#sandboxed-runs)). No image: by default the runs use this host's own OS, with `/usr` and `/etc`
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

## A model on another machine

hoplon and hoplon-tui run on your machine. When the model's server runs elsewhere, say vLLM on a GPU host, reach it
through an ssh tunnel, and point an endpoint at your end of it:

```bash
ssh -N -L 8000:127.0.0.1:8000 gpuhost       # your port 8000 leads to port 8000 on gpuhost's loopback
```

```json
{"name": "gpu", "base_url": "http://127.0.0.1:8000/v1", "model": "your-model"}
```

hoplon takes a loopback address for a local server, so it adds no pacing between requests (`min_interval`). To run
the model's proposed commands on another host, use `hoplon-ssh` in the shell pane (above).

## Files that look like secrets

In coding mode, reading a file that looks like it holds secrets asks first. If it doesn't (code
like `token = token.strip()` can look like a password), answer `a` (send it, stop asking) instead of `y` (send it once): hoplon
remembers that exact text in `~/.config/hoplon/not-secret.json` and won't ask about it again, skip
it in searches or hide it from sandboxed runs, until the file changes. A file holding the endpoint's
key (of 8 characters or more) always asks. Remove an entry from that file, or the file, to be asked again.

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
  breakdowns, from hoplon's `audit` message. Click or press `Enter` on an hour to expand its
  one-line entries, click or press `Enter` on an entry to expand formatted details in place (paired with this session's
  proposal cards for readable commands and output), or double-click / press `v` for a full-screen modal popup. Press `s`
  (or click the top header) to switch between this session and all sessions, `r` to refresh, and `m` to load older pages.

## The right column

The info panel sits on the right, and `/panel` shows or hides that column. A tool set's pane (`/tools NAME pane`)
opens there too, as a tab: with two or more, the column's top border shows them, the one on screen in bronze. `/tab`
goes to the next tab, `/tab NAME` to that one, and a click on the border opens a menu of them. A tab that isn't on
screen keeps running, with its scrollback. `/tools NAME pane` on the tab that is on screen takes it out of the
column (it keeps running; the same command brings it back).

The info panel's AGENTS section, there once a sub-agent has started, is a tree of every agent of the session: the main agent on top, its sub-agents
below, each with its state, task, model and endpoint, time, steps and tokens, and what hoplon sees it doing now
(never its own account). One waiting for you is red and says so; a finished one stays, with how it ended
([Sub-agents](endpoints-and-profiles.md#sub-agents)). While a sub-agent works, the main agent's row says it is waiting
for it.

A writing sub-agent ([work-sessions.md](work-sessions.md#a-writing-sub-agent)) is in the tree too, marked `writes`:

- **Before it starts**, its plan is a card in the conversation, and the row says WAITING FOR YOU. The card is the plan
  you approve, from hoplon's own fields: where it runs, the files and folders it may write, what is only named
  read-only or left out, its checks (the profile's test too), its steps, time and tokens, and its task last. `y` accepts
  and `n` declines, as for any card; a decline starts nothing. A plan too long for the card, or a line too wide, ends in
  `… more lines (v views it all)` and `y` shows it in full before it accepts.
- **When it ends**, the row says how: done, at its limit, stopped (with why), failed (with the error) or, in red,
  ENDED, NEEDS YOU, with what it asked for: a sub-agent never asks you, so its run ended and nothing was done. The
  branch it kept is named with `/merge BRANCH`; a run that kept none says so, and one whose work session could not be
  ended says where its copy was kept (`/leftovers` lists it, naming the sub-agent that made it). While it works, the branch is shown as the one it writes
  to, not as one to merge. If hoplon's end for it never came (hoplon exited), the row is stopped and claims no branch.

When a writing sub-agent ends with a branch to merge, hoplon-tui asks the same question as for a work session
(`m` merges, `d` looks first, `k` keeps it) once, when the turn is over and the prompt box is empty: never
while you are typing a message. Keeping it leaves it in the list below.

The WAITING TO MERGE section lists every branch that waits for `/merge`: a work session's and each writing sub-agent's,
with the sub-agent it came from. `/merge BRANCH` merges one and `/merge diff BRANCH` shows it first; with several
waiting, `/merge` alone lists them and sends nothing. A branch that names a path outside its plan's list is refused:
its diff starts with `[!] NOT MERGEABLE`, and `/merge` shows hoplon's reason.

The info panel's sections (WHERE, CONTEXT, PLAN, AGENTS, WAITING TO MERGE, SKILLS, TOOLS, COMMANDS, PROPOSALS and the rest) fold: a click on
a heading shows only the heading, with how many lines it holds (`▸ SKILLS · 18 lines`), and another click opens it
again. `z` folds them all, or opens them all when they all are. They stay as you left them until hoplon-tui ends;
`{"panel_folded": ["TOOLS", "PANELS"]}` in `~/.config/hoplon/tui.json` names the ones that start folded.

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

**Marks.** When hoplon sends them, each row starts with two columns: what hoplon would do to a change of that file
right now, `w` writable (in your folder an edit still asks; in a work copy it applies), `r` read-only, `!` always
hidden, or a file whose contents look secret (a folder shows one only when everything in it has it), and `~` for a file the work session has changed. A
legend line under the header says so. They only show the rules in force: the pane changes none itself. `w` on an
entry asks you whether to make it writable for this session, `R` whether to make it read-only (the question is the
conversation's, as `/permissions w PATH` and `/permissions r PATH` ask it; nothing changes until you answer `y`).
`/permissions project w PATH` (or `r`) asks the same and, on `y`, keeps the choice for this project too, and
`/permissions remove PATH` asks whether to forget a kept one; `/permissions` lists each rule with where it comes from
and what is kept. The first time in a project, a card asks once whether to keep hoplon's defaults (`y`; `n` asks
again next time); it is the only question hoplon-tui shows on its own at start-up. In a work session in a temporary tree, a path the list doesn't mark writable asks on a card (`y` the file, `f` its folder, `n`), and `/work allow PATH` allows one without waiting for the model ([Allowing a file during the session](work-sessions.md#allowing-a-file-during-the-session)).

**Whose files.** The top of the tree names the place it shows, and its path: `your folder`, `work copy
(hoplon/work-N)` while a work session runs, or `sub-agent NAME's copy`. One place at a time: when a work
session starts or ends hoplon says so (the `place` event in [json-protocol.md](json-protocol.md)) and the tree
loads itself again, and a listing read from another place than the header names is dropped, never shown under it.
`r` reloads the place shown. Click an agent in the info panel's AGENTS tree to show a writing sub-agent's copy
(files only: you can list and walk it and put a path in the input box, not open or attach from it yet); click the
main agent to go back. If that copy is gone (the sub-agent ended and its copy was removed), the header says so and
the tree shows the main agent's place again. A sub-agent that only reads has no copy to show.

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

On another host (`hoplon-ssh`), hoplon-tui can only send Ctrl-C: its processes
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
is cut to its start and end, and hoplon masks the secrets it recognises, as for `/share`. Not in a `hoplon-ssh`
session on another host, which has no way back to hoplon-tui.

## Images

`/attach PATH` attaches a PNG or JPEG image to your next message, for an endpoint whose model takes images: one
whose file has `"vision": true`. The REPL's `:attach PATH` does the same for an image. hoplon reads the file, which must be a regular file (not
a folder, pipe or device; `hoplon -f` does read a pipe, as in `-f <(command)`).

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

hoplon-tui's `/model`, `/copy`, `/decline`, `/raw`, `/system`, `/files`, `/sandbox`, `/edits`, `/readonly`, `/permissions`, `/tools`, `/work` (and `/merge`), `/panels`, `/bless` and `/profile`, and the `hoplon-ssh` handshake, are
features, each in its own module under `tui/features/`. To switch some off, list them in
`~/.config/hoplon/tui.json` (`$XDG_CONFIG_HOME/hoplon/tui.json`):

```json
{"disable": ["copy", "model"]}
```

or set `HOPLON_TUI_DISABLE=copy,model` for one run. Names are `model`, `copy`, `decline`, `raw`,
`ssh`, `files`, `sandbox`, `edits`, `readonly`, `permissions` (`/permissions`; without it, the files pane's `w` and `R` ask nothing, and without hello's `permissions_save` it can't keep a choice or answer the first-time card), `tools` (without it, no tool set's pane can connect), `work`, `fixtures`, `leftovers`, `alerts` (without it, no bell), `shared` (without it, hoplon-share sends nothing), `images` (`/attach`), `panels` (`/panel NAME`, `/panels`; without it, no panel can connect), `bless` (`/bless`) and `profile` (`/profile`; without it, quitting doesn't ask about unsaved changes). A disabled feature has no command, help line or menu item, and hoplon-tui's socket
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
