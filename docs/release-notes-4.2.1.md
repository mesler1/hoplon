**Security: update if you use hoplon-tui.** hoplon-tui passed the name of the folder you start it in to tmux, which runs a command written in a certain form inside such a name. Opening hoplon-tui in a folder with a name made for this, such as one from a downloaded archive, could run a command as you, without asking and outside the sandbox. Every release up to 4.2.0 is affected. 4.2.1 passes the name literally. `hoplon` without hoplon-tui is not affected. If you can't update yet, look at a folder's name before starting hoplon-tui in it, and avoid any that contains `#(`.

Fixes from a review of 4.2.0, and `hoplon-tui --list`, which finds the sessions still running after a dropped connection. No setting has to change, but a few things now ask, or are refused, where they didn't and weren't before: read the first section before you upgrade.

## After upgrading: what behaves differently

**What now asks**

- **A tool set's pane asks before it runs a tool that uses the network,** as the model's own call would. The card is the usual one, and the tool runs only on your yes. (A pane still can't run a tool that changes something.) The Slurm console's reads use the network, so it shows three cards when it opens and one for each later read. To let those reads run without asking, bless the set again and say so there. If you already did, nothing changes.
- **Everything asks while the audit log can't be written.** hoplon says so once, then asks for what it would have approved itself: reads in coding mode, offline sandboxed runs, a work session's edits and the rest. Where nobody can answer, such as a run with no terminal, they are refused. Once a record can be written again, hoplon says so and goes back to normal; no restart is needed.
- **A hidden file you approved asks again each time,** with edits set to `approved-files`. Hidden files are no longer added to that list.
- **A few more files ask before they are read,** because more passphrases are recognised as secrets (see [Secrets and the audit log](#secrets-and-the-audit-log)). If one holds no secret, say so on its card and it won't ask again until it changes. A blessed memory that holds such a line is refused until you take the line out and bless it again.

**What no longer asks**

- **An endpoint key shorter than 8 characters is not looked for in your files.** A placeholder key such as `test` used to match ordinary text, so harmless files asked or were hidden from the sandbox. The other side of this is that a real key that short no longer protects a file that holds it, unless it is written like a secret (`api_key = "..."`). hoplon warns once for each such endpoint. Use a longer key if you need the match.

**Which copy of a tool set, panel or skill wins**

- The order is now: yours in `~/.config/hoplon`, then the folders in `config.json` (`tool_dirs`, `skill_dirs`), then the ones shipped with hoplon, then the project's `.hoplon`. Before, a project's copy came ahead of the shipped one.
- If your project has a copy with the same name as a shipped one, the shipped one is now used. To use the project's copy again, rename its folder, and the `name` in its `tools.json` or `panel.json`.

**What needs blessing again**

- What you blessed stays blessed. The shipped tool sets, panels, skills and profiles are the same as in 4.2.0. A blessing belongs to a file's place, so if you unpack 4.2.1 in a new folder, bless the shipped ones you use there.
- A project's copy that you rename needs blessing under its new name. If the shipped copy now wins and you never blessed it, bless it before you use it.
- A tool set with a `pattern` hoplon no longer accepts (below) has to be changed, then blessed again. So does an endpoint whose `base_url` holds a control character.

**What is now refused**

- **Coding mode and the sandbox, in more folders:** hoplon's own state folder, and any folder that holds its config or state (`~/.config`, `~/.local` and `~/.local/state` by default). hoplon's own work copies still work.
- **Some regular expressions in a tool set or a registered tool:** backreferences, and repeated groups that hold a repetition, `?` or `|`. They can take almost forever on some values. The error names the pattern's place.
- **More from sandbox hooks.** A hook can't mount a folder from your home (it is skipped with a note; name the folder in `HOPLON_SANDBOX_RO` instead), or set variables that change how a shell, loader, interpreter or git starts, or a proxy (the sandbox doesn't start, and the message names the variable). Every folder above the hooks must be closed to writing by others. `HOPLON_SANDBOX_RO` no longer takes credential folders, hoplon's own folders, or anything under `/tmp`, `/var/tmp` or `$XDG_RUNTIME_DIR`. [HOOKS.md](HOOKS.md) has the lists.
- **`:attach` on a folder, pipe or device.** `hoplon -f <(command)` still reads a pipe.

## hoplon-tui: find a session after a dropped connection

hoplon-tui keeps running when your terminal goes away. **`hoplon-tui --list`** shows what is still running on this host: each session's name, folder, profile and endpoint, how long it has run, whether a terminal is attached, and whether it is idle, busy or waiting for your answer. Below each is the command that attaches to it. It starts nothing and changes nothing. A session started by an older version is listed with its folder and age only.

`hoplon --leftovers` now says the same about a running session's tmux server.

## Approvals and checks

- A tool's arguments are matched against its patterns in a separate process with a time limit, so a bad pattern can't hang hoplon. A registered tool's schema nested more than 16 levels deep is refused instead of partly checked.
- When a work session's changes are copied back from a temporary copy, a file that holds an endpoint key (8 characters or more) is left out.
- The blessing screen says when a tool set, panel or skill comes from a project, and when another copy of the same name is used instead of it.
- A sub-agent you decline no longer counts towards the limit for the turn.

## Secrets and the audit log

- **More secrets are masked.** A quoted value with spaces next to a name like `password` was taken for a message if it held one common word. Now every part of it must read like a message, so more passphrases are caught, and a few ordinary messages are masked too. A passphrase made only of plain words, one of them a common word, is still missed.
- **No records are lost when several hoplons share a log.** Two that reached the size limit together could drop records when the log was rotated; they now take turns.
- Deeply nested values on an audit page are shown as `[truncated]`.

## Sandbox

- The shell you open in the sandbox (`/sandbox shell`, `:sandbox shell`, `--sandbox-shell`) mounts your read-only files read-only, as the model's runs already did.

## Smaller fixes

- With `--json`, as hoplon-tui runs it, hoplon could very rarely stay running after it was told to end (SIGTERM or SIGHUP), if that came just as it started to write a message. That no longer stops it from exiting.
- `:leftovers` lists every kind of temporary file hoplon makes, and marks those a process of yours still uses, which it doesn't offer to remove.
- Tool arguments that a server streams as an object, not text, stay with their call.
- The README gives hoplon's real size, and says what a project's `.hoplon` folder can carry.

## If you wrote your own front end

The protocol is still version 3, with two additions to handle. A `run` message for a tool that would ask if the model called it (it changes something, runs as another user or uses the network) is now answered by a `proposal` with `asked_by: "user"`, which needs a `decision` before `ran` comes. An `external` proposal with `must_ask: true` must be shown to the user, even for a tool you normally answer yourself. [docs/json-protocol.md](docs/json-protocol.md) has both.
