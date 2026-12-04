"""Which external readings deserve a second look (4.12.2026)."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

from ruemlang import uncertain_pages as up  # noqa: E402

XML = """<?xml version="1.0" encoding="UTF-8"?>
<PcGts xmlns="http://schema.primaresearch.org/PAGE/gts/pagecontent/2013-07-15"><Page imageFilename="x.jpg" imageWidth="100" imageHeight="100"><TextRegion id="r1"><Coords points="0,0 100,0 100,100 0,100"/>
<TextLine id="l1"><Coords points="0,0 100,0 100,10 0,10"/><TextEquiv><Unicode>{a}</Unicode></TextEquiv></TextLine>
<TextLine id="l2"><Coords points="0,20 100,20 100,30 0,30"/><TextEquiv><Unicode>{b}</Unicode></TextEquiv></TextLine>
</TextRegion></Page></PcGts>"""


def _page(root, nr, machine, lines, **reading):
    d = root / f"doc7_p{nr:04d}"
    d.mkdir(parents=True)
    (d / "machine.xml").write_text(XML.format(a=machine[0], b=machine[1]))
    (d / "reading.json").write_text(json.dumps({"lines": lines, **reading}))


def test_the_most_rewritten_pages_and_every_flagged_one_are_picked(tmp_path):
    root = tmp_path / "run"
    _page(root, 1, ["Item die von", "Bern sind"], ["Item die von", "Bern sind"])        # copied
    _page(root, 2, ["Item die von", "Bern sind"], ["Item dic von", "Bern sind"])        # little
    _page(root, 3, ["xx yy zz", "qq"], ["Item die von", "Bern / sind"])                 # rewritten
    _page(root, 4, ["Item die von", "Bern sind"], ["Item die von", "Bern [...] sind"])  # unreadable
    _page(root, 5, ["Item die von", "Bern sind"], None, problem="not JSON")
    assert up.run(SimpleNamespace(out=str(root), share=0.25)) == 0
    got = json.loads((root / "uncertain.json").read_text())
    pages = [e["page"] for e in got["picked"]]
    assert pages[:2] == [5, 3], "no reading first, then the most rewritten"
    assert 4 in pages and 5 in pages and 1 not in pages and 2 not in pages
    assert any("keine Lesung" in r for e in got["picked"] if e["page"] == 5 for r in e["reasons"])
    assert "| 3 |" in (root / "uncertain.md").read_text()


def test_the_mcp_step_reads_only():
    from mcp_atr import transkribus as t
    a = t.pipeline_argv("uncertain", "cyro-offline")
    assert a[2:4] == ["uncertain", "--out"] and "--upload" not in a
