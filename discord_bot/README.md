# Discord bot

Connects Discord text channels to the companion, each with its own chat. The bot is only a client: the brain, history
and voice live in the companion service, which must be running first.

## Set up

1. **Create the bot's own environment** (Python 3.12) from the repo root. The main Python 3.15 environment
   cannot run the voice part, see the note in `requirements.txt`. The companion service has one too, made by:

   ```powershell
   powershell -ExecutionPolicy Bypass -File service\setup.ps1
   ```

   And the bot's:

   ```powershell
   py -3.12 -m venv discord_bot/.venv
   ```

   ```powershell
   discord_bot\.venv\Scripts\python -m pip install -r discord_bot/requirements.txt
   ```

2. **Create the bot.** Open <https://discord.com/developers/applications>, choose
   **New Application**, name it, then open the **Bot** page.
   - **Reset Token**, then copy the token. Discord shows it once.
   - Under **Privileged Gateway Intents**, turn on **Message Content Intent**.

3. **Store the token** in the Windows credential store. Run this and paste the token at the prompt; nothing shows while you do:

   ```powershell
   service\.venv\Scripts\python -m keyring set discord token
   ```

   A `DISCORD_TOKEN` environment variable works too and wins over the stored token. Never put the
   token in `config.toml`.

4. **Invite the bot.** On the **OAuth2** page, open **URL Generator**.
   - Scopes: `bot` and `applications.commands`.
   - Bot permissions: **View Channels**, **Send Messages**, **Send Messages in Threads**,
     **Create Public Threads**, **Read Message History**, **Attach Files**, **Add Reactions**.
   - Open the generated URL and add the bot to your server.

5. **Copy the ids.** In Discord, turn on **Settings > Advanced > Developer Mode**. Right-click your
   server and choose **Copy Server ID**, then right-click the channel and choose **Copy Channel ID**.
   Put them in `config.toml`:

   ```toml
   [discord]
   enabled = true
   guild_id = 123456789012345678
   chat_channel_id = 234567890123456789
   active_chat_id = "Companion"
   mirror_terminal = true
   owner_name = "ricky"
   voice_enabled = true
   owner_user_id = 345678901234567890
   channels = { "234567890123456789" = "Companion", "456789012345678901" = "Friends" }
   screen_trigger_phrases = ["look at my screen", "what's on my screen"]
   ```

   Your own id for `owner_user_id`: right-click your name and choose **Copy User ID**. See Channels below.

**Use private channels.** Everyone who can write in a mapped channel:

- talks to your companion, which uses your Gemini quota. What Neuro remembers is kept per person: guests do not get
  your facts, and you do not get theirs. They do share the recent messages of the channel they write in
- can move Neuro in and out of calls and mute her, with `/join`, `/leave` and `/vmute`

They cannot list or open your saved chats, but they can read what you post in the channel yourself with `/chats` or `/import`.

## Channels

- `channels` maps a channel id to a chat title (or a chat id from `/chats`). The chat is created by the first
  message. Messages in any other channel are ignored, and so are threads, except roleplay threads (see Roleplay).
- `chat_channel_id` is the main channel. Terminal messages are mirrored there, and so is everything that
  belongs to no mapped chat. Map it too, or the bot will not listen in it.
- Without `channels`, `chat_channel_id` talks to `active_chat_id`, as before.
- An answer always goes to the channel that asked.
- Neuro is told who is talking: the display name, and `owner` if the user id is `owner_user_id`, else `guest`.
  With `owner_user_id = 0` everyone is a guest, you included. The name is not saved in the chat history.

## Roleplay

`/rp start scenario:"a noir detective and a talking cat in 1940s London"` opens a public thread with a chat of its own,
where Neuro plays along. Your channels stay as they are. Without a `title` the model makes one (one Gemini request).

- Everyone who can write in the thread can play. Only you (`owner_user_id`) can start, list, rename or end a roleplay.
- What Neuro remembers about you is not used in a roleplay, and nothing from it is remembered. It does not change the
  mood either. The messages are saved as a normal chat: `/chats` lists it.
- Step out of the scene with `(OOC)`.
- Replies may be longer: `reply_max_chars = 600` under `[roleplay]` in `config.toml` (restart the service after a change).
- The bot remembers its threads in `discord_bot/thread_registry.json`, also after a restart. Without that file it ignores
  them; the chats are still in history. Discord archives a thread after a week of silence; just write in it to go on.
- `/rp end` archives the thread for good: the bot then ignores what is written there.

Limits:

- Speech in a call goes to `voice_chat_id`, never to a thread. Replies in a thread are spoken if the bot is in a call.
- Reactions, `/screenshot` and `/watch` do not work in a thread. Asking for a screenshot in words does (see Screenshots).
- If you open the roleplay in the terminal (F4), Neuro plays along there too, but those messages are mirrored to the main
  channel, not to the thread.
- Neuro can still say something by itself in the main channel while you play in a thread.
- If you delete the chat (F4, or in the desktop app), end the roleplay as well: messages in its thread would start a normal chat.

**Characters with a voice.** Put `Cast: Ana | <Fish voice id> Cast: Bob | <Fish voice id>` in the scenario. In a call each of them
speaks with that voice, and the narrator with the usual one. A name without `| id` works too. `[roleplay] cast_enabled = false`
turns it off.

## Screenshots

The bot can show Neuro the primary monitor of the PC it runs on:

- `/screenshot [text]`, or
- just ask, typed, in a call or in a voice note: "look at my screen", "what is on my screen", "can you see my monitor?", "what am I
  looking at?", "take a screenshot". "Don't look at my screen" and "my screen is dirty" do not count. If you attach a picture
  yourself, that one is used instead. `screen_trigger_phrases` adds phrases of your own.

**Only you can do this**, so `owner_user_id` must be set; with `0` screenshots are off. A guest's phrase is
answered as normal text. The picture goes to Gemini, and is not posted in Discord or saved to disk, but the answer
goes to the channel: everyone there can read what Neuro says about your screen.
`screen_trigger_phrases = []` turns the asking off, and leaves `/screenshot`.

## Run

**The easy way:** double-click `neuro.cmd` in the repo root. It opens the terminal chat and runs the service and
the bot behind it, without windows. Ctrl+Q (or closing the window) stops all three. A service or bot that was
already running is used and left running. Their output is in `logs/service.log` and `logs/discord_bot.log`.

**Without the terminal:** double-click `neuro_tray.pyw` (or `neuro-tray.cmd`). The service and the bot run behind a
tray icon; right-click it for Open Discord, Status, Restart Bot and Quit Neuro. Quit stops only what the tray
started. To start it with Windows, put a shortcut to it in the folder that `shell:startup` opens. Its log is
`logs/tray.log`.

**With a window:** the desktop app has the chat, the brain page, Neuro's memories, all settings and her status, and it runs the
service and the bot behind an icon like the tray. You build it once: see `desktop/README.md`. Use it or the tray, not both.

Or start the two parts yourself, from the repo root in two windows:

```powershell
service\.venv\Scripts\python -m core.companion_service
```

```powershell
discord_bot\.venv\Scripts\python -m discord_bot.bot
```

If the service is not running, the bot says so and exits with code 1. If the service stops later,
the bot stays up and reconnects by itself (after 1 s, 2 s, 4 s, 8 s, then every 10 s).

### Start with Windows

This puts a minimized shortcut for each in your Startup folder. Run it from the repo root:

```powershell
$shell = New-Object -ComObject WScript.Shell
$pythons = @{
    'core.companion_service' = (Resolve-Path 'service\.venv\Scripts\python.exe').Path
    'discord_bot.bot' = (Resolve-Path 'discord_bot\.venv\Scripts\python.exe').Path
}
foreach ($module in $pythons.Keys) {
    $link = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Startup')) "neuro $module.lnk"))
    $link.TargetPath = $pythons[$module]
    $link.Arguments = "-m $module"
    $link.WorkingDirectory = (Get-Location).Path
    $link.WindowStyle = 7
    $link.Save()
}
```

At sign-in the bot can start before the service is ready and exit. If that happens, start the bot by
hand. To undo, delete the shortcuts from the folder that `shell:startup` opens.

## What appears where

| Message comes from | In Discord | In the terminal | Spoken in the call |
|---|---|---|---|
| Discord | reply | `[discord] Alice: text`, reply (see replies below) | yes |
| Terminal | `**ricky (terminal)** — text`, reply | reply | no |
| Proactive | message | message | yes |
| Voice (Discord call) | `**ricky (voice):** text`, reply | `[discord voice] ricky: text`, reply | yes |
| `/watch` | reply | `[watch] text`, reply | yes |
| Daily brief | message | message | no |

- `owner_name` is the name on mirrored terminal messages. The bot account posts them.
- Discord's **Reply** feature works: the companion is told which message you answered (up to 300
  characters of it), and the terminal shows `[discord] (replying to Neuro: "...") Alice: text`. The quote is
  not saved in the chat history.
- **Your reactions:** an emoji you put on one of Neuro's messages is feedback. She does not answer it and it costs no request, but
  she sees it with your next message, and the nightly reflection learns from it.
- **Several messages in a row** get one answer: while Neuro is still thinking she starts over with the new one in it.
- **While she was away:** what you wrote in the last 24 hours while the bot was off gets one answer when it is back.
- **Files:** she reads a picture (one per message; large ones and GIFs come smaller), and the start of a text file.
- **Neuro's reactions:** Neuro sometimes puts an emoji on your message, or on the mirrored line if you
  typed it in the terminal. This needs the Add Reactions permission.
- Emoji in replies are shown but not spoken.
- `mirror_terminal = false` keeps everything typed in the terminal out of Discord. While it is on,
  terminal messages are posted from **every** chat, not only the Companion one.
- Replies are only spoken while the bot is in a voice call and not muted (see Voice).
- `active_chat_id` is the chat for messages Neuro starts by itself. Without `channels` it is also the chat that
  `chat_channel_id` talks to.
- **Renaming a chat:** a Discord channel can be renamed freely. If you rename the saved chat (F4), also change its name
  in `channels`, `active_chat_id` and `voice_chat_id`; otherwise a new, empty chat with the old name is started.
- One image per message is sent to the model (png, jpg or webp, up to 5 MB). Other files become
  `[attachment: name]`.

## Voice

The bot can join a voice channel, speak Neuro's replies there, and listen to you (see Talking to Neuro in a call).

1. **Install ffmpeg**, then open a new terminal so that it is on `PATH`:

   ```powershell
   winget install Gyan.FFmpeg
   ```

   ```powershell
   ffmpeg -version
   ```

   The Python side (PyNaCl, davey) comes with `discord_bot/requirements.txt`.

2. **Give the bot Connect and Speak** (and View Channel, if the voice channel is private), either way:
   - invite it again from **URL Generator** with **Connect** and **Speak** added to the permissions above, or
   - on the voice channel: **Edit Channel > Permissions**, add the bot, and allow **Connect** and **Speak**.

3. In the companion channel:
   - `/join <channel>` joins a voice channel.
   - `/leave` leaves it and clears the mute.
   - `/vmute` turns the bot's voice off or on. It stays in the call.
   - `/vcstatus` shows which channel it is in.
   - `/autovoice on` and `/autovoice off` (owner only): see The bot follows you.

Settings under `[discord]`; restart the service and the bot after a change:

- `voice_enabled = false` refuses `/join`, and the bot does not follow you.
- `auto_voice = false`: the bot does not follow you.

Good to know:

- Answers to messages typed in the terminal are not spoken.
- A new reply cuts off the one that is still playing.

### The bot follows you

With `auto_voice = true` (the default) and your `owner_user_id`, the bot joins the voice channel you join, moves when you
move, and leaves when you leave, also if friends are still in the channel. It posts nothing about it. With
`voice_listen = "owner"` it also listens to you from then on, as after `/join`.

- `/leave` while you are in the call: the bot stays out until you leave or change channel, or until `/join`.
- `/join` to another channel than yours: the bot stays there until you leave or change channel.
- `/autovoice off` stops the following until the bot restarts, `/autovoice on` turns it on again.
- It does not join the AFK channel or a stage. If you go there, it stays where it was.
- If it is thrown out of the call, or cannot join (for example without Connect), it tries again: after at most 25 seconds,
  or 60 seconds if joining failed. The bot's log says why.

### Talking to Neuro in a call

Once the bot is in your call, just talk. A pause of 0.6 seconds ends a sentence; it is transcribed on this PC (faster-whisper
`base.en`), posted as `**ricky (voice):** text`, and answered in the call. Ask what
is on your screen, and Neuro looks at it (owner only, as in text).

Settings under `[discord]`; restart the bot after a change:

- `voice_listen`: whom it listens to.
  - `"owner"` (default): only you, so `owner_user_id` must be set. Nobody else's audio is even decoded.
  - `"off"`: nobody. The bot joins deafened.
- `barge_in = true` (default): you can interrupt Neuro. After about 0.4 seconds of talking she stops, and hears your sentence
  from its first word. A cough does not stop her. If she keeps interrupting herself, your speakers are too loud for your
  microphone: use headphones, or `barge_in = false`, and she hears nothing while she speaks.
- `voice_wake_word`: if set, a sentence must contain it (upper and lower case do not matter), yours too.
- `voice_chat_id`: the chat that speech goes to. Transcripts and answers are posted in that chat's channel.
- `log_voice_transcripts = false` does not post what was said.
- `whisper_model`: `"base.en"` (default), or `"tiny.en"`, which needs less RAM but mishears more.

Limits:

- Something you say while the last answer is still being written waits for its turn. Several sentences are answered together.
- English only. Speech longer than 15 seconds is cut into parts. The model is loaded by `/join`, so a
  sentence right after it takes a few seconds longer, and `/leave` frees its memory.
- It works only with the exact discord.py and davey versions in `requirements.txt`: Discord calls are end-to-end
  encrypted, and the bot reads a private part of discord.py to decrypt them. With other versions it does not listen.

## Voice notes

Send a voice message, or attach an .ogg, .opus, .mp3, .wav or .m4a file, in a mapped channel or a roleplay thread. It is
transcribed on this PC with `whisper_model` (English only) and answered like a typed message: Neuro gets `[voice note] text`.
Anyone who can write in the channel can do this, also with `voice_listen = "owner"`. The transcript is saved in the chat history,
but not posted or logged. If nothing can be made out, the bot says "couldn't hear that voice note".

Settings under `[voice_notes]`; restart the bot after a change: `enabled = false` turns it off, and larger files than `max_mb = 10`
are only mentioned to Neuro by name. Of a long recording only the first 5 minutes are heard. The first voice note takes a few
seconds longer, because the model is loaded; it is freed after 2 minutes without one.

## Your own Discord profile

While Neuro runs and the Discord app is open on the same PC, your profile and the member list say "Training Neuro", with the bot's
picture, how long she has been running, and a line like `20 memories · 4 links · 6% load`. Load is how much of today's Gemini requests is
used up. Pointing at the picture shows today's messages and the number of topics. It is renewed every minute, and goes away when Neuro is closed.

**Everyone who can see your profile sees it.** It has numbers only, never what Neuro remembers. If it does not show up, look in Discord's
settings whether your activity is shared. To turn it off, set `enabled = false` under `[rich_presence]` and restart the bot.

## Daily brief

With `[brief] enabled = true` (off by default) Neuro posts one message a day, at or after `time_local` ("HH:MM", the time of the
computer the service runs on): what you talked about yesterday, your reminders for today, something Neuro remembered about you, and
the beginning of yesterday's diary entry. What is empty is left out. It goes to the channel of `chat_id` (empty =
`active_chat_id`; write it exactly as in `channels`), or to the main channel if that chat has none.

**Everyone in that channel can read it**, and "yesterday" covers all chats except roleplays, also those from the terminal. Private
reminders are not listed. It costs one Gemini request and waits until the bot is connected. Restart the service after a change.

## What Neuro can do by herself

Just ask ("remind me in 2h to call Anna"). While she answers, Neuro can save, list and forget what she knows about you, set and
list or cancel reminders, search the web and all your chats ("what did I say about the exam last week?"), roll dice, flip a coin and pick an option. Today's diary entry and the stats are for
the owner only, and so is the web search while `[search] owner_only = true`. A guest only ever reaches their own memories and reminders.

- A reminder set from the terminal comes in the main channel, and needs `owner_user_id`.
- After a web search she cannot save, forget or set anything in the same turn, so that a web page cannot make her do it.
- What she forgets is hidden, not deleted. A fact that you pinned on the brain page she cannot forget.
- Each round of tools is one more Gemini request, at most `[tools] max_rounds` (3) and then the answer. `[tools] enabled = false` turns
  it off. She has no tools in a roleplay, for reactions, for `/watch`, and when she speaks up by herself.

## Commands

They work in every mapped channel. All of `/rp` except `list` also works elsewhere on the server.

Neuro remembers them: a command and its answer are written into the channel's chat, except `/personality`, and except in a roleplay.
`[discord] record_commands = false` turns that off, `record_commands_in_roleplay = true` includes roleplays.

- `/chats` (owner only) lists recent chats with their ids.
- `/diary today` reads Neuro's diary entry of today, and has it written if there is none yet; `/diary list` and
  `/diary show <2026-12-23>` are for older ones (owner only). The entry is posted in the channel, where everyone can read it.
- `/doc ask <question>` answers from the stored documents, `/doc list` lists them. `/doc add <file>` (.txt or .md, up to
  `[doc_rag] max_file_mb`) and `/doc remove <name>` are owner only. Everyone in the channel can ask about every document.
- `/import <chat_id>` (owner only) replays a chat into a new public thread of the current channel, oldest first. It takes an id or a
  title. Discord limits how fast bots post, so long chats take a while. Messages you write in the
  thread are not sent to the companion.
- `/mood` shows Neuro's energy and mischief. It costs no request.
- `/note add <text>` (owner only) leaves Neuro an instruction on how to behave. It is used when Neuro talks to you, not with
  guests or in roleplays. One line of up to 200 characters, 40 notes at most; the oldest makes room. `/note list` shows them.
  `/note remove <number>` removes one, by its number in that list; the notes after it move up a number. The notes are visible in
  the channel. To change one, edit `memory/persona_notes.md`.
- `/personality <name>` (owner only) changes how Neuro talks to you, from your next message on: `default` is the dry, teasing Neuro,
  the others are your own, from `memory/personalities.toml` (see "Make her yours" in the main README). She stays the same person: memories, mood and the conversation go on. It holds in every
  channel, in calls, in the terminal (while the service runs) and when she speaks up by herself, until you switch again, also after a restart. Not in
  roleplays, and her diary and the daily brief keep their usual voice. It costs no request.
- `/remind in <10m> <text> [private]` reminds you in the same channel: after a time (s, m, h or d, from 10 seconds) or at one, such as `18:30`,
  `tomorrow 9:00`, `friday 18:00` or `2026-12-28 09:00`, up to a year ahead. Or again and again: `every weekday 8:30`, `every 2 hours` (15
  minutes at least), `every month on the 1st at 10:00`; `/unremind` ends the series. With `private`
  it comes as a direct message, and `/reminders` shows it as "(private)". If Discord refuses the message, Neuro tells you once
  in the channel, without the text, and keeps trying for about a day before dropping it: allow direct messages from server members in
  the server's privacy settings. `[reminders] dm_option = false` removes the option. `/reminders` lists yours and
  `/unremind <id>` cancels one.
- `/search <query>` looks something up on the web and shows the sources (owner only while `[search] owner_only = true`). It needs a
  LangSearch key: `service\.venv\Scripts\python -m keyring set langsearch api_key`.
- `/rp start <scenario> [title]` starts a roleplay in a new thread, `/rp list` lists the running ones (both owner only). In the thread:
  `/rp status`, `/rp rename <new_title>` and `/rp end`. See Roleplay.
- `/say <text>` posts the text in Neuro's voice as an MP3 file (owner only), up to `[tts_say] max_chars` characters (800).
  Emoji are left out of the speech. It uses Fish Audio, not Gemini, and works without a voice call.
- `/screenshot [text]` shows Neuro your screen (owner only, see Screenshots).
- `/status` shows today's requests of each model, the model that answers now, and the mood. Google allows 500 a day for each model
  (`[quota] daily_limit`), so after 450 requests (`switch_model_at`) the fallback model answers until the limits start again at midnight
  in Los Angeles. `switch_model_at = 0` turns that off. Restart the service after a change.
- `/watch on` (owner only) shows Neuro your screen every 600 seconds, at most 6 times an hour, and it comments in that
  channel. The first capture comes after one interval. `/watch off` stops it and `/watch status` says whether it runs.
  It is off after a restart of the bot. Change `interval_s` and `max_per_hour` under `[watch]` in `config.toml`.

## Problems

| Log message | Fix |
|---|---|
| `no Discord bot token` | step 3 |
| `Discord rejected the bot token` | reset the token (step 2) and store the new one |
| `turn on Message Content Intent` | step 2 |
| `cannot open chat_channel_id` | check the id, and that the bot can see the channel |
| `cannot open channel ... from [discord] channels` | the same, for a channel in `channels` |
| `could not capture the screen` | `ModuleNotFoundError`: install `discord_bot/requirements.txt` again. Otherwise the PC may be locked |
| `slash commands not registered` | check `guild_id`, and invite again with `applications.commands` |
| `companion service not reachable` | start `service\.venv\Scripts\python -m core.companion_service` first |
| none, but the bot lights up green in the call and you hear nothing | wrong discord.py/davey pair: start the bot with `discord_bot\.venv\Scripts\python`, and install only the pinned versions |
| `not listening in calls: ...` | the log line says what is missing, usually `owner_user_id` or a package |
| `stopped listening` | `/leave`, then `/join` |
| `could not follow the owner` | the log line says why, usually the Connect or Speak permission |
| `ffmpeg not found or not runnable` | install ffmpeg (see Voice), then restart the bot from a new terminal |
