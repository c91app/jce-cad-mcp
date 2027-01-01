"""One function per automatic rule.

Each takes the context and the rule, and returns (items examined, faults).
A fault is (sheet, text, box in mm).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from .pdfread import Box, Line, Page, Run, near, rotate, segment_hits_box
from .table import Table, parts_table

Fault = tuple[int, str, Box]
SHRINK = 0.12


@dataclass
class Context:
    pages: list[Page]
    tables: dict[int, Table | None] = field(default_factory=dict)
    text_hits: list[tuple[int, Run, bool]] | None = None
    circles: dict[int, list] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for page in self.pages:
            self.tables[page.number] = parts_table(page)


def _glyph_hits(glyph, line: Line) -> bool:
    u0, v0, u1, v1 = glyph.local
    box = (u0 + SHRINK, v0 + SHRINK, u1 - SHRINK, v1 - SHRINK)
    if box[0] >= box[2] or box[1] >= box[3] or not near(glyph.box, line.box):
        return False
    return any(segment_hits_box(rotate(p, -glyph.angle), rotate(q, -glyph.angle), box) for p, q in line.segments())


def _text_hits(ctx: Context) -> list[tuple[int, Run, bool]]:
    """Runs touching a line; the flag is True for angle text touching only arcs."""
    if ctx.text_hits is None:
        ctx.text_hits = []
        for page in ctx.pages:
            for run in page.runs:
                hit = [ln for ln in page.lines if near(run.box, ln.box) and any(_glyph_hits(g, ln) for g in run.glyphs)]
                if hit:
                    own_arc = "°" in run.text and all(ln.curved for ln in hit)
                    ctx.text_hits.append((page.number, run, own_arc))
    return ctx.text_hits


def _runs(ctx: Context):
    return ((page.number, run) for page in ctx.pages for run in page.runs)


def _matching(ctx: Context, pattern: str) -> tuple[int, list[Fault]]:
    rx = re.compile(pattern)
    examined, faults = 0, []
    for sheet, run in _runs(ctx):
        examined += 1
        if rx.search(run.text):
            faults.append((sheet, run.text, run.box))
    return examined, faults


def stamp(ctx, rule):
    return _matching(ctx, r"Unsigned|\bID\s+[0-9a-f]{12}\b")


def chamfer_count(ctx, rule):
    return _matching(ctx, r"\d+\s*[×xX]\s*\d+(?:[.,]\d+)?\s*[×xX]\s*45")


def hole_count(ctx, rule):
    return _matching(ctx, r"\d+\s*[×xX]\s*[⌀Øø∅]")


def decimal_point(ctx, rule):
    return _matching(ctx, r"\d,\d")


def enlarged_scale(ctx, rule):
    return _matching(ctx, r"(?<![\d:])(?:[2-9]|\d{2,}):1(?![\d:])")


def text_on_line(ctx, rule):
    faults = [(sheet, run.text, run.box) for sheet, run, own_arc in _text_hits(ctx) if not own_arc]
    return sum(len(p.runs) for p in ctx.pages), faults


def text_on_text(ctx, rule):
    """Letter by letter: two numbers printed over each other read as one word."""
    faults: list[Fault] = []
    for page in ctx.pages:
        letters = [(glyph.box, run) for run in page.runs for glyph in run.glyphs]
        hit: set[int] = set()
        for i, (a, run) in enumerate(letters):
            for b, other in letters[i + 1:]:
                w = min(a[2], b[2]) - max(a[0], b[0])
                h = min(a[3], b[3]) - max(a[1], b[1])
                if w <= 0 or h <= 0 or id(run) in hit or id(other) in hit:
                    continue
                smaller = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
                if smaller and w * h > 0.35 * smaller:
                    hit |= {id(run), id(other)}
                    faults.append((page.number, run.text if run is other else f"{run.text} / {other.text}", run.box))
    return sum(len(p.runs) for p in ctx.pages), faults


def _is_break_line(line: Line) -> bool:
    """A thick narrow zigzag: the cut edge of a broken view."""
    w, h = line.box[2] - line.box[0], line.box[3] - line.box[1]
    if line.width < 0.4 or line.curved or len(line.points) < 7 or not (0.3 < min(w, h) < 3):
        return False
    across = [p[0 if w < h else 1] for p in line.points]
    turns = sum((b - a) * (c - b) < 0 for a, b, c in zip(across, across[1:], across[2:]))
    return turns >= 4


def view_breaks(ctx, rule):
    limit = rule.get("params", {}).get("max_breaks", 2)
    examined, faults = 0, []
    for page in ctx.pages:
        views: dict[tuple, list[Box]] = {}
        for line in page.lines:
            if _is_break_line(line):
                box = line.box
                upright = box[2] - box[0] < box[3] - box[1]
                span = (box[1], box[3]) if upright else (box[0], box[2])
                views.setdefault((upright, round(span[0]), round(span[1])), []).append(box)
        for boxes in views.values():
            examined += 1
            breaks = len(boxes) // 2  # each break draws two edges
            if breaks > limit:
                around = (min(b[0] for b in boxes), min(b[1] for b in boxes),
                          max(b[2] for b in boxes), max(b[3] for b in boxes))
                faults.append((page.number, f"view broken {breaks} times", around))
    return examined, faults


def _outline(page: Page, limit: float) -> list[tuple]:
    """Thick segments of the drawing area: part geometry, without the sheet border."""
    return [seg for line in page.lines
            if line.width >= 0.4 and line.box[1] < limit - 1.0
            and line.box[2] - line.box[0] < page.width * 0.84 and line.box[3] - line.box[1] < page.height * 0.8
            for seg in line.segments()]


_DIMENSION = re.compile(r"\(?(\d+ ?[×x] ?)?[⌀ØR]? ?\d+([.,]\d+)?( ?[×x] ?\d+([.,]\d+)?)?°?\)?( \([^\d]+\))?")


def _is_dimension(page: Page, run) -> bool:
    """False for margin zone marks, parts-list cells, balloon numbers and notes."""
    x, y = run.centre
    if not _DIMENSION.fullmatch(run.text.strip()) or min(x, y, page.width - x, page.height - y) < 8.0:
        return False
    words = sum(1 for other in page.runs
                if abs(other.centre[1] - y) < 1.0 and sum(c.isalpha() for c in other.text) >= 3)
    ringed = any(line.curved and line.box[0] < x < line.box[2] and line.box[1] < y < line.box[3]
                 and line.box[2] - line.box[0] < 12.0 and run.text.strip().isdigit() for line in page.lines)
    return words < 2 and not ringed


def _in_opening(page: Page, x: float, y: float) -> bool:
    """Inside the bore of a ring: two concentric outlines go round the point, so it is empty space."""
    centres = []
    for line in page.lines:
        left, top, right, bottom = line.box
        if not line.curved or line.width < 0.4 or abs((right - left) - (bottom - top)) > 0.5:
            continue
        if math.dist(line.points[0], line.points[-1]) > 0.5:
            continue
        centre = ((left + right) / 2, (top + bottom) / 2)
        if math.dist((x, y), centre) < (right - left) / 2:
            centres.append(centre)
    return any(math.dist(a, b) < 0.5 for i, a in enumerate(centres) for b in centres[i + 1:])


def number_on_part(ctx, rule):
    """A dimension number inside an outline, or closer to it than the clearance."""
    gap = rule.get("params", {}).get("clear_mm", 1.0)
    examined, faults = 0, []
    for page in ctx.pages:
        table = ctx.tables[page.number]
        limit = table.top if table else page.height
        outline = _outline(page, limit)
        for run in page.runs:
            x, y = run.centre
            if y >= limit or not _is_dimension(page, run):
                continue
            examined += 1
            box = (run.box[0] - gap, run.box[1] - gap, run.box[2] + gap, run.box[3] + gap)
            touching = any(segment_hits_box(p, q, box) for p, q in outline)
            rays = [((x, y), end) for end in ((0, y), (page.width, y), (x, 0), (x, limit))]
            inside = all(any(_cross(p, q, a, b) is not None for a, b in outline) for p, q in rays)
            if touching or (inside and not _in_opening(page, x, y)):
                faults.append((page.number, run.text, run.box))
    return examined, faults


def view_near_table(ctx, rule):
    gap = rule.get("params", {}).get("clear_mm", 5.0)
    examined, faults = 0, []
    for page in ctx.pages:
        table = ctx.tables[page.number]
        if not table:
            continue
        examined += 1
        low = [(p, q) for p, q in _outline(page, table.top) if max(p[1], q[1]) > table.top - gap]
        if low:
            xs = [v[0] for seg in low for v in seg]
            faults.append((page.number, "view too close to the parts table",
                           (min(xs), table.top - gap, max(xs), table.top)))
    return examined, faults


def angle_on_arc(ctx, rule):
    faults = [(sheet, run.text, run.box) for sheet, run, own_arc in _text_hits(ctx) if own_arc]
    return sum("°" in r.text for _, r in _runs(ctx)), faults


def sheet_order(ctx, rule):
    printed = {}
    for page in ctx.pages:
        for run in page.runs:
            found = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", run.text)
            if found and run.centre[1] > page.height * 0.75 and run.centre[0] > page.width * 0.6:
                printed[page.number] = (int(found[1]), int(found[2]), run)
    faults: list[Fault] = []
    total = len(ctx.pages)
    if total == 1:
        return len(printed), faults  # a single sheet exported from a set
    for number, (n, of, run) in printed.items():
        if n != number or of != total:
            faults.append((number, f"printed {n}/{of}, but page {number} of {total}", run.box))
    if printed:
        for page in ctx.pages:
            if page.number not in printed:
                faults.append((page.number, "no sheet number", (0, 0, page.width, 10)))
    return len(printed), faults


def _circles(page: Page):
    """Balloons: closed round outlines of 5 to 16 mm with a label inside."""
    out = []
    for line in page.lines:
        w, h = line.box[2] - line.box[0], line.box[3] - line.box[1]
        if not (5 < w < 16 and abs(w - h) < 0.2 and len(line.points) > 12):
            continue
        c = ((line.box[0] + line.box[2]) / 2, (line.box[1] + line.box[3]) / 2)
        if not all(abs(math.dist(p, c) - w / 2) < 0.15 for p in line.points):
            continue
        label = next((r for r in page.runs if math.dist(r.centre, c) < w / 3), None)
        if label:
            out.append((c, w / 2, label, line))
    return out


def _distance(c, p, q) -> float:
    dx, dy = q[0] - p[0], q[1] - p[1]
    t = max(0.0, min(1.0, ((c[0] - p[0]) * dx + (c[1] - p[1]) * dy) / (dx * dx + dy * dy or 1)))
    return math.dist(c, (p[0] + t * dx, p[1] + t * dy))


def balloon_clear(ctx, rule):
    examined, faults = 0, []
    for page in ctx.pages:
        circles = _circles(page)
        outlines = {id(c[3]) for c in circles}
        for centre, radius, label, _ in circles:
            examined += 1
            box = (centre[0] - radius, centre[1] - radius, centre[0] + radius, centre[1] + radius)
            on_line = any(
                _distance(centre, p, q) < radius * 0.9
                for ln in page.lines if id(ln) not in outlines and near(box, ln.box)
                for p, q in ln.segments()
            )
            on_text = any(
                run is not label and near(box, run.box)
                and math.dist(centre, (min(max(centre[0], run.box[0]), run.box[2]),
                                       min(max(centre[1], run.box[1]), run.box[3]))) < radius
                for run in page.runs
            )
            on_balloon = any(other[2] is not label and math.dist(centre, other[0]) < radius + other[1] for other in circles)
            if on_line or on_text or on_balloon:
                what = "line" if on_line else "text" if on_text else "balloon"
                faults.append((page.number, f"balloon {label.text} on a {what}", box))
    return examined, faults


def _single_part(table: Table | None) -> dict[str, str] | None:
    return table.rows[0] if table and len(table.rows) == 1 else None


def tube_radius(ctx, rule):
    limit = rule.get("params", {}).get("max_radius_mm", 12.0)
    examined, faults = 0, []
    for page in ctx.pages:
        table = ctx.tables[page.number]
        row = _single_part(table)
        if not row or "tubo" not in row.get("MATERIAL", "").lower():
            continue
        for run in page.runs:
            if run.centre[1] >= table.top:
                continue
            examined += 1
            found = re.search(r"(?<![A-Za-z])R\s?(\d+(?:[.,]\d+)?)", run.text)
            if found and float(found[1].replace(",", ".")) <= limit:
                faults.append((page.number, run.text, run.box))
    return examined, faults


def _numbers(text: str) -> list[float]:
    return [float(v.replace(",", ".")) for v in re.findall(r"\d+(?:[.,]\d+)?", text)]


def table_sizes(ctx, rule):
    parts: dict[tuple, dict] = {}
    for page in ctx.pages:
        table = ctx.tables[page.number]
        row = _single_part(table)
        if not row:
            continue
        column = next((c for c in row if c.startswith("DIMENS")), None)
        if not column or "mm" not in row[column]:
            continue
        title = tuple(sorted((k, v) for k, v in row.items()))
        part = parts.setdefault(title, {"sheet": page.number, "size": row[column], "printed": [],
                                        "box": next(b for b, r in table.cells if r.text in row[column])})
        for run in page.runs:
            if run.centre[1] < table.top:
                part["printed"] += _numbers(run.text)
    examined, faults = 0, []
    for part in parts.values():
        for size in _numbers(part["size"]):
            examined += 1
            if not any(abs(size - value) <= 0.51 for value in part["printed"]):
                faults.append((part["sheet"], f"{size:g} is in the table ({part['size']}) but not on the drawing", part["box"]))
    return examined, faults


def _arrow_tips(page: Page):
    """(tip, unit direction) of each filled arrowhead."""
    for poly in page.fills:
        pts = poly[:-1] if len(poly) > 3 and math.dist(poly[0], poly[-1]) < 0.05 else poly
        if len(pts) != 3:
            continue
        sides = [(math.dist(pts[(i + 1) % 3], pts[(i + 2) % 3]), i) for i in range(3)]
        base, tip_index = min(sides)
        tip = pts[tip_index]
        others = [pts[i] for i in range(3) if i != tip_index]
        mid = ((others[0][0] + others[1][0]) / 2, (others[0][1] + others[1][1]) / 2)
        length = math.dist(tip, mid)
        if 1.0 < length < 6.0 and base < length:
            yield tip, ((tip[0] - mid[0]) / length, (tip[1] - mid[1]) / length)


def _cross(p, q, a, b):
    """Parameter along p-q where it crosses a-b, or None."""
    d = (q[0] - p[0]) * (b[1] - a[1]) - (q[1] - p[1]) * (b[0] - a[0])
    if abs(d) < 1e-9:
        return None
    t = ((a[0] - p[0]) * (b[1] - a[1]) - (a[1] - p[1]) * (b[0] - a[0])) / d
    u = ((a[0] - p[0]) * (q[1] - p[1]) - (a[1] - p[1]) * (q[0] - p[0])) / d
    return t if 0 <= t <= 1 and 0 <= u <= 1 else None


def extension_crosses(ctx, rule):
    examined, faults = 0, []
    for page in ctx.pages:
        thick = [ln for ln in page.lines if ln.width >= 0.4]
        thin = [(p, q) for ln in page.lines if ln.width < 0.4 and not ln.curved
                for p, q in ln.segments() if math.dist(p, q) > 5]
        table = ctx.tables[page.number]
        limit = table.top if table else page.height
        seen: set[int] = set()
        straight = [(p, q) for ln in page.lines if ln.width < 0.4 and not ln.curved for p, q in ln.segments()]
        for tip, axis in _arrow_tips(page):
            # angle dimensions end on arcs: only linear dimensions have extension lines to judge
            if not any(_distance(tip, p, q) < 0.4 and math.dist(p, q) > 1
                       and abs((q[0] - p[0]) * axis[1] - (q[1] - p[1]) * axis[0]) < 0.05 * math.dist(p, q)
                       for p, q in straight):
                continue
            for index, (p, q) in enumerate(thin):
                length = math.dist(p, q)
                along = ((q[0] - p[0]) / length, (q[1] - p[1]) / length)
                if index in seen or abs(along[0] * axis[0] + along[1] * axis[1]) > 0.1 or _distance(tip, p, q) > 0.4:
                    continue
                if max(p[1], q[1]) > limit:
                    continue
                seen.add(index)
                examined += 1
                crossings: list[float] = []
                box = (min(p[0], q[0]), min(p[1], q[1]), max(p[0], q[0]), max(p[1], q[1]))
                for ln in thick:
                    if not near(box, ln.box):
                        continue
                    for a, b in ln.segments():
                        t = _cross(p, q, a, b)
                        if t is not None and 1.0 < t * length < length - 1.0:
                            if all(abs(t * length - c) > 0.5 for c in crossings):
                                crossings.append(t * length)
                if len(crossings) >= 2:
                    faults.append((page.number, "extension line crosses the part", box))
    return examined, faults


CHECKS = {f.__name__: f for f in (
    stamp, sheet_order, text_on_line, text_on_text, view_breaks, number_on_part, view_near_table, angle_on_arc, balloon_clear, tube_radius,
    chamfer_count, hole_count, decimal_point, enlarged_scale, extension_crosses, table_sizes,
)}
