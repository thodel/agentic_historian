"""Readings with their lines, made elsewhere, onto uncorrected pages (Hertwig, 23.12.2026)."""

import argparse
import json
import sys
import types
import xml.etree.ElementTree as ET

import pytest

from ruemlang import reading_upload as ru

NS = "http://schema.primaresearch.org/PAGE/gts/pagecontent/2013-07-15"
XML = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<PcGts xmlns="{NS}">
  <Metadata><Creator>agentic_historian ruemlang</Creator></Metadata>
  <Page imageFilename="p.jpg" imageWidth="1000" imageHeight="800">
    <ReadingOrder><OrderedGroup id="ro"><RegionRefIndexed index="0" regionRef="r1"/></OrderedGroup></ReadingOrder>
    <TextRegion id="r1"><Coords points="100,100 900,100 900,300 100,300"/>
      <TextLine id="l1"><Coords points="100,100 900,100 900,180 100,180"/>
        <Baseline points="100,170 900,170"/><TextEquiv><Unicode>wei</Unicode></TextEquiv></TextLine>
    </TextRegion>
    <TextRegion id="r2"><Coords points="1,1 9,1 9,9"/></TextRegion>
    <GraphicRegion id="g1"><Coords points="1,1 9,1 9,9"/></GraphicRegion>
  </Page>
</PcGts>"""


def line(text="wir in ihm", how="matched", **over):
    return {"text": text, "how": how, "baseline": [[110, 160], [880, 178]],
            "boundary": [[110, 120], [880, 130], [890, 190], [105, 175]], **over}


def reading(**over):
    return {"doc": 1, "page": 3, "base": ru.fingerprint(XML), "image_width": 1000, "image_height": 800,
            "lines": [line(), line("gsagt /", "estimated")], **over}


def test_the_reading_replaces_the_text_regions_and_nothing_else():
    out, rep = ru.apply(XML, reading())
    page = ET.fromstring(out.encode()).find(f"{{{NS}}}Page")
    assert [el.tag.split("}")[1] for el in page] == ["TextRegion", "GraphicRegion"]
    lines = list(page.iter(f"{{{NS}}}TextLine"))
    assert [ln.findtext(f"{{{NS}}}TextEquiv/{{{NS}}}Unicode") for ln in lines] == ["wir in ihm", "gsagt /"]
    assert lines[0].get("custom") == "readingOrder {index:0;}"
    assert lines[1].get("custom") == "readingOrder {index:1;} atr {geometry:estimated;}"
    assert lines[0].find(f"{{{NS}}}Baseline").get("points") == "110,160 880,178"
    assert (rep["lines"], rep["lines_before"], rep["estimated"]) == (2, 1, 1)
    assert "<ns0:" not in out


def test_a_vertical_line_keeps_the_direction_of_its_baseline():
    out, _ = ru.apply(XML, reading(lines=[line(baseline=[[300, 700], [300, 100]])]))
    assert 'points="300,700 300,100"' in out


def test_a_changed_page_is_noticed_by_text_and_by_geometry():
    base = ru.fingerprint(XML)
    assert ru.changed(XML, base) == ""
    assert ru.changed(XML.replace("ruemlang<", "x<"), base) == ""
    assert ru.changed(XML.replace("100,170", "100,171"), base) == "line geometry"
    assert ru.changed(XML.replace("wei", "wie"), base) == "text"
    with pytest.raises(ru.ReadingError, match="line geometry"):
        ru.apply(XML.replace("100,170", "100,171"), reading())


@pytest.mark.parametrize("over, why", [
    ({"base": "0"}, "changed"),
    ({"lines": []}, "without lines"),
    ({"lines": [line("  ")]}, "no text"),
    ({"lines": [line(baseline=[[1, 1], [1, 1]])]}, "too short"),
    ({"lines": [line(how="guess")]}, "how="),
])
def test_a_page_is_refused_rather_than_changed(over, why):
    with pytest.raises(ru.ReadingError, match=why):
        ru.apply(XML, reading(**over))


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A hub with four pages and a Transkribus where 4 is corrected and 5 has changed."""
    from ruemlang import pipeline as pl
    from ruemlang import transkribus_pages as tp

    run = tmp_path / "hertwig"

    def snapshot(repo, local_dir, **kw):
        for nr in (3, 4, 5, 6, 7):
            d = tmp_path / "hertwig" / "_from_hub" / "hertwig" / f"doc1_p{nr:04d}" / "reading"
            d.mkdir(parents=True, exist_ok=True)
            (d / "opus.json").write_text(json.dumps(reading(page=nr, exported="2026-12-22T09:00:00Z")))
        return local_dir

    monkeypatch.setitem(sys.modules, "huggingface_hub", types.SimpleNamespace(snapshot_download=snapshot))
    monkeypatch.setitem(sys.modules, "hf_export", types.SimpleNamespace(hub_token=lambda: ""))
    ts = types.SimpleNamespace(get=lambda url: types.SimpleNamespace(
        text=XML.replace("wei", "wie") if url == "u5" else XML))
    monkeypatch.setattr(pl, "_login", lambda: ts)
    monkeypatch.setattr(tp, "transcript_history", lambda *a: {
        nr: [{"tsId": nr * 10, "status": "DONE" if nr == 4 else "IN_PROGRESS", "url": f"u{nr}"}]
        for nr in (3, 4, 5, 6)} | {7: [{"tsId": 70, "status": "IN_PROGRESS", "url": "u7",
                                        "timestamp": 1_900_000_000_000}]})
    posts = []
    monkeypatch.setattr(tp, "post_pagexml", lambda ts, c, d, nr, xml, **kw: posts.append((nr, kw)) or {"tsId": 99})

    def go(**kw):
        ru.run(argparse.Namespace(out=str(run), collection="2", doc="1", **{"pages": None, "upload": False, **kw}))
        return {r["page"]: r for r in json.loads((run / "reading_upload.json").read_text())["pages"]}
    return go, posts


def test_a_version_saved_after_the_export_counts_as_changed():
    assert ru.is_younger(1_766_500_000_000 + 1, "2025-12-23T14:26:40Z")
    assert not ru.is_younger(1_766_500_000_000, "2025-12-23T14:26:40Z")
    assert not ru.is_younger(None, "2025-12-23T14:26:40Z")


def test_empty_lines_do_not_make_a_page_changed():
    empty = '<TextLine id="l0"><Coords points="1,1 2,2 3,3"/><TextEquiv><Unicode/></TextEquiv></TextLine>'
    assert ru.changed(XML.replace('<TextLine id="l1">', empty + '<TextLine id="l1">'), ru.fingerprint(XML)) == ""


def test_a_dry_run_posts_nothing_and_leaves_corrected_and_changed_pages(world):
    go, posts = world
    rows = go()
    assert not posts
    assert {n: r["action"] for n, r in rows.items()} == {3: "post", 4: "refused", 5: "refused", 6: "post", 7: "refused"}
    assert "DONE" in rows[4]["why"] and "changed" in rows[5]["why"] and "newer" in rows[7]["why"]
    assert {n for n, r in rows.items() if r.get("changed")} == {4, 5, 7}


def test_upload_takes_only_the_named_pages_and_never_twice(world):
    go, posts = world
    go(pages="3-4", upload=True)
    assert [(nr, kw["status"], kw["parent_ts"]) for nr, kw in posts] == [(3, "IN_PROGRESS", 30)]
    assert go(pages="3", upload=True)[3]["action"] == "posted before" and len(posts) == 1


def test_over_mcp_the_step_is_a_dry_run_unless_told():
    from mcp_atr import transkribus as mt

    argv = mt.pipeline_argv("reading-upload", "hertwig-opus", doc="1", pages="3,8")
    assert "--upload" not in argv and argv[argv.index("--pages") + 1] == "3,8"
    assert mt.pipeline_argv("reading-upload", "hertwig-opus", doc="1", upload=True)[-1] == "--upload"
