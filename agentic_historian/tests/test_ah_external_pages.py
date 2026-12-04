"""An external model reads sample pages of a Bern volume on their own lines.

Offline: what is sampled, what the prompt carries, how an answer is taken or
refused, what it costs, how it is scored, and the MCP argv for the step.
"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

from ruemlang import external_pages as ep  # noqa: E402
from ruemlang import transkribus_pages as tp  # noqa: E402


def _page(nr, status="IN_PROGRESS", lines=20):
    return SimpleNamespace(page_nr=nr, status=status, nr_lines=lines)


def _hist(*texts):
    """Versions newest first; ``texts`` oldest first as (status, transcribed_lines)."""
    return [{"tsId": i, "status": s, "transcribed_lines": n, "url": f"u{i}",
             "toolName": "" if s in ("DONE", "FINAL") else "TrHtr recognition"}
            for i, (s, n) in reversed(list(enumerate(texts)))]


def test_the_sample_measures_corrected_pages_and_reads_untouched_ones():
    pages = [_page(1, "DONE"), _page(2, "DONE"), _page(3), _page(4), _page(5), _page(6, lines=0),
             _page(7, "FINAL")]
    history = {
        1: _hist(("IN_PROGRESS", 20), ("DONE", 20)),       # HTR, then corrected: eval
        2: _hist(("DONE", 20)),                            # typed from scratch: nothing to send
        3: _hist(("IN_PROGRESS", 20)),                     # untouched HTR: random
        4: [{"tsId": 1, "status": "IN_PROGRESS", "transcribed_lines": 20, "toolName": ""},
            {"tsId": 0, "status": "IN_PROGRESS", "transcribed_lines": 20, "toolName": "TrHtr"}],
           # a person saved over the HTR: never
        5: _hist(),                                        # lines, no text yet: random
        6: _hist(("IN_PROGRESS", 0)),                      # no lines to write into: never
        7: _hist(("IN_PROGRESS", 20), ("FINAL", 20)),      # FINAL counts as corrected
    }
    s = ep.choose_sample(pages, history, eval_n=10, random_n=40, seed=1,
                         first_text_version=tp.first_text_version)
    assert s["eval"] == [1, 7] and s["random"] == [3, 5]
    assert (s["eval_pool"], s["random_pool"]) == (2, 2)
    many = [_page(i) for i in range(100)]
    hist = {i: _hist(("IN_PROGRESS", 20)) for i in range(100)}
    a = ep.choose_sample(many, hist, eval_n=10, random_n=40, seed=1528,
                         first_text_version=tp.first_text_version)
    b = ep.choose_sample(many, hist, eval_n=10, random_n=40, seed=1528,
                         first_text_version=tp.first_text_version)
    assert a == b and len(a["random"]) == 40 and a["random"] == sorted(a["random"])


def test_the_prompt_numbers_the_recognition_and_keeps_the_json_braces():
    from external_atr import load_prompt
    tpl, _ = load_prompt("bern_1528_lines_v1.md")
    p = ep.build_prompt(tpl, ["Item die von", "", "Bern  "])
    assert "1: Item die von\n2: \n3: Bern" in p
    assert "exactly 3 strings" in p and '{"lines": [...]}' in p
    assert "{n_lines}" not in p and "{machine_lines}" not in p


def test_an_answer_is_taken_only_with_one_reading_per_line():
    assert ep.parse_lines_answer('{"lines": ["a", "b"]}', 2) == (["a", "b"], "")
    assert ep.parse_lines_answer('```json\n{"lines": ["a", "b"]}\n```', 2) == (["a", "b"], "")
    lines, problem = ep.parse_lines_answer('{"lines": ["a"]}', 2)
    assert lines == ["a"] and problem == "1 line(s) for 2"
    assert ep.parse_lines_answer("Item die von Bern", 1) == (None, "not JSON")
    assert ep.parse_lines_answer('{"text": "x"}', 1)[1] == "no list of strings under 'lines'"


def test_the_spend_is_priced_and_capped():
    s = ep.Spend(usd_in=4.0, usd_out=20.0, max_usd=0.11)
    assert s.cost(1_000_000, 0) == 4.0 and s.cost(0, 1_000_000) == 20.0
    s.add(3000, 2000)                                   # 0.012 + 0.04
    assert round(s.usd, 4) == 0.052 and round(s.per_page(), 4) == 0.052
    assert s.room_for(s.per_page()) and not s.room_for(2 * s.per_page())
    assert "1 page(s), 3,000 + 2,000 tokens, 0.052 USD" in s.line()


def test_a_page_is_scored_against_the_corrected_text_beside_its_recognition():
    gt = ["Item die von Bern / sind", "komen"]
    row = ep.score_page(gt, ["Item dic von Bern sind", "kome"], ["Item die von Bern / sind", "komen"])
    assert row["cer_model"] == 0.0 and row["cer_machine"] > 0
    assert row["cer_machine_norm"] < row["cer_machine"], "the virgule is notation"
    s = ep.summarise([{**row}, {"gt_chars": 10, "cer_model": 0.5, "cer_machine": 0.5,
                                 "cer_model_norm": 0.5, "cer_machine_norm": 0.5}])
    assert s["pages"] == 2 and 0 < s["cer_model"] < 0.5


def test_the_report_says_what_was_measured_and_spent():
    sample = {"eval": [12], "random": [300], "eval_pool": 130, "random_pool": 562, "seed": 1528}
    rows = [{"page": 12, "kind": "eval", "lines": 2, "cer_model": 0.05, "cer_machine": 0.2,
             "cer_model_norm": 0.03, "cer_machine_norm": 0.15, "gt_chars": 100,
             "prompt_tokens": 3000, "completion_tokens": 900, "usd": 0.03},
            {"page": 300, "kind": "random", "lines": 30, "prompt_tokens": 3100,
             "completion_tokens": 1000, "usd": 0.032}]
    spend = ep.Spend()
    spend.add(6100, 1900)
    md = ep.format_report({"title": "A_V_1447", "model": "gemini-4-carbon", "prompt": "p@x",
                           "reasoning": "low"}, sample, rows, spend, {300: "posted"})
    assert "1 of 130 corrected pages, 1 of 562 untouched pages" in md
    assert "| CER | 5.0 % | 20.0 % |" in md and "| 300 | random | 30 |" in md and "posted" in md


def test_the_mcp_step_external_builds_its_argv():
    from mcp_atr import transkribus as mt

    argv = mt.pipeline_argv("external", "bern-carbon-1447", doc="13922579",
                            external_model="gemini-4-carbon", external_reasoning="low", limit=2)
    assert argv[2] == "external" and "--doc" in argv and "13922579" in argv
    assert argv[argv.index("--external-model") + 1] == "gemini-4-carbon"
    assert argv[argv.index("--limit") + 1] == "2" and "--upload" not in argv
    assert "--upload" in mt.pipeline_argv("external", "r", doc="1", external_model="m", upload=True)
    with pytest.raises(mt.JobError, match="external_model"):
        mt.pipeline_argv("external", "r", doc="1", external_model="a,b")
    with pytest.raises(mt.JobError):
        mt.pipeline_argv("external", "r", doc="1")


def test_the_cli_knows_the_step():
    from ruemlang import pipeline

    args = pipeline.build_parser().parse_args(
        ["external", "--out", "x", "--collection", "2313234", "--doc", "13922579",
         "--external-model", "gemini-4-carbon"])
    assert (args.eval_pages, args.random_pages, args.seed, args.max_usd) == (10, 40, 1528, 5.0)
    assert args.title_prefix == "A_V_14" and not args.upload and args.func is ep.run


# ── the whole step, offline ─────────────────────────────────────────────────

XML = """<?xml version="1.0" encoding="UTF-8"?>
<PcGts xmlns="http://schema.primaresearch.org/PAGE/gts/pagecontent/2013-07-15"><Page imageFilename="x.jpg" imageWidth="100" imageHeight="100"><TextRegion id="r1"><Coords points="0,0 100,0 100,100 0,100"/>
<TextLine id="l1"><Coords points="0,0 100,0 100,10 0,10"/><TextEquiv><Unicode>{a}</Unicode></TextEquiv></TextLine>
<TextLine id="l2"><Coords points="0,20 100,20 100,30 0,30"/><TextEquiv><Unicode>{b}</Unicode></TextEquiv></TextLine>
</TextRegion></Page></PcGts>"""


class _Resp:
    def __init__(self, text):
        self.status_code, self.text = 200, text


class _Client:
    """The chat API: answers every page with two lines; counts the calls."""

    def __init__(self, answer='{"lines": ["Item die von", "Bern / sind"]}'):
        self.calls, self.answer, self.answers = 0, answer, []
        self.completion_tokens = 500
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **body):
        self.calls += 1
        assert "1: " in body["messages"][0]["content"][0]["text"], "the recognition is in the prompt"
        assert "korrigiert" not in body["messages"][0]["content"][0]["text"]
        msg = SimpleNamespace(content=self.answers.pop(0) if self.answers else self.answer)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="stop")],
                               usage=SimpleNamespace(prompt_tokens=3000, completion_tokens=self.completion_tokens))


def _fake_world(monkeypatch, tmp_path, *, title="A_V_1447_Bd_76_Schlussredaktion"):
    import external_atr
    from ruemlang import pipeline as pl

    pages = [SimpleNamespace(page_nr=n, status=s, nr_lines=2, doc_title=title, image_url=f"img{n}",
                             xml_url=f"cur{n}", docid=7, key=f"doc7_p{n:04d}")
             for n, s in ((1, "DONE"), (2, "IN_PROGRESS"), (3, "IN_PROGRESS"))]
    history = {1: _hist(("IN_PROGRESS", 2), ("DONE", 2)), 2: _hist(("IN_PROGRESS", 2)),
               3: _hist(("IN_PROGRESS", 2))}
    texts = {"u0": XML.format(a="Item dic von", b="Bern sind"),            # p1 HTR (sent)
             "cur1": XML.format(a="Item die von", b="Bern / sind korrigiert"),  # p1 DONE (never sent)
             "u1": XML.format(a="x", b="y")}
    for n in (2, 3):
        texts[f"u0_{n}"] = XML.format(a="Itm de", b="Brn")
    hist = {1: history[1], 2: [{**history[2][0], "url": "u0_2"}], 3: [{**history[3][0], "url": "u0_3"}]}
    posted = []
    monkeypatch.setattr(pl, "_login", lambda: SimpleNamespace(get=lambda url, **kw: _Resp(texts[url])))
    monkeypatch.setattr(tp, "pages_of_document", lambda ts, c, d: pages)
    monkeypatch.setattr(tp, "transcript_history", lambda ts, c, d: hist)
    monkeypatch.setattr(tp, "download_image", lambda ts, p, dest: Path(dest).write_bytes(b"img"))
    monkeypatch.setattr(tp, "post_pagexml", lambda ts, c, d, nr, xml, **kw: posted.append((nr, xml, kw)) or {})
    monkeypatch.setattr(pl, "_prepare_image", lambda src, d: (src, 1.0))
    monkeypatch.setattr(external_atr, "preflight",
                        lambda m: SimpleNamespace(line=f"{m}: served", refused=False))
    monkeypatch.setattr(external_atr, "_image_url", lambda p: "data:image/jpeg;base64,")
    client = _Client()
    import openai
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: client)
    return client, posted


def _args(tmp_path, **kw):
    from ruemlang import pipeline
    argv = ["external", "--out", str(tmp_path / "run"), "--collection", "2313234", "--doc", "7",
            "--external-model", "gemini-4-carbon", "--workers", "1"]
    for k, v in kw.items():
        argv += [f"--{k.replace('_', '-')}"] + ([] if v is True else [str(v)])
    return pipeline.build_parser().parse_args(argv)


def test_the_step_reads_scores_builds_and_posts_only_when_asked(tmp_path, monkeypatch):
    client, posted = _fake_world(monkeypatch, tmp_path)
    assert ep.run(_args(tmp_path)) == 0
    root = tmp_path / "run"
    report = json.loads((root / "report.json").read_text())
    assert report["sample"]["eval"] == [1] and report["sample"]["random"] == [2, 3]
    assert report["summary"]["cer_model"] == 0.0 or report["summary"]["cer_model"] < report["summary"]["cer_machine"]
    assert client.calls == 3 and report["spend"]["usd"] == round(3 * (3000 * 4 + 500 * 20) / 1e6, 4)
    assert (root / "doc7_p0002" / "out.xml").exists() and not posted, "dry run: built, not posted"
    assert "Item die von" in (root / "doc7_p0002" / "out.xml").read_text()

    assert ep.run(_args(tmp_path, upload=True)) == 0
    assert client.calls == 3, "resumed: nothing read twice"
    assert [nr for nr, _, _ in posted] == [2, 3]
    assert posted[0][2]["status"] == "IN_PROGRESS" and posted[0][2]["parent_ts"] == 0
    assert posted[0][2]["tool_name"] == ep.TOOL_NAME


def test_a_page_edited_since_it_was_read_is_not_overwritten(tmp_path, monkeypatch):
    client, posted = _fake_world(monkeypatch, tmp_path)
    ep.run(_args(tmp_path))
    newer = {1: _hist(("IN_PROGRESS", 2), ("DONE", 2)),
             2: [{"tsId": 99, "status": "IN_PROGRESS", "transcribed_lines": 2, "url": "x"}],
             3: [{"tsId": 0, "status": "IN_PROGRESS", "transcribed_lines": 2, "url": "u0_3"}]}
    monkeypatch.setattr(tp, "transcript_history", lambda ts, c, d: newer)
    ep.run(_args(tmp_path, upload=True))
    assert [nr for nr, _, _ in posted] == [3]
    assert "newer than the one read" in json.loads((tmp_path / "run" / "report.json").read_text())["uploads"]["2"]


def test_a_wrong_line_count_is_kept_but_never_posted(tmp_path, monkeypatch):
    client, posted = _fake_world(monkeypatch, tmp_path)
    client.answer = '{"lines": ["nur eine Zeile"]}'
    ep.run(_args(tmp_path, upload=True))
    assert not posted and not (tmp_path / "run" / "doc7_p0002" / "out.xml").exists()
    assert "1 line(s) for 2" in (tmp_path / "run" / "report.md").read_text()


def test_the_prints_and_validation_sets_are_refused(tmp_path, monkeypatch):
    _fake_world(monkeypatch, tmp_path, title="TRAINING_VALIDATION_SET_Bern_Reformation_Hertwig")
    with pytest.raises(SystemExit, match="A_V_14"):
        ep.run(_args(tmp_path))


def test_the_cap_stops_before_the_next_page(tmp_path, monkeypatch):
    client, _ = _fake_world(monkeypatch, tmp_path)
    ep.run(_args(tmp_path, max_usd=0.03))                  # one page costs 0.022
    assert client.calls == 1
    assert json.loads((tmp_path / "run" / "report.json").read_text())["stopped_by_cap"]


def test_a_second_machine_reading_is_no_edit():
    """30.11.2026: our October re-read of A V 1447 is a second machine version;
    the first rule counted those 544 pages as edited and drew from 51."""
    pages = [_page(1), _page(2)]
    history = {
        1: [{"tsId": 2, "transcribed_lines": 20, "toolName": "agentic_historian ruemlang"},
            {"tsId": 1, "transcribed_lines": 20, "toolName": "TrHtr recognition"}],
        2: [{"tsId": 2, "transcribed_lines": 20, "toolName": ""},
            {"tsId": 1, "transcribed_lines": 20, "toolName": "agentic_historian ruemlang"}],
    }
    s = ep.choose_sample(pages, history, eval_n=10, random_n=40, seed=1,
                         first_text_version=tp.first_text_version)
    assert s["random"] == [1] and s["rule"] == ep.RANDOM_RULE
    for name in ("TrHtr recognition 2.41.0 - Model: 51170", "PyLaia decoding 2.49.0",
                 "agentic_historian ruemlang", "agentic_historian external"):
        assert ep.MACHINE_TOOL.search(name), name
    for name in ("", "Transkribus Lite", "Transkribus Expert Client", "Tobias"):
        assert not ep.MACHINE_TOOL.search(name), "unknown counts as a person"


def test_an_old_sample_is_filled_up_by_the_new_rule_keeping_what_was_read():
    """Schöni, 30.11.2026: the first rule found 5 random pages and all 5 were read."""
    old = {"eval": [8], "random": [17, 19, 24, 25, 331], "random_pool": 5, "seed": 1528}
    fresh = {"eval": [8], "random": [9, 10], "random_pool": 51,
             "random_order": [10, 9, 17, 40, 41, 42, 43]}
    new = ep.redraw_random(old, fresh, {17, 19, 24, 25, 331}, random_n=8)
    assert new["eval"] == [8] and new["rule"] == ep.RANDOM_RULE
    assert new["random"] == [9, 10, 17, 19, 24, 25, 40, 331], "the five read, then the draw order"
    assert new["kept_from_first_rule"] == [17, 19, 24, 25, 331] and new["random_pool"] == 51
    unread = ep.redraw_random(old, fresh, set(), random_n=3)
    assert unread["random"] == [9, 10, 17]
    assert ep.redraw_random(new, fresh, set(), random_n=40) == new


def test_more_random_pages_keep_the_first_ones():
    """The draw order is a prefix: asking for 40 after 5 adds pages, never swaps them."""
    pages = [_page(i) for i in range(100)]
    hist = {i: _hist(("IN_PROGRESS", 20)) for i in range(100)}
    five = ep.choose_sample(pages, hist, eval_n=0, random_n=5, seed=1528,
                            first_text_version=tp.first_text_version)
    forty = ep.choose_sample(pages, hist, eval_n=0, random_n=40, seed=1528,
                             first_text_version=tp.first_text_version)
    assert set(five["random"]) <= set(forty["random"])


def test_a_wrong_line_count_is_asked_again_once(tmp_path, monkeypatch):
    client, posted = _fake_world(monkeypatch, tmp_path)
    client.answers = ['{"lines": ["eine"]}']               # page 1 first answer: one line short
    ep.run(_args(tmp_path))
    rec = json.loads((tmp_path / "run" / "doc7_p0001" / "reading.json").read_text())
    assert rec["retried"] and rec["problem"] == "" and rec["prompt_tokens"] == 6000
    assert client.calls == 4, "three pages, one asked twice"


# ── v2: lines the segmentation missed (Variante 1), and the print (A/B) ─────

def test_v2_lets_a_missed_line_ride_along_and_says_where():
    from external_atr import load_prompt
    tpl, _ = load_prompt(ep.DEFAULT_PROMPT)
    assert ep.DEFAULT_PROMPT == "bern_1528_lines_v2.md"
    p = ep.build_prompt(tpl, ["a", "b"])
    assert "lines_with_extra_text" in p and " ‖ " in p and "exactly 2 strings" in p
    content = '{"lines": ["a ‖ a2", "b"], "lines_with_extra_text": [1, 7, "x"]}'
    assert ep.parse_lines_answer(content, 2) == (["a ‖ a2", "b"], "")
    assert ep.extra_text_lines(content, 2) == [1], "only valid line numbers"
    assert ep.extra_text_lines('{"lines": []}', 2) == [] and ep.extra_text_lines("x", 2) == []


def test_the_print_passage_is_found_from_the_machine_text_and_bounded():
    from ruemlang import textalign
    filler = " ".join(f"wort{i}" for i in range(3000))
    text = ("[Druck 1528 S. 20]\n" + filler + " Die erste Schlußred vnd der selben gründ "
            "hat Berchtoldus Haller eroffnet vnd geredt " + filler)
    ref = textalign.Reference(text)
    passage, where = ep.print_passage(ref, ["Die erst schlusred vnd der selben grund",
                                            "hat berchtoldus haller eroffnet vnd"])
    assert where["found"] and "Berchtoldus Haller" in passage
    assert len(passage) <= ep.PRINT_MAX_CHARS
    none, where = ep.print_passage(ref, ["ganz anderer text ohne treffer hier"])
    assert none == "" and where == {"found": False}
    from external_atr import load_prompt
    tpl, _ = load_prompt("bern_1528_lines_print_v1.md")
    assert "Berchtoldus Haller" in ep.build_prompt(tpl, ["x"], passage)
    assert "no matching passage" in ep.build_prompt(tpl, ["x"], "")


def test_a_page_with_a_missed_line_is_posted_with_a_note(tmp_path, monkeypatch):
    client, posted = _fake_world(monkeypatch, tmp_path)
    client.answer = '{"lines": ["Item die von ‖ und mer", "Bern / sind"], "lines_with_extra_text": [1]}'
    ep.run(_args(tmp_path, upload=True))
    assert posted and posted[0][2]["note"].startswith("Segmentierung prüfen: Zeile(n) 1 enthalten nach ‖")
    assert "‖ in line(s) 1" in (tmp_path / "run" / "report.md").read_text()


def test_a_print_prompt_sends_the_located_passage(tmp_path, monkeypatch):
    client, _ = _fake_world(monkeypatch, tmp_path)
    ref = tmp_path / "druck.txt"
    ref.write_text("[Druck 1528 S. 5]\n" + " ".join(f"w{i}" for i in range(500))
                   + " Itm de Brn Item dic von Bern sind " + " ".join(f"v{i}" for i in range(500)),
                   encoding="utf-8")
    seen = []
    orig = client._create

    def spy(**body):
        seen.append(body["messages"][0]["content"][0]["text"])
        return orig(**body)

    client.chat.completions.create = spy
    ep.run(_args(tmp_path, external_prompt="bern_1528_lines_print_v1.md", print_reference=ref))
    assert any("Item dic von Bern sind" in t for t in seen), "the passage found from the HTR"
    rec = json.loads((tmp_path / "run" / "doc7_p0001" / "reading.json").read_text())
    assert rec["print"]["found"] is True


# ── 1.12.2026: examples from the same volume, named pages, review.html ──────

def test_examples_never_come_from_the_page_read_and_show_the_differences():
    pages = {10: (["Item dic von", "Bern"], ["Item die von", "Bern"]),
             12: (["vnd gsagt", "das"], ["vnnd gesagt", "das"]),
             40: (["fern", "x"], ["ferne", "y"])}
    ex = ep.example_pairs(pages, exclude=10)
    assert "Item dic von" not in ex, "the page being read lends nothing"
    assert "vnd gsagt  →  vnnd gesagt" in ex and "das  →  das" not in ex
    assert ep.example_pairs(pages, exclude=10, n_pages=1).count("→") == 1, "the nearest page only"
    assert ep.example_pairs({5: (["a", "b"], ["a"])}, exclude=1) == "", "lines that do not line up"


def test_an_examples_prompt_sends_pairs_from_the_other_measured_pages(tmp_path, monkeypatch):
    client, _ = _fake_world(monkeypatch, tmp_path)
    seen = []
    orig = client._create
    client.chat.completions.create = lambda **b: seen.append(b["messages"][0]["content"][0]["text"]) or orig(**b)
    ep.run(_args(tmp_path, external_prompt="bern_1528_lines_examples_v1.md"))
    assert seen and all("{examples}" not in t for t in seen)
    own = [t for t in seen if "1: Item dic von" in t]
    others = [t for t in seen if "1: Itm de" in t]
    assert own and all("korrigiert" not in t for t in own), "the measured page never sees its answer"
    assert others and all("Bern sind  →  Bern / sind korrigiert" in t for t in others)


def test_named_pages_are_read_exactly_and_nothing_is_measured(tmp_path, monkeypatch):
    client, posted = _fake_world(monkeypatch, tmp_path)
    ep.run(_args(tmp_path, pages="1-3", upload=True))
    s = json.loads((tmp_path / "run" / "sample.json").read_text())
    assert s["eval"] == [] and s["random"] == [2, 3], "page 1 is corrected: left out"
    assert sorted(nr for nr, _, _ in posted) == [2, 3] and client.calls == 2


def test_the_review_page_shows_each_reading_and_collects_the_unticked(tmp_path, monkeypatch):
    client, _ = _fake_world(monkeypatch, tmp_path)
    client.answers = ['{"lines": ["Item die von ‖ mer", "Bern / sind"], "lines_with_extra_text": [1]}']
    ep.run(_args(tmp_path))
    page = (tmp_path / "run" / "review.html").read_text()
    assert page.startswith("<!doctype html>") and "Seite 1" in page and "Seite 3" in page
    assert "<ins>" in page and "class='flag'" in page, "changes and the ‖ line are marked"
    assert "Modell gegen den korrigierten Text" in page, "the measured page shows the DONE text"
    assert page.count("class='up'") == 2 and "id='off'" in page, "one box per page that may be posted"
    assert "<script src" not in page and "<link" not in page, "self-contained: nothing fetched"


def test_diff_marks_removed_and_added_text():
    from ruemlang import review_html
    assert review_html.diff_html("Bern sind", "Bern / sind") == "Bern <ins>/ </ins>sind"
    assert review_html.diff_html("dic", "die") == "di<del>c</del><ins>e</ins>"
    assert review_html.diff_html("<a>", "<b>") == "&lt;<del>a</del><ins>b</ins>&gt;"


# ── a Claude model reads the same pages (Fable on Cyro, 1.12.2026) ──────────

class _Stream:
    def __init__(self, msg):
        self.msg = msg

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return self.msg


class _ClaudeClient:
    """Anthropic's messages API: two lines a page, the request kept."""

    def __init__(self, answer='{"lines": ["Item die von", "Bern / sind"]}', stop="end_turn"):
        self.bodies, self.answer, self.stop = [], answer, stop
        self.messages = SimpleNamespace(stream=self._stream)

    def _stream(self, **body):
        self.bodies.append(body)
        text = [SimpleNamespace(type="thinking", thinking=""),
                SimpleNamespace(type="text", text=self.answer)] if self.answer else []
        return _Stream(SimpleNamespace(
            content=text, stop_reason=self.stop, model=body["model"],
            usage=SimpleNamespace(input_tokens=2000, output_tokens=1000)))


def _claude_world(monkeypatch, tmp_path, **kw):
    import anthropic
    import external_atr

    _, posted = _fake_world(monkeypatch, tmp_path)
    claude = _ClaudeClient(**kw)
    monkeypatch.setattr(anthropic, "Anthropic", lambda **k: claude)
    monkeypatch.setattr(external_atr, "_image_b64", lambda p: ("AAAA", "image/jpeg"))
    return claude, posted


def test_a_claude_model_reads_at_anthropics_api_priced_as_itself(tmp_path, monkeypatch):
    claude, posted = _claude_world(monkeypatch, tmp_path)
    assert ep.run(_args(tmp_path, external_model="claude-fable-5-2")) == 0
    body = claude.bodies[0]
    assert body["output_config"]["format"]["schema"]["additionalProperties"] is False
    assert body["output_config"]["effort"] == "low", "the step's thinking level is Claude's effort"
    assert "thinking" not in body and "fallbacks" not in body
    assert [c["type"] for c in body["messages"][0]["content"]] == ["image", "text"]
    assert "1: " in body["messages"][0]["content"][1]["text"]
    report = json.loads((tmp_path / "run" / "report.json").read_text())
    assert report["spend"]["usd_in_per_m"] == 8.0 and report["spend"]["usd_out_per_m"] == 40.0
    assert report["spend"]["usd"] == round(3 * (2000 * 8 + 1000 * 40) / 1e6, 4)
    rec = json.loads((tmp_path / "run" / "doc7_p0002" / "reading.json").read_text())
    assert rec["lines"] == ["Item die von", "Bern / sind"] and rec["finish_reason"] == "stop"
    assert rec["served_by"] == "claude-fable-5-2" and not rec["problem"]


def test_a_refused_page_is_a_problem_and_never_posted(tmp_path, monkeypatch):
    claude, posted = _claude_world(monkeypatch, tmp_path, answer="", stop="refusal")
    ep.run(_args(tmp_path, external_model="claude-fable-5-2", upload=True))
    assert not posted
    rec = json.loads((tmp_path / "run" / "doc7_p0002" / "reading.json").read_text())
    assert rec["problem"] == "not JSON" and rec["finish_reason"] == "refusal"


def test_an_effort_claude_does_not_know_is_refused(tmp_path, monkeypatch):
    _claude_world(monkeypatch, tmp_path)
    with pytest.raises(SystemExit, match="no effort"):
        ep.run(_args(tmp_path, external_model="claude-fable-5-2", external_reasoning="minimal"))


def test_prices_follow_the_model_unless_given():
    assert ep.prices("gemini-4-carbon", None, None) == (ep.DEFAULT_USD_IN, ep.DEFAULT_USD_OUT)
    assert ep.prices("claude-fable-5-2", None, None) == (8.0, 40.0)
    assert ep.prices("claude-fable-5-2", 1.0, None) == (1.0, 40.0)


def test_a_second_model_is_given_the_recognition_not_the_first_models_reading():
    """Cyro p55–66 carried a Carbon version on top of kraken's when Fable came."""
    versions = [{"tsId": 3, "toolName": "agentic_historian external", "url": "carbon"},
                {"tsId": 2, "toolName": "agentic_historian ruemlang", "url": "kraken"},
                {"tsId": 1, "toolName": "TrHtr recognition", "url": "htr"}]
    assert ep.base_version(versions)["tsId"] == 2
    assert ep.base_version(versions[:1]) is None
    assert ep.base_version([]) is None


def test_a_page_with_an_earlier_external_reading_is_read_but_not_overwritten(tmp_path, monkeypatch):
    client, posted = _fake_world(monkeypatch, tmp_path)
    hist = tp.transcript_history(None, 0, 0)
    for n in (2, 3):
        hist[n] = [{"tsId": 50 + n, "status": "IN_PROGRESS", "transcribed_lines": 2,
                    "url": "u1", "toolName": ep.TOOL_NAME}] + hist[n]
    ep.run(_args(tmp_path, pages="2-3", upload=True))
    rec = json.loads((tmp_path / "run" / "doc7_p0002" / "reading.json").read_text())
    assert rec["machine_ts"] == 0, "built on the recognition below the earlier reading"
    assert not posted, "the earlier reading is newer than the version read"


# ── offline: Transkribus down (3.12.2026), page folders already in the run ──

def test_offline_reads_the_page_folders_and_asks_no_transkribus(tmp_path, monkeypatch):
    client, posted = _fake_world(monkeypatch, tmp_path)
    from ruemlang import pipeline as pl
    monkeypatch.setattr(pl, "_login", lambda: (_ for _ in ()).throw(AssertionError("no login offline")))
    root = tmp_path / "run"
    for nr in (70, 71):
        d = root / f"doc7_p{nr:04d}"
        d.mkdir(parents=True)
        (d / "page.json").write_text(json.dumps({**vars(_page(nr, "NEW", 2)), "colid": 1, "docid": 7,
                                                 "doc_title": "A_V_1444_Bd_73_Cyro", "page_id": nr,
                                                 "image_url": "x", "width": 2479, "height": 3508,
                                                 "ts_id": None, "nr_regions": 1, "nr_words": 0,
                                                 "xml_url": None}))
        (d / "machine.xml").write_text(XML.format(a="Itm de", b="Brn"))
        (d / "image.orig").write_bytes(b"img")
    (root / "doc7_p0072").mkdir()                           # no machine.xml: not read
    assert ep.run(_args(tmp_path, offline=True)) == 0
    assert client.calls == 2 and not posted
    assert (root / "doc7_p0070" / "out.xml").exists()
    s = json.loads((root / "sample.json").read_text())
    assert s["random"] == [70, 71] and s["eval"] == []
    with pytest.raises(SystemExit, match="posts nothing"):
        ep.run(_args(tmp_path, offline=True, upload=True))


def test_the_mcp_offline_steps_build_their_argv():
    from mcp_atr import transkribus as t
    a = t.pipeline_argv("external-offline", "cyro-offline", doc="13922519",
                        external_model="gemini-4-carbon", limit=3)
    assert a[2] == "external" and "--offline" in a and "--upload" not in a and a[-2:] == ["--limit", "3"]
    b = t.pipeline_argv("handoff-pull", "cyro-offline", pages="67-80")
    assert b[2] == "handoff" and b[-3:] == ["--pages", "67-80", "--pull"]


def test_an_empty_answer_is_asked_once_more_and_then_left(tmp_path, monkeypatch):
    """4.12.2026: 8 of 72 Cyro pages came back with 0 output tokens."""
    client, posted = _fake_world(monkeypatch, tmp_path)
    client.answers = ["", ""]                 # pages 2 and 3: nothing the first time
    client.completion_tokens = 0
    ep.run(_args(tmp_path, pages="2-3"))
    client.completion_tokens = 500
    rec = json.loads((tmp_path / "run" / "doc7_p0002" / "reading.json").read_text())
    assert rec["problem"] == "not JSON"
    calls = client.calls
    ep.run(_args(tmp_path, pages="2-3"))
    assert client.calls == calls, "without --retry-empty nothing is asked again"
    ep.run(_args(tmp_path, pages="2-3", retry_empty=True))
    assert client.calls == calls + 2
    rec = json.loads((tmp_path / "run" / "doc7_p0002" / "reading.json").read_text())
    assert rec["lines"] == ["Item die von", "Bern / sind"]
    assert (tmp_path / "run" / "doc7_p0002" / "reading.failed.json").exists()


def test_a_reading_with_too_few_lines_is_asked_once_more(tmp_path):
    """4.12.2026: Cyro 349 and 515 came back with 28 lines for 29."""
    d = tmp_path / "doc7_p0349"
    d.mkdir()
    (d / "reading.json").write_text(json.dumps({"lines": ["a"] * 28, "completion_tokens": 600,
                                                "problem": "28 line(s) for 29"}))
    assert ep.empty_answer(d)
    (d / "reading.json").write_text(json.dumps({"lines": ["a"] * 29, "completion_tokens": 600,
                                                "problem": ""}))
    assert not ep.empty_answer(d)
    (d / "reading.json").write_text(json.dumps({"lines": [], "completion_tokens": 0,
                                                "problem": "not JSON"}))
    assert ep.empty_answer(d)


def test_a_u_with_ring_becomes_u_with_small_o_above():
    """4.12.2026: Carbon wrote "ů" in 31 Cyro lines; the edition writes "uͦ"."""
    assert ep.follow_conventions("zuͦ gůt Ůrteil") == "zuͦ guͦt Uͦrteil"
    assert ep.follow_conventions("fuͤrsichtig / wyß") == "fuͤrsichtig / wyß"
