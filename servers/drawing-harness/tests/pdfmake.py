"""Write tiny A4 drawing PDFs for the harness tests. Coordinates are mm from the top-left."""

from __future__ import annotations

from pathlib import Path

PT = 72 / 25.4
H = 297.0


class Sheet:
    def __init__(self) -> None:
        self.ops: list[str] = []

    def text(self, x: float, y: float, text: str, size: float = 9) -> "Sheet":
        safe = text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        self.ops.append(f"BT /F1 {size} Tf {x * PT:.2f} {(H - y) * PT:.2f} Td ({safe}) Tj ET")
        return self

    def line(self, x0: float, y0: float, x1: float, y1: float, width: float = 0.25) -> "Sheet":
        self.ops.append(f"{width * PT:.2f} w {x0 * PT:.2f} {(H - y0) * PT:.2f} m {x1 * PT:.2f} {(H - y1) * PT:.2f} l S")
        return self

    def zigzag(self, x: float, y0: float, y1: float, width: float = 0.5) -> "Sheet":
        """A break line, as SolidCraft draws it."""
        steps = 12
        points = [(x + (0.7 if i % 2 else -0.7 if i else 0), y0 + (y1 - y0) * i / steps) for i in range(steps + 1)]
        path = " ".join(f"{px * PT:.2f} {(H - py) * PT:.2f} {'m' if i == 0 else 'l'}" for i, (px, py) in enumerate(points))
        self.ops.append(f"{width * PT:.2f} w {path} S")
        return self

    def circle(self, x: float, y: float, r: float, width: float = 0.25) -> "Sheet":
        k = 0.5523 * r

        def p(dx: float, dy: float) -> str:
            return f"{(x + dx) * PT:.2f} {(H - y - dy) * PT:.2f}"

        self.ops.append(
            f"{width * PT:.2f} w {p(r, 0)} m {p(r, k)} {p(k, r)} {p(0, r)} c {p(-k, r)} {p(-r, k)} {p(-r, 0)} c "
            f"{p(-r, -k)} {p(-k, -r)} {p(0, -r)} c {p(k, -r)} {p(r, -k)} {p(r, 0)} c S")
        return self

    def arrow(self, x: float, y: float, dx: float) -> "Sheet":
        """Filled horizontal arrowhead with its tip at (x, y), pointing along dx (+1 or -1)."""
        pts = [(x, y), (x - 3 * dx, y - 0.5), (x - 3 * dx, y + 0.5)]
        path = " ".join(f"{a * PT:.2f} {(H - b) * PT:.2f} {'m' if i == 0 else 'l'}" for i, (a, b) in enumerate(pts))
        self.ops.append(f"{path} h f")
        return self

    def border(self) -> "Sheet":
        for a in ((20, 10, 200, 10), (200, 10, 200, 287), (200, 287, 20, 287), (20, 287, 20, 10)):
            self.line(*a, width=0.5)
        return self

    def table(self, rows: list[tuple[str, str, str, str, str]]) -> "Sheet":
        """Bottom-up parts table ending above a small title block."""
        xs = [20, 45, 60, 110, 160, 200]
        header = ("ID", "QTD", "DESCRIÇÃO", "MATERIAL", "DIMENSÕES")
        bottom = 240.0
        for n, row in enumerate([header, *rows]):
            y = bottom - 6 * n
            self.line(20, y - 6, 200, y - 6)
            for i, cell in enumerate(row):
                self.text(xs[i] + 3, y - 1.8, cell)
        top = bottom - 6 * (len(rows) + 1)
        for x in xs:
            self.line(x, top, x, bottom)
        self.line(20, bottom, 200, bottom)
        self.line(20, 265, 200, 265)
        for x in (20, 110, 200):
            self.line(x, 240, x, 265)
        return self.text(112, 244, "Title", 5).text(112, 252, "PART_001", 11)


def write(path: Path, *sheets: Sheet) -> Path:
    objects: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b"",
                            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"]
    kids = []
    for sheet in sheets:
        content = "\n".join(sheet.ops).encode("cp1252")
        page = len(objects) + 1
        kids.append(f"{page} 0 R")
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {210 * PT:.2f} {H * PT:.2f}] "
                       f"/Resources << /Font << /F1 3 0 R >> >> /Contents {page + 1} 0 R >>".encode())
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content))
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode()
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for n, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (n, obj)
    at = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, at)
    Path(path).write_bytes(bytes(out))
    return Path(path)
