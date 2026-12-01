"""
config.py — Zentrale Konfiguration für den Agentic Historian.
Lädt Umgebungsvariablen und stellt Default-Werte bereit.
"""

import os
import re
from pathlib import Path
from dotenv import dotenv_values, load_dotenv
from loguru import logger

# BASE_DIR = Python-Package-Wurzel; REPO_ROOT = project root (git repo or working dir)
BASE_DIR = Path(__file__).parent.resolve()
# When installed as a package, BASE_DIR is site-packages; use CWD as REPO_ROOT fallback.
# Set AGENTIC_HISTORIAN_ROOT env var to override for non-standard layouts.
_REPO_ROOT_candidate = Path(os.environ.get(
    "AGENTIC_HISTORIAN_ROOT",
    str(BASE_DIR.parent if (BASE_DIR / "../.git").exists() else Path.cwd()),
)).resolve()
REPO_ROOT = _REPO_ROOT_candidate

# Env-Dateien laden. WICHTIG: echte Prozess-Umgebungsvariablen (systemd
# `Environment=`/`EnvironmentFile=`, exportierte Secrets) haben IMMER Vorrang und
# werden NIE von einer .env-Datei überschrieben (override=False). Andernfalls
# würden (u.U. veraltete, eingecheckte) .env-Werte die echte Server-Umgebung
# stompen (#106).
#
# Reihenfolge = Priorität UNTER den Dateien: bei override=False gewinnt die
# zuerst geladene Datei. Die dedizierten GPUStack-Secrets (.env.gpustack) haben
# daher Vorrang vor generischen .env-Dateien und werden zuerst geladen.
#: Which file first defined each key, so a value can be traced back to the file
#: that has to be edited. Only keys that came from a file are in here: a key from
#: the real process environment never reaches the loop.
ENV_SOURCE: dict[str, Path] = {}

#: The files, in priority order. Named so :func:`reload_env` uses exactly this
#: order — a reload that read them in another order would hand a different file
#: the win and change a value nobody edited.
#:
#: Separation (#567 / S2): when ``AH_ENV_FILE`` is set — the bot's systemd unit
#: sets it — the bot reads ONLY that file for its file-sourced secrets and does
#: NOT fall back to the shared ``.env.gpustack``, which also holds the OpenClaw
#: agent's credentials (e-mail, calendar, SSH). The real process environment
#: (systemd ``EnvironmentFile=``) still wins over any file, exactly as before, so
#: the unit can supply the secrets either way.
def _select_env_files() -> tuple[Path, ...]:
    dedicated = os.environ.get("AH_ENV_FILE", "").strip()
    if dedicated:
        return (Path(dedicated),)
    return (
        REPO_ROOT / ".env.gpustack",
        REPO_ROOT / ".env",
        BASE_DIR / ".env",
    )


ENV_FILES: tuple[Path, ...] = _select_env_files()

for _env_file in ENV_FILES:
    if _env_file.exists():
        for _k in dotenv_values(_env_file):
            if _k not in os.environ and _k not in ENV_SOURCE:
                ENV_SOURCE[_k] = _env_file
        load_dotenv(_env_file, override=False)


def reload_env() -> dict[str, list[str]]:
    """Re-read the `.env` files for the keys that came **from a file**.

    Returns ``{"changed": [...], "unchanged": [...], "from_environment": [...]}``
    — key **names** only. A reload that printed values would put every secret in
    the channel it was invoked from.

    Why this is not ``importlib.reload``, and not dotenv with overriding on
    ──────────────────────────────────────────────────────────────────────────
    ``load_dotenv(override=False)`` writes a file's value into ``os.environ`` on
    the first load, so every later load finds the key already present and leaves
    it alone. Measured::

        1. first load            : alt
        2. file changed, load    : alt   <- override=False
        3. with overriding on    : neu

    A plain re-import therefore reports success and changes nothing, which is
    worse than no reload at all. And switching overriding on across the board is
    the opposite error: it would let a committed template overwrite a password
    systemd supplied, which is the precedence #106 exists to protect — and the
    guard in `test_ah_106_dotenv_no_override.py` greps this file's source for
    that flag, prose included. It is right to be that blunt, so this paragraph
    describes the flag instead of spelling it.

    So the keys are taken from ``ENV_SOURCE``, which holds exactly those whose
    value came from a file. Anything not in it came from the real process
    environment and is **not touched** — it is reported under
    ``from_environment`` instead, because "I reloaded and nothing changed" and
    "that key cannot be reloaded from here" are different answers and the second
    is the one that tells you where to go (``/proc/<pid>/environ``, the unit's
    ``EnvironmentFile=``).

    The caller still has to re-read the module attributes it cares about; this
    refreshes ``os.environ`` and the module-level constants derived from it.
    """
    from_file = dict(ENV_SOURCE)
    before = {key: os.environ.get(key) for key in from_file}
    for key in from_file:
        os.environ.pop(key, None)
    for env_file in ENV_FILES:
        if env_file.exists():
            load_dotenv(env_file, override=False)

    changed, unchanged = [], []
    for key, was in before.items():
        (changed if os.environ.get(key) != was else unchanged).append(key)
    # A key whose file no longer defines it would now be gone from os.environ
    # entirely. Put the old value back rather than silently unsetting a secret
    # mid-run: a reload may not be a way to lose configuration.
    vanished = [key for key in changed
                if os.environ.get(key) is None and before[key] is not None]
    for key in vanished:
        os.environ[key] = before[key]
        changed.remove(key)
        unchanged.append(key)
        logger.warning(f"[config] {key} is no longer in any .env file — "
                       f"kept the running value")
    _refresh()
    logger.info(f"[config] reload: {len(changed)} changed, "
                f"{len(unchanged)} unchanged")
    return {"changed": sorted(changed), "unchanged": sorted(unchanged),
            "from_environment": sorted(k for k in os.environ
                                       if k.startswith(("SWITCHDRIVE_",
                                                        "NEXTCLOUD_",
                                                        "ATR_", "GPUSTACK_"))
                                       and k not in from_file)}


def _refresh() -> None:
    """Recompute the module constants that :func:`reload_env` can change.

    Deliberately a short, explicit list rather than a re-exec of the module:
    re-executing would rebuild ``ENV_SOURCE`` from an ``os.environ`` that now
    contains the file values, so every key would look as though it came from the
    environment — the reload would destroy the one piece of information that
    makes the next reload possible.
    """
    globals().update(
        SWITCHDRIVE_URL=_get("SWITCHDRIVE_URL",
                             "https://drive.switch.ch/remote.php/webdav"),
        SWITCHDRIVE_USER=_get("SWITCHDRIVE_USER", ""),
        SWITCHDRIVE_PASS=_get("SWITCHDRIVE_PASS", ""),
        SWITCHDRIVE_REMOTE_DIR=_get("SWITCHDRIVE_REMOTE_DIR",
                                    "agentic_historian_hotfolder"),
        SWITCHDRIVE_SHARE_URL=_get("SWITCHDRIVE_SHARE_URL", ""),
        SWITCHDRIVE_SHARE_PASS=_get("SWITCHDRIVE_SHARE_PASS", ""),
        NEXTCLOUD_SHARE_URL=_get("NEXTCLOUD_SHARE_URL", ""),
        NEXTCLOUD_SHARE_PASS=_get("NEXTCLOUD_SHARE_PASS", ""),
        NEXTCLOUD_REMOTE_DIR=_get("NEXTCLOUD_REMOTE_DIR", ""),
        ATR_API_KEY=_get("ATR_API_KEY", ""),
    )


#: What an unfilled template value looks like.
#:
#: The angle-bracket branch is narrower than "anything in brackets", because
#: plenty of real values are written that way. A Discord mention is
#: ``<@817396581317738546>``, a channel is ``<#…>``, a role ``<@&…>``, a custom
#: emoji ``<:name:id>`` — the first version of this check reported the bot's own
#: mention as an unfilled template the first time it ran on tei. So the brackets
#: have to contain a *word*: it starts with a letter, and holds only letters,
#: digits, spaces, hyphens, dots and underscores. ``<Passwort>`` and
#: ``<your-token>`` match; ``<@123…>`` and ``<noreply@example.org>`` do not.
#:
#: A false positive costs trust in the check, and a check nobody trusts is worse
#: than no check — it is one more line to scroll past when something is actually
#: wrong.
_PLACEHOLDER_RE = re.compile(
    r"^(<[A-Za-z][\w .\-]*>|changeme|change_me|your[-_ ].+|todo|xxx+|\.\.\.)$",
    re.IGNORECASE,
)


def unfilled_secrets() -> dict[str, str]:
    """``{key: why}`` for every configured value that is still a template.

    **Why this is worth a check of its own.** A missing secret announces itself:
    the call fails with 401 and the variable is empty. A secret whose value is
    the literal string ``<Passwort>`` is set, is truthy, passes every "is it
    configured" test in this repo, and fails at the far end of a network call
    with an error about the server.

    It also hides behind the load order. The first file to define a key wins
    (``override=False``), so a committed template at ``.env.gpustack`` shadows the
    real password three files later and nothing says so — which is exactly what
    happened on tei on 2026-09-18: two files carried ``<Passwort>`` and the third
    the real one, and the mount failed with "rejected Basic challenge". So this
    names the **file**, not just the key: knowing which of three copies to edit is
    the whole problem.
    """
    found: dict[str, str] = {}
    for key, source in ENV_SOURCE.items():
        value = os.getenv(key, "")
        if value and _PLACEHOLDER_RE.match(value.strip()):
            try:
                where = source.relative_to(REPO_ROOT)
            except ValueError:
                where = source
            found[key] = f"still a template ({value.strip()}) in {where}"
    return found


def _get(key: str, default: str = "") -> str:
    return os.getenv(key, default)


# ── Discord ──────────────────────────────────────────────────────────────────
DISCORD_BOT_TOKEN = _get("DISCORD_BOT_TOKEN")
# Numeric role ID that is allowed to run sensitive commands (/run, /pull, etc.).
# Fail-CLOSED (#572): leaving this 0/empty does NOT open the commands to everyone
# — gated commands are then refused to all but Discord server admins / the guild
# owner, and the bot reports the whole posture at startup (SEC-19, #646 —
# `bot.log_security_posture`, in the log and on the console). Set it to gate
# by a specific role.
REQUIRED_DISCORD_ROLE_ID: int | None = int(_get("REQUIRED_DISCORD_ROLE_ID", "0")) or None
# Numeric role ID for admin-only operations (/campaign, /env_reload).  Defaults
# to the same role as REQUIRED_DISCORD_ROLE_ID (allows the same people to run
# them). Fail-closed like the base gate: 0/empty does not open it, it restricts
# to server admins.
REQUIRED_ADMIN_ROLE_ID: int | None = int(_get("REQUIRED_ADMIN_ROLE_ID", "0")) or None
# SEC-5 (#576): the admin role as EXPLICITLY configured, captured before the
# base-role inheritance below. /update (deploy) requires THIS and nothing else —
# never the inherited base role and never the server-admin / guild-owner floor —
# because a deploy pulls arbitrary origin/main and restarts with every secret on
# the host, which has no safe default operator. None → /update is refused for
# everyone until REQUIRED_ADMIN_ROLE_ID is set in its own right. Branch protection
# on main is the real safeguard (#565); this only keeps the Discord trigger narrow.
DEPLOY_ADMIN_ROLE_ID: int | None = REQUIRED_ADMIN_ROLE_ID

#: The guild to register slash commands in. Set it, and a new command is usable
#: the moment the bot restarts.
#:
#: Empty keeps the old behaviour — **global** commands, which Discord propagates
#: with a delay of up to an hour. That is not a theoretical cost: `/pull_preflight`
#: was merged, the bot was updated, and the command was still not there, with no
#: way to tell "the code is missing" from "Discord is still rolling it out"
#: (#589). A research bot lives on one server, so naming it is strictly better.
DISCORD_GUILD_ID: int | None = int(_get("DISCORD_GUILD_ID", "0")) or None
if REQUIRED_ADMIN_ROLE_ID is None:  # "0" → None fallback, inherit from ROLE_ID
    REQUIRED_ADMIN_ROLE_ID = REQUIRED_DISCORD_ROLE_ID

# ── GitHub ───────────────────────────────────────────────────────────────────
GITHUB_TOKEN = _get("GITHUB_TOKEN")
GITHUB_REPO = _get("GITHUB_REPO", "thodel/agentic_historian")
GITHUB_BRANCH = _get("GITHUB_BRANCH", "main")

# ── GitHub output publishing (#200) ──────────────────────────────────────────
# Processed outputs are committed to a dedicated PUBLIC repo (rendered as a
# GitHub Pages catalogue, #201) for inspection/versioning/sharing. Only text
# artifacts are published — source images are never committed. Opt-in; when off,
# the pipeline is byte-identical.
GITHUB_OUTPUT_REPO = _get("GITHUB_OUTPUT_REPO", "thodel/agentic-historian-outputs")

#: Where the published catalogue is served. Empty = derive it from
#: GITHUB_OUTPUT_REPO by the GitHub Pages convention
#: (``https://<owner>.github.io/<repo>``), which is where it lives today. Set it
#: for a custom domain: the convention would then be wrong, and a wrong base
#: makes every `/find` link wrong at once (#397).
CATALOGUE_BASE_URL = _get("CATALOGUE_BASE_URL", "").rstrip("/")
GITHUB_OUTPUT_BRANCH = _get("GITHUB_OUTPUT_BRANCH", "main")
ENABLE_GITHUB_PUBLISH = _get("ENABLE_GITHUB_PUBLISH", "false").lower() == "true"
# This code repo — where /mcp_propose opens a reviewed PR adding a source (#229).
GITHUB_CODE_REPO = _get("GITHUB_CODE_REPO", "thodel/agentic_historian")
GITHUB_CODE_BRANCH = _get("GITHUB_CODE_BRANCH", "main")

# ── Where recognised text goes ───────────────────────────────────────────────
# One destination, named here rather than retyped into every publish command:
# the Lassberg edition repository. The scans stay in the Nextcloud share (which
# is mounted, not copied) and the readings are published to git — the two halves
# of the corpus live in different places on purpose, and only the text half is
# ours to distribute. `publish-batch` defaults to these and takes overrides.
GITHUB_TEXT_REPO = _get("GITHUB_TEXT_REPO", "michaelscho/lassberg")
GITHUB_TEXT_BRANCH = _get("GITHUB_TEXT_BRANCH", "main")
GITHUB_TEXT_PATH = _get("GITHUB_TEXT_PATH", "data/textrecognition")
# The fork the commits land in. The edition is somebody else's repository and its
# maintainer decides what enters it: `publish-batch` proposes a pull request from
# here instead of pushing, which needs no write access to GITHUB_TEXT_REPO at all.
# Set it equal to GITHUB_TEXT_REPO to branch inside the repository itself.
GITHUB_TEXT_FORK = _get("GITHUB_TEXT_FORK", "thodel/lassberg")
# ── An external model API, read through the OpenAI-compatible surface ────────
# Google serves Gemini at the base URL below; `openai` is already a dependency
# because GPUStack is talked to the same way, so there is no vendor SDK to pin.
# Empty key = no external reader, and `atr-batch --via external` refuses rather
# than running a corpus against nothing. NEVER pass the key on a command line:
# argv is in `ps` and in the shell history.
GEMINI_API_KEY = _get("GEMINI_API_KEY", "")
GEMINI_BASE_URL = _get("GEMINI_BASE_URL",
                       "https://generativelanguage.googleapis.com/v1beta/openai/")
# The output ceiling per page. A page that hits it comes back as an ordinary
# success that stops mid-sentence, which is why `external_atr` records
# `truncated` from `finish_reason` instead of trusting the text to look wrong.
GEMINI_MAX_TOKENS = int(_get("GEMINI_MAX_TOKENS", "8192"))
GEMINI_TIMEOUT_S = float(_get("GEMINI_TIMEOUT_S", "180"))
# How much the model may think before it answers. Mapped by the OpenAI-compatible
# surface onto Gemini's thinking levels, and **"low" by default for a reason**:
# reasoning tokens are billed as output and spent against GEMINI_MAX_TOKENS, so
# on 2026-10-10 a page that read complete in 1592 characters came back truncated
# at 1153 under a longer prompt — 1153 characters are nowhere near an 8192-token
# ceiling, so something else had spent it. Transcribing what is on a page is not
# a reasoning task. Empty = send nothing and let the model's own default stand.
GEMINI_REASONING = _get("GEMINI_REASONING", "low")
# ── Claude models, read at Anthropic's own API with Anthropic's SDK ──────────
# `external_atr` sends every model id that starts with `claude-` here and every
# other id to GEMINI_BASE_URL, so one run can compare a Gemini and a Claude
# reading of the same page. Empty key = no Claude reader. The same rule as
# above: NEVER on a command line. GEMINI_MAX_TOKENS and GEMINI_REASONING apply
# to both (the run's ceiling and thinking level, not Gemini's own).
ANTHROPIC_API_KEY = _get("ANTHROPIC_API_KEY", "")
# Claude always thinks before it answers, so a page takes longer than at Gemini.
ANTHROPIC_TIMEOUT_S = float(_get("ANTHROPIC_TIMEOUT_S", "600"))

# The edition's correspondence data: data/letters of a GITHUB_TEXT_REPO
# checkout, one TEI file per letter whose correspDesc names the sender with a
# GND. It is the only *record* of whose hand a page is in — everything else in
# this repository infers it from a dateline — so where it reaches, it decides.
#   git clone --depth 1 https://github.com/michaelscho/lassberg
# Empty = no register, and the dateline inference is all there is.
LASSBERG_REGISTER = _get("LASSBERG_REGISTER", "")

# Base URL for the source image of a published doc (#208). If set, each doc's
# page links back to "<SOURCE_URL_BASE>/<filename>" — point it at a SwitchDrive
# share, a IIIF image server, or any public mirror. Empty = no source link.
SOURCE_URL_BASE = _get("SOURCE_URL_BASE", "").rstrip("/")

# ── Knowledge Hub (MCP-federated) ────────────────────────────────────────────
# The Knowledge Hub is realised as a federation of MCP servers (one per
# authority source), not a local store. The declarative source registry lives
# in knowledge_hub/mcp_registry.py; adding a source = adding a registry entry.
# Only the host base is configurable here, so the whole federation can be
# repointed (staging/prod) with one env var. See docs/knowledge_hub.md.
MCP_BASE_URL = _get("MCP_BASE_URL", "https://tei.dh.unibe.ch/mcp").rstrip("/")
# Per-request timeout (seconds) when querying an MCP source.
MCP_TIMEOUT = float(_get("MCP_TIMEOUT", "15"))
# HTTP Basic for the HLS MCP (mcp-hls on idhefix behind tei's nginx): base64 of
# "user:pass", the same value dh-bot keeps as HLS_BASIC in ~/.hermes/.env (#800).
# Unset, the hls source fails closed with this name instead of retrying a 401.
HLS_BASIC = _get("HLS_BASIC", "")
# Agent C links PERSON entities via the MCP federation (#92). When the
# federation is unreachable it degrades gracefully to the local hub chain.
ENABLE_MCP_LINKING = _get("ENABLE_MCP_LINKING", "true").lower() == "true"

# ── GPUStack (unibe) ─────────────────────────────────────────────────────────
# Verified served models (GET /v1/models, 2026-06-26):
#   VLMs : qwen3-vl-30b-a3b-instruct (64K), qwen3-vl-8b-instruct (31K),
#          internvl3-8b-instruct (64K)
#   LLMs : gpt-oss-120b (78K, reasoning), minimax-m2.7 (98K),
#          qwen3-coder-30b-a3b-instruct (146K)
#   Embeddings: qwen3-embedding-4b (2560 d), granite-embedding-107m-multilingual
#   (qwen3-embedding-0.6b withdrawn by GPUStack on 24.10.2026, #723)
#   Reranker  : jina-reranker-v2-base-multilingual
# Re-checked 2026-09-07: the qwen3-vl-* entries are no longer served. The vision
# role moves to qwen3.8-27b, which is vision-capable and measured at 27.7 % CER
# on the Inzigkofen page set (docs/PIPELINE_CONSEQUENCES.md §1, §6).
GPUSTACK_BASE_URL = _get("GPUSTACK_BASE_URL", "https://gpustack.unibe.ch/v1")
GPUSTACK_API_KEY = _get("GPUSTACK_API_KEY")

# Role-based model routing (team decision 2026-06-26):
#   VISION  → Agent A (HTR) and Agent B (source description)
#   TEXT/LLM→ Agent C (NER), corpus/meta agents, reconciliation, care-flag
#   ORCH    → reserved for the future natural-language / SitL orchestrator (WP1)
GPUSTACK_MODEL_VISION = _get("GPUSTACK_MODEL_VISION", "qwen3.8-27b")
GPUSTACK_MODEL_TEXT = _get("GPUSTACK_MODEL_TEXT", "gpt-oss-120b")
GPUSTACK_MODEL_ORCHESTRATOR = _get("GPUSTACK_MODEL_ORCHESTRATOR", "minimax-m2.7")
ORCHESTRATOR_LLM_ENABLED = _get("ORCHESTRATOR_LLM_ENABLED", "false").lower() == "true"

# Agent F — evidence-grounded questions (#812). SPIRE, the design it follows,
# reports ~505k tokens and ~22 calls per question; on gpt-oss-120b (a reasoning
# model, see GPUSTACK_TEXT_MAX_TOKENS) that needs a ceiling. The agent checks
# both before every call and stops — saying what it did not do — at either.
#: The model Agent F asks; empty = GPUSTACK_MODEL_TEXT. A setting so another
#: model (e.g. minimax-m2.7) can be tried on the same question (#812).
ARGUMENT_MODEL = _get("ARGUMENT_MODEL", "")
ARGUMENT_MAX_TOKENS = int(_get("ARGUMENT_MAX_TOKENS", "300000"))
ARGUMENT_MAX_CALLS = int(_get("ARGUMENT_MAX_CALLS", "12"))
#: Reflection rounds after the first answer. SPIRE caps at two.
ARGUMENT_MAX_ROUNDS = int(_get("ARGUMENT_MAX_ROUNDS", "2"))
#: Passages the binding stage sees. SPIRE samples 8–15.
ARGUMENT_SAMPLE_SIZE = int(_get("ARGUMENT_SAMPLE_SIZE", "12"))
#: Per call. A reasoning model spends part of it before any content.
ARGUMENT_CALL_MAX_TOKENS = int(_get("ARGUMENT_CALL_MAX_TOKENS", "8192"))
#: Characters of the whole document on each side of a hit, for a passage the
#: model is shown (#812): a 200-character search snippet could not tell an
#: endorsement from the charter it is written on.
ARGUMENT_CONTEXT_CHARS = int(_get("ARGUMENT_CONTEXT_CHARS", "600"))

# Retrieval models (planned: hub linking + corpus semantic analysis)
GPUSTACK_MODEL_EMBEDDING = _get("GPUSTACK_MODEL_EMBEDDING", "qwen3-embedding-4b")
GPUSTACK_MODEL_RERANKER = _get("GPUSTACK_MODEL_RERANKER", "jina-reranker-v2-base-multilingual")

# HLS-DHS live linking. The legacy hits4.php endpoint is dead (redirects to 404);
# disabled by default until the current HLS search/LOD API is wired (see issue).
ENABLE_HLS_LOOKUP = _get("ENABLE_HLS_LOOKUP", "false").lower() == "true"
# Local HLS dump used for offline linking (no web calls). JSON: see knowledge_hub/hub.py.
HLS_DATA_PATH = BASE_DIR / _get("HLS_DATA_PATH", "knowledge_hub/data/hls.json")

# ── SwitchDrive (WebDAV ingestion) ───────────────────────────────────────────
# App password: drive.switch.ch → Settings → Security → create app password.
# Official SWITCHdrive WebDAV root (fixed path, no username) per help.switch.ch.
SWITCHDRIVE_URL = _get("SWITCHDRIVE_URL", "https://drive.switch.ch/remote.php/webdav")
SWITCHDRIVE_USER = _get("SWITCHDRIVE_USER", "")
SWITCHDRIVE_PASS = _get("SWITCHDRIVE_PASS", "")
SWITCHDRIVE_REMOTE_DIR = _get("SWITCHDRIVE_REMOTE_DIR", "agentic_historian_hotfolder")

# ── The hot folder as a public share instead of an account (#592) ────────────
# Set these and the ingest authenticates with a **share token**, not as a user:
# no edu-ID account in the path, nothing that dies when an app passcode is
# deleted on some other device, and a historian needs a link rather than an
# account. Unset, the account values above are used, so this is a switch with a
# return ticket.
#
# Deliberately NOT the existing NEXTCLOUD_SHARE_* pair: those name the Laßberg
# corpus share on the GWDG instance, which is mounted and read in place (#487).
# Reusing them would point the hot folder at a 160 GB holding and the holding's
# reader at the mailbox — two jobs #592 says explicitly not to mix again.
SWITCHDRIVE_SHARE_URL = _get("SWITCHDRIVE_SHARE_URL", "")
# Empty is legitimate: a share may have no password. Absence of a password is
# therefore not absence of configuration — see webdav_probe's secret_optional.
SWITCHDRIVE_SHARE_PASS = _get("SWITCHDRIVE_SHARE_PASS", "")

# ── Nextcloud public share (WebDAV ingestion) ────────────────────────────────
# A *public share*, not an account: the share token is the WebDAV username and
# NEXTCLOUD_SHARE_PASS its password (empty for a share without one). See
# utils/nextcloud.py — paste the browser URL, any of Nextcloud's shapes parses.
NEXTCLOUD_SHARE_URL = _get("NEXTCLOUD_SHARE_URL", "")
NEXTCLOUD_SHARE_PASS = _get("NEXTCLOUD_SHARE_PASS", "")
# Subfolder inside the share to ingest ("" = the share root).
NEXTCLOUD_REMOTE_DIR = _get("NEXTCLOUD_REMOTE_DIR", "")

# gpt-oss-120b is a REASONING model: it spends tokens on reasoning_content before
# emitting content. Give text calls a generous budget or content comes back null.
GPUSTACK_TEXT_MAX_TOKENS = int(_get("GPUSTACK_TEXT_MAX_TOKENS", "4096"))

# ── HTR / OCR ────────────────────────────────────────────────────────────────
HTR_QUALITY_THRESHOLD = float(_get("HTR_QUALITY_THRESHOLD", "0.75"))
MAX_RETRIES = int(_get("MAX_RETRIES", "3"))
# Anti-repetition decoding for the HTR VLM call only (#275).  These values are
# passed explicitly by agent_a.dual_pipeline._run_vlm; other vision, text,
# reconciliation, and orchestrator calls keep their existing decoding settings.
VLM_FREQUENCY_PENALTY = float(_get("VLM_FREQUENCY_PENALTY", "0.2"))
VLM_PRESENCE_PENALTY = float(_get("VLM_PRESENCE_PENALTY", "0.0"))
# Add a small additive routing prior from historian feedback to kraken model
# scores (#155). OFF by default → byte-identical scoring; the prior is capped
# below a full script match so it only breaks near-ties.
# Agent B's description is the INPUT to model selection, so its sampling decides
# which engines a page is read with. Free sampling made the same manuscript come
# back as "Kursive", then "Fraktur", then "Gothische Textura" across three runs of
# identical images — three different script families, and three different winning
# model pools (#379). Deterministic by default; raise only for experiments.
# Reuse Agent B's description when the same page images are seen again (#387).
# On by default: it is what makes two runs of the same document comparable at all.
# Off for experiments where a fresh description is the point.
AGENT_B_CACHE = _get("AGENT_B_CACHE", "true").lower() == "true"

AGENT_B_TEMPERATURE = float(_get("AGENT_B_TEMPERATURE", "0.0"))
# Sent when set; backends may ignore it. Temperature 0 is what actually pins the
# output, the seed only helps where the endpoint honours it.
AGENT_B_SEED: int | None = int(_get("AGENT_B_SEED", "0")) or None
# How many pages of a multi-page document Agent B sees, at even intervals with the
# first and last always among them (#771). 1 is the old behaviour: page 1 only.
# 4, not 5: tei's vLLM takes at most four images per prompt, and a five-page call
# was refused and fell back to page 1 in every production run since #771 (#867).
# A backend that names a lower limit in its refusal is asked again with that
# many pages before the fallback to one.
AGENT_B_PAGES = max(1, int(_get("AGENT_B_PAGES", "4")))
# Long side, in pixels, of each page when several go into one call (#771). One
# page alone is sent as it is.
AGENT_B_PAGE_MAX_PX = int(_get("AGENT_B_PAGE_MAX_PX", "1600"))
# Token budget of one Agent B answer. An answer the budget cuts off inside the
# JSON is asked for once more with twice this (#774: four pages per call made
# 4 of 5 answers on saa-0428 break off at 3500, 12.11.2026).
AGENT_B_MAX_TOKENS = int(_get("AGENT_B_MAX_TOKENS", "3500"))
# Which pages those are (#774): "spread" at even intervals (#771), or "typical" —
# the most and the least typical page among them, chosen from page features.
# "spread" until the e-codices bench has measured that "typical" is steadier.
AGENT_B_PAGE_CHOICE = _get("AGENT_B_PAGE_CHOICE", "spread").strip().lower()
# The prompt of Agent B's image-only path (#844): "default", or "material-first"
# — the writing material from the leaf before script and date, and never from the
# date. The e-codices bench (third run, 7.11.2026) never dated below the 13th
# century and called parchment "Papier" exactly where it dated to the 15th.
# "default" until the variant has been measured on e-codices AND on our own
# volumes (docs/EVALUATION_HARNESS.md, "Prompt variants").
AGENT_B_IMAGE_PROMPT = _get("AGENT_B_IMAGE_PROMPT", "default").strip().lower()
# After Agent B, a multi-page order is measured page against page (#773) and a
# change or drift of the hand becomes the computed element ``Schriftverlauf``
# (#777), written to ``<doc>_hand.json`` beside the outputs. Off until the
# e-codices table (``hand_consistency validate``) has shown that the measure
# separates hands — docs/HAND_CONSISTENCY.md.
HAND_CONSISTENCY_HINT = _get("HAND_CONSISTENCY_HINT", "false").lower() == "true"
# A contradiction between the reference collection's suggestion and Agent B's
# script opens Gate 1 (#776) only when this is on. Off until leave_one_out has
# shown the suggestion can stand beside the VLM; the suggestion is shown anyway.
REFERENCE_PINS_GATE = _get("REFERENCE_PINS_GATE", "false").lower() == "true"

ENABLE_ROUTING_PRIOR = _get("ENABLE_ROUTING_PRIOR", "false").lower() == "true"

# ── Multi-engine HTR fusion (#237) ───────────────────────────────────────────
# Fuse all engine candidates (VLM/kraken/TrOCR/PARTY) into a best-fit
# transcription via consensus + bounded LLM arbitration. OFF by default → the
# pipeline keeps the 2-way reconcile behaviour (byte-identical). Strategy:
# "vote" (align+vote+arbitrate) | "llm_merge" (LLM merges the raw texts).
ENABLE_MULTI_ENGINE_FUSION = _get("ENABLE_MULTI_ENGINE_FUSION", "false").lower() == "true"
FUSION_STRATEGY = _get("FUSION_STRATEGY", "vote")
# Measured against ground truth on 187 pages with a VLM and two TrOCRs of
# comparable strength (#416, 29.10.2026, docs/EVALUATION_HARNESS.md): the vote
# lands between the second-worst and the worst candidate, 0.152 against
# 0.106 for the best reader, and loses on 9 pages in 10 even where no reader
# leads by more than two points. Off is the measured default, not a cautious one.
# Agreement gate: when max pairwise CER between candidates is below this threshold,
# skip LLM arbitration and take the consensus directly (cost control).
FUSION_AGREEMENT_CER_THRESHOLD = float(_get("FUSION_AGREEMENT_CER_THRESHOLD", "0.05"))

# Multi-engine ENSEMBLE for grouped/multi-page orders (#272). When ON, each page
# of a grouped order runs ≥ ENSEMBLE_MIN_ENGINES recognitions (VLM + best kraken +
# best TrOCR); if they disagree (max pairwise CER > ENSEMBLE_AGREEMENT_CER) the

# #300: above this max-pairwise-CER the ensemble does NOT merge — it returns the
# best single candidate verbatim. Majority-voting assumes engines err independently
# around a shared signal; at real disagreement there is no shared signal, so the
# vote returns noise. Measured on BAT_664 at 70% CER the fused text was worse than
# the best single engine — TrOCR's good reading with its good parts voted out.
ENSEMBLE_NO_MERGE_CER = float(_get("ENSEMBLE_NO_MERGE_CER", "0.35"))
# ensemble adds the next-ranked kraken/TrOCR model, up to ENSEMBLE_MAX_LOOPS extra
# loops, then fuses. OFF by default → grouped orders keep the VLM-only behaviour.
# Token budget for fusion's arbitration call. The default TEXT model is a REASONING
# model: it spends tokens on reasoning before emitting content, so too small a
# budget returns nothing and the client retries at double — the page pays for both.
# Measured on saa-0428/001r: 4096 returned empty (finish=length), the 8192 retry
# succeeded, and fusion took 51.8s, half of a 104s page (#406). Starting at the
# budget that works removes an attempt that structurally cannot finish.
FUSION_ARBITRATE_MAX_TOKENS = int(_get("FUSION_ARBITRATE_MAX_TOKENS", "8192"))

#: Whether fusion asks an LLM to resolve the columns where candidates disagree.
#: False resolves them with the most-backed reading and makes no call.
#:
#: Default True, which is the behaviour as measured — not an endorsement of it.
#: #406 scored 13 pages of the 2021 Federal Council minutes against ground
#: truth: 4.82 % CER voting alone against 5.01 % arbitrated, identical output on
#: 7 of 13 pages, better on 3 and worse on 3, at 3.7 s a page (42 s on the tei
#: page that opened the issue). That reads as "switch it off", and the reason it
#: is still on is the sample: 13 pages of three CTC candidates are what #416
#: cites for widening the measurement before changing the pipeline, and
#: production fuses three to seven, often with a VLM whose errors are
#: distributed differently — the condition under which voting won on the
#: 150-line sample.
#:
#: `FusionResult.changed` is what makes the decision answerable from real runs:
#: arbitrated slots where the model chose against the vote. Arbitration that
#: never changes anything is an LLM agreeing with a majority at 3.7 s a page.
FUSION_ARBITRATE = _get("FUSION_ARBITRATE", "true").lower() not in ("0", "false", "no")

ENABLE_ENSEMBLE_HTR = _get("ENABLE_ENSEMBLE_HTR", "false").lower() == "true"

# ── V-3 (#289): live progress board in Discord ───────────────────────────────
# Stream the pipeline's PhaseEvents (#288) into ONE editing Discord message
# (progress.format_board, #287). Default OFF → zero behaviour change. The channel
# id is the fallback for background runs (hot-folder / SwitchDrive orders) that
# have no invoking command context; unset → those runs stay log-only.
ENABLE_VERBOSE_PROGRESS = _get("ENABLE_VERBOSE_PROGRESS", "false").lower() == "true"
VERBOSE_PROGRESS_CHANNEL_ID: int | None = int(_get("VERBOSE_PROGRESS_CHANNEL_ID", "0")) or None
# Start with the most promising ENSEMBLE_MIN_ENGINES (VLM + best kraken + best
# TrOCR), then add further candidates while they disagree (#284). Pool depth is
# ENSEMBLE_PER_ENGINE per HTR engine, so the pool is 1 + 2*PER_ENGINE picks;
# MAX_LOOPS caps how many of the extras actually run. Each extra candidate is real
# GPU inference (~30–60 s/model/page) — this is the coverage/cost dial.
# #390: two, not three. Where the first two candidates already agree the third
# buys nothing — the machinery for disagreement is the escalation loop below, and
# it runs whenever they do not. MAX_LOOPS is raised by one in exchange, so a
# disagreeing page reaches exactly the depth it reached before: 3+4 and 2+5 both
# cap at seven picks, and after the first escalation the state is identical to
# the old initial batch. The saving falls entirely on agreeing pages.
ENSEMBLE_MIN_ENGINES = int(_get("ENSEMBLE_MIN_ENGINES", "2"))
ENSEMBLE_PER_ENGINE = int(_get("ENSEMBLE_PER_ENGINE", "3"))
ENSEMBLE_MAX_LOOPS = int(_get("ENSEMBLE_MAX_LOOPS", "5"))
ENSEMBLE_AGREEMENT_CER = float(_get("ENSEMBLE_AGREEMENT_CER", "0.30"))
# #389: the initial batch runs its engine calls concurrently — they are
# independent network calls (ATR gateway / GPUStack), so page latency approaches
# the slowest engine instead of the sum. Bounded because the gateway box is
# shared; 1 restores the sequential behaviour. The feedback loop stays
# sequential — each extra pick is a decision made from the previous results.
ENSEMBLE_CONCURRENCY = int(_get("ENSEMBLE_CONCURRENCY", "3"))
# #402: the escalation loop was 64% of a run and strictly serial — each added
# model waited for the previous one before the code decided whether to add
# another. It now sends this many at a time. Two is the honest compromise the
# issue names: a batch can overshoot when the first pick alone would have
# settled the disagreement, and the wider the batch the more often that happens.
# The overshoot is counted on the result rather than hidden, because an extra
# candidate changes what the Gate-2 card offers (#313). 1 restores the serial
# behaviour exactly.
ENSEMBLE_ESCALATION_BATCH = int(_get("ENSEMBLE_ESCALATION_BATCH", "2"))

# ── ATR gateway (serving-atr-inference on idhefix) ──────────────────────────
# Recognition backend: kraken / TrOCR / party / vllm behind one FastAPI gateway
# (verified contract: GET /health, GET /models, POST /segment, /recognize, /ocr).
# Reachable only from tei on port 8200, gated by a static X-API-Key.
#
# ATR_GATEWAY_URL supersedes the legacy KRAKEN_SERVICE_URL; the latter is kept
# as a backward-compatible fallback so existing .env files keep working.
KRAKEN_SERVICE_URL = _get("KRAKEN_SERVICE_URL", "http://localhost:8765")
ATR_GATEWAY_URL = (_get("ATR_GATEWAY_URL") or KRAKEN_SERVICE_URL).rstrip("/")
# Static shared secret sent as the `X-API-Key` header. Empty = unauthenticated
# (only works against a local/dev gateway that has auth disabled).
ATR_API_KEY = _get("ATR_API_KEY")
# UBELIX, read-only, for the MCP server's ubelix_* tools (#674). An ssh
# destination (user@host or a ~/.ssh/config alias) and a key that UBELIX binds to
# deploy/ubelix-ro/atr-mcp-ro as its forced command. Either empty = the tools say
# they are not configured instead of trying.
ATR_UBELIX_SSH_HOST = _get("ATR_UBELIX_SSH_HOST", "")
ATR_UBELIX_SSH_KEY = _get("ATR_UBELIX_SSH_KEY", "")
# How long to wait for one gateway call. Must not be TIGHTER than the gateway's
# own engine budget (300s, HTTPEngineClient in serving-atr-inference), or we hang
# up on work the gateway is still doing and record a phantom "timed out" for an
# engine that was about to answer. That is exactly what happened to
# trocr-medieval-escriptmask on 2026-07-16: the old hardcoded 120s expired while
# the gateway ran a cold model load plus ~4s/line across a full page — the engine
# itself is healthy and answers a line in ~7s.
ATR_HTTP_TIMEOUT = float(_get("ATR_HTTP_TIMEOUT", "300"))
# Announce training outcomes and unexplained GPU memory into a channel (#418).
# Default OFF and no channel: a watcher that posts somewhere nobody chose is a
# watcher that gets muted, and muting it removes the pull commands' value too.
# Set both to switch it on.
ATR_WATCH_CHANNEL_ID: int | None = int(_get("ATR_WATCH_CHANNEL_ID", "0")) or None
ENABLE_ATR_WATCH = (_get("ENABLE_ATR_WATCH", "false").lower() == "true"
                    and ATR_WATCH_CHANNEL_ID is not None)
# How often to look. A training run is measured in hours, so this is not a
# latency problem; five minutes keeps the gateway quiet and still catches a
# failure long before anybody would have thought to ask.
ATR_WATCH_INTERVAL_S = float(_get("ATR_WATCH_INTERVAL_S", "300"))
# Prefixed to the announcements that warrant interrupting someone — a failed run,
# or memory nothing accounts for. Discord only pushes to a phone reliably when the
# message mentions the reader, so without this the watcher reaches a laptop and
# not a pocket. Raw mention syntax, because a user and a role differ: "<@123…>"
# for a person, "<@&123…>" for a role. Empty = never mention, and then a failure
# is something you find when you next look at the channel.
ATR_WATCH_MENTION = _get("ATR_WATCH_MENTION", "").strip()
# NB: defined below, next to DATA_DIR — it does not exist yet at this point.

# ── Hot Folder ───────────────────────────────────────────────────────────────
ENABLE_HOT_FOLDER_WATCH = _get("ENABLE_HOT_FOLDER_WATCH", "true").lower() == "true"
HOT_FOLDER = BASE_DIR / _get("HOT_FOLDER", "data/hot_folder")
PROCESSED_FOLDER = BASE_DIR / _get("PROCESSED_FOLDER", "data/hot_folder/processed")
AUTO_RESUME_AFTER_GATE = _get("AUTO_RESUME_AFTER_GATE", "false").lower() == "true"
HOT_FOLDER_DEBOUNCE_SEC = float(_get("HOT_FOLDER_DEBOUNCE_SEC", "2.0"))
WATCHED_EXTENSIONS = frozenset(
    e.strip().lower() for e in _get("WATCHED_EXTENSIONS", ".jpg,.jpeg,.png,.tif,.tiff,.pdf").split(",")
    if e.strip()
)

# ── Datenverzeichnisse ───────────────────────────────────────────────────────
DATA_DIR = BASE_DIR / "data"

# #491 L3: before the vote, a cell's scorer (character n-gram on edition text,
# training-atr-models#110) vetoes the candidates that sit more than
# FUSION_VETO_MARGIN bits/char above the page's best candidate. A veto, never a
# ranking: the pre-experiment in #491 shows the n-gram scoring the broken fusion
# of #298 *best*. OFF until L2 (Kendall τ against the Federal Council minutes,
# on asteraix) has calibrated the margin.
FUSION_SCORER_VETO = _get("FUSION_SCORER_VETO", "false").lower() in ("1", "true", "yes")
# Directory of `*.scorer.json` artefacts, one per cell, as `CharNgramScorer.save`
# writes them on the training host; read by `scorer_reader.ScorerMatrix`.
FUSION_SCORER_DIR = _get("FUSION_SCORER_DIR", str(DATA_DIR / "scorers"))
# Calibrated 14.11.2026 (training-atr-models scripts/calibrate_veto_margin.py,
# 231 lines × 8 VLM-XIX arms, generic de scorer): at 2.5 bits/char the veto
# loses 0.6 % of the plausible readings (CER < 0.3), removes 12 % of the garbage
# (CER ≥ 0.5) and vetoes the line's best reading on 0.9 % of the lines; the
# earlier 1.5 lost 2 % and hit the best reading on 3.5 % of the lines. The arms
# are one model, so the garbage there is that model's hard lines, not another
# engine's gibberish (#298: kraken +1.7 and +3.2 above TrOCR) — the gain is a
# floor, the cost is the measured one. docs/SCORER_VETO.md has the table.
# Re-measured 24.11.2026 on an external reference (training-atr-models#430: the
# 2,751 Federal Council lines, no shared document with either scorer, read by
# eight models of four engines — VLM lines and pages, kraken, TrOCR): at 2.5 the
# veto hit the line's best reading on 1.5 % of the lines, over the 1 % rule; at
# 3.0 it loses 1.0 % of the plausible readings, removes 30 % of the garbage and
# hits the best reading on 0.9 %. Hence 3.0. On the #298 trace nothing changes:
# kraken-mccatmus (+3.31) still falls, kraken-catmus (+2.16) still stays.
FUSION_VETO_MARGIN = float(_get("FUSION_VETO_MARGIN", "3.0"))
# What the ATR watcher has already announced (#418), see above.
ATR_WATCH_STATE = DATA_DIR / "atr_watch.json"

# ── Training watch (#363) ────────────────────────────────────────────────────
#: How often each watched training run is asked about. A stage boundary is worth
#: knowing about within the minute; a training step is not. The trainer runs one
#: job at a time, so this is a handful of requests an hour.
#:
#: No channel and no enable flag, unlike the two watchers above: every watched
#: run carries the channel it was started in, so there is nothing to choose and
#: nothing to get wrong, and with an empty registry the loop is a sleep.
TRAIN_WATCH_INTERVAL_S = float(_get("TRAIN_WATCH_INTERVAL_S", "60"))

# ── Credential watch (#589) ──────────────────────────────────────────────────
#: Poll interval for the mailbox-credential watcher. Hourly: an App Passcode
#: does not break every minute, and the cost of noticing an hour late is far
#: below the two hours the unwatched 401 of 2026-10-09 actually cost.
CREDENTIAL_WATCH_INTERVAL_S = float(_get("CREDENTIAL_WATCH_INTERVAL_S", "3600"))

# ── Corpus batch runner (R2, #392) ───────────────────────────────────────────
#: Documents in flight at once. Conservative, because the gateway serves one
#: model at a time on one GPU, so more workers than this mostly queue inside it;
#: `--workers` overrides per run.
BATCH_WORKERS = int(_get("BATCH_WORKERS", "2"))
#: Attempts before a document goes to the manifest's dead letter and the run
#: carries on without it.
BATCH_MAX_ATTEMPTS = int(_get("BATCH_MAX_ATTEMPTS", "3"))
#: Documents per publish commit in a batch run (#394). 0 = once at the end of
#: the run, which is the per-order case and the fewest Action runs. A positive
#: number publishes every N documents, so a long run shows up in the catalogue
#: as it goes instead of only at the end — at the cost of one index rebuild per
#: commit.
BATCH_PUBLISH_EVERY = int(_get("BATCH_PUBLISH_EVERY", "0"))
#: Where the watcher announces. Empty = the watcher does not run, which is right
#: for any host that is not the one doing the ingesting.
CREDENTIAL_WATCH_CHANNEL_ID: int | None = (
    int(_get("CREDENTIAL_WATCH_CHANNEL_ID", "0")) or None)
ENABLE_CREDENTIAL_WATCH = CREDENTIAL_WATCH_CHANNEL_ID is not None
TRANSCRIPTIONS_DIR = DATA_DIR / "transcriptions"
DESCRIPTIONS_DIR = DATA_DIR / "descriptions"
OUTPUTS_DIR = DATA_DIR / "outputs"
# Where a Nextcloud share is mirrored to (utils/nextcloud.py). Kept apart from the
# hot folder on purpose: the hot folder is watched and consumed, and a mirror of a
# share is neither — it is the corpus a batch reads repeatedly, once per model.
NEXTCLOUD_STAGING_DIR = Path(_get("NEXTCLOUD_STAGING_DIR", str(DATA_DIR / "nextcloud")))
# Per-request timeout for the share's WebDAV calls. httpx defaults to 5 s, which
# webdav4 inherits, and a PROPFIND over a folder of several hundred scans does not
# finish in five seconds on a server that stats each entry — the walk died on one
# after nine minutes of work (2026-09-15). This is a directory listing budget, not
# a transfer budget: downloads stream and are not covered by it.
NEXTCLOUD_TIMEOUT = float(_get("NEXTCLOUD_TIMEOUT", "120"))
# How often a listing that times out is tried again before the walk gives up. A
# slow directory is usually slow once; a directory that fails three times is a
# problem worth stopping for, because silently skipping it would mean a corpus
# quietly missing pages.
NEXTCLOUD_LS_ATTEMPTS = int(_get("NEXTCLOUD_LS_ATTEMPTS", "3"))

#: How long a cached share listing stays usable, in seconds. 0 disables it.
#:
#: The enumeration is one PROPFIND per folder — 24 minutes for this share's 1000
#: folders, measured three times on 2026-09-21 — and it runs before a batch reads
#: a single page, at every start. For a 25-page smoke run that is more waiting
#: than work, and a resumed run pays it again for a list it already had.
#:
#: **Forty-eight hours, not twelve.** Twelve was calibrated against the material —
#: a scanning project's output folder, where pages arrive in batches days apart —
#: and not against our own runs, which is the mistake. A corpus run over this share
#: takes 10 to 13 hours; it has to be restarted at least once; and the restart then
#: lands just past the expiry of the listing its own first attempt wrote. Measured
#: three times:
#:
#:   2026-09-24 08:56  restart 13.1 h after the walk — expired by one hour
#:   2026-10-01 19:43  a THREE-page smoke run spent 24 minutes enumerating
#:
#: A cache whose lifetime is shorter than the job it serves is a cache that is
#: always cold exactly when it is needed. Two days outlives any single run and any
#: same-evening restart.
#:
#: The cost of being wrong is unchanged and still bounded: a page added since the
#: listing is simply not read until the cache expires, `--no-listing-cache` forces
#: a fresh walk, and a walk that skipped an unreadable folder is never cached at
#: all (see utils/nextcloud.WalkState).
NEXTCLOUD_LISTING_TTL_S = float(_get("NEXTCLOUD_LISTING_TTL_S", str(48 * 3600)))

#: Where harvested ground truth lives. One root, so an MCP caller names a harvest
#: rather than a path and cannot reach outside it — the same containment rule the
#: run names follow, and for the same reason: the server is reachable with a bearer
#: token and that validation is what stands between the token and the box.
GT_ROOT = Path(_get("GT_ROOT", str(DATA_DIR / "gt")))

#: Convert archival scans to a JPEG working copy as they are mirrored. The
#: Lassberg digitisations are uncompressed TIFF — 25 MB a page, ~160 GB for the
#: share against the 92 GB tei has — and the first full pull filled the disk at
#: page 899. Full resolution is kept; only the encoding changes.
NEXTCLOUD_CONVERT = _get("NEXTCLOUD_CONVERT", "true").lower() not in ("0", "false", "no")

#: Where working copies of pages read off a **mounted** share are kept.
#:
#: Mirroring the share to tei is no longer the plan: the GWDG Nextcloud is
#: mounted and the corpus read in place, which removes the copy and its 160 GB
#: but makes every page open a network transfer of an uncompressed 25 MB TIFF.
#: With a cache directory set, each page crosses the network once and every later
#: read — a retry, the next model's pass, a re-run — is local. Empty = no cache,
#: pages are read where they are, which is right for a corpus already on disk.
ATR_PAGE_CACHE = Path(_get("ATR_PAGE_CACHE", "")) if _get("ATR_PAGE_CACHE", "") else None

#: Where the cache is when nobody names one — ``ATR_PAGE_CACHE`` if it is set,
#: and this path otherwise.
#:
#: **One answer, because three rounds went into having two.** `cache_dir_for` on
#: the MCP path already fell back here, so a `dav:` run started from a session
#: worked; the CLI had no fallback and refused the same run with "dav: sources
#: need --cache-dir". `export-hf` had no fallback either, so the runbook told
#: people to pass `"$ATR_PAGE_CACHE"` — and on 2026-10-03 that shell variable was
#: set but not exported, naming a different directory that happened to hold
#: images, which produced 357 "no image" lines and two wrong diagnoses before the
#: right one.
#:
#: A cache nobody configured is still a cache. What must not differ is *which*
#: directory each entry point thinks it is.
#:
#: A function rather than a constant, because a constant is computed once at import
#: and then stops reading `DATA_DIR` — five tests that move the data directory
#: caught that immediately, and they were right to: a derived value that ignores
#: what it is derived from is the same trap as a key that ignores where its file is.
def page_cache_dir() -> Path:
    """Where the page cache is, for every entry point that needs to know."""
    return ATR_PAGE_CACHE or (DATA_DIR / "page_cache")

#: A cold tier for the page cache, on the research share. Empty = nothing
#: changes, which is the default and right for any host but tei.
#:
#: tei has 92 GB and no buffer: the page cache grew 3.8 GB to 9.6 GB on
#: 24.09.2026 and took `/` from 65 to 74 per cent. Since then a daily job moves
#: anything older than two days to the share (tei-vm-sanity#7), paths preserved,
#: with a verified copy before the delete. But `fetch` looked in exactly one
#: directory, so a moved entry was a miss and the next pass re-fetched the 25 MB
#: TIFF and converted it again — the eviction bought disk and no second life for
#: the working copies, which is what the cache is for (#487).
#:
#: The numbers that make the difference: a working copy is about 1.5 MB against
#: the original's 25 MB, and the share reads at 410 MB/s. Bringing a page back
#: is roughly an order of magnitude cheaper than making it again.
ATR_PAGE_CACHE_ARCHIVE = (
    Path(_get("ATR_PAGE_CACHE_ARCHIVE", ""))
    if _get("ATR_PAGE_CACHE_ARCHIVE", "") else None)

#: The project's root on the research share, for the MCP's ``research_list``
#: and ``import_ground_truth`` (#687). Empty = the tools say they are not
#: configured instead of trying. On tei: ``/mnt/wbkolleg_dh_1/Projekt_Lassberg``.
#:
#: One root, so a caller names a path *relative to it* and can reach nothing
#: beside it — the research share also holds other projects and the page
#: cache's cold tier, and the containment rule here is the same one that keeps
#: ``keys_from`` a name. The HTR training project keeps its ground truth and
#: its train/dev/eval manifests under this root; the manifests name files by
#: the mount point of the machine that wrote them (``/storage/research/…``),
#: which is why the import maps paths onto this root rather than opening them.
ATR_RESEARCH_DIR = (
    Path(_get("ATR_RESEARCH_DIR", ""))
    if _get("ATR_RESEARCH_DIR", "") else None)

#: Where ground-truth trees too large for the code checkout live (#710): the
#: BLB's 2,704 pages were 7.75 GB, and a tree that size belongs on the research
#: mount, not under ``VLM_TEST_ROOT`` beside the code. `upload_hf` names a tree
#: here as ``datasets:<name>`` — a name, like every other root, never a path.
#: On tei ``/mnt/wbkolleg_dh_1/tei/datasets``. Unset: the prefix is refused.
ATR_DATASETS_DIR = (
    Path(_get("ATR_DATASETS_DIR", ""))
    if _get("ATR_DATASETS_DIR", "") else None)

#: Where `pagexml-hf` may stage an upload: the `datasets` cache for the Arrow
#: files it builds and maps, and TMPDIR for the parquet shards — about three
#: times the tree (25.10.: the 7.75 GB BLB tree filled tei's local disk at page
#: 1280 of 2704, twice). Unset: ``ATR_DATASETS_DIR/_hf_scratch`` for a tree
#: under that root, the library defaults for anything else.
ATR_HF_SCRATCH = Path(_get("ATR_HF_SCRATCH", "")) if _get("ATR_HF_SCRATCH", "") else None

#: Where the Arrow files of such an upload go — the dataset `pagexml-hf` builds
#: and the copy it maps — when the parquet shards are staged elsewhere. **Local
#: disk**, not the mount: Arrow reads its files memory-mapped, and on the CIFS
#: mount the map step was killed (SIGKILL) at its first batch on 25.10.,
#: after the build had run through. Two copies of the tree must fit here; the
#: shards, the third, go to ``ATR_HF_SCRATCH``. Under the data directory, the
#: one local path the MCP server's unit may write.
ATR_HF_ARROW_CACHE = Path(_get("ATR_HF_ARROW_CACHE", str(DATA_DIR / "hf_arrow_cache")))

#: The memory a heavy MCP job (`upload_hf`, `oai_gt_import` build) gets in its
#: own systemd user unit (#737), in systemd's notation. Its own budget instead
#: of the server's MemoryMax=200M, which killed an upload — and the server
#: with it — on 25.10. 2G is the floor `upload-hf` itself demands for a tree
#: over 1 GB (`hf_export.MEMCG_FLOOR`); tei has 3 GB, shared with the bot.
ATR_JOB_MEMORY_MAX = _get("ATR_JOB_MEMORY_MAX", "2G")

#: Where, under ``ATR_RESEARCH_DIR``, a run's readings are exported as text for
#: the HTR training project (#688): ``export_run_share`` writes
#: ``<ATR_RESEARCH_DIR>/<this>/<run>/``. Relative to the project root on
#: purpose — the same containment as the import, and a second absolute path
#: would be a second thing to keep in step with the first.
ATR_RESEARCH_EXPORT_SUBDIR = _get("ATR_RESEARCH_EXPORT_SUBDIR", "HTR/VLMs").strip("/")

#: Where the share is mounted read-only. A batch may read pages from here as
#: well as from the mirror: it *is* the corpus now, and the MCP path's
#: containment check has to know that or every run over the mount is refused.
#: Set it to "" on a host with no mount.
ATR_MOUNT_DIR = Path(_get("ATR_MOUNT_DIR", "/mnt/gwdg")) if _get("ATR_MOUNT_DIR", "/mnt/gwdg") else None

# ── Batch ATR (atr_batch.py) ─────────────────────────────────────────────────
# Root for model-comparison runs: <VLM_TEST_ROOT>/<run>/<model id>/.
VLM_TEST_ROOT = Path(_get("VLM_TEST_ROOT", str(DATA_DIR / "vlm_test")))
# Pages in flight per model. Default 1: the gateway already recognises the lines
# of one page ~6 at a time, so a second page in flight queues against the same
# GPU rather than using an idle one, and it makes a failure harder to attribute.
# Raise it only for engines that leave the GPU idle between lines.
ATR_BATCH_PAGE_CONCURRENCY = max(1, int(_get("ATR_BATCH_PAGE_CONCURRENCY", "1")))
# Retries for a page-level failure (timeout / 5xx), with exponential backoff.
# A 4xx is never retried — it means the request itself is wrong, and repeating it
# just burns the budget before the model-level abort that should follow.
ATR_BATCH_RETRIES = max(0, int(_get("ATR_BATCH_RETRIES", "2")))

# ── HuggingFace (optional) ───────────────────────────────────────────────────
HF_TOKEN = _get("HF_TOKEN", "")
# The `hf` command line, for uploading a dataset card when `huggingface_hub` is
# not importable from this venv (#691). On tei it lives in the pagexml-hf venv:
# /opt/pagexml-hf/bin/hf. A bare name is looked up on PATH.
HF_CLI = _get("HF_CLI", "hf")

# ── Voyant (optional) ────────────────────────────────────────────────────────
# Self-hosted Voyant instance (see README "Voyant Tools — Integration").
# Reads VOYANT_API_URL; the legacy misspelled name is kept as a fallback.
VOYANT_API_URL = _get("VOYANT_API_URL", _get("Voyant_API_URL", "https://tei.dh.unibe.ch/voyant"))
# SEC-12 (#583): /agent_d can upload up to 50k chars of corpus text to Voyant and
# post a publicly shareable `?corpus=` link. On an open server that risks sending
# unpublished or licensed transcriptions to a third-party service, so the upload
# is OFF by default and must be enabled deliberately — only for corpora that are
# cleared for publication.
ENABLE_VOYANT_UPLOAD = _get("ENABLE_VOYANT_UPLOAD", "false").lower() == "true"

# ── Agent E: Meta Agent ──────────────────────────────────────────────────────
META_REPORT_PATH = OUTPUTS_DIR / "meta_report.md"
META_LOG_PATH = OUTPUTS_DIR / "meta_agent_log.json"

# ── HITL Feedback Logging (#154) ─────────────────────────────────────────────
FEEDBACK_DIR = DATA_DIR / "feedback"
ROUTING_LOG_PATH = FEEDBACK_DIR / "routing.jsonl"
# Candidate voting (#290): one or many historians vote on which transcription wins.
# VOTING_MIN_VOTES=1 keeps today's Gate-2 behaviour (a single click decides); raise
# it to require consensus before a winner is applied.
VOTES_LOG_PATH = FEEDBACK_DIR / "votes.jsonl"
# #332: historian selections recorded as PREFERENCES (chosen ≻ the alternatives that
# were offered), not as a reference text. A Gate-2 selection is the closest of the
# options we produced, never ground truth — see #326/#336 — so this log carries
# comparisons, never the chosen text.
PREFERENCES_LOG_PATH = FEEDBACK_DIR / "preferences.jsonl"
# Local, per-deployment salt for pseudonymising voter ids. Never commit it; never
# publish a raw Discord id. Created on first use if absent.
PSEUDONYM_SALT_PATH = FEEDBACK_DIR / ".pseudonym_salt"
VOTING_MIN_VOTES = int(_get("VOTING_MIN_VOTES", "1"))

# ── Knowledge Hub ────────────────────────────────────────────────────────────
KH_DIR = BASE_DIR / "knowledge_hub" / "data"
# Active Knowledge-Hub backend (#26). "json" = the local KnowledgeHub store; a
# QLEVER triple-store backend (WP4) is selected here without touching agents.
KH_BACKEND = _get("KH_BACKEND", "json")
# The public SPARQL endpoint over the Bestandsgraph (KG-4 #330, KG-11 #654).
# Empty = none: /sparql then answers from the built corpus Turtle in-process.
# Set, the canned queries are sent there and the answer names the endpoint.
KG_SPARQL_ENDPOINT = _get("KG_SPARQL_ENDPOINT", "")


def ensure_dirs():
    """Erstellt alle Datenverzeichnisse, falls nicht vorhanden."""
    for d in [
        HOT_FOLDER,
        PROCESSED_FOLDER,
        TRANSCRIPTIONS_DIR,
        DESCRIPTIONS_DIR,
        OUTPUTS_DIR,
        FEEDBACK_DIR,
        KH_DIR,
    ]:
        d.mkdir(parents=True, exist_ok=True)


def check_config() -> list[str]:
    """Konfigurationsprobleme, die den Start betreffen — leere Liste = in Ordnung.

    Fehlende Pflicht-Tokens **und** Werte, die noch Platzhalter sind. Ein
    Platzhalter ist der schlimmere der beiden Fälle: er ist gesetzt, er ist
    truthy, und er scheitert erst am anderen Ende eines Netzwerkaufrufs mit einer
    Fehlermeldung über den Server.
    """
    missing = []
    if not DISCORD_BOT_TOKEN:
        missing.append("DISCORD_BOT_TOKEN")
    if not GPUSTACK_API_KEY:
        missing.append("GPUSTACK_API_KEY")
    # KRAKEN_SERVICE_URL is optional — kraken falls back to local CLI if not set
    missing += [f"{key}: {why}" for key, why in sorted(unfilled_secrets().items())]
    return missing
