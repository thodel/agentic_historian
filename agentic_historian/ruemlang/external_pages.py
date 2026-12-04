"""An external model reads sample pages of a Transkribus volume on its own lines.

The step ``pipeline.py external``. Per document: ``--eval-pages`` corrected
pages (DONE/FINAL) to measure against, and ``--random-pages`` untouched pages
to read and — with ``--upload`` — post back as a new version. Each page goes to
the model with its image **and the automatic recognition already on its
lines**, numbered; the model returns exactly one reading per line, so the
answer fits the lines Transkribus drew and needs no new segmentation.

Three rules that decide whether a number here means anything:

* **No leak on the measured pages.** A DONE page's prompt carries the machine
  recognition a person *started from* (``first_text_version``), never the
  corrected text it is scored against. The report puts that recognition's own
  CER beside the model's, so the gain is visible and not assumed.
* **Only untouched pages are written.** The random pages come from pages whose
  current text is a machine reading nobody edited (or none); before a post the
  page's newest version is checked again, and a page someone worked on in the
  meantime is skipped, never overwritten.
* **What it cost, while it runs.** Tokens per page, a running total and its
  price (``--usd-in``/``--usd-out`` per million tokens); the run stops before a
  page would take it past ``--max-usd``.

Files under ``<out>/doc<id>_p<nnnn>/``: ``image.jpg``, ``machine.xml`` (the
lines and text sent), ``gt.xml`` (DONE pages), ``reading.json`` (the answer, the
tokens, the cost), ``out.xml`` (random pages, the lines rewritten),
``uploaded.json``. ``sample.json`` and ``report.json``/``report.md`` at the top.
Every page resumes by presence.
"""

from __future__ import annotations

import json
import random
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from loguru import logger

import config

CORRECTED = ("DONE", "FINAL")
DEFAULT_PROMPT = "bern_1528_lines_v2.md"
TOOL_NAME = "agentic_historian external"
#: Gemini 4 Carbon (and Argon) from 1.12.2026, 2/10 before: USD per million tokens.
DEFAULT_USD_IN = 4.0
DEFAULT_USD_OUT = 20.0
#: USD per million tokens (in, out) for a model other than Gemini 4 at the
#: December prices above; ``--usd-in``/``--usd-out`` override. Claude's thinking
#: is billed as output, and Claude always thinks.
PRICES = {
    "claude-fable-5-2": (8.0, 40.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
}
LINES_SCHEMA = {
    "type": "object",
    "properties": {"lines": {"type": "array", "items": {"type": "string"}},
                   # v2 prompts: lines that also carry an unnumbered line's text
                   "lines_with_extra_text": {"type": "array", "items": {"type": "integer"}}},
    "required": ["lines"],
}
#: How much of the print goes into a ``{print_passage}`` prompt: the located
#: passage and this many characters either side, at most PRINT_MAX_CHARS.
PRINT_MARGIN_CHARS = 400
PRINT_MAX_CHARS = 6000


# ── which pages ──────────────────────────────────────────────────────────────

#: The rule the random pages are drawn by, recorded in ``sample.json``.
RANDOM_RULE = "machine-only"


def base_version(versions: list[dict]) -> Optional[dict]:
    """The version a random page's prompt is built on: the newest one that is
    not an earlier reading of this step.

    Cyro, 1.12.2026: pages 55–66 already carried a Carbon reading when Fable
    was to read them, and a second model must be given the recognition, not
    the first model's answer. ``versions`` is newest first.
    """
    return next((v for v in versions if not (v.get("toolName") or "").startswith(TOOL_NAME)),
                None)


def machine_only(versions: list[dict]) -> bool:
    """No version with text on the page was saved by a person.

    A recognition run — Transkribus' HTR, PyLaia, this project's own posts —
    leaves its ``toolName`` on the version; a person's save in Transkribus does
    not. The first rule here was "only one version with text", and it took the
    544 pages of A V 1447 that this project's kraken model re-read in October
    (a second machine version) for edited ones: 51 pages were left to draw
    from, the odd ones the re-read had skipped (30.11.2026).
    """
    return all(MACHINE_TOOL.search(v.get("toolName") or "")
               for v in versions if v.get("transcribed_lines"))


#: The tool names a recognition run leaves on a version (as the surveys of
#: 2313234 list them: "TrHtr recognition 2.41.0 …", "PyLaia decoding …",
#: "agentic_historian ruemlang", "agentic_historian external"). A name not
#: matched here counts as a person's: a page is left out rather than written
#: over when it is not certain that only machines touched it.
MACHINE_TOOL = re.compile(r"^(TrHtr|PyLaia|HTR|agentic_historian)\b|recognition|decoding",
                          re.IGNORECASE)


def choose_sample(pages, history: dict[int, list[dict]], *, eval_n: int, random_n: int,
                  seed: int, first_text_version: Callable) -> dict:
    """``{"eval": [...], "random": [...], "eval_pool": n, "random_pool": n}``.

    Eval: DONE/FINAL pages with an earlier machine version to send (the prompt
    never carries the corrected text). Random: not corrected, no version with
    text saved by a person (:func:`machine_only`), with lines to write into —
    the newest machine reading goes into the prompt. Seeded and sorted, so a
    rerun draws the same pages.
    """
    eval_pool, random_pool = [], []
    for p in pages:
        versions = history.get(p.page_nr, [])
        status = str(p.status or "").upper()
        if status in CORRECTED:
            if first_text_version(versions) is not None:
                eval_pool.append(p.page_nr)
        elif machine_only(versions) and (p.nr_lines or 0) > 0:
            random_pool.append(p.page_nr)
    rnd = random.Random(seed)
    ev = sorted(rnd.sample(eval_pool, min(eval_n, len(eval_pool))))
    order = rnd.sample(random_pool, len(random_pool))      # the whole pool, in draw order
    return {"eval": ev, "random": sorted(order[:random_n]), "eval_pool": len(eval_pool),
            "random_pool": len(random_pool), "seed": seed, "rule": RANDOM_RULE,
            "random_order": order}


def redraw_random(old: dict, fresh: dict, already_read: set[int], random_n: int) -> dict:
    """A ``sample.json`` drawn by the first rule, brought to :data:`RANDOM_RULE`.

    The measured pages stay as they were. Random pages already read stay too —
    a reading paid for is not thrown away — and the rest is filled up to
    ``random_n`` in the new rule's draw order (``fresh["random_order"]``).
    """
    if old.get("rule") == RANDOM_RULE:
        return old
    kept = sorted(already_read & set(old.get("random", [])))
    more = [nr for nr in fresh.get("random_order", fresh["random"]) if nr not in kept]
    return {**old, "random": sorted(kept + more[:max(0, random_n - len(kept))]),
            "random_pool": fresh["random_pool"], "rule": RANDOM_RULE,
            "kept_from_first_rule": kept}


# ── the prompt ───────────────────────────────────────────────────────────────

def build_prompt(template: str, machine_lines: list[str], print_passage: str = "",
                 examples: str = "") -> str:
    """The template with ``{n_lines}``, ``{machine_lines}``, ``{print_passage}`` and
    ``{examples}`` filled in — by replacement, not ``str.format``: the template
    holds JSON braces."""
    numbered = "\n".join(f"{i}: {t.strip() if t else ''}" for i, t in enumerate(machine_lines, 1))
    return (template.replace("{n_lines}", str(len(machine_lines)))
                    .replace("{machine_lines}", numbered or "(no recognition on this page)")
                    .replace("{print_passage}",
                             print_passage or "(no matching passage was found in the print)")
                    .replace("{examples}", examples or "(no corrected examples available)"))


#: How many corrected line pairs an ``{examples}`` prompt shows, from how many pages.
EXAMPLE_LINES = 12
EXAMPLE_PAGES = 2


def example_pairs(pages: dict[int, tuple[list[str], list[str]]], exclude: int,
                  n_lines: int = EXAMPLE_LINES, n_pages: int = EXAMPLE_PAGES) -> str:
    """``before → after`` pairs from corrected pages of the same volume (#4, 1.12.2026).

    ``pages`` maps a corrected page to (machine lines, corrected lines). The page
    being read (``exclude``) never lends an example — on a scored page that would
    be the answer. The nearest pages by number come first, and only lines whose
    machine reading and correction line up (same count on the page) and differ:
    those are the lines that show the edition's notation.
    """
    import textdiff

    out: list[str] = []
    near = sorted((nr for nr in pages if nr != exclude), key=lambda nr: (abs(nr - exclude), nr))
    per_page = max(1, n_lines // max(1, n_pages))
    for nr in near[:n_pages]:
        machine, corrected = pages[nr]
        if len(machine) != len(corrected):
            continue
        took = 0
        for a, b in zip(machine, corrected):
            a, b = (a or "").strip(), (b or "").strip()
            if a and b and a != b and textdiff.normalize_convention(a) != "" and took < per_page:
                out.append(f"{a}  →  {b}")
                took += 1
    return "\n".join(out[:n_lines])


def print_passage(reference, machine_lines: list[str]) -> tuple[str, dict]:
    """The print's passage for a page, found from its machine recognition.

    ``textalign.Reference.locate`` (as the Rümlang adjudication used it, 10.2026),
    widened by PRINT_MARGIN_CHARS either side so a page that starts mid-sentence
    in the print still has its beginning, capped at PRINT_MAX_CHARS. Only the
    *machine* text is the key — on a scored page the corrected text never is.
    """
    text = "\n".join(t for t in machine_lines if t)
    found = reference.locate(text) if reference is not None and text.strip() else None
    if found is None or found.weak:
        return "", {"found": False}
    a = max(0, found.start - PRINT_MARGIN_CHARS)
    b = min(len(reference.text), found.end + PRINT_MARGIN_CHARS, a + PRINT_MAX_CHARS)
    return reference.text[a:b].strip(), {"found": True, "score": round(found.score, 3),
                                         "pages": list(found.pages or ()), "chars": b - a}


def extra_text_lines(content: str, n: int) -> list[int]:
    """The v2 answer's ``lines_with_extra_text``, valid numbers only, sorted."""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", (content or "").strip())
    try:
        got = json.loads(text).get("lines_with_extra_text") or []
    except (ValueError, AttributeError):
        return []
    return sorted({int(x) for x in got if isinstance(x, int) and 1 <= x <= n})


#: Characters a model writes against the edition's conventions, and what the
#: edition writes instead. 4.12.2026: Gemini 4 Carbon wrote "ů" for a small o
#: above u in 31 lines of 14 Cyro pages although the prompt forbids it; the
#: corrected text (36 pages, A V 1443-1447) has "uͦ" 111 times and "ů" never.
CONVENTION_FIXES = {"\u016f": "u\u0366", "\u016e": "U\u0366"}


def follow_conventions(line: str) -> str:
    """``line`` with the characters of ``CONVENTION_FIXES`` replaced."""
    for bad, good in CONVENTION_FIXES.items():
        line = line.replace(bad, good)
    return line


def parse_lines_answer(content: str, n: int) -> tuple[Optional[list[str]], str]:
    """``(lines, problem)``: the model's lines when it gave exactly ``n``."""
    text = (content or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        data = json.loads(text)
    except ValueError:
        return None, "not JSON"
    lines = data.get("lines") if isinstance(data, dict) else None
    if not isinstance(lines, list) or not all(isinstance(x, str) for x in lines):
        return None, "no list of strings under 'lines'"
    if len(lines) != n:
        return lines, f"{len(lines)} line(s) for {n}"
    return lines, ""


# ── what it costs ────────────────────────────────────────────────────────────

@dataclass
class Spend:
    usd_in: float = DEFAULT_USD_IN
    usd_out: float = DEFAULT_USD_OUT
    max_usd: Optional[float] = None
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def cost(self, prompt: int, completion: int) -> float:
        return prompt * self.usd_in / 1e6 + completion * self.usd_out / 1e6

    @property
    def usd(self) -> float:
        return self.cost(self.prompt_tokens, self.completion_tokens)

    def add(self, prompt: int, completion: int) -> None:
        with self._lock:
            self.calls += 1
            self.prompt_tokens += prompt
            self.completion_tokens += completion

    def room_for(self, per_page: float) -> bool:
        """Whether one more page, at the mean cost so far, stays within the cap."""
        return self.max_usd is None or self.usd + per_page <= self.max_usd

    def per_page(self) -> float:
        return self.usd / self.calls if self.calls else 0.0

    def line(self) -> str:
        return (f"{self.calls} page(s), {self.prompt_tokens:,} + {self.completion_tokens:,} "
                f"tokens, {self.usd:.3f} USD ({self.per_page():.4f}/page)"
                + (f", cap {self.max_usd:.2f}" if self.max_usd is not None else ""))


# ── one call ─────────────────────────────────────────────────────────────────

def prices(model: str, usd_in: Optional[float], usd_out: Optional[float]) -> tuple[float, float]:
    """What a million tokens in and out cost for ``model``, unless given."""
    d_in, d_out = PRICES.get(model, (DEFAULT_USD_IN, DEFAULT_USD_OUT))
    return (d_in if usd_in is None else usd_in), (d_out if usd_out is None else usd_out)


#: The lines schema as Anthropic's structured outputs take it: every object
#: closed. Gemini's strict mode takes the same schema without it.
CLAUDE_LINES_SCHEMA = {**LINES_SCHEMA, "additionalProperties": False}


def read_page_claude(client, model: str, image: Path, prompt: str, *, max_tokens: int,
                     reasoning: str) -> dict:
    """One page at Anthropic's API (``claude-…``), JSON lines out.

    The same record as :func:`read_page`. Thinking cannot be switched off on
    these models; ``reasoning`` becomes the effort. Streamed, so a high
    ceiling does not run into the SDK's limit for non-streaming requests; the
    SDK retries 429, 5xx and lost connections (the client's ``max_retries``).
    No server-side fallback on a refusal: a page read by another model under
    this one's name would falsify the comparison — it comes back empty with
    ``finish_reason`` ``refusal`` and is recorded as a problem.
    """
    import external_atr

    data, media = external_atr._image_b64(Path(image))
    output_config: dict = {"format": {"type": "json_schema", "schema": CLAUDE_LINES_SCHEMA}}
    if reasoning:
        output_config["effort"] = reasoning
    started = time.monotonic()
    with client.messages.stream(
            model=model, max_tokens=max_tokens, output_config=output_config,
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": media, "data": data}},
                {"type": "text", "text": prompt}]}]) as stream:
        answer = stream.get_final_message()
    usage = answer.usage
    stop = str(answer.stop_reason or "")
    return {"content": "".join(b.text for b in answer.content if getattr(b, "type", "") == "text"),
            # Gemini's word for a natural end, so the run's check stays one rule
            "finish_reason": "stop" if stop in ("end_turn", "stop_sequence") else stop,
            "prompt_tokens": int(getattr(usage, "input_tokens", 0) or 0),
            "completion_tokens": int(getattr(usage, "output_tokens", 0) or 0),
            "timing_ms": int((time.monotonic() - started) * 1000),
            "served_by": str(getattr(answer, "model", "") or model)}


def read_page(client, model: str, image: Path, prompt: str, *, max_tokens: int,
              reasoning: str, retries: int = 3) -> dict:
    """One page through an OpenAI-compatible chat API, JSON lines out
    (``claude-…`` ids: :func:`read_page_claude`)."""
    import external_atr

    if external_atr.is_claude(model):
        return read_page_claude(client, model, image, prompt, max_tokens=max_tokens,
                                reasoning=reasoning)
    from openai import APIConnectionError, APIStatusError, RateLimitError

    body = {
        "model": model, "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": external_atr._image_url(image)}},
        ]}],
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "lines", "strict": True, "schema": LINES_SCHEMA}},
    }
    if reasoning:
        body["reasoning_effort"] = reasoning
    started = time.monotonic()
    last: Optional[Exception] = None
    for attempt in range(1, retries + 1):
        try:
            answer = client.chat.completions.create(**body)
            break
        except (RateLimitError, APIConnectionError) as exc:
            last = exc
        except APIStatusError as exc:
            if exc.status_code < 500:
                raise
            last = exc
        if attempt < retries:
            time.sleep(10 * 2 ** (attempt - 1))
    else:
        raise RuntimeError(f"no answer after {retries} attempt(s): {last}")
    choice = answer.choices[0]
    usage = getattr(answer, "usage", None)
    return {"content": choice.message.content or "",
            "finish_reason": choice.finish_reason or "",
            "prompt_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
            "completion_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
            "timing_ms": int((time.monotonic() - started) * 1000)}


# ── scoring ──────────────────────────────────────────────────────────────────

def cer(ref: str, hyp: str) -> Optional[float]:
    from rapidfuzz.distance import Levenshtein

    ref = re.sub(r"\s+", " ", ref or "").strip()
    hyp = re.sub(r"\s+", " ", hyp or "").strip()
    if not ref:
        return None
    return Levenshtein.distance(ref, hyp) / len(ref)


def score_page(gt_lines: list[str], machine_lines: list[str], model_lines: list[str]) -> dict:
    """Page CER of the model and of the recognition it started from, against the
    corrected text — as written and convention-normalised (#757)."""
    import textdiff

    gt, ma, mo = ("\n".join(x) for x in (gt_lines, machine_lines, model_lines))
    norm = textdiff.normalize_convention
    return {"gt_chars": len(re.sub(r"\s+", " ", gt).strip()),
            "cer_model": cer(gt, mo), "cer_machine": cer(gt, ma),
            "cer_model_norm": cer(norm(gt), norm(mo)),
            "cer_machine_norm": cer(norm(gt), norm(ma))}


def summarise(pages: list[dict]) -> dict:
    """Character-weighted CER over the scored pages."""
    def weighted(key):
        rows = [p for p in pages if p.get(key) is not None and p.get("gt_chars")]
        if not rows:
            return None
        return round(sum(p[key] * p["gt_chars"] for p in rows) / sum(p["gt_chars"] for p in rows), 4)
    return {"pages": len(pages), **{k: weighted(k) for k in
            ("cer_model", "cer_machine", "cer_model_norm", "cer_machine_norm")}}


def format_report(doc: dict, sample: dict, rows: list[dict], spend: Spend, uploads: dict) -> str:
    s = summarise([r for r in rows if r.get("kind") == "eval" and "cer_model" in r])
    pct = lambda v: "–" if v is None else f"{100 * v:.1f} %"           # noqa: E731
    lines = [f"# {doc.get('title') or doc.get('doc')} — external reading on the page's lines",
             "", f"- Model `{doc.get('model')}`, prompt `{doc.get('prompt')}`, reasoning "
             f"`{doc.get('reasoning') or 'default'}`",
             f"- Sample (seed {sample['seed']}): {len(sample['eval'])} of {sample['eval_pool']} "
             f"corrected pages, {len(sample['random'])} of {sample['random_pool']} untouched pages"
             f" (rule: {sample.get('rule', 'single-text-version')})",
             f"- Spend: {spend.line()}", "",
             "## Against the corrected text (DONE/FINAL)", "",
             "| | the model | the recognition it was given |", "|---|---:|---:|",
             f"| CER | {pct(s['cer_model'])} | {pct(s['cer_machine'])} |",
             f"| CER, notation-normalised | {pct(s['cer_model_norm'])} | {pct(s['cer_machine_norm'])} |",
             "", f"Character-weighted over {s['pages']} page(s).", "",
             "| page | kind | lines | CER model | CER machine | tokens | USD | note |",
             "|---:|---|---:|---:|---:|---:|---:|---|"]
    for r in sorted(rows, key=lambda r: r["page"]):
        lines.append(f"| {r['page']} | {r['kind']} | {r.get('lines', '–')} | "
                     f"{pct(r.get('cer_model'))} | {pct(r.get('cer_machine'))} | "
                     f"{r.get('prompt_tokens', 0)}+{r.get('completion_tokens', 0)} | "
                     f"{r.get('usd', 0):.4f} | "
                     + "; ".join(x for x in (
                         r.get("problem"),
                         f"‖ in line(s) {', '.join(map(str, r['extra_text_lines']))}"
                         if r.get("extra_text_lines") else "",
                         "print not found" if r.get("print_found") is False else "",
                         uploads.get(r["page"], "")) if x) + " |")
    return "\n".join(lines) + "\n"


# ── the run ──────────────────────────────────────────────────────────────────

def _page_dir(root: Path, docid: int, nr: int) -> Path:
    d = root / f"doc{docid}_p{nr:04d}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _save(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _texts(xml: str) -> list[str]:
    from ruemlang import pagexml
    return [ln["text"] for ln in pagexml.parse_lines(xml)]


def run(args) -> int:
    """``pipeline.py external``: sample, read, score, build, and post if asked."""
    import external_atr
    from ruemlang import pipeline as pl
    from ruemlang import transkribus_pages as tp

    root = Path(args.out)
    root.mkdir(parents=True, exist_ok=True)
    colid, docid = int(args.collection), int(args.doc)
    model = args.external_model
    if not model or "," in model:
        raise SystemExit("external: one --external-model")
    prompt_name = args.external_prompt or DEFAULT_PROMPT
    template, digest = external_atr.load_prompt(prompt_name)
    reasoning = (config.GEMINI_REASONING if args.external_reasoning is None
                 else args.external_reasoning).strip()
    usd_in, usd_out = prices(model, args.usd_in, args.usd_out)
    spend = Spend(usd_in=usd_in, usd_out=usd_out, max_usd=args.max_usd)
    claude = external_atr.is_claude(model)
    if claude and reasoning and reasoning not in external_atr.CLAUDE_EFFORT:
        raise SystemExit(f"external: reasoning {reasoning!r} is no effort for {model} "
                         f"(one of {', '.join(external_atr.CLAUDE_EFFORT)})")
    reference = None
    if "{print_passage}" in template:
        from ruemlang import textalign
        ref_file = Path(args.print_reference) if args.print_reference else pl.DEFAULT_REFERENCE
        reference = textalign.Reference(ref_file.read_text(encoding="utf-8"))
        print(f"print: {ref_file.name} ({len(reference.text):,} chars) — the located passage "
              f"goes into every prompt")

    if args.offline:
        # Transkribus offline (3.12.2026): read the page folders already in the
        # run (``handoff --pull``), each with page.json, an image and the
        # machine.xml whose lines are read. Nothing is fetched, nothing posted.
        if args.upload:
            raise SystemExit("external --offline posts nothing: upload when Transkribus is back")
        ts, history = None, {}
        pages = offline_pages(root, docid)
        by_nr = {p.page_nr: p for p in pages}
        title = pages[0].doc_title if pages else ""
        wanted = pl._page_selection(args.pages)
        ready = sorted(p.page_nr for p in pages if wanted is None or p.page_nr in wanted)
        sample = {"eval": [], "random": ready, "eval_pool": 0, "random_pool": len(ready),
                  "seed": args.seed, "rule": "offline, page folders in the run",
                  "doc": docid, "title": title}
    else:
        ts = pl._login()
        pages = tp.pages_of_document(ts, colid, docid)
        by_nr = {p.page_nr: p for p in pages}
        title = pages[0].doc_title if pages else ""
    if not title.startswith(args.title_prefix):
        raise SystemExit(f"doc {docid} {title!r} does not start with {args.title_prefix!r} — "
                         "the prints and the validation sets are not read here")
    sample_path = root / "sample.json"
    if not args.offline:
        history = tp.transcript_history(ts, colid, docid)
        sample = _online_sample(args, root, docid, title, pages, history, sample_path, pl, tp)
    _save(sample_path, sample)
    print(f"doc {docid} {title!r}: eval {len(sample['eval'])} of {sample['eval_pool']}, "
          f"random {len(sample['random'])} of {sample['random_pool']} (seed {sample['seed']})")
    return _read_and_build(args, root, colid, docid, model, prompt_name, template, digest,
                           reasoning, spend, reference, ts, pages, by_nr, title, history,
                           sample, claude)


#: A reading with the wrong number of lines is kept but never built into a page.
WRONG_COUNT = re.compile(r"^\d+ line\(s\) for \d+$")


def empty_answer(d: Path) -> bool:
    """The page's reading is unusable and worth one more ask: it came back with
    no text at all (not a short page), or with a line count that is not the
    page's (4.12.2026, Cyro 349 and 515: 28 lines for 29)."""
    try:
        r = json.loads((d / "reading.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if WRONG_COUNT.match(str(r.get("problem") or "")):
        return True
    return not r.get("lines") and not r.get("completion_tokens")


def offline_pages(root: Path, docid: int) -> list:
    """PageInfo for every page folder of ``docid`` in the run that has page.json,
    an image and machine.xml."""
    from ruemlang import transkribus_pages as tp

    out = []
    for d in sorted(root.glob(f"doc{docid}_p*")):
        pj = d / "page.json"
        if not pj.exists() or not (d / "machine.xml").exists():
            continue
        if not any((d / f).exists() for f in ("image.orig", "image_gateway.jpg")):
            continue
        out.append(tp.PageInfo.from_dict(json.loads(pj.read_text(encoding="utf-8"))))
    return out


def _online_sample(args, root, docid, title, pages, history, sample_path, pl, tp) -> dict:
    fresh = choose_sample(pages, history, eval_n=args.eval_pages, random_n=args.random_pages,
                          seed=args.seed, first_text_version=tp.first_text_version)
    fresh.update({"doc": docid, "title": title})
    if sample_path.exists():
        old = json.loads(sample_path.read_text(encoding="utf-8"))
        read = {nr for nr in old.get("random", [])
                if (_page_dir(root, docid, nr) / "reading.json").exists()}
        sample = redraw_random(old, fresh, read, args.random_pages)
    else:
        sample = fresh
    sample.pop("random_order", None)
    if args.pages:
        # Named pages (Cyro, 1.12.2026: the first 50 empty ones, segmented first):
        # read exactly these, no measured pages, under the same rule as a draw.
        wanted = pl._page_selection(args.pages) or set()
        ok = {p.page_nr for p in pages
              if str(p.status or "").upper() not in CORRECTED and (p.nr_lines or 0) > 0
              and machine_only(history.get(p.page_nr, []))}
        left = sorted(wanted - ok)
        if left:
            print(f"--pages: left out (corrected, no lines, or a person's version): {left}")
        sample = {**sample, "eval": [], "random": sorted(wanted & ok),
                  "random_pool": len(wanted), "rule": f"{RANDOM_RULE}, named pages"}
    return sample


def _read_and_build(args, root, colid, docid, model, prompt_name, template, digest, reasoning,
                    spend, reference, ts, pages, by_nr, title, history, sample, claude) -> int:
    from concurrent.futures import ThreadPoolExecutor, as_completed

    from openai import OpenAI

    import external_atr
    from ruemlang import pagexml
    from ruemlang import pipeline as pl
    from ruemlang import transkribus_pages as tp


    pf = external_atr.preflight(model)
    print(pf.line)
    if pf.refused:
        return 2
    if claude:
        import anthropic

        client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY, max_retries=2,
                                     timeout=config.ANTHROPIC_TIMEOUT_S)
    else:
        client = OpenAI(base_url=config.GEMINI_BASE_URL, api_key=config.GEMINI_API_KEY,
                        timeout=config.GEMINI_TIMEOUT_S)
    # Pages already read count towards the spend, so a resumed run keeps its cap.
    for kind in ("eval", "random"):
        for nr in sample[kind]:
            done = _page_dir(root, docid, nr) / "reading.json"
            if done.exists():
                a = json.loads(done.read_text(encoding="utf-8"))
                spend.add(a.get("prompt_tokens", 0), a.get("completion_tokens", 0))

    def fetch_texts(kind: str, nr: int) -> bool:
        p, d = by_nr[nr], _page_dir(root, docid, nr)
        if args.offline:
            return (d / "machine.xml").exists()
        versions = history.get(nr, [])
        src = tp.first_text_version(versions) if kind == "eval" else base_version(versions)
        if not src or not src.get("url"):
            return False
        if not (d / "machine.xml").exists():
            r = ts.get(src["url"])
            if r.status_code != 200:
                logger.warning(f"[external] p{nr}: version {src.get('tsId')}: HTTP {r.status_code}")
                return False
            (d / "machine.xml").write_text(r.text, encoding="utf-8")
            _save(d / "machine.json", src)
        if kind == "eval" and not (d / "gt.xml").exists():
            r = ts.get(p.xml_url)
            if r.status_code != 200:
                return False
            (d / "gt.xml").write_text(r.text, encoding="utf-8")
        return True

    examples_from: dict[int, tuple[list[str], list[str]]] = {}
    if "{examples}" in template:
        for nr in sample["eval"]:
            d = _page_dir(root, docid, nr)
            if fetch_texts("eval", nr) and (d / "gt.xml").exists():
                examples_from[nr] = (_texts((d / "machine.xml").read_text(encoding="utf-8")),
                                     _texts((d / "gt.xml").read_text(encoding="utf-8")))
        print(f"examples: corrected line pairs from {len(examples_from)} page(s), never the page read")

    def prepare(kind: str, nr: int) -> Optional[tuple]:
        p, d = by_nr[nr], _page_dir(root, docid, nr)
        if (d / "reading.json").exists():
            if not (args.retry_empty and empty_answer(d)):
                return None
            # 4.12.2026: Gemini answered 8 of 72 Cyro pages with nothing at
            # all (0 output tokens, "not JSON"); a second ask is cheap. The
            # failed record is kept beside it; two failures and it stays.
            failed = d / "reading.failed.json"
            if failed.exists():
                return None
            (d / "reading.json").replace(failed)
        if not fetch_texts(kind, nr):
            return None
        img = d / "image.orig"
        if not img.exists() and args.offline:
            img = d / "image_gateway.jpg"
        elif not img.exists():
            tp.download_image(ts, p, img)
        send, _ = pl._prepare_image(img, d)
        return kind, nr, d, send, _texts((d / "machine.xml").read_text(encoding="utf-8"))

    def work(job) -> dict:
        kind, nr, d, send, machine = job
        if not machine:
            return {"page": nr, "kind": kind, "problem": "no lines on the page"}
        passage, where = print_passage(reference, machine) if reference is not None else ("", {})
        examples = example_pairs(examples_from, exclude=nr) if examples_from else ""
        prompt = build_prompt(template, machine, passage, examples)
        try:
            a = read_page(client, model, send, prompt, max_tokens=args.max_tokens,
                          reasoning=reasoning)
        except Exception as exc:                        # noqa: BLE001 — recorded, not fatal
            return {"page": nr, "kind": kind, "problem": f"{type(exc).__name__}: {exc}"[:200]}
        lines, problem = parse_lines_answer(a["content"], len(machine))
        retried = False
        if lines is not None and problem and len(lines) != len(machine):
            # One more ask with the count it missed: on 30.11.2026 three of 36
            # scored pages came back a line short or long, and such a page
            # cannot be written into its lines.
            again = prompt + (f"\n\nYour previous answer had {len(lines)} lines. The page "
                              f"has exactly {len(machine)} numbered lines; answer again with "
                              f"exactly {len(machine)} strings.")
            try:
                b = read_page(client, model, send, again, max_tokens=args.max_tokens,
                              reasoning=reasoning)
                a = {**b, "prompt_tokens": a["prompt_tokens"] + b["prompt_tokens"],
                     "completion_tokens": a["completion_tokens"] + b["completion_tokens"],
                     "timing_ms": a["timing_ms"] + b["timing_ms"]}
                lines, problem = parse_lines_answer(b["content"], len(machine))
                retried = True
            except Exception as exc:                    # noqa: BLE001 — keep the first answer
                logger.warning(f"[external] p{nr}: the second ask failed: {exc}")
        if a["finish_reason"] not in ("stop", ""):
            problem = problem or f"finish {a['finish_reason']}"
        spend.add(a["prompt_tokens"], a["completion_tokens"])
        usd = spend.cost(a["prompt_tokens"], a["completion_tokens"])
        _save(d / "reading.json", {**a, "model": model, "prompt": prompt_name, "digest": digest,
                                 "reasoning": reasoning, "lines": lines, "problem": problem,
                                 "n_lines": len(machine), "usd": usd, "retried": retried,
                                 "extra_text_lines": extra_text_lines(a["content"], len(machine)),
                                 "print": where,
                                 # offline pages have no Transkribus version yet
                                 "machine_ts": (json.loads((d / "machine.json").read_text())
                                                .get("tsId") if (d / "machine.json").exists()
                                                else None)})
        logger.info(f"[external] p{nr} {kind}: {a['prompt_tokens']}+{a['completion_tokens']} "
                    f"tokens, {usd:.4f} USD — {problem or 'ok'} | total {spend.line()}")
        return {"page": nr}

    jobs = [("eval", nr) for nr in sample["eval"]] + [("random", nr) for nr in sample["random"]]
    if args.limit:
        jobs = jobs[:args.limit]
    stopped = False
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = []
        for kind, nr in jobs:
            if not spend.room_for(spend.per_page() * len(futures) + spend.per_page()):
                print(f"stopped before p{nr}: the cap of {spend.max_usd} USD would be passed "
                      f"({spend.line()})")
                stopped = True
                break
            job = prepare(kind, nr)
            if job:
                futures.append(pool.submit(work, job))
        for f in as_completed(futures):
            f.result()

    # score and build
    rows, uploads = [], {}
    for kind in ("eval", "random"):
        for nr in sample[kind]:
            d = _page_dir(root, docid, nr)
            if not (d / "reading.json").exists():
                continue
            a = json.loads((d / "reading.json").read_text(encoding="utf-8"))
            row = {"page": nr, "kind": kind, "lines": a.get("n_lines"),
                   "prompt_tokens": a.get("prompt_tokens", 0),
                   "completion_tokens": a.get("completion_tokens", 0),
                   "usd": a.get("usd", 0.0), "problem": a.get("problem", ""),
                   "extra_text_lines": a.get("extra_text_lines") or [],
                   "print_found": (a.get("print") or {}).get("found")}
            lines = [follow_conventions(x) for x in a.get("lines") or []]
            machine = _texts((d / "machine.xml").read_text(encoding="utf-8"))
            if kind == "eval" and (d / "gt.xml").exists():
                row.update(score_page(_texts((d / "gt.xml").read_text(encoding="utf-8")),
                                      machine, lines))
            if kind == "random" and lines and not a.get("problem"):
                xml, changed = pagexml.replace_line_texts(
                    (d / "machine.xml").read_text(encoding="utf-8"), lines)
                (d / "out.xml").write_text(xml, encoding="utf-8")
            rows.append(row)

    if args.upload:
        fresh = tp.transcript_history(ts, colid, docid)
        for nr in sample["random"]:
            d = _page_dir(root, docid, nr)
            if not (d / "out.xml").exists() or (d / "uploaded.json").exists():
                if (d / "uploaded.json").exists():
                    uploads[nr] = "posted"
                continue
            a = json.loads((d / "reading.json").read_text(encoding="utf-8"))
            newest = (fresh.get(nr) or [{}])[0]
            if newest.get("tsId") != a.get("machine_ts"):
                uploads[nr] = f"skipped: version {newest.get('tsId')} is newer than the one read"
                continue
            note = (f"{model} on the page's own lines (prompt {prompt_name}@{digest}, "
                    f"reasoning {reasoning or 'default'}), from version {a.get('machine_ts')}")
            if a.get("extra_text_lines"):
                # Variante 1 (30.11.2026): text of a line the segmentation missed
                # sits in its neighbour after " ‖ " — said where a corrector sees it.
                note = (f"Segmentierung prüfen: Zeile(n) {', '.join(map(str, a['extra_text_lines']))} "
                        f"enthalten nach ‖ den Text einer weiteren Zeile. " + note)
            res = tp.post_pagexml(ts, colid, docid, nr, (d / "out.xml").read_text(encoding="utf-8"),
                                  status="IN_PROGRESS", note=note, parent_ts=a.get("machine_ts"),
                                  tool_name=TOOL_NAME)
            _save(d / "uploaded.json", {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "result": res})
            uploads[nr] = "posted"
    else:
        for nr in sample["random"]:
            if (_page_dir(root, docid, nr) / "out.xml").exists():
                uploads[nr] = "built, not posted (dry run)"

    meta = {"doc": docid, "title": title, "model": model, "prompt": f"{prompt_name}@{digest}",
            "reasoning": reasoning}
    report = format_report(meta, sample, rows, spend, uploads)
    (root / "report.md").write_text(report, encoding="utf-8")
    _save(root / "report.json", {**meta, "sample": sample,
                                 "summary": summarise([r for r in rows if "cer_model" in r]),
                                 "spend": {"pages": spend.calls, "prompt_tokens": spend.prompt_tokens,
                                           "completion_tokens": spend.completion_tokens,
                                           "usd": round(spend.usd, 4),
                                           "usd_in_per_m": spend.usd_in,
                                           "usd_out_per_m": spend.usd_out},
                                 "rows": rows, "uploads": uploads, "stopped_by_cap": stopped})
    try:
        from ruemlang.review_html import write_review
        write_review(root, docid, meta, sample, rows, uploads)
        print(f"review: {root / 'review.html'}")
    except Exception as exc:                            # noqa: BLE001 — the run is done regardless
        logger.warning(f"[external] review.html not written: {type(exc).__name__}: {exc}")
    print(report)
    return 0


def add_parser(sub) -> None:
    e = sub.add_parser("external", help="an external model reads sample pages on their own lines")
    e.add_argument("--out", required=True)
    e.add_argument("--collection", required=True)
    e.add_argument("--doc", required=True)
    e.add_argument("--external-model", required=True)
    e.add_argument("--external-prompt", default=None)
    e.add_argument("--external-reasoning", default=None)
    e.add_argument("--eval-pages", type=int, default=10)
    e.add_argument("--random-pages", type=int, default=40)
    e.add_argument("--seed", type=int, default=1528)
    e.add_argument("--limit", type=int, default=None, help="read only the first N sampled pages")
    e.add_argument("--workers", type=int, default=4)
    e.add_argument("--max-tokens", type=int, default=16384)
    e.add_argument("--usd-in", type=float, default=None,
                   help="USD per million input tokens (default: the model's, see PRICES)")
    e.add_argument("--usd-out", type=float, default=None,
                   help="USD per million output tokens, thinking included")
    e.add_argument("--max-usd", type=float, default=5.0, help="per document")
    e.add_argument("--title-prefix", default="A_V_14")
    e.add_argument("--pages", default=None,
                   help="read exactly these pages (e.g. 16-18,20-66) instead of a sample; "
                        "no measured pages")
    e.add_argument("--print-reference", default=None,
                   help="the print's text for a {print_passage} prompt "
                        "(default: docs/ruemlang/druck1528_transkription.txt)")
    e.add_argument("--retry-empty", action="store_true",
                   help="ask once more for pages whose answer was empty (0 output tokens) "
                        "or had the wrong number of lines")
    e.add_argument("--offline", action="store_true",
                   help="read the page folders already in the run (handoff --pull); "
                        "no Transkribus, nothing posted")
    e.add_argument("--upload", action="store_true",
                   help="post the random pages as new IN_PROGRESS versions")
    e.set_defaults(func=run)
