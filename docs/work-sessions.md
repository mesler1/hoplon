# Work sessions

A work session lets the model work through a task on its own, editing, building and testing without
asking, on a copy of your project. Nothing reaches your own files: at the end you review one branch
and merge what you want, with git.

```
:work make the parser accept quoted fields, with tests
```

1. **hoplon makes the copy.** It needs a git repository with no uncommitted changes to tracked
   files (commit or stash first). In a folder that isn't in a repository at all, hoplon offers to
   set one up first: see [Outside a git repository](#outside-a-git-repository). The copy is a new git repository under
   `~/.local/state/hoplon/work/` holding your last commit and nothing else: no history, no other
   branches. Each item the model finishes is committed there and fetched straight into a new
   branch `hoplon/work-N` in your repository. Untracked files aren't in the copy, and
   starting from a directory with nothing committed is refused. Coding mode turns on for the
   session if it was off, and goes back off when it ends; files you approved with edits
   `approved-files` are set aside until then.
2. **The model proposes a plan:** items in order, one line each, each small enough to finish and
   commit on its own, with an optional per-item shell `check` command (`checks` in
   `propose_work_plan`). You approve the plan and its checks once. A new plan later asks again:
   item checks are immutable without a new plan approval. Each item may also carry the planner's
   notes (`notes`), up to 2,000 characters: what it found while planning that the item needs, so
   the item, which starts in a fresh context, needn't read it all again. You see them with the
   plan: in full in plain hoplon, and folded under each item in hoplon-tui, where `v` shows them.
   Until a plan is approved, every edit and write asks.
3. **It works through the items without asking.** Reads, searches, edits, writes and deletes in the copy
   apply at once (you see each one), except to hidden or secret-looking files and `pyvenv.cfg`,
   which still ask. A large file (up to the 1 MB an edit can change) is checked like any other. If
   you decline one of these, the model is told why it asked, unless the reason is a secret. While
   the planner reviews a stuck item, its edits apply without asking too. The sandbox's
   network stays off for the whole session.
   Offline sandbox runs work on a throwaway overlay of the copy, as usual: they see the model's
   edits, and their own changes are discarded.
4. **It finishes each item with `finish_item`.** hoplon runs the profile's test command in the
   sandbox, if there is one, and any approved per-item `check` offline in the sandbox alongside it
   (logged as `work_test` and `work_check`), commits the changes in the copy, and fetches the commit
   into the branch in your repository. An item whose test or check fails, or that changed nothing,
   isn't finished, and the model is told why. The commit's title is its number on the branch and the
   model's short summary; its body names the plan item and holds the model's notes for later items.
   Commits are numbered in order across the session, so after a new plan, whose items are numbered
   from 1 again, the branch still reads 1, 2, 3.
5. **At the end** hoplon commits anything left, removes the copy and shows the branch: its commits,
   the diff stat, and the commands to review it, merge it or delete it. hoplon never touches your
   own branch unless you say so: hoplon-tui asks `m` merge it, `d` look at the diff first, or `k` keep the
   branch, and `:merge` (`/merge`) merges it any time later (`:merge diff` to look first). The model can't
   merge. Branches wait until you merge them: a new session adds its branch to the list and doesn't replace
   the one before. With one waiting, `:merge` merges it; with several, `:merge` lists them and asks which
   (it never guesses), and `:merge BRANCH` (`/merge BRANCH`) merges that one and leaves the others
   waiting; `:merge diff BRANCH` looks at that one. `:work` (`/work`) lists what is waiting, and a branch
   that isn't waiting is refused with the ones that are named. The list is kept while hoplon runs, not
   across a restart: after one, merge with git. Before merging, git checks for conflicts without changing anything: a merge that would conflict,
   or overwrite an uncommitted change of yours, is refused and leaves everything as it was. A clean one is
   made on the branch you have checked out (signed if your git config signs commits, with your hooks off as
   in all of hoplon's git), and the session's branch is then deleted. It needs git 2.38 or newer. A session
   that changed nothing leaves no branch. If git fails here, or a file the
   model wrote isn't in its commits (git ignores it, or it is inside a submodule's directory), the
   copy isn't deleted: hoplon says where it is, and what is committed still goes to the branch.

**Contexts.** Each plan item runs in a fresh context: the model sees the task, the plan and the
handoff from earlier items, not their conversations, so a long session doesn't fill up. For
evidence-first handoff, git diff/stat and recorded test/check outcomes are shown ahead of and apart
from the worker's notes, which are explicitly framed as the worker's claims. The context that made
the plan waits meanwhile. Within an item, old file contents and command output are dropped once the
context is 40% full (the model reads them again if it needs to), and an item that still fills it
goes on in a fresh context, with notes the model writes first.

**Limits.** Each plan item gets a budget of model steps (default 20), and so do making the plan and
reviewing an item that ran out. The model is told how many are left, in the tool results, at halfway
(for a budget of 10 or more) and over the last few (5, or a quarter of a small budget), with what to
do before they run out: propose the plan, finish the item, or decide the review. Finishing an item
starts the next with a fresh budget, but not fresh time. An item that uses up its budget goes back to the
planning context with evidence-first review: git diff/stat and test/check outcomes are shown ahead
of and apart from the worker's notes and last words, which are framed as the worker's claims; the
planner finishes it, starts a fresh attempt with a hint, or proposes a new plan. A fresh attempt is
shown the changes earlier attempts left uncommitted, since they go into the same commit, and told
that its summary (the commit's title) must cover them. If the planner uses
up its steps too, or the item gets stuck again, the session pauses. There is also a time
limit, 2 hours without you by default. A message from you, such as "go on", gives a fresh budget
and time. `:work end` (or exiting hoplon) ends the session, and so do the single words `abort`, `stop` and `cancel`
after `:work`, in any case: they are never taken as a task, and with no session on they say so and start nothing.
`:work` shows how far it has got. In
hoplon-tui, `/work TASK`, `/work` and `/work end` (or `abort`, `stop`, `cancel`) do the same, and the info panel's WORK section shows
the branch and each item as it is committed, with clocks: how long the current item and the whole session have run
(`item 3 4m12s · all 18m05s`), and beside each finished item, how long it took. Ctrl-C or `/stop` stops the turn, including a running
test, and the session pauses; `/work end` works mid-turn too, and quitting hoplon-tui ends the
session the same way, as does a SIGTERM or SIGHUP to hoplon.

The profile sets the defaults, and `:work --steps N --minutes M TASK` overrides them for one session:

```json
{
  "name": "coder-py",
  "endpoint": "work-llm",
  "coding": true,
  "sandbox": {"image": "localhost/myproject-dev:latest"},
  "work": {"test": "python3 -m unittest -q", "steps_per_item": 20, "time_limit": 7200}
}
```

**A model for planning.** `planner` in `work` sends the planning contexts (making the plan, and
reviewing a stuck item) to another model, such as a stronger one, while the items run on the
profile's own:

- `"planner": {"model": "big-model"}`: another model on the same endpoint. hoplon checks the server
  lists it before the session starts, and uses the context length the server gives for it. An alias
  of the endpoint (`{"model": "high"}`, see [model aliases](endpoints-and-profiles.md#model-aliases))
  is taken as it is, without that check.
- `"planner": {"endpoint": "other", "model": "big-model"}`: another blessed endpoint (without
  `model`, its own default). It reads files, so it sees the project too.

A planner of its own starts from the task alone: the conversation before the session isn't sent to
it, and comes back when the session ends. A file that looks like it holds secrets asks before it is
read, and every read question while it plans names where the file would go. A planner on another
endpoint or with its own model must be listed by that server (`model` left out or `auto` takes
the first it lists); if the server can't be asked, the session doesn't start.

**Git stays on your side.** hoplon runs every git command itself, on your machine, with hooks,
fsmonitor and signing off. The copy has no config of its own beyond what `git init` writes, so your
repository's own config (its filters, hooks and includes) never applies there; your global and
system config does. Work sessions don't support Git LFS yet: a repository with LFS files is
refused, as the copy can't reach the LFS store. hoplon touches
your repository only to read your last commit into the copy and to fetch the copy's commits into
`hoplon/work-N`. No file tool may write anything under `.git`, and the sandbox only ever gets an
overlay of the copy's files: its git directory is beside them, out of the sandbox's reach. So
nothing the model or a test writes can make git run a program on your machine. Commits use your
git identity, or `hoplon` if you have none. If a session ends with a problem (git fails, or a file
the model wrote isn't in its commits), the copy stays where it is for you to look at, and git works
in it as in any checkout. One left by a hoplon that was killed outright stays too; there, git needs
`--git-dir=../git` (the sandbox gets no `.git` at all, so a build that runs git sees no repository).

## Outside a git repository

`:work TASK` (or `/work TASK`) in a folder that isn't in a git repository doesn't refuse: hoplon
looks at the folder and offers two ways to start, showing what each would hold before anything is
made.

- **A temporary tree** (the default). hoplon makes a private git repository under
  `~/.local/state/hoplon/scratch/`, holding a snapshot of the files you keep, and the session runs
  on it as on any repository. Your folder isn't written until you copy work back.
- **Git here.** `git init` in the folder, a `.gitignore` for what you leave out, and one commit of
  the rest. From then on it is an ordinary repository: the session's branch, `:merge` and all.
  That commit uses your git identity; if git has none, it is made as `hoplon <hoplon@localhost>`
  and hoplon says so (`git commit --amend --reset-author` makes it yours later). hoplon doesn't
  write your git config.

**The list.** Both start from a list of the folder, one path per line after its mark; a folder line
covers everything under it, and the line naming the longest part of a path wins:

```
r  ./
w  src/
-  data/outputs/      # a folder of 38.0 GB
-  .venv/             # a virtual environment
!  .env               # looks secret
```

- `w` **writable** (temporary tree only): the model may change it, and it can be copied back.

The list may also name paths that don't exist yet, for files and folders: `w new.py` makes `new.py`
writable when the model creates it, and `w src/` makes every file the model creates under `src/`
writable. A trailing `/` means a folder; a path that doesn't exist, written without one, is a file. A
file made this way is copied back by `:merge` with the same checks as any other, and a file next to
it that isn't listed is not writable. A new path is held to the same rules as an existing one: it
can't leave the folder, can't be named like a secret (`.env`, `id_rsa`, `*.key` and the like), or sit
inside a `.git` or other always-left-out folder, and can't be where a file or symlink is.
- `r` **read-only**: in the snapshot; the model can read it, and its edits to it are refused, with
  the reason, so it learns the limits at once. (For git here, `+` keeps a path in the repository.)
- `-` **left out**: not in the snapshot or the repository (git here writes it to `.gitignore`).
- `!` **always left out**: files that look like they hold secrets, and `.git` folders. This can't be
  changed; git here puts them in `.gitignore` too, and refuses to commit if git would take one.

A temporary tree's list **starts with `w  ./`: the whole folder is writable**, because only the copy changes and
nothing reaches your folder until you `:merge`. You still review the list before the session starts. Everything else
holds: files that look secret, `.git`, hidden names, memory files and a `pyvenv.cfg` keep their own rules (left out,
or asked and never offered, whatever `w ./` says), every read-only list (the project's file, the profile's, what you
kept, this session's) still wins over `w ./`, and the folders hoplon suggests leaving out (dependencies, virtual
environments, build output, very big files and folders) are still suggested `-`. Your own folder is unchanged (edits
there are proposed and asked), and so are git here and a writing sub-agent's copy, whose list comes from its plan.
To start from nothing writable instead, set `"writable": []` in the profile's `work` (below), or write `r  ./` as
the first line; then hoplon won't start a temporary tree on a plain
"start": when the list marks nothing `w`, you choose: make the whole folder writable (`w`: the line `r ./`
becomes `w ./`, and you see the tree again before starting), edit the list (`e`), or go ahead read-only (`r`:
the model can read the folder and change nothing, and is told so). In hoplon-tui the question offers the same
three keys. hoplon suggests leaving out virtual environments,
`node_modules` and other dependency caches, `build/` and `dist/`, any file over 50 MB and any folder
over 500 MB; it goes by size, not file type, so large data and outputs show up whatever they are
called. Symlinks are never followed or copied. As in a sandbox run, a virtual environment's
packages and dependency caches aren't checked for secrets, and a folder with more than 50,000
entries is refused.

**What you see.** The list is shown as a tree in the chat, each line starting with its mark so it
reads without colour: writable in green, read-only plain, left out grey, always left out red. A
folder whose files share one mark is one line with its count and size; a folder of several marks
is opened. A path the list names that isn't in the folder yet (`w new.py`, `w lib/`) is shown too, marked
as new, with the mark the list gives it. You choose a temporary tree or git here, edit the list in `$EDITOR` (`e`; a list hoplon
can't read is refused whole, with the line and why), or cancel. The tree is shown again when the
session starts, and the model is told which paths are writable.

**Copying back.** When a temporary tree's session ends, hoplon shows what copying back would do,
file by file. `:merge` (`m` in hoplon-tui) copies the writable files the work changed into your
folder, or deletes one the work deleted; `:merge diff` (`d`) shows the diff first. A file is not
copied if it isn't writable, if you changed it in your folder since the snapshot, if a symlink is in
its way, or if its new version looks secret or holds an endpoint key (of 8 characters or more); those are listed, and the temporary tree is then kept
so the work isn't lost (`:leftovers` lists it). Otherwise the tree is removed once the work is
copied. A file the work made keeps the mode git recorded; one it changed keeps yours. Nothing is
copied without your `:merge`. Every check above is made for the branch you name, whichever others are
waiting.

## What the profile fills in

A profile's `work` block can list paths for the start list of a work session in a temporary tree:

```json
"work": {"start": "temporary", "writable": ["./"], "data": ["data/"], "leave_out": [".venv/"]}
```

- `start` is `"temporary"`, the only start there is today (left out, it is the same).
- `writable` become `w` lines (`./` makes the whole folder writable), and `leave_out` become `-` lines, each marked
  `# your profile`. Without `writable`, hoplon's own default applies: `w  ./`, the whole folder. Giving `writable`
  replaces that default with just the paths you list, and `"writable": []` means **nothing writable by default**: the
  list starts `r  ./`, as it did before hoplon made the folder writable by default. Paths are inside the project: no absolute path, no `..`; a trailing `/` means a folder.
- `data` is accepted and kept, but **does nothing in this release (kept for a later one)**: nothing reads it. The permissions
  screen and the profile summary say so beside it.

The list is filled in this order, and the first rule for a path wins (a longer path beats a shorter one, as always):
what you kept for the project, then the profile, then hoplon's defaults (`w ./`, unless the profile or what you kept
gives its own writable paths, and what to leave out). You then see the
list, and what you leave in it or edit is what the session starts with: **a profile only fills the list you review,
it never skips your review**. A path the project doesn't have is skipped. Anything always left out (secret-looking
files, `.git`) stays out whatever the profile says, and a profile can't make writable what you couldn't allow: hidden
and secret-looking names, memory files, a `pyvenv.cfg`, or a path on a read-only list. With no `work` paths in the
profile the list is what hoplon makes without them: `w ./`, with the same `-` and `!` lines. A git repository needs no list, and the profile's paths don't
apply there; neither do they apply to a writing sub-agent's copy, which has its plan's list. `/permissions` shows the
profile's paths with the source "your profile", and a writable path in the work copy that came from them says so.

## A writing sub-agent

The model can propose `delegate_write`, a sub-agent that does a task for you in its own work session. It is
offered only in coding mode with a sandbox, never inside a work session and never to a sub-agent. The
proposal (kind `agent_write`) is the plan you approve. A sample card:

```
Start a writing sub-agent on endpoint local (http://127.0.0.1:8080/v1), model big-model.
The task:
    add src/new.py
The list (everything not named is read-only):
    w src/
Checks, run offline when it finishes; it can't change or skip them:
    test -f src/new.py
Limits: 20 steps, 30 minutes, 200,000 tokens; its commands run offline.
It works on a private copy, on a branch of its own; nothing reaches your files until you :merge it.
```

In hoplon-tui the plan is a card with the same parts (what it may write, read and leave out, the checks, the
limits, the model and endpoint, then the task), and the agents tree and the list of branches waiting to merge show
how it ended ([hoplon-tui](hoplon-tui.md#the-right-column)).

Nothing is made or run before you accept, and nothing accepts it for you. It is refused, with a plain
reason, before asking you, when a work session is running, when the checkout is a git repository with
uncommitted changes to tracked files ("commit first"; untracked files are not in its copy), when the sandbox's network is on, or when one already started this
turn (one at a time, one per turn). The sub-agent works with the same rules as a session: read-only and
secret files, `.git` and anything outside the list are refused, and it can't change or skip the checks.
Anything beyond the plan that would ask you ends its run: nothing is asked of you, its state says it needs
you, and its report says what it asked for.

The steps are the profile's `steps_per_item` (20 by default), the time 30 minutes and the tokens 200,000
(its requests' totals, summed, counted before each request is sent). A profile can lower the time and the
tokens with `agents.write_minutes` (1 to 30) and `agents.write_tokens` (1,000 to 200,000), never raise them;
the card's "Limits" line, and `seconds` and `max_tokens` in the JSON proposal, are the ones that will apply,
and the run ends at the first limit it reaches, its work kept on its branch. `agents.write: false` turns the
tool off for the profile, and `agents.per_session` caps how many sub-agents of either kind a session starts.
One writing sub-agent a turn is not a setting.

It always ends (it never pauses): done, stopped, at a limit or on an error. Each way ends its session:
what it did is committed and published to its branch, and the branch joins the `:merge` list when it was
published and has commits (a run that changed nothing queues nothing and names no branch). The copy is
removed, except when a commit, the publishing or the removal fails: then it is kept on purpose, the run
ends as an error (never as done), its report and `:agents` row say what failed and where the copy is, and
`:leftovers` lists the copy. Your checkout and its branch are unchanged. `:agents` lists it with the kind
`writes` and, when it ends with one, its branch, with how many commits it holds (in a folder that isn't a git
repository: how many files `:merge` would copy back).

The list holds for commands too, not only for the file tools. Before its checks run and before every commit,
hoplon puts back any file the list doesn't mark `w` that a command changed or made (the sub-agent's
`finish_item` result, its report to the main model and the audit log's `work_reverted` say which), so the
checks run on exactly what is committed. `:merge` checks again: it refuses a writing sub-agent's branch that
names a path outside its list, and `:merge diff` says so. In a folder that isn't a git repository, copying
back takes only the `w` paths.

If hoplon is killed while a work session or a writing sub-agent runs, its copy is left behind. The next
start says so and offers to save its work to a branch or remove it ([After a crash](sandbox.md#leftovers)); a
copy records which agent made it, so `:leftovers` and the notice name the writing sub-agent. A copy kept
after a failed end shows its path in `:agents` as well. In hoplon-tui, when a writing sub-agent ends with work to
merge, the merge question is asked once, as soon as nothing else is being asked and you are not typing a
message (it never takes keys from a message you are writing); nothing merges until you answer `m`.

## Which files you are looking at

The files pane in hoplon-tui names the place it lists, with its path, and follows the session: `your folder`
before and after, `work copy (hoplon/work-N)` while a work session runs (the copy, or a non-git folder's temporary
tree), and `sub-agent NAME's copy` when you pick that writing sub-agent in the agents tree. hoplon announces each
change as a `place` event ([json-protocol.md](json-protocol.md)); the tree reloads itself, `r` reloads it by hand,
and nothing is shown under a header it wasn't read for. Listing a sub-agent's copy is read-only and goes through
the same checks as listing the copy of a work session. A writing sub-agent's copy does not move the pane by
itself: you pick it.

## Allowing a file during the session

In a temporary tree, the list can grow while the session runs, but only because you say so; the model can't
widen it by any tool.

- **A card.** When the model's `write_file`, `edit_file` or `delete_file` is refused only because the list
  doesn't mark the path `w`, hoplon asks you instead (REPL and hoplon-tui): `y` allow this file, `f` allow its
  folder (the folder it is in, `./` for the top level), or `n`. Allowing widens the list by that file or
  folder and nothing else; the call the card was about is then made again at once, exactly as the model gave it (same
  tool, same path), and the model gets its result, with no extra step. It goes ahead only if it would have applied
  without asking in the copy anyway: a call that would ask (the plan isn't approved yet, the file is hidden, or it or
  the new text looks secret) is not made, and the model is told to make its change again, which asks as before. A
  neighbouring file is not covered by the allow. Saying no leaves the file unwritten; the model is told that
  it stays read-only and not to suggest ending the session. A folder is allowed with what is under it, new
  files included; a file only that file, not its neighbours.
- **A command.** `:work allow PATH` (hoplon-tui: `/work allow PATH`) does the same without waiting for the
  model: `PATH/`, or a folder that exists, allows a folder, anything else a file (a new file needs its folder
  to be there). `:work` (`/work`) shows what is writable now. Exactly one word after `allow` is the command;
  anything longer is still a task.
- **What is never offered.** Hidden and secret-looking files, anything under `.git`, memory files, a
  `pyvenv.cfg` and files on the read-only list (`.hoplon/read-only` and the profile's) keep their own rules, whatever
  the list says, also under a folder you allowed: the model's change to them is refused or asks as before, and
  `:work allow` refuses them. So does a file whose contents look secret, until you mark it as holding none
  (`:not_secret`, before the session starts, as the snapshot leaves such a file out); a folder isn't looked into.
- **Copying back.** `:merge` follows the list as it is at the end, with the same checks as always: a file you
  allowed is copied back unless you changed it in your folder since the snapshot or its new version looks
  secret; one you never allowed is not copied.
- **The log.** Each widening is one `work_allow` record: the path, whether a file or a folder, the whole list
  now, `by: "user"`, and where it came from (`card`, `:work allow` or `wrapper`).
- **The permissions screen.** `:permissions w PATH` (hoplon-tui: `/permissions w PATH`, or `w` on an entry in
  the files pane) is the same allow, asked first at your keyboard; see below.

## The permissions screen

`:permissions` (hoplon-tui: `/permissions`) shows the rules in force, read from hoplon's own state each time and
never kept as a copy:

- **Files**, for your folder and, while a session is on, for the work copy: what is writable (in your folder an
  edit is still proposed and asked; in a work copy it applies without asking, and in a temporary tree only what the
  list marks `w`), what is read-only (the profile's `read_only`, then `.hoplon/read-only`, then what you marked in
  this session, each with where it came from), what is always hidden (names starting with a dot, secret-looking
  names, memory files, `.git` in a copy, a `pyvenv.cfg`), and data, which says it does nothing in this release.
- **Commands**: whether the model's commands run in the sandbox, whether it runs them itself, and whether the
  network is off.
- **Edits**: whether every edit asks.
- A plain line that commands you run yourself, in the shell or with `!`, are not held to any of these rules.

`:permissions r PATH` makes a file (or `PATH/` a folder) read-only for the rest of this session; `:permissions w
PATH` takes that mark off again, or, in a temporary tree, makes the path writable by the same allow as
`:work allow` (one path for it, logged as `work_allow`). Each change asks you first (`y`/`n`) and is logged as
`permission_mark` with `by: "user"`. What the mark does is what the read-only list does: the file tools refuse the
path without asking, sandboxed runs mount it read-only, and `:merge` stops on a session that changed it, so a
file the session has already changed can't be marked read-only. A mark lasts until hoplon exits unless you keep it for the project (below). A path that keeps its own rules (hidden and secret-looking files, `.git`, memory
files, a `pyvenv.cfg`) can't be made writable here, nor can one on the saved read-only list: edit that list
yourself. The model has no tool for any of this, and a sub-agent's engine refuses it. In the files pane `w` and `R`
on an entry open the same question for that path; the pane changes nothing itself.

### Keeping a choice for this project

`:permissions project w PATH` and `:permissions project r PATH` (hoplon-tui: `/permissions project w PATH`) do what
`w` and `r` do now and also keep the choice for this project; `:permissions remove PATH` forgets a kept one. Each asks
you first and is logged (`permission_save`, `permission_remove`: `path`, `mark`, `scope: "project"`, `by: "user"`,
`source`). One choice per path: a later one replaces it.

- **Where they live.** One small file per project, `~/.config/hoplon/projects/KEY.json` (mode 0600), where KEY comes
  from the project's real path. It is not in the project, so nothing an agent writes there, nothing the sandbox is
  given and nothing in a work copy is it. Delete a file to forget a whole project's choices; they are not temporary
  files and `hoplon --leftovers` doesn't list them. (They are small and cost nothing to leave.)
- **What they do at the next start.** A kept `r` is a read-only rule like the profile's list, shown as "this project".
  A kept `w` is a line on the list a work session in a temporary tree starts from (`w  PATH  # you kept it writable
  for this project`) when the path is there, and while one is kept, hoplon's default `w ./` no longer fills the list
  (the list starts `r  ./` with your kept paths writable); you still see the list before it starts, and a session in a git copy or
  your own folder (where an edit asks anyway) isn't changed by it.
- **What can't be kept writable.** The same as `:permissions w`: hidden and secret-looking names, `.git`, memory
  files, a `pyvenv.cfg`, and anything on a read-only list, including a path you kept read-only. A kept `w` that is no
  longer allowed (you edited the file, or a read-only rule now covers it) is ignored when hoplon starts, said once,
  and shown on the screen as ignored until you remove it.
- **The screen** shows each writable path and read-only rule with where it comes from (hoplon's default, this
  project, this session, or the list the session started with) and, last, what is kept for this project.
- **The first time.** In a project with nothing kept and no read-only list (neither `.hoplon/read-only` nor the
  profile's), the REPL and hoplon-tui ask once which paths are writable, with today's defaults filled in (your
  folder: edits ask; a work copy: the whole folder writable, and you review the list first). One key (Enter in the REPL, `y` in hoplon-tui)
  keeps them as they are, which changes nothing about what hoplon does; in the REPL you can also type paths to keep
  writable for work copies (`n` asks again next time). The answer is kept for the project, so it isn't asked again.
  A run with a prompt (`hoplon "..."`, or the JSON mode started with one) never asks, and neither does a sub-agent.
- **The profile** isn't part of this: choices for every project come with the profile's `work` settings
  ([below](#what-the-profile-fills-in)).
