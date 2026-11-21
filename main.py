import random
import json
import os
import time
import asyncio
import re
import socket
import sys
import traceback
from datetime import datetime
from pathlib import Path
import aiohttp
from discord.ext import commands
import discord
from discord.tracking import HeadersContext

__version__ = "2.0.0"

# resolve data files next to this script so the bot works no matter
# which directory it's launched from
BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
CONFIG_EXAMPLE_PATH = BASE_DIR / "config.example.json"
SESSIONS_FILE = BASE_DIR / "sessions.json"
AUTH_FILE = BASE_DIR / "authorized_users.json"

DISBOARD_APP_ID = "302050872383242240"
DISBOARD_COOLDOWN = 7200
INSTANCE_LOCK_PORT = 47321  # localhost port held while the bot runs, blocks a 2nd copy

INTERACTIONS_URL = "https://discord.com/api/v10/interactions"
TIMEZONES = ("America/New_York", "America/Chicago", "America/Los_Angeles", "Europe/London")


# ═══════════════════════════════════════════════════════════════════
# JSON persistence
# ═══════════════════════════════════════════════════════════════════

def read_json(path: Path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except json.JSONDecodeError as e:
        print(f"[Bot] {path.name} is corrupt ({e}) — starting with defaults")
        return default


def write_json(path: Path, data, **kwargs):
    # write to a temp file then swap it in, so a crash mid-write can't
    # leave a half-written (and then silently discarded) state file
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, **kwargs)
    os.replace(tmp, path)


# ═══════════════════════════════════════════════════════════════════
# Sessions (per-guild persisted state)
# ═══════════════════════════════════════════════════════════════════

def load_sessions() -> dict:
    return read_json(SESSIONS_FILE, {})


def save_sessions(sessions: dict):
    write_json(SESSIONS_FILE, sessions, indent=2)


def new_bump_entry(app_id: str, command_name: str, cooldown: int) -> dict:
    return {
        "app_id": str(app_id),
        "command_name": command_name,
        "cooldown": cooldown,
        "last_bump": 0,
        "next_bump": 0,
        "consecutive_failures": 0,
        "total_bumps": 0,
    }


def new_session(name: str, channel_id: int) -> dict:
    return {
        "name": name,
        "channel_id": str(channel_id),
        "log_channel_id": None,
        "log_webhook_url": None,
        "running": False,
        "bumps": [],
    }


# ═══════════════════════════════════════════════════════════════════
# Access Control
# ═══════════════════════════════════════════════════════════════════

class AccessControl:
    def __init__(self, controller_id: int):
        self.controller_id = controller_id
        self._authorized: set = self._load()

    def _load(self) -> set:
        return set(read_json(AUTH_FILE, []))

    def _save(self):
        write_json(AUTH_FILE, sorted(self._authorized))

    def is_allowed(self, user_id: int) -> bool:
        return user_id == self.controller_id or user_id in self._authorized

    def add(self, user_id: int) -> bool:
        if user_id == self.controller_id or user_id in self._authorized:
            return False
        self._authorized.add(user_id)
        self._save()
        return True

    def remove(self, user_id: int) -> bool:
        if user_id not in self._authorized:
            return False
        self._authorized.discard(user_id)
        self._save()
        return True

    def list_users(self) -> list:
        return sorted(self._authorized)


# ═══════════════════════════════════════════════════════════════════
# Webhook Logger
# ═══════════════════════════════════════════════════════════════════

class WebhookLogger:
    def __init__(self, get_session):
        self._get_session = get_session  # shares the bot's aiohttp session

    async def send_embed(self, url: str, title: str, description: str, color: int, fields=None):
        if not url:
            return
        embed = {"title": title, "description": description, "color": color}
        if fields:
            embed["fields"] = fields
        try:
            async with self._get_session().post(url, json={"embeds": [embed]}) as r:
                if r.status not in (200, 204):
                    print(f"[Webhook] Status {r.status}")
        except Exception as e:
            print(f"[Webhook] Error: {e}")


# ═══════════════════════════════════════════════════════════════════
# Slash Resolver — uses the library's own guild command index endpoint
# ═══════════════════════════════════════════════════════════════════

class SlashResolver:
    # Re-resolve every hour so version changes are picked up
    CACHE_TTL = 3600
    BUMP_HINTS = ("bump", "up", "boost", "raise")

    def __init__(self, http):
        self.http = http
        self._cache = {}       # (guild_id, command_name, app_id) -> (cmd_dict, timestamp)
        self._index_cache = {}  # guild_id -> (raw_cmds, timestamp)

    async def _get_index(self, guild_id: int) -> list:
        cached, ts = self._index_cache.get(guild_id, (None, 0))
        if cached and (time.time() - ts) < self.CACHE_TTL:
            return cached
        try:
            data = await self.http.guild_application_command_index(guild_id)
            cmds = data.get("application_commands", [])
        except Exception as e:
            print(f"[Resolver] guild_application_command_index failed: {e}")
            cmds = []
        self._index_cache[guild_id] = (cmds, time.time())
        return cmds

    async def find_candidates(self, guild_id: int) -> list:
        """Return every top-level slash command that looks bump-related."""
        cmds = await self._get_index(guild_id)
        out = []
        for cmd in cmds:
            if cmd.get("type", 1) != 1:
                continue
            name = (cmd.get("name") or "").lower()
            if any(hint in name for hint in self.BUMP_HINTS):
                out.append(self._build_info(cmd))
        return out

    async def resolve(self, guild_id: int, command_name: str, app_id: str) -> dict:
        key = (guild_id, command_name, str(app_id))
        cached, ts = self._cache.get(key, (None, 0))
        if cached and (time.time() - ts) < self.CACHE_TTL:
            return cached

        cmds = await self._get_index(guild_id)
        for cmd in cmds:
            if cmd.get("name") == command_name and str(cmd.get("application_id", "")) == str(app_id):
                info = self._build_info(cmd)
                self._cache[key] = (info, time.time())
                return info

        print(f"[Resolver] Could not find /{command_name} (app {app_id}) in guild {guild_id}")
        return None

    def _build_info(self, cmd: dict) -> dict:
        return {
            "id": str(cmd["id"]),
            "name": cmd["name"],
            "application_id": str(cmd.get("application_id", "")),
            "application_name": cmd.get("application_name") or cmd.get("name"),
            "version": str(cmd.get("version", "1")),
            "type": cmd.get("type", 1),
        }

    def invalidate(self, guild_id: int, command_name: str = None, app_id: str = None):
        self._index_cache.pop(guild_id, None)
        if command_name and app_id:
            self._cache.pop((guild_id, command_name, str(app_id)), None)
        else:
            for key in [k for k in self._cache if k[0] == guild_id]:
                self._cache.pop(key, None)


# ═══════════════════════════════════════════════════════════════════
# Bump Engine — posts directly to /interactions via aiohttp
# using the library's own HeadersContext for a live build number
# ═══════════════════════════════════════════════════════════════════

async def send_bump(sess: aiohttp.ClientSession, token: str, guild_id: int, channel_id: int,
                    cmd: dict, ctx: HeadersContext) -> bool:
    session_id = "".join(random.choices("0123456789abcdef", k=32))
    nonce = str(int(time.time() * 1000))

    headers = {
        "Authorization": token,
        "Content-Type": "application/json",
        "User-Agent": ctx.user_agent,
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate, br",
        "Referer": f"https://discord.com/channels/{guild_id}/{channel_id}",
        "Origin": "https://discord.com",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
        "X-Debug-Options": "bugReporterEnabled",
        "X-Discord-Locale": "en-US",
        "X-Discord-Timezone": random.choice(TIMEZONES),
        "X-Super-Properties": ctx.encoded_super_properties,
    }

    payload = {
        "type": 2,
        "application_id": cmd["application_id"],
        "guild_id": str(guild_id),
        "channel_id": str(channel_id),
        "session_id": session_id,
        "data": {
            "version": cmd["version"],
            "id": cmd["id"],
            "name": cmd["name"],
            "type": cmd["type"],
            "options": [],
            "application_command_target_id": None,
        },
        "nonce": nonce,
    }

    async with sess.post(
        INTERACTIONS_URL,
        headers=headers,
        json=payload,
        timeout=aiohttp.ClientTimeout(total=30),
    ) as resp:
        ts = datetime.now().strftime("%H:%M:%S")
        if resp.status == 204:
            return True
        if resp.status == 429:
            retry_after = float(resp.headers.get("Retry-After", 60))
            print(f"[{ts}] Rate limited — sleeping {retry_after}s")
            await asyncio.sleep(retry_after)
            return False
        body = await resp.text()
        print(f"[{ts}] HTTP {resp.status}: {body[:300]}")
        return False


# ═══════════════════════════════════════════════════════════════════
# Bot
# ═══════════════════════════════════════════════════════════════════

class BumpBot(commands.Bot):
    def __init__(self, cfg: dict):
        # self_bot=False: the controller account (not Keira's account) sends commands
        # Keira's account runs the bot but cannot trigger commands itself
        # No intents — discord.py-self does not use them for user accounts
        super().__init__(command_prefix="%", self_bot=False)

        self.cfg = cfg
        self.controller_id = int(cfg["controller_id"])

        self.access = AccessControl(self.controller_id)
        self.bump_sessions = load_sessions()   # guild_id (str) -> session dict
        self.webhook = WebhookLogger(self._get_http_session)

        self.resolver = None      # set in setup_hook
        self._hctx = None         # HeadersContext — set in setup_hook (has live build number)
        self._http_sess = None    # one shared aiohttp session for bumps + webhooks
        self._loop_tasks = {}     # guild_id (str) -> asyncio.Task
        self._last_candidates = {}  # guild_id (str) -> %findbumps results, used by %addbump

        # cross-session throttle: when 2+ guilds are bumping, keep actual
        # bump sends at least MIN_GLOBAL_GAP apart (+ random jitter) so they
        # don't cluster together and look automated
        self._global_bump_lock = asyncio.Lock()
        self._last_global_bump = 0.0

    # ── setup ─────────────────────────────────────────────────────────

    async def setup_hook(self):
        build = await self._refresh_headers()
        print(f"[Bot] Live build number: {build}")

        self.resolver = SlashResolver(self.http)
        self._register_commands()

    def _get_http_session(self) -> aiohttp.ClientSession:
        if self._http_sess is None or self._http_sess.closed:
            self._http_sess = aiohttp.ClientSession()
        return self._http_sess

    async def _refresh_headers(self) -> str:
        # HeadersContext.default() fetches the live Discord build number and Chrome version
        self._hctx = await HeadersContext.default(self._get_http_session())
        return self._build_number()

    def _build_number(self) -> str:
        return self._hctx.super_properties.get("client_build_number", "?") if self._hctx else "?"

    async def on_ready(self):
        print(f"[Bot] v{__version__} online as {self.user} (ID: {self.user.id})")
        print(f"[Bot] Controller: {self.controller_id}")
        auth = self.access.list_users()
        if auth:
            print(f"[Bot] Extra authorized users: {auth}")
        if self.bump_sessions:
            names = ", ".join(f"{s['name']} ({gid})" for gid, s in self.bump_sessions.items())
            print(f"[Bot] Loaded sessions: {names}")
            for gid, session in self.bump_sessions.items():
                if session.get("running"):
                    self._ensure_task(gid)
            resumed = [s["name"] for s in self.bump_sessions.values() if s.get("running")]
            if resumed:
                print(f"[Bot] Resumed bump loop for: {', '.join(resumed)}")

    async def on_message(self, message):
        if message.content.startswith(self.command_prefix):
            where = f"{message.guild.name} #{getattr(message.channel, 'name', message.channel.id)}" if message.guild else "DM"
            print(f"[Cmd] Seen {message.content!r} from {message.author} ({message.author.id}) in {where}")
            if message.author.id == self.user.id:
                # self_bot=False: the library ignores commands sent by the bot's own account
                print(f"[Cmd]   ignored: sent from the bot's own account — send it from the controller ({self.controller_id}) or an authorized user")
        await self.process_commands(message)

    async def on_command(self, ctx):
        print(f"[Cmd] Running %{ctx.command} for {ctx.author} ({ctx.author.id})")

    async def on_command_error(self, ctx, error):
        if isinstance(error, commands.CommandNotFound):
            print(f"[Cmd]   unknown command: {ctx.message.content!r}")
            return
        print(f"[Cmd]   %{ctx.command} failed: {type(error).__name__}: {error}")
        traceback.print_exception(type(error), error, error.__traceback__)
        try:
            await ctx.send(f"`%{ctx.command}` failed: {error}", delete_after=15)
        except Exception:
            pass

    # ── helpers ───────────────────────────────────────────────────────

    def _allowed(self, ctx) -> bool:
        if self.access.is_allowed(ctx.author.id):
            return True
        print(f"[Cmd]   denied: {ctx.author} ({ctx.author.id}) is not the controller or an authorized user")
        return False

    async def _allowed_in_guild(self, ctx) -> bool:
        if not self._allowed(ctx):
            return False
        if not ctx.guild:
            await ctx.send("Must be used in a server.", delete_after=10)
            return False
        return True

    def _only_controller(self, ctx) -> bool:
        return ctx.author.id == self.controller_id

    @staticmethod
    def _parse_uid(arg: str):
        m = re.match(r"<@!?(\d+)>", arg.strip())
        if m:
            return int(m.group(1))
        s = arg.strip()
        return int(s) if s.isdigit() else None

    @staticmethod
    def _parse_channel_id(arg: str):
        m = re.match(r"<#(\d+)>", arg.strip())
        if m:
            return m.group(1)
        s = arg.strip()
        return s if s.isdigit() else None

    def _jitter_gap(self) -> float:
        # small stagger between two bumps firing close together
        return random.uniform(5, 30)

    MIN_GLOBAL_GAP = 1800  # 30 minutes, hard floor between bumps across ALL guilds

    async def _await_global_slot(self):
        """Block until it's this bump's turn, keeping bumps from different
        guilds at least MIN_GLOBAL_GAP + random jitter apart. Reserves the
        slot immediately so concurrent callers queue up correctly."""
        active_guilds = sum(1 for s in self.bump_sessions.values() if s.get("running"))
        async with self._global_bump_lock:
            if active_guilds > 1:
                min_gap = self.MIN_GLOBAL_GAP + random.uniform(0, 300)  # up to +5min jitter
                wait = min_gap - (time.time() - self._last_global_bump)
                if wait > 0:
                    await asyncio.sleep(wait)
            self._last_global_bump = time.time()

    def _jitter_interval(self, cooldown: int) -> float:
        # cooldown + 0-29 extra minutes + 0-59 seconds + 0-999 milliseconds
        extra = (
            random.randint(0, 29) * 60
            + random.randint(0, 59)
            + random.randint(0, 999) / 1000.0
        )
        return cooldown + extra

    def _next_str(self, next_ts: float) -> str:
        if not next_ts:
            return "unknown"
        diff = next_ts - time.time()
        secs = max(0.0, diff)
        m, s = divmod(int(secs), 60)
        when = datetime.fromtimestamp(next_ts).strftime("%H:%M:%S")
        return f"~{m}m {s}s (at {when})"

    async def _log(self, session: dict, title: str, desc: str, color: int = 0x5865F2, fields=None):
        print(f"[Bot:{session['name']}] {desc}")
        base_fields = fields or []
        if session.get("log_webhook_url"):
            await self.webhook.send_embed(
                session["log_webhook_url"], title, desc, color, fields=base_fields
            )
        if session.get("log_channel_id"):
            try:
                channel = self.get_channel(int(session["log_channel_id"])) or await self.fetch_channel(
                    int(session["log_channel_id"])
                )
                embed = discord.Embed(title=title, description=desc, color=color)
                for f in base_fields:
                    embed.add_field(name=f["name"], value=f["value"], inline=f.get("inline", True))
                await channel.send(embed=embed)
            except Exception as e:
                print(f"[Bot:{session['name']}] Log channel send failed: {e}")

    def _save(self):
        save_sessions(self.bump_sessions)

    # ── bump loop ─────────────────────────────────────────────────────

    async def _bump_loop(self, guild_id: str):
        await self.wait_until_ready()
        session = self.bump_sessions[guild_id]
        print(f"[Bot:{session['name']}] Bump loop started")
        announced = None

        while session.get("running"):
            bumps = session["bumps"]
            if not bumps:
                if announced != "empty":
                    announced = "empty"
                    print(f"[Bot:{session['name']}] No bump commands set — use %addbump")
                await asyncio.sleep(60)
                continue

            # sleep until the soonest bump is due
            now = time.time()
            soonest = min(bumps, key=lambda b: b["next_bump"] or 0)
            wait = max(0.0, (soonest["next_bump"] or now) - now)
            if wait > 0:
                if announced != soonest["next_bump"]:
                    announced = soonest["next_bump"]
                    print(f"[Bot:{session['name']}] Next /{soonest['command_name']} in {self._next_str(soonest['next_bump'])}")
                await asyncio.sleep(min(wait, 60))
                continue

            # human-like pre-action delay
            await asyncio.sleep(random.uniform(5, 45))
            if not session.get("running"):
                break

            # fire every bump that's currently due, small jitter between each
            due = [b for b in bumps if (b["next_bump"] or 0) <= time.time()]
            for i, entry in enumerate(due):
                if not session.get("running"):
                    break
                if i > 0:
                    await asyncio.sleep(self._jitter_gap())

                print(f"[Bot:{session['name']}] Sending /{entry['command_name']}...")
                try:
                    await self._fire_bump(guild_id, session, entry)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    # network blips / sleep-wake used to raise out of here and
                    # silently kill the whole loop — treat them as a failed bump
                    await self._record_failure(session, entry, f"{type(e).__name__}: {e}")

    async def _fire_bump(self, guild_id: str, session: dict, entry: dict):
        cmd = await self.resolver.resolve(int(guild_id), entry["command_name"], entry["app_id"])
        if not cmd:
            await self._record_failure(session, entry, "command not found in this server — try %resolve")
            return

        await self._await_global_slot()
        if not session.get("running"):
            return

        success = await send_bump(
            self._get_http_session(),
            self.http.token,
            int(guild_id),
            int(session["channel_id"]),
            cmd,
            self._hctx,
        )

        ts = datetime.now().strftime("%H:%M:%S")
        if success:
            entry["last_bump"] = time.time()
            entry["consecutive_failures"] = 0
            entry["total_bumps"] += 1
            entry["next_bump"] = time.time() + self._jitter_interval(entry["cooldown"])
            self._save()
            await self._log(
                session,
                f"{entry['command_name']} #{entry['total_bumps']} Sent",
                f"[{ts}] /{entry['command_name']} sent successfully. Next in {self._next_str(entry['next_bump'])}",
                color=0x57F287,
                fields=[{"name": "Channel", "value": session["channel_id"], "inline": True}],
            )
        else:
            await self._record_failure(session, entry, "request rejected — see console for HTTP status")

    async def _record_failure(self, session: dict, entry: dict, reason: str):
        entry["consecutive_failures"] += 1
        n = entry["consecutive_failures"]
        backoff = min(1800, 60 * (2 ** n)) + random.uniform(0, 30)
        entry["next_bump"] = time.time() + backoff
        self._save()
        ts = datetime.now().strftime("%H:%M:%S")
        msg = f"[{ts}] /{entry['command_name']} failure #{n} ({reason}) — backing off {backoff:.0f}s"
        # surface it in the log channel/webhook on the 1st failure and every 5th
        # after, so a broken bump isn't silent but doesn't spam either
        if n == 1 or n % 5 == 0:
            await self._log(session, f"{entry['command_name']} failed", msg, color=0xED4245)
        else:
            print(f"[Bot:{session['name']}] {msg}")

    def _ensure_task(self, guild_id: str):
        existing = self._loop_tasks.get(guild_id)
        if existing and not existing.done():
            return
        task = asyncio.create_task(self._bump_loop(guild_id))
        task.add_done_callback(lambda t, gid=guild_id: self._on_loop_done(gid, t))
        self._loop_tasks[guild_id] = task

    def _on_loop_done(self, guild_id: str, task: asyncio.Task):
        if task.cancelled() or task.exception() is None:
            return
        name = self.bump_sessions.get(guild_id, {}).get("name", guild_id)
        print(f"[Bot:{name}] Bump loop crashed: {task.exception()!r} — restarting in 60s")
        asyncio.get_running_loop().call_later(60, self._ensure_task, guild_id)

    # ── commands ──────────────────────────────────────────────────────

    def _register_commands(self):

        @self.command(name="start")
        async def cmd_start(ctx, channel: str = None, log_target: str = None, *, name: str = None):
            if not await self._allowed_in_guild(ctx):
                return

            gid = str(ctx.guild.id)
            channel_id = self._parse_channel_id(channel) if channel else str(ctx.channel.id)
            if channel and not channel_id:
                await ctx.send("Invalid channel — use a #channel mention or ID.", delete_after=10)
                return

            session = self.bump_sessions.get(gid)
            if session is None:
                session = new_session(name or ctx.guild.name, channel_id)
                self.bump_sessions[gid] = session
            else:
                session["channel_id"] = channel_id
                if name:
                    session["name"] = name

            if log_target:
                if log_target.startswith("http"):
                    session["log_webhook_url"] = log_target
                    session["log_channel_id"] = None
                else:
                    log_id = self._parse_channel_id(log_target)
                    if not log_id:
                        await ctx.send("Invalid log target — use a webhook URL, #channel mention, or ID.", delete_after=10)
                        return
                    session["log_channel_id"] = log_id
                    session["log_webhook_url"] = None

            if not session["bumps"]:
                session["bumps"].append(
                    new_bump_entry(self.cfg.get("application_id", DISBOARD_APP_ID),
                                   self.cfg.get("command_name", "bump"),
                                   DISBOARD_COOLDOWN)
                )

            print(f"[Cmd]   start: guild={gid} channel={channel_id} bumps={len(session['bumps'])} running={session['running']}")
            if session["running"]:
                self._save()
                self._ensure_task(gid)  # revive the loop if it died
                await ctx.send(f"Already running for **{session['name']}**.", delete_after=10)
                return

            session["running"] = True
            self._save()
            self._ensure_task(gid)
            await ctx.send(
                f"Bump loop started for **{session['name']}** in <#{channel_id}> "
                f"({len(session['bumps'])} bump command(s)).",
                delete_after=15,
            )

        @self.command(name="stop")
        async def cmd_stop(ctx):
            if not await self._allowed_in_guild(ctx):
                return
            gid = str(ctx.guild.id)
            session = self.bump_sessions.get(gid)
            if not session or not session.get("running"):
                await ctx.send("Not running.", delete_after=10)
                return
            session["running"] = False
            self._save()
            task = self._loop_tasks.pop(gid, None)
            if task:
                task.cancel()
            await ctx.send(f"Bump loop stopped for **{session['name']}**.", delete_after=10)

        @self.command(name="status")
        async def cmd_status(ctx):
            if not await self._allowed_in_guild(ctx):
                return
            gid = str(ctx.guild.id)
            session = self.bump_sessions.get(gid)
            if not session:
                await ctx.send("No session configured for this server. Use `%start` first.", delete_after=10)
                return

            build = self._build_number()
            status = "running" if session.get("running") else "stopped"
            lines = [f"**{session['name']}** — {status} | Channel: <#{session['channel_id']}> | Build: {build}"]
            for b in session["bumps"]:
                last_ts = b["last_bump"]
                last = datetime.fromtimestamp(last_ts).strftime("%H:%M:%S") if last_ts else "Never"
                nxt = self._next_str(b["next_bump"]) if session.get("running") else "N/A"
                lines.append(
                    f"• `/{b['command_name']}` (app {b['app_id']}) — Last: {last} | "
                    f"Total: {b['total_bumps']} | Fails: {b['consecutive_failures']} | Next: {nxt}"
                )
            await ctx.send("\n".join(lines), delete_after=30)

        @self.command(name="findbumps")
        async def cmd_findbumps(ctx):
            if not await self._allowed_in_guild(ctx):
                return
            candidates = await self.resolver.find_candidates(ctx.guild.id)
            if not candidates:
                await ctx.send("No bump-like commands found in this server.", delete_after=10)
                return
            self._last_candidates[str(ctx.guild.id)] = candidates
            lines = [f"Found {len(candidates)} possible bump command(s):"]
            for i, c in enumerate(candidates, 1):
                lines.append(f"{i}. `/{c['name']}` — {c['application_name']} (app {c['application_id']})")
            lines.append("Use `%addbump <number> [cooldown_minutes]` to add it (cooldown required unless it's Disboard).")
            await ctx.send("\n".join(lines), delete_after=60)

        @self.command(name="addbump")
        async def cmd_addbump(ctx, index: int, cooldown_minutes: float = None):
            if not await self._allowed_in_guild(ctx):
                return
            gid = str(ctx.guild.id)
            candidates = self._last_candidates.get(gid)
            if not candidates or index < 1 or index > len(candidates):
                await ctx.send("Invalid index — run `%findbumps` first.", delete_after=10)
                return

            chosen = candidates[index - 1]
            is_disboard = chosen["application_id"] == DISBOARD_APP_ID
            if cooldown_minutes is None and not is_disboard:
                await ctx.send("Cooldown (minutes) is required for non-Disboard bump commands.", delete_after=10)
                return
            cooldown = int(cooldown_minutes * 60) if cooldown_minutes else DISBOARD_COOLDOWN

            session = self.bump_sessions.get(gid)
            if session is None:
                session = new_session(ctx.guild.name, ctx.channel.id)
                self.bump_sessions[gid] = session

            if any(b["app_id"] == chosen["application_id"] and b["command_name"] == chosen["name"]
                   for b in session["bumps"]):
                await ctx.send("That bump command is already added.", delete_after=10)
                return

            session["bumps"].append(new_bump_entry(chosen["application_id"], chosen["name"], cooldown))
            self._save()
            await ctx.send(
                f"Added `/{chosen['name']}` ({chosen['application_name']}) — cooldown {cooldown // 60}m.",
                delete_after=15,
            )

        @self.command(name="removebump")
        async def cmd_removebump(ctx, app_id: str):
            if not await self._allowed_in_guild(ctx):
                return
            gid = str(ctx.guild.id)
            session = self.bump_sessions.get(gid)
            if not session:
                await ctx.send("No session for this server.", delete_after=10)
                return
            before = len(session["bumps"])
            session["bumps"] = [b for b in session["bumps"] if b["app_id"] != app_id]
            if len(session["bumps"]) == before:
                await ctx.send("No matching bump command found.", delete_after=10)
                return
            self._save()
            await ctx.send("Removed.", delete_after=10)

        @self.command(name="add")
        async def cmd_add(ctx, user: str):
            if not self._only_controller(ctx):
                return
            uid = self._parse_uid(user)
            if not uid:
                await ctx.send("Invalid user — use a mention or ID.", delete_after=10)
                return
            if self.access.add(uid):
                await ctx.send(f"Added <@{uid}>.", delete_after=10)
            else:
                await ctx.send("Already authorized or is controller.", delete_after=10)

        @self.command(name="remove")
        async def cmd_remove(ctx, user: str):
            if not self._only_controller(ctx):
                return
            uid = self._parse_uid(user)
            if not uid:
                await ctx.send("Invalid user.", delete_after=10)
                return
            if self.access.remove(uid):
                await ctx.send(f"Removed <@{uid}>.", delete_after=10)
            else:
                await ctx.send("Not in authorized list.", delete_after=10)

        @self.command(name="list")
        async def cmd_list(ctx):
            if not self._allowed(ctx):
                return
            users = self.access.list_users()
            if not users:
                await ctx.send("No extra authorized users (controller only).", delete_after=10)
            else:
                mentions = ", ".join(f"<@{u}>" for u in users)
                await ctx.send(f"Authorized: {mentions}", delete_after=15)

        @self.command(name="sessions")
        async def cmd_sessions(ctx):
            if not self._only_controller(ctx):
                return
            if not self.bump_sessions:
                await ctx.send("No sessions configured.", delete_after=10)
                return
            lines = ["**All sessions:**"]
            for gid, s in self.bump_sessions.items():
                status = "running" if s.get("running") else "stopped"
                lines.append(f"• {s['name']} (`{gid}`) — {status} — {len(s['bumps'])} bump(s)")
            await ctx.send("\n".join(lines), delete_after=30)

        @self.command(name="resolve")
        async def cmd_resolve(ctx):
            if not await self._allowed_in_guild(ctx):
                return
            gid = str(ctx.guild.id)
            session = self.bump_sessions.get(gid)
            if not session or not session["bumps"]:
                await ctx.send("No bump commands configured for this server.", delete_after=10)
                return
            self.resolver.invalidate(ctx.guild.id)
            lines = []
            for b in session["bumps"]:
                cmd = await self.resolver.resolve(ctx.guild.id, b["command_name"], b["app_id"])
                if cmd:
                    lines.append(f"`/{cmd['name']}` — id: `{cmd['id']}` app: `{cmd['application_id']}`")
                else:
                    lines.append(f"`/{b['command_name']}` (app {b['app_id']}) — not found")
            await ctx.send("\n".join(lines), delete_after=20)

        @self.command(name="refreshbuild")
        async def cmd_refreshbuild(ctx):
            if not self._allowed(ctx):
                return
            build = await self._refresh_headers()
            await ctx.send(f"Build refreshed: `{build}`", delete_after=10)

    # ── cleanup ───────────────────────────────────────────────────────

    async def close(self):
        # keep each session's running flag as-is so a restart resumes bumping;
        # only %stop should turn a session off
        self._save()
        for task in self._loop_tasks.values():
            task.cancel()
        if self._http_sess and not self._http_sess.closed:
            await self._http_sess.close()
        await super().close()


# ═══════════════════════════════════════════════════════════════════
# Entry Point
# ═══════════════════════════════════════════════════════════════════

def main():
    # guild names like 『 Gamer Girls HQ 』 crash print() on cp1252 when output is redirected
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    lock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        lock.bind(("127.0.0.1", INSTANCE_LOCK_PORT))
    except OSError:
        print("[Bot] Another copy of the bot is already running — close it first.")
        return

    cfg = read_json(CONFIG_PATH, None)
    if cfg is None:
        print(f"[Bot] {CONFIG_PATH.name} not found — copy {CONFIG_EXAMPLE_PATH.name} to "
              f"{CONFIG_PATH.name} and fill in your token and controller_id.")
        return
    missing = [k for k in ("token", "controller_id") if not str(cfg.get(k, "")).strip()
               or str(cfg.get(k)).startswith("YOUR_")]
    if missing:
        print(f"[Bot] {CONFIG_PATH.name} is missing: {', '.join(missing)}")
        return

    print(f"[Bot] Discord Self-Bot Command Automator v{__version__}")
    bot = BumpBot(cfg)
    bot.run(cfg["token"])


if __name__ == "__main__":
    main()
