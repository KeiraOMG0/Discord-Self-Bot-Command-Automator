# Discord Self-Bot Command Automator

A self-bot that keeps your servers bumped. It sends a bump slash command (Disboard `/bump` by default) on its cooldown, across as many servers as you like, with human-like timing and live Discord client headers.

See [CHANGELOG.md](CHANGELOG.md) for what's new in v2.

## Features

- **Multiple servers**: each server has its own bump channel, log target and bump commands.
- **Multiple bump commands per server**: `%findbumps` finds bump-like commands (Disboard, DISCADIA, etc.) and `%addbump` adds them with their own cooldowns.
- **No ids to copy**: slash command ids and versions are resolved live from the server.
- **Live client fingerprint**: the Discord build number and user agent are fetched at startup.
- **Human-like timing**: the cooldown plus random jitter, a random delay before sending, and spacing between servers.
- **Logs to Discord**: point a session at a log channel or webhook to get an embed for each bump and for failures.
- **Survives restarts and errors**: sessions resume automatically, failures back off, and a crashed loop restarts itself. Only one copy can run at a time.
- **Controller model**: a separate controller account (plus any users you authorize) sends the commands.

## Requirements

- Python 3.11+
- [`discord.py-self`](https://github.com/dolfies/discord.py-self)
- `aiohttp`

## Installation

```sh
git clone https://github.com/KeiraOMG0/Discord-Self-Bot-Command-Automator.git
cd Discord-Self-Bot-Command-Automator
```

**Quick setup:** run `setup.bat` (Windows) or `./setup.sh` (Mac/Linux; run `chmod +x setup.sh` first). It creates a `venv`, installs the requirements, and creates `config.json` from the template on first run.

**Manual setup:**

```sh
python -m venv venv
venv\Scripts\activate          # Windows
source venv/bin/activate       # Mac / Linux
pip install -r requirements.txt
copy config.example.json config.json   # Windows  (cp on Mac/Linux)
```

## Configuration

Edit `config.json`:

| Key | Required | Description |
| --- | --- | --- |
| `token` | yes | Token of the account that runs the bot (the one that bumps). |
| `controller_id` | yes | User ID of the **other** account that sends `%` commands to the bot. |
| `application_id` | no | Default bump bot app id. Defaults to Disboard (`302050872383242240`). |
| `command_name` | no | Default bump command name. Defaults to `bump`. |

> The bot runs with `self_bot=False`, so it ignores commands typed from its own account. Send commands from the controller account or an authorized user.

`config.json`, `sessions.json` and `authorized_users.json` are gitignored, so your token and server list stay local.

## Usage

```sh
python main.py      # or double-click start_bot.bat on Windows
```

Then, from the controller account, in the server you want bumped:

```
%start #bump-channel #bot-logs
```

### Commands

| Command | Who | Description |
| --- | --- | --- |
| `%start [#channel] [log_target] [name]` | authorized | Start bumping this server. Uses the current channel if none is given. `log_target` is a channel or webhook URL. |
| `%stop` | authorized | Stop bumping this server. |
| `%status` | authorized | Show last/next bump, totals and failures for this server. |
| `%findbumps` | authorized | List bump-like slash commands available in this server. |
| `%addbump <number> [cooldown_minutes]` | authorized | Add a command from `%findbumps`. The cooldown is required unless it's Disboard. |
| `%removebump <app_id>` | authorized | Remove a bump command. |
| `%resolve` | authorized | Re-fetch the command ids for this server. |
| `%refreshbuild` | authorized | Re-fetch the Discord build number and headers. |
| `%list` | authorized | List authorized users. |
| `%sessions` | controller | List every configured server. |
| `%add <@user>` / `%remove <@user>` | controller | Authorize or deauthorize a user. |

### Troubleshooting

- **"Another copy of the bot is already running"**: a second window is open. Run `list_running.ps1` to find it.
- **Nothing happens when I type a command**: you're typing from the bot's own account. Use the controller account.
- **Bumps failing**: check the log channel or webhook, or run `%resolve` and `%refreshbuild`.

## License

This project is released under the Creative Commons Zero v1.0 Universal (CC0 1.0) license. See [LICENSE](LICENSE).

## Disclaimer

This project is for educational purposes only. Using self-bots violates Discord's Terms of Service and may result in account termination. Use at your own risk.
