# History

One short entry per phase, oldest first. The details are in git (`git log`, `git show`, and the old `HANDOFF.md`, `PLAN.md` and
`FEATURE_MATRIX.md` at commit `7c8dbab`). How things work now is in `HANDOFF.md`.

## Phases

- **Start (2026-12-20):** the terminal chat with a streaming Gemini provider, telemetry, memory (recent, summary, vectors) and settings. The
  UI was then rebuilt from scratch, with three themes, and got the chat history and the quota day in Pacific time.
- **1-4, companion orb (2026-12-20):** the brain (one JSON call per turn), mood, quota guard, Fish TTS, a local service, and an Electron window
  with eyes. Then proactive messages. Only the backend is left.
- **5, unified chat:** the terminal chats through the service, and every reply goes to all clients. **6, local STT:** a sidecar for the
  PC's microphone (removed).
- **6.5, persona:** dry wit; vocal cues limited in code.
- **7a, always-on service and Discord text bot (2026-12-22):** `orb_server.py` became `companion_service.py`. **7a.5:** who wrote a message, and
  what it replies to. **7a.6:** emoji reactions both ways.
- **7b, voice send:** the bot speaks in calls. It got its own Python 3.12 venv because of davey.
- **8a, channels, speakers, screenshots:** a chat per channel, owner and guests, `/screenshot`.
- **8b, voice receive:** the bot listens, with its own decryption and local Whisper.
- **One-click launcher:** `neuro.cmd`.
- **9:** memory per speaker, `/watch`, the tray.
- **10:** orb and local STT removed; Discord is the main interface. The activity signal became the last message instead of the mouse.
- **11:** daily backups. Then the typing indicator.
- **12a:** Neuro knows the time and how long ago she last answered.
- **13:** roleplay in Discord threads (`/rp`).
- **14:** hosted mode for Linux, and `fastembed` instead of torch.
- **15:** the service in its own Python 3.12 venv: 579 MB -> 233 MB of RAM, first reply after 4 s instead of 19 s.
- **16:** the bot follows the owner into calls.
- **17 (merged 2026-12-23):** plug-in registries; reminders, diary, `/search`, `/doc`, the brain page, self-learning (nightly pass, guest
  summaries, curiosity), tones, roleplay characters with voices.
- **20:** `/search` through LangSearch; tones removed.
- **21:** slash commands and their answers are written into the chat history.
- **22a, 22b:** the brain page as a 3D cloud of memories (three.js, vendored), then its polish.
- **23:** voice notes, `/say`, daily brief, `/mood`, `/note`, private reminders, brain page v2 (actions, bloom, timeline), and tools that
  Neuro uses by herself.
- **24:** the fallback model on 5xx, messages wait instead of getting "busy", and interrupting Neuro in a call (confirmed by the user in a
  real call, 2026-12-23).
- **25:** maintenance. The voice is played while it is made; `bot.py` split; persona, mood and unprompted messages tuned after the real chats; the owner's
  summary is kept up to date again; the voice reconnect fixed; short docs.
- **26:** the brain page redesigned: groups instead of glowing points, names on the map, turning, moving and pulling, a sidebar. The focus on
  one person and the decorative points went away.
- **27:** `/personality`: the persona became the `default` personality, and others can be added.
- **28:** near the daily limit of the default model the fallback answers; requests are counted per model, as Google does.
- **29 (its spec says 23):** the desktop app (Tauri 2, React) with chat, brain, memory, settings, status and a tray icon, and the endpoints for it:
  `/settings`, `/keys`, `/memory/list`, `/history/new`, more in `/status`.
- **After 29:** `python -m core.restore`, a backup every hour instead of one a day (`every_hours` replaced `interval_hours`), in a folder per
  day, and the desktop app's Backups page (`/backups...`).
- **Rich presence** (2026-12-24): "Training Neuro" with live numbers on the user's own Discord profile.
- **Deleting chats in the desktop app** (2026-12-24): a bin in the chat list, and `POST /history/delete`.
- **`/note remove <number>`** (2026-12-24): before, a note could only be removed by editing the file.
- **Better recall** (2026-12-25): facts before old messages, no command output, a minimum similarity, linked facts. Before, about 69% of
  what was recalled were old messages and commands, also for a "lol".
- **Nightly reflection** (2026-12-25): Neuro draws her own conclusions from the day's conversations, with evidence, and keeps lessons about
  what works with the user.
- **More thinking, more of the chat, no double texts** (2026-12-25): `MEDIUM` instead of `MINIMAL`, 30 messages in the prompt instead of 12, and
  proactive turns off by default.
- **The year-end round** (2026-12-25): the whole project audited, by area and then across them. New: notes on every conversation (episodes),
  corrections that hold at once, repeating reminders, a search through all chats, one answer for several quick messages and for what was
  written while the bot was away, reactions as feedback without an answer, pauses shown in the prompt, replies of up to 800 characters, comments
  kept in `config.toml`, the desktop app starts a crashed service or bot again. Fixed: Gemini requests had no time limit, so one that hung
  silenced her; a few pasted files made every prompt too long; what the user wrote in a failed turn was lost; `forget_memory` failed again
  and again. Faster: the second model is asked after 7 s, and a turn needs 60 ms instead of 510 before the model call.
- **The second look** (2026-12-26): 14 reviewers, seven teams. Typed answers can be long and have lists; her most important facts are always in the prompt; what the
  owner tells her about how to talk is never pushed out by her own guesses; forgetting reaches every note. Messages from while the PC slept are not hidden by a reminder,
  a moved reminder is not lost, and "I'll take a screenshot later" takes none. The desktop app got a new look with motion, a smaller minimum size and links that open.
  The day before, a "commit all" had put the real Discord ids on GitHub: the commit was replaced, and a hook refuses that now.
- **Sorted at once** (2026-12-26): a new memory gets its topics and links on the brain page within about a minute instead of the next night.
- **Light and motion** (2026-12-26): a new icon; the brain page says when it was updated and what is new since the last visit, and can replay how the memory grew;
  the desktop app has light in the colour of her mood, springy motion, and her face as its mark.
- **Minimalist sidebar and palette** (2026-12-27): replaced the glowing left edge on the active sidebar item, `Ctrl+K` search palette row, Settings section, and Chat row with a pale-blue
  (`#cfe8ff`) rounded rectangle and faint glow, dropped the double backdrop blur and spring animations in the palette with a smooth fade in/out, and hid the Brain page's 3D canvas behind non-Mind tabs.
- **Expanded search and transitions** (2026-12-27): `Ctrl+K` now searches quick actions, chats, settings (jumping straight to the field), and up to 8 memories with hints; added `.tab-enter` / `details-in` transitions across Memory, Backups, Chat, Status, and Brain tabs.
- **Nothing lost** (2026-12-30): the four rare ways to lose a message or a correction that the second look had found. A memory search that fails no longer
  fails the turn; each note after a turn is written by itself; a chat file in use is tried again; a chat that only began with the title of a channel's chat
  no longer takes the channel over (`auto_title`); what the brain keeps of a failed turn is in `memory/unanswered.json` and survives a restart; the bot's mark
  stays behind what waits, and the bot promises to keep only what a restart keeps.
- **The 42** (2026-12-30): nine reviewers read the whole project and found 42 bugs, all fixed. Many had one cause: on Windows a file that is in use was taken
  for a missing or empty one, and written over (`core/files.py`). Also: roleplays stay out of the memory when their file is in use, a deleted chat takes its unanswered
  messages with it, one thing that Gemini's filters refuse no longer stops the summaries and the nightly pass, the id hook works from a worktree, a wrong value in
  `config.toml` costs only itself, and a restart right after quitting works.
- **The brain, your way** (2026-12-31): 2D as well as 3D; what is dragged stays; Customize (colours and names of groups, sizes, glow, stars, saved looks); "Why did you
  say that?" lights up the memories behind a reply; a recap of the week, month or year that can be saved as a video; a memory can be edited on the map. Without
  a change by the user the page looks as before.

There were no phases 12b, 18 and 19 in the documents.

## Removed, and why

- **Hosted mode** (a Linux host, `start_hosted.sh`) and **listening to everyone in a call**: never used, and the user is the only one who
  talks to Neuro. The last version with them is `88e69b9`.
- **Orb** (Electron window, F6, sound effects, `emotion` and `sfx` in the brain's JSON), Phase 10: Discord took over, and the build got lighter.
- **STT sidecar** (the PC's microphone), Phase 10: speech comes from Discord calls.
- **Tones** (a voice per mood, `[tts.voices]`), Phase 20: back to one voice for Neuro; the reason was not written down.
- **Google Search grounding**, Phase 20: replaced by LangSearch and one ordinary model call; the reason was not written down.
- **vis-network** (the first brain page), Phase 22a: replaced by the 3D cloud.
