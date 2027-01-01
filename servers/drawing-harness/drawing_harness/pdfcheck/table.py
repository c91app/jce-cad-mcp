"""Find the parts table and the title block of a sheet from its grid lines and text."""

from __future__ import annotations

from dataclasses import dataclass

from .pdfread import Box, Page, Run


@dataclass
class Table:
    header_y: float
    top: float
    columns: list[str]
    rows: list[dict[str, str]]
    cells: list[tuple[Box, Run]]


def grid(page: Page) -> tuple[list[tuple[float, float, float]], list[tuple[float, float, float]]]:
    """Straight axis-aligned lines: (x, y0, y1) verticals and (y, x0, x1) horizontals."""
    vertical, horizontal = [], []
    for line in page.lines:
        if line.curved:
            continue
        for (x0, y0), (x1, y1) in line.segments():
            if abs(x0 - x1) < 0.1 and abs(y0 - y1) > 2:
                vertical.append((x0, min(y0, y1), max(y0, y1)))
            elif abs(y0 - y1) < 0.1 and abs(x0 - x1) > 2:
                horizontal.append((y0, min(x0, x1), max(x0, x1)))
    return vertical, horizontal


def cell_of(page_grid, run: Run) -> Box | None:
    vertical, horizontal = page_grid
    cx, cy = run.centre
    left = max((x for x, a, b in vertical if a - 0.3 <= cy <= b + 0.3 and x < cx), default=None)
    right = min((x for x, a, b in vertical if a - 0.3 <= cy <= b + 0.3 and x > cx), default=None)
    up = max((y for y, a, b in horizontal if a - 0.3 <= cx <= b + 0.3 and y < cy), default=None)
    down = min((y for y, a, b in horizontal if a - 0.3 <= cx <= b + 0.3 and y > cy), default=None)
    if None in (left, right, up, down):
        return None
    return (left, up, right, down)


def parts_table(page: Page) -> Table | None:
    """The bottom-up parts table: header row with QTD, part rows stacked above it."""
    header = next((r for r in page.runs if r.text.strip().upper() == "QTD"), None)
    if header is None:
        return None
    page_grid = grid(page)
    hy = header.centre[1]
    in_header = sorted((r for r in page.runs if abs(r.centre[1] - hy) < 1.5), key=lambda r: r.centre[0])
    boxes = [(r, cell_of(page_grid, r)) for r in in_header]
    boxes = [(r, b) for r, b in boxes if b]
    if not boxes:
        return None
    names = [r.text.strip().upper() for r, _ in boxes]
    columns = [(b[0], b[2]) for _, b in boxes]
    rows: list[dict[str, str]] = []
    cells: list[tuple[Box, Run]] = []
    top = min(b[1] for _, b in boxes)
    while True:
        here = [r for r in page.runs if top - 8.0 < r.centre[1] < top]
        if here:
            lowest = max(r.centre[1] for r in here)
            here = [r for r in here if abs(r.centre[1] - lowest) < 1.5]
        row: dict[str, str] = {}
        found: list[tuple[Box, Run]] = []
        for r in sorted(here, key=lambda r: r.centre[0]):
            box = cell_of(page_grid, r)
            column = next((i for i, (a, b) in enumerate(columns) if a - 0.3 <= r.centre[0] <= b + 0.3), None)
            if box and column is not None:
                row[names[column]] = (row.get(names[column], "") + " " + r.text).strip()
                found.append((box, r))
        if not found or not row.get("QTD", "").isdigit():
            break
        rows.append(row)
        cells += found
        top = min(b[1] for b, _ in found)
    return Table(hy, top, names, rows, cells)


def title_values(page: Page, table: Table) -> list[tuple[Box, list[Run]]]:
    """Title block cells with their value texts (the small cell captions are left out)."""
    page_grid = grid(page)
    cells: dict[tuple, tuple[Box, list[Run]]] = {}
    for r in page.runs:
        if r.centre[1] <= table.header_y + 3 or r.height < 2.0:
            continue
        box = cell_of(page_grid, r)
        if box:
            key = tuple(round(v, 1) for v in box)
            cells.setdefault(key, (box, []))[1].append(r)
    return [(box, sorted(runs, key=lambda r: (round(r.centre[1]), r.centre[0]))) for box, runs in cells.values()]
