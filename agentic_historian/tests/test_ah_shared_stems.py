"""A tree in which two projects share an image stem is not uploaded.

`pagexml-hf` pairs each XML with the first image anywhere in the tree whose stem
matches. On 15.12. a tree with Hertwig and Schlussredaktion, both exported as
``p0020.jpg`` …, uploaded 38 Schlussredaktion images under Hertwig text.
"""

from pathlib import Path

import hf_export as hf
from ruemlang import gt_export


def _project(tree: Path, name: str, stems) -> None:
    (tree / name / "page").mkdir(parents=True)
    for s in stems:
        (tree / name / f"{s}.jpg").write_bytes(b"x" * 100)
        (tree / name / "page" / f"{s}.xml").write_text("<PcGts/>")


def _shared(plan) -> list:
    return [p for p in plan.problems if "more than one project" in p]


def test_a_stem_in_two_projects_is_refused(tmp_path):
    tree = tmp_path / "t"
    _project(tree, "A_V_1443_Hertwig_train", ["p0003", "p0020"])
    _project(tree, "A_V_1447_Schlussredaktion_train", ["p0020", "p0021"])
    hf.write_manifest(tree, mode="raw_xml", kind="ground-truth")
    problems = _shared(hf.inspect_upload(tree, "dh-unibe/x"))
    assert len(problems) == 1
    assert "p0020: A_V_1443_Hertwig_train, A_V_1447_Schlussredaktion_train" in problems[0]


def test_distinct_stems_pass(tmp_path):
    tree = tmp_path / "t"
    _project(tree, "A_V_1443_Hertwig_train",
             [gt_export.page_stem(13922499, n) for n in (3, 20)])
    _project(tree, "A_V_1447_Schlussredaktion_train",
             [gt_export.page_stem(13922579, n) for n in (20, 21)])
    hf.write_manifest(tree, mode="raw_xml", kind="ground-truth")
    assert _shared(hf.inspect_upload(tree, "dh-unibe/x")) == []


def test_export_names_carry_the_document():
    assert gt_export.page_stem(13922499, 20) == "doc13922499_p0020"
    assert gt_export.page_stem(13922579, 20) != gt_export.page_stem(13922499, 20)


def test_inventory_still_places_the_new_names():
    from ruemlang import inventory as inv
    assert inv.classify("hertwig-gt/A_V_1443_Hertwig_train/doc13922499_p0020.jpg") == (13922499, 20)
