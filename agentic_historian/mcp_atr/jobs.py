"""
mcp_atr/jobs.py — start a batch from a request, and answer "how far is it".

An MCP call has to return in seconds; an ATR run over a few hundred pages takes
hours. So a tool cannot *be* the run — it can only start one and hand back a
handle. Everything here exists for that gap:

* **Detached children.** A job is started with ``start_new_session=True`` and
  keeps running when the MCP server is restarted or redeployed. The server is a
  door, not a supervisor.

  That takes ``KillMode=process`` in the unit as well, and it is not obvious why:
  ``start_new_session`` gives the child its own session and process group, but
  leaves it in the service's **cgroup**, and the cgroup is what systemd kills by.
  Under ``mixed`` a restart takes every running job with it — an 18-minute share
  walk on 2026-09-15 is how that was found.
* **State on disk, not in memory.** A restarted server must still be able to
  answer about jobs it did not start. Everything needed lives in the job
  directory, and progress is read from the run's own output, which
  ``atr_batch`` already treats as its state.
* **Fixed argv.** No shell anywhere on this path. A tool's arguments are
  validated against a charset and a root directory and then placed into a list
  that ``subprocess`` hands to ``execve``. A remote caller can choose *which*
  corpus and *which* models; it can never choose a command.

The last point is the reason this module is separate from ``server.py`` and has
its own tests. The server is exposed to the public internet behind a bearer
token; the validation below is what stands between that token and the box.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Sequence

import config
from run_layout import page_files, read_lease
from utils import nextcloud

__all__ = [
    "JobError",
    "Job",
    "MODEL_RE",
    "RUN_RE",
    "jobs_root",
    "validate_run",
    "validate_models",
    "resolve_source",
    "cache_dir_for",
    "batch_argv",
    "resolve_gt_file",
    "resolve_keys_file",
    "resolve_letters_file",
    "pull_argv",
    "start",
    "status",
    "read_log",
    "list_jobs",
    "run_progress",
    "list_outputs",
    "read_outputs",
    "start_and_peek",
    "stop",
]


class JobError(ValueError):
    """A request that must not be turned into a process."""


#: A run name becomes a directory under ``VLM_TEST_ROOT``. Anchored, bounded,
#: and without ``/`` or ``.`` sequences, so it cannot climb out of that root.
RUN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

#: Gateway model ids: ``qwen3vl-german-xix-v1``, ``kraken-fondue_gd_v2``,
#: ``qwen3.5-4b-german-xix-v1``. Colons are allowed because engine-qualified ids
#: exist; nothing else is.
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")

#: A folder inside the share. Not a path on this machine, so the containment
#: check does not apply — but it becomes part of an argv, and ``..`` in it would
#: be a request to climb out of the folder the caller named. Spaces are allowed
#: because this share has them ("wlb stuttgart").
DAV_FOLDER_RE = re.compile(r"^(?!.*\.\.)[\w .\-/]{0,255}$")

#: How many models one request may ask for. Each is a full pass over the corpus;
#: a list of forty is a mistake or an attack, never an intention.
MAX_MODELS = 8

#: Caps on one read of a run's transcriptions. A page of Kurrent is a couple of
#: kilobytes, so ten pages travel comfortably — but a caller can name a run of
#: several thousand, and the answer would then be neither carryable by the broker
#: nor readable by anyone. Paged instead, with the remainder stated rather than
#: silently dropped: an answer that stops without saying so is the same failure
#: as a transcription that stops at the token ceiling and looks complete.
MAX_READ_PAGES = 25
#: Readings a single comparison may span. Every pair is measured, so the work
#: grows quadratically: six runs are fifteen pairs. The cap is a guard against a
#: caller asking for an hour of edit distance in a call that must answer in
#: seconds, not a statement about how many readings are useful.
MAX_COMPARE_RUNS = 6
MAX_PAGE_CHARS = 20_000
READ_BUDGET_CHARS = 150_000

#: Keys listed in one inventory. Past this the count is still exact; the names
#: are not all there, and the reply says so.
MAX_LISTED_KEYS = 500


def jobs_root() -> Path:
    """Where job directories live. One per job, named by job id."""
    root = config.DATA_DIR / "mcp_jobs"
    root.mkdir(parents=True, exist_ok=True)
    return root


# ── validation ───────────────────────────────────────────────────────────────

def validate_run(run: str) -> str:
    run = (run or "").strip()
    if not RUN_RE.match(run):
        raise JobError(
            f"invalid run name {run!r} — letters, digits, dot, dash and underscore "
            "only, starting with a letter or digit, at most 64 characters"
        )
    return run


def validate_models(models: Sequence[str] | str) -> list[str]:
    if isinstance(models, str):
        models = [m for m in models.split(",")]
    cleaned = [m.strip() for m in models if m and m.strip()]
    if not cleaned:
        raise JobError("no models given")
    if len(cleaned) > MAX_MODELS:
        raise JobError(f"{len(cleaned)} models requested; at most {MAX_MODELS}")
    for m in cleaned:
        if not MODEL_RE.match(m):
            raise JobError(f"invalid model id {m!r}")
    return cleaned


def _roots() -> list[Path]:
    """Directories a batch may read pages from.

    The staging area the share is mirrored into, the comparison root — because
    re-reading a previous run's source is legitimate — and the read-only mount,
    which since the share outgrew tei's disk is where the corpus actually lives.
    Nothing else on the machine is a corpus.

    The mount is included whether or not anything is mounted there: an empty
    directory yields no pages and says so, which is a better error than "outside
    the corpus roots" for a path the runbook tells people to use.

    **And the page cache**, which on 2026-10-02 was the difference between
    measuring eight models and waiting for somebody else's server. The GWDG share
    answered 500 to every PROPFIND, both URL forms, and ``ATR_MOUNT_DIR`` was an
    empty directory — so neither route to the pages worked, while some 6700 of
    them sat on local disk as JPEG working copies and could not be named as a
    source.

    It belongs here on its own merits, not only as a fallback. The cache is keyed
    by each page's path relative to the corpus root, so it mirrors the share's
    structure and a page read from it gets the **same key** it would have from the
    share or the mount — which is the property that lets one corpus be read partly
    one way and partly another. It is also, like ``VLM_TEST_ROOT``, a directory
    this stack wrote itself, so admitting it widens nothing: a caller could
    already read every page of it through the runs it produced.

    **And the cache's cold tier** (#686), for every one of those reasons and one
    more. A daily job moves working copies older than two days from the cache
    to the research share, paths preserved (#487), so on any given day the
    cache holds the last two days and the cold tier holds the corpus — on
    2026-10-22, 0 pages against 6783. That day a dry run over ``dav:`` began
    the full walk of the share (listing cache expired) and died twelve minutes
    in on a folder that answered 404, while every page it was going to read sat
    in the cold tier under the same relative path, hence the same key. The run
    went ahead from the CLI, which has no containment check; from a session it
    was refused by this function. A directory this stack wrote, keyed like the
    share, readable through the runs already: the same case as the cache,
    which is why it is the same list.
    """
    roots = [Path(config.NEXTCLOUD_STAGING_DIR).resolve(),
             Path(config.VLM_TEST_ROOT).resolve()]
    if config.ATR_MOUNT_DIR:
        roots.append(Path(config.ATR_MOUNT_DIR).resolve())
    if config.ATR_PAGE_CACHE:
        roots.append(Path(config.ATR_PAGE_CACHE).resolve())
    if config.ATR_PAGE_CACHE_ARCHIVE:
        roots.append(Path(config.ATR_PAGE_CACHE_ARCHIVE).resolve())
    return roots


def cache_dir_for(source) -> Optional[Path]:
    """Where working copies of pages read from ``source`` belong, if anywhere.

    A configured ``ATR_PAGE_CACHE`` wins. A ``dav:`` source **must** have one:
    it is the only copy of a page that ever lands on this disk, and the runner
    refuses the run without it. A source under the mount gets one anyway —
    reading a page there is a 25 MB network transfer, a batch opens every page at
    least once per model, and there is no situation in which paying that twice is
    what the caller wanted. A source already on local disk gets none, since it
    would only duplicate files.

    **The cache is never its own cache.** Now that it can be named as a source
    (see :func:`_roots`), the unconditional ``ATR_PAGE_CACHE`` below would have
    handed a run reading *from* the cache the same directory to write working
    copies *into* — each pass re-encoding a JPEG onto the file it just read, one
    generation of quality per model. A page that is already a local working copy
    needs no working copy.

    **The cold tier does get one** (#686), and it is not the re-encoding case:
    its pages are JPEG working copies, and a JPEG source is byte-copied into the
    cache, never converted (`CONVERTIBLE_SUFFIXES` has no JPEG). What the copy
    buys is the same thing it buys for the mount — the cold tier is on the
    research share, 1.5 MB a page over CIFS, and a batch opens every page once
    per model. The copies land under the cache's root tag for the archive
    (#663), a day or two later the eviction job carries them back to the share
    under that tag, and that duplication — a few MB per page read this way —
    is the known cost.
    """
    cache = Path(config.ATR_PAGE_CACHE).resolve() if config.ATR_PAGE_CACHE else None
    if cache is not None and not isinstance(source, str):
        if source == cache or source.is_relative_to(cache):
            return None
    if config.ATR_PAGE_CACHE:
        return Path(config.ATR_PAGE_CACHE)
    if isinstance(source, str):                     # dav:<folder>
        return Path(config.page_cache_dir())
    if config.ATR_MOUNT_DIR:
        mount = Path(config.ATR_MOUNT_DIR).resolve()
        if source == mount or source.is_relative_to(mount):
            return Path(config.page_cache_dir())
    if config.ATR_PAGE_CACHE_ARCHIVE:
        archive = Path(config.ATR_PAGE_CACHE_ARCHIVE).resolve()
        if source == archive or source.is_relative_to(archive):
            return Path(config.page_cache_dir())
    return None


#: A path inside the research project's root. Relative, never climbing out,
#: and the character set the HTR project's folder names actually use:
#: ``done_K 2911,17_9985431`` has a space and a comma, the holdings have
#: parentheses ("Donaueschingen (via UB Freiburg)").
RESEARCH_PATH_RE = re.compile(r"^(?!.*\.\.)(?!/)[\w .,()\-/]{1,400}$")


def research_root() -> Path:
    """The research project's root, or a `JobError` saying how to set it."""
    if not config.ATR_RESEARCH_DIR:
        raise JobError(
            "ATR_RESEARCH_DIR is not set — it is the project's root on the "
            "research share (on tei /mnt/wbkolleg_dh_1/Projekt_Lassberg), and "
            "without it there is nothing to list or import")
    root = Path(config.ATR_RESEARCH_DIR)
    if not root.is_dir():
        raise JobError(f"ATR_RESEARCH_DIR {root} is not a directory — is the "
                       f"research share mounted?")
    return root


def research_path(rel: str) -> Path:
    """A file or folder under the research root, by relative path.

    Validated by pattern and then by containment on the **resolved** path, so a
    symlink inside the project that points beside it is refused by the same
    check that refuses ``..`` — the rule `resolve_source` states, applied to a
    second root.
    """
    rel = (rel or "").strip().strip("/")
    if rel and not RESEARCH_PATH_RE.match(rel):
        raise JobError(
            f"invalid research path {rel!r} — letters, digits, spaces, dots, "
            "commas, parentheses, dashes, underscores and '/' only, relative to "
            "the project root, no '..'")
    root = research_root().resolve()
    path = (root / rel).resolve() if rel else root
    if path != root and not path.is_relative_to(root):
        raise JobError(f"{rel!r} resolves outside the research root")
    return path


def research_list(folder: Optional[str] = None, limit: int = 500) -> dict:
    """What is under a folder of the research project, with sizes (#687).

    Synchronous: one ``listdir`` over CIFS, not a walk. ``limit`` caps the
    entries and the reply says when it did, because a folder of 6000 scans is
    a listing nobody asked to read in full.
    """
    path = research_path(folder or "")
    if not path.is_dir():
        raise JobError(f"no folder {folder!r} under the research root")
    entries = []
    for p in sorted(path.iterdir(), key=lambda p: p.name):
        try:
            st = p.stat()
        except OSError:
            continue
        entries.append({"name": p.name,
                        "type": "dir" if p.is_dir() else "file",
                        "bytes": None if p.is_dir() else st.st_size})
    truncated = len(entries) > limit
    return {"ok": True, "root": str(research_root()), "folder": folder or "",
            "entries": entries[:limit], "count": len(entries),
            "truncated": truncated}


def _manifest_relative(line: str, root: Path) -> Optional[str]:
    """The path a manifest line names, relative to the research root.

    The manifests are written on another machine, where the same share is
    mounted elsewhere (``/storage/research/wbkolleg_dh_1/Projekt_Lassberg/…``
    against ``/mnt/wbkolleg_dh_1/Projekt_Lassberg`` here). What both spellings
    share is the project folder's name, so the path is cut after its last
    occurrence of ``/<root.name>/``. A relative line is taken as it is. A line
    that names neither is returned as None, and the caller reports it — a
    manifest that quietly loses lines would be a split that quietly shrank.
    """
    raw = line.strip()
    if not raw.startswith("/"):
        return raw
    marker = f"/{root.name}/"
    idx = raw.rfind(marker)
    if idx < 0:
        return None
    return raw[idx + len(marker):]


def import_ground_truth(manifest: str, name: str, dry_run: bool = False) -> dict:
    """Stage the PAGE XML files a manifest names as a ground-truth set under
    ``GT_ROOT``, by name, with the findings the shell used to produce (#687).

    On 2026-10-22 the HTR project's ``eval_manifest_random.txt`` (39 files, 12
    documents) reached ``GT_ROOT/eval-random`` through a `while read … cp`
    loop, a path remap, and two one-liners counting documents and statuses —
    and only then could `score_ground_truth(gt_dir=…, keys_out=…)` and
    `start_batch(keys_from=…)` take over. This is that loop, with its report.

    - ``manifest``: a path relative to ``ATR_RESEARCH_DIR``; the files it names
      are mapped onto the same root (see `_manifest_relative`) and read from
      nowhere else.
    - ``name``: the set's directory under ``GT_ROOT``, validated like a run
      name — it is the ``gt_dir`` `score_ground_truth` takes.
    - Each copy is named ``<document folder>__<file>``: ``001.xml`` occurs in
      every document, and the collision was real.
    - Resumable: a copy already present at the same size is skipped. A file the
      share does not have, and a line that maps onto nothing, are **named**,
      never dropped — ``missing`` and ``unmappable`` in the reply.
    - The findings: documents with page counts, the Transkribus status mix,
      and the files without transcribed text (the same test `score_ground_truth`
      applies later, run now so the number is known before a run is started).

    Synchronous: the files are small and the share reads at 410 MB/s; the
    39-file import took under a second. A manifest of thousands of lines is a
    training split, not an evaluation set, and belongs with the trainer.
    """
    from gt_score import GroundTruthError, read_pagexml

    root = research_root().resolve()
    source = research_path(manifest)
    if not source.is_file():
        raise JobError(f"no manifest at {manifest!r} under the research root")
    dest_dir = Path(config.GT_ROOT) / validate_run(name)

    lines = [ln.split("#", 1)[0].strip()
             for ln in source.read_text(encoding="utf-8").splitlines()]
    lines = [ln for ln in lines if ln]
    if not lines:
        raise JobError(f"manifest {manifest!r} names no files")

    planned: dict[str, Path] = {}          # dest name -> source path
    unmappable: list[str] = []
    missing: list[str] = []
    collisions: list[str] = []
    for line in lines:
        rel = _manifest_relative(line, root)
        if rel is None or not RESEARCH_PATH_RE.match(rel):
            unmappable.append(line)
            continue
        src = (root / rel).resolve()
        if not src.is_relative_to(root):
            unmappable.append(line)
            continue
        if not src.is_file():
            missing.append(rel)
            continue
        dest_name = f"{src.parent.name}__{src.name}"
        if dest_name in planned and planned[dest_name] != src:
            collisions.append(dest_name)
            continue
        planned[dest_name] = src
    if collisions:
        raise JobError(
            f"{len(collisions)} manifest line(s) would land on the same copy "
            f"name: {', '.join(sorted(collisions)[:5])} — the document folder "
            f"and file name do not identify them; nothing was written")
    if not planned:
        raise JobError(
            f"none of the {len(lines)} manifest line(s) names a file under the "
            f"research root ({len(unmappable)} unmappable, {len(missing)} "
            f"missing)")

    copied, present = 0, 0
    if not dry_run:
        dest_dir.mkdir(parents=True, exist_ok=True)
    for dest_name, src in sorted(planned.items()):
        dest = dest_dir / dest_name
        if dest.exists() and dest.stat().st_size == src.stat().st_size:
            present += 1
            continue
        if dry_run:
            copied += 1
            continue
        data = src.read_bytes()
        tmp = dest.with_name(dest.name + ".part")
        tmp.write_bytes(data)
        os.replace(tmp, dest)
        copied += 1

    documents: dict[str, int] = {}
    statuses: dict[str, int] = {}
    unusable: list[dict] = []
    for dest_name, src in sorted(planned.items()):
        documents[src.parent.name] = documents.get(src.parent.name, 0) + 1
        try:
            gt = read_pagexml(src)
            statuses[gt.status or "none"] = statuses.get(gt.status or "none", 0) + 1
        except GroundTruthError as exc:
            unusable.append({"file": dest_name, "reason": str(exc)})
            statuses["unreadable"] = statuses.get("unreadable", 0) + 1

    return {"ok": True, "dry_run": dry_run, "manifest": str(source),
            "name": dest_dir.name, "ground_truth_dir": str(dest_dir),
            "lines": len(lines), "files": len(planned),
            "copied": copied, "already_present": present,
            "missing": missing, "unmappable": unmappable,
            "documents": dict(sorted(documents.items(),
                                     key=lambda kv: (-kv[1], kv[0]))),
            "statuses": statuses, "unusable": unusable,
            "next": (f"score_ground_truth(runs=[…], gt_dir={dest_dir.name!r}, "
                     f"keys_out='{dest_dir.name}.txt')")}


# ── what is true on this host (#690) ─────────────────────────────────────────

def _checkout_dir() -> Path:
    """The checkout every job runs on: the parent of the package, which is
    `start_and_peek`'s cwd. A function so a test can point it elsewhere."""
    return Path(config.BASE_DIR).parent


def _git(root: Path, *args: str) -> Optional[str]:
    """One git query's stdout, or None when git has no answer. Never raises."""
    try:
        out = subprocess.run(["git", "-C", str(root), *args],
                             capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def _git_state(checkout: Path) -> dict:
    """Branch, commit, worktrees, uncommitted changes, distance to upstream.

    The five commands of the 2026-10-22 diagnosis, read-only. The production
    checkout stood on `ruemlang-test` — another workstream had switched it —
    and every MCP job ran that branch, because jobs are subprocesses on the
    checkout. `batch_report` already carried `code.loaded/checkout/stale`;
    which *branch*, and whether a worktree held `main`, it could not say.
    """
    branch = _git(checkout, "rev-parse", "--abbrev-ref", "HEAD")
    head = _git(checkout, "rev-parse", "--short=12", "HEAD")
    porcelain = _git(checkout, "status", "--porcelain")
    worktrees = []
    listing = _git(checkout, "worktree", "list", "--porcelain")
    if listing:
        current: dict = {}
        for line in listing.splitlines() + [""]:
            if not line:
                if current:
                    worktrees.append(current)
                current = {}
            elif line.startswith("worktree "):
                current["path"] = line[len("worktree "):]
            elif line.startswith("branch "):
                current["branch"] = line[len("branch "):].replace("refs/heads/", "")
            elif line == "detached":
                current["branch"] = None
    upstream = None
    counts = _git(checkout, "rev-list", "--left-right", "--count", "HEAD...@{upstream}")
    if counts and "\t" in counts:
        ahead, behind = counts.split("\t", 1)
        upstream = {"ahead": int(ahead), "behind": int(behind)}
    return {"checkout": str(checkout), "branch": branch, "head": head,
            "dirty_files": (len(porcelain.splitlines())
                            if porcelain is not None else None),
            "worktrees": worktrees, "upstream": upstream}


def _count_pages(root: Path, budget_s: float = 20.0) -> dict:
    """How many page images lie under ``root``, within a time budget.

    The cold tier is 6783 files over CIFS and the walk is seconds, not
    minutes — but a budget is what keeps a status call from becoming the
    thing it reports on. ``complete: false`` says the count stopped early.
    """
    from atr_batch import IMAGE_EXTS

    n, complete = 0, True
    deadline = time.monotonic() + budget_s
    for _dirpath, _dirnames, filenames in os.walk(root):
        n += sum(1 for f in filenames if Path(f).suffix.lower() in IMAGE_EXTS)
        if time.monotonic() > deadline:
            complete = False
            break
    return {"pages": n, "complete": complete}


def _root_entry(path, *, count: bool) -> dict:
    """One data root: where it is, whether it is there, how much it holds."""
    if not path:
        return {"path": None, "configured": False}
    p = Path(path)
    out: dict = {"path": str(p), "configured": True, "exists": p.is_dir()}
    if count and p.is_dir():
        out.update(_count_pages(p))
    return out


def _gt_root_entries(root: Path, cap: int = 100) -> list[dict]:
    """What is under GT_ROOT — the names `keys_from`, `letters_from`,
    `exclude_from` and `gt_dir` take, with how much each holds."""
    if not root.is_dir():
        return []
    entries = []
    for p in sorted(root.iterdir(), key=lambda p: p.name):
        if p.name.startswith("."):
            continue
        if p.is_dir():
            entries.append({"name": p.name, "type": "dir",
                            "files": sum(1 for _ in p.glob("*.xml"))})
        else:
            try:
                lines = [ln for ln in p.read_text(encoding="utf-8").splitlines()
                         if ln.split("#", 1)[0].strip()]
                entries.append({"name": p.name, "type": "file", "lines": len(lines)})
            except (OSError, UnicodeDecodeError):
                entries.append({"name": p.name, "type": "file", "lines": None})
    return entries[:cap]


def _runs(root: Path, cap: int = 50) -> list[dict]:
    """The runs under VLM_TEST_ROOT, newest first, with pages per model."""
    if not root.is_dir():
        return []
    dirs = [p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")]
    dirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    out = []
    for d in dirs[:cap]:
        models = {m.name: sum(1 for _ in m.glob("*.txt"))
                  for m in sorted(d.iterdir()) if m.is_dir()}
        out.append({"name": d.name, "models": models})
    return out


def _hf_scratch_dir() -> Optional[Path]:
    """Where an upload stages its parquet shards (``hf_export.scratch_for``
    for a tree under ``ATR_DATASETS_DIR``)."""
    if config.ATR_HF_SCRATCH:
        return Path(config.ATR_HF_SCRATCH)
    if config.ATR_DATASETS_DIR:
        return Path(config.ATR_DATASETS_DIR) / "_hf_scratch"
    return None


def _resources(counts: bool) -> dict:
    """Disk, RAM and the service's memory limit (#735) — the three numbers
    that decided the BLB uploads of 25./26.10., none of them known before.

    One ``statvfs`` per root, ``/proc/meminfo`` and the service's own cgroup:
    no sudo, no walk. Cache sizes are a walk and come only with ``counts``.
    """
    import host_resources as hr

    disk = {name: hr.disk(path) for name, path in (
        ("root", "/"), ("data_dir", config.DATA_DIR),
        ("datasets_dir", config.ATR_DATASETS_DIR),
        ("hf_arrow_cache", config.ATR_HF_ARROW_CACHE),
        ("hf_scratch", _hf_scratch_dir()),
        ("vlm_test_root", config.VLM_TEST_ROOT))}
    host = hr.meminfo()
    service = hr.memcg_state()
    summary = [f"{name}: {hr.fmt_bytes(d['free'])} free of {hr.fmt_bytes(d['total'])}"
               for name, d in disk.items() if d.get("path")]
    summary.append(f"RAM {hr.fmt_bytes(host['ram_available'])} available of "
                   f"{hr.fmt_bytes(host['ram_total'])}, swap "
                   f"{hr.fmt_bytes(host['swap_free'])} free of "
                   f"{hr.fmt_bytes(host['swap_total'])}")
    summary.append(f"service memory.max {hr.fmt_bytes(service['max'])}, "
                   f"in use {hr.fmt_bytes(service['current'])}, "
                   f"oom_kill {service['oom_kill'] if service['oom_kill'] is not None else '?'}")
    caches = None
    if counts:
        caches = {"hf_arrow_cache": hr.dir_bytes(config.ATR_HF_ARROW_CACHE),
                  "hf_scratch": hr.dir_bytes(_hf_scratch_dir())}
    return {"disk": disk, "host": host, "service": service,
            "caches": caches, "summary": summary}


#: The runtime requirements every job runs on — this server's own Python, which
#: is the jobs' (``_python``). ``update.sh`` installs them since 27.10.; before,
#: this venv was kept by hand and fell behind twice (atr-client 25.10.,
#: huggingface_hub 27.10.), each time found by a job that died on an import.
REQUIREMENTS = Path(__file__).resolve().parents[1] / "requirements.txt"

#: Programs a tool runs: name → what needs it.
PROGRAMS = {"git": "server_status, provenance", "ssh": "ubelix_*",
            "systemd-run": "jobs in their own unit (#737)",
            "pagexml-hf": "upload_hf"}


def _dependencies() -> dict:
    """Which runtime requirements this Python has, at which version, and which
    programs are on PATH. ``missing`` is what a job would die on."""
    import importlib.metadata as md
    import re as _re
    have, missing = {}, []
    for raw in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        name = _re.split(r"[\s<>=!~@;\[]", line, maxsplit=1)[0]
        try:
            have[name] = md.version(name)
        except md.PackageNotFoundError:
            missing.append(name)
    programs = {prog: bool(shutil.which(prog)) for prog in PROGRAMS}
    if not programs["pagexml-hf"] and shutil.which(config.HF_CLI):
        programs["pagexml-hf"] = True          # configured under another name
    lines_ok = None
    try:                                        # given-line reading (serving-atr-inference#235)
        import inspect

        import atr_client
        lines_ok = "lines" in inspect.signature(atr_client.AtrClient.recognize).parameters
    except Exception:                           # noqa: BLE001 — reported, never fatal
        lines_ok = False
    return {"python": sys.executable, "packages": have, "missing": missing,
            "programs": programs,
            "missing_programs": [f"{k} ({PROGRAMS[k]})" for k, ok in programs.items() if not ok],
            "atr_client_given_lines": lines_ok}


def server_status(counts: bool = False) -> dict:
    """Which code answers, which data roots apply, what lies under them (#690).

    Read-only and synchronous. Replaces the five terminal commands of the
    2026-10-22 diagnosis (`git status/log/reflog`, a config printout, `ls
    $GT_ROOT`) and gathers what `batch_report` already told under ``code``
    into the place where one would look for it.

    **No secrets.** Keys and tokens are reported as ``set``/``unset``, never
    by value, and no path outside the configured roots is listed.

    ``counts`` walks the page cache and its cold tier for page counts (seconds
    over CIFS, within a budget); off by default because a status call that
    takes as long as the thing it describes is the wrong kind of status.

    ``resources`` (#735) is what stands before every big job: free space on
    each root, the host's RAM and swap, and the service's own memory limit
    and OOM counter. With ``counts`` it also sizes the upload caches —
    leftovers of aborted uploads.
    """
    import provenance

    checkout = _checkout_dir()
    roots = {
        "vlm_test_root": {"path": str(config.VLM_TEST_ROOT),
                          "exists": Path(config.VLM_TEST_ROOT).is_dir()},
        "gt_root": {"path": str(config.GT_ROOT),
                    "exists": Path(config.GT_ROOT).is_dir(),
                    "entries": _gt_root_entries(Path(config.GT_ROOT))},
        "page_cache": {**_root_entry(config.page_cache_dir(), count=counts),
                       "configured": bool(config.ATR_PAGE_CACHE)},
        "page_cache_archive": _root_entry(config.ATR_PAGE_CACHE_ARCHIVE, count=counts),
        "mount": _root_entry(config.ATR_MOUNT_DIR, count=False),
        "staging": _root_entry(config.NEXTCLOUD_STAGING_DIR, count=False),
        "research_dir": _root_entry(config.ATR_RESEARCH_DIR, count=False),
        "datasets_dir": {**_root_entry(config.ATR_DATASETS_DIR, count=False),
                         "trees": (_tree_names(Path(config.ATR_DATASETS_DIR))
                                   if config.ATR_DATASETS_DIR else [])},
    }
    env = {
        "ah_env_file": os.environ.get("AH_ENV_FILE", "").strip() or None,
        "files": [{"path": str(p), "exists": Path(p).is_file()}
                  for p in config.ENV_FILES],
        "gemini_base_url": config.GEMINI_BASE_URL,
        "gemini_api_key": "set" if config.GEMINI_API_KEY else "unset",
        "anthropic_api_key": "set" if config.ANTHROPIC_API_KEY else "unset",
        "hf_token": "set" if config.HF_TOKEN else "unset",
        "transkribus_user": "set" if config._get("TRANSKRIBUS_USER", "") else "unset",
        "transkribus_pass": "set" if config._get("TRANSKRIBUS_PASS", "") else "unset",
        "gateway": config.ATR_GATEWAY_URL,
    }
    deps = _dependencies()
    resources = _resources(counts)
    if deps["missing"] or deps["missing_programs"] or deps["atr_client_given_lines"] is False:
        resources["summary"].append(
            "MISSING for jobs: " + ", ".join(deps["missing"] + deps["missing_programs"]
                                             + ([] if deps["atr_client_given_lines"] is not False
                                                else ["atr-client without given lines"]))
            + f" — install into {deps['python']} (update.sh does since 27.10.)")
    return {"ok": True,
            "code": {**provenance.code_state(), **_git_state(checkout)},
            "env": env, "roots": roots, "dependencies": deps,
            "resources": resources,
            "runs": _runs(Path(config.VLM_TEST_ROOT)),
            "counted": counts}


def _copy_if_changed(src: Path, dest: Path, *, dry_run: bool) -> bool:
    """Copy ``src`` to ``dest`` unless a copy of the same size is there.
    True when a copy was (or, dry, would be) made. Through a temp file."""
    try:
        if dest.exists() and dest.stat().st_size == src.stat().st_size:
            return False
    except OSError:
        pass
    if dry_run:
        return True
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    tmp.write_bytes(src.read_bytes())
    os.replace(tmp, dest)
    return True


def _write_if_changed(text: str, dest: Path, *, dry_run: bool) -> bool:
    data = text.encode("utf-8")
    try:
        if dest.exists() and dest.read_bytes() == data:
            return False
    except OSError:
        pass
    if dry_run:
        return True
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, dest)
    return True


def _score_report_files(name: Optional[str]) -> list[Path]:
    """The Markdown and, where it exists, the JSON of a scoring report, by name."""
    if not name:
        return []
    stem = name.strip()
    for suffix in (".json", ".md"):
        if stem.endswith(suffix):
            stem = stem[:-len(suffix)]
    stem = validate_run(stem)
    md = Path(config.VLM_TEST_ROOT) / f"{stem}.md"
    if not md.is_file():
        raise JobError(f"no scoring report {stem!r} under VLM_TEST_ROOT")
    files = [md]
    if md.with_suffix(".json").is_file():
        files.append(md.with_suffix(".json"))
    return files


def _share_readme(run: str, pages, *, score_json: Optional[Path],
                  keys_name: Optional[str]) -> str:
    """The README an export carries, written from what the records say.

    Model, run, prompt digest and settings, pages per verdict, the empty pages
    by name, the date range — none of it typed by hand, all of it from the
    JSON beside each reading. The one sentence that is not data is the one
    the dataset card also carries: nobody has read this text.
    """
    models = sorted({p.model for p in pages})
    settings = sorted({str(p.meta.get("settings") or "") for p in pages} - {""})
    digests = sorted({s.split("+", 1)[0].replace("prompt-", "")
                      for s in settings if s.startswith("prompt-")})
    dates = sorted({str(p.meta.get("recognised_at") or "")[:10] for p in pages} - {""})
    verdicts: dict[str, int] = {}
    for p in pages:
        v = p.verdict or "unknown"
        verdicts[v] = verdicts.get(v, 0) + 1
    empty = sorted(p.key for p in pages if p.verdict == "empty")
    truncated = sorted(p.key for p in pages if p.truncated)
    lines = [f"# {run} — Maschinenlesungen, nicht Ground Truth", ""]
    lines.append(f"Lauf `{run}` des agentic_historian-Stacks, "
                 + (f"gelesen {dates[0]}" if len(dates) == 1 else
                    f"gelesen {dates[0]} bis {dates[-1]}" if dates else "Datum unbekannt")
                 + f", {len(pages)} Seite(n), Modell(e): "
                 + ", ".join(f"`{m}`" for m in models) + ".")
    lines.append("")
    if settings:
        lines.append("Einstellungen (Prompt-Prüfsumme, Thinking, Deckel), wie jedes "
                     "Protokoll sie trägt: " + ", ".join(f"`{s}`" for s in settings) + ".")
        if digests:
            lines.append("Der Prompt ist eine versionierte Datei unter "
                         "`agentic_historian/prompts/`; die Prüfsumme "
                         + ", ".join(f"`{d}`" for d in digests)
                         + " identifiziert seinen Wortlaut.")
        lines.append("")
    lines.append("Seitentext ohne Zeilengeometrie — eine Chat-Completion hat keine "
                 "Polygone.")
    lines.append("")
    lines.append("## Urteile")
    lines.append("")
    for v, n in sorted(verdicts.items(), key=lambda kv: (-kv[1], kv[0])):
        lines.append(f"- `{v}`: {n}")
    if empty:
        lines.append("")
        lines.append("Leere Dateien heissen: das Modell hat für diese Seite nichts "
                     "zurückgegeben — eine Aussage über den Leser, nicht über das Blatt:")
        lines.extend(f"- `{k}`" for k in empty)
    if truncated:
        lines.append("")
        lines.append("Am Ausgabe-Deckel abgeschnitten (endet mitten im Satz):")
        lines.extend(f"- `{k}`" for k in truncated)
    lines.append("")
    lines.append("## Dateien")
    lines.append("")
    lines.append("- `<Modell>/txt/<Schlüssel>.txt` — eine Lesung pro Seite. Der "
                 "Schlüssel ist der Pfad im Digitalisate-Share, `/` → `__`, ohne "
                 "Endung.")
    lines.append("- `<Modell>/records/<Schlüssel>.json` — das Protokoll je Seite: "
                 "Modell, Lauf, Zeitstempel, Prompt-Prüfsumme, Einstellungen, "
                 "sha256 des gelesenen Bildes, Urteil.")
    if keys_name:
        lines.append(f"- `keys.txt` — die Schlüsselliste `{keys_name}`, mit der der "
                     "Lauf gestartet wurde.")
    lines.append("- `report.md` — der Laufbericht (Zeiten, Urteile).")
    if score_json is not None:
        try:
            data = json.loads(score_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        rows = data.get("by_reading") or []
        lines.append("- `score-gt.md` / `score-gt.json` — Bewertung gegen "
                     "handkorrigierte Seiten; die Seitenabschnitte nennen pro "
                     "GT-Datei den zugeordneten Schlüssel.")
        if rows:
            lines.append("")
            lines.append("## Gegen die Referenz")
            lines.append("")
            lines.append("| Leser | Seiten | Median-CER | p90 | beste | schlechteste |")
            lines.append("|---|---:|---:|---:|---:|---:|")
            for r in rows:
                lines.append(f"| `{r.get('reading')}` | {r.get('pages')} | "
                             f"{float(r.get('median', 0)):.1%} | "
                             f"{float(r.get('p90', 0)):.1%} | "
                             f"{float(r.get('best', 0)):.1%} | "
                             f"{float(r.get('worst', 0)):.1%} |")
            lines.append("")
            lines.append("CER mit der Normalisierung des Projekts: Gross-/Kleinschreibung, "
                         "Leerraum und Interpunktion ignoriert. Nur Seiten, deren "
                         "Identität feststeht, zählen.")
    else:
        lines.append("- `score-gt.md` — nicht beigelegt: für diesen Lauf wurde keine "
                     "Bewertung mitgegeben.")
    lines.append("")
    lines.append("**Niemand hat diesen Text gelesen.** Für Training ungeeignet, "
                 "und am wenigsten für die Modellfamilie, die ihn erzeugt hat; als "
                 "Lesung brauchbar, mit dem gemessenen oder ungemessenen Fehler.")
    lines.append("")
    return "\n".join(lines)


def export_run_share(run: str, model: Optional[str] = None,
                     dest: Optional[str] = None,
                     score_report: Optional[str] = None,
                     keys: Optional[str] = None,
                     dry_run: bool = False) -> dict:
    """A run's readings as text on the research share, with what explains
    them (#688).

    The third exit of a run beside the hub (`upload_hf`) and the outputs repo
    (`publish-batch`), and the only one that reaches the HTR training project.
    On 2026-10-22 it was five `cp` lines and a README typed by hand; the
    README had to say what the records already knew.

    - ``dest``: a name under ``<ATR_RESEARCH_DIR>/<ATR_RESEARCH_EXPORT_SUBDIR>``
      (default ``HTR/VLMs``), default the run's name. Validated like a run
      name; the containment is `research_path`'s.
    - writes ``<model>/txt/<key>.txt`` and ``<model>/records/<key>.json`` per
      page (the JSON is the record, the text is taken from it), ``report.md``
      where the run has one, ``keys.txt`` from a key list named under
      ``GT_ROOT``, ``score-gt.md``/``.json`` from a scoring report named under
      ``VLM_TEST_ROOT``, and a **generated** ``README.md``.
    - resumable: a file already there at the same size is skipped; nothing is
      ever deleted. ``dry_run`` counts and names the destination.

    Synchronous: an evaluation run is tens of pages and the share writes at
    410 MB/s; the 35-page export is a second. A corpus run of thousands of
    pages is a different kind of export (#480) and is refused at 2000 pages.
    """
    import run_export as rx

    run_dir = _run_dir(run)
    if model is not None:
        model = validate_models([model])[0]
        _model_dir(run_dir.name, model)
    pages = rx.read_run(run_dir, model)
    if not pages:
        raise JobError(f"run {run_dir.name!r} holds no readings")
    if len(pages) > 2000:
        raise JobError(
            f"{len(pages)} readings — a corpus run is published through the "
            f"dataset or the outputs repository (#480), not copied page by page "
            f"onto the research share")
    keys_file = resolve_keys_file(keys) if keys else None
    report_files = _score_report_files(score_report)
    score_json = next((f for f in report_files if f.suffix == ".json"), None)

    sub = config.ATR_RESEARCH_EXPORT_SUBDIR
    target_name = validate_run(dest or run_dir.name)
    dest_dir = research_path(f"{sub}/{target_name}")

    copied = present = 0
    per_model: dict[str, int] = {}
    for p in sorted(pages, key=lambda p: (p.model, p.key)):
        per_model[p.model] = per_model.get(p.model, 0) + 1
        txt = dest_dir / p.model / "txt" / f"{p.key}.txt"
        rec = dest_dir / p.model / "records" / f"{p.key}.json"
        if _write_if_changed(p.text, txt, dry_run=dry_run):
            copied += 1
        else:
            present += 1
        src_json = run_dir / p.model / f"{p.key}.json"
        if src_json.is_file() and _copy_if_changed(src_json, rec, dry_run=dry_run):
            copied += 1
        elif src_json.is_file():
            present += 1

    extras: list[str] = []
    report_md = run_dir / "report.md"
    if report_md.is_file():
        _copy_if_changed(report_md, dest_dir / "report.md", dry_run=dry_run)
        extras.append("report.md")
    if keys_file is not None:
        _copy_if_changed(keys_file, dest_dir / "keys.txt", dry_run=dry_run)
        extras.append("keys.txt")
    for f in report_files:
        _copy_if_changed(f, dest_dir / f"score-gt{f.suffix}", dry_run=dry_run)
        extras.append(f"score-gt{f.suffix}")
    readme = _share_readme(run_dir.name, pages, score_json=score_json,
                           keys_name=keys_file.name if keys_file else None)
    _write_if_changed(readme, dest_dir / "README.md", dry_run=dry_run)
    extras.append("README.md")

    return {"ok": True, "dry_run": dry_run, "run": run_dir.name,
            "dest": str(dest_dir), "name": target_name,
            "pages": len(pages), "per_model": per_model,
            "files_copied": copied, "files_present": present,
            "extras": extras, "readme": readme if dry_run else None}


def resolve_keys_file(name: str) -> Path:
    """A page-key list by **name**, under the ground-truth root.

    The targeted run #509 built cannot be driven from a session without this:
    `start_batch` had no way to say "only these pages", so the only run an MCP
    caller could start was the whole corpus — 53,784 calls to compare 276 pages.

    A name rather than a path, validated exactly like a run name and joined onto
    `config.GT_ROOT`, so the two ends of the handover live under one root: the
    file `score_ground_truth` writes is the file `start_batch` reads, and neither
    takes a path from the caller. Giving `--keys-from` a free path would have
    turned a tool that chooses pages into one that chooses files.
    """
    return resolve_gt_file(
        name, "a page-key list",
        "`score_ground_truth` writes one with `keys_out`")


def resolve_gt_file(name: str, what: str, written_by: str) -> Path:
    """A list file by **name** under the ground-truth root, for reading.

    The shape `resolve_keys_file` had to itself once a second kind of list
    appeared. Page keys come from `score_ground_truth`; letter ids come from
    `letter_register`; both are lists a caller selects pages with, and neither
    may be a path — that is what keeps a tool that chooses pages from becoming
    one that chooses files. The only thing that differs is which tool writes it,
    which is what the error has to say to be useful.
    """
    path = Path(config.GT_ROOT) / validate_run(name)
    if not path.is_file():
        raise JobError(
            f"no {what} at {path} — {written_by}, and the name here is that "
            f"file's name, not a path")
    return path


def resolve_letters_file(name: str) -> Path:
    """A letter-id list by name. Written by `letter_register`."""
    return resolve_gt_file(name, "a letter-id list",
                           "`letter_register` writes one with `out`")


def keys_file_to_write(name: str) -> Path:
    """Where to *write* a key list, by name, under the ground-truth root.

    The counterpart of `resolve_keys_file`, and it differs in exactly one way:
    the file does not have to exist yet. Same validation, same root, so a list
    written through MCP is a list `start_batch` can read back by name — and a
    caller still cannot name a path, which is what keeps a tool that chooses
    pages from becoming one that chooses files.
    """
    return Path(config.GT_ROOT) / validate_run(name)


def resolve_source(source: str):
    """Turn a requested source into an absolute path, or refuse.

    A ``dav:<folder>`` source is returned **as the string it is**: it names a
    folder inside the Nextcloud share, not a path on this machine, so there is
    nothing to resolve and nothing to contain. What bounds it is the share's own
    credentials — a caller can choose which folder of the share to read and
    cannot reach anything else on the box, which is the same guarantee the
    containment check gives for a local corpus, obtained differently.

    For a local source: ``resolve()`` first, then containment. Resolving follows
    symlinks, so a link inside the staging area that points at ``/etc`` is
    rejected by the same check that rejects ``../../etc`` — which is why the
    check is on the resolved path and never on the string.
    """
    raw = (source or "").strip()
    if not raw:
        raise JobError("no source directory given")
    if nextcloud.is_remote_source(raw):
        folder = nextcloud.remote_source_root(raw)
        if not DAV_FOLDER_RE.match(folder or "."):
            raise JobError(
                f"invalid share folder {folder!r} — letters, digits, spaces, "
                "dots, dashes, underscores and '/' only, and no '..' segment"
            )
        return f"{nextcloud.DAV_PREFIX}{folder}"
    if raw.startswith(DATASETS_PREFIX):
        # A dataset's own pages, by name (#752): the held-out side of a
        # ground-truth tree is the one set of pages here with known text.
        return dataset_project(raw)
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = Path(config.NEXTCLOUD_STAGING_DIR) / candidate
    resolved = candidate.resolve()
    roots = _roots()
    if not any(resolved == r or resolved.is_relative_to(r) for r in roots):
        raise JobError(
            f"source {raw!r} is outside the corpus roots "
            f"({', '.join(str(r) for r in roots)})"
        )
    if not resolved.is_dir():
        raise JobError(f"source is not a directory: {resolved}")
    return resolved


# ── argv construction ────────────────────────────────────────────────────────

def _python() -> str:
    return sys.executable or "python3"


#: The wrapper that actually holds the job open. See its own docstring.
RUNNER = Path(__file__).resolve().parent / "_run.py"


def batch_argv(source: Path, models: Sequence[str], run: str, *,
               limit: Optional[int] = None, sample: Optional[int] = None,
               concurrency: Optional[int] = None,
               retries: Optional[int] = None, dry_run: bool = False,
               cache_dir: Optional[Path] = None,
               keys_from: Optional[Path] = None,
               letters_from: Optional[Path] = None,
               exclude_from: Optional[Sequence[Path]] = None,
               keys_out: Optional[Path] = None,
               missing_out: Optional[Path] = None,
               via: str = "gateway", prompt: Optional[str] = None,
               structured: bool = False, reasoning: Optional[str] = None,
               no_listing_cache: bool = False) -> list[str]:
    """The exact argv for one ``atr-batch`` run.

    Deliberately the documented CLI rather than an in-process call: the MCP path
    and the terminal path then cannot drift, and a job that misbehaves can be
    reproduced by a person pasting the same line.
    """
    argv = [_python(), "-m", "agentic_historian", "atr-batch",
            "--source", str(source),
            "--models", ",".join(models),
            "--run", run]
    if limit is not None:
        argv += ["--limit", str(int(limit))]
    if sample is not None:
        argv += ["--sample", str(int(sample))]
    if keys_from is not None:
        argv += ["--keys-from", str(keys_from)]
    if letters_from is not None:
        argv += ["--letters-from", str(letters_from)]
    for path in (exclude_from or []):
        argv += ["--exclude-from", str(path)]
    if keys_out is not None:
        argv += ["--keys-out", str(keys_out)]
    if missing_out is not None:
        argv += ["--missing-out", str(missing_out)]
    if cache_dir is not None:
        argv += ["--cache-dir", str(cache_dir)]
    if concurrency is not None:
        argv += ["--concurrency", str(int(concurrency))]
    if retries is not None:
        argv += ["--retries", str(int(retries))]
    if via and via != "gateway":
        argv += ["--via", via]
    if prompt:
        argv += ["--prompt", prompt]
    if structured:
        argv.append("--structured")
    if reasoning is not None:
        # Including the empty string, which is the deliberate "send nothing and
        # leave the model's own default". `None` means "say nothing and let the
        # configuration decide", and the two are different requests.
        argv += ["--reasoning", reasoning]
    if no_listing_cache:
        argv.append("--no-listing-cache")
    if dry_run:
        argv.append("--dry-run")
    return argv


#: What a metered reader may not be pointed at from a session: everything.
#:
#: The gateway's cost is a GPU that is already paid for and idle; an external
#: API's cost is per page and lands on an invoice. A caller who forgets a
#: selection gets 6466 untranscribed pages, and the only thing standing between
#: a typo and that bill should not be the caller's memory. So over MCP an
#: external reader needs a page list or a cut — which every real use has anyway,
#: because the point was always "these pages".
EXTERNAL_NEEDS_A_SELECTION = (
    "an external reader needs keys_from, letters_from, limit or sample: it is "
    "billed per page, and the whole corpus is 6466 unread pages. Pass "
    "dry_run=true first to see the count")


def score_argv(runs: Sequence[str], *, gt_dir: Optional[Path] = None,
               limit: Optional[int] = None, keys_out: Optional[Path] = None,
               out: Optional[Path] = None,
               writer_agreement: bool = False,
               match: Optional[str] = None) -> list[str]:
    """The exact argv for one ``score-gt`` run.

    The documented CLI, for the reason `batch_argv` gives: the MCP path and the
    terminal path cannot drift, and a job that misbehaves can be reproduced by a
    person pasting the line.

    It also fixes what made this tool lose its work. Scoring used to run
    *in-process* inside the MCP server, so a request that took longer than the
    broker's 60 s was cut while the work went on — 552 pages against eight
    readings is a quarter of an hour, and on 2026-10-05 the caller got a timeout
    and the result reached nobody. `share_list` had already been through this and
    its docstring says so; this is the same answer, a job with a handle.
    """
    argv = [_python(), "-m", "agentic_historian", "score-gt"]
    for run in runs:
        argv += ["--run-dir", str(run)]
    if gt_dir is not None:
        argv += ["--gt", str(gt_dir)]
    if limit is not None:
        argv += ["--limit", str(int(limit))]
    if keys_out is not None:
        argv += ["--keys-out", str(keys_out)]
    if out is not None:
        argv += ["--out", str(out)]
    if writer_agreement:
        argv.append("--writer-agreement")
    if match:
        argv += ["--match", match]
    return argv


def letter_register_job(sender_gnd: Optional[str] = None,
                        lassberg: bool = True,
                        out: Optional[str] = None) -> dict:
    """What the edition's correspondence register covers, and whose letters.

    **Synchronous, unlike every other job here.** It reads some 280 small TEI
    files from local disk — a second, not the quarter-hour a scoring run spends
    matching — so a job id would be ceremony around an answer that already fits
    in the reply.

    With ``out`` it writes the selected letter ids under ``GT_ROOT``, by name,
    which is the file `start_batch`'s ``letters_from`` reads back. A caller
    chooses which letters, never a path.

    The register is the only *record* of whose hand a page is in; everything
    else in this repository infers it from a dateline. It covers 279 of some
    3226 letter ids, so it decides where it reaches and the inference remains
    the fallback.
    """
    import register as reg

    folder = config.LASSBERG_REGISTER
    if not folder:
        raise JobError(
            "LASSBERG_REGISTER is not set — it is the edition's data/letters, "
            "from `git clone --depth 1 https://github.com/michaelscho/lassberg`")
    try:
        book = reg.read_register(Path(folder))
    except (NotADirectoryError, ValueError) as exc:
        raise JobError(str(exc)) from exc

    if sender_gnd:
        ids = sorted(l.id for l in book.letters.values()
                     if l.sender_gnd == sender_gnd)
        who = f"GND {sender_gnd}"
    elif lassberg:
        ids = book.lassberg_letters
        who = f"Joseph von Laßberg (GND {reg.LASSBERG_GND})"
    else:
        ids = sorted(book.letters)
        who = "every sender"

    written = None
    if out:
        written = keys_file_to_write(out)
        written.parent.mkdir(parents=True, exist_ok=True)
        written.write_text(
            f"# {len(ids)} letter id(s) — {who}\n"
            f"# from {book.source}"
            + (f" @{book.revision}" if book.revision else "")
            + f", read {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')} UTC\n"
            + "".join(f"{i}\n" for i in ids), encoding="utf-8")
    return {"ok": True, "done": True, "register": str(book.source),
            "revision": book.revision, "letters": len(book.letters),
            "by_lassberg": len(book.lassberg_letters),
            "senders": book.by_sender, "selected": len(ids),
            "selection": who, "letters_file": written.name if written else None,
            "report": reg.format_register(book)}


def export_hf_argv(runs: Sequence[Path], *, gt_dir: Optional[Path] = None,
                   out: Optional[Path] = None,
                   writers_out: Optional[Path] = None,
                   rejected_out: Optional[Path] = None,
                   dry_run: bool = True) -> list[str]:
    """The exact argv for one ``export-hf`` run.

    The documented CLI again, for the reason `batch_argv` gives. ``--source`` and
    ``--archive`` are left off deliberately: both default to the configuration,
    and a path from a caller is how `$ATR_PAGE_CACHE` — set but not exported —
    once named a directory of unrelated images and produced 357 "no image" lines.
    """
    argv = [_python(), "-m", "agentic_historian", "export-hf"]
    for run in runs:
        argv += ["--run-dir", str(run)]
    if gt_dir is not None:
        argv += ["--gt", str(gt_dir)]
    if out is not None:
        argv += ["--out", str(out)]
    if writers_out is not None:
        argv += ["--writers-out", str(writers_out)]
    if rejected_out is not None:
        argv += ["--rejected-out", str(rejected_out)]
    if dry_run:
        argv.append("--dry-run")
    return argv


def export_hf_job(runs: Sequence[str], gt_dir: Optional[str] = None,
                  dry_run: bool = True) -> dict:
    """Plan — or write — the `pagexml-hf` export tree, as a job.

    Same shape as `score_job`, and for the same reason: the plan has to score the
    ground truth against the run first, which is a quarter of an hour of work
    that no request timeout survives.

    **The geometry check cannot be turned off from here.** The CLI has a flag for
    it; this tool does not pass it. A page whose XML geometry disagrees with its
    image crops the wrong strip out of every line, and nothing downstream of the
    dataset would say so — that is a thing to decide while looking at the pages,
    not through a tool call. Likewise the destination repository: this prints the
    `pagexml-hf` command and uploads nothing, because an upload is a public act.

    ``dry_run`` defaults to **true**. Writing the tree copies an image per page,
    which for this corpus is some gigabytes, and a caller who meant to look at
    the plan should not discover that by filling a disk.
    """
    names = _score_run_names(runs)
    folder = _score_gt_dir(gt_dir)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    out = None if dry_run else Path(config.VLM_TEST_ROOT) / f"hf-export-{stamp}"
    # Always, dry run included, and under VLM_TEST_ROOT rather than /tmp: the
    # writers table is how the inferred hand can be disagreed with, and the key
    # list that lived in /tmp did not survive tei's reboot (#535).
    writers = Path(config.VLM_TEST_ROOT) / f"hf-writers-{stamp}.tsv"
    # And the pages that did not make it, for the same reason: the plan prints
    # five names, and the 43 geometry rejections of 2026-10-13 could not be
    # diagnosed from five (#616 again, in a second report).
    rejected = Path(config.VLM_TEST_ROOT) / f"hf-rejected-{stamp}.tsv"
    argv = export_hf_argv([_run_dir(n) for n in names], gt_dir=folder, out=out,
                          writers_out=writers, rejected_out=rejected,
                          dry_run=dry_run)
    return {"ok": True, "runs": names, "ground_truth_dir": str(folder),
            "out_dir": str(out) if out else None, "writers": str(writers),
            "rejected": str(rejected),
            **start_and_peek("export-hf", argv)}


#: The verdicts a run export may be told to refuse. ``ok`` is not among them:
#: refusing the pages that passed every check leaves nothing to export, and a
#: caller who wants that has asked for something else.
RUN_EXPORT_REFUSABLE = ("empty", "short", "repetitive", "deliberation")


def export_run_hf_argv(run_dir: Path, *, model: Optional[str] = None,
                       out: Optional[Path] = None,
                       skip_verdicts: Optional[Sequence[str]] = None,
                       keep_truncated: bool = False,
                       rejected_out: Optional[Path] = None,
                       dry_run: bool = True) -> list[str]:
    """The exact argv for one ``export-run-hf`` run.

    The documented CLI, for the reason `batch_argv` gives. ``--source``,
    ``--archive`` and ``--repo-id`` are left off deliberately: the first two
    default to the configuration (the 2026-10-22 export had to pass them only
    because it ran from a worktree whose data roots were code-relative), and the
    repository is the upload's decision — `upload_hf` names it, this does not.

    ``skip_verdicts=[]`` is not the same as ``None``: an empty list is sent as
    ``--skip-verdicts ""``, which the CLI reads as *refuse nothing*; ``None``
    sends no flag and leaves the CLI's default (`run_export.SKIP_VERDICTS`).
    """
    argv = [_python(), "-m", "agentic_historian", "export-run-hf",
            "--run-dir", str(run_dir)]
    if model:
        argv += ["--model", model]
    if out is not None:
        argv += ["--out", str(out)]
    if skip_verdicts is not None:
        argv += ["--skip-verdicts", ",".join(skip_verdicts)]
    if keep_truncated:
        argv.append("--keep-truncated")
    if rejected_out is not None:
        argv += ["--rejected-out", str(rejected_out)]
    if dry_run:
        argv.append("--dry-run")
    return argv


def export_run_hf_job(run: str, model: Optional[str] = None,
                      out: Optional[str] = None,
                      skip_verdicts: Optional[Sequence[str]] = None,
                      keep_truncated: bool = False,
                      dry_run: bool = True) -> dict:
    """Plan — or write — the page-wise export tree of a run, as a job (#685).

    The sibling of `export_hf_job` for the other text this project holds: not a
    hand-corrected page but what a recogniser said about one. Same job shape,
    same two things missing from the surface (no source or archive path from the
    caller, no repository), and the same default: ``dry_run`` is **true**,
    because writing the tree copies an image per page.

    ``run`` and ``out`` are **names** under ``VLM_TEST_ROOT`` — the tree is what
    `upload_hf` takes as ``tree``, so the two ends of that handover live under
    one root. ``out`` defaults to ``<run>-pagewise``. A tree that already holds
    files is refused *here*, before a job starts: the CLI refuses it too, but a
    job that fails on its first line is a worse answer than no job.

    ``skip_verdicts`` names the `page_quality` verdicts to refuse, out of
    ``empty``, ``short``, ``repetitive`` and ``deliberation``; the default is the
    exporter's own (`run_export.SKIP_VERDICTS`: everything but ``short``).
    ``ok`` cannot be refused. ``keep_truncated`` admits pages cut off at the
    model's output ceiling, which the exporter refuses by default — a page that
    stops mid-sentence is not a reading of the page.

    The refusals are always written as a TSV under ``VLM_TEST_ROOT`` (key,
    category, reason) and named in the result. It is a table, not a key list:
    the key list for reading those pages again already exists, as
    `batch_report(keys_out=...)`, which flags exactly the pages this export
    refuses.
    """
    run_dir = _run_dir(run)
    if model is not None:
        model = validate_models([model])[0]
        _model_dir(run_dir.name, model)
    skip: Optional[list[str]] = None
    if skip_verdicts is not None:
        skip = [v.strip() for v in skip_verdicts if v and v.strip()]
        unknown = sorted(v for v in skip if v not in RUN_EXPORT_REFUSABLE)
        if unknown:
            raise JobError(
                f"unknown verdict(s) to refuse: {', '.join(unknown)} — one of "
                f"{', '.join(RUN_EXPORT_REFUSABLE)}; `ok` cannot be refused")
    out_dir: Optional[Path] = None
    tree: Optional[str] = None
    if out is not None:
        tree = validate_run(out)
    if not dry_run:
        tree = tree or f"{run_dir.name}-pagewise"
        out_dir = Path(config.VLM_TEST_ROOT) / tree
        if out_dir.exists() and any(out_dir.iterdir()):
            raise JobError(
                f"export tree {tree!r} already holds files — a half-written "
                f"export mixed with an older one would upload both; name another "
                f"`out`")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    # Always, dry run included, and under VLM_TEST_ROOT rather than /tmp (#535):
    # the plan prints a summary, and the list is what the summary is a claim about.
    rejected = Path(config.VLM_TEST_ROOT) / f"run-rejected-{stamp}.tsv"
    argv = export_run_hf_argv(run_dir, model=model, out=out_dir,
                              skip_verdicts=skip, keep_truncated=keep_truncated,
                              rejected_out=rejected, dry_run=dry_run)
    return {"ok": True, "run": run_dir.name, "model": model,
            "tree": tree if out_dir else None,
            "out_dir": str(out_dir) if out_dir else None,
            "rejected": str(rejected), "mode": "text",
            **start_and_peek("export-run-hf", argv, run=run_dir.name)}


def upload_hf_argv(tree: Path, *, repo_id: Optional[str] = None,
                   dry_run: bool = True) -> list[str]:
    """The exact argv for one ``upload-hf`` run. Never ``--public``.

    The CLI can upload a dataset without ``--private``; this cannot, and the flag
    is simply absent from the argv it builds. Over MCP the destination is always
    a private repository, which is the condition under which an upload from a
    session is an unremarkable act rather than a publication.
    """
    argv = [_python(), "-m", "agentic_historian", "upload-hf", "--tree", str(tree)]
    if repo_id:
        argv += ["--repo-id", repo_id]
    if dry_run:
        argv.append("--dry-run")
    return argv


DATASETS_PREFIX = "datasets:"


def resolve_tree(tree: str) -> Path:
    """An export tree's directory, from its **name** (#710).

    ``<name>`` is a tree under VLM_TEST_ROOT, where `export_hf` writes;
    ``datasets:<name>`` one under ``ATR_DATASETS_DIR``, where trees too large
    for the checkout live (`lassberg-blb-gt`, 7.75 GB). Either way the part
    after the prefix passes `validate_run` — no ``/``, no ``..`` — so the
    prefix chooses a root and never widens one.
    """
    tree = (tree or "").strip()
    if tree.startswith(DATASETS_PREFIX):
        name = validate_run(tree[len(DATASETS_PREFIX):])
        if not config.ATR_DATASETS_DIR:
            raise JobError(
                "ATR_DATASETS_DIR is not configured, so `datasets:` names nothing "
                "— set it in agentic_historian/.env and restart the server")
        path = Path(config.ATR_DATASETS_DIR) / name
        if not path.is_dir():
            raise JobError(
                f"no tree {name!r} under ATR_DATASETS_DIR ({config.ATR_DATASETS_DIR}) "
                f"— there are: {', '.join(_tree_names(Path(config.ATR_DATASETS_DIR))) or 'none'}")
        return path
    name = validate_run(tree)
    path = Path(config.VLM_TEST_ROOT) / name
    if not path.is_dir():
        raise JobError(
            f"no export tree at {path} — `export_hf` with dry_run=false writes "
            f"one, and the name here is that directory's name, not a path "
            f"(a tree under ATR_DATASETS_DIR is `datasets:<name>`)")
    return path


def dataset_project(spec: str) -> Path:
    """One project of a tree under ``ATR_DATASETS_DIR``, by name (#752).

    ``datasets:<tree>/<project>`` — ``datasets:lassberg-blb-gt/lassberg_eval``.
    The project holds the page images and, under ``page/``, the PAGE XML with
    the hand-corrected text, so the same name is a `start_batch` source (the
    images) and a `score_ground_truth` ground truth (the XML): the held-out
    pages of a dataset are measured without copying them anywhere. Each part
    passes `validate_run`, so the name picks a directory and never a path.
    ``datasets:<tree>`` alone is the whole tree, train side included.
    """
    raw = (spec or "").strip()
    if not raw.startswith(DATASETS_PREFIX):
        raise JobError(f"{raw!r} is not a `datasets:<tree>/<project>` name")
    tree, _, project = raw[len(DATASETS_PREFIX):].partition("/")
    path = resolve_tree(DATASETS_PREFIX + tree)
    if not project:
        return path
    project = validate_run(project)
    target = path / project
    if not target.is_dir():
        there = sorted(p.name for p in path.iterdir()
                       if p.is_dir() and not p.name.startswith((".", "_")))
        raise JobError(f"no project {project!r} in tree {tree!r} — there are: "
                       f"{', '.join(there) or 'none'}")
    return target


def _tree_names(root: Path, cap: int = 50) -> list[str]:
    """Directories under a root that look like export trees: they hold an
    ``export.json`` or a project with a ``page/`` folder."""
    if not root.is_dir():
        return []
    names = []
    for p in sorted(root.iterdir(), key=lambda p: p.name):
        if not p.is_dir() or p.name.startswith((".", "_")):
            continue
        if (p / "export.json").is_file() or any(
                (c / "page").is_dir() for c in p.iterdir() if c.is_dir()):
            names.append(p.name)
        if len(names) >= cap:
            break
    return names


#: An object name as `tree_split` reads it from a file name (``K2911-17``).
OBJECT_RE = re.compile(r"^[A-Za-z0-9][\w.-]{0,63}$")


def split_tree_job(tree: str, *, fraction: float = 0.10, seed: int = 20261023,
                   force_eval: Optional[Sequence[str]] = None, undo: bool = False,
                   dry_run: bool = True, allow_after_upload: bool = False) -> dict:
    """Hold out whole objects of a tree (#711). Synchronous: renames on one
    filesystem, a few hundred of them, seconds even over CIFS."""
    import tree_split as ts

    path = resolve_tree(tree)
    forced = [str(f).strip() for f in (force_eval or []) if str(f).strip()]
    bad = [f for f in forced if not OBJECT_RE.match(f)]
    if bad:
        raise JobError(f"force_eval takes object names like K2911-17, got {bad[:3]}")
    try:
        fraction = float(fraction)
        seed = int(seed)
    except (TypeError, ValueError):
        raise JobError("fraction is a number in (0, 0.5), seed an integer") from None
    try:
        if undo:
            return ts.undo(path, dry_run=dry_run, allow_after_upload=allow_after_upload)
        return ts.split(path, fraction=fraction, seed=seed, force_eval=forced,
                        dry_run=dry_run, allow_after_upload=allow_after_upload)
    except ts.SplitError as exc:
        raise JobError(str(exc)) from None


def oai_gt_import_argv(source: str, step: str, *, dry_run: bool = True,
                       limit: Optional[int] = None, workers: int = 4) -> list[str]:
    """The argv for one ``oai-gt-import`` run (#712). The source is a name the
    module knows; the root is the server's ATR_DATASETS_DIR, never a caller's."""
    import oai_gt

    if source not in oai_gt.SOURCES:
        raise JobError(f"unknown source {source!r} — known: {', '.join(sorted(oai_gt.SOURCES))}")
    if step not in oai_gt.STEPS:
        raise JobError(f"step must be one of {', '.join(oai_gt.STEPS)}, got {step!r}")
    if not config.ATR_DATASETS_DIR:
        raise JobError("ATR_DATASETS_DIR is not configured — the tree has nowhere to go")
    argv = [_python(), "-m", "agentic_historian", "oai-gt-import",
            "--source", source, "--step", step]
    if step == "build":
        if limit is not None:
            if not isinstance(limit, int) or not 1 <= limit <= 10000:
                raise JobError("limit is a number of objects, 1–10000")
            argv += ["--limit", str(limit)]
        if not isinstance(workers, int) or not 1 <= workers <= oai_gt.MAX_WORKERS:
            raise JobError(f"workers is 1–{oai_gt.MAX_WORKERS}")
        argv += ["--workers", str(workers)]
        if dry_run:
            argv.append("--dry-run")
    return argv


def oai_gt_import_job(source: str, step: str, *, dry_run: bool = True,
                      limit: Optional[int] = None, workers: int = 4) -> dict:
    import oai_gt

    argv = oai_gt_import_argv(source, step, dry_run=dry_run, limit=limit, workers=workers)
    tree = oai_gt.SOURCES[source].tree
    return {"ok": True, "source": source, "step": step,
            "dry_run": dry_run if step == "build" else None,
            "tree": f"datasets:{tree}",
            "next": ("step='build' (dry run first)" if step == "inventory" else
                     "build again without dry_run" if dry_run else
                     f"split_tree(tree='datasets:{tree}'), then upload_hf(tree='datasets:{tree}')"),
            # The build downloads and writes thousands of pages (#737).
            **start_and_peek("oai-gt-import", argv,
                             own_unit=(step == "build" and not dry_run))}


LETTER_ID_RE = re.compile(r"^lassberg-letter-[0-9]{4}$")


def _upload_sources() -> dict[str, Optional[Path]]:
    """The roots a letter-wise upload may read digitisations from, by name."""
    return {"archive": config.ATR_PAGE_CACHE_ARCHIVE or None,
            "cache": config.page_cache_dir()}


def transkribus_letters_argv(collection: str, *, letter: Optional[str] = None,
                             all_letters: bool = False, dry_run: bool = True,
                             source: str = "archive") -> list[str]:
    """The argv for one ``upload-transkribus --by-letter`` run (#713).

    The collection must be one the configuration allows uploads into; the
    source is a root by name; a real upload is one letter or, once a first
    letter is in the collection (the CLI checks), all of them.
    """
    import transkribus as tk

    collection = str(collection or "").strip()
    allowed = tk.upload_collections()
    if collection not in allowed:
        raise JobError(
            f"collection {collection!r} is not one uploads may go to — allowed: "
            f"{', '.join(allowed) or 'none (set TRANSKRIBUS_UPLOAD_COLLECTIONS)'}")
    roots = _upload_sources()
    if source not in roots:
        raise JobError(f"source is one of {', '.join(roots)}, got {source!r}")
    if not roots[source]:
        raise JobError(f"source {source!r} is not configured on this server")
    if letter and all_letters:
        raise JobError("letter or all_letters, not both")
    argv = [_python(), "-m", "agentic_historian", "upload-transkribus", "--by-letter",
            "--collection", collection, "--cache-dir", str(config.page_cache_dir()),
            "--source", str(roots[source])]
    if letter:
        if not LETTER_ID_RE.match(letter):
            raise JobError(f"letter is an edition id like lassberg-letter-0952, got {letter!r}")
        argv += ["--letter", letter]
    if all_letters:
        argv.append("--all")
    if dry_run:
        argv.append("--dry-run")
    elif not (letter or all_letters):
        raise JobError("a real upload is one letter (letter=…) first, then all_letters=true")
    return argv


def transkribus_letters_job(collection: str, *, letter: Optional[str] = None,
                            all_letters: bool = False, dry_run: bool = True,
                            source: str = "archive") -> dict:
    argv = transkribus_letters_argv(collection, letter=letter, all_letters=all_letters,
                                    dry_run=dry_run, source=source)
    return {"ok": True, "collection": collection, "dry_run": dry_run,
            "letter": letter, "all_letters": all_letters,
            "next": (("look at the plan; then all_letters=true with dry_run=false"
                      if all_letters else
                      "look at the plan; then one letter with dry_run=false") if dry_run else
                     "look at the letter in the Transkribus interface, then all_letters=true"
                     if letter else "the server ingests the uploads as jobs; check the collection"),
            **start_and_peek("transkribus-letters", argv)}


def transkribus_collections_job(*, name: Optional[str] = None,
                                collection: Optional[str] = None,
                                limit: int = 200, offset: int = 0) -> dict:
    """Collections and documents the Transkribus account sees (#714). Read-only,
    synchronous: two API calls, no page content."""
    import transkribus as tk

    if name is not None and (len(name) > 64 or not name.strip()):
        raise JobError("name is a part of a collection name, 1–64 characters")
    if collection is not None and not re.fullmatch(r"[0-9]{1,10}", str(collection)):
        raise JobError(f"collection is a Transkribus id (digits), got {collection!r}")
    if not (isinstance(limit, int) and 1 <= limit <= 1000 and isinstance(offset, int) and offset >= 0):
        raise JobError("limit is 1–1000, offset ≥ 0")
    try:
        return tk.collections_overview(name=name, collection=collection,
                                       limit=limit, offset=offset)
    except tk.TranskribusError as exc:
        raise JobError(str(exc)) from None


#: 17 for the timestamp and its hyphen, the rest the model id, so the whole stays
#: within ``atr_status.JOB_ID_MAX`` — and without ``:``, which that rule refuses.
TRAIN_JOB_ID_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[A-Za-z0-9_.-]{1,111}$")


def train_spec_argv(spec: str, action: str = "request", *,
                    job_id: Optional[str] = None) -> list[str]:
    """The argv for one ``train-spec`` run (#715): a spec by name, one action."""
    import train_spec as tsp

    if action not in tsp.ACTIONS:
        raise JobError(f"action must be one of {', '.join(tsp.ACTIONS)}, got {action!r}")
    names = [n.strip().removesuffix(".json") for n in (spec or "").split(",") if n.strip()]
    if not names:
        raise JobError("name a spec")
    if len(names) > 1 and action != "ubelix":
        raise JobError("several specs only for action='ubelix' — the others send or follow one run")
    for name in names:
        if name not in tsp.spec_names():
            raise JobError(f"no spec {name!r} under training/specs/ — there are: "
                           f"{', '.join(tsp.spec_names()) or 'none'}")
    argv = [_python(), "-m", "agentic_historian", "train-spec", "--spec", ",".join(names),
            "--action", action]
    if job_id:
        if action != "status" or not TRAIN_JOB_ID_RE.match(job_id):
            raise JobError("job_id is a trainer job id (20261022T134133Z-<model>), for status")
        argv += ["--job-id", job_id]
    return argv


def train_spec_job(spec: str, action: str = "request", *, job_id: Optional[str] = None) -> dict:
    argv = train_spec_argv(spec, action, job_id=job_id)
    return {"ok": True, "spec": spec, "action": action,
            **start_and_peek(f"train-spec-{action}", argv)}


def upload_hf_job(tree: str, repo_id: Optional[str] = None,
                  dry_run: bool = True) -> dict:
    """Upload an export tree to the hub, as a job. Private, always.

    ``tree`` is a **name** under VLM_TEST_ROOT, where `export_hf` writes — the
    same rule `keys_from` follows, so a caller chooses which export to upload and
    never a path on the host.
    """
    path = resolve_tree(tree)
    argv = upload_hf_argv(path, repo_id=repo_id, dry_run=dry_run)
    return {"ok": True, "tree": str(path), "private": True,
            **start_and_peek("upload-hf", argv, own_unit=not dry_run)}


def upload_card_argv(card: str, *, repo_id: Optional[str] = None,
                     dry_run: bool = True) -> list[str]:
    """The exact argv for one ``upload-hf-card`` run. No token in it."""
    argv = [_python(), "-m", "agentic_historian", "upload-hf-card", "--card", card]
    if repo_id:
        argv += ["--repo-id", repo_id]
    if dry_run:
        argv.append("--dry-run")
    return argv


def upload_card_job(card: str, repo_id: Optional[str] = None,
                    dry_run: bool = True) -> dict:
    """Upload a dataset card as a job (#691). The card is a **name** under
    ``docs/`` (``hf-dataset-card*.md``), never a path; the repository id is
    validated here before a job starts. Two network calls and an upload of a
    few kilobytes — a job all the same, so the reply is a handle and the log,
    and the token stays in the process environment."""
    import hf_export as hf

    try:
        path = hf.resolve_card(card)
    except (ValueError, FileNotFoundError) as exc:
        raise JobError(str(exc)) from exc
    if repo_id is not None and not hf._REPO_ID_RE.match(repo_id):
        raise JobError(f"repo id {repo_id!r} is not owner/name")
    argv = upload_card_argv(path.name, repo_id=repo_id, dry_run=dry_run)
    return {"ok": True, "card": str(path), "repo_id": repo_id or hf.DEFAULT_REPO_ID,
            **start_and_peek("upload-hf-card", argv)}


def pull_argv(folder: Optional[str] = None, *, limit: Optional[int] = None,
              list_only: bool = False) -> list[str]:
    argv = [_python(), "-m", "agentic_historian", "pull-share"]
    if folder is not None:
        if "/" in folder and folder.startswith("/"):
            raise JobError("folder is a path inside the share, not an absolute path")
        argv += ["--folder", folder]
    if limit is not None:
        argv += ["--limit", str(int(limit))]
    if list_only:
        argv.append("--list")
    return argv


# ── the job itself ───────────────────────────────────────────────────────────

@dataclass
class Job:
    job_id: str
    kind: str
    argv: list[str]
    started_at: str
    pid: Optional[int] = None
    run: Optional[str] = None
    state: str = "running"
    exit_code: Optional[int] = None
    finished_at: Optional[str] = None
    progress: dict = field(default_factory=dict)
    #: Set for a failed or vanished job whose cgroup counter says something (#736).
    memory: Optional[dict] = None
    #: A heavy job's own systemd user unit (#737): name, requested and applied limit.
    unit: Optional[dict] = None

    def as_dict(self) -> dict:
        out = {
            "job_id": self.job_id, "kind": self.kind, "state": self.state,
            "started_at": self.started_at, "finished_at": self.finished_at,
            "exit_code": self.exit_code, "pid": self.pid, "run": self.run,
            "argv": self.argv, "progress": self.progress,
        }
        if self.memory is not None:
            out["memory"] = self.memory
        if self.unit is not None:
            out["unit"] = self.unit
        return out


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _job_dir(job_id: str) -> Path:
    if not re.match(r"^[0-9A-Za-z_.-]{1,64}$", job_id or ""):
        raise JobError(f"invalid job id {job_id!r}")
    return jobs_root() / job_id


# ── heavy jobs in their own unit (#737) ──────────────────────────────────────
#
# The server runs with MemoryMax=200M, and a job started from it shares that
# budget: on 25.10. a 7.8 GB upload pushed the cgroup over and the kernel
# killed `pagexml-hf` and the MCP server with it. A heavy job therefore runs in
# its own transient systemd **user** unit with its own MemoryMax — an OOM there
# ends the job, not the server. Where no user manager is reachable (it runs
# only while the account is logged in, unless lingering is enabled) the job is
# refused with the commands to run it by hand instead: never quietly under the
# server's 200 MB again.

#: Where systemd keeps the user managers' runtime directories.
USER_RUNTIME = Path("/run/user")

#: Variables a unit must not inherit from the server: systemd's own, which
#: describe the server's unit and would mislead the job's.
_SYSTEMD_OWN_ENV = frozenset({
    "INVOCATION_ID", "JOURNAL_STREAM", "NOTIFY_SOCKET", "MANAGERPID",
    "SYSTEMD_EXEC_PID", "LISTEN_PID", "LISTEN_FDS", "LISTEN_FDNAMES",
    "WATCHDOG_PID", "WATCHDOG_USEC", "MAINPID"})
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MEMORY_RE = re.compile(r"^[0-9]+[KMGT]?$")
#: `systemctl is-active` answers that mean the unit still has work in it.
_UNIT_RUNNING = frozenset({"active", "activating", "deactivating", "reloading"})


def _user_env() -> dict:
    """The environment that finds this account's user manager from a system
    service, which has neither variable set."""
    runtime = USER_RUNTIME / str(os.getuid())
    return {**os.environ, "XDG_RUNTIME_DIR": str(runtime),
            "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/bus"}


def _systemctl(*args: str, timeout: float = 10) -> Optional[subprocess.CompletedProcess]:
    """``systemctl --user …`` against this account's manager; None when it
    could not be asked at all."""
    tool = shutil.which("systemctl")
    if not tool:
        return None
    try:
        return subprocess.run([tool, "--user", *args], capture_output=True, text=True,
                              env=_user_env(), timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None


def user_manager() -> Optional[str]:
    """None when a heavy job can get its own unit here, else why not."""
    if not shutil.which("systemd-run"):
        return "systemd-run is not on PATH"
    runtime = USER_RUNTIME / str(os.getuid())
    if not ((runtime / "bus").exists() or (runtime / "systemd" / "private").exists()):
        return (f"no systemd user manager for uid {os.getuid()} ({runtime} holds "
                f"no bus) — it runs only while the account is logged in, unless "
                f"lingering is enabled")
    answer = _systemctl("is-system-running")
    state = answer.stdout.strip() if answer is not None else None
    if state not in ("running", "degraded"):
        return f"the user manager does not answer as running (it says {state or 'nothing'!r})"
    if not _MEMORY_RE.match(str(config.ATR_JOB_MEMORY_MAX)):
        return (f"ATR_JOB_MEMORY_MAX={config.ATR_JOB_MEMORY_MAX!r} is not a size "
                f"systemd reads (e.g. 2G, 1536M)")
    return None


def unit_name(job_id: str) -> str:
    return f"ah-job-{job_id}"


def unit_argv(job_id: str, directory: Path, cwd: str) -> list[str]:
    """`systemd-run --user` for one job. The server's environment is passed **by
    name** (``--setenv=NAME``): systemd-run takes the values from its own
    environment, so no token ever stands in this argv or in ``ps``."""
    names = sorted(n for n in os.environ
                   if _ENV_NAME.match(n) and n not in _SYSTEMD_OWN_ENV)
    return ["systemd-run", "--user", f"--unit={unit_name(job_id)}", "--collect",
            "--quiet", "-p", f"MemoryMax={config.ATR_JOB_MEMORY_MAX}",
            # The child is what the kernel kills; the runner must live on to
            # write the exit code and the counters (#736).
            "-p", "OOMPolicy=continue",
            f"--working-directory={cwd}",
            *[f"--setenv={n}" for n in names],
            _python(), str(RUNNER), str(directory)]


def terminal_fallback(kind: str, argv: Sequence[str], reason: str) -> str:
    """The refusal of a heavy job that cannot have its own unit — with what to
    run instead, generated from the job's own argv (#737, way C)."""
    import shlex

    import host_resources

    limit = host_resources.memcg_state()["max"]
    cwd = Path(config.BASE_DIR).parent
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    user = os.environ.get("USER") or os.environ.get("LOGNAME") or str(os.getuid())
    return (
        f"not started: `{kind}` runs in its own systemd unit with "
        f"MemoryMax={config.ATR_JOB_MEMORY_MAX}, and that is not possible here — "
        f"{reason}. Under the server's own limit "
        f"({host_resources.fmt_bytes(limit)}) a job this size killed the server "
        f"with it on 25.10., so it is not started there either.\n\n"
        f"Run it from a shell on the host (its log stays outside the session):\n"
        f"  cd {shlex.quote(str(cwd))} && PYTHONUNBUFFERED=1 nohup "
        f"{shlex.join(argv)} > {kind}-{stamp}.log 2>&1 &\n\n"
        f"Or make the unit route possible, once, with sudo on the host:\n"
        f"  sudo loginctl enable-linger {user}")


def start(kind: str, argv: Sequence[str], *, run: Optional[str] = None,
          cwd: Optional[Path] = None, own_unit: bool = False) -> Job:
    """Launch ``argv`` detached, and return the handle immediately.

    ``start_new_session=True`` puts the child in its own session and process
    group. That is necessary and not sufficient: the child stays in the service's
    cgroup, so surviving a restart also takes ``KillMode=process`` in the unit.
    With the ``mixed`` this shipped with, systemd SIGKILLed the whole cgroup after
    the main process went, and every running job died with the deploy.

    ``own_unit`` (#737) starts it in a transient systemd user unit with its own
    MemoryMax instead — out of the server's cgroup altogether — or refuses it
    with the commands to run it by hand (:func:`terminal_fallback`).
    """
    if own_unit:
        reason = user_manager()
        if reason:
            raise JobError(terminal_fallback(kind, argv, reason))
    job_id = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}"
    directory = jobs_root() / job_id
    directory.mkdir(parents=True)
    meta = {"job_id": job_id, "kind": kind, "argv": list(argv),
            "started_at": _now(), "run": run,
            "cwd": str(cwd or Path(config.BASE_DIR).parent)}
    meta_path = directory / "meta.json"
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")

    if own_unit:
        meta["unit"] = unit_name(job_id)
        meta["memory_max"] = str(config.ATR_JOB_MEMORY_MAX)
        meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        launch = unit_argv(job_id, directory, meta["cwd"])
        launch[0] = shutil.which("systemd-run") or launch[0]
        try:
            done = subprocess.run(launch, capture_output=True, text=True,  # noqa: S603
                                  env=_user_env(), timeout=60)
            failure = None if done.returncode == 0 else (
                done.stderr.strip() or f"systemd-run exited {done.returncode}")
        except (OSError, subprocess.SubprocessError) as exc:
            failure = str(exc)
        if failure:
            shutil.rmtree(directory, ignore_errors=True)
            raise JobError(terminal_fallback(kind, argv, f"systemd-run failed: {failure}"))
        return Job(job_id=job_id, kind=kind, argv=list(argv), started_at=meta["started_at"],
                   run=run, state="running",
                   unit={"name": meta["unit"], "memory_max": meta["memory_max"]})

    # The child is _run.py, not the batch itself: it outlives the server (which
    # will be restarted) and outlives the batch by one write, which is what makes
    # "finished cleanly" distinguishable from "was killed".
    proc = subprocess.Popen(  # noqa: S603 — a fixed script plus one directory path
        [_python(), str(RUNNER), str(directory)],
        cwd=meta["cwd"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    meta["pid"] = proc.pid
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return Job(job_id=job_id, kind=kind, argv=list(argv), started_at=meta["started_at"],
               pid=proc.pid, run=run, state="running")


def _alive(pid: Optional[int]) -> bool:
    """Whether the job's runner still runs.

    A runner this server started is its child, and a child that has ended stays a
    zombie until its parent reaps it — ``os.kill(pid, 0)`` succeeds on a zombie.
    Seen on tei 02.11.2026: the runner of a finished survey sat ``<defunct>`` under
    ``atr-mcp`` for 75 minutes. Harmless for that job (it had written its exit
    code), but a runner killed before writing one would have been reported
    "running" instead of "vanished" for as long as the zombie lived. So: reap our
    own child first, ask the kernel second. ``waitpid`` on this one pid only —
    never ``-1``, which would take exit statuses from ``subprocess.run`` calls
    elsewhere in the server. A pid that is not our child (the server was
    restarted since the job began) raises ``ChildProcessError``; then the kernel
    answers as before.
    """
    if not pid:
        return False
    try:
        reaped, _ = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        reaped = 0
    if reaped == pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:      # someone else's pid — alive, not ours
        return True
    return True


def run_progress(run: Optional[str]) -> dict:
    """Pages written so far, per model, read from the run's own output.

    ``atr_batch`` writes one ``.json`` per page per model and treats what is on
    disk as its state; counting those files is therefore not an approximation of
    progress, it is the same number the runner itself would compute on resume.
    """
    if not run:
        return {}
    run_dir = Path(config.VLM_TEST_ROOT) / run
    if not run_dir.is_dir():
        return {}
    per_model, leases = {}, {}
    for child in sorted(run_dir.iterdir()):
        if child.is_dir():
            per_model[child.name] = len(page_files(child))
            lease = read_lease(child)
            if lease is not None:
                leases[child.name] = lease
    out: dict = {"run_dir": str(run_dir), "pages_written": per_model}
    if leases:
        # What the run took off the card, while it still holds it (#474): which
        # engines are down because of this run, and since when.
        out["leases"] = leases
    report = run_dir / "report.md"
    if report.is_file():
        out["report"] = str(report)
    return out


# ── reading a run's transcriptions ───────────────────────────────────────────

def _run_dir(run: str) -> Path:
    """The run's directory under ``VLM_TEST_ROOT``, or a ``JobError``.

    The name is validated first, so the join cannot leave the root.
    """
    directory = Path(config.VLM_TEST_ROOT) / validate_run(run)
    if not directory.is_dir():
        raise JobError(f"no run directory for {run!r}")
    return directory


def _model_dir(run: str, model: str) -> Path:
    directory = _run_dir(run) / validate_models([model])[0]
    if not directory.is_dir():
        raise JobError(f"run {run!r} has no output for model {model!r}")
    return directory


def _page_path(directory: Path, key: str) -> Path:
    """``<key>.txt`` inside ``directory``, or a ``JobError``.

    Keys are filenames the runner chose from the corpus, so they carry whatever
    the archive's folders carry — spaces, umlauts, parentheses. A charset check
    would reject real pages, so this checks the thing that actually matters: the
    *resolved* path has to stay inside the model's directory. That catches
    ``../`` and a symlink pointing out of it alike, which a regex would not.
    """
    root = directory.resolve()
    candidate = (directory / f"{key}.txt").resolve()
    if candidate != root and root not in candidate.parents:
        raise JobError(f"key {key!r} does not name a page in this run")
    if not candidate.is_file():
        raise JobError(f"no transcription for key {key!r}")
    return candidate


def _was_truncated(txt_path: Path) -> Optional[bool]:
    """Whether the model stopped at the token ceiling, from the sibling JSON.

    A page cut off at the ceiling comes back as an ordinary success and reads as
    a normal transcription until the last line; the flag is the only thing that
    distinguishes it, so it travels with every text this module hands out.
    """
    try:
        data = json.loads(txt_path.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return bool(data.get("truncated"))


def list_outputs(run: str, model: Optional[str] = None) -> dict:
    """What a run holds: per model, how many pages and which keys.

    The inventory a caller needs before asking for text — `read_outputs` pages
    through the same keys in the same order.
    """
    directory = _run_dir(run)
    wanted = validate_models([model])[0] if model else None
    models: dict = {}
    for child in sorted(directory.iterdir()):
        if not child.is_dir() or (wanted and child.name != wanted):
            continue
        keys = sorted(p.stem for p in child.glob("*.txt"))
        entry: dict = {"pages": len(keys), "keys": keys[:MAX_LISTED_KEYS]}
        if len(keys) > MAX_LISTED_KEYS:
            entry["keys_omitted"] = len(keys) - MAX_LISTED_KEYS
        models[child.name] = entry
    if wanted and wanted not in models:
        raise JobError(f"run {run!r} has no output for model {model!r}")
    out: dict = {"run": run, "run_dir": str(directory), "models": models}
    extras = sorted(p.name for p in directory.glob("*.*") if p.is_file())
    if extras:
        out["run_files"] = extras
    return out


def score_job(runs: Sequence[str], gt_dir: Optional[str] = None,
              limit: Optional[int] = None,
              keys_out: Optional[str] = None,
              writer_agreement: bool = False) -> dict:
    """Start a scoring run and report whatever is true within the grace period.

    Validates exactly what `score_ground_truth` validated — run names, a
    ground-truth directory under the root, a key file name under it — and then
    hands the work to the documented CLI as a job instead of doing it inside the
    server. 552 pages against eight readings takes about a quarter of an hour,
    which no request timeout survives.

    The full report goes to a file beside the run outputs; stdout gets the
    summary, so the comparison table is the last thing in the log and `job_log`
    returns it.
    """
    names = _score_run_names(runs)
    folder = _score_gt_dir(gt_dir)
    keys_file = keys_file_to_write(keys_out) if keys_out else None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    out = Path(config.VLM_TEST_ROOT) / f"score-gt-{stamp}.md"
    argv = score_argv([_run_dir(n) for n in names], gt_dir=folder, limit=limit,
                      keys_out=keys_file, out=out,
                      writer_agreement=writer_agreement,
                      match=_score_match(gt_dir))
    return {"ok": True, "runs": names, "ground_truth_dir": str(folder),
            "report": str(out),
            # The per-page table as data, for `score_report` (#689).
            "report_json": str(out.with_suffix(".json")),
            "report_name": out.stem,
            "keys_file": str(keys_file) if keys_file else None,
            **start_and_peek("score-gt", argv)}


def resolve_score_report(name: str) -> Path:
    """The JSON of a scoring report, by **name** under ``VLM_TEST_ROOT``.

    The name is what `score_job` returns as ``report_name`` — the stem,
    ``score-gt-<stamp>``; a trailing ``.md`` or ``.json`` is tolerated because
    that is how the path appears in a job's reply. Validated like a run name,
    so the join cannot leave the root.
    """
    stem = (name or "").strip()
    for suffix in (".json", ".md"):
        if stem.endswith(suffix):
            stem = stem[:-len(suffix)]
    stem = validate_run(stem)
    path = Path(config.VLM_TEST_ROOT) / f"{stem}.json"
    if path.is_file():
        return path
    if path.with_suffix(".md").is_file():
        raise JobError(
            f"report {stem!r} has no JSON beside it — it was written before the "
            f"report became data (#689); run `score_ground_truth` again and the "
            f"new report will have one")
    raise JobError(f"no scoring report {stem!r} under VLM_TEST_ROOT — "
                   f"`score_ground_truth` names one as `report_name`")


def score_report(name: str, offset: int = 0, limit: int = 50,
                 located_only: bool = False) -> dict:
    """A scoring report's table and pages, as data, paged (#689).

    Everything the Markdown report holds and a session could not read: the
    comparison table (``by_reading``), the status mix, the files that could
    not be scored, and per page the located key, the status, and each
    reading's CER with its runner-up and whether the match is confident.
    ``not_located`` names the pages that are in no row of the table — on
    2026-10-22 three of 38, and *which three* was the question.

    Paged like `read_pages`, and the reply says what it left out
    (``remaining``, ``next_offset``). ``located_only`` drops the pages whose
    identity is unsettled, which is the view to take when reading CERs: an
    unlocated page's CER is its distance to whichever corpus page happened to
    be least unlike it, not a reading error.
    """
    path = resolve_score_report(name)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise JobError(f"cannot read {path.name}: {exc}") from exc
    pages = list(data.get("pages") or [])
    not_located = [p.get("file") for p in pages if not p.get("located_key")]
    if located_only:
        pages = [p for p in pages if p.get("located_key")]
    offset = max(0, int(offset))
    limit = max(1, int(limit))
    window = pages[offset:offset + limit]
    head = {k: v for k, v in data.items() if k != "pages"}
    return {"ok": True, "report": str(path), "name": path.stem, **head,
            "not_located": not_located,
            "pages_total": len(pages), "offset": offset,
            "returned": len(window),
            "remaining": max(0, len(pages) - offset - len(window)),
            "next_offset": (offset + len(window)
                            if offset + len(window) < len(pages) else None),
            "pages": window}


def _score_run_names(runs: Sequence[str]) -> list[str]:
    """The run names to score, validated and unique."""
    names: list[str] = []
    for r in runs or []:
        name = validate_run(r)
        if name in names:
            raise JobError(f"run {name!r} given twice")
        names.append(name)
    if not names:
        raise JobError("scoring needs at least one run")
    if len(names) > MAX_COMPARE_RUNS:
        raise JobError(f"{len(names)} runs requested; at most {MAX_COMPARE_RUNS}")
    return names


def _score_gt_dir(gt_dir: Optional[str]) -> Path:
    """A ground-truth directory under the root, or the root itself — or a
    dataset project by name, ``datasets:<tree>/<project>``, whose ``page/``
    folder holds the reference text (#752)."""
    if gt_dir and gt_dir.strip().startswith(DATASETS_PREFIX):
        return dataset_project(gt_dir)
    root = Path(config.GT_ROOT)
    folder = root / validate_run(gt_dir) if gt_dir else root
    if not folder.is_dir():
        raise JobError(f"no ground truth at {folder}")
    return folder


def _score_match(gt_dir: Optional[str]) -> Optional[str]:
    """``name`` for a dataset project, where each ``page/<stem>.xml`` is the
    reading stored under ``<stem>`` and a page a model read badly must stay in
    its row (#758); otherwise the CLI's default, which takes a name where it
    finds one and content elsewhere."""
    if gt_dir and gt_dir.strip().startswith(DATASETS_PREFIX):
        return "name"
    return None


def score_ground_truth(runs: Sequence[str], gt_dir: Optional[str] = None,
                       limit: Optional[int] = None,
                       keys_out: Optional[str] = None) -> dict:
    """Score runs' readings against hand-corrected pages, by name not by path.

    ``gt_dir`` is a directory **under the ground-truth root**, validated the same
    way a run name is: a remote caller chooses which harvest to score against and
    can never reach a directory outside it. Default is the root itself.

    The only measurement in this project that is quality rather than disagreement,
    because here one side is truth.
    """
    names = _score_run_names(runs)
    folder = _score_gt_dir(gt_dir)

    from gt_score import GroundTruthError, expand_gt_paths, score_run_dirs

    try:
        files = expand_gt_paths([str(folder)])
        if limit is not None:
            files = files[:max(1, int(limit))]
        scored, unusable, report = score_run_dirs(
            files, [_run_dir(n) for n in names],
            match=_score_match(gt_dir) or "auto")
    except GroundTruthError as exc:
        raise JobError(str(exc)) from exc

    keys_file = None
    if keys_out:
        # Located, not merely agreed: with one reading the readings agree with
        # themselves, and a key that names the wrong page sends every model to
        # read it and scores the result against this page's truth.
        keys = sorted({s.located for s in scored if s.located})
        if not keys:
            raise JobError("no page was matched confidently enough to name a "
                           "key — nothing to write")
        dest = Path(config.GT_ROOT) / validate_run(keys_out)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(
            f"# page keys of {len(keys)} located ground-truth page(s), "
            f"for `atr-batch --keys-from`\n"
            f"# from {len(scored)} scored page(s) in {folder.name}\n"
            + "\n".join(keys) + "\n", encoding="utf-8")
        keys_file = {"name": dest.name, "path": str(dest), "pages": len(keys)}

    from gt_score import report_data

    return {
        "runs": names,
        "ground_truth_dir": str(folder),
        "keys_file": keys_file,
        # The same data the CLI writes beside its report (#689): one shape,
        # whether the scoring ran here or as a job.
        **report_data(scored, unusable),
        "report_md": report[:40000],
    }


def _status_mix(scored: Sequence) -> dict:
    """Kept for callers; the definition moved to `gt_score.status_mix` (#689)."""
    from gt_score import status_mix
    return status_mix(scored)


def merge_runs(runs: Sequence[str], run: str,
               dry_run: bool = False) -> dict:
    """One run holding the best attempt at each page (#624).

    The runs are **ordered** and named, never pathed: each goes through
    `validate_run` and is joined onto ``VLM_TEST_ROOT``, same containment rule
    as every tool on this path. The destination is a new run name under the same
    root and may not be one of the inputs.

    Why this exists: an empty answer is on some pages a property of the attempt
    (#623), so a corpus wants the best of several attempts — and `publish-batch`
    publishes one directory. Ranking is by verdict, not by length.
    """
    names: list[str] = [validate_run(r) for r in runs or []]
    if not names:
        raise JobError("merging needs at least one run")
    if len(names) > MAX_COMPARE_RUNS:
        raise JobError(f"{len(names)} runs requested; at most {MAX_COMPARE_RUNS}")
    if len(set(names)) != len(names):
        raise JobError("a run is given twice — the order would be meaningless")

    target = validate_run(run)
    if target in names:
        raise JobError(f"{target!r} is also an input run")

    root = Path(config.VLM_TEST_ROOT)
    for name in names:
        if not (root / name).is_dir():
            raise JobError(f"no run directory for {name!r}")

    import atr_batch as batch
    import provenance

    report = batch.merge_runs([root / n for n in names], root / target,
                              dry_run=dry_run)
    out: dict = {
        "run": target,
        "code": provenance.code_state(),
        "dry_run": bool(dry_run),
        "pages": report.pages,
        "runs": report.runs,
        "per_run": report.per_run(),
        "improved": [
            {"key": c.key, "run": c.run, "attempt": c.attempt,
             "verdict": c.verdict,
             "considered": [{"run": r, "verdict": v} for r, v in c.considered]}
            for c in report.improved
        ],
        "only_later": [c.key for c in report.only_later],
        "report_md": batch.format_merge_report(report)[:40000],
    }
    if not dry_run:
        out["report"] = str(batch.write_report(
            batch.report_from_outputs(root / target)))
    return out


def flagged_keys(run: str, keys_out: Optional[str] = None) -> dict:
    """The pages a run's own output shows as unusable, as a selection.

    Rebuilt from the results on disk rather than read out of ``report.md``: a
    resumed run's report counts most of its corpus as skipped and says nothing
    about whether those pages came back empty, so the file is the one place the
    answer is known to be incomplete (`atr_batch.report_from_outputs`).

    ``keys_out`` names a file under the ground-truth root — a name, never a path,
    exactly as `start_batch` reads one — so the list this writes is the list
    `start_batch(keys_from=...)` takes back. That handover is the point: before
    it, re-reading the pages a report flags meant reading Markdown and typing
    keys out by hand (#616).

    The counts come back as the classifier's own ``verdicts`` table, so a verdict
    added to `page_quality` appears here without anybody remembering to pass it
    through (#620). Note the asymmetry with ``batch_report``: the ``report_md``
    it returns is the file the *run* wrote, with the columns the code had then,
    while everything here is recomputed now.
    """
    run = validate_run(run)
    run_dir = Path(config.VLM_TEST_ROOT) / run
    if not run_dir.is_dir():
        raise JobError(f"no run directory for {run!r}")

    import atr_batch as batch
    import provenance

    report = batch.report_from_outputs(run_dir)
    if not report.models:
        raise JobError(f"no model output under {run_dir}")
    keys = report.flagged_keys
    out: dict = {
        "run": run,
        # Which code answered, and whether it is the code on disk (#621). These
        # numbers are computed *in the server process*, so a `git pull` without
        # a restart leaves them the old code's answer while the checkout reports
        # the new commit. `stale: true` says the reply is out of date; `stale:
        # null` says it cannot be established, which is not the same as false.
        "code": provenance.code_state(),
        "flagged": len(keys),
        # Capped in the reply, complete in the file: a thousand keys is not an
        # answer a caller can read, and truncating the *file* would hand back a
        # selection quietly shorter than the defect it names.
        "keys": keys[:200],
        "keys_shown": min(len(keys), 200),
        # `verdicts` rather than one field per defect (#620). The four counts
        # stayed and `deliberated` was added in the same breath as the verdict
        # that produces it — and then #619 added that verdict to the classifier
        # while this dict kept listing three. Asked how many pages of the
        # 300-page run argue with themselves, the reply could not say, and said
        # nothing rather than saying so: a zero that means "not asked" is the
        # failure this whole report exists to prevent.
        #
        # So the reply carries the classifier's own verdict table, which gains a
        # key whenever `page_quality` gains a verdict and cannot fall behind it.
        "per_model": [
            {"model": m.model, "pages": m.done, "verdicts": dict(m.verdicts),
             "empty": m.empty, "repetitive": m.repetitive,
             "deliberated": m.deliberated, "truncated": m.truncated,
             "flagged": len(m.flagged_keys)}
            for m in report.models
        ],
    }
    if keys_out:
        target = keys_file_to_write(keys_out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(keys) + ("\n" if keys else ""),
                          encoding="utf-8")
        out["keys_file"] = target.name
        out["keys_path"] = str(target)
    return out


def compare_readings(runs: Sequence[str], min_chars: Optional[int] = None,
                     worst: int = 10) -> dict:
    """Pairwise disagreement between the readings of two or more runs.

    Runs are named, never pathed: the names go through :func:`validate_run` and
    are joined onto ``VLM_TEST_ROOT``, so a remote caller chooses *which* runs to
    compare and can never reach a directory outside the root. Same rule as every
    other tool on this path.

    Returns the numbers in structured form **and** the rendered report. The
    structured half is what a caller reasons with; the markdown is what a human
    reads, and re-deriving one from the other is how the two drift apart.
    """
    names: list[str] = []
    for r in runs or []:
        name = validate_run(r)
        if name in names:
            raise JobError(f"run {name!r} given twice — nothing to compare")
        names.append(name)
    if len(names) < 2:
        raise JobError("comparing needs at least two runs")
    if len(names) > MAX_COMPARE_RUNS:
        raise JobError(f"{len(names)} runs requested; at most {MAX_COMPARE_RUNS}")

    from compare_runs import SUBSTANTIAL_CHARS, compare_run_dirs

    comparison, report = compare_run_dirs(
        [_run_dir(n) for n in names],
        worst=max(0, min(int(worst), 50)),
        min_chars=SUBSTANTIAL_CHARS if min_chars is None else max(0, int(min_chars)),
    )
    return {
        "runs": names,
        "readings": [{"label": r.label, "pages": len(r.pages),
                      "mean_chars_compared": round(r.chars(comparison.compared), 1)}
                     for r in comparison.readings],
        "common_pages": len(comparison.common),
        "compared_pages": len(comparison.compared),
        "too_short": len(comparison.short),
        "empty_everywhere": len(comparison.all_empty),
        "empty_one_sided": {k: len(v) for k, v in comparison.one_sided_empty.items()},
        "min_chars": comparison.min_chars,
        "no_merge_cer": comparison.no_merge_cer,
        "pairs": [{"a": p.a, "b": p.b, "pages": p.pages,
                   "median_disagreement": round(p.median_disagreement, 4),
                   "p90_disagreement": round(p.p90_disagreement, 4),
                   "above_no_merge": p.above_no_merge,
                   "worst": [{"key": k, "disagreement": round(v, 4)}
                             for k, v in p.worst]}
                  for p in comparison.pairs],
        "report_md": report[:40000],
    }


def read_outputs(run: str, model: str, keys: Optional[Sequence[str]] = None,
                 offset: int = 0, limit: int = 10) -> dict:
    """The transcriptions themselves, capped and paged.

    Without ``keys`` it walks the model's pages in key order from ``offset``;
    with them it reads exactly those. Either way the reply says what it left
    out — how many pages remain, and whether a text was cut to fit — because the
    caller is usually copying these somewhere else, and a silent gap there
    becomes a corpus with holes nobody can see.
    """
    directory = _model_dir(run, model)
    limit = max(1, min(int(limit), MAX_READ_PAGES))
    offset = max(0, int(offset))

    if keys:
        selected = [str(k) for k in keys][:MAX_READ_PAGES]
        remaining = 0
    else:
        available = sorted(p.stem for p in directory.glob("*.txt"))
        selected = available[offset:offset + limit]
        remaining = max(0, len(available) - (offset + len(selected)))

    pages, budget = [], READ_BUDGET_CHARS
    for index, key in enumerate(selected):
        path = _page_path(directory, key)
        text = path.read_text(encoding="utf-8")
        entry: dict = {"key": key, "chars": len(text),
                       "truncated_by_model": _was_truncated(path)}
        room = min(MAX_PAGE_CHARS, budget)
        if len(text) > room:
            entry["text"] = text[:room]
            entry["text_cut"] = True
        else:
            entry["text"] = text
        budget -= len(entry["text"])
        pages.append(entry)
        if budget <= 0 and index + 1 < len(selected):
            remaining += len(selected) - (index + 1)
            break

    return {"run": run, "model": model, "offset": offset,
            "returned": len(pages), "remaining": remaining,
            "next_offset": offset + len(pages) if remaining and not keys else None,
            "pages": pages}


def status(job_id: str) -> Job:
    directory = _job_dir(job_id)
    meta_path = directory / "meta.json"
    if not meta_path.is_file():
        raise JobError(f"no such job: {job_id}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    job = Job(job_id=meta["job_id"], kind=meta.get("kind", "?"),
              argv=meta.get("argv", []), started_at=meta.get("started_at", "?"),
              pid=meta.get("pid"), run=meta.get("run"))
    unit = meta.get("unit")
    if unit:
        job.unit = {"name": unit, "memory_max": meta.get("memory_max"),
                    "applied": _applied_limit(directory)}

    recorded = directory / "exit_code"
    if recorded.is_file():
        job.exit_code = int(recorded.read_text().strip() or -1)
        job.state = "done" if job.exit_code == 0 else "failed"
        job.finished_at = datetime.fromtimestamp(
            recorded.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
    elif unit:
        answer = _systemctl("is-active", unit)
        if answer is None:
            # Not "vanished": the unit may be running; it could not be asked.
            job.state = "unknown"
        else:
            job.state = "running" if answer.stdout.strip() in _UNIT_RUNNING else "vanished"
    elif _alive(job.pid):
        job.state = "running"
    else:
        # The child is gone and left no exit code. Nothing distinguishes a
        # SIGKILL from a reboot here, and calling it "done" would be a lie that
        # costs somebody a re-run they did not know they needed.
        job.state = "vanished"
    job.progress = run_progress(job.run)
    if job.state in ("failed", "vanished"):
        job.memory = memory_verdict(directory, job)
    return job


#: Exit codes of a SIGKILL: Popen's ``-9``, and a shell's ``128 + 9``.
SIGKILL_CODES = (-9, 137)
#: How a job reports a child that was SIGKILLed (``pagexml-hf exited -9``).
_CHILD_KILLED = re.compile(r"exited (-9|137)\b|\bKilled\b|SIGKILL")


def _parse_ts(value) -> Optional[datetime]:
    """An ISO timestamp, as UTC when it carries no zone (comparable either way)."""
    try:
        ts = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _overlapping(job: Job, end: datetime, cap: int = 500) -> list[str]:
    """The other jobs that ran in this service while ``job`` did."""
    start = _parse_ts(job.started_at)
    if start is None:
        return []
    root = jobs_root()
    others = []
    names = sorted((d.name for d in root.iterdir() if d.is_dir()), reverse=True)[:cap]
    for name in names:
        if name == job.job_id:
            continue
        meta_path = root / name / "meta.json"
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        o_start = _parse_ts(meta.get("started_at"))
        if o_start is None or o_start >= end:
            continue
        recorded = root / name / "exit_code"
        o_end = (datetime.fromtimestamp(recorded.stat().st_mtime, timezone.utc)
                 if recorded.is_file() else None)
        if o_end is None and not _alive(meta.get("pid")):
            continue        # vanished, end unknown: not counted either way
        if o_end is None or o_end > start:
            others.append(name)
    return sorted(others)


def _applied_limit(directory: Path):
    """The memory.max the job's runner found in its cgroup, or None unread.
    ``"max"`` where a unit asked for a limit means it did not take — the memory
    controller is not delegated to the user manager."""
    try:
        record = json.loads((directory / "memcg.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return (record.get("start") or {}).get("memory_max")


def memory_verdict(directory: Path, job: Job) -> Optional[dict]:
    """Did the memory cgroup kill something while this job ran? (#736)

    ``_run.py`` wrote the cgroup's ``oom_kill`` counter before the job's child
    started and after it ended. A job whose runner was killed too (the server
    and its jobs share the cgroup — 25.10.) has no end reading; the counter is
    then read now, and the verdict says so. None for a job started before
    #736, which has no ``memcg.json``.

    The counter belongs to the whole cgroup: with another job running at the
    same time it cannot say which one the kernel killed, and the answer names
    the others instead of guessing.
    """
    import host_resources

    try:
        record = json.loads((directory / "memcg.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    first = record.get("start") or {}
    last = record.get("end")
    read_now = last is None
    if read_now:
        state = host_resources.memcg_state(first.get("cgroup"))
        last = {"cgroup": state["cgroup"], "oom": state["oom"],
                "oom_kill": state["oom_kill"], "memory_max": state["max"]}
    before, after = first.get("oom_kill"), last.get("oom_kill")
    limit = first.get("memory_max")
    sigkill = job.exit_code in SIGKILL_CODES
    if not sigkill and job.exit_code is not None:
        sigkill = bool(_CHILD_KILLED.search(read_log(job.job_id, 200)))
    out = {"cgroup": first.get("cgroup"), "oom_kill": [before, after],
           "memory_max": limit, "read_now": read_now, "sigkill": sigkill}
    if before is None or after is None:
        if not (sigkill or read_now):
            return None
        out["oom_killed"] = None
        out["message"] = ("the memory cgroup's oom_kill counter could not be read — "
                          "whether memory ended this job is not known")
        return out
    out["oom_killed"] = after > before
    counter = f"oom_kill {before} → {after}"
    if read_now:
        counter += ", the second read now: the job's runner died with it"
    if after > before:
        oom = (first.get("oom"), last.get("oom"))
        at_limit = None if None in oom else oom[1] > oom[0]
        out["at_limit"] = at_limit
        size = f"memory.max {host_resources.fmt_bytes(limit)}"
        group, owner, limit_of = (
            ("the job's own unit", "this job's unit", "the unit's limit") if job.unit else
            ("the service's memory cgroup", "this service", "the service's limit"))
        if at_limit:
            cause = f"{group} ran out ({counter}, {size})"
        elif at_limit is None:
            cause = (f"an OOM kill in {group} ({counter}, {size}; "
                     f"whether its limit or the host ran out is not known)")
        else:
            cause = (f"the host ran out of memory, not {limit_of} "
                     f"({counter}, {size} not reached)")
        if sigkill or read_now:
            message = f"killed: {cause}"
        else:
            message = (f"an OOM kill hit {owner} while this job ran — {cause}; "
                       f"the exit code alone does not say it was this job's")
        end = (_parse_ts(job.finished_at) if job.finished_at else None) \
            or datetime.now(timezone.utc)
        # A unit holds one job; only the shared service cgroup has neighbours.
        others = [] if job.unit else _overlapping(job, end)
        if others:
            out["concurrent_jobs"] = others
            message += (f"; {len(others)} other job(s) ran in this service at the "
                        f"same time ({', '.join(others[:5])}), so the counter does "
                        f"not say which one was killed")
    elif sigkill:
        message = (f"SIGKILL, but no OOM kill in this service ({counter}) — "
                   f"something else sent it: look in the kernel log and at who "
                   f"stops jobs")
    else:
        return None
    out["message"] = message
    return out


def list_jobs(limit: int = 20) -> list[Job]:
    root = jobs_root()
    ids = sorted((d.name for d in root.iterdir() if (d / "meta.json").is_file()),
                 reverse=True)[:max(1, limit)]
    return [status(i) for i in ids]


#: How long a tool may block before the client gives up on it. The MCP broker cut
#: a `share_list` call at exactly 60 s on 2026-09-15 while the listing was still
#: running on tei — the worst of both answers: the caller sees a failure and the
#: work continues unseen. Everything synchronous has to finish well inside this.
BROKER_TIMEOUT_S = 60

#: How long :func:`start_and_peek` waits before handing back a handle instead of
#: an answer. Comfortably inside the broker's patience, and long enough that
#: anything quick — a small share, a dry run — still answers in one call.
PEEK_S = 25


def start_and_peek(kind: str, argv: Sequence[str], *, run: Optional[str] = None,
                   grace_s: float = PEEK_S, poll_s: float = 0.5,
                   lines: int = 300, own_unit: bool = False) -> dict:
    """Start a job, wait a little, and report whatever is true by then.

    The shape that fits a protocol with a request timeout and work that does not
    respect one. A listing of forty files answers inline and the caller never
    learns there was a job; a listing of four thousand comes back as a handle
    with the work still running, which is an answer rather than a timeout.

    Deliberately not a longer synchronous call with a bigger timeout: the ceiling
    belongs to the client, not to us, so raising ours only moves the failure to a
    place where the job is also lost.
    """
    job = start(kind, argv, run=run, own_unit=own_unit)
    deadline = time.monotonic() + max(0.0, grace_s)
    while time.monotonic() < deadline:
        current = status(job.job_id)
        if current.state != "running":
            return {"done": True, **current.as_dict(),
                    "output": read_log(job.job_id, lines)}
        time.sleep(poll_s)
    return {
        "done": False,
        **status(job.job_id).as_dict(),
        "note": (f"still running after {grace_s:.0f}s — poll job_status and read "
                 f"job_log with this job_id"),
    }


def read_log(job_id: str, lines: int = 50) -> str:
    """The tail of a job's output. Bounded on both ends: at most ``lines`` lines,
    and the file is read from the end, so a 200 MB log costs one seek."""
    path = _job_dir(job_id) / "log"
    if not path.is_file():
        return ""
    lines = max(1, min(int(lines), 500))
    chunk = 8192
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        data = b""
        while size > 0 and data.count(b"\n") <= lines:
            step = min(chunk, size)
            size -= step
            handle.seek(size)
            data = handle.read(step) + data
    return b"\n".join(data.splitlines()[-lines:]).decode("utf-8", "replace")


def stop(job_id: str) -> Job:
    """Ask a job to stop. SIGTERM to the process group, never SIGKILL.

    ``atr_batch`` writes each page through a temp file and renames, so a job
    interrupted this way leaves finished pages and no half-written ones, and the
    same command resumes it. Killing harder would gain nothing and risk exactly
    the half-written file the rename is there to prevent.
    """
    job = status(job_id)
    if job.state == "running" and job.unit:
        # The runner forwards TERM to its child, as a process group signal does.
        answer = _systemctl("kill", "--kill-whom=main", "--signal=SIGTERM", job.unit["name"])
        if answer is None or answer.returncode != 0:
            raise JobError(f"cannot signal unit {job.unit['name']}: "
                           f"{(answer.stderr.strip() if answer else '') or 'systemctl --user not reachable'}")
    elif job.state == "running" and job.pid:
        try:
            os.killpg(os.getpgid(job.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError) as exc:
            raise JobError(f"cannot signal job {job_id}: {exc}") from exc
    return status(job_id)
