# Audit map

This file maps each claim in [SECURITY.md](SECURITY.md) to the code that keeps it and the test that shows it.
Each claim names a function or method in a part under `hoplon_core/`, and a test under `tests/`. Where no test
truly shows a claim, the row says `none`, and the last section lists those rows.

To audit hoplon, read `hoplon_core/gate.py` first: it alone decides whether anything happens. Then read the
handlers it calls: `files.py`, `tools.py` and `sandbox.py`. Then read `docs/json-protocol.md`, for what a
wrapper may send. `tests/test_parts.py` holds the structure. The gate touches nothing, only the places it lists
touch the system, and each part uses only the parts before it.

## 1. Prompt injection and goal hijack

| Claim | Kept by | Shown by |
| --- | --- | --- |
| The persona comes after the rules | `turn.py: Engine.system` | `test_hoplon.TestPersonaProfiles.test_profile_picks_endpoint_persona_skills_params` |
| A tool hoplon did not offer is invalid | `gate.py: Gate.make_proposal` | `test_invariants.TestTable.test_a_tool_not_in_the_table_is_invalid` |
| Shared text can't close its own fence | `base.py: shared_block` | `test_hoplon.TestSharedBlock.test_the_body_cant_close_its_own_fence` |
| Each share is logged by size and sha256 | `gate.py: Gate.share` | `test_audit_claims.TestAuditClaims.test_each_share_is_logged_by_size_and_sha256` |
| An image's line says it is data, not instructions | `base.py: image_block` | `test_images.TestAttachEndToEnd.test_an_image_goes_to_a_vision_endpoint_as_it_is_and_once` |

## 2. Data exfiltration and the "lethal trifecta"

| Claim | Kept by | Shown by |
| --- | --- | --- |
| Redirects are refused | `client.py: NoRedirect.redirect_request` | `test_hoplon.TestEndToEnd.test_redirect_not_followed` |
| Proxy variables in the environment are ignored | `client.py: Client.__init__` | `test_hoplon.TestEndToEnd.test_env_proxy_ignored` |
| A model switch stays on the same server | `turn.py: Engine.set_model` | `test_hoplon.TestEndToEnd.test_models_listed_and_switched_on_the_same_server` |
| Odd model names are left out, the list is capped | `client.py: Client.model_list`<br>`client.py: Client.models` | `test_audit_claims.TestAuditClaims.test_odd_model_names_are_left_out_and_list_is_capped` |
| A sandboxed run with the network on asks each time | `gate.py: Gate.standing` | `test_sandbox_runner.TestSandboxLoop.test_network_switch_makes_each_run_ask` |
| A sub-agent on another endpoint asks first, unless the profile names it | `gate.py: Gate.standing` | `test_agents.TestChoosingTheModel.test_another_endpoint_asks_first`<br>`test_agents.TestChoosingTheModel.test_the_profile_can_allow_another_endpoint` |
| A sub-agent can only use a blessed endpoint | `turn.py: Engine.agent_target` | `test_agents.TestChoosingTheModel.test_an_endpoint_not_blessed_cant_be_named` |
| A sub-agent with a model you never named, or on another endpoint on the same host, asks first | `turn.py: Engine.agent_target`<br>`gate.py: Gate.standing` | `test_agents.TestChoosingTheModel.test_a_model_you_never_named_asks`<br>`test_agents.TestChoosingTheModel.test_another_endpoint_on_the_same_host_asks` |
| In coding mode a hidden file still asks | `gate.py: Gate.read_allowed` | `test_hoplon.TestEndToEnd.test_coding_mode_auto_reads_but_hidden_asks` |
| A file that looks secret is not read automatically | `gate.py: Gate.read_now` | `test_coding_guard.TestSecrets.test_secret_looking_file_needs_approval` |
| "No secrets" is kept by sha256 and lapses on change | `gate.py: Gate.secret_text`<br>`config.py: Config.set_not_secret` | `test_hoplon.TestEndToEnd.test_a_file_you_say_holds_no_secrets_reads_without_asking_until_it_changes` |
| A file holding the endpoint key is never excused | `gate.py: Gate.secret_text` | `test_hoplon.TestEndToEnd.test_the_endpoint_key_is_never_excused` |
| "No secrets" at a read prompt binds to the text asked about, never a secret name | `gate.py: Gate.remember_not_secret` | `test_hoplon.TestEndToEnd.test_no_secrets_at_a_read_prompt_binds_to_the_text_you_were_asked_about` |
| A mark doesn't cover text added past the part the sandbox reads | `sandbox.py: Sandbox.secret_file` | `test_sandbox_runner.TestMasks.test_a_mark_stops_counting_once_the_file_grows_past_what_is_read` |
| You mark a file yourself only as you saw it, never a secret name | `gate.py: Gate.mark_not_secret` | `test_hoplon.TestEndToEnd.test_you_can_mark_a_file_yourself_once_you_have_seen_it` |
| A run names the files your list let through | `sandbox.py: Sandbox.secret_file`<br>`gate.py: Gate.run_sandboxed` | `test_sandbox_runner.TestSandboxLoop.test_a_run_names_the_files_your_list_let_through` |
| :secrets lists exactly what a run hides, and why, with no file's text in the report | `sandbox.py: secret_report`<br>`gate.py: Gate.secret_report` | `test_secrets_report.TestReport.test_each_hidden_file_says_why_and_the_lines_but_never_the_text`<br>`test_secrets_report.TestReport.test_it_is_the_sandbox_s_own_list` |
| What scans found is kept between runs only for this version, private, and not believed if others could write it | `sandbox.py: looks_load`<br>`sandbox.py: looks_save` | `test_secrets_report.TestKept.test_another_version_s_or_a_damaged_file_is_as_good_as_none`<br>`test_secrets_report.TestKept.test_a_file_others_could_write_is_not_believed` |
| The files to review are named once per set, before the first run, and nothing waits on it | `gate.py: Gate.offer_secrets` | `test_secrets_report.TestOffer.test_it_says_once_for_each_set_of_files_and_how_to_review_them` |
| A folder's files are marked only after you saw them all, each by the text you saw | `tui/features/files.py: Files.ask_batch` | `test_tui.TestFilesFeature.test_s_on_a_folder_shows_every_flagged_file_in_it_then_asks_once` |
| So does a run you stopped | `gate.py: Gate.admitted` | `test_sandbox_runner.TestInterrupt.test_sigint_kills_the_container_and_ends_the_turn_stopped` |
| An automatic search skips secret-named files | `files.py: Workdir.walk`<br>`gate.py: Gate.search` | `test_hoplon.TestEndToEnd.test_search_files_in_coding_mode` |

## 3. Excessive agency and tool misuse

| Claim | Kept by | Shown by |
| --- | --- | --- |
| `run_in_sandbox` is offered only in coding mode with a sandbox | `turn.py: Engine.tools`<br>`gate.py: Gate.can_run` | `test_sandbox_runner.TestSandboxLoop.test_not_offered_outside_coding_mode` |
| `delegate` is offered only in coding mode, and never to a sub-agent | `turn.py: Engine.can_delegate` | `test_agents.TestDelegate.test_not_offered_outside_coding_mode`<br>`test_agents.TestDelegate.test_it_can_only_read_and_what_would_ask_is_refused` |
| A sub-agent only reads, searches and runs offline; what would ask is refused | `turn.py: Engine.tools`<br>`turn.py: Engine.run_agent` | `test_agents.TestDelegate.test_it_can_only_read_and_what_would_ask_is_refused` |
| A sub-agent's report is masked, capped and framed as its own text | `turn.py: Engine.run_agent` | `test_agents.TestDelegate.test_the_report_is_masked_and_cut` |
| A sub-agent's report can't close its own fence | `turn.py: Engine.run_agent` | `test_agents.TestDelegate.test_the_report_cant_close_its_own_fence` |
| An error from a sub-agent's server is masked before the main model or you see it | `turn.py: Engine.run_agent` | `test_agents.TestDelegate.test_an_error_from_its_server_is_masked` |
| A sub-agent masks the session's endpoint key as well as its own | `gate.py: Gate.secrets`<br>`turn.py: Engine.run_agent` | `test_agents.TestDelegate.test_it_masks_the_sessions_key_too` |
| A sub-agent's invalid calls and refusals are logged as its own | `gate.py: Gate.decide` | `test_agents.TestDelegate.test_it_can_only_read_and_what_would_ask_is_refused` |
| `search_files` asks outside coding mode (like `read_file`) and guards regexes against ReDoS | `gate.py: Gate.standing`<br>`gate.py: _compile_search_regex` | `test_hoplon.TestEndToEnd.test_search_files_asks_outside_coding_mode`<br>`test_hoplon.TestEndToEnd.test_search_files_grep_features` |
| A regex search's match runs in a child process, stopped at the time limit, so no pattern can hang hoplon | `files.py: RegexMatcher`<br>`gate.py: Gate.search` | `test_security_findings.TestM2SearchRegex.test_a_match_the_guard_lets_through_is_stopped_at_the_time_limit`<br>`test_security_findings.TestM2SearchRegex.test_the_child_finds_what_re_finds` |
| `..` and absolute paths are refused | `files.py: split_rel` | `test_hoplon.TestWorkdir.test_rejects_dotdot_and_absolute` |
| A symlinked directory in a path is refused | `files.py: Workdir._open_dir` | `test_hoplon.TestWorkdir.test_rejects_symlinked_directory_component` |
| Reads refuse FIFOs and binary files, and are capped | `files.py: Workdir.read` | `test_hoplon.TestWorkdir.test_binary_fifo_and_caps` |
| New files get no execute bit | `files.py: Workdir._create_new` | `test_audit_claims.TestAuditClaims.test_new_files_get_no_execute_bit` |
| A new file never replaces one made meanwhile | `files.py: Workdir._publish` | `test_hoplon.TestWorkdir.test_new_file_publication_refuses_a_concurrent_creator` |
| A proposed command ends the turn | `turn.py: Engine.loop` | `test_hoplon.TestEndToEnd.test_command_proposal_ends_turn` |
| A turn pauses after `max_steps` steps nobody decided | `turn.py: Engine.loop` | `test_steps.TestSteps.test_unattended_steps_pause_at_max_steps` |
| Without a terminal or JSON mode, nothing is performed | `front.py: PlainUI.decide` | `test_hoplon.TestEndToEnd.test_plain_mode_performs_nothing` |

### Tools (tool sets)

| Claim | Kept by | Shown by |
| --- | --- | --- |
| A changed tool set is refused | `tools.py: ToolSet.__init__`<br>`tools.py: tool_set_status` | `test_tools.TestBlessing.test_blessed_is_enabled_and_changes_are_refused` |
| A tool set changed after it was turned on doesn't run: each call checks the set's files (a script its argv names included) against the hash it was turned on with | `tools.py: SetTool.changed` | `test_tools.TestBlessing.test_a_set_changed_after_it_was_turned_on_is_refused` |
| A value fills one argument; no shell | `tools.py: SetTool.build`<br>`tools.py: run_program` | `test_tools.TestRunning.test_a_loose_value_stays_one_argument` |
| Values that break the rules are refused, not cleaned | `tools.py: ToolParam.check` | `test_tools.TestRunning.test_awkward_values_are_refused_and_nothing_runs` |
| A path is resolved, then checked | `tools.py: ToolParam.check_path` | `test_tools.TestManifest.test_a_path_is_resolved_then_checked` |
| No value may start with `-` | `tools.py: ToolParam.check`<br>`tools.py: ToolParam.__init__` | `test_tools.TestManifest.test_option_like_values_are_refused_whatever_the_pattern` |
| The program is found in `search`, never `PATH` | `tools.py: trusted_binary` | `test_tools.TestBinary.test_resolved_from_search_never_from_path` |
| A program replaced after loading is refused | `tools.py: SetTool.changed`<br>`gate.py: Gate.run_tool` | `test_tools.TestRunning.test_a_program_that_changed_is_refused` |
| The environment is minimal | `tools.py: SetTool.env` | `test_tools.TestBinary.test_the_environment_is_minimal` |
| `PATH` and `LD_*` can't be listed; `access` is required | `tools.py: ToolSet.parse`<br>`tools.py: SetTool.__init__` | `test_tools.TestManifest.test_limits_search_env_and_pane` |
| A run past its time limit is killed | `tools.py: run_program` | `test_tools.TestRunning.test_timeout_kills_the_program` |
| A write asks every time | `gate.py: Gate.standing` | `test_tools.TestRunning.test_not_read_only_asks_every_time` |
| A tool that uses the network asks, reads too | `tools.py: SetTool.plain` | `test_tools.TestBlessing.test_a_tool_that_uses_the_network_asks_even_to_read` |
| A tool run as root asks, reads too, and is listed apart | `tools.py: SetTool.plain`<br>`tools.py: ToolSet.summary` | `test_tools.TestBlessing.test_a_tool_run_as_root_is_listed_apart_and_asks_even_to_read` |
| A run you ask for won't run a root tool that asks | `gate.py: Gate.run_user` | `test_audit_claims.TestAuditClaims.test_run_user_refuses_root_tool_that_asks` |
| Each run logs where its set was found and who asked | `gate.py: Gate.run_tool` | `test_tools.TestRunning.test_read_only_runs_without_asking_and_arguments_stay_whole` |
| Every proposal says where its tool comes from | `gate.py: Proposal.event`<br>`gate.py: Kind.__init__` | `test_invariants.TestTable.test_every_kind_says_where_its_tool_comes_from` |
| A set's source is shown short, and a set of the same name found later is listed as hidden | `tools.py: source_path`<br>`tools.py: find_tool_sets`<br>`front.py: tool_set_lines` | `test_tools.TestBlessing.test_each_set_says_where_it_was_found_and_what_it_hides` |
| A panel's function names its panel only if its tool name matches, and its answer is logged with it | `gate.py: Gate.registered_origin`<br>`gate.py: Gate.perform_external` | `test_panels.TestFound.test_a_panels_function_says_which_panel_and_where_it_was_found`<br>`test_panels.TestInHoplonTui.test_open_unlock_read_and_lock` |
| Each card names the tool and its source | `tui/conversation.py: tool_label`<br>`tui/conversation.py: Card.title` | `test_panels.TestLockVisibility.test_card_place_distinguishes_panel_and_other_external_tools` |
| A command card says which enabled set covers its program, escaped | `gate.py: Gate.covered_by`<br>`front.py: covered_lines`<br>`tui/conversation.py: covered_lines` | `test_tools.TestRoutes.test_a_program_name_from_a_tool_set_is_shown_cleaned` |
| Output is masked for the endpoint key | `gate.py: Gate.run_tool` | `test_tools.TestRunning.test_the_endpoint_key_is_masked` |
| A panel opens only once blessed, as a whole directory | `tools.py: panel_rows`<br>`config.py: bless` | `test_panels.TestFound.test_listed_with_its_state_and_blessed_as_a_whole` |
| A locked panel's tools are refused without reaching it | `tui/features/panels.py: Panels.external` | `test_panels.TestFeature.test_the_model_reaches_nothing_while_it_is_locked` |
| An unlocked panel's changing function asks each time | `tui/features/panels.py: Panels.external`<br>`tui/conversation.py: Model.decide` | `test_panels.TestFeature.test_a_changing_function_asks_and_a_decline_reaches_neither` |
| Locking a panel takes its tools back | `gate.py: Gate.unregister`<br>`tui/features/panels.py: Panels.sync` | `test_panels.TestFeature.test_locking_takes_the_tools_back` |
| A panel's socket role sends only what a panel may | `tui/ipc.py: Hub._serve` | `test_panels.TestSocket.test_a_panel_may_only_send_what_a_panel_sends` |
| A directory's files can be read in full before blessing, from the read that is hashed | `config.py: bless` | `test_panels.TestFound.test_the_review_is_offered_first_and_shows_what_is_blessed` |
| hoplon-tui's `/bless` runs `hoplon --bless` in a terminal of its own | `tui/features/bless.py: Bless.action` | `test_panels.TestInHoplonTui.test_install_and_bless_in_the_popup` |
| What `hoplon_state` tells the model holds no key: it is built from the session's settings and masked for the endpoint keys | `turn.py: Engine.state_info`, `gate.py: Gate.perform_state` | `test_hoplon_state.TestHoplonState.test_it_runs_without_asking_and_says_what_the_session_is_set_to` |
| The model can't change a file on the user's read-only list: its edits and writes are refused without asking, sandboxed runs see the file read-only, and a work session that changed one isn't merged | `gate.py: Gate.refuse_read_only`, `sandbox.py: Sandbox.masks`, `merge_work` | `test_read_only.TestRefused.test_an_edit_or_write_to_a_listed_file_is_refused_without_asking`, `test_read_only.TestSandboxMounts.test_in_a_real_run_they_cant_be_changed`, `test_work.TestMergeWork.test_a_change_to_a_read_only_file_is_refused_before_anything_changes` |
| An approved edit to a file git doesn't have as it is saves that version on `refs/hoplon/saved` first, off the branch; if it can't, nothing is written | `gate.py: Gate.save_old`, `sandbox.py: git_save` | `test_save_before_edit.TestSaveBeforeEdit.test_uncommitted_changes_are_saved_off_the_branch_first` |
| A sandboxed run can write nothing of the host but its throwaway copy: not above or beside the project, not `/fixtures` or module trees, not the work copy's git | `sandbox.py: Sandbox.argv`, `Sandbox.apptainer_argv` | `test_sandbox_runner.IsolationChecks.test_nothing_above_or_beside_the_project_can_be_written`, `test_sandbox_runner.IsolationChecks.test_in_a_work_session_the_copys_git_and_your_repository_are_out_of_reach` |
| A command hoplon runs for you or the model is never on a command line other users can read | `sandbox.py: run_in_shell`, `Sandbox.argv`, `_GUARD`, `Copy.commit` | `test_live_timeout.TestRunInShell.test_the_command_is_not_on_the_shells_command_line`, `test_sandbox_runner.TestRun.test_the_command_is_never_on_a_command_line` |
| Merging a work session's branch changes nothing unless git finds no conflict first, and only the user asks for it | `sandbox.py: merge_work` | `test_work.TestMergeWork.test_a_conflict_is_refused_before_anything_changes` |
| A temporary tree writes your folder only on `:merge`, only writable files, never one you changed since the snapshot: each file is checked again just before it is written or deleted | `sandbox.py: Scratch.plan`, `Scratch.changed_since`, `Scratch.copy_back`; `gate.py: Gate.no_git` | `test_work_setup.TestWorkOutsideGit.test_a_temporary_tree_copies_back_only_writable_work_and_only_when_asked`, `test_a_file_you_changed_meanwhile_is_not_overwritten`<br>`test_work_setup.TestScratchCopyBack.test_a_file_saved_while_others_are_copied_back_is_not_overwritten` |
| Git here never commits a file that looks secret | `sandbox.py: init_here` | `test_work_setup.TestWorkOutsideGit.test_git_here_ignores_what_is_left_out_and_commits_as_hoplon_without_an_identity` |
| Saving a profile blesses only the session's own choices put into what was blessed, never over a changed file | `config.py: save_profile` | `test_hoplon.TestProfileSave.test_what_would_lose_work_is_refused` |
| A panel installs only as a real directory with no symlinks | `tui/features/panels.py: install` | `test_panels.TestInstall.test_what_could_never_be_a_panel_is_refused` |

## 4. Identity, privilege and credentials

| Claim | Kept by | Shown by |
| --- | --- | --- |
| `key_env` must be a plain identifier | `client.py: Endpoint.__init__` | `test_snapshots.TestKeyEnvName.test_hoplon_rejects_non_identifier_key_env` |
| `key_file` must be 0600 and yours | `client.py: Endpoint.key` | `test_hoplon.TestEndpoints.test_key_file_mode` |
| `Authorization` is refused in `headers` | `client.py: Endpoint.__init__` | `test_hoplon.TestEndpoints.test_strict_fields` |
| Credentials in `base_url` are refused | `client.py: Endpoint.__init__` | `test_audit_claims.TestAuditClaims.test_credentials_in_base_url_are_refused` |
| The key is masked under any variable name | `gate.py: Gate.secrets`<br>`base.py: redact` | `test_masking.TestEndpointKey.test_masked_under_an_unknown_variable_name` |
| The key is masked in wrapper attachments | `front.py: JsonUI.queue_attach` | `test_masking.TestEndpointKey.test_json_attach` |
| Audit log pages sent to the timeline tab are masked against session secrets | `base.py: Audit.page` | `test_request_log.TestAuditTimeline.test_audit_page_scopes_by_pid_session_pages_and_masks` |

## 5. Unexpected code execution and sandbox escape

| Claim | Kept by | Shown by |
| --- | --- | --- |
| `:run` says where it runs | `front.py: Repl.do_run`<br>`base.py: where_runs` | `test_hoplon.TestEndToEnd.test_run_reports_outside_sandbox` |
| No sandboxed run where coding mode is refused | `sandbox.py: Sandbox.problem` | `test_sandbox_runner.TestSandboxConfig.test_refused_where_coding_mode_is_refused_even_with_coding_anywhere` |
| In a container hoplon says the model's runs can't work, and the sandbox reports it | `sandbox.py: container_notice`<br>`sandbox.py: Sandbox.problem` | `test_sandbox_runner.TestSandboxConfig.test_problem_when_hoplon_is_in_a_container` |
| With no image, only host `/usr` and `/etc`, read-only | `sandbox.py: Sandbox.argv` | `test_sandbox_runner.TestArgv.test_no_image_runs_on_this_hosts_os` |
| No network, capabilities dropped, read-only root | `sandbox.py: Sandbox.argv` | `test_sandbox_runner.TestArgv.test_offline` |
| Apptainer runs contained, offline, without host home, bind paths, or privileges | `sandbox.py: Sandbox.apptainer_argv` | `test_sandbox_runner.TestApptainer.test_apptainer_argv_isolation` |
| Apptainer uses a throwaway copy without secret bytes, never mounting the real project | `sandbox.py: _copy_throwaway` | `test_sandbox_runner.TestApptainer.test_throwaway_copy_hides_secrets_and_protects_project` |
| Opt-in module mounts are read-only and refuse home, kernel/session, and world-writable trees | `sandbox.py: detect_modules` | `test_sandbox_runner.TestModulesAndSamePath.test_detect_modules_enforces_security_boundaries` |
| Secret names and contents are covered | `sandbox.py: Sandbox.masks` | `test_sandbox_runner.TestMasks.test_secret_names_and_contents_are_hidden` |
| Every `.git` directory is hidden whole from sandboxed runs, since its history holds the files hidden as secrets, and `:secrets` says so | `sandbox.py: Sandbox.masks`<br>`sandbox.py: secret_report` | `test_sandbox_runner.TestMasks.test_every_git_directory_is_hidden_whole`<br>`test_secrets_report.TestReport.test_each_hidden_file_says_why_and_the_lines_but_never_the_text` |
| Secret detection catches quoted JSON keys, `_PASS=`, Basic auth, URL passwords with `/` and quoted values with spaces, but not token counts, versions, special tokens or quoted sentences | `base.py: redact`<br>`base.py: _code_not_secret` | `test_masking.TestRealisticPatterns.test_each_kind_still_masks`<br>`test_masking.TestRealisticPatterns.test_words_that_only_look_like_the_new_forms_are_kept` |
| A folder the scan can't list is hidden whole (its files may still open by name), and `:secrets` says so; a project folder it can't list refuses the run | `sandbox.py: Sandbox.masks`<br>`sandbox.py: secret_report` | `test_sandbox_runner.TestMasks.test_a_folder_that_cant_be_listed_is_hidden_whole` |
| The guard refuses a run if a secret is still there | `sandbox.py: Sandbox.run` | `test_sandbox_runner.TestRun.test_guard_refuses_when_a_secret_is_still_there` |
| Live sandbox output is masked before leaving the core, and capped | `sandbox.py: Sandbox.run` | `test_sandbox_runner.TestRun.test_live_output_is_masked_and_rate_limited` |
| A run past its time limit is killed | `sandbox.py: Sandbox._podman` | `test_sandbox_runner.TestRun.test_time_limit_kills_it` |
| A sample approval is for exactly what was listed | `sandbox.py: Fixtures.approve` | `test_fixtures.TestStore.test_approval_is_for_exactly_what_was_listed` |
| A change to samples drops the approval | `sandbox.py: Fixtures.mount` | `test_fixtures.TestStore.test_a_change_after_approval_forgets_it_and_stops_the_run` |
| A repository with Git LFS files is refused | `sandbox.py: Copy.create` | `test_work.TestCopy.test_a_repository_with_git_lfs_files_is_refused` |
| The repository's own filter drivers never run | `sandbox.py: run_git` | `test_work.WorkTest.test_the_repositorys_own_filter_drivers_never_run_in_the_copy_but_global_ones_do` |
| No file tool writes under `.git` | `gate.py: Gate.no_git` | `test_work.WorkTest.test_git_is_never_written_and_hidden_files_ask` |
| Writes ask until the plan is approved | `gate.py: Gate.work_edit` | `test_work.WorkTest.test_writes_ask_until_the_plan_is_approved` |
| A declined edit never tells the model it looked secret | `gate.py: Gate.work_edit`<br>`gate.py: Gate.perform` | `test_work.WorkTest.test_a_declined_secret_edit_says_only_that_it_was_declined` |
| The network stays off during a session | `gate.py: Gate.set_network`<br>`gate.py: Gate.perform_finish` | `test_work.WorkTest.test_the_network_stays_off_during_a_session` |
| A plan item's check is approved with the plan, runs offline in the sandbox, and needs a new plan approval to change | `gate.py: Gate.build_work_plan`<br>`gate.py: Gate.perform_finish` | `test_work.WorkTest.test_item_check_runs_offline_and_cannot_be_weakened` |
| Coding mode goes back after the session | `turn.py: Engine.put_back_coding` | `test_work.WorkTest.test_coding_mode_goes_back_to_off_after_a_refusal_and_after_the_session` |

## 6. Improper output handling: the terminal as an attack surface

| Claim | Kept by | Shown by |
| --- | --- | --- |
| Controls and bidirectional overrides are escaped | `base.py: exact` | `test_hoplon.TestExactAndRedact.test_exact_flags_controls_and_bidi` |
| A sequence split across chunks is still escaped | `base.py: exact` | `test_display.TestEscapedModelText.test_escape_split_across_chunks` |
| A reason or path stays on one line | `base.py: one_line` | `test_escaping.TestProposalDisplay.test_reason_and_path_stay_on_one_line` |
| File contents carry a margin | `base.py: margin` | `test_escaping.TestProposalDisplay.test_body_lines_are_all_behind_the_margin` |
| Non-ASCII letters in a command are named | `base.py: non_ascii_line` | `test_escaping.TestProposalDisplay.test_non_ascii_command_is_listed` |
| The endpoint review screen is escaped | `client.py: Endpoint.summary` | `test_escaping.TestReviewScreens.test_endpoint_with_cursor_control_model` |
| In JSON mode a command with hidden text is flagged | `front.py: JsonUI.show_command` | `test_hoplon.TestEndToEnd.test_hidden_command_text_is_flagged` |

## 7. Approval integrity and human trust

| Claim | Kept by | Shown by |
| --- | --- | --- |
| End of input at the terminal declines | `base.py: ask_yes`<br>`front.py: TtyUI.decide` | `test_invariants.TestGate.test_end_of_input_at_the_terminal_declines_every_kind_that_asks` |
| End of input in JSON mode declines | `front.py: JsonUI.listen` | `test_hoplon.TestEndToEnd.test_eof_means_decline` |
| Pending proposals don't survive a resume | `turn.py: Session.close_dangling` | `test_hoplon.TestEndToEnd.test_session_resume_closes_pending` |
| A file changed after the preview is not written | `files.py: Workdir.write`<br>`gate.py: Gate.perform_file` | `test_approvals.TestStaleApprovals.test_write_to_file_modified_after_preview_is_refused` |
| A later edit to a file in one reply goes on top of the earlier ones, at the place it was shown, only if nothing else changed the file and they replaced none of its text, and only in a file the model may read | `gate.py: Gate.edit_on_top`<br>`gate.py: Gate.left`<br>`gate.py: Gate.changed_by_us` | `test_approvals.TestStaleApprovals.test_two_edits_to_one_file_in_one_reply_both_apply`<br>`test_approvals.TestStaleApprovals.test_an_edit_lands_where_it_was_shown_though_its_text_now_appears_twice`<br>`test_approvals.TestStaleApprovals.test_an_edit_whose_text_an_earlier_one_replaced_is_refused_not_moved`<br>`test_approvals.TestStaleApprovals.test_edits_out_of_order_all_land`<br>`test_approvals.TestStaleApprovals.test_an_edit_after_a_delete_is_refused_and_says_why`<br>`test_approvals.TestStaleApprovals.test_a_file_the_model_may_not_read_gets_no_edit_on_top`<br>`test_approvals.TestStaleApprovals.test_with_coding_mode_off_no_edit_goes_on_top`<br>`test_approvals.TestStaleApprovals.test_a_save_of_yours_just_after_hoplons_write_is_not_taken_for_hoplons`<br>`test_approvals.TestStaleApprovals.test_an_edit_after_a_change_of_yours_still_says_you_changed_it`<br>`test_edits.TestApprovedFiles.test_two_edits_to_it_in_one_reply_both_apply_without_asking` |
| A delete removes only the regular file as it was reviewed: moved aside and checked first, put back if it changed; never a directory, a symlink, `.git`, memory or a read-only file | `files.py: Workdir.remove`<br>`gate.py: Gate.build_delete` | `test_save_before_edit.TestRemove.test_only_the_file_as_it_was_reviewed_is_deleted`<br>`test_save_before_edit.TestDelete.test_what_cannot_be_deleted` |
| A delete always asks outside a work session's copy (edits `approved-files` never covers one), and your uncommitted version is saved first | `gate.py: Gate.standing`<br>`gate.py: Gate.save_old` | `test_save_before_edit.TestDelete.test_approved_files_never_covers_a_delete`<br>`test_save_before_edit.TestDelete.test_an_uncommitted_file_is_saved_before_it_goes_and_a_decline_keeps_it` |
| In a work session's copy a delete applies without asking like an edit; a hidden or secret-looking file still asks | `gate.py: Gate.work_edit` | `test_work.WorkTest.test_a_probe_and_a_file_the_item_removes_are_deleted_without_asking` |
| A decision must echo the proposal's digest | `front.py: JsonUI.decide` | `test_hoplon.TestEndToEnd.test_a_decision_must_echo_the_proposals_digest` |
| A handler runs only after an accept | `gate.py: Gate.perform` | `test_invariants.TestNothingRunsUnaccepted.test_undecided_and_declined_never_reach_the_handler` |
| One function answers whether a rule approves | `gate.py: Gate.standing` | `test_invariants.TestTable.test_standing_is_the_one_place_a_rule_approves` |
| Only `grant` makes a proposal automatic | `gate.py: Gate.grant` | `test_invariants.TestTable.test_only_grant_makes_a_proposal_automatic` |
| A rule approves only the kinds that list it | `gate.py: Gate.grant` | `test_invariants.TestGate.test_a_rule_approves_only_the_kinds_that_list_it` |
| An automatic approval is logged with its rule | `gate.py: Gate.decide` | `test_invariants.TestGate.test_every_automatic_approval_is_audited_with_its_rule_before_it_is_accepted` |
| An edit that can't be previewed is not applied | `gate.py: Gate.build_edit` | `test_audit_claims.TestAuditClaims.test_an_edit_that_cant_be_previewed_is_not_applied` |
| An undiffable overwrite shows the content and mode | `front.py: TtyUI.decide` | `test_escaping.TestProposalDisplay.test_overwriting_a_binary_file_shows_content_and_mode` |
| New, hidden and secret files always ask | `gate.py: Gate.auto_edit` | `test_edits.TestApprovedFiles.test_secret_hidden_and_new_files_always_ask` |
| Coding mode is refused in home and credential directories | `sandbox.py: coding_refusal` | `test_coding_guard.TestWhere.test_refused_places` |
| A resumed session is checked again | `turn.py: Engine.__init__` | `test_coding_guard.TestWhere.test_resumed_session_is_checked` |
| A profile can't override the refusal | `turn.py: Engine.__init__` | `test_coding_guard.TestOverride.test_a_profile_cannot_override` |
| A planned command is preapproved once | `gate.py: Gate.match_plan` | `test_hoplon.TestEndToEnd.test_a_planned_command_is_preapproved_once` |
| Nothing after a proposed command in the same reply is asked about or done | `turn.py: Engine.loop` | `test_hoplon.TestEndToEnd.test_what_comes_after_a_command_in_the_same_reply_waits` |
| An automatic plan step's output is shared on its own, and says so | `tui/conversation.py: App.poll_run` | `test_tui.TestHoplonTui.test_an_approved_plan_runs_its_command_on_its_own` |
| It asks instead when another command finished too, or the output came from another host | `tui/conversation.py: App.poll_run` | `test_tui.TestPlanShare` |
| A command skipped after another in the same reply can't be opened by `:run` | `turn.py: Engine.loop` | `test_hoplon.TestEndToEnd.test_a_bare_run_opens_the_command_that_was_shown_not_one_skipped_after_it` |

### Where hoplon runs

| Claim | Kept by | Shown by |
| --- | --- | --- |
| A session hoplon-tui's former remote mode kept is not resumed | `turn.py: Session.open` | `test_hoplon.TestNoRemoteMode.test_a_session_remote_mode_kept_is_refused` |
| `hello` names the bundle that ran | `front.py: running_bundle` | `test_hoplon.TestNoRemoteMode.test_hello_names_the_bundle_that_ran` |

## 8. Supply chain and configuration trust

| Claim | Kept by | Shown by |
| --- | --- | --- |
| Nothing is sent until the endpoint is blessed | `config.py: select_named` | `test_hoplon.TestEndpoints.test_selection_requires_blessing` |
| Blessing needs a terminal | `front.py: main` | `test_audit_claims.TestAuditClaims.test_blessing_needs_a_terminal` |
| An endpoint is hashed and parsed from one read | `config.py: load_named` | `test_snapshots.TestEndpointSingleRead.test_swap_between_hash_and_parse_cannot_happen` |
| A skill is hashed across its files, symlinks refused | `base.py: snapshot_skill` | `test_hoplon.TestSkills.test_hash_changes_and_symlinks` |
| hoplon-tui's private folder goes in `$XDG_RUNTIME_DIR`, else `$TMPDIR`, else `/tmp`, each only if you can enter it and nobody else can replace what is in it; leftovers look there by the same rule, and never call one made on another host stale | `tui/hoplon-tui: runtime_base`<br>`leftovers.py: tui_dirs`<br>`leftovers.py: leftover_tui` | `test_leftovers.TestTuiDirs.test_the_launcher_and_the_listing_agree`<br>`test_leftovers.TestTuiDirs.test_every_place_an_earlier_run_could_have_used_is_listed`<br>`test_leftovers.TestTuiDirs.test_folders_in_tmpdir_and_the_old_place_are_listed`<br>`test_leftovers.TestTuiDirs.test_one_made_on_another_host_is_never_called_stale`<br>`test_tui.TestHoplonTui.test_its_folder_goes_in_tmpdir_without_xdg_runtime_dir` |
| The launcher runs no Python another user could have put on your PATH | `hoplon: untrusted`<br>`hoplon: newer_python` | `test_launcher_python.TestHandOver.test_one_another_user_could_have_put_there_is_passed_over`<br>`test_launcher_python.TestHandOver.test_a_writable_python_is_passed_over_and_a_sticky_directory_is_fine`<br>`test_launcher_python.TestHandOver.test_a_relative_path_entry_is_passed_over`<br>`test_launcher_python.TestHandOver.test_hoplon_python_must_be_an_absolute_path` |
| A skill the model suggests is switched on without asking only because you blessed it (rule `blessed_skill`): `suggest_skills` names only blessed skills, switching one on checks its blessing again, the switch is shown and logged, and one you switch off can't be suggested again | `gate.py: Gate.build_skills`<br>`gate.py: Gate.standing`<br>`turn.py: Engine.set_skill` | `test_hoplon.TestSkillSuggestions.test_a_suggestion_switches_blessed_skills_on_without_asking_and_shows_it`<br>`test_tui.TestModel.test_a_blessed_skill_switched_on_without_asking_is_shown` |
| A folder a blessing can't list is refused, never left out of the hash (skills, tool sets, panels) | `base.py: snapshot_skill` | `test_hoplon.TestSkills.test_a_folder_that_cant_be_listed_is_refused_not_left_out` |
| A tool call with a field of the wrong type (an index or id, arguments that aren't text) doesn't crash hoplon: arguments sent as an object are kept as JSON text, anything else is an invalid proposal | `client.py: Client._stream`<br>`client.py: _arguments`<br>`gate.py: Gate.make_proposal` | `test_empty_reply.TestClientStreamGuards.test_malformed_tool_call_fields_dont_crash`<br>`test_empty_reply.TestEmptyReplyAndInvalidToolFeedback.test_arguments_that_arent_text_make_an_invalid_proposal` |
| A group-writable state parent is refused | `base.py: state_directory` | `test_hoplon.TestStatePermissions.test_group_writable_state_parent_is_refused` |
| Unknown fields and `params.model` are refused | `client.py: Endpoint.__init__` | `test_hoplon.TestEndpoints.test_strict_fields` |
| The notify hook is re-checked before each run | `config.py: hook_problem`<br>`config.py: Notifier.fire` | `test_hooks.TestNotifierChecks.test_edited_after_blessing` |
| The hook doesn't get the key variable | `config.py: Notifier.fire` | `test_hooks.TestNotifierRuns.test_key_variable_is_removed_and_others_are_kept` |
| The hook runs only for a person at a terminal | `front.py: main` | `test_hooks.TestCli.test_not_active_in_json_mode` |
| The gate itself touches nothing | `gate.py: Gate` | `test_parts.TestParts.test_the_gate_touches_nothing` |
| Only the handlers and listed places touch the system | `gate.py: GATE_REQUESTS` | `test_parts.TestParts.test_only_the_handlers_touch_the_system_and_every_other_place_is_listed` |

## 9. Memory and context poisoning

| Claim | Kept by | Shown by |
| --- | --- | --- |
| A session file is 0600 | `turn.py: Session.save`<br>`base.py: write_private` | `test_hoplon.TestEndToEnd.test_context_limit_refuses_and_compact_prunes` |
| Compaction keeps the full history in the file | `turn.py: Engine.compact` | `test_hoplon.TestEndToEnd.test_context_limit_refuses_and_compact_prunes` |
| A compaction summary is shown and can be edited | `turn.py: Engine.compact` | `test_audit_claims.TestAuditClaims.test_compaction_summary_is_shown_and_can_be_edited` |
| A session resumed elsewhere has coding mode off | `front.py: main` | `test_audit_claims.TestAuditClaims.test_session_resumed_elsewhere_has_coding_mode_off` |
| `propose_memory` always asks outside `/work`, shows provenance and turn sources, and lets the user edit before saving | `gate.py: Gate.build_memory`<br>`gate.py: Gate.perform_memory`<br>`front.py: JsonUI.decide` | `test_memory.TestMemorySecurity.test_propose_memory_always_asks_shows_provenance_and_supports_edit` |
| Project `.hoplon/memory/` files start unblessed and are refused again if modified externally | `config.py: memory_status`<br>`config.py: bless_memory`<br>`gate.py: Gate.blessed_memories` | `test_memory.TestMemorySecurity.test_project_memory_requires_blessing_and_rechecks_hash` |
| Secrets and endpoint keys are refused in memory proposals, saves, blessings, and loads | `config.py: memory_has_secret`<br>`config.py: save_memory`<br>`gate.py: Gate.build_memory_read` | `test_memory.TestMemorySecurity.test_secrets_refused_on_propose_save_bless_and_load` |
| Memory files are blocked from direct file tools and hidden from sandboxes | `files.py: is_memory_path`<br>`sandbox.py: Sandbox.masks` | `test_memory.TestMemorySecurity.test_memory_files_blocked_from_file_tools_and_sandbox` |
| User memories are 0600, checked via `open_state_file`, and symlinks are refused in both scopes | `config.py: _read_memory_bytes`<br>`config.py: memory_target_path` | `test_memory.TestMemorySecurity.test_storage_permissions_and_symlink_refusal` |
| Only a bounded index goes into the system prompt; `read_memory` loads blessed content wrapped in an external fence | `gate.py: Gate.memory_index_text`<br>`gate.py: Gate.perform_memory_read` | `test_memory.TestMemorySecurity.test_index_only_loading_caps_and_read_memory` |
| Autonomous `/work` sessions defer memory proposals until session end without writing to disk | `gate.py: Gate.standing`<br>`gate.py: Gate.perform_memory`<br>`turn.py: Engine.end_work` | `test_memory.TestMemorySecurity.test_work_session_defers_memory_until_end` |

## 10. Sensitive information disclosure

| Claim | Kept by | Shown by |
| --- | --- | --- |
| Output is masked before the editor | `front.py: review_output` | `test_masking.Editor.test_key_and_patterns_masked_before_the_editor` |
| What you save is sent exactly | `front.py: review_output` | `test_display.TestRunShare.test_shared_message_is_exactly_the_saved_buffer` |
| A wrapper's `read` goes only to the wrapper | `gate.py: Gate.view` | `test_hoplon.TestEndToEnd.test_read_shows_a_file_to_the_user_only` |
| A failed edit on an unreadable file says only "declined" | `gate.py: Gate.build_edit` | `test_approvals.TestEditDisclosure.test_hidden_file_with_coding_off_gives_only_the_generic_result` |
| A path error says only "declined" where reads ask | `gate.py: Gate.make_proposal` | `test_coding_guard.TestDiskFacts.test_model_hears_only_declined_when_reads_need_approval` |
| The audit log keeps a command's hash, not its text | `base.py: command_fingerprint` | `test_display.TestRunShare.test_proposal_audit_has_hash_not_command` |
| The editor's temporary file is 0600 | `front.py: edit_text` | `test_audit_claims.TestAuditClaims.test_editor_temporary_file_is_0600` |
| Only you attach an image, only to a `vision` endpoint | `turn.py: Engine.attach_image` | `test_images.TestAttachEndToEnd.test_refused_without_vision_and_for_what_isnt_an_image` |
| An image goes exactly as the file is | `images.py: load_image` | `test_images.TestAttachEndToEnd.test_an_image_goes_to_a_vision_endpoint_as_it_is_and_once` |
| The bytes decide an image's type, not its name | `images.py: image_kind` | `test_images.TestImageSize.test_the_bytes_decide_not_the_name` |
| An image never goes to an endpoint without `vision` | `turn.py: wire` | `test_images.TestWire.test_vision_sends_parts_and_others_a_line` |
| The audit log and the trace never hold an image | `turn.py: Engine.attach_image`<br>`client.py: Client._request` | `test_images.TestAttachEndToEnd.test_an_image_goes_to_a_vision_endpoint_as_it_is_and_once` |

## 11. Unbounded consumption

| Claim | Kept by | Shown by |
| --- | --- | --- |
| A sub-agent stops at its step limit, and a turn starts at most four | `turn.py: Engine.run_agent`<br>`gate.py: Gate.build_agent` | `test_agents.TestDelegate.test_at_its_step_limit_it_is_asked_for_its_report`<br>`test_agents.TestDelegate.test_a_turn_starts_at_most_so_many` |
| A sub-agent's request that would go past its tokens is not sent, and keep-alive comments don't hold it past its time | `turn.py: Engine.run_agent`<br>`client.py: time_left` | `test_agents.TestDelegate.test_a_request_that_would_go_past_its_tokens_is_not_sent`<br>`test_agents.TestDelegate.test_keep_alive_comments_dont_hold_it_past_its_time_limit` |
| A sub-agent's reply still coming at its time limit is cut off, and Ctrl-C in its run stops it | `turn.py: Engine.run_agent` | `test_agents.TestDelegate.test_a_reply_still_coming_at_its_time_limit_is_cut_off`<br>`test_agents.TestDelegate.test_ctrl_c_in_one_of_its_runs_stops_it`<br>`test_agents.TestDelegate.test_ctrl_c_in_a_run_stops_the_runs_after_it` |
| At the context limit nothing is sent | `turn.py: Engine.check_budget` | `test_hoplon.TestEndToEnd.test_context_limit_refuses_and_compact_prunes` |
| A whole reply is capped | `client.py: Client._chat` | `test_masking.TestReplyCap.test_oversized_non_streaming_reply` |
| A streamed reply is capped | `client.py: Client._stream` | `test_masking.TestReplyCap.test_oversized_streamed_reply` |
| Masking runs in linear time | `base.py: redact` | `test_masking.TestSpeed.test_redact_is_fast_on_adversarial_input` |
| Images are bounded: size, sides, per message, per conversation | `images.py: read_image`<br>`turn.py: Engine.attach_image` | `test_images.TestEngine.test_a_conversation_holds_a_bounded_amount` |
| A live command past `live_timeout` is stopped: TERM, then KILL | `tools.py: run_program`<br>`sandbox.py: run_in_shell`<br>`gate.py: Gate.live_limit` | `test_live_timeout.TestRunProgram.test_a_program_that_ignores_term_is_killed` |
| A process holding a live command's output can't hold it up | `tools.py: run_program` | `test_live_timeout.TestRunProgram.test_a_child_that_keeps_the_output_open_does_not_hold_it_up` |
| A card's command past its limit is stopped, never the shell | `tui/conversation.py: App.limit_run`<br>`tui/conversation.py: foreground_job` | `test_tui.TestHoplonTui.test_a_card_command_given_a_limit_is_stopped_at_it_and_the_shell_goes_on` |
| A plan step run on its own is held to `live_timeout`; a card you run has no limit unless you give one | `tui/conversation.py: App.start_run` | `test_tui.TestLiveLimit.test_a_plan_step_gets_live_timeout_and_a_card_you_run_has_no_limit` |

## 12. Logging and accountability

| Claim | Kept by | Shown by |
| --- | --- | --- |
| A `:run` is logged by hash, not text | `gate.py: Gate.run_shell` | `test_display.TestRunShare.test_run_audit_has_hash_not_command` |
| A command card run in `hoplon-tui`'s shell pane is logged by hash, not text | `gate.py: Gate.log_shell_run` | `test_shell_run_audit.TestShellRunAudit.test_card_run_and_plan_step_leave_run_exit_pairs` |
| A blessing is logged | `config.py: bless` | `test_audit_claims.TestAuditClaims.test_a_blessing_is_logged` |
| Every file the model reads by rule is logged | `gate.py: Gate.decide` | `test_invariants.TestGate.test_a_real_call_of_each_automatic_file_kind_is_audited` |
| Every model request and error is logged with metadata only (no prompts, replies or keys) | `turn.py: Engine.send`<br>`client.py: Client.chat` | `test_request_log.TestRequestLogging.test_request_audit_logs_metadata_only_no_prompts_or_keys` |
| `hoplon_log` is locked by default, session-only, and returns metadata only without paths or keys | `gate.py: Gate.build_log`<br>`gate.py: Gate.perform_log`<br>`base.py: Audit.query` | `test_request_log.TestHoplonLogTool.test_locked_by_default_and_refused_until_unlocked`<br>`test_request_log.TestHoplonLogTool.test_unlocked_session_queries_metadata_without_paths_or_secrets` |

## 13. Transport

| Claim | Kept by | Shown by |
| --- | --- | --- |
| HTTPS is needed except for loopback or `allow_http` | `client.py: Endpoint.__init__` | `test_hoplon.TestEndpoints.test_https_rules` |
| Blessing flags `allow_http` | `client.py: Endpoint.summary` | `test_audit_claims.TestAuditClaims.test_blessing_flags_allow_http` |
| Certificates are checked, with `ca_bundle` if named | `client.py: Client.__init__` | `test_audit_claims.TestAuditClaims.test_certificates_are_checked_with_ca_bundle_if_named` |

## Findings from the 2026-11-21 review

| Claim | Kept by | Shown by |
| --- | --- | --- |
| 2: an undiffable overwrite shows the new content | `front.py: TtyUI.decide` | `test_escaping.TestProposalDisplay.test_non_executable_binary_has_no_executable_note` |
| 7: coding mode doesn't auto-read a secret file | `gate.py: Gate.read_now` | `test_coding_guard.TestOverride.test_secret_looking_file_still_asks` |
| 8: hoplon masks its own key | `gate.py: Gate.secrets` | `test_masking.TestEndpointKey.test_engine_secrets_with_and_without_a_key` |

## Findings from the 2026-11-27 audit (OWASP AISVS 1.0, chapter C9)

| Claim | Kept by | Shown by |
| --- | --- | --- |
| 2: an edit in hoplon's own config or state asks | `gate.py: Gate.own_place` | `test_edits.TestOwnPlaces.test_own_places_always_ask` |
| 3: sandbox commands, tool arguments and external args are flagged for hidden characters | `front.py: JsonUI._flag_event` | `test_audit_claims.TestHardeningFixes.test_json_ui_flags_hidden_chars_in_sandbox_tool_and_external_proposals` |
| 5: registered external tools are validated against their JSON schema | `gate.py: Gate.build_external`<br>`gate.py: Gate._check_schema` | `test_audit_claims.TestHardeningFixes.test_external_tool_arguments_are_validated_against_schema` |

## Findings from the 2026-12-01 audit (v3.0.0)

| Claim | Kept by | Shown by |
| --- | --- | --- |
| Container output cannot spoof cgroup fallback to disable memory/PID limits | `sandbox.py: Sandbox.run` | `test_sandbox_runner.TestRun.test_container_output_cannot_spoof_cgroup_fallback` |
| A card that leaves anything out sets `cut` and requires viewing in full; a long title wraps whole instead | `tui/conversation.py: Card.lines` | `test_tui.TestModel.test_a_long_path_wraps_whole_and_a_header_that_cant_fit_still_sets_cut` |
| Opening a closed panel re-hashes through hoplon; mid-turn function mutations are deferred | `tui/features/panels.py: Panels.command`<br>`tui/features/panels.py: Panels.request` | `test_panels.TestFeature.test_open_needs_a_blessed_panel`<br>`test_panels.TestFeature.test_mid_turn_functions_mutation_cannot_bypass_asks_and_syncs_after_turn` |
| `key_file` refuses symlinks and non-regular files via `O_NOFOLLOW` + `fstat` | `client.py: Endpoint.key` | `test_hoplon.TestEndpoints.test_key_file_mode` |
| Notify hook strips a work-session planner's `key_env` too | `config.py: Notifier.fire` | `test_hooks.TestNotifierRuns.test_planner_key_variable_is_also_removed` |
| Endpoint headers require RFC 9110 names and forbid obs-fold | `client.py: Endpoint.__init__` | `test_hoplon.TestEndpoints.test_strict_fields` |
| Unquoted secrets containing `()[]{}` are still caught | `base.py: _code_not_secret` | `test_masking.TestRealisticPatterns.test_quoted_and_plain_values_still_count` |
| Types, references, placeholders and token counts are not taken for secrets; the forms a credential can take beside them still are | `base.py: _code_stand_in` | `test_masking.TestRealisticPatterns.test_stand_ins_are_not_taken_for_a_secret`<br>`test_masking.TestRealisticPatterns.test_what_a_stand_in_could_hide_still_counts` |
| A string literal the code uses as a value beside a secret's name (a fallback, a later argument, a constructor's) counts even where the code is excused; a lookup key or a name doesn't | `base.py: _literal_in_statement` | `test_masking.TestRealisticPatterns.test_a_value_in_a_fallback_or_an_argument_still_counts`<br>`test_masking.TestRealisticPatterns.test_a_lookup_key_a_name_or_a_number_in_the_statement_is_not_a_value` |
| A name that counts tokens excuses only a number or a short plain word; a generic type and a `...` placeholder only in their own forms | `base.py: _code_stand_in` | `test_masking.TestRealisticPatterns.test_a_tokens_name_excuses_only_a_number_or_a_short_plain_word` |
| Placeholders, where a secret is kept, and tokenizers are not taken for secrets, quoted or not; a known format beside them still is | `base.py: _code_not_secret` | `test_masking.TestRealisticPatterns.test_docs_placeholders_and_where_a_secret_is_kept_are_not_a_secret`<br>`test_masking.TestRealisticPatterns.test_what_a_placeholder_or_pointer_could_hide_still_counts` |
| A sandboxed run names the paths it hid, to you and the model, escaped on one line | `sandbox.py: Sandbox.mask_note`<br>`gate.py: hidden_note` | `test_sandbox_runner.TestMasks.test_contents_you_said_hold_no_secrets_are_not_hidden`<br>`test_work.TestWorkParts.test_the_model_is_told_which_files_a_run_hid` |
| In a source file only quoted values and known formats count; every other file keeps unquoted values | `base.py: looks_secret`<br>`base.py: is_code` | `test_masking.TestSourceFiles.test_unquoted_values_in_source_files_are_code`<br>`test_masking.TestSourceFiles.test_quoted_values_and_known_formats_still_count_in_source_files`<br>`test_masking.TestSourceFiles.test_other_files_and_no_path_keep_unquoted_values` |
| The sandbox hides a config's unquoted secret but not source code | `sandbox.py: Sandbox.secret_file` | `test_masking.TestSourceFiles.test_the_sandbox_hides_a_config_but_not_source` |
| NUL bytes in sandbox commands are refused | `gate.py: Gate.build_sandbox`<br>`sandbox.py: Sandbox.run` | `test_sandbox_runner.TestRun.test_nul_byte_in_command_is_refused` |
| `trusted_binary` walks ancestors of symlink paths as well as targets | `tools.py: trusted_binary` | `test_audit_claims.TestHardeningFixes.test_trusted_binary_checks_ancestors_of_symlink_path` |

## Findings from the 2026-12-04 audit

The full report is [docs/security-audit-2026-12-04.md](docs/security-audit-2026-12-04.md). Unlike the sections
above, these rows are findings, not claims: `open` is a finding not yet fixed. Its test, in
`tests/test_security_findings.py`, is marked `@open_finding`, so the suite passes while it is open and fails once
a fix makes it pass, until the marker comes off and the row says `fixed`. `untested` is a finding with no test yet.
`test_security_findings.TestFindingsTable` holds this table and the markers to each other.

| Finding | Issue | State | Kept by | Shown by |
| --- | --- | --- | --- | --- |
| H1 | #161 | fixed | `sandbox.py: Sandbox.masks` | `test_security_findings.TestH1GitHistory.test_h1_a_projects_git_directory_is_hidden_from_sandboxed_runs` |
| M1 | #162 | fixed | `base.py: looks_secret`<br>`base.py: redact` | `test_security_findings.TestM1SecretForms.test_m1_json_api_key`<br>`test_security_findings.TestM1SecretForms.test_m1_json_password`<br>`test_security_findings.TestM1SecretForms.test_m1_db_pass`<br>`test_security_findings.TestM1SecretForms.test_m1_basic_auth`<br>`test_security_findings.TestM1SecretForms.test_m1_url_password_with_slash`<br>`test_security_findings.TestM1SecretForms.test_m1_quoted_secret_with_spaces` |
| M2 | #163 | fixed | `gate.py: _compile_search_regex`<br>`files.py: RegexMatcher` | `test_security_findings.TestM2SearchRegex.test_m2_exponential_patterns_are_refused` |
| L1 | #164 | untested | `gate.py: Gate.decide` | none |
| L2 | #164 | untested | `tools.py: find_tool_sets` | none |
| L3 | #164 | untested | sandbox/run (hook_name_ok) | none |
| L4 | #164 | untested | sandbox/run (ro_check) | none |
| L5 | #164 | untested | tools/git/tools.json | none |
| L6 | #164 | open | `gate.py: Gate.run_user` | `test_security_findings.TestL6RunUser.test_l6_the_gate_refuses_a_write_tool_asked_for_by_a_wrapper` |
| L7 | #164 | untested | tui/shellrc | none |
| L8 | #164 | untested | `gate.py: Gate.make_proposal` | none |
| L9 | #164 | fixed | `tui/hoplon-tui` (remote mode and its key proxy removed) | `test_security_findings.TestL9KeyProxyGone.test_l9_there_is_no_key_proxy_to_reach` |
| L10 | #164 | untested | `base.py: Audit.log` | none |
| L11 | #164 | open | `sandbox.py: coding_refusal` | `test_security_findings.TestL11CodingRefusal.test_l11_a_directory_holding_hoplons_config_or_state_is_refused` |
| L12 | #164 | untested | several (see the report) | none |

## Claims with no test

None: every claim above is covered by a test in `tests/`. (The 2026-12-04 findings marked `untested` are
findings waiting for a test, not claims.)
