# FAQ

Short answers, each with a link to where it is explained in full.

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
  to hidden and secret-looking files and `pyvenv.cfg`. Before you approve it, every edit asks.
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
