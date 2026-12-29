# Glitch

**English** · [Español](README.es.md)

A pet that lives on an old tablet next to my PC and shows what my coding agents are doing: Claude Code, Codex, Cursor and GitHub Copilot.

![Glitch asks for permission to run a command, gets approved from the tablet, asks a question and shows when the agent is done](docs/demo-en.gif)

<sub>Drawn on the PC with the tablet app's own code, using a sample chat. The app's interface is in Spanish.</sub>

> This is a personal project, built for my Windows 11 PC and an LG G Pad 7.0 (V400) running Android 5.0.2. It's published as documentation and to keep it under version control, not as a ready-to-install product.

## What it does

- **Shows the status:** available, working, needs your attention, in the background, done or disconnected. It plays a sound when an agent finishes or needs you.
- **Answers permission requests and questions** from the tablet. The volume keys also approve or deny.
- **Lists the chats** that are active or just finished, and brings the one you tap to the front on the PC.
- **Shows each agent's usage quota** as rings.
- **Controls the PC:** opens apps from a fixed list, closes the ones using the most memory and locks it with "I'm leaving".

## How it works

```text
agent ──hook──> report.py / ask.py ──> server.py (PC, port 4747) <──Wi-Fi── tablet app
```

1. Each agent runs a hook on every event. `report.py` sends only status metadata; `ask.py` waits for the answer to a permission request.
2. `server.py` gathers the sessions and decides what to show. It also reads the agents' local files to catch turns that end without notifying through a hook.
3. The tablet polls `/state` and draws the pet. It finds the PC through a UDP broadcast on port 4748.

| File | Purpose |
| --- | --- |
| `server.py` | Status bus and API for the tablet |
| `report.py`, `ask.py` | Agent hooks |
| `prompts.py` | Pending permission requests and questions |
| `claude_interrupts.py`, `codex_completion.py`, `cursor_completion.py` | End of turn, read from local files and logs |
| `quota.py`, `copilot_quota.py` | Usage quotas |
| `session_titles.py`, `chat_links.py` | Each chat's title and a link to open it |
| `pc_actions.py`, `launcher.py`, `task_manager.py`, `icons.py` | Windows windows, apps and icons |
| `glitch.html` | Web version of the pet, at `http://127.0.0.1:4747/` |
| `tablet/` | Native Android app in Java and battery charging scripts |

## Installation

The PC needs Windows and Python 3. The server and the hooks use only the standard library.

`install_hooks.py` **replaces** any hooks already in `~/.claude/settings.json`, `~/.cursor/hooks.json` and `~/.codex/hooks.json`. Make a backup first. The project and Python paths can't contain spaces.

```powershell
python install_hooks.py
```

To start the server at sign-in, without a window:

```powershell
.\install_task.ps1
```

The app builds without Gradle, using the Android SDK and a JDK. Versions and paths are set at the top of `tablet/build.ps1`, which also calls Python in `C:\Python314`.

```powershell
.\tablet\build.ps1
adb install -r tablet\build\glitch-kiosk.apk
```

The tablet needs the key the server creates in `.glitch-key` the first time it starts:

```powershell
adb push .glitch-key /sdcard/glitch-key.txt
```

If it can't find the PC on its own, the IP can be set in `/sdcard/glitch-host.txt`.

`tablet/glitch-charge.sh` keeps the battery between 50% and 70%. It needs root and has only been tested on the V400.

## Security

Designed for a trusted home network; don't expose it to the internet.

- The server listens on the whole local network, over unencrypted HTTP.
- Answering permission requests, seeing commands and controlling the PC require the key in `.glitch-key`.
- Without the key, anyone on the network can read the status and chat titles at `/state`, and send events to `/event`.
- The key, the logs and the saved state are in `.gitignore`: they contain chat titles and other local data.

## Tests

```powershell
python test_glitch.py
```
