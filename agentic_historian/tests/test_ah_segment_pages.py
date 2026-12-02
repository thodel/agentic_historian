"""Segmentations made elsewhere, onto untranscribed pages (Cyro, 2.12.2026)."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

from ruemlang import segment_pages as sp  # noqa: E402
from ruemlang import transkribus_pages as tp  # noqa: E402


def _p(nr, status="NEW", text=0, lines=0):
    return tp.PageInfo(colid=1, docid=7, doc_title="A_V_1444_Bd_73_Cyro", page_nr=nr, page_id=nr,
                       image_url=f"https://files/Get?id=IMG{nr}", width=2000, height=3000, ts_id=nr,
                       status=status, nr_regions=0, nr_lines=lines, nr_words=0, xml_url=None,
                       nr_transcribed_lines=text)


def test_corrected_pages_and_pages_with_text_never_get_a_segmentation():
    assert sp.wanted(_p(1, "DONE"), []) == "status DONE"
    assert sp.wanted(_p(2, "FINAL"), []) == "status FINAL"
    assert "transcribed" in sp.wanted(_p(3, text=4, lines=4), [])
    assert sp.wanted(_p(4), [{"transcribed_lines": 3}]) == "an earlier version has text"
    assert sp.wanted(_p(5), []) is None
    assert sp.wanted(_p(6, lines=30), [{"transcribed_lines": 0}]) is None, "lines without text are fine"


def test_lines_are_scaled_to_the_transkribus_page_and_left_empty():
    page = {**_p(70).to_dict(), "newest_ts": 5}
    seg = {"image_width": 1000, "image_height": 1500, "lines": [
        {"order": 0, "bbox": [100, 100, 900, 140], "baseline": [[100, 135], [900, 138]], "regions": ["r1"]},
        {"order": 1, "bbox": [100, 160, 900, 200], "baseline": [[100, 195], [900, 196]], "regions": ["r1"]}]}
    xml, dropped = sp.build(page, seg, "blla-k7")
    assert dropped == 0
    assert 'imageWidth="2000"' in xml and 'imageFilename="Get?id=IMG70"' in xml
    assert '<Baseline points="200,270 1800,276"' in xml, "x2: the segmenter saw half the pixels"
    assert xml.count("<TextLine") == 2 and "<Unicode />" in xml
    assert "agentic_historian seg blla-k7" in xml


def _world(tmp_path, monkeypatch, *, newest=5, status="NEW", text=0):
    root = tmp_path / "cyro-seg"
    d = root / "doc7_p0070"
    d.mkdir(parents=True)
    (d / "page.json").write_text(json.dumps({**_p(70).to_dict(), "newest_ts": 5}))
    hub = root / "_from_hub" / "cyro-seg" / "doc7_p0070" / "seg"
    hub.mkdir(parents=True)
    for m in ("blla-k7", "leibniz"):
        (hub / f"{m}.json").write_text(json.dumps({"image_width": 2000, "lines": [
            {"order": 0, "bbox": [10, 10, 500, 60], "baseline": [[10, 55], [500, 55]]}]}))
    import huggingface_hub
    from ruemlang import pipeline as pl
    monkeypatch.setattr(huggingface_hub, "snapshot_download", lambda *a, **kw: kw["local_dir"])
    monkeypatch.setattr(pl, "_login", lambda: SimpleNamespace())
    monkeypatch.setattr(tp, "pages_of_document", lambda ts, c, d: [_p(70, status, text)])
    monkeypatch.setattr(tp, "transcript_history",
                        lambda ts, c, d: {70: [{"tsId": newest, "toolName": "", "transcribed_lines": 0}]})
    posted = []
    monkeypatch.setattr(tp, "post_pagexml", lambda ts, c, d, nr, xml, **kw: posted.append((nr, kw)) or {"tsId": 9})
    return root, posted


def _args(root, **kw):
    from ruemlang import pipeline
    argv = ["seg-upload", "--out", str(root), "--collection", "1", "--doc", "7"]
    for k, v in kw.items():
        argv += [f"--{k}"] + ([] if v is True else [str(v)])
    return pipeline.build_parser().parse_args(argv)


def test_one_version_per_model_named_in_the_tool(tmp_path, monkeypatch):
    root, posted = _world(tmp_path, monkeypatch)
    assert sp.upload(_args(root)) == 0 and not posted, "dry run"
    assert (root / "doc7_p0070" / "seg" / "leibniz.xml").exists()
    assert sp.upload(_args(root, upload=True)) == 0
    assert [kw["tool_name"] for _, kw in posted] == ["agentic_historian seg blla-k7", "agentic_historian seg leibniz"]
    assert all(kw["status"] == "IN_PROGRESS" and kw["parent_ts"] == 5 for _, kw in posted)
    sp.upload(_args(root, upload=True))
    assert len(posted) == 2, "resumed: nothing posted twice"


def test_a_page_changed_since_the_fetch_or_corrected_is_refused(tmp_path, monkeypatch, capsys):
    root, posted = _world(tmp_path, monkeypatch, newest=6)
    sp.upload(_args(root, upload=True))
    assert not posted and "new since seg-fetch" in capsys.readouterr().out
    root2, posted2 = _world(tmp_path / "b", monkeypatch, status="DONE")
    sp.upload(_args(root2, upload=True))
    assert not posted2


def test_handoff_sends_a_fetched_page_without_recognition(tmp_path):
    from ruemlang import handoff
    d = tmp_path / "run" / "doc7_p0070"
    d.mkdir(parents=True)
    (d / "image.orig").write_text("x")
    (d / "page.json").write_text("{}")
    assert handoff.files_to_send(tmp_path / "run", None) == ["doc7_p0070/image.orig", "doc7_p0070/page.json"]


def test_the_mcp_steps_build_their_argv():
    from mcp_atr import transkribus as t
    a = t.pipeline_argv("seg-fetch", "cyro-seg", doc="13922519", pages="67-80")
    assert a[2] == "seg-fetch" and a[-2:] == ["--pages", "67-80"] and "--doc" in a
    b = t.pipeline_argv("seg-upload", "cyro-seg", doc="13922519")
    assert "--upload" not in b
    assert t.pipeline_argv("seg-upload", "cyro-seg", doc="13922519", upload=True)[-1] == "--upload"
