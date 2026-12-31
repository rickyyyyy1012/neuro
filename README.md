# Neuro

Neuro is a local AI assistant for Windows. You can chat with it on Discord (text or voice), in a desktop app, or in the terminal.
It keeps persistent memory on your PC, supports configurable personas and moods, and can run on free tiers using Google's Gemini API.

This is a personal project shared so that others can set up their own instance. It targets Windows and assumes you are comfortable
running commands in PowerShell and editing a TOML config file.

- [What it can do](#what-it-can-do)
- [How it fits together](#how-it-fits-together)
- [What you need](#what-you-need)
- [Setup](#setup)
- [Connect Discord](#connect-discord)
- [Optional extras](#optional-extras): voice, web search, desktop app
- [Everyday use](#everyday-use)
- [Customization](#customization)
- [Privacy](#privacy)
- [Free limits](#free-limits)
- [Backups, updates and starting over](#backups-updates-and-starting-over)
- [When something goes wrong](#when-something-goes-wrong)
- [For developers](#for-developers)
- [Status and licence](#status-and-licence)

## What it can do

**On Discord**

- Chats in the channels you choose. Handles attached images (one per message), replies, emoji reactions, and voice notes.
- Joins voice calls. Automatically follows you in, listens only to you, replies out loud, and stops when you interrupt.
- Captures and reads your screen when you ask ("what's on my screen?").
- Runs roleplay sessions in dedicated threads, with optional per-character voices.
- Includes 35 slash commands: reminders, diary, web search with sources, document Q&A, and more.

**Automation & memory**

- Summarizes each conversation into dated episode notes for future context.
- Stores facts about you and retrieves them by semantic similarity. New facts are sorted within a minute (topics, links, and duplicates), and once a day (or after ten new ones) memory consolidation merges duplicates and retires outdated entries.
- Saves behavioral corrections immediately (for example, "stop ending every message with a question").
- Uses tool calling during replies: setting reminders (including recurring ones like "every weekday at 8:30"), searching the web, forgetting facts, and rolling dice.
- Tracks mood values that drift over time, with optional proactive check-ins when idle (disabled until you set `[idle] proactive_max_per_hour`).

**On your PC**

- A terminal chat, a system tray icon, and a desktop app with pages for chat, memory (with topic filters), backups, settings, and status, plus `Ctrl+K` to jump to pages and search memories.
- A 3D memory map in the browser where you can pin, boost, or forget facts, replay how memory grew over time, highlight new entries since your last visit, and view mood history over the last 24 hours. The desktop app also displays episode notes.
- Hourly backups of memory and chat history, plus a CLI restore command.

## How it fits together

```mermaid
flowchart LR
    you(["You"]) --> bot["Discord bot"]
    you --> term["Terminal chat"]
    you --> app["Desktop app"]
    bot --> svc
    term --> svc
    app --> svc
    svc["Companion service<br/>on your PC"] --> data[("Memory and chats<br/>on your PC")]
    svc --> gemini["Gemini"]
    svc -. optional .-> fish["Fish Audio<br/>voice (TTS)"]
    svc -. optional .-> lang["LangSearch<br/>web search"]
```

One local service manages persona, memory, and chat history. The Discord bot, terminal chat, and desktop app all connect to it.
Memory is shared across every client, and you can continue your Discord chat on the PC under `Companion` (press F4 in the terminal).

For each message (except in roleplay chats), the service builds a prompt from the persona and mood, a running summary, recent
conversation notes, up to eight matching memories, and the last 60 messages of that chat. That costs one Gemini request, or up to
four when tools are used.

## What you need

| What | For | Cost |
|---|---|---|
| Windows 11, 64-bit | everything | |
| Python 3.12 and Git | everything | free |
| A Gemini API key | everything | free tier |
| A Discord account and a private server (the **+** on the left in Discord) | Discord | free |
| A Fish Audio key and ffmpeg | voice (TTS) | free model, within fair-use limits |
| A LangSearch key | web search | free plan |
| Node.js, Rust and Visual Studio Build Tools | building the desktop app | free, but several GB |

Without the desktop app, expect about 1 GB of disk space, or 1.7 GB with ffmpeg.

## Setup

Six steps to get Neuro running in the terminal. Discord, voice, and the desktop app are optional and come afterward.

### 1. Install Python and Git

In PowerShell, run one line at a time. If winget asks to accept its terms, type `Y` and press Enter.

```powershell
winget install --id Python.Python.3.12 -e
winget install --id Git.Git -e
winget install --id Microsoft.VCRedist.2015+.x64 -e
```

The last package is the Microsoft C++ runtime required by the memory and speech recognition libraries. Many PCs already have it.

Close and reopen PowerShell so the updated PATH is loaded. `py -3.12 --version` should report `Python 3.12.x`, and
`python --version` should report 3.12 or higher.

### 2. Clone the repository

```powershell
git clone https://github.com/rickyyyyy1012/neuro.git
cd neuro
```

This creates the `neuro` folder, normally in `C:\Users\<you>`. Run all remaining commands from inside it (`cd neuro`).

### 3. Install dependencies

First install the packages for the terminal chat and tray icon:

```powershell
python -m pip install -e ".[gemini,memory]"
```

Then set up the companion service. This creates a dedicated virtual environment in `service\.venv` and downloads the local embedding
model (about 90 MB):

```powershell
powershell -ExecutionPolicy Bypass -File service\setup.ps1
```

This takes a few minutes and is silent for most of them. Any warning about `HF_TOKEN` is harmless. It finishes with
`service venv ready`.

### 4. Store your Gemini API key

Create a key at <https://aistudio.google.com/apikey> (requires a Google account, 18+). Store it in the Windows credential store:

```powershell
service\.venv\Scripts\python -m keyring set neuro-chat api_key
```

Paste the key when prompted (right-click if Ctrl+V does not work) and press Enter. Input is hidden, and no output means it succeeded.
Keys are never saved in `config.toml`.

### 5. Set your name

Run `notepad config.toml`, find `owner_name = "ricky"`, and replace the value with your name. It lives under `[discord]`, and is used
for PC clients (on Discord, your Discord display name is used instead).

### 6. Start Neuro

Double-click `neuro.cmd` in the folder, or run `.\neuro.cmd`. The terminal chat opens. Once it shows `Service: attached`, type a
message and press Enter. Press **Ctrl+Q** to exit and stop the processes it started.

When you close it, it may note that the Discord bot is not configured yet—that is covered in the next section.

## Connect Discord

Create a Discord bot application that connects to the local companion service.

> **Use a private server with only you and the bot in it.** Anyone who can post in the configured channel can consume your Gemini
> quota. Slash command output is visible in the channel, including diary entries, chat lists, and `/import` replays.

1. **Install the bot's environment.** It uses its own Python 3.12 virtual environment:

   ```powershell
   py -3.12 -m venv discord_bot\.venv
   discord_bot\.venv\Scripts\python -m pip install -r discord_bot\requirements.txt
   ```

2. **Create the bot.** Open <https://discord.com/developers/applications>, select **New Application**, and give it a name. On the
   **Bot** page:
   - under **Privileged Gateway Intents**, enable **Message Content Intent** and save;
   - click **Reset Token** and copy the token (Discord displays it only once).

3. **Store the bot token:**

   ```powershell
   service\.venv\Scripts\python -m keyring set discord token
   ```

4. **Invite the bot.** Copy the **Application ID** from **General Information**, substitute it into the URL below, open it in a
   browser, and select your server:

   ```
   https://discord.com/oauth2/authorize?client_id=YOUR_APPLICATION_ID&scope=bot+applications.commands&permissions=309240892480
   ```

   This requests: View Channels, Send Messages, Send Messages in Threads, Create Public Threads, Read Message History, Attach Files,
   Add Reactions, Connect, and Speak. If the target channel is private, grant the bot access under **Edit Channel > Permissions**.

5. **Add your three Discord IDs.** In Discord, enable **User Settings > Advanced > Developer Mode**. Right-click your server, the
   target text channel, and your profile to copy each ID. In `config.toml` under `[discord]`, replace the `0` placeholders (no quotes):

   ```toml
   guild_id = 123456789012345678         # your server
   chat_channel_id = 234567890123456789  # the text channel
   owner_user_id = 345678901234567890    # your user id
   ```

   Set `owner_user_id` before chatting on Discord. Otherwise the bot treats you as a guest, and memories saved under a guest ID are
   not merged into the owner profile. If you publish your repository, [keep these IDs out of git](#backups-updates-and-starting-over).

6. **Restart Neuro** with `neuro.cmd` and send a message in the channel. If there is no reply, check `logs\discord_bot.log` and
   [When something goes wrong](#when-something-goes-wrong).

Two defaults under `[discord]` that are easy to change:

- Messages typed in the terminal or desktop app are mirrored to the Discord channel. Set `mirror_terminal = false` to disable this.
- The bot automatically follows you into voice channels (excluding AFK and Stage channels) and posts transcripts as text. Set
  `auto_voice = false` and `log_voice_transcripts = false` to disable these.

See [`discord_bot/README.md`](discord_bot/README.md) for multi-channel setup, roleplay threads, screenshots, voice notes, the daily
brief, and full command details.

## Optional extras

### Voice

Enables spoken replies in Discord voice calls and MP3 output via `/say`.

1. Create an API key at <https://fish.audio/app/api-keys> and store it:

   ```powershell
   service\.venv\Scripts\python -m keyring set fish-audio api_key
   ```

2. Install ffmpeg (used to stream audio into calls):

   ```powershell
   winget install --id Gyan.FFmpeg -e
   ```

3. Restart Neuro.

Join a voice channel and the bot follows you in (or use `/join`). A short pause ends your utterance. Speech-to-text runs locally on
your PC (English only). The first call downloads the Whisper model (about 150 MB).

`config.toml` defaults to the free Fish Audio model, `s3-pro-free`. If you change it, copy the name exactly—Fish Audio bills unknown
model names to the paid model.

### Web search

Create an API key in the [LangSearch dashboard](https://langsearch.com/dashboard) under **API keys** and store it:

```powershell
service\.venv\Scripts\python -m keyring set langsearch api_key
```

This enables `/search` and allows tool-driven web lookups during chat.

### Desktop app

A native window for chat, memory, backups, settings, and status, plus a system tray icon. Requires:

- Node.js 22.12 or newer: `winget install --id OpenJS.NodeJS.LTS -e`
- Rust: `winget install --id Rustlang.Rustup -e`
- [Build Tools for Visual Studio](https://visualstudio.microsoft.com/visual-cpp-build-tools/) with the **Desktop development with C++**
  workload

Open a new PowerShell window, navigate to `neuro`, and build:

```powershell
cd desktop
npm.cmd install
npm.cmd run tauri build
cd ..
```

The first build takes several minutes and about 2 GB. (`npm.cmd` is used because PowerShell's execution policy can block plain `npm`.)

Run `desktop\src-tauri\target\release\neuro.exe` (or create a shortcut to it). It starts the service and bot automatically, so you do
not need `neuro.cmd` running alongside it. See [`desktop/README.md`](desktop/README.md) for more details.

To delete a chat in the desktop app, hover over it in the list and click the trash icon. In the terminal chat, press F4, then D twice.

## Everyday use

| Launch with | What starts | Stop with |
|---|---|---|
| `neuro.cmd` | terminal chat, companion service, and Discord bot | Ctrl+Q |
| `neuro-tray.cmd` | companion service and Discord bot behind a tray icon | right-click the icon, **Quit Neuro** |
| `neuro.exe` | desktop app, companion service, and Discord bot | right-click its tray icon, **Quit Neuro** (closing the window hides it) |

Neuro responds only while one of these is running. To launch at login, place a shortcut to `neuro-tray.cmd` or `neuro.exe` in the
folder opened by `Win+R` → `shell:startup`.

**Terminal shortcuts:** F1 settings, F2 copy last reply, F3 theme, F4 chat history, Ctrl+N new chat, Ctrl+Q quit.

**Memory map:** select **Open Brain** from the tray menu, or open the **Brain** page in the desktop app. **2D** lays it flat, **Customize**
changes colours, names and sizes, **Recap** makes a short film of what is new, and **Why?** under a reply shows the memories behind it.

<details>
<summary><b>All 35 slash commands on Discord</b></summary>

Commands marked with \* are owner-only. `[ ]` denotes optional arguments.

| Command | What it does |
|---|---|
| **Assistant** | |
| `/status` | today's request count, active model, and current mood |
| `/mood` | current energy and mischief values |
| `/personality <name>` \* | switches the active persona |
| `/note add <text>` \*, `/note list` \*, `/note remove <number>` \* | standing behavioral instructions |
| **Reminders, diary, web, documents** | |
| `/remind in <10m> <text> [private]` | schedules a reminder (10s to 1 year, one-off or recurring); `private` sends a DM |
| `/reminders`, `/unremind <id>` | lists or cancels reminders |
| `/diary today` \*, `/diary list` \*, `/diary show <day>` \* | views diary entries; `today` generates one if missing |
| `/search <query>` \* | searches the web and returns sources |
| `/doc add <file>` \*, `/doc remove <name>` \*, `/doc list` | manages `.txt` and `.md` documents for Q&A |
| `/doc ask <question>` | answers questions against indexed documents |
| **Voice and screen** | |
| `/join <channel>`, `/leave` | joins or leaves a voice channel |
| `/vmute`, `/vcstatus` | toggles voice output; shows current voice channel |
| `/autovoice on` \*, `/autovoice off` \* | toggles auto-follow until the bot restarts |
| `/say <text>` \* | synthesizes text as an MP3 attachment |
| `/screenshot [text]` \* | sends the primary monitor to the model |
| `/watch on` \*, `/watch off` \*, `/watch status` | periodically captures the screen every 10 minutes |
| **Roleplay** | |
| `/rp start <scenario> [title]` \* | starts a roleplay in a new thread |
| `/rp rename <title>` \*, `/rp end` \* | renames or ends the roleplay in the current thread |
| `/rp status`, `/rp list` \* | shows the current or all active roleplays |
| **Chats** | |
| `/chats` \* | lists the 15 most recent chats with their IDs |
| `/import <chat>` \* | replays a saved chat into a new public thread |

</details>

## Customization

- **Persona.** You can define alternate personas and switch between them with `/personality`. Create `memory\personalities.toml`
  (gitignored) and restart Neuro:

  ```toml
  [pirate]
  who = "a retired pirate captain: loud, loyal, and full of stories."
  manner = """
  - Talk like an old sailor, but keep it easy to read. Never say "as an AI".
  - When the user is sad or serious, drop the act and be kind."""
  switched = "Arr, back on deck."
  ```

  `who` follows `"You are Neuro, "`, `manner` lists style rules, and `switched` is the reply when switching to it.
- **Behavioral notes.** `/note add stop ending every message with a question` remains active until removed with
  `/note remove <number>` (see `/note list`). Up to 40 notes are kept.
- **Voice.** Set `voice_id` under `[tts]` to any voice ID from [Fish Audio](https://fish.audio).
- **Name.** There is no config key for it. It is embedded in prompts in `core/persona.py` and six files in `core/features/`:
  `diary.py`, `daily_brief.py`, `guest_summary.py`, `episodes.py`, `consolidation.py`, and `reflection.py`.

All settings live in [`config.toml`](config.toml) with inline comments. Restart Neuro after editing. The desktop app's **Settings**
page explains each option; a few (such as Discord IDs) can only be edited in the file.

Common settings:

| Setting | Default | What it does |
|---|---|---|
| `[discord] owner_name` | `"ricky"` | name used for PC-typed messages |
| `[discord] mirror_terminal` | `true` | mirrors PC-typed messages into the Discord channel |
| `[discord] auto_voice` | `true` | follows you into and out of voice channels |
| `[discord] voice_listen` | `"owner"` | `"off"` enables voice output without listening |
| `[discord] barge_in` | `true` | allows interrupting spoken replies by talking (use headphones or disable if it self-triggers) |
| `[discord] log_voice_transcripts` | `true` | posts voice call transcripts to the text channel |
| `[discord] channels` | `{}` | maps extra channel IDs to separate chats; include the main channel or it stops listening there |
| `[companion] max_reply_chars` | `1800` | max length for typed replies (spoken replies cap at 800; roleplay has its own limit) |
| `[idle] proactive_max_per_hour` | `0` | max proactive messages per hour (`0` disables them) |
| `[brief] enabled` | `false` | sends a daily morning summary (yesterday, reminders, recalled memory, diary snippet) |
| `[tools] enabled` | `true` | enables tool calling for reminders, web search, and forgetting facts |
| `[search] owner_only` | `true` | restricts web search to the owner |
| `[quota] daily_limit` | `500` | daily request limit per model (see [Free limits](#free-limits)) |

## Privacy

Memory, chats, documents, and backups stay on your PC. Speech-to-text and semantic search run locally as well. The companion service
binds to loopback only and requires a per-start random token. API keys are stored in the Windows credential store.

Data sent externally:

| Destination | What | When |
|---|---|---|
| Google (Gemini) | your message and image, the last 60 messages of the chat (including slash commands and answers), recalled facts, your name, and the current time | every turn and proactive message |
| Google (Gemini) | a screenshot of your primary monitor | on `/screenshot`, screen trigger phrases, or while `/watch` is enabled |
| Google (Gemini) | relevant chat excerpts, memories, documents, or web results | summaries, episode notes, diary, daily brief, fact sorting, nightly consolidation and reflection, `/doc ask`, and `/search` |
| Fish Audio | text to synthesize | voice calls and `/say` |
| LangSearch | search query | web search |
| Discord | messages you send (and PC messages unless `mirror_terminal = false`), attached files, replies, and voice audio | while the bot runs |

Important notes:

- **On Gemini's free tier, Google may use submitted content to improve its products, and human reviewers may read it.** Per the
  [Gemini API terms](https://aistudio.google.com/docs/terms), do not send personal, sensitive, or confidential information. In the EEA,
  Switzerland, and the UK, stricter paid-tier rules apply to the free tier, though multi-user setups require a paid plan.
- **Screen requests send a capture of your main monitor to Google.** Phrases such as "what's on my screen?", "look at my screen", or
  "take a screenshot" trigger it automatically. Simply mentioning a screen is not meant to trigger it, though intent detection can be
  imperfect. Set `screen_trigger_phrases = []` under `[discord]` to restrict captures to `/screenshot` and `/watch`. Screenshots are
  never saved to disk or posted to Discord.
- **Forgetting only hides a memory**; the source chat remains. Deleting a chat removes its messages permanently, but not extracted
  facts or older backups. See [Backups, updates and starting over](#backups-updates-and-starting-over) to wipe local data. Discord
  messages must be deleted in Discord.

## Free limits

Google enforces daily request limits per model. Neuro is configured with two models at 500 requests each. Once the default model hits
450 requests, the fallback takes over until midnight Pacific time (Los Angeles), when counters reset. At 900 of 1,000 total requests,
proactive/background tasks pause to preserve quota for interactive turns. Check `/status` for current usage.

If your quota differs, check [Google AI Studio](https://aistudio.google.com) and adjust `[quota]` in `config.toml`:

- `daily_limit`: daily cap for a single model
- `switch_model_at`: threshold to switch to the fallback (must be below your real cap)
- `reserve_for_user`: quota held back for interactive turns (setting this too high disables background tasks)

## Backups, updates and starting over

**Backups.** While running, the service copies memory and chat history to `backups\` every hour, grouped by day (UTC). All backups from
today are kept, plus the last backup of each previous day for 14 days. Adjust `every_hours` and `keep` under `[backup]` in
`config.toml` or via the desktop app's **Settings** page.

To restore a backup, quit Neuro, list available copies, and restore the one you want:

```powershell
python -m core.restore
python -m core.restore 2026-12-22-2015
```

Memory and chats revert to that snapshot (old reminders may fire again). Current data is moved to a `before-restore-...` folder inside
`backups\`, which can be restored in the same way to undo. `config.toml` is never modified.

The desktop app's **Backups** page previews the contents of each backup and shows what a restore would add, overwrite, or remove.
Restores are performed only via the CLI command.

**Updates.** Quit Neuro first. Because local edits to `config.toml` conflict with `git pull`, back it up temporarily:

```powershell
copy config.toml config.local.bak
git checkout -- config.toml
git pull
copy config.local.bak config.toml
```

If you modified other tracked files (such as `core/persona.py`), run `git stash` before `git pull` and `git stash pop` after. Re-run
step 3 of Setup (and step 1 of Connect Discord if used) in case dependencies changed, and rebuild the desktop app if you use it.

**Moving to another PC.** Complete setup on the new machine, then copy `memory\`, `history\`, `config.toml`, and
`discord_bot\thread_registry.json`. Re-store all API keys in the credential store.

**Starting over.** Quit Neuro and delete `memory\`, `history\`, and `discord_bot\thread_registry.json`. Delete `backups\` and `logs\`
as well if you want a completely clean slate.

**Keeping Discord IDs out of git.** If you fork or publish your copy, run this so git ignores local changes to `config.toml`. Undo
with `--no-skip-worktree` before pulling updates, then re-apply it afterward:

```powershell
git update-index --skip-worktree config.toml
```

## When something goes wrong

Check `logs\service.log` or `logs\discord_bot.log` first.

| Symptom | Fix |
|---|---|
| `python` is not found or opens the Microsoft Store | open a new PowerShell window; if the Store still opens, disable `python.exe` under Settings > Apps > Advanced app settings > App execution aliases |
| `Python 3.12 was not found` | install Python 3.12 as in Setup step 1, even if a newer version is installed |
| `ModuleNotFoundError` when running `neuro.cmd` | re-run the first command in Setup step 3 using the same `python` that appears first on your `PATH` |
| `No Gemini key ... yet` | complete Setup step 4 |
| `Companion error: GeminiError` | verify the API key and internet connection, re-run Setup step 4, then restart Neuro |
| `Service: attached` never appears | the service failed to start (on Python 3.15 the fallback only reports `memory needs fastembed`; do not install it there). Quit and inspect `logs\service.log`; if a module is missing, re-run the second command in Setup step 3 |
| `Rate limited by Gemini` | wait a minute; if it persists, see [Free limits](#free-limits) |
| `cannot listen on port 8765` in `service.log` | another process is using that port; change `port` under `[service]` |
| `TOMLDecodeError ... (at line ...)` | syntax error or duplicate key in `config.toml`. If at line 1 column 1, re-save as **UTF-8** (without BOM). `git checkout -- config.toml` resets the file |
| `set guild_id and chat_channel_id` | complete Connect Discord step 5 |
| `turn on Message Content Intent` | complete Connect Discord step 2 |
| `cannot open chat_channel_id` | verify the channel ID and bot permissions |
| Bot is online but ignores messages | verify you are posting in the configured `chat_channel_id` |
| `Only my owner ...` when using your account | check `owner_user_id` is set correctly (not `0`) |
| No slash commands appear | check `guild_id` and re-invite using the URL in Connect Discord step 4 |
| Bot joins voice but produces no audio | verify the Fish Audio key and ffmpeg (see [Voice](#voice)) |
| Bot joins voice but does not hear you | set `owner_user_id` and restart Neuro |

See [`discord_bot/README.md`](discord_bot/README.md#problems) for additional bot-specific troubleshooting.

## For developers

| Folder | Contents |
|---|---|
| `core/` | companion service: brain, persona, memory, history, tools, TTS |
| `core/features/` | service plug-ins: diary, web search, documents, brain page, consolidation, reflection |
| `discord_bot/` | Discord bot and its plug-ins under `features/` |
| `providers/` | Gemini client and fake provider for tests |
| `ui/`, `app.py` | terminal chat (Textual) |
| `desktop/` | desktop app (Tauri 2, React, Rust) |
| `launcher.py`, `neuro_tray.pyw` | process launchers |
| `tests/` | offline test suite |

Run tests from the repository root:

```powershell
python -m pip install pytest pytest-asyncio discord.py numpy
python -m pytest
```

To run locally without API keys, start the service with the fake provider and launch the terminal chat (`python -m app`) in a second
window:

```powershell
service\.venv\Scripts\python -m core.companion_service --fake --service-file memory\service.json
```

Plug-in features are modules with a `setup()` function registered in [`core/features/_registry.py`](core/features/_registry.py)
(service) or [`discord_bot/features/_registry.py`](discord_bot/features/_registry.py) (Discord commands).

See [`HANDOFF.md`](HANDOFF.md) for architecture details and design decisions, [`AGENTS.md`](AGENTS.md) for repository rules, and
[`docs/history.md`](docs/history.md) for project history.

## Status and licence

Text chat and voice calls on Discord have been used regularly. Newer features—reminders, roleplay, diary, documents, the daily brief,
and the desktop app—are tested offline but have less real-world usage, so expect rough edges.

Targets Windows only. The Python components may run elsewhere if launched manually (untested); the desktop app builds on Windows only.

Licensed under the [MIT License](LICENSE). [three.js](https://threejs.org), used for the 3D memory map, is also MIT-licensed.
