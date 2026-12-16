"""#903 — the epoch's Qwen as a third, combined reading: the measuring tool.

Pinned offline, with a fake gateway: which pages a plan selects, that every arm
reads the same lines, what the Qwen is asked and with which hint, that a run
resumes without paying twice and retries what failed, and what the report
computes — corpus CER, document bootstrap, paired differences, anchoring.

Run from the repo root.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("PIL")

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

from eval import third_reading as tr  # noqa: E402

NS = "http://schema.primaresearch.org/PAGE/gts/pagecontent/2019-07-15"


def _image():
    """The real Pillow, resolved at run time. ``test_ah_108`` installs a
    ``MagicMock`` PIL into ``sys.modules`` while pytest collects; a module-level
    import binds to it and writes images that are not images (as in
    ``test_ah_741_upload_size._pil``). ``third_reading`` imports PIL inside its
    functions for the same reason."""
    for name in [n for n in list(sys.modules) if n == "PIL" or n.startswith("PIL.")]:
        if type(sys.modules[name]).__module__.startswith("unittest.mock"):
            del sys.modules[name]
    from PIL import Image
    return Image


def _page_xml(image: str, lines: list[tuple[str, tuple[int, int, int, int] | None]]) -> str:
    out = []
    for i, (text, box) in enumerate(lines):
        coords = ""
        if box:
            x0, y0, x1, y1 = box
            coords = (f'<Coords points="{x0},{y0} {x1},{y0} {x1},{y1} {x0},{y1}"/>'
                      f'<Baseline points="{x0},{y1 - 2} {x1},{y1 - 2}"/>')
        out.append(f'<TextLine id="l{i}">{coords}<TextEquiv><Unicode>{text}</Unicode></TextEquiv></TextLine>')
    return (f'<?xml version="1.0" encoding="UTF-8"?><PcGts xmlns="{NS}"><Page imageFilename="{image}" '
            f'imageWidth="200" imageHeight="100"><TextRegion id="r1">{"".join(out)}</TextRegion></Page></PcGts>')


def _write_page(d: Path, stem: str, lines, size=(200, 100), xml_dir: str | None = None) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    _image().new("RGB", size, "white").save(d / f"{stem}.jpg")
    xd = d / xml_dir if xml_dir else d
    xd.mkdir(parents=True, exist_ok=True)
    p = xd / f"{stem}.xml"
    p.write_text(_page_xml(f"{stem}.jpg", lines), encoding="utf-8")
    return p


REFS = ["Dem Edlen Herrn", "zu Sanct Gallen", "unserm lieben"]
BOXES = [(0, 0, 50, 10), (0, 20, 120, 30), (10, 40, 190, 52)]


def _set(tmp: Path, docs=("d1", "d2"), pages_per_doc=1) -> Path:
    root = tmp / "pages"
    for d in docs:
        for k in range(pages_per_doc):
            _write_page(root / d, f"p{k}", list(zip(REFS, BOXES)))
    return root


MODELS = {
    "kr": {"id": "kr", "engine": "kraken", "level": "page"},
    "tr": {"id": "tr", "engine": "trocr", "level": "line"},
    "qline": {"id": "qline", "engine": "vllm", "level": "line", "prompt": "Read it."},
    "qpage": {"id": "qpage", "engine": "vllm", "level": "page", "prompt": "Read the page."},
}


class FakeGateway:
    """kraken reads every line right, TrOCR drops the last character, the Qwen
    answers by width for C and copies its hint for D and D2."""

    def __init__(self, fail_arm: str | None = None, short: bool = False):
        self.calls: list[tuple] = []
        self.fail_arm = fail_arm
        self.short = short
        self.truth: dict[tuple, str] = {}

    def models(self):
        return MODELS

    def segment(self, image, name):
        self.calls.append(("segment", name))
        return [{"order": i, "bbox": list(b), "baseline": [[b[0], b[3]], [b[2], b[3]]]}
                for i, b in enumerate(BOXES)]

    def recognize(self, image, name, model, lines):
        self.calls.append(("recognize", model, [ln["bbox"] for ln in lines]))
        if self.fail_arm == model:
            raise RuntimeError("engine down")
        by_box = {tuple(b): r for b, r in zip(BOXES, REFS)}
        texts = [by_box.get(tuple(ln["bbox"]), "?") for ln in lines]
        if model == "tr":
            texts = [t[:-1] for t in texts]
        if self.short:
            texts = texts[:-1]
        return {"lines": [{"order": i, "text": t} for i, t in enumerate(texts)],
                "segmented_by": "given"}

    def chat(self, model, image, mime, prompt, max_tokens):
        from io import BytesIO
        w, h = _image().open(BytesIO(image)).size
        self.calls.append(("chat", model, w * h, mime, prompt, max_tokens))
        if self.fail_arm == "chat":
            raise RuntimeError("vLLM gone")
        if "<reading n=\"1\">" in prompt:
            text = prompt.split('<reading n="1">\n', 1)[1].split("\n</reading>", 1)[0]
        elif "<reading>" in prompt:
            text = prompt.split("<reading>\n", 1)[1].split("\n</reading>", 1)[0]
        else:
            text = f"w{w}"
        return {"text": text, "finish": "stop", "prompt_tokens": 10, "completion_tokens": 3}


def _plan(tmp: Path, **kw) -> Path:
    s = {"name": "s", "pages": "pages", "kraken": "kr", "trocr": "tr", "qwen": "qline", **kw}
    p = tmp / "plan.json"
    p.write_text(json.dumps({"sets": [s]}), encoding="utf-8")
    return p


def _args(plan, out, **kw):
    ns = tr.build_parser().parse_args([str(plan), "--out", str(out)])
    for k, v in kw.items():
        setattr(ns, k, v)
    return ns


def _run(tmp, gw, **kw):
    logs = []
    tr.run(_args(tmp / "plan.json", tmp / "run", **kw), gateway_factory=lambda: gw, log=logs.append)
    return json.loads((tmp / "run" / "report.json").read_text()), logs


def _arm(rep, level, arm, set_name="s"):
    g = next(g for g in rep["groups"] if g["level"] == level and g["set"] == set_name)
    return next(a for a in g["arms"] if a["arm"] == arm)


# ── the plan and the set ─────────────────────────────────────────────────────

@pytest.mark.parametrize("sets, msg", [
    ([], "no sets"),
    ([{"name": "a", "pages": "x", "kraken": "k", "trocr": "t"}], "without 'qwen'"),
    ([{"name": "a", "pages": "x", "kraken": "k", "trocr": "t", "qwen": "q"}] * 2, "twice"),
    ([{"name": "a", "pages": "x", "kraken": "k", "trocr": "t", "qwen": "q", "years": [1550, 1450]}],
     "years must be"),
])
def test_a_plan_that_cannot_be_measured_is_refused(tmp_path, sets, msg):
    p = tmp_path / "plan.json"
    p.write_text(json.dumps({"sets": sets}))
    with pytest.raises(tr.PlanError, match=msg):
        tr.load_plan(p)


def test_the_document_is_the_directory_without_a_csv(tmp_path):
    _set(tmp_path, docs=("a", "b"), pages_per_doc=2)
    pages = tr.load_set({"name": "s", "pages": "pages"}, tmp_path)
    assert [(p.key, p.doc) for p in pages] == [
        ("a/p0.xml", "a"), ("a/p1.xml", "a"), ("b/p0.xml", "b"), ("b/p1.xml", "b")]
    assert pages[0].reference == "\n".join(REFS)
    assert pages[0].image.name == "p0.jpg"


def test_years_keep_the_closed_interval_from_the_csv(tmp_path):
    _set(tmp_path, docs=("a", "b", "c"))
    (tmp_path / "docs.csv").write_text(
        "page,doc,year\na/p0.xml,M1,1449\nb/p0.xml,M2,1450\nc/p0.xml,M3,1550\n")
    pages = tr.load_set({"name": "s", "pages": "pages", "docs": "docs.csv",
                         "years": [1450, 1550]}, tmp_path)
    assert [(p.doc, p.year) for p in pages] == [("M2", 1450), ("M3", 1550)]


def test_a_date_filter_without_dates_stops(tmp_path):
    _set(tmp_path)
    with pytest.raises(tr.PlanError, match="years"):
        tr.load_set({"name": "s", "pages": "pages", "years": [1450, 1550]}, tmp_path)


def test_the_csv_is_the_selection(tmp_path):
    _set(tmp_path, docs=("a", "b"))
    (tmp_path / "docs.csv").write_text("page,doc,year\nb/p0.xml,M2,\n")
    pages = tr.load_set({"name": "s", "pages": "pages", "docs": "docs.csv"}, tmp_path)
    assert [(p.key, p.doc, p.year) for p in pages] == [("b/p0.xml", "M2", None)]


def test_the_image_is_found_one_level_up_as_transkribus_exports_it(tmp_path):
    xml = _write_page(tmp_path / "pages", "p0", list(zip(REFS, BOXES)), xml_dir="page")
    page = tr.read_page("s", tmp_path / "pages", xml, "d", None)
    assert page.image == tmp_path / "pages" / "p0.jpg"


def test_a_transcribed_line_without_a_box_is_counted_not_read(tmp_path):
    xml = _write_page(tmp_path / "pages", "p0", [("eins", BOXES[0]), ("zwei", None), ("", BOXES[2])])
    page = tr.read_page("s", tmp_path / "pages", xml, "d", None)
    assert [ln.text for ln in page.lines] == ["eins"]
    assert page.skipped_lines == 1


def test_a_sample_spreads_over_documents():
    pages = [tr.GtPage("s", f"{d}/{k}", d, None, Path("x"), Path("y"), [])
             for d in ("a", "b", "c") for k in range(3)]
    picked = tr.spread(pages, 4)
    assert sorted({p.doc for p in picked}) == ["a", "b", "c"]
    assert len(picked) == 4
    assert tr.spread(pages, None) == pages


def test_fit_scales_down_to_the_budget_and_never_up():
    big = _image().new("RGB", (2000, 1000))
    small = tr.fit(big, 200_000)
    assert small.width * small.height <= 200_000
    assert abs(small.width / small.height - 2) < 0.05
    tiny = _image().new("RGB", (10, 10))
    assert tr.fit(tiny, 200_000).size == (10, 10)


# ── the models ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("over, msg", [
    ({"qwen": "nope"}, "not on the gateway"),
    ({"qwen": "qpage"}, "need a line model"),
    ({"kraken": "tr"}, "trocr model, not kraken"),
    ({"qwen_page": "qline"}, "not a page model"),
])
def test_the_models_are_checked_against_the_gateway(over, msg):
    spec = {"name": "s", "kraken": "kr", "trocr": "tr", "qwen": "qline", **over}
    with pytest.raises(tr.PlanError, match=msg):
        tr.resolve(spec, MODELS, ("line",))


# ── line level ───────────────────────────────────────────────────────────────

def test_every_arm_reads_the_ground_truths_lines(tmp_path):
    _set(tmp_path, docs=("d1",))
    _plan(tmp_path)
    gw = FakeGateway()
    rep, _ = _run(tmp_path, gw, level="line")
    rec = [c for c in gw.calls if c[0] == "recognize"]
    assert [c[1] for c in rec] == ["kr", "tr"], "one page call per engine"
    assert all(c[2] == [list(b) for b in BOXES] for c in rec)
    chats = [c for c in gw.calls if c[0] == "chat"]
    assert len(chats) == 12, "C, D1, D and D2 for each of three lines"
    assert {c[1] for c in chats} == {"qline"}
    assert all(c[2] <= tr.PIXELS["line"] and c[3] == "image/png" and c[5] == 512 for c in chats)
    assert not any(c[0] == "segment" for c in gw.calls)
    assert _arm(rep, "line", "A1")["cer"] == 0.0
    assert _arm(rep, "line", "A2")["cer"] == round(3 / sum(len(r) for r in REFS), 4)


def test_c_is_the_models_own_prompt_and_d_carries_the_fused_hint(tmp_path):
    _set(tmp_path, docs=("d1",))
    _plan(tmp_path)
    gw = FakeGateway()
    _run(tmp_path, gw, level="line")
    prompts = [c[4] for c in gw.calls if c[0] == "chat"]
    assert prompts.count("Read it.") == 3
    hinted = [p for p in prompts if "<reading>" in p]
    assert len(hinted) == 6 and all(p.startswith("Read it.\n\n") for p in hinted), "D1 and D"
    fused = tr.fuse_texts({"kraken": REFS[0], "trocr": REFS[0][:-1]})
    assert tr.hint_prompt("Read it.", fused) in hinted
    assert tr.hint_prompt("Read it.", REFS[2]) in hinted, "D1 carries kraken's reading alone"
    both = [p for p in prompts if '<reading n="1">' in p]
    assert tr.hints_prompt("Read it.", REFS[1], REFS[1][:-1]) in both


def test_b_and_b3_are_computed_not_read(tmp_path):
    _set(tmp_path, docs=("d1",))
    _plan(tmp_path)
    rep, _ = _run(tmp_path, FakeGateway(), level="line")
    b = _arm(rep, "line", "B")
    assert b["answered"] == 3 and b["sec"] == 0
    assert _arm(rep, "line", "B3")["answered"] == 3


def test_d_that_copies_a_right_hint_keeps_it(tmp_path):
    _set(tmp_path, docs=("d1", "d2"))
    _plan(tmp_path)
    rep, _ = _run(tmp_path, FakeGateway(), level="line")
    g = rep["groups"][0]
    # The fake D copies its hint; the hint is B, and B is whatever the vote made.
    b, d = _arm(rep, "line", "B"), _arm(rep, "line", "D")
    assert d["cer"] == b["cer"]
    anc = g["anchoring"]["D"]
    assert anc["hint_right"] + anc["hint_wrong"] == 6
    assert anc["broke"] == 0 and anc["fixed"] == 0
    assert anc["copied"] == anc["hint_wrong"]
    # D2 copies reading 1, kraken's, which is always right here.
    assert g["anchoring"]["D2"]["hint_right"] == 6 and g["anchoring"]["D2"]["kept"] == 6


def test_a_second_run_pays_for_nothing(tmp_path):
    _set(tmp_path, docs=("d1",))
    _plan(tmp_path)
    rep1, _ = _run(tmp_path, FakeGateway(), level="line")
    gw = FakeGateway()
    rep2, _ = _run(tmp_path, gw, level="line")
    assert gw.calls == []
    assert rep1["groups"] == rep2["groups"]


def test_a_new_hint_wording_is_read_anew_and_nothing_else(tmp_path, monkeypatch):
    _set(tmp_path, docs=("d1",))
    _plan(tmp_path)
    _run(tmp_path, FakeGateway(), level="line")
    monkeypatch.setattr(tr, "HINT_VERSION", "903-v99")
    gw = FakeGateway()
    _run(tmp_path, gw, level="line")
    prompts = [c[4] for c in gw.calls if c[0] == "chat"]
    assert len(prompts) == 9 and "Read it." not in prompts, "D1, D and D2, nothing else"
    assert not any(c[0] == "recognize" for c in gw.calls)


def test_a_failed_call_is_no_reading_and_is_asked_again(tmp_path):
    _set(tmp_path, docs=("d1",))
    _plan(tmp_path)
    rep, logs = _run(tmp_path, FakeGateway(fail_arm="chat"), level="line")
    assert _arm(rep, "line", "C")["answered"] == 0
    assert _arm(rep, "line", "C")["cer"] == 1.0, "no answer scores as an empty one"
    assert any("vLLM gone" in m for m in logs)
    gw = FakeGateway()
    rep, _ = _run(tmp_path, gw, level="line")
    assert len([c for c in gw.calls if c[0] == "chat"]) == 12
    assert not any(c[0] == "recognize" for c in gw.calls)
    assert _arm(rep, "line", "C")["answered"] == 3


def test_an_engine_that_failed_holds_the_qwen_arms_back(tmp_path):
    _set(tmp_path, docs=("d1",))
    _plan(tmp_path)
    gw = FakeGateway(fail_arm="tr")
    rep, logs = _run(tmp_path, gw, level="line")
    assert not any(c[0] == "chat" for c in gw.calls)
    assert _arm(rep, "line", "A2")["answered"] == 0
    assert _arm(rep, "line", "B")["answered"] == 0
    assert any("engine failed" in m for m in logs)


def test_an_engine_that_answers_other_lines_is_an_error(tmp_path):
    _set(tmp_path, docs=("d1",))
    _plan(tmp_path)
    rep, logs = _run(tmp_path, FakeGateway(short=True), level="line")
    assert _arm(rep, "line", "A1")["answered"] == 0
    assert any("2 lines back for 3 given" in m for m in logs)


# ── page level ───────────────────────────────────────────────────────────────

def test_page_level_segments_once_and_a_line_model_reads_those_lines(tmp_path):
    _set(tmp_path, docs=("d1",))
    _plan(tmp_path)
    gw = FakeGateway()
    rep, _ = _run(tmp_path, gw, level="page")
    assert [c[0] for c in gw.calls].count("segment") == 1
    rec = [c for c in gw.calls if c[0] == "recognize"]
    assert [c[2] for c in rec] == [[list(b) for b in BOXES]] * 2
    assert len([c for c in gw.calls if c[0] == "chat"]) == 12
    assert _arm(rep, "page", "A1")["cer"] == 0.0
    assert _arm(rep, "page", "C")["answered"] == 1
    assert _arm(rep, "page", "D")["cer"] == _arm(rep, "page", "B")["cer"]


def test_a_page_model_reads_the_whole_page_at_the_page_budget(tmp_path):
    root = tmp_path / "pages" / "d1"
    _write_page(root, "p0", list(zip(REFS, BOXES)), size=(3000, 2000))
    _plan(tmp_path, qwen_page="qpage")
    gw = FakeGateway()
    rep, _ = _run(tmp_path, gw, level="page")
    chats = [c for c in gw.calls if c[0] == "chat"]
    assert len(chats) == 4 and {c[1] for c in chats} == {"qpage"}, "C, D1, D and D2"
    assert all(c[2] <= tr.PIXELS["page"] and c[3] == "image/jpeg" and c[5] == 4096 for c in chats)
    hint = "\n".join(tr.fuse_texts({"kraken": r, "trocr": r[:-1]}) for r in REFS)
    sent = [c[4] for c in chats]
    assert tr.hint_prompt("Read the page.", hint) in sent
    assert tr.hint_prompt("Read the page.", "\n".join(REFS)) in sent, "D1: kraken's page"
    assert _arm(rep, "page", "D")["answered"] == 1


def test_both_levels_keep_their_readings_apart(tmp_path):
    _set(tmp_path, docs=("d1",))
    _plan(tmp_path)
    rep, _ = _run(tmp_path, FakeGateway(), level="both")
    assert sorted((g["set"], g["level"]) for g in rep["groups"]) == [("s", "line"), ("s", "page")]
    md = (tmp_path / "run" / "report.md").read_text()
    assert "## s · line" in md and "## s · page" in md


def test_dry_run_reads_nothing(tmp_path, capsys):
    _set(tmp_path)
    _plan(tmp_path)
    called = []
    assert tr.run(_args(tmp_path / "plan.json", tmp_path / "run", dry_run=True),
                  gateway_factory=lambda: called.append(1), log=print) == 0
    assert called == [] and not (tmp_path / "run").exists()
    assert "s: 2 pages, 2 documents, 6 lines" in capsys.readouterr().out


def test_main_says_what_is_wrong_with_the_plan(tmp_path, capsys):
    (tmp_path / "plan.json").write_text(json.dumps({"sets": []}))
    assert tr.main([str(tmp_path / "plan.json"), "--out", str(tmp_path / "r"), "--dry-run"]) == 2
    assert "no sets" in capsys.readouterr().err


# ── the numbers ──────────────────────────────────────────────────────────────

def _item(doc, ref, **texts):
    it = tr.Item("s", "line", f"{doc}/{ref}", doc, ref)
    it.texts = {a: None for a in tr.ARMS} | texts
    return it


def test_corpus_cer_is_edits_over_reference_characters():
    items = [_item("a", "abcd", A1="abcd"), _item("b", "ab", A1="xb")]
    c = tr.corpus(items, "A1")
    assert c["cer"] == round(1 / 6, 4) and c["chars"] == 6
    assert c["wer"] == 0.5
    assert tr.corpus([_item("a", "abc")], "A1")["cer"] == 1.0


def test_whitespace_is_collapsed_case_and_punctuation_are_not():
    assert tr.errors("Dem  Edlen\nHerrn", "Dem Edlen Herrn")[0] == 0
    assert tr.errors("dem Edlen Herrn.", "Dem Edlen Herrn")[0] == 2


def test_the_bootstrap_resamples_documents_and_pairs_the_arms():
    items = [_item(d, "abcdefghij", B="abcdefghij", D="abcdefghiX") for d in "abcdef"]
    bs = tr.bootstrap(items, ("B", "D"), pairs=(("D", "B"),), n=200)
    assert bs["documents"] == 6
    assert bs["cer"]["B"] == [0.0, 0.0] and bs["cer"]["D"] == [0.1, 0.1]
    assert bs["diff"]["D-B"] == {"ci": [0.1, 0.1], "p_better": 0.0}
    assert tr.bootstrap(items[:1], ("B",))["note"].startswith("fewer than two")


def test_the_bootstrap_is_reproducible():
    items = [_item(d, "abcd", B="abXd" if d in "ab" else "abcd") for d in "abcdefgh"]
    assert tr.bootstrap(items, ("B",), n=100) == tr.bootstrap(items, ("B",), n=100)


def test_anchoring_splits_by_whether_the_hint_was_right():
    def it(ref, hint, d):
        x = _item("a", ref, D=d)
        x.hint, x.hints = hint, [hint, hint]
        return x
    items = [it("Herrn", "Herrn", "Herrn"),     # right, kept
             it("Herrn", "Herrn", "Herren"),    # right, broke
             it("Herrn", "Hern", "Hern"),       # wrong, copied
             it("Herrn", "Hern", "Herrn"),      # wrong, fixed
             it("Herrn", "Hern", "Hxrxn")]      # wrong, worse
    s = tr.anchoring(items)["D"]
    assert (s["hint_right"], s["kept"], s["broke"]) == (2, 1, 1)
    assert (s["hint_wrong"], s["copied"], s["fixed"], s["better"], s["worse"]) == (3, 1, 1, 1, 1)
    assert s["copy_rate_when_wrong"] == round(1 / 3, 4)
    assert s["break_rate_when_right"] == 0.5


def test_the_interval_widens_when_documents_differ():
    items = [_item(d, "abcdefghij", B="abcdefghij" if d in "abc" else "XXXXXfghij") for d in "abcdef"]
    lo, hi = tr.bootstrap(items, ("B",), n=300)["cer"]["B"]
    assert lo < 0.25 < hi, "resampling documents must move the corpus CER"


def test_a_segmented_line_with_nothing_to_crop_does_not_hold_the_page(tmp_path):
    _set(tmp_path, docs=("d1",))
    _plan(tmp_path)

    class NoBox(FakeGateway):
        def segment(self, image, name):
            lines = super().segment(image, name)
            return lines + [{"order": 3, "bbox": [500, 500, 600, 510]}]

    gw = NoBox()
    rep, _ = _run(tmp_path, gw, level="page")
    assert len([c for c in gw.calls if c[0] == "chat"]) == 12, "nothing sent for the empty line"
    assert _arm(rep, "page", "C")["answered"] == 1
    gw2 = NoBox()
    _run(tmp_path, gw2, level="page")
    assert gw2.calls == [], "the empty line was recorded, not left to be asked again"


def test_a_long_line_is_fitted_to_the_line_budget(tmp_path):
    big = (0, 100, 2900, 500)
    _write_page(tmp_path / "pages" / "d1", "p0", [("eine lange Zeile", big)], size=(3000, 2000))
    _plan(tmp_path)
    gw = FakeGateway()
    _run(tmp_path, gw, level="line")
    chats = [c for c in gw.calls if c[0] == "chat"]
    assert chats and all(tr.PIXELS["line"] * 0.95 <= c[2] <= tr.PIXELS["line"] for c in chats)


# ── the HTTP calls ───────────────────────────────────────────────────────────

def test_the_gateway_sends_the_lines_the_key_and_the_image():
    import httpx
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path == "/models":
            return httpx.Response(200, json={"models": [{"id": "kr", "engine": "kraken"}]})
        if path == "/recognize":
            return httpx.Response(200, json={"lines": [{"order": 0, "text": "x"}]})
        if path == "/segment":
            return httpx.Response(200, json={"lines": [{"order": 0, "bbox": [0, 0, 1, 1]}]})
        if path == "/v1/chat/completions":
            return httpx.Response(200, json={"choices": [{"message": {"content": "Herrn"},
                                                          "finish_reason": "length"}],
                                             "usage": {"prompt_tokens": 7, "completion_tokens": 2}})
        return httpx.Response(404, text="no")

    gw = tr.Gateway("http://gw/", "k3y", transport=httpx.MockTransport(handler))
    assert list(gw.models()) == ["kr"]
    lines = [{"order": 0, "bbox": [1, 2, 3, 4]}]
    gw.recognize(b"img", "p.jpg", "kr", lines)
    body = seen[-1].content.decode("latin-1")
    assert 'name="lines"' in body and json.dumps(lines) in body and 'name="model"' in body
    assert gw.segment(b"img", "p.jpg") == [{"order": 0, "bbox": [0, 0, 1, 1]}]
    assert 'name="mode"' in seen[-1].content.decode("latin-1")
    out = gw.chat("q", b"\x89PNG", "image/png", "Read it.", 99)
    assert out == {"text": "Herrn", "finish": "length", "prompt_tokens": 7, "completion_tokens": 2}
    sent = json.loads(seen[-1].content)
    assert sent["model"] == "q" and sent["max_tokens"] == 99 and sent["temperature"] == 0.0
    content = sent["messages"][0]["content"]
    assert content[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert content[1] == {"type": "text", "text": "Read it."}
    assert all(r.headers["X-API-Key"] == "k3y" for r in seen)


def test_a_gateway_error_is_raised_with_its_status():
    import httpx
    gw = tr.Gateway("http://gw", None, transport=httpx.MockTransport(
        lambda r: httpx.Response(503, text="vLLM starting")))
    with pytest.raises(RuntimeError, match="503 vLLM starting"):
        gw.recognize(b"img", "p.jpg", "kr", [])


# ── what the vote does ───────────────────────────────────────────────────────

def test_no_merge_takes_the_more_confident_reading_not_the_first():
    """Readings too far apart to blend: the vote takes one verbatim, the most
    confident. Without confidences that is whichever came first (25.11.2026)."""
    far = {"kraken": "Dem Edlen", "trocr": "wolgeborn vnnd vesten herren"}
    modes = tr.Counter()
    assert tr.fuse_texts(far, {"kraken": 0.2, "trocr": 0.9}, modes) == far["trocr"]
    assert modes == tr.Counter({"no-merge:trocr": 1})
    assert tr.fuse_texts(far, {"kraken": 0.9, "trocr": 0.2}) == far["kraken"]


def test_the_modes_say_vote_single_and_empty():
    modes = tr.Counter()
    tr.fuse_texts({"kraken": "Dem Edlen Herrn", "trocr": "Dem Edlen Herm"}, None, modes)
    tr.fuse_texts({"kraken": "Dem Edlen Herrn", "trocr": ""}, None, modes)
    tr.fuse_texts({"kraken": "", "trocr": " "}, None, modes)
    assert modes == tr.Counter({"vote": 1, "single:kraken": 1, "empty": 1})


class ConfidentGateway(FakeGateway):
    """TrOCR reads every line differently from kraken, and is the surer one."""

    def recognize(self, image, name, model, lines):
        res = super().recognize(image, name, model, lines)
        for ln in res["lines"]:
            if model == "tr":
                ln["text"], ln["confidence"] = "ganz andere Wörter hier", 0.9
            else:
                ln["confidence"] = 0.3
        return res


def test_the_hint_and_b_follow_the_engines_confidences(tmp_path):
    _set(tmp_path, docs=("d1",))
    _plan(tmp_path)
    gw = ConfidentGateway()
    rep, _ = _run(tmp_path, gw, level="line")
    hinted = [c[4] for c in gw.calls if c[0] == "chat" and "<reading>" in c[4]]
    # D's hint is the vote, which took TrOCR's reading; D1's is kraken's.
    assert len([p for p in hinted if "ganz andere Wörter hier" in p]) == 3
    assert len(hinted) == 6
    g = rep["groups"][0]
    assert g["fusion"]["B"] == {"no-merge:trocr": 3}
    assert _arm(rep, "line", "B")["cer"] == _arm(rep, "line", "A2")["cer"]
    md = (tmp_path / "run" / "report.md").read_text()
    assert "What the vote did, per fused line: B no-merge:trocr 3" in md


def test_the_run_keeps_fusion_quiet_and_gives_the_log_back(tmp_path):
    from loguru import logger
    seen = []
    sink = logger.add(lambda m: seen.append(m.record["name"]), level="INFO")
    try:
        _set(tmp_path, docs=("d1",))
        _plan(tmp_path)
        _run(tmp_path, ConfidentGateway(), level="line")
        assert "fusion" not in seen
        tr.fuse_texts({"kraken": "Dem Edlen", "trocr": "wolgeborn vnnd vesten herren"})
        assert "fusion" in seen, "the log is back on after the run"
    finally:
        logger.remove(sink)


def test_every_reading_is_compared_with_the_classical_engine_alone():
    """Missiven, 25.11.2026: kraken alone was best, and D2 "better than B" with
    P = 1.0 hid that D2 was worse than kraken."""
    items = [_item(d, "abcdefghij", A1="abcdefghij", B="abcdefghXX", D2="abcdefghiX")
             for d in "abcdef"]
    bs = tr.bootstrap(items, ("A1", "B", "D2"), n=50)
    assert bs["diff"]["D2-B"]["p_better"] == 1.0
    assert bs["diff"]["D2-A1"] == {"ci": [0.1, 0.1], "p_better": 0.0}
    assert {"D-A1", "C-A1", "B-A1", "B3-A1"} <= {f"{x}-{y}" for x, y in tr.PAIRS}


def test_the_anchoring_table_is_one_table(tmp_path):
    _set(tmp_path, docs=("d1",))
    _plan(tmp_path)
    _run(tmp_path, ConfidentGateway(), level="line")
    md = (tmp_path / "run" / "report.md").read_text().splitlines()
    head = next(i for i, ln in enumerate(md) if ln.startswith("| anchoring |"))
    assert md[head + 1].startswith("|---") and md[head + 2].startswith("| D1 |")
    assert md[head + 3].startswith("| D |") and md[head + 4].startswith("| D2 |")
    vote = next(i for i, ln in enumerate(md) if ln.startswith("What the vote did"))
    assert vote < head


# ── the usable line: a reading above 15 % CER is useless (26.11.2026) ───────

@pytest.mark.parametrize("cer, ci, want", [
    (0.334, [0.282, 0.397], "useless"),      # kraken on the Missiven
    (0.12, [0.09, 0.14], "usable"),
    (0.15, [0.15, 0.15], "usable"),          # the line itself is usable
    (0.14, [0.10, 0.19], "undecided"),       # the interval crosses it
    (0.16, [0.14, 0.20], "undecided"),
    (0.16, None, "useless"),                 # one document: the point decides
    (0.15, None, "usable"),
    (None, None, "no reading"),
])
def test_the_verdict_asks_the_whole_interval(cer, ci, want):
    assert tr.verdict(cer, ci) == want


def test_each_arm_counts_the_items_at_or_under_the_line():
    items = [_item("a", "abcdefghij", A1="abcdefghij"),       # 0.0
             _item("b", "abcdefghij", A1="abcdefghiX"),       # 0.1
             _item("c", "abcdefghij", A1="abcdefgXXX"),       # 0.3
             _item("d", "abcdefghij", A1="")]                 # 1.0
    c = tr.corpus(items, "A1")
    assert c["usable_items"] == 2 and c["usable_share"] == 0.5


def test_the_report_gives_each_arm_its_verdict(tmp_path):
    _set(tmp_path, docs=("d1", "d2", "d3"))
    _plan(tmp_path)
    rep, _ = _run(tmp_path, FakeGateway(), level="line")
    assert rep["meta"]["usable_cer"] == 0.15
    a1, a2 = _arm(rep, "line", "A1"), _arm(rep, "line", "A2")
    assert a1["verdict"] == "usable" and a1["usable_share"] == 1.0       # kraken reads every line
    assert a2["cer"] == round(3 / sum(len(r) for r in REFS), 4)
    md = (tmp_path / "run" / "report.md").read_text()
    assert "A reading is usable at a CER of 15% or less" in md
    assert "| A1 | 0.0 | [0.0, 0.0] | usable | 9 (100%) |" in md


def test_an_item_on_the_line_is_usable():
    items = [_item("a", "abcdefghijklmnopqrst", A1="abcdefghijklmnopqXXX")]   # 3/20 = 0.15
    assert tr.corpus(items, "A1")["usable_items"] == 1


def test_the_reports_verdict_uses_the_document_interval():
    """Two clean documents and one bad one: the corpus CER is under the line,
    the documents allow far more — undecided, not usable."""
    items = [_item(d, "abcdefghij", A1=t) for d, t in
             (("a", "abcdefghij"), ("b", "abcdefghij"), ("c", "abcdefXXXX"))]   # 4/30
    for it in items:
        it.texts.update({a: it.texts["A1"] for a in tr.ARMS if a != "A1"})
    rep = tr.report({("s", "page"): items}, {})
    a1 = next(a for a in rep["groups"][0]["arms"] if a["arm"] == "A1")
    assert a1["cer"] < 0.15 and a1["verdict"] == "undecided"


# ── a frozen page set of training-atr-models (build_page_benchmark.py) ──────

import hashlib  # noqa: E402

NAMES = ["0001_034854_f1_a", "0002_034854_f2_b", "0003_041122_f7_c", "0004_041122_f8_d", "0005_099_f1_e"]


def _frozen(tmp: Path, in_draw=NAMES[:4], md5=None) -> Path:
    root = tmp / "german-medieval-v1" / "vlm-pages-test"
    for n in NAMES:
        _write_page(root / "data" / "pages", n, list(zip(REFS, BOXES)))
    draw = root / "pages.jsonl"
    draw.write_text("".join(json.dumps({"image": f"data/pages/{n}.jpg", "text": "x",
                                        "page": f"data/pages/{n}.xml"}) + "\n" for n in in_draw))
    (root / "benchmark.json").write_text(json.dumps({
        "set": "german-medieval-v1", "side": "test", "documents": 2, "draw": "pages.jsonl",
        "draw_md5": md5 or hashlib.md5(draw.read_bytes()).hexdigest()}))
    return root


def test_the_document_is_the_second_field_of_a_transkribus_page_name():
    assert tr.doc_of_name("0001_034854_f1_a.xml", 1) == "034854"
    assert tr.doc_of_name("page7.xml", 1) is None
    assert tr.doc_of_name("x_034854_f1.xml", 1) is None, "field 0 must be the pool index"


def test_a_frozen_set_is_read_through_its_draw_with_documents_from_the_names(tmp_path):
    root = _frozen(tmp_path)
    spec = {"name": "m", "pages": str(root / "data" / "pages"), "doc_field": 1}
    pages = tr.load_set(spec, tmp_path)
    assert [p.key for p in pages] == [f"{n}.xml" for n in NAMES[:4]], "the fifth is not in the draw"
    assert [p.doc for p in pages] == ["034854", "034854", "041122", "041122"]
    assert all(len(p.lines) == 3 for p in pages)
    f = tr.frozen_set(root / "data" / "pages")
    assert (f["set"], f["side"]) == ("german-medieval-v1", "test") and len(f["pages"]) == 4


def test_an_edited_draw_is_refused(tmp_path):
    root = _frozen(tmp_path, md5="0" * 32)
    with pytest.raises(tr.PlanError, match="not the frozen draw"):
        tr.load_set({"name": "m", "pages": str(root / "data" / "pages")}, tmp_path)


def test_without_doc_field_a_frozen_set_is_one_directory_one_document(tmp_path):
    root = _frozen(tmp_path)
    pages = tr.load_set({"name": "m", "pages": str(root / "data" / "pages")}, tmp_path)
    assert {p.doc for p in pages} == {"."}, "one flat directory, one document"


def test_doc_field_must_be_an_index(tmp_path):
    p = tmp_path / "plan.json"
    p.write_text(json.dumps({"sets": [{"name": "a", "pages": "x", "kraken": "k", "trocr": "t",
                                        "qwen": "q", "doc_field": "1"}]}))
    with pytest.raises(tr.PlanError, match="doc_field must be a field index"):
        tr.load_plan(p)


def test_the_report_names_the_frozen_set_it_read(tmp_path):
    root = _frozen(tmp_path)
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"sets": [{"name": "med", "pages": str(root / "data" / "pages"),
                                          "doc_field": 1, "kraken": "kr", "trocr": "tr",
                                          "qwen": "qline"}]}))
    logs = []
    args = tr.build_parser().parse_args([str(plan), "--out", str(tmp_path / "run"), "--level", "line"])
    tr.run(args, gateway_factory=FakeGateway, log=logs.append)
    rep = json.loads((tmp_path / "run" / "report.json").read_text())
    f = rep["meta"]["frozen_sets"]["med"]
    assert (f["set"], f["side"]) == ("german-medieval-v1", "test") and len(f["draw_md5"]) == 32
    assert rep["groups"][0]["documents"] == 2 and rep["groups"][0]["items"] == 12
    assert any("frozen set german-medieval-v1/test" in m and "4 pages in its draw" in m for m in logs)


def test_a_frozen_set_without_doc_field_is_flagged(tmp_path):
    root = _frozen(tmp_path)
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"sets": [{"name": "med", "pages": str(root / "data" / "pages"),
                                          "kraken": "kr", "trocr": "tr", "qwen": "qline"}]}))
    logs = []
    args = tr.build_parser().parse_args([str(plan), "--out", str(tmp_path / "run"), "--level", "line"])
    tr.run(args, gateway_factory=FakeGateway, log=logs.append)
    assert any("no doc_field" in m for m in logs)
    rep = json.loads((tmp_path / "run" / "report.json").read_text())
    assert rep["groups"][0]["documents"] == 1


# ── --report-only reports on the pages the run read ──────────────────────────

def _frozen_plan(tmp_path):
    root = _frozen(tmp_path)
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"sets": [{"name": "med", "pages": str(root / "data" / "pages"),
                                          "doc_field": 1, "kraken": "kr", "trocr": "tr",
                                          "qwen": "qline"}]}))
    return plan


def _read(plan, out, *extra):
    logs = []
    args = tr.build_parser().parse_args([str(plan), "--out", str(out), "--level", "line", *extra])
    tr.run(args, gateway_factory=FakeGateway, log=logs.append)
    return json.loads((out / "report.json").read_text()), logs


def test_a_run_records_the_pages_it_chose(tmp_path):
    plan = _frozen_plan(tmp_path)
    rep, _ = _read(plan, tmp_path / "run", "--max-pages", "2")
    sel = json.loads((tmp_path / "run" / "selection.json").read_text())
    assert sel["max_pages"] == 2 and sel["sets"]["med"] == rep["meta"]["pages"]["med"]
    assert len(sel["sets"]["med"]) == 2


def test_report_only_without_max_pages_reports_on_the_runs_pages(tmp_path):
    plan = _frozen_plan(tmp_path)
    run, _ = _read(plan, tmp_path / "run", "--max-pages", "2")
    again, logs = _read(plan, tmp_path / "run", "--report-only")
    assert again["groups"][0]["items"] == run["groups"][0]["items"] == 6, "2 pages of 3 lines"
    assert again["meta"]["pages"] == run["meta"]["pages"]
    assert any("report-only on the run's 2 pages" in m for m in logs)
    assert not any("have no reading" in m for m in logs)


def test_report_only_with_another_max_pages_says_it_differs(tmp_path):
    plan = _frozen_plan(tmp_path)
    _read(plan, tmp_path / "run", "--max-pages", "2")
    rep, logs = _read(plan, tmp_path / "run", "--report-only", "--max-pages", "4")
    assert rep["groups"][0]["items"] == 12, "an explicit --max-pages still stands"
    assert any("--max-pages 4 chooses 2 page(s) the run did not read" in m for m in logs)
    assert any("6 of 12 items have no reading in any arm" in m for m in logs)


def test_unread_items_are_said_even_without_a_selection(tmp_path):
    """A run directory from before selection.json: the old behaviour, but said."""
    plan = _frozen_plan(tmp_path)
    _read(plan, tmp_path / "run", "--max-pages", "2")
    (tmp_path / "run" / "selection.json").unlink()
    rep, logs = _read(plan, tmp_path / "run", "--report-only")
    assert rep["groups"][0]["items"] == 12
    assert any("6 of 12 items have no reading in any arm" in m for m in logs)


def test_a_selection_naming_a_page_the_set_lacks_is_refused(tmp_path):
    plan = _frozen_plan(tmp_path)
    _read(plan, tmp_path / "run", "--max-pages", "2")
    (tmp_path / "run" / "selection.json").write_text(json.dumps(
        {"max_pages": 2, "sets": {"med": ["gone.xml"]}}))
    with pytest.raises(tr.PlanError, match="not in the set, e.g. gone.xml"):
        _read(plan, tmp_path / "run", "--report-only")


# ── D1: the Qwen with kraken's reading alone; TrOCR optional ─────────────────

def test_d1_is_compared_with_kraken_with_c_and_with_d():
    assert {("D1", "A1"), ("D1", "C"), ("D", "D1")} <= set(tr.PAIRS)
    assert "D1" in tr.READ_ARMS and "D1" in tr.HINT_ARMS and "D1" not in tr.TROCR_ARMS


def test_d1_copying_krakens_right_reading_keeps_it(tmp_path):
    _set(tmp_path, docs=("d1", "d2"))
    _plan(tmp_path)
    rep, _ = _run(tmp_path, FakeGateway(), level="line")
    # The fake copies its hint, and kraken reads every line right here.
    assert _arm(rep, "line", "D1")["cer"] == _arm(rep, "line", "A1")["cer"] == 0.0
    anc = rep["groups"][0]["anchoring"]["D1"]
    assert anc["hint_right"] == 6 and anc["kept"] == 6 and anc["hint_wrong"] == 0
    assert "D1-A1" in rep["groups"][0]["bootstrap"]["diff"]


def test_a_set_without_trocr_reads_a1_c_and_d1_only(tmp_path):
    _set(tmp_path, docs=("d1", "d2"))
    p = tmp_path / "plan.json"
    p.write_text(json.dumps({"sets": [{"name": "s", "pages": "pages", "kraken": "kr",
                                       "qwen": "qline"}]}), encoding="utf-8")
    gw = FakeGateway()
    rep, _ = _run(tmp_path, gw, level="line")
    assert [c[1] for c in gw.calls if c[0] == "recognize"] == ["kr", "kr"], "TrOCR is never called"
    chats = [c[4] for c in gw.calls if c[0] == "chat"]
    assert len(chats) == 12 and chats.count("Read it.") == 6, "C and D1 for six lines"
    assert not any('<reading n="1">' in c for c in chats), "no D2"
    g = rep["groups"][0]
    assert [a["arm"] for a in g["arms"]] == ["A1", "C", "D1"]
    assert set(g["anchoring"]) == {"D1"} and g["fusion"] == {}
    assert set(g["bootstrap"]["diff"]) == {"C-A1", "D1-A1", "D1-C"}
    assert rep["meta"]["sets"]["s"]["trocr"] is None
    md = (tmp_path / "run" / "report.md").read_text()
    assert "| A2 |" not in md and "| D1 |" in md and "What the vote did" not in md


def test_a_set_without_trocr_reads_a_page_with_a_page_model(tmp_path):
    root = tmp_path / "pages" / "d1"
    _write_page(root, "p0", list(zip(REFS, BOXES)), size=(3000, 2000))
    p = tmp_path / "plan.json"
    p.write_text(json.dumps({"sets": [{"name": "s", "pages": "pages", "kraken": "kr",
                                       "qwen": "qline", "qwen_page": "qpage"}]}), encoding="utf-8")
    gw = FakeGateway()
    rep, _ = _run(tmp_path, gw, level="page")
    chats = [c for c in gw.calls if c[0] == "chat"]
    assert len(chats) == 2 and {c[1] for c in chats} == {"qpage"}, "C and D1"
    assert [a["arm"] for a in rep["groups"][0]["arms"]] == ["A1", "C", "D1"]
    assert _arm(rep, "page", "D1")["cer"] == 0.0


def test_trocr_must_be_a_model_id_if_given(tmp_path):
    p = tmp_path / "plan.json"
    p.write_text(json.dumps({"sets": [{"name": "a", "pages": "x", "kraken": "k", "qwen": "q",
                                       "trocr": 3}]}))
    with pytest.raises(tr.PlanError, match="trocr must be a model id"):
        tr.load_plan(p)
    p.write_text(json.dumps({"sets": [{"name": "a", "pages": "x", "kraken": "k", "qwen": "q"}]}))
    assert tr.load_plan(p)[0].get("trocr") is None


def test_an_old_report_keeps_every_arm():
    """A meta from before trocr was optional names it in every set."""
    assert tr.arms_of({"trocr": "tr"}) == tr.ARMS
    assert tr.arms_of({}) == tr.ARMS
    assert tr.arms_of({"trocr": None}) == ("A1", "C", "D1")


def test_d1s_hint_is_krakens_reading_even_when_the_vote_took_trocrs(tmp_path):
    """The vote took TrOCR's wrong reading (no-merge:trocr); kraken's was right.
    D1 copies kraken's, so its hint was right and it kept it."""
    _set(tmp_path, docs=("d1",))
    _plan(tmp_path)
    rep, _ = _run(tmp_path, ConfidentGateway(), level="line")
    anc = rep["groups"][0]["anchoring"]
    assert anc["D1"]["hint_right"] == anc["D1"]["kept"] == 3
    assert anc["D"]["hint_right"] == 0, "D's hint is the vote, and the vote was wrong"


# ── spread: a small sample stands for the set (16.12.2026) ───────────────────

def _pages(docs=10, per=3):
    return [tr.GtPage(set="s", key=f"{d:03d}_{i}.xml", doc=f"d{d:03d}", year=None,
                      xml=Path("x.xml"), image=Path("x.jpg"), lines=[])
            for d in range(docs) for i in range(per)]


def test_a_small_sample_draws_every_document_and_every_page_alike():
    """It used to take the first page of the first documents in sorted order:
    100 of 200 documents, first pages only, and D1 read 0.132 there against
    0.191 on the whole draw (#903)."""
    from collections import Counter
    pages = _pages()
    docs, pos = Counter(), Counter()
    runs = 400
    for seed in range(runs):
        for p in tr.spread(pages, 5, seed=seed):
            docs[p.doc] += 1
            pos[p.key.split("_")[1]] += 1
    assert set(docs) == {f"d{d:03d}" for d in range(10)}
    assert all(0.4 < c / runs < 0.6 for c in docs.values()), docs      # 5 of 10: 0.5 each
    assert all(0.28 < c / (5 * runs) < 0.39 for c in pos.values()), pos  # 1 of 3 positions


def test_a_sample_is_one_page_per_document_before_a_second():
    got = tr.spread(_pages(), 15, seed=1)
    per = [sum(p.doc == f"d{d:03d}" for p in got) for d in range(10)]
    assert sorted(per) == [1] * 5 + [2] * 5
    assert len({p.key for p in got}) == 15


def test_the_sample_is_seeded_and_sorted():
    pages = _pages()
    a = tr.spread(pages, 5)
    assert a == tr.spread(list(reversed(pages)), 5), "the input order does not matter"
    assert [p.key for p in a] == sorted(p.key for p in a)
    assert any(tr.spread(pages, 5, seed=s) != a for s in range(1, 5))
    assert tr.spread(pages, None) == pages and tr.spread(pages, 99) == pages
