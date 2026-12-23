Work sessions you can steer, sub-agents that write on their own branch, a permissions screen, and a whole folder writable by default in a temporary copy.

## Work sessions: allow a file mid-session, end with `abort` (#8)

- **Allow instead of refuse.** When the model's write, edit or delete is refused only because your list doesn't mark the path writable, hoplon now asks you: `y` allow this file, `f` allow its folder, `n` no. A file allows only that file, a folder allows what is under it, new files included. "No" leaves the file unwritten, and the model is told it stays read-only and not to suggest ending the session. Once you allow it, the call the card was about is made again at once, exactly as the model gave it, and the model gets its result with no extra step. That happens only if hoplon would have applied the call without asking anyway: a call that would still ask (the plan isn't approved yet, or the file or its new text looks secret) is not made, and the model is told to make its change again, which asks as before. A neighbouring file is not covered. Only you can widen the list: the model has no tool for it. Hidden and secret-looking files, `.git`, memory files and the read-only lists keep their own rules and are never offered.
- **`/work allow PATH`** (`:work allow PATH` in the REPL) does the same without waiting for the model, and `/work` shows what is writable now. A file you allowed is copied back by `/merge` with the usual checks. Each widening goes in the audit log as `work_allow`, with `by: user`.
- **The list can name paths that don't exist yet.** `w new.py` makes the file writable when the model creates it, and `w src/` covers every file created under `src/`. A new path is held to the same rules as an existing one: it can't leave the folder, be named like a secret, or sit inside `.git`. The setup tree shown in chat lists such a path too, marked as new, with the mark the list gives it.
- **`abort`, `stop` and `cancel` end the session.** Alone after `/work`, in any case, they end it (or say none is on). They are never taken as a task. A longer line such as `/work abort the parser` is still a task.
- **Nothing writable at the start asks you.** If the list marks nothing `w`, hoplon no longer starts quietly: you choose to make the whole folder writable, edit the list, or go ahead read-only.

## Sub-agents that write (#7, #32)

- **A sub-agent can do a task in a work copy of its own.** The model proposes it, and you approve one plan: the task, the list of paths it may write, the checks that run when it finishes, the limits, and the model and endpoint. It works on a private copy and a branch of its own, and nothing reaches your files until you merge. It can't change or skip the checks, and anything beyond the plan that would ask you ends its run, with a report of what it needed.
- **Limits.** 20 steps, 30 minutes and 200,000 tokens, ending at the first one reached; its work so far stays on its branch. One writing sub-agent a turn. It is refused, with a plain reason, in a work session, with uncommitted changes in a git checkout, or with the sandbox's network on. A profile's `agents` settings can lower the limits (`write_minutes`, `write_tokens`, `per_turn`, `per_session`) or turn writing off with `"write": false`; they can't raise them.
- **Several branches can wait to merge.** A finished session's branch, or a sub-agent's, joins a list instead of replacing the one before. `/merge` alone merges the only waiting branch, and with several it lists them and asks which. `/merge BRANCH` merges one, and `/merge diff BRANCH` looks at it first.
- **See every agent.** `:agents` in the REPL lists the main agent and every sub-agent with what each is doing, as hoplon saw it, and how finished ones ended. hoplon-tui shows the same as a tree in the info panel, with the branches waiting to merge in a section of their own. A sub-agent waiting for you is marked red.
- **hoplon-tui asks about the merge.** When a writing sub-agent ends with work to merge, the question comes once, when nothing else is being asked and you are not typing a message. Nothing merges until you answer `m`. The sub-agent's card also says how many commits its branch holds (or, in a folder outside git, how many files `/merge` would copy back).
- **After a crash, hoplon finds what was left.** If hoplon was killed during a work session or a writing sub-agent's run, the next start reports the copies left behind: the project and branch, which agent made each, and whether it holds commits its branch lacks or changes never committed, including files git ignores. It offers to save the work to a branch (`/leftovers save`), remove the safe copies (`/leftovers clean`), or leave them. Nothing is removed without your yes.

## The files pane shows whose files, and what may change (#9)

- **It names its place.** The top of the tree says `your folder`, `work copy (hoplon/work-N)` or `sub-agent NAME's copy`, and follows the session: it reloads itself when a work session starts or ends. Click a writing sub-agent in the agents tree to see its copy.
- **Marks on every entry.** `w` writable, `r` read-only, `!` always hidden, and `~` for a file the session changed. A file whose contents look like a secret gets `!` too, because hoplon asks before reading it, asks before an edit even in a work copy, and never copies a new version back; marking it as holding no secret lifts that. In a work copy a file hoplon can't check (binary, over 1 MB, unreadable) gets `?`: a change to it asks. A folder shows a mark only when everything in it has the same one. The marks come from the same rules the gate uses, and the pane changes nothing itself.

## A permissions screen (#9)

- **`/permissions`** (`:permissions` in the REPL) shows the rules in force: what is writable, what is read-only and where each rule comes from, what is always hidden, whether the model's commands run in the sandbox and offline, and whether edits ask. It says plainly that commands you run yourself are not held to these rules.
- **Change a path for this session.** `/permissions r PATH` makes it read-only, `/permissions w PATH` makes it writable again, or, in a temporary copy, writable by the same allow as `/work allow`. Each change asks you first and is logged. In the files pane, `w` and `R` on an entry ask the same question. The model has no tool for any of this, and a sub-agent can't change a mark.
- **Keep a choice for this project.** `/permissions project w PATH` (or `r`) also keeps it; `/permissions remove PATH` forgets it. Choices live in hoplon's own config folder, outside your project, so nothing an agent writes can edit them.
- **The first time in a project,** hoplon asks once which paths are writable, with its defaults filled in. One key accepts them. A run with a prompt on the command line never asks.
- **A profile can fill the start list.** `work` takes `writable`, `leave_out` and `data`. A profile only fills the list you review at the start; it never skips your review. `data` is kept but does nothing in this release; the permissions screen and the profile summary say so.

## The whole folder is writable by default in a temporary copy (#9)

In a folder outside git, a work session's temporary copy now starts with `w ./`: the whole folder is writable, because only the copy changes and nothing reaches your folder until you merge. You still review the list before the session starts. Secret-looking files, `.git`, hidden names and every read-only list keep their own rules, and dependencies and virtual environments are still suggested for leaving out. For the old behaviour, set `"writable": []` in the profile's `work` settings, or write `r  ./` as the first line.

## Steadier tests (#27)

Two tests that failed now and then on a busy machine (a work-session test in hoplon-tui and the pager tests) now wait for the state they check, with a limit of 30 seconds. No check was weakened.

## A setup page, on GitHub Pages (#199, #200)

[docs/setup.html](docs/setup.html) is a page for making an endpoint and a profile. It starts from a provider (Together AI, Fireworks, OpenRouter, Groq, a local server and others), checks what you enter as hoplon will, and gives the commands that write and bless the files. It runs in your browser, sends nothing anywhere and never asks for your key. It is also published at https://mesler1.github.io/hoplon/setup.html.

## Tests on every pull request, and signed, attested releases (#201)

- **Tests run on every pull request** and on every push to main, with the runner's own `python3`: nothing is installed. The tests no longer depend on the machine's git-lfs, its bash prompt or its tmux version.
- **A release is published only from a signed tag.** Pushing a `hoplon-vX.Y.Z` tag starts the release. It stops unless the tag carries an SSH signature from a key listed in `.github/allowed_signers`, read from main rather than from the tagged commit, so a tag can't bring its own key. The name inside the signed tag must be the name that was pushed, and the files are built from the commit that was checked. The tag's message becomes the release notes.
- **What you get:** a source tarball, `hoplon-vX.Y.Z.tar.gz`, and `SHA256SUMS`. Both carry a Sigstore attestation, made without any stored key.
- **How to check a download.** In the folder with both files, `sha256sum -c SHA256SUMS` checks the tarball against the list. `gh attestation verify hoplon-vX.Y.Z.tar.gz --repo mesler1/hoplon` checks the attestation: that a GitHub Actions run in that repository made the file (the same for `SHA256SUMS`). The tarball leaves out the release notes and the test container.

## A FAQ (#198)

[docs/faq.md](docs/faq.md) has short answers, each with a link to where it is explained in full: setup, endpoints, approvals, work sessions, the sandbox, sub-agents and memory.

## A request that ran out of time says so (#197)

When a request to the model waits for the endpoint's `timeout` and gets nothing, the error now says so, and names the endpoint file and the `timeout` setting to raise, so a slow server or a long conversation for a local model to read no longer looks like a broken connection. After raising it, bless the endpoint again.

## hoplon-tui: edit a message that is still queued (#4)

While the model replies, a message you send waits, marked `queued`. Press the up arrow when the newest entry in the box's history is the last message still queued, and the box edits that message instead of adding a second one; its card says `queued, being edited`. Enter replaces its text (it keeps its place in the line), Esc leaves it as it was and puts back what the box held before, and an emptied box with Enter withdraws it: the card stays, marked `withdrawn: this one will not be sent`. A message that has already gone, or an older one, is recalled as a copy, as before. If the queued message goes while you edit, your Enter is a new message, so what you typed is not lost; replacing it with a `/` command withdraws the message and runs the command.

## A project's read-only file can't lift your profile's list (#43)

A `!` line in a project's `.hoplon/read-only` now exempts only that file's own patterns. It no longer cancels a rule of your profile's `read_only`, or a path you marked read-only for the project or the session, so a cloned project's `!*` can't switch your list off. Before, the project's file came after the profile's and a later `!` undid an earlier match. The reason the model is told still names the list that protects the file.

## State folders are private whatever your umask (#46)

Every folder hoplon creates for its state is readable only by you (0700), and so are missing parents such as `~/.local/state`. The folders of work copies and temporary trees are held to the same checks as the rest: if one isn't safe, hoplon skips it and says which and why.
