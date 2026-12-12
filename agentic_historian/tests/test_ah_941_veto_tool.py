"""#941 — the scorer veto in production, as an MCP tool on tei (#875).

Until now a person ran ``eval/veto_report.py`` on tei with ``find -newermt``
for the period since the margin moved (2.5 -> 3.0 on 24.11.2026, #902) and
pasted the table back. The tool reads the same records for a period by date,
hands out the aggregate table and no document text, and takes no path.
"""

import json
import os
import sys
from datetime import datetime
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

import config
from mcp_atr import veto

SECRET_TEXT = "Item der vogt von Kungsfelt gab almosen"


def _record(doc_id, scores, vetoed=()):
    return {"doc_id": doc_id, "transcription": SECRET_TEXT,
            "recognitions": [{"engine": k.split("/")[0], "model_id": k.split("/")[-1],
                              "text": SECRET_TEXT} for k in scores],
            "a_meta": {"fusion_strategy": "vote+veto",
                       "fusion_scores": {k: {"bits_per_char": b, "z": 0.0, "cell": "de|*|*|*"}
                                         for k, b in scores.items()},
                       "fusion_vetoed": [{"label": k} for k in vetoed]}}


def _at(day):
    return datetime.strptime(day, "%Y-%m-%d").astimezone().timestamp() + 12 * 3600


@pytest.fixture
def outputs(tmp_path, monkeypatch):
    out = tmp_path / "outputs"
    out.mkdir()
    pages = {
        # before the margin moved: veto at 2.5
        "a": ("2026-11-20", _record("a", {"trocr/kurrent": 4.8, "kraken/catmus": 7.4}, ["kraken/catmus"])),
        # after: kraken +3.31 falls, a VLM just under 3.0 stays
        "b": ("2026-11-28", _record("b", {"trocr/kurrent": 4.85, "kraken/mccatmus": 8.16,
                                          "vlm/qwen": 7.6}, ["kraken/mccatmus"])),
        "c": ("2026-12-05", _record("c", {"trocr/kurrent": 5.0, "vlm/qwen": 5.4})),
    }
    for doc, (day, rec) in pages.items():
        f = out / f"{doc}_pipeline.json"
        f.write_text(json.dumps(rec))
        os.utime(f, (_at(day), _at(day)))
    (out / "broken_pipeline.json").write_text("{not json")
    os.utime(out / "broken_pipeline.json", (_at("2026-12-01"), _at("2026-12-01")))
    monkeypatch.setenv("ATR_MCP_VETO_OUTPUTS", str(out))
    monkeypatch.setattr(config, "FUSION_VETO_MARGIN", 3.0)
    return out


def test_since_selects_the_records_after_the_margin_moved(outputs):
    r = veto.report(since="2026-11-24")
    assert r["ok"] is True and r["records"] == 3              # b, c and the broken one
    assert len(r["skipped"]) == 1 and r["skipped"][0].startswith("broken_pipeline.json")
    t = r["table"]
    assert t["margin"] == 3.0 and t["pages"] == 2 and t["pages_with_scorer"] == 2
    assert t["pages_with_veto"] == 1
    assert t["by_engine"]["kraken"] == {"scored": 1, "vetoed": 1, "rate": 1.0}
    assert [n["reading"] for n in t["near_margin"]] == ["vlm/qwen"]   # +2.75, under 3.0


def test_until_closes_the_period_and_whole_history_is_the_default(outputs):
    before = veto.report(until="2026-11-24", margin=2.5)
    assert before["records"] == 1 and before["table"]["margin"] == 2.5
    assert veto.report()["records"] == 4


def test_no_document_text_leaves_the_tool(outputs):
    assert SECRET_TEXT not in json.dumps(veto.report())


@pytest.mark.parametrize("kw", [{"since": "24.11.2026"}, {"since": "2026-11-24 09:30"},
                                {"until": "../../etc"}, {"since": "2026-11-24;id"},
                                {"margin": "x"}, {"margin": -1}, {"margin": 99}])
def test_malformed_arguments_are_refused_before_reading(outputs, monkeypatch, kw):
    monkeypatch.setattr(veto.Path, "rglob", lambda *a, **k: pytest.fail("read anyway"))
    r = veto.report(**kw)
    assert r["ok"] is False and r["error"]


def test_a_minute_is_accepted(outputs):
    assert veto.report(since="2026-11-24T09:30")["ok"] is True


def test_a_missing_output_directory_says_where_it_looked(tmp_path, monkeypatch):
    monkeypatch.setenv("ATR_MCP_VETO_OUTPUTS", str(tmp_path / "nope"))
    r = veto.report()
    assert r["ok"] is False and "ATR_MCP_VETO_OUTPUTS" in r["error"]


def test_the_default_directory_is_the_bots(monkeypatch, tmp_path):
    monkeypatch.delenv("ATR_MCP_VETO_OUTPUTS", raising=False)
    monkeypatch.setattr(config, "OUTPUTS_DIR", tmp_path)
    assert veto.outputs_dir() == tmp_path


def test_a_long_near_list_is_cut_and_counted(outputs):
    for i in range(80):
        f = outputs / f"n{i}_pipeline.json"
        f.write_text(json.dumps(_record(f"n{i}", {"trocr/k": 4.0, "vlm/q": 6.9})))
    r = veto.report()
    assert len(r["table"]["near_margin"]) == veto.MAX_NEAR
    assert r["table"]["near_margin_total"] == 80 + 1


def test_the_tool_is_registered():
    server = (PKG / "mcp_atr" / "server.py").read_text()
    assert "def veto_report(" in server and "veto.report(since, until, margin)" in server
