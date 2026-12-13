"""party reads only when kraken came back empty (#945).

The reconcile took `secondary = kraken or party or hf`, so a party reading only
ever counted when kraken was empty, yet party read every page, 32-55 s each
(training-atr-models#432: 19-37 % CER behind blla, above the 15 % line of #909).
Now party waits for kraken and reads only as its fallback.

Offline - every engine is stubbed. Run from the repo root:
    pytest agentic_historian/tests/test_ah_945_party_fallback.py
"""

import sys
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

from agent_a import dual_pipeline as dp


def _stub(monkeypatch, kraken_text):
    calls = []

    def kraken(image_path, source_description=None, lang="de"):
        calls.append("kraken")
        return kraken_text, ("kraken-model" if kraken_text else "kraken empty")

    def party(image_path):
        calls.append("party")
        return "party reading", ""

    def vlm(image_path, source_description=None):
        calls.append("vlm")
        return "vlm reading", 0.9, "vlm-model"

    monkeypatch.setattr(dp, "_run_kraken", kraken)
    monkeypatch.setattr(dp, "_run_party", party)
    monkeypatch.setattr(dp, "_run_vlm", vlm)
    monkeypatch.setattr(dp, "_kraken_available", lambda: True)
    monkeypatch.setattr(dp, "_party_available", lambda: True)
    monkeypatch.setattr(dp, "select_best", lambda *a, **k: [])
    return calls


def _image(tmp_path):
    p = tmp_path / "p.jpg"
    p.write_bytes(b"\xff\xd8\xff")
    return p


def test_party_skipped_when_kraken_reads(monkeypatch, tmp_path):
    calls = _stub(monkeypatch, "kraken reading")
    r = dp.transcribe_dual(_image(tmp_path), run_vlm=False, use_llm_reconcile=False)
    assert "party" not in calls
    assert r.party_transcription == ""
    assert [x.engine for x in r.recognitions] == ["kraken"]
    assert r.method_used == "single_kraken"


def test_party_reads_when_kraken_empty(monkeypatch, tmp_path):
    calls = _stub(monkeypatch, "")
    r = dp.transcribe_dual(_image(tmp_path), run_vlm=False, use_llm_reconcile=False)
    assert calls == ["kraken", "party"], "party must wait for kraken's answer"
    assert r.party_transcription == "party reading"
    assert r.error_kraken == "kraken empty"
    assert r.method_used == "single_party"


def test_party_is_secondary_beside_vlm_when_kraken_empty(monkeypatch, tmp_path):
    _stub(monkeypatch, "")
    monkeypatch.setattr(dp, "reconcile", lambda a, b, use_llm=True: _Rec(a, b))
    r = dp.transcribe_dual(_image(tmp_path), use_llm_reconcile=False)
    assert r.reconciliation.pair == ("vlm reading", "party reading")


def test_without_kraken_party_runs_directly(monkeypatch, tmp_path):
    calls = _stub(monkeypatch, "kraken reading")
    r = dp.transcribe_dual(_image(tmp_path), run_vlm=False, run_kraken=False,
                           use_llm_reconcile=False)
    assert calls == ["party"]
    assert r.party_transcription == "party reading"


def test_party_always_keeps_the_old_fan_out(monkeypatch, tmp_path):
    calls = _stub(monkeypatch, "kraken reading")
    r = dp.transcribe_dual(_image(tmp_path), run_vlm=False, party_always=True,
                           use_llm_reconcile=False)
    assert sorted(calls) == ["kraken", "party"]
    assert r.party_transcription == "party reading"


def test_run_party_false_never_reads_party(monkeypatch, tmp_path):
    calls = _stub(monkeypatch, "")
    dp.transcribe_dual(_image(tmp_path), run_vlm=False, run_party=False,
                       use_llm_reconcile=False)
    assert "party" not in calls


class _Rec:
    method = "stub"
    agreement_score = 1.0

    def __init__(self, a, b):
        self.pair = (a, b)


def test_a_lazy_party_at_rest_is_not_down():
    """serving-atr-inference#298 marks a lazy engine; down there is its rest."""
    import atr_engines

    engines = atr_engines.read_health({"engines": [
        {"name": "party", "url": "u", "reachable": False, "lazy": True},
        {"name": "kraken", "url": "u", "reachable": False},
        {"name": "trocr", "url": "u", "reachable": False, "lazy": "yes"},
    ]})
    assert not engines["party"].down
    assert engines["kraken"].down
    assert engines["trocr"].down, "only a boolean true makes an engine lazy"
