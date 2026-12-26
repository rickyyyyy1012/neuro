# Desktop app

A window for Neuro: chat, brain, memory, backups, settings and status, plus an icon in the notification area. It is a client of the
companion service like the terminal and the Discord bot: the brain, the memory and the history stay in the service.

The app is made with Tauri 2: the pages are React (`src/`), the part that starts and stops processes is Rust (`src-tauri/`).
There is no installer. You build one exe and start that.

## Set up

1. **Build Tools for Visual Studio**, with the workload **Desktop development with C++**.
2. **Rust**, with [rustup](https://rustup.rs). It must be the MSVC version, which is the default on Windows.
3. **Node.js** 22 or newer.
4. The service's and the bot's own Python environments, as in `discord_bot/README.md`. Without the one of the service the
   app uses the `python` from your PATH. Without the one of the bot there is no Discord bot.

Windows 11 has WebView2, which shows the pages.

## Build

```powershell
cd desktop
npm install
npm run tauri build
```

The exe is `desktop\src-tauri\target\release\neuro.exe`. Start it from there, or make a shortcut to it. Leave the exe in the
project: it looks for Neuro in the folders above it. The first build takes some minutes.

## Use

- Start the app. It starts the service and the bot if they are not running yet.
- The window remembers its place and size, and fits next to another one on half of the screen.
- To start Neuro with Windows, put a shortcut to `neuro.exe --hidden` in the Startup folder (`shell:startup`). It starts in the tray, without a window.
- Closing the window only hides it. Click the icon in the notification area to get it back, or start the app again.
- Right-click the icon for the menu: Neuro's status, **Restart service**, **Restart bot** and **Quit Neuro**.
- **Quit Neuro** stops the service and the bot, but only if the app started them. The same goes for the two restarts.
- If the service or the bot crashes, the app starts it again after 5 seconds. If it goes on crashing it tries later, at most 5 times in an
  hour, and then leaves it off. Then a red dot is next to **Status**, which says what is wrong, and the icon's tooltip says it too. Start it
  there or in the menu. The app does this only for what it has started itself, and not for what was stopped without an error.
- What you have typed, and messages that got no answer, are still there after the app was closed.

To delete a chat, point at it in the list and click the bin, or press `Delete` on it. The app asks first. What Neuro remembers from
the chat stays, and so do the copies in the backups. It is refused while Neuro is answering.

**Backups** shows what is in each backup: its files, chats and memories, and what restoring it would add, overwrite or remove. It
only looks. To restore one, quit Neuro and run the command that the page shows.

The app replaces the tray (`neuro-tray.cmd`): use one of the two. If both run, the one that you started second uses the
service and the bot of the first, so quit the first one last. `neuro.cmd` (the terminal chat) works next to the app in the
same way.

What the service and the bot write is in `logs\service.log` and `logs\discord_bot.log`, and on the **Status** page. A log that got too
long is kept once, as `.old.log`.

If the app is ended in the Task Manager, the service and the bot go on running. The next start of the app uses them, but does
not stop them.

## Environment variables

| Variable | What it does |
|---|---|
| `NEURO_ROOT` | Neuro's folder, the one with `core\companion_service.py`. Needed only if the app cannot find it. |
| `NEURO_NO_BOT` | `1`: never start the Discord bot. For tests. |

## Work on it

```powershell
npm run tauri dev
```

This opens the app with the pages from Vite, so that a change shows at once. A change in the Rust part builds and starts the
app again. Only one copy of the app can run: quit the other one first.

To work on the pages alone, open them in a browser. That needs a running service, and its token:

```powershell
$env:NEURO_DEV_PORT = "8765"
$env:VITE_NEURO_DEV_TOKEN = "the token from memory\service.json"
npm run dev
```

Then open <http://127.0.0.1:1420>. The brain page, the logs and the restarts need the app. The token is a new one after each
start of the service. Set `NEURO_DEV_UI_PORT` for another port than 1420.

| Test | How |
|---|---|
| Types | `npm run typecheck` |
| Pages | `npm test` |
| Rust | `cargo test` in `src-tauri`. Also `cargo clippy --all-targets`, after `rustup component add clippy` |

The icon is also that of the Python tray. To change it: edit `scripts/make_icon.py`, run it (it needs Pillow and numpy), and build the app again.
