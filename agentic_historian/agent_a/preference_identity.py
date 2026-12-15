"""
agent_a/preference_identity.py — one model, one name: identity resolution for
the preference log (#952).

The log is methodology and is never rewritten (#399): it carries every form a
gate-2 card ever showed — the gateway id of an old phase, the same id without
its engine prefix, a hand-written form with hyphens where the gateway uses
underscores, the local registry id. #335 used to aggregate on exactly that
form, so one model split across several "players" never reached
MIN_COMPARISONS.

Resolution happens at READ time, before ``comparisons_from`` counts: every
form maps to its canonical local id — the Zenodo DOI for kraken/party, the
HuggingFace repo for trocr, the served id for VLMs — and a form nobody can
map stays as written and is marked *unresolved* in the strength report: a
guess would be a worse record than a visible gap.

The gateway's own ``/models`` payload — the same input
``provenance.model_identity`` consumes — overlays the live name↔DOI mapping,
so a model the gateway renamed (serving-atr-inference#198) resolves even when
the static fallback in ``agent_a.models`` lags behind.
"""
from __future__ import annotations

import re

from agent_a import models as _models

#: Engine names that may prefix a form in the log. ``engine/model`` is a
#: display artifact: the engine is stripped before the lookup.
ENGINES = frozenset({"kraken", "party", "trocr", "vllm", "gpustack"})

#: A Zenodo DOI — the registry space for kraken and party models.
_DOI = re.compile(r"^10\.\d{4,}/\S+$")


def _norm(form: str) -> str:
    """Lookup normalisation: casefold, underscores read as hyphens — the log
    holds both spellings for one model (#952)."""
    return (form or "").strip().casefold().replace("_", "-")


class IdentityTable:
    """Normalised form → canonical local id, for one read of the log."""

    def __init__(self, by_norm: dict[str, str]):
        self._by_norm = dict(by_norm)

    @classmethod
    def from_registry(cls, models_payload: dict | None = None) -> "IdentityTable":
        """The static registry, plus the gateway's live ``/models`` when given.

        ``models_payload`` is the gateway's ``/models`` body — the input
        ``provenance.model_identity`` already knows. An error payload
        (``{"error": …}``) contributes nothing: the gateway cannot be asked.
        """
        table: dict[str, str] = {}

        def add(form: str, canonical: str) -> None:
            if form and canonical:
                table[_norm(form)] = canonical

        for key, model in _models.KRAKEN_MODELS.items():
            add(key, model.model_id)          # gateway name (normalised)
            add("kraken-" + key, model.model_id)   # gateway id, bare
            add(model.model_id, model.model_id)    # local DOI, self
        add("party", _models.PARTY_MODEL.model_id)
        add(_models.PARTY_MODEL.model_id, _models.PARTY_MODEL.model_id)
        for key, model in _models.HF_MODELS.items():
            add(key, model.model_id)          # registry key
            add(model.model_id, model.model_id)    # local repo, self
            if "/" in model.model_id:
                add(model.model_id.split("/", 1)[1], model.model_id)  # bare name
        for model in _models.VLM_MODELS.values():
            add(model.model_id, model.model_id)    # VLM: the id is canonical

        specs = (models_payload or {}).get("models")
        if isinstance(specs, list):
            from provenance import model_identity
            for spec in specs:
                if not isinstance(spec, dict) or not spec.get("id"):
                    continue
                ident = model_identity(spec["id"], models_payload)
                # Registry space is a deposited record (kraken/party) or a
                # HuggingFace repo (trocr); a host path or a bare digest is
                # not a canonical id and maps to nothing here.
                canonical = (ident.weights
                             if ident.revision_kind in ("zenodo_record", "hf_commit",
                                                        "hf_commit_cached",
                                                        "weights_digest",
                                                        "unversioned_repo")
                             else None)
                if canonical and "/" in canonical and not canonical.startswith("/"):
                    add(spec["id"], canonical)
                    add(canonical, canonical)
        return cls(table)

    def resolve(self, form: str) -> tuple[str, bool]:
        """The canonical local id for a form, and whether it was known.

        Unknown forms come back exactly as given — the log is never rewritten —
        and the report marks them unresolved (#952). A bare Zenodo DOI is
        already registry space; an ``engine/model`` form drops the engine.
        """
        form = (form or "").strip()
        if not form:
            return "", False
        hit = self._by_norm.get(_norm(form))
        if hit:
            return hit, True
        if _DOI.match(form):
            return form, True
        head, sep, tail = form.partition("/")
        if sep and head.casefold() in ENGINES and tail:
            return self.resolve(tail)
        if sep and head.casefold() not in ENGINES:
            # org/repo: already registry space, whatever org the table lacks.
            return form, True
        return form, False

    def is_known(self, model_id: str) -> bool:
        """True when ``model_id`` is a canonical form the table can name —
        i.e. when a strength for it covers the whole model, not one form."""
        return self.resolve(model_id)[1]


_DEFAULT: IdentityTable | None = None


def default_table() -> IdentityTable:
    """The static-registry table, built once per process.

    No I/O: the report must work offline (the tests), and the registry is
    the fallback when the gateway cannot be asked.
    """
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = IdentityTable.from_registry()
    return _DEFAULT


def live_table() -> IdentityTable:
    """Static registry + the gateway's current ``/models`` when reachable.

    One local probe maps the gateway's current names — including the renames
    serving-atr-inference#198 made after the Zenodo records — to the DOIs it
    serves. The probe files its own errors; a gateway that cannot be asked
    falls back to the static registry.
    """
    try:
        from mcp_atr.server import gateway_probe
        payload = (gateway_probe() or {}).get("models")
    except Exception:  # noqa: BLE001 — a probe failure is a fallback, not a crash
        payload = None
    return IdentityTable.from_registry(payload if isinstance(payload, dict) else None)
