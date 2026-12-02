"""``pipeline.py handoff``: a run's page folders to a private dataset on the hub.

For readings made outside tei — on 1.12.2026 Claude Fable through the Claude
subscription, in a Claude Code session that reaches Hugging Face but neither
Transkribus nor tei. What a reader needs per page travels: the image the
external step sent, the recognition it put in the prompt (``machine.xml`` and
the version it came from), the corrected text of a measured page (``gt.xml``)
and an earlier model's reading (``reading.json``), so a second reading can be
compared with the first or built on it.

Always private, into one fixed repository (``HANDOFF_REPO``), under the run's
name; never deletes what the repository holds. Images of unpublished archival
volumes, the same condition as the ``dh-unibe/image-text_*`` datasets.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

#: The one repository a handoff goes to (a dataset, private).
HANDOFF_REPO = os.environ.get("HANDOFF_REPO", "dh-unibe/agentic-historian-handoff")
#: Per page, in this order; the gateway image is the one the external step
#: sent — the original only where that is missing.
PAGE_FILES = ("machine.xml", "machine.json", "gt.xml", "reading.json", "page.json")
IMAGES = ("image_gateway.jpg", "image.orig")
RUN_FILES = ("sample.json", "report.json", "report.md")


def page_number(d: Path) -> Optional[int]:
    try:
        return int(d.name.rsplit("_p", 1)[1])
    except (IndexError, ValueError):
        return None


def files_to_send(root: Path, pages: Optional[set[int]]) -> list[str]:
    """Paths under ``root`` that go, relative, sorted."""
    out = [f for f in RUN_FILES if (root / f).is_file()]
    for d in sorted(root.glob("doc*_p*")):
        nr = page_number(d)
        if not d.is_dir() or nr is None or (pages is not None and nr not in pages):
            continue
        img = next((f for f in IMAGES if (d / f).is_file()), None)
        if img is None or not ((d / "machine.xml").is_file() or (d / "page.json").is_file()):
            continue                               # nothing a reader could read
        out += [f"{d.name}/{img}"] + [f"{d.name}/{f}" for f in PAGE_FILES if (d / f).is_file()]
    return out


def run(args) -> int:
    from huggingface_hub import HfApi

    from hf_export import hub_token
    from ruemlang import pipeline as pl

    root = Path(args.out)
    if not root.is_dir():
        raise SystemExit(f"handoff: no run at {root}")
    files = files_to_send(root, pl._page_selection(args.pages))
    pages = sorted({f.split("/", 1)[0] for f in files if "/" in f})
    print(f"handoff: {len(pages)} page(s), {len(files)} file(s) from {root.name} "
          f"-> {HANDOFF_REPO} (dataset, private) /{root.name}/")
    if not pages:
        print("handoff: nothing to send")
        return 1
    if args.dry_run:
        print("\n".join(files))
        return 0
    token = hub_token() or None
    api = HfApi(token=token)
    api.create_repo(HANDOFF_REPO, repo_type="dataset", private=True, exist_ok=True)
    if not api.repo_info(HANDOFF_REPO, repo_type="dataset").private:
        raise SystemExit(f"handoff: {HANDOFF_REPO} is public — refused")
    api.upload_folder(folder_path=str(root), path_in_repo=root.name, repo_id=HANDOFF_REPO,
                      repo_type="dataset", allow_patterns=files,
                      commit_message=f"handoff {root.name}: {len(pages)} page(s)")
    print(f"handoff: sent https://huggingface.co/datasets/{HANDOFF_REPO}/tree/main/{root.name}")
    return 0


def add_parser(sub) -> None:
    h = sub.add_parser("handoff", help="a run's page folders to a private dataset on the hub")
    h.add_argument("--out", required=True, help="the run directory")
    h.add_argument("--pages", default=None, help="only these pages (e.g. 4-8,55-66)")
    h.add_argument("--dry-run", action="store_true", help="list what would go, send nothing")
    h.set_defaults(func=run)
