"""Does this model fit on that card right now — and if not, what is in the way.

The answer existed already, as two JSON blocks a human had to lay side by side:
``/gpu`` says what is on the cards, ``/models`` says what a model needs, and
nothing subtracted one from the other. So the result arrived from the vLLM cold
start — ``GPU 1 has 9742 MB free, qwen3.5-4b-german-xix-v2 needs 15848 MB`` —
rather than before it. ``gateway_models`` tipped both reports out unprocessed;
that the wrong card once stood in there went unnoticed for months (#452).

This module does the subtraction. It is V1 of the VRAM-headroom epic (#470) and
the precondition for the runner preflight (V2, #472) and the headroom lease (V4,
#473). It reads the probes that are already taken, adds no endpoint, and has no
side effects: nothing here starts, stops or evicts anything.

## The two numbers, and why they are not one

**What a model needs** is not its ``vram_mb``. The serving gateway refuses a
launch below ``ceil(vram_mb x 1.15) + 2048`` — 1.15 for the KV cache that
``vram_mb`` does not cover, 2048 MiB left to the card — and that threshold, not
the bare weight figure, is what a preflight has to compare against. For
``qwen3.5-4b-german-xix-v2`` with ``vram_mb: 12000`` it comes to exactly the
15848 MiB the failed launch of 2026-09-21 named.

Those constants are **mirrored** from ``serving-atr-inference``'s
``manager.MIN_HEADROOM`` and ``RESERVE_MB``, because this repo cannot import that
one. A mirror goes stale: with serving-atr-inference#294 a model with a
``vram_measured`` block is refused below its *measured* need where that is the
larger number (15203 + 2048 MiB for ``qwen3vl-medieval-german-v3``, not 13800 +
2048), and that depends on the context length, the venv and the card — nothing to
restate here. So a caller that is about to act on the answer hands
:func:`gpu_headroom` an ``ask_need``, and the gateway states its own threshold
(``POST /headroom`` with ``dry_run``, :func:`headroom_lease.need_reader`).
:func:`needed_mib` is the fallback for a gateway that cannot be asked, and
``Headroom.need_source`` says which of the two a number is.

**What is in the way** is not one number either. Memory on the card belongs to
somebody, and only some of those somebodies may ever be asked to give it back:

- ``ours`` — processes in a unit starting with ``atr-`` (the gateway and its
  vLLM children, party, trocr, kraken). The only rows V4 may ever clear.
- ``theirs`` — everything else, with the service and the user that owns it. On
  idhefix card 0 that is four ``gunicorn`` workers of the user ``change``
  holding 10 392 MiB between them, untouched for 41 days. They belong in the
  report and are never an option, and a report that summed them with ours would
  invite exactly the mistake V4 must not make.

## Unknown is not the same as fitting

A model with no ``vram_mb``, or with no ``gpu_affinity`` to say which card it
lands on, or a probe that failed, gives ``fits=None``. Not ``True``. A default of
``True`` would be the precise failure this module exists to prevent: a preflight
that waves through the launch it was built to catch.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field

__all__ = ["Headroom", "Occupant", "gpu_headroom", "headroom_report", "needed_mib"]

#: Mirrored from serving-atr-inference ``manager.MIN_HEADROOM``. Below this vLLM
#: either refuses outright or serves a context too short to hold a page.
MIN_HEADROOM = 1.15

#: Mirrored from serving-atr-inference ``manager.RESERVE_MB``. Left to the card
#: on top of the model's share: the process's own CUDA context, fragmentation,
#: and whatever the small engine services grow into while this one is resident.
RESERVE_MB = 2048

#: Unit-name prefix that marks a process as ours. Same rule the gateway applies
#: when it sets ``own_service`` on a row; recomputed here rather than trusted,
#: so a payload from an older gateway without that field still splits correctly.
OWN_UNIT_PREFIXES = ("atr-",)


def needed_mib(vram_mb: int) -> int:
    """The gateway's refusal threshold for a model nobody has measured.

    One function, because it is the single place where this repo restates an
    arithmetic that lives in another one. ``12000 -> 15848``, which is the number
    the cold start of 2026-09-21 printed. For a model with a ``vram_measured``
    block the gateway may ask for more (serving-atr-inference#294), so this is
    the fallback, and the gateway's own figure goes before it.
    """
    return math.ceil(vram_mb * MIN_HEADROOM) + RESERVE_MB


@dataclass(frozen=True)
class Occupant:
    """One process holding memory on the card, and enough to judge it by."""

    pid: int
    used_mib: int
    service: str | None = None
    user: str | None = None
    age_s: float | None = None
    #: No ``/proc`` entry: the process is gone and its memory is not. The row
    #: worth waking somebody for, and the one case where "ours" and "reclaimable"
    #: come apart — no eviction frees it, only a kill.
    orphaned: bool = False

    @property
    def label(self) -> str:
        who = self.service or ("[orphan]" if self.orphaned else "?")
        return f"{who} (pid {self.pid}, {self.used_mib} MiB)"


@dataclass(frozen=True)
class Headroom:
    """Whether ``model`` fits on its card right now, and what holds the memory."""

    model: str
    #: From ``gpu_affinity``. None when the registry does not pin the model to a
    #: card, in which case this module will not guess which one it lands on.
    card: int | None = None
    #: The gateway's threshold where it was asked and named one, else
    #: :func:`needed_mib` of the model's ``vram_mb``. None when unknown.
    needed_mib: int | None = None
    #: Which of the two it is: ``"gateway"`` or ``"formula"``. None without a need.
    need_source: str | None = None
    free_mib: int | None = None
    #: How much is missing. 0 when it fits, None when the question is unanswered.
    shortfall_mib: int | None = None
    #: True, False, or **None for unknown** — never True by default.
    fits: bool | None = None
    #: Whether ``/models`` knows this id at all. True when it listed it, **False
    #: when it answered and did not**, None when it did not answer.
    #:
    #: Separate from ``fits`` because ``fits=None`` had come to mean four
    #: different things, only three of which are doubt: /models silent, /gpu
    #: silent, no ``vram_mb`` declared — and a model the gateway explicitly does
    #: not have. The last is a certainty, and treating it as doubt cost 23
    #: minutes on 2026-10-01: `kraken-bohemian_19th_v2` (a typo for
    #: `kraken-bohemian_19th`) walked the whole 6742-page share and then took a
    #: 404 on its first page, which it would have taken on all 6742.
    registered: bool | None = None
    #: Rows in an ``atr-*`` unit: the gateway, its vLLM children, the engines.
    ours: list[Occupant] = field(default_factory=list)
    #: Everybody else's, with the service and user that own it.
    theirs: list[Occupant] = field(default_factory=list)
    #: The sentence a human reads instead of doing the subtraction.
    reason: str = ""

    @property
    def ours_mib(self) -> int:
        return sum(o.used_mib for o in self.ours)

    @property
    def theirs_mib(self) -> int:
        return sum(o.used_mib for o in self.theirs)

    @property
    def largest_ours(self) -> Occupant | None:
        """The biggest row V4 could ever ask for. None when we hold nothing."""
        return max(self.ours, key=lambda o: o.used_mib, default=None)

    def as_dict(self) -> dict:
        """JSON for the MCP tool — the dataclass plus the three derived totals."""
        return {
            "model": self.model,
            "card": self.card,
            "needed_mib": self.needed_mib,
            "need_source": self.need_source,
            "free_mib": self.free_mib,
            "shortfall_mib": self.shortfall_mib,
            "fits": self.fits,
            "reason": self.reason,
            "ours_mib": self.ours_mib,
            "theirs_mib": self.theirs_mib,
            "ours": [vars(o) for o in self.ours],
            "theirs": [vars(o) for o in self.theirs],
        }


def _payload(probe: dict, key: str) -> dict | None:
    """A probe's answer, or None when that probe did not come back.

    ``gateway_probe`` files a failure under the probe's own key, as
    ``{"error": …}`` for a transport failure or ``{"status": …, "body": …}`` for
    a non-200. Either way there is no report to read, and the difference between
    "the card is full" and "nobody answered" has to survive to ``fits``.
    """
    value = probe.get(key)
    if not isinstance(value, dict):
        return None
    if "error" in value or "status" in value:
        return None
    return value


def _spec(models: dict, model_id: str) -> dict | None:
    for spec in models.get("models") or []:
        if isinstance(spec, dict) and spec.get("id") == model_id:
            return spec
    return None


def _occupants(card: dict) -> tuple[list[Occupant], list[Occupant]]:
    ours: list[Occupant] = []
    theirs: list[Occupant] = []
    for row in card.get("processes") or []:
        service = row.get("service")
        occupant = Occupant(
            pid=int(row.get("pid") or 0),
            used_mib=int(row.get("used_mib") or 0),
            service=service,
            user=row.get("user"),
            age_s=row.get("age_s"),
            orphaned=bool(row.get("orphaned")),
        )
        mine = bool(service and service.startswith(OWN_UNIT_PREFIXES))
        (ours if mine else theirs).append(occupant)
    ours.sort(key=lambda o: o.used_mib, reverse=True)
    theirs.sort(key=lambda o: o.used_mib, reverse=True)
    return ours, theirs


def _card(gpu: dict, index: int) -> dict | None:
    for card in gpu.get("cards") or []:
        if isinstance(card, dict) and card.get("index") == index:
            return card
    return None


def _gateway_residents(gpu: dict, card: dict, card_index: int,
                       model_id: str) -> tuple[bool, int, list[str]]:
    """Whether ``model_id`` is loaded already, and what the gateway would evict.

    A lazy vLLM model the gateway holds on this card is not in the way: the
    gateway evicts it before it launches the next one. Counting its memory as
    taken refused a whole run on 2026-10-28 — Apertus, left resident by the
    smoke run, held 32 834 MiB of card 1, the preflight saw 142 MiB free, and
    the very model it was holding was refused as not fitting. Only a resident
    the report names as ``lazy`` counts; a pinned one stays, and an older
    gateway that lists no residents is read as before.
    """
    vllm = gpu.get("vllm") or {}
    if vllm.get("gpu") != card_index:
        return False, 0, []
    residents = [r for r in vllm.get("residents") or [] if isinstance(r, dict)]
    if any(r.get("id") == model_id for r in residents):
        return True, 0, []
    if not residents or any(r.get("residency") != "lazy" for r in residents):
        return False, 0, []
    pids = set(vllm.get("pids") or [])
    held = sum(int(row.get("used_mib") or 0) for row in card.get("processes") or []
               if row.get("pid") in pids and not row.get("orphaned"))
    return False, held, [str(r.get("id")) for r in residents]


def gpu_headroom(model_id: str, probe: dict | None = None,
                 ask_need: Callable[[str], int | None] | None = None) -> Headroom:
    """Whether ``model_id`` fits on its card right now.

    ``probe`` is a :func:`mcp_atr.server.gateway_probe` result. Passing one in is
    the normal case — the caller has just taken it, and asking the gateway twice
    for the same two reports would be two chances for them to disagree. Omitted,
    one is taken here.

    ``ask_need`` asks the gateway what a launch of the model needs, and returns
    None when it named no figure; then, and without it, :func:`needed_mib` is
    used. Asked only for a model that is listed and declares a ``vram_mb``: for
    any other the gateway has no figure either. It must not raise
    (:func:`headroom_lease.need_reader` does not).

    Never raises. Every way of not knowing ends in ``fits=None`` with a ``reason``
    that says which one, because the alternative — an exception on the preflight
    path, or a cheerful ``True`` — is how a batch ends up discovering the answer
    from the cold start it was supposed to avoid.
    """
    if probe is None:
        from mcp_atr.server import gateway_probe

        probe = gateway_probe()

    models = _payload(probe, "models")
    gpu = _payload(probe, "gpu_serving")

    if models is None:
        return Headroom(model=model_id,
                        reason="/models did not answer; nothing to compare against")
    spec = _spec(models, model_id)
    if spec is None:
        return Headroom(model=model_id, registered=False,
                        reason=f"{model_id} is not in /models — "
                               "it is not registered, or not servable on this host")

    vram_mb = spec.get("vram_mb") or 0
    card_index = spec.get("gpu_affinity")
    need = source = None
    if vram_mb > 0:
        need = ask_need(model_id) if ask_need is not None else None
        source = "gateway" if need is not None else "formula"
        if need is None:
            need = needed_mib(vram_mb)
    origin = ("the gateway's own threshold" if source == "gateway"
              else f"vram_mb {vram_mb} x {MIN_HEADROOM} + {RESERVE_MB}")

    if gpu is None:
        return Headroom(model=model_id, card=card_index, needed_mib=need,
                        need_source=source, registered=True,
                        reason="/gpu did not answer; free memory is unknown, "
                               "which is not the same as sufficient")
    if need is None:
        return Headroom(model=model_id, card=card_index, registered=True,
                        reason=f"{model_id} declares no vram_mb; "
                               "how much it needs is unrecorded, not zero")
    if card_index is None:
        return Headroom(model=model_id, needed_mib=need,
                        need_source=source, registered=True,
                        reason=f"{model_id} has no gpu_affinity; which card it "
                               "lands on is the ModelManager's choice at launch")

    card = _card(gpu, card_index)
    if card is None:
        return Headroom(model=model_id, card=card_index, needed_mib=need,
                        need_source=source, registered=True,
                        reason=f"/gpu reports no card {card_index} on "
                               f"{gpu.get('host') or 'the serving host'}")

    ours, theirs = _occupants(card)
    free = int(card.get("memory_free_mib") or 0)
    resident, evictable, evicted = _gateway_residents(gpu, card, card_index, model_id)
    if resident:
        return Headroom(model=model_id, card=card_index, needed_mib=need,
                        need_source=source, free_mib=free,
                        shortfall_mib=0, fits=True, registered=True,
                        ours=ours, theirs=theirs,
                        reason=f"{model_id} is already resident on gpu {card_index}")
    fits = free + evictable >= need
    shortfall = 0 if fits else need - free - evictable

    if fits and evictable and free < need:
        reason = (f"{model_id} fits on gpu {card_index} once the gateway evicts "
                  f"{', '.join(evicted)}: needs {need} MiB "
                  f"({origin}), {free} MiB free + {evictable} MiB evictable")
    elif fits:
        reason = (f"{model_id} fits on gpu {card_index}: needs {need} MiB "
                  f"({origin}), {free} MiB free")
    else:
        biggest = max(ours, key=lambda o: o.used_mib, default=None)
        holding = (f"; our largest is {biggest.label}" if biggest
                   else "; we hold nothing on this card")
        foreign = sum(o.used_mib for o in theirs)
        not_ours = (f", and {foreign} MiB belongs to "
                    f"{', '.join(sorted({o.service or '?' for o in theirs}))}"
                    if theirs else "")
        reason = (f"{model_id} does not fit on gpu {card_index}: needs {need} MiB "
                  f"({origin}), {free} MiB free, short {shortfall} MiB{holding}{not_ours}")

    return Headroom(model=model_id, card=card_index, needed_mib=need,
                        need_source=source, free_mib=free,
                    shortfall_mib=shortfall, fits=fits, registered=True,
                    ours=ours, theirs=theirs, reason=reason)


def headroom_report(probe: dict) -> dict:
    """:func:`gpu_headroom` for every model ``/models`` lists, as JSON.

    What ``gateway_models`` adds to the two raw reports: the line somebody would
    otherwise compute by hand, for each model, from the same probe.
    """
    models = _payload(probe, "models")
    if models is None:
        return {"error": "/models did not answer; no headroom could be computed"}
    return {spec["id"]: gpu_headroom(spec["id"], probe).as_dict()
            for spec in models.get("models") or []
            if isinstance(spec, dict) and spec.get("id")}
