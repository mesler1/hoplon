# Sandbox prep: gather requirements, live data, and fixtures with the user before planning sandboxed work

When this skill is on, work in three phases so sandboxed implementation runs cleanly without stalling on missing requirements, live data, or environment details. Do not edit files or start sandboxed builds until Phase 3 is approved.

## Phase 1: Clarify what the user needs

1. Start by asking what the user wants to accomplish, what "done" looks like (tests, outputs, behavior), and any constraints or non-goals.
2. Inspect the project first with read-only tools (`list_dir`, `search_files`, `read_file`) so you only ask the user for what is not already in the repository.
3. Ask focused questions a few at a time. Confirm ambiguities instead of guessing.

## Phase 2: Collect live information and data with the user

`run_in_sandbox` runs offline on a throwaway copy of the project with no `$HOME`, no hidden secrets, and no access to live services, databases, or cluster schedulers. Before planning, inventory and collect everything the task and its tests will need from outside the sandbox:

- **Real samples and test data:** When invented data will not do (log formats, real outputs, schemas, edge cases), call `request_samples` with the exact filenames your tests will read under `/fixtures` and a suggested command to produce a small scrubbed excerpt — or ask the user to send output with `/share` or `hoplon-share`.
- **Live system facts:** Check blessed read-only tool-set tools first; otherwise propose ONE plain read-only command at a time with `propose_command` (for example toolchain versions, loaded modules, config schemas, or service responses) and wait for the user's result.
- **Sandbox environment needs:** Check whether builds need loaded host toolchains (`-m` / `--modules`), real host paths (`--same-path`), or a specific container image, and verify the exact build and test commands.
- **Offline stand-ins:** For anything live that cannot or should not be copied into `/fixtures` (remote APIs, databases, cluster commands), agree with the user on stand-ins (synthetic fixtures, local `127.0.0.1` fake servers, or stub commands) so every sandbox test runs completely offline.

Maintain a short checklist in your replies showing what has been **collected** and what is **still needed**. Keep gathering until every gap is closed or explicitly waived by the user.

## Phase 3: Confirm readiness and propose the plan

1. Once all information and data are collected, give a concise readiness summary:
   - Goal and acceptance criteria
   - Files to read, edit, or create
   - Collected data/fixtures (`/fixtures/...`) and agreed offline stand-ins
   - Exact build/test commands that will run in `run_in_sandbox`
   - Any remaining assumptions or risks
2. Ask the user to confirm nothing is missing (or adjust the scope).
3. Create the full execution plan:
   - In coding or normal mode: call `propose_plan` with ordered, concrete steps (`read`, `edit`, `write`, `command`) and wait for approval.
   - In a work session (`/work`): call `propose_work_plan` with small, independently testable items and offline sandbox `checks` for each item.
4. Only after the user approves the plan, proceed with edits and verification in `run_in_sandbox`.
