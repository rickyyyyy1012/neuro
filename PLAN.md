# PLAN.md — neuro-chat

## Current Status

**Polish Pass (Phase A & B Complete)**: Folded rolling summary into `system_instruction`, excluded recent turns from semantic retrieval, made `model.default` / `model.fallback` / `thinking_level` hot-reloadable, added clipboard support (`core/clipboard.py`), fixed `Ctrl+C` (copy) vs `Ctrl+Q` (quit), added `F2` copy-last-response, made `SettingsScreen` keyboard-navigable, and added the single `neuro-dark` theme with `icon_set` (`nerd` | `ascii`) and custom braille spinner + blinking streaming cursor.

## Terminal Font & Icon Set

The terminal font is configured in **Windows Terminal** (not by `neuro-chat`).
- Default `[ui] icon_set = "nerd"` uses braille spinner frames (`⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏`), cursor `▌`, and Unicode icons. For best rendering, set your Windows Terminal profile font to a Nerd Font such as **CaskaydiaCove Nerd Font** or **JetBrainsMono Nerd Font**.
- Set `[ui] icon_set = "ascii"` in `config.toml` for plain ASCII glyphs in any font.
- For manual mouse selection across the transcript in Windows Terminal, `Shift+drag` uses Windows Terminal's native selection in addition to in-app `SelectableRichLog` selection + `F2` (copy last response).

- Environment verified: Windows 11, Python 3.15.2 (`C:\Python315\python.exe`).
- Installed packages added in Milestone 2: `google-genai 3.12.0`, `keyring 25.7.0`.
- Workspace root (`c:\Users\Ricardo\Desktop\neuro`) initialized directly as the `neuro-chat` repo root.

## Running the One-Shot Live Check (Manual)

1. Store your API key in the OS credential store:
   ```powershell
   python -c "import keyring; keyring.set_password('neuro-chat','api_key','PASTE_KEY')"
   ```
2. Set `provider = "gemini"` in `config.toml` (or set `$env:GEMINI_API_KEY` for a dev override).
3. Run the guarded live check (spends at most 1 request per UTC day):
   ```powershell
   python scripts/live_check.py
   ```

## google-genai Call Shape (Verified against v3.12.0)

```python
from google import genai
from google.genai import types

client = genai.Client(api_key=api_key)
config = types.GenerateContentConfig(
    system_instruction=system or None,
    thinking_config=types.ThinkingConfig(
        thinking_level=types.ThinkingLevel["MINIMAL"]  # MINIMAL | LOW | MEDIUM | HIGH | XHIGH
    ),
)
stream = client.models.generate_content_stream(
    model=model,
    contents=contents,  # conversation messages ONLY: {"role": "user"|"model", "parts": [{"text": ...}]}
    config=config,
)
for chunk in stream:
    if chunk.text:
        yield chunk.text
```

- `system_instruction` carries the system prompt; `contents` contains ONLY conversation messages with `"assistant"` mapped to `"model"`.
- HTTP 429 / `RESOURCE_EXHAUSTED` is **never retried** — it logs `ok=false` (`error="rate_limited_429"`) and raises `GeminiRateLimitError` (subclass of `GeminiError`).
- Transient network errors (`OSError`, `TimeoutError`, `ConnectionError`, etc.) retry at most once before logging `ok=false` and raising `GeminiError`.

## Milestone 1 Plan & Checklist

1. Confirm empty workspace and Python environment.
2. Create repo scaffold (`providers/`, `core/`, `ui/`, `tests/`, `memory/`, `logs/`), `pyproject.toml`, `config.toml`, `.gitignore`.
3. Write `AGENTS.md` and `PLAN.md`.
4. Implement `core/config.py`, `providers/base.py`, `providers/fake.py`, `ui/chat.py`, and `app.py`.
5. Write tests:
   - `tests/test_fake_provider.py`: verifies `LLMProvider` interface contract (yields non-empty chunks, completes, respects delay).
   - `tests/test_chat_ui.py`: headless Textual smoke test using `app.run_test()` that submits a message and asserts streamed output and counter update.
6. Run `python -m pytest` and verify everything passes.

## Design Decisions

1. **Repo root placement**: Project files live directly in the workspace root (`neuro/`) rather than a nested `neuro-chat/` subdirectory so `python -m app` and `python -m pytest` work immediately from the workspace root.
2. **Dependency groups**: `pyproject.toml` keeps runtime dependencies minimal (`textual`, `tomli-w`) and places `dev`, `gemini`, and `memory` dependencies in optional extras so the MVP stays lightweight.
3. **Message schema**: `LLMProvider.stream_chat(messages, system)` accepts `Sequence[dict[str, str]]` with `"role"` (`"user"` or `"assistant"`) and `"content"` keys, plus `system: str`. Simple, provider-agnostic, easy to serialize to `memory/recent.jsonl`.
4. **Live streaming in RichLog**: `RichLog` is append-oriented; to stream tokens smoothly on a single assistant response line/block without duplicating lines, `ui/chat.py` tracks the active response buffer in a dedicated streaming `Static` widget while streaming, then commits the finished message into `RichLog` and clears the streaming widget. This keeps the transcript clean, scrollable, and flicker-free.
5. **Request counter**: Displayed in a compact bottom status bar next to the key-hint footer (placeholder counter incremented per submitted turn in Milestone 1; real API/TPM tracking lands with `core/telemetry.py`).
6. **Spinner**: `LoadingIndicator` is shown inside a compact status strip while waiting for the first chunk and during streaming, then hidden when the stream completes.
7. **Config models**: Model names (`gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`) and `thinking_level` (`MINIMAL`) live exclusively in `config.toml` and are read via `core/config.py`.
8. **Testing setup**: `asyncio_mode = "auto"` in `pyproject.toml` so async provider tests and Textual `run_test()` smoke tests run without boilerplate decorators.

## What Exists (Milestone 1)

- `pyproject.toml`, `config.toml`, `.gitignore`
- `AGENTS.md`, `PLAN.md`
- `core/config.py`: TOML config dataclass loader and saver (`tomllib` / `tomli-w`)
- `providers/base.py`: `LLMProvider` abstract base class (`async def stream_chat(self, messages, system) -> AsyncIterator[str]`)
- `providers/fake.py`: `FakeProvider` yielding fixed multi-chunk streaming responses with async delay
- `ui/chat.py`: Textual `ChatApp` with `RichLog` transcript, streaming preview widget, `LoadingIndicator` spinner, bordered `Input`, and status bar with request counter
- `app.py`: entry point (`python -m app`)
- `tests/test_fake_provider.py`, `tests/test_chat_ui.py`

## Deliberately Deferred (Not in Milestone 1)

- `providers/gemini.py` (real Gemini API integration — no external API calls yet)
- `core/telemetry.py` (`logs/requests.jsonl` logging, token estimation, RPM/TPM tracking)
- `core/memory.py` (SQLite + `sqlite-vec`, `memory/recent.jsonl`, `memory/summary.md`, `all-MiniLM-L6-v2` embeddings)
- `ui/settings.py` (in-app settings menu, model/thinking-level editor, keyring API key prompt)
- Voice, avatar, and local-model fallback

## Roadmap (Next Milestones)

### Milestone 2 — Gemini Provider & Telemetry
- Implement `core/telemetry.py` to log timestamp, model, estimated input tokens, latency, and success/failure to `logs/requests.jsonl`.
- Implement `providers/gemini.py` using `google-genai` (`client.models.generate_content_stream`), `keyring` (service `"neuro-chat"`), and `GEMINI_API_KEY` env override.
- Enforce the ~15K token prompt budget before sending requests.
- Add unit tests mocking the Gemini client (still zero network calls).
- Wire provider selection in `app.py` from `config.toml` with automatic fallback to `gemini-3.1-flash-lite` on transient errors.

### Milestone 3 — Persistent Memory
- Implement `core/memory.py` with `memory/recent.jsonl`, `memory/summary.md`, and SQLite + `sqlite-vec`.
- Integrate local `sentence-transformers` (`all-MiniLM-L6-v2`) for zero-cost embeddings.
- Assemble context window within the ~15K token budget.

### Milestone 4 — In-App Settings Menu
- Implement `ui/settings.py` as a Textual modal/screen.
- Allow editing model, `thinking_level`, personality system prompt, and provider via `tomli-w`.
- Allow saving/updating the Gemini API key directly into OS `keyring` (never into `config.toml`).

### Future Milestones
- Local model fallback
- Voice I/O (done: in Discord calls)
- ~~Visual presentation: the companion orb~~ (built, then removed in Phase 10)

## UI Rebuild Decision (2026-12-20)

The ui/ module will be rebuilt from scratch in a future Claude Code session.
The last polish pass regressed the visual UI; rather than fix forward, we
are keeping the current code as reference only and rebuilding the interface.

What stays (do NOT rebuild):
- providers/ (Gemini, Fake, base interface)
- core/ (config, memory, telemetry, clipboard)
- config.toml, app.py
- tests/ — these document behavior contracts and act as the spec for the
  rebuild (keybindings, memory integration, clipboard, settings hot-reload)

What gets rebuilt:
- ui/chat.py (main screen, streaming, spinner, cursor)
- ui/settings.py (settings modal, keyboard navigation)
- ui/theme.py (theme registration and palette)
- Any new .tcss style files

Keybindings to preserve in the rebuild (from tests + footer):
- Ctrl+V / right-click on input: paste
- Ctrl+C / right-click on output (when selection exists): copy selection
- F2: copy last assistant response
- Ctrl+L: clear chat
- F1: open settings modal
- Ctrl+Q: quit  (Ctrl+C no longer quits — it copies)
- Settings modal: Up/Down/Tab navigate; Enter advances / opens / toggles /
  presses; Escape cancels

Constraints to respect in the rebuild:
- Textual 8.2.8 (installed version)
- ~~Single theme "neuro-dark", no theme picker~~ superseded: three themes approved (see below)
- [ui] icon_set supports "nerd" and "ascii"
- Streaming must remain flicker-free
- Memory context injection happens before each stream

Do not implement the rebuild now.

### Rebuild done (2026-12-20)

- `ui/chat.py`: `ChatApp` (header, `TranscriptLog` #chat-pane, #stream-view, #activity,
  bordered #input-box with `PasteInput` #chat-input, #status-bar, #key-hints).
  Streaming runs in an exclusive async worker; the live reply renders in #stream-view
  and is committed to the append-only log when done (flicker-free). The transcript is
  kept as `Entry` objects so it re-renders on theme change and resize.
- `ui/settings.py`: `SettingsScreen` modal, fully keyboard-driven (priority Up/Down
  bindings that `SkipAction` inside TextArea / open Select; Enter on Input advances;
  Ctrl+S saves; Esc cancels and reverts the live theme preview).
- `ui/theme.py`: themes `midnight` (default), `mono`, `amber`; icon sets `nerd` / `ascii`.
- `[ui] theme` added to `config.toml` and `core/config.py`.
- Restart-required: `[app] provider`, `[memory] embedding_model`. Everything else hot-reloads.
- `app.py` now always constructs `MemoryStore` so memory can be enabled live.

## Chat History + PT Quota Day (2026-12-20)

- `today_ok_count()` now counts since the most recent midnight **America/Los_Angeles** (Gemini free-tier
  reset), not UTC. `tzdata` added to runtime deps (Windows has no IANA data). There is no public
  remaining-quota endpoint; 429 is the only real signal; quota is per project, not per key.
- `core/history.py` (`ChatHistory`): `history/<chat_id>.jsonl`, first line `{"type":"meta","id","title",
  "created_at"}`, then `{"ts","role","content"}` per message. `updated_at`/`message_count` are derived
  from the file. Ids: `YYYY-MM-DD-HHMM`, `-2`, `-3`… on same-minute collisions. Default title "New chat";
  the first user message sets it (≤50 chars, word boundary). No LLM titles.
- Active chat: `history/last.json` (`{"chat_id": ...}`); startup resumes it, else the most recently
  updated chat, else creates one. Empty chats are dropped when you leave them.
- Memory scoping: on every chat switch (startup, F4 open, Ctrl+N/Ctrl+L) the UI rewrites
  `memory/recent.jsonl` with the active chat's last `recent_buffer_size` turns; `MemoryStore.add_turn`
  keeps appending to it as usual. `summary.md` and `vectors.db` stay global (long-term memory).
  `core/memory.py` is unchanged.
- Legacy: on first start with an empty `history/`, an existing `memory/recent.jsonl` is imported into a
  chat titled "Legacy" (not discarded).
- UI: `ui/history.py` `HistoryScreen` on F4 (Up/Down, Enter open, Esc close, N new, R inline rename,
  D then D/Y delete). Enter is refused with a "Streaming in progress" toast while a reply streams.
  `Ctrl+N` starts a new chat. Header shows the active chat title.
- `ChatApp(history=None)` keeps chats in memory only (used by older tests); `app.py` passes `ChatHistory()`.

### Follow-up fixes (2026-12-20)

- **Ctrl+L = new chat.** Its original meaning was "clear chat", i.e. drop the conversation context
  and start fresh. With persistent history that is exactly a new chat, so Ctrl+L is bound to the same
  action as Ctrl+N (`action_new_chat`): the old chat stays in `history/`, the transcript and live
  messages reset, and `memory/recent.jsonl` follows the new (empty) chat. There is no separate
  "clear display only" action any more. Footer: `^N/^L new chat`.
- **Failed replies.** The user turn is written to the chat's history file *together with* the
  assistant reply, and only when the reply succeeds (option b: a failed request never lands on disk).
  On failure the user message is also removed from the live message list, and `MemoryStore.add_turn`
  never ran, so history, live context and memory agree. The transcript still shows the message and
  the error so the user can see what happened. Empty replies are treated the same way.
- **Old-chat continuation** is covered end-to-end: opening an old chat via F4 and sending a message
  sends that chat's recent turns to the provider; restarting with a saved `history/last.json` resumes
  that chat and rebuilds `recent.jsonl` (last N turns) before the first message.

## Phase 10: orb and local STT removed (2026-12-22)

Discord (text + voice) is the main interface, the terminal is for debugging and as a fallback. The Electron window
(`orb/`), the STT sidecar (`stt/`), F6 and their config are gone. The layout, the new activity signal for proactive turns
and what moved where are in HANDOFF.md.

The "Companion Orb" sections below are **history**. Of what they describe, only this is still in use: the brain (without
`emotion` and `sfx`), mood, quota, idle, Fish TTS, and the service that grew out of `core/orb_server.py`.

## Companion Orb — Phase 1: backend + local service (2026-12-20) — backend kept, orb removed in Phase 10

No GUI/Electron/JS yet. Everything is tested offline (FakeBrain, mocked SDK client, mocked aiohttp session).

### New config (`config.toml`, `core/config.py`)
`[companion] enabled, max_reply_chars=300, max_output_tokens=512, port=8765` ·
`[tts] model="s3-pro-free", voice_id="", format="mp3", timeout_s=20` ·
`[quota] daily_limit=500, reserve_for_user=100` ·
`[idle] sleepy_after_s=300, asleep_after_s=600, proactive_min_s=180, proactive_max_s=420,
proactive_max_per_hour=2, screen_checkin=false` · `[sfx] enabled=true`.
(`max_output_tokens`, `port`, `screen_checkin` are additions beyond the original spec list.)

### google-genai 3.12.0 JSON call shape (`GeminiProvider.generate_json`)

```python
from google.genai import types
T = types.Type
schema = types.Schema(
    type=T.OBJECT,
    properties={
        "reply": types.Schema(type=T.STRING),
        "emotion": types.Schema(type=T.STRING, enum=["neutral","happy","smug","annoyed","surprised","thinking","sleepy"]),
        "sfx": types.Schema(type=T.STRING, enum=["none","pop","blip","vine_boom"]),
        "mood_delta": types.Schema(type=T.OBJECT, properties={
            "energy": types.Schema(type=T.NUMBER, minimum=-0.2, maximum=0.2),
            "mischief": types.Schema(type=T.NUMBER, minimum=-0.2, maximum=0.2)},
            required=["energy","mischief"], property_ordering=["energy","mischief"]),
        "new_memory": types.Schema(type=T.STRING, nullable=True),   # nullable = `nullable=True`
    },
    required=["reply","emotion","sfx","mood_delta","new_memory"],
    property_ordering=["reply","emotion","sfx","mood_delta","new_memory"],
)
config = types.GenerateContentConfig(
    system_instruction=system_instruction,
    response_mime_type="application/json",
    response_schema=schema,
    thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel[cfg.model.thinking_level]),
    max_output_tokens=cfg.companion.max_output_tokens,
)
response = client.models.generate_content(model=model, contents=contents, config=config)  # via asyncio.to_thread
data = response.parsed if isinstance(response.parsed, dict) else json.loads(response.text)
```

- `contents` are dicts; an image is an extra part on the last user turn:
  `{"inline_data": {"mime_type": "image/png", "data": <bytes>}}` (`providers.gemini.attach_image`).
- 429: no retry, logs `ok=false error=rate_limited_429 source=<source>`, raises `GeminiRateLimitError`.
  Transient network error: one retry, on `[model] fallback` if set. Non-object JSON: logs `invalid_json`, raises `GeminiError`.
- `stream_chat` is unchanged.

### Modules
- `core/telemetry.py`: `log_request(..., source="chat")` adds a `source` field; `count_by_source(day=None, *, path, now)`
  -> `{source: ok_count}` for a PT quota day (entries without `source` count as `"chat"`). `today_ok_count` unchanged.
- `core/quota.py` `QuotaGuard`: `remaining()`, `can_proactive()` (remaining > reserve), `proactive_spent_today()`.
- `core/mood.py` `MoodState(energy, mischief, updated_at)` -> `memory/mood.json`; decay 0.03/h toward 0.5.
- `core/tts.py` `FishTTS`: key from `FISH_API_KEY` or keyring `("fish-audio","api_key")`. 429 -> sleep 1.5 s, retry once,
  then `TTSRateLimited`; other statuses -> `TTSError` with the status only. TTS calls log to
  **`logs/tts_requests.jsonl`** (source `tts`), not `requests.jsonl`, so they don't count against the Gemini quota.
- `core/persona.py`: `COMPANION_SYSTEM_PROMPT`, `build_system_instruction(mood, now, summary, max_reply_chars=)`.
  The prompt is the "Neuro" persona (matte-black orb, sharp-tongued, JSON-only). `build_system_instruction`
  appends `[Limits] reply is at most N characters` (from `[companion] max_reply_chars`), mood, local time
  and summary after it.
- Emotions (exactly 7, in order): neutral, happy, smug, annoyed, surprised, thinking, sleepy.
- `core/brain.py` `CompanionBrain`: `companion_turn(user_text, chat_id=None, image=None)`,
  `proactive_turn(seed_text, chat_id=None)`. Default chat = most recent chat titled **"Companion"** (created on
  first use), so the orb does not interleave with TUI chats. Contents order: `[Memory]` facts turn (facts sorted
  before turns), last 12 chat messages, current message (+image). History/memory/mood are only written after
  a valid reply. Memory is called inline (its sqlite connection is thread-bound). `MemoryStore.add_turn` is
  **not** called for orb turns (the TUI owns `recent.jsonl`); only `add_fact` with exact-string dedupe
  (`MemoryStore.has_fact`, new helper).
- Validation (`parse_and_validate`): reply whitespace-collapsed, non-empty (else `BrainValidationError`),
  truncated at a word boundary to `max_reply_chars`; emotion not in the 7 -> `neutral`; sfx not in the 4 -> `none`;
  mood_delta each clamped ±0.2 (invalid -> 0); new_memory trimmed, empty/"null" -> None.
- Vocal cue limits (`enforce_cues`, run in `_turn` after validation, before save/return): `build_contents` strips
  cues from past text, so the model cannot count its own laughs and code does it. [laugh] is dropped if any of the
  last 3 stored assistant replies in that chat has one (never consecutive, max 1 in 4); then only the first
  remaining cue is kept. The enforced reply is what is saved, returned and spoken; older history is never rewritten.
  A reply that was only a stripped cue becomes `"..."`: chosen over regenerating because a retry costs a
  second Gemini request and more latency. Missing/unreadable chat file -> stderr warning, treated as empty history.
- `core/idle.py` `IdleController`: float-second clock; `tick()` hints `drift` (->SLEEPY), `sleep` (->ASLEEP),
  `wake` (->AWAKE), `blink` (every 3–8 s awake); cursor ≥ 50 px/s counts as activity. `maybe_proactive()` needs
  not-asleep, cooldown (uniform min..max), < per-hour cap, `quota.can_proactive()`; seeds rotate over 11 seed
  texts in 4 kinds (screen_checkin only if enabled), never one of the last 4; state in `memory/idle_state.json`.
- `core/orb_server.py` `OrbServer` (127.0.0.1 only, random `secrets.token_urlsafe(32)` per start; token via
  `?token=` or `Authorization: Bearer`): `GET /health` (open), `GET /ws` (401 before upgrade on bad token; one chat
  at a time server-wide, extra -> `{"type":"error","error":"busy"}`), `GET /tts/{id}` (token required; 404 unknown;
  cached after first synth; upstream task cancelled when the client disconnects), `POST /proactive/test` (token;
  broadcasts to all sockets). `python -m core.orb_server` prints `{"event":"ready","host","port","token"}`.
- `core/orb_fakes.py`: `FakeBrain`, `FakeTTS`; `scripts/orb_server_check.py` proves WS + /tts offline.

### Deferred to Phase 2
- Electron shell, WebAudio pop/blip, `assets/sfx/vine_boom` (user-supplied).
- Automatic idle/proactive loop in the server (needs cursor/interaction input from the shell); today only
  `/proactive/test` triggers one. Screen capture for `screen_checkin`.
- A live Gemini/Fish check script (no real calls were made in Phase 1).

## Companion Orb — Phase 3: live wiring (2026-12-20) — REMOVED in Phase 10

Terminal F6 → `core/orb_launcher.OrbSession` → `python -m core.orb_server` → `ORB_READY port=P token=T`
→ Electron (`ORB_PORT`, `ORB_TOKEN`) → WS chat, Fish TTS with amplitude, screenshot vision. No real
Gemini/Fish calls were made; everything is tested with mocks or the `--fake` server.

- **Ready line**: `ORB_READY port=<PORT> token=<TOKEN>` (stdout, flushed). A human line goes to stderr.
  `--port N` / `--fake` CLI flags; `--fake` = FakeBrain/FakeTTS.
- **/status** (token): `{ok_count, daily_limit, remaining, mood}`. `/tts/*` and `/status` send
  `Access-Control-Allow-Origin: *` because the renderer is a `file://` page.
- **Launcher**: spawns the server with stdout/stderr PIPE (both drained afterwards so the pipes
  never block; the last 40 stderr lines go into `OrbLaunchError`). Electron gets DEVNULL so it cannot
  scribble on the Textual screen. Electron binary = `orb/node_modules/electron/dist/electron.exe`
  (from `path.txt`). `.bin/electron.cmd` does run under `create_subprocess_exec` (verified), but it is
  a `cmd → node cli.js → electron.exe` chain; terminating it would orphan the window. Exit: terminate
  Electron, then the server (3 s grace, then kill); ProcessLookupError is swallowed.
- **TUI**: F6 `action_pop_out` runs the session in an exclusive `orb` worker; the input is disabled with
  a banner; on exit the input re-enables and the counter refreshes. `action_quit` cancels and awaits the
  orb worker first, so Ctrl+Q always runs `__aexit__`.
- **Electron**: `ws_client.js` (reconnect 1/2/4/8/10 s), `audio.js` (fetch → blob → Audio →
  MediaElementSource → Analyser fft 256 → RMS → EMA → `--amp`; speechSynthesis fallback without
  `[cues]`), `screenshot.js` (desktopCapturer 1920×1080 primary display → PNG base64, resized to
  1280 wide if > 5 MiB), per-emotion `--glow-color`. `fake_feed.js` only runs with `--fake`.
- **Deferred**: proactive idle loop (Phase 4), the settings panel, a real `vine_boom` file,
  parent-death watchdog (the server/Electron outlive a hard-killed terminal).

## Companion Orb — Phase 4: proactive loop, watchdog, orb settings (2026-12-20) — orb parts removed in Phase 10

### New config
`[companion] orphan_timeout_s = 30` · `[idle] scheduler_interval_s = 30, quiet_after_s = 45` ·
`[orb] theme = "midnight", muted = false` (new section, written only by the orb).

### Proactive scheduler (`core/orb_server.py`)
- `OrbServer(..., idle=IdleController, quota=QuotaGuard, clock=time.time, config_path=...)`.
  `start(background=True)` runs `_scheduler_loop` (every `scheduler_interval_s`) and `_watchdog_loop`;
  tests pass `background=False` and call `scheduler_tick(now)` / `watchdog_check(now)` directly.
- `scheduler_tick`: needs a connected client → ticks the IdleController (broadcasts `{"type":"idle","state"}`
  on change) → skips if a chat is in flight, the orb is hovered/in use, or the last orb chat ended less than
  `quiet_after_s` ago → `IdleController.maybe_proactive(now, QuotaGuard)`, which enforces not-asleep,
  cooldown (`proactive_min_s..max_s`), `proactive_max_per_hour` and `QuotaGuard.can_proactive()`
  (`remaining() > reserve_for_user`) → `brain.proactive_turn(seed, image=...)` (telemetry `source="proactive"`)
  → broadcast `{"type":"proactive","id","reply","emotion","sfx","mood","source":"proactive"}`.
  `/proactive/test` now uses the same `proactive` type.
- `memory/idle_state.json` adds `last_proactive_at`; on restart `next_proactive_at` is at least
  `last_proactive_at + proactive_min_s`. `IdleController.last_seed` tells the server the seed's kind.
- Activity feed: `{"type":"activity","last_interaction_ms","cursor_speed","orb_hovered"}` from
  `orb/renderer/idle_feed.js` every 5 s. `last_interaction_ms` = ms since the cursor last moved (≥ 2 px,
  anywhere on screen) or the orb was used. It drives `IdleController.tick()`; activity time only moves forward.

### Screen check-in (opt-in, `[idle] screen_checkin`, default false)
When on, `screen_checkin` seeds join the rotation; picking one makes the server send
`{"type":"request_screenshot","id"}` to one renderer, which answers `{"type":"screenshot","id","ok",
"image_b64"?,"image_mime"?}` (main-process `capture-screen`, orb hidden ~120 ms). Timeout 10 s, failure or
`ok:false` → the turn goes ahead text-only. `CompanionBrain.proactive_turn` gained an optional `image`.

### Watchdog
- Server: once a client has connected, `orphaned` is set after `orphan_timeout_s` with no client.
- Parent death: the launcher spawns the server with `--parent-pipe` and a stdin pipe it never writes;
  a daemon thread (`watch_parent_pipe`) sets `orphaned` on EOF. (a) alone could not catch a hard-killed
  terminal, because Electron and the server stay connected to each other.
- Electron: `ws_client.createClient({giveUpMs: 60000})` stops retrying and calls `popback()` (app.quit)
  once the server has been unreachable for ≥ 60 s (checked on each failed reconnect, so 60–70 s).

### Orb settings panel
`orb/renderer/settings_panel.js`: theme (midnight/mono/amber: orb UI colours only, the orb and eyes do
not change), voice mute, orb size reset (`reset-size` IPC → 320 px around the current centre), F1 hint.
Keys: Up/Down/Tab move, Enter/Space change, Left/Right theme, Esc closes. WS `settings_get` /
`settings_set` → `core.config.save_section("orb", ...)` (touches only `[orb]`). The TUI reloads
`config.orb` when the orb closes so an F1 save cannot write stale `[orb]` values back.

### Fix: orb chat replies hung after Phase 4
The first `--parent-pipe` watchdog blocked a thread in `stdin.read()`. On Windows a pending
synchronous read on stdin also blocks every `CreateProcess` that inherits the std handles, so the
live server's first subprocess (spawned while importing the embedding model) hung and chats never
reached Gemini. `watch_parent_pipe` now polls `parent_pipe_closed()` (`PeekNamedPipe`, POSIX `select`)
once a second and never leaves a read pending. Regression tests: `tests/test_orb_reply_regression.py`
(subprocess while watching, launcher-style WS chat → reply → `/tts`, real renderer e2e via
`orb/e2e/reply_smoke.js`), `orb/test/reply_regression.test.js`. Bubble/speech decisions live in
`orb/renderer/messages.js`; a reply arriving while the settings panel is open closes the panel.

### Not done / deferred
- Item 6 ("polish from manual F6 test") had no issues filled in: nothing changed for it.
- No Fish Audio key is configured: `/tts` returns 502 and the orb uses the system voice fallback.
- Real `vine_boom` file.
- Manual check still pending: idle 3–5 min → proactive fires (pulse + dashed italic bubble).

## Companion Orb — Phase 4.5: voice id in F1, no orb text box (2026-12-20) — orb parts removed in Phase 10

- **Terminal is the only text chat surface.** The orb's text box and its `✎` button are gone; the orb
  never sends a typed `{"type":"chat"}`. The screenshot button stays: it is still a chat, with
  `image_b64` and the prompt "Look at my screen.". Hover bar: Mute, Screenshot, Pop-back, Settings.
- **Fish voice:** the model is `s3-pro-free` (fixed, sent as the `model` HTTP header); the voice choice is
  Fish's `reference_id`, configured as `[tts] voice_id`. F1 settings has "Fish voice ID (optional)"
  (Voice section; Enter moves on, Ctrl+S / Save saves, like the other fields). Blank = no `reference_id`
  = Fish default voice. `FishTTS` reads `voice_id` on every call; the orb server loads `config.toml` at
  each F6, so a new voice is used from the next orb session.
- **No avatar phase.** Decision: keep the ball. The former Phase 5 (VRM/Three.js avatar) is dropped.

### Future (not implemented)
Click on the orb → listening pulse (colour A) → thinking (colour B) → speaking (the existing amplitude
visuals). This belongs with TTS/voice-driven interaction, later.

## Phase 7a: always-on companion service + Discord text bot (2026-12-22)

The orb, its microphone, F6, `speak_to` and `--shutdown-on-last-client` mentioned below were removed in Phase 10.

- `core/orb_server.py` is now `core/companion_service.py` (`OrbServer` -> `CompanionService`). It runs until
  Ctrl+C. The parent-pipe watchdog is gone. The last-client watchdog only runs with
  `--shutdown-on-last-client` (F6 passes it when it has to start the service itself), or with
  `[service] shutdown_on_last_client = true` / `persistent = false`.
- **Discovery:** the token is new at every start, so the service publishes port + token in
  `memory/service.json` (gitignored). `core/service_link.py` reads it and checks `GET /health`.
- **Mic:** in always-on mode the STT sidecar runs only while an orb is connected (3 s grace for reconnects).
- **Routing:** voice -> `both`; screenshot, proactive, discord -> `all`; terminal -> `terminal`. Terminal turns
  are still mirrored to Discord (user decision): the service sends `user_message` to Discord clients, and the
  bot posts it and the reply unless `[discord] mirror_terminal = false`.
- **Terminal:** attached at startup or at F6 if a service is found. F1 / F4 / Ctrl+N work while attached and are
  refused only while the orb is open. If the service stops, the terminal goes back to local mode.
- **Bot:** `discord_bot/` (`Bridge` = logic, `NeuroBot` = discord.py wiring, `ServiceClient` = WS + reconnect).

### Phase 7a.5: attribution and replies (2026-12-22)

- **Attribution:** terminal-typed messages are posted as `**<owner_name> (terminal)** — text`
  (`[discord] owner_name`, loaded in `discord_bot/config.py`).
- **Replies:** a Discord Reply sends `reply_to` = `{message_id, author_name, is_from_bot, content}` in the chat
  payload. `core.brain.reply_prefix` puts it in front of the user's text in the prompt; history stores only the
  text. A reply to a mirrored terminal line counts as the owner's message, not the bot's.
- **Emoji (Phase 7a.6):** `core/emoji.py` strips emoji by code point range before Fish Audio; `orb/renderer/audio.js`
  has the same ranges for the system voice. A user reaction is a chat turn with source `discord-reaction`
  (`display` all, `speak` false). The brain's `react` field (nullable) becomes a Discord reaction on the user's
  message; the bot remembers the last 20 by request id.
- **Voice send (Phase 7b):** `discord_bot/voice.py` (`VoiceController`) joins self-deafened and plays `/tts/<id>`
  through ffmpeg. The bot reports `voice_state`; `CompanionService._speak_to` picks the speaker per reply
  (`speak_to`: `orb` and/or `discord`). Terminal-typed turns always go to the orb. The echo guard only pauses the
  mic when the orb itself speaks. The bot has its own Python 3.12 venv because of davey (see HANDOFF).
- **Channels and speakers (Phase 8a):** `[discord] channels` maps channel ids to chat titles, resolved in
  `CompanionBrain.companion_turn` for Discord turns. `speaker` travels in the chat payload and becomes the last
  line of the system instruction; it is never saved. `discord_bot/screen.py` captures the primary monitor for
  `/screenshot` and the trigger phrases, for the owner only. Not done: per-speaker memory.
- **Voice receive (Phase 8b):** `discord_bot/voice_receive.py` listens in the call (voice_recv raw frames, own E2EE
  decrypt, energy segmenter, faster-whisper `base.en` on the CPU) and sends chat turns with source `discord-voice`.
  Not done: barge-in, per-speaker memory.
- **Phase 9:** per-speaker memory (`speaker_id` in `vectors.db`), `/watch` (`discord_bot/watch.py`, `[watch]`), the tray
  launcher `neuro_tray.pyw`, and the orb's mic paused while the bot is in a call. Details in HANDOFF.
- **Phase 15:** the service runs in its own Python 3.12 venv (`service/setup.ps1`), because fastembed does not install on 3.15.
- **Phase 14:** `fastembed` replaces sentence-transformers (not on Python 3.15, see HANDOFF), Whisper is loaded only during
  a call, and hosted mode (`deploy/hosted.md`, `start_hosted.sh`, `requirements-hosted.txt`). Not tried on a real host yet.
- **Phase 16:** auto voice follow (`discord_bot/voice_follow.py`, `[discord] auto_voice`, `/autovoice`). Not checked in a real call.
- **Phase 17:** eight features as plug-ins (`core/features/`, `discord_bot/features/`): reminders, diary, `/search`, `/doc`, the brain
  dashboard, self-learning memory, tones and the roleplay cast. Details in HANDOFF and `FEATURE_MATRIX.md`.
- **Phase 20:** tones removed again; `/search` uses LangSearch and one ordinary Gemini call instead of Google Search grounding.
- **Phase 21:** slash commands and their answers are written into the channel's chat (`discord_bot/command_log.py`).
- **Phase 22a:** the `/brain` page is a 3D cloud of memories (three.js, vendored) with tabs, search and a drawer; `/brain/data` has a
  new shape.
- **Phase 22b:** polish of that page: shaped cloud, stronger edges, entrance, Enter in the search flies to the best match. The rest
  (light along the edges, bloom, timeline, focus on one person) came in Phase 23.
- **Phase 23:** voice notes, `/say`, the daily brief, `/mood`, `/note`, private reminders, brain page v2, and tools. Shape of a turn with
  tools: every `generate_content` has `tools` + `response_schema` + `response_mime_type`; function calls are run and sent back as
  `function_response` parts after the model's own content; at most `[tools] max_rounds` rounds, then one request with mode NONE. The first
  answer without calls is the brain's usual JSON, whose schema did not change. Deferred: a screenshot tool, unpin, `/note remove`.
- **One-click launcher:** `neuro.cmd` runs `launcher.py`: the terminal chat with the service and the bot hidden
  behind it, stopped together (see HANDOFF).
- **TODO:** post terminal messages through a webhook so they look like a real user message. It needs the
  Manage Webhooks permission, and `Bridge.on_message` / `_reply_to` must recognise our own webhook.
