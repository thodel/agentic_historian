"""A run's page folders go to the private handoff dataset (1.12.2026)."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

from ruemlang import handoff  # noqa: E402


def _run(tmp_path):
    root = tmp_path / "cyro-carbon-50"
    for nr, files in ((4, ("image_gateway.jpg", "image.orig", "machine.xml", "gt.xml", "reading.json")),
                      (55, ("image.orig", "machine.xml", "machine.json", "reading.json", "out.xml")),
                      (56, ("image_gateway.jpg",)),                  # no recognition: nothing to read
                      (57, ("machine.xml",))):                       # no image
        d = root / f"doc13922519_p{nr:04d}"
        d.mkdir(parents=True)
        for f in files:
            (d / f).write_text("x")
    (root / "sample.json").write_text("{}")
    (root / "uploaded.json").write_text("{}")
    return root


def test_only_what_a_reader_needs_goes_and_the_gateway_image_first(tmp_path):
    root = _run(tmp_path)
    files = handoff.files_to_send(root, None)
    assert files == ["sample.json",
                     "doc13922519_p0004/image_gateway.jpg", "doc13922519_p0004/machine.xml",
                     "doc13922519_p0004/gt.xml", "doc13922519_p0004/reading.json",
                     "doc13922519_p0055/image.orig", "doc13922519_p0055/machine.xml",
                     "doc13922519_p0055/machine.json", "doc13922519_p0055/reading.json",
                     "doc13922519_p0055/out.xml"]
    assert handoff.files_to_send(root, {55}) == files[:1] + files[5:]


def test_the_upload_is_private_into_the_one_repository(tmp_path, monkeypatch):
    import huggingface_hub

    root, calls = _run(tmp_path), []

    class Api:
        def __init__(self, token=None):
            pass

        def create_repo(self, repo, **kw):
            calls.append(("create", repo, kw))

        def repo_info(self, repo, **kw):
            return SimpleNamespace(private=True)

        def upload_folder(self, **kw):
            calls.append(("upload", kw))

    monkeypatch.setattr(huggingface_hub, "HfApi", Api)
    args = SimpleNamespace(out=str(root), pages="55", dry_run=False)
    assert handoff.run(args) == 0
    assert calls[0] == ("create", handoff.HANDOFF_REPO,
                        {"repo_type": "dataset", "private": True, "exist_ok": True})
    up = calls[1][1]
    assert up["repo_id"] == handoff.HANDOFF_REPO and up["path_in_repo"] == "cyro-carbon-50"
    assert "doc13922519_p0004/gt.xml" not in up["allow_patterns"]
    assert "doc13922519_p0055/image.orig" in up["allow_patterns"]


def test_a_public_repository_is_refused(tmp_path, monkeypatch):
    import huggingface_hub

    class Api:
        def __init__(self, token=None):
            pass

        def create_repo(self, *a, **kw):
            pass

        def repo_info(self, *a, **kw):
            return SimpleNamespace(private=False)

        def upload_folder(self, **kw):
            raise AssertionError("never sent")

    monkeypatch.setattr(huggingface_hub, "HfApi", Api)
    with pytest.raises(SystemExit, match="public"):
        handoff.run(SimpleNamespace(out=str(_run(tmp_path)), pages=None, dry_run=False))


def test_the_mcp_step_is_a_dry_run_unless_asked():
    from mcp_atr import transkribus as t

    argv = t.pipeline_argv("handoff", "cyro-carbon-50", pages="4-8,55-66")
    assert argv[2:4] == ["handoff", "--out"] and argv[-3:] == ["--pages", "4-8,55-66", "--dry-run"]
    assert "--dry-run" not in t.pipeline_argv("handoff", "cyro-carbon-50", upload=True)
    assert "--collection" not in argv


def test_the_cli_knows_the_step():
    from ruemlang import pipeline
    args = pipeline.build_parser().parse_args(["handoff", "--out", "x", "--pages", "4-8"])
    assert args.func is handoff.run and args.pages == "4-8" and not args.dry_run


def test_pull_writes_inputs_only_and_never_over_what_is_there(tmp_path, monkeypatch):
    import huggingface_hub
    hub = tmp_path / "hub"

    def fake_download(repo, repo_type, token, allow_patterns, local_dir):
        for rel in ("cyro-offline/doc13922519_p0070/image.orig", "cyro-offline/doc13922519_p0070/machine.xml",
                    "cyro-offline/doc13922519_p0070/page.json", "cyro-offline/doc13922519_p0070/reading.json",
                    "cyro-offline/doc13922519_p0071/machine.xml"):
            f = Path(local_dir) / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("hub")
        return local_dir

    monkeypatch.setattr(huggingface_hub, "snapshot_download", fake_download)
    root = tmp_path / "cyro-offline"
    (root / "doc13922519_p0071").mkdir(parents=True)
    (root / "doc13922519_p0071" / "machine.xml").write_text("mine")
    assert handoff.pull(root, None) == 0
    assert (root / "doc13922519_p0070" / "machine.xml").read_text() == "hub"
    assert not (root / "doc13922519_p0070" / "reading.json").exists(), "a reading is never pulled"
    assert (root / "doc13922519_p0071" / "machine.xml").read_text() == "mine"
