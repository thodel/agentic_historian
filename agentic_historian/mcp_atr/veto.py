"""
mcp_atr/veto.py — the scorer veto in production, read from tei (#941, #875).

`eval/veto_report.py` reads the fusion records (`<doc>_pipeline.json`) the bot
writes on tei and answers how often the scorer veto fires, on which engines,
and how many readings lie just under the margin. Until now a person ran it on
tei, with `find … -newermt` for the period, and pasted the table back. This
hands the same table to a session, for a period chosen by date.

Read-only: it opens pipeline records under one directory and writes nothing.
It returns the aggregate table, document ids and reading keys — no text of any
document. The directory is the bot's output directory (`config.OUTPUTS_DIR`)
or `ATR_MCP_VETO_OUTPUTS` when the MCP service runs from another checkout than
the bot; the caller never chooses a path.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path

import config

#: A day (``2026-11-24``) or a minute (``2026-11-24T09:30``), read as local time
#: on tei, as `find -newermt` read it.
WHEN_RE = re.compile(r"^20[0-9]{2}-[01][0-9]-[0-3][0-9](T[0-2][0-9]:[0-5][0-9])?$")
MAX_NEAR = 50
MAX_READINGS = 200
MARGIN_RANGE = (0.0, 20.0)


class VetoError(ValueError):
    """A request refused before anything was read."""


def outputs_dir() -> Path:
    override = (os.environ.get("ATR_MCP_VETO_OUTPUTS") or "").strip()
    return Path(override) if override else Path(config.OUTPUTS_DIR)


def _when(value: str | None, name: str) -> float | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not WHEN_RE.match(value):
        raise VetoError(f"{name} is YYYY-MM-DD or YYYY-MM-DDTHH:MM, not {value!r}")
    fmt = "%Y-%m-%dT%H:%M" if "T" in value else "%Y-%m-%d"
    return datetime.strptime(value, fmt).astimezone().timestamp()


def _margin(value) -> float:
    if value is None:
        return float(config.FUSION_VETO_MARGIN)
    try:
        m = float(value)
    except (TypeError, ValueError):
        raise VetoError(f"margin is a number of bits/char, not {value!r}") from None
    if not MARGIN_RANGE[0] <= m <= MARGIN_RANGE[1]:
        raise VetoError(f"margin {m} is outside {MARGIN_RANGE}")
    return m


def report(since: str | None = None, until: str | None = None,
           margin: float | None = None) -> dict:
    """The veto table for the pipeline records modified in ``[since, until)``."""
    try:
        start, end = _when(since, "since"), _when(until, "until")
        m = _margin(margin)
    except VetoError as exc:
        return {"ok": False, "error": str(exc)}
    root = outputs_dir()
    if not root.is_dir():
        return {"ok": False, "error": f"no output directory at {root} "
                                      "(set ATR_MCP_VETO_OUTPUTS to the bot's data/outputs)"}
    from eval import veto_report
    files, skipped = [], []
    for path in veto_report.find_records([root]):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if (start is not None and mtime < start) or (end is not None and mtime >= end):
            continue
        files.append(path)
    records = []
    for path in files:
        try:
            records.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            skipped.append(f"{path.name}: {exc}"[:200])
    table = veto_report.analyse(records, margin=m)
    near = table.get("near_margin") or []
    table["near_margin"] = near[:MAX_NEAR]
    table["near_margin_total"] = len(near)
    readings = table.get("by_reading") or {}
    if len(readings) > MAX_READINGS:
        top = sorted(readings.items(), key=lambda kv: -kv[1]["scored"])[:MAX_READINGS]
        table["by_reading"] = dict(top)
        table["by_reading_total"] = len(readings)
    return {"ok": True, "outputs": str(root), "since": since, "until": until,
            "records": len(files), "skipped": skipped[:20], "table": table,
            "note": "The distance to the fusion is agreement, not quality: there is no "
                    "reference here. Whether the margin hits the right readings only a "
                    "ground-truth calibration says (training-atr-models#430)."}
