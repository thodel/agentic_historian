"""Discord bot for the Agentic Historian project.

Provides slash commands to trigger and monitor the A→B→C pipeline
directly from this Discord channel.
"""

import asyncio
import logging
import threading
import time
from pathlib import Path

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

import config
from orchestrator import run_full_pipeline, run_agent_a, run_agent_b, run_agent_c, run_agent_d, run_agent_e, run_hot_folder
from discord import Intents, Option, Interaction, ButtonStyle
import discord
from discord.ui import View
from discord.ext import commands

from loguru import logger

logging.basicConfig(level=logging.INFO)
logger.configure(extra={"extra": {}})

intents = Intents.default()
# `debug_guilds` registers every slash command in that one guild, where Discord
# makes it usable immediately. Without it the commands are global and Discord
# takes up to an hour to roll a *new* one out — during which a correctly
# deployed command is indistinguishable from a missing one (#589). None keeps
# the global behaviour, so a multi-server install is unaffected.
bot = commands.Bot(
    command_prefix="!", intents=intents,
    debug_guilds=[config.DISCORD_GUILD_ID] if config.DISCORD_GUILD_ID else None)


# ── Helpers ──────────────────────────────────────────────────────────────────

def _job_status(phase: str) -> str:
    """Return a one-liner status for a pipeline phase."""
    from reporter import load_progress
    data = load_progress()
    key = f"phase_{phase}"
    if key not in data:
        return "unknown"
    info = data[key]
    return f"[{info.get('status','?')}] {info.get('notes','')}"


# ── Concurrency guard (#15) ──────────────────────────────────────────────────
# The orchestrator/agents are synchronous and can run for minutes. Calling them
# directly inside an async command handler blocks the Discord event loop (the bot
# stops answering heartbeats and other commands). We instead push blocking work
# onto a single FIFO queue drained by one worker that runs each job in a thread
# via asyncio.to_thread (#148). Commands/gate clicks enqueue and await a future,
# so they never race and the event loop stays responsive.

_job_queue: "asyncio.Queue" = asyncio.Queue()
_worker_task = None


# ── Role-based access control (#105, fail-closed #572) ───────────────────────
#
# Fail-CLOSED (#572): an unset role id no longer means "open to everyone". When
# no role is configured a gated command is refused to ordinary members; only a
# Discord server admin / guild owner may run it (so the operator is never locked
# out while the gate is unconfigured), and a warning is logged pointing at the
# fix. Set REQUIRED_DISCORD_ROLE_ID to restrict commands to exactly that role.
import functools


def _caller_role_ids(ctx) -> set:
    """The role ids the invoking member carries (empty set when unknown)."""
    return {role.id for role in getattr(ctx.author, "roles", None) or []}


def _is_guild_admin(ctx) -> bool:
    """A Discord server admin or the guild owner — the floor when no role gate is
    configured, so ordinary members are refused but the operator is not."""
    guild = getattr(ctx, "guild", None)
    author = getattr(ctx, "author", None)
    if guild is not None and getattr(author, "id", None) == getattr(guild, "owner_id", None):
        return True
    perms = getattr(author, "guild_permissions", None)
    return bool(perms is not None
                and (getattr(perms, "administrator", False)
                     or getattr(perms, "manage_guild", False)))


def _authorised(ctx, role_id, *, what: str) -> bool:
    """Whether the caller may run a gated command (fail-closed, #572).

    A configured role id → the caller must hold exactly that role. No role id →
    refuse all but Discord server admins / the guild owner, and warn so the gate
    gets configured.
    """
    if role_id:
        return role_id in _caller_role_ids(ctx)
    logger.warning(
        "[auth] no {} role configured — refusing all but Discord server admins. "
        "Set REQUIRED_DISCORD_ROLE_ID (and REQUIRED_ADMIN_ROLE_ID) to gate by role.",
        what)
    return _is_guild_admin(ctx)


# ── Security posture at startup (SEC-19, #646) ───────────────────────────────
#
# `config.py` claimed the bot "warns at startup" when no role is configured. It
# did not: the only warning sat in `_authorised` and fired **per command
# invocation**, so whoever put the bot into an open server got no signal until a
# member happened to run a gated command and somebody happened to read the log.
# The epic's goal is a bot that can be deployed into an open server, and the
# three things left are settings — a commit cannot set them, but it can make it
# impossible to deploy without seeing whether they are set.
#
# **Three-valued, not two** (#119, #595, #631, #633 — the same lesson each time).
# The server-side command permissions in Discord are the layer that acts *before*
# this code (SEC-1, point 5) and cannot be read from inside this process. A row
# claiming "fine" because it measured nothing is exactly the defect this epic
# removed in four other places, so "not checkable from here" is its own state and
# never counts as a pass.

#: What a posture row's ``ok`` means: True measured and set, False measured and
#: not set, **None** not determinable from inside this process.
POSTURE_UNKNOWN = None


def security_posture(cfg=None) -> list[tuple[str, "bool | None", str]]:
    """The security-relevant settings, as ``(label, ok, consequence)`` rows.

    Pure and takes its config as an argument so it can be exercised against any
    combination; ``None`` uses the live module.
    """
    cfg = cfg if cfg is not None else config
    base = getattr(cfg, "REQUIRED_DISCORD_ROLE_ID", None)
    # The admin role as EXPLICITLY set — captured in config.py before the
    # base-role inheritance. This, and not the effective value, is what /update
    # reads (SEC-5, #576).
    deploy = getattr(cfg, "DEPLOY_ADMIN_ROLE_ID", None)
    admin = getattr(cfg, "REQUIRED_ADMIN_ROLE_ID", None)
    guild = getattr(cfg, "DISCORD_GUILD_ID", None)

    rows: list[tuple[str, "bool | None", str]] = [
        ("REQUIRED_DISCORD_ROLE_ID", bool(base),
         "gesetzt — gegatete Befehle verlangen diese Rolle" if base else
         "NICHT gesetzt — gegatete Befehle sind für alle ausser Server-Admins "
         "und dem Guild-Owner gesperrt (fail-closed, SEC-1)"),

        ("REQUIRED_ADMIN_ROLE_ID (ausdrücklich)", bool(deploy),
         "gesetzt — /update ist für diese Rolle freigegeben" if deploy else
         "NICHT ausdrücklich gesetzt — /update ist für ALLE gesperrt "
         "(SEC-5, so gewollt: ein Deploy zieht beliebigen main mit allen Secrets)"),

        ("Admin-Rolle, effektiv", bool(admin),
         (f"von der Basisrolle geerbt" if admin and not deploy else
          "eigene Rolle" if admin else
          "keine — Admin-Befehle sind auf Server-Admins beschränkt")),

        ("DISCORD_GUILD_ID", bool(guild),
         "gesetzt — neue Befehle sind nach dem Neustart sofort da" if guild else
         "NICHT gesetzt — Befehle werden global registriert, Discord verteilt sie "
         "mit bis zu einer Stunde Verzögerung (#589)"),

        ("Befehlsberechtigungen in Discord", POSTURE_UNKNOWN,
         "von hier aus nicht prüfbar — diese Schicht wirkt VOR dem Code und ist "
         "im Server einzustellen (SEC-1, Punkt 5)"),
    ]
    return rows


def format_posture(rows) -> list[str]:
    """One line per row, with the unmeasurable ones marked as such."""
    marks = {True: "ok  ", False: "FEHLT", POSTURE_UNKNOWN: "?   "}
    return [f"[{marks[ok]}] {label}: {note}" for label, ok, note in rows]


def log_security_posture(cfg=None) -> list[str]:
    """Report the posture once, to the log and the console.

    The console matters as much as the log: starting the service is where the
    operator is looking, and a line only in the log is a line nobody reads while
    deploying.
    """
    rows = security_posture(cfg)
    lines = format_posture(rows)
    missing = [label for label, ok, _ in rows if ok is False]
    header = ("[sec] Sicherheitslage — alles Prüfbare gesetzt"
              if not missing else
              f"[sec] Sicherheitslage — {len(missing)} Einstellung(en) fehlen: "
              + ", ".join(missing))
    logger.warning(header) if missing else logger.info(header)
    for line in lines:
        logger.info(f"[sec] {line}")
    print(header)
    for line in lines:
        print(f"  {line}")
    return lines


#: The commands that deliberately carry **no** permission gate, with the reason
#: each one is allowed to (SEC-18, #641).
#:
#: SEC-1 (#572) gated the state-changing and expensive commands and left these
#: four open as read-only. That was a decision, but it was written down nowhere,
#: so the next sweep could not tell it from an oversight — and nothing stopped a
#: *new* ungated command from slipping in: the SEC-1 tests name their commands
#: one by one, so ten commands added after the audit were covered by discipline
#: alone. ``test_ah_641`` now walks every registered command and requires either
#: a gate or an entry here, which makes adding one a decision somebody has to
#: write down.
#:
#: Entries are not a blessing. ``/search`` is the weakest of the four: it makes
#: federated MCP calls, so it spends somebody else's I/O budget, and it is the
#: one to gate first if these are revisited.
OPEN_COMMANDS = {
    "status":   "read-only: renders the pipeline report from local state",
    "progress": "read-only: phase status from local state",
    "entity":   "read-only: local entity index, cached per SEC-11 (#582)",
    "search":   "read-only, but federated MCP I/O — gate this one first",
}


#: Name of the attribute each gate decorator stamps onto its wrapper, read by
#: the SEC-18 (#641) coverage test. A marker rather than "does it have
#: ``__wrapped__``": any ``functools.wraps`` decorator has that, so it cannot
#: tell a gate from an unrelated wrapper, and a coverage test that cannot tell
#: the difference is the kind that passes while the gate is gone.
GATE_ATTR = "__ah_gate__"


def _mark_gate(wrapper, name: str):
    """Stamp *wrapper* as a permission gate.

    Set **after** ``functools.wraps``, which copies ``__dict__`` from the wrapped
    function and would otherwise overwrite it.
    """
    setattr(wrapper, GATE_ATTR, name)
    return wrapper


def require_role(func):
    """Decorator: reject non-guild users and callers not authorised by the gate.

    Reads REQUIRED_DISCORD_ROLE_ID; fail-closed when it is unset (#572).
    """
    async def wrapper(ctx, *args, **kwargs):
        if not ctx.guild:
            await ctx.respond("❌ Dieser Befehl funktioniert nur in einem Discord-Server.", ephemeral=True)
            return
        if not _authorised(ctx, getattr(config, "REQUIRED_DISCORD_ROLE_ID", None), what="base"):
            await ctx.respond("⛔ Du hast nicht die erforderliche Rolle für diesen Befehl.", ephemeral=True)
            return
        return await func(ctx, *args, **kwargs)
    # Preserve command metadata so py-cord registers it correctly
    return _mark_gate(functools.wraps(func)(wrapper), "require_role")


def admin_only(func):
    """Decorator: require the admin role (REQUIRED_ADMIN_ROLE_ID) for /update etc.

    Like require_role but reads the separate admin role id. REQUIRED_ADMIN_ROLE_ID
    defaults to REQUIRED_DISCORD_ROLE_ID (config.py), so configuring the base gate
    also gates admin commands; fail-closed when neither is set (#572).
    """
    async def wrapper(ctx, *args, **kwargs):
        if not ctx.guild:
            await ctx.respond("❌ Dieser Befehl funktioniert nur in einem Discord-Server.", ephemeral=True)
            return
        if not _authorised(ctx, getattr(config, "REQUIRED_ADMIN_ROLE_ID", None), what="admin"):
            await ctx.respond("⛔ Dieser Befehl ist admins reserviert.", ephemeral=True)
            return
        return await func(ctx, *args, **kwargs)
    return _mark_gate(functools.wraps(func)(wrapper), "admin_only")


def deploy_admin_only(func):
    """Decorator for /update — the deploy command (SEC-5, #576).

    Stricter than :func:`admin_only`. `/update` pulls arbitrary `origin/main`,
    installs requirements and restarts the process with every secret on the host,
    so it requires a **dedicated** admin role that was configured in its own right
    (``config.DEPLOY_ADMIN_ROLE_ID``) and admits nobody otherwise. Unlike
    ``admin_only`` it does NOT inherit the base role and does NOT fall back to the
    Discord-admin / guild-owner bootstrap floor: deploying code with all secrets
    has no safe default operator, so with no dedicated admin role set `/update` is
    refused for everyone. Branch protection on `main` is the real safeguard
    (#565); this only keeps the Discord trigger from widening it.
    """
    async def wrapper(ctx, *args, **kwargs):
        if not ctx.guild:
            await ctx.respond("❌ Dieser Befehl funktioniert nur in einem Discord-Server.", ephemeral=True)
            return
        role_id = getattr(config, "DEPLOY_ADMIN_ROLE_ID", None)
        if not role_id:
            logger.warning(
                "[auth] /update refused: no dedicated REQUIRED_ADMIN_ROLE_ID is set. "
                "A deploy pulls arbitrary main with all secrets and needs its own admin "
                "role (SEC-5, #576) — it does not fall back to the base role or to "
                "server admins.")
            await ctx.respond(
                "⛔ `/update` ist gesperrt: keine eigene Admin-Rolle "
                "(`REQUIRED_ADMIN_ROLE_ID`) konfiguriert. Ein Deploy zieht beliebigen "
                "`main`-Stand mit allen Secrets — das verlangt eine ausdrücklich "
                "gesetzte Rolle, nicht bloss Server-Admins.", ephemeral=True)
            return
        if role_id not in _caller_role_ids(ctx):
            await ctx.respond("⛔ Dieser Befehl ist der Deploy-Admin-Rolle vorbehalten.", ephemeral=True)
            return
        return await func(ctx, *args, **kwargs)
    return _mark_gate(functools.wraps(func)(wrapper), "deploy_admin_only")


# ── Cost / DoS throttle (SEC-11, #582) ───────────────────────────────────────
#
# All blocking work runs through one FIFO queue with a single worker, so an
# unthrottled member can hold the queue — and the GPUs/LLM — for minutes by
# repeating an expensive command. The role gate (SEC-1) caps WHO can run these;
# this caps HOW OFTEN each person can, with a short per-(user, command) cooldown.
EXPENSIVE_COOLDOWN_S = 60.0
_last_expensive: dict[tuple[int, str], float] = {}


def _cooldown_remaining(ctx, command: str, *, seconds: float | None = None) -> float:
    """Seconds the caller must still wait before re-running *command*, or 0.0 if
    it may run now (recording the attempt when it is allowed)."""
    window = EXPENSIVE_COOLDOWN_S if seconds is None else seconds
    uid = getattr(getattr(ctx, "author", None), "id", 0)
    now = time.time()
    remaining = window - (now - _last_expensive.get((uid, command), 0.0))
    if remaining > 0:
        return remaining
    _last_expensive[(uid, command)] = now
    return 0.0


async def _cooldown_block(ctx, command: str) -> bool:
    """Tell the caller to wait and return True if *command* is on cooldown for
    them; otherwise record the run and return False. Call right after defer()."""
    wait = _cooldown_remaining(ctx, command)
    if wait > 0:
        await ctx.followup.send(
            f"⏳ Zu schnell — bitte {int(wait) + 1}s warten, bevor `/{command}` erneut läuft.")
        return True
    return False


# ── Entity-index cache (SEC-11, #582) ────────────────────────────────────────
#
# /entity rebuilt the index from data/outputs on EVERY call, walking the tree
# each time. Cache it briefly so a burst of look-ups does not re-walk repeatedly.
ENTITY_INDEX_TTL_S = 60.0
_entity_index_cache: dict = {"index": None, "at": 0.0}


def _get_entity_index():
    """The entity index, rebuilt at most once per ENTITY_INDEX_TTL_S (SEC-11)."""
    import entity_index
    now = time.time()
    if (_entity_index_cache["index"] is None
            or now - _entity_index_cache["at"] > ENTITY_INDEX_TTL_S):
        _entity_index_cache["index"] = entity_index.build_index(config.OUTPUTS_DIR)
        _entity_index_cache["at"] = now
    return _entity_index_cache["index"]


# ── Error reporting (SEC-14, #585) ───────────────────────────────────────────
#
# A raw exception posted into the channel can carry internal URLs, filesystem
# paths, gateway responses or (with SEC-10) file contents. This posts a generic
# line and sends the traceback to the log, where loguru records which handler
# raised it. Use it in place of `❌ Error: {e}`.
async def _report_error(ctx, exc: Exception, *, note: str = "",
                        ephemeral: bool = False) -> None:
    logger.exception("[cmd] {}", exc)
    msg = note or "Das hat nicht geklappt"
    try:
        await ctx.followup.send(f"❌ {msg} — Details siehe Log.", ephemeral=ephemeral)
    except Exception:                                # the report must never raise
        pass


async def _worker() -> None:
    """Single consumer: run queued blocking jobs serially, one thread at a time.

    A failing job resolves its caller's future with the exception and the worker
    keeps going (one bad job never stalls the queue).
    """
    while True:
        func, args, kwargs, fut = await _job_queue.get()
        try:
            result = await asyncio.to_thread(func, *args, **kwargs)
            if not fut.done():
                fut.set_result(result)
        except Exception as e:  # noqa: BLE001 — surfaced to the caller's future
            if not fut.done():
                fut.set_exception(e)
        finally:
            _job_queue.task_done()


def _ensure_worker() -> None:
    """Start the single worker on the running loop (idempotent, lazy).

    Also (re)starts it if the previous task is done or bound to a different
    (e.g. closed) loop.
    """
    global _worker_task
    loop = asyncio.get_running_loop()
    if (_worker_task is None or _worker_task.done()
            or _worker_task.get_loop() is not loop):
        _worker_task = loop.create_task(_worker())


async def _run_blocking(ctx, func, *args, **kwargs):
    """Enqueue a blocking job and await its result.

    Jobs are serialised through one worker (no per-user race, nothing dropped);
    the event loop stays responsive because the blocking call runs in a thread.
    """
    _ensure_worker()
    fut = asyncio.get_running_loop().create_future()
    await _job_queue.put((func, args, kwargs, fut))
    ahead = _job_queue.qsize()
    if ahead > 1 and ctx is not None:
        try:
            await ctx.followup.send(f"⏳ In Warteschlange (Position {ahead})…")
        except Exception:
            pass
    return await fut


async def _run_with_board(ctx, channel, func, *args, **kwargs):
    """Run a pipeline job with a live Discord progress board (#289, V-3).

    Builds a ProgressReporter bound to ``channel`` (the invoking channel for a
    command, or VERBOSE_PROGRESS_CHANNEL_ID for a background run), passes its
    thread-safe ``emit`` into the orchestrator as ``on_phase``, and always closes
    it. Flag off / no channel → no reporter, ``on_phase`` unset, behaviour
    byte-identical. Reporting never affects the job's result or errors.
    """
    import progress_reporter
    doc_id = Path(str(args[0])).stem if args else "run"
    reporter = progress_reporter.make_reporter(channel, doc_id)
    if reporter is not None:
        kwargs = {**kwargs, "on_phase": reporter.emit}
    try:
        return await _run_blocking(ctx, func, *args, **kwargs)
    finally:
        if reporter is not None:
            await reporter.close()


# ── Hot-folder watch ────────────────────────────────────────────────────────

_HOT_QUEUE: asyncio.Queue = asyncio.Queue()
_observer = None


class _HotFolderHandler(FileSystemEventHandler):
    """Debounced watchdog handler: enqueues (action, stem, path) to _HOT_QUEUE.

    - New file (stem unknown) → action="run"
    - Updated file (stem matches a RunState) → action="reprocess"
    - Ignores non-watched extensions.
    Debounce: a burst of events for the same path collapses to one enqueue after
    HOT_FOLDER_DEBOUNCE_SEC seconds of quiescence (#227).
    """

    def __init__(self):
        super().__init__()
        self._pending: dict[str, float] = {}  # stem → last_event_time

    def _enqueue(self, action: str, stem: str, path: Path) -> None:
        asyncio.get_event_loop().call_soon_threadsafe(
            _HOT_QUEUE.put_nowait, (action, stem, path)
        )

    def _stem_and_action(self, path: Path) -> tuple[str, str] | None:
        if path.suffix.lower() not in config.WATCHED_EXTENSIONS:
            return None
        stem = path.stem
        # Known run state → reprocess (pick up where it left off);
        # no run state → run (start fresh from model_select).
        from runstate import RunState
        if RunState.exists(stem):
            return (stem, "reprocess")
        return (stem, "run")

    def _dispatch(self, event, path: Path):
        if event.event_type not in ("created", "modified"):
            return
        result = self._stem_and_action(path)
        if result is None:
            return
        stem, action = result
        # Debounce: record event time; schedule dispatch after DEBOUNCE_SEC
        import time
        when = time.monotonic()
        self._pending[stem] = when
        delay = config.HOT_FOLDER_DEBOUNCE_SEC

        def _fire(when=when):
            # Only fire if no newer event has arrived for this stem
            last = self._pending.get(stem, 0)
            if last == when:
                self._pending.pop(stem, None)
                self._enqueue(action, stem, path)
        threading.Timer(delay, _fire).start()

    def on_created(self, event):
        self._dispatch(event, Path(event.src_path))

    def on_modified(self, event):
        self._dispatch(event, Path(event.src_path))


def _ensure_hot_watch() -> None:
    """Start (or re-start) the hot-folder watchdog observer."""
    global _observer
    if not config.ENABLE_HOT_FOLDER_WATCH:
        return
    if _observer is not None:
        _observer.stop()
        _observer.join(timeout=2)
    handler = _HotFolderHandler()
    _observer = Observer()
    _observer.schedule(handler, str(config.HOT_FOLDER), recursive=False)
    _observer.start()
    logger.info(f"[hot-watch] started on {config.HOT_FOLDER}")


async def _process_hot_queue() -> None:
    """Background task: poll _HOT_QUEUE and dispatch to _run_blocking."""
    while True:
        try:
            action, stem, path = await asyncio.wait_for(_HOT_QUEUE.get(), timeout=1.0)
        except asyncio.TimeoutError:
            continue
        try:
            if action == "run":
                logger.info(f"[hot-watch] new file → run_full_pipeline({stem})")
                _chan = (bot.get_channel(config.VERBOSE_PROGRESS_CHANNEL_ID)
                         if config.VERBOSE_PROGRESS_CHANNEL_ID else None)
                await _run_with_board(None, _chan, run_full_pipeline, path)
            else:  # reprocess
                logger.info(f"[hot-watch] updated file → reprocess({stem})")
                import ingest as _ingest
                # Re-run all downstream stages for the new image (agent_a onward)
                await _run_blocking(
                    None, _ingest.reprocess, stem,
                    stages=[],
                )
        except Exception as e:
            logger.exception(f"[hot-watch] error processing {stem}: {e}")



async def _atr_watch_loop() -> None:
    """Poll the training server and announce what changed (#418).

    The deciding is in ``atr_watch.decide``, which is pure and tested offline;
    this is the part that cannot be — a socket, a clock and a channel.

    The state is saved **after** the messages are away, so a crash in between
    repeats an announcement rather than losing one. A repeat is noise; a loss is
    the eleven-hour failure nobody heard about, which is the thing this exists
    to prevent.
    """
    import atr_status
    import atr_watch

    channel = bot.get_channel(config.ATR_WATCH_CHANNEL_ID)
    if channel is None:
        logger.warning("[atr-watch] channel {} not visible to the bot — not started",
                       config.ATR_WATCH_CHANNEL_ID)
        return
    state = atr_watch.load_state(config.ATR_WATCH_STATE)
    logger.info("[atr-watch] every {:.0f}s into #{} (mention={}, seeded={})",
                config.ATR_WATCH_INTERVAL_S, config.ATR_WATCH_CHANNEL_ID,
                bool(config.ATR_WATCH_MENTION), state.seeded)

    while True:
        try:
            jobs_payload = await atr_status.jobs()
            gpu_payload = await atr_status.gpu()
        except (atr_status.AtrStatusError, Exception) as exc:  # noqa: BLE001
            # A blip is expected — the gateway is restarted for every deploy of
            # the serving stack — so this is logged and not announced. A *held*
            # outage is different: on 2026-09-10 the box left the network with a
            # 33-hour run on it, and the first draft of this loop would never have
            # said so. note_unreachable draws that line at half an hour.
            logger.info("[atr-watch] gateway unreachable: {}", exc)
            try:
                notice, state = atr_watch.note_unreachable(state, time.time())
                if notice is not None:
                    await channel.send(notice.render(config.ATR_WATCH_MENTION)[:1900])
                atr_watch.save_state(config.ATR_WATCH_STATE, state)
            except Exception as inner:  # noqa: BLE001
                logger.warning("[atr-watch] outage notice failed: {}", inner)
            await asyncio.sleep(config.ATR_WATCH_INTERVAL_S)
            continue

        try:
            back, state = atr_watch.note_reachable(state, time.time())
            if back is not None:
                await channel.send(back.render(config.ATR_WATCH_MENTION)[:1900])
            announcements, state = atr_watch.decide(state, jobs_payload, gpu_payload)
            for item in announcements:
                await channel.send(item.render(config.ATR_WATCH_MENTION)[:1900])
            atr_watch.save_state(config.ATR_WATCH_STATE, state)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[atr-watch] announcing failed: {}", exc)

        await asyncio.sleep(config.ATR_WATCH_INTERVAL_S)


async def _credential_watch_loop() -> None:
    """Poll the mailbox credentials and announce when they break (#589).

    The deciding is in ``credential_watch.decide``, which is pure and tested
    offline; this is the part that cannot be — a socket, a clock and a channel.

    The state is saved **after** the message is away, so a crash in between
    repeats an announcement rather than losing one. The same trade as
    ``_atr_watch_loop``, for the same reason: a repeat is noise, and a loss is
    the two hours of 2026-10-09.
    """
    import credential_watch

    channel = bot.get_channel(config.CREDENTIAL_WATCH_CHANNEL_ID)
    if channel is None:
        logger.warning("[credwatch] channel {} not visible to the bot — not started",
                       config.CREDENTIAL_WATCH_CHANNEL_ID)
        return
    state = credential_watch.load_state()
    logger.info("[credwatch] every {:.0f}s into #{} (blocked={!r})",
                config.CREDENTIAL_WATCH_INTERVAL_S,
                config.CREDENTIAL_WATCH_CHANNEL_ID, state.blocked)

    while True:
        try:
            import ingest_mailbox
            # No target folder: this watches the credentials, and a folder that
            # was renamed is not a credential problem. `/pull` finds that out
            # when somebody actually pulls.
            #
            # Through `ingest_mailbox`, so the watcher watches the way actually
            # in use (#592). Watching the account path while the ingest reads a
            # share would announce a credential nothing uses and stay silent
            # about the one that broke — a watcher worse than none.
            box = ingest_mailbox.which()
            probe = await asyncio.to_thread(ingest_mailbox.preflight, None)
            notice, state = credential_watch.decide(state, probe, time.time(),
                                                    label=f"Briefkasten ({box.label})")
            if notice is not None:
                await channel.send(str(notice)[:1900])
            credential_watch.save_state(state)
        except Exception as exc:  # noqa: BLE001
            # The watcher may never be the reason the bot stops working.
            logger.warning("[credwatch] poll failed: {}", exc)
        await asyncio.sleep(config.CREDENTIAL_WATCH_INTERVAL_S)


async def _train_board(run, content: str):
    """Edit this run's one message, or post a new one if it is gone.

    Returns the run, with a new ``message_id`` when the board had to be
    re-posted. A deleted message may not end a watch: the run keeps going on the
    training box either way, and losing the board is exactly the failure this
    watcher exists to prevent.
    """
    import train_watch

    channel = bot.get_channel(int(run.channel_id))
    if channel is None:
        logger.warning("[trainwatch] channel {} not visible — {} unwatched this "
                       "poll", run.channel_id, run.job_id)
        return run
    try:
        message = await channel.fetch_message(int(run.message_id))
        await message.edit(content=content)
        return run
    except Exception as exc:  # noqa: BLE001 — deleted, or never ours
        logger.info("[trainwatch] {}: board gone ({}), reposting", run.job_id, exc)
        sent = await channel.send(content)
        return train_watch.rebind(run, str(sent.id))


async def _train_watch_loop() -> None:
    """Keep every watched training run's board current (#363).

    The deciding is in ``train_watch``, which is pure and tested offline; this is
    the part that cannot be — a socket, a clock and a message.

    Started unconditionally, unlike the other two watchers, and with no channel
    of its own: every run carries the channel it was started in, so there is
    nothing to configure and nothing to get wrong. With an empty registry this
    is a sleep.

    The registry is saved **after** the messages are away, so a crash in between
    repeats an edit rather than losing a terminal report. One run's failure never
    ends the loop: the gateway is restarted for every deploy of the serving
    stack, and a watcher that dies on that is a watcher that is not running when
    it matters.
    """
    import atr_status
    import train_watch
    from agent_a.training_client import TrainJob

    logger.info("[trainwatch] every {:.0f}s, {} run(s) in the registry",
                config.TRAIN_WATCH_INTERVAL_S, len(train_watch.load()))

    while True:
        try:
            runs = train_watch.load()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[trainwatch] registry unreadable: {}", exc)
            runs = []

        for run in runs:
            try:
                await _train_watch_one(run, atr_status, train_watch, TrainJob)
            except Exception as exc:  # noqa: BLE001 — never the end of the loop
                logger.warning("[trainwatch] {}: {}", run.job_id, exc)

        await asyncio.sleep(config.TRAIN_WATCH_INTERVAL_S)


async def _train_watch_one(run, atr_status, train_watch, TrainJob) -> None:
    """One poll for one run. Writes the registry entry it ends with."""
    now = time.time()
    try:
        payload = await atr_status.job(run.job_id)
    except atr_status.AtrStatusError as exc:
        # A 404 and a silent gateway are opposite facts: the trainer answering
        # "no such job" is an answer, and the run can be given up on after a
        # grace; no answer at all means keep it and ask again (#363).
        if getattr(exc, "status_code", None) == 404:
            notice, run, give_up = train_watch.note_missing(run, now)
            if notice:
                await _train_say(run, notice)
            if give_up:
                train_watch.drop(run.job_id)
                return
        else:
            notice, run = train_watch.note_unreachable(run, now)
            if notice:
                await _train_say(run, notice)
        train_watch.register(run)
        return

    back, run = train_watch.note_reachable(run, now)
    if back:
        await _train_say(run, back)

    job = TrainJob.from_dict(payload or {})
    update, fresh = train_watch.decide(run, job, now=now)
    if update.changed:
        posted = await _train_board(run, update.board)
        fresh = train_watch.rebind(fresh, posted.message_id)
    if update.stages_new:
        logger.info("[trainwatch] {}: {}", run.job_id,
                    " → ".join(update.stages_new))
    if update.notice:
        await _train_say(fresh, update.notice, urgent=update.urgent)
    if update.terminal:
        # A finished run's report goes to the outputs repo (T5, #638) — only a
        # completed one, automatically: a catalogue entry about a failed run is
        # a decision, not a side effect, and `/train_publish` makes it by hand.
        if fresh.last_status == "completed":
            posted = await _publish_training(fresh.job_id)
            if posted:
                await _train_say(fresh, f"📄 Bericht publiziert: {posted}")
        # Dropped only after the report is away: an entry re-polled once is
        # noise, a result never posted is the thing this watches for.
        train_watch.drop(fresh.job_id)
        logger.info("[trainwatch] {} is {} — no longer watched",
                    fresh.job_id, fresh.last_status)
        return
    train_watch.register(fresh)


async def _train_say(run, text: str, *, urgent: bool = False) -> None:
    """Post a message of its own into the run's channel. Never raises."""
    try:
        channel = bot.get_channel(int(run.channel_id))
        if channel is None:
            logger.warning("[trainwatch] channel {} not visible — not said: {}",
                           run.channel_id, text[:80])
            return
        mention = config.ATR_WATCH_MENTION if urgent else ""
        await channel.send((f"{mention} {text}" if mention else text)[:1900])
    except Exception as exc:  # noqa: BLE001
        logger.warning("[trainwatch] could not post for {}: {}", run.job_id, exc)


# ── Commands ─────────────────────────────────────────────────────────────────

@bot.slash_command(name="status", description="Overall pipeline status")
async def status(ctx):
    await ctx.defer()
    from reporter import generate_report
    report = generate_report()
    await ctx.followup.send(report)


@bot.slash_command(
    name="search",
    description="Federated person search across the Knowledge Hub (HLS/HBLS/KF/EOS)",
)
async def search_cmd(ctx, query: Option(str, "Name/Person to search", required=True)):
    # Read-only federated query; the MCP calls are async I/O so we await directly.
    await ctx.defer()
    try:
        from agents import search_agent
        resp = await search_agent.search(query, limit=20)
        await ctx.followup.send(search_agent.format_response(resp))
    except Exception as e:
        await _report_error(ctx, e)


@bot.slash_command(
    name="entity",
    description="Look up an entity in the local index (documents, authority links)",
)
async def entity_cmd(ctx, name: Option(str, "Entity name to look up", required=True)):
    # Thin shell over entity_index (#33/#224): (re)build from data/outputs, look up.
    await ctx.defer()
    try:
        import entity_index
        index = _get_entity_index()              # SEC-11 (#582): cached, not rebuilt per call
        entry = entity_index.lookup(index, name)
        if entry is None:
            suggestions = entity_index.suggest(index, name)
            if suggestions:
                hint = ", ".join(f"`{s}`" for s in suggestions)
                await ctx.followup.send(f"Keine Entität «{name}» gefunden. Meinten Sie: {hint}?")
            else:
                await ctx.followup.send(f"Keine Entität «{name}» gefunden.")
            return
        site_base = entity_index.pages_site_base() if config.ENABLE_GITHUB_PUBLISH else None
        await ctx.followup.send(entity_index.format_entity(entry, site_base=site_base))
    except Exception as e:
        await _report_error(ctx, e)


@bot.slash_command(
    name="route",
    description="Show the Gate-1 routing card for a document (correct metadata, re-route HTR)",
)
@require_role
async def route_cmd(ctx, doc_id: Option(str, "Document id", required=True)):
    await ctx.defer()
    try:
        from utils import document_id
        bad = document_id.slug_violation(doc_id)
        if bad:
            await ctx.followup.send(
                f"❌ Ungültige Dokument-ID `{doc_id}` — {bad}.")
            return
        import routing_card
        import persistent_views
        import ingest
        from runstate import RunState
        state = RunState.load_or_new(doc_id)
        runners = ingest.build_stage_runners(state) if config.AUTO_RESUME_AFTER_GATE else None
        view = routing_card.build_view(state, runners=runners)
        msg = await ctx.followup.send(routing_card.render_card(state), view=view)
        # Persist the message id so the view survives a bot restart (#150).
        if msg is not None:
            persistent_views.store_message_id(state, "gate1", msg.id)
    except Exception as e:
        # SEC-10 (#581): a load error's text can carry the start of the file it
        # failed on — a run-state read oracle if posted. Log the detail, tell the
        # channel nothing but that it failed. (Traversal is already blocked up
        # front by the slug check / SEC-2.)
        logger.exception("[route] {}: {}", doc_id, e)
        await ctx.followup.send("❌ Konnte die Routing-Karte nicht laden — Details siehe Log.")


@bot.slash_command(
    name="votes",
    description="Show the Gate-2 voting card for a doc whose engines disagreed (no-merge)",
)
@require_role
async def votes_cmd(ctx, doc_id: Option(str, "Document id", required=True)):
    """Posts the Gate-2 voting card for a document that went through a no-merge
    decision (#300/#313). At high engine disagreement the pipeline selects by
    model-MATCH score — a prior on fit-to-source, not output quality (on BAT_664
    the 0.20-scored engine read better than the 0.80 one) — so the reading is a
    human call. #313's recording half stored the candidates as ``paths``; this
    surfaces them for a vote. A vote overrides the auto-pick through the existing
    voting → apply_path_choice path, and the message id is persisted so the buttons
    survive a bot restart (#150).

    Pull-based on purpose: the headless grouped pipeline runs in a worker thread,
    and posting an interactive button view from off-loop is the risky path. The
    historian sees the no-merge on the live board (#289) and runs this.
    """
    await ctx.defer()
    try:
        import path_compare
        import persistent_views
        import ingest
        from runstate import RunState
        # Three distinct states, and they must not be conflated (#351). load_or_new
        # invents an empty state for any string, so an unknown doc_id used to be
        # reported as "die Engines waren sich einig" — a positive claim about a run
        # that never happened, which sends the historian looking in the wrong place.
        if not RunState.exists(doc_id):
            hint = ""
            near = RunState.suggest_doc_ids(doc_id)
            if near:
                hint = "\nMeintest du: " + ", ".join(f"`{n}`" for n in near) + "?"
            await ctx.followup.send(
                f"❓ Kein Lauf mit der ID `{doc_id}` gefunden.{hint}")
            return
        state = RunState.load_or_new(doc_id)
        paths = state.artifacts.get("paths") or {}
        if len([t for t in paths.values() if (t or "").strip()]) < 2:
            await ctx.followup.send(
                f"Keine Abstimmung für `{doc_id}` — die Engines waren sich einig "
                f"(oder der Lauf lief ohne No-Merge-Entscheidung durch)."
            )
            return
        runners = ingest.build_stage_runners(state) if config.AUTO_RESUME_AFTER_GATE else None
        view = path_compare.build_view(state, paths, runners=runners)
        msg = await ctx.followup.send(path_compare.render_vote_card(state, paths), view=view)
        if msg is not None:
            persistent_views.store_message_id(state, "gate2", msg.id)
    except Exception as e:
        # SEC-10 (#581): see /route — never post a raw load error into the channel.
        logger.exception("[votes] {}: {}", doc_id, e)
        await ctx.followup.send("❌ Konnte die Abstimmungskarte nicht laden — Details siehe Log.")


@bot.slash_command(
    name="votes_queue",
    description="Offene Gate-2-Abstimmungen, nach Informationsgehalt sortiert")
@require_role
async def votes_queue_cmd(
    ctx,
    anzahl: Option(int, "Wie viele Seiten zeigen (Standard 10)", required=False),
):
    """Which pending Gate-2 pages are worth a vote (#398).

    Read-only over the run states, the preference log and the vote log — no new
    storage. The ranking and its explanation live in `votes_queue`, which renders
    a list of messages, so the command is a loop over sends and the output is
    testable without a Discord client (as with `/find` and `atr_status`).

    Each entry names `/votes <doc_id>` rather than a jump link: the gate card's
    message id is on the run state, but its channel and guild are not, and a
    fabricated link would look like a working one.
    """
    import votes_queue

    await ctx.defer(ephemeral=True)
    queue = votes_queue.build_queue(int(anzahl or votes_queue.TOP_N))
    for message in votes_queue.format_queue(queue):
        await ctx.followup.send(message, ephemeral=True)


@bot.slash_command(
    name="campaign",
    description="Stimm-Kampagne auf einem Bestand starten (Budget in Karten)")
@admin_only
async def campaign_cmd(
    ctx,
    bestand: Option(str, "doc_id-Präfix, z. B. BAT_664 — leer = ganzes Korpus",
                    required=False),
    budget: Option(int, "Wie viele Karten posten (Standard 10)", required=False),
):
    """A bounded vote campaign on one holding (#399).

    Admin-gated because it posts up to `MAX_BUDGET` cards and opens a thread.
    Every Discord touch is handed to `campaign.post_cards` as a seam, so the
    budget, the spacing and the bookkeeping are the same code the offline tests
    exercise.

    The plan is shown before anything is posted: a budget in *cards* can be many
    more decisions, because one Gate-2 card carries every page of its document.
    """
    import campaign as camp
    import ingest
    import path_compare
    import persistent_views

    await ctx.defer()
    the_plan = camp.plan(bestand or "", budget or camp.DEFAULT_BUDGET)
    for message in camp.format_plan(the_plan):
        await ctx.followup.send(message)
    if not the_plan.cards:
        return

    async def _open_thread(name):
        return await ctx.channel.create_thread(
            name=f"Abstimmung {bestand or 'Korpus'} · {name}"[:100],
            type=discord.ChannelType.public_thread)

    async def _post(thread, state, paths, text):
        runners = (ingest.build_stage_runners(state)
                   if config.AUTO_RESUME_AFTER_GATE else None)
        view = path_compare.build_view(state, paths, runners=runners)
        target = thread or ctx.followup
        msg = await target.send(text, view=view)
        if msg is not None:
            # Persisted so the buttons survive a bot restart (#150) — a campaign
            # is answered over hours, which is longer than a bot uptime.
            persistent_views.store_message_id(state, "gate2", msg.id)

    started = await camp.post_cards(
        the_plan, post=_post, open_thread=_open_thread,
        started_by=str(getattr(getattr(ctx, "author", None), "id", "") or ""),
        channel_id=int(getattr(getattr(ctx, "channel", None), "id", 0) or 0) or None)
    await ctx.followup.send(
        f"🎯 Kampagne `{started.campaign_id}` läuft — Bericht mit "
        f"`/campaign_status`.")


@bot.slash_command(
    name="campaign_status",
    description="Abdeckungsbericht einer Stimm-Kampagne")
@require_role
async def campaign_status_cmd(
    ctx,
    bestand: Option(str, "Bestand der Kampagne (leer = neueste)", required=False),
    beenden: Option(bool, "Kampagne abschliessen und Zahlen einfrieren",
                    required=False),
):
    """The campaign's coverage report (#399).

    Completion is derived from the preference log through G1's `decided_pages`,
    never from a counter this command keeps — a second source of truth about
    whether a page was voted would drift the first time a card was answered
    outside the thread.
    """
    import campaign as camp

    await ctx.defer(ephemeral=True)
    found = camp.latest(bestand or None)
    if found is None:
        await ctx.followup.send(
            "Keine Kampagne gefunden — `/campaign <bestand>` startet eine.",
            ephemeral=True)
        return
    if beenden:
        camp.end(found)
    prog = camp.progress(found)
    for message in camp.format_report(found, prog):
        await ctx.followup.send(message, ephemeral=True)


@bot.slash_command(
    name="votes_stats",
    description="Was die Gate-2-Stimmen bisher gemessen haben")
@require_role
async def votes_stats_cmd(
    ctx,
    bereich: Option(str, "Welcher Report", required=False,
                    choices=["abdeckung", "auswahl", "stärke", "routing",
                             "alles"]),
):
    """The vote-derived measurements, on demand (#369).

    All four reports existed — #154's routing stats, #333's coverage, #334's
    selection agreement, #335's engine strength — and no command surfaced any of
    them; only `/agent_e` posted the routing embed as a side effect of running a
    whole meta report. #369's decision ("not on the card, but available to
    whoever deliberately asks") needs the second half to exist, which is this.

    `stärke` is the one report that must never be pushed: showing which engine
    leads before the next vote would make #334 and #335 measure the display
    rather than the historian.
    """
    import routing_report

    await ctx.defer(ephemeral=True)
    want = (bereich or "alles").lower()
    reports = {
        "abdeckung": routing_report.format_coverage_stats,
        "auswahl": routing_report.format_selection_stats,
        "stärke": routing_report.format_strength_stats,
        "routing": routing_report.format_routing_stats,
    }
    chosen = list(reports) if want == "alles" else [want]
    # #952: the strength report resolves every model form to its canonical
    # local id. The live overlay reads the gateway's current /models, so a
    # model the gateway renamed after its Zenodo record stops fragmenting its
    # strength; a gateway that cannot be asked falls back to the static
    # registry, which is exactly what the selection path always used.
    strength_identities = None
    if "stärke" in chosen:
        from agent_a.preference_identity import live_table
        try:
            strength_identities = live_table()
        except Exception:  # noqa: BLE001 — the static registry is the fallback
            strength_identities = None
    for name in chosen:
        render = reports.get(name)
        if render is None:
            await ctx.followup.send(f"❓ Unbekannter Bereich `{name}`.",
                                    ephemeral=True)
            continue
        try:
            text = (render(identities=strength_identities)
                    if name == "stärke" else render())
        except Exception as e:                      # noqa: BLE001
            text = f"❌ `{name}` nicht verfügbar: {e}"
        # Discord caps a message at 2000 chars and these reports grow with the
        # bucket count, so a long one is split rather than silently truncated by
        # the API.
        for chunk in _chunks(text):
            await ctx.followup.send(chunk, ephemeral=True)


def _chunks(text: str, limit: int = 1900) -> list[str]:
    """Split on line boundaries so a report never loses its tail to Discord's
    2000-char cap. A single over-long line is cut, because the alternative is
    sending nothing."""
    out: list[str] = []
    current = ""
    for line in (text or "").splitlines() or [""]:
        line = line if len(line) <= limit else line[:limit - 1] + "…"
        if len(current) + len(line) + 1 > limit:
            out.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    out.append(current)
    return [c for c in out if c.strip()] or [""]


@bot.slash_command(
    name="reprocess",
    description="Re-process a document after correcting criteria or stages",
)
@require_role
async def reprocess_cmd(
    ctx,
    doc_id: Option(str, "Document id to reprocess", required=True),
    changes: Option(
        str,
        "field:value pairs or stage names (e.g. century:14 agent_a)",
        required=False,
        default="",
    ),
):
    """Reprocess a document: field:value pairs invalidate criteria; bare names force stage dirty."""
    await ctx.defer()
    from utils import document_id
    bad = document_id.slug_violation(doc_id)
    if bad:
        await ctx.followup.send(f"❌ Ungültige Dokument-ID `{doc_id}` — {bad}.")
        return
    from runstate import _INVALIDATION
    fields: list[str] = []
    stages: list[str] = []
    bad: list[str] = []
    STAGES = ("model_select", "kraken", "vlm", "reconcile",
              "agent_a", "agent_b", "agent_c", "agent_d", "agent_e")
    for token in (changes or "").strip().split():
        if not token:
            continue
        if ":" in token:
            field, _sep, _val = token.partition(":")
            if field in _INVALIDATION:
                fields.append(field)
            else:
                bad.append(token)
        else:
            if token in STAGES:
                stages.append(token)
            else:
                bad.append(token)
    if bad:
        await ctx.followup.send(
            f"❌ Unbekannte Felder/Stages: {', '.join(bad)}\n"
            f"Gültige Felder: {sorted(_INVALIDATION)}\n"
            f"Gültige Stages: {STAGES}"
        )
        return
    if not fields and not stages:
        await ctx.followup.send(
            "⚠️ Nichts zu tun — gib field:value Paare oder Stage-Namen an.\n"
            "Beispiele: `century:14 script:miniscule` · `agent_a` · `century:14 agent_b`"
        )
        return
    try:
        import ingest as _ingest
        result = await _run_blocking(ctx, _ingest.reprocess, doc_id,
                                     fields=fields or None,
                                     stages=stages or None)
        if result is None:
            return
        ran = result.get("ran", [])
        skipped = result.get("skipped", [])
        errors = result.get("errors", [])
        parts = []
        if ran:
            parts.append(f"✅ Gelaufen: {', '.join(ran)}")
        if skipped:
            parts.append(f"⏭️ Übersprungen: {', '.join(skipped)}")
        if errors:
            parts.append(f"❌ Fehler: {', '.join(errors)}")
        await ctx.followup.send("\n".join(parts) or "✅ Nichts zu tun.")
    except Exception as e:
        await _report_error(ctx, e)


@bot.slash_command(name="run", description="Run the full A→B→C pipeline on a file")
@require_role
async def run_pipeline(
    ctx,
    filename: Option(str, "Filename in data/hot_folder/", required=True),
):
    await ctx.defer()
    fp = (config.HOT_FOLDER / filename).resolve()
    if not fp.is_relative_to(config.HOT_FOLDER.resolve()):
        await ctx.followup.send(f"❌ Ungültiger Pfad: {filename} — Zugriff ausserhalb des erlaubten Ordners.")
        return
    if not fp.exists():
        await ctx.followup.send(f"❌ File not found: {filename}")
        return
    try:
        result = await _run_with_board(ctx, ctx.channel, run_full_pipeline, fp)
        if result is None:
            return
        doc_id = result.get("doc_id", Path(filename).stem)
        msg = (
            f"✅ Pipeline fertig für `{filename}`\n"
            f"Doc-ID: `{doc_id}`\n"
            f"QA-Score: {result.get('a_meta', {}).get('qa_score', '?')}\n"
            f"Entitäten: {len(result.get('entities', {}).get('entities', []))}\n"
            f"Errors: {len(result.get('errors', []))}\n"
            f"→ Gate 1: `/route {doc_id}`"
        )
        await ctx.followup.send(msg)
    except Exception as e:
        logger.exception("Pipeline error")
        await _report_error(ctx, e)


@bot.slash_command(name="run_agent_a", description="Run Agent A (HTR) only")
@require_role
async def run_agent_a_cmd(
    ctx,
    filename: Option(str, "Filename in data/hot_folder/", required=True),
):
    await ctx.defer()
    fp = (config.HOT_FOLDER / filename).resolve()
    if not fp.is_relative_to(config.HOT_FOLDER.resolve()):
        await ctx.followup.send(f"❌ Ungültiger Pfad: {filename} — Zugriff ausserhalb des erlaubten Ordners.")
        return
    if not fp.exists():
        await ctx.followup.send(f"❌ File not found: {filename}")
        return
    try:
        result = await _run_blocking(ctx, run_agent_a, fp)
        if result is None:
            return
        await ctx.followup.send(
            f"✅ Agent A fertig\n"
            f"QA: {result.get('qa_score', 0):.2f} \n"
            f"File: {result.get('path','')}"
        )
    except Exception as e:
        await _report_error(ctx, e)


@bot.slash_command(name="hotfolder", description="Process all files in the hot folder")
@require_role
async def hotfolder(ctx):
    await ctx.defer()
    if await _cooldown_block(ctx, "hotfolder"):      # SEC-11 (#582)
        return
    try:
        results = await _run_blocking(ctx, run_hot_folder)
        if results is None:
            return
        ok = [r for r in results if "error" not in r]
        errs = [r for r in results if "error" in r]
        msg = f"✅ Verarbeitet: {len(ok)} Dateien"
        if errs:
            msg += f"\n❌ Fehler: {len(errs)}"
        await ctx.followup.send(msg)
    except Exception as e:
        await _report_error(ctx, e)


@bot.slash_command(
    name="env_reload",
    description="Admin: .env-Dateien neu lesen, ohne Neustart — und gleich prüfen")
@admin_only
async def env_reload_cmd(ctx):
    """Re-read the `.env` files and show whether it worked (#589).

    `config.py` reads them at import, so a corrected password did not reach a
    running bot — the restart was half the fix on 2026-10-09. This does the
    other half and then runs the preflight, so success is *shown* rather than
    claimed: a reload that reports success and changed nothing is the defect
    this command exists to avoid, and `config.reload_env` documents the
    measurement that makes it possible at all.

    Key **names** only, never values: this posts into a channel.
    """
    from utils import switchdrive
    import webdav_probe

    await ctx.defer(ephemeral=True)
    result = await _run_blocking(ctx, config.reload_env)
    if result is None:
        return
    lines = ["🔄 **`.env` neu gelesen**"]
    lines.append(f"Geändert: {', '.join(f'`{k}`' for k in result['changed'])}"
                 if result["changed"] else "Geändert: nichts")
    if result["unchanged"]:
        lines.append(f"Unverändert: {len(result['unchanged'])} Key(s)")
    if result["from_environment"]:
        lines.append(
            "_Aus der Prozess-Umgebung und daher **nicht** von hier aus "
            "änderbar: " + ", ".join(f"`{k}`" for k in result["from_environment"])
            + " — dort gewinnt die Umgebung über jede `.env`-Datei (#106)._")
    await ctx.followup.send("\n".join(lines), ephemeral=True)

    found = await _run_blocking(ctx, switchdrive.preflight, None)
    if found is None:
        return
    for message in webdav_probe.format_probe(found):
        await ctx.followup.send(message, ephemeral=True)


@bot.slash_command(
    name="pull_preflight",
    description="Briefkasten getrennt prüfen: Konfiguration, Host, Zugangsdaten, Pfad")
@require_role
async def pull_preflight_cmd(
    ctx,
    folder: Option(str, "Ordner, z. B. missiven (leer = nur bis zur Wurzel)",
                   required=False, default=None),
):
    """Which of the four layers is actually broken (#563).

    Read-only; downloads nothing. The auth layer asks about the WebDAV **root**,
    not the target folder, because a PROPFIND on the target answers 401 before
    it looks at the path — so a dead app password and a missing folder used to
    arrive as the same sentence.
    """
    import ingest_mailbox

    await ctx.defer(ephemeral=True)
    found = await _run_blocking(ctx, ingest_mailbox.preflight, folder)
    if found is None:
        return
    import webdav_probe
    for message in webdav_probe.format_probe(found):
        await ctx.followup.send(message, ephemeral=True)
    # Which way, every time. Without it the next 401 is the same puzzle #563 was
    # filed for — a message about a credential nobody can tell is the one in use.
    await ctx.followup.send(ingest_mailbox.describe(), ephemeral=True)


@bot.slash_command(name="pull", description="Einen Briefkasten-Ordner holen und verarbeiten")
@require_role
async def pull_cmd(
    ctx,
    folder: Option(str, "Ordner im Briefkasten (relativ zu dessen Wurzel)", required=False, default=None),
    recursive: Option(bool, "Descend into subfolders", required=False, default=False),
):
    await ctx.defer()
    import ingest_mailbox
    box = ingest_mailbox.which()
    if not box.configured:
        await ctx.followup.send(box.line())
        return
    remote = folder or config.SWITCHDRIVE_REMOTE_DIR
    # Skip already-processed folders (unless re-processing is explicitly requested via
    # /pull_folder). This matches pull_folder_cmd dedup behaviour.
    already = ingest_mailbox.load_processed()
    if remote in already:
        await ctx.followup.send(ingest_mailbox.answer(box,
            f"⏭️ `{remote}` already processed — use /pull_folder with "
            f"`reprocess:=true` to re-pull it."))
        return
    try:
        files = await _run_blocking(ctx, ingest_mailbox.pull_folder, remote,
                                    config.HOT_FOLDER, recursive)
        if files is None:
            return
        if not files:
            await ctx.followup.send(ingest_mailbox.answer(box,
                f"📂 Keine Bilder/PDFs in `{remote}`."))
            return
        await ctx.followup.send(ingest_mailbox.answer(box,
            f"⬇️ {len(files)} Datei(en) aus `{remote}` geholt — wird verarbeitet…"))
        results = await _run_blocking(ctx, run_hot_folder)
        if results is None:
            return
        ok = [r for r in results if "error" not in r]
        errs = [r for r in results if "error" in r]
        msg = f"✅ Verarbeitet: {len(ok)} Dateien"
        if errs:
            msg += f"\n❌ Fehler: {len(errs)}"
        await ctx.followup.send(ingest_mailbox.answer(box, msg))
        # Mark as processed so subsequent /pull calls skip this folder (dedup).
        ingest_mailbox.mark_processed(remote)
    except Exception as e:
        logger.exception("pull error")
        # Translate the status into the thing to change (#563), for the way
        # actually used (#592). A bare `received 401 (Unauthorized)` sends the
        # reader looking at the network, the endpoint and the folder before the
        # credentials — that order cost an afternoon on 2026-10-09. Naming the
        # wrong credential is worse still: a share has no app passcode.
        _why = ingest_mailbox.explain(e, remote or "")
        await ctx.followup.send(ingest_mailbox.answer(box,
            f"❌ Error: {e}"
            + (f"\n\n{_why}\n_Details: `/pull_preflight`._" if _why else "")))


@bot.slash_command(
    name="pull_folder",
    description="Process each SwitchDrive subfolder as ONE multi-page document",
)
@require_role
async def pull_folder_cmd(
    ctx,
    folder: Option(str, "Elternordner im Briefkasten (Standard: Hot Folder)", required=False, default=None),
    reprocess: Option(bool, "Reprocess orders already done", required=False, default=False),
):
    await ctx.defer()
    import ingest
    import ingest_mailbox

    box = ingest_mailbox.which()
    if not box.configured:
        await ctx.followup.send(box.line())
        return

    parent = folder or config.SWITCHDRIVE_REMOTE_DIR

    try:
        # Ingestion logic lives in ingest.run_switchdrive_orders (#33) so any UI
        # is a thin shell; the bot only renders the result.
        res = await _run_blocking(ctx, ingest.run_switchdrive_orders, parent, reprocess)
        if res is None:
            return
        msg = (
            f"✅ Orders verarbeitet: {len(res['done'])}\n"
            f"⏭️ Übersprungen (bereits erledigt): {len(res['skipped'])}\n"
        )
        if res["empty"]:
            msg += f"📂 Leer (keine Bilder): {len(res['empty'])}\n"
        if res["errors"]:
            msg += f"❌ Fehler: {len(res['errors'])}\n"
        if res["done"]:
            msg += "\n• " + "\n• ".join(res["done"][:10])
        if res["errors"]:
            msg += "\n⚠️ " + "; ".join(res["errors"][:5])
        await ctx.followup.send(ingest_mailbox.answer(box, msg))
    except Exception as e:
        logger.exception("pull_folder error")
        # As in /pull: the thing to change (#563), for the way actually used
        # (#592) — naming an app passcode on the share path sends somebody to
        # rotate a credential this way does not have.
        _why = ingest_mailbox.explain(e, folder or "")
        await ctx.followup.send(ingest_mailbox.answer(box,
            f"❌ Error: {e}"
            + (f"\n\n{_why}\n_Details: `/pull_preflight`._" if _why else "")))


@bot.slash_command(name="agent_d", description="Run Agent D corpus analysis")
@require_role
async def agent_d_cmd(
    ctx,
    corpus_name: Option(str, "Corpus name", required=False, default="default"),
):
    await ctx.defer()
    if await _cooldown_block(ctx, "agent_d"):        # SEC-11 (#582)
        return
    try:
        from agents import corpus_analysis
        try:
            corpus_analysis.corpus_out_dir(corpus_name)
        except ValueError:
            await ctx.followup.send(f"❌ Ungültiger Korpusname `{corpus_name}`.")
            return
        result = await _run_blocking(ctx, run_agent_d, corpus_name)
        if result is None:
            return
        msg = (
            f"✅ Agent D fertig (`{corpus_name}`)\n"
            f"Dokumente: {result.get('doc_count', 0)}\n"
            f"Tokens: {result.get('stats', {}).get('total_tokens', 0)}"
        )
        if result.get("voyant_url"):
            # SEC-12 (#583): the corpus text was uploaded to Voyant and this link is
            # publicly shareable — say so where it is posted.
            msg += (f"\nVoyant: {result['voyant_url']}"
                    "\n⚠️ Dieser Link ist öffentlich teilbar — der Korpustext liegt auf Voyant.")
        await ctx.followup.send(msg)
    except Exception as e:
        await _report_error(ctx, e)


@bot.slash_command(name="agent_e", description="Run Agent E — meta report")
@require_role
async def agent_e_cmd(ctx):
    await ctx.defer()
    if await _cooldown_block(ctx, "agent_e"):        # SEC-11 (#582)
        return
    try:
        result = await _run_blocking(ctx, run_agent_e)
        if result is None:
            return
        msg = (
            f"✅ Agent E fertig\n"
            f"Dateien: {result.get('token_usage',{}).get('total_files',0)}\n"
            f"Geschätzte Tokens: {result.get('token_usage',{}).get('estimated_tokens',0):,}"
        )
        await ctx.followup.send(msg)
        # Also send routing stats if available (HITL-4b, #154)
        embed = routing_stats_embed()
        if embed is not None:
            await ctx.followup.send(embed=embed)
    except Exception as e:
        await _report_error(ctx, e)


@bot.slash_command(name="progress", description="Show phase progress")
async def progress(ctx):
    await ctx.defer()
    lines = ["**Phase Status**\n"]
    for phase in range(10):
        lines.append(f"Phase {phase}: {_job_status(phase)}")
    await ctx.followup.send("\n".join(lines))


# ── ATR training server (#414) ───────────────────────────────────────────────
#
# Read-only. The bot has the queue's view, the machines have theirs, and the
# two drift apart with nothing to surface the gap. Actions — cancelling a job,
# killing a process — are a separate decision with their own confirm flow.
#
# All four are ephemeral: they are operational chatter, and a channel that fills
# with them stops being read.

async def _atr(ctx, coro, formatter, *args):
    """Await one gateway call and post its formatted answer, or say why not."""
    import atr_status
    try:
        payload = await coro
    except atr_status.AtrStatusError as exc:
        # AtrStatusError messages are curated (SEC-6 validation, 401, and the
        # generic gateway messages from _get) — safe to show.
        await ctx.followup.send(f"❌ {exc}", ephemeral=True)
        return
    except Exception as exc:                        # pragma: no cover — defensive
        # SEC-14 (#585): an arbitrary exception is not safe to echo.
        await _report_error(ctx, exc, ephemeral=True)
        return
    await ctx.followup.send(formatter(payload, *args), ephemeral=True)


@bot.slash_command(
    name="find",
    description="Stellen im Korpus finden — nach Bedeutung, nicht nach Wortlaut")
@require_role
async def find_cmd(
    ctx,
    query: Option(str, "Wonach suchen? Natürliche Sprache.", required=True),
    typ: Option(str, "Entitätstyp", required=False,
                choices=["CARE_ACTOR", "CARE_ACTION", "SOCIAL_GROUP", "ROLE"]),
    bestand: Option(str, "Nur in diesem Bestand", required=False),
    seite: Option(int, "Seite der Trefferliste", required=False),
):
    """Semantic search over the passage index (#397).

    The work is in `passage_find`, which renders a list of messages — so the
    command is a loop over sends and the rendering is testable without a
    Discord client, as with `atr_status.format_gpu_views`.
    """
    import passage_find

    await ctx.defer(ephemeral=True)
    found = passage_find.find(query, entity_type=typ or None,
                              bestand=bestand or None,
                              page=int(seite or 1))
    for message in passage_find.format_found(found):
        await ctx.followup.send(message, ephemeral=True)


@bot.slash_command(
    name="ask",
    description="Eine Frage an den Korpus — jede Behauptung mit wörtlich geprüftem Beleg")
@require_role
async def ask_cmd(
    ctx,
    frage: Option(str, "Die Forschungsfrage", required=True),
    bestand: Option(str, "Nur in diesem Bestand", required=False),
    von: Option(int, "Zeitraum ab (Jahr)", required=False),
    bis: Option(int, "Zeitraum bis (Jahr)", required=False),
):
    """Agent F (#812): answer from evidence, then publish the answer page.

    Three things differ from the other commands, each for a reason:

    * **It runs in its own thread, not in the job queue.** Agent F reads and
      calls GPUStack for minutes; in the single FIFO it would hold up every
      pipeline run behind it, and it writes nothing a pipeline job reads.
    * **The answer goes to the channel, not to the interaction.** A follow-up
      only works for 15 minutes after the command; a question with two
      reflection rounds can take longer, and its answer would then be lost.
    * **Mentions are limited to the asker.** The question is echoed, and a
      question containing ``@everyone`` must not ping the server.
    """
    from agents import argument_agent as af

    await ctx.defer()
    await ctx.followup.send(
        "⏳ Frage angenommen. Agent F plant, sucht, prüft jedes Zitat wörtlich "
        "— das dauert einige Minuten; die Antwort kommt hier in den Kanal.")
    allowed = discord.AllowedMentions(everyone=False, roles=False,
                                      users=[ctx.author])
    try:
        done = await asyncio.to_thread(
            af.answer, frage, bestand=bestand or None, year_from=von or None,
            year_to=bis or None, publish=True)
    except Exception as exc:                       # noqa: BLE001 — SEC-14 (#585)
        logger.exception("[ask] {}", exc)
        await ctx.channel.send(
            f"{ctx.author.mention} ❌ Die Frage liess sich nicht beantworten "
            f"— Details siehe Log.", allowed_mentions=allowed)
        return
    for message in af.format_discord(done, mention=ctx.author.mention):
        await ctx.channel.send(message, allowed_mentions=allowed)


@bot.slash_command(name="atr_jobs", description="Training jobs on asteraix")
@require_role
async def atr_jobs_cmd(ctx):
    import atr_status
    await ctx.defer(ephemeral=True)
    # summary: this view shows status, stage and id, not the submitted request
    # object of every job (serving-atr-inference#107).
    await _atr(ctx, atr_status.jobs(summary=True), atr_status.format_jobs)


@bot.slash_command(name="atr_job", description="One training job in detail")
@require_role
async def atr_job_cmd(ctx, job_id: Option(str, "Job id", required=True)):
    import atr_status
    await ctx.defer(ephemeral=True)
    await _atr(ctx, atr_status.job(job_id), atr_status.format_job)


@bot.slash_command(
    name="atr_gpu",
    description="GPU memory on both ATR machines, and what holds it")
@require_role
async def atr_gpu_cmd(ctx):
    # Both machines since the 16.09. split (#439): idhefix serves, asteraix
    # trains. Each is asked on its own, so one that is down does not hide the
    # other — gpu_views() never raises, it files the failure under its section.
    import atr_status
    await ctx.defer(ephemeral=True)
    views = await atr_status.gpu_views()
    for message in atr_status.format_gpu_views(views):
        await ctx.followup.send(message, ephemeral=True)


@bot.slash_command(name="atr_progress", description="Tail of a training job's log")
@require_role
async def atr_progress_cmd(ctx, job_id: Option(str, "Job id", required=True)):
    import atr_status
    await ctx.defer(ephemeral=True)
    await _atr(ctx, atr_status.log(job_id), atr_status.format_log, job_id)


# ── Boot ─────────────────────────────────────────────────────────────────────

async def _rebind_pending_confirms() -> int:
    """Re-register the views of confirmations that are still valid (#614).

    Returns how many were bound. Two things it deliberately does:

    **An expired confirmation is corrected, not left standing.** Its button
    would still render, and a button that does nothing is worse than no button —
    that is #150's own argument for persistent views, from the other side.

    **A missing message does not stop the loop.** The message may have been
    deleted while the bot was down; that record is simply dropped. A bot that
    refuses to come up because a week-old confirmation is gone has turned a
    cosmetic problem into an outage.
    """
    import pending_confirm

    entries = pending_confirm.load()
    if not entries:
        return 0

    bound, kept = 0, []
    for entry in entries:
        if entry.expired():
            await _retire_confirm(entry, "abgelaufen")
            continue
        view = _view_for_confirm(entry)
        if view is None:
            logger.warning(f"[confirm] no view for kind {entry.kind!r} — dropped")
            continue
        try:
            bot.add_view(view, message_id=int(entry.message_id))
            bound += 1
            kept.append(entry)
        except Exception as e:  # noqa: BLE001 — one bad record may not cost the rest
            logger.warning(f"[confirm] {entry.kind}/{entry.token[:8]}: {e}")
    pending_confirm.save(kept)
    logger.info(f"[confirm] {bound} pending confirmation(s) rebound")
    return bound


def _view_for_confirm(entry):
    """The view class for a stored confirmation, or None for an unknown kind.

    ``None`` rather than a guess: a record written by a newer build names a flow
    this one does not have, and binding the wrong view to its message would put
    a working button on the wrong action.
    """
    if entry.kind == "update":
        return _ConfirmView(token=entry.token, requester=entry.requester,
                            target_sha=str(entry.data.get("target_sha", "?")))
    if entry.kind == "atr_restart":
        return _RestartView(token=entry.token, requester=entry.requester,
                            engine=str(entry.data.get("engine", "")))
    if entry.kind == "train_start":
        return _TrainStartView(token=entry.token, requester=entry.requester,
                               preset=str(entry.data.get("preset", "")),
                               model_id=str(entry.data.get("model_id", "")))
    if entry.kind == "train_cancel":
        return _TrainCancelView(token=entry.token, requester=entry.requester,
                                job_id=str(entry.data.get("job_id", "")))
    return None


async def _retire_confirm(entry, why: str) -> None:
    """Say the button is dead, where the button is. Never raises."""
    try:
        channel = bot.get_channel(int(entry.channel_id))
        if channel is None:
            return
        message = await channel.fetch_message(int(entry.message_id))
        await message.edit(content=f"{message.content}\n\n⚠️ Diese Anfrage ist "
                                   f"{why} — bitte den Befehl erneut aufrufen.",
                           view=None)
    except Exception as e:  # noqa: BLE001 — a deleted message is not an error here
        logger.info(f"[confirm] could not retire {entry.token[:8]}: {e}")


@bot.event
async def on_ready():
    logger.info(f"Logged in as {bot.user} (ID: {bot.user.id})")
    print(f"Bot ready as {bot.user}")
    # SEC-19 (#646): say once, where the operator is looking, how this process is
    # actually gated. Never the reason the bot fails to start.
    try:
        log_security_posture()
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[sec] posture report failed: {exc}")
    # Re-bind HITL gate views so clicks on pre-restart messages still work (#150).
    try:
        import persistent_views
        persistent_views.register_persistent_views(bot)
    except Exception as e:
        logger.warning(f"[persist] view registration failed: {e}")
    # #614: bind the confirmation buttons back, the way #150 does for the gate
    # cards. Without this a Confirm posted before a restart answers with
    # Discord's "This component is no longer valid", which names nothing — and
    # `/update` restarts the bot by design (#245), so this is the normal case for
    # that command rather than an edge one.
    try:
        await _rebind_pending_confirms()
    except Exception as e:  # noqa: BLE001 — never the reason the bot fails to start
        logger.warning(f"[confirm] rebinding failed: {e}")

    # P3-3: back-online confirmation after a self-restart
    try:
        import updater
        marker = updater.read_marker()
        if marker:
            chan = bot.get_channel(int(marker.channel_id))
            if chan:
                try:
                    msg = await chan.fetch_message(int(marker.message_id))
                    await msg.edit(
                        content=(
                            f"✅ Back online on `{marker.target_sha}` "
                            f"(updated by {marker.requester})"
                        )
                    )
                except Exception:
                    await chan.send(
                        f"✅ Back online on `{marker.target_sha}` "
                        f"(updated by {marker.requester})"
                    )
            updater.clear_marker()
            logger.info(f"[update] cleared back-online marker for {marker.requester}")
    except Exception as e:
        logger.warning(f"[update] on_ready marker check failed: {e}")

    # Start hot-folder watch + background queue processor (#227).
    try:
        _ensure_hot_watch()
        asyncio.create_task(_process_hot_queue())
    except Exception as e:
        logger.warning(f"[hot-watch] start failed: {e}")

    # Announce training outcomes and unexplained GPU memory (#418). Off unless a
    # channel was chosen; see ENABLE_ATR_WATCH.
    if config.ENABLE_ATR_WATCH:
        try:
            asyncio.create_task(_atr_watch_loop())
        except Exception as e:
            logger.warning(f"[atr-watch] start failed: {e}")

    # Keep the board of every watched training run current (#363). No flag and
    # no channel: a run that was registered was registered on purpose, and it
    # carries the channel it was started in. The reattach *is* this line — the
    # registry is on disk, so a run started before a restart keeps its board.
    try:
        asyncio.create_task(_train_watch_loop())
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[trainwatch] start failed: {e}")

    # Say when the mailbox credentials break, instead of letting somebody find
    # out through a failed pull (#589). Off unless a channel was chosen.
    if config.ENABLE_CREDENTIAL_WATCH:
        try:
            asyncio.create_task(_credential_watch_loop())
        except Exception as e:
            logger.warning(f"[credwatch] start failed: {e}")


# ── Update command (P3-3, #248) ───────────────────────────────────────────────

import hmac
import hashlib
import time as _time
from discord import ButtonStyle
from discord.ui import button as _button, View, Button

# Pending update confirmations live on disk, not in this dict (#614): the
# confirm button has to survive the restart that `/update` itself causes, and an
# in-memory record could not. `pending_confirm` holds them; `_UPDATE_TOKEN_TTL`
# stays as the name the rest of this file uses for the deadline.
_UPDATE_TOKEN_TTL = 300  # 5 minutes to confirm


def _make_token() -> str:
    """Short-lived HMAC token for update Confirm buttons."""
    secret = config.DISCORD_BOT_TOKEN.encode()
    ts = str(_time.time_ns())
    mac = hmac.new(secret, ts.encode(), hashlib.sha256).hexdigest()
    return mac[:16]


def _drop_pending(token: str) -> None:
    """Forget a confirmation. Never raises — this runs on the way to sys.exit()."""
    try:
        import pending_confirm
        pending_confirm.drop(token)
    except Exception as exc:                        # noqa: BLE001
        logger.warning(f"[update] could not clear pending {token[:8]}: {exc}")


async def _do_apply_update(
    token: str,
    channel_id: int,
    message_id: int,
    requester: str,
    target_sha: str,
) -> None:
    """Run apply_update off the event loop; called from the job queue.

    On success: edits the original message → "⏳ Restarting…", writes the
    marker, logs, then sys.exit(0) so systemd (P3-2) restarts the bot.
    On failure: edits to the rollback message, stays running.
    """
    import updater as _updater_mod
    import sys as _sys

    # Phase 1: pulling
    try:
        chan = bot.get_channel(channel_id)
        msg = await chan.fetch_message(message_id)
        await msg.edit(content="⏳ Pulling changes…")
    except Exception:
        pass

    result = _updater_mod.apply_update()

    if result.get("ok"):
        from_sha = result.get("from_sha", "?")
        to_sha = result.get("to_sha", "?")
        try:
            chan = bot.get_channel(channel_id)
            msg = await chan.fetch_message(message_id)
            await msg.edit(content=f"⏳ Restarting on `{to_sha}`…")
        except Exception:
            pass
        logger.info(f"[update] {requester}: {from_sha} → {to_sha}")
        _updater_mod.write_marker(
            str(channel_id), str(message_id), requester, to_sha
        )
        # Remove from pending BEFORE exit so on_ready doesn't double-post
        _drop_pending(token)
        _sys.exit(0)
    else:
        stage = result.get("stage", "unknown")
        error = result.get("error", "")
        pre_sha = result.get("pre_sha", "?")
        try:
            chan = bot.get_channel(channel_id)
            msg = await chan.fetch_message(message_id)
            await msg.edit(
                content=(
                    f"❌ Update failed at `{stage}` — rolled back to `{pre_sha}`\n"
                    f"Error: {error[:200]}"
                )
            )
        except Exception:
            pass
        logger.warning(f"[update] {requester}: failed at {stage}: {error[:200]}")
        _drop_pending(token)


class _ConfirmView(View):
    """Confirm / Cancel for a pending update."""

    def __init__(self, token: str, requester: str, target_sha: str, *,
                 timeout: None = None):
        # timeout=None makes this a **persistent** view (#614): py-cord keeps a
        # timed view only in the sending process's memory, and `/update` restarts
        # that process on purpose (#245). The deadline moved into the callback,
        # where it survives the restart it is supposed to outlast — see
        # `pending_confirm`.
        super().__init__(timeout=timeout)
        self.token = token
        self.requester = requester
        self.target_sha = target_sha

    async def interaction_check(self, interaction, /) -> bool:
        if str(interaction.user.id) != self.requester:
            await interaction.response.send_message(
                "⛔ Nur derjenige, der /update aufgerufen hat, kann bestätigen.",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(label="✅ Confirm", style=ButtonStyle.success, custom_id="update:confirm")
    async def confirm(self, button: Button, interaction: Interaction):
        await interaction.response.defer(thinking=True, ephemeral=False)
        # The deadline lives here now, not in the view's timeout (#614), so it
        # holds across the restart this command causes. Three answers, because
        # "expired" and "unknown" need different ones: wait-and-retry against
        # ask-again.
        import pending_confirm
        status, pending = pending_confirm.lookup(self.token)
        if status == pending_confirm.EXPIRED:
            await interaction.followup.send(
                f"⚠️ Diese Anfrage ist {pending.age_s() / 60:.0f} Minuten alt und "
                f"damit abgelaufen (Frist {pending_confirm.TTL_S / 60:.0f} min) — "
                f"bitte /update erneut aufrufen.",
                ephemeral=True,
            )
            pending_confirm.drop(self.token)
            return
        if status == pending_confirm.MISSING or pending is None:
            await interaction.followup.send(
                "⚠️ Zu diesem Knopf ist keine offene Anfrage mehr bekannt — "
                "bitte /update erneut aufrufen.",
                ephemeral=True,
            )
            return
        info = dict(pending.data, channel_id=pending.channel_id,
                    message_id=pending.message_id, requester=pending.requester)

        # Check queue busy
        if not _job_queue.empty():
            await interaction.followup.send(
                "⛔ Die Job-Warteschlange ist noch aktiv — ein Neustart würde "
                "einen laufenden /run unterbrechen. Bitte später erneut versuchen.",
                ephemeral=True,
            )
            return

        # Enqueue the update (run off event loop so it can sys.exit)
        await _job_queue.put((
            _do_apply_update,
            (
                self.token,
                int(info["channel_id"]),
                int(info["message_id"]),
                info["requester"],
                self.target_sha,
            ),
            {},
            bot.loop.create_future(),
        ))

    @discord.ui.button(label="✖ Cancel", style=ButtonStyle.secondary, custom_id="update:cancel")
    async def cancel(self, button: Button, interaction: Interaction):
        import pending_confirm
        _status, pending = pending_confirm.lookup(self.token)
        info = dict(pending.data) if pending else {}
        pending_confirm.drop(self.token)
        try:
            await interaction.response.edit_message(
                content=f"❌ Update abgebrochen — bleibe auf `{info.get('from_sha', '?')}`.",
                view=None,
            )
        except Exception:
            await interaction.response.edit_message(
                content="❌ Update abgebrochen.",
                view=None,
            )


@bot.slash_command(name="update",
                   description="Admin: report whether this process runs origin/main")
@deploy_admin_only
async def update_cmd(ctx):
    """Report the two commits. **Does not deploy** (#567).

    Pulling means writing the code this process is running, and the confinement
    S2 asks for cannot allow that — not even through `.git`, whose `hooks/` run
    as the service user. So this compares and stops: the deploy happens from
    outside, by somebody who already has write access to the checkout.
    """
    await ctx.defer()

    import updater

    status = await _run_blocking(ctx, updater.remote_status)
    dep = status.get("deployed") or {}
    deployed = (f"\n_Zuletzt deployt: `{str(dep.get('sha', '?'))[:12]}` am "
                f"{dep.get('deployed_at', '?')} von {dep.get('by', '?')}._" if dep else "")
    if not status.get("ok"):
        await ctx.followup.send(f"❌ Abfrage fehlgeschlagen: {status.get('error', '?')}"
                                f"\nDieser Prozess läuft `{status.get('current_sha') or '?'}`."
                                + deployed)
        return

    here, there = status["current_sha"], status["target_sha"]
    if status["relation"] == "same":
        await ctx.followup.send(f"✅ Läuft auf `origin/main` — `{here}`." + deployed)
        return

    await ctx.followup.send(
        f"📦 `origin/main` ist `{there}`, dieser Prozess läuft `{here}`.\n"
        f"Deployen von aussen: `git -C <checkout> pull --ff-only && "
        f"pip install -r requirements-dev.txt && sudo systemctl restart "
        f"agentic-historian`.\n"
        f"_Welcher der beiden Stände der ältere ist, lässt sich von hier nicht "
        f"sagen — dazu bräuchte es ein `git fetch`, und das schreibt (#567)._" + deployed)



# ── /mcp_propose (#229): probe an MCP source → reviewed PR (never hot-load) ────
_PENDING_PROPOSALS: dict = {}


class _McpProposeView(View):
    """Confirm → open a PR for a probed MCP source (the running federation is
    never touched; only a reviewable PR is created)."""

    def __init__(self, token: str, requester: str, *, timeout: None = None):
        # Persistent, for the reason in `_ConfirmView` (#614).
        super().__init__(timeout=timeout)
        self.token = token
        self.requester = requester

    async def interaction_check(self, interaction, /) -> bool:
        if str(interaction.user.id) != self.requester:
            await interaction.response.send_message(
                "⛔ Nur wer /mcp_propose aufgerufen hat, kann bestätigen.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="✅ PR erstellen", style=ButtonStyle.success,
                       custom_id="mcp_propose:confirm")
    async def confirm(self, button: Button, interaction: Interaction):
        await interaction.response.defer(thinking=True)
        info = _PENDING_PROPOSALS.pop(self.token, None)
        if info is None:
            await interaction.followup.send(
                "⚠️ Anfrage abgelaufen — /mcp_propose erneut aufrufen.", ephemeral=True)
            return
        import mcp_propose
        # PR creation is blocking HTTP → run off the event loop.
        result = await _run_blocking(None, mcp_propose.propose,
                                     info["name"], info["url"], info["report"])
        if result.get("ok"):
            await interaction.followup.send(
                f"✅ PR erstellt: {result['pr_url']}\nBitte reviewen, mergen und deployen.")
        else:
            await interaction.followup.send(result.get("error") or "❌ Vorschlag fehlgeschlagen.")

    @discord.ui.button(label="✖ Abbrechen", style=ButtonStyle.secondary,
                       custom_id="mcp_propose:cancel")
    async def cancel(self, button: Button, interaction: Interaction):
        _PENDING_PROPOSALS.pop(self.token, None)
        await interaction.response.edit_message(content="❌ Vorschlag abgebrochen.", view=None)


@bot.slash_command(
    name="mcp_propose",
    description="Probe an MCP source and open a PR to add it (reviewed, never hot-loaded)",
)
@require_role
async def mcp_propose_cmd(
    ctx,
    name: Option(str, "Short source key, e.g. 'ssrq'", required=True),
    url: Option(str, "MCP endpoint URL (https)", required=True),
):
    # Thin shell (#33): probe (async I/O), show the report, and only open the PR
    # on an explicit Confirm — never hot-load into the running federation.
    await ctx.defer()
    try:
        from utils import mcp_probe
        import mcp_propose
        # SEC-7 (#578): scheme + SSRF host check BEFORE the probe connects, so a
        # URL pointing at an internal/private target is refused and never probed
        # with the bot's credentials.
        refusal = mcp_probe.url_guard(url)
        if refusal:
            await ctx.followup.send(refusal)
            return
        report = await mcp_probe.probe(url)
        err = mcp_propose.check_guardrails(name, url, report)
        if err:
            await ctx.followup.send(err)
            return
        token = _make_token()
        requester_id = str(ctx.author.id)
        _PENDING_PROPOSALS[token] = {"name": name, "url": url, "report": report,
                                     "requester": requester_id}
        view = _McpProposeView(token=token, requester=requester_id)
        await ctx.followup.send(mcp_propose.format_report(name, url, report), view=view)
    except Exception as e:
        # SEC-7/SEC-14: log the detail, don't echo a raw exception (which can carry
        # an internal host/IP) into the channel.
        logger.warning("[mcp_propose] probe/propose failed: {}", e)
        await ctx.followup.send("❌ Die Probe ist fehlgeschlagen — Details siehe Log.")


#: Choices for /atr_restart. A literal rather than ``atr_engines.RESTARTABLE``
#: read at import, because the decorator runs at import and a module import that
#: fails there takes the whole bot down; the test asserts the two agree.
_RESTARTABLE_CHOICES = ("kraken", "trocr", "party")


# ── Restarting an engine (#599) ──────────────────────────────────────────────
#
# The first thing in this file that WRITES to the ATR machines. `atr_status`
# deferred exactly this and said why: "Cancelling a job or killing a process is
# defensible from Discord and deserves its own confirm flow and its own decision
# about who may" (#414). So: the admin role, not the general one; a Confirm
# button; and a list of what may be named at all, which lives in `atr_engines`
# and does not contain the gateway.

# Pending engine restarts live in `pending_confirm` with the update ones (#614),
# so a confirmation outlasts a restart of the bot itself.


class _RestartView(View):
    """Confirm / Cancel for one engine restart."""

    def __init__(self, token: str, requester: str, engine: str,
                 *, timeout: None = None):
        # Persistent, for the reason in `_ConfirmView` (#614). This one copied
        # the fault from `/update` when it was written (#599).
        super().__init__(timeout=timeout)
        self.token = token
        self.requester = requester
        self.engine = engine

    async def interaction_check(self, interaction, /) -> bool:
        if str(interaction.user.id) != self.requester:
            await interaction.response.send_message(
                "⛔ Nur wer /atr_restart aufgerufen hat, kann bestätigen.",
                ephemeral=True)
            return False
        return True

    @discord.ui.button(label="✅ Neu starten", style=ButtonStyle.danger,
                       custom_id="atr_restart:confirm")
    async def confirm(self, button: Button, interaction: Interaction):
        await interaction.response.defer(thinking=True, ephemeral=True)
        # Same deadline-in-the-callback as `/update` (#614): this view copied the
        # timed-view fault when it was written, and a restart between asking and
        # confirming is not hypothetical on a bot that restarts itself.
        import pending_confirm
        status, pending = pending_confirm.lookup(self.token)
        if status != pending_confirm.LIVE or pending is None:
            age = (f" ({pending.age_s() / 60:.0f} min alt)" if pending else "")
            await interaction.followup.send(
                f"⚠️ Diese Anfrage ist abgelaufen{age} — bitte /atr_restart "
                f"erneut aufrufen.", ephemeral=True)
            pending_confirm.drop(self.token)
            return
        pending_confirm.drop(self.token)
        info = {"engine": pending.data.get("engine", ""),
                "requester": pending.requester}
        import atr_engines
        outcome = await atr_engines.restart(info["engine"])
        logger.info(f"[atr_restart] {info['requester']}: {info['engine']} "
                    f"→ {outcome.outcome}")
        await interaction.followup.send(atr_engines.format_restart(outcome),
                                        ephemeral=True)

    @discord.ui.button(label="✖ Abbrechen", style=ButtonStyle.secondary,
                       custom_id="atr_restart:cancel")
    async def cancel(self, button: Button, interaction: Interaction):
        import pending_confirm
        pending_confirm.drop(self.token)
        await interaction.response.edit_message(
            content="❌ Neustart abgebrochen.", view=None)


@bot.slash_command(
    name="atr_engines",
    description="Welche Erkennungs-Engines antworten (und welche nicht)")
@require_role
async def atr_engines_cmd(ctx):
    """Read-only, and the thing to look at before asking for a restart."""
    import atr_engines
    await ctx.defer(ephemeral=True)
    result = await atr_engines.check()
    await ctx.followup.send(atr_engines.format_preflight(result), ephemeral=True)


@bot.slash_command(
    name="atr_restart",
    description="Eine Erkennungs-Engine auf idhefix neu starten (mit Bestätigung)")
@admin_only
async def atr_restart_cmd(
    ctx,
    engine: Option(str, "Welche Engine", required=True,
                   choices=list(_RESTARTABLE_CHOICES)),
):
    import atr_engines

    await ctx.defer(ephemeral=True)
    if engine not in atr_engines.RESTARTABLE:
        # The choices already constrain this; the check stays because a choice
        # list is a convenience of the client and this is the only guard that is
        # not. The gateway refuses it too — that is the point of a second one.
        await ctx.followup.send(
            f"❌ {engine} kann nicht neu gestartet werden — "
            f"möglich sind {', '.join(atr_engines.RESTARTABLE)}.", ephemeral=True)
        return

    # Say what is true now, before asking to change it: an engine that is busy
    # must not be restarted (#149), and one that already answers rarely needs it.
    state = await atr_engines.check((engine,))
    token = _make_token()
    requester_id = str(ctx.author.id)
    view = _RestartView(token=token, requester=requester_id, engine=engine)
    sent = await ctx.followup.send(
        f"{atr_engines.format_preflight(state)}\n\n"
        f"`{engine}` auf idhefix neu starten? Eine laufende Erkennung auf dieser "
        f"Engine bricht dabei ab — das Gateway lehnt den Neustart ab, solange sie "
        f"beschäftigt ist.",
        view=view, ephemeral=True)
    # Recorded after the send, for its message id (#614). An ephemeral message
    # cannot be fetched back, so an expired one is not corrected in place the way
    # `/update`'s is — the refusal in the callback is the whole of it, and that
    # is enough: nothing was started.
    import pending_confirm
    pending_confirm.add(pending_confirm.Pending(
        token=token, kind="atr_restart", channel_id=str(ctx.channel_id or 0),
        message_id=str(getattr(sent, "id", 0) or 0), requester=requester_id,
        data={"engine": engine}))


# ── /train_start (#362): named presets, admin gate, confirm view ─────────────
#
# A run occupies GPU 1 of a shared box for hours or days, so this is the second
# command (after /update) that spends a shared resource on a click. It therefore
# takes the same shape — and the **fixed** shape: a persistent view plus a
# record on disk (#614), not the timed view that `/update` had, which died on
# any restart. A training confirmation is exactly the kind that sits unanswered
# while somebody checks whether the box is free.

#: Preset names, as a literal for the decorator (which runs at import). The test
#: asserts it against `training_presets.names()`, the same way
#: `_RESTARTABLE_CHOICES` is held to `atr_engines.RESTARTABLE`.
_TRAIN_PRESET_CHOICES = ("medieval-smoke", "medieval-10epoch", "medieval-full")


class _TrainStartView(View):
    """Confirm / Cancel for one training run."""

    def __init__(self, token: str, requester: str, preset: str, model_id: str,
                 *, timeout: None = None):
        # Persistent (#614).
        super().__init__(timeout=timeout)
        self.token = token
        self.requester = requester
        self.preset = preset
        self.model_id = model_id

    async def interaction_check(self, interaction, /) -> bool:
        if str(interaction.user.id) != self.requester:
            await interaction.response.send_message(
                "⛔ Nur wer /train_start aufgerufen hat, kann bestätigen.",
                ephemeral=True)
            return False
        return True

    @discord.ui.button(label="✅ Lauf starten", style=ButtonStyle.danger,
                       custom_id="train_start:confirm")
    async def confirm(self, button: Button, interaction: Interaction):
        await interaction.response.defer(thinking=True, ephemeral=False)
        import pending_confirm
        status, pending = pending_confirm.lookup(self.token)
        if status != pending_confirm.LIVE or pending is None:
            age = f" ({pending.age_s() / 60:.0f} min alt)" if pending else ""
            await interaction.followup.send(
                f"⚠️ Diese Anfrage ist abgelaufen{age} — bitte /train_start "
                f"erneut aufrufen.", ephemeral=True)
            pending_confirm.drop(self.token)
            return
        pending_confirm.drop(self.token)

        preset = str(pending.data.get("preset", self.preset))
        model_id = str(pending.data.get("model_id", self.model_id))
        try:
            import training_presets
            from agent_a.training_client import submit_training_job
            body = training_presets.resolve(preset, model_id)
            job = await asyncio.to_thread(submit_training_job, body)
        except Exception as exc:  # noqa: BLE001
            # The trainer's own detail, not a generic failure: a 507 names the
            # full filesystem and a 409 says the job is already terminal, and
            # those say what to do (#361).
            logger.warning(f"[train_start] {preset}: {exc}")
            await interaction.followup.send(
                f"❌ Der Trainer hat den Lauf nicht angenommen:\n```\n{exc}\n```",
                ephemeral=True)
            return

        logger.info(f"[train_start] {pending.requester}: {preset} → {job.id}")
        queued = getattr(job, "queued_reason", None) or ""
        sent = await interaction.followup.send(
            f"🎓 Lauf **{job.id}** gestartet — Preset `{preset}`, Ziel "
            f"`{model_id}`, Status `{job.stage_description()}`"
            + (f"\n_Wartet: {queued}_" if queued else "")
            + "\n_Diese Nachricht wird zur Fortschrittstafel._")

        # The message just sent becomes this run's board, and the registry entry
        # is what lets a restarted bot find it again (#363). Written after the
        # send, because it needs the message id — and never fatal: a run that is
        # already training may not be lost to a failed registry write, it can be
        # picked up again with `/train_status`.
        try:
            import train_watch
            train_watch.register(train_watch.WatchedRun(
                job_id=job.id,
                channel_id=str(interaction.channel_id or 0),
                message_id=str(getattr(sent, "id", 0) or 0),
                started_by=pending.requester,
                preset=preset, model_id=model_id))
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[trainwatch] could not watch {job.id}: {exc}")
            await interaction.followup.send(
                f"⚠️ Der Lauf läuft, wird aber nicht beobachtet ({exc}) — "
                f"`/train_status job_id:{job.id}` holt ihn nach.", ephemeral=True)

    @discord.ui.button(label="✖ Abbrechen", style=ButtonStyle.secondary,
                       custom_id="train_start:cancel")
    async def cancel(self, button: Button, interaction: Interaction):
        import pending_confirm
        pending_confirm.drop(self.token)
        await interaction.response.edit_message(
            content="❌ Training abgebrochen — es wurde nichts gestartet.",
            view=None)


@bot.slash_command(
    name="train_start",
    description="Admin: ein Training aus einem benannten Preset starten")
@admin_only
async def train_start_cmd(
    ctx,
    preset: Option(str, "Welches Preset", required=True,
                   choices=list(_TRAIN_PRESET_CHOICES)),
    model_id: Option(str, "Ziel-Id des fertigen Modells, z. B. 10.5281/zenodo.123",
                     required=True),
):
    """Resolve a preset, show what it costs, and start only on a click (#362)."""
    import pending_confirm
    import training_presets

    await ctx.defer()
    try:
        card = training_presets.describe(preset, model_id)
    except training_presets.PresetError as exc:
        await ctx.followup.send(f"❌ {exc}")
        return

    token = _make_token()
    requester_id = str(ctx.author.id)
    view = _TrainStartView(token=token, requester=requester_id,
                           preset=preset, model_id=model_id)
    msg = await ctx.followup.send(card, view=view)
    pending_confirm.add(pending_confirm.Pending(
        token=token, kind="train_start", channel_id=str(ctx.channel.id),
        message_id=str(msg.id), requester=requester_id,
        data={"preset": preset, "model_id": model_id}))
    bot.add_view(view, message_id=msg.id)


# ── Training reports to the outputs repo (T5, #638) ──────────────────────────

async def _publish_training(job_id: str) -> "str | None":
    """Fetch one run's record and curve and commit its report. Never raises.

    The curve is optional: a run that never reached the train stage has none,
    and a report without a curve is still worth having — it says what was asked
    for and what it cost. A missing curve is not a reason to publish nothing.
    """
    import atr_status
    import training_report
    from utils import publish_github

    try:
        job = await atr_status.job(job_id)
    except atr_status.AtrStatusError as exc:
        logger.warning(f"[train-publish] {job_id}: record unreadable: {exc}")
        return None
    curve = None
    try:
        curve = await atr_status.curve(job_id)
    except atr_status.AtrStatusError as exc:
        logger.info(f"[train-publish] {job_id}: no curve ({exc})")

    try:
        files = training_report.files(job or {}, curve)
    except training_report.RunIdRefused as exc:
        logger.warning(f"[train-publish] {job_id}: {exc}")
        return None
    return await asyncio.to_thread(
        publish_github.publish_training, job_id, files)


@bot.slash_command(
    name="train_publish",
    description="Admin: den Bericht eines Trainings-Laufs in die Outputs publizieren")
@admin_only
async def train_publish_cmd(ctx, job_id: Option(str, "Job-Id", required=True)):
    """Publish one run's report by hand (T5, #638).

    The watcher does this for a `completed` run on its own. By hand is for the
    other cases: a run that failed and is worth a record anyway, one that
    finished before the watcher existed, or a report that needs re-committing
    after the page template changed.
    """
    import training_report
    from utils import publish_github

    await ctx.defer()
    if not publish_github.is_enabled():
        await ctx.followup.send(
            "❌ Publizieren ist aus (`ENABLE_GITHUB_PUBLISH=false`).")
        return
    try:
        training_report.run_path(job_id)
    except training_report.RunIdRefused as exc:
        await ctx.followup.send(f"❌ {exc}")
        return

    url = await _publish_training(job_id)
    if url:
        await ctx.followup.send(
            f"📄 Bericht für **{job_id}** publiziert: {url}")
        return
    # Three causes that must not be confused — the same distinction
    # `BatchPublish` draws for documents.
    await ctx.followup.send(
        f"Kein Commit für **{job_id}**: entweder ist der Bericht schon aktuell, "
        f"oder der Trainer kennt den Lauf nicht, oder der Commit ist "
        f"fehlgeschlagen. Das Log sagt, welches davon.")


# ── /sparql (KG-5, #331) ─────────────────────────────────────────────────────
#
# Named questions, not free-text SPARQL. #331 prefers the canned route and the
# reason is not only usability: a free-text endpoint in a chat box is an
# arbitrary query against a graph about welfare cases, run by whoever holds the
# role, with no record of what was asked. A named query is reviewable, testable,
# and says in the answer where the graph came from.

_SPARQL_CHOICES = ("persons-in-care-documents", "readings-of-page",
                   "authority-coverage", "co-occurrence",
                   "persons-of-century-across-sources", "co-signatories",
                   "families-and-places")


@bot.slash_command(
    name="sparql",
    description="Eine benannte Frage an den Korpus-Graphen (ohne Angabe: die Liste)")
@require_role
async def sparql_cmd(
    ctx,
    frage: Option(str, "Welche Frage", required=False,
                  choices=list(_SPARQL_CHOICES)) = None,
    argument: Option(str, "Jahrhundert (z. B. 15) oder Dokument-Id",
                     required=False) = None,
    zeige_sparql: Option(bool, "Nur die SPARQL-Abfrage zeigen, nicht ausführen",
                         required=False) = False,
):
    """Run one canned query, or list the questions (#331)."""
    from knowledge_hub import queries

    await ctx.defer()
    if not frage:
        await ctx.followup.send(queries.describe_all())
        return

    try:
        query = queries.get(frage)
    except queries.QueryError as exc:
        await ctx.followup.send(f"❌ {exc}")
        return

    # One argument, bound to whatever this query requires. Every canned query
    # takes at most one, which is what makes `/sparql <name> <arg>` enough.
    params = {}
    if argument:
        if not query.required:
            await ctx.followup.send(
                f"❌ `{query.name}` nimmt kein Argument — die Frage gilt für das "
                f"ganze Korpus.")
            return
        params[query.required[0]] = argument

    if zeige_sparql:
        # The query itself, for somebody who wants to adapt it at the public
        # endpoint. Rendered through `as_text`, which escapes the bound terms.
        try:
            text = queries.as_text(frage, **params)
        except queries.QueryError as exc:
            await ctx.followup.send(f"❌ {exc}")
            return
        await ctx.followup.send(f"**{query.name}**\n```sparql\n{text[:1700]}\n```")
        return

    endpoint = getattr(config, "KG_SPARQL_ENDPOINT", "")
    if endpoint:
        # The public endpoint (KG-4) serves the Bestandsgraph; ask it and say
        # so — an answer from another graph than the one the reader was
        # promised must not look the same (KG-11).
        try:
            answer = await asyncio.to_thread(
                queries.run_remote, frage, endpoint, **params)
        except queries.QueryError as exc:
            await ctx.followup.send(f"❌ {exc}")
            return
        await ctx.followup.send(queries.format_answer(answer))
        return

    try:
        graph, source = await asyncio.to_thread(queries.load_graph)
    except Exception as exc:  # noqa: BLE001
        # SEC-18 (#641): an OSError or rdflib parse error here names the graph's
        # absolute path, and /sparql is require_role — any role-holder, not just
        # an admin. The hint is the actionable half and stays; the exception goes
        # to the log, as SEC-14 (#585) requires.
        await _report_error(
            ctx, exc,
            note="Der Korpus-Graph ist nicht lesbar (bauen mit "
                 "`python -m knowledge_hub.corpus_build --out build/corpus.ttl`)")
        return

    try:
        answer = await asyncio.to_thread(
            queries.run, frage, graph, source=source, triples=len(graph),
            **params)
    except queries.QueryError as exc:
        await ctx.followup.send(f"❌ {exc}")
        return

    await ctx.followup.send(queries.format_answer(answer))


# ── /train_log, /train_cancel (#364) ─────────────────────────────────────────

_STAGE_CHOICES = ("prepare", "compile", "train", "test", "register")


@bot.slash_command(name="train_log",
                   description="Das Ende eines Stufen-Logs eines Trainings-Laufs")
@require_role
async def train_log_cmd(
    ctx,
    job_id: Option(str, "Job-Id", required=True),
    stage: Option(str, "Welche Stufe", required=False,
                  choices=list(_STAGE_CHOICES)) = "train",
    lines: Option(int, "Wie viele Zeilen vom Ende (max. 500)",
                  required=False) = None,
):
    """The tail of one stage's log, cut at the front and marked (#364).

    Two refusals are told apart by the job record rather than by the trainer's
    wording: a 404 here means either "no such job" or "that stage has no log
    yet", and only the record knows which.
    """
    import atr_status
    import train_ops
    from agent_a.training_client import TrainJob

    await ctx.defer(ephemeral=True)
    if stage not in train_ops.STAGES:
        # Reachable despite the choices: a stale client, or a future stage name.
        await ctx.followup.send(train_ops.unknown_stage(stage), ephemeral=True)
        return
    want = min(max(int(lines or train_ops.LOG_LINES_DEFAULT), 1),
               train_ops.LOG_LINES_MAX)
    try:
        payload = await atr_status.log(job_id, lines=want, stage=stage)
    except atr_status.AtrStatusError as exc:
        if getattr(exc, "status_code", None) != 404:
            await ctx.followup.send(f"❌ {exc}", ephemeral=True)
            return
        # The job record decides which 404 this is.
        try:
            job = TrainJob.from_dict(await atr_status.job(job_id) or {})
        except atr_status.AtrStatusError:
            await ctx.followup.send(
                f"❌ Der Trainer kennt den Lauf **{job_id}** nicht.",
                ephemeral=True)
            return
        await ctx.followup.send(train_ops.stage_hint(stage, job), ephemeral=True)
        return

    tail = train_ops.log_tail((payload or {}).get("lines"))
    if not tail:
        await ctx.followup.send(
            f"Das `{stage}`-Log von **{job_id}** ist leer.", ephemeral=True)
        return
    await ctx.followup.send(f"**{job_id}** · `{stage}`\n{tail}", ephemeral=True)


class _TrainCancelView(View):
    """Confirm / Cancel for stopping a run.

    #364 asks only for the admin gate. The confirmation is this repository's own
    standard for a command that destroys shared work — `/update`, `/atr_restart`
    and `/train_start` all take it — and a cancel is the one here that cannot be
    undone: a run ten hours in loses those ten hours. Persistent view plus a
    record on disk (#614), because the question "is the box free again?" is
    exactly the kind that gets asked before the click.
    """

    def __init__(self, token: str, requester: str, job_id: str,
                 *, timeout: None = None):
        super().__init__(timeout=timeout)
        self.token = token
        self.requester = requester
        self.job_id = job_id

    async def interaction_check(self, interaction, /) -> bool:
        if str(interaction.user.id) != self.requester:
            await interaction.response.send_message(
                "⛔ Nur wer /train_cancel aufgerufen hat, kann bestätigen.",
                ephemeral=True)
            return False
        return True

    @discord.ui.button(label="⏹️ Lauf abbrechen", style=ButtonStyle.danger,
                       custom_id="train_cancel:confirm")
    async def confirm(self, button: Button, interaction: Interaction):
        await interaction.response.defer(thinking=True, ephemeral=False)
        import atr_status
        import pending_confirm
        import train_ops
        from agent_a.training_client import (TrainJob, TrainingClientError,
                                             cancel_training_job)

        status, pending = pending_confirm.lookup(self.token)
        if status != pending_confirm.LIVE or pending is None:
            age = f" ({pending.age_s() / 60:.0f} min alt)" if pending else ""
            await interaction.followup.send(
                f"⚠️ Diese Anfrage ist abgelaufen{age} — bitte /train_cancel "
                f"erneut aufrufen.", ephemeral=True)
            pending_confirm.drop(self.token)
            return
        pending_confirm.drop(self.token)

        job_id = str(pending.data.get("job_id", self.job_id))
        try:
            job = await asyncio.to_thread(cancel_training_job, job_id)
        except TrainingClientError as exc:
            if getattr(exc, "status_code", None) != 409:
                await interaction.followup.send(
                    f"❌ Der Abbruch wurde nicht angenommen:\n```\n{exc}\n```")
                return
            # A 409 means one of two opposite things; the record says which.
            record = None
            try:
                record = TrainJob.from_dict(await atr_status.job(job_id) or {})
            except atr_status.AtrStatusError as inner:
                logger.warning(f"[train_cancel] {job_id}: {inner}")
            await interaction.followup.send(
                train_ops.conflict(job_id, record, str(exc)))
            return

        logger.info(f"[train_cancel] {pending.requester}: {job_id}")
        await interaction.followup.send(train_ops.cancel_result(job))

    @discord.ui.button(label="✖ Weiterlaufen lassen", style=ButtonStyle.secondary,
                       custom_id="train_cancel:cancel")
    async def keep(self, button: Button, interaction: Interaction):
        import pending_confirm
        pending_confirm.drop(self.token)
        await interaction.response.edit_message(
            content="✅ Nichts abgebrochen — der Lauf läuft weiter.", view=None)


@bot.slash_command(name="train_cancel",
                   description="Admin: einen Trainings-Lauf abbrechen")
@admin_only
async def train_cancel_cmd(ctx, job_id: Option(str, "Job-Id", required=True)):
    """Show what would be lost, and stop the run only on a click (#364)."""
    import atr_status
    import pending_confirm
    import train_ops
    import train_watch
    from agent_a.training_client import TrainJob

    await ctx.defer()
    try:
        job = TrainJob.from_dict(await atr_status.job(job_id) or {})
    except atr_status.AtrStatusError as exc:
        await ctx.followup.send(f"❌ {exc}")
        return
    if job.is_terminal():
        # Nothing to ask about: say what it already is, and stop here.
        await ctx.followup.send(train_ops.conflict(job_id, job))
        return

    held = train_watch.wall_s(job)
    card = (f"⚠️ **{job_id}** abbrechen?\n"
            f"Status `{train_ops.status_of(job)}`, Stufe "
            f"`{job.stage or '—'}`, Laufzeit "
            f"{train_watch.hours(held)} — diese Zeit ist danach weg.\n"
            f"Der Trainer schickt SIGTERM an die ganze Prozessgruppe.")
    token = _make_token()
    requester_id = str(ctx.author.id)
    view = _TrainCancelView(token=token, requester=requester_id, job_id=job_id)
    msg = await ctx.followup.send(card, view=view)
    pending_confirm.add(pending_confirm.Pending(
        token=token, kind="train_cancel", channel_id=str(ctx.channel.id),
        message_id=str(msg.id), requester=requester_id,
        data={"job_id": job_id}))
    bot.add_view(view, message_id=msg.id)


# ── /train_status, /train_list (#363) ────────────────────────────────────────

@bot.slash_command(
    name="train_status",
    description="Status eines Trainings-Laufs (ohne Angabe: die beobachteten)")
@require_role
async def train_status_cmd(
    ctx,
    job_id: Option(str, "Job-Id — holt einen Lauf, der noch nicht beobachtet wird",
                   required=False) = None,
):
    """The board for a run, and adoption for one nobody is watching yet.

    Adoption is the point of the id parameter: a run started from the API, by a
    colleague, or by a bot that was restarted before it could write its registry
    entry is otherwise invisible from Discord for its whole length. The gateway
    is asked **first** — a run is only adopted once the trainer has confirmed it
    exists, so a typo'd id cannot sit in the registry being polled for ever.
    """
    import atr_status
    import train_watch
    from agent_a.training_client import TrainJob

    await ctx.defer()

    if not job_id:
        runs = train_watch.load()
        if not runs:
            # Not "nothing is training": nothing is being *watched*, which is a
            # different fact, and the gateway can answer the other one.
            try:
                payload = await atr_status.jobs(summary=True, limit=5)
            except atr_status.AtrStatusError as exc:
                await ctx.followup.send(f"❌ {exc}")
                return
            jobs = [TrainJob.from_dict(j)
                    for j in (payload or {}).get("jobs") or []]
            active = [j for j in jobs if j.is_active()]
            if not active:
                await ctx.followup.send(
                    "Kein Lauf wird beobachtet, und der Trainer hat auch keinen "
                    "laufenden.")
                return
            await ctx.followup.send(
                "Kein Lauf wird beobachtet. Laufend beim Trainer:\n"
                + train_watch.format_list(active)
                + "\n`/train_status job_id:…` übernimmt einen davon.")
            return
        for run in runs:
            try:
                job = TrainJob.from_dict(await atr_status.job(run.job_id) or {})
                await ctx.followup.send(train_watch.board(run, job))
            except atr_status.AtrStatusError as exc:
                await ctx.followup.send(
                    f"**{run.job_id}** — der Trainer antwortet nicht ({exc}). "
                    f"Zuletzt gesehen: `{run.last_status or 'noch nichts'}`.")
        return

    try:
        payload = await atr_status.job(job_id)
    except atr_status.AtrStatusError as exc:
        await ctx.followup.send(f"❌ {exc}")
        return
    job = TrainJob.from_dict(payload or {})
    run = train_watch.find(job_id)
    if run is not None:
        await ctx.followup.send(train_watch.board(run, job))
        return
    if job.is_terminal():
        # Nothing to watch on a run that is over; its result is the answer.
        await ctx.followup.send(train_watch.terminal_notice(
            train_watch.WatchedRun(job_id=job_id, channel_id="0", message_id="0",
                                   started_by=str(ctx.author.id)), job))
        return

    adopted = train_watch.WatchedRun(
        job_id=job_id, channel_id=str(ctx.channel.id), message_id="0",
        started_by=str(ctx.author.id), model_id=job.model_id)
    msg = await ctx.followup.send(train_watch.board(adopted, job))
    train_watch.register(train_watch.rebind(adopted, str(msg.id)))
    await ctx.followup.send(
        f"👀 **{job_id}** wird jetzt beobachtet — diese Tafel wird alle "
        f"{config.TRAIN_WATCH_INTERVAL_S / 60:.0f} min aktualisiert.",
        ephemeral=True)


@bot.slash_command(name="train_list",
                   description="Die letzten Trainings-Läufe, neueste zuerst")
@require_role
async def train_list_cmd(ctx):
    """Recent runs with status and CER.

    The **full** records, limited to ten at the gateway: the summary shape
    (serving-atr-inference#107) carries six keys and ``metrics`` is not one of
    them, so a CER column needs the whole record — and the server-side limit is
    what keeps that from being 807 KB for ten lines of output.
    """
    import atr_status
    import train_watch
    from agent_a.training_client import TrainJob

    await ctx.defer()
    try:
        payload = await atr_status.jobs(limit=10)
    except atr_status.AtrStatusError as exc:
        await ctx.followup.send(f"❌ {exc}")
        return
    jobs = [TrainJob.from_dict(j) for j in (payload or {}).get("jobs") or []]
    watched = {r.job_id for r in train_watch.load()}
    note = (f"\n_{len(watched)} davon beobachtet._" if watched else "")
    await ctx.followup.send(train_watch.format_list(jobs) + note)


def main() -> None:
    # Ensure all data directories exist before starting.
    # Called once here (single entry point) rather than at module import
    # so the package is importable without side-effects.
    config.ensure_dirs()
    missing = config.check_config()
    if missing:
        print(f"Missing config keys: {missing}")
    # Fail-closed gate (#572): without a configured role, gated commands are
    # refused to everyone but Discord server admins. Warn loudly at startup so a
    # shared/open-server deployment is restricted to a role on purpose.
    if not config.REQUIRED_DISCORD_ROLE_ID:
        logger.warning(
            "[auth] REQUIRED_DISCORD_ROLE_ID is not set — gated commands are "
            "refused to all but Discord server admins. Set it to grant a role.")
    bot.run(config.DISCORD_BOT_TOKEN)


if __name__ == "__main__":
    main()

