"""
atr_batch.py — run several recognition models over the same corpus, side by side.

The pipeline's existing entry points process **one document well**: Agent A reads
it, Agent B describes it, the ensemble picks a winner, a gate asks a historian.
That is the right shape for a document and the wrong shape for the question "how
do these three models read this collection", which needs the opposite: no
selection, no fusion, no gate — every model's reading of every page, kept apart
and kept whole, so they can be compared afterwards.

Four things make it a batch runner rather than a loop.

**Model-major iteration.** For each model, every page; then the next model. Never
page-major. The gateway's vLLM models are `residency: lazy` on one GPU that holds
one at a time, so asking for three models per page pays an evict-and-reload cycle
*per page* — minutes of weight loading against seconds of recognition. Over a few
hundred pages that ordering is the difference between an afternoon and a week,
and it buys nothing.

**Resumable.** A page whose result is already on disk is skipped. Every result is
written through a temp file and renamed, so an interrupted run leaves completed
pages and no half-written ones; there is no state to reconcile because the output
*is* the state. A multi-hour run that cannot be resumed will be restarted from
zero at least once.

**Failures classified, not just caught.** A page that times out is retried, then
recorded and stepped over. A model the gateway does not know (404) aborts *that
model immediately* — every remaining page would fail identically, and five
hundred identical failures is not more information than one. A model whose first
few pages all fail aborts too: something is wrong with the model or the gateway,
and the run should say so while the rest of the models still have time.

**Honest about what it is not.** It reports what each model produced and what it
cost. It does not rank them. There is no ground truth here, and length, line
count and confidence are not quality — a model that hallucinates fluently scores
well on all three. Ranking needs `eval/linebench.py` and transcribed lines.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import time
from xml.etree import ElementTree
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Optional, Protocol, Sequence

from loguru import logger

import provenance

import config
import page_quality
import restricted
from run_layout import ENERGY_FILE, LEASE_FILE, page_files, read_lease

__all__ = [
    "IMAGE_EXTS",
    "describe_source_error",
    "is_source_error",
    "SCHEMA",
    "PageRef",
    "PageSource",
    "PageOutcome",
    "ModelOutcome",
    "BatchReport",
    "discover_pages",
    "pages_from_paths",
    "result_paths",
    "is_complete",
    "classify_failure",
    "drop_keys",
    "select_letters",
    "gateway_recogniser",
    "run_model",
    "run_batch",
    "ModelVerdict",
    "Preflight",
    "preflight",
    "report_from_outputs",
    "merge_runs",
    "format_merge_report",
    "MERGE_RANK",
    "format_report",
    "energy_reader",
    "energy_between",
]

#: Page images a batch reads. PDFs are excluded on purpose — the recognisers take
#: one image per call, and silently handing them a PDF produces a failure per page
#: rather than a conversion.
IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"})

#: Version tag on every result file. A consumer that finds a shape it does not
#: know should say so rather than guess, and a resumed run must not treat a file
#: written by an older, differently-shaped version as complete.
SCHEMA = "atr-batch/1"

#: Consecutive page failures after which a model is abandoned. Low on purpose:
#: past this point the evidence is about the model or the gateway, not the pages,
#: and continuing spends the rest of the run's time proving it again.
MAX_CONSECUTIVE_FAILURES = 5

#: Consecutive *source* failures before the run pauses and retries them. Low,
#: because five in a row are the share, not the pages — four workers fetching
#: one folder produce that from a single blip (#456).
MAX_CONSECUTIVE_SOURCE_FAILURES = 5

#: The first pause, in seconds, doubled on each further round up to the cap.
SOURCE_PAUSE_BASE = 60
SOURCE_PAUSE_MAX = 900

#: Source failures in one run before the model is given up on: past this the
#: share is not coming back within the run, and the pages are read on a re-run.
SOURCE_PAUSE_BUDGET = 20

#: Module level so a test can shorten them and an operator can read them.

#: Statuses that will never succeed on a retry, whatever the page. 404 is an
#: unknown model id, 401/403 a rejected key — both are true of every call.
FATAL_STATUSES = frozenset({401, 403, 404})

#: The gateway says this when a training run holds the GPU: nothing is broken,
#: the box is busy, and the same request works later (serving-atr-inference#129,
#: which sends it with a Retry-After). Ending the model rather than retrying is
#: the honest reading of that — a training run lasts hours, and the alternative
#: is fifteen requests spent discovering what the first reply already said.
#:
#: Not in FATAL_STATUSES, because the reason and the remedy are different: a 404
#: means the model will never work here, a 503 means not now. The report has to
#: say which, or somebody re-runs a batch that could not have succeeded — or
#: worse, does not re-run one that would.
BUSY_STATUS = 503


# ── the corpus ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class PageRef:
    """One page image, with the identity its outputs are keyed by."""

    path: Path
    #: Folder the page sits in, relative to the corpus root ("" when flat). This
    #: is the document a page belongs to when a share is one folder per letter.
    doc_id: str
    #: Stable output name: the path relative to the root, without its extension,
    #: with separators folded to "__". Flat, so one directory per model holds the
    #: whole corpus, and reversible enough to see where a page came from.
    key: str
    #: Zero-based page index inside ``path`` when the page lives in a PDF, None
    #: when the file *is* the page. A PDF is a container, not an image (#476):
    #: posting one to the gateway got "cannot identify image file" back, which
    #: the runner read as transient and retried twice before charging a failed
    #: page to the model.
    pdf_page: Optional[int] = None

    @property
    def name(self) -> str:
        if self.pdf_page is None:
            return self.path.name
        return f"{self.path.name} p.{self.pdf_page + 1}"


def page_key(rel: Path) -> str:
    """The output key of a standalone page image at ``rel`` under the corpus root.

    Public because a caller that wants *only* the keys should not have to go
    through :func:`discover_pages` to get them. `hf_export.page_index` did, and
    paid for it twice: it expanded every PDF in the corpus into page counts it
    then discarded, and on a host without `pypdfium2` that expansion ended the
    export entirely (#524). Reimplementing the rule there instead would be worse
    — a ground-truth page would be paired with a different page's image the day
    the two spellings drifted.
    """
    return "__".join(rel.with_suffix("").parts)


#: The former name, kept because it is used throughout this module.
_key_for = page_key


def _pdf_key_for(rel: Path, index: int) -> str:
    """The key of one page inside a PDF.

    ``_p0003`` rather than a bare number, so a rendered page cannot collide with
    a scan whose name ends in digits — ``Ms-321_0514.tif`` and page 514 of a PDF
    are different things and must not share an output file.
    """
    return f"{_key_for(rel)}__p{index + 1:04d}"


@dataclass(frozen=True)
class SkippedFile:
    """A file the listing saw and did not turn into a page, and why."""

    rel: str
    reason: str


class PageList(list):
    """The pages, with what the listing threw away on the way to them.

    A ``list`` subclass rather than a new return type: ``discover_pages`` and
    ``pages_from_paths`` are called from 79 places, and a mechanical rewrite of
    all of them would bury the one change that matters. Everything that worked
    on the list still works — indexing, iteration, ``==`` against a plain list —
    and ``.skipped`` carries what used to go nowhere.
    """

    def __init__(self, pages=(), skipped=()) -> None:
        super().__init__(pages)
        self.skipped: list[SkippedFile] = list(skipped)


def _folders_with_images(rels: list[Path], exts: set) -> set:
    return {rel.parent for rel in rels if rel.suffix.lower() in exts}


def _count_pdf_pages(path: Path) -> int:
    """Pages in the PDF at ``path``, or 0 when it cannot be read from here.

    A seam, because the two listings stand in different places: the local walk
    holds the file, a WebDAV listing holds a name. 0 means "cannot say", and a
    PDF nobody can count is reported rather than guessed at — a container posted
    to a recogniser as an image is what #476 is.
    """
    from utils import images

    try:
        return images.pdf_page_count(Path(path).read_bytes())
    except Exception as exc:  # noqa: BLE001 — 0 *is* this function's error path
        # Was `except OSError`, which is the error a missing file raises and not
        # the only one a PDF can produce. The contract here is "0 when it cannot
        # be read from here", and narrowing the catch to one cause turned every
        # other cause into an aborted walk.
        logger.warning(f"[batch] {Path(path).name}: cannot read the PDF ({exc})")
        return 0


#: Why a PDF in a remote listing is not pages. Named, because the caller turns it
#: back into one line instead of thirteen.
UNCOUNTED_REMOTE = "PDF in the share, not counted without downloading it"


def _pdf_in_the_share(path: Path) -> int:
    """0, always: a PDF in a remote listing cannot be counted from its name.

    The two listings stand in different places and this is where it shows. The
    local walk holds the file and counts its pages; a WebDAV listing holds a name
    and a size. Handing those names to the *local* reader is what printed thirteen
    lines of ``cannot read the PDF ([Errno 2] No such file or directory:
    'digitalisate/Basel/PA 82a B 9.pdf')`` on 2026-10-03 — a message that names a
    missing file when the file is on the share and simply had not been downloaded.

    Counting them properly would mean fetching each container before knowing
    whether it is a derivative of the scans beside it, which is the one thing
    `_expand` is arranged to avoid. So they are skipped, under their own reason,
    and the caller says how many in one line.
    """
    return 0


def _expand(rels: list[Path], root: Path, exts: set,
            count_pages=_count_pdf_pages,
            uncounted: str = "PDF could not be read") -> PageList:
    """Turn a list of relative paths into pages, deciding what a PDF is.

    A PDF is not a page and not an image; it holds pages. What it *means* in a
    corpus depends on what is beside it:

    - **Next to scans, it is a derivative.** In the Kantonsbibliothek Appenzell
      material a PDF of 82 KB sits beside the four 13 MB TIFFs it was made from,
      and its own name lists them (``…_514-517.pdf`` next to ``…_0514.tif`` …
      ``_0517.tif``). Reading it as well would transcribe the same leaves twice,
      which is worse than not reading it at all.
    - **Alone in its folder, it is the only digitisation there is.** Excluding
      every PDT wholesale would lose those folders silently, and silent loss is
      the one failure nobody notices. So they are rendered to one JPEG per page
      and read like any other scan.

    Either way nothing is posted to a recogniser that is not an image, and
    everything not turned into a page is reported.
    """
    with_images = _folders_with_images(rels, exts)
    pages: list[PageRef] = []
    skipped: list[SkippedFile] = []

    for rel in rels:
        barred = restricted.restriction(rel)
        if barred is not None:
            # Before any reading — a PDF is opened to count its pages (#481).
            skipped.append(SkippedFile(rel.as_posix(), barred.describe()))
            continue
        suffix = rel.suffix.lower()
        if suffix in exts:
            pages.append(PageRef(path=root / rel if root else Path(str(rel)),
                                 doc_id=rel.parent.as_posix().strip("."),
                                 key=_key_for(rel)))
            continue
        if suffix not in PDF_EXTS:
            skipped.append(SkippedFile(rel.as_posix(), "not a page format"))
            continue
        if rel.parent in with_images:
            skipped.append(SkippedFile(
                rel.as_posix(),
                "PDF derivative of the scans in the same folder"))
            continue
        count = count_pages(root / rel if root else rel)
        if count <= 0:
            skipped.append(SkippedFile(rel.as_posix(), uncounted))
            continue
        for index in range(count):
            pages.append(PageRef(path=root / rel if root else Path(str(rel)),
                                 doc_id=rel.parent.as_posix().strip("."),
                                 key=_pdf_key_for(rel, index),
                                 pdf_page=index))
    return PageList(pages, skipped)


#: Containers the listing may hand us. Not in ``IMAGE_EXTS``, because a PDF is
#: not an image — that conflation is the bug (#476).
PDF_EXTS = frozenset({".pdf"})


#: Seed for ``--sample``. A constant rather than the clock, because the whole
#: runner treats what is on disk as its state: a sample that changed between runs
#: would mean a resumed run reading pages the first one never saw, and a second
#: model reading a different corpus than the first. Reproducible across machines
#: for the same reason — two people comparing notes need the same ten pages.
SAMPLE_SEED = 20260915


def read_keys(path: Path) -> list[str]:
    """Page keys from a file, one per line, ``#`` comments and blanks dropped.

    Written by hand or by `score-gt --keys-out`, which is where the interesting
    case comes from: the eight candidate models have to read *the pages we have
    ground truth for* and nothing else. Running them over the whole corpus to
    compare sixteen pages would cost some 60 GPU-hours a model.
    """
    text = Path(path).read_text(encoding="utf-8")
    out, seen = [], set()
    for line in text.splitlines():
        key = line.split("#", 1)[0].strip()
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    if not out:
        raise ValueError(f"no page keys in {path}")
    return out


def select_keys(pages: Sequence[PageRef], keys: Sequence[str],
                ) -> tuple[list[PageRef], list[str]]:
    """The pages with these keys, in corpus order, and the keys that matched none.

    The second half of the return is the point. A key list is produced somewhere
    else — a scoring run against a different corpus, a hand-edited file — so some
    of it may name pages this source does not have. Filtering silently would turn
    "three of your sixteen pages are missing" into a run that looks complete and
    is measured as if it were.
    """
    wanted = list(dict.fromkeys(keys))
    by_key = {ref.key: ref for ref in pages}
    chosen = [by_key[k] for k in wanted if k in by_key]
    missing = [k for k in wanted if k not in by_key]
    return sorted(chosen, key=lambda ref: ref.key), missing


def select_letters(pages: Sequence[PageRef], letter_ids: Sequence[str],
                   ) -> tuple[list[PageRef], list[str]]:
    """The pages belonging to these letters, and the ids that matched none.

    The join the edition's correspondence register makes possible. That register
    names a *sender per letter* (`register.py`), and the corpus names pages; the
    letter id is in the page key, so "every page of every letter Laßberg wrote"
    is a lookup rather than an inference from the pages themselves — which is
    circular, since a page's hand is read off its transcription and these pages
    have none.

    Matched by the letter segment of the key, through the same `letter_of` the
    export uses, so a page and its dataset label can never disagree about which
    letter a page belongs to. A page with no letter segment at all (loose in an
    archive root) belongs to no letter and is never selected.
    """
    from hf_export import letter_of           # lazy: it pulls config and PIL

    wanted = list(dict.fromkeys(letter_ids))
    by_letter: dict[str, list[PageRef]] = {}
    for ref in pages:
        name = letter_of(ref.key).name
        if name:
            by_letter.setdefault(name, []).append(ref)
    chosen = [ref for lid in wanted for ref in by_letter.get(lid, [])]
    missing = [lid for lid in wanted if lid not in by_letter]
    return sorted(chosen, key=lambda ref: ref.key), missing


def drop_keys(pages: Sequence[PageRef], keys: Sequence[str],
              present: Optional[Sequence[str]] = None,
              ) -> tuple[list[PageRef], list[str]]:
    """The pages **without** these keys, and the keys that named no page here.

    The counterpart of :func:`select_keys`, and it exists for a question that
    cannot be asked the other way round: *which pages has nobody read yet?* The
    answer is the corpus minus every key that already has ground truth and every
    key an earlier run already produced a reading for. Those lists exist already
    — `score-gt --keys-out` writes one and a run directory is the other — so the
    selection is a subtraction rather than a judgement.

    The unmatched keys come back for the same reason they do in `select_keys`: an
    exclusion list from somewhere else may name pages this source does not have,
    and a key that excluded nothing is worth seeing. 35 of them meant the share
    had stopped holding pages we have ground truth for (#535); here the same
    shape would mean the opposite — a page nobody has read because it is gone.

    ``present`` is **what absence is judged against**, and leaving it out was a
    defect with evidence on both sides. Judged against ``pages``, the same
    exclusion list reported "35 of 276 key(s) name no page under this source"
    when it ran over the whole corpus — the right answer, those 35 are the pages
    the share lost — and "235 of 276" when `--letters-from` had already narrowed
    to 57 pages, where the true answer was still 35 and the other 200 merely
    were not in the selection. A message that means two different things
    depending on what ran before it is worse than no message. So the caller
    passes the corpus as discovered, and the sentence is about the source again.
    """
    unwanted = list(dict.fromkeys(keys))
    known = set(present) if present is not None else {ref.key for ref in pages}
    kept = [ref for ref in pages if ref.key not in set(unwanted)]
    absent = [k for k in unwanted if k not in known]
    return sorted(kept, key=lambda ref: ref.key), absent


def narrow(pages: Sequence[PageRef], limit: Optional[int] = None,
           sample: Optional[int] = None, seed: int = SAMPLE_SEED) -> list[PageRef]:
    """``limit`` first-N, ``sample`` N-at-random, always back in corpus order.

    Pulled out of the two discovery functions because a caller sometimes has to
    cut *after* doing something else to the list. `--keys-from` is that caller:
    cutting at discovery time left the first three pages of a 6742-page corpus to
    be matched against 276 ground-truth keys, which matched none of them and
    reported the key list as entirely absent from the source (#531). The filter
    comes first, the cut second — which is also what `docs/BATCH_ATR.md` has
    always said.

    ``limit`` and ``sample`` are alternatives, because a request for both has no
    obvious reading and guessing one would be worse than asking.
    """
    if limit is not None and sample is not None:
        raise ValueError("limit and sample are alternatives: first N, or N at random")
    out = list(pages)
    if sample is not None:
        if sample < 0:
            raise ValueError(f"sample must not be negative: {sample}")
        # Sampled over pages, not over files: a PDF of forty pages is forty
        # chances to be picked, exactly as forty TIFFs would be. Sorted back
        # afterwards, so the processing order stays corpus order and a resumed
        # run walks the same sequence it did the first time.
        out = sorted(random.Random(seed).sample(out, min(sample, len(out))),
                     key=lambda ref: ref.key)
    if limit is not None:
        out = out[:limit]
    return out


def discover_pages(root: Path, exts: Iterable[str] = IMAGE_EXTS,
                   limit: Optional[int] = None, sample: Optional[int] = None,
                   seed: int = SAMPLE_SEED) -> PageList:
    """Every page under ``root``, in a stable order.

    Sorted by relative path, so two runs over the same corpus process it in the
    same sequence — which is what lets a resumed run's progress be compared with
    the first one's, and what makes "it failed on page 40" reproducible.

    ``limit`` takes the first N; ``sample`` takes N at random and then sorts them
    back into corpus order. The difference matters for what a short run can tell
    you: a share that is one folder per document gives ``limit 10`` ten
    consecutive pages of one letter — the same hand, the same ink, often the same
    scanner setting — while ``sample 10`` crosses documents. For a smoke test
    that proves the path, the first is enough; for any impression of how a model
    reads *this collection*, it is misleading.

    They are mutually exclusive, because a request for both has no obvious
    reading and guessing one would be worse than asking.
    """
    if limit is not None and sample is not None:
        raise ValueError("limit and sample are alternatives: first N, or N at random")
    root = Path(root)
    exts = {e.lower() for e in exts}
    # PDFs are collected too, and _expand decides what each one is. Leaving them
    # out here would hide the folders where a PDF is the only digitisation, which
    # is the half of #476 that fails quietly.
    rels = sorted(
        p.relative_to(root)
        for p in root.rglob("*")
        if p.is_file() and p.suffix.lower() in (exts | PDF_EXTS)
    )
    listed = _expand(rels, root, exts)
    pages, skipped = list(listed), listed.skipped
    return PageList(narrow(pages, limit=limit, sample=sample, seed=seed), skipped)


def pages_from_paths(paths: Sequence[str], root: str = "",
                     limit: Optional[int] = None, sample: Optional[int] = None,
                     seed: int = SAMPLE_SEED,
                     count_pages=_pdf_in_the_share) -> PageList:
    """The same corpus, built from remote paths instead of a directory walk.

    ``discover_pages`` and this differ only in where the list of paths comes
    from — ``rglob`` there, a WebDAV listing here. Everything downstream is
    identical, deliberately: the key is the path relative to the root with
    separators folded, so a page has the **same key** whether it was read from a
    mirror, a mount or the share itself, and a corpus half-read one way can be
    finished the other.
    """
    root = (root or "").strip("/")

    def _strip(p: str) -> str:
        # Case-insensitive, for the reason utils.nextcloud._relative gives: the
        # share answers to two spellings of the same folder, and which one the
        # caller typed must not decide a page's key. The separator check matters
        # too — `Digitalisate2` starts with `Digitalisate` and is not inside it.
        if root and p[:len(root)].lower() == root.lower() \
                and (len(p) == len(root) or p[len(root)] == "/"):
            return p[len(root):].strip("/")
        return p

    rels = sorted(Path(_strip(p)) for p in paths)
    if limit is not None and sample is not None:
        raise ValueError("limit and sample are alternatives: first N, or N at random")
    listed = _expand(rels, Path(root) if root else Path(""),
                     {e.lower() for e in IMAGE_EXTS}, count_pages=count_pages,
                     uncounted=UNCOUNTED_REMOTE)
    pages, skipped = list(listed), listed.skipped
    uncounted = [s.rel for s in skipped if s.reason == UNCOUNTED_REMOTE]
    if uncounted:
        logger.warning(
            f"[batch] {len(uncounted)} PDF(s) in the share are not read: counting "
            f"their pages means downloading them first ({uncounted[0]}"
            + (f", … {len(uncounted) - 1} more)" if len(uncounted) > 1 else ")"))
    return PageList(narrow(pages, limit=limit, sample=sample, seed=seed), skipped)


# ── results on disk ──────────────────────────────────────────────────────────

def result_paths(out_dir: Path, key: str) -> tuple[Path, Path]:
    """``(text file, json file)`` for one page's reading by one model."""
    return out_dir / f"{key}.txt", out_dir / f"{key}.json"


def is_complete(json_path: Path, settings: Optional[str] = None) -> bool:
    """True when this page has already been read by this model, into this shape.

    Deliberately parses the file rather than trusting its existence: the whole
    point of resuming is that the previous run was interrupted, and a file that
    cannot be parsed is exactly what an interruption leaves behind. A result
    written by a different schema version is *not* complete — re-reading the page
    is cheaper than a corpus mixing two shapes.

    **A truncated page used to count as read, and that was a trap.** A page that
    hits the model's output ceiling comes back as an ordinary success: a 200, a
    ``.txt`` and a ``.json`` on disk, and a text that stops mid-sentence. The
    report counts it in the "cut off" column, so it is named — but the obvious
    remedy, *raise the ceiling and run it again*, did nothing to exactly those
    pages, because presence-resume had already filed them as done. On
    2026-10-10 three of the first thirteen pages of a 300-page run were cut off
    this way.

    ``settings`` is how that is fixed without re-reading a page for nothing: a
    recogniser that declares what produced a reading — its prompt, its thinking
    level, its ceiling — gets the stricter rule, and a truncated page is
    incomplete whenever those differ from the record's. Identical settings mean
    the same outcome, so the page stays skipped and no money is spent proving
    it. A recogniser that declares nothing (the gateway's) behaves exactly as
    before, because the question "would this come out differently now?" has no
    answer there.
    """
    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if data.get("schema") != SCHEMA or not isinstance(data.get("text"), str):
        return False
    if settings is not None and data.get("truncated"):
        return data.get("settings") == settings
    return True


def _write_atomic(path: Path, payload: str) -> None:
    """Write through a temp file in the same directory, then rename.

    ``os.replace`` is atomic within a filesystem, so a reader — including the next
    run's ``is_complete`` — sees either the old file or the whole new one, never a
    truncated one. Without this, a run killed mid-write leaves a file that exists,
    parses as far as it goes, and is skipped for ever.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, path)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ── outcomes ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class PageOutcome:
    """What happened to one page under one model."""

    key: str
    model: str
    status: str                    # "done" | "skipped" | "failed"
    chars: int = 0
    lines: int = 0
    timing_ms: int = 0
    error: str = ""
    #: The reading stopped at the model's token ceiling, not at the end of the
    #: page. Not a failure — the text is real, there is just less of it than the
    #: page has — so it is counted separately rather than folded into either.
    truncated: bool = False
    #: What kind of reading it is (#483), carried from the page's own JSON rather
    #: than recomputed here: the number in the report and the verdict on disk are
    #: then the same value, and cannot drift into disagreeing about one page.
    verdict: str = ""
    #: Set when the failure is one that ends the model rather than the page.
    fatal: bool = False
    #: Why, in the words the report should use. "Abandoned" alone leaves the
    #: reader to guess whether to re-run, and a busy GPU and an unknown model id
    #: want opposite actions.
    reason: str = ""
    #: True when this failure was a source/IO problem (share unavailable,
    #: ParseError), not a model or gateway problem.  Source errors go through
    #: the source-error circuit (pause + retry), not the model circuit.
    source_error: bool = False
    #: True when the source answered that it does not *have* this page. Also a
    #: source error, but a permanent one: it must not pause the run or be
    #: retried, and it is a fact about the corpus rather than about the share.
    source_missing: bool = False

    @property
    def ok(self) -> bool:
        return self.status in ("done", "skipped")


@dataclass
class ModelOutcome:
    """What happened to one model over the whole corpus."""

    model: str
    done: int = 0
    skipped: int = 0
    failed: int = 0
    chars: int = 0
    lines: int = 0
    truncated: int = 0
    #: Which pages were cut off, not merely how many. The count alone said that
    #: the corpus is short without saying where, so the only way to re-read the
    #: affected pages was to grep the log for the warning — and the log names the
    #: image file, not the page key the runner selects by (#616).
    truncated_keys: list[str] = field(default_factory=list)
    #: Pages the model read without producing a single character. A success by
    #: every other measure — 200, no error, a file on disk — and empty. Counted
    #: and named, because a corpus is silently short by however many of these it
    #: contains and no other column moves when one happens.
    empty: int = 0
    empty_keys: list[str] = field(default_factory=list)
    #: Pages where the model lost control and padded: 8 000 characters of one
    #: digit, `truncated` false, a 200 and two files on disk. The same class of
    #: silent failure as `empty`, and it had no column either — while moving every
    #: average that includes it, which `empty` does not.
    repetitive: int = 0
    repetitive_keys: list[str] = field(default_factory=list)
    #: Pages where the reading argues with itself instead of giving the page
    #: (#619). Three of the four `cut off` pages of `gemini-300-strict` were
    #: this, and the only reason anybody saw them is that the arguing ran into
    #: the token ceiling — the same class of silent failure as `empty` and
    #: `repetitive`, and it had no column either.
    deliberated: int = 0
    deliberation_keys: list[str] = field(default_factory=list)
    #: Every verdict, counted (#483): ``{"ok": n, "empty": n, "short": n,
    #: "repetitive": n}``. `empty` and `repetitive` have their own columns
    #: because the report names those pages, but `short` and `ok` had nowhere to
    #: be counted at all — so the report's numbers could not be held against the
    #: sum of the page verdicts, which is what the issue asks for. Counted from
    #: the verdicts themselves, so the two cannot drift apart.
    verdicts: dict = field(default_factory=dict)
    recognition_ms: int = 0
    elapsed_s: float = 0.0
    #: Why the model was abandoned before the end of the corpus, if it was.
    aborted: str = ""
    errors: list[str] = field(default_factory=list)
    #: How many of the failed pages were source/IO failures (share down, ParseError).
    source_errors: int = 0
    #: Keys of pages that failed due to source problems (for the second-pass retry).
    source_error_keys: list[str] = field(default_factory=list)
    #: How many pages the source said it does not have, and which. Separate from
    #: `source_errors` because the two want opposite actions: re-run later for an
    #: outage, look at the corpus for a page that is gone.
    source_missing: int = 0
    source_missing_keys: list[str] = field(default_factory=list)
    #: What the card drew while this model ran (serving-atr-inference#240): the
    #: difference of two readings of the gateway's meter, from
    #: :func:`energy_between`. None when nothing was read: a run without the
    #: meter, or one rebuilt from files written before #240.
    energy: Optional[dict] = None
    #: The headroom lease held for this model (#474), as
    #: :meth:`headroom_lease.HeadroomLease.record` gives it. None when the model
    #: fitted without one — and then the report has no lease section.
    lease: Optional[dict] = None

    @property
    def wh_per_page(self) -> Optional[float]:
        """Watt-hours per page read in this run. Failed pages drew power too and
        are in the numerator; resumed pages drew none and are in neither."""
        wh = (self.energy or {}).get("wh")
        return wh / self.done if wh is not None and self.done else None

    @property
    def wh_per_1000_lines(self) -> Optional[float]:
        wh = (self.energy or {}).get("wh")
        return wh / self.lines * 1000 if wh is not None and self.lines else None

    @property
    def attempted(self) -> int:
        return self.done + self.skipped + self.failed

    @property
    def flagged_keys(self) -> list[str]:
        """The pages this report asks somebody to look at, as a selection.

        Empty, padded and cut off are three different defects with three
        different remedies, but they share one property that the report could not
        act on: each is a page whose reading is not worth keeping. Naming them in
        prose left the next step manual — read the Markdown, copy the keys out by
        hand, write a list file. As one sorted list they are what `--keys-from`
        takes, so "re-read what went wrong" is a selection rather than an
        instruction to a reader (#616).

        Deduplicated: a page can be cut off *and* padded, and re-reading it twice
        would be a second call for one page.
        """
        return sorted(set(self.empty_keys) | set(self.repetitive_keys)
                      | set(self.truncated_keys) | set(self.deliberation_keys))

    @property
    def mean_chars(self) -> float:
        return self.chars / self.done if self.done else 0.0

    @property
    def mean_ms(self) -> float:
        return self.recognition_ms / self.done if self.done else 0.0


@dataclass
class BatchReport:
    run: str
    out_root: Path
    pages: int
    models: list[ModelOutcome] = field(default_factory=list)
    started_at: str = ""
    elapsed_s: float = 0.0
    #: True when the report was reconstructed from the files on disk rather than
    #: observed as the run happened. What is on disk cannot show a page that
    #: failed and wrote nothing, so a rebuilt report says so where the table is.
    rebuilt: bool = False
    #: Files the listing saw and did not turn into pages, with the reason (#476).
    #: In the report rather than nowhere: a PDF derivative skipped in silence and
    #: a folder lost because nobody noticed look identical from the outside, and
    #: the fourteen failures that opened this issue were invisible for the same
    #: reason — they were counted against a model.
    skipped_files: list = field(default_factory=list)
    #: The run-level provenance header's facts (#482). The corpus root, the
    #: gateway that answered, when the run finished, and the gateway's identity
    #: for each model — said once here rather than six thousand times in the
    #: page records, because six thousand copies of a fact are six thousand
    #: chances for one of them to differ.
    source: Optional[str] = None
    gateway: Optional[str] = None
    ended_at: str = ""
    #: ``{model: provenance.ModelIdentity}``. Empty when no probe was taken, in
    #: which case the header says ``revision_kind: "unreported"`` rather than
    #: naming a version nobody established.
    identities: dict = field(default_factory=dict)

    @property
    def any_aborted(self) -> bool:
        return any(m.aborted for m in self.models)

    @property
    def flagged_keys(self) -> list[str]:
        """Every model's flagged pages in one sorted selection (#616).

        Across models rather than per model, because the next run reads the
        *pages*: a page one model lost and another read is still a page worth
        re-reading, and the selection a run takes names pages, not pairs.
        """
        keys: set[str] = set()
        for m in self.models:
            keys |= set(m.flagged_keys)
        return sorted(keys)

    def to_dict(self) -> dict:
        return {
            "schema": SCHEMA,
            "run": self.run,
            "pages": self.pages,
            "started_at": self.started_at,
            "elapsed_s": round(self.elapsed_s, 1),
            "rebuilt": self.rebuilt,
            "skipped_files": [{"file": s.rel, "reason": s.reason}
                              for s in self.skipped_files],
            "provenance": provenance.run_header(
                self.run, source=self.source, gateway=self.gateway,
                models=[m.model for m in self.models],
                identities=self.identities,
                started_at=self.started_at, ended_at=self.ended_at),
            "models": [
                {
                    "model": m.model, "done": m.done, "skipped": m.skipped,
                    "failed": m.failed, "chars": m.chars, "lines": m.lines,
                    "truncated": m.truncated,
                    "truncated_keys": list(m.truncated_keys),
                    "empty": m.empty,
                    "empty_keys": list(m.empty_keys),
                    "repetitive": m.repetitive,
                    "repetitive_keys": list(m.repetitive_keys),
                    "deliberated": m.deliberated,
                    "deliberation_keys": list(m.deliberation_keys),
                    "verdicts": dict(m.verdicts),
                    "recognition_ms": m.recognition_ms,
                    "elapsed_s": round(m.elapsed_s, 1),
                    "aborted": m.aborted,
                    "source_errors": m.source_errors,
                    "source_missing": m.source_missing,
                    "source_missing_keys": list(m.source_missing_keys),
                    "errors": m.errors[:20],
                    "energy": m.energy,
                }
                for m in self.models
            ],
        }


# ── failure classification ───────────────────────────────────────────────────

def classify_failure(exc: BaseException) -> tuple[bool, bool]:
    """``(retryable, fatal_for_model)`` for one recognition failure.

    Three kinds, and treating them alike is what makes a batch runner waste a
    night:

    * **no answer / 5xx** — the gateway is loading a model, restarting, or the
      connection dropped. Retryable; not fatal.
    * **503** — the GPU is claimed by a training run. Not retryable and not the
      next page's problem either: the claim lasts as long as the run does, so it
      ends the model. Measured on 2026-09-15, this cost fifteen requests across
      five pages before the runner gave up on a reply that said so the first time.
    * **401 / 403 / 404** — a rejected key or a model id the gateway does not
      have. Neither a retry nor the next page changes it, so it ends the model.
    * **anything else (4xx)** — the request was wrong for *this* page (an image
      the engine rejected, a 422). The page is lost, the model goes on.

    503 and 404 both end the model and mean opposite things: *not now* against
    *not here*. :func:`abandon_reason` keeps them apart in the report, because a
    run abandoned for a busy GPU is one to repeat and a run abandoned for an
    unknown model id is one to fix.
    """
    status = getattr(exc, "status_code", None)
    if status is None:
        return True, False                      # unreachable / timeout / reset
    if status == BUSY_STATUS:
        return False, True
    if status in FATAL_STATUSES:
        return False, True
    if status >= 500:
        return True, False
    return False, False


def abandon_reason(exc: BaseException) -> str:
    """Why a model stopped, in the words the report should use.

    Not decoration: "abandoned" alone leaves the reader to guess whether to
    re-run, and the two common causes want opposite actions.
    """
    status = getattr(exc, "status_code", None)
    if status == BUSY_STATUS:
        return ("the GPU is claimed by a training run — nothing is wrong with the "
                "model or this batch; re-run when the run finishes")
    if status in FATAL_STATUSES:
        return ("the gateway rejected the request outright (auth, or a model id it "
                "does not have) — re-running changes nothing")
    return "too many consecutive failures"


# ── the recogniser ───────────────────────────────────────────────────────────

# (image path, model id) -> the gateway's result object
Recogniser = Callable[[Path, str], object]


class PageSource(Protocol):
    """Where the runner gets a page's bytes from.

    One method, so the batch runner never has to know whether the corpus is a
    directory on local disk or a mounted share with a working-copy cache in front
    of it — and so a test can hand it a stub instead of a mount.
    """

    def fetch(self, src: Path) -> tuple[Path, dict]:
        """``(a local path to read, a record of the original file)``."""


def gateway_recogniser(base_url: Optional[str] = None,
                       timeout: Optional[float] = None) -> Recogniser:
    """A recogniser backed by the ATR gateway, holding one HTTP connection open.

    ``/recognize``, not ``/ocr``: ``/ocr`` accepts only kraken and trocr, and
    rejects every ``vllm`` model with a 400 — and ``/recognize`` is also the only
    one that returns the per-line readings this batch keeps.

    The client is opened once and reused for the whole run. A connection per page
    would spend a TLS handshake on every call and, over a long batch, exhaust
    ephemeral ports on the client before it exhausted anything on the gateway.
    """
    from agent_a.kraken_client import KrakenHTTPClient

    client = KrakenHTTPClient(base_url=base_url, timeout=timeout)
    client.__enter__()

    def _recognise(image: Path, model: str):
        return client.recognize(image, model=model)

    _recognise.close = lambda: client.__exit__(None, None, None)  # type: ignore[attr-defined]
    return _recognise


# ── one page ─────────────────────────────────────────────────────────────────

def _result_payload(page: PageRef, model: str, run: str, result,
                    source: Optional[dict] = None,
                    read_path: Optional[Path] = None,
                    identity: Optional["provenance.ModelIdentity"] = None) -> dict:
    """The JSON written beside the transcription.

    It carries the source's **sha256** as well as its name. A comparison that
    outlives the staging directory has to be able to say which bytes produced a
    reading; a filename cannot, and re-scanned or re-cropped images keep their
    names.

    ``source`` is that record, already computed — a page cache hashes the
    original while it has it in hand, and hashing it again would mean pulling
    25 MB back across a mount for a number we were handed. Without one the file
    is hashed here, as it always was. ``read_path`` names the working copy the
    model actually saw when it was not the original itself, so the digest and
    the image are never confused for each other.
    """
    src = provenance.source_ref(page, source, read_path, digest=_sha256)
    # One timestamp for both: the payload and its provenance block naming
    # different seconds would be a contradiction nobody could resolve later.
    recognised_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return {
        "schema": SCHEMA,
        "run": run,
        "model": model,
        "engine": getattr(result, "engine", "") or "",
        "doc_id": page.doc_id,
        "source": src,
        "text": getattr(result, "text", "") or "",
        "lines": list(getattr(result, "lines", []) or []),
        "confidence": getattr(result, "confidence", 0.0),
        "segmented_by": getattr(result, "segmented_by", None),
        "timing_ms": int(getattr(result, "timing_ms", 0) or 0),
        "truncated": bool(getattr(result, "truncated", False)),
        # What produced this reading, when the recogniser can say: the prompt by
        # digest, the thinking level, the output ceiling. Written beside the
        # existing keys and **without bumping SCHEMA**, because a version bump
        # would make every page of every earlier run incomplete and re-read a
        # corpus to gain a field that is None in all of it. Absent reads as
        # "this recogniser does not declare its settings", which is the gateway.
        "settings": getattr(result, "settings", None),
        # What kind of reading this is (#483). Written here because the verdict is
        # cheap to compute once and expensive to recover: a corpus whose pages do
        # not carry it can only be judged by reading all of it again.
        "quality": page_quality.classify(
            getattr(result, "text", "") or "").as_dict(),
        "second_opinion": getattr(result, "second_opinion", None),
        "gateway_version": getattr(result, "service_version", "?"),
        "recognised_at": recognised_at,
        # Where this reading came from, as data rather than as prose in the
        # report (#482): the image, the model the *gateway* named, its revision
        # with the kind of revision it is, and the recognition level. Beside the
        # existing keys rather than replacing them, so `is_complete` still
        # accepts pages written before it and a resumed run does not rewrite
        # their provenance.
        "provenance": provenance.page_provenance(
            page, model, run, result, source=source, read_path=read_path,
            identity=identity, recognised_at=recognised_at),
    }


def _fetch_page(page: PageRef, cache: "PageSource", retries: int,
                backoff: float, sleep) -> tuple[Path, dict]:
    """The page's bytes, retried the way a recognition is retried.

    **This is the half that was missing.** A recognition that hits a 5xx is
    retried with backoff; a *fetch* that hit one was not, so a transient error
    from the share made that page permanently failed — and five in a row
    abandoned the model. On 2026-09-21 the share answered four concurrent 25 MB
    downloads with `500 Internal Server Error` and with XML that does not parse,
    and a 6742-page run died after 29 pages with a report blaming the model.

    Retried on **anything**, because nothing a source can do says "this model is
    wrong". A file that is genuinely gone still fails after the retries, and it
    fails as one page rather than as the run.
    """
    last: BaseException | None = None
    for attempt in range(retries + 1):
        try:
            # The page index only when there is one: a cache (or a test double)
            # that predates PDFs takes one argument, and a plain scan has nothing
            # to say with a second.
            if page.pdf_page is None:
                return cache.fetch(page.path)
            return cache.fetch(page.path, page.pdf_page)
        except Exception as exc:  # noqa: BLE001 — re-raised below once retries run out
            last = exc
            # A page the source does not have will not appear within four
            # seconds. Retrying it only delays the report that says so.
            if attempt == retries or source_is_missing(exc):
                break
            wait = backoff * (2 ** attempt)
            logger.warning(f"[batch] fetching {page.key}: {type(exc).__name__}: {exc} "
                           f"— retry in {wait:.0f}s")
            sleep(wait)
    raise last  # type: ignore[misc]


def describe_source_error(exc: BaseException) -> str:
    """What a failed fetch says, in words that point at the share (#456).

    The manifest kept what the exception printed, and for the failure that ended
    a 1920-page run that was ``not well-formed (invalid token): line 2, column
    131`` — a parser complaining about a document nobody in this repo asked for.
    It comes from webdav4 parsing a WebDAV multistatus body, so the fact worth
    recording is that the share answered with something that is not XML, which is
    what a Nextcloud error page is.

    An HTTP status is carried the same way: ``500`` from the share is not a
    sentence a reader should have to reconstruct. No URL is included — a share
    URL carries its token.
    """
    if source_is_missing(exc):
        return ("the source does not have this page — it is not a share outage "
                "and a retry cannot help")
    if isinstance(exc, ElementTree.ParseError):
        return (f"share answered with a body that is not XML ({exc}) — a WebDAV "
                "response was expected, and an error page is what this usually is")
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if status is not None:
        phrase = getattr(response, "reason_phrase", "") or ""
        return f"share answered {status} {phrase}".rstrip()
    return str(exc)


def source_is_missing(exc: BaseException) -> bool:
    """True when the source does not *have* this page, as opposed to not
    answering about it.

    The distinction cost two and a half hours on 2026-10-04. The share stopped
    holding a whole holding (`Briefe UB Freiburg`), the runner treated each 404
    like the 500s of #456 — a transient outage — and so it waited: five source
    failures in a row, pause 60 s, then 120, then 900, retrying pages that had
    been deleted. Fifteen pages in 140 minutes, and the abort message it was
    heading for ("share unavailable") would have been wrong too: the share was
    up and answering 207 the whole time.

    Waiting cannot bring back a file that is gone, so a missing page is recorded
    and the run moves on. ``ResourceNotFound`` is webdav4's own name for the 404
    it has already interpreted; a 404 carried on a response and a local
    ``FileNotFoundError`` are the same fact from the other two sources.
    """
    if isinstance(exc, FileNotFoundError):
        return True
    if type(exc).__name__ == "ResourceNotFound":
        return True
    response = getattr(exc, "response", None)
    return getattr(response, "status_code", None) == 404


def log_first_source_error(exc: BaseException, key: str,
                           seen: Optional[set] = None) -> bool:
    """Log the traceback the first time each kind of source error turns up.

    Returns whether it logged. The manifest stores the type and the message, so
    the run that died on a ParseError could not say **where** webdav4 raised it —
    which left the cause of the outage in #456 open. One traceback per kind per
    run is cheap and is the missing evidence; the rest stay one line, because a
    share that is down produces hundreds of them.
    """
    kind = type(exc).__name__
    if seen is None or kind in seen:
        return False
    seen.add(kind)
    logger.opt(exception=exc).warning(
        f"[batch] first {kind} from the source (page {key}): "
        f"{describe_source_error(exc)}")
    return True


def _recognise_page(page: PageRef, model: str, run: str, out_dir: Path,
                    recognise: Recogniser, retries: int,
                    backoff: float = 2.0, sleep=time.sleep,
                    cache: Optional["PageSource"] = None,
                    source_kinds: Optional[set] = None,
                    identity: Optional["provenance.ModelIdentity"] = None) -> PageOutcome:
    """Read one page with one model, with retries, and write both artifacts.

    The text file is written **after** the JSON so that the JSON — the file
    ``is_complete`` checks — is never the newer of the two. A resumed run that
    found the JSON present and the text missing would skip a page whose
    transcription does not exist.

    With a ``cache``, the page is fetched through it: the corpus root may be a
    mounted share where opening a file is a network transfer, and the cache turns
    that into one transfer per page for the life of the cache directory. It is
    consulted **after** the completeness check, so a resumed run does not touch
    the mount for pages it already has.
    """
    txt_path, json_path = result_paths(out_dir, page.key)
    if is_complete(json_path, getattr(recognise, "settings", None)):
        return PageOutcome(key=page.key, model=model, status="skipped")

    read_path, source = page.path, None
    if cache is not None:
        try:
            read_path, source = _fetch_page(page, cache, retries, backoff, sleep)
        except Exception as exc:  # noqa: BLE001 — an unfetchable page is that page's failure
            log_first_source_error(exc, page.key, source_kinds)
            return PageOutcome(
                key=page.key, model=model, status="failed",
                error=f"source: {type(exc).__name__}: {describe_source_error(exc)}",
                source_error=True, source_missing=source_is_missing(exc))

    last_exc: Optional[BaseException] = None
    for attempt in range(retries + 1):
        try:
            result = recognise(read_path, model)
            break
        except Exception as exc:  # noqa: BLE001 — classified below, never swallowed
            retryable, fatal = classify_failure(exc)
            last_exc = exc
            if fatal:
                return PageOutcome(key=page.key, model=model, status="failed",
                                   error=f"{type(exc).__name__}: {exc}", fatal=True,
                                   reason=abandon_reason(exc))
            if not retryable or attempt == retries:
                return PageOutcome(key=page.key, model=model, status="failed",
                                   error=f"{type(exc).__name__}: {exc}")
            wait = backoff * (2 ** attempt)
            logger.warning(f"[batch] {model} {page.key}: {exc} — retry in {wait:.0f}s")
            sleep(wait)
    else:  # pragma: no cover — the loop always breaks or returns
        return PageOutcome(key=page.key, model=model, status="failed",
                           error=f"{type(last_exc).__name__}: {last_exc}")

    payload = _result_payload(page, model, run, result, source=source,
                              read_path=read_path, identity=identity)
    _write_atomic(json_path, json.dumps(payload, ensure_ascii=False, indent=2))
    _write_atomic(txt_path, payload["text"])
    return PageOutcome(
        key=page.key, model=model, status="done",
        chars=len(payload["text"]), lines=len(payload["lines"]),
        timing_ms=payload["timing_ms"], truncated=payload["truncated"],
        verdict=(payload.get("quality") or {}).get("verdict", ""),
    )


# ── one model over the corpus ────────────────────────────────────────────────

def _append_manifest(manifest: Path, record: dict) -> None:
    """Append one line to the run manifest. Never fatal: a manifest that cannot
    be written must not cost a page that was recognised successfully."""
    try:
        manifest.parent.mkdir(parents=True, exist_ok=True)
        with open(manifest, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        logger.warning(f"[batch] manifest write failed: {exc}")


def _progress_line(model: str, done: int, total: int, outcome: "ModelOutcome",
                   elapsed: float) -> str:
    """How far a model is, at a rate that is not a lie on a resumed run.

    The rate used to be ``done / elapsed``, where ``done`` counts every position
    walked — **including pages skipped because they were already on disk**. Those
    cost microseconds, so a resumed run reported a rate inflated by however much
    it had already finished: on 2026-09-22, ``18.2 p/min`` against a measured 2.3,
    and an ETA of 248 minutes against a real 33 hours. The giveaway was the ETA
    *growing* between lines as the inflated rate decayed toward the true one.

    So the rate counts only pages this run actually worked — read or failed —
    and the line states the three counts separately, because "2250 of 6742" and
    "330 of them by this process" are both true and only one of them is a speed.

    The ETA assumes every remaining position still needs work. On a resumed run
    some of them will be skipped and it will finish earlier, which is the
    direction an estimate should be wrong in; the ``skipped`` count in the same
    line is what tells a reader to expect that.
    """
    worked = outcome.done + outcome.failed
    parts = [f"[batch] {model}: {done}/{total} pages",
             f"({outcome.done} read, {outcome.failed} failed, "
             f"{outcome.skipped} skipped)"]
    if worked and elapsed > 0:
        rate = worked / elapsed
        eta_min = (total - done) / rate / 60
        parts.append(f"{rate * 60:.1f} p/min")
        parts.append(f"ETA {eta_min:.0f} min" if eta_min < 120
                     else f"ETA {eta_min / 60:.1f} h")
    return " · ".join(parts)


def run_model(pages: Sequence[PageRef], model: str, run: str, out_root: Path,
              recognise: Recogniser, *, retries: Optional[int] = None,
              concurrency: Optional[int] = None,
              max_consecutive_failures: int = MAX_CONSECUTIVE_FAILURES,
              manifest: Optional[Path] = None,
              cache: Optional["PageSource"] = None,
              identity: Optional["provenance.ModelIdentity"] = None,
              heartbeat: Optional[Callable[[], None]] = None,
              sleep=time.sleep) -> ModelOutcome:
    """Read every page with one model, writing into ``out_root/<model>/``.

    Abandons the model on a fatal failure (an id the gateway does not have, a
    rejected key) or after ``max_consecutive_failures`` model errors in a row.
    The model-error consecutive counter resets on any success, so a corpus with
    a few bad images runs to the end while a gateway that has gone away does
    not consume the rest of the night before saying so.

    Source errors (share unavailable, ParseError) are handled separately
    (agentic-historian#456): they do NOT increment the model-error counter
    and do NOT abandon the model. After MAX_CONSECUTIVE_SOURCE_FAILURES the
    run pauses with exponential back-off and retries the failed pages. After
    SOURCE_PAUSE_BUDGET total source errors the model is abandoned with a
    distinct reason ("share unavailable") so it is clear nothing is wrong with
    the model itself. Pages that failed the source check get a second pass at
    the end of the main loop before the model is declared abandoned.
    """
    retries = config.ATR_BATCH_RETRIES if retries is None else retries
    concurrency = config.ATR_BATCH_PAGE_CONCURRENCY if concurrency is None else concurrency
    out_dir = out_root / model
    out_dir.mkdir(parents=True, exist_ok=True)
    outcome = ModelOutcome(model=model)

    # ── source-error circuit (agentic-historian#456) ────────────────────────
    # Pages that fail to fetch (share down, ParseError, timeout) are tracked
    # and retried at the end of the main loop.  Source errors do NOT increment
    # the model-error consecutive counter and do NOT abandon the model.
    source_fail_pages: list[PageRef] = []
    #: The page behind a key, so a retry has the page and not just its outcome.
    by_key = {page.key: page for page in pages}
    #: Kinds of source error already logged with a traceback, once each (#456).
    source_kinds: set[str] = set()

    # ── model-error circuit (existing behaviour) ────────────────────────────
    consecutive = 0
    consecutive_source = 0

    started = time.perf_counter()
    total = len(pages)

    def _one(page: PageRef) -> PageOutcome:
        return _recognise_page(page, model, run, out_dir, recognise, retries,
                               sleep=sleep, cache=cache, source_kinds=source_kinds,
                               identity=identity)

    def _recovered(res: PageOutcome) -> None:
        """A page that failed the source check and then read: undo its failure.

        Counted once, not twice: the page was folded in as failed on the pass
        that could not fetch it, so the counters, the error line and the source
        key all have to go before it is counted as done.
        """
        outcome.failed = max(0, outcome.failed - 1)
        outcome.source_errors = max(0, outcome.source_errors - 1)
        if res.key in outcome.source_error_keys:
            outcome.source_error_keys.remove(res.key)
        outcome.errors = [e for e in outcome.errors if not e.startswith(f"{res.key}: ")]
        source_fail_pages[:] = [p for p in source_fail_pages if p.key != res.key]
        outcome.done += 1
        outcome.chars += res.chars
        outcome.lines += res.lines
        outcome.recognition_ms += res.timing_ms
        outcome.truncated += int(res.truncated)
        if res.truncated:
            outcome.truncated_keys.append(res.key)

    def _record(index: int, res: PageOutcome) -> bool:
        """Fold one page outcome in. Returns False when the model must stop.

        Source errors (res.source_error=True) go through the source circuit:
        they do NOT increment the model consecutive counter and do NOT abandon
        the model.  After MAX_CONSECUTIVE_SOURCE_FAILURES the run pauses with
        exponential back-off and retries the failed pages.  Model errors
        (res.source_error=False) go through the model circuit as before.
        """
        nonlocal consecutive, consecutive_source
        if res.status == "done":
            outcome.done += 1
            outcome.chars += res.chars
            outcome.lines += res.lines
            outcome.recognition_ms += res.timing_ms
            outcome.truncated += int(res.truncated)
            if res.truncated:
                outcome.truncated_keys.append(res.key)
            # From the page's own verdict, never recomputed here (#483). `empty`
            # used to be `res.chars == 0`, which is a *different* question:
            # `chars` is the length of the raw text and the verdict strips
            # first, so a page of nothing but whitespace read `empty` on disk
            # and was not counted empty in the report. The two numbers the
            # issue asks to agree were already disagreeing, on exactly the case
            # its fourth test names.
            verdict = res.verdict or ("empty" if res.chars == 0 else "ok")
            outcome.verdicts[verdict] = outcome.verdicts.get(verdict, 0) + 1
            if verdict == "empty":
                outcome.empty += 1
                outcome.empty_keys.append(res.key)
            elif verdict == "repetitive":
                outcome.repetitive += 1
                outcome.repetitive_keys.append(res.key)
            elif verdict == "deliberation":
                outcome.deliberated += 1
                outcome.deliberation_keys.append(res.key)
        elif res.status == "skipped":
            outcome.skipped += 1
        else:
            outcome.failed += 1
            # Every failure is listed, source or model: the report's error list
            # is what a reader scans, and a page missing from it reads as one
            # that was never tried. Source failures are *also* counted on their
            # own, because they mean "fetch it again", not "look at the model".
            outcome.errors.append(f"{res.key}: {res.error}")
            if res.source_missing:
                # Counted, named, and then left alone: it is not owed by the
                # share, so it must not join the pages a pause waits for.
                outcome.source_missing += 1
                if len(outcome.source_missing_keys) < 20:
                    outcome.source_missing_keys.append(res.key)
            elif res.source_error:
                outcome.source_errors += 1
                if len(outcome.source_error_keys) < 20:
                    outcome.source_error_keys.append(res.key)
                # The page, not its outcome: the retry has to fetch something.
                page = by_key.get(res.key)
                if page is not None and all(p.key != res.key for p in source_fail_pages):
                    source_fail_pages.append(page)
        if manifest:
            _append_manifest(manifest, {
                "model": model, "key": res.key, "status": res.status,
                "chars": res.chars, "lines": res.lines, "timing_ms": res.timing_ms,
                "truncated": res.truncated, "error": res.error,
                "source_error": res.source_error,
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            })

        if res.ok:
            consecutive = 0
            consecutive_source = 0
        elif res.source_missing:
            # Neither circuit. A page that is gone says nothing about the model
            # and nothing about the share's health, so it must not move either
            # counter — the run reports it and carries on to the next page.
            logger.warning(f"[batch] {model} {res.key}: the source does not have "
                           f"this page")
            consecutive = 0
        elif res.source_error:
            # Source error: route through source circuit, not model circuit.
            # Reset model counter so source errors don't cause model abandon.
            logger.warning(f"[batch] {model} {res.key}: source error: {res.error}")
            consecutive = 0
            consecutive_source += 1
            if consecutive_source >= MAX_CONSECUTIVE_SOURCE_FAILURES:
                rounds = consecutive_source // MAX_CONSECUTIVE_SOURCE_FAILURES
                pause_s = min(SOURCE_PAUSE_BASE * (2 ** (rounds - 1)),
                              SOURCE_PAUSE_MAX)
                logger.warning(f"[batch] {model}: {consecutive_source} consecutive source "
                               f"failures \u2014 pausing {pause_s:.0f}s then retrying")
                sleep(pause_s)
                # Retry the pages the share owes us; one success says it is back.
                # Not through _record: those pages are already counted, and a
                # second failure must not pause again from inside a pause.
                for rp in list(source_fail_pages):
                    ret = _one(rp)
                    if ret.status == "done":
                        _recovered(ret)
                        consecutive_source = 0
                        break
                    if ret.status == "skipped":
                        source_fail_pages[:] = [p for p in source_fail_pages
                                                if p.key != ret.key]
        else:
            # Model error: route through model circuit (existing behaviour).
            consecutive += 1
            consecutive_source = 0  # reset source counter on model error
            logger.error(f"[batch] {model} {res.key}: {res.error}")
            if res.fatal:
                outcome.aborted = f"{res.reason or 'fatal'} \u2014 {res.error} (on {res.key})"
                return False
            if consecutive >= max_consecutive_failures:
                outcome.aborted = (
                    f"{consecutive} consecutive failures, last on {res.key}: {res.error}"
                )
                return False

        if heartbeat is not None:
            # The lease's heartbeat (#473), from the loop that reads the pages:
            # a run that hangs loses its lease like one that died. It throttles
            # itself, and it never raises.
            heartbeat()
        done = index + 1
        if res.status == "done" and (done % 10 == 0 or done == total):
            logger.info(_progress_line(model, done, total, outcome,
                                       time.perf_counter() - started))
        return True

    logger.info(f"[batch] {model}: {total} page(s) \u2192 {out_dir}")
    if concurrency <= 1:
        for i, page in enumerate(pages):
            if not _record(i, _one(page)):
                break
    else:
        # Bounded, *ordered*, and submitted a window at a time.  Ordered because
        # the consecutive-failure counter has to follow the corpus, not the order
        # results happen to come back in.  A window at a time because
        # ``Executor.map`` submits every page up front: the circuit breaker would
        # then "stop" a model whose remaining four hundred pages are already
        # queued, which is not stopping.
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            stop = False
            for start in range(0, total, concurrency):
                window = pages[start:start + concurrency]
                for offset, res in enumerate(list(pool.map(_one, window))):
                    if not _record(start + offset, res):
                        stop = True
                        break
                if stop:
                    break

    # ── second pass: retry source-error pages before final abandon ──────────
    # The share is usually back within minutes; without this those pages stay
    # failed until a manual re-run.  On retry success the page is promoted
    # from failed\u2192done and outcome.source_errors is decremented.
    if source_fail_pages and not outcome.aborted:
        logger.info(f"[batch] {model}: second pass \u2014 retrying {len(source_fail_pages)} "
                    "pages that failed the source check")
        # Pages, not keys: this list is retried and counted, and one that held
        # strings would break the next reader who iterates it.
        still_failing: list[PageRef] = []
        for page in list(source_fail_pages):
            retry_res = _one(page)
            if retry_res.status == "done":
                _recovered(retry_res)
            elif retry_res.status == "skipped":
                source_fail_pages[:] = [p for p in source_fail_pages
                                        if p.key != retry_res.key]
            else:
                # Still failed. It stays counted from the first pass; only the
                # error line is updated, in case the reason changed.
                still_failing.append(page)
                outcome.errors = [e for e in outcome.errors
                                  if not e.startswith(f"{retry_res.key}: ")]
                outcome.errors.append(f"{retry_res.key}: {retry_res.error}")
        if still_failing:
            logger.warning(f"[batch] {model}: {len(still_failing)} source errors "
                           "persisted after second pass")
        source_fail_pages = still_failing
        if len(source_fail_pages) >= SOURCE_PAUSE_BUDGET:
            outcome.aborted = (
                f"share unavailable \u2014 {len(source_fail_pages)} pages could not be "
                "fetched after multiple retries; nothing is wrong with the model or "
                "gateway; re-run later (finished pages are preserved)"
            )

    outcome.elapsed_s = time.perf_counter() - started
    if outcome.aborted:
        logger.error(f"[batch] {model} ABANDONED \u2014 {outcome.aborted}")
    else:
        logger.info(
            f"[batch] {model} finished: {outcome.done} read, {outcome.skipped} already "
            f"present, {outcome.failed} failed ({outcome.source_errors} source, "
            f"{outcome.source_missing} not on the source) "
            f"in {outcome.elapsed_s / 60:.1f} min"
        )
    return outcome


# ── the question that costs 200 ms and was asked after 25 minutes ────────────


@dataclass
class ModelVerdict:
    """One model held against its card before the run starts (#472)."""

    model: str
    headroom: "object"          # utils.atr_gpu.Headroom; imported where used

    @property
    def fits(self) -> bool | None:
        return getattr(self.headroom, "fits", None)

    @property
    def registered(self) -> bool | None:
        """Whether ``/models`` listed this id. None when it did not answer."""
        return getattr(self.headroom, "registered", None)

    @property
    def runnable(self) -> bool:
        """Anything but a definite no. Unknown must not block (#472).

        Otherwise the first model whose ``vram_mb`` somebody forgot to fill in
        stops every run that names it, and the check gets removed instead of
        the field filled.

        **An unlisted id is a definite no, though, not an unknown.** It used to
        fall under "unknown — running anyway", and on 2026-10-01
        `kraken-bohemian_19th_v2` — one character off `kraken-bohemian_19th` —
        enumerated the whole 6742-page share for 23 minutes and then took a 404
        on its first page. It would have taken that 404 on all 6742: the gateway
        had already answered, listing the ids it has, and this was not among
        them. That is not doubt about a missing registry field, it is the
        gateway saying no.
        """
        if self.registered is False:
            return False
        return self.fits is not False

    def line(self) -> str:
        head = self.headroom
        card = getattr(head, "card", None)
        where = f"card {card}" if card is not None else "its card"
        if self.registered is False:
            return (f"NO {self.model}: {getattr(head, 'reason', '') or 'unknown id'}"
                    " — every page would take the same 404")
        if self.fits is None:
            return (f"?  {self.model}: {getattr(head, 'reason', '') or 'unknown'} "
                    "— running anyway")
        # An "ok" from the formula can still meet a 503 (serving-atr-inference#294),
        # so the line says when the number is not the gateway's.
        needs = _mib(head.needed_mib)
        if getattr(head, "need_source", None) == "formula":
            needs += " (our formula; the gateway named no figure)"
        if self.fits:
            return (f"ok {self.model}: needs {needs}, "
                    f"{_mib(head.free_mib)} free on {where}")
        lines = [f"NO {self.model}: needs {needs} on {where}, "
                 f"{_mib(head.free_mib)} free — {_mib(head.shortfall_mib)} short"]
        if getattr(head, "ours", None):
            held = " · ".join(f"{o.service or 'pid ' + str(o.pid)} {_mib(o.used_mib)}"
                              for o in head.ours)
            lines.append(f"     ours on {where}:   {held}")
        if getattr(head, "theirs", None):
            held = " · ".join(f"{o.service or 'pid ' + str(o.pid)}"
                              f"{' (' + o.user + ')' if o.user else ''} "
                              f"{_mib(o.used_mib)}" for o in head.theirs)
            lines.append(f"     not ours:          {held}")
        return "\n".join(lines)


def _mib(value: int | None) -> str:
    return "?" if value is None else f"{value:,} MiB"


@dataclass
class Preflight:
    """What the cards say about this run's models, before anything is read."""

    verdicts: list[ModelVerdict] = field(default_factory=list)

    @property
    def runnable(self) -> list[str]:
        return [v.model for v in self.verdicts if v.runnable]

    @property
    def refused(self) -> list[ModelVerdict]:
        return [v for v in self.verdicts if not v.runnable]

    @property
    def unknown(self) -> list[ModelVerdict]:
        """Doubt, which runs anyway — never a model the gateway denied.

        An unlisted id also has ``fits is None``, because nothing was measured
        about it. But ``unknown`` is the bucket whose meaning is "run anyway",
        and that is exactly what must not happen to an id the gateway answered
        about and does not have.
        """
        return [v for v in self.verdicts
                if v.fits is None and v.registered is not False]

    @property
    def nothing_runs(self) -> bool:
        """Every model was refused, so there is no run to start."""
        return bool(self.verdicts) and not self.runnable

    @property
    def leasable(self) -> list[str]:
        """Models that exist and do not fit — the ones a headroom lease could help (#473).

        Not an unlisted id (no lease makes a 404 go away) and not an unknown
        need (the gateway refuses to clear a card on a guess).
        """
        return [v.model for v in self.verdicts
                if v.fits is False and v.registered is not False]

    @property
    def unlisted(self) -> list[ModelVerdict]:
        """Models ``/models`` answered about and did not have. Typos live here."""
        return [v for v in self.verdicts if v.registered is False]

    def lines(self) -> list[str]:
        out = ["preflight:"]
        out += [f"  {line}" for v in self.verdicts for line in v.line().splitlines()]
        if self.unlisted:
            # --no-preflight is the wrong advice here: it would reproduce the 404
            # on every page instead of once. The gateway listed what it has.
            out.append("  Check the id against gateway_models — "
                       "--no-preflight only moves the 404 later.")
        if [v for v in self.refused if v.registered is not False]:
            out.append("  Stop one of ours, or run with --no-preflight.")
        return out


def preflight(models: Sequence[str], probe: dict | None = None,
              headroom: Callable[..., object] | None = None) -> Preflight:
    """Ask every model's card whether it has the room — once, and first.

    The order of a corpus run was: 24 minutes enumerating the share, the first
    page, the vLLM cold start, and *then* ``GPU 1 has 9742 MB free, needs 15848
    MB``. That is the arrangement that maximises the price of the answer, since
    the question takes 200 ms (#472).

    One probe for every model, not one each: ``gpu_headroom`` says why — asking
    the gateway twice for the same two reports is two chances for them to
    disagree. What a launch *needs* is the gateway's to say, so each model is also
    asked about with a dry run (``POST /headroom``), and the local formula stands in
    where the gateway names no figure (serving-atr-inference#294).

    ``headroom`` is the seam the tests use. Never raises: a preflight that
    throws is one that gets taken out, and ``gpu_headroom`` already answers
    "could not tell" as ``fits=None``.
    """
    if headroom is None:
        from functools import partial

        from headroom_lease import need_reader
        from utils.atr_gpu import gpu_headroom

        headroom = partial(gpu_headroom, ask_need=need_reader())
    if probe is None:
        try:
            from mcp_atr.server import gateway_probe

            probe = gateway_probe()
        except Exception as exc:  # noqa: BLE001 — unknown, not fatal
            logger.warning("preflight could not reach the gateway: {}", exc)
            probe = {}
    return Preflight([ModelVerdict(model=model, headroom=headroom(model, probe))
                      for model in models])


# ── what the card drew (serving-atr-inference#240) ───────────────────────────

#: A reading of the gateway's power meter for one model, or None.
EnergyReader = Callable[[str], Optional[dict]]

# ENERGY_FILE and LEASE_FILE (#474), beside a model's results, keep its energy and
# its lease for a rebuilt report; ``run_layout.page_files`` leaves them out of the pages.


def _write_lease(model_dir: Path, lease) -> None:
    """``lease.json`` beside the pages (#474): written when the lease is taken, when
    it is lost and when it is released, so ``job_status`` sees it while the model
    runs and a rebuilt report sees how it ended. Never raises: a record that
    cannot be written must not cost the pages."""
    try:
        _write_atomic(model_dir / LEASE_FILE, json.dumps(lease.record(), indent=2,
                                                         ensure_ascii=False))
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[batch] {model_dir.name}: lease record not written: {exc}")


def _lease_beat(model_dir: Path, lease) -> Callable[[], None]:
    """The heartbeat, and the record rewritten the moment the lease is lost."""
    def beat() -> None:
        was = lease.lost
        lease.beat()
        if lease.lost and not was:
            _write_lease(model_dir, lease)
    return beat


def energy_reader(base_url: Optional[str] = None, api_key: Optional[str] = None,
                  timeout: float = 10.0) -> EnergyReader:
    """Read ``GET /gpu/energy?model=…`` on the gateway; None when it cannot say.

    A gateway from before #240 answers 404, one with the meter off 503: the
    batch runs either way and its report says the energy was not read. Logged
    once, not per model.
    """
    import httpx

    url = (base_url or config.ATR_GATEWAY_URL or "").rstrip("/") + "/gpu/energy"
    key = config.ATR_API_KEY if api_key is None else api_key
    said: list[str] = []

    def read(model: str) -> Optional[dict]:
        try:
            r = httpx.get(url, params={"model": model},
                          headers={"X-API-Key": key} if key else {}, timeout=timeout)
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError) as exc:
            if not said:
                logger.warning("energy not read from {}: {}", url, exc)
                said.append(url)
            return None

    return read


def energy_between(before: Optional[dict], after: Optional[dict],
                   model: str) -> Optional[dict]:
    """What the model's card drew between two meter readings, and what shared it.

    The whole card's draw over the window, idle included: that is what the
    batch cost the machine. ``shared`` is True when another model was called or
    a foreign process was seen on the card inside the window — said, not split.
    ``watched`` is the share of the window the meter actually read; below 1 the
    watt-hours are a floor. None when there was nothing to subtract; a dict with
    only ``unmeasured`` when the two readings cannot be compared.
    """
    if before is None or after is None:
        return None
    if before.get("since") != after.get("since"):
        return {"unmeasured": "the gateway restarted while this model ran"}
    card = (after.get("model") or {}).get("card")
    c0 = (before.get("cards") or {}).get(str(card))
    c1 = (after.get("cards") or {}).get(str(card))
    if card is None or c0 is None or c1 is None:
        return {"unmeasured": f"the meter has no reading for card {card}"}
    window = after["monotonic_s"] - before["monotonic_s"]
    measured = c1["measured_s"] - c0["measured_s"]
    r0, r1 = before.get("requests") or {}, after.get("requests") or {}
    calls = {m: n - r0.get(m, 0) for m, n in r1.items() if n - r0.get(m, 0) > 0}
    own = calls.pop(model, 0)
    foreign = c1.get("foreign_seen", 0) - c0.get("foreign_seen", 0)
    return {
        "card": card,
        "wh": round(c1["wh"] - c0["wh"], 3),
        "window_s": round(window, 1),
        "measured_s": round(measured, 1),
        "gap_s": round(c1["gap_s"] - c0["gap_s"], 1),
        "watched": round(measured / window, 3) if window > 0 else None,
        "calls": own,
        "other_calls": calls,
        "foreign_seen": foreign,
        "shared": bool(calls) or foreign > 0,
    }


def run_batch(pages: Sequence[PageRef], models: Sequence[str], run: str,
              out_root: Path, recognise: Recogniser, *,
              probe: Optional[dict] = None, source: Optional[str] = None,
              gateway: Optional[str] = None, energy: Optional[EnergyReader] = None,
              headroom: Optional["object"] = None, needs_headroom: Sequence[str] = (),
              **kwargs) -> BatchReport:
    """Every model over every page, **model-major** — see the module docstring.

    One model being abandoned never stops the batch: the others still run, and the
    report says which one stopped and why. A run that aborts wholesale because the
    third model was mistyped throws away the two that worked.

    A model in ``needs_headroom`` did not fit at the preflight (#473). Right before
    its pass ``headroom`` (a :class:`headroom_lease.HeadroomClient`) asks the gateway
    to clear the card under a lease; the page loop renews it and the pass releases
    it. A model the gateway cannot make room for is abandoned with the gateway's
    reason, and the others still run.
    """
    out_root = Path(out_root)
    out_root.mkdir(parents=True, exist_ok=True)
    manifest = kwargs.pop("manifest", out_root / "manifest.jsonl")
    # The gateway's word on every model, taken once for the whole run (#482).
    # Once because the alternative is asking per page and letting six thousand
    # answers drift, and from the gateway because our own registry only says
    # which line stood in a configuration file when the run began.
    identities = provenance.model_identities(
        models, (probe or {}).get("models") if isinstance(probe, dict) else None)
    report = BatchReport(
        run=run, out_root=out_root, pages=len(pages),
        started_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        source=source, gateway=gateway, identities=identities,
        # `pages` is a PageList when it came from a listing and a plain list when
        # a caller built one; getattr rather than a type check, so a hand-made
        # list still runs and simply reports nothing skipped.
        skipped_files=list(getattr(pages, "skipped", []) or []),
    )
    started = time.perf_counter()
    for model in models:
        # Model-major is what makes this attributable: one model at a time on
        # the card, read before and after (serving-atr-inference#240).
        lease = None
        if headroom is not None and model in needs_headroom:
            from headroom_lease import HeadroomRefused

            try:
                lease = headroom.acquire(model, holder=run)
            except HeadroomRefused as exc:
                logger.error(f"[batch] {model}: no headroom — {exc}")
                report.models.append(ModelOutcome(model=model, aborted=f"no headroom: {exc}"))
                continue
            if lease is not None:
                logger.info(f"[batch] {model}: {lease.line()}")
                _write_lease(out_root / model, lease)
        before = energy(model) if energy else None
        try:
            outcome = run_model(pages, model, run, out_root, recognise, manifest=manifest,
                                identity=identities.get(model),
                                heartbeat=_lease_beat(out_root / model, lease)
                                if lease is not None else None,
                                **kwargs)
        finally:
            if lease is not None:
                lease.release()
                _write_lease(out_root / model, lease)
        if lease is not None:
            outcome.lease = lease.record()
        if energy:
            outcome.energy = energy_between(before, energy(model), model)
            if outcome.energy is not None:
                _write_atomic(out_root / model / ENERGY_FILE,
                              json.dumps(outcome.energy, indent=2))
        report.models.append(outcome)
    report.elapsed_s = time.perf_counter() - started
    report.ended_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return report


# ── several attempts at the same page ────────────────────────────────────────
#
# An empty answer turned out to be, on some pages, a property of the *attempt*
# rather than of the page (#623). Measured 2026-10-11 on the 25 pages
# `gemini-300-strict2` flagged, re-read twice with the same prompt and settings:
# the second attempt read 3 of them, among which two complete letters of ~950
# characters that five earlier readings had answered with nothing; the third
# attempt added two scraps and no letter. So the yield collapses after the
# second attempt, and a corpus wants the best of the attempts rather than the
# first.
#
# Which leaves the assembly, and `publish-batch` publishes one directory.

#: How a verdict ranks when the same page was read several times (#624).
#:
#: The one judgement in this module that is not a measurement, so it is written
#: here rather than buried in a comparison, and it is overridable:
#:
#: * `ok` is a reading of the page.
#: * `short` carries little — a stamp, `[unlesbar]`, an address panel — but what
#:   it carries is on the page.
#: * `empty` claims nothing.
#: * `repetitive` and `deliberation` rank **below** `empty`, which is the part
#:   worth arguing about: they carry text that is not a reading of the page, and
#:   published in an edition that is attributed invention. Nothing is better
#:   than something fabricated.
MERGE_RANK = {"ok": 3, "short": 2, "empty": 1, "repetitive": 0,
              "deliberation": 0}


@dataclass
class MergeChoice:
    """Which attempt a merged page came from, and what else was on offer."""

    key: str
    model: str
    run: str
    verdict: str
    attempt: int                    #: 1-based index into the runs as given
    #: The earliest run that holds this page at all, which is not always the
    #: first run given: a retry may cover pages the canonical run never did.
    first_attempt: int = 1
    considered: list = field(default_factory=list)   #: [(run, verdict), …]

    @property
    def improved(self) -> bool:
        """True when a later attempt beat an earlier one *of the same page*.

        Against `first_attempt` rather than against 1: a page that exists only
        in the third run was not improved by it, it was only found there, and
        counting it as an improvement would inflate the one number this merge
        exists to report.
        """
        return self.attempt > self.first_attempt


@dataclass
class MergeReport:
    out_root: Path
    runs: list = field(default_factory=list)
    choices: list = field(default_factory=list)
    #: Pages present in a later run and in none before it. Not an error — the
    #: later run may have read pages the first never covered — but worth saying,
    #: because it is also what a typo in a run name looks like.
    only_later: list = field(default_factory=list)

    @property
    def pages(self) -> int:
        return len(self.choices)

    @property
    def improved(self) -> list:
        return [c for c in self.choices if c.improved]

    def per_run(self) -> dict:
        """``{run: pages taken from it}``, in the order the runs were given."""
        counts = {r: 0 for r in self.runs}
        for choice in self.choices:
            counts[choice.run] = counts.get(choice.run, 0) + 1
        return counts


def merge_runs(run_dirs: Sequence[Path], out_root: Path, *,
               rank: Optional[dict] = None,
               dry_run: bool = False) -> MergeReport:
    """Write a run that holds the best attempt at each page.

    The runs are **ordered**: earlier is preferred, and the order is how a
    caller says which run is canonical. Within one rank the earliest wins, so
    merging a run with itself changes nothing and merging a canonical run with
    its retries keeps the canonical reading wherever the retry did no better.

    Ranking is by verdict (:data:`MERGE_RANK`) and *not* by length. A longer
    reading is not a better one — that is the column this project has refused to
    treat as quality since #326, and the pages that made the point are here: the
    `deliberation` pages carry 800–900 characters of the model arguing with
    itself and would win any length comparison against the transcription that
    replaced them.

    Every merged page keeps the payload of the attempt that produced it, so its
    `settings`, `gateway_version` and timings stay true, and gains a
    ``merged_from`` block naming that attempt and what the others said. Without
    it the result is a corpus assembled from three runs that cannot say which
    page came from which — and the whole reason the readings are comparable is
    that each one records what produced it.

    **One field is recomputed rather than carried: `quality` (#625.)** It is the
    only part of the payload that is not a fact about the call. `settings`,
    `timing_ms` and `gateway_version` record what the API was asked and what it
    answered, and rewriting those would be a lie; `quality` is a verdict this
    code derives from the text, and carrying an old one forward published a page
    whose two verdicts contradicted each other —

        merged_from.verdict : ok           (computed by the merge, today)
        quality.verdict     : repetitive   (computed when the page was read)

    — on a Marbach insert slip whose printed rule #623 had since stopped calling
    filler. The carried block was also missing the measures the current
    classifier stores, so it could not even be re-judged from its own numbers.
    Recomputed, the two verdicts are the same number by construction and the
    merged run's pages agree with the report written beside them.

    ``SCHEMA`` is not bumped: the block is additive, exactly as `settings` was
    in #613, so a merged page still reads as complete to `is_complete`.
    """
    ranking = dict(rank or MERGE_RANK)
    out_root = Path(out_root)
    runs = [Path(d) for d in run_dirs]
    if not runs:
        raise ValueError("merging needs at least one run")
    for directory in runs:
        if not directory.is_dir():
            raise FileNotFoundError(f"not a run directory: {directory}")

    report = MergeReport(out_root=out_root, runs=[d.name for d in runs])

    # {(model, key): [(attempt, run, payload, verdict), …]} in the given order.
    seen: dict = {}
    for attempt, directory in enumerate(runs, start=1):
        for model_dir in sorted(p for p in directory.iterdir() if p.is_dir()):
            for json_path in page_files(model_dir):
                data = _read_result(json_path)
                if data is None:
                    continue
                # The whole verdict object, not only its name: the merged page
                # stores the measures too, and classifying the same text twice
                # is how the stored verdict and the chosen one drift apart.
                quality = page_quality.classify(data["text"])
                seen.setdefault((model_dir.name, json_path.stem), []).append(
                    (attempt, directory.name, data, quality))

    for (model, key), attempts in sorted(seen.items()):
        best = min(attempts,
                   key=lambda a: (-ranking.get(a[3].verdict, 0), a[0]))
        attempt, run, data, quality = best
        verdict = quality.verdict
        choice = MergeChoice(
            key=key, model=model, run=run, verdict=verdict, attempt=attempt,
            first_attempt=attempts[0][0],
            considered=[(r, q.verdict) for _, r, _, q in attempts])
        report.choices.append(choice)
        if attempts[0][0] != 1:
            report.only_later.append(choice)
        if dry_run:
            continue

        out_dir = out_root / model
        out_dir.mkdir(parents=True, exist_ok=True)
        txt_path, json_path = result_paths(out_dir, key)
        payload = dict(data)
        payload["run"] = out_root.name
        # The one recomputed field; see the note in this function's docstring.
        # Taken from `verdict` rather than classified again, so the page's
        # stored verdict and the one the merge chose it by cannot drift.
        payload["quality"] = quality.as_dict()
        payload["merged_from"] = {
            "run": run,
            "attempt": attempt,
            "verdict": verdict,
            "of": len(attempts),
            "considered": [{"run": r, "verdict": q.verdict}
                           for _, r, _, q in attempts],
        }
        txt_path.write_text(payload["text"], encoding="utf-8")
        json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                             encoding="utf-8")

    return report


def format_merge_report(report: MergeReport) -> str:
    """What the merge took from where, for a human."""
    lines = [f"# Merged run — {report.out_root.name}", "",
             f"- pages: **{report.pages}**",
             f"- runs, in order of preference: "
             + ", ".join(f"`{r}`" for r in report.runs), ""]
    lines += ["| run | pages taken |", "|---|---:|"]
    for run, count in report.per_run().items():
        lines.append(f"| `{run}` | {count} |")

    improved = report.improved
    lines += ["", f"**{len(improved)} page(s) came from a later attempt.** "
              "On this corpus that is where two complete letters were found "
              "that five earlier readings had answered with nothing (#623), so "
              "the number is worth reading rather than skimming."]
    for choice in improved[:20]:
        was = ", ".join(f"{r}: {v}" for r, v in choice.considered)
        lines.append(f"  - {choice.key} → `{choice.run}` ({choice.verdict}) "
                     f"[{was}]")
    if len(improved) > 20:
        lines.append(f"  - … {len(improved) - 20} more")

    if report.only_later:
        lines += ["", f"**{len(report.only_later)} page(s) appear only in a "
                  "later run** and in none before it. That is legitimate when a "
                  "retry covered pages the first run never did — and it is also "
                  "what a mistyped run name looks like."]
    lines += ["", "Ranking is by verdict, never by length: a `deliberation` "
              "page carries 800 characters of the model arguing with itself and "
              "would win any comparison by size."]
    return "\n".join(lines) + "\n"


def report_from_outputs(run_dir: Path) -> BatchReport:
    """Rebuild a run's report from the results in its directory.

    The report a run writes is a record of what the runner *observed*, and two
    things make that an incomplete account of what is actually on disk.

    A **resumed** run sees most of its corpus as `skipped` and counts nothing
    about it — not its characters, not its timings, and not whether it came back
    empty. Since a long run is resumed at least once, the empty column, which
    exists precisely because nothing else moves when a page comes back blank, is
    the number most likely to be wrong in the direction of "nothing to see".

    A run whose code changed mid-flight is the other: the corpus run of
    2026-09-17 started before the empty column existed and finished after, so its
    report simply has no such column while 77 of its 899 pages were blank.

    Rebuilding reads the results themselves, so both cases come out right. What
    it cannot recover is a page that failed: a failure writes no file, and a
    missing file is indistinguishable from a page nobody asked for. The rebuilt
    report is marked and says so rather than reporting a confident zero.
    """
    run_dir = Path(run_dir)
    if not run_dir.is_dir():
        raise FileNotFoundError(f"not a run directory: {run_dir}")

    report = BatchReport(run=run_dir.name, out_root=run_dir, pages=0, rebuilt=True)
    stamps: list[datetime] = []
    for model_dir in sorted(p for p in run_dir.iterdir() if p.is_dir()):
        outcome = ModelOutcome(model=model_dir.name)
        seen: list[datetime] = []
        for json_path in page_files(model_dir):
            data = _read_result(json_path)
            if data is None:
                outcome.failed += 1
                if len(outcome.errors) < 20:
                    outcome.errors.append(f"{json_path.stem}: unreadable result")
                continue
            text = data["text"]
            outcome.done += 1
            outcome.chars += len(text)
            outcome.lines += len(data.get("lines") or [])
            outcome.recognition_ms += int(data.get("timing_ms") or 0)
            outcome.truncated += int(bool(data.get("truncated")))
            if data.get("truncated"):
                outcome.truncated_keys.append(json_path.stem)
            # Recomputed rather than read from the stored verdict: a run that
            # finished before `quality` existed has none, and the whole point of
            # a rebuilt report is to describe what is on disk. One call, so the
            # four counts come from one classification of each page.
            verdict = page_quality.classify(text).verdict
            outcome.verdicts[verdict] = outcome.verdicts.get(verdict, 0) + 1
            if verdict == "empty":
                outcome.empty += 1
                outcome.empty_keys.append(json_path.stem)
            elif verdict == "repetitive":
                outcome.repetitive += 1
                outcome.repetitive_keys.append(json_path.stem)
            elif verdict == "deliberation":
                outcome.deliberated += 1
                outcome.deliberation_keys.append(json_path.stem)
            when = _parse_stamp(data.get("recognised_at"))
            if when:
                seen.append(when)
            if data.get("run"):
                report.run = data["run"]
        if seen:
            outcome.elapsed_s = (max(seen) - min(seen)).total_seconds()
            stamps += seen
        energy_file = model_dir / ENERGY_FILE
        if energy_file.exists():
            try:
                outcome.energy = json.loads(energy_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                outcome.energy = None
        outcome.lease = read_lease(model_dir)
        report.models.append(outcome)

    report.pages = max((m.attempted for m in report.models), default=0)
    if stamps:
        report.started_at = min(stamps).isoformat(timespec="seconds")
        report.elapsed_s = (max(stamps) - min(stamps)).total_seconds()
    return report


def _read_result(json_path: Path) -> Optional[dict]:
    """One result file, or None when it is missing, unparsable or another shape."""
    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if data.get("schema") != SCHEMA or not isinstance(data.get("text"), str):
        return None
    return data


def _parse_stamp(value) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


#: How many flagged keys a report section spells out. The lists behind them are
#: complete — the cap used to be on the collection, which made the report the
#: only record and quietly lost the twenty-first page (#616). `report.json`
#: carries all of them, and `--keys-out` writes them as a selection.
KEYS_SHOWN = 20


def _flagged_lines(keys: list[str], total: int) -> list[str]:
    """The indented key list under a section heading, capped for reading."""
    out = [f"  - {key}" for key in keys[:KEYS_SHOWN]]
    if total > KEYS_SHOWN:
        out.append(f"  - … {total - KEYS_SHOWN} more "
                   "(all of them in `report.json`, or `--keys-out`)")
    return out


def _repetitive_section(report: BatchReport) -> list[str]:
    """The pages the model padded — the other way a reading fails silently.

    `empty` at least leaves a number at zero. A looped page comes back as an
    ordinary success carrying thousands of characters, so it inflates every
    average rather than lowering one, and the report that reads best is the run
    that failed worst. Measured 2026-10-01: one such page carried 8 824
    characters against a corpus mean of 1 183.
    """
    hit = [m for m in report.models if m.repetitive]
    if not hit:
        return []
    out = ["", "## Pages the model padded", ""]
    for m in hit:
        share = 100.0 * m.repetitive / m.done if m.done else 0.0
        out.append(f"- `{m.model}`: {m.repetitive} of {m.done} page(s) "
                   f"({share:.0f}%)")
        out += _flagged_lines(m.repetitive_keys, m.repetitive)
    out += ["",
            "A run of one character twenty long or half the lines repeating is not "
            "a reading of a page. **These carry text, so every average over them "
            "is wrong** — characters per page most of all. They are described, not "
            "removed: whether the page itself is a table, a ruled form or a scan "
            "the model could not hold on to is settled by looking at it."]
    return out


def _deliberation_section(report: BatchReport) -> list[str]:
    """The pages where the reading argues with itself (#619).

    The third silent failure, and the one that was hiding behind another column.
    On 2026-10-11 three of the four pages `gemini-300-strict` reported as
    `cut off` held no transcription at all — the model spelling letters out and
    talking itself through them ("LOOK AT WORD 3", "THAT'S A 'V'!") until the
    token ceiling stopped it. Nothing else moved: not `empty`, not `repetitive`
    (every line different, no character runs), not `short` (816–928 characters).

    Which makes the `cut off` advice wrong for exactly these pages. A longer
    ceiling buys more arguing; what they need is another prompt or another
    thinking level. And a page that argues for four hundred characters and then
    stops cleanly never reaches a ceiling at all, so without this column it is
    simply part of the corpus.
    """
    hit = [m for m in report.models if m.deliberated]
    if not hit:
        return []
    out = ["", "## Readings that argue with themselves", ""]
    for m in hit:
        share = 100.0 * m.deliberated / m.done if m.done else 0.0
        out.append(f"- `{m.model}`: {m.deliberated} of {m.done} page(s) "
                   f"({share:.0f}%)")
        out += _flagged_lines(m.deliberation_keys, m.deliberated)
    out += [
        "",
        "These carry the model's own deliberation where the transcription "
        "should be — English, second-person, about the page rather than from "
        "it. **Published as a transcription this is attributed invention**, and "
        "no other column in this report moves when it happens. Raising the "
        "token ceiling is the wrong response: it buys more arguing. Re-read "
        "these pages under a prompt that gives the model somewhere to put a "
        "page it cannot read, or at another thinking level.",
    ]
    return out


def _empty_section(report: BatchReport) -> list[str]:
    """The "empty" column, spelled out — the quietest way this pipeline fails.

    A page that comes back with no text at all is a success on every signal the
    runner has: HTTP 200, no exception, a ``.txt`` and a ``.json`` on disk, and
    ``is_complete`` will skip it for ever after. Nothing in the other columns
    moves. Measured on a 25-page sample of the Lassberg share on 2026-09-16:
    **three pages**, 12%, which over the whole corpus is several hundred.

    Causes, and they want opposite responses. A blank verso or an envelope flap
    *should* be empty, and the count is then a property of the corpus worth
    knowing before anyone extrapolates a cost per page. A written page that comes
    back empty is a defect, invisible in every other number here — and which
    defect depends on the route. Through the gateway it means the segmenter found
    no lines on the page. Through an external reader there is no segmenter: the
    model was asked for the page and answered with nothing, which a prompt
    forbidding guesses makes *more* likely rather than less. Measured 2026-10-10
    on 300 pages read by `gemini-3.8-flash` with the strict prompt: 28 empty,
    and 21 of those were pages the same model had read with text under the
    original prompt (#616).
    """
    hit = [m for m in report.models if m.empty]
    if not hit:
        return []
    out = ["", "## Pages that came back empty", ""]
    for m in hit:
        share = 100.0 * m.empty / m.done if m.done else 0.0
        out.append(f"- `{m.model}`: {m.empty} of {m.done} page(s) ({share:.0f}%)")
        out += _flagged_lines(m.empty_keys, m.empty)
    out += [
        "",
        "These are successes by every signal this runner has: a 200, no error, "
        "both files on disk, and `is_complete` will skip them on every later run. "
        "**Look at the images before reading anything into the number.** A blank "
        "verso or an envelope flap is genuinely empty, and knowing how many the "
        "corpus holds is worth having before extrapolating a cost per page. A "
        "*written* page that comes back empty is a defect no other column here "
        "would ever show — the segmenter found no lines on it (gateway), or the "
        "model answered the page with nothing at all (external reader). The "
        "second is a reading the prompt refused, not a page the model could not "
        "fetch: compare the same pages under another prompt before concluding "
        "anything about the corpus.",
    ]
    return out


def _truncation_section(report: BatchReport) -> list[str]:
    """The "cut off" column, spelled out — because it is the one number here that
    means the corpus is wrong rather than merely expensive.

    A truncated reading is not a failure: the request succeeded, the text is real,
    there is just less of it than the page has. It ends mid-sentence and reads
    exactly like a model that gave up — so without this note, the natural response
    is to blame the model and try another one, when the fix is a larger ceiling.

    The pages are named as well as counted (#616). The count says the corpus is
    short; only the keys say where, and the runner's warning names the image file
    rather than the key a selection is made of.
    """
    hit = [m for m in report.models if m.truncated]
    if not hit:
        return []
    out = ["", "## Readings that were cut off", ""]
    for m in hit:
        out.append(f"- `{m.model}`: {m.truncated} of {m.done} page(s)")
        out += _flagged_lines(m.truncated_keys, m.truncated)
    out += [
        "",
        "These pages hit the model's token ceiling and stop mid-text. The request "
        "succeeded and the text is real — there is just less of it than the page "
        "has, and it reads like a model that gave up rather than one that was "
        "interrupted. Raise the ceiling — `ATR_VLLM_MAX_NEW_TOKENS` on the "
        "gateway, `GEMINI_MAX_TOKENS` for an external reader — delete the "
        "affected results and re-run: the batch re-reads only what is missing. "
        "A reasoning model spends the same ceiling on thinking before it writes "
        "a character, so lowering the thinking level buys page as surely as "
        "raising the ceiling does (#611) — check the thinking level before "
        "buying tokens.",
    ]
    return out


#: A readings appendix is for a run a person is about to read — a smoke run, a
#: sample, the ten pages someone is deciding a model on. Past this many pages per
#: model the file stops being a document and becomes a dump, so the appendix
#: names the directory instead.
READINGS_MAX_PAGES = 25

#: And a ceiling on the whole appendix, because pages differ. Kept well under the
#: 40 000 characters `mcp_atr` hands back for a report, so what a remote caller
#: receives is the whole file rather than a slice of one.
READINGS_BUDGET_CHARS = 30_000


def _readings_section(report: BatchReport) -> list[str]:
    """The transcriptions themselves, for a run small enough to read.

    The report has always said "comparing the readings is the point" and then
    shown every column except the readings. This is that appendix.

    Read from **disk**, not from this invocation's outcomes, so a run resumed one
    model at a time still shows all of them — and so the pages a run skipped
    because they were already read are in it too.
    """
    out_root = report.out_root
    if not out_root.is_dir():
        return []

    per_model: list[tuple[str, list[Path]]] = []
    for child in sorted(out_root.iterdir()):
        if child.is_dir():
            per_model.append((child.name, sorted(child.glob("*.txt"))))
    per_model = [(name, files) for name, files in per_model if files]
    if not per_model:
        return []

    biggest = max(len(files) for _, files in per_model)
    if biggest > READINGS_MAX_PAGES:
        return [
            "",
            "## Readings",
            "",
            f"{biggest} page(s) per model — too many to put in one file. The "
            f"transcriptions are in `{out_root}`, one `.txt` per page per model.",
        ]

    lines = [
        "",
        "## Readings",
        "",
        "The texts themselves, so the comparison the table refuses to make can be "
        "made by eye. **Read to the end of each one**: a page that hit the token "
        "ceiling comes back as an ordinary success and stops mid-sentence, and it "
        "is marked here where that happened.",
    ]
    budget = READINGS_BUDGET_CHARS
    omitted = 0
    for model, files in per_model:
        lines += ["", f"### `{model}`"]
        for path in files:
            text = path.read_text(encoding="utf-8").strip()
            if len(text) > budget:
                omitted += 1
                continue
            budget -= len(text)
            note = ""
            if _truncated_flag(path):
                note = " — stopped at the token ceiling"
            lines += ["", f"#### {path.stem} ({len(text)} characters{note})", "",
                      "~~~text", text or "(empty)", "~~~"]
    if omitted:
        lines += ["", f"*{omitted} page(s) omitted here for length — all of them "
                      f"are in `{out_root}`.*"]
    return lines


def _truncated_flag(txt_path: Path) -> bool:
    """Whether this page stopped at the token ceiling, per its sibling JSON."""
    try:
        data = json.loads(txt_path.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(data.get("truncated"))


#: How an error line records that the share, not the model, was the problem.
#: ``_recognise_page`` writes ``<key>: source: <Type>: <what the share did>``.
SOURCE_ERROR_MARKER = ": source: "


def is_source_error(entry: str) -> bool:
    """Whether an error line from the manifest is a fetch failure, not a reading."""
    return SOURCE_ERROR_MARKER in entry


def _failure_sections(report: BatchReport) -> list[str]:
    """Failed pages, split by whose problem they are (#456).

    One list of "pages that failed" asked the reader to sort out, line by line,
    which of them meant *fetch it again* and which meant *look at this reading*.
    In the run this comes from, 31 of 48 were the share: a Nextcloud that answered
    four concurrent downloads with 500s and an error page where XML belonged. They
    need a re-run, and it skips everything already on disk. The other 17 were the
    gateway, and re-running them changes nothing.

    A model that was abandoned is left to the Abandoned section above, as before:
    its count is not a list of pages anybody should work through.
    """
    failed = [m for m in report.models if m.failed and not m.aborted]
    if not failed:
        return []

    def block(title: str, blurb: str, pick) -> list[str]:
        rows: list[str] = []
        for m in failed:
            entries = [e for e in m.errors if pick(e)]
            if not entries:
                continue
            rows.append(f"- `{m.model}`: {len(entries)} page(s)")
            rows += [f"  - {e}" for e in entries[:10]]
            if len(entries) > 10:
                rows.append(f"  - … {len(entries) - 10} more (see `manifest.jsonl`)")
        return ["", title, "", blurb, ""] + rows if rows else []

    out = block(
        "## Pages the share could not hand over",
        "_Not the model's doing. Fetch them again — a re-run skips every page "
        "already on disk._",
        is_source_error)
    out += block(
        "## Pages that failed recognition",
        "_The model or the gateway. Re-running them alone changes nothing._",
        lambda e: not is_source_error(e))
    # An error count without a line — a rebuilt report, or more than the twenty
    # kept per model — would otherwise vanish from both lists.
    unlisted = [m for m in failed if not m.errors]
    if unlisted:
        out += ["", "## Pages that failed", ""]
        out += [f"- `{m.model}`: {m.failed} page(s), see `manifest.jsonl`"
                for m in unlisted]
    return out


def _skipped_lines(report: BatchReport) -> list:
    """What the listing saw and did not read, by reason (#476).

    One line, not a table: the number is the point, and the reasons are few. It
    is here at all because the alternative is silence — a PDF derivative skipped
    quietly and a folder of scans lost to a bad filter look the same from
    outside, and the fourteen failures that opened this issue went unnoticed
    precisely because they were charged to a model instead of reported as files.
    """
    if not report.skipped_files:
        return []
    counts = Counter(s.reason for s in report.skipped_files)
    reasons = ", ".join(f"{n} {reason}" for reason, n in sorted(counts.items()))
    return [f"- not pages, skipped: **{len(report.skipped_files)}** ({reasons})"]


def _energy_section(report: BatchReport) -> list[str]:
    """Watt-hours per page and per 1 000 lines, per model (serving-atr-inference#240)."""
    measured = [m for m in report.models if m.energy]
    if not measured:
        return []
    out = ["", "## Energy", "",
           "| model | card | Wh | Wh/page | Wh/1 000 lines | watched | shared |",
           "|---|---:|---:|---:|---:|---:|---|"]
    for m in measured:
        e = m.energy
        if "unmeasured" in e:
            out.append(f"| `{m.model}` | – | – | – | – | – | {e['unmeasured']} |")
            continue
        per_page = "–" if m.wh_per_page is None else f"{m.wh_per_page:.2f}"
        per_lines = "–" if m.wh_per_1000_lines is None else f"{m.wh_per_1000_lines:.1f}"
        watched = "–" if e.get("watched") is None else f"{e['watched']:.0%}"
        if e["shared"]:
            who = [f"`{k}` ×{n}" for k, n in sorted(e["other_calls"].items())]
            if e["foreign_seen"]:
                who.append("a foreign process")
            shared = "yes: " + ", ".join(who)
        else:
            shared = "no"
        out.append(f"| `{m.model}` | {e['card']} | {e['wh']:.1f} | {per_page} | "
                   f"{per_lines} | {watched} | {shared} |")
    out += ["",
            "The whole card's draw while the model ran, idle included, from the "
            "gateway's meter (`GET /gpu/energy`): what the batch cost the machine, "
            "GPU only. Below 100 % watched the figure is a floor. **Shared** means "
            "something else used the card in that window; the energy is then not "
            "this model's alone and is not split. Carbon is computed from these "
            "watt-hours with the factors in training-atr-models' `footprint`, not here."]
    return out


def _span(start: str, end: str) -> str:
    """``2026-11-02 09:14 – 11:52 UTC`` from two ISO stamps; what is missing says so."""
    def parse(stamp: str) -> Optional[datetime]:
        try:
            return datetime.fromisoformat(stamp) if stamp else None
        except ValueError:
            return None
    a, b = parse(start), parse(end)
    if a is None:
        return "?"
    left = a.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M")
    if b is None:
        return f"{left} UTC – (not released)"
    b = b.astimezone(timezone.utc)
    right = b.strftime("%H:%M") if b.date() == a.astimezone(timezone.utc).date() \
        else b.strftime("%Y-%m-%d %H:%M")
    return f"{left} – {right} UTC"


def lease_lines(lease: dict) -> list[str]:
    """One model's lease as report lines: engines, MiB, span, how it ended (#474)."""
    from headroom_lease import OUTCOMES

    freed = lease.get("freed") or []
    engines = ", ".join(f"`{f.get('engine')}` {f['mib']:,} MiB" if isinstance(f.get("mib"), int)
                        else f"`{f.get('engine')}`" for f in freed) or "nothing"
    outcome = lease.get("outcome") or "unconfirmed"
    said = OUTCOMES.get(outcome, outcome)
    restore = lease.get("restore") or {}
    lines = [f"- `{lease.get('model')}` on card {lease.get('card')}: freed {engines} "
             f"({lease.get('freed_mib', 0):,} MiB), "
             f"{_span(lease.get('acquired_at', ''), lease.get('released_at', ''))} "
             f"— lease `{lease.get('lease_id')}`",
             f"  - **{outcome}**: {said}" if outcome != "restored" else f"  - {said}"]
    if outcome == "restoring":
        lines.append(f"  - still down: {', '.join(restore.get('pending') or []) or '?'}"
                     + (f" — {restore['last_error']}" if restore.get("last_error") else ""))
    elif outcome == "unconfirmed" and restore.get("error"):
        lines.append(f"  - release failed: {restore['error']}")
    if lease.get("lost"):
        lines.append(f"  - lost while reading: {lease['lost']}")
    return lines


def _lease_section(report: BatchReport) -> list[str]:
    """What the run took off the card and whether it came back (#474). Absent
    without a lease: an empty section would read as if something had been freed."""
    held = [m.lease for m in report.models if m.lease]
    if not held:
        return []
    out = ["", "## Headroom lease", ""]
    for lease in held:
        out += lease_lines(lease)
    out += ["",
            "Engines the gateway stopped to make room for the model (#473), and the "
            "span they were down. Only **restored** is the gateway's confirmation "
            "that every one runs again; anything else is worth a look at "
            "`GET /headroom` and `systemctl --user status <unit>` on the serving box."]
    return out


def format_report(report: BatchReport) -> str:
    """A Markdown summary of the run — what each model produced and what it cost.

    Not a ranking. Nothing here is a quality measure: with no ground truth,
    characters per page and confidence say how much a model wrote and how sure it
    was while writing it, and a model that hallucinates fluently scores well on
    both. Reading them as a league table is the one way to misuse this file, so it
    says so where the table is.
    """
    lines = [
        f"# ATR batch — {report.run}",
        "",
        f"- pages: **{report.pages}**",
        f"- started: {report.started_at}",
        f"- wall time: {report.elapsed_s / 60:.1f} min",
        *_skipped_lines(report),
        "",
        "| model | read | skipped | failed | empty | looped | arguing | "
        "cut off | chars/page | s/page | wall |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for m in report.models:
        lines.append(
            f"| `{m.model}` | {m.done} | {m.skipped} | {m.failed} | {m.empty} | "
            f"{m.repetitive} | {m.deliberated} | {m.truncated} | "
            f"{m.mean_chars:.0f} | {m.mean_ms / 1000:.1f} | {m.elapsed_s / 60:.1f} min |"
        )
    lines += [
        "",
        "**These columns are not quality.** There is no ground truth in this run, and "
        "characters per page measures how much a model wrote, not how much of it is "
        "right — a model that hallucinates fluently leads this table. Comparing the "
        "readings is the point; the numbers only say what each run cost and whether it "
        "completed. Measuring accuracy needs transcribed lines and `eval/linebench.py`.",
    ]
    if report.rebuilt:
        lines += [
            "",
            "_Rebuilt from the files in this directory, not observed as the run "
            "happened._ **The failed column is not trustworthy here**: a page that "
            "failed wrote nothing, and nothing is what a rebuilt report cannot see. "
            "It counts only results that are present and unreadable. Everything "
            "else — including the empty column, which a resumed run undercounts "
            "and this does not — is read from the results themselves.",
        ]
    lines += _lease_section(report)
    lines += _energy_section(report)
    lines += _truncation_section(report)
    lines += (_empty_section(report) + _repetitive_section(report)
              + _deliberation_section(report))
    aborted = [m for m in report.models if m.aborted]
    if aborted:
        lines += ["", "## Abandoned", ""]
        lines += [f"- `{m.model}` — {m.aborted}" for m in aborted]
    lines += _failure_sections(report)
    lines += _readings_section(report)
    return "\n".join(lines) + "\n"


def write_report(report: BatchReport) -> Path:
    """Write ``report.md`` + ``report.json`` into the run directory."""
    md = report.out_root / "report.md"
    _write_atomic(md, format_report(report))
    _write_atomic(report.out_root / "report.json",
                  json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return md
