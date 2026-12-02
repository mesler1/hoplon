# Git tools: which one to use

These inspect the current Git repository read-only, with hooks, fsmonitor, external diff drivers, and optional index locks disabled. Prefer them to proposing `git status`, `git log`, `git diff`, or `git show` in the user's shell.

- **What changed right now?** Start with `status` and `diff_stat`, then `diff` (unstaged) or `diff_staged` (staged) when you need the full patch.
- **Recent history:** `log` (choose a small `count`, e.g. 10–20) or `branches` for branch layout.
- **Inspect one commit:** `show` with a SHA or ref (`HEAD`, `HEAD~1`, a tag, or a branch name).

None of these tools modifies the repository, commits, fetches, or pushes; any write or remote Git operation still requires the user's shell or a work session.
