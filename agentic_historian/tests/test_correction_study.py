"""The correction trial of #964 M2 (correction_web/study.py): order, conditions, what is logged."""

import json
import sys

import pytest
from starlette.testclient import TestClient

ANNA = ("anna", "anna-ihr-passwort")
BERT = ("bert", "bert-sein-passwort")


def _png(path):
    for name in [n for n in list(sys.modules) if n == "PIL" or n.startswith("PIL.")]:
        if type(sys.modules[name]).__module__.startswith("unittest.mock"):
            del sys.modules[name]
    from PIL import Image
    Image.new("RGB", (60, 10), "white").save(path)


def _manifest(folder, ohne_marks=()):
    letters = [
        {"id": "7", "order": 1, "condition": "mit",
         "lines": [{"id": "p1__0", "page": "p1", "text": "Unser frundtlich", "marks": [1]},
                   {"id": "p1__1", "page": "p1", "text": "willig dienst", "marks": []}]},
        {"id": "9", "order": 2, "condition": "ohne",
         "lines": [{"id": "p2__0", "page": "p2", "text": "lieben herren", "marks": list(ohne_marks)}]},
    ]
    (folder / "lines").mkdir(parents=True, exist_ok=True)
    for x in letters:
        for ln in x["lines"]:
            _png(folder / "lines" / f"{ln['id']}.png")
    (folder / "manifest.json").write_text(json.dumps({"study": "test", "letters": letters}), encoding="utf-8")


@pytest.fixture
def client(tmp_path, monkeypatch):
    from correction_web import study, users
    _manifest(tmp_path / "data")
    users.set_password(tmp_path / "users.json", *ANNA)
    users.set_password(tmp_path / "users.json", *BERT)
    monkeypatch.setenv("M2_DB", str(tmp_path / "m2.sqlite"))
    monkeypatch.setenv("M2_DATA", str(tmp_path / "data"))
    log = study.Log(tmp_path / "m2.sqlite")
    return TestClient(study.build_app(log=log)), log


def test_needs_personal_logins(tmp_path, monkeypatch):
    from correction_web import study
    _manifest(tmp_path / "data")
    monkeypatch.setenv("M2_DB", str(tmp_path / "m2.sqlite"))
    monkeypatch.setenv("M2_DATA", str(tmp_path / "data"))
    with pytest.raises(study.ConfigError):
        study.build_app()


def test_manifest_may_not_mark_a_letter_without_marks(tmp_path):
    from correction_web import study
    _manifest(tmp_path, ohne_marks=[0])
    with pytest.raises(study.ConfigError):
        study.Trial(tmp_path)


def test_login_required(client):
    c, _ = client
    assert c.get("/api/state").status_code == 401
    assert c.get("/api/state", auth=("anna", "falsch")).status_code == 401


def test_letters_in_order_and_closed_once_finished(client):
    c, log = client
    s = c.get("/api/state", auth=ANNA).json()
    assert s["current"] == "7" and [x["condition"] for x in s["letters"]] == ["mit", "ohne"]
    assert c.get("/api/letter?id=9", auth=ANNA).status_code == 403          # not yet its turn
    x = c.get("/api/letter?id=7", auth=ANNA).json()
    assert x["lines"][0]["marks"] == [1]
    h = {"Origin": "http://testserver"}
    assert c.post("/api/finish", json={"letter": "7"}, auth=ANNA, headers=h).status_code == 409  # lines open
    for ln in ("p1__0", "p1__1"):
        assert c.post("/api/line", json={"letter": "7", "line": ln, "text": "x y", "active_ms": 1500},
                      auth=ANNA, headers=h).status_code == 200
    assert c.post("/api/finish", json={"letter": "7"}, auth=ANNA, headers=h).json()["next"] == "9"
    assert c.post("/api/line", json={"letter": "7", "line": "p1__0", "text": "z"}, auth=ANNA, headers=h).status_code == 409
    assert c.get("/api/letter?id=7", auth=ANNA).status_code == 403
    assert c.get("/api/state", auth=BERT).json()["current"] == "7"           # each person on their own
    assert c.get("/api/letter?id=9", auth=ANNA).json()["lines"][0]["marks"] == []


def test_save_logs_condition_from_manifest_not_browser(client):
    c, log = client
    h = {"Origin": "http://testserver"}
    c.post("/api/event", json={"letter": "7", "line": "p1__0", "kind": "focus", "client_ms": 10}, auth=ANNA, headers=h)
    r = c.post("/api/line", json={"letter": "7", "line": "p1__0", "text": " Unser fründtlich ",
                                  "active_ms": 4200, "condition": "ohne"}, auth=ANNA, headers=h)
    assert r.status_code == 200
    rows = [r for r in log.rows() if r["kind"] == "save"]
    assert len(rows) == 1
    row = rows[0]
    assert (row["editor"], row["condition"], row["old_text"], row["new_text"], row["active_ms"]) == \
        ("anna", "mit", "Unser frundtlich", "Unser fründtlich", 4200)
    assert json.loads(row["marks"]) == [1]
    c.post("/api/line", json={"letter": "7", "line": "p1__0", "text": "Unnser fründtlich"}, auth=ANNA, headers=h)
    assert [r["old_text"] for r in log.rows() if r["kind"] == "save"][-1] == "Unser fründtlich"


def test_rejects_foreign_origin_unknown_lines_and_images(client):
    c, _ = client
    r = c.post("/api/line", json={"letter": "7", "line": "p1__0", "text": "x"}, auth=ANNA,
               headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and "fremder Seite" in r.json()["error"]
    assert c.post("/api/line", json={"letter": "7", "line": "nope", "text": "x"}, auth=ANNA).status_code == 404
    assert c.get("/api/line-image?letter=7&line=p1__0", auth=ANNA).status_code == 200
    assert c.get("/api/line-image?letter=9&line=p2__0", auth=ANNA).status_code == 404   # not its turn
    assert c.get("/api/line-image?letter=7&line=../m2", auth=ANNA).status_code == 404


def test_imports_without_the_old_pages_secrets(tmp_path):
    """On tei the old correction page's users.json still exists; importing the trial
    must not build that page (it would demand KORREKTUR_EXPORT_TOKEN and crash)."""
    import os
    import subprocess
    from pathlib import Path

    from correction_web import users
    old = tmp_path / "old-users.json"
    users.set_password(old, *ANNA)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("KORREKTUR_", "M2_"))}
    env["KORREKTUR_USERS"] = str(old)
    root = Path(__file__).resolve().parents[1]
    r = subprocess.run([sys.executable, "-c", "import correction_web.study"], cwd=root, env=env,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-600:]
