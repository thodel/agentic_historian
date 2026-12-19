"""A training request can pin the dataset revision.

19.12.: v3c, submitted an hour after a corrected upload, reused v3b's compiled
corpus of the day before (unpinned specs are reused for seven days).
"""

import argparse
import sys
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

from ruemlang import train_kraken                   # noqa: E402
from mcp_atr import jobs, transkribus as tk         # noqa: E402

SHA = "0123456789abcdef0123456789abcdef01234567"


def _args(**kw):
    base = dict(model_id="m", hf_repo="dh-unibe/x", train_project="P_train",
                base_model="kraken-cursive_inzigkofen", batch_size=16, epochs=60, lrate=1e-4)
    return argparse.Namespace(**{**base, **kw})


def test_unpinned_by_default():
    assert "revision" not in train_kraken.request_body(_args())["datasets"][0]


def test_a_commit_id_is_pinned():
    assert train_kraken.request_body(_args(revision=SHA))["datasets"][0]["revision"] == SHA


def test_latest_asks_the_hub(monkeypatch):
    import huggingface_hub
    seen = {}

    class Api:
        def dataset_info(self, repo):
            seen["repo"] = repo
            return argparse.Namespace(sha=SHA)
    monkeypatch.setattr(huggingface_hub, "HfApi", Api)
    assert train_kraken.request_body(_args(revision="latest"))["datasets"][0]["revision"] == SHA
    assert seen["repo"] == "dh-unibe/x"


def test_a_short_or_odd_revision_is_refused():
    with pytest.raises(SystemExit):
        train_kraken.request_body(_args(revision="main"))


def test_the_tool_passes_it_on_and_checks_it():
    argv = tk.kraken_train_argv("submit", model_id="kraken-bern-hertwig-v3c", revision="latest")
    assert argv[argv.index("--revision") + 1] == "latest"
    assert "--revision" not in tk.kraken_train_argv("submit", model_id="kraken-bern-hertwig-v3c")
    with pytest.raises(jobs.JobError):
        tk.kraken_train_argv("submit", revision="main; rm -rf /")


def test_the_cli_accepts_it():
    import io, contextlib, json
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        train_kraken.main(["request", "--revision", SHA])
    assert json.loads(buf.getvalue())["datasets"][0]["revision"] == SHA
