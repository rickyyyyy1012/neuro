# Running Neuro on a host

The companion service and the Discord bot in one Linux container, without a screen and without the terminal chat. It was
made for small free container hosts (about 1 GB RAM and half a CPU core).

**Run Neuro in one place at a time.** Two bots with the same token answer everything twice. Close `neuro.cmd` or the tray on
your PC before you start the host. The host has its own copy of the memory: the two do not sync.

## What you need

- A **Python 3.12** image, 64-bit x86, with glibc 2.28 or newer (Debian 10+, Ubuntu 20.04+; not Alpine). davey 0.1.7
  and discord.py 2.7.1 are pinned as a pair, and `start_hosted.sh` refuses any other Python version.
- About **1 GB of disk**: 0.4 GB of packages, 90 MB for the memory model, and 150 MB for Whisper `base.en` (80 MB for
  `tiny.en`) if you turn listening on. The rest is for pip's downloads, history and backups.
- **ffmpeg**, if Neuro should speak in calls (see Voice).

Memory use, measured on Windows with Python 3.12; expect something similar on Linux:

| | RAM |
|---|---|
| Service, before the first message | 85 MB |
| Service, once the memory model is loaded | 230 MB |
| Bot | 60 MB |
| Bot while it listens in a call, `base.en` | 235 MB, 370 MB at its peak |
| Bot while it listens in a call, `tiny.en` | 210 MB, 325 MB at its peak |

So text and spoken replies need about 300 MB. With 512 MB, leave listening off.

## Set up

1. **Upload** the repository, plus these files from your PC, which are not in git:

   | File | Why |
   |---|---|
   | `config.toml` | your own copy, with the real Discord ids. Never commit it |
   | `memory/` | what Neuro remembers. Leave out `service.json`, `bot.lock` and the `vectors.db*.bak` files |
   | `history/` | the chats |
   | `discord_bot/thread_registry.json` | only if running roleplay threads should go on |

   Stop Neuro on your PC before you copy `memory/`. Do **not** upload `.venv`, `discord_bot/.venv`, `logs/`, `backups/` or
   `__pycache__`.

2. **Install** the packages. If the host's panel asks for a requirements file, give it this one:

   ```bash
   python3 -m pip install -r requirements-hosted.txt
   ```

3. **Set the environment variables** in the host's panel, not in a file. Stored keys (keyring) are not used in hosted mode.

   | Variable | |
   |---|---|
   | `GEMINI_API_KEY` | required |
   | `DISCORD_TOKEN` | required |
   | `LANGSEARCH_API_KEY` | for `/search`; without it the command says that it is not configured |
   | `FISH_API_KEY` | for the voice; without it replies are text only |
   | `NEURO_HOSTED` | `1`. The start script sets it too. It wins over `[deployment] mode` in `config.toml` |
   | `PYTHON` | only if `python3` is not Python 3.12, for example `python3.12` |

4. **Start command:**

   ```bash
   bash start_hosted.sh
   ```

   It starts the service, waits until it answers, then starts the bot. If either one ends, it stops the other and exits, so
   that the host can restart both. Everything is logged to the console. The first message takes longer, because the memory
   model is downloaded then.

## Keep your data

If the host wipes the container on a restart or a new deploy, **`history/` and `memory/` are gone**. Put the folder on a persistent
volume, or copy `backups/` off the host regularly. The daily backup is on the same disk, so by itself it does not help
against that.

The memory model is kept in `.cache/fastembed`. If that is lost, it is downloaded again.

## What is different when hosted

- `/screenshot` and `/watch` answer "Not available in hosted mode." The `screen_trigger_phrases` are normal text.
- `voice_listen` under `[discord]` is not used; `voice_listen` under `[deployment]` is, and it is `"off"` by default.
- At most 7 backups are kept (fewer if `[backup] keep` is lower), and `config.toml` is never in them.

Everything else is the same. The bot answers only while the service is running, and it serves one server (`guild_id`).

## Voice

**Speaking** needs ffmpeg on the host; without it the bot joins the call but stays silent, and the log says so at the start.
On an image where you are root:

```bash
apt-get update && apt-get install -y ffmpeg
```

Otherwise upload a static Linux build of `ffmpeg` to `bin/` in this folder and make it executable (`chmod +x bin/ffmpeg`). The start
script puts `bin/` on the `PATH`. If you do not want voice, set `voice_enabled = false` under `[discord]`.

Calls also need outgoing UDP. Some free hosts block it, and then `/join` times out.

**Listening** is off, because Whisper is heavy for a shared free CPU: expect answers to be late, and the host may slow the
container down. To try it, change `config.toml` on the host and restart:

```toml
[deployment]
voice_listen = "owner" # or "everyone", with a voice_wake_word under [discord]

[discord]
whisper_model = "tiny.en" # less RAM and CPU than "base.en", but it mishears more
```

The model is in memory only while the bot is in a call: `/leave` frees it.

## Problems

| Log message | Fix |
|---|---|
| `must be Python 3.12` | choose another image, or set `PYTHON` |
| `no Discord bot token` | set `DISCORD_TOKEN` |
| "No Gemini key is set up yet" (in Discord) | set `GEMINI_API_KEY` |
| `ffmpeg not found` | see Voice |
| `the companion service was not ready after 60 s` | a slow host: set `READY_TIMEOUT_S` to `180` |
| the container is killed without a message | out of memory: turn listening off, or use `tiny.en` |

More in `discord_bot/README.md`.
