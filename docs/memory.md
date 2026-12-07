# Memory across sessions

hoplon supports optional, security-first cross-session memory: plain Markdown files that the user approves and blesses before the model can see or read them. Nothing is written or loaded silently.

## Scopes and layout

Each memory is a single UTF-8 Markdown file (`<slug>.md`, at most 4 KiB) with a `# Title` first line and concise notes below it:

- **`user` scope:** `~/.config/hoplon/memory/<slug>.md` (mode `0600` in a `0700` directory). Follows you across projects. In remote mode (`hoplon-tui --remote`), your blessed user memories are exported over ssh like skills (read-only on the remote host).
- **`project` scope:** `.hoplon/memory/<slug>.md` at the repository root (or working directory outside git). Can be committed and shared with teammates.

## Trust model and blessing

Every memory — user and project alike — is verified by SHA-256 hash in `~/.config/hoplon/blessed.json`, just like skills:

- Committed `.hoplon/memory/*.md` files from a repository start **`unblessed`** and are neither listed in the system prompt nor readable by `read_memory` until you inspect and bless them with `hoplon --bless .hoplon/memory/<slug>.md` (or `:bless` / `/bless`).
- Memories you approve on a `propose_memory` card, accept at the end of a work session, or save via `:memory edit` / `/memory edit` are blessed automatically by hash.
- Any external edit (for example via `git pull` or another tool) marks the memory **`changed`** and blocks loading until you review and bless it again.

## How the model uses memories

- **Index only in the system prompt.** Blessed memories (without secrets) appear as a compact `# Memories` one-line index (`- scope/name: title [updated YYYY-MM-DD]`), capped at 80 entries and 8 KiB. Full memory bodies are never stuffed into every request.
- **On-demand reading (`read_memory`).** When a listed memory is relevant, the model calls read-only `read_memory(scope, name, reason)`. hoplon verifies its blessed hash, re-checks for secrets, masks output, logs `memory_load`, and returns the body wrapped in an `external_block` fence as context only.
- **Staleness hints.** For `project` memories, backticked relative paths (such as `` `src/foo.py` ``) that no longer exist under the project root are flagged with `stale?` in the index, listings, and `read_memory` notes.
- **Proposing memories (`propose_memory`).** The model calls `propose_memory(scope, name, title, content, provenance, reason)`. Outside a work session, hoplon **always asks**: the card shows the full text (or unified diff when updating), what the model claims the memory came from (`provenance`), hoplon's own record of recent sources read/shared during the turn (`turn sources`), and any hidden or control characters. You can **accept**, **edit in `$EDITOR`**, or **decline**.

## Autonomous `/work` sessions

During an autonomous `/work` session, `propose_memory` never interrupts the run and never writes to disk. Instead, hoplon defers up to 20 candidate memories in memory (`work_defer`, logged as `memory_defer`) and presents them for your review — `[y]es`, `[e]dit`, or `[n]o` — when the work session ends (in `hoplon-tui`, via `/memory review` or right after the merge prompt).

## Security boundaries

- **Off-limits to file tools and sandboxes.** `read_file`, `write_file`, `edit_file`, `delete_file`, and `search_files` refuse `.hoplon/memory/*` (and `~/.config/hoplon/` is outside the working directory). `Sandbox.masks()` hides `.hoplon/memory` as an empty directory inside sandboxed runs.
- **No secrets in memory.** Secret patterns (`looks_secret`) and endpoint API keys are refused on `propose_memory`, `:memory edit` / `/memory edit`, `hoplon --bless`, and again on load (`blessed_memories` / `read_memory`). Memories are never excused by `not-secret.json`.
- **Context only.** Memories cannot approve proposals, trust commands, enable skills or tools, or change sandbox settings.
- **Private storage & symlink refusal.** User memories are written `0600` (`write_private`) and opened through `open_state_file` (refusing group/world-writable or wrong-owner files). Symlinks in memory directories or files are refused in both scopes.
- **Audit log.** Every memory change and read is logged to `audit.log`: `memory_add`, `memory_edit`, `memory_load`, `memory_forget`, `memory_defer`, and `bless` (`kind: "memory"`).

## Commands

- CLI: `hoplon --list-memories [--json]`, `hoplon --bless PATH`
- REPL: `:memory`, `:memory show SCOPE/NAME`, `:memory edit SCOPE/NAME`, `:memory forget SCOPE/NAME`, `:bless PATH`
- TUI (`hoplon-tui`): `/memory`, `/memory show SCOPE/NAME`, `/memory edit SCOPE/NAME`, `/memory forget SCOPE/NAME`, `/memory review`, `/bless PATH` (plus a `MEMORY` summary in the info panel, and `e` to edit on a waiting `propose_memory` card)
