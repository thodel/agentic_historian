"""The corrections, kept on tei: append-only, newest per line wins.

Every save is a new row, so a line's history stays (who changed what from what,
when) and a wrong save is undone by saving the old text again. A page is
corrected in one reading only: once it has corrections in, say, Carbon's
reading, a save in the edition's is refused — the import would otherwise get
two rival versions of the same page.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS corrections (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    volume     TEXT NOT NULL,
    page       INTEGER NOT NULL,
    reading    TEXT NOT NULL,
    line_id    TEXT NOT NULL,
    old_text   TEXT NOT NULL,
    new_text   TEXT NOT NULL,
    editor     TEXT NOT NULL,
    created_at REAL NOT NULL,
    source_md5 TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS corrections_page ON corrections (volume, page);
"""


class Conflict(Exception):
    def __init__(self, message: str, current: str | None = None):
        super().__init__(message)
        self.current = current


class Store:
    def __init__(self, path: Path | str):
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)
        self._lock = threading.Lock()

    def reading_of(self, volume: str, page: int) -> str | None:
        row = self._db.execute(
            "SELECT reading FROM corrections WHERE volume=? AND page=? ORDER BY id LIMIT 1",
            (volume, page)).fetchone()
        return row["reading"] if row else None

    def current(self, volume: str, page: int, reading: str) -> dict[str, dict]:
        """line id → the newest correction of that line."""
        rows = self._db.execute(
            "SELECT * FROM corrections WHERE volume=? AND page=? AND reading=? ORDER BY id",
            (volume, page, reading)).fetchall()
        return {r["line_id"]: dict(r) for r in rows}

    def save(self, *, volume: str, page: int, reading: str, line_id: str, source_text: str,
             expected: str, text: str, editor: str, source_md5: str) -> dict:
        """Store ``text`` for the line if it still reads ``expected``.

        ``source_text`` is the line in the reading's file; ``expected`` is what
        the editor started from — the source, or an earlier correction.
        """
        with self._lock:
            taken = self.reading_of(volume, page)
            if taken is not None and taken != reading:
                raise Conflict(f"Diese Seite wird bereits in der Lesung «{taken}» korrigiert.")
            last = self.current(volume, page, reading).get(line_id)
            now = last["new_text"] if last else source_text
            if now != expected:
                raise Conflict("Die Zeile wurde inzwischen geändert.", current=now)
            if text == now:
                return last or {"line_id": line_id, "new_text": text, "unchanged": True}
            cur = self._db.execute(
                "INSERT INTO corrections (volume, page, reading, line_id, old_text, new_text,"
                " editor, created_at, source_md5) VALUES (?,?,?,?,?,?,?,?,?)",
                (volume, page, reading, line_id, source_text, text, editor, time.time(), source_md5))
            return dict(self._db.execute("SELECT * FROM corrections WHERE id=?",
                                         (cur.lastrowid,)).fetchone())

    def changed_pages(self, since: int) -> list[tuple[str, int, str, int]]:
        """(volume, page, reading, newest id) for every page with a save after ``since``."""
        rows = self._db.execute(
            "SELECT volume, page, reading, MAX(id) AS last FROM corrections WHERE id > ?"
            " GROUP BY volume, page, reading ORDER BY last", (since,)).fetchall()
        return [(r["volume"], r["page"], r["reading"], r["last"]) for r in rows]

    def counts(self, volume: str) -> dict[int, int]:
        """page → number of corrected lines, for the page picker."""
        rows = self._db.execute(
            "SELECT page, COUNT(DISTINCT line_id) AS n FROM corrections WHERE volume=? GROUP BY page",
            (volume,)).fetchall()
        return {r["page"]: r["n"] for r in rows}
