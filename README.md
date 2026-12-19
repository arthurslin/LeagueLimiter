<img src="assets/icon.png" width="96" align="right" alt="League Limiter icon">

# League Limiter

[![Build](https://github.com/arthurslin/LeagueLimiter/actions/workflows/build.yml/badge.svg)](https://github.com/arthurslin/LeagueLimiter/actions/workflows/build.yml)
[![Latest release](https://img.shields.io/github/v/release/arthurslin/LeagueLimiter)](https://github.com/arthurslin/LeagueLimiter/releases/latest)

**[⬇ Download the latest installer (LeagueLimiter-Setup.exe)](https://github.com/arthurslin/LeagueLimiter/releases/latest/download/LeagueLimiter-Setup.exe)**

A small Windows app that makes you take a break from League of Legends, then lets you play a set number of games.

- **Plan a session:** when you open the League client, it asks for a plan, such as "don't play for 2 hours, then play 3 games", "3 hours, then 10 games", or "no break, play 2 games now".
- **Break lockout:** during the break, the League client closes 10 seconds after you open it. The counter shows how long is left.
- **Break between games:** after each game you take a forced break (10 minutes by default, set in the prompt). The client closes 15 seconds after the game ends and closes again if you open it before the break is over.
- **Live counter:** after the break, a small always-on-top counter shows how many games you have left. It hides during matches and you can drag it anywhere.
- **Accurate counting:** a game counts when it actually starts, using the client's local API and the game ID. Reconnects, champ-select dodges, Practice Tool and custom games don't count.
- **Safe enforcement:** when your games are used up, the client closes 15 seconds after your last game ends. If you try to queue when you're not allowed to play, it closes within about 3 seconds. It **never** closes anything during champ select or a match, so you never get a dodge or leaver penalty.
- **Next session:** the next time you open the client after finishing, it asks for a new plan. You can skip the break (set it to "No break") and play right away.
- **Survives restarts:** your plan and count are saved as they happen. The break ends at a set clock time, so restarting your PC doesn't reset it.
- **No dependencies:** it uses only the Python standard library.

It only reads the client's local API and closes the *client* process. It never touches the game process.

## Install

1. Download **[LeagueLimiter-Setup.exe](https://github.com/arthurslin/LeagueLimiter/releases/latest/download/LeagueLimiter-Setup.exe)** and run it. It doesn't need admin rights.
2. Leave **Start League Limiter automatically when I sign in** ticked.

The installer isn't code-signed, so Windows SmartScreen may show "Windows protected your PC". Click **More info → Run anyway**.

To uninstall, go to **Settings → Apps → Installed apps → League Limiter → Uninstall**. Your play history in `%LOCALAPPDATA%\LeagueLimiter` is kept.

### Run from source instead

This requires [Python 3](https://www.python.org/downloads/).

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1
```

This starts the app now and adds it to your Startup folder. To remove it, run `uninstall.ps1`.

## Usage

- Right-click the counter and choose **Make my plan stricter** to add time to a break, play fewer games, or lengthen the break between games. A plan can't be loosened once it has started.
- The plan prompt starts with the choices from your previous plan, so repeating a routine is one click. Before your first plan it uses the defaults from `config.json`.
- Click **🔒 Lock out** on the counter (or right-click → **Lock me out now**) to stop early: your games left drop to 0 and the client closes. A game in progress still finishes, and a lockout during a break keeps the break.
- If you close the plan prompt without choosing, the pre-selected plan starts.
- Your plan and log are stored in `%LOCALAPPDATA%\LeagueLimiter`.

## Configuration (`config.json`)

| Key | Default | Meaning |
| --- | --- | --- |
| `default_break_minutes` | `120` | Break length pre-selected in the prompt |
| `min_break_minutes` | `0` | Shortest break you can pick (`0` lets you play right away) |
| `max_break_hours` | `24` | Longest break you can pick |
| `break_step_minutes` | `30` | How much the − / + buttons change the break |
| `default_games` | `3` | Number of games pre-selected in the prompt |
| `max_games_choice` | `10` | Most games the prompt offers |
| `default_between_games_minutes` | `10` | Break between games pre-selected in the prompt |
| `min_between_games_minutes` | `0` | Shortest break between games you can pick (`0` turns it off) |
| `max_between_games_minutes` | `60` | Longest break between games you can pick |
| `count_custom_games` | `false` | Count custom games toward the plan |
| `count_practice_tool` | `false` | Count Practice Tool toward the plan |
| `close_delay_seconds` | `15` | Seconds after a game ends (your last game, or before a break between games) before the client closes |
| `break_close_seconds` | `10` | Seconds before the client closes if you open it during a break |
| `league_dir` | `C:\Riot Games\League of Legends` | Fallback install folder, used to find the client's lockfile |

Changes take effect the next time the app starts. If you used the installer, open the file from **Start menu → League Limiter settings**.

## Building and releases

Every push and pull request runs the tests and builds the installer on GitHub Actions. You can download the result from the run's **Artifacts**.

To publish a release, bump `__version__` in `limiter.pyw`, then push a matching tag:

```powershell
git tag v1.1.0
git push origin v1.1.0
```

The workflow then attaches `LeagueLimiter-Setup.exe` to a new GitHub Release, and the download link above always points to the newest one.

To build locally, you need PyInstaller and [Inno Setup 6](https://jrsoftware.org/isinfo.php):

```powershell
pyinstaller --noconfirm --windowed --name LeagueLimiter --icon assets/icon.ico --add-data "assets/icon.ico;assets" limiter.pyw
& "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" /DAppVersion=1.1.0 installer\LeagueLimiter.iss
```

To redraw the icon, run `python assets/make_icon.py`. This needs Pillow.

## Testing without League

`pythonw limiter.pyw --demo` pretends the client is open. In demo mode it uses a separate state folder and never closes anything.

## Disclaimer

This is a personal tool. It isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone officially involved in producing or managing League of Legends.
