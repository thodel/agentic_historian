"""Where a reading of a page lives, and what its lines are.

A *reading* (Lesung) is one PAGE XML per page:

* ``edition`` — the edition's own file in a reformation checkout,
  ``<edition_root>/<volume>/pagexml/page_<n>.xml`` with ``images/page_<n>.jpg``;
* a *run* — a folder of agentic_historian page folders,
  ``<run>/doc<docid>_p<nnnn>/out.xml`` with ``image.jpg`` beside it (Carbon
  offline, Opus …). Which volume a run folder belongs to follows from the
  Transkribus document id in its name.

Lines are addressed by their ``TextLine/@id``; a correction replaces the line's
own ``TextEquiv`` and drops its ``Word``/``Glyph`` children, whose text would
otherwise contradict it.
"""

from __future__ import annotations

import hashlib
import io
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

#: The manuscript volumes of the disputation, as the reformation repo names them.
VOLUMES: dict[str, dict] = {
    "a_v_1443_hertwig": {"label": "A V 1443 (Hertwig)", "docid": 13922499},
    "a_v_1444_cyro": {"label": "A V 1444 (Cyro)", "docid": 13922519},
    "a_v_1445_schoeni": {"label": "A V 1445 (Schöni)", "docid": 13922540},
    "a_v_1446_ruemlang": {"label": "A V 1446 (Rümlang)", "docid": 13922129},
    "a_v_1447_schlussredaktion": {"label": "A V 1447 (Schlussredaktion)", "docid": 13922579},
}
EDITION = "edition"
PAGE_NS = "http://schema.primaresearch.org/PAGE/gts/pagecontent/2013-07-15"
_PAGE_FILE = re.compile(r"^page_(\d+)\.xml$")
_RUN_DIR = re.compile(r"^doc(\d+)_p(\d{4})$")
RUN_IMAGES = ("image.orig", "image.jpg", "image_gateway.jpg")
LINE_MARGIN = 12          # pixels around a line's box in the crop


class NotFound(LookupError):
    pass


@dataclass(frozen=True)
class Source:
    xml: Path
    image: Path


class Library:
    """The volumes, their readings and pages, read from disk on every call.

    Nothing is cached: the edition checkout is pulled under the running app, and
    a run gains pages while it reads.
    """

    def __init__(self, edition_root: Path | None, runs: dict[str, Path]):
        self.edition_root = edition_root
        self.runs = runs

    def readings(self, volume: str) -> list[str]:
        self._volume(volume)
        names = [EDITION] if self.edition_root else []
        docid = VOLUMES[volume]["docid"]
        for name, root in self.runs.items():
            if root.is_dir() and any(root.glob(f"doc{docid}_p*/out.xml")):
                names.append(name)
        return names

    def pages(self, volume: str, reading: str) -> list[int]:
        self._volume(volume)
        if reading == EDITION and self.edition_root:
            folder = self.edition_root / volume / "pagexml"
            found = (_PAGE_FILE.match(p.name) for p in folder.glob("page_*.xml"))
            return sorted(int(m.group(1)) for m in found if m)
        root = self._run(reading)
        docid = VOLUMES[volume]["docid"]
        out = []
        for d in root.glob(f"doc{docid}_p*"):
            m = _RUN_DIR.match(d.name)
            if m and (d / "out.xml").exists():
                out.append(int(m.group(2)))
        return sorted(out)

    def source(self, volume: str, reading: str, page: int) -> Source:
        self._volume(volume)
        if reading == EDITION and self.edition_root:
            base = self.edition_root / volume
            src = Source(base / "pagexml" / f"page_{page}.xml", base / "images" / f"page_{page}.jpg")
        else:
            d = self._run(reading) / f"doc{VOLUMES[volume]['docid']}_p{page:04d}"
            # The page folders name their image by where it came from: image.orig
            # (Transkribus, seg-fetch), image_gateway.jpg (the hand-off), image.jpg.
            # Without one, the edition's image of the same page.
            candidates = [d / name for name in RUN_IMAGES]
            if self.edition_root:
                candidates.append(self.edition_root / volume / "images" / f"page_{page}.jpg")
            image = next((c for c in candidates if c.is_file()), candidates[0])
            src = Source(d / "out.xml", image)
        if not src.xml.is_file():
            raise NotFound(f"{volume} S. {page}: keine Lesung «{reading}»")
        return src

    def _volume(self, volume: str) -> None:
        if volume not in VOLUMES:
            raise NotFound(f"unbekannter Band «{volume}»")

    def _run(self, reading: str) -> Path:
        if reading not in self.runs:
            raise NotFound(f"unbekannte Lesung «{reading}»")
        return self.runs[reading]


def md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def _points(text: str) -> list[tuple[int, int]]:
    out = []
    for pair in (text or "").split():
        x, _, y = pair.partition(",")
        try:
            out.append((int(float(x)), int(float(y))))
        except ValueError:
            continue
    return out


def _line_text(line: ET.Element) -> str:
    """The line's own TextEquiv — not the first Word's, which comes earlier."""
    for child in line:
        if child.tag.endswith("}TextEquiv"):
            u = child.find("{*}Unicode")
            return (u.text or "").strip() if u is not None else ""
    words = [w.find("{*}TextEquiv/{*}Unicode") for w in line.findall("{*}Word")]
    return " ".join((u.text or "").strip() for u in words if u is not None and u.text).strip()


def parse(xml_text: str) -> dict:
    """Image size and the lines in reading order: id, text, bounding box."""
    root = ET.fromstring(xml_text)
    page = root.find(".//{*}Page")
    size = (int(page.get("imageWidth", 0) or 0), int(page.get("imageHeight", 0) or 0)) \
        if page is not None else (0, 0)
    lines = []
    for line in root.iter():
        if not line.tag.endswith("}TextLine"):
            continue
        coords = line.find("{*}Coords")
        pts = _points(coords.get("points", "")) if coords is not None else []
        box = [min(x for x, _ in pts), min(y for _, y in pts),
               max(x for x, _ in pts), max(y for _, y in pts)] if pts else None
        lines.append({"id": line.get("id") or f"line-{len(lines) + 1}",
                      "text": _line_text(line), "bbox": box})
    return {"width": size[0], "height": size[1], "lines": lines}


def apply(xml_text: str, texts: dict[str, str]) -> str:
    """The PAGE XML with the given lines' text replaced (by line id)."""
    ET.register_namespace("", _namespace(xml_text))
    root = ET.fromstring(xml_text)
    for line in root.iter():
        if not line.tag.endswith("}TextLine") or line.get("id") not in texts:
            continue
        ns = line.tag[:-len("TextLine")]
        for child in list(line):
            if child.tag.endswith(("}Word", "}TextEquiv")):
                line.remove(child)
        equiv = ET.SubElement(line, f"{ns}TextEquiv")
        ET.SubElement(equiv, f"{ns}Unicode").text = texts[line.get("id")]
    body = ET.tostring(root, encoding="unicode")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + body + "\n"


def _namespace(xml_text: str) -> str:
    m = re.search(r'<(?:\w+:)?PcGts[^>]*\sxmlns="([^"]+)"', xml_text)
    return m.group(1) if m else PAGE_NS


def crop(image_path: Path, page_size: tuple[int, int], bbox: list[int], height: int = 96) -> bytes:
    """The line's box (plus a margin) as a JPEG, ``height`` pixels high at most twice."""
    from PIL import Image

    with Image.open(image_path) as img:
        img = img.convert("RGB")
        pw, ph = page_size
        sx = img.width / pw if pw else 1.0
        sy = img.height / ph if ph else 1.0
        x0, y0, x1, y1 = bbox
        box = (max(0, int(x0 * sx) - LINE_MARGIN), max(0, int(y0 * sy) - LINE_MARGIN),
               min(img.width, int(x1 * sx) + LINE_MARGIN), min(img.height, int(y1 * sy) + LINE_MARGIN))
        part = img.crop(box)
        if part.height > 2 * height:
            scale = 2 * height / part.height
            part = part.resize((max(1, int(part.width * scale)), 2 * height), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        part.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def image_size(image_path: Path) -> tuple[int, int]:
    from PIL import Image

    with Image.open(image_path) as img:
        return img.size


def page_jpeg(image_path: Path, longest: int = 2000) -> bytes:
    """The whole page as a JPEG, its longer side at most ``longest`` pixels."""
    from PIL import Image

    with Image.open(image_path) as img:
        img = img.convert("RGB")
        scale = longest / max(img.size)
        if scale < 1:
            img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))),
                             Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()
