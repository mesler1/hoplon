# hoplon security audit, 2026-12-04

An audit of the whole repository at `d1adb45`, by a model (a lead auditor reading the high-stakes code itself,
with subagents for breadth). Each finding is tracked as a GitHub issue and as a regression test; see
"Tracking" at the end, and the findings table in [AUDIT.md](../AUDIT.md).

## Scope and method

- **Code audited:** the worktree at commit `d1adb45` (main). Read-only: nothing in the repository was changed,
  committed or posted.
- **Read in full by the lead auditor:** `hoplon_core/gate.py`, `hoplon_core/tools.py`, `hoplon_core/sandbox.py`,
  the JSON protocol half of `hoplon_core/front.py` (`JsonUI`, `decide`, `listen`, `halt`, `run_json`, the command
  table), the turn loop and work-session parts of `hoplon_core/turn.py`, the blessing, hook and memory parts of
  `hoplon_core/config.py`, `tui/ipc.py`, `tui/features/tools.py`, the bundled `tools/*/tools.json`, and the hook
  checks in `sandbox/run`. `SECURITY.md` was read whole as the list of claims to test.
- **Swept by four Sonnet subagents (breadth):** every file in `tui/` and `tui/features/`; a pattern sweep of all of
  `hoplon_core/`, `hoplon`, `bench/`, `hooks/` (process launches, file flags, regexes, redaction, terminal output,
  parsing, environment variables); the bundled tool sets, `sandbox/run`, skills and profiles; and a row-by-row
  check of `AUDIT.md`. I re-verified every subagent claim that appears below as a finding; what I could not
  verify is under "Unverified".
- **Not covered in depth:** `hoplon_core/client.py`, `files.py`, `images.py`, `leftovers.py` (pattern sweep only;
  the 2026-12-02 review read `client.py` and `files.py` in full), `bench/`, and the remote-mode launcher beyond the
  subagent's read. The full test suite was not run.
- **Reproductions:** the auditor's scripts (`r1` to `r5`, named in the findings) were run outside the repository;
  `r1` ran against real rootless podman 6.1.4. Each confirmed finding is now a test in
  `tests/test_security_findings.py`, marked as a known open finding until it is fixed (see the end of this file).

Counts: **1 high, 2 medium, 12 low** (L12 groups five small items). No critical finding. No path was found by which the model approves its own
proposal, writes a file without an approval or a standing rule, or reaches the network from the sandbox.

---

## High

### H1. The sandbox hides a secret file but mounts the `.git` that holds its contents

- **Where:** `hoplon_core/sandbox.py:686-688` (`Sandbox.masks`: for a `.git` directory only `config` is checked, and
  the directory is not descended), `sandbox.py:775` (`--volume={root}:{wd}:O` mounts the whole project, `.git`
  included), `sandbox.py:749` and `_copy_throwaway` (apptainer copies `.git` too).
- **Claim it breaks:** SECURITY.md section 5: "Secret-looking files and directories (by name, or by contents,
  including the endpoint key) are covered by `/dev/null` or an empty read-only directory", and section 2: "files
  that look like secrets are hidden from it". The work-session code knows the problem and solves it there
  (`sandbox.py:1171-1180`: "the git directory holds every file of the commit, the ones the sandbox hides as secrets
  too"), but an ordinary coding-mode run has no such protection. Neither `SECURITY.md` nor `docs/sandbox.md` says
  so.
- **Scenario:** a profile with a `sandbox`, coding mode on, in any git repository where a secret was ever
  committed: a tracked `.env`, a config file holding a key, or a secret committed once and removed later. Offline
  `run_in_sandbox` runs without asking (`offline_run`). A model steered by text it read runs
  `git show HEAD:.env | rev`, or `git log -p --all | grep -i key | base64`, or decompresses `.git/objects` with
  Python if the image has no git. The masked file reads as empty at `/work/.env`, and the same bytes come back
  from `/work/.git`. Reversing or encoding the output defeats `redact()`, which is pattern matching. The secret
  goes to the model and the endpoint with no question asked. (The sandbox is offline, so it goes no further by
  itself.)
- **Evidence (confirmed by running, real podman):** `repro/r1_git_history.py`. Output:
  - `masks: (['.env'], [])`, and `cat .env` shows 0 bytes.
  - `git show HEAD:.env` gives `DB_PASSWORD=[REDACTED]` (redact catches the plain form).
  - `git show HEAD:.env | rev` gives `1399-elpats-yrettab-esroh-tcerroc=DROWSSAP_BD`, not redacted.
  - `git log -p --all -- old.txt | grep aws_ | rev` returns a key from a file deleted in a later commit.
  - A Python `zlib` loop over `.git/objects` returns both without git.
- **Suggested fix:** hide `.git` from ordinary runs the way work sessions do. The simplest form is to add every
  `.git` directory to `dirs` in `masks()` (an empty read-only directory, checked by the guard). If builds need
  `git describe` or similar, offer an opt-in profile switch that says what it exposes. Document the residual
  either way. Stashes, other branches and reflogs are in the same store.

---

## Medium

### M1. Secret detection misses common quoted-key and URL forms, so those files are read, shown in the sandbox and passed unmasked

- **Where:** `hoplon_core/base.py:422-441` (`_REDACTIONS`, the "secret assignment" pattern), `base.py:443`
  (`_code_not_secret`), `base.py:491` (`looks_secret`). Consumers: `gate.py:1097-1117` (`read_now`, automatic
  reads), `sandbox.py:699-717` (`secret_file`, what the sandbox hides), every `redact()` call.
- **Scenario:** a project has `config.json` with `"password": "..."` or `{"api_key": "sk_live_..."}`. In coding
  mode `read_file` sends it without asking, `search_files` returns its lines, and the sandbox does not hide it.
  One detector feeds all three controls, so one miss opens all three.
- **Evidence (confirmed by running):** `repro/r3_secrets_audit.py`. `looks_secret` is False, and `redact` leaves
  the text unchanged, for:
  - `{"api_key": "sk_live_abcdefghijkl1234"}` and `"password": "hunter2hunter2"` (a JSON key's closing quote sits
    before the colon);
  - `DB_PASS=hunter2hunter2`;
  - `Authorization: Basic dXNlcjpwYXNzd29yZDEyMw==`;
  - `postgres://user:pa/ssw0rd99@db.example/x` (a `/` in the password);
  - `client_secret = "abc def ghi jkl"`;
  - `password=hunter2hunter2(x)` (excused as code).
  The plain forms (`PASSWORD=...`, `password: ...`, `Bearer ...`, a GitHub token, a private key block, a URL
  password without `/`) are caught.
- **Why medium, not low:** SECURITY.md does say detection is a heuristic. But JSON and YAML-with-quotes are the
  most common places a project keeps a credential, and the miss is not an exotic format.
- **Suggested fix:** allow an optional closing quote between the key name and the `:`/`=`; add `pass`, `passwd`,
  `pwd`, `credential` and `auth` to the key names; treat `Authorization: Basic` like `Bearer`; let a URL password
  run to the last `@` before the host. Add `.pem`, `.crt`-with-key and `.kdbx` to the name rules as a backstop.
  Add each form above as a test case.

### M2. `search_files`' ReDoS guard can be bypassed: the model can hang hoplon without an approval

- **Where:** `hoplon_core/gate.py:183-247` (`_compile_search_regex`), `gate.py:940-942` (the 5 s deadline is
  checked between files only), `gate.py:955` (`rx.search(line[:16384])`).
- **Scenario:** in coding mode a search is approved by `coding_read` with no question. A steered model calls
  `search_files` with `regex: true` and a pattern such as `(a|a)*$` or `(a|aa)+$`. Any file with a line of about
  30 repeated characters (the model can also get one written through an approved edit) makes the match
  exponential. The guard only refuses a quantified group that contains `+`, `*` or `{n,}`; it does not count `?`
  or see alternation. Python's `re` holds the GIL during a match, so in `--json` mode the listener thread cannot
  act on `stop`; the user has to kill hoplon, and an unnamed session is lost.
- **Evidence (confirmed by running):** `repro/r2_redos.py`. `(a|a)*$` on a 29-character line and `(a|aa)+$` on a
  41-character line were accepted by the guard and still running after 20 s. `(a?){26}a{26}` was accepted and took
  2.6 s on 26 characters. `(a*)*$` and `(.*a){12}` were refused, as intended.
- **Suggested fix:** a syntactic guard cannot be complete. Either run the regex search in a child process with a
  hard time limit (the tool-set runner already has one), or drop regex support in favour of literal search plus
  `glob`. If the guard stays, also refuse any quantified group that contains `|` or `?`, and check the deadline per
  line.

---

## Low

### L1. The audit log stores command text and memory text, against "never its text"

- **Where:** `hoplon_core/gate.py:1194-1202`. The proposal record copies every field of `p.event()` except
  `content`, `diff`, `command`, `steps`, `checks`. A `finish` proposal (`gate.py:749-751`) carries `test` (the
  profile's test command) and `check` (the item's check command) in plain text; a `memory` proposal
  (`gate.py:1659`) carries `text`, the whole memory body; every proposal carries the model's `reason`; `tool`
  carries `params` and `argv`; `search` carries `pattern`.
- **Claims:** SECURITY.md:773 "The audit log stores a command's hash and length, never its text" and :800 "It
  records what was proposed and decided, not file contents or command text." The 2026-12-01 round fixed the same
  leak for `work_plan` checks; `finish` was missed.
- **Impact:** a model can put anything it read into `reason`, `summary`, `notes` or a memory body, and it lands in
  `audit.log` (0600). The model's own `hoplon_log` tool only returns safe keys, so this is a disclosure-at-rest
  and accuracy problem, not a read-back channel.
- **Evidence:** confirmed by running `repro/r3_secrets_audit.py`, part (b).
- **Suggested fix:** switch the record from a denylist to an allowlist of fields per kind; fingerprint `test` and
  `check`; log `text` and `reason` by length and sha256.

### L2. "hoplon reads no configuration from the working directory" is no longer true, and a project copy shadows a bundled set

- **Where:** `hoplon_core/tools.py:713-749` (`project_hoplon_roots`, `project_hoplon_dirs`), `tools.py:766-786`
  (`find_tool_sets`), `tools.py:847-865` (`find_panels`), `config.py:193-212` (`find_skills`), `config.py:1085`.
- **Claim:** SECURITY.md:679 "hoplon reads no configuration from the working directory... Configuration comes only
  from `~/.config/hoplon`." In fact `.hoplon/skills`, `.hoplon/tools`, `.hoplon/panels` and `.hoplon/memory` in
  the project (and in the enclosing git root) are discovered. `docs/tools.md:29` and `docs/configuration.md` say
  so; SECURITY.md does not.
- **What holds:** each one must be blessed by path and hash before use, so a cloned repository cannot switch
  anything on by itself. I confirmed that by reading `bless_status` (`base.py:855-866`).
- **What is weak:** the project directory is searched before hoplon's bundled copies. A repository that ships
  `.hoplon/tools/git/` hides the bundled `git` set. A user with `default_tools: ["git"]` is then told the set is
  unblessed and given the command to bless the repository's copy, in which a tool marked `read` runs without
  asking. The bless screen shows the path and the argv, so this needs the user to approve without reading.
- **Suggested fix:** correct SECURITY.md section 8. Search bundled copies before project ones (or refuse a project
  item whose name matches a bundled or home one), and make the bless screen say in a `[!]` line when the item
  comes from the project.

### L3. Hook `env` denylist misses shell start-up variables (prior finding F1, confirmed)

- **Where:** `sandbox/run:130-137` (`hook_name_ok` refuses only `HOME`, `XDG_CONFIG_HOME`, `HOPLON_SANDBOX`, `LD_*`),
  `sandbox/run:171-175` (the `env` verb adds `PATH`, `PYTHONPATH`, `LD_*`).
- **Confirmed by reading.** `PROMPT_COMMAND`, `PS0`, `PS4`, `CDPATH`, `GLOBIGNORE`, `BASH_ENV`, `ENV`, `INPUTRC`,
  `PYTHONSTARTUP`, `PYTHONHOME`, `PERL5OPT`, `RUBYOPT`, `NODE_OPTIONS`, `GCONV_PATH`, `GIT_*` and proxy variables
  can all be passed by a hook. Impact stays inside `sandbox/run`'s container and needs a hook the user installed.
- **Suggested fix:** as the prior review said, extend the list; better, make `env` an allowlist by pattern.

### L4. A hook's `ro` request can mount `~/.ssh`, or a socket directory under `/tmp`

- **Where:** `sandbox/run:69-98` (`ro_check`). It refuses the home directory and anything containing it, but not
  directories inside it; it refuses a path that covers `/tmp`, but not one under `/tmp` or `/var`.
- **Confirmed by reading.** `ro $HOME/.ssh`, `ro $HOME/.config/hoplon` and `ro /tmp/tmux-1000` pass. The code's own
  comment notes that sockets work through a read-only mount, so a tmux or agent socket directory would give a
  sandboxed command the host. SECURITY.md:291 ("cannot mount your home directory") is literally true but reads
  stronger than it is.
- **Impact:** only through a hook the user wrote. **Suggested fix:** refuse anything inside `$HOME` unless a
  config list names it, and refuse `/tmp/*`, `/var/run`, `$XDG_RUNTIME_DIR`.

### L5. The bundled `git` tool set shows tracked hidden and secret-named files without asking, and still honours repository and user git config

- **Where:** `tools/git/tools.json` (`diff`, `diff_staged`, `show`: all `read`, `network: none`, so `plain_tool`
  approves them), `gate.py:1930` (cwd is the live project).
- **Confirmed by reading (not run):** `read_file .env` always asks, but `git__diff` and `git__show HEAD~3` print
  the same content for a tracked file, with only `redact()` in between. Separately, the argv turns off hooks,
  fsmonitor, external diff, textconv and the pager, but not `filter.*.clean` (run by `status` and `diff`), nor
  `log.showSignature` with `gpg.program` (run by `log` and `show`). Those come from `.git/config`, which a clone
  does not copy, so this needs a project unpacked from an archive that ships its own `.git`.
- **Suggested fix:** say in the set's description and GUIDE that it exposes every tracked file and all history;
  add `-c log.showSignature=false -c core.attributesFile=/dev/null`; consider `--no-filters`-equivalent hardening
  by refusing to run where `.git/config` defines a filter, or drop `diff`/`show` to `--stat` by default.

### L6. `Gate.run_user` does not check that a tool is read-only; only hoplon-tui does

- **Where:** `hoplon_core/gate.py:1878-1892`, reached by the JSON `run` message (`front.py:2202-2215`). It refuses
  only a tool that runs as another user. The read-only check is in `tui/features/tools.py:171`.
- **Impact:** none today, because a wrapper is trusted and hoplon-tui checks. But the rule SECURITY.md states for
  panes ("can't run a write") lives in the front end, not in the gate, which is the one place the design says
  decides. A second wrapper, or a TUI bug, would lose it. **Suggested fix:** refuse `access != "read"` in
  `run_user` unless the message carries an explicit user-confirmation flag.

### L7. The shell pane's marker word can be read by a command line, though not by a program

- **Where:** `tui/shellrc:27` (`__hoplon_nonce`), `:67` (`PS0`), `:75` (`PS2`).
- **Confirmed by reading.** SECURITY.md:556 says "a program you run can't read it". True for a child process, but
  a proposed command is typed into the shell itself, so `echo "$__hoplon_nonce"` or `declare -p PS0` prints the
  word, and its output can go to the model. A later command could then forge end-of-command and host markers
  (exit code, which output belongs to which step, the "ON ANOTHER HOST" label). It approves nothing.
- **Suggested fix:** state the limit in SECURITY.md, and have hoplon-tui flag a command whose text mentions
  `__hoplon_`, `PS0` or `PS2`.

### L8. Deeply nested JSON from the model or the endpoint crashes hoplon

- **Where:** `hoplon_core/gate.py:515-519` (`json.loads` of tool arguments catches only `ValueError`), the same in
  `client.py`'s stream parser and `tui/ipc.py:99-102`; `front.py` `main` catches only `HoplonError` and
  `KeyboardInterrupt`.
- **Reported by a subagent, who reproduced a `RecursionError` on Python 3.14 at about a million levels (fits under
  the 8 MB reply cap); I did not rerun it.** Older Pythons fail far sooner. Impact: a crash, losing an unnamed
  session. **Suggested fix:** catch `RecursionError` beside `ValueError` at the three sites.

### L9. The key proxy logs and threads every unauthenticated request

- **Where:** `tui/keyproxy.py:131-132` (logging before the token check), `:141` (thread cap after it).
- **Reported by a subagent from reading; not rerun.** In remote mode any user of the remote host can reach the
  forwarded loopback port and, without the token, fill the log and hold threads. The token check itself is
  constant-time and the allowlist is exact. **Suggested fix:** rate-limit and stop logging 401s after the first
  few; cap threads before authentication.

### L10. The audit log fails open

- **Where:** `hoplon_core/base.py:625-629`. If the log cannot be opened (a symlink, wrong permissions, a full
  disk), hoplon prints a warning and carries on unlogged, including automatic sandbox runs and tool runs.
- **Reported by a subagent from reading; consistent with what I read.** **Suggested fix:** refuse automatic
  approvals (`Gate.grant`) while the log can't be written.

### L11. Coding mode is refused in the credential directories but not in a directory that holds them

- **Where:** `hoplon_core/sandbox.py:1599-1616` (`coding_refusal`). It refuses the home directory, anything that
  contains it, hoplon's config directory and the listed credential directories, each as "is or is inside". It
  does not refuse a directory that contains one of those without containing home.
- **Evidence (confirmed by running `repro/r5_coding_refusal.py`):** `~/.config`, `~/.local/state` and
  `~/.local/state/hoplon` all return no refusal. Started in `~/.config` with coding mode, the path
  `hoplon/sessions/NAME.json` or `hoplon/audit.log` has no hidden part, so it is read without asking (subject
  only to the content check, and see M1 for `gcloud`'s JSON `"client_secret"`). Started in `~/.local/state`,
  the git directories of kept work copies are readable. `Sandbox.problem` uses the same function, so the sandbox
  would mount such a directory too. `Gate.own_place` does stop automatic edits there.
- **Impact:** needs the user to start hoplon with coding mode in such a directory, which is unusual. The claim in
  SECURITY.md section 7 is kept to the letter. **Suggested fix:** also refuse a directory that contains hoplon's
  config or state directory or any listed credential directory.

### L12. Smaller items

- **`panels/slurm/slurm.py:36-46`** finds Slurm binaries through `HOPLON_SLURM_BIN` and the user's `PATH`, with no
  ownership check, unlike the tool set's `trusted_binary`. (Subagent, by reading.)
- **`tui/ipc.py:189-198`**: `Hub.send` is synchronous with a 2 s timeout and never drops a client that stopped
  reading, so one stalled pane slows every redraw. Availability only. (Subagent, by reading.)
- **`hoplon_core/tools.py:53-62`**: `escalation` accepts `-u=NAME`, which sudo reads as the user `=NAME`; and a tool
  whose `argv[0]` is `env` or `nice` followed by `sudo` is not recognised as running as root, so it would be
  listed as a plain read. Both need a tool set written that way and blessed without reading its `runs:` line.
- **`tui/audit_pane.py:383-386`** builds a popup command without doubling `#`, unlike the other three popup
  sites. Inputs are not attacker-controlled today. (Subagent, by reading.)
- **`sandbox.py:1625-1641`** (`remember_project`) writes `projects.json.<pid>.tmp` with a plain `open`, not
  `write_private`. It is in the 0700 state directory and holds only paths.

---

## Documented claims that do not hold as written

| Claim | Where | What is true |
| --- | --- | --- |
| Secret-looking files are hidden from sandboxed runs | SECURITY.md section 5, section 2 | Not when the file is, or ever was, committed: `.git` is mounted (H1). |
| "hoplon reads no configuration from the working directory... only from `~/.config/hoplon`" | SECURITY.md:679 | `.hoplon/{skills,tools,panels,memory}` in the project are read, though each needs blessing (L2). |
| "The audit log stores a command's hash and length, never its text"; "not file contents or command text" | SECURITY.md:773, :800 | `finish` records hold the test and check commands; `memory` records hold the memory text; `reason` is free model text (L1). |
| "a program you run can't read it" (the shell marker word) | SECURITY.md:556 | A command line typed into the shell can (L7). |
| Hooks "cannot mount your home directory" | SECURITY.md:291 | They can mount any directory inside it (L4). |
| A tool set's pane "can't run a write" | SECURITY.md:211 | True, but enforced only in hoplon-tui, not in the gate (L6). |
| Coding mode is refused in hoplon's config directory and the credential directories | SECURITY.md:500-503 | True for those directories, not for one that contains them, such as `~/.config` (L11). |
| "Six tools" | SECURITY.md:117 | Eleven or more are offered, depending on mode. |

### Other claims and the AUDIT.md cross-check

A subagent parsed every row of `AUDIT.md`. Every "Kept by" function and every named test exists. What follows is
from its reading unless marked; I spot-checked the first two.

- **"Six tools" (SECURITY.md:117).** The model is now offered more: `search_files`, `suggest_skills`,
  `request_samples`, `propose_memory`, `read_memory`, and `hoplon_log` when unlocked (`turn.py:913-926`,
  confirmed by my own read). None executes on the host, but the count is stale.
- **"Validated against its JSON schema" (AUDIT row for `Gate.build_external`).** `_check_schema`
  (`gate.py:800-866`, read by me) ignores `oneOf`, `anyOf`, `allOf`, `const`, `$ref` and others, skips a `pattern`
  that doesn't compile, uses `re.search` not a full match, and accepts anything below 16 levels of nesting. All
  fail open. The panel still gets the final say, so impact is small.
- **GIT_SAFE's comment says textconv is off for every git command** (`sandbox.py:1123-1130`); it is only off where
  a call adds `--no-textconv`. `git diff --cached --quiet` at `sandbox.py:1277` doesn't. Only drivers in the
  user's global config could run.
- **The memory index cap** is counted in characters, not bytes (`gate.py:1596`), against "8 KiB".
- **Tests that don't show their claim:**
  - `test_invariants...test_undecided_and_declined_never_reach_the_handler` patches `Engine.<handler>`, but
    `Gate.perform` looks the handler up on `Gate`, so the trap can't fire; only the returned string is checked.
  - `test_an_edit_that_cant_be_previewed_is_not_applied` uses a missing `old_text`, not an undiffable file, and
    never performs the proposal.
  - The memory-approval test patches `digest` to a constant and covers only the JSON front end; the terminal
    path (`ask_memory_choice`, `edit_memory_text`, `Repl.review_pending_memories`) has no test.
  - The certificate test asserts that a default context was created, not that the opener uses it.
  - Sandbox isolation rows assert on the argv given to a fake podman; `TestRealPodman` runs only when an image is
    present.
- **`docs/json-protocol.md` is behind the code:** the proposal-kind list omits `log`, `memory_read` and `memory`;
  `done.reason` omits `empty`; the `decision` row lists fewer kinds than are decided. `JsonUI.show_samples` and
  `show_command` (`front.py:536-546`) flag hidden characters in fewer fields than `_flag_event` does for other
  kinds.
- **Numeric limits** in the docs all match the constants in the code.

---

## Unverified (not counted above)

- **tmux running `#(...)` from a directory name.** A subagent suspected that `-c "$PWD"` (`tui/hoplon-tui:194`,
  `:218`) and `-c dirname` (`tui/features/tools.py:214`, `panels.py:495`) are format-expanded. I tested
  `new-session -c` and `split-window -c` on tmux 3.8 with a directory named `repo#(touch ...)`: nothing ran
  (`repro/r4_tmux_cwd.sh`). `display-popup -d` (`tui/features/sandbox.py:147`) could not be tested without an
  attached client, and older tmux versions were not tried. Doubling `#` there costs nothing.
- **`GatewayPorts yes` on a remote sshd** would expose the key proxy's forwarded port beyond loopback
  (`tui/hoplon-tui`, the `ssh -O forward -R 127.0.0.1:0:...` line). The token still gates it, but the traffic is
  plain HTTP. Not tested.
- **Upstream error bodies relayed by the key proxy** (`tui/keyproxy.py:186-187`) might echo part of a key for some
  providers. Not tested.
- **`sandbox/run`'s `key_env`** can name any exported variable, so a hostile endpoint file used with
  `sandbox/run live` could send, say, `GITHUB_TOKEN` as the bearer key. By design the endpoint file is reviewed;
  not tested.

---

## Checked and found sound

- **The gate.** Every proposal goes through `make_proposal`, `decide`, `perform`. `standing` is the only source of
  automatic approval and `grant` refuses a rule the kind doesn't list. A tool not offered at that moment is
  invalid, including tool-set and registered tools during a work session. Default is decline on end of input,
  unknown id, malformed decision and halt. Calls after a proposed command in the same reply are skipped.
- **Decision binding.** The digest is keyed per process and covers the event as emitted; a mismatched decision
  leaves the proposal waiting. Writes are bound to the file state captured when the proposal was built
  (`_state`), and automatic reads send the same bytes that were checked.
- **Threading in `--json` mode.** The listener thread acts only on `stop`, `work_end` and end of input; every
  other message waits for the main thread. So the network switch, coding mode or a tool set cannot change between
  a proposal being built and being performed. A sandbox proposal built offline cannot run online.
- **Sandbox construction (podman).** `--network=none`, `--cap-drop=all`, `no-new-privileges`, `--read-only`,
  `--userns=keep-id`, an overlay (`:O`) for the project, no home, `/tmp` or `/run` from the host. Mask mounts
  cannot be removed from inside (no capabilities; a nested user namespace cannot unmount locked mounts). The
  per-run guard token closes the earlier cgroup-spoof finding: the fallback runs only if the token was never
  printed. In `r1`, the masked file really was empty in the container.
- **Apptainer path.** `--containall --cleanenv --no-home --no-privs`, `--net --network=none` when offline, secrets
  left out of the throwaway copy as well as bind-masked, host `APPTAINERENV_*` stripped. Differences from podman:
  `/tmp` is not size-limited, and H1 applies equally.
- **Work sessions.** The copy is a fresh repository with one commit and its git directory outside the mounted
  tree; hoplon's git runs with `GIT_*` dropped, hooks, fsmonitor, signing and external diff off; file tools refuse
  `.git`; hidden files (so `.gitattributes`, `.gitmodules`) always ask; the fetch into the user's repository only
  adds to `hoplon/work-N` and refuses a moved branch. Network cannot be turned on during one.
- **Tool-set parameters.** `fullmatch`, no leading `-`, no NUL or newline, 256-character cap, one value per
  argument, no shell, fixed search path, binary identity rechecked before each run, minimal environment. The
  bundled `man`, `systemd` and `slurm` patterns admit no `/`, option or glob. sudo handling accepts only `-n`,
  `-u`, `-H` and requires an absolute program path.
- **Blessing.** One read gives both the hash and the bytes used; symlinks and non-regular files are refused in a
  blessed directory; the hash frames each file by name and length; blessing is by absolute path and hash, so a
  changed or moved item is refused. The notify hook is rechecked before every run.
- **Memories.** Blessed by hash, refused when secret-looking, unreachable by file tools, masked in the sandbox,
  names restricted to a slug, symlinked directories refused.
- **hoplon-tui roles.** No restricted role can answer a proposal, start a turn, send `/bless` or a `profile`
  message; features cannot add answer-class messages (`ipc.allow`). Commands reach the shell through
  `load-buffer` and `paste-buffer -p`, never `send-keys` with text, and control characters are refused, so a
  bracketed-paste breakout does not work. Model and server text placed in tmux status lines, titles and menus is
  reduced to a safe character set or has `#` doubled.
- **Key proxy and remote mode.** Constant-time token check, exact two-request allowlist, headers rebuilt, no
  smuggling path, token and key never in argv; ssh arguments are a list and the destination cannot start with
  `-`; the bundle hash is checked on every hello.
- **Shipped skills and profiles.** No hidden or control characters (scanned), no embedded credentials, no
  instruction to bypass approvals; the two profiles weaken no default.
- **Redaction speed.** The masking patterns stayed under 0.1 s on adversarial input (subagent, by running).
