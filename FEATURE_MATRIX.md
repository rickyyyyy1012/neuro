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
