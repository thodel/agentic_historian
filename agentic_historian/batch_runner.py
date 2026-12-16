"""
batch_runner.py — R2: process a corpus outside the Discord queue (#392).

Thousands of pages cannot flow through one serialised Discord queue: at 2–5
minutes a page, 5,000 pages are one to three weeks of uninterruptible runtime,
and a restart halfway through used to mean starting over. R1 (#391) gave the
corpus a manifest that survives being interrupted; this claims from it with N
workers.

**The same code path as `/run`.** Documents go through `run_full_pipeline` and
orders through `run_full_pipeline_group` — the functions the bot calls. A second
pipeline for batch work would drift from the interactive one, and the drift
would show up as a corpus that was processed differently from the pages anybody
had looked at.

Threads, not processes
──────────────────────
Every expensive step is a wait on somebody else's socket: the VLM, the ATR
gateway, kraken, the WebDAV download. The GIL is not the limit here, and threads
keep one log, one config and one manifest connection per thread, which
``corpus_manifest`` is built for. (Processes would work too — SQLite's
``BEGIN IMMEDIATE`` claim is cross-process — and nothing here forecloses them.)

Why a heartbeat thread, and not a heartbeat in the worker
─────────────────────────────────────────────────────────
A claim goes stale after ``corpus_manifest.STALE_AFTER`` (30 min) without a sign
of life, and a multi-page order can take longer than that. A worker inside
``run_full_pipeline`` cannot beat its own heartbeat — the call blocks for
minutes. So one daemon thread beats for every claim currently in flight. Without
it the runner is correct until the first order that takes 31 minutes, at which
point a second runner would reclaim live work and process it twice.

Backoff paces the worker, by the document's attempt count
─────────────────────────────────────────────────────────
``corpus_manifest`` hands a failed document straight back, so a worker could
burn all three attempts in milliseconds against a gateway that is down. After a
failure the worker therefore sleeps ``BACKOFF_BASE_S × 2^(attempts-1)``, capped.

This paces the *worker* rather than the document, which is the honest version of
what is possible against R1's API: another worker may pick the same document up
at once, and that is usually right — a flake can be worker-local. During a real
outage every worker fails and every worker sleeps, so the pool paces itself.
Per-document pacing would need a ``not_before`` column in the manifest, and
adding one quietly to R1 is not this issue's business.

Publishing
──────────
#392 says publishing hooks into the batch path rather than one commit per
document. ``run_full_pipeline`` publishes per document when
``ENABLE_GITHUB_PUBLISH`` is on, so the runner **refuses to start** in that
configuration and names ``publish-batch`` instead. It does not quietly turn the
setting off for the duration: a batch that mutates global configuration behind
the operator's back is how a bot running at the same time starts behaving
differently for reasons nobody can see.

A run that dies owes nothing it cannot pay later (#884)
──────────────────────────────────────────────────────
Three ways a killed run used to leave work behind, observed on tei with
``lassberg-proof`` and ``lassberg-proof-2``:

* **The closing publish never ran.** The buffer of finished documents lived in
  memory, so SIGKILL or a lost session left ``done`` rows whose outputs nobody
  committed — and a resume published only what *it* finished. The manifest now
  records ``published_at``; the closing publish of every run takes along the
  ``done`` rows of its ``run_id`` that no publish has committed yet.
* **A document without a reading was ``done``.** An interrupted ensemble writes a
  ``pipeline.json`` whose every page says ``cannot schedule new futures after
  shutdown``; the runner marked it finished and no later run read it again. A
  pipeline result with no text anywhere and something attempted is now a
  failure (:class:`NoReading`), so the next run claims it.
* **Ctrl-C left the workers running in a dying interpreter.** That is where the
  readings above came from. The interrupt lands in the main thread, not in a
  worker; ``run_batch`` now stops claiming, waits for the documents in flight,
  publishes, and only then re-raises. A second Ctrl-C does not wait.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

from loguru import logger

import config
import corpus_manifest as cm

__all__ = [
    "BACKOFF_BASE_S",
    "BACKOFF_CAP_S",
    "DEFAULT_WORKERS",
    "HEARTBEAT_EVERY_S",
    "ORDERS",
    "PAGES",
    "PROGRESS_EVERY",
    "AmbiguousSource",
    "NoReading",
    "Source",
    "Summary",
    "backoff",
    "inspect_source",
    "run_batch",
]

#: One document per image, or one document per subfolder.
PAGES, ORDERS = "pages", "orders"

#: Conservative: the gateway serves one model at a time on one GPU, so more
#: workers than this mostly queue inside it. `--workers` overrides.
DEFAULT_WORKERS = 2

BACKOFF_BASE_S = 30.0
BACKOFF_CAP_S = 600.0

#: Well inside ``corpus_manifest.STALE_AFTER`` so a slow document is never
#: reclaimed while it is being worked on.
HEARTBEAT_EVERY_S = 120.0

#: Documents between progress announcements. Per-N-documents, not per-step: a
#: message per stage would bury the channel and nobody would read the one that
#: mattered.
PROGRESS_EVERY = 10


class EnginesDown(RuntimeError):
    """A planned engine does not answer, so the run was not started (#599).

    Raised instead of starting, because the alternative is measured: on
    2026-10-09 a ``missiven`` run put 16 of its 20 recognitions into a kraken
    service that was not running, lost each one on its own, and published what
    was left. One refusal before the first image is the whole of what this
    costs.
    """


class AmbiguousSource(RuntimeError):
    """The folder is both a page folder and a folder of orders."""


def backoff(attempts: int, *, base: float = BACKOFF_BASE_S,
            cap: float = BACKOFF_CAP_S) -> float:
    """Seconds to wait after a document's ``attempts``-th failure."""
    if attempts < 1:
        return 0.0
    return min(cap, base * (2 ** (attempts - 1)))


# ── what the folder is ───────────────────────────────────────────────────────

@dataclass(frozen=True)
class Source:
    root: Path
    mode: str
    doc_ids: list = field(default_factory=list)
    #: doc_id → the files that make it up, in natural order.
    paths: dict = field(default_factory=dict)
    #: How the mode was decided, so a surprising run is diagnosable from the log.
    why: str = ""

    @property
    def pages(self) -> int:
        return sum(len(v) for v in self.paths.values())


def _ingestible(folder: Path) -> list[Path]:
    from utils.switchdrive import INGEST_EXTS
    import re

    def natural(name: str):
        return [int(c) if c.isdigit() else c.lower()
                for c in re.split(r"(\d+)", name)]

    try:
        found = [p for p in folder.iterdir()
                 if p.is_file() and p.suffix.lower() in INGEST_EXTS]
    except OSError as e:
        logger.warning(f"[batch] cannot read {folder}: {e}")
        return []
    return sorted(found, key=lambda p: natural(p.name))


def inspect_source(root: Path, *, mode: Optional[str] = None) -> Source:
    """What is in this folder, and how each document is made of it.

    The mode is **derived** and the derivation is reported, with one case left
    to a human: a folder that holds both loose pages and subfolders of pages is
    genuinely ambiguous, and guessing would either process the loose pages as a
    phantom order or ignore them entirely. Both are silent, so neither is
    allowed — ``--mode`` settles it.
    """
    root = Path(root).resolve()
    if not root.is_dir():
        raise RuntimeError(f"not a directory: {root}")

    loose = _ingestible(root)
    try:
        subdirs = sorted(p for p in root.iterdir() if p.is_dir())
    except OSError as e:                         # pragma: no cover — defensive
        raise RuntimeError(f"cannot read {root}: {e}") from e
    orders = {d.name: _ingestible(d) for d in subdirs}
    orders = {name: files for name, files in orders.items() if files}

    if mode is None:
        if loose and orders:
            raise AmbiguousSource(
                f"{root} holds {len(loose)} loose page(s) and "
                f"{len(orders)} folder(s) of pages. Processing it as pages "
                f"would ignore the folders; as orders it would ignore the loose "
                f"pages. Say which with --mode pages|orders.")
        mode = ORDERS if orders else PAGES
        why = (f"{len(orders)} subfolder(s) with pages and none loose"
               if mode == ORDERS else
               f"{len(loose)} page(s) in the folder itself, no subfolder with any")
    else:
        if mode not in (PAGES, ORDERS):
            raise RuntimeError(f"unknown mode {mode!r}; use {PAGES} or {ORDERS}")
        why = f"--mode {mode}"

    if mode == ORDERS:
        paths = orders
    else:
        # One document per image, keyed as the orchestrator keys it (`fp.stem`),
        # so a RunState written here is the one `/route` and `/votes` find.
        paths = {p.stem: [p] for p in loose}
    return Source(root=root, mode=mode, doc_ids=sorted(paths), paths=paths,
                  why=why)


# ── running ──────────────────────────────────────────────────────────────────

def _publish_batch(doc_ids: list, label: str):
    """Commit these documents' outputs in one commit (#394).

    Each commit to the output repo triggers its index-rebuild Action, so one
    commit per document meant 500 commits and 500 Action runs for a holding.
    Non-fatal and retryable: an identical tree makes no second commit, so a
    re-run of the same documents reports `unchanged` rather than piling up.
    """
    from utils.publish_github import publish_docs
    return publish_docs(doc_ids, label=label)


@dataclass
class Summary:
    run_id: str
    mode: str = ""
    started_at: float = 0.0
    ended_at: float = 0.0
    #: doc_id → the worker that finished it, for the log.
    done: dict = field(default_factory=dict)
    failed: dict = field(default_factory=dict)
    #: One entry per publish commit the run made.
    publishes: list = field(default_factory=list)

    @property
    def seconds(self) -> float:
        return max(0.0, self.ended_at - self.started_at)

    @property
    def progress(self):
        return cm.progress(self.run_id)


def _default_pipeline(doc_id: str, paths: list, mode: str, *,
                      publish: bool = False, collection: str = "") -> Optional[dict]:
    """The bot's own entry points, so batch and interactive cannot drift.

    ``collection`` is the holding the run is over (#383) — by default the
    folder the runner was pointed at. It reaches ``pipeline.json`` so the
    output catalogue partitions by holding rather than by year.

    ``publish=False`` by default: the runner commits N documents in one commit
    (#394) and the output repo rebuilds its index once per commit. Publishing
    per document here as well is the 500-commits-per-holding that #394 replaced.
    True restores the old behaviour for whoever wants it, at one commit and one
    index rebuild per document.

    Returns what the pipeline wrote to ``pipeline.json``, so the runner can tell
    a document with a reading from one without (#884).
    """
    import orchestrator
    if mode == ORDERS:
        return orchestrator.run_full_pipeline_group(doc_id, [str(p) for p in paths],
                                                    publish=publish,
                                                    collection=collection)
    return orchestrator.run_full_pipeline(str(paths[0]), publish=publish,
                                          collection=collection)


class NoReading(RuntimeError):
    """The pipeline returned, but produced no text at all (#884).

    Raised by the runner, not the pipeline: the pipeline records per-page errors
    and writes its result regardless, which is right for the interactive path
    and wrong for a batch, where ``done`` means "no later run touches this".
    """


def no_reading(result) -> Optional[str]:
    """Why ``result`` (a ``pipeline.json`` dict) counts as no reading, or None.

    No reading means: no transcription, no recognition with text, **and**
    something was attempted — recognitions were asked for or errors recorded.
    A result with nothing attempted and nothing failed is left alone, and so is
    anything that is not a dict (a custom pipeline that returns nothing has
    made no claim either way). Deliberately wider than the publisher's
    ``ensemble_coverage.may_publish``: that one lets a document with no
    measured readings through, and the interrupted run's documents had exactly
    that — no recognitions, only errors.
    """
    if not isinstance(result, dict):
        return None
    import ensemble_coverage
    # Not `.strip()`: the order pipeline frames every page with `--- <image> ---`,
    # and a transcription of headers alone passed as text — twice, against a
    # dead mount, with five empty letters published each time (#957).
    if ensemble_coverage.has_text(result.get("transcription")):
        return None
    recs = result.get("recognitions") or []
    if any((r.get("text") if isinstance(r, dict) else getattr(r, "text", "")) or ""
           for r in recs):
        return None
    errors = result.get("errors") or []
    if not recs and not errors:
        return None
    first = ""
    if errors:
        e = errors[0]
        first = f"; erster Fehler: {e.get('error', e) if isinstance(e, dict) else e}"
    return (f"keine Lesung — keine Transkription, {len(recs)} Erkennung(en) ohne "
            f"Text, {len(errors)} Fehler{first}")


def _engine_preflight(say: Callable[[str], None], *,
                      engines: Optional[Iterable[str]] = None,
                      restart: bool = False,
                      check: Optional[Callable] = None,
                      recover: Optional[Callable] = None) -> None:
    """Ask whether the engines this run needs are up, before it claims anything.

    Refuses by default. A run that starts anyway does not fail — it *succeeds*
    on a fraction of its readings, which is worse, because the result looks like
    a result (#595). ``restart_engines`` is opt-in rather than the default for
    the same reason it is bounded to one attempt per engine: a process that
    quietly restarts services hides the failures somebody needs to see.

    Both calls are injectable, so the gate is testable without a gateway — and
    so a caller that has already read ``/health`` can hand the answer in.
    """
    import atr_engines

    check = check or atr_engines.check_sync
    result = check(engines)
    if result.ok:
        say(atr_engines.format_preflight(result))
        return

    say(atr_engines.format_preflight(result))
    if not restart:
        raise EnginesDown(atr_engines.format_preflight(result))

    if not result.fixable:
        # Nothing a restart can reach: an engine with no unit, or a gateway
        # nobody could ask. Saying "restarting" here and then not restarting is
        # the lie this branch exists to avoid.
        raise EnginesDown(atr_engines.format_preflight(result))

    recover = recover or atr_engines.recover_sync
    for outcome in recover(result, atr_engines.Ledger(), time.time()):
        say(atr_engines.format_restart(outcome))

    after = check(engines)
    say(atr_engines.format_preflight(after))
    if not after.ok:
        raise EnginesDown(atr_engines.format_preflight(after))


def run_batch(run_id: str, source: Source, *, workers: int = DEFAULT_WORKERS,
              max_attempts: int = cm.MAX_ATTEMPTS,
              pipeline: Optional[Callable] = None,
              announce: Optional[Callable[[str], None]] = None,
              sleep: Optional[Callable[[float], None]] = None,
              heartbeat_every: float = HEARTBEAT_EVERY_S,
              progress_every: int = PROGRESS_EVERY,
              publish_every: Optional[int] = None,
              publish: Optional[Callable] = None,
              per_doc_publish: bool = False,
              collection: str | None = None,
              engines: Optional[Iterable[str]] = None,
              restart_engines: bool = False,
              check_engines: Optional[Callable] = None,
              recover_engines: Optional[Callable] = None) -> Summary:
    """Claim and process until nothing claimable is left.

    Registering is additive and claiming only takes ``pending``/``failed``, so
    re-running this on the same ``run_id`` resumes: finished documents are not
    touched. Stale claims from a killed run are handed back **once, at the
    start** — explicitly, because a reclaim mid-run would fight the heartbeat.
    """
    # The holding every document of this run is filed under (#383): the folder
    # the runner was pointed at, unless the caller names one. `""` is the way
    # to say "none" — a run over a scratch folder should not mint a holding.
    if collection is None:
        collection = source.root.name
    if pipeline is None:
        def pipeline(doc_id, paths, mode):
            return _default_pipeline(doc_id, paths, mode, publish=per_doc_publish,
                                     collection=collection)
    publish = publish or _publish_batch
    if publish_every is None:
        publish_every = getattr(config, "BATCH_PUBLISH_EVERY", 0)
    sleep = sleep or time.sleep
    say = announce or (lambda text: logger.info(f"[batch] {text}"))
    workers = max(1, int(workers or 1))

    _engine_preflight(say, engines=engines, restart=restart_engines,
                      check=check_engines, recover=recover_engines)

    cm.register(run_id, source.doc_ids, source=str(source.root),
                label=source.mode)
    reclaimed = cm.reclaim_stale(run_id, max_attempts=max_attempts)
    if reclaimed:
        say(f"{len(reclaimed)} verwaiste Beanspruchung(en) eines abgebrochenen "
            f"Laufs zurückgeholt: "
            f"{', '.join(i.doc_id for i in reclaimed)}")

    start = cm.progress(run_id)
    summary = Summary(run_id=run_id, mode=source.mode, started_at=time.time())
    say(f"**{run_id}** — {start.total} Dokument(e), {source.pages} Seite(n), "
        f"{start.terminal} schon fertig, {workers} Worker ({source.why})")

    in_flight: dict[str, str] = {}               # doc_id → worker
    guard = threading.Lock()
    stop = threading.Event()
    announced = {"at": start.terminal}
    #: An interrupt raised inside a worker, for the caller. A thread's exception
    #: dies in that thread and `join()` does not re-raise it, so without this
    #: slot an interrupted run returned a Summary that looked like a clean
    #: finish. Found by the test that asserted it propagated.
    interrupted: list = []

    def _beat() -> None:
        """Keep every in-flight claim alive. A worker inside the pipeline cannot
        do this itself: the call blocks for minutes."""
        while not stop.wait(heartbeat_every):
            with guard:
                current = dict(in_flight)
            for doc_id, worker in current.items():
                try:
                    if not cm.heartbeat(run_id, doc_id, worker=worker):
                        logger.warning(f"[batch] {doc_id}: claim is no longer "
                                       f"ours — another runner may have "
                                       f"reclaimed it")
                except Exception as e:           # noqa: BLE001
                    logger.warning(f"[batch] heartbeat {doc_id}: {e}")

    def _maybe_progress() -> None:
        prog = cm.progress(run_id)
        with guard:
            if prog.terminal - announced["at"] < max(1, progress_every):
                return
            announced["at"] = prog.terminal
        pct = f" ({prog.percent:.0%})" if prog.percent is not None else ""
        say(f"**{run_id}** {prog.terminal}/{prog.total}{pct} — "
            f"{prog.done} fertig, {prog.failed} offen nach Fehler, "
            f"{prog.dead} aufgegeben")

    pending_publish: list = []
    #: Every doc_id this run has handed to `publish`, so the closing catch-up
    #: (#884) does not retry in the same run what a periodic flush just tried.
    handed: set = set()

    def _flush_publish(final: bool = False) -> None:
        """Commit the documents finished since the last publish.

        Every N when `publish_every` is positive, otherwise once at the end —
        which is the per-order case and the fewest Action runs. The buffer is
        cleared **before** the call, so a publish that throws cannot make the
        next flush try the same documents twice; the content is idempotent
        anyway (identical tree, no commit), but the log would claim two
        attempts at work that was one.

        The closing flush also takes the run's ``done`` documents that no
        publish has committed (#884): what a killed run owed, or what a failed
        publish left. Documents a publish committed are marked in the manifest,
        so the debt is in the database rather than in this process.
        """
        if per_doc_publish:
            # The pipeline already committed each document. Publishing them
            # again would be a second commit with an identical tree — harmless
            # (no commit is made) but it would claim a publish that was not one.
            return
        owed: list = []
        if final:
            try:
                owed = [i.doc_id for i in cm.unpublished(run_id)]
            except Exception as e:               # noqa: BLE001
                logger.warning(f"[batch] reading unpublished documents failed: {e}")
        with guard:
            owed = [d for d in owed if d not in handed and d not in pending_publish]
            if not pending_publish and not owed:
                return
            if not final and (publish_every <= 0
                              or len(pending_publish) < publish_every):
                return
            batch = list(pending_publish) + owed
            pending_publish.clear()
            handed.update(batch)
        try:
            got = publish(batch, f"{run_id}")
        except Exception as e:                   # noqa: BLE001
            logger.warning(f"[batch] publish of {len(batch)} doc(s) failed: {e}")
            return
        summary.publishes.append(got)
        ok = getattr(got, "ok", None)
        if ok is None:
            ok = getattr(got, "outcome", None) in ("published", "unchanged")
        if ok:
            committed = getattr(got, "published", None)
            try:
                cm.mark_published(run_id, batch if committed is None else committed)
            except Exception as e:               # noqa: BLE001
                logger.warning(f"[batch] marking the publish failed: {e}")
        outcome = getattr(got, "outcome", "?")
        say(f"**{run_id}** publiziert: {len(batch)} Dokument(e) in einem "
            f"Commit — {outcome}"
            + (f" ({got.url})" if getattr(got, "url", None) else "")
            + (f"; davon {len(owed)} aus einem früheren Lauf nachgeholt (#884)"
               if owed else ""))

    def _work(name: str) -> None:
        while not stop.is_set():
            try:
                claimed = cm.claim(run_id, worker=name, limit=1)
            except Exception as e:               # noqa: BLE001
                logger.warning(f"[batch] {name}: claim failed: {e}")
                return
            if not claimed:
                return
            item = claimed[0]
            with guard:
                in_flight[item.doc_id] = name
            try:
                result = pipeline(item.doc_id, source.paths.get(item.doc_id, []),
                                  source.mode)
                why = no_reading(result)
                if why:
                    # Not `done`: no later run would touch it again (#884).
                    raise NoReading(why)
                cm.mark_done(run_id, item.doc_id)
                summary.done[item.doc_id] = name
                with guard:
                    pending_publish.append(item.doc_id)
                logger.info(f"[batch] {name}: {item.doc_id} done")
            except BaseException as e:           # noqa: BLE001
                # Every failure is the document's, never the run's: #392 is
                # explicit that the run continues. KeyboardInterrupt is caught
                # too — so the claim is handed back rather than left running —
                # and then re-raised below.
                got = cm.mark_failed(run_id, item.doc_id, f"{type(e).__name__}: {e}",
                                     max_attempts=max_attempts)
                summary.failed[item.doc_id] = f"{type(e).__name__}: {e}"
                status = got.status if got else "?"
                logger.warning(f"[batch] {name}: {item.doc_id} {status}: {e}")
                if isinstance(e, (KeyboardInterrupt, SystemExit)):
                    stop.set()
                    with guard:
                        interrupted.append(e)
                    return
                delay = backoff(got.attempts if got else 1)
                if delay:
                    sleep(delay)
            finally:
                with guard:
                    in_flight.pop(item.doc_id, None)
            _maybe_progress()
            _flush_publish()

    beat = threading.Thread(target=_beat, name="batch-heartbeat", daemon=True)
    beat.start()
    # Each worker says when it has left, and the main thread waits on that
    # rather than on `Thread.join`. On Python 3.11 a `join` interrupted by
    # Ctrl-C marks the thread stopped although it still runs (the bpo-45274
    # cleanup takes the held lock for a finished one), so a second `join`
    # returns at once — found by the #884 test, which then re-raised over a
    # document still in flight.
    gone = [threading.Event() for _ in range(workers)]

    def _worker(name: str, left: threading.Event) -> None:
        try:
            _work(name)
        finally:
            left.set()

    threads = [threading.Thread(target=_worker, args=(f"w{i + 1}", gone[i]),
                                name=f"batch-w{i + 1}")
               for i in range(workers)]
    try:
        for t in threads:
            t.start()
        try:
            for left in gone:
                left.wait()
        except (KeyboardInterrupt, SystemExit) as e:
            # Ctrl-C lands here, in the main thread — not in a worker. Leaving
            # now would let the workers carry on in a dying interpreter, where
            # every ThreadPoolExecutor.submit raises and the pipeline writes a
            # result without a reading (#884). So: claim nothing more, let the
            # documents in flight finish, then publish and re-raise. A second
            # Ctrl-C ends the wait; the claims it leaves behind are reclaimed by
            # the next run and the publish it skips is caught up then.
            stop.set()
            with guard:
                interrupted.append(e)
                busy = sorted(in_flight)
            say(f"**{run_id}** abgebrochen — es wird nichts mehr beansprucht; "
                f"warte auf {len(busy)} laufende(s) Dokument(e)"
                + (f" ({', '.join(busy)})" if busy else "")
                + ". Ein zweites Ctrl-C wartet nicht.")
            for left in gone:
                left.wait()
    finally:
        stop.set()
        beat.join(timeout=5)

    # Whatever is left, in one commit. Before the interrupt is re-raised: an
    # interrupted run has still produced the documents it finished, and leaving
    # them unpublished would throw away work that is done and paid for.
    _flush_publish(final=True)

    summary.ended_at = time.time()
    if interrupted:
        # Before the closing summary: an interrupted run did not finish, and a
        # tidy "fertig nach N min" line would say it did.
        raise interrupted[0]
    end = cm.progress(run_id)
    pct = f" ({end.percent:.0%})" if end.percent is not None else ""
    say(f"**{run_id}** fertig nach {summary.seconds / 60:.1f} min — "
        f"{end.done} verarbeitet, {end.failed} offen nach Fehler, "
        f"{end.dead} aufgegeben, {end.terminal}/{end.total}{pct}")
    return summary
