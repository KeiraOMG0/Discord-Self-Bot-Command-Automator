# Changelog

All notable changes to this project are listed here.

## [2.0.0] - 2026-11-21

A full rewrite of the original single-server `$start`/`$stop` bot into a multi-server bump manager.

### Added
- **Multi-server sessions**: each server has its own bump channel, log target and bump commands, saved to `sessions.json`. Running sessions resume automatically after a restart.
- **Multiple bump commands per server**: `%findbumps` scans the server's slash commands for bump-like ones, and `%addbump` / `%removebump` manage them. Each command keeps its own cooldown, last/next bump time, failure count and total.
- **Live slash command resolving**: command id and version are looked up from the server's command index, cached for an hour, and refreshed with `%resolve`. You no longer copy ids into the config.
- **Live client headers**: the Discord build number and browser fingerprint are fetched at startup through `HeadersContext`, and `%refreshbuild` fetches them again.
- **Controller and access control**: one `controller_id` account drives the bot. `%add` / `%remove` / `%list` manage extra authorized users, stored in `authorized_users.json`.
- **Logging to Discord**: `%start` accepts a log channel or webhook URL, and each bump posts an embed there.
- **Human-like timing**: the cooldown plus random minutes, seconds and milliseconds, a random delay before each send, and a global gap of 30 minutes or more between bumps in different servers.
- **Resilience**: failed bumps back off exponentially (up to 30 min). Network errors no longer kill the bump loop, a crashed loop restarts itself, and a single-instance lock (localhost port 47321) stops two copies running at once.
- Commands: `%start`, `%stop`, `%status`, `%sessions`, `%findbumps`, `%addbump`, `%removebump`, `%resolve`, `%refreshbuild`, `%add`, `%remove`, `%list`.
- `config.example.json` template, `start_bot.bat` launcher, `list_running.ps1` (lists running `.bat`/`.py` processes, to find duplicate bot windows).
- `.gitignore` and `.gitattributes`.
- `__version__` in `main.py`, printed at startup.

### Changed
- Command prefix changed from `$` to `%`.
- `config.json` is now just `token`, `controller_id`, and optional `application_id` / `command_name` defaults. Server, channel and command ids are set through Discord commands.
- **Bump failures now show up in Discord**: they are posted to the session's log channel or webhook on the 1st failure and every 5th after. Before, they were only printed to the console.
- A bump command missing from the server's command list now counts as a failure (exponential backoff and a log message) instead of retrying silently every 5 minutes.
- One shared HTTP connection pool is used for bumps, webhooks and header refreshes, instead of a new session for every bump.
- `sessions.json` and `authorized_users.json` are written atomically (temp file and then swap), so a crash mid-save can't wipe your bump history. A corrupt file is now reported instead of silently ignored.
- Data files are resolved next to `main.py`, so the bot works whatever folder it is launched from.
- Startup checks that `config.json` exists and has a real token and controller id, with a clear message if not.
- `setup.bat` / `setup.sh` install from `requirements.txt` and create `config.json` from the template on first run. `start_bot.bat` checks for the venv and works when double-clicked from anywhere.
- README rewritten for v2.

### Fixed
- Help text in `%status`, `%findbumps` and `%addbump` told you to use `$start` / `$findbumps` / `$addbump` (the old prefix).
- Guild names with non-Latin characters (e.g. `『 』`) crashed `on_ready` on Windows consoles (cp1252).
- Stopping the bot used to mark every session as stopped, so restarts never resumed bumping.
- Replaced deprecated `asyncio.get_event_loop()` in the loop-restart callback.

### Removed
- `config.json` is no longer tracked in git. It holds your token, so it is now gitignored. Copy `config.example.json` to start.

## [1.0.0] - 2025-03-28

- Initial release: a single server and channel. `$start` / `$stop` sent one slash command on a loop, with every id hardcoded in `config.json`.
