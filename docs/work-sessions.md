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
   merge. Before merging, git checks for conflicts without changing anything: a merge that would conflict,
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
and time. `:work end` (or exiting hoplon) ends the session; `:work` shows how far it has got. In
hoplon-tui, `/work TASK`, `/work` and `/work end` do the same, and the info panel's WORK section shows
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
  `model`, its own default). It reads files, so it sees the project too. In remote mode only the
  profile's endpoint can be reached, so it plans as well, with a notice.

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
- `r` **read-only**: in the snapshot; the model can read it, and its edits to it are refused, with
  the reason, so it learns the limits at once. (For git here, `+` keeps a path in the repository.)
- `-` **left out**: not in the snapshot or the repository (git here writes it to `.gitignore`).
- `!` **always left out**: files that look like they hold secrets, and `.git` folders. This can't be
  changed; git here puts them in `.gitignore` too, and refuses to commit if git would take one.

Nothing is writable until you mark it `w`. hoplon suggests leaving out virtual environments,
`node_modules` and other dependency caches, `build/` and `dist/`, any file over 50 MB and any folder
over 500 MB; it goes by size, not file type, so large data and outputs show up whatever they are
called. Symlinks are never followed or copied. As in a sandbox run, a virtual environment's
packages and dependency caches aren't checked for secrets, and a folder with more than 50,000
entries is refused.

**What you see.** The list is shown as a tree in the chat, each line starting with its mark so it
reads without colour: writable in green, read-only plain, left out grey, always left out red. A
folder whose files share one mark is one line with its count and size; a folder of several marks
is opened. You choose a temporary tree or git here, edit the list in `$EDITOR` (`e`; a list hoplon
can't read is refused whole, with the line and why), or cancel. The tree is shown again when the
session starts, and the model is told which paths are writable.

**Copying back.** When a temporary tree's session ends, hoplon shows what copying back would do,
file by file. `:merge` (`m` in hoplon-tui) copies the writable files the work changed into your
folder, or deletes one the work deleted; `:merge diff` (`d`) shows the diff first. A file is not
copied if it isn't writable, if you changed it in your folder since the snapshot, if a symlink is in
its way, or if its new version looks secret; those are listed, and the temporary tree is then kept
so the work isn't lost (`:leftovers` lists it). Otherwise the tree is removed once the work is
copied. A file the work made keeps the mode git recorded; one it changed keeps yours. Nothing is
copied without your `:merge`, and the writable list can't change during the session.
