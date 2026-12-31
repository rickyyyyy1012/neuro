# HANDOFF — how Neuro works

Read this first in a new session, then only the files that your task needs. Rules are in `AGENTS.md`, what happened when is in
`docs/history.md`, and what a command or setting does for the user is in `discord_bot/README.md`. The docstring of
`core/companion_service.py` has the whole WebSocket and HTTP protocol; those of the two `_registry.py` files have the plug-in contracts.

## How it fits together

```
neuro.cmd      -> launcher.py: service and bot hidden, terminal chat in front
neuro_tray.pyw -> service and bot only, behind a tray icon
neuro.exe      -> desktop/: the same behind a tray icon, with a window: chat, brain, memory, backups, settings, status

terminal chat (ui/)          --client=terminal--+--> companion service (core/companion_service.py, 127.0.0.1)
Discord bot   (discord_bot/) --client=discord---+      brain -> Gemini, history, memory, features, Fish TTS
desktop app   (desktop/)     --client=terminal--+
                                WebSocket /ws
```

- Discord is the main interface. The terminal is for debugging and as a fallback. The user is the only person who talks to Neuro now
  (2026-12-23); the support for guests is still in the code.
- After a change in the service, the bot or their protocol, **restart both together**.

## Run and test

| What | How |
|---|---|
| First-time setup | `powershell -ExecutionPolicy Bypass -File service\setup.ps1`; the bot's venv as in `discord_bot/README.md` |
| Everything | `neuro.cmd` (or `python launcher.py`), or `neuro_tray.pyw` without the terminal |
| Service alone | `service\.venv\Scripts\python -m core.companion_service` (`--fake`: no model or TTS calls) |
| Bot alone | `discord_bot\.venv\Scripts\python -m discord_bot.bot` (needs the service) |
| Terminal alone | `python -m app` |
| Desktop app | `npm run tauri build` in `desktop/`, then `desktop\src-tauri\target\release\neuro.exe`. More in `desktop/README.md` |
| Restore a backup | `python -m core.restore` lists them, `python -m core.restore <name>` puts one back. Neuro must not run |
| Tests | `python -m pytest`; `python scripts/service_check.py` for the service, offline; in `desktop/`: `npm test`, `npm run typecheck`, and `cargo test` in `src-tauri/` |

Logs in `logs/`: `service.log`, `discord_bot.log`, `tray.log`, `requests.jsonl` (each Gemini request), `tts_requests.jsonl`,
`tool_calls.jsonl`, `episodes.log`, `consolidation.log`, `reflection.log`, `brief.log`, `backups.log`.

## Working with the user

- They usually send a spec per phase, often with a scope guard and a "Do NOT" list. If it says to stop at a risk check, stop and report.
- In their main folder `git status` always shows ` M config.toml` (their real ids). That is expected: never commit it. It got to the public repository once
  (2026-12-26), so a hook refuses it now: `python scripts/check_ids.py --install`, once per clone. It also knows the ids of the
  main checkout when you commit from a worktree, reads every kind of file, and refuses if `config.toml` cannot be read.

## Decided (do not re-litigate)

- Screenshots of the PC: the owner only, by text and by voice, whatever `voice_listen` says.
- No patched libraries for Discord voice. Reading discord.py's private session, with exact pins, is accepted.
- Terminal messages are mirrored to Discord, those from the desktop app too. No avatar.
- The desktop app is only a client that also starts processes: brain, memory and bot stay in Python. Tauri 2, not the 3.0 alpha.
- One voice (`[tts] voice_id`); only roleplay characters have others.
- `/search` uses LangSearch. Do not bring back Gemini's Google Search grounding.
- Three Python environments. fastembed's onnxruntime and davey 0.1.7 have no wheels for Python 3.15 on Windows, so this is not a mistake
  to fix.
- She does not write again before the user has answered, unless they turn that on (2026-12-25).
- No proactive seeds that ask for a remark on the time of day.

## Service

- The port is `[service] port`; only the token is new at each start. Both are in `memory/service.json`, where `core/service_link.py` finds them.
- A finished Discord reply is kept for 10 minutes if no bot is connected. A question that a restarted bot asks again is matched by chat, speaker
  and text, and gets that one answer. `stop()` gives a turn that has changed something 5 s to end.
- `unknown_chat`: the chat of a roleplay thread is gone. It must not go on as a normal chat, because that one reaches her memory.
- One turn at a time. Up to 5 messages wait, and those of one person in one chat become one turn (`merged` lists the other request
  ids, so that the bot can end their typing). Beyond that, and for `/watch`, the error is `busy`.
- If the message that is answered was typed in Discord and no tool was used yet, its turn starts over with what else the user writes
  (`MAX_RESTARTS`), so that three quick messages get one answer. So the `user_message` of a Discord turn is sent only just before its reply.
- Everybody waits for a turn, so nothing in it may hang: a turn ends after 120 s (error `timeout`), a client that does not read is dropped after
  5 s, a feature's tick is cancelled after 15 minutes. Up to 15 messages that will share a turn may wait, else 5.
- The embedding model, the Gemini client and the key are loaded in a thread right after the start (`warm_up`); a turn waits for that, the loop
  does not. `OPENBLAS_NUM_THREADS=1` saves over 200 MB.
- A new `input_source` needs an entry in `INPUT_SOURCES`, and a look at `_on_service_event` in `ui/chat.py` and `Bridge.on_event` in the
  bot: both skip messages that they have shown already. The sources and where each is shown or spoken are in the service's docstring.
- Proactive turns are off (`[idle] proactive_max_per_hour = 0`): the user found them double texts, often off topic. If on, the only activity signal is the user's last message on any client (`/watch` does not count, starting the service does).
  The limits are in `[idle]`; the quota reserve is in `[quota]`. After one she waits until the user has said something.
- Never block a thread in `stdin.read()` in the service: on Windows that hangs every subprocess it starts.
- At the end `main()` leaves with `os._exit` once everything is closed, because Python would wait for threads that still wait for Gemini, and the
  launcher kills after 10 s. So nothing that must finish may run in a thread that nobody waits for. An HTTP request gets 3 s.
- A value in `config.toml` that makes no sense counts as missing: the default is used, and `service.log` names the key and what is allowed, never the
  value (`usable` in `core/settings_schema.py`). What works is left alone, also outside the limits of the pages. A switch in quotes is what it says
  (`"false"`, `"no"`, `"off"`). A wrong `voice_listen` or `whisper_model` stops the bot instead: with the default it could listen to somebody.
- **Files in use** (`core/files.py`): on Windows a file that another program has open raises PermissionError. That is not a missing or an empty file. Whatever is read
  to be written back goes through `read_if_there` (None only if there is none; else it tries again for 0.19 s and then raises) and `replace_text`,
  and the caller comes back later. In `core/learned.py` a job that writes what a model made of the old text reads that with `strict=True`. Taking it for empty, and writing that, was behind many of the bugs of 2026-12-30.
- A damaged `vectors.db` stops the service and the terminal with a sentence that names `python -m core.restore`. The file is not touched.

## Brain, model and tools

- A turn asks for one JSON object: `reply, mood_delta, new_memory, react`. The prompt has the chat's last 60 messages (`HISTORY_TURNS`), matching facts,
  the summary, notes and the time. History, memory and mood are written only after a valid reply; a turn
  that fails writes only what the user said to `memory/unanswered.json`.
- Vocal cues such as `[laugh]` are limited in code (`enforce_cues`), and old ones are stripped from the prompt, because the model
  cannot count its own.
- **Written and spoken:** a reply to something typed (`WRITTEN_SOURCES`) may have lines, short lists, links and code, up to `max_reply_chars` (1800), and has
  no vocal cues. All else is one line of at most 800. In a call the bot says the written ones too: `core/speakable.py` takes the marks out for the voice.
- `typed` in a Discord turn is what the user typed themselves, without the text of files and forwarded messages. Only that counts as their words, so
  a file cannot teach her a lesson.
- Her most important facts about the owner (`core_facts`: pinned, or importance 3 and more, at most 8) are in every prompt: "what should I cook"
  is not like "is allergic to peanuts".
- **Tools:** Gemini takes tools and the response schema in one request, and answers with calls or the final JSON. So a turn costs 1 to
  `max_rounds` + 1 requests; mind the 15 a minute of the free tier. After the last round the tools are switched off, because the model can go
  on calling the same one. Its content goes back unchanged: it holds the thought signatures (the fallback model accepts them).
- `core/when.py` reads times, whole days (`parse_span`), periods and rhythms. A bare 1 to 6 on a named day is the afternoon ("tomorrow at 6" is 18:00), H:MM is 24-hour; `core/text_search.py` ranks old messages for `search_history` (all of the owner's chats).
- The history does not show tool calls, so the model once set a reminder twice. `ToolBox.already_done` lists the last changes in the prompt. To set a
  reminder and then cancel the old one in the same turn is a move: the cancel sets the new time (`set_instead`).
- `persona.with_tools` swaps the "Reply with JSON only" line: with the original, the model said "Got it" without calling the tool. Check
  live again after changing `TOOLS_PROMPT`.
- **Errors:** a 429 goes to the other model, never to the same one. A 5xx or a lost connection goes to the other model at once, then after a pause
  back to the first. Invalid JSON is tried once more, with twice the tokens if it was cut off, and so is an empty reply (in the brain); what Gemini's filters stop goes to the other
  model, then `GeminiBlockedError`.
- **Slow answers:** after 7 s (`HEDGE_AFTER_S`) the other model is asked too, while the user waits. The first answer counts, the other is logged as
  `unused`. Limits: 30 s a request, 60 s an answer, 90 s a turn with tools (`TURN_TIMEOUT_S` in the provider: keep it below the service's 120 s).
- `requests.jsonl` has the thinking level and token counts since 2026-12-25; until then `latency_ms` counted from the first attempt.
- **Daily limit:** Google gives each model its own 500 a day, and also counts requests that end in a 5xx, but not a 429 (compared with AI Studio
  on 2026-12-23: 427 and 33 here, 424 and 34 there). `DailyUsage` counts the same way from `requests.jsonl`. At `[quota] switch_model_at` (450)
  requests of the default, `model_now` in `core/quota.py` picks the fallback until midnight in Los Angeles; the last 50 are left for its
  5xx. If both are past it, the one used less answers. `reserve_for_user` is of both limits together, so unprompted turns stop at 900.
- **`thinking_level`:** thinking tokens count against `[companion] max_output_tokens` (now 4096, with `MEDIUM`; one reply used 1464). Raise both together, or the
  JSON is cut off and about half of the turns fail with `invalid_json`.
- `MEDIUM` was chosen on 2026-12-25, on six made-up messages: right sums where `MINIMAL` and `LOW` were off (`LOW` did not think at all). About 3.5 s
  a request instead of 0.9 s, and up to 12 s for a reply with tools. The user prefers quality, and accepts about 5 s in text chat.
- Fish Audio: the model (`s3-pro-free`) is an HTTP header, not a body field. A 429 is retried once after 1.5 s. The audio is passed on while it
  arrives (`FishTTS.stream`, `Speech` in the service, `VoiceController.play_stream`), so she starts to speak about 0.5 s after a reply is ready.
  That needs `"latency": "balanced"`, mp3, and ffmpeg's `-probesize 32`; a few requests take over 5 s at Fish itself.
- **Mood:** every turn settles 12% back to neutral and quiet time halves the rest every 2 hours, because the model nudges up far more often than down. If `mood.json` cannot be
  read, the turn has a neutral mood and does not save one.
- She sees only 60 messages, so she cannot notice her habits: `worn_phrases` lists what she said three times in 150 replies (without plain
  English such as "i want to"), `last_openers` how her last replies began, and the openings that she used three times in 40.
- A prompt over `max_prompt_tokens` loses its oldest messages instead of failing (`fit_messages`); before, a few pasted files silenced her.
- Before the model call a turn takes about 60 ms with 1000 messages and 600 facts. Whatever is added there runs on every turn: measure it.
- `build_contents` adds notes such as `[9 hours later, Friday 25 December, 08:30]` where the chat paused for an hour, and `[image]` for a past
  picture. They are never stored, and cut off if she copies them into a reply. Older moments are shown in the PC's own zone
  (`zone_of(now)` in `core/history.py`, never `now.tzinfo`): `now` has only today's offset, which is wrong for what was before the clocks changed.
- `MEDIUM` lets the model skip the thinking, so the prompt itself asks it to work sums and dates out.
- What the user said in a turn that failed is kept by the brain (5 per chat): it goes into the next prompt and is stored with the next
  answer. It is also in `memory/unanswered.json`, written on every change and read when the brain is created, so a restart of the service keeps
  it. Entries more than 24 hours from now, of a chat that is gone, that make no sense, or that the chat has since (answered, but the file
  could not be told) are left out. A file that is in use at the start is read by the next turn, and nothing is written over it before. The
  file is written after the chat has the messages, so a service that stops in between doubles nothing. Only the service writes it, and it is
  not in the backups. After `busy`, `timeout` or without a service, the bot keeps the message instead: each case has one owner, or it is there twice.
- The old conversations are searched through `CompanionBrain._episodes`: if the database or the embedding model fails there, the turn goes on
  without them and prints `brain warning: could not search the old conversations (<type>)`. After a turn each of the five notes (her questions,
  the summary, the episodes, the lesson, the reflection) is written by itself (`_noting`): one whose file is in use costs a warning, not the others.
- `ChatHistory.append` tries a chat file that another program has open again: PermissionError only, six waits from 2 ms to 100 ms
  (`_IN_USE_WAITS_S`, 0.19 s in all, on the event loop), and never after a part of the line reached the file, so nothing is written twice. A
  "New chat" whose title cannot be set keeps its message and is named by the next user message.
- A chat whose file cannot be read now is never taken for a normal one: `get_meta` raises, the turn fails and the message is kept. Only a missing or
  damaged first line counts as a normal chat. Else a roleplay could reach her memory.
- **Personalities** (`core/personality.py`, `/personality`): the default is in the code, the user's own are in `memory/personalities.toml` (read at start). Only who she is and how she talks differs; the output rules in `core/persona.py` are
  shared. The brain reads `memory/personality.json` on every turn. The history notes the voice of each reply; while one in another voice is
  among the 60 messages, the prompt tells her not to copy it (`SWITCHED_PROMPT`), else a dry chat stays dry. The command is not recorded in
  the chat, and `SUMMARY_PROMPT` leaves her tone and role out, so that neither reaches her memory. Guests and roleplays get the default.
  `[personality] system_prompt` in the config (F1 settings) is something else: the prompt of the terminal without a service.
- `scripts/persona_check.py` runs made-up chats through the real model (it spends requests), with `--personality NAME` for another one.
  Use it after a change to `core/persona.py` or `core/personality.py`.

## Memory and learning

- `vectors.db` keeps facts, and slash commands with their answers, per speaker and across chats. Ordinary turns through the service are only in
  the chat history; a terminal without the service adds its turns too. A search ranks by similarity;
  importance and age (since it was saved) add at most 0.07, so that an old fact is still found when it is asked for. The last message of each side,
  if under an hour old, searches too at 0.7, for "and when was that again?". Facts carry their day in the prompt, because two can disagree until
  the nightly pass, which refuses a merge that loses a name or a number. Old databases are upgraded when opened, after a copy (`vectors.db.bak`, `vectors.db.pre-consolidation.bak`, `vectors.db.pre-forgotten.bak`).
- A search returns facts first, then up to 2 facts that the nightly pass linked to them, then old messages if places are left. Slash
  commands, their answers and very short messages are stored but never recalled. What is not similar enough is left out, so small talk
  recalls little or nothing. The limits in `core/memory.py` were measured with MiniLM: another embedding model needs new ones.
- Facts speak of the user in the third person (by name, or as "the user") and the user says "I", so a query is also searched in the third person. With the user's name instead of "the
  user" it matched every fact with that name in it.
- **Episodes** (`core/features/episodes.py`): a conversation that was quiet for 45 minutes becomes a few dated sentences in `memory/episodes.jsonl`
  (one request; from 24 exchanges on the first 16 already while it goes on). The latest 6 are in the owner's prompt, plus up to 2 older ones that
  fit. They have a search of their own, so they never displace facts. `episodes_waiting.jsonl` has what is not noted yet. Without `episodes.jsonl`
  the first start covers the last 25 conversations, 5 minutes apart: deleting the file does that again. `[memory.summaries] enabled` is the
  switch. Forgetting a fact also hides the sentences that say the same. The forget tool cannot remove what is only in an episode,
  but the Memory page of the desktop app can (`/memory/episodes`: it hides them, and deletes nothing).
- `recent.jsonl` belongs to the chat that is open in the terminal. `summary.md` is the owner's, guests have
  `summaries/<id>.md`; `core/features/guest_summary.py` rewrites each after 30 exchanges of that person. If Gemini's filters refuse the old summary, it
  stays as it is and what came since goes into a second part, "Since then:", until all of it gets through again.
- `core/features/consolidation.py` tidies the facts at night: merges, importance, topics, relations, notes. Only the prompt keeps
  paraphrased personal facts out of `notes_to_self.md`; the code catches names, ids and word-for-word copies.
- A new fact does not wait for the night (`sort_new_facts`): at the next scheduler step a smaller call, source `sorting`, gives it topics, links and
  merges, with the words already in use so that the groups stay few. It never writes notes or `last_run`. The nightly pass is due for facts
  that were only sorted, too: `consolidated_at` later than `last_run`. A failed sorting waits 5 minutes, then ever longer, and does not hold up the nightly pass.
  After a failed nightly pass there is no sorting until that is tried again.
- `core/features/reflection.py` runs just before it (3:00, from 10 exchanges on, one request, `MEDIUM` thinking): patterns in what the owner
  said become facts that start with "Impression:", with links to the facts behind them, and reactions become lessons in the prompt
  (`reflections/lessons.md`, at most 12, may be edited). `reflections/<day>.md` has the evidence and is only there to be read.
  An impression never replaces a fact, and what was forgotten on the brain page is not concluded again.
- It reads `reflections/pending.jsonl`, not the chat history: the history does not say who spoke, and also has web answers. The file is
  not in the backups.
- A forget reaches the relationship note, the questions and the notes too: the next nightly pass gets the list, and a forget alone is a reason for one.
  Only notes on conversations from before the forgetting (`forgotten_at`) are hidden, not later news about the same subject.
- Nightly jobs (`core/features/_retry.py`): without a network they try again after 5 minutes, after other failures ever more slowly. What Gemini's filters
  refuse three times is sent in smaller portions, for summaries and facts by `Sieve`: an exchange that is refused alone, twice, with others getting through in
  between, is dropped from what waits for the summary; such a fact is kept and recalled, but listed as `refused` in `consolidation.json` and not sent
  again. To have it tried again, take its id out of there while the service is stopped. The reflection waits
  for 30 quiet minutes. The day of the diary ends at 4:00. Her questions rotate and expire (`curiosity_offers.json`).
- What the owner says outright about how she should talk ("stop ending every message with a question") is a lesson at once: `correction` in the
  brain's schema, with their own words as evidence. It is marked `[you said]` in `lessons.md`: the nightly pass cannot drop or reverse it. It replaces one that says the same or the opposite. Not from guests, pictures, web turns or
  roleplays. `[reflection] enabled` is the switch.
- Replies the user liked as examples in the prompt were tried on 2026-12-25 and left out: she reworked the liked lines.
- A lesson must start with "Do" or "Do not". With a separate field for it, the model wrote "Avoid: Respect their boundaries".
  `scripts/reflection_check.py` shows what the real model makes of two made-up days (2 requests): run it after a change to the prompt.
- Other files in `memory/`: `diary/` (one entry per local day, never rewritten: delete the file to redo it), `persona_notes.md` (`/note`,
  written by the bot, may be edited by hand), `doc_vectors.db` (`/doc`, separate from the memory), `mood.json`, `brief_state.json`,
  `unanswered.json` (what the brain keeps of failed turns; the service's alone, not in the backups),
  `summary_state.json` (failures of the summaries, only while there are any; no text, not in the backups).
- fastembed and sentence-transformers give the same vectors. The latter is the stand-in on 3.15, for a terminal without a service.

## Discord text

- `[discord] channels` maps a channel id to a chat title. A Discord turn finds that chat by title or creates it. Turns without a chat go to
  `active_chat_id`. Answers go back to the channel that asked; the terminal mirror goes to `chat_channel_id`.
- Titles never resolve to a roleplay, so one called "Companion" cannot take over a channel. Nor to a chat that took its title from its first
  message: that title is marked `"auto_title": true` in the first line of the chat file (`find_titled` leaves the chat out) and in
  `GET /history/list`, where the bot (for a channel's chat, not for `/import`) and the desktop app leave it out too. A title set by hand
  removes the mark; a chat from before has none and is found as before.
- Every slash command except `/personality`, and its answer, become two messages of the channel's chat, without a model call. They take
  up some of the 60 messages in a prompt. `ChatHistory` keeps chats in memory until the file changes: do not change what `_read_lines` returns. `POST /history/append` never creates a chat, and the bot does not send a failed append again, because it
  may have been written.
- An emoji on her message is feedback: it goes to the chat and the nightly reflection, without a model call or a reply, and past the queue.
- When the bot's connection ends, the service drops what it asked, unless a tool was used, and the bot asks again when it is back. So a restart
  gives one answer, not two or none.
- What Gemini's filters stop, or what is too long, is dropped: in the next prompt it would make that one fail too.
- Posting is tried again for about 3 minutes, with a nonce, so that nothing is there twice. Messages of the owner from while the bot was away
  (24 h) get one answer (`_catch_up`), unless the chat has them already. What was dealt with is in `memory/discord_handled.json` (ids only), not guessed from her last
  post: a reminder that came first hid them. The mark stays behind the oldest message that still waits: a turn without its answer, what the bot keeps, and a message
  that is still being taken in (`Bridge._arriving`). `Bridge._done` has how far the rest is dealt with. The next bot reads back to the mark
  (without one: 20 messages) and asks what comes after the last message that the chat has, and what was written before that with words and
  is not in the chat. So what the bot keeps itself is found again after a restart, but only for the owner in a mapped channel: there it says
  `KEPT`, in a roleplay thread or to a guest `KEPT_FOR_NOW` ("… but a restart loses it"). A post that ends with either sentence is no answer. If a channel could not
  be looked through, the bot tries again after 5 s, then after twice as long each time, up to 10 minutes. A message that was cut short because the bot closed is not marked. The bot waits for the network and the service instead of ending.
- Commands are registered in the background: Discord rate-limits that, and waiting for it kept a restarted bot offline.
- Messages of one channel go to the service in their order (a lock per channel, up to the send), also if the first has a slow picture.
- A posted reminder that is not private goes into that channel's chat, so that she knows what "done" is about. One whose channel is gone comes in the main
  channel, a private one without its text.
- Her replies, answers to commands, `/import`, the first post of a roleplay and reminders are sent without link previews: Discord would fetch an
  address that a web page may have talked her into.
- If the connection to the service ends in an error that nobody expected, the bot ends with code 1, and the desktop app starts it again.
- The bot refuses to run twice (a named mutex), else every message is answered twice.
- `discord_bot/bot.py` is only the entry point and runs as `__main__`: never import it. `NeuroBot` is in `client.py`, `Bridge` in `bridge.py` (with
  its base classes in `bridge_*.py`), the commands in `commands.py`.
- A repeating reminder is one entry: `due` only moves along `repeat`, `owed` is what is not posted yet. If several were missed, only the last
  comes, marked late. A file with `"cancel": true` in `reminders_inbox/` takes one back. `taken` in
  `reminders.json` names what was taken in but whose file could not be deleted, cancel requests too.
- Private reminders: if Discord refuses the direct message, the user is told once in the channel, without the text, and it is tried for
  about a day.

- "Training Neuro" on the user's own profile (`features/rich_presence.py`) goes through the local pipe of the Discord app, not through the bot's
  login. The bot does it because it knows its application id and picture. The numbers are the `stats` of `GET /brain/data`.

## Discord voice

- Path in: voice_recv's raw frames -> our own DAVE decrypt -> 16 kHz mono -> `Segmenter` (energy) -> Whisper -> `Bridge.on_speech`.
  voice_recv does not decrypt Discord's end-to-end encryption itself. With other versions than the pins the bot refuses to listen.
- With davey 0.2 the bot lights up green but is silent (discord.py 2.7.1 does not finish its key exchange).
- Discord sends no packets during silence, so a sentence also ends on a timer.
- Interrupting her (`barge_in`) works only with `voice_listen = "owner"`; the user confirmed it in a real call. The thresholds are `BARGE_RMS` and
  `BARGE_IN_S` in `voice_receive.py`. The history keeps the whole answer, also if she was cut off.
- The bot follows the owner (`voice_follow.py`): their voice events, plus a check every 25 s for what was missed. That check only joins. So if
  the event of the owner leaving is lost, the bot stays until `/leave`.
- A lost voice connection is repaired by discord.py; our own check waits 40 s (`RECONNECT_S`) before it rejoins, else the two fight. If someone
  moves the bot while it is joining, discord.py cancels our `connect` and joins the new channel by itself: `VoiceController._after_move` waits for that
  and takes it over, because leaving does not stop it. After a long
  outage of the internet discord.py waits up to minutes between its attempts: restarting the bot is faster.
- `logs/discord_bot.log` has a line `spoken turn: transcription …, answer …, first audio …` for each answer in a call.
- Whisper is loaded on joining a call or by a voice note, and freed afterwards. What was said completely before the bot left is
  transcribed first (at most 30 s, 3 s if the bot closes); a sentence still being spoken is dropped.
- A spoken turn goes to the service before its transcript is posted. Her written reply waits for the transcript, her voice does not.
- faster-whisper cannot open files with PyAV 19, so voice notes go through our own `decode_audio`.

## Roleplay

- `/rp start` makes a chat with `mode` and `scenario` in its first line, and a public thread. `discord_bot/thread_registry.json` maps thread
  to chat. If it is in use, it is read or written again later and never written over; only a damaged one is set aside as `.bad`. The chat decides that it is a roleplay, whichever client sends the turn.
- `Cast: Name | voice_id` in the scenario gives a character a voice. The model starts its reply with `[as: Name]`, which is cut off and kept as
  `"as"` in the history.

## Brain page

- A dot is a memory, its size the importance and its colour the group: the category from the nightly pass, else the first topic. The first six
  groups (by their oldest memory) have colours that were checked for colour blindness, the rest is "other". Each has a fixed place, so a
  new one does not move the others.
- **2D and 3D** are the same drawing code: 2D is a second layout (`lay_out(flat=True)`, `"flat"` of a node) with a camera that does not turn.
- **How the user has set it up** is `memory/brain_view.json` (`brain_view.py`, `GET` and `POST /brain/view`): 2D or 3D, the look, what was dragged where
  (for 2D and 3D apart) and the saved looks. It holds only what differs from the design, so without the file the page is as it was designed. The
  sliders are in two places, `DIALS` in `brain_view.py` and in `logic.mjs`; a test compares them. Another name for a group is only shown, the memories keep theirs.
- **"Why did you say that?"**: a reply is stored with `"memories": {"found": [ids], "always": [ids]}` (`memories_of` in `core/brain.py`), and the `reply` event has
  it too. It is what was in the prompt, not what the model used, and the page says so. Older replies have none. "Why?" in the desktop app posts to
  `/brain/why`; the page sees it as `clicked_reply` in the next data, for 60 s.
- **Recap** (`recap.js`): recorded in the page (`MediaRecorder`), never sent anywhere. The text of a memory is never in it, names of groups only if asked.
- **Edit** changes the text and its vector together, in place, so links and importance stay. A group chosen by hand is kept by the nightly pass.
- `/brain`, opened from the tray ("Open Brain"). Data: `BrainUI.snapshot` in `core/features/brain_ui.py`; positions: `brain_layout.py`
  (deterministic); page: `brain_ui_assets/`, with its pure helpers in `logic.mjs`, tested by `test_logic.mjs` (run by pytest if Node is installed).
- It can pin, boost, edit and forget a fact, with an undo of 12 seconds and no unpin. Forgetting hides the fact only; the messages it came from
  can still be recalled.
- Memories that came since the last visit light up when the page opens, are counted above the map and marked in the list. The browser keeps when that was (`localStorage`).
- The dust behind the memories (`makeSky` in `cloud.js`) is only there for depth. The light is in `app.css`, so the canvas is transparent. Outside the `mind` tab `#cloud` and `#labels` are hidden so they never show behind the other tabs while `#drawer` slides in.
- `GET /brain/data` also sends `mood_history` for the last 24 hours (up to 96 thinned points from `mood.read_mood_history`), and `cloud.js` adds comets for new memories and occasional shooting stars.
- "Replay" runs the timeline from the first memory to now, one memory after the other (`replayValue`), without a request.
- The line above the map (`updateLine` in `logic.mjs`) says when the newest memory came and when the map last changed. Only a new memory or a tidy-up
  counts for that, not a pin, a boost or a forget.
- After a restart of the service an open page says "link expired": the token is new. The two layouts are computed in a thread (0.6 s for 600 facts), only when a fact comes, goes or changes.

## Desktop app

- `desktop/src/` is the page (React), `desktop/src-tauri/` the Rust side. `lib/native.ts` is everything that goes between the two, `lib/types.ts` what
  the service sends. The page talks to the service itself: WebSocket directly, HTTP through Tauri's plugin, because the service has no CORS headers.
- `supervisor.rs` does what the tray does, on one thread: use what runs, start what does not, stop only what it started, and start that again after a crash (`Revival`: 5 s, then longer, at most 5 times an hour, never after a
  clean end). It also starts a service if the one it found was only closing. Ending the service or bot in the Task Manager counts as a crash: use Quit Neuro.
- `placement.rs` keeps the window's place and size in `%LOCALAPPDATA%\dev.neuro.desktop\window.json`. `native.rs` opens http and https links of our page in the
  browser and colours the title bar. `--hidden` starts in the tray. A log over 1 MB becomes `<name>.old.log` at the next start.
- The brain page is a second webview over ours (`brain.rs`, Tauri's `unstable` feature), since it forbids to be framed. It has no permission for
  any command. What our page shows under it, toasts too, is hidden. It may download only what it made itself (`blob:`), which is the recap.
- Messages are animated by `lib/motion.ts`, once per key, so a message must keep its key from sending to reload. No `transform` on what the brain page is in: its webview
  would stay in the wrong place. Under 960 px the sidebar has only icons.
- **Its light** is `--mood` (`lib/mood.ts`), a registered property, so it glides when her mood changes. `--glow`, `--tint`, `--spring` and the class `rise` (one after the
  other, by `--i`) are in `base.css`. Nothing moves for ever except what waits, and her blink, which is one short movement each time (`blinkNowAndThen`): an app in the tray must not cost anything.
- **Ctrl+K** (`lib/palette.ts`, `lib/paletteDialog.tsx`) opens pages, quick actions (new chat, forgotten memories, conversation notes), chats, settings (scrolling straight to the control, read-only ones too), and up to 8 memories (the Memory page goes to that one), with an opacity-only fade in/out (no stacked backdrop blur or spring animations). While it is open the brain page is taken away, or its webview would cover it. The active sidebar item (`shell.css`), the selected palette row (`palette.css`), the active Settings section (`settings.css`), and the open Chat row (`chat.css`) all use the same pale-blue (`--nav-active: #cfe8ff`) rounded border with a faint glow.
- A jump is part of the place in `App.tsx` (`placeOf`), and any other change of the page ends it.
- Chats are grouped by age with starter ideas for a new chat (`lib/chat.ts`), and the Memory page filters facts by topic (`lib/topics.ts`).
- The start screen (`lib/splash.tsx`) is there once per start, until the service is connected. It never holds up what is wrong: with the service down it goes at once.
- "Starts again" on the Status page is midnight in Los Angeles (`lib/quota.ts`), as in `core/telemetry.py`.
- A turn for an unknown `chat_id` goes to the active chat, so a new chat comes from `POST /history/new`, with its first message only.
- `POST /history/delete` deletes a chat's file, but not during a turn (409 `busy`): the answer would be lost, and what waits would go to
  the active chat. What got no answer in it is forgotten too (`forget_chat`). Facts and backups are left alone.
- A message that waited when the connection was lost is not called kept: the service keeps a turn that fails, not one that is cancelled or cut off by
  a crash. If `service_started_at` is later than the message, it can be sent again at once. Else Retry is off for 3 minutes (`fateOf` in `lib/chat.ts`),
  because the same service may still answer it and does not say what it works on. Each stored entry answers for one lost message (`load`).
- **Settings** (`core/settings_schema.py`): fields and types come from the dataclasses in `core/config.py`. A new one also needs an entry in `DETAILS`: its
  text, its limits, and who must restart, looked up in the code that reads it. A test fails until then. Discord ids are strings there, because
  JavaScript cannot hold them, and read-only.
- `POST /settings` writes only what changed (`core/toml_edit.py`: only those lines, so comments stay; what it cannot do that way it writes new) and
  never into an empty file. The service uses at once what it reads anew (`none` in `restart`).
- **Backups** (`core/features/backups_view.py`) only reads. What it says a restore would do uses `files_in_backup` and `files_in_use` of
  `core/restore.py`, and a test compares it with a real restore: change both together. Restoring from the app is not possible, because
  the service that answers it would have to stop first.
- A service from before the app has no `service_up` in `/status`: then the app only says that Neuro must be restarted.
- To try the app without touching the real Neuro: `NEURO_ROOT` with another folder and port, and `NEURO_NO_BOT=1`.

## Terminal

- It looks for the service once, at startup, and then all turns go through it. If the service starts later, restart the terminal; if it
  stops, the terminal goes on by itself, and a message that was not saved comes back into the input box.
- While attached, F4 lets the service rename and delete (`POST /rp/rename`, for any chat, and `POST /history/delete`), because it may be writing to that
  chat. A message for a chat that is gone starts a new one: the service would take it into the main Discord chat.
- A Gemini key saved with F1 is used at once by the terminal; `GEMINI_API_KEY` wins over it, and F1 says so.
- Alone it streams its replies, writes the history itself, and loads the embedding model with torch (about 550 MB; the first message waits).
  Its own summary comes every `summarize_every_n_turns` messages, or sooner if `recent_buffer_size` is smaller.
- A failed reply is not written to the history, and neither is the message that caused it.
- F1 opens with what is in `config.toml` now and writes only what was changed in it (`save_config(..., base=...)`), so that it does not undo what the
  desktop app has saved. Whoever writes that file replaces it in one step (`write_toml`): the service may read it at any moment.
- F1 settings, F2 copy reply, F3 theme, F4 history, Ctrl+N or Ctrl+L new chat. The default icons (`"nerd"`) are ordinary Unicode and
  need no Nerd Font; `[ui] icon_set = "ascii"` is for a font that lacks them.

## Backups, tray

- A backup every `[backup] every_hours`, so that what was said today can be restored today: `backups/<day>/<day-HHMM>/` (UTC). All of today
  stay, and the last one of each of the `keep` days; older ones are directly in `backups/`. The service makes them on its event loop,
  because on Windows a thread that is copying a file would make the brain's rename of it fail.
  `python -m core.restore [name]` puts one back while nothing runs. It swaps by renaming, deletes nothing (what was there goes to
  `backups/before-restore-<time>/`, which can be restored too and is never rotated away) and leaves `config.toml` alone.
- A damaged `vectors.db` no longer stops a backup: it is left out and named in `incomplete.json`, and the last complete backup always stays. A restore that
  was killed half-way (`backups/restoring.json`) is undone when the service or the terminal starts next.
  A restore cannot go to a `memory_dir` on another drive, and says so before it touches anything. The roleplay threads' registry is in the backups.
- Launcher and tray use what already runs and stop only what they started. If `/health` answers but `service.json` is gone, the service is closing: they
  wait up to 12 s and then start a new one. They send Ctrl+Break, which `core/process_control.py` turns into a
  clean Ctrl+C.

## Known issues

- In the desktop app, labels such as "Discord · Sam" are missing for messages that came while the app was not running: the history does not
  have them.
- Four ways to lose a message or a correction were fixed on 2026-12-30 (`docs/history.md`). Found on the way and still open, all of them rare:
  - `core/brain.py`: a turn that names its chat by title reads the list of chats first. If a chat file is in use just then, the turn fails without
    keeping the message, and the bot says "I kept what you wrote" all the same: it cannot tell from the error code.
  - `core/brain.py`: the brain keeps 5 messages per chat and for 24 hours, and a later message that Gemini's filters stop drops what was
    kept before it. The bot has said "I kept what you wrote" for each.
  - `core/brain.py`, `_turn`: a chat file that stays in use for longer than the 0.19 s of `append` loses that exchange, and what was kept
    for it, with a warning. Each message waits that long on the event loop, so such a turn can hold it for up to 1.3 s.
  - `discord_bot/bridge.py`, `_unanswered`: a waiting message without words (a picture, a voice note) that is older than one the chat has is
    still not asked by the next bot. One with words that got an error which nobody keeps is asked once more, if an older one waited when
    the bot stopped. A late message that the brain kept and the next bot asks again is in the chat twice (the note of how late differs).
  - `discord_bot/client.py`: a message that comes after a new gateway session but before `on_ready` can move the mark past what was missed
    in the outage. More than `REMEMBERED_REQUESTS` waiting turns drop the oldest without a word.
  - The bot compares chat titles without regard to case and the service with it, and neither the bot nor the desktop app can tell a roleplay
    in `/history/list`: only the service never takes one for a channel's chat.
- Left open by the review of 2026-12-30 (42 bugs, all fixed), all of them rare:
  - Desktop app: Retry after 3 minutes can still bring a second answer if several slow turns were queued.
  - A lesson noted while `lessons.md` is in use for longer than 0.19 s is lost with a warning; the older ones stay. The notes of a nightly pass that wait for
    a file in use are lost if the service restarts first; its facts are not.
  - `core/features/reflection.py` has an older way with what the filters refuse: if they begin to refuse everything for hours, it can drop exchanges one by one.
  - While the filters refuse the list of what was forgotten, `without_forgotten` compares words only: it can miss a paraphrase in the new summary.
  - Terminal: a chat that it deletes itself, without a service, does not reach the brain of a service that starts at that moment. If only the link drops while
    the service runs, it goes on locally beside it.
  - What is said in a call just before the bot itself closes is posted, but usually gets no answer.
  - A tray that starts while the last bot is just closing counts it as running, and starts none.
  - F1 cannot switch the memory on if `vectors.db` is damaged. Damage in a data page of it is not noticed at the start.
- Gemini's 5xx errors were frequent (30 of 147 calls on 2026-12-22). The terminal without a service asks the other model
  once, and not after a part of the reply was shown.
- `discord_bot.log` shows a few `CryptoError decoding packet data` lines from voice_recv in a call. Listening goes on; the cause is unknown.
- The history does not store who spoke, so everyone in a channel shares its last messages in the prompt.
- Answers to slash commands are public in their channel, also those of `/diary`, `/reminders` and `/note`.
- If the tray is killed in the Task Manager, its service and bot keep running, and the next tray does not stop them.

## Not confirmed live

- Discord: voice notes, `/say`, the daily brief, `/mood`, `/note`, `/personality`, private reminders, Neuro's tools, `/remind`, `/diary`, `/doc`, `/rp` and the cast,
  `/watch`, `/import`, `/vmute`, `/vcstatus`, `/leave`, the voice screenshot trigger, auto follow (join, move, leave, `/autovoice off`).
- From 2026-12-25, tried with tests, fakes and the real model on made-up chats, but not in the real Discord channel: one answer for several quick
  messages, the answer to messages from while the bot was away, posting again after an outage, reactions as feedback, pictures that Discord makes
  smaller, text files, repeating and cancelled reminders, corrections, the second request after 7 s. Episodes ran on a copy of the real chats
  with a fake model only.
- From 2026-12-26, tried with tests, fakes and made-up data only: the new prompt and longer answers with the real model (`scripts/persona_check.py --part long offer recall
  lessons tools`), catch-up after sleep, reminders in the chat's history, an answer kept for a bot that comes back, and in the app: links, the remembered window place, the
  title bar, the brain page in the new look, `--hidden`.
- The restart of a crashed service or bot by the desktop app (its tests use stand-ins), sleep and wake of the PC.
- Everything from the review of 2026-12-30: tests, fakes and simulated files in use only, on Linux. On Windows and live, look first at: a restart right after quitting,
  being moved while joining a call, the last words of a call, the repeated look for missed messages, and a file held open by another program.
- The brain page, and the tray with the real service.
- The new recall in a real chat (compared with the old one on a copy of the real memory, 2026-12-25), and the nightly reflection on real
  conversations (the real model was tried on made-up days only).
- The desktop app with the real bot, model and keys. Its exe was tried on 2026-12-23 against throwaway folders with a stub model,
  and deleting chats in the same way on 2026-12-24.
- `python -m core.restore` on the real memory (all backups up to 2026-12-24 were restored into a throwaway folder), hourly backups in the real
  service, and the Backups page in the real app (tried in a browser with made-up data).
- The streamed voice, the repair of a lost voice connection, a new reply cutting off the last one, and emoji being left out of speech.

## Ideas, nothing decided

- A local model (looked at on 2026-12-25): the user's PC (GTX 1060 6 GB, 16 GB RAM) fits about 4B parameters, clearly worse than Gemini, and quality
  counts for the user. At most as a backup when Gemini is down. More RAM would change that.
- Reminders with an end date, and on the "first monday"; catching up in roleplay threads; several pictures in one message.
- Terminal messages through a webhook, so that they look like the user's own. It needs the Manage Webhooks permission, and
  `Bridge.on_message` and `_reply_to` must recognise our own webhook.
- A terminal that joins a service which starts after it. A screenshot for the proactive check-in (`[idle] screen_checkin` is text only).
