"""#952: the same engine under several names splits the Bradley–Terry strength.

The log (#399) carries every form a gate-2 card ever showed; #335 aggregated
on exactly that form, so one model under several names never reached
MIN_COMPARISONS. The fix resolves every form to its canonical local id at
read time, before counting; a form the registry cannot name stays as written
and is flagged unresolved. The log itself is never rewritten.

Offline. Run from the repo root:
    pytest agentic_historian/tests/test_ah_952_preference_identity.py
"""

import sys
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

from agent_a import preference_identity as pi  # noqa: E402
from agent_a import preference_strength as ps  # noqa: E402
from agent_a import models as M  # noqa: E402
import routing_report  # noqa: E402
from preferences import PreferenceEvent  # noqa: E402

BUCKET = ("kurrent", 16, "de")

KRAKEN_KEY = "medieval_latin_french_expanded"
KRAKEN_LOCAL = M.KRAKEN_MODELS[KRAKEN_KEY].model_id
assert KRAKEN_LOCAL.startswith("10.5281/zenodo.")

# the four forms one model wears in the log — same model, different ages
FORMS = (
    f"kraken-{KRAKEN_KEY}",                       # gateway id of an old phase
    f"kraken/kraken-{KRAKEN_KEY}",                # same, on the display card
    "kraken-" + KRAKEN_KEY.replace("_", "-"),     # hand-written, hyphens
    KRAKEN_LOCAL,                                 # the local registry id
)

ESCRIPT_LOCAL = "dh-unibe/trocr-medieval-escriptmask"


def _ev(doc_id, chosen, offered):
    return PreferenceEvent(
        doc_id=doc_id, page="p.jpg", offered=offered, chosen=list(chosen),
        criteria={"script": "kurrent", "century": 16, "lang": "de"},
    )


def _old_event(i, form):
    """Gate-2 event from the old phase: gateway form only, no local id — how
    the log acquired its fragments."""
    return _ev(f"old-{i}", [f"kraken/{form}"], [
        {"engine": "kraken", "model_id": form, "local_model_id": None},
        {"engine": "trocr", "model_id": "trocr-medieval-escriptmask",
         "local_model_id": ESCRIPT_LOCAL},
    ])


def _events_forms(n=12):
    """n events: the same kraken model is chosen, wearing one of its four
    forms per event, local id on the trocr opponent."""
    return [
        _ev(f"s-{i}", [FORMS[i % 4]], [
            {"engine": "kraken", "model_id": FORMS[i % 4],
             "local_model_id": KRAKEN_LOCAL},
            {"engine": "trocr", "model_id": "trocr-medieval-escriptmask",
             "local_model_id": ESCRIPT_LOCAL},
        ])
        for i in range(n)
    ]


# ── resolution ───────────────────────────────────────────────────────────────

def test_all_forms_of_one_model_resolve_to_the_canonical_local_id():
    table = pi.IdentityTable.from_registry()
    for form in FORMS:
        canonical, known = table.resolve(form)
        assert (canonical, known) == (KRAKEN_LOCAL, True), form


def test_resolution_is_blind_to_hyphens_underscores_and_case():
    table = pi.IdentityTable.from_registry()
    assert table.resolve(f"kraken-{KRAKEN_KEY}")[0] == KRAKEN_LOCAL
    assert table.resolve(KRAKEN_KEY.replace("_", "-").upper())[0] == KRAKEN_LOCAL
    assert table.resolve("  Kraken/KRAKEN-" + KRAKEN_KEY.replace("_", "-")  # noqa
                        )[0] == KRAKEN_LOCAL


def test_registry_space_forms_resolve_to_themselves():
    table = pi.IdentityTable.from_registry()
    # the local DOI needs no table entry
    assert table.resolve(KRAKEN_LOCAL) == (KRAKEN_LOCAL, True)
    # an HF repo, org or bare name, engine-prefixed or not
    assert table.resolve("dh-unibe/trocr-medieval-escriptmask") == \
        (ESCRIPT_LOCAL, True)
    assert table.resolve("trocr/trocr-medieval-escriptmask") == \
        (ESCRIPT_LOCAL, True)
    assert table.resolve("trocr-medieval-escriptmask") == (ESCRIPT_LOCAL, True)
    # a VLM: the model id is the canonical form
    vlm = next(iter(M.VLM_MODELS.values()))
    assert table.resolve("vllm/" + vlm.model_id) == (vlm.model_id, True)
    assert table.resolve(vlm.model_id) == (vlm.model_id, True)


def test_a_form_the_registry_does_not_know_stays_as_written():
    table = pi.IdentityTable.from_registry()
    unknown = "kraken-medieval-german-v0.3"
    assert table.resolve(unknown) == (unknown, False)
    assert table.is_known(unknown) is False
    assert table.is_known(KRAKEN_LOCAL) is True


# ── the split the issue describes ────────────────────────────────────────────

def test_one_model_under_four_forms_gets_one_strength():
    """12 wins by one model — split over four names, each fragment sat under
    MIN_COMPARISONS and the strength read as if the model barely existed."""
    models = ps.compute_strengths(_events_forms(12))[BUCKET]["models"]

    assert set(models) == {KRAKEN_LOCAL, ESCRIPT_LOCAL}
    for form in FORMS[:3]:                   # the three non-canonical forms
        assert form not in models
    st = models[KRAKEN_LOCAL]
    assert st.wins == 12 and st.comparisons == 12
    assert st.strength > 1.0                # it won every comparison
    assert st.win_prob_vs_field > 0.9
    assert st.unresolved is False


def test_old_events_without_local_ids_merge_with_new_ones():
    """The log is methodology: old events carry the gateway form only. They
    must land in the same strength as the events that record the local id."""
    events = [_old_event(i, FORMS[i % 4]) for i in range(6)]
    events += _events_forms(6)
    models = ps.compute_strengths(events)[BUCKET]["models"]

    assert set(models) == {KRAKEN_LOCAL, ESCRIPT_LOCAL}
    assert models[KRAKEN_LOCAL].wins == 12      # all 12 events, both eras


def test_the_prior_is_keyed_by_the_local_id_the_selector_matches():
    """A nudge filed under a gateway form never matched a registry model —
    silently inert. The prior must carry the canonical local id."""
    scores = ps.prior_scores(_events_forms(12))[BUCKET]
    assert KRAKEN_LOCAL in scores
    assert 0.0 < scores[KRAKEN_LOCAL] <= 0.15
    for form in FORMS[:-1]:
        assert form not in scores


# ── the live overlay ─────────────────────────────────────────────────────────

def test_the_gateway_payload_resolves_names_the_registry_lacks():
    """serving-atr-inference#198 renamed the kraken entries after the Zenodo
    records: the gateway's current id is not the registry key, and only the
    live /models says which DOI it serves."""
    payload = {"models": [
        {"id": "kraken-medieval-latin-french-v2", "engine": "kraken",
         "zenodo_id": KRAKEN_LOCAL, "vram_mb": 1200},
        {"id": "trocr-dh-unibe-trocr-medieval-escriptmask", "engine": "trocr",
         "hf_repo": ESCRIPT_LOCAL, "vram_mb": 800},
    ]}
    static = pi.IdentityTable.from_registry()
    assert static.resolve("kraken-medieval-latin-french-v2")[1] is False
    table = pi.IdentityTable.from_registry(payload)
    assert table.resolve("kraken-medieval-latin-french-v2") == \
        (KRAKEN_LOCAL, True)
    assert table.resolve("trocr-dh-unibe-trocr-medieval-escriptmask") == \
        (ESCRIPT_LOCAL, True)


def test_a_failed_probe_payload_contributes_nothing_and_nothing_crashes():
    table = pi.IdentityTable.from_registry({"error": "gateway unreachable"})
    assert table.resolve("kraken-medieval-latin-french-v2")[1] is False
    # …and the static entries still work
    assert table.resolve(FORMS[0]) == (KRAKEN_LOCAL, True)


# ── the report ───────────────────────────────────────────────────────────────

def test_the_report_names_the_model_once_and_flags_the_unknown_forms():
    events = _events_forms(12)
    events += [
        _ev(f"u-{i}", ["kraken/kraken-medieval-german-v0.3"], [
            {"engine": "kraken", "model_id": "kraken-medieval-german-v0.3",
             "local_model_id": None},
            {"engine": "trocr", "model_id": "trocr-medieval-escriptmask",
             "local_model_id": ESCRIPT_LOCAL},
        ])
        for i in range(12)
    ]
    text = routing_report.format_strength_stats(events)

    assert KRAKEN_LOCAL in text                       # the known model, once
    assert "kraken-medieval-german-v0.3" in text      # the unknown form, raw
    assert text.count("nicht aufgelöst") >= 2         # line marker + footnote
