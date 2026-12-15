"""#942 — the checks that cost a person a round trip, on UBELIX, read-only.

* #937 ``slurm``: 20.11.2026, fedmin1 22861171 failed after 39 s; *why* stood
  only in ``~/ubelix/logs/fedmin1-22861171.out`` and came back by hand.
* #938 ``weights``: the purge of 06.12. took the weights of at least 20 runs
  (training-atr-models#440); since #443 a run copies itself to the share, but
  nothing on tei could tell whether the copy is there and whole.
* #939 ``readings``: 24.11., step 3 of training-atr-models#427 waited for a
  person to list ``readings/`` with samples and CER.

Run as sshd runs the forced command: the request in ``SSH_ORIGINAL_COMMAND``,
``sacct`` a stub, the login node a tmp dir.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

import config
from mcp_atr import ubelix

SCRIPT = PKG.parent / "deploy" / "ubelix-ro" / "atr-mcp-ro"
TRAINER_ID = "20261009T150138Z-qwen3.5-4b-german-kurrent-xvi-xix-v1"
MODEL = "qwen3.5-4b-german-kurrent-xvi-xix-v1"


@pytest.fixture
def node(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "sacct").write_text(
        f'#!/bin/sh\necho "sacct $*" >> "{tmp_path / "called"}"\n'
        'echo "fedmin1|FAILED|2026-11-20T10:41:07|2026-11-20T14:20:29|2026-11-20T14:21:10|00:00:41|1:0"\n')
    (bin_dir / "sacct").chmod(0o755)
    runs, logs, research = tmp_path / "runs", tmp_path / "logs", tmp_path / "research"
    jobs = runs / "jobs"
    (jobs / TRAINER_ID).mkdir(parents=True)
    logs.mkdir()
    research.mkdir()

    def run(request, extra=None):
        env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "USER": "th19c587", "HOME": str(tmp_path),
               "ATR_MCP_RO_JOBS": str(jobs), "ATR_MCP_RO_RUNS": str(runs),
               "ATR_MCP_RO_LOGS": str(logs), "ATR_MCP_RO_RESEARCH": str(research),
               "SSH_ORIGINAL_COMMAND": request, **(extra or {})}
        return subprocess.run([sys.executable, str(SCRIPT)], env=env, capture_output=True,
                              text=True, timeout=60, check=False)

    run.runs, run.jobs, run.logs, run.research = runs, jobs, logs, research
    run.called = tmp_path / "called"
    return run


def answer(done):
    assert done.returncode in (0, 1), done.stderr
    return json.loads(done.stdout)


# ── #937 slurm ───────────────────────────────────────────────────────────────

FEDMIN_LOG = (
    "Preparing worktree (detached HEAD d0de868)\n"
    f"== qwen35-4b-kurrent-xvi-xix-v1: {TRAINER_ID} (Qwen/Qwen3.5-4B) bf16 prompt=training_render\n"
    "Traceback (most recent call last):\n"
    "ValueError: The checkpoint you are trying to load has model type `qwen3_5` but "
    "Transformers does not recognize this architecture.\n")


def test_slurm_says_why_a_job_failed_and_which_record_it_belongs_to(node):
    (node.logs / "fedmin1-22861173.out").write_text(FEDMIN_LOG)
    out = answer(node("slurm 22861173"))
    assert out["slurm"]["state"] == "FAILED" and out["slurm"]["exit"] == "1:0"
    assert out["slurm"]["elapsed"] == "00:00:41"
    assert any("qwen3_5" in line for line in out["log"]["tail"])
    assert out["log"]["path"].endswith("fedmin1-22861173.out")
    assert out["record_ids"] == [TRAINER_ID]
    assert "sacct -j 22861173 -u th19c587 -X -n -P" in node.called.read_text()


def test_slurm_finds_a_train_jobs_record_in_its_attempt_line(node):
    (node.logs / "train-24925695.out").write_text(
        "== SIF: /x/vlm-train-tf5.sif (transformers 5.17.0)\n"
        f"== attempt 1 — job {TRAINER_ID} (prepared) on gnode27 2026-12-12T11:00:00+01:00\n"
        + "".join(f"step {i}\n" for i in range(300)))
    out = answer(node("slurm 24925695 5"))
    assert out["record_ids"] == [TRAINER_ID]           # from the head, though the tail is steps
    assert out["log"]["tail"] == [f"step {i}" for i in range(295, 300)]


def test_slurm_without_a_log_says_so_and_keeps_the_state(node):
    out = answer(node("slurm 1"))
    assert out["log"] is None and out["record_ids"] == [] and out["slurm"]["state"] == "FAILED"


def test_slurm_lines_are_capped(node):
    (node.logs / "x-7.out").write_text("".join(f"{i}\n" for i in range(1000)))
    assert len(answer(node("slurm 7 999"))["log"]["tail"]) == 200


# ── #938 weights ─────────────────────────────────────────────────────────────

def _record(node, **extra):
    data = {"id": TRAINER_ID, "status": "completed", "request": {"model_id": MODEL, "secret": "x"}}
    data.update(extra)
    (node.jobs / TRAINER_ID / "job.json").write_text(json.dumps(data))


def _weights(root, sizes):
    root.mkdir(parents=True, exist_ok=True)
    for name, size in sizes.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(b"x" * size)


FILES = {"adapter_model.safetensors": 4096, "adapter_config.json": 300, "metadata.json": 120}


def test_a_complete_copy_on_the_share_is_safe(node):
    _record(node, share_copy={"path": "/storage/x/trained-ubelix/" + MODEL, "ok": True})
    _weights(node.runs / "trained" / MODEL, FILES)
    _weights(node.research / "trained-ubelix" / MODEL, FILES)
    out = answer(node("weights " + TRAINER_ID))
    assert out["verdict"] == "safe" and out["share"]["difference"] == []
    assert out["share_copy"]["ok"] is True and out["model_id"] == MODEL
    assert out["scratch"]["files"] == 3 and out["scratch"]["bytes"] == sum(FILES.values())
    assert "secret" not in json.dumps(out)                  # the request is not handed out


def test_a_copy_with_a_short_file_is_incomplete_and_names_it(node):
    _record(node)
    _weights(node.runs / "trained" / MODEL, FILES)
    _weights(node.research / "trained-ubelix" / MODEL, {**FILES, "adapter_model.safetensors": 10})
    out = answer(node("weights " + TRAINER_ID))
    assert out["verdict"] == "incomplete"
    assert out["share"]["difference"] == ["adapter_model.safetensors: 10 bytes, not 4096"]


def test_a_copy_published_from_is_safe_and_says_the_card_changed(node):
    """15.12.2026: publish_to_hub wrote the model card, a licence and the push
    into the share copy of ladder-med-qwen35-9b-v2, and it read "incomplete"."""
    _record(node)
    _weights(node.runs / "trained" / MODEL, {**FILES, "README.md": 5184})
    _weights(node.research / "trained-ubelix" / MODEL,
             {**FILES, "README.md": 23567, "LICENSE": 1102, "metadata.json": 304})
    out = answer(node("weights " + TRAINER_ID))
    assert out["verdict"] == "safe" and out["share"]["difference"] == []
    assert out["share"]["card_changes"] == [
        "unexpected LICENSE", "README.md: 23567 bytes, not 5184", "metadata.json: 304 bytes, not 120"]


def test_a_card_file_cannot_hide_a_short_weight_or_a_missing_card(node):
    _record(node)
    _weights(node.runs / "trained" / MODEL, FILES)
    short = {**FILES, "adapter_model.safetensors": 10, "LICENSE": 1}
    _weights(node.research / "trained-ubelix" / MODEL, short)
    out = answer(node("weights " + TRAINER_ID))
    assert out["verdict"] == "incomplete"
    assert out["share"]["difference"] == ["adapter_model.safetensors: 10 bytes, not 4096"]
    (node.research / "trained-ubelix" / MODEL / "adapter_model.safetensors").write_bytes(b"x" * 4096)
    (node.research / "trained-ubelix" / MODEL / "metadata.json").unlink()
    out = answer(node("weights " + TRAINER_ID))
    assert out["verdict"] == "incomplete" and out["share"]["difference"] == ["missing metadata.json"]
    assert out["share"]["card_changes"] == ["unexpected LICENSE"], "a missing card is no card change"


def test_an_extra_file_that_is_not_a_card_is_still_unexpected(node):
    _record(node)
    _weights(node.runs / "trained" / MODEL, FILES)
    _weights(node.research / "trained-ubelix" / MODEL, {**FILES, "optimizer.pt": 5})
    out = answer(node("weights " + TRAINER_ID))
    assert out["verdict"] == "incomplete" and out["share"]["difference"] == ["unexpected optimizer.pt"]
    assert "card_changes" not in out["share"]


def test_weights_only_on_scratch_carry_the_purge_date(node):
    _record(node, registration="THE WEIGHTS ARE ON SCRATCH ONLY: no backup root")
    _weights(node.runs / "trained" / MODEL, FILES)
    old = time.time() - 10 * 86400
    for f in (node.runs / "trained" / MODEL).iterdir():
        os.utime(f, (old, old))
    out = answer(node("weights " + TRAINER_ID))
    assert out["verdict"] == "scratch_only"
    expected = time.strftime("%Y-%m-%d", time.gmtime(old + 30 * 86400))
    assert out["scratch"]["purge_after"] == expected


def test_weights_gone_from_both_are_missing(node):
    _record(node)
    assert answer(node("weights " + TRAINER_ID))["verdict"] == "missing"


@pytest.mark.parametrize("model_id", ["../../etc", "", None, "A/B"])
def test_a_model_id_that_could_climb_out_is_not_followed(node, model_id):
    _record(node, request={"model_id": model_id})
    out = answer(node("weights " + TRAINER_ID))
    assert out["error"] == "the record names no model_id" and "verdict" not in out


def test_record_hands_out_share_copy(node):
    _record(node, share_copy={"path": "/storage/x", "ok": True})
    out = answer(node("record " + TRAINER_ID))
    assert out["share_copy"] == {"path": "/storage/x", "ok": True}


# ── #939 readings ────────────────────────────────────────────────────────────

def _set(node, name="federal-minutes", md5_ok=True):
    root = node.research / "eval_sets" / name
    (root / "data").mkdir(parents=True)
    (root / "readings").mkdir()
    val = root / "data" / "val.jsonl"
    val.write_text('{"image": "a.png", "text": "x"}\n' * 3)
    md5 = hashlib.md5(val.read_bytes()).hexdigest() if md5_ok else "0" * 32
    (root / "evalset.json").write_text(json.dumps(
        {"lines": 2751, "documents": 111, "chars": 114960, "val_jsonl_md5": md5,
         "revision": "36b190b", "repo": "dh-unibe/x"}))
    r = root / "readings"
    (r / "kraken-german-xix-v1-baselines.json").write_text(json.dumps(
        {"engine": "kraken", "model": "kraken-german-xix-v1", "samples": 2751, "cer": 0.125}))
    (r / "kraken-german-xix-v1-baselines.raw.jsonl").write_text("{}\n")
    (r / "trocr-full-v1.json").write_text(json.dumps(
        {"checkpoint": "/x/trocr-full-v1", "beam_size": 4, "samples": 2751, "cer": 0.058,
         "examples": [{"reference": "y" * 1000}]}))
    (r / "report_qwen3vl-xix-v2.json").write_text(json.dumps(
        {"adapter": "dh-unibe/qwen3vl-german-xix-v2", "samples": 2751, "cer": 0.0765}))
    (r / "tau.json").write_text("{}")
    (r / "margin-generic.json").write_text("{}")
    scratch = node.jobs / ("evalset-" + name)
    scratch.mkdir()
    (scratch / "report_qwen35-4b-xix-v2.json").write_text(json.dumps(
        {"adapter": "dh-unibe/qwen3.5-4b-german-xix-v2", "samples": 2751, "cer": 0.068}))
    (scratch / "report_qwen3vl-xix-v2.json").write_text(json.dumps(
        {"adapter": "dh-unibe/qwen3vl-german-xix-v2", "samples": 2751, "cer": 0.0765}))
    return root


def test_readings_list_every_reading_with_samples_cer_and_engine(node):
    _set(node)
    out = answer(node("readings federal-minutes"))
    assert out["evalset"]["lines"] == 2751 and out["evalset"]["md5_matches"] is True
    by = {r["name"]: r for r in out["readings"]}
    assert set(by) == {"kraken-german-xix-v1-baselines", "trocr-full-v1", "report_qwen3vl-xix-v2"}
    assert by["kraken-german-xix-v1-baselines"]["engine"] == "kraken"
    assert by["kraken-german-xix-v1-baselines"]["raw_jsonl"] is True
    assert by["trocr-full-v1"]["engine"] == "trocr" and by["trocr-full-v1"]["raw_jsonl"] is False
    assert by["report_qwen3vl-xix-v2"]["engine"] == "vlm"
    assert all(r["samples"] == 2751 for r in out["readings"])
    assert "examples" not in json.dumps(out)
    assert {r["name"] for r in out["results"]} == {"tau.json", "margin-generic.json"}


def test_reports_still_on_scratch_say_whether_they_were_copied(node):
    _set(node)
    out = answer(node("readings federal-minutes"))
    by = {r["name"]: r for r in out["scratch_reports"]}
    assert by["report_qwen35-4b-xix-v2"]["copied"] is False
    assert by["report_qwen3vl-xix-v2"]["copied"] is True
    assert re.match(r"^20[0-9]{2}-[0-9]{2}-[0-9]{2}$", by["report_qwen35-4b-xix-v2"]["purge_after"])


def test_a_set_whose_val_jsonl_changed_says_so(node):
    _set(node, md5_ok=False)
    assert answer(node("readings federal-minutes"))["evalset"]["md5_matches"] is False


def test_an_unknown_set_is_an_answer(node):
    assert answer(node("readings nope"))["error"] == "no such set under eval_sets/"


# ── both sides refuse ────────────────────────────────────────────────────────

@pytest.mark.parametrize("request_", [
    "slurm", "slurm x", "slurm 1 2 3", "slurm 1;id", "slurm 1 -5", "slurm ../1",
    "weights", "weights ../x", "weights " + TRAINER_ID + " x",
    "readings", "readings ../../etc", "readings a/b", "readings .hidden", "readings Fed",
    "readings a b",
])
def test_malformed_requests_exit_2_and_run_nothing(node, request_):
    done = node(request_)
    assert done.returncode == 2 and "refused" in done.stderr, (request_, done.stdout)
    assert not node.called.exists()


@pytest.fixture
def configured(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ATR_UBELIX_SSH_HOST", "th19c587@submit02.unibe.ch")
    monkeypatch.setattr(config, "ATR_UBELIX_SSH_KEY", str(tmp_path / "k"))


def test_tei_sends_fixed_requests_and_parses_the_answers(configured, monkeypatch):
    seen = []

    def fake_run(argv, **kw):
        seen.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"verdict": "safe"}), stderr="")

    monkeypatch.setattr(ubelix.subprocess, "run", fake_run)
    assert ubelix.weights(TRAINER_ID)["verdict"] == "safe"
    assert ubelix.readings("federal-minutes")["ok"] is True
    ubelix.slurm("24925695", 10_000)
    assert seen[0][-2:] == ["weights", TRAINER_ID]
    assert seen[1][-2:] == ["readings", "federal-minutes"]
    assert seen[2][-3:] == ["slurm", "24925695", "200"]          # lines clamped
    assert all(a[:4] == ["ssh", "-T", "-i", a[3]] and "BatchMode=yes" in a for a in seen)


@pytest.mark.parametrize("call,bad", [
    (lambda b: ubelix.slurm(b), "1;id"), (lambda b: ubelix.slurm(b), "x"),
    (lambda b: ubelix.weights(b), "../x"), (lambda b: ubelix.readings(b), "../etc"),
    (lambda b: ubelix.readings(b), "a/b"), (lambda b: ubelix.readings(b), ""),
])
def test_tei_refuses_before_ssh(configured, monkeypatch, call, bad):
    monkeypatch.setattr(ubelix.subprocess, "run", lambda *a, **k: pytest.fail("ssh was called"))
    assert call(bad)["ok"] is False


def test_both_sides_use_the_same_set_pattern():
    theirs = re.search(r'SET_RE = re\.compile\(r"([^"]+)"\)', SCRIPT.read_text()).group(1)
    assert ubelix.SET_RE.pattern == theirs


# ── #940 heldout ─────────────────────────────────────────────────────────────

CLEAN_OUT = (f"clean: {TRAINER_ID}\n"
             "  7566 of 7566 entries name a document; none reserved\n"
             "  manifest pages_train.lst: 7566 entries, 7566 name a document; "
             "reserved_pages in the record: 3711\n"
             "  registry: 480 documents in german-kurrent-xvi-xix-v1 (130), german-medieval-v1 (350)\n")
CROSSED_OUT = (f"crossed: {TRAINER_ID}\n  3091 training pages from 345 held-out documents\n")


@pytest.fixture
def heldout_node(node, tmp_path):
    """apptainer as a stub that logs its argv and answers like the script did on
    12.12.2026; a checkout with the script, an image file, one record."""
    repo = tmp_path / "training-atr-models"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts" / "heldout_boundary.py").write_text("# stand-in\n")
    image = tmp_path / "vlm-train-tf5.sif"
    image.write_text("")
    answer = tmp_path / "answer"
    stub = tmp_path / "bin" / "apptainer"
    stub.write_text(f'#!/bin/sh\necho "apptainer $*" >> "{tmp_path / "called"}"\n'
                    f'cat "{answer}"\nexit $(cat "{answer}.code")\n')
    stub.chmod(0o755)
    _record(node)
    orig = node

    def run(request, out=CLEAN_OUT, code=0):
        answer.write_text(out)
        (tmp_path / "answer.code").write_text(str(code))
        return orig(request, {"ATR_MCP_RO_REPO": str(repo), "ATR_MCP_RO_SIF": str(image)})

    run.called, run.repo, run.image, run.jobs = node.called, repo, image, node.jobs
    return run


def test_heldout_clean_is_clean_and_runs_one_fixed_argv(heldout_node, monkeypatch):
    out = answer(heldout_node("heldout " + TRAINER_ID))
    assert out["verdict"] == "clean" and out["clean"] is True and out["exit"] == 0
    assert out["lines"][1].strip() == "7566 of 7566 entries name a document; none reserved"
    called = heldout_node.called.read_text().strip()
    assert called == ("apptainer exec --bind /storage --bind /scratch --bind /rs_scratch "
                      f"{heldout_node.image} /opt/vlm-train/bin/python "
                      f"{heldout_node.repo}/scripts/heldout_boundary.py --job "
                      f"{heldout_node.jobs / TRAINER_ID}")


def test_heldout_crossed_is_not_clean(heldout_node):
    out = answer(heldout_node("heldout " + TRAINER_ID, CROSSED_OUT, 1))
    assert out["verdict"] == "crossed" and out["clean"] is False and out["exit"] == 1


def test_an_answer_that_is_not_a_verdict_is_not_clean(heldout_node):
    done = heldout_node("heldout " + TRAINER_ID, "Traceback: boom\n", 0)
    out = json.loads(done.stdout)
    assert out["verdict"] is None and out["clean"] is False and done.returncode == 1


def test_heldout_of_an_unknown_record_runs_nothing(heldout_node):
    out = answer(heldout_node("heldout 20260101T000000Z-nope"))
    assert out["error"] == "no such record" and not heldout_node.called.exists()


def test_heldout_without_the_image_says_so(heldout_node):
    heldout_node.image.unlink()
    assert "no training image" in answer(heldout_node("heldout " + TRAINER_ID))["error"]


@pytest.mark.parametrize("request_", ["heldout", "heldout ../x", "heldout " + TRAINER_ID + " x",
                                      "heldout 1;id"])
def test_malformed_heldout_requests_are_refused(node, request_):
    done = node(request_)
    assert done.returncode == 2 and "refused" in done.stderr


def test_tei_sends_heldout_and_refuses_a_bad_id(configured, monkeypatch):
    seen = []
    monkeypatch.setattr(ubelix.subprocess, "run", lambda argv, **kw: (
        seen.append(list(argv)),
        subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"verdict": "clean", "clean": True}),
                                    stderr=""))[1])
    assert ubelix.heldout(TRAINER_ID)["clean"] is True
    assert seen[0][-2:] == ["heldout", TRAINER_ID]
    assert ubelix.heldout("../x")["ok"] is False and len(seen) == 1


def test_a_report_by_level_hands_out_each_levels_cer(node):
    """measure_party.py (training-atr-models#432) writes no top-level CER, one per
    level; on 12.12.2026 ubelix_readings showed its reports without a number."""
    root = node.research / "eval_sets" / "german-medieval-v1"
    (root / "readings").mkdir(parents=True)
    (root / "vlm-pages-test").mkdir()
    (root / "vlm-pages-test" / "benchmark.json").write_text(json.dumps(
        {"set": "german-medieval-v1", "side": "test", "documents": 200, "pages": 695,
         "draw_md5": "a1482502deadbeef", "page_digest": "x"}))
    (root / "readings" / "party-base.vlm-pages-test.json").write_text(json.dumps(
        {"model": "/home/tobias/atr-cache/party/model.safetensors", "levels": [
            {"level": "gt-line", "n": 15674, "cer": 0.21, "length_ratio": 0.98, "failed": 0},
            {"level": "blla-page", "n": 695, "cer": 0.34, "runaway>1.5x": 12, "sec_per_item": 31.2}]}))
    out = answer(node("readings german-medieval-v1"))
    party = out["readings"][0]
    assert [lv["level"] for lv in party["levels"]] == ["gt-line", "blla-page"]
    assert party["levels"][0]["cer"] == 0.21 and party["levels"][1]["runaway>1.5x"] == 12
    assert out["draws"] == [{"set": "german-medieval-v1", "side": "test", "documents": 200,
                             "pages": 695, "draw_md5": "a1482502deadbeef"}]
    assert out["evalset"] is None                          # a page set has no evalset.json
