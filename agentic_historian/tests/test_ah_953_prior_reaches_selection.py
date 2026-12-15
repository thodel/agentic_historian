"""#953: the routing prior reaches the selection, not only the kraken scoring.

After the first campaign (#399) the preference log said, in the bucket that had
just passed n>=10, that the VLM won 11.5/11.5 and a TrOCR model took the rest —
and the automatic pick agreed with the historian 0 of 4 times. The prior could
not change that: it was applied in ``select_kraken_model`` only, the TrOCR
selector had none, and the VLM pick is unscored, which ``rank_candidates`` reads
as no match (#649) whatever the historians preferred.

Asserted here, with the cap unchanged (0.15, below a 0.4 script match):

* ``select_tocr_model`` applies the prior exactly as the kraken selector does;
* ``rank_candidates`` adds the prior to the one pick the selectors never scored,
  so a VLM the bucket prefers beats a weakly matched candidate and still loses
  to a script match;
* a scored pick is not boosted a second time (its score already carries it);
* the flag off, blind criteria or no criteria leave the ranking byte-identical
  and never consult the prior;
* the provenance of a selected reading names the prior that moved it.

Offline. Run from the repo root:
    pytest agentic_historian/tests/test_ah_953_prior_reaches_selection.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

import config
from agent_a import ensemble as ens
from agent_a import routing_prior as rp
from agent_a.ensemble import ModelPick
from agent_a.model_selector import SourceCriteria, select_tocr_model

CRITERIA = SourceCriteria(script="Kurrent", century=19, lang="de")
VLM = "qwen3.8-27b"

# Three readings of one page that differ enough to disagree and are alike
# enough that none is implausible (#421): same length class, same script.
TEXT_A = "Euer fründlich willig dienst zuvor lieber herr und freund"
TEXT_B = "Euer freundlich williger dienst zuvor lieber herr und freundt"
TEXT_C = "Ewer fruendlich willig dienst zuuor lieber her vnd frewnd"


def _rec(engine, model, text):
    return {"engine": engine, "model_id": model, "text": text, "error": "",
            "confidence": 0.5}


def _never(*a, **k):
    raise AssertionError("get_prior must not be consulted here")


# ── the TrOCR selector ───────────────────────────────────────────────────────

def test_the_trocr_selector_does_not_consult_the_prior_with_the_flag_off(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_ROUTING_PRIOR", False)
    monkeypatch.setattr(rp, "get_prior", _never)

    matches = select_tocr_model(CRITERIA, top_k=5)

    assert matches
    assert all("prior" not in m.matched_on for m in matches)


def test_the_trocr_selector_adds_the_prior_like_the_kraken_one(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_ROUTING_PRIOR", True)
    monkeypatch.setattr(rp, "get_prior", lambda *a, **k: {})
    base = select_tocr_model(CRITERIA, top_k=5)
    assert len(base) >= 2
    runner_up = base[-1]

    monkeypatch.setattr(rp, "get_prior",
                        lambda script, century, lang, models: {runner_up.model.model_id: 0.1})
    boosted = select_tocr_model(CRITERIA, top_k=5)
    got = next(m for m in boosted if m.model.model_id == runner_up.model.model_id)

    assert got.score == pytest.approx(runner_up.score + 0.1)
    assert "prior" in got.matched_on


def test_the_trocr_selector_hands_the_criteria_to_the_prior(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_ROUTING_PRIOR", True)
    seen = {}

    def spy(script, century, lang, models):
        seen.update(script=script, century=century, lang=lang, models=list(models))
        return {}
    monkeypatch.setattr(rp, "get_prior", spy)

    select_tocr_model(CRITERIA, top_k=5)

    assert (seen["script"], seen["century"], seen["lang"]) == ("Kurrent", 19, "de")
    assert seen["models"], "the selector offered the prior no models"


# ── the ranking ──────────────────────────────────────────────────────────────

def _page(kraken_score):
    recs = [_rec("vlm", VLM, TEXT_A), _rec("kraken", "k0", TEXT_B),
            _rec("trocr", "t0", TEXT_C)]
    ran = [ModelPick("vlm", VLM), ModelPick("kraken", "k0", kraken_score),
           ModelPick("trocr", "t0", 0.05)]
    return recs, ran


def test_a_preferred_vlm_beats_a_weakly_matched_candidate(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_ROUTING_PRIOR", True)
    monkeypatch.setattr(rp, "get_prior", lambda *a, **k: {VLM: 0.15})

    ranked = ens.rank_candidates(*_page(kraken_score=0.10), CRITERIA)

    assert ranked[0][1].model_id == VLM


def test_the_cap_holds_a_script_match_above_the_preferred_vlm(monkeypatch):
    """0.15 is a nudge: it cannot lift the VLM over a 0.20 match, let alone 1.00."""
    monkeypatch.setattr(config, "ENABLE_ROUTING_PRIOR", True)
    monkeypatch.setattr(rp, "get_prior", lambda *a, **k: {VLM: 0.15})

    ranked = ens.rank_candidates(*_page(kraken_score=0.20), CRITERIA)

    assert ranked[0][1].model_id == "k0"


def test_a_scored_pick_is_not_boosted_a_second_time(monkeypatch):
    """Its score already carries the selector's prior; the ranking must not add
    it again, or a kraken pick would count the same evidence twice."""
    monkeypatch.setattr(config, "ENABLE_ROUTING_PRIOR", True)
    monkeypatch.setattr(rp, "get_prior", lambda *a, **k: {"t0": 0.15, VLM: 0.0})

    recs, ran = _page(kraken_score=0.10)             # kraken 0.10 vs trocr 0.05
    ranked = ens.rank_candidates(recs, ran, CRITERIA)

    assert ranked[0][1].model_id == "k0", "the TrOCR pick was boosted although scored"


def test_the_prior_is_asked_only_about_unscored_picks(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_ROUTING_PRIOR", True)
    seen = {}

    def spy(script, century, lang, models):
        seen["models"] = list(models)
        return {}
    monkeypatch.setattr(rp, "get_prior", spy)

    ens.rank_candidates(*_page(kraken_score=0.10), CRITERIA)

    assert seen["models"] == [VLM]


def test_the_flag_off_leaves_the_ranking_as_it_was(monkeypatch):
    """A spy, not a raising sentinel: `prior_bonuses` swallows every exception
    by design, so a sentinel that raises would be caught and prove nothing."""
    monkeypatch.setattr(config, "ENABLE_ROUTING_PRIOR", False)
    calls = []
    monkeypatch.setattr(rp, "get_prior", lambda *a, **k: calls.append(a) or {VLM: 0.15})

    ranked = ens.rank_candidates(*_page(kraken_score=0.10), CRITERIA)

    assert calls == [], "the prior was consulted with the flag off"
    assert [p.model_id for _, p in ranked] == ["k0", "t0", VLM]


@pytest.mark.parametrize("criteria", [None, SourceCriteria()])
def test_blind_or_missing_criteria_never_consult_the_prior(monkeypatch, criteria):
    """Pass 1 runs blind (no description yet): no bucket, so nothing to ask."""
    monkeypatch.setattr(config, "ENABLE_ROUTING_PRIOR", True)
    calls = []
    monkeypatch.setattr(rp, "get_prior", lambda *a, **k: calls.append(a) or {})

    ranked = ens.rank_candidates(*_page(kraken_score=0.10), criteria)

    assert ranked[0][1].model_id == "k0"
    if criteria is None:
        assert calls == []
    else:
        # get_prior itself answers {} to blind criteria; either way no bonus.
        assert all(b == 0 for b in ens.prior_bonuses(_page(0.1)[1], criteria).values())


def test_an_implausible_reading_stays_last_whatever_its_prior(monkeypatch):
    """Plausibility sorts first (#358/#421): a prior cannot rescue a reading that
    cannot be this page."""
    monkeypatch.setattr(config, "ENABLE_ROUTING_PRIOR", True)
    monkeypatch.setattr(rp, "get_prior", lambda *a, **k: {VLM: 0.15})
    recs, ran = _page(kraken_score=0.10)
    recs[0] = _rec("vlm", VLM, "uuuu uuuu uuuu")

    ranked = ens.rank_candidates(recs, ran, CRITERIA)

    assert ranked[-1][1].model_id == VLM


def test_a_failing_prior_never_breaks_the_ranking(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_ROUTING_PRIOR", True)
    monkeypatch.setattr(rp, "get_prior", _never)
    monkeypatch.setattr(ens, "prior_bonuses", ens.prior_bonuses)   # real one

    def boom(*a, **k):
        raise RuntimeError("log unreadable")
    monkeypatch.setattr(rp, "get_prior", boom)

    ranked = ens.rank_candidates(*_page(kraken_score=0.10), CRITERIA)

    assert ranked[0][1].model_id == "k0"


# ── the provenance ───────────────────────────────────────────────────────────

def test_the_provenance_names_the_prior_that_moved_the_pick():
    assert ens.selection_label("ungewertet", 0.15) == "ungewertet + prior 0.15"
    assert ens.selection_label("ungewertet", 0.0) == "ungewertet"
    assert ens.selection_label("0.62", 0.0) == "0.62"
