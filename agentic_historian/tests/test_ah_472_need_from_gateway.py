"""The preflight takes a model's need from the gateway, not from a copy of its formula.

``utils.atr_gpu.needed_mib`` restates ``ceil(vram_mb * 1.15) + 2048``. With
serving-atr-inference#294 the gateway refuses a measured model below its
*measured* need where that is larger: on idhefix (context 8192)
``qwen3vl-medieval-german-v3`` needs 15203 + 2048 MiB, not 13800 + 2048. Between
the two the preflight said "ok" for a card on which the gateway answers 503.

The gateway states its threshold in every answer to ``POST /headroom`` with
``dry_run`` that has one, also in both 409s. The payloads below are the real
route's, taken by driving it in process (serving-atr-inference, branch
feat/294-launch-from-need), with the fields nothing here reads left out.
"""

import sys
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

import atr_batch as batch  # noqa: E402
import headroom_lease as hl  # noqa: E402
from utils.atr_gpu import gpu_headroom, headroom_report, needed_mib  # noqa: E402

MEDIEVAL = "qwen3vl-medieval-german-v3"
XIX = "qwen3.5-4b-german-xix-v2"
GATEWAY_NEED = 15203 + 2048
#: Enough for the formula (15848), too little for the launch (17251).
BETWEEN = 16500


def fits(need, free=20000):
    return 200, {"lease_id": None, "card": 1, "needed_mib": need, "free_mib": free,
                 "freed": [], "state": "fits"}


def would_free(need, free=BETWEEN):
    return 200, {"lease_id": None, "card": 1, "needed_mib": need, "free_mib": free,
                 "freed": [{"engine": "party", "unit": "atr-party.service", "mib": 11858}],
                 "state": "would-free"}


def too_short(need):
    return 409, {"detail": {"reason": "12218 MiB short. Nothing was unloaded.",
                            "needed_mib": need, "free_mib": 9742, "shortfall_mib": 12218}}


def leased(need):
    return 409, {"detail": {"reason": "card 1 is leased to qwen-12g (run-x) until 01:48:20",
                            "lease_id": "8246034c", "needed_mib": need}}


NO_ROUTE = (404, {"detail": "Not Found"})


class Gateway:
    """``(method, path, body) -> (status, payload)``, recording every call."""

    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def __call__(self, method, path, body):
        self.calls.append((method, path, body))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def reader(gateway):
    return hl.need_reader(hl.HeadroomClient("http://gw", "k", request=gateway))


def probe(free=BETWEEN, models=(MEDIEVAL,)):
    return {"models": {"models": [{"id": m, "engine": "vllm", "vram_mb": 12000,
                                   "gpu_affinity": 1} for m in models]},
            "gpu_serving": {"host": "srv", "cards": [
                {"index": 1, "memory_free_mib": free, "processes": []}]}}


@pytest.fixture
def preflight(monkeypatch):
    """``batch.preflight`` as the CLI calls it: no seam, only the wire replaced."""
    def run(gateway, models=(MEDIEVAL,), **kw):
        real = hl.HeadroomClient
        monkeypatch.setattr(hl, "HeadroomClient",
                            lambda *a, **k: real("http://gw", "k", request=gateway))
        return batch.preflight(list(models), probe=probe(models=models, **kw))
    return run


# ── the card the formula waved through ──────────────────────────────────────
def test_a_card_between_the_two_numbers_is_refused(preflight):
    assert needed_mib(12000) < BETWEEN < GATEWAY_NEED, "or this tests nothing"
    result = preflight(Gateway(would_free(GATEWAY_NEED)))

    assert result.runnable == [] and result.leasable == [MEDIEVAL]
    text = "\n".join(result.lines())
    assert "needs 17,251 MiB" in text and "751 MiB short" in text
    assert "our formula" not in text


def test_a_card_with_room_for_the_gateways_number_is_ok(preflight):
    result = preflight(Gateway(fits(GATEWAY_NEED)), free=GATEWAY_NEED)

    assert result.runnable == [MEDIEVAL]
    assert "ok qwen3vl-medieval-german-v3: needs 17,251 MiB, " in "\n".join(result.lines())


def test_the_gateways_number_wins_also_when_it_is_the_smaller_one():
    """It is the gateway that launches. Taking the larger of the two would refuse
    a launch it allows, should the threshold ever go down."""
    h = gpu_headroom(MEDIEVAL, probe(free=15000), reader(Gateway(fits(14000))))
    assert h.fits is True and h.needed_mib == 14000


def test_only_dry_runs_are_sent_one_per_model(preflight):
    """Without ``dry_run`` the same request stops engines and takes a lease."""
    gw = Gateway(fits(GATEWAY_NEED))
    preflight(gw, models=(MEDIEVAL, XIX))
    assert gw.calls == [("POST", "/headroom", {"model": m, "dry_run": True})
                        for m in (MEDIEVAL, XIX)]


@pytest.mark.parametrize("answer", [fits, would_free, too_short, leased])
def test_every_answer_that_names_the_need_is_read(answer):
    assert reader(Gateway(answer(GATEWAY_NEED)))(MEDIEVAL) == GATEWAY_NEED


# ── the gateway that cannot say ─────────────────────────────────────────────
@pytest.mark.parametrize("answer", [
    NO_ROUTE,
    OSError("connection refused"),
    (503, {"detail": "nvidia-smi could not be read; nothing was unloaded"}),
    (401, {"detail": "invalid or missing API key"}),
    (502, "<html>Bad Gateway</html>"),
    (200, {"lease_id": None, "card": 1, "freed": [], "state": "would-free"}),
    (200, {"needed_mib": None}),
    (200, {"needed_mib": 0}),
    (409, {"detail": "busy"}),
])
def test_without_a_figure_the_formula_stands_in_and_says_so(preflight, answer):
    result = preflight(Gateway(answer))

    assert result.runnable == [MEDIEVAL], "as before: 16,500 free, the formula asks 15,848"
    assert "needs 15,848 MiB (our formula; the gateway named no figure)" in \
        "\n".join(result.lines())


@pytest.mark.parametrize("answer", [NO_ROUTE, OSError("timed out")])
def test_a_gateway_that_cannot_be_asked_is_asked_once(preflight, answer):
    """Each further question would cost the full timeout for the same answer."""
    gw = Gateway(answer)
    preflight(gw, models=(MEDIEVAL, XIX))
    assert len(gw.calls) == 1


def test_one_model_without_a_figure_does_not_silence_the_next():
    answers = {MEDIEVAL: (404, {"detail": f"unknown model '{MEDIEVAL}'"}), XIX: fits(17000)}
    ask = reader(lambda method, path, body: answers[body["model"]])
    assert [ask(MEDIEVAL), ask(XIX)] == [None, 17000]


def test_a_model_the_gateway_has_no_figure_for_is_not_asked_about():
    """Unlisted, or without ``vram_mb``: 404 and 422, and the verdict is known."""
    gw = Gateway(fits(GATEWAY_NEED))
    sizeless = {**probe(), "models": {"models": [{"id": "kraken", "gpu_affinity": 1}]}}
    assert gpu_headroom("nonesuch", probe(), reader(gw)).registered is False
    assert gpu_headroom("kraken", sizeless, reader(gw)).fits is None
    assert gw.calls == []


# ── gateway_models ──────────────────────────────────────────────────────────
def test_the_report_over_all_models_names_its_source():
    """It asks nothing — a dry run per registered model would not fit into the
    broker's 60 s — so each row says that its need is the formula's."""
    row = headroom_report(probe())[MEDIEVAL]
    assert row["needed_mib"] == 15848 and row["need_source"] == "formula"
