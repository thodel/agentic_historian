"""Corrections from tei back to Transkribus (reformation#101): post, back, conflict."""

import json

from ruemlang import corrections_return as cr

XML = """<?xml version="1.0" encoding="UTF-8"?>
<PcGts xmlns="http://schema.primaresearch.org/PAGE/gts/pagecontent/2013-07-15">
  <Page imageFilename="p.jpg" imageWidth="400" imageHeight="200"><TextRegion id="r1">
    <TextLine id="l1"><Coords points="1,1 2,2"/><TextEquiv><Unicode>{l1}</Unicode></TextEquiv></TextLine>
  </TextRegion></Page>
</PcGts>"""


def edition(tmp_path):
    v = tmp_path / "disputation" / "a_v_1444_cyro"
    (v / "pagexml").mkdir(parents=True)
    for nr, text in ((16, "Amen"), (17, "x"), (18, "y")):
        (v / "pagexml" / f"page_{nr}.xml").write_text(XML.replace("{l1}", text), encoding="utf-8")
    (v / "sync_state.json").write_text(json.dumps({"pages": {
        "16": {"ts_id": 111, "status": "NEW", "source": "korrektur:carbon-offline"},
        "17": {"ts_id": 222, "status": "DONE", "source": "korrektur:edition"},
        "18": {"ts_id": 333, "status": "IN_PROGRESS", "source": "transkribus"}}}), encoding="utf-8")
    return tmp_path / "disputation"


def test_only_pages_marked_from_tei_are_taken(tmp_path):
    ed = edition(tmp_path)
    pages = cr.marked_pages(ed, "a_v_1444_cyro")
    assert [(p["page"], p["base_ts"]) for p in pages] == [(16, 111), (17, 222)]
    assert cr.marked_pages(ed, "a_v_1443_hertwig") == []


def test_post_on_the_version_it_was_corrected_on_new_becomes_in_progress(tmp_path):
    page = cr.marked_pages(edition(tmp_path), "a_v_1444_cyro")[0]
    row = cr.decide(page, [{"tsId": 111, "url": "u"}], lambda u: (_ for _ in ()).throw(AssertionError))
    assert row["action"] == "post" and row["status"] == "IN_PROGRESS"


def test_a_done_page_is_posted_as_done(tmp_path):
    page = cr.marked_pages(edition(tmp_path), "a_v_1444_cyro")[1]
    assert cr.decide(page, [{"tsId": 222}], lambda u: "")["status"] == "DONE"


def test_back_when_the_newest_version_has_the_same_text(tmp_path):
    page = cr.marked_pages(edition(tmp_path), "a_v_1444_cyro")[0]
    row = cr.decide(page, [{"tsId": 999, "url": "u"}, {"tsId": 111}], lambda u: XML.replace("{l1}", "Amen"))
    assert row["action"] == "back"


def test_conflict_when_someone_changed_the_page_in_transkribus(tmp_path):
    page = cr.marked_pages(edition(tmp_path), "a_v_1444_cyro")[0]
    row = cr.decide(page, [{"tsId": 999, "url": "u", "status": "DONE", "userName": "anna"}],
                    lambda u: XML.replace("{l1}", "amen."))
    assert row["action"] == "conflict" and "anna" in row["why"]


def test_mcp_step_is_a_dry_run_unless_upload():
    from mcp_atr import transkribus as t
    a = t.pipeline_argv("corrections-return", "korrektur-return")
    assert a[2:4] == ["corrections-return", "--out"] and "--upload" not in a
    assert t.pipeline_argv("corrections-return", "korrektur-return", upload=True)[-1] == "--upload"


def test_nothing_marked_asks_no_transkribus(tmp_path):
    import argparse
    out = tmp_path / "run"
    ed = edition(tmp_path)
    for v in ("a_v_1444_cyro",):
        st = ed / v / "sync_state.json"
        st.write_text(json.dumps({"pages": {}}), encoding="utf-8")
    args = argparse.Namespace(out=str(out), edition_root=str(ed), volume=None, upload=False)
    assert cr.run(args) == 0
    assert json.loads((out / "corrections_return.json").read_text())["volumes"] == {}
