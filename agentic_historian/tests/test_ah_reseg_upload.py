"""New line geometry on corrected pages, text unchanged (Hertwig 327–370, 15.12.2026)."""

import xml.etree.ElementTree as ET

import pytest

from ruemlang import reseg_upload as ru

NS = "http://schema.primaresearch.org/PAGE/gts/pagecontent/2013-07-15"
XML = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<PcGts xmlns="{NS}" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <Metadata><Creator>agentic_historian ruemlang</Creator></Metadata>
  <Page imageFilename="p.jpg" imageWidth="1000" imageHeight="800">
    <ReadingOrder><OrderedGroup id="ro"><RegionRefIndexed index="0" regionRef="r1"/></OrderedGroup></ReadingOrder>
    <TextRegion id="r1" custom="readingOrder {{index:0;}}"><Coords points="100,100 900,100 900,300 100,300"/>
      <TextLine id="l1" custom="readingOrder {{index:0;}}"><Coords points="100,100 900,100 900,180 100,180"/>
        <Baseline points="100,170 900,170"/><TextEquiv><Unicode>wir in ihm</Unicode></TextEquiv></TextLine>
      <TextLine id="l2" custom="readingOrder {{index:1;}}"><Coords points="100,200 900,200 900,280 100,280"/>
        <Baseline points="100,270 900,270"/><TextEquiv><Unicode>und er Jn uns</Unicode></TextEquiv></TextLine>
    </TextRegion>
  </Page>
</PcGts>"""


def reseg(**over):
    r = {"doc": 1, "page": 3, "base_ts": 11, "model": "blla", "image_width": 1000, "image_height": 800,
         "lines": [{"id": "l1", "text": "wir in ihm",
                    "baseline": [[880, 178], [110, 160]],
                    "boundary": [[110, 120], [880, 130], [890, 190], [105, 175]]}]}
    r.update(over)
    return r


def lines(xml):
    root = ET.fromstring(xml.encode("utf-8"))
    return {ln.get("id"): ln for ln in root.iter(f"{{{NS}}}TextLine")}


def test_only_the_listed_lines_get_new_geometry_and_the_text_stays():
    out, rep = ru.apply(XML, reseg())
    ls = lines(out)
    assert ls["l1"].find(f"{{{NS}}}Coords").get("points") == "110,120 880,130 890,190 105,175"
    assert ls["l1"].find(f"{{{NS}}}Baseline").get("points") == "110,160 880,178"   # sorted left to right
    assert ls["l2"].find(f"{{{NS}}}Coords").get("points") == "100,200 900,200 900,280 100,280"
    assert [ln.findtext(f"{{{NS}}}TextEquiv/{{{NS}}}Unicode") for ln in ls.values()] == \
        ["wir in ihm", "und er Jn uns"]
    assert rep == {"lines": 2, "replaced": 1, "regions_grown": 0}
    assert out.startswith("<?xml") and "<ns0:" not in out and 'custom="readingOrder {index:0;}"' in out


def test_a_region_grows_to_hold_its_new_lines():
    r = reseg(lines=[{"id": "l2", "text": "und er Jn uns", "baseline": [[90, 300], [950, 310]],
                      "boundary": [[90, 250], [950, 250], [950, 320], [90, 320]]}])
    out, rep = ru.apply(XML, r)
    reg = ET.fromstring(out.encode()).find(f".//{{{NS}}}TextRegion/{{{NS}}}Coords")
    assert reg.get("points") == "90,100 950,100 950,320 90,320" and rep["regions_grown"] == 1


def test_coordinates_are_scaled_from_the_image_the_segmenter_saw_and_clipped():
    r = reseg(image_width=500, image_height=400,
              lines=[{"id": "l1", "text": "wir in ihm", "baseline": [[50, 85], [600, 85]],
                      "boundary": [[50, 60], [440, 60], [440, 95], [50, 95]]}])
    out, _ = ru.apply(XML, r)
    ln = lines(out)["l1"]
    assert ln.find(f"{{{NS}}}Baseline").get("points") == "100,170 999,170"
    assert ln.find(f"{{{NS}}}Coords").get("points") == "100,120 880,120 880,190 100,190"


@pytest.mark.parametrize("line, why", [
    ({"id": "l9", "text": "x"}, "not on the page"),
    ({"id": "l1", "text": "wir in ihr", "baseline": [[1, 1], [2, 2]], "boundary": [[1, 1], [2, 2], [3, 3]]},
     "text differs"),
    ({"id": "l1", "text": "wir in ihm", "baseline": [[1, 1]], "boundary": [[1, 1], [2, 2], [3, 3]]},
     "too short"),
])
def test_a_page_is_refused_rather_than_changed(line, why):
    with pytest.raises(ru.ResegError, match=why):
        ru.apply(XML, reseg(lines=[line]))


def test_the_step_is_offered_by_the_mcp_and_posts_only_with_upload():
    from mcp_atr import transkribus as mt
    argv = mt.pipeline_argv("reseg-upload", "hertwig-reseg", collection="2313234", doc="13922499")
    assert "--upload" not in argv and argv[argv.index("--doc") + 1] == "13922499"
    assert "--upload" in mt.pipeline_argv("reseg-upload", "hertwig-reseg", collection="2313234",
                                          doc="13922499", upload=True)
