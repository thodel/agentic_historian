"""The correction page (correction_web/, #929): what it shows, stores and exports.

An edition checkout and a run folder are built in tmp; nothing leaves the process.
"""

import base64
import json
import sys

import pytest
from starlette.testclient import TestClient

PASSWORD = "a-long-enough-test-password"
TOKEN = "t" * 40
AUTH = ("anna", PASSWORD)
VOL = "a_v_1444_cyro"

XML = """<?xml version="1.0" encoding="UTF-8"?>
<PcGts xmlns="http://schema.primaresearch.org/PAGE/gts/pagecontent/2013-07-15">
  <Page imageFilename="p.jpg" imageWidth="400" imageHeight="200">
    <TextRegion id="r1"><Coords points="0,0 400,0 400,200 0,200"/>
      <TextLine id="l1"><Coords points="10,10 390,10 390,50 10,50"/>
        <Word id="w1"><Coords points="10,10 50,10 50,50 10,50"/><TextEquiv><Unicode>Jn</Unicode></TextEquiv></Word>
        <TextEquiv><Unicode>Jn dem namen gottes</Unicode></TextEquiv></TextLine>
      <TextLine id="l2"><Coords points="10,60 390,60 390,100 10,100"/>
        <TextEquiv><Unicode>{second}</Unicode></TextEquiv></TextLine>
    </TextRegion>
  </Page>
</PcGts>
"""


def _image(path, size=(800, 400)):
    for name in [n for n in list(sys.modules) if n == "PIL" or n.startswith("PIL.")]:
        if type(sys.modules[name]).__module__.startswith("unittest.mock"):
            del sys.modules[name]
    from PIL import Image
    Image.new("RGB", size, "white").save(path)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    ed = tmp_path / "disputation" / VOL
    (ed / "pagexml").mkdir(parents=True)
    (ed / "images").mkdir()
    (ed / "pagexml" / "page_16.xml").write_text(XML.replace("{second}", "amen"), encoding="utf-8")
    (ed / "pagexml" / "page_17.xml").write_text(XML.replace("{second}", ""), encoding="utf-8")
    _image(ed / "images" / "page_16.jpg")
    run = tmp_path / "carbon"
    d = run / "doc13922519_p0016"
    d.mkdir(parents=True)
    (d / "out.xml").write_text(XML.replace("{second}", "amen vnd"), encoding="utf-8")
    _image(d / "image.jpg", (400, 200))
    monkeypatch.setenv("KORREKTUR_PASSWORD", PASSWORD)
    monkeypatch.setenv("KORREKTUR_EXPORT_TOKEN", TOKEN)
    monkeypatch.setenv("KORREKTUR_EDITION_ROOT", str(tmp_path / "disputation"))
    monkeypatch.setenv("KORREKTUR_RUNS", f"carbon={run}")
    monkeypatch.setenv("KORREKTUR_DB", str(tmp_path / "k.sqlite"))
    from correction_web import app as appmod
    return TestClient(appmod.build_app()), tmp_path


def _save(client, line, expected, text, reading="edition", page=16, auth=AUTH):
    return client.post("/api/line", auth=auth, json={
        "volume": VOL, "page": page, "reading": reading, "line": line,
        "expected": expected, "text": text})


def test_no_secrets_no_start(monkeypatch):
    from correction_web import app as appmod
    monkeypatch.setenv("KORREKTUR_PASSWORD", "short")
    monkeypatch.setenv("KORREKTUR_EXPORT_TOKEN", TOKEN)
    with pytest.raises(appmod.ConfigError):
        appmod.build_app()
    monkeypatch.setenv("KORREKTUR_PASSWORD", PASSWORD)
    monkeypatch.setenv("KORREKTUR_EXPORT_TOKEN", "too-short")
    with pytest.raises(appmod.ConfigError):
        appmod.build_app()


def test_the_page_needs_the_password(setup):
    client, _ = setup
    assert client.get("/").status_code == 401
    assert client.get("/", auth=("x", "wrong-password-here")).status_code == 401
    assert client.get("/", auth=AUTH).status_code == 200


def test_volumes_readings_and_pages(setup):
    client, _ = setup
    vols = {v["id"]: v for v in client.get("/api/volumes", auth=AUTH).json()}
    assert vols[VOL]["readings"] == ["edition", "carbon"]
    assert vols["a_v_1443_hertwig"]["readings"] == ["edition"]
    pages = client.get("/api/pages", params={"volume": VOL}, auth=AUTH).json()
    assert [p["page"] for p in pages] == [16, 17]
    pages = client.get("/api/pages", params={"volume": VOL, "reading": "carbon"}, auth=AUTH).json()
    assert [p["page"] for p in pages] == [16]
    assert client.get("/api/pages", params={"volume": "nope"}, auth=AUTH).status_code == 404


def test_a_page_shows_its_lines_and_the_other_reading(setup):
    client, _ = setup
    p = client.get("/api/page", params={"volume": VOL, "page": 16}, auth=AUTH).json()
    assert [ln["text"] for ln in p["lines"]] == ["Jn dem namen gottes", "amen"]
    assert p["lines"][1]["others"] == {"carbon": "amen vnd"}
    assert p["image"] is True


def test_a_line_image_is_cut_from_the_page_scaled_to_the_image(setup):
    client, _ = setup
    r = client.get("/api/line-image", params={"volume": VOL, "page": 16, "line": "l1"}, auth=AUTH)
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    from PIL import Image
    import io
    img = Image.open(io.BytesIO(r.content))
    # the box is 380×40 at 400×200; the image is twice that, plus 12 px margin
    assert img.size == (784, 104)


def test_save_conflict_and_history(setup):
    client, _ = setup
    r = _save(client, "l2", "amen", "Amen")
    assert r.status_code == 200 and r.json()["corrected"] is True
    # someone who still sees "amen" is told, with the current text
    r = _save(client, "l2", "amen", "amen.")
    assert r.status_code == 409 and r.json()["current"] == "Amen"
    p = client.get("/api/page", params={"volume": VOL, "page": 16}, auth=AUTH).json()
    assert p["lines"][1]["text"] == "Amen" and p["lines"][1]["editor"] == "anna"
    assert p["lines"][1]["source"] == "amen"


def test_one_reading_per_page(setup):
    client, _ = setup
    assert _save(client, "l2", "amen vnd", "amen vnnd", reading="carbon").status_code == 200
    r = _save(client, "l2", "amen", "Amen")
    assert r.status_code == 409 and "carbon" in r.json()["error"]


def test_a_cross_site_post_is_refused(setup):
    client, _ = setup
    r = client.post("/api/line", auth=AUTH, headers={"origin": "https://evil.example"},
                    json={"volume": VOL, "page": 16, "line": "l2", "expected": "amen", "text": "x"})
    assert r.status_code == 403


def test_export_needs_the_token_not_the_password(setup):
    client, _ = setup
    assert client.get("/api/export").status_code == 401
    assert client.get("/api/export", auth=AUTH).status_code == 401
    auth = {"authorization": f"Bearer {TOKEN}"}
    assert client.get("/api/export", headers=auth).json() == {"since": 0, "last_id": 0, "pages": []}


def test_export_since_and_corrected_pagexml(setup):
    client, _ = setup
    auth = {"authorization": f"Bearer {TOKEN}"}
    _save(client, "l2", "amen", "Amen")
    # refused: page 16 is corrected in the edition's reading now
    assert _save(client, "l1", "Jn dem namen gottes", "x", reading="carbon").status_code == 409
    _save(client, "l1", "Jn dem namen gottes", "Jn dem namē gottes", page=17)
    out = client.get("/api/export", headers=auth).json()
    assert out["last_id"] == 2
    assert [(p["page"], p["reading"]) for p in out["pages"]] == [(16, "edition"), (17, "edition")]
    assert out["pages"][0]["lines"] == [
        {"id": "l2", "old": "amen", "new": "Amen", "editor": "anna", "at": out["pages"][0]["lines"][0]["at"]}]
    assert "pagexml" not in out["pages"][0]
    assert client.get("/api/export", params={"since": 2}, headers=auth).json()["pages"] == []


def test_export_of_a_run_reading_carries_the_corrected_xml(setup, tmp_path):
    client, _ = setup
    auth = {"authorization": f"Bearer {TOKEN}"}
    assert _save(client, "l1", "Jn dem namen gottes", "Jn dem namen gottes /", reading="carbon").status_code == 200
    page = client.get("/api/export", headers=auth).json()["pages"][0]
    from correction_web import pages
    parsed = pages.parse(page["pagexml"])
    assert [ln["text"] for ln in parsed["lines"]] == ["Jn dem namen gottes /", "amen vnd"]
    assert "<Word" not in page["pagexml"].split('id="l2"')[0]   # l1's words are gone
    assert 'xmlns="http://schema.primaresearch.org/PAGE/gts/pagecontent/2013-07-15"' in page["pagexml"]
    assert "ns0:" not in page["pagexml"]


def test_line_text_is_the_lines_own_not_its_first_word():
    from correction_web import pages
    assert pages.parse(XML.replace("{second}", ""))["lines"][0]["text"] == "Jn dem namen gottes"


def test_parse_runs():
    from correction_web.app import parse_runs
    assert {k: str(v) for k, v in parse_runs("carbon=/a; opus=/b ;edition=/c;bad").items()} == \
        {"carbon": "/a", "opus": "/b"}


def test_personal_logins_replace_the_shared_password(setup):
    client, tmp_path = setup
    from correction_web import users
    users.set_password(tmp_path / "users.json", "berta", "berta-ihr-passwort")
    assert client.get("/", auth=AUTH).status_code == 401              # shared password no longer
    assert client.get("/", auth=("berta", "wrong-password-x")).status_code == 401
    assert client.get("/", auth=("anna", "berta-ihr-passwort")).status_code == 401
    assert client.get("/api/whoami", auth=("Berta", "berta-ihr-passwort")).json() == \
        {"editor": "berta", "personal": True}
    assert _save(client, "l2", "amen", "Amen", auth=("berta", "berta-ihr-passwort")).status_code == 200
    p = client.get("/api/page", params={"volume": VOL, "page": 16},
                   auth=("berta", "berta-ihr-passwort")).json()
    assert p["lines"][1]["editor"] == "berta"
    # a new password takes effect without a restart; the old one stops working
    users.set_password(tmp_path / "users.json", "berta", "ein-neues-passwort")
    assert client.get("/", auth=("berta", "berta-ihr-passwort")).status_code == 401
    assert client.get("/", auth=("berta", "ein-neues-passwort")).status_code == 200


def test_the_app_starts_on_personal_logins_alone(setup, monkeypatch):
    _, tmp_path = setup
    from correction_web import app as appmod, users
    users.set_password(tmp_path / "users.json", "carla", "carla-ihr-passwort")
    monkeypatch.delenv("KORREKTUR_PASSWORD")
    client = TestClient(appmod.build_app())
    assert client.get("/", auth=("carla", "carla-ihr-passwort")).status_code == 200
    assert client.get("/", auth=("x", "")).status_code == 401


def test_users_file_keeps_hashes_not_passwords(tmp_path):
    import pytest as _pt
    from correction_web import users
    f = tmp_path / "users.json"
    users.set_password(f, "dora", "dora-ihr-passwort")
    assert "dora-ihr-passwort" not in f.read_text()
    assert oct(f.stat().st_mode & 0o777) == "0o600"
    with _pt.raises(ValueError):
        users.set_password(f, "Dora Muster", "lang-genug-passwort")
    with _pt.raises(ValueError):
        users.set_password(f, "dora", "kurz")
    assert users.remove(f, "dora") and users.load(f) == {}


def test_the_whole_page_with_its_line_boxes(setup):
    client, _ = setup
    p = client.get("/api/page", params={"volume": VOL, "page": 16}, auth=AUTH).json()
    assert (p["width"], p["height"]) == (400, 200)
    assert p["lines"][0]["bbox"] == [10, 10, 390, 50]
    r = client.get("/api/page-image", params={"volume": VOL, "page": 16}, auth=AUTH)
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert client.get("/api/page-image", params={"volume": VOL, "page": 17}, auth=AUTH).status_code == 404
    assert client.get("/api/page-image", params={"volume": VOL, "page": 16}).status_code == 401


def test_a_run_page_finds_its_image_under_any_of_its_names(tmp_path):
    from correction_web.pages import Library
    run = tmp_path / "run"
    d = run / "doc13922519_p0173"
    d.mkdir(parents=True)
    (d / "out.xml").write_text(XML.replace("{second}", ""), encoding="utf-8")
    ed = tmp_path / "disputation"
    (ed / VOL / "images").mkdir(parents=True)
    _image(ed / VOL / "images" / "page_173.jpg")
    lib = Library(ed, {"carbon": run})
    assert lib.source(VOL, "carbon", 173).image == ed / VOL / "images" / "page_173.jpg"
    _image(d / "image_gateway.jpg")
    assert lib.source(VOL, "carbon", 173).image.name == "image_gateway.jpg"
    _image(d / "image.orig.jpg")
    (d / "image.orig.jpg").rename(d / "image.orig")
    assert lib.source(VOL, "carbon", 173).image.name == "image.orig"
