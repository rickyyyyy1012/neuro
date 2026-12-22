# Discord bot

Connects one Discord text channel to the companion. The bot is only a client: the brain, history
and voice live in the companion service, which must be running first.

## Set up

1. **Create the bot's own environment** (Python 3.12) from the repo root. The main Python 3.15 environment
   cannot run the voice part, see the note in `requirements.txt`:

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

3. **Store the token** in the Windows credential store. Replace `PASTE` with it:

   ```powershell
   python -c "import keyring; keyring.set_password('discord','token','PASTE')"
   ```

   The command stays in your PowerShell history. To avoid that, run this and paste at the prompt:

   ```powershell
   python -c "import getpass, keyring; keyring.set_password('discord','token',getpass.getpass('Token: '))"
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
   voice_mute_orb = true
   ```

**Use a private channel.** Everyone who can write in it talks to your companion, which uses your
memory and Gemini quota. Everyone who can read it can use `/import` on any of your saved chats.

## Run

From the repo root, in two windows:

```powershell
python -m core.companion_service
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
    'core.companion_service' = (Get-Command python).Source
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

| Message comes from | In Discord | In the terminal | Orb |
|---|---|---|---|
| Discord | reply | `[discord] text`, reply (see replies below) | bubble, spoken |
| Terminal | `**ricky (terminal)** — text`, reply | reply | spoken only |
| Orb screenshot | reply | `[screenshot] text`, reply | bubble, spoken |
| Proactive | message | message | bubble, spoken |
| Voice | nothing | `[voice] text`, reply | bubble, spoken |

- `owner_name` is the name on mirrored terminal messages. The bot account posts them.
- Discord's **Reply** feature works: the companion is told which message you answered (up to 300
  characters of it), and the terminal shows `[discord] (replying to Neuro: "...") text`. The quote is
  not saved in the chat history.
- **Your reactions:** an emoji you put on one of Neuro's messages in the channel is a chat turn (and one
  Gemini request). The answer is text only, never spoken. Every reaction is attributed to `owner_name`.
- **Neuro's reactions:** Neuro sometimes puts an emoji on your message, or on the mirrored line if you
  typed it in the terminal. This needs the Add Reactions permission.
- Emoji in replies are shown but not spoken.
- `mirror_terminal = false` keeps everything typed in the terminal out of Discord. While it is on,
  terminal messages are posted from **every** chat, not only the Companion one.
- Replies are spoken by the orb while it is open, or by the bot while it is in a voice call (see Voice).
- `active_chat_id` is the saved chat that Discord messages go to: a chat id from `/chats`, or
  `"Companion"`.
- One image per message is sent to the model (png, jpg or webp, up to 5 MB). Other files become
  `[attachment: name]`.

## Voice (Phase 7b)

The bot can join a voice channel and speak Neuro's replies there. It joins deafened and never listens to the
call. To talk to it, type in Discord, or speak to the orb's microphone while the orb is open.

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
   - `/vmute` turns the bot's voice off or on. It stays in the call, and while muted the orb speaks instead.
   - `/vcstatus` shows which channel it is in.

Settings under `[discord]`; restart the service and the bot after a change:

- `voice_enabled = false` refuses `/join`.
- `voice_mute_orb = true` keeps the orb silent while the bot speaks. With `false` both speak.

Good to know:

- Messages typed in the terminal are spoken by the orb only, never in the call.
- A new reply cuts off the one that is still playing.
- With the orb open, its microphone stays on while the bot speaks. **Use headphones**, or Neuro can hear
  itself through your speakers and answer.

## Commands

They work only in the companion channel.

- `/chats` lists recent chats with their ids.
- `/import <chat_id>` replays a chat into a new public thread, oldest first. It takes an id or a
  title. Discord limits how fast bots post, so long chats take a while. Messages you write in the
  thread are not sent to the companion.
- `/status` shows requests today, the model and the mood.

## Problems

| Log message | Fix |
|---|---|
| `no Discord bot token` | step 3 |
| `Discord rejected the bot token` | reset the token (step 2) and store the new one |
| `turn on Message Content Intent` | step 2 |
| `cannot open chat_channel_id` | check the id, and that the bot can see the channel |
| `slash commands not registered` | check `guild_id`, and invite again with `applications.commands` |
| `companion service not reachable` | start `python -m core.companion_service` first |
| none, but the bot lights up green in the call and you hear nothing | wrong discord.py/davey pair: start the bot with `discord_bot\.venv\Scripts\python`, and install only the pinned versions |
| `ffmpeg not found or not runnable` | install ffmpeg (see Voice), then restart the bot from a new terminal |
