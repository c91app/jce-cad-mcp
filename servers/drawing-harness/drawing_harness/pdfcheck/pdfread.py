"""Read text, lines, arrowheads and fill-in fields from a drawing PDF (stdlib + Poppler).

All coordinates are millimetres from the top-left corner of the page.
"""

from __future__ import annotations

import math
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass, field
from pathlib import Path

MM = 25.4 / 72
NS = "{http://www.w3.org/2000/svg}"
XL = "{http://www.w3.org/1999/xlink}href"
IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

Box = tuple[float, float, float, float]
Point = tuple[float, float]


class Unreadable(Exception):
    """The PDF cannot be read at all."""


@dataclass
class Glyph:
    angle: float  # radians, page frame
    local: Box  # box in the frame rotated by -angle
    box: Box  # axis-aligned page box

    @property
    def centre(self) -> Point:
        return ((self.box[0] + self.box[2]) / 2, (self.box[1] + self.box[3]) / 2)


@dataclass
class Run:
    text: str
    glyphs: list[Glyph]
    box: Box

    @property
    def centre(self) -> Point:
        return ((self.box[0] + self.box[2]) / 2, (self.box[1] + self.box[3]) / 2)

    @property
    def height(self) -> float:
        if not self.glyphs:
            return self.box[3] - self.box[1]
        return max(g.local[3] - g.local[1] for g in self.glyphs)


@dataclass
class Line:
    points: list[Point]
    width: float
    curved: bool
    box: Box

    def segments(self):
        return zip(self.points, self.points[1:])


@dataclass
class Page:
    number: int
    width: float
    height: float
    runs: list[Run] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)
    fills: list[list[Point]] = field(default_factory=list)


def bbox(points) -> Box:
    xs, ys = zip(*points)
    return (min(xs), min(ys), max(xs), max(ys))


def near(a: Box, b: Box, gap: float = 0.0) -> bool:
    return a[0] - gap <= b[2] and b[0] - gap <= a[2] and a[1] - gap <= b[3] and b[1] - gap <= a[3]


def rotate(p: Point, angle: float) -> Point:
    c, s = math.cos(angle), math.sin(angle)
    return (p[0] * c - p[1] * s, p[0] * s + p[1] * c)


def segment_hits_box(p: Point, q: Point, box: Box) -> bool:
    """Liang-Barsky clip: does segment p-q pass through the box?"""
    t0, t1 = 0.0, 1.0
    dx, dy = q[0] - p[0], q[1] - p[1]
    for a, c in ((-dx, p[0] - box[0]), (dx, box[2] - p[0]), (-dy, p[1] - box[1]), (dy, box[3] - p[1])):
        if abs(a) < 1e-9:
            if c < 0:
                return False
        elif a < 0:
            t0 = max(t0, c / a)
        else:
            t1 = min(t1, c / a)
    return t0 < t1


def _run(cmd: list[str]) -> str:
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=True, timeout=120)
    except FileNotFoundError as exc:
        raise Unreadable(f"Poppler tool missing: {cmd[0]}") from exc
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise Unreadable(f"{cmd[0]} could not read the file: {getattr(exc, 'stderr', '') or exc}") from exc
    return done.stdout


def page_count(pdf: Path) -> int:
    found = re.search(r"Pages:\s+(\d+)", _run(["pdfinfo", str(pdf)]))
    if not found:
        raise Unreadable("no page count")
    return int(found[1])


def _mul(a, b):
    return (a[0] * b[0] + a[2] * b[1], a[1] * b[0] + a[3] * b[1], a[0] * b[2] + a[2] * b[3],
            a[1] * b[2] + a[3] * b[3], a[0] * b[4] + a[2] * b[5] + a[4], a[1] * b[4] + a[3] * b[5] + a[5])


def _matrix(text: str | None):
    found = re.match(r"matrix\(([^)]*)\)", text or "")
    return tuple(float(x) for x in re.split(r"[ ,]+", found[1].strip())) if found else IDENTITY


def _apply(m, p) -> Point:
    return (m[0] * p[0] + m[2] * p[1] + m[4], m[1] * p[0] + m[3] * p[1] + m[5])


def _subpaths(d: str) -> list[tuple[list[Point], bool]]:
    """Path data to polylines in local units; the flag marks curves."""
    out: list[tuple[list[Point], bool]] = []
    cur: list[Point] = []
    curved = False
    tokens = re.findall(r"[MLCZHV]|-?[\d.]+(?:e-?\d+)?", d)
    i, pt = 0, (0.0, 0.0)
    while i < len(tokens):
        c = tokens[i]
        i += 1
        if c == "M":
            if len(cur) > 1:
                out.append((cur, curved))
            pt = (float(tokens[i]), float(tokens[i + 1]))
            i += 2
            cur, curved = [pt], False
        elif c == "L":
            pt = (float(tokens[i]), float(tokens[i + 1]))
            i += 2
            cur.append(pt)
        elif c == "H":
            pt = (float(tokens[i]), pt[1])
            i += 1
            cur.append(pt)
        elif c == "V":
            pt = (pt[0], float(tokens[i]))
            i += 1
            cur.append(pt)
        elif c == "C":
            a = [float(x) for x in tokens[i:i + 6]]
            i += 6
            p0, curved = pt, True
            for k in range(1, 9):
                u = k / 8
                v = 1 - u
                cur.append(tuple(v ** 3 * p0[j] + 3 * v * v * u * a[j] + 3 * v * u * u * a[2 + j] + u ** 3 * a[4 + j]
                                 for j in (0, 1)))
            pt = (a[4], a[5])
        elif c == "Z" and cur:
            cur.append(cur[0])
            pt = cur[0]
    if len(cur) > 1:
        out.append((cur, curved))
    return out


def _read_svg(svg: Path) -> tuple[list[Glyph], list[Line], list[list[Point]]]:
    root = ET.parse(svg).getroot()
    byid = {e.get("id"): e for e in root.iter() if e.get("id")}
    letters = {"#" + k: [p.get("d") or "" for p in e.iter(NS + "path")] for k, e in byid.items() if k.startswith("glyph")}
    glyphs: list[Glyph] = []
    lines: list[Line] = []
    fills: list[list[Point]] = []

    def walk(e, m, depth=0) -> None:
        if e.tag in (NS + "defs", NS + "clipPath", NS + "mask", NS + "symbol") or depth > 40:
            if not (e.tag == NS + "symbol" and depth):
                return
        m = _mul(m, _matrix(e.get("transform")))
        ref = e.get(XL, "")
        if e.tag == NS + "use" and ref in letters:
            at = _mul(m, (1, 0, 0, 1, float(e.get("x", 0)), float(e.get("y", 0))))
            local = [p for d in letters[ref] for pts, _ in _subpaths(d) for p in pts]
            if local:
                page = [(x * MM, y * MM) for x, y in (_apply(at, p) for p in local)]
                angle = math.atan2(at[1], at[0])
                glyphs.append(Glyph(angle, bbox([rotate(p, -angle) for p in page]), bbox(page)))
        elif e.tag == NS + "use" and ref[1:] in byid:
            walk(byid[ref[1:]], _mul(m, (1, 0, 0, 1, float(e.get("x", 0)), float(e.get("y", 0)))), depth + 1)
        elif e.tag == NS + "path":
            style = e.get("style", "")
            stroke = e.get("stroke") or (re.search(r"stroke:\s*([^;]+)", style) or [0, "none"])[1]
            fill = e.get("fill") or (re.search(r"(?<![-\w])fill:\s*([^;]+)", style) or [0, ""])[1]
            width = float(e.get("stroke-width") or (re.search(r"stroke-width:\s*([\d.]+)", style) or [0, 1])[1])
            scale = math.sqrt(abs(m[0] * m[3] - m[1] * m[2]))
            for pts, curved in _subpaths(e.get("d", "")):
                page = [(x * MM, y * MM) for x, y in (_apply(m, p) for p in pts)]
                if stroke != "none":
                    lines.append(Line(page, width * scale * MM, curved, bbox(page)))
                elif fill != "none" and len(page) <= 6:
                    fills.append(page)
        for child in e:
            walk(child, m, depth)

    walk(root, IDENTITY)
    return glyphs, lines, fills


def _words(pdf: Path) -> list[tuple[float, float, list[tuple[Box, str]]]]:
    xml = _run(["pdftotext", "-bbox", str(pdf), "-"])
    xml = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", xml)
    pages = []
    for w, h, body in re.findall(r'<page width="([\d.]+)" height="([\d.]+)">(.*?)</page>', xml, re.S):
        words = []
        for a, b, c, d, text in re.findall(
                r'<word xMin="([-\d.]+)" yMin="([-\d.]+)" xMax="([-\d.]+)" yMax="([-\d.]+)">(.*?)</word>', body, re.S):
            text = text.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'")
            words.append(((float(a) * MM, float(b) * MM, float(c) * MM, float(d) * MM), text.replace("&amp;", "&")))
        pages.append((float(w) * MM, float(h) * MM, words))
    return pages


def _join(words: list[tuple[Box, str]], glyphs: list[Glyph]) -> list[Run]:
    """Attach letter shapes to words, then join fragments that sit on one baseline (any angle)."""
    pieces = []  # [angle, u0, v0, u1, v1, text, glyphs]
    free = list(glyphs)
    for box, text in sorted(words, key=lambda w: (w[0][2] - w[0][0]) * (w[0][3] - w[0][1])):
        mine, rest = [], []
        for g in free:
            x, y = g.centre
            (mine if box[0] - 0.3 <= x <= box[2] + 0.3 and box[1] - 0.3 <= y <= box[3] + 0.3 else rest).append(g)
        free = rest
        if not mine:
            continue
        angle = sorted(g.angle for g in mine)[len(mine) // 2]
        corners = [rotate(p, -angle) for g in mine
                   for p in ((g.box[0], g.box[1]), (g.box[2], g.box[3]))] if abs(angle) < 0.01 else [
            p for g in mine for p in ((g.local[0], g.local[1]), (g.local[2], g.local[3]))]
        u0, v0, u1, v1 = bbox(corners)
        pieces.append([angle, u0, v0, u1, v1, text, mine])
    merged = True
    while merged:
        merged = False
        pieces.sort(key=lambda p: (round(p[0], 1), p[1]))
        for i, a in enumerate(pieces):
            for j, b in enumerate(pieces):
                if i == j or abs(a[0] - b[0]) > 0.05:
                    continue
                h = max(a[4] - a[2], b[4] - b[2], 1.0)
                gap = b[1] - a[3]
                overlap = min(a[4], b[4]) - max(a[2], b[2])
                if b[1] >= a[1] and -0.5 * h <= gap <= 0.85 * h and overlap > -0.15 * h:
                    text = a[5] + (" " if gap > 0.22 * h else "") + b[5]
                    pieces[i] = [a[0], a[1], min(a[2], b[2]), max(a[3], b[3]), max(a[4], b[4]), text, a[6] + b[6]]
                    del pieces[j]
                    merged = True
                    break
            if merged:
                break
    return [Run(p[5], p[6], bbox([c for g in p[6] for c in ((g.box[0], g.box[1]), (g.box[2], g.box[3]))]))
            for p in pieces]


def read(pdf: Path) -> list[Page]:
    total = page_count(pdf)
    words = _words(pdf)
    if len(words) != total:
        raise Unreadable("text extraction did not return every page")
    pages = []
    with tempfile.TemporaryDirectory() as tmp:
        for n in range(1, total + 1):
            svg = Path(tmp) / f"{n}.svg"
            _run(["pdftocairo", "-svg", "-f", str(n), "-l", str(n), str(pdf), str(svg)])
            glyphs, lines, fills = _read_svg(svg)
            w, h, page_words = words[n - 1]
            pages.append(Page(n, w, h, _join(page_words, glyphs), lines, fills))
    return pages


# ---------------------------------------------------------------- fill-in fields

def _pdf_string(data: bytes, key: bytes) -> str | None:
    found = re.search(rb"/" + key + rb"(?![A-Za-z])\s*(\((?:\\.|[^\\()]|\((?:\\.|[^\\()])*\))*\)|<[0-9A-Fa-f\s]*>)", data, re.S)
    if not found:
        return None
    raw = found[1]
    if raw.startswith(b"<"):
        hexed = re.sub(rb"\s", b"", raw[1:-1])
        value = bytes.fromhex((hexed + b"0" * (len(hexed) % 2)).decode())
    else:
        escapes = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f"}
        value = re.sub(rb"\\([0-7]{1,3}|.)",
                       lambda m: bytes([int(m[1], 8) & 255]) if m[1][:1].isdigit() else escapes.get(m[1], m[1]),
                       raw[1:-1], flags=re.S)
    if value.startswith(b"\xfe\xff"):
        return value[2:].decode("utf-16-be", "replace")
    return value.decode("cp1252", "replace")


def fields(pdf: Path) -> list[dict]:
    """Fill-in fields created by the harness: name, value, original value, page box in points."""
    data = pdf.read_bytes()
    objects: dict[int, bytes] = {}
    for num, body in re.findall(rb"(?<![\d])(\d+)\s+0\s+obj\b(.*?)\bendobj", data, re.S):
        objects[int(num)] = body  # later revisions win
        if b"/ObjStm" in body and b"stream" in body:
            head, _, rest = body.partition(b"stream")
            try:
                raw = zlib.decompress(rest.lstrip(b"\r\n").rsplit(b"endstream", 1)[0])
                first = int(re.search(rb"/First\s+(\d+)", head)[1])
                nums = [int(x) for x in raw[:first].split()]
                offsets = nums[1::2] + [len(raw) - first]
                for k, obj in enumerate(nums[0::2]):
                    objects[obj] = raw[first + offsets[k]:first + offsets[k + 1]]
            except (zlib.error, TypeError, ValueError):
                continue
    out = []
    for body in objects.values():
        name = _pdf_string(body, b"T")
        rect = re.search(rb"/Rect\s*\[([^\]]+)\]", body)
        if name and name.startswith("jce.") and rect:
            value = _pdf_string(body, b"V")
            original = _pdf_string(body, b"TU")
            out.append({"name": name, "value": value or "", "original": original or "",
                        "rect": [float(x) for x in rect[1].split()]})
    return sorted(out, key=lambda f: f["name"])
