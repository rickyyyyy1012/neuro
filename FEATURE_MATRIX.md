# Feature matrix: batch 6 (`feat/ultracode-batch-6`)

All six are done (2026-12-23). A-E were built in parallel worktrees, F after them. Merge order: B, A, D, C, E, then F. Shared files (`core/config.py`,
`core/companion_service.py`, `discord_bot/bot.py`, `core/brain.py`, `core/persona.py`, `core/history.py`, `core/memory.py`, `providers/gemini.py`,
`core/telemetry.py`, both `_registry.py`, the docs and `config.toml`) are edited by the lead only.

| # | Feature | Owner modules | Shared files the lead edits | Acceptance tests |
|---|---|---|---|---|
| A | Voice notes | `discord_bot/features/voice_notes.py`, `discord_bot/voice_receive.py` (Whisper only) | bot registry | chat payload, size cap, other files ignored, failed transcription |
| B | /say | `core/features/tts_say.py`, `discord_bot/features/tts_attach.py` | both registries | route validation, error mapping, upload |
| C | Daily brief | `core/features/daily_brief.py` | core registry, backups | due time, once a day, content, payload |
| D | Small commands | `discord_bot/features/misc_cmds.py`, `core/features/persona_notes.py`, `discord_bot/features/reminders.py`, `core/features/reminders.py` | bot registry, `core/brain.py`, `core/persona.py` | mood, notes add/list/cap, private reminder |
| E | Brain page v2 | `core/features/brain_ui.py`, `core/features/brain_ui_assets/`, `core/features/consolidation.py` (pins only) | none | actions and undo, superseded facts stay out, timeline (Node) |
| F | Tool calling | `core/tools.py`, both `reminders.py` (the inbox) | `core/brain.py`, `core/persona.py`, `providers/gemini.py`, `core/telemetry.py`, `core/companion_service.py` | rounds, limit, errors, guests, every tool |

Scaffold (Wave 0): the config sections; `FeatureContext.tts`, `.listening`, `.announce`; `CompanionService.announce` and the source `brief`;
`NeuroBot.add_listener`, `Bridge.listens_to`, `Bridge.on_message(said=, attachments=)`; `ServiceClient.post_for_audio`; `reminders.read_pending`.

# Feature matrix: the 8-feature batch (`feat/ultracode-8-features`)

All eight are done (2026-12-23). Merge order was the row order, except that 7 and 8 were finished before 6. Rows 1-4 were built in parallel worktrees, 5-8 one after the other. Shared files are
edited by the lead only; every feature has its own module in `core/features/` and/or `discord_bot/features/`.

| # | Feature | Owner modules | Shared files the lead edits | Acceptance tests |
|---|---|---|---|---|
| 1 | Reminders | `core/features/reminders.py`, `discord_bot/features/reminders.py` | bot registry, backups | parser, persistence, due firing, restart, cap |
| 2 | Diary | `core/features/diary.py`, `discord_bot/features/diary.py` | both registries, backups | mocked model, file creation, idempotency |
| 3 | /search | `core/features/web_search.py`, `discord_bot/features/web_search.py` | both registries | mocked LangSearch and model (Phase 20), no result, errors, owner only |
| 4 | Doc RAG | `core/features/doc_rag.py`, `discord_bot/features/doc_rag.py` | both registries, backups | chunking, DB isolation, retrieval, unsupported file |
| 5 | Brain dashboard | `core/features/brain_ui.py`, `core/features/brain_layout.py`, `core/features/brain_ui_assets/` | core registry, `core/mood.py`, `neuro_tray.pyw` | data shape, auth, layout, edges, derived events, empty and legacy DB, page logic (Node) |
| 6 | Self-learning | `core/features/consolidation.py`, `core/features/guest_summary.py`, `core/learned.py` | `core/memory.py`, `core/brain.py`, `core/persona.py`, core registry, backups | migration, applying a pass, ranking, decay, guest summaries, curiosity, one run a day |
| 7 | Voice variety (removed in Phase 20) | none | `core/brain.py`, `core/persona.py`, `core/tts.py`, `core/companion_service.py` | schema, tone picks the voice, fallback |
| 8 | Roleplay cast | `core/features/cast.py` | `core/brain.py`, `core/persona.py`, `core/companion_service.py` | cast parsing, prefix strip, voice mapping, fallback |

Scaffold (Wave 0): the two `_registry.py` files, the config sections, `GeminiProvider.generate_text` (plain text), `MemoryStore.embed`, `NeuroBot.add_loop`.
