# Graph Report - tolkienai  (2026-11-29)

## Corpus Check
- 215 files · ~305,046 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 7 file(s) not represented in the graph (top: (none) 4, .db 1, .service 1)

## Summary
- 5784 nodes · 16722 edges · 249 communities (152 shown, 97 thin omitted)
- Extraction: 92% EXTRACTED · 8% INFERRED · 0% AMBIGUOUS · INFERRED: 1361 edges (avg confidence: 0.89)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `fd2add10`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- time
- BrainError
- SettingsRig
- Vault
- scheduler.py
- DiscordApi
- cli.py
- json
- Crew
- settings.py
- calendar.py
- FakeProc
- TelegramBot
- SlashError
- Snapshots
- test_slice2.py
- ToolContext
- make_agent
- test_parity_background.py
- agent.py
- GitPlugins
- BotError
- Builder
- locked
- Request
- config.py
- git_rig
- app.js
- WebApp
- staging.py
- Artifacts
- gmail.py
- subprocess
- Rig
- Rig
- QrSegment
- plugin_routes.py
- splash.py
- QrCode
- rig_with_brains
- ApprovalQueue
- TaskStore
- Status
- team_routes.py
- templates.py
- registry
- Rig
- Workspace
- dispatch_routes.py
- Plugin
- UsageLedger
- TeamRig
- ClaudeRouter
- settings_routes.py
- PluginRegistry
- ctypes
- load_config
- FakeBrain
- .made
- .bot
- Secrets
- BotApi
- Message
- TelegramError
- people.py
- PluginError
- os
- run_cli
- SlashContext
- BuildsLimit
- test_web_search.py
- slack.py
- ToolGate
- JailError
- tools/__init__.py
- .test_3_a_task_needing_approval_surfaces_in_the_queue_and_yes_no_works
- test_parity_review_fixes.py
- split_text
- tools/commands.py
- NodeStore
- crew/commands.py
- Calendar
- slash/__init__.py
- OpenAICompatBrain
- ._bot_task
- test_parity_session_cmds.py
- test_terminal_delegation.py
- RelayTests
- OwnerSettings
- BotApiTests
- RoutineStore
- wrote
- ProviderRegistry
- verifier.py
- TemplateStore
- vault_routes.py
- winservice.py
- test_parity_notes_prefs.py
- AuditLog
- home_dir
- test_parity_checkpoints.py
- importers.py
- secrets_with
- reply
- dailybackup.py
- BotFiles
- Router
- rig_on
- rig_on
- WebhookStore
- test_parity_prompt_cmds.py
- cmd_daily_backup
- jobs_rig
- LogCatcher
- ThreadTests
- ApplyTests
- .fetch
- custom_commands.py
- ._watch
- RegistryTests
- ClaudeAgentBrain
- CreditsTable
- .__init__
- DiscordDoor
- tap
- router/__init__.py
- CanaryStore
- net.py
- scan_and_redact
- CrewApiTests
- rig_on
- MergeRunner
- .share
- ImportTests
- test_sliceB.py
- TeamMemory
- Pairing
- router_routes.py
- BotStoreTests
- test_router.py
- test_parity_mcp.py
- FakeApi
- TemplatesRig
- artifacts.py
- validate
- .add
- GitCodePlugin
- RegistryTests
- RouterRig
- Verifier
- _Response
- door_rig
- mcp.py
- HandoffInbox
- test_parity_music.py
- RoomTests
- MergeGate
- PrivacyTests
- _owner
- cmd_queue
- builtin_pager
- PairCommandTests
- test_parity_compress.py
- catalog.py
- extract
- Mode
- _assert_clean_copy
- linux_only
- touch_cmd
- ClaudeCLIBrain
- JourneyTests
- .__init__
- TeamMemoryTests
- owner_settings.py
- DecisionLayer
- SettingsApi
- .__init__
- RoutingTests
- vault.py
- at
- _Site
- WebhookInTests
- VaultApiTests
- VerifyTests
- CreditsError
- FakeDiscord
- _rig
- jail_command
- LoadTeamTests
- TemplateImporter
- MemoryApiTests
- TaskStoreTests
- collect
- ProviderRoutesTests
- PageAndSocket
- LoadBotTests
- CrewDoor
- _Parser
- ChatDoor
- claude_errors.py
- CrewRig
- ChiefOwnerEditTests
- FakeSecrets
- FormatTests
- Stub
- bot_buckets
- .__init__
- Partial
- GuardrailTests
- provider_routes.py
- ToolHook
- BotSettingsApiTests
- Agent
- ClientWalkthrough
- _FakeGemini
- ToolBridge
- load
- _Handler
- test_pii_filter.py
- Terminal
- test_sessions_close.py
- _start_daily_backup
- cmd_connect
- ._route
- Scheduler
- pii_filter.py
- ChatSearchTests
- SafetyTests
- SecretsError
- WebhookOutTests
- .__init__
- .job_lock
- GuestDoor
- PluginRouter
- test_walkthrough_and_defaults.py

## God Nodes (most connected - your core abstractions)
1. `SettingsRig` - 224 edges
2. `locked()` - 198 edges
3. `PluginError` - 143 edges
4. `read_json()` - 138 edges
5. `write_json()` - 131 edges
6. `WebApp` - 86 edges
7. `CrewRig` - 82 edges
8. `SlashContext` - 80 edges
9. `BrainError` - 72 edges
10. `Secrets` - 68 edges

## Surprising Connections (you probably didn't know these)
- `BrainsReportWhenTheyFailed` --uses--> `GrokBrain`  [INFERRED]
  tests/test_backup_model.py → tolkienai/brains/openai_compat.py
- `ReviewFixTests` --uses--> `ChatGPTCodexBrain`  [INFERRED]
  tests/test_bot_settings.py → tolkienai/brains/chatgpt_codex.py
- `RoutinesApiTests` --uses--> `RoutineStore`  [INFERRED]
  tests/test_bot_settings.py → tolkienai/crew/routines.py
- `CanaryStoreTests` --uses--> `CanaryError`  [INFERRED]
  tests/test_canary.py → tolkienai/canary.py
- `CanaryLeakScanTests` --uses--> `CanaryStore`  [INFERRED]
  tests/test_canary.py → tolkienai/canary.py

## Import Cycles
- 2-file cycle: `tolkienai/cli.py -> tolkienai/crew/commands.py -> tolkienai/cli.py`
- 2-file cycle: `tolkienai/cli.py -> tolkienai/plugins/commands.py -> tolkienai/cli.py`
- 2-file cycle: `tolkienai/tools/files.py -> tolkienai/tools/files_win.py -> tolkienai/tools/files.py`

## Communities (249 total, 97 thin omitted)

### Community 0 - "time"
Cohesion: 0.06
Nodes (11): _utc(), _iso(), _stem(), _words(), normalise_code(), _match(), _now(), BrainBlocked (+3 more)

### Community 1 - "BrainError"
Cohesion: 0.07
Nodes (17): BrainsReportWhenTheyFailed, SecretsTests, Brain, BrainError, BrainNotReady, BrainStatus, Completed, Delta (+9 more)

### Community 2 - "SettingsRig"
Cohesion: 0.04
Nodes (29): _att(), ChatAttachmentTests, TaskAttachmentTests, BotDeleteTests, AccessAndPermissionTests, AvatarApiTests, LibraryApiTests, ReviewFixTests (+21 more)

### Community 3 - "Vault"
Cohesion: 0.11
Nodes (4): VaultFileTests, mask(), Vault, VaultError

### Community 4 - "scheduler.py"
Cohesion: 0.07
Nodes (27): CronTests, Cron, CronError, _field(), _value(), _ask_again(), _by(), check_schedule() (+19 more)

### Community 5 - "DiscordApi"
Cohesion: 0.16
Nodes (4): ApiClientTests, DiscordApi, DiscordError, _ids()

### Community 6 - "cli.py"
Cohesion: 0.10
Nodes (29): run(), merge_job_for(), cmd_allowlist(), cmd_approvals(), cmd_approve(), cmd_audit(), cmd_backup(), cmd_deny() (+21 more)

### Community 7 - "json"
Cohesion: 0.05
Nodes (11): assert_private(), is_private(), link_to_dir(), link_to_file(), needs_command_sandbox(), BotFilesTests, CommandsApiTests, RoutinesApiTests (+3 more)

### Community 8 - "Crew"
Cohesion: 0.05
Nodes (3): Crew, CrewError, Routed

### Community 9 - "settings.py"
Cohesion: 0.13
Nodes (12): clean_access(), clean_look(), clean_voice(), default_settings(), _diff(), _lines(), mentions(), parse_repo() (+4 more)

### Community 10 - "calendar.py"
Cohesion: 0.12
Nodes (9): _authorize(), _complete(), _disconnect(), _get(), _authorize(), _complete(), _disconnect(), _get() (+1 more)

### Community 11 - "FakeProc"
Cohesion: 0.10
Nodes (12): Answer, ConnectCliTests, FakeProc, GatewayTests, other(), tolkienai_at(), opener(), check_health() (+4 more)

### Community 12 - "TelegramBot"
Cohesion: 0.10
Nodes (4): outcome_line(), _short(), TelegramBot, valid_owner_id()

### Community 13 - "SlashError"
Cohesion: 0.14
Nodes (14): watch(), after(), before(), cmd_rollback(), cmd_snapshot(), _cps(), SlashError, _bot_ids() (+6 more)

### Community 14 - "Snapshots"
Cohesion: 0.10
Nodes (7): HostileRestoreTests, SnapshotTests, BackupNamesAndDevices, CheckpointError, _clean_name(), _never(), Snapshots

### Community 15 - "test_slice2.py"
Cohesion: 0.08
Nodes (9): AgentToolLoopTests, base_cfg(), CommandGateTests, make_agent(), Rig, RunnerTests, tmpdir(), ToolBrain (+1 more)

### Community 16 - "ToolContext"
Cohesion: 0.14
Nodes (8): b64(), decide_when_asked(), GmailTests, Google, rig_on(), use(), work(), ToolContext

### Community 17 - "make_agent"
Cohesion: 0.07
Nodes (15): AgentWiringTests, GuardTests, turns(), agent_with_canary(), EchoBrain, PiiFilterInTurnTests, AbliteratedGateTests, AgentTests (+7 more)

### Community 18 - "test_parity_background.py"
Cohesion: 0.19
Nodes (5): HeldBrain, BackgroundTests, slash(), wait_for(), jobs()

### Community 19 - "agent.py"
Cohesion: 0.07
Nodes (14): _add_usage(), BotContext, _history(), _review_evidence(), _short(), TurnResult, ToolResult, bot_system_prompt() (+6 more)

### Community 20 - "GitPlugins"
Cohesion: 0.08
Nodes (11): CheckTests, try_manifest(), check_git_url(), check_ref(), code_dir(), git_clone(), GitPlugins, _inside() (+3 more)

### Community 21 - "BotError"
Cohesion: 0.13
Nodes (8): _avatar(), BotError, BotStore, chief_bot(), _glyph(), _line(), _now(), parse_tools()

### Community 22 - "Builder"
Cohesion: 0.08
Nodes (13): ServiceShapeTests, cmd_build(), cmd_builds(), _limit(), _line(), register(), _show(), _tests() (+5 more)

### Community 23 - "locked"
Cohesion: 0.06
Nodes (14): arrival_text(), _now(), _slug(), _now(), SessionStore, go(), go(), go() (+6 more)

### Community 24 - "Request"
Cohesion: 0.19
Nodes (4): ApiError, _json(), Request, Response

### Community 25 - "config.py"
Cohesion: 0.14
Nodes (9): backup_models(), backup_provider_ids(), resolve_backup(), _merge(), _snowflake(), validate_backup(), _backup_model(), _backup_model_view() (+1 more)

### Community 26 - "git_rig"
Cohesion: 0.10
Nodes (9): decide_when_asked(), git_rig(), install(), InstallTests, Repo, ReviewFixTests, RunTests, TerminalTests (+1 more)

### Community 27 - "app.js"
Cohesion: 0.16
Nodes (35): addMessage(), api(), ApiError, approvalCard(), auditRow(), bucketLine(), clear(), dismissOnboarding() (+27 more)

### Community 29 - "staging.py"
Cohesion: 0.11
Nodes (15): run(), Staging, apply_patch(), create(), diff(), Diff, dirty(), git() (+7 more)

### Community 30 - "Artifacts"
Cohesion: 0.12
Nodes (9): Artifacts, ArtifactStore, _forget(), _get(), _list(), _p(), read_jailed(), safe_relative() (+1 more)

### Community 31 - "gmail.py"
Cohesion: 0.09
Nodes (15): _authorize(), build_raw(), check_recipients(), _complete(), _decode(), _disconnect(), _get(), Gmail (+7 more)

### Community 32 - "subprocess"
Cohesion: 0.08
Nodes (11): make_world_readable(), RenderTests, UrlTests, check_address(), default_base(), open_png(), pairing_url(), png_bytes() (+3 more)

### Community 33 - "Rig"
Cohesion: 0.07
Nodes (10): TelegramTests, catch_log(), message(), OnlyTheOwner, PairingFlow, load(), Polling, Rig (+2 more)

### Community 34 - "Rig"
Cohesion: 0.10
Nodes (6): Accounting, Preflight, Rig, Watcher, run(), add()

### Community 35 - "QrSegment"
Cohesion: 0.08
Nodes (5): _BitBuffer, DataTooLongError, _init_kanji_table(), QrSegment, QrSegmentAdvanced

### Community 36 - "plugin_routes.py"
Cohesion: 0.09
Nodes (9): SkillLibraryTests, describe(), _read(), SkillLibrary, _gateway(), _skill_get(), _skill_install(), _skills_list() (+1 more)

### Community 37 - "splash.py"
Cohesion: 0.12
Nodes (17): RenderTests, banner_rows(), _blend(), color_mode(), _paint(), render(), add(), gold() (+9 more)

### Community 38 - "QrCode"
Cohesion: 0.06
Nodes (4): make_qr(), _get_bit(), QrCode, Ecc

### Community 39 - "rig_with_brains"
Cohesion: 0.13
Nodes (8): DelegationApiTests, DelegationRunTests, PlanTests, rig_with_brains(), default_settings(), plan(), validate(), _when()

### Community 40 - "ApprovalQueue"
Cohesion: 0.08
Nodes (7): ApprovalQueueTests, ApprovalError, ApprovalQueue, _iso(), _process_start(), process_start(), Relay

### Community 41 - "TaskStore"
Cohesion: 0.15
Nodes (5): _iso(), TaskError, TaskStore, thread_id(), title_of()

### Community 42 - "Status"
Cohesion: 0.10
Nodes (8): Status, DiscordPlugin, _status(), Drive, DriveClient, DriveError, _real_transport(), summarize()

### Community 43 - "team_routes.py"
Cohesion: 0.06
Nodes (35): can_use(), sharing_of(), home_of(), _now(), _text(), ThreadError, Threads, record() (+27 more)

### Community 44 - "templates.py"
Cohesion: 0.12
Nodes (17): flaky(), _bot_notes(), bot_template_from(), card(), clean_bot(), clean_playbook(), clean_template(), _convert() (+9 more)

### Community 45 - "registry"
Cohesion: 0.14
Nodes (8): HandoffCommandTests, inbox(), rig_with_chat(), slash(), git(), WorktreeTests, registry(), _slash_run()

### Community 46 - "Rig"
Cohesion: 0.09
Nodes (7): Contract, Approvals, Chat, Pairing, Rig, TailnetOnly, TokensAndAudit

### Community 47 - "Workspace"
Cohesion: 0.14
Nodes (3): FileJailTests, JailTests, Workspace

### Community 48 - "dispatch_routes.py"
Cohesion: 0.12
Nodes (42): _build_circle(), _add_worker_node(), _build_status_payload(), _build_worker_specs(), _candidate_hub_urls(), _default_transport(), _disconnected_snapshot(), _dispatch_deploy() (+34 more)

### Community 49 - "Plugin"
Cohesion: 0.08
Nodes (20): Broken, Demo, _hello(), Keyed, OnByDefault, LocalPlugin, Plugin, Raw (+12 more)

### Community 50 - "UsageLedger"
Cohesion: 0.14
Nodes (10): TokenCountingTests, LedgerTests, tmpdir(), _add(), estimate_cost(), format_counter(), _minus(), _now() (+2 more)

### Community 51 - "TeamRig"
Cohesion: 0.09
Nodes (4): ConsultMemberAccessTests, NotesMemberAccessTests, MembershipTests, TeamRig

### Community 52 - "ClaudeRouter"
Cohesion: 0.09
Nodes (14): add_many(), _blank_leg_state(), _blank_state(), ClaudeRouter, shared_spend_ledger(), _blank_agent(), check_caps(), _fresh() (+6 more)

### Community 53 - "settings_routes.py"
Cohesion: 0.13
Nodes (20): valid_id(), _backup_list(), _clear_session_state(), _export(), _home(), _import(), _notes_add(), _notes_get() (+12 more)

### Community 54 - "PluginRegistry"
Cohesion: 0.08
Nodes (11): plan(), _by(), _checked(), cmd_plugin(), _plain(), register(), _registry(), show_preview() (+3 more)

### Community 55 - "ctypes"
Cohesion: 0.08
Nodes (31): _bind(), build_root(), source(), enter_root(), host_view(), init_and_run(), _libc(), _loopback_up() (+23 more)

### Community 56 - "load_config"
Cohesion: 0.11
Nodes (7): ConfigTests, FakeRunner, load(), tmpdir(), FakeService, load_config(), _read_json()

### Community 57 - "FakeBrain"
Cohesion: 0.21
Nodes (6): Failover, NoToolsOnTheBackup, rig(), SwitchedOffBrains, turn(), FakeBrain

### Community 58 - ".made"
Cohesion: 0.15
Nodes (3): BackupContentTests, Rig, RotationAndSafetyTests

### Community 60 - "Secrets"
Cohesion: 0.15
Nodes (3): SecretsOverlayTests, secrets_file(), Secrets

### Community 61 - "BotApi"
Cohesion: 0.07
Nodes (7): ApiClient, opener(), flood(), same(), FakeApi, FakeResponse, BotApi

### Community 62 - "Message"
Cohesion: 0.10
Nodes (8): CodexBrainTests, GeminiTests, Message, ChatGPTCodexBrain, _api_messages(), _content(), _tool_result_text(), codex_tools_dir()

### Community 63 - "TelegramError"
Cohesion: 0.13
Nodes (4): Streaming, StreamingReplyTests, TelegramError, StreamingReply

### Community 64 - "people.py"
Cohesion: 0.11
Nodes (7): slug(), clean_email(), clean_name(), _digest(), _iso(), TeamError, TeamStore

### Community 65 - "PluginError"
Cohesion: 0.21
Nodes (6): PluginError, MusicClient, _about(), _iso(), _name(), Projects

### Community 66 - "os"
Cohesion: 0.07
Nodes (18): LockAndProcessTests, OwnerOnlyAclTests, _sandbox_ready(), _iso(), _new_id(), acl_report(), current_user_sid(), _current_user_sid() (+10 more)

### Community 67 - "run_cli"
Cohesion: 0.16
Nodes (5): BareTests, HelpTests, run_cli(), TTY, WhenItShowsTests

### Community 68 - "SlashContext"
Cohesion: 0.12
Nodes (31): new_session_id(), SessionError, cmd_agents(), cmd_stop(), cmd_worktree(), _line(), _trees(), cmd_compress() (+23 more)

### Community 70 - "test_web_search.py"
Cohesion: 0.11
Nodes (12): gate(), GateTests, ParseTests, run(), SearcherTests, _page(), Stub, parse_results() (+4 more)

### Community 71 - "slack.py"
Cohesion: 0.12
Nodes (8): _disconnect(), _get(), _real_transport(), Slack, SlackClient, SlackError, summarize_channel(), summarize_message()

### Community 73 - "JailError"
Cohesion: 0.18
Nodes (5): JailError, _final_path(), _open_dir(), _same(), WindowsWorkspace

### Community 74 - "tools/__init__.py"
Cohesion: 0.07
Nodes (15): ParserTests, Browser, Engine, parse_page(), _shown(), check_url(), FetchFailed, FetchRefused (+7 more)

### Community 75 - ".test_3_a_task_needing_approval_surfaces_in_the_queue_and_yes_no_works"
Cohesion: 0.15
Nodes (4): CrewAcceptance, Live, say(), shown()

### Community 76 - "test_parity_review_fixes.py"
Cohesion: 0.16
Nodes (7): BrowserTests, decide_when_asked(), rig_on(), Sites, use(), BrowserSubmissions, CompressSummaryIsNotTheOwnersWords

### Community 77 - "split_text"
Cohesion: 0.10
Nodes (7): Splitting, Clock, SplitTextTests, UnitsTests, _fit(), split_text(), units()

### Community 78 - "tools/commands.py"
Cohesion: 0.05
Nodes (19): AllowlistTests, SandboxTests, AllowlistTwinTests, ChildProgramEnvironmentTests, RunnerTwinTests, _tmp(), hide_from_sandbox(), windows_dir() (+11 more)

### Community 79 - "NodeStore"
Cohesion: 0.16
Nodes (6): clean_name(), _digest(), _iso(), NodeError, NodeStore, public()

### Community 80 - "crew/commands.py"
Cohesion: 0.13
Nodes (15): describe(), tools_words(), WarningNeeded, assign_from_terminal(), _by(), _card(), cmd_bot(), cmd_task() (+7 more)

### Community 81 - "Calendar"
Cohesion: 0.12
Nodes (9): _cal_id(), Calendar, run(), run(), run(), CalendarClient, CalendarError, _real_transport() (+1 more)

### Community 82 - "slash/__init__.py"
Cohesion: 0.13
Nodes (7): _BackgroundDoor, cmd_bg(), _run(), Command, Registry, split_args(), _edit_in_editor()

### Community 83 - "OpenAICompatBrain"
Cohesion: 0.16
Nodes (6): CodexDirectTests, CodexDirectBrain, http_error_words(), OpenAICompatBrain, to_chat_messages(), effort_3way()

### Community 84 - "._bot_task"
Cohesion: 0.13
Nodes (7): AttachmentError, _check(), store(), text_context(), unsupported_note(), validate(), WebDoor

### Community 85 - "test_parity_session_cmds.py"
Cohesion: 0.13
Nodes (9): chatted(), CommandTests, slash(), SlashApiTests, StoreTests, TerminalTests, export(), redactor() (+1 more)

### Community 86 - "test_terminal_delegation.py"
Cohesion: 0.21
Nodes (5): assign(), terminal_rig(), TerminalDelegationTests, terminal_delegation(), wire_delegation()

### Community 87 - "RelayTests"
Cohesion: 0.26
Nodes (5): decide_when_asked(), relay_token(), RelayTests, rig_on(), use_in_background()

### Community 88 - "OwnerSettings"
Cohesion: 0.13
Nodes (4): SettingsAndRoutes, _merge(), OwnerSettings, SettingsError

### Community 89 - "BotApiTests"
Cohesion: 0.19
Nodes (4): BotApiTests, ok(), refused(), keyboard()

### Community 90 - "RoutineStore"
Cohesion: 0.11
Nodes (9): LimitResetTests, OnceTests, UntilTests, clean_schedule(), describe(), _iso(), next_run(), RoutineError (+1 more)

### Community 91 - "wrote"
Cohesion: 0.13
Nodes (7): ArtifactTests, HelperTests, rig_on(), wrote(), ProjectTests, rig_on(), kind_of()

### Community 93 - "verifier.py"
Cohesion: 0.16
Nodes (10): check(), describe_tests(), parse_claims(), parse_dependencies(), parse_unittest(), run_tests(), scan_secrets(), test_tree() (+2 more)

### Community 95 - "vault_routes.py"
Cohesion: 0.19
Nodes (19): _edit_login(), _entry(), _import_env(), _key_delete(), _keys(), _lock(), _login_one(), _login_view() (+11 more)

### Community 96 - "winservice.py"
Cohesion: 0.19
Nodes (11): cmd_service(), install(), _run(), _schtasks(), ServiceError, start(), status(), stop() (+3 more)

### Community 97 - "test_parity_notes_prefs.py"
Cohesion: 0.12
Nodes (7): ConversationNotesPromptTests, StandingPreferencesPromptTests, _bot_leash(), conversation_notes_prompt(), standing_preferences_prompt(), standing_prompt(), notes_block()

### Community 98 - "AuditLog"
Cohesion: 0.11
Nodes (5): tmpdir(), AuditLogTests, AuditError, AuditLog, _clip()

### Community 99 - "home_dir"
Cohesion: 0.06
Nodes (22): _carry_out(), approvals_file(), audit_file(), bot_data_dir(), bots_file(), builder_usage_file(), builds_dir(), canaries_file() (+14 more)

### Community 100 - "test_parity_checkpoints.py"
Cohesion: 0.12
Nodes (8): RestorePointTests, RollbackTests, sha(), slash(), Checkpoints, restore_point(), _sha(), _walk()

### Community 101 - "importers.py"
Cohesion: 0.16
Nodes (10): ParseTests, _clean(), _import(), Importers, _line(), parse(), _preview(), _prompt() (+2 more)

### Community 102 - "secrets_with"
Cohesion: 0.06
Nodes (12): home_env(), CatalogProvidersTests, CustomProviderTests, OpenAICompatTests, run(), secrets_with(), Stub, build_brains() (+4 more)

### Community 103 - "reply"
Cohesion: 0.30
Nodes (3): entry(), reply(), RouterTests

### Community 104 - "dailybackup.py"
Cohesion: 0.10
Nodes (25): _appenders_held(), apply(), BackupError, _clone(), _collect(), _copy_sqlite(), _exclusive(), _is_sqlite() (+17 more)

### Community 105 - "BotFiles"
Cohesion: 0.07
Nodes (13): BotFiles, clean_ask_first(), clean_text(), file_name(), https_get(), _merged(), _mtime(), _now() (+5 more)

### Community 106 - "Router"
Cohesion: 0.19
Nodes (3): Router, _short(), _credits_refresh()

### Community 107 - "rig_on"
Cohesion: 0.18
Nodes (5): CalendarTests, decide_when_asked(), Google, rig_on(), use()

### Community 108 - "rig_on"
Cohesion: 0.18
Nodes (5): decide_when_asked(), DriveTests, Google, rig_on(), use()

### Community 109 - "WebhookStore"
Cohesion: 0.15
Nodes (5): _iso(), _new_id(), _new_secret(), WebhookError, WebhookStore

### Community 110 - "test_parity_prompt_cmds.py"
Cohesion: 0.12
Nodes (7): RealSocketTests, BtwTests, PromptTests, QueueTests, slash(), SteeringBrain, SteerTests

### Community 111 - "cmd_daily_backup"
Cohesion: 0.14
Nodes (8): CliTests, ServiceRunningTests, cmd_daily_backup(), _start_hint(), backups(), _prune(), read_manifest(), service_running()

### Community 112 - "jobs_rig"
Cohesion: 0.23
Nodes (5): ActJobTests, at(), ChatJobTests, jobs_rig(), JobApprovalRace

### Community 115 - "ApplyTests"
Cohesion: 0.29
Nodes (3): ApplyTests, sha(), tree_of()

### Community 117 - "custom_commands.py"
Cohesion: 0.26
Nodes (4): clean_name(), CommandError, CustomCommands, _now()

### Community 118 - "._watch"
Cohesion: 0.10
Nodes (10): count_lines(), detect_limit(), is_alive(), main_model(), parse_result(), process_info(), read_text(), tail() (+2 more)

### Community 119 - "RegistryTests"
Cohesion: 0.15
Nodes (3): LocalPluginTests, plugin_rig(), RegistryTests

### Community 120 - "ClaudeAgentBrain"
Cohesion: 0.10
Nodes (8): Bridge, ClaudeAgentTests, fake_sdk(), ClaudeAgentBrain, make(), handler(), sub(), repl()

### Community 121 - "CreditsTable"
Cohesion: 0.09
Nodes (8): ledger_with(), TableTests, _clean_pricing(), CreditsTable, _now(), _parse(), pricing_for(), tracked_spend()

### Community 124 - "tap"
Cohesion: 0.19
Nodes (4): ApprovalButtons, tap(), WarningOnTelegram, approval_card()

### Community 127 - "net.py"
Cohesion: 0.25
Nodes (7): _address(), bind_allowed(), came_through_a_proxy(), host_allowed(), is_loopback(), is_tailnet(), peer_allowed()

### Community 128 - "scan_and_redact"
Cohesion: 0.17
Nodes (3): PlainCategoriesTests, SecretsAndCanaryTests, scan_and_redact()

### Community 130 - "rig_on"
Cohesion: 0.18
Nodes (5): decide_when_asked(), rig_on(), Slack, SlackTests, use()

### Community 133 - "ImportTests"
Cohesion: 0.23
Nodes (3): bot_file(), ImportTests, team_file()

### Community 134 - "test_sliceB.py"
Cohesion: 0.06
Nodes (15): Builds, _time_limit(), hm(), BuilderUsage, iso(), JobError, JobStore, new_job() (+7 more)

### Community 135 - "TeamMemory"
Cohesion: 0.20
Nodes (3): _now(), TeamMemory, TeamMemoryError

### Community 136 - "Pairing"
Cohesion: 0.23
Nodes (3): _digest(), Pairing, PairingError

### Community 137 - "router_routes.py"
Cohesion: 0.15
Nodes (15): _confidence(), extract(), _messages(), _norm(), _credits(), _credits_set(), _credits_view(), _extract() (+7 more)

### Community 139 - "test_router.py"
Cohesion: 0.12
Nodes (4): LiveReaders, Opener, _Resp, StubRegistry

### Community 140 - "test_parity_mcp.py"
Cohesion: 0.23
Nodes (5): McpTests, rig_on(), rpc(), StdioBridgeTests, opener()

### Community 142 - "TemplatesRig"
Cohesion: 0.18
Nodes (3): ExportTests, ListAndDetailTests, TemplatesRig

### Community 143 - "artifacts.py"
Cohesion: 0.17
Nodes (12): _add(), _content(), _iso(), _calls_log(), _calls_pending(), _dispatch(), _get(), _iso() (+4 more)

### Community 144 - "validate"
Cohesion: 0.33
Nodes (3): ConfigShape, validate(), validate_daily_backup()

### Community 145 - ".add"
Cohesion: 0.17
Nodes (5): CanaryLeakScanTests, CanaryError, _new_id(), _new_token(), find_canary_leak()

### Community 146 - "GitCodePlugin"
Cohesion: 0.23
Nodes (4): tool(), GitCodePlugin, handle(), tool_name()

### Community 151 - "door_rig"
Cohesion: 0.18
Nodes (5): door_rig(), DoorTests, NotesAndPreferencesStayOffPublicDoors, DiscordTests, split_message()

### Community 152 - "mcp.py"
Cohesion: 0.33
Nodes (4): _endpoint(), _error(), McpServer, _ok()

### Community 153 - "HandoffInbox"
Cohesion: 0.32
Nodes (3): DoorPickupTests, HandoffsWait, HandoffInbox

### Community 154 - "test_parity_music.py"
Cohesion: 0.24
Nodes (4): FakeAnswer, MusicTests, rig_on(), opener()

### Community 158 - "_owner"
Cohesion: 0.18
Nodes (15): allowlist_rows(), _settings(), _view_settings(), _notifications(), _owner(), _reasoning(), _safety(), _safety_view() (+7 more)

### Community 159 - "cmd_queue"
Cohesion: 0.29
Nodes (7): cmd_queue(), edit(), move(), rm(), _number(), PromptQueue, _show()

### Community 160 - "builtin_pager"
Cohesion: 0.20
Nodes (5): BuiltinPagerTests, builtin_pager(), chunk_pages(), page_text(), _PagedHelp

### Community 162 - "test_parity_compress.py"
Cohesion: 0.38
Nodes (3): chatted(), CompressTests, slash()

### Community 163 - "catalog.py"
Cohesion: 0.09
Nodes (11): builtins(), _brains(), Delegation, _get(), _plugin(), _preview(), _put(), _get() (+3 more)

### Community 164 - "extract"
Cohesion: 0.16
Nodes (7): ExtractTests, extract(), _hash_member(), _safe_member(), verify(), ensure_private_dir(), workspace_dir()

### Community 167 - "linux_only"
Cohesion: 0.18
Nodes (5): linux_only(), FakeClock, RouterTests, run(), secrets_with()

### Community 169 - "ClaudeCLIBrain"
Cohesion: 0.14
Nodes (4): flaky(), ClaudeCLITests, ClaudeCLIBrain, clean_env()

### Community 173 - "owner_settings.py"
Cohesion: 0.19
Nodes (6): apply(), apply_backup(), apply_reasoning(), apply_second_look(), apply_standing_preferences(), is_confirmed_free()

### Community 178 - "vault.py"
Cohesion: 0.22
Nodes (8): _aad(), _b64(), _crypto(), _derive(), _header(), shared(), _unb64(), vault_path_for()

### Community 184 - "CreditsError"
Cohesion: 0.36
Nodes (6): CreditsError, _fetch(), _num(), read_deepseek(), read_nanogpt(), read_openrouter()

### Community 192 - "collect"
Cohesion: 0.20
Nodes (4): CollectTests, __init__(), collect(), _telegram_paired()

### Community 199 - "claude_errors.py"
Cohesion: 0.24
Nodes (4): classify_api_error(), classify_cli_text(), classify_transport_error(), _contains()

### Community 200 - "CrewRig"
Cohesion: 0.15
Nodes (4): CrewLoopTests, CrewRig, ConsultApiTests, ConsultTests

### Community 206 - ".__init__"
Cohesion: 0.31
Nodes (5): FakeDispatchHub, _auth_ok(), do_GET(), do_POST(), _send()

### Community 209 - "provider_routes.py"
Cohesion: 0.36
Nodes (7): _check_all(), _check_one(), _get(), _list(), _publish(), _registry(), _resolve()

### Community 212 - "Agent"
Cohesion: 0.08
Nodes (17): GeminiToolCallingTests, Agent, _agent(), _ask_line(), cmd_brains(), cmd_test_chat(), run_turns(), cmd_usage() (+9 more)

### Community 222 - "_start_daily_backup"
Cohesion: 0.22
Nodes (3): WiringTests, _start_daily_backup(), _watch_builds()

### Community 228 - "pii_filter.py"
Cohesion: 0.29
Nodes (5): _luhn_ok(), PIIResult, _redact_cards(), repl(), _redact_dob()

## Knowledge Gaps
- **97 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `SettingsRig` connect `SettingsRig` to `rig_on`, `json`, `FakeProc`, `test_parity_mcp.py`, `Snapshots`, `TemplatesRig`, `ToolContext`, `test_parity_background.py`, `door_rig`, `HandoffInbox`, `git_rig`, `test_parity_music.py`, `test_parity_compress.py`, `rig_with_brains`, `JourneyTests`, `registry`, `.__init__`, `Plugin`, `TeamRig`, `VaultApiTests`, `_rig`, `MemoryApiTests`, `CrewRig`, `ChiefOwnerEditTests`, `test_parity_review_fixes.py`, `tools/commands.py`, `BotSettingsApiTests`, `test_parity_session_cmds.py`, `RelayTests`, `RoutineStore`, `wrote`, `test_sessions_close.py`, `test_parity_notes_prefs.py`, `test_parity_checkpoints.py`, `SafetyTests`, `rig_on`, `rig_on`, `test_parity_prompt_cmds.py`, `jobs_rig`, `test_walkthrough_and_defaults.py`, `RegistryTests`?**
  _High betweenness centrality (0.062) - this node is a cross-community bridge._
- **Are the 41 inferred relationships involving `SettingsRig` (e.g. with `ChatAttachmentTests` and `TaskAttachmentTests`) actually correct?**
  _`SettingsRig` has 41 INFERRED edges - model-reasoned connections that need verification._
- **Should `time` be split into smaller, more focused modules?**
  _Cohesion score 0.061893845882560396 - nodes in this community are weakly interconnected._
- **Why does `locked()` connect `locked` to `time`, `BrainError`, `scheduler.py`, `test_sliceB.py`, `TeamMemory`, `Pairing`, `settings.py`, `calendar.py`, `artifacts.py`, `.add`, `GitPlugins`, `BotError`, `HandoffInbox`, `staging.py`, `Artifacts`, `gmail.py`, `cmd_queue`, `catalog.py`, `ApprovalQueue`, `TaskStore`, `Status`, `team_routes.py`, `templates.py`, `owner_settings.py`, `Plugin`, `UsageLedger`, `ClaudeRouter`, `PluginRegistry`, `people.py`, `PluginError`, `os`, `SlashContext`, `slack.py`, `NodeStore`, `Calendar`, `OwnerSettings`, `RoutineStore`, `ProviderRegistry`, `cmd_connect`, `AuditLog`, `test_parity_checkpoints.py`, `BotFiles`, `Router`, `WebhookStore`, `custom_commands.py`, `CreditsTable`, `DiscordDoor`, `router/__init__.py`, `CanaryStore`?**
  _High betweenness centrality (0.051) - this node is a cross-community bridge._
- **Are the 18 inferred relationships involving `PluginError` (e.g. with `Artifacts` and `ArtifactStore`) actually correct?**
  _`PluginError` has 18 INFERRED edges - model-reasoned connections that need verification._
- **Should `BrainError` be split into smaller, more focused modules?**
  _Cohesion score 0.06637806637806638 - nodes in this community are weakly interconnected._
- **Why does `Builder` connect `Builder` to `Rig`, `os`, `AuditLog`, `test_sliceB.py`, `json`, `ApprovalQueue`, `._watch`, `load_config`, `.__init__`, `Secrets`, `staging.py`, `_start_daily_backup`?**
  _High betweenness centrality (0.030) - this node is a cross-community bridge._