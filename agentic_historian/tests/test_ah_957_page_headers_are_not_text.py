"""#957: a transcription made of page headers alone is not a reading.

The order pipeline frames every page with ``--- <image> ---``. When every page
came back empty, the transcription is headers and blank lines, and ``.strip()``
read that as text in two places: ``ensemble_coverage.may_publish`` let the
document through to the catalogue, and ``batch_runner.no_reading`` let the
runner book it as ``done``. Twice on tei (2026-12-15, `lassberg-proof-5` and
`-6`, against a dead WebDAV mount) five letters were published that contained
nothing but these lines, over the five full readings they replaced.

Asserted here: headers are stripped before anything decides whether there is
text; the publisher refuses, the runner marks the document failed and does not
publish it; a header-like line inside real text costs nothing.

Offline. Run from the repo root:
    pytest agentic_historian/tests/test_ah_957_page_headers_are_not_text.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

import batch_runner as br
import config
import corpus_manifest as cm
import ensemble_coverage as ec

#: Exactly what lassberg-letter-0036 carried in e478aaf.
HEADERS_ONLY = "--- lassberg-letter-0036_001.jpg ---\n\n\n--- lassberg-letter-0036_002.jpg ---"
WITH_TEXT = ("--- lassberg-letter-0036_001.jpg ---\nEuer fründlich willig dienst\n"
             "--- lassberg-letter-0036_002.jpg ---\n")
EMPTY_VLM = [{"engine": "vlm", "model_id": "qwen3.8-27b", "text": "", "error": ""},
             {"engine": "vlm", "model_id": "qwen3.8-27b", "text": "", "error": ""}]


@pytest.fixture(autouse=True)
def _engines_are_up(monkeypatch):
    import atr_engines
    monkeypatch.setattr(atr_engines, "check_sync",
                        lambda needed=None, **kw: atr_engines.Preflight(
                            needed=tuple(needed or atr_engines.PLANNED_ENGINES)))


@pytest.fixture(autouse=True)
def _data(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "d")
    cm.close()
    yield
    cm.close()


# ── the text behind the headers ──────────────────────────────────────────────

@pytest.mark.parametrize("transcription", [HEADERS_ONLY, "", "   \n\n", None, 42,
                                           "--- a.jpg ---\n   \n--- b.jpg ---\n"])
def test_headers_blank_lines_and_non_strings_are_no_text(transcription):
    assert ec.page_text(transcription) == ""
    assert ec.has_text(transcription) is False


def test_the_page_text_is_what_is_left_between_the_headers():
    assert ec.page_text(WITH_TEXT) == "Euer fründlich willig dienst"
    assert ec.has_text(WITH_TEXT) is True


def test_a_line_that_only_looks_like_a_header_is_kept():
    """Only the exact frame `--- name ---` is scaffolding; a reading that
    happens to start with dashes is a reading."""
    assert ec.page_text("--- not a header\n--- x.jpg ---") == "--- not a header"
    assert ec.page_text("---") == "---"


# ── the publisher ────────────────────────────────────────────────────────────

def test_the_publisher_refuses_a_document_of_headers_alone():
    ok, why = ec.may_publish({"recognitions": EMPTY_VLM, "transcription": HEADERS_ONLY})

    assert ok is False
    assert "2 ohne Text" in why and "#595" in why


def test_the_publisher_still_takes_a_document_with_one_read_page():
    ok, _ = ec.may_publish({"recognitions": EMPTY_VLM, "transcription": WITH_TEXT})
    assert ok is True


# ── the runner ───────────────────────────────────────────────────────────────

def test_the_runner_calls_headers_alone_no_reading():
    why = br.no_reading({"transcription": HEADERS_ONLY, "recognitions": EMPTY_VLM,
                         "errors": []})
    assert why and why.startswith("keine Lesung") and "2 Erkennung(en) ohne Text" in why


def test_the_runner_accepts_one_read_page():
    assert br.no_reading({"transcription": WITH_TEXT, "recognitions": EMPTY_VLM,
                          "errors": []}) is None


def test_a_headers_only_document_is_failed_not_published(tmp_path):
    """End to end: the lassberg-proof-5 shape goes to the dead letter and never
    into the publish — the run's other document still does."""
    root = tmp_path / "f"
    root.mkdir()
    for i in range(2):
        (root / f"p{i}.jpg").write_bytes(b"\xff\xd8\xff")
    source = br.inspect_source(root)
    bad, good = sorted(source.doc_ids)
    calls: list = []

    def pipeline(doc_id, paths, mode):
        if doc_id == bad:
            return {"doc_id": bad, "transcription": HEADERS_ONLY,
                    "recognitions": EMPTY_VLM, "errors": []}
        return {"doc_id": good, "transcription": "Text", "errors": []}

    def publish(ids, label):
        calls.append(list(ids))
        from utils.publish_github import BatchPublish
        return BatchPublish(outcome="published", published=list(ids))

    summary = br.run_batch("run", source, workers=1, pipeline=pipeline, publish=publish,
                           publish_every=0, max_attempts=2,
                           sleep=lambda _s: None, heartbeat_every=0.01)

    row = cm.item("run", bad)
    assert row.status == cm.DEAD and row.error.startswith("NoReading: keine Lesung")
    assert bad in summary.failed and good in summary.done
    assert calls == [[good]]
