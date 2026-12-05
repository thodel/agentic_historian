"""Line-by-line correction of a reading — https://tei.dh.unibe.ch/korrektur/ (#929).

Pick a volume, a page and a reading (the edition's PAGE XML, or a run's such as
Carbon offline); each line comes with its cut from the page image and a field
to correct it in. Saves go to an append-only SQLite store (``store.py``), and
GitHub fetches them every hour from ``/api/export`` (thodel/reformation#100).

Two doors, two secrets, both from the environment:

* the page: HTTP Basic. With personal logins (``users.py``, a ``users.json``
  beside the database) each person has a name and password of their own, and
  the name recorded with a save is theirs. Without any, a shared password
  (``KORREKTUR_PASSWORD``, ≥ 16 chars) and a self-declared name — a label, not
  an identity. Once the first person is added, the shared password stops working.
* the export: a bearer token (``KORREKTUR_EXPORT_TOKEN``, ≥ 32 chars) that
  only the GitHub workflow holds. The page password does not open it.

The app refuses to start without a token, or without either kind of login, as
``apertus_web`` does.

Configuration: ``KORREKTUR_EDITION_ROOT`` (``…/reformation/data/disputation``),
``KORREKTUR_RUNS`` (``name=/path/to/run;name2=/path``), ``KORREKTUR_DB``.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import os
from pathlib import Path
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from correction_web import pages, users
from correction_web.pages import EDITION, VOLUMES, Library, NotFound
from correction_web.store import Conflict, Store

INDEX_HTML = (Path(__file__).parent / "index.html").read_text(encoding="utf-8")
MAX_LINE_CHARS = 2000
MAX_EDITOR_CHARS = 60


class ConfigError(RuntimeError):
    pass


def _secret(name: str, minimum: int) -> str:
    value = os.environ.get(name, "")
    if len(value) < minimum:
        raise ConfigError(
            f"{name} is unset or shorter than {minimum} characters. The correction page "
            "is reachable from the public internet and writes into the edition; it will "
            "not run without one. Generate one with "
            "`python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`.")
    return value


def parse_runs(spec: str) -> dict[str, Path]:
    """``carbon=/a/b;opus=/c`` → {name: path}. A name may not be the edition's."""
    runs: dict[str, Path] = {}
    for part in (spec or "").split(";"):
        name, _, path = part.strip().partition("=")
        name = name.strip()
        if name and path.strip() and name != EDITION:
            runs[name] = Path(path.strip())
    return runs


def _basic_user(request: Request, password: str, directory: users.Directory) -> str | None:
    """The user name if the login is right, else None.

    Personal logins, once there are any; otherwise the shared password."""
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "basic":
        return None
    try:
        user, _, given = base64.b64decode(value, validate=True).decode("utf-8").partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return None
    if directory.active():
        name = user.strip().lower()
        return name if directory.check(name, given) else None
    if len(password) < 16 or not hmac.compare_digest(given.encode(), password.encode()):
        return None
    return (user.strip() or "unbekannt")[:MAX_EDITOR_CHARS]


def _bearer_ok(request: Request, token: str) -> bool:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return scheme.lower() == "bearer" and hmac.compare_digest(value.strip().encode(), token.encode())


def _same_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    if origin is None:
        return True
    return urlsplit(origin).netloc == request.headers.get("host", "")


def _error(message: str, status: int, **extra) -> JSONResponse:
    return JSONResponse({"error": message, **extra}, status_code=status)


def build_app(library: Library | None = None, store: Store | None = None,
              directory: users.Directory | None = None) -> Starlette:
    directory = directory or users.Directory(users.default_file())
    # With personal logins the shared password is not needed (and not accepted).
    password = os.environ.get("KORREKTUR_PASSWORD", "") if directory.active() \
        else _secret("KORREKTUR_PASSWORD", 16)
    token = _secret("KORREKTUR_EXPORT_TOKEN", 32)
    if library is None:
        root = os.environ.get("KORREKTUR_EDITION_ROOT")
        library = Library(Path(root) if root else None, parse_runs(os.environ.get("KORREKTUR_RUNS", "")))
    if store is None:
        store = Store(os.environ.get("KORREKTUR_DB", "korrekturen.sqlite"))

    def guarded(handler):
        async def wrapper(request: Request) -> Response:
            user = _basic_user(request, password, directory)
            if user is None:
                return Response("Passwort erforderlich.", status_code=401,
                                headers={"WWW-Authenticate": 'Basic realm="Korrektur", charset="UTF-8"'})
            request.state.editor = user
            try:
                return await handler(request)
            except NotFound as exc:
                return _error(str(exc), 404)
            except (KeyError, ValueError):
                return _error("Ungültige Anfrage.", 400)
        return wrapper

    def page_args(request: Request) -> tuple[str, int, str]:
        q = request.query_params
        return q["volume"], int(q["page"]), q.get("reading") or EDITION

    async def index(request: Request) -> Response:
        return HTMLResponse(INDEX_HTML)

    async def whoami(request: Request) -> Response:
        return JSONResponse({"editor": request.state.editor, "personal": directory.active()})

    async def volumes(request: Request) -> Response:
        return JSONResponse([{"id": v, "label": meta["label"], "readings": library.readings(v)}
                             for v, meta in VOLUMES.items()])

    async def page_list(request: Request) -> Response:
        volume = request.query_params["volume"]
        reading = request.query_params.get("reading") or EDITION
        counts = store.counts(volume)
        return JSONResponse([{"page": n, "corrected": counts.get(n, 0)}
                             for n in library.pages(volume, reading)])

    async def page(request: Request) -> Response:
        volume, nr, reading = page_args(request)
        src = library.source(volume, reading, nr)
        parsed = pages.parse(src.xml.read_text(encoding="utf-8"))
        done = store.current(volume, nr, reading)
        others: dict[str, dict[str, str]] = {}
        for other in library.readings(volume):
            if other == reading:
                continue
            try:
                alt = pages.parse(library.source(volume, other, nr).xml.read_text(encoding="utf-8"))
            except (NotFound, OSError):
                continue
            others[other] = {ln["id"]: ln["text"] for ln in alt["lines"]}
        lines = []
        for ln in parsed["lines"]:
            c = done.get(ln["id"])
            lines.append({
                "id": ln["id"], "source": ln["text"], "has_box": ln["bbox"] is not None,
                "bbox": ln["bbox"],
                "text": c["new_text"] if c else ln["text"],
                "corrected": bool(c and c["new_text"] != ln["text"]),
                "editor": c["editor"] if c else None,
                "others": {k: v[ln["id"]] for k, v in others.items() if ln["id"] in v},
            })
        width, height = parsed["width"], parsed["height"]
        if (not width or not height) and src.image.is_file():
            width, height = pages.image_size(src.image)   # boxes are then in image pixels
        return JSONResponse({"volume": volume, "page": nr, "reading": reading,
                             "locked_by": store.reading_of(volume, nr),
                             "image": src.image.is_file(), "width": width, "height": height,
                             "lines": lines})

    async def page_image(request: Request) -> Response:
        volume, nr, reading = page_args(request)
        src = library.source(volume, reading, nr)
        if not src.image.is_file():
            return Response(status_code=404)
        return Response(pages.page_jpeg(src.image), media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=3600"})

    async def line_image(request: Request) -> Response:
        volume, nr, reading = page_args(request)
        line_id = request.query_params["line"]
        src = library.source(volume, reading, nr)
        parsed = pages.parse(src.xml.read_text(encoding="utf-8"))
        line = next((ln for ln in parsed["lines"] if ln["id"] == line_id), None)
        if line is None or line["bbox"] is None or not src.image.is_file():
            return Response(status_code=404)
        data = pages.crop(src.image, (parsed["width"], parsed["height"]), line["bbox"])
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})

    async def save_line(request: Request) -> Response:
        if not _same_origin(request):
            return _error("Anfrage von fremder Seite abgelehnt.", 403)
        body = await request.json()
        volume, nr = str(body["volume"]), int(body["page"])
        reading, line_id = str(body.get("reading") or EDITION), str(body["line"])
        text, expected = str(body["text"]).strip(), str(body["expected"])
        if len(text) > MAX_LINE_CHARS or "\n" in text:
            return _error("Eine Zeile, höchstens 2000 Zeichen.", 400)
        src = library.source(volume, reading, nr)
        xml_text = src.xml.read_text(encoding="utf-8")
        line = next((ln for ln in pages.parse(xml_text)["lines"] if ln["id"] == line_id), None)
        if line is None:
            return _error(f"Keine Zeile «{line_id}» auf dieser Seite.", 404)
        try:
            row = store.save(volume=volume, page=nr, reading=reading, line_id=line_id,
                             source_text=line["text"], expected=expected, text=text,
                             editor=request.state.editor, source_md5=pages.md5(xml_text))
        except Conflict as exc:
            return _error(str(exc), 409, current=exc.current)
        return JSONResponse({"line": line_id, "text": row["new_text"],
                             "corrected": row["new_text"] != line["text"], "id": row.get("id")})

    async def export(request: Request) -> Response:
        """Every page with a save after ``since``: its corrected lines and, for a
        run's reading, the whole corrected PAGE XML. ``last_id`` is the cursor."""
        if not _bearer_ok(request, token):
            return Response("Token erforderlich.", status_code=401,
                            headers={"WWW-Authenticate": "Bearer"})
        try:
            since = int(request.query_params.get("since") or 0)
        except ValueError:
            return _error("since muss eine Zahl sein.", 400)
        out, last = [], since
        for volume, nr, reading, newest in store.changed_pages(since):
            last = max(last, newest)
            rows = store.current(volume, nr, reading)
            entry = {"volume": volume, "page": nr, "reading": reading, "last_id": newest,
                     "lines": [{"id": r["line_id"], "old": r["old_text"], "new": r["new_text"],
                                "editor": r["editor"], "at": r["created_at"]}
                               for r in rows.values()]}
            if reading != EDITION:
                try:
                    xml_text = library.source(volume, reading, nr).xml.read_text(encoding="utf-8")
                except NotFound:
                    entry["error"] = "Quelle nicht mehr vorhanden"
                else:
                    entry["pagexml"] = pages.apply(xml_text, {r["line_id"]: r["new_text"]
                                                             for r in rows.values()})
            out.append(entry)
        return JSONResponse({"since": since, "last_id": last, "pages": out})

    return Starlette(routes=[
        Route("/", guarded(index), methods=["GET"]),
        Route("/api/whoami", guarded(whoami), methods=["GET"]),
        Route("/api/volumes", guarded(volumes), methods=["GET"]),
        Route("/api/pages", guarded(page_list), methods=["GET"]),
        Route("/api/page", guarded(page), methods=["GET"]),
        Route("/api/line-image", guarded(line_image), methods=["GET"]),
        Route("/api/page-image", guarded(page_image), methods=["GET"]),
        Route("/api/line", guarded(save_line), methods=["POST"]),
        Route("/api/export", export, methods=["GET"]),
    ])


app = build_app() if (os.environ.get("KORREKTUR_PASSWORD")
                     or users.Directory(users.default_file()).active()) else None
