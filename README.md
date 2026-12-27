# Neuro

Neuro is an AI companion that lives on your own Windows PC. You talk to her on Discord, by text or in a voice call, or in a window
on your desktop. She remembers what you tell her, has moods and a character of her own, and can speak up by herself if you want. She
runs on free plans: Google's Gemini does the thinking, and her memory is stored on your PC.

This is a personal project, built by one person for their own PC and shared so that you can set up a Neuro of your own. It is for
Windows, and you need to be comfortable with pasting commands into PowerShell and editing a text file.

- [What she can do](#what-she-can-do)
- [How it fits together](#how-it-fits-together)
- [What you need](#what-you-need)
- [Set her up](#set-her-up)
- [Connect Discord](#connect-discord)
- [Optional extras](#optional-extras): voice, web search, desktop app
- [Everyday use](#everyday-use)
- [Make her yours](#make-her-yours)
- [Privacy](#privacy)
- [Free limits](#free-limits)
- [Backups, updates and starting over](#backups-updates-and-starting-over)
- [When something goes wrong](#when-something-goes-wrong)
- [For developers](#for-developers)
- [Status and licence](#status-and-licence)

## What she can do

**On Discord**

- Chats in the channels you choose. She sees a picture you attach (one per message), understands replies and emoji reactions, and
  listens to voice notes.
- Joins your voice calls. She follows you in, listens to you and nobody else, answers out loud, and stops when you talk over her.
- Looks at your screen when you ask her to ("what's on my screen?").
- Runs roleplays in threads of their own, where each character can have a voice.
- Has 35 slash commands: reminders, a diary, web search with sources, questions about your documents, and more.

**By herself**

- Takes notes on every conversation, so that she still knows next week what you talked about today.
- Saves facts about you and finds them again by meaning. New facts are sorted within a minute (topics, links and duplicates), and once a day, or after ten new ones, she tidies her memory and retires what is out of date.
- Takes corrections to heart: "stop ending every message with a question" holds from then on.
- Uses tools while she answers: sets a reminder, also one that repeats ("every weekday at 8:30"), looks something up, forgets something, rolls dice.
- Has moods that drift as you talk, and can speak up by herself soon after you go quiet. That is off until you set `[idle] proactive_max_per_hour`.

**On your PC**

- A terminal chat, a tray icon, and a desktop app with pages for chat, memory (with topic filters), backups, settings and status, plus `Ctrl+K` to jump to pages and search memories.
- A 3D map of her memories in the browser, where you can pin, boost or forget them, replay how her memory grew, see what is new since your last visit, and follow her mood over the last 24 hours. The desktop app also lists her notes on your conversations.
- Hourly backups of her memory and your chats, and a command that puts one back.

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
    svc -. optional .-> fish["Fish Audio<br/>her voice"]
    svc -. optional .-> lang["LangSearch<br/>web search"]
```

One local service holds her character, memory and chat history. The Discord bot, the terminal chat and the desktop app only connect
to it. She remembers the same things everywhere, and you can go on with your Discord chat on the PC: it is called `Companion` (press F4
in the terminal).

For each message, except in roleplays, the service builds a prompt from her character and mood, a running summary, notes on your last
conversations, up to eight memories that match, and the last 60 messages of that chat. That costs one Gemini request, or up to four when she uses tools.

## What you need

| What | For | Cost |
|---|---|---|
| Windows 11, 64-bit | everything | |
| Python 3.12 and Git | everything | free |
| A Gemini API key | everything | free tier |
| A Discord account and a server of your own (the **+** on the left in Discord) | Discord | free |
| A Fish Audio key and ffmpeg | her voice | free model, within fair-use limits |
| A LangSearch key | web search | free plan |
| Node.js, Rust and Visual Studio Build Tools | building the desktop app | free, but several GB |

Without the desktop app, count on about 1 GB of disk space, or 1.7 GB with ffmpeg.

## Set her up

Six steps to a Neuro that answers you in the terminal. Discord, her voice and the rest come after that, and all of it is optional.

### 1. Install Python and Git

In PowerShell, one line at a time. If winget asks whether you agree to its terms, type `Y` and press Enter.

```powershell
winget install --id Python.Python.3.12 -e
winget install --id Git.Git -e
winget install --id Microsoft.VCRedist.2015+.x64 -e
```

The last one is a Microsoft runtime that her memory and speech recognition need. Many PCs have it already.

Then close PowerShell and open it again, so that it finds them. `py -3.12 --version` should answer `Python 3.12` and something, and
`python --version` 3.12 or higher.

### 2. Download Neuro

```powershell
git clone https://github.com/rickyyyyy1012/neuro.git
cd neuro
```

This makes the folder `neuro`, normally in `C:\Users\<you>`. Run all the commands below from it: in a new PowerShell window, type
`cd neuro` first.

### 3. Install her parts

First the packages for the terminal chat and the tray icon:

```powershell
python -m pip install -e ".[gemini,memory]"
```

Then the service. This makes a Python environment of its own in `service\.venv` and downloads the model for her memory (about 90 MB):

```powershell
powershell -ExecutionPolicy Bypass -File service\setup.ps1
```

It takes a few minutes and is silent for most of them. A warning about `HF_TOKEN` is harmless. It is done when it says
`service venv ready`.

### 4. Give her a Gemini key

Create a key at <https://aistudio.google.com/apikey>. You need a Google account and have to be 18 or older. Then store it:

```powershell
service\.venv\Scripts\python -m keyring set neuro-chat api_key
```

Paste the key when it asks for a password (right-click if Ctrl+V does not work) and press Enter. Nothing shows while you paste, and no
message means that it worked. The key goes into the Windows credential store, not into a file.

### 5. Tell her your name

Type `notepad config.toml`, look for `owner_name = "ricky"`, and put your own name between the quotes. It is in the `[discord]` section,
but it is for the PC: on Discord she uses your display name there.

### 6. Say hi

Double-click `neuro.cmd` in the folder (Explorer may show it as `neuro`), or type `.\neuro.cmd`. The terminal chat opens. When it says
`Service: attached`, type something and press Enter. **Ctrl+Q** closes it and stops everything that it started.

When you close it, it says that the Discord bot is not set up. That is right for now: the next part does that.

## Connect Discord

You make a bot of your own on Discord. Neuro logs in as that bot.

> **Use a server with only you and the bot in it.** Everyone who can write in her channel can use up your Gemini requests. What
> you ask for with a command is visible to the whole channel, such as your diary, the list of your chats, or a chat that you replay with
> `/import`.

1. **Install the bot's part.** It has a Python environment of its own as well:

   ```powershell
   py -3.12 -m venv discord_bot\.venv
   discord_bot\.venv\Scripts\python -m pip install -r discord_bot\requirements.txt
   ```

2. **Create the bot.** Open <https://discord.com/developers/applications>, choose **New Application** and give it a name. Then, on
   the **Bot** page:
   - under **Privileged Gateway Intents**, turn on **Message Content Intent** and save;
   - choose **Reset Token** and copy the token. Discord shows it only once.

3. **Store the token**, in the same way as the Gemini key:

   ```powershell
   service\.venv\Scripts\python -m keyring set discord token
   ```

4. **Invite the bot.** Copy the **Application ID** from the **General Information** page, put it into this address, open that in a browser,
   and pick your server:

   ```
   https://discord.com/oauth2/authorize?client_id=YOUR_APPLICATION_ID&scope=bot+applications.commands&permissions=309240892480
   ```

   The number stands for these permissions: View Channels, Send Messages, Send Messages in Threads, Create Public Threads, Read
   Message History, Attach Files, Add Reactions, Connect and Speak. If her channel is private, add the bot to it under
   **Edit Channel > Permissions**.

5. **Copy three ids.** In Discord, turn on **User Settings > Advanced > Developer Mode**. Now a right-click on your server, on the text
   channel for Neuro and on your own name shows **Copy Server ID**, **Copy Channel ID** and **Copy User ID**. These three
   lines are already in `config.toml`, under `[discord]`, each with a `0`. Replace only the zeros, without quotes, so that they look
   like this:

   ```toml
   guild_id = 123456789012345678         # your server
   chat_channel_id = 234567890123456789  # the text channel
   owner_user_id = 345678901234567890    # you, a few lines further down
   ```

   Set `owner_user_id` before your first chat on Discord. Without it she treats you as a guest, and what she learns about you until
   then is not carried over. The ids are not secret like a key, but if you publish your copy,
   [keep them out of it](#backups-updates-and-starting-over).

6. **Start Neuro again** with `neuro.cmd`, and write something in the channel. If she does not answer, look in
   `logs\discord_bot.log` and under [When something goes wrong](#when-something-goes-wrong).

Two defaults that may surprise you, both in the `[discord]` section:

- What you type in the terminal or the desktop app is also posted in her Discord channel. `mirror_terminal = false` stops that.
- She joins you in voice channels on that server (not in the AFK channel or on a stage), and posts what you say there as text.
  `auto_voice = false` and `log_voice_transcripts = false` stop that.

[`discord_bot/README.md`](discord_bot/README.md) has everything else: several channels, roleplays, screenshots, voice notes, the daily
brief, and each command in detail.

## Optional extras

### Her voice

She speaks in Discord calls and with `/say`.

1. Create a key at <https://fish.audio/app/api-keys> and store it:

   ```powershell
   service\.venv\Scripts\python -m keyring set fish-audio api_key
   ```

2. Install ffmpeg, which plays her voice in calls:

   ```powershell
   winget install --id Gyan.FFmpeg -e
   ```

3. Close Neuro and start it again.

Join a voice channel and she follows you, or use `/join`. Just talk: a short pause ends your sentence. What you say is turned into text
on your own PC, in English only. The first call downloads the speech model (about 150 MB), so give her a moment.

`config.toml` is set to the free model, `s3-pro-free`. If you ever change that name, copy it exactly: Fish Audio bills an unknown name
as its paid model.

### Web search

Create a key in the [LangSearch dashboard](https://langsearch.com/dashboard), under **API keys**, and store it:

```powershell
service\.venv\Scripts\python -m keyring set langsearch api_key
```

Then `/search` works, and she can look things up by herself while she answers you.

### Desktop app

A window with her chat, memories, settings and status, plus an icon next to the clock. You build it once. You need:

- Node.js 22.12 or newer: `winget install --id OpenJS.NodeJS.LTS -e`
- Rust: `winget install --id Rustlang.Rustup -e`
- [Build Tools for Visual Studio](https://visualstudio.microsoft.com/visual-cpp-build-tools/) with the workload **Desktop development
  with C++**

Then open a new PowerShell window, type `cd neuro`, and build it:

```powershell
cd desktop
npm.cmd install
npm.cmd run tauri build
cd ..
```

The first build takes several minutes and about 2 GB. (It is `npm.cmd` because PowerShell blocks plain `npm` on a fresh Windows.)

Start `desktop\src-tauri\target\release\neuro.exe`, or make a shortcut to it. It starts the service and the bot as well, so you do not
need `neuro.cmd` next to it. More in [`desktop/README.md`](desktop/README.md).

To delete a chat, point at it in the list and click the bin. In the terminal chat, press F4, then D twice.

## Everyday use

| Start her with | You get | Stop her with |
|---|---|---|
| `neuro.cmd` | the terminal chat, with the service and the Discord bot behind it | Ctrl+Q |
| `neuro-tray.cmd` | the service and the bot, behind an icon next to the clock | right-click the icon, **Quit Neuro** |
| `neuro.exe` | the desktop app, with the service and the bot | right-click its icon, **Quit Neuro** (closing the window only hides it) |

She answers only while one of them runs. To start her with Windows, put a shortcut to `neuro-tray.cmd` or to `neuro.exe` into the
folder that opens when you press Win+R and enter `shell:startup`.

**Keys in the terminal chat:** F1 settings, F2 copy the last reply, F3 theme, F4 earlier chats, Ctrl+N new chat, Ctrl+Q quit.

**The map of her memories:** choose **Open Brain** in the tray icon's menu, or open the Brain page in the desktop app.

<details>
<summary><b>All 35 slash commands on Discord</b></summary>

Commands with a \* work only for you, the owner. `[ ]` marks what you can leave out.

| Command | What it does |
|---|---|
| **Neuro herself** | |
| `/status` | today's requests, the model that answers now, her mood |
| `/mood` | her energy and mischief |
| `/personality <name>` \* | changes how she talks to you |
| `/note add <text>` \*, `/note list` \*, `/note remove <number>` \* | standing instructions on how she should behave |
| **Reminders, diary, web, documents** | |
| `/remind in <10m> <text> [private]` | reminds you, from 10 seconds to a year ahead, or again and again; `private` sends a direct message |
| `/reminders`, `/unremind <id>` | your reminders, and cancelling one |
| `/diary today` \*, `/diary list` \*, `/diary show <day>` \* | her diary; `today` writes the entry if there is none yet |
| `/search <query>` \* | an answer from the web, with its sources |
| `/doc add <file>` \*, `/doc remove <name>` \*, `/doc list` | the .txt and .md files that she can answer from |
| `/doc ask <question>` | an answer from those files |
| **Voice and screen** | |
| `/join <channel>`, `/leave` | joins or leaves a voice channel |
| `/vmute`, `/vcstatus` | turns her voice off or on; shows where she is |
| `/autovoice on` \*, `/autovoice off` \* | whether she follows you into calls, until the bot restarts |
| `/say <text>` \* | the text in her voice, as an MP3 |
| `/screenshot [text]` \* | shows her your main monitor |
| `/watch on` \*, `/watch off` \*, `/watch status` | shows her your screen every 10 minutes, and she comments |
| **Roleplay** | |
| `/rp start <scenario> [title]` \* | starts a roleplay in a new thread |
| `/rp rename <title>` \*, `/rp end` \* | in its thread: renames or ends it |
| `/rp status`, `/rp list` \* | which roleplay this is; all that are running |
| **Chats** | |
| `/chats` \* | the 15 newest chats with their ids |
| `/import <chat>` \* | replays a saved chat into a new public thread |

</details>

## Make her yours

- **Her character.** She is dry and teasing, and warm underneath. You can write other characters and switch with
  `/personality`. Put them in a new file, `memory\personalities.toml`, and restart her. That file is yours alone: git ignores it.

  ```toml
  [pirate]
  who = "a retired pirate captain: loud, loyal, and full of stories."
  manner = """
  - Talk like an old sailor, but keep it easy to read. Never say "as an AI".
  - When the user is sad or serious, drop the act and be kind."""
  switched = "Arr, back on deck."
  ```

  `who` goes on after "You are Neuro, ", `manner` is a list of how she talks, and `switched` is her answer when you pick it.
- **Small corrections.** `/note add stop ending every message with a question` stays in force until you remove it with
  `/note remove <number>` (the number is in `/note list`). She keeps the last 40.
- **Her voice.** Put the id of another voice from [Fish Audio](https://fish.audio) into `voice_id`, under `[tts]`.
- **Her name.** There is no setting for it. It is written into the prompts in `core/persona.py` and in six files in `core/features/`:
  `diary.py`, `daily_brief.py`, `guest_summary.py`, `episodes.py`, `consolidation.py` and `reflection.py`.

All settings are in [`config.toml`](config.toml), with a comment where the name does not say enough. Restart Neuro after a change. The
desktop app has a page that explains them all; a few, such as the Discord ids, can only be changed in the file.

These are the ones people tend to look for:

| Setting | Default | What it does |
|---|---|---|
| `[discord] owner_name` | `"ricky"` | what she calls you when you write from the PC |
| `[discord] mirror_terminal` | `true` | posts what you type on the PC in her Discord channel |
| `[discord] auto_voice` | `true` | she joins and leaves voice calls with you |
| `[discord] voice_listen` | `"owner"` | `"off"`: she speaks in calls but does not listen |
| `[discord] barge_in` | `true` | you can interrupt her by talking. If she keeps interrupting herself, use headphones or turn this off |
| `[discord] log_voice_transcripts` | `true` | posts what you said in a call as text |
| `[discord] channels` | `{}` | more channels, each with a chat of its own. List the main one too, or she stops answering there |
| `[companion] max_reply_chars` | `1800` | the longest reply to something you typed; spoken ones have at most 800, roleplays their own limit |
| `[idle] proactive_max_per_hour` | `0` | how often she may speak up by herself, without an answer from you. `0` = never |
| `[brief] enabled` | `false` | a message every morning: yesterday, today's reminders, something she remembered, a bit of her diary |
| `[tools] enabled` | `true` | she may set reminders, search the web and forget things by herself. She saves facts even without it |
| `[search] owner_only` | `true` | only you can make her search the web |
| `[quota] daily_limit` | `500` | see [Free limits](#free-limits) |

## Privacy

Her memory, your chats, documents and backups are files on your PC. Turning your speech into text and searching her memory happen
there as well. The service gives data only to programs on your own PC that have its token, which is new at each start. Keys are in the
Windows credential store.

This is what leaves your PC:

| It goes to | What | When |
|---|---|---|
| Google (Gemini) | your message and picture, the last 60 messages of the chat (slash commands and their answers too), what she knows about you, your name, the time | each message, and when she speaks up by herself |
| Google (Gemini) | a picture of your main monitor | when you ask for it, or while `/watch` is on |
| Google (Gemini) | parts of your chats, memories and documents, or web pages | for summaries, her notes on each conversation, the diary, the daily brief, sorting new memories, the nightly tidying and reflection, `/doc ask` and `/search` |
| Fish Audio | the text that she speaks | in calls and with `/say` |
| LangSearch | the words she searches for | web search |
| Discord | everything you write to her, on the PC too unless `mirror_terminal = false`, files you give her, her answers, and the sound of the call | while the bot runs |

Good to know:

- **On the free tier Google may use what you send to improve its products, and people may read it.** The
  [Gemini API terms](https://aistudio.google.com/docs/terms) say not to send personal, sensitive or confidential things that way. In the EEA,
  Switzerland and the UK the stricter rules for paid use apply to the free tier too, but if you let other people there use your Neuro,
  the terms ask for a paid plan.
- **Asking her to look at your screen sends a picture of it to Google.** On Discord, plain words are enough, such as "what's on my
  screen?", "look at my screen" or "take a screenshot". Only mentioning a screen is not meant to count, but she goes by the wording and can
  get it wrong. With `screen_trigger_phrases = []` under `[discord]` she looks only on `/screenshot` and `/watch`. Screenshots are never
  saved or posted, but her answer is posted in the channel.
- **Forgetting only hides a memory,** and the chat that it came from stays. Deleting a chat removes its messages for good, but not what
  she remembers from it, nor the copies in your backups. To clear your PC, see
  [Backups, updates and starting over](#backups-updates-and-starting-over). What is on Discord you delete there.

## Free limits

Google limits how many requests your project gets in a day, for each model. Neuro has two models and is set up for 500 requests to each.
After 450 to the usual one, the second takes over until midnight in Los Angeles, when the count starts again. When 900 of the 1,000 are used,
she stops speaking up by herself, so that the rest is for you. `/status` shows where you are.

Your limit may be different. Look it up in [Google AI Studio](https://aistudio.google.com), then change `[quota]` in `config.toml`:

- `daily_limit`: your limit for one model
- `switch_model_at`: a bit lower. If it is above your real limit, the second model never takes over
- `reserve_for_user`: what is kept for you, a small part of the limit. If it is too high, she never speaks up or tidies her memory

## Backups, updates and starting over

**Backups.** The service copies her memory and your chats to `backups\` every hour while it runs, in a folder for each day.
All copies of today stay, and of each day before only the last one, for 14 days. Days and times are in UTC. Change `every_hours` and
`keep` (the days) under `[backup]` in `config.toml`, or on the desktop app's Settings page.

To go back to a copy, quit Neuro, list them, then name the one you want:

```powershell
python -m core.restore
python -m core.restore 2026-12-22-2015
```

Her memory and your chats are then as they were at that moment, and reminders from back then can come again. What was there before the
restore is moved to a `before-restore-...` folder in `backups\`. Restore that one in the same way to undo it, and delete it when you no
longer need it. `config.toml` is never changed.

The desktop app's **Backups** page shows the chats, memories and files in each copy, and what restoring it would add, overwrite or remove.
It only looks: restoring is done with the command.

**Updates.** Quit Neuro first. Your own `config.toml` gets in the way of `git pull`, so set it aside for a moment:

```powershell
copy config.toml config.local.bak
git checkout -- config.toml
git pull
copy config.local.bak config.toml
```

If you changed other files too, such as `core/persona.py`, run `git stash` before `git pull` and `git stash pop` after it. Then repeat
step 3 of the setup, and step 1 of the Discord part if you use it, in case the update needs new packages. Build the desktop app again if
you use that.

**Another PC.** Set her up there, then copy `memory\`, `history\`, `config.toml` and `discord_bot\thread_registry.json` (her roleplay
threads) over. Store the keys again: they do not come along.

**Starting over.** Quit Neuro and delete `memory\`, `history\` and `discord_bot\thread_registry.json`. Delete `backups\` too if the copies
should go, and `logs\`, which can hold bits of what was said.

**If you publish your copy,** keep your ids out of it. After this command git leaves your `config.toml` alone. Undo it with
`--no-skip-worktree` before an update, and run it again after:

```powershell
git update-index --skip-worktree config.toml
```

## When something goes wrong

The reason is usually in `logs\service.log` or `logs\discord_bot.log`.

| What you see | What to do |
|---|---|
| `python` is not found, or opens the Microsoft Store | open a new PowerShell window. If the Store still opens, turn off `python.exe` under Settings > Apps > Advanced app settings > App execution aliases |
| `Python 3.12 was not found` | install it as in step 1, also if you have a newer Python |
| `ModuleNotFoundError` when `neuro.cmd` starts | run the first command of step 3 again. It has to be the same `python` that `neuro.cmd` uses: the first one on your PATH |
| `No Gemini key ... yet` | step 4 of the setup |
| `Companion error: GeminiError` | the key is wrong, or there is no internet connection. Do step 4 of the setup again, then restart Neuro |
| `Service: attached` never appears | her service is not running, and what answers is a plain assistant instead of Neuro (on Python 3.15 only the message `memory needs fastembed`; do not install anything for it). Press Ctrl+Q and look for the reason in `logs\service.log`. If it says `No module named`, run the second command of step 3 again |
| `Rate limited by Gemini` | wait a minute. If it stays, you have used up the day: see [Free limits](#free-limits) |
| `cannot listen on port 8765` in `service.log` | something else uses that port. Pick another number for `port` under `[service]` |
| `TOMLDecodeError ... (at line ...)` | that line of `config.toml` has a typo or is in the file twice. If it is line 1, column 1: save the file as **UTF-8**, not as **UTF-8 with BOM**. `git checkout -- config.toml` brings back the original, without your changes |
| `set guild_id and chat_channel_id` | step 5 of the Discord part |
| `turn on Message Content Intent` | step 2 of the Discord part |
| `cannot open chat_channel_id` | the id is wrong, or the bot cannot see that channel |
| The bot is online but ignores you | write in the channel that `chat_channel_id` belongs to |
| `Only my owner ...`, although it is you | `owner_user_id` is wrong or still 0 |
| No slash commands | check `guild_id`, and invite the bot again with the address from step 4 of the Discord part |
| She is in the call but says nothing | the Fish Audio key, or ffmpeg: see [Her voice](#her-voice) |
| She is in the call but does not hear you | set `owner_user_id`, then restart Neuro |

[`discord_bot/README.md`](discord_bot/README.md#problems) explains more of the bot's messages.

## For developers

| Folder | What is in it |
|---|---|
| `core/` | the service: brain, character, memory, history, tools, voice |
| `core/features/` | plug-ins of the service: diary, search, documents, brain page, nightly tidying and reflection |
| `discord_bot/` | the Discord bot, with its own plug-ins in `features/` |
| `providers/` | the connection to Gemini, and a fake model for tests |
| `ui/`, `app.py` | the terminal chat (Textual) |
| `desktop/` | the desktop app (Tauri 2, React, Rust) |
| `launcher.py`, `neuro_tray.pyw` | start everything |
| `tests/` | tests that need no network and no keys |

Run the tests from the project folder:

```powershell
python -m pip install pytest pytest-asyncio discord.py numpy
python -m pytest
```

To try something without keys, start the service with a fake brain, then the terminal chat (`python -m app`) in a second window:

```powershell
service\.venv\Scripts\python -m core.companion_service --fake --service-file memory\service.json
```

A new feature is one module with a `setup()` function, plus its name in a list:
[`core/features/_registry.py`](core/features/_registry.py) for the service, or
[`discord_bot/features/_registry.py`](discord_bot/features/_registry.py) for slash commands. Both files explain what a plug-in can do.

[`HANDOFF.md`](HANDOFF.md) describes how everything works and why, [`AGENTS.md`](AGENTS.md) has the rules for changing it (written for
coding agents, useful for people too), and [`docs/history.md`](docs/history.md) tells how it got here.

## Status and licence

Text chat and voice calls on Discord have been used for real. Much of the rest is new and has had tests but little real use, such as
reminders, roleplays, the diary, documents, the daily brief and the desktop app. Expect rough edges.

It is made for Windows. The Python parts might run on other systems if you start them by hand, but that is untested, and the desktop app
does not build anywhere else.

Neuro is under the [MIT licence](LICENSE): you may use it, change it and pass it on, as long as the licence text stays with it. It comes
without any warranty. [three.js](https://threejs.org), which draws the memory map, is under the MIT licence too.
