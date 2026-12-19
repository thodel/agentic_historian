"""Correction with and without «prüfen» marks: the trial of #964 M2.

A person corrects one reading (kraken with language model) of letters line by
line against the line image. For half of the letters some words carry a
«prüfen» mark from the marking model of #964; for the other half none. Which
letter has marks, and the order, are fixed in ``manifest.json``; the person
works through the letters in that order and cannot reopen a finished one.

Everything is kept append-only in SQLite: each save with the text before and
after, the condition (taken from the manifest, never from the browser), and the
time the line's field was active; focus and blur as events. The edition text
the corrections are measured against is not here: it stays where the analysis
runs.

Only personal logins (``users.json`` beside the database, see ``users.py``):
without one the trial cannot tell who corrected what, so the app will not start.

Configuration: ``M2_DATA`` (folder with ``manifest.json`` and ``lines/``),
``M2_DB`` (the SQLite file; ``users.json`` beside it).
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from correction_web import users

# Not imported from correction_web.app: importing that module builds the old
# correction page, which needs its own secrets wherever its users.json exists.
MAX_LINE_CHARS = 2000

STUDY_HTML = (Path(__file__).parent / "study.html").read_text(encoding="utf-8")
LINE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")
KINDS = {"focus", "blur", "save", "finish", "start"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    editor     TEXT NOT NULL,
    letter     TEXT NOT NULL,
    line       TEXT,
    kind       TEXT NOT NULL,
    condition  TEXT NOT NULL,
    old_text   TEXT,
    new_text   TEXT,
    marks      TEXT,
    active_ms  INTEGER,
    client_ms  INTEGER,
    at         REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS events_editor ON events (editor, letter);
"""


def _basic_user(request: Request, directory: users.Directory) -> str | None:
    """The person's login name if name and password are right, else None."""
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "basic":
        return None
    try:
        user, _, given = base64.b64decode(value, validate=True).decode("utf-8").partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return None
    name = user.strip().lower()
    return name if directory.check(name, given) else None


def _same_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    return origin is None or urlsplit(origin).netloc == request.headers.get("host", "")


def _error(message: str, status: int, **extra) -> JSONResponse:
    return JSONResponse({"error": message, **extra}, status_code=status)


class ConfigError(RuntimeError):
    pass


class Trial:
    """The manifest: letters in order, each with its condition and lines."""

    def __init__(self, folder: Path):
        self.folder = folder
        data = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        self.name = data.get("study", "")
        self.letters = sorted(data["letters"], key=lambda x: x["order"])
        for x in self.letters:
            if x["condition"] not in ("mit", "ohne"):
                raise ConfigError(f"Brief {x['id']}: Bedingung muss «mit» oder «ohne» sein")
            if x["condition"] == "ohne" and any(ln["marks"] for ln in x["lines"]):
                raise ConfigError(f"Brief {x['id']}: Markierungen in einem Brief ohne Markierung")
        self.by_id = {x["id"]: x for x in self.letters}
        self.line = {(x["id"], ln["id"]): ln for x in self.letters for ln in x["lines"]}

    def image(self, line_id: str) -> Path | None:
        if not LINE_ID.match(line_id):
            return None
        p = self.folder / "lines" / f"{line_id}.png"
        return p if p.is_file() else None


class Log:
    def __init__(self, path: Path | str):
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)
        self._lock = threading.Lock()

    def add(self, **row) -> int:
        row.setdefault("at", time.time())
        cols = ", ".join(row)
        with self._lock:
            cur = self._db.execute(f"INSERT INTO events ({cols}) VALUES ({', '.join('?' * len(row))})",
                                   tuple(row.values()))
            return cur.lastrowid

    def finished(self, editor: str) -> set[str]:
        return {r["letter"] for r in self._db.execute(
            "SELECT DISTINCT letter FROM events WHERE editor=? AND kind='finish'", (editor,))}

    def saved(self, editor: str, letter: str) -> dict[str, str]:
        rows = self._db.execute("SELECT line, new_text FROM events WHERE editor=? AND letter=? "
                                "AND kind='save' ORDER BY id", (editor, letter))
        return {r["line"]: r["new_text"] for r in rows}

    def rows(self) -> list[dict]:
        return [dict(r) for r in self._db.execute("SELECT * FROM events ORDER BY id")]


def build_app(trial: Trial | None = None, log: Log | None = None,
              directory: users.Directory | None = None) -> Starlette:
    db = Path(os.environ.get("M2_DB", "m2.sqlite"))
    directory = directory or users.Directory(db.parent / "users.json")
    if not directory.active():
        raise ConfigError("Der Versuch braucht persönliche Logins (python -m correction_web.users "
                          "add <name>, KORREKTUR_USERS auf die users.json neben M2_DB).")
    trial = trial or Trial(Path(os.environ["M2_DATA"]))
    log = log or Log(db)

    def guarded(handler):
        async def wrapper(request: Request) -> Response:
            user = _basic_user(request, directory)
            if user is None:
                return Response("Anmeldung erforderlich.", status_code=401,
                                headers={"WWW-Authenticate": 'Basic realm="Versuch", charset="UTF-8"'})
            request.state.editor = user
            try:
                return await handler(request)
            except (KeyError, ValueError, TypeError):
                return _error("Ungültige Anfrage.", 400)
        return wrapper

    def current(editor: str) -> str | None:
        done = log.finished(editor)
        return next((x["id"] for x in trial.letters if x["id"] not in done), None)

    def refused(request: Request, letter: str) -> JSONResponse | None:
        """None if this person may write into the letter now, else the refusal."""
        if not _same_origin(request):
            return _error("Anfrage von fremder Seite abgelehnt.", 403)
        if letter != current(request.state.editor):
            return _error("Dieser Brief ist nicht an der Reihe oder schon abgeschlossen.", 409)
        return None

    async def index(request: Request) -> Response:
        return HTMLResponse(STUDY_HTML)

    async def state(request: Request) -> Response:
        ed = request.state.editor
        done = log.finished(ed)
        return JSONResponse({
            "editor": ed, "study": trial.name, "current": current(ed),
            "letters": [{"id": x["id"], "order": x["order"], "condition": x["condition"],
                         "lines": len(x["lines"]), "finished": x["id"] in done}
                        for x in trial.letters]})

    async def letter(request: Request) -> Response:
        ed, lid = request.state.editor, request.query_params["id"]
        x = trial.by_id.get(lid)
        if x is None or lid != current(ed):
            return _error("Dieser Brief ist nicht an der Reihe oder schon abgeschlossen.", 403)
        saved = log.saved(ed, lid)
        return JSONResponse({
            "id": lid, "order": x["order"], "of": len(trial.letters), "condition": x["condition"],
            "lines": [{"id": ln["id"], "source": ln["text"], "marks": ln["marks"],
                       "text": saved.get(ln["id"], ln["text"]), "saved": ln["id"] in saved}
                      for ln in x["lines"]]})

    async def line_image(request: Request) -> Response:
        ed, lid, line = request.state.editor, request.query_params["letter"], request.query_params["line"]
        p = trial.image(line) if (lid, line) in trial.line and lid == current(ed) else None
        if p is None:
            return Response(status_code=404)
        return FileResponse(p, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})

    def _ms(v) -> int | None:
        return None if v is None else max(0, min(int(v), 24 * 3600 * 1000))

    async def event(request: Request) -> Response:
        body = await request.json()
        lid, line, kind = str(body["letter"]), body.get("line"), str(body["kind"])
        if kind not in ("focus", "blur", "start"):
            return _error("Unbekannte Art.", 400)
        if line is not None and (lid, str(line)) not in trial.line:
            return _error("Unbekannte Zeile.", 404)
        if (no := refused(request, lid)):
            return no
        log.add(editor=request.state.editor, letter=lid, line=None if line is None else str(line), kind=kind,
                condition=trial.by_id[lid]["condition"], client_ms=_ms(body.get("client_ms")))
        return JSONResponse({"ok": True})

    async def save(request: Request) -> Response:
        body = await request.json()
        lid, line = str(body["letter"]), str(body["line"])
        text = str(body["text"]).strip()
        ln = trial.line.get((lid, line))
        if ln is None:
            return _error("Unbekannte Zeile.", 404)
        if len(text) > MAX_LINE_CHARS or "\n" in text:
            return _error("Eine Zeile, höchstens 2000 Zeichen.", 400)
        if (no := refused(request, lid)):
            return no
        ed = request.state.editor
        before = log.saved(ed, lid).get(line, ln["text"])
        i = log.add(editor=ed, letter=lid, line=line, kind="save", condition=trial.by_id[lid]["condition"],
                    old_text=before, new_text=text, marks=json.dumps(ln["marks"]),
                    active_ms=_ms(body.get("active_ms")), client_ms=_ms(body.get("client_ms")))
        return JSONResponse({"id": i, "line": line, "text": text})

    async def finish(request: Request) -> Response:
        body = await request.json()
        lid = str(body["letter"])
        if lid not in trial.by_id:
            return _error("Unbekannter Brief.", 404)
        if (no := refused(request, lid)):
            return no
        missing = [ln["id"] for ln in trial.by_id[lid]["lines"] if ln["id"] not in log.saved(request.state.editor, lid)]
        if missing:
            return _error(f"Noch {len(missing)} Zeilen nicht bestätigt.", 409, missing=missing)
        log.add(editor=request.state.editor, letter=lid, kind="finish", condition=trial.by_id[lid]["condition"],
                client_ms=_ms(body.get("client_ms")))
        return JSONResponse({"next": current(request.state.editor)})

    return Starlette(routes=[
        Route("/", guarded(index), methods=["GET"]),
        Route("/api/state", guarded(state), methods=["GET"]),
        Route("/api/letter", guarded(letter), methods=["GET"]),
        Route("/api/line-image", guarded(line_image), methods=["GET"]),
        Route("/api/event", guarded(event), methods=["POST"]),
        Route("/api/line", guarded(save), methods=["POST"]),
        Route("/api/finish", guarded(finish), methods=["POST"]),
    ])


app = build_app() if os.environ.get("M2_DATA") else None
