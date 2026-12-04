"""Which pages of Bern_Reformation lie on tei (3.12.2026, Transkribus offline)."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

from ruemlang import inventory as inv  # noqa: E402


def test_the_three_layouts_are_recognised_and_nothing_else():
    assert inv.classify("cyro-run/pages/doc13922519_p0067/image.jpg") == (13922519, 67)
    assert inv.classify("cyro-carbon-50/doc13922519_p0016/image.orig") == (13922519, 16)
    assert inv.classify("cyro-carbon-50/doc13922519_p0016/image_gateway.jpg") == (13922519, 16)
    assert inv.classify("hertwig-seg/A_V_1443_Hertwig_train/p0003.jpg") == (13922499, 3)
    assert inv.classify("tree/A_V_1447_Schlussredaktion_test/page/p0008.xml") is None
    assert inv.classify("cyro-carbon-50/doc13922519_p0016/machine.xml") is None
    assert inv.classify("x/A_V_1999_Other_train/p0003.jpg") is None


def test_ranges_are_compact():
    assert inv.ranges([5, 3, 4, 8, 10, 11]) == "3–5, 8, 10–11"
    assert inv.ranges([]) == "–"


def test_the_report_counts_per_document_against_what_the_runs_recorded(tmp_path, monkeypatch):
    import config
    vt = tmp_path / "vlm_test"
    for rel in ("a/doc13922519_p0004/image.orig", "a/doc13922519_p0016/image.orig",
                "b/pages/doc13922519_p0016/image.jpg", "a/doc13922519_p0016/crops/x.jpg",
                "seg/A_V_1443_Hertwig_test/p0008.jpg", "z/doc99999999_p0001/image.orig"):
        (vt / rel).parent.mkdir(parents=True, exist_ok=True)
        (vt / rel).write_text("x")
    (vt / "plan").mkdir()
    (vt / "plan" / "plan.json").write_text(json.dumps({"pages": [
        {"docid": 13922519, "page_nr": n, "status": "DONE" if n < 9 else "NEW"} for n in range(1, 101)]}))
    monkeypatch.setattr(config, "VLM_TEST_ROOT", vt, raising=False)
    monkeypatch.setattr(config, "ATR_DATASETS_DIR", None, raising=False)
    out = tmp_path / "out"
    assert inv.run(SimpleNamespace(out=str(out), caches=False, budget=60)) == 0
    md = (out / "inventory.md").read_text()
    assert "| A_V_1444 Cyro (13922519) | 100 | 2 | 1/8 | 4, 16 |" in md
    assert "| A_V_1443 Hertwig (13922499) | ? | 1 | 0/? | 8 |" in md
    data = json.loads((out / "inventory.json").read_text())
    assert data["pages"]["13922519_16"] == ["vlm_test/a", "vlm_test/b"]
    assert "99999999" not in json.dumps(data["pages"]), "other collections are not counted"


def test_the_mcp_step_takes_no_document():
    from mcp_atr import transkribus as t
    a = t.pipeline_argv("inventory", "bern-inventory")
    assert a[2:4] == ["inventory", "--out"] and "--doc" not in a
